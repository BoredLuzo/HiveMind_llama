# -*- coding: utf-8 -*-
"""Cache-friendly context guard decisions (pure, testable).

Design (2026-09-04):
- The llama.cpp prefix cache needs a byte-/token-identical prompt history.
- The decision "when to compress vs. when to evict in place (emergency
  only)" is wrapped here as a pure function so it can be unit-tested
  without the duo_runner loop.
- Threshold (auto, when there is no UI override):
    guard_tokens > P1 (cache floor: auto_floor * ctx)   OR
    ctx - guard_tokens < reserve  (overflow safety for small ctx / large
    num_predict)
  Effective threshold = min(P1, ctx - reserve) -> compression starts at
  whichever trigger comes first. For large contexts P1 dominates.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from utils.token import CHARS_PER_TOKEN as _CPT

logger = logging.getLogger("hivemind.ctx_guard")

# ── Defaults (overridden per call from the settings) ──────────
DEFAULT_COMPRESS_FLOOR = 0.70          # compress from X% context (matches settings default)
DEFAULT_EMERGENCY_PCT = 0.90           # emergency eviction only above 90%
DEFAULT_EVICT_TARGET_PCT = 0.70        # in-place eviction target
DEFAULT_EVICT_HARD_FLOOR_PCT = 0.62    # emergency eviction hard floor
DEFAULT_OVERFLOW_RESERVE = 1024        # extra reserve on top of num_predict (P2)
DEFAULT_MIN_FREE_TOKENS = 0            # 0 = auto (see resolve_compress_threshold)
DEFAULT_PARTIAL_POST_FRACTION = 0.60   # partial target: context <=60% after compression
DEFAULT_PARTIAL_MIN_TAIL_MSGS = 8      # minimum raw tail (messages) for partial


@dataclass
class ContextDecision:
    """Decision of the guard logic for the next tool round."""
    action: str = "none"               # none | compress | emergency_evict
    reason: str = ""
    compress_mode: str = "full"        # full | partial (only with action=compress)
    cut_index: int = -1                # for partial; -1 = computed by the caller
    can_compress: bool = True
    threshold: int = 0
    extras: dict = field(default_factory=dict)


def _to_num(value, default):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def resolve_compress_threshold(
    *,
    ctx_tokens: int,
    num_predict: int = 0,
    ui_threshold: int = 0,
    auto_floor: float = DEFAULT_COMPRESS_FLOOR,
    min_free_tokens: int = DEFAULT_MIN_FREE_TOKENS,
    overflow_reserve: int = DEFAULT_OVERFLOW_RESERVE,
) -> int:
    """Effective compression threshold (guard_tokens at which compression starts).

    - ui_threshold > 0  -> exact UI override (absolute tokens).
    - otherwise auto: min(P1 = auto_floor*ctx, P2 = ctx - reserve), where
          reserve = max(num_predict + overflow_reserve, min_free_tokens).
    """
    ctx_tokens = int(ctx_tokens or 0)
    if ctx_tokens <= 0:
        return 0
    if ui_threshold is not None and int(ui_threshold) > 0:
        return int(ui_threshold)

    floor = _to_num(auto_floor, DEFAULT_COMPRESS_FLOOR)
    floor = max(0.10, min(0.95, floor))
    p1 = int(ctx_tokens * floor)

    num_predict = max(0, int(num_predict or 0))
    reserve = max(
        num_predict + int(overflow_reserve or 0),
        int(min_free_tokens or 0),
    )
    p2 = max(0, ctx_tokens - reserve)

    threshold = min(p1, p2) if p2 > 0 else p1
    return max(1, threshold)


def decide_context_action(
    *,
    guard_tokens: int,
    ctx_tokens: int,
    threshold: int = 0,
    can_compress: bool = True,
    force_compress: bool = False,
    swa_warn: bool = False,
    emergency_pct: float = DEFAULT_EMERGENCY_PCT,
) -> ContextDecision:
    """Decide between `compress`, `emergency_evict` and `none`.

    Rules:
    - force_compress / swa_warn / guard > threshold / guard > 90%  -> compress,
      provided compression is available (can_compress).
    - If compression is no longer available (cap reached) and guard > 90%,
      only emergency_evict is left (in place, an accepted cache bust).
    - Below that: do nothing (append-only, the cache stays intact).
    """
    ctx_tokens = int(ctx_tokens or 0)
    guard = int(guard_tokens or 0)

    dec = ContextDecision(can_compress=bool(can_compress))
    if ctx_tokens <= 0 or guard <= 0:
        dec.action = "none"
        dec.reason = "no-context"
        return dec

    if threshold is None or int(threshold) <= 0:
        threshold = resolve_compress_threshold(ctx_tokens=ctx_tokens)
    dec.threshold = int(threshold)

    emergency_tokens = int(ctx_tokens * _to_num(emergency_pct, DEFAULT_EMERGENCY_PCT))

    over_threshold = guard > dec.threshold
    over_emergency = guard > emergency_tokens

    if can_compress and (force_compress or swa_warn or over_threshold or over_emergency):
        reason = (
            "force" if force_compress else
            ("swa" if swa_warn else
             ("emergency-90" if over_emergency else "threshold"))
        )
        dec.action = "compress"
        dec.reason = reason
        dec.extras = {"guard_tokens": guard, "emergency_tokens": emergency_tokens}
        return dec

    if not can_compress and over_emergency:
        dec.action = "emergency_evict"
        dec.reason = "no-compress-cap-reached"
        dec.extras = {"guard_tokens": guard, "emergency_tokens": emergency_tokens}
        return dec

    dec.action = "none"
    dec.reason = "append-only"
    return dec


def should_use_partial(
    *,
    partial_enabled: bool,
    messages: list,
    min_tail_msgs: int = DEFAULT_PARTIAL_MIN_TAIL_MSGS,
) -> bool:
    """Partial compression only when enough "old" history sits before the tail.

    The rebuild replaces [.. cut ..] with a summary and keeps the tail
    from the cut on byte-identical at the end (-> the llama.cpp --cache-reuse
    KV shift can save the suffix). Needs at least a few messages before the tail.
    """
    if not partial_enabled:
        return False
    msgs = messages or []
    if len(msgs) < int(min_tail_msgs) + 2:
        return False
    return True


def clamp_request_max_tokens(
    *,
    est_tokens: int,
    ctx_tokens: int,
    max_output: int = 0,
    factor: float = 1.35,
    reserve_tokens: int = 768,
    min_output: int = 256,
) -> int:
    """Dynamic output reserve (2026-09-05).

    Clamps max_output of a single tool round so that even in the worst case
    (the char estimator undercounts real prompt_tokens by up to ~1.3x because
    of tool-schema overhead) prompt+output <= ctx holds. Early in the run (plenty
    of room) the full budget is kept; the fuller the context, the smaller the
    allowed output - so compression only becomes necessary at the floor threshold
    instead of because of a static max_tokens reserve (P2).
    """
    ctx = int(ctx_tokens or 0)
    if ctx <= 0:
        return max(1, int(max_output or 0))
    est = max(0, int(est_tokens or 0))
    budget = int(max_output or 0)
    if budget <= 0:
        budget = max(2048, int(ctx * 0.25))
    head = ctx - int(est * float(factor or 1.35)) - int(reserve_tokens or 0)
    if head >= budget:
        return budget
    if head > 0:
        return max(1, head)
    return max(1, int(min_output or 256))


def min_viable_tool_budget(max_output: int, floor: int = 1024,
                           cap: int = 4096, ctx_tokens: int = 0) -> int:
    """Smallest output budget a tool round may ship before compressing.

    A fixed 1024 floor let a 2404-token budget through although an edit-heavy
    round needs several thousand tokens (live 2026-10-31: an 11.6 KB edit_file
    was truncated at 2404, dropped, and retried with the same budget). Half of
    the round's own request keeps short answers possible while forcing
    compression before a doomed edit; capped at 4096 so a large request does
    not block every round near the threshold.
    """
    req = int(max_output or 0)
    if req <= 0:
        return int(floor)
    eff_cap = int(cap)
    if int(ctx_tokens or 0) > 0:
        eff_cap = max(int(floor), min(eff_cap, int(ctx_tokens) // 5))
    return max(int(floor), min(eff_cap, req // 2))


def rebase_shrink_calibration(
    real_prompt_tokens: list,
    est_at_real: list,
    est_after_shrink: int,
) -> int:
    """Rebase real-token calibration after masking/compression rewrote the prompt.

    Preserves the prior measured real/est ratio (clamped to [1.0, 1.35]) when a
    server measurement already existed so tool-schema overhead is not erased.
    When no prior real measurement existed, uses ratio 1.0 until the next
    usage_meta arrives (a zero reset forced the 1.35 unknown-estimate factor
    and could collapse max_tokens to 512).
    """
    raw_after = max(1, int(est_after_shrink or 0))
    prev_real = int(real_prompt_tokens[0] or 0) if real_prompt_tokens else 0
    prev_est = int(est_at_real[0] or 0) if est_at_real else 0
    if prev_real > 0 and prev_est > 0:
        ratio = max(1.0, min(1.35, prev_real / prev_est))
        rebased_real = max(raw_after, int(round(raw_after * ratio)))
    else:
        rebased_real = raw_after
    real_prompt_tokens[0] = rebased_real
    est_at_real[0] = raw_after
    return rebased_real


def clamp_coder_ctx_to_slot(requested: int, actual: int) -> int:
    """After a graceful downshift the run must keep asking for the slot ctx.

    The configured value stays the target for the NEXT load; within this run a
    larger request only triggers kill/reload storms (live 2026-10-30: nine
    server starts in ten minutes, every round a fresh prefill).
    """
    req, act = int(requested or 0), int(actual or 0)
    if act > 0 and req > act:
        return act
    return req


def _msg_chars(msg) -> int:
    """Characters a message sends: text, thinking and tool-call arguments
    (the same parts utils.token.estimate_ctx_tokens counts)."""
    if not isinstance(msg, dict):
        return 0
    c = msg.get("content")
    if isinstance(c, list):
        c = " ".join(
            p.get("text", "") if isinstance(p, dict) else str(p)
            for p in c
        )
    n = len(str(c or "")) + len(str(msg.get("reasoning_content") or ""))
    for _tc in (msg.get("tool_calls") or []):
        if isinstance(_tc, dict):
            n += len(str((_tc.get("function") or {}).get("arguments", "")))
    return n


def plan_partial_cut_index(
    messages: list,
    *,
    ctx_tokens: int,
    guard_tokens: int,
    target_post_fraction: float = DEFAULT_PARTIAL_POST_FRACTION,
    min_tail_msgs: int = DEFAULT_PARTIAL_MIN_TAIL_MSGS,
    token_ratio: float = 1.0,
) -> int:
    """Cut index for partial compression.

    Accumulates estimated tokens from the front until the remaining tail
    (from the cut on) would be <= target_post_fraction * ctx. Returns -1 when
    no sensible cut exists (the caller then falls back to full).
    """
    msgs = messages or []
    n = len(msgs)
    min_tail = max(2, int(min_tail_msgs or 0))
    if n < min_tail + 2:
        return -1

    target = int(ctx_tokens * _to_num(target_post_fraction, DEFAULT_PARTIAL_POST_FRACTION))
    target = max(1, min(target, int(guard_tokens or 0)))

    # Total length via the char heuristic (CHARS_PER_TOKEN chars/token), consistent
    # with utils.token.estimate_ctx_tokens.
    total = int(guard_tokens or 0)
    if total <= 0:
        total = int(sum(_msg_chars(m) for m in msgs) / _CPT)

    if total <= target:
        return -1

    # CUT-RATIO (2026-09-09): guard_tokens are REAL prompt tokens while the
    # per-message accumulation is a char heuristic — scale the accumulation
    # so the cut lands where the real tokens say it should.
    _ratio = max(0.1, min(4.0, float(token_ratio or 1.0)))
    to_remove = int(total - target)
    acc = 0
    condensable_before_cut = 0
    for i, m in enumerate(msgs):
        # CUT-FIX (2026-09-08, live: before==after 3x -> 3-strike stop at 65%
        # ctx): the pinned system prompt alone covered to_remove, so the cut
        # landed BEFORE the first tool output. Compression rebuilds the system
        # message and skips user/system content in _history_text, so the
        # condenser had nothing to work with and silently returned the
        # ORIGINAL list. The accumulator now ignores the system message (it
        # survives compression anyway) and a cut is only valid if at least one
        # assistant/tool message lands in the old section.
        if isinstance(m, dict) and m.get("role") != "system":
            acc += int(_msg_chars(m) / _CPT * _ratio)
            if m.get("role") in ("assistant", "tool") and _msg_chars(m) > 0:
                condensable_before_cut += 1
        cut = i + 1
        if n - cut < min_tail:
            break
        if acc >= to_remove and condensable_before_cut >= 1:
            return max(1, cut)
    # Not enough removable without violating the minimum tail — or no
    # condensable element before the cut: the caller falls back to full.
    return -1


def allow_force_compress(round_now: int, last_force_round: int,
                         min_gap: int = 3, emergency: bool = False) -> bool:
    """CTX-FULL storm guard (2026-10-30; live 22.10.: 40 force compressions
    in 56 s). A forced compression may only fire every min_gap rounds; in
    between, the caller falls back to the existing tiny-budget fallback
    instead of stomping the loop.

    EMERGENCY ALWAYS OVERRIDES (audit 30.10): when the context is truly full
    (guard > 90% of ctx, or already >= 2 rounds without a viable budget), the
    brake must NOT block - otherwise a request with max_tokens 512 runs into
    head <= 0, gets cut by the server or answered with 400, and poisons the
    tool-call history (exactly the scenario the MIN-VIABLE-GUARD was built
    against). Purely arithmetic-tested in tests/test_ctx_full_storm.py.
    """
    if emergency:
        return True
    if last_force_round < 0:
        return True
    return (round_now - last_force_round) >= int(min_gap)

# ── Cache budget vs. compression threshold ────────────────────────────────
# Measured 2026-10-30: a prompt-cache entry costs ~18 KiB per token
# (llama.dll eviction line: 526 MiB for 29 383 tokens). The compression
# threshold is floor*ctx (0.70 * 85000 = 59 500 tokens), so the entry that
# the run needs to keep is ~1.05 GiB - larger than the shipped
# --cache-ram 1024 MiB. The consequence is a guaranteed full re-prefill at
# exactly the compression point (measured: 9-11 min per loss).
PROMPT_CACHE_KIB_PER_TOKEN = 18.0


def cache_ram_required_mib(compress_threshold_tokens: int,
                           kib_per_token: float = PROMPT_CACHE_KIB_PER_TOKEN,
                           headroom: float = 1.25) -> int:
    """--cache-ram needed to hold the entry the run will reach.

    headroom 1.25 keeps room for the second (post-compression) entry.
    Pure function; unit-tested in tests/test_cache_budget.py.
    """
    tokens = max(0, int(compress_threshold_tokens or 0))
    mib = tokens * float(kib_per_token) / 1024.0 * float(headroom)
    return int(round(mib))
