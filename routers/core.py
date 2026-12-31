"""Core API-Router — Abort, Resume, Tool-Exec."""
import asyncio as _asyncio
import shutil as _shutil
import subprocess as _subprocess
import time as _time
import webbrowser as _webbrowser
import logging
import os
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from infra.run_control import (
    _step_skip_event, _abort_event,
    abort_chat_run, abort_unless_watched, set_user_answer, get_decision_id,
    request_graceful_stop, _run_abort_registry,
    request_pause_after_chunk, signal_resume, signal_abort_during_pause, pause_abort_signal_pending,
    is_pause_pending,
    is_pause_waiting, queue_steer, steer_queue_view,
    wake_loading_slots_for_run,
)
from infra.ask_user_governor import (
    cancel_timeout as _gov_cancel_timeout,
    is_timeout_answer_sent as _gov_timeout_sent,
    clear_throttle_state as _gov_clear_throttle_state,
)
from core.state import settings
import core.state as _state
from context.pause_state import load_pause_state
from tools.errors import tool_error_response as _tool_error_response, parse_tool_error as _parse_tool_error
from tools.runner import _run_inline_tool
from tools.runner import _APPROVAL_TOOLS as _INTERNAL_MUTATING_TOOLS

logger = logging.getLogger("hivemind.server")

router = APIRouter(prefix="", tags=["Core"])


@router.post("/abort")
async def abort_stream(req: Request):
    params = req.query_params
    chat_id = params.get("chat_id", "")
    silent = params.get("silent", "false").lower() == "true"

    if run_id := params.get("left_run", ""):
        abort_unless_watched(run_id)
        return {"ok": True, "mode": "unless_reloaded"}
    if not chat_id:
        return JSONResponse({"error": "chat_id missing"}, status_code=400)

    await abort_chat_run(chat_id)

    logger.info("[abort] chat=%s silent=%s", chat_id, silent)

    if silent:
        return JSONResponse({"ok": True, "mode": "silent_kill"})
    else:
        return JSONResponse({"ok": True, "mode": "resume_saved"})


@router.post("/api/run/{run_id}/resume")
async def resume_run(run_id: str, req: Request):
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"error": "JSON body expected"}, status_code=400)
    answer = body.get("answer", "")
    if not answer:
        return JSONResponse({"error": "Field 'answer' is required"}, status_code=400)
    _d_sent = str(body.get("decision_id", "") or "").strip()
    # STALE-PAUSE-CLEANUP (2026-09-19): route on a *waiting* pause only —
    # a leftover set event from an already-answered ask_user must not
    # swallow this decision.
    if not is_pause_waiting(run_id):
        return JSONResponse({"error": "Run not paused or not found"}, status_code=404)
    _gov_cancel_timeout(run_id)
    if _gov_timeout_sent(run_id):
        return JSONResponse({"error": "auto_answer_already_sent"}, status_code=409)
    _gov_clear_throttle_state(run_id)
    # DECISION-NONCE (2026-09-19): a decision for an already
    # answered/resolved pause is dropped (stale tab) instead of overwriting
    # the next question.
    _d_cur = get_decision_id(run_id)
    if _d_cur and _d_sent and _d_sent != _d_cur:
        return JSONResponse({"routed": "stale", "run_id": run_id})
    set_user_answer(run_id, answer)
    return {"status": "resumed", "run_id": run_id}


@router.post("/abort/step/{run_id}")
async def abort_step(run_id: str):
    ev = _step_skip_event(run_id)
    if ev:
        ev.set()
        return {"ok": True, "run_id": run_id, "action": "step_skip"}
    return JSONResponse({"ok": False, "reason": "run_id not found"}, status_code=404)


@router.post("/pause/{run_id}")
async def pause_run(run_id: str):
    if run_id not in _run_abort_registry:
        return JSONResponse({"ok": False, "reason": "run_id not found or not active"},
                            status_code=404)
    await request_pause_after_chunk(run_id)
    return {"status": "pause_requested", "run_id": run_id}


