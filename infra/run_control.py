"""Run control: abort/skip registries (extracted from server.py)."""
from __future__ import annotations
import asyncio, logging, sys, threading, time, uuid

logger = logging.getLogger("hivemind.run_control")

_chats_cache = {}
_cache_lock = threading.Lock()

_chat_abort_registry: dict[str, asyncio.Event] = {}
_chat_abort_lock: asyncio.Lock | None = None
_chat_active_run: dict[str, str] = {}

_run_abort_registry: dict[str, asyncio.Event] = {}
_run_abort_registry_ts: dict[str, float] = {}

_step_skip_registry: dict[str, asyncio.Event] = {}

def _get_abort_lock() -> asyncio.Lock:
    """Lazy init: create the asyncio.Lock on first use (Python 3.12 safe)."""
    global _chat_abort_lock
    if _chat_abort_lock is None:
        _chat_abort_lock = asyncio.Lock()
    return _chat_abort_lock


_top_run_lock: asyncio.Lock | None = None
_top_run_lock_loop: asyncio.AbstractEventLoop | None = None
_active_top_run_id: str = ""


def get_top_run_lock() -> asyncio.Lock:
    """Return a loop-scoped asyncio.Lock serializing top-level chat/scheduler runs."""
    global _top_run_lock, _top_run_lock_loop
    loop = asyncio.get_running_loop()
    if _top_run_lock is None or loop is not _top_run_lock_loop:
        _top_run_lock = asyncio.Lock()
        _top_run_lock_loop = loop
    return _top_run_lock


def get_active_top_run_id() -> str:
    """Return the run_id currently holding the top-level run lock (or empty string)."""
    return _active_top_run_id


def set_active_top_run_id(run_id: str) -> None:
    """Record the run_id currently holding the top-level run lock."""
    global _active_top_run_id
    _active_top_run_id = str(run_id or "")

def init_run_control(chats_cache=None, cache_lock=None,
                     abort_registry=None, abort_lock=None,
                     run_abort_registry=None, run_abort_registry_ts=None,
                     step_skip_registry=None):
    global _chats_cache, _cache_lock, _chat_abort_registry, _chat_abort_lock
    global _run_abort_registry, _run_abort_registry_ts, _step_skip_registry
    if chats_cache is not None:
        _chats_cache = chats_cache
    if cache_lock is not None:
        _cache_lock = cache_lock
    if abort_registry is not None:
        _chat_abort_registry = abort_registry
    if abort_lock is not None:
        _chat_abort_lock = abort_lock
    if run_abort_registry is not None:
        _run_abort_registry = run_abort_registry
    if run_abort_registry_ts is not None:
        _run_abort_registry_ts = run_abort_registry_ts
    if step_skip_registry is not None:
        _step_skip_registry = step_skip_registry
 
async def _get_abort_event(chat_id: str) -> asyncio.Event:
    async with _get_abort_lock():
        if chat_id not in _chat_abort_registry:
            _chat_abort_registry[chat_id] = asyncio.Event()
        return _chat_abort_registry[chat_id]
 
async def _clear_abort_event(chat_id: str):
    async with _get_abort_lock():
        _ev = _chat_abort_registry.get(chat_id)
        if _ev is None:
            _chat_abort_registry[chat_id] = asyncio.Event()
        else:
            # FIX: do NOT replace the event object, clear it in place.
            # Previously an interim ev.set() (stop click) got lost,
            # because the old object was replaced by a fresh unset one.
            _ev.clear()


def get_active_chat_run(chat_id: str) -> str:
    return _chat_active_run.get(str(chat_id or ""), "")


async def claim_chat_run(chat_id: str, run_id: str) -> str | None:
    """Atomically supersede any prior active run on chat_id, clear the chat
    abort event for the new run, and bind chat_id -> run_id."""
    if not chat_id:
        return None
    async with _get_abort_lock():
        prev_rid = _chat_active_run.get(chat_id)
        if prev_rid and prev_rid != run_id:
            prev_ev = _run_abort_registry.get(prev_rid)
            if prev_ev is not None:
                prev_ev.set()
            prev_pause_ev = _ABORT_DURING_PAUSE_SIGNALS.get(prev_rid)
            if prev_pause_ev is not None:
                prev_pause_ev.set()
        _ev = _chat_abort_registry.get(chat_id)
        if _ev is None:
            _chat_abort_registry[chat_id] = asyncio.Event()
        else:
            _ev.clear()
        _chat_active_run[chat_id] = run_id
        return prev_rid if (prev_rid and prev_rid != run_id) else None
 
