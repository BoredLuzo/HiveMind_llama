


from __future__ import annotations

import re
import os
import shutil
import sys
from pathlib import Path
import asyncio
import logging
from dataclasses import dataclass
from typing import Optional

from settings import load_settings
_settings = load_settings()
_logger = logging.getLogger("test_runner")

try:
    from hive_functions.language_config import detect_project_languages, LANGUAGE_RUNNERS
except ImportError:
    try:
        from language_config import detect_project_languages, LANGUAGE_RUNNERS
    except ImportError:
        # Fallback: add hive_functions dir to sys.path and retry
        _hf_dir = os.path.dirname(os.path.abspath(__file__))
        if _hf_dir not in sys.path:
            sys.path.insert(0, _hf_dir)
        from language_config import detect_project_languages, LANGUAGE_RUNNERS


@dataclass
class TestResult:
    success: bool
    language: str
    command: str
    failure_count: int
    error_lines: list[str]
    raw_output: str
    inject_msg: str = ""
    runner_error: bool = False  # the test command could not be started

    def is_clean(self) -> bool:
        return self.success and self.failure_count == 0

    def no_tests_ran(self) -> bool:
        """Nothing to judge by. Every other result that is not clean is red."""
        return not self.success and self.failure_count == 0 and (
            self.runner_error or not self.command or found_no_tests(self.raw_output))

    def summary(self) -> str:
        if self.is_clean():
            return f"✅ Tests passed ({self.language})"
        return (
            f"❌ {self.failure_count} failure(s) ({self.language})\n"
            + "\n".join(self.error_lines[:10])
        )


def _parse_failures(output: str, language: str) -> tuple[int, list[str]]:
    """
    Extracts the failure count and relevant error lines from test output.
    Language-specific patterns — no regex wildcard chaos.
    """
    lines = output.splitlines()
    errors: list[str] = []
    count = 0

    if language == "python":
        for line in lines:
            m = re.search(r"(\d+) failed", line)
            if m:
                count = max(count, int(m.group(1)))
            if (
                line.startswith("FAILED")
                or "AssertionError" in line
                or "Error:" in line
                or "Exception:" in line
                or line.lstrip().startswith("E   ")
                or re.search(r"\b[\w./\\-]+\.py:\d+:", line)
            ):
                errors.append(line.strip())

    elif language in ("javascript", "typescript", "astro"):
        # jest/vitest: "Tests: 3 failed, 5 passed"
        for line in lines:
            m = re.search(r"(\d+) failed", line)
            if m:
                count = max(count, int(m.group(1)))
            if "✕" in line or "× " in line or "FAIL " in line or "Error:" in line:
                errors.append(line.strip())

    elif language == "rust":
        # cargo test: "test result: FAILED. 2 passed; 1 failed"
        for line in lines:
            m = re.search(r"(\d+) failed", line)
            if m:
                count = max(count, int(m.group(1)))
            if line.strip().startswith("FAILED") or "panicked" in line:
                errors.append(line.strip())

    elif language == "go":
        # go test: "FAIL" + "--- FAIL: TestName"
        for line in lines:
            if line.startswith("--- FAIL:"):
                count += 1
                errors.append(line.strip())
            elif "panic:" in line:
                errors.append(line.strip())

    elif language in ("java", "csharp"):
        # maven/dotnet: "Tests run: 5, Failures: 2" or "Failed: 3"
        for line in lines:
            m = re.search(r"[Ff]ailed[:\s]+(\d+)", line)
            if m:
                count = max(count, int(m.group(1)))
            if "[ERROR]" in line or "FAILED" in line:
                errors.append(line.strip())

    else:
        # triggered on "error handling", "no failures detected", "default_error_handler"
        # → false-positive failures for tests that run successfully.
        _err_pat = re.compile(r'\b(error|exception|traceback|failed?|assert)\b', re.IGNORECASE)
        _fp_skip = ("no error", "no errors", "no fail", "no failure", "no failures",
                    "without error", "without errors", "handle", "handler",
                    "error handling", "error_handler", "on_error", "onerror",
                    "not fail", "not failed", "cannot fail", "should not",
                    "0 errors", "0 failed", "zero errors")
        for line in lines:
            lower = line.lower()
            if _err_pat.search(lower) and not any(fp in lower for fp in _fp_skip):
                errors.append(line.strip())
        count = len(errors)

    # limit error lines to relevant ones: max 25, prioritize stacktrace & pytest E-lines
    errors = [e for e in errors if e][:25]
    return count, errors


