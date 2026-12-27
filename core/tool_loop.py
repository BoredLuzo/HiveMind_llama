# -*- coding: utf-8 -*-
"""Unified tool-loop base class for all agent modes."""
from __future__ import annotations
from utils.messages import normalize_system_messages
import asyncio
import contextlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import AsyncGenerator, Callable, Awaitable

import httpx

from infra.run_control import drain_steer_messages
from tools.errors import tool_call_failed, tool_error_response as _tool_error_response
from tools.definitions import get_tools_for_phase, _tool_names_for_mode
from tools.runner import _run_inline_tool, _current_run_id, _tool_loop_emit
from tools.workspace import strip_ui_diff
from sse.events import make_tool_call_event as _make_tool_call_event, make_tool_result_event as _make_tool_result_event
from core.duo_helpers import (
    RE_THINK_CLEANUP as _RE_THINK_CLEANUP,
    parse_sse_delta as _parse_sse_delta,
    count_image_parts as _count_image_parts,
    build_steer_user_message as _build_steer_user_message,
    build_view_image_user_message as _build_view_image_user_message,
)
from core.toolcall_sanitize import sanitize_invalid_tool_call_history

_log = logging.getLogger("hivemind.tool_loop")
from core.model_sampling import (
    get_sampling_profile,
    model_supports_thinking,
    resolve_presence_penalty,
    resolve_reasoning_effort,
)
from utils.tool import parse_tool_args as _parse_tool_args, run_bash_failed as _run_bash_failed

# ── A4: round-limit truth ──────────────────────────────────────────────

def _final_stop_reason(stop_reason: str, rounds_used: int, max_rounds: int,
                       exhausted: bool) -> str:
    """Only a loop that ran out of rounds is a round-limit hit.

    Breaking on a final answer in the last allowed round is a success; the old
    check rewrote it to max_tool_rounds and chat_run appended the limit note to
    a complete answer.
    """
    if stop_reason == "completed" and exhausted and rounds_used >= max_rounds:
        return "max_tool_rounds"
    return stop_reason


# ── K1: a tool call written as text ───────────────────────────────────

_RE_CALL_WRAPPER = re.compile(r"(?:\s|```(?:json)?|</?tool_call>)*")


def _fallback_extract_tool_calls(content: str, tool_names) -> list[dict]:
    """The calls of a model that writes them as text instead of calling.

    Only when the text is nothing but calls of offered tools: an explanation
    that shows an example call is an answer and must not run anything.
    """
    text = _RE_THINK_CLEANUP.sub("", content or "").strip()
    calls, pos = [], 0
    while (pos := _RE_CALL_WRAPPER.match(text, pos).end()) < len(text):  # pyright: ignore[reportOptionalMemberAccess] - matches nothing too
        try:
            parsed, pos = json.JSONDecoder().raw_decode(text, pos)
        except ValueError:
            return []
        if isinstance(parsed, dict) and isinstance(parsed.get("tool_calls"), list):
            parsed = parsed["tool_calls"]
        for tc in parsed if isinstance(parsed, list) else [parsed]:
            fn = tc.get("function", tc) if isinstance(tc, dict) else None
            if not isinstance(fn, dict) or str(fn.get("name")) not in tool_names:
                return []
            args = fn.get("arguments")
            if not isinstance(args, (dict, str)):
                return []
            calls.append({"id": f"fb_{len(calls)}_{fn['name']}", "type": "function", "function": {
                "name": fn["name"], "arguments": args if isinstance(args, str) else json.dumps(args)}})
    return calls


# ── K2: Retry Feedback Injection ──────────────────────────────────────

# TOOL-FEEDBACK-FIX (2026-10-17): the unknown-tool hint used to announce
# `sorted(names)[:8]` - the first eight names ALPHABETICALLY. Measured for
# every mode (tool_agent, direct_full, duo_full): that list contained
# browser/find_references/find_files/get_background_output/get_datetime/
# get_signatures/edit_file/ask_user and NOT read_file, write_file, run_bash,
# run_tests or task_complete. A small model that mistyped a tool was therefore
# corrected with a list that hid the tools it actually needed.
_FEEDBACK_TOOL_LIMIT = 12


def _rank_tool_names(names) -> list[str]:
    """Most important first: core tools (tools.definitions._TOOL_PRIORITY),
    then everything else alphabetically. Unknown names sort last."""
    _clean = sorted({str(n) for n in (names or []) if str(n or "").strip()})
    try:
        from tools.definitions import _tool_priority
        return sorted(_clean, key=lambda n: (_tool_priority(n), n))
    except (ImportError, AttributeError, TypeError):
        return _clean


def _inject_retry_feedback(
    messages: list,
    error_type: str,
    bad_content: str = "",
    tool_names: list | None = None,
    model: str = "",
) -> None:
    # HARNESS-STATS (2026-10-17): count what the model tripped over, per model.
    # Measurement only - no branch depends on it (owner decision: no
    # model-dependent cap; the tier drop stays window-based).
    try:
        from core.harness_stats import note as _hs_note
        _hs_note(model, "unknown_tool" if error_type == "unknown_tool"
                 else ("parse_error" if error_type == "parse_error" else "invalid_args"),
                 detail=error_type)
    except (ImportError, AttributeError, TypeError):
        pass
    if bad_content:
        messages.append({"role": "assistant", "content": bad_content[:200]})
    if error_type == "parse_error":
        _fb = "Your last response contained invalid JSON in the tool call. Respond with ONLY a valid JSON tool call. No markdown, no text."
    elif error_type == "no_tool_call":
        _fb = "Your last response contained no tool call. You MUST respond with a tool call. No text, no explanation."
    elif error_type == "unknown_tool":
        _all = [str(n) for n in (tool_names or []) if str(n or "").strip()]
        _ranked = _rank_tool_names(_all)
        _shown = _ranked[:_FEEDBACK_TOOL_LIMIT]
        _more = len(_ranked) - len(_shown)
        _fb = (f"Your last response used an unknown tool name. "
               f"Valid tool names ({len(_ranked)} total, most important first"
               + (f", {_more} more available" if _more > 0 else "") + "): "
               f"{json.dumps(_shown)}. Use exactly one of these names.")
    else:
        _fb = "Your last response was invalid. Respond with a valid tool call."
    messages.append({"role": "user", "content": _fb})


