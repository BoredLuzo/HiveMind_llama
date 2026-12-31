"""Tool runner and path utilities (extracted from server.py)."""
from __future__ import annotations
import asyncio
import contextlib
import contextvars as _contextvars
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path

logger = logging.getLogger("hivemind.tools")

from tools.errors import tool_error_response as _tool_error_response
from tools.definitions import _tool_names_for_mode
from tools.workspace import UI_DIFF_HEAD, get_transaction
from utils.file import fuzzy_resolve_path as _fuzzy_resolve_path, _inline_resolve_path, normalize_tool_path as _normalize_tool_path
from tools.handlers import (
    _inline_tool_read_file,
    _inline_tool_get_signatures,
    _inline_tool_find_references,
    _inline_tool_edit_ast,
    _inline_tool_list_dir,
    _inline_tool_search_code,
    _inline_tool_run_python,
    _inline_tool_git_status,
    _inline_tool_git_commit,
    _inline_tool_git_branch,
    _inline_tool_git_push,
    _inline_tool_git_repo,
    _inline_tool_subagent_research,
    _inline_tool_find_files,
    _inline_tool_run_bash,
    _inline_tool_write_file,
    _inline_tool_write_file_append,
    _inline_tool_edit_file,
    _inline_tool_apply_patch,
    _inline_tool_replace_lines,
    _inline_tool_undo_last,
    _inline_tool_web_search,
    _inline_tool_web_fetch,
    _inline_tool_install_package,
    _inline_tool_run_tests,
    _inline_tool_start_background,
    _inline_tool_get_background_output,
    _inline_tool_stop_background,
    _inline_tool_get_datetime,
    _inline_tool_remember,
    _inline_tool_send_file,
    _inline_tool_view_image,
    _inline_tool_task_complete,
    _inline_tool_lsp_status,
    _inline_tool_lsp_diagnostics,
    _inline_tool_lsp_definition,
    _inline_tool_lsp_references,
    _inline_tool_lsp_hover,
    _inline_tool_lsp_symbols,
    _inline_tool_lsp_workspace_symbols,
    _inline_tool_lsp_code_actions,
    _inline_tool_lsp_rename,
    _inline_tool_lsp_format)

from tools.browser import browser_tool as _browser_tool

# Phase A.3: Read-Guard ContextVar (defined as module level in server.py)
_files_read_in_run: _contextvars.ContextVar[set | None] = _contextvars.ContextVar(
    "_files_read_in_run", default=None
)
# READ-SIGNATURES (2026-09-17): path -> (mtime_ns, size) captured at read_file
# time; edit_file's fuzzy fallback requires an unchanged signature so edits on
# stale/externally-modified files fail clearly instead of fuzzy-matching.
# Isolated per run via ContextVar (fallback dict preserves top-level/test usage).
class _ContextVarDict(dict):
    """dict-subclass proxy backed by a per-run ContextVar with a module fallback.

    Subclasses ``dict`` so ``isinstance(_read_signatures, dict)`` checks (e.g.
    ``context.compression._drop_read_signatures``) keep working transparently.
    """

    def __init__(self, var: _contextvars.ContextVar[dict | None]) -> None:
        super().__init__()
        self._var = var
        self._default: dict = {}

    def _backing(self) -> dict:
        cur = self._var.get(None)
        return cur if cur is not None else self._default

    def __getitem__(self, key: str) -> tuple:
        return self._backing()[key]

    def __setitem__(self, key: str, value: tuple) -> None:
        self._backing()[key] = value

    def __delitem__(self, key: str) -> None:
        del self._backing()[key]

    def __contains__(self, key: object) -> bool:
        return key in self._backing()

    def __iter__(self) -> Iterator[str]:
        return iter(self._backing())

    def __len__(self) -> int:
        return len(self._backing())

    def __bool__(self) -> bool:
        return bool(self._backing())

    def __repr__(self) -> str:
        return repr(self._backing())

    def get(self, key: str, default=None):
        return self._backing().get(key, default)

    def pop(self, key: str, *args):
        return self._backing().pop(key, *args)

    def setdefault(self, key: str, default=None):
        return self._backing().setdefault(key, default)

    def keys(self):
        return self._backing().keys()

    def values(self):
        return self._backing().values()

    def items(self):
        return self._backing().items()

    def update(self, *args, **kwargs) -> None:
        self._backing().update(*args, **kwargs)

    def clear(self) -> None:
        self._backing().clear()


_read_signatures_var: _contextvars.ContextVar[dict | None] = _contextvars.ContextVar(
    "_read_signatures_var", default=None
)
_read_signatures: dict = _ContextVarDict(_read_signatures_var)
# path -> (signature, blocks of lines not seen yet) of every file the model read or wrote.
# Survives a compression, unlike the read signatures.
_known_files_var: _contextvars.ContextVar[dict | None] = _contextvars.ContextVar(
    "_known_files_var", default=None
)
_known_files: dict = _ContextVarDict(_known_files_var)
_files_in_context: _contextvars.ContextVar[set | None] = _contextvars.ContextVar(
    "_files_in_context", default=None
)
_files_seen_in_run: _contextvars.ContextVar[set | None] = _contextvars.ContextVar(
    "_files_seen_in_run", default=None
)
_files_written_in_run: _contextvars.ContextVar[set | None] = _contextvars.ContextVar(
    "_files_written_in_run", default=None
)
_read_file_stats_in_run: _contextvars.ContextVar[dict | None] = _contextvars.ContextVar(
    "_read_file_stats_in_run", default=None
)


def reset_read_file_stats() -> dict:
    """Initialize a fresh shared read_file statistics dict for the current run."""
    stats: dict = {"calls": 0, "paths": set(), "bytes": 0}
    _read_file_stats_in_run.set(stats)
    return stats


def get_read_file_stats() -> dict:
    """Return accumulated read_file statistics for the current run."""
    stats = _read_file_stats_in_run.get(None)
    if not isinstance(stats, dict):
        return {"calls": 0, "paths": set(), "bytes": 0}
    return stats


def _record_read_file_stat(path_key: str, n_bytes: int = 0) -> None:
    """Accumulate read_file call count, unique paths, and bytes in the active run."""
    stats = _read_file_stats_in_run.get(None)
    if not isinstance(stats, dict):
        stats = reset_read_file_stats()
    stats["calls"] = int(stats.get("calls", 0)) + 1
    paths = stats.setdefault("paths", set())
    if isinstance(paths, set) and path_key:
        paths.add(path_key)
    if n_bytes > 0:
        stats["bytes"] = int(stats.get("bytes", 0)) + int(n_bytes)
# RUN-WIDE fallback (2026-11-04): tool calls can run in child tasks that each
# copy the ContextVar before the first lazily-created set exists. This
# module-level registry is keyed by run id, so the static-only test guard
# still sees every file the run wrote.
_files_written_by_run: dict[str, set] = {}
# Epoch (time.time()) of the run's first tool call. Files modified after it
# were produced by this run even when the writer was run_python/run_bash and
# never passed through write_file (send_file guard, 2026-11-04).
_run_file_epoch: _contextvars.ContextVar[float | None] = _contextvars.ContextVar(
    "_run_file_epoch", default=None
)

_current_project_state: _contextvars.ContextVar = _contextvars.ContextVar(
    "current_project_state", default=None
)

# reserved for the internal coder loop.
_external_dispatch: _contextvars.ContextVar = _contextvars.ContextVar(
    "_external_dispatch", default=False
)

_in_approved_funnel: _contextvars.ContextVar[bool] = _contextvars.ContextVar(
    "_in_approved_funnel", default=False
)


def _is_external_dispatch() -> bool:
    return bool(_external_dispatch.get(False))


def _read_guard_enabled() -> bool:


    try:
        from core.state import settings as _ws_settings
        return bool(_ws_settings.get("read_guard_enabled", True))
    except (ImportError, AttributeError, TypeError, ValueError):
        return True


def _write_guard_enabled() -> bool:
    """Rollback lever for the duo_full write_file guard (settings flag)."""
    try:
        from core.state import settings as _ws_settings
        return bool(_ws_settings.get("duo_write_guard_enabled", True))
    except (ImportError, AttributeError, TypeError, ValueError):
        return True
# DROPPED → loop). The ContextVar propagates into asyncio.create_task child tasks.
_write_budget_cv: _contextvars.ContextVar = _contextvars.ContextVar(
    "_write_budget_cv", default=None
)


def _set_write_budget(token_budget: int | None = None, chars_per_token: float | None = None):
    _write_budget_cv.set((token_budget, chars_per_token))


def _get_write_budget():
    return _write_budget_cv.get()


# pause/resume: run_id bridge from duo_runner to the ask_user handler
_current_run_id: _contextvars.ContextVar[str] = _contextvars.ContextVar(
    "current_run_id", default=""
)
_pause_timeout_s: _contextvars.ContextVar[int] = _contextvars.ContextVar(
    "pause_timeout_s", default=600
)
_tool_loop_emit: _contextvars.ContextVar = _contextvars.ContextVar(
    "tool_loop_emit", default=None
)
# ask_user throttle: "open" | "throttled_retries" | "throttled_autonomous"
_ask_user_gate: _contextvars.ContextVar[str] = _contextvars.ContextVar(
    "ask_user_gate", default="open"
)

# A-P1-9: web-search call budget (governor analogous to ask_user). Mutable list [n]
_web_search_count: _contextvars.ContextVar[list | None] = _contextvars.ContextVar(
    "web_search_count", default=None
)
_WEBSEARCH_BUDGET_DEFAULT = 20


def _consume_budget(
    counter_var: _contextvars.ContextVar[list | None],
    setting_key: str,
    default: int,
) -> bool:
    """Increment a per-run ContextVar call counter and return True if over limit."""
    try:
        from core.state import settings as _ws_settings
        _limit = int(_ws_settings.get(setting_key, default))
    except (ImportError, AttributeError, TypeError, ValueError):
        _limit = default
    _c = counter_var.get(None)
    if _c is None:
        _c = [0]
        counter_var.set(_c)
    _c[0] += 1
    return _c[0] > _limit


def _consume_web_search_budget() -> bool:
    return _consume_budget(_web_search_count, "duo_websearch_max_calls", _WEBSEARCH_BUDGET_DEFAULT)


# FETCH-BUDGET (2026-10-14, audit phase 7): separate pool from web_search.
_web_fetch_count: _contextvars.ContextVar[list | None] = _contextvars.ContextVar(
    "web_fetch_count", default=None
)


def _consume_web_fetch_budget() -> bool:
    return _consume_budget(_web_fetch_count, "webfetch_max_calls", _WEBSEARCH_BUDGET_DEFAULT)


# A-P1-6: Dependency-Install-Call-Budget (Governor analog web_search).
_install_count: _contextvars.ContextVar[list | None] = _contextvars.ContextVar(
    "install_count", default=None
)
_INSTALL_BUDGET_DEFAULT = 3


def _consume_install_budget() -> bool:
    return _consume_budget(_install_count, "duo_install_max_calls", _INSTALL_BUDGET_DEFAULT)


# I3 (2026-10-31 audit): mcp_* per-run governor.
_mcp_call_count: _contextvars.ContextVar[list | None] = _contextvars.ContextVar(
    "mcp_call_count", default=None
)
_MCP_CALL_BUDGET_DEFAULT = 40


def _consume_mcp_call_budget() -> bool:
    return _consume_budget(_mcp_call_count, "mcp_client_max_calls_per_run", _MCP_CALL_BUDGET_DEFAULT)


# S3 (2026-10-31 audit): the four governors above live in ContextVars that
# only a real run sets up (core/duo_runner). The contextless
# /internal/tool/exec path (IDE direction) never does, so every call got a
# fresh counter = the limits never applied there. The external path seeds
# SHARED, windowed counters instead: one window per engine process, reset
# after _EXTERNAL_BUDGET_WINDOW_S of no use. Scoped to _external_dispatch,
# so direct/unit-test calls keep the deliberate fresh-per-call behaviour
# the NO-CONTEXT comments above promise.
_EXTERNAL_BUDGET_WINDOW_S = 3600.0
_EXTERNAL_BUDGET_KEYS = ("web_search", "web_fetch", "install", "mcp")
_external_budget_windows: dict = {}


def _seed_external_budgets() -> None:
    _now = time.monotonic()
    for _key in _EXTERNAL_BUDGET_KEYS:
        _st = _external_budget_windows.get(_key)
        if _st is None or (_now - _st[1]) > _EXTERNAL_BUDGET_WINDOW_S:
            _external_budget_windows[_key] = [0, _now]
    _web_search_count.set(_external_budget_windows["web_search"])
    _web_fetch_count.set(_external_budget_windows["web_fetch"])
    _install_count.set(_external_budget_windows["install"])
    _mcp_call_count.set(_external_budget_windows["mcp"])


@contextlib.contextmanager
def isolated_file_state():
    """Run a nested agent (fix_agent / subagent_lite) with isolated file-guard sets."""
    tok_read = _files_read_in_run.set(set())
    tok_seen = _files_seen_in_run.set(set())
    tok_written = _files_written_in_run.set(set())
    tok_inctx = _files_in_context.set(set())
    tok_sigs = _read_signatures_var.set({})
    tok_known = _known_files_var.set({})
    try:
        yield
    finally:
        _files_read_in_run.reset(tok_read)
        _files_seen_in_run.reset(tok_seen)
        _files_written_in_run.reset(tok_written)
        _files_in_context.reset(tok_inctx)
        _read_signatures_var.reset(tok_sigs)
        _known_files_var.reset(tok_known)


def init_run_file_tracking(run_id: str | None = None, *, epoch: float | None = None) -> None:
    """Seed parent-task file-tracking sets and run epoch before parallel tool tasks spawn."""
    if run_id is not None:
        _files_written_by_run.pop(str(run_id), None)
        _read_signatures_var.set({})
        _known_files_var.set({})
    elif _read_signatures_var.get(None) is None:
        _read_signatures_var.set({})
        _known_files_var.set({})
    if _files_read_in_run.get(None) is None:
        _files_read_in_run.set(set())
    if _files_seen_in_run.get(None) is None:
        _files_seen_in_run.set(set())
    if _files_written_in_run.get(None) is None:
        _files_written_in_run.set(set())
    _run_file_epoch.set(time.time() if epoch is None else float(epoch))


def init_run_budgets(*, run_id: str, pause_timeout_s: int) -> None:
    """Initialize run-scoped identity, pause timeout, and all four per-run call budgets."""
    _current_run_id.set(run_id)
    _pause_timeout_s.set(pause_timeout_s)
    if _read_signatures_var.get(None) is None:
        _read_signatures_var.set({})
        _known_files_var.set({})
    _web_search_count.set([0])
    _web_fetch_count.set([0])
    _install_count.set([0])
    _mcp_call_count.set([0])

# Phase-1 instrumentation: per-run counters + structured logs
# for ask_user / destructive_gate (logging only, no behavior impact).
_TOOL_USE_COUNTS: dict = {}
_TOOL_USE_RUNS_CAP = 64   # AUDIT 2026-10-25: the run_id buckets were never
                          # cleaned - a long-lived engine leaked one bucket
                          # per run forever (bounded now, oldest evicted).


def _note_tool_use(run_id: str, tool: str, outcome: str) -> None:
    import logging as _tl
    _rid = str(run_id)
    if _rid not in _TOOL_USE_COUNTS and len(_TOOL_USE_COUNTS) >= _TOOL_USE_RUNS_CAP:
        for _old in list(_TOOL_USE_COUNTS)[: len(_TOOL_USE_COUNTS) - _TOOL_USE_RUNS_CAP + 1]:
            _TOOL_USE_COUNTS.pop(_old, None)
    _bucket = _TOOL_USE_COUNTS.setdefault(_rid, {})
    _k = f"{tool}:{outcome}"
    _bucket[_k] = _bucket.get(_k, 0) + 1
    _tl.getLogger("hivemind.tools").info(
        "[TOOL-USE] run=%s tool=%s outcome=%s total=%d",
        run_id, tool, outcome, _bucket[_k],
    )


# in tool_call arguments -> invalid JSON -> llama-server 500 "Failed to parse
_RE_META_WINPATH = re.compile(r"[A-Za-z]:\\[^\s'\"\]\n)]*")


def _normalize_meta_paths(text: str) -> str:


    out = []
    for _ln in text.split("\n"):
        if _ln.lstrip().startswith("[") or "BLOCKED on" in _ln:
            _ln = _RE_META_WINPATH.sub(lambda m: m.group(0).replace("\\", "/"), _ln)
        out.append(_ln)
    return "\n".join(out)


