"""Duo compress cycle (2026-11-05 split 2.8).

The in-round context compression: pin-preserving LLM compression with
the light compression-model choice, partial (byte-stable tail)
compression, repo-map delta, mini-shrink retry, the rule-based
fallback, the fail-streak stop and the post-compress bookkeeping
(est-tokens reset, read-guard path harvest). Runs inside the runner's
`if _compress_ok:` branch of the tool-round loop. Verbatim code motion
— no logic changes. The two "compression repeatedly fails" round-loop
exits set `ps.stop = True` and return; the runner does the `break`.
"""
from __future__ import annotations

import dataclasses
from collections.abc import Iterable
from typing import TYPE_CHECKING

import asyncio
import logging
import os
import re

import httpx

if TYPE_CHECKING:
    from hive_functions.planner import PlannerResult

from context.compression import (
    forget_reads_out_of_sight,
    _compress_rule_based,
    _compress_tool_context,
    _evict_stale_tool_outputs,
    pin_steers,
)
from context.ctx_guard import (
    plan_partial_cut_index as _ctx_plan_partial_cut_index,
    rebase_shrink_calibration as _rebase_shrink_calibration,
    should_use_partial as _ctx_should_use_partial,
)
from core.budgets import prefill_tps_for
from core.duo.preflight import (
    _build_plan_anchor_text, _build_plan_pin_msg,
    _strip_stale_ctx_notices,
)
from core.duo_helpers import (
    _RE_UNIX_PATH, _RE_WIN_PATH, _compress_fail_streak_update,
)
from core.duo_finalize import _await_with_abort
from core.run_context import is_ctx_aborted
from utils.file import is_secret_path as _is_secret_path, normalize_tool_path as _normalize_tool_path
from utils.token import estimate_ctx_tokens as _estimate_ctx_tokens

logger = logging.getLogger("hivemind.duo")

# Synced via backend.runtime_flags.apply_runtime_flags; overridden per run by ctx.settings["duo_compress_mode"].
DUO_COMPRESS_MODE: str = "auto"
_VALID_DUO_COMPRESS_MODES = frozenset({"auto", "mask_only", "partial", "full"})


def _append_or_merge_user_msg(msgs: list, text: str) -> None:
    """Append a user message or merge into trailing user message to keep role alternation."""
    if not text:
        return
    if msgs and isinstance(msgs[-1], dict) and msgs[-1].get("role") == "user":
        prev = msgs[-1].get("content")
        if isinstance(prev, list):
            prev.append({"type": "text", "text": text})
        else:
            prev_s = str(prev or "").rstrip()
            msgs[-1]["content"] = (prev_s + "\n\n" + text) if prev_s else text
        return
    msgs.append({"role": "user", "content": text})


def build_context_freed_notice(before_est: float, after_est: float, ctx_limit: float,
                               read_paths: Iterable = ()) -> str:
    """Model-facing notice after a successful context compression.

    CONTEXT-FREED-NOTICE (2026-12-09): the compression summary header says
    "previous tool calls compressed", but the model never learned HOW MUCH
    room came back — so it re-ran searches/reads whose results were already
    summarized. Tell it the freed/available estimate and forbid the repeat.
    Empty when the rewrite did not shrink the context.

    A skill read earlier may be gone as well. Its text is not kept (it would
    take the room this step frees), so the model is told to read it again.
    """
    try:
        before = max(0, int(before_est or 0))
        after = max(0, int(after_est or 0))
        ctx = max(0, int(ctx_limit or 0))
    except (TypeError, ValueError):
        return ""
    if before <= 0 or after >= before:
        return ""
    freed = before - after
    pct = int(round(100.0 * freed / before))
    _free_txt = ""
    if ctx > 0:
        _free_txt = (f"; ~{max(0, ctx - after)} tokens of the ~{ctx}-token "
                     f"window are free again")
    from hive_functions.skills import loaded_skill_files
    _skills = loaded_skill_files(read_paths)
    _skill_txt = (
        " Exception: you work by the instructions in " + ", ".join(_skills)
        + ". If they are no longer above, read them again before you go on."
    ) if _skills else ""
    return (
        f"[CONTEXT FREED] Compression replaced the older tool outputs with the "
        f"summary above: ~{freed} tokens compressed ({pct}% smaller: ~{before} "
        f"-> ~{after} est. tokens){_free_txt}. Do NOT repeat searches/reads "
        f"whose results are stated above; read a file again when you need "
        f"its content.{_skill_txt}"
    )


def _resolve_duo_compress_mode(ctx) -> str:
    """Resolve effective duo_compress_mode from ctx.settings or runtime DUO_COMPRESS_MODE."""
    s = getattr(ctx, "settings", None)
    raw = s.get("duo_compress_mode") if isinstance(s, dict) else None
    if raw is None or not str(raw).strip():
        raw = DUO_COMPRESS_MODE
    mode = str(raw or "auto").strip().lower()
    return mode if mode in _VALID_DUO_COMPRESS_MODES else "auto"

# F4 (deep audit 2026-11-07): the post-compress re-anchor inventory is a full
# os.walk over the workspace - synchronous I/O that must never run on the
# asyncio event loop. Extracted verbatim from the inline loop (same ignore
# list, same stop-at-first-`cap`-files semantics) so it can be dispatched with
# asyncio.to_thread. The final sort only makes the message order deterministic
# (the old walk order was whatever the filesystem enumerated); the set of
# collected files and the cap are unchanged.
_COMPRESS_INVENTORY_IGNORE_DIRS = ("node_modules", ".git", "dist",
                                   ".hive_uploads", "__pycache__")
_FORMAT_EXTRA_IGNORE_PREFIXES = (
    ".venv/", "venv/", "build/", ".pytest_cache/", ".ruff_cache/", ".mypy_cache/",
)


def _walk_workspace_inventory(
    ws_str: str,
    cap: int = 80,
    *,
    extra_ignore_dirs: tuple[str, ...] = (),
) -> list[str]:
    """SYNC helper — the caller MUST run it via ``asyncio.to_thread``.

    Relative (forward-slash) paths of the first `cap` files found by a
    top-down workspace walk, sorted for deterministic output.
    """
    _inv: list[str] = []
    _inv_n = 0
    _extra_lower = frozenset(d.lower() for d in extra_ignore_dirs if d)
    for _iroot, _idirs, _ifnames in os.walk(ws_str):
        if _extra_lower:
            _idirs[:] = [
                x for x in _idirs
                if x not in _COMPRESS_INVENTORY_IGNORE_DIRS and x.lower() not in _extra_lower
            ]
        else:
            _idirs[:] = [x for x in _idirs if x not in _COMPRESS_INVENTORY_IGNORE_DIRS]
        for _ifn in _ifnames:
            if _inv_n >= cap:
                break
            _irel = os.path.relpath(
                os.path.join(_iroot, _ifn), ws_str)
            _irel_fwd = _irel.replace("\\", "/")
            if _extra_lower and _is_secret_path(_irel_fwd):
                continue
            _inv.append(_irel_fwd)
            _inv_n += 1
        if _inv_n >= cap:
            break
    return sorted(_inv)


