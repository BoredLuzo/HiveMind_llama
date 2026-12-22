"""Ctx-meter + SWA warning round (F13, 2026-11-08).

The per-round context meter, sliding-window (SWA) reprefill warning and the
60%/85% runtime notices were the last pure-emit block inside the tool loop.
Moved verbatim into a small result object; the runner emits the events and
appends the messages in order. No loop control.

The ctx-shrink round (F13, 2026-11-08) lives here too: the emergency-evict
plus mask-before-compress decision block of the tool loop, moved verbatim
into a small result object (`_CtxShrinkResult`). The runner emits the
collected status events and keeps the LLM compression cycle.
"""
from __future__ import annotations

import dataclasses
import logging

from backend.llama_server_manager import manager as _lsm
from context.compression import _evict_stale_tool_outputs
from context.ctx_guard import (
    decide_context_action as _decide_context_action,
    DEFAULT_EVICT_TARGET_PCT as _EVICT_TARGET_PCT,
    DEFAULT_EVICT_HARD_FLOOR_PCT as _EVICT_HARD_FLOOR_PCT,
    rebase_shrink_calibration as _rebase_shrink_calibration,
)
from core.duo.preflight import calib_est_tokens as _calib_tokens
from utils.token import (
    IMAGE_TOKENS_ESTIMATE as _IMAGE_TOKENS_ESTIMATE,
    estimate_ctx_tokens as _estimate_ctx_tokens,
)

logger = logging.getLogger("hivemind.duo")

# Masking aims 20% below compress_threshold (clamped above hard_floor_tokens)
# so subsequent rounds reuse the KV cache instead of re-busting every 1-2 rounds.
_MASK_HEADROOM_FACTOR = 0.80
# a masking that ends this close above its target still counts
_MASK_TARGET_SLACK = 1.05


@dataclasses.dataclass
class _CtxMeterResult:
    ctx_pressure_peak: float = 0.0
    swa_triggered_compress: bool = False
    force_compress_next: bool = False
    ctx_critical_warned: bool = False
    ctx_pressure_warned: bool = False
    events: list = dataclasses.field(default_factory=list)
    messages: list = dataclasses.field(default_factory=list)


