


from __future__ import annotations

import asyncio
import httpx
import logging
from typing import Optional


# ── Cross-Platform: CREATE_NO_WINDOW only exists on Windows ──
# On Linux/macOS, subprocess has no CREATE_NO_WINDOW attribute.
# Use 0 (no flags) as fallback so the same code runs everywhere.

from .llama_config import (
    MAX_SLOTS,
)

logger = logging.getLogger("llama_manager")
from .manager_load import LlamaLoadMixin
from .manager_evict import LlamaEvictMixin
from .manager_process import LlamaProcessMixin
from .manager_prefetch import LlamaPrefetchMixin
from .manager_health import LlamaHealthMixin

from .llama_slots import ModelSlot

















# ── Slot ──────────────────────────────────────────────────────────────────────



# ── Manager ───────────────────────────────────────────────────────────────────



class LlamaServerManager(LlamaLoadMixin, LlamaEvictMixin, LlamaProcessMixin,
                          LlamaPrefetchMixin, LlamaHealthMixin):

    _kv_flag_supported: bool | None = None
    _moe_flag_supported: bool | None = None
    _dspark_flag_supported: bool | None = None
    _load_mode_supported: bool | None = None
    _device_flag_supported: bool | None = None
    _backend_devices_ok: bool | None = None
    _backend_dlls_ok: bool | None = None
    _reasoning_override: dict[str, bool] | None = None
    _binary_build_number: int | None = None
    def __init__(self):
        self._slots: list[ModelSlot]        = [ModelSlot(i) for i in range(MAX_SLOTS)]
        self._lock                          = asyncio.Lock()
        self._idle_task: Optional[asyncio.Task] = None
        self._pending_prefetch: list[tuple[str, int]] = []
        self._prefetch_tasks: set[asyncio.Task] = set()
        self._planner_critical_phase: bool = False
        self._vulkan_init_sem               = asyncio.Semaphore(1)
        self._shared_http_client: Optional[httpx.AsyncClient] = None
        self._shared_http_client_loop: Optional[asyncio.AbstractEventLoop] = None
        self._last_orphan_scan_ts: float = 0.0
        self._telemetry: dict[str, int] = {
            "evictions_total": 0,
            "evictions_manual": 0,
            "evictions_lru": 0,
            "evictions_idle": 0,
            "evictions_ctx_reload": 0,
            "evictions_parallel_reload": 0,
            "evictions_preflight": 0,
            "orphan_rehabilitations": 0,
            "startup_orphan_rehabilitations": 0,
            "prefetch_enqueued": 0,
            "prefetch_dequeued": 0,
            "prefetch_failures": 0,
        }














    # ── Public API ────────────────────────────────────────────────────────────

    def get_slot_by_port(self, port: int):
        """Slot for a running server port, or None.

        VISION TRUTH (2026-10-04): callers (duo image gate) need the slot's
        /props-derived state (vision_active), which ensure_loaded's int port
        return value cannot carry.
        """
        for _s in self._slots:
            if _s.port == port and _s.is_running:
                return _s
        return None













    # ── Interne Helpers ───────────────────────────────────────────────────────



















# ── Singleton ─────────────────────────────────────────────────────────────────
manager = LlamaServerManager()