# ── ACTION-APPROVAL-GATE (2026-09-18) ───────────────────────────────────────
# Optional (duo_action_approval_enabled): before a state-changing tool runs,
# pause the run and let the user decide — "1" approves this call, "2"
# remembers EXACTLY this call for this CHAT (writes per file, commands 1:1
# per arguments — anything new asks again), "3" denies.
# Memory is IN-MEMORY and CHAT-SCOPED (scope = _current_run_id, which is
# chat_id-or-run_id): a new chat asks again, nothing survives restarts.
# The old tool_approvals.json persistence was removed on purpose (live: a
# remembered write from an old chat silenced the gate in a brand-new one).
_WRITE_APPROVAL_TOOLS = frozenset({
    "write_file",
    "edit_file",
    "write_file_append",
    "apply_patch",
    "edit_ast",
    "replace_lines",
    "patch_file",
    "lsp_format",
})


def _workspace_approval_key(workspace) -> str:
    try:
        return str(Path(workspace).resolve())
    except OSError:
        return str(workspace)


def _clean_approval_args(args: dict | None) -> dict:
    if not isinstance(args, dict):
        return {}
    return {k: v for k, v in args.items() if not str(k).startswith("__")}


def _canonical_args_hash(tool: str, args: dict | None) -> str:
    """Return deterministic SHA-256 hash binding tool name and exact arguments."""
    payload = {"tool": str(tool or ""), "args": _clean_approval_args(args)}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()


def _canonical_approval_key(tool: str, args: dict | None) -> str:
    """Shared canonical key used by both remember-cache and approval cards.

    Write tools with a resolvable target path key per normalized file path(s)
    so chat-scoped repo approvals cover that file across write tools; all other
    tools (and write calls with missing paths) key by exact canonical args hash.
    """
    clean = _clean_approval_args(args)
    if tool in _WRITE_APPROVAL_TOOLS:
        wpath = _norm_write_path(clean, tool)
        if wpath:
            return "file:" + wpath
    raw = json.dumps(clean, sort_keys=True, ensure_ascii=False, default=str)
    return f"cmd:{tool}|" + hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()


def _repo_approval_granted(workspace, name: str, args: dict) -> bool:
    d = _approval_memory.get(_approval_scope(), {})
    _key = _workspace_approval_key(workspace) + "::" + _canonical_approval_key(name, args)
    return _key in d


def _remember_repo_approval(workspace, name: str, args: dict) -> None:
    _scope = _approval_scope()
    if _scope not in _approval_memory:
        while len(_approval_memory) >= 64:
            _approval_memory.pop(next(iter(_approval_memory)), None)
    _mem = _approval_memory.setdefault(_scope, {})
    if len(_mem) > 512:
        _mem.clear()
    _mem[_workspace_approval_key(workspace) + "::" + _canonical_approval_key(name, args)] = int(time.time())


def _parse_approval_answer(text: str) -> str:
    """User reply -> 'once' | 'repo' | 'deny' | 'input'. Anything unclear =
    deny (fail-safe: without a clear approval the tool does not run).
    NOTE: the input check MUST come before the deny prefixes — "note"
    starts with "no"."""
    t = str(text or "").strip().lower()
    if not t:
        return "deny"
    if t.startswith(("0", "input", "note:", "just send", "nur input")):
        return "input"
    if t.startswith(("1", "once", "approve once", "einmal")):
        return "once"
    if t.startswith(("2", "repo", "always", "immer", "approve repo")):
        return "repo"
    if t.startswith(("3", "deny", "denied", "no", "nein", "block", "stop")):
        return "deny"
    # EXACT-TOKENS (audit 2026-11-03): substring matching approved on any text
    # containing "ok"/"yes"/"once" ("output was broken" -> once). Only a
    # standalone token approves; anything else stays fail-safe deny.
    if t in ("repo", "always", "immer", "approve repo"):
        return "repo"
    if t in ("deny", "denied", "no", "nein", "block", "stop"):
        return "deny"
    if t in ("once", "approve", "yes", "ok", "einmal"):
        return "once"
    return "deny"


# Everything that changes the project asks when the gate is on:
# code/cmd execution, file writes and commits.
# APPROVAL POLICY (audit 2026-10-17) - what asks the human, and what does not:
#   GATED (card before the call, respects pre-decisions and "remember"):
#     run_bash, run_python, install_package, start_background  - arbitrary code
#     write_file, edit_file, write_file_append, edit_ast, replace_lines,
#     patch_file                                             - file mutations
#     git_commit                                             - shared history
#     lsp_rename        (2026-10-31) - planned multi-file rename; the
#                       handler returns the plan only, the applying
#                       edit_file calls are gated again
#   DELIBERATELY NOT GATED:
#     read_file / search_code / list_dir / find_files / get_signatures /
#       find_references / git_status  - read-only, no side effect
#     undo_last                      - reverts to a state that already existed;
#                                      asking again for the undo of an approved
#                                      write was pure friction
#     stop_background                - stops a process the model started itself
#                                      (starting one needed the card already)
#     remember                       - the assistant's own memory DB, not a
#                                      workspace file
#     task_complete                  - ends the run, writes nothing
#     browser                        - navigates the local preview, contained by
#                                      tools/browser.py (workspace check)
#     ask_user / get_datetime        - dialog + clock
#   When a new tool mutates the workspace, it belongs in the GATED list - the
#   test tests/test_tool_registry_consistency.py fails if it is missed.
_APPROVAL_TOOLS = frozenset({
    "run_bash", "run_python", "install_package", "start_background",
    "write_file", "edit_file", "write_file_append",
    # AUDIT 2026-10-17: these three write files as well and were NOT gated, so
    # with duo_action_approval_enabled=true the model could edit a file through
    # edit_ast/replace_lines without ever showing a card. edit_ast and
    # replace_lines ARE offered in duo_full (patch_file is legacy, kept here as
    # belt-and-braces in case it is ever offered again).
    "edit_ast", "replace_lines", "patch_file",
    # D3 (2026-11-11): apply_patch writes multiple files per call — gated
    # like the other write tools.
    "apply_patch",
    "git_commit", "git_branch", "git_push", "git_repo",
    # AUDIT 2026-11-02 (README said "before everything that changes the
    # project"): run_tests executes arbitrary project code, undo_last reverts
    # files, and the browser drives a real page (clicks, form posts). All three
    # are approval-worthy like the write tools.
    "run_tests", "undo_last", "browser",
    # LSP-RENAME (2026-10-31): a project-wide rename is a multi-file
    # mutation, so it shows the approval card like the write tools. The
    # handler itself never writes - it returns the summarized WorkspaceEdit
    # and the agent applies it via edit_file (each of THOSE writes is gated
    # again, so nothing bypasses the gate).
    "lsp_rename",
    # LSP-FORMAT (2026-10-31): applies the server's TextEdits and REWRITES
    # the file - a real write, so it shows the approval card.
    "lsp_format",
})

# Pending approvals keyed by run_id (2026-09-18): the approval_request SSE
# event is fire-and-forget — a page reload during the pause loses the
# buttons card while the run keeps waiting. The UI polls this via
# GET /approval/pending/{run_id} and re-renders the card.
_pending_approvals: dict = {}

# Approval memory (2026-09-18, exact-match + CHAT-SCOPED, in-memory only):
# "approve ... (remember)" lives for the CURRENT CHAT (scope = the runner's
# _current_run_id, which is chat_id-or-run_id). A new chat asks again —
# nothing survives restarts or crosses chats. The old tool_approvals.json
# persistence was removed on purpose (live: a remembered first write from an
# old chat silenced the gate in a brand-new one).
_approval_memory: dict = {}

# "Approve once" for write tools covers the PATH for the rest of the run:
# auto-split continuations and follow-up writes to the same file must not
# re-ask (live: wrote snake.html, then the continuation asked again).
_approval_once_paths: dict = {}

# PRE-GENERATION APPROVALS (2026-09-18): the card is staged the moment a
# gated call's target is recognizable in the streaming arguments — while the
# model is still generating the content. The decision is stored here (FIFO
# per run, same "1|note" format) and consumed at execution time, so the
# question overlaps generation instead of appearing after it.
_approval_pre_decisions: dict = {}

    # "one card per run until it is answered/consumed"
_card_staged: dict = {}

# APPROVAL-TIMEOUT (2026-09-30; FAIL-CLOSED DENY since 2026-10-03 - the
# 2026-10-01 auto-approve-once behavior was reverted, see the decision
# below and tests/test_approval_timeout.py): set when
# an unanswered card ran its countdown. A user decision arriving AFTER the
# timeout is discarded once here — it would otherwise be stored as a
# pre-decision and silently approve the NEXT gated call (no double-exec).
_approval_expired: dict = {}

# APPROVAL-CARD COUNTDOWN OFF (2026-10-01): the approval card's checkbox can
# cancel the auto-approve countdown for THIS card ("wait for me instead").
# The decide endpoint sets the event; the wait loop treats it as "wait
# indefinitely (abort-aware) instead of auto-approving".
_approval_auto_off_events: dict = {}

# G1 (full audit 2026-10-05): per-run gate FORCE. The Telegram gateway sends
# duo_action_approval_enabled=true in the /stream body for its own runs;
# chat_run.run_stream lifts the merged run setting into this ContextVar so
# the documented "gated tools are auto-denied from the phone" invariant
# holds even when the global toggle (settings.py default False) is off.
# The body can only force the gate ON, never below the global setting.
# Propagates into asyncio.create_task children like _current_run_id.
_approval_gate_run_override: _contextvars.ContextVar[bool] = \
    _contextvars.ContextVar("approval_gate_run_override", default=False)

# Phone restriction (2026-10-05 UI toggle): a run flagged via the /stream
# body (UI toggle telegram_phone_restricted -> gateway -> phone_restricted)
# may only use read-only + web + dialog tools. One ContextVar, one choke
# point in _run_inline_tool — writes, shell, git and installs cannot reach
# their handlers at all, in ANY mode/phase. Mirrors the gate-override
# propagation (asyncio.create_task children inherit it).
_tools_restricted_run: _contextvars.ContextVar[bool] = \
    _contextvars.ContextVar("tools_restricted_run", default=False)

# Phone-source (2026-10-05): run was started from Telegram — desktop
# toasts for approvals/questions are suppressed (the phone surface or
# the gateway answers them; see infra/notify).
_phone_source_run: _contextvars.ContextVar[bool] = \
    _contextvars.ContextVar("phone_source_run", default=False)

# F10 (2026-11-08): per-run settings snapshot. chat_run.run_stream lifts the
# merged run settings (copy of the live dict + body overrides) into this
# ContextVar; tool handlers that must honor the values a run STARTED with
# read them from here (first consumer: the LSP handlers' lsp_auto_* knobs,
# so a benchmark/gateway can pin them per request via the /stream body).
# None = no run context (direct API calls, tests) -> live settings.
# Propagates into asyncio.create_task children like the overrides above.
_run_settings_snapshot: _contextvars.ContextVar[dict | None] = \
    _contextvars.ContextVar("run_settings_snapshot", default=None)


def _is_headless_run() -> bool:
    """True when the active /stream request explicitly opted into headless mode."""
    _snap = _run_settings_snapshot.get(None)
    return bool(isinstance(_snap, dict) and _snap.get("headless"))

# The safe set for restricted runs (keep in sync with
# definitions._READ_ONLY_INLINE_TOOL_NAMES + web + dialog):
_PHONE_SAFE_TOOLS = frozenset({
    "read_file", "view_image", "get_signatures", "find_references", "list_dir",
    "find_files", "search_code", "get_background_output", "get_datetime",
    "remember",
    "ask_user", "task_complete", "web_search", "web_fetch",
})

# G2 (full audit 2026-10-05): decision_ids that ALREADY resolved a waiting
# pause. A second decision carrying one of these (UI click, then a phone tap
# within the mirror tick) is a duplicate of an answered card and must not be
# stored as a pre-decision — that would silently approve the NEXT gated
# call. Keyed by run_id, bounded, entries popped when checked.
_approval_resolved_ids: dict = {}

def _approval_scope() -> str:
    """chat_id-or-run_id (the same value ask_user keys on)."""
    return str(_current_run_id.get() or "")


def _pending_approval_info(run_id: str) -> dict | None:
    return _pending_approvals.get(str(run_id))


def _extract_patch_paths(patch_txt: str) -> list[str]:
    """Extract unique target paths from unified diffs or *** Update/Add/Delete File headers."""
    text = str(patch_txt or "").strip()
    if not text:
        return []
    targets: list[str] = []
    try:
        from tools.patch_diff import patch_targets, strip_prefix
        targets.extend(t for t in patch_targets(text) if t)
    except (ImportError, TypeError, ValueError):
        strip_prefix = lambda s: s[2:] if s.startswith(("a/", "b/")) and len(s) > 2 else s  # noqa: E731

    def _clean_hdr_path(raw: str) -> str:
        val = str(raw or "").strip()
        if not val:
            return ""
        if val.startswith('"') and '"' in val[1:]:
            val = val[1:val.index('"', 1)]
        else:
            val = val.split("\t", 1)[0].strip()
        if val.lower() in ("/dev/null", "nul", "/nul"):
            return ""
        val = strip_prefix(val).strip()
        return val

    for line in text.splitlines():
        m = re.match(r"^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s*(.+)$", line)
        if not m:
            m = re.match(r"^\*\*\*\s+Move\s+to:\s*(.+)$", line)
        if m:
            cleaned = _clean_hdr_path(m.group(1))
            if cleaned:
                targets.append(cleaned)
    if not targets:
        for line in text.splitlines():
            if line.startswith(("--- ", "+++ ")):
                cleaned = _clean_hdr_path(line[4:])
                if cleaned:
                    targets.append(cleaned)
    seen: dict[str, str] = {}
    for t in targets:
        norm = os.path.normpath(t).lower()
        if norm and norm not in seen:
            seen[norm] = t
    return sorted(seen.keys())


def _norm_write_path(args: dict, tool: str = "") -> str:
    try:
        if not isinstance(args, dict):
            return ""
        if tool == "apply_patch" or (
            not str(args.get("path", "")).strip()
            and str(args.get("patch") or args.get("diff") or "").strip()
        ):
            _patch_txt = str(args.get("patch") or args.get("diff") or "").strip()
            if _patch_txt:
                return "|".join(_extract_patch_paths(_patch_txt))
        for key in ("path", "file_path", "file", "filepath", "target"):
            raw = str(args.get(key, "") or "").strip()
            if raw:
                return os.path.normpath(raw).lower()
        return ""
    except (OSError, TypeError, ValueError):
        return ""
def _approval_gate_on() -> bool:
    """Gate state for THIS run: a per-run force (Telegram phone runs, G1)
    wins; otherwise the global toggle decides."""
    if _approval_gate_run_override.get():
        return True
    try:
        from core.state import settings as _ws_settings
        return bool(_ws_settings.get("duo_action_approval_enabled", False))
    except (ImportError, AttributeError, TypeError, ValueError):
        return False


# Tools that run code and therefore need a real run id for the fail-closed
# no-run-id path (see _check_action_approval). This set does NOT add approval
# cards on its own - the user's toggle governs those.
_EXEC_TOOLS = frozenset({"run_bash", "run_python", "install_package",
                         "start_background", "run_tests"})


def _git_model_push_policy() -> str:
    """Resolve git_model_push_policy ('off' | 'ask' | 'auto', default 'ask')."""
    try:
        snap = _run_settings_snapshot.get()
        if isinstance(snap, dict) and "git_model_push_policy" in snap:
            raw = str(snap.get("git_model_push_policy") or "ask").strip().lower()
            return raw if raw in ("off", "ask", "auto") else "ask"
    except (AttributeError, TypeError, ValueError):
        pass
    try:
        from core.state import settings as _ws_settings
        raw = str(_ws_settings.get("git_model_push_policy", "ask") or "ask").strip().lower()
        return raw if raw in ("off", "ask", "auto") else "ask"
    except (ImportError, AttributeError, TypeError, ValueError):
        return "ask"


def _needs_approval(name: str, gated: bool = False, args: dict | None = None) -> bool:
    """One predicate for both the staged card and the execution-time pause.

    USER-CONTROL (live finding 2026-11-03): approval cards follow the user's
    toggle. An earlier revision also forced a card for exec tools once the
    run had seen web/MCP content ("taint") even with
    duo_action_approval_enabled off; in live that produced approval requests
    on every run_bash of a normal UI run while the toggle was visibly off.
    Untrusted content is still marked/wrapped (tools/taint.py), but it must
    not override the explicit setting. The per-run force (Telegram gateway)
    still wins through _approval_gate_on().
    """
    _act = str((args or {}).get("action") or "").strip().lower()
    if name == "git_push" or (name == "git_repo" and (args is None or _act == "create")):
        _pol = _git_model_push_policy()
        if _pol == "auto":
            return False
        if _pol == "off":
            return False  # handler immediately returns GIT_PUSH_DISABLED
        return True
    if name in ("run_bash", "start_background") and isinstance(args, dict):
        from tools.handlers.exec_tools import _detect_bash_git_push as _det_bash_push
        _bp, _bf = _det_bash_push(str(args.get("cmd") or ""))
        if _bf:
            return False  # handler immediately returns RUN_BASH_BLOCKED
        if _bp:
            _pol = _git_model_push_policy()
            if _pol == "off":
                return False  # handler immediately returns RUN_BASH_BLOCKED
            if _pol == "ask":
                return True
    return _approval_gate_on() and (gated or name in _APPROVAL_TOOLS)


