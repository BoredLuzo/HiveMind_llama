# -*- coding: utf-8 -*-
"""The page as a user uses it: the real page, server and coder loop, only the
model is scripted. Stop, a lost connection, a new chat during a run, steering,
presets and the folder a run works in."""
import json
import os
import pathlib
import re
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace as NS

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="hm_flows_"))
WS, OTHER = TMP / "ws", TMP / "other"
WS.mkdir()
OTHER.mkdir()
os.environ["HIVEMIND_SESSIONS_DIR"] = str(TMP / "sessions")
os.environ["HIVEMIND_MODELS_DIR"] = str(TMP / "models")  # never a real model

import _harness  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("SKIP: playwright is not installed")
    sys.exit(0)

h = _harness.Harness()
check = h.check
script, seen = [], []  # one step per request of the model; what the model got


class Engine(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._json({"status": "ok", "default_generation_settings": {"n_ctx": 32768},
                    "data": [{"id": "demo:custom"}], "total_slots": 1})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if "chat/completions" not in self.path or not body.get("stream"):
            return self._json({"tokens": [1] * 50, "content": "", "choices": [
                {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]})
        seen.append([(m["role"], str(m.get("content") or m.get("tool_calls"))) for m in body["messages"]])
        step = script.pop(0) if script else {"text": "Fine."}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def out(delta, **more):
            chunk = {"choices": [{"delta": delta, **more}], "usage": {"prompt_tokens": 9, "completion_tokens": 9}}
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            self.wfile.flush()
        try:
            time.sleep(step.get("wait", 0))
            for field, text in (("reasoning_content", step.get("think", "")), ("content", step.get("text", ""))):
                for word in re.findall(r"\s*\S+", text):
                    out({field: word})
                    time.sleep(step.get("slow", 0))
            if step.get("drop"):
                self.connection.shutdown(2)
                return
            call = step.get("call")
            if call:
                out({"tool_calls": [{"index": 0, "id": f"c{len(seen)}", "type": "function",
                                     "function": {"name": call[0], "arguments": json.dumps(call[1])}}]})
            out({}, finish_reason="tool_calls" if call else "stop")
            self.wfile.write(b"data: [DONE]\n\n")
        except OSError:
            pass  # the page or the server closed the request


engine = ThreadingHTTPServer(("127.0.0.1", 0), Engine)
threading.Thread(target=engine.serve_forever, daemon=True).start()

import settings as sm  # noqa: E402

sm.SETTINGS_FILE, sm.PRESETS_FILE = TMP / "settings.json", TMP / "presets.json"
sm.SETTINGS_FILE.write_text(json.dumps({
    "ui_quickstart_done": True, "mode": "code_duo", "workspace": str(WS), "duo_agentic_mode": True,
    "duo_planner_enabled": False, "direct_tools_tier": "full", "duo_coder_model": "demo:custom",
    "agents": {k: {"model": "demo:custom"} for k in ("duo_coder", "direct")}}), "utf-8")

import uvicorn  # noqa: E402

import server  # noqa: E402
from routers import learning, vram as vram_router  # noqa: E402
import utils.workspace_resolve as wr  # noqa: E402
from backend import llama_models  # noqa: E402
from context.chat import init_chat_context  # noqa: E402
from core import state  # noqa: E402
from model_configs import models_registry  # noqa: E402

wr._LAST_WS_FILE = TMP / "last_ws.json"
models_registry.USER_DIR, state.REGISTRY_FILE = TMP / "user", TMP / "models.json"
models_registry.save_user_profile("demo:custom", {
    "model": "demo:custom", "external_port": engine.server_address[1], "num_ctx": 32768,
    "capabilities": {"tool_call": True}})
state._registry.update(direct="demo:custom", duo_coder="demo:custom")
llama_models.invalidate_caches()
server.app.router.on_startup.clear()
server.app.router.on_shutdown.clear()
init_chat_context(TMP / "sessions")
server.init_resume_deps(
    build_resume_block_fn=server.build_resume_block, load_resume_data_fn=server.load_resume_data,
    clear_abort_event_fn=server._clear_abort_event, is_aborted_fn=server._is_aborted)
web = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=0, log_level="error"))
threading.Thread(target=web.run, daemon=True).start()
while not web.started:
    time.sleep(0.05)
