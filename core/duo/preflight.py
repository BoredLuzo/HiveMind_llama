"""Preflight helpers extracted from duo_runner.run_code_duo (1.4.x).

Pure move: the bodies are byte-identical, they were module-level already and
no closure state is involved. Moving them keeps the 6,700-line function
readable without touching its control flow.
"""
from __future__ import annotations
from pathlib import Path

from core.duo._pre_explore import _explore_extract_files
from core.duo_helpers import read_loop_key
from core.run_context import is_ctx_aborted
from hive_functions.loop_machine import AgentState, StopReason
import httpx
from vram.loader import _bk_load

import asyncio, logging, os, subprocess, time
from context.chat import (
    _load_chat_context, _save_chat_context,
)
from context.resume import _write_resume_block, _load_resume_block
from utils.tool import parse_tool_args as _parse_tool_args

logger = logging.getLogger("hivemind.duo")
_DUO_HEARTBEAT_KEY = "duo_heartbeat_seconds"
_DUO_HEARTBEAT_DEFAULT = 10
_FALLBACK_MODEL_PREFERENCE = (
    # MTP variants first (2026-09-15): the plain tags resolve to the same
    # GGUFs nowadays but WITHOUT the mtp/reasoning launch flags — a fallback
    # to "qwen3.5:4b" ran the coder without spec-decode and reasoning off.
    "qwen3.5:4b-mtp", "qwen3.5:2b-mtp", "qwen3.5:4b", "qwen3.5:2b-ud",
    "qwen3.5:2b", "lfm3:1.7b-qad", "lfm2.5:2.6b",
    "ministral:3b-instruct-2410", "gemma-4:e4b-it-obliterated", "qwen3.5:0.8b-ud",
)
BRIEFING_PLAN_ONLY = "plan-only"
BRIEFING_OFF = "off"


def _build_plan_pin_msg(_subtasks, _di, _n_items):
    """PLAN-PIN-DEDUP (2026-09-09): shared by the LLM and rule-fallback
    compression paths (was two identical inline block builds)."""
    if not (_subtasks and _di is not None and _n_items):
        return None
    _pin_lines = []
    for _pi, _pt in enumerate(_subtasks):
        if _pi < _di:
            _pin_lines.append(f"  {_pi+1}. ✓ {str(_pt)[:120]}")
        elif _pi == _di:
            _pin_lines.append(f"  {_pi+1}. → {str(_pt)[:120]}  ◀ YOU ARE HERE")
        else:
            _pin_lines.append(f"  {_pi+1}. ○ {str(_pt)[:120]}")
    if not _pin_lines:
        return None
    return f"[PLAN-PIN - current subtask {_di+1}/{_n_items}]" + chr(10) + chr(10).join(_pin_lines)


def _build_os_hint() -> str:
    """OS-HINT (2026-09-02): platform-specific run_bash guidance, appended to the
    coder system prompt. SHELL-FIX (2026-10-15): the hint names the shell
    run_bash will ACTUALLY use (settings.run_bash_shell / Git-Bash probe),
    not a hardcoded "Windows PowerShell" - auto-mode runs Git Bash whenever
    it is installed, and the old PS-only prompt sent PowerShell syntax into
    bash (live: Test-Path -> exit 2 -> identical retry loop)."""
    import sys as _sys
    try:
        from tools.handlers.exec_tools import _run_bash_shell_mode as _mode_fn
        _mode = _mode_fn()
    except ImportError:
        _mode = "powershell" if _sys.platform == "win32" else "bash"
    from tools.handlers.exec_tools import shell_os_hint
    return shell_os_hint(_mode, _sys.platform)


def _read_hb_interval(settings: dict | None) -> int:
    try:
        _iv = int((settings or {}).get(_DUO_HEARTBEAT_KEY, _DUO_HEARTBEAT_DEFAULT) or _DUO_HEARTBEAT_DEFAULT)
        return max(3, _iv)
    except (AttributeError, TypeError, ValueError):
        return _DUO_HEARTBEAT_DEFAULT


# PREFILL-METER LOG DISCOVERY (F4 deep audit 2026-11-07): slot logs are
# timestamped `llama_server_{port}_{YYYYMMDD-HHMMSS}.log` (SLOT-LOG-ROTATION
# 2026-10-09) and live in <repo>/logs — the old fixed
# `llama_server_{port}.log` path (which also pointed at core/logs, not
# <repo>/logs) never matched, so the meter always returned None. Discovery
# globs the port's rotated logs and takes the newest by mtime, cached for
# 30 s like agentic_tool_loop._diag_newest_slot_log (glob+stat per port is
# not free and the newest file is stable for the whole server run).
_PREFILL_LOG_TTL = 30.0  # seconds
_PREFILL_LOG_TAIL_BYTES = 65536
_PREFILL_LOG_CACHE: dict[tuple[str, int], tuple[float, Path | None]] = {}


def _prefill_logs_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "logs"


def _newest_slot_log(logs_dir: Path, port: int) -> Path | None:
    """SYNC helper — the caller MUST run it via ``asyncio.to_thread``.

    Newest ``llama_server_{port}_*.log`` in logs_dir by mtime (ties broken by
    name for determinism); None when the dir is missing/empty for the port.
    """
    try:
        _cands = sorted(logs_dir.glob(f"llama_server_{int(port)}_*.log"),
                        key=lambda f: (f.stat().st_mtime, f.name))
    except OSError:
        return None
    return _cands[-1] if _cands else None


def _read_slot_log_tail(path: Path,
                        nbytes: int = _PREFILL_LOG_TAIL_BYTES) -> tuple[float, str]:
    """SYNC helper — the caller MUST run it via ``asyncio.to_thread``.

    TAIL-READ (2026-11-07 audit): readlines() pulled the WHOLE slot log
    (hundreds of MB after a long run) synchronously in the event loop every
    heartbeat (~10 s while streaming). The newest progress line is always in
    the last few KB; a bounded read is enough. Returns (mtime, decoded tail).
    """
    _mtime = path.stat().st_mtime
    with path.open("rb") as _f:
        _f.seek(0, 2)
        _f.seek(max(0, _f.tell() - nbytes))
        return _mtime, _f.read(nbytes).decode("utf-8", errors="replace")