def _is_aborted(chat_id: str) -> bool:
    ev = _chat_abort_registry.get(chat_id)
    return ev is not None and ev.is_set()

async def _cleanup_abort_registry():
    try:
        def _get_known_ids():
            with _cache_lock:
                return set(_chats_cache.keys())
        known_ids = await asyncio.to_thread(_get_known_ids)
        async with _get_abort_lock():
            stale = [cid for cid in list(_chat_abort_registry)
                     if cid not in known_ids]  # H-audit: a set event for an unknown chat is stale too
            for cid in stale:
                del _chat_abort_registry[cid]
        if stale:
            logger.debug("_abort_registry cleanup: %d orphaned events removed", len(stale))
    except (OSError, RuntimeError, KeyError, TypeError, AttributeError) as exc:
        logger.debug("abort-registry cleanup skipped: %s", exc)


# ═══════════════════════════════════════════════════════════════════════════════
#  Pause/Resume — Human-in-the-Loop
# ═══════════════════════════════════════════════════════════════════════════════

_pause_events: dict[str, asyncio.Event] = {}
_user_answers: dict[str, str] = {}
_user_questions: dict[str, str] = {}
_decision_ids: dict[str, str] = {}


async def initiate_pause(run_id: str, question: str):
    _user_questions[run_id] = question
    _pause_events[run_id] = asyncio.Event()
    # DECISION-NONCE (2026-09-19): every pause gets its own ID.
    # Decisions carry it along; an old card (second tab, late
    # answer) no longer matches and is dropped instead of overwriting the
    # NEXT question.
    _decision_ids[run_id] = uuid.uuid4().hex[:12]


def get_decision_id(run_id: str) -> str:
    """Id of the pause currently waiting (empty when none waits)."""
    return _decision_ids.get(run_id, "")


async def wait_for_resume(run_id: str, timeout_s: int = 600) -> str:
    event = _pause_events.get(run_id)
    if not event:
        return "[ask_user ERROR: no pause event]"
    # ABORT-WAKE (2026-11-21): watch the run's abort event alongside the pause
    # event so POST /abort?chat_id=... or POST /abort/{run_id} wakes
    # _destructive_gate and ask_user immediately instead of holding the top
    # run lock until timeout_s (600s) expires.
    abort_ev = _run_abort_registry.get(run_id)
    if abort_ev is not None and abort_ev.is_set():
        cleanup_pause(run_id)
        return "[ask_user ABORTED: run aborted]"
    if abort_ev is not None:
        pause_task = asyncio.create_task(event.wait())
        abort_task = asyncio.create_task(abort_ev.wait())
        try:
            done, pending = await asyncio.wait(
                {pause_task, abort_task},
                timeout=timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
        except asyncio.CancelledError:
            pause_task.cancel()
            abort_task.cancel()
            await asyncio.gather(pause_task, abort_task, return_exceptions=True)
            cleanup_pause(run_id)
            raise
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if not done:
            cleanup_pause(run_id)
            return f"[ask_user TIMEOUT: no response after {timeout_s}s]"
        if abort_task in done and pause_task not in done:
            cleanup_pause(run_id)
            return "[ask_user ABORTED: run aborted]"
    else:
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout_s)
        except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
            cleanup_pause(run_id)
            if isinstance(exc, asyncio.CancelledError):
                raise
            return f"[ask_user TIMEOUT: no response after {timeout_s}s]"
    answer = _user_answers.pop(run_id, "")
    # STALE-PAUSE-CLEANUP (2026-09-19): a resolved pause must leave the
    # registry. Until now only the timeout branch (and the approval gate's
    # dual-wait path) cleaned up — after an answered ask_user the dead entry
    # stayed in _pause_events/_decision_ids, so /approval/decide kept routing
    # staged-card decisions into the dead pause (set_user_answer landed
    # nowhere, the pre-decision was lost and the gate paused a second time).
    cleanup_pause(run_id)
    return answer


def is_pause_waiting(run_id: str) -> bool:
    """True only while a pause is registered AND not yet answered.

    A set (or missing) event means no pause is waiting: either the answer
    already arrived or it is a leftover from a resolved pause. Decision
    endpoints route on this instead of bare dict membership so stale
    entries cannot swallow fresh decisions."""
    ev = _pause_events.get(run_id)
    return ev is not None and not ev.is_set()


def set_user_answer(run_id: str, answer: str):
    event = _pause_events.get(run_id)
    if not event:
        _user_answers.pop(run_id, None)
        return
    _user_answers[run_id] = answer
    event.set()


def get_question(run_id: str) -> str | None:
    return _user_questions.get(run_id)