def _approval_active_for(name: str) -> bool:
    """Settings + tool-set gate shared by staging and the pause path."""
    if _approval_gate_on() and name.startswith("mcp_"):
        return True   # H7: every dynamic MCP tool is potentially mutating
    return _needs_approval(name)


# One-shot free pass (2026-09-18): after an approved WRITE the next gated
# WRITE call skips its pre-generation hold — auto-split continuations and
# follow-ups on the approved file flow without a second question.
_approval_free_pass: dict = {}


def _clear_staged_approval(run_id: str | None) -> None:
    """Clear any staged card and pending/pre-decision state for *run_id*."""
    scope = str(run_id or "")
    if not scope:
        return
    _approval_pre_decisions.pop(scope, None)
    _pending_approvals.pop(scope, None)
    _card_staged.pop(scope, None)


def clear_run_state(run_id: str | None) -> None:
    """Release all per-run approval and written-file state for *run_id*."""
    scope = str(run_id or "")
    if not scope:
        return
    _clear_staged_approval(scope)
    _approval_expired.pop(scope, None)
    _approval_resolved_ids.pop(scope, None)
    _approval_free_pass.pop(scope, None)
    _files_written_by_run.pop(scope, None)
    _approval_once_paths.pop(scope, None)
    _approval_memory.pop(scope, None)
    _ev = _approval_auto_off_events.pop(scope, None)
    if _ev is not None:
        _ev.set()


async def stage_approval_card(run_id, name: str, emit, args: dict | None = None) -> None:
    """Emit the approval card the moment a gated call's NAME is recognized
    in the generation stream (idempotent per run). The user decides WHILE
    the content generates; the decision lands in _approval_pre_decisions
    and the execution-time gate consumes it (or pauses if undecided)."""
    import logging as _appr_log
    scope = str(run_id or "")
    if not scope or _card_staged.get(scope):
        return
    if _approval_free_pass.get(scope) == "write" and name in _WRITE_APPROVAL_TOOLS:
        return
    if _approval_pre_decisions.get(scope):
        return  # already decided while generating
    _staged_key = _canonical_approval_key(name, args) if args is not None else ""
    _staged_hash = _canonical_args_hash(name, args) if args is not None else ""
    _preview = (
        _approval_preview(args, tool=name)
        if args is not None
        else "(generating, content streams in the panel)"
    )
    _card_staged[scope] = {
        "tool": name,
        "approval_key": _staged_key,
        "args_hash": _staged_hash,
    }
    _appr_log.getLogger("hivemind.tools").info(
        "[APPROVAL] card staged run=%s tool=%s (decision during generation)", scope, name)
    _pending_approvals[scope] = {
        "tool": name,
        "preview": _preview,
        "approval_key": _staged_key,
        "args_hash": _staged_hash,
    }
    # NEW-QUESTION RESET (2026-10-01): the expired flag only guards the gap
    # between a timeout-deny and the NEXT question — a fresh card must clear
    # it, otherwise the user's answer to the new (legitimate) question is
    # discarded by the decide endpoint's expired route.
    _approval_expired.pop(scope, None)
    try:
        ev = {"type": "approval_request", "run_id": scope, "tool": name, "preview": _preview}
        if _staged_key:
            ev["approval_key"] = _staged_key
        await emit(ev)
    except Exception as _e:
        logger.debug("[TOOLS] staged approval emit skipped: %s", _e)


def _cap_preview(text: str) -> str:
    cleaned = _redact_secret_text((text or "").strip())
    return cleaned[:300] + ("\u2026" if len(cleaned) > 300 else "")


def _approval_preview(args: dict, tool: str = "") -> str:
    # H6 (deep audit 2026-10-06): run_bash/start_background carry "cmd",
    # install_package carries "packages" - the old tuple missed both, so
    # the card fell through to the 60-char generic join while the full
    # command executed (approve sees X, runs Y).
    args = args if isinstance(args, dict) else {}
    t = str(tool or "").strip()

    if t == "apply_patch" or (not args.get("path") and (args.get("patch") or args.get("diff"))):
        patch_txt = str(args.get("patch") or args.get("diff") or "").strip()
        targets = _extract_patch_paths(patch_txt)
        if targets:
            head = f"apply_patch [{', '.join(targets[:5])}" + (f", +{len(targets) - 5} more" if len(targets) > 5 else "") + "]"
            return _cap_preview(f"{head}: {patch_txt}" if patch_txt else head)
        if patch_txt:
            return _cap_preview(patch_txt)

    if t in ("write_file", "write_file_append"):
        p = str(args.get("path") or "").strip()
        content = str(args.get("content") or "")
        if p:
            prefix = "append -> " if t == "write_file_append" else ""
            return _cap_preview(f"{prefix}{p} ({len(content)} chars)" if content else f"{prefix}{p}")

    if t == "edit_file":
        p = str(args.get("path") or "").strip()
        edits = args.get("edits")
        if p and isinstance(edits, list) and edits:
            return _cap_preview(f"{p} ({len(edits)} edit(s))")
        if p:
            old_t = str(args.get("old_text") or "").strip().splitlines()[0][:50] if str(args.get("old_text") or "").strip() else ""
            return _cap_preview(f"{p}: {old_t}" if old_t else p)

    if t == "edit_ast":
        p = str(args.get("path") or "").strip()
        tt = str(args.get("target_type") or "").strip()
        tn = str(args.get("target_name") or "").strip()
        if p:
            return _cap_preview(f"{p} ({tt} {tn})".strip())

    if t == "replace_lines":
        p = str(args.get("path") or "").strip()
        sl = args.get("start_line")
        el = args.get("end_line")
        if p:
            return _cap_preview(f"{p} (lines {sl}-{el})" if sl is not None else p)

    if t == "patch_file":
        p = str(args.get("path") or "").strip()
        old_s = str(args.get("old_str") or "").strip().splitlines()[0][:50] if str(args.get("old_str") or "").strip() else ""
        if p:
            return _cap_preview(f"{p}: {old_s}" if old_s else p)

    if t == "lsp_rename":
        p = str(args.get("path") or "").strip()
        nn = str(args.get("new_name") or "").strip()
        if p:
            return _cap_preview(f"{p}:{args.get('line', '?')}:{args.get('character', '?')} -> {nn}")

    if t == "lsp_format":
        p = str(args.get("path") or "").strip()
        if p:
            return _cap_preview(f"format {p}")

    if t == "git_commit":
        msg = str(args.get("message") or "").strip()
        paths = [str(x) for x in (args.get("paths") or []) if x]
        if msg or paths:
            p_txt = ", ".join(paths[:5]) + ("..." if len(paths) > 5 else "")
            return _cap_preview(f"{msg} [{p_txt}]" if p_txt else msg)

    if t == "git_push":
        br = str(args.get("branch") or "current branch").strip()
        return _cap_preview(f"git push origin ({br})")

    if t == "git_branch":
        act = str(args.get("action") or "list").strip()
        nm = str(args.get("name") or "").strip()
        return _cap_preview(f"git_branch {act} {nm}".strip())

    if t == "git_repo":
        act = str(args.get("action") or "info").strip()
        nm = str(args.get("name") or "").strip()
        vis = "private" if args.get("private", True) else "public"
        return _cap_preview(f"git_repo {act} {nm} ({vis})" if nm else f"git_repo {act}")

    if t == "install_package":
        mgr = str(args.get("manager") or "").strip()
        pkgs = str(args.get("packages") or args.get("package") or "").strip()
        dev = " --save-dev" if args.get("dev") else ""
        if pkgs or mgr:
            return _cap_preview(f"{mgr} install {pkgs}{dev}".strip())

    if t == "run_tests":
        bits = []
        if args.get("lang_override"):
            bits.append(str(args["lang_override"]))
        tgt = args.get("paths") or args.get("targets")
        if tgt:
            bits.append(", ".join(str(x) for x in (tgt if isinstance(tgt, list) else [tgt])[:4]))
        return _cap_preview(f"run_tests ({'; '.join(bits)})" if bits else "run_tests (full suite)")

    if t == "undo_last":
        p = str(args.get("path") or "").strip()
        return _cap_preview(f"undo_last ({p})" if p else "undo_last (all files in round)")

    if t == "browser":
        act = str(args.get("action") or "").strip()
        tgt = str(args.get("url") or args.get("selector") or args.get("path") or args.get("js") or "").strip()
        if act:
            return _cap_preview(f"browser {act}: {tgt}" if tgt else f"browser {act}")

    for _k in ("cmd", "command", "code", "source", "packages", "package", "url", "path", "patch", "diff"):
        _v = args.get(_k)
        if isinstance(_v, str) and _v.strip():
            return _cap_preview(_v)
    _joined = "; ".join(f"{k}={str(v)[:60]}" for k, v in list(args.items())[:3]
                        if not str(k).startswith("__"))
    return _cap_preview(_joined)


async def _safe_emit(ev) -> None:
    """One guarded emit for the approval gate — UI events must never break
    tool dispatch, regardless of what the sink raises."""
    emit = _tool_loop_emit.get(None)
    if not emit:
        return
    try:
        await emit(ev)
    except Exception as _e:
        logger.debug("[TOOLS] safe emit skipped: %s", _e)


_REDACT_SECRET_RE = re.compile(
    r"""(?i)("""
    r"""(?:["']?authorization["']?\s*[=:]?\s*["']?)?\bbearer\s+|"""
    r"""["']?(?:token|api[_-]?key|password|passwd|secret)["']?\s*[=:]\s*"""
    r""")(?:(['"])([^'"\r\n]+)\2|([^\s'"`;,}\]]+))"""
)


def _redact_secret_text(text: str) -> str:
    """B8 (audit 2026-11-03): the destructive gate logged the full command.

    Mask credential-shaped values (unquoted, quoted, and JSON key/value forms)
    before they reach the log or the card; the command stays readable, the
    secret does not.
    """
    def _mask(m: re.Match[str]) -> str:
        q = m.group(2)
        return f"{m.group(1)}{q}***{q}" if q else f"{m.group(1)}***"
    return _REDACT_SECRET_RE.sub(_mask, text or "")


def _pre_decision_matches(
    name: str,
    args_hash: str,
    canon_key: str,
    pre: dict | None,
    staged: dict | bool | None,
) -> bool:
    """True when a staged pre-decision binds to this exact tool and args."""
    if not isinstance(pre, dict):
        return False
    pre_tool = pre.get("tool")
    if pre_tool and pre_tool != name:
        return False
    pre_hash = pre.get("args_hash")
    if pre_hash and pre_hash != args_hash:
        return False
    pre_key = pre.get("approval_key")
    if pre_key and pre_key != canon_key:
        return False
    if not pre_hash and not pre_key and isinstance(staged, dict):
        st_tool = staged.get("tool")
        if st_tool and st_tool != name:
            return False
        st_hash = staged.get("args_hash")
        if st_hash and st_hash != args_hash:
            return False
        st_key = staged.get("approval_key")
        if st_key and st_key != canon_key:
            return False
    return True


def _apply_pre_decision(
    run_id: str,
    workspace: str,
    name: str,
    args: dict | None,
    pre_entry: dict,
    *,
    label: str = "pre-decision",
):
    """Apply a stored user approval decision (repo/once/input/deny)."""
    import logging as _appr_log
    _lg = _appr_log.getLogger("hivemind.tools")
    ans, note = pre_entry.get("answer", ""), pre_entry.get("note", "")
    decision = _parse_approval_answer(ans)
    _lg.info("[APPROVAL] %s=%s run=%s tool=%s note=%r",
                label, decision, run_id, name, str(note)[:80])
    _is_write = name in _WRITE_APPROVAL_TOOLS
    if decision == "repo":
        _remember_repo_approval(workspace, name, args or {})
        if _is_write:
            _approval_free_pass[str(run_id)] = "write"
        return ("NOTE", note) if note else None
    if decision == "once":
        if _is_write:
            _wpath_part = _norm_write_path(args or {}, name)
            if _wpath_part:
                _wpp = _workspace_approval_key(workspace) + "::" + _wpath_part
                _approval_once_paths.setdefault(_approval_scope(), set()).add(_wpp)
            _approval_free_pass[str(run_id)] = "write"
        return ("NOTE", note) if note else None
    if decision == "input":
        return ("INPUT_ONLY", note or "(empty)")
    if label == "pre-decision":
        _lg.info("[APPROVAL] pre-decision=deny run=%s tool=%s", run_id, name)
    return ("DENY", _tool_error_response(
        "ACTION_APPROVAL_DENIED",
        "The user did not approve this call while it was being generated."
        + (f" User message: {note}" if note else "")
        + " Pick a different approach that does not need " + name + ".",
        tool=name,
    ))