# TESTMAP (2026-10-23): a scoped run (edit→test mapping) that matched no
# test at all must NOT count as a red suite — jest/vitest print variations
# of "no tests found" and exit 1. Also exported for the completion veto,
# which needs the same classification for full-suite runs.
NO_TESTS_RE = re.compile(
    r"no tests found|no test files found|nothing to (?:run|test)"
    r"|no tests ran|collected 0 items|missing script|no test specified"
    r"|no module named pytest\b", re.IGNORECASE)
# pytest also says "no tests ran" when a test file does not even import
_RUN_ERRORS_RE = re.compile(r"\b[1-9]\d* errors?\b", re.IGNORECASE)


def found_no_tests(raw: str) -> bool:
    raw = raw or ""
    return bool(NO_TESTS_RE.search(raw)) and not _RUN_ERRORS_RE.search(raw)


_MAX_SCOPED_PATHS = 8


def _resolve_scoped_target(p: str, workspace: str) -> str:
    """Resolve *p* inside *workspace*, preserving pytest `file.py::node_id` suffixes."""
    raw = str(p or "").strip()
    if not raw or "\x00" in raw or "\r" in raw or "\n" in raw:
        raise ValueError(f"Invalid test target '{p}'")
    file_part, sep, node_id = raw.partition("::")
    if sep and (not file_part.strip() or not node_id.strip()):
        raise ValueError(f"Invalid pytest node target '{p}'")
    ws_root = Path(workspace).resolve()
    fp = file_part.strip()
    if fp.startswith("-"):
        raise ValueError(f"Invalid test target '{p}'")
    cand = (ws_root / fp).resolve() if not os.path.isabs(fp) else Path(fp).resolve()
    try:
        rel = cand.relative_to(ws_root).as_posix()
    except ValueError as exc:
        raise ValueError(f"Test target '{p}' resolves outside workspace '{ws_root}'") from exc
    if not rel:
        rel = "."
    if rel.startswith("-"):
        raise ValueError(f"Invalid test target '{p}'")
    return f"{rel}::{node_id.strip()}" if sep else rel


def _quote_path(p: str, workspace: str) -> str:
    """Workspace-relative, forward-slash, cmd.exe-safe (double quotes when
    needed — single quotes are not quoting on Windows shells). Rejects any
    path that resolves outside the workspace."""
    rel = _resolve_scoped_target(p, workspace)
    return f'"{rel}"' if re.search(r"[\s&^%!()]", rel) else rel


def _build_builtin_test_argv(
    lang: str,
    cmd_tpl: str,
    targets: Optional[list[str]],
    workspace: str,
) -> Optional[list[str]]:
    """Build an explicit argv list for known built-in test runners.

    Returns None for custom or shell-chained commands so they keep using
    create_subprocess_shell without breaking existing behavior.
    """
    norm = re.sub(r"\s+2>&1\s*$", "", str(cmd_tpl or "").strip())
    if lang == "python" and norm in (
        "python -m pytest -x -q",
        "python3 -m pytest -x -q",
        "python -m pytest -x -q {paths}",
        "python3 -m pytest -x -q {paths}",
    ):
        from infra.child_env import workspace_venv_python as _ws_venv_py
        ws_py_path = _ws_venv_py(workspace)
        py_exe = (
            str(ws_py_path)
            if ws_py_path is not None
            else (sys.executable or ("python" if sys.platform == "win32" else "python3"))
        )
        argv = [py_exe, "-m", "pytest", "-x", "-q"]
        if targets and "{paths}" in norm:
            argv.extend(_resolve_scoped_target(t, workspace) for t in targets)
        return argv
    if lang in ("javascript", "typescript", "astro") and norm in (
        "npm test",
        "npm test -- {paths}",
    ):
        npm_bin = shutil.which("npm") or "npm"
        if targets and "{paths}" in norm:
            return [npm_bin, "test", "--", *(_resolve_scoped_target(t, workspace) for t in targets)]
        return [npm_bin, "test"]
    if lang == "rust" and norm == "cargo test":
        return [shutil.which("cargo") or "cargo", "test"]
    if lang == "go" and norm == "go test ./...":
        return [shutil.which("go") or "go", "test", "./..."]
    if lang == "java" and norm == "mvn test -q":
        return [shutil.which("mvn") or "mvn", "test", "-q"]
    if lang == "csharp" and norm == "dotnet test":
        return [shutil.which("dotnet") or "dotnet", "test"]
    return None


