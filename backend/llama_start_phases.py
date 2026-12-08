"""_start_process phase helpers (2026-11-06 split 4.1).

The slot-claim preamble of _start_process as a module-level phase:
stale-cache flag reset, kill of a running slot, ollama-blob warning,
GGUF resolution checks and the VRAM eviction sweep (formula- and
live-measurement driven, pin/flight aware, with reclaim waits).
Verbatim code motion — no logic changes; `self` is passed explicitly.
"""
from __future__ import annotations

import asyncio
import dataclasses
import httpx
import logging
import os
import platform
import re
import shlex
import subprocess
import time
from pathlib import Path

from . import llama_config as _llama_cfg
from . import llama_manager_utils as _llama_utils
from .llama_config import (
    BINARY_MIN_BUILD,
    DFLASH_DRAFT_N_MAX, DFLASH_DRAFT_N_MIN, DFLASH_DRAFT_P_MIN,
    DFLASH_MIN_BUILD, DFLASH_SPEC_TYPE,
    DSPARK_DRAFT_N_MAX, DSPARK_DRAFT_N_MIN, DSPARK_MIN_BUILD, DSPARK_SPEC_TYPE,
    GPU_BACKEND, GPU_DEVICE, GPU_LAYERS, KV_CACHE_TYPE,
    LLAMA_BIN, LLAMA_EXTRA_ARGS, MODELS_DIR, MTP_DRAFT_N_MAX, MTP_DRAFT_N_MIN,
    MTP_DRAFT_P_MIN, MTP_SPEC_TYPE, SPEC_DECODE_MODE, VULKAN_DEVICE,
    _GPU_LAYERS_TABLE, _MTP_MODELS, _MOE_EXPERT_COUNTS, _ud_candidates,
    dense_kv_cache_type, llama_gpu_layers_auto, moe_kv_cache_types,
    resolve_gpu_layers, ubatch_extra_mib,
)
from .llama_manager_utils import (
    CTX_DOWN_MIN, CanFitResult, LLAMA_STARTUP_READY_TIMEOUT_SECONDS, SlotAbortedError,
    VRAMPreFlightError,
    VRAM_BUDGET_GB, VRAM_PRE_FLIGHT_MARGIN_MIB,
    VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB,
    _VRAM_BASE_OVERHEAD_GB, _WIN_CNF, _available_ram_gb,
    _kill_slot_async, _needs_mmproj, _probe_backend_devices,
    _probe_backend_dlls, _probe_binary_build, _OLLAMA_ONLY_BASES,
    pick_mmproj_fallback, resolve_ctx_fit,
)
from .llama_models import _strip_alias, resolve_model_path
from .llama_vram_table import (
    _effective_total_vram_mib,
    get_live_gpu_free_mib, mmproj_surcharge_mib, slot_effective_vram_gb,
    slot_mmproj_vram_mib, vram_of_moe, wait_for_vram_reclaim,
)
from .manager_process import _slot_in_flight

logger = logging.getLogger("llama_manager")

_INIT_VULKAN_DEVICE = VULKAN_DEVICE
_INIT_GPU_DEVICE = GPU_DEVICE
_INIT_KV_CACHE_TYPE = KV_CACHE_TYPE
_INIT_SPEC_DECODE_MODE = SPEC_DECODE_MODE
_INIT_LLAMA_EXTRA_ARGS = LLAMA_EXTRA_ARGS
_INIT_MTP_DRAFT_N_MAX = MTP_DRAFT_N_MAX
_INIT_MTP_DRAFT_P_MIN = MTP_DRAFT_P_MIN
_INIT_DFLASH_DRAFT_P_MIN = DFLASH_DRAFT_P_MIN
_INIT_PREFLIGHT_MARGIN = VRAM_PRE_FLIGHT_MARGIN_MIB
_INIT_VRAM_BUDGET_GB = VRAM_BUDGET_GB
_INIT_GPU_BACKEND = GPU_BACKEND


def _live_vram_budget_gb() -> float:
    """Honor monkeypatches to this module's VRAM_BUDGET_GB, else read live utils."""
    if VRAM_BUDGET_GB != _INIT_VRAM_BUDGET_GB:
        return float(VRAM_BUDGET_GB)
    return float(getattr(_llama_utils, "VRAM_BUDGET_GB", VRAM_BUDGET_GB))


def _live_cfg(name: str, local_val, init_val):
    """Prefer explicit monkeypatches on this module, else read live `_llama_cfg.<name>`."""
    if local_val != init_val:
        return local_val
    return getattr(_llama_cfg, name, local_val)


async def _try_vram_reclaim_wait(
    mgr, model: str, num_ctx: int, exclude_slot_id, fit: CanFitResult,
    *, extra_needed_mib: float, stall_abort_s: float,
    require_ext: bool = False, ext_est: float = 0.0,
) -> tuple[CanFitResult, bool]:
    """Wait once for a recently-killed slot's VRAM reclaim and re-run can_fit."""
    try:
        need_total = int(fit.needed_mib + fit.margin_mib)
        if (not require_ext or ext_est > 0) and fit.free_mib < need_total:
            reclaimed = await wait_for_vram_reclaim(
                need_total, timeout_sec=20, stall_abort_s=stall_abort_s,
            )
            if reclaimed:
                new_fit = mgr.can_fit(
                    model, num_ctx, exclude_slot_id=exclude_slot_id,
                    extra_needed_mib=extra_needed_mib,
                )
                return new_fit, True
    except (OSError, RuntimeError, ValueError, TypeError, KeyError,
            AttributeError, httpx.HTTPError, asyncio.TimeoutError) as _rw_exc:
        logger.debug("[PRE-FLIGHT] reclaim wait failed: %s", _rw_exc)
    return fit, False


def _live_gpu_device() -> int:
    """Resolve active GPU device index honoring VULKAN_DEVICE and GPU_DEVICE."""
    if VULKAN_DEVICE != _INIT_VULKAN_DEVICE:
        return int(VULKAN_DEVICE)
    if GPU_DEVICE != _INIT_GPU_DEVICE:
        return int(GPU_DEVICE)
    lc_gpu = int(getattr(_llama_cfg, "GPU_DEVICE", _INIT_GPU_DEVICE) or 0)
    if lc_gpu != _INIT_GPU_DEVICE:
        return lc_gpu
    return int(getattr(_llama_cfg, "VULKAN_DEVICE", _INIT_VULKAN_DEVICE) or 0)


@dataclasses.dataclass
class _ClaimPhase:
    """Phase-1 outputs (split 4.1): what the rest of _start_process
    consumes from the slot-claim preamble."""
    gguf_path: object = None
    evicted: bool = False


async def _phase_claim(self, slot, model: str, num_ctx: int) -> _ClaimPhase:
    _evicted_here = False
    # STALE-CACHE-FLAG (audit 2026-11-03): a start that fails before the
    # MoE section must not leave a previous load's True behind - the
    # retry would drop a flag the failed command never carried.
    slot._moe_cache_used = False
    slot._moe_cache_mib = 0
    slot._moe_all_gpu_vram_gb = 0.0
    slot._reported_vram_mib = 0.0
    if slot.is_running:
        await _kill_slot_async(slot)
        _evicted_here = True
    slot._orphan_port = None
    # AUDIT M2 (2026-10-24): stamp freshness at claim time — a recycled
    # slot's stale last_used let the idle monitor kill a SLOW LOAD
    # mid-start once the kill moved off the manager lock (A5).
    slot.last_used = time.monotonic()

    gguf_path = resolve_model_path(model)
    if not gguf_path:
        from .llama_config import MODELS_DIR as _MDIR
        if not Path(_MDIR).exists():
            _setup_hint = "setup_models.bat" if os.name == "nt" else "./setup_models.sh"
            raise FileNotFoundError(
                f"GGUF for '{model}' not found.\n"
                f"  → Models folder missing: {_MDIR}\n"
                f"  → Set HIVEMIND_MODELS_DIR (environment variable) to your models folder\n"
                f"    or run {_setup_hint} to download the recommended models."
            )
        raise FileNotFoundError(
            f"GGUF for '{model}' not found.\n"
            f"  → Check models.json and run hive_functions/scan_models.py.\n"
            f"  → The path must point to a .gguf file."
        )
    if not Path(gguf_path).exists():
        raise FileNotFoundError(
            f"GGUF file does not exist on disk: {gguf_path}\n"
            f"  → The model was moved or deleted.\n"
            f"  → Update models.json or run hive_functions/scan_models.py again."
        )

    _resolved_str = str(gguf_path).replace("\\", "/")
    _is_ollama_blob = ".ollama/models/blobs/sha256-" in _resolved_str
    if _is_ollama_blob:
        _blob_model_base = _strip_alias(model).split(":")[0].lower()
        _broken_ollama_bases = {"qwen3.5", "qwen3-vl"}
        if _blob_model_base in _broken_ollama_bases:
            logger.warning(
                f"OLLAMA-BLOB-WARNING: '{model}' is being loaded from an Ollama blob ({gguf_path}). "
                f"Ollama blobs for {_blob_model_base} often have rope.dimension_sections[3] - "
                f"llama.cpp expects [4] - possible crash. "
                f"Fix: place a compatible GGUF in {MODELS_DIR} (will be found automatically)."
            )

    running_slots = [s for s in self._slots if s.is_running and s.slot_id != slot.slot_id]
    # CPU-BACKEND (audit 2026-11-03): the eviction heuristic below is
    # pure VRAM math; on a CPU host it killed peers for a budget that
    # does not apply. Keep the peers.
    if running_slots and GPU_BACKEND != "cpu":
        current_vram = sum(
            slot_effective_vram_gb(s, vram_fn=lambda m, c: vram_of_moe(_strip_alias(m), c))
            for s in running_slots if s.model
        )
        new_vram = vram_of_moe(_strip_alias(model), num_ctx)
        if current_vram + new_vram + _VRAM_BASE_OVERHEAD_GB > VRAM_BUDGET_GB:
            #
            #   2. Worker-2 _start_process → VRAM-Check → _unpinned=[] →
            #      to_kill = [Worker-1-Slot] → Worker-1 killed
            #   4. Worker-1 reload → VRAM check → kills Worker-2 → Whack-a-Mole
            # IN-FLIGHT-GUARD (audit 2026-11-03): this heuristic fired
            # even after the committed-VRAM guard passed, killing a peer
            # with an active round. Same rule as _evict_lru: never kill
            # a slot whose round is running (age-aware).
            _unpinned = [s for s in running_slots
                         if not s.pinned and not _slot_in_flight(s) and not getattr(s, "_loading", False)]
            if not _unpinned and any(
                not s.pinned and getattr(s, "_loading", False) for s in running_slots
            ):
                logger.info(
                    "_start_process [%s]: eviction deferred — peer slot is currently loading",
                    model,
                )
            elif not _unpinned:
                logger.warning(
                    f"_start_process [{model}]: all running peers "
                    f"({[s.model for s in running_slots]}) are pinned — "
                    f"VRAM eviction skipped "
                    f"(current={current_vram:.1f}+new={new_vram:.1f}>{VRAM_BUDGET_GB}GB). "
                    f"Caller validated the budget; AMD Vulkan retry covers real OOM."
                )
            else:
                to_kill = _unpinned
                if to_kill:
                    _evicted_here = True
                    for rs in to_kill:
                        logger.info(f"Vulkan serialization (VRAM {current_vram:.1f}+{new_vram:.1f}>{VRAM_BUDGET_GB}GB): evicting {rs.model} (pinned={rs.pinned})")
                        await _kill_slot_async(rs)
                    for rs in to_kill:
                        for _ in range(20):
                            alive = await self._port_alive(rs.port)
                            if not alive:
                                break
                            await asyncio.sleep(0.05)
                    await asyncio.sleep(0.5)
                    # VRAM reclaim wait: port dead != VRAM free (Vulkan is async)
                    _reclaimed = await wait_for_vram_reclaim(int(new_vram * 1024 + VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB), timeout_sec=45, stall_abort_s=12.0)
                    if not _reclaimed:
                        _free_now = await asyncio.to_thread(get_live_gpu_free_mib)
                        logger.warning(
                            "Vulkan: VRAM reclaim timeout after eviction — "
                            "pre-flight could still block (only %.0fMiB free)",
                            _free_now if _free_now is not None else -1,
                        )
        else:
            _live_free = await asyncio.to_thread(get_live_gpu_free_mib)
            # STALL-FIX (2026-09-07): reclaim target with REDUCED margin —
            # the 768 value was structurally unreachable under external GPU load
            # (guaranteed 45s wait, e.g. target 5775 with only ~5.06 GB free).
            # The 256 target is what the resolution accepts.
            # UBATCH-COMPUTE-BUFFER (2026-10-30): the table's vram_of()
            # has no ubatch term — the measured surcharge comes from
            # llama_config.ubatch_extra_mib (shared with can_fit, so the
            # gate and the eviction heuristic cannot drift).
            # Dynamic read: runtime_flags/server update llama_config, not this
            # module's per-value import, so a preset change must not leave the
            # eviction heuristic on the old ubatch.
            _ub_extra_mib = ubatch_extra_mib(int(_llama_cfg.LLAMA_UBATCH))
            _need_mib = (new_vram * 1024 + VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB
                         + _ub_extra_mib)

            _should_evict = False
            if _live_free is None:
                _formel_free_mib = (VRAM_BUDGET_GB - current_vram) * 1024
                if _formel_free_mib < _need_mib + 500:
                    _should_evict = True
                    logger.warning(
                        "Vulkan: live measurement unavailable, "
                        "formula is tight (%.0fMiB < %.0fMiB) — evicting conservatively",
                        _formel_free_mib, _need_mib + 500,
                    )
            elif _live_free < _need_mib:
                _should_evict = True
                logger.warning(
                    "Vulkan: formula says it fits (%.1f+%.1f<=%.1fGB), "
                    "but live measurement shows only %.0fMiB free (<%.0fMiB needed) — evicting",
                    current_vram, new_vram, VRAM_BUDGET_GB, _live_free, _need_mib,
                )

            if _should_evict:
                _to_kill = [s for s in running_slots
                            if not s.pinned and not _slot_in_flight(s) and not getattr(s, "_loading", False)]
                if not _to_kill and any(
                    not s.pinned and getattr(s, "_loading", False) for s in running_slots
                ):
                    logger.info(
                        "Vulkan: live VRAM pressure eviction deferred for %s — peer loading",
                        model,
                    )
                if _to_kill:
                    _evicted_here = True
                    for rs in _to_kill:
                        logger.info("Vulkan: live VRAM pressure - evicting %s", rs.model)
                        await _kill_slot_async(rs)
                    for rs in _to_kill:
                        for _ in range(20):
                            alive = await self._port_alive(rs.port)
                            if not alive:
                                break
                            await asyncio.sleep(0.05)
                    await asyncio.sleep(0.5)
                    _reclaimed = await wait_for_vram_reclaim(int(_need_mib), timeout_sec=45, stall_abort_s=12.0)
                    if not _reclaimed:
                        _free_now = await asyncio.to_thread(get_live_gpu_free_mib)
                        logger.warning(
                            "Vulkan: VRAM reclaim timeout after eviction — "
                            "pre-flight could still block (only %.0fMiB free)",
                            _free_now if _free_now is not None else -1,
                        )
                else:
                    logger.warning(
                        "Vulkan: live VRAM pressure for %s (free=%s < needed=%.0fMiB), "
                        "but no running peer is evictable — skipping reclaim wait",
                        model,
                        f"{_live_free:.0f}MiB" if _live_free is not None else "N/A",
                        _need_mib,
                    )
            else:
                _free_str = f"{_live_free:.0f}MiB" if _live_free is not None else "N/A"
                logger.info(
                    "Vulkan: %s fits next to running "
                    "(formula: %.1f+%.1f<=%.1fGB, live: %s) — no kill needed",
                    model, current_vram, new_vram, VRAM_BUDGET_GB, _free_str,
                )

    return _ClaimPhase(gguf_path=gguf_path, evicted=_evicted_here)



_EXTERNAL_DRAFT_VALUE_FLAGS = frozenset({
    "--spec-type",
    "--model-draft",
    "--spec-draft-n-max",
    "--spec-draft-n-min",
    "--spec-draft-p-min",
    "--spec-draft-ngl",
})


@dataclasses.dataclass
class _SpecConfig:
    """Resolved speculative decoding configuration (MTP / DSpark / DFlash)."""
    spec_type: str
    draft_path: Path | None
    n_max: int
    n_min: int
    p_min: float | None
    min_build: int
    label: str
    is_mtp: bool = False


def _find_external_drafter_path(draft_fn: str) -> Path | None:
    """Resolve an external drafter GGUF (MTP sidecar / DSpark / DFlash) under MODELS_DIR."""
    dp = Path(draft_fn)
    if dp.is_absolute() and dp.exists():
        return dp
    cand = MODELS_DIR / draft_fn
    if cand.exists():
        return cand
    try:
        found = list(MODELS_DIR.rglob(draft_fn))
        if found:
            return found[0]
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
        logger.debug("[MTP] draft-path probe skipped: %s", exc)
    return None