def _format_compress_inventory(
    inv: list[str],
    ws_str: str,
    read_paths: Iterable[str] | None = None,
    *,
    sample_cap: int = 80,
) -> str:
    """Format post-compress workspace inventory with read/unread coverage tracking."""
    if not inv:
        return ""
    filtered_inv = [
        rel for rel in inv
        if not rel.lower().startswith(_FORMAT_EXTRA_IGNORE_PREFIXES)
        and not _is_secret_path(rel)
    ]
    if not filtered_inv:
        return ""
    inv = filtered_inv
    ws_raw = str(ws_str or "").replace("\\", "/").rstrip("/").lower()
    ws_norm = _normalize_tool_path(ws_str, ws_str).rstrip("/").lower()
    read_rel: set[str] = set()
    for rp in (read_paths or ()):
        rp_n = str(rp or "").replace("\\", "/").rstrip("/").lower()
        if not rp_n:
            continue
        for _wpfx in (ws_norm, ws_raw):
            if _wpfx and rp_n.startswith(_wpfx + "/"):
                rp_n = rp_n[len(_wpfx) + 1:]
                break
        while rp_n.startswith("./"):
            rp_n = rp_n[2:]
        rp_n = rp_n.lstrip("/")
        if rp_n:
            read_rel.add(rp_n)

    if len(inv) <= sample_cap and not read_rel:
        return (
            "[PROJECT FILES - these exist in the workspace right now]\n"
            + "\n".join(inv[:sample_cap])
            + "\nread_file any file before editing it - do not edit from memory."
        )

    already_read: list[str] = []
    unread: list[str] = []
    for rel in inv:
        if rel.lower() in read_rel:
            already_read.append(rel)
        else:
            unread.append(rel)

    lines: list[str] = ["[PROJECT FILES - these exist in the workspace right now]"]
    if already_read or len(inv) > sample_cap:
        lines.append(
            f"[EXPLORATION PROGRESS: {len(already_read)}/{len(inv)} workspace files read in this run; "
            f"{len(unread)} unread remaining]"
        )
    if unread:
        if already_read:
            lines.append("Next unread files:")
        lines.extend(unread[:sample_cap])
        if len(unread) > sample_cap:
            lines.append(
                f"… ({len(unread) - sample_cap} more unread files — use find_files(offset=...) "
                "or get_signatures(path='.', offset=...) to inspect further batches)"
            )
    if already_read and len(inv) <= sample_cap:
        lines.append("Already read in this run: " + ", ".join(already_read))
    lines.append("read_file any file before editing it - do not edit from memory.")
    return "\n".join(lines)


def _merge_compress_usage(u1: dict | None, u2: dict | None) -> dict | None:
    """Combine token/timing counters from two compression LLM calls."""
    if not u1:
        return dict(u2) if u2 else None
    if not u2:
        return dict(u1)
    _ct = int(u1.get("completion_tokens") or 0) + int(u2.get("completion_tokens") or 0)
    _gms = float(u1.get("gen_ms") or 0) + float(u2.get("gen_ms") or 0)
    _ems = float(u1.get("e2e_ms") or u1.get("gen_ms") or 0) + float(u2.get("e2e_ms") or u2.get("gen_ms") or 0)
    _pms = float(u1.get("prompt_ms") or 0) + float(u2.get("prompt_ms") or 0)
    _dtps = round(_ct / (_gms / 1000.0), 2) if (_ct > 0 and _gms > 0) else 0.0
    return {
        "completion_tokens": _ct,
        "prompt_tokens": int(u1.get("prompt_tokens") or 0) + int(u2.get("prompt_tokens") or 0),
        "cached_tokens": int(u1.get("cached_tokens") or 0) + int(u2.get("cached_tokens") or 0),
        "gen_ms": _gms,
        "e2e_ms": _ems,
        "prompt_ms": round(_pms, 1),
        "decode_tps": _dtps,
    }


def _summary_eta(messages: list, model: str, decode_tps: float, timeout_s: float) -> str:
    """How long the summary takes at the coder's measured speed ("" = not known)."""
    if decode_tps <= 0:
        return ""
    # the summary prompt holds at most 1500 chars per message; an answer is ~600 tokens
    prompt = sum(min(len(str(m.get("content") or "")), 1500) for m in messages) // 4
    secs = prompt / prefill_tps_for(model) + 600 / decode_tps
    speed = f"at {decode_tps:.0f} tokens/s"
    if secs >= timeout_s:
        return f" {speed}; if it takes over {timeout_s:.0f} s, a simple summary is used instead"
    return f", about {secs:.0f} s {speed}"


def _compress_usage_event(usage: dict | None) -> dict | None:
    if not usage or not usage.get("completion_tokens"):
        return None
    _ev = {
        "type": "usage_meta",
        "phase": "coder",
        "completion_tokens": int(usage["completion_tokens"]),
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        # TOKEN-TRACKER (2026-08-25): compression request
        "cached_tokens": int(usage.get("cached_tokens") or 0),
        "gen_ms": int(round(float(usage.get("gen_ms") or 0))),
    }
    _ems = float(usage.get("e2e_ms") or 0)
    if _ems > 0:
        _ev["e2e_ms"] = int(round(_ems))
    _pms = float(usage.get("prompt_ms") or 0)
    if _pms > 0:
        _ev["prompt_ms"] = round(_pms, 1)
    _dtps = float(usage.get("decode_tps") or 0)
    if _dtps > 0:
        _ev["decode_tps"] = round(_dtps, 2)
    return _ev


def _evict_condensed_from_read_guard(condensed_files: Iterable | None, ws_str: str) -> None:
    """Drop evicted read_file paths from the active read-guard and read-signatures sets."""
    if not condensed_files:
        return
    from context.compression import release_evicted_reads
    _cands: list[str] = []
    for _cfp in condensed_files:
        _raw = str(_cfp or "").strip()
        if _raw:
            _cands.append(_raw)
            _norm = _normalize_tool_path(_raw, ws_str)
            if _norm and _norm not in _cands:
                _cands.append(_norm)
    _dropped = release_evicted_reads(_cands)
    if _dropped:
        logger.info(
            "[READ-GUARD] Compression: removed %d compacted read_file paths from the read guard (keep for tail remains)",
            _dropped,
        )


def _slot_parallelism(slot) -> int | None:
    """Return llama-server parallel slot count for *slot*, or None if unknown."""
    if slot is None:
        return None
    for attr in ("n_parallel", "_n_parallel"):
        val = getattr(slot, attr, None)
        if val is not None:
            try:
                return int(val)
            except (TypeError, ValueError):
                pass
    return 1


