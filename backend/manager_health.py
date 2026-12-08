# -*- coding: utf-8 -*-
"""LlamaHealthMixin — methods extracted from LlamaServerManager (M3c)."""
from __future__ import annotations

from typing import Optional, TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from .llama_slots import ModelSlot
from .llama_manager_utils import (
    VRAM_BUDGET_GB,
    _kill_port_sync,
    _kill_slot_async,
    _nm,
    resolve_default_idle_timeout,
)
from .llama_vram_table import slot_effective_vram_gb, vram_of_with_ctx as _vram_of_ctx
import asyncio
from .llama_models import list_available_models
import os
import platform
import random
import re
import signal
import subprocess
import time
import logging
logger = logging.getLogger("llama_manager")


def _idle_evictable(slot, now: float) -> bool:
    """Idle-eviction predicate — one definition for the scan AND the
    pre-kill freshness re-check (the two copies drifted once already).
    `_loading` and in-flight slots are never evictable (a slot claimed
    after the scan or actively serving a request must not die mid-flight);
    `now` is monotonic, paired with the claim-time/touch stamps."""
    _in_flight = (
        slot.in_flight_active()
        if hasattr(slot, "in_flight_active")
        else int(getattr(slot, "in_flight", 0) or 0) > 0
    )
    return (slot.is_running and not slot.pinned
            and not getattr(slot, "_loading", False)
            and not _in_flight
            and slot._idle_timeout is not None
            and slot._idle_timeout >= 0
            and (now - slot.last_used) > slot._idle_timeout)


