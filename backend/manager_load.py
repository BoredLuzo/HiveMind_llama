# -*- coding: utf-8 -*-
"""LlamaLoadMixin — Methoden aus LlamaServerManager extrahiert (M3c)."""
from __future__ import annotations

import os
import platform

from . import llama_config as _llama_cfg
from .llama_config import (
    LLAMA_BIN, BASE_PORT, MAX_SLOTS,
    KV_CACHE_TYPE, GPU_LAYERS, CONTEXT_SIZE_DEFAULT,
    DEFAULT_IDLE_TIMEOUT_SECONDS, VULKAN_DEVICE, GPU_BACKEND,
    BINARY_MIN_BUILD, MODELS_DIR,
    NO_MMAP_MIN_BUILD,
    MOE_CPU_EXPERTS, _MOE_EXPERT_COUNTS,
    dense_kv_cache_type,
    moe_kv_cache_types, llama_gpu_layers_auto, resolve_gpu_layers,
    ubatch_extra_mib, resolve_model_ubatch,
    CACHE_REUSE, CACHE_RAM_MIB, CTX_CHECKPOINTS, LLAMA_UBATCH, VRAM_PREFLIGHT_GATE,
    MTP_SPEC_TYPE, MTP_DRAFT_N_MAX, MTP_DRAFT_N_MIN, MTP_DRAFT_P_MIN,
    DSPARK_SPEC_TYPE, DSPARK_DRAFT_N_MAX, DSPARK_DRAFT_N_MIN, DSPARK_MIN_BUILD,
    _MTP_MODELS,
    _GPU_LAYERS_TABLE,
)
from .llama_manager_utils import (
    CanFitResult, _WIN_CNF, VRAM_BUDGET_GB,
    LLAMA_STARTUP_READY_TIMEOUT_SECONDS,
    _OLLAMA_ONLY_BASES, _MMPROJ_REQUIRED_BASES, _VISION_CAPABLE_BASES,
    needs_vision_reload, pick_mmproj_fallback,
    _VRAM_BASE_OVERHEAD_GB, _VRAM_PRE_FLIGHT_GRACE_S,
    VRAM_PRE_FLIGHT_MARGIN_MIB, VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB,
    CTX_DOWN_MIN, resolve_ctx_fit,
    SlotAbortedError, VRAMPreFlightError, _available_ram_gb, _kill_slot_async,
    _needs_mmproj, _gguf_path_to_model_name,
    _probe_binary_build,
    _probe_backend_devices, _probe_backend_dlls,
    _prefetch_key, _tcp_alive, _kill_port_sync, _nm,
)
from .llama_slots import ModelSlot
from .manager_process import _slot_in_flight
from .llama_start_phases import (
    _find_external_drafter_path,
    _phase_capabilities, _phase_claim, _phase_flags, _phase_moe,
    _phase_model_flags, _phase_preflight_and_spawn,
)
from typing import TYPE_CHECKING, Optional
from pathlib import Path
from .llama_vram_table import vram_of as _vram_of, vram_of_with_ctx as _vram_of_ctx, vram_of_moe, moe_cfg_for, slot_effective_vram_gb, VRAM_OVERFLOW_MODELS, _MOE_TABLE, get_live_gpu_free_mib, wait_for_vram_reclaim, TOTAL_VRAM_MIB
from .llama_models import resolve_model_path, list_available_models, resolve_mmproj_path, _strip_alias
import asyncio
import contextlib
import httpx
import logging
import subprocess
import time
logger = logging.getLogger("llama_manager")

# ── Load-path family sets (module level so tests can pin them) ─────────────
# --jinja fallback when the registry JSON sets no explicit "jinja" key.
_JINJA_BASES = {"qwen3.5", "qwen3-vl", "qwen3", "qwen3.6", "qwen3.8", "omnicoder", "hermes3.6", "lfm2.5", "lfm3", "lfm3-omni", "minicpm-v", "minicpm-v-4.7", "twil", "air"}
# Server <think>-Inhalte in reasoning_content → split_thinking +
# thinking_budget greifen. Fallback when the registry sets no "reasoning".
# NOTE: "lfm2.5" stays OUT on purpose — the small LFM models are
# non-thinking; the 24B opts in per-model via registry reasoning:"on".
_REASONING_ON_BASES = {"qwen3.6", "hermes3.6", "hermes", "minicpm-v", "minicpm-v-4.7",
                         # Spark-X2.x: the chat template enables thinking by default
                         # (model card); per-request off via enable_thinking.
                         "spark-x2.6", "spark-x2.5",
                         "twil", "air"}


def _wants_jinja(model: str, model_base: str) -> bool:
    """Resolve whether llama-server should receive --jinja (profile > base table > GGUF template)."""
    try:
        from model_configs.models_registry import is_jinja as _reg_is_jinja
        _rj = _reg_is_jinja(model)
        if _rj is not None:
            return bool(_rj)
    except (ImportError, AttributeError, TypeError, ValueError) as _e:
        logger.debug("_wants_jinja registry skipped for %s: %s", model, _e)
    if model_base in _JINJA_BASES:
        return True
    try:
        from backend.gguf_meta import read_gguf_metadata as _read_gguf_meta
        return bool(_read_gguf_meta(model).get("has_chat_template"))
    except (ImportError, OSError, ValueError, TypeError) as _e:
        logger.debug("_wants_jinja gguf_meta skipped for %s: %s", model, _e)
        return False


def _get_reasoning_override(mgr: object, model: str) -> bool | None:
    """Return explicit True/False --reasoning override for model, or None if unset."""
    _norm_m = _nm(model)
    _inst_ro = getattr(mgr, "__dict__", {}).get("_reasoning_override")
    _cls_ro = getattr(type(mgr), "_reasoning_override", None)
    for _ro in (_inst_ro, _cls_ro):
        if isinstance(_ro, dict):
            if model in _ro and _ro[model] is not None:
                return bool(_ro[model])
            for _rk, _rv in _ro.items():
                if _rv is not None and _nm(_rk) == _norm_m:
                    return bool(_rv)
    return None


def _wants_reasoning_on(mgr: object, model: str) -> bool:
    """Return True when the user/run explicitly requested --reasoning on for model."""
    return _get_reasoning_override(mgr, model) is True


def set_reasoning_override(mgr: object, model: str, enabled: bool) -> None:
    """Merge a per-model --reasoning override into mgr._reasoning_override without clobbering others."""
    if not model:
        return
    _cur = getattr(mgr, "__dict__", {}).get("_reasoning_override")
    _d = dict(_cur) if isinstance(_cur, dict) else {}
    _norm_m = _nm(model)
    for _k in [k for k in _d if _nm(k) == _norm_m and k != model]:
        _d.pop(_k, None)
    _d[model] = bool(enabled)
    setattr(mgr, "_reasoning_override", _d)


def clear_reasoning_override(mgr: object, model: str) -> None:
    """Remove any consumed per-model --reasoning override for model."""
    if not model:
        return
    _norm_m = _nm(model)
    _inst_ro = getattr(mgr, "__dict__", {}).get("_reasoning_override")
    if isinstance(_inst_ro, dict):
        for _k in [k for k in _inst_ro if k == model or _nm(k) == _norm_m]:
            _inst_ro.pop(_k, None)
        if not _inst_ro:
            setattr(mgr, "_reasoning_override", None)
    _cls_ro = getattr(type(mgr), "_reasoning_override", None)
    if isinstance(_cls_ro, dict):
        for _k in [k for k in _cls_ro if k == model or _nm(k) == _norm_m]:
            _cls_ro.pop(_k, None)
        if not _cls_ro:
            try:
                setattr(type(mgr), "_reasoning_override", None)
            except (AttributeError, TypeError):
                pass


def _omit_mmproj_for(model: str, vision: bool = False) -> bool:
    """TEST SWITCH (2026-10-04): HIVEMIND_TEST_OMIT_MMPROJ omits
    --mmproj at server start so ONLY the post-load /props vision gate can
    catch a dropped projector (renaming the file would fire the older
    attach-time file check instead - the wrong layer). Value = model
    substring ("9b-ud") or "*" for all; unset/empty does NOTHING. Pure and
    pinned by tests/test_vision_gate.py."""
    import os as _os_mmp
    _omit_mmp = _os_mmp.environ.get("HIVEMIND_TEST_OMIT_MMPROJ", "").strip()
    if not _omit_mmp or not _needs_mmproj(model, vision=vision):
        return False
    _hit = _omit_mmp == "*" or _omit_mmp.lower() in str(model or "").lower()
    if _hit:
        logger.warning("[TEST] HIVEMIND_TEST_OMIT_MMPROJ=%r matches '%s' - intentionally "
                       "starting WITHOUT the projector (vision gate negative test)",
                       _omit_mmp, model)
    return _hit


def _pre_flight_evict_candidates(slots, exclude_slot) -> list:
    """Slots the pre-flight MAY sacrifice, LRU-first - pure, so the guard rules
    are testable without spawning a server.

    IN-USE GUARD (2026-10-17, live): a pinned slot is untouchable, and so is a
    slot with an in-flight round even when its pin is already gone. Live run
    17:57:36: the coder's run had torn down (pin released) while its last coder
    POST was still in flight; the pre-flight killed that very slot to load a
    35B model for another role and the round died with ConnectError. A refused
    load with a clear message is the correct outcome there, not a dead round.
    """
    _cands = [
        s for s in slots
        if s is not exclude_slot and s.is_running and _slot_evictable(s)
    ]
    return sorted(_cands, key=lambda s: float(getattr(s, "last_used", 0.0) or 0.0))


def _slot_evictable(slot) -> bool:
    """True when the pre-flight/LRU path may kill this slot. Uses
    LlamaSlot.evictable when available; test doubles without it fall back to
    the same three rules (not pinned, not loading, no round in flight)."""
    _ev = getattr(slot, "evictable", None)
    if _ev is not None:
        return bool(_ev)
    return (not getattr(slot, "pinned", False)
            and not getattr(slot, "_loading", False)
            and int(getattr(slot, "in_flight", 0) or 0) == 0)



def _probe_all(llama_bin: str) -> tuple[int, bool, bool, bool, bool, bool]:
    """Einmalige Probe: Build-Nummer + Flag-Tests aus einem --help-Aufruf."""
    import re as _re3
    build_num = 0
    device_ok = False
    kv_ok     = False
    moe_ok    = False
    load_mode_ok = False
    dspark_ok = False
    for flag in ["--version", "-v"]:
        try:
            r = subprocess.run(
                [llama_bin, flag],
                capture_output=True, text=True, timeout=10,
                encoding="utf-8", errors="replace",
                creationflags=_WIN_CNF,
            )
            text = (r.stdout or "") + (r.stderr or "")
            for pat in [r'build[:\s]+(\d{4,})', r'\bb(\d{4,})\b']:
                m = _re3.search(pat, text, _re3.IGNORECASE)
                if m:
                    build_num = int(m.group(1))
                    break
            if build_num > 0:
                break
        except Exception:
            continue
    try:
        r = subprocess.run(
            [llama_bin, "--help"],
            capture_output=True, text=True, timeout=10,
            encoding="utf-8", errors="replace",
            creationflags=_WIN_CNF,
        )
        help_text = (r.stdout or "") + (r.stderr or "")
        if build_num == 0:
            for pat in [r'build[:\s]+(\d{4,})', r'\bb(\d{4,})\b']:
                m = _re3.search(pat, help_text, _re3.IGNORECASE)
                if m:
                    build_num = int(m.group(1))
                    break
        device_ok = "--device" in help_text.lower()
        kv_ok     = ("cache-type-k" in help_text.lower()
                     or "cache_type_k" in help_text.lower())
        moe_ok    = "n-cpu-moe" in help_text.lower()
        load_mode_ok = "load-mode" in help_text.lower()
        dspark_ok = "draft-dspark" in help_text.lower()
    except Exception:
        pass
    if build_num == 0:
        import os as _os
        _fname = _os.path.basename(llama_bin)
        _fm = _re3.search(r'b(\d{4,})', _fname, _re3.IGNORECASE)
        if _fm:
            build_num = int(_fm.group(1))
    if build_num >= 8278:
        device_ok = True
        kv_ok     = True
        moe_ok    = True
    if build_num >= DSPARK_MIN_BUILD:
        dspark_ok = True
    return build_num, device_ok, kv_ok, moe_ok, load_mode_ok, dspark_ok