async def _check_action_approval(name: str, args: dict, workspace,
                                 gated: bool = False):
    """Returns None to let the tool run, ("NOTE", text) to run with a user
    message appended to the result, or ("DENY", tool_error) when denied.

    `gated=True` treats the tool as mutating even when it is not in
    _APPROVAL_TOOLS: MCP tools have dynamic names and are all potentially
    mutating, so the set cannot list them."""
    import logging as _appr_log
    _lg = _appr_log.getLogger("hivemind.tools")
    if not _needs_approval(name, gated, args=args):
        return None
    # NO gate-mode bypass (2026-09-18, live bug): until_finished duo runs set
    # the ask_user gate to "throttled_autonomous" — approvals must still fire
    # there, that IS the user's normal interactive mode. The toggle is the
    # only control.
    run_id = _current_run_id.get()
    if not run_id:
        # B2 (audit 2026-11-03): fail closed for anything that changes the
        # workspace or runs code. Without a run id no card can be shown, and
        # the destructive gate 600 lines below already denies in this case -
        # the approval gate must not be the weaker one. Read-only tools are
        # not in these sets and keep working.
        # EXCEPTION: /internal/tool/exec (token/CSRF-guarded, MCP mode) has no
        # run context by design and marks itself via _external_dispatch.
        if _is_external_dispatch():
            return None
        if name in _APPROVAL_TOOLS or name in _EXEC_TOOLS or gated:
            return ("DENY", _tool_error_response(
                "GATE_NO_RUN_ID",
                f"{name} changes the workspace or runs code but has no run id, "
                "so no approval card can be shown. Start a chat run.",
                tool=name))
        return None
    if _repo_approval_granted(workspace, name, args or {}):
        return None

    # PRE-DECISION (2026-09-18): the card was staged during generation and
    # the user already decided — consume that answer without pausing.
    # G2 (full audit 2026-10-05): the decide endpoint now stores the tool
    # the decision was made FOR; a stored decision for a DIFFERENT tool
    # (late duplicate answering a new card) is dropped and asked fresh.
    # Empty/absent tool = unknown (legacy UI payloads) → compatible.
    _canon_key = _canonical_approval_key(name, args or {})
    _args_hash = _canonical_args_hash(name, args or {})
    _staged = _card_staged.get(str(run_id))
    _pre = _approval_pre_decisions.get(str(run_id))
    if _pre is not None and not _pre_decision_matches(name, _args_hash, _canon_key, _pre, _staged):
        # stale decision for a DIFFERENT tool or mismatched args (drift/truncation/re-POST) — drop and ask fresh
        _clear_staged_approval(str(run_id))
        _pre = None
    if _pre is not None:
        _clear_staged_approval(str(run_id))
        return _apply_pre_decision(run_id, workspace, name, args, _pre)
    # "once" for writes covers the path: continuations of an approved write
    # (auto-split part 2, follow-up edits) must not re-ask.
    _scope = _approval_scope()
    _wpath = _norm_write_path(args or {}, name)
    if _wpath:
        _wpath = _workspace_approval_key(workspace) + "::" + _wpath
    if (name in _WRITE_APPROVAL_TOOLS
            and _wpath and _wpath in _approval_once_paths.get(_scope, set())):
        _lg.info("[APPROVAL] skip: %s on %s already approved in this chat", name, _wpath)
        _pending_approvals.pop(str(run_id), None)
        _card_staged.pop(str(run_id), None)
        return None

    _preview = _approval_preview(args or {}, tool=name)
    question = f"APPROVAL NEEDED: the agent wants to run {name}."
    _lg.info("[APPROVAL] pausing run=%s tool=%s (waiting for user decision)", run_id, name)
    from infra import run_control as _rc
    # PENDING-FIRST (recovery contract, 2026-10-03): the pending entry must
    # be visible the moment the pause starts - a page reload during the
    # pause recovers from the journal endpoint, not from the SSE event, so
    # a late registration left that window cardless.
    # APPROVAL-TIMEOUT SETTING (2026-10-01): read once per gate call - the
    # pause card and its SSE event both carry the countdown length.
    try:
        from core.state import settings as _appr_ws
        _appr_to_s = int(_appr_ws.get("duo_action_approval_timeout_s", 0) or 0)
    except (ImportError, AttributeError, TypeError, ValueError):
        _appr_to_s = 0
    _appr_wait_s = 3600 if _appr_to_s <= 0 else _appr_to_s
    _pending_approvals[run_id] = {"tool": name, "preview": _preview,
                                  "approval_key": _canon_key,
                                  "args_hash": _args_hash,
                                  "decision_id": "", "auto_timeout_s": _appr_to_s}
    # PAUSE-SETUP RACE FIX (2026-09-19): register the pause BEFORE the card
    # goes out. The old order (publish -> initiate_pause) had a window where
    # a decide POST took the preview route (pre-decision stored, pending
    # popped) while the gate below waited on a pause event nobody would ever
    # set: the card re-spawned from the late emit and the UI poll wiped it
    # seconds later (spawn+fade), with the run stuck until the watchdog
    # answered.
    await _rc.initiate_pause(run_id, question)
    # A decision that slipped in between the pre-decision check above and
    # the pause setup is consumed here instead of waiting forever.
    _pre_late = _approval_pre_decisions.pop(str(run_id), None)
    if _pre_late is not None and _pre_decision_matches(name, _args_hash, _canon_key, _pre_late, _staged):
        _rc.cleanup_pause(run_id)
        _pending_approvals.pop(str(run_id), None)
        _card_staged.pop(str(run_id), None)
        return _apply_pre_decision(
            run_id, workspace, name, args, _pre_late, label="late pre-decision",
        )
    # DECISION-NONCE into the pending entry: initiate_pause created it, the
    # card and every decide POST validate against it from here on.
    _decision_id = _rc.get_decision_id(run_id)
    _pending_approvals[run_id] = {"tool": name, "preview": _preview,
                                  "approval_key": _canon_key,
                                  "args_hash": _args_hash,
                                  "decision_id": _decision_id,
                                  "auto_timeout_s": _appr_to_s}
    # NEW-QUESTION RESET (2026-10-01): same as in stage_approval_card — a
    # fresh pause-owned card clears the expired flag so the user's answer to
    # THIS question is not discarded as a late one.
    _approval_expired.pop(str(run_id), None)
    _card_staged.pop(str(run_id), None)  # the pause re-owns the card lifecycle
    await _safe_emit({"type": "agent_asking", "question": question, "run_id": run_id})
    # Buttons card in the UI — posts the decision (+"|user note") to
    # /api/run/{id}/resume.
    _is_git_push_req = (
        name == "git_push"
        or (name == "git_repo" and str((args or {}).get("action") or "").strip().lower() == "create")
    )
    if not _is_git_push_req and name in ("run_bash", "start_background") and isinstance(args, dict):
        from tools.handlers.exec_tools import _detect_bash_git_push as _det_appr_push
        _is_git_push_req = bool(_det_appr_push(str(args.get("cmd") or ""))[0])
    await _safe_emit({"type": "approval_request",
                      "run_id": run_id, "tool": name, "preview": _preview,
                      "approval_key": _canon_key,
                      "decision_id": _decision_id,
                      "auto_timeout_s": _appr_to_s,
                      "git_push": _is_git_push_req})
    await _safe_emit({"type": "status", "content": "Approval needed. Waiting for your decision\u2026"})
    try:
        from infra.notify import notify_agent_needs_input
        notify_agent_needs_input(str(run_id), f"Approval needed: {name}")
    except (ImportError, OSError, RuntimeError) as _e:
        logger.debug("[TOOLS] approval notify skipped: %s", _e)
    # ABORT-AWARE WAIT (2026-09-18): when the browser closes mid-pause, the
    # UI posts /abort/{run_id} — the gate must wake on that instead of
    # sleeping up to 3600s while the disconnected run keeps the model
    # loaded (live: approval toasts minutes after closing the UI). Deny on
    # abort; the run's own abort checks stop it right after this round.
    import asyncio as _appr_asyncio
    # (setting already read above: _appr_to_s / _appr_wait_s)
    # S4A-FIX (2026-10-03 audit): the card's "countdown off" checkbox sets
    # this Event via the decide endpoint - but NOTHING ever created it, so
    # the wait below crashed with AttributeError (None.wait) whenever the
    # timeout was enabled, killing the whole gate wait. Create the Event
    # here, when the timer is actually armed.
    if _appr_to_s > 0:
        _approval_auto_off_events[str(run_id)] = _appr_asyncio.Event()
    _auto_off_ev = _approval_auto_off_events.pop(str(run_id), None) \
        if _appr_to_s > 0 else None
    if _auto_off_ev is not None:
        _approval_auto_off_events[str(run_id)] = _auto_off_ev  # re-arm for this wait
    _pause_ev = _rc._pause_events.get(run_id)
    _abort_ev = _rc._run_abort_registry.get(run_id)
    _completed_wait = False
    _active_waitset: set[_appr_asyncio.Future] = set()
    try:
        if _pause_ev is not None and _abort_ev is not None:
            _appr_manual = False
            while True:
                _wait_t = _appr_asyncio.ensure_future(_pause_ev.wait())
                _abort_t = _appr_asyncio.ensure_future(_abort_ev.wait())
                _waitset: set[_appr_asyncio.Future] = {_wait_t, _abort_t}
                _timer_t = _off_t = None
                # _auto_off_ev was armed above whenever _appr_to_s > 0; the explicit
                # None-guard documents that invariant for the static checker.
                if _appr_to_s > 0 and not _appr_manual and _auto_off_ev is not None:
                    _timer_t = _appr_asyncio.ensure_future(_appr_asyncio.sleep(_appr_wait_s))
                    _off_t = _appr_asyncio.ensure_future(_auto_off_ev.wait())
                    _waitset.add(_timer_t)
                    _waitset.add(_off_t)
                _active_waitset = _waitset
                _done, _still = await _appr_asyncio.wait(
                    _waitset, return_when=_appr_asyncio.FIRST_COMPLETED)
                _active_waitset = set()
                for _t in _still:
                    _t.cancel()
                if _still:
                    await _appr_asyncio.gather(*_still, return_exceptions=True)
                if _off_t is not None and _off_t in _done:
                    # the card's checkbox cancelled the countdown for this card:
                    # keep waiting (abort-aware), no auto-approve
                    _appr_manual = True
                    _lg.info("[APPROVAL] card disabled the auto-approve countdown run=%s tool=%s",
                                run_id, name)
                    continue
                if _timer_t is not None and _timer_t in _done:
                    answer = ""  # countdown expired -> fail-closed DENY below (2026-10-03)
                    _rc.cleanup_pause(run_id)
                    break
                if _abort_t in _done and _wait_t not in _done:
                    _lg.warning("[APPROVAL] run aborted during pause (browser closed) — denying, run will stop")
                    _completed_wait = True
                    _pending_approvals.pop(run_id, None)
                    _rc.cleanup_pause(run_id)
                    await _safe_emit({"type": "agent_resumed"})
                    return ("DENY", _tool_error_response(
                        "ACTION_APPROVAL_DENIED",
                        "The run was aborted while waiting for approval (UI closed). "
                        "Do not continue this approach.",
                        tool=name ))
                answer = _rc._user_answers.pop(run_id, "")
                _rc.cleanup_pause(run_id)
                break
        else:
            answer = await _rc.wait_for_resume(run_id, timeout_s=_appr_wait_s)
        _completed_wait = True
    finally:
        if _active_waitset:
            _pending = [_t for _t in _active_waitset if not _t.done()]
            for _t in _pending:
                _t.cancel()
            if _pending:
                await _appr_asyncio.gather(*_pending, return_exceptions=True)
        _approval_auto_off_events.pop(str(run_id), None)
        _pending_approvals.pop(run_id, None)
        if not _completed_wait:
            _rc.cleanup_pause(run_id)
    await _safe_emit({"type": "agent_resumed"})
    # TIMEOUT DENY (2026-10-03): an empty answer can only come from the
    # timeout (the decide endpoint rejects empty answers);
    # wait_for_resume signals its own timeout as "[ask_user TIMEOUT: ...]".
    # With duo_action_approval_timeout_s > 0 an unanswered card DENIES this
    # call once (fail closed) - the model picks another approach and the
    # run cannot wedge. A late decision is discarded once (_approval_expired),
    # so a stale click can never approve the following gated call.
    _appr_timed_out = (not str(answer or "").strip()
                       or str(answer).startswith("[ask_user TIMEOUT"))
    if _appr_timed_out and _appr_to_s > 0:
        # FAIL CLOSED (2026-10-03 review): an unanswered card DENIES the
        # call once instead of approving it. The gate wait ends immediately
        # (no wedge - the model picks a different approach, same as an
        # abort), and the NEXT late decision is discarded once, so a stale
        # click can never approve the following gated call.
        _approval_expired[str(run_id)] = True
        _lg.warning("[APPROVAL] timeout after %ds run=%s tool=%s — denied once (fail closed)",
                    _appr_to_s, run_id, name)
        await _safe_emit({"type": "status",
                          "content": f"No user response for {name} within {_appr_to_s}s — call DENIED (fail closed)."})
        return ("DENY", _tool_error_response(
            "ACTION_APPROVAL_TIMEOUT",
            f"The approval card was not answered within {_appr_to_s}s and was "
            "denied automatically. Pick a different approach that does not "
            "need " + name + ", or ask the user to approve explicitly.",
            tool=name))
    # "1|please use fetch instead" -> decision + user note for the model
    _note = ""
    if "|" in str(answer):
        answer, _note = str(answer).split("|", 1)
        _note = _note.strip()
    decision = _parse_approval_answer(answer)
    _lg.info("[APPROVAL] decision=%s run=%s tool=%s note=%r (raw answer: %r)",
                decision, run_id, name, _note[:80], str(answer)[:60])
    if decision == "repo":
        _remember_repo_approval(workspace, name, args or {})
        if name in _WRITE_APPROVAL_TOOLS:
            _approval_free_pass[str(run_id)] = "write"
        if _note:
            return ("NOTE", _note)
        return None
    if decision == "input":
        # "send my input only": the tool does NOT run, the note goes back to
        # the model as the call's outcome so it can adjust and retry.
        return ("INPUT_ONLY", _note or "(empty)")
    if decision == "once":
        if name in _WRITE_APPROVAL_TOOLS and _wpath:
            _approval_once_paths.setdefault(_scope, set()).add(_wpath)
            if len(_approval_once_paths) > 64:
                _approval_once_paths.clear()
                _approval_once_paths[_scope] = {_wpath}
            _approval_free_pass[str(run_id)] = "write"
        if _note:
            return ("NOTE", _note)
        return None
    _deny_msg = (
        f"The user did not approve this {name} call (answer: {str(answer)[:60]!r}). "
        + (f"User message: {_note} " if _note else "")
        + f"Do not repeat the same call — pick a different approach that does not need {name}."
    )
    return ("DENY", _tool_error_response(
        "ACTION_APPROVAL_DENIED", _deny_msg, tool=name ))


async def _handle_ask_user(args: dict, workspace, workspace_lock) -> str:
    _gate = _ask_user_gate.get("open")
    question = args.get("question", "")
    _note_tool_use(_current_run_id.get(), "ask_user", "requested")
    import logging as _ask_diag_log
    _ask_diag_log.getLogger("hivemind.tools").info(
        "[ASK-DIAG] enter gate=%s run_id=%s qlen=%d",
        _gate, _current_run_id.get(), len(question or ""))

    def _save_project_state():
        try:
            _psv = _current_project_state.get()
            if _psv is not None:
                from context.project_state import ProjectStateManager
                ProjectStateManager().save(_psv)
        except Exception as _pps_err:
            import logging as _pps_log
            _pps_log.getLogger("hivemind.tools").warning(
                "[PROJECT] pre-pause save failed: %s", _pps_err)

    # GATE-RETIRED (2026-09-19): the throttled_autonomous / throttled_retries
    # branches never surfaced a UI (until_finished runs simply never asked —
    # live: no ask_user card was ever seen). ask_user now behaves 1:1 like
    # the approval gate: a real pause with a card in the chat. The governor
    # (max per 10 min + timeout auto-answer) stays as the runaway guard.

    run_id = _current_run_id.get()
    if not run_id:
        return _tool_error_response(
            "ASK_USER_NO_RUN_ID",
            "no run_id in context — ask_user requires an active run context.",
            tool="ask_user" )
    if _is_headless_run():
        _note_tool_use(run_id, "ask_user", "headless_skipped")
        return (
            "[ask_user: non-interactive (headless) run — no user available; "
            "proceed with best judgment]"
        )
    _emit = _tool_loop_emit.get(None)
    from infra import run_control
    from settings import load_settings as _gov_load_settings
    from infra.ask_user_governor import (
        get_run_config as _gov_config, record_ask_user as _gov_record,
        check_throttle as _gov_check, is_throttle_triggered as _gov_is_throttled,
        set_throttle_triggered as _gov_set_throttle, start_timeout as _gov_start_timeout,
        is_timeout_answer_sent as _gov_timeout_sent, cancel_timeout as _gov_cancel_timeout,
        AUTO_PROCEED_TIMEOUT_S as _gov_AUTO_PROCEED_TIMEOUT_S,
    )
    _gcfg = _gov_config(run_id)
    if _gcfg:
        _gov_record(run_id)
        _exceeded, _ask_count = _gov_check(run_id, _gcfg["max_per_10min"])
        if _exceeded and not _gov_is_throttled(run_id):
            _gov_set_throttle(run_id)
            _save_project_state()
            await run_control.initiate_pause(run_id, _gcfg["throttle_message"])
            if _emit:
                try:
                    await _emit({"type": "agent_throttled", "run_id": run_id,
                                 "question": question, "ask_user_count": _ask_count,
                                 "message": _gcfg["throttle_message"],
                                 "decision_id": run_control.get_decision_id(run_id)})
                    await _emit({"type": "status",
                                 "content": "\u26a0 Agent is asking too many questions \u2014 manual help required"})
                    try:
                        from infra.notify import notify_agent_needs_input
                        notify_agent_needs_input(str(run_id or ""), "Agent is asking too many questions")
                    except (ImportError, OSError, RuntimeError) as _e:
                        logger.debug("[TOOLS] ask_user throttle notify skipped: %s", _e)
                except Exception as _e:
                    logger.debug("[TOOLS] ask_user throttle emit skipped: %s", _e)
            _t_answer = await run_control.wait_for_resume(run_id, timeout_s=3600)
            if _emit:
                try:
                    await _emit({"type": "agent_resumed"})
                except Exception as _e:
                    logger.debug("[TOOLS] agent_resumed emit skipped: %s", _e)
            return _t_answer
    # PAUSE-FIRST (2026-09-19): register the pause BEFORE publishing the
    # question (same race as the approval gate — a fast answer must resolve
    # this pause, not fall into a dead route). The question goes into
    # _pending_approvals with kind "ask" so the UI poll re-renders the ask
    # card after a reload, exactly like the approval card.
    _save_project_state()
    await run_control.initiate_pause(run_id, question)
    _ask_decision_id = run_control.get_decision_id(run_id)
    _pending_approvals[str(run_id)] = {
        "kind": "ask", "tool": "ask_user",
        "preview": str(question or "")[:300],
        "question": str(question or ""),
        "decision_id": _ask_decision_id,
    }
    if _emit:
        try:
            await _emit({"type": "agent_asking", "question": question, "run_id": run_id,
                         "decision_id": _ask_decision_id})
            await _emit({"type": "status", "content": "Agent asks. Waiting for your answer\u2026"})
            try:
                from infra.notify import notify_agent_needs_input
                notify_agent_needs_input(str(run_id or ""), str(question or ""))
            except (ImportError, OSError, RuntimeError) as _e:
                logger.debug("[TOOLS] ask_user notify skipped: %s", _e)
        except Exception as _e:
            logger.debug("[TOOLS] ask_user emit skipped: %s", _e)
    # W2-3 (2026-11-07): governor timeout = engine-side safety net behind the
    # per-card "Auto 30s" timer. PRECEDENCE: until_finished keeps its
    # configured timeout (surprising an until-finished user with a 30 s
    # auto-answer would be worse than the old behavior); auto_proceed uses a
    # fixed 30 s matching the card label. The setting is re-read from the
    # CURRENT settings at QUESTION time (mtime-cached load_settings), so the
    # settings toggle applies mid-run without restarting the run; the
    # configure_run snapshot is only the fallback for a key missing on disk.
    _ask_timeout_used = 0
    if _gcfg:
        _auto_proceed_now = bool(_gov_load_settings().get(
            "ask_user_auto_proceed", bool(_gcfg.get("auto_proceed", False))))
        if _gcfg["until_finished"] and _gcfg["timeout_s"] > 0:
            _ask_timeout_used = _gcfg["timeout_s"]
        elif _auto_proceed_now:
            _ask_timeout_used = _gov_AUTO_PROCEED_TIMEOUT_S
        if _ask_timeout_used > 0:
            await _gov_start_timeout(run_id, _ask_timeout_used, _gcfg["auto_answer"])
    timeout = _pause_timeout_s.get()
    import logging as _ask_diag2, time as _ask_diag_t
    import asyncio as _ask_diag_ai
    _ask_diag2.getLogger("hivemind.tools").info(
        "[ASK-DIAG] pausing run_id=%s gate=%s qlen=%d pause_event_present=%s",
        run_id, _gate, len(question or ""),
        bool(run_control.get_question(run_id)),
    )
    _ask_t0 = _ask_diag_t.monotonic()
    try:
        answer = await run_control.wait_for_resume(run_id, timeout_s=timeout)
    except _ask_diag_ai.CancelledError:
        _ask_diag2.getLogger("hivemind.tools").warning(
            "[ASK-DIAG] wait_for_resume CANCELLED run_id=%s after %.1fs",
            run_id, _ask_diag_t.monotonic() - _ask_t0)
        raise
    except Exception as _ask_exc:
        _ask_diag2.getLogger("hivemind.tools").warning(
            "[ASK-DIAG] wait_for_resume ERROR run_id=%s: %s",
            run_id, _ask_exc)
        answer = ""
    finally:
        # W2-3: the question is resolved (normal return OR cancel/error) — kill
        # a still-pending governor timeout so a stale auto-answer cannot land
        # in a later pause of the same run.
        _gov_cancel_timeout(run_id)
        _pending_approvals.pop(str(run_id), None)
    _ask_diag2.getLogger("hivemind.tools").info(
        "[ASK-DIAG] resumed run_id=%s after %.1fs answer_len=%d",
        run_id, _ask_diag_t.monotonic() - _ask_t0, len(answer or ""))
    _note_tool_use(
        run_id, "ask_user",
        "paused_timeout"
        if not answer or not answer.strip() or str(answer).startswith("[ask_user")
        else "paused_answered",
    )
    if _gcfg and _ask_timeout_used > 0 and _gov_timeout_sent(run_id):
        if _emit:
            try:
                # W2-3: report the timeout actually used (30 s auto_proceed
                # or the configured until-finished timeout), not always the
                # configured value.
                await _emit({"type": "ask_user_timeout_reached", "run_id": run_id,
                             "timeout_seconds": _ask_timeout_used,
                             "auto_answer": answer})
            except Exception as _e:
                logger.debug("[TOOLS] ask_user_timeout emit skipped: %s", _e)
    if not answer or not answer.strip():
        answer = (
            f"[ask_user: no response after {timeout}s "
            f"\u2014 proceeding with best judgment]"
        )
    if _emit:
        try:
            await _emit({"type": "agent_resumed"})
        except Exception as _e:
            logger.debug("[TOOLS] agent_resumed emit skipped: %s", _e)
    return answer


