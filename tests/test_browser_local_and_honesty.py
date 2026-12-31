# -*- coding: utf-8 -*-
"""Behavior test: local browser dev servers + honest completion status.

Live finding (2026-11-30): a frontend task could not be smoke-tested at all.
Two harness bugs:
  - the workspace file server served .mjs as text/plain (Windows registry
    mimetype), so ES modules refused to load;
  - the URL guard refused every loopback origin except the tool's own file
    server, so a game served by `node tools/serve.mjs` was unreachable.
Plus: a completion with open blockers still showed "passing".

This suite pins the three fixes (no playwright launch needed).
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from settings import DEFAULT_SETTINGS  # noqa: E402
from tools.browser import _QuietFileHandler, _guard_browser_url  # noqa: E402
from tools.handlers.misc import _inline_tool_task_complete  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


# ── 1. workspace file server MIME types ─────────────────────────────────
_mime = _QuietFileHandler.extensions_map
check("file server serves .mjs as JavaScript", _mime.get(".mjs") == "text/javascript")
check("file server serves .js as JavaScript", _mime.get(".js") == "text/javascript")
check("file server serves .wasm/.json/.css/.svg correctly",
      _mime.get(".wasm") == "application/wasm"
      and _mime.get(".json") == "application/json"
      and _mime.get(".css") == "text/css"
      and _mime.get(".svg") == "image/svg+xml")

# ── 2. loopback dev servers allowed, LAN still blocked ──────────────────
check("127.0.0.1 dev server allowed", _guard_browser_url("http://127.0.0.1:8080/") is None)
check("localhost dev server allowed", _guard_browser_url("http://localhost:5173/") is None)
check("IPv6 loopback dev server allowed", _guard_browser_url("http://[::1]:8080/") is None)
check("HiveMind UI/API loopback port (8001) blocked",
      _guard_browser_url("http://127.0.0.1:8001/settings") is not None)
check("llama-server loopback port (8101) blocked",
      _guard_browser_url("http://localhost:8101/v1/models") is not None)
check("SearXNG loopback port (8888) blocked",
      _guard_browser_url("http://[::1]:8888/search") is not None)

import core.state as _cs_test  # noqa: E402
_orig_srv_port = _cs_test.settings.get("server_port")
try:
    _cs_test.settings["server_port"] = 8011
    check("dynamic server_port override (8011 and 8111) blocked",
          _guard_browser_url("http://127.0.0.1:8011/") is not None
          and _guard_browser_url("http://localhost:8111/v1/models") is not None)
finally:
    if _orig_srv_port is None:
        _cs_test.settings.pop("server_port", None)
    else:
        _cs_test.settings["server_port"] = _orig_srv_port

check("private LAN IP still blocked",
      _guard_browser_url("http://192.168.1.10/") is not None)
check("10.x LAN IP still blocked",
      _guard_browser_url("http://10.0.0.5:8000/") is not None)
check("link-local metadata IP still blocked",
      _guard_browser_url("http://169.254.169.254/") is not None)
check("file:// stays blocked",
      _guard_browser_url("file:///C:/Windows/win.ini") is not None)

# ── 2b. pages on the internet need the switch ───────────────────────────
import tools.browser as _B  # noqa: E402


class _Request:
    def __init__(self, url, *, page, frame_parent=None):
        self.url, self._page, self.frame = url, page, SimpleNamespace(parent_frame=frame_parent)

    def is_navigation_request(self):
        return self._page


def _lets_through(url, **kw) -> bool:
    done = []
    _B._apply_route_guard(SimpleNamespace(request=_Request(url, **kw), abort=lambda *_a: done.append(False),
                                          continue_=lambda: done.append(True)))
    return done == [True]


def _navigate(url) -> str:
    _B._blocked_navigations.set({})
    page = mock.Mock()
    page.goto.return_value.status = 200
    with mock.patch.object(_B, "_snapshot", lambda _p: ""):
        return _B._dispatch_action("navigate", {"url": url}, page, None, None, False)


SITE = "https://93.184.216.34/"   # a public address, nothing is opened
check("the switch is off for a new installation", DEFAULT_SETTINGS["browser_internet_enabled"] is False)
with mock.patch.dict(_cs_test.settings, {"browser_internet_enabled": False}):
    _said = _navigate(SITE)
    check("off: an internet page is refused and the setting is named",
          _said.startswith("[browser error]") and "browser_internet_enabled" in _said, _said)
    check("off: a local dev server opens", "navigated to" in _navigate("http://127.0.0.1:5173/"))
    check("off: a link or redirect from a local page does not get out either", not _lets_through(SITE, page=True))
    check("off: the reason is on the page's error list", any("switched off" in e and SITE in e for e in _B._pageerrors),
          str(_B._pageerrors))
    _B._pageerrors.clear()
    check("off: a local page may load a library or an embedded frame from there",
          _lets_through(SITE + "three.js", page=False) and _lets_through(SITE, page=True, frame_parent=object()))
    check("off: the private network stays blocked for everything", not _lets_through("http://192.168.1.10/x.js", page=False))
with mock.patch.dict(_cs_test.settings, {"browser_internet_enabled": True}):
    check("on: internet pages open", "navigated to" in _navigate(SITE) and _lets_through(SITE, page=True))
    check("on: the private network stays blocked", "[browser error]" in _navigate("http://192.168.1.10/"))


class _Page:
    """A page whose server answers /away with a redirect, which no route guard sees."""
    def __init__(self, away):
        self.away, self.url = away, "about:blank"

    def goto(self, url, **_kw):
        self.url = self.away if url.endswith("/away") else url
        return SimpleNamespace(status=200)

    def inner_text(self, _sel):
        return "SECRET" if self.url == self.away else "local"

    def click(self, _sel, **_kw):
        self.url = self.away

    def wait_for_load_state(self, *_a, **_kw):
        pass


def _act(page, **args) -> str:
    _B._blocked_navigations.set({})
    with mock.patch.multiple(_B, _ensure_page=lambda: page, _set_raf_paused=lambda *_a: None,
                             _arm_idle_timer=lambda *_a: None):
        return _B._dispatch(args, None)


for _what, _away in (("the internet", SITE), ("the private network", "http://192.168.1.10/"),
                     ("HiveMind itself", "http://127.0.0.1:8001/settings")):
    with mock.patch.dict(_cs_test.settings, {"browser_internet_enabled": False, "server_port": 8001}):
        _p = _Page(_away)
        _went = _act(_p, action="navigate", url="http://127.0.0.1:5173/away")
        check(f"a redirect to {_what} shows nothing", "SECRET" not in _went and "[browser error]" in _went
              and _p.url == "about:blank", _went)
        _p = _Page(_away)
        _act(_p, action="navigate", url="http://127.0.0.1:5173/")
        _went = _act(_p, action="click", selector="a")
        check(f"a click that ends in {_what} shows nothing", "SECRET" not in _went and _p.url == "about:blank", _went)
        _p.url = _away   # the page went there by itself between two actions
        check(f"a page that went to {_what} by itself is not read", "SECRET" not in _act(_p, action="snapshot"))
_p = _Page(SITE)
_act(_p, action="navigate", url="http://127.0.0.1:5173/")
check("a page that stays local works as before", "local" in _act(_p, action="snapshot"))


def _real_browser() -> None:
    """Every way a page can follow a redirect to a port that is closed for it."""
    import http.server
    import threading
    try:
        from playwright.sync_api import Error, sync_playwright
        with sync_playwright() as pw:
            pw.chromium.launch().close()
    except (ImportError, Error) as exc:
        check("a real browser is available", os.environ.get("HIVEMIND_REQUIRE_PLAYWRIGHT") != "1", str(exc)[:80])
        return
    reached = []

    def serve(answer) -> int:
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                to, body = answer(self.path)
                self.send_response(302 if to else 200)
                self.send_header("Location", to) if to else None
                self.send_header("Content-Type", "text/javascript" if self.path == "/w.js" else "text/html")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *_a):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server.server_address[1]

    ask = "fetch('/away?%s').then(r => r.text()).catch(() => 'nothing')"
    pages = {"/ok": "<p>fine</p>", "/frame": "<p>page</p><iframe src='/away'></iframe>",
             "/w.js": ask % "w" + ".then(postMessage)",
             "/worker": "<p id=o>-</p><script>new Worker('/w.js').onmessage = e => o.textContent = e.data</script>"}
    closed = serve(lambda path: (reached.append(path), ("http://127.0.0.1:%d/ok" % dev if path == "/back" else "", "SECRET"))[1])
    dev = serve(lambda path: (pages.update(ws=1) if path == "/ws" else None) or (f"http://127.0.0.1:{closed}/secret" if path.startswith("/away") else
                              f"http://127.0.0.1:{closed}/back" if path == "/bounce" else f"http://127.0.0.1:{outside}/page" if path == "/out" else "/ok" if path == "/moved" else "",
                              pages.get(path, "")))

    outside = serve(lambda path: (reached.append(path), ("", "SECRET"))[1])  # stands for the internet
    guard = _B._guard_browser_url

    def off(url, *, page=False):
        return "internet pages are switched off" if page and f":{outside}/" in url else guard(url, page=page)

    def go(**args) -> str:
        try:
            return _B._dispatch(args, None)
        except Error as exc:
            return f"[browser error] {exc}"

    base = f"http://127.0.0.1:{dev}"
    try:
        with mock.patch.object(_B, "_internal_loopback_ports", lambda: frozenset({closed})):
            check("a redirect on the allowed server works", "fine" in go(action="navigate", url=base + "/moved"))
            said = go(action="navigate", url=base + "/away")
            check("a redirect to a closed port is not followed, and the reason is told", not reached and "reserved by HiveMind" in said, said[:300])
            check("localhost. is included in _unreachable_hosts", "MAP localhost.:" in _B._unreachable_hosts())
            go(action="navigate", url=base + "/bounce")
            check("nor one that would come back", not reached, repr(reached))
            for path in ("/frame", "/worker"):
                go(action="navigate", url=base + path)
                _B._page.wait_for_timeout(400)
            check("nor one in a frame or a worker", not reached, repr(reached))
            go(action="navigate", url=base + "/ok")
            page = _B._page
            with mock.patch.object(_B, "_guard_browser_url", off):
                page.evaluate("u => { location.href = u }", base + "/out")
                page.wait_for_timeout(300)
                said = go(action="snapshot")
            check("a redirect to the internet is stopped before it goes out, the open page stays",
                  not reached and "fine" in said and "switched off" in said, f"{reached} {said[:300]}")
            reached.clear()
            go(action="navigate", url=base + "/ok")
            said = go(action="evaluate", script=ask % "e", js=ask % "e")
            check("nor one that a script of the page asks for", not reached and "SECRET" not in said, f"{reached} {said[:200]}")
            socket = "new Promise(k => { const s = new WebSocket('ws://%s/ws'); s.onerror = s.onclose = () => k(1) })"
            page.evaluate(socket % f"127.0.0.1:{dev}")
            check("a WebSocket to the allowed server goes out", pages.pop("ws", 0))
            for host in ("127.0.0.1", "localhost", "127.0.0.2"):
                page.evaluate(socket % f"{host}:{closed}")
            page.evaluate("s => new Promise(k => { new Worker(URL.createObjectURL(new Blob([s + '.then(postMessage)']))).onmessage = k })",
                          socket % f"127.0.0.1:{closed}")
            check("a WebSocket to a closed port does not, from a worker neither", not reached, repr(reached))
            go(action="navigate", url=base + "/ok")
            page.evaluate("u => { location.href = u }", f"http://127.0.0.1:{closed}/")
            page.wait_for_timeout(200)
            said = go(action="snapshot")
            check("a page that goes to a closed port by itself stays where it is, the reason is told once",
                  not reached and "fine" in said and said.count("was blocked") == 1, f"{reached} {said[:300]}")
    finally:
        _B._dispatch({"action": "close"}, None)
        _B._pageerrors.clear()
        _B._console_msgs.clear()


_real_browser()


# ── 3. completion honesty with open blockers ────────────────────────────
def _tc(args) -> str:
    return asyncio.run(_inline_tool_task_complete(args, Path("."), None))


_passing_with_blocker = _tc({"status": {
    "completed": ["input steering in main.js"],
    "blockers": ["browser smoke blocked by harness"],
    "build_status": "passing",
}})
check("passing + open blocker is shown as tests_only",
      "Build: tests_only" in _passing_with_blocker, _passing_with_blocker)
check("tests_only carries the explicit verification note",
      "Verification: tests only" in _passing_with_blocker)
check("blocker text still appears",
      "browser smoke blocked by harness" in _passing_with_blocker)

_passing_clean = _tc({"status": {
    "completed": ["x"], "blockers": [], "build_status": "passing"}})
check("clean passing stays passing",
      "Build: passing" in _passing_clean
      and "Verification: tests only" not in _passing_clean)

_blocked = _tc({"status": {
    "completed": [], "blockers": ["missing key"], "build_status": "blocked"}})
check("blocked stays blocked (no downgrade)",
      "Build: blocked" in _blocked
      and "Verification: tests only" not in _blocked)

_checkpoint = _tc({
    "status": {"completed": ["a"], "blockers": ["b"], "build_status": "passing"},
    "more_work_remaining": True,
})
check("checkpoint keeps its marker, badge is still tests_only",
      _checkpoint.startswith("[task_complete: CHECKPOINT")
      and "Build: tests_only" in _checkpoint)

# ── 4. SwiftShader CPU guard: rAF pause/resume, close without launch, idle auto-close ─
import os as _os  # noqa: E402
import time as _time  # noqa: E402
from unittest import mock as _mock  # noqa: E402
import tools.browser as _tb  # noqa: E402

_ensure_called = []
_tb._reset_state()
with _mock.patch.object(_tb, "_ensure_page", side_effect=lambda: _ensure_called.append(1)):
    _close_res = _tb._dispatch({"action": "close"}, Path("."), None)
check("action='close' when already closed does not launch Chromium",
      _close_res == "[browser] closed" and not _ensure_called)


class _FakePage:
    def __init__(self):
        self.raf_calls = []

    def evaluate(self, expr, arg=None):
        if "__hmSetRafPaused" in expr:
            self.raf_calls.append(arg)
            return None
        return "ok"

    def inner_text(self, _sel):
        return "hello"


class _FakeBrowser:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class _FakePW:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


_fp = _FakePage()
_fb = _FakeBrowser()
_fpw = _FakePW()
_tb._browser = _fb
_tb._playwright = _fpw
_tb._page = _fp
_tb._raf_is_paused = True
try:
    with _mock.patch.dict(_os.environ, {"HIVEMIND_BROWSER_IDLE_CLOSE_S": "0"}, clear=False):
        _snap = _tb._dispatch({"action": "snapshot"}, Path("."), None)
    check("_dispatch unpauses rAF before action and pauses rAF in finally",
          _fp.raf_calls == [False, True] and _snap == "hello",
          f"raf_calls={_fp.raf_calls}")
    check("is_browser_open returns True while browser alive", _tb.is_browser_open())

    # Test idle-close timer closes mock browser automatically
    with _mock.patch.dict(_os.environ, {"HIVEMIND_BROWSER_IDLE_CLOSE_S": "0.12"}, clear=False):
        _tb._arm_idle_timer()
        _deadline = _time.monotonic() + 2.0
        while _tb.is_browser_open() and _time.monotonic() < _deadline:
            _time.sleep(0.05)
    check("idle auto-close terminates mock browser and resets state",
          _fb.closed and _fpw.stopped and not _tb.is_browser_open())
finally:
    _tb._cancel_idle_timer()
    _tb._reset_state()


# A new browser has no page: its empty result must not look like one of the page the model opened before
_fp_blank = _FakePage()
_fp_blank.url = "about:blank"
with _mock.patch.object(_tb, "_ensure_page", return_value=_fp_blank):
    _blank = [_tb._dispatch({"action": a, "js": "1", "selector": "b"}, Path("."), None)
              for a in ("evaluate", "snapshot", "screenshot", "click", "console")]
    _fp_blank.url = "http://127.0.0.1:1/index.html"
    _opened = _tb._dispatch({"action": "evaluate", "js": "1"}, Path("."), None)
_tb._reset_state()
check("without an open page every action says to navigate first",
      all(r.startswith("[browser error] no page is open") and "navigate" in r for r in _blank), str(_blank))
check("with an open page evaluate runs", _opened.endswith("ok"), _opened)
check("the browser outlasts the thinking of a local model", _tb._DEFAULT_IDLE_CLOSE_S >= 300)

# Generation guard prevents stale idle shutdown from closing a newer browser
_fb2 = _FakeBrowser()
_fpw2 = _FakePW()
_fp2 = _FakePage()
_tb._browser = _fb2
_tb._playwright = _fpw2
_tb._page = _fp2
try:
    _old_gen = _tb._get_browser_gen()
    with _tb._idle_lock:
        _tb._last_activity_ts = _time.monotonic() - 999.0
    _tb._shutdown_if_idle(0.1, gen=_old_gen - 1)
    check("stale gen does NOT close newer browser instance",
          not _fb2.closed and _tb.is_browser_open())
finally:
    _tb._cancel_idle_timer()
    _tb._reset_state()

# _pw_exc includes Playwright Error when playwright is installed
_exc_tuple = _tb._pw_exc()
check("_pw_exc returns tuple including RuntimeError and OSError",
      isinstance(_exc_tuple, tuple) and RuntimeError in _exc_tuple and OSError in _exc_tuple)
try:
    from playwright.sync_api import Error as _PwErr
    check("_pw_exc includes playwright.sync_api.Error", _PwErr in _exc_tuple)
except ImportError:
    check("_pw_exc skips Playwright Error when package absent", True)

sys.exit(h.finish("browser_local_and_honesty"))
