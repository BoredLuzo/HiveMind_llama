# -*- coding: utf-8 -*-
"""Loop detection: tolerant first, but an endless loop always ends.

Every detector follows one rule - hint first, fresh count, stop only when the
model keeps going. This suite pins both sides: normal work is never stopped,
and each kind of endless repetition still ends the run.

Run: python tests/test_loop_tolerance.py
Exit 0 = all pass, Exit 1 = failures.
"""
import asyncio
import itertools
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import core.tool_executor as TE  # noqa: E402
from core.agentic_duo_state import DuoRoundState  # noqa: E402
from core.duo.preflight import stuck_handler  # noqa: E402
from core.tool_exec_helpers import ToolRoundState  # noqa: E402
from hive_functions.loop_machine import ExecutionController  # noqa: E402
from hive_functions.memory import ToolContextLRU  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tools.limits import LOOP_RECOVERIES_MAX, READ_SAME_FILE_LIMIT  # noqa: E402

h = Harness()
check = h.check


# ── 1. tool executor ────────────────────────────────────────────────────────
def _run(calls, result, *, limit=40, hook=None):
    """Feed one call per round; return (round that stopped or None, messages)."""
    trs = ToolRoundState(tool_ctx_lru=ToolContextLRU(default_ttl=3),
                         duo_deadline_at=time.monotonic() + 300)
    msgs, state = [{"role": "system", "content": "sys"}], DuoRoundState()

    async def _emit(_ev):
        return None

    async def _go():
        for n, (name, args) in enumerate(itertools.islice(calls, limit), 1):
            call = [{"id": f"c{n}", "type": "function",
                     "function": {"name": name, "arguments": json.dumps(args)}}]
            msgs.append({"role": "assistant", "content": "", "tool_calls": call})

            async def _tool(*_a, _n=n, **_kw):
                return result(_n) if callable(result) else result

            with mock.patch.object(TE, "_execute_one_tool", _tool):
                res = await TE.execute_tool_round(
                    tool_calls=call, dtool_msgs=msgs, round_state=state,
                    hooks=SimpleNamespace(emit=_emit, on_tool_result=hook, is_aborted=lambda _c: False),
                    trs=trs, tool_mode="duo_full", duo_ws=False, workspace_lock=str(ROOT),
                    exec_model="m", auto_test_before_complete=False, exec_has_thinking=False,
                    tool_think_auto_mode="off", run_id_global="r", chat_id="c", subtask_index=0)
            if res.loop_detected:
                return n, res
        return None, res

    stopped, res = asyncio.run(_go())
    return stopped, msgs, res


def _hints(msgs):
    return sum("[LOOP DETECTED]" in str(m.get("content", "")) for m in msgs)


_SHOT = itertools.repeat(("list_dir", {"path": "."}))

stopped, msgs, _ = _run(_SHOT, lambda n: f"entry {n}")
check("the same call with a new result each time is progress",
      stopped is None and _hints(msgs) == 0, f"stopped={stopped} hints={_hints(msgs)}")

stopped, msgs, _ = _run(_SHOT, "app.py")
check("the same call with the same result gets hints first, then ends",
      stopped == 3 * (LOOP_RECOVERIES_MAX + 1) and _hints(msgs) == LOOP_RECOVERIES_MAX,
      f"stopped={stopped} hints={_hints(msgs)}")

stopped, msgs, _ = _run(_SHOT, lambda n: f"3 entries in {n}.5s")
check("a changing run time alone does not hide a loop", stopped is not None)

stopped, msgs, _ = _run(itertools.repeat(("read_file", {"path": "missing.py"})),
                        lambda n: f"[TOOL_ERROR:FILE_NOT_FOUND] read_file: no file ({n})")
check("a repeated failing call is a loop whatever the message says", stopped is not None)

stopped, msgs, _ = _run(
    itertools.repeat(("write_file_append", {"path": "a.txt", "content": "x"})),
    lambda n: f"[write_file_append: appended, file now has {n} lines]")
check("an endless identical append ends although its result changes", stopped is not None)

_tool_ids = [m.get("tool_call_id") for m in msgs if m.get("role") == "tool"]
check("every tool call keeps exactly one result", len(_tool_ids) == len(set(_tool_ids)) == stopped,
      f"{len(_tool_ids)} results, stopped={stopped}")


async def _hint_hook(_n, _a, _r):
    return "[NO PROGRESS] try something else"


stopped, _, res = _run(iter([("list_dir", {"path": "."})]), "app.py", hook=_hint_hook)
check("a hint from the stuck hook reaches the model and the run goes on",
      stopped is None and "[NO PROGRESS]" in res.extra_user_msg)


def _read(path, **extra):
    return "read_file", {"path": path, **extra}


_SKIP = "[SKIP: 'a.js' already read in this session.]"

stopped, msgs, _ = _run((_read(f"f{i}.js") for i in range(20)), "let x")
check("reading 20 different files is no loop", stopped is None and _hints(msgs) == 0)

stopped, msgs, _ = _run((_read("big.py", start_line=i * 100 + 1, end_line=i * 100 + 100) for i in range(12)), "x")
check("reading one large file section by section is no loop", stopped is None and _hints(msgs) == 0)