async def _llama_prefill_progress(port, *, logs_dir=None) -> dict | None:
    """PREFILL-METER (2026-09-20): tail the coder slot's llama-server log for
    the newest prompt-processing progress line and interpolate forward from
    it (llama.cpp only logs once per 1024-token batch — on a 40 tok/s Vulkan
    slot that is one line per ~25s, which read raw looked useless). The file
    mtime gives the line's age, the line itself gives total (n/progress) and
    rate, so the meter moves smoothly between log flushes. Returns None for
    small prompts (<3k tokens — they finish before the first log line and
    the plain elapsed counter is the better UI) and while decoding.

    F4 (2026-11-07): async — the glob/discovery (30 s cache per
    (logs_dir, port)) and the bounded tail read both run via
    asyncio.to_thread, so the heartbeat loop never does blocking I/O.
    A "no log yet" result is cached for the same TTL (server start creates
    the file within seconds; at worst the meter is blind for one 30 s
    window — the same trade-off agentic_tool_loop makes).
    """
    if not port:
        return None
    try:
        import re as _re
        _logs = Path(logs_dir) if logs_dir is not None else _prefill_logs_dir()
        _key = (str(_logs), int(port))
        _now = time.time()
        _cached = _PREFILL_LOG_CACHE.get(_key)
        if _cached is None or _now - _cached[0] >= _PREFILL_LOG_TTL:
            _lp = await asyncio.to_thread(_newest_slot_log, _logs, int(port))
            _PREFILL_LOG_CACHE[_key] = (_now, _lp)
        else:
            _lp = _cached[1]
        if _lp is None:
            return None
        _mtime, _txt = await asyncio.to_thread(_read_slot_log_tail, _lp)
        _lines = _txt.splitlines()[-60:]
        for _ln in reversed(_lines):
            if "prompt eval time" in _ln or "        eval time" in _ln:
                # newest completed task already passed prefill → decode phase
                return None
            _m = _re.search(
                r"prompt processing, n_tokens =\s*(\d+), progress = ([\d.]+),"
                r" t =\s*[\d.]+ s / ([\d.]+) tokens per second",
                _ln,
            )
            if _m:
                _n = int(_m.group(1))
                _prog = float(_m.group(2))
                _tps = float(_m.group(3))
                if _prog <= 0.0 or _prog >= 0.999 or _tps <= 1.0:
                    return None
                _total = _n / _prog
                if _total < 3000:
                    return None
                _age = time.time() - _mtime
                if _age > 45.0:
                    # log silent for 45s+ → not actively prefilling
                    return None
                _est_n = min(_total, _n + max(0.0, _age) * _tps)
                return {"n": int(_est_n),
                        "total": int(_total),
                        "progress": min(0.995, _est_n / _total),
                        "tps": _tps}
        return None
    except Exception:
        return None


async def _await_with_hb(
    coro_factory,
    *,
    timeout: float,
    emit_fn,
    label: str = "Model",
    interval: float = 10.0,
):


    _task = asyncio.create_task(coro_factory())
    _t0 = time.monotonic()
    try:
        while True:
            _elapsed = time.monotonic() - _t0
            _el = int(_elapsed)
            try:
                await emit_fn({"type": "status", "content": f"⏳ {label} … ({_el}s)"})
            except Exception as exc:
                logger.debug("[preflight] progress status emit skipped: %s", exc)
            _rem = timeout - _elapsed
            if _rem <= 0:
                raise asyncio.TimeoutError()
            _done, _pending = await asyncio.wait(
                {_task}, timeout=min(interval, _rem)
            )
            if _done:
                return _task.result()
    finally:
        if not _task.done():
            _task.cancel()
            await asyncio.gather(_task, return_exceptions=True)


def _park_on_disconnect(
    *,
    ctx,
    loop_items=None,
    di=None,
    done_tasks=None,
    written_files=None,
    explore_ctx="",
    ws_str="",
    n_items=0,
):
    if ctx.chat_id is None:
        return
    try:
        _rem: list = []
        if isinstance(loop_items, list) and isinstance(di, int) and 0 <= di < len(loop_items):
            _rem = [{"title": str(t)} for t in loop_items[di:]]
        if _rem:
            _write_resume_block(
                chat_id=ctx.chat_id,
                workspace=str(ws_str or ""),
                chunks_total=int(n_items or 0),
                chunks_done=list(done_tasks or []),
                chunks_remaining=_rem,
                written_files=list(written_files or []),
                last_summary=" | ".join(str(t) for t in (done_tasks or [])),
                plan_msgs=[],
                explore_ctx=str(explore_ctx or ""),
                halt_reason="disconnect",
            )
        _save_chat_context(ctx.chat_id, {
            **(_load_chat_context(ctx.chat_id) or {}),
            "last_run": {
                "task": str(getattr(ctx, "user_input", ""))[:8000],
                "stop_reason": "disconnect",
                "written_files": sorted(set(written_files or []))[:50],
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "success": False,
            },
        })
        logger.warning(
            "[DISCONNECT-PARK] Run parked chat=%s chunks_remaining=%d written_files=%d halt_reason=disconnect",
            ctx.chat_id, len(_rem), len(list(written_files or [])),
        )
        try:
            from infra.notify import notify
            notify(
                "HiveMind — Run interrupted (browser closed)",
                f"chat={ctx.chat_id}, {len(list(written_files or []))} file(s) written. "
                "Send a message to continue.",
                dedup_sig=f"interrupt:{ctx.chat_id}",
            )
        except Exception as exc:
            logger.debug("[DISCONNECT-PARK] notify skipped: %s", exc)
        logger.warning(
            "\n" + "=" * 62 + "\n"
            + "  BROWSER CLOSED — RUN PARKED\n"
            + f"  chat={ctx.chat_id} | files_written={len(list(written_files or []))} | chunks_remaining={len(_rem)}\n"
            + "  Resume: open the chat and send a message to continue.\n"
            + "=" * 62
        )
    except Exception as _park_err:
        logger.warning("[DISCONNECT-PARK] Park failed: %s", _park_err)


