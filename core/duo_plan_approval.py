"""Stop after the plan: the user reads it before the coder starts (setting duo_plan_approval).

One rule: without an explicit go the coder does not start. Every other answer is a
correction. It becomes part of the task, so coder and critic know it too, and the
planner plans again. The card is the one of ask_user, so browser, page reload and
phone need nothing of their own. It has no automatic answer.
"""
from __future__ import annotations

import dataclasses
import re
import time

from core.duo.preflight import _distilled_execution_steps
from infra import run_control
from infra.notify import notify_agent_needs_input
from tools.runner import _pending_approvals

TOOL = "plan_review"  # how the cards in browser and phone recognise this question
WAIT_S = 3600
_GO = {"go", "yes", "ok", "okay", "start", "ja", "1"}
_STOP = {"no", "stop", "nein", "3"}


def plan_text(ps, chunking: bool) -> str:
    """The steps as the coder gets them, a line per field instead of "file: a.py | touch: main | risk: none"."""
    # a planner that thinks hands over its own text, else its parsed steps go to the coder
    parsed = chunking or not ps.plan_thinking
    steps = _distilled_execution_steps(getattr(ps.plan_result, "subtasks", None) if parsed else None, ps.plan_content_txt)
    steps = re.sub(r"^(\d+[.)]\s*)file:\s*", r"\1", steps, flags=re.MULTILINE)
    return re.sub(r"[ \t]*\|[ \t]*", "\n   ", steps) or "(The planner wrote no plan. The coder would start without one.)"


async def plan_until_approved(ctx, ps, planner_phase, **inputs):
    """Run the planner and, when the setting is on, wait for the go. Sets ps.denied when there is none."""
    first, before = dataclasses.replace(ps), str(inputs.get("_fup_task_ctx") or "")
    while True:
        async for ev in planner_phase(ctx, ps, **inputs):
            yield ev
        if (not ctx.settings.get("duo_plan_approval") or ctx.settings.get("headless")
                or ps.planner_fallback_reason == "planner_step_skipped"):  # "Skip" is a go as well
            return
        if ps.duo_timed_out:
            return
        plan, answer = plan_text(ps, ctx.duo_config.chunking), ""
        if not ctx.aborted():
            question = f'Plan ready. Answer "go" to start the coder, or write what should change.\n\n{plan}'
            await run_control.initiate_pause(ctx.run_id, question)
            card = {"tool": TOOL, "question": question, "decision_id": run_control.get_decision_id(ctx.run_id)}
            _pending_approvals[str(ctx.run_id)] = {"kind": "ask", "preview": question[:300], **card}
            _wait_t0 = time.monotonic()
            try:
                yield await ctx.emit({"type": "agent_asking", "run_id": ctx.run_id, **card})
                yield await ctx.emit({"type": "status", "content": "📋 Plan ready. Waiting for your go…"})
                notify_agent_needs_input(str(ctx.run_id), "The plan is ready")
                answer = (await run_control.wait_for_resume(ctx.run_id, timeout_s=WAIT_S)).strip()
            finally:
                if inputs.get("_duo_deadline_at", 0) > 0:
                    inputs["_duo_deadline_at"] += time.monotonic() - _wait_t0
                _pending_approvals.pop(str(ctx.run_id), None)
                run_control.cleanup_pause(ctx.run_id)
            yield await ctx.emit({"type": "agent_resumed"})
        word = answer.lower().rstrip(".!")
        if word in _GO:
            ctx.clear_step_skip()  # a "Skip" pressed while the card was open is not meant for the coder
            return
        # stopped, or nobody answered: wait_for_resume says so in brackets
        if not answer or word in _STOP or answer.startswith("[ask_user "):
            ps.denied = True
            return
        ctx.user_input += f"\n\n[Correction to the plan, it wins over the text above]\n{answer}"
        for field in dataclasses.fields(ps):
            setattr(ps, field.name, getattr(first, field.name))
        inputs["_fup_task_ctx"] = f"{before}\n\nYour previous plan, which the user wants changed:\n{plan}".strip()
