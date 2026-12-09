"""Behavioural test for the extracted stuck handler (not a source scan).

The lift to core/duo/preflight.py introduced an UnboundLocalError that the source
pins could not see: `loop_detected` is only assigned on the stuck branches but was
returned on every path. This suite calls the real function, so that class of bug
fails here instead of in a live run.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core.duo.preflight import stuck_handler  # noqa: E402
from hive_functions.loop_machine import ExecutionController  # noqa: E402

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

class _Ctrl:
    max_repeats = 3

    def __init__(self, stuck=False):
        self._stuck = stuck
        self.resets = 0
        self.aborted = None

    def repeat_count(self):
        return 2 * self.max_repeats if self._stuck else 1

    stuck_action = ExecutionController.stuck_action

    def transition(self, _s):
        pass

    def record_output(self, *_a, **_k):
        pass

    def reset_stuck_detection(self):
        self.resets += 1

    def note_verify_result(self, failed: bool, output: str = "") -> int:
        return 0

    def abort(self, reason):
        self.aborted = reason


class _Ctx:
    def __init__(self, stuck=False):
        self.exec_ctrl = _Ctrl(stuck)
        self.emitted = []

    async def emit(self, ev):
        self.emitted.append(ev)
        return None


def run(coro):
    return asyncio.run(coro)


def call(tn, ta, tr, ctx, *, total=1, counts=None, lwr=0, rwf=False):
    return run(stuck_handler(tn, ta, tr, ctx=ctx, ws_str=".",
                             total_tool_rounds=total, read_counts=counts if counts is not None else {},
                             last_write_round=lwr, round_wrote_file=rwf,
                             ld_setter=lambda n=0: None))


# ── the plain path (this is what raised UnboundLocalError) ────────────────
ctx = _Ctx()
handled, ld, lwr, rwf = call("write_file", {"path": "x.py"}, "ok", ctx, total=3)
check("write_file non-stuck returns False", handled is False)
check("write_file reports no loop", ld is False)
check("write_file advances last_write_round", lwr == 3, f"(got {lwr})")
check("write_file marks progress", rwf is True)
check("write_file resets the stuck history", ctx.exec_ctrl.resets == 1)

# ── the stuck branch aborts ───────────────────────────────────────────────
ctx = _Ctx(stuck=True)
handled, ld, _lwr, _rwf = call("run_bash", {"cmd": "x"}, "same", ctx, total=4)
check("stuck run_bash is handled", handled is True)
check("stuck run_bash sets loop_detected", ld is True)
check("stuck run_bash aborts the control", ctx.exec_ctrl.aborted is not None)
# an edit is never the repeated call itself: it must not end the run because
# of the run_bash outputs recorded before it
ctx = _Ctx(stuck=True)
handled, ld, _lwr, _rwf = call("edit_file", {"path": "x.py"}, "[TOOL_ERROR:X] edit_file: no", ctx, total=4)
check("a failed edit after repeated run_bash output does not stop the run",
      handled is False and ld is False and ctx.exec_ctrl.aborted is None)

# ── read loop counting uses the range-aware key ───────────────────────────
counts = {}
call("read_file", {"path": "x.py", "start_line": 1, "end_line": 10}, "body", _Ctx(),
     total=1, counts=counts)
check("read_file counts a range-aware key", any("#rng:" in k for k in counts),
      f"({list(counts)})")
check("read_file counts once", sum(counts.values()) == 1)

# ── run_tests success resets ─────────────────────────────────────────────
ctx = _Ctx()
call("run_tests", {}, "3 passed", ctx, total=2)
check("green run_tests resets the stuck history", ctx.exec_ctrl.resets == 1)

sys.exit(h.finish("stuck_handler"))
