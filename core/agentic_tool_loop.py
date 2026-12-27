# -*- coding: utf-8 -*-
"""AgenticToolLoop  ToolLoop subclass with duo_runner's POST+retry logic."""
from __future__ import annotations
import asyncio, json, logging, re, time
from pathlib import Path
import httpx

from core.tool_loop import ToolLoop, ToolLoopConfig, _build_tool_call_grammar, _grammar_compatible, _USE_GBNF_GRAMMAR
from core.agentic_duo_state import DuoRoundState
from core.run_context import is_ctx_aborted
from core.duo_helpers import RE_THINK_CLEANUP as _RE_THINK_CLEANUP, parse_sse_delta as _parse_sse_delta, count_image_parts as _count_image_parts, CODER_VISION_NOTE as _CODER_VISION_NOTE
from core.llm_transport import (
    StreamError,
    LiveDecodeTracker as _LiveDecodeTracker,
    apply_tool_call_grammar as _t_apply_grammar,
    build_chat_url as _t_chat_url,
    disable_thinking_in_payload as _t_disable_thinking,
    drop_failed_images as _t_drop_images,
    extract_response_error_text as _t_err_text,
    is_image_error as _t_is_image_error,
    get_port_lock as _t_port_lock,
    iter_sse_json as _t_iter_sse,
    normalize_chat_payload as _t_norm_payload,
    parse_timings as _t_parse_timings,
    parse_usage as _t_parse_usage,
    probe_and_evict_slot as _t_probe_evict,
    should_retry_http_status as _t_should_retry_status,
    strip_payload_extras as _t_strip_extras,
)

# NOTE REPLACEMENT (2026-10-04): removing the note only
# stops the false claim - the model must KNOW the image is gone, or it
# improvises. Replace, don't strip.
_CODER_VISION_REPLACEMENT = (
    "\n\n[VISION UPDATE]: the image is NO LONGER in your context (it fell "
    "out of the window after earlier rounds). Work from the plan and the "
    "task text - do NOT invent visual details you cannot currently see.")

_MAX_LOST = 3  # lost connections in one round before the runner takes over
_DIAG_SLOT_LOG = (0.0, None)  # (checked_at, newest slot log | None)


def _diag_newest_slot_log():
    """Newest llama-server log, cached for 30 s.

    LONG-RUN-DIAG used to glob + stat ~30 rotated logs on every coder round;
    the newest path is stable for much longer (2026-11-07 audit).
    """
    global _DIAG_SLOT_LOG
    _now = time.time()
    if _now - _DIAG_SLOT_LOG[0] < 30.0:
        return _DIAG_SLOT_LOG[1]
    _path = None
    try:
        _logs = Path(__file__).resolve().parent.parent / "logs"
        _slots = sorted(_logs.glob("llama_server_*.log"),
                        key=lambda f: f.stat().st_mtime, reverse=True)
        if _slots:
            _path = _slots[0]
    except OSError:
        _path = None
    _DIAG_SLOT_LOG = (_now, _path)
    return _path


def _diag_read_slot_log_tail() -> str:
    """SYNC helper — run via asyncio.to_thread to keep glob/stat/read off-loop."""
    _slot_log = _diag_newest_slot_log()
    if _slot_log is None:
        return ""


    with _slot_log.open("rb") as _fh:
        _fh.seek(0, 2)
        _fh.seek(max(0, _fh.tell() - 40000))
        _path = _fh.read(40000).decode("utf-8", errors="replace")
    return _path


def _retract_vision_note_if_lost(msgs: list) -> list:
    """[VISION]-note handling when the outgoing window lost its image
    parts (2026-10-04, round 9 #4 / round 10 #3). Pure helper so the
    round-level branch in post_with_retry is unit-testable: makes the FULL
    decision itself - parts flowing (N>0) keeps the note, N==0 REPLACES it
    with an explicit 'image is gone, don't invent' line. Non-string
    content = untouched.

    ONCE PER RUN (2026-10-17): the note is appended only if it is not already
    in the message list. The earlier version appended it on EVERY round while
    the image stayed out of the window - measured with the real helper:
    5 rounds -> 5 identical notes, 995 extra chars, and it kept growing.
    """
    try:
        if _count_image_parts(msgs) != 0:
            return msgs
        # CACHE (task 4): the correction is APPENDED as a user note - the old
        # in-place system replace killed the prompt-cache prefix for the rest
        # of the run.
        _sys0 = msgs[0]
        if not (isinstance(_sys0, dict) and isinstance(_sys0.get("content"), str)
                and _CODER_VISION_NOTE in _sys0["content"]):
            return msgs
        _note = _CODER_VISION_REPLACEMENT.strip()
        _marker = _note[:40]
        for _m in msgs:
            if isinstance(_m, dict) and _marker and _marker in str(_m.get("content") or ""):
                return msgs          # already retracted in an earlier round
        msgs.append({"role": "user", "content": _note})
    except (AttributeError, IndexError, TypeError):
        pass
    return msgs

logger = logging.getLogger("hivemind.agentic_tool_loop")

# F11 (2026-11-08): the generic-5xx fall-through in post_with_retry used to
# retry ANY 500/502/503/504 up to max_post_attempts (duo_runner: 20) with the
# FULL prompt body - on a 35B slot that is hours of repeated prefill while
# the run looks alive, the exact bug F3 already fixed for llama_client.
# Policy (backend/llama_client._should_retry_http_status, F3 2026-11-07):
#   - an overflow-shaped error body never retries
#   - generic 500/502/504 are capped at 3 total attempts
#   - 408/429/503 keep the long retry (up to max_post_attempts, unchanged)
# The 500-recovery branches above (parse-json -> thinking off, CallExpression
# -> grammar/fallback) are self-bounded (parse_errors cap, one-shot
# fallbacks) and keep their own continue paths - untouched.


def _f3_should_retry_status(status_code: int, body: str, attempt: int,
                            max_attempts: int) -> bool:
    """True only when another POST attempt can plausibly succeed (F3 policy)."""
    return _t_should_retry_status(status_code, body, attempt, max_attempts)


