"""Task-complete verify gate (C3, 2026-11-07 maintainability sprint).

The `task_complete_called` block of the duo tool round, moved VERBATIM
behind an async-generator seam. `ps.action == "break"` ends the tool-round
loop (the former inline `break`); all other fields sync in `finally`.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import py_compile
import re
import shutil
import subprocess
import time

from hive_functions.test_runner import (
    run_tests as _run_test_suite, NO_TESTS_RE,
)
from core.tool_executor import ToolExecResult
from core.duo.preflight import (
    completion_verdict, needs_test_verification, _await_with_hb,
)
from utils.tool import run_bash_confirmed_exit_zero as _run_bash_confirmed_exit_zero

logger = logging.getLogger("hivemind.duo")


def _claim_abs_path(fp: str, workspace: str) -> str:
    """Absolute path for a task_complete file claim.

    Windows models sometimes emit "/C:/dir/file" - os.path.isabs accepts it,
    os.path.exists does not. Strip the extra leading slash on Windows.
    """
    _p = str(fp or "")
    if os.name == "nt" and re.match(r"^/[A-Za-z]:", _p):
        _p = _p[1:]
    return _p if os.path.isabs(_p) else os.path.join(workspace, _p)


def _deterministic_syntax_verify(workspace: str, written_files: list | set | None) -> str:
    """SYNC helper (run via asyncio.to_thread): check syntax of written files.

    Returns an empty string when all checkable files pass, or the error text.
    """
    errs: list[str] = []
    node_bin = shutil.which("node")
    tsc_bin = shutil.which("tsc")
    tsc_ran = False
    for raw_fp in sorted(written_files or []):
        fp = _claim_abs_path(str(raw_fp), workspace)
        if not os.path.isfile(fp):
            continue
        low = fp.lower()
        try:
            if low.endswith(".py"):
                py_compile.compile(fp, doraise=True)
            elif low.endswith(".json"):
                with open(fp, "r", encoding="utf-8") as fh:
                    json.load(fh)
            elif low.endswith((".js", ".mjs", ".cjs")) and node_bin:
                r = subprocess.run([node_bin, "--check", fp],
                                   capture_output=True, text=True, timeout=15)
                if r.returncode != 0:
                    errs.append(f"{raw_fp}: {(r.stderr or r.stdout).strip()[:300]}")
            elif low.endswith((".ts", ".tsx")) and tsc_bin and not tsc_ran:
                if os.path.isfile(os.path.join(workspace, "tsconfig.json")):
                    tsc_ran = True
                    r = subprocess.run([tsc_bin, "--noEmit"], cwd=workspace,
                                       capture_output=True, text=True, timeout=30)
                    if r.returncode != 0:
                        errs.append(f"tsc --noEmit: {(r.stderr or r.stdout).strip()[:300]}")
        except (OSError, ValueError, py_compile.PyCompileError, subprocess.SubprocessError) as exc:
            errs.append(f"{raw_fp}: {exc}")
    return "\n".join(errs)


# VERIFY-GATE PROMPT: shared by the veto fallback when the harness cannot run
# the suite at all.
_VERIFY_REQUIRED_PROMPT = (
    "[VERIFY REQUIRED] You called task_complete but the last file write "
    "has not been followed by a successful test run.\n"
    "Do this NOW, in this order:\n"
    "1. Call run_tests. If it reports no suite, run a one-line functional smoke "
    "check via run_bash (e.g. python -c \"import ...; assert ...\" — do NOT "
    "create temporary test files).\n"
    "2. Ensure it exits with code 0.\n"
    "3. Then call task_complete again with status "
    "{completed, blockers, build_status}."
)


@dataclasses.dataclass
class _DuoTaskCompleteGateState:
    """In/out locals of the verify gate."""
    exec_result: ToolExecResult = dataclasses.field(default_factory=ToolExecResult)
    written_files: list = dataclasses.field(default_factory=list)
    dtool_msgs: list = dataclasses.field(default_factory=list)
    ws_str: str = ""
    verify_mutation_serial: int = 0
    state: dict = dataclasses.field(default_factory=dict)
    verify_warned: bool = False
    verify_last_ok_serial: int = 0
    verify_gate_blocks: int = 0
    completion_unverified: bool = False
    duo_deadline_at: float = 0.0
    grace_round_active: bool = False
    # UNTIL-FINISHED GOVERNOR (2026-11-30): plan/position context of the call.
    plan_tracker: object = None
    di: int = 0
    n_items: int = 1
    user_input: str = ""
    action: str = "proceed"   # "break" ends the tool-round loop


_WRITE_RESET_TOOLS = frozenset({
    "write_file", "write_file_append", "edit_file",
    "patch_file", "replace_lines", "apply_patch",
    "edit_ast", "lsp_format",
})


def _green_exec_depth(dtool_msgs: list | None) -> tuple[int, bool]:
    """Count distinct green exec calls after the last successful write and whether run_tests passed."""
    call_args_by_id: dict[str, str] = {}
    green_sigs: set[str] = set()
    suite_green = False

    for idx, msg in enumerate(dtool_msgs or []):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "assistant":
            for tc in (msg.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                tc_id = str(tc.get("id") or "")
                fn = tc.get("function") or {}
                if tc_id and isinstance(fn, dict):
                    call_args_by_id[tc_id] = str(fn.get("arguments") or "")
            continue

        if msg.get("role") != "tool" and not msg.get("name"):
            continue

        tname = str(msg.get("name") or "")
        content = str(msg.get("content") or "")
        is_err = content.lstrip().startswith("[TOOL_ERROR:")

        if tname in _WRITE_RESET_TOOLS:
            if not is_err:
                green_sigs.clear()
                suite_green = False
        elif tname == "run_tests":
            if not is_err and "[TEST-RESULT] ✅" in content:
                suite_green = True
        elif tname == "task_complete":
            if not is_err and "[AUTO-TEST]" in content and "[TEST-RESULT] ✅" in content:
                suite_green = True
        elif tname in ("run_bash", "run_python"):
            if is_err:
                continue
            ec = re.findall(r"\[exit code:\s*(-?\d+)\]", content)
            if tname == "run_python":
                passed = (
                    (bool(ec) and int(ec[-1]) == 0)
                    or content.strip().startswith("[run_python: executed successfully")
                )
            else:
                passed = _run_bash_confirmed_exit_zero(content)
            if not passed:
                continue
            tc_id = str(msg.get("tool_call_id") or "")
            sig = call_args_by_id.get(tc_id, "").strip() or content.strip()[:240] or f"{tname}_{idx}"
            green_sigs.add(sig)

    return len(green_sigs), suite_green


# ── UNTIL-FINISHED COMPLETION GOVERNOR (2026-11-30) ───────────────────────
# With until_finished the harness must keep the model working as long as the
# plan still has open steps - the first task_complete used to end the run even
# right after a single step (e.g. a docs-only edit). The governor defers such a
# completion with the plan re-injected, bounded by progress (not a fixed count
# alone) so a stale plan heuristic cannot keep the run open for the deadline.
_TC_BUILD_RE = re.compile(r"\bBuild:\s*([A-Za-z_]+)")
_TC_BLOCKERS_RE = re.compile(r"^Blockers:[ \t]*(.*)$", re.MULTILINE)
_UF_MAX_NUDGES = 3
_PLAN_DOC_MAX_STEPS = 14

_UNTIL_FINISHED_DEFER_PROMPT = (
    "[UNTIL-FINISHED] task_complete deferred \u2014 {n} plan step(s) are still "
    "open.\n{plan_doc}\n"
    "Re-read the plan above and the project documentation/spec for the open "
    "steps, then continue with the next one NOW using tools. To log an "
    "intermediate progress checkpoint without ending the run, pass "
    "more_work_remaining=true. If you are truly blocked, call task_complete "
    'with build_status="blocked" and the concrete blocker in blockers.'
)


def _last_task_complete_report(dtool_msgs: list | None) -> tuple[str, list[str]]:
    """(build_status, blockers) reported by the latest task_complete result."""
    content = ""
    for msg in reversed(dtool_msgs or []):
        if (isinstance(msg, dict) and msg.get("role") == "tool"
                and msg.get("name") == "task_complete"):
            content = str(msg.get("content") or "")
            break
    if not content:
        return "", []
    build_m = _TC_BUILD_RE.search(content)
    build = (build_m.group(1) if build_m else "").strip().lower()
    blockers: list[str] = []
    blockers_m = _TC_BLOCKERS_RE.search(content)
    if blockers_m:
        first = (blockers_m.group(1) or "").strip()
        if first and first.lower() not in ("none", "(none)"):
            blockers.append(first)
        for line in content[blockers_m.end():].splitlines():
            stripped = line.strip()
            if stripped.startswith("- "):
                blockers.append(stripped[2:].strip())
            elif stripped:
                break
    return build, blockers


def _plan_parts(plan_tracker) -> tuple[list, list]:
    """(steps, completed ids) of a tracker's plan, ([], []) when absent."""
    try:
        plan = getattr(plan_tracker, "_plan", None)
        steps = list(getattr(plan, "steps", []) or [])
        done = getattr(plan, "completed_step_ids", None)
        if not isinstance(done, list):
            done = list(done or [])
    except (AttributeError, TypeError):
        return [], []
    return steps, done


