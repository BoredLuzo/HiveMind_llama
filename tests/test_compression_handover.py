# -*- coding: utf-8 -*-
"""What a long run or chat still knows after its old messages were summed up."""
import asyncio
import pathlib
import sys
from unittest import mock

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1]), str(pathlib.Path(__file__).resolve().parent)]

import httpx  # noqa: E402

import _harness  # noqa: E402
from context import compression as C  # noqa: E402

h = _harness.Harness()
check = h.check
told: list[str] = []


def model(request):
    told.append(request.content.decode())
    return httpx.Response(200, json={"choices": [{"message": {"content": "Notes on hello.py. " * 12}}], "usage": {}})


def compress(messages, local):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            return await C._compress_tool_context(
                messages=messages, model="m", port=1, client=client, system_prompt="sys", original_task="Fix the build",
                written_files=["hello.py"], done_tasks=[], local_only=local, keep_recent_msgs=2)
    return asyncio.run(go())[0]


def turn(n, note, result, tool="read_file"):
    call = {"id": f"c{n}", "type": "function", "function": {"name": tool, "arguments": "{}"}}
    return [{"role": "assistant", "content": note, "tool_calls": [call]},
            {"role": "tool", "name": tool, "tool_call_id": f"c{n}", "content": result}]


def reads(start, count):
    return [m for n in range(start, start + count) for m in turn(n, "", f"line {n}")]


HEAD = [{"role": "system", "content": "sys"}, {"role": "user", "content": "Fix the build"}]
RED = "[TOOL_ERROR:RUN_BASH_NONZERO] run_bash: run_bash exited with code 1\nerror TS2304: Cannot find name\n[exit code: 1]"
text = lambda messages: "\n".join(str(m.get("content")) for m in messages if m["role"] == "user")  # noqa: E731

work = HEAD + turn(1, "The parser drops the last token,\n\n**so** I keep it.", "x") + turn(2, "", RED, "run_bash") + turn(9, "<think>only a thought</think>", "x") + reads(3, 6)
with mock.patch("tools.background.list_background", lambda: [
        {"handle": "bg_7", "cmd": "npm run dev", "running": True}, {"handle": "bg_8", "cmd": "old", "running": False}]):
    first = compress(work, True)
check("without a model: what the coder found out is still there", "The parser drops the last token, **so** I keep it." in text(first), text(first)[-900:])
check("a round that only thought leaves no empty note", "- \n" not in text(first).split("What you noted")[1].split("**The last")[0], text(first)[-900:])
check("so is the command that still fails", "TS2304" in text(first))
check("and the process that runs in the background", "bg_7" in text(first) and "bg_8" not in text(first))

again = text(compress(first + reads(21, 6), True))
check("a second time without a new command: it still fails, said once", again.count("TS2304") == text(first).count("TS2304"), again[-900:])
check("and the third time", text(compress(compress(first + reads(21, 6), True) + reads(31, 6), True)).count("TS2304") == text(first).count("TS2304"))
second = text(compress(first + turn(20, "The lexer is fine.", "[run_bash: exit 0]", "run_bash") + reads(21, 6), True))
check("a second time: the notes of both are there, once",
      second.count("The parser drops the last token") == 1 and "The lexer is fine." in second, second[-900:])
check("a command that works by now is not reported as failed", "TS2304" not in second)

silent = compress(HEAD + reads(1, 8), True)  # nothing noted yet
noted = compress(silent + turn(20, "The lexer is fine.", "x") + reads(21, 6), True)
third = text(compress(noted + reads(31, 6), True))
check("a note that came after a summary without notes is there after the next one too", third.count("The lexer is fine.") == 1, third[-900:])
check("the frame of a summary is no note", third.count("**Original Task:**") == 1, third[-900:])
model_first = compress(noted + turn(30, "", "x") + reads(31, 6), False)
check("notes of a model are there after two without one",
      "Notes on hello.py." in text(compress(compress(model_first + reads(41, 6), True) + reads(51, 6), True)))

listed = text(compress(HEAD + [m for n in range(60) for m in [
    {"role": "assistant", "content": "", "tool_calls": [{"id": f"r{n}", "type": "function", "function": {
        "name": "read_file", "arguments": f'{{"path": "src/f{n}.py"}}'}}]},
    {"role": "tool", "name": "read_file", "tool_call_id": f"r{n}", "content": "// see /continue and /ESLint/rules"}]], True))
listed = [line.strip()[2:] for line in listed.split("PREVIOUSLY EXPLORED")[1].split("\n\n")[0].splitlines()[1:]]
check("the list of files read before names files, the newest 40", len(listed) == 40 and all(
    f.startswith("src/f") for f in listed) and "src/f50.py" in listed and "src/f1.py" not in listed, str(listed[:5]))

told.clear()
compress(first + reads(30, 8), False)
check("with a model: it reads the summary before", len(told) == 1 and "The parser drops the last token" in told[0], str(told)[:300])

# -- a long Direct chat
asked: list[str] = []


async def answer(_model, messages, *_a, **_k):
    asked.append(messages[0]["content"])
    if len(asked[-1]) > 16384 * 3:
        raise RuntimeError("the request exceeds the available context size")
    yield f"Summary number {len(asked)}."


def chat(turns):
    return [m for n in range(turns) for m in (
        {"role": "user", "content": f"Question {n}. " + "why " * 150}, {"role": "assistant", "content": f"Answer {n}. " + "so " * 200})]


with mock.patch.object(C, "_pipeline_chat_stream", answer), mock.patch.object(C, "_registry_get", lambda *_a: "m"), \
        mock.patch.object(C, "_SESSION_SUMMARY_CACHE", {}):
    out = asyncio.run(C.summarize_dropped(chat(60), 16384))["content"]
    check("a long chat fits into the request, the newest part of it", "Summary number 1." in out and "Question 59." in asked[0]
          and "Question 0." not in asked[0], out[:200])
    asyncio.run(C.summarize_dropped(chat(90), 16384))
    check("the next one builds on it", "Summary number 1." in asked[1] and "Question 89." in asked[1], asked[1][:200])
with mock.patch.object(C, "_registry_get", lambda *_a: ""), mock.patch.object(C, "_SESSION_SUMMARY_CACHE", {}):
    out = asyncio.run(C.summarize_dropped(chat(60), 16384))["content"]
    check("without a model the last questions are named, not the first", "Question 59." in out and "Question 0." not in out, out[:300])

sys.exit(h.finish("compression_handover"))