async def run_tests(
    workspace: str,
    timeout: int = 60,
    lang_override: Optional[str] = None,
    chat_id: str = "",
    paths: Optional[list[str]] = None,
) -> TestResult:


    langs = [lang_override] if lang_override else detect_project_languages(workspace)

    if not langs:
        return TestResult(
            success=False, language="unknown", command="",
            failure_count=0, error_lines=["No detectable language/test runner in workspace"],
            raw_output="", inject_msg="⚠️ No test runner detected — verify manually."
        )

    lang = None
    cmd = None
    scoped_template = None
    for l in langs:
        _cfg = LANGUAGE_RUNNERS.get(l, {})
        c = _cfg.get("test_cmd")
        if c and "{file}" not in c:
            lang = l
            cmd = c
            if paths:
                scoped_template = _cfg.get("test_cmd_scoped")
            break

    if not cmd:
        return TestResult(
            success=False, language=langs[0], command="",
            failure_count=0, error_lines=["No test_cmd configured for this language"],
            raw_output="", inject_msg="⚠️ No test command configured — verify manually."
        )

    try:
        # SPAWN-SESSION (2026-09-19): start_new_session makes proc.pid a
        # process-group leader on POSIX — the tree-kill on timeout then
        # really kills the whole tree (pytest/npm children), not just the
        # /bin/sh wrapper. Windows keeps taskkill /T.
        from tools.sandbox import spawn_kwargs as _spawn_kwargs, kill_tree_and_reap as _kill_reap
        from infra.child_env import tool_env as _tool_env

        def _workspace_test_env(ws: str) -> dict[str, str]:
            env = _tool_env(workspace=ws)
            pp_parts = [p for p in (os.path.join(ws, "src"), ws, env.get("PYTHONPATH", "")) if p]
            # Prepend workspace roots so in-repo imports win over site-packages.
            env["PYTHONPATH"] = os.pathsep.join(pp_parts)
            return env

        _cached_env = _workspace_test_env(workspace)

        async def _spawn_decode(run_cmd: str, run_argv: Optional[list[str]] = None) -> tuple[str, int]:
            """Run *run_argv* via exec (built-in runners) or *run_cmd* via shell
            (custom commands), return (output, exit code). Raises TimeoutError
            after tree-killing the process group (shared kill path)."""
            if run_argv is not None:
                proc = await asyncio.create_subprocess_exec(
                    *run_argv,
                    cwd=workspace,
                    stdin=asyncio.subprocess.DEVNULL,  # with a console Vitest watches and never ends
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    env=dict(_cached_env),
                    **_spawn_kwargs(),
                )
            else:
                proc = await asyncio.create_subprocess_shell(
                    run_cmd,
                    cwd=workspace,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    env=dict(_cached_env),
                    **_spawn_kwargs(),
                )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                # TREE-KILL (2026-09-13): the shared helper kills the whole
                # tree (taskkill /T on Windows — slower binary, hence 10 s —
                # killpg on POSIX) and reaps the wrapper.
                await asyncio.shield(_kill_reap(proc, taskkill_timeout=10))
                raise

            return stdout.decode("utf-8", errors="replace"), int(proc.returncode if proc.returncode is not None else -1)

        lang = lang or ""
        _full_cmd = cmd
        _full_argv = _build_builtin_test_argv(lang, _full_cmd, None, workspace)
        _run_argv = _full_argv
        if scoped_template and paths:
            _scoped_slice = paths[:_MAX_SCOPED_PATHS]
            cmd = scoped_template.format(
                paths=" ".join(_quote_path(p, workspace) for p in _scoped_slice))
            _run_argv = _build_builtin_test_argv(lang, scoped_template, _scoped_slice, workspace)
            _logger.info("[TESTMAP] scoped run: %s", cmd)
        try:
            raw, returncode = await _spawn_decode(cmd, _run_argv)
        except asyncio.TimeoutError:
            return TestResult(
                success=False, language=lang, command=cmd,
                failure_count=0,
                error_lines=[f"Test command timed out after {timeout}s"],
                raw_output="TIMEOUT",
                inject_msg=f"[TEST-RESULT] ❌ Test timeout ({timeout}s) — command: {cmd}"
            )

        success = returncode == 0
        failure_count, error_lines = (0, []) if success else _parse_failures(raw, lang)

        # TESTMAP FALLBACK: the scoped command matched no test at all
        # (renamed test file, npm script that ignores extra args) — that is
        # "nothing to verify", not "failing". Re-run the full suite once.
        if scoped_template and paths and not success and found_no_tests(raw):
            _logger.info("[TESTMAP] scoped run matched nothing — falling back to full suite")
            cmd = _full_cmd
            _run_argv = _full_argv
            try:
                raw, returncode = await _spawn_decode(cmd, _run_argv)
            except asyncio.TimeoutError:
                return TestResult(
                    success=False, language=lang, command=cmd,
                    failure_count=0,
                    error_lines=[f"Test command timed out after {timeout}s"],
                    raw_output="TIMEOUT",
                    inject_msg=f"[TEST-RESULT] ❌ Test timeout ({timeout}s) — command: {cmd}"
                )
            success = returncode == 0
            failure_count, error_lines = (0, []) if success else _parse_failures(raw, lang)

        # Test history: record per-test outcomes for flaky detection
        if chat_id:
            try:
                _ids = _parse_test_ids(raw, lang)
                _outcome = "fail" if not success else "pass"
                _results = {tid: _outcome for tid in _ids}
                if _results:
                    from context.chat import update_test_history
                    update_test_history(chat_id, _results)
            except (ImportError, OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
                _logger.debug("test history update skipped: %s", exc)

        # (suggested_action="rerun" in the dead function). Now: a failed run
        if not success:
            try:
                _hist: dict = {}
                if chat_id:
                    from context.chat import _load_chat_context
                    _cc = _load_chat_context(chat_id)
                    if isinstance(_cc, dict):
                        _hist = _cc
                _cls = classify_test_failure(raw, lang, _hist)
                if _cls.get("type") == "flaky" and _cls.get("suggested_action") == "rerun":
                    try:
                        raw2, rc2 = await _spawn_decode(cmd, _run_argv)
                    except asyncio.TimeoutError:
                        raw2, rc2 = "TIMEOUT", -1
                    success2 = rc2 == 0
                    failure2, errors2 = _parse_failures(raw2, lang)
                    if success2 and failure2 > 0:
                        success2 = False
                    if success2:
                        if chat_id:
                            try:
                                _ids2 = _parse_test_ids(raw2, lang)
                                from context.chat import update_test_history
                                update_test_history(chat_id, {tid: "pass" for tid in _ids2})
                            except (ImportError, OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
                                _logger.debug("test history update after clean rerun skipped: %s", exc)
                        # in the success case not emitted anywhere).
                        _logger.info("[FLAKY-RERUN] %s", "clean rerun")
                        inject2 = _build_inject_message(
                            success=True, lang=lang, cmd=cmd,
                            failure_count=0, error_lines=[],
                            raw=raw2,
                        )
                        return TestResult(
                            success=True, language=lang, command=cmd,
                            failure_count=0, error_lines=[],
                            raw_output=raw2,
                            inject_msg=f"[flaky rerun clean] {inject2}",
                        )
            except (ImportError, OSError, ValueError, TypeError, AttributeError, KeyError, IndexError) as exc:
                _logger.debug("flaky-test rerun check skipped: %s", exc)

        inject = _build_inject_message(
            success=success,
            lang=lang,
            cmd=cmd,
            failure_count=failure_count,
            error_lines=error_lines,
            raw=raw,
        )

        return TestResult(
            success=success, language=lang, command=cmd,
            failure_count=failure_count, error_lines=error_lines,
            raw_output=raw, inject_msg=inject,
        )

    except Exception as e:
        return TestResult(
            success=False, language=lang or "unknown", command=cmd or "",
            failure_count=0, error_lines=[str(e)],
            raw_output="", inject_msg=f"⚠️ Test runner error: {e}",
            runner_error=True,
        )


def failure_headline(failure_count: int) -> str:
    return f"{failure_count} test failure(s)" if failure_count else "The test run failed"


def _build_inject_message(
    success: bool,
    lang: str,
    cmd: str,
    failure_count: int,
    error_lines: list[str],
    raw: str,
) -> str:


    if success:
        return f"[TEST-RESULT] ✅ All tests passed ({lang}). Command: {cmd}"

    if failure_count == 0 and found_no_tests(raw):
        tail = (raw or "")[-400:].strip()
        return (
            f"[TEST-RESULT] ⚠️ No tests found ({lang}). Command: {cmd}"
            + (f"\n{tail}" if tail else "")
        )

    header = f"[TEST-RESULT] ❌ {failure_headline(failure_count)} ({lang})\nCommand: {cmd}\n"

    if error_lines:
        errors = "\n".join(f"  {l}" for l in error_lines)
        body = f"Errors:\n{errors}"
    else:
        body = f"Output (tail):\n{raw[-1500:].strip()}"

    footer = "\n\nFix the above failures. Run tests again after fixing."
    return header + body + footer



# ── Test Failure Classification ────────────────────────────────────────────

_CLASSIFY: dict[str, dict[str, list[tuple[str, float]]]] = {
    "python": {
        "dependency": [
            (r"ModuleNotFoundError: No module named '([\w.-]+)'", 0.95),
            (r"ImportError:.*No module named '([\w.-]+)'", 0.90),
        ],
        "compile": [
            (r'^\s*File "([^"]+)", line (\d+)', 0.85),
            (r"SyntaxError:", 0.95),
            (r"IndentationError:", 0.95),
        ],
        "logic": [
            (r"AssertionError:", 0.90),
            (r"assert .+ ==", 0.80),
        ],
        "timeout": [
            (r"Test command timed out after (\d+)s", 0.95),
        ],
    },
    "rust": {
        "compile": [
            (r"error\[E\d+\]:", 0.95),
            (r"\s+-->\s+([^:]+):(\d+):(\d+)", 0.95),
        ],
        "logic": [
            (r"thread '.*' panicked at", 0.90),
            (r"assertion .* failed", 0.85),
        ],
        "dependency": [
            (r"error\[E0432\]:.*import", 0.85),
            (r"error\[E0433\]:.*use of undeclared", 0.85),
        ],
    },
    "go": {
        "compile": [
            (r"^(.+?\.go):(\d+):(\d+): (.+)", 0.95),
            (r"syntax error:", 0.95),
        ],
        "logic": [
            (r"--- FAIL: (\w+)", 0.90),
            (r"panic:", 0.85),
        ],
        "dependency": [
            (r'cannot find package "([^"]+)"', 0.95),
        ],
    },
    "javascript": {
        "dependency": [
            (r"Cannot find module '([^']+)'", 0.95),
            (r"Error: Cannot find module '([^']+)'", 0.95),
        ],
        "compile": [
            (r"SyntaxError:", 0.95),
            (r"TypeError:", 0.80),
            (r"ReferenceError:", 0.85),
        ],
        "logic": [
            (r"Expected:", 0.75),
            (r"Received:", 0.75),
        ],
    },
    "typescript": {
        "dependency": [
            (r"Cannot find module '([^']+)'", 0.95),
        ],
        "compile": [
            (r"error TS\d+:", 0.95),
            (r"SyntaxError:", 0.95),
        ],
        "logic": [
            (r"Expected:", 0.75),
            (r"Received:", 0.75),
        ],
    },
    "java": {
        "compile": [
            (r"error:\s", 0.90),
            (r"\[ERROR\].*:[0-9]+,\d+", 0.85),
        ],
        "logic": [
            (r"FAILED", 0.70),
            (r"junit\.framework\.AssertionFailedError", 0.95),
        ],
        "dependency": [
            (r"package ([^\s]+) does not exist", 0.95),
        ],
    },
    "csharp": {
        "compile": [
            (r"error CS\d+:", 0.95),
        ],
        "logic": [
            (r"FAILED", 0.70),
        ],
        "dependency": [
            (r"CS0246:.*type or namespace name", 0.85),
        ],
    },
}


def _extract_missing_package(output: str, language: str = "") -> str | None:
    """Extract the missing package name from a dependency error."""
    dep_patterns = _CLASSIFY.get(language, {}).get("dependency", [])
    for pattern, _conf in dep_patterns:
        m = re.search(pattern, output, re.MULTILINE)
        if m and m.groups():
            return m.group(1).strip()
    return None


def _parse_test_ids(output: str, language: str) -> list[str]:
    """Extract individual test names/IDs from test runner output."""
    ids: list[str] = []

    if language == "python":
        # pytest: "FAILED test_file.py::test_name - ..." or "test_file.py::test_name PASSED"
        for m in re.finditer(r"(\S+::\S+)\s+(PASSED|FAILED)", output):
            ids.append(m.group(1))
        # Also catch: "test_file.py::test_name" in error traces
        for m in re.finditer(r"FAILED\s+(\S+\.py::\S+)", output):
            tid = m.group(1).strip()
            if tid not in ids:
                ids.append(tid)

    elif language == "rust":
        # cargo: "test test_name ... FAILED" or "test test_name ... ok"
        for m in re.finditer(r"test\s+(\S+)\s+\.\.\.\s+(FAILED|ok)", output):
            ids.append(m.group(1))

    elif language in ("javascript", "typescript", "astro"):
        # jest/vitest: "✕ test name" or "× test name" or "✓ test name"
        # Examples: "✕ Button > renders correctly (45ms)" → "Button > renders correctly"
        #           "✓ App (23ms)" → "App"
        #           "× ComponentName > nested > deep test" → "ComponentName > nested > deep test"
        for m in re.finditer(r"[✕×✓]\s+(.+)(?:\s+\(\d+\s*m?s\))?\s*$", output, re.MULTILINE):
            ids.append(m.group(1).strip())

    elif language == "go":
        # go test: "--- FAIL: TestName"
        for m in re.finditer(r"--- (FAIL|PASS):\s+(\S+)", output):
            ids.append(m.group(2))

    elif language in ("java", "csharp"):
        # maven/dotnet: "  TestName.testMethod FAILED"
        for m in re.finditer(r"^\s+(\S+\.\S+)\s+(FAILED|PASSED)", output, re.MULTILINE):
            ids.append(m.group(1))

    return ids


def is_flaky(outcomes: list[str]) -> bool:
    """True if last 4 outcomes show alternating pass/fail pattern (genuine flakiness).

    Requires: minimum 3 outcomes, both pass AND fail present, AND at least one
    direction switch in each direction (pass->fail AND fail->pass). This prevents
    false-positives on genuine regressions like [pass, pass, fail, fail]."""
    recent = outcomes[-4:]
    if len(recent) < 3:
        return False
    if "pass" not in recent or "fail" not in recent:
        return False
    pass_to_fail = any(recent[i] == "pass" and recent[i + 1] == "fail" for i in range(len(recent) - 1))
    fail_to_pass = any(recent[i] == "fail" and recent[i + 1] == "pass" for i in range(len(recent) - 1))
    return pass_to_fail and fail_to_pass


def classify_test_failure(output: str, language: str, chat_history: dict | None = None) -> dict:
    """
    Classify test failure into: dependency | logic | flaky | compile | timeout | unknown.

    Returns {"type": str, "confidence": float, "affected_files": [...], "suggested_action": str}.
    Uses deterministic regex patterns + test history for flaky detection — no LLM call needed.
    """
    # 1. Check test history for flaky tests (multi-run comparison)
    if chat_history:
        _ids = _parse_test_ids(output, language)
        _hist = chat_history.get("test_history", {})
        if _ids and any(is_flaky(_hist.get(tid, {}).get("outcomes", [])) for tid in _ids):
            return {
                "type": "flaky",
                "confidence": 0.9,
                "affected_files": [],
                "suggested_action": "rerun",
            }

    # 2. Regex-based classification
    patterns = _CLASSIFY.get(language, {})
    best_type = "unknown"
    best_conf = 0.0

    for fail_type, rules in patterns.items():
        for pattern, confidence in rules:
            m = re.search(pattern, output, re.MULTILINE)
            if m and confidence > best_conf:
                best_type = fail_type
                best_conf = confidence

    if best_type == "unknown":
        if "TIMEOUT" in output or "timed out" in output.lower():
            best_type = "timeout"
            best_conf = 0.9

    affected_files: list[str] = []
    for m in re.finditer(r'(?:File "|--> |\.\/)([^\n"():]+)(?:"|:|\()', output):
        f = m.group(1).strip()
        if f and f not in affected_files and "." in f:
            affected_files.append(f)
    affected_files = affected_files[:5]

    actions = {
        "dependency": "install_dep",
        "logic":       "fix_code",
        "flaky":       "rerun",
        "compile":     "fix_compile",
        "timeout":     "ask_user",
        "unknown":     "ask_user",
    }

    return {
        "type": best_type,
        "confidence": round(best_conf, 2),
        "affected_files": affected_files,
        "suggested_action": actions.get(best_type, "ask_user"),
    }
