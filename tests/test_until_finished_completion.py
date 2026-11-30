# -*- coding: utf-8 -*-
"""Behavior test: until_finished completion governor + plan re-injection.

Live finding (2026-11-30): with until_finished the first accepted
task_complete ended the run even after a single step (a docs-only edit).
This suite pins:

  1. plan helpers (`_open_plan_steps`, `_refresh_tracker_from_writes`,
     `build_plan_reorientation`, `_last_task_complete_report`),
  2. the governor: a completion that would end the run is deferred while
     the plan has open steps, bounded by progress (second call without new
     writes is accepted with a warning; a blocked report is always
     accepted; non-last chunks and until_finished=False keep the old
     behavior),
  3. the rewritten DUO_CODER_UNTIL_FINISHED prompt contract.

No model runs, no real test suite.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core.duo_task_complete_gate import (  # noqa: E402
    _DuoTaskCompleteGateState, _duo_task_complete_gate,
    _open_plan_steps, _refresh_tracker_from_writes,
    _last_task_complete_report, build_plan_reorientation,
)
from core.plan_tracker import Plan, PlanStep, PlanTracker  # noqa: E402
from core.tool_executor import ToolExecResult  # noqa: E402
from hive_functions.prompts import PROMPTS  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


def _tracker(completed: int = 0, *, paths: list[list[str]] | None = None) -> PlanTracker:
    n = len(paths) if paths else 3
    steps = [
        PlanStep(
            id=f"s{i + 1}",
            intent=f"Step {i + 1}",
            expected_paths=(paths[i] if paths else []),
        )
        for i in range(n)
    ]
    plan = Plan(steps=steps, current_step_id=steps[0].id)
    plan.completed_step_ids = [s.id for s in steps[:completed]]
    return PlanTracker(plan=plan)


def _tc_msgs(*, build: str = "passing", blockers: list[str] | None = None) -> list:
    body = blockers or []
    content = f"[task_complete] Build: {build}\nCompleted:\n  - something\n"
    if body:
        content += "Blockers:\n" + "\n".join(f"  - {b}" for b in body)
    else:
        content += "Blockers: none"
    return [{"role": "tool", "name": "task_complete", "content": content}]


class _Ctx:
    chat_id = "test-uf"

    def __init__(self, *, until_finished: bool = True):
        self.duo_config = SimpleNamespace(
            agentic_mode=True,
            test_feedback_final=False,
            until_finished=until_finished,
        )
        self.events: list = []

    async def emit(self, ev):
        self.events.append(ev)
        return ev


def _run_gate(*, tracker, state, ctx, msgs, di=0, n_items=1, serial=1,
              user_input="Build the thing"):
    er = ToolExecResult()
    er.task_complete_called = True
    ps = _DuoTaskCompleteGateState(
        exec_result=er,
        written_files=[],
        dtool_msgs=list(msgs),
        ws_str="",
        verify_mutation_serial=serial,
        state=state,
        verify_warned=False,
        verify_last_ok_serial=0,
        verify_gate_blocks=0,
        plan_tracker=tracker,
        di=di,
        n_items=n_items,
        user_input=user_input,
    )

    async def _go():
        evs = []
        async for ev in _duo_task_complete_gate(ctx, ps):
            evs.append(ev)
        return evs

    asyncio.run(_go())
    return ps


# ── 1. plan helpers ──────────────────────────────────────────────────────
_t = _tracker(completed=1)
check("_open_plan_steps lists only unfinished titles",
      _open_plan_steps(_t) == ["Step 2", "Step 3"], str(_open_plan_steps(_t)))
check("_open_plan_steps ignores a single-step plan",
      _open_plan_steps(_tracker(paths=[["a.py"]])) == [])
check("_open_plan_steps handles None", _open_plan_steps(None) == [])

_t2 = _tracker(paths=[["src/a.py"], ["src/b.py"]])
_refresh_tracker_from_writes(_t2, ["src/a.py"])
check("_refresh_tracker_from_writes marks a step whose file was written",
      _open_plan_steps(_t2) == ["Step 2"], str(_open_plan_steps(_t2)))
_refresh_tracker_from_writes(_t2, ["src/b.py"])
check("_refresh_tracker_from_writes closes the last step with its file",
      _open_plan_steps(_t2) == [])

_t3 = _tracker(paths=[["src/a.py"], ["src/b.py"]])
_refresh_tracker_from_writes(_t3, ["C:/ws/src/a.py", "C:/ws/src/b.py"])
check("_refresh_tracker_from_writes matches absolute model paths",
      _open_plan_steps(_t3) == [], str(_open_plan_steps(_t3)))

_doc = build_plan_reorientation("Build the thing", _tracker(completed=1))
check("plan doc carries goal, status marks and open-step instruction",
      "OVERALL GOAL: Build the thing" in _doc
      and "\u2713 Step 1" in _doc and "\u25cb Step 3" in _doc
      and "OPEN STEPS: 2" in _doc
      and "documentation/spec" in _doc, _doc)
check("plan doc is empty without a usable plan",
      build_plan_reorientation("x", None) == ""
      and build_plan_reorientation("x", _tracker(paths=[["a.py"]])) == "")

_build, _blockers = _last_task_complete_report(_tc_msgs())
check("_last_task_complete_report: passing / no blockers",
      _build == "passing" and _blockers == [])
_build_b, _blockers_b = _last_task_complete_report(
    _tc_msgs(build="blocked", blockers=["missing key", "no network"]))
check("_last_task_complete_report parses blockers",
      _build_b == "blocked" and _blockers_b == ["missing key", "no network"],
      str((_build_b, _blockers_b)))

# ── 2. governor ──────────────────────────────────────────────────────────
# 2a. until_finished + open steps -> deferred with plan re-injection.
_state: dict = {}
_ctx = _Ctx()
_ps = _run_gate(tracker=_tracker(completed=1), state=_state, ctx=_ctx,
                msgs=_tc_msgs())
_last_user = _ps.dtool_msgs[-1]
check("until_finished defers a completion with open plan steps",
      _ps.exec_result.task_complete_called is False
      and _ps.action == "proceed" and _state.get("_uf_complete_nudges") == 1)
check("defer message names UNTIL-FINISHED and re-injects the plan doc",
      _last_user.get("role") == "user"
      and "[UNTIL-FINISHED] task_complete deferred" in _last_user["content"]
      and "[PLAN RE-ORIENTATION]" in _last_user["content"]
      and "Step 2" in _last_user["content"], _last_user["content"][:400])
check("defer emits one visible status",
      len(_ctx.events) == 1 and _ctx.events[0]["type"] == "status")

# 2b. second call without new writes -> accepted, but flagged.
_ps2 = _run_gate(tracker=_tracker(completed=1), state=_state, ctx=_ctx,
                 msgs=_tc_msgs(), serial=1)
check("no-progress retry is accepted (no nudge loop)",
      _ps2.exec_result.task_complete_called is True
      and _ps2.action == "break"
      and _state.get("_uf_open_at_accept") == ["Step 2", "Step 3"])

# 2c. progress between calls -> one more nudge.
_state_p: dict = {}
_ctx_p = _Ctx()
_run_gate(tracker=_tracker(completed=1), state=_state_p, ctx=_ctx_p,
          msgs=_tc_msgs(), serial=1)
_ps_p = _run_gate(tracker=_tracker(completed=1), state=_state_p, ctx=_ctx_p,
                  msgs=_tc_msgs(), serial=2)
check("new writes after a nudge earn another nudge",
      _ps_p.exec_result.task_complete_called is False
      and _state_p.get("_uf_complete_nudges") == 2)

# 2d. honest blocker report is accepted immediately.
_ctx_b = _Ctx()
_ps_b = _run_gate(tracker=_tracker(completed=1), state={}, ctx=_ctx_b,
                  msgs=_tc_msgs(build="blocked", blockers=["missing API key"]))
check("blocked completion is accepted without a nudge",
      _ps_b.exec_result.task_complete_called is True
      and _ps_b.action == "break" and not _ctx_b.events)

# 2e. until_finished=False keeps the old behavior.
_ctx_off = _Ctx(until_finished=False)
_ps_off = _run_gate(tracker=_tracker(completed=1), state={}, ctx=_ctx_off,
                    msgs=_tc_msgs())
check("until_finished OFF accepts immediately (old behavior)",
      _ps_off.exec_result.task_complete_called is True
      and _ps_off.action == "break")

# 2f. non-last chunk: the run continues anyway, no nudge.
_ctx_c = _Ctx()
_ps_c = _run_gate(tracker=_tracker(completed=1), state={}, ctx=_ctx_c,
                  msgs=_tc_msgs(), di=0, n_items=2)
check("non-last chunk completion is not deferred",
      _ps_c.exec_result.task_complete_called is True
      and not _ctx_c.events)

# 2g. finished plan -> accepted.
_ctx_f = _Ctx()
_ps_f = _run_gate(tracker=_tracker(completed=3), state={}, ctx=_ctx_f,
                  msgs=_tc_msgs())
check("finished plan completion is accepted",
      _ps_f.exec_result.task_complete_called is True
      and _ps_f.action == "break")

# ── 3. prompt contract ───────────────────────────────────────────────────
_uf_prompt = PROMPTS["duo_coder_until_finished"]
check("until-finished prompt stops on plan steps, not just green tests",
      "every step of the plan/briefing is" in _uf_prompt
      and "Stop ONLY when: (a) all plan steps are done and verified" in _uf_prompt
      and "Stop ONLY when: (a) all tests pass" not in _uf_prompt)
check("until-finished prompt requires a doc/plan re-read before completion",
      "re-read the plan and the project documentation/spec" in _uf_prompt
      and "If task_complete is deferred" in _uf_prompt)

sys.exit(h.finish("until_finished_completion"))
