# -*- coding: utf-8 -*-
"""Shared tool-call execution loop extracted from duo_runner.py (~430L inline).

Handles: arg parsing, _run_inline_tool dispatch, error injection (too-large,
file-exists, invalid-format), loop detection, reactive thinking, file-change
tracking, context LRU, ask_user/web_search special cases, Until-Finished
stuck detection, user abort check.

Does NOT handle: context compression, POST+retry, plan tracking, exception
recovery — those remain in duo_runner.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Awaitable, cast

from tools.runner import _run_inline_tool
from tools.limits import READ_SAME_FILE_ABORT
from utils.tool import (
    parse_tool_args as _parse_tool_args,
    run_bash_confirmed_exit_zero as _run_bash_confirmed_exit_zero,
    run_bash_failed as _run_bash_failed,
)
from sse.events import make_tool_call_event as _make_tool_call_event, make_tool_result_event as _make_tool_result_event
from tools.errors import tool_call_failed as _tool_call_failed, tool_error_has_code as _tool_error_has_code, tool_error_response as _tool_error_response
from core.agentic_duo_state import DuoRoundState
from core import wedge_handoff as _wedge
from core.tool_exec_helpers import (
    ToolRoundState,
    _SYS_PREFIX,
    _invoke_inline_tool,
    _prefetch_readonly_tools, _warn_duplicate_write_targets, _track_focus_path,
    _note_successful_write, _track_same_file_read,
    _handle_too_large, _inject_tool_error_hints,
    _append_tool_footer,
    _handle_ask_user, _execute_one_tool, _maybe_activate_reactive_think,
    _run_bash_fail_fix_pass_insight, _patch_file_fallback_hint,
    _read_required_and_python_hints, _unknown_error_hint,
    _track_file_changes, _register_context_lru, _track_edit_noop,
    _recovery_saturated,
    BG_POLL_TOOLS, track_background_poll, should_hint_background_poll,
)

if TYPE_CHECKING:
    # Type-only: the runtime object comes in via ToolRoundState.tool_ctx_lru.
    from hive_functions.memory import ToolContextLRU

_logger = logging.getLogger("tool_executor")


def _extract_apply_patch_paths(dargs: dict | None, *, existing_only: bool = False) -> list[str]:
    """Return unique target paths referenced by an apply_patch call."""
    if not isinstance(dargs, dict):
        return []
    patch_text = str(dargs.get("patch") or dargs.get("diff") or "")
    if not patch_text:
        return []
    from tools.patch_diff import patch_targets
    return patch_targets(patch_text, include_new=not existing_only)


# ── task_complete block/allow ladder (was 5 near-identical inline copies) ──
_TC_ALLOWED_MSG = ("[task_complete ALLOWED] Accepted with status=blocked "
                   "after repeated attempts — proceeding.")

def _task_complete_ladder(trs, dtool_msgs, result, allow_on_blocked: bool,
                          blocked_msg: str, allowed_msg: str | None = None) -> str:
    """Count a blocked task_complete attempt. Returns:
    'block'       -> feedback injected; caller continues the round loop
    'allow_break' -> accepted (3rd attempt + tc_blocked); caller breaks
    'allow'       -> accepted without tc_blocked; caller keeps its own flow
    """
    trs.task_complete_blocked_count[0] += 1
    if trs.task_complete_blocked_count[0] < 3:
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + blocked_msg)
        return "block"
    if allowed_msg is not None:
        _append_tool_footer(dtool_msgs, _SYS_PREFIX + allowed_msg)
    result.task_complete_called = True
    return "allow_break" if allow_on_blocked else "allow"

def _apply_test_truth_to_tc(result_text: str, outcome: str) -> str:
    """TC-TEST-TRUTH (2026-10-14): the task_complete handler defaults
    build_status to "untested" when the model passes no explicit status —
    the UI badge then showed "untested" even on runs with green tests.
    Upgrade ONLY the default: an explicit model status like "blocked" stays,
    "nosuite" (no test framework found) stays untested on purpose."""
    if outcome not in ("green", "red"):
        return result_text
    _new = "passing" if outcome == "green" else "failing"
    return str(result_text).replace("Build: untested", f"Build: {_new}", 1)

def _render_tool_menu(tool_mode: str, duo_ws: bool, max_items: int = 30,
                      compact: bool = False,
                      include_git: bool | None = None) -> str:
    """BASH-LOOP-REINJECT (2026-09-02): build a compact list of the tools that
    are actually available in this mode, so a bash-looping model is reminded of
    its full toolset instead of being aborted.
    compact=True (audit phase 5, 2026-10-14): names only — the full menu ran
    up to ~5.2k chars and this injection can fire on EVERY bash-loop breach;
    the model already has the full descriptions in its tool schema."""
    try:
        from tools.definitions import _get_inline_tools as _gt
        _tools = _gt(
            include_websearch=duo_ws, mode=tool_mode,
            include_git=include_git) or []
    except Exception:
        return ""
    if compact:
        _names = [t.get("function", {}).get("name", "") for t in _tools[:max_items]]
        return "  " + ", ".join(n for n in _names if n)
    _lines = []
    for _t in _tools[:max_items]:
        try:
            _fn = _t.get("function", {})
            _name = _fn.get("name", "")
            _desc = str(_fn.get("description", "") or "").replace("\n", " ").strip()
            if not _name:
                continue
            if _desc:
                # first meaningful sentence as one-line purpose
                _first = re.split(r"(?<=[.!?])\s", _desc)[0].strip()
                if len(_first) > 160:
                    _first = _first[:160] + "…"
                _lines.append(f"  - {_name}: {_first}")
            else:
                _lines.append(f"  - {_name}")
        except Exception:
            continue
    return "\n".join(_lines)


# ═══════════════════════════════════════════════════════════════════════════
#  Hooks  —  callbacks duo_runner must provide
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class ToolExecHooks:
    """Callbacks wired by duo_runner to inject context-dependent behaviour."""
    emit: Callable[[dict], Awaitable[None]]
    is_aborted: Callable[[str], bool]                     # (chat_id) -> bool
    on_tool_result: Callable[[str, dict, str], Awaitable[bool | None]] | None = None
    # ^ (tool_name, args, result) -> return True to break loop (stuck detection)
    remember_insight: Callable[..., Awaitable] | None = None
    evict_model: Callable[[str], Awaitable] | None = None


# ═══════════════════════════════════════════════════════════════════════════
#  Tool-exec result
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class ToolExecResult:
    loop_detected: bool = False
    duo_timed_out: bool = False
    file_changes: dict = field(default_factory=dict)
    verify_mutation_serial: int = 0
    verify_last_ok_serial: int = 0
    last_run_bash_failure: dict | None = None
    changed_since_failure: set = field(default_factory=set)
    last_learned_insight_sig: str = ""
    recent_focus_paths_updated: list = field(default_factory=list)
    last_tool_name: str = ""       # for plan tracker
    last_tool_result: str = ""     # for plan tracker
    task_complete_called: bool = False
    # SEND-FILE: validated paths the model asked to deliver. The runner
    # holds them until the final verification has passed, then emits the
    # send_file events as the last action of the run.
    send_files: list[str] = field(default_factory=list)
    viewed_images: list[dict] = field(default_factory=list)
    extra_user_msg: str = ""            # injected into dtool_msgs when set
    deadline_extended_to: float = 0.0   # DEADLINE-GRACE: new run deadline after write progress
    wedge_file: str = ""                # WEDGE-HANDOFF: path whose edit keeps failing




# BUDGET-CAP FIELDS (2026-10-14, task 2): which Budgets field caps which
# tool's result. Tools not listed use the default field (tool_result_cap,
# prefill-time-capped). read_file is listed: its handler already self-caps at
# read_char_cap WITH a range hint (file_ops TRUNCATED tails), so giving it the
# prefill-capped default here would throw away legitimate range-read content
# and force ~7 calls for one 30k-char file. One mapping, no scattered ifs.
_TOOL_CAP_FIELD = {
    "read_file": "read_char_cap",
    "get_signatures": "read_char_cap",
    "find_files": "read_char_cap",
}
_TOOL_CAP_FIELD_DEFAULT = "tool_result_cap"


def _cap_for_tool(tool_name: str) -> int:
    try:
        from core.budgets import active as _b_active
        b = _b_active()
        field = _TOOL_CAP_FIELD.get(str(tool_name or ""), _TOOL_CAP_FIELD_DEFAULT)
        return int(getattr(b, field, b.tool_result_cap) or b.tool_result_cap)
    except Exception:
        from tools.limits import EXEC_RESULT_CAP_FALLBACK
        return EXEC_RESULT_CAP_FALLBACK


def _cap_tool_result(result: str, max_chars: int | None = None,
                     tool_name: str = "") -> str:
    """Truncate tool results exceeding max_chars to prevent silent context-window overflow.
    BUDGETS (2026-10-14): the default cap derives from the run's resolved
    budgets (fraction of n_ctx) — no fixed staffel. Fallback constant only
    for contexts without a run. The cap FIELD is per-tool (_TOOL_CAP_FIELD):
    read_file uses read_char_cap (its handler self-caps with a range hint),
    everything else uses the prefill-capped tool_result_cap.
    For non-read_file tools (test/shell outputs), preserve both head (65%) and
    tail (35%) so failure summaries at the end are not cut off."""
    if max_chars is None:
        max_chars = _cap_for_tool(tool_name)
    if not isinstance(result, str) or len(result) <= max_chars:
        return result
    # TRUNCATION-HONESTY (2026-10-15): the generic tail told the model to
    # "Use read_file" ON a read_file result (circular) and carried no
    # pointer - read as "the write did not complete". read_file gets its
    # own tail; every other tool preserves head + tail when budget allows.
    if str(tool_name or "") == "read_file":
        cutoff = result.rfind("\n", 0, max_chars)
        if cutoff < max_chars // 2:
            cutoff = max_chars
        return (
            result[:cutoff]
            + f"\n\n[read_file output truncated at {max_chars} chars — "
              "the file on disk is COMPLETE; continue with start_line/end_line]"
        )
    if max_chars < 400:
        cutoff = result.rfind("\n", 0, max_chars)
        if cutoff < max_chars // 2:
            cutoff = max_chars
        return (
            result[:cutoff]
            + "\n\n[...output truncated at "
            + str(max_chars)
            + " chars. Use read_file to retrieve full content if needed.]"
        )
    marker = (
        f"\n\n[...output truncated at {max_chars} chars (middle omitted). "
        "Use read_file to retrieve full content if needed.]\n\n"
    )
    keep = max(200, max_chars - len(marker))
    head_budget = int(keep * 0.65)
    tail_budget = keep - head_budget
    head_cut = result.rfind("\n", 0, head_budget)
    if head_cut < head_budget // 2:
        head_cut = head_budget
    tail_start = len(result) - tail_budget
    tail_nl = result.find("\n", tail_start)
    if tail_nl != -1 and (tail_nl - tail_start) < tail_budget // 2:
        tail_start = tail_nl + 1
    return result[:head_cut] + marker + result[tail_start:]


# CONTEXT-COMPACTION (2026-09-04): successfully executed huge
# write/edit tool calls carry their full content (~20-30k chars) as
# function.arguments in the history. This message was never part of a
# sent prompt (it is the completion of the last round), so it is
# compacted to a small, meaningful stub right after success — the
# context stays small and the llama.cpp prefix cache is NOT invalidated.
_WRITE_ARG_COMPACT_MIN = 12000
# Shared write-tool / write-status inventories (reused by core/duo_runner.py).
WRITE_TOOLS: frozenset[str] = frozenset({
    "write_file", "write_file_append", "edit_file",
    "patch_file", "replace_lines", "apply_patch",
    "edit_ast", "lsp_format",
})
_NON_APPEND_WRITE_TOOLS: frozenset[str] = WRITE_TOOLS - {"write_file_append"}
_EDIT_TOOLS: frozenset[str] = frozenset({
    "edit_file", "patch_file", "replace_lines", "apply_patch", "edit_ast",
})
WRITE_STATUSES: frozenset[str] = frozenset({
    "created", "rewrote", "edited", "patched", "write", "append",
})

_WRITE_ARG_COMPACT_NAMES = set(WRITE_TOOLS - {"apply_patch"})

# STUB-ECHO-GUARD (2026-09-09): the ARG-COMPACT stub below is compacted into
# the conversation history after a successful large write. Small models
# occasionally copy that stub verbatim out of their own history and "write"
# it back into the file (observed live with spark-x2.5:4b). Any write/edit
# whose arguments contain this marker is rejected before execution.
_WRITE_STUB_MARK = "content not in context anymore"
_STUB_EXTRA_MARKS: tuple[str, ...] = (
    "[applied write:",
    "[applied edit:",
    "this content never reached the file",
    "attempt failed/cut at the output limit",
)


def _looks_like_stub(_raw_s: str) -> bool:
    """Return True if serialized write/edit arguments echo an internal compaction stub."""
    if not _raw_s:
        return False
    _low = _raw_s.lower()
    if _WRITE_STUB_MARK in _low or _APPLIED_DIFF_MARK in _raw_s.lower():
        return True
    return any(_m in _low for _m in _STUB_EXTRA_MARKS)


def _extract_run_bash_cmd_at(dtool_msgs: list, msg_idx: int, tc_id: str) -> str:
    """Look back from a run_bash tool result at `msg_idx` to recover its `cmd` arg."""
    for prev in reversed(dtool_msgs[:msg_idx]):
        if prev.get("role") == "assistant" and prev.get("tool_calls"):
            matched_tc = None
            first_rb = None
            for tc in prev["tool_calls"]:
                if tc.get("function", {}).get("name") == "run_bash":
                    if first_rb is None:
                        first_rb = tc
                    if tc_id and tc.get("id") == tc_id:
                        matched_tc = tc
                        break
            pick = matched_tc or first_rb
            if pick is not None:
                try:
                    raw_a = pick.get("function", {}).get("arguments")
                    if isinstance(raw_a, dict):
                        return str(raw_a.get("cmd") or "")
                    return str(json.loads(raw_a or "{}").get("cmd") or "")
                except (json.JSONDecodeError, TypeError, ValueError, KeyError):
                    return ""
            return ""
    return ""


_RUN_BASH_TEST_CMD_RE = re.compile(
    r"\b(pytest|python\s+-m\s+pytest|npm\s+(run\s+)?test|vitest|jest|cargo\s+test|go\s+test|mvn\s+test|dotnet\s+test)\b",
    re.IGNORECASE,
)
_RUN_BASH_PYTEST_FILE_RE = re.compile(r"\bpython3?\s+\S*test\S*\.py\b")
_VERIFY_PASS_SIGNAL_RE = re.compile(
    r"(?i)(\bpassed\b|\bsuccess\b|successful|\u2713|\u2705"
    r"|\bbuilt\b|compiled|0 failed|0 errors|no (errors|vulnerabilities))"
)
_EXIT_CODE_RE = re.compile(r"\[exit code:\s*(\d+)\]")


def _scan_auto_test_preflight(dtool_msgs: list) -> tuple[int, int, int, int]:
    """Single-pass scan over `dtool_msgs` for task_complete auto-test gating.

    Returns (last_non_append_idx, last_append_idx, last_ok_write_idx, last_real_test_idx).
    """
    te_write_idx = -1
    te_append_idx = -1
    last_write_idx_at = -1
    last_test_idx_at = -1
    for idx, msg in enumerate(dtool_msgs):
        if msg.get("role") != "tool":
            continue
        tname = msg.get("name", "")
        content = str(msg.get("content") or "")
        if tname in _NON_APPEND_WRITE_TOOLS:
            te_write_idx = idx
        elif tname == "write_file_append":
            te_append_idx = idx
        if tname in WRITE_TOOLS and not _tool_call_failed(content, tname):
            last_write_idx_at = idx
        elif tname == "run_tests" and not content.startswith("[AUTO-TEST]"):
            last_test_idx_at = idx
        elif tname == "run_bash":
            cmd = _extract_run_bash_cmd_at(dtool_msgs, idx, str(msg.get("tool_call_id") or ""))
            if _RUN_BASH_TEST_CMD_RE.search(cmd) or _RUN_BASH_PYTEST_FILE_RE.search(cmd):
                last_test_idx_at = idx
    return te_write_idx, te_append_idx, last_write_idx_at, last_test_idx_at


def _scan_verify_history(dtool_msgs: list) -> tuple[int, int, bool, bool, bool, bool, int]:
    """Scan `dtool_msgs` for task_complete edit/bash verification ordering."""
    last_edit_idx = -1
    last_bash_idx = -1
    last_bash_failed = False
    last_bash_verified = False
    last_bash_timed_out = False
    any_verified_exec = False
    last_append_idx = -1
    for idx, m in enumerate(dtool_msgs):
        if m.get("role") != "tool":
            continue
        tname = m.get("name", "")
        content = str(m.get("content") or "")
        if tname in WRITE_TOOLS and not _tool_call_failed(content, tname):
            last_edit_idx = idx
            any_verified_exec = False
        if tname == "write_file_append" and not _tool_call_failed(content, tname):
            last_append_idx = idx
        elif tname == "run_bash":
            last_bash_idx = idx
            is_timeout = _tool_error_has_code(content, "RUN_BASH_TIMEOUT", "run_bash")
            if _run_bash_failed(content) or _tool_call_failed(content, "run_bash"):
                last_bash_failed = True
                last_bash_verified = False
                last_bash_timed_out = is_timeout
            else:
                last_bash_failed = False
                last_bash_timed_out = False
                last_bash_verified = bool(
                    _run_bash_confirmed_exit_zero(content)
                    and _VERIFY_PASS_SIGNAL_RE.search(content)
                )
                if last_bash_verified:
                    any_verified_exec = True
        elif tname == "run_python":
            last_bash_idx = idx
            last_bash_timed_out = False
            ec_matches = _EXIT_CODE_RE.findall(content)
            if (ec_matches and int(ec_matches[-1]) != 0) or _tool_call_failed(content, "run_python"):
                last_bash_failed = True
                last_bash_verified = False
            else:
                last_bash_failed = False
                last_bash_verified = bool(
                    (ec_matches and int(ec_matches[-1]) == 0 and _VERIFY_PASS_SIGNAL_RE.search(content))
                    or content.lstrip().startswith("[run_python: executed successfully")
                )
                if last_bash_verified:
                    any_verified_exec = True
        elif tname == "run_tests":
            last_bash_idx = idx
            last_bash_timed_out = False
            last_bash_failed = (
                "[TEST-RESULT] ✅" not in content
                and "[TEST-RESULT] ⚠️" not in content
                and "⏭" not in content
            )
            last_bash_verified = not last_bash_failed
            if last_bash_verified:
                any_verified_exec = True
    return (
        last_edit_idx, last_bash_idx, last_bash_failed,
        last_bash_verified, last_bash_timed_out, any_verified_exec, last_append_idx,
    )


def _args_str_len(raw_args) -> int:
    if isinstance(raw_args, str):
        return len(raw_args)
    try:
        return len(json.dumps(raw_args or {}, ensure_ascii=False))
    except Exception:
        return 0


def _compact_round_write_args(messages, assistant_idx, call, dname, raw_args, dargs, failed: bool = False) -> int:
    """Compacts the arguments of a large write call (success OR failure).

    Shrinks ONLY the assistant entry of this round (never sent as a prompt
    -> cache-friendly). The stub keeps path + a short reference
    (arg chars + sha1 prefix) so undo/diff/reference checks work without
    the full content. Returns the number of compacted entries.

    FAILED-COMPACTION (2026-09-15): a failed/cut write attempt previously
    kept its full 20k+-char args in history forever (the partial-compression
    raw tail protects recent messages) — live: 3 x 22k-char write_file
    finish=length attempts kept the tail huge and compression shrank only
    ~18%. Failed giants now compact with an explicit FAILED stub.
    """
    if not (dname in _WRITE_ARG_COMPACT_NAMES and messages and 0 <= int(assistant_idx) < len(messages)):
        return 0
    _alen = _args_str_len(raw_args)
    if _alen < _WRITE_ARG_COMPACT_MIN:
        return 0
    _msg = messages[int(assistant_idx)]
    _tcs = _msg.get("tool_calls") or []
    if not _tcs:
        return 0
    try:
        _raw_s = raw_args if isinstance(raw_args, str) else json.dumps(raw_args or {}, ensure_ascii=False)
        _dig = hashlib.md5(_raw_s.encode("utf-8", "ignore")).hexdigest()[:8]
    except Exception:
        _dig = "?"
    _path = str((dargs or {}).get("path", "") or "")
    if failed:
        _stub_text = (f"[{dname} attempt FAILED/cut at the output limit ({_alen} arg chars, sha {_dig}) - "
                      "this content never reached the file. Do NOT assume file state from it - "
                      "read_file the path before any further write/edit.]")
    else:
        _stub_text = (f"[executed {dname}: {_alen} arg chars written completely to disk (sha {_dig}) - "
                      "content NOT in context anymore - no need to re-read to verify; "
                      "call read_file only if you need to edit this path later]")
    _stub = json.dumps({
        "path": _path,
        "content": _stub_text,
    }, ensure_ascii=False)
    _cid = (call or {}).get("id")
    for _tc in _tcs:
        if _cid and _tc.get("id") == _cid:
            _fn = _tc.setdefault("function", {})
            if not isinstance(_fn, dict):
                _fn = {}
                _tc["function"] = _fn
            _fn["arguments"] = _stub
            return 1
    return 0


# ═══ STALE-EDIT-COMPACT (G#3 lever, 2026-11-11) ══════════════════════════
# Old edit payloads (edit_file/patch_file old_text/new_text, write_file
# content, apply_patch diff text) accumulate in the conversation as text
# blobs even though every later round only needs the FILES on disk. The G
# backlog measures -15..25% net prompt growth in long runs from compacting
# them to `[applied diff: path (+X/-Y)]` stubs.
#
# Safe trigger (deterministic, no n_ctx dependency): after a SUCCESSFUL
# write/edit, if >= _STALE_COMPACT_TRIGGER_CHARS of stale payload mass has
# accumulated, compact it. Short runs never pay the one-time prefix-cache
# rebuild; long runs reclaim the mass repeatedly. Further bounds:
#   - the _STALE_COMPACT_KEEP_ASSISTANTS most recent assistant messages with
#     tool_calls are NEVER touched (the model still works with those diffs);
#   - payloads below _STALE_COMPACT_MIN_CHARS stay (churn >> gain);
#   - at most _STALE_COMPACT_MAX_CALLS per pass;
#   - idempotent: stubbed calls carry _APPLIED_DIFF_MARK and are skipped.
_APPLIED_DIFF_MARK = "applied diff:"
_STALE_COMPACT_MIN_CHARS = 1200
_STALE_COMPACT_TRIGGER_CHARS = 12000
_STALE_COMPACT_KEEP_ASSISTANTS = 2
_STALE_COMPACT_MAX_CALLS = 12

_STALE_COMPACT_TRIGGER_NAMES = set(WRITE_TOOLS)


def _edit_stub_text(dname: str, args: dict) -> str | None:
    """The `[applied diff: path (+X/-Y lines)]` stub for one old call.

    Line accounting mirrors the tools' own result lines (patch_file
    convention: a non-empty text counts count('\\\\n')+1 lines). write_file
    carries no old content, so it reports only the added side. Returns None
    when the args shape is not recognizable (leave those untouched)."""
    path = str(args.get("path", "") or "")
    try:
        if dname == "edit_file":
            entries = args.get("edits")
            if isinstance(entries, list) and entries:
                added = removed = 0
                for e in entries:
                    if not isinstance(e, dict):
                        return None
                    o = str(e.get("old_text", "") or "")
                    nw = str(e.get("new_text", "") or "")
                    removed += o.count("\n") + 1 if o else 0
                    added += nw.count("\n") + 1 if nw else 0
            else:
                if "old_text" not in args or "new_text" not in args:
                    return None
                o = str(args.get("old_text") or "")
                nw = str(args.get("new_text") or "")
                removed = o.count("\n") + 1 if o else 0
                added = nw.count("\n") + 1 if nw else 0
            return f"[applied diff: {path} (+{added}/-{removed} lines)]"
        if dname == "patch_file":
            if "old_str" not in args or "new_str" not in args:
                return None
            o = str(args.get("old_str") or "")
            nw = str(args.get("new_str") or "")
            removed = o.count("\n") + 1 if o else 0
            added = nw.count("\n") + 1 if nw else 0
            return f"[applied diff: {path} (+{added}/-{removed} lines)]"
        if dname in ("write_file", "write_file_append"):
            c = str(args.get("content", "") or "")
            added = c.count("\n") + 1 if c.strip() else 0
            return f"[applied write: {path} (+{added} lines)]"
        if dname == "replace_lines":
            return f"[applied edit: {path}]"
        if dname == "apply_patch":
            patch = str(args.get("patch", "") or args.get("diff", "") or "")
            from tools.patch_diff import PatchError as _PE, parse_unified_diff as _parse_ud
            try:
                fps = _parse_ud(patch)
                added = sum(fp.added() for fp in fps)
                removed = sum(fp.removed() for fp in fps)
                nfiles = len(fps)
            except _PE:
                added = sum(1 for ln in patch.splitlines()
                            if ln.startswith("+") and not ln.startswith("+++"))
                removed = sum(1 for ln in patch.splitlines()
                              if ln.startswith("-") and not ln.startswith("---"))
                nfiles = sum(1 for ln in patch.splitlines() if ln.startswith("--- ")) or 1
            return (f"[applied diff: {nfiles} file section(s) "
                    f"(+{added}/-{removed} lines)]")
    except (TypeError, ValueError, AttributeError):
        return None
    return None


def _compact_stale_edit_payloads(
    messages: list,
    current_assistant_idx: int,
    *,
    cache_horizon: int = 0,
) -> int:
    """Compact OLD write/edit payloads below the keep window to stubs.

    Only assistant messages BEFORE ``current_assistant_idx`` and AT OR AFTER
    ``cache_horizon`` are eligible (mutating below ``cache_horizon`` would
    invalidate the KV prefix cache, while the current round's message is
    _compact_round_write_args' business).
    Returns the number of chars reclaimed; 0 = trigger not reached."""
    if not messages or current_assistant_idx <= 0:
        return 0
    # collect candidates: (index, tc, name, args, raw_len)
    candidates: list[dict] = []
    assistants_seen = 0
    for idx in range(current_assistant_idx - 1, -1, -1):
        if idx < cache_horizon:
            break
        msg = messages[idx]
        tcs = msg.get("tool_calls") if isinstance(msg, dict) else None
        if not tcs:
            continue
        assistants_seen += 1
        if assistants_seen <= _STALE_COMPACT_KEEP_ASSISTANTS:
            continue  # keep window: the most recent rounds stay intact
        for tc in tcs:
            fn = tc.get("function") if isinstance(tc, dict) else None
            if not isinstance(fn, dict):
                continue
            name = str(fn.get("name", "") or "")
            if name not in WRITE_TOOLS:
                continue
            raw = fn.get("arguments", {})
            raw_s = raw if isinstance(raw, str) else json.dumps(
                raw or {}, ensure_ascii=False)
            if len(raw_s) < _STALE_COMPACT_MIN_CHARS:
                continue
            if _looks_like_stub(raw_s):
                continue  # already compacted
            args = raw if isinstance(raw, dict) else None
            if args is None:
                try:
                    args = json.loads(raw_s)
                except (TypeError, ValueError):
                    continue
                if not isinstance(args, dict):
                    continue
            stub_text = _edit_stub_text(name, args)
            if not stub_text:
                continue
            candidates.append({
                "idx": idx, "tc": tc, "fn": fn, "name": name,
                "path": str(args.get("path", "") or ""),
                "raw_s": raw_s, "stub_text": stub_text,
            })
    total = sum(len(c["raw_s"]) for c in candidates)
    if total < _STALE_COMPACT_TRIGGER_CHARS:
        return 0
    saved = 0
    for c in candidates[:_STALE_COMPACT_MAX_CALLS]:
        if c["name"] == "apply_patch":
            stub = json.dumps({"patch": c["stub_text"]}, ensure_ascii=False)
        else:
            stub = json.dumps({"path": c["path"], "content": c["stub_text"]},
                              ensure_ascii=False)
        c["fn"]["arguments"] = stub
        saved += len(c["raw_s"]) - len(stub)
    return saved


def _pair_unexecuted_tool_calls(
    dtool_msgs: list[dict], tool_calls: list[dict], start_idx: int, reason: str,
) -> None:
    """Emit paired role='tool' responses for skipped trailing tool calls."""
    for _rem_tc in tool_calls[start_idx:]:
        _rem_name = (_rem_tc.get("function") or {}).get("name", "?")
        dtool_msgs.append({
            "role": "tool",
            "tool_call_id": _rem_tc.get("id", _rem_name),
            "name": _rem_name,
            "content": reason,
        })


# ═══════════════════════════════════════════════════════════════════════════
#  Main entry point
# ═══════════════════════════════════════════════════════════════════════════

async def execute_tool_round(
    *,
    tool_calls: list[dict],
    dtool_msgs: list[dict],
    round_state: DuoRoundState,
    hooks: ToolExecHooks,
    trs: ToolRoundState,          # round-level mutable state (17 slots bundled)
    # ── immutable config ──
    tool_mode: str,
    duo_ws: bool,
    workspace_lock: str,
    exec_model: str,
    auto_test_before_complete: bool = False,
    exec_has_thinking: bool,
    tool_think_auto_mode: str,
    run_id_global: str,
    chat_id: str,
    subtask_index: int,
    _MAX_FOCUS_PATHS: int = 5,
    include_git: bool | None = None) -> ToolExecResult:
    """Execute all tool calls for one round. Mutates dtool_msgs, round_state,
    and the passed-in mutable structures in-place. Returns structured result."""
    from tools.handlers.view_image import (
        _pending_view_images,
        drain_viewed_images,
        reset_pending_view_images,
    )
    _vi_tok = reset_pending_view_images()
    try:
        # A7 (audit 2026-11-03): the read-only prefetch (can include run_tests for
        # up to 90 s) used to fire before the deadline/abort checks, so an already
        # stopped or aborted round still ran tests whose results were discarded.
        _pre_results: dict[int, str] = {}
        # P2 (deep audit 2026-11-03): an unset deadline is 0.0 - do not treat that
        # as "already over"; only a real deadline can block the prefetch.
        _deadline_ok = (not trs.duo_deadline_at
                        or time.monotonic() < trs.duo_deadline_at)
        if _deadline_ok and not hooks.is_aborted(chat_id):
            _pre_results = await _prefetch_readonly_tools(
                tool_calls, exec_model, workspace_lock, tool_mode, duo_ws,
                include_git=include_git)
        else:
            _logger.info("[PREFETCH] skipped: round already over deadline or aborted")
        res = await _execute_tool_round_impl(
            tool_calls=tool_calls,
            dtool_msgs=dtool_msgs,
            round_state=round_state,
            hooks=hooks,
            trs=trs,
            tool_mode=tool_mode,
            duo_ws=duo_ws,
            workspace_lock=workspace_lock,
            exec_model=exec_model,
            auto_test_before_complete=auto_test_before_complete,
            exec_has_thinking=exec_has_thinking,
            tool_think_auto_mode=tool_think_auto_mode,
            run_id_global=run_id_global,
            chat_id=chat_id,
            subtask_index=subtask_index,
            _MAX_FOCUS_PATHS=_MAX_FOCUS_PATHS,
            include_git=include_git,
            pre_results=_pre_results,
        )
        res.viewed_images = drain_viewed_images()
        return res
    finally:
        _pending_view_images.reset(_vi_tok)


async def _execute_tool_round_impl(
    *,
    tool_calls: list[dict],
    dtool_msgs: list[dict],
    round_state: DuoRoundState,
    hooks: ToolExecHooks,
    trs: ToolRoundState,          # round-level mutable state (17 slots bundled)
    # ── immutable config ──
    tool_mode: str,
    duo_ws: bool,
    workspace_lock: str,
    exec_model: str,
    auto_test_before_complete: bool = False,
    exec_has_thinking: bool,
    tool_think_auto_mode: str,
    run_id_global: str,
    chat_id: str,
    subtask_index: int,
    _MAX_FOCUS_PATHS: int = 5,
    include_git: bool | None = None,
    pre_results: dict[int, str] | None = None) -> ToolExecResult:
    """Internal implementation of execute_tool_round wrapped by view_image queue."""

    if trs.task_complete_blocked_count is None:
        trs.task_complete_blocked_count = [0]

    # PERF-TELEMETRY (2026-10-14, phase 0): per-round measurement basis for
    # the tool-pipeline audit — tool-result chars before/after the 8k cap,
    # user-role injection chars added this round, re-read count. One
    # phase="tools" JSONL row at the end of the round joins the loop's
    # phase="coder" row.
    _perf_t0 = time.monotonic()
    _perf_user_before = sum(
        len(str(m.get("content", "") or ""))
        for m in dtool_msgs if m.get("role") == "user")
    _perf = {"tool_chars_raw": 0, "tool_chars_capped": 0, "reread_count": 0}

    result = ToolExecResult(
        verify_mutation_serial=trs.verify_mutation_serial,
        verify_last_ok_serial=trs.verify_last_ok_serial,
        last_run_bash_failure=trs.last_run_bash_failure,
        changed_since_failure=trs.changed_since_failure,
        last_learned_insight_sig=trs.last_learned_insight_sig)
    _dname = _dresult = ""
    # LADDER-PERSIST (2026-09-09): ladder counters live in trs across rounds.
    _round_noop_hints: list[str] = []  # NO-OP hint (2026-09-07): appended as user msg at end of round
    if trs.total_tool_errors is None:
        trs.total_tool_errors = [0]
    _total_tool_errors = trs.total_tool_errors
    _ws_root = Path(workspace_lock) if workspace_lock else Path(os.environ.get("HIVEMIND_WORKSPACE", "."))
    _is_git_repo = (_ws_root / ".git").exists()

    # ERROR-CAP (2026-09-18): configurable (duo_max_tool_errors, default 12).
    # With ERROR-CAP-DECAY (successful non-write calls -1, writes reset) this
    # only stops genuinely no-progress runs.
    _err_cap = 12
    try:
        from core.state import settings as _cap_settings
        _err_cap = max(4, int(_cap_settings.get("duo_max_tool_errors", 12)))
    except (ImportError, AttributeError, TypeError, ValueError):
        pass

    # CONTEXT-COMPACTION: this round's assistant message (last one with tool_calls)
    # - never sent as a prompt, so safe to compact right after success.
    _assistant_idx = -1
    for _ai in range(len(dtool_msgs) - 1, -1, -1):
        if dtool_msgs[_ai].get("role") == "assistant" and dtool_msgs[_ai].get("tool_calls"):
            _assistant_idx = _ai
            break

    _pre_results: dict[int, str] = pre_results if pre_results is not None else {}

    for _i, _dtc_call in enumerate(tool_calls):
        # P3 (audit 2026-11-03): same truthiness guard as the prefetch above —
        # an unset 0.0 deadline is not "already over".
        if trs.duo_deadline_at and time.monotonic() >= trs.duo_deadline_at:
            _dl_name = _dtc_call.get("function", {}).get("name", "?")
            result.duo_timed_out = True
            _logger.warning("[EXEC-LD-RAW] loop_detected gesetzt (tool=%s)", _dl_name)
            result.loop_detected = True
            _logger.warning("[EXEC-LOOP-DIAG] loop_detected via deadline (tool=%s)",
                            _dl_name)
            _pair_unexecuted_tool_calls(
                dtool_msgs, tool_calls, _i,
                _SYS_PREFIX + "[TIMEOUT] Tool round exceeded deadline — tool call was NOT executed and must be retried.",
            )
            _remaining = [_tc.get("function", {}).get("name", "?") for _tc in tool_calls[_i + 1:]]
            if _remaining:
                _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                    f"[TIMEOUT] Tool round exceeded deadline. "
                    f"These tool calls were NOT executed and must be retried: "
                    f"{', '.join(_remaining)}."
                ))
            break

        _dfn = _dtc_call.get("function", {})
        _dname = _dfn.get("name", "")
        _raw_args = _dfn.get("arguments", {})
        # ARGS-ONCE (2026-09-09): one serialized form reused by stub check,
        # compaction size and loop sig (was 4x json.dumps/str per big write).
        _raw_s = _raw_args if isinstance(_raw_args, str) else json.dumps(_raw_args or {}, ensure_ascii=False)
        _dargs = _parse_tool_args(_raw_args)
        _dresult = ""
        _round_batch_read_info = None
        _args_parse_failed = (
            isinstance(_raw_args, str)
            and _raw_args.strip() not in ("", "{}", "null")
            and not _dargs
        )

        if _args_parse_failed:
            dtool_msgs.append({
                "role": "tool",
                "content": _tool_error_response(
                    "INVALID_JSON",
                    "Tool arguments are not valid JSON. Return a valid JSON object for this tool call.",
                    tool=_dname, mode=tool_mode ),
                "tool_call_id": _dtc_call.get("id", _dname),
                "name": _dname,
            })
            continue

        if (_dname == "read_file"
                and isinstance(_dargs, dict)
                and not str(_dargs.get("path") or "").strip()
                and isinstance(_dargs.get("paths"), list)):
            _first_bp = next((str(x).strip() for x in (_dargs.get("paths") or []) if str(x or "").strip()), "")
            if _first_bp:
                _dargs = {**_dargs, "path": _first_bp}

        _focus_path = _track_focus_path(_dargs, _dname, trs.tool_ctx_lru, trs.recent_focus_paths, _MAX_FOCUS_PATHS)

        if _dname in WRITE_TOOLS and _looks_like_stub(_raw_s):
            _logger.warning("[STUB-ECHO] %s blocked: compaction stub found in write args (path=%s)",
                            _dname, str((_dargs or {}).get("path", "?")) or "?")
            dtool_msgs.append({
                "role": "tool",
                "content": _tool_error_response(
                    "STUB_ECHO_BLOCKED",
                    "Blocked: these arguments contain the internal compaction stub, not real file content. "
                    "Call read_file on the path to load the current content, then write the real content.",
                    tool=_dname, mode=tool_mode ),
                "tool_call_id": _dtc_call.get("id", _dname),
                "name": _dname,
            })
            continue

        if not _dargs and _dname in (WRITE_TOOLS | {"read_file", "view_image"}):
            dtool_msgs.append({
                "role": "tool",
                "content": _tool_error_response(
                    "INVALID_ARGUMENT",
                    "No arguments received. Call read_file first and retry with complete arguments.",
                    tool=_dname, mode=tool_mode ),
                "tool_call_id": _dtc_call.get("id", _dname),
                "name": _dname,
            })
            continue

        await hooks.emit(_make_tool_call_event(_dname, _dargs))

        _dargs_with_model = {**_dargs, "__model__": exec_model}

        # ── ask_user ──
        # ASK-USER-TOOL-GUARD (2026-09-02): only announce/pause for a genuine
        # ask_user tool call. Previously S6 ran for EVERY tool in the round when
        # the gate was "open", so write_file/read_file/edit_file rounds emitted a
        # spurious "Your input is needed" while the run never paused (the pausing
        # handler in tools/runner.py is only reached via the ask_user dispatch).
        if _dname == "ask_user":
            await _handle_ask_user(_dname, _dargs, hooks, exec_model, trs.cached_coder_port, run_id_global)
        if _dname == "send_file" and not trs.allow_send_file:
            _dresult = _tool_error_response(
                "SEND_FILE_UNAVAILABLE",
                "send_file is only available in runs started from the "
                "Telegram chat.",
                tool=_dname, mode=tool_mode)
        elif _dname == "view_image" and not trs.allow_view_image:
            _dresult = _tool_error_response(
                "VIEW_IMAGE_UNAVAILABLE",
                "view_image is only available when vision/mmproj is active for the coder.",
                tool=_dname, mode=tool_mode)
        else:
            _static_only_tests = False
            if _dname == "run_tests" and (trs.file_changes or trs.run_written_files):
                try:
                    from core.duo.preflight import (
                        needs_test_verification as _needs_tests_te)
                    _rt_paths = (list(trs.file_changes or {})
                                 + list(trs.run_written_files or []))
                    _static_only_tests = not _needs_tests_te(_rt_paths)
                except (ImportError, AttributeError, TypeError):
                    _static_only_tests = False
            _norm_bash_cmd = ""
            _dup_timeout_hit = False
            if _dname == "run_bash":
                _norm_bash_cmd = " ".join(str((_dargs or {}).get("cmd") or "").split())
                if _norm_bash_cmd:
                    _to_key = f"RUN_BASH_TIMEOUT_CMD:{_norm_bash_cmd}"
                    if trs.tool_error_retries.get(_to_key) == int(result.verify_mutation_serial):
                        _dup_timeout_hit = True
            if _static_only_tests:
                _logger.info(
                    "[AUTO-TEST] run_tests skipped: only static assets changed")
                _dresult = ("[TEST-RESULT] ⏭ No testable code changed "
                            "(static assets only) - test run skipped. Do not "
                            "call run_tests again in this run.")
            elif _dup_timeout_hit:
                _logger.warning(
                    "[RUN-BASH-TIMEOUT-GUARD] instant reject of repeat timed-out cmd: %s",
                    _norm_bash_cmd[:120])
                _dresult = _tool_error_response(
                    "RUN_BASH_TIMEOUT",
                    f"Blocked duplicate run_bash call: `{_norm_bash_cmd[:160]}` already timed out "
                    "and no files have changed since. Do NOT re-run a blocking GUI/game main loop "
                    "or server in run_bash — use start_background for servers, run a non-blocking "
                    "smoke test via run_python, or finish with task_complete.",
                    tool="run_bash", mode=tool_mode)
            else:
                if _dname == "read_file":
                    try:
                        from tools.handlers.file_ops import reset_last_batch_read_info as _reset_bri
                        _reset_bri()
                    except ImportError:
                        pass
                _dresult = await _execute_one_tool(
                    _dname, _dargs, _dargs_with_model, _i, _pre_results,
                    trs.duo_seen_web_queries, workspace_lock, tool_mode, duo_ws,
                    include_git=include_git)
                if _dname == "read_file":
                    try:
                        from tools.handlers.file_ops import consume_last_batch_read_info as _consume_bri
                        _round_batch_read_info = _consume_bri()
                    except ImportError:
                        _round_batch_read_info = None
                else:
                    _round_batch_read_info = None
                if (_dname == "run_bash" and _norm_bash_cmd
                        and _tool_error_has_code(_dresult, "RUN_BASH_TIMEOUT", "run_bash")):
                    trs.tool_error_retries[f"RUN_BASH_TIMEOUT_CMD:{_norm_bash_cmd}"] = int(
                        result.verify_mutation_serial)
        # SEND-FILE (2026-11-04): validate now, deliver LATER. The model's
        # path is queued on the run result; the runner emits the actual
        # send_file event only after the final verification has passed, as
        # the last action before `done`.
        if (_dname == "send_file"
                and str(_dresult).startswith("[FILE_QUEUED]")):
            _sf_path = str((_dargs or {}).get("path") or "")
            if _sf_path and _sf_path not in result.send_files:
                result.send_files.append(_sf_path)
            result.extra_user_msg = (
                "[SYSTEM] The file is queued for delivery after final "
                "verification. Do not call web_search or any other tool now "
                "— call task_complete with the result summary."
            )
        # HARNESS-STATS (2026-10-17): count invalid arguments per model. Pure
        # measurement - no behaviour depends on it (no model-dependent cap).
        try:
            from core.harness_stats import note as _hs_note
            from tools.errors import tool_error_has_code as _hs_has
            if _hs_has(_dresult, "INVALID_ARGUMENT"):
                _hs_note(exec_model, "invalid_args", detail=str(_dname))
        except (ImportError, AttributeError, TypeError):
            pass
        # WEBSEARCH-SOFT-STOP (2026-10-17): the budget wall must not kill the run.
        # Live finding: two exhausted calls set loop_detected and the run ended
        # after 24 rounds with ZERO files written - the model had been told to
        # stop and had nothing else queued. Now the first exhaustion turns
        # web_search OFF for the rest of the run (cheap "disabled" result, no
        # budget math, no search), and only a model that keeps calling the
        # disabled tool four more times - ignoring two explicit warnings - ends
        # the run as loop_detected.
        if "WEBSEARCH_BUDGET_EXHAUSTED" in str(_dresult):
            _was_disabled = trs.ws_disabled[0]
            trs.ws_budget_streak[0] += 1
            trs.ws_disabled[0] = True
            if _was_disabled and trs.ws_budget_streak[0] >= 5:
                # the model ignored the disabled-tool answer four times
                await hooks.emit({"type": "status",
                    "content": "⛔ web_search called again after being disabled - stopping the run."})
                result.loop_detected = True
                break
            if not _was_disabled:
                await hooks.emit({"type": "status",
                    "content": "⛔ Web search is finished for this run (budget). Continue with your task and the context you already have."})
            _dresult = ("[TOOL_DISABLED:WEBSEARCH_EXHAUSTED] web_search is disabled for "
                        "the rest of this run: the per-run budget is spent. Do not call "
                        "it again - write the code with what you have, or say which "
                        "fact is missing in task_complete.")
        elif _dname == "web_search" and trs.ws_disabled[0]:
            trs.ws_budget_streak[0] += 1
            if trs.ws_budget_streak[0] >= 5:
                await hooks.emit({"type": "status",
                    "content": "⛔ web_search called again after being disabled - stopping the run."})
                result.loop_detected = True
                break
            _dresult = ("[TOOL_DISABLED:WEBSEARCH_EXHAUSTED] web_search is disabled for "
                        "this run (budget spent, already told twice). Work without it.")
        else:
            trs.ws_budget_streak[0] = 0
        # TC-TEST-TRUTH (2026-10-14): remember what the run's own test runs
        # said, so task_complete can upgrade its "untested" default.
        if _dname == "run_tests":
            if "[TEST-RESULT] ✅" in _dresult:
                trs.last_test_outcome[0] = "green"
            elif "[TEST-RESULT] ❌" in _dresult:
                trs.last_test_outcome[0] = "red"
            elif "[TEST-RESULT] ⚠️" in _dresult:
                trs.last_test_outcome[0] = "nosuite"
        # TC-TEST-TRUTH: upgrade a missing model status with the run's own
        # test outcome BEFORE the result event reaches the UI badge.
        if _dname == "task_complete" and trs.last_test_outcome[0]:
            _dresult = _apply_test_truth_to_tc(_dresult, trs.last_test_outcome[0])
        await hooks.emit(_make_tool_result_event(_dname, _dresult))
        if "\n\n[Diff — what changed]\n" in _dresult:
            _dresult = re.sub(
                r"\n\n\[Diff — what changed\]\n```diff\n[\s\S]*?\n```",
                "", _dresult, count=1,
            )
        if _dname == "ask_user":
            # ASK-USER-GATE-FIX (2026-09-02): agent_resumed only when the run
            # actually paused (gate == "open"). In throttled/autonomous mode
            # tools/runner.py answers without pausing — no resume event.
            try:
                from tools.runner import _ask_user_gate as _ask_gate_cv2
                _ask_paused = _ask_gate_cv2.get("open") == "open"
            except Exception:
                _ask_paused = True
            if _ask_paused:
                await hooks.emit({"type": "agent_resumed"})

        # ── Until-Finished stuck detection + user abort ──
        if hooks.on_tool_result:
            _should_break = await hooks.on_tool_result(_dname, _dargs, _dresult)
            if _should_break:
                _logger.warning("[EXEC-LOOP-DIAG] loop_detected via on_tool_result hook (tool=%s)", _dname)
                result.loop_detected = True
                # HARNESS-STATS: the stuck hook fires on repeated identical calls.
                try:
                    from core.harness_stats import note as _hs_note2
                    _hs_note2(exec_model, "repeat_call", detail=str(_dname))
                except (ImportError, AttributeError, TypeError):
                    pass
                break

        if hooks.is_aborted(chat_id):
            _logger.warning("[EXEC-LOOP-DIAG] loop_detected via is_aborted chat=%s (tool=%s)", chat_id, _dname)
            result.loop_detected = True
            break

        # ── Reactive tool-thinking ──
        await _maybe_activate_reactive_think(_dname, _dresult, round_state, dtool_msgs,
                                              hooks, tool_think_auto_mode, exec_has_thinking)
        # ── run_bash: fail→fix→pass insight ──
        await _run_bash_fail_fix_pass_insight(_dname, _dargs, _dresult, result, hooks,
                                               workspace_lock, subtask_index)
        # ── Auto-retry: patch_file fallback hint ──
        _dresult = _patch_file_fallback_hint(_dname, _dargs, _dresult, trs.attempts_per_file)
        # ── READ_REQUIRED loop-break: 3 consecutive blocks → hard cap ──
        _dresult = _read_required_and_python_hints(_dname, _dargs, _dresult, trs.tool_error_retries)
        # ── Too-large content handling ──
        _is_too_large = (
            _tool_error_has_code(_dresult, "EDIT_FILE_CONTENT_TOO_LARGE", "edit_file")
            or _tool_error_has_code(_dresult, "WRITE_FILE_CONTENT_TOO_LARGE", "write_file")
            or _tool_error_has_code(_dresult, "WRITE_FILE_APPEND_CHUNK_TOO_LARGE", "write_file_append")
            or "[edit_file error: content too large" in _dresult
            or "[write_file error: content too large" in _dresult
            or "[write_file_append error: chunk too large" in _dresult
        )
        _perf["tool_chars_raw"] += len(_dresult)
        _dresult = _cap_tool_result(_dresult, tool_name=_dname)
        _perf["tool_chars_capped"] += len(_dresult)
        if _is_too_large:
            await _handle_too_large(_dname, _dargs, _dresult, _dtc_call, dtool_msgs,
                                    trs.last_too_large_path, round_state, hooks,
                                    tool_mode=tool_mode)
        else:
            _dresult, _hint_matched = _inject_tool_error_hints(
                _dname, _dargs, _dresult, _dtc_call, dtool_msgs, trs.attempts_per_file, trs.tool_error_retries,
                workspace_lock=workspace_lock)
            _is_tc_checkpoint = (
                _dname == "task_complete" and "[task_complete: CHECKPOINT" in str(_dresult)
            )
            if _hint_matched:
                pass
            elif _is_tc_checkpoint:
                trs.tc_consecutive[0] = 0
                dtool_msgs.append({"role": "tool", "content": _dresult,
                                    "tool_call_id": _dtc_call.get("id", _dname), "name": _dname})
                _logger.info("[TASK-COMPLETE-CHECKPOINT] more_work_remaining=True — keeping run open")
            elif _dname == "task_complete":
                # TC-DE-NAG (2026-09-10): a task_complete re-call WITHOUT any
                # other tool in between means the model ignored the previous
                # feedback — accept instead of nagging again (each blocked call
                # costs a full LLM round + auto-test probe).
                trs.tc_consecutive[0] += 1
                dtool_msgs.append({"role": "tool", "content": _dresult,
                                    "tool_call_id": _dtc_call.get("id", _dname), "name": _dname})

                def _accept_task_complete():
                    _pair_unexecuted_tool_calls(
                        dtool_msgs, tool_calls, _i + 1, "not executed: task_complete reached",
                    )
                    result.task_complete_called = True

                if trs.tc_consecutive[0] >= 2:
                    _logger.warning("[TC-DE-NAG] consecutive task_complete accepted (call #%d)", trs.tc_consecutive[0])
                    _accept_task_complete()
                    break
                _mutations_made = result.verify_mutation_serial > 0
                # TC-BLOCKED-MARKER (2026-09-13): the handler emits
                # "[task_complete] Build: blocked" — the old check required
                # the literal "build_status", so _tc_blocked was always False
                # and the ladder's blocked-aware acceptance never fired.
                _tc_blocked = ("build: blocked" in str(_dresult).lower())

                # ── AUTO-TEST vor task_complete (2026-08-12, B) ──────────────────
                _auto_test_skips_gate = False
                # SMOKE-NUDGE flag persists in trs (was function-local: reset every round)
                if auto_test_before_complete and _mutations_made:
                    # STATIC-ONLY (2026-11-04): a run that only wrote HTML/
                    # CSS/MD/JSON must not be forced through the workspace
                    # test suite. Unrelated pre-existing test failures used
                    # to block task_complete and send the coder into an
                    # edit/test loop.
                    _te_written = list(trs.run_written_files or [])
                    if not _te_written:
                        try:
                            from tools.runner import (
                                _files_written_in_run as _fw_ctx_te)
                            _te_written = list(_fw_ctx_te.get(None) or ())
                        except (ImportError, AttributeError, TypeError):
                            _te_written = []
                    try:
                        from core.duo.preflight import (
                            needs_test_verification as _needs_tests)
                    except (ImportError, AttributeError, TypeError):
                        _needs_tests = None
                    (
                        _te_write_idx, _te_append_idx, _last_write_idx_at, _last_test_idx_at
                    ) = _scan_auto_test_preflight(dtool_msgs)
                    if (_needs_tests is not None and _te_written
                            and not _needs_tests(_te_written)):
                        if _te_append_idx > _te_write_idx:
                            _logger.info(
                                "[AUTO-TEST] static-only but last write was an "
                                "append - deferring to the chunk-complete check")
                        else:
                            _logger.info(
                                "[AUTO-TEST] no testable code changed (%d file(s)) "
                                "- task_complete accepted without tests",
                                len(_te_written))
                            _accept_task_complete()
                            break
                    if _last_test_idx_at <= _last_write_idx_at:
                        _logger.info("[AUTO-TEST] No test run since last edit - running run_tests")
                        try:
                            _at_res = await _invoke_inline_tool(
                                _run_inline_tool,
                                "run_tests", {"timeout": 90, "__model__": exec_model},
                                workspace_lock=workspace_lock,
                                tool_mode=tool_mode, include_websearch=duo_ws,
                                include_git=include_git,
                            )
                        except Exception as _ate:
                            _at_res = _tool_error_response(
                                "RUN_TESTS_EXEC_ERROR",
                                f"{type(_ate).__name__}: {str(_ate)[:150]}",
                                tool="run_tests" )
                        # AUTO-TEST-CAP (2026-09-17): the only tool message that
                        # bypassed _cap_tool_result — large suites injected 1k+
                        # tokens. The status checks below use the original
                        # _at_res; history gets a bounded footer on task_complete.
                        _append_tool_footer(dtool_msgs, "[AUTO-TEST]" + _at_res[:1200])
                        try:
                            await hooks.emit({"type": "token",
                                "content": f"\n🧪 Auto-Test vor task_complete:\n{_at_res[:500]}\n"})
                        except Exception:
                            pass
                        if "[TEST-RESULT] ✅" in _at_res:
                            trs.last_test_outcome[0] = "green"
                            result.verify_last_ok_serial = result.verify_mutation_serial
                            _accept_task_complete()
                            _logger.info("[AUTO-TEST] Tests green - task_complete allowed through")
                            break
                        if _at_res.startswith("[TEST-RESULT] ⚠️"):
                            trs.last_test_outcome[0] = "nosuite"
                            # SMOKE-NUDGE: no test framework found — nudge ONCE
                            # to run a functional smoke check via run_bash
                            # (aligned with duo_task_complete_gate: do NOT create
                            # ad-hoc test files in a suite-less workspace).
                            if not trs.at_nosuite_nudged[0]:
                                trs.at_nosuite_nudged[0] = True
                                _logger.info("[AUTO-TEST] No test suite — nudging coder for a functional smoke check")
                                _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                                    "[NO TEST SUITE] No test framework was detected. Before completing: "
                                    "run ONE functional smoke check via run_bash that exercises your real "
                                    "entry point / changed behavior (do NOT create ad-hoc test files). "
                                    "The check MUST contain at least one real assertion or explicit output "
                                    "check — a check that cannot fail does not count as a test. "
                                    "Ensure exit code 0, then call task_complete again."
                                ))
                                _auto_test_skips_gate = True
                                continue
                            _logger.info("[AUTO-TEST] No tests in the project - task_complete allowed through (smoke check nudge already given)")
                            result.verify_last_ok_serial = result.verify_mutation_serial
                            _accept_task_complete()
                            break
                        if "[TEST-RESULT] ❌" in _at_res:
                            trs.last_test_outcome[0] = "red"
                        _gate = _task_complete_ladder(
                            trs, dtool_msgs, result, True,
                            "[AUTO-TEST BLOCKED] task_complete rejected: the test suite is NOT green "
                            "(see TEST-RESULT above). Fix the failures, then run_tests again — "
                            "task_complete is only allowed once tests pass.",
                            "[task_complete ALLOWED] Tests failed 3x — accepting task_complete "
                            "with the failing test status so the run can end.")
                        _auto_test_skips_gate = True
                        if _gate == "block":
                            continue
                        _accept_task_complete()
                        break

                # ── Ordered bash check: last run_bash must be AFTER last edit AND successful ──
                (
                    _last_edit_idx, _last_bash_idx, _last_bash_failed,
                    _last_bash_verified, _last_bash_timed_out,
                    _any_verified_exec, _last_append_idx,
                ) = _scan_verify_history(dtool_msgs)

                def _chunk_incomplete_p():


                    if _last_append_idx >= _last_edit_idx and _last_append_idx != -1:
                        _task_complete_ladder(
                            trs, dtool_msgs, result, bool(_tc_blocked),
                            "[CHUNK INCOMPLETE] The last file operation was "
                            "write_file_append — a chunk sequence may be "
                            "unfinished. Write your final chunk or confirm "
                            "completion with a different tool call before "
                            "calling task_complete.",
                            _TC_ALLOWED_MSG if _tc_blocked else None)
                        return True
                    return False

                if not _mutations_made:
                    # Signal wie "passed"/"success"/"TEST-RESULT"). Triviale exit-0-Kommandos
                    if ((_last_bash_idx != -1 and not _last_bash_failed and _last_bash_verified)
                            or (_any_verified_exec and _last_bash_timed_out)):
                        _accept_task_complete()
                        break
                    else:
                        _gate = _task_complete_ladder(
                            trs, dtool_msgs, result, bool(_tc_blocked),
                            "[task_complete BLOCKED] No file edits were made this run. "
                            "You must make at least one edit (write_file/edit_file) "
                            "or verify something with run_bash before completing. Continue.",
                            _TC_ALLOWED_MSG if _tc_blocked else None)
                        if _gate == "allow_break":
                            _accept_task_complete()
                            break

                elif (not auto_test_before_complete
                        and not (_last_bash_idx > _last_edit_idx and _last_bash_failed)):
                    if _chunk_incomplete_p():
                        pass  # blocked with message; loop continues
                    else:
                        _logger.info(
                            "[TASK-COMPLETE] accepted without final verification "
                            "(final check disabled, tool=%s)", _dname)
                        _accept_task_complete()
                        break

                elif _last_bash_idx == -1:
                    # VERIFY-WRITES (audit 2026-11-03): mutations were made
                    # but nothing was ever executed. Accepting outright left
                    # the change unverified with the approval toggle off; the
                    # sibling branches route the same case through the ladder
                    # (bounded nudge, still allows completion when exhausted).
                    if _chunk_incomplete_p():
                        pass  # blocked with message; loop continues
                    else:
                        _gate = _task_complete_ladder(
                            trs, dtool_msgs, result, bool(_tc_blocked),
                            "[VERIFY REQUIRED] Code was changed this run but "
                            "nothing was executed. Call run_tests now; if it "
                            "reports no suite, run the project's documented "
                            "check via run_bash (e.g. python selftest.py) and "
                            "ensure exit code 0. Then call task_complete.",
                            _TC_ALLOWED_MSG if _tc_blocked else None)
                        if _gate == "allow_break":
                            _accept_task_complete()
                            break
                        if _gate == "allow":
                            _logger.info("[TASK-COMPLETE] accepted without any "
                                         "verification (nudge escalated, tool=%s)", _dname)
                        # "block": feedback was injected; keep the round going.

                elif _last_bash_idx <= _last_edit_idx:
                    _gate = _task_complete_ladder(
                        trs, dtool_msgs, result, bool(_tc_blocked),
                        "[VERIFY REQUIRED] Code was changed since the last "
                        "run_bash — changes are unverified. Call run_tests now; "
                        "if it reports no suite, run the project's documented check "
                        "via run_bash (e.g. python selftest.py) and ensure exit code 0. "
                        "Then call task_complete.",
                        _TC_ALLOWED_MSG if _tc_blocked else None)
                    if _gate == "allow_break":
                        _accept_task_complete()
                        break
                    if _gate == "allow":
                        _logger.info("[TASK-COMPLETE] accepted without re-verification (verify nudge escalated, tool=%s)", _dname)

                elif _last_bash_failed:
                    _gate = _task_complete_ladder(
                        trs, dtool_msgs, result, bool(_tc_blocked),
                        "[VERIFY FAILED] The last run_bash exited with a "
                        "non-zero exit code. Fix the error and run your tests "
                        "again before calling task_complete.",
                        _TC_ALLOWED_MSG if _tc_blocked else None)
                    if _gate == "allow_break":
                        _accept_task_complete()
                        break
                    if _gate == "allow":
                        _logger.info("[TASK-COMPLETE] accepted after verify-failed nudge escalated (tool=%s)", _dname)

                else:
                    _logger.info("[TASK-COMPLETE] accepted (tool=%s)", _dname)
                    if _chunk_incomplete_p():
                        pass  # blocked with message; loop continues
                    else:
                        _accept_task_complete()
                        break
            else:
                _unknown_error_hint(_dname, _dresult, _dtc_call, dtool_msgs, trs.tool_error_retries)

        _is_verify_feedback = (
            _dname in ("run_bash", "run_python")
            and "NONZERO" in str(_dresult or "")
        )
        if _tool_call_failed(_dresult, _dname) and not _is_verify_feedback:
            _total_tool_errors[0] += 1
            # ── WEDGE-DETECT (2026-09-17) ────────────────────────────────
            # The file-specific streak beats the generic >=6 error cap:
            # checked FIRST, and the break below skips the cap. The existing
            # stuck hook (on_tool_result) already ran above — if IT declared
            # the loop, no handoff happens (generic stop keeps priority).
            # Failures still count toward the global cap (unchanged).
            # Type-checker: narrow the Optional field once via a local — the
            # getattr form above did not narrow for the type checker.
            _wedge_ws = getattr(trs, "wedge_state", None)
            if (_wedge_ws is not None
                    and _focus_path
                    and _dname in _wedge.EDIT_FAMILY_TOOLS):
                _wedge_repeat = _wedge.note_edit_failure(
                    _wedge_ws, _dname, _focus_path, _raw_s, _dresult)
                if (not result.loop_detected
                        and _wedge.detect_wedge(_wedge_ws, _focus_path, _wedge_repeat)):
                    if _dname == "run_bash":
                        _wedge.note_edit_success(_wedge_ws, _focus_path)
                        if not _recovery_saturated(dtool_msgs):
                            _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                                f"[WEDGE] run_bash '{_focus_path}' repeatedly failed — "
                                "switch strategy or inspect files directly with read_file."
                            ))
                    else:
                        result.wedge_file = _focus_path
                        _logger.warning(
                            "[WEDGE] %s wedged on %s (streak=%d) — handoff signal",
                            _dname, _focus_path,
                            _wedge.streak_of(_wedge_ws, _focus_path))
                        _pair_unexecuted_tool_calls(
                            dtool_msgs, tool_calls, _i + 1, "[skipped: round stopped early]"
                        )
                        break
            if _total_tool_errors[0] >= _err_cap:
                if not _recovery_saturated(dtool_msgs):
                    _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                        f"[SYSTEM] {_err_cap} tool calls have failed across different "
                        "error types. The current approach is fundamentally "
                        "not working. Call task_complete with a summary of "
                        "what was accomplished and what remains."
                    ))
                _logger.warning("[EXEC-LD-RAW] loop_detected gesetzt (tool=%s)", _dname)
                result.loop_detected = True
                _pair_unexecuted_tool_calls(
                    dtool_msgs, tool_calls, _i + 1, "[skipped: round stopped early]"
                )
                break

        # READ-BEFORE-EDIT (2026-09-22): register reads, and nudge ONCE per
        # path when an existing file is edited blind (no read_file this run).
        # Blind edits risk EDIT_FILE_OLD_TEXT_NOT_FOUND (live: FireWork, both
        # chat runs read_file_calls=0). Light touch: info nudge, no blocking.
        # REVIVED (2026-11-07): reads_seen/freshness_warned were missing from
        # ToolRoundState since the executor split, so this block silently
        # raised AttributeError and never fired. The runner now passes the
        # run-persistent dicts; test_execute_tool_round pins both paths.
        try:
            def _norm_seen_key(raw_p: str) -> str:
                if not raw_p:
                    return ""
                p_obj = Path(raw_p)
                if _ws_root is not None and p_obj.is_absolute():
                    try:
                        p_obj = p_obj.resolve().relative_to(_ws_root)
                    except (OSError, ValueError):
                        pass
                return os.path.normcase(os.path.normpath(str(p_obj)))

            if _dname == "read_file":
                _res_s = str(_dresult or "")
                if not _tool_call_failed(_dresult, _dname) and not _res_s.startswith("[SKIP:"):
                    _prev_seen_n = len(trs.reads_seen)
                    if _round_batch_read_info is not None:
                        _cand_rpaths = [
                            str(_req_p or _abs_p or "").strip()
                            for _req_p, _abs_p, _ in _round_batch_read_info
                            if str(_req_p or _abs_p or "").strip()
                        ]
                    else:
                        _is_batch_out = isinstance((_dargs or {}).get("paths"), list) and "=== [" in _res_s
                        if _is_batch_out:
                            _req_allow = {
                                os.path.normcase(os.path.normpath(str(x).strip()))
                                for x in ([(_dargs or {}).get("path")] + list((_dargs or {}).get("paths") or []))
                                if str(x or "").strip()
                            }
                            from utils.file import extract_read_header_paths as _extract_batch_hdrs
                            _cand_rpaths = []
                            for _hp, _ in _extract_batch_hdrs(_res_s, batch_only=True):
                                _hnorm = _norm_seen_key(_hp)
                                if _hp and (not _req_allow or _hnorm in _req_allow or any(_hnorm.endswith(os.sep + ra) for ra in _req_allow)):
                                    _cand_rpaths.append(_hp)
                        else:
                            _cand_rpaths = [str((_dargs or {}).get("path", "") or "")]
                    for _rbp in _cand_rpaths:
                        _rbn = _norm_seen_key(_rbp)
                        if not _rbn or _rbn == ".":
                            continue
                        # PERF-TELEMETRY: a read of an already-read path is a
                        # re-read (driven by truncation or compaction).
                        if _rbn in trs.reads_seen:
                            _perf["reread_count"] += 1
                        trs.reads_seen[_rbn] = True
                    _new_seen_n = len(trs.reads_seen)
                    # EXPLORE-PROGRESS LEASE: every 10 genuinely read distinct files
                    # refreshes a +240s deadline lease (capped at 5 extensions = +1200s max).
                    # Failed/missing/deferred paths are excluded above so fake paths never extend.
                    _lease_ref = getattr(trs, "explore_lease_count", None)
                    _lease_used = int(_lease_ref[0]) if isinstance(_lease_ref, list) and _lease_ref else 0
                    if (
                        trs.duo_deadline_at > 0
                        and _new_seen_n > _prev_seen_n
                        and (_new_seen_n // 10) > (_prev_seen_n // 10)
                        and _lease_used < 5
                    ):
                        _read_lease_at = time.monotonic() + 240.0
                        if _read_lease_at > trs.duo_deadline_at:
                            trs.duo_deadline_at = _read_lease_at
                            result.deadline_extended_to = _read_lease_at
                            if isinstance(_lease_ref, list) and _lease_ref:
                                _lease_ref[0] = _lease_used + 1
                            _logger.info(
                                "[EXPLORE-LEASE] %d distinct files read — deadline extended to +240s (lease %d/5)",
                                _new_seen_n, _lease_used + 1,
                            )
            elif (_dname in _EDIT_TOOLS
                    and not _tool_call_failed(_dresult, _dname)
                    and len(trs.freshness_warned) < 4):
                _fresh_paths = (
                    _extract_apply_patch_paths(_dargs, existing_only=True)
                    if _dname == "apply_patch"
                    else [str((_dargs or {}).get("path", "") or "")]
                )
                for _rbp in _fresh_paths:
                    if len(trs.freshness_warned) >= 4:
                        break
                    _rbn = _norm_seen_key(_rbp) if _rbp else ""
                    if (_rbn and _rbn not in trs.reads_seen
                            and _rbn not in trs.freshness_warned):
                        trs.freshness_warned[_rbn] = True
                        _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                            f"[FRESHNESS] You just edited {_rbp} without reading it "
                            "this run. If more edits follow, read_file it first — "
                            "your context may not match the file on disk."
                        ))
        except (OSError, ValueError, TypeError) as _rb_err:
            _logger.debug("[READ-BEFORE-EDIT] skipped: %s", _rb_err)

        # Parse errors: decrement on successful write/patch
        _note_successful_write(_dname, _dresult, result, round_state, _total_tool_errors)
        # NO-OP HINT (2026-09-07): compression-proof run-state streak for
        # ineffective edits — collected; appended to the message end only after
        # the complete round (template-safe, like [CTX-HORIZON]).
        try:
            _hint_noop = _track_edit_noop(
                _dname, _dresult,
                str(_focus_path or (_dargs or {}).get("path", "") or ""),
                round_state,
            )
            if _hint_noop:
                _round_noop_hints.append(_hint_noop)
        except Exception:
            pass

        # ── File-change tracking ──
        await _track_file_changes(_dname, _dargs, _dresult, result, trs.file_changes,
                                   dtool_msgs, hooks, _is_git_repo, _ws_root)
        # ── LRU-A: stale-read invalidation ──
        # After a successful edit/write/patch/append, any read_file output of the
        # same path already in context is stale (the file on disk changed). Evict
        # it immediately so the model neither wastes context nor trusts outdated
        # content for follow-up edits.
        if (_dname == "run_bash"
                and _run_bash_confirmed_exit_zero(_dresult)
                and not _tool_call_failed(_dresult, "run_bash")):
            for _rb_rk in ("RUN_BASH_NONZERO", "RUN_BASH_TIMEOUT", "RUN_BASH_BLOCKED"):
                trs.tool_error_retries[_rb_rk] = 0
            _wedge_ws_rb = getattr(trs, "wedge_state", None)
            if _wedge_ws_rb is not None and _focus_path:
                _wedge.note_edit_success(_wedge_ws_rb, _focus_path)

        if (
            _dname in WRITE_TOOLS
            and _focus_path
            and not _tool_call_failed(_dresult, _dname)
        ):
            # WEDGE-RESET (2026-09-17): a successful write on the path clears
            # its streak/hashes/history. A read alone must NOT reset —
            # re-read + retry of the same wrong edit IS the wedge pattern.
            # Type-checker: same Optional-narrowing as above (local, then None check).
            _wedge_ws = getattr(trs, "wedge_state", None)
            _stale_targets = (
                _extract_apply_patch_paths(_dargs, existing_only=False)
                if _dname == "apply_patch"
                else [_focus_path]
            )
            for _sp_ap in (_stale_targets or [_focus_path]):
                if _sp_ap:
                    for _ap_k in (
                        _sp_ap,
                        f"pf_not_found:{_sp_ap}",
                        f"pf_non_unique:{_sp_ap}",
                        f"ef_malformed:{_sp_ap}",
                        f"nb_{_sp_ap}",
                        f"noop:{_sp_ap}",
                    ):
                        trs.attempts_per_file.pop(_ap_k, None)
            if _wedge_ws is not None:
                for _sp_w in (_stale_targets or [_focus_path]):
                    if _sp_w:
                        _wedge.note_edit_success(_wedge_ws, _sp_w)
            try:
                from context.compression import evict_stale_reads_for_path as _evict_stale
                _evicted_stale = 0
                for _sp_e in (_stale_targets or [_focus_path]):
                    if _sp_e:
                        _evicted_stale += _evict_stale(
                            messages=dtool_msgs,
                            # ToolRoundState.tool_ctx_lru is typed `object`; the runner
                            # always passes the run's ToolContextLRU instance.
                            lru=cast("ToolContextLRU", trs.tool_ctx_lru),
                            path=_sp_e,
                            cache_horizon=trs.cache_horizon,
                            superseded=trs.superseded_paths,
                        )
                if _evicted_stale:
                    _logger.info(
                        "[LRU-STALE] %s invalidated %d stale read_file output(s) of %s",
                        _dname, _evicted_stale, _focus_path)
            except Exception as _ev_stale_err:
                _logger.debug("[LRU-STALE] invalidation failed: %s", _ev_stale_err)
            # DEADLINE-GRACE (2026-09-09): a successful mutation is progress,
            # not a stuck loop. Large completions on slow backends easily
            # outlive the run deadline mid-task (live: a 4B coder was killed
            # before its legitimate recovery read_file after 5 big write
            # rounds). Push the deadline forward instead of aborting
            # productive work; the hard tool-round cap still bounds runaways.
            _gref = trs.grace_extensions_ref
            _gcount = int(_gref[0])
            _grace_at = time.monotonic() + 300.0
            if _grace_at > trs.duo_deadline_at:
                if _gcount >= 1:
                    _logger.warning(
                        "[DEADLINE-GRACE] %s succeeded, but the one allowed "
                        "extension is spent - deadline stays", _dname)
                else:
                    _gref[0] = _gcount + 1
                    trs.duo_deadline_at = _grace_at
                    result.deadline_extended_to = _grace_at
                    _logger.info(
                        "[DEADLINE-GRACE] %s succeeded - run deadline extended by "
                        "+300s (extension %d/1)",
                        _dname, _gcount + 1)
            # CONTEXT-COMPACTION: compact this round's huge args after success
            # (never sent as a prompt -> cache-friendly, saves context).
            _saved_chars = len(_raw_s)
            if _compact_round_write_args(dtool_msgs, _assistant_idx, _dtc_call, _dname, _raw_args, _dargs):
                _logger.info(
                    "[ARG-COMPACT] %s args compacted to stub after success "
                    "(focus=%s, saved_chars=%d)",
                    _dname, _focus_path, _saved_chars)
        # FAILED-COMPACTION (2026-09-15): a cut/failed 20k+-char write attempt
        # previously kept its full args in history — the partial-compression
        # raw tail protects recent messages, so repeated failed giants kept
        # compression nearly ineffective (a few 22k write attempts shaved the
        # context by only ~10k). Stub them with an explicit FAILED marker.
        elif (
            _dname in WRITE_TOOLS
            and _focus_path
            and len(_raw_s) >= _WRITE_ARG_COMPACT_MIN
        ):
            if _compact_round_write_args(dtool_msgs, _assistant_idx, _dtc_call, _dname, _raw_args, _dargs, failed=True):
                _logger.info(
                    "[ARG-COMPACT] %s args compacted to FAILED-stub "
                    "(focus=%s, saved_chars=%d)",
                    _dname, _focus_path, len(_raw_s))
        # STALE-EDIT-COMPACT (G#3 lever, 2026-11-11): a successful edit/write
        # makes OLDER edit payloads in the history stale — the file's current
        # state is on disk and re-readable, so the old diff text only bloats
        # every future prompt. When enough stale payload mass has accumulated,
        # compact it to `[applied diff: path (+X/-Y)]` stubs (the most recent
        # rounds stay intact). Deterministic trigger, idempotent, bounded.
        if (_dname in _STALE_COMPACT_TRIGGER_NAMES
                and not _tool_call_failed(_dresult, _dname)):
            try:
                _stale_saved = _compact_stale_edit_payloads(
                    dtool_msgs,
                    _assistant_idx,
                    cache_horizon=getattr(trs, "cache_horizon", 0),
                )
                if _stale_saved:
                    _logger.info(
                        "[EDIT-COMPACT] stale edit payloads compacted "
                        "(saved_chars=%d)", _stale_saved)
            except (TypeError, ValueError, AttributeError, KeyError) as _stale_cmp_err:
                _logger.debug("[EDIT-COMPACT] failed: %s", _stale_cmp_err)
        # ── Context LRU registration ──
        _register_context_lru(dtool_msgs, trs.tool_ctx_lru, _focus_path, _dname, _dresult,
                              cache_horizon=trs.cache_horizon, superseded=trs.superseded_paths,
                              batch_read_info=_round_batch_read_info)
        # ── Same-file repeat-read loop tracker (persistent across rounds) ──
        _, _same_file_read_cnt = _track_same_file_read(
            trs,
            _dname,
            _args_parse_failed,
            _focus_path or "",
            dargs=_dargs if isinstance(_dargs, dict) else None,
            is_tool_error=_tool_call_failed(_dresult, _dname),
        )
        if _dname != "task_complete":
            trs.tc_consecutive[0] = 0

        # ── Loop detection ──
        if isinstance(_dargs, dict):
            try:
                _args_str = json.dumps(_dargs, sort_keys=True, ensure_ascii=False)
            except (TypeError, ValueError):
                _args_str = _raw_s
        else:
            _args_str = _raw_s
        _new_sig = _dname + "|" + hashlib.md5(_args_str.encode("utf-8", errors="replace")).hexdigest()
        # BACKGROUND-POLL-LOOP (2026-11-30): get_background_output carries the
        # same args+sig on every legitimate poll, so it must never enter
        # call_sigs (three polls used to abort the whole run). The poll streak
        # only produces spacing hints below.
        _is_bg_poll = _dname in BG_POLL_TOOLS
        _bg_poll_n = track_background_poll(trs.poll_state, _dname, _new_sig)
        if not _is_bg_poll and not str(_dresult or "").startswith("[SKIP:"):
            trs.call_sigs.append(_new_sig)
            trs.call_sigs[:] = trs.call_sigs[-6:]
        _last2_identical = (len(trs.call_sigs) >= 2 and len(set(trs.call_sigs[-2:])) == 1)
        _last3_identical = (len(trs.call_sigs) >= 3 and len(set(trs.call_sigs[-3:])) == 1)
        _period2_loop = (len(trs.call_sigs) >= 4 and trs.call_sigs[-4:-2] == trs.call_sigs[-2:])
        _period3_loop = (len(trs.call_sigs) >= 6 and trs.call_sigs[-6:-3] == trs.call_sigs[-3:])

        if _is_bg_poll and should_hint_background_poll(trs.poll_state, _bg_poll_n):
            _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                f"[BACKGROUND STILL RUNNING] You polled {_dname} {_bg_poll_n}x in "
                f"a row without new information. Polling costs one full model "
                f"round per call, so do useful work while the process runs, poll "
                f"less often, or call stop_background once its output is no "
                f"longer needed. Exited background processes stop on their own - "
                f"do not poll a finished handle."
            ))
            await hooks.emit({"type": "status", "content": (
                f"[background poll {_bg_poll_n}x — spacing hint injected]")})

        if _last3_identical or _period2_loop or _period3_loop:
            _loop_label = (
                "3x identical" if _last3_identical
                else ("ABAB pattern" if _period2_loop else "ABCABC pattern")
            )
            if _dname == "run_bash":
                # BASH-LOOP-REINJECT (2026-09-02): repeated run_bash calls in a
                # loop must NOT abort the run. Instead re-inject the full tool
                # list so the model can pick a different tool, then let the round
                # continue (round budget still bounds the loop).
                # PHASE-5 (2026-10-14, audit): names-only menu — the full menu
                # ran up to ~5.2k chars per bash-loop breach; the model already
                # carries the full descriptions in its tool schema.
                _menu = _render_tool_menu(
                    tool_mode, duo_ws, compact=True, include_git=include_git)
                await hooks.emit({"type": "status", "content": f"[Tool loop: {_loop_label} — re-injecting all tools]"})
                _pair_unexecuted_tool_calls(
                    dtool_msgs, tool_calls, _i + 1, "[loop-detection: skipped]"
                )
                dtool_msgs.append({"role": "user", "content": (_SYS_PREFIX +
                    f"[LOOP DETECTED] run_bash was called repeatedly with the same or "
                    f"equivalent command ({_loop_label}). The result will not change, so "
                    f"DO NOT call run_bash again with the same approach.\n"
                    f"STOP and pick a DIFFERENT tool. Your full toolset:\n{_menu}\n"
                    f"Re-read the actual files (read_file), inspect the failing test file "
                    f'directly, or call task_complete(status={{"completed": [...], "blockers": ["..."], "build_status": "blocked"}}) if you '
                    f"are genuinely stuck. Choose a non-run_bash action now."
                )})
                trs.call_sigs.clear()
                break
            if (_dname in ("edit_file", "patch_file", "replace_lines", "apply_patch", "write_file", "write_file_append")
                    and trs.edit_loop_recoveries[0] < 1):
                trs.edit_loop_recoveries[0] += 1
                trs.recovered_loop_sigs.update(trs.call_sigs[-6:])
                if _focus_path:
                    try:
                        from context.compression import _drop_read_guard_paths as _drop_rg_loop
                        _drop_rg_loop([_focus_path])
                    except (ImportError, OSError, RuntimeError, ValueError):
                        pass
                await hooks.emit({"type": "status", "content": f"[Tool loop: {_loop_label} ({_dname}) — injecting recovery hint]"})
                _pair_unexecuted_tool_calls(
                    dtool_msgs, tool_calls, _i + 1, "[loop-detection: skipped]"
                )
                dtool_msgs.append({"role": "user", "content": (_SYS_PREFIX +
                    f"[LOOP DETECTED] {_dname} was called repeatedly with identical arguments ({_loop_label}) "
                    f"without advancing the file.\n"
                    f"STOP repeating that {_dname} call. Re-read the target file with read_file "
                    f"(verify exact whitespace and content), then apply a corrected edit or rewrite "
                    f"the file cleanly with write_file. If you are genuinely stuck, call "
                    f'task_complete(status={{"completed": [...], "blockers": ["..."], "build_status": "blocked"}}).'
                )})
                trs.call_sigs.clear()
                break
            await hooks.emit({"type": "status", "content": f"[Tool loop: {_loop_label} — aborted]"})
            _append_tool_footer(dtool_msgs, "[loop-detection: aborted]")
            _pair_unexecuted_tool_calls(
                dtool_msgs, tool_calls, _i + 1, "[loop-detection: aborted]"
            )
            _logger.warning("[EXEC-LD-RAW] loop_detected gesetzt (tool=%s)", _dname)
            result.loop_detected = True
            break

        # ── Soft 2x check: read-only tools (hint only, no break) ──
        elif _last2_identical and _dname in ("search_code", "find_files", "git_status", "list_dir"):
            if not _recovery_saturated(dtool_msgs):
                _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                    f"Same {_dname} call with identical args called twice — "
                    f"the result will not change. Skip this call and try a "
                    f"different pattern, path, or tool instead."
                ))

        # ── RUN-BASH-REPEAT HINT (2026-10-16): identical failing command
        # twice with NOTHING changed in between (live: PowerShell syntax in
        # bash, exit 2, identical retry). Hint only - the 3x BASH-LOOP-
        # REINJECT above stays the hard stop. ──
        elif (_last2_identical and _dname == "run_bash"
              and result.last_run_bash_failure
              and not result.changed_since_failure):
            if not _recovery_saturated(dtool_msgs):
                _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                    "The same run_bash command just failed twice with identical args "
                    "and NO file changed since the first failure - an unchanged retry "
                    "will fail again. Change the command (the error names the shell "
                    "that ran), pick a different tool, or call "
                    'task_complete(status={"completed": [...], "blockers": ["..."], "build_status": "blocked"}).'
                ))

        # ── Same-file repeat-read loop abort (2026-11-27) ──
        # Replaces the old Read-Ladder hint: reading many DIFFERENT files (or
        # distinct line ranges of a big file) never injects a hint. Looping on
        # the SAME file/slice (including [SKIP: ... already read] repeats) with
        # no write/edit/test/bash in between aborts cleanly as loop_detected.
        elif _same_file_read_cnt >= READ_SAME_FILE_ABORT:
            await hooks.emit({
                "type": "status",
                "content": f"[Tool loop: read_file repeated {_same_file_read_cnt}x on '{_focus_path}' — aborted]",
            })
            _append_tool_footer(dtool_msgs, "[loop-detection: aborted]")
            _pair_unexecuted_tool_calls(
                dtool_msgs, tool_calls, _i + 1, "[loop-detection: aborted]"
            )
            _logger.warning(
                "[EXEC-LD-RAW] loop_detected gesetzt (tool=read_file, same_file=%s, count=%d)",
                _focus_path, _same_file_read_cnt,
            )
            result.loop_detected = True
            break

        _cur_sig = trs.call_sigs[-1] if trs.call_sigs else ""
        if (
            _dname in WRITE_TOOLS
            and _focus_path
            and not _tool_call_failed(_dresult, _dname)
            and _cur_sig
            and _cur_sig not in trs.recovered_loop_sigs
            and _cur_sig not in trs.call_sigs[:-1]
        ):
            trs.edit_loop_recoveries[0] = 0

    _warn_duplicate_write_targets(tool_calls, dtool_msgs)

    # NO-OP HINT (2026-09-07): append only after all tool results of this
    # round, so the assistant(tool_calls) -> tool-result ordering stays
    # intact.
    if _round_noop_hints:
        for _nh in _round_noop_hints:
            _append_tool_footer(dtool_msgs, _SYS_PREFIX + _nh)

    # CACHE-HORIZON (2026-09-04): superseded read_file outputs live in the
    # already-sent prefix and were NOT replaced in-place. One-time tail note
    # so the model does not trust the older (stale) content.
    if getattr(trs, "superseded_paths", None):
        _sup_clean = []
        for _sp in trs.superseded_paths:
            if _sp and _sp not in _sup_clean:
                _sup_clean.append(_sp)
        if _sup_clean:
            _append_tool_footer(dtool_msgs, _SYS_PREFIX + (
                "[CTX-HORIZON] Earlier read_file output(s) for the following path(s) "
                "are superseded by newer changes and must be ignored: "
                + ", ".join(_sup_clean[:8])
                + ". The current file state (from your most recent write/edit or the "
                "newest read_file) is authoritative. Do NOT edit based on the older copy."
            ))
        trs.superseded_paths.clear()

    # Track last tool call for plan tracker
    result.last_tool_name = _dname
    result.last_tool_result = _dresult
    result.file_changes = trs.file_changes
    result.recent_focus_paths_updated = trs.recent_focus_paths

    # PERF-TELEMETRY (2026-10-14, phase 0): one row per executed round.
    # injection_chars = user-role text added during this round (nudges,
    # hints, menus) — the audit found ~12 such injection types that the
    # universal tool-result cap does NOT cover.
    try:
        from core import telemetry as _ptel
        _perf["injection_chars"] = max(0, sum(
            len(str(m.get("content", "") or ""))
            for m in dtool_msgs if m.get("role") == "user") - _perf_user_before)
        _ptel.append_round({
            "phase": "tools",
            "model": exec_model,
            "n_tool_calls": len(tool_calls),
            "tools": ",".join(str(tc.get("function", {}).get("name", "") or "")
                              for tc in tool_calls) or None,
            "tool_chars_raw": _perf["tool_chars_raw"],
            "tool_chars_capped": _perf["tool_chars_capped"],
            "injection_chars": _perf["injection_chars"],
            "reread_count": _perf["reread_count"],
            "round_ms": int((time.monotonic() - _perf_t0) * 1000),
            "compression_id": _ptel.compression_id(),
        })
    except Exception:
        pass
    return result