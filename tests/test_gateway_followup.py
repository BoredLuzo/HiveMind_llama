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
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hivemind_gateway import bridge_voice  # noqa: E402
from hivemind_gateway import main as gw_main  # noqa: E402
from hivemind_gateway.bridge_followup import CONTINUE_PROMPT  # noqa: E402
from tests._gateway_phone import DONE, OWNER, Engine, Phone  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


async def an_album():
    p = Phone(Engine())
    for photo in (("one", "Compare these"), ("two",), ("three",)):  # Telegram sends each photo of an album on its own
        await p.photo(*photo, album="g1")
    await p.idle()
    runs = [(r["q"], len(r["images"])) for r in p.engine.runs]
    check("an album is one run with all its photos and its caption", runs == [("Compare these", 3)], str(runs))
    pictures = p.engine.runs[0]["images"]
    check("the photos keep their order", len({*pictures}) == 3 and "b25l" in pictures[0] and "dGhyZWU" in pictures[-1], str(pictures))

    p = Phone(Engine())
    await p.photo("empty", album="g2")
    await p.photo("two", album="g2")
    await p.photo("alone")
    await p.idle()
    runs = sorted((r["q"], len(r["images"])) for r in p.engine.runs)
    check("a photo that cannot be read is named, the others are asked about; a photo outside the album is its own run",
          p.tg.saw("arrived empty") and runs == [("Describe this image.", 1)] * 2, str(runs))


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


async def answering_a_pc_run():
    async def pc_run(p, eng, **kw):
        eng.journal_body = {"active": True, "run_id": "pc-run", "chat_id": "pc1", "ts": time.time(), "n": 1}
        await p.gw.bridge.mirror_tick()
        for text in kw.get("during", []):
            await p.text(text)
        eng.journal_body = {**eng.journal_body, "done": True, "n": 3, "frames": [
            'data: {"type": "token", "content": "All green."}',
            'data: {"type": "done", "stop_reason": "completed"}']}
        await p.gw.bridge.mirror_tick()
        eng.journal_body = {"active": False}

    def phone(**state):
        eng = Engine()
        eng.conf["telegram_mirror_enabled"] = True
        eng.chats["pc1"] = {"title": "Big refactor", "messages": [], "age": 30}
        return eng, Phone(eng, **state)

    eng, p = phone()
    await pc_run(p, eng)
    check("the phone says where the next message goes", p.tg.saw("continues this PC chat"))
    await p.text("now the tests")
    await p.idle()
    check("an answer to a PC run continues that PC chat", eng.runs[-1]["chat"] == "pc1", str(eng.runs))

    eng, p = phone(pinned_chat={"hive_chat_id": "tg", "title": "[TG] phone"})
    await pc_run(p, eng)
    await p.text("hello")
    await p.idle()
    check("a pinned chat stays", eng.runs[-1]["chat"] == "tg", str(eng.runs))

    eng, p = phone(tg_chat={"hive_chat_id": "tg", "new_chat_ts": time.time()})
    await pc_run(p, eng)
    await p.text("something else")
    await p.idle()
    check("/new sent during the PC run wins", eng.runs[-1]["chat"] == "tg", str(eng.runs))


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


