# -*- coding: utf-8 -*-
"""Compression tail cap: keep-the-END, marker, tool pairing (audit 2026-10-30).

The cap rewrites tool outputs that survive a compression. A flip to
keep-the-head, a lost marker or a broken message order would feed the coder
a truncated tool result with no hint that it was cut - the kind of silent
corruption that poisons the next round. Until now this path had no test at
all (the changelog only said "verified offline").

Offline: `_compress_tool_context` in local_only mode (no model, no server).
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from context.compression import _compress_tool_context  # noqa: E402


from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="plain")

check = h.check


class _NoClient:
    async def post(self, *a, **k):
        raise RuntimeError("local_only must not call the LLM")


def build_list():
    base = "Agent notes: " + "quick brown fox " * 400
    msgs = []
    for i in range(1, 15):
        msgs.append({"role": "user", "content": base + f" Round {i}."})
        msgs.append({"role": "assistant", "content": f"Round {i} done."})
        body = ("HEAD-OF-DUMP\n" + "line of context\n" * 300
                + f"ERROR: assertion failed at round {i}\nFAILED test_x.py::{i}")
        msgs.append({"role": "tool", "name": "read_file",
                     "tool_call_id": f"call_{i}", "content": body})
        msgs.append({"role": "user", "content": f"Continue {i+1}."})
    return msgs


def run(cap):
    async def _go():
        return await _compress_tool_context(
            messages=build_list(), model="x", port=0, client=_NoClient(),
            system_prompt="sys", original_task="t", written_files=[], done_tasks=[],
            keep_recent_msgs=12, compression_mode="full", local_only=True,
            tail_tool_max_chars=cap)
    return asyncio.run(_go())


post, files, usage = run(400)
tools = [m for m in post if m.get("role") == "tool"]
check("cap keeps the three tail tool messages", len(tools) == 3, f"({len(tools)})")

for i, m in enumerate(tools, 1):
    c = m.get("content") or ""
    check(f"tool#{i}: END of the output survives (error text present)",
          "FAILED test_x" in c)
    check(f"tool#{i}: marker names the dropped head",
          "first " in c and "chars dropped" in c and "tail_tool_max_chars" in c)
    check(f"tool#{i}: head was actually dropped", "HEAD-OF-DUMP" not in c)
    check(f"tool#{i}: capped near the limit", len(c) < 400 + 200, f"({len(c)} chars)")
    check(f"tool#{i}: tool_call_id preserved", bool(m.get("tool_call_id")),
          m.get("tool_call_id") or "")

# message order: a tool message never follows a user message
seq = [m.get("role") for m in post]
bad = [i for i in range(1, len(seq)) if seq[i] == "tool" and seq[i-1] == "user"]
check("message order intact (no tool right after user)", not bad, f"({bad})")

# cap disabled -> content untouched
post2, _, _ = run(0)
tools2 = [m for m in post2 if m.get("role") == "tool"]
check("cap 0 leaves the texts untouched",
      all("HEAD-OF-DUMP" in ((m.get("content") or "")) for m in tools2))

# smaller cap -> shorter text, still ends with the error
post3, _, _ = run(120)
tools3 = [m for m in post3 if m.get("role") == "tool"]
check("smaller cap yields shorter content",
      all(len((m.get("content") or "")) < len((m2.get("content") or "")) + 200
          for m, m2 in zip(tools3, tools)),
      f"({[len(m.get('content') or '') for m in tools3]})")
check("smaller cap still keeps the tail", all("FAILED test_x" in (m.get("content") or "")
                                              for m in tools3))



# the file read last stays whole while there is room, at any context size
def last_read(ctx, target, size, notice):
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
    for i in range(1, 9):
        msgs.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": f"c{i}", "type": "function",
             "function": {"name": "read_file", "arguments": f'{{"path": "m{i}.txt"}}'}}]})
        msgs.append({"role": "tool", "name": "read_file", "tool_call_id": f"c{i}",
                     "content": f"HEAD {i}\n" + "words of prose here\n" * (size // 20) + f"END {i}"})
    if notice:
        msgs.append({"role": "user", "content": "[EXPLORATION PROGRESS: 8/10 files read]"})
    out, released, _ = asyncio.run(_compress_tool_context(
        messages=msgs, model="x", port=0, client=_NoClient(), system_prompt="sys",
        original_task="t", written_files=[], done_tasks=[], keep_recent_msgs=18, ctx_tokens=ctx,
        compression_mode="full", local_only=True, tail_tool_max_chars=8000, target_tokens=target))
    text = " ".join(str(m.get("content") or "") for m in out if m.get("role") == "tool")
    state = "whole" if "HEAD 8" in text and "END 8" in text else "cut" if "END 8" in text else "gone"
    return state, "m8.txt" in released


for notice in (False, True):
    after = "with a notice after it" if notice else "at the end"
    check(f"small context, {after}: a file that fits stays whole",
          last_read(28000, 20500, 9100, notice) == ("whole", False), last_read(28000, 20500, 9100, notice))
    check(f"large context, {after}: a large file stays whole",
          last_read(150000, 137850, 40000, notice) == ("whole", False), last_read(150000, 137850, 40000, notice))
    check(f"small context, {after}: one that does not fit keeps its end and may be read again",
          last_read(28000, 20500, 60000, notice) == ("cut", True), last_read(28000, 20500, 60000, notice))

# an uncapped large non-tool message counts its full tokens against half-target room
_mixed_msgs = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "task"},
    {"role": "assistant", "content": "starting"},
    {"role": "user", "content": "continue"},
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "m1.txt"}'}}]},
    {"role": "tool", "name": "read_file", "tool_call_id": "c1", "content": "OLD_HEAD\n" + "x" * 12000 + "\nOLD_END"},
    {"role": "assistant", "content": "y" * 28000},
]
_mixed_out, _, _ = asyncio.run(_compress_tool_context(
    messages=_mixed_msgs, model="x", port=0, client=_NoClient(), system_prompt="sys",
    original_task="t", written_files=[], done_tasks=[], keep_recent_msgs=18, ctx_tokens=32000,
    compression_mode="full", local_only=True, tail_tool_max_chars=4000, target_tokens=20000))
_mixed_tool = next((str(m.get("content") or "") for m in _mixed_out if m.get("role") == "tool"), "")
check("large non-tool tail message still causes older tool output to be capped",
      "OLD_HEAD" not in _mixed_tool and "OLD_END" in _mixed_tool, _mixed_tool[:120])

sys.exit(h.finish("tail_cap"))