@router.post("/api/run/{run_id}/steer")
async def steer_run(run_id: str, req: Request):
    """Mid-run steering (2026-09-29): queue a typed message against a live
    run. The loop drains the queue at the next chunk/tool-round boundary and
    injects the text as user context; messages never steered are delivered
    after the run ends (frontend-side queue). SINCE 2026-10-04 a steer can
    carry IMAGES (screenshots, base64 or data-URL strings, max 4): they are
    injected as image_url content parts alongside the text."""
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"error": "JSON body expected"}, status_code=400)
    text = str(body.get("text", "") or "").strip()
    raw_images = body.get("images") or []
    if not isinstance(raw_images, list):
        return JSONResponse({"error": "'images' must be a list"}, status_code=400)
    if len(raw_images) > 4:
        return JSONResponse({"error": "max 4 images per steer"}, status_code=400)
    images = []
    for b in raw_images:
        if not isinstance(b, str) or len(b.strip()) < 32:
            return JSONResponse({"error": "each image must be a base64/data-URL string"},
                                status_code=400)
        if len(b) > 14_000_000:  # ~10 MB binary
            return JSONResponse({"error": "image too large (max ~10 MB)"}, status_code=400)
        images.append(b.strip())
    if not text and not images:
        return JSONResponse({"error": "Field 'text' or 'images' is required"}, status_code=400)
    if not queue_steer(run_id, text, images):
        return JSONResponse({"error": "run not active or not found"}, status_code=404)
    logger.info("[steer] queued for run_id=%s (%d chars, %d image(s), queue=%d)",
                run_id, len(text), len(images), len(steer_queue_view(run_id)))
    return {"status": "queued", "run_id": run_id,
            "images": len(images),
            "queue_len": len(steer_queue_view(run_id))}


@router.post("/resume/{run_id}")
async def resume_paused_run(run_id: str):
    success = signal_resume(run_id)
    if not success:
        return JSONResponse({"error": "no active pause for this run"},
                            status_code=409)
    return {"status": "resumed", "run_id": run_id}


@router.post("/abort/graceful/{run_id}")
async def abort_graceful(run_id: str):
    if run_id not in _run_abort_registry:
        return JSONResponse({"ok": False, "reason": "run_id not found or not active"}, status_code=404)
    await request_graceful_stop(run_id)
    if is_pause_pending(run_id):
        signal_abort_during_pause(run_id)
        return {"status": "graceful_stop_during_pause_aborted", "run_id": run_id}
    return {"status": "graceful_stop_requested", "run_id": run_id}


@router.post("/abort/{run_id}")
async def abort_run(run_id: str):
    # ABORT-DURING-APPROVAL (audit 2026-11-03): only a manual pause that has
    # not already been aborted owns the signal. A stale signal from an
    # earlier pause short-circuits the fallthrough to the run abort event,
    # which the approval wait actually watches.
    if is_pause_pending(run_id) and pause_abort_signal_pending(run_id):
        signal_abort_during_pause(run_id)
        return {"ok": True, "run_id": run_id, "action": "abort_during_pause"}
    ev = _abort_event(run_id)
    if ev:
        ev.set()
        wake_loading_slots_for_run(run_id)
        return {"ok": True, "run_id": run_id, "action": "abort"}
    return JSONResponse({"ok": False, "reason": "run_id not found"}, status_code=404)


@router.get("/pause-state/{chat_id}")
async def get_pause_state(chat_id: str):
    ps = load_pause_state(chat_id)
    if ps is None:
        return {"active": False}
    return {"active": True, **ps}


@router.get("/approval/pending/{run_id}")
async def approval_pending(run_id: str):
    """Recovery source for the approval buttons card: the approval_request
    SSE event is fire-and-forget, so a page reload during the pause loses
    the card while the run keeps waiting. The UI polls this while streaming."""
    from tools.runner import _pending_approval_info
    info = _pending_approval_info(run_id)
    if not info:
        return {"active": False}
    return {"active": True, **info}