try:  # MCP mode gate without an import cycle at module load
    from tools.definitions import MCP_TOOL_MODES as _MCP_TOOL_MODES
    from tools.definitions import mcp_allowed_in_mode as _mcp_allowed_in_mode
except (ImportError, AttributeError, TypeError):  # pragma: no cover
    _MCP_TOOL_MODES = frozenset()
    _mcp_allowed_in_mode = lambda _mode: False  # noqa: E731


_INLINE_TOOL_HANDLER_MAP = {
    "read_file": _inline_tool_read_file,
    "get_signatures": _inline_tool_get_signatures,
    "find_references": _inline_tool_find_references,
    "list_dir": _inline_tool_list_dir,
    "search_code": _inline_tool_search_code,
    "run_bash": _inline_tool_run_bash,
    "run_python": _inline_tool_run_python,
    "git_status": _inline_tool_git_status,
    "find_files": _inline_tool_find_files,
    "write_file": _inline_tool_write_file,
    "write_file_append": _inline_tool_write_file_append,
    "edit_file": _inline_tool_edit_file,
    "apply_patch": _inline_tool_apply_patch,
    "replace_lines": _inline_tool_replace_lines,
    "edit_ast": _inline_tool_edit_ast,
    "undo_last": _inline_tool_undo_last,
    "web_search": _inline_tool_web_search,
    "web_fetch": _inline_tool_web_fetch,
    "install_package": _inline_tool_install_package,
    "run_tests": _inline_tool_run_tests,
    "start_background": _inline_tool_start_background,
    "get_background_output": _inline_tool_get_background_output,
    "stop_background": _inline_tool_stop_background,
    "git_commit": _inline_tool_git_commit,
    "git_branch": _inline_tool_git_branch,
    "git_push": _inline_tool_git_push,
    "git_repo": _inline_tool_git_repo,
    "subagent_research": _inline_tool_subagent_research,
    "get_datetime": _inline_tool_get_datetime,
    "remember": _inline_tool_remember,
    "send_file": _inline_tool_send_file,
    "view_image": _inline_tool_view_image,
    "ask_user": _handle_ask_user,
    "task_complete": _inline_tool_task_complete,
    "browser": _browser_tool,
    # LSP-TOOLS (2026-10-31): language-server features (infra/lsp_client).
    # All read-only except lsp_rename/lsp_format (approval-gated).
    "lsp_status": _inline_tool_lsp_status,
    "lsp_diagnostics": _inline_tool_lsp_diagnostics,
    "lsp_definition": _inline_tool_lsp_definition,
    "lsp_references": _inline_tool_lsp_references,
    "lsp_hover": _inline_tool_lsp_hover,
    "lsp_symbols": _inline_tool_lsp_symbols,
    "lsp_workspace_symbols": _inline_tool_lsp_workspace_symbols,
    "lsp_code_actions": _inline_tool_lsp_code_actions,
    "lsp_rename": _inline_tool_lsp_rename,
    "lsp_format": _inline_tool_lsp_format,
}


# Every name ANY mode can offer (union over the mode allowlists + the web tools).
# Used to reject handlers that no mode exposes any more. Built lazily so an
# import cycle with tools.definitions cannot bite.
_OFFERED_TOOL_NAMES_UNION: set = set()


def _refresh_offered_tool_names() -> set:
    global _OFFERED_TOOL_NAMES_UNION
    try:
        from tools.definitions import _TOOL_MODE_ALLOWLISTS
        _u: set = set()
        for _names in _TOOL_MODE_ALLOWLISTS.values():
            _u |= set(_names or ())
        _u |= {"web_search", "web_fetch"}
        _OFFERED_TOOL_NAMES_UNION = _u
    except (ImportError, AttributeError, TypeError):
        pass
    return _OFFERED_TOOL_NAMES_UNION


_refresh_offered_tool_names()

# ── 2.9 CENTRAL ENFORCEMENT FUNNEL (2026-08-24) ─────────────────────────────
#
# Rules:
#   - Legitimate intra-module delegations (e.g. write_file → edit_file in
_dispatch_active_cv: _contextvars.ContextVar = _contextvars.ContextVar(
    "_dispatch_active", default=False
)



def _funnel_guard(name: str, fn):
    async def _guarded(args: dict, workspace: Path, workspace_lock: str | None) -> str:
        if not _dispatch_active_cv.get(False):
            return _tool_error_response(
                "FUNNEL_BYPASS_BLOCKED",
                f"Tool '{name}' was called outside the central dispatch funnel. "
                "All calls must go through tools.runner._run_inline_tool.",
                tool=name,
            )
        return await fn(args, workspace, workspace_lock)
    _guarded.__name__ = getattr(fn, "__name__", name)
    return _guarded


_INLINE_TOOL_HANDLER_MAP = {
    _name: _funnel_guard(_name, _fn)
    for _name, _fn in _INLINE_TOOL_HANDLER_MAP.items()
}


_DESTRUCTIVE_BASH_PATTERNS = [
    # PowerShell / Windows deletion aliases & flags
    r"Remove-Item\s.*-[Rr]ecurse.*-[Ff]orce",
    r"Remove-Item\s.*-[Ff]orce.*-[Rr]ecurse",
    r"\b(?:Remove-Item|ri|del|erase|rd|rmdir)\s+(?:[^|&;\n]*\s)?-r(?:e(?:c(?:u(?:r(?:s(?:e)?)?)?)?)?)?(?=\s|$|[;|&])",
    r"\brm\s+(?:[^|&;\n]*\s)?(?:-[a-z]*[rR][a-z]*|--recursive)\b",
    r"\bfind\b[^|&;\n]*\s-delete(?=\s|$|[;|&])",
    r"\bdel\s+/[Ff]\s+/[Ss]\s+/[Qq]\b",
    r"\bformat\s+[A-Za-z]:",
    r"\bdiskpart\b",
    # Git destructive
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*reset\s+(?:[^|&;\n]*\s)?--har(?:d)?\b",
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*push\s+(?:[^|&;\n]*\s)?(?:--force(?:-with-lease|-if-includes)?|-f)(?=\s|$|[;|&])",
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*push\b[^|&;\n]*\s\+\S+",
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*clean\s+(?:[^|&;\n]*\s)?(?:-[a-z]*f[a-z]*|--force)\b",
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*checkout\s+(?:[^|&;\n]*\s)?--\s+\S",
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*(?:checkout|switch)\s+(?:[^|&;\n]*\s)?(?:-f|--force|--discard-changes)(?=\s|$|[;|&])",
    # without "--": a file, or a second name after the commit. New branches (-b, -t) lose nothing.
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*checkout\s+(?!(?:[^|&;\n]*\s)?(?:-b|-t|--orphan|--track)\s)"
    r"(?:(?:[^|&;\n]*\s)?(?:\.{1,2}[\\/]*|:/|[^\s|&;]*\.(?:[a-z]\w{1,5}|[chr]))(?=\s|$|[;|&])"
    r"|[^\s|&;-]\S*[ \t]+(?!\d*[<>])[^\s|&;#-])",
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*restore\b(?![^|&;\n]*--staged\b)",
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*restore\b[^|&;\n]*--worktree\b",
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*stash\s+(?:drop|clear)\b",
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*branch\b[^|&;\n]*(?:--delete[^|&;\n]*--force|--force[^|&;\n]*--delete)\b",
    # Disk / mirror / system / cron destructive
    r"\bdd\b[^|&;\n]*\bof=",
    r"\bwipefs\b",
    r"(?:^|[;&|]\s*|\bsudo\s+)(?:poweroff|reboot|halt)(?=\s|$|[;|&])",
    r"\bsystemctl\s+(?:poweroff|reboot|halt)\b",
    r"\bcrontab\b[^|&;\n]*\s-[a-z]*r[a-z]*(?=\s|$|[;|&])",
    r"\brsync\b[^|&;\n]*\s--delete(?:-[a-z]+)?(?=\s|$|[;|&])",
    # SQL destructive
    r"\bDROP\s+TABLE\b",
    r"\bDROP\s+DATABASE\b",
    r"\bTRUNCATE\s+TABLE\b",
    # System
    r"\bStop-Computer\b",
    r"\bRestart-Computer\b",
    r"(?:^|[;&|]\s*|\bsudo\s+)shutdown(?:\.exe)?(?=\s|$|[;|&])",
    r"\btaskkill\b",
    # Permission changes
    r"\bicacls\b",
    r"\bcacls\b",
    # Network/registry
    r"\bSet-ItemProperty\b",
    r"\bNew-ItemProperty\b",
    r"\breg\s+(add|delete)\b",
    # T1 (audit r2): coverage gaps - the old list required exact flag
    # ORDER and specific drives, so rd /s /q D:\.., del /s, Remove-Item
    # -Recurse (no -Force), download cradles and scheduled-task
    # persistence all passed ungated.
    r"\b(rd|rmdir)\s+[^|&;]*\/[sS]",
    r"\b(del|erase)\s+[^|&;]*\/[sS]",
    r"\bRemove-Item\s+.*-[Rr]ecurse",
    # R3: bare "iex" false-positived on the Elixir REPL - require
    # invocation context (paren or quote); pipe cradles stay covered
    # by their own patterns.
    r"\bInvoke-Expression\b",
    r"\biex\s*[(\x27\"]",
    r"\bschtasks\s+\/(create|change|delete)",
    r"(curl|wget|iwr|Invoke-WebRequest)[^|;]*\|\s*(iex|Invoke-Expression|sh|bash|powershell)",
    r"\|\s*(iex|Invoke-Expression)\b",
]
# CHMOD-GATE-SCOPE (2026-09-19): 'chmod +x script.sh' is routine under POSIX
# and Git Bash; POSIX rules gate recursive/removal chmods, while Windows
# PowerShell-only keeps the stricter pattern.
_CHMOD_POSIX_PATTERNS = (
    r"\bchmod\s+(-R|--recursive)\b",
    r"\bchmod\s+(-R\s+)?-[rwx]",
)
_CHMOD_WIN_PATTERNS = (
    r"\bchmod\s+[-+]\w",
)


_DESTRUCTIVE_BASH_PATTERNS_CS = [
    # Case-sensitive flags where lowercase is routine (-d = safe merged branch delete).
    r"\bgit\s+(?:-(?:[cC]|-git-dir|-work-tree|-namespace)\s+\S+\s+|-\S+\s+)*branch\b[^|&;\n]*\s-(?:D|f\w*d|d\w*f)(?=\s|$|[;|&])",
]

_DESTRUCTIVE_BASH_RE_CS = tuple((p, re.compile(p)) for p in _DESTRUCTIVE_BASH_PATTERNS_CS)
_DESTRUCTIVE_BASH_RE_CI = tuple((p, re.compile(p, re.IGNORECASE)) for p in _DESTRUCTIVE_BASH_PATTERNS)
_CHMOD_POSIX_RE = tuple((p, re.compile(p, re.IGNORECASE)) for p in _CHMOD_POSIX_PATTERNS)
_CHMOD_WIN_RE = tuple((p, re.compile(p, re.IGNORECASE)) for p in _CHMOD_WIN_PATTERNS)


def _chmod_is_posix_mode() -> bool:
    if os.name != "nt":
        return True
    try:
        from tools.handlers.exec_tools import _run_bash_shell_mode
        return _run_bash_shell_mode() == "bash"
    except (ImportError, AttributeError):
        return False


def _is_destructive_bash(cmd: str) -> str | None:
    """Return matching pattern description if command is destructive, else None."""
    _cmd_raw = str(cmd)
    for _pat, _rx in _DESTRUCTIVE_BASH_RE_CS:
        if _rx.search(_cmd_raw):
            return _pat
    _cmd_lower = _cmd_raw.lower()
    _chmod_pats = _CHMOD_POSIX_RE if _chmod_is_posix_mode() else _CHMOD_WIN_RE
    for _pat, _rx in (*_DESTRUCTIVE_BASH_RE_CI, *_chmod_pats):
        if _rx.search(_cmd_lower):
            return _pat
    return None


_DESTRUCTIVE_PYTHON_PATTERNS = [
    # GATE-SCOPE FIX (2026-10-15): the list used to gate ROUTINE code -
    # subprocess.run (every generated test script), requests.post/httpx
    # (any API smoke test), shutil.move (workspace file management),
    # ctypes/socket, and eval/exec/compile/__import__ (metaprogramming that
    # adds nothing the run_python call itself does not already allow). The
    # model kept getting asked for confirmation on harmless python runs
    # (live loop). Narrowed to what is destructive PER SE: raw shell
    # escape, file deletion, absolute-path open, registry writes.
    # Shell/system access
    r"\bos\.system\s*\(",
    r"\bos\.popen\s*\(",
    r"\bcommands\.(getoutput|getstatusoutput)\s*\(",
    # Destructive on the file system
    r"\bshutil\.rmtree\s*\(",
    r"\bos\.remove\s*\(",
    r"\bos\.unlink\s*\(",
    r"\bos\.rmdir\s*\(",
    r"\bos\.renames\s*\(",
    r"\.unlink\s*\(",
    r"\.rmdir\s*\(",
    r"\bwinreg\.(CreateKey|DeleteKey|SetValue)\s*\(",
]

_DESTRUCTIVE_PYTHON_RE = tuple((p, re.compile(p)) for p in _DESTRUCTIVE_PYTHON_PATTERNS)

# An absolute-path open is only destructive when it WRITES. The old blanket
# pattern gated read-only snippets like open('C:/x/script.js', 'r') and made
# the model ask for confirmation on harmless file inspection.
_ABS_OPEN_CALL = re.compile(
    r"\bopen\s*\(\s*(['\"])(?P<path>(?:/|[A-Za-z]:[/\\]|~|\.\.)[^'\"\n]*)"
    r"\1(?P<args>.*?)\)", re.DOTALL)
_ABS_PATHLIB_WRITE = re.compile(
    r"\bPath\s*\(\s*(['\"])(?:/|[A-Za-z]:[/\\]|~|\.\.)[^'\"\n]*\1\s*\)\s*\.write_(?:text|bytes)\s*\(")
