"""The verify gate must never let an unverified completion look verified."""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core.duo.preflight import completion_verdict, needs_test_verification  # noqa: E402

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

# ── no write since the last green test -> nothing to verify ──────────────
check("no write since last green test -> ok",
      completion_verdict(mutation_serial=1, last_ok_serial=1,
                         has_written_files=True, vetoes=0) == "ok")
check("write but no file recorded (e.g. read-only task) -> ok",
      completion_verdict(mutation_serial=5, last_ok_serial=1,
                         has_written_files=False, vetoes=0) == "ok")

# ── first completion after an unverified write -> veto ───────────────────
check("first completion after a write -> veto",
      completion_verdict(mutation_serial=5, last_ok_serial=1,
                         has_written_files=True, vetoes=0) == "veto")

# ── the veto budget: three nags, then accepted-but-marked ────────────────
for _v in (1, 2):
    check(f"veto {_v+1} still asks for the test run",
          completion_verdict(mutation_serial=5, last_ok_serial=1,
                             has_written_files=True, vetoes=_v) == "veto")
check("after the budget -> unverified (never ok)",
      completion_verdict(mutation_serial=5, last_ok_serial=1,
                         has_written_files=True, vetoes=3) == "unverified")
check("a green test after the write flips it back to ok",
      completion_verdict(mutation_serial=5, last_ok_serial=5,
                         has_written_files=True, vetoes=2) == "ok")

# ── static assets do not trigger the workspace test suite ────────────────
check("a lone HTML file needs no test run",
      needs_test_verification(["C:/ws/page.html"]) is False)
check("CSS/MD/SVG need no test run",
      needs_test_verification([
          "ws/style.css", "ws/README.md", "ws/icon.svg",
      ]) is False)
check("JSON/Makefile/Dockerfile/extensionless still need verification",
      all(needs_test_verification([p]) for p in (
          "ws/package.json", "ws/Makefile", "ws/Dockerfile", "scripts/entry")))
check("a Python/Go/TS change still needs verification",
      all(needs_test_verification([p]) for p in (
          "ws/app.py", "ws/main.go", "ws/ui.ts", "ws/lib.rs")))
check("one code file in a mixed change needs verification",
      needs_test_verification(["ws/page.html", "ws/app.py"]) is True)
check("no recorded files needs no test run",
      needs_test_verification(None) is False)

# ── the runner must surface it, not swallow it ───────────────────────────
te = (ROOT / "core" / "tool_executor.py").read_text(encoding="utf-8", errors="replace")
from core import tool_executor as _te_skip
_skip_scan = _te_skip._scan_verify_history([
    {"role": "tool", "name": "write_file", "content": "ok"},
    {"role": "tool", "name": "run_tests", "content": "[TEST-RESULT] ⏭ No testable code changed"},
])
check("a static-only test skip is not treated as a failed test",
      ('"⏭" not in content' in te or '"⏭" not in _content' in te)
      and _skip_scan[2] is False and _skip_scan[3] is True)

# Behavioral: the handler returns the skip result and never calls the suite.
import asyncio  # noqa: E402
from tools import runner as _tr  # noqa: E402
from tools.handlers import _shared as _hshared  # noqa: E402
from tools.handlers.exec_tools import _inline_tool_run_tests  # noqa: E402

_orig_suite = _hshared._run_test_suite
_called = {"n": 0}
async def _must_not_run(**_kw):
    _called["n"] += 1
    raise AssertionError("the suite must not run for static-only changes")
_hshared._run_test_suite = _must_not_run
_tok = _tr._files_written_in_run.set({"C:/ws/page.html"})
try:
    _out = asyncio.run(_inline_tool_run_tests({}, Path("C:/ws"), "C:/ws"))
finally:
    _tr._files_written_in_run.reset(_tok)
    _hshared._run_test_suite = _orig_suite
check("static-only run_tests returns the skip result without a suite run",
      "test run skipped" in _out and _called["n"] == 0)

# ── AUTO-VERIFY (2026-10-23): the veto must not depend on the model ──────

import tempfile  # noqa: E402
from core.duo_task_complete_gate import _deterministic_syntax_verify  # noqa: E402

with tempfile.TemporaryDirectory() as _td:
    _ok_py = Path(_td) / "ok.py"
    _ok_py.write_text("x = 1 + 2\n", encoding="utf-8")
    _ok_json = Path(_td) / "ok.json"
    _ok_json.write_text('{"a": 1}\n', encoding="utf-8")
    check("deterministic syntax verify passes on valid py and json",
          _deterministic_syntax_verify(_td, ["ok.py", "ok.json"]) == "")
    _bad_py = Path(_td) / "bad.py"
    _bad_py.write_text("def broken(:\n", encoding="utf-8")
    _err = _deterministic_syntax_verify(_td, ["ok.py", "bad.py"])
    check("deterministic syntax verify catches syntax error in py",
          "bad.py" in _err)

sys.exit(h.finish("verify_gate"))