@router.post("/approval/decide/{run_id}")
async def approval_decide(run_id: str, req: Request):
    """Decision endpoint for the approval card buttons. Routes by state:
    - pause already active (generation finished, gate waiting) -> resolve it
    - card staged during generation -> store a pre-decision that the gate
      consumes when execution reaches the call (no pause at all).
    Accepts plain "1"/"2"/"3" or "1|user note"."""
    try:
        body = await req.json()
    except ValueError:
        return JSONResponse({"error": "JSON body expected"}, status_code=400)
    # CARD COUNTDOWN OFF (2026-10-01): the approval card's checkbox cancels
    # the auto-approve countdown for this card — no answer involved, so this
    # branch runs BEFORE the answer-required validation.
    if isinstance(body, dict) and body.get("auto_timeout_off"):
        from tools import runner as _tr_ao
        _ev = _tr_ao._approval_auto_off_events.get(str(run_id))
        if _ev:
            _ev.set()
        return {"routed": "auto_timeout_off", "run_id": run_id}
    answer = str(body.get("answer", "") or "").strip()
    if not answer:
        return JSONResponse({"error": "Field 'answer' is required"}, status_code=400)
    _d_sent = str(body.get("decision_id", "") or "").strip()
    # STALE-PAUSE-CLEANUP (2026-09-19): only a *waiting* pause takes the
    # pause route. A set leftover event (ask_user already answered) used to
    # win this branch, silently dropping the pre-decision and forcing the
    # gate to pause a second time after generation finished.
    if is_pause_waiting(run_id):
        _gov_cancel_timeout(run_id)
        if _gov_timeout_sent(run_id):
            return JSONResponse({"error": "auto_answer_already_sent"}, status_code=409)
        _gov_clear_throttle_state(run_id)
        # DECISION-NONCE (2026-09-19): mismatch = decision for an
        # already resolved pause (stale tab) — drop it, do not apply it.
        _d_cur = get_decision_id(run_id)
        if _d_cur and _d_sent and _d_sent != _d_cur:
            return JSONResponse({"routed": "stale", "run_id": run_id})
        # G2 (full audit 2026-10-05): remember WHICH decision resolved this
        # pause. The gateway relays cards with decision_id+tool, so a second
        # surface (UI click, then phone tap within the mirror tick) arriving
        # with the same id is detected as a duplicate below instead of being
        # stored as a pre-decision that would silently approve the NEXT
        # gated call.
        from tools import runner as _tr_mem
        if len(_tr_mem._approval_resolved_ids) > 128:
            _tr_mem._approval_resolved_ids.clear()
        _tr_mem._approval_resolved_ids[str(run_id)] = _d_sent
        set_user_answer(run_id, answer)
        return {"routed": "pause", "run_id": run_id}
    from tools import runner as _tr
    # APPROVAL-TIMEOUT (2026-09-30): a decision arriving after the card was
    # auto-denied (duo_action_approval_timeout_s) is discarded ONCE — storing
    # it as a pre-decision would silently approve the NEXT gated call.
    if _tr._approval_expired.pop(str(run_id), None):
        return {"routed": "expired", "run_id": run_id}
    # G2 (full audit 2026-10-05): duplicate of an already-resolved card —
    # the pause route above stored this decision_id when it resolved. Drop
    # instead of pre-storing (same reasoning as the expired route).
    _prev_resolved = _tr._approval_resolved_ids.pop(str(run_id), None)
    if _d_sent and _prev_resolved and _d_sent == _prev_resolved:
        return {"routed": "duplicate", "run_id": run_id}
    _ans, _, _note = answer.partition("|")
    _ans_clean = _ans.strip()
    _pend = _tr._pending_approvals.get(str(run_id)) or {}
    # G2: store WHICH tool this decision was made for, so the gate's
    # tool-match guard can drop a late decision that answers a DIFFERENT
    # (newer) card. Empty = unknown (legacy payloads) → compatible.
    _tool = str(body.get("tool", "") or (_pend.get("tool", "") if isinstance(_pend, dict) else "") or "")
    _seen_hash = str(body.get("args_hash") or (_pend.get("args_hash") if isinstance(_pend, dict) else "") or "")
    _seen_key = str(body.get("approval_key") or (_pend.get("approval_key") if isinstance(_pend, dict) else "") or "")
    _ans_kind = _tr._parse_approval_answer(_ans_clean)
    if (
        _ans_kind in ("once", "repo")
        and isinstance(_pend, dict)
        and _pend
        and not _seen_hash
        and not _seen_key
    ):
        # Refuse blind approval while arguments are still streaming (full args unseen).
        return {"routed": "awaiting_args", "run_id": run_id}
    _tr._approval_pre_decisions[str(run_id)] = {
        "answer": _ans_clean,
        "note": _note.strip(),
        "tool": _tool,
        "args_hash": _seen_hash,
        "approval_key": _seen_key,
    }
    _tr._pending_approvals.pop(str(run_id), None)
    return {"routed": "preview", "run_id": run_id}