# PREFLIGHT-ONE (2026-10-28): the RAM/process guards live in
# backend/llama_preflight.py - shared by the loader and all bench scripts.
# LAZY-IMPORT (2026-10-28): the guards are re-exported lazily inside the
# functions - a top-level import is a circular import (llama_preflight
# reaches backend.llama_models, which reaches this module).

_LOAD_MODES = ("none", "mmap", "mlock", "mmap+mlock", "dio")

# LARGE-MOE MLOCK SKIP (35B lever 1, 2026-11-12): above this GGUF size a MoE
# model streams its experts from RAM, and a forced --load-mode mmap+mlock
# measures up to 4.7x slower decode than "none" (llama-bench tg128 on the
# 35B-A3B: 2.92 t/s mmap+mlock vs 13.77 t/s none) — the locked expert pages
# page in from NVMe under RAM pressure. Small models keep the mlock intent.
LARGE_MOE_MLOCK_SKIP_GB = 12.0

# Mid-sized MoEs (<= LARGE_MOE_MLOCK_SKIP_GB, e.g. Inkling-2-Mini ~10.9 GB)
# keep ~4.8 GB in VRAM and ~6 GB in RAM; requiring the full 8 GB 35B headroom
# silently downgraded profile load_mode="none" to "mmap" on 32 GB Windows boxes.
_MOE_PROFILE_NONE_HEADROOM_GB = 4.5


def _mlock_skip_large_moe_enabled() -> bool:
    """Setting `llama_mlock_skip_large_moe` (default True). Read live so a
    settings save applies to the next load without a restart."""
    try:
        from settings import load_settings as _ls
        return bool(_ls().get("llama_mlock_skip_large_moe", True))
    except (ImportError, AttributeError, TypeError, ValueError):
        return True


def _moe_ubatch_setting() -> int:
    """Setting `duo_ubatch_moe` (default 0): >0 forces the ubatch for MoE
    models, <0 vetoes any profile-driven raise, 0 = profile decides. Read
    live so a settings save applies to the next load."""
    try:
        from settings import load_settings as _ls
        return int(_ls().get("duo_ubatch_moe", 0) or 0)
    except (ImportError, AttributeError, TypeError, ValueError):
        return 0


def is_large_moe_gguf(model: str, min_gb: float = LARGE_MOE_MLOCK_SKIP_GB) -> bool:
    """True for MoE models whose GGUF is larger than `min_gb` (pure apart
    from the size probe; unit-tested).

    FAIL-CLOSED TO THE OLD BEHAVIOR: an unresolvable GGUF size (0.0) or an
    unreadable registry counts as NOT large — the mlock intent then applies
    exactly as before instead of silently changing unknown models.
    """
    try:
        from .llama_config import is_moe_model as _moe_probe
        if not _moe_probe(model):
            return False
    except (ImportError, AttributeError, TypeError, ValueError):
        return False
    try:
        _size = _gguf_size_gb(model)
    except (OSError, ValueError):
        return False
    return _size > float(min_gb) > 0


def _free_ram_gb() -> float:
    from backend.llama_preflight import free_ram_gb as _impl
    return _impl()


def _gguf_size_gb(model: str) -> float:
    from backend.llama_preflight import gguf_size_gb as _impl
    return _impl(model)


def _ram_guard_blocks(
    model: str,
    free_ram_gb: float,
    headroom_gb: float | None = None,
) -> bool:
    """True when a none load must be rejected: free RAM unknown, or below
    GGUF size + headroom (default 8 GB). RATIONALE (live 2026-10-28): a none
    load commits the FULL model as private memory; three stacked hermes commits
    (engine slot + two bench processes) pushed the commit to 56 GB on a
    32 GB machine - SSD at 100 %, system frozen."""
    from backend.llama_preflight import ram_guard_blocks as _impl
    if headroom_gb is not None:
        return _impl(model, free_ram_gb, headroom_gb=headroom_gb)
    return _impl(model, free_ram_gb)


_BIN_HELP_CACHE: dict[str, str] = {}


async def _binary_help(bin_path=None) -> str:
    """Cached `llama-server --help` text (one subprocess per binary path).

    FLAG-PROBING (2026-10-30): a flag the binary does not know aborts the
    load. `--spec-draft-p-min` exists from b12001 on, b11889 would refuse it,
    so capability is read from the help text instead of assumed.
    ASYNC (2026-10-31, audit): the probe used to block the event loop up to
    30 s on the first MTP load, and a failed probe was cached forever (the
    flag then stayed omitted for the process lifetime). Runs in a thread;
    empty results are not cached.
    """
    key = str(bin_path or LLAMA_BIN)
    if key in _BIN_HELP_CACHE:
        return _BIN_HELP_CACHE[key]
    try:
        _proc = await asyncio.to_thread(
            subprocess.run, [key, "--help"], capture_output=True, text=True,
            timeout=30, encoding="utf-8", errors="replace")
        _txt = _proc.stdout or ""
    except (OSError, subprocess.SubprocessError):
        _txt = ""
    if _txt:
        _BIN_HELP_CACHE[key] = _txt
    return _txt


async def _help_supports(flag: str) -> bool:
    """True when the loaded binary lists `flag` in its help."""
    return bool(flag) and flag in await _binary_help()


def _archive_old_slot_logs(log_dir, port: int, keep: int = 10) -> None:
    """Move slot logs beyond the newest `keep` per port into log_dir/archive.

    RULE (Bench-Phase-A, 2026-10-29): no log file is ever deleted before an
    archive copy exists - the archive itself is only pruned by hand.
    Unit-tested in tests/test_log_archive.py.
    """
    archive_dir = Path(log_dir) / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    old_logs = sorted(Path(log_dir).glob(f"llama_server_{port}_*.log"))
    if keep:
        old_logs = old_logs[:-keep]
    for stale in old_logs:
        import shutil as _shutil
        dest = archive_dir / stale.name
        if dest.exists():
            # COLLISION RULE (Phase-A-Rest P10, 2026-10-29): an archive
            # entry is NEVER overwritten - the incoming file gets a numeric
            # suffix so both copies survive.
            n = 1
            while (archive_dir / f"{stale.stem}_{n}{stale.suffix}").exists():
                n += 1
            dest = archive_dir / f"{stale.stem}_{n}{stale.suffix}"
        _shutil.move(str(stale), str(dest))


def _resolve_load_mode(model: str, *, spec_planned: bool, mlock_now: bool,
                       profile_lm: str, free_ram_gb: float,
                       large_moe: bool = False,
                       moe_cpu_offload: bool = False) -> str:
    """The one load-mode decision (pure; unit-tested in
    tests/test_load_mode_ram_guard.py).

    Order:
    - Large-MoE (>= LARGE_MOE_MLOCK_SKIP_GB) with speculation: plain mmap avoids
      both locking 14-17 GiB in RAM (40+ GB commit) and load-mode none (13+ GiB
      shared-VRAM mapping). Explicit profile "mmap+mlock" still wins.
    - Explicit profile "none" on MoE CPU-offload models beats global mlock when
      speculation is off and RAM guard allows it.
    - Non-large-MoE with speculation or mlock intent keeps mmap+mlock.
    - Valid profile override > RAM guard (mmap vs none).
    """
    profile = profile_lm if profile_lm in _LOAD_MODES else ""
    if spec_planned and large_moe:
        return profile if profile == "mmap+mlock" else "mmap"
    if (not spec_planned and moe_cpu_offload and profile == "none"):
        _blocked = (
            _ram_guard_blocks(model, free_ram_gb)
            if large_moe
            else _ram_guard_blocks(
                model, free_ram_gb, headroom_gb=_MOE_PROFILE_NONE_HEADROOM_GB,
            )
        )
        return "mmap" if _blocked else "none"
    if spec_planned or (mlock_now and not large_moe):
        return "mmap+mlock"
    if profile and not (profile == "none"
                        and _ram_guard_blocks(model, free_ram_gb)):
        return profile
    if _ram_guard_blocks(model, free_ram_gb):
        return "mmap"
    return "none"


# CHAT-TEMPLATE-ONE (2026-10-30, audit S2): the template resolution lived
# twice in _start_process — a registry `if` plus a copy-paste hermes3.6 `if`
# that ALSO appended --chat-template-file. A hermes3.6 model with a registry
# template (the shipped APEX-Mini profile sets "chat_template") got the flag
# TWICE and llama-server's last-wins rule let the sharp fallback file beat
# the profile. One helper now: a registry template always wins and is never
# stacked; only without one does the sharp -> 22.5 -> qwen3.6 fallback chain
# apply, and only for the qwen*/hermes bases.
_TEMPLATE_CHAIN_BASES = ("qwen3.5", "qwen3.6", "qwen3.8", "hermes3.6")


def resolve_chat_template_file(model_base: str, reg_template: str | None) -> Path | None:
    """Resolve the effective external .jinja template file path, or None if GGUF-native."""
    _templates_dir = (Path(__file__).resolve().parent.parent / "model_configs").resolve()
    if reg_template:
        _raw_tpl = Path(reg_template)
        try:
            _reg_template_path = (
                _raw_tpl.resolve()
                if _raw_tpl.is_absolute()
                else (_templates_dir / _raw_tpl).resolve()
            )
            _reg_template_path.relative_to(_templates_dir)
        except (OSError, ValueError):
            logger.warning(f"Rejected chat_template outside model_configs/: {reg_template}")
            return None
        if _reg_template_path.is_file():
            return _reg_template_path
        logger.warning(f"Registry chat template does not exist: {_reg_template_path}")
        return None
    if model_base not in _TEMPLATE_CHAIN_BASES:
        return None
    for _cand in (
        _templates_dir / "chat_template_sharp_v22.5.0.jinja",
        _templates_dir / "chat_template22.5.jinja",
        _templates_dir / "qwen3.6_chat_template.jinja",
    ):
        if _cand.exists():
            return _cand
    return None


def _append_chat_template(cmd: list, model_base: str, reg_template: str | None) -> None:
    """Append exactly ONE --chat-template-file to the server cmd.

    Registry template (explicit path or basename, model_configs-relative)
    has priority; only when it is unset does the fallback chain
    sharp_v22.5.0 -> chat_template22.5 -> qwen3.6 template fire.
    """
    _resolved = resolve_chat_template_file(model_base, reg_template)
    if _resolved is None:
        return
    cmd += ["--chat-template-file", str(_resolved)]
    if reg_template:
        logger.info(f"--chat-template-file (Registry): {_resolved}")
    else:
        logger.info(f"--chat-template-file: {_resolved}")


