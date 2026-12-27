# -*- coding: utf-8 -*-
"""What the phone shows of a run, and when it asks for approval.

Run: python tests/test_gateway_show.py
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests._gateway_phone import DONE, Engine, Phone  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


def call(name, **extra):
    return {"type": "tool_call", "name": name, "extra": extra}


def asks(no, tool="edit_file", **more):
    return {"type": "needs approval", "tool": tool, "preview": f"{tool} {no}", "decision_id": f"d{no}", **more}


def say(text):
    return {"type": "token", "content": text}


def cards(p):
    return [m for m in p.tg.sent if "Approval needed" in m["text"]]


async def approvals():
    ask = {"telegram_approval_mode": "ask", "duo_action_approval_enabled": False}

    eng = Engine(["start", asks(1), asks(2), asks(3), DONE])
    eng.conf = dict(ask)
    p = Phone(eng)
    await p.text("build")
    await p.text("1")
    check("ask: every call gets a card", len(cards(p)) == 2, str(eng.decisions))
    await p.text("/gate off")
    await p.idle()
    check("/gate off during the run: the waiting call goes ahead, the next one does not ask",
          len(cards(p)) == 2 and eng.decisions == [("d1", "1"), ("d2", "1"), ("d3", "1")],
          f"{len(cards(p))} {eng.decisions}")

    eng = Engine(["start", asks(1), asks(2), DONE])
    eng.conf = dict(ask)
    p = Phone(eng)
    await p.text("build")
    await p.tap(p.tg.button("gate:"))
    await p.idle()
    check("the card's own button does the same",
          len(cards(p)) == 1 and eng.decisions == [("d1", "1"), ("d2", "1")], str(eng.decisions))

    eng = Engine(["start", asks(1), asks(2), asks(3), DONE])
    eng.conf = dict(ask)
    p = Phone(eng, cfg={"force_approval_gate": False})
    await p.text("build")
    eng.conf["telegram_approval_mode"] = "off"
    await p.text("1")
    check("the switch in the browser works during the run too",
          len(cards(p)) == 1 and eng.decisions == [("d1", "1"), ("d2", "1"), ("d3", "1")], str(eng.decisions))
    await p.idle()

    eng = Engine(["start", asks(1), DONE])
    eng.conf = {"telegram_approval_mode": "off", "duo_action_approval_enabled": True}
    p = Phone(eng, cfg={"force_approval_gate": False})
    await p.text("build")
    check("phone off, engine-wide gate on: it still asks", len(cards(p)) == 1 and not eng.decisions)
    await p.text("3")
    await p.idle()

    for conf, cfg, name in (({"telegram_approval_mode": "deny"}, {}, "deny mode"),
                            ({"telegram_approval_mode": "off"}, {"force_approval_gate": True}, "the safety floor")):
        eng = Engine(["start", asks(1), DONE])
        eng.conf = conf
        p = Phone(eng, cfg=cfg)
        await p.text("build")
        await p.idle()
        check(f"{name} denies without a card", not cards(p) and eng.decisions == [("d1", "3")], str(eng.decisions))

    eng = Engine(["start", asks(1, tool="ask_user", kind="ask", question="Which colour?"), DONE])
    eng.conf = {"telegram_approval_mode": "off"}
    p = Phone(eng, cfg={"force_approval_gate": False})
    await p.text("build")
    check("a question of the agent is never answered for the owner",
          p.tg.saw("Which colour?") and not eng.decisions)
    await p.text("blue")
    await p.idle()
    check("the owner's answer goes to the agent", eng.decisions == [("d1", "blue")], str(eng.decisions))

    plan = 'Plan ready. Answer "go" to start.\n\n1. a.py\n   touch: main'
    eng = Engine(["start", *(asks(n, tool="plan_review", kind="ask", question=plan) for n in (1, 2)), DONE])
    eng.conf = {"telegram_approval_mode": "off"}
    p = Phone(eng, cfg={"force_approval_gate": False})
    await p.text("build")
    texts = [b["text"] for m in p.tg.sent if m.get("markup") for row in m["markup"]["inline_keyboard"] for b in row]
    check("the plan comes with a start button and nothing that lets the agent decide",
          p.tg.saw("touch: main") and any("Start" in t for t in texts) and not any("Decide" in t or "Skip" in t for t in texts),
          str(texts))
    await p.text("leave b.py alone")
    await p.tap(p.tg.button("ask:"))
    await p.idle()
    check("text corrects the plan, the button starts the coder",
          eng.decisions == [("d1", "leave b.py alone"), ("d2", "yes")], str(eng.decisions))

    eng = Engine(["start", asks(1, tool="plan_review", kind="ask", question="Plan ready.\n\n" + "1. a.py\n" * 900), DONE])
    p = Phone(eng)
    await p.text("build")
    check("a plan too long for the phone says so", p.tg.saw("The plan is longer") and max(len(m["text"]) for m in p.tg.sent) < 4096)
    await p.text("ok")
    await p.idle()

    for tool, label in (("write_file", "this file"), ("run_bash", "exact call")):
        eng = Engine(["start", asks(1, tool=tool), DONE])
        eng.conf = dict(ask)
        p = Phone(eng)
        await p.text("build")
        texts = [b["text"] for row in cards(p)[0]["markup"]["inline_keyboard"] for b in row]
        check(f"{tool}: the button says what it remembers", any(label in t for t in texts), str(texts))
        await p.text("3")
        await p.idle()


async def what_the_phone_shows():
    script = ["start",
              {"type": "thinking_token", "content": "hmm, secret plan"},
              say("I fix the login first."),
              call("read_file", path="src/app.py", range="L1–40"),
              call("run_bash", cmd="pytest -q\nsecond line"),
              {"type": "tool_result", "name": "run_bash", "ok": False,
               "text": "[TOOL_ERROR:EXEC] no such <file>\n[TOOL_ERROR_META] {}"},
              {"type": "thinking_token", "content": "more thoughts"},
              say("Login works now."),
              DONE]
    p = Phone(Engine(list(script)))
    await p.text("go")
    await p.idle()
    screen = p.tg.screen()
    said = next((i for i, t in enumerate(screen) if t == "💬 I fix the login first."), -1)
    steps = next((i for i, t in enumerate(screen) if "pytest -q" in t), -1)
    check("what the agent says arrives before its next step", 0 <= said < steps, str(screen))
    check("steps share one message, with the failure and nothing that breaks the formatting",
          screen[steps] == ("📖 Read <code>src/app.py</code> L1–40\n⚡ Run <code>pytest -q</code>"
                            "\n    ✗ no such &lt;file&gt;"), screen[steps])
    check("the end brings only the rest of the answer", screen[-1] == "Login works now.", screen[-1])
    check("the chat in HiveMind keeps all of it",
          p.said()[-1][1] == "I fix the login first.\n\nLogin works now.", str(p.said()[-1]))
    check("private thinking stays private", "secret plan" not in str(screen) and "💭" not in str(screen))

    p = Phone(Engine(list(script)))
    await p.text("/verbose")
    await p.text("go")
    await p.idle()
    check("/verbose shows it, folded and called Thinking",
          any(t.startswith("💭 <b>Thinking</b>\n<blockquote expandable>hmm, secret plan") for t in p.tg.screen()))

    eng = Engine(list(script))
    eng.conf["telegram_progress_msgs"] = False
    p = Phone(eng)
    await p.text("go")
    await p.idle()
    check("with progress off the result is complete",
          "I fix the login first." in p.tg.sent[-1]["text"] and "Login works now." in p.tg.sent[-1]["text"]
          and "pytest" not in str(p.tg.screen()), str(p.tg.screen()))

    p = Phone(Engine(["start", say("All done."), call("write_file", path="a.txt"), DONE]))
    await p.text("go")
    await p.idle()
    check("an answer before the last step is not called empty", p.tg.sent[-1]["text"] == "✅ Done.",
          p.tg.sent[-1]["text"])

    import json
    eng = Engine()
    eng.conf["telegram_mirror_enabled"] = True
    p = Phone(eng)
    events = [ev for ev in script if isinstance(ev, dict)]
    eng.journal_body = {"active": True, "run_id": "pc", "ts": time.time(), "n": 0, "frames": []}
    await p.gw.bridge.mirror_tick()
    for i, ev in enumerate(events, 1):
        eng.journal_body = {"active": True, "run_id": "pc", "ts": time.time(), "n": i, "base": i - 1,
                            "frames": ["data: " + json.dumps(ev)]}
        await p.gw.bridge.mirror_tick()
    mirrored = p.tg.screen()
    check("a browser run looks the same on the phone",
          all(t in mirrored for t in (screen[said], screen[steps]))
          and mirrored[-1].startswith("Login works now.") and "I fix" not in mirrored[-1], str(mirrored))


async def main():
    for part in (approvals, what_the_phone_shows):
        await asyncio.wait_for(part(), 60)

asyncio.run(main())
sys.exit(h.finish("gateway_show"))