# ── INTERNAL-EXEC-HARDENING (2026-10-21) ─────────────────────────────────
# The endpoint is the route MCP/IDE take. Shell rights must not depend
# on the absence of a token alone.
_INTERNAL_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
# EXEC-CLASS (2026-10-31, MCP audit S2): start_background runs the same
# arbitrary shell as run_bash and install_package runs a package manager.
# They were missing here, so /internal/tool/exec let both through without
# HIVEMIND_INTERNAL_TOKEN ("read/write tools stay available").
_INTERNAL_TOKEN_GATED_TOOLS = {"run_bash", "shell", "run_python",
                               "start_background", "install_package",
                               # run_tests executes project test scripts
                               # (pytest/npm), browser evaluate runs arbitrary
                               # JS in the page.
                               "run_tests", "browser"}

# S1 (2026-10-31 handoff): the mutating class needs the same shared secret
# over HTTP, not just the exec class. Imported from the runner so the two
# cannot drift; mcp_* names are dynamic and mutating by rule (H7).


def _internal_host_allowed(host_header: str) -> bool:
    """Loopback only (like the MCP HTTP guard) to block DNS rebinding."""
    h = str(host_header or "").strip().lower()
    if not h:
        return True          # HTTP/1.0 clients without Host: no rebinding vector
    if h.startswith("["):
        host = h.split("]", 1)[0].lstrip("[")
    elif h.count(":") > 1:
        host = h
    else:
        host = h.rsplit(":", 1)[0] if ":" in h else h
    allowed = set(_INTERNAL_LOOPBACK_HOSTS)
    for extra in os.environ.get("MCP_HTTP_EXTRA_HOSTS", "").split(","):
        extra = extra.strip().lower()
        if extra:
            allowed.add(extra)
    return host in allowed


def _internal_exec_allowed(tool_name: str) -> tuple[bool, str]:
    """Exec and mutating tools over HTTP need the configured shared secret."""
    _name = str(tool_name or "")
    if (_name not in _INTERNAL_TOKEN_GATED_TOOLS
            and _name not in _INTERNAL_MUTATING_TOOLS
            and not _name.startswith("mcp_")):
        return True, ""
    if os.environ.get("HIVEMIND_INTERNAL_TOKEN", "").strip():
        return True, ""      # the token was already checked in the handler
    return False, ("exec/mutating tools are disabled over HTTP without "
                   "HIVEMIND_INTERNAL_TOKEN (read-only tools stay available)")


def _log_safe_name(name: str) -> str:
    """S11 (2026-10-31 audit): the raw tool name reaches the [INTERNAL-EXEC]
    log lines unfiltered - a newline inside it forges extra log entries
    (log injection). Only flattened single-line names are logged; the
    dispatch itself keeps using the raw name."""
    return " ".join(str(name or "").split())[:80]


