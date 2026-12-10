"""Inline tool-agent route (C7, 2026-11-07 maintainability sprint).

The `_route_as_tool` branch of run_stream, moved VERBATIM behind an
async-generator seam. It starts the short tool loop, mirrors its events
and ends the run (return-terminated -> ps.stop).
"""
from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from backend.model_ready import LOAD_ERRORS, short_load_error
from core import state as _state
from core.state import _get_num_ctx, registry_get, settings
from context.chat_util import _make_messages
from infra.run_control import _unregister_abort
from tools.definitions import _get_inline_tools
from utils.httpx_utils import make_httpx_timeout as _make_httpx_timeout

logger = logging.getLogger("hivemind.chat_run")

# A4 (2026-11-07): the legacy tool route had its own "just act" prompt and 6
# rounds; a read-only task then kept exploring and ended at max_tool_rounds.
# Share the direct-tools advertisement (one source for the tool rules) and add
# an explicit stop rule. Direct route uses the same _direct_tools_note.
_TOOL_STOP_RULE = (
    "\n\nSTOP RULE: when you have the answer or the task is done, reply with "
    "the final answer in plain text and do NOT call another tool. Only call a "
    "tool while it is still needed."
)


def _tool_system_prompt(ws_ok: bool) -> str:
    """Tool advertisement shared with the direct route + the stop rule."""
    try:
        from core.direct_runner import _direct_tools_note
        _note = _direct_tools_note("direct_full", ws_ok=ws_ok)
    except (ImportError, AttributeError):
        _note = "\n\nTOOLS ARE AVAILABLE."
    return _note + _TOOL_STOP_RULE


from core.tool_guards import (
    repeat_guard as _repeat_guard,
    tool_signatures as _tool_signatures,  # noqa: F401 (re-export)
)


def _tool_round_limit(cfg: dict) -> int:
    """direct_tools_max_rounds clamped to 1..300 (same as direct_runner)."""
    _raw = (cfg or {}).get("direct_tools_max_rounds", 12)
    if _raw is None or _raw == "":
        _raw = 12
    try:
        _raw = int(_raw)
    except (TypeError, ValueError):
        _raw = 12
    return max(1, min(300, _raw))


@dataclasses.dataclass
class _ChatToolsRouteState:
    """Inputs of the tool route; `stop` ends the run."""
    judge_toolsize: str = ""
    models_cache: list = dataclasses.field(default_factory=list)
    user_input: str = ""
    effective_images: list = dataclasses.field(default_factory=list)
    ws_str: str = ""
    run_id: str = ""
    t_total: float = 0.0
    websearch_available: bool = False
    aborted: Callable = lambda: False
    emit: Callable = lambda *a, **kw: None      # async emit(event) -> str
    done_event: Callable = lambda *a, **kw: {}
    collect_done_metrics: Callable = lambda: {}
    run_settings: dict | None = None
    model_problem: Any = None                   # async (models) -> error | None
    stop: bool = False