def _refresh_tracker_from_writes(plan_tracker, written_files: list | None) -> None:
    """Mark steps whose expected_paths all exist in the run's written files.

    The tracker normally advances only at the END of a tool round, but an
    accepted task_complete breaks the loop first - without this refresh a
    completion right after the final write always looks premature.
    """
    steps, done = _plan_parts(plan_tracker)
    if not steps:
        return
    try:
        from core.plan_tracker import _path_matches as _plan_path_matches
    except (ImportError, AttributeError):
        return
    written = [str(w).replace("\\", "/") for w in (written_files or []) if w]
    if not written:
        return

    def _hit(expected: str) -> bool:
        exp = str(expected).replace("\\", "/").lstrip("./")
        for w in written:
            if _plan_path_matches(expected, w):
                return True
            # Absolute model paths ("C:/ws/src/a.py") vs plan "src/a.py".
            if w == exp or w.endswith("/" + exp):
                return True
        return False

    for step in steps:
        if getattr(step, "id", "") in done:
            continue
        expected = [p for p in (getattr(step, "expected_paths", None) or []) if p]
        if not expected:
            continue
        if all(_hit(p) for p in expected):
            done.append(step.id)


def _open_plan_steps(plan_tracker) -> list[str]:
    """Titles of plan steps not yet completed ([] when no usable plan).

    A single-step plan carries no coverage signal (contracts fallback).
    """
    steps, done = _plan_parts(plan_tracker)
    if len(steps) <= 1:
        return []
    open_steps: list[str] = []
    for step in steps:
        if getattr(step, "id", "") in done:
            continue
        title = str(getattr(step, "intent", "") or getattr(step, "id", "") or "").strip()
        open_steps.append((title or "?")[:110])
    return open_steps