@router.post("/internal/tool/exec")
async def internal_tool_exec(req: Request):
    try:
        body = await req.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)

    name = str(body.get("name", "") or "").strip()
    if not name:
        return JSONResponse({"ok": False, "error": "Missing tool name"}, status_code=400)

    args = body.get("args", {})
    if not isinstance(args, dict):
        return JSONResponse({"ok": False, "error": "args must be an object"}, status_code=400)

    _t_start = _time.time()
    if not _internal_host_allowed(req.headers.get("host", "")):
        logger.warning("[INTERNAL-EXEC] rejected: non-loopback Host %r (tool=%s)",
                        req.headers.get("host", ""), _log_safe_name(name))
        return JSONResponse({"ok": False, "error": "Host not allowed"}, status_code=403)
    _exec_ok, _exec_reason = _internal_exec_allowed(name)
    if not _exec_ok:
        logger.warning("[INTERNAL-EXEC] rejected: tool=%s reason=%s",
                       _log_safe_name(name), _exec_reason)
        return JSONResponse({"ok": False, "error": _exec_reason}, status_code=403)

    tool_mode = str(body.get("tool_mode", "mcp_agent") or "mcp_agent")
    include_websearch = bool(body.get(
        "include_websearch",
        bool(settings.get("duo_websearch_enabled", False)) and bool(_state._WEBSEARCH_AVAILABLE),
    ))
    from tools.definitions import git_tools_enabled as _gte_core
    include_git = bool(body["include_git"]) if "include_git" in body else _gte_core(settings)
    # SECURITY: workspace_lock NEVER comes from the request body. It is
    # derived server-side from the active configuration, so an attacker
    # cannot weaken the workspace-containment checks of the tools.
    from utils.workspace_resolve import get_placeholder_workspace as _ph_ws
    _ws_cfg = str(settings.get("workspace") or "").strip()
    _ws_env = os.environ.get("HIVEMIND_WORKSPACE", "").strip()
    workspace_lock = str(Path(_ws_cfg or _ws_env or _ph_ws()).expanduser().resolve())
    # SECURITY (optional): HIVEMIND_INTERNAL_TOKEN enforces a shared secret
    # for this endpoint. Without the variable set, the CSRF origin guard applies.
    _internal_token = os.environ.get("HIVEMIND_INTERNAL_TOKEN", "").strip()
    if _internal_token:
        import hmac
        _sent = str(req.headers.get("x-hivemind-internal-token") or "")
        if not _sent or not hmac.compare_digest(_sent, _internal_token):
            return JSONResponse({"ok": False, "error": "Missing or invalid internal token"}, status_code=403)
    model_for_limits = str(body.get("model_for_limits", "") or body.get("model", "") or "")

    tool_args = dict(args)
    if model_for_limits:
        tool_args["__model__"] = model_for_limits

    try:
        from tools.runner import _external_dispatch as _ext_cv
        _ext_token = _ext_cv.set(True)
        try:
            result = await _run_inline_tool(
                name,
                tool_args,
                workspace_lock=workspace_lock,
                tool_mode=tool_mode,
                include_websearch=include_websearch,
                include_git=include_git,
            )
        finally:
            _ext_cv.reset(_ext_token)
        terr = _parse_tool_error(result)
        logger.info("[INTERNAL-EXEC] tool=%s ok=%s elapsed=%.2fs bytes=%d",
                     _log_safe_name(name), terr is None, _time.time() - _t_start,
                     len(str(result).encode("utf-8", "replace")))
        return {"ok": terr is None, "result": result, "tool_error": terr}
    except Exception as e:
        return JSONResponse(
            {
                "ok": False,
                "error": f"{type(e).__name__}: {str(e)[:220]}",
                "result": _tool_error_response(
                    "TOOL_EXEC_EXCEPTION",
                    f"{type(e).__name__}: {str(e)[:220]}",
                    tool=name,
                    mode=tool_mode,
                ),
            },
            status_code=500,
        )


@router.get("/prefetch/stats")
async def prefetch_stats():
    """Prefetch telemetry for the settings panel.

    Lives here rather than in the gated debug router: the Prefetch card loads
    it every time the panel opens, so it has to stay reachable while
    debug_api_enabled is False. It exposes only the running averages the UI
    already shows - no internals.
    """
    avgs = settings.get("prefetch_agent_avgs", {}) or {}
    return {
        "prefetch_lead_seconds": float(settings.get("prefetch_lead_seconds", 8.0) or 8.0),
        "agent_avgs": [
            {"agent": agent, "avg_elapsed_s": float(v.get("elapsed", 0) if isinstance(v, dict) else v), "prefetch_fires_at": v.get("fires_at", 0) if isinstance(v, dict) else 0}
            for agent, v in avgs.items()
        ],
    }


@router.get("/run/preflight")
async def run_preflight_ep(mode: str = "", workspace: str = "", skip: str = ""):
    """{problems: [{level, title, fix, skippable}]} for a run in *mode* with the current setup."""
    from backend.llama_models import list_available_models
    from core.run_preflight import run_preflight
    problems = await _asyncio.to_thread(
        lambda: run_preflight(dict(settings), mode or str(settings.get("mode") or "auto"),
                              workspace, list(list_available_models() or []),
                              {s for s in skip.split(",") if s}))
    return {"problems": problems}


@router.get("/workspace/placeholder")
async def get_placeholder_workspace_info():
    """Return path and current contents of the built-in placeholder workspace."""
    from utils.workspace_resolve import (
        get_placeholder_workspace as _ph_ws,
        list_placeholder_entries as _ph_list,
    )
    ws_dir, files = await _asyncio.to_thread(
        lambda: (_ph_ws(create=True), _ph_list())
    )
    return {
        "ok": True,
        "path": str(ws_dir),
        "files": files,
        "count": len(files),
        "is_empty": len(files) == 0,
    }


def _active_run_busy() -> bool:
    """True when the engine has an active top-level or abort-registered run."""
    from infra import run_control as _rc
    if _rc._top_run_lock is not None and _rc._top_run_lock.locked():
        return True
    if _rc.get_top_run_lock().locked():
        return True
    return bool(_rc.get_active_top_run_id() or _rc.live_run_ids())


