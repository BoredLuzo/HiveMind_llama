"""Tool handlers: miscellaneous helpers (datetime/task_complete/subagent) (part of tools/handlers, extracted from tools/handlers.py)."""

from __future__ import annotations

from pathlib import Path
from tools.errors import tool_error_response as _tool_error_response
import json



async def _inline_tool_subagent_research(args: dict, workspace: Path, workspace_lock: str | None) -> str:


    task = str(args.get("task", "")).strip()
    if not task:
        return _tool_error_response(
            "MISSING_ARG", "task is required", tool="subagent_research")
    try:
        from core.subagent_lite import run_research
        return await run_research(task, workspace_lock=workspace_lock, workspace_dir=workspace)
    except Exception as e:
        return _tool_error_response(
            "SUBAGENT_FAILED",
            f"subagent_research failed: {type(e).__name__}: {str(e)[:160]} "
            "— research inline.",
            tool="subagent_research")


async def _inline_tool_remember(args: dict, _workspace: Path, _workspace_lock: str | None) -> str:
    """R4 (owner): the agent saves durable facts itself - same HiveMindMemory
    the auto-extraction feeds, so the fact is injected into every later run.
    Empty value deletes the key."""
    key = str(args.get("key") or "").strip()
    value = str(args.get("value") or "").strip()
    if not key:
        return _tool_error_response(
            "MISSING_ARG", "key is required", tool="remember")
    try:
        from core import state as _cs
        _mem = getattr(getattr(_cs, "pipeline", None), "memory", None)
        if _mem is None:
            return _tool_error_response(
                "MEMORY_UNAVAILABLE", "memory is not initialized",
                tool="remember")
        if value:
            _mem.remember(key, value)
            return f"[remember] {key} = {value}"
        if _mem.forget(key):
            return f"[remember] {key} deleted."
        return f"[remember] {key} was not stored."
    except (OSError, ValueError, TypeError) as _rm_err:
        return _tool_error_response(
            "REMEMBER_FAILED", f"memory write failed: {_rm_err}",
            tool="remember")


async def _inline_tool_get_datetime(args: dict, _workspace: Path, _workspace_lock: str | None) -> str:
    """Return the current local date, time, weekday and timezone offset."""
    from datetime import datetime
    _now = datetime.now()
    _tz = _now.astimezone().strftime("%z")
    try:
        _tzname = _now.astimezone().tzname() or ""
    except (ValueError, TypeError, OSError, OverflowError):
        _tzname = ""
    return (
        f"[get_datetime]\n"
        f"Current local date/time: {_now.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"Weekday: {_now.strftime('%A')}\n"
        f"Timezone: UTC{_tz}{' (' + _tzname + ')' if _tzname else ''}"
    )


async def _inline_tool_task_complete(args: dict, _workspace: Path, _workspace_lock: str | None) -> str:
    """Handle task_complete — return structured status confirmation."""
    def _parse_task_complete_status(raw) -> dict:
        if isinstance(raw, dict):
            return raw
        if not raw:
            return {}
        _s = str(raw).strip()
        try:
            _parsed = json.loads(_s)
            if isinstance(_parsed, dict):
                return _parsed
        except (json.JSONDecodeError, ValueError):
            pass
        try:
            import ast as _ast  # noqa: E402
            _parsed = _ast.literal_eval(_s)
            if isinstance(_parsed, dict):
                return _parsed
        except (ValueError, TypeError, SyntaxError):
            pass
        if _s in ("completed", "blocked", "partial"):
            return {"build_status": _s}
        return {"raw": _s}

    def _as_items(val) -> list[str]:
        if val is None or isinstance(val, bool):
            return []
        if isinstance(val, (list, tuple)):
            return [
                str(x).strip() for x in val
                if x is not None and not isinstance(x, bool) and str(x).strip()
            ]
        if isinstance(val, str):
            _txt = val.strip()
            return [_txt] if _txt else []
        return []

    status = _parse_task_complete_status(args.get("status", {}))
    completed = _as_items(status.get("completed")) or _as_items(args.get("completed"))
    for _src in (status, args):
        for _key in ("summary", "message", "report", "findings", "raw"):
            for _item in _as_items(_src.get(_key)):
                if _item not in completed:
                    completed.append(_item)
    blockers = _as_items(status.get("blockers")) or _as_items(args.get("blockers"))
    _reason = str(args.get("reason") or "").strip()
    if _reason and _reason not in blockers:
        blockers.append(_reason)
    build_status = status.get("build_status") or args.get("build_status") or "untested"
    _more_raw = args.get("more_work_remaining")
    if _more_raw is None:
        _more_raw = status.get("more_work_remaining")
    _explicit_false = (
        _more_raw is False
        or (isinstance(_more_raw, str) and _more_raw.strip().lower() in ("false", "0", "no"))
    )
    _more_work = (not _explicit_false) and (
        _more_raw is True
        or (isinstance(_more_raw, str) and _more_raw.strip().lower() in ("true", "1", "yes"))
        or (_more_raw is None and str(build_status or "").strip().lower() in ("in_progress", "partial"))
    )
    # COMPLETION-HONESTY (2026-11-30): "passing" next to open blockers is not a
    # full verification (live: browser smoke blocked -> UI never exercised).
    # The badge must not claim more than what was verified.
    _build_badge = build_status
    if blockers and str(build_status or "").strip().lower() in (
            "passing", "completed", "success"):
        _build_badge = "tests_only"
    if _more_work:
        lines = [f"[task_complete: CHECKPOINT - continuing run] Build: {_build_badge}"]
    else:
        lines = [f"[task_complete] Build: {_build_badge}"]
    if _build_badge != build_status:
        lines.append(
            "Verification: tests only \u2014 open blocker(s) prevent a full "
            "verification.")
    if completed:
        lines.append("Completed:\n  - " + "\n  - ".join(completed))
    else:
        lines.append("Completed: (none reported)")
    if blockers:
        lines.append("Blockers:\n  - " + "\n  - ".join(blockers))
    else:
        lines.append("Blockers: none")
    if _more_work:
        lines.append(
            "Next: more_work_remaining=true — the run stays OPEN. Continue immediately "
            "with the remaining work using tools; call task_complete with "
            "more_work_remaining=false once the ENTIRE request is complete."
        )
    return "\n".join(lines)
