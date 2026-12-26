# -*- coding: utf-8 -*-
"""Audit round 2026-10-24 (crash-recovered + Windows fixes): working-set
eviction protection, read-dedup consistency (eviction drops read signatures),
plan-tracker advance gating, run_bash wedges, exit-code-verified run_bash.

Behavioral checks for the pure helpers; structural pins for the in-loop
wiring (the loop itself is covered by the executor suites)."""
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="plain")
check = h.check

# ── 1. WORKING SET: protected focus files survive eviction ───────────────
from context.compression import _evict_stale_tool_outputs  # noqa: E402
from hive_functions.memory import _recall_marker           # noqa: E402


class _FakeLRU:
    """candidates() contract: lowest-TTL entries first, entries carry
    idx/path/kind; mark_evicted(idx) bookkeeping."""

    def __init__(self, entries):
        self._entries = entries
        self.evicted = []

    def candidates(self):
        return self._entries

    def mark_evicted(self, idx):
        self.evicted.append(idx)


def _ws_messages():
    # read_file output headers carry str(Path): backslashes + original
    # case on Windows — the protect match must survive both.
    return [
        {"role": "system", "content": "sys"},
        {"role": "tool", "name": "read_file",
         "content": "C:\\Proj\\Src\\A.js total lines: 10\n" + "a-code " * 500},
        {"role": "assistant", "content": ""},
        {"role": "tool", "name": "read_file",
         "content": "C:\\Proj\\Src\\B.js total lines: 10\n" + "b-code " * 500},
    ]


def _ws_lru():
    return _FakeLRU([
        {"idx": 3, "path": "Src/B.js", "kind": "read_file"},
        {"idx": 1, "path": "Src/A.js", "kind": "read_file"},
    ])


msgs = _ws_messages()
n = _evict_stale_tool_outputs(messages=msgs, lru=_ws_lru(),
                              target_token_budget=10, hard_floor_tokens=0,
                              protect_paths=["C:/Proj/Src/A.js"])
check("1a protected focus read stays verbatim",
      n == 1 and "a-code" in msgs[1]["content"])
check("1b unprotected read becomes recall marker",
      msgs[3]["content"] == _recall_marker("Src/B.js"))

msgs = _ws_messages()
n = _evict_stale_tool_outputs(messages=msgs, lru=_ws_lru(),
                              target_token_budget=10, hard_floor_tokens=0)
check("1c without protect both reads are evicted",
      n == 2 and "a-code" not in msgs[1]["content"])

# ── 2. READ-DEDUP consistency: eviction drops signatures ─────────────────
import tools.runner as _tr                                   # noqa: E402
from tools.handlers.file_ops import _inline_tool_read_file   # noqa: E402
from utils.file import normalize_tool_path as _ntp           # noqa: E402

ws = Path(tempfile.mkdtemp(prefix="hm_vh_"))
f = ws / "dedup.js"
f.write_text("function one() { return 1; }\n" * 40, encoding="utf-8")
key = _ntp(str(f), str(ws))


async def _read():
    return await _inline_tool_read_file({"path": f.name}, ws, None)


st = f.stat()
_tr._read_signatures[key] = (st.st_mtime_ns, st.st_size)
_tok = _tr._files_read_in_run.set({key})   # read happened THIS run
out = asyncio.run(_read())
_tr._files_read_in_run.reset(_tok)
check("2a unchanged re-read answers compact UNCHANGED",
      "UNCHANGED" in out and "function one()" not in out, out[:70])
# same signature, but a FRESH run (empty read-set) must get real content —
# the signature dict is module-global and survives across runs
_tok = _tr._files_read_in_run.set(set())
out = asyncio.run(_read())
_tr._files_read_in_run.reset(_tok)
check("2a2 cross-run: matching signature, fresh context -> full content",
      "function one()" in out and "UNCHANGED" not in out)

msgs = [{"role": "tool", "name": "read_file",
         "content": str(f) + "\n" + "x" * 800}]
n = _evict_stale_tool_outputs(
    messages=msgs, lru=_FakeLRU([{"idx": 0, "path": f.name, "kind": "read_file"}]),
    target_token_budget=5, hard_floor_tokens=0)
check("2b eviction drops the read signature (relative LRU path)",
      n == 1 and key not in _tr._read_signatures)
out = asyncio.run(_read())
check("2c next read returns real content after eviction",
      "function one()" in out and "UNCHANGED" not in out)
_tr._read_signatures.pop(key, None)

# ── 3. PlanTracker.should_advance gating ─────────────────────────────────
from core.plan_tracker import PlanTracker, Plan, PlanStep  # noqa: E402

plan = Plan(steps=[
    PlanStep(id="s1", intent="edit a", expected_paths=["src/a.py"]),
    PlanStep(id="s2", intent="run anything"),
], current_step_id="s1")
t = PlanTracker(plan=plan)

check("3a read_file never advances",
      t.should_advance("read_file", "content", touched_paths=["src/a.py"]) is False)
check("3b error result never advances",
      t.should_advance("edit_file", "[TOOL_ERROR x]", touched_paths=["src/a.py"]) is False)
check("3c edit outside the step scope does not advance",
      t.should_advance("edit_file", "ok", touched_paths=["other/z.py"]) is False)