def _build_touched_context(msgs: list, touched_paths: set) -> str:
    """Extract file contents for touched files from Pre-Explore messages via forward-pass."""
    _path_contents: dict[str, str] = {}
    _pending_path = ""
    for _m in msgs:
        if _m.get("role") == "assistant" and "tool_calls" in _m:
            _pending_path = ""
            for _tc in _m.get("tool_calls", []):
                _args = _parse_tool_args(_tc.get("function", {}).get("arguments", {}))
                _tp = _args.get("path", "").replace("\\", "/").lower()
                for _t in touched_paths:
                    if _t in _tp or _tp in _t:
                        _pending_path = _t
                        break
                if _pending_path:
                    break
        elif _m.get("role") == "tool" and _m.get("name") == "read_file" and _pending_path:
            _content = str(_m.get("content", ""))
            if _content.strip():
                _path_contents[_pending_path] = _content[:3000]
            _pending_path = ""
    if not _path_contents:
        return ""
    _blocks = []
    for _p in sorted(_path_contents.keys()):
        _blocks.append(f"### {_p}\n```\n{_path_contents[_p]}\n```")
    return "\n\n## Relevant Files (touched by task)\n\n" + "\n\n".join(_blocks)


def _drain_thinking_rescue(duo_loop) -> list:


    if duo_loop is None:
        return []
    _events = list(getattr(duo_loop, "_pending_events", []) or [])
    duo_loop._pending_events.clear()
    _th = getattr(duo_loop, "_dr_thinking_parts", []) or []
    if _th:
        logger.warning(
            "[DUO] Tool round aborted — %d thinking chunks (%d chars) kept in memory",
            len(_th), sum(len(t) for t in _th),
        )
    return _events


def _build_dtool_base(system_content, explore_history, plan_content, bridge_msg):
    """Build the initial coder tool-loop message list.

    Guarantees exactly 1 system message at index 0.
    """
    if plan_content:
        logger.warning(
            "[PLAN-INJECT] bridge branch: plan injected into coder context (%d chars)",
            len(plan_content),
        )
    else:
        logger.warning("[PLAN-INJECT] bridge branch: NO plan present (empty/None)")
    return [
        {"role": "system", "content": system_content},
        *explore_history,
        *([{"role": "assistant", "content": f"[IMPLEMENTATION PLAN]\n{plan_content}"}]
          if plan_content else []),
        bridge_msg,
    ]


def _resolve_fallback_model(preferred: str, exclude_mdl: str = "", num_ctx: int = 8192) -> str | None:
    """Robust fallback-model resolver (2026-09-07).

    Live finding: duo_coder_fallback_model pointed at a non-installed model
    (qwen3.5:4b-ud was missing) → the planner AND coder fallback both hit a
    dead end and the run ended although other small models were available.
    This checks preferred for existence + can_fit first, then falls back
    deterministically to the first installed, loadable candidate model.
    """
    try:
        from backend.llama_models import resolve_model_path as _resolve_path, list_available_models as _list_avail
        from backend.llama_server_manager import manager as _lsm_fb
    except (ImportError, AttributeError):
        return preferred
    try:
        _avail = set(_list_avail() or [])
    except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
        _avail = set()

    _cands: list[str] = []
    if preferred and preferred != exclude_mdl:
        _cands.append(preferred)
    for _m in _FALLBACK_MODEL_PREFERENCE:
        if _m not in _cands and _m != exclude_mdl:
            _cands.append(_m)
    for _m in _cands:
        try:
            if not _resolve_path(_m):
                continue
        except Exception:
            continue
        try:
            if not _lsm_fb.can_fit(_m, num_ctx).ok:
                continue
        except Exception as exc:
            logger.debug("[preflight] fallback can_fit skipped for %s: %s", _m, exc)
        return _m
    if _avail:
        try:
            from backend.llama_vram_table import vram_of as _vram_of_fb
            for _m in sorted(_avail, key=lambda x: _vram_of_fb(x)):
                if _m == exclude_mdl or _m in _cands:
                    continue
                try:
                    if _resolve_path(_m) and _lsm_fb.can_fit(_m, num_ctx).ok:
                        return _m
                except Exception as exc:
                    logger.debug("[preflight] fallback candidate %s skipped: %s", _m, exc)
        except Exception as exc:
            logger.debug("[preflight] fallback model scan skipped: %s", exc)
    return None


def _distilled_execution_steps(subtasks=None, plan_content: str = "",
                               max_chars: int = 8000) -> str:
    """Coder-facing step list: concrete steps, never planner scaffolding.

    PLAN-CONTRACT (2026-11-04): the coder must execute the user's plan, not
    analyze a planner's markdown ("## Plan / ### Open Tasks") or its
    reasoning as if it came from another model. Structured subtasks win; a
    raw plan is stripped of its headings before it reaches the coder.
    """
    steps = [str(s).strip() for s in (subtasks or []) if str(s).strip()]
    if steps:
        return "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))[:max_chars]
    out: list[str] = []
    for _ln in str(plan_content or "").splitlines():
        _s = _ln.strip()
        if not _s:
            continue
        _low = _s.lower()
        if _s.startswith("#") or _low.startswith(
                ("completed tasks", "open tasks", "plan:", "risk")):
            continue
        out.append(_s.lstrip("-* ").strip())
    return "\n".join(out)[:max_chars]


