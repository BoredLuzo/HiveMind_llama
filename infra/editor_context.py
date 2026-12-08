"""Editor context: what the IDE sees right now (file, selection, diagnostics).

Why: an IDE agent does not look better because of its model but because it has
the context - the open file, marked code, error markers. HiveMind runs next
to the IDE and so far lacked that context. This module receives it
(HTTP, local), keeps it briefly (TTL) and can hand it to a run as a compact
block.

Deliberately lean and without prompt magic: the caller decides whether/how it
attaches the block to the run.
"""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field

DEFAULT_TTL_S = 300.0          # the context is fresh or gone - never "stale at some point"
MAX_SELECTION_CHARS = 4000     # more selection does not help, it costs ctx
MAX_DIAGNOSTICS = 20
MAX_OPEN_FILES = 20
MAX_WORKSPACES = 32
_MARKER_BRACKET_RE = re.compile(
    r"\[(\s*/?\s*editor\s*context[^\]]*)\]",
    re.IGNORECASE,
)


def _neutralize_text(value: object, *, single_line: bool = False) -> str:
    """Strip control chars and neutralize editor-context marker brackets."""
    s = str(value or "").replace("\x00", "")
    if single_line:
        s = re.sub(r"[\r\n\t]+", " ", s).strip()
    s = _MARKER_BRACKET_RE.sub(r"(\1)", s)
    # Catch unclosed opening tags too.
    s = re.sub(r"(\[/?\s*editor\s*context)", lambda m: "(" + m.group(1)[1:], s, flags=re.IGNORECASE)
    return s.replace("```", "`\u200b``")


@dataclass
class EditorContext:
    """Snapshot from the IDE."""
    workspace: str = ""
    file: str = ""
    cursor_line: int = 0
    selection: str = ""
    open_files: list[str] = field(default_factory=list)
    diagnostics: list[dict] = field(default_factory=list)
    source: str = "ide"
    updated_at: float = field(default_factory=time.time)

    def normalized_workspace(self) -> str:
        return _norm_workspace(self.workspace)

    def to_dict(self) -> dict:
        return {
            "workspace": self.workspace,
            "file": self.file,
            "cursor_line": self.cursor_line,
            "selection": self.selection,
            "open_files": list(self.open_files),
            "diagnostics": list(self.diagnostics),
            "source": self.source,
            "updated_at": self.updated_at,
        }

    def summary(self) -> dict:
        """Short form for logs/statistics - without the code itself."""
        return {
            "file": self.file,
            "selection_chars": len(self.selection or ""),
            "open_files": len(self.open_files or []),
            "diagnostics": len(self.diagnostics or []),
            "age_s": round(time.time() - self.updated_at, 1),
        }


def _clean_text(value, limit: int) -> str:
    text = str(value or "")
    text = text.replace("\x00", "")
    if len(text) > limit:
        text = text[:limit] + "\n… [truncated]"
    return text


def _clean_paths(values, limit: int) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    out: list[str] = []
    max_scan = max(limit * 4, limit)
    for idx, raw in enumerate(values):
        if idx >= max_scan:
            break
        p = str(raw or "").replace("\x00", "").strip()[:400]
        if p and p not in out:
            out.append(p)
        if len(out) >= limit:
            break
    return out


def _clean_diagnostics(values) -> list[dict]:
    out: list[dict] = []
    if not isinstance(values, list):
        return out
    for item in values:
        if not isinstance(item, dict):
            continue
        entry = {
            "file": str(item.get("file") or "")[:400],
            "line": _to_int(item.get("line")),
            "severity": str(item.get("severity") or "info")[:20],
            "message": _clean_text(item.get("message"), 300),
        }
        if entry["message"]:
            out.append(entry)
        if len(out) >= MAX_DIAGNOSTICS:
            break
    return out


def _norm_workspace(workspace) -> str:
    """Lexical workspace key: reject UNC/NUL, no blocking resolve(), OS-gated lower."""
    raw = str(workspace or "").strip()
    if not raw or "\x00" in raw or raw.startswith(("\\\\", "//")):
        return ""
    norm = os.path.normpath(raw)
    if norm.startswith(("\\\\", "//")):
        return ""
    return norm.lower() if os.name == "nt" else norm


def _to_int(value) -> int:
    """Tolerant: the IDE sometimes sends a number, sometimes a string, sometimes nonsense."""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def parse_context(payload: dict) -> EditorContext:
    """IDE JSON -> EditorContext (defensive, no exceptions escape)."""
    data = payload if isinstance(payload, dict) else {}
    return EditorContext(
        workspace=str(data.get("workspace") or "")[:500],
        file=str(data.get("file") or "")[:400],
        cursor_line=_to_int(data.get("cursor_line")),
        selection=_clean_text(data.get("selection"), MAX_SELECTION_CHARS),
        open_files=_clean_paths(data.get("open_files"), MAX_OPEN_FILES),
        diagnostics=_clean_diagnostics(data.get("diagnostics")),
        source=str(data.get("source") or "ide")[:40],
    )


