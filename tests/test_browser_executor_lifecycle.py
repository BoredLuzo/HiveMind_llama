# -*- coding: utf-8 -*-
"""Behavior tests for the Playwright executor / page lifecycle of tools/browser.py.

Covers the guards around the single browser thread and the page setup:
  1. _retire_stalled_executor(expected_exec=...): a hard timeout replaces the
     single-worker executor; a stale expected_exec (another call already retired it)
     is a no-op; a failing shutdown never blocks the replacement.
  2. browser_tool(): only the 65 s timeout retires the executor - ordinary errors
     are reported and leave the executor alone.
  3. _set_raf_paused(): every frame is told, a dead frame does not stop the others,
     the paused flag only flips when at least one frame accepted the call.
  4. _close_unexpected_popup(): popups opened by the page are closed, the main page
     never is, and a failing close is swallowed.
  5. _ensure_page(): route guard + popup handler are wired on the browser context
     (page fallback without a context), a closed page is relaunched, and failed
     launches / failed page setups release the browser and Playwright.

Offline: Playwright, browser, context and page are fakes - nothing is launched.

Run: python tests/test_browser_executor_lifecycle.py
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import tools.browser as _tb  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


class _Exec:
    """Executor fake: records shutdown() calls, optionally raises there."""

    def __init__(self, name: str, error: BaseException | None = None):
        self.name = name
        self.shutdown_calls: list[dict] = []
        self.error = error

    def shutdown(self, **kwargs):
        self.shutdown_calls.append(dict(kwargs))
        if self.error is not None:
            raise self.error


def _drain_new_executor():
    """Shut the replacement executor a retirement created (it never ran a task)."""
    _tb._BROWSER_EXECUTOR.shutdown(wait=False)


# ── 1. _retire_stalled_executor ──────────────────────────────────────────────────────────────
_old = _Exec("stalled")
_gen_before = _tb._browser_gen
_tb._page = SimpleNamespace()                 # pretend a page is attached
with mock.patch.object(_tb, "_BROWSER_EXECUTOR", _old), \
     mock.patch.object(_tb, "_cancel_idle_timer") as _cit, \
     mock.patch.object(_tb, "_stop_file_server") as _sfs:
    _tb._retire_stalled_executor()
    _new = _tb._BROWSER_EXECUTOR
    check("1a retirement replaces the executor", _new is not _old and _new is not None)
    check("1b old executor: shutdown(wait=False, cancel_futures=True)",
          _old.shutdown_calls == [{"wait": False, "cancel_futures": True}], str(_old.shutdown_calls))
    check("1c replacement is again a single browser worker",
          isinstance(_new, concurrent.futures.ThreadPoolExecutor)
          and _new._max_workers == 1 and _new._thread_name_prefix == "hivemind-browser")
    check("1d retirement drops the page and bumps the browser generation",
          _tb._page is None and _tb._browser_gen == _gen_before + 1)
    check("1e idle timer, file server and state reset run with the retirement",
          _cit.call_count == 1 and _sfs.call_count == 1)
    _drain_new_executor()

    # expected_exec == the current executor: still a replacement
    _cur = _Exec("current")
    _tb._BROWSER_EXECUTOR = _cur
    _tb._retire_stalled_executor(expected_exec=_cur)
    check("1f expected_exec matching the current executor retires it",
          _tb._BROWSER_EXECUTOR is not _cur and len(_cur.shutdown_calls) == 1)
    _drain_new_executor()

    # stale expected_exec: another caller already retired the executor -> no-op
    _cur2 = _Exec("current-2")
    _tb._BROWSER_EXECUTOR = _cur2
    _cit.reset_mock()
    _sfs.reset_mock()
    _tb._retire_stalled_executor(expected_exec=_old)
    check("1g stale expected_exec leaves the executor untouched",
          _tb._BROWSER_EXECUTOR is _cur2 and _cur2.shutdown_calls == [])
    check("1h stale expected_exec skips the cleanup helpers",
          _cit.call_count == 0 and _sfs.call_count == 0)

    # expected_exec=None always retires (explicit, unconditional call)
    _tb._retire_stalled_executor(expected_exec=None)
    check("1i expected_exec=None retires unconditionally",
          _tb._BROWSER_EXECUTOR is not _cur2 and len(_cur2.shutdown_calls) == 1)
    _drain_new_executor()

    # a shutdown error is logged and swallowed; cleanup still runs
    _broken = _Exec("broken", error=RuntimeError("cannot shutdown"))
    _tb._BROWSER_EXECUTOR = _broken
    _cit.reset_mock()
    _tb._retire_stalled_executor()
    check("1j a failing old shutdown never blocks the replacement or the cleanup",
          _tb._BROWSER_EXECUTOR is not _broken and _cit.call_count == 1)
    _drain_new_executor()
_tb._reset_state()


# ── 2. browser_tool: only the hard timeout retires the executor ─────────────────────────────
def _timeout_wait_for(awaitable, timeout=None):
    if isinstance(awaitable, concurrent.futures.Future) or hasattr(awaitable, "cancel"):
        awaitable.cancel()                     # asyncio future from run_in_executor
    else:
        awaitable.close()                      # coroutine: never awaited, silence the warning
    raise TimeoutError()


class _SubmitExec:
    def __init__(self):
        self.submitted = 0

    def submit(self, fn, *args):
        self.submitted += 1
        return concurrent.futures.Future()     # never resolves


_fake_exec = _SubmitExec()
with mock.patch.object(_tb, "_BROWSER_EXECUTOR", _fake_exec), \
     mock.patch.object(_tb.asyncio, "wait_for", new=_timeout_wait_for), \
     mock.patch.object(_tb, "_retire_stalled_executor") as _retire:
    _out = asyncio.run(_tb.browser_tool({"action": "snapshot"}, Path("."), None))
check("2a hard timeout reports the 65s browser error",
      _out == "[browser error] browser action timed out after 65s", _out)
check("2b hard timeout retires exactly the executor the call was queued on",
      _retire.call_count == 1 and _retire.call_args.kwargs == {"expected_exec": _fake_exec})
check("2c the action was submitted once before the timeout",
      _fake_exec.submitted == 1)

async def _run_dispatch(result=None, error=None):
    """browser_tool() with _dispatch_on_executor replaced (real executor thread)."""
    def _fake(args, workspace, workspace_lock=None):
        if error is not None:
            raise error
        return result
    with mock.patch.object(_tb, "_dispatch_on_executor", new=_fake), \
         mock.patch.object(_tb, "_retire_stalled_executor") as _retire:
        out = await _tb.browser_tool({"action": "x"}, Path("."), None)
    return out, _retire.call_count


_out, _n = asyncio.run(_run_dispatch(result="[browser] ok"))
check("2d a normal result passes through and keeps the executor", _out == "[browser] ok" and _n == 0)
_out, _n = asyncio.run(_run_dispatch(error=RuntimeError("engine vanished")))
check("2e a RuntimeError is reported as a browser error without retiring",
      _out == "[browser error] engine vanished" and _n == 0, _out)
_out, _n = asyncio.run(_run_dispatch(error=ValueError("bad action")))
check("2f any other error is reported with its type and keeps the executor",
      _out == "[browser error] ValueError: bad action" and _n == 0, _out)


# ── 3. _set_raf_paused across frames ─────────────────────────────────────────────────────────
class _Frame:
    def __init__(self, error: BaseException | None = None):
        self.calls: list[tuple[str, bool]] = []
        self.error = error

    def evaluate(self, script, arg):
        if self.error is not None:
            raise self.error
        self.calls.append((script, arg))


_f_ok = _Frame()
_f_dead = _Frame(error=RuntimeError("Execution context was destroyed"))
_f_ok2 = _Frame()
_page = SimpleNamespace(frames=[_f_ok, _f_dead, _f_ok2])
_tb._raf_is_paused = False
_tb._set_raf_paused(_page, True)
check("3a pause reaches every live frame exactly once",
      len(_f_ok.calls) == 1 and len(_f_ok2.calls) == 1 and _f_dead.calls == [])
check("3b the init script hook is called with a real bool",
      all("__hmSetRafPaused" in s and a is True for s, a in _f_ok.calls + _f_ok2.calls))
check("3c paused flag flips when at least one frame accepted the call", _tb._raf_is_paused is True)
_tb._set_raf_paused(_page, False)
check("3d resume reaches the same frames", [a for _, a in _f_ok.calls] == [True, False]
      and [a for _, a in _f_ok2.calls] == [True, False])
check("3e paused flag follows the resume", _tb._raf_is_paused is False)

_tb._raf_is_paused = True
_tb._set_raf_paused(SimpleNamespace(frames=[_Frame(error=OSError("gone"))]), False)
check("3f no frame reachable: the paused flag keeps its last known value", _tb._raf_is_paused is True)
_tb._set_raf_paused(None, False)
check("3g page=None is a no-op", _tb._raf_is_paused is True)

_single = _Frame()
_tb._set_raf_paused(SimpleNamespace(frames=[], evaluate=_single.evaluate), False)
check("3h a page without a frame list is told directly",
      len(_single.calls) == 1 and _single.calls[0][1] is False and _tb._raf_is_paused is False)
_plain = _Frame()
_tb._set_raf_paused(SimpleNamespace(evaluate=_plain.evaluate), True)
check("3i a page without a frames attribute is told directly", _plain.calls[0][1] is True)
_tb._raf_is_paused = False


# ── 4. _close_unexpected_popup ───────────────────────────────────────────────────────────────
class _Popup:
    def __init__(self, error: BaseException | None = None):
        self.closed = 0
        self.error = error

    def close(self):
        if self.error is not None:
            raise self.error
        self.closed += 1


_main = _Popup()
_tb._page = _main
_pop = _Popup()
_tb._close_unexpected_popup(_pop)
check("4a a popup opened by the page is closed", _pop.closed == 1)
_tb._close_unexpected_popup(_main)
check("4b the main page itself is never closed by the popup handler", _main.closed == 0)
_tb._close_unexpected_popup(None)
check("4c None is ignored", _main.closed == 0)
_tb._close_unexpected_popup(_Popup(error=RuntimeError("Target closed")))
check("4d a failing popup close is swallowed", True)
_tb._page = None


# ── 5. _ensure_page wiring with a fake Playwright ────────────────────────────────────────────
class _Ctx:
    def __init__(self):
        self.routes: list = []
        self.handlers: dict = {}

    def route(self, pattern, handler):
        self.routes.append((pattern, handler))

    def on(self, event, handler):
        self.handlers[event] = handler


class _Page:
    def __init__(self, ctx):
        self.context = ctx
        self.handlers: dict = {}
        self.init_scripts: list = []
        self.routes: list = []
        self.is_closed_flag = False

    def add_init_script(self, script):
        self.init_scripts.append(script)

    def route(self, pattern, handler):
        self.routes.append((pattern, handler))

    def on(self, event, handler):
        self.handlers[event] = handler

    def is_closed(self):
        return self.is_closed_flag


class _Browser:
    def __init__(self, with_ctx=True, fail_new_page=False):
        self.with_ctx = with_ctx
        self.fail_new_page = fail_new_page
        self.pages: list[_Page] = []
        self.closed = 0

    def new_page(self):
        if self.fail_new_page:
            raise RuntimeError("new_page failed")
        page = _Page(_Ctx() if self.with_ctx else None)
        self.pages.append(page)
        return page

    def new_browser_cdp_session(self):
        self.hops = SimpleNamespace(handlers={}, sent=[])
        self.hops.on = self.hops.handlers.__setitem__
        self.hops.send = lambda method, params: self.hops.sent.append(method)
        return self.hops

    def close(self):
        self.closed += 1


class _Pw:
    def __init__(self, browsers, launch_errors=()):
        self.chromium = self
        self._browsers = list(browsers)
        self._launch_errors = list(launch_errors)
        self.launches: list[dict] = []
        self.stopped = 0

    def launch(self, **kwargs):
        self.launches.append(dict(kwargs))
        if self._launch_errors:
            raise self._launch_errors.pop(0)
        return self._browsers.pop(0)

    def stop(self):
        self.stopped += 1


def _fake_playwright(pw: _Pw) -> dict:
    mod = SimpleNamespace(sync_playwright=lambda: SimpleNamespace(start=lambda: pw),
                          Error=type("FakePlaywrightError", (Exception,), {}))
    return {"playwright.sync_api": mod}


_tb._reset_state()
_br1, _br2 = _Browser(), _Browser()
_pw = _Pw([_br1, _br2])
with mock.patch.dict(sys.modules, _fake_playwright(_pw)):
    _page1 = _tb._ensure_page()
    _ctx1 = _page1.context
    check("5a _ensure_page returns the page and remembers it", _page1 is _tb._page)
    check("5b launch is headless with the CPU / SwiftShader args",
          _pw.launches == [{"headless": True, "args": [
              "--disable-gpu", "--disable-gpu-compositing", "--mute-audio",
              "--disable-dev-shm-usage", _tb._unreachable_hosts()]}], str(_pw.launches))
    check("5c the route guard is wired on the browser context",
          _ctx1.routes == [("**/*", _tb._apply_route_guard)])
    check("5c2 every request of the browser is checked before it is sent",
          "Fetch.requestPaused" in _br1.hops.handlers and _br1.hops.sent == ["Fetch.enable"])
    check("5d the popup handler is registered on the context 'page' event",
          _ctx1.handlers.get("page") is _tb._close_unexpected_popup)
    check("5e console / pageerror listeners and the rAF init script are attached",
          "console" in _page1.handlers and "pageerror" in _page1.handlers
          and len(_page1.init_scripts) == 1 and "__hmSetRafPaused" in _page1.init_scripts[0])

    _popup = _Popup()
    _ctx1.handlers["page"](_popup)
    _ctx1.handlers["page"](_page1)
    check("5f the registered handler closes a new page but not the main page",
          _popup.closed == 1 and _page1.is_closed_flag is False)

    _check_page = _tb._ensure_page()
    check("5g a live page is reused (no second launch)",
          _check_page is _page1 and len(_pw.launches) == 1)

    _page1.is_closed_flag = True
    _page2 = _tb._ensure_page()
    check("5h a closed page triggers a relaunch: old browser closed, old Playwright stopped",
          _page2 is not _page1 and len(_pw.launches) == 2 and _br1.closed == 1
          and _pw.stopped == 1 and _tb._browser is _br2)
_tb._reset_state()

# no browser context available: the page itself gets the route guard, no popup handler
_pw = _Pw([_Browser(with_ctx=False)])
with mock.patch.dict(sys.modules, _fake_playwright(_pw)):
    _page3 = _tb._ensure_page()
    check("5i without a context the page routes the guard itself and no 'page' handler is wired",
          _page3.context is None and _tb._page is _page3
          and _page3.routes == [("**/*", _tb._apply_route_guard)]
          and "page" not in _page3.handlers)
_tb._reset_state()

# missing browser build: retry with the full chromium channel
_pw = _Pw([_Browser()], launch_errors=[RuntimeError(
    "Executable doesn't exist at C:\\...\\chromium_headless_shell-1248")])
with mock.patch.dict(sys.modules, _fake_playwright(_pw)):
    _tb._ensure_page()
    check("5j 'Executable doesn't exist' retries with channel=chromium",
          len(_pw.launches) == 2 and _pw.launches[1].get("channel") == "chromium"
          and "channel" not in _pw.launches[0], str(_pw.launches))
_tb._reset_state()

# both launches fail: readable hint, Playwright stopped
_pw = _Pw([], launch_errors=[RuntimeError("Executable doesn't exist at x"),
                             RuntimeError("fallback missing too")])
with mock.patch.dict(sys.modules, _fake_playwright(_pw)):
    try:
        _tb._ensure_page()
        _hint = ""
    except RuntimeError as _exc:
        _hint = str(_exc)
    check("5k both launches fail: hint names the fix, nothing is left running",
          "playwright install chromium" in _hint and _tb._browser is None
          and _tb._playwright is None and _pw.stopped == 1, _hint[:120])
_tb._reset_state()

# an unrelated launch error is re-raised as is (no blind retry)
_pw = _Pw([], launch_errors=[RuntimeError("sandbox not available")])
with mock.patch.dict(sys.modules, _fake_playwright(_pw)):
    try:
        _tb._ensure_page()
        _msg = ""
    except RuntimeError as _exc:
        _msg = str(_exc)
    check("5l other launch errors are re-raised without a retry and release Playwright",
          _msg == "sandbox not available" and len(_pw.launches) == 1 and _pw.stopped == 1)
_tb._reset_state()

# page setup fails after a successful launch: browser and Playwright are released
_brk = _Browser(fail_new_page=True)
_pw = _Pw([_brk])
with mock.patch.dict(sys.modules, _fake_playwright(_pw)):
    try:
        _tb._ensure_page()
        _failed = False
    except RuntimeError:
        _failed = True
    check("5m a failing page setup closes the browser and stops Playwright",
          _failed and _brk.closed == 1 and _pw.stopped == 1
          and _tb._page is None and _tb._browser is None and _tb._playwright is None)
_tb._reset_state()

sys.exit(h.finish("browser_executor_lifecycle"))
