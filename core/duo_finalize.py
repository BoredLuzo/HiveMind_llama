"""Duo finalization: the run's closing sequence (2026-11-05 split 2.1).

Extracted from run_code_duo verbatim (stop-reason ladder → final
auto-commit/push → checkpoint consolidation → resume safety net →
project-state save → run audit → send-file delivery → done event →
post-done cleanup/spawns). Runs ONCE per run, after the chunk loop —
no loop control, pure emit order. The done event is the terminal emit
of this path; the runner yields this generator last.
"""
from __future__ import annotations

import dataclasses
import inspect
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from typing import TYPE_CHECKING

import asyncio
import logging
import time
from datetime import datetime

from core.run_context import is_ctx_aborted, stop_detail_extra
from hive_functions.loop_machine import AgentState

if TYPE_CHECKING:
    from context.project_state import ProjectState

logger = logging.getLogger("hivemind.duo")


def _accepts_kwarg(fn, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    if name in sig.parameters:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


_ABORTED_LEARNING = object()


async def _await_with_abort(coro, abort_check: Callable[[], bool], poll_s: float = 0.25):
    """Await *coro*, cancelling it promptly when *abort_check()* turns True."""
    task = asyncio.ensure_future(coro)
    try:
        while not task.done():
            if abort_check():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                return _ABORTED_LEARNING
            await asyncio.wait({task}, timeout=poll_s)
        return task.result()
    except asyncio.CancelledError:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        raise


async def _learn_from_run_stream(
    ctx, *, workspace: str, files: list[str], verdict, issues: list[str],
    focus: list[str], tx, preferred_model: str = "",
) -> AsyncIterator[dict]:
    """New notes, then merge and save them, then at most one skill from the
    repeated ones: each step works on what the last one stored and reports
    visible [Learning] status events before the run ends."""
    from learning.insights import changes_excerpt

    def _aborted() -> bool:
        return bool(getattr(ctx, "run_id", None) and is_ctx_aborted(ctx))

    if files and not _aborted():
        yield {"type": "status", "content": "[Learning] Extracting project insights…"}
        try:
            changes = await asyncio.to_thread(changes_excerpt, files, workspace, tx)
        except (OSError, ValueError, RuntimeError) as _ce_err:
            logger.warning("[Learning] changes_excerpt failed: %s", _ce_err)
            changes = ""
        _ie_kwargs: dict = dict(
            task=ctx.user_input, written_files=files, critic_verdict=verdict,
            critic_issues=issues, workspace=workspace, changes=changes,
        )
        if preferred_model and _accepts_kwarg(ctx.run_insight_extractor, "preferred_model"):
            _ie_kwargs["preferred_model"] = preferred_model
        _ie_res = await _await_with_abort(ctx.run_insight_extractor(**_ie_kwargs), _aborted)
        if _ie_res is _ABORTED_LEARNING:
            yield {"type": "status", "content": "[Learning] Stopped."}
            return
        if isinstance(_ie_res, tuple) and len(_ie_res) in (2, 3):
            _saved_n = _ie_res[0]
            _used_mdl = _ie_res[1]
            _issue = _ie_res[2] if len(_ie_res) == 3 else ""
            _mdl_sfx = f" ({_used_mdl})" if _used_mdl else ""
            if _saved_n > 0:
                yield {"type": "status", "content": f"[Learning] Saved {_saved_n} project insight(s){_mdl_sfx}."}
            elif _issue in ("low RAM", "busy", "no model available"):
                yield {"type": "status", "content": f"[Learning] Insight extraction skipped ({_issue})."}
            elif _issue:
                yield {"type": "status", "content": f"[Learning] Insight extraction failed — {_issue}{_mdl_sfx}."}
            else:
                yield {"type": "status", "content": "[Learning] No new project insights."}
    if not ctx.pipeline.memory or _aborted():
        return
    await asyncio.to_thread(
        ctx.run_soul_cycle, ctx.pipeline.memory, ctx.settings, focus, workspace=workspace)
    if ctx.settings.get("soul_skill_writing", False) and not _aborted():
        yield {"type": "status", "content": "[Learning] Checking repeated notes for a new skill…"}
        _sd_kwargs: dict = {}
        if preferred_model and _accepts_kwarg(ctx.run_skill_distillation, "preferred_model"):
            _sd_kwargs["preferred_model"] = preferred_model
        _sd_errors: list[str] = []
        if _accepts_kwarg(ctx.run_skill_distillation, "errors_out"):
            _sd_kwargs["errors_out"] = _sd_errors
        _created = await _await_with_abort(ctx.run_skill_distillation(workspace, **_sd_kwargs), _aborted)
        if _created is _ABORTED_LEARNING:
            yield {"type": "status", "content": "[Learning] Stopped."}
            return
        if isinstance(_created, str) and _created:
            yield {
                "type": "status",
                "content": f"[Learning] Created skill '{_created}' (disabled — turn on in Skills).",
            }
        elif _sd_errors:
            yield {"type": "status", "content": f"[Learning] Skill writing skipped — {_sd_errors[-1]}."}


async def _learn_from_run(ctx, *, workspace: str, files: list[str], verdict, issues: list[str],
                          focus: list[str], tx, preferred_model: str = "") -> None:
    """Drain _learn_from_run_stream() for non-streaming callers/tests."""
    async for _ev in _learn_from_run_stream(
        ctx, workspace=workspace, files=files, verdict=verdict,
        issues=issues, focus=focus, tx=tx, preferred_model=preferred_model,
    ):
        pass


async def _duo_run_finalize(ctx, ps):
    """Yield the closing sequence. Reads/writes everything through `ps`
    (the runner syncs all fields back in its finally).

    ctx.duo_stop_reason is SET here (the ladder) and must only be read
    after the runner's sync.
    """
    from core.duo.preflight import (
        _auto_commit_chunk, _auto_push_after_commit,
    )
    from context.resume import _load_resume_block, _write_resume_block
    from infra.ask_user_governor import cleanup_governor as _cleanup_governor
    from infra.run_control import (
        clear_graceful_stop, cleanup_pause_state as _cleanup_pause_state,
    )
    from context.pause_state import clear_pause_state as _clear_pause_state
    from utils.bg_tasks import spawn
    from vram.loader import _refresh_judge_keepalive

    if is_ctx_aborted(ctx):
        ctx.duo_stop_reason = "aborted"
    elif ps._graceful_stopped:
        ctx.duo_stop_reason = "graceful_stop"
    elif ps._duo_timed_out:
        ctx.duo_stop_reason = "timeout"
    elif ps._tool_round_error:
        ctx.duo_stop_reason = "tool_round_error"
    elif ps._duo_hard_stop:
        ctx.duo_stop_reason = "hard_stop"
    elif ps._loop_detected and ps._wedge_escalated:
        # WEDGE-HANDOFF: distinct stop reason — the run died on a wedged edit
        # whose repair handoff failed or exhausted its budget (human escalation).
        ctx.duo_stop_reason = "wedge_escalated"
    elif ps._model_load_failed:
        ctx.duo_stop_reason = "model_load_failed"
    elif ps._loop_detected:
        ctx.duo_stop_reason = "loop_detected"
    elif ctx.exec_ctrl.state == AgentState.HALTED:
        ctx.duo_stop_reason = (
            ctx.exec_ctrl.stop_reason.value if ctx.exec_ctrl.stop_reason else "halted"
        )
    else:
        ctx.duo_stop_reason = "completed"
    # ── B8.3 FINAL AUTO-COMMIT (run end) ─────────────────────────────
    # LOOP-AUTO-STOP COMMIT (2026-10-08, user feedback: unexpected run stops): the
    # owner aborts stay commit-free by design.
    if (ctx.duo_config.git_autocommit
            and ctx.duo_stop_reason in ("completed", "graceful_stop", "loop_detected",
                                         "tool_round_error")
            and ps._ws_str):
        _ac_final = await _auto_commit_chunk(ctx.user_input, "", ps._ws_str, True,
                                             files=list(ps._cs.written_files[-50:]),
                                             commit_allowed=getattr(ctx, "workspace_commit_allowed", True))
        if _ac_final:
            yield await ctx.emit({"type": "status", "content": _ac_final})
        if _ac_final and _ac_final.startswith("✅"):
            _push_out = await _auto_push_after_commit(ps._ws_str)
            if _push_out:
                yield await ctx.emit({"type": "status", "content": _push_out})
    # AUDIT-FIX D2: resume safety net — on every non-complete stop
    # (abort/timeout/hard_stop/loop) write a resume block, so the
    # next start can continue. Only if none exists yet.
    if (ctx.chat_id
            and ctx.duo_stop_reason not in ("completed", "graceful_stop")):
        try:
            _di_safe = ps._di
            _n_items_safe = ps._n_items
            _loop_items_safe = ps._loop_items or [{"title": ctx.user_input}]
            if _di_safe < _n_items_safe:
                if not _load_resume_block(ctx.chat_id):
                    _rem_d2 = [{"title": str(t)} for t in _loop_items_safe[_di_safe:]]
                    if _rem_d2:
                        _write_resume_block(
                            chat_id=ctx.chat_id,
                            workspace=ps._ws_str,
                            chunks_total=_n_items_safe,
                            chunks_done=ps._done_tasks,
                            chunks_remaining=_rem_d2,
                            written_files=ps._written_files,
                            last_summary=" | ".join(ps._done_tasks),
                            plan_msgs=[],
                            explore_ctx=ps._explore_ctx,
                            halt_reason=ctx.duo_stop_reason,
                            pending_send_files=list(ps._pending_send_files),
                        )
        except (GeneratorExit, asyncio.CancelledError, KeyboardInterrupt,
                SystemExit):
            raise
        except (OSError, RuntimeError, ValueError, TypeError, KeyError,
                AttributeError, IndexError) as _d2_err:
            logger.warning("[RESUME-SAFETY-NET] Write failed: %s", _d2_err)
    if ctx.chat_id and ctx.duo_stop_reason == "completed":
        ctx.clear_resume_block(ctx.chat_id)
    ctx.phase_timer.end("coder_loop", status=ctx.duo_stop_reason)
    logger.info("Phase-Timing: %s", ctx.phase_timer.ui_summary())

    # ── ProjectState: persist run result ──
    if ps._project_state is not None and ctx.chat_id:
        try:
            from context.project_state import ProjectStateManager
            ps._project_state.last_run_timestamp = datetime.now().isoformat()
            ps._project_state.last_run_success = (ctx.duo_stop_reason == "completed")
            if not ps._project_state_run_counted:
                ps._project_state.total_runs += 1
                ps._project_state_run_counted = True
            ProjectStateManager().save(ps._project_state)
            logger.info("[PROJECT] State saved after run #%d (%s)",
                        ps._project_state.total_runs, ctx.duo_stop_reason)
        except (ImportError, OSError, RuntimeError, ValueError, TypeError,
                AttributeError) as _ps_err:
            logger.warning("[PROJECT] Normal save failed: %s", _ps_err)

    try:
        from core.run_audit import record_run_audit
        record_run_audit(ctx.chat_id, {
            "run_id": ctx.run_id,
            "event": "run_end",
            "route": "code_duo",
            "stop_reason": str(ctx.duo_stop_reason or ""),
            "written_files": sorted(ps._written_files or []),
            "loop_detected": bool(ps._loop_detected and not ps._tool_round_error),
            "explore_only_rounds": int(ps._explore_only_rounds),
            "total_tool_rounds": int(ps._lifetime_tool_rounds),
        })
    except (ImportError, OSError, RuntimeError, ValueError, TypeError):
        pass

    # ── SEND-FILE: last action, after final verification ────────────────
    # The tool only queues paths. A completed Telegram run delivers them now,
    # after the verify gate, so a file can never go out before the final test.
    # If the model forgot to call send_file, exactly one deliverable file in
    # the run is sent automatically; multiple candidates stay manual.
    _loop_file_delivery = (ctx.duo_stop_reason in ("loop_detected", "tool_round_error")
                           and bool(ps._pending_send_files))
    if ((ctx.duo_stop_reason == "completed" or _loop_file_delivery)
            and str(ctx.settings.get("source") or "").startswith("telegram")
            and not is_ctx_aborted(ctx)):
        if _loop_file_delivery:
            # The model explicitly queued this file before the loop guard
            # stopped the run; dropping it silently loses work the owner
            # was already told about. Deliver only the explicit queue (no
            # auto-pick), with a warning.
            try:
                yield await ctx.emit({
                    "type": "status",
                    "content": ("⚠ Run stopped early — delivering the "
                                "explicitly queued file(s) now."),
                })
            except (OSError, RuntimeError, ValueError, TypeError,
                    AttributeError) as _emit_err:
                logger.debug("[SEND-FILE] loop-delivery status emit failed: %s",
                             _emit_err)
            _deliver_files = list(ps._pending_send_files)
        else:
            try:
                from core.send_files import choose_deliverables as _choose_sf
                _deliver_files = _choose_sf(
                    ps._pending_send_files, ps._written_files, ps._ws_str)
            except (ImportError, TypeError, ValueError):
                _deliver_files = list(ps._pending_send_files)
        for _sfp in _deliver_files:
            logger.info("[SEND-FILE] final delivery after verification: %s",
                        _sfp)
            yield await ctx.emit({
                "type": "send_file",
                "path": _sfp,
                "workspace": ps._ws_str,
            })
    # ── Insight Extractor + Skill Distillation: part of the run ──────────
    # Runs BEFORE done_event and BEFORE _duo_final_cleanup evicts the coder
    # so the warm model stays loaded and the UI shows [Learning] progress.
    _distill_on = bool(
        ctx.settings.get("soul_skill_distillation", False)
        or ctx.settings.get("soul_skill_writing", False)
    )
    if _distill_on and ctx.duo_stop_reason == "completed" and not is_ctx_aborted(ctx):
        from tools.workspace import get_transaction
        async for _lev in _learn_from_run_stream(
            ctx, workspace=ps._ws_str, files=list(ps._written_files),
            verdict=ps.carry.get("final_verdict"),
            issues=list(ps.carry.get("critic_issues") or []),
            focus=list(ps.carry.get("_recent_focus_paths") or []),
            tx=get_transaction(),
            preferred_model=str(ps.carry.get("exec_mdl") or ""),
        ):
            yield await ctx.emit(_lev)
    yield await ctx.emit(ctx.done_event(round(time.time() - ctx.t_total, 1), ctx.duo_stop_reason, **stop_detail_extra(ctx), **ctx.collect_done_metrics()))
    try:
        from tools.runner import _files_written_by_run as _fw_cleanup
        _fw_cleanup.pop(str(ctx.run_id), None)
    except (ImportError, AttributeError, TypeError, KeyError) as _fw_err:
        logger.debug("[SEND-FILE] written-file registry cleanup failed: %s", _fw_err)
    ctx.unregister_abort(ctx.run_id)
    ctx.unregister_step_skip(ctx.run_id)  # P7 FIX: was missing — step_skip event leaked after Duo runs
    clear_graceful_stop(ctx.run_id)
    _cleanup_pause_state(ctx.run_id)
    if ctx.chat_id:
        _clear_pause_state(ctx.chat_id)
    _cleanup_governor(ctx.run_id or ctx.chat_id)
    if ctx.chat_id and ctx.chat_id != ctx.run_id:
        _cleanup_governor(ctx.chat_id)
    from tools.runner import _current_project_state
    _current_project_state.set(None)
    # AUDIT-FIX 2026-08-03 (preload_workers_after_run, strict opt-in, default False):
    if bool(ctx.settings.get("preload_workers_after_run", False)):
        _wk_slots_run = ps.carry.get("_worker_slots") or []
        if _wk_slots_run:
            # WORKER-PIN (2026-11-01): the opt-in now also pins the reloaded
            # workers — unpin_all() at the next run start releases them.
            spawn(ps.carry["_warm_workers_fn"](list(_wk_slots_run),
                                               ps.carry["exec_mdl"], pin=True))
    spawn(_refresh_judge_keepalive())
    if (not _distill_on and ctx.pipeline.memory
            and hasattr(ctx.pipeline.memory, "flush_insights_if_dirty")):
        spawn(asyncio.to_thread(ctx.pipeline.memory.flush_insights_if_dirty))
    # Keep the vision slot warm
    _vis_mdl = ctx.vision_cfg.get("model", "") if ctx.vision_cfg.get("enabled") else ""
    if _vis_mdl:
        spawn(ps.carry["_keepalive_vision_fn"](_vis_mdl))


@dataclasses.dataclass
class _DuoRunFinalizeState:
    """Finalize-tail state (split 2.1, 2026-11-05): one field per
    run_code_duo local the finalize tail reads or writes, plus `carry`
    for the runner-local bindings the tail also consumes (exec_mdl,
    final_verdict, critic_issues, _recent_focus_paths, _worker_slots,
    this_file, _warm_workers_fn, _keepalive_vision_fn)."""
    _duo_hard_stop: bool = False
    _graceful_stopped: bool = False
    _duo_timed_out: bool = False
    _loop_detected: bool = False
    _tool_round_error: bool = False
    _wedge_escalated: bool = False
    _model_load_failed: bool = False
    _pending_send_files: list = dataclasses.field(default_factory=list)
    _written_files: list = dataclasses.field(default_factory=list)
    _done_tasks: list = dataclasses.field(default_factory=list)
    _cs: object = None
    _ws_str: str = ""
    _explore_ctx: str = ""
    _project_state: "ProjectState | None" = None
    _project_state_run_counted: bool = False
    _explore_only_rounds: int = 0
    _lifetime_tool_rounds: int = 0
    _di: int = 0
    _n_items: int = 1
    _loop_items: list = dataclasses.field(default_factory=list)
    carry: dict = dataclasses.field(default_factory=dict)
