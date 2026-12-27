"""Voice, result-mode, and finish delivery mixin for RunBridge."""
from __future__ import annotations

import asyncio
from typing import Any, TYPE_CHECKING

from httpx import HTTPError

from . import render
from .hive_client import HiveUnreachable
from .send import PolicyViolation
from .telegram_api import TelegramApiError

STOP_REASON_TEXT = {
    "model_load_failed":
        "❌ Model could not be loaded.",
    "vram_preflight_block":
        "❌ VRAM block: another model run is active on the PC. "
        "End it and send again.",
    "timeout": "⏱ Run ended due to timeout.",
    "hard_stop": "⏹ Run was hard-aborted.",
    "graceful_stop": "⏹ Run was stopped gracefully.",
    "aborted": "⏹ Run was aborted.",
    "loop_detected": "⏹ Run aborted (repetition loop detected).",
    "tool_round_error": "⏹ Run stopped: the model server rejected a request "
                        "(not a loop). Send a follow-up to continue.",
    "wedge_escalated": "⏹ Run aborted (wedged edit, "
                       "repair failed).",
    "halted": "⏹ Run halted.",
    "verification_required_after_write": "⚠ The run is done, but its tests are not green.",
    "max_tool_rounds": "⏹ Run stopped at the round limit (partial "
                       "result below, if any).",
}
FINAL_CHUNK_LIMIT = 3
RETRY_AFTER_S = 5.0     # first wait when Telegram is not reachable, doubles up to 30


