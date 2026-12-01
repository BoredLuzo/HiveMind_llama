# -*- coding: utf-8 -*-
"""Regression tests for Performance Batch A (C1-04, B1-03, C2-05, D2-03, C1-07, C3-03).

Run: python tests/test_perf_batch_a.py
"""
from __future__ import annotations

import asyncio
import io
import sys
import tempfile
import threading
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=False, style="summary")
check = h.check


# ── C1-04: _load_seq bumped only on real slot claim ─────────────────────────
def test_c1_04_load_seq_only_on_claim() -> None:
    from backend.llama_server_manager import LlamaServerManager
    from backend.llama_slots import ModelSlot

    mgr = LlamaServerManager.__new__(LlamaServerManager)
    mgr._lock = asyncio.Lock()
    mgr._vulkan_init_sem = asyncio.Semaphore(1)
    mgr._last_orphan_scan_ts = 1e18
    mgr._pending_prefetch = []
    mgr._prefetch_tasks = set()
    mgr._metrics = {}
    mgr._metric_inc = lambda *_a, **_kw: None
    mgr._shared_http_client = None
    mgr._load_seq = 0

    s0 = ModelSlot(slot_id=0)
    s0.model = "already:loaded"
    s0.process = mock.MagicMock()
    s0.process.poll.return_value = None
    s0._loading = False
    s0._num_ctx = 8192
    s0._n_parallel = 1
    s0._ready_event = asyncio.Event()
    s0._ready_event.set()

    s1 = ModelSlot(slot_id=1)
    s1._ready_event = asyncio.Event()
    mgr._slots = [s0, s1]
    mgr._port_alive = mock.AsyncMock(side_effect=lambda p: p in (s0.port, s1.port))

    async def _run():
        # 1. Cache hit on already-loaded model must NOT bump _load_seq
        with mock.patch("backend.manager_load.resolve_model_path", return_value=Path("fake.gguf")):
            p_hit = await mgr.ensure_loaded("already:loaded", num_ctx=8192)
        seq_after_hit = mgr._load_seq

        # 2. Same-model waiter on currently loading slot must NOT bump _load_seq
        s1.model = "loading:now"
        s1._loading = True
        s1._entry_load_seq = 5
        mgr._load_seq = 5
        s1._ready_event.clear()

        async def _finish_s1():
            await asyncio.sleep(0.02)
            s1.process = mock.MagicMock()
            s1.process.poll.return_value = None
            s1._loading = False
            s1._ready_event.set()

        t_fin = asyncio.create_task(_finish_s1())
        with mock.patch("backend.manager_load.resolve_model_path", return_value=Path("fake.gguf")):
            p_wait = await mgr.ensure_loaded("loading:now", num_ctx=8192)
        await t_fin
        seq_after_wait = mgr._load_seq

        # 3. Real new-slot claim DOES bump _load_seq and sets _entry_load_seq
        s2 = ModelSlot(slot_id=2)
        s2._ready_event = asyncio.Event()
        mgr._slots.append(s2)
        claimed, _gen = await mgr._claim_free_or_evict_slot("fresh:model", pin=False, idle_timeout=60.0)
        return p_hit, seq_after_hit, p_wait, seq_after_wait, claimed, mgr._load_seq

    p_hit, seq_hit, p_wait, seq_wait, claimed, seq_claim = asyncio.run(_run())
    check("C1-04a: ensure_loaded cache hit does NOT bump _load_seq",
          p_hit == s0.port and seq_hit == 0, f"port={p_hit} seq={seq_hit}")
    check("C1-04b: ensure_loaded same-model waiter does NOT bump _load_seq",
          p_wait == s1.port and seq_wait == 5, f"port={p_wait} seq={seq_wait}")
    check("C1-04c: real new-slot claim bumps _load_seq and binds _entry_load_seq",
          claimed is not None and seq_claim == 6 and claimed._entry_load_seq == 6,
          f"seq={seq_claim} entry={getattr(claimed, '_entry_load_seq', None)}")


