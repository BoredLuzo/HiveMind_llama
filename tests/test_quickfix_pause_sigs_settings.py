"""Regression suite for outer-chunk pause deadline/abort, per-run _read_signatures
isolation, and thread-safe settings.py cache/watermark handling.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core.duo_runner import _duo_chunk_control_checks  # noqa: E402
import infra.run_control as rc  # noqa: E402
import settings as settings_mod  # noqa: E402
from tests._harness import Harness  # noqa: E402
import tools.runner as tr  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


def _make_outer_ctx(run_id: str):
    events: list[dict] = []

    async def _emit(ev: dict):
        events.append(dict(ev))
        return ev

    ctx = SimpleNamespace(
        user_input="the task", run_id=run_id,
        chat_id=None,
        emit=_emit,
        aborted=lambda: False,
        is_aborted_chat=lambda _cid: False,
        step_skipped=lambda: False,
        clear_step_skip=lambda: None,
        duo_config=SimpleNamespace(chunking=True, git_autocommit=False),
        exec_ctrl=SimpleNamespace(state=None, stop_reason=None),
    )
    return ctx, events


async def _test_outer_chunk_pause() -> None:
    cs = SimpleNamespace(written_files=[], mark_chunk_done=lambda _s: None)

    # 1. Resume records pause_elapsed_s and emits paused + resumed
    rid1 = "qf_outer_pause_resume_1"
    ctx1, evs1 = _make_outer_ctx(rid1)
    rc._register_abort(rid1)
    try:
        await rc.request_pause_after_chunk(rid1)
        ctrl1: dict = {}

        async def _drive1():
            async for _ev in _duo_chunk_control_checks(
                ctx1,
                _ws_str=".",
                _explore_ctx="",
                _done_tasks=["c1"],
                _written_files=[],
                _di=1,
                _loop_items=["c1", "c2"],
                _n_items=2,
                _subtask="c2",
                _cs=cs,
                _pending_send_files=[],
                _duo_deadline_at=time.monotonic() + 300.0,
                _duo_run_timeout_s=300,
                ctrl=ctrl1,
            ):
                pass

        t1 = asyncio.create_task(_drive1())
        for _ in range(50):
            if any(e.get("type") == "run_paused_manual" for e in evs1):
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.02)
        rc.signal_resume(rid1)
        await asyncio.wait_for(t1, timeout=3.0)

        check("outer pause resume records positive pause_elapsed_s",
              isinstance(ctrl1.get("pause_elapsed_s"), float) and ctrl1["pause_elapsed_s"] >= 0.01,
              repr(ctrl1))
        check("outer pause resume emits run_paused_manual and run_resumed_manual",
              any(e.get("type") == "run_paused_manual" for e in evs1)
              and any(e.get("type") == "run_resumed_manual" for e in evs1),
              repr(evs1))
    finally:
        rc.cleanup_pause_state(rid1)
        rc._unregister_abort(rid1)

    # 2. Hard abort during outer chunk pause sets _abort_event so finalize records aborted
    rid2 = "qf_outer_pause_abort_2"
    ctx2, evs2 = _make_outer_ctx(rid2)
    ev2 = rc._register_abort(rid2)
    try:
        await rc.request_pause_after_chunk(rid2)
        ctrl2: dict = {}

        async def _drive2():
            async for _ev in _duo_chunk_control_checks(
                ctx2,
                _ws_str=".",
                _explore_ctx="",
                _done_tasks=["c1"],
                _written_files=[],
                _di=1,
                _loop_items=["c1", "c2"],
                _n_items=2,
                _subtask="c2",
                _cs=cs,
                _pending_send_files=[],
                _duo_deadline_at=time.monotonic() + 300.0,
                _duo_run_timeout_s=300,
                ctrl=ctrl2,
            ):
                pass

        t2 = asyncio.create_task(_drive2())
        for _ in range(50):
            if any(e.get("type") == "run_paused_manual" for e in evs2):
                break
            await asyncio.sleep(0.01)
        rc.signal_abort_during_pause(rid2)
        await asyncio.wait_for(t2, timeout=3.0)

        check("hard abort during outer chunk pause sets _abort_event", ev2.is_set() is True)
        check("hard abort during outer chunk pause breaks without graceful_stopped",
              ctrl2.get("action") == "break" and not ctrl2.get("graceful_stopped"),
              repr(ctrl2))
    finally:
        rc.cleanup_pause_state(rid2)
        rc._unregister_abort(rid2)

    # 3. Graceful stop during outer chunk pause sets graceful_stopped=True, clears flag, no abort_event
    rid3 = "qf_outer_pause_graceful_3"
    ctx3, evs3 = _make_outer_ctx(rid3)
    ev3 = rc._register_abort(rid3)
    try:
        await rc.request_pause_after_chunk(rid3)
        ctrl3: dict = {}

        async def _drive3():
            async for _ev in _duo_chunk_control_checks(
                ctx3,
                _ws_str=".",
                _explore_ctx="",
                _done_tasks=["c1"],
                _written_files=[],
                _di=1,
                _loop_items=["c1", "c2"],
                _n_items=2,
                _subtask="c2",
                _cs=cs,
                _pending_send_files=[],
                _duo_deadline_at=time.monotonic() + 300.0,
                _duo_run_timeout_s=300,
                ctrl=ctrl3,
            ):
                pass

        t3 = asyncio.create_task(_drive3())
        for _ in range(50):
            if any(e.get("type") == "run_paused_manual" for e in evs3):
                break
            await asyncio.sleep(0.01)
        await rc.request_graceful_stop(rid3)
        rc.signal_abort_during_pause(rid3)
        await asyncio.wait_for(t3, timeout=3.0)

        check("graceful stop during outer chunk pause sets graceful_stopped=True and action=break",
              ctrl3.get("graceful_stopped") is True and ctrl3.get("action") == "break",
              repr(ctrl3))
        check("graceful stop during outer chunk pause clears flag and keeps abort_event unset",
              rc.is_graceful_stop_requested(rid3) is False and ev3.is_set() is False)
    finally:
        rc.clear_graceful_stop(rid3)
        rc.cleanup_pause_state(rid3)
        rc._unregister_abort(rid3)


async def _test_read_signatures_isolation() -> None:
    gate_a_seeded = asyncio.Event()
    gate_b_seeded = asyncio.Event()
    gate_a_cleared = asyncio.Event()
    results: dict[str, object] = {}

    async def _run_a():
        tr.init_run_file_tracking(run_id="iso_run_a")
        tr._read_signatures["shared/app.py"] = (100, 10)
        tr._read_signatures["only_a.py"] = (101, 11)
        gate_a_seeded.set()
        await gate_b_seeded.wait()
        # Simulate undo_last clearing signatures in Run A
        tr._read_signatures.clear()
        results["a_len_after_clear"] = len(tr._read_signatures)
        gate_a_cleared.set()

    async def _run_b():
        tr.init_run_file_tracking(run_id="iso_run_b")
        await gate_a_seeded.wait()
        tr._read_signatures["shared/app.py"] = (200, 20)
        tr._read_signatures["only_b.py"] = (202, 22)
        gate_b_seeded.set()
        await gate_a_cleared.wait()
        results["b_shared"] = tr._read_signatures.get("shared/app.py")
        results["b_only_b"] = tr._read_signatures.get("only_b.py")
        results["b_has_a"] = "only_a.py" in tr._read_signatures

    await asyncio.gather(_run_a(), _run_b())
    check("Run A clear() empties Run A's _read_signatures", results.get("a_len_after_clear") == 0, repr(results))
    check("Run B retains its own _read_signatures across Run A clear()",
          results.get("b_shared") == (200, 20) and results.get("b_only_b") == (202, 22) and results.get("b_has_a") is False,
          repr(results))

    # Nested isolated_file_state() isolates and restores parent signatures
    tr.init_run_file_tracking(run_id="iso_parent")
    tr._read_signatures["parent.py"] = (300, 30)
    with tr.isolated_file_state():
        inside_has_parent = "parent.py" in tr._read_signatures
        tr._read_signatures["child.py"] = (400, 40)
        inside_has_child = "child.py" in tr._read_signatures
    check("isolated_file_state hides parent sigs and restores them on exit",
          inside_has_parent is False and inside_has_child is True
          and tr._read_signatures.get("parent.py") == (300, 30)
          and "child.py" not in tr._read_signatures)


def _test_settings_thread_safety() -> None:
    orig_file = settings_mod.SETTINGS_FILE
    orig_key = settings_mod._load_cache_key
    orig_data = settings_mod._load_cache_data
    orig_sync = settings_mod._last_sync_stat
    errors: list[str] = []

    with tempfile.TemporaryDirectory(prefix="hm_settings_lock_") as td:
        tmp_path = Path(td) / "settings.json"
        tmp_path.write_text(json.dumps({"server_port": 8001, "counter": 0}), encoding="utf-8")
        try:
            settings_mod.SETTINGS_FILE = tmp_path
            settings_mod._load_cache_key = None
            settings_mod._load_cache_data = None
            settings_mod._last_sync_stat = None

            def _writer(wid: int):
                try:
                    for i in range(12):
                        def _mut(d, _wid=wid, _i=i):
                            d["counter"] = int(d.get("counter", 0)) + 1
                            d[f"w{_wid}"] = _i
                            return d
                        settings_mod.mutate_settings(_mut)
                except (OSError, ValueError, KeyError, RuntimeError) as exc:
                    errors.append(f"writer-{wid}: {exc!r}")

            def _reader():
                try:
                    for _ in range(30):
                        snap = settings_mod.load_settings()
                        if not isinstance(snap, dict) or "server_port" not in snap:
                            errors.append(f"bad snap: {snap!r}")
                except (OSError, ValueError, KeyError, RuntimeError) as exc:
                    errors.append(f"reader: {exc!r}")

            threads = [
                threading.Thread(target=_writer, args=(1,)),
                threading.Thread(target=_writer, args=(2,)),
                threading.Thread(target=_reader),
                threading.Thread(target=_reader),
            ]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=15.0)

            final_data = settings_mod.load_settings()
            check("concurrent load_settings + mutate_settings had zero errors", not errors, repr(errors))
            check("concurrent mutate_settings lost zero updates (counter == 24)",
                  final_data.get("counter") == 24 and final_data.get("w1") == 11 and final_data.get("w2") == 11,
                  repr({k: final_data.get(k) for k in ("counter", "w1", "w2")}))
        finally:
            settings_mod.SETTINGS_FILE = orig_file
            settings_mod._load_cache_key = orig_key
            settings_mod._load_cache_data = orig_data
            settings_mod._last_sync_stat = orig_sync


def main() -> int:
    asyncio.run(_test_outer_chunk_pause())
    asyncio.run(_test_read_signatures_isolation())
    _test_settings_thread_safety()
    return h.finish("quickfix_pause_sigs_settings")


if __name__ == "__main__":
    sys.exit(main())