async def _duo_compress_cycle(ctx, ps):
    exec_mdl = ps.carry["exec_mdl"]
    _call_sigs = ps._call_sigs
    _coder_est_at_real = ps._coder_est_at_real
    _coder_real_prompt_tokens = ps._coder_real_prompt_tokens
    _coder_real_at_msgs_len = ps._coder_real_at_msgs_len
    _comp_llm_cfg = ps._comp_llm_cfg
    _comp_llm_timeout_s = ps._comp_llm_timeout_s
    _compress_local_only = ps._compress_local_only
    _compress_threshold = ps._compress_threshold
    _di = ps._di
    _done_tasks = ps._done_tasks
    _dport = ps._dport
    _dtc = ps._dtc
    _dtool_ctx = ps._dtool_ctx
    _dtool_sys_eff = ps._dtool_sys_eff
    _explore_ctx = ps._explore_ctx
    _goal_pin_msg = ps._goal_pin_msg
    _guard_decision = ps._guard_decision
    _guard_tokens = ps._guard_tokens
    _last_test_status = ps._last_test_status
    _lifetime_tool_rounds = ps._lifetime_tool_rounds
    _max_tool_rounds = ps._max_tool_rounds
    _n_items = ps._n_items
    _partial_compression = ps._partial_compression
    _plan_result = ps._plan_result
    _seen_explore_paths = ps._seen_explore_paths
    _subtasks = ps._subtasks
    _tool_ctx_lru = ps._tool_ctx_lru
    _written_files = ps._written_files
    _ws_str = ps._ws_str
    _MAX_COMPRESSIONS = ps._MAX_COMPRESSIONS
    _compress_fail_streak = ps._compress_fail_streak
    _ctx_compressions = ps._ctx_compressions
    _ctx_critical_warned = ps._ctx_critical_warned
    _ctx_full_skips = ps._ctx_full_skips
    _ctx_pressure_warned = ps._ctx_pressure_warned
    _dtool_msgs = ps._dtool_msgs
    _est_tokens = ps._est_tokens
    _explore_only_rounds = ps._explore_only_rounds
    _force_compress_next = ps._force_compress_next
    _llm_compress_fails = ps._llm_compress_fails
    _loop_detected = ps._loop_detected
    _partial_escalated = ps._partial_escalated
    _rule_compress_fails = ps._rule_compress_fails
    _rule_compress_used = ps._rule_compress_used
    _total_tool_rounds = ps._total_tool_rounds

    _nothing_older = False

    def _sync_state() -> None:
        """Write every field the runner consumes; every exit calls this.

        F1 (deep audit 2026-11-07): the cycle used to sync 18 fields at the
        natural end but only 5/11 at the two stop returns. Callers of the
        early exits silently lost whichever counter changed before the stop.
        """
        ps._MAX_COMPRESSIONS = _MAX_COMPRESSIONS
        ps._compress_fail_streak = _compress_fail_streak
        ps._ctx_compressions = _ctx_compressions
        ps._ctx_critical_warned = _ctx_critical_warned
        ps._ctx_full_skips = _ctx_full_skips
        ps._ctx_pressure_warned = _ctx_pressure_warned
        ps._dtool_msgs = _dtool_msgs
        ps._est_tokens = _est_tokens
        ps._explore_only_rounds = _explore_only_rounds
        ps._force_compress_next = _force_compress_next
        ps._llm_compress_fails = _llm_compress_fails
        ps._loop_detected = _loop_detected
        ps.nothing_older = _nothing_older
        ps._partial_escalated = _partial_escalated
        ps._rule_compress_fails = _rule_compress_fails
        ps._rule_compress_used = _rule_compress_used
        ps._total_tool_rounds = _total_tool_rounds

    # COMPRESS-DIAG (2026-08-17): the reason is logged with the trigger below.
    _compress_reason = (
        "force" if _force_compress_next else
        getattr(_guard_decision, "reason", "threshold")
    )
    logger.info(
        "[CTX-COMPRESS] trigger=%s est=%d threshold=%d ctx=%d rounds=%d real=%d",
        _compress_reason, int(_est_tokens), int(_compress_threshold),
        int(_dtool_ctx), _total_tool_rounds, int(_guard_tokens),
    )
    _force_compress_next = False
    yield await ctx.emit({"type": "status",
        "content": f"🗜 Context compression ({int(_est_tokens)} est. tokens → compressing...)"})
    yield await ctx.emit({"type": "ctx_meter",
        "est_tokens": int(_coder_real_prompt_tokens[0] or _est_tokens),
        "real_tokens": int(_coder_real_prompt_tokens[0]), "ctx_limit": _dtool_ctx,
        "compressing": True})
    # PIN-PRESERVING COMPRESSION (2026-09-06): the system
    # message that is actually in _dtool_msgs may carry the
    # pinned static repo-map (byte-stable prefix). Rebuilding
    # it from the raw template (_dtool_sys_eff) would drop
    # the map on every compression and reset the cache base
    # to ~system+tools again. Prefer the live system content.
    _live_sys = (
        _dtool_msgs[0].get("content", "")
        if _dtool_msgs and isinstance(_dtool_msgs[0], dict)
        and _dtool_msgs[0].get("role") == "system"
        else ""
    )
    _sys_for_compress = str(_live_sys or _dtool_sys_eff)
    # PLAN-ANCHOR-FIX (2.2): anchor text via pure module function
    # (testable, identical logic — see _build_plan_anchor_text).
    # BODY-EXCERPT: plan_content rides along so visual
    # details survive local-only compression.
    _plan_anchor_text = _build_plan_anchor_text(
        _subtasks,
        plan_content=(getattr(_plan_result, "plan_content", "") or "")
        if _plan_result is not None else "")
    # CACHE-FRIENDLY partial vs full (2026-09-04):
    # partial keeps a large raw tail byte-identical
    # at the end -> llama.cpp --cache-reuse KV shift
    # can rescue the suffix after the rebuild.
    _duo_mode = _resolve_duo_compress_mode(ctx)
    _effective_local_only = bool(_compress_local_only or _duo_mode == "mask_only")
    _comp_mode = "full"
    _comp_cut = -1
    _want_partial = (
        False if _duo_mode in ("full", "mask_only")
        else True if _duo_mode == "partial"
        else bool(_partial_compression)
    )
    if _want_partial and not _partial_escalated:
        if _ctx_should_use_partial(partial_enabled=True, messages=_dtool_msgs):
            _cut_ratio = (
                (int(_guard_tokens) / int(_est_tokens))
                if int(_est_tokens or 0) > 0 else 1.0
            )
            _comp_cut = _ctx_plan_partial_cut_index(
                _dtool_msgs,
                ctx_tokens=int(_dtool_ctx),
                guard_tokens=int(_guard_tokens),
                token_ratio=_cut_ratio,
            )
            if _comp_cut is not None and int(_comp_cut) >= 2:
                _comp_mode = "partial"
    _msgs_before_compress = [dict(m) if isinstance(m, dict) else m for m in _dtool_msgs]
    # EST-REUSE: _est_tokens stays current through the round.
    _est_tokens_before_compress = int(_est_tokens)
    # COMPRESSION-MODEL (2026-09-05): the summary runs
    # on a light model (duo_compress_model) when it
    # fits without evicting the coder (VRAM can_fit);
    # otherwise fall back to the coder model. Read
    # timeout configurable (duo_compress_llm_timeout_s).
    # FOLLOW-UP (2026-09-07, observed live): ensure_loaded
    # can evict the coder (Vulkan serialization,
    # VRAM 4.9+2.1>7.5) — light compression is faster
    # (~50s vs ~110s) but costs a coder reload (~20s)
    # + complete cache loss (next round reuse=0%).
    # Trade-off consciously accepted. Later candidates:
    # duo_partial_compression (byte-stable tail -> KV shift)
    # and/or pinning the coder during the run. Do not
    # silently forget — see docs/architecture.md.
    _comp_mdl = exec_mdl
    _comp_port = _dport
    _coder_slot_for_comp = None
    try:
        from backend.llama_server_manager import manager as _lsm_comp
        _coder_slot_for_comp = _lsm_comp.get_slot_by_port(_dport)
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        _coder_slot_for_comp = None
    # LOCAL-ONLY: no LLM compression call happens, so
    # loading a light compressor (up to 240s wait, can
    # evict the coder) would be pure wasted pause.
    if (_comp_llm_cfg and _comp_llm_cfg != exec_mdl
            and not _effective_local_only):
        try:
            from backend.llama_server_manager import manager as _lsm_comp
            # NO-EVICT (2026-10-14, audit phase 4): the
            # fit check must treat the coder slot's VRAM
            # as unavailable — the documented live case
            # (light model evicted the coder: ~20s
            # reload + reuse=0%) cost more than the
            # slower self-compression. If the light
            # model does not fit NEXT TO the coder, the
            # coder compresses itself (default below).
            _comp_ctx_try = 16384
            _fit_comp = _lsm_comp.can_fit(
                _comp_llm_cfg, _comp_ctx_try,
                exclude_slot_id=None)
            if not _fit_comp.ok:
                _comp_ctx_try = 8192
                _fit_comp = _lsm_comp.can_fit(
                    _comp_llm_cfg, _comp_ctx_try,
                    exclude_slot_id=None)
            if _fit_comp.ok:
                _comp_port_new = await asyncio.wait_for(
                    _lsm_comp.ensure_loaded(_comp_llm_cfg, num_ctx=_comp_ctx_try, n_parallel=1),
                    timeout=240.0,
                )
                _comp_mdl = _comp_llm_cfg
                _comp_port = int(_comp_port_new)
                logger.info(
                    "[COMPRESS-MODEL] compression via %s (port %d, ctx=%d) instead of %s",
                    _comp_mdl, _comp_port, _comp_ctx_try, exec_mdl,
                )
            else:
                logger.warning(
                    "[COMPRESS-MODEL] light model %s does not fit (needed=%.0fMiB free=%.0fMiB) - using coder model for compression",
                    _comp_llm_cfg, _fit_comp.needed_mib, _fit_comp.free_mib,
                )
        except (OSError, RuntimeError, ValueError, TypeError, KeyError,
                AttributeError, ImportError, httpx.HTTPError,
                asyncio.TimeoutError) as _cm_err:
            logger.warning(
                "[COMPRESS-MODEL] light model %s unavailable (%s) - using coder model for compression",
                _comp_llm_cfg, _cm_err,
            )
    # SINGLE-SLOT KV-CACHE PROTECTION (2026-12-14): when no separate light
    # compressor is available and the coder runs on a single llama-server slot
    # (n_parallel <= 1), sending an LLM summary request to the coder's own port
    # overwrites its KV prefix (reuse=0% on the next round). Prefer the instant
    # local summary unless the user explicitly requested full LLM mode.
    if not _effective_local_only and _comp_port == _dport and _duo_mode != "full":
        _coder_np = _slot_parallelism(_coder_slot_for_comp)
        if _coder_np is not None and _coder_np <= 1:
            _effective_local_only = True
            logger.info(
                "[COMPRESS-MODEL] single-slot coder on port %d (n_parallel=%d) with no separate compressor "
                "— using local summary to preserve coder KV cache",
                _dport, _coder_np,
            )
    _mini_retry_done = False  # MINI-SHRINK-RETRY (2026-09-07)
    # COMP-ARGS-ONCE (2026-09-10): shared kwargs for all
    # compression calls this cycle (messages passed per call).
    _comp_kwargs: dict = dict(
        model=_comp_mdl,
        port=_comp_port,
        client=_dtc,
        read_timeout=float(_comp_llm_timeout_s or 180),
        system_prompt=_sys_for_compress,
        original_task=ctx.user_input,
        written_files=_written_files,
        done_tasks=_done_tasks,
        goal_pin=_goal_pin_msg and pin_steers(_goal_pin_msg, ctx.owner_steers),
        keep_recent_msgs=(18 if ctx.duo_config.until_finished else 12),
        ctx_tokens=int(_dtool_ctx or 0),
        tail_tool_max_chars=int(ctx.settings.get("duo_compress_tail_tool_max_chars", 8000) or 0),
        plan_anchor_text=_plan_anchor_text,
        last_test_status=_last_test_status,
        explore_ctx=_explore_ctx,
        tool_rounds=_total_tool_rounds,
        max_tool_rounds=_max_tool_rounds,
        compression_mode=_comp_mode,
        cut_index=_comp_cut,
        local_only=_effective_local_only,
        # WHOLE-TAIL-DROP (2026-10-31): if summary +
        # kept raw tail still exceed the compression
        # threshold, drop the oldest whole tail turns.
        target_tokens=int(_compress_threshold),
    )
    # REPO-MAP-DELTA (KV-CACHE-SAFE, Wave 10): keep dtool_msgs[0] (system +
    # tools + static repo-map) 100% byte-identical across compressions so the
    # KV prefix cache survives at index 0. Format the delta here and inject it
    # into the post-compression summary/state message (index >= 1) instead.
    _repo_map_delta_block = ""
    if ctx.settings.get("duo_pin_static_map", True) and "[REPO-MAP" in _sys_for_compress:
        try:
            from core.repomap_pin import build_repo_map_delta_block as _build_rmd
            _repo_map_delta_block = _build_rmd(
                list(_written_files or []),
                workspace=_ws_str,
            )
            if _repo_map_delta_block:
                logger.info("[REPO-MAP-DELTA] prepared %d changed path(s) for post-compress state",
                            len(list(_written_files or [])))
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError,
                IndexError, ImportError) as _rmd_err:   # never break a run for the map (logged)
            logger.debug("[REPO-MAP-DELTA] skipped: %s", _rmd_err)
    _comp_kwargs["system_prompt"] = _sys_for_compress
    if is_ctx_aborted(ctx):
        _sync_state()
        ps.stop = True
        return
    _cs_summary = ""
    _cs_valid = False
    if _duo_mode == "mask_only":
        _comp_mode = "mask_only"
        _compress_usage = {}
        _cs_summary = ""
        _masked_msgs = [dict(m) if isinstance(m, dict) else m for m in _dtool_msgs]
        _mask_target = (
            int(_compress_threshold)
            if int(_compress_threshold or 0) > 0
            else max(1, int(_est_tokens_before_compress * 0.70))
        )
        _mask_floor = min(
            max(1, int(int(_dtool_ctx or 0) * 0.62)),
            max(1, int(_est_tokens_before_compress * 0.75)),
        )
        _masked_n = 0
        if hasattr(_tool_ctx_lru, "candidates") and hasattr(_tool_ctx_lru, "mark_evicted"):
            _lru_evicted_before = {
                id(_e): bool(_e.get("evicted"))
                for _e in (getattr(_tool_ctx_lru, "_entries", None) or [])
            }
            _masked_n = _evict_stale_tool_outputs(
                messages=_masked_msgs,
                lru=_tool_ctx_lru,
                target_token_budget=_mask_target,
                hard_floor_tokens=_mask_floor,
                protect_paths=list(getattr(ps, "_recent_focus_paths", None) or _written_files or ()),
                cache_horizon=int(getattr(ps, "_cache_horizon", 0) or 0),
            )
        else:
            _lru_evicted_before = {}
        _after_mask_est = _estimate_ctx_tokens(_masked_msgs)
        if _masked_n > 0 and _after_mask_est < _est_tokens_before_compress * 0.90:
            _dtool_msgs = _masked_msgs
            _condensed_files = []
        else:
            for _e in (getattr(_tool_ctx_lru, "_entries", None) or []):
                if id(_e) in _lru_evicted_before:
                    _e["evicted"] = _lru_evicted_before[id(_e)]
            _rule_msgs, _rule_evicted = _compress_rule_based(
                messages=_msgs_before_compress,
                target_tokens=_mask_target,
                keep_recent_msgs=(18 if ctx.duo_config.until_finished else 12),
                tail_tool_max_chars=int(ctx.settings.get("duo_compress_tail_tool_max_chars", 8000) or 0),
            )
            _dtool_msgs = _rule_msgs
            _condensed_files = [str(p) for p in (_rule_evicted or [])]
            if _estimate_ctx_tokens(_dtool_msgs) < _est_tokens_before_compress * 0.90:
                _rule_compress_used = True
        _cs_valid = True
    else:
        if not _effective_local_only:
            _eta = _summary_eta(_dtool_msgs, exec_mdl, ps.decode_tps if _comp_mdl == exec_mdl else 0.0,
                                _comp_kwargs["read_timeout"])
            yield await ctx.emit({"type": "status",
                "content": f"🗜 {_comp_mdl} summarizes the older context{_eta}"})

        async def _summarize(**kw) -> tuple | None:
            """The summary can take minutes; Stop ends it (None)."""
            res = await _await_with_abort(
                _compress_tool_context(**_comp_kwargs, **kw), lambda: is_ctx_aborted(ctx))
            return res if isinstance(res, tuple) else None

        _res = await _summarize(messages=_dtool_msgs)
        if _res is None:
            _sync_state()
            ps.stop = True
            return
        if _comp_mode != "partial" and (_res[2] or {}).get("noop"):
            # Only the newest turn is there. It stays, the next round has an older one.
            # When the engine refuses the context, it has to go.
            if _compress_reason != "force":
                yield await ctx.emit({
                    "type": "ctx_meter", "est_tokens": int(_coder_real_prompt_tokens[0] or _est_tokens),
                    "real_tokens": int(_coder_real_prompt_tokens[0]), "ctx_limit": int(_dtool_ctx), "compressing": False})
                _nothing_older = True
                _sync_state()
                return
            _comp_kwargs["keep_recent_msgs"] = 0
            _res = await _summarize(messages=_dtool_msgs)
            if _res is None:
                _sync_state()
                ps.stop = True
                return
        _dtool_msgs, _condensed_files, _compress_usage = _res
        # MINI-SHRINK-RETRY (2026-09-07): if the full compression
        # barely shrank (<15% of the before value), an early
        # next 2-minute compress follows (cost cascade). Then
        # ONE escalated retry (aggressive_retry=soft escalation
        # instead of a hard token target). The retry runs
        # BEFORE validation — the existing
        # _validate_compression_summary flow (+ rule fallback)
        # below checks the RETRY result.
        # LOCAL-ONLY: the local summary is deterministic — a
        # second identical attempt cannot shrink more.
        if (not _mini_retry_done
                and not _compress_local_only
                and not is_ctx_aborted(ctx)
                and str(_comp_mode or "full") == "full"
                and int(_est_tokens_before_compress or 0) > 2048):
            _mini_retry_done = True
            _after1_est = int(_estimate_ctx_tokens(_dtool_msgs))
            _shrink1 = (int(_est_tokens_before_compress) - _after1_est) / max(1, int(_est_tokens_before_compress))
            if _shrink1 < 0.15 and not is_ctx_aborted(ctx):
                logger.warning(
                    "[CTX-COMPRESS-RETRY] before=%d after1=%d shrink=%.2f < 0.15 — starting escalated retry",
                    int(_est_tokens_before_compress), _after1_est, _shrink1,
                )
                yield await ctx.emit({"type": "status",
                    "content": "🗜 Mini-shrink detected — second (escalated) compression attempt …"})
                _res = await _summarize(messages=_msgs_before_compress, aggressive_retry=True)
                if _res is None:
                    _sync_state()
                    ps.stop = True
                    return
                _dtool_msgs2, _condensed_files2, _compress_usage2 = _res
                _after2_est = int(_estimate_ctx_tokens(_dtool_msgs2))
                _retry_helped = bool(
                    (_after2_est < int(_after1_est * 0.85))
                    or ((int(_est_tokens_before_compress) - _after2_est)
                        / max(1, int(_est_tokens_before_compress)) >= 0.15)
                )
                logger.warning(
                    "[CTX-COMPRESS-RETRY] before=%d after1=%d after2=%d retry_helped=%s",
                    int(_est_tokens_before_compress), _after1_est, _after2_est,
                    _retry_helped,
                )
                _dtool_msgs = _dtool_msgs2
                _condensed_files = list(dict.fromkeys([
                    *(_condensed_files or []),
                    *(_condensed_files2 or []),
                ]))
                _compress_usage = _merge_compress_usage(_compress_usage, _compress_usage2)
    _u_ev1 = _compress_usage_event(_compress_usage)
    if _u_ev1:
        yield await ctx.emit(_u_ev1)
    if _duo_mode != "mask_only":
        # Validate compression summary quality
        _cs_summary = (_dtool_msgs[1].get("content", "") if len(_dtool_msgs) >= 2 else "")
        from context.compression import _validate_compression_summary
        _known_parts = re.findall(r'partition\s*=\s*"([^"]+)"', _explore_ctx or "")
        _cs_valid = _validate_compression_summary(
            _cs_summary, _written_files, _done_tasks,
            known_partitions=_known_parts,
            plan_anchor=_plan_anchor_text)
        if not _cs_valid:
            logger.warning("[COMPRESSION] Summary failed validation — using enriched fallback")
        # BUG-2 FIX: only bypass semantic validation for the deterministic local fallback.
        if not _cs_valid and (
            _compress_local_only
            or "## State Reconstruction (compression model unavailable)" in _cs_summary
        ):
            # Allow deterministic structural fallback (no "COMPRESSION FAILED" sentinel)
            _cs_valid = "COMPRESSION FAILED" not in (
                _dtool_msgs[-1].get("content", "") or ""
            )
    _prev_ctx_compressions = _ctx_compressions
    _prev_total_tool_rounds = _total_tool_rounds
    _compression_rewrote_msgs = True
    if not _cs_valid:
        _llm_compress_fails += 1
        # RULE-BASED FALLBACK (2026-09-04): compress
        # deterministically instead of letting the
        # context grow uncontrolled. After 2 LLM fails
        # (and otherwise immediately) rule-based
        # replacement kicks in.
        _rule_target = max(1, int(_est_tokens_before_compress * 0.80))
        _rule_msgs, _rule_evicted = _compress_rule_based(
            messages=_msgs_before_compress,
            target_tokens=_rule_target,
            keep_recent_msgs=(18 if ctx.duo_config.until_finished else 12),
            tail_tool_max_chars=int(ctx.settings.get("duo_compress_tail_tool_max_chars", 8000) or 0),
        )
        _est_rule = _estimate_ctx_tokens(_rule_msgs)
        if _est_rule < _est_tokens_before_compress * 0.90:
            _rule_compress_used = True
            _llm_compress_fails = 0
            _rule_compress_fails = 0
            _dtool_msgs = _strip_stale_ctx_notices(_rule_msgs)
            _est_tokens = _est_rule
            _condensed_files = [str(p) for p in (_rule_evicted or [])]
            logger.warning(
                "[CTX-COMPRESS-RULE] LLM summary failed (%d) — rule-based fallback applied (%d -> %d est. tokens, evicted=%d)",
                _llm_compress_fails, int(_est_tokens_before_compress), int(_est_rule),
                len(_condensed_files),
            )
            yield await ctx.emit({"type": "status",
                "content": f"🧰 LLM compression failed — rule-based compression ({int(_est_tokens_before_compress)} → {int(_est_rule)} est. tokens)"})
            # Reset round counters and pressure warnings; the shared post-compress
            # path below handles LRU reset, fail-streak update, read-guard eviction,
            # and plan-pin re-injection once without duplicating them.
            _total_tool_rounds = 0
            ctx.exec_ctrl.sync_tool_rounds(0)
            _ctx_pressure_warned = False
            _ctx_critical_warned = False
        else:
            _rule_compress_fails += 1
            yield await ctx.emit({"type": "status",
                "content": "⚠ Compression failed — keeping uncompressed context"})
            _dtool_msgs = _msgs_before_compress  # Restore original, don't inject degraded summary
            _compression_rewrote_msgs = False
            if _rule_compress_fails >= 3:
                _compress_fail_streak, _compress_stop = _compress_fail_streak_update(
                    _compress_fail_streak, False, 3,
                )
                if _compress_stop:
                    logger.warning("[RUN-STOP] compression no longer frees context")
                    _loop_detected = True
                    yield await ctx.emit({
                        "type": "status",
                        "content": "⛔ Context compression repeatedly fails to shrink the context (3x) — run stopped.",
                    })
                    # STOP-SYNC (audit 2026-11-06): the early return must not
                    # discard state the runner's outer stop funnel reads.
                    _sync_state()
                    ps.stop = True
                    return
            yield await ctx.emit({
                "type": "ctx_meter",
                "est_tokens": int(_coder_real_prompt_tokens[0] or _est_tokens_before_compress),
                "real_tokens": int(_coder_real_prompt_tokens[0]),
                "ctx_limit": int(_dtool_ctx),
                "compressing": False,
            })
            _sync_state()
            return
    else:
        _ctx_compressions += 1
        _ctx_full_skips = 0
        _llm_compress_fails = 0
        _rule_compress_fails = 0
        if _ctx_compressions < _MAX_COMPRESSIONS:
            _total_tool_rounds = 0
            ctx.exec_ctrl.sync_tool_rounds(0)
            _lt_cap_cc = 999999 if getattr(ctx.duo_config, "until_finished", False) else max(240, _max_tool_rounds * 6)
            if _lifetime_tool_rounds >= _lt_cap_cc:
                _MAX_COMPRESSIONS = -1
                yield await ctx.emit({
                    "type": "system_warning",
                    "code": "lifetime_tool_cap",
                    "message": f"Lifetime tool-round cap reached ({_lifetime_tool_rounds} rounds) — no further compressions allowed",
                })
        else:
            _force_compress_next = False
            _MAX_COMPRESSIONS = -1
            yield await ctx.emit({
                "type": "system_warning",
                "code": "compression_cap_reached",
                "message": "Context compression cap reached — oldest context may be lost",
            })
        _ctx_pressure_warned = False
        _ctx_critical_warned = False
    # can run up to the run deadline (24h in until_finished). Success = >=10%
    _est_tokens_after_compress = _estimate_ctx_tokens(_dtool_msgs)
    # PARTIAL-ESCALATE (2026-09-08): a partial attempt that
    # did not shrink must not repeat identically — the next
    # attempt runs full mode (summary + recent tail only).
    if (_comp_mode == "partial"
            and _est_tokens_after_compress >= _est_tokens_before_compress * 0.90):
        _partial_escalated = True
        logger.warning(
            "[CTX-COMPRESS] partial shrank nothing (%d -> %d) — escalating to full mode",
            int(_est_tokens_before_compress), int(_est_tokens_after_compress),
        )
        # ESCALATE-NOW (2026-09-10): rerun full mode
        # immediately instead of waiting for the next
        # trigger — a weak partial otherwise wastes a
        # whole cycle for ~0 gain (live: 20495->19244).
        if _comp_kwargs:
            _kw_full = dict(_comp_kwargs)
            _kw_full.update(
                messages=_msgs_before_compress,
                compression_mode="full",
                cut_index=-1,
                aggressive_retry=True,
            )
            try:
                _full_res = await _await_with_abort(
                    _compress_tool_context(**_kw_full), lambda: is_ctx_aborted(ctx))
                if not isinstance(_full_res, tuple):
                    _sync_state()
                    ps.stop = True
                    return
                _msgs_full, _condensed_full, _usage_full = _full_res
                if (_usage_full or {}).get("noop") and _compress_reason != "force":
                    _dtool_msgs = _msgs_before_compress
                    _est_tokens = _est_tokens_before_compress
                    _ctx_compressions = _prev_ctx_compressions
                    _total_tool_rounds = _prev_total_tool_rounds
                    ctx.exec_ctrl.sync_tool_rounds(_prev_total_tool_rounds)
                    yield await ctx.emit({
                        "type": "ctx_meter",
                        "est_tokens": int(_coder_real_prompt_tokens[0] or _est_tokens),
                        "real_tokens": int(_coder_real_prompt_tokens[0]),
                        "ctx_limit": int(_dtool_ctx),
                        "compressing": False,
                    })
                    _nothing_older = True
                    _sync_state()
                    return
                _u_ev_full = _compress_usage_event(_usage_full)
                if _u_ev_full:
                    yield await ctx.emit(_u_ev_full)
                _est_full = _estimate_ctx_tokens(_msgs_full)
                if _est_full < _est_tokens_after_compress:
                    _dtool_msgs = _msgs_full
                    _est_tokens_after_compress = _est_full
                    if _condensed_full:
                        _condensed_files = list(dict.fromkeys([
                            *(_condensed_files or []),
                            *_condensed_full,
                        ]))
                        _evict_condensed_from_read_guard(_condensed_full, _ws_str)
                    logger.info(
                        "[CTX-COMPRESS] immediate full escalation: -> %d",
                        int(_est_full),
                    )
            except (RuntimeError, OSError, asyncio.TimeoutError) as _esc_err:
                logger.warning("[CTX-COMPRESS] immediate escalation failed: %s", str(_esc_err)[:120])
    _compress_fail_streak, _compress_stop = _compress_fail_streak_update(
        _compress_fail_streak,
        _est_tokens_after_compress < _est_tokens_before_compress * 0.90,
        3,
    )
    if _compress_stop and _total_tool_rounds > 0:
        logger.warning("[RUN-STOP] compression no longer frees context")
        _loop_detected = True
        yield await ctx.emit({
            "type": "status",
            "content": "⛔ Context compression repeatedly fails to shrink the context (3x) — run stopped.",
        })
        # STOP-SYNC (audit 2026-11-06, F1 2026-11-07): one sync point covers
        # the compressed messages and every counter the stop paths mutate.
        _sync_state()
        ps.stop = True
        return
    if _compress_stop:
        # ROUND0-INCOMPRESSIBLE (2026-09-09): at round 0
        # the payload is the injected plan/task itself —
        # there is nothing condensable yet. Dying here
        # produced zero-output runs (live: fallback coder
        # @10k ctx). Continue with a minimal budget;
        # compression becomes meaningful once tool
        # outputs accumulate.
        _compress_fail_streak = 0
        _force_compress_next = False
        logger.warning(
            "[CTX-COMPRESS] incompressible at round 0 — continuing with minimal output budget"
        )
    # NO-BLOAT GUARD (Wave 10): if a non-forced compression did not actually
    # shrink the prompt by >=5% (e.g. keep_recent_msgs kept every message and
    # prepended a summary on top), discard the rewrite and keep the original
    # history + intact KV cache instead of paying a full re-prefill for bloat.
    if (
        _compression_rewrote_msgs
        and _compress_reason != "force"
        and _est_tokens_before_compress > 0
        and _est_tokens_after_compress >= _est_tokens_before_compress * 0.95
    ):
        logger.info(
            "[CTX-COMPRESS-SKIP-NOBLOAT] before=%d after=%d reason=%s — keeping original context & KV cache",
            int(_est_tokens_before_compress), int(_est_tokens_after_compress), _compress_reason,
        )
        _dtool_msgs = _msgs_before_compress
        _compression_rewrote_msgs = False
        _est_tokens = _est_tokens_before_compress
        _ctx_compressions = _prev_ctx_compressions
        _total_tool_rounds = _prev_total_tool_rounds
        ctx.exec_ctrl.sync_tool_rounds(_prev_total_tool_rounds)
        yield await ctx.emit({
            "type": "status",
            "content": "ℹ Compression yielded no net reduction — keeping original context & KV cache",
        })
        yield await ctx.emit({
            "type": "ctx_meter",
            "est_tokens": int(_coder_real_prompt_tokens[0] or _est_tokens),
            "real_tokens": int(_coder_real_prompt_tokens[0]),
            "ctx_limit": int(_dtool_ctx),
            "compressing": False,
        })
        _sync_state()
        return
    if _compression_rewrote_msgs:
        _evict_condensed_from_read_guard(_condensed_files, _ws_str)
        forget_reads_out_of_sight(_dtool_msgs)
    if _compression_rewrote_msgs and _repo_map_delta_block and len(_dtool_msgs) >= 2:
        _m1 = _dtool_msgs[1]
        if isinstance(_m1, dict) and _m1.get("role") == "user":
            _m1_c = _m1.get("content")
            if isinstance(_m1_c, list):
                _dtool_msgs[1] = {**_m1, "content": [*_m1_c, {"type": "text", "text": "\n\n" + _repo_map_delta_block}]}
            else:
                _m1_s = str(_m1_c or "").rstrip()
                _dtool_msgs[1] = {**_m1, "content": (_m1_s + "\n\n" + _repo_map_delta_block) if _m1_s else _repo_map_delta_block}
        else:
            _append_or_merge_user_msg(_dtool_msgs, _repo_map_delta_block)
    _est_tokens = _est_tokens_after_compress
    # Save pre-compress calibration before rebasing so a second rebase after
    # post-compress re-anchors (inventory / plan-pin / freed notice) does not
    # apply the real/est ratio twice.
    _pre_compress_real = [int(_coder_real_prompt_tokens[0] or 0)]
    _pre_compress_est = [int(_coder_est_at_real[0] or 0)]
    # METER-FIX (2026-08-25): real prompt tokens are STALE after compression.
    # Rebase to the post-compress estimate so the next round keeps the
    # calibrated clamp factor; the next usage_meta delivers the new real value.
    _rebase_shrink_calibration(
        _coder_real_prompt_tokens, _coder_est_at_real,
        int(_est_tokens_after_compress or 0),
    )
    if _coder_real_at_msgs_len:
        _coder_real_at_msgs_len[0] = len(_dtool_msgs)
    # D1-DIAG: log the result (shrinkage).
    logger.info(
        "[CTX-COMPRESS] done before=%d after=%d condensed_files=%d mode=%s llm_fails=%d rule_fails=%d rule_used=%s",
        int(_est_tokens_before_compress), int(_est_tokens_after_compress),
        len(_condensed_files or []), _comp_mode,
        _llm_compress_fails, _rule_compress_fails, _rule_compress_used,
    )
    # TELEMETRY (2026-10-09): tag the following coder
    # rounds with a compression id (core/telemetry).
    from core import telemetry as _tel
    _tel.bump_compression()
    _took = ""
    if _u_ev1 and _u_ev1.get("e2e_ms"):
        _took = f", {_u_ev1['e2e_ms'] / 1000:.0f} s at {_u_ev1.get('decode_tps', 0):.0f} tokens/s"
    yield await ctx.emit({
        "type": "status",
        "content": f"✅ Context compressed ({int(_est_tokens_before_compress)} → {int(_est_tokens_after_compress)} est. tokens, real {int((_est_tokens_before_compress - _est_tokens_after_compress) / max(1, _est_tokens_before_compress) * 100)}%{_took})",
    })
    yield await ctx.emit({
        "type": "ctx_meter",
        "est_tokens": int(_est_tokens_after_compress),
        "real_tokens": int(_coder_real_prompt_tokens[0]),
        "ctx_limit": int(_dtool_ctx),
        "compressing": False,
    })
    _tool_ctx_lru.reset()
    # COMPRESS-CLEANUP-FIX (2026-08-31): after a successful
    # compression, pre-compression loop-detection signatures
    # and stale CTX warnings are stale.
    # 1) clear call_sigs: pre-compression signatures must not
    #    form ABAB/3x with post-compression calls
    #    (observed live: compression -> 3 calls -> loop_detected).
    # 2) remove stale [RUNTIME NOTICE]/[CTX CRITICAL] messages
    #    (the context just became free — the warning contradicts).
    # 3) re-inject the plan pin: the coder must know after the
    #    compression which subtask is running and what still
    #    comes (the fallback summary loses the anchor otherwise).
    try:
        _call_sigs.clear()
        _seen_explore_paths.clear()
        _explore_only_rounds = 0
        _dtool_msgs = _strip_stale_ctx_notices(_dtool_msgs)
        logger.info("[COMPRESS-CLEANUP] call_sigs cleared + stale CTX notices removed (msgs=%d)", len(_dtool_msgs))
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError) as _cc_err:
        # Never break a completed compression over cleanup cosmetics.
        logger.debug("[COMPRESS-CLEANUP] Cleanup failed: %s", _cc_err)
    # POST-COMPRESS RE-ANCHOR (2026-10-08, owner-approved fix 1+2): compression
    # replaces file contents with summaries - re-anchor EVERY completed
    # compression (when messages were rewritten) with a fresh workspace inventory.
    if _ws_str and _compression_rewrote_msgs:
        try:
            _s_inv = getattr(ctx, "settings", None)
            _inv_cap = 2000
            if isinstance(_s_inv, dict):
                try:
                    _inv_cap = max(80, min(20000, int(_s_inv.get("duo_index_max_files", 2000) or 2000)))
                except (TypeError, ValueError):
                    _inv_cap = 2000
            _inv = await asyncio.to_thread(
                _walk_workspace_inventory,
                _ws_str,
                _inv_cap,
                extra_ignore_dirs=(
                    ".venv", "venv", "build", ".pytest_cache",
                    ".ruff_cache", ".mypy_cache", "site-packages",
                ),
            )
            if _inv:
                try:
                    from tools.runner import get_read_file_stats as _get_rfs
                    _rpaths = (_get_rfs() or {}).get("paths") or ()
                except (ImportError, AttributeError, TypeError):
                    _rpaths = ()
                _inv_txt = _format_compress_inventory(_inv, _ws_str, _rpaths)
                _append_or_merge_user_msg(_dtool_msgs, _inv_txt)
        except (OSError, RuntimeError, ValueError, TypeError) as _inv_err:
            logger.debug("[COMPRESS-INVENTORY] workspace inventory skipped: %s", _inv_err)
    # PLAN-REINJECT-FIX (2026-08-31): plan pin as its own
    # user message, so the coder keeps plan overview even
    # with LLM-fallback compression. _plan_anchor_text
    # already flowed into the summary (compression.py);
    # this pin additionally provides done/current/remaining as
    # a compact checklist.
    try:
        _pin = _build_plan_pin_msg(_subtasks, _di, _n_items)
        if _pin:
            _append_or_merge_user_msg(_dtool_msgs, _pin)
            logger.info("[COMPRESS-PLAN-PIN] %d subtasks re-injected (current=%d)", _n_items, _di + 1)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError) as _pp_err:
        # Plan-pin is best-effort.
        logger.debug("[COMPRESS-PLAN-PIN] Pin failed: %s", _pp_err)
    # READ-GUARD-FIX: update _files_in_context with paths from the compression summary
    # so the model doesn't re-read files already summarized.
    # empty pre-explore (static-map fallback) + first compression crashed
    if _cs_summary:
        from tools.runner import _files_in_context as _fic_guard
        _ctx_set = _fic_guard.get(None)
        if _ctx_set is not None and _ws_str:
            _compressed_paths = set()
            for _pat in (_RE_WIN_PATH, _RE_UNIX_PATH):
                for _m in _pat.finditer(_cs_summary):
                    _compressed_paths.add(_m.group().replace("\\", "/"))
            for _cp in _compressed_paths:
                _wp = _normalize_tool_path(_cp, _ws_str)
                if _wp:
                    _ctx_set.add(_wp)

    # CONTEXT-FREED-NOTICE (2026-12-09): tell the MODEL how much was freed and
    # that the window has room again; the UI-only "Context compressed" status
    # never entered its context, so it kept re-searching summarized results.
    # Re-estimate after inventory + plan-pin so the reported free room matches
    # the actual post-rewrite messages the model receives.
    try:
        _after_notice_est = (
            _estimate_ctx_tokens(_dtool_msgs)
            if _compression_rewrote_msgs
            else _est_tokens_after_compress
        )
        from tools.runner import get_read_file_stats
        _freed_notice = build_context_freed_notice(
            _est_tokens_before_compress, _after_notice_est, _dtool_ctx,
            get_read_file_stats().get("paths") or ())
        if _freed_notice:
            _append_or_merge_user_msg(_dtool_msgs, _freed_notice)
    except (TypeError, ValueError, AttributeError) as _cf_err:
        logger.debug("[COMPRESS-FREED] notice skipped: %s", _cf_err)

    # Re-anchor calibration to the final post-compress message list (after
    # inventory, plan-pin, and freed-notice updates) using the saved
    # pre-compress ratio so duo_loop_guards never double-counts.
    if _compression_rewrote_msgs:
        _final_post_est = int(_estimate_ctx_tokens(_dtool_msgs))
        _coder_real_prompt_tokens[0] = _pre_compress_real[0]
        _coder_est_at_real[0] = _pre_compress_est[0]
        _rebase_shrink_calibration(
            _coder_real_prompt_tokens, _coder_est_at_real, _final_post_est,
        )
        _est_tokens = _final_post_est
    if _coder_real_at_msgs_len:
        _coder_real_at_msgs_len[0] = len(_dtool_msgs)

    # ── sync back: everything the runner consumes after this block ──
    _sync_state()