def cleanup_pause(run_id: str):
    # PAUSE-WAKE (2026-09-02): signal any pending wait_for_resume BEFORE removing
    # the event. If a run stops/aborts while ask_user is waiting (e.g. loop_detect
    # hard-stop or an external cancel), the waiter would otherwise hang or the
    # task would be orphaned while the UI showed "run cancelled" after a question.
    _ev = _pause_events.get(run_id)
    if _ev is not None:
        try:
            _ev.set()
        except (AttributeError, RuntimeError):
            pass
    _pause_events.pop(run_id, None)
    _user_answers.pop(run_id, None)
    _user_questions.pop(run_id, None)
    _decision_ids.pop(run_id, None)
    # P1 (edge audit 2026-11-03): a resolved pause must not leave a resume
    # signal behind - a later /abort would take the "abort_during_pause" path
    # and never set the real abort event.
    _RESUME_SIGNALS.pop(run_id, None)
    # The abort-during-pause flag must survive this wake-up: a waiter that
    # wakes at the same instant must still see the user's stop. It is cleared
    # in cleanup_pause_state() at run end.


# -- Run-Abort Registry (per-run_id, not chat_id) --

def _register_step_skip(run_id: str) -> asyncio.Event:
    ev = asyncio.Event()
    _step_skip_registry[run_id] = ev
    return ev


def _step_skip_event(run_id: str) -> asyncio.Event | None:
    return _step_skip_registry.get(run_id)


def _clear_step_skip(run_id: str):
    ev = _step_skip_registry.get(run_id)
    if ev:
        ev.clear()


def _unregister_step_skip(run_id: str):
    _step_skip_registry.pop(run_id, None)


def _register_abort(run_id: str) -> asyncio.Event:
    now = time.time()
    stale = [rid for rid, ts in _run_abort_registry_ts.items() if now - ts > 7200]
    for rid in stale:
        _unregister_abort(rid)
    ev = asyncio.Event()
    _run_abort_registry[run_id] = ev
    _run_abort_registry_ts[run_id] = now
    return ev


def _unregister_abort(run_id: str):
    _run_abort_registry.pop(run_id, None)
    _run_abort_registry_ts.pop(run_id, None)
    _steer_queue.pop(run_id, None)
    _step_skip_registry.pop(run_id, None)
    _pev = _pause_events.pop(run_id, None)
    if _pev is not None:
        _pev.set()
    _user_answers.pop(run_id, None)
    _user_questions.pop(run_id, None)
    _decision_ids.pop(run_id, None)
    _graceful_stop_flags.pop(run_id, None)
    _PAUSE_AFTER_CHUNK_FLAGS.pop(run_id, None)
    _RESUME_SIGNALS.pop(run_id, None)
    _ABORT_DURING_PAUSE_SIGNALS.pop(run_id, None)
    for _cid, _rid in list(_chat_active_run.items()):
        if _rid == run_id:
            _chat_active_run.pop(_cid, None)
    _gov_mod = sys.modules.get("infra.ask_user_governor")
    _gov_cleanup = getattr(_gov_mod, "cleanup_governor", None)
    if callable(_gov_cleanup):
        _gov_cleanup(run_id)
    _runner_mod = sys.modules.get("tools.runner")
    _runner_clear = getattr(_runner_mod, "clear_run_state", None)
    if callable(_runner_clear):
        _runner_clear(run_id)


def _abort_event(run_id: str) -> asyncio.Event | None:
    return _run_abort_registry.get(run_id)


# -- Graceful Stop Registry (per-run_id) --
_graceful_stop_flags: dict[str, bool] = {}


async def request_graceful_stop(run_id: str) -> None:
    _graceful_stop_flags[run_id] = True
    logger.info("[graceful_stop] requested for run_id=%s", run_id)


def is_graceful_stop_requested(run_id: str) -> bool:
    return _graceful_stop_flags.get(run_id, False)


def clear_graceful_stop(run_id: str) -> None:
    _graceful_stop_flags.pop(run_id, None)


def is_pause_pending(run_id: str) -> bool:
    """True only while a pause still WAITS. A resume signal that was already
    set belongs to a resolved pause and must not swallow an abort."""
    _sig = _RESUME_SIGNALS.get(run_id)
    return (is_pause_requested(run_id) or is_pause_waiting(run_id)
            or (_sig is not None and not _sig.is_set()))


# -- Manual Pause Registry (per-run_id) --
_PAUSE_AFTER_CHUNK_FLAGS: dict[str, bool] = {}
_RESUME_SIGNALS: dict[str, asyncio.Event] = {}
_ABORT_DURING_PAUSE_SIGNALS: dict[str, asyncio.Event] = {}


