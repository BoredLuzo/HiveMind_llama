# -*- coding: utf-8 -*-
"""Behavior test: non-streaming ToolLoop POST (2026-11-07 live finding).

The legacy tool-agent route (ToolLoopConfig.stream=False) parses the
response inside `client.stream(...)`. Without `await resp.aread()` the
parse raises httpx.ResponseNotRead and the whole route ends with
stop_reason=error. This drives the REAL ToolLoop against a local fake
server, no LLM.

Also: an answer that explains a tool call with a JSON example used to run
that example and lose the explanation; only a text that is nothing but calls
of offered tools counts as one.
"""
import asyncio
import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core.tool_loop import ToolLoop, ToolLoopConfig  # noqa: E402

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {name}{extra}")
    else:
        failed += 1
        print(f"  FAIL {name}{extra}")


ANSWERS: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            try:
                self.server.request_body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self.server.request_body = {}
        body = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": ANSWERS.pop(0) if ANSWERS else "OK"}}],
            "usage": {"completion_tokens": 1, "prompt_tokens": 3},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


async def _drive(tools=(), workspace=""):
    events = []
    async with httpx.AsyncClient() as client:
        loop = ToolLoop(
            config=ToolLoopConfig(
                stream=False, max_rounds=2 if tools else 1, max_post_attempts=1,
                model="fake:1b", tools=list(tools), tool_mode="",
                require_tool_call=False,
            ),
            http_client=client, port=port, workspace=workspace,
        )
        async for ev in loop.run([{"role": "user", "content": "hi"}]):
            events.append(ev)
        return loop.state, events


try:
    state, events = asyncio.run(_drive())
    types = [e.get("type") for e in events]
    text = "".join(str(e.get("content", "")) for e in events if e.get("type") == "token")
    check("non-stream POST completes without ResponseNotRead",
          state.stop_reason == "completed", f" (stop={state.stop_reason})")
    check("assistant text is emitted", text.strip() == "OK", f" ({text!r})")
    check("no error event", "error" not in types, f" ({types})")
    check("usage is summed into the loop state",
          state.prompt_tokens == 3 and state.completion_tokens == 1,
          f" (prompt={state.prompt_tokens}, completion={state.completion_tokens})")
    check("prompt prefix cache is requested",
          getattr(srv, "request_body", {}).get("cache_prompt") is True,
          f" ({getattr(srv, 'request_body', {}).get('cache_prompt')})")

    READ = [{"type": "function", "function": {"name": "read_file", "description": "Read a file.", "parameters": {
        "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}]
    CALL = json.dumps({"name": "read_file", "arguments": {"path": "a.txt"}})
    ws = Path(tempfile.mkdtemp(prefix="hm_text_call_"))
    (ws / "a.txt").write_text("inside the file\n", encoding="utf-8")
    for name, answer, runs in (
        ("a call written as text", CALL, True),
        ("in a code block", f"```json\n{CALL}\n```", True),
        ("in tool_call tags, after thinking", f"<think>I look.</think>\n<tool_call>\n{CALL}\n</tool_call>", True),
        ("in a tool_calls list", json.dumps({"tool_calls": [{"function": json.loads(CALL)}]}), True),
        ("an explanation with an example", f"This is how a call looks:\n```json\n{CALL}\n```\nIt reads a file.", False),
        ("an example inside a sentence", f"Send {CALL} to read it.", False),
        ("JSON data that names no offered tool", CALL.replace("read_file", "pandas"), False),
        ("JSON data without arguments", '{"name": "read_file"}', False),
    ):
        ANSWERS[:] = [answer]
        state, events = asyncio.run(_drive(READ, str(ws)))
        ran = [e for e in events if e.get("type") == "tool_result"]
        text = "".join(str(e.get("content", "")) for e in events if e.get("type") == "token")
        if runs:
            check(f"{name}: runs", len(ran) == 1 and "inside the file" in str(ran), f" ({ran} {text!r})")
        else:
            check(f"{name}: stays the answer", not ran and text.strip() == answer, f" ({ran} {text!r})")
finally:
    srv.shutdown()

print()
print("=" * 50)
print(f"  {passed} passed, {failed} failed  (total {passed + failed})")
print("=" * 50)
sys.exit(0 if failed == 0 else 1)