async def _resolve_spec_config(
    self, model: str, *, log_warnings: bool = False,
) -> _SpecConfig | None:
    """Resolve unified speculative decoding config (DSpark / DFlash / MTP).

    Evaluates exact `-ud`-qualified model keys before stripping the `-ud`
    suffix, honors runtime `SPEC_DECODE_MODE`, enforces `HIVEMIND_*_SPEC`
    off-switches, discovers sibling drafter files automatically when omitted
    from profiles, verifies on-disk drafter files, and checks binary flags.
    """
    spec_mode = str(
        _live_cfg("SPEC_DECODE_MODE", SPEC_DECODE_MODE, _INIT_SPEC_DECODE_MODE) or "auto"
    ).strip().lower()
    if spec_mode == "off":
        return None

    from backend.manager_load import _help_supports  # lazy: module cycle
    m_alias = _strip_alias(model)
    m_cands = _ud_candidates(m_alias)
    live_dflash_pmin = float(
        _live_cfg("DFLASH_DRAFT_P_MIN", DFLASH_DRAFT_P_MIN, _INIT_DFLASH_DRAFT_P_MIN)
    )

    # ── 1. External DSpark / DFlash speculative drafters ────────────────────
    draft_fn: str | None = None
    draft_path: Path | None = None
    spec_type = DSPARK_SPEC_TYPE
    n_max = DSPARK_DRAFT_N_MAX
    n_min = DSPARK_DRAFT_N_MIN
    p_min: float | None = None
    min_build = DSPARK_MIN_BUILD
    label = "DSpark"
    env_off = False
    draft_alt_fns: list[str] = []
    try:
        from .llama_config import (
            _try_registry_dflash_draft as _reg_df2,
            _try_registry_dspark_draft as _reg_dd2,
        )
        from model_configs.models_registry import (
            get_dflash_draft_alternates as _reg_df_alts,
            get_dflash_draft_n_max as _reg_df_nmax,
            get_dflash_draft_p_min as _reg_df_pmin,
            get_dspark_draft_n_max as _reg_nmax,
        )
        matched_dspark = next((c for c in m_cands if _reg_dd2(c)), None)
        if matched_dspark:
            draft_fn = _reg_dd2(matched_dspark)
            n_max = int(_reg_nmax(matched_dspark) or DSPARK_DRAFT_N_MAX)
            env_off = os.environ.get("HIVEMIND_DSPARK_SPEC", "1") in ("0", "false", "off")
        else:
            matched_dflash = next((c for c in m_cands if _reg_df2(c)), None)
            if matched_dflash:
                draft_fn = _reg_df2(matched_dflash)
                spec_type = DFLASH_SPEC_TYPE
                n_max = int(_reg_df_nmax(matched_dflash) or DFLASH_DRAFT_N_MAX)
                n_min = int(DFLASH_DRAFT_N_MIN)
                reg_pmin = _reg_df_pmin(matched_dflash)
                p_min = float(reg_pmin if reg_pmin is not None else live_dflash_pmin)
                min_build = DFLASH_MIN_BUILD
                label = "DFlash"
                draft_alt_fns = _reg_df_alts(matched_dflash)
                env_off = (
                    os.environ.get("HIVEMIND_DFLASH_SPEC", "1") in ("0", "false", "off")
                    or os.environ.get("HIVEMIND_DSPARK_SPEC", "1") in ("0", "false", "off")
                )
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError, ImportError) as _ext_err:
        logger.debug("[SPEC] external draft lookup skipped: %s", _ext_err)
        draft_fn = None

    def _auto_sibling_files() -> dict[str, str | None]:
        """Resolve sibling drafter GGUFs respecting mocked resolve_model_path / MODELS_DIR."""
        try:
            gp = resolve_model_path(m_alias)
            if not gp:
                return {}
            gp_path = Path(gp)
            if not gp_path.is_file():
                return {}
            if Path(MODELS_DIR) != Path(_llama_cfg.MODELS_DIR):
                try:
                    gp_path.resolve().relative_to(Path(MODELS_DIR).resolve())
                except ValueError:
                    return {}
            from backend.gguf_meta import detect_sibling_files as _detect_sibs
            return _detect_sibs(gp_path) or {}
        except (ImportError, OSError, RuntimeError, ValueError, TypeError) as _sib_err:
            logger.debug("[SPEC] sibling auto-discovery skipped for %s: %s", m_alias, _sib_err)
            return {}

    _sibs_cache: dict[str, str | None] | None = None

    def _get_sib(kind: str) -> Path | None:
        nonlocal _sibs_cache
        if _sibs_cache is None:
            _sibs_cache = _auto_sibling_files()
        raw = _sibs_cache.get(kind)
        if raw:
            p = Path(raw)
            if p.is_file():
                return p
        return None

    # Sibling auto-discovery in the target GGUF's directory when no explicit
    # external drafter filename is configured (and not explicitly disabled in
    # the model profile via dspark_draft_n_max == 0 / dspark_draft_filename: null).
    _dspark_disabled_in_profile = False
    try:
        from model_configs.models_registry import get_profile as _gp_dsp
        for _cand_d in m_cands:
            _prof_d = _gp_dsp(_cand_d)
            if isinstance(_prof_d, dict) and (
                ("dspark_draft_n_max" in _prof_d and int(_prof_d.get("dspark_draft_n_max") or 0) <= 0)
                or ("dspark_draft_filename" in _prof_d and _prof_d.get("dspark_draft_filename") in (None, "", False))
            ):
                _dspark_disabled_in_profile = True
                break
    except (ImportError, OSError, ValueError, TypeError, AttributeError):
        pass
    if not _dspark_disabled_in_profile:
        try:
            from backend.gguf_meta import read_gguf_metadata as _rgm_dsp
            _gmeta_d = _rgm_dsp(model)
            if str(_gmeta_d.get("architecture") or "").lower() == "inkling2_loop" or int(_gmeta_d.get("loop_count") or 0) > 1:
                _dspark_disabled_in_profile = True
        except (ImportError, OSError, ValueError, TypeError, AttributeError):
            pass
    if not draft_fn:
        sib_dspark = None if _dspark_disabled_in_profile else _get_sib("dspark")
        if sib_dspark is not None:
            draft_path = sib_dspark
            draft_fn = sib_dspark.name
            env_off = os.environ.get("HIVEMIND_DSPARK_SPEC", "1") in ("0", "false", "off")
        else:
            sib_dflash = _get_sib("dflash")
            if sib_dflash is not None:
                draft_path = sib_dflash
                draft_fn = sib_dflash.name
                spec_type = DFLASH_SPEC_TYPE
                n_max = DFLASH_DRAFT_N_MAX
                n_min = int(DFLASH_DRAFT_N_MIN)
                p_min = live_dflash_pmin
                min_build = DFLASH_MIN_BUILD
                label = "DFlash"
                env_off = (
                    os.environ.get("HIVEMIND_DFLASH_SPEC", "1") in ("0", "false", "off")
                    or os.environ.get("HIVEMIND_DSPARK_SPEC", "1") in ("0", "false", "off")
                )

    if draft_fn:
        if env_off:
            return None
        if draft_path is None:
            draft_path = _find_external_drafter_path(draft_fn)
        if draft_path is None:
            for alt_fn in draft_alt_fns:
                draft_path = _find_external_drafter_path(alt_fn)
                if draft_path is not None:
                    break
        if draft_path is None:
            if log_warnings:
                logger.warning(
                    "%s drafter configured for '%s' (%s) but not found in %s "
                    "— running without the drafter.",
                    label, model, draft_fn, MODELS_DIR,
                )
            return None
        build_num = getattr(self, "_binary_build_number", None) or 0
        if spec_type == DFLASH_SPEC_TYPE:
            draft_ok = await _help_supports(DFLASH_SPEC_TYPE)
            if not draft_ok and build_num >= min_build:
                # Fallback if --help output was unavailable/mocked on a matching build.
                from backend.manager_load import _binary_help as _bin_help
                draft_ok = not await _bin_help()
        else:
            draft_ok = getattr(self, "_dspark_flag_supported", None)
            if draft_ok is None:
                draft_ok = build_num >= min_build
        if not draft_ok:
            if log_warnings:
                logger.warning(
                    f"{label} speculative decoding not supported for '{model}' by "
                    f"{LLAMA_BIN.name} (needs --spec-type {spec_type}, build "
                    f"{min_build}+) — skipping the drafter."
                )
            return None
        return _SpecConfig(
            spec_type=spec_type,
            draft_path=draft_path,
            n_max=n_max,
            n_min=n_min,
            p_min=p_min,
            min_build=min_build,
            label=label,
            is_mtp=False,
        )

    # ── 2. MTP (built-in draft-mtp layers or Gemma-4 / sibling MTP sidecar) ─
    _mtp_from_registry = None
    try:
        from .llama_config import _try_registry_mtp as _reg_mtp
        for _cand in m_cands:
            _val = _reg_mtp(_cand)
            if _val is not None:
                _mtp_from_registry = _val
                break
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError, ImportError) as _e:
        logger.debug("[MTP] registry MTP probe skipped: %s", _e)
    _is_mtp = (
        bool(_mtp_from_registry)
        if _mtp_from_registry is not None
        else any(_cand in _MTP_MODELS for _cand in m_cands)
    )
    if _mtp_from_registry is None and not _is_mtp:
        try:
            _mtp_gp = None
            for _cand_gp in dict.fromkeys([m_alias, *m_cands]):
                _mtp_gp = resolve_model_path(_cand_gp)
                if _mtp_gp:
                    break
            if _mtp_gp:
                from backend.gguf_meta import read_gguf_metadata as _rgm_mtp
                _mtp_meta = _rgm_mtp(_mtp_gp)
                if isinstance(_mtp_meta, dict) and _mtp_meta.get("has_mtp"):
                    _is_mtp = True
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError) as _gm_err:
            logger.debug("[MTP] GGUF header MTP probe skipped for %s: %s", m_alias, _gm_err)
    _mtp_draft_fn: str | None = None
    _mtp_draft_path: Path | None = None
    try:
        from .llama_config import _try_registry_mtp_draft as _reg_mtp_draft
        for _cand in m_cands:
            _dfn = _reg_mtp_draft(_cand)
            if _dfn:
                _mtp_draft_fn = _dfn
                break
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError, ImportError) as _e:
        logger.debug("[MTP] external draft probe skipped: %s", _e)

    if not _mtp_draft_fn and not _is_mtp and _mtp_from_registry is not False:
        _sib_mtp = _get_sib("mtp")
        if _sib_mtp is not None:
            _mtp_draft_path = _sib_mtp
            _is_mtp = True

    # ENV-BYPASS FIX (audit 2026-10-24): unified spec resolver gates all
    # MTP paths (name-list, registry, and sidecar) on HIVEMIND_MTP_SPEC.
    if os.environ.get("HIVEMIND_MTP_SPEC", "1") not in ("0", "false", "off") and _is_mtp:
        if _mtp_draft_fn and _mtp_draft_path is None:
            _mtp_draft_path = _find_external_drafter_path(_mtp_draft_fn)
            if _mtp_draft_path is None:
                if log_warnings:
                    logger.warning(
                        "MTP drafter sidecar configured for '%s' (%s) but not found in %s "
                        "— running without speculative decoding.",
                        model, _mtp_draft_fn, MODELS_DIR,
                    )
                return None
        _draft_nmax = _live_cfg("MTP_DRAFT_N_MAX", MTP_DRAFT_N_MAX, _INIT_MTP_DRAFT_N_MAX)
        _draft_pmin = _live_cfg("MTP_DRAFT_P_MIN", MTP_DRAFT_P_MIN, _INIT_MTP_DRAFT_P_MIN)
        try:
            from model_configs.models_registry import get_profile as _gp
            _prof: dict = {}
            for _cand in m_cands:
                _cand_prof = _gp(_cand)
                if _cand_prof:
                    _prof = _cand_prof
                    break
            if _prof.get("mtp_draft_n_max") is not None:
                _draft_nmax = int(_prof["mtp_draft_n_max"])
            if _prof.get("mtp_draft_p_min") is not None:
                _draft_pmin = float(_prof["mtp_draft_p_min"])
        except (ImportError, ValueError, TypeError) as _prof_err:
            logger.debug("MTP profile override skipped: %s", _prof_err)
        _draft_nmax = max(1, min(4, int(_draft_nmax)))
        _draft_pmin = max(0.0, min(0.95, float(_draft_pmin)))
        return _SpecConfig(
            spec_type=MTP_SPEC_TYPE,
            draft_path=_mtp_draft_path,
            n_max=_draft_nmax,
            n_min=MTP_DRAFT_N_MIN,
            p_min=_draft_pmin,
            min_build=0,
            label="MTP",
            is_mtp=True,
        )
    return None


async def _append_spec_flags(
    self, cmd: list[str], model: str, spec: _SpecConfig | None,
) -> None:
    """Append unified speculative decoding CLI flags (MTP / DSpark / DFlash)."""
    if spec is None:
        return
    from backend.manager_load import _help_supports  # lazy: module cycle
    # Guard built-in MTP on --spec-draft-n-max on legacy builds (< b8278);
    # external drafters and modern builds emit --spec-draft-n-max cleanly.
    _nmax_supported = await _help_supports("--spec-draft-n-max")
    _build_num = getattr(self, "_binary_build_number", None) or 0
    if (
        spec.is_mtp
        and spec.draft_path is None
        and not _nmax_supported
        and 0 < _build_num < 8278
    ):
        logger.warning(
            "spec-draft-n-max not supported by this binary - %s starts undrafted",
            model,
        )
        return
    eff_n_max = int(spec.n_max)
    if spec.is_mtp and spec.draft_path is None and eff_n_max > 1:
        _n_par = 1
        try:
            _pi = cmd.index("--parallel")
            if _pi + 1 < len(cmd):
                _n_par = int(cmd[_pi + 1])
        except (ValueError, IndexError):
            _n_par = 1
        if _n_par > 1:
            _is_q4 = "qwen4" in str(model or "").lower()
            if not _is_q4:
                try:
                    from backend.gguf_meta import read_gguf_metadata as _rgm_par
                    _is_q4 = str((_rgm_par(model) or {}).get("architecture") or "").lower() == "qwen4exp"
                except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                    _is_q4 = False
            if _is_q4:
                logger.info(
                    "[MTP] Clamping --spec-draft-n-max %d -> 1 for qwen4exp with --parallel %d (llama.cpp#33673 guard)",
                    eff_n_max, _n_par,
                )
                eff_n_max = 1
    cmd += [
        "--spec-type", spec.spec_type,
        "--spec-draft-n-max", str(eff_n_max),
        "--spec-draft-n-min", str(spec.n_min),
    ]
    if spec.draft_path is not None:
        cmd += ["--model-draft", str(spec.draft_path)]
    _draft_ngl_ok = (
        spec.draft_path is not None
        and GPU_BACKEND != "cpu"
        and await _help_supports("--spec-draft-ngl")
    )
    if _draft_ngl_ok:
        cmd += ["--spec-draft-ngl", "999"]
    _draft_pmin_ok = (
        spec.p_min is not None
        and await _help_supports("--spec-draft-p-min")
    )
    if _draft_pmin_ok and spec.p_min is not None:
        cmd += ["--spec-draft-p-min", f"{spec.p_min:g}"]
    if spec.is_mtp:
        logger.info(
            "MTP active: %s%s (draft-max=%d, draft-min=%d, draft-p-min=%s%s)",
            spec.spec_type,
            f" -> drafter {spec.draft_path.name}" if spec.draft_path is not None else "",
            eff_n_max,
            spec.n_min,
            f"{spec.p_min:g}" if spec.p_min is not None else "n/a",
            "" if _draft_pmin_ok else " [flag unsupported - omitted]",
        )
    else:
        logger.info(
            "%s active: %s → drafter %s (n-max=%d, n-min=%d%s%s)",
            spec.label,
            model,
            spec.draft_path.name if spec.draft_path is not None else "",
            spec.n_max,
            spec.n_min,
            f", p-min={spec.p_min:g}" if (_draft_pmin_ok and spec.p_min is not None) else "",
            ", ngl=999" if _draft_ngl_ok else "",
        )


def _external_draft_footprint_mib(cmd: list[str], model: str = "") -> float:
    """Estimated total VRAM footprint (MiB) of the external --model-draft.

    Uses profile `draft_overhead_mib` when calibrated (exact `-ud` profile checked
    before `-ud`-stripped fallback), otherwise falls back to file_mib + 550 MiB
    (e.g. Nemotron DFlash BF16 or Gemma-4 external MTP sidecar).
    """
    if "--model-draft" not in cmd:
        return 0.0
    if model:
        try:
            from model_configs.models_registry import get_draft_overhead_mib as _gdov
            for _cand in _ud_candidates(_strip_alias(model)):
                prof_mib = _gdov(_cand)
                if prof_mib is not None and prof_mib > 0.0:
                    return float(prof_mib)
        except (ImportError, AttributeError, TypeError, ValueError) as _gdov_err:
            logger.debug("[DRAFT] profile overhead lookup skipped: %s", _gdov_err)
    file_mib = 0.0
    try:
        idx = cmd.index("--model-draft")
        if idx + 1 < len(cmd):
            dp = Path(cmd[idx + 1])
            if not dp.is_file():
                resolved_dp = _find_external_drafter_path(cmd[idx + 1])
                if resolved_dp is not None:
                    dp = resolved_dp
            if dp.is_file():
                file_mib = dp.stat().st_size / (1024 * 1024)
    except (ValueError, TypeError, OSError):
        file_mib = 0.0
    return max(600.0, file_mib + 550.0)


_FIT_VALUE_FLAGS = frozenset({"--fit", "--fit-target"})
_LOAD_MODE_VALUE_FLAGS = frozenset({"--load-mode", "--lazy-mode"})