async def request_pause_after_chunk(run_id: str) -> None:
    _PAUSE_AFTER_CHUNK_FLAGS[run_id] = True
    logger.info("[pause] requested for run_id=%s", run_id)


def is_pause_requested(run_id: str) -> bool:
    return _PAUSE_AFTER_CHUNK_FLAGS.get(run_id, False)


def clear_pause_request(run_id: str) -> None:
    _PAUSE_AFTER_CHUNK_FLAGS.pop(run_id, None)


def get_resume_signal(run_id: str) -> asyncio.Event:
    if run_id not in _RESUME_SIGNALS:
        _RESUME_SIGNALS[run_id] = asyncio.Event()
    return _RESUME_SIGNALS[run_id]


def signal_resume(run_id: str) -> bool:
    sig = _RESUME_SIGNALS.get(run_id)
    if sig is None:
        return False
    sig.set()
    return True


def get_abort_during_pause_signal(run_id: str) -> asyncio.Event:
    if run_id not in _ABORT_DURING_PAUSE_SIGNALS:
        _ABORT_DURING_PAUSE_SIGNALS[run_id] = asyncio.Event()
    return _ABORT_DURING_PAUSE_SIGNALS[run_id]


def signal_abort_during_pause(run_id: str) -> bool:
    sig = _ABORT_DURING_PAUSE_SIGNALS.get(run_id)
    if sig is None:
        return False
    sig.set()
    return True


def pause_abort_signal_pending(run_id: str) -> bool:
    """True only when a manual pause registered an UNSET abort signal.

    A signal left over from an earlier manual pause stays in the dict for the
    run; signal_abort_during_pause() would then return True without waking an
    approval waiter. /abort must fall through to the run abort event in that
    case (audit 2026-11-03).
    """
    sig = _ABORT_DURING_PAUSE_SIGNALS.get(run_id)
    return sig is not None and not sig.is_set()


def finish_manual_pause(run_id: str) -> None:
    """Drop manual-pause signals once the pause wait completes cleanly.

    Clearing `_resume_sig` alone left both dicts holding unset asyncio.Events,
    so `is_pause_pending(run_id) and pause_abort_signal_pending(run_id)` stayed
    True after pause+resume and intercepted later `POST /abort/{run_id}` calls.
    """
    _PAUSE_AFTER_CHUNK_FLAGS.pop(run_id, None)
    _RESUME_SIGNALS.pop(run_id, None)
    _ABORT_DURING_PAUSE_SIGNALS.pop(run_id, None)


async def wait_manual_pause(run_id: str, chat_id: str | None = None) -> bool:
    """Wait until manual pause is resumed or aborted; return True if aborted."""
    resume_sig = get_resume_signal(run_id)
    abort_pause_sig = get_abort_during_pause_signal(run_id)
    chat_abort_ev = await _get_abort_event(chat_id) if chat_id else None
    run_abort_ev = _abort_event(run_id) if run_id else None
    wait_tasks = [
        asyncio.create_task(resume_sig.wait()),
        asyncio.create_task(abort_pause_sig.wait()),
    ]
    if chat_abort_ev is not None:
        wait_tasks.append(asyncio.create_task(chat_abort_ev.wait()))
    if run_abort_ev is not None:
        wait_tasks.append(asyncio.create_task(run_abort_ev.wait()))
    try:
        _, pending = await asyncio.wait(
            wait_tasks, return_when=asyncio.FIRST_COMPLETED,
        )
    except asyncio.CancelledError:
        for t in wait_tasks:
            t.cancel()
        await asyncio.gather(*wait_tasks, return_exceptions=True)
        finish_manual_pause(run_id)
        raise
    for t in pending:
        t.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    aborted = (
        abort_pause_sig.is_set()
        or (chat_abort_ev is not None and chat_abort_ev.is_set())
        or (run_abort_ev is not None and run_abort_ev.is_set())
    )
    finish_manual_pause(run_id)
    return aborted


def cleanup_pause_state(run_id: str) -> None:
    _PAUSE_AFTER_CHUNK_FLAGS.pop(run_id, None)
    _RESUME_SIGNALS.pop(run_id, None)
    _ABORT_DURING_PAUSE_SIGNALS.pop(run_id, None)


def wake_loading_slots_for_run(run_id: str) -> None:
    """Wake any model slot currently loading for the aborted active top-level run."""
    if not run_id or run_id != _active_top_run_id:
        return
    try:
        from backend.llama_server_manager import manager as _lsm
        for _s in getattr(_lsm, "_slots", ()) or ():
            if getattr(_s, "_loading", False) and getattr(_s, "_wait_abort_ev", None) is not None:
                _s.abort_wait()
    except (ImportError, AttributeError, RuntimeError):
        pass


