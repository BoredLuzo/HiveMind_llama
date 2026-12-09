# -*- coding: utf-8 -*-
"""A rejected image costs the image, not the run - and stops name their cause.

Live bug: the vision encoder had no VRAM for one screenshot (HTTP 400
invalid_image_error). The coder run ended after 59 minutes as "loop_detected"
although nothing had been repeated. Now the newest image is dropped and the
request retried; an error that stays reports tool_round_error.

Hermetic: httpx.MockTransport, no llama-server, no model.

Run: python tests/test_image_error_recovery.py
Exit 0 = all pass, Exit 1 = failures.
"""
import asyncio
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import httpx  # noqa: E402

from core.agentic_duo_state import DuoRoundState  # noqa: E402
from core.agentic_tool_loop import AgenticToolLoop  # noqa: E402
from core.llm_transport import (  # noqa: E402
    IMAGE_DROPPED_NOTE, _handle_tool_loop_http_error, is_image_error,
)
from core.tool_loop import ToolLoopConfig  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check

_URL = "http://127.0.0.1:8765/v1/chat/completions"
_VRAM = json.dumps({"error": {
    "code": 400, "type": "invalid_image_error",
    "message": "vision encode failed: out of transient VRAM (needs 12 MiB)"}})


# ── 1. which errors are image errors ────────────────────────────────────────
check("the live VRAM error is an image error", is_image_error(400, _VRAM))
check("'failed to load image' is an image error", is_image_error(500, "failed to load image"))
check("'image input is not supported' is an image error",
      is_image_error(500, "image input is not supported - hint: provide the mmproj"))
check("a context overflow is not", not is_image_error(400, "the request exceeds the available context size"))
check("a malformed tool call is not", not is_image_error(500, "Failed to parse tool call arguments as JSON"))
check("a busy server is not", not is_image_error(503, _VRAM))


# ── 2. coder loop ───────────────────────────────────────────────────────────
async def _no_sleep(_delay=0):
    return None


class _Ctx:
    chat_id = None

    def aborted(self):
        return False

    def is_aborted_chat(self, _chat_id):
        return False


def _resp(status, text):
    ctype = "text/event-stream" if status == 200 else "application/json"
    return httpx.Response(status, text=text, headers={"content-type": ctype},
                          request=httpx.Request("POST", _URL))


_OK = ('data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
       "data: [DONE]\n\n")


def _img_msg(text):
    return {"role": "user", "content": [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]}


def _history():
    return [{"role": "system", "content": "coder"}, _img_msg("old shot"),
            {"role": "assistant", "content": "looks fine"}, _img_msg("new shot")]


def _drive(responses):
    """Return (result, request messages per POST, history after the run)."""
    sent, queue, history = [], list(responses), _history()

    def _server(request):
        sent.append(json.loads(request.content)["messages"])
        return queue.pop(0)

    loop = AgenticToolLoop(
        config=ToolLoopConfig(stream=True, max_post_attempts=20, model="fake:1b"),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_server)),
        round_state=DuoRoundState(current_port=8765, exec_model="fake:1b", think_runtime=False),
        workspace="", run_id="")

    async def _go():
        try:
            return await loop.post_with_retry(
                {"model": "fake:1b", "messages": copy.deepcopy(history), "tools": [], "stream": True},
                dtool_msgs=history, ctx=_Ctx(), _parts=[])
        finally:
            await loop._client.aclose()

    with mock.patch("asyncio.sleep", new=_no_sleep), \
            mock.patch("core.telemetry.append_round"), \
            mock.patch("core.budgets.update_cpt_ema"):
        return asyncio.run(_go()), sent, history


def _images(messages):
    return sum(1 for m in messages if isinstance(m.get("content"), list)
               for p in m["content"] if p.get("type") == "image_url")


res, sent, history = _drive([_resp(400, _VRAM), _resp(200, _OK)])
check("the run goes on after one rejected image",
      res.get("dr_stream_ok") is True and not res.get("loop_detected"), str(res))
