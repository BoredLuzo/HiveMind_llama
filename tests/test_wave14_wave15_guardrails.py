# -*- coding: utf-8 -*-
"""Wave 14, Wave 15 & Quality Guardrails regression tests.

Covers:
1. PlanTracker.replace_plan() preserves completed_step_ids as list[str] so subsequent
   .append() / step completion does not crash with AttributeError.
2. core/duo/preflight.py:warm_workers_after_run propagates asyncio.CancelledError.
3. routers/git.py:_github_repo_state handles missing/empty repo _name safely.
4. core/tool_arg_compact.py compaction helpers + core/tool_executor.py re-exports.
5. core/duo_runner.py extracted _collect_written_files_for_critic helper.
6. deploy/pyright_baseline.py covers >= 210 files and ruff.toml enables B006/B015/B018/B025/B033/E711/E712/E721.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests._harness import Harness  # noqa: E402

h = Harness(style="plain", pad=True)
check = h.check


def _test_plan_tracker_replan_list_type() -> None:
    import core.plan_tracker as pt
    from core.plan_tracker import Plan, PlanStep, PlanTracker

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        ws = Path(td)
        (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
        (ws / "b.py").write_text("y = 2\n", encoding="utf-8")
        s1 = PlanStep(id="1", intent="write a", expected_paths=["a.py"])
        s2 = PlanStep(id="2", intent="write b", expected_paths=["b.py"])
        tracker = PlanTracker(plan=Plan(intent="demo", steps=[s1, s2]), workspace=str(ws))
        tracker._plan.completed_step_ids.append("1")

        s1_new = PlanStep(id="1", intent="write a", expected_paths=["a.py"])
        s3_new = PlanStep(id="3", intent="write c", expected_paths=["c.py"])
        with mock.patch.object(pt, "_parse_planner_steps", return_value=[s1_new, s3_new]):
            tracker.rebuild_from_plan("1. Update a.py\n2. Create c.py\n")

        check("G1: rebuild_from_plan keeps completed_step_ids as a list (not set)",
              isinstance(tracker._plan.completed_step_ids, list)
              and tracker._plan.completed_step_ids == ["1"],
              f"got={tracker._plan.completed_step_ids!r}")

        # Must allow subsequent .append() without AttributeError
        tracker._plan.completed_step_ids.append("3")
        check("G1: completed_step_ids supports .append() after replan",
              tracker._plan.completed_step_ids == ["1", "3"])


async def _test_preflight_warm_workers_propagates_cancel() -> None:
    import backend.llama_server_manager as lsm
    from core.duo.preflight import warm_workers_after_run

    class _CancellingMgr:
        async def evict(self, _model: str) -> None:
            return None

        async def ensure_loaded(self, _model: str, **_kw) -> int:
            raise asyncio.CancelledError()

    cancelled = False
    with mock.patch.object(lsm, "manager", _CancellingMgr()):
        try:
            await warm_workers_after_run(
                [{"model": "worker:7b", "num_ctx": 8192}],
                coder_mdl="coder:7b",
                pin=False,
            )
        except asyncio.CancelledError:
            cancelled = True
    check("G2: warm_workers_after_run propagates asyncio.CancelledError", cancelled is True)


async def _test_git_repo_state_missing_name() -> None:
    import routers.git as rg

    with mock.patch.object(rg, "_gh_owner_name", return_value=("someowner", "")):
        state, detail = await rg._github_repo_state("https://github.com/someowner", "")
    check("G3: _github_repo_state returns not_github when repo name is empty",
          state == "not_github" and "github.com" in detail, f"got=({state!r}, {detail!r})")


def _test_tool_arg_compact_and_reexports() -> None:
    import core.tool_arg_compact as tac
    import core.tool_executor as te

    check("W14: tool_executor re-exports compaction helpers from tool_arg_compact",
          te.WRITE_TOOLS is tac.WRITE_TOOLS
          and te._compact_round_write_args is tac._compact_round_write_args
          and te._compact_stale_edit_payloads is tac._compact_stale_edit_payloads
          and te._edit_stub_text is tac._edit_stub_text)

    big_content = "x" * 15000
    raw_args = json.dumps({"path": "big.py", "content": big_content})
    call = {"id": "c1", "function": {"name": "write_file", "arguments": raw_args}}
    msgs = [{"role": "assistant", "tool_calls": [call]}]
    compacted = tac._compact_round_write_args(
        msgs, 0, call, "write_file", raw_args, {"path": "big.py"}, failed=False,
    )
    check("W14: _compact_round_write_args compacts large write payload to stub",
          compacted == 1 and "content NOT in context anymore" in call["function"]["arguments"])

    stub = tac._edit_stub_text("edit_file", {"path": "a.py", "old_text": "a\nb", "new_text": "c"})
    check("W14: _edit_stub_text formats applied diff stub",
          stub == "[applied diff: a.py (+1/-2 lines)]", f"got={stub!r}")


def _test_duo_runner_extracted_helpers() -> None:
    import core.duo_runner as dr

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        ws = Path(td)
        (ws / "demo.py").write_text("print('ok')\n", encoding="utf-8")
        out = dr._collect_written_files_for_critic("[Written: demo.py]", str(ws))
        check("W15: _collect_written_files_for_critic reads contained written file",
              out is not None and "# demo.py" in out and "print('ok')" in out,
              f"got={out!r}")
        check("W15: _duo_build_preloop_hints, _duo_chunk_control_checks, _duo_prepare_coder_round_payload, _duo_plain_coder_round exist",
              all(callable(getattr(dr, name, None)) for name in (
                  "_duo_build_preloop_hints",
                  "_duo_chunk_control_checks",
                  "_duo_prepare_coder_round_payload",
                  "_duo_plain_coder_round",
              )))


def _test_guardrails_config() -> None:
    import deploy.pyright_baseline as pb

    check("G4: deploy/pyright_baseline.py covers >= 210 target modules",
          len(pb.TARGETS) >= 210, f"count={len(pb.TARGETS)}")

    ruff_toml = (ROOT / "ruff.toml").read_text(encoding="utf-8")
    required_rules = ("E711", "E712", "E721", "B006", "B015", "B018", "B025", "B033")
    missing = [r for r in required_rules if f'"{r}"' not in ruff_toml]
    check("G5: ruff.toml selects all new E7xx and Bugbear rules",
          not missing, f"missing={missing}")


def main() -> int:
    _test_plan_tracker_replan_list_type()
    asyncio.run(_test_preflight_warm_workers_propagates_cancel())
    asyncio.run(_test_git_repo_state_missing_name())
    _test_tool_arg_compact_and_reexports()
    _test_duo_runner_extracted_helpers()
    _test_guardrails_config()
    return h.finish("wave14_wave15_guardrails")


if __name__ == "__main__":
    sys.exit(main())