# ── B1-03: prefill_ema flushed once per POST off-loop & outside port lock ──
def test_b1_03_prefill_ema_once_off_loop() -> None:
    import core.agentic_tool_loop as ATL

    ema_calls: list[tuple] = []
    lock_held_at_ema: list[bool] = []
    thread_ids: list[int] = []
    port_lock_state = {"locked": False}

    class _FakePortLock:
        async def __aenter__(self):
            port_lock_state["locked"] = True
            return self

        async def __aexit__(self, *a):
            port_lock_state["locked"] = False

    class _FakeResp:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class _FakeClient:
        def stream(self, *_a, **_kw):
            return _FakeResp()

    async def _fake_iter_sse(_resp):
        for i in range(4):
            yield {
                "choices": [{"delta": {"content": f"tok{i}"}, "finish_reason": "stop" if i == 3 else None}],
                "timings": {"prompt_n": 1000, "prompt_ms": 200.0 + i * 10.0, "predicted_per_second": 30.0},
            }

    def _fake_upe(model, tps, prompt_n=0):
        ema_calls.append((model, round(tps, 1), prompt_n))
        lock_held_at_ema.append(port_lock_state["locked"])
        thread_ids.append(threading.get_ident())

    async def _run():
        from core.agentic_duo_state import DuoRoundState
        from core.tool_loop import ToolLoopConfig

        cfg = ToolLoopConfig(max_post_attempts=1)
        rs = DuoRoundState(exec_model="test:model", current_port=8101, tool_read_timeout_s=30.0)
        ctx = types.SimpleNamespace(aborted=lambda: False, settings={}, run_id="r1")

        async def _emit(_ev):
            pass

        loop = ATL.AgenticToolLoop(cfg, _FakeClient(), round_state=rs, emit_fn=_emit)
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
        with mock.patch.object(ATL, "_t_port_lock", return_value=_FakePortLock()), \
                mock.patch.object(ATL, "_t_iter_sse", side_effect=_fake_iter_sse), \
                mock.patch("core.budgets.update_prefill_ema", side_effect=_fake_upe):
            await loop.post_with_retry(
                {"model": "test:model", "messages": msgs, "stream": True},
                dtool_msgs=msgs,
                ctx=ctx,
                _parts=[],
            )

    main_tid = threading.get_ident()
    asyncio.run(_run())
    check("B1-03a: update_prefill_ema called exactly once despite 4 timing chunks",
          len(ema_calls) == 1, f"calls={ema_calls}")
    check("B1-03b: update_prefill_ema runs outside port lock in a worker thread",
          lock_held_at_ema == [False] and thread_ids and thread_ids[0] != main_tid,
          f"lock_held={lock_held_at_ema} main={main_tid} worker={thread_ids}")


# ── C2-05: evict & force_kill_all release self._lock before _kill_slot_async ─
def test_c2_05_off_lock_kills() -> None:
    import backend.manager_evict as ME
    import backend.manager_health as MH
    from backend.llama_server_manager import LlamaServerManager
    from backend.llama_slots import ModelSlot

    mgr = LlamaServerManager.__new__(LlamaServerManager)
    mgr._lock = asyncio.Lock()
    mgr._pending_prefetch = []
    mgr._prefetch_tasks = set()
    mgr._metrics = {}
    mgr._metric_inc = lambda *_a, **_kw: None
    mgr._shared_http_client = None

    s0 = ModelSlot(slot_id=0)
    s0.model = "m:one"
    s0.process = mock.MagicMock()
    s0.process.poll.return_value = None
    s0._ready_event = asyncio.Event()
    mgr._slots = [s0]

    lock_states_evict: list[bool] = []
    lock_states_fk: list[bool] = []

    async def _spy_kill_evict(slot):
        lock_states_evict.append(mgr._lock.locked())
        slot.process = None
        slot._loading = False

    async def _spy_kill_fk(slot):
        lock_states_fk.append(mgr._lock.locked())
        slot.process = None
        slot._loading = False

    async def _run():
        with mock.patch.object(ME, "_kill_slot_async", side_effect=_spy_kill_evict):
            await mgr.evict("m:one")

        s0.model = "m:two"
        s0.process = mock.MagicMock()
        s0.process.poll.return_value = None
        s0.process.pid = None
        s0._loading = False
        s0._ready_event = asyncio.Event()
        with mock.patch.object(MH, "_kill_slot_async", side_effect=_spy_kill_fk):
            await mgr.force_kill_all(include_foreign=False)

    asyncio.run(_run())
    check("C2-05a: evict() does NOT hold self._lock during _kill_slot_async",
          lock_states_evict == [False] and not s0._loading,
          f"locked={lock_states_evict} loading={s0._loading}")
    check("C2-05b: force_kill_all() does NOT hold self._lock during _kill_slot_async",
          lock_states_fk == [False] and not s0._loading and s0.model is None,
          f"locked={lock_states_fk} loading={s0._loading} model={s0.model}")


