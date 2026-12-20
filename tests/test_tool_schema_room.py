"""The tool schemas take room in the context: the answer length and the
compaction of old tool results must leave that room free."""
from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import backend.llama_client as LC  # noqa: E402
import core.tool_loop as TL  # noqa: E402
from core import direct_runner as DR  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tools import definitions as D  # noqa: E402
from utils.token import estimate_ctx_tokens, estimate_tools_tokens  # noqa: E402

h = Harness()
check = h.check

CTX = 8192
TOOLS = D._get_inline_tools(mode="direct_full", budget_chars=8000, include_git=False, settings={})
SCHEMA = estimate_tools_tokens(TOOLS)
check("the estimate sees the schemas", SCHEMA > 1500 and estimate_tools_tokens([]) == 0, f"({SCHEMA})")


def chat(tokens: int) -> list[dict]:
    return [{"role": "user", "content": "abc" * tokens}]


# ── 1. every round of the tool loop ─────────────────────────────────────────
def posted_max_tokens(msgs: list[dict], tools: list) -> int:
    seen: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "OK"}}],
            "usage": {"completion_tokens": 1, "prompt_tokens": 3}})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            loop = TL.ToolLoop(
                config=TL.ToolLoopConfig(
                    stream=False, max_rounds=1, max_post_attempts=1, model="fake:1b",
                    tools=tools, tool_mode="direct_full", num_ctx=CTX, max_tokens=4096,
                    require_tool_call=False),
                http_client=client, port=1, workspace="")
            async for _ in loop.run(list(msgs)):
                pass

    asyncio.run(go())
    return seen[0]["max_tokens"]


with_tools = posted_max_tokens(chat(3000), TOOLS)
check("loop: messages + schemas + answer fit the context",
      3000 + SCHEMA + with_tools <= CTX, f"({3000 + SCHEMA + with_tools})")
check("loop: a short chat keeps its full budget", posted_max_tokens(chat(200), TOOLS) == 4096)
check("loop: without tools nothing is held back", posted_max_tokens(chat(3000), []) == 4096)


# ── 2. Direct: the budget and the compaction it hands to the loop ───────────
def direct_loop(msgs: list[dict]) -> dict:
    seen: dict = {}

    class Loop:
        def __init__(self, config=None, on_compress=None, **_kw):
            seen.update(cfg=config, compact=on_compress)
            self.state = TL.ToolLoopState()
            self._client = types.SimpleNamespace(aclose=self._close)

        async def _close(self):
            return None

        async def run(self, _msgs):
            yield {"type": "token", "content": "ok"}

    class Manager:
        async def ensure_loaded(self, *_a, **_kw):
            return 1

    agent = types.SimpleNamespace(model="m", temperature=0.4, max_tokens=4096,
                                  thinking=False, thinking_budget=0)
    ctx = types.SimpleNamespace(
        settings={}, websearch_available=False, workspace="", run_id="", aborted=lambda: False,
        get_num_ctx=lambda _m, _r=None: CTX, pipeline=types.SimpleNamespace(agents={"direct": agent}))

    async def go():
        async for _ in DR._run_direct_tools(ctx, "m", msgs, "direct_full", DR._DirectToolsResult()):
            pass

    saved = LC.manager, TL.ToolLoop
    LC.manager, TL.ToolLoop = Manager(), Loop
    try:
        asyncio.run(go())
    finally:
        LC.manager, TL.ToolLoop = saved
    return seen


got = direct_loop(chat(2000))
total = 2000 + estimate_tools_tokens(got["cfg"].tools) + got["cfg"].max_tokens
check("Direct: messages + schemas + answer fit the context", total <= CTX, f"({total})")
check("Direct: a short chat keeps its full budget", direct_loop(chat(100))["cfg"].max_tokens == 4096)

history = [{"role": "user", "content": "go"}]
for i in range(10):
    history += [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": f"c{i}", "name": "read_file", "content": "line\n" * 290}]
size = estimate_ctx_tokens(history)
check("fixture: the messages alone are below the 72% mark, with schemas above",
      size < CTX * 0.72 < size + SCHEMA, f"({size:.0f})")
smaller = asyncio.run(got["compact"]([dict(m) for m in history], 1))
check("Direct: old tool results shrink before the schemas overflow the context",
      estimate_ctx_tokens(smaller) < size, f"({estimate_ctx_tokens(smaller):.0f} < {size:.0f})")

sys.exit(h.finish("tool_schema_room"))
