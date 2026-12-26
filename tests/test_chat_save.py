# -*- coding: utf-8 -*-
"""A chat is saved, or the user hears that it was not.

Drives the real UI in headless Chromium against the real /chats routes:
  - closing the window in the middle of an answer kept nothing of it once the
    chat was larger than the 64 KB a beacon takes;
  - a save the server refused was reported as "Chat saved.";
  - a damaged chat file was replaced, title and all, by the next save;
  - reloading the page in the middle of an answer stopped the run.
"""
import asyncio
import json
import os
import re
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sessions = Path(tempfile.mkdtemp(prefix="hm_chat_save_"))
os.environ["HIVEMIND_SESSIONS_DIR"] = str(sessions)
os.environ["HIVEMIND_NO_NOTIFY"] = "1"

import settings as st  # noqa: E402

st.SETTINGS_FILE = sessions.with_name(sessions.name + "_settings.json")

import httpx  # noqa: E402
import server as srv  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from infra import run_control as RC  # noqa: E402
from routers import chats as C  # noqa: E402
from tests import test_ui_playwright_smoke as smoke  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(style="plain")
check = h.check
api = TestClient(srv.app, base_url="http://127.0.0.1")
FAIL = {"status": 0}
payloads = smoke._build_api_payloads()
payloads["settings"]["chat_autosave_enabled"] = True
requested: list[str] = []
stops: list[str] = []

ADD = """([user, cls, text]) => {
  const el = document.createElement('div');
  el.className = user ? 'msg msg-user' : 'msg ablock';
  el.innerHTML = user ? '<div class="bubble"></div>' : '<div class="aname">Coder</div><div class="abody"><p></p></div>';
  el.querySelector(user ? '.bubble' : 'p').textContent = text;
  document.getElementById('chat').appendChild(el);
}"""


def stored(cid):
    return api.get(f"/chats/{cid}").json()


Mock = smoke._make_handler(payloads, requested, [], threading.Lock())


class Handler(Mock):
    """The mocked UI server of the smoke test, but with the real /chats routes."""

    def do_GET(self):
        if payloads.get("journal") and re.match(r"/run/journal\b(?!.*run_id=)", self.path):
            # the newest run is always another one, in another chat
            return self._send_json({**payloads["journal"], "run_id": "newer", "chat_id": "0000-other", "done": False})
        if payloads.get("paused") and self.path.startswith("/pause-state/"):
            return self._send_json({"active": True, "run_id": payloads["paused"], "chunks_done": 0})
        self._chats() if re.match(r"/chats\b", self.path) else super().do_GET()

    def do_POST(self):
        if "left_run=" in self.path:
            stops.append(self.path)
        self._chats() if re.match(r"/chats\b", self.path) else super().do_POST()

    def do_PUT(self):
        self._chats() if re.match(r"/chats\b", self.path) else super().do_PUT()

    def _chats(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if FAIL["status"]:
            status, out = FAIL["status"], b"{}"
        else:
            r = api.request(self.command, self.path, content=body, headers={"content-type": "application/json"})
            status, out = r.status_code, r.content
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


def new_chat(title, size):
    msgs = [{"role": "user", "content": "first question"},
            {"role": "assistant", "agent": "Coder", "content": "first answer", "html": "<p>first answer</p><p>" + "x" * size + "</p>"}]
    return api.post("/chats", json={"title": title, "messages": msgs, "workspace": str(sessions)}).json()["id"]


def browser_part():
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        if os.environ.get("HIVEMIND_REQUIRE_PLAYWRIGHT") == "1":
            check("playwright is available", False, str(exc))
        print(f"SKIP: playwright not available ({exc})")
        return
    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{http.server_address[1]}"
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except PlaywrightError as exc:
            if os.environ.get("HIVEMIND_REQUIRE_PLAYWRIGHT") == "1":
                check("chromium is available", False, str(exc)[:200])
            print("SKIP: Chromium binary missing")
            return
        page = browser.new_page()
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base) else r.abort())
        page.goto(base + "/", wait_until="domcontentloaded")
        page.wait_for_selector("#h-dot.on", timeout=10000)

        for title, size, answer in (("small", 100, "half an answer"),
                                    ("large", 90_000, "half an answer"),
                                    ("large, long answer", 90_000, "half an answer " + "ä" * 70_000)):
            cid = new_chat(title, size)
            page.evaluate("async (id) => { S.streaming = false; S.chatAutosave = true; await loadChat(id, true); }", cid)
            page.evaluate(ADD, [True, "", "second question"])
            page.evaluate("async () => { await persistCurrentChat(true); S.streaming = true; }")
            page.evaluate(ADD, [False, "", answer])
            page.evaluate("window.dispatchEvent(new Event('pagehide'))")
            page.wait_for_timeout(400)
            chat = stored(cid)
            texts = [m["content"][:15].split("\n")[0].strip() for m in chat["messages"]]
            check(f"{title} chat: the half answer survives closing the window",
                  texts == ["first question", "first answer", "second question", "half an answer"], str(texts))
            check(f"{title} chat: title and the look of earlier answers stay",
                  chat["title"] == title and "<p>first answer</p>" in str(chat["messages"][1].get("html")))

        rev = stored(cid)["rev"]
        check("the test chat is really larger than a beacon", len(json.dumps(stored(cid))) > 70_000)
        page.evaluate("async (id) => { S.streaming = false; await loadChat(id, true); window.dispatchEvent(new Event('pagehide')); }", cid)
        page.wait_for_timeout(300)
        check("a large chat without a run is not rewritten as plain text",
              stored(cid)["rev"] == rev and "<p>first answer</p>" in str(stored(cid)["messages"][1].get("html")))

        page.evaluate("() => { window.__said = []; const o = showStatus; showStatus = (m) => { __said.push(m); o(m); }; }")
        for status in (500, 404, 413):
            FAIL["status"] = status
            ok, said = page.evaluate("async () => { __said.length = 0; const r = await persistCurrentChat(false); return [r, __said.join('|')]; }")
            check(f"save refused with {status}: reported as failed", ok is False and "failed" in said and "Chat saved." not in said, said)
        ok = page.evaluate("async () => { S.currentChatId = null; return persistCurrentChat(true); }")
        check("a new chat the server did not take: reported as failed", ok is False)
        FAIL["status"] = 0

        # F5 in the middle of an answer: its run goes on, waits in a pause, has
        # ended meanwhile, or is so long that the server has only the end of it.
        # A newer run is working in another chat.
        for now in ("goes on", "is paused", "ended", "is very long"):
            run = "run-" + now.replace(" ", "-")
            ended, cut = now == "ended", 3 if now == "is very long" else 0
            cid = new_chat("reload", 10)
            page.evaluate("async (id) => { S.streaming = false; await loadChat(id, true); }", cid)
            page.evaluate(ADD, [True, "", "second question"])
            page.evaluate("async (run) => { await persistCurrentChat(true); S.streaming = true; S.currentRunId = run; }", run)
            page.evaluate(ADD, [False, "", "half an answer"])
            frames = [f"data: {json.dumps(e)}\n\n" for e in (
                {"type": "run_id", "run_id": run}, {"type": "agent", "content": "direct", "role": "Direct"},
                {"type": "token", "content": "half an answer"}, {"type": "token", "content": " and its end"})][cut:]
            if now == "is paused":
                frames.append('data: {"type": "run_paused_manual", "phase": "direct"}\n\n')
                payloads["paused"] = run
                page.evaluate("() => setPauseBtnState('paused_manual')")
            journal = {"active": True, "run_id": run, "chat_id": cid, "source": "", "done": ended, "aborted": False,
                       "ts": time.time(), "base": cut}
            done = ['data: {"type": "done", "stop_reason": "completed"}\n\n']
            payloads["journal"] = {**journal, "frames": frames + (done if ended else [])}
            stops.clear()
            page.reload(wait_until="domcontentloaded")
            if now == "goes on":
                page.reload(wait_until="domcontentloaded")  # impatient: again before the chat is back
            try:
                page.wait_for_function("() => document.getElementById('chat').innerText.includes('and its end')", timeout=8000)
            except PlaywrightError:
                pass
            shown = page.inner_text("#chat")
            check(f"reload, run {now}: the chat is back with the whole answer, once",
                  "second question" in shown and shown.count("half an answer") == 1 and "and its end" in shown, repr(shown[-300:]))
            state = page.evaluate("() => S._pauseBtnState")
            check(f"reload, run {now}: a pause is still one, and only that run is not stopped by leaving",
                  (state == "paused_manual", not stops) == (now == "is paused",) * 2, f"{state} {stops}")
            payloads["paused"] = None
            payloads["journal"] = {**journal, "done": True, "frames": frames + done}
            try:
                page.wait_for_function("() => !S.streaming", timeout=8000)
            except PlaywrightError:
                pass
            page.wait_for_timeout(500)
            texts = [m["content"].strip() for m in stored(cid)["messages"] if not m.get("part")]
            check(f"reload, run {now}: it is saved like that",
                  " ".join(" ".join(texts[2:]).split()) == "second question half an answer and its end", str(texts))
        payloads["journal"] = None
        browser.close()
    http.shutdown()