@dataclasses.dataclass
class _DuoCompressCycleState:
    """Compress-cycle state (split 2.8, 2026-11-05): the tool-round
    compression inputs and the counters it rebinds; `stop` is the
    fail-streak round-loop exit signal (runner does the break)."""
    _call_sigs: list = dataclasses.field(default_factory=list)
    _coder_est_at_real: list = dataclasses.field(default_factory=list)
    _coder_real_prompt_tokens: list = dataclasses.field(default_factory=list)
    _coder_real_at_msgs_len: list = dataclasses.field(default_factory=list)
    _comp_llm_cfg: str = ""
    _comp_llm_timeout_s: int = 180
    _compress_local_only: bool = False
    _compress_threshold: int = 0
    _di: int = 0
    _done_tasks: list = dataclasses.field(default_factory=list)
    _dport: object = None
    _dtc: object = None
    _dtool_ctx: int = 0
    _dtool_sys_eff: str = ""
    _explore_ctx: str = ""
    _goal_pin_msg: dict | None = None
    _guard_decision: object = None
    _guard_tokens: float = 0.0
    _last_test_status: object = None
    _lifetime_tool_rounds: int = 0
    _max_tool_rounds: int = 0
    _n_items: int = 1
    _partial_compression: bool = False
    _plan_result: "PlannerResult | None" = None
    _seen_explore_paths: set = dataclasses.field(default_factory=set)
    _subtasks: list = dataclasses.field(default_factory=list)
    _tool_ctx_lru: object = None
    _written_files: list = dataclasses.field(default_factory=list)
    _ws_str: str = ""
    _MAX_COMPRESSIONS: int = 0
    _compress_fail_streak: int = 0
    _ctx_compressions: int = 0
    _ctx_critical_warned: bool = False
    _ctx_full_skips: int = 0
    _ctx_pressure_warned: bool = False
    _dtool_msgs: list = dataclasses.field(default_factory=list)
    _est_tokens: int = 0
    _explore_only_rounds: int = 0
    _force_compress_next: bool = False
    _llm_compress_fails: int = 0
    _loop_detected: bool = False
    _partial_escalated: bool = False
    _rule_compress_fails: int = 0
    _rule_compress_used: bool = False
    _total_tool_rounds: int = 0
    decode_tps: float = 0.0  # the coder's speed in the last round
    nothing_older: bool = False  # only the newest turn is there: go on with a smaller answer
    stop: bool = False
    carry: dict = dataclasses.field(default_factory=dict)
