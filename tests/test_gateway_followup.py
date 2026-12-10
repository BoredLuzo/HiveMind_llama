# -*- coding: utf-8 -*-
"""Staying in one conversation on the phone.

A message during a run reaches that run or becomes the next one, the phone
keeps its chat, a stopped run leaves its progress in the chat, and /effort
has buttons. Real gateway and bridge, fake engine and fake Telegram.

Run: python tests/test_gateway_followup.py
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hivemind_gateway import main as gw_main  # noqa: E402
from hivemind_gateway.bridge_followup import CONTINUE_PROMPT  # noqa: E402
from hivemind_gateway.config import GatewayConfig  # noqa: E402
from hivemind_gateway.hive_client import HiveUnreachable  # noqa: E402
from hivemind_gateway.state import GatewayState  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check
OWNER = 111


class Resp:
    def __init__(self, code=200, body=None):
        self.status_code, self._body = code, body or {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise HiveUnreachable(f"HTTP {self.status_code}")


class Engine:
    """Runs follow a script of events; "wait" holds the run, "read" reads what
    was passed on to it, like the engine does between two tool rounds."""

    def __init__(self, *scripts):
        self.scripts = list(scripts)
        self.runs: list[dict] = []
        self.queue: list[dict] = []
        self.chats = {"tg": {"title": "[TG] phone", "messages": [], "age": 0}}
        self.conf: dict = {}
        self.journal_body: dict = {"active": False}
        self.go = asyncio.Event()
        self.waiting = asyncio.Event()
        self.aborted = False

    async def stream(self, q, chat_id, images=None, mode="", overrides=None, workspace=""):
        self.runs.append({"q": q, "chat": chat_id, "images": images, "overrides": overrides or {}})
        rid = f"run-{len(self.runs)}"
        self.queue.clear()
        for ev in self.scripts.pop(0) if self.scripts else [{"type": "token", "content": "ok"}, DONE]:
            if ev == "start":
                yield {"type": "run_id", "run_id": rid}
            elif ev == "wait":
                self.waiting.set()
                await self.go.wait()
            elif ev == "read":
                for text in self.queue:
                    yield {"type": "steer", "content": text, "images": 0}
                self.queue.clear()
            elif ev == "break":
                raise HiveUnreachable("stream broke")
            else:
                yield {"type": "done", "stop_reason": "aborted"} if self.aborted and ev is DONE else ev

    async def steer(self, run_id, text):
        self.queue.append(text)
        return Resp(200)

    async def abort_run(self, run_id):
        self.aborted = True
        return Resp(200)

    async def journal(self, run_id="", after=0):
        return dict(self.journal_body)

    async def settings(self):
        return dict(self.conf)

    async def pending_approval(self, run_id):
        return Resp(200, {"active": False})

    async def get_chats(self):
        return [{"id": cid, "title": c["title"], "msg_count": 2, "updated_at": time.time() - c["age"]}
                for cid, c in self.chats.items()]

    async def get_chat(self, chat_id):
        return Resp(200 if chat_id in self.chats else 404,
                    {"rev": 1, "messages": list(self.chats.get(chat_id, {}).get("messages", []))})

    async def put_chat_messages(self, chat_id, messages, base_rev):
        self.chats[chat_id]["messages"] = list(messages)
        return Resp(200, {"rev": base_rev + 1})


class Telegram:
    def __init__(self):
        self.sent: list[dict] = []
        self.edits: list[dict] = []
        self.toasts: list[str] = []

    async def send_message(self, chat_id, text, reply_markup=None, **_kw):
        self.sent.append({"text": text, "markup": reply_markup, "id": len(self.sent) + 1})
        return {"message_id": len(self.sent)}

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edits.append({"id": message_id, "text": text, "markup": reply_markup})
        return {}

    async def answer_callback_query(self, callback_id, text=None):
        self.toasts.append(text or "")
        return {}

    def button(self, prefix: str) -> str:
        for msg in reversed(self.sent):
            for row in (msg["markup"] or {}).get("inline_keyboard", []):
                for b in row:
                    if b["callback_data"].startswith(prefix):
                        return b["callback_data"]
        return ""

    def saw(self, text: str) -> bool:
        return any(text in m["text"] for m in self.sent)


DONE = {"type": "done", "stop_reason": "completed"}


class Phone:
    """The owner's phone in front of a real Gateway."""

    def __init__(self, engine: Engine, **state):
        st = GatewayState(Path(tempfile.mkdtemp(prefix="gwfollowup_")) / "state.json")
        st.data.update({"owner_telegram_id": OWNER, "tg_chat": {"hive_chat_id": "tg"}}, **state)
        self.tg, self.engine, self.n = Telegram(), engine, 0
        self.gw = gw_main.Gateway(self.tg, GatewayConfig(status_min_interval_s=0), st)
        self.gw.hive = self.gw.bridge.hive = engine

    async def _update(self, body: dict) -> None:
        self.n += 1
        await gw_main.process_update(self.gw, {"update_id": self.n, **body})

    async def text(self, text: str) -> None:
        user = {"id": OWNER}
        await self._update({"message": {"message_id": 900 + self.n, "date": int(time.time()), "from": user,
                                        "chat": {"id": OWNER, "type": "private"}, "text": text}})
        await asyncio.sleep(0.02)

    async def tap(self, data: str) -> None:
        await self._update({"callback_query": {
            "id": f"cb{self.n}", "from": {"id": OWNER}, "data": data,
            "message": {"message_id": 5, "date": int(time.time()), "chat": {"id": OWNER, "type": "private"}}}})
        await asyncio.sleep(0.02)

    async def idle(self) -> None:
        while self.gw._bg_tasks:
            await asyncio.wait_for(asyncio.gather(*list(self.gw._bg_tasks)), 10)

    def said(self, chat="tg") -> list[tuple]:
        return [(m["role"][0], m["content"]) for m in self.engine.chats[chat]["messages"]]