async def abort_chat_run(chat_id: str) -> str:
    """Atomically set chat abort event and signal any currently claimed run_id."""
    cid = str(chat_id or "")
    if not cid:
        return ""
    async with _get_abort_lock():
        ev = _chat_abort_registry.get(cid)
        if ev is None:
            ev = asyncio.Event()
            _chat_abort_registry[cid] = ev
        ev.set()
        active_rid = _chat_active_run.get(cid, "")
        if active_rid:
            run_ev = _run_abort_registry.get(active_rid)
            if run_ev is not None:
                run_ev.set()
            if is_pause_pending(active_rid) and pause_abort_signal_pending(active_rid):
                signal_abort_during_pause(active_rid)
            wake_loading_slots_for_run(active_rid)
        return active_rid


# -- A page that closes, or only reloads --
# The browser does not say which of the two it is, so the stop waits: a
# reloaded page asks for the journal of its run after 2 to 5 seconds, a closed
# one never does.
_PAGE_RELOAD_S = 20.0
_left_runs: dict[str, asyncio.Task] = {}


def abort_unless_watched(run_id: str) -> None:
    """Stop this run in _PAGE_RELOAD_S seconds unless run_is_watched() comes first."""
    async def _later() -> None:
        await asyncio.sleep(_PAGE_RELOAD_S)
        _left_runs.pop(run_id, None)
        logger.info("[abort] run=%s: its page was closed", run_id)
        for cid, rid in list(_chat_active_run.items()):
            if rid == run_id:
                await abort_chat_run(cid)
        if ev := _run_abort_registry.get(run_id):
            ev.set()

    run_is_watched(run_id)
    from utils.bg_tasks import spawn
    _left_runs[run_id] = spawn(_later(), name=f"left-{run_id}")


def run_is_watched(run_id: str) -> None:
    if task := _left_runs.pop(run_id, None):
        task.cancel()


# -- Mid-run steering queue (per run_id; 2026-09-29) --
# The frontend queues typed messages while a run streams (ZCode-style);
# "steer" injects them at the next chunk/tool-round boundary, unsteered
# ones are delivered after the run ends. Registry mirrors the pause
# machinery above: keyed by run_id, active-run check via the run-abort
# registry (a run_id only exists there while its generator is live).

_steer_queue: dict[str, list[dict]] = {}
_MAX_STEER_PER_RUN = 16


def queue_steer(run_id: str, text: str, images=None) -> bool:
    """Queue a user message for an ACTIVE run. False = run not registered.
    SINCE 2026-10-04 a steer can carry IMAGES (screenshots, base64/data-URL):
    entries are dicts {"text", "images"} - legacy string entries are
    normalised on drain."""
    _rid = str(run_id or "").strip()
    _txt = str(text or "").strip()
    if not _rid or (not _txt and not (images or [])):
        return False
    if _rid not in _run_abort_registry:
        return False
    _imgs = [str(b).strip() for b in (images or []) if str(b or "").strip()]
    q = _steer_queue.setdefault(_rid, [])
    if len(q) >= _MAX_STEER_PER_RUN:
        return False
    q.append({"text": _txt, "images": _imgs})
    return True


def drain_steer_messages(run_id: str) -> list:
    """Atomically take all queued steer messages (loop side, at a boundary).
    Returns list of dicts {"text", "images"} - legacy strings normalised."""
    return [
        {"text": item, "images": []} if isinstance(item, str) else item
        for item in _steer_queue.pop(str(run_id or ""), [])
    ]


def user_is_waiting(run_id: str) -> bool:
    """The user wants something from this run (stop, pause, a new message), so
    a tool that only waits should come back."""
    ev = _abort_event(run_id)
    return bool((ev is not None and ev.is_set()) or _is_aborted(run_id)
                or is_graceful_stop_requested(run_id) or is_pause_pending(run_id)
                or _steer_queue.get(run_id))


def steer_queue_view(run_id: str) -> list:
    """Copy of the queued messages (endpoint/UI side)."""
    return list(_steer_queue.get(str(run_id or ""), []))




def live_run_ids() -> list[str]:
    """Run ids that currently have a live abort event (user or automation)."""
    import time as _time
    now = _time.time()
    out = []
    for rid, ts in list(_run_abort_registry_ts.items()):
        if now - float(ts) <= 7200 and rid in _run_abort_registry:
            out.append(str(rid))
    return out