@router.post("/workspace/placeholder/clear")
async def post_placeholder_workspace_clear():
    """Clear all files inside the built-in placeholder workspace on new chat."""
    if _active_run_busy():
        return JSONResponse(
            {"ok": False, "error": "An active HiveMind run is in progress."},
            status_code=409,
        )
    from utils.workspace_resolve import (
        clear_placeholder_workspace as _ph_clear,
        get_placeholder_workspace as _ph_ws,
    )
    try:
        ws_dir = await _asyncio.to_thread(_ph_ws, create=True)
        cleared = await _asyncio.to_thread(_ph_clear)
    except (OSError, ValueError) as exc:
        logger.warning("[WS-PLACEHOLDER] clear failed: %s", exc)
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)
    return {"ok": True, "path": str(ws_dir), "cleared": int(cleared)}


def _find_chromium_app_browser() -> str | None:
    """Locate an installed Chromium-based browser that supports --app + --disable-gpu."""
    if os.name == "nt":
        for name in ("msedge", "chrome", "brave"):
            found = _shutil.which(name)
            if found and Path(found).is_file():
                return found
        candidates: list[Path] = []
        for env_key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = os.environ.get(env_key, "").strip()
            if not base:
                continue
            bp = Path(base)
            candidates.extend([
                bp / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                bp / "Google" / "Chrome" / "Application" / "chrome.exe",
                bp / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
            ])
        for cand in candidates:
            if cand.is_file():
                return str(cand)
        return None
    for name in ("chromium", "chromium-browser", "google-chrome", "microsoft-edge", "brave-browser"):
        found = _shutil.which(name)
        if found and Path(found).is_file():
            return found
    return None


def _ui_app_profile_dir() -> Path:
    """Isolated profile dir so --disable-gpu starts its own zero-VRAM browser process."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA", "").strip()
        root = Path(base) if base else Path.home()
        return root / "HiveMind" / "ui_app_profile"
    return Path.home() / ".cache" / "hivemind" / "ui_app_profile"


def launch_ui_browser(url: str, *, low_vram_app: bool = False) -> tuple[bool, str]:
    """Open the local HiveMind UI either in a zero-VRAM CPU app window or the default browser."""
    clean_url = str(url or "").strip()
    if not clean_url.startswith(("http://localhost:", "http://127.0.0.1:")):
        raise ValueError(f"Refusing non-loopback UI URL: {clean_url!r}")
    if low_vram_app:
        exe = _find_chromium_app_browser()
        if exe:
            profile_dir = _ui_app_profile_dir()
            profile_dir.mkdir(parents=True, exist_ok=True)
            cmd = [
                exe,
                f"--app={clean_url}",
                "--disable-gpu",
                "--disable-gpu-compositing",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
            ]
            popen_kw: dict = {
                "stdin": _subprocess.DEVNULL,
                "stdout": _subprocess.DEVNULL,
                "stderr": _subprocess.DEVNULL,
            }
            if os.name == "nt":
                popen_kw["creationflags"] = (
                    getattr(_subprocess, "DETACHED_PROCESS", 0x00000008)
                    | getattr(_subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                )
            else:
                popen_kw["start_new_session"] = True
            _subprocess.Popen(cmd, **popen_kw)
            return True, Path(exe).name
        _webbrowser.open(clean_url)
        return False, "default_browser"
    _webbrowser.open(clean_url)
    return True, "default_browser"


@router.post("/ui/open_app_window")
async def post_ui_open_app_window(req: Request):
    """Open HiveMind immediately in an isolated zero-VRAM CPU-rendered app window."""
    if not _internal_host_allowed(req.headers.get("host", "")):
        return JSONResponse({"ok": False, "error": "Host not allowed"}, status_code=403)
    raw_port = (
        os.environ.get("HIVEMIND_BOUND_PORT")
        or os.environ.get("HIVEMIND_PORT")
        or settings.get("server_port")
        or 8001
    )
    try:
        port = int(raw_port)
    except (TypeError, ValueError):
        port = 8001
    url = f"http://localhost:{port}"
    try:
        ok, launcher = await _asyncio.to_thread(launch_ui_browser, url, low_vram_app=True)
    except (OSError, ValueError) as exc:
        logger.warning("[UI] Zero-VRAM app window launch failed: %s", exc)
        return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=500)
    return {"ok": ok, "launcher": launcher, "url": url}
