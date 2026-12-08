# -*- coding: utf-8 -*-
"""Pure tool-exec helpers (extracted from core/tool_executor.py).

Each function is a mechanical copy of a section from
``execute_tool_round`` — no behavior delta. Deliberately does NOT import
core.tool_executor (cycle avoidance); result objects are mutated via duck
typing.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import re
import os
import logging
from pathlib import Path

logger = logging.getLogger("hivemind.tool_exec_helpers")

from tools.runner import _run_inline_tool
from utils.tool import (
    parse_tool_args as _parse_tool_args,
    run_bash_confirmed_exit_zero as _run_bash_confirmed_exit_zero,
    run_bash_failed as _run_bash_failed,
)
from tools.errors import (
    tool_call_failed as _tool_call_failed,
    tool_error_has_code as _tool_error_has_code,
    tool_error_response as _tool_error_response,
)

_SYS_PREFIX = "[AUTOMATED TOOL SYSTEM] "
_READ_LADDER_RESET_TOOLS = frozenset({
    "write_file", "write_file_append", "edit_file", "patch_file",
    "replace_lines", "apply_patch", "edit_ast", "lsp_format",
    "run_bash", "run_python", "run_tests", "install_package", "git_commit",
})


async def _invoke_inline_tool(
    fn,
    name: str,
    args: dict,
    *,
    workspace_lock=None,
    tool_mode=None,
    include_websearch: bool = False,
    include_git: bool | None = None,
) -> str:
    """Call ``_run_inline_tool`` forwarding ``include_git`` when provided."""
    kw = {
        "workspace_lock": workspace_lock,
        "tool_mode": tool_mode,
        "include_websearch": include_websearch,
    }
    if include_git is not None:
        kw["include_git"] = include_git
    return await fn(name, args, **kw)


async def _prefetch_readonly_tools(
    tool_calls, exec_model, workspace_lock, tool_mode, duo_ws,
    include_git: bool | None = None,
) -> dict:
    """Parallel-prefetch read-only tools (S0 part of execute_tool_round).

    B6 (audit, 2026-10-23): the gate opens for one more class — a single
    run_tests next to read-only calls. Tests take up to 90 s and used to
    serialize every read behind them; reads cannot observe a difference
    from the test run (source files), and there is no write/stateful call
    in the round whose ordering could break (any stateful tool forces the
    fully serial path below). Two run_tests never run together (pytest
    cache/tmp races)."""
    _PARALLEL_SAFE = {"read_file", "search_code", "find_files", "list_dir",
                       "get_signatures", "find_references", "git_status", "web_fetch"}
    _approval_on = False
    try:
        from tools.runner import _needs_approval as _na
        _approval_on = bool(_na("run_tests"))
    except (ImportError, AttributeError, TypeError):
        _approval_on = False
    _SLOW_STATELESS = set() if _approval_on else {"run_tests"}
    # web_search excluded: modifies duo_seen_web_queries (mutable set) — not parallel-safe
    _names = [tc.get("function", {}).get("name", "") for tc in (tool_calls or [])]
    if any(
        isinstance(_raw_a := (tc.get("function") or {}).get("arguments", {}), str)
        and _raw_a.strip() not in ("", "{}", "null")
        and not _parse_tool_args(_raw_a)
        for tc in (tool_calls or [])
    ):
        return {}
    _all_read_only = bool(_names) and all(
        n in _PARALLEL_SAFE or n in _SLOW_STATELESS for n in _names
    ) and sum(n in _SLOW_STATELESS for n in _names) <= 1
    _pre_results: dict[int, str] = {}
    if _all_read_only:
        async def _execute_one(_tc):
            _fn = _tc.get("function", {})
            _name = _fn.get("name", "")
            _args = _parse_tool_args(_fn.get("arguments", {}))
            try:
                return await _invoke_inline_tool(
                    _run_inline_tool,
                    _name, {**_args, "__model__": exec_model},
                    workspace_lock=workspace_lock,
                    tool_mode=tool_mode, include_websearch=duo_ws,
                    include_git=include_git)
            except Exception as _te:
                return _tool_error_response(
                    "TOOL_EXEC_CRASH",
                    f"{type(_te).__name__}: {str(_te)[:200]}",
                    tool=_name, mode=tool_mode)
        _tasks = [_execute_one(tc) for tc in tool_calls]
        _gathered = await asyncio.gather(*_tasks, return_exceptions=True)
        for _i, _g in enumerate(_gathered):
            if isinstance(_g, BaseException):
                _pre_results[_i] = _tool_error_response(
                    "TOOL_EXEC_CRASH",
                    f"{type(_g).__name__}: {str(_g)[:200]}",
                    tool=tool_calls[_i].get("function", {}).get("name", ""),
                    mode=tool_mode)
            else:
                _pre_results[_i] = _g
    return _pre_results


def _warn_duplicate_write_targets(tool_calls, dtool_msgs) -> None:
    """Scan for duplicate write targets in one round (U1)."""
    _write_tools = {"write_file", "edit_file", "patch_file",
                    "replace_lines", "write_file_append", "apply_patch"}
    _seen_paths: dict[str, str] = {}
    for _stc in tool_calls:
        _sname = _stc.get("function", {}).get("name", "")
        if _sname in _write_tools:
            _paths: list[str] = []
            try:
                _sargs_raw = _stc.get("function", {}).get("arguments", "{}")
                _sargs = json.loads(_sargs_raw) if isinstance(_sargs_raw, str) else {}
                if isinstance(_sargs, dict):
                    if _sname == "apply_patch":
                        from tools.patch_diff import patch_targets as _pt
                        _paths = _pt(str(_sargs.get("patch") or _sargs.get("diff") or ""))
                    else:
                        _sp = _sargs.get("path", "")
                        if _sp:
                            _paths = [_sp]
            except Exception:
                _paths = []
            for _spath in _paths:
                if _spath in _seen_paths:
                    _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                        f"[WARNING] Two writes to '{_spath}' in one round "
                        f"({_seen_paths[_spath]} then {_sname}). "
                        f"Second write will overwrite first. "
                        f"Split into separate rounds if unintentional."
                    ))
                else:
                    _seen_paths[_spath] = _sname


def _track_focus_path(dargs, dname, tool_ctx_lru, recent_focus_paths, max_focus_paths: int) -> str:
    """Normalize the focus path + LRU decay + ring buffer (S4)."""
    _focus_path = str(dargs.get("path", "") or dargs.get("file", "")).strip()
    if not _focus_path and dname == "apply_patch":
        try:
            from tools.patch_diff import patch_targets as _pt_focus
            _ap_f = _pt_focus(str(dargs.get("patch") or dargs.get("diff") or ""))
            if _ap_f:
                _focus_path = str(_ap_f[0]).strip()
        except (ValueError, TypeError, AttributeError, KeyError, IndexError):
            _focus_path = ""
    if not _focus_path and dname == "run_bash":
        # WEDGE-AWARE (audit 2026-10-24): a run_bash wedge has no path arg —
        # key it by the first command word so a repeated failing command can
        # trigger the handoff like an edit wedge does.
        _cmd = str(dargs.get("cmd", "") or "").strip().split()
        if _cmd:
            _focus_path = _cmd[0]
    tool_ctx_lru.decay(_focus_path)

    if _focus_path and dname in ("patch_file", "edit_file", "write_file", "read_file", "apply_patch"):
        _fp_norm = _focus_path.replace("\\", "/").strip()
        if _fp_norm not in recent_focus_paths:
            recent_focus_paths.insert(0, _fp_norm)
            if len(recent_focus_paths) > max_focus_paths:
                recent_focus_paths.pop()
    return _focus_path


def _note_successful_write(dname, dresult, result, round_state, total_tool_errors) -> None:
    """Decrement parse errors on a successful write/patch (U5)."""
    if dname in ("patch_file", "edit_file", "write_file", "write_file_append",
                 "apply_patch", "replace_lines", "edit_ast") and not _tool_call_failed(dresult, dname):
        result.verify_mutation_serial += 1
        round_state.parse_errors = max(0, round_state.parse_errors - 1)
        total_tool_errors[0] = 0
    # ERROR-CAP-DECAY (2026-09-18): a successful non-write call also earns
    # credit back (-1, floor 0). Live RX: a model previewing its work burned
    # the 6-error cap on 2 run_bash timeouts + 3 browser blocks + 1 path
    # typo and was hard-stopped mid-verification, despite actively switching
    # strategy. Only a no-progress run (6 fails, nothing succeeded between)
    # still reaches the cap.
    elif not _tool_call_failed(dresult, dname) and total_tool_errors[0] > 0:
        total_tool_errors[0] -= 1


# ── NO-OP hint (2026-09-07) ────────────────────────────────────────────────────
# Live observation: after a full compression [READ-GUARD] drops read_file
# paths from tracking; the model then edits with stale SEARCH blocks from
# memory -> ineffective/no-op edit_file calls, sometimes repeatedly
# (155/158/158 chars). Counter as Python run-state on DuoRoundState (lives
# across the run, untouched by full compression) — analogous to
# duo_error_rollup / read guard, NO reliance on message history.
_NOOP_HINT_THRESHOLD = 2
_EDIT_NO_CHANGE_MARKERS = (
    "EDIT_FILE_NOOP",
    "EDIT_FILE_OLD_TEXT_NOT_FOUND",
    "EDIT_FILE_NOT_UNIQUE",
    "EDIT_FILE_NO_BLOCKS_APPLIED",
    "EDIT_FILE_MALFORMED_BLOCK",
    "WRITE_FILE_NOOP",
    "APPLY_PATCH_FAILED",
    "PATCH_FILE_OLD_STR_NOT_FOUND",
    "PATCH_FILE_NON_UNIQUE_MATCH",
)


def _noop_hint_enabled() -> bool:
    """Rollback lever: duo_noop_hint_enabled (default True)."""
    try:
        from core.state import settings as _ws_settings
        return bool(_ws_settings.get("duo_noop_hint_enabled", True))
    except (ImportError, AttributeError, TypeError, ValueError):
        return True


_NO_CHANGE_TOOLS = ("edit_file", "patch_file", "write_file", "apply_patch")


def _is_no_change_result(dname, dresult) -> bool:
    if dname not in _NO_CHANGE_TOOLS:
        return False
    return any(_m in str(dresult or "") for _m in _EDIT_NO_CHANGE_MARKERS)


def _track_edit_noop(dname, dresult, path, round_state) -> str | None:
    """Run-state streak for ineffective edits -> hint text (or None).

    - A successful write/edit of the same path resets the streak.
    - At _NOOP_HINT_THRESHOLD consecutive no-ops for the same path, a hint is
      returned and the streak resets (no spam).
    """
    if not _noop_hint_enabled():
        return None
    if not path or round_state is None:
        return None
    if dname not in _NO_CHANGE_TOOLS:
        return None
    _result = str(dresult or "")
    _key = str(path).replace("\\", "/").strip()
    if not _key:
        return None
    _streak = round_state.edit_noop_streak
    if not _is_no_change_result(dname, _result):
        # Only real success (no [TOOL_ERROR]) resets the counter.
        if not _result.startswith("[TOOL_ERROR") and dname in _NO_CHANGE_TOOLS:
            _streak.pop(_key, None)
        return None
    _n = _streak.get(_key, 0) + 1
    _streak[_key] = _n
    if _n < _NOOP_HINT_THRESHOLD:
        return None
    _streak.pop(_key, None)
    return (
        f"[NO-OP] {dname} on '{_key}' repeatedly changed nothing "
        f"(old_text no longer matches current content, or new_text equals old_text). "
        f"Re-read the file with read_file (its content may have changed due to "
        f"compression or earlier edits), then pass the actual edit via old_text/new_text."
    )


# ── BACKGROUND-POLL-LOOP (2026-11-30) ────────────────────────────────────
# get_background_output is a legitimate polling tool: identical args every
# call are the NORMAL usage. Feeding it into the identical-call loop detector
# aborted whole runs after three polls (live: 19:52 and 20:02, both
# "loop_detected set (tool=get_background_output)"). It is therefore kept
# out of call_sigs; a run-persistent streak only triggers a spacing hint.
BG_POLL_TOOLS = frozenset({"get_background_output"})
BG_POLL_HINT_START = 5


def track_background_poll(state: dict, tool_name: str, sig: str) -> int:
    """Update the run-persistent consecutive-poll streak; return its count.

    Non-poll tools reset the streak (they are real progress / a context
    switch), a different handle resets it too. Poll tools must NOT be
    appended to ``call_sigs`` - this helper is the only loop bookkeeping
    they get.
    """
    if not isinstance(state, dict):
        return 0
    if tool_name not in BG_POLL_TOOLS:
        state["sig"] = ""
        state["n"] = 0
        state["next_hint"] = BG_POLL_HINT_START
        return 0
    if state.get("sig") == sig:
        state["n"] = int(state.get("n", 0)) + 1
    else:
        state["sig"] = sig
        state["n"] = 1
        state["next_hint"] = BG_POLL_HINT_START
    return int(state["n"])


def should_hint_background_poll(state: dict, count: int) -> bool:
    """True once per doubling threshold (5, 10, 20, 40, ...) of the streak."""
    if not isinstance(state, dict):
        return False
    next_hint = int(state.get("next_hint", BG_POLL_HINT_START) or BG_POLL_HINT_START)
    if count < next_hint:
        return False
    state["next_hint"] = max(next_hint + 1, next_hint * 2)
    return True


def _track_same_file_read(
    trs,
    dname: str,
    args_parse_failed: bool,
    read_path: str = "",
    dargs: dict | None = None,
    is_tool_error: bool = False,
) -> tuple[str, int]:
    """Track repeated read_file calls targeting the SAME file/range without a write.

    - Different files have distinct keys and never accumulate toward each other.
    - Different line ranges of a large file (`start_line`/`end_line`) have
      distinct keys so sequential chunk reading never false-triggers.
    - `[SKIP: ... already read]` repeats DO count (they are the classic stuck
      re-read loop), whereas actual tool errors (e.g. file not found) do not.
    - Any write/edit/test/bash tool resets the map.
    """
    if dname == "read_file" and not args_parse_failed:
        _batch_ps = dargs.get("paths") if isinstance(dargs, dict) else None
        if is_tool_error or (not read_path and not _batch_ps):
            return "", 0
        if isinstance(_batch_ps, list) and _batch_ps:
            _joined = sorted({
                str(x).replace("\\", "/").strip().lower()
                for x in ([read_path, *_batch_ps] if read_path else _batch_ps)
                if str(x or "").strip()
            })
            norm = ",".join(_joined)
        else:
            norm = str(read_path).replace("\\", "/").strip().lower()
        s_line = ""
        e_line = ""
        if isinstance(dargs, dict):
            if dargs.get("start_line") is not None:
                s_line = str(dargs.get("start_line"))
            if dargs.get("end_line") is not None:
                e_line = str(dargs.get("end_line"))
        key = f"{norm}|{s_line}|{e_line}"
        cnt = int(trs.same_file_reads.get(key, 0)) + 1
        trs.same_file_reads[key] = cnt
        return key, cnt
    if dname in _READ_LADDER_RESET_TOOLS:
        trs.same_file_reads.clear()
    return "", 0


def _update_read_ladder(trs, dname, args_parse_failed, read_path: str = "",
                        range_read: bool = False, count_wide: bool = True,
                        failed_or_skipped: bool = False) -> None:
    """Read-file ladder tracker (S17) — mutates trs.ladder counters.

    PATH-RESET (2026-09-09): only repeated reads of the SAME path escalate.
    Reading different files is normal multi-file exploration and must reset
    the counter (live: 3 legit reads of different files fired the ladder).
    LADDER-PERSIST: counters live in ToolRoundState across rounds — a local
    reset every round made the guard dead for 1-call rounds.
    RANGE-READ-NEUTRAL (2026-09-15): start_line/end_line reads are TARGETED
    lookups (e.g. the write-salvage "read the end of the file" guidance),
    not blind exploration — they neither escalate nor reset.
    PARALLEL-ROUND-CAP (2026-11-26): a parallel batch of N different read_file
    calls in a single LLM turn counts at most +1 toward `wide_read_streak`
    (`count_wide=False` after the first read in the round), so reading e.g.
    8 repo files at once does not immediately fire Read-Ladder.
    """
    if dname == "read_file" and not args_parse_failed:
        if failed_or_skipped or range_read:
            return
        if count_wide:
            trs.wide_read_streak[0] = trs.wide_read_streak[0] + 1
        if read_path and trs.last_read_path[0] and read_path != trs.last_read_path[0]:
            trs.consecutive_reads[0] = 1
        else:
            trs.consecutive_reads[0] += 1
        trs.last_read_path[0] = read_path
    elif dname in _READ_LADDER_RESET_TOOLS:
        trs.consecutive_reads[0] = 0
        trs.wide_read_streak[0] = 0
        trs.read_ladder_fired[0] = False


# ── Recovery-Saturation (extracted from tool_executor) ──

_RECOVERY_PHRASES = (
    "Do NOT retry", "Do NOT call", "Use write_file",
    "Call write_file NOW", "[SYSTEM]", "[REPEATED",
    "[READ LADDER]", "has occurred", "not working",
    "You MUST split", "Switch strategy", "Do NOT retry",
    "CALL A TOOL", "Your approach", "Switch to",
    "Do NOT repeat", "Try a different", "same result.",
    "[CTX:", "CTX CRITICAL", "[AUTOMATED TOOL SYSTEM]",
)


def _recovery_saturated(msgs: list) -> bool:
    """True if the recent messages already carry enough recovery hints.

    Two ways to saturate:
      - 3+ hint messages inside the last 6 messages (the historical rule)
      - BUDGET (2026-10-17): the user-role text + appended tool footers in
        that window already exceed the run's injection_budget.

    For `tool`-role messages only inspect the appended `[AUTOMATED TOOL SYSTEM]`
    footer so arbitrary source/bash output containing words like "has occurred"
    or "not working" cannot trigger false saturation.
    """
    recent = msgs[-6:] if len(msgs) >= 6 else msgs
    _SYS_MARKER = "[AUTOMATED TOOL SYSTEM]"

    def _hint_text(m: dict) -> str:
        role = m.get("role")
        txt = str(m.get("content") or "")
        if role in ("user", "system"):
            return txt
        if role == "tool":
            idx = txt.find(_SYS_MARKER)
            return txt[idx:] if idx >= 0 else ""
        return ""

    count = 0
    _inj = 0
    for m in recent:
        htxt = _hint_text(m)
        if not htxt:
            continue
        if any(phrase in htxt for phrase in _RECOVERY_PHRASES):
            count += 1
        _inj += len(htxt) if m.get("role") in ("user", "tool") else 0
    if count >= 3:
        return True
    try:
        from core.budgets import active as _b_active
        _budget = int(getattr(_b_active(), "injection_budget", 0) or 0)
    except (ImportError, AttributeError, TypeError, ValueError):
        _budget = 0
    if _budget > 0 and _inj > _budget:
        return True
    return False


# ── Write-capability of a tool mode (READ-LADDER fix, 2026-10-17) ───────────
# The read-ladder hint ("you are exploring but not implementing") only makes
# sense when the current mode can write at all. It used to require a write or
# bash call SOMEWHERE in the history, so a model that read 10 files before its
# first edit never got the hint.
_WRITE_TOOL_NAMES = ("edit_file", "write_file", "write_file_append",
                     "patch_file", "replace_lines", "edit_ast", "apply_patch")


def _mode_can_write(tool_mode: str, duo_ws: bool = False) -> bool:
    """True if the mode exposes at least one write/edit tool.

    Mode-specific by construction, so a read-only mode stays silent. A mode
    without a write tool (or an unknown/empty mode) returns False; an import
    failure returns True - a dead guard would be worse than a hint too many."""
    try:
        from tools.definitions import _tool_names_for_mode
        names = _tool_names_for_mode(tool_mode or "", include_websearch=duo_ws)
        return bool(set(names) & set(_WRITE_TOOL_NAMES))
    except (ImportError, AttributeError, KeyError, TypeError):
        return True



def _mode_has_tool(tool_mode: str, tool_name: str) -> bool:
    """Return True if `tool_mode` exposes `tool_name` (fail-open when unset)."""
    if not tool_mode:
        return True
    try:
        from tools.definitions import _tool_names_for_mode
        return tool_name in _tool_names_for_mode(tool_mode)
    except (ImportError, AttributeError, KeyError, TypeError):
        return True


async def _handle_too_large(_dname, _dargs, _dresult, _dtc_call, dtool_msgs,
                              last_too_large_path, round_state, hooks,
                              tool_mode: str = ""):
    """S13: too-large content -> SPLIT REQUIRED (from execute_tool_round)."""
    last_too_large_path[0] = _dargs.get("path", "")
    round_state.parse_errors += 1
    dtool_msgs.append({"role": "tool", "content": _dresult,
                        "tool_call_id": _dtc_call.get("id", _dname), "name": _dname})
    if not _recovery_saturated(dtool_msgs):
        if _mode_has_tool(tool_mode, "write_file_append"):
            _steps = (
                "You MUST split the file into chunks:\n"
                "  1. write_file(path, <first segment>)\n"
                "  2. write_file_append(path, <next segment>)\n"
                "  3. write_file_append(path, <rest...>)\n"
            )
        else:
            _steps = (
                "Write a smaller initial skeleton with write_file and expand it "
                "with targeted edit_file calls, or split helpers into a separate module.\n"
            )
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            f"[SPLIT REQUIRED] {_dname} rejected: content too large.\n"
            f"{_steps}"
            f"Do NOT call {_dname} again with the same large content. Start chunk 1 now."
        ))
    await hooks.emit({"type": "token", "content": f"\n[⚠ {_dname}: too large — forcing split mode]\n"})

def _append_tool_msg(dtool_msgs, tc_id, dname, dresult) -> None:
    dtool_msgs.append({"role": "tool", "content": dresult,
                       "tool_call_id": tc_id, "name": dname})


def _append_tool_footer(dtool_msgs: list, text: str) -> None:
    """Attach a system/recovery notice as a footer on the latest tool result
    (preserving strict assistant->tool ordering and avoiding extra user turns).
    Falls back to a user message only when no tool message sits at the tail."""
    if not text:
        return
    if dtool_msgs and dtool_msgs[-1].get("role") == "tool":
        prev = str(dtool_msgs[-1].get("content") or "")
        dtool_msgs[-1]["content"] = f"{prev}\n\n{text}" if prev else text
    else:
        dtool_msgs.append({"role": "user", "content": text})


def _append_user_hint(dtool_msgs, hint: str | None) -> None:
    """Recovery hint attached to the active tool result, gated by saturation."""
    if hint and not _recovery_saturated(dtool_msgs):
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + hint)


def _bump(counter: dict, key: str) -> int:
    counter[key] = counter.get(key, 0) + 1
    return counter[key]


def _inject_tool_error_hints(_dname, _dargs, _dresult, _dtc_call, dtool_msgs,
                              attempts_per_file, tool_error_retries,
                              workspace_lock: str | None = None) -> tuple[str, bool]:
    """U2: tool-specific error hints.
    HINT-DISPATCH (2026-09-09): was a 340-line if/elif chain; the recurring
    skeleton (tool msg + saturated user hint + counter escalation) lives in
    the helpers above. Branch order and semantics unchanged.
    Returns (new _dresult, matched).
    """
    _matched = False
    _tc_id = _dtc_call.get("id", _dname)

    if _dname == "edit_file" and _tool_error_has_code(_dresult, "EDIT_FILE_MALFORMED_BLOCK", _dname):
        _matched = True
        _ef_path = _dargs.get("path", "")
        if _bump(attempts_per_file, f"ef_malformed:{_ef_path}") >= 2:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _esc = (
                f"edit_file arguments malformed on '{_ef_path}' repeatedly. "
                "Pass old_text and new_text (exact match) or edits=[{old_text, new_text}]. "
                "Alternatively use write_file with the complete updated file content."
            )
            _append_tool_footer(dtool_msgs, _SYS_PREFIX + _esc)
        else:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _append_user_hint(dtool_msgs,
                "EDIT_FILE_MALFORMED_BLOCK: invalid edit_file arguments.\n"
                "Pass exact strings as edit_file(path, old_text, new_text) or edits=[{old_text, new_text}].\n"
                "old_text must match the existing code verbatim.")

    elif _dname in ("patch_file", "edit_file") and (
        _tool_error_has_code(_dresult, "EDIT_FILE_OLD_TEXT_NOT_FOUND", _dname)
        or _tool_error_has_code(_dresult, "PATCH_FILE_OLD_STR_NOT_FOUND", _dname)
    ):
        _matched = True
        _pf_path = _dargs.get("path", "")
        if _bump(attempts_per_file, f"pf_not_found:{_pf_path}") >= 3:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _esc = (
                f"{_dname} repeatedly failed to match '{_pf_path}'. "
                "Switch strategy: call read_file first, then use write_file with the complete updated file content instead."
            )
            _append_tool_footer(dtool_msgs, _SYS_PREFIX + _esc)
        else:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _append_user_hint(dtool_msgs,
                f"EDIT_FILE_OLD_TEXT_NOT_FOUND on '{_pf_path}': old_text did not match the current file.\n"
                "Call read_file on this path first, then retry edit_file(path, old_text, new_text) with exact "
                "characters from the file — including whitespace and indentation.")

    elif _dname in ("patch_file", "edit_file") and (
        _tool_error_has_code(_dresult, "EDIT_FILE_NOT_UNIQUE", _dname)
        or _tool_error_has_code(_dresult, "PATCH_FILE_NON_UNIQUE_MATCH", _dname)
    ):
        _matched = True
        _pf_path = _dargs.get("path", "")
        if _bump(attempts_per_file, f"pf_non_unique:{_pf_path}") >= 2:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _esc = (
                f"{_dname} still non-unique on '{_pf_path}'. "
                "Include more surrounding lines in old_text or use write_file with the complete file content instead."
            )
            _append_tool_footer(dtool_msgs, _SYS_PREFIX + _esc)
        else:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _append_user_hint(dtool_msgs,
                f"EDIT_FILE_NOT_UNIQUE on '{_pf_path}': old_text matched multiple locations.\n"
                "Include more surrounding lines in old_text (or pass edits=[...]) to make the match unique, then retry.")

    elif _dname == "edit_file" and _tool_error_has_code(_dresult, "EDIT_FILE_NO_BLOCKS_APPLIED", "edit_file"):
        _matched = True
        _pf_path = _dargs.get("path", "")
        _ws = Path(workspace_lock) if workspace_lock else Path(os.environ.get("HIVEMIND_WORKSPACE", "."))
        _fp = _ws / _pf_path if not Path(_pf_path).is_absolute() else Path(_pf_path)
        _is_empty = not _fp.exists() or _fp.stat().st_size == 0
        if _bump(attempts_per_file, f"nb_{_pf_path}") >= 2:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _esc = (
                f"Repeated EDIT_FILE_NO_BLOCKS_APPLIED on '{_pf_path}'. "
                "Stop using edit_file here. Use write_file with the complete file content."
            )
            _append_tool_footer(dtool_msgs, _SYS_PREFIX + _esc)
        else:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            if _is_empty:
                _append_user_hint(dtool_msgs,
                    f"EDIT_FILE_NO_BLOCKS_APPLIED on '{_pf_path}': file is new or empty — "
                    "edit_file requires existing content to match. "
                    "Use write_file with the full content instead.")
            else:
                _append_user_hint(dtool_msgs,
                    f"edit_file cannot apply to this content on '{_pf_path}'.\n"
                    "Call write_file NOW with the complete correct file content.\n"
                    "Do NOT call edit_file again on this path.\n"
                    "Do NOT generate explanatory text — call write_file immediately.")

    elif _dname == "edit_file" and _tool_error_has_code(_dresult, "EDIT_FILE_NOOP", "edit_file"):
        _matched = True
        _no_path = _dargs.get("path", "")
        if _bump(attempts_per_file, f"noop:{_no_path}") >= 3:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _dresult = (
                f"[SYSTEM] edit_file produced no change on '{_no_path}' 3x. "
                "Your old_text and new_text are identical — the file is NOT modified. "
                f"Call read_file('{_no_path}') to see the current content, then "
                "pass a different new_text containing the actual change."
            )
            _append_tool_footer(dtool_msgs, _dresult)
        else:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _append_user_hint(dtool_msgs,
                f"EDIT_FILE_NOOP on '{_no_path}': old_text and new_text were identical — "
                "no change was made. Read the file again, then provide the actual "
                "new code in new_text (different from old_text).")

    elif _tool_error_has_code(_dresult, "RUN_BASH_TIMEOUT", "run_bash"):
        _matched = True
        _n = _bump(tool_error_retries, "RUN_BASH_TIMEOUT")
        if _n >= 2:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _dresult = (
                f"[SYSTEM] run_bash timed out {_n}x. "
                "The command is too expensive. Split it into smaller steps, "
                "use edit_file or write_file for file changes instead of shell redirects, "
                "or check if a faster built-in tool (find_files, search_code, read_file) "
                "can achieve the same result.\n\n"
                f"Last result: {_dresult[:600]}"
            )
            _append_tool_footer(dtool_msgs, _dresult)
        else:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _append_user_hint(dtool_msgs,
                "[TIMEOUT] run_bash timed out. The command is too slow or hung. "
                "Do NOT retry the identical command — it will time out again. "
                "Check if you can: (a) use a faster built-in tool, "
                "(b) split into smaller steps, or (c) use python -c in run_bash or edit_file instead.")

    elif _tool_error_has_code(_dresult, "RUN_BASH_NONZERO", "run_bash"):
        _matched = True
        _n = _bump(tool_error_retries, "RUN_BASH_NONZERO")
        if _n >= 4:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _dresult = (
                "[SYSTEM] run_bash produced a non-zero exit code 4x. "
                "The command or its approach does not work. "
                "Change strategy — access or update files directly "
                "(read_file/edit_file), quote paths containing spaces, "
                "or run a small python -c check before continuing.\n\n"
                + f"Last output: {_dresult[:300]}" + ('...' if len(_dresult) > 300 else '')
                + "\n[Error: RUN_BASH_NONZERO]"
            )
            _append_tool_footer(dtool_msgs, _dresult)
        else:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _append_user_hint(dtool_msgs,
                (f"[SYSTEM] run_bash returned non-zero exit code "
                 f"(attempt {_n}/4). "
                 "Do NOT retry the exact same command. Read documentation, "
                 "check file contents, or use a different approach.") if _n >= 2 else None)

    elif _tool_error_has_code(_dresult, "RUN_BASH_BLOCKED", "run_bash"):
        _matched = True
        if _bump(tool_error_retries, "RUN_BASH_BLOCKED") >= 2:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _dresult = (
                "[SYSTEM] run_bash blocked 2x — this or similar commands "
                "are blocked for security reasons. Use read_file / edit_file "
                "or run inline code inside the workspace via python -c as an alternative."
            )
            _append_tool_footer(dtool_msgs, _dresult)
        else:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _append_user_hint(dtool_msgs,
                "[BLOCKED] run_bash command blocked for safety. "
                "Do NOT retry the same command. Use read_file / edit_file or run inline code via python -c.")

    elif _tool_error_has_code(_dresult, "RUN_BASH_EXEC_ERROR", "run_bash"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_user_hint(dtool_msgs,
            "run_bash: the shell itself failed to execute (not the command). "
            "Check the command syntax or use read_file / edit_file instead of complex shell pipelines, "
            "or simplify to a single build/test command. "
            "Do NOT retry the identical run_bash call.")

    elif _tool_error_has_code(_dresult, "FILE_READ_FAILED", "read_file"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        # always surfaced: path guidance is cheap and precise
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            f"FILE_READ_FAILED on '{_dargs.get('path', '')}': verify the file exists "
            "or locate it with find_files, then retry. If the file is missing, "
            "create it with write_file."
        ))

    elif _tool_error_has_code(_dresult, "EDIT_AST_UNAVAILABLE", "edit_ast"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "EDIT_AST_UNAVAILABLE: AST editor not available. "
            "Use edit_file(path, old_text, new_text) as fallback. "
            "Read the file first, then pass the exact target function/class as old_text."
        ))

    elif _tool_error_has_code(_dresult, "GIT_COMMIT_FAILED", "git_commit"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "GIT_COMMIT_FAILED: run git_status first to check for "
            "conflicts, untracked files, or detached HEAD state, "
            "then resolve and retry the commit."
        ))

    elif _tool_error_has_code(_dresult, "WEBSEARCH_UNAVAILABLE", "web_search") or \
         _tool_error_has_code(_dresult, "WEBSEARCH_FAILED", "web_search"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "Web search unavailable or failed. "
            "Use search_code to find patterns in the codebase, "
            "or rely on existing code knowledge. Do NOT retry web_search."
        ))

    elif _tool_error_has_code(_dresult, "WEBFETCH_UNAVAILABLE", "web_fetch") or \
         _tool_error_has_code(_dresult, "WEBFETCH_FAILED", "web_fetch"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "Web fetch unavailable or failed. "
            "Use web_search to find the content elsewhere, "
            "or check if local documentation exists with find_files. "
            "Do NOT retry web_fetch with the same URL."
        ))

    elif _tool_error_has_code(_dresult, "GIT_UNAVAILABLE") or \
         _tool_error_has_code(_dresult, "GIT_STATUS_FAILED"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "Git tools not available or git status failed — "
            "repo may be damaged or not initialized. "
            "Skip all git operations and use find_files + search_code "
            "to inspect project state. Do NOT retry git commands."
        ))

    elif _tool_error_has_code(_dresult, "TOOL_EXEC_CRASH") or \
         _tool_error_has_code(_dresult, "TOOL_NOT_FOUND") or \
         _tool_error_has_code(_dresult, "TOOL_NOT_ALLOWED"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "Tool call failed (crash, unknown tool, or not allowed). "
            "Use only the tools listed in your system prompt function list. "
            "Try a different tool to achieve the same result. "
            "Do NOT retry the same call."
        ))

    elif _tool_error_has_code(_dresult, "FIND_FILES_FAILED", "find_files"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "FIND_FILES_FAILED: try a simpler glob like *.py or *.ts, "
            "or use search_code / run_bash to explore the directory."
        ))

    elif _tool_error_has_code(_dresult, "LIST_DIR_FAILED", "list_dir"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "LIST_DIR_FAILED: use find_files with **/* pattern "
            "to explore the directory instead."
        ))

    elif _tool_error_has_code(_dresult, "GET_SIGNATURES_FAILED", "get_signatures"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "GET_SIGNATURES_FAILED: use read_file with start_line/end_line "
            "to inspect the file section manually."
        ))

    elif _tool_error_has_code(_dresult, "WRITE_FILE_APPEND_FAILED", "write_file_append"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "WRITE_FILE_APPEND_FAILED: append failed (disk full or permission). "
            "Use write_file to fully overwrite the target path instead."
        ))

    elif _tool_error_has_code(_dresult, "REPLACE_LINES_INVALID_START", "replace_lines") or \
         _tool_error_has_code(_dresult, "REPLACE_LINES_INVALID_END", "replace_lines") or \
         _tool_error_has_code(_dresult, "REPLACE_LINES_FAILED", "replace_lines"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "REPLACE_LINES error: line numbers may be stale. "
            "Call read_file to get current line numbers, then retry. "
            "If that fails, use edit_file(path, old_text, new_text) instead."
        ))

    elif _tool_error_has_code(_dresult, "MISSING_ARG", "git_commit"):
        _matched = True
        _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
            "MISSING_ARG: git_commit requires a non-empty message. "
            "Provide a short one-line description of the changes."
        ))

    elif _tool_error_has_code(_dresult, "INVALID_ARGUMENT"):
        _matched = True
        if _bump(attempts_per_file, f"ia_{_dname}") >= 2:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _esc = (
                f"Repeated INVALID_ARGUMENT on {_dname}. "
                f"Do not call {_dname} again until you have verified "
                f"the exact argument schema. Use a simpler tool if unsure."
            )
            _append_tool_footer(dtool_msgs, _SYS_PREFIX + _esc)
        else:
            _append_tool_msg(dtool_msgs, _tc_id, _dname, _dresult)
            _append_user_hint(dtool_msgs,
                f"INVALID_ARGUMENT on {_dname}. "
                f"Check the required arguments for {_dname} and retry "
                f"with all required fields correctly formatted.")
    return _dresult, _matched

# ── Batch 3: emit-heavy sections (from execute_tool_round) ─────────────────

async def _handle_ask_user(_dname, _dargs, hooks, exec_model, cached_coder_port, run_id_global):
    """S6: ask_user - evict_model + agent_asking/status emits (from execute_tool_round).

    ASK-USER-TOOL-GUARD (2026-09-02): only the actual ask_user tool call may
    announce/pause. Every other tool (write_file, read_file, edit_file, ...)
    executes normally and must NOT emit a spurious "Your input is needed".
    """
    if _dname != "ask_user":
        return
    # ASK-USER-GATE-FIX (2026-09-02): only announce the pause (and evict the
    # coder model) when the run will actually block (gate == "open"). In
    # until_finished / throttled mode tools/runner.py answers autonomously and
    # the run keeps going — evicting here would force an unnecessary cold reload.
    try:
        from tools.runner import _ask_user_gate as _ask_gate_cv
        _ask_gate_val = _ask_gate_cv.get("open")
        _ask_pauses = _ask_gate_val == "open"
    except (ImportError, AttributeError, TypeError, LookupError):
        _ask_gate_val = "?"
        _ask_pauses = True
    import logging as _ask_s6_log
    _ask_s6_log.getLogger("hivemind.tools").info(
        "[ASK-DIAG] S6 gate=%s pauses=%s run_id=%s", _ask_gate_val, _ask_pauses, run_id_global)
    if not _ask_pauses:
        return
    if hooks.evict_model is not None:
        try:
            await hooks.evict_model(exec_model)
            cached_coder_port[0] = None
        except Exception as exc:
            logger.debug("ask_user evict of %s skipped: %s", exec_model, exc)
    # Emit agent_asking for duo_runner (runner.py only emits via _tool_loop_emit)
    # initiate_pause + wait_for_resume handled by runner.py's _handle_ask_user
    await hooks.emit({"type": "agent_asking",
        "question": _dargs.get("question", ""), "run_id": run_id_global})
    await hooks.emit({"type": "status", "content": "⏸️ Agent asks — waiting for the answer…"})

    # ── web_search dedup ──

# NEAR-DUP-STOP (2026-10-17): two web_search queries whose token sets overlap
# this much are the same search with reshuffled words ("... RDP processor RAM
# memory site:wikipedia.org" vs "... RDP processor graphics memory
# site:wikipedia.org"). A plain Jaccard >= 0.72 was too strict for the live case
# (the two real variants scored 0.50), so containment and a shared 3-token
# opener count as well. After _WS_DUP_STOP attempts the tool refuses to search
# instead of burning the per-run websearch budget. LIVE-TUNE (2026-11-04):
# three was too eager for a small model that needs a few rephrasings to find
# the right angle; eight still leaves room under the 20-call run budget.
_WS_DUP_JACCARD = 0.55
_WS_DUP_CONTAIN = 0.70
_WS_DUP_STOP = 8


def _ws_is_near_dup(a: set, b: set) -> bool:
    """Same search with reshuffled words? (see the constants above)"""
    if not a or not b:
        return False
    inter = len(a & b)
    union = len(a | b)
    if union and inter / union >= _WS_DUP_JACCARD:
        return True
    if inter / max(1, min(len(a), len(b))) >= _WS_DUP_CONTAIN:
        return True
    # shared opener ("nintendo 64 technical ...") is the same topic even when
    # the tail differs a lot
    return len(a & b) >= 3 and inter / max(1, len(a)) >= 0.5


def _ws_tokens(query: str) -> set:
    """Comparable token set for a search query (site: operators ignored)."""
    import re as _re

    q = _re.sub(r"\bsite:\S+", " ", str(query or "").lower())
    q = _re.sub(r"[^a-z0-9\u00c0-\u024f]+", " ", q)
    return {w for w in q.split() if len(w) > 2}


async def _execute_one_tool(_dname, _dargs, _dargs_with_model, _i, _pre_results,
                              duo_seen_web_queries, workspace_lock, tool_mode, duo_ws,
                              include_git: bool | None = None) -> str:
    """S7: web_search dedup + tool execution (from execute_tool_round)."""
    # DEDUP-EXEC-MERGE (2026-09-09): web_search and the generic path shared
    # byte-identical execution code; only the dedup prelude differs.
    if _dname == "web_search":
        _ws_query_norm = str(_dargs.get("query", "")).strip().lower()
        if _ws_query_norm and _ws_query_norm in duo_seen_web_queries:
            return f"[web_search dedup: duplicate query skipped: {_ws_query_norm[:180]}]"
        # NEAR-DUP-STOP (2026-10-17, live run): exact-string dedup let a model
        # spend 24 rounds on "Nintendo 64 … site:wikipedia.org" with reshuffled
        # words until the websearch budget was gone and the run died as
        # loop_detected with zero files written. Queries whose token sets
        # overlap that much are the same search: the first one is skipped, and
        # after three of them the tool says stop instead of burning the budget.
        _ws_toks = _ws_tokens(_ws_query_norm)
        _ws_dups = 0
        if _ws_toks:
            for _seen_q in list(duo_seen_web_queries):
                _seen_t = _ws_tokens(_seen_q)
                if not _seen_t:
                    continue
                if _ws_is_near_dup(_ws_toks, _seen_t):
                    _ws_dups += 1
        if _ws_dups >= _WS_DUP_STOP:
            logger.warning("[WS-NEAR-DUP] stopping after %d near-identical searches: %r",
                           _ws_dups, _ws_query_norm[:120])
            return (
                "[TOOL_ERROR:WEBSEARCH_LOOP] "
                f"{_ws_dups} previous searches covered this same topic with "
                "near-identical wording and the results did not improve. STOP "
                "searching now: answer with what you already have, and name the "
                "open point in task_complete instead of trying another variant."
            )
        if _ws_dups >= 1:
            logger.info("[WS-NEAR-DUP] near-duplicate search allowed (n=%d): %r",
                        _ws_dups, _ws_query_norm[:120])
        if _ws_query_norm:
            duo_seen_web_queries.add(_ws_query_norm)

    if _i in _pre_results:
        return _pre_results[_i]

    _READ_TOOL_TIMEOUT = 30.0
    _READ_TOOLS = {"read_file", "search_code", "find_files", "list_dir",
                   "get_file_summary", "get_signatures"}
    try:
        if _dname in _READ_TOOLS:
            return await asyncio.wait_for(
                _invoke_inline_tool(
                    _run_inline_tool,
                    _dname, _dargs_with_model,
                    workspace_lock=workspace_lock,
                    tool_mode=tool_mode, include_websearch=duo_ws,
                    include_git=include_git),
                timeout=_READ_TOOL_TIMEOUT,
            )
        return await _invoke_inline_tool(
            _run_inline_tool,
            _dname, _dargs_with_model,
            workspace_lock=workspace_lock,
            tool_mode=tool_mode, include_websearch=duo_ws,
            include_git=include_git)
    except asyncio.TimeoutError:
        return _tool_error_response(
            "TOOL_TIMEOUT",
            f"{_dname} timed out after {_READ_TOOL_TIMEOUT:.0f}s. "
            "The file system may be unresponsive. "
            "Try a different path or use find_files with a narrower pattern.",
            tool=_dname, mode=tool_mode)
    except Exception as _tool_exc:
        return _tool_error_response(
            "TOOL_EXEC_CRASH",
            f"{type(_tool_exc).__name__}: {str(_tool_exc)[:200]}",
            tool=_dname, mode=tool_mode)

async def _maybe_activate_reactive_think(_dname, _dresult, round_state, dtool_msgs,
                                          hooks, tool_think_auto_mode, exec_has_thinking):
    """S9: misclassification + reactive thinking (from execute_tool_round)."""
    _this_call_failed = False
    if _dname == "run_bash":
        _this_call_failed = _run_bash_failed(_dresult)
    elif _dname in ("patch_file", "edit_file", "write_file", "write_file_append"):
        _this_call_failed = _tool_call_failed(_dresult, _dname)
    elif _dname == "run_python":
        _this_call_failed = bool(_dresult and (
            _tool_error_has_code(_dresult, "RUN_PYTHON_EXEC_ERROR", "run_python")
            or _tool_error_has_code(_dresult, "RUN_PYTHON_TIMEOUT", "run_python")
        ))

    if _this_call_failed:
        round_state.tool_fail_streak += 1
        if (not round_state.think_runtime
            and tool_think_auto_mode != "off"
            and exec_has_thinking
            and not round_state.reactive_think_activated):
            _should_activate = False
            if tool_think_auto_mode == "on_fail" and round_state.tool_fail_streak >= 1:
                _should_activate = True
            elif tool_think_auto_mode == "balanced" and round_state.tool_fail_streak >= 2:
                _should_activate = True
            if _should_activate:
                round_state.think_runtime = True
                round_state.reactive_think_activated = True
                # PHASE-3 CACHE (2026-10-14, audit): this used to push a
                # "<|think_on|>" prefix into EVERY system message in place —
                # a mid-run prefix rewrite measured at [CACHE-MISS]
                # prompt=40302 cached=0 (full re-prefill). Thinking is now
                # re-enabled payload-side: duo_runner's chat_template_kwargs
                # keys off think_runtime, so the only in-context change left
                # is this appended note.
                _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                    "[THINKING ON] Repeated tool failures - think through the "
                    "failure cause step by step before the next tool call."))
                await hooks.emit({
                    "type": "status",
                    "content": (
                        f"🧠 Reactive thinking enabled "
                        f"(mode={tool_think_auto_mode}, "
                        f"fail_streak={round_state.tool_fail_streak})"
                    ),
                })
    elif _dname in ("patch_file", "edit_file", "write_file", "write_file_append",
                    "run_bash", "run_python"):
        round_state.tool_fail_streak = 0


async def _run_bash_fail_fix_pass_insight(_dname, _dargs, _dresult, result, hooks,
                                            workspace_lock, subtask_index):
    """S10: run_bash fail→fix→pass insight (from execute_tool_round)."""
    # VERIFY-SERIAL-GUARD (2026-09-13): this hook runs for EVERY tool — the
    # old unguarded else bumped verify_last_ok_serial on read_file/edit_file/
    # task_complete/etc., equalizing the serials after the first non-bash
    # call and permanently disarming the duo verify gates (VERIFY-GATE-OWNER,
    # critic veto, final hard-stop). Only a passing run_bash says "the last
    # mutations were verified".
    if _dname == "run_tests":
        _rt_str = str(_dresult or "")
        if "[TEST-RESULT] ✅" in _rt_str:
            result.verify_last_ok_serial = max(
                result.verify_last_ok_serial, result.verify_mutation_serial
            )
        return
    if _dname == "run_python":
        _py_str = str(_dresult or "")
        _py_ec = re.findall(r"\[exit code:\s*(-?\d+)\]", _py_str)
        _py_ok = (
            (bool(_py_ec) and int(_py_ec[-1]) == 0)
            or _py_str.strip().startswith("[run_python: executed successfully")
        )
        if not _tool_call_failed(_py_str, "run_python") and _py_ok:
            result.verify_last_ok_serial = max(
                result.verify_last_ok_serial, result.verify_mutation_serial
            )
        return
    if _dname != "run_bash":
        return
    _rb_failed = _run_bash_failed(_dresult)
    if _rb_failed:
        result.last_run_bash_failure = {
            "cmd": str(_dargs.get("cmd", "")).strip(),
            "err": str(_dresult or "")[:260],
            "round": subtask_index + 1,
        }
        result.changed_since_failure = set()
    elif _run_bash_confirmed_exit_zero(_dresult):
        result.verify_last_ok_serial = max(result.verify_last_ok_serial, result.verify_mutation_serial)
        if result.last_run_bash_failure and result.changed_since_failure:
            _files_for_hint = sorted(result.changed_since_failure)[:3]
            from utils.text import build_fix_insight_sentence as _bfis
            _insight = _bfis(
                result.last_run_bash_failure.get("cmd", "run_bash"),
                result.last_run_bash_failure.get("err", ""),
                _files_for_hint)
            _insight_sig = _insight.lower()
            if _insight_sig and _insight_sig != result.last_learned_insight_sig:
                _insight_path = _files_for_hint[0] if _files_for_hint else workspace_lock
                if hooks.remember_insight:
                    # ~4 decay cycles (0.08/cycle) evict it (MIN 0.10).
                    hooks.remember_insight(_insight, trigger_path=_insight_path, source="critic_fail_fix_loop", relevance_score=0.4)
                result.last_learned_insight_sig = _insight_sig
                await hooks.emit({
                    "type": "status",
                    "content": "🧠 Learned insight saved from fail→fix→pass cycle.",
                })
            result.last_run_bash_failure = None
            result.changed_since_failure = set()


def _patch_file_fallback_hint(_dname, _dargs, _dresult, attempts_per_file) -> str:
    """S11: auto-retry patch_file fallback hint (from execute_tool_round)."""
    # DNAME-GUARD (2026-09-13): this hook ran for EVERY failing tool — any
    # 2nd failure without a path arg incremented attempts_per_file[""] and
    # appended a patch_file-branded hint to unrelated errors (blocked
    # run_bash, failing read_file...). Only patch_file/edit_file failures
    # belong in this counter.
    if _dname not in ("patch_file", "edit_file"):
        return _dresult
    _pf_path = _dargs.get("path", "")
    if _tool_call_failed(_dresult, _dname):
        attempts_per_file[_pf_path] = attempts_per_file.get(_pf_path, 0) + 1
        if attempts_per_file[_pf_path] >= 2:
            _dresult += (
                f"\n\n[STATE: {_dname} failed {attempts_per_file[_pf_path]}x on this file. "
                f"Switch strategy: call read_file first to verify exact current contents, then use write_file "
                f"with the complete updated file content (or exact edit_file(old_text, new_text)).]"
            )
    if _tool_error_has_code(_dresult, "PATCH_FILE_EMPTY_OLD_STR", "patch_file"):
        _dresult += (
            "\n\nYou called patch_file with empty arguments. "
            "Call read_file first, then use edit_file(path, old_text, new_text) "
            "or write_file with complete new content."
        )

    return _dresult

def _read_required_and_python_hints(_dname, _dargs, _dresult, tool_error_retries) -> str:
    """S12: READ_REQUIRED cap + run_python hints (from execute_tool_round)."""
    if _dname in ("read_file", "write_file", "edit_file", "patch_file", "replace_lines",
                  "apply_patch", "edit_ast", "lsp_format"):
        if "READ_REQUIRED" in _dresult:
            tool_error_retries["READ_REQUIRED_CONSECUTIVE"] = tool_error_retries.get("READ_REQUIRED_CONSECUTIVE", 0) + 1
            if tool_error_retries["READ_REQUIRED_CONSECUTIVE"] >= 3:
                _rr_path = _dargs.get("path", "")
                _dresult = (
                    f"[SYSTEM] Loop detected: 3+ READ_REQUIRED errors. "
                    f"You must call read_file('{_rr_path}') before editing it. "
                    f"Read the file content first, then call edit_file. Do not skip the read step."
                )
        elif "[HINT:" in _dresult or "[SKIP:" in _dresult or "no read_file needed" in _dresult:
            pass
        else:
            tool_error_retries["READ_REQUIRED_CONSECUTIVE"] = 0

    if _dname == "run_python" and _tool_error_has_code(_dresult, "RUN_PYTHON_EXEC_ERROR", "run_python"):
        _dresult = f"{_dresult}\n\nThe code has errors. Fix them and call run_python again with the corrected code."

    if _dname == "run_python" and _tool_error_has_code(_dresult, "RUN_PYTHON_TIMEOUT", "run_python"):
        _py_to_m = (
            re.search(r'"timeout_s"\s*:\s*(\d+)', str(_dresult or ""))
            or re.search(r"timed out after\s+(\d+)s", str(_dresult or ""))
        )
        _py_to_s = _py_to_m.group(1) if _py_to_m else "45"
        _dresult = (
            f"{_dresult}\n\nPython execution timed out after {_py_to_s}s — likely an infinite loop or excessively "
            f"slow computation. Do NOT re-run the same code. Check for: missing termination conditions, "
            f"unbounded recursion, or operations that can be optimized/replaced."
        )

    return _dresult

def _unknown_error_hint(_dname, _dresult, _dtc_call, dtool_msgs, tool_error_retries):
    """U3: unknown error - retry counter + hint (from execute_tool_round)."""
    dtool_msgs.append({"role": "tool", "content": _dresult,
                        "tool_call_id": _dtc_call.get("id", _dname), "name": _dname})
    if _tool_call_failed(_dresult, _dname):
        tool_error_retries["unknown_error_consecutive"] = tool_error_retries.get("unknown_error_consecutive", 0) + 1
        if tool_error_retries["unknown_error_consecutive"] >= 3:
            if not _recovery_saturated(dtool_msgs):
                _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                    "[REPEATED ERROR] An unrecognized error has occurred 3 times. "
                    "Your current approach is not working. Switch to a completely "
                    "different tool or strategy to achieve the same result."
                ))
            tool_error_retries["unknown_error_consecutive"] = 0
    else:
        tool_error_retries["unknown_error_consecutive"] = 0


def _norm_fc_path(raw_path: str, ws_root: Path | None) -> str:
    """Normalize a file_changes key to slash-separated workspace-relative form."""
    raw = str(raw_path or "").strip()
    if not raw:
        return ""
    if ws_root is not None:
        try:
            p = Path(raw)
            if p.is_absolute():
                return p.resolve().relative_to(ws_root).as_posix()
        except (OSError, ValueError):
            pass
    norm = raw.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _compute_text_diff_counts(old_text: str, new_text: str) -> tuple[int, int]:
    """Compute exact line-level (added, removed) counts between old_text and new_text."""
    import difflib
    old_lines = old_text.replace("\r\n", "\n").splitlines()
    new_lines = new_text.replace("\r\n", "\n").splitlines()
    autojunk = (len(old_lines) + len(new_lines)) > 20000
    added = 0
    removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
        None, old_lines, new_lines, autojunk=autojunk
    ).get_opcodes():
        if tag == "insert":
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "replace":
            removed += i2 - i1
            added += j2 - j1
    return added, removed


def _compute_edit_args_diff(dargs: dict | None) -> tuple[int, int] | None:
    """Compute exact (added, removed) line counts from edit_file/patch_file args."""
    if not isinstance(dargs, dict):
        return None
    _old_keys = ("old_text", "old_str", "old_string", "search")
    _new_keys = ("new_text", "new_str", "new_string", "replace")
    edits = dargs.get("edits")
    if isinstance(edits, list) and edits:
        tot_add = 0
        tot_rem = 0
        matched = 0
        for item in edits:
            if not isinstance(item, dict):
                continue
            ov = next((item[k] for k in _old_keys if isinstance(item.get(k), str)), None)
            nv = next((item[k] for k in _new_keys if isinstance(item.get(k), str)), None)
            if ov is not None and nv is not None:
                a, r = _compute_text_diff_counts(ov, nv)
                tot_add += a
                tot_rem += r
                matched += 1
        if matched:
            return tot_add, tot_rem
    ov = next((dargs[k] for k in _old_keys if isinstance(dargs.get(k), str)), None)
    nv = next((dargs[k] for k in _new_keys if isinstance(dargs.get(k), str)), None)
    if ov is not None and nv is not None:
        return _compute_text_diff_counts(ov, nv)
    return None


def _merge_file_change(
    file_changes: dict,
    path: str,
    *,
    op: str,
    lines_added: int = 0,
    lines_removed: int = 0,
    blocks: int | None = None,
) -> dict:
    """Accumulate per-file change metrics across multiple edits in a run."""
    prev = file_changes.get(path)
    if prev is None:
        entry: dict = {
            "op": op,
            "lines_added": int(lines_added),
            "lines_removed": int(lines_removed),
        }
        if blocks is not None:
            entry["blocks"] = int(blocks)
        file_changes[path] = entry
        return entry
    prev_op = prev.get("op", op)
    if op == "deleted":
        merged_op = "deleted"
    elif prev_op == "created":
        merged_op = "created"
    elif prev_op == "deleted" and op in ("created", "write", "rewrote"):
        merged_op = "rewrote"
    else:
        merged_op = op
    entry = {
        "op": merged_op,
        "lines_added": int(prev.get("lines_added", 0)) + int(lines_added),
        "lines_removed": int(prev.get("lines_removed", 0)) + int(lines_removed),
    }
    prev_blocks = prev.get("blocks")
    if blocks is not None or prev_blocks is not None:
        entry["blocks"] = int(prev_blocks or 0) + int(blocks or 0)
    file_changes[path] = entry
    return entry


def build_files_summary_payload(
    file_changes: dict,
    ws_root: str | Path | None = None,
    tx=None,
) -> dict | None:
    """Build the final ``files_summary`` SSE payload, reconciling against the
    run transaction's pre-run baselines when available so repeated edits to
    the same file report exact net +added/-removed lines and reverted files
    are omitted."""
    if not file_changes:
        return None
    _ws = Path(ws_root).resolve() if ws_root else None
    reconciled: list[dict] = []
    for p, info in file_changes.items():
        if not isinstance(info, dict):
            continue
        op = str(info.get("op") or "edited")
        added = int(info.get("lines_added") or 0)
        removed = int(info.get("lines_removed") or 0)
        if op == "write":
            op = "created"
            if added == 0 and info.get("lines"):
                added = int(info.get("lines") or 0)
        if tx is not None and hasattr(tx, "run_line_diff"):
            try:
                _p = Path(p)
                _abs = (
                    _p.resolve()
                    if _p.is_absolute()
                    else ((_ws / _p).resolve() if _ws is not None else _p.resolve())
                )
                _diff = tx.run_line_diff(_abs)
            except OSError:
                _diff = None
            if _diff is not None:
                _d_add, _d_rem, _d_status = _diff
                if _d_status in ("unchanged", "reverted"):
                    continue
                added, removed = _d_add, _d_rem
                if _d_status == "created":
                    op = "created"
                elif _d_status == "deleted":
                    op = "deleted"
                elif op in ("write", "created"):
                    op = "edited"
        reconciled.append({
            **info,
            "path": p,
            "op": op,
            "lines_added": added,
            "lines_removed": removed,
        })
    if not reconciled:
        return None
    created = sum(1 for f in reconciled if f["op"] == "created")
    rewrote = sum(1 for f in reconciled if f["op"] == "rewrote")
    edited = sum(1 for f in reconciled if f["op"] in ("edited", "patched"))
    appended = sum(1 for f in reconciled if f["op"] == "append")
    deleted = sum(1 for f in reconciled if f["op"] == "deleted")
    total_added = sum(f["lines_added"] for f in reconciled)
    total_removed = sum(f["lines_removed"] for f in reconciled)
    return {
        "type": "files_summary",
        "files": reconciled,
        "n_files": len(reconciled),
        "summary": {
            "created": created,
            "edited": edited,
            "rewrote": rewrote,
            "appended": appended,
            "deleted": deleted,
            "lines_added": total_added,
            "lines_removed": total_removed,
        },
    }


async def _track_file_changes(_dname, _dargs, _dresult, result, file_changes,
                               dtool_msgs, hooks, _is_git_repo, _ws_root=None):
    """S15: file-change tracking incl. git auto-diff (from execute_tool_round)."""
    if _dname == "apply_patch" and not _tool_call_failed(_dresult, _dname):
        from tools.patch_diff import PatchError as _PE, parse_unified_diff as _parse_ud
        _ws = Path(_ws_root).resolve() if _ws_root else Path(os.environ.get("HIVEMIND_WORKSPACE", ".")).resolve()
        try:
            _fps = _parse_ud(str((_dargs or {}).get("patch") or (_dargs or {}).get("diff") or ""))
        except _PE:
            _fps = []
        _by_path: dict[str, dict] = {}
        for _fp in _fps:
            _t = _norm_fc_path(_fp.target, _ws)
            if not _t:
                continue
            _entry = _by_path.setdefault(_t, {"added": 0, "removed": 0, "deleted": False, "created": _fp.is_new_file})
            _entry["added"] += _fp.added()
            _entry["removed"] += _fp.removed()
            _entry["deleted"] = _fp.is_delete
        for _t, _st in _by_path.items():
            _op = "deleted" if _st["deleted"] else ("created" if _st["created"] else "patched")
            def _read_ap_content(_tp: str = _t) -> str:
                try:
                    _p = Path(_tp)
                    _abs = _p.resolve() if _p.is_absolute() else (_ws / _p).resolve()
                    if _abs.exists() and _abs.stat().st_size <= 256 * 1024:
                        return _abs.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    return ""
                return ""
            _fc_content = "" if _op == "deleted" else await asyncio.to_thread(_read_ap_content)
            _merge_file_change(file_changes, _t, op=_op, lines_added=_st["added"], lines_removed=_st["removed"])
            await hooks.emit({"type": "file_change", "path": _t, "op": _op,
                              "lines_added": _st["added"], "lines_removed": _st["removed"],
                              "content": _fc_content})
            if result.last_run_bash_failure:
                result.changed_since_failure.add(_t)
        return
    if _dname not in ("write_file", "edit_file", "write_file_append",
                      "patch_file", "replace_lines", "edit_ast"):
        return
    _fc_raw_path = (_dargs or {}).get("path", "")
    if _fc_raw_path and not _tool_call_failed(_dresult, _dname):
        _fc_content = ""
        # SYNC-IO-ASYNC (2026-09-09): file read off the event loop.
        # WS-FROM-CALLER (2026-09-19): use the run's real workspace — the
        # old HIVEMIND_WORKSPACE env fallback made the containment check
        # fail whenever the workspace came from the UI, so file_change
        # shipped an EMPTY content and the panel's File view never showed
        # the whole file.
        _ws = Path(_ws_root).resolve() if _ws_root else Path(os.environ.get("HIVEMIND_WORKSPACE", ".")).resolve()
        _fc_path = _norm_fc_path(_fc_raw_path, _ws)
        def _read_fc_content() -> str:
            try:
                _p = Path(_fc_raw_path)
                _abs = _p.resolve() if _p.is_absolute() else (_ws / _p).resolve()
                if _abs.exists() and _abs.stat().st_size <= 256 * 1024:
                    return _abs.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return ""
            return ""
        try:
            _fc_content = await asyncio.to_thread(_read_fc_content)
        except Exception:
            _fc_content = ""
        _res_str = str(_dresult or "")
        if _dname == "write_file":
            _fc_lines = (
                len(_fc_content.splitlines())
                if _fc_content
                else len(str((_dargs or {}).get("content", "")).splitlines())
            )
            _w_cr = re.search(r"\[write_file: created '[^']+' \(\+(\d+) lines\)\]", _res_str)
            _w_rw = re.search(r"\[write_file: rewrote '[^']+' \(\+(\d+)/-(\d+|\?) lines\)\]", _res_str)
            if _w_rw:
                _w_add = int(_w_rw.group(1))
                _w_rem = int(_w_rw.group(2)) if _w_rw.group(2).isdigit() else 0
                _merge_file_change(file_changes, _fc_path, op="rewrote",
                                   lines_added=_w_add, lines_removed=_w_rem)
                await hooks.emit({"type": "file_change", "path": _fc_path,
                                  "op": "rewrote", "lines_added": _w_add,
                                  "lines_removed": _w_rem, "lines": _w_add,
                                  "content": _fc_content})
            else:
                _w_add = int(_w_cr.group(1)) if _w_cr else _fc_lines
                _merge_file_change(file_changes, _fc_path, op="created",
                                   lines_added=_w_add, lines_removed=0)
                await hooks.emit({"type": "file_change", "path": _fc_path,
                                  "op": "created", "lines_added": _w_add,
                                  "lines_removed": 0, "lines": _w_add,
                                  "content": _fc_content})
            if result.last_run_bash_failure:
                result.changed_since_failure.add(_fc_path)
        elif _dname == "edit_file":
            # Parse unified edit_file/write_file result: created / rewrote / edited
            _cr = re.search(r"\[(?:edit_file|write_file): created '[^']+' \(\+(\d+) lines\)\]", _res_str)
            _rw = re.search(r"\[(?:edit_file|write_file): rewrote '[^']+' \(\+(\d+)/-(\d+) lines\)\]", _res_str)
            _bl = (
                re.search(r"\[(?:edit_file|write_file): '[^']+' - (\d+)/\d+ blocks applied \(([+-]\d+) lines\)\]", _res_str)
                or re.search(r"\[(?:edit_file|write_file): '[^']+' applied (\d+) edits \(([+-]\d+) lines\)\]", _res_str)
            )
            _rp = None if _bl else re.search(r"\[(?:edit_file|write_file): '[^']+' replaced \(([+-]\d+) lines\)\]", _res_str)
            _fz = None if (_bl or _rp) else re.search(r"\[edit_file: '[^']+' edited via fuzzy match\]", _res_str)
            if _cr:
                _added = int(_cr.group(1))
                _merge_file_change(file_changes, _fc_path, op="created", lines_added=_added, lines_removed=0)
                await hooks.emit({"type": "file_change", "path": _fc_path,
                                  "op": "created", "lines_added": _added, "content": _fc_content})
            elif _rw:
                _added = int(_rw.group(1))
                _removed = int(_rw.group(2))
                _merge_file_change(file_changes, _fc_path, op="rewrote", lines_added=_added, lines_removed=_removed)
                await hooks.emit({"type": "file_change", "path": _fc_path,
                                  "op": "rewrote", "lines_added": _added, "lines_removed": _removed, "content": _fc_content})
            else:
                _m = _bl if _bl is not None else (_rp if _rp is not None else _fz)
                if _m is not None:
                    _applied = int(_bl.group(1)) if _bl is not None else 1
                    _exact = _compute_edit_args_diff(_dargs)
                    if _exact is not None:
                        _added, _removed = _exact
                    elif _bl is not None:
                        _delta = int(_bl.group(2))
                        _added, _removed = max(0, _delta), abs(min(0, _delta))
                    elif _rp is not None:
                        _delta = int(_rp.group(1))
                        _added, _removed = max(0, _delta), abs(min(0, _delta))
                    else:
                        _added, _removed = 0, 0
                    _merge_file_change(file_changes, _fc_path, op="edited",
                                       lines_added=_added, lines_removed=_removed, blocks=_applied)
                    await hooks.emit({"type": "file_change", "path": _fc_path,
                                      "op": "edited", "blocks": _applied, "lines_added": _added, "lines_removed": _removed, "content": _fc_content})
            if result.last_run_bash_failure:
                result.changed_since_failure.add(_fc_path)
        elif _dname == "write_file_append":
            _fc_lines = len(str((_dargs or {}).get("content", "")).splitlines()) or 1
            _merge_file_change(file_changes, _fc_path, op="append", lines_added=_fc_lines, lines_removed=0)
            await hooks.emit({"type": "file_change", "path": _fc_path,
                              "op": "append", "lines_added": _fc_lines, "content": _fc_content})
            if result.last_run_bash_failure:
                result.changed_since_failure.add(_fc_path)
        elif _dname == "patch_file":
            _pf_m = re.search(r"(\d+)/(\d+) blocks applied", _res_str)
            _pf_blocks = int(_pf_m.group(1)) if _pf_m else 1
            _exact = _compute_edit_args_diff(_dargs)
            _pf_pair = re.search(r"\(\+(\d+)/-(\d+) lines", _res_str)
            _pf_delta = re.search(r"\(([+-]\d+) lines\)", _res_str)
            if _exact is not None:
                _pf_added, _pf_removed = _exact
            elif _pf_pair:
                _pf_added, _pf_removed = int(_pf_pair.group(1)), int(_pf_pair.group(2))
            elif _pf_delta:
                _pf_d = int(_pf_delta.group(1))
                _pf_added, _pf_removed = max(0, _pf_d), abs(min(0, _pf_d))
            else:
                _pf_added, _pf_removed = 0, 0
            _merge_file_change(file_changes, _fc_path, op="edited",
                               lines_added=_pf_added, lines_removed=_pf_removed, blocks=_pf_blocks)
            await hooks.emit({"type": "file_change", "path": _fc_path,
                              "op": "edited",
                              "blocks": _pf_blocks,
                              "lines_added": _pf_added, "lines_removed": _pf_removed,
                              "content": _fc_content})
            if result.last_run_bash_failure:
                result.changed_since_failure.add(_fc_path)
        elif _dname == "replace_lines":
            # REPLACE-LINES-TRACK (2026-09-10): was not tracked at all.
            _rl_m = re.search(r"\(\+(\d+)/-(\d+)\)", _res_str)
            _rl_added = int(_rl_m.group(1)) if _rl_m else 0
            _rl_removed = int(_rl_m.group(2)) if _rl_m else 0
            _merge_file_change(file_changes, _fc_path, op="edited",
                               lines_added=_rl_added, lines_removed=_rl_removed)
            await hooks.emit({"type": "file_change", "path": _fc_path,
                              "op": "edited", "lines_added": _rl_added, "lines_removed": _rl_removed,
                              "content": _fc_content})
            if result.last_run_bash_failure:
                result.changed_since_failure.add(_fc_path)
        elif _dname == "edit_ast":
            _ea_m = re.search(r"\(lines\s+(\d+)-(\d+)\)", _res_str)
            _ea_removed = max(0, int(_ea_m.group(2)) - int(_ea_m.group(1)) + 1) if _ea_m else 0
            _ea_new = (_dargs or {}).get("new_code", "")
            _ea_added = (
                len(str(_ea_new).strip("\n").splitlines())
                if isinstance(_ea_new, str) and _ea_new.strip()
                else 0
            )
            _merge_file_change(file_changes, _fc_path, op="edited",
                               lines_added=_ea_added, lines_removed=_ea_removed)
            await hooks.emit({"type": "file_change", "path": _fc_path,
                              "op": "edited", "lines_added": _ea_added, "lines_removed": _ea_removed,
                              "content": _fc_content})
            if result.last_run_bash_failure:
                result.changed_since_failure.add(_fc_path)

def _register_context_lru(dtool_msgs: list[dict], tool_ctx_lru, _focus_path: str,
                          _dname: str, _dresult: str,
                          cache_horizon: int = 0, superseded: list | None = None,
                          batch_read_info: list[tuple[str, str, bool]] | None = None):
    """S16: context LRU registration (from execute_tool_round).

    LRU-B (dedupe): when a NEW read_file output for a path already present in
    the context is registered, the older full copies of the same path are
    stale/redundant - evict them immediately (recall marker) so repeated reads
    of one file do not occupy multiple copies of the context window.

    cache_horizon/superseded: see
    context.compression.evict_stale_reads_for_path (CACHE-HORIZON).
    """
    _tool_msg_idx = -1
    if dtool_msgs and dtool_msgs[-1].get("role") == "tool":
        _tool_msg_idx = len(dtool_msgs) - 1
    elif len(dtool_msgs) >= 2 and dtool_msgs[-2].get("role") == "tool":
        _tool_msg_idx = len(dtool_msgs) - 2
    if _tool_msg_idx >= 0:
        from context.compression import _weighted_ttl
        _res_str = str(_dresult or "")
        _reg_paths: list[str] = []
        _batch_full_paths: list[str] = []
        if _dname == "read_file":
            if _focus_path:
                _reg_paths.append(str(_focus_path))
            if batch_read_info is not None:
                for _req_p, _abs_p, _is_full_item in batch_read_info:
                    for _cand in (_req_p, _abs_p):
                        _cs = str(_cand or "").strip()
                        if _cs and _cs not in _reg_paths:
                            _reg_paths.append(_cs)
                    if _is_full_item:
                        _fp_key = str(_req_p or _abs_p or "").strip()
                        if _fp_key and _fp_key not in _batch_full_paths:
                            _batch_full_paths.append(_fp_key)
            else:
                from utils.file import extract_read_header_paths as _extract_hdr_paths
                _hdr_items = _extract_hdr_paths(_res_str, batch_only=True)
                if not _hdr_items:
                    _hdr_items = _extract_hdr_paths(_res_str.splitlines()[0] if _res_str else "")
                for _bp, _is_full_hdr in _hdr_items:
                    if _bp not in _reg_paths:
                        _reg_paths.append(_bp)
                    if _is_full_hdr and _bp not in _batch_full_paths:
                        _batch_full_paths.append(_bp)
        tool_ctx_lru.register(
            _tool_msg_idx,
            path=_focus_path,
            size_chars=len(_res_str),
            kind=_dname,
            ttl_override=_weighted_ttl(_res_str, tool_ctx_lru.default_ttl),
            paths=_reg_paths if _reg_paths else None,
        )
        if _dname == "read_file":
            # Only dedupe when the NEW read is a FULL read ("total lines: N"
            # header). Partial reads (start_line/end_line windows of the same
            # file) carry different content and are NOT duplicates - keep them.
            _dedup_targets: list[str] = list(_batch_full_paths)
            if (
                batch_read_info is None
                and not _dedup_targets
                and _focus_path
                and re.match(r"\[[^\r\n]+?\s+total lines:\s*\d+\]", _res_str) is not None
            ):
                _dedup_targets.append(_focus_path)
            if _dedup_targets:
                from context.compression import evict_stale_reads_for_path as _evict_dup
                for _dt in _dedup_targets:
                    _evicted_dup = _evict_dup(
                        messages=dtool_msgs,
                        lru=tool_ctx_lru,
                        path=_dt,
                        exclude_idx=_tool_msg_idx,  # keep the newest copy
                        cache_horizon=cache_horizon,
                        superseded=superseded,
                    )
                    if _evicted_dup:
                        logger.debug(
                            "[LRU-DEDUP] read_file dedupe: evicted %d older full copies of %s",
                            _evicted_dup, _dt)


@dataclass
class ToolRoundState:
    """Bundled round state (17 mutable slots) — audit point
    "36 params / mutable-slot boxing": the slots are passed as one object
    instead of 17 individual parameters."""
    tool_ctx_lru: object = None
    duo_deadline_at: float = 0.0
    # +300 s grace per successful write is legitimate progress, but unbounded
    # extensions let a run outlive its configured timeout indefinitely. One
    # extension max (live 2026-10-31: 900 s configured, 1064 s coder phase).
    # Shared list because this dataclass is rebuilt every round; a per-round
    # counter granted the extension again each time.
    grace_extensions_ref: list = field(default_factory=lambda: [0])
    explore_lease_count: list = field(default_factory=lambda: [0])
    verify_mutation_serial: int = 0
    verify_last_ok_serial: int = 0
    last_run_bash_failure: dict | None = None
    changed_since_failure: set = field(default_factory=set)
    last_learned_insight_sig: str = ""
    last_too_large_path: list = field(default_factory=lambda: [None])
    attempts_per_file: dict = field(default_factory=dict)
    # WEDGE-HANDOFF (2026-09-17): per-chunk detection state from duo_runner
    # (same object every round, like attempts_per_file). None = feature off.
    wedge_state: dict | None = None
    tool_error_retries: dict = field(default_factory=dict)
    call_sigs: list = field(default_factory=list)
    # BACKGROUND-POLL-LOOP (2026-11-30): run-persistent poll streak (see
    # track_background_poll); passed in by the runner, never call_sigs.
    poll_state: dict = field(default_factory=dict)
    recent_focus_paths: list = field(default_factory=list)
    file_changes: dict = field(default_factory=dict)
    # RUN-WIDE written files (2026-11-04): file_changes is reset per round;
    # the static-only test guard needs the complete run list.
    run_written_files: list = field(default_factory=list)
    duo_seen_web_queries: set = field(default_factory=set)
    # READ-BEFORE-EDIT (2026-11-07): run-persistent maps the runner owns
    # (state.setdefault) and passes into every round. The executor block used
    # to read them from this state, but the fields were missing since the
    # executor split — the AttributeError was swallowed and the freshness
    # nudge never fired. Declared here so the block is live again.
    reads_seen: dict = field(default_factory=dict)
    freshness_warned: dict = field(default_factory=dict)
    cached_coder_port: list = field(default_factory=lambda: [None])
    task_complete_blocked_count: list = field(default_factory=lambda: [0])
    total_tool_errors: list = field(default_factory=lambda: [0])
    # RUN-PERSISTENT-REFS (2026-09-11): ToolRoundState is re-created EVERY
    # tool round (duo_runner.py), so plain int/bool fields reset each round
    # even when their comment says "per RUN". These live as one-element list
    # refs created once per run in duo_runner and passed in — same pattern as
    # task_complete_blocked_count / cached_coder_port above.
    tc_consecutive: list = field(default_factory=lambda: [0])   # TC-DE-NAG: consecutive task_complete calls without acting
    at_nosuite_nudged: list = field(default_factory=lambda: [False])  # SMOKE-NUDGE: once per RUN
    # CACHE-HORIZON (2026-09-04): first message index of this tool round.
    # Everything < cache_horizon has already been sent to llama.cpp (immutable
    # prefix); mutating it there would kill the prefix cache and is only
    # allowed as an append-only notice. Everything >= cache_horizon is unsent
    # and may be changed freely in-place.
    cache_horizon: int = 0
    superseded_paths: list = field(default_factory=list)
    # LADDER-PERSIST (2026-09-09, ref-converted 2026-09-11): counter lives
    # across rounds — previously a function-local (then a fresh-per-round
    # field), which made the ladder dead for 1-tool-call-per-round runs.
    consecutive_reads: list = field(default_factory=lambda: [0])
    last_read_path: list = field(default_factory=lambda: [""])
    read_ladder_fired: list = field(default_factory=lambda: [False])
    # WIDE-READ-STREAK (2026-10-17): consecutive read_file calls across ALL
    # paths, reset by any write/bash. `consecutive_reads` resets on a path
    # change (PATH-RESET 2026-09-09: reading different files is normal
    # exploration), so it can never see "read 8 files, wrote nothing" — which
    # is the case the ladder hint talks about. This counter is the wide view.
    wide_read_streak: list = field(default_factory=lambda: [0])
    # SAME-FILE-READ-LOOP (2026-11-27): per-(path, start_line, end_line) repeat
    # read counts without an intervening write/edit/test/bash. Replaces the
    # cross-file Read-Ladder hint with an exact same-file loop abort.
    same_file_reads: dict = field(default_factory=dict)
    # EDIT-LOOP-SOFT-RECOVERY (2026-11-26): allow one soft recovery injection on
    # the first 3x identical edit_file/patch loop before hard-aborting the run.
    edit_loop_recoveries: list = field(default_factory=lambda: [0])
    recovered_loop_sigs: set = field(default_factory=set)
    # WEBSEARCH-BUDGET-STOP (2026-09-17): consecutive budget-exhausted
    # web_search calls; >=2 stops the run (run-persistent ref).
    # SEND-FILE (2026-11-04): true only for runs started by the Telegram
    # gateway. The schema is also gated, but the dispatch guard keeps a
    # hallucinated tool name from reaching the handler in desktop/API runs.
    allow_send_file: bool = False
    allow_view_image: bool = False
    ws_budget_streak: list = field(default_factory=lambda: [0])
    # WEBSEARCH-SOFT-STOP (2026-10-17): once the budget is gone the tool is
    # switched OFF for this run instead of killing it (live: 24 rounds,
    # loop_detected, 0 files written because web_search kept retrying).
    ws_disabled: list = field(default_factory=lambda: [False])
    # TC-TEST-TRUTH (2026-10-14): last observed test outcome for this RUN
    # ("green" / "red" / "nosuite"), set from run_tests results (model-invoked
    # and auto-test). task_complete upgrades its "untested" build_status
    # default with this — the badge previously said "untested" even when the
    # model had written and run green tests (run truth > missing model claim).
    last_test_outcome: list = field(default_factory=lambda: [None])
