"""Round-level telemetry for the agentic coder loop (2026-10-09).

One JSONL line per LLM call into live/logs/telemetry/YYYYMMDD-<model>.jsonl.
Append-only, day-rotated by filename, never read back by the engine.
Purpose: measure prefill (prompt_ms/prompt_tps), decode (decode_tps),
cache health (cached_tokens), waiting (ttfb_ms) and prefix divergence
(first_diff_idx) per call, so the two-parameter prefill model
dur = a*new + b*(p^2-c^2)/2000 can be re-fitted continuously.
Every entry point swallows its own failures - the loop must not break
because telemetry is broken.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

_LOG_DIR = Path(__file__).resolve().parent.parent / "logs" / "telemetry"
_LOG_DIR_CREATED: Path | None = None
_COMPRESSION: dict = {"n": 0, "ts": ""}
_last_hashes: list | None = None


def bump_compression() -> None:
    """Call once per completed context compression."""
    _COMPRESSION["n"] += 1
    _COMPRESSION["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")


def compression_id() -> int:
    return _COMPRESSION["n"]


def message_hashes(msgs) -> tuple:
    """sha1[:10] per message + index of first divergence vs the previous request.

    first_diff_idx = -1 means "no previous request in this process".
    -2 means "prefix identical" (divergence only by appended messages is 0-based
    at the append point).
    """
    global _last_hashes
    hs = []
    for m in msgs or []:
        try:
            parts = [str(m.get("role", "")), str(m.get("content", ""))]
            if m.get("name"):
                parts.append(f"name={m.get('name')}")
            if m.get("tool_call_id"):
                parts.append(f"tcid={m.get('tool_call_id')}")
            tcs = m.get("tool_calls")
            if tcs:
                parts.append("tcs=" + json.dumps(tcs, sort_keys=True, ensure_ascii=False, default=str))
            hs.append(hashlib.sha1("\x00".join(parts).encode("utf-8", "replace")).hexdigest()[:10])
        except (TypeError, ValueError, AttributeError):
            hs.append("?")
    first_diff = -1
    if _last_hashes is not None:
        first_diff = -2
        for i in range(max(len(hs), len(_last_hashes))):
            if i >= len(hs) or i >= len(_last_hashes) or hs[i] != _last_hashes[i]:
                first_diff = i
                break
    _last_hashes = hs
    return hs, first_diff


def append_round(row: dict) -> None:
    global _LOG_DIR_CREATED
    try:
        if _LOG_DIR_CREATED != _LOG_DIR:
            _LOG_DIR.mkdir(parents=True, exist_ok=True)
            _LOG_DIR_CREATED = _LOG_DIR
        mdl = str(row.get("model") or "unknown").replace(":", "_").replace("/", "_")
        path = _LOG_DIR / f"{time.strftime('%Y%m%d')}-{mdl}.jsonl"
        out = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), **row}
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(out, ensure_ascii=False) + "\n")
    except (OSError, TypeError, ValueError):
        pass


# ── TOOL CALLS (2026-12-13) ──────────────────────────────────────────────────
# One small record per tool call in the round row ("calls"), so questions
# like "when was REPAIR.md read" or "what went into which commit" can be
# answered with grep. Never file contents: paths, a commit message or a
# command cut to ~150 chars, line deltas, ok/error, a test count.
_CALL_TEXT_MAX = 150
_RE_TESTS = None


def _short(v) -> str:
    s = " ".join(str(v or "").split())
    return s if len(s) <= _CALL_TEXT_MAX else s[: _CALL_TEXT_MAX - 1] + "\u2026"


def _lines(v) -> int:
    s = str(v or "")
    return s.count("\n") + 1 if s else 0


def call_record(name: str, args, result) -> dict:
    """Diagnostic summary of one tool call (no file contents)."""
    global _RE_TESTS
    try:
        a = args if isinstance(args, dict) else {}
        res = str(result or "")
        ok = not (res.startswith("[TOOL_ERROR") or res.startswith("[ERROR")
                  or res.lower().startswith("error"))
        rec: dict = {"tool": str(name or "")}
        path = a.get("path") or a.get("file_path") or a.get("file")
        if name == "git_commit":
            rec["msg"] = _short(a.get("message") or a.get("msg"))
            files = a.get("files") or a.get("paths")
            if isinstance(files, list):
                rec["files"] = len(files)
        elif name in ("run_bash", "start_background", "run_python"):
            rec["cmd"] = _short(a.get("command") or a.get("cmd") or a.get("code"))
        elif name == "read_file":
            paths = a.get("paths")
            rec["path"] = _short(", ".join(map(str, paths)) if isinstance(paths, list) else path)
            rec["chars"] = len(res)
        elif name in ("edit_file", "replace_lines", "edit_ast"):
            rec["path"] = _short(path)
            rec["lines"] = f"+{_lines(a.get('new_text') or a.get('new_content'))}/-{_lines(a.get('old_text'))}"
        elif name in ("write_file", "write_file_append"):
            rec["path"] = _short(path)
            rec["lines"] = f"+{_lines(a.get('content'))}"
        elif name == "apply_patch":
            patch = str(a.get("patch") or a.get("diff") or "")
            plus = sum(1 for ln in patch.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
            minus = sum(1 for ln in patch.splitlines() if ln.startswith("-") and not ln.startswith("---"))
            rec["lines"] = f"+{plus}/-{minus}"
        elif name == "run_tests":
            if _RE_TESTS is None:
                import re as _re
                _RE_TESTS = _re.compile(r"\b(\d+(?:\s*/\s*\d+)?)\s*(passed|pass|failed|fail)\w*", _re.I)
            hits = _RE_TESTS.findall(res)
            rec["result"] = _short(" ".join(f"{n} {w}" for n, w in hits[:3]) or res.splitlines()[0] if res else "")
        elif name in ("search_code", "find_files", "find_references"):
            rec["query"] = _short(a.get("pattern") or a.get("query") or a.get("symbol") or a.get("name"))
        elif name == "git_status":
            rec["dirty"] = sum(1 for ln in res.splitlines() if ln[:3].strip() and ln[:2] in (
                " M", "M ", "MM", "A ", "AM", " D", "D ", "??", "R ", "RM", "UU"))
        elif name == "git_push":
            rec["remote"] = _short(a.get("remote") or "origin")
            if a.get("branch"):
                rec["branch"] = _short(a.get("branch"))
        elif name == "git_branch":
            rec["action"] = _short(a.get("action") or "list")
            if a.get("name"):
                rec["name"] = _short(a.get("name"))
        elif name == "git_repo":
            rec["action"] = _short(a.get("action") or "info")
            if a.get("name"):
                rec["name"] = _short(a.get("name"))
        elif path:
            rec["path"] = _short(path)
        rec["ok"] = ok
        if not ok:
            code = re.match(r"\[(?:TOOL_)?ERROR[:\s]+([A-Z][A-Z_0-9]+)", res)
            rec["err"] = code.group(1) if code else "other"
        return rec
    except (TypeError, ValueError, AttributeError):
        return {"tool": str(name or ""), "ok": None}


# ── DEBUG-DUMP (request instrumentation) ─────────────────────────────────────
def should_dump(settings) -> bool:
    """True only when Setting debug_dump_request is set (None/absent = off)."""
    try:
        return bool((settings or {}).get("debug_dump_request"))
    except (AttributeError, TypeError, ValueError):
        return False


def dump_request(role: str, chat_id, messages, tools=None,
                 extra: dict | None = None) -> str | None:
    """Write messages+tools EXACTLY as sent to
    dump_<role>_<chatid>_<ts>.json in the telemetry dir. Never raises."""
    try:
        _LOG_DIR.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if (c.isalnum() or c in "-_.") else "_"
                       for c in str(chat_id or "nochat"))[:60]
        path = _LOG_DIR / f"dump_{role}_{safe}_{time.strftime('%Y%m%d-%H%M%S')}.json"
        out = {"role": role, "chat_id": str(chat_id or ""),
               "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
               "messages": messages, "tools": tools}
        if extra:
            out.update(extra)
        path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return str(path)
    except Exception:
        return None