async def during_a_run():
    eng = Engine(["start", "wait", "read", {"type": "token", "content": "Built, dark."}, DONE])
    p = Phone(eng)
    await p.text("build the app")
    await p.text("also add a dark mode")
    check("a message during the run is confirmed", p.tg.saw("Passed on to the running run"))
    eng.go.set()
    await p.idle()
    check("the run read it, no second run", [r["q"] for r in eng.runs] == ["build the app"], str(eng.runs))
    check("it is part of the conversation", p.said() == [
        ("u", "build the app"), ("u", "also add a dark mode"), ("a", "Built, dark.")], str(p.said()))

    eng = Engine(["start", "wait", {"type": "token", "content": "Built."}, DONE])
    p = Phone(eng)
    await p.text("build the app")
    await p.text("now write tests")
    await p.text("and a README")
    eng.go.set()
    await p.idle()
    check("unread messages become ONE next run in the same chat",
          [(r["q"], r["chat"]) for r in eng.runs] == [
              ("build the app", "tg"), ("now write tests\n\nand a README", "tg")], str(eng.runs))

    eng = Engine(["wait", "start", "read", DONE])
    p = Phone(eng)
    await p.text("build the app")
    await p.text("use Rust")
    eng.go.set()
    await p.idle()
    check("a message before the run has an id reaches it too",
          ("u", "use Rust") in p.said() and len(eng.runs) == 1, str(p.said()))

    eng = Engine(["start", "wait", "read", DONE])
    p = Phone(eng)
    await p.text("build the app")
    note = await p.gw.bridge.start_text_run("like this", images=["PNG"])
    eng.go.set()
    await p.idle()
    check("a photo waits for the next run", "Images wait" in note and len(eng.runs) == 2
          and (eng.runs[1]["q"], eng.runs[1]["images"]) == ("like this", ["PNG"]), str(eng.runs))

    eng = Engine(["start", "wait", DONE])
    p = Phone(eng)
    await p.text("build the app")
    await p.text("make it blue")
    await p.text("/stop")
    eng.go.set()
    await p.idle()
    check("after /stop nothing starts by itself", len(eng.runs) == 1)
    check("after /stop the unread text comes back", p.tg.saw("make it blue"))

    eng = Engine(["start", "wait", "break"])
    p = Phone(eng)
    await p.text("build the app")
    await p.text("make it blue")
    eng.journal_body = {"active": True, "run_id": "run-1", "ts": time.time()}
    eng.go.set()
    await p.idle()
    check("a broken live stream does not start a second run", len(eng.runs) == 1)
    p.gw.bridge._mirror()["run_id"] = "run-1"
    eng.conf["telegram_mirror_enabled"] = True
    eng.journal_body = {"active": False, "done": True, "run_id": "run-1"}
    await p.gw.bridge.mirror_tick()
    check("its unread message comes back when the run ends",
          any("Send it again" in m["text"] and "make it blue" in m["text"] for m in p.tg.sent))

    eng = Engine()
    eng.conf["telegram_mirror_enabled"] = True
    eng.journal_body = {"active": True, "run_id": "pc-run", "ts": time.time(), "n": 1}
    p = Phone(eng)
    await p.gw.bridge.mirror_tick()
    await p.text("use tabs")
    await p.text("add docs")
    eng.journal_body = {"active": False, "done": True, "run_id": "pc-run", "n": 3, "frames": [
        'data: {"type": "steer", "content": "use tabs", "images": 0}',
        'data: {"type": "done", "stop_reason": "completed"}']}
    await p.gw.bridge.mirror_tick()
    back = [m["text"] for m in p.tg.sent if "Send it again" in m["text"]]
    check("a browser run gives back only what it did not read",
          len(back) == 1 and "add docs" in back[0] and "use tabs" not in back[0], str(back))