class LlamaLoadMixin:

    if TYPE_CHECKING:
        # Cross-mixin contract: these attributes/methods live on sibling
        # mixins and are bound in LlamaServerManager.__init__. Declared here
        # (types only, no runtime effect) so this mixin can be type-checked
        # in isolation. Signatures mirror the real definitions in
        # LlamaProcessMixin / LlamaEvictMixin / LlamaPrefetchMixin exactly
        # (incl. async-ness) so the composed LlamaServerManager type is
        # unchanged.
        _slots: list[ModelSlot]
        _lock: asyncio.Lock
        _pending_prefetch: list[tuple[str, int]]
        _memlock_warned: bool
        _large_moe_mlock_warned: bool

        # ModelSlot infers `model` / `_entry_load_seq` as None-only (their
        # assignments in llama_slots.py are unannotated), but the load path
        # writes model names / load-seq ints into them. Subtype used for
        # typing only (no runtime effect) so the load path can assign.
        class _LoadSlot(ModelSlot):
            model: str | None
            _entry_load_seq: int | None

        def can_fit(self, model_name: str, num_ctx: int,
                    safety_margin_mib: int = VRAM_PRE_FLIGHT_MARGIN_MIB,
                    exclude_slot_id: Optional[int] = None,
                    extra_needed_mib: float = 0.0) -> CanFitResult: ...
        def _metric_inc(self, key: str, amount: int = 1) -> None: ...
        def _get_shared_http_client(self) -> httpx.AsyncClient: ...
        def _has_active_prefetch(self, model: str, num_ctx: int) -> bool: ...
        def _queue_contains_prefetch(self, model: str, num_ctx: int) -> bool: ...
        def _schedule_prefetch_task(self, slot: ModelSlot, model: str,
                                    num_ctx: int) -> None: ...
        async def _port_alive(self, port: int) -> bool: ...
        async def _kill_port(self, port: int) -> None: ...
        async def _find_loaded(self, model: str, *, lock_held: bool = False) -> Optional[_LoadSlot]: ...
        async def _find_free_slot(self) -> Optional[_LoadSlot]: ...
        def _evict_lru(self, exclude_slot: Optional[ModelSlot] = None) -> Optional[_LoadSlot]: ...
        async def _evict_lru_async(self, exclude_slot: Optional[ModelSlot] = None) -> Optional[_LoadSlot]: ...

        # Binary-capability probes (class-level, filled once by
        # _phase_capabilities in llama_start_phases.py).
        _device_flag_supported: bool | None = None
        _kv_flag_supported: bool | None = None
        _load_mode_supported: bool | None = None
        _binary_build_number: int | None = None

    def _active_slot_for(self, model: str) -> Optional[ModelSlot]:
        """Return an active (running or loading) slot matching `model`, if any."""
        for slot in self._slots:
            if _nm(slot.model) == _nm(model) and (
                slot.is_running or getattr(slot, "_loading", False)
            ):
                return slot
        return None

    def _lock_or_null(self):
        lock = getattr(self, "_lock", None)
        return lock if lock is not None else contextlib.nullcontext()

    async def _adopt_or_kill_port(self, slot, *, expected_gen: Optional[int] = None) -> str:
        model_name, _props_cache = await self._fetch_slot_props(slot)

        if model_name and _props_cache is not None:
            async with self._lock_or_null():
                if (
                    slot.is_running
                    or getattr(slot, "_loading", False)
                    or (expected_gen is not None and getattr(slot, "_lifecycle_gen", None) != expected_gen)
                ):
                    return "skipped"
                self._apply_slot_props(slot, model_name, _props_cache)
                self._metric_inc("startup_orphan_rehabilitations")
            logger.info(f"[ADOPT] Slot {slot.slot_id} rehabilitated - {model_name} on port {slot.port}")
            return "rehabilitated"

        async with self._lock_or_null():
            if (
                slot.is_running
                or getattr(slot, "_loading", False)
                or (expected_gen is not None and getattr(slot, "_lifecycle_gen", None) != expected_gen)
            ):
                return "skipped"
            slot._loading = True
        try:
            logger.warning(f"[ADOPT] Port {slot.port} is alive but no model identifiable - killing process")
            await self._kill_port(slot.port)
        finally:
            if not slot.is_running and slot.model is None:
                slot._loading = False
        return "killed"

    async def _fetch_slot_props(self, slot):
        """GET /props for a live port. Returns (model_name|None, props|None)."""
        c = self._get_shared_http_client()
        try:
            r = await c.get(f"http://127.0.0.1:{slot.port}/props")
            if r.status_code == 200:
                props = r.json()
                # llama-server /props: {"model_path": "/path/to/model.gguf", ...}
                model_path = props.get("model_path") or props.get("default_generation_settings", {}).get("model", "")
                if model_path:
                    from backend.custom_engine import resolve_custom_model_from_props
                    model_name = resolve_custom_model_from_props(props, model_path) or _gguf_path_to_model_name(model_path)
                    if not model_name:
                        from pathlib import Path as _P
                        model_name = _P(model_path).stem
                    return model_name, props
        except (httpx.HTTPError, ValueError, TypeError, KeyError, OSError):
            pass
        return None, None

    def _apply_slot_props(self, slot, model_name: str, props: dict) -> None:
        """Adopt a live server into the slot: identity + runtime facts from
        its /props (shared by orphan adoption and startup cleanup)."""
        slot.model     = model_name
        slot.loaded_at = time.time()
        # MONOTONIC (audit A3): idle-eviction clock, pairs with touch()
        slot.last_used = time.monotonic()
        slot._idle_timeout  = DEFAULT_IDLE_TIMEOUT_SECONDS
        slot._ready_event.set()
        slot._orphan_port   = slot.port
        try:
            _dgs = props.get("default_generation_settings") or {}
            if not isinstance(_dgs, dict):
                _dgs = {}
            _ctx_val = _dgs.get("n_ctx") or props.get("n_ctx")
            if _ctx_val and int(_ctx_val) > 0:
                slot._num_ctx = int(_ctx_val)
            _parallel_val = _dgs.get("n_parallel") or props.get("n_parallel")
            if _parallel_val and int(_parallel_val) > 0:
                slot._n_parallel = int(_parallel_val)
            # SWA window size (Qwen3.6 and other sliding-window models)
            _attn = props.get("attention") or {}
            if not isinstance(_attn, dict):
                _attn = {}
            _swa_window = (
                _attn.get("sliding_window_size")
                or _attn.get("sliding_window")
                or _attn.get("rope_sliding_window")
                or 0
            )
            slot.swa_window = int(_swa_window) if _swa_window else 0
            slot.hybrid_swa_window = int(_attn.get("hybrid_swa_window") or 0)
            _modalities = props.get("modalities")
            if isinstance(_modalities, dict):
                _vis = bool(_modalities.get("vision"))
            else:
                _vis = bool(props.get("vision"))
            slot.vision_active = _vis
            slot._vision = _vis
            if props.get("jinja") is not None:
                slot._jinja = bool(props.get("jinja"))
            elif isinstance(props.get("chat_template_caps"), dict) and not props.get("chat_template"):
                slot._jinja = bool(props.get("chat_template_caps"))
            else:
                slot._jinja = bool(props.get("chat_template") or props.get("chat_template_caps"))
        except (AttributeError, TypeError, ValueError, KeyError) as _props_err:
            logger.debug("_apply_slot_props: partial /props parse for %s: %s", model_name, _props_err)

    async def _adopt_orphan_slots(self) -> int:
        actions = 0
        async with self._lock_or_null():
            candidates = [
                (slot, getattr(slot, "_lifecycle_gen", None))
                for slot in self._slots
                if not slot.is_running and not getattr(slot, "_loading", False)
            ]
        for slot, snap_gen in candidates:
            try:
                alive = await self._port_alive(slot.port)
            except (OSError, RuntimeError, TimeoutError, httpx.HTTPError):
                alive = False
            if not alive:
                continue
            res = await self._adopt_or_kill_port(slot, expected_gen=snap_gen)
            if res in ("rehabilitated", "killed"):
                actions += 1
        return actions

    async def startup_cleanup(self):


        logger.info("startup_cleanup: checking ports for leftovers from the last run ...")
        rehabilitated = []
        killed_ports  = []

        for slot in self._slots:
            alive = await self._port_alive(slot.port)
            if not alive:
                continue

            model_name, _props_cache = await self._fetch_slot_props(slot)

            if model_name and _props_cache is not None:
                self._apply_slot_props(slot, model_name, _props_cache)
                rehabilitated.append(f"{model_name}@{slot.port}")
                self._metric_inc("startup_orphan_rehabilitations")
                logger.info(f"startup_cleanup: Slot {slot.slot_id} rehabilitated - {model_name} on port {slot.port}")
            else:
                logger.warning(f"startup_cleanup: Port {slot.port} is alive but no model identifiable - killing process")
                await self._kill_port(slot.port)
                killed_ports.append(slot.port)

        if rehabilitated:
            logger.info(f"startup_cleanup: Rehabilitiert: {rehabilitated}")
        if killed_ports:
            logger.info(f"startup_cleanup: Zombie-Ports bereinigt: {killed_ports}")
        if not rehabilitated and not killed_ports:
            logger.info("startup_cleanup: No leftovers found - clean start")

    @staticmethod
    async def _kill_claimed_slot(slot: ModelSlot) -> None:
        """Run _kill_slot_async and clear the claim-for-kill marker if needed."""
        try:
            await _kill_slot_async(slot)
        finally:
            if (
                getattr(slot, "_loading", False)
                and not slot.is_running
                and slot.model is None
            ):
                slot._loading = False

    async def _claim_free_or_evict_slot(
        self,
        model: str,
        *,
        pin: bool,
        idle_timeout: Optional[float],
        load_seq: Optional[int] = None,
    ) -> tuple[Optional[ModelSlot], int]:
        """Find or evict a free slot outside self._lock, then claim atomically.

        Returns (None, 0) if a concurrent caller loaded/claimed `model` in the
        unlocked window so the caller can re-attach on the next loop pass.
        """
        _free_cand = await self._find_free_slot()
        if _free_cand is None:
            if hasattr(self, "_evict_lru"):
                async with self._lock:
                    if self._active_slot_for(model) is not None:
                        return (None, 0)
                    _victim = self._evict_lru()
                    if _victim is None:
                        raise RuntimeError("No free slot available")
                    _victim._lifecycle_gen = int(getattr(_victim, "_lifecycle_gen", 0)) + 1
                    _victim._loading = True
                    _victim.model = None
                await self._kill_claimed_slot(_victim)
                return (None, 0)
            _free_cand = await self._evict_lru_async()
            if _free_cand is None:
                raise RuntimeError("No free slot available")
        async with self._lock:
            if self._active_slot_for(model) is not None:
                return (None, 0)
            if _free_cand.is_running or getattr(_free_cand, "_loading", False):
                return (None, 0)
            _claim_gen = int(getattr(_free_cand, "_lifecycle_gen", 0)) + 1
            _free_cand._lifecycle_gen = _claim_gen
            _free_cand._loading      = True
            _free_cand.model         = model
            _free_cand._idle_timeout = None if pin else idle_timeout
            _free_cand.set_pinned(pin)
            if load_seq is not None:
                _free_cand._entry_load_seq = load_seq
            if hasattr(_free_cand, "_ready_event"):
                _free_cand._ready_event.clear()
            return (_free_cand, _claim_gen)

    async def load(self, model: str, keep_alive_seconds: float = 600.0,
                   num_ctx: Optional[int] = None, pin: bool = False,
                   ctx_graceful: bool = True) -> ModelSlot:
        _canonical_l = _strip_alias(model)
        _base_l = _canonical_l.split(":")[0].lower()
        if _base_l in _OLLAMA_ONLY_BASES:
            raise RuntimeError(
                f"Model '{model}' is Ollama-only (architecture not supported by the bundled llama-server)."
            )
        if _canonical_l in VRAM_OVERFLOW_MODELS:
            raise RuntimeError(
                f"Model '{model}' exceeds the VRAM budget ({_vram_of(_canonical_l):.1f}GB > {VRAM_BUDGET_GB}GB). "
                f"Not loadable on this GPU (8GB)."
            )
        _need_start = False
        _owned_gen: Optional[int] = None
        slot = None
        for _waiter_pass in range(3):
            _need_start = False
            _owned_gen = None
            slot = None
            while True:
                cand = await self._find_loaded(model)
                async with self._lock:
                    slot = (
                        cand
                        if (
                            cand is not None
                            and any(s is cand for s in self._slots)
                            and _nm(cand.model) == _nm(model)
                            and (cand.is_running or getattr(cand, "_loading", False))
                        )
                        else self._active_slot_for(model)
                    )
                    _kill_reason_slot = None
                    if slot is not None:
                        if not slot._loading:
                            _in_fl_load = (
                                slot.in_flight_active()
                                if hasattr(slot, "in_flight_active")
                                else int(getattr(slot, "in_flight", 0) or 0) > 0
                            )
                            if (
                                _wants_reasoning_on(self, model)
                                and getattr(slot, "_reasoning_on", None) is False
                                and not _in_fl_load
                            ):
                                logger.info(
                                    f"load: {model} reasoning mismatch (--reasoning off -> on) — reload."
                                )
                                self._metric_inc("evictions_total")
                                slot._lifecycle_gen = int(getattr(slot, "_lifecycle_gen", 0)) + 1
                                slot._loading = True
                                slot.model = None
                                _kill_reason_slot = slot
                            else:
                                slot.touch()
                                if pin:
                                    slot.set_pinned(True)
                                    slot._idle_timeout = None
                                clear_reasoning_override(self, model)
                                return slot
                        if _kill_reason_slot is None:
                            break
                if _kill_reason_slot is not None:
                    await self._kill_claimed_slot(_kill_reason_slot)
                    continue
                slot, _owned_gen = await self._claim_free_or_evict_slot(
                    model, pin=pin, idle_timeout=keep_alive_seconds,
                )
                if slot is None:
                    continue
                _need_start = True
                break

            try:
                if _need_start:
                    _saved_ro_for_load = _get_reasoning_override(self, model)
                    # H3 (deep audit 2026-10-06): no is_set() gate - a claimed
                    # CRASHED slot carries a stale SET event from its previous
                    # load; skipping _start_process handed callers a dead port.
                    # On a fresh claim nobody else is starting this slot and
                    # _start_process clears the event itself.
                    try:
                        await self._start_process(slot, model, num_ctx or CONTEXT_SIZE_DEFAULT,
                                                  ctx_graceful=ctx_graceful)
                    except RuntimeError as _load_exc:
                        _has_running_peers = any(
                            s.is_running for s in self._slots if s.slot_id != slot.slot_id
                        )
                        if "exit=-1" in str(_load_exc) and _has_running_peers:
                            logger.warning(
                                f"AMD Vulkan collision for '{model}' in load() (exit=-1) — "
                                f"waiting 5s and retrying once ..."
                            )
                            await _kill_slot_async(slot)
                            async with self._lock:
                                if slot.model is not None or getattr(slot, "_loading", False):
                                    raise SlotAbortedError(
                                        f"Model load for '{model}' aborted (slot reclaimed by peer)."
                                    )
                                _owned_gen = int(getattr(slot, "_lifecycle_gen", 0)) + 1
                                slot._lifecycle_gen = _owned_gen
                                slot._loading = True
                                slot.model    = model
                                slot._idle_timeout = None if pin else keep_alive_seconds
                                slot.set_pinned(pin)
                                if hasattr(slot, "_ready_event"):
                                    slot._ready_event.clear()
                                if _saved_ro_for_load is not None:
                                    set_reasoning_override(self, model, _saved_ro_for_load)
                            await asyncio.sleep(5.0)
                            try:
                                await self._start_process(slot, model, num_ctx or CONTEXT_SIZE_DEFAULT,
                                                          ctx_graceful=ctx_graceful)
                            except Exception:
                                await _kill_slot_async(slot)
                                raise
                        else:
                            await _kill_slot_async(slot)
                            raise
                    except Exception:
                        await _kill_slot_async(slot)
                        raise

                try:
                    await asyncio.wait_for(slot._ready_event.wait(), timeout=240.0)
                except asyncio.TimeoutError:
                    raise RuntimeError(f"llama-server for '{model}' did not start in time (240s timeout)")
                # A.2 (deep audit): a concurrent loader's kill swaps in a fresh
                # event and wakes us with model=None - never return that slot.
                if slot.model is None:
                    raise RuntimeError(
                        f"Shared slot for '{model}' died during startup - the "
                        "underlying llama-server process failed to load.")

                _owned_gen = None
                if not _need_start:
                    _retry_load_waiter = False
                    async with self._lock:
                        _same_loaded = _nm(slot.model) == _nm(model) and (
                            getattr(slot, "is_running", False) or getattr(slot, "_loading", False)
                        )
                        if not _same_loaded:
                            if _waiter_pass < 2:
                                _retry_load_waiter = True
                            else:
                                raise RuntimeError(
                                    f"Shared slot for '{model}' was reassigned during startup."
                                )
                        elif pin and not getattr(slot, "pinned", False):
                            slot.set_pinned(True)
                            slot._idle_timeout = None
                    if _retry_load_waiter:
                        continue
                slot.touch()
                return slot
            except BaseException:
                if (
                    _owned_gen is not None
                    and getattr(slot, "_lifecycle_gen", _owned_gen) == _owned_gen
                    and (getattr(slot, "_loading", False) or getattr(slot, "model", None) is not None or getattr(slot, "process", None) is not None)
                ):
                    await _kill_slot_async(slot)
                raise
        raise RuntimeError(f"Failed to load '{model}' after 3 waiter retries.")

    async def prefetch_next(self, model: str, num_ctx: Optional[int] = None):
        _prefetch_ctx = int(num_ctx or CONTEXT_SIZE_DEFAULT)
        if await self._find_loaded(model):
            return
        free_cand = await self._find_free_slot()

        async with self._lock:
            if self._has_active_prefetch(model, _prefetch_ctx):
                logger.debug("Prefetch skipped (already active): %s", model)
                return
            if self._active_slot_for(model) is not None:
                return

            current_vram = sum(_vram_of(s.model) for s in self._slots if s.model)
            next_vram    = _vram_of(model)

            if current_vram + next_vram <= VRAM_BUDGET_GB:
                if (
                    free_cand is None
                    or free_cand.is_running
                    or getattr(free_cand, "_loading", False)
                ):
                    entry = (model, _prefetch_ctx)
                    if not self._queue_contains_prefetch(*entry):
                        self._pending_prefetch.append(entry)
                    return
                slot = free_cand
                slot._loading = True
                slot.model    = model
                slot._idle_timeout = DEFAULT_IDLE_TIMEOUT_SECONDS
            else:
                logger.info(f"Prefetch pending (VRAM full): {model} "
                            f"({current_vram:.1f}+{next_vram:.1f}>{VRAM_BUDGET_GB}GB)")
                entry = (model, _prefetch_ctx)
                if not self._queue_contains_prefetch(*entry):
                    self._pending_prefetch.append(entry)
                    self._metric_inc("prefetch_enqueued")
                return

            self._schedule_prefetch_task(slot, model, _prefetch_ctx)

    async def _enforce_vram_budget(self, slot) -> None:
        """Committed-VRAM guard before a start: wait for active workers,
        evict LRU twice if the budget is still oversubscribed. Kills peer
        slots; *slot* itself is never a candidate (exclude_slot)."""
        # CPU-BACKEND (audit 2026-11-03): there is no VRAM to guard. Applying
        # the GPU budget to a CPU-only host made two loaded slots exceed it
        # and evict each other on every load (thrash). can_fit already
        # short-circuits cpu; this guard must too.
        if GPU_BACKEND == "cpu":
            return

        def _committed_gb() -> float:
            return sum(
                slot_effective_vram_gb(
                    s,
                    vram_fn=lambda m, c: (
                        vram_of_moe(_strip_alias(m), c) if moe_cfg_for(_strip_alias(m)) else _vram_of(m)
                    ),
                )
                for s in self._slots if s.model
            )

        # LOCK-SHRINK (deep audit 2026-11-07): the 5s worker wait and the LRU
        # kills (each up to ~10s via to_thread) used to run INSIDE self._lock,
        # serializing every manager op (ensure_loaded/prefetch/touch/unpin)
        # behind a role switch for up to ~15s. Each critical section now only
        # snapshots committed VRAM / selects a victim; the sleep and both
        # kills run OUTSIDE the lock, and each re-lock recomputes so the
        # victim choice is as fresh as possible.
        async with self._lock:
            _committed = _committed_gb()
            _need_wait = False
            if _committed > VRAM_BUDGET_GB:
                _active_workers = [
                    s for s in self._slots
                    if s.model and s.is_running
                ]
                if _active_workers:
                    logging.getLogger("vram_guard").info(
                        "[VRAM-GUARD] Committed=%.1fGB > budget=%.1fGB — %d active worker(s) still running. Waiting 5s.",
                        _committed, VRAM_BUDGET_GB, len(_active_workers),
                    )
                    _need_wait = True
        if _need_wait:
            await asyncio.sleep(5.0)

        async with self._lock:
            # Fresh recompute (the unlocked wait may already have resolved the
            # pressure) before selecting the victim.
            _committed = _committed_gb()
            _victim = (self._evict_lru(exclude_slot=slot)
                       if _committed > VRAM_BUDGET_GB else None)
            if _victim is not None:
                # CLAIM-FOR-KILL (deep audit 2026-11-08): mark the victim as
                # loading before the lock is released so a concurrent loader
                # cannot select and re-claim it while the kill is in flight.
                _victim._lifecycle_gen = int(getattr(_victim, "_lifecycle_gen", 0)) + 1
                _victim._loading = True
                _victim.model = None
        if _victim is not None:
            await self._kill_claimed_slot(_victim)

        if _committed <= VRAM_BUDGET_GB:
            return

        async with self._lock:
            # Recalculate after eviction (stale _committed used to log wrong value)
            _committed_after = _committed_gb()
            if _committed_after > VRAM_BUDGET_GB:
                logging.getLogger("vram_guard").warning(
                    "[VRAM-GUARD] committed=%.1fGB > budget=%.1fGB after eviction — forced extra evict",
                    _committed_after, VRAM_BUDGET_GB,
                )
                _victim2 = self._evict_lru(exclude_slot=slot)
                if _victim2 is not None:
                    _victim2._lifecycle_gen = int(getattr(_victim2, "_lifecycle_gen", 0)) + 1
                    _victim2._loading = True
                    _victim2.model = None
            else:
                _victim2 = None
        if _victim2 is not None:
            await self._kill_claimed_slot(_victim2)

    async def ensure_loaded(self, model: str, num_ctx: Optional[int] = None,
                            pin: bool = False, vision: bool = False,
                            n_parallel: int = 1,
                            ctx_graceful: bool = True) -> int:


        _canonical = _strip_alias(model)
        # OLLAMA-ONLY-GUARD
        _base = _canonical.split(":")[0].lower()
        if _base in _OLLAMA_ONLY_BASES:
            raise RuntimeError(
                f"Model '{model}' is Ollama-only (architecture not supported by the bundled llama-server)."
            )
        # OVERFLOW-GUARD (against the canonical name)
        if _canonical in VRAM_OVERFLOW_MODELS:
            raise RuntimeError(
                f"Model '{model}' exceeds the VRAM budget ({_vram_of(_canonical):.1f}GB > {VRAM_BUDGET_GB}GB). "
                f"Not loadable on this GPU (8GB)."
            )
        # Custom external-port engine routing (user profile `external_port`).
        from backend.custom_engine import custom_engine_profile
        _ce_ext = custom_engine_profile(model)
        _ext_port_raw = _ce_ext.get("external_port")
        if _ext_port_raw:
            _ext_port = int(_ext_port_raw)
            _ext_label = str(_ce_ext.get("engine_label") or "CustomEngine")
            if not await self._port_alive(_ext_port):
                raise RuntimeError(
                    f"External engine '{_ext_label}' for '{model}' is not reachable on port {_ext_port}."
                )
            logger.info("ensure_loaded: %s routed to external %s on port %d", model, _ext_label, _ext_port)
            clear_reasoning_override(self, model)
            return _ext_port
        _need_start = False
        _claim_gen = 0
        _owned_gen: Optional[int] = None
        _vision_upgrade_pending = False
        slot = None
        # LOAD-SEQ (audit B1): bumped by every ensure_loaded entry. The AMD
        # commit wait in _start_process uses it to see loads queued behind
        # this lock — they are the "next slot" the wait protects.
        self._load_seq = getattr(self, "_load_seq", 0) + 1
        _my_load_seq = self._load_seq

        _should_adopt_scan = False
        async with self._lock:
            # F1-HOOK-A (2026-08-24) ADOPTION-ON-DEMAND: untracked llama-servers
            if time.time() - self._last_orphan_scan_ts >= 15.0:
                self._last_orphan_scan_ts = time.time()
                _should_adopt_scan = True
        if _should_adopt_scan:
            try:
                await self._adopt_orphan_slots()
            except Exception as _adopt_exc:
                logger.warning(
                    "ensure_loaded: orphan-adoption scan failed: %s", _adopt_exc
                )

        for _waiter_pass in range(3):
            _need_start = False
            _claim_gen = 0
            _owned_gen = None
            _vision_upgrade_pending = False
            _did_vision_upgrade = False
            slot = None
            while True:
                _cand_slot = await self._find_loaded(model)
                _kill_before_retry = None
                _probe_port_slot = None
                async with self._lock:
                    slot = (
                        _cand_slot
                        if (
                            _cand_slot is not None
                            and any(s is _cand_slot for s in self._slots)
                            and _nm(_cand_slot.model) == _nm(model)
                            and (_cand_slot.is_running or getattr(_cand_slot, "_loading", False))
                        )
                        else self._active_slot_for(model)
                    )
                    if slot is not None:
                        if slot._loading:
                            if slot.process is not None and slot.process.poll() is not None:
                                slot._lifecycle_gen = int(getattr(slot, "_lifecycle_gen", 0)) + 1
                                slot.model = None
                                _kill_before_retry = slot
                            else:
                                if needs_vision_reload(slot._vision, vision):
                                    # VISION-LOAD-RACE (2026-10-06, live 11:13): a text-only
                                    # prefetch can still be LOADING when an image request
                                    # arrives. Park the upgrade; it runs after the ready
                                    # wait below (wait-then-upgrade, no caller sees an
                                    # exception).
                                    _vision_upgrade_pending = True
                                break
                        else:
                            # UPGRADE-ONLY RELOAD (2026-10-01): reload from WITHOUT to
                            # WITH projector only. A plain load (no vision flag — chat,
                            # compression, critic loads of the same model) must not
                            # strip a vision slot's projector.
                            if needs_vision_reload(slot._vision, vision):
                                self._metric_inc("evictions_total")
                                slot._lifecycle_gen = int(getattr(slot, "_lifecycle_gen", 0)) + 1
                                slot._loading = True
                                slot.model = None
                                _kill_before_retry = slot
                            # "Cannot read image.png" via GGUF chat template on b8940+.
                            elif _wants_jinja(model, _base) and not slot._jinja:
                                logger.info(
                                    "ensure_loaded: %s jinja mismatch (--jinja missing) — reload.", model
                                )
                                self._metric_inc("evictions_total")
                                slot._lifecycle_gen = int(getattr(slot, "_lifecycle_gen", 0)) + 1
                                slot._loading = True
                                slot.model = None
                                _kill_before_retry = slot
                            else:
                                _req_ctx = num_ctx or CONTEXT_SIZE_DEFAULT
                                _in_flight = (
                                    slot.in_flight_active()
                                    if hasattr(slot, "in_flight_active")
                                    else int(getattr(slot, "in_flight", 0) or 0) > 0
                                )
                                _busy = _in_flight or (bool(getattr(slot, "pinned", False)) and not pin)
                                _ctx_short = slot._num_ctx > 0 and _req_ctx > slot._num_ctx
                                _par_short = (getattr(slot, "_n_parallel", 1) > 0
                                              and n_parallel > getattr(slot, "_n_parallel", 1))
                                _reason_short = (
                                    _wants_reasoning_on(self, model)
                                    and getattr(slot, "_reasoning_on", None) is False
                                )
                                if (_busy and (_ctx_short or _par_short)) or (_in_flight and _reason_short):
                                    logger.warning(
                                        "ensure_loaded: %s busy (in-flight/pinned) - reusing slot "
                                        "instead of reload (ctx %d<%d, parallel_short=%s, reasoning_short=%s)",
                                        model, slot._num_ctx, _req_ctx, _par_short, _reason_short,
                                    )
                                if _ctx_short and not _busy:
                                    logger.info(
                                        f"ensure_loaded: {model} ctx mismatch "
                                        f"(running with {slot._num_ctx}, needs {_req_ctx}) — reload."
                                    )
                                    self._metric_inc("evictions_total")
                                    self._metric_inc("evictions_ctx_reload")
                                    slot._lifecycle_gen = int(getattr(slot, "_lifecycle_gen", 0)) + 1
                                    slot._loading = True
                                    slot.model = None
                                    _kill_before_retry = slot
                                elif _par_short and not _busy:
                                    logger.info(
                                        f"ensure_loaded: {model} parallel mismatch "
                                        f"(running with --parallel {getattr(slot, '_n_parallel', 1)}, needs {n_parallel}) — reload."
                                    )
                                    self._metric_inc("evictions_total")
                                    self._metric_inc("evictions_parallel_reload")
                                    slot._lifecycle_gen = int(getattr(slot, "_lifecycle_gen", 0)) + 1
                                    slot._loading = True
                                    slot.model = None
                                    _kill_before_retry = slot
                                elif _reason_short and not _in_flight:
                                    # Allow idle pinned slots (e.g. pin_direct_after_response) to reload --reasoning off -> on,
                                    # preserving their pinned state after reload.
                                    if bool(getattr(slot, "pinned", False)):
                                        pin = True
                                    logger.info(
                                        f"ensure_loaded: {model} reasoning mismatch (--reasoning off -> on) — reload."
                                    )
                                    self._metric_inc("evictions_total")
                                    slot._lifecycle_gen = int(getattr(slot, "_lifecycle_gen", 0)) + 1
                                    slot._loading = True
                                    slot.model = None
                                    _kill_before_retry = slot
                                else:
                                    _probe_port_slot = (slot, getattr(slot, "_lifecycle_gen", None))
                if _kill_before_retry is not None:
                    await self._kill_claimed_slot(_kill_before_retry)
                    continue
                if _probe_port_slot is not None:
                    slot, _probe_gen = _probe_port_slot
                    # STALE-PORT-GUARD (2026-08-31): probe outside self._lock so
                    # other manager calls do not queue behind the TCP check.
                    try:
                        _stale_alive = await self._port_alive(slot.port)
                    except (OSError, RuntimeError, TimeoutError):
                        _stale_alive = False
                    async with self._lock:
                        if (
                            getattr(slot, "_lifecycle_gen", None) != _probe_gen
                            or _nm(slot.model) != _nm(model)
                            or getattr(slot, "_loading", False)
                        ):
                            continue
                        if _stale_alive:
                            slot.touch()
                            if pin and not slot.pinned:
                                slot.set_pinned(True)
                                slot._idle_timeout = None
                            clear_reasoning_override(self, model)
                            return slot.port
                        logger.warning(
                            "ensure_loaded: %s port %d dead despite loaded slot - reload.",
                            model, slot.port,
                        )
                        self._metric_inc("evictions_total")
                        self._metric_inc("evictions_stale_port")
                        slot._lifecycle_gen = int(getattr(slot, "_lifecycle_gen", 0)) + 1
                        slot._loading = True
                        slot.model = None
                        _kill_before_retry = slot
                    await self._kill_claimed_slot(_kill_before_retry)
                    continue

                slot, _claim_gen = await self._claim_free_or_evict_slot(
                    model,
                    pin=pin,
                    idle_timeout=DEFAULT_IDLE_TIMEOUT_SECONDS,
                    load_seq=_my_load_seq,
                )
                if slot is None:
                    continue
                _need_start = True
                _owned_gen = _claim_gen
                break

            def _slot_aborted(expected_gen: int) -> bool:
                return getattr(slot, "_lifecycle_gen", expected_gen) != expected_gen

            async def _kill_if_owned(expected_gen: int) -> None:
                if not _slot_aborted(expected_gen):
                    await _kill_slot_async(slot)

            async def _reclaim_for_retry(expected_gen: int) -> int:
                nonlocal _owned_gen
                active_slot = slot
                if active_slot is None or _slot_aborted(expected_gen):
                    raise SlotAbortedError(
                        f"Model load for '{model}' aborted (slot killed or purged)."
                    )
                await _kill_slot_async(active_slot)
                async with self._lock:
                    if active_slot.model is not None or getattr(active_slot, "_loading", False):
                        raise SlotAbortedError(
                            f"Model load for '{model}' aborted (slot reclaimed by peer)."
                        )
                    new_gen = int(getattr(active_slot, "_lifecycle_gen", 0)) + 1
                    active_slot._lifecycle_gen = new_gen
                    active_slot._loading = True
                    active_slot.model = model
                    active_slot._idle_timeout = None if pin else DEFAULT_IDLE_TIMEOUT_SECONDS
                    active_slot.set_pinned(pin)
                    active_slot._entry_load_seq = _my_load_seq
                    if hasattr(active_slot, "_ready_event"):
                        active_slot._ready_event.clear()
                    if _saved_ro_for_retry is not None:
                        set_reasoning_override(self, model, _saved_ro_for_retry)
                    _owned_gen = new_gen
                    return new_gen

            def _reset_leaked_slot() -> None:
                active_slot = slot
                if active_slot is None:
                    return
                active_slot._loading = False
                active_slot.model = None
                active_slot.pinned = False
                if hasattr(active_slot, "pinned_at"):
                    active_slot.pinned_at = 0.0
                if hasattr(active_slot, "_entry_load_seq"):
                    active_slot._entry_load_seq = None
                old_ev = getattr(active_slot, "_ready_event", None)
                if old_ev is not None:
                    old_ev.set()
                    if isinstance(old_ev, asyncio.Event):
                        active_slot._ready_event = asyncio.Event()

            _saved_ro_for_retry = _get_reasoning_override(self, model)
            try:
                if _need_start:
                    await self._enforce_vram_budget(slot)
                    # H3 (deep audit 2026-10-06): no is_set() gate - a claimed
                    # CRASHED slot carries a stale SET event from its previous
                    # load; skipping _start_process handed callers a dead port.
                    # On a fresh claim nobody else is starting this slot and
                    # _start_process clears the event itself.
                    if _slot_aborted(_claim_gen):
                        raise SlotAbortedError(
                            f"Model load for '{model}' aborted (slot killed or purged)."
                        )
                    try:
                        await self._start_process(slot, model, num_ctx or CONTEXT_SIZE_DEFAULT,
                                                  vision=vision, n_parallel=n_parallel,
                                                  ctx_graceful=ctx_graceful)
                    except SlotAbortedError:
                        raise
                    except RuntimeError as _start_exc:
                        if _slot_aborted(_claim_gen):
                            raise SlotAbortedError(
                                f"Model load for '{model}' aborted (slot killed or purged)."
                            ) from _start_exc
                        # EXPERT-CACHE-RETRY (2026-11-03): a load crash caused by
                        # --moe-cache-mib (Vulkan #30697) is cured by dropping the
                        # flag; retry once before any other fallback.
                        _cache_live = 0
                        try:
                            from . import llama_config as _lc_retry
                            _cache_live = int(getattr(_lc_retry, "MOE_CACHE_MIB", 0) or 0)
                        except (ImportError, AttributeError, TypeError, ValueError):
                            _cache_live = 0
                        _cache_live = int(getattr(slot, "_moe_cache_mib", 0) or 0) or _cache_live
                        # ONLY the flag on the failed command matters (audit
                        # 2026-11-03): re-deriving MoE-ness from registry/table
                        # missed a UI-forced moe_cpu_experts override and skipped
                        # the cure. slot._moe_cache_used is set in the same
                        # _start_process call that built the argv.
                        _cache_wanted = bool(getattr(slot, "_moe_cache_used", False))
                        # CACHE-RETRY-BOOKKEEPING (audit 2026-11-03): do NOT return
                        # early on a successful retry - that bypassed touch(), the
                        # dead-slot guard and the parked vision upgrade. Fall through
                        # to the shared post-start path; the flag keeps the AMD/CPU
                        # branches from firing on the stale original error.
                        _cache_retried_ok = False
                        if _cache_live > 0 and _cache_wanted:
                            logger.warning(
                                "Load failed with --moe-cache-mib=%d - retrying once "
                                "without the expert cache", _cache_live)
                            _claim_gen = await _reclaim_for_retry(_claim_gen)
                            try:
                                await self._start_process(
                                    slot, model, num_ctx or CONTEXT_SIZE_DEFAULT,
                                    vision=vision, n_parallel=n_parallel,
                                    ctx_graceful=ctx_graceful, moe_cache=False)
                            except SlotAbortedError:
                                raise
                            except Exception as _cache_exc:
                                if _slot_aborted(_claim_gen):
                                    raise SlotAbortedError(
                                        f"Model load for '{model}' aborted (slot killed or purged)."
                                    ) from _cache_exc
                                # Fall through to the normal error handling with the
                                # ORIGINAL exception instead of swallowing the AMD /
                                # CPU fallback paths.
                                logger.warning(
                                    "Retry without --moe-cache-mib failed too: %s",
                                    _cache_exc)
                            else:
                                _cache_retried_ok = True
                        # AMD-VULKAN-KOLLISIONS- & SINGLE-SLOT-GPU-RETRY: wait for VRAM
                        # reclaim and retry ONCE on GPU before falling back to CPU or
                        # failing loudly.
                        _has_running_peers = any(
                            s.is_running for s in self._slots if s.slot_id != slot.slot_id
                        )
                        if not _cache_retried_ok and "exit=-1" in str(_start_exc) and (_has_running_peers or GPU_LAYERS > 0):
                            _model_vram = _vram_of(_strip_alias(model))
                            _need_reclaim_mib = max(1024, int(_model_vram * 1024))
                            logger.warning(
                                "Vulkan start failure for '%s' (exit=-1, peers=%s) — "
                                "waiting for VRAM reclaim and retrying once on GPU ...",
                                model, _has_running_peers,
                            )
                            _claim_gen = await _reclaim_for_retry(_claim_gen)
                            _reclaimed = False
                            try:
                                _reclaimed = await wait_for_vram_reclaim(
                                    _need_reclaim_mib,
                                    timeout_sec=12 if _has_running_peers else 15,
                                    stall_abort_s=4.0 if _has_running_peers else 5.0,
                                )
                            except (OSError, RuntimeError, ValueError, TypeError, KeyError,
                                    AttributeError, httpx.HTTPError, asyncio.TimeoutError) as _rw_err:
                                logger.debug("[LOAD-RETRY] reclaim wait skipped: %s", _rw_err)
                            if _has_running_peers or not _reclaimed:
                                await asyncio.sleep(5.0 if _has_running_peers else 2.0)
                            if _slot_aborted(_claim_gen):
                                raise SlotAbortedError(
                                    f"Model load for '{model}' aborted (slot killed or purged)."
                                )
                            try:
                                await self._start_process(
                                    slot, model, num_ctx or CONTEXT_SIZE_DEFAULT,
                                    vision=vision, n_parallel=n_parallel,
                                    ctx_graceful=ctx_graceful,
                                )
                            except SlotAbortedError:
                                raise
                            except Exception as _gpu_retry_exc:
                                if _slot_aborted(_claim_gen):
                                    raise SlotAbortedError(
                                        f"Model load for '{model}' aborted (slot killed or purged)."
                                    ) from _gpu_retry_exc
                                if not ("exit=-1" in str(_gpu_retry_exc) and GPU_LAYERS > 0):
                                    await _kill_if_owned(_claim_gen)
                                    raise
                                # 3.0 GB (2026-09-08): only genuinely small models
                                # may still fall back to --n-gpu-layers 0 AFTER a failed GPU retry.
                                if _model_vram > 3.0:
                                    await _kill_if_owned(_claim_gen)
                                    raise RuntimeError(
                                        f"Model '{model}' ({_model_vram:.1f}GB) could not be loaded on the GPU (exit=-1).\n"
                                        f"Likely cause: VRAM not yet released (AMD Vulkan timing).\n"
                                        f"  → Restart the server, or wait 10s and try again.\n"
                                        f"  → CPU fallback skipped: {_model_vram:.1f}GB on CPU is too slow."
                                    ) from _gpu_retry_exc
                                _claim_gen = await _reclaim_for_retry(_claim_gen)
                                logger.warning(
                                    f"Single-model GPU retry for '{model}' with exit=-1 failed - "
                                    "one-time CPU fallback with --n-gpu-layers 0"
                                )
                                try:
                                    await self._start_process(
                                        slot,
                                        model,
                                        num_ctx or CONTEXT_SIZE_DEFAULT,
                                        vision=vision,
                                        n_parallel=n_parallel,
                                        gpu_layers_override=0,
                                        ctx_graceful=ctx_graceful,
                                    )
                                except SlotAbortedError:
                                    raise
                                except Exception:
                                    await _kill_if_owned(_claim_gen)
                                    raise
                        elif not _cache_retried_ok:
                            await _kill_if_owned(_claim_gen)
                            raise
                    except Exception as _other_exc:
                        if isinstance(_other_exc, SlotAbortedError) or _slot_aborted(_claim_gen):
                            raise SlotAbortedError(
                                f"Model load for '{model}' aborted (slot killed or purged)."
                            ) from _other_exc
                        await _kill_if_owned(_claim_gen)
                        raise

                try:
                    await asyncio.wait_for(slot._ready_event.wait(), timeout=240.0)
                except asyncio.TimeoutError:
                    raise RuntimeError(f"llama-server for '{model}' did not start in time (240s timeout)")

                # A.2 FIX: Shared-slot guard — if the slot died during startup
                # (e.g., another caller's load failed → kill() set ready_event),
                # detect the dead slot here instead of silently continuing.
                if slot.model is None:
                    raise RuntimeError(
                        f"Shared slot for '{model}' died during startup — "
                        f"the underlying llama-server process failed to load."
                    )

                _owned_gen = None

                if _vision_upgrade_pending and needs_vision_reload(slot._vision, vision):
                    # Parked upgrade from the loading-slot branch: the prefetch
                    # finished WITHOUT the projector while an image request was
                    # waiting — reload WITH mmproj now. kill() swaps in a fresh
                    # ready event, so the second wait below is safe.
                    _did_vision_upgrade = True
                    logger.info(
                        "ensure_loaded: %s loaded WITHOUT the projector while an "
                        "image request was waiting — upgrade reload with mmproj.",
                        model,
                    )
                    self._metric_inc("evictions_total")
                    self._metric_inc("evictions_vision_race")
                    _upgrade_gen = int(getattr(slot, "_lifecycle_gen", 0))
                    if _slot_aborted(_upgrade_gen):
                        raise SlotAbortedError(
                            f"Model load for '{model}' aborted (slot killed or purged)."
                        )
                    # Keep direct _kill_slot_async(slot) call so AST guard in test_vision_load_race stays intact.
                    await _kill_slot_async(slot)
                    if slot.model is not None or getattr(slot, "_loading", False):
                        raise SlotAbortedError(
                            f"Model load for '{model}' aborted (slot reclaimed by peer)."
                        )
                    _upgrade_gen = int(getattr(slot, "_lifecycle_gen", 0)) + 1
                    slot._lifecycle_gen = _upgrade_gen
                    slot._loading = True
                    slot.model = model
                    slot._idle_timeout = None if pin else DEFAULT_IDLE_TIMEOUT_SECONDS
                    slot.set_pinned(pin)
                    slot._entry_load_seq = _my_load_seq   # B1: for the AMD commit wait
                    if hasattr(slot, "_ready_event"):
                        slot._ready_event.clear()
                    _owned_gen = _upgrade_gen
                    try:
                        # H4 (deep audit): same zombie-guard as upgrade_port_to_vision
                        await self._start_process(slot, model, num_ctx or CONTEXT_SIZE_DEFAULT,
                                                  vision=True, n_parallel=n_parallel,
                                                  ctx_graceful=ctx_graceful)
                    except SlotAbortedError:
                        raise
                    except Exception as _uv_exc:
                        if _slot_aborted(_upgrade_gen):
                            raise SlotAbortedError(
                                f"Model load for '{model}' aborted (slot killed or purged)."
                            ) from _uv_exc
                        await _kill_if_owned(_upgrade_gen)
                        raise
                    try:
                        await asyncio.wait_for(slot._ready_event.wait(), timeout=240.0)
                    except asyncio.TimeoutError:
                        raise RuntimeError(f"llama-server for '{model}' did not start in time (240s timeout)")
                    if slot.model is None:
                        raise RuntimeError(
                            f"Shared slot for '{model}' died during the vision upgrade — "
                            f"the underlying llama-server process failed to load."
                        )
                    _owned_gen = None

                if not _need_start and not _did_vision_upgrade:
                    _retry_waiter = False
                    async with self._lock:
                        _same_model = _nm(slot.model) == _nm(model) and (
                            getattr(slot, "is_running", False) or getattr(slot, "_loading", False)
                        )
                        _req_ctx = num_ctx or CONTEXT_SIZE_DEFAULT
                        _in_flight = (
                            slot.in_flight_active()
                            if hasattr(slot, "in_flight_active")
                            else int(getattr(slot, "in_flight", 0) or 0) > 0
                        )
                        _busy = _in_flight or (bool(getattr(slot, "pinned", False)) and not pin)
                        _mismatch = (
                            not _same_model
                            or needs_vision_reload(slot._vision, vision)
                            or (_wants_jinja(model, _base) and not getattr(slot, "_jinja", False))
                            or (not _busy and getattr(slot, "_num_ctx", 0) > 0 and _req_ctx > getattr(slot, "_num_ctx", 0))
                            or (
                                not _busy
                                and getattr(slot, "_n_parallel", 1) > 0
                                and n_parallel > getattr(slot, "_n_parallel", 1)
                            )
                            or (
                                not _in_flight
                                and _wants_reasoning_on(self, model)
                                and getattr(slot, "_reasoning_on", None) is False
                            )
                        )
                        if _mismatch:
                            if _waiter_pass < 2:
                                _retry_waiter = True
                            elif not _same_model:
                                raise RuntimeError(
                                    f"Shared slot for '{model}' was reassigned during startup."
                                )
                        if not _retry_waiter and pin and not getattr(slot, "pinned", False):
                            slot.set_pinned(True)
                            slot._idle_timeout = None
                    if _retry_waiter:
                        continue

                slot.touch()
                clear_reasoning_override(self, model)
                return slot.port
            except BaseException:
                if _owned_gen is not None and not _slot_aborted(_owned_gen):
                    if (
                        getattr(slot, "_loading", False)
                        or getattr(slot, "model", None) is not None
                        or getattr(slot, "process", None) is not None
                    ):
                        try:
                            await _kill_slot_async(slot)
                        finally:
                            if not _slot_aborted(_owned_gen) and getattr(slot, "_loading", False):
                                _reset_leaked_slot()
                raise
            finally:
                if (
                    _owned_gen is not None
                    and not _slot_aborted(_owned_gen)
                    and getattr(slot, "_loading", False)
                ):
                    _reset_leaked_slot()
        raise RuntimeError(f"Failed to load '{model}' after 3 waiter retries.")

    async def upgrade_port_to_vision(self, port: int) -> bool:
        """STEER-IMAGE (2026-10-06, live T2): a mid-run image steer can
        arrive at a slot loaded WITHOUT the projector (the image plan said
        "no images" at run start). SURGICAL: kill + restart THE SAME SLOT
        so the port stays stable — going through ensure_loaded(model)
        relocated the model to another free slot and orphaned the port
        every caller holds (retest #2/#3: the duo POSTs kept hitting the
        dead port). False = port unknown, already vision-capable, or
        mid-load. H2 (deep audit): locate + kill + claim run under the
        manager lock so a concurrent ensure_loaded/prefetch cannot
        interleave; the start + wait run outside it (same pattern as
        ensure_loaded).
        """
        _upgrade_gen = 0
        async with self._lock:
            _slot = None
            for _s in self._slots:
                if getattr(_s, "port", None) == port and _s.model:
                    _slot = _s
                    break
            if _slot is None or getattr(_slot, "_loading", False):
                return False
            if getattr(_slot, "_vision", False):
                return True
            _model = _slot.model
            if not _model:
                return False
            _ctx = int(getattr(_slot, "_num_ctx", 0) or 0) or CONTEXT_SIZE_DEFAULT
            _was_pinned = bool(_slot.pinned)
            _n_parallel = int(getattr(_slot, "_n_parallel", 1) or 1)
            # Claim-for-kill under lock so no concurrent caller grabs _slot while killing off-lock.
            _slot._lifecycle_gen = int(getattr(_slot, "_lifecycle_gen", 0)) + 1
            _slot._loading = True
            _slot.model = None
        await self._kill_claimed_slot(_slot)
        async with self._lock:
            if _slot.model is not None or getattr(_slot, "_loading", False):
                return False
            _upgrade_gen = int(getattr(_slot, "_lifecycle_gen", 0)) + 1
            _slot._lifecycle_gen = _upgrade_gen
            _slot._loading = True
            _slot.model = _model
            _slot._idle_timeout = None if _was_pinned else DEFAULT_IDLE_TIMEOUT_SECONDS
            _slot.set_pinned(_was_pinned)
            if hasattr(_slot, "_ready_event"):
                _slot._ready_event.clear()
        try:
            # H4 (deep audit): _start_process can raise BEFORE Popen
            # (VRAM preflight, DLL gate, missing GGUF) — without this guard
            # the slot stays _loading=True forever and every later request
            # hangs 240 s.
            await self._start_process(_slot, _model, _ctx, vision=True,
                                      n_parallel=_n_parallel, ctx_graceful=False)
            try:
                await asyncio.wait_for(_slot._ready_event.wait(), timeout=240.0)
            except asyncio.TimeoutError:
                await _kill_slot_async(_slot)
                raise RuntimeError(f"vision upgrade for port {port} timed out")
            if _slot.model is None:
                await _kill_slot_async(_slot)
                raise RuntimeError("slot died during the vision upgrade")
            _upgrade_gen = 0
            return True
        except Exception as _vu_err:
            if _upgrade_gen and getattr(_slot, "_lifecycle_gen", _upgrade_gen) == _upgrade_gen:
                await _kill_slot_async(_slot)
            logger.warning("vision upgrade start failed (%s) - slot freed", _vu_err)
            raise
        finally:
            if (
                _upgrade_gen
                and getattr(_slot, "_lifecycle_gen", _upgrade_gen) == _upgrade_gen
                and getattr(_slot, "_loading", False)
            ):
                _slot._loading = False
                _slot.model = None

    def _speculation_planned(self, model: str, *, include_external: bool = True) -> bool:
        """True when speculative decoding WILL run for this model (draft-mtp
        with the env switch on, or a DSpark/DFlash drafter in the profile).
        Uncertainty answers True: the mmap fallback is the known-good path
        (spec + eager load = Vulkan OOM, live 2026-10-24)."""
        try:
            _key = _strip_alias(model)
            _mtp = _key in _MTP_MODELS
            if not _mtp:
                try:
                    from model_configs.models_registry import is_mtp as _reg_mtp
                    _mtp = bool(_reg_mtp(model))
                except Exception:
                    _mtp = True   # registry unreadable: assume spec (safe path)
            if _mtp and os.environ.get("HIVEMIND_MTP_SPEC", "1") not in ("0", "false", "off"):
                try:
                    from .llama_config import _try_registry_mtp_draft as _reg_md
                    _mtp_draft_fn = _reg_md(_key)
                except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError):
                    _mtp_draft_fn = None
                if _mtp_draft_fn:
                    if not include_external:
                        return False
                    if _find_external_drafter_path(_mtp_draft_fn) is None:
                        return False
                return True
            if not include_external:
                return False
            try:
                from .llama_config import (
                    _try_registry_dflash_draft as _df,
                    _try_registry_dspark_draft as _dd,
                )
                if _dd(_key) and os.environ.get("HIVEMIND_DSPARK_SPEC", "1") not in ("0", "false", "off"):
                    return True
                if _df(_key) and os.environ.get("HIVEMIND_DFLASH_SPEC", "1") not in ("0", "false", "off"):
                    return True
            except Exception:
                return True   # unreadable: assume spec
            return False
        except Exception:
            return True

    async def _start_process(self, slot: ModelSlot, model: str, num_ctx: int,
                             vision: bool = False, n_parallel: int = 1,
                             gpu_layers_override: Optional[int] = None,
                             ctx_graceful: bool = True,
                             moe_cache: bool = True):
        """Starts llama-server (or a profile-configured custom engine binary)."""
        # OUTSOURCED (split 4.1): slot claim + eviction sweep → _phase_claim().
        _claim = await _phase_claim(self, slot, model, num_ctx)
        gguf_path = _claim.gguf_path
        _evicted_here = _claim.evicted
        from backend.custom_engine import custom_engine_profile, start_custom_engine_process
        _ce_prof = custom_engine_profile(model)
        if _ce_prof.get("server_bin"):
            await start_custom_engine_process(
                self, slot, model, gguf_path, num_ctx, n_parallel, _ce_prof,
                vision=vision,
            )
            return
        # OUTSOURCED (split 4.2): build check + flags/threads config → _phase_flags().
        _flags = await _phase_flags(self, model, gpu_layers_override)
        _gpu_layers = _flags.gpu_layers
        _fit_supported = _flags.fit_supported
        _fit_target = _flags.fit_target
        _def_threads = _flags.def_threads
        _def_threads_batch = _flags.def_threads_batch
        _model_base = _flags.model_base
        cmd = [
            str(LLAMA_BIN),
            "--model",        str(gguf_path),
            "--port",         str(slot.port),
            "--ctx-size",     str(num_ctx),
        ]
        if _gpu_layers is not None and not _fit_supported:
            cmd += ["--n-gpu-layers", str(_gpu_layers)]
        # MOE-UBATCH-RAISE (35B lever 3, 2026-11-12): the settings baseline
        # (duo_ubatch, shipped 256) is raised per model by the profile
        # "ubatch" key or the duo_ubatch_moe setting — MoE models only, and
        # only when the VRAM pre-flight still fits the larger compute
        # buffer (the surcharge rides into can_fit below via
        # _ub_extra_delta_mib; the pre-flight is the hard gate either way).
        _ub_base = int(LLAMA_UBATCH)
        _ub_eff, _ub_src = resolve_model_ubatch(model, _ub_base,
                                                _moe_ubatch_setting())
        _ub_extra_delta_mib = 0.0
        if _ub_eff > _ub_base and GPU_BACKEND != "cpu":
            _ub_extra_delta_mib = (ubatch_extra_mib(_ub_eff)
                                   - ubatch_extra_mib(_ub_base))
            # The pre-flight in _phase_preflight_and_spawn owns the decision:
            # it runs after peer eviction / reclaim waits and honors
            # vram_preflight_gate. A local can_fit here saw transient pressure
            # before those steps and fell back to 256 for no reason.
            logger.info(
                "[MOE-UBATCH] %s: ubatch %d -> %d (%s), +%.0f MiB compute "
                "buffer — deferred to pre-flight",
                model, _ub_base, _ub_eff, _ub_src, _ub_extra_delta_mib,
            )
        # UBATCH-VRAM-NOTE (audit 2026-10-30): the VRAM pre-flight does NOT
        # model the ubatch compute buffer. Measured on the 35B MoE: ub 512
        # stays at ~5.5 GiB dedicated (no growth vs 256), but ub 1024 spilled
        # into shared memory (80 -> 340 MiB) and 2048 peaked at 2348 MiB.
        # So values above 512 are allowed but called out once per load.
        if _ub_eff > 1024:
            logger.warning(
                "[LOAD-DIAG] effective ubatch=%d > 1024: the compute buffer grows past "
                "what the measured band covers (+145 MiB dedicated at 1024 vs 512, "
                "+2348 MiB shared at 2048). The VRAM pre-flight adds a "
                "0.28 MiB/ubatch surcharge above 256, but 2048 spilled hard.",
                _ub_eff,
            )
        _fa_on = True
        try:
            from model_configs.models_registry import get_flash_attn as _gfa
            _fa_pref = _gfa(_strip_alias(model))
            if _fa_pref is not None:
                _fa_on = bool(_fa_pref)
        except (ImportError, AttributeError, TypeError, ValueError):
            _fa_on = True
        if not _fa_on:
            logger.info("--flash-attn off for %s (profile override; KV cache forced to f16)", model)
        cmd += [
            "--parallel",     str(max(1, n_parallel)),
            "--flash-attn",   "on" if _fa_on else "off",
            "--batch-size",   str(max(1024, _ub_eff)),
            "--ubatch-size",  str(_ub_eff),
            "--threads",      str(_def_threads),
            "--threads-batch",str(_def_threads_batch),
            "--split-mode",   "none",
        ]
        if _fit_supported:
            cmd += ["--fit", "on"]
            if _fit_target > 0:
                cmd += ["--fit-target", str(_fit_target)]
            logger.info(
                "--fit on%s (--n-gpu-layers omitted, layers/ctx sized to VRAM)",
                f", target={_fit_target}MiB" if _fit_target else "")
        elif await _help_supports("--fit"):
            # llama-server b12001+ defaults --fit to 'on' when omitted; pass
            # --fit off explicitly so pinned/drafter/MoE loads avoid the ~1.1s abort.
            cmd += ["--fit", "off"]
            logger.info("--fit off (binary default overridden)")

        _eff_cache_ram = int(CACHE_RAM_MIB)
        if CACHE_RAM_MIB > 0:
            try:
                from model_configs.models_registry import get_cache_ram_mib as _gcr
                _prof_cr = _gcr(_strip_alias(model))
                if _prof_cr is not None and _prof_cr > _eff_cache_ram:
                    _eff_cache_ram = int(_prof_cr)
            except (ImportError, AttributeError, TypeError, ValueError):
                pass

        # CACHE-BUDGET-WARN (2026-10-30): the prompt-cache entry grows with
        # the context and is ~18 KiB per token. If --cache-ram cannot hold
        # the entry the run will reach at its compression threshold, every
        # compression turns into a full re-prefill (measured 9-11 min each).
        try:
            from context.ctx_guard import (cache_ram_required_mib as _crm,
                                           resolve_compress_threshold as _rct)
            _floor = float(os.environ.get("HIVEMIND_COMPRESS_FLOOR", "0.70") or 0.70)
            _thr = _rct(ctx_tokens=int(num_ctx or 0), num_predict=4096,
                        auto_floor=_floor, overflow_reserve=1024)
            _need_cache = _crm(_thr)
            if _eff_cache_ram < _need_cache:
                logger.warning(
                    "[CACHE-RAM] %d MiB < %d MiB needed for ctx %d "
                    "(compression at %d tokens, ~18 KiB/token): every compression "
                    "will re-prefill the whole prompt. Raise llama_cache_ram_mib "
                    "or lower the coder ctx.",
                    _eff_cache_ram, _need_cache, int(num_ctx or 0), _thr,
                )
        except (ImportError, ValueError, TypeError) as _cb_err:
            logger.debug("cache-budget check skipped: %s", _cb_err)

        if CACHE_REUSE and int(CACHE_REUSE) > 0:
            cmd += ["--cache-reuse", str(int(CACHE_REUSE))]
            logger.info("Prompt cache reuse active: --cache-reuse %d", int(CACHE_REUSE))

        # ── HOST-RAM-CAP (2026-10-14): bound host RAM prompt cache & checkpoints.
        if CACHE_RAM_MIB >= 0:
            cmd += ["--cache-ram", str(int(CACHE_RAM_MIB))]
            if CACHE_RAM_MIB > 0 and _eff_cache_ram != int(CACHE_RAM_MIB):
                cmd[cmd.index("--cache-ram") + 1] = str(_eff_cache_ram)
                logger.info("Profile prompt cache override: --cache-ram %d MiB (global %d MiB)",
                            _eff_cache_ram, int(CACHE_RAM_MIB))
        if CTX_CHECKPOINTS >= 0:
            cmd += ["--ctx-checkpoints", str(int(CTX_CHECKPOINTS))]
            logger.info(
                "Host-RAM caps active: --cache-ram %d MiB, --ctx-checkpoints %d (defaults were 8192/32)",
                _eff_cache_ram if CACHE_RAM_MIB > 0 else int(CACHE_RAM_MIB),
                int(CTX_CHECKPOINTS),
            )

        # ── --device Flag (Vulkan-Device-Auswahl) ────────────────────────────
        _all_flags_uncached = (
            type(self)._device_flag_supported is None
            or type(self)._kv_flag_supported is None
            or type(self)._load_mode_supported is None
        )
        # OUTSOURCED (split 4.3): capability probes → _phase_capabilities().
        _caps = await _phase_capabilities(self, cmd, _all_flags_uncached)
        cmd = _caps.cmd
        _load_mode = _caps.load_mode
        _load_mode_cfg: dict | None = None
        if type(self)._load_mode_supported:
            _spec_planned = self._speculation_planned(model)
            _mlock_now = _llama_cfg.MLOCK_MODEL
            _profile_lm = ""
            try:
                from model_configs.models_registry import get_profile as _gp_lm
                _profile_lm = str((_gp_lm(model) or {}).get("load_mode") or "").strip().lower()
            except (ImportError, AttributeError, TypeError, ValueError):
                _profile_lm = ""
            # LARGE-MOE MLOCK SKIP (2026-11-12): for a large MoE GGUF the
            # global llama_mlock setting no longer forces mmap+mlock (the
            # profile override below still does, explicitly). One-time clear
            # warning so the behavior change is visible in the log.
            _large_moe = (is_large_moe_gguf(model)
                          and _mlock_skip_large_moe_enabled())
            if _large_moe and _mlock_now and not getattr(type(self), "_large_moe_mlock_warned", False):
                type(self)._large_moe_mlock_warned = True
                logger.warning(
                    "[LARGE-MOE-MLOCK] llama_mlock=true is NOT forced into "
                    "--load-mode mmap+mlock for '%s' (MoE GGUF > %.0f GB): the "
                    "locked expert pages page in from NVMe and measure up to "
                    "4.7x slower decode than load-mode none. Falling through "
                    "to the model profile / RAM guard (none or plain mmap). "
                    "Set llama_mlock_skip_large_moe=false in settings.json to "
                    "restore the old behavior, or set \"load_mode\" in the "
                    "model profile to pin a mode explicitly.",
                    model, LARGE_MOE_MLOCK_SKIP_GB,
                )
            # RESOLVER-ONE (2026-10-28): the full decision (SPEC+NONE guard,
            # mlock intent, profile override, RAM-GUARD) lives in the pure
            # module function - unit-tested, one place for both load paths.
            _moe_cpu_offload = False
            try:
                from .llama_config import (
                    detect_moe_count as _detect_moe_lm,
                    is_moe_model as _moe_model_flag,
                )
                _moe_cpu_offload = (
                    _moe_model_flag(model)
                    and int(_detect_moe_lm(model) or 0) > 0
                    and _mlock_skip_large_moe_enabled()
                )
            except (ImportError, AttributeError, TypeError, ValueError, OSError):
                _moe_cpu_offload = False
            _load_mode = _resolve_load_mode(
                model, spec_planned=_spec_planned, mlock_now=_mlock_now,
                profile_lm=_profile_lm, free_ram_gb=_free_ram_gb(),
                large_moe=_large_moe, moe_cpu_offload=_moe_cpu_offload)
            if _load_mode == _profile_lm and _profile_lm:
                # LOAD-MODE-OVERRIDE (2026-10-28, speed bench): mmap costs 4.7x
                # decode on the 35B (llama-bench tg128: 2.92 t/s with mmap+mlock
                # vs 13.77 t/s with load-mode none) - the expert pages page in
                # from NVMe under RAM pressure. A model profile can force a load
                # mode explicitly; with the slot exclusive the eager upload fits
                # the device (PRE-FLIGHT checks the fit per load).
                logger.info("--load-mode %s via profile override (model=%s)",
                            _load_mode, model)
            else:
                _lm_note = (
                    "; profile=none downgraded by RAM guard"
                    if _profile_lm == "none" and _load_mode == "mmap"
                    else ""
                )
                logger.info("--load-mode %s (mlock=%s, spec=%s%s)",
                            _load_mode, bool(_mlock_now), _spec_planned, _lm_note)
            # PROCESS-COUNT GUARD (2026-10-30, audit): llama_preflight
            # documents "no second llama process alongside" but nothing in
            # the engine ever called it - the check was test-only. Enforced
            # here for load_mode none, the freeze scenario: a none load
            # commits the FULL model as private memory, and stacked commits
            # (engine slot + foreign llama processes) pagged a 32 GB machine
            # on 2026-10-28. WARNING only, never a hard block: the count
            # query cannot tell the manager's own slot processes from
            # foreign ones, so refusing would forbid ordinary multi-slot
            # none loads (profiles like APEX-Mini ship load_mode none).
            if _load_mode == "none":
                try:
                    from backend.llama_preflight import llama_process_count as _lpc
                    _llama_procs = await asyncio.to_thread(_lpc)
                except (ImportError, OSError):
                    _llama_procs = -1
                if _llama_procs != 0:
                    _proc_state = ("UNKNOWN (process query failed - fail-closed)"
                                   if _llama_procs < 0 else
                                   f"{_llama_procs} llama-server/bench process(es) "
                                   f"already running")
                    logger.warning(
                        "[PROCESS-GUARD] load-mode none for %s while %s - none "
                        "commits the FULL model as private memory; stacked "
                        "commits froze this box on 2026-10-28. Continuing "
                        "(the manager itself may run several slots); evict "
                        "peers or switch the profile load_mode if RAM runs low.",
                        model, _proc_state,
                    )
            # MEMLOCK-GUARD (2026-09-19): Docker default RLIMIT_MEMLOCK is
            # 64 MiB — llama.cpp fails the model load when it cannot lock
            # the weights. One-time warning; fix via --ulimit memlock=-1 in
            # docker run or llama_mlock=false in settings.
            if _load_mode == "mmap+mlock" and os.name != "nt":
                # LINUX-MTP-MMAP-FALLBACK (2026-11-13): on Linux containers/Colab,
                # spec_planned forces mmap+mlock even when llama_mlock=false or
                # RLIMIT_MEMLOCK is tiny (e.g. 64 MiB), risking memlock/RAM-OOM on
                # 20GB+ MoE models. Plain mmap avoids both --load-mode none (MTP
                # crash guard) and locking gigabytes into RAM.
                _memlock_too_small = False
                try:
                    import resource as _res
                    _soft_ml, _ = _res.getrlimit(_res.RLIMIT_MEMLOCK)
                    if 0 <= _soft_ml < 512 * 1024 * 1024:
                        _memlock_too_small = True
                except (ImportError, OSError, ValueError):
                    pass
                if (not _mlock_now and _spec_planned) or _memlock_too_small:
                    _load_mode = "mmap"
                    logger.info(
                        "[MEMLOCK-GUARD] Linux downgrade mmap+mlock -> mmap for '%s' "
                        "(mlock=%s, small_rlimit=%s)",
                        model, bool(_mlock_now), _memlock_too_small,
                    )
                elif not getattr(type(self), "_memlock_warned", False):
                    type(self)._memlock_warned = True
                    logger.warning(
                        "mlock enabled on Linux — needs RLIMIT_MEMLOCK (docker run: "
                        "--ulimit memlock=-1). If the model load dies on mmap/mlock, "
                        "set llama_mlock=false in settings."
                    )
            cmd += ["--load-mode", _load_mode]
            _lazy_mode = ""
            try:
                from model_configs.models_registry import get_lazy_mode as _get_lazy_mode
                _lazy_mode = _get_lazy_mode(model) or ""
            except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError):
                _lazy_mode = ""
            _load_mode_cfg = {
                "load_mode_supported": True,
                "profile_lm": _profile_lm,
                "mlock_now": bool(_mlock_now),
                "large_moe": bool(_large_moe),
                "moe_cpu_offload": bool(_moe_cpu_offload),
                "mtp_planned": self._speculation_planned(model, include_external=False),
                "lazy_mode": _lazy_mode,
            }
            if not _lazy_mode and _load_mode.startswith("mmap") and not _large_moe:
                _lazy_mode = "off"
            if _lazy_mode and await _help_supports("--lazy-mode"):
                cmd += ["--lazy-mode", _lazy_mode]
                logger.info("--lazy-mode %s (load_mode=%s, large_moe=%s)",
                            _lazy_mode, _load_mode, bool(_large_moe))
            # log line already emitted above (profile-override vs normal path)
        elif (type(self)._binary_build_number or 0) >= NO_MMAP_MIN_BUILD:
            cmd += ["--no-mmap"]
            logger.info("--no-mmap aktiv (Build %d >= %d, Windows-Vulkan mmap-Fix)",
                        type(self)._binary_build_number or 0, NO_MMAP_MIN_BUILD)

        # OUTSOURCED (split 4.4): MoE expert offload + cache flags → _phase_moe().
        _moe = await _phase_moe(self, slot, cmd, model, num_ctx, moe_cache,
                                _def_threads, _def_threads_batch,
                                gpu_layers=_gpu_layers, gguf_path=gguf_path,
                                extra_reserved_mib=_ub_extra_delta_mib,
                                vision=vision)
        cmd = _moe.cmd
        _moe_cache_used = _moe.moe_cache_used
        # The MoE-UBATCH-RAISE compute-buffer surcharge rides into the same
        # pre-flight `extra_needed_mib` as the expert cache: can_fit already
        # adds ubatch_extra_mib(settings baseline), so only the DELTA to the
        # raised per-model ubatch is extra here.
        _fit_extra_mib = (
            float(_moe_cache_used)
            + float(_ub_extra_delta_mib)
            + float(getattr(_moe, "all_gpu_extra_mib", 0.0) or 0.0)
        )
        # OUTSOURCED (split 4.5): MTP/registry-config/reasoning/mmproj/jinja flags →
        # _phase_model_flags().
        _mf = await _phase_model_flags(self, cmd, model, _model_base, gguf_path, vision)
        cmd = _mf.cmd
        _mmproj_resolved = _mf.mmproj_resolved
        # OUTSOURCED (split 4.6): pre-flight VRAM gate + spawn + wait-ready →
        # _phase_preflight_and_spawn().
        _sp = await _phase_preflight_and_spawn(
            self, slot, cmd, model, gguf_path, num_ctx, vision, n_parallel,
            ctx_graceful, _model_base, _load_mode, _mmproj_resolved,
            _fit_extra_mib, _evicted_here,
            ub_base=_ub_base, ub_eff=_ub_eff, ub_src=_ub_src,
            ub_delta_mib=_ub_extra_delta_mib,
            load_mode_cfg=_load_mode_cfg,
        )
        num_ctx = _sp.num_ctx