browser_part()


async def leaving():
    """The server side: the page is gone, or it was only a reload."""
    stopped = {}
    transport = httpx.ASGITransport(app=srv.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        for run, back in (("closed", False), ("reloaded", True)):
            ev = RC._run_abort_registry[run] = asyncio.Event()
            await RC.claim_chat_run(f"chat-{run}", run)
            await c.post(f"/abort?left_run={run}")
            at_once = ev.is_set()
            if back:
                await c.get(f"/run/journal?run_id={run}&after=0")
            await asyncio.sleep(0.6)
            stopped[run] = (at_once, ev.is_set(), RC._is_aborted(f"chat-{run}"))
            RC._run_abort_registry.pop(run)
    return stopped


RC._PAGE_RELOAD_S = 0.3
got = asyncio.run(leaving())
check("closing the tab still stops its run, after a moment", got["closed"] == (False, True, True), str(got))
check("a page that comes back keeps its run", got["reloaded"] == (False, False, False), str(got))

# the tail must fit the stored chat
cid = new_chat("tail", 10)
chat = stored(cid)
r = api.post("/chats/persist", json={"chat_id": cid, "base_rev": chat["rev"], "after_user": 5, "messages": [{"role": "assistant", "content": "x"}]})
check("a tail for a different number of questions is refused", r.status_code == 409 and len(stored(cid)["messages"]) == 2, r.text)

# a damaged file
path = next(sessions.glob(f"*_{cid}.json"))
broken = path.read_bytes()[:-20]
path.write_bytes(broken)
C._cache_loaded = False
C._chats_cache.clear()
check("a damaged chat does not break the list", api.get("/chats").status_code == 200)
api.post("/chats/persist", json={"chat_id": cid, "messages": [{"role": "user", "content": "new"}]})
copies = [c for c in sessions.iterdir() if ".corrupt-" in c.name]
check("the next save keeps the damaged file as a copy",
      [c.read_bytes() for c in copies] == [broken] and json.loads(path.read_text(encoding="utf-8"))["messages"][0]["content"] == "new",
      str(copies))

sys.exit(h.finish("chat_save"))