async def the_chat_stays():
    eng = Engine()
    eng.chats["pc1"] = {"title": "Big refactor", "messages": [], "age": 3 * 3600}
    eng.chats["pc2"] = {"title": "Quick question", "messages": [], "age": 5}
    p = Phone(eng, followed_chat="pc1")
    await p.text("go on")
    await p.idle()
    check("hours later, with a newer PC chat, the phone is still in its chat",
          eng.runs[-1]["chat"] == "pc1", str(eng.runs))
    button = p.tg.button("usechat:")
    check("the newer PC chat is offered as a button", button == "usechat:pc2", button)
    await p.tap(button)
    await p.text("and here?")
    await p.idle()
    check("the button switches the chat", eng.runs[-1]["chat"] == "pc2", str(eng.runs))
    check("no button for the chat it is in", p.tg.sent[-3]["markup"] is None, str(p.tg.sent[-3]))
    del eng.chats["pc2"]
    await p.text("still there?")
    await p.idle()
    check("a deleted chat falls back to the phone's own", eng.runs[-1]["chat"] == "tg", str(eng.runs))
    eng.chats["pc3"] = {"title": "Newest", "messages": [], "age": 0}
    await p.text("/chat auto")
    await p.text("hello")
    await p.idle()
    check("/chat auto takes the chat the browser used last", eng.runs[-1]["chat"] == "pc3", str(eng.runs))

    eng = Engine()
    eng.chats["pc1"] = {"title": "Big refactor", "messages": [], "age": 30}
    p = Phone(eng)
    await p.text("hi")
    await p.idle()
    check("from the phone's own chat the PC chat is offered, not taken",
          eng.runs[-1]["chat"] == "tg" and p.tg.button("usechat:") == "usechat:pc1", str(eng.runs))
    await p.text("/chat auto")
    await p.text("hello")
    await p.idle()
    check("/chat auto works after a message from the phone too",
          eng.runs[-1]["chat"] == "pc1", str(eng.runs))
    p.gw.bridge.set_follow_ui(False)
    check("/follow off: no button", await p.gw.bridge._switch_button("tg") is None)


