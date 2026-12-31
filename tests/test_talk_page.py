# -*- coding: utf-8 -*-
"""The spoken conversation in the browser: the real page and the real route in
front of a small speech engine, with the test microphone of Chromium.

Run: python tests/test_talk_page.py
Exit 0 = all pass (or skip without Playwright/Chromium), exit 1 = failure.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests._harness import Harness

TMP = Path(tempfile.mkdtemp(prefix="hm_talk_page_"))
os.environ["HIVEMIND_SESSIONS_DIR"] = str(TMP / "sessions")
os.environ["HIVEMIND_MODELS_DIR"] = str(TMP / "models")  # never a real model
MODEL = "talker:1b"

import settings as settings_module

settings_module.SETTINGS_FILE = TMP / "settings.json"
settings_module.SETTINGS_FILE.write_text(json.dumps({
    "mode": "simple", "ui_quickstart_done": True, "duplex_enabled": True, "chat_autosave_enabled": True,
    "direct_tools_tier": "full"}), encoding="utf-8")

import uvicorn

import server
from backend import llama_client, llama_models
from context.chat import init_chat_context
from core import state
from infra import run_control
from model_configs import models_registry
from tests._talk_engine import TalkEngine

h = Harness()
check = h.check
models_registry.USER_DIR = TMP / "profiles"
state.REGISTRY_FILE = TMP / "models.json"
SECOND = base64.b64encode(b"\x10\x10" * 2400).decode()  # 0.1 s of sound at 24 kHz


def use(engine: TalkEngine) -> None:
    models_registry.save_user_profile(MODEL, {
        "model": MODEL, "external_port": engine.port, "num_ctx": 32768,
        "capabilities": {"tool_call": True, "realtime": True}})
    llama_models.invalidate_caches()  # as "Check files" does


def saved() -> list[tuple[str, str]]:
    try:
        chats = [json.loads(f.read_text("utf-8")) for f in (TMP / "sessions").glob("*.json")]
    except (OSError, ValueError):  # being replaced right now: ask again
        return []
    return [(m["role"], m["content"]) for c in chats for m in c.get("messages", [])]


@contextlib.contextmanager
def slow_load():
    async def load(*_args, **_kwargs):
        await asyncio.sleep(30)
    with mock.patch.object(llama_client.manager, "ensure_loaded", load):
        yield


def soon(what, seconds: float = 5.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if what():
            return True
        time.sleep(0.02)
    return False


def server_free() -> bool:
    """Not get_top_run_lock(): called from here it makes a new lock, which is free."""
    return not run_control._top_run_lock.locked()


def start_talk(page) -> None:
    soon(server_free)  # it still closes the talk before
    page.click("#mic-btn")
    page.wait_for_function("S.talk && S.talk.ready")


def answer(engine: TalkEngine, item: str, text: str, tenths: int) -> None:
    engine.send(type="response.created", response={"id": "r" + item, "status": "in_progress"})
    engine.send(type="response.output_text.delta", response_id="r" + item, item_id=item, delta=text)
    for _ in range(tenths):
        engine.send(type="response.output_audio.delta", response_id="r" + item, item_id=item, delta=SECOND)


def free_hands(page, engine: TalkEngine) -> None:
    def hint() -> str:
        return page.get_attribute("#input", "placeholder") or ""

    def wait_hint(word: str) -> bool:
        return soon(lambda: (page.wait_for_timeout(10), word in hint())[1])

    check("with one engine nothing has to be chosen", soon(lambda: "Ready" in page.text_content("#duplex-status"))
          and settings_module.load_settings()["duplex_model"] == MODEL, page.text_content("#duplex-status"))
    check("the button is there without speech to text", page.locator("#mic-btn").is_visible()
          and page.evaluate("_micMode()") == "talk")
    page.click("#mic-btn")
    page.click("#mic-btn")
    check("one click starts it, a second one while it loads changes nothing", wait_hint("Listening"), hint())
    n = len(engine.sound)
    page.wait_for_timeout(1000)
    pieces = [base64.b64decode(p) for p in engine.sound[n:]]
    check("the microphone streams in pieces of 20 ms",
          35 <= len(pieces) <= 65 and {len(p) for p in pieces} == {640}, f"{len(pieces)} pieces")
    check("and is not silent", any(any(p) for p in pieces))

    engine.send(type="input_audio_buffer.speech_started")
    check("it shows that it hears", wait_hint("Hearing"))
    engine.send(type="input_audio_buffer.speech_stopped", item_id="u1", silence_ms=400)
    engine.send(type="conversation.item.input_audio_transcription.completed", item_id="u1", transcript="Tell me")
    engine.send(type="conversation.item.input_audio_transcription.completed", item_id="u1",
                transcript="Tell me a story")
    answer(engine, "a1", "Once upon a time there was a fox.", 30)
    check("the voice starts", wait_hint("Speaking"))
    check("the microphone stays open meanwhile", soon(
        lambda n=len(engine.sound): (page.wait_for_timeout(10), len(engine.sound) > n + 5)[1]))
    page.wait_for_timeout(500)
    engine.send(type="input_audio_buffer.speech_started")
    cut = engine.next()
    check("talking into it silences it", page.evaluate("S.talk.sources.length") == 0)
    check("the engine learns how much was heard",
          cut["type"] == "conversation.item.truncate" and cut["item_id"] == "a1"
          and 300 < cut["audio_end_ms"] < 2500, str(cut))
    engine.send(type="response.output_audio.delta", item_id="a1", delta=SECOND)
    engine.send(type="conversation.item.truncated", item_id="a1", text="Once upon a\u2026 [interrupted]")
    engine.send(type="response.done", response={"id": "ra1", "status": "cancelled"})
    page.wait_for_timeout(200)
    check("late pieces of it stay silent", page.evaluate("S.talk.sources.length") == 0)
    check("question and answer are in the chat", page.locator("#chat .bubble").all_inner_texts() == ["Tell me a story"]
          and page.locator("#chat .abody").all_inner_texts() == ["Once upon a\u2026 [interrupted]"],
          str(page.locator("#chat .abody").all_inner_texts()))
    check("and saved as text", soon(lambda: saved() == [
        ("user", "Tell me a story"), ("assistant", "Once upon a\u2026 [interrupted]")]), str(saved()))

    engine.send(type="input_audio_buffer.speech_stopped", item_id="u2", silence_ms=400)
    engine.send(type="conversation.item.input_audio_transcription.completed", item_id="u2", transcript="What time is it?")
    answer(engine, "a2", "Let me look.", 1)
    engine.send(type="response.function_call_arguments.done", response_id="ra2", item_id="f1", call_id="c1",
                name="get_datetime", arguments="{}")
    page.wait_for_function("document.querySelector('.tool-call-chip') && !S.talk.tools.length")
    engine.send(type="response.done", response={"id": "ra2", "status": "completed"})  # the tool was faster than the voice
    check("the tool ran and the engine may go on",
          [engine.next()["type"], engine.next()["type"]] == ["conversation.item.create", "response.create"])
    answer(engine, "a3", "It is noon.", 1)
    engine.send(type="response.done", response={"id": "ra3", "status": "completed"})
    check("afterwards it listens again", wait_hint("Listening"), hint())
    last = page.locator("#chat .abody").last
    check("the tool is shown inside that answer", last.locator(".tool-call-chip").count() == 1
          and "Let me look." in last.inner_text() and "It is noon." in last.inner_text(), last.inner_text())
    check("the saved text has no tool chrome", soon(
        lambda: saved()[-1:] == [("assistant", "Let me look.\nIt is noon.")]), str(saved()))

    engine.send(type="input_audio_buffer.speech_stopped", item_id="u3", silence_ms=400)
    answer(engine, "a4", "Wrong", 0)
    page.wait_for_timeout(100)
    engine.send(type="conversation.item.deleted", item_id="a4")
    engine.send(type="conversation.item.input_audio_transcription.completed", item_id="u3", transcript="Thanks a lot")
    page.wait_for_timeout(200)
    check("an answer that is taken back leaves nothing",
          page.locator("#chat .abody").count() == 2 and page.locator("#chat .bubble").last.inner_text() == "Thanks a lot")

    engine.send(type="response.function_call_arguments.done", response_id="r9", item_id="f9", call_id="c9",
                name="run_bash", arguments='{"command": "rm -rf keep"}')
    page.wait_for_selector("#ask-user-card")
    engine.send(type="response.done", response={"id": "r9", "status": "completed"})  # here the voice was
    engine.send(type="input_audio_buffer.speech_stopped", item_id="u4", silence_ms=400)
    engine.send(type="conversation.item.input_audio_transcription.completed", item_id="u4", transcript="Two plus two?")
    answer(engine, "a5", "Four.", 0)
    engine.send(type="response.done", response={"id": "ra5", "status": "completed"})
    check("a question while a tool waits gets a whole answer", soon(
        lambda: (page.wait_for_timeout(10), page.evaluate("!S.curAgent && S.talk.state === 'listen'"))[1]))
    page.click("#ask-user-card >> text=Decline")
    declined = [engine.next(), engine.next()]
    check("a risky command is decided on the page", "DECLINED" in str(declined[0]).upper()
          and declined[1]["type"] == "response.create", str(declined))
    answer(engine, "a6", "Then not.", 0)
    engine.send(type="response.done", response={"id": "ra6", "status": "completed"})
    page.wait_for_timeout(200)
    last = [e.inner_text() for e in page.locator("#chat .abody").all()][-2:]
    check("what the tool leads to is an answer of its own", last == ["Four.", "Then not."], str(last))

    engine.send(type="input_audio_buffer.speech_stopped", item_id="u5", silence_ms=400)
    engine.send(type="conversation.item.input_audio_transcription.completed", item_id="u5", transcript="Write the code")
    answer(engine, "a7", "Here it is.", 0)
    engine.send(type="response.function_call_arguments.done", response_id="ra7", item_id="f7", call_id="c7",
                name="show_text", arguments=json.dumps({"text": "```python\nprint('<b>')\n```"}))
    engine.send(type="response.done", response={"id": "ra7", "status": "completed"})
    result = [engine.next()["type"], engine.next()["type"]]
    answer(engine, "a8", "Anything else?", 0)
    engine.send(type="response.done", response={"id": "ra8", "status": "completed"})
    page.wait_for_timeout(200)
    last = page.locator("#chat .abody").last
    check("code is shown as code, inside what the voice says", result == ["conversation.item.create", "response.create"]
          and last.locator("pre").all_inner_texts() == ["print('<b>')"] and last.locator(".tool-call-chip").count() == 0
          and last.inner_text().index("Here it is.") < last.inner_text().index("print(") < last.inner_text().index("Anything else?"),
          repr(last.inner_text()))
    check("and saved, so that the next question knows it", soon(lambda: any("print('<b>')" in t for _, t in saved()[-1:])), str(saved()[-1:]))

    page.wait_for_function("!S.agentPaused")
    page.fill("#input", "And typed?")
    page.press("#input", "Enter")
    sent = [engine.next() for _ in range(3)]
    check("typed text goes into the conversation",
          [m["type"] for m in sent] == ["response.cancel", "conversation.item.create", "response.create"]
          and sent[1]["item"]["content"][0]["text"] == "And typed?", str(sent))
    page.click("#mic-btn")
    check("the next click ends it", engine.gone.wait(5) and page.evaluate("!S.talk && !S.streaming")
          and hint() == "Message...", hint())
    check("everything said is saved", soon(
        lambda: [t for r, t in saved() if r == "user"] == ["Tell me a story", "What time is it?", "Thanks a lot",
                                                           "Two plus two?", "Write the code", "And typed?"]), str(saved()))


def held_button(page, engine: TalkEngine) -> None:
    page.evaluate("newChat()")
    start_talk(page)
    page.wait_for_timeout(200)
    check("without a pause finder nothing is sent on its own", not engine.sound)
    box = page.locator("#mic-btn").bounding_box()

    def hold() -> None:
        page.mouse.move(box["x"] + 10, box["y"] + 10)
        page.mouse.down()
        page.wait_for_timeout(500)
        page.mouse.up()

    hold()
    kinds = [engine.next()["type"] for _ in range(4)]
    check("holding the button sends, letting go asks", len(engine.sound) > 10
          and kinds == ["response.cancel", "input_audio_buffer.clear", "input_audio_buffer.commit",
                        "response.create"], str(kinds))
    check("the recording is in the chat without a transcript",
          "Audio clip" in page.locator("#chat .bubble").last.inner_text())
    answer(engine, "b1", "Hello.", 1)
    engine.send(type="response.done", response={"id": "rb1", "status": "completed"})
    page.wait_for_timeout(300)
    check("the talk is still on", page.evaluate("!!S.talk"))
    hold()
    answer(engine, "b2", "Hello again.", 1)
    engine.send(type="conversation.item.input_audio_transcription.completed", item_id="u2", transcript="And now?")
    engine.send(type="response.done", response={"id": "rb2", "status": "completed"})
    page.wait_for_timeout(300)
    lines = page.evaluate("[...document.querySelectorAll('#chat .bubble, #chat .coder-md-text')].map(e => e.textContent)")
    check("every round has its own question, a late transcript finds it",
          lines == ["\U0001f3a4 Audio clip", "Hello.", "And now?", "Hello again."], str(lines))
    for n in "34":
        engine.send(type="conversation.item.input_audio_transcription.completed", transcript="Unnamed " + n)
    page.wait_for_timeout(200)
    check("an engine that names nothing keeps every question", [e.inner_text() for e in page.locator("#chat .bubble").all()][-2:]
          == ["Unnamed 3", "Unnamed 4"])
    page.click("#mic-btn")
    check("a short tap ends it", engine.gone.wait(5) and page.evaluate("!S.talk"))


def while_it_loads(page) -> None:
    page.evaluate("newChat()")
    soon(server_free)
    with slow_load():
        for how, stop in (("Esc", lambda: page.keyboard.press("Escape")), ("Stop", lambda: page.click("#stop-btn"))):
            page.click("#mic-btn")
            page.wait_for_function("(document.getElementById('status-el') || {}).textContent?.includes('Loading the model\u2026 1 s')")
            check(f"it counts the seconds and is not on yet ({how})", not page.evaluate(
                "document.getElementById('mic-btn').classList.contains('rec')"))
            stop()
            check(f"{how} cancels the loading", page.evaluate("!S.talk && !S.streaming"))
            check("and the server is free again", soon(server_free))


def the_card(page, engine: TalkEngine) -> None:
    def status() -> str:
        return page.text_content("#duplex-status") or ""

    page.click(".tab:has-text('Configs')")
    page.click("#voice-card summary")
    page.click("#duplex-setup summary")
    page.fill("#duplex-name", "second")
    page.fill("#duplex-port", str(engine.port))
    page.click("#duplex-setup button:text-is('Add')")
    chosen = "document.getElementById('duplex-model-sel').value"
    check("an engine added by its port is chosen", soon(lambda: page.evaluate(chosen) == "second:custom" and "Ready" in status()), status())
    check("it says that typing uses another model", f"goes to {MODEL}" in status(), status())
    page.click("#duplex-setup button:text-is('Add')")
    check("a missing name is said", soon(lambda: "must not be empty" in page.inner_text("#duplex-note")), page.inner_text("#duplex-note"))
    (models_registry.USER_DIR / "typo.json").write_text('{"server_bin": "C:\\x"}', encoding="utf-8")
    page.click("button:text-is('Check files')")
    check("so is a file with a mistake", soon(lambda: "typo.json is not valid JSON" in page.inner_text("#duplex-note")),
          page.inner_text("#duplex-note"))
    (models_registry.USER_DIR / "typo.json").unlink()
    page.once("dialog", lambda d: d.accept())
    page.click("#duplex-remove-btn")
    check("removing it goes back to the other one", soon(lambda: page.evaluate(chosen) == MODEL and "Ready" in status()), status())
    check("its file is gone", not (models_registry.USER_DIR / "second_custom.json").exists())
    page.route("**/talk/status", lambda r: r.fulfill(status=503, json={"error": "No module named 'websockets'."}))
    page.evaluate("duplexRefresh()")
    check("a missing package is named", soon(lambda: "'websockets'" in status()), status())
    page.unroute("**/talk/status")
    page.click("#voice-card label:has(#duplex-enabled-toggle)")
    check("the switch hides the button", soon(lambda: not page.locator("#mic-btn").is_visible()
                                              and settings_module.load_settings()["duplex_enabled"] is False))
    page.click("#voice-card label:has(#duplex-enabled-toggle)")
    check("and brings it back", soon(lambda: page.locator("#mic-btn").is_visible()))


def other_ways(page, engine: TalkEngine) -> None:
    modes = page.evaluate("""() => ['auto', 'simple', 'code_duo', 'pipeline'].map(m => { S.mode = m; return _micMode(); })""")
    check("other modes keep the dictation", modes == ["dictate", "talk", "dictate", "dictate"], str(modes))
    page.evaluate("S.mode = 'simple'")
    page.click("#mic-btn", button="right")
    check("without speech to text there is nothing to swap", page.evaluate("_micMode()") == "talk")
    page.evaluate("S.sttEnabled = true")
    page.click("#mic-btn", button="right")
    check("a right click swaps it for dictation", page.evaluate("_micMode()") == "dictate")
    page.click("#mic-btn", button="right")
    check("and back", page.evaluate("_micMode()") == "talk")
    page.evaluate("S.sttDirectAudio = true; _syncMicBtn()")
    says = []
    for _ in range(2):
        says.append(page.get_attribute("#mic-btn", "title").split("right-click to ")[1])
        page.click("#mic-btn", button="right")
        says.append(page.inner_text("#status-el").split("Microphone: ")[-1].strip())
    check("with direct audio the texts say what a right click does", says == [
        "send a recording instead", "send a recording to the model", "talk with the model", "talk with the model"], str(says))
    page.evaluate("S.duplexEnabled = false")
    check("without Duplex the model gets the clip as before", page.evaluate("_micMode()") == "clip")
    page.evaluate("S.sttDirectAudio = false")
    check("or the dictation", page.evaluate("_micMode()") == "dictate")
    page.evaluate("S.sttEnabled = false; _syncMicBtn()")
    check("and no button without speech to text", not page.locator("#mic-btn").is_visible())
    page.evaluate("S.duplexEnabled = true; _syncMicBtn()")

    start_talk(page)
    page.evaluate("setMode('code_duo')")
    page.wait_for_timeout(300)
    page.click("#mic-btn")
    check("a talk can be ended after the mode was switched", soon(lambda: page.evaluate("!S.talk")))
    check("then the button follows the new mode", not page.locator("#mic-btn").is_visible())
    page.evaluate("setMode('simple')")
    page.evaluate("newChat()")
    start_talk(page)
    engine.send(type="conversation.item.input_audio_transcription.completed", item_id="d1", transcript="Delete me")
    answer(engine, "d1a", "Gone soon.", 1)
    engine.send(type="response.done", response={"id": "rd1a", "status": "completed"})
    check("a talk is saved while it runs", soon(lambda: ("user", "Delete me") in saved()), str(saved()[-3:]))
    page.once("dialog", lambda d: d.accept())
    page.evaluate("deleteChat(S.currentChatId)")
    page.wait_for_timeout(1500)
    check("deleting its chat ends the talk and the chat stays deleted",
          page.evaluate("!S.talk && !S.currentChatId") and ("user", "Delete me") not in saved(), str(saved()[-3:]))
    start_talk(page)
    engine.conn.close()
    page.wait_for_function("!S.talk")
    check("the engine is gone: the page says so and is free",
          "engine" in page.locator("#status-el").inner_text() and page.evaluate("!S.streaming"))


def main() -> int:
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError:
        print("SKIP: playwright is not installed")
        return 0
    server.app.router.on_startup.clear()  # no model, tray or gateway in a test
    server.app.router.on_shutdown.clear()
    init_chat_context(TMP / "sessions")
    state._registry["direct"] = MODEL
    web = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=0, log_level="error"))
    threading.Thread(target=web.run, daemon=True).start()
    soon(lambda: web.started, 20)
    port = web.servers[0].sockets[0].getsockname()[1]
    engine, plain = TalkEngine(), TalkEngine(listens=False)
    use(engine)
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(args=[
                "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
        except PlaywrightError as exc:
            print(f"SKIP: Chromium does not start: {exc}")
            return 0
        page = browser.new_page()
        page.set_default_timeout(8000)
        broken: list[str] = []
        page.on("pageerror", lambda e: broken.append(str(e)))
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_function("S.modelProfiles && S.modelProfiles['%s'] && talkCapable()" % MODEL, timeout=15000)
        free_hands(page, engine)
        use(plain)
        held_button(page, plain)
        use(engine)
        while_it_loads(page)
        the_card(page, engine)
        other_ways(page, engine)
        check("no script error", not broken, str(broken))
        browser.close()
    web.should_exit = True
    return h.finish("talk_page")


if __name__ == "__main__":
    sys.exit(main())