def _strip_flag_pairs(cmd: list[str], value_flags: frozenset[str]) -> list[str]:
    """Return a copy of cmd dropping any flag in value_flags and its argument."""
    out: list[str] = []
    skip_next = False
    for tok in cmd:
        if skip_next:
            skip_next = False
            continue
        if tok in value_flags:
            skip_next = True
            continue
        out.append(tok)
    return out


def _strip_external_drafter_flags(cmd: list[str]) -> list[str]:
    """Return a copy of cmd with external drafter flags stripped (keeps MTP)."""
    if "--model-draft" not in cmd:
        return list(cmd)
    return _strip_flag_pairs(cmd, _EXTERNAL_DRAFT_VALUE_FLAGS)


async def _refresh_load_mode_on_draft_drop(
    cmd: list[str], model: str, load_mode_cfg: dict | None,
) -> str | None:
    """Re-resolve --load-mode/--lazy-mode if dropping an external drafter leaves no spec."""
    if (
        not load_mode_cfg
        or not load_mode_cfg.get("load_mode_supported")
        or load_mode_cfg.get("mtp_planned")
        or "--load-mode" not in cmd
    ):
        return None
    from backend.manager_load import (  # lazy: module cycle
        _free_ram_gb, _help_supports, _resolve_load_mode,
    )
    large_moe = bool(load_mode_cfg.get("large_moe"))
    new_lm = _resolve_load_mode(
        model,
        spec_planned=False,
        mlock_now=bool(load_mode_cfg.get("mlock_now")),
        profile_lm=str(load_mode_cfg.get("profile_lm") or ""),
        free_ram_gb=_free_ram_gb(),
        large_moe=large_moe,
        moe_cpu_offload=bool(load_mode_cfg.get("moe_cpu_offload")),
    )
    cmd[:] = _strip_flag_pairs(cmd, _LOAD_MODE_VALUE_FLAGS) + ["--load-mode", new_lm]
    lazy_mode = str(load_mode_cfg.get("lazy_mode") or "")
    if not lazy_mode and new_lm.startswith("mmap") and not large_moe:
        lazy_mode = "off"
    if lazy_mode and await _help_supports("--lazy-mode"):
        cmd += ["--lazy-mode", lazy_mode]
    logger.info(
        "[PRE-FLIGHT-DROP-DRAFTER] refreshed --load-mode -> %s%s",
        new_lm, f" (--lazy-mode {lazy_mode})" if lazy_mode else "",
    )
    return new_lm


def _try_drop_external_drafter(self, slot, cmd: list[str], model: str,
                               num_ctx: int, fit: CanFitResult,
                               moe_cache_used: float,
                               draft_save_mib: float) -> tuple[CanFitResult, float, bool]:
    """Drop an external drafter if target alone fits full ctx without spill."""
    if (fit.ok or "--model-draft" not in cmd or draft_save_mib <= 0.0):
        return fit, moe_cache_used, False
    from . import llama_config as _llama_cfg
    if not _llama_cfg.VRAM_PREFLIGHT_GATE:
        return fit, moe_cache_used, False
    # Keep the drafter when the full context still fits with reduced margin.
    fit_red = self.can_fit(
        model, num_ctx,
        safety_margin_mib=VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB,
        exclude_slot_id=slot.slot_id,
        extra_needed_mib=moe_cache_used,
    )
    if fit_red.ok:
        return fit, moe_cache_used, False
    without_draft_extra = float(moe_cache_used) - float(draft_save_mib)
    fit_undrafted = self.can_fit(
        model, num_ctx,
        exclude_slot_id=slot.slot_id,
        extra_needed_mib=without_draft_extra,
    )
    if not fit_undrafted.ok:
        fit_undrafted = self.can_fit(
            model, num_ctx,
            safety_margin_mib=VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB,
            exclude_slot_id=slot.slot_id,
            extra_needed_mib=without_draft_extra,
        )
    if not fit_undrafted.ok:
        return fit, moe_cache_used, False
    cmd[:] = _strip_external_drafter_flags(cmd)
    logger.warning(
        "[PRE-FLIGHT-DROP-DRAFTER] %s @ctx=%d: dropping external drafter "
        "(~%.0f MiB) so target fits in VRAM (needed=%.0fMiB + margin=%dMiB <= free=%.0fMiB)",
        model, num_ctx, draft_save_mib,
        fit_undrafted.needed_mib, fit_undrafted.margin_mib, fit_undrafted.free_mib,
    )
    return fit_undrafted, without_draft_extra, True


@dataclasses.dataclass
class _FlagsPhase:
    """Phase-2 outputs (split 4.2): the flag/threads config the cmd
    builder consumes."""
    gpu_layers: object = None
    fit_supported: bool = False
    fit_target: int = 0
    def_threads: int = 16
    def_threads_batch: int = 8
    model_base: str = ""


async def _phase_flags(self, model: str, gpu_layers_override) -> _FlagsPhase:
    from backend.manager_load import _help_supports  # lazy: module cycle
    if type(self)._binary_build_number is None:
        type(self)._binary_build_number = await asyncio.to_thread(
            _probe_binary_build, str(LLAMA_BIN)
        )
        logger.info(f"llama-server Binary Build: {type(self)._binary_build_number}")

    _build = type(self)._binary_build_number
    _model_base = _strip_alias(model).split(":")[0].lower()
    _min_build = BINARY_MIN_BUILD.get(_model_base, 0)
    if _min_build == 0:
        if "qwen4" in _model_base:
            _min_build = BINARY_MIN_BUILD.get("qwen4", 12969)
        else:
            try:
                from backend.gguf_meta import read_gguf_metadata as _read_gguf_meta_mb
                if str((_read_gguf_meta_mb(model) or {}).get("architecture") or "").lower() == "qwen4exp":
                    _min_build = BINARY_MIN_BUILD.get("qwen4", 12969)
            except (ImportError, OSError, ValueError, TypeError):
                pass
    if _build > 0 and _min_build > 0 and _build < _min_build:
        _arc_hint = (
            f"llama-bXXXX-bin-win-{GPU_BACKEND}-x64.zip"
            if platform.system() == "Windows"
            else f"llama-bXXXX-bin-ubuntu-{GPU_BACKEND}-x64.tar.gz"
        )
        raise RuntimeError(
            f"Binary too old for '{model}':\n"
            f"  Installed: build {_build}\n"
            f"  Required:  build {_min_build}+\n\n"
            f"  → Download a new binary:\n"
            f"    https://github.com/ggml-org/llama.cpp/releases\n"
            f"    File: {_arc_hint}\n"
            f"  → Then update llama_config.py → LLAMA_BIN"
        )
    elif _build == 0 and _min_build > 0:
        logger.warning(
            f"Build number of {LLAMA_BIN.name} could not be determined. "
            f"Build {_min_build}+ is recommended for '{model}'. "
            f"If the server crashes: update the binary to b{_min_build}+."
        )

    # ── Build the command line ─────────────────────────────────────────────
    # B3 (audit): resolve_gpu_layers returns None in auto mode = omit the
    # flag so llama.cpp fits the layers to free VRAM itself.
    _fit_on = False
    _fit_target = 0
    try:
        from . import llama_config as _lc_fit
        _fit_on = bool(getattr(_lc_fit, "LLAMA_FIT", False))
        _fit_target = int(getattr(_lc_fit, "LLAMA_FIT_TARGET_MIB", 0) or 0)
    except (ImportError, AttributeError, TypeError, ValueError):
        _fit_on = False
        _fit_target = 0
    # External drafters (DFlash/DSpark/Gemma-4 MTP sidecar): disable llama.cpp --fit
    # (it does not account for the external drafter footprint and adds ~1.1s probe
    # overhead) and pin GPU layers instead of auto-fitting against tight headroom.
    _spec_cfg = await _resolve_spec_config(self, model, log_warnings=False)
    _ext_drafter = _spec_cfg is not None and _spec_cfg.draft_path is not None
    _fit_supported = bool(_fit_on and gpu_layers_override is None
                          and GPU_BACKEND != "cpu"
                          and not _ext_drafter
                          and await _help_supports("--fit"))
    if _fit_on and not _fit_supported:
        logger.info(
            "--fit not applied (%s)",
            "external drafter active" if _ext_drafter
            else "pinned layers/cpu backend or binary lacks the flag",
        )
    _gpu_layers = resolve_gpu_layers(model, gpu_layers_override,
                                     _GPU_LAYERS_TABLE, llama_gpu_layers_auto())
    if _ext_drafter and _gpu_layers is None and GPU_BACKEND != "cpu":
        _gpu_layers = GPU_LAYERS
    # OVERRIDE-PRECEDENCE (audit 2026-11-03): an explicit override wins
    # over the registry. The CPU fallback passes 0 — the registry block
    # used to replace it with the profile value, re-offloading the layers
    # that just crashed and defeating the fallback.
    if _gpu_layers is not None and gpu_layers_override is None:
        try:
            from .llama_config import _try_registry_gpu_layers as _reg_gl
            _gl_reg = _reg_gl(_strip_alias(model))
            if _gl_reg is not None:
                _gpu_layers = _gl_reg
        except (OSError, RuntimeError, ValueError, TypeError, KeyError,
                AttributeError, IndexError, ImportError) as _reg_err:
            logger.debug("[GPU-LAYERS] registry lookup skipped: %s", _reg_err)
    # CPU-BACKEND (2026-09-08): every layer runs on the CPU — a GPU-layer
    # count from registry/table would request an offload to a GPU that
    # does not exist.
    if GPU_BACKEND == "cpu":
        _gpu_layers = 0
    import os as _os_th
    # THREADS-DEFAULT (2026-09-08): Windows keeps the proven 16/8 pair;
    # POSIX hosts get a CPU-count-aware default — a fixed 16 oversubscribes
    # small Linux boxes.
    if platform.system() == "Windows":
        _def_threads, _def_threads_batch = 16, 8
    else:
        _n_cpu = max(2, min(16, (_os_th.cpu_count() or 8)))
        _def_threads, _def_threads_batch = _n_cpu, _n_cpu

    return _FlagsPhase(
        gpu_layers=_gpu_layers, fit_supported=_fit_supported,
        fit_target=_fit_target, def_threads=_def_threads,
        def_threads_batch=_def_threads_batch, model_base=_model_base,
    )



@dataclasses.dataclass
class _CapsPhase:
    """Phase-3 outputs (split 4.3): the capability-augmented cmd and the
    resolved _load_mode (the [LOAD-DIAG] log reads it unconditionally
    after Popen)."""
    cmd: list = dataclasses.field(default_factory=list)
    load_mode: str = "none"


async def _phase_capabilities(self, cmd, _all_flags_uncached: bool) -> _CapsPhase:
    from backend.manager_load import _probe_all  # lazy: module cycle
    if _all_flags_uncached:
        _bn, _dev, _kv, _moe, _lm, _dspark = await asyncio.to_thread(_probe_all, str(LLAMA_BIN))
        if _bn > 0 and type(self)._binary_build_number in (None, 0):
            type(self)._binary_build_number = _bn
            logger.info(f"llama-server Binary Build: {_bn} (from --help/filename)")
        if type(self)._device_flag_supported is None:
            type(self)._device_flag_supported = _dev
        if type(self)._kv_flag_supported is None:
            type(self)._kv_flag_supported = _kv
        if type(self)._moe_flag_supported is None:
            type(self)._moe_flag_supported = _moe
        if type(self)._load_mode_supported is None:
            type(self)._load_mode_supported = _lm
        if type(self)._dspark_flag_supported is None:
            type(self)._dspark_flag_supported = _dspark

    if GPU_BACKEND != "cpu" and type(self)._device_flag_supported:
        _gpu_dev_id = _live_gpu_device()
        # CUDA → "CUDA<N>" (DEVICE-FORMAT-FIX 2026-08-27: llama.cpp
        if GPU_BACKEND == "cuda":
            cmd += ["--device", f"CUDA{_gpu_dev_id}"]
        elif GPU_BACKEND == "rocm":
            # HIP/ROCm names devices differently (ROCm0/HIP0 by build);
            # let llama.cpp pick the single visible device.
            pass
        else:
            cmd += ["--device", f"VULKAN{_gpu_dev_id}"]
    else:
        logger.warning(
            f"--device not supported by {LLAMA_BIN.name} - "
            "Vulkan device selection disabled. Update the binary to b8278+ recommended."
        )

    # ── Backend DLL check (CUDA/Vulkan) ───────────────────────────────
    # cryptic start failure. Cached once.
    if type(self)._backend_dlls_ok is None:
        # OS-GUARD (2026-09-19): DLL probing is Windows-only — on Linux
        # the .so layout differs and the probe misfires. llama-server
        # itself fails loudly at startup when its backend is broken,
        # and the manager's health check catches that (live: Docker/
        # CUDA host).
        if os.name == "nt":
            _dll_ok = await asyncio.to_thread(
                _probe_backend_dlls, str(LLAMA_BIN), GPU_BACKEND
            )
            if _dll_ok is not None:
                type(self)._backend_dlls_ok = _dll_ok
                logger.info(
                    "Backend DLL check (%s, %s): %s",
                    GPU_BACKEND.upper(), LLAMA_BIN.name,
                    "DLLs complete" if _dll_ok else "DLLs missing",
                )
        else:
            type(self)._backend_dlls_ok = True
            logger.info("Backend DLL check: skipped (non-Windows host)")
    if type(self)._backend_dlls_ok is False:
        _be_upper = GPU_BACKEND.upper()
        _posix_dll = platform.system() != "Windows"
        raise RuntimeError(
            f"{_be_upper} DLL check failed: the runtime DLLs for "
            f"'{GPU_BACKEND}' are missing under {LLAMA_BIN.parent}.\n\n"
            f"  Required ({GPU_BACKEND}): "
            + ("*ggml-cuda.{dll,so} (+ Windows: cudart64_*.dll, cublas64_*.dll, cublasLt64_*.dll)"
               if GPU_BACKEND == "cuda" else
               "*ggml-rocm.{dll,so} or *ggml-hip.{dll,so}"
               if GPU_BACKEND == "rocm" else
               "*ggml-vulkan.dll"
               if not _posix_dll else "lib/libggml-vulkan.so (or flat ggml-vulkan.so)")
            + "\n"
            f"  Binary folder: {LLAMA_BIN.parent}\n\n"
            f"  Fix A: re-download llama.cpp — the official archives bundle "
            f"the matching runtime libraries:\n"
            f"    {'python deploy\\fetch_llamacpp.py' if not _posix_dll else 'python3 deploy/fetch_llamacpp.py'} --backend {GPU_BACKEND} --force\n"
            f"    (fetches the CUDA version matching the driver via nvidia-smi)\n"
            f"  Fix B: check folder {LLAMA_BIN.parent} — is it a "
            f"{_be_upper} build (name contains '{GPU_BACKEND}')?\n"
            f"  Fix C: antivirus/Defender quarantined DLLs — "
            f"restore the affected files."
        )

    # ── Backend device check (CUDA/Vulkan) ─────────────────────────────
    #      cuda-12.4 build on 13.x driver → cudaGetDeviceCount=0 →
    if type(self)._backend_devices_ok is None:
        # OS-GUARD (2026-09-19): same as the DLL check — --list-devices
        # misfires on some Linux/CUDA combos (cuda-12.4 build on 13.x
        # driver -> cudaGetDeviceCount=0), so the probe runs on Windows
        # only. A genuinely broken backend surfaces at llama-server
        # startup (health check / crash recovery).
        if os.name == "nt":
            _dev_ok = await asyncio.to_thread(
                _probe_backend_devices, str(LLAMA_BIN), GPU_BACKEND
            )
            if _dev_ok is not None:
                type(self)._backend_devices_ok = _dev_ok
                logger.info(
                    "Backend device check (%s, %s): %s",
                    GPU_BACKEND.upper(), LLAMA_BIN.name,
                    "device found" if _dev_ok else "NO device found",
                )
        else:
            type(self)._backend_devices_ok = True
            logger.info("Backend device check: skipped (non-Windows host)")
    if GPU_BACKEND != "cpu" and type(self)._backend_devices_ok is False and type(self)._device_flag_supported:
        _be_upper = GPU_BACKEND.upper()
        raise RuntimeError(
            f"{_be_upper} device check failed: {LLAMA_BIN.name} "
            f"lists NO {_be_upper} devices (--list-devices empty).\n\n"
            f"  Binary: {LLAMA_BIN}\n"
            f"  Backend: {GPU_BACKEND} (settings.json → 'gpu_backend' / env HIVEMIND_GPU_BACKEND)\n\n"
            f"  Most common cause: the build's CUDA runtime doesn't match the driver "
            f"(e.g. cuda-12.4 build on 13.x driver → GPU not detected).\n"
            f"  Fix A: re-download llama.cpp — it fetches the CUDA version "
            f"matching the driver automatically (nvidia-smi):\n"
            f"    {'python deploy\\fetch_llamacpp.py' if platform.system() == 'Windows' else 'python3 deploy/fetch_llamacpp.py'} --backend {GPU_BACKEND} --force\n"
            f"  Fix B: chose a different binary? check the llama\\ folder — it must be a\n"
            f"    {_be_upper} build (folder contains '{GPU_BACKEND}').\n"
            f"  Fix C: point the backend in settings.json at the actually installed "
            f"binary (\"gpu_backend\": \"vulkan\" or \"cuda\")."
        )

    # A9a (audit 2026-11-03): the capability branch below is optional, but
    # the [LOAD-DIAG] log after Popen reads _load_mode unconditionally.
    # Binaries without --load-mode died with UnboundLocalError AFTER a
    # successful spawn.
    _load_mode = "none"
    # (2026-08-17, Hermes-35B-MoE on Windows-Vulkan):
    #   --load-mode mlock      → GGML_ASSERT(addr) in llama-mmap.cpp (crashes)

    return _CapsPhase(cmd=cmd, load_mode=_load_mode)