class AgenticToolLoop(ToolLoop):
    """ToolLoop with duo_runner's configurable-attempt POST+retry+SSE-parse."""

    round_state: DuoRoundState

    def __init__(self, config: ToolLoopConfig, http_client: httpx.AsyncClient, *,
                 round_state: DuoRoundState, workspace: str = "", run_id: str = "",
                 emit_fn=None):
        super().__init__(config, http_client, round_state.current_port,
                         workspace=workspace, run_id=run_id)
        self.round_state = round_state
        self._emit_fn = emit_fn
        self._pending_events: list[str] = []
        # THINKING-RESCUE: accumulate thinking parts as an instance attribute too
        self._dr_thinking_parts: list[str] = []

    #  Public 

    def _guard_assistant_tail(self, dtool_msgs: list[dict], payload: dict,
                              result: dict) -> dict:
        """Prevent consecutive assistant-only rounds without tool results."""
        if dtool_msgs and dtool_msgs[-1].get("role") == "assistant":
            # COUNTERS-ON-STATE (audit 2026-11-03): a fresh loop instance is
            # built per round, so `self` counters reset and the 4x guard was
            # unreachable. Keep the count on the run-shared round_state.
            self.round_state.tail_guard_fires = int(
                getattr(self.round_state, "tail_guard_fires", 0) or 0) + 1
            self._tail_guard_fires = self.round_state.tail_guard_fires
            logger.warning(
                "[TAIL-GUARD] Messages end with assistant — fixing before POST "
                "(consecutive=%d, last 500 body: %s, first_err_body: %s)",
                self._tail_guard_fires,
                str(getattr(self.round_state, "last_err_body", "") or "")[:80],
                str(getattr(self.round_state, "first_err_body", "") or "")[:80],
            )
            if self._tail_guard_fires >= 4:
                logger.error(
                    "[TAIL-GUARD] %dx in a row without tool results  "
                    "tool round repeatedly yields nothing (server retry loop? VRAM?)  stopping.",
                    self._tail_guard_fires,
                )
                result["loop_detected"] = True
                result["dr_stream_ok"] = False
                raise RuntimeError(
                    "Tool round returned no tool results 4x in a row "
                    "(assistant ended without results) — loop stopped."
                )
            _recent = ""
            for _m in dtool_msgs[-8:]:
                try:
                    _recent += str(_m.get("content") or "") + "\n"
                except (AttributeError, TypeError, ValueError):
                    continue
            if "No tests found" in _recent and "[TEST-RESULT]" in _recent:
                _coach = (
                    "run_tests found NO test suite. If the project documents its own check "
                    "(e.g. 'python selftest.py'), run it via run_bash NOW; otherwise call "
                    "task_complete with status {completed, blockers, build_status}."
                )
            elif "VERIFY REQUIRED" in _recent:
                _coach = (
                    "Your task_complete was BLOCKED because a file write was not followed by "
                    "a successful verification. Call run_tests now (or the project's documented "
                    "check via run_bash), then call task_complete again."
                )
            else:
                _coach = (
                    "If your work is COMPLETE, call task_complete now with status "
                    "{completed: [...], blockers: [...], build_status}. "
                    "Otherwise continue with your next tool call."
                )
            dtool_msgs.append({
                "role": "user",
                "content": (
                    "[SYSTEM] Your previous response contained NO tool call — nothing was "
                    "executed and text-only responses do not advance the task. " + _coach
                ),
            })
            return {**payload, "messages": dtool_msgs}
        # RESET-ON-STATE (audit 2026-11-03): the counter lives on the
        # run-shared state; resetting only the per-instance mirror made
        # 4 non-consecutive text rounds stop a long run.
        self._tail_guard_fires = 0
        self.round_state.tail_guard_fires = 0
        return payload

    def _disable_thinking_for_retry(self, payload: dict, dtool_msgs: list[dict],
                                    *, reset_parse_errors: bool = False) -> dict:
        """Turn off tool-call thinking once and append the cache-safe [THINKING OFF] note."""
        self.round_state.think_runtime = False
        if reset_parse_errors:
            self.round_state.parse_errors = 0
        if not self.round_state.inject_no_think:
            self.round_state.inject_no_think = True
            # CACHE (task 4): was a full system-message rewrite (<|think_off|>
            # prefix) - now the appended note below carries the switch.
            dtool_msgs.append({
                "role": "user",
                "content": (
                    "[THINKING OFF] Tool-call JSON errors were "
                    "caused by thinking - continue WITHOUT a "
                    "thinking section in your next answer."
                ),
            })
            payload = {**payload, "messages": dtool_msgs}
        payload = _t_disable_thinking(
            payload,
            max_tokens=int(self.round_state.dtool_opts.get("num_predict", 800) or 800),
        )
        self.round_state.force_grammar = True
        return payload

    async def _handle_http_error(
        self,
        _resp,
        payload: dict,
        dtool_msgs: list[dict],
        result: dict,
        _parts: list[str],
        _dr_post_errors: dict[str, int],
        _post_attempt: int,
    ) -> tuple[str, dict]:
        """Handle non-200 HTTP responses inside post_with_retry.

        Returns ("continue", payload) to retry or ("break", payload) to exit
        the POST attempt loop. Unhandled 4xx / exhausted 5xx raise RuntimeError.
        """
        # IMAGE-FAIL (2026-12-09): a rejected image costs the image, not the
        # run. First the newest one (older prefix stays cached), then all.
        _img_body = await _t_err_text(_resp, limit=300)
        if (_post_attempt < self.cfg.max_post_attempts - 1
                and _t_is_image_error(_resp.status_code, _img_body)):
            _first = "image-dropped" not in _dr_post_errors
            _dropped = _t_drop_images(dtool_msgs, newest_only=_first)
            if _dropped:
                _dr_post_errors["image-dropped"] = _dr_post_errors.get("image-dropped", 0) + 1
                logger.warning("[IMAGE-FAIL] HTTP %s: %s - retrying without %d image(s)",
                               _resp.status_code, _img_body[:200], _dropped)
                await self._emit({"type": "status", "content":
                    f"⚠ The server could not process {_dropped} image(s) — "
                    "continuing without them."})
                return "continue", _t_norm_payload({**payload, "messages": dtool_msgs})

        #  5xx Handler
        if _resp.status_code in (500, 502, 503, 504) and _post_attempt < self.cfg.max_post_attempts - 1:
            _dr_post_errors["5xx"] = _dr_post_errors.get("5xx", 0) + 1
            _err_body = await _t_err_text(_resp, limit=300)
            if not self.round_state.first_err_body and _err_body:
                self.round_state.first_err_body = f"HTTP 500: {_err_body[:150]}"
                await self._emit({"type": "status", "content": f"⚠ {self.round_state.first_err_body}"})

            if _resp.status_code == 500 and "parse" in _err_body.lower():
                _dr_post_errors["500-parse-json"] = _dr_post_errors.get("500-parse-json", 0) + 1
                self.round_state.parse_errors += 1
                if self.round_state.think_runtime:
                    payload = self._disable_thinking_for_retry(
                        payload, dtool_msgs, reset_parse_errors=True
                    )
                    await self._emit({
                        "type": "status",
                        "content": "⚠ Tool thinking caused JSON errors — disabling thinking for tool calls and retrying.",
                    })
                    dtool_msgs.append({"role": "assistant", "content": "[tool-call JSON parse failed while thinking was enabled]"})
                    dtool_msgs.append({"role": "user", "content": "Retry the same step with thinking disabled."})
                    return "continue", payload
                if self.round_state.parse_errors >= 3:
                    _parts.append(f"The model's tool calls were cut off {self.round_state.parse_errors} times in a row.")
                    # A5 (audit 2026-11-03): a loop-detected stop
                    # is a handled end, not a missing stream.
                    result["dr_stream_ok"] = True
                    result["loop_detected"] = True
                    result["stop_error"] = _parts[-1]
                    return "break", payload
                self.round_state.force_grammar = True
                dtool_msgs.append({"role": "assistant", "content": "[previous tool call was truncated]"})
                dtool_msgs.append({"role": "user", "content": (
                    f"[JSON parse error #{self.round_state.parse_errors}]: "
                    f"Use edit_file for smaller changes. "
                    f"Use plain JSON for tool call arguments  no markdown code blocks (```json ... ```)."
                )})
                await self._emit({
                    "type": "status",
                    "content": f"⚠ Tool call was cut off ({self.round_state.parse_errors}/3) — asking for a smaller one.",
                })
                return "continue", payload

            if _resp.status_code == 500 and "CallExpression" in _err_body:
                if self.round_state.think_runtime:
                    payload = self._disable_thinking_for_retry(payload, dtool_msgs)
                    await self._emit({
                        "type": "status",
                        "content": "⚠ Grammar crash (CallExpression) — disabling tool thinking and retrying.",
                    })
                    return "continue", payload
                if not self.round_state.no_extras_fallback:
                    _dr_post_errors["500-fallback-stripped"] = _dr_post_errors.get("500-fallback-stripped", 0) + 1
                    self.round_state.no_extras_fallback = True
                    payload = _t_strip_extras(payload)
                    self.round_state.force_grammar = True
                    await self._emit({
                        "type": "status",
                        "content": "⚠ 500 despite Thinking=off — stripping extras and retrying.",
                    })
                    return "continue", payload
                _dr_post_errors["500-like(thinking_off)"] = _dr_post_errors.get("500-like(thinking_off)", 0) + 1
                self.round_state.last_err_body = _err_body[:200] or "(HTTP 500 with empty body)"
                return "break", payload

            # F11 (2026-11-08): apply the F3 policy
            # (backend/llama_client._should_retry_http_status):
            # overflow-shaped body -> fail now, plain 500/502/504 -> 3 total
            # attempts, 408/429/503 keep the long retry.
            if not _f3_should_retry_status(
                    _resp.status_code, _resp.text[:2000],
                    _post_attempt, self.cfg.max_post_attempts):
                self.round_state.last_err_body = (
                    _err_body[:200]
                    or f"(HTTP {_resp.status_code} with empty body)")
                return "break", payload

            await asyncio.sleep(1.5 + min(1.0, _post_attempt * 0.1))
            await self._emit({"type": "status", "content": f"⚠ Server {_resp.status_code}, retry {_post_attempt+1}/{self.cfg.max_post_attempts}"})
            return "continue", payload

        #  4xx / final-attempt 5xx Handlers
        _err_body = await _t_err_text(_resp, limit=300)

        if _resp.status_code == 404:
            _dr_post_errors["404"] = _dr_post_errors.get("404", 0) + 1
            self.round_state.http_404_retries += 1
            if self.round_state.http_404_retries <= 2:
                await self._emit({
                    "type": "status",
                    "content": f"⚠ Tool loop HTTP 404 (attempt {self.round_state.http_404_retries}/2) — rebinding model port",
                })
                await _t_probe_evict(
                    self.round_state.exec_model,
                    check_health=False,
                    evict_first=True,
                )
                result["dport"] = await self._ensure_loaded(self.round_state.exec_model)
                self.round_state.cached_port = result["dport"]
                return "continue", payload
            _parts.append("[Tool loop HTTP 404: endpoint still unavailable after recovery.]")
            result["dr_stream_ok"] = True   # A5: handled stop
            result["loop_detected"] = True
            result["stop_error"] = _parts[-1]
            return "break", payload

        if _resp.status_code == 400 and any(k in _err_body.lower() for k in ("exceed", "context", "token", "prompt")):
            _dr_post_errors["400-context-overflow"] = _dr_post_errors.get("400-context-overflow", 0) + 1
            self.round_state.ctx_overflows += 1
            if self.round_state.ctx_overflows > 3:
                # Compressing did not help: the same request would fail forever.
                result["dr_stream_ok"] = True
                result["loop_detected"] = True
                result["stop_error"] = f"HTTP 400 (context overflow): {_err_body}"
                return "break", payload
            await self._emit({"type": "status", "content": "⚠ Context overflow (HTTP 400) — forcing compression"})
            result["force_compress"] = True
            result["dr_stream_ok"] = True  # Signal: no crash, just needs compress
            return "break", payload

        # GRAMMAR-GUARD recovery (2026-08-25): 400 'Cannot use custom
        # grammar' -> strip grammar + retry immediately
        if _resp.status_code == 400 and payload.get("grammar") and "grammar" in _err_body.lower():
            _dr_post_errors["400-grammar-stripped"] = _dr_post_errors.get("400-grammar-stripped", 0) + 1
            payload.pop("grammar", None)
            await self._emit({
                "type": "status",
                "content": "\u26a0 Grammar+tools rejected by server \u2014 stripped grammar, retrying\u2026",
            })
            return "continue", payload

        if _resp.status_code == 400:
            _dr_post_errors["400-other"] = _dr_post_errors.get("400-other", 0) + 1
            _parts.append(f"[Tool round error HTTP 400: {_err_body}]")
            result["dr_stream_ok"] = True   # A5: handled stop
            # STOP-TRUTH (2026-12-09): loop_detected only ends the round loop;
            # stop_error makes the runner report tool_round_error, not a loop.
            result["loop_detected"] = True
            result["stop_error"] = _parts[-1]
            return "break", payload

        _dr_post_errors[f"unhandled-{_resp.status_code}"] = _dr_post_errors.get(f"unhandled-{_resp.status_code}", 0) + 1
        raise RuntimeError(f"llama-server {_resp.status_code}: {_err_body}")

    async def _log_usage_telemetry(
        self,
        usage_final: dict,
        prompt_timings: dict | None,
        gen_t0: float,
    ) -> None:
        """Emit per-round [CACHE], [PERF], and [DECODE-DROP] telemetry."""
        try:
            _cached = int(usage_final.get("cached_tokens") or 0)
            _pt = int(usage_final.get("prompt_tokens") or 0)
            if _pt <= 0:
                return
            _gen_s = round(time.monotonic() - gen_t0, 1)
            _pre_n = int((prompt_timings or {}).get("prompt_n") or 0)
            # VRAM-TREND (2026-10-27): sample free VRAM asynchronously
            # only when INFO logging is enabled (no blocking PDH/nvidia-smi on event loop).
            _free_mib = None
            if logger.isEnabledFor(logging.INFO):
                try:
                    from backend.llama_vram_table import get_live_gpu_free_mib as _vfree
                    _free_mib = await asyncio.to_thread(_vfree)
                except (ImportError, OSError, AttributeError):
                    _free_mib = None
            logger.info(
                "[CACHE] round=%s prompt=%d cached=%d reuse=%.0f%% "
                "gen=%.1fs decode=%.1ft/s prefill_n=%d tok_out=%d "
                "vram_free=%s",
                getattr(self.round_state, "exec_model", "?"),
                _pt, _cached,
                (100.0 * _cached / _pt) if _pt else 0.0,
                _gen_s,
                float(getattr(self.round_state, "decode_tps", 0.0) or 0.0),
                _pre_n,
                int(usage_final.get("completion_tokens") or 0),
                f"{int(_free_mib)}MiB" if _free_mib is not None else "n/a",
            )
            try:
                from utils.perf_log import perf_line as _pl, perf_enabled as _perf_on
                if _perf_on():
                    logger.info(_pl(
                        kind="main",
                        model=getattr(self.round_state, "exec_model", "?"),
                        port=getattr(self.round_state, "port", ""),
                        usage=usage_final,
                        timings={
                            "prompt_n": _pre_n,
                            "prompt_ms": (prompt_timings or {}).get("prompt_ms"),
                            "predicted_n": usage_final.get("completion_tokens"),
                            "predicted_per_second": getattr(self.round_state, "decode_tps", None),
                        },
                    ))
            except (ImportError, AttributeError, TypeError) as _perf_err:
                logger.debug("[PERF] skipped: %s", _perf_err)
            # DECODE-DROP-WATCH (2026-10-30): warn only, NEVER auto-restart.
            try:
                from utils.perf_log import decode_warn_enabled as _ddw_on
                _dt = float(getattr(self.round_state, "decode_tps", 0.0) or 0.0)
                if _ddw_on() and _dt > 0:
                    _hist = getattr(self.round_state, "decode_hist", None)
                    if _hist is None:
                        _hist = []
                        self.round_state.decode_hist = _hist
                    _prev = _hist[-8:]
                    _hist.append(_dt)
                    if len(_prev) >= 5:
                        _sorted = sorted(_prev)
                        _med = _sorted[len(_sorted) // 2]
                        if _med > 0 and _dt < 0.5 * _med:
                            logger.warning(
                                "[DECODE-DROP] round decode %.2f t/s < 50%% of median %.2f t/s "
                                "(last %d rounds) — warning only, no restart",
                                _dt, _med, len(_prev),
                            )
            except (ImportError, TypeError, ValueError, IndexError):
                pass
        except Exception as exc:
            logger.debug("[USAGE-TELEMETRY] skipped: %s", exc)

    async def _check_drift_cut(
        self,
        buf: str,
        check_at: int,
        detect_fn,
        *,
        status_msg: str,
        appr_scope: str,
        tr_stage,
    ) -> tuple[bool, int]:
        """Throttled repetition-drift probe; clears staged approval and emits status on hit."""
        if len(buf) < check_at:
            return False, check_at
        next_check = len(buf) + 64
        if not detect_fn(buf):
            return False, next_check
        if appr_scope:
            tr_stage._clear_staged_approval(appr_scope)
        await self._emit({"type": "status", "content": status_msg})
        return True, next_check

    async def _record_round_telemetry(
        self,
        payload: dict,
        result: dict,
        usage_final: dict | None,
        prompt_timings: dict | None,
        ttfb_ms: int | None,
        t_last_ms: int | None,
        finish_reason: str | None,
    ) -> None:
        """Append round telemetry row, optional debug dump, CPT-EMA, and write-calibration log."""
        from core import telemetry as _tel
        try:
            _tel_msgs = payload.get("messages") or []
            try:
                from core.state import settings as _dump_settings
                if (_tel.should_dump(_dump_settings)
                        and not getattr(self.round_state, "request_dump_done", False)):
                    self.round_state.request_dump_done = True
                    _tel.dump_request(
                        "coder", getattr(self.round_state, "chat_id", ""),
                        _tel_msgs, payload.get("tools"),
                        extra={"prompt_tokens": (usage_final or {}).get("prompt_tokens")})
            except (OSError, ValueError) as _diag_exc:
                logger.debug("[DEBUG-DUMP] request dump skipped: %s", _diag_exc)
            _tel_hashes, _tel_fdi = _tel.message_hashes(_tel_msgs)
            try:
                _tel_chars = sum(
                    len(str(_m.get("content", "") or ""))
                    + len(str(_m.get("tool_calls", "") or ""))
                    for _m in _tel_msgs
                )
                from core.budgets import update_cpt_ema as _update_cpt_ema
                _update_cpt_ema(
                    self.round_state.exec_model,
                    _tel_chars,
                    int((usage_final or {}).get("prompt_tokens") or 0),
                )
            except (OSError, ValueError) as _diag_exc:
                logger.debug("[CPT-EMA] update skipped: %s", _diag_exc)
            _tel_tools = [
                _tfn
                for _tk in sorted(result["dr_tool_calls_acc"].keys())
                if (_tfn := str(((result["dr_tool_calls_acc"][_tk].get("function")) or {}).get("name", "") or ""))
            ]
            _diag_ub = None
            _diag_free_ram = None
            _diag_accept = None
            try:
                from backend.llama_config import LLAMA_UBATCH as _lc_ub
                _diag_ub = int(_lc_ub)
            except (ImportError, AttributeError, TypeError, ValueError):
                pass
            try:
                from backend.llama_manager_utils import _available_ram_gb as _avail_ram
                _ram_v = _avail_ram()
                if _ram_v is not None:
                    _diag_free_ram = round(float(_ram_v), 2)
            except (ImportError, OSError, TypeError, ValueError):
                pass
            try:
                _txt = await asyncio.to_thread(_diag_read_slot_log_tail)
                if _txt:
                    _am = re.findall(r"draft acceptance = ([\d.]+)", _txt)
                    if _am:
                        _diag_accept = float(_am[-1])
            except (OSError, ValueError) as _diag_exc:
                logger.debug("[LONG-RUN-DIAG] slot log read: %s", _diag_exc)
            _tls = payload.get("tools") or []
            _tls_sig = (
                len(_tls),
                tuple(
                    ((_t.get("function") or {}).get("name", ""),
                     len(str((_t.get("function") or {}).get("description", "") or "")))
                    for _t in _tls if isinstance(_t, dict)
                ),
            )
            _tsc = getattr(self.round_state, "_schema_chars_cache", None)
            if _tsc and _tsc[0] == _tls_sig:
                _tools_schema_chars = _tsc[1]
            else:
                _tools_schema_chars = sum(len(json.dumps(_t)) for _t in _tls) or None
                try:
                    setattr(self.round_state, "_schema_chars_cache", (_tls_sig, _tools_schema_chars))
                except (AttributeError, TypeError):
                    pass
            _cur_pt = int((usage_final or {}).get("prompt_tokens") or 0)
            _cur_ct = int((usage_final or {}).get("cached_tokens") or 0)
            _cur_cid = _tel.compression_id()
            _cur_port = result.get("dport")
            _prev_tel = getattr(self.round_state, "_prev_tel_cache", None)
            _prev_pt_logged = None
            if (
                isinstance(_prev_tel, tuple)
                and len(_prev_tel) == 4
                and _cur_pt > 4000
                and _prev_tel[0] > 4000
                and _prev_tel[2] == _cur_cid
                and _prev_tel[3] == _cur_port
                and _tel_fdi >= _prev_tel[1]
                and _cur_ct < int(_prev_tel[0] * 0.85)
            ):
                _prev_pt_logged = _prev_tel[0]
                logger.warning(
                    "[CACHE-DROP] unexpected tail-append cache drop: prev_pt=%d pt=%d "
                    "cached=%d (%.0f%%) fdi=%d n=%d->%d model=%s port=%s",
                    _prev_tel[0], _cur_pt, _cur_ct,
                    (100.0 * _cur_ct / _cur_pt) if _cur_pt else 0.0,
                    _tel_fdi, _prev_tel[1], len(_tel_msgs),
                    getattr(self.round_state, "exec_model", "?"), _cur_port,
                )
            if _cur_pt > 0:
                try:
                    setattr(self.round_state, "_prev_tel_cache",
                            (_cur_pt, len(_tel_msgs), _cur_cid, _cur_port))
                except (AttributeError, TypeError):
                    pass
            await asyncio.to_thread(_tel.append_round, {
                "phase": "coder",
                "model": getattr(self.round_state, "exec_model", None),
                "max_tokens": getattr(self.round_state, "max_tokens", None),
                "prompt_tokens": (usage_final or {}).get("prompt_tokens"),
                "prev_prompt_tokens": _prev_pt_logged,
                "cached_tokens": (usage_final or {}).get("cached_tokens"),
                "cache_miss": (
                    (usage_final or {}).get("cached_tokens") == 0
                    and _cur_pt > 4000
                ) or None,
                "tools_schema_chars": _tools_schema_chars,
                "prompt_n": (prompt_timings or {}).get("prompt_n"),
                "prompt_ms": (prompt_timings or {}).get("prompt_ms"),
                "prompt_tps": (prompt_timings or {}).get("prompt_per_second"),
                "completion_tokens": (usage_final or {}).get("completion_tokens"),
                "gen_ms": (usage_final or {}).get("gen_ms"),
                "e2e_ms": (usage_final or {}).get("e2e_ms"),
                "decode_tps": (usage_final or {}).get("decode_tps"),
                "ub": _diag_ub,
                "free_ram_gb": _diag_free_ram,
                "draft_acceptance": _diag_accept,
                "finish_reason": finish_reason,
                "port": _cur_port,
                "ttfb_ms": ttfb_ms,
                "t_last_ms": t_last_ms,
                "tools": ",".join(_tel_tools) or None,
                "compression_id": _cur_cid,
                "n_messages": len(_tel_msgs),
                "first_diff_idx": _tel_fdi,
                "msg_hash_first": _tel_hashes[0] if _tel_hashes else None,
                "msg_hash_last": _tel_hashes[-1] if _tel_hashes else None,
            })
        except Exception:
            logger.exception("[TELEMETRY-APPEND-FAIL]")
        try:
            _cal_chars = 0
            _cal_names = []
            for _ck in sorted(result["dr_tool_calls_acc"].keys()):
                _ctc = result["dr_tool_calls_acc"][_ck]
                _cfn = str((_ctc.get("function") or {}).get("name", "") or "")
                if _cfn in ("write_file", "write_file_append", "edit_file",
                            "patch_file", "replace_lines"):
                    _cal_chars += len(str((_ctc.get("function") or {}).get("arguments", "") or ""))
                    _cal_names.append(_cfn)
            if _cal_chars > 0 and usage_final:
                _cal_toks = max(1, int(usage_final.get("completion_tokens") or 0))
                logger.info(
                    "[WRITE-CALIBRATION] completion_tokens=%d write_args_chars=%d "
                    "ratio=%.2f chars/tok tools=%s finish=%s",
                    _cal_toks, _cal_chars, _cal_chars / _cal_toks,
                    ",".join(_cal_names) or "?", finish_reason or "?")
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, ZeroDivisionError):
            pass

    async def _finalize_staged_approval(
        self,
        dr_tcs: list[dict],
        tr_stage,
        tr_scope: str,
        *,
        card_live: bool,
        drift_cut: bool,
        aborted_mid: bool,
        finish_reason: str | None,
    ) -> None:
        """Clear or canonically bind staged approval cards after the stream completes."""
        _has_truncated_args = False
        for _ctc in dr_tcs:
            _raw_cargs = (_ctc.get("function") or {}).get("arguments")
            if isinstance(_raw_cargs, str) and _raw_cargs.strip():
                try:
                    _parsed_chk = json.loads(_raw_cargs)
                    if not isinstance(_parsed_chk, dict):
                        _has_truncated_args = True
                        break
                except ValueError:
                    _has_truncated_args = True
                    break
        if drift_cut or aborted_mid or finish_reason in ("drift", "length") or _has_truncated_args:
            if tr_scope:
                tr_stage._clear_staged_approval(tr_scope)
            return
        if not tr_scope:
            return
        # CARD-REFRESH + C5a/b canonical args binding:
        try:
            _matched_gated = False
            for _ctc in dr_tcs:
                _cfn = str((_ctc.get("function") or {}).get("name", "") or "")
                if _cfn in tr_stage._APPROVAL_TOOLS or tr_stage._approval_active_for(_cfn):
                    _matched_gated = True
                    _raw_cargs = (_ctc.get("function") or {}).get("arguments")
                    if isinstance(_raw_cargs, dict):
                        _cargs = _raw_cargs
                    elif isinstance(_raw_cargs, str) and _raw_cargs.strip():
                        _cargs = json.loads(_raw_cargs)
                    else:
                        _cargs = {}
                    _canon_key = tr_stage._canonical_approval_key(_cfn, _cargs)
                    _args_hash = tr_stage._canonical_args_hash(_cfn, _cargs)
                    _real_prev = tr_stage._approval_preview(_cargs, tool=_cfn)
                    if card_live or tr_scope in tr_stage._card_staged:
                        tr_stage._card_staged[tr_scope] = {
                            "tool": _cfn,
                            "approval_key": _canon_key,
                            "args_hash": _args_hash,
                        }
                    _pre_dec = tr_stage._approval_pre_decisions.get(tr_scope)
                    if isinstance(_pre_dec, dict) and card_live:
                        _pre_tool = _pre_dec.get("tool")
                        if _pre_tool and _pre_tool != _cfn:
                            tr_stage._clear_staged_approval(tr_scope)
                        elif not _pre_dec.get("args_hash") and not _pre_dec.get("approval_key"):
                            _pre_kind = tr_stage._parse_approval_answer(_pre_dec.get("answer", ""))
                            if _pre_kind in ("once", "repo"):
                                # Never retroactively bind an early approve to unseen final arguments.
                                tr_stage._approval_pre_decisions.pop(tr_scope, None)
                            else:
                                _pre_dec["tool"] = _pre_tool or _cfn
                                _pre_dec["approval_key"] = _canon_key
                                _pre_dec["args_hash"] = _args_hash
                        elif (
                            (_pre_dec.get("args_hash") and _pre_dec["args_hash"] != _args_hash)
                            or (_pre_dec.get("approval_key") and _pre_dec["approval_key"] != _canon_key)
                        ):
                            tr_stage._approval_pre_decisions.pop(tr_scope, None)
                    _pend = tr_stage._pending_approvals.get(tr_scope)
                    if isinstance(_pend, dict):
                        _was_generating = str(_pend.get("preview", "")).startswith("(generating")
                        _pend["approval_key"] = _canon_key
                        _pend["args_hash"] = _args_hash
                        if _was_generating:
                            _pend["preview"] = _real_prev
                            await self._emit({
                                "type": "approval_request",
                                "run_id": tr_scope,
                                "tool": _cfn,
                                "preview": _real_prev,
                                "approval_key": _canon_key,
                            })
                    break
            if card_live and not _matched_gated:
                tr_stage._clear_staged_approval(tr_scope)
        except (KeyError, AttributeError, TypeError, ValueError):
            pass

    async def post_with_retry(self, payload: dict, *, dtool_msgs: list[dict],
                              ctx, _parts: list[str]) -> dict:
        """POST with configurable-attempt retry + SSE parse. Returns result dict with keys:
        dr_msg, dr_content_parts, dr_thinking_parts, dr_tool_calls_acc, dport.
        Modifies duo state (think_runtime, inject_no_think, parse_errors, etc.).
        Calls ctx.emit() for status/token events.
        Raises RuntimeError if all attempts fail.
        """
        payload = _t_norm_payload(payload)
        result = {
            "dr_msg": None, "dr_content_parts": [], "dr_thinking_parts": [],
            "dr_tool_calls_acc": {}, "dport": self.round_state.current_port,
            "dr_finish_reason": None,
        }
        _dr_post_errors: dict[str, int] = {}
        _dr_stream_partial = False
        _dr_aborted_mid = False
        payload = self._guard_assistant_tail(dtool_msgs, payload, result)

        # IMAGES-IN-REQUEST (2026-10-04) + NOTE-RETRACT ON LOSS:
        _outgoing_imgs = _count_image_parts(payload.get("messages") or dtool_msgs)
        logging.getLogger("hivemind.tool_loop").info(
            "[TOOL-LOOP] model=%s port=%s images_in_request=%d",
            self.cfg.model, result.get("dport"), _outgoing_imgs)
        _before = dtool_msgs[0].get("content") if dtool_msgs and isinstance(dtool_msgs[0], dict) else None
        _before_len = len(dtool_msgs)
        _retract_vision_note_if_lost(dtool_msgs)
        _retracted = (
            (len(dtool_msgs) != _before_len)
            or (isinstance(_before, str) and dtool_msgs and isinstance(dtool_msgs[0].get("content"), str)
                and _before != dtool_msgs[0]["content"])
        )
        if _retracted:
            logging.getLogger("hivemind.tool_loop").info(
                "[TOOL-LOOP][VISION-GATE] [VISION] note replaced - round carries "
                "no image parts anymore (images_in_request=0)")
            if not getattr(self.round_state, "_vision_note_retract_emitted", False):
                try:
                    setattr(self.round_state, "_vision_note_retract_emitted", True)
                    await self._emit({"type": "status",
                        "content": "ℹ The image is no longer in the coder's context "
                                   "(window) - later rounds work from the plan only."})
                except (AttributeError, TypeError):
                    pass

        _post_attempt = 0
        _lost = 0  # connections; the runner reloads the model after _MAX_LOST
        for _post_attempt in range(self.cfg.max_post_attempts):
            _dr_stream_partial = False
            try:
                if _USE_GBNF_GRAMMAR and getattr(self.round_state, "force_grammar", False):
                    self.round_state.force_grammar = False
                    payload, _g_status = _t_apply_grammar(
                        payload, _grammar_compatible, _build_tool_call_grammar
                    )
                    if _g_status == "skipped_tools_active":
                        await self._emit({"type": "status",
                            "content": "\u26a0 Grammar-forced retry skipped \u2014 tools active (server rejects grammar+tools)"})
                    elif _g_status == "applied":
                        await self._emit({"type": "status",
                            "content": "🔒 Grammar-forced retry (tool-call JSON constrained)"})
                _timeout = httpx.Timeout(connect=10.0, read=self.round_state.tool_read_timeout_s, write=10.0, pool=5.0)
                _gen_t0 = time.monotonic()
                _ttfb_ms = None
                _t_first_tok_mono: float | None = None
                _t_last_ms = None
                _dr_prompt_timings = None
                _dr_pred_ms = 0.0
                _dr_prompt_ms = 0.0
                setattr(self.round_state, "decode_tps", 0.0)
                _stream_loop_action = ""
                async with _t_port_lock(result["dport"]), self._client.stream(
                    "POST", _t_chat_url(result["dport"]),
                    json=payload, timeout=_timeout,
                ) as _resp:
                    if _resp.status_code >= 400:
                        _action, payload = await self._handle_http_error(
                            _resp, payload, dtool_msgs, result,
                            _parts, _dr_post_errors, _post_attempt,
                        )
                        if _action == "continue":
                            continue
                        break

                    #  status 200: parse SSE stream
                    result["dr_content_parts"] = []
                    result["dr_thinking_parts"] = []
                    result["dr_tool_calls_acc"] = {}
                    _dr_finish_reason: str | None = None
                    _dr_usage_final: dict | None = None
                    from tools import runner as _tr_stage
                    from tools.runner import (_APPROVAL_TOOLS as _gated_tool_names,
                                              _parse_approval_answer as _parse_appr_ans)
                    _appr_scope = str(_tr_stage._current_run_id.get() or "")
                    _card_live = False
                    _dr_denied_mid = False
                    _deny_tool = ""
                    _deny_note = ""
                    from utils.tool import (
                        arguments_repetition_drift as _arg_drift,
                        text_repetition_drift as _text_drift,
                        thinking_drift as _think_drift,
                    )
                    _drift_args_buf = ""
                    _drift_args_chk = 256
                    _drift_think_buf = ""
                    _drift_cont_buf = ""
                    _drift_think_chk = 320
                    _drift_cont_chk = 320
                    _drift_cut = False
                    _emitted_tool_gen = False
                    _dr_prompt_timings = None
                    _decode_tracker = _LiveDecodeTracker()
                    async for _sse_chunk in _t_iter_sse(_resp):
                        self._diag_chunk_n = getattr(self, '_diag_chunk_n', 0) + 1
                        if _ttfb_ms is None:
                            _ttfb_ms = int((time.monotonic() - _gen_t0) * 1000)
                        _t_last_ms = int((time.monotonic() - _gen_t0) * 1000)
                        _sse_usage = _sse_chunk.get("usage")
                        _sse_timings = _sse_chunk.get("timings") or {}
                        _sse_choices = _sse_chunk.get("choices") or [{}]
                        _sse_delta_peek = _sse_choices[0].get("delta", {}) if isinstance(_sse_choices[0], dict) else {}
                        if _t_first_tok_mono is None and isinstance(_sse_delta_peek, dict) and (
                            _sse_delta_peek.get("content")
                            or _sse_delta_peek.get("reasoning_content")
                            or _sse_delta_peek.get("thinking")
                            or _sse_delta_peek.get("reasoning")
                            or _sse_delta_peek.get("tool_calls")
                        ):
                            _t_first_tok_mono = time.monotonic()
                        if _sse_timings.get("predicted_per_second"):
                            try:
                                setattr(self.round_state, "decode_tps", float(
                                    _sse_timings["predicted_per_second"]))
                            except (TypeError, ValueError):
                                pass
                        if _sse_timings.get("predicted_ms"):
                            try:
                                _dr_pred_ms = float(_sse_timings["predicted_ms"])
                            except (TypeError, ValueError):
                                pass
                        if _sse_timings.get("prompt_ms"):
                            try:
                                _dr_prompt_ms = float(_sse_timings["prompt_ms"])
                            except (TypeError, ValueError):
                                pass
                        _parsed_timings = _t_parse_timings(_sse_timings)
                        if _parsed_timings is not None:
                            _dr_prompt_timings = _parsed_timings
                        _e2e_ms = int((time.monotonic() - _gen_t0) * 1000)
                        _raw_ct = int(_sse_usage.get("completion_tokens") or 0) if isinstance(_sse_usage, dict) else 0
                        _dtps_cur = float(getattr(self.round_state, "decode_tps", 0.0) or 0.0)
                        if _dr_pred_ms > 0:
                            _dec_ms = _dr_pred_ms
                        elif _dtps_cur > 0 and _raw_ct > 0:
                            _dec_ms = (_raw_ct / _dtps_cur) * 1000.0
                        elif _t_first_tok_mono is not None:
                            _dec_ms = max(1.0, (time.monotonic() - _t_first_tok_mono) * 1000.0)
                        elif _dr_prompt_ms > 0 and _e2e_ms > _dr_prompt_ms:
                            _dec_ms = max(1.0, _e2e_ms - _dr_prompt_ms)
                        else:
                            _dec_ms = float(_e2e_ms)
                        if _dtps_cur <= 0 and _raw_ct > 0 and _dec_ms > 0:
                            _dtps_cur = round(_raw_ct / (_dec_ms / 1000.0), 2)
                            setattr(self.round_state, "decode_tps", _dtps_cur)
                        _parsed_usage = _t_parse_usage(
                            _sse_usage,
                            gen_ms=int(round(_dec_ms)),
                            decode_tps=(_dtps_cur or None),
                            e2e_ms=_e2e_ms,
                            prompt_ms=(_dr_prompt_ms if _dr_prompt_ms > 0 else None),
                        )
                        if _parsed_usage is not None:
                            _dr_usage_final = _parsed_usage
                            await self._log_usage_telemetry(_dr_usage_final, _dr_prompt_timings, _gen_t0)
                        _sse_fr = _sse_choices[0].get("finish_reason")
                        if _sse_fr:
                            _dr_finish_reason = _sse_fr
                        _sse_delta = _sse_choices[0].get("delta", {})
                        if is_ctx_aborted(ctx):
                            _dr_aborted_mid = True
                            break
                        if _card_live and not _dr_denied_mid:
                            _pre_dec = _tr_stage._approval_pre_decisions.get(_appr_scope)
                            if _pre_dec is not None:
                                _pre_raw = str(_pre_dec.get("answer", "") or "")
                                if _pre_raw and _parse_appr_ans(_pre_raw) == "deny":
                                    _deny_tool = str(_pre_dec.get("tool") or "")
                                    _deny_note = str(_pre_dec.get("note", "") or "")
                                    _tr_stage._clear_staged_approval(_appr_scope)
                                    _dr_denied_mid = True
                                    logger.warning(
                                        "[APPROVAL] denied mid-stream: %s (scope=%r) — aborting generation",
                                        _deny_tool or "?", _appr_scope)
                                    break
                        _sse_cont, _sse_think = _parse_sse_delta(
                            _sse_delta,
                            tool_calls_acc=result["dr_tool_calls_acc"],
                            thinking_keys=("thinking", "reasoning_content", "reasoning"),
                        )
                        if _sse_cont:
                            result["dr_content_parts"].append(_sse_cont)
                            _drift_cont_buf += _sse_cont
                            if len(_drift_cont_buf) > 8192:
                                _drift_cont_buf = _drift_cont_buf[-4096:]
                                _drift_cont_chk = len(_drift_cont_buf) + 64
                            await self._emit({"type": "token", "content": _sse_cont})
                            _dr_stream_partial = True
                        if _sse_think:
                            result["dr_thinking_parts"].append(_sse_think)
                            self._dr_thinking_parts.append(_sse_think)
                            _drift_think_buf += _sse_think
                            if len(_drift_think_buf) > 8192:
                                _drift_think_buf = _drift_think_buf[-4096:]
                                _drift_think_chk = len(_drift_think_buf) + 64
                            await self._emit({"type": "thinking_token", "content": _sse_think})
                            _dr_stream_partial = True
                        _wtc = _sse_delta.get("tool_calls") or []
                        _had_tc_args = False
                        _tc_act_name = ""
                        _tc_live_parts: list[str] = []
                        for _tc_d in _wtc:
                            _tc_idx = _tc_d.get("index", 0)
                            _acc = result["dr_tool_calls_acc"].get(_tc_idx, {})
                            _acc_fn = str((_acc.get("function") or {}).get("name", "") or "")
                            if _acc_fn:
                                _tc_act_name = _acc_fn
                            _tc_fn_delta = str(((_tc_d.get("function") or {}).get("name")) or "")
                            _tc_args = str(((_tc_d.get("function") or {}).get("arguments")) or "")
                            if _tc_args:
                                _tc_live_parts.append(_tc_args)
                            elif _tc_fn_delta:
                                _tc_live_parts.append(_tc_fn_delta)
                            if _tc_args:
                                _had_tc_args = True
                                _drift_args_buf += _tc_args
                                if len(_drift_args_buf) > 32768:
                                    _drift_args_buf = _drift_args_buf[-16384:]
                                    _drift_args_chk = len(_drift_args_buf) + 64
                                if _acc_fn in _gated_tool_names or _acc_fn.startswith("mcp_"):
                                    _emitted_tool_gen = True
                                    await self._emit({"type": "tool_gen",
                                                      "name": _acc_fn,
                                                      "index": _tc_idx,
                                                      "call_id": str(_acc.get("id") or ""),
                                                      "content": _tc_args})
                            if not _card_live and (_acc_fn in _gated_tool_names or _acc_fn.startswith("mcp_")) \
                                    and _tr_stage._approval_active_for(_acc_fn):
                                _stage_args = None
                                _raw_sa = (_acc.get("function") or {}).get("arguments")
                                if isinstance(_raw_sa, dict):
                                    _stage_args = _raw_sa
                                elif isinstance(_raw_sa, str) and _raw_sa.strip().startswith("{"):
                                    try:
                                        _parsed_sa = json.loads(_raw_sa)
                                        if isinstance(_parsed_sa, dict) and _parsed_sa:
                                            _stage_args = _parsed_sa
                                    except ValueError:
                                        _stage_args = None
                                await _tr_stage.stage_approval_card(
                                    _appr_scope, _acc_fn, self._emit, args=_stage_args)
                                if _appr_scope:
                                    _card_live = True
                        _live_txt = ""
                        _live_act = ""
                        if _tc_live_parts:
                            _live_txt = "".join(_tc_live_parts)
                            _live_act = _tc_act_name or "tool"
                        elif _sse_think:
                            _live_txt = _sse_think
                            _live_act = "thinking"
                        elif _sse_cont:
                            _live_txt = _sse_cont
                            _live_act = "writing"
                        _srv_ct = int(_sse_usage.get("completion_tokens") or 0) if isinstance(_sse_usage, dict) else 0
                        if _live_txt or _srv_ct > 0:
                            _dl_ev = _decode_tracker.observe(
                                now=time.monotonic(),
                                delta_text=_live_txt,
                                activity=_live_act,
                                server_total_tokens=(_srv_ct if _srv_ct > 0 else None),
                            )
                            if _dl_ev is not None:
                                await self._emit(_dl_ev)
                        if not _drift_cut and _had_tc_args:
                            _drift_cut, _drift_args_chk = await self._check_drift_cut(
                                _drift_args_buf, _drift_args_chk, _arg_drift,
                                status_msg="⚠ repetition drift in tool-call arguments — cutting generation early",
                                appr_scope=_appr_scope, tr_stage=_tr_stage,
                            )
                            if _drift_cut:
                                _dr_finish_reason = "drift"
                                break
                        if not _drift_cut:
                            _drift_cut, _drift_think_chk = await self._check_drift_cut(
                                _drift_think_buf, _drift_think_chk, _think_drift,
                                status_msg="⚠ The model only repeats itself while thinking — stopping that and letting it act.",
                                appr_scope=_appr_scope, tr_stage=_tr_stage,
                            )
                            if _drift_cut:
                                _dr_finish_reason = "thinking_drift"
                                break
                        if not _drift_cut:
                            _drift_cut, _drift_cont_chk = await self._check_drift_cut(
                                _drift_cont_buf, _drift_cont_chk, _text_drift,
                                status_msg="⚠ repetition drift in output — cutting generation early",
                                appr_scope=_appr_scope, tr_stage=_tr_stage,
                            )
                            if _drift_cut:
                                _dr_finish_reason = "drift"
                                break

                    logger.info("[STREAM-DIAG] ended chunks=%d usage=%s fr=%s",
                                getattr(self, '_diag_chunk_n', -1),
                                _dr_usage_final is not None, _dr_finish_reason)
                    if _emitted_tool_gen and _dr_finish_reason in ("length", "drift"):
                        _rst_names = [
                            str(((result["dr_tool_calls_acc"][k].get("function")) or {}).get("name") or "")
                            for k in sorted(result["dr_tool_calls_acc"].keys())
                        ]
                        _rst_tool = next((n for n in _rst_names if n), "")
                        await self._emit({
                            "type": "tool_gen_reset",
                            "reason": str(_dr_finish_reason),
                            "tool": _rst_tool,
                        })
                    if _dr_usage_final:
                        await self._emit({"type": "usage_meta", "phase": "coder", **_dr_usage_final})
                    result["dr_finish_reason"] = _dr_finish_reason
                    result["dr_usage_final"] = _dr_usage_final
                    await self._record_round_telemetry(
                        payload, result, _dr_usage_final, _dr_prompt_timings,
                        _ttfb_ms, _t_last_ms, _dr_finish_reason,
                    )
                    _dr_tcs = [result["dr_tool_calls_acc"][k] for k in sorted(result["dr_tool_calls_acc"].keys())]
                    await self._finalize_staged_approval(
                        _dr_tcs, _tr_stage, str(_tr_stage._current_run_id.get() or ""),
                        card_live=_card_live, drift_cut=_drift_cut,
                        aborted_mid=_dr_aborted_mid, finish_reason=_dr_finish_reason,
                    )
                    _dr_content_joined = "".join(result["dr_content_parts"]).strip()
                    if _dr_content_joined and "<think" in _dr_content_joined:
                        _dr_content_joined = _RE_THINK_CLEANUP.sub("", _dr_content_joined).strip()
                    result["dr_msg"] = {"role": "assistant", "content": _dr_content_joined or None,
                                        "tool_calls": [] if _dr_aborted_mid else _dr_tcs}
                    _ctk = payload.get("chat_template_kwargs")
                    if (
                        isinstance(_ctk, dict)
                        and _ctk.get("preserve_thinking")
                        and result.get("dr_thinking_parts")
                    ):
                        result["dr_msg"]["reasoning_content"] = "".join(result["dr_thinking_parts"])
                    if _dr_aborted_mid and not _dr_finish_reason:
                        result["dr_finish_reason"] = "abort"

                    if _dr_denied_mid:
                        result["dr_msg"] = {"role": "assistant",
                                            "content": _dr_content_joined or None,
                                            "tool_calls": []}
                        result["dr_tool_calls_acc"] = {}
                        result["dr_finish_reason"] = None
                        _fb = "The user DENIED this action"
                        if _deny_tool:
                            _fb += f" ({_deny_tool})"
                        _fb += " while it was being generated"
                        _fb += (f". User message: {_deny_note}" if _deny_note
                                else ". Take a different approach.")
                        _sys_note = f"[SYSTEM] {_fb}"
                        if dtool_msgs and isinstance(dtool_msgs[-1], dict) and dtool_msgs[-1].get("role") == "user":
                            _prev_c = dtool_msgs[-1].get("content")
                            if isinstance(_prev_c, list):
                                dtool_msgs[-1] = {**dtool_msgs[-1], "content": list(_prev_c) + [{"type": "text", "text": f"\n\n{_sys_note}"}]}
                            else:
                                dtool_msgs[-1] = {**dtool_msgs[-1], "content": (f"{_prev_c}\n\n{_sys_note}" if _prev_c else _sys_note)}
                        else:
                            dtool_msgs.append({"role": "user", "content": _sys_note})
                        payload = {**payload, "messages": dtool_msgs}
                        if _post_attempt < self.cfg.max_post_attempts - 1:
                            await self._emit({"type": "status",
                                "content": "Denied. Generation aborted, the model takes a different approach."})
                            _stream_loop_action = "continue"
                        else:
                            result["dr_stream_ok"] = True
                            _stream_loop_action = "break"
                    else:
                        result["dr_stream_ok"] = True
                        _stream_loop_action = "break"

                if (
                    _dr_prompt_timings is not None
                    and _dr_prompt_timings.get("prompt_ms", 0) > 0
                    and _dr_prompt_timings.get("prompt_n", 0) > 0
                ):
                    try:
                        from core.budgets import update_prefill_ema as _upe
                        await asyncio.to_thread(
                            _upe,
                            self.round_state.exec_model,
                            _dr_prompt_timings["prompt_n"]
                            / (_dr_prompt_timings["prompt_ms"] / 1000.0),
                            prompt_n=_dr_prompt_timings["prompt_n"],
                        )
                    except (ImportError, OSError, ValueError, TypeError, ZeroDivisionError) as _ema_err:
                        logger.debug("[PREFILL-EMA] update failed: %s", _ema_err)

                if _stream_loop_action == "continue":
                    continue
                if _stream_loop_action == "break":
                    break

            except httpx.ConnectError:
                _lost += 1
                if _lost < _MAX_LOST and _post_attempt < self.cfg.max_post_attempts - 1:
                    _dr_post_errors["ConnectError"] = _dr_post_errors.get("ConnectError", 0) + 1
                    _srv_alive = await _t_probe_evict(
                        self.round_state.exec_model,
                        client=self._client,
                        port=result["dport"],
                        check_health=True,
                        evict_first=True,
                    )
                    if not _srv_alive:
                        await self._emit({"type": "status",
                            "content": f"⚠ llama-server for {self.round_state.exec_model} crashed — restarting (attempt {_lost+1}/{_MAX_LOST})"})
                    else:
                        await self._emit({"type": "status",
                            "content": f"⚠ Port {result['dport']} unreachable, retrying in 5s"})
                    await asyncio.sleep(5.0)
                    result["dport"] = await self._ensure_loaded(self.round_state.exec_model)
                    self.round_state.cached_port = result["dport"]
                else:
                    raise
            except (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError, StreamError) as _dr_rt_err:
                from tools import runner as _tr_err
                _tr_err._clear_staged_approval(str(_tr_err._current_run_id.get() or ""))
                _dr_post_errors[type(_dr_rt_err).__name__] = _dr_post_errors.get(type(_dr_rt_err).__name__, 0) + 1
                _lost += 1
                if _dr_stream_partial:  # nothing of it is in the history yet, no tool ran
                    await self._emit({"type": "tool_gen_reset", "reason": "lost", "tool": "",
                                      "text": "".join(result["dr_content_parts"])})
                if _lost < _MAX_LOST and _post_attempt < self.cfg.max_post_attempts - 1:
                    await asyncio.sleep(3.0)
                    await self._emit({"type": "status", "content": f"⚠ Stream interrupted, retry ({_lost}/{_MAX_LOST})"})
                    continue
                raise

        if not result.get("dr_stream_ok"):
            _err_detail = ", ".join(f"{k}={v}x" for k, v in sorted(_dr_post_errors.items())) if _dr_post_errors else "none"
            raise RuntimeError(f"Tool-POST: stream not received after {_post_attempt+1} attempts. Errors: {_err_detail}"
                              + (f" | last 500 body: {self.round_state.last_err_body}" if self.round_state.last_err_body else ""))

        return result

    #  Helpers 

    async def _emit(self, event: dict) -> dict:
        # THINKING-RESCUE (2026-08-22): buffer events serially — so the
        # duo_runner can replay the thinking chunks when the stream was aborted.
        try:
            self._pending_events.append(
                f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            )
            if len(self._pending_events) > 400:
                del self._pending_events[: len(self._pending_events) - 400]
        except (TypeError, ValueError) as exc:
            logger.debug("_emit: event is not JSON-serializable and was dropped: %s", exc)
        if self._emit_fn:
            try:
                await self._emit_fn(event)
            except Exception as exc:
                logger.debug("_emit_fn failed: %s", exc)
        # Same contract as ToolLoop._emit (returns the event); no caller in
        # this loop consumes it, but the override must stay signature-clean.
        return event

    async def _ensure_loaded(self, model: str) -> int:
        from backend.llama_server_manager import manager as _lsm
        if getattr(self.round_state, "think_runtime", False):
            from core.model_sampling import model_supports_thinking as _atl_mst
            if _atl_mst(model):
                from backend.manager_load import set_reasoning_override as _set_atl_ro
                _set_atl_ro(_lsm, model, True)
        return await _lsm.ensure_loaded(
            model, num_ctx=self.round_state.dtool_opts.get("num_ctx", 4096),
            n_parallel=1, pin=True,
            vision=bool(self.round_state.dtool_opts.get("vision", False)))
