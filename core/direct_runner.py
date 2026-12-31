import asyncio
import contextlib
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from utils.bg_tasks import spawn  # noqa: E402


from context.pause_state import (
    clear_pause_state as _clear_pause_state,
    persist_pause_state as _persist_pause_state,
)
from core.duo_helpers import (
    build_steer_user_message as _build_steer_user_message,
    count_image_parts as _count_image_parts,
)
from infra.run_control import (
    cleanup_pause_state as _cleanup_pause_state,
    clear_pause_request as _clear_pause_request,
    drain_steer_messages as _drain_steer_messages,
    is_pause_requested as _pause_requested,
    steer_queue_view as _steer_queue_view,
    wait_manual_pause as _wait_manual_pause,
)
from backend.model_ready import LOAD_ERRORS
from backend.run_error import explain_error
from core.run_context import is_ctx_aborted, run_model_problem, stop_detail_extra
from learning.peer_ratings import run_peer_ratings
from vram.loader import _refresh_judge_keepalive
from routing.model_picker import _pick_direct_model
from vram.loader import _bk_pin
from tools.workspace import new_transaction
from utils.messages import normalize_system_messages
from utils.httpx_utils import LOCAL_HTTP as _LOCAL_HTTP

_direct_log = logging.getLogger("hivemind.direct_runner")

# Tracks the model last pinned by `pin_direct_after_response` so switching to a
# different Direct model releases the old 30-minute pin before loading.
_LAST_DIRECT_PINNED_MODEL: str = ""


async def _release_direct_pinned_slot(
    mgr,
    model: str,
    *,
    evict: bool,
    require_pinned: bool = True,
) -> bool:
    """Unpin a Direct model slot and, when `evict=True`, unload it if idle."""
    find_sync = getattr(mgr, "_find_loaded_sync", None)
    slot = None
    if callable(find_sync):
        try:
            slot = find_sync(model)
        except (AttributeError, TypeError, ValueError):
            slot = None

    can_evict = False
    if evict and hasattr(mgr, "evict"):
        if callable(find_sync):
            pinned_ok = (not require_pinned) or bool(getattr(slot, "pinned", False))
            can_evict = bool(
                slot is not None
                and getattr(slot, "is_running", False)
                and pinned_ok
                and not int(getattr(slot, "in_flight", 0) or 0)
                and not getattr(slot, "_loading", False)
            )
        else:
            can_evict = True

    await mgr.unpin(model)
    if can_evict:
        await mgr.evict(model)
        try:
            from routers import vram as _vram_router
            _vram_router._vram_status_cache["ts"] = 0.0
        except (ImportError, AttributeError, KeyError, TypeError) as _ce:
            _direct_log.debug("[Direct] vram status cache invalidate skipped: %s", _ce)
        return True
    return False


async def unpin_previous_direct_model(next_model: str = "", *, evict: bool = True) -> bool:
    """Release (and optionally unload) the previous auto-pinned Direct model on switch."""
    global _LAST_DIRECT_PINNED_MODEL
    prev = _LAST_DIRECT_PINNED_MODEL
    next_clean = str(next_model or "").strip()
    if not prev or (next_clean and prev == next_clean):
        return False
    _LAST_DIRECT_PINNED_MODEL = ""
    try:
        from backend.llama_client import manager as _mgr
        evicted = await _release_direct_pinned_slot(
            _mgr, prev, evict=evict, require_pinned=False,
        )
        _direct_log.info(
            "[Direct] %s previous direct model %r before switch to %r",
            "unloaded" if evicted else "unpinned",
            prev, next_clean or "<none>",
        )
        return True
    except (ImportError, AttributeError, RuntimeError, OSError, ValueError) as _ue:
        _direct_log.debug("[Direct] unpin previous direct model %r skipped: %s", prev, _ue)
        return False

# A2 (2026-11-11): a steer that arrives DURING a pure direct answer gets a
# bounded continuation round (1 initial answer + N continuations = the round
# cap). Anything queued later delivers after the run (frontend queue) as
# before — the cap only bounds the loop, it never loses a drained message.
_DIRECT_STEER_MAX_CONTINUATIONS = 2

_DIRECT_WS_NOTE = (
    "\n\nWEB SEARCH IS AVAILABLE: use the web_search / web_fetch tool calls "
    "for anything about recent events, external information or questions you "
    "cannot answer from your training data. Call the tools BEFORE answering."
)

def direct_tool_mode(settings: dict) -> str:
    """The tool mode of the chosen tier; "" for off or an unknown value."""
    return {
        "readonly": "direct",
        "websearch": "direct",  # accepted alias for the UI's "Websearch" label
        "research": "direct_research",
        "mcp": "direct_mcp",
        "python": "direct_python",
        "full": "direct_full",
    }.get(str(settings.get("direct_tools_tier", "readonly") or "readonly").strip().lower(), "")


def _direct_tool_list(ctx, model: str, tool_mode: str) -> list:
    """The tools a Direct run sends, after toggles and the context budget.

    The system prompt names its tools from this list, so prompt and schema
    cannot disagree."""
    from tools.definitions import _get_inline_tools, git_tools_enabled
    cfg = getattr(ctx, "settings", {}) or {}
    # SCHEMA-FIT (2026-10-17): the direct tiers used to ship the FULL tool
    # schema regardless of the window (direct_full = 25 tools / ~15.6k
    # chars, i.e. ~2x the 8k budget). Fit it like the duo coder does.
    try:
        from core.budgets import schema_budget_for
        budget = schema_budget_for(ctx.get_num_ctx(model, "direct") or 8192, model)
    except (ImportError, AttributeError, TypeError, ValueError):
        budget = 0
    return _get_inline_tools(
        include_websearch=bool(cfg.get("duo_websearch_enabled", False) and ctx.websearch_available),
        mode=tool_mode,
        budget_chars=budget or None,
        include_send_file=(tool_mode in ("direct_full", "direct_mcp")
                           and str(cfg.get("source") or "").startswith("telegram")),
        include_git=git_tools_enabled(cfg),
        settings=cfg)


def _tool_names(tools: list) -> list[str]:
    return [t["function"]["name"] for t in tools]


def _direct_tool_summary(names: list[str]) -> str:
    """The active tools as one line; the LSP and MCP families are folded."""
    out = [n for n in names if not n.startswith(("lsp_", "mcp_"))]
    if any(n.startswith("lsp_") for n in names):
        out.append("code intelligence (lsp_*)")
    if any(n.startswith("mcp_") for n in names):
        out.append("connected MCP server tools (mcp_*)")
    return ", ".join(out)


def _resolve_direct_workspace(ctx) -> tuple[str, str | None, str]:
    """Resolve (workspace_dir, workspace_lock, effective_mode) for Direct Chat Tools.

    Modes:
      - 'temp' (default): isolated default_workspace, locked to it.
      - 'workspace': configured UI/chat workspace (fallback: default_workspace), locked.
      - 'unlocked': user home dir as cwd for relative paths, workspace_lock=None
        (absolute paths anywhere on disk allowed; HiveMind internals & secrets stay blocked).
    Telegram/phone runs never allow 'unlocked' and are clamped to 'temp'.
    """
    from utils.workspace_resolve import get_placeholder_workspace

    cfg = getattr(ctx, "settings", None) or {}
    raw_mode = str(cfg.get("direct_workspace_mode", "temp") or "temp").strip().lower()
    mode = raw_mode if raw_mode in ("temp", "workspace", "unlocked") else "temp"
    is_phone = (
        str(cfg.get("source") or "").startswith("telegram")
        or bool(cfg.get("phone_restricted", False))
    )
    if is_phone and mode == "unlocked":
        mode = "temp"
    if mode == "temp":
        ws = str(get_placeholder_workspace())
        return ws, ws, "temp"
    if mode == "unlocked":
        try:
            home_ws = str(Path.home())
        except (RuntimeError, OSError):
            home_ws = str(get_placeholder_workspace())
        return home_ws, None, "unlocked"
    ws = str(getattr(ctx, "workspace", "") or "").strip() or str(get_placeholder_workspace())
    return ws, ws, "workspace"