async def _chat_tools_route(ps: _ChatToolsRouteState):
    _judge_toolsize = ps.judge_toolsize
    _available = list(ps.models_cache) if ps.models_cache else []
    _tool_websearch = ps.websearch_available
    user_input = ps.user_input
    effective_images = ps.effective_images
    _ws_str = ps.ws_str
    run_id = ps.run_id
    t_total = ps.t_total
    _aborted = ps.aborted
    emit = ps.emit
    _done_event = ps.done_event
    _collect_done_metrics = ps.collect_done_metrics

    # small: simple file reads, git - qwen2.5:3b suffices
    if _judge_toolsize == "large":
        _tool_priority = ["qwen3.5:4b", "qwen3.5:9b-ud", "qwen3.5:2b", "granite-4.1:3b"]
    else:
        _tool_priority = ["qwen3.5:2b", "granite-4.1:3b", "qwen3.5:4b", "qwen3.5:9b-ud"]
    _tool_model = next((m for m in _tool_priority if m in _available),
                       registry_get("direct"))
    _tool_ctx_override = max(_get_num_ctx(_tool_model) or 4096, 8192)
    _tool_opts: dict = {"temperature": 0.1, "num_predict": 1200, "num_ctx": _tool_ctx_override}
    _eff_cfg = ps.run_settings if isinstance(ps.run_settings, dict) else settings
    _tool_ws = bool(_eff_cfg.get("duo_websearch_enabled", settings.get("duo_websearch_enabled", False))) and _tool_websearch
    # SCHEMA-FIT (2026-10-17): fit to the tool-agent ctx. TOOL-LIST-DRIFT
    # (deep audit 2026-11-08): the prompt used to hard-code 11 tools while the
    # real schema ships the full tool_agent set (LSP/run_tests/... included).
    # Build the list from the schema that is actually sent.
    _tool_schema_budget = 0
    try:
        from core.budgets import schema_budget_for as _sbf
        _tool_schema_budget = _sbf(_tool_ctx_override, _tool_model)
    except (ImportError, AttributeError, TypeError, ValueError):
        _tool_schema_budget = 0
    from tools.definitions import git_tools_enabled as _gte_ct
    _tool_git = _gte_ct(_eff_cfg)
    _active_tools = _get_inline_tools(include_websearch=_tool_ws, mode="tool_agent",
                                      budget_chars=_tool_schema_budget or None,
                                      include_git=_tool_git,
                                      settings=_eff_cfg)
    _tool_names_txt = ", ".join(t["function"]["name"] for t in _active_tools)
    _tool_sys = (
        "Use the available tools to complete file and code operations. "
        "Be direct and concise.\n\n"
        "Available tools: " + _tool_names_txt + "\n\n"
        "Workflow:\n"
        "  1. Explore first (list_dir / find_files / read_file)\n"
        "  2. Modify existing files with edit_file\n"
        "  3. After implementing, run tests (run_bash pytest / npm test)\n"
        "  4. On failure: re-read the region and edit_file again\n"
        "  Do not ask for confirmation - just act."
    ) + _tool_system_prompt(_tool_ws)
    _tool_msgs = _make_messages(_state.pipeline, _tool_sys, user_input, effective_images, False, False)
    yield await emit({"type": "complexity", "content": "simple", "source": "tool"})
    yield await emit({"type": "agent", "content": "Tool Agent", "model": _tool_model})
    _tool_t = time.time()
    _tool_loop_msgs = list(_tool_msgs)
    _tool_out_parts: list[str] = []
    # A4 (2026-11-07): round-limit parity with the direct route - one setting
    # controls both, so a user does not get 6 rounds on this path and 12 on
    # the direct one.
    _tool_max_rounds = _tool_round_limit(_eff_cfg)
    _tool_calls: bool = False
    _tool_round = 0
    _tool_stop_reason = "completed"
    _tool_stop_extra: dict = {}
    # Timeout strategy:
    _tool_read_timeout_s = float(_eff_cfg.get("duo_llm_slow_timeout_s", settings.get("duo_llm_slow_timeout_s", 300)))
    _tool_http_timeout = _make_httpx_timeout(read_s=_tool_read_timeout_s)
    try:
        if ps.model_problem is not None and (_problem := await ps.model_problem([_tool_model])):
            raise _problem
        from backend.llama_server_manager import manager as _lsm
        _tool_port = await _lsm.ensure_loaded(
            _tool_model, num_ctx=_tool_opts.get("num_ctx", 4096),
            vision=bool(effective_images))
        async with httpx.AsyncClient(timeout=_tool_http_timeout) as _tc:
            from core.tool_guards import make_tool_context_compactor as _make_tool_compactor
            from core.tool_loop import ToolLoop, ToolLoopConfig
            _ta_ctx = int(_tool_opts.get("num_ctx", 4096) or 4096)
            _loop = ToolLoop(
                config=ToolLoopConfig(
                    stream=False, max_rounds=_tool_max_rounds, max_post_attempts=3,
                    model=_tool_model, temperature=_tool_opts.get("temperature", 0.2),
                    max_tokens=_tool_opts.get("num_predict", 1200),
                    num_ctx=_ta_ctx,
                    tools=_active_tools, tool_mode="tool_agent",
                    require_tool_call=False,
                    compress_enabled=True,
                    retry_on_context_overflow=True,
                    include_websearch=_tool_ws,
                    include_git=_tool_git,
                    settings=(ps.run_settings if ps.run_settings is not None else settings),
                    read_timeout_s=_tool_read_timeout_s,
                    usage_phase="tool_agent",
                ),
                http_client=_tc, port=_tool_port,
                workspace=_ws_str,
                run_id=run_id,
                abort_check=_aborted,
                on_compress=_make_tool_compactor(_ta_ctx),
                on_after_round=_repeat_guard(),
            )
            _saw_tool_usage = False
            async for _ev in _loop.run(_tool_loop_msgs):
                if _ev["type"] == "token":
                    _tool_out_parts.append(_ev["content"])
                elif _ev["type"] == "usage_meta":
                    _saw_tool_usage = True
                yield await emit(_ev)
            if not _saw_tool_usage and (_loop.state.completion_tokens or _loop.state.prompt_tokens):
                _ta_gms = float(getattr(_loop.state, "gen_ms", 0.0) or 0.0)
                _ta_ems = float(getattr(_loop.state, "e2e_ms", 0.0) or 0.0)
                _ta_pms = float(getattr(_loop.state, "prompt_ms", 0.0) or 0.0)
                _ta_tps = float(getattr(_loop.state, "decode_tps", 0.0) or 0.0)
                _ta_reqs = max(1, int(getattr(_loop.state, "requests", 0) or 1))
                yield await emit({
                    "type": "usage_meta",
                    "phase": "tool_agent",
                    "completion_tokens": int(_loop.state.completion_tokens),
                    "prompt_tokens": int(_loop.state.prompt_tokens),
                    "cached_tokens": int(_loop.state.cached_tokens),
                    "gen_ms": round(_ta_gms, 1),
                    "e2e_ms": round(_ta_ems, 1),
                    "prompt_ms": round(_ta_pms, 1),
                    "decode_tps": round(_ta_tps, 2),
                    "requests": _ta_reqs,
                })
            _tool_stop_reason = _loop.state.stop_reason
            _tool_calls = bool(_loop.state.tool_calls_made)
    except httpx.TimeoutException as _te:
        _elapsed_so_far = round(time.time() - _tool_t, 1)
        _err = f"[Tool timeout after {_elapsed_so_far}s - model did not respond in time. try a smaller model or simplify the request.]"
        yield await emit({"type": "token", "content": _err})
        _tool_out_parts.append(_err)
        _tool_stop_reason = "timeout"
    except LOAD_ERRORS as _te:
        _tool_stop_reason = "model_load_failed"
        _tool_stop_extra = {"detail": short_load_error(_te)}
    except Exception as _te:
        _err = f"[Tool error: {type(_te).__name__}: {str(_te)[:200]}]"
        yield await emit({"type": "token", "content": _err})
        _tool_out_parts.append(_err)
        _tool_stop_reason = "error"
    else:
        if _tool_stop_reason == "max_tool_rounds" and _tool_calls and not _aborted():
            _limit_msg = f"\n[Max. {_tool_max_rounds} tool rounds reached]"
            yield await emit({"type": "token", "content": _limit_msg})
            _tool_out_parts.append(_limit_msg)
        elif _aborted():
            _tool_stop_reason = "aborted"
    _tool_out = "".join(_tool_out_parts)
    yield await emit({"type": "agent_done", "elapsed": round(time.time() - _tool_t, 1)})
    _state.memory.add_to_session("user", user_input)
    _state.memory.add_to_session("assistant", _tool_out)
    yield await emit(_done_event(round(time.time() - t_total, 1), _tool_stop_reason, **_tool_stop_extra, **_collect_done_metrics()))
    _unregister_abort(run_id)
    ps.stop = True
    return