_MOE_ALL_GPU_MIN_BUDGET_GB: float = 16.0
_MOE_ALL_GPU_EXTRA_CUSHION_MIB: float = 768.0


def _moe_full_gpu_vram_mib(
    model_key: str,
    num_ctx: int,
    *,
    gguf_path: object = None,
) -> tuple[float | None, float]:
    """Estimate full-GPU MiB (no CPU expert offload) and calibrated MiB for `model_key`.

    Returns (None, 0.0) when GGUF file size cannot be resolved (fail-closed).
    """
    file_gb = 0.0
    engram_gb = 0.0
    try:
        from backend.gguf_meta import _total_gguf_size_bytes, read_gguf_metadata as _read_gguf_meta

        probe_target = str(gguf_path) if gguf_path else model_key
        meta = _read_gguf_meta(probe_target) or {}
        file_gb = float(meta.get("file_size_gb") or 0.0)
        engram_gb = float(meta.get("engram_gb") or 0.0)
        if file_gb <= 0.0 and gguf_path:
            meta2 = _read_gguf_meta(model_key) or {}
            file_gb = float(meta2.get("file_size_gb") or 0.0)
            engram_gb = float(meta2.get("engram_gb") or 0.0)
        if file_gb <= 0.0 and gguf_path:
            p = Path(str(gguf_path))
            if p.is_file():
                file_gb = float(_total_gguf_size_bytes(p, p.stat().st_size)) / (1024 ** 3)
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
        return None, 0.0

    if file_gb <= 0.0:
        return None, 0.0

    gpu_weight_gb = max(0.5, file_gb - engram_gb) if engram_gb > 0.0 else file_gb

    from .llama_vram_table import moe_cfg_for as _moe_cfg_for

    cal_gb = float(vram_of_moe(model_key, num_ctx))
    cal_4k_gb = float(vram_of_moe(model_key, 4096))
    kv_gb = max(0.0, cal_gb - cal_4k_gb) if num_ctx > 4096 else 0.0
    vram_zero_gb = (
        float(vram_of_moe(model_key, num_ctx, n_cpu_moe=0))
        if _moe_cfg_for(model_key)
        else 0.0
    )
    full_gb = max(vram_zero_gb, gpu_weight_gb * 1.08 + kv_gb)
    return round(full_gb * 1024.0, 1), round(cal_gb * 1024.0, 1)


async def _should_lift_moe_to_all_gpu(
    self,
    slot,
    model_key: str,
    num_ctx: int,
    *,
    gguf_path: object = None,
    extra_reserved_mib: float = 0.0,
    vision: bool = False,
) -> tuple[bool, float, str]:
    """Return (should_lift, extra_needed_mib, reason) when a MoE fits 100% in GPU VRAM."""
    if str(_live_cfg("GPU_BACKEND", GPU_BACKEND, _INIT_GPU_BACKEND) or "").strip().lower() == "cpu":
        return False, 0.0, ""

    from . import llama_vram_table as _lvt

    if getattr(_lvt._is_user_profile, "__module__", "") != "backend.llama_vram_table":
        if _lvt._is_user_profile(model_key):
            return False, 0.0, ""
    else:
        try:
            from model_configs.models_registry import has_user_profile_key as _has_user_key
            if _has_user_key(model_key, "moe_cpu_experts"):
                return False, 0.0, ""
        except (ImportError, OSError, ValueError, TypeError, AttributeError):
            if _lvt._is_user_profile(model_key):
                return False, 0.0, ""

    budget_gb = _live_vram_budget_gb()
    if budget_gb < _MOE_ALL_GPU_MIN_BUDGET_GB:
        return False, 0.0, ""

    full_mib, cal_mib = _moe_full_gpu_vram_mib(model_key, num_ctx, gguf_path=gguf_path)
    if full_mib is None:
        return False, 0.0, ""

    live_free = await asyncio.to_thread(get_live_gpu_free_mib)
    budget_mib = budget_gb * 1024.0
    if live_free is not None:
        avail_mib = min(float(live_free), budget_mib)
    else:
        peer_committed_mib = sum(
            slot_effective_vram_gb(s, vram_fn=lambda m, c: vram_of_moe(_strip_alias(m), c)) * 1024.0
            for s in list(getattr(self, "_slots", ()))
            if getattr(s, "model", None) and getattr(s, "slot_id", None) != getattr(slot, "slot_id", None)
        )
        avail_mib = budget_mib - peer_committed_mib

    mmproj_mib = 0.0
    if _needs_mmproj(model_key, vision=vision):
        try:
            from .llama_models import resolve_mmproj_path as _resolve_mm
            _mm_p = _resolve_mm(model_key)
            if not _mm_p and gguf_path:
                _mm_p = pick_mmproj_fallback(Path(str(gguf_path)).parent, model_key)
            if _mm_p:
                mmproj_mib = float(mmproj_surcharge_mib(_mm_p))
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
            mmproj_mib = 0.0

    ub_mib = float(ubatch_extra_mib(int(getattr(_llama_cfg, "LLAMA_UBATCH", 256) or 256)))
    eff_margin = (
        int(VRAM_PRE_FLIGHT_MARGIN_MIB)
        if VRAM_PRE_FLIGHT_MARGIN_MIB != _INIT_PREFLIGHT_MARGIN
        else int(getattr(_llama_utils, "VRAM_PRE_FLIGHT_MARGIN_MIB", VRAM_PRE_FLIGHT_MARGIN_MIB))
    )
    overhead_mib = ub_mib + eff_margin + _MOE_ALL_GPU_EXTRA_CUSHION_MIB + float(extra_reserved_mib or 0.0) + mmproj_mib
    req_mib = full_mib + overhead_mib
    if req_mib <= avail_mib:
        extra_mib = max(0.0, round(full_mib - cal_mib, 1))
        detail = f"full={full_mib:.0f}MiB + ub/margin={overhead_mib:.0f}MiB <= avail={avail_mib:.0f}MiB"
        return True, extra_mib, detail
    return False, 0.0, ""


_LOOPED_MOE_OT_RE = re.compile(r"^blk\\\.\((\d+(?:\|\d+)*)\)\\\.ffn_\.\*_exps\\\.=CPU$")


def _build_looped_moe_cpu_ot(
    block_count: int,
    loop_start: int,
    loop_end: int,
    n_cpu_layers: int,
) -> str | None:
    """Build an --override-tensor regex keeping looped core layers on GPU."""
    if n_cpu_layers <= 0 or n_cpu_layers >= block_count:
        return None
    if not (0 <= loop_start < loop_end <= block_count):
        return None
    candidates = list(range(0, loop_start)) + list(range(loop_end, block_count))
    lo, hi = loop_start, loop_end - 1
    while lo <= hi:
        candidates.append(lo)
        if hi != lo:
            candidates.append(hi)
        lo += 1
        hi -= 1
    chosen = sorted(candidates[:n_cpu_layers])
    return rf"blk\.({'|'.join(str(i) for i in chosen)})\.ffn_.*_exps\.=CPU"


def _parse_looped_moe_ot_count(ot_val: str) -> int | None:
    """Extract the CPU-offloaded layer count from a `_build_looped_moe_cpu_ot` value."""
    m = _LOOPED_MOE_OT_RE.match(str(ot_val or "").strip())
    if not m:
        return None
    return len(m.group(1).split("|"))


@dataclasses.dataclass
class _MoePhase:
    """Phase-4 outputs (split 4.4): the MoE-augmented cmd; the cache
    flag rides on the slot (as before)."""
    cmd: list = dataclasses.field(default_factory=list)
    moe_cache_used: int = 0
    all_gpu_lifted: bool = False
    all_gpu_extra_mib: float = 0.0


