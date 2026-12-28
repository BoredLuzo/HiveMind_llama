# -*- coding: utf-8 -*-
"""Until Finished: what the coder is told to finish, and that its word that it is
done, or blocked, ends the run. No model runs, no real test suite."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core.duo_task_complete_gate import _DuoTaskCompleteGateState, _duo_task_complete_gate  # noqa: E402
from core.tool_executor import ToolExecResult  # noqa: E402
from hive_functions.prompts import PROMPTS  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


async def _completion(content, until_finished):
    said = []

    async def _emit(ev):
        said.append(ev)
        return ev

    ctx = SimpleNamespace(chat_id="uf", emit=_emit, duo_config=SimpleNamespace(
        agentic_mode=True, test_feedback_final=False, until_finished=until_finished))
    ps = _DuoTaskCompleteGateState(
        exec_result=ToolExecResult(task_complete_called=True), verify_mutation_serial=1,
        dtool_msgs=[{"role": "tool", "name": "task_complete", "content": content}])
    async for _ in _duo_task_complete_gate(ctx, ps):
        pass
    return ps.action, len(ps.dtool_msgs), said


for _name, _content in (("done", "[task_complete] Build: passing\nBlockers: none"),
                        ("blocked", "[task_complete] Build: blocked\nBlockers:\n  - missing API key")):
    _got = [asyncio.run(_completion(_content, uf)) for uf in (True, False)]
    check(f"a coder that says it is {_name} is believed, with Until Finished as without",
          _got == [("break", 1, [])] * 2, str(_got))

_uf_prompt = PROMPTS["duo_coder_until_finished"]
check("until-finished prompt stops on plan steps, not just green tests",
      "every step of the plan/briefing is" in _uf_prompt
      and "Stop ONLY when: (a) all plan steps are done and verified" in _uf_prompt
      and "re-read the plan and the project documentation/spec" in _uf_prompt)

sys.exit(h.finish("until_finished_completion"))