def _inject_plan_into_coder_msgs(dtool_msgs, plan_result, *, chunking: bool, is_first_outer_round: bool):
    # PLAN-CONTRACT (2026-11-04): no planner-formatted plan at every coder
    # start. Chunked runs already carry the step list via build_chunk_context;
    # later outer rounds already have the plan in history. The first
    # non-chunked coder round gets a distilled, user-role execution plan.
    if chunking:
        logger.info("[PLAN-INJECT] skipped: chunk context carries the step list")
        return False
    if not is_first_outer_round:
        logger.info("[PLAN-INJECT] skipped: plan already in the round history")
        return False
    if plan_result is None:
        return False
    # PLAN-DEDUP (2026-11-21): non-chunked thinking-planner runs already embed
    # the distilled execution plan inside `_coder_input` via
    # `core/duo_round_input.py`. Do not append a second duplicate user message.
    if any(
        isinstance(m, dict) and "[YOUR EXECUTION PLAN" in str(m.get("content") or "")
        for m in (dtool_msgs or [])
    ):
        logger.info("[PLAN-INJECT] skipped: execution plan already present in messages")
        return False
    _body = _distilled_execution_steps(
        getattr(plan_result, "subtasks", None),
        getattr(plan_result, "plan_content", "") or "",
    )
    if not _body:
        logger.warning("[PLAN-INJECT] skipped: no concrete plan steps")
        return False
    logger.warning(
        "[PLAN-INJECT] distilled execution plan injected (%d chars)",
        len(_body))
    dtool_msgs.append({
        "role": "user",
        "content": ("[YOUR EXECUTION PLAN — already decided. Execute it; "
                    "do not re-plan, restate or summarize it.]\n" + _body),
    })
    return True


def _est_tokens(text: str, model: str = "") -> int:
    chars = len(str(text or ""))
    if not chars:
        return 0
    try:
        from core.budgets import cpt_for as _cpt_for
        cpt = float(_cpt_for(model) or 0)
    except (ImportError, AttributeError, TypeError, ValueError):
        cpt = 0.0
    if cpt <= 0:
        cpt = 3.92
    return int(chars / cpt)


def coder_briefing_text(thinking: str, plan_content: str = "",
                        subtasks: list | None = None,
                        settings: dict | None = None,
                        model: str = "") -> tuple[str, str, int]:
    """(text_for_coder, mode, tokens) for the plan briefing.

    PLAN-CONTRACT (2026-11-04): the coder never gets the planner's reasoning
    or planner-markdown scaffolding. It gets the concrete steps, numbered.
    `thinking`/`settings` stay in the signature for callers, but are
    deliberately unused (the reasoning stays in the planner/UI).
    """
    body = _distilled_execution_steps(subtasks, plan_content)
    if not body:
        return "", BRIEFING_OFF, 0
    return body, BRIEFING_PLAN_ONLY, _est_tokens(body, model)


def _build_plan_anchor_text(subtasks: list, plan_tracker, plan_content: str = "") -> str:
    # FULL PLAN (2026-10-04, user decision, translated: "600 is too little,
    # the finished plan must be passed along as a whole"): the anchor is the ONLY part of
    # the plan that survives compression (verified in
    # tests/test_compression_plan_survival.py), so the COMPLETE plan body
    # rides along - no truncation. The anchor is re-injected verbatim, so
    # every visual detail the planner wrote stays with the coder.
    # Trade-off, accepted: a large plan keeps the compressed context large
    # (planner max_tokens=8000 -> worst case ~30KB plan text).
    _base = ""
    if subtasks:
        _base = ", ".join(str(t) for t in subtasks)
    elif plan_tracker is not None and getattr(plan_tracker, "total", 0) > 0:
        _anchor_steps = []
        _pt_plan = getattr(plan_tracker, "_plan", None)
        for _aps in (getattr(_pt_plan, "steps", None) or []):
            _aps_paths = ", ".join(getattr(_aps, "expected_paths", []) or []) or "?"
            _anchor_steps.append(
                f"step {getattr(_aps, 'id', '?')}: {getattr(_aps, 'intent', '') or ''} → {_aps_paths}"
            )
        _base = "; ".join(_anchor_steps)
    _plan = str(plan_content or "").strip()
    if _plan:
        _base = (_base + "\nPLAN:\n" + _plan) if _base else ("PLAN:\n" + _plan)
    return _base


def _strip_stale_ctx_notices(msgs: list) -> list:
    """COMPRESS-CLEANUP-FIX (2026-08-31): removes stale CTX warning user
    messages from the message list.

    Live finding: after a compression, the "[RUNTIME NOTICE] [CTX CRITICAL:
    ~85% full] ... Stop reading new files. Complete current edits and call
    task_complete." message injected before the compression stayed at the
    tail. The context had just been shrunk to ~15% — the warning contradicted
    the fresh state and pushed the coder to a premature task_complete
    (-> loop_detected stop a few rounds after the compression).

    ONLY user/system messages with the CTX markers are removed; tool/coder
    messages stay untouched.
    """
    _markers = ("[RUNTIME NOTICE]", "[CTX CRITICAL:", "[CTX: ~", "[CTX:")
    return [
        m for m in msgs
        if not (
            m.get("role") in ("user", "system")
            and any(str(m.get("content") or "").startswith(_mk) for _mk in _markers)
        )
    ]