# ── L1: GBNF Grammar Feature-Flag + Generator ─────────────────────────

_USE_GBNF_GRAMMAR: bool = True


def _build_tool_call_grammar(tool_names: list[str]) -> str | None:
    if not tool_names:
        return None
    _names_grammar = " | ".join(f'"\\"{n}\\""' for n in tool_names)
    _base = """\
ws ::= [ \\t\\n]*
string ::= "\\"" ([^"\\\\] | "\\\\" .)* "\\""
number ::= "-"? [0-9]+ ("." [0-9]+)?
boolean ::= "true" | "false"
null ::= "null"
value ::= string | number | boolean | null | array | object
array ::= "[" ws (value (ws "," ws value)*)? ws "]"
pair ::= string ws ":" ws value
object ::= "{" ws (pair (ws "," ws pair)*)? ws "}"
root ::= ws tool-call ws
tool-call ::= "{{" ws "\\"name\\"" ws ":" ws tool-name ws "," ws "\\"arguments\\"" ws ":" ws object ws "}}"
tool-name ::= """ + _names_grammar
    return _base


def _grammar_compatible(payload: dict) -> bool:


    if not isinstance(payload, dict):
        return True
    return not (payload.get("tools") or payload.get("tool_choice"))


# RETRY-DEDUPE (2026-09-09): one decision table for the stream and
# non-stream POST paths (previously duplicated in both retry loops).
def _retry_allowed(cfg, kind: str, attempt: int) -> bool:
    """True when this failure kind should be retried now."""
    if attempt >= cfg.max_post_attempts - 1:
        return False
    return bool({
        "5xx": cfg.retry_on_5xx,
        "404": cfg.retry_on_404,
        "connect": cfg.retry_on_connect,
        "read": cfg.retry_on_read_timeout,
        "grammar": cfg.retry_on_grammar_crash,
        "overflow": cfg.retry_on_context_overflow,
    }.get(kind, False))


@dataclass


class ToolLoopConfig:
    """All configuration for a ToolLoop run. All fields have sensible defaults."""
    stream: bool = False
    max_rounds: int = 6
    max_post_attempts: int = 1
    read_timeout_s: float = 300.0

    model: str = ""
    temperature: float | None = None
    max_tokens: int = 1200
    thinking: bool = False
    thinking_budget: int = 0
    num_ctx: int = 4096

    tools: list[dict] = field(default_factory=list)
    tool_mode: str = ""
    tool_phase: str = "all"
    include_websearch: bool = False
    include_git: bool | None = None
    include_subagent: bool | None = None
    allow_send_file: bool = False
    allow_view_image: bool = False
    settings: dict | None = None

    compress_enabled: bool = False
    loop_detect: bool = False
    verify_guard: bool = False
    # When True (default), a round without a tool call triggers K2 "no_tool_call"
    # feedback + retry (tool-agent behaviour). Set False for chat modes where a
    # direct answer without tools is a valid final answer (direct chat tools).
    require_tool_call: bool = True

    retry_on_5xx: bool = True
    retry_on_404: bool = False
    retry_on_connect: bool = False
    retry_on_read_timeout: bool = False
    retry_on_grammar_crash: bool = False
    retry_on_parse_error: bool = False
    retry_on_context_overflow: bool = False
    # IMAGES-IN-REQUEST trace in ToolLoop.run (2026-10-04). The duo
    # tool loop (AgenticToolLoop) always traces - it bypasses ToolLoop.run.
    log_images_trace: bool = False
    # Optional phase name (e.g. "direct_tools", "tool_agent") to emit per-round
    # usage_meta events directly from ToolLoop.run().
    usage_phase: str = ""


@dataclass
class ToolLoopState:
    """Mutable state tracked across tool rounds."""
    rounds_used: int = 0
    tool_calls_made: int = 0
    tool_errors: int = 0
    content_parts: list[str] = field(default_factory=list)
    stop_reason: str = "completed"

    # USAGE (2026-11-08): per-round server usage, summed over the loop. The
    # direct/duo routes need this for token metrics (benchmark D1/Run-Stats);
    # without it a 6-round tool run reported ~0 tokens.
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    gen_ms: float = 0.0
    e2e_ms: float = 0.0
    prompt_ms: float = 0.0
    decode_tps: float = 0.0
    requests: int = 0

    verify_mutation_serial: int = 0
    verify_last_ok_serial: int = 0
    verify_guard_hits: int = 0





# ── Callbacks ──────────────────────────────────────────────────────────

OnToolResult = Callable[[str, dict, str, "ToolLoopState"], Awaitable[str | None]]
"""Called after tool execution: (tool_name, args, result, state) -> optional modified result."""

OnBeforePost = Callable[[list[dict], int, "ToolLoopState"], Awaitable[tuple[list[dict], dict | None]]]
"""Called before each POST: (messages, round_num, state) -> (modified_messages, payload_overrides or None)."""

OnAfterRound = Callable[[dict, list[dict], int, "ToolLoopState"], Awaitable[bool]]
"""Called after a round completes: (msg, messages, round_num, state) -> continue_looping."""

OnCompress = Callable[[list[dict], int], Awaitable[list[dict]]]
"""Called to compress messages: (messages, round_num) -> compressed_messages."""


# ── ToolLoop ────────────────────────────────────────────────────────────

