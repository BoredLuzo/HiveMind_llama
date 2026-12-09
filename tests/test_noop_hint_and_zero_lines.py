"""A failed edit gets one piece of advice, and repeated ones a stronger one.

Ineffective edits are counted per path in Python run state
(DuoRoundState.edit_noop_streak), so the count survives context compression.
From the second one in a row the [NO-OP] hint replaces the per-error advice.

Run: python tests/test_noop_hint_and_zero_lines.py
Exit 0 = all pass, Exit 1 = failures.
"""
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import core.state as CS  # noqa: E402
from core.agentic_duo_state import DuoRoundState  # noqa: E402
from core.tool_exec_helpers import _HINT_BY_CODE, _inject_tool_error_hints, _track_edit_noop  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tools.errors import tool_error_response  # noqa: E402

h = Harness()
check = h.check

FP = "C:/x/game.js"
OK = f"[edit_file: '{FP}' - 1/1 blocks applied (+2 lines)]"


def err(code, tool="edit_file"):
    return tool_error_response(code, "detail", tool=tool)


def edits(*results):
    """Feed edit results for one path, return the no-op hints."""
    rs = DuoRoundState()
    return [_track_edit_noop("edit_file", r, FP, rs) for r in results]


NOOP, MISS = err("EDIT_FILE_NOOP"), err("EDIT_FILE_OLD_TEXT_NOT_FOUND")

a, b = edits(NOOP, NOOP)
check("the first ineffective edit gets no repeat hint, the second does",
      a is None and b is not None and "[NO-OP]" in b and "read_file" in b)
a, b = edits(NOOP, MISS)
check("different reasons for the same file count together", a is None and b is not None)
check("a successful edit starts the count over", edits(NOOP, OK, NOOP) == [None, None, None])

rs = DuoRoundState()
check("other tools are not counted",
      _track_edit_noop("read_file", NOOP, FP, rs) is None and not rs.edit_noop_streak)
with mock.patch.dict(CS.settings, {"duo_noop_hint_enabled": False}):
    check("duo_noop_hint_enabled=false switches the repeat hint off", edits(NOOP, NOOP) == [None, None])

# one advice per call, whatever the error
for code, row in _HINT_BY_CODE.items():
    msgs, retries = [], {}
    for _ in range(max(1, row.repeat_at)):
        msgs.clear()
        _inject_tool_error_hints("some_tool", {"path": FP}, err(code, "some_tool"), {"id": "c"}, msgs, retries)
    text = msgs[0]["content"]
    check(f"{code}: one result with one filled-in advice",
          len(msgs) == 1 and text.count("[AUTOMATED TOOL SYSTEM]") == 1
          and not any(k in text for k in ("{tool}", "{path}", "{n}")), text[-120:])

if __name__ == "__main__":
    sys.exit(h.finish("noop_hint"))