URL = f"http://127.0.0.1:{web.servers[0].sockets[0].getsockname()[1]}/"


def write(name, text="x = 1\n"):
    return {"call": ("write_file", {"path": name, "content": text})}


DONE = {"call": ("task_complete", {"completed": ["x"], "blockers": [], "build_status": "passing"})}
SLOW = {"text": " ".join(f"w{i}" for i in range(120)), "slow": 0.05}
where = lambda name: [d.name for d in (WS, OTHER) if (d / name).exists()]  # noqa: E731


def chat_with(text):
    for file in (TMP / "sessions").glob("*.json"):
        chat = json.loads(file.read_text("utf-8"))
        if isinstance(chat, dict) and any(text in str(m.get("content")) for m in chat.get("messages") or []):
            return chat
    return {"messages": []}


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page(viewport={"width": 1500, "height": 1000})
    page.set_default_timeout(12000)
    page.on("dialog", lambda d: d.accept())
    page_errors = []
    page.on("pageerror", lambda e: page_errors.append(str(e)[:200]))
    js = page.evaluate

    def load():
        page.goto(URL)
        page.wait_for_function("typeof S !== 'undefined' && S.modelProfiles")
        page.wait_for_timeout(500)

    def mode(name):
        js("m => setMode(m, document.querySelector('.mbtn[data-mode=' + m + ']'))", name)
        page.wait_for_timeout(300)

    def idle():
        page.wait_for_function("!S.streaming && !S._chatPersistBusy", polling=50)
        page.wait_for_timeout(400)

    def ask(text, *steps, wait=True):
        script[:] = steps
        seen.clear()
        page.fill("#input", text)
        js("() => { sendMsg(); }")
        page.wait_for_timeout(200)
        if wait:
            idle()

    def until(text):
        page.wait_for_function("t => document.getElementById('chat').innerText.includes(t)", arg=text, polling=30)

    load()

    # -- a run of the coder survives a lost connection, and Stop keeps what it knows
    ask("Write a.py", {"think": "Let me see", "drop": True}, write("a.py"), DONE)
    check("the connection breaks after a thought: the round is asked again and the file is written",
          where("a.py") == ["ws"], str(len(seen)))
    js("() => newChat()")
    ask("Write a2.py", {"text": "First I look around", "drop": True}, {"text": "First I look around", **write("a2.py")}, DONE)
    shown = page.inner_text("#chat").count("First I look around")
    check("the half of an answer that broke off is not shown next to the whole one", shown == 1 and where("a2.py") == ["ws"], f"{shown}x")
    js("() => newChat()")
    ask("Write b.py", write("b.py"), SLOW, wait=False)
    until("w6")
    js("() => stopStream()")
    idle()
    last = js("() => fetch('/chats/' + S.currentChatId).then(r => r.json())").get("last_run") or {}
    check("Stop while the coder writes: the chat knows how the run ended, for the next one",
          last.get("stop_reason") == "aborted" and "b.py" in str(last), str(last)[:300])

    # -- Direct: a new chat, a stop before the first word, a steer in the last answer
    mode("simple")
    js("() => newChat()")
    ask("Tell a story", SLOW, wait=False)
    until("w6")
    js("() => newChat()")
    page.wait_for_function("document.getElementById('chat').innerText.toLowerCase().includes('new chat started')")
    told = " ".join(str(m.get("content")) for m in chat_with("Tell a story")["messages"])
    check("New Chat during an answer: the old chat keeps the text that was there", "w5" in told, told[:200])
    ask("Think long", {"wait": 8, "text": "late"}, wait=False)
    page.wait_for_function("S.currentRunId")
    page.wait_for_timeout(700)
    t0 = time.time()
    js("() => stopStream()")
    idle()
    check("Stop while the model still reads: the run ends at once", time.time() - t0 < 4, f"{time.time() - t0:.1f}s")
    ask("Answer slowly", dict(SLOW, text=" ".join(f"w{i}" for i in range(40))), wait=False)
    until("w5")
    js("() => { S.followUpQueue.push({text: 'And say why', images: []}); steerFollowUp(0); }")
    page.wait_for_function("S.followUpQueue[0].steered")
    page.wait_for_function("!S.followUpQueue.length", polling=50)
    idle()
    check("a steer the run ended before reading becomes the next message",
          any("And say why" in t for messages in seen for _, t in messages))

    # -- a preset brings its own switches, not those of the one before
    settings = lambda: json.loads(sm.SETTINGS_FILE.read_text("utf-8"))  # noqa: E731
    js("() => savePresetAs('plain')")
    page.wait_for_timeout(500)
    js("() => postSettings({duo_planner_enabled: true, duo_chunking: true, duo_agentic_thinking: true, _thinking_before_chunking: true})")
    page.wait_for_timeout(500)
    load()
    js("() => savePresetAs('parts')")
    page.wait_for_timeout(500)
    js("() => loadPreset('plain')")
    page.wait_for_timeout(1200)
    check("a preset without parts after one with parts: its own planner thinking, on the page as on the server",
          js("() => S.duoAgenticThinking") is False and settings().get("duo_agentic_thinking") is False)
    names = js("() => [...document.querySelectorAll('select[data-agent=analyst]')].map(s => s.value)")
    check("a role without a model does not look as if it had one", names == [""], str(names))

    # -- delete the open chat while it answers
    mode("simple")
    ask("Short lived", SLOW, wait=False)
    until("w5")
    page.wait_for_function("S.currentChatId")
    js("deleteChat(S.currentChatId)")
    idle()
    page.wait_for_timeout(1500)
    check("a chat that is deleted while it answers stays deleted, the page is empty",
          not chat_with("Short lived")["messages"] and "Short lived" not in page.inner_text("#chat"))

    # -- the folder: pinned = the setting, else the one of the chat, also when tried again
    mode("code_duo")
    load()
    chat = chat_with("Tell a story")["id"]
    js("w => { S.workspace = w; return postSettings({workspace: w}); }", str(OTHER))
    page.wait_for_timeout(500)
    shown = {}
    for pin in (True, False):
        js("v => { const t = document.getElementById('ws-force-toggle'); if (t.checked !== v) t.click(); }", pin)
        page.wait_for_timeout(400)
        js("id => loadChat(id)", chat)
        page.wait_for_function("id => S.currentChatId === id", arg=chat)
        shown[pin] = pathlib.Path(page.input_value("#workspace-input")).name
    check("the folder field shows where the next run works", shown == {True: "other", False: "ws"}, str(shown))
    script[:], S_ = [write("c.py"), DONE], js("() => { S.lastPrompt = 'Write c.py'; _retryLastPromptNewChat(); }")
    page.wait_for_function("S.streaming")
    idle()
    check("Retry in new chat stays in the project of the chat", where("c.py") == ["ws"], str(where("c.py")))

    # -- reading aloud can be stopped, whoever started it
    mode("simple")
    js("() => newChat()")
    js("""() => {
        window.sound = {on: 0, said: 0};
        window.Audio = class { addEventListener() {} play() { sound.on++; sound.said++; return Promise.resolve(); } pause() { sound.on--; } };
        window._ttsFetchBlob = () => new Promise(r => setTimeout(() => r(new Blob(['x'])), 250));
    }""")
    page.route("**/tts", lambda route: route.abort())  # no voice engine is started
    js("() => postSettings({tts_enabled: true, tts_read_direct: true}).then(() => loadSettings())")
    page.wait_for_function("S.ttsEnabled && S.ttsReadDirect")
    ask("Read this", {"text": "The first sentence is about the sea. " * 12})
    page.wait_for_function("sound.on === 1")
    speaker = page.locator("#chat .msg-speak").last
    said = lambda: js("() => [sound.on, sound.said]")  # noqa: E731

    def later():
        page.wait_for_timeout(700)
        return said()

    speaker.click()
    check("the speaker of the answer stops it while it is read out", later() == [0, 1], str(said()))
    speaker.click()
    page.wait_for_function("sound.on === 1")
    speaker.click()
    check("a second click stops, it does not start again", later() == [0, 2], str(said()))
    speaker.click()
    speaker.click()
    check("also while the voice is still being made", later() == [0, 2], str(said()))
    speaker.click()
    page.wait_for_function("sound.on === 1")
    page.keyboard.press("Escape")
    check("Escape stops it", later() == [0, 3], str(said()))
    speaker.click()
    page.keyboard.press("Escape")
    check("Escape also stops while the voice is still being made", later() == [0, 3], str(said()))
    speaker.click()
    page.wait_for_function("sound.on === 1")
    js("() => postSettings({tts_read_direct: false}).then(() => loadSettings())")
    page.wait_for_function("!S.ttsReadDirect")
    ask("Next question")
    check("a new message stops it", later() == [0, 4], str(said()))

    # -- Load pipeline says what was not loaded
    async def no_room(*_a, **_kw):
        raise RuntimeError("not enough memory")
    vram_router._bk_load, before = no_room, vram_router._bk_load
    vram_router._state.pipeline, pipeline = NS(agents={"a": NS(model="demo:custom")}), vram_router._state.pipeline
    js("() => preloadPipelineModels()")
    page.wait_for_timeout(600)
    shown = page.inner_text("body")
    check("Load pipeline names the model that was not loaded and why", "demo:custom: " in shown and "not enough memory" in shown)
    vram_router._bk_load, vram_router._state.pipeline = before, pipeline

    # -- a learned override changes what was changed, and shows what is in effect
    learning._BASE_FILE = TMP / "base.py"
    form = lambda: js("() => ['cfg-agent-sel', 'lcfg-tok-sl', 'lcfg-prompt'].map(i => document.getElementById(i).value)")  # noqa: E731

    def learn(change):
        js("change => { Object.entries(change).forEach(([i, v]) => { document.getElementById(i).value = v; }); return saveLearned(); }", change)
        page.wait_for_timeout(300)
        file = next(TMP.rglob("learned/*/analyst.json"), None)
        return json.loads(file.read_text("utf-8")) if file else {}

    js("() => { initConfigsPanel(); switchCfgTab('learned'); }")
    page.wait_for_function("cfgState.currentModel && document.getElementById('lcfg-tok-sl').value !== '400'")
    base = learning.get_base_config(learning._BASE_FILE, "analyst")["max_tokens"]
    check("the form shows what the role has now", form() == ["analyst", str(base), ""], str(form()))
    check("only a prompt: nothing else is changed", learn({"lcfg-prompt": "Be brief."}) == {"system_prompt_override": "Be brief."}, str(form()))
    now = learn({"lcfg-tok-sl": 2000})
    check("a second save keeps the prompt", now == {"system_prompt_override": "Be brief.", "max_tokens": 2000}, str(now))
    listed = page.evaluate("() => document.getElementById('learned-cfg-list').textContent")
    check("the override is listed with its role and its values", all(t in listed for t in ("analyst", "2000", "Be brief.")), listed)
    js("() => { const s = document.getElementById('cfg-agent-sel'); s.value = 'critic'; s.dispatchEvent(new Event('change')); }")
    page.wait_for_timeout(300)
    check("another role has its own values", form()[0] == "critic" and form()[2] == "", str(form()))
    check("no error on the page", page_errors == [], str(page_errors))
    browser.close()

code = h.finish("page_flows")
sys.stdout.flush()
os._exit(code or 0)
