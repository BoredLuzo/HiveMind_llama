"""Resume block management (extracted from server.py)."""
from __future__ import annotations
import logging
from typing import Awaitable, Callable

from context.chat import _load_chat_context, _mutate_chat_context

logger = logging.getLogger("hivemind.resume")
# Injected via init_resume_deps(); None until then.
build_resume_block: Callable[..., dict] | None = None
load_resume_data: Callable[[dict], dict | None] | None = None
_clear_abort_event: Callable[[str], Awaitable] | None = None
_is_aborted: Callable[[str], bool] | None = None


def init_resume_deps(build_resume_block_fn=None, load_resume_data_fn=None,
                     clear_abort_event_fn=None, is_aborted_fn=None):
    global build_resume_block, load_resume_data, _clear_abort_event, _is_aborted
    if build_resume_block_fn:
        build_resume_block = build_resume_block_fn
    if load_resume_data_fn:
        load_resume_data = load_resume_data_fn
    if clear_abort_event_fn:
        _clear_abort_event = clear_abort_event_fn
    if is_aborted_fn:
        _is_aborted = is_aborted_fn


def _write_resume_block(
    # SHUTDOWN SEMANTICS (2026-10-15, widerspruchsklaerung): this function is
    # only ever REACHED on controlled shutdowns (abort, graceful stop, chunk
    # checkpoint, engine shutdown with working finally). A hard kill
    # (TerminateProcess/power) never writes one HERE — resume then works from
    # the LAST chunk_checkpoint written earlier in the run (all advance paths
    # persist since 2026-10-14). Log line "Block saved (hard_stop)" therefore
    # means: engine shutdown ran the finally path and saved what was done.
    chat_id:          str,
    workspace:        str,
    chunks_total:     int,
    chunks_done:      list[str],
    chunks_remaining: list[dict],
    written_files:    list[str],
    last_summary:     str,
    plan_msgs:        list,
    explore_ctx:      str,
    halt_reason:      str = "user_abort",
    graceful_stop_chunk_index: int | None = None,
    pending_send_files: list[str] | None = None,
):
    def _apply(ctx: dict):
        if build_resume_block is None:
            raise RuntimeError("resume deps not initialized (init_resume_deps)")
        _block = build_resume_block(
            workspace=workspace,
            chunks_total=chunks_total,
            chunks_done=chunks_done,
            chunks_remaining=chunks_remaining,
            written_files=written_files,
            last_summary=last_summary,
            plan_msgs=plan_msgs,
            explore_ctx=explore_ctx,
            pending_send_files=pending_send_files,
        )
        ctx.update(_block)
        ctx["halt_reason"] = halt_reason
        if halt_reason == "graceful_stop":
            ctx["last_chunk_clean_committed"] = True
            if graceful_stop_chunk_index is not None:
                ctx["graceful_stop_after_chunk"] = graceful_stop_chunk_index

    _mutate_chat_context(chat_id, _apply)
    # HONEST PERSIST (2026-10-14): the mutation silently no-opped when the
    # chat had no context file (API runs without a session) — the log below
    # claimed "Block saved" while nothing reached disk. Verify instead of
    # trusting the write.
    try:
        from context.chat import _load_chat_context as _lc
        _chk = _lc(chat_id) or {}
        _persisted = bool(_chk.get("resume")) and _chk.get("halt_reason") == halt_reason
    except (ImportError, OSError, AttributeError, TypeError, ValueError):
        _persisted = False
    if _persisted:
        logger.info("[resume] Block saved: %d/%d chunks done, halt_reason=%s, chat=%s",
                    len(chunks_done), chunks_total, halt_reason, chat_id)
    else:
        logger.warning(
            "[resume] Block NOT persisted for chat=%s (halt_reason=%s) — "
            "resume will start fresh; check _ctx_path_for_chat",
            chat_id, halt_reason)


def _load_resume_block(chat_id: str) -> dict | None:
    if load_resume_data is None:
        raise RuntimeError("resume deps not initialized (init_resume_deps)")
    ctx = _load_chat_context(chat_id)
    return load_resume_data(ctx)


def _clear_resume_block(chat_id: str):
    _mutate_chat_context(chat_id, lambda ctx: ctx.pop("resume", None))


async def _try_resume(chat_id: str, emit_fn) -> tuple[dict | None, list]:
    if _clear_abort_event is None:
        raise RuntimeError("resume deps not initialized (init_resume_deps)")
    await _clear_abort_event(chat_id)
    data = _load_resume_block(chat_id)
    if not data:
        return None, []

    _resume_ctx = str(data.get("explore_ctx", "") or "").strip()
    if len(_resume_ctx) < 30 and not data["resume"].get("chunks_done"):
        logger.info(
            "[resume] weak explore_ctx (%d chars) — discard resume, re-explore, chat=%s",
            len(_resume_ctx), chat_id,
        )
        _clear_resume_block(chat_id)
        return None, []

    r                = data["resume"]
    chunks_done      = r.get("chunks_done", [])
    chunks_remaining = r.get("chunks_remaining", [])
    changed          = r.get("changed_files")
    _sse = await emit_fn({
        "type": "system",
        "msg": (
            f"▶ Resuming: {len(chunks_done)}/{r.get('chunks_total', '?')} chunks already done.\n"
            f"Done: {', '.join(chunks_done) or '—'}\n"
            f"Continuing with: {chunks_remaining[0].get('title', 'Chunk') if chunks_remaining else '—'}"
            + (f"\nChanged since then: {', '.join(changed)}" if changed else "")
        ),
    })
    logger.info("[resume] Starting resume: %d chunks remaining, chat=%s",
                len(chunks_remaining), chat_id)
    return data, ([_sse] if _sse else [])


def open_parts(parts: list, start: int, task: str) -> list[dict]:
    """The parts of a run still to do. A run without parts has only empty
    entries, one per round: what is left of it is its task."""
    left = parts[start:]
    if left and not any(left):
        left = [task]
    return [{"title": str(p.get("title") if isinstance(p, dict) else p)} for p in left]


async def _check_abort_and_maybe_save_resume(
    *,
    chat_id:          str,
    workspace:        str,
    chunks_total:     int,
    chunks_done:      list,
    chunks_remaining: list,
    written_files:    list,
    last_summary:     str,
    plan_msgs:        list,
    explore_ctx:      str,
    emit_fn,
    pending_send_files: list[str] | None = None,
) -> tuple[bool, list]:
    if _is_aborted is None:
        raise RuntimeError("resume deps not initialized (init_resume_deps)")
    if not _is_aborted(chat_id):
        return False, []
    if chunks_remaining:
        _write_resume_block(
            chat_id          = chat_id,
            workspace        = workspace,
            chunks_total     = chunks_total,
            chunks_done      = chunks_done,
            chunks_remaining = chunks_remaining,
            written_files    = written_files,
            last_summary     = last_summary,
            plan_msgs        = plan_msgs,
            explore_ctx      = explore_ctx,
            pending_send_files = pending_send_files,
        )
        _sse = await emit_fn({
            "type": "system",
            "msg":  (
                f"⏸ Interrupted after {len(chunks_done)}/{chunks_total} chunks. "
                f"Resume saved — send a new message to continue."
            ),
        })
        return True, ([_sse] if _sse else [])
    else:
        _clear_resume_block(chat_id)
    return True, []
