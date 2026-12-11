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
from hivemind_gateway.bridge_followup import CONTINUE_PROMPT  # noqa: E402
from tests._gateway_phone import DONE, OWNER, Engine, Phone  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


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


async def main():
    for part in (during_a_run, the_chat_stays, answering_a_pc_run, after_a_stopped_run, effort_buttons,
                 without_a_network, the_closing_answer):
        await asyncio.wait_for(part(), 60)

asyncio.run(main())
sys.exit(h.finish("gateway_followup"))