check("only the newest image is dropped", [_images(m) for m in sent] == [2, 1])
check("the older prefix stays byte-identical (KV cache)", sent[0][:3] == sent[1][:3])
check("the model is told it did not see the image",
      "new shot" in str(history[-1]["content"]) and IMAGE_DROPPED_NOTE in str(history[-1]["content"]))
check("the dropped image is not sent again in later rounds", _images(history) == 1)

res, sent, history = _drive([_resp(400, _VRAM), _resp(400, _VRAM), _resp(200, _OK)])
check("a second rejection drops all images",
      [_images(m) for m in sent] == [2, 1, 0] and not res.get("loop_detected"))

res, sent, history = _drive([_resp(400, _VRAM)] * 3)
check("with no image left the round ends instead of retrying forever",
      len(sent) == 3 and bool(res.get("stop_error")), f"posts={len(sent)}")

res, sent, history = _drive([_resp(400, "bad grammar")])
check("any other HTTP 400 carries its cause", "bad grammar" in str(res.get("stop_error")))
check("... and leaves the images alone", _images(history) == 2)


# ── 3. Direct / pipeline loop (shared transport) ────────────────────────────
def _direct(payload, attempt):
    events = []
    action, _ = asyncio.run(_handle_tool_loop_http_error(
        SimpleNamespace(cfg=ToolLoopConfig(max_post_attempts=3)), _resp(400, _VRAM),
        payload, attempt, retry_allowed_fn=lambda *_: False,
        inject_feedback_fn=lambda *_a, **_k: None, build_grammar_fn=lambda _n: None,
        grammar_compatible_fn=lambda _p: False, use_gbnf_grammar=False,
        fdbk_injected=[False], events_out=events))
    return action, events


payload = {"messages": _history()}
action, events = _direct(payload, 0)
check("Direct retries without the newest image",
      action == "retry" and _images(payload["messages"]) == 1 and events[0]["type"] == "status")
action, _ = _direct(payload, 1)
check("Direct drops the rest on the second rejection",
      action == "retry" and _images(payload["messages"]) == 0)
try:
    _direct(payload, 1)
    _gave_up = False
except RuntimeError as exc:
    _gave_up = "invalid_image_error" in str(exc)
check("Direct gives up with the real cause when no image is left", _gave_up)


# ── 4. the stop reason the user sees ────────────────────────────────────────
from core.duo_epilogue import _duo_session_epilogue  # noqa: E402


def _auto_stop_text(*, timed_out=False, server_error=False, aborted=False):
    events = []

    async def _emit(ev):
        events.append(ev)
        return ev

    ctx = mock.MagicMock()
    ctx.emit = _emit
    ps = SimpleNamespace(
        coder_out="", _written_files=["a.js"], _duo_timed_out=timed_out, _loop_detected=True,
        _tool_round_error=server_error, _parts=[], _lifetime_tool_rounds=104, _explore_only_rounds=0,
        carry={"_total_tool_errors_ref": [0], "_last_run_bash_failure": None})

    async def _first():
        gen = _duo_session_epilogue(ctx, ps)
        await anext(gen)
        await gen.aclose()

    with mock.patch("core.duo_epilogue.is_ctx_aborted", return_value=aborted):
        asyncio.run(_first())
    return events[0]["content"]


check("a server error is reported as tool_round_error",
      "(tool_round_error)" in _auto_stop_text(server_error=True))
check("a timeout is reported as timeout_guard", "(timeout_guard)" in _auto_stop_text(timed_out=True))
check("a user abort is reported as aborted", "(aborted)" in _auto_stop_text(aborted=True))
check("a real loop is still reported as loop_detected", "(loop_detected)" in _auto_stop_text())

if __name__ == "__main__":
    sys.exit(h.finish("image_error_recovery"))