def build_plan_reorientation(goal: str, plan_tracker) -> str:
    """Compact plan/doc block re-injected after a task-done call.

    Returns "" when the tracker carries no usable plan.
    """
    steps, done = _plan_parts(plan_tracker)
    if len(steps) <= 1:
        return ""
    current_id = ""
    try:
        current_id = str(getattr(getattr(plan_tracker, "_plan", None),
                                 "current_step_id", "") or "")
    except (AttributeError, TypeError):
        current_id = ""
    lines = ["[PLAN RE-ORIENTATION] Re-read before continuing."]
    goal_txt = str(goal or "").strip()
    if goal_txt:
        lines.append("OVERALL GOAL: " + goal_txt[:600])
    lines.append("PLAN STATUS:")
    open_steps = 0
    for idx, step in enumerate(steps[:_PLAN_DOC_MAX_STEPS]):
        sid = getattr(step, "id", "")
        title = str(getattr(step, "intent", "") or sid or "?").strip()[:110]
        if sid in done:
            mark = "\u2713"
        elif sid == current_id:
            mark = "\u2192"
            open_steps += 1
        else:
            mark = "\u25cb"
            open_steps += 1
        lines.append(f"  {idx + 1}. {mark} {title}")
    if len(steps) > _PLAN_DOC_MAX_STEPS:
        lines.append(f"  ... and {len(steps) - _PLAN_DOC_MAX_STEPS} more step(s)")
    lines.append(
        f"OPEN STEPS: {open_steps}. Re-check them against the project "
        "documentation/spec; do not call task_complete until each is "
        "implemented and verified."
    )
    return "\n".join(lines)