def _apply_thinking_kwargs(payload, profile, thinking, coder_tool_think, settings=None):
    """Apply preserve_thinking, enable_thinking, and reasoning_effort kwargs to payload."""
    from core.model_sampling import (
        normalize_reasoning_effort,
        resolve_reasoning_effort,
        set_disabled_reasoning_effort,
    )
    _mdl = str(payload.get("model") or "")
    _user_eff = normalize_reasoning_effort((settings or {}).get("reasoning_effort"))
    _eff_think = bool(thinking and coder_tool_think) and _user_eff != "none"
    if not _eff_think:
        if _user_eff == "none":
            payload["thinking"] = False
            payload["thinking_budget"] = 0
        ctk = payload.setdefault("chat_template_kwargs", {})
        ctk["enable_thinking"] = False
        ctk.pop("preserve_thinking", None)
        set_disabled_reasoning_effort(payload, _mdl, empty_keeps_none=True)
        return payload
    _eff = resolve_reasoning_effort(
        settings, profile, thinking=True, model_name=_mdl,
    )
    if _eff and _eff != "none":
        payload["reasoning_effort"] = _eff
    else:
        payload.pop("reasoning_effort", None)
    ctk = payload.setdefault("chat_template_kwargs", {})
    ctk["enable_thinking"] = True
    if (profile or {}).get("preserve_thinking") and thinking:
        ctk["preserve_thinking"] = True
    return payload


async def _auto_push_after_commit(ws_str: str) -> str:
    """AUTO-PUSH after a successful hivemind commit.

    Delegates to git_tools.push_after_commit (panel toggle + credential gate
    live there); a failure only debug-logs, never raises into the run.
    Lives in preflight so core.duo_finalize does not have to back-import the
    runner module.
    """
    try:
        from hive_functions.git_tools import push_after_commit as _pap
        return await _pap(ws_str)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError,
            AttributeError, asyncio.TimeoutError, httpx.HTTPError,
            subprocess.SubprocessError) as _push_err:
        logger.debug("[AUTO-PUSH] skipped: %s", _push_err)
        return ""


async def _auto_commit_chunk(user_input: str, subtask: str, workspace: str,
                             git_enabled: bool, files: list[str] | None = None,
                             commit_allowed: bool = True) -> str:


    if not git_enabled or not workspace:
        return ""
    # EMPTY-FILELIST (2026-11-04): a chunk with no writes has nothing to
    # commit; the scoped commit funnel refuses a call without a file list,
    # so do not turn that into a user-visible "no file list" note.
    if files is not None and not files:
        return ""
    # COMMIT-GATE (2026-10-14, security fix): a run without an explicit
    # workspace (and without a chat session carrying one) must never commit
    # anywhere - the gravSandbox incident: a stray API run landed in
    # "last used" and swept 1186 files into a commit.
    if not commit_allowed:
        logger.warning(
            "[AUTO-COMMIT] skipped: run has no explicit workspace and no chat "
            "session workspace - committing is disabled for this run")
        return "ℹ️ auto-commit skipped: run has no explicit workspace (commit-gated)"
    try:
        from hive_functions.git_tools import auto_commit_block_reason as _acb_reason
        _block = _acb_reason(workspace)
    except Exception:
        _block = ""
    if _block:
        logger.info("[AUTO-COMMIT] skipped: %s", _block)
        return f"ℹ️ auto-commit skipped: {_block}"
    try:
        from hive_functions.git_tools import (
            exec_git_commit, exec_git_squash_checkpoints, _git_prefix,
        )
        # PREFIX (unified 2026-11-03): the same read-fallback lived here AND
        # in duo_runner; git_tools._git_prefix is the one implementation
        # (live settings read, "hivemind:" fallback on any failure).
        _label = (subtask or user_input or "workspace")[:60]
        _message = f"{_git_prefix()} {_label}"

        _fold_out = await exec_git_squash_checkpoints(_message, workspace,
                                                      files=files or None)
        if _fold_out.startswith(("✅", "❌")):
            return _fold_out

        _out = await exec_git_commit(message=_message, workspace=workspace,
                                     files=files or None)
        if _out.startswith(("ℹ️", "⚠️")):
            return ""
        return _out
    except Exception as _ac_err:
        logger.warning("[AUTO-COMMIT] failed: %s", _ac_err)
        return ""


def _git_checkpoints_enabled(ctx) -> bool:
    settings_map = getattr(ctx, "settings", None)
    if isinstance(settings_map, dict) and settings_map:
        return bool(settings_map.get("duo_git_checkpoints", False))
    try:
        from settings import load_settings as _ls
        return bool((_ls() or {}).get("duo_git_checkpoints", False))
    except (ImportError, OSError, TypeError, ValueError):
        return False


async def _git_checkpoint_at_chunk_start(ctx, _ws_str: str, _di: int,
                                         _n_items: int, subtask,
                                         run_files: list[str] | None = None) -> str:


    if not _ws_str or not _git_checkpoints_enabled(ctx):
        return ""
    # COMMIT-GATE (2026-10-14, security fix): chunk-start checkpoints run
    # `git add -A` by design - for a run without an explicit/chat workspace
    # that would sweep foreign (owner) changes into a run commit.
    if not getattr(ctx, "workspace_commit_allowed", True):
        logger.info(
            "[GIT-CHECKPOINT] skipped: run has no explicit/chat workspace "
            "(commit-gated) - a checkpoint here would sweep foreign changes")
        return ""
    try:
        from hive_functions.git_tools import exec_git_checkpoint as _gck
        if ctx.duo_config.git_autocommit:
            _label = f"chunk {_di + 1}/{_n_items}: {str(subtask)[:40] if subtask else 'no subtask'}"
        else:
            if getattr(ctx, "_git_session_cp_done", False):
                return ""
            _label = "session start"
        # RUN-SCOPED (2026-10-14): the checkpoint stages only the files THIS
        # run wrote so far - never `add -A` on the owner's dirty repo.
        _out = await _gck(_label, _ws_str,
                          files=list(run_files or []) or None)
        if _out and not ctx.duo_config.git_autocommit \
                and not _out.startswith("ℹ️"):
            ctx._git_session_cp_done = True
        return _out
    except Exception as _ck_err:
        logger.debug("[GIT-CHECKPOINT] skipped: %s", _ck_err)
        return ""


