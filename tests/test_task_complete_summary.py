"""Regression tests for task_complete flexible arg parsing & final summary turn.

Run: python tests/test_task_complete_summary.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

passed = 0
failed = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {label}")
    else:
        failed += 1
        print(f"  FAIL  {label}{(' — ' + detail) if detail else ''}")


def test_task_complete_arg_parsing() -> None:
    from tools.handlers.misc import _inline_tool_task_complete

    r_std = asyncio.run(_inline_tool_task_complete(
        {"status": {"completed": ["Fixed jump physics"], "blockers": [], "build_status": "passing"}},
        Path("."), None,
    ))
    check("1a standard nested status works",
          "Build: passing" in r_std and "Fixed jump physics" in r_std, r_std)

    r_top = asyncio.run(_inline_tool_task_complete(
        {"completed": ["Top-level fix"], "blockers": ["No browser"], "build_status": "passing"},
        Path("."), None,
    ))
    check("1b top-level completed/blockers/build_status parsed + honesty applied",
          "Build: tests_only" in r_top and "Top-level fix" in r_top and "No browser" in r_top, r_top)

    r_sum = asyncio.run(_inline_tool_task_complete(
        {"summary": "Found 3 bugs in game.js", "findings": ["Collision offset", "Score reset"]},
        Path("."), None,
    ))
    check("1c top-level summary/findings harvested instead of '(none reported)'",
          "Found 3 bugs in game.js" in r_sum
          and "Collision offset" in r_sum
          and "(none reported)" not in r_sum, r_sum)

    r_raw = asyncio.run(_inline_tool_task_complete(
        {"status": "Audited workspace and found 2 bugs"},
        Path("."), None,
    ))
    check("1d raw string status preserved instead of '(none reported)'",
          "Audited workspace and found 2 bugs" in r_raw and "(none reported)" not in r_raw, r_raw)

    r_bool = asyncio.run(_inline_tool_task_complete(
        {"completed": True, "blockers": [], "build_status": "passing"},
        Path("."), None,
    ))
    check("1e boolean completed=True handled cleanly without emitting 'True'",
          "Build: passing" in r_bool and "  - True" not in r_bool, r_bool)


def test_last_part_answers_for_the_whole_run() -> None:
    """A run in two parts: part 1 changed the file, part 2 had nothing left to do and told the user so."""
    from hive_functions.chunking import ChunkState

    def told(di: int, n_items: int = 2, fix: str | None = None) -> str:
        cs = ChunkState()
        cs.done_tasks.append("Rename the button")
        cs.record_written_file("app/button.js")
        cs.fix_override = fix
        parts = ["Rename the button", "Check the page"][:n_items]
        return cs.prepare_coder_input(user_input="Rename it", explore_ctx="", subtask=parts[di], di=di,
                                      n_items=n_items, all_subtasks=parts)

    for name, text in (("the last part", told(1)), ("a repair of the last part", told(1, fix="Test x fails"))):
        note = text[text.rfind("[CLOSING ANSWER]"):] if "[CLOSING ANSWER]" in text else ""
        check(f"3a {name} knows what the run changed and that its closing text is about all of it",
              "whole run" in note and "Rename the button" in note and "app/button.js" in note, text[-300:])
    check("3b a repair still starts with its own task", told(1, fix="Test x fails").startswith("Test x fails"))
    check("3c an earlier part gets no such note", "[CLOSING ANSWER]" not in told(0))
    check("3d nor does a run in one piece", "[CLOSING ANSWER]" not in told(0, n_items=1))
    _resumed = ChunkState()
    _resumed.load_from_resume({"resume": {"chunks_done": ["Rename the button"], "written_files": ["app/button.js"]}})
    _resumed_txt = _resumed.prepare_coder_input(
        user_input="Rename it", explore_ctx="", subtask="Check the page",
        di=0, n_items=1, all_subtasks=["Check the page"])
    check("3e a resumed single remaining chunk still gets [CLOSING ANSWER]",
          "[CLOSING ANSWER]" in _resumed_txt and "Rename the button" in _resumed_txt,
          _resumed_txt[-300:])


def test_final_summary_turn_helper() -> None:
    from core import duo_runner as dr

    seen_payloads: list[dict] = []

    async def _fake_post_wait(ctx, ps, *, _tool_payload, _dtool_msgs, **_kw):
        seen_payloads.append(dict(_tool_payload))
        ps.dr_msg = {"role": "assistant", "content": "Hier ist die Bugliste:\n1. Kollision in game.js"}
        yield {"type": "token", "content": "Hier ist die Bugliste:\n1. Kollision in game.js"}

    tool_payload = {
        "model": "inkling-2-mini-qat-v2:custom",
        "tools": [{"type": "function", "function": {"name": "read_file"}}],
        "tool_choice": "auto",
        "cache_prompt": True,
        "max_tokens": 7300,
    }

    async def _run_ok():
        ctx = SimpleNamespace(settings={})
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "find bugs"}]
        parts: list[str] = []
        out: dict = {}
        evts = []
        with patch.object(dr, "_duo_coder_post_wait", side_effect=_fake_post_wait):
            async for ev in dr._duo_final_summary_turn(
                ctx,
                duo_loop=None,
                tool_payload=tool_payload,
                dtool_msgs=msgs,
                parts=parts,
                coder_event_q=asyncio.Queue(),
                exec_mdl="inkling-2-mini-qat-v2:custom",
                dport=8101,
                hb_interval=5.0,
                duo_state=None,
                max_tokens=7300,
                out=out,
            ):
                evts.append(ev)
        return evts, parts, out, msgs

    evts, parts, out, msgs = asyncio.run(_run_ok())
    # CACHE-PRESERVING (2026-12-05): the tools block is part of the prompt
    # prefix. Stripping it gave 0 % KV-cache reuse and a 3-6 min re-prefill
    # after task_complete on a 30k context, so the payload must stay
    # identical to the tool rounds except for tool_choice.
    check("2a keeps tools in the payload (prompt prefix identical to the tool rounds)",
          len(seen_payloads) == 1
          and seen_payloads[0].get("tools") == tool_payload["tools"],
          repr(seen_payloads))
    check("2a2 forbids calls via tool_choice=none while preserving cache_prompt and capping max_tokens<=2048",
          seen_payloads[0].get("tool_choice") == "none"
          and seen_payloads[0].get("cache_prompt") is True
          and seen_payloads[0].get("max_tokens") == 2048,
          repr(seen_payloads))
    check("2a3 does not mutate the caller's tool payload",
          tool_payload["tool_choice"] == "auto"
          and "messages" not in tool_payload,
          repr(tool_payload))
    check("2a4 appends the summary request as the LAST message (nothing before it changes)",
          msgs[-1]["role"] == "user" and "Do not call tools" in msgs[-1]["content"]
          and msgs[0] == {"role": "system", "content": "sys"},
          repr(msgs[-1]))
    check("2b streams token events and populates parts + out['summary']",
          len(evts) == 1
          and "Bugliste" in out.get("summary", "")
          and any("Bugliste" in p for p in parts),
          f"evts={evts} out={out} parts={parts}")

    async def _failing_post_wait(*_a, **_kw):
        raise httpx.ConnectError("mock down")
        yield  # pragma: no cover

    async def _run_err():
        ctx = SimpleNamespace(settings={})
        out: dict = {}
        parts: list[str] = []
        with patch.object(dr, "_duo_coder_post_wait", side_effect=_failing_post_wait):
            async for _ in dr._duo_final_summary_turn(
                ctx,
                duo_loop=None,
                tool_payload={"model": "m"},
                dtool_msgs=[],
                parts=parts,
                coder_event_q=asyncio.Queue(),
                exec_mdl="m",
                dport=8101,
                hb_interval=5.0,
                duo_state=None,
                max_tokens=1024,
                out=out,
            ):
                pass
        return out, parts

    out_err, parts_err = asyncio.run(_run_err())
    check("2c transient ConnectError in final summary turn is swallowed cleanly",
          out_err == {} and parts_err == [])

    # Guard: when tool_payload carries no/empty tools, tool_choice must be omitted
    # so strict OpenAI-compatible servers never reject with HTTP 400.
    seen_no_tools: list[dict] = []

    async def _fake_post_no_tools(ctx, ps, **kw):
        seen_no_tools.append(dict(kw.get("_tool_payload") or {}))
        ps.dr_msg = {"role": "assistant", "content": "Done."}
        yield {"type": "token", "content": "Done."}

    async def _run_no_tools():
        ctx = SimpleNamespace(settings={})
        with patch.object(dr, "_duo_coder_post_wait", side_effect=_fake_post_no_tools):
            async for _ in dr._duo_final_summary_turn(
                ctx,
                duo_loop=None,
                tool_payload={"model": "m", "tools": [], "tool_choice": "auto"},
                dtool_msgs=[{"role": "system", "content": "sys"}],
                parts=[],
                coder_event_q=asyncio.Queue(),
                exec_mdl="m",
                dport=8101,
                hb_interval=5.0,
                duo_state=None,
                max_tokens=1024,
                out={},
            ):
                pass

    asyncio.run(_run_no_tools())
    check("2c2 omits tool_choice when tools list is empty/absent",
          len(seen_no_tools) == 1 and "tool_choice" not in seen_no_tools[0],
          repr(seen_no_tools))



if __name__ == "__main__":
    test_task_complete_arg_parsing()
    test_last_part_answers_for_the_whole_run()
    test_final_summary_turn_helper()
    print(f"\nResult: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