def _ctx_meter_round(
    *, dtool_ctx, dport, est_tokens, real_prompt_tokens, real_cached_tokens,
    guard_tokens, ctx_compressions, max_compressions,
    ctx_pressure_peak, swa_triggered_compress, force_compress_next,
    ctx_critical_warned, ctx_pressure_warned, total_tool_rounds: int = 1,
) -> _CtxMeterResult:
    """Build the ctx_meter/SWA events and the 60%/85% runtime notices."""
    res = _CtxMeterResult(
        ctx_pressure_peak=ctx_pressure_peak,
        swa_triggered_compress=swa_triggered_compress,
        force_compress_next=force_compress_next,
        ctx_critical_warned=ctx_critical_warned,
        ctx_pressure_warned=ctx_pressure_warned,
    )
    if dtool_ctx > 0:
        res.ctx_pressure_peak = max(
            float(ctx_pressure_peak), float(est_tokens) / float(dtool_ctx))
        _swa_win = 0
        try:
            for _s in _lsm._slots:
                if _s.port == dport and _s.swa_window:
                    _swa_win = _s.swa_window
                    break
        except (AttributeError, TypeError, RuntimeError, OSError):
            pass
        _swa_over = bool(_swa_win and est_tokens > _swa_win * 0.85)
        if _swa_over and total_tool_rounds <= 0:
            # Round-0 guard: the base prompt alone already exceeds the reported
            # sliding window (typical for hybrid SWA + global-attention models
            # reporting a small local window like 1024 on a 65k context).
            # Compressing before any tool output exists is a guaranteed no-op;
            # mark SWA compression handled for this chunk so Round 1 does not
            # immediately fire a futile compression either.
            _swa_warn = False
            res.swa_triggered_compress = True
        else:
            _swa_warn = _swa_over
        res.events.append({
            "type": "ctx_meter",
            "est_tokens": int(real_prompt_tokens or est_tokens),
            "real_tokens": int(real_prompt_tokens),
            "ctx_limit": int(dtool_ctx),
            "cached_tokens": int(real_cached_tokens),
            "compressing": False,
            "swa_window": _swa_win,
            "swa_warning": _swa_warn,
        })
        if _swa_warn:
            res.events.append({
                "type": "system_warning",
                "code": "swa_reprefill_zone",
                "message": (f"Context ({int(est_tokens)} tok) approaching SWA "
                            f"window ({_swa_win} tok) — reprefill slowdown expected"),
            })
            if not res.swa_triggered_compress:
                res.swa_triggered_compress = True
                if ctx_compressions < max_compressions:
                    res.force_compress_next = True
    _ctx_pct = int((guard_tokens / dtool_ctx) * 100) if dtool_ctx > 0 else 0
    if _ctx_pct >= 85 and not res.ctx_critical_warned:
        _can_still_compress = (max_compressions > 0 and ctx_compressions < max_compressions)
        _crit_body = (
            "Context will auto-compress shortly — prefer batching or targeted reads until compression runs."
            if _can_still_compress
            else "Stop reading new files. Complete current edits and call task_complete."
        )
        res.messages.append({
            "role": "user",
            "content": (
                "[RUNTIME NOTICE] "
                f"[CTX CRITICAL: ~{_ctx_pct}% full] {_crit_body}"
            ),
        })
        res.ctx_critical_warned = True
    elif _ctx_pct >= 60 and not res.ctx_pressure_warned:
        res.messages.append({
            "role": "user",
            "content": (
                "[RUNTIME NOTICE] "
                f"[CTX: ~{_ctx_pct}% full] Avoid large reads. "
                "Prefer targeted read_file(start_line/end_line) "
                "and search_code over full-file reads."
            ),
        })
        res.ctx_pressure_warned = True
    return res


@dataclasses.dataclass
class _CtxShrinkResult:
    compress_ok: bool = False
    guard_decision: object = None
    est_tokens: int = 0
    guard_tokens: int = 0
    masked_n: int = 0
    events: list = dataclasses.field(default_factory=list)


def _est_ctx_int(messages: list[dict], image_tokens: int) -> int:
    if int(image_tokens) == _IMAGE_TOKENS_ESTIMATE:
        return int(_estimate_ctx_tokens(messages))
    return int(_estimate_ctx_tokens(messages, image_tokens=int(image_tokens)))