def _ld_setter(src_line: int = 0) -> None:
    import inspect as _insp
    _cf = _insp.currentframe()
    _caller_ln = _cf.f_back.f_lineno if (_cf is not None and _cf.f_back is not None) else 0
    logger.warning("[LD-SET] _loop_detected set at line %d (caller %d)",
                   src_line, _caller_ln)


def loop_detect_file_snapshot(ws_str: str, explore_ctx, pre_explore_msgs, written_files, contracts_raw) -> dict | None:
    try:
        from hive_functions.chunking import (
            build_file_signature as _bfs,
            normalize_resume_candidate_path as _nrcp,
        )
        _cands: set = set()
        for _wf in written_files or []:
            _cands.add(str(_wf))
        try:
            _cands.update(
                (_explore_extract_files(explore_ctx, pre_explore_msgs) or {}).keys()
            )
        except Exception as exc:
            logger.debug("[preflight] explore file extraction skipped: %s", exc)
        for _ct in (contracts_raw or []):
            if not isinstance(_ct, dict):
                continue
            for _e in (_ct.get("exports") or []):
                if isinstance(_e, dict):
                    _p = str(_e.get("path") or _e.get("file") or "")
                    if _p:
                        _cands.add(_p)
                elif isinstance(_e, str) and _e.strip():
                    _cands.add(_e.strip())
        _out: dict = {}
        for _cp in _cands:
            _np = _nrcp(_cp, Path(ws_str))
            if not _np:
                continue
            _sig = _bfs(_np)
            if _sig:
                _out[_np] = _sig
        return _out
    except Exception as _ld_err:
        logger.debug("[LOOP-DETECT] File snapshot failed: %s", _ld_err)
        return None


async def warm_workers_after_run(slots: list, coder_mdl: str,
                                 pin: bool = False) -> None:
    try:
        from backend.llama_server_manager import manager as _lsm_aw
    except ImportError as _imp_err:
        logger.debug("[DUO] after-run worker warmup skipped: %s", _imp_err)
        return
    try:
        await _lsm_aw.evict(coder_mdl)
    except Exception as _ev_err:
        logger.debug("[DUO] after-run coder evict skipped: %s", _ev_err)
    for _wsk in slots:
        _mdl = str(_wsk.get("model", ""))
        _wctx = int(_wsk.get("num_ctx") or _wsk.get("ctx") or 16384)
        try:
            await _lsm_aw.ensure_loaded(
                _mdl,
                num_ctx=_wctx,
                n_parallel=int(_wsk.get("n_parallel", 1) or 1),
            )
            if pin and _mdl:
                from vram.loader import _bk_pin
                await _bk_pin(_mdl, num_ctx=_wctx)
        except Exception as _err:
            if isinstance(_err, (
                GeneratorExit,
                asyncio.CancelledError,
                KeyboardInterrupt,
                SystemExit,
            )):
                raise
            logger.debug(
                "[DUO] Suppressed error at after-run worker warmup: %s",
                _err, exc_info=True
            )


async def unpin_duo_models(ctx, pinned: list, ka: str) -> None:
    # REPIN RACE FIX (2026-11-01): unpinning a model that is no longer loaded
    # (e.g. evicted by duo_coder_after_run=evict) must be a no-op, and active
    # models must be unpinned in place rather than re-loaded via _bk_load at
    # profile default ctx (which caused a redundant kill+reload when the coder
    # ran with a smaller or different ctx).
    try:
        from backend.llama_server_manager import manager as _lsm_unpin
        from backend.llama_compat import _parse_keep_alive
    except ImportError:
        _lsm_unpin = None
        _parse_keep_alive = None
    _use_in_place = (
        _lsm_unpin is not None
        and hasattr(_lsm_unpin, "unpin")
        and hasattr(_lsm_unpin, "get_port_for")
        and _parse_keep_alive is not None
    )
    _ka_secs = _parse_keep_alive(ka) if (_use_in_place and _parse_keep_alive is not None) else 0.0
    for _um in pinned:
        try:
            if _use_in_place and _lsm_unpin is not None:
                if _lsm_unpin.get_port_for(_um) is None:
                    logger.debug(
                        "[DUO] unpin skipped for %s - not loaded anymore "
                        "(evicted after run)", _um)
                    continue
                if _ka_secs == 0:
                    await _lsm_unpin.evict(_um)
                elif _ka_secs > 0:
                    await _lsm_unpin.unpin(_um, keep_alive_seconds=_ka_secs)
                # _ka_secs < 0 means permanent keep-alive ("-1"): leave pinned in place.
            else:
                await _bk_load(_um, keep_alive=ka, num_ctx=ctx.get_num_ctx(_um))
        except Exception as _err:
            if isinstance(_err, (
                GeneratorExit,
                asyncio.CancelledError,
                KeyboardInterrupt,
                SystemExit,
            )):
                raise
            logger.debug(
                "[DUO] Suppressed error at unpin keep-alive: %s",
                _err, exc_info=True
            )


def calib_est_tokens(real_prompt_tokens: list, est_at_real: list, raw_est: int) -> int:
    """REAL-CALIBRATED (2026-09-20): scale the chars/4 estimate
    with the last measured prompt_tokens ratio — the raw
    estimate ran ~9% under the real prompt on some models."""
    if real_prompt_tokens[0] > 0 and est_at_real[0] > 0:
        return int(real_prompt_tokens[0] * (raw_est / max(1, est_at_real[0])))
    return raw_est


async def keepalive_vision(vis_mdl: str) -> None:
    try:
        from backend.llama_server_manager import manager as _kvm
        await _kvm.touch_if_loaded(vis_mdl)
    except Exception as exc:
        logger.debug("[preflight] vision keepalive touch skipped: %s", exc)


