"""Staying in one conversation: messages during a run, the phone's chat, Continue.

A message that arrives while the phone's own run works is handed to that run.
The engine reports every message it has read with a ``steer`` event. What was
not read when the run ends becomes the next run in the same chat, so nothing
the owner types is lost.
"""
from __future__ import annotations

from typing import Any, TYPE_CHECKING

from httpx import HTTPError

from . import render
from .hive_client import HiveUnreachable
from .telegram_api import TelegramApiError

CONTINUE_PROMPT = "Continue where you stopped."
_WORK_FILES = 12
_WORK_STEPS = 5


class _BridgeFollowupMixin:

    if TYPE_CHECKING:
        # Cross-mixin contract: bound on RunBridge or sibling mixins.
        hive: Any
        ms: Any
        state: Any
        _run_lock: Any
        _ended_by_stop: bool
        _handed_over: dict[str, str]

        def _log_note(self, text: str) -> None: ...
        def _own_run_id(self) -> str | None: ...
        def _pinned_chat(self) -> dict | None: ...
        def follow_ui_enabled(self) -> bool: ...
        def _tg_chat(self) -> dict | None: ...
        def _mirror(self) -> dict: ...
        @staticmethod
        def _tool_line(ev: dict) -> str | None: ...
        async def _ui_chat_target_info(self, after_phone: bool = True) -> tuple[str, str]: ...
        async def _write_turn(self, chat_id: str, turn: dict) -> int: ...

    def _init_followup(self) -> None:
        # Messages for the running run, oldest first: {text, images, rid,
        # mirror}. rid is set once the engine has accepted the message,
        # mirror marks messages for a run that this bridge only watches.
        self._notes: list[dict] = []
        # /stop here or the stop button in the browser: start nothing after it.
        self._ended_by_stop = False
        self._work_files: dict[str, None] = {}
        self._work_steps: list[str] = []

    # -- messages while a run works ---------------------------------------

    async def add_note(self, text: str, images: list | None = None) -> str:
        """Hand a message to the own run that is working right now."""
        self._notes.append({"text": (text or "").strip(),
                            "images": list(images or []), "rid": None, "mirror": False})
        if images:
            # a running coder drops pictures it cannot see, a new run reads them
            return "🧭 Images wait for the running run to end, then this starts."
        await self._pass_notes_on()
        return ("🧭 Passed on to the running run. If it ends before reading "
                "this, it starts as the next run. /stop aborts.")

    async def _pass_notes_on(self) -> None:
        """Send what the engine does not have yet. Before the run has its id
        there is nobody to send to: the run_id event calls this again."""
        rid = self._own_run_id()
        for note in [n for n in self._notes if rid and not n["rid"] and not n["images"]]:
            note["rid"] = rid  # claimed before the await: a second pass must not send it too
            try:
                resp = await self.hive.steer(rid, note["text"])
            except (HiveUnreachable, HTTPError, OSError) as exc:
                note["rid"] = None
                self._log_note(f"message not passed on, it waits for the run end: {exc}")
                return
            if getattr(resp, "status_code", 500) >= 300:
                note["rid"] = None

    def _note_read(self, ev: dict) -> bool:
        """The run has read a message. True if it came from this phone."""
        text = str(ev.get("content") or "").strip()
        for note in self._notes:
            if note["text"] == text:
                self._notes.remove(note)
                return True
        return False

    async def _keep_read_note(self, chat_id: str, ev: dict) -> None:
        """A message the run has read belongs to the conversation."""
        if self._note_read(ev) and str(ev.get("content") or "").strip():
            try:
                await self._write_turn(
                    chat_id, {"role": "user", "content": str(ev["content"]).strip()})
            except (HiveUnreachable, HTTPError, OSError) as exc:
                self._log_note(f"read message not saved in the chat: {exc}")

    async def _next_from_notes(self, last: str) -> tuple[str, list] | None:
        """(text, images) of the next run, or None. After /stop or a failure
        nothing starts by itself: the owner gets the text back instead."""
        notes = [n for n in self._notes if not n["mirror"]]
        self._notes = [n for n in self._notes if n["mirror"]]
        if not notes:
            return None
        text = "\n\n".join(n["text"] for n in notes if n["text"])
        if self._ended_by_stop or last.startswith(("🔌", "⏳", "❌ Telegram")):
            await self._tell_unread(text)
            return None
        await self._say(f"➡️ The run ended before reading this, starting it now:\n{text[:300]}")
        return text, [img for n in notes for img in n["images"]]

    async def _tell_unread(self, text: str) -> None:
        await self._say("ℹ️ The run ended before reading this. Send it again "
                        f"if you still need it:\n{text[:1500] or '(image)'}")

    def _mirror_note(self, rid: str, text: str) -> None:
        self._notes.append({"text": text, "images": [], "rid": rid, "mirror": True})

    def _notes_to_mirror(self) -> None:
        """The live stream broke: the mirror reports the rest of this run."""
        rid = next((n["rid"] for n in self._notes if n["rid"]), None)
        for note in self._notes:
            note["mirror"], note["rid"] = True, note["rid"] or rid

    async def _mirror_note_read(self, rid: str, ev: dict) -> None:
        """The browser saves its own runs; a run the phone started is ours."""
        own_chat = self._handed_over.get(rid)
        if own_chat:
            await self._keep_read_note(own_chat, ev)
        else:
            self._note_read(ev)

    async def _mirror_notes_left(self, rid: str) -> None:
        """Same promise for a run that was started in the browser."""
        left = [n for n in self._notes if n["rid"] == rid]
        self._notes = [n for n in self._notes if n["rid"] != rid]
        if left:
            await self._tell_unread("\n\n".join(n["text"] for n in left))

    async def _say(self, text: str) -> None:
        try:
            await self.ms.send_message(text)
        except (TelegramApiError, OSError) as exc:
            self._log_note(f"note could not be sent: {exc}")

    # -- the phone's chat ---------------------------------------------------

    async def _auto_chat(self) -> tuple[str, str]:
        """(id, title) of the browser chat the phone is in, ("", "") = [TG].

        The phone stays in its chat until /new, /chat, the switch button or
        the result of a PC run (_follow_mirrored_chat). Only a phone without
        any chat starts in the one the browser used last.
        """
        cid = str(self.state.data.get("followed_chat") or "")
        if cid:
            try:
                chats = await self.hive.get_chats()
            except (HiveUnreachable, HTTPError, OSError, ValueError):
                return cid, ""
            for ch in chats or []:
                if isinstance(ch, dict) and str(ch.get("id") or "") == cid:
                    return cid, str(ch.get("title") or "")
            self.leave_browser_chat()  # deleted in the browser
        if (self._tg_chat() or {}).get("hive_chat_id"):
            return "", ""
        return await self._ui_chat_target_info()

    def leave_browser_chat(self) -> None:
        if self.state.data.pop("followed_chat", None) is not None:
            self.state.save()

    def use_browser_chat(self, chat_id: str) -> None:
        self.state.data.pop("pinned_chat", None)
        self.state.data["followed_chat"] = str(chat_id)
        self.state.save()

    def _follow_mirrored_chat(self, rid: str, chat_id: str) -> str:
        """The phone has just shown the result of a PC run: the next message
        answers it, so it belongs in that chat. Returns the line that says so."""
        if (not chat_id or rid in self._handed_over or self._pinned_chat()
                or not self.follow_ui_enabled()):
            return ""
        own = self._tg_chat() or {}
        if chat_id in (str(own.get("hive_chat_id") or ""),
                       str(self.state.data.get("followed_chat") or "")):
            return ""
        if own.get("new_chat_ts") and not own.get("last_active_ts"):
            return ""  # /new was sent during the run: that chat comes next
        self.use_browser_chat(chat_id)
        return "\n💬 Your next message continues this PC chat. /new starts a fresh one."

    async def current_chat_id(self) -> str:
        pin = self._pinned_chat()
        if pin:
            return str(pin["hive_chat_id"])
        cid, _ = await self._auto_chat()
        return cid or str((self._tg_chat() or {}).get("hive_chat_id") or "")

    async def _switch_button(self, chat_id: str) -> dict | None:
        """Button to a chat the browser has used more recently, if any."""
        cid, title = await self._ui_chat_target_info()
        if not cid or cid == chat_id or len(cid) > 50:
            return None
        return {"inline_keyboard": [[{
            "text": f"↪ Switch to PC chat: {(title or cid)[:30]}",
            "callback_data": f"usechat:{cid}"}]]}

    async def switch_chat(self, chat_id: str) -> str:
        """The switch button was tapped. Returns the note for the phone."""
        for ch in await self.hive.get_chats() or []:
            if isinstance(ch, dict) and str(ch.get("id") or "") == chat_id:
                self.use_browser_chat(chat_id)
                when = (" The running run stays in its chat."
                        if self._run_lock.locked() else "")
                return (f"💬 Your next messages go to: {str(ch.get('title') or chat_id)[:60]}."
                        f"{when} /new starts a fresh chat.")
        return "❌ That chat no longer exists."

    # -- after a run that did not finish ------------------------------------

    def _work_reset(self) -> None:
        self._work_files, self._work_steps = {}, []

    def _work_seen(self, ev: dict) -> None:
        if ev.get("type") == "file_change" and ev.get("path"):
            self._work_files[str(ev["path"]).replace("\\", "/")] = None
        elif ev.get("type") == "tool_call":
            line = (self._tool_line(ev) or "").removeprefix("🔧 ")
            if line and line not in self._work_steps[-1:]:
                self._work_steps = [*self._work_steps, line][-_WORK_STEPS:]

    def _work_note(self) -> str:
        """What the run got done, for the chat history. Without it the next
        run only reads "Run was aborted" and starts from zero."""
        files = list(self._work_files)
        lines = []
        if files:
            more = f" and {len(files) - _WORK_FILES} more" if len(files) > _WORK_FILES else ""
            lines.append("Files changed so far: " + ", ".join(files[:_WORK_FILES]) + more)
        if self._work_steps:
            lines.append("Last steps:\n" + "\n".join(f"- {s}" for s in self._work_steps))
        return render.filter_secrets("\n\n" + "\n".join(lines)) if lines else ""

    @staticmethod
    def _continue_button(chat_id: str, stop_reason: str) -> dict | None:
        """Not for a model that cannot start: that needs a fix first."""
        if stop_reason in ("", "completed", "model_load_failed", "vram_preflight_block"):
            return None
        return {"inline_keyboard": [[{"text": "▶ Continue", "callback_data": f"cont:{chat_id}"}]]}

    async def continue_refused(self, chat_id: str) -> str:
        """Why a tap on Continue cannot start a run, or ""."""
        if self._run_lock.locked() or self._mirror().get("run_id"):
            return "A run is already working."
        if await self.current_chat_id() != chat_id:
            return "You are in another chat now. /chat lists your chats."
        return ""