async def settings_card():
    eng = Engine()
    eng.conf = {"mode": "code_duo", "duo_agentic_mode": True, "duo_planner_enabled": True,
                "duo_planner_model": "plan-x", "duo_planner_use_coder_ctx": False, "duo_planner_ctx_target": 35000,
                "agents": {"duo_coder": {"model": "code-x"}, "direct": {"model": "chat-x"}},
                "duo_coder_ctx_agentic": 70000, "ctx_overrides": {"roles": {"direct": 31744}}}
    p = Phone(eng)

    async def run_with() -> dict:
        await p.text("go")
        await p.idle()
        return eng.runs[-1]["overrides"]

    def card() -> str:
        return next(e["text"] for e in reversed(p.tg.edits) if e["text"].startswith("⚙️"))

    await p.text("/setup")
    text = p.tg.sent[-1]["text"]
    check("/setup shows what a run uses now", all(line in text for line in (
        "Chat: chat-x · 31k context", "Coder: code-x · 70k context", "Planner: on · plan-x · 35k context",
        "Web search: off")), repr(text))
    await p.tap("run:planner:off")
    check("a tap switches the planner off in the same message", "Planner: off 📱" in card() and len(p.tg.sent) == 1)
    ov = await run_with()
    note = next(m["text"] for m in p.tg.sent if m["text"].startswith("ℹ️ Run"))
    check("the run has no planner and its start note names none",
          ov.get("duo_planner") is False and "planner" not in note, f"{ov} {note!r}")

    await p.tap("run:setup:planner")
    check("the models open in the same message", "2. m-b" in str(p.tg.edits[-1]["markup"]))
    await p.tap("run:planner:m-b")
    ov = await run_with()
    check("picking a planner model switches the planner on",
          "Planner: on · m-b" in card() and (ov.get("duo_planner"), ov.get("duo_planner_model")) == (True, "m-b"), str(ov))

    await p.tap("run:setup:ctx_planner")
    await p.text("32k")
    ov = await run_with()
    check("the planner has its own context, typed as a number", (
        ov.get("duo_planner_ctx_target"), ov.get("duo_planner_use_coder_ctx"), ov.get("duo_coder_ctx_agentic"))
        == (32768, False, None) and len(eng.runs) == 3, str(ov))
    await p.tap("run:ctx:coder 65536")
    ov = await run_with()
    check("the context also counts for the chat", ov.get("direct_ctx_target") == ov.get("duo_coder_ctx_agentic") == 65536
          and "Chat: chat-x · 64k context 📱" in card(), str(ov))

    eng.conf["pipeline_websearch_enabled"] = True  # another switch, only for pipeline runs
    await p.tap("run:setup:")
    check("the card names the web search of this mode", "Web search: off" in card())
    eng.searxng = False
    await p.tap("run:web:on")
    check("web search on without SearXNG says so", "does not answer" in p.tg.toasts[-1] and "Web search: on 📱" in card())
    eng.searxng = True
    check("web search from the phone reaches the run", (await run_with()).get("duo_websearch_enabled") is True)

    await p.tap("mode:chat")
    await p.tap("run:setup:")
    check("the card says what does not count in chat mode", "Mode: chat 📱" in card() and "chat model only" in card())
    await p.text("/planner off")
    check("a typed command answers with the card, too",
          p.tg.sent[-1]["text"].startswith("✅ Planner: off") and "Coder: code-x" in p.tg.sent[-1]["text"])
    await p.tap("run:setup:browser")
    left = {"duo_planner", "duo_planner_model", "direct_ctx_target", "duo_websearch_enabled"} & set(await run_with())
    check("everything as in the browser again", card().count("📱") == 1 and not left
          and "Planner: on · plan-x" in card(), f"{left} {card()!r}")


async def setup_edge_cases():
    from hivemind_gateway.hive_client import HiveUnreachable
    eng = Engine()
    eng.conf = {"mode": "code_duo", "duo_planner_enabled": True}
    p = Phone(eng)
    await p.text("/setup")
    await p.tap("mode:chat")
    await p.tap("run:setup:")
    await p.tap("run:planner:off")
    await p.text("/setup status")
    check("/setup with an extra word does not wipe overrides",
          p.gw.state.data.get("mode") == "simple" and p.gw.state.data["run_overrides"].get("planner_on") is False)
    await p.text("/ctx 256k")
    check("/ctx clamps above 128k so /setup matches the run",
          p.gw.state.data["run_overrides"].get("coder_ctx") == 131072
          and "128k context" in p.tg.sent[-1]["text"], p.tg.sent[-1]["text"])
    orig_ws_up = p.gw.hive.web_search_up

    async def _ws_offline():
        raise HiveUnreachable("offline")

    p.gw.hive.web_search_up = _ws_offline
    try:
        await p.tap("run:web:on")
        last_card = next(e["text"] for e in reversed(p.tg.edits) if e["text"].startswith("⚙️"))
        check("web on while HiveMind is unreachable saves and updates the card",
              p.gw.state.data["run_overrides"].get("web") is True and "Web search: on 📱" in last_card,
              (p.gw.state.data["run_overrides"], p.tg.toasts[-1]))
    finally:
        p.gw.hive.web_search_up = orig_ws_up