_UNSET_WS_LOCK = object()


def _is_json_object(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:
        return False


class ToolLoop:
    """Unified tool-calling loop for duo_runner, tool_agent, and openai_agent."""

    _add_usage_supports_e2e: bool = True

    def __init__(
        self,
        config: ToolLoopConfig,
        http_client: httpx.AsyncClient,
        port: int,
        *,
        workspace: str = "",
        workspace_lock: str | None | object = _UNSET_WS_LOCK,
        run_id: str = "",
        on_tool_result: OnToolResult | None = None,
        on_before_post: OnBeforePost | None = None,
        on_after_round: OnAfterRound | None = None,
        on_compress: OnCompress | None = None,
        abort_check: Callable[[], bool] | None = None,
        pause_gate: Callable[[], AsyncGenerator[dict, None]] | None = None,
        custom_executor: Callable[[str, dict], Awaitable[str]] | None = None,
        emit_status=None,
    ):
        self.cfg = config
        self._client = http_client
        self._port = port
        self._workspace = workspace
        self._workspace_lock: str | None = (
            workspace
            if workspace_lock is _UNSET_WS_LOCK
            else (str(workspace_lock) if workspace_lock is not None else None)
        )
        self._run_id = run_id
        self._on_tool_result = on_tool_result
        self._on_before_post = on_before_post
        self._on_after_round = on_after_round
        self._on_compress = on_compress
        self._abort_check = abort_check
        self._pause_gate = pause_gate
        self._custom_executor = custom_executor
        self._emit_status = emit_status
        self.state = ToolLoopState()
        self._usage_prompt = 0
        self._usage_completion = 0
        self._usage_cached = 0
        self._usage_gen_ms = 0.0
        self._usage_decode_tps = 0.0
        self._last_compressed_messages: list[dict] | None = None
        self._last_finish_reason: str = ""

    async def run(self, messages: list[dict]) -> AsyncGenerator[dict, None]:
        """Run the tool-calling loop, yielding events."""
        state = ToolLoopState()
        # Publish the partial state immediately: a retry-exhausted POST raises
        # out of the generator before the final assignment, and callers still
        # need the tokens spent so far (deep audit 2026-11-08).
        self.state = state
        self._usage_prompt = 0
        self._usage_completion = 0
        self._usage_cached = 0
        self._usage_gen_ms = 0.0
        self._usage_decode_tps = 0.0
        self._last_compressed_messages: list[dict] | None = None
        self._last_finish_reason = ""
        if self._run_id:
            _current_run_id.set(self._run_id)

        _tool_messages = list(messages)
        _tool_names_for_guard = {"patch_file", "edit_file", "write_file", "write_file_append", "replace_lines", "apply_patch"}
        _MAX_FEEDBACK_ROUNDS = 3
        _feedback_injected_count = 0
        _sanitize_upto = 0

        _exhausted = False
        for _round in range(self.cfg.max_rounds):
            if self._pause_gate is not None:
                async with contextlib.aclosing(self._pause_gate()) as _pause_stream:
                    async for _pev in _pause_stream:
                        yield _pev
            if self._abort_check and self._abort_check():
                state.stop_reason = "aborted"
                break
            state.rounds_used = _round + 1

            # ── before_post callback ──
            if self._on_before_post:
                _tool_messages, _overrides = await self._on_before_post(_tool_messages, _round, state)
            else:
                _overrides = None

            # ── Build payload ──
            _tools_payload = self.cfg.tools
            if self.cfg.tool_phase and self.cfg.tool_phase != "all":
                _phase_tools = get_tools_for_phase(self.cfg.tool_phase)
                if _phase_tools:
                    # F12 (2026-11-08): cfg.tool_mode used to gate EXECUTION
                    # only (_run_inline_tool), not the advertised schema - a
                    # mode-restricted caller with a phase advertised tools
                    # the executor then rejected. Intersect the phase subset
                    # with the mode allowlist. Behavior is identical when no
                    # phase is set (payload = cfg.tools, no filtering) and
                    # when tool_mode is empty (phase subset as before).
                    if self.cfg.tool_mode:
                        _eff_sub = self.cfg.include_subagent
                        if _eff_sub is None and self.cfg.settings is not None:
                            from tools.definitions import subagent_tools_enabled as _ste
                            _eff_sub = _ste(self.cfg.settings)
                        _mode_allowed = _tool_names_for_mode(
                            self.cfg.tool_mode,
                            include_websearch=self.cfg.include_websearch,
                            include_git=self.cfg.include_git,
                            include_subagent=_eff_sub)
                        _kept = [t for t in _phase_tools
                                 if t.get("function", {}).get("name") in _mode_allowed]
                        if _kept:
                            _tools_payload = _kept
                        else:
                            # Empty intersection: never ship an empty tool
                            # list - keep the phase subset and leave a trace.
                            _tools_payload = _phase_tools
                            _log.debug(
                                "[TOOL-LOOP] phase=%r x tool_mode=%r intersect is "
                                "empty - shipping the unfiltered phase subset (%d tools)",
                                self.cfg.tool_phase, self.cfg.tool_mode, len(_phase_tools))
                    else:
                        _tools_payload = _phase_tools
            from core.model_sampling import (
                is_positive_effort as _tl_is_pos_re,
                clamp_reasoning_effort_for_model as _tl_clamp_re,
                normalize_reasoning_effort as _tl_norm_re,
                set_effort as _tl_set_effort,
            )
            _err_disabled = bool(getattr(self.cfg, "_thinking_disabled_by_error", False))
            _tl_user_eff = _tl_norm_re((self.cfg.settings or {}).get("reasoning_effort"))
            _tl_supports = model_supports_thinking(self.cfg.model)
            if _err_disabled or _tl_user_eff == "none":
                _want_think = False
            elif _tl_is_pos_re(_tl_user_eff):
                _want_think = _tl_supports
            else:
                _want_think = bool(self.cfg.thinking)
            # N1: Model-aware sampling profile
            _smp = get_sampling_profile(
                self.cfg.model,
                thinking=_want_think,
                settings=self.cfg.settings,
            )
            # IMAGES→PARTS (2026-10-04, live run D finding): the direct-chat
            # tool loop receives messages with the raw "images" key and
            # POSTs HERE directly - without llama_client._convert_messages
            # that key stays in the JSON, llama-server ignores it, and the
            # model answers "please attach the image" even though the image
            # was in the payload. The duo path already sends content parts
            # (attach_images_to_last_user); convert here for every ToolLoop.
            from backend.llama_client import _convert_messages as _msgs_to_parts
            _payload_temp = (
                float(self.cfg.temperature)
                if self.cfg.temperature is not None
                else _smp.get("temperature", 0.2)
            )
            _presence_pen = resolve_presence_penalty(
                _smp,
                self.cfg.model,
                thinking=_want_think,
                settings=self.cfg.settings,
            )
            _payload = {
                "model": self.cfg.model,
                "messages": [],
                "tools": _tools_payload,
                "stream": self.cfg.stream,
                # INCLUDE-USAGE (2026-10-10): b11456 ships the usage+timings
                # final chunk only when this flag is set (measured: without
                # it no usage arrives at all - six runs lost [CACHE] and
                # telemetry to this on 09./10.10.).
                "stream_options": {"include_usage": True},
                # PREFIX-CACHE (2026-11-08): keep the system/tools prefix
                # reusable across rounds. The messages only grow at the tail,
                # so llama.cpp can skip re-prefill for the cached part.
                "cache_prompt": True,
                "temperature":       _payload_temp,
                "top_p":             _smp.get("top_p", 0.95),
                "top_k":             int(_smp.get("top_k", 20)),
                "min_p":             float(_smp.get("min_p", 0.0)),
                "presence_penalty":  _presence_pen,
                "repeat_penalty":    float(_smp.get("repeat_penalty", _smp.get("repetition_penalty", 1.0))),
                "repetition_penalty": float(_smp.get("repetition_penalty", _smp.get("repeat_penalty", 1.0))),
                "max_tokens": self.cfg.max_tokens,
            }
            if not _want_think:
                _payload["thinking"] = False
                _payload["thinking_budget"] = 0
                if _tl_clamp_re(self.cfg.model, "none") == "none":
                    _payload["reasoning_effort"] = "none"
                else:
                    _payload.pop("reasoning_effort", None)
                _payload.setdefault("chat_template_kwargs", {})["enable_thinking"] = False
            else:
                _eff = resolve_reasoning_effort(
                    self.cfg.settings, _smp, thinking=True,
                    model_name=self.cfg.model,
                )
                _payload["thinking"] = True
                if int(self.cfg.thinking_budget or 0) > 0:
                    _payload["thinking_budget"] = int(self.cfg.thinking_budget)
                _payload.setdefault("chat_template_kwargs", {})["enable_thinking"] = True
                if _smp.get("preserve_thinking"):
                    _payload["chat_template_kwargs"]["preserve_thinking"] = True
                _tl_set_effort(_payload, "" if _eff == "none" else _eff)
            if _overrides:
                _payload.update(_overrides)

            # ── Compress if enabled ──
            _on_compress = self._on_compress
            if self.cfg.compress_enabled and _on_compress is not None:
                _len_before_cmp = len(_tool_messages)
                _cmp_msgs = await _on_compress(_tool_messages, _round)
                if _cmp_msgs is not _tool_messages or len(_cmp_msgs) != _len_before_cmp:
                    _sanitize_upto = 0
                _tool_messages = _cmp_msgs

            _san_removed = sanitize_invalid_tool_call_history(_tool_messages, start=_sanitize_upto)
            if (
                _san_removed
                and len(_tool_messages) >= 2
                and isinstance(_tool_messages[-1], dict)
                and isinstance(_tool_messages[-2], dict)
                and _tool_messages[-1].get("role") == "user"
                and _tool_messages[-2].get("role") == "user"
                and isinstance(_tool_messages[-1].get("content"), str)
                and isinstance(_tool_messages[-2].get("content"), str)
                and _tool_messages[-1]["content"].startswith("[REMOVED]")
            ):
                _rem_note = _tool_messages.pop()["content"]
                _prev_user = dict(_tool_messages[-1])
                _prev_user["content"] = (
                    (_prev_user["content"] + "\n\n" + _rem_note)
                    if _prev_user["content"]
                    else _rem_note
                )
                _tool_messages[-1] = _prev_user
            _sanitize_upto = len(_tool_messages)
            # AUDIO-TRUTH & MULTI-ROUND HYGIENE:
            # Round 0: verify the bound slot actually supports audio before sending input_audio.
            # Round 1+: strip raw base64 audio clips from earlier user turns so tool-calling
            # follow-up rounds do not re-upload and re-encode 200 KB WAVs on every round.
            try:
                from backend.llama_client import LlamaClient as _LC_tl, manager as _tl_mgr
                if _LC_tl._has_audio(_tool_messages):
                    _strip_audio_now = (_round > 0)
                    if not _strip_audio_now:
                        _tl_slot = _tl_mgr.get_slot_by_port(self._port)
                        if getattr(_tl_slot, "audio_active", None) is False:
                            _strip_audio_now = True
                            _log.warning(
                                "[TOOL-LOOP] model=%s port=%s runs WITHOUT audio support "
                                "(audio_active=False) - stripping audio parts",
                                self.cfg.model, self._port,
                            )
                    if _strip_audio_now:
                        _tool_messages = _LC_tl._strip_audio_parts(_tool_messages)
                        if _round > 0:
                            for _am in _tool_messages:
                                if isinstance(_am, dict) and _am.get("role") == "user":
                                    _ac = _am.get("content")
                                    if _ac == "" or _ac == []:
                                        _am["content"] = "[Audio clip already processed in round 1]"
            except (ImportError, AttributeError, TypeError, ValueError):
                pass
            _payload["messages"] = normalize_system_messages(_msgs_to_parts(_tool_messages))

            if int(self.cfg.num_ctx or 0) > 0 and int(_payload.get("max_tokens") or 0) > 0:
                from utils.token import estimate_ctx_tokens, estimate_tools_tokens
                _tl_in_est = int((estimate_ctx_tokens(_tool_messages)
                                  + estimate_tools_tokens(_payload.get("tools"))) * 1.15)
                if _tl_in_est + int(_payload["max_tokens"]) + 256 > int(self.cfg.num_ctx):
                    _payload["max_tokens"] = max(256, int(self.cfg.num_ctx) - _tl_in_est - 256)

            # IMAGES-IN-REQUEST (2026-10-04): the tool loop is the
            # coder's real per-round caller and used to bypass the pipeline
            # trace entirely. Log every round - also at 0, so "the image
            # fell out of the window after compression" is measurable.
            if self.cfg.log_images_trace:
                _log.info("[TOOL-LOOP] model=%s round=%d images_in_request=%d",
                          self.cfg.model, _round, _count_image_parts(_tool_messages))

            # ── POST + parse with retry ──
            self._last_compressed_messages = None
            self._last_finish_reason = ""
            _msg = _content_text = None
            _tool_calls = []
            if self.cfg.stream:
                async with contextlib.aclosing(
                    self._post_stream_with_retry(_payload)
                ) as _post_stream:
                    async for _ev in _post_stream:
                        if isinstance(_ev, tuple):
                            _msg, _content_text, _tool_calls = _ev
                        else:
                            yield _ev
            else:
                _msg, _content_text, _tool_calls, _events = await self._post_with_retry(_payload)
                for _ev in _events:
                    yield _ev
            _pending_u = getattr(self, "_pending_usage_event", None)
            if _pending_u is not None:
                self._pending_usage_event = None
                yield _pending_u
            _compressed_msgs = self._last_compressed_messages
            if _compressed_msgs is not None:
                _tool_messages = _compressed_msgs
                _sanitize_upto = 0
                self._last_compressed_messages = None

            if self._last_finish_reason == "abort":
                state.content_parts.append(_content_text or "")
                state.stop_reason = "aborted"
                break
            if not _msg:
                continue

            # ── K1: Multi-Format Fallback Extraction ──
            if not _tool_calls and _content_text:
                _fallback_tcs = _fallback_extract_tool_calls(
                    _content_text, {t.get("function", {}).get("name", "") for t in self.cfg.tools})
                if _fallback_tcs:
                    logging.getLogger(__name__).debug(
                        "[TC_FALLBACK] Extracted %d tool call(s) from content text", len(_fallback_tcs)
                    )
                    _tool_calls = _fallback_tcs
                    _msg["tool_calls"] = _tool_calls

            _fr = str(getattr(self, "_last_finish_reason", "") or "").strip().lower()
            if _fr == "length" and _tool_calls:
                state.tool_errors += 1
                if _feedback_injected_count < _MAX_FEEDBACK_ROUNDS:
                    _tool_messages.append({
                        "role": "user",
                        "content": (
                            "[TRUNCATED] Your previous tool call was cut off by max_tokens "
                            "(finish_reason=length) and was NOT executed. Retry with "
                            "smaller/concise arguments or split the work."
                        ),
                    })
                    _feedback_injected_count += 1
                    continue
                state.stop_reason = "length"
                break

            # ── No tool calls → K2 feedback or done ──
            if not _tool_calls:
                _content = (_msg.get("content") or "").strip()
                # think-strip fallback
                if _content and "<think" in _content:
                    _content = _RE_THINK_CLEANUP.sub("", _content).strip()

                if _fr == "length":
                    if _content:
                        state.content_parts.append(_content)
                        if not self.cfg.stream:
                            yield {"type": "token", "content": _content}
                    yield {"type": "status", "content": "⚠ Response truncated (max_tokens reached)"}
                    state.stop_reason = "length"
                    break

                # K2: inject no_tool_call feedback and retry — only when a tool
                # call is required (tool-agent / openai_agent / coder). Chat
                # modes with require_tool_call=False accept the direct answer.
                if self.cfg.require_tool_call and _feedback_injected_count < _MAX_FEEDBACK_ROUNDS:
                    _inject_retry_feedback(
                        _tool_messages,
                        error_type="no_tool_call",
                        bad_content=_content_text or _content or "",
                        model=getattr(self.cfg, "model", ""),
                    )
                    _feedback_injected_count += 1
                    continue

                if _content:
                    state.content_parts.append(_content)
                    # DOUBLE-EMIT-FIX (2026-09-09): in stream mode the deltas
                    # were already yielded live by _post_stream — re-emitting the
                    # full content here duplicated the whole answer (live finding:
                    # every direct tool-loop reply arrived twice). Only the
                    # non-stream path needs this final token.
                    if not self.cfg.stream:
                        yield {"type": "token", "content": _content}
                if self.cfg.verify_guard and state.verify_mutation_serial > state.verify_last_ok_serial:
                    state.verify_guard_hits += 1
                    if state.verify_guard_hits >= 2:
                        state.stop_reason = "verification_required_after_write"
                        yield {"type": "token", "content": "Verification required: run_bash must pass after file changes."}
                        break
                    _tool_messages.append(_msg)
                    _tool_messages.append({"role": "user", "content": "Before finalizing, run verification now. Call run_bash with a project test/build command and ensure exit code 0. Then give the final answer."})
                    continue
                state.stop_reason = "completed"
                break

            # ── Execute tool calls ──
            _tool_messages.append(_msg)
            _known_tool_names = {t.get("function", {}).get("name", "") for t in self.cfg.tools}
            _unknown_tool_abort = False
            _pending_parse_error = False
            from tools.handlers.view_image import (
                _pending_view_images as _tl_pvi,
                drain_viewed_images as _tl_drain_vi,
                reset_pending_view_images as _tl_reset_vi,
            )
            _vi_tok = _tl_reset_vi()
            _round_viewed_images: list[dict] = []
            _round_t0 = time.monotonic()
            _round_calls: list[dict] = []
            _round_chars_raw = 0
            try:
                for _tc_idx, _tc in enumerate(_tool_calls):
                    _fn = _tc.get("function", {})
                    _name = _fn.get("name", "")

                    # K2: unknown tool name → pair remaining tool_calls with tool error,
                    # then inject user feedback + retry
                    if _name and _name not in _known_tool_names:
                        for _tc_u in _tool_calls[_tc_idx:]:
                            _u_name = (_tc_u.get("function") or {}).get("name", "")
                            _round_calls.append({"tool": str(_u_name or ""), "ok": False})
                            _tool_messages.append({
                                "role": "tool",
                                "content": f"[TOOL_ERROR:UNKNOWN_TOOL] Unknown tool '{_u_name}'.",
                                "tool_call_id": _tc_u.get("id", _u_name),
                                "name": _u_name,
                            })
                        if _feedback_injected_count < _MAX_FEEDBACK_ROUNDS:
                            _inject_retry_feedback(
                                _tool_messages,
                                error_type="unknown_tool",
                                bad_content="",
                                tool_names=sorted(_known_tool_names),
                                model=getattr(self.cfg, "model", ""),
                            )
                            _feedback_injected_count += 1
                        state.tool_errors += 1
                        _unknown_tool_abort = True
                        break

                    _raw_args = _fn.get("arguments", {})
                    _args = _parse_tool_args(_raw_args)
                    if (isinstance(_raw_args, str) and _args == {}
                            and _raw_args.strip() not in ("", "{}", "null", "none")):
                        _pending_parse_error = True
                        state.tool_errors += 1
                        _round_calls.append({"tool": str(_name or ""), "ok": False})
                        _tool_messages.append({
                            "role": "tool",
                            "content": ("[TOOL_ERROR:INVALID_JSON] Tool arguments are "
                                        "not valid JSON. Return one valid JSON object "
                                        "for this tool call."),
                            "tool_call_id": _tc.get("id", _name),
                            "name": _name,
                        })
                        continue
                    if isinstance(_raw_args, str) and isinstance(_fn, dict) and not _is_json_object(_raw_args):
                        # The history gets what ran, or the clean-up before the next
                        # request takes the call out as "never executed".
                        _fn["arguments"] = json.dumps(_args or {}, ensure_ascii=False)

                    state.tool_calls_made += 1

                    yield await self._emit(_make_tool_call_event(_name, _args))

                    # Set ask_user event emitter for tool_agent/openai_agent modes
                    _ask_events: list[dict] = []
                    async def _capture_ask_event(ev, _buf=_ask_events):
                        _buf.append(ev)
                    _tool_loop_emit.set(_capture_ask_event)

                    if _name == "send_file" and not self.cfg.allow_send_file:
                        _result = _tool_error_response(
                            "SEND_FILE_UNAVAILABLE",
                            "send_file is only available in runs started from the Telegram chat.",
                            tool=_name,
                            mode=self.cfg.tool_mode,
                        )
                    elif _name == "view_image" and not self.cfg.allow_view_image:
                        _result = _tool_error_response(
                            "VIEW_IMAGE_UNAVAILABLE",
                            "view_image is only available when vision/mmproj is active for the model.",
                            tool=_name,
                            mode=self.cfg.tool_mode,
                        )
                    else:
                        _result = await self._run_tool(_name, _args)

                    _tool_loop_emit.set(None)

                    # Flush any ask_user events (agent_asking/agent_resumed)
                    for _aev in _ask_events:
                        yield _aev

                    # ── on_tool_result callback ──
                    if self._on_tool_result:
                        _modified = await self._on_tool_result(_name, _args, _result, state)
                        if _modified is not None:
                            _result = _modified

                    yield await self._emit(_make_tool_result_event(_name, _result))
                    _result = strip_ui_diff(_result)
                    _round_chars_raw += len(str(_result or ""))
                    try:
                        from core.telemetry import call_record as _tl_call_record
                        _round_calls.append(_tl_call_record(_name, _args, _result))
                    except ImportError as _cr_err:
                        _log.debug("[TOOL-LOOP] call_record skipped: %s", _cr_err)

                    # ── Error tracking ──
                    _failed = tool_call_failed(_result, _name)
                    if _failed:
                        state.tool_errors += 1
                    if _name in _tool_names_for_guard and not _failed:
                        state.verify_mutation_serial += 1
                    if _name == "run_bash" and not _run_bash_failed(_result):
                        state.verify_last_ok_serial = max(state.verify_last_ok_serial, state.verify_mutation_serial)

                    _tool_messages.append({
                        "role": "tool",
                        "content": _result,
                        "tool_call_id": _tc.get("id", _name),
                        "name": _name,
                    })
                _round_viewed_images = _tl_drain_vi()
            finally:
                _tl_pvi.reset(_vi_tok)

            if _round_calls:
                try:
                    from core import telemetry as _tl_tel
                    _tl_phase = str(self.cfg.usage_phase or self.cfg.tool_mode or "direct")
                    await asyncio.to_thread(_tl_tel.append_round, {
                        "phase": f"{_tl_phase}_tools",
                        "model": self.cfg.model,
                        "round": _round,
                        "port": self._port,
                        "n_tool_calls": len(_tool_calls),
                        "tools": ",".join(
                            str((tc.get("function") or {}).get("name") or "")
                            for tc in _tool_calls
                        ) or None,
                        "tool_chars_raw": _round_chars_raw,
                        "calls": _round_calls,
                        "round_ms": int((time.monotonic() - _round_t0) * 1000),
                    })
                except (ImportError, OSError, RuntimeError, TypeError, ValueError) as _tel_err:
                    _log.debug("[TOOL-LOOP] telemetry append skipped: %s", _tel_err)

            if _round_viewed_images and not _unknown_tool_abort:
                _vi_msg = _build_view_image_user_message(_round_viewed_images)
                if _vi_msg is not None:
                    _tool_messages.append(_vi_msg)

            # ── K2: abort round after unknown tool ──
            if _unknown_tool_abort:
                continue

            if _pending_parse_error and _feedback_injected_count < _MAX_FEEDBACK_ROUNDS:
                _inject_retry_feedback(
                    _tool_messages, error_type="parse_error",
                    bad_content="",
                    model=getattr(self.cfg, "model", ""),
                )
                _feedback_injected_count += 1

            # ── MID-RUN STEER (tool-call boundary, 2026-09-29): messages the
            # user typed while this round ran land here as user messages —
            # directly after the last tool result, before the next POST.
            # Chat/direct/agentic runs share this loop. SINCE 2026-10-04 a
            # steer can carry IMAGES (screenshots) as content parts.
            if self._run_id:
                _steer_items = drain_steer_messages(self._run_id)
                _has_img_steer = any(_st["images"] for _st in _steer_items)
                _steer_can_vision = False
                if _has_img_steer:
                    from core.duo_helpers import model_supports_mmproj
                    _steer_can_vision = model_supports_mmproj(self.cfg.model)
                    if _steer_can_vision:
                        try:
                            from backend.llama_server_manager import manager as _mgr_vu
                            yield await self._emit({"type": "status", "content":
                                "🖼 image steer received — loading vision support (~15 s)…"})
                            await _mgr_vu.upgrade_port_to_vision(self._port)
                            if self.cfg.tool_mode != "direct":
                                self.cfg.allow_view_image = True
                        except (RuntimeError, OSError, httpx.HTTPError) as _vu_err:
                            yield await self._emit({"type": "status", "content":
                                f"⚠ vision upgrade failed: {str(_vu_err)[:100]}"})
                            _steer_can_vision = False
                    else:
                        yield await self._emit({"type": "status", "content":
                            f"⚠ Image attachment in steer dropped — '{self.cfg.model}' is not multimodal or has no mmproj."})
                for _st in _steer_items:
                    _imgs_use = _st["images"] if _steer_can_vision else []
                    yield await self._emit({"type": "steer",
                                            "content": str(_st["text"] or ""),
                                            "images": len(_st["images"] or [])})
                    if _imgs_use or str(_st.get("text") or "").strip():
                        _tool_messages.append(
                            _build_steer_user_message(_st["text"], _imgs_use))

            # ── after_round callback ──
            if self._on_after_round:
                _should_continue = await self._on_after_round(_msg, _tool_messages, _round, state)
                if not _should_continue:
                    if state.stop_reason == "completed":
                        state.stop_reason = "callback_abort"  # H-audit: was dead (init truthy)
                    break
        else:
            _exhausted = True   # A4: the for loop ran out, no break was taken

        # ── Final verification guard for openai_agent ──
        if self.cfg.verify_guard and state.verify_mutation_serial > state.verify_last_ok_serial:
            state.stop_reason = "verification_required_after_write"
            yield {"type": "token", "content": "Verification required: latest file mutations were not followed by a successful run_bash."}

        # A4 (audit 2026-11-03): only a loop that ran OUT of rounds is
        # "max_tool_rounds". A final answer delivered in the last allowed
        # round (break on content) is a success and must not be labelled a
        # limit hit - that appended "[Max. N tool rounds reached]" to a
        # complete answer.
        state.stop_reason = _final_stop_reason(
            state.stop_reason, state.rounds_used, self.cfg.max_rounds, _exhausted)
        state.prompt_tokens = self._usage_prompt
        state.completion_tokens = self._usage_completion
        state.cached_tokens = self._usage_cached
        state.gen_ms = self._usage_gen_ms
        state.decode_tps = self._usage_decode_tps

        if state.rounds_used >= self.cfg.max_rounds and not state.content_parts:
            _fallback = "[Tool-Agent: Max rounds reached, no output.]"
            state.content_parts.append(_fallback)
            yield {"type": "token", "content": _fallback}

        self.state = state

    # ── Internal helpers ──────────────────────────────────────────────

    async def _emit(self, event: dict) -> dict:
        return event

    async def _run_tool(self, name: str, args: dict) -> str:
        """Execute a tool, using custom_executor if provided."""
        if self._custom_executor:
            return await self._custom_executor(name, args)
        return await _run_inline_tool(
            name, args,
            workspace_lock=self._workspace_lock,
            workspace_dir=self._workspace or None,
            tool_mode=self.cfg.tool_mode,
            include_websearch=self.cfg.include_websearch,
            include_git=self.cfg.include_git,
        )

    async def _post_with_retry(self, payload: dict) -> tuple[dict | None, str, list[dict], list[dict]]:
        """POST to llama-server with retry loop. Returns (msg, content_text, tool_calls, events)."""
        from core.llm_transport import iter_tool_loop_post

        events: list[dict] = []
        _post_iter = iter_tool_loop_post(
            self,
            payload,
            stream=False,
            retry_allowed_fn=_retry_allowed,
            grammar_compatible_fn=_grammar_compatible,
            build_grammar_fn=_build_tool_call_grammar,
            inject_feedback_fn=_inject_retry_feedback,
            parse_sse_delta_fn=_parse_sse_delta,
            use_gbnf_grammar=_USE_GBNF_GRAMMAR,
        )
        async with contextlib.aclosing(_post_iter):
            async for ev in _post_iter:
                if isinstance(ev, tuple):
                    msg, content_text, tool_calls = ev
                    return msg, content_text, tool_calls, events
                events.append(ev)
        raise RuntimeError(f"Tool-POST: all {self.cfg.max_post_attempts} attempts failed")

    async def _post_stream_with_retry(self, payload: dict):
        """POST with retry for streaming — yields live token events, ends with (msg, content, tcs) tuple."""
        from core.llm_transport import iter_tool_loop_post

        _post_iter = iter_tool_loop_post(
            self,
            payload,
            stream=True,
            retry_allowed_fn=_retry_allowed,
            grammar_compatible_fn=_grammar_compatible,
            build_grammar_fn=_build_tool_call_grammar,
            inject_feedback_fn=_inject_retry_feedback,
            parse_sse_delta_fn=_parse_sse_delta,
            use_gbnf_grammar=_USE_GBNF_GRAMMAR,
        )
        async with contextlib.aclosing(_post_iter):
            async for ev in _post_iter:
                yield ev

    def _add_usage(
        self,
        usage,
        timings=None,
        gen_ms: float = 0.0,
        e2e_ms: float = 0.0,
        prompt_ms: float = 0.0,
    ) -> None:
        """Sum one response's usage block into the per-run counters."""
        if not isinstance(usage, dict):
            return
        def _n(value) -> int:
            try:
                return int(value or 0)
            except (TypeError, ValueError):
                return 0
        _pt = _n(usage.get("prompt_tokens"))
        _ct = _n(usage.get("completion_tokens"))
        _details = usage.get("prompt_tokens_details")
        _tim = timings if isinstance(timings, dict) else (usage.get("timings") if isinstance(usage.get("timings"), dict) else {})
        _cached = (
            _n(usage.get("cached_tokens"))
            or _n((_details or {}).get("cached_tokens"))
            or _n(usage.get("cache_n"))
            or _n((_tim or {}).get("cache_n"))
        )
        if _pt <= 0 and _ct <= 0:
            return
        from core.llm_transport import resolve_call_timings as _resolve_timings
        _r_gen_ms = float(gen_ms or 0.0)
        _r_e2e_ms = float(e2e_ms or 0.0)
        _r_prompt_ms = float(prompt_ms or 0.0)
        if _r_gen_ms <= 0.0 or _r_e2e_ms <= 0.0:
            _rg, _re, _rp, _r_dtps = _resolve_timings(
                usage, _tim, _r_e2e_ms or _r_gen_ms, fallback_gen_ms=_r_gen_ms,
            )
            if _r_gen_ms <= 0.0:
                _r_gen_ms = _rg
            if _r_e2e_ms <= 0.0:
                _r_e2e_ms = _re
            if _r_prompt_ms <= 0.0:
                _r_prompt_ms = _rp
        else:
            try:
                _r_dtps = float((_tim or {}).get("predicted_per_second") or 0.0)
            except (TypeError, ValueError):
                _r_dtps = 0.0
            if _r_dtps <= 0.0 and _ct > 0 and _r_gen_ms > 0.0:
                _r_dtps = _ct / (_r_gen_ms / 1000.0)
        self._usage_prompt = getattr(self, "_usage_prompt", 0) + _pt
        self._usage_completion = getattr(self, "_usage_completion", 0) + _ct
        self._usage_cached = getattr(self, "_usage_cached", 0) + _cached
        self._usage_gen_ms = float(getattr(self, "_usage_gen_ms", 0.0) or 0.0) + max(0.0, _r_gen_ms)
        self._usage_e2e_ms = float(getattr(self, "_usage_e2e_ms", 0.0) or 0.0) + max(0.0, _r_e2e_ms)
        self._usage_prompt_ms = float(getattr(self, "_usage_prompt_ms", 0.0) or 0.0) + max(0.0, _r_prompt_ms)
        self._usage_requests = int(getattr(self, "_usage_requests", 0) or 0) + 1
        if self._usage_requests == 1 and _r_dtps > 0.0:
            self._usage_decode_tps = _r_dtps
        elif self._usage_gen_ms > 0.0 and self._usage_completion > 0:
            self._usage_decode_tps = self._usage_completion / (self._usage_gen_ms / 1000.0)
        elif _r_dtps > 0.0:
            self._usage_decode_tps = _r_dtps
        else:
            self._usage_decode_tps = float(getattr(self, "_usage_decode_tps", 0.0) or 0.0)
        # Keep the published state in sync so a failed POST still reports the
        # tokens spent before the exception.
        _state = getattr(self, "state", None)
        if _state is not None:
            _state.prompt_tokens = self._usage_prompt
            _state.completion_tokens = self._usage_completion
            _state.cached_tokens = self._usage_cached
            _state.gen_ms = self._usage_gen_ms
            _state.e2e_ms = self._usage_e2e_ms
            _state.prompt_ms = self._usage_prompt_ms
            _state.decode_tps = self._usage_decode_tps
            _state.requests = self._usage_requests
        _u_phase = str(getattr(getattr(self, "cfg", None), "usage_phase", "") or "").strip()
        if _u_phase:
            self._pending_usage_event = {
                "type": "usage_meta",
                "phase": _u_phase,
                "completion_tokens": _ct,
                "prompt_tokens": _pt,
                "cached_tokens": _cached,
                "gen_ms": round(_r_gen_ms, 1),
                "e2e_ms": round(_r_e2e_ms, 1),
                "prompt_ms": round(_r_prompt_ms, 1),
                "decode_tps": round(_r_dtps, 2),
            }
