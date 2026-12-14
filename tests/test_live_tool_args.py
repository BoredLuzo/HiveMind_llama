# -*- coding: utf-8 -*-
"""Direct mode streams the arguments of write_file / edit_file to the chat while
the model writes them ("tool_gen", as in the agentic loop), so the code shows up
live in the code panel. Other tools (run_bash ...) are not streamed."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check

import core.llm_transport as LT  # noqa: E402
from core.tool_loop import _parse_sse_delta  # noqa: E402


def _delta(idx, cid, name, args):
    fn = {"arguments": args}
    if name:
        fn["name"] = name
    return {"choices": [{"delta": {"tool_calls": [{"index": idx, "id": cid, "function": fn}]}}]}


async def _run(chunks):
    async def _fake_stream(*_a, **_kw):
        for c in chunks:
            yield c

    loop_obj = SimpleNamespace(cfg=SimpleNamespace(model="m", max_post_attempts=1, read_timeout_s=10.0),
                               _port=8101, _client=None, _abort_check=lambda: False)
    out = []
    with mock.patch.object(LT, "_stream_slot_once", side_effect=_fake_stream):
        async for item in LT.iter_tool_loop_post(
                loop_obj, {"messages": []}, stream=True,
                retry_allowed_fn=lambda *a, **k: False, grammar_compatible_fn=lambda _p: False,
                build_grammar_fn=lambda _n: None, inject_feedback_fn=lambda *a, **k: None,
                parse_sse_delta_fn=_parse_sse_delta):
            out.append(item)
    return out


out = asyncio.run(_run([
    {"choices": [{"delta": {"content": "I write the file now."}}]},
    _delta(0, "c1", "write_file", '{"path": "a.py", '),
    _delta(0, "", "", '"content": "print(1)"}'),
    {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
]))
gen = [e for e in out if isinstance(e, dict) and e.get("type") == "tool_gen"]
final = next((e for e in out if isinstance(e, tuple)), None)
check("write_file arguments stream live while the model writes them",
      "".join(e["content"] for e in gen) == '{"path": "a.py", "content": "print(1)"}'
      and all(e["name"] == "write_file" and e["call_id"] == "c1" for e in gen), repr(gen))
check("the finished call is still returned whole",
      final is not None and final[2] and final[2][0]["function"]["name"] == "write_file", repr(final)[:200])

out = asyncio.run(_run([
    _delta(0, "c2", "run_bash", '{"cmd": "ls"}'),
    {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
]))
check("run_bash arguments are not streamed as code",
      not [e for e in out if isinstance(e, dict) and e.get("type") == "tool_gen"])

sys.exit(h.finish("live_tool_args"))
