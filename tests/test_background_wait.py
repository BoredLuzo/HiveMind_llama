# -*- coding: utf-8 -*-
"""Waiting for a background process with get_background_output(wait_s=...).

The coder used to wait with `sleep 88` in run_bash: 4 of 5.6 shell hours in ten
days. The tool now waits itself and comes back when the process ends, when the
time is up, or when the user stops, pauses or writes. Real processes, no mocks.

Run: python tests/test_background_wait.py
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from infra import run_control as rc  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tools import background as bg  # noqa: E402
from tools import runner  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check
RUN = "run-bg-wait"


async def read(**args):
    """(seconds, answer) of one get_background_output call through the real tool path."""
    start = time.monotonic()
    out = await runner._run_inline_tool("get_background_output", args, tool_mode="duo_full")
    return time.monotonic() - start, out


def start(folder: str, code: str) -> str:
    script = Path(folder) / f"p{time.monotonic_ns()}.py"
    script.write_text(code, encoding="utf-8")
    res = bg.start_background(f'"{sys.executable}" "{script}"', cwd=folder)
    assert res["ok"], res
    return res["handle"]


async def interrupted(handle: str, action) -> float:
    """Seconds until a 30 s wait comes back after *action* ran half a second in."""
    async def later():
        await asyncio.sleep(0.5)
        result = action()
        if asyncio.iscoroutine(result):
            await result
    task = asyncio.create_task(later())
    seconds, _ = await read(handle=handle, wait_s=30)
    await task
    return seconds


async def main(folder: str):
    runner._current_run_id.set(RUN)
    rc._register_abort(RUN)

    handle = start(folder, "import time; time.sleep(2); print('last line')")
    seconds, out = await read(handle=handle, wait_s=60)
    check("comes back when the process ends, not when the time is up", seconds < 20, f"{seconds:.1f}s")
    check("... with the exit code and the last output",
          "exited (code 0)" in out and "last line" in out, out)
    seconds, _ = await read(handle=handle, wait_s=60)
    check("a finished process is not waited for", seconds < 2, f"{seconds:.1f}s")

    handle = start(folder, "import time; print('up', flush=True); time.sleep(120)")
    seconds, out = await read(handle=handle)
    check("without wait_s it answers at once", seconds < 2, f"{seconds:.1f}s")
    seconds, out = await read(handle=handle, wait_s=2)
    check("comes back when the time is up", 1.8 <= seconds < 6 and "running" in out,
          f"{seconds:.1f}s {out[:80]}")

    seconds = await interrupted(handle, lambda: rc.queue_steer(RUN, "also do this"))
    check("a new message from the user ends the wait", seconds < 5, f"{seconds:.1f}s")
    rc.drain_steer_messages(RUN)
    seconds = await interrupted(handle, lambda: rc.request_pause_after_chunk(RUN))
    check("pause ends the wait", seconds < 5, f"{seconds:.1f}s")
    rc.finish_manual_pause(RUN)
    seconds = await interrupted(handle, lambda: rc.request_graceful_stop(RUN))
    check("a graceful stop ends the wait", seconds < 5, f"{seconds:.1f}s")
    rc.clear_graceful_stop(RUN)
    seconds = await interrupted(handle, rc._abort_event(RUN).set)
    check("stop ends the wait", seconds < 5, f"{seconds:.1f}s")
    rc._abort_event(RUN).clear()
    seconds = await interrupted(handle, lambda: bg.stop_background(handle) and None)
    check("stopping the process ends the wait", seconds < 5, f"{seconds:.1f}s")

    seconds, out = await read(handle="nothing-here", wait_s=30)
    check("an unknown process is not waited for", seconds < 2 and "no process" in out, out)
    _, out = await read(handle="nothing-here", wait_s="soon")
    check("a wait that is no number is explained", "wait_s" in out and "TOOL_ERROR" in out, out)


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
    try:
        asyncio.run(main(tmp))
    finally:
        bg.stop_all_background()

sys.exit(h.finish("background_wait"))