class EditorContextStore:
    """One slot per workspace, with TTL + LRU cap. Thread-safe, deliberately simple."""

    def __init__(self, ttl_s: float = DEFAULT_TTL_S,
                 max_workspaces: int = MAX_WORKSPACES) -> None:
        self.ttl_s = ttl_s
        self.max_workspaces = max(1, int(max_workspaces))
        self._lock = threading.Lock()
        self._items: dict[str, EditorContext] = {}

    def _prune_expired_locked(self, now: float) -> None:
        expired = [k for k, v in self._items.items() if (now - v.updated_at) > self.ttl_s]
        for k in expired:
            self._items.pop(k, None)

    def put(self, ctx: EditorContext) -> None:
        key = ctx.normalized_workspace()
        if not key:
            return
        with self._lock:
            self._prune_expired_locked(time.time())
            self._items.pop(key, None)
            while len(self._items) >= self.max_workspaces:
                oldest = next(iter(self._items))
                self._items.pop(oldest, None)
            self._items[key] = ctx

    def get(self, workspace: str) -> EditorContext | None:
        key = _norm_workspace(workspace)
        if not key:
            return None
        with self._lock:
            ctx = self._items.get(key)
            if ctx is None:
                return None
            if (time.time() - ctx.updated_at) > self.ttl_s:
                self._items.pop(key, None)
                return None
            # Refresh LRU position
            self._items.pop(key, None)
            self._items[key] = ctx
            return ctx

    def clear(self, workspace: str) -> bool:
        key = _norm_workspace(workspace)
        with self._lock:
            return self._items.pop(key, None) is not None

    def count(self) -> int:
        with self._lock:
            return len(self._items)


_STORE = EditorContextStore()


def store() -> EditorContextStore:
    return _STORE


def format_block(ctx: EditorContext) -> str:
    """Compact prompt block. Empty when nothing usable is there."""
    if ctx is None:
        return ""
    lines: list[str] = []
    if ctx.file:
        extra = f", cursor line {ctx.cursor_line}" if ctx.cursor_line else ""
        lines.append(f"Open file: {_neutralize_text(ctx.file, single_line=True)}{extra}")
    if ctx.selection:
        lines.append("Selected code:")
        lines.append("```")
        lines.append(_neutralize_text(ctx.selection.rstrip()))
        lines.append("```")
    if ctx.open_files:
        others = [_neutralize_text(p, single_line=True) for p in ctx.open_files if p != ctx.file][:10]
        if others:
            lines.append("Also open: " + ", ".join(others))
    if ctx.diagnostics:
        lines.append("Editor diagnostics:")
        for d in ctx.diagnostics[:10]:
            d_file = _neutralize_text(d.get("file") or "", single_line=True)
            d_sev = _neutralize_text(d.get("severity") or "", single_line=True)
            d_msg = _neutralize_text(d.get("message") or "", single_line=True)
            loc = f"{d_file}:{d['line']}" if d.get("line") else d_file
            lines.append(f"- [{d_sev}] {loc} {d_msg}".strip())
    if not lines:
        return ""
    return "[EDITOR CONTEXT — from the IDE, current state]\n" + "\n".join(lines) + "\n[/EDITOR CONTEXT]"


def compact_workspace(workspace: str) -> str:
    """For logs only: the last path part, so logs do not carry long paths."""
    m = re.search(r"[\\\\/]([^\\\\/]+)$", str(workspace or ""))
    return m.group(1) if m else str(workspace or "")


def _workspace_from_settings() -> str:
    """Active workspace, without a hard dependency on core.state."""
    try:
        from core.state import settings as _st_settings
        return str(_st_settings.get("workspace") or "")
    except (ImportError, AttributeError, TypeError, ValueError):
        return ""


def context_block_for(workspace: str | None = None) -> str:
    """Finished prompt block (empty when nothing is pending in the workspace)."""
    try:
        key = workspace if workspace is not None else _workspace_from_settings()
        ctx = store().get(key)
        return format_block(ctx) if ctx is not None else ""
    except (OSError, ValueError, TypeError, AttributeError):
        return ""


def context_meta_for(workspace: str | None = None) -> dict | None:
    """Short form for run records (without storing the code itself)."""
    try:
        key = workspace if workspace is not None else _workspace_from_settings()
        ctx = store().get(key)
        return ctx.summary() if ctx is not None else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None