async def emit_chunk_planner_heartbeat(ctx, hb_queue, hb_stop, planner_model: str) -> None:
    _elapsed = 0
    await asyncio.sleep(1.0)
    while not hb_stop.is_set() and not is_ctx_aborted(ctx):
        if hb_stop.is_set() or is_ctx_aborted(ctx):
            break
        _elapsed += 1
        try:
            # put_nowait: never blocks; raises QueueFull if maxsize
            # hit (slow consumer) — silently drop, keep looping.
            hb_queue.put_nowait({
                "type": "planner_thinking",
                "elapsed": _elapsed,
                "model": planner_model,
            })
        except asyncio.QueueFull:
            pass  # consumer can't keep up — drop heartbeat
        except Exception:
            break
        await asyncio.sleep(1.0)


def write_pre_loop_resume(ctx, ws_str: str, explore_ctx, done_tasks: list, written_files: list, halt_reason: str = "hard_stop", pending_send_files: list | None = None) -> None:
    try:
        if ctx.chat_id and not _load_resume_block(ctx.chat_id):
            _write_resume_block(
                chat_id=ctx.chat_id,
                workspace=ws_str,
                chunks_total=1,
                chunks_done=done_tasks,
                chunks_remaining=[{"title": ctx.user_input}],
                written_files=written_files,
                last_summary=" | ".join(done_tasks),
                plan_msgs=[],
                explore_ctx=explore_ctx,
                halt_reason=halt_reason,
                pending_send_files=list(pending_send_files or []),
            )
    except Exception as _rl_err:
        if isinstance(_rl_err, (GeneratorExit, asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
            raise
        logger.warning("[PRE-LOOP-RESUME] Write failed: %s", _rl_err)


def halt_with_resume(ctx, ws_str: str, explore_ctx, done_tasks: list, written_files: list, di: int, loop_items: list, n_items: int, halt_reason: str, pending_send_files: list | None = None) -> None:
    _rem_halt = [{"title": str(t)} for t in loop_items[di:]]
    if ctx.chat_id and _rem_halt:
        _write_resume_block(
            chat_id=ctx.chat_id,
            workspace=ws_str,
            chunks_total=n_items,
            chunks_done=done_tasks,
            chunks_remaining=_rem_halt,
            written_files=written_files,
            last_summary=" | ".join(done_tasks),
            plan_msgs=[],
            explore_ctx=explore_ctx,
            halt_reason=halt_reason,
            pending_send_files=list(pending_send_files or []),
        )


async def plan_emit_fn(plan_event_q, event: dict) -> None:
    await plan_event_q.put(event)


def plan_aborted_fn(ctx) -> bool:
    # A timed-out benchmark run is aborted by chat id; the planner must stop
    # too, or it keeps the model busy while the next harness starts.
    return is_ctx_aborted(ctx)


async def plan_heartbeat_fn(plan_event_q, planner_hb_queue) -> None:
    # Drain planner heartbeat queue into the event bridge
    while not planner_hb_queue.empty():
        try:
            _hb = planner_hb_queue.get_nowait()
            await plan_event_q.put(_hb)
        except asyncio.QueueFull:
            pass


async def inloop_plan_emit_fn(inloop_event_q, event: dict) -> None:
    try:
        inloop_event_q.put_nowait(event)
    except asyncio.QueueFull:
        pass


async def evict_model_handler(ctx, model: str) -> None:
    if not ctx.duo_config.evict_on_pause:
        return
    try:
        from backend.llama_server_manager import manager as _lsm_pause
        await _lsm_pause.evict(model)
        await ctx.emit({"type": "status", "content": "💤 Model unloaded from VRAM during pause."})
    except Exception as _evict_err:
        logger.warning(f"evict_on_pause failed: {_evict_err}")


async def stuck_handler(tn, ta, tr, *, ctx, ws_str: str, total_tool_rounds: int,
                        read_counts: dict, last_write_round: int,
                        round_wrote_file: bool, ld_setter):
    loop_detected = False  # set on the stuck branches, returned on every path
    if tn == "run_bash":
        ctx.exec_ctrl.transition(AgentState.VERIFY)
        # STUCK-SIGNATURE (2026-09-16): record the COMMAND
        # together with the result. Different verification
        # commands all return "[run_bash: exit 0 — no output]"
        # (successful checks are silent!) — result-only
        # signatures flagged that as a stuck loop (live: 3
        # different file checks killed the run).
        ctx.exec_ctrl.record_output(
            str(tr) + "\n[cmd] " + str((ta or {}).get("cmd", ""))[:200],
            tool_name="run_bash",
        )
        from utils.tool import run_bash_failed as _run_bash_failed
        _bash_failed = _run_bash_failed(str(tr))
        _note_vf = getattr(ctx.exec_ctrl, "note_verify_result", None)
        _vf_streak = _note_vf(_bash_failed, str(tr)) if callable(_note_vf) else 0
        if ctx.exec_ctrl.is_stuck() or _vf_streak >= ctx.exec_ctrl.max_repeats:
            _repeat_n = _vf_streak if _vf_streak >= ctx.exec_ctrl.max_repeats else ctx.exec_ctrl.max_repeats
            await ctx.emit({"type": "token", "content": f"\n⚠ [Until-Finished] Same test output {_repeat_n}× — no progress. Declaring blocker and stopping.\n"})
            ld_setter(2610 if _vf_streak >= ctx.exec_ctrl.max_repeats and not ctx.exec_ctrl.is_stuck() else 2604)
            loop_detected = True
            ctx.exec_ctrl.abort(StopReason.STUCK_IN_LOOP)
            return True, loop_detected, last_write_round, round_wrote_file
    elif tn in ("patch_file", "edit_file"):
        read_counts.clear()
        last_write_round = total_tool_rounds
        ctx.exec_ctrl.transition(AgentState.VERIFY)
        # Failed/blocked edits (e.g. READ_REQUIRED) must not
        # count as progress. 2x BLOCKED + 1x successful edit = "3x identical"
        from tools.errors import tool_call_failed as _tcf_stuck
        if not _tcf_stuck(tr, tn):
            round_wrote_file = True
            # — false-positive stop in chunk 4 with 2/8 chunks done.
            ctx.exec_ctrl.reset_stuck_detection()
        if ctx.exec_ctrl.is_stuck():
            await ctx.emit({"type": "token", "content": f"\n⚠ [Until-Finished] Same {tn} on same file {ctx.exec_ctrl.max_repeats}× — no progress. Declaring blocker and stopping.\n"})
            ld_setter(2623); loop_detected = True
            ctx.exec_ctrl.abort(StopReason.STUCK_IN_LOOP)
            return True, loop_detected, last_write_round, round_wrote_file
    elif tn == "read_file":
        _raw_fp = str(ta.get("path", "") or "")
        _batch_fp = ta.get("paths") if isinstance(ta, dict) else None
        if isinstance(_batch_fp, list) and _batch_fp:
            _raw_fp = ",".join(
                sorted({str(x).strip() for x in ([_raw_fp, *_batch_fp] if _raw_fp else _batch_fp) if str(x or "").strip()})
            )
        fp = os.path.normcase(os.path.normpath(_raw_fp)).replace("\\", "/")
        for _pfx in (
            (os.path.normcase(os.path.normpath(ws_str or "")).replace("\\", "/") + "/"),
            "/workspace/",
            "./",
        ):
            if fp.startswith(_pfx):
                fp = fp[len(_pfx):]
                break
        # blocked by the FILE_TOO_LARGE_NEED_RANGE guard against full reads;
        # 4 chunk reads of the same file = false-positive read loop
        # (coder 4m53s, loop_detected, written_files=0). New: range-aware
        # key via read_loop_key — different ranges = progress,
        _rk = read_loop_key(fp, ta.get("start_line"), ta.get("end_line"), tr)
        if _rk is not None:
            read_counts[_rk] = read_counts.get(_rk, 0) + 1
            if read_counts[_rk] >= 4 and (total_tool_rounds - last_write_round) >= 4:
                await ctx.emit({"type": "token",
                    "content": f"\n⚠ [Until-Finished] Read {fp} {read_counts[_rk]}× without edits — read-loop detected. Stopping."})
                loop_detected = True
                ctx.exec_ctrl.abort(StopReason.STUCK_IN_LOOP)
                return True, loop_detected, last_write_round, round_wrote_file
    elif tn in ("write_file", "write_file_append", "replace_lines",
                "apply_patch", "edit_ast", "lsp_format"):
        read_counts.clear()
        last_write_round = total_tool_rounds
        # WRITE-PROGRESS-FIX (Run 14): like edit_file — a successful
        from tools.errors import tool_call_failed as _tcf_stuck2
        if not _tcf_stuck2(tr, tn):
            round_wrote_file = True
            ctx.exec_ctrl.reset_stuck_detection()
    elif tn in ("find_files", "search_code", "list_dir"):
        pass  # counted at round-level below
    elif tn == "run_tests":
        # 06:34): green verification = progress — invalidates
        # calls in between get.
        from tools.errors import tool_call_failed as _tcf_stuck3
        _note_vf = getattr(ctx.exec_ctrl, "note_verify_result", None)
        if not _tcf_stuck3(tr, tn):
            ctx.exec_ctrl.reset_stuck_detection()
            if "[TEST-RESULT] ✅" in str(tr) and callable(_note_vf):
                _note_vf(False, "")
        elif "[TEST-RESULT] ❌" in str(tr) and callable(_note_vf):
            _vf_rt = _note_vf(True, str(tr))
            if _vf_rt >= ctx.exec_ctrl.max_repeats:
                await ctx.emit({"type": "token", "content": f"\n⚠ [Until-Finished] Same test failure {_vf_rt}× across edits — stopping.\n"})
                ld_setter(2610)
                loop_detected = True
                ctx.exec_ctrl.abort(StopReason.STUCK_IN_LOOP)
                return True, loop_detected, last_write_round, round_wrote_file
    return False, loop_detected, last_write_round, round_wrote_file

_VERIFY_VETO_BUDGET = 3

# Conservative policy: only a known static-asset suffix may skip the test
# suite. Anything else (code, Makefile/Dockerfile/extensionless scripts,
# package.json, workflows) still requires verification - an unknown suffix
# must fail toward running tests, not toward skipping them.
_STATIC_SUFFIXES = frozenset({
    ".html", ".htm", ".css", ".md", ".markdown", ".txt", ".rst",
    ".csv", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico",
    ".pdf", ".docx", ".xlsx", ".pptx", ".woff", ".woff2", ".ttf",
})


def needs_test_verification(written_files: list | None) -> bool:
    """True when at least one changed file is not a known static asset.

    A run that only added a static asset (e.g. a standalone HTML page) must
    not be forced through the workspace test suite; unrelated red tests then
    derail task_complete into an edit/test loop.
    """
    for raw in written_files or []:
        try:
            suffix = Path(str(raw)).suffix.lower()
        except (TypeError, ValueError, OSError):
            return True
        if suffix not in _STATIC_SUFFIXES:
            return True
    return False


def completion_verdict(*, mutation_serial: int, last_ok_serial: int,
                       has_written_files: bool, vetoes: int) -> str:
    """Decide what a task_complete call means for this run.

    "ok"         - nothing to verify (no write since the last green test)
    "veto"       - block and ask for a test run
    "unverified" - accept, but mark the result as unverified.

    VETO-BUDGET (2026-11-02, audit): one veto meant a model could ignore the
    first "run the tests" nudge, retry immediately and end the run - the README
    promised a required test run. The budget is now three: a real model that
    cannot run tests gets a clear instruction three times, and the loop guard
    still bounds the run (the verdict only decides the wording of the last
    acceptance).
    """
    needs_verify = mutation_serial > last_ok_serial and bool(has_written_files)
    if not needs_verify:
        return "ok"
    return "veto" if vetoes < _VERIFY_VETO_BUDGET else "unverified"
