# -*- coding: utf-8 -*-
"""A follow-up in a chat only adds to the prompt the engine already read.

The date note, the tool note, project rules and search results ride in the
user turn. The saved chat holds only what the user typed, so the next request
used to differ from the last user turn on and the engine read the rest again
(2026-12-21: 11 of 14 chat requests). An engine that keeps the last answer
with its thinking (Qwen4 "turn splice") needs exactly this rule:

    all messages of request N are the start of request N+1, then the answer

Real seed, real message builder, real run_direct; only the model is faked.
"""
import asyncio
import datetime
import json
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import context.chat as CC  # noqa: E402
import context.chat_util as CU  # noqa: E402
import core.direct_runner as DR  # noqa: E402
import core.state as _state  # noqa: E402
from core import chat_history_seed as SEED  # noqa: E402
from hive_functions.pipeline import Pipeline  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tests.test_direct_pause_steer import _Ctx, _FakeStream, _async_noop, _recorder  # noqa: E402

h = Harness()
check = h.check

WS = Path(tempfile.mkdtemp(prefix="hvm_chat_stable_"))
CC._SESSIONS_DIR = WS
_state.pipeline = Pipeline()
_state.memory = _state.pipeline.memory
CID = "c0ffee01"
CHAT = WS / f"2026-12-21T09-22-00_t_{CID}.json"
turns: list[dict] = []


class _Clock(datetime.datetime):
    """Every request is built a minute later than the one before."""
    minute = 0

    @classmethod
    def now(cls, tz=None):
        cls.minute += 1
        return cls(2026, 12, 21, 9, 0) + datetime.timedelta(minutes=cls.minute)


def _make_messages(*a, **kw):
    with mock.patch("datetime.datetime", _Clock):
        return CU._make_messages(*a, **kw)


def save_chat():
    CHAT.write_text(json.dumps({"id": CID, "messages": turns}), encoding="utf-8")


def ask(text: str, answer: str, budget: int = 6000, **cfg) -> list[dict]:
    """One chat turn as the browser does it; returns the messages sent."""
    async def _reply(_msgs):
        yield (answer, "")

    async def _run():
        turns.append({"role": "user", "content": text})
        save_chat()
        ps = SEED._ChatHistorySeedState(chat_id=CID, mode="simple")
        with mock.patch("core.llm_stream._history_budget_tokens", lambda _s: budget):
            await SEED._chat_history_seed(ps)
        stream = _FakeStream([_reply])
        ctx = _Ctx("r1", CID, stream, _recorder([]))
        ctx.user_input = text
        ctx.settings.update(history_summarize_direct=False, **cfg)
        ctx.websearch_available = bool(cfg)
        ctx.memory = _state.memory
        ctx.pipeline.memory = _state.memory
        ctx.pipeline_sess_msgs = ps._pipeline_sess_msgs
        ctx.make_messages = _make_messages
        ctx.extract_ws_query = lambda t: t
        ctx.safe_web_search = lambda *_a, **_kw: _found()
        async for _ in DR.run_direct(ctx):
            pass
        turns.append({"role": "assistant", "content": answer})
        save_chat()
        return stream.calls[0][0], ps

    async def _found():
        return "1. A result the answer is built on"

    with mock.patch.object(DR, "_pick_direct_model", lambda *a, **k: "m"), \
            mock.patch.object(DR, "_refresh_judge_keepalive", lambda: _async_noop()), \
            mock.patch.object(DR, "run_peer_ratings", lambda **kw: _async_noop()):
        sent, ask.seed = asyncio.run(_run())
    return sent


def grows(before: list[dict], after: list[dict], answer: str) -> bool:
    n = len(before)
    return after[:n] == before and after[n] == {"role": "assistant", "content": answer}


try:
    a = ask("What is a KV cache?", "A store.")
    b = ask("weiter", "More.")
    c = ask("weiter", "Even more.")
    check("turn 2 starts with everything turn 1 sent", grows(a, b, "A store."), str(b[1:3])[:300])
    check("turn 3 starts with everything turn 2 sent, tool note included",
          grows(b, c, "More.") and "current active tools for this turn" in b[-1]["content"])
    check("the new turn carries date and tools of its own",
          c[-1]["content"].count("[System note: today is ") == 1
          and c[-1]["content"].count("current active tools for this turn") == 1)

    web = ask("Latest news?", "News.", direct_tools_tier="full",
              duo_websearch_enabled=True, pipeline_websearch_enabled=True)
    d = ask("And why?", "Because.")
    check("search results stay in the turn that used them",
          "A result the answer is built on" in web[-1]["content"] and grows(web, d, "News."))

    check("the saved chat and other readers keep the plain text",
          [m["content"] for m in turns if m["role"] == "user"]
          == ["What is a KV cache?", "weiter", "weiter", "Latest news?", "And why?"]
          and not any("[System note" in m["content"] for m in ask.seed._pipeline_history))

    # regenerate: the last answer is thrown away, the same question asked again
    del turns[-2:]
    e = ask("And why?", "Therefore.")
    f = ask("Thanks", "Welcome.")
    check("a repeated question continues from its newest version", grows(e, f, "Therefore."))

    # edit: another text replaces turn 2, everything after it is gone
    del turns[2:]
    g = ask("Explain it shorter", "Short.")
    i = ask("weiter", "Go on.")
    check("an edited chat never gets a note of the old version",
          grows(g, i, "Short.") and grows(a, g, "A store."))

    # a turn of another mode has no stored version and stays as typed
    turns.extend([{"role": "user", "content": "build it"}, {"role": "assistant", "content": "Built."}])
    j = ask("nice", "Yes.")
    check("turns without a stored version go in as typed",
          {"role": "user", "content": "[USER]\nbuild it"} in j and grows(i, j[:len(i) + 1], "Go on."))

    # too long for the budget: what is left out goes to the summary as typed
    for k in range(8):
        ask(f"question {k} " + "word " * 60, "answer " * 60, budget=700)
    left_out = ask.seed._history_dropped
    check("left-out turns reach the summary without notes",
          len(left_out) > 4 and not any("[System note" in m["content"] for m in left_out),
          str(left_out)[:300])
finally:
    shutil.rmtree(WS, ignore_errors=True)

sys.exit(h.finish("chat_prompt_stable"))
