# -*- coding: utf-8 -*-
"""The spoken conversation, server side: the real route of the app in front of a
small speech engine. Who may open it, what the engine gets, tools, the ways it ends.

Run: python tests/test_talk.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests._harness import Harness

TMP = Path(tempfile.mkdtemp(prefix="hm_talk_"))
os.environ["HIVEMIND_SESSIONS_DIR"] = str(TMP / "sessions")

import settings as settings_module

settings_module.SETTINGS_FILE = TMP / "settings.json"

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import server
from backend import llama_models, model_ready
from backend.llama_client import manager
from backend.llama_manager_utils import _needs_mmproj
from context.chat import init_chat_context
from core import state
from infra import run_control, security
from model_configs import models_registry
from tests._talk_engine import TalkEngine

h = Harness()
check = h.check
HOME = {"host": "127.0.0.1:8001", "origin": "http://127.0.0.1:8001"}
MODEL = "talker:1b"
client = TestClient(server.app, base_url="http://127.0.0.1:8001")
quiet = TestClient(server.app, base_url="http://127.0.0.1:8001", raise_server_exceptions=False)
models_registry.USER_DIR = TMP / "profiles"


def use(engine: TalkEngine) -> None:
    models_registry.save_user_profile(MODEL, {
        "model": MODEL, "external_port": engine.port, "num_ctx": 32768,
        "capabilities": {"tool_call": True, "realtime": True}})
    state.settings.update(duplex_enabled=True, duplex_model=MODEL)


def chat(chat_id: str, *messages: tuple[str, str]) -> None:
    folder = TMP / "sessions"
    folder.mkdir(exist_ok=True)
    (folder / f"2026-01-01_{chat_id}.json").write_text(json.dumps({
        "id": chat_id, "title": "t", "messages": [{"role": r, "content": c} for r, c in messages]}), encoding="utf-8")


@contextmanager
def open_talk(chat_id: str = "", **headers):
    with client.websocket_connect(f"/talk?chat_id={chat_id}", headers={**HOME, **headers}) as page:
        yield page
        page.close()
        time.sleep(0.3)  # like a browser that leaves: the server ends it, not the test client


def until(page, kind: str) -> tuple[dict, list[str]]:
    """The next message of this type, and the types that came before it."""
    before = []
    while (msg := page.receive_json())["type"] != kind:
        before.append(msg["type"])
    return msg, before


def refused(chat_id: str = "", **headers) -> bool:
    try:
        with open_talk(chat_id, **headers):
            return False
    except WebSocketDisconnect:
        return True


def idle() -> bool:
    end = time.time() + 5
    while time.time() < end:
        if not run_control.live_run_ids() and not run_control.get_active_top_run_id():
            return True
        time.sleep(0.02)
    return False


def call(engine: TalkEngine, response: str, call_id: str, name: str, **args) -> None:
    engine.send(type="response.function_call_arguments.done", response_id=response, item_id="i" + call_id,
                call_id=call_id, name=name, arguments=json.dumps(args))


def who_may_open_it() -> None:
    check("another website is refused", refused(origin="https://example.com"))
    check("a foreign host name is refused", refused(host="example.com", origin="http://example.com"))
    security.EXTERNAL_BIND["on"] = True
    check("from the network without a token: refused", refused())
    security.EXTERNAL_BIND["on"] = False
    check("a chat that is no chat is refused, it could be a file elsewhere",
          [refused(chat_id) for chat_id in ("", "abcd1234", "*", "/../../elsewhere")] == [False, False, True, True])


def what_the_engine_gets(engine: TalkEngine) -> None:
    chat("c1c1", ("user", "My cat is called Miso."), ("assistant", "A lovely name."))
    with open_talk("c1c1") as page:
        ready, _ = until(page, "talk.ready")
        check("the page learns rates and that the hands are free",
              (ready["in_rate"], ready["out_rate"], ready["hands_free"]) == (16000, 24000, True), str(ready))
        first = engine.sessions[0]
        check("the engine knows the end of the chat",
              "User: My cat is called Miso." in first["instructions"]
              and "You: A lovely name." in first["instructions"])
        check("and that it speaks", "spoken aloud" in first["instructions"])
        names = [t.get("name") for t in first["tools"]]
        check("the Direct tools, flat, without the card question",
              "get_datetime" in names and "ask_user" not in names, str(names))
        check("and a way to show what cannot be spoken, which it is told to use",
              "show_text" in names and "show_text" in first["instructions"].split("SPOKEN CONVERSATION")[1])
        check("instructions and tools come once",
              [set(s) & {"instructions", "tools"} for s in engine.sessions[1:]] == [set()])
        page.send_json({"type": "input_audio_buffer.append", "audio": "AAAA"})
        page.send_json({"type": "response.cancel"})
        check("the page's messages reach the engine",
              engine.next()["type"] == "response.cancel" and engine.sound == ["AAAA"])
        piece = {"type": "response.output_audio.delta", "item_id": "a1", "delta": "UklGRg=="}
        engine.send(**piece)
        check("sound reaches the page unchanged", page.receive_json() == piece)
        with open_talk() as second:
            check("only one run at a time", "still working" in until(second, "talk.error")[0]["message"])
        check("a run counts as live", run_control.live_run_ids() == [ready["run_id"]])
    check("leaving the page ends it", engine.gone.wait(5) and idle())
    check("and the next run may start", not run_control._top_run_lock.locked())
    # Re-tapping right after closing waits cleanly for the previous teardown instead of flashing "still working".
    with client.websocket_connect("/talk?chat_id=", headers=HOME) as first_p:
        until(first_p, "talk.ready")
        first_p.close()
        with open_talk() as reopen_p:
            reopen_msg = until(reopen_p, "talk.ready")[0]
            check("restarting immediately after close succeeds without still-working error",
                  reopen_msg.get("type") == "talk.ready")


def tools(engine: TalkEngine) -> None:
    state.settings["direct_tools_tier"] = "full"
    state.settings["direct_workspace_mode"] = "workspace"
    state.settings["workspace"] = str(TMP / "ws")
    (TMP / "ws").mkdir()
    (TMP / "ws" / "keep.txt").write_text("here", encoding="utf-8")
    with open_talk() as page:
        ready, _ = until(page, "talk.ready")
        call(engine, "r1", "c1", "get_datetime")
        call(engine, "r1", "c2", "read_file", path="keep.txt")
        ran = [until(page, "tool_call")[0]["name"], until(page, "tool_result")[0]["ok"],
               until(page, "tool_call")[0]["name"], until(page, "tool_result")[0]["ok"]]
        check("tools run while the answer still speaks", ran == ["get_datetime", True, "read_file", True], str(ran))
        check("the engine gets nothing before its answer is over", engine.got.empty())
        engine.send(type="response.done", response={"id": "r1", "status": "completed"})
        a, b, then = engine.next(), engine.next(), engine.next()
        check("then all results together", [a["item"]["call_id"], b["item"]["call_id"]] == ["c1", "c2"]
              and b["item"]["type"] == "function_call_output" and "here" in b["item"]["output"], str(b))
        check("and one request to go on", then["type"] == "response.create" and engine.next(0.3)["type"] == "(nothing)")

        call(engine, "r5", "c5", "show_text", text="```\nprint(1)\n```")
        call(engine, "r5", "c6", "show_text")
        check("code goes to the page as it is", until(page, "talk.show")[0]["text"] == "```\nprint(1)\n```")
        engine.send(type="response.done", response={"id": "r5", "status": "completed"})
        shown, empty = engine.next()["item"], engine.next()["item"]
        check("and the engine learns whether it is there", "sees it" in shown["output"] and "TOOL_ERROR" in empty["output"]
              and engine.next()["type"] == "response.create", f"{shown} {empty}")

        call(engine, "r2", "c3", "format_disk")
        engine.send(type="response.done", response={"id": "r2", "status": "cancelled"})
        check("an unknown tool and an interrupted answer still get a result",
              "no such tool" in engine.next()["item"]["output"] and engine.next()["type"] == "response.create")

        call(engine, "r3", "c4", "run_bash", command="rm -rf keep.txt")
        engine.send(type="response.done", response={"id": "r3", "status": "completed"})
        card, _ = until(page, "agent_asking")
        check("a risky command asks on the page", card["run_id"] == ready["run_id"] and card["destructive"], str(card))
        engine.send(type="response.output_text.delta", item_id="a2", delta="One moment.")
        until(page, "response.output_text.delta")
        check("the talk goes on meanwhile", engine.got.empty())
        client.portal.call(run_control.set_user_answer, ready["run_id"], "no")
        check("declined: the engine is told, the file stays",
              "DECLINED" in engine.next()["item"]["output"].upper() and (TMP / "ws" / "keep.txt").is_file())
    engine.gone.wait(5)


def set_up() -> None:
    """The Duplex part of the Voice card: which engines there are, adding one by its port."""
    def add(name, port):
        return client.post("/talk/engine", json={"name": name, "port": port}, headers=HOME)

    def status() -> dict:
        client.post("/models/rescan", headers=HOME)
        return client.get("/talk/status", headers=HOME).json()

    state.settings["duplex_enabled"] = False
    with open_talk() as page:
        check("switched off nobody can talk", "Duplex is off" in until(page, "talk.error")[0]["message"])
    engine = TalkEngine()
    check("a running engine needs a name and a port", add("mine", engine.port).json() == {"ok": True, "model": "mine:custom"})
    check("it is an engine to choose then", {"name": "mine:custom", "file": "mine_custom.json"} in status()["engines"])
    wrong = [add("mine", engine.port), add("", 8099), add("../x", 8099), add("other", 80), add("other", "abc")]
    check("a taken name, a bad name and a bad port are refused with a reason",
          all(r.status_code == 400 and r.json()["error"] for r in wrong), str([r.text for r in wrong]))
    client.post("/settings", json={"duplex_enabled": True, "duplex_model": "mine:custom"}, headers=HOME)
    check("it is ready", status()["problem"] == "", str(status()))
    with open_talk() as page:
        check("and talks, whatever the Direct model is", until(page, "talk.ready")[0]["model"] == "mine:custom")
    engine.close()
    check("a server that is not running is named by its port", str(engine.port) in status()["problem"], str(status()))
    client.delete("/models/profile/mine:custom", headers=HOME)
    check("removing it takes it off the list", all(e["name"] != "mine:custom" for e in status()["engines"]))


def without_the_package() -> None:
    """HiveMind was updated by hand and the new package is not installed."""
    import core
    talk = core.talk
    with mock.patch.dict(sys.modules, {"websockets.asyncio.client": None}):
        del sys.modules["core.talk"], core.talk
        try:
            answers = [quiet.get("/talk/status", headers=HOME),
                       quiet.post("/talk/engine", json={"name": "x", "port": 8099}, headers=HOME)]
        finally:
            core.talk = talk
    check("without the package the card names it", all(
        "websockets" in a.text and "install" in a.json()["error"] for a in answers), str([a.text for a in answers]))


def how_it_ends(engine: TalkEngine) -> None:
    with open_talk() as page:
        ready, _ = until(page, "talk.ready")
        client.portal.call(run_control._abort_event(ready["run_id"]).set)
        try:
            while True:
                page.receive_json()
        except WebSocketDisconnect:
            pass
    check("Stop ends it", engine.gone.wait(5) and idle())
    with open_talk() as page:
        until(page, "talk.ready")
        engine.conn.close()
        check("the engine hangs up: the page is told why", "engine" in until(page, "talk.error")[0]["message"])
    check("and nothing stays behind", idle())
    plain = TalkEngine(realtime=False)
    use(plain)
    with open_talk() as page:
        text = until(page, "talk.error")[0]["message"]
        check("a model that cannot talk is named", MODEL in text and "/v1/realtime" in text, text)
    plain.close()
    with open_talk() as page:
        text = until(page, "talk.error")[0]["message"]
        check("an engine that is not running is a sentence too", "\n" in text or "." in text, text)
    check("after every end a run may start", idle())


def without_a_pause_finder() -> None:
    engine = TalkEngine(listens=False)
    use(engine)
    with open_talk() as page:
        check("an engine that hears no pauses: the page holds the button",
              until(page, "talk.ready")[0]["hands_free"] is False)
    engine.close()


def a_llama_cpp_model() -> None:
    """Only "talk: on" is set, the projector lies next to the model."""
    asked = {}
    state.settings.update(duplex_enabled=True, duplex_model=MODEL)

    async def load(model, **how):
        asked.update(how)
        raise RuntimeError("no model in a test")

    def loads_it(caps: dict, projector: Path | None) -> bool:
        models_registry.save_user_profile(MODEL, {"model": MODEL, "capabilities": caps})
        with mock.patch.object(manager, "ensure_loaded", load), mock.patch.object(model_ready, "model_problem", return_value=None), \
                mock.patch.object(llama_models, "resolve_mmproj_path", return_value=projector), open_talk() as page:
            until(page, "talk.error")
        return _needs_mmproj(MODEL, vision=asked["vision"])

    models_registry.save_user_profile(MODEL, {"model": MODEL, "external_port": 8099, "capabilities": {"realtime": True}})
    with mock.patch.object(manager, "ensure_loaded", load), \
            mock.patch.object(llama_models, "resolve_mmproj_path") as search, open_talk() as page:
        until(page, "talk.error")
    check("for an own engine nobody looks for one", not search.called)
    there = TMP / "mmproj-talker.gguf"
    check("the projector it hears through is loaded", loads_it({"realtime": True}, there))
    check("also when it cannot see", loads_it({"realtime": True, "vision": False}, there))
    check("a typed message does not load it", not _needs_mmproj(MODEL, vision=False))
    check("without one the loaded model is taken as it is", not loads_it({"realtime": True}, None) and asked["vision"] is False)


def history_window(engine: TalkEngine) -> None:
    """Medium chats keep everything; long chats keep their opening anchor, omission marker, and tail."""
    # 1a. Medium chat (~2500-3000 tokens, > old 1500 limit) keeps everything with no omission marker.
    med_turns: list[tuple[str, str]] = [("user", "MEDIUM_ANCHOR: keep all turns.")]
    for i in range(14):
        med_turns.append(("assistant" if i % 2 == 0 else "user", f"m{i} " + ("word " * 130)))
    med_turns.extend([("user", "MEDIUM_TAIL_MSG"), ("assistant", "MEDIUM_TAIL_ACK")])
    chat("c2c2", *med_turns)
    with open_talk("c2c2") as page:
        until(page, "talk.ready")
        inst_med = [s["instructions"] for s in engine.sessions if "instructions" in s][-1]
        check("medium chat (>1500 tok) keeps opening and tail without omission",
              "MEDIUM_ANCHOR: keep all turns." in inst_med
              and "MEDIUM_TAIL_MSG" in inst_med
              and "omitted here" not in inst_med)

    # 1b. Long chat (>6000 tokens) keeps opening anchor, omission marker, and recent tail.
    long_turns: list[tuple[str, str]] = [("user", "ANCHOR_TASK: fetch 15 comics")]
    for i in range(50):
        long_turns.append(("assistant" if i % 2 == 0 else "user", f"t{i} " + ("filler " * 160)))
    long_turns.extend([("user", "RECENT_TAIL_MSG"), ("assistant", "RECENT_TAIL_ACK")])
    chat("c3c3", *long_turns)
    with open_talk("c3c3") as page:
        until(page, "talk.ready")
        inst_long = [s["instructions"] for s in engine.sessions if "instructions" in s][-1]
        check("long chat (>6000 tok) keeps opening anchor, omission marker, and tail",
              "ANCHOR_TASK: fetch 15 comics" in inst_long
              and "omitted here" in inst_long
              and "RECENT_TAIL_MSG" in inst_long)
    # 1c. Huge opening prompt on small 4k context still leaves room for recent turns.
    huge_turns: list[tuple[str, str]] = [
        ("user", "HUGE_ANCHOR " + ("opening " * 2500)),
        ("assistant", "HUGE_FIRST_REPLY " + ("reply " * 400)),
        ("user", "RECENT_SMALL_CTX_Q"),
        ("assistant", "RECENT_SMALL_CTX_A"),
    ]
    chat("c4c4", *huge_turns)
    with mock.patch.object(state, "_get_num_ctx_with_source", return_value=(4096, "test")), open_talk("c4c4") as page:
        until(page, "talk.ready")
        inst_huge = [s["instructions"] for s in engine.sessions if "instructions" in s][-1]
        check("huge opening prompt on 4k ctx keeps anchor and recent turns",
              "HUGE_ANCHOR" in inst_huge
              and "RECENT_SMALL_CTX_Q" in inst_huge
              and "RECENT_SMALL_CTX_A" in inst_huge)
    engine.gone.wait(5)


def main() -> int:
    server.app.router.on_startup.clear()  # no model, tray or gateway in a test
    server.app.router.on_shutdown.clear()
    init_chat_context(TMP / "sessions")
    with client:
        engine = TalkEngine()
        use(engine)
        who_may_open_it()
        what_the_engine_gets(engine)
        tools(engine)
        history_window(engine)
        how_it_ends(engine)
        without_a_pause_finder()
        set_up()
        without_the_package()
        a_llama_cpp_model()
        engine.close()
    return h.finish("talk")


if __name__ == "__main__":
    sys.exit(main())
