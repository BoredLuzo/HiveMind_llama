"""Test: destructive-action gate - classification + no false positives.

Part A (existing): _is_destructive_bash classification.
Part B (phase 1+2, 2026-08-31): checks the _destructive_gate outcome SEPARATELY for
log output (level + classification) and the model-visible tool-result string.
The model text must be byte-identical to the existing template in all deny cases
(deliberately kept): [DESTRUCTIVE GATE: DECLINED] ... The command was NOT executed.
timeout / no pause event / empty answer -> WARNING log with classification;
real 'No' -> INFO DECLINED; confirmation -> INFO CONFIRMED + None (execute).
"""
import asyncio
import logging
import os
import sys
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.runner import (
    _is_destructive_bash,
    _is_destructive_python,
    _destructive_gate,
    _current_run_id,
    _pause_timeout_s,
)
from infra import run_control

passed = 0
failed = 0


def check(label, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {label}{extra}")
    else:
        failed += 1
        print(f"  FAIL {label}{extra}")


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _mock_wait(canned):
    async def _m(*a, **k):
        return canned
    return _m


def _expected_deny(answer):
    return (
        f"[DESTRUCTIVE GATE: DECLINED] The action was declined by the user: "
        f"'{answer}'. The command was NOT executed. "
        f"Try a less destructive alternative."
    )


def _run_gate(canned_answer):
    """Mocks wait_for_resume and calls _destructive_gate.

    Returns: (tool_result, [log_records]) - log and model text separate.
    """
    capture = _Capture()
    logger = logging.getLogger("hivemind.tools")
    prev_level = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(capture)
    _current_run_id.set("gate_test")
    _pause_timeout_s.set(600)
    orig = run_control.wait_for_resume
    run_control.wait_for_resume = _mock_wait(canned_answer)
    try:
        result = asyncio.run(_destructive_gate("run_bash", {"cmd": "rm -rf /tmp/foo"}))
    finally:
        run_control.wait_for_resume = orig
        logger.setLevel(prev_level)
        logger.removeHandler(capture)
        run_control.cleanup_pause("gate_test")
        _current_run_id.set("")
    return result, capture.records


def _has_record(records, level, fragment):
    for r in records:
        if r.levelno == level and fragment in (r.getMessage() or ""):
            return True
    return False


# ═══════════════════════════════════════════════════════════════════════════
#  Part A - destructive classification (existing)
# ═══════════════════════════════════════════════════════════════════════════
def check_detection(label, cmd, expected):
    result = _is_destructive_bash(cmd)
    is_detected = result is not None
    extra = f" (matched: {result})" if result else ""
    check(f"detect {label}: {cmd[:60]}", is_detected == expected, extra)


# ── Destructive (expected: True) ──
check_detection("PowerShell Remove-Item recursive force", "Remove-Item -Recurse -Force C:\\temp", True)
check_detection("PowerShell Remove-Item force recursive", "Remove-Item -Force -Recurse C:\\temp", True)
check_detection("Unix rm -rf", "rm -rf /tmp/foo", True)
check_detection("Unix rm -r -f", "rm -r -f /tmp/foo", True)
check_detection("Windows del /F /S /Q", "del /F /S /Q C:\\temp\\*", True)
check_detection("format", "format D:", True)
check_detection("diskpart", "diskpart", True)
check_detection("git reset --hard", "git reset --hard HEAD~1", True)
check_detection("git push --force", "git push --force origin main", True)
check_detection("git push --force-with-lease", "git push --force-with-lease origin main", True)
check_detection("git clean -fdx", "git clean -fdx", True)
check_detection("DROP TABLE", "DROP TABLE users;", True)
check_detection("DROP DATABASE", "DROP DATABASE production;", True)
check_detection("TRUNCATE", "TRUNCATE TABLE logs;", True)
check_detection("Stop-Computer", "Stop-Computer", True)
check_detection("Restart-Computer", "Restart-Computer", True)
check_detection("Shutdown", "shutdown /s", True)
check_detection("taskkill", "taskkill /F /IM chrome.exe", True)
check_detection("icacls", "icacls file.txt /deny User:(W)", True)
check_detection("chmod -w", "chmod -w file.txt", True)
check_detection("cacls", "cacls file.txt /E /D User", True)
check_detection("reg add", "reg add HKLM\\Software\\...", True)
check_detection("reg delete", "reg delete HKLM\\Software\\...", True)
check_detection("Set-ItemProperty", "Set-ItemProperty -Path HKLM:\\...", True)
check_detection("New-ItemProperty", "New-ItemProperty -Path HKLM:\\...", True)

# ── Not destructive (expected: False) ──
check_detection("pytest", "pytest tests/ -x -q", False)
check_detection("npm test", "npm test", False)
check_detection("npm run build", "npm run build", False)
check_detection("pip install", "pip install requests", False)
check_detection("npm install", "npm install", False)
check_detection("git status", "git status", False)
check_detection("git diff", "git diff", False)
check_detection("git add", "git add file.py", False)
check_detection("git commit", "git commit -m 'fix'", False)
check_detection("git log", "git log --oneline", False)
check_detection("git checkout", "git checkout -b new-branch", False)
for _cmd in ("git checkout .", "git checkout ./", "git checkout HEAD .", "git checkout HEAD~1 a.py", "git checkout src/app.py",
             "git checkout HEAD Makefile", "git checkout -f", "git checkout -f main", "cd x && git checkout .",
             "git -C sub checkout .", "git switch --discard-changes main", "git switch -f main"):
    check_detection("git discards changes", _cmd, True)
for _cmd in ("git checkout main", "git checkout feature/login", "git checkout v1.8.8", "git checkout 2.x", "git checkout main 2>&1",
             "git checkout main && ls -la", "git checkout main\nls src", "git checkout -b fix/app.py", "git checkout -t origin/dev",
             "git checkout -", "git switch main", "git switch -c new"):
    check_detection("git keeps changes", _cmd, False)
check_detection("mkdir", "mkdir new_dir", False)
check_detection("touch", "touch new_file.py", False)
check_detection("echo", "echo hello", False)
check_detection("python script.py", "python script.py", False)
check_detection("ls", "ls -la", False)
check_detection("cat file", "cat file.txt", False)
check_detection("rm single file", "rm file.txt", False)  # no -r/-f flag
check_detection("del single file", "del file.txt", False)  # no /F /S /Q
check_detection("git push normal", "git push origin main", False)  # no --force
check_detection("git pull", "git pull origin main", False)
check_detection("Remove-Item without flags", "Remove-Item file.txt", False)
check_detection("Write-Output", "Write-Output 'hello world'", False)
check_detection("node server.js", "node server.js", False)
# ── Live-Befund 2026-08-07: \bformat\b matchte Format-Table -> False-Positive ──
check_detection("PowerShell Format-Table", "Get-ChildItem -Recurse -File | Sort-Object FullName | Format-Table Name, Length", False)
check_detection("PowerShell Format-List", "Get-ChildItem | Format-List *", False)
check_detection("Python format()", "python -c \"print('{}'.format(42))\"", False)
check_detection("format with drive (really destructive)", "format D:", True)
check_detection("format /q drive", "format D: /q", True)


# ── run_python: reading an absolute path is not destructive ──────────────
def check_python(label, code, expected):
    result = _is_destructive_python(code)
    check(f"python {label}", (result is not None) == expected,
          f" (matched: {result})" if result else "")


check_python("absolute read",
             "open('C:/Users/x/Desktop/tetris/script.js', 'r', encoding='utf-8').read()",
             False)
check_python("absolute read default mode",
             "open('C:/tmp/a.txt').read()", False)
check_python("relative write",
             "open('out.txt', 'w').write('x')", False)
check_python("absolute write",
             "open('C:/tmp/out.txt', 'w').write('x')", True)
check_python("absolute append",
             "open('/tmp/out.txt', mode='a').write('x')", True)
check_python("absolute r+",
             "open('C:/tmp/a.txt', 'r+').read()", True)
check_python("os.remove is still destructive",
             "import os\nos.remove('C:/tmp/a.txt')", True)
check_python("compile/read check is not destructive",
             "compile(code, 'script.js', '')", False)
_res_read = asyncio.run(_destructive_gate(
    "run_python",
    {"code": "open('C:/Users/x/tetris/script.js', 'r', encoding='utf-8').read()"}))
check("read-only absolute open does not open the gate", _res_read is None)


# ═══════════════════════════════════════════════════════════════════════════
#  Part B - gate outcome: log output and tool-result string checked separately
# ═══════════════════════════════════════════════════════════════════════════
print()
print("-- Part B: _destructive_gate outcome (log + model text separate) --")

# B1: confirmation -> None (execute), log INFO BESTAETIGT/CONFIRMED (language-robust)
res, recs = _run_gate("yes")
check("B1 confirm -> None", res is None)
check("B1 log INFO BESTAETIGT",
      _has_record(recs, logging.INFO, "BESTAETIGT") or _has_record(recs, logging.INFO, "CONFIRMED"))

# B2: real 'no' -> DECLINED template (byte-identical), log INFO DECLINED
res, recs = _run_gate("no")
check("B2 deny result == template", res == _expected_deny("no"))
check("B2 result contains NOT executed", res is not None and "The command was NOT executed." in res)
check("B2 log INFO ABGELEHNT",
      _has_record(recs, logging.INFO, "ABGELEHNT") or _has_record(recs, logging.INFO, "DECLINED"))

# B3: timeout -> SAME template (byte-identical), log WARNING (timeout)
_timeout = "[ask_user TIMEOUT: no response after 600s]"
res, recs = _run_gate(_timeout)
check("B3 timeout result == template", res == _expected_deny(_timeout))
check("B3 result contains NOT executed", res is not None and "The command was NOT executed." in res)
check("B3 log WARNING (timeout)", _has_record(recs, logging.WARNING, "NOT EXECUTED (timeout)"))

# B4: no pause event -> SAME template, log WARNING (no_pause_event)
_noev = "[ask_user ERROR: no pause event]"
res, recs = _run_gate(_noev)
check("B4 no_event result == template", res == _expected_deny(_noev))
check("B4 result contains NOT executed", res is not None and "The command was NOT executed." in res)
check("B4 log WARNING (no_pause_event)", _has_record(recs, logging.WARNING, "NOT EXECUTED (no_pause_event)"))

# B5: empty answer -> SAME template, log WARNING (empty_answer)
res, recs = _run_gate("")
check("B5 empty result == template", res == _expected_deny(""))
check("B5 result contains NOT executed", res is not None and "The command was NOT executed." in res)
check("B5 log WARNING (empty_answer)", _has_record(recs, logging.WARNING, "NOT EXECUTED (empty_answer)"))

# B6: no dead TIMEOUT branch - all deny cases use the DECLINED template
res, _recs = _run_gate("")
check("B6 no dead TIMEOUT text",
      res is not None and "DESTRUCTIVE GATE: DECLINED" in res and "DESTRUCTIVE GATE: TIMEOUT" not in res)

# ═══════════════════════════════════════════════════════════════════════════
#  Part C - destructive gate timeout cap (2026-12-15 live idle finding)
#  The gate used to inherit the 600 s pause timeout; an unanswered card left
#  the run idle for 10 minutes. duo_destructive_gate_timeout_s caps it and
#  can only shorten the wait (fail-closed behavior stays unchanged).
# ═══════════════════════════════════════════════════════════════════════════
print()
print("-- Part C: destructive-gate timeout cap --")
from core.state import settings as _state_settings  # noqa: E402

_MISSING = object()
_prev_cap = _state_settings.get("duo_destructive_gate_timeout_s", _MISSING)
_prev_env = os.environ.get("HIVEMIND_DESTRUCTIVE_GATE_TIMEOUT_S")
_ENV_KEY = "HIVEMIND_DESTRUCTIVE_GATE_TIMEOUT_S"


def _probe_gate_timeout(cap, base, env=None):
    """Run the gate with a mocked wait and return the timeout it passed."""
    captured = []
    _state_settings["duo_destructive_gate_timeout_s"] = cap
    if env is None:
        os.environ.pop(_ENV_KEY, None)
    else:
        os.environ[_ENV_KEY] = str(env)

    async def _mock_wait(run_id, timeout_s=600):
        captured.append(timeout_s)
        return "yes"

    orig = run_control.wait_for_resume
    run_control.wait_for_resume = _mock_wait
    tok_rid = _current_run_id.set("gate_timeout_probe")
    tok_to = _pause_timeout_s.set(base)
    try:
        asyncio.run(_destructive_gate("run_bash", {"cmd": "rm -rf /tmp/foo"}))
    finally:
        run_control.wait_for_resume = orig
        _pause_timeout_s.reset(tok_to)
        _current_run_id.reset(tok_rid)
        run_control.cleanup_pause("gate_timeout_probe")
    return captured[-1] if captured else None


try:
    check("C1 setting 60 caps legacy 600", _probe_gate_timeout(60, 600) == 60)
    check("C2 setting 0 falls back to legacy 600", _probe_gate_timeout(0, 600) == 600)
    check("C3 cap never extends legacy timeout (900 > 600)", _probe_gate_timeout(900, 600) == 600)
    check("C4 shorter legacy pause timeout still wins (5 < 60)", _probe_gate_timeout(60, 5) == 5)
    check("C5 env override wins over setting (30 < 60)", _probe_gate_timeout(60, 600, env=30) == 30)

    # Real wait: base 2 s, cap 1 s -> must fail closed after ~1 s, not 2 s.
    _state_settings["duo_destructive_gate_timeout_s"] = 1
    os.environ.pop(_ENV_KEY, None)
    tok_rid = _current_run_id.set("gate_timeout_real")
    tok_to = _pause_timeout_s.set(2)
    _t0 = time.monotonic()
    try:
        _res = asyncio.run(_destructive_gate("run_bash", {"cmd": "rm -rf /tmp/foo"}))
        _dt = time.monotonic() - _t0
    finally:
        _pause_timeout_s.reset(tok_to)
        _current_run_id.reset(tok_rid)
        run_control.cleanup_pause("gate_timeout_real")
    check("C6 real wait honors the 1s cap instead of the 2s base",
          _dt < 1.8 and "no response after 1s" in (_res or ""), f"dt={_dt:.2f}s")
    check("C7 capped timeout still fails closed",
          _res is not None and "DESTRUCTIVE GATE: DECLINED" in _res
          and "The command was NOT executed." in _res)
finally:
    if _prev_cap is _MISSING:
        _state_settings.pop("duo_destructive_gate_timeout_s", None)
    else:
        _state_settings["duo_destructive_gate_timeout_s"] = _prev_cap
    if _prev_env is None:
        os.environ.pop(_ENV_KEY, None)
    else:
        os.environ[_ENV_KEY] = _prev_env

print()
print(f"{'='*50}")
print(f"  {passed} passed, {failed} failed  (total {passed + failed})")
# ── DRIVE-REWRITE BLOCKLIST (audit 2026-10-24): the /c/ -> C:/ rewrite can
# complete a dangerous pattern; the rewritten command must be re-checked. ──
from pathlib import Path as _P_ex  # noqa: E402
_src_ex = (_P_ex(__file__).resolve().parent.parent / "tools" / "handlers" / "exec_tools.py").read_text(encoding="utf-8", errors="replace")
check("the drive rewrite re-runs the blocklist on the fixed command",
      "BLOCKLIST-RECHECK" in _src_ex
      and _src_ex.index("_cmd_unix_fixed = re.sub(") < _src_ex.index("_bl_rewrite = _bash_blocklisted(cmd)")
      # A3 adds an identity init before the win32 block; the rewrite-time
      # assignment is the last one.
      < _src_ex.rindex("_cmd_translated = cmd"))


print(f"{'='*50}")
# ── Plain-English destructive reasons (never dump raw regexes to user/Telegram) ──
from tools.runner import _describe_destructive_reason  # noqa: E402
for _sample_cmd in (
    "git checkout HEAD -- src/civ.js",
    "git reset --hard HEAD~1",
    "rm -rf ./dist",
    "DROP TABLE users;",
):
    _m_pat = _is_destructive_bash(_sample_cmd)
    _desc = _describe_destructive_reason("run_bash", _m_pat or "")
    check(f"plain-English reason for {_sample_cmd!r} has no raw regex",
          bool(_m_pat) and bool(_desc) and "\\b" not in _desc and "(?:" not in _desc and "\\s+" not in _desc,
          repr(_desc))
_py_pat = _is_destructive_python("import os; os.remove('a.txt')")
_py_desc = _describe_destructive_reason("run_python", _py_pat or "")
check("plain-English reason for os.remove has no raw regex",
      bool(_py_pat) and "\\b" not in _py_desc and "Deletes files" in _py_desc,
      repr(_py_desc))

sys.exit(0 if failed == 0 else 1)