async def _duo_task_complete_gate(ctx, ps: _DuoTaskCompleteGateState):
    _exec_result = ps.exec_result
    _written_files = ps.written_files
    _dtool_msgs = ps.dtool_msgs
    _ws_str = ps.ws_str
    _verify_mutation_serial = ps.verify_mutation_serial
    state = ps.state
    _verify_warned = ps.verify_warned
    _verify_last_ok_serial = ps.verify_last_ok_serial
    _verify_gate_blocks = ps.verify_gate_blocks
    _completion_unverified = ps.completion_unverified
    _duo_deadline_at = ps.duo_deadline_at
    _grace_round_active = ps.grace_round_active
    _di = ps.di
    _n_items = ps.n_items
    try:
        # UNTIL-FINISHED GOVERNOR: a completion that would END the whole run is
        # deferred while the plan still has open steps. A non-last chunk simply
        # advances to the next subtask, and an honest blocker report is always
        # accepted. Bounded by progress: after a nudge without new writes (or
        # after _UF_MAX_NUDGES) the completion is accepted with a warning.
        if (getattr(ctx.duo_config, "until_finished", False)
                and _di >= max(0, _n_items - 1)):
            _refresh_tracker_from_writes(ps.plan_tracker, _written_files)
            _open_steps = _open_plan_steps(ps.plan_tracker)
            _tc_build, _tc_blockers = _last_task_complete_report(_dtool_msgs)
            if (_open_steps and _tc_build not in ("blocked", "failing")
                    and not _tc_blockers):
                _uf_nudges = int(state.get("_uf_complete_nudges", 0) or 0)
                _uf_serial = int(state.get("_uf_nudge_serial", -1) or -1)
                _uf_progressed = _verify_mutation_serial > _uf_serial
                if _uf_nudges < _UF_MAX_NUDGES and (
                        _uf_nudges == 0 or _uf_progressed):
                    state["_uf_complete_nudges"] = _uf_nudges + 1
                    state["_uf_nudge_serial"] = _verify_mutation_serial
                    _exec_result.task_complete_called = False
                    _plan_doc = build_plan_reorientation(
                        ps.user_input, ps.plan_tracker)
                    _dtool_msgs.append({"role": "user", "content": (
                        _UNTIL_FINISHED_DEFER_PROMPT.format(
                            n=len(_open_steps), plan_doc=_plan_doc or "")
                    )})
                    logger.warning(
                        "[UNTIL-FINISHED] completion deferred (%d/%d) - "
                        "%d open step(s): %s",
                        _uf_nudges + 1, _UF_MAX_NUDGES,
                        len(_open_steps), _open_steps[:8],
                    )
                    yield await ctx.emit({"type": "status", "content": (
                        f"\U0001f501 Until-finished: task_complete deferred \u2014 "
                        f"{len(_open_steps)} plan step(s) still open"
                    )})
                    return
                # No progress since the last nudge (or cap reached): accept the
                # completion, but say plainly that steps are still open.
                state["_uf_open_at_accept"] = list(_open_steps)
                logger.warning(
                    "[UNTIL-FINISHED] completion accepted with %d open "
                    "step(s) after %d nudge(s): %s",
                    len(_open_steps), _uf_nudges, _open_steps[:8],
                )
                yield await ctx.emit({"type": "status", "content": (
                    f"\u26a0\ufe0f Until-finished: completion accepted with "
                    f"{len(_open_steps)} open plan step(s) \u2014 no new "
                    "progress since the last nudge"
                )})
        # Verify-Gate (Agentic-Mode): ensure run_bash/tests ran after last write
        # ONLY when Final Check (test_feedback_final) is enabled. When the user
        # explicitly turned Final Check OFF, honor it without forcing tests or
        # smoke checks.
        if ctx.duo_config.agentic_mode and getattr(ctx.duo_config, "test_feedback_final", True):
            _verdict = completion_verdict(
                mutation_serial=_verify_mutation_serial,
                last_ok_serial=_verify_last_ok_serial,
                has_written_files=bool(_written_files),
                vetoes=_verify_gate_blocks if _verify_warned else 0,
            )
            if (
                _verdict == "ok"
                and bool(_written_files)
                and needs_test_verification(_written_files)
                and _verify_mutation_serial > 0
                and not state.get("_smoke_check_nudged")
                and _verify_gate_blocks < 3
            ):
                _g_depth, _suite_green = _green_exec_depth(_dtool_msgs)
                if not _suite_green and _g_depth < 2:
                    _verdict = "veto"
            if _verdict == "unverified":
                _verify_gate_blocks += 1
                _completion_unverified = True
                logger.warning(
                    "[VERIFY-GATE] task_complete accepted after %d vetoes "
                    "WITHOUT a green test run — result marked unverified",
                    _verify_gate_blocks,
                )
            elif (_verdict == "veto"
                  and not needs_test_verification(_written_files)):
                # Static-only change (HTML/CSS/MD/...): a
                # repo-wide test run would only surface
                # unrelated pre-existing failures and
                # derail the completion into an edit/test
                # loop. No test suite applies here.
                logger.info(
                    "[VERIFY-GATE] no testable code changed "
                    "(%d file(s)) - completion accepted without tests",
                    len(_written_files or []))
            elif _verdict == "veto":
                _exec_result.task_complete_called = False
                _verify_gate_blocks += 1
                _verify_warned = True
                # AUTO-VERIFY (2026-10-23): the harness runs
                # the verify suite itself on veto — green →
                # verified, red → failures into context,
                # scoped via the edit→test mapping ([] → full).
                _av_paths: list[str] | None = None
                try:
                    from hive_functions.testmap import map_edits_to_tests as _av_map
                    _av_paths = _av_map(_ws_str, list(_written_files or [])) or None
                except Exception as _av_map_err:
                    logger.debug(
                        "[VERIFY-GATE] veto test mapping failed: %s", _av_map_err)
                # AUDIT FIX (F3, 2026-10-24): the inline
                # await used to block this generator for
                # up to 180 s with no heartbeat yield and
                # no deadline grace — the run could die as
                # duo_timed_out right after a GREEN verify.
                try:
                    _av_res = await _await_with_hb(
                        lambda: _run_test_suite(
                            workspace=_ws_str, timeout=90,
                            chat_id=ctx.chat_id or "",
                            paths=_av_paths,
                        ),
                        timeout=200.0,
                        emit_fn=ctx.emit,
                        label="Auto-Verify: running the test suite",
                        interval=10.0,
                    )
                except Exception as _av_exc:
                    _av_res = None
                    logger.warning(
                        "[VERIFY-GATE] auto-verify run_tests failed: %s: %s",
                        type(_av_exc).__name__, str(_av_exc)[:150],
                    )
                if _av_res is not None and _av_res.is_clean():
                    _verify_last_ok_serial = _verify_mutation_serial
                    # re-arm the gate: the next write cycle
                    # gets its own veto+auto-verify chance
                    # (vetoes>=1 would downgrade it straight
                    # to "unverified")
                    _verify_gate_blocks = 0
                    _verify_warned = False
                    _exec_result.task_complete_called = True
                    logger.info(
                        "[VERIFY-GATE] auto-verify green — completion accepted as verified"
                    )
                    _dtool_msgs.append({"role": "user", "content": (
                        "[AUTO-VERIFY] The harness ran the test suite itself "
                        "after your task_complete: ALL TESTS GREEN. "
                        "Your completion is accepted as verified."
                    )})
                    # AUDIT FIX (F1): bare `await ctx.emit` never
                    # reached the SSE stream (emit only serializes)
                    # — the status events must be yielded.
                    try:
                        yield await ctx.emit({"type": "status", "content": (
                            "✅ Auto-Verify: tests green — completion verified"
                        )})
                    except Exception as _av_emit_err:
                        logger.debug(
                            "[VERIFY-GATE] auto-verify green emit failed: %s",
                            _av_emit_err)
                    # AUDIT FIX (F3b): the verify run (up to 200 s)
                    # consumed run budget — grant a fresh grace so
                    # a green verify cannot be followed by
                    # duo_timed_out (same shape as the wedge handoff).
                    _av_grace = time.monotonic() + 300.0
                    if _av_grace > _duo_deadline_at:
                        _gref = state.setdefault(
                            "_grace_extensions_ref", [0])
                        if int(_gref[0]) < 1:
                            _gref[0] = int(_gref[0]) + 1
                            _duo_deadline_at = _av_grace
                        else:
                            logger.warning(
                                "[DEADLINE-GRACE] auto-verify "
                                "succeeded, but the one allowed "
                                "extension is spent - deadline stays")
                elif _av_res is not None and (
                        not _av_res.command
                        or NO_TESTS_RE.search(str(_av_res.raw_output or ""))):
                    # AUDIT FIX (F2): "nothing ran" is broader than
                    # command=="" — a workspace WITH a manifest but
                    # zero tests also answers exit 5 / "no tests ran"
                    # with a non-empty command. Run deterministic syntax check
                    # instead of forcing an extra LLM round.
                    logger.info(
                        "[VERIFY-GATE] auto-verify: no tests ran in workspace — running deterministic syntax check")
                    _syn_err = await asyncio.to_thread(
                        _deterministic_syntax_verify, _ws_str, _written_files)
                    if (
                        not _syn_err
                        and needs_test_verification(_written_files)
                        and not state.get("_smoke_check_nudged")
                    ):
                        state["_smoke_check_nudged"] = True
                        state["verify_status"] = "syntax_verified"
                        _exec_result.task_complete_called = False
                        _dtool_msgs.append({"role": "user", "content": (
                            "[SMOKE CHECK REQUIRED] No test suite exists in this workspace; "
                            "the harness only checked syntax (status=syntax_verified). "
                            "Before completing: run ONE functional smoke check via `run_bash` "
                            "(e.g. `python -c \"import ...; assert ...\"`) "
                            "with exit code 0 that exercises the key functions, return types, "
                            "and edge cases from the task instructions (do NOT create test files). "
                            "IF the task includes a `[Test suite API contract]` section, your "
                            "smoke check MUST also verify every listed class/method/attribute "
                            "name, return type, and expected exception type/message. "
                            "Once it exits 0, call `task_complete` again."
                        )})
                        try:
                            yield await ctx.emit({"type": "status", "content": (
                                "🔍 Syntax OK (status=syntax_verified) — requesting 1 functional smoke check before completion"
                            )})
                        except (OSError, RuntimeError, TypeError, ValueError) as _av_emit_err:
                            logger.debug("[VERIFY-GATE] smoke-nudge emit failed: %s", _av_emit_err)
                    elif not _syn_err:
                        _verify_last_ok_serial = _verify_mutation_serial
                        _verify_gate_blocks = 0
                        _verify_warned = False
                        _exec_result.task_complete_called = True
                        state["verify_status"] = "syntax_verified"
                        _dtool_msgs.append({"role": "user", "content": (
                            "[AUTO-VERIFY] No test suite found in workspace; deterministic syntax check "
                            "passed (status=syntax_verified). Ad-hoc smoke check is optional; completion accepted."
                        )})
                        try:
                            yield await ctx.emit({"type": "status", "content": (
                                "✅ Auto-Verify: syntax_verified (no test suite in workspace)"
                            )})
                        except (OSError, RuntimeError, TypeError, ValueError) as _av_emit_err:
                            logger.debug("[VERIFY-GATE] syntax-verify green emit failed: %s", _av_emit_err)
                    else:
                        _dtool_msgs.append({"role": "user", "content": (
                            "[VERIFY REQUIRED] Deterministic syntax check failed on your written files:\n"
                            + _syn_err[:900]
                            + "\nFix the syntax error above and call task_complete again."
                        )})
                        try:
                            yield await ctx.emit({"type": "status", "content": (
                                "❌ Auto-Verify: syntax error in written files — completion blocked"
                            )})
                        except (OSError, RuntimeError, TypeError, ValueError) as _av_emit_err:
                            logger.debug("[VERIFY-GATE] syntax-verify red emit failed: %s", _av_emit_err)
                elif _av_res is not None:
                    _av_note = (f"{_av_res.failure_count} test failure(s)"
                                if _av_res.failure_count
                                else "the test run did not pass")
                    _dtool_msgs.append({"role": "user", "content": (
                        "[VERIFY REQUIRED] You called task_complete but the harness "
                        "re-ran the tests itself and they FAILED:\n"
                        + str(_av_res.inject_msg)[:900] + "\n"
                        "Fix the failures above, run_tests again, then call "
                        "task_complete. Do NOT call task_complete while tests are red."
                    )})
                    try:
                        yield await ctx.emit({"type": "status", "content": (
                            f"❌ Auto-Verify: {_av_note} — completion blocked"
                        )})
                    except Exception as _av_emit_err:
                        logger.debug(
                            "[VERIFY-GATE] auto-verify red emit failed: %s",
                            _av_emit_err)
                else:
                    # Harness could not run the suite — fall
                    # back to instructing the model.
                    # vague "run your tests" — baseline FAIL repo_peon r1
                    # run_tests → no-suite fallback run_bash → task_complete.
                    _dtool_msgs.append({"role": "user", "content": (
                        _VERIFY_REQUIRED_PROMPT
                    )})
        # Fall-through: re-check after Verify injection
        if not _exec_result.task_complete_called:
            pass  # Verify blocked the completion — loop continues
        else:
            # TC-LOOP-FIX: an accepted task_complete ends the
            # tool loop immediately (observed live Run 10: coder called
            # task_complete 4x+ in a row, chunk path never reached).
            # Verify that files claimed in task_complete actually exist on disk
            _missing = []
            for _fp in sorted(_written_files or []):
                # CLAIM-PATH (2026-11-03, live): a model
                # wrote "/C:/.../big.py"; os.path.isabs
                # says True and exists() says False, so a
                # real file was reported missing.
                _fp_n = _claim_abs_path(_fp, _ws_str)
                if not os.path.exists(_fp_n):
                    _missing.append(_fp)
            if _missing:
                logger.warning(
                    "[TASK_COMPLETE VERIFY] %d file(s) claimed but missing: %s",
                    len(_missing), _missing[:10],
                )
            if _completion_unverified:
                # make the unverified completion visible instead of
                # letting it read like a verified one
                try:
                    yield await ctx.emit({"type": "status", "content": (
                        "⚠ Completed without a green test run after the "
                        "last write — treat this result as unverified."
                    )})
                except Exception as _uv_err:
                    logger.debug(
                        "[VERIFY-GATE] unverified status emit failed: %s", _uv_err
                    )
                logger.warning(
                    "[VERIFY-GATE] run ended unverified "
                    "(written_files=%d, last_ok_serial=%d, mutation_serial=%d)",
                    len(_written_files or []), _verify_last_ok_serial,
                    _verify_mutation_serial,
                )
            _grace_round_active = False
            ps.action = "break"
            return
    finally:
        ps.verify_warned = _verify_warned
        ps.verify_last_ok_serial = _verify_last_ok_serial
        ps.verify_gate_blocks = _verify_gate_blocks
        ps.completion_unverified = _completion_unverified
        ps.duo_deadline_at = _duo_deadline_at
        ps.grace_round_active = _grace_round_active