async def after_a_restart():
    """HiveMind loads its preset at every start, which may bring another mode."""
    eng = Engine()
    eng.conf = {"mode": "code_duo"}
    p = Phone(eng, mode="direct", mode_engine_seen="direct")
    await p.text("/setup")
    check("direct is called chat, as in /mode", "Mode: chat 📱" in p.tg.sent[-1]["text"], p.tg.sent[-1]["text"][:80])
    card = p.tg.sent[-1]
    await gw_main.announce_start(p.gw, skipped=False)
    note = p.tg.sent[-1]
    check("the phone hears that the gateway runs, with the settings card and its buttons",
          "gateway is running" in note["text"] and "Mode: chat 📱" in note["text"]
          and note["markup"] == card["markup"], str(note)[:300])
    await p.text("hi")
    await p.idle()
    check("the phone keeps its mode after a restart", eng.runs[-1]["mode"] == "direct", str(eng.runs[-1]))
    eng.conf["mode"] = "auto"
    await p.text("hi again")
    await p.idle()
    check("a mode picked in the browser later still takes over",
          p.gw.bridge.effective_phone_mode(eng.conf) == ("auto", "frontend")
          and eng.runs[-1]["mode"] == "", str(eng.runs[-1]))


async def without_a_network():
    bridge_voice.RETRY_AFTER_S = 0.05
    look = {"type": "tool_call", "name": "read_file", "extra": {"path": "a.py"}}
    eng = Engine(["start", "wait", {"type": "token", "content": "First I look."}, look,
                  {"type": "token", "content": "It is fixed."}, DONE])
    p = Phone(eng)
    await p.text("fix it")
    p.tg.down = True
    eng.go.set()
    for _ in range(100):  # the run ends, its approval poll needs a second
        if len(p.said()) > 1:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.2)
    check("the chat has the answer although the phone is unreachable",
          "It is fixed." in p.said()[-1][1], str(p.said()))
    p.tg.down = False
    await p.idle()
    check("the whole answer arrives once the network is back, the run was not cut short",
          [m["text"] for m in p.tg.sent if "It is fixed." in m["text"]][0].count("First I look.") == 1
          and sum("It is fixed." in m["text"] for m in p.tg.sent) == 1, str(p.tg.sent))

    eng = Engine()
    eng.conf["telegram_mirror_enabled"] = True
    eng.journal_body = {"active": True, "run_id": "pc-run", "ts": time.time(), "n": 1}
    p = Phone(eng)
    await p.gw.bridge.mirror_tick()
    eng.journal_body = {"active": False, "done": True, "run_id": "pc-run", "n": 3, "frames": [
        'data: {"type": "token", "content": "All green."}',
        'data: {"type": "done", "stop_reason": "completed"}']}
    p.tg.down = True
    tick = asyncio.create_task(p.gw.bridge.mirror_tick())
    await asyncio.sleep(0.2)
    p.tg.down = False
    await asyncio.wait_for(tick, 5)
    check("the result of a PC run waits for the network too", p.tg.saw("All green."), str(p.tg.sent))

    eng = Engine()
    p = Phone(eng)
    await p._update({"edited_message": {"message_id": 5, "date": int(time.time() - 3600), "text": "typo fixed",
                                        "from": {"id": OWNER}, "chat": {"id": OWNER, "type": "private"}}})
    check("editing an old message says nothing", not p.tg.sent, str(p.tg.sent))
    for text in ("are you there?", "hello?"):
        await p.text(text, sent_ago=3600)
    await p.idle()
    check("a message from while the PC slept starts nothing and the owner is told, once",
          not eng.runs and len(p.tg.sent) == 1 and "nothing" in p.tg.sent[0]["text"], str(p.tg.sent))