async def _phase_moe(self, slot, cmd, model: str, num_ctx: int,
                     moe_cache: bool, _def_threads,
                     _def_threads_batch: int | None = None, *,
                     gpu_layers: object = None,
                     gguf_path: object = None,
                     extra_reserved_mib: float = 0.0,
                     vision: bool = False) -> _MoePhase:
    from backend.manager_load import _help_supports  # lazy: module cycle
    from . import llama_config as _llama_cfg
    _moe_model_key = _strip_alias(model)
    _moe_cands = _ud_candidates(_moe_model_key)
    # Per-model override (dict {model_key: n_cpu_moe}) > registry config > table default.
    _moe_count = 0
    # MOE-PIN (2026-10-14): profile "moe": false forces dense — no expert
    # offload even when another source (table/autodetect) suggests MoE.
    _moe_pinned_off = False
    try:
        from model_configs.models_registry import get_moe_pin as _reg_moe_pin
        for _cand in _moe_cands:
            _pin_val = _reg_moe_pin(_cand)
            if _pin_val is not None:
                if _pin_val is False:
                    _moe_pinned_off = True
                break
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        _moe_pinned_off = False
    if _moe_pinned_off:
        logger.info("MoE pin: %s is dense per model config — expert offload skipped", _moe_model_key)
    # ORDER (2026-11-02): the per-model OVERRIDE comes first. It used to be
    # the other way round - the registry profile won, so a model with a
    # shipped moe_cpu_experts (groot: 32) ignored the UI value entirely.
    # The override is also read LIVE: a module-level `from ... import
    # MOE_CPU_EXPERTS` binds the dict from boot, and server.py replaces
    # the attribute on a settings change - the loader then kept looking at
    # an empty dict and the toggle did nothing.
    _moe_src = "table"
    _moe_explicit = False
    try:
        from . import llama_config as _lc_live
        _moe_map = getattr(_lc_live, "MOE_CPU_EXPERTS", None) or {}
        if isinstance(_moe_map, dict):
            for _cand in _moe_cands:
                if _cand in _moe_map:
                    # Explicit 0 means "keep every expert on the GPU". It must not
                    # fall through to the profile/table default (that made an A100
                    # override of 0 silently keep -n-cpu-moe 35).
                    _moe_count = int(_moe_map.get(_cand) or 0)
                    _moe_src = "override"
                    _moe_explicit = True
                    break
            if not _moe_explicit:
                for _ok, _ov in sorted(_moe_map.items(), key=lambda kv: len(kv[0]), reverse=True):
                    if any(_cand.startswith(_ok) for _cand in _moe_cands) and int(_ov or 0) > 0:
                        _moe_count = int(_ov)
                        _moe_src = "override"
                        _moe_explicit = True
                        break
        else:
            _moe_count = int(_moe_map or 0)
            _moe_explicit = bool(_moe_map)
        if _moe_count > 0:
            _moe_src = "override"
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        _moe_count = 0
    if _moe_count <= 0 and not _moe_explicit:
        try:
            from .llama_config import _try_registry_moe as _reg_moe
            _reg_moe_v = _reg_moe(_moe_model_key)
            if _reg_moe_v:
                _moe_count = _reg_moe_v
                _moe_src = "profile"
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError, ImportError) as _reg_err:
            logger.debug("[MOE] profile MoE-count probe skipped: %s", _reg_err)
    if _moe_count <= 0 and not _moe_explicit:
        for _cand in _moe_cands:
            if _cand in _MOE_EXPERT_COUNTS:
                _moe_count = _MOE_EXPERT_COUNTS[_cand]
                break
        if _moe_count == 0 and _moe_model_key:
            # Prefix-Match (longest prefix first): GGUF auto-discovery suffixes
            for _ek in sorted(_MOE_EXPERT_COUNTS, key=len, reverse=True):
                if any(_cand.startswith(_ek) for _cand in _moe_cands):
                    _moe_count = _MOE_EXPERT_COUNTS[_ek]
                    break
    # Derive from the model name (Xb-aYb → X, from 30B up). Small MoEs stay on the GPU entirely.
    if _moe_count <= 0 and not _moe_explicit and _moe_model_key:
        try:
            from .llama_config import detect_moe_count as _moe_autodetect
            _moe_count = _moe_autodetect(_moe_model_key)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError):
            _moe_count = 0
    if _moe_pinned_off:
        _moe_count = 0
        _moe_src = "pinned-dense"
    _all_gpu_lifted = False
    _all_gpu_extra_mib = 0.0
    if _moe_count > 0 and not _moe_explicit and not _moe_pinned_off:
        _lift_ok, _lift_extra, _lift_detail = await _should_lift_moe_to_all_gpu(
            self, slot, _moe_model_key, num_ctx,
            gguf_path=gguf_path, extra_reserved_mib=extra_reserved_mib, vision=vision,
        )
        if _lift_ok:
            _orig_moe = _moe_count
            _moe_count = 0
            _moe_src = "auto-all-gpu"
            _all_gpu_lifted = True
            _all_gpu_extra_mib = _lift_extra
            _cal_mib_lift = float(vram_of_moe(_moe_model_key, num_ctx)) * 1024.0
            try:
                slot._moe_all_gpu_vram_gb = round(max(_cal_mib_lift, _cal_mib_lift + float(_lift_extra)) / 1024.0, 2)
            except AttributeError:
                pass
            logger.info(
                "[MOE-ALL-GPU] %s fits fully in GPU VRAM (%s) — lifting shipped --n-cpu-moe %d -> 0",
                _moe_model_key, _lift_detail, _orig_moe,
            )
    if _moe_count > 0:
        logger.info("MoE experts: %s -> %d (-n-cpu-moe, source=%s)",
                    _moe_model_key, _moe_count, _moe_src)
    elif _moe_explicit:
        logger.info("MoE experts: %s -> 0 (explicit override; all experts on GPU)",
                    _moe_model_key)

    # ── VRAM calibration guard (soft) ──
    # Prefix-aware (2026-10-21): the table keys carry no tag suffixes, so an
    # exact lookup silently skipped every "-a2b"/"-ud"/finetune tag. Use the
    # same resolution vram_of_moe uses, or the estimate and the loader drift
    # apart without a warning.
    from .llama_vram_table import moe_cfg_for as _moe_cfg_for
    _cal_cfg = _moe_cfg_for(_strip_alias(model).strip().lower())
    if (
        _moe_src != "auto-all-gpu"
        and _cal_cfg
        and "calibrated_n_cpu_moe" in _cal_cfg
        and _cal_cfg["calibrated_n_cpu_moe"] != _moe_count
    ):
        logger.warning(
            f"[VRAM-CALIBRATION] {model}: --n-cpu-moe={_moe_count} deviates from the calibrated value "
            f"{_cal_cfg['calibrated_n_cpu_moe']} — the VRAM estimate (vram_of_moe) may now "
            f"be inaccurate. Recalibrate via -lv 5 "
            f"(KV/compute buffer size from the llama-server log)."
        )

    # ── KV cache quantization ────────────────────────────────────────────
    # DENSE-PROFILE-KV (2026-10-27): dense_kv_cache_type consults the
    # model profile first — the MoE path always did via
    # moe_kv_cache_types, dense only read the static family table, so a
    # profile q8_0 (spark-x2.6:4b) silently ran the global q4_0. No
    # profile value -> previous chain (family table -> global; an
    # f16/empty global still means "no quantization flags" for
    # profile-less models).
    if _moe_count <= 0:
        _eff_kv = str(_live_cfg("KV_CACHE_TYPE", KV_CACHE_TYPE, _INIT_KV_CACHE_TYPE) or "")
        _kv_global_active = bool(_eff_kv) and _eff_kv.lower() not in ("f16", "")
        _dense_kv = dense_kv_cache_type(
            _moe_model_key,
            global_default=_eff_kv if _kv_global_active else "",
        )
        if _dense_kv:
            if type(self)._kv_flag_supported:
                cmd += ["--cache-type-k", _dense_kv, "--cache-type-v", _dense_kv]
                logger.info(f"KV cache quantization active: {_dense_kv}")
            else:
                logger.warning(
                    f"--cache-type-k {_dense_kv} not supported by "
                    f"{LLAMA_BIN.name} — falling back to f16. "
                    "Use a newer binary for q4_0 support."
                )

    # ── MoE-Offloading ────────────────────────────────────────────────────
    _moe_cache_mib = 0
    _moe_cache_from_profile = False
    _moe_cache_cpu_share = 0.90
    try:
        from . import llama_config as _lc_cache
        _moe_cache_mib = int(getattr(_lc_cache, "MOE_CACHE_MIB", 0) or 0)
    except (ImportError, AttributeError, TypeError, ValueError):
        _moe_cache_mib = 0
    try:
        from model_configs.models_registry import (
            get_moe_cache_cpu_share as _get_prof_mc_share,
            get_moe_cache_mib as _get_prof_mc_mib,
        )
        if _moe_cache_mib <= 0:
            for _cand in _moe_cands:
                _prof_mc = _get_prof_mc_mib(_cand)
                if _prof_mc is not None:
                    if _prof_mc > 0:
                        _moe_cache_mib = int(_prof_mc)
                        _moe_cache_from_profile = True
                    break
        for _cand in _moe_cands:
            _prof_cs = _get_prof_mc_share(_cand)
            if _prof_cs is not None:
                _moe_cache_cpu_share = float(_prof_cs)
                break
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError) as _mc_err:
        logger.debug("[MOE-CACHE] profile lookup skipped: %s", _mc_err)
    _moe_cache_used = 0
    try:
        slot._moe_cache_used = False
        slot._moe_cache_mib = 0
    except AttributeError as _mc_attr_err:
        logger.debug("[MOE-CACHE] slot reset skipped: %s", _mc_attr_err)
    if _moe_count > 0 and GPU_BACKEND != "cpu":
        if type(self)._moe_flag_supported:
            # --fit aborts in llama.cpp whenever tensor_buft_overrides /
            # --n-cpu-moe are active ("already set by user, abort", ~1.1s waste);
            # replace any --fit on + --fit-target with explicit --fit off.
            _fit_idx = cmd.index("--fit") if "--fit" in cmd else -1
            _fit_was_on = _fit_idx >= 0 and _fit_idx + 1 < len(cmd) and cmd[_fit_idx + 1] == "on"
            if _fit_was_on or "--fit-target" in cmd:
                cmd[:] = _strip_flag_pairs(cmd, _FIT_VALUE_FLAGS)
                cmd += ["--fit", "off"]
                if "--n-gpu-layers" not in cmd:
                    _pin_gl = gpu_layers if gpu_layers is not None else GPU_LAYERS
                    cmd += ["--n-gpu-layers", str(_pin_gl)]
                logger.info(
                    "--fit off (incompatible with --n-cpu-moe=%d; pinning -ngl %s)",
                    _moe_count,
                    cmd[cmd.index("--n-gpu-layers") + 1] if "--n-gpu-layers" in cmd else "auto",
                )
            _loop_ot: str | None = None
            _ot_meta: dict = {}
            try:
                from backend.gguf_meta import read_gguf_metadata as _read_gguf_meta_ot
                _ot_src: str = str(gguf_path) if gguf_path else model
                _ot_meta = _read_gguf_meta_ot(_ot_src) or {}
                if int(_ot_meta.get("loop_count") or 0) > 1:
                    _bc = int(_ot_meta.get("block_count") or 0)
                    _ls = _ot_meta.get("loop_start")
                    _le = _ot_meta.get("loop_end")
                    if isinstance(_ls, int) and isinstance(_le, int):
                        _cand_ot = _build_looped_moe_cpu_ot(_bc, _ls, _le, _moe_count)
                        if _cand_ot and await _help_supports("--override-tensor"):
                            _loop_ot = _cand_ot
            except (ImportError, OSError, RuntimeError, ValueError, TypeError) as _ot_err:
                logger.debug("[MOE-LOOP-OT] metadata probe skipped: %s", _ot_err)
            if _loop_ot:
                cmd += ["--override-tensor", _loop_ot]
                logger.info(
                    "[MOE-LOOP-OT] Looped MoE core-on-GPU offload active: "
                    "%d/%d CPU layers via --override-tensor (%s)",
                    _moe_count, int(_ot_meta.get("block_count") or 0), _loop_ot,
                )
            else:
                cmd += ["--n-cpu-moe", str(_moe_count)]
                logger.info(
                    f"MoE offloading active: {_moe_count} experts on CPU "
                    f"({_moe_model_key})"
                )
            # THREADS-MOE (2026-10-19, revised 2026-11-03): experts in RAM
            # make decode a memory-bound CPU gather. Use HALF of the
            # logical CPUs (the SMT sibling adds contention, not
            # throughput; measured 12.6 vs 16.5 tok/s at 16 vs 8 threads
            # on an 8c/16t Ryzen).
            try:
                import os as _os_thr
                try:
                    # respect cgroup/affinity limits where available;
                    # sched_getaffinity is POSIX-only - resolve dynamically
                    # and fall back to cpu_count exactly as before.
                    _sched_affinity = getattr(_os_thr, "sched_getaffinity", None)
                    if _sched_affinity is None:
                        raise AttributeError("sched_getaffinity unavailable")
                    _logical = len(_sched_affinity(0))
                except (AttributeError, OSError):
                    _logical = int(_os_thr.cpu_count() or 0)
            except (TypeError, ValueError):
                _logical = 0
            _half = max(1, _logical // 2) if _logical else 0
            _target = min(_def_threads, _half) if _half else _def_threads
            if _target < _def_threads:
                # DECODE vs PREFILL (2026-11-09): batch=1 decode is
                # memory-bound and wins from physical cores only. Prefill
                # (ubatch 512+) is compute-bound; halving --threads-batch
                # leaves SMT throughput unused. Keep --threads at half,
                # leave --threads-batch at the full default/logical count.
                if "--threads" in cmd:
                    cmd[cmd.index("--threads") + 1] = str(_target)
                _batch_target = max(
                    int(_def_threads_batch or 0),
                    int(_def_threads or 0),
                    int(_target),
                )
                if "--threads-batch" in cmd:
                    cmd[cmd.index("--threads-batch") + 1] = str(_batch_target)
                logger.info(
                    "MoE threads: decode %d -> %d, prefill batch %d "
                    "(half of %d logical CPUs; experts on CPU)",
                    _def_threads, _target, _batch_target, _logical,
                )
            # EXPERT-CACHE (2026-11-03): opt-in or profile --moe-cache-mib.
            if moe_cache and _moe_cache_mib > 0:
                _has_mc = await _help_supports("--moe-cache-mib")
                _has_cs = (await _help_supports("--moe-cache-cpu-share")) if _has_mc else False
                if _has_mc and _moe_cache_from_profile and not _has_cs:
                    logger.info(
                        "MoE expert cache from profile (%d MiB) skipped: "
                        "%s lacks --moe-cache-cpu-share",
                        _moe_cache_mib, LLAMA_BIN.name)
                elif _has_mc:
                    if GPU_BACKEND == "vulkan":
                        logger.warning(
                            "MoE expert cache on Vulkan: llama.cpp #30697 "
                            "reports load crashes - a failed load is "
                            "retried once without the flag")
                    cmd += ["--moe-cache-mib", str(_moe_cache_mib)]
                    _moe_cache_used = int(_moe_cache_mib)
                    try:
                        slot._moe_cache_used = True
                        slot._moe_cache_mib = int(_moe_cache_mib)
                    except AttributeError as _mc_set_err:
                        logger.debug("[MOE-CACHE] slot flag skipped: %s", _mc_set_err)
                    logger.info(
                        "MoE expert cache: %d MiB (--moe-cache-mib)",
                        _moe_cache_mib)
                    if _has_cs:
                        _cs_str = f"{_moe_cache_cpu_share:.2f}".rstrip("0").rstrip(".") or "0"
                        cmd += ["--moe-cache-cpu-share", _cs_str]
                        logger.info(
                            "MoE expert cache CPU share: %s (--moe-cache-cpu-share)",
                            _cs_str)
                else:
                    logger.warning(
                        "--moe-cache-mib is not supported by %s - ignored",
                        LLAMA_BIN.name)
            # MoE-specific optimizations
            cmd += ["--no-warmup"]
            # LARGE-MOE MLOCK SKIP: same rule as the --load-mode path in
            # manager_load (llama_mlock must not force mmap+mlock for large
            # MoE GGUFs) — this is the legacy branch for binaries without
            # --load-mode.
            _lm_skip_large_moe = False
            try:
                from backend.manager_load import (
                    is_large_moe_gguf as _lm_large,
                    _mlock_skip_large_moe_enabled as _lm_skip_on,
                )
                _lm_skip_large_moe = _lm_large(model) and _lm_skip_on()
            except (ImportError, AttributeError, TypeError, ValueError, OSError):
                _lm_skip_large_moe = False
            if (not type(self)._load_mode_supported and _llama_cfg.MLOCK_MODEL
                    and not _lm_skip_large_moe):
                cmd += ["--mlock"]
                logger.info("--mlock active (model locked in RAM)")
            if type(self)._kv_flag_supported:
                _moe_kv = moe_kv_cache_types(_moe_model_key)
                cmd += ["--cache-type-k", _moe_kv, "--cache-type-v", _moe_kv]
                logger.info("MoE KV cache: %s (ctx=%d, VRAM optimised)",
                            _moe_kv, num_ctx)
        else:
            logger.warning(
                f"--n-cpu-moe {_moe_count} is not supported by "
                f"{LLAMA_BIN.name} - the MoE model runs without expert "
                "offloading. Use a newer binary (b8278+)."
            )

    # The MiB value lives in the local `_moe_cache_used`; the slot attribute
    # is only the bool marker (used elsewhere as a flag). Returning
    # int(slot...) would collapse every cache size to 1 MiB and make the
    # VRAM pre-flight under-estimate by (MOE_CACHE_MIB - 1).
    return _MoePhase(
        cmd=cmd,
        moe_cache_used=_moe_cache_used,
        all_gpu_lifted=_all_gpu_lifted,
        all_gpu_extra_mib=_all_gpu_extra_mib,
    )



@dataclasses.dataclass
class _ModelFlagsPhase:
    """Phase-5 outputs (split 4.5): the model-config-augmented cmd and
    the resolved mmproj path (consumed by the spawn tail)."""
    cmd: list = dataclasses.field(default_factory=list)
    mmproj_resolved: object = None


async def _phase_model_flags(self, cmd, model: str, _model_base: str,
                             gguf_path, vision: bool) -> _ModelFlagsPhase:
    from backend.manager_load import (  # lazy: module cycle
        _append_chat_template, _JINJA_BASES,
        _omit_mmproj_for, _REASONING_ON_BASES,
    )
    from .llama_models import resolve_mmproj_path
    # ── Speculative decoding (MTP / Gemma-4 sidecar / DSpark / DFlash) ────
    _spec_cfg = await _resolve_spec_config(self, model, log_warnings=True)
    await _append_spec_flags(self, cmd, model, _spec_cfg)

    # ── Jinja-Chat-Template ───────────────────────────────────────────────
    # (Bases: module-level _JINJA_BASES — registry "jinja" wins.)

    # User/shipped registry config: jinja / reasoning / distilled / template / extra_args
    # fetched via a single get_profile(model) call (falling back to individual
    # getters only when monkeypatched in tests).
    _reg_jinja = None
    _reg_reasoning = None
    _reg_distilled = None
    _reg_template = None
    _reg_extra_args: list[str] = []
    try:
        import model_configs.models_registry as _mr
        _prof = (_mr.get_profile(model) or {}) if hasattr(_mr, "get_profile") else {}
        if getattr(_mr.is_jinja, "__module__", "") != "model_configs.models_registry":
            _reg_jinja = _mr.is_jinja(model)
        elif "jinja" in _prof and _prof["jinja"] is not None:
            _reg_jinja = bool(_prof["jinja"])

        if getattr(_mr.get_reasoning, "__module__", "") != "model_configs.models_registry":
            _reg_reasoning = _mr.get_reasoning(model)
        else:
            _rv = str(_prof.get("reasoning") or "").lower()
            _reg_reasoning = _rv if _rv in ("on", "off") else None

        if getattr(_mr.is_distilled, "__module__", "") != "model_configs.models_registry":
            _reg_distilled = _mr.is_distilled(model)
        elif "distilled" in _prof and _prof["distilled"] is not None:
            _reg_distilled = bool(_prof["distilled"])

        if getattr(_mr.get_chat_template, "__module__", "") != "model_configs.models_registry":
            _reg_template = _mr.get_chat_template(model)
        else:
            _tv = str(_prof.get("chat_template") or "").strip()
            _reg_template = _tv or None

        if getattr(_mr.get_extra_args, "__module__", "") != "model_configs.models_registry":
            _reg_extra_args = _mr.get_extra_args(model)
        else:
            _ea_raw = _prof.get("extra_args")
            if isinstance(_ea_raw, str):
                _reg_extra_args = [tok for tok in _ea_raw.split() if tok]
            elif isinstance(_ea_raw, list):
                _reg_extra_args = [str(tok).strip() for tok in _ea_raw if str(tok).strip()]
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError, ImportError) as _e:
        logger.debug("[MODEL-CONFIG] registry probe skipped: %s", _e)
    try:
        from backend.gguf_meta import read_gguf_metadata as _read_gguf_meta
        _gguf_meta = _read_gguf_meta(gguf_path or model)
    except (ImportError, OSError, ValueError, TypeError) as _e:
        logger.debug("[MODEL-CONFIG] gguf_meta probe skipped: %s", _e)
        _gguf_meta = {}

    #
    # Per-request control via the /no_think token in the system prompt (server.py tool calls).
    #
    _DISTILLED_MODELS = {"qwen3.5:2b-d", "qwen3.5:4b-d", "qwen3.5:9b-d", "qwen3.5:4b-ud-v3", "qwen3.5:9b-ud"}
    # Server <think> content goes to reasoning_content → split_thinking + thinking_budget apply.
    # (Bases: module-level _REASONING_ON_BASES — registry "reasoning" wins.)
    # Per-model override (duo tool-thinking toggle): the flag is bound to a
    # specific server instance, so it must only fire for the model it was
    # set for — a plain consume-once flag landed on whichever model loaded
    # first (e.g. the planner) and left the coder server at template default.
    from .llama_manager_utils import _nm as _nm_ro
    _inst_ro = getattr(self, "__dict__", {}).get("_reasoning_override")
    _cls_ro = getattr(type(self), "_reasoning_override", None)
    _ro_for_model = None
    _norm_ro_m = _nm_ro(model)
    for _is_inst, _ro_map in ((True, _inst_ro), (False, _cls_ro)):
        if isinstance(_ro_map, dict):
            _hit_k = None
            if model in _ro_map:
                _hit_k = model
            else:
                for _rk in list(_ro_map.keys()):
                    if _nm_ro(_rk) == _norm_ro_m:
                        _hit_k = _rk
                        break
            if _hit_k is not None:
                _ro_for_model = _ro_map.pop(_hit_k, None)
                if not _ro_map:
                    if _is_inst:
                        self._reasoning_override = None
                    else:
                        type(self)._reasoning_override = None
                break
    if _ro_for_model is not None:
        cmd += ["--reasoning", "on" if _ro_for_model else "off"]
        logger.info(f"--reasoning {'on' if _ro_for_model else 'off'} for {model} (user override)")
    elif _reg_reasoning in ("on", "off"):
        cmd += ["--reasoning", _reg_reasoning]
        logger.info(f"--reasoning {_reg_reasoning} for {model} (registry config)")
    elif model in _DISTILLED_MODELS or _reg_distilled:
        cmd += ["--reasoning", "on"]
        logger.info(f"--reasoning on for distilled model: {model}")
    elif _model_base in _REASONING_ON_BASES:
        cmd += ["--reasoning", "on"]
        logger.info(f"--reasoning on for thinking base: {model}")
    elif _model_base in ("qwen3.5", "omnicoder"):
        cmd += ["--reasoning", "off"]
    elif _gguf_meta.get("has_thinking"):
        cmd += ["--reasoning", "on"]
        logger.info(f"--reasoning on for dropped GGUF with think tokens: {model}")

    # ── mmproj (vision projector) ─────────────────────────────────────────
    # TEST SWITCH (2026-10-04): the negative test for the
    # /props vision gate needs a server that RUNS without the projector
    # while the plan, the profile and the file on disk all say vision.
    # Renaming the file fires the OLDER attach-time file check instead -
    # this env var (default off) omits --mmproj at start so ONLY the
    # post-load /props gate can catch the drop. Value = model substring
    # (e.g. "9b-ud" scopes it to one role; "*" = all models).
    _mmproj_resolved = None  # H-audit: default for unlisted vision bases
    if _omit_mmproj_for(model, vision=vision):
        _mmproj_resolved = None
    elif _needs_mmproj(model, vision=vision):
        _mmproj_resolved = None
        try:
            _mmproj = resolve_mmproj_path(model)
            if _mmproj:
                _p = Path(_mmproj)
                if _p.exists():
                    _mmproj_resolved = _p
                else:
                    logger.warning(f"mmproj path does not exist on disk: {_p}")
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError) as e:
            logger.warning(f"mmproj lookup failed for {model}: {e}")

        if _mmproj_resolved is None:
            # MMFALLBACK-STRICT (2026-10-01): only a size-tag MATCHING file
            # is used — the old "first mmproj in directory" put a 2B
            # projector on a 4B model (broken vision, wrong dimensions)
            _gguf_dir = Path(gguf_path).parent
            _mmproj_resolved = pick_mmproj_fallback(_gguf_dir, model)
            if _mmproj_resolved:
                logger.info(f"mmproj fallback (GGUF directory): {_mmproj_resolved}")
            else:
                logger.warning(
                    f"mmproj fallback: no size-tag matching projector for '{model}' "
                    f"in {_gguf_dir} — server starts WITHOUT mmproj; image requests "
                    f"will return 0 tokens. Place a matching mmproj-*.gguf or set "
                    f"mmproj_filename in the model registry.")

        if _mmproj_resolved:
            cmd += ["--mmproj", str(_mmproj_resolved)]
            logger.info(f"mmproj: {_mmproj_resolved}")
        else:
            logger.warning(
                f"WARNING: no mmproj found for '{model}'.\n"
                f"  The model starts, but vision requests (images) will fail.\n"
                f"  Fixes:\n"
                f"    1. Re-pull the model in Ollama: ollama pull {model}\n"
                f"    2. Place mmproj.gguf manually in {Path(gguf_path).parent}\n"
                f"    3. Add an 'mmproj' key to models.json (if llama_models.py supports it)"
            )

    _use_jinja = (
        _reg_jinja
        if _reg_jinja is not None
        else (_model_base in _JINJA_BASES or bool(_gguf_meta.get("has_chat_template")))
    )
    if _use_jinja:
        cmd += ["--jinja"]
        logger.info(f"--jinja enabled for {model}")
    # CHAT-TEMPLATE-ONE (2026-10-30, audit S2): one helper, one flag —
    # registry template wins, fallback chain only for qwen*/hermes bases.
    _append_chat_template(cmd, _model_base, _reg_template)
    _global_extra_raw = str(
        _live_cfg("LLAMA_EXTRA_ARGS", LLAMA_EXTRA_ARGS, _INIT_LLAMA_EXTRA_ARGS) or ""
    ).strip()
    if _global_extra_raw:
        try:
            _global_extra_tokens = shlex.split(_global_extra_raw)
        except ValueError as _sh_err:
            logger.warning("Ignoring invalid global LLAMA_EXTRA_ARGS=%r: %s", _global_extra_raw, _sh_err)
            _global_extra_tokens = []
        if _global_extra_tokens:
            cmd.extend(_global_extra_tokens)
            logger.info("Extra args (global) for %s: %s", model, _global_extra_tokens)
    if _reg_extra_args:
        cmd.extend(_reg_extra_args)
        logger.info(f"Extra args (profile) for {model}: {_reg_extra_args}")

    return _ModelFlagsPhase(cmd=cmd, mmproj_resolved=_mmproj_resolved)