class LlamaHealthMixin:

    if TYPE_CHECKING:
        # Cross-mixin contract: bound on LlamaServerManager or sibling mixins.
        _slots: list[ModelSlot]
        _lock: asyncio.Lock
        _idle_task: Optional[asyncio.Task]
        _pending_prefetch: list[tuple[str, int]]
        _prefetch_tasks: set[asyncio.Task]
        _shared_http_client: Optional[httpx.AsyncClient]

        def _metric_inc(self, key: str, amount: int = 1) -> None: ...
        def _prune_prefetch_tasks(self) -> None: ...
        def _get_shared_http_client(self) -> httpx.AsyncClient: ...
        def _find_loaded_sync(self, model: str) -> Optional[ModelSlot]: ...
        async def _port_alive(self, port: int) -> bool: ...
        async def _find_loaded(self, model: str, *, lock_held: bool = False) -> Optional[ModelSlot]: ...
        async def _trigger_pending_prefetch(self) -> None: ...

    def start_idle_monitor(self):
        if self._idle_task is None or self._idle_task.done():
            self._idle_task = asyncio.create_task(self._idle_monitor())

    async def _idle_monitor(self):
        while True:
            try:
                await asyncio.sleep(30 + random.uniform(0.0, 5.0))
                # MONOTONIC (audit A3): pairs with touch()/load stamps — a
                # wall-clock (NTP) jump used to mass-evict unpinned slots.
                now = time.monotonic()
                # LOCK-HELD-KILL (audit A5): _kill_slot_async awaits a blocking
                # kill of up to ~10 s. Under the manager lock that stalled
                # EVERY load/evict/touch for the whole duration. Scan under
                # the lock (cheap), kill outside it.
                _to_evict = []
                async with self._lock:
                    for slot in self._slots:
                        try:
                            if _idle_evictable(slot, now):
                                _to_evict.append(slot)
                        except Exception as e:
                            logger.warning("[idle_monitor] slot %s scan failed: %s", slot.slot_id, e)
                            continue
                    await self._trigger_pending_prefetch()
                for slot in _to_evict:
                    try:
                        _evict_claimed = False
                        _evict_model = slot.model
                        async with self._lock:
                            if _idle_evictable(slot, time.monotonic()):
                                slot._lifecycle_gen = int(getattr(slot, "_lifecycle_gen", 0)) + 1
                                slot._loading = True
                                slot.model = None
                                self._metric_inc("evictions_total")
                                self._metric_inc("evictions_idle")
                                _evict_claimed = True
                        if _evict_claimed:
                            logger.info(f"Idle-Evicting {_evict_model} (slot {slot.slot_id})")
                            try:
                                await _kill_slot_async(slot)
                            finally:
                                if getattr(slot, "_loading", False) and slot.model is None:
                                    slot._loading = False
                        else:
                            logger.info(
                                "[idle_monitor] slot %s touched again between scan and kill - not evicting",
                                slot.slot_id)
                    except Exception as e:
                        logger.warning("[idle_monitor] slot %s eviction failed: %s", slot.slot_id, e)
                        continue
            except asyncio.CancelledError:
                logger.info("[idle_monitor] cancelled, exiting")
                break
            except Exception as e:
                logger.error("[idle_monitor] iteration failed: %s — continuing in 60s", e)
                await asyncio.sleep(60.0)

    async def shutdown(self):
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(self._idle_task), timeout=2.0)
            except (Exception, asyncio.CancelledError):
                pass
        self._prune_prefetch_tasks()
        if self._prefetch_tasks:
            _tasks = tuple(self._prefetch_tasks)
            for t in _tasks:
                t.cancel()
            await asyncio.gather(*_tasks, return_exceptions=True)
            self._prefetch_tasks.clear()
        self._pending_prefetch.clear()
        for slot in self._slots:
            await _kill_slot_async(slot)
        client = self._shared_http_client
        self._shared_http_client = None
        if hasattr(self, "_shared_http_client_loop"):
            self._shared_http_client_loop = None
        if client is not None and not client.is_closed:
            try:
                await client.aclose()
            except Exception as exc:
                logger.debug("client close during shutdown failed: %s", exc)

    async def touch_if_loaded(self, model: str) -> bool:


        async with self._lock:
            for slot in self._slots:
                if _nm(slot.model) == _nm(model) and slot.is_running and not slot._loading:
                    slot.touch()
                    return True
        return False

    async def unpin(self, model: str, keep_alive_seconds: Optional[float] = None):
        slot = await self._find_loaded(model)
        if slot:
            _idle_to = (
                resolve_default_idle_timeout()
                if keep_alive_seconds is None
                else (None if float(keep_alive_seconds) < 0 else float(keep_alive_seconds))
            )
            async with self._lock:
                if _nm(slot.model) == _nm(model):
                    slot.pinned        = False
                    if hasattr(slot, "pinned_at"):
                        slot.pinned_at = 0.0
                    slot._idle_timeout = _idle_to
                    if hasattr(slot, "touch"):
                        slot.touch()

    def get_port_for(self, model: str) -> Optional[int]:
        slot = self._find_loaded_sync(model)
        if slot and (slot.is_running or slot._loading):
            return slot.port
        return None

    async def list_loaded(self) -> list[dict]:


        async with self._lock:
            live = []
            orphan_candidates = []
            for s in self._slots:
                if not s.model:
                    continue
                if s.is_running or s._loading:
                    live.append({"name": s.model, "model": s.model, "port": s.port,
                                 "pinned": s.pinned, "loaded_at": s.loaded_at, "loading": s._loading})
                else:
                    orphan_candidates.append((s.model, s.port, s.pinned, s.loaded_at))

        if not orphan_candidates:
            return live

        checks = await asyncio.gather(
            *[self._port_alive(port) for _, port, _, _ in orphan_candidates],
            return_exceptions=False
        )
        for (model, port, pinned, loaded_at), alive in zip(orphan_candidates, checks):
            if alive:
                live.append({"name": model, "model": model, "port": port,
                             "pinned": pinned, "loaded_at": loaded_at, "loading": False})
        return live

    async def force_kill_all(self, include_foreign: bool = False) -> dict:
        '''Kill OUR llama-servers.

        PID-TRACKED (2026-11-02): the old version ran `taskkill /IM
        llama-server.exe` (POSIX: `pkill -f llama-server`), which also kills
        every other llama-server on the machine - LM Studio, another
        HiveMind install, a manual test. It now kills the PIDs this manager
        started; the name-wide sweep only runs on an explicit request
        (`include_foreign=True`, e.g. phone `/purge all`).
        '''
        # Wake any in-flight wait_ready() loops and advance their lifecycle
        # generation before killing processes so they release _vulkan_init_sem
        # immediately rather than spinning the remaining 240s after process=None.
        for _s in self._slots:
            if hasattr(_s, "abort_wait"):
                _s.abort_wait()
            else:
                _s._lifecycle_gen = int(getattr(_s, "_lifecycle_gen", 0)) + 1

        killed = []
        _own_pids = []
        for _s in self._slots:
            _proc = getattr(_s, "process", None)
            if _proc is not None and _proc.poll() is not None:
                continue
            _pid = getattr(_proc, "pid", None)
            if _pid:
                _own_pids.append(int(_pid))

        for _pid in _own_pids:
            try:
                if platform.system() == "Windows":
                    await asyncio.to_thread(
                        subprocess.run, ["taskkill", "/F", "/T", "/PID", str(_pid)],
                        capture_output=True, text=True, timeout=10,
                        encoding="utf-8", errors="replace")
                else:
                    _sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
                    _killpg = getattr(os, "killpg", None)
                    _getpgid = getattr(os, "getpgid", None)
                    _getpgrp = getattr(os, "getpgrp", None)
                    _killed_pg = False
                    if callable(_killpg) and callable(_getpgid) and callable(_getpgrp):
                        try:
                            _pgid = _getpgid(int(_pid))
                            if isinstance(_pgid, int) and _pgid > 0 and _pgid != _getpgrp():
                                _killpg(_pgid, _sigkill)
                                _killed_pg = True
                        except OSError:
                            _killed_pg = False
                    if not _killed_pg:
                        os.kill(int(_pid), _sigkill)
                killed.append(f"pid:{_pid}")
            except Exception as _e:      # already gone / no permission
                logger.debug("force_kill_all: pid %s not killed (%s)", _pid, _e)

        # Also sweep any untracked orphan llama-server processes listening on
        # THIS manager's own slot ports (e.g. after a restart before adoption).
        for _s in self._slots:
            _sp = getattr(_s, "port", None)
            if _sp and getattr(_s, "process", None) is None:
                try:
                    if await self._port_alive(int(_sp)):
                        await asyncio.to_thread(_kill_port_sync, int(_sp))
                        killed.append(f"port:{_sp}")
                except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError) as _pe:
                    logger.debug("force_kill_all: port %s cleanup skipped (%s)", _sp, _pe)

        if include_foreign:
            try:
                from backend.custom_engine import allowed_engine_bin_stems
                _extra_stems = sorted(s for s in allowed_engine_bin_stems() if s != "llama-server")
            except (ImportError, AttributeError):
                _extra_stems = []
            if platform.system() == "Windows":
                try:
                    r = await asyncio.to_thread(
                        subprocess.run,
                        ["taskkill", "/F", "/IM", "llama-server.exe", "/T"],
                        capture_output=True, text=True, timeout=10,
                        encoding="utf-8", errors="replace",
                    )
                    if r.returncode == 0:
                        killed.append("taskkill:llama-server.exe")
                        logger.info("force_kill_all: name-wide sweep OK (explicit)")
                except Exception as e:
                    logger.warning(f"force_kill_all: taskkill failed: {e}")
                for _stem in _extra_stems:
                    try:
                        _r2 = await asyncio.to_thread(
                            subprocess.run,
                            ["taskkill", "/F", "/IM", f"{_stem}.exe", "/T"],
                            capture_output=True, text=True, timeout=10,
                            encoding="utf-8", errors="replace",
                        )
                        if _r2.returncode == 0:
                            killed.append(f"taskkill:{_stem}.exe")
                    except (OSError, subprocess.SubprocessError):
                        pass
            else:
                def _pkill_cmd(name: str) -> list[str]:
                    # Linux /proc/<pid>/comm is max 15 bytes: use exact -x match
                    # for <=15-char names (e.g. "llama-server"), otherwise anchor
                    # -f to the executable basename so editors/shells with the
                    # name in arguments are never killed.
                    if len(name) <= 15:
                        return ["pkill", "-9", "-x", name]
                    return ["pkill", "-9", "-f", rf"(^|/){re.escape(name)}([[:space:]]|$)"]

                try:
                    await asyncio.to_thread(
                        subprocess.run, _pkill_cmd("llama-server"),
                        timeout=5)
                    killed.append("pkill:llama-server")
                except Exception:    # pkill missing/denied: the HTTP path still runs
                    logger.debug("force_kill_all: pkill unavailable")
                for _stem in _extra_stems:
                    try:
                        await asyncio.to_thread(
                            subprocess.run, _pkill_cmd(_stem),
                            timeout=5)
                        killed.append(f"pkill:{_stem}")
                    except (OSError, subprocess.SubprocessError):
                        pass

        c = self._get_shared_http_client()
        for s in self._slots:
            # AttributeError: the shared client is already released (shutdown raced).
            try:
                await c.post(f"http://127.0.0.1:{s.port}/shutdown")
                killed.append(f"http_shutdown:{s.port}")
            except (httpx.HTTPError, RuntimeError, OSError, AttributeError) as exc:
                logger.debug("HTTP shutdown of slot port %s failed: %s", s.port, exc)

        self._prune_prefetch_tasks()
        if self._prefetch_tasks:
            _tasks = tuple(self._prefetch_tasks)
            for t in _tasks:
                t.cancel()
            await asyncio.gather(*_tasks, return_exceptions=True)

        def _reset_slot_state(s) -> None:
            s.process  = None
            s.model    = None
            s._loading = False
            # EVENT-WAKE (audit 2026-11-03 + Wave2 C9): wake existing
            # waiters on the old Event, then swap in a fresh unset Event so
            # no future load can hit a stale set event.
            s._ready_event.set()
            s._ready_event = asyncio.Event()
            s.pinned   = False
            if hasattr(s, "pinned_at"):
                s.pinned_at = 0.0
            if hasattr(s, "_entry_load_seq"):
                s._entry_load_seq = None
            # A9d (audit 2026-11-03): a killed slot with in_flight > 0
            # stayed non-evictable forever; the only producer has no
            # finally, so the slot never came back.
            s.in_flight = 0
            s._orphan_port = None
            s._reported_vram_mib = 0.0

        to_kill = []
        async with self._lock:
            for s in self._slots:
                if hasattr(s, "abort_wait"):
                    s.abort_wait()
                else:
                    s._lifecycle_gen = int(getattr(s, "_lifecycle_gen", 0)) + 1
                if s.process is not None or getattr(s, "_orphan_port", None) is not None:
                    s._loading = True
                    s.model = None
                    to_kill.append(s)
                else:
                    _reset_slot_state(s)
            self._pending_prefetch = []
            self._prefetch_tasks.clear()

        idx = 0
        _kill_loop_done = False
        try:
            for idx, s in enumerate(to_kill):
                try:
                    await _kill_slot_async(s)
                except (OSError, RuntimeError, TimeoutError) as _ke:
                    logger.debug("force_kill_all: slot %s kill failed: %s", getattr(s, "slot_id", "?"), _ke)
            _kill_loop_done = True
        finally:
            if not _kill_loop_done:
                for rem in to_kill[idx:]:
                    rem._loading = False

        if to_kill:
            async with self._lock:
                for s in to_kill:
                    if s.model is not None:
                        continue
                    _reset_slot_state(s)
        logger.info(f"force_kill_all finished. Actions: {killed}")
        return {"ok": True, "killed": killed}

    def list_all_models(self) -> list[dict]:
        return [{"name": m} for m in list_available_models()]

    def vram_status(self) -> dict:


        slots_info = []
        total_vram = 0.0
        for s in self._slots:
            if not s.model:
                continue
            vram = slot_effective_vram_gb(s, vram_fn=_vram_of_ctx)
            total_vram += vram
            slots_info.append({
                "slot_id":    s.slot_id,
                "port":       s.port,
                "model":      s.model,
                "vram_gb":    vram,
                "running":    s.is_running,
                "loading":    s._loading,
                "pinned":     s.pinned,
                "last_used":  s.last_used,
                "n_parallel": s._n_parallel,
            })
        return {
            "slots":      slots_info,
            "total_gb":   round(total_vram, 2),
            "budget_gb":  VRAM_BUDGET_GB,
            "free_gb":    round(max(0.0, VRAM_BUDGET_GB - total_vram), 2),
        }