_OPEN_WRITE_MODE = re.compile(
    r"(?:\bmode\s*=\s*)?(['\"])(?P<mode>[rbt]*[wax+][rbt+]*)\1", re.IGNORECASE)


def _absolute_open_write(code: str) -> bool:
    """True when code opens an absolute path in a write/append mode."""
    for _m in _ABS_OPEN_CALL.finditer(str(code)):
        _args = _m.group("args") or ""
        for _mm in _OPEN_WRITE_MODE.finditer(_args):
            _mode = (_mm.group("mode") or "").lower()
            if any(_c in _mode for _c in ("w", "a", "x", "+")):
                return True
    return False


def _is_destructive_python(code: str) -> str | None:
    """Return matching pattern if Python code contains destructive patterns."""
    _code = str(code)
    for _pat, _rx in _DESTRUCTIVE_PYTHON_RE:
        if _rx.search(_code):
            return _pat
    if _ABS_PATHLIB_WRITE.search(_code):
        return "absolute-path Path.write_text/write_bytes"
    if _absolute_open_write(_code):
        return "absolute-path open in write/append mode"
    return None


def _describe_destructive_reason(tool: str, matched: str) -> str:
    """Translate an internal destructive pattern into a concise plain-English reason."""
    m = str(matched or "").lower()
    if "checkout" in m or "restore" in m:
        return "Discards uncommitted file changes (git checkout/restore)"
    if "reset" in m and "har" in m:
        return "Hard-resets git history and discards uncommitted changes"
    if "push" in m:
        return "Force-pushes and rewrites remote git history"
    if "clean" in m:
        return "Permanently deletes untracked files (git clean)"
    if "stash" in m:
        return "Permanently removes stashed changes (git stash drop/clear)"
    if "branch" in m:
        return "Force-deletes a git branch (git branch -D)"
    if any(k in m for k in ("rmtree", "remove-item", "-delete", "rmdir", "rd|", "del|", "rm\\s")):
        return "Recursively deletes files or directories"
    if any(k in m for k in ("os\\.remove", "os\\.unlink", "os\\.rmdir", "os\\.renames", "\\.unlink", "\\.rmdir")):
        return "Deletes files or directories from Python"
    if any(k in m for k in ("os\\.system", "os\\.popen", "commands\\.")):
        return "Runs a raw system shell command from Python"
    if "absolute-path" in m:
        return "Writes to an absolute path outside the relative workspace"
    if any(k in m for k in ("drop\\s+table", "drop\\s+database", "truncate\\s+table")):
        return "Destructive SQL statement (DROP/TRUNCATE)"
    if any(k in m for k in ("shutdown", "stop-computer", "restart-computer", "poweroff", "reboot")):
        return "Shuts down or restarts the system"
    if "taskkill" in m:
        return "Force-terminates running processes (taskkill)"
    if any(k in m for k in ("format", "diskpart", "wipefs", "\\bdd\\b")):
        return "Low-level disk or partition write/format"
    if any(k in m for k in ("chmod", "icacls", "cacls")):
        return "Modifies file or directory permissions"
    if any(k in m for k in ("winreg", "reg\\s", "itemproperty")):
        return "Modifies Windows registry or system properties"
    if any(k in m for k in ("invoke-expression", "\\biex", "curl", "wget", "invoke-webrequest")):
        return "Executes downloaded or dynamic shell code"
    if any(k in m for k in ("schtasks", "crontab")):
        return "Modifies scheduled tasks or cron jobs"
    if "rsync" in m:
        return "Deletes destination files missing from source (rsync --delete)"
    return "Matches a destructive command safety rule"


def _destructive_gate_timeout_s() -> int:
    """Effective wait for an unanswered destructive-gate card (seconds).

    The legacy base is the run's pause timeout (600 s). An optional positive
    cap shortens that wait; it can never extend it. Precedence:
    HIVEMIND_DESTRUCTIVE_GATE_TIMEOUT_S env > duo_destructive_gate_timeout_s
    setting > legacy base. 0/invalid values mean "no cap".
    """
    try:
        _base = int(_pause_timeout_s.get())
    except (TypeError, ValueError):
        _base = 600
    if _base < 0:
        _base = 0
    _cap = 0
    _env_raw = str(os.environ.get("HIVEMIND_DESTRUCTIVE_GATE_TIMEOUT_S", "") or "").strip()
    if _env_raw:
        try:
            _cap = int(_env_raw)
        except ValueError:
            _cap = 0
    if _cap <= 0:
        try:
            from core.state import settings as _ws_settings
            _cap = int(_ws_settings.get("duo_destructive_gate_timeout_s", 0) or 0)
        except (ImportError, AttributeError, TypeError, ValueError):
            _cap = 0
    return min(_base, _cap) if _cap > 0 else _base


async def _destructive_gate(name: str, args: dict) -> str | None:

    _destructive = False
    _reason = ""
    _details = ""

    if name == "run_python":
        _code = str(args.get("code", "") or args.get("source", ""))
        _matched = _is_destructive_python(_code)
        if _matched:
            _destructive = True
            _reason = _describe_destructive_reason(name, _matched)
            _details = _code[:1200] + (" … [truncated]" if len(_code) > 1200 else "")
    elif name in ("run_bash", "start_background"):
        # AUDIT 2026-10-17: start_background runs the same kind of shell command
        # as run_bash (and with the approval gate off it ran unchecked). Same
        # destructive-pattern check, same model-facing refusal.
        _cmd = str(args.get("cmd", "") or args.get("command", ""))
        _matched = _is_destructive_bash(_cmd)
        if _matched:
            _destructive = True
            _reason = _describe_destructive_reason(name, _matched)
            _details = _cmd[:1200] + (" … [truncated]" if len(_cmd) > 1200 else "")
    elif bool(name) and name.startswith("mcp_"):
        # I5 (2026-10-31 audit): MCP tool args reached the external server
        # unfiltered. Many MCP tools wrap a shell or a file API, so a string
        # arg can carry the same destructive payload run_bash would be gated
        # on. Scan the string values with the bash patterns (bounded blob,
        # keys excluded) so such a call needs the same confirmation — and on
        # the contextless /internal/tool/exec path (no run_id) it is denied
        # outright, exactly like run_bash on that path.
        _blob = " | ".join(str(v) for v in (args or {}).values()
                           if isinstance(v, str))[:2000]
        _matched = _is_destructive_bash(_blob)
        if _matched:
            _destructive = True
            _reason = _describe_destructive_reason(name, _matched)
            _details = _blob[:1200] + (" … [truncated]" if len(_blob) > 1200 else "")

    if not _destructive:
        return None

    # B8: never log or show a credential-shaped value.
    _details = _redact_secret_text(_details)

    run_id = _current_run_id.get()
    if not run_id:
        import logging as _dgl
        _note_tool_use("", "destructive_gate", "no_run_id")
        _dgl.getLogger("hivemind.tools").warning(
            "[GATE] Destructive action without run_id: %s — %s | cmd=%s",
            name, _reason, _details,
        )
        return _tool_error_response(
            "GATE_NO_RUN_ID",
            f"[DESTRUCTIVE GATE] {_reason}. No run_id — action denied.",
            tool=name, details={"reason": _reason, "cmd": _details},
        )

    if _is_headless_run():
        import logging as _dgl_hl
        _note_tool_use(run_id, "destructive_gate", "headless_denied")
        _dgl_hl.getLogger("hivemind.tools").warning(
            "[GATE] Destructive action NOT EXECUTED (headless): %s — cmd=%s",
            name, _details,
        )
        return (
            f"[DESTRUCTIVE GATE: DECLINED] Non-interactive (headless) run — "
            f"no user is available to confirm ({_reason}). The command was NOT "
            f"executed. Try a less destructive alternative."
        )

    from infra import run_control
    _emit = _tool_loop_emit.get(None)
    _question = (
        f"[DESTRUCTIVE GATE] {name} requires confirmation:\n"
        f"{_details}\n\n"
        f"Reason: {_reason}\n\n"
        f"Reply with 'yes' to confirm or 'no' to decline."
    )

    _timeout = _destructive_gate_timeout_s()
    await run_control.initiate_pause(run_id, _question)
    _decision_id = run_control.get_decision_id(run_id)
    # DESTRUCTIVE-CARD (2026-09-19): publish the pause like the approval gate
    # does (kind "ask"), or /approval/pending reports nothing and neither the
    # UI nor an automation can answer — the run then sits silent for the full
    # pause timeout and the action is declined without the user ever seeing
    # a question. Register the pause and pending card BEFORE emitting the SSE
    # event so immediate readers always observe both pause state and decision_id.
    _pending_approvals[str(run_id)] = {
        "kind": "ask",
        "tool": name,
        "preview": str(_details)[:300],
        "question": str(_question),
        "decision_id": _decision_id,
        "destructive": True,
        "destructive_reason": _reason,
        "destructive_cmd": _details,
    }
    try:
        if _emit:
            try:
                await _emit({
                    "type": "agent_asking",
                    "question": _question,
                    "run_id": run_id,
                    "decision_id": _decision_id,
                    "tool": name,
                    "destructive": True,
                    "destructive_reason": _reason,
                    "destructive_cmd": _details,
                })
                await _emit({"type": "status", "content": "Destructive action requires confirmation..."})
            except Exception as _e:
                logger.debug("[TOOLS] destructive-gate emit skipped: %s", _e)
        _answer = await run_control.wait_for_resume(run_id, timeout_s=_timeout)
    finally:
        _pending_approvals.pop(str(run_id), None)

    if _emit:
        try:
            await _emit({"type": "agent_resumed"})
        except Exception as _e:
            logger.debug("[TOOLS] agent_resumed emit skipped: %s", _e)

    _answer_lower = _answer.strip().lower() if isinstance(_answer, str) else ""
    _answer_head = _answer.split("|", 1)[0].strip().lower() if isinstance(_answer, str) else ""
    # "1"/"approve": the ask card may be answered with the approval buttons
    # ("approve once", possibly with "|note") — treat those as confirmation.
    if _answer_head in ("ja", "yes", "y", "ok", "ausfuehren", "execute", "go",
                        "confirm", "1", "approve", "once", "einmal"):
        import logging as _dgl3
        _dgl3.getLogger("hivemind.tools").info(
            "[GATE] Destructive action CONFIRMED: %s — %s | cmd=%s",
            name, _reason, _details,
        )
        _note_tool_use(run_id, "destructive_gate", "confirmed")
        return None  # confirmed → execute

    # Internal classification (log/level only) — the returned model text
    # stays byte-identical to the existing template in all deny cases.
    import logging as _dgl_gate
    _reason_kind = "declined"
    _log_level = _dgl_gate.INFO
    if not isinstance(_answer, str) or not _answer.strip():
        _reason_kind = "empty_answer"
        _log_level = _dgl_gate.WARNING
    elif _answer_lower.startswith("[ask_user aborted"):
        _reason_kind = "aborted"
        _log_level = _dgl_gate.WARNING
    elif _answer_lower.startswith("[ask_user timeout"):
        _reason_kind = "timeout"
        _log_level = _dgl_gate.WARNING
    elif _answer_lower.startswith("[ask_user error"):
        _reason_kind = "no_pause_event"
        _log_level = _dgl_gate.WARNING

    if _log_level >= _dgl_gate.WARNING:
        _dgl_gate.getLogger("hivemind.tools").log(
            _log_level,
            "[GATE] Destructive action NOT EXECUTED (%s): %s — cmd=%s",
            _reason_kind, name, _details,
        )
    else:
        _dgl_gate.getLogger("hivemind.tools").info(
            "[GATE] Destructive action DECLINED: %s — answer=%s | cmd=%s",
            name, _answer, _details,
        )
    _note_tool_use(run_id, "destructive_gate", _reason_kind)
    return (
        f"[DESTRUCTIVE GATE: DECLINED] The action was declined by the user: "
        f"'{_answer}'. The command was NOT executed. "
        f"Try a less destructive alternative."
    )


def _prepare_inline_call(
    name: str,
    tool_mode: str | None,
    include_websearch: bool,
    include_git: bool | None,
) -> tuple[str | None, set, set, set]:
    """Seed run ContextVars and validate mode/MCP/phone restrictions for inline tools."""
    if _is_external_dispatch():
        _seed_external_budgets()

    _read_set = _files_read_in_run.get(None)
    if _read_set is None:
        _read_set = set()
        _files_read_in_run.set(_read_set)

    # ANY-READ-SET (2026-08-19): separate from the SKIP set — see the declaration above.
    _any_read_set = _files_seen_in_run.get(None)
    if _any_read_set is None:
        _any_read_set = set()
        _files_seen_in_run.set(_any_read_set)

    # WRITTEN-SET (2026-08-21): write targets owned by the session — see the declaration.
    _written_set = _files_written_in_run.get(None)
    if _written_set is None:
        _written_set = set()
        _files_written_in_run.set(_written_set)

    # Phone restriction (2026-10-05 UI toggle telegram_phone_restricted):
    # ONE choke point for every mode/phase — anything outside the safe set
    # (read-only + web + dialog) is rejected before mode/MCP/read-guard checks.
    if _tools_restricted_run.get() and name not in _PHONE_SAFE_TOOLS:
        _err = _tool_error_response(
            "PHONE_RESTRICTED",
            f"Tool '{name}' is blocked: phone runs are restricted to web "
            "+ read-only tools (UI toggle 'Restrict phone runs').",
            tool=name,
            mode=str(tool_mode or ""),
            details={"allowed_tools": sorted(_PHONE_SAFE_TOOLS)})
        return _err, _read_set, _any_read_set, _written_set
    if (tool_mode and bool(name) and name.startswith("mcp_")
            and not _mcp_allowed_in_mode(tool_mode)):
        _err = _tool_error_response(
            "TOOL_NOT_ALLOWED",
            f"Tool '{name}' is an MCP tool and mode '{tool_mode}' has no MCP "
            f"access. Modes with MCP access: {', '.join(sorted(_MCP_TOOL_MODES))}.",
            tool=name, mode=tool_mode)
        return _err, _read_set, _any_read_set, _written_set
    if tool_mode and not (bool(name) and name.startswith("mcp_")):
        _eff_git = include_git
        _eff_sub = None
        _snap_opt = _run_settings_snapshot.get(None)
        _snap_dict = _snap_opt if isinstance(_snap_opt, dict) and _snap_opt else None
        try:
            from tools.definitions import git_tools_enabled as _gte, subagent_tools_enabled as _ste
            if _eff_git is None:
                _eff_git = _gte(_snap_dict)
            _eff_sub = _ste(_snap_dict)
        except (ImportError, AttributeError, TypeError):
            _eff_sub = None
        _allowed = _tool_names_for_mode(tool_mode, include_websearch=include_websearch,
                                        include_git=_eff_git, include_subagent=_eff_sub)
        if name not in _allowed:
            _err = _tool_error_response(
                "TOOL_NOT_ALLOWED",
                f"Tool '{name}' is not allowed in mode '{tool_mode}'.",
                tool=name,
                mode=tool_mode ,
                details={"allowed_tools": sorted(_allowed)})
            return _err, _read_set, _any_read_set, _written_set

    return None, _read_set, _any_read_set, _written_set


def _signature(fp: Path) -> tuple[int, int] | None:
    try:
        st = fp.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def note_lines_read(fp: Path, key: str, first: int, last: int, total: int) -> None:
    """The model saw these lines of the file as it is now."""
    now = _signature(fp)
    known, unseen = _known_files.get(key, (None, []))
    if known != now:
        unseen = [(1, total)]
    _known_files[key] = now, [(a, b) for lo, hi in unseen
                              for a, b in ((lo, min(hi, first - 1)), (max(lo, last + 1), hi)) if a <= b]