class _BridgeVoiceMixin:

    if TYPE_CHECKING:
        # Cross-mixin contract: bound on RunBridge or sibling mixins.
        hive: Any
        cfg: Any
        ms: Any

        async def _write_turn(self, chat_id: str, turn: dict) -> int: ...
        async def _edit_status(self, message_id: Any, text: Any) -> None: ...
        def _log_note(self, text: str) -> None: ...
        async def _send_chunk(self, plain: str, reply_markup: dict | None = None) -> None: ...
        def _work_note(self) -> str: ...
        def _final_text(self, view: dict) -> str: ...
        @staticmethod
        def _continue_button(chat_id: str, stop_reason: str) -> dict | None: ...

    async def _progress_ok(self) -> bool:
        """telegram_progress_msgs=false silences the info channel.

        Evaluated lazily and cached for a few seconds: the bridge emits progress
        in tight loops and the settings call is an HTTP round trip.
        """
        from . import bridge as _b
        now = _b._now()
        cached = getattr(self, "_progress_cache", None)
        if cached and now - cached[0] < 5.0:
            return cached[1]
        ok = await self._progress_msgs()
        self._progress_cache = (now, ok)
        return ok


    async def _preload_voice(self) -> None:
        """Warm the TTS sidecar at run start when the result may be a voice note.

        This is what makes a phone-only flow work without touching the PC: the
        engine is up before the answer arrives, so the first spoken sentence costs
        ~1 s instead of a ~12 s sidecar start. Best effort - a failure only means
        the first sentence is late, never that the run fails.
        """
        try:
            s = await self.hive.settings()
        except (HiveUnreachable, HTTPError, OSError):
            return
        if not (s or {}).get("tts_enabled", False):
            return
        mode = str((s or {}).get("telegram_result_mode") or "both").strip().lower()
        if mode == "text" and not (s or {}).get("telegram_voice_out", False):
            return
        try:
            await self.hive.warm_voice()
        except (HiveUnreachable, HTTPError, OSError) as exc:
            self._log_note(f"voice preload skipped: {exc}")

    async def _result_mode(self) -> str:
        """text | voice | both for the FINAL answer (telegram_result_mode).

        "voice" is the pure results channel: the model-generated answer as a
        voice note, the progress lines stay text (telegram_progress_msgs can drop
        those too). Falls back to "both" when the setting is missing or invalid so
        an old settings.json never silences a run.
        """
        try:
            s = await self.hive.settings()
        except (HiveUnreachable, HTTPError, OSError):
            return "both"
        mode = str((s or {}).get("telegram_result_mode") or "both").strip().lower()
        return mode if mode in ("text", "voice", "both") else "both"

    async def _progress_msgs(self) -> bool:
        try:
            s = await self.hive.settings()
        except (HiveUnreachable, HTTPError, OSError):
            return True
        return bool((s or {}).get("telegram_progress_msgs", True))

    async def _voice_out_enabled(self) -> bool:
        """cfg.voice_out (gateway.toml) OR the engine's telegram_voice_out."""
        if self.cfg.voice_out:
            return True
        try:
            s = await self.hive.settings()
        except (HiveUnreachable, HTTPError, OSError):
            return False
        return bool((s or {}).get("telegram_voice_out", False))

    _voice_sent: bool = False

    async def _maybe_voice_answer(self, answer: str) -> None:
        """VOICE OUT (1.4, opt-in): send the final answer as a voice note.

        Never blocks or fails the run: every error is logged as a note and the
        text answer is already on its way/in the chat. The engine applies the
        voice and speed from the settings (cosette, 1.08x by default) and caps
        the text at 600 characters itself.
        """
        answer = (answer or "").strip()
        if not answer:
            return
        self._voice_sent = False
        if not await self._voice_out_enabled():
            return
        try:
            ogg, code = await self.hive.tts(answer)
        except (HiveUnreachable, HTTPError, OSError) as exc:
            self._log_note(f"voice answer skipped: {exc}")
            return
        if not ogg:
            self._log_note(f"voice answer skipped: {code or 'no audio'}")
            return
        try:
            await self.ms.send_voice(ogg, 0)
            self._voice_sent = True
        except (PolicyViolation, HiveUnreachable, HTTPError, OSError, TelegramApiError) as exc:
            self._log_note(f"voice answer send failed: {exc}")

    async def _until_online(self, send: Any, *args: Any) -> None:
        """Send something that has to arrive: without a network (the PC slept,
        the Wi-Fi is gone) wait and try again. A rejected message still raises."""
        wait = RETRY_AFTER_S
        while True:
            try:
                await send(*args)
                return
            except TelegramApiError as exc:
                if not exc.offline:
                    raise
                self._log_note(f"Telegram not reachable, the result waits: {exc}")
            await asyncio.sleep(wait)
            wait = min(wait * 2, 30.0)

    async def _send_result(self, text: str, markup: dict | None, note: str = "") -> None:
        """The result in up to three messages, or as a document with a note."""
        from . import bridge as _b
        chunks = render.split_message(text)
        if len(chunks) > _b.FINAL_CHUNK_LIMIT:
            await self._until_online(self.ms.send_document, text.encode("utf-8"), "result.txt")
            if markup or note:
                await self._until_online(
                    self._send_chunk, note or "⏹ The run is not finished.", markup)
            return
        for i, chunk in enumerate(chunks, 1):
            await self._until_online(
                self._send_chunk, chunk, markup if i == len(chunks) else None)

    async def _finish(self, chat_id, q, parts, stop_reason, error_text,
                      denied, status_id, truncated: bool = False,
                      detail: str = "", view: dict | None = None) -> str:
        """view: what the phone has seen of the run. It gets the rest of the
        answer, the chat in HiveMind keeps all of it."""
        from . import bridge as _b

        def _clean(raw: str) -> str:
            lost = ("\n\n[⚠️ Answer incomplete: tokens were dropped "
                    "by the Telegram rate limit.]") if truncated else ""
            return (render.filter_secrets(raw.strip()) + lost).strip()

        full = _clean("".join(parts))
        answer = _clean(self._final_text(view)) if view else full
        spoken = answer or _clean((view or {}).get("last_text") or "")
        stop_line = ""
        if (stop_reason or "completed") != "completed":
            stop_line = _b.STOP_REASON_TEXT.get(
                stop_reason, f"⏹ Run finished ({stop_reason}).")
            if detail:
                stop_line += "\n" + detail
        notes = []
        if denied:
            notes.append(f"🔒 {denied} approval(s) auto-denied.")

        def _compose(body: str) -> str:
            if stop_reason == "error":
                out = f"❌ Run error: {detail or error_text or 'unknown'}" + (f"\n\n{body}" if body else "")
            elif stop_line:
                out = stop_line + (f"\n\n{body}" if body else "")
            else:
                out = body or ("✅ Done." if full else "⏹ Run finished without any text output.")
            return "\n".join([out, *notes])

        text = _compose(answer)

        # the chat first: it keeps the answer even if the phone is unreachable
        try:
            text_kept = _compose(full) + (self._work_note() if stop_line or not full else "")
            await self._write_turn(
                chat_id, {"role": "assistant", "content": text_kept})
        except (HiveUnreachable, HTTPError, OSError) as exc:
            self._log_note(f"assistant turn write failed: {exc}")

        # RESULT-MODE (1.4.2): text | voice | both. "voice" only makes sense for
        # a real answer - an error or an empty result stays text, otherwise the
        # owner would get silence with no explanation.
        _mode = await self._result_mode() if stop_reason != "error" and spoken else "both"
        # a voice-only channel must still carry the SAFETY lines: auto-denied
        # approvals and a stop reason that is not "completed" are information the
        # owner cannot get anywhere else.
        _markup = self._continue_button(chat_id, stop_reason)
        if _mode == "voice":  # only set when there is an answer to speak
            await self._maybe_voice_answer(spoken)
            if not self._voice_sent:
                await self._send_result(text, _markup)
            elif _tail := "\n".join([*notes, stop_line]).strip():
                await self._send_result(_tail, _markup)
        else:
            await self._send_result(text, _markup)
            # VOICE OUT: the clean answer (no ❌/⏹ decorations) as a voice note,
            # only when the mode includes voice and the run produced text.
            if stop_reason != "error" and spoken and _mode == "both":
                await self._maybe_voice_answer(spoken)
        if status_id is not None:
            await self._edit_status(status_id, "✅ done.")
        return text