# ── D2-03: Windows mkdir/touch/rm shims run off the event loop ──────────────
def test_d2_03_shims_off_event_loop() -> None:
    if sys.platform != "win32":
        check("D2-03: Windows shims off-loop (skipped on non-Windows)", True)
        return

    from tools.handlers import exec_tools as ET

    main_tid = threading.get_ident()
    seen_threads: dict[str, int] = {}
    orig_check = ET._inline_check_workspace

    def _spy_check(p, lock, tool):
        seen_threads[Path(p).name] = threading.get_ident()
        return orig_check(p, lock, tool)

    async def _run():
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            ws = Path(td)
            with mock.patch.object(ET, "_inline_check_workspace", side_effect=_spy_check):
                r_mk = await ET._inline_tool_run_bash({"cmd": "mkdir sub_d2"}, ws, str(ws))
                r_tc = await ET._inline_tool_run_bash({"cmd": "touch sub_d2/f_d2.txt"}, ws, str(ws))
                r_rm = await ET._inline_tool_run_bash({"cmd": "rm -rf sub_d2"}, ws, str(ws))
            return r_mk, r_tc, r_rm, (ws / "sub_d2").exists()

    r_mk, r_tc, r_rm, exists_after = asyncio.run(_run())
    check("D2-03a: mkdir/touch/rm shims succeed",
          "exit 0" in r_mk and "exit 0" in r_tc and "exit 0" in r_rm and not exists_after,
          f"mk={r_mk!r} tc={r_tc!r} rm={r_rm!r}")
    check("D2-03b: mkdir, touch, and rm execute in worker thread(s) off event loop",
          seen_threads.get("sub_d2", main_tid) != main_tid
          and seen_threads.get("f_d2.txt", main_tid) != main_tid,
          f"main={main_tid} seen={seen_threads}")


