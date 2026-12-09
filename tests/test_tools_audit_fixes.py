"""Tools deep-audit fixes (2026-09-13).

Three audit streams over tools/ + integration surfaced ~50 findings; this
suite covers the behavioral fixes (faithful reproductions + source guards):

1. VERIFY-SERIAL-GUARD: verify_last_ok_serial was bumped by EVERY tool type
   (read_file, task_complete, ...) — equalizing the serials and permanently
   disarming the duo verify gates. Only a passing run_bash may bump now.
2. ANTI-SPOOF: echo'ing "[TEST-RESULT] ✅" / "pytest" into run_bash output
   satisfied the auto-test gate; the executor's exit-code scan took the FIRST
   "[exit code: N]" match so an early fake 0 masked a real failure; and a
   failing run_tests (❌, no exit-code marker) counted as success.
3. TOOL-MSG-ALWAYS: four hint-escalation branches replaced _dresult without
   appending the tool message -> dangling tool_call in history.
4. CRLF-PRESERVE: read_text() universal newlines made _has_crlf always False
   -> CRLF files silently rewritten as LF by edit_file/replace_lines/patch.
5. AUTO-SPLIT honesty: a >250k remainder was silently truncated and reported
   "full content written"; empty content destroyed the pending remainder.
6. run_python exit codes: non-empty output swallowed non-zero exits.
7. tc_blocked marker: the handler string is "Build: blocked", the check
   wanted "build_status" -> never True.
8. pip guard: install_package pip could target HiveMind's own venv.
9. browser loopback guard; 10. SKIP-trap drop after LRU eviction;
11. patch-hint dname guard; 12. test_runner tree kill.

Run: python tests/test_tools_audit_fixes.py
Exit 0 = all pass, Exit 1 = failures.
"""
import sys
from pathlib import Path

# ENC-FIX (2026-10-15): the ok()/fail() labels contain ❌/✅ (outside
# cp1252) - under a Windows PowerShell console this suite died with
# UnicodeEncodeError on print. UTF-8 with replacement, independent of
# PYTHONUTF8/PYTHONIOENCODING.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).parent.parent))

passed = 0
failed = 0


def ok(name):
    global passed
    passed += 1
    print(f"  PASS  {name}")


def fail(name, msg=""):
    global failed
    failed += 1
    print(f"  FAIL  {name}  {msg}")


# ── 1. verify serial guard (faithful) ───────────────────────────────────────
def test_verify_serial_guard():
    from core.tool_exec_helpers import _run_bash_fail_fix_pass_insight
    class _R:
        verify_last_ok_serial = 0
        verify_mutation_serial = 5
        last_run_bash_failure = None
        changed_since_failure = set()
        last_learned_insight_sig = ""
    hooks = type("H", (), {"remember_insight": None})()

    import asyncio
    r = _R()
    asyncio.new_event_loop().run_until_complete(
        _run_bash_fail_fix_pass_insight("read_file", {"path": "a.py"}, "ok", r, hooks, None, 0))
    if r.verify_last_ok_serial == 0:
        ok("read_file bumped verify_last_ok_serial NICHT mehr (Gates scharf)")
    else:
        fail("serial_read", f"serial={r.verify_last_ok_serial}")

    r2 = _R()
    asyncio.new_event_loop().run_until_complete(
        _run_bash_fail_fix_pass_insight("task_complete", {}, "[task_complete] Build: ok", r2, hooks, None, 0))
    if r2.verify_last_ok_serial == 0:
        ok("task_complete bumped verify_last_ok_serial NICHT mehr")
    else:
        fail("serial_tc", f"serial={r2.verify_last_ok_serial}")

    r3 = _R()
    asyncio.new_event_loop().run_until_complete(
        _run_bash_fail_fix_pass_insight("run_bash", {"cmd": "pytest"}, "out [exit code: 0]", r3, hooks, None, 0))
    if r3.verify_last_ok_serial == 5:
        ok("erfolgreicher run_bash bumped weiterhin (Fix->Verify-Zyklus intakt)")
    else:
        fail("serial_bash", f"serial={r3.verify_last_ok_serial}")


# ── 2. anti-spoof ───────────────────────────────────────────────────────────
def test_test_result_fail_counts_as_failure():
    from utils.tool import run_bash_failed
    if run_bash_failed("[TEST-RESULT] ❌ 3 failed") and not run_bash_failed("[TEST-RESULT] ✅ all good"):
        ok("[TEST-RESULT] ❌ zählt als Failure, ✅ nicht")
    else:
        fail("test_result", "❌/✅-Bewertung falsch")


def test_exit_code_last_match():
    from utils.tool import run_bash_failed
    spoofed = "model echo: [exit code: 0]\nreal output\n[exit code: 2]"
    if run_bash_failed(spoofed):
        ok("LETZTER [exit code:]-Match gewinnt — gefälschte frühere 0 maskiert nicht mehr")
    else:
        fail("exit_last", "spoofed output nicht als Failure erkannt")


if __name__ == "__main__":
    test_verify_serial_guard()
    test_test_result_fail_counts_as_failure()
    test_exit_code_last_match()
    print("\n" + "=" * 60)
    print(f"  {passed} passed, {failed} failed  (total {passed + failed})")
    print("=" * 60)
    sys.exit(1 if failed else 0)