async def after_a_stopped_run():
    work = [{"type": "tool_call", "name": "edit_file", "extra": {"path": "app.py"}},
            {"type": "file_change", "path": "src\\app.py", "op": "edit"},
            {"type": "tool_call", "name": "run_bash", "extra": {"cmd": "pytest -q"}}]
    eng = Engine(["start", *work, {"type": "done", "stop_reason": "hard_stop"}])
    p = Phone(eng)
    await p.text("build the app")
    await p.idle()
    kept = p.said()[-1][1]
    check("the chat keeps what the stopped run did",
          "src/app.py" in kept and "pytest -q" in kept, kept)
    button = p.tg.button("cont:")
    check("a stopped run offers Continue", button == "cont:tg", button)
    await p.tap(button)
    await p.idle()
    check("Continue starts the next run in the same chat",
          (eng.runs[-1]["q"], eng.runs[-1]["chat"]) == (CONTINUE_PROMPT, "tg"), str(eng.runs))
    check("a finished run keeps only its answer and offers no Continue",
          p.said()[-1] == ("a", "ok") and p.tg.sent[-1]["markup"] is None, str(p.said()[-1]))

    eng.go.clear()
    eng.scripts = [["start", "wait", DONE]]
    await p.text("more")
    await p.tap(button)
    check("Continue during a run starts nothing", "already working" in p.tg.toasts[-1], p.tg.toasts[-1])
    eng.go.set()
    await p.idle()
    p.gw.bridge.use_browser_chat("elsewhere")
    eng.chats["elsewhere"] = {"title": "Other", "messages": [], "age": 0}
    n = len(eng.runs)
    await p.tap(button)
    await p.idle()
    check("an old Continue does not act on another chat",
          len(eng.runs) == n and "another chat" in p.tg.toasts[-1], p.tg.toasts[-1])

    eng = Engine(["start", {"type": "done", "stop_reason": "model_load_failed", "detail": "Why.\nFix."}])
    p = Phone(eng)
    await p.text("build")
    await p.idle()
    check("a model that cannot start offers no Continue", not p.tg.button("cont:") and p.tg.saw("Fix."))


async def effort_buttons():
    eng = Engine()
    p = Phone(eng)
    await p.text("/effort")
    check("/effort shows the levels", p.tg.button("effort:coder:high") == "effort:coder:high")
    await p.tap("effort:coder:high")
    marked = [b["text"] for row in p.tg.edits[-1]["markup"]["inline_keyboard"] for b in row if "✓" in b["text"]]
    check("a tap sets the level and marks it", marked == ["✓ high"] and "high (phone)" in p.tg.edits[-1]["text"],
          f"{marked} {p.tg.edits[-1]['text']!r}")
    await p.tap("effort:planner:")
    check("the planner has its own buttons", "Buttons set: Planner" in p.tg.edits[-1]["text"])
    await p.tap("effort:planner:off")
    await p.text("go")
    await p.idle()
    ov = eng.runs[-1]["overrides"]
    check("the next run uses both",
          (ov.get("reasoning_effort"), ov.get("planner_reasoning_effort")) == ("high", "none"), str(ov))
    await p.tap("effort:coder:auto")
    await p.text("/effort low")
    check("typing the level still works",
          p.gw.state.data["run_overrides"]["reasoning_effort"] == "low")
    await p.tap("effort:coder:nonsense")
    check("an unknown level changes nothing",
          p.gw.state.data["run_overrides"]["reasoning_effort"] == "low")


async def main():
    for part in (during_a_run, the_chat_stays, after_a_stopped_run, effort_buttons):
        await asyncio.wait_for(part(), 60)

asyncio.run(main())
sys.exit(h.finish("gateway_followup"))