# ── C1-07: spawn Popen runs in worker thread in both engines ────────────────
def test_c1_07_spawn_off_event_loop() -> None:
    import backend.custom_engine as CE
    import backend.llama_start_phases as LSP
    from backend.llama_slots import ModelSlot

    main_tid = threading.get_ident()
    popen_threads: list[int] = []

    class _FakeProc:
        pid = 12345

        def poll(self):
            return None

        def terminate(self):
            pass

    def _fake_popen(*_a, **_kw):
        popen_threads.append(threading.get_ident())
        return _FakeProc()

    class _FakeMgr:
        _vulkan_init_sem = asyncio.Semaphore(1)
        _slots = []
        _pending_prefetch = []
        _load_seq = 1
        _binary_build_number = 0

        async def _kill_port(self, _p):
            pass

        def _get_shared_http_client(self):
            return None

        def can_fit(self, *_a, **_kw):
            from backend.llama_manager_utils import CanFitResult
            return CanFitResult(True, 5120.0, 1024.0, 512.0, "ok")

    async def _run():
        # 1. llama_start_phases._phase_preflight_and_spawn
        slot = ModelSlot(slot_id=0)
        slot._lifecycle_gen = 1
        slot._entry_load_seq = 1
        slot._ready_event = asyncio.Event()
        slot.wait_ready = mock.AsyncMock(return_value=True)
        mgr = _FakeMgr()
        mgr._slots = [slot]

        with mock.patch("builtins.open", side_effect=lambda *_a, **_kw: io.StringIO()), \
                mock.patch("backend.manager_load._archive_old_slot_logs"), \
                mock.patch.object(LSP.subprocess, "Popen", side_effect=_fake_popen), \
                mock.patch.object(LSP, "_build_llama_spawn_env", return_value={}), \
                mock.patch.object(LSP, "_available_ram_gb", return_value=16.0), \
                mock.patch.object(LSP, "_needs_mmproj", return_value=False), \
                mock.patch.object(LSP, "_live_cfg", return_value="cpu"):
            await LSP._phase_preflight_and_spawn(
                mgr, slot, ["llama-server"], "m:test", Path("m.gguf"), 4096, False, 1,
                True, "m", "mmap", None, 0.0, False,
            )

        # 2. custom_engine.start_custom_engine_process
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            fake_bin = Path(td) / "engine.exe"
            fake_bin.write_text("x", encoding="utf-8")
            slot2 = ModelSlot(slot_id=1)
            slot2._lifecycle_gen = 1
            slot2._ready_event = asyncio.Event()
            slot2.wait_ready = mock.AsyncMock(return_value=True)
            ce_prof = {"server_bin": str(fake_bin), "engine_label": "FakeEng", "capabilities": {"vision": False}}

            with mock.patch("builtins.open", side_effect=lambda *_a, **_kw: io.StringIO()), \
                    mock.patch("backend.manager_load._archive_old_slot_logs"), \
                    mock.patch.object(CE.subprocess, "Popen", side_effect=_fake_popen):
                await CE.start_custom_engine_process(
                    mgr, slot2, "m:custom", Path("m.gguf"), 4096, 1, ce_prof, vision=False,
                )

    asyncio.run(_run())
    check("C1-07: subprocess.Popen runs in worker thread for both llama_start_phases and custom_engine",
          len(popen_threads) == 2 and all(tid != main_tid for tid in popen_threads),
          f"main={main_tid} popen_threads={popen_threads}")


# ── C3-03: empty model index and names list stay cached within TTL ──────────
def test_c3_03_empty_index_cached() -> None:
    import backend.llama_models as LM

    build_calls = 0

    def _counting_empty_build():
        nonlocal build_calls
        build_calls += 1
        return {}

    LM.invalidate_caches()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        empty_dir = Path(td)
        with mock.patch.object(LM, "MODELS_DIR", empty_dir), \
                mock.patch.object(LM, "_build_index", side_effect=_counting_empty_build), \
                mock.patch.object(LM, "_load_overrides", return_value={}), \
                mock.patch.object(LM, "_find_ollama_root", return_value=None), \
                mock.patch("settings.load_settings", return_value={}):
            idx1 = LM._get_index()
            idx2 = LM._get_index()
            n1 = LM.list_available_models()
            n2 = LM.list_available_models()
    LM.invalidate_caches()

    check("C3-03: empty MODELS_DIR builds index once and caches {} / [] across lookups",
          build_calls == 1 and idx1 == {} and idx2 == {} and n1 == [] and n2 == [],
          f"build_calls={build_calls} n1={n1} n2={n2}")


def main() -> int:
    test_c1_04_load_seq_only_on_claim()
    test_b1_03_prefill_ema_once_off_loop()
    test_c2_05_off_lock_kills()
    test_d2_03_shims_off_event_loop()
    test_c1_07_spawn_off_event_loop()
    test_c3_03_empty_index_cached()
    return h.finish("perf_batch_a")


if __name__ == "__main__":
    sys.exit(main())