def _ctx_shrink_round(
    *, dtool_ctx, compress_threshold, est_tokens, guard_tokens,
    can_compress, force_compress_next, total_tool_rounds, dtool_msgs,
    tool_ctx_lru, coder_real_prompt_tokens, coder_est_at_real,
    recent_focus_paths, mask_enabled, cache_horizon: int = 0,
    evicted_paths_out: list[str] | None = None,
    image_tokens: int = _IMAGE_TOKENS_ESTIMATE,
    coder_real_at_msgs_len: list | None = None,
) -> _CtxShrinkResult:
    """Emergency-evict + mask-before-compress decision.

    Mutates `dtool_msgs` (in-place eviction) and rebases `coder_real_prompt_tokens`
    / `coder_est_at_real` + `res.guard_tokens` whenever eviction/masking shrinks
    the context, so follow-up checks see post-shrink counts and the next round
    keeps the calibrated clamp factor.
    """
    res = _CtxShrinkResult(est_tokens=int(est_tokens), guard_tokens=int(guard_tokens))
    # CACHE-FRIENDLY (2026-09-04): compression is the
    # primary shrink. In-place semantic eviction is ONLY
    # the emergency valve when no compression is left
    # (cap reached) AND the context is >90% full. Between
    # two compressions the history stays append-only ->
    # the llama.cpp prefix cache stays alive and rounds
    # are fast (tail prefill only).
    # LEGACY-REMOVAL (2026-09-09): the in-place-eviction A/B branch
    # (duo_cache_friendly_ctx=False) is gone; compression-first is the
    # only regime.
    res.guard_decision = _decide_context_action(
        guard_tokens=int(res.guard_tokens),
        ctx_tokens=int(dtool_ctx),
        threshold=int(compress_threshold),
        can_compress=can_compress,
        force_compress=bool(force_compress_next),
    )
    res.compress_ok = (res.guard_decision.action == "compress")
    # First-round protection: the initial context
    # (explore/static map) may only be compressed via
    # threshold after >=1 tool round (emergency >90%
    # still OK).
    if res.compress_ok and res.guard_decision.reason == "threshold" and total_tool_rounds <= 0:
        res.compress_ok = False
    # EMERGENCY-EVICT (bounded two-pass): the same block
    # ran byte-identically twice; each pass re-decides and
    # only a still-emergency second pass evicts again.
    for _ in range(2):
        if res.compress_ok or res.guard_decision.action != "emergency_evict":
            break
        _est_before_evict = int(res.est_tokens)
        _evicted_n = _evict_stale_tool_outputs(
            messages=dtool_msgs,
            lru=tool_ctx_lru,
            target_token_budget=int(dtool_ctx * _EVICT_TARGET_PCT),
            hard_floor_tokens=int(dtool_ctx * _EVICT_HARD_FLOOR_PCT),
            protect_paths=recent_focus_paths,
            cache_horizon=cache_horizon,
            evicted_paths_out=evicted_paths_out,
        )
        if _evicted_n > 0:
            _real_before_evict = int(res.guard_tokens)
            # METER-FIX: pre-eviction real prompt tokens are stale now.
            # Rebase to the post-evict estimate so _decide_context_action sees
            # the post-eviction count and the next round keeps the calibrated
            # 1.05 clamp factor (a zero reset forced the 1.35 factor).
            _raw_after = _est_ctx_int(dtool_msgs, image_tokens)
            _rebase_shrink_calibration(
                coder_real_prompt_tokens, coder_est_at_real, _raw_after,
            )
            if coder_real_at_msgs_len:
                coder_real_at_msgs_len[0] = len(dtool_msgs)
            res.est_tokens = _calib_tokens(
                coder_real_prompt_tokens,
                coder_est_at_real,
                _raw_after,
            )
            res.guard_tokens = int(res.est_tokens)
            logger.warning(
                "[CTX-EVICT-EMERGENCY] est_before=%d evicted=%d est_after=%d ctx=%d target=%d hard_floor=%d real_before=%d reason=%s",
                _est_before_evict, _evicted_n, int(res.est_tokens), int(dtool_ctx),
                int(dtool_ctx * _EVICT_TARGET_PCT), int(dtool_ctx * _EVICT_HARD_FLOOR_PCT), _real_before_evict,
                res.guard_decision.reason,
            )
            res.events.append({
                "type": "status",
                "content": (
                    f"🧹 Emergency context eviction (no compression left): {_evicted_n} "
                    "stale tool output(s) replaced by recall markers."
                ),
            })
        res.guard_decision = _decide_context_action(
            guard_tokens=int(res.guard_tokens),
            ctx_tokens=int(dtool_ctx),
            threshold=int(compress_threshold),
            can_compress=can_compress,
            force_compress=bool(force_compress_next),
        )
        res.compress_ok = (res.guard_decision.action == "compress")
        # First-round protection: the initial context
        # (explore/static map) may only be compressed via
        # threshold after >=1 tool round (emergency >90%
        # still OK).
        if res.compress_ok and res.guard_decision.reason == "threshold" and total_tool_rounds <= 0:
            res.compress_ok = False
    # MASK-FIRST (2026-10-14, audit phase 4): the
    # deterministic observation masking (stale tool
    # outputs -> recall markers, same machinery as the
    # emergency valve) runs BEFORE the LLM summary
    # decision. No LLM call, no slot evict, bounded to
    # the threshold target — and it can CLEAR
    # compress_ok, so the LLM compression below only
    # fires when masking alone was not enough.
    # Settings toggle: duo_mask_before_compress.
    # MASK-HEADROOM (2026-12-14): mask down to 80% of compress_threshold
    # (clamped above hard_floor_tokens) so subsequent rounds reuse the KV cache
    # instead of crossing the threshold and re-busting the prefix every 1-2 rounds.
    # ALL-OR-NOTHING (2026-12-22): a masking makes the engine read almost the
    # whole prompt again (140-270 s at 150k tokens), a compression 10-20 s. One
    # that misses its target only buys a few rounds until the next, so it is
    # taken back and the compression runs now, with the tool outputs intact.
    if res.compress_ok and mask_enabled:
        _mask_floor = int(dtool_ctx * _EVICT_HARD_FLOOR_PCT)
        _mask_target = max(_mask_floor, int(compress_threshold * _MASK_HEADROOM_FACTOR))
        # both are real tokens, the masking counts estimated ones
        _real, _est = int(coder_real_prompt_tokens[0] or 0), int(coder_est_at_real[0] or 0)
        _est_per_real = _est / _real if _real > 0 and _est > 0 else 1.0
        _msgs_before = list(dtool_msgs)
        _masked_paths: list[str] = []
        try:
            res.masked_n = _evict_stale_tool_outputs(
                messages=dtool_msgs,
                lru=tool_ctx_lru,
                target_token_budget=int(_mask_target * _est_per_real),
                hard_floor_tokens=int(_mask_floor * _est_per_real),
                protect_paths=recent_focus_paths,
                cache_horizon=cache_horizon,
                evicted_paths_out=_masked_paths,
            )
        except (OSError, RuntimeError, ValueError, TypeError, KeyError,
                AttributeError, IndexError) as _mask_err:
            logger.warning("[CTX-MASK] failed: %s", _mask_err)
            res.masked_n = 0
        if res.masked_n > 0:
            _raw_after = _est_ctx_int(dtool_msgs, image_tokens)
            _after = _calib_tokens(coder_real_prompt_tokens, coder_est_at_real, _raw_after)
            if _after > min(int(compress_threshold), _mask_target * _MASK_TARGET_SLACK):
                for _i, _m in enumerate(_msgs_before):
                    if dtool_msgs[_i] is not _m:
                        tool_ctx_lru.mark_evicted(_i, False)
                dtool_msgs[:] = _msgs_before
                logger.info(
                    "[CTX-MASK] %d output(s) would leave %d, target %d - not masked, compressing instead",
                    res.masked_n, _after, _mask_target,
                )
                res.masked_n = 0
                return res
            # Stale pre-mask real prompt tokens must be rebased so
            # res.guard_tokens reflects the post-mask estimate and the next
            # round keeps the calibrated clamp factor.
            _rebase_shrink_calibration(
                coder_real_prompt_tokens, coder_est_at_real, _raw_after,
            )
            if coder_real_at_msgs_len:
                coder_real_at_msgs_len[0] = len(dtool_msgs)
            if evicted_paths_out is not None:
                evicted_paths_out.extend(_masked_paths)
            res.est_tokens = _calib_tokens(
                coder_real_prompt_tokens,
                coder_est_at_real,
                _raw_after,
            )
            res.guard_tokens = int(res.est_tokens)
            res.compress_ok = False
            res.events.append({"type": "status",
                "content": f"🧹 Context masked: {res.masked_n} stale tool output(s) removed — no summary needed."})
            logger.info(
                "[CTX-MASK] masked=%d est_after=%d threshold=%d (LLM compression skipped)",
                res.masked_n, int(res.est_tokens), int(compress_threshold),
            )
    return res