check("3d successful edit on the expected path advances",
      t.should_advance("edit_file", "ok wrote", touched_paths=["src/a.py"]) is True)
t.advance("edit_file")
check("3e advance moves to the next step",
      t._plan.current_step_id == "s2" and "s1" in t._plan.completed_step_ids)
check("3f step without expected paths advances on any successful run",
      t.should_advance("run_tests", "[TEST-RESULT] 3 passed", touched_paths=[]) is True)

# ── 4. run_bash wedge keying ─────────────────────────────────────────────
from hive_functions.memory import ToolContextLRU             # noqa: E402
from core.tool_exec_helpers import _track_focus_path         # noqa: E402

lru4 = ToolContextLRU()
rfp = []
fp = _track_focus_path({"cmd": "npm test -- --watch"}, "run_bash", lru4, rfp, 4)
check("4a run_bash focus key = first command word", fp == "npm")
check("4b run_bash does not enter the file focus ring", rfp == [])
fp = _track_focus_path({"path": "src/a.py"}, "read_file", lru4, rfp, 4)
check("4c file tools still enter the focus ring",
      fp == "src/a.py" and rfp == ["src/a.py"])

# ── 5. Structural pins ───────────────────────────────────────────────────


import settings  # noqa: E402
check("5e wedge handoff on by default",
      settings.DEFAULT_SETTINGS["duo_wedge_handoff_enabled"] is True)

import hive_functions.language_config as _lc  # noqa: E402
_lc.detect_project_languages = lambda ws_: ["python"]
_hint = _lc.build_test_hint(str(ws))
check("5f test hint prefers run_tests over concrete run_bash",
      "run_tests (full suite)" in _hint and "run_bash(cmd=" not in _hint)


# ── 6. run_tests says what really happened (real pytest runs) ────────────
import importlib  # noqa: E402
importlib.reload(_lc)
from hive_functions import test_runner as _tr  # noqa: E402
from tools.handlers import _shared as _sh  # noqa: E402
from tools.handlers.exec_tools import _inline_tool_run_tests  # noqa: E402
_sh._run_test_suite = _tr.run_tests


def _run_tests_in(files: dict, timeout: int = 60, written: list | None = None) -> str:
    from tools.runner import _files_written_in_run as _run_written_files_ctx
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        for rel, body in files.items():
            (Path(td) / rel).parent.mkdir(parents=True, exist_ok=True)
            (Path(td) / rel).write_text(body, encoding="utf-8")
        tok = _run_written_files_ctx.set({str(Path(td) / w) for w in written or []})
        try:
            return asyncio.run(_inline_tool_run_tests({"timeout": timeout}, Path(td), None))
        finally:
            _run_written_files_ctx.reset(tok)


_OK = "def test_ok():\n    assert True\n"
for _name, _body in (
    ("import error", "import does_not_exist_xyz\n" + _OK),
    ("syntax error", "def test_ok(:\n    pass\n"),
    ("fixture error", "import pytest\n@pytest.fixture\ndef f():\n    raise RuntimeError('x')\ndef test_ok(f):\n    pass\n"),
):
    _out = _run_tests_in({"tests/test_a.py": _body})
    check(f"6a {_name} is red", _out.startswith("[TEST-RESULT] ❌"), _out[:200])
_out = _run_tests_in({"pytest.ini": "[pytest]\naddopts = -v\n", "tests/test_a.py": "import does_not_exist_xyz\n"})
check("6a 'collected 0 items / 1 error' is red", _out.startswith("[TEST-RESULT] ❌"), _out[:200])
_out = _run_tests_in({"requirements.txt": "", "app.py": "x = 1\n"})
check("6b a project without tests stays neutral", _out.startswith("[TEST-RESULT] ⚠️ No tests found"), _out[:200])
_out = _run_tests_in({"Dockerfile": "FROM x\n", "docker-compose.yml": "services: {}\n", "requirements.txt": "", "tests/test_a.py": _OK})
check("6c a Dockerfile does not replace the tests",
      _out.startswith("[TEST-RESULT] ✅") and "pytest" in _out, _out[:200])
_out = _run_tests_in({
    "shop/__init__.py": "", "shop/price.py": "def total():\n    return 1\n", "shop/export.py": "x = 1\n",
    "tests/test_export.py": _OK,
    "tests/test_checkout.py": "from shop.price import total\ndef test_total():\n    assert total() == 2\n",
}, written=["shop/price.py", "shop/export.py"])
check("6d a partial run never hides a red suite", _out.startswith("[TEST-RESULT] ❌"), _out[:200])
_slow = asyncio.run(_tr.run_tests(str(ROOT), timeout=0, lang_override="python", paths=["tests/_harness.py"]))
check("6e a timeout is red and says so",
      not _slow.no_tests_ran() and "timeout" in _slow.inject_msg.lower(), _slow.inject_msg[:200])
for _raw in ("npm error Missing script: \"test\"", "Error: no test specified", "python: No module named pytest",
             "No test files found, exiting with code 1"):
    check(f"6f neutral: {_raw[:28]}", _tr.found_no_tests(_raw))
check("6g a missing pytest plugin is not 'no tests'", not _tr.found_no_tests("No module named pytest_asyncio"))


sys.exit(h.finish("verification_honesty"))
