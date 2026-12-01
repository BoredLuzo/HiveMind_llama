# -*- coding: utf-8 -*-
"""Write/edit tool-call argument compaction helpers (extracted from core/tool_executor.py)."""
from __future__ import annotations

import hashlib
import json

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

_WRITE_ARG_COMPACT_MIN = 12000
_WRITE_ARG_COMPACT_NAMES = set(WRITE_TOOLS - {"apply_patch"})
_WRITE_STUB_MARK = "content not in context anymore"
_APPLIED_DIFF_MARK = "applied diff:"
_STUB_EXTRA_MARKS: tuple[str, ...] = (
    "[applied write:",
    "[applied edit:",
    "this content never reached the file",
    "attempt failed/cut at the output limit",
)

_STALE_COMPACT_MIN_CHARS = 1200
_STALE_COMPACT_TRIGGER_CHARS = 12000
_STALE_COMPACT_KEEP_ASSISTANTS = 2
_STALE_COMPACT_MAX_CALLS = 12
_STALE_COMPACT_TRIGGER_NAMES = set(WRITE_TOOLS)


def _is_compacted_stub(raw_s: str) -> bool:
    """Return True if serialized write/edit arguments already hold a compaction stub."""
    if not raw_s:
        return False
    low = raw_s.lower()
    if _WRITE_STUB_MARK in low or _APPLIED_DIFF_MARK in low:
        return True
    return any(m in low for m in _STUB_EXTRA_MARKS)


def _args_str_len(raw_args) -> int:
    if isinstance(raw_args, str):
        return len(raw_args)
    try:
        return len(json.dumps(raw_args or {}, ensure_ascii=False))
    except (TypeError, ValueError):
        return 0


def _compact_round_write_args(
    messages, assistant_idx, call, dname, raw_args, dargs, failed: bool = False,
) -> int:
    """Compact the arguments of a large write call (success OR failure)."""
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
    except (TypeError, ValueError):
        _dig = "?"
    _path = str((dargs or {}).get("path", "") or "")
    if failed:
        _stub_text = (
            f"[{dname} attempt FAILED/cut at the output limit ({_alen} arg chars, sha {_dig}) - "
            "this content never reached the file. Do NOT assume file state from it - "
            "read_file the path before any further write/edit.]"
        )
    else:
        _stub_text = (
            f"[executed {dname}: {_alen} arg chars written completely to disk (sha {_dig}) - "
            "content NOT in context anymore - no need to re-read to verify; "
            "call read_file only if you need to edit this path later]"
        )
    _stub = json.dumps({"path": _path, "content": _stub_text}, ensure_ascii=False)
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


def _edit_stub_text(dname: str, args: dict) -> str | None:
    """Build the `[applied diff: path (+X/-Y lines)]` stub for one old call."""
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
                added = sum(
                    1 for ln in patch.splitlines()
                    if ln.startswith("+") and not ln.startswith("+++")
                )
                removed = sum(
                    1 for ln in patch.splitlines()
                    if ln.startswith("-") and not ln.startswith("---")
                )
                nfiles = sum(1 for ln in patch.splitlines() if ln.startswith("--- ")) or 1
            return (
                f"[applied diff: {nfiles} file section(s) "
                f"(+{added}/-{removed} lines)]"
            )
    except (TypeError, ValueError, AttributeError):
        return None
    return None


def _compact_stale_edit_payloads(
    messages: list,
    current_assistant_idx: int,
    *,
    cache_horizon: int = 0,
) -> int:
    """Compact OLD write/edit payloads below the keep window to stubs."""
    if not messages or current_assistant_idx <= 0:
        return 0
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
            continue
        for tc in tcs:
            fn = tc.get("function") if isinstance(tc, dict) else None
            if not isinstance(fn, dict):
                continue
            name = str(fn.get("name", "") or "")
            if name not in WRITE_TOOLS:
                continue
            raw = fn.get("arguments", {})
            raw_s = raw if isinstance(raw, str) else json.dumps(
                raw or {}, ensure_ascii=False,
            )
            if len(raw_s) < _STALE_COMPACT_MIN_CHARS:
                continue
            if _is_compacted_stub(raw_s):
                continue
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
            stub = json.dumps(
                {"path": c["path"], "content": c["stub_text"]},
                ensure_ascii=False,
            )
        c["fn"]["arguments"] = stub
        saved += len(c["raw_s"]) - len(stub)
    return saved