def _enforce_read_write_guards(
    name: str,
    args: dict,
    workspace: Path,
    tool_mode: str | None,
    _read_set: set,
    _any_read_set: set,
    _written_set: set,
    workspace_lock: str | None = None,
) -> str | None:
    """Enforce read-before-edit, redundant read, MCP-enable, dead-tool, and missing path guards."""
    from utils.file import _inline_check_workspace as _ws_guard_check

    if name in ("edit_file", "patch_file", "write_file", "write_file_append",
                "replace_lines", "edit_ast", "lsp_format") and "path" in args:
        raw_path = args["path"]
        # T5 (audit r2): build the probe via the SAME MSYS-stripping
        # resolver the handler uses - '/C:/x' used to probe a phantom
        # 'workspace//C:/x' (never exists) and both read/write guards
        # silently skipped for in-workspace files.
        _fp_check = Path(_inline_resolve_path(workspace, raw_path))  # R3: Path in, Path out
        try:
            _fp_check = _fp_check.resolve()
        except (OSError, RuntimeError, ValueError) as _e:
            logger.debug("[TOOLS] path resolve skipped for %s: %s", _fp_check, _e)
        # Containment/secret/protected check MUST run before .exists() so
        # out-of-workspace or secret paths never leak existence via READ_REQUIRED.
        _ws_guard_err = _ws_guard_check(_fp_check, workspace_lock, name)
        if _ws_guard_err:
            return _ws_guard_err
        _target = _normalize_tool_path(str(_fp_check), workspace)
        _ctx_set = _files_in_context.get(None)
        _in_context = bool(_ctx_set and _target in _ctx_set)
        # WRITE-GUARD-RELAX (2026-09-02): the read-before-write guard stops blind
        # overwrites in the direct chat. The agentic/duo coder (duo_full) is an
        # explicit full-access coding agent working in the workspace — blocking
        # write_file/edit_file on existing files there produced red errors and
        # empty diffs ("Waiting for coder output.").
        _guard_active = (not _is_external_dispatch() and _read_guard_enabled()
                         and (tool_mode or "") not in ("duo_full", "duo_core", "duo_lean"))
        if _guard_active and _fp_check.exists() and _target not in _read_set and _target not in _any_read_set and _target not in _written_set and not _in_context:
            if name == "write_file":
                return _normalize_meta_paths(
                    f"[TOOL_ERROR: READ_REQUIRED]\n"
                    f"Action: write_file BLOCKED on '{raw_path}'\n"
                    f"Reason: File has not been read in this session.\n"
                    f"Fix: Call read_file('{raw_path}') first, then use edit_file to modify it.\n"
                    f"Note: Read existing files with read_file first (prefer edit_file for "
                    f"targeted changes, or write_file after reading for a full rewrite)."
                )
            return _normalize_meta_paths(
                f"[TOOL_ERROR: READ_REQUIRED]\n"
                f"Action: {name} BLOCKED on '{raw_path}'\n"
                f"Reason: File has not been read in this session.\n"
                f"Fix: Call read_file('{raw_path}') first, then retry {name}."
            )
        # A full rewrite would drop what changed after the model read the file
        # (by the user, a formatter ...) and the lines it never saw.
        # allow_overwrite does not lift this: it is about dropped symbols.
        _rewrite_guard = name == "write_file" and _fp_check.exists() and (
            _guard_active or ((tool_mode or "") in ("duo_full", "duo_core", "duo_lean")
                              and _write_guard_enabled()))
        _known, _unseen = _known_files.get(_target, (None, []))
        if _rewrite_guard and _known and _known != _signature(_fp_check):
            return _normalize_meta_paths(
                f"[TOOL_ERROR: READ_REQUIRED]\n"
                f"Action: write_file BLOCKED on '{raw_path}'\n"
                f"Reason: The file has changed since you read it.\n"
                f"Fix: Call read_file('{raw_path}') again and keep those changes."
            )
        if _rewrite_guard and _unseen and not _in_context:
            _first, _last = _unseen[0]
            return _normalize_meta_paths(
                f"[TOOL_ERROR: READ_REQUIRED]\n"
                f"Action: write_file BLOCKED on '{raw_path}'\n"
                f"Reason: You have not seen lines {_first}-{_last} of this file, a full rewrite would drop them.\n"
                f"Fix: Change the part you know with edit_file, or read the rest first: "
                f"read_file('{raw_path}', start_line={_first}, end_line={_last})."
            )
        # WRITE-GUARD duo_full (2026-09-06): re-enabled ONLY for the destructive
        # alias write_file on an existing file never seen in this run. The
        # original RELAX (2026-09-02) blocked write_file AND edit_file in
        # general → red errors/empty diffs on legitimate full rewrites; that is
        # NOT reproduced here: edit_file/patch_file (SEARCH/REPLACE) and full
        # rewrites AFTER a read_file stay free in duo_full.
        # Allow paths (all Python run-state, compression-proof):
        #   - _read_set / _any_read_set  = file read in this run
        #     (_any_read_set survives full compression, since only _read_set is
        #     pruned — like the error rollup, no reliance on message history)
        #   - _written_set               = file created by the run itself
        #   - _in_context                = real pre-explore content in context
        #   - allow_overwrite            = explicit escape hatch
        if (
            (tool_mode or "") in ("duo_full", "duo_core", "duo_lean")
            and name == "write_file"
            and _fp_check.exists()
            and not args.get("allow_overwrite")
            and _target not in _read_set
            and _target not in _any_read_set
            and _target not in _written_set
            and not _in_context
            and _write_guard_enabled()
        ):
            return _normalize_meta_paths(
                f"[TOOL_ERROR: READ_REQUIRED]\n"
                f"Action: write_file BLOCKED on '{raw_path}'\n"
                f"Reason: The file already exists and was not read in this session "
                f"(only a symbol index may have been in context — not its content).\n"
                f"Fix: Call read_file('{raw_path}') first, then modify it with "
                f"edit_file(path, old_text, new_text) or apply_patch.\n"
                f"Note: Read existing files with read_file first (prefer edit_file for "
                f"targeted changes, or write_file after reading for a full rewrite)."
            )
    elif name == "apply_patch" and (args.get("patch") or args.get("diff")):
        _guard_active_ap = (not _is_external_dispatch() and _read_guard_enabled()
                            and (tool_mode or "") not in ("duo_full", "duo_core", "duo_lean"))
        if _guard_active_ap:
            from tools.patch_diff import patch_targets as _patch_targets_guard
            _ctx_set_ap = _files_in_context.get(None)
            _ap_guard_txt = str(args.get("patch") or args.get("diff") or "")
            for _ap_raw in _patch_targets_guard(_ap_guard_txt, include_new=False):
                _ap_fp = Path(_inline_resolve_path(workspace, _ap_raw))
                try:
                    _ap_fp = _ap_fp.resolve()
                except (OSError, RuntimeError, ValueError):
                    _ap_fp = _ap_fp
                _ap_ws_err = _ws_guard_check(_ap_fp, workspace_lock, "apply_patch")
                if _ap_ws_err:
                    return _ap_ws_err
                _ap_target = _normalize_tool_path(str(_ap_fp), workspace)
                _ap_in_ctx = bool(_ctx_set_ap and _ap_target in _ctx_set_ap)
                if (_ap_fp.exists() and _ap_target not in _read_set
                        and _ap_target not in _any_read_set
                        and _ap_target not in _written_set
                        and not _ap_in_ctx):
                    return _normalize_meta_paths(
                        f"[TOOL_ERROR: READ_REQUIRED]\n"
                        f"Action: apply_patch BLOCKED on '{_ap_raw}'\n"
                        f"Reason: File has not been read in this session.\n"
                        f"Fix: Call read_file('{_ap_raw}') first, then retry apply_patch."
                    )

    _is_batch_read_post = False
    if name == "read_file" and isinstance(args.get("paths"), list) and len(args.get("paths") or []) > 0:
        from tools.handlers.file_ops import normalize_batch_read_paths as _norm_brp
        _is_batch_read_post, _merged_brp = _norm_brp(args)
        if not _is_batch_read_post and _merged_brp:
            args["path"] = _merged_brp[0]
    if name == "read_file" and "path" in args and not _is_batch_read_post:
        _rp_str = _normalize_tool_path(args["path"], workspace)
        _ctx_set = _files_in_context.get(None)
        if _ctx_set and _rp_str in _ctx_set:
            import logging as _logging
            _logging.getLogger("hivemind.tools").debug(
                "[HINT-LOG] file=%s in_pre_explore_context=True read_allowed=True",
                _rp_str
            )
        if _rp_str in _read_set and not args.get("start_line") and not args.get("end_line"):
            _skip_stale = False
            _prev_sig = _read_signatures.get(_rp_str)
            if _prev_sig is not None:
                try:
                    _cur_fp = _inline_resolve_path(workspace, args["path"])
                    _cur_st = _cur_fp.stat()
                    if (_cur_st.st_mtime_ns, _cur_st.st_size) != _prev_sig:
                        _skip_stale = True
                except OSError:
                    _skip_stale = True
            if _skip_stale:
                _read_set.discard(_rp_str)
            else:
                _skip_msg = _normalize_meta_paths(
                    f"[SKIP: '{args.get('path')}' already read in this session. "
                    f"The full content is in your context above. "
                    f"Do NOT call read_file on this path again. "
                    f"Use the content already in context instead of re-reading.]"
                )
                _record_read_file_stat(_rp_str, len(_skip_msg))
                return _skip_msg

    # DEAD-NAME GUARD (audit 2026-10-17): a handler that exists but is offered by
    # NO mode (today: patch_file) was still reachable in the duo path - the model
    # only has to name it. Reject names outside every mode's allowlist, so a
    # legacy handler can never be resurrected by a hallucinated call. Internal
    # delegations (write_file -> edit_file) stay untouched: those names are
    # offered.
    _is_mcp_tool = bool(name) and name.startswith("mcp_")
    if _is_mcp_tool:
        # MCP-CLIENT (beta, 2026-10-26): the tool names are dynamic, so they
        # are not part of any static mode allowlist. Accept them only while the
        # client is enabled; the phone gate above still blocks phone runs.
        try:
            from infra import mcp_client as _mcp_mod
            if not _mcp_mod.enabled():
                _err = _tool_error_response(
                    "MCP_DISABLED",
                    f"Tool '{name}' belongs to an MCP server, but the MCP client "
                    f"is disabled (settings: mcp_client_enabled).",
                    tool=name)
                return _err
        except (ImportError, AttributeError, TypeError):
            pass
    if name and name not in _OFFERED_TOOL_NAMES_UNION and not _is_mcp_tool:
        import logging as _lg_dead_mod
        _lg_dead = _lg_dead_mod.getLogger("hivemind.tools")
        _lg_dead.warning("[TOOL-DEAD] '%s' is not offered by any tool mode - rejected",
                         name)
        _err = _tool_error_response(
            "TOOL_NOT_FOUND",
            f"Unknown tool '{name}'. Use one of the tools that are available in "
            f"this run.",
            tool=name, mode=str(tool_mode or ""))
        return _err
    # A path that does not exist is never replaced by a similar one: the model
    # would work with the content of another file.
    if name in ("read_file", "get_signatures", "search_code") and args.get("path") and not _is_batch_read_post:
        requested = str(args["path"])
        try:
            _missing = not _inline_resolve_path(workspace, requested).exists()
        except (OSError, ValueError, TypeError):
            _missing = False
        _similar = _fuzzy_resolve_path(requested, str(workspace)) if _missing else None
        if _similar:
            return _normalize_meta_paths(_tool_error_response(
                "FILE_NOT_FOUND",
                f"'{requested}' does not exist. Did you mean '{_similar}'?",
                tool=name))
    return None


