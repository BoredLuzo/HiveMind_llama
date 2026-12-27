"""Workspace snapshot system for fail->restore loops (ContextVar-isolated)."""
from __future__ import annotations
import re
from contextvars import ContextVar
from pathlib import Path

# A write or edit result ends with this block. Only the UI reads it: every
# agent loop passes the result through strip_ui_diff() before the model sees it.
UI_DIFF_HEAD = "\n\n[Diff — what changed]\n"
UI_DIFF_MAX_CHARS = 20_000
_UI_DIFF_RE = re.compile(re.escape(UI_DIFF_HEAD) + r"```diff\n[\s\S]*?\n```")


class WorkspaceTransaction:
    """Snapshot/rollback for fix loops.

    CAPTURE SEMANTICS: re-capture the latest pre-modification state (the
    2026-09-19 RE-CAPTURE fix) - a retry loop must restore the state the
    last attempt saw, not the first attempt's.

    DIVERGENCE (deep audit 2026-11-07): `hive_functions/pre_explore/tooling.py`
    .FileTransaction clones this API but is FIRST-WINS on purpose (its
    rollback must restore the pre-explore original, not an intermediate).
    Do not merge the two classes without the pre-explore failure-path tests.
    """


    def __init__(self, run_start: dict[str, bytes | None] | None = None):
        # what the run found, shared by the transactions of all its chunks
        self._run_start: dict[str, bytes | None] = {} if run_start is None else run_start
        self._snapshots: dict[str, bytes | None] = {}
        self._initial_snapshots: dict[str, bytes | None] = {}
        self._active = False

    def begin(self):
        self._active = True
        self._snapshots.clear()
        self._initial_snapshots.clear()

    def capture_before(self, filepath: str | Path):
        if not self._active:
            return
        p = Path(filepath).resolve()
        p_str = str(p)
        try:
            if p.exists():
                _cur: bytes | None = p.read_bytes()
            else:
                _cur = None
        except Exception:
            return
        if p_str not in self._initial_snapshots:
            self._initial_snapshots[p_str] = _cur
        self._run_start.setdefault(p_str, _cur)
        if p_str in self._snapshots and self._snapshots[p_str] == _cur:
            return
        # RE-CAPTURE (2026-09-19): a second write/edit to the same file in a
        # later round previously kept the round-1 baseline (for a new file:
        # None), so its diff showed the whole file as new (+N -0). The
        # snapshot now always holds the content right before the LATEST
        # modification; rollback and undo_path restore to that point.
        self._snapshots[p_str] = _cur

    def rollback(self) -> list[str]:
        if not self._active:
            return []
        restored = []
        for p_str, content in self._snapshots.items():
            p = Path(p_str)
            try:
                if content is None:
                    if p.exists():
                        p.unlink()
                        restored.append(p.name)
                else:
                    raw = content if isinstance(content, (bytes, bytearray)) else str(content).encode("utf-8")
                    p.write_bytes(raw)
                    restored.append(p.name)
            except OSError:
                pass
        self._snapshots.clear()
        self._initial_snapshots.clear()
        self._active = False
        return restored

    def undo_path(self, filepath: str | Path) -> tuple[bool, str]:


        if not self._active:
            return False, "no active workspace transaction"
        p = Path(filepath).resolve()
        p_str = str(p)
        if p_str not in self._snapshots:
            return False, f"no snapshot for '{p}' (file was not changed in this round)"
        content = self._snapshots.pop(p_str)
        try:
            if content is None:
                if p.exists():
                    p.unlink()
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                raw = content if isinstance(content, (bytes, bytearray)) else str(content).encode("utf-8")
                p.write_bytes(raw)
        except Exception as _e:
            return False, f"Restore failed: {_e}"
        return True, str(p)

    def commit(self):
        self._snapshots.clear()
        self._initial_snapshots.clear()
        self._active = False

    def run_line_diff(self, filepath: str | Path) -> tuple[int, int, str] | None:
        """Compute net (lines_added, lines_removed, status) against the first
        pre-run snapshot captured for *filepath* in this transaction.

        Returns None when *filepath* has no baseline in this transaction.
        Status is one of: ``created``, ``deleted``, ``edited``, ``unchanged``,
        or ``reverted`` (absent both before and after).
        """
        import difflib
        p = Path(filepath).resolve()
        p_str = str(p)
        if p_str not in self._initial_snapshots:
            return None
        raw_before = self._initial_snapshots[p_str]
        try:
            raw_after: bytes | None = p.read_bytes() if p.exists() else None
        except OSError:
            return None
        if raw_before is None and raw_after is None:
            return (0, 0, "reverted")
        if raw_before is None and raw_after is not None:
            after_lines = raw_after.decode("utf-8", errors="replace").splitlines()
            return (len(after_lines), 0, "created")
        if raw_before is not None and raw_after is None:
            before_lines = raw_before.decode("utf-8", errors="replace").splitlines()
            return (0, len(before_lines), "deleted")
        if raw_before == raw_after:
            return (0, 0, "unchanged")
        if raw_before is None or raw_after is None:
            return (0, 0, "unchanged")
        before_lines = raw_before.decode("utf-8", errors="replace").splitlines()
        after_lines = raw_after.decode("utf-8", errors="replace").splitlines()
        autojunk = (len(before_lines) + len(after_lines)) > 20000
        added = 0
        removed = 0
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, before_lines, after_lines, autojunk=autojunk
        ).get_opcodes():
            if tag == "insert":
                added += j2 - j1
            elif tag == "delete":
                removed += i2 - i1
            elif tag == "replace":
                removed += i2 - i1
                added += j2 - j1
        return (added, removed, "edited")

    def _run_start_key(self, filepath: str | Path) -> str:
        """Key of *filepath* in the run's start state, '' when it is not there."""
        try:
            key = str(Path(filepath).resolve())
        except (OSError, RuntimeError, ValueError):
            return ""
        return key if key in self._run_start else ""

    def has_initial_snapshot(self, filepath: str | Path) -> bool:
        return bool(self._run_start_key(filepath))

    def run_diff(self, filepath: str | Path, max_chars: int = 3000) -> str:
        """Unified diff of *filepath* against what the run found, over all its
        chunks ('' when unseen, unchanged, binary, or too large)."""
        import difflib
        _MAX_RUN_DIFF_BYTES = 256 * 1024
        key = self._run_start_key(filepath)
        if not key:
            return ""
        p = Path(key)
        raw_before = self._run_start[key] or b""
        if len(raw_before) > _MAX_RUN_DIFF_BYTES or b"\x00" in raw_before:
            return ""
        try:
            if p.exists():
                if p.stat().st_size > _MAX_RUN_DIFF_BYTES:
                    return ""
                raw_after = p.read_bytes()
                if b"\x00" in raw_after:
                    return ""
            else:
                raw_after = b""
        except OSError:
            return ""
        if raw_before == raw_after:
            return ""
        before = raw_before.decode("utf-8", errors="replace")
        after = raw_after.decode("utf-8", errors="replace")
        lines = difflib.unified_diff(before.splitlines(), after.splitlines(),
                                     fromfile=f"a/{p.name}", tofile=f"b/{p.name}", lineterm="", n=2)
        return "\n".join(lines)[:max_chars]

    @property
    def run_start(self) -> dict[str, bytes | None]:
        """What the run found in the files it changed; None = no such file."""
        return self._run_start

    @property
    def has_changes(self) -> bool:
        return len(self._snapshots) > 0

    def diff_for(self, filepath: str | Path, max_chars: int = UI_DIFF_MAX_CHARS,
                 call_chars: int | None = None) -> str:


        import difflib
        p = Path(filepath).resolve()
        p_str = str(p)
        if p_str not in self._snapshots:
            return ""
        raw_before = self._snapshots[p_str]
        before = (
            raw_before.decode("utf-8", errors="replace")
            if isinstance(raw_before, (bytes, bytearray))
            else (raw_before or "")
        )
        try:
            after = p.read_bytes().decode("utf-8", errors="replace") if p.exists() else ""
        except OSError:
            after = ""
        before_lines = (before or "").splitlines()
        after_lines = after.splitlines()
        try:
            _diff_lines = list(difflib.unified_diff(
                before_lines, after_lines,
                fromfile=f"a/{p.name}", tofile=f"b/{p.name}",
                lineterm="",
            ))
        except Exception:
            return ""
        _added = sum(1 for _l in _diff_lines[2:] if _l.startswith("+"))
        _removed = sum(1 for _l in _diff_lines[2:] if _l.startswith("-"))
        _hunks = sum(1 for _l in _diff_lines if _l.startswith("@@"))
        _truncated = 1 if len("\n".join(_diff_lines)) > max_chars else 0
        # TOOL-TOKENS (2026-09-19): estimated size of the whole call
        # (serialized args, ~4 chars per token, same factor the context
        # estimator uses) — shown in the result metrics instead of a line
        # count on the chip.
        _tokens = max(1, round(call_chars / 4)) if call_chars else 0
        _head = (f"[DIFFSTAT] added={_added} removed={_removed} hunks={_hunks} "
                 f"tokens={_tokens} truncated={_truncated}")
        _diff = "\n".join(_diff_lines)
        if len(_diff) > max_chars:
            # whole lines only: half a line of code reads like a broken edit
            _diff = _diff[:max_chars].rpartition("\n")[0] + "\n... [diff truncated]"
        return _head + "\n" + _diff


def strip_ui_diff(result: str) -> str:
    """The tool result as the model gets it: without the diff for the UI."""
    return _UI_DIFF_RE.sub("", result, count=1) if UI_DIFF_HEAD in result else result


_tx_context: ContextVar[WorkspaceTransaction] = ContextVar("workspace_tx")


def get_transaction() -> WorkspaceTransaction:
    """Return the WorkspaceTransaction for the current async context.
    Creates a new one if none exists yet (backward-compat for legacy paths)."""
    try:
        return _tx_context.get()
    except LookupError:
        tx = WorkspaceTransaction()
        _tx_context.set(tx)
        return tx


def new_transaction(same_run: bool = False) -> WorkspaceTransaction:
    """Create a fresh WorkspaceTransaction and set it as the current context's
    tx. same_run: a part of a run; what the run found is noted in one place."""
    tx = WorkspaceTransaction(get_transaction()._run_start if same_run else None)
    _tx_context.set(tx)
    return tx