stopped, msgs, _ = _run(itertools.repeat(_read("a.js")), _SKIP)
check("endless skipped reads of one file get hints first, then end",
      stopped == READ_SAME_FILE_LIMIT * (LOOP_RECOVERIES_MAX + 1) and _hints(msgs) == LOOP_RECOVERIES_MAX,
      f"stopped={stopped} hints={_hints(msgs)}")

stopped, msgs, _ = _run((_read("a.js") if i % 2 else _read(f"o{i}.js") for i in range(60)), _SKIP, limit=60)
check("the same file between other reads is still a loop", stopped is not None)

_edit_between = [_read("a.js")] * (READ_SAME_FILE_LIMIT - 1) + [("write_file", {"path": "a.js", "content": "x"})]
stopped, msgs, _ = _run(iter((_edit_between * 2)[:-1]), _SKIP)
check("a write starts the read count over", stopped is None and _hints(msgs) == 0)


# ── 2. stuck handler (run_bash / run_tests) ─────────────────────────────────
wrote_flags: list[bool] = []


def _stuck(events):
    """Feed (tool, args, result) triples; return [(index, verdict), ...]."""
    ctrl = ExecutionController(max_iterations=10)

    async def _emit(_ev):
        return None

    ctx = SimpleNamespace(exec_ctrl=ctrl, emit=_emit)
    out = []
    wrote_flags.clear()

    async def _go():
        for i, (tool, args, result) in enumerate(events, 1):
            verdict, wrote = await stuck_handler(tool, args, result, ctx=ctx)
            wrote_flags.append(wrote)
            if verdict:
                out.append((i, "stop" if verdict is True else "hint"))
            if verdict is True:
                break
    asyncio.run(_go())
    return out


_N = ExecutionController(max_iterations=1).max_repeats
_FAIL = "[TOOL_ERROR:RUN_BASH_NONZERO] run_bash: run_bash exited with code 1 (shell: bash (Git Bash)).\n"

check("the same output gets one hint, then a stop at twice the count",
      _stuck([("run_bash", {"cmd": "npm test"}, "ok")] * 40) == [(_N, "hint"), (2 * _N, "stop")])

_same_failure = [ev for _ in range(20) for ev in (
    ("run_bash", {"cmd": "npm test"}, _FAIL + "AssertionError: wall gap in level one"),
    ("edit_file", {"path": "a.js"}, "[edit_file: 'a.js' - 1/1 blocks applied]"))]
check("the same failure across edits gets one hint, then a stop",
      [v for _, v in _stuck(_same_failure)] == ["hint", "stop"])

# Same header, different failing assertion: the model IS getting somewhere.
_HEADER = _FAIL + "> game@1.0.0 test\n> node tools/run-all.mjs --reporter=spec --strict --no-color\n" + "=" * 260 + "\n"
_names = ("collision corner", "spawn timer", "audio unlock", "save slot", "camera clamp", "boss phase",
          "pause menu", "score combo", "wave order", "touch input", "shader compile", "restart state")
_progress = [ev for name in _names for ev in (
    ("run_bash", {"cmd": "npm test"}, _HEADER + " ".join(f"{name.replace(' ', '-')}-{k}" for k in "abcdefgh")),
    ("edit_file", {"path": "a.js"}, "[edit_file: 'a.js' - 1/1 blocks applied]"))]
check("different failures behind one long header are not the same failure", _stuck(_progress) == [])

check("a green run in between starts the count over",
      _stuck((_same_failure[:8] + [("run_bash", {"cmd": "npm test"}, "[run_bash: exit 0]\nall green")]) * 4) == [])

check("different silent checks are not one repeated call",
      _stuck([("run_bash", {"cmd": f"test -f {c * 4}"}, "[run_bash: exit 0]") for c in "abcdefghijklmnop"]) == [])

_red = [("run_tests", {}, "[TOOL_ERROR:TESTS_FAILED] run_tests: [TEST-RESULT] ❌ wall gap")]
_green = [("run_tests", {}, "[TEST-RESULT] ✅ all passed")]
check("the same failing test run gets one hint, then a stop", [v for _, v in _stuck(_red * 40)] == ["hint", "stop"])
check("a green test run starts the count over", _stuck((_red * (_N - 1) + _green) * 4) == [])

_EDIT_OK = ("edit_file", {"path": "a.js"}, "[edit_file: 'a.js' - 1/1 blocks applied]")
_EDIT_BLOCKED = ("edit_file", {"path": "a.js"}, "[TOOL_ERROR: READ_REQUIRED] Action: edit_file BLOCKED on 'a.js'")
_verdicts = _stuck([_EDIT_BLOCKED, _EDIT_OK, ("write_file", {"path": "b.js"}, "ok"), ("read_file", {"path": "a.js"}, "x")] * 20)
check("edits are never judged here and only successful ones count as written",
      _verdicts == [] and wrote_flags[:4] == [False, True, True, False], str(wrote_flags[:4]))

if __name__ == "__main__":
    sys.exit(h.finish("loop_tolerance"))