async def _post_dispatch_inline_hooks(
    name: str,
    args: dict,
    workspace: Path,
    workspace_lock: str | None,
    _result: str,
    _appr_note: str,
    _write_existed_before: bool,
    _ap_existed_before: set[str],
    _read_set: set,
    _any_read_set: set,
    _written_set: set,
) -> str:
    """Apply taint wrapping, approval notes, read/write/bash/ProjectState tracking, and path normalization."""
    # TAINT-WRAP (2026-11-02): web/MCP/browser results are marked as data
    # and the source is recorded (see tools/taint.py). Approval cards are
    # controlled solely by the user's toggle / per-run force.
    try:
        from tools import taint as _taint
        _result = _taint.wrap_result(name, _result)
    except ImportError:
        pass

    if _appr_note:
        # user note from the approval card rides along with the result,
        # so the model reads the guidance together with the outcome
        _result = f"{_result}\n[USER NOTE]: {_appr_note}"

    _is_batch_read_post = False
    if name == "read_file" and isinstance(args.get("paths"), list) and len(args.get("paths") or []) > 0:
        from tools.handlers.file_ops import normalize_batch_read_paths as _norm_brp
        _is_batch_read_post, _merged_brp = _norm_brp(args)
        if not _is_batch_read_post and _merged_brp:
            args["path"] = _merged_brp[0]
    if name == "read_file" and "path" in args and not _is_batch_read_post:
        _is_range_read = bool(args.get("start_line") or args.get("end_line"))
        _rp_ok = _normalize_tool_path(args["path"], workspace)
        if _result.startswith("[TOOL_ERROR"):
            if _rp_ok not in _read_set:
                _any_read_set.discard(_rp_ok)
        else:
            _is_truncated = "[FILE TRUNCATED" in _result or "[TRUNCATED:" in _result
            if _is_truncated:
                if not _is_range_read:
                    _read_set.discard(_rp_ok)
            elif not _is_range_read:
                _read_set.add(_rp_ok)
            # H-audit: record ONLY successful reads (including truncated reads,
            # excluding _read_set skip when truncated) - a BINARY_FILE /
            # FILE_TOO_LARGE error used to arm the gates for unseen content.
            _any_read_set.add(_rp_ok)
            _shown = re.match(r"\[.* (?:lines (\d+)-(\d+) /|total lines:) (\d+)\]", _result)
            if _shown and (_shown[1] or not _is_truncated):
                note_lines_read(_inline_resolve_path(workspace, args["path"]), _rp_ok,
                                int(_shown[1] or 1), int(_shown[2] or _shown[3]), int(_shown[3]))
            _record_read_file_stat(_rp_ok, len(str(_result or "")))
            # T2 (audit r2): the signature block used to run on ANY
            # outcome at its own indent level - a FAILED re-read
            # refreshed the signature for content the model never saw,
            # arming the fuzzy-edit stale-gate bypass. Success-only.
            try:
                _rs_fp = _inline_resolve_path(workspace, args.get("path", ""))
                _rs_fp = _rs_fp.resolve()
                _rs_st = _rs_fp.stat()
                _rs_key = _normalize_tool_path(str(_rs_fp), workspace)
                if _rs_key not in _read_signatures:
                    while len(_read_signatures) >= 2048:
                        _read_signatures.pop(next(iter(_read_signatures)), None)
                _read_signatures[_rs_key] = (
                    _rs_st.st_mtime_ns, _rs_st.st_size)
            except OSError:
                pass

    # WRITTEN-SET (2026-08-21, extended 2026-11-04): every successful
    # file mutation counts as run-written, not only write_file/append.
    def _record_written_path(_w_raw: str) -> None:
        _w_res = _fuzzy_resolve_path(_w_raw, str(workspace)) or _w_raw
        _w_fp = Path(_w_res)
        if not _w_fp.is_absolute():
            _w_fp = workspace / _w_fp
        try:
            _w_fp = _w_fp.resolve()
        except (OSError, RuntimeError, ValueError) as _e:
            logger.debug("[TOOLS] written path resolve skipped for %s: %s", _w_fp, _e)
        # Register in the one canonical spelling core.send_files
        # compares against, so send_file matches no matter how the
        # model spelled the path (separators, drive case, /C:/...).
        # core.send_files is stdlib-only; the import stays lazy to
        # keep this module's import graph unchanged.
        try:
            from core.send_files import (
                canonical_workspace_path as _canon_ws)
            _w_key = _canon_ws(str(_w_fp), workspace)
        except (ImportError, OSError, RuntimeError, ValueError):
            _w_key = ""
        if not _w_key:
            # Old spelling as fallback - same rules, fewer fixes.
            _w_key = _normalize_tool_path(str(_w_fp), workspace)
        if _w_key:
            _written_set.add(_w_key)
            _rid_w = str(_current_run_id.get(None) or "")
            if _rid_w:
                if _rid_w not in _files_written_by_run:
                    while len(_files_written_by_run) >= 128:
                        _files_written_by_run.pop(next(iter(_files_written_by_run)), None)
                _files_written_by_run.setdefault(
                    _rid_w, set()).add(_w_key)
        _norm_w = _normalize_tool_path(str(_w_fp), workspace)
        if _norm_w:
            _read_set.discard(_norm_w)
            _known_files[_norm_w] = _signature(_w_fp), (
                [] if name == "write_file" else _known_files.get(_norm_w, (None, []))[1])
            try:
                _w_st = _w_fp.stat()
                _read_signatures[_norm_w] = (_w_st.st_mtime_ns, _w_st.st_size)
            except OSError:
                _read_signatures.pop(_norm_w, None)

    _ap_targets: list[str] = []
    _ap_live_targets: list[str] = []
    if not _result.startswith("[TOOL_ERROR"):
        if name in ("write_file", "write_file_append", "edit_file",
                    "patch_file", "replace_lines", "edit_ast", "lsp_format") and args.get("path"):
            _record_written_path(str(args["path"]))
        elif name == "apply_patch" and (args.get("patch") or args.get("diff")):
            from tools.patch_diff import patch_targets as _patch_targets_post
            _ap_patch_txt = str(args.get("patch") or args.get("diff") or "")
            _ap_targets = _patch_targets_post(_ap_patch_txt)
            _ap_live_targets = _patch_targets_post(_ap_patch_txt, include_delete=False)
            for _ap_fp_str in _ap_live_targets:
                _record_written_path(_ap_fp_str)
        elif name == "undo_last":
            _read_set.clear()
            _read_signatures.clear()

    if name in ("write_file", "edit_file", "patch_file", "replace_lines", "write_file_append", "edit_ast", "lsp_format"):
        if not _result.startswith("[TOOL_ERROR") and args.get("path"):
            # POST-WRITE-LSP (2026-10-31) / TRUE LSP-FIRST (2026-12-14):
            # Run the warm LSP server BEFORE cold pyright/py_compile fallback.
            # When LSP handles the file, no cold subprocess is spawned at all.
            if name != "lsp_format":
                _lsp_handled = False
                try:
                    from tools.handlers.lsp import (
                        auto_diagnostics_block as _lsp_auto,
                        merge_post_write_diagnostics as _lsp_merge,
                        notify_watched_change as _lsp_watch,
                    )
                    _lsp_created = (name == "write_file" and not _write_existed_before)
                    if _lsp_watch(workspace, [args["path"]], created=_lsp_created):
                        await asyncio.sleep(0)
                    _lsp_note, _lsp_handled = await _lsp_auto(
                        workspace, args["path"], return_status=True)
                    if _lsp_handled:
                        _result = _lsp_merge(_result, _lsp_note, True)
                except (ImportError, OSError, RuntimeError, ValueError,
                        AttributeError, TypeError):
                    _lsp_handled = False
                if not _lsp_handled:
                    try:
                        from tools.handlers.linting import _auto_lint_result as _fb_auto_lint
                        _fb_lint = await _fb_auto_lint(
                            _inline_resolve_path(workspace, args["path"]), workspace)
                        if _fb_lint:
                            _result = _result + _fb_lint
                    except (ImportError, OSError, RuntimeError, ValueError,
                            AttributeError, TypeError):
                        pass
            if name != "edit_ast":
                try:
                    import json as _json_call
                    _call_chars = len(_json_call.dumps(args, ensure_ascii=False))
                    _diff = get_transaction().diff_for(
                        _inline_resolve_path(workspace, args["path"]),
                        call_chars=_call_chars,
                    )
                    if _diff:
                        _result += UI_DIFF_HEAD + "```diff\n" + _diff + "\n```"
                except Exception as _e:
                    logger.debug("[TOOLS] post-write diff skipped: %s", _e)
            # AUTO-TEST-ON-EDIT (G#2 lever, 2026-11-11): opt-in
            # (duo_auto_test_on_edit, default False) same-turn run of the
            # testmap-mapped tests for the edited file. Bounded (timeout +
            # per-run cap + signature dedup) and silent on any wiring
            # problem; write_file_append is excluded (mid-sequence writes
            # must not trigger a half-written-file test run).
            if name not in ("write_file_append", "lsp_format"):
                try:
                    from tools.auto_test import auto_test_note as _at_note
                    _auto = await _at_note(
                        [str(args.get("path"))], workspace, workspace_lock,
                        settings=_run_settings_snapshot.get(None))
                    if _auto:
                        _result += "\n" + _auto
                except (ImportError, OSError, AttributeError, TypeError,
                        ValueError):
                    pass  # auto_test_note never raises by design
    elif name == "apply_patch" and not _result.startswith("[TOOL_ERROR") and _ap_targets:
        if _ap_live_targets:
            _ap_unhandled: list[str] = list(_ap_live_targets[:4])
            try:
                from tools.handlers.lsp import (
                    auto_diagnostics_block as _lsp_auto,
                    merge_post_write_diagnostics as _lsp_merge,
                    notify_watched_change as _lsp_watch,
                )
                _ap_created = [t for t in _ap_live_targets if t not in _ap_existed_before]
                _ap_changed = [t for t in _ap_live_targets if t in _ap_existed_before]
                _notified = 0
                if _ap_created:
                    _notified += _lsp_watch(workspace, _ap_created, created=True)
                if _ap_changed:
                    _notified += _lsp_watch(workspace, _ap_changed, created=False)
                if _notified:
                    await asyncio.sleep(0)
                _ap_lsp_results = await asyncio.gather(*(
                    _lsp_auto(workspace, _ap_live, return_status=True)
                    for _ap_live in _ap_live_targets[:4]
                ))
                _ap_unhandled = [
                    _fp for _fp, (_, _h) in zip(_ap_live_targets[:4], _ap_lsp_results) if not _h
                ]
                _all_lsp_handled = bool(_ap_lsp_results) and not _ap_unhandled
                _lsp_notes = "\n\n".join(_n for _n, _ in _ap_lsp_results if _n)
                if _all_lsp_handled:
                    _result = _lsp_merge(_result, _lsp_notes, True)
                elif _lsp_notes:
                    _result = _result.rstrip() + "\n\n" + _lsp_notes
            except (ImportError, OSError, RuntimeError, ValueError,
                    AttributeError, TypeError):
                pass
            if _ap_unhandled:
                try:
                    from tools.handlers.linting import _auto_lint_result as _fb_auto_lint
                    _fb_ap_lint = ""
                    for _ufp in _ap_unhandled:
                        _fb_ap_lint += await _fb_auto_lint(
                            _inline_resolve_path(workspace, _ufp), workspace)
                    if _fb_ap_lint:
                        _result = _result + _fb_ap_lint
                except (ImportError, OSError, RuntimeError, ValueError,
                        AttributeError, TypeError):
                    pass
        try:
            import json as _json_call_ap
            _call_chars_ap = len(_json_call_ap.dumps(args, ensure_ascii=False))
            _ap_diffs = [
                _d for _ap_fp in _ap_targets
                for _d in [get_transaction().diff_for(
                    _inline_resolve_path(workspace, _ap_fp),
                    call_chars=_call_chars_ap,
                )]
                if _d
            ]
            if _ap_diffs:
                _result += UI_DIFF_HEAD + "```diff\n" + "\n".join(_ap_diffs) + "\n```"
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
            _ap_diffs = []

    if name in ("run_bash", "install_package") and not _result.startswith("[TOOL_ERROR"):
        _cmd_low = str((args or {}).get("cmd", "") or "").lower()
        if (name == "install_package"
                or any(k in _cmd_low for k in ("pip install", "uv pip", "uv add", "uv sync", "venv"))):
            try:
                from tools.handlers.lsp import notify_config_changed as _lsp_cfg_refresh
                _lsp_cfg_refresh(workspace, languages=("python",))
            except (ImportError, OSError, RuntimeError, ValueError, TypeError) as _cfg_err:
                logger.debug("[LSP] post-install config refresh skipped: %s", _cfg_err)

    # ── ProjectState: record build steps ──
    _ps = _current_project_state.get()
    if _ps is not None and name in ("write_file", "edit_file", "apply_patch", "run_bash", "run_tests", "task_complete"):
        _path = args.get("path", "")
        _is_success = not _result.startswith("[TOOL_ERROR")
        if name in ("write_file", "edit_file"):
            _action = "create" if name == "write_file" else "edit"
            _ps.add_build_step(_action, _path, _is_success,
                               f"{'Created' if _action == 'create' else 'Edited'}: {Path(_path).name}")
        elif name == "apply_patch":
            for _pt_step in (_ap_targets or ["patch"]):
                _ps.add_build_step("edit", _pt_step, _is_success,
                                   f"Edited: {Path(_pt_step).name}")
        elif name == "run_bash":
            _cmd = args.get("cmd", "") or args.get("command", "")
            _action = "test" if any(kw in str(_cmd).lower() for kw in ("test", "pytest", "npm test", "cargo test", "go test")) else "verify"
            if _is_success:
                from utils.tool import run_bash_failed as _rb_failed
                _is_success = not _rb_failed(_result)
            _ps.add_build_step(_action, None, _is_success,
                               f"{_action}: {str(_cmd)[:80]}")
        elif name == "task_complete":
            _summary = str(args.get("summary", "") or args.get("result", ""))[:100]
            _ps.add_build_step("complete", None, _is_success,
                               _summary or "Task completed")

    return _normalize_meta_paths(_result)


async def _run_inline_tool(
    name: str,
    args: dict,
    workspace_lock: str | None = None,
    *,
    workspace_dir: str | Path | None = None,
    tool_mode: str | None = None,
    include_websearch: bool = False,
    include_git: bool | None = None) -> str:
    """Primary inline-tool dispatch using the unified handler map."""
    workspace = (
        Path(workspace_dir)
        if workspace_dir
        else (Path(workspace_lock) if workspace_lock else Path(os.environ.get("HIVEMIND_WORKSPACE", ".")))
    )

    # S3 (2026-10-31 audit): the endpoint never sets up a run context, so the
    # budget ContextVars below would be fresh per call = unlimited. Seed the
    # shared windowed counters so the settings limits also apply on the
    # contextless /internal/tool/exec path (and I3's mcp budget with them).
    _prep_err, _read_set, _any_read_set, _written_set = _prepare_inline_call(
        name, tool_mode, include_websearch, include_git,
    )
    if _prep_err is not None:
        return _prep_err
    _guard_err = _enforce_read_write_guards(
        name, args, workspace, tool_mode, _read_set, _any_read_set, _written_set,
        workspace_lock=workspace_lock,
    )
    if _guard_err is not None:
        return _guard_err
    if bool(name) and name.startswith("mcp_"):
        # MCP-CLIENT (beta): one branch, no handler entry - the tool set is
        # dynamic and must not disturb the static handler map or its pins.
        # H7: an MCP tool can write or exec, so it goes through the same
        # approval gate as the built-in mutating tools.
        # I3 (2026-10-31 audit): per-run call budget, mirroring the
        # websearch/fetch/install governors. Runs before the approval gate so
        # an over-budget call never burns a user pause.
        if _consume_mcp_call_budget():
            return _tool_error_response(
                "MCP_BUDGET_EXHAUSTED",
                "MCP tool call budget exhausted (mcp_client_max_calls_per_run "
                "calls per run). Work with the results you already have.",
                tool=name,
                mode=str(tool_mode or "") )
        _mcp_note = ""
        # MCP-APPROVAL (audit 2026-11-03): dynamic MCP tools are gated when
        # the user's approval toggle is on (H7). Taint no longer escalates.
        if _approval_active_for(name):
            _mcp_appr = await _check_action_approval(name, args or {}, workspace,
                                                     gated=True)
            if _mcp_appr is not None:
                _kind, _payload = _mcp_appr
                if _kind == "DENY":
                    return _payload
                if _kind == "INPUT_ONLY":
                    return (f"[USER INPUT - tool NOT executed]: {_payload}\n"
                            "React to this message: adjust the approach and call "
                            "again if needed.")
                _mcp_note = _payload
        # I5 (2026-10-31 audit): the destructive gate now also inspects MCP
        # tool args (string values), so a shell-wrapping external tool needs
        # the same confirmation as run_bash.
        _mcp_gate_block = await _destructive_gate(name, args)
        if _mcp_gate_block is not None:
            return _mcp_gate_block
        try:
            from infra import mcp_client as _mcp_call
            _mcp_result = await _mcp_call.call(name, args or {})
        except (ImportError, AttributeError, TypeError) as _mcp_exc:
            _mcp_result = (f"[TOOL_ERROR: MCP_UNAVAILABLE]\n"
                           f"MCP client not available: {_mcp_exc}")
        # L1: the payload belongs to the server. Path normalisation would
        # rewrite Windows paths inside legitimate data, so only our own error
        # header is passed through unchanged as well.
        if _mcp_note:
            _mcp_result = f"{_mcp_result}\n[USER NOTE]: {_mcp_note}"
        # TAINT-MCP (2026-11-03): this branch returned before the wrap below,
        # so a poisoned MCP server could drive run_bash with no card.
        try:
            from tools import taint as _taint_mcp
            _mcp_result = _taint_mcp.wrap_result(name, _mcp_result)
        except ImportError:
            pass
        return _mcp_result
    handler = _INLINE_TOOL_HANDLER_MAP.get(name)
    if handler is not None:
        # ── A-P1-9: Web-Search-Call-Budget (Governor analog ask_user) ──
        # FETCH-BUDGET (2026-10-14, phase 7): web_fetch has its OWN pool now.
        if name == "web_search" and _consume_web_search_budget():
            return _tool_error_response(
                "WEBSEARCH_BUDGET_EXHAUSTED",
                "Web search budget exhausted (duo_websearch_max_calls calls per run). "
                "Do not keep searching — work with the context you already have "
                "or document the open point in task_complete.",
                tool=name,
                mode=str(tool_mode or "") )
        if name == "web_fetch" and _consume_web_fetch_budget():
            return _tool_error_response(
                "WEBFETCH_BUDGET_EXHAUSTED",
                "Web fetch budget exhausted (webfetch_max_calls calls per run). "
                "Work with the pages you already fetched "
                "or document the open point in task_complete.",
                tool=name,
                mode=str(tool_mode or "") )

        # ── ACTION-APPROVAL-GATE (2026-09-18): before the call burns any
        # budget, let the user approve/deny it (duo_action_approval_enabled).
        if name == "run_tests":
            # STATIC-ONLY (2026-11-04): skip before the approval card - a
            # pure HTML/CSS/MD change has no testable code, and running the
            # workspace suite would surface unrelated pre-existing failures.
            try:
                from core.duo.preflight import (
                    needs_test_verification as _needs_tests_rt2)
                _known_written = set(_written_set or ())
                _rid_rt = str(_current_run_id.get(None) or "")
                if _rid_rt:
                    _known_written |= _files_written_by_run.get(_rid_rt, set())
                if _known_written and not _needs_tests_rt2(
                        list(_known_written)):
                    return ("[TEST-RESULT] ⏭ No testable code changed "
                            "(static assets only) - test run skipped. Do not "
                            "call run_tests again in this run.")
            except (ImportError, AttributeError, TypeError):
                pass
        _appr_note = ""
        if name in _APPROVAL_TOOLS and not _in_approved_funnel.get():
            _appr = await _check_action_approval(name, args or {}, workspace)
            if _appr is not None:
                _kind, _payload = _appr
                if _kind == "DENY":
                    return _payload
                if _kind == "INPUT_ONLY":
                    return (f"[USER INPUT \u2014 tool NOT executed]: {_payload}\n"
                            "React to this message: adjust the approach and call again if needed.")
                _appr_note = _payload

        # ── A-P1-6: Dependency-Install-Call-Budget ──
        if name == "install_package" and _consume_install_budget():
            return _tool_error_response(
                "INSTALL_BUDGET_EXHAUSTED",
                "Dependency install budget exhausted (duo_install_max_calls calls/run). "
                "No further installs — work with the existing "
                "dependencies or document the missing dependency in task_complete.",
                tool=name,
                mode=str(tool_mode or "") )

        if name in ("run_bash", "run_python", "start_background"):
            _gate_block = await _destructive_gate(name, args)
            if _gate_block is not None:
                return _gate_block

        _write_existed_before = True
        if name == "write_file" and isinstance(args, dict) and args.get("path"):
            try:
                _pre_p = Path(str(args["path"]))
                if not _pre_p.is_absolute():
                    _pre_p = workspace / _pre_p
                _write_existed_before = _pre_p.exists()
            except OSError as _pre_err:
                logger.debug("[LSP] pre-write exists check skipped: %s", _pre_err)
        _ap_existed_before: set[str] = set()
        if name == "apply_patch" and isinstance(args, dict) and (args.get("patch") or args.get("diff")):
            try:
                from tools.patch_diff import patch_targets as _patch_targets_pre
                for _pre_ap in _patch_targets_pre(str(args.get("patch") or args.get("diff") or ""), include_delete=False):
                    _pre_ap_p = Path(_pre_ap)
                    if not _pre_ap_p.is_absolute():
                        _pre_ap_p = workspace / _pre_ap_p
                    if _pre_ap_p.exists():
                        _ap_existed_before.add(_pre_ap)
            except (ImportError, OSError, ValueError, TypeError) as _pre_ap_err:
                logger.debug("[LSP] pre-patch exists check skipped: %s", _pre_ap_err)

        _tok = _dispatch_active_cv.set(True)
        _lint_tok = None
        if name in ("write_file", "edit_file", "patch_file", "replace_lines",
                    "write_file_append", "edit_ast", "apply_patch"):
            from tools.handlers.linting import _DEFER_AUTO_LINT as _defer_lint_cv
            _lint_tok = _defer_lint_cv.set(True)
        try:
            _result = await handler(args or {}, workspace, workspace_lock)
        finally:
            if _lint_tok is not None:
                from tools.handlers.linting import _DEFER_AUTO_LINT as _defer_lint_cv
                _defer_lint_cv.reset(_lint_tok)
            _dispatch_active_cv.reset(_tok)

        return await _post_dispatch_inline_hooks(
            name, args, workspace, workspace_lock, _result,
            _appr_note, _write_existed_before,
            _ap_existed_before, _read_set, _any_read_set, _written_set,
        )
    return _tool_error_response(
        "TOOL_NOT_FOUND",
        f"Unknown inline tool '{name}'.",
        tool=name,
        mode=str(tool_mode or "") )