_MOE_CACHE_VALUE_FLAGS = frozenset({"--moe-cache-mib", "--moe-cache-cpu-share"})


def _clear_moe_cache_flags(cmd: list[str], slot) -> None:
    """Remove MoE expert cache CLI flags and reset slot cache tracking."""
    cmd[:] = _strip_flag_pairs(cmd, _MOE_CACHE_VALUE_FLAGS)
    try:
        slot._moe_cache_used = False
        slot._moe_cache_mib = 0
    except AttributeError as _err:
        logger.debug("[MOE-CACHE-TRIM] slot reset skipped: %s", _err)


def _try_trim_moe_cache_mib(
    mgr,
    slot,
    cmd: list[str],
    model: str,
    num_ctx: int,
    fit: CanFitResult,
    moe_cache_used: float,
) -> tuple[CanFitResult, float]:
    """Trim --moe-cache-mib down in 256 MiB steps (or drop it) when live VRAM is tight."""
    if fit.ok or "--moe-cache-mib" not in cmd:
        return fit, float(moe_cache_used)
    try:
        idx = cmd.index("--moe-cache-mib")
        cur_mib = int(cmd[idx + 1])
    except (ValueError, IndexError, TypeError):
        return fit, float(moe_cache_used)
    if cur_mib <= 0:
        return fit, float(moe_cache_used)
    other_extra = max(0.0, float(moe_cache_used) - float(cur_mib))
    candidates = [m for m in range(((cur_mib - 1) // 256) * 256, 511, -256)] + [0]
    last_fit = fit
    for cand_mib in candidates:
        cand_fit = mgr.can_fit(
            model, num_ctx,
            exclude_slot_id=slot.slot_id,
            extra_needed_mib=other_extra + float(cand_mib),
        )
        last_fit = cand_fit
        if not cand_fit.ok:
            continue
        if cand_mib > 0:
            cmd[idx + 1] = str(cand_mib)
            try:
                slot._moe_cache_mib = cand_mib
            except AttributeError as _err:
                logger.debug("[MOE-CACHE-TRIM] slot update skipped: %s", _err)
            logger.warning(
                "[MOE-CACHE-TRIM] %s @ctx=%d does not fit with cache=%d MiB "
                "(needed=%.0fMiB, free=%.0fMiB) — trimming --moe-cache-mib=%d MiB",
                model, num_ctx, cur_mib, fit.needed_mib, fit.free_mib, cand_mib,
            )
            return cand_fit, other_extra + float(cand_mib)
        _clear_moe_cache_flags(cmd, slot)
        logger.warning(
            "[MOE-CACHE-TRIM] %s @ctx=%d does not fit with cache=%d MiB — dropping expert cache",
            model, num_ctx, cur_mib,
        )
        return cand_fit, other_extra
    _clear_moe_cache_flags(cmd, slot)
    logger.warning(
        "[MOE-CACHE-TRIM] %s @ctx=%d still short at cache=0 — dropping before fallback",
        model, num_ctx,
    )
    return last_fit, other_extra


def _auto_step_moe_cpu_offload(
    mgr,
    slot,
    cmd: list[str],
    model: str,
    gguf_path,
    num_ctx: int,
    fit,
    moe_cache_used: float,
    ub_base: int,
    ub_eff: int,
    ub_src: str,
    ub_delta_mib: float,
):
    """When live VRAM blocks an MoE load at its default --n-cpu-moe, step CPU
    expert offloading upward (up to GGUF block_count) so the full context can
    still load on GPU+CPU instead of refusing."""
    if fit.ok:
        return fit, moe_cache_used, ub_delta_mib, None
    idx = -1
    ot_idx = -1
    if "--n-cpu-moe" in cmd:
        idx = cmd.index("--n-cpu-moe")
        try:
            cur_moe = int(cmd[idx + 1])
        except (ValueError, IndexError, TypeError):
            return fit, moe_cache_used, ub_delta_mib, None
    elif "--override-tensor" in cmd:
        ot_idx = cmd.index("--override-tensor")
        try:
            parsed_moe = _parse_looped_moe_ot_count(cmd[ot_idx + 1])
        except IndexError:
            return fit, moe_cache_used, ub_delta_mib, None
        if parsed_moe is None:
            return fit, moe_cache_used, ub_delta_mib, None
        cur_moe = parsed_moe
    else:
        return fit, moe_cache_used, ub_delta_mib, None

    try:
        from backend.gguf_meta import read_gguf_metadata as _read_gguf_meta
        meta = _read_gguf_meta(gguf_path or model) or {}
    except (ImportError, OSError, RuntimeError, ValueError, TypeError):
        meta = {}
    total_blocks = int(meta.get("block_count") or 0)
    if total_blocks <= cur_moe:
        return fit, moe_cache_used, ub_delta_mib, cur_moe
    loop_count = int(meta.get("loop_count") or 0)
    loop_start = meta.get("loop_start")
    loop_end = meta.get("loop_end")

    norm_model = _strip_alias(model)
    base_vram_gb = vram_of_moe(norm_model, num_ctx)
    has_ub_delta = ub_delta_mib > 0 and ub_eff > ub_base

    def _probe(cand_moe: int, extra_mib: float, margin_mib: int | None = None):
        step_gb = vram_of_moe(norm_model, num_ctx, n_cpu_moe=cand_moe)
        delta_mib = (step_gb - base_vram_gb) * 1024.0
        if delta_mib >= 0:
            return None
        kwargs = {
            "exclude_slot_id": slot.slot_id,
            "extra_needed_mib": extra_mib + delta_mib,
        }
        if margin_mib is not None:
            kwargs["safety_margin_mib"] = margin_mib
        return mgr.can_fit(model, num_ctx, **kwargs)

    passes: list[tuple[float, int | None, bool]] = [
        (float(moe_cache_used), None, False),
    ]
    if has_ub_delta:
        passes.append((max(0.0, float(moe_cache_used) - float(ub_delta_mib)), None, True))
    reduced_extra = (
        max(0.0, float(moe_cache_used) - float(ub_delta_mib))
        if has_ub_delta
        else float(moe_cache_used)
    )
    passes.append((reduced_extra, VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB, has_ub_delta))

    for extra_mib, margin_mib, drop_ub in passes:
        for cand_moe in range(cur_moe + 1, total_blocks + 1):
            cand_fit = _probe(cand_moe, extra_mib, margin_mib)
            if cand_fit is None or not cand_fit.ok:
                continue
            if idx >= 0:
                cmd[idx + 1] = str(cand_moe)
            elif ot_idx >= 0:
                new_ot = (
                    _build_looped_moe_cpu_ot(
                        total_blocks, int(loop_start), int(loop_end), cand_moe,
                    )
                    if (
                        loop_count > 1
                        and isinstance(loop_start, int)
                        and isinstance(loop_end, int)
                        and cand_moe < total_blocks
                    )
                    else None
                )
                if new_ot:
                    cmd[ot_idx + 1] = new_ot
                else:
                    cmd[ot_idx:ot_idx + 2] = ["--n-cpu-moe", str(cand_moe)]
            if drop_ub:
                try:
                    cmd[cmd.index("--ubatch-size") + 1] = str(int(ub_base))
                    cmd[cmd.index("--batch-size") + 1] = str(max(1024, int(ub_base)))
                except (ValueError, TypeError):
                    logger.warning("[MOE-UBATCH] could not rewrite --ubatch-size in cmd")
                moe_cache_used = max(0.0, float(moe_cache_used) - float(ub_delta_mib))
                ub_delta_mib = 0.0
            logger.warning(
                "[MOE-AUTO-CPU] %s @ctx=%d does not fit at --n-cpu-moe=%d "
                "(needed=%.0fMiB, free=%.0fMiB) — stepping CPU MoE offload to "
                "--n-cpu-moe=%d/%d (est=%.0fMiB + %dMiB margin%s)",
                model, num_ctx, cur_moe, fit.needed_mib, fit.free_mib,
                cand_moe, total_blocks, cand_fit.needed_mib, cand_fit.margin_mib,
                f", ubatch {ub_eff}->{ub_base}" if drop_ub else "",
            )
            return cand_fit, moe_cache_used, ub_delta_mib, cand_moe

    return fit, moe_cache_used, ub_delta_mib, cur_moe


def build_llama_subprocess_env(
    llama_bin: str | Path | None = None,
    *,
    for_probe: bool = False,
) -> dict[str, str] | None:
    """Return child env overrides for llama-server (or probes) or None to inherit os.environ.

    POSIX-LIB-PATH (2026-09-13): delegates to llama_manager_utils._build_llama_spawn_env
    so probes and spawns share one canonical LD_LIBRARY_PATH builder.
    """
    from .llama_manager_utils import _build_llama_spawn_env as _shared_env
    return _shared_env(llama_bin or LLAMA_BIN, for_probe=for_probe)


def _build_llama_spawn_env() -> dict[str, str] | None:
    """Return child env overrides for llama-server or None to inherit os.environ."""
    return build_llama_subprocess_env(LLAMA_BIN, for_probe=False)


async def _phase_preflight_and_spawn(self, slot, cmd, model: str,
                                     gguf_path, num_ctx: int,
                                     vision: bool, n_parallel: int,
                                     ctx_graceful: bool,
                                     _model_base: str, _load_mode: str,
                                     _mmproj_resolved,
                                     _moe_cache_used: float,
                                     _evicted_here: bool, *,
                                     ub_base: int = 0, ub_eff: int = 0,
                                     ub_src: str = "",
                                     ub_delta_mib: float = 0.0,
                                     load_mode_cfg: dict | None = None) -> None:
    # `_moe_cache_used` is the pre-flight extra_needed_mib: the MoE expert
    # cache (MiB) PLUS the MoE-UBATCH-RAISE compute-buffer delta (see
    # manager_load._start_process) — both must gate the load together.
    # If the raised ubatch alone tips the estimate over, retry the ESTIMATE at
    # the baseline ubatch and downgrade cmd only when that baseline fits.
    # This runs after peer eviction/reclaim and honors vram_preflight_gate.
    from backend.manager_load import (  # lazy: module cycle
        _archive_old_slot_logs, _pre_flight_evict_candidates,
    )
    from . import llama_config as _llama_cfg
    from .llama_models import list_available_models, _strip_alias
    from model_configs.models_registry import get_vram_gb_override as _get_vram_ovr
    # Vision projector + CLIP buffer (4.1) + external drafter surcharge:
    _mmproj_mib = mmproj_surcharge_mib(_mmproj_resolved)
    if _mmproj_mib > 0.0:
        _moe_cache_used = float(_moe_cache_used) + _mmproj_mib
    # External drafter (DFlash/DSpark): if the profile carries a calibrated
    # vram_gb_override (measured with drafter loaded), avoid double-counting;
    # otherwise add its estimated footprint upfront so pre-flight never silently
    # overflows VRAM. Record _draft_save_mib so tight VRAM can drop the drafter
    # before degrading ctx or failing.
    _draft_save_mib = _external_draft_footprint_mib(cmd, model)
    _vram_ovr_val = next(
        (_v for _c in _ud_candidates(_strip_alias(model)) if (_v := _get_vram_ovr(_c)) is not None),
        None,
    )
    if _draft_save_mib > 0.0 and _vram_ovr_val is None:
        _moe_cache_used = float(_moe_cache_used) + _draft_save_mib
    # ── HARTER PRE-FLIGHT-VRAM-GATE ───────────────────────────────────────
    _fit = self.can_fit(model, num_ctx, exclude_slot_id=slot.slot_id,
                        extra_needed_mib=_moe_cache_used)
    logger.info(
        "[PRE-FLIGHT] %s @ctx=%d: needed=%.0fMiB + margin=%dMiB vs free=%.0fMiB (%s) → %s",
        model, num_ctx, _fit.needed_mib, _fit.margin_mib, _fit.free_mib, _fit.source,
        "OK" if _fit.ok else "BLOCK",
    )
    if not _fit.ok and _evicted_here:
        _fit = await self._pre_flight_grace_recheck(
            model, num_ctx, slot,
            safety_margin_mib=VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB,
            progress_abort_s=12.0,
            extra_needed_mib=_moe_cache_used,
        )
    if not _fit.ok:
        # RECLAIM-WAIT (2026-10-03): a just-killed slot (planner evict,
        # adopt-kill) releases its VRAM a few seconds LATE on Vulkan.
        # Wait once for the reclaim, then re-check with the same grace rules.
        _fit, _rw_pre = await _try_vram_reclaim_wait(
            self, model, num_ctx, slot.slot_id, _fit,
            extra_needed_mib=_moe_cache_used, stall_abort_s=8.0,
        )
        if _rw_pre:
            logger.info(
                "[PRE-FLIGHT] VRAM reclaimed after wait - re-checking fit for %s @ctx=%d",
                model, num_ctx,
            )
    #      pinned slots stay untouchable).
    if not _fit.ok:
        _recovered = False
        _scan_actions = 0
        try:
            self._last_orphan_scan_ts = time.time()
            _scan_actions = await self._adopt_orphan_slots()
        except (OSError, RuntimeError, ValueError, TypeError, asyncio.TimeoutError) as _scan_exc:
            logger.warning(
                "[PRE-FLIGHT] orphan-adoption scan failed: %s", _scan_exc
            )
        if _scan_actions:
            logger.info(
                "[PRE-FLIGHT] %d untracked port action(s) (adopt/kill) after block",
                _scan_actions,
            )
            _fit = self.can_fit(model, num_ctx, exclude_slot_id=slot.slot_id,
                                extra_needed_mib=_moe_cache_used)
            if not _fit.ok:
                _fit = await self._pre_flight_grace_recheck(
                    model, num_ctx, slot,
                    safety_margin_mib=VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB,
                    progress_abort_s=12.0,
                    extra_needed_mib=_moe_cache_used,
                )
            _recovered = _fit.ok
        if not _recovered and not _fit.ok:
            while not self.can_fit(model, num_ctx, exclude_slot_id=slot.slot_id,
                                   extra_needed_mib=_moe_cache_used).ok:
                _ev_cands: list = _pre_flight_evict_candidates(self._slots, slot)
                if not _ev_cands:
                    # IN-USE GUARD (2026-10-17): refuse instead of killing a
                    # pinned/in-flight slot. Name the blockers so the caller
                    # can show "role X wants model Y, blocked by Z".
                    _blockers = [
                        f"{s.model or '?'}(slot {s.slot_id}"
                        f"{', pinned' if s.pinned else ''}"
                        f"{', in-flight' if int(getattr(s, 'in_flight', 0)) > 0 else ''}"
                        f"{', loading' if getattr(s, '_loading', False) else ''})"
                        for s in self._slots
                        if s is not slot and s.is_running
                    ]
                    logger.warning(
                        "[PRE-FLIGHT-REFUSE] %s @ctx=%d does not fit; not evicting "
                        "in-use slots%s", model, num_ctx,
                        (" - blocked by " + ", ".join(_blockers)) if _blockers else "",
                    )
                    break
                _victim = _ev_cands[0]
                self._metric_inc("evictions_total")
                self._metric_inc("evictions_preflight")
                logger.info(
                    "[PRE-FLIGHT-EVICT] %s (slot %d) sacrificed for load %s @ctx=%d",
                    _victim.model, _victim.slot_id, model, num_ctx,
                )
                _lk_pf = getattr(self, "_lock", None)
                if _lk_pf is not None:
                    async with _lk_pf:
                        _victim._lifecycle_gen = int(getattr(_victim, "_lifecycle_gen", 0)) + 1
                        _victim._loading = True  # claim-for-kill (2026-11-08)
                        _victim.model = None
                else:
                    _victim._loading = True  # claim-for-kill (2026-11-08)
                if hasattr(self, "_kill_claimed_slot"):
                    await self._kill_claimed_slot(_victim)
                else:
                    await _kill_slot_async(_victim)
                _fit = await self._pre_flight_grace_recheck(
                    model, num_ctx, slot,
                    safety_margin_mib=VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB,
                    progress_abort_s=12.0,
                    extra_needed_mib=_moe_cache_used,
                )
                if _fit.ok:
                    break
    if not _fit.ok:
        _fit = self.can_fit(model, num_ctx, exclude_slot_id=slot.slot_id,
                            extra_needed_mib=_moe_cache_used)
    if (not _fit.ok and _llama_cfg.VRAM_PREFLIGHT_GATE
            and "--moe-cache-mib" in cmd):
        _fit, _moe_cache_used = _try_trim_moe_cache_mib(
            self, slot, cmd, model, num_ctx, _fit, _moe_cache_used,
        )
    if (not _fit.ok and ub_delta_mib > 0 and ub_eff > ub_base
            and _llama_cfg.VRAM_PREFLIGHT_GATE):
        _fit_base = self.can_fit(
            model, num_ctx, exclude_slot_id=slot.slot_id,
            extra_needed_mib=max(0.0, float(_moe_cache_used) - float(ub_delta_mib)),
        )
        if _fit_base.ok:
            try:
                cmd[cmd.index("--ubatch-size") + 1] = str(int(ub_base))
                cmd[cmd.index("--batch-size") + 1] = str(max(1024, int(ub_base)))
            except (ValueError, TypeError):
                logger.warning("[MOE-UBATCH] could not rewrite --ubatch-size in cmd")
            _moe_cache_used = max(0.0, float(_moe_cache_used) - float(ub_delta_mib))
            _fit = _fit_base
            logger.warning(
                "[MOE-UBATCH] %s: %d (%s) does not fit (needed=%.0fMiB, "
                "free=%.0fMiB) — keeping baseline %d",
                model, ub_eff, ub_src, _fit_base.needed_mib,
                _fit_base.free_mib, ub_base,
            )
            ub_delta_mib = 0.0
    if not _fit.ok and _draft_save_mib > 0.0:
        _fit, _moe_cache_used, _draft_dropped = _try_drop_external_drafter(
            self, slot, cmd, model, num_ctx, _fit, _moe_cache_used, _draft_save_mib,
        )
        if _draft_dropped:
            _draft_save_mib = 0.0
            _new_lm = await _refresh_load_mode_on_draft_drop(cmd, model, load_mode_cfg)
            if _new_lm:
                _load_mode = _new_lm
    _active_moe_count = None
    if not _fit.ok and _llama_cfg.VRAM_PREFLIGHT_GATE and ("--n-cpu-moe" in cmd or "--override-tensor" in cmd):
        _fit, _moe_cache_used, ub_delta_mib, _active_moe_count = _auto_step_moe_cpu_offload(
            self, slot, cmd, model, gguf_path, num_ctx,
            _fit, _moe_cache_used, ub_base, ub_eff, ub_src, ub_delta_mib,
        )
        if (
            not _fit.ok and _draft_save_mib > 0.0 and "--model-draft" in cmd
        ):
            # If stepping all MoE experts couldn't fit with the sidecar drafter,
            # drop the drafter and retry MoE stepping on the target alone.
            cmd[:] = _strip_external_drafter_flags(cmd)
            _moe_cache_used = float(_moe_cache_used) - float(_draft_save_mib)
            _draft_save_mib = 0.0
            _new_lm = await _refresh_load_mode_on_draft_drop(cmd, model, load_mode_cfg)
            if _new_lm:
                _load_mode = _new_lm
            logger.warning(
                "[PRE-FLIGHT-DROP-DRAFTER] %s @ctx=%d: dropping external drafter "
                "before retrying MoE expert step-up", model, num_ctx,
            )
            _fit = self.can_fit(model, num_ctx, exclude_slot_id=slot.slot_id,
                                extra_needed_mib=_moe_cache_used)
            if not _fit.ok:
                _fit, _moe_cache_used, ub_delta_mib, _active_moe_count = _auto_step_moe_cpu_offload(
                    self, slot, cmd, model, gguf_path, num_ctx,
                    _fit, _moe_cache_used, ub_base, ub_eff, ub_src, ub_delta_mib,
                )
    if not _fit.ok:
        # AUDIT-FIX 2026-08-03: diagnostic attributes + time series log.
        # external_usage_est = Total - free - own loaded slots (foreign usage).
        _current_own = sum(
            slot_effective_vram_gb(s, vram_fn=lambda m, c: vram_of_moe(_strip_alias(m), c)) * 1024
            + slot_mmproj_vram_mib(s.model, bool(getattr(s, "_vision", False)))
            for s in self._slots if s.is_running and s.model
        )
        _ext_est = max(0, int(_effective_total_vram_mib() - _fit.free_mib - _current_own))
        # FIXED-DOMINANT (2026-09-06): the model's base load must fit at least
        # at minimal context WITH reduced margin, else every resolution is
        # pointless (old: 768 margin → hidden false blocks).
        _fit_ub_base_mib = ubatch_extra_mib(int(getattr(_llama_cfg, "LLAMA_UBATCH", 256) or 256))
        _ctx_extra_mib = _fit_ub_base_mib + float(_moe_cache_used)
        _base_4k_gb = (
            vram_of_moe(_strip_alias(model), 4096, n_cpu_moe=_active_moe_count)
            if _active_moe_count is not None
            else vram_of_moe(_strip_alias(model), 4096)
        )
        _min_needed = (_base_4k_gb * 1024) + VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB + _ctx_extra_mib
        _fixed_dominant = _min_needed > _fit.free_mib
        # CTX/MARGIN RESOLUTION (2026-09-06): previously a fixed 768-MiB
        # margin silently degraded to 4096 when the full context just barely
        # did not fit. With MoE + CPU expert offloading context costs almost
        # nothing (hermes 35b-a3b @40960: needed ≈ 5018 MiB; 768 margin → 5786
        # blocks, 256 margin → 5274 fits in ~5.5-5.7 GB free). Policy:
        #   1. full requested ctx, first full then reduced margin (256)
        #   2. only with allow_graceful (non-coder callers): ladder
        #      16384/12288/8192 (each 768→256); 4096 only for small requests
        #   3. strict requests (ctx_graceful=False, coder) NEVER degrade —
        #      they fail clearly (VRAMPreFlightError, min-ctx floor).
        _downgraded = False
        if not _fixed_dominant:
            _free_res = await asyncio.to_thread(get_live_gpu_free_mib)
            if _free_res is None:
                _free_res = _fit.free_mib
            _eff_margin = (
                int(VRAM_PRE_FLIGHT_MARGIN_MIB)
                if VRAM_PRE_FLIGHT_MARGIN_MIB != _INIT_PREFLIGHT_MARGIN
                else int(getattr(_llama_utils, "VRAM_PRE_FLIGHT_MARGIN_MIB", VRAM_PRE_FLIGHT_MARGIN_MIB))
            )
            _res = resolve_ctx_fit(
                num_ctx, _free_res,
                lambda _c: max(
                    0.0,
                    (
                        vram_of_moe(_strip_alias(model), int(_c), n_cpu_moe=_active_moe_count)
                        if _active_moe_count is not None
                        else vram_of_moe(_strip_alias(model), int(_c))
                    ) * 1024 + _ctx_extra_mib,
                ),
                margin_mib=_eff_margin,
                allow_graceful=ctx_graceful,
            )
            if _res is not None:
                _chosen_ctx, _chosen_margin = _res
                if _chosen_ctx != num_ctx:
                    _old_req = num_ctx
                    num_ctx = _chosen_ctx
                    slot._num_ctx = _chosen_ctx
                    # Rewrite the --ctx-size flag that was baked into cmd
                    # before the pre-flight check.
                    for _ci, _ca in enumerate(cmd):
                        if _ca == "--ctx-size" and _ci + 1 < len(cmd):
                            cmd[_ci + 1] = str(num_ctx)
                            break
                    _fit = self.can_fit(model, num_ctx, safety_margin_mib=_chosen_margin,
                                        exclude_slot_id=slot.slot_id,
                                        extra_needed_mib=_moe_cache_used)
                    if _fit.ok:
                        logger.warning(
                            "[PRE-FLIGHT-CTX-DOWN] %s @ctx=%d does not fit with full margin "
                            "(%dMiB free) — using ctx=%d with margin %dMiB (graceful=%s)",
                            model, _old_req, int(_free_res), num_ctx, _chosen_margin,
                            ctx_graceful,
                        )
                        _downgraded = True
                    else:
                        num_ctx = _old_req
                        slot._num_ctx = _old_req
                        for _ci, _ca in enumerate(cmd):
                            if _ca == "--ctx-size" and _ci + 1 < len(cmd):
                                cmd[_ci + 1] = str(_old_req)
                                break
                        logger.warning(
                            "[PRE-FLIGHT-CTX-DOWN] %s downgraded ctx=%d still fails can_fit "
                            "(needed=%.0fMiB + margin=%dMiB > free=%.0fMiB)",
                            model, _chosen_ctx, _fit.needed_mib, _fit.margin_mib, _fit.free_mib,
                        )
                else:
                    _fit = self.can_fit(model, num_ctx, safety_margin_mib=_chosen_margin,
                                        exclude_slot_id=slot.slot_id,
                                        extra_needed_mib=_moe_cache_used)
                    if _fit.ok:
                        logger.warning(
                            "[PRE-FLIGHT-REDUCED-MARGIN] %s @ctx=%d does not fit with full margin "
                            "(%dMiB free < %dMiB needed) — loading with reduced margin %dMiB (VRAM tight)",
                            model, num_ctx, int(_fit.free_mib), int(_fit.needed_mib), _chosen_margin,
                        )
                        _downgraded = True
        if not _downgraded:
            # MODEL-SUGGEST (2026-09-01): when nothing fits at any ctx, name
            # fitting alternatives (verified via can_fit, availability-checked)
            # so the user knows what to pick on the Agent tab instead of a
            # generic "ctx senken" hint.
            _cands: list[str] = []
            try:
                from .llama_vram_table import _VRAM_TABLE as _VRAM_TBL
                _avail_models = set(list_available_models() or [])
                _ub_cands = int(_live_cfg("LLAMA_UBATCH", getattr(_llama_cfg, "LLAMA_UBATCH", 256), 256) or 256)
                _cand_margin = ubatch_extra_mib(_ub_cands) + int(VRAM_PRE_FLIGHT_MARGIN_MIB)
                _cand_free_mib = float(_fit.free_mib or 0.0)
                _cand_is_cpu = (_live_cfg("GPU_BACKEND", GPU_BACKEND, _INIT_GPU_BACKEND) == "cpu")
                for _sm, _gb in sorted(_VRAM_TBL.items(), key=lambda kv: kv[1]):
                    _base = _sm.split(":")[0].lower()
                    if _sm.lower() == _strip_alias(model).lower():
                        continue
                    if _base in _OLLAMA_ONLY_BASES:
                        continue
                    if _avail_models and _sm not in _avail_models:
                        continue
                    try:
                        if _cand_is_cpu or (vram_of_moe(_sm, 4096) * 1024 + _cand_margin) <= _cand_free_mib:
                            _cands.append(_sm)
                    except (OSError, RuntimeError, ValueError, TypeError, KeyError,
                            AttributeError, IndexError) as _e:
                        logger.debug("[CTY-FLOOR] candidate fit probe skipped: %s", _e)
            except (OSError, RuntimeError, ValueError, TypeError, KeyError,
                    AttributeError, IndexError) as _e:
                logger.debug("[CTY-FLOOR] floor-candidate walk skipped: %s", _e)
            # Spread the suggestions (smallest / mid / largest that fit)
            # instead of only the tiniest models.
            if len(_cands) <= 3:
                _sugg = _cands
            else:
                _sugg = [_cands[0], _cands[len(_cands) // 2], _cands[-1]]
            _sugg_txt = ", ".join(_sugg) if _sugg else "pick a smaller model in the agent tab"
            # MAX-CTX HINT (2026-09-07): compute the largest context that
            # still fits at the currently free VRAM with reduced margin
            # (MoE: KV overhead nearly linear) — gives the user a concrete
            # value for the agent tab instead of just "VRAM too low".
            _max_fit_ctx = 0
            try:
                _fb_free = float(_fit.free_mib or 0)
                for _cand_c in (32768, 28672, 24576, 20480, 16384, 14336, 12288, 10240, 8192):
                    _cand_gb = (
                        vram_of_moe(_strip_alias(model), _cand_c, n_cpu_moe=_active_moe_count)
                        if _active_moe_count is not None
                        else vram_of_moe(_strip_alias(model), _cand_c)
                    )
                    if _cand_c < num_ctx and (
                        _cand_gb * 1024 + _ctx_extra_mib + VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB
                    ) <= _fb_free:
                        _max_fit_ctx = _cand_c
                        break
            except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError):
                _max_fit_ctx = 0
            # RECLAIM-WAIT (2026-10-03): wait once for dying slot reclaim before blocking.
            _fit, _rw_post = await _try_vram_reclaim_wait(
                self, model, num_ctx, getattr(slot, "slot_id", None), _fit,
                extra_needed_mib=_moe_cache_used, stall_abort_s=10.0,
                require_ext=True, ext_est=_ext_est,
            )
            if _rw_post:
                if not _fit.ok and _draft_save_mib > 0.0:
                    _fit, _moe_cache_used, _draft_dropped = _try_drop_external_drafter(
                        self, slot, cmd, model, num_ctx, _fit,
                        _moe_cache_used, _draft_save_mib,
                    )
                    if _draft_dropped:
                        _draft_save_mib = 0.0
                        _new_lm = await _refresh_load_mode_on_draft_drop(
                            cmd, model, load_mode_cfg,
                        )
                        if _new_lm:
                            _load_mode = _new_lm
                logger.info(
                    "[PRE-FLIGHT] VRAM reclaimed after wait - refit %s @ctx=%d: %s",
                    model, num_ctx, "OK" if _fit.ok else "BLOCK",
                )
            if not _fit.ok and not _llama_cfg.VRAM_PREFLIGHT_GATE:
                # GATE-DISABLED (2026-10-11, settings vram_preflight_gate):
                # the estimate can be wrong for foreign models - attempt the
                # load anyway; real OOM crashes fall into the generic retry
                # with ctx halving.
                logger.warning(
                    "[PRE-FLIGHT] gate disabled - attempting load of %s @ctx=%d "
                    "although the estimate says it does not fit (needed=%dMiB, free=%dMiB)",
                    model, num_ctx, int(_fit.needed_mib), int(_fit.free_mib))
            if not _fit.ok and _llama_cfg.VRAM_PREFLIGHT_GATE:
                logger.warning(
                    "[PRE-FLIGHT-BLOCK] %s @ctx=%d: external_usage_est=%d MiB "
                    "fixed_cost_dominant=%s needed=%dMiB free=%dMiB (source: %s)",
                    model, num_ctx, _ext_est, _fixed_dominant,
                    int(_fit.needed_mib), int(_fit.free_mib), _fit.source,
                )
                raise VRAMPreFlightError(
                    model=model, num_ctx=num_ctx,
                    needed_mib=_fit.needed_mib, free_mib=_fit.free_mib, source=_fit.source,
                    external_usage_est_mib=_ext_est, fixed_cost_dominant=_fixed_dominant,
                    message=(
                        f"VRAM pre-flight check failed for '{model}' @ ctx={num_ctx}:\n"
                        f"  needed:   {_fit.needed_mib:.0f} MiB + {_fit.margin_mib} MiB safety margin "
                        f"= {_fit.needed_mib + _fit.margin_mib:.0f} MiB\n"
                        f"  free:     {_fit.free_mib:.0f} MiB (source: {_fit.source})\n"
                        f"  external: ~{_ext_est} MiB external usage (estimated)\n"
                        + (
                            f"  → Model base load does not fit even at minimal context "
                            f"with reduced margin ({VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB} MiB).\n"
                            if _fixed_dominant else
                            f"  → Even with reduced safety margin ({VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB} MiB)"
                            f" and small context (≥ {CTX_DOWN_MIN} for coder runs) not loadable — "
                            f"VRAM too low for a meaningful run.\n"
                        )
                        + (f"  → At currently ~{_fit.free_mib:.0f} MiB free, ctx≈{_max_fit_ctx} fits at most "
                           f"(with reduced margin {VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB} MiB) — "
                           f"lower the coder ctx in the agent tab to ≤ {_max_fit_ctx}.\n"
                           if _max_fit_ctx and not _fixed_dominant else "")
                        + f"  → Suggestion: switch models in the agent tab — e.g. {_sugg_txt}.\n"
                        + f"  → Or close other GPU users and try again."
                    ),
                )

    # ── Log file ─────────────────────────────────────────────────────────
    # SLOT-LOG-ROTATION (2026-10-09): timestamped filename - the fixed name
    # was opened "w" on every start, destroying the previous run's server
    # log (the night-run qwen log died exactly this way on restart).
    _log_path = (Path(__file__).parent.parent / "logs" /
                 f"llama_server_{slot.port}_{time.strftime('%Y%m%d-%H%M%S')}.log")

    def _open_slot_log():
        return open(_log_path, "w", encoding="utf-8", errors="replace")

    _log_file = await asyncio.to_thread(_open_slot_log)
    # SLOT-LOG-CLEANUP (2026-10-10): keep the newest 10 dated logs
    # per port (one file per start accumulates). 2026-10-29: older logs
    # are MOVED to logs/archive/ - no deletion without an archive copy.
    try:
        await asyncio.to_thread(_archive_old_slot_logs, _log_path.parent, slot.port)
    except OSError as _cleanup_exc:
        logger.warning("SLOT-LOG-CLEANUP failed: %s", _cleanup_exc)
    _log_file_closed = False
    _entry_slot_gen = getattr(slot, "_lifecycle_gen", None)
    try:
        _header_txt = (
            f"=== llama-server START ===\n"
            f"Modell  : {model}\n"
            f"GGUF    : {gguf_path}\n"
            f"Port    : {slot.port}\n"
            f"ctx     : {num_ctx}\n"
            f"CMD     : {' '.join(cmd)}\n"
            f"========================\n\n"
        )

        def _write_log_header() -> None:
            _log_file.write(_header_txt)
            _log_file.flush()

        await asyncio.to_thread(_write_log_header)

        await self._kill_port(slot.port)

        logger.info(f"Starting llama-server: model={model} port={slot.port} ctx={num_ctx}")
        logger.info(f"GGUF path: {gguf_path}")
        logger.info(f"CMD: {' '.join(cmd)}")

        def _collect_load_diag() -> tuple[float, float]:
            try:
                import os as _os_diag
                from pathlib import Path as _Path_diag
                from backend.gguf_meta import _total_gguf_size_bytes as _tgsb
                _gb = (
                    _tgsb(_Path_diag(gguf_path), _os_diag.path.getsize(gguf_path)) / (1024 ** 3)
                    if gguf_path and _os_diag.path.exists(gguf_path) else -1.0
                )
            except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError):
                _gb = -1.0
            return _gb, _available_ram_gb()

        _gguf_gb, _ram_free_gb = await asyncio.to_thread(_collect_load_diag)
        # 2026-11-01: this logged the HiveMind MLOCK_MODEL setting, which
        # is NOT what the server does — the effective switch is the
        # resolved --load-mode (a profile "mmap+mlock" locks RAM even
        # with llama_mlock=false). Log the effective mode.
        logger.info(
            "[LOAD-DIAG] load_mode=%s settings_mlock=%s ctx=%d gguf=%.1fGB "
            "ram_free=%.1fGB",
            _load_mode, bool(_llama_cfg.MLOCK_MODEL), num_ctx,
            _gguf_gb, _ram_free_gb,
        )

        if (
            _entry_slot_gen is not None
            and getattr(slot, "_lifecycle_gen", _entry_slot_gen) != _entry_slot_gen
        ):
            raise SlotAbortedError(
                f"Model load for '{model}' aborted before process spawn."
            )
        slot._ready_event.clear()

        # ── VULKAN-INIT-SERIALISIERUNG ─────────────────────────────────────────
        logger.info(f"Waiting for GPU-init semaphore for {model} ...")
        _wait_aborted = False
        _spawned_proc = None
        async with self._vulkan_init_sem:
            if (
                _entry_slot_gen is not None
                and getattr(slot, "_lifecycle_gen", _entry_slot_gen) != _entry_slot_gen
            ):
                raise SlotAbortedError(
                    f"Model load for '{model}' aborted while waiting for GPU-init semaphore."
                )
            logger.info(f"GPU-init semaphore acquired for {model}")
            _spawn_env = _build_llama_spawn_env()
            if _spawn_env and "GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM" in _spawn_env:
                logger.info(
                    "Vulkan DEVICE_LOCAL pinning active (GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM=%s)",
                    _spawn_env["GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM"],
                )

            def _spawn_proc():
                _popen_kw: dict = {
                    "stdout": _log_file,
                    "stderr": _log_file,
                    "cwd": str(LLAMA_BIN.parent),  # WIN-FIX: find DLLs (ggml-vulkan.dll etc.) relative to the binary
                    "env": _spawn_env,
                }
                if platform.system() == "Windows":
                    _popen_kw["creationflags"] = _WIN_CNF
                else:
                    _popen_kw["start_new_session"] = True
                proc = subprocess.Popen(cmd, **_popen_kw)
                _log_file.close()
                return proc

            _spawn_task = asyncio.create_task(asyncio.to_thread(_spawn_proc))
            try:
                slot.process = await _spawn_task
            except asyncio.CancelledError:
                def _kill_orphan_spawn(t: asyncio.Task) -> None:
                    if not t.cancelled() and t.exception() is None:
                        _p = t.result()
                        if _p is not None and _p.poll() is None:
                            try:
                                _p.terminate()
                            except OSError:
                                pass
                    try:
                        _log_file.close()
                    except OSError:
                        pass
                _spawn_task.add_done_callback(_kill_orphan_spawn)
                raise
            _log_file_closed = True
            _spawned_proc = slot.process
            _spawned_gen = getattr(slot, "_lifecycle_gen", None)
            slot.model      = model
            slot.loaded_at  = time.time()
            # VISION-TRUTH (2026-10-01): True only when the projector is
            # actually attached (covers vision_mmproj_always text loads, never
            # marks text-only models as vision slots).
            slot._vision    = (_mmproj_resolved is not None) if _needs_mmproj(model, vision=True) else False
            slot._num_ctx   = num_ctx
            slot._n_parallel = n_parallel
            slot._jinja      = "--jinja" in cmd
            _r_flag_val = None
            for _ci in range(len(cmd) - 1, -1, -1):
                _tok = str(cmd[_ci]).strip()
                if _tok == "--reasoning" and _ci + 1 < len(cmd):
                    _rv = str(cmd[_ci + 1]).strip().lower()
                elif _tok.startswith("--reasoning="):
                    _rv = _tok.split("=", 1)[1].strip().lower()
                else:
                    continue
                if _rv in ("on", "true", "1", "auto"):
                    _r_flag_val = True
                elif _rv in ("off", "false", "0"):
                    _r_flag_val = False
                break
            for _ci in range(len(cmd) - 1, -1, -1):
                _tok = str(cmd[_ci]).strip()
                if _tok == "--reasoning-budget" and _ci + 1 < len(cmd):
                    if str(cmd[_ci + 1]).strip() == "0":
                        _r_flag_val = False
                    break
                if _tok.startswith("--reasoning-budget="):
                    if _tok.split("=", 1)[1].strip() == "0":
                        _r_flag_val = False
                    break
            slot._reasoning_on = _r_flag_val

            _wait_done = False
            try:
                ready = await slot.wait_ready(
                    timeout=LLAMA_STARTUP_READY_TIMEOUT_SECONDS,
                    http_client=self._get_shared_http_client(),
                    expected_process=_spawned_proc,
                    lifecycle_gen=_spawned_gen,
                )
                _wait_aborted = (
                    (_spawned_gen is not None and getattr(slot, "_lifecycle_gen", _spawned_gen) != _spawned_gen)
                    or slot.process is not _spawned_proc
                )

                # AMD-VULKAN-COMMIT-FIX:
                if (
                    ready
                    and not _wait_aborted
                    and _live_cfg("GPU_BACKEND", GPU_BACKEND, _INIT_GPU_BACKEND) == "vulkan"
                ):
                    _peers_active = [
                        s for s in self._slots
                        if s.slot_id != slot.slot_id and (s.is_running or s._loading)
                    ]
                    # B1 (queue-aware): sleep only when a successor exists —
                    # another ensure_loaded entered behind this lock (seq bump)
                    # or a prefetch is queued; unknown seq keeps always-wait.
                    # The AMD collision retry (exit=-1) remains the safety net.
                    _entry_seq = getattr(slot, "_entry_load_seq", None)
                    _successor_pending = (
                        bool(getattr(self, "_pending_prefetch", []))
                        or _entry_seq is None
                        or self._load_seq != _entry_seq
                    )
                    if _peers_active and _successor_pending:
                        # Formula: ctx=4096 → 2.0s | ctx=8192 → 4.0s | ctx=12800 → 6.0s (cap)
                        _vk_commit_s = round(min(6.0, max(2.0, 2.0 * (num_ctx / 4096))), 1)
                        logger.info(
                            f"AMD Vulkan commit wait: {model} loaded, waiting {_vk_commit_s}s "
                            f"for VRAM visibility for the next slot "
                            f"(ctx={num_ctx}, {len(_peers_active)} other slot(s) active)"
                        )
                        await asyncio.sleep(_vk_commit_s)
                _wait_done = True
            finally:
                if not _wait_done and (
                    (_spawned_gen is None or getattr(slot, "_lifecycle_gen", _spawned_gen) == _spawned_gen)
                    and slot.process is _spawned_proc
                ):
                    await _kill_slot_async(slot)
        if _wait_aborted:
            if (
                _spawned_proc is not None
                and _spawned_proc.poll() is None
                and slot.process is not _spawned_proc
            ):
                try:
                    _spawned_proc.terminate()
                except OSError:
                    pass
            raise SlotAbortedError(
                f"Model load for '{model}' aborted (slot killed or purged)."
            )
        if not ready:
            slot._loading = False
            _exit = slot.process.poll() if slot.process else -1
            _log_content = (
                await asyncio.to_thread(_log_path.read_text, encoding="utf-8", errors="replace")
            )[-8000:]
            await _kill_slot_async(slot)
            if _exit is not None:
                # ── Specific error diagnosis ────────────────────────────
                if "key not found in model: qwen3vl.rope" in _log_content:
                    _extra = (
                        "\n\n→ qwen3-vl Ollama GGUF incompatible with the current binary:\n"
                        "  The key 'qwen3vl.rope.dimension_sections' is missing from the Ollama blob.\n"
                        "  Fix A: download the Unsloth GGUF and register it in models.json:\n"
                        "    (place the GGUF in the configured models folder,\n"
                        "     e.g. Qwen3-VL-2B-Instruct-Q4_K_M.gguf)\n"
                        "  Fix B: newer binary (b8300+) from\n"
                        "  https://github.com/ggerganov/llama.cpp/releases"
                    )
                elif "rope.dimension_sections has wrong array length" in _log_content:
                    _build_hint = (
                        f" (binary: b{type(self)._binary_build_number})"
                        if type(self)._binary_build_number
                        else ""
                    )
                    _extra = (
                        f"\n\n→ GGUF FORMAT INCOMPATIBLE: the Ollama blob for this model\n"
                        f"  uses rope.dimension_sections with 3 elements, but llama.cpp{_build_hint}\n"
                        f"  expects 4 elements (qwen3.5 VL blob vs. text-only GGUF).\n"
                        f"  Cause: models.json override path doesn't exist → fallback to the broken Ollama blob.\n"
                        f"  Fix A: download a compatible Unsloth UD-GGUF ({'setup_models.bat' if os.name == 'nt' else './setup_models.sh'})\n"
                        f"    or: python -c \"from huggingface_hub import snapshot_download; "
                        f"snapshot_download('unsloth/Qwen3.5-2B-GGUF', "
                        f"local_dir=r'<models-dir>', "
                        f"allow_patterns=['*UD-Q4_K_XL*'])\"\n"
                        f"  Fix B: check models.json — the path must point to a GGUF in the\n"
                        f"    configured models folder,\n"
                        f"    NOT to .ollama/models/blobs/ (that's the broken VL blob).\n"
                        f"  Fix C: use a different model (e.g. granite4:3b instead of qwen3.5:2b)."
                    )
                elif "cannot open model file" in _log_content or "failed to open" in _log_content.lower():
                    _extra = (
                        "\n\n→ GGUF FILE NOT FOUND: check whether the file still exists.\n"
                        "  Fix: run hive_functions/scan_models.py again → models.json gets updated."
                    )
                elif "exceed_context_size" in _log_content or "exceeds the available context size" in _log_content:
                    _extra = (
                        "\n\n→ CONTEXT TOO SMALL: the model was started with a too small --ctx-size.\n"
                        "  For vision models processing images: ctx at least 8192.\n"
                        "  Fix: num_ctx_config.py → raise the value for this model."
                    )
                elif "CUDA error" in _log_content or "Vulkan error" in _log_content:
                    _extra = (
                        "\n\n→ GPU ERROR: driver problem or VRAM overflow.\n"
                        "  Check whether another process occupies the VRAM (GPU-Z or task manager)."
                    )
                elif (
                    "load_tensors" in _log_content
                    and _exit == -1
                    and not any(e in _log_content for e in ("Vulkan error", "CUDA error", "rope.dimension"))
                    and _model_base in ("qwen3.5", "qwen3-vl", "qwen3")
                ):
                    # SSM/Mamba architecture (qwen3.5) crashes on Vulkan during tensor upload
                    _build_hint = (
                        f" (current: build {type(self)._binary_build_number})"
                        if type(self)._binary_build_number
                        else ""
                    )
                    _extra = (
                        f"\n\n→ VULKAN SSM CRASH: {model} uses Mamba-SSM layers that are only stable on "
                        f"Vulkan from llama.cpp b8300+{_build_hint}.\n"
                        f"  Fix A (recommended): download a newer binary:\n"
                        f"    https://github.com/ggerganov/llama.cpp/releases\n"
                        f"    File: llama-b8300+-bin-win-vulkan-x64.zip\n"
                        f"    → Then update llama_config.py → LLAMA_BIN\n"
                        f"  Fix B: CPU fallback (slower, but stable):\n"
                        f"    llama_config.py → GPU_LAYERS = 0"
                    )
                else:
                    _extra = ""
                _msg = (
                    f"llama-server for '{model}' crashed (exit={_exit}).\n"
                    f"Log ({_log_path}):\n{_log_content}"
                    f"{_extra}\n\n"
                    f"Common causes:\n"
                    f"  1. Binary version incompatible with the GGUF (e.g. new qwen3.5 → b8300+ needed)\n"
                    f"  2. GGUF file damaged, moved, or wrong format\n"
                    f"  3. Port {slot.port} already in use ({'taskkill /F /IM llama-server.exe' if os.name == 'nt' else 'pkill -9 llama-server'})\n"
                    f"  4. Insufficient VRAM/RAM (vision models + image: at least 8192 ctx)"
                )
            else:
                _msg = (
                    f"llama-server for '{model}' timeout ({int(LLAMA_STARTUP_READY_TIMEOUT_SECONDS)}s, process still running).\n"
                    f"Log ({_log_path}):\n{_log_content}"
                )
            raise RuntimeError(_msg)

        # VRAM-HEADROOM (2026-10-27, live): a load that only just fits is
        # the slow case - the driver pages VRAM once the KV cache grows, and
        # decode drops by an order of magnitude an hour into the run. The
        # pre-flight estimate cannot see compute buffers or the desktop, so
        # measure the real headroom after the server is up.
        slot.last_warning = ""
        try:
            from .llama_vram_table import get_live_gpu_free_mib as _free_mib
            _head = await asyncio.to_thread(_free_mib)
            if _head is not None and _head < 700:
                logger.warning(
                    "[VRAM-TIGHT] %s @ctx=%s leaves only %d MiB free after load "
                    "(< 700). Decode will slow down as the context fills; "
                    "lower duo_coder_ctx_agentic or the preset ctx.",
                    model, slot._num_ctx, int(_head))
                slot.last_warning = (
                    f"tight VRAM: {int(_head)} MiB free after load - expect "
                    f"slow decode as the context fills")
        except (ImportError, OSError, AttributeError, TypeError) as _hx:
            logger.debug("[VRAM-TIGHT] headroom check skipped: %s", _hx)
        # SWA-FIX: populate swa_window from /props for fresh loads BEFORE
        # signaling _ready_event so waiters see true vision_active/swa_window.
        _props_timeout = httpx.Timeout(connect=2.0, read=10.0, write=2.0, pool=2.0)
        try:
            _shared_c = (
                self._get_shared_http_client()
                if hasattr(self, "_get_shared_http_client")
                else None
            )
            if _shared_c is not None and not getattr(_shared_c, "is_closed", False):
                _p = (
                    await _shared_c.get(
                        f"http://127.0.0.1:{slot.port}/props",
                        timeout=_props_timeout,
                    )
                ).json()
            else:
                async with httpx.AsyncClient(timeout=_props_timeout) as _c:
                    _p = (await _c.get(f"http://127.0.0.1:{slot.port}/props")).json()
            _attn = _p.get("attention", {})
            slot.swa_window = int(
                _attn.get("sliding_window_size") or
                _attn.get("sliding_window") or
                _attn.get("rope_sliding_window") or 0
            )
            # VISION TRUTH (2026-10-04 review): /props.modalities.vision
            # reports what the server ACTUALLY runs with - the requested
            # vision flag can silently drop (e.g. mmproj missing on
            # reload). Stored separately from the requested slot._vision
            # so the duo gate can compare plan vs reality.
            slot.vision_active = bool((_p.get("modalities") or {}).get("vision"))
            slot.audio_active = bool((_p.get("modalities") or {}).get("audio"))
        except (OSError, RuntimeError, ValueError, TypeError, KeyError,
                AttributeError, IndexError, httpx.HTTPError):
            slot.swa_window = 0
        if (
            _entry_slot_gen is not None
            and getattr(slot, "_lifecycle_gen", _entry_slot_gen) != _entry_slot_gen
        ):
            raise SlotAbortedError(
                f"Model load for '{model}' aborted (slot killed or purged)."
            )
        slot._loading = False
        slot._ready_event.set()
        logger.info(f"Slot {slot.slot_id}: {model} ready on port {slot.port}")
        try:
            from utils.mem_watch import log_snapshot as _mem_snap
            await asyncio.to_thread(_mem_snap, f"load:{model}")
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, IndexError, ImportError) as _mem_err:
            logger.debug("[MEM-WATCH] load snapshot failed: %s", _mem_err)
    finally:
        if (
            _entry_slot_gen is None
            or getattr(slot, "_lifecycle_gen", _entry_slot_gen) == _entry_slot_gen
        ):
            slot._loading = False
        if not _log_file_closed:
            try:
                _log_file.close()
            except (OSError, RuntimeError, ValueError, TypeError, KeyError,
                    AttributeError, IndexError) as _e:
                logger.debug("[LOG] log-file close failed: %s", _e)