async def the_closing_answer():
    eng = Engine(["start", {"type": "token", "content": "The zoom level is kept now."},
                  {"type": "tool_call", "name": "task_complete", "extra": {}},
                  {"type": "token", "content": "The zoom level is kept now.", "closing": True}, DONE])
    p = Phone(eng)
    await p.text("fix the zoom")
    await p.idle()
    check("an answer written next to task_complete arrives and is kept once",
          sum(m["text"].count("zoom level is kept") for m in p.tg.sent) == 1
          and p.said()[-1] == ("a", "The zoom level is kept now."), f"{p.tg.sent} {p.said()}")


async def an_answer_that_broke_off():
    eng = Engine(["start", {"type": "token", "content": "The zoom "}, {"type": "token", "content": "lev"},
                  {"type": "tool_gen_reset", "reason": "lost", "tool": "", "text": "The zoom lev"},
                  {"type": "token", "content": "The zoom level is kept now."}, DONE])
    p = Phone(eng)
    await p.text("fix the zoom")
    await p.idle()
    check("the half of an answer that broke off is not sent with the whole one",
          p.said()[-1] == ("a", "The zoom level is kept now."), f"{p.tg.sent} {p.said()}")


async def an_answer_that_broke_off_after_a_card():
    """The card sent the text before it to the phone. What is asked again has fewer pieces than that."""
    half = ["I will ", "look at ", "the zoom ", "lev"]
    eng = Engine(["start", *({"type": "token", "content": t} for t in half),
                  {"type": "needs approval", "tool": "edit_file", "preview": "zoom.js", "decision_id": "d1"},
                  {"type": "tool_gen_reset", "reason": "lost", "tool": "", "text": "".join(half)},
                  {"type": "token", "content": "The zoom level is "}, {"type": "token", "content": "kept now."}, DONE])
    eng.conf = {"telegram_approval_mode": "ask", "duo_action_approval_enabled": False}
    p = Phone(eng)
    await p.text("fix the zoom")
    await p.text("1")
    await p.idle()
    check("after a card the answer that is asked again arrives whole",
          "The zoom level is kept now." in p.tg.sent[-1]["text"], str([m["text"][:80] for m in p.tg.sent]))


async def image_guards_and_album_leak():
    eng = Engine()
    p = Phone(eng)
    await p._update({"message": {"message_id": 700, "date": int(time.time()), "caption": "/status",
                                 "media_group_id": "cmd-alb-1",
                                 "photo": [{"file_id": "f-cmd", "file_unique_id": "u-cmd", "width": 10, "height": 10}],
                                 "from": {"id": OWNER}, "chat": {"id": OWNER, "type": "private"}}})
    check("album photo with command caption does not leak gw._albums",
          "cmd-alb-1" not in p.gw._albums, str(p.gw._albums))
    p.gw.bridge.own_approval_pending = lambda: True
    sent_before = len(p.tg.sent)
    from hivemind_gateway import auth as gw_auth
    upd = gw_auth.ParsedUpdate(
        update_id=701, kind="message", from_id=OWNER, chat_id=OWNER, chat_type="private",
        text="1", date=int(time.time()), is_forwarded=False, message_id=701, callback_id=None, images=("data:image/png;base64,AA==",))
    await p.gw.start_owner_run(upd)
    check("start_owner_run refuses image injection while approval is pending",
          not eng.runs and len(p.tg.sent) == sent_before + 1 and "image was not sent" in p.tg.sent[-1]["text"],
          str(p.tg.sent[sent_before:]))


async def main():
    await an_album()
    for part in (during_a_run, the_chat_stays, answering_a_pc_run, after_a_stopped_run, effort_buttons, settings_card,
                 setup_edge_cases, after_a_restart, without_a_network, the_closing_answer, an_answer_that_broke_off,
                 an_answer_that_broke_off_after_a_card, image_guards_and_album_leak):
        await asyncio.wait_for(part(), 60)

asyncio.run(main())
sys.exit(h.finish("gateway_followup"))