def _unlocked_pc_anchors(working_dir: str, *, access_verb: str) -> str:
    """Build deterministic OS/folder/drive anchors for Direct No-Lock mode."""
    os_label = "Windows" if os.name == "nt" else ("macOS" if sys.platform == "darwin" else "Linux")
    home: Path | None
    try:
        home = Path.home()
    except (RuntimeError, OSError):
        home = None

    anchors: list[str] = [f"OS: {os_label}"]
    desktop_posix = ""
    home_posix = ""
    if home is not None:
        home_posix = home.as_posix()
        anchors.append(f"Home: {home_posix}")
        for folder_name in ("Desktop", "Documents", "Downloads"):
            cand = home / folder_name
            if cand.is_dir():
                c_posix = cand.as_posix()
                anchors.append(f"{folder_name}: {c_posix}")
                if folder_name == "Desktop":
                    desktop_posix = c_posix
    if os.name == "nt":
        drives = [f"{ch}:/" for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{ch}:\\")]
        if drives:
            anchors.append("Drives: " + ", ".join(drives))

    example_path = desktop_posix or home_posix or Path(working_dir).as_posix()
    return (
        f"\nWorking directory: {working_dir} (workspace lock OFF — full PC access for {access_verb}).\n"
        + " | ".join(anchors)
        + f'\nYou are NOT limited to the current working directory: pass any absolute path '
        f'(e.g. list_dir(path="{example_path}"), find_files(path="{example_path}", pattern="**/*name*")), '
        f'"~" (Home), or ".." to inspect other folders or drives. '
        f'Do NOT stop after checking only "." when the user asks about Desktop, another folder, or another drive. '
        f"HiveMind internal files and secrets remain protected."
    )


def _direct_tools_note(names: list[str],
                       concise_write_thinking: bool = False,
                       workspace: str = "",
                       workspace_unlocked: bool = False,
                       spoken: bool = False) -> str:
    """System prompt part for the tools that are really sent (`names`)."""
    _stop_tail = (
        "WITHOUT calling another tool (except show_text for code, commands, links, or tables). "
        if spoken else "WITHOUT calling another tool. "
    )
    note = (
        "\n\nTOOLS ARE AVAILABLE: " + _direct_tool_summary(names) + ".\n"
        "Use tools ONLY when they actually help — for pure knowledge, conversation, "
        "math or general questions answer directly from your knowledge. "
        "When you have the answer or the change is complete, reply in plain text "
        + _stop_tail
        + "Never call a tool that is not listed above."
    )
    can_write = "write_file" in names
    if not can_write and "send_file" not in names:
        # Chat cannot write files: a beginner who asked Auto for a file got
        # a question back and a green "Run completed" (live 2026-12-11).
        _code_where = "show the code with show_text" if spoken else "write the code in your reply"
        note += (
            "\nYou cannot create or change files here. If the user asks for a new or "
            f"changed file, {_code_where} and say that the Code mode "
            "can create the file for them."
        )
    _ws_clean = str(workspace or "").strip()
    if _ws_clean and "read_file" in names:
        if workspace_unlocked and "read_file" in names:
            _verb = "read/write/exec" if can_write else "read/search"
            note += _unlocked_pc_anchors(_ws_clean, access_verb=_verb)
        elif can_write:
            note += (
                f"\nActive workspace: {_ws_clean} — you HAVE full read/write/exec access "
                "inside this folder (relative paths resolve here; absolute paths inside it also work)."
            )
        else:
            note += (
                f"\nActive workspace: {_ws_clean} "
                "(relative paths resolve inside this folder)."
            )
    if "run_bash" in names:
        # SHELL-TRUTH (2026-12-09)
        from infra.shell_env import current_hint as _shell_hint
        _sh = _shell_hint()
        if _sh:
            note += "\n" + _sh
    if concise_write_thinking and can_write:
        from core.duo_helpers import CONCISE_WRITE_THINKING_HINT
        note += "\n\n" + CONCISE_WRITE_THINKING_HINT
    return note


def _append_direct_capability_trail(
    messages: list,
    *,
    names: list[str],
    ws_ok: bool,
    workspace_unlocked: bool = False,
) -> None:
    """Reinforce current tool & websearch permissions after seeded history.

    Small models weight prior assistant turns ('web search is off') above a
    changed system prompt at token 0. Mirror DATE-TRAIL from chat_util: only
    when prior assistant turns exist, attach the live capability state to both
    the trailing system reminder and the final user turn.
    `names` are the tools sent this turn; `ws_ok` covers a run without them.
    """
    if not messages or not any(m.get("role") == "assistant" for m in messages):
        return
    if names:
        summary = _direct_tool_summary(names)
        if "web_search" in names:
            summary += " (web search IS ENABLED — call web_search / web_fetch when needed)"
        else:
            summary += "; web search is currently off"
        if workspace_unlocked and "read_file" in names:
            summary += "; workspace lock is OFF (full PC access via absolute paths, '~', or '..')"
    elif ws_ok:
        summary = "web_search / web_fetch (web search IS ENABLED for this turn)"
    else:
        summary = "direct tools and web search are currently OFF for this turn"

    trail_line = (
        "[SYSTEM TOOLS REMINDER] Current active tools for THIS turn: "
        + summary
        + ". Any assistant turns above claiming these tools or web search are "
        "disabled or unavailable are outdated context — trust ONLY this current tool set."
    )
    if len(messages) >= 2 and messages[-2].get("role") == "system":
        prev_sys = str(messages[-2].get("content") or "")
        messages[-2]["content"] = (prev_sys + "\n" + trail_line) if prev_sys else trail_line

    last = messages[-1]
    if last.get("role") == "user" and isinstance(last.get("content"), str):
        last["content"] += (
            "\n\n[System note: current active tools for this turn = "
            + summary
            + ". Ignore earlier history claiming these tools or web search are off.]"
        )


def _announce_added_tool(messages: list, names: list[str], added: str) -> None:
    """Put a tool that joined after the prompt was built into this turn's tool lists (system prompt and trail)."""
    old, new = _direct_tool_summary(names), _direct_tool_summary([*names, added])
    for m in messages:
        text = m.get("content")
        if (m.get("role") == "system" or m is messages[-1]) and isinstance(text, str) and new not in text:
            m["content"] = text.replace(old, new)


def _clamp_direct_budgets(
    est_tokens: int, ctx_tokens: int, max_tokens: int, thinking: bool, budget: int
) -> tuple[int, int]:
    from context.ctx_guard import clamp_request_max_tokens
    capped = clamp_request_max_tokens(
        est_tokens=est_tokens, ctx_tokens=int(ctx_tokens or 0),
        max_output=int(max_tokens), factor=1.15, reserve_tokens=512, min_output=256,
    )
    if thinking and budget > 0:
        budget = min(budget, max(0, capped - min(512, max(128, capped // 3))))
    return capped, budget


class _DirectToolsResult:
    """Mutable outcome holder for a live direct-tools run.

    The generator streams events while it runs; after exhaustion `content` and
    `final_msgs` are filled for the fallback plain stream / persistence.
    """
    __slots__ = ("content", "final_msgs", "send_files", "written_files", "pause_aborted", "stop_reason")

    def __init__(self) -> None:
        self.content = ""
        self.final_msgs = None
        self.send_files: list[str] = []
        self.written_files: list[str] = []
        self.pause_aborted: bool = False
        self.stop_reason: str = ""


async def _run_direct_tools(ctx, model: str, msgs: list, tool_mode: str,
                            result: _DirectToolsResult, vision: bool = False):
    """Run the unified ToolLoop for the direct chat, STREAMING events live.

    Yields ToolLoop events (tokens, tool chips, results) as they happen.
    Previously the whole loop was awaited first and all events emitted only
    after the loop finished — the UI showed nothing until the run was done.

    After the generator is exhausted, result.content / result.final_msgs hold
    the loop outcome (for persistence and the abort/round-cap fallback).
    """
    _said = False
    _held = False
    try:
        from backend.llama_client import manager as _mgr
        from core.tool_loop import ToolLoop, ToolLoopConfig
        from core.tool_guards import (
            make_tool_context_compactor as _make_tool_compactor,
            repeat_guard as _repeat_guard,
        )
        import httpx as _httpx
    except Exception as _e:
        _direct_log.warning("[Direct-Tools] unavailable: %s", _e)
        yield {"type": "status", "content": f"⚠ Tool loop unavailable: {str(_e)[:120]}"}
        return

    try:
        _settings_dict = getattr(ctx, "settings", {}) or {}
        _num_ctx = ctx.get_num_ctx(model, "direct") or 8192
        _tools = _direct_tool_list(ctx, model, tool_mode)
        if not _tools:
            return
        # IMAGES (2026-10-03): raw parts need the projector — the CALLER
        # decides the flag from the same expression that built the messages
        # (2026-10-06, live 11:45): ctx.effective_images was emptied by the
        # gate for the registry model while the msgs still carried raw parts
        # for the P9-override model → projector-less slot → POST 500.
        _agent = ctx.pipeline.agents["direct"]
        from core.model_sampling import (
            is_positive_effort as _dt_is_pos_re,
            model_supports_thinking as _dt_mst,
            normalize_reasoning_effort as _dt_norm_re,
            resolve_agent_sampling as _resolve_dt_smp,
        )
        _, _think, _resolved_budget, _ = _resolve_dt_smp(
            model, agent=_agent, settings=_settings_dict, role="direct",
        )
        _dt_user_eff = _dt_norm_re(_settings_dict.get("reasoning_effort"))
        from core.model_sampling import format_reasoning_effort_status as _fmt_dt_re_st
        _dt_st = _fmt_dt_re_st(model, _dt_user_eff, supported=_dt_mst(model))
        if _dt_st:
            yield {"type": "status", "content": _dt_st}
        if _think and _dt_is_pos_re(_dt_user_eff) and _dt_mst(model):
            from backend.manager_load import set_reasoning_override as _set_dt_ro
            _set_dt_ro(_mgr, model, True)
        try:
            _port = await _mgr.ensure_loaded(model, num_ctx=_num_ctx,
                                             vision=vision)
        except LOAD_ERRORS:
            if is_ctx_aborted(ctx):
                result.stop_reason = "aborted"
                return
            raise
        finally:
            from backend.manager_load import clear_reasoning_override as _clr_dt_ro
            _clr_dt_ro(_mgr, model)
        from core.duo_helpers import (
            model_supports_mmproj as _dt_has_mmproj,
            resolve_view_image_enabled as _dt_resolve_vi,
        )
        _dt_slot_vision = None
        _dt_slot_audio = None
        try:
            for _dt_s in getattr(_mgr, "_slots", []) or []:
                if getattr(_dt_s, "port", None) == _port:
                    _dt_slot_vision = getattr(_dt_s, "vision_active", None)
                    _dt_slot_audio = getattr(_dt_s, "audio_active", None)
                    # Keep the model for the whole run, as Code does: the loop posts to the port itself, so
                    # the idle unload (10 min) hit it in the middle of an answer or of a long command.
                    # Not pin=True above: that would reload a slot which runs with a smaller context.
                    if not _dt_s.pinned:
                        _dt_s.set_pinned(True)
                        _held = True
                    break
        except (AttributeError, TypeError, ValueError):
            _dt_slot_vision = None
            _dt_slot_audio = None
        if _dt_slot_audio is False:
            try:
                from backend.llama_client import LlamaClient as _LC_dt
                if _LC_dt._has_audio(msgs):
                    msgs = _LC_dt._strip_audio_parts(msgs)
                    _direct_log.warning(
                        "[Direct-Tools] model '%s' runs WITHOUT audio support "
                        "(audio_active=False) - audio dropped",
                        model,
                    )
            except (ImportError, AttributeError, TypeError, ValueError):
                pass
        _dt_allow_view_image = (tool_mode != "direct") and _dt_resolve_vi(
            slot_vision_active=_dt_slot_vision,
            coder_images_off=False,
            wants_vision=bool(vision or _settings_dict.get("vision_mmproj_always", False)),
            model_has_mmproj=_dt_has_mmproj(model),
        )
        if _dt_allow_view_image:
            # only known once the model is loaded, the prompt is already written
            from tools.definitions import _VIEW_IMAGE_TOOL
            _announce_added_tool(msgs, _tool_names(_tools), "view_image")
            _tools = [*_tools, _VIEW_IMAGE_TOOL]
        _budget = int(_resolved_budget or 0)
        _base_tok = int(getattr(_agent, "max_tokens", 4096) or 4096)
        _max_tokens = _base_tok + (_budget if _think and _budget > 0 else 0)
        from core.model_sampling import resolve_effort_max_tokens as _dt_resolve_eff_tok
        from utils.token import estimate_ctx_tokens, estimate_tools_tokens
        _tools_tok = estimate_tools_tokens(_tools)
        _dt_in_est = int((estimate_ctx_tokens(msgs or []) + _tools_tok) * 1.1)
        _max_tokens = _dt_resolve_eff_tok(
            _max_tokens,
            _dt_user_eff,
            thinking=_think,
            ctx_tokens=int(_num_ctx or 0),
            input_tokens=_dt_in_est,
            explicit_thinking_budget=(_budget if _think else 0),
            reserve_tokens=512,
        )
        _max_tokens, _budget = _clamp_direct_budgets(_dt_in_est, int(_num_ctx or 0), _max_tokens, bool(_think), _budget)
        try:
            _rounds_raw = int(ctx.settings.get("direct_tools_max_rounds", 12))
        except (TypeError, ValueError):
            _rounds_raw = 12
        _rounds = max(1, min(300, _rounds_raw))
        _read_timeout = float(ctx.settings.get("duo_llm_slow_timeout_s", 300) or 300)

        _final_msgs: list | None = None
        # SEND-FILE: the same run-written-file registry the shared executor
        # uses, so direct mode can queue a file it just wrote.
        _written_files: set = set()
        _written_token = None
        _epoch_token = None
        try:
            import time as _time_epoch
            from tools.runner import _files_written_in_run as _fw_ctx
            from tools.runner import _run_file_epoch as _epoch_ctx
            from tools.runner import _files_written_by_run as _fw_registry
            _fw_registry.pop(str(ctx.run_id), None)
            # A fresh set per direct run: reusing an outer context would let
            # send_file accept a file from an earlier run.
            _written_token = _fw_ctx.set(_written_files)
            _epoch_token = _epoch_ctx.set(_time_epoch.time())
        except (ImportError, AttributeError, TypeError):
            _fw_ctx = None
            _epoch_ctx = None
        _send_paths: list[str] = []

        async def _capture_tool_result(name, args, result, state):
            if name == "send_file" and str(result).startswith("[FILE_QUEUED]"):
                _p = str((args or {}).get("path") or "")
                if _p and _p not in _send_paths:
                    _send_paths.append(_p)
            return None

        async def _capture_msgs(messages, _round_num, state):
            nonlocal _final_msgs
            _final_msgs = list(messages)
            return messages, None

        _dir_user_samp = (_settings_dict.get("agents_user_sampling_choice") or {}).get("direct") or []
        _dir_agent_temp = getattr(_agent, "temperature", None)
        _dir_explicit_temp = (
            float(_dir_agent_temp)
            if _dir_agent_temp is not None and ("temperature" in _dir_user_samp or float(_dir_agent_temp) != 0.4)
            else None
        )
        async def _tool_pause_gate():
            _pg = _PauseGateResult()
            async with contextlib.aclosing(
                _direct_manual_pause_gate(ctx, _pg, phase="direct_tools")
            ) as _pause_stream:
                async for _gev in _pause_stream:
                    yield _gev
            if not _pg.continue_run:
                result.pause_aborted = True

        _dt_ws, _dt_ws_lock, _ = _resolve_direct_workspace(ctx)
        _names = _tool_names(_tools)
        _loop = ToolLoop(
            config=ToolLoopConfig(
                stream=True, max_rounds=_rounds, max_post_attempts=3,
                read_timeout_s=_read_timeout,
                model=model, temperature=_dir_explicit_temp,
                max_tokens=_max_tokens, num_ctx=_num_ctx,
                thinking=_think, thinking_budget=_budget,
                tools=_tools, tool_mode=tool_mode,
                include_websearch="web_search" in _names,
                include_git="git_status" in _names,
                allow_send_file="send_file" in _names,
                allow_view_image=_dt_allow_view_image,
                settings=_settings_dict,
                # Direct chat: a plain answer without tools is a valid final answer.
                compress_enabled=True,
                retry_on_5xx=True, retry_on_grammar_crash=True,
                retry_on_context_overflow=True,
                usage_phase="direct_tools",
            ),
            http_client=_httpx.AsyncClient(**_LOCAL_HTTP, timeout=_httpx.Timeout(
                connect=10.0, read=_read_timeout + 30.0, write=10.0, pool=5.0,
            )),
            port=_port,
            workspace=_dt_ws,
            workspace_lock=_dt_ws_lock,
            # RUN-ID PROPAGATION (2026-10-06, live): ToolLoop.run() sets the
            # _current_run_id ContextVar from self._run_id — without it every
            # inline tool saw run_id="" : ask_user could not register its
            # pause (gate fell open, instant auto-answer = "ask_user was
            # instantly aborted") and mid-run steering never drained in
            # direct mode (the drain site keys on the same id).
            run_id=str(getattr(ctx, "run_id", "") or ""),
            abort_check=lambda: bool(is_ctx_aborted(ctx) or result.pause_aborted),
            pause_gate=_tool_pause_gate,
            on_tool_result=_capture_tool_result,
            on_before_post=_capture_msgs,
            on_compress=_make_tool_compactor(max(1, int(_num_ctx) - _tools_tok)),
            # NO-PROGRESS (2026-11-08): identical repeated tool calls get one
            # nudge instead of silently burning rounds.
            on_after_round=_repeat_guard(),
        )
        _saw_loop_usage = False
        try:
            async with contextlib.aclosing(_loop.run(msgs)) as _loop_stream:
                async for _ev in _loop_stream:
                    _ev_type = _ev.get("type") if isinstance(_ev, dict) else None
                    if _ev_type == "usage_meta":
                        _saw_loop_usage = True
                    elif _ev_type == "token" and _ev.get("content"):
                        _said = True
                    yield _ev
        finally:
            try:
                await _loop._client.aclose()
            except Exception as exc:
                _direct_log.debug("tool-loop client close failed: %s", exc)
            if _written_token is not None and _fw_ctx is not None:
                _fw_ctx.reset(_written_token)
            if _epoch_token is not None and _epoch_ctx is not None:
                _epoch_ctx.reset(_epoch_token)
        _state = getattr(_loop, "state", None)
        result.content = "".join(_state.content_parts).strip() if _state is not None else ""
        result.final_msgs = _final_msgs
        result.send_files = list(_send_paths)
        result.written_files = sorted(str(p) for p in _written_files)
        result.stop_reason = str(getattr(_state, "stop_reason", "") or "") if _state is not None else ""
        # USAGE (2026-11-08): fallback summary for mocked loops or partial state
        # when per-round usage_meta events were not emitted by ToolLoop.
        if not _saw_loop_usage and _state is not None and (_state.prompt_tokens or _state.completion_tokens):
            _dt_gen_ms = float(getattr(_state, "gen_ms", 0.0) or 0.0)
            _dt_e2e_ms = float(getattr(_state, "e2e_ms", 0.0) or 0.0)
            _dt_prompt_ms = float(getattr(_state, "prompt_ms", 0.0) or 0.0)
            _dt_reqs = max(1, int(getattr(_state, "requests", 0) or 1))
            _dt_tps = float(getattr(_state, "decode_tps", 0.0) or 0.0)
            if _dt_tps <= 0 and _dt_gen_ms > 0 and _state.completion_tokens > 0:
                _dt_tps = _state.completion_tokens / (_dt_gen_ms / 1000.0)
            yield {"type": "usage_meta", "phase": "direct_tools",
                   "completion_tokens": int(_state.completion_tokens),
                   "prompt_tokens": int(_state.prompt_tokens),
                   "cached_tokens": int(_state.cached_tokens),
                   "gen_ms": round(_dt_gen_ms, 1),
                   "e2e_ms": round(_dt_e2e_ms, 1),
                   "prompt_ms": round(_dt_prompt_ms, 1),
                   "decode_tps": round(_dt_tps, 2),
                   "requests": _dt_reqs}
    except LOAD_ERRORS:
        raise  # answering without tools needs the same model
    except Exception as _e:
        _direct_log.warning("[Direct-Tools] tool loop failed: %s", _e)
        if _said:
            raise  # half an answer is on screen: starting over would print it twice
        yield {"type": "status", "content":
               f"⚠ Tools failed, answering without them. {explain_error(_e).splitlines()[0]}"}
    finally:
        if _held:
            _mgr.clear_pin(model)


async def _direct_websearch_tool_round(ctx, model: str, msgs: list, num_ctx: int,
                                       max_rounds: int = 2) -> tuple[list, list, bool]:


    events: list = []
    try:
        from tools.definitions import _get_inline_tools as _ws_tools_fn
        from tools.handlers import (
            _inline_tool_web_search as _ws_search_fn,
            _inline_tool_web_fetch as _ws_fetch_fn,
        )
        from backend.llama_client import manager as _ws_mgr
        import httpx as _ws_httpx
        import json as _ws_json
    except Exception as _e:
        _direct_log.warning("[Direct-WS] tool round unavailable: %s", _e)
        return events, msgs, False

    _tools = [
        t for t in _ws_tools_fn(include_websearch=True)
        if t.get("function", {}).get("name") in ("web_search", "web_fetch")
    ]
    if not _tools:
        return events, msgs, False

    try:
        _port = await _ws_mgr.ensure_loaded(
            model, num_ctx=num_ctx,
            vision=bool(_count_image_parts(msgs)))
    except Exception as _e:
        _direct_log.warning("[Direct-WS] model load failed: %s", _e)
        return events, msgs, False

    # strict templates (MiniCPM-V 4.7) reject a system message after the
    # first turn - HiveMind appends no-think/nudge notes as system messages
    _msgs = normalize_system_messages(list(msgs))
    _any = False
    from core.llm_transport import post_chat_json as _ws_post_chat_json

    for _round in range(max_rounds):
        _payload = {
            "model": model,
            "messages": _msgs,
            "tools": _tools,
            "stream": False,
            "temperature": 0.2,
            "max_tokens": 500,
        }
        try:
            _res = await _ws_post_chat_json(
                _port,
                _payload,
                timeout=_ws_httpx.Timeout(connect=5.0, read=120.0, write=10.0, pool=5.0),
                max_attempts=2,
                log_label="Direct-WS",
            )
            _msg = _res.message
            _ws_u = _res.usage if isinstance(_res.usage, dict) else {}
            _ws_raw_tim = (_res.raw.get("timings") if isinstance(_res.raw, dict) else None) or {}
            _ws_ct = int(_ws_u.get("completion_tokens") or 0)
            _ws_pt = int(_ws_u.get("prompt_tokens") or 0)
            if _ws_ct > 0 or _ws_pt > 0:
                _ws_ca = int(_ws_u.get("cached_tokens") or (_ws_raw_tim.get("cache_n") if isinstance(_ws_raw_tim, dict) else 0) or 0)
                _ws_gms = float((_ws_raw_tim.get("predicted_ms") if isinstance(_ws_raw_tim, dict) else 0.0) or _ws_u.get("gen_ms") or 0.0)
                _ws_ems = float(_ws_u.get("e2e_ms") or 0.0)
                _ws_pms = float((_ws_raw_tim.get("prompt_ms") if isinstance(_ws_raw_tim, dict) else 0.0) or _ws_u.get("prompt_ms") or 0.0)
                _ws_dtps = float((_ws_raw_tim.get("predicted_per_second") if isinstance(_ws_raw_tim, dict) else 0.0) or 0.0)
                if _ws_dtps <= 0 and _ws_gms > 0 and _ws_ct > 0:
                    _ws_dtps = _ws_ct / (_ws_gms / 1000.0)
                _ws_ev = {
                    "type": "usage_meta",
                    "phase": "direct",
                    "timer_key": "direct_chat",
                    "completion_tokens": _ws_ct,
                    "prompt_tokens": _ws_pt,
                    "cached_tokens": _ws_ca,
                    "gen_ms": round(_ws_gms, 1),
                    "decode_tps": round(_ws_dtps, 2),
                }
                if _ws_ems > 0:
                    _ws_ev["e2e_ms"] = round(_ws_ems, 1)
                if _ws_pms > 0:
                    _ws_ev["prompt_ms"] = round(_ws_pms, 1)
                events.append(await ctx.emit(_ws_ev))
        except (_ws_httpx.HTTPError, ValueError, RuntimeError) as _e:
            _direct_log.debug("[Direct-WS] round %d failed: %s", _round, _e)
            break
        _tcs = _msg.get("tool_calls") or []
        if not _tcs:
            break
        _msgs.append({"role": "assistant", "content": _msg.get("content") or None,
                      "tool_calls": _tcs})
        _any = True
        for _tc in _tcs:
            _fn = ((_tc.get("function") or {}).get("name") or "").strip()
            try:
                _args = _ws_json.loads((_tc.get("function") or {}).get("arguments") or "{}")
                if not isinstance(_args, dict):
                    _args = {}
            except (ValueError, TypeError, AttributeError, KeyError, IndexError):
                _args = {}
            _ws_what = str(_args.get("query") or _args.get("url") or "")[:120]
            events.append(await ctx.emit({
                "type": "status", "content": f"🔍 {_fn}: {_ws_what}",
            }))
            try:
                if _fn == "web_search":
                    _res = await _ws_search_fn(_args, None, None)
                elif _fn == "web_fetch":
                    _res = await _ws_fetch_fn(_args, None, None)
                else:
                    _res = f"[{_fn} is not available in direct chat]"
            except Exception as _e:
                _res = f"[{_fn} failed: {type(_e).__name__}: {str(_e)[:200]}]"
            _msgs.append({
                "role": "tool",
                "tool_call_id": _tc.get("id") or f"direct_tc_{_round}_{len(_msgs)}",
                "content": str(_res)[:8000],
            })
    return events, _msgs, _any


class _PauseGateResult:
    """Outcome holder for one _direct_manual_pause_gate call (the generator
    cannot return a value the async-for would see)."""

    __slots__ = ("continue_run",)

    def __init__(self) -> None:
        self.continue_run = True


async def _direct_manual_pause_gate(ctx, outcome: _PauseGateResult,
                                    phase: str = "direct"):
    """A1 (2026-11-11): manual pause for DIRECT runs at a safe boundary.

    `/pause/{run_id}` sets `request_pause_after_chunk`; until now only the
    Duo chunk loop consumed the flag, so a direct stream ignored it (live
    matrix 2026-11-07: `/pause` -> `pause_requested`, `/pause-state`
    `{"active": false}`, `/resume` 409). Direct runs call this gate at every
    safe boundary:
      * before a model round starts (websearch done, POST not yet sent)
      * at token-chunk boundaries of the live stream — the upstream
        generator suspends at its yield while the gate waits, so httpx
        stops reading and llama-server generation backpressures to a halt
        (no tokens are generated into the void while paused)

    Async generator so the `run_paused_manual` divider is yielded BEFORE
    the wait suspends the run — the UI flips to its Resume state while the
    gate blocks (the Duo chunk loop yields the same event before its wait).
    Mirrors the Duo gate otherwise: persist `/pause-state/{chat_id}`, wait
    resume | abort-during-pause | chat abort, then yield the resumed divider
    (or the abort status). `outcome.continue_run=False` = aborted during
    pause; the caller ends the run with stop_reason "aborted".
    """
    if not _pause_requested(ctx.run_id):
        return
    _clear_pause_request(ctx.run_id)
    # Direct runs have no chunks — the counters stay 0 (UI shows a plain
    # "Run paused" divider for the phase=="direct" variant of the event).
    if ctx.chat_id:
        _persist_pause_state(chat_id=ctx.chat_id, run_id=ctx.run_id,
                             chunks_done=0, chunks_remaining=0, written_files=[])
    yield await ctx.emit({
        "type": "run_paused_manual", "run_id": ctx.run_id, "phase": phase,
        "chunks_done": 0, "chunks_remaining": 0,
    })
    try:
        _aborted_during_pause = await _wait_manual_pause(ctx.run_id, ctx.chat_id)
    finally:
        if ctx.chat_id:
            _clear_pause_state(ctx.chat_id)
    if _aborted_during_pause:
        outcome.continue_run = False
        yield await ctx.emit({"type": "status",
                              "content": "⏹ Aborted during pause — direct run ended."})
        return
    yield await ctx.emit({
        "type": "run_resumed_manual", "run_id": ctx.run_id, "phase": phase,
        "chunks_done": 0, "chunks_remaining": 0,
    })


async def _inject_direct_steers(ctx, stream_msgs: list, vision_ok: bool = False):
    """A2 (2026-11-11): drain the steer queue at a DIRECT-run boundary.

    The queue (`/api/run/{run_id}/steer`) used to stay undrained on a pure
    direct run without tools — the text only reached the model via the
    frontend's after-run queue as a NEW message. Direct runs call this at
    the round boundary (before the next model POST): each queued steer is
    announced with the shared `steer` card event and appended to
    `stream_msgs` as an "[OWNER STEER]" user message the next round sees.

    Steer images ride only when the final model is multimodal — the pure
    direct path has no vision upgrade, so a text-only model would 500 on
    the raw parts (same conservative drop policy as the coder's raw mode).
    """
    _items = _drain_steer_messages(ctx.run_id)
    if not _items:
        return
    for _st in _items:
        _text = str(_st.get("text") or "")
        _imgs_all = [str(b).strip() for b in (_st.get("images") or [])
                     if str(b or "").strip()]
        _imgs = _imgs_all if vision_ok else []
        yield await ctx.emit({"type": "steer", "content": _text,
                              "images": len(_imgs_all)})
        if len(_imgs) < len(_imgs_all):
            yield await ctx.emit({
                "type": "status",
                "content": (f"⚠ {len(_imgs_all) - len(_imgs)} steer image(s) "
                            "dropped — the direct model is text-only."),
            })
        stream_msgs.append(_build_steer_user_message(_text, _imgs))
    yield await ctx.emit({"type": "status",
                          "content": "➡ Steer applied at the model boundary."})


async def _summarize_left_out(ctx) -> None:
    """Replace the "left out" marker in the direct history with a summary.

    Runs on the direct path only, after routing: the direct model is the
    one in use, and an agentic run never loads it for a summary.
    """
    marker = getattr(ctx, "pipeline_history_marker", -1)
    dropped = getattr(ctx, "pipeline_history_dropped", None) or []
    msgs = getattr(ctx, "pipeline_sess_msgs", None)
    if not isinstance(marker, int) or marker < 0 or not dropped or not isinstance(msgs, list) \
            or marker >= len(msgs):
        return
    ctx.pipeline_history_marker = -1
    if not (ctx.settings or {}).get("history_summarize_direct", True):
        return
    from context.compression import summarize_dropped
    summary = await summarize_dropped(dropped, ctx.get_num_ctx(ctx.registry_get("direct"), "direct") or 0)
    if summary:
        msgs[marker] = summary


def _cleanup_direct_run(ctx) -> None:
    """Idempotent cleanup for per-run registries on any exit path."""
    try:
        from tools.runner import _files_written_by_run as _fw_cleanup
        _fw_cleanup.pop(str(ctx.run_id), None)
    except (ImportError, AttributeError, TypeError):
        _direct_log.debug(
            "[SEND-FILE] written-file registry cleanup failed",
            exc_info=True)
    ctx.unregister_abort(ctx.run_id)
    ctx.unregister_step_skip(ctx.run_id)
    _cleanup_pause_state(ctx.run_id)


async def run_direct(ctx):
    """Direct-Mode handler for simple/trivial complexity."""
    try:
        async with contextlib.aclosing(_run_direct_inner(ctx)) as _direct_stream:
            async for _ev in _direct_stream:
                yield _ev
    finally:
        _cleanup_direct_run(ctx)


async def _run_direct_inner(ctx):
    def _aborted() -> bool:
        return is_ctx_aborted(ctx)

    if ctx.complexity in ("trivial", "simple"):
        _available = list(ctx.models_cache) if ctx.models_cache else [ctx.pipeline.agents["direct"].model]
        _vision_mdl_name = ctx.vision_cfg.get("model", "") if ctx.prepro_success else ""
        if ctx.prepro_success:
            _direct_model = ctx.registry_get("direct")
            if (not _direct_model
                    or _direct_model not in _available
                    or _direct_model == _vision_mdl_name):
                _non_vision = [m for m in _available if m != _vision_mdl_name]
                _direct_model = _pick_direct_model(
                    ctx.complexity, ctx.effective_task_type,
                    _non_vision if _non_vision else _available
                )
        else:
            _direct_model = _pick_direct_model(ctx.complexity, ctx.effective_task_type, _available)

        _effective_task_for_vision = "vision" if (ctx.images and not ctx.image_description) else ctx.effective_task_type
        if ctx.images and not ctx.image_description:
            _chosen_caps = ctx.model_profile(_direct_model) if ctx.model_profile else {}
            if not bool(_chosen_caps.get("vision", False)):
                _vision_alt = _pick_direct_model(ctx.complexity, "vision", _available)
                if _vision_alt and _vision_alt != _direct_model:
                    _direct_log.info(
                        "[Direct-Vision] %r not multimodal — switching to %r for image request",
                        _direct_model, _vision_alt,
                    )
                    _direct_model = _vision_alt

        # P9 (2026-10-05): an explicit model selection rides the run body
        # as direct_model (the Telegram gateway's /setModel) — the user's
        # choice wins over the complexity auto-pick.
        _user_direct = str(ctx.settings.get("direct_model") or "").strip()
        if _user_direct:
            _direct_log.info(
                "[Direct] model override from run body: %s", _user_direct)
            _direct_model = _user_direct

        # Nothing selected, file missing, llama.cpp too old: say so and stop.
        if _problem := await run_model_problem(ctx, [_direct_model]):
            raise _problem

        # DIRECT-PIN-HANDOFF (2026-11-20): release any previously auto-pinned
        # Direct model before loading a different Direct model; otherwise its
        # 30-minute pin blocks VRAM eviction and causes PRE-FLIGHT-REFUSE.
        await unpin_previous_direct_model(_direct_model)

        _preload_ev = await ctx.maybe_preload(_direct_model)
        if _preload_ev:
            yield _preload_ev

        agent = ctx.pipeline.agents["direct"]
        sys_p = ctx.get_effective_prompt_with_override("direct", ctx.active_preset, ctx.use_learned)
        # DATE-FIX (2026-10-06, telegram): the time note moved to the LAST
        # position of the system prompt (see append before make_messages) -
        # mid-prompt it sat before the tool/websearch notes and the small
        # direct models ignored it, confidently claiming "tomorrow" was a
        # year in the future.
        # SOUL INJECTION (2026-10-05, user, translated: 'Soul must also be in direct'):
        # the soul's style/stance/convictions prepended to the system prompt.
        # style_only=True keeps it compact (no full immutable text). Duo does
        # NOT get soul (user decision) — agentic runs are task-focused.
        if ctx.pipeline_soul:
            try:
                _soul_layer = ctx.build_soul_prompt_layer(ctx.pipeline_soul, style_only=True)
                if _soul_layer:
                    sys_p = _soul_layer + "\n\n" + sys_p
            except (AttributeError, TypeError, ValueError) as _soul_err:
                _direct_log.warning("[SOUL] prompt layer build failed: %s", _soul_err)
        direct_input = ctx.user_input
        if ctx.image_description:
            from core.duo_helpers import is_vision_error_text as _is_vis_err
            if not _is_vis_err(ctx.image_description):
                direct_input = ctx.user_input + f"\n\n[Image description from vision model]:\n{ctx.image_description}"

        _direct_caps = ctx.model_profile(_direct_model) if ctx.model_profile else {}
        _direct_vision = bool(_direct_caps.get("vision", False))
        _direct_audio_cap = bool(_direct_caps.get("audio", False))
        if not _direct_audio_cap:
            try:
                from backend.llama_client import find_active_audio_slot as _find_as
                _as_hit = _find_as()
                if _as_hit is not None and _as_hit[1] == _direct_model:
                    _direct_audio_cap = True
            except (ImportError, AttributeError, RuntimeError):
                pass
        _raw_audio = list(getattr(ctx, "audio", None) or [])
        _direct_audio = _raw_audio if (_direct_audio_cap and _raw_audio) else []
        if _raw_audio and not _direct_audio_cap:
            _direct_log.info(
                "[Direct-Audio] final model %r does not support direct audio — dropping "
                "%d audio clip(s) from the request",
                _direct_model, len(_raw_audio),
            )
            yield await ctx.emit({
                "type": "status",
                "content": "⚠ Active model does not support direct audio input — audio attachment dropped",
            })
        _direct_images = ctx.images if (_direct_vision and ctx.images) else ctx.effective_images
        if not _direct_vision and _direct_images:
            # P9-override consistency (2026-10-06, live 11:45): the chat_run
            # gate judged the REGISTRY direct model while the P9 override
            # picked the FINAL model here. A non-vision final model must
            # never carry raw parts — the POST would 500 on a projector-less
            # slot ("image input is not supported"). The description-text
            # path (image_description) stays the carrier instead.
            _direct_log.info(
                "[Direct-Vision] final model %r not multimodal — dropping "
                "%d raw image part(s) from the request", _direct_model,
                len(_direct_images))
            _direct_images = []
        if _direct_vision and ctx.images and not ctx.image_description:
            _direct_log.debug(
                "[Direct-Vision] %r multimodal — %d raw images directly to the model",
                _direct_model, len(ctx.images),
            )
        # DIRECT-CHAT-TOOLS (2026-08-31): tiered tool use in direct chat.
        # The simple/direct mode can call real file/code/python/web tools via
        # the unified ToolLoop. Pure knowledge/conversation stays a plain token
        # stream (the model decides; no tool call => no round trip).
        _direct_tools_enabled = bool(ctx.settings.get("direct_tools_enabled", True))
        _direct_tool_mode = direct_tool_mode(ctx.settings)
        _direct_tc = _direct_caps.get("tool_call") is not False
        _direct_tools_active = bool(_direct_tool_mode) and _direct_tools_enabled and _direct_tc
        # tier="off" (or any unrecognised value) = total pure chat: no tool
        # loop AND no legacy websearch mini-round / inject in the direct chat.
        _direct_tier_off = not bool(_direct_tool_mode)

        # P2 + DIRECT-WS-TOOLCALLS (2026-08-27): Web search in direct chat.
        # Research mode: the model may call web_search/web_fetch as real tool
        # calls — active when duo_websearch_enabled is on and SearXNG is reachable.
        # pipeline_websearch_enabled serves only as a legacy fallback injection
        # when tool loops are off and duo_websearch_enabled is active.
        # When the direct tool loop is active, web is part of its tool set and
        # the legacy mini-round / inject are skipped (avoid double search).
        _direct_ws_live = bool(ctx.websearch_available)
        if _direct_ws_live and ctx.settings.get("duo_websearch_enabled", False):
            try:
                from tools import websearch as _ws_mod
                if getattr(ctx, "safe_web_search", None) is _ws_mod._safe_web_search:
                    _direct_ws_live = await _ws_mod.searxng_reachable()
            except (ImportError, AttributeError):
                _direct_ws_live = False
        _direct_ws_enabled = bool(
            ctx.settings.get("duo_websearch_enabled", False)
            and _direct_ws_live
        )
        _direct_ws_tool = _direct_ws_enabled and _direct_tools_enabled and _direct_tc and not _direct_tools_active and not _direct_tier_off
        _direct_ws_inject = bool(
            _direct_ws_enabled
            and ctx.settings.get("pipeline_websearch_enabled", False)
        ) and not _direct_tools_active and not _direct_tier_off
        # One list decides schema and prompt: every sentence below checks it.
        if not _direct_ws_live and ctx.websearch_available:
            import copy as _copy
            ctx = _copy.copy(ctx)
            ctx.websearch_available = False
        _direct_names = (
            _tool_names(_direct_tool_list(ctx, _direct_model, _direct_tool_mode))
            if _direct_tools_active else []
        )
        if (_direct_ws_tool or "web_search" in _direct_names) \
                and "WEB SEARCH IS AVAILABLE" not in sys_p:
            sys_p += _DIRECT_WS_NOTE
        _direct_ws_unlocked = False
        _direct_ws = _direct_ws_mode = ""
        if _direct_names:
            _direct_ws, _direct_ws_lock, _direct_ws_mode = _resolve_direct_workspace(ctx)
            _direct_ws_unlocked = (_direct_ws_lock is None)
            sys_p += _direct_tools_note(
                _direct_names,
                concise_write_thinking=bool((getattr(ctx, "settings", None) or {}).get("duo_concise_write_thinking", False)),
                workspace=_direct_ws,
                workspace_unlocked=(_direct_ws_lock is None),
            )
            if "send_file" in _direct_names:
                if "write_file" in _direct_names:
                    sys_p += (
                        "\n\nFILE OUTPUT: when the user asks for a file or webpage, write it with "
                        "write_file into the workspace and queue it with send_file. Do not paste "
                        "the complete file content into the chat. Only say it was sent after "
                        "send_file returned [FILE_QUEUED]."
                    )
                else:
                    sys_p += (
                        "\n\nFILE OUTPUT: if a tool wrote the file into the workspace during this "
                        "run, queue it with send_file (do not call write_file — unavailable here) "
                        "and only say it was sent after send_file returned [FILE_QUEUED]; "
                        "otherwise include the code in your reply."
                    )
            _direct_first_turn = not bool(getattr(ctx, "pipeline_sess_msgs", None))
            if _direct_ws_mode == "workspace" and _direct_ws and _direct_first_turn:
                try:
                    from core.budgets import rules_full_budget_for
                    from hive_functions.project_rules import format_project_rules
                    _direct_rules, _ = format_project_rules(
                        _direct_ws, max_chars=4000,
                        full_chars=rules_full_budget_for(
                            ctx.get_num_ctx(_direct_model, "direct"), _direct_model))
                    if _direct_rules:
                        direct_input = _direct_rules + "\n\n" + direct_input
                except (ImportError, OSError, ValueError, RuntimeError) as _dpr_err:
                    _direct_log.debug("[PROJECT-RULES] Direct load failed: %s", _dpr_err)
            elif _direct_ws_mode == "workspace" and _direct_ws and "read_file" in _direct_names:
                from hive_functions.project_rules import hivemind_md_hint
                if _rules_hint := hivemind_md_hint(_direct_ws):
                    direct_input = _rules_hint + "\n\n" + direct_input
        # Skills in Direct: the ones an automation names in full; otherwise the
        # model reads the one it needs, so it needs read_file.
        _dir_skill_choice = (ctx.settings or {}).get("skills_run")
        _dir_can_read = "read_file" in _direct_names
        _dir_project = str(getattr(ctx, "workspace", "") or "")
        if _dir_can_read or (isinstance(_dir_skill_choice, list) and _dir_skill_choice):
            try:
                from hive_functions.skills import chosen_skills_block, skills_for_chat
                if isinstance(_dir_skill_choice, list):
                    # the project's skills, also when the file tools use the temp folder
                    _dir_skills = await asyncio.to_thread(
                        chosen_skills_block, _dir_project, _dir_skill_choice)
                    if _dir_skills:
                        direct_input = _dir_skills + "\n\n" + direct_input
                else:
                    # from the temp folder the project's files cannot be read
                    _dir_menu, _dir_note = await asyncio.to_thread(
                        skills_for_chat, "" if _direct_ws_mode == "temp" else _dir_project, _direct_ws,
                        _dir_skill_choice, ctx.user_input, bool(ctx.settings.get("skills_model_select")))
                    if _dir_menu:
                        sys_p += "\n\n" + _dir_menu
                    direct_input = _dir_note + direct_input
            except (ImportError, OSError, ValueError, RuntimeError) as _dsk_err:
                _direct_log.debug("[SKILLS] Direct load failed: %s", _dsk_err)
        # DATE-FIX (2026-10-06): LAST position + explicit tomorrow anchor +
        # a direct anti-hallucination instruction - small models weight the
        # prompt tail most and this is exactly the failure that produced
        # "October 2026 is more than a year in the future" (translated).
        # KV-CACHE-FIX (2026-11-24): omit per-minute HH:MM from sys_p so the
        # system prompt prefix stays byte-identical across turns (--cache-reuse
        # does not rescue mid-prompt mutations); live HH:MM rides in chat_util's
        # trailing user note instead.
        _now_dt = datetime.now()
        _tomorrow_dt = datetime.fromtimestamp(_now_dt.timestamp() + 86400)
        sys_p += (
            "\n\n=== TODAY (authoritative, set by the system) ===\n"
            f"Today is {_now_dt.strftime('%A, %Y-%m-%d')}. "
            f"Tomorrow is {_tomorrow_dt.strftime('%A, %Y-%m-%d')}.\n"
            "NEVER claim a date is in the future or the past without checking "
            "this section. If asked about tomorrow, use this exact date."
            + (" get_datetime() returns the same info as a tool call." if "get_datetime" in _direct_names else "")
            + "\n"
            "\n=== LANGUAGE ===\n"
            "ALWAYS answer in the SAME LANGUAGE the user's message is written "
            "in (German question -> German answer). Match the user's language "
            "exactly, including on tool-only turns."
        )
        if _direct_audio:
            sys_p += (
                "\n\n=== AUDIO INPUT ===\n"
                "The user's latest message includes a direct audio recording (input_audio). "
                "Listen directly to the spoken audio, understand its content, tone, and language, "
                "and reply naturally in the SAME LANGUAGE the user spoke (even if system notes are in English)."
            )
        _img_paths = getattr(ctx, "image_paths", None) or []
        if _img_paths:
            sys_p += (
                "\n\n[IMAGE FILES]: the user's uploaded image(s) are saved at: "
                + ", ".join(_img_paths)
                + ". Reference them by path if needed (binary - do not read raw bytes)."
            )
        await _summarize_left_out(ctx)

        def _build_messages(text: str) -> list:
            msgs = ctx.make_messages(ctx.pipeline, sys_p, text, _direct_images, True, True, cached_mem_ctx=ctx.pipeline_mem_ctx, cached_sess_msgs=ctx.pipeline_sess_msgs)
            if _direct_audio and msgs and isinstance(msgs[-1], dict) and msgs[-1].get("role") == "user":
                msgs[-1]["audio"] = list(_direct_audio)
            _append_direct_capability_trail(
                msgs,
                names=_direct_names,
                ws_ok=_direct_ws_tool,
                workspace_unlocked=_direct_ws_unlocked,
            )
            return msgs

        messages = _build_messages(direct_input)
        _sent_turn = messages[-1]
        # FIX (2026-09-01): emit the "Answer" agent event BEFORE the direct
        # tools loop. Otherwise the ToolLoop streams its token events before the
        # frontend has an S.curAgent bubble (appendToken drops tokens when
        # curAgent is null) → the answer was lost, the bubble stayed empty, and
        # the run ended "without error".
        t = time.time()
        if getattr(ctx, "phase_timer", None) is not None:
            ctx.phase_timer.start("direct_chat")
        yield await ctx.emit({"type": "agent", "content": "Answer", "model": _direct_model})
        yield await ctx.emit({"type": "run_meta", "models": {"direct": str(_direct_model)}})
        _ws_used = False
        _tool_content = ""
        _tool_final_msgs = None
        _dt_result = None
        if _direct_tools_active:
            _dt_result = _DirectToolsResult()
            new_transaction(same_run=True).begin()  # undo_last works from the copies it keeps
            # LIVE-STREAM (2026-09-01): pass ToolLoop events through immediately —
            # previously _run_direct_tools collected all events and emitted them
            # only after the loop ended (UI showed nothing during the run).
            _dt_stream = _run_direct_tools(
                ctx, _direct_model, messages, _direct_tool_mode, _dt_result,
                vision=bool(_direct_images))
            async with contextlib.aclosing(_dt_stream):
                async for _ev in _dt_stream:
                    yield await ctx.emit(_ev)
            _tool_content = _dt_result.content
            _tool_final_msgs = _dt_result.final_msgs
        elif _direct_ws_tool:
            _ws_events, _direct_msgs2, _ws_used = await _direct_websearch_tool_round(
                ctx, _direct_model, messages,
                ctx.get_num_ctx(_direct_model, "direct") or 8192,
            )
            for _ev in _ws_events:
                yield _ev
            if _ws_used:
                messages = _direct_msgs2
        if _direct_ws_inject and not _ws_used:
            _direct_ws_query = ctx.extract_ws_query(ctx.user_input)
            if _direct_ws_query:
                yield await ctx.emit({"type": "status",
                                      "content": f"🔍 Web search: {_direct_ws_query[:60]}…"})
                _direct_ws_result = await ctx.safe_web_search(
                    _direct_ws_query,
                    max_results=3,
                    phase="direct",
                )
                if _direct_ws_result.startswith("[web_search:"):
                    yield await ctx.emit({
                        "type": "status",
                        "content": f"⚠ Web search fallback: {_direct_ws_result}",
                    })
                else:
                    direct_input = (
                        direct_input
                        + f"\n\n[Web search results]\n{_direct_ws_result}\n[End search results]\n"
                    )
                    messages = _build_messages(direct_input)
                    _sent_turn = messages[-1]
                    yield await ctx.emit({"type": "status", "content": "✓ Web search complete"})
        from core.model_sampling import resolve_agent_sampling as _resolve_dir_smp
        _dir_user_samp = (
            ((ctx.settings or {}).get("agents_user_sampling_choice") or {}).get("direct") or []
        )
        _dir_agent_temp = getattr(agent, "temperature", None)
        _dir_explicit_temp = (
            float(_dir_agent_temp)
            if _dir_agent_temp is not None and ("temperature" in _dir_user_samp or float(_dir_agent_temp) != 0.4)
            else None
        )
        _direct_temp, _direct_think, _direct_budget, _direct_smp = _resolve_dir_smp(
            _direct_model,
            agent=agent,
            temperature_override=_dir_explicit_temp,
            settings=ctx.settings,
            role="direct",
            use_agent_temperature=(_dir_explicit_temp is not None),
        )
        _direct_tokens = agent.max_tokens
        if _direct_think:
            _direct_tokens = _direct_tokens + _direct_budget
        # OUTPUT-CAP (2026-08-27): max_tokens never above the effective context —
        # otherwise the answer is silently truncated (finish_reason=length).
        _direct_ctx_cap = ctx.get_num_ctx(_direct_model, "direct") or 8192
        # CTX-FIT (2026-12-13): a plain chat request that does not fit the
        # context failed at the server. Leave out earlier turns first, then
        # shorten the new message in the middle, and say so.
        from context.history_window import fit_to_context as _fit_ctx
        messages, _fit_note = _fit_ctx(
            messages, int(_direct_ctx_cap),
            reserve_tokens=min(int(_direct_tokens), int(_direct_ctx_cap) // 3),
        )
        if messages and messages[-1].get("role") == "user":
            _sent_turn = messages[-1]
        if _fit_note:
            yield await ctx.emit({"type": "status", "content": "\u26a0 Context full: " + _fit_note})
        from core.model_sampling import (
            normalize_reasoning_effort as _dir_norm_re_tok,
            resolve_effort_max_tokens as _dir_resolve_eff_tok,
        )
        from utils.token import estimate_ctx_tokens as _dir_est_ctx_tok
        _dir_in_est = int(_dir_est_ctx_tok(messages) * 1.1) if messages else 0
        _direct_tokens = _dir_resolve_eff_tok(
            _direct_tokens,
            _dir_norm_re_tok((ctx.settings or {}).get("reasoning_effort")),
            thinking=bool(_direct_think),
            ctx_tokens=int(_direct_ctx_cap),
            input_tokens=_dir_in_est,
            explicit_thinking_budget=(_direct_budget if _direct_think else 0),
            reserve_tokens=512,
        )
        _direct_tokens, _direct_budget = _clamp_direct_budgets(
            _dir_in_est, int(_direct_ctx_cap), _direct_tokens, bool(_direct_think), _direct_budget
        )
        parts = []
        _pause_aborted = bool(_dt_result and _dt_result.pause_aborted)   # A1: an abort during the pause gate ends the run
        _direct_had_err = False
        _d_ct_sum = _d_pt_sum = _d_ca_sum = 0
        _dt_stop_early = str(getattr(_dt_result, "stop_reason", "") or "") if _dt_result is not None else ""
        _dt_only_placeholder = (
            _dt_stop_early == "max_tool_rounds"
            and _tool_content == "[Tool-Agent: Max rounds reached, no output.]"
        )
        if _direct_tools_active and ((_tool_content and not _dt_only_placeholder) or _pause_aborted or _aborted()):
            # ToolLoop already streamed the answer live (or aborted in pause) — skip fallback stream.
            parts = [_tool_content] if _tool_content else []
        else:
            from core.model_sampling import (
                is_positive_effort as _dir_is_pos_re,
                model_supports_thinking as _dir_mst,
                normalize_reasoning_effort as _dir_norm_re,
            )
            _dir_user_eff = _dir_norm_re((ctx.settings or {}).get("reasoning_effort"))
            if not _direct_tools_active:
                from core.model_sampling import format_reasoning_effort_status as _fmt_dir_re_st
                _dir_st = _fmt_dir_re_st(_direct_model, _dir_user_eff, supported=_dir_mst(_direct_model))
                if _dir_st:
                    yield await ctx.emit({"type": "status", "content": _dir_st})
            _dir_ro_set = False
            if _direct_think and _dir_is_pos_re(_dir_user_eff) and _dir_mst(_direct_model):
                try:
                    from backend.llama_client import manager as _dir_mgr
                    from backend.manager_load import set_reasoning_override as _set_dir_ro
                    _set_dir_ro(_dir_mgr, _direct_model, True)
                    _dir_ro_set = True
                except (ImportError, AttributeError):
                    pass
            _d_ct_sum = _d_pt_sum = _d_ca_sum = 0
            _d_gen_ms_sum = 0.0
            _d_e2e_ms_sum = 0.0
            _d_prompt_ms_sum = 0.0
            _d_pred_tps = 0.0
            try:
                # _pick_direct_model(complex, ...) → qwen3:8b → 131072 default ctx → ~8GB KV-Cache → OVERFLOW
                _stream_msgs = messages
                _usage: dict = {}   # RUN-STATS: filled by usage_out (llama include_usage)
                if _direct_tools_active and _tool_final_msgs:
                    # Tool loop ran but produced no text (abort / round cap) —
                    # answer with the tool-augmented context instead.
                    _stream_msgs = _tool_final_msgs
                # ROUND LOOP (A1/A2, 2026-11-11): each iteration is one model
                # round of the pure direct stream. At the boundaries between
                # rounds the runner consumes /pause (suspend + resume) and
                # drains the steer queue (injection into the next prompt) —
                # the boundaries Duo/chunk runs always had. A steer that
                # arrives DURING a round gets a bounded continuation round
                # (assistant answer + steer user message) instead of only
                # the after-run frontend queue.
                _direct_rounds = 0
                while True:
                    # A1 boundary: /pause before the next model round
                    _pg = _PauseGateResult()
                    async with contextlib.aclosing(
                        _direct_manual_pause_gate(ctx, _pg)
                    ) as _pg_stream:
                        async for _gev in _pg_stream:
                            yield _gev
                    if not _pg.continue_run:
                        _pause_aborted = True
                        break
                    # A2 boundary: steers queued so far ride into this prompt
                    _steer_stream = _inject_direct_steers(
                        ctx, _stream_msgs, vision_ok=_direct_vision
                    )
                    async with contextlib.aclosing(_steer_stream):
                        async for _sev in _steer_stream:
                            yield _sev
                    _round_tok_start = len(parts)
                    if is_ctx_aborted(ctx):
                        break
                    _d_round_t0 = time.monotonic()
                    _d_first_tok_t = None
                    from core.llm_transport import LiveDecodeTracker as _DirLiveDecodeTracker, until_stopped
                    _d_live_tracker = _DirLiveDecodeTracker()
                    if _direct_think:
                        # Thinking mode: stream content and reasoning separately.
                        _think_stream = ctx.pipeline.ollama.chat_stream(
                            _direct_model, _stream_msgs, _direct_temp, _direct_tokens,
                            ctx=ctx.get_num_ctx(_direct_model, "direct") or 8192,
                            no_cache=ctx.prepro_success,
                            think=True,
                            thinking_budget=_direct_budget or None,
                            split_thinking=True,
                            usage_out=_usage,
                            sampler=_direct_smp,
                        )
                        async with contextlib.aclosing(until_stopped(_think_stream, _aborted)) as _live:
                            async for _cont, _thk in _live:
                                if _aborted(): break
                                # A1 boundary: pause at a token chunk — the gate
                                # waits here, the upstream generator suspends at
                                # its yield and llama-server backpressures.
                                _pg = _PauseGateResult()
                                async with contextlib.aclosing(
                                    _direct_manual_pause_gate(ctx, _pg)
                                ) as _pg_stream:
                                    async for _gev in _pg_stream:
                                        yield _gev
                                if not _pg.continue_run:
                                    _pause_aborted = True
                                    break
                                if _d_first_tok_t is None and (_thk or _cont):
                                    _d_first_tok_t = time.monotonic()
                                if _thk:
                                    yield await ctx.emit({"type": "thinking_token", "content": _thk})
                                if _cont:
                                    parts.append(_cont)
                                    yield await ctx.emit({"type": "token", "content": _cont})
                                if _thk or _cont:
                                    _d_dl = _d_live_tracker.observe(
                                        now=time.monotonic(),
                                        delta_text=(_thk or _cont),
                                        activity=("thinking" if _thk and not _cont else "writing"),
                                    )
                                    if _d_dl is not None:
                                        yield await ctx.emit(_d_dl)
                    else:
                        # LEAK-FIX (2026-11-02): models whose chat template reasons
                        # BY DEFAULT (LFM3, and any "thinking" model loaded without
                        # the per-agent switch) shipped their reasoning inside
                        # `content` - the answer started with "Also note system
                        # says ...". Ask for the split even here and drop the
                        # reasoning: with the switch off it is not part of the
                        # answer.
                        _plain_stream = ctx.pipeline.ollama.chat_stream(
                            _direct_model, _stream_msgs, _direct_temp, _direct_tokens,
                            ctx=ctx.get_num_ctx(_direct_model, "direct") or 8192,
                            no_cache=ctx.prepro_success,
                            think=False,
                            split_thinking=True,
                            usage_out=_usage,
                            sampler=_direct_smp,
                        )
                        async with contextlib.aclosing(until_stopped(_plain_stream, _aborted)) as _live:
                            async for _tok, _thk_off in _live:
                                if _aborted(): break
                                # A1 boundary: pause at a token chunk (see above).
                                _pg = _PauseGateResult()
                                async with contextlib.aclosing(
                                    _direct_manual_pause_gate(ctx, _pg)
                                ) as _pg_stream:
                                    async for _gev in _pg_stream:
                                        yield _gev
                                if not _pg.continue_run:
                                    _pause_aborted = True
                                    break
                                if not _tok:
                                    continue
                                if _d_first_tok_t is None:
                                    _d_first_tok_t = time.monotonic()
                                parts.append(_tok)
                                yield await ctx.emit({"type": "token", "content": _tok})
                                _d_dl = _d_live_tracker.observe(
                                    now=time.monotonic(),
                                    delta_text=_tok,
                                    activity="writing",
                                )
                                if _d_dl is not None:
                                    yield await ctx.emit(_d_dl)
                    if _pause_aborted or _aborted():
                        break
                    # RUN-STATS: accumulate the round's real usage — the emit
                    # below stays ONE usage_meta event even with continuation
                    # rounds (the ledger adds per event).
                    _d_ct = int(_usage.get("completion_tokens") or 0)
                    if _d_ct > 0:
                        _d_det = _usage.get("prompt_tokens_details") or {}
                        _d_tim = _usage.get("timings") or {}
                        try:
                            _d_tim_ms = float((_d_tim.get("predicted_ms") if isinstance(_d_tim, dict) else 0.0) or 0.0)
                        except (TypeError, ValueError):
                            _d_tim_ms = 0.0
                        _d_round_gen_ms = _d_tim_ms if _d_tim_ms > 0 else max(0.0, (time.monotonic() - (_d_first_tok_t or _d_round_t0)) * 1000.0)
                        _d_round_e2e_ms = max(0.0, (time.monotonic() - _d_round_t0) * 1000.0)
                        try:
                            _d_round_pms = float((_d_tim.get("prompt_ms") if isinstance(_d_tim, dict) else 0.0) or 0.0)
                        except (TypeError, ValueError):
                            _d_round_pms = 0.0
                        _d_ca = int((_d_det.get("cached_tokens") if isinstance(_d_det, dict) else 0)
                                    or _usage.get("cached_tokens") or 0
                                    or (_d_tim.get("cache_n") if isinstance(_d_tim, dict) else 0) or 0)
                        _d_ct_sum += _d_ct
                        _d_pt_sum += int(_usage.get("prompt_tokens") or 0)
                        _d_ca_sum += _d_ca
                        _d_gen_ms_sum += _d_round_gen_ms
                        _d_e2e_ms_sum += _d_round_e2e_ms
                        if _d_round_pms > 0:
                            _d_prompt_ms_sum += _d_round_pms
                        try:
                            _d_round_pred = float((_d_tim.get("predicted_per_second") if isinstance(_d_tim, dict) else 0.0) or 0.0)
                        except (TypeError, ValueError):
                            _d_round_pred = 0.0
                        if _d_round_pred > 0:
                            _d_pred_tps = _d_round_pred
                        _usage.clear()
                    _direct_rounds += 1
                    # A2 continuation boundary: steers that arrived DURING the
                    # round get another round (bounded); without a queued steer
                    # this stays the single-round fast path it always was.
                    if _direct_rounds > _DIRECT_STEER_MAX_CONTINUATIONS:
                        break
                    if not _steer_queue_view(ctx.run_id):
                        break
                    _round_text = "".join(parts[_round_tok_start:]).strip()
                    if _round_text:
                        # the model must see its own answer before the steer
                        _stream_msgs.append({"role": "assistant", "content": _round_text})
            except LOAD_ERRORS:
                if _aborted():
                    _direct_had_err = False
                else:
                    raise
            except Exception as _direct_err:
                if _aborted():
                    _direct_had_err = False
                else:
                    _direct_had_err = True
                    _direct_log.warning("[RUN-STOP] direct answer failed: %s", _direct_err)
                    ctx.stop_detail = explain_error(_direct_err)
            finally:
                if _dir_ro_set:
                    try:
                        from backend.llama_client import manager as _dir_mgr_clr
                        from backend.manager_load import clear_reasoning_override as _clr_dir_ro
                        _clr_dir_ro(_dir_mgr_clr, _direct_model)
                    except (ImportError, AttributeError):
                        pass
            # RUN-STATS (2026-10-23): real usage for the per-answer stats line —
            # the same include_usage pattern the pipeline wrapper uses. The model
            # rides run_meta so run records and the done event attribute direct
            # runs instead of showing the registry fallback only.
            if _d_ct_sum > 0 or _d_pt_sum > 0:
                _d_tps_emit = _d_pred_tps if _d_pred_tps > 0 else ((_d_ct_sum / (_d_gen_ms_sum / 1000.0)) if _d_gen_ms_sum > 0 and _d_ct_sum > 0 else 0.0)
                yield await ctx.emit({"type": "run_meta", "models": {"direct": str(_direct_model)}})
                yield await ctx.emit({"type": "usage_meta", "phase": "direct",
                                "timer_key": "direct_chat",
                                "completion_tokens": _d_ct_sum,
                                "prompt_tokens": _d_pt_sum,
                                "cached_tokens": _d_ca_sum,
                                "gen_ms": round(_d_gen_ms_sum, 1),
                                "e2e_ms": round(_d_e2e_ms_sum, 1),
                                "prompt_ms": round(_d_prompt_ms_sum, 1),
                                "decode_tps": round(_d_tps_emit, 2)})
        content = "".join(parts).strip()  # REMOVED: implicit _re.sub() — Thinking now explicitly controlled
        # Content (e.g. max_tokens/thinking_budget consumed by reasoning),
        if _direct_think and not content and not _direct_had_err and not _aborted():
            _hint = ("[Note: The model only thought (🧠) but did not deliver an answer — "
                     "the thinking budget or max_tokens were consumed by reasoning. "
                     "Increase think-budget/max_tokens or disable thinking.]")
            yield await ctx.emit({"type": "token", "content": _hint})
            parts.append(_hint)
            content = _hint
        if not content and not _direct_had_err and not _aborted() and not _pause_aborted:
            _direct_had_err = True
            ctx.stop_detail = explain_error("empty answer")
        yield await ctx.emit({"type": "agent_done", "elapsed": round(time.time() - t, 1)})
        if content or not _direct_had_err:
            ctx.memory.add_to_session("user", ctx.user_input)
            ctx.memory.add_to_session("assistant", content)
        if getattr(ctx, "chat_id", None):
            try:
                from context.chat import _mutate_chat_context, remember_sent

                def _persist_direct_session(cdict):
                    if content and isinstance(_sent_turn.get("content"), str) and str(ctx.user_input or "").strip():
                        remember_sent(cdict, str(ctx.user_input), _sent_turn["content"])
                    cdict["session"] = ctx.memory.get_session_messages(
                        limit=40, user_cap=10**6, assistant_cap=10**6,
                    )
                    cdict["ts"] = time.time()

                _mutate_chat_context(ctx.chat_id, _persist_direct_session)
            except Exception as _persist_exc:
                _direct_log.warning(
                    "[Direct] session persist failed (chat=%s): %s",
                    ctx.chat_id, _persist_exc,
                )
        # A1: an abort-during-pause signals through the pause gate, not the
        # run abort event — the run still ends as "aborted".
        _dt_sr = str(getattr(_dt_result, "stop_reason", "") or "") if _dt_result is not None else ""
        _direct_stop_reason = (
            "aborted" if (_aborted() or _pause_aborted)
            else ("error" if _direct_had_err
                  else (_dt_sr if _dt_sr in ("max_tool_rounds", "length", "verification_required_after_write") else "completed"))
        )
        if getattr(ctx, "phase_timer", None) is not None and not ctx.phase_timer.is_ended("direct_chat"):
            ctx.phase_timer.end("direct_chat", status=_direct_stop_reason)
        # SEND-FILE (direct mode): a file the model wrote in this run can be
        # queued with send_file, or auto-picked when exactly one deliverable
        # exists. The gateway uploads it before the done frame.
        if (_direct_stop_reason == "completed"
                and _dt_result is not None
                and str((getattr(ctx, "settings", {}) or {}).get("source") or "").startswith("telegram")):
            try:
                from core.send_files import choose_deliverables as _choose_sf
                _deliver_files = _choose_sf(
                    getattr(_dt_result, "send_files", []),
                    getattr(_dt_result, "written_files", []),
                    str(getattr(ctx, "workspace", "") or ""))
            except (ImportError, TypeError, ValueError):
                _deliver_files = list(getattr(_dt_result, "send_files", []))
            for _sfp in _deliver_files:
                _direct_log.info("[SEND-FILE] direct delivery: %s", _sfp)
                yield await ctx.emit({
                    "type": "send_file",
                    "path": _sfp,
                    "workspace": str(getattr(ctx, "workspace", "") or ""),
                })
        yield await ctx.emit(ctx.done_event(round(time.time() - ctx.t_total, 1), _direct_stop_reason, **stop_detail_extra(ctx), **ctx.collect_done_metrics()))
        spawn(_refresh_judge_keepalive())
        if (ctx.settings.get("pin_direct_after_response", False)
                and _direct_stop_reason == "completed"
                and not _direct_had_err):
            global _LAST_DIRECT_PINNED_MODEL
            _prev_pinned = _LAST_DIRECT_PINNED_MODEL
            _LAST_DIRECT_PINNED_MODEL = _direct_model

            async def _pin_direct_bg():
                global _LAST_DIRECT_PINNED_MODEL
                try:
                    if _prev_pinned and _prev_pinned != _direct_model:
                        from backend.llama_client import manager as _unpin_mgr
                        await _unpin_mgr.unpin(_prev_pinned)
                    # Reuse the slot's active ctx when already running (e.g.
                    # after PRE-FLIGHT-CTX-DOWN) so pinning flips the flag in
                    # place instead of triggering a doomed ctx-upgrade reload.
                    _pin_ctx = ctx.get_num_ctx(_direct_model, "direct")
                    try:
                        from backend.llama_client import manager as _pin_mgr
                        _loaded_slot = _pin_mgr._find_loaded_sync(_direct_model)
                        if _loaded_slot is not None and getattr(_loaded_slot, "is_running", False):
                            _active_ctx = int(getattr(_loaded_slot, "_num_ctx", 0) or 0)
                            if _active_ctx > 0:
                                _pin_ctx = _active_ctx
                    except (ImportError, AttributeError, TypeError, ValueError) as _ctx_err:
                        _direct_log.debug("[Direct] active-slot ctx lookup skipped for %r: %s", _direct_model, _ctx_err)
                    await _bk_pin(_direct_model, num_ctx=_pin_ctx)
                except Exception as _pin_exc:
                    if _LAST_DIRECT_PINNED_MODEL == _direct_model:
                        _LAST_DIRECT_PINNED_MODEL = _prev_pinned
                    _direct_log.debug("[Direct] post-response pin failed for %r: %s", _direct_model, _pin_exc)
            spawn(_pin_direct_bg())
        run_count = ctx.increment_run_counter()
        def _observed(t):
            if t.exception():
                _direct_log.warning("background task failed: %s", t.exception())
        if getattr(ctx, "use_learned", False):
            _t_ratings = asyncio.create_task(run_peer_ratings(
                run_id=ctx.run_id,
                user_input=ctx.user_input,
                outputs={"direct": content},
                use_learned=ctx.use_learned,
                rating_mode="direct",
                has_images=bool(ctx.images),
            ))
            _t_ratings.add_done_callback(_observed)
        _t_soul = asyncio.create_task(ctx.maybe_trigger_soul_evolution(run_count))
        _t_soul.add_done_callback(_observed)
        return
