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
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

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
check("private LAN IP still blocked",
      _guard_browser_url("http://192.168.1.10/") is not None)
check("10.x LAN IP still blocked",
      _guard_browser_url("http://10.0.0.5:8000/") is not None)
check("link-local metadata IP still blocked",
      _guard_browser_url("http://169.254.169.254/") is not None)
check("file:// stays blocked",
      _guard_browser_url("file:///C:/Windows/win.ini") is not None)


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

sys.exit(h.finish("browser_local_and_honesty"))
