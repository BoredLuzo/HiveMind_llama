# -*- coding: utf-8 -*-
"""A scripted engine, a fake Telegram and the owner's phone in front of the
real gateway, shared by the gateway suites."""
from __future__ import annotations

import asyncio
import tempfile
import time
from pathlib import Path

from hivemind_gateway import main as gw_main
from hivemind_gateway.config import GatewayConfig
from hivemind_gateway.hive_client import HiveUnreachable
from hivemind_gateway.state import GatewayState
from hivemind_gateway.telegram_api import TelegramApiError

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
    was passed on to it, like the engine does between two tool rounds, and
    "needs approval" pauses until somebody decides."""

    def __init__(self, *scripts):
        self.scripts = list(scripts)
        self.runs: list[dict] = []
        self.queue: list[dict] = []
        self.chats = {"tg": {"title": "[TG] phone", "messages": [], "age": 0}}
        self.conf: dict = {}
        self.searxng = True
        self.journal_body: dict = {"active": False}
        self.go = asyncio.Event()
        self.waiting = asyncio.Event()
        self.aborted = False
        self.pending: dict = {}
        self.decisions: list[tuple] = []
        self.decided = asyncio.Event()

    async def stream(self, q, chat_id, images=None, mode="", overrides=None, workspace=""):
        self.runs.append({"q": q, "chat": chat_id, "images": images, "mode": mode, "overrides": overrides or {}})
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
            elif isinstance(ev, dict) and ev.get("type") == "needs approval":
                self.decided.clear()
                self.pending = {**ev, "type": "approval_request", "run_id": rid}
                yield dict(self.pending)
                await self.decided.wait()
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
        return Resp(200, {"active": True, **self.pending} if self.pending else {"active": False})

    async def decide_approval(self, run_id, answer, decision_id="", tool=""):
        self.decisions.append((decision_id, answer))
        self.pending = {}
        self.decided.set()
        return Resp(200, {"routed": "pause"})

    async def set_setting(self, key, value):
        self.conf[key] = value
        return Resp(200)

    async def get_models(self):
        return {"models": ["m-a", "m-b", "m-c"], "profiles": []}

    async def web_search_up(self):
        return self.searxng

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
        self.down = False   # no network, the PC was asleep

    async def send_message(self, chat_id, text, reply_markup=None, **_kw):
        if self.down:
            raise TelegramApiError("sendMessage", "transport: getaddrinfo failed")
        self.sent.append({"text": text, "markup": reply_markup, "id": len(self.sent) + 1})
        return {"message_id": len(self.sent)}

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None, parse_mode=None):
        self.edits.append({"id": message_id, "text": text, "markup": reply_markup})
        for msg in self.sent:
            if msg["id"] == message_id:
                msg["now"] = text
        return {}

    async def download_file(self, file_id, max_bytes=0):
        return b"" if file_id == "empty" else file_id.encode()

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

    def screen(self) -> list[str]:
        """What the owner reads now, edits included."""
        return [m.get("now") or m["text"] for m in self.sent]

    def saw(self, text: str) -> bool:
        return any(text in m["text"] for m in self.sent)


DONE = {"type": "done", "stop_reason": "completed"}


class Phone:
    """The owner's phone in front of a real Gateway."""

    def __init__(self, engine: Engine, cfg: dict | None = None, **state):
        st = GatewayState(Path(tempfile.mkdtemp(prefix="gwfollowup_")) / "state.json")
        st.data.update({"owner_telegram_id": OWNER, "tg_chat": {"hive_chat_id": "tg"}}, **state)
        self.tg, self.engine, self.n = Telegram(), engine, 0
        self.gw = gw_main.Gateway(self.tg, GatewayConfig(**{"status_min_interval_s": 0, **(cfg or {})}), st)
        self.gw.hive = self.gw.bridge.hive = engine

    async def _update(self, body: dict) -> None:
        self.n += 1
        await gw_main.process_update(self.gw, {"update_id": self.n, **body})

    async def text(self, text: str = "", sent_ago: float = 0, **more) -> None:
        user = {"id": OWNER}
        await self._update({"message": {"message_id": 900 + self.n, "date": int(time.time() - sent_ago), "from": user,
                                        "chat": {"id": OWNER, "type": "private"}, "text": text, **more}})
        await asyncio.sleep(0.02)

    async def photo(self, file_id: str, caption: str = "", album: str = "") -> None:
        await self.text(photo=[{"file_id": file_id}], **({"caption": caption} if caption else {}),
                        **({"media_group_id": album} if album else {}))

    async def tap(self, data: str) -> None:
        await self._update({"callback_query": {
            "id": f"cb{self.n}", "from": {"id": OWNER}, "data": data,
            "message": {"message_id": 5, "date": int(time.time()), "chat": {"id": OWNER, "type": "private"}}}})
        await asyncio.sleep(0.02)

    async def idle(self) -> None:
        while self.gw._bg_tasks:
            await asyncio.wait_for(asyncio.gather(*list(self.gw._bg_tasks)), 10)
            await asyncio.sleep(0)  # a finished task leaves the set one loop step later

    def said(self, chat="tg") -> list[tuple]:
        return [(m["role"][0], m["content"]) for m in self.engine.chats[chat]["messages"]]
