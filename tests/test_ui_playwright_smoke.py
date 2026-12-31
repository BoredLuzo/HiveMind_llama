"""Headless Chromium Playwright UI smoke tests for modularized HiveMind web UI.

Covers boot cleanliness across all static/js/*.js modules, tab switching,
unclipped sidebar planner effort dropdown, model profiles modal, advanced
settings drawer + Ctrl+K feature search, live SSE stream + sticky scroll,
run-journal reattach tailing, and chat switch / newChat isolation.

Run: python tests/test_ui_playwright_smoke.py
Exit 0 = all pass (or explicit skip when Playwright/Chromium is unavailable), Exit 1 = failure.
"""
from __future__ import annotations

import http.server
import json
import mimetypes
import re
import os
import socketserver
import sys
import threading
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.ui_sources import ui_js_files  # noqa: E402


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _build_api_payloads() -> dict:
    models_payload = {
        "models": ["demo:7b", "coder:14b"],
        "default": "demo:7b",
        "vision_preprocessing_allowlist": [],
        "profiles": [
            {
                "name": "demo:7b",
                "source": "shipped",
                "thinking": True,
                "reasoning_mode": "effort",
                "reasoning_levels": ["none", "low", "medium", "high", "max"],
                "reasoning_effort": "medium",
                "vision": False,
                "tool_call": True,
            },
            {
                "name": "coder:14b",
                "source": "shipped",
                "thinking": True,
                "reasoning_mode": "effort",
                "reasoning_levels": ["none", "low", "medium", "high"],
                "reasoning_effort": "medium",
                "vision": False,
                "tool_call": True,
            },
        ],
    }

    settings_payload = {
        "mode": "code_duo",
        "max_iterations": 2,
        "ui_thinking_blocks": "closed",
        "workspace": "C:/smoke/default-ws",
        "active_preset": "",
        "constraint_mode": True,
        "smart_preload_enabled": False,
        "chat_autosave_enabled": False,
        "image_uploads_persistent": False,
        "duo_pair": "coder:14b+demo:7b",
        "duo_tool_rounds": 50,
        "duo_coder_tool_tier": "core",
        "duo_planner_model": "demo:7b",
        "duo_coder_model": "coder:14b",
        "duo_critic_model": "demo:7b",
        "duo_planner_enabled": True,
        "reasoning_effort": "auto",
        "planner_reasoning_effort": "auto",
        "agents": {
            "analyst": {"model": "demo:7b", "num_ctx": 8192, "temperature": 0.4, "num_predict": 2048},
            "refiner": {"model": "demo:7b", "num_ctx": 8192, "temperature": 0.4, "num_predict": 2048},
            "critic": {"model": "demo:7b", "num_ctx": 8192, "temperature": 0.2, "num_predict": 2048},
            "synthesizer": {"model": "demo:7b", "num_ctx": 8192, "temperature": 0.3, "num_predict": 2048},
            "direct": {"model": "demo:7b", "num_ctx": 8192, "temperature": 0.5, "num_predict": 2048},
            "judge": {"model": "demo:7b", "num_ctx": 4096, "temperature": 0.1, "num_predict": 512},
        },
        "tts": {"enabled": False},
        "stt": {"enabled": False},
    }

    schema_payload = {
        "ok": True,
        "settings_rev": 1,
        "groups": ["duo", "runtime"],
        "entries": [
            {
                "key": "duo_run_timeout_seconds",
                "group": "duo",
                "type": "int",
                "value": 900,
                "default": 900,
                "min": 60,
                "max": 3600,
                "apply_mode": "live",
                "description": "Wall-clock timeout for duo agentic runs.",
            },
            {
                "key": "duo_ubatch",
                "group": "runtime",
                "type": "int",
                "value": 512,
                "default": 512,
                "choices": [256, 512, 1024],
                "apply_mode": "next_load",
                "description": "Micro-batch size used during prompt prefill.",
            },
            {
                "key": "smart_preload_enabled",
                "group": "runtime",
                "type": "bool",
                "value": False,
                "default": False,
                "apply_mode": "live",
                "description": "Preload pipeline models ahead of stage handoffs.",
            },
        ],
    }

    chats_list = [
        {
            "id": "chat-a",
            "title": "Chat A Initial",
            "preview": "Previous chat A",
            "msg_count": 2,
            "tokens": 120,
            "bytes": 512,
            "updated_at": "2026-11-23T12:00:00",
            "interrupted": False,
        },
        {
            "id": "chat-b",
            "title": "Chat B Workspace Check",
            "preview": "Alpha from Chat B",
            "msg_count": 2,
            "tokens": 240,
            "bytes": 640,
            "updated_at": "2026-11-23T13:00:00",
            "interrupted": False,
        },
    ]

    chat_details = {
        "chat-a": {
            "id": "chat-a",
            "title": "Chat A Initial",
            "workspace": "C:/ws/chat-a",
            "rev": 1,
            "messages": [
                {"role": "user", "content": "Hello Chat A"},
                {"role": "assistant", "agent": "direct", "content": "Response from Chat A"},
            ],
        },
        "chat-b": {
            "id": "chat-b",
            "title": "Chat B Workspace Check",
            "workspace": "C:/ws/chat-b",
            "rev": 2,
            "messages": [
                {"role": "user", "content": "Open Chat B workspace"},
                {"role": "assistant", "agent": "direct", "content": "Alpha from Chat B verified."},
            ],
        },
    }

    profile_map = {
        "demo:7b": {
            "ok": True,
            "model": "demo:7b",
            "source": "shipped",
            "profile": {
                "model": "demo:7b",
                "reasoning": "on",
                "moe": False,
                "num_ctx": 16384,
                "kv_cache_type": "q4_0",
                "capabilities": {"thinking": True, "vision": False, "tool_call": True},
            },
            "gguf": {},
            "file": "demo_7b.json",
        },
        "coder:14b": {
            "ok": True,
            "model": "coder:14b",
            "source": "shipped",
            "profile": {
                "model": "coder:14b",
                "reasoning": "on",
                "moe": False,
                "num_ctx": 32768,
                "kv_cache_type": "q8_0",
                "capabilities": {"thinking": True, "vision": False, "tool_call": True},
            },
            "gguf": {},
            "file": "coder_14b.json",
        },
    }

    return {
        "models": models_payload,
        "settings": settings_payload,
        "schema": schema_payload,
        "chats_list": chats_list,
        "chat_details": chat_details,
        "profiles": profile_map,
    }


def _make_handler(
    payloads: dict,
    requested_paths: list[str],
    unexpected_routes: list[str],
    lock: threading.Lock,
):
    class SmokeHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:
            return

        def _send_bytes(self, status: int, content_type: str, data: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, obj: object, status: int = 200) -> None:
            self._send_bytes(status, "application/json; charset=utf-8", json.dumps(obj).encode("utf-8"))

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length", "0") or "0")
            return self.rfile.read(length) if length > 0 else b""

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            with lock:
                requested_paths.append(path)

            if path == "/" or path == "/index.html":
                data = (ROOT / "index.html").read_bytes()
                self._send_bytes(200, "text/html; charset=utf-8", data)
                return

            if path.startswith("/static/"):
                rel = urllib.parse.unquote(path.lstrip("/"))
                target = (ROOT / rel).resolve()
                static_root = (ROOT / "static").resolve()
                if static_root not in target.parents or not target.is_file():
                    self._send_bytes(404, "text/plain; charset=utf-8", b"Not found")
                    return
                ctype, _ = mimetypes.guess_type(str(target))
                if target.suffix == ".js":
                    ctype = "application/javascript; charset=utf-8"
                elif target.suffix == ".css":
                    ctype = "text/css; charset=utf-8"
                elif not ctype:
                    ctype = "application/octet-stream"
                self._send_bytes(200, ctype, target.read_bytes())
                return

            if path == "/favicon.ico":
                self._send_bytes(204, "image/x-icon", b"")
                return

            if path == "/models":
                self._send_json(payloads["models"])
                return

            if path.startswith("/models/profile/"):
                model_name = urllib.parse.unquote(path[len("/models/profile/"):])
                prof = payloads["profiles"].get(model_name) or payloads["profiles"]["demo:7b"]
                self._send_json(prof)
                return

            if path == "/settings":
                self._send_json(payloads["settings"])
                return

            if path == "/settings/schema":
                self._send_json(payloads["schema"])
                return

            if path in ("/automap/current", "/agents/map"):
                self._send_json({
                    "assignments": {
                        "analyst": {"model": "demo:7b", "display": "demo:7b", "tags": ["thinking"], "vision": False, "thinking": True},
                        "refiner": {"model": "demo:7b", "display": "demo:7b", "tags": ["thinking"], "vision": False, "thinking": True},
                        "critic": {"model": "demo:7b", "display": "demo:7b", "tags": ["thinking"], "vision": False, "thinking": True},
                        "synthesizer": {"model": "demo:7b", "display": "demo:7b", "tags": ["thinking"], "vision": False, "thinking": True},
                        "direct": {"model": "demo:7b", "display": "demo:7b", "tags": ["thinking"], "vision": False, "thinking": True},
                        "judge": {"model": "demo:7b", "display": "demo:7b", "tags": [], "vision": False, "thinking": False},
                    }
                })
                return

            if path == "/presets":
                self._send_json(payloads.setdefault("presets", {}))
                return

            if path == "/presets/active":
                self._send_json({"name": "", "dirty": False})
                return

            if path == "/presets/prompt-roles":
                self._send_json({"roles": ["direct", "duo_coder", "duo_planner"]})
                return

            if path == "/memory":
                self._send_json({"memories": []})
                return

            if path == "/vision/config":
                self._send_json({"vision_model": "", "mode": "auto"})
                return

            if path == "/special_agents":
                self._send_json({"intent_agent": {}, "soul_evolve_agent": {}})
                return

            if path == "/soul/status":
                self._send_json({"use_learned": False, "learned": {}})
                return

            if path == "/soul/current":
                self._send_json({"text": "Default soul prompt for smoke test."})
                return

            if path in ("/soul/history", "/soul/insights", "/soul/learned"):
                self._send_json({"items": [], "skills": [], "insights": [], "total": 0})
                return

            if path == "/soul/token-stats":
                self._send_json({"stats": {}, "runs": []})
                return

            if path == "/skills":
                self._send_json({"skills": []})
                return

            if path == "/chats":
                self._send_json({"chats": payloads["chats_list"]})
                return

            if path.startswith("/chats/") and path != "/chats/search":
                cid = urllib.parse.unquote(path[len("/chats/"):])
                chat = payloads["chat_details"].get(cid)
                if chat:
                    self._send_json(chat)
                else:
                    self._send_json({"error": "not found"}, status=404)
                return

            if path.startswith("/pause-state/"):
                self._send_json({"paused": False, "state": "idle"})
                return

            if path == "/automations":
                self._send_json({"automations": [], "capabilities": {"scheduler": True}})
                return

            if path == "/mcp/servers":
                self._send_json({"enabled": False, "servers": []})
                return

            if path in ("/vram/status", "/models/vram"):
                self._send_json({
                    "budget_gb": 16.0,
                    "detected_vram_gb": 16.0,
                    "free_gb": 12.0,
                    "models": [{"name": "demo:7b", "vram_gb": 4.0, "total_gb": 4.0, "from_lookup": True}],
                })
                return

            if path == "/vram/budget":
                self._send_json({"budget_gb": 16.0})
                return

            if path == "/vram/table":
                self._send_json({"models": {"demo:7b": {"vram_gb": 4.0}, "coder:14b": {"vram_gb": 9.0}}})
                return

            if path == "/models/available":
                self._send_json({"models": ["demo:7b", "coder:14b"]})
                return

            if path == "/model_configs/base":
                self._send_json({"models": {"demo:7b": {"num_ctx": 16384}, "coder:14b": {"num_ctx": 32768}}})
                return

            if path == "/model_configs/learned":
                self._send_json({"models": {}})
                return

            if path in ("/websearch/status", "/lsp/status", "/gateway/status", "/tts/status", "/stt/status"):
                self._send_json({"ok": True, "available": False, "running": False})
                return

            if path == "/tts/voices":
                self._send_json({"voices": ["juno", "cosette"]})
                return

            if path == "/prefetch/stats":
                self._send_json({"prefetch_lead_seconds": 8.0, "runs_logged": 0, "agents": {}})
                return

            if path == "/models/ready":
                self._send_json({"problems": payloads.get("problems", {})})
                return

            if path == "/run/preflight":
                self._send_json({"problems": payloads.get("preflight", [])})
                return

            if path == "/run/journal":
                qs = urllib.parse.parse_qs(parsed.query)
                rid = (qs.get("run_id") or [""])[0]
                if rid == "smoke-reattach-1":
                    self._send_json({
                        "active": True,
                        "run_id": "smoke-reattach-1",
                        "done": True,
                        "aborted": False,
                        "n": 3,
                        "frames": [
                            'data: {"type": "agent", "content": "direct", "model": "demo:7b", "role": "Direct"}\n\n',
                            'data: {"type": "token", "content": "Reattached frame ok"}\n\n',
                            'data: {"type": "done"}\n\n',
                        ],
                    })
                else:
                    run = payloads.get("journal") or {"active": False}
                    base = run.get("base", 0)
                    after = max(0, int((qs.get("after") or ["0"])[0]) - base)
                    self._send_json({**run, "frames": run.get("frames", [])[after:], "n": base + len(run.get("frames", []))})
                return

            if path.startswith("/approval/pending/"):
                self._send_json({"active": False})
                return

            if path == "/workspace/placeholder":
                self._send_json({"count": 0, "files": []})
                return

            if path == "/git/checkpoints":
                self._send_json({"ok": True, "checkpoints": []})
                return

            if path == "/git/status":
                self._send_json({"has_credentials": False, "repo_valid": True, "branch": "main",
                                 "branches": ["main"], "workspace_remote": "https://github.com/demo/app.git",
                                 "config": {}})
                return

            if path == "/vram/log":
                self._send_json({"log": ""})
                return

            if path.startswith("/model_configs/"):
                self._send_json({"ok": True, "defaults": {}, "entries": [], "models": {}})
                return

            with lock:
                unexpected_routes.append(f"GET {path}")
            self._send_json({"error": f"unmocked route: GET {path}"}, status=404)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            body = self._read_body()
            with lock:
                requested_paths.append(f"POST {path}")

            if path == "/vram/budget":
                data = json.loads(body or b"{}")
                self._send_json({"ok": True, "vram_budget_gb": data.get("vram_budget_gb", 16.0)})
                return

            if path.startswith("/presets/"):
                pname = urllib.parse.unquote(path[len("/presets/"):]).strip()
                # Mirror the server snapshot closely enough for the Quick Start
                # test: the auto preset carries the settings just POSTed.
                payloads.setdefault("presets", {})[pname] = dict(payloads.get("saved") or {})
                self._send_json({"ok": True, "name": pname})
                return

            if path == "/stream":
                payloads["stream_body"] = json.loads(body or b"{}")
                events = [
                    {"type": "run_id", "run_id": "smoke-run-1"},
                    {"type": "complexity", "complexity": "direct", "mode": "direct"},
                    {"type": "agent", "content": "direct", "model": "demo:7b", "role": "Direct"},
                    {"type": "thinking_token", "content": "Analyzing smoke prompt step by step."},
                    {"type": "tool_call", "name": "read_file", "label": "app.js"},
                    {"type": "tool_result", "ok": True, "text": "148 lines read cleanly"},
                ]
                for idx in range(28):
                    events.append({
                        "type": "token",
                        "content": f"Paragraph {idx + 1}: Modularized UI stream line to ensure vertical overflow in chat container.\n\n",
                    })
                events.append({"type": "agent_done", "content": "direct", "ok": True})
                events.append({"type": "done"})

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                for ev in events:
                    line = ("data: " + json.dumps(ev) + "\n\n").encode("utf-8")
                    self.wfile.write(line)
                    self.wfile.flush()
                return

            if path == "/settings":
                payloads["saved"] = json.loads(body or b"{}")
                self._send_json({"ok": True, "settings_rev": 2})
                return

            if path in ("/memory/clear_session", "/chats/persist", "/abort", "/workspace/placeholder/clear"):
                self._send_json({"ok": True})
                return

            with lock:
                unexpected_routes.append(f"POST {path}")
            self._send_json({"error": f"unmocked route: POST {path}"}, status=404)

        def do_PUT(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            _ = self._read_body()
            with lock:
                unexpected_routes.append(f"PUT {parsed.path}")
            self._send_json({"error": f"unmocked route: PUT {parsed.path}"}, status=404)

        def do_DELETE(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            _ = self._read_body()
            with lock:
                unexpected_routes.append(f"DELETE {parsed.path}")
            self._send_json({"error": f"unmocked route: DELETE {parsed.path}"}, status=404)

    return SmokeHandler


def main() -> int:
    require_pw = os.environ.get("HIVEMIND_REQUIRE_PLAYWRIGHT") == "1"
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        if require_pw:
            print(f"FAIL: playwright not available while HIVEMIND_REQUIRE_PLAYWRIGHT=1 ({exc})")
            return 1
        print(f"SKIP: playwright not available ({exc})")
        return 0

    payloads = _build_api_payloads()
    lock = threading.Lock()
    requested_paths: list[str] = []
    unexpected_routes: list[str] = []
    handler_cls = _make_handler(payloads, requested_paths, unexpected_routes, lock)

    server = _ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    base_url = f"http://127.0.0.1:{port}"

    passed = 0
    failed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"  PASS {name}" + (f" ({detail})" if detail else ""))
        else:
            failed += 1
            print(f"  FAIL {name}" + (f" :: {detail}" if detail else ""))

    page_errors: list[str] = []
    console_errors: list[str] = []
    bad_responses: list[str] = []
    blocked_external: list[str] = []

    try:
        with sync_playwright() as p:
            browser = None
            context = None
            try:
                try:
                    browser = p.chromium.launch(headless=True, args=["--mute-audio"])
                except PlaywrightError as launch_exc:
                    err_msg = str(launch_exc)
                    if "Executable doesn't exist" in err_msg or "Please run" in err_msg:
                        if require_pw:
                            print(f"FAIL: Chromium binary missing while HIVEMIND_REQUIRE_PLAYWRIGHT=1 ({err_msg.splitlines()[0]})")
                            return 1
                        print(f"SKIP: Chromium binary missing ({err_msg.splitlines()[0]})")
                        return 0
                    raise

                context = browser.new_context(viewport={"width": 1366, "height": 900})
                page = context.new_page()

                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )
                page.on(
                    "response",
                    lambda resp: bad_responses.append(f"{resp.status} {resp.url}") if resp.status >= 400 else None,
                )

                # Keep smoke runs deterministic offline: allow localhost/data/blob,
                # return empty CSS only for Google Fonts, abort anything else.
                def _route_filter(route):
                    url = route.request.url
                    if url.startswith((base_url, "data:", "blob:")):
                        route.continue_()
                        return
                    host = urllib.parse.urlparse(url).netloc.lower()
                    if host in ("fonts.googleapis.com", "fonts.gstatic.com"):
                        route.fulfill(status=200, content_type="text/css", body="")
                        return
                    blocked_external.append(url)
                    route.abort()

                page.route("**/*", _route_filter)

                # 1. boot_clean + prototype-chain dispatch safety
                page.goto(base_url + "/", wait_until="domcontentloaded")
                page.wait_for_selector("#h-dot.on", timeout=10000)

                expected_js = ["/" + p.relative_to(ROOT).as_posix() for p in ui_js_files()]
                with lock:
                    req_snapshot = list(requested_paths)
                missing_js = [p for p in expected_js if p not in req_snapshot]
                handler_count = page.evaluate("Object.keys(window.EVENT_HANDLERS || {}).length")
                proto_ok = page.evaluate(
                    """() => {
                      handleEvent({ type: '__proto__' });
                      handleEvent({ type: 'toString' });
                      handleEvent({ type: 'constructor' });
                      handleEvent({ type: 'hasOwnProperty' });
                      return true;
                    }"""
                )
                check(
                    "1. boot_clean: #h-dot.on, all modular scripts loaded, EVENT_HANDLERS & proto-safe dispatch",
                    not missing_js
                    and handler_count >= 60
                    and proto_ok is True
                    and not page_errors
                    and not console_errors
                    and not bad_responses,
                    f"missing={missing_js}, handlers={handler_count}, proto={proto_ok}, errs={len(page_errors) + len(console_errors)}, bad_http={bad_responses}",
                )

                # 2. tabs_switch
                tabs = ["agents", "presets", "configs", "memory", "soul", "models", "chats", "automations"]
                bad_tabs = []
                for tab in tabs:
                    page.click(f'.tab[data-p="{tab}"]')
                    page.wait_for_function(
                        "(t) => document.getElementById('p-' + t)?.classList.contains('on')",
                        arg=tab,
                        timeout=3000,
                    )
                    is_on = page.evaluate(f"document.getElementById('p-{tab}').classList.contains('on')")
                    if not is_on:
                        bad_tabs.append(tab)
                check("2. tabs_switch: all 8 sidebar tabs activate #p-<tab>.on", not bad_tabs, f"bad={bad_tabs}")
                page.click('.tab[data-p="agents"]')
                direct_card = page.evaluate("""() => {
                    const sel = document.querySelector('#agent-cards .acard[data-agent="direct"] select');
                    return !!sel && sel.offsetParent !== null; }""")
                check("2b. the Direct agent card (its model) is visible in the Agents tab without a click",
                      direct_card, repr(direct_card))

                # 3. sidebar_effort_dropdown
                page.click('.tab[data-p="agents"]')
                has_set_mode = page.evaluate("typeof setMode === 'function' && (setMode('code_duo'), true)")
                page.wait_for_selector("#dmo-agent-btn", state="visible", timeout=3000)
                page.click("#dmo-agent-btn")
                page.wait_for_selector("#planner-effort-trigger", state="visible", timeout=3000)
                page.locator("#planner-effort-trigger").scroll_into_view_if_needed()
                page.click("#planner-effort-trigger")
                menu_geo = page.evaluate(
                    """() => {
                      const menu = document.getElementById('planner-effort-menu');
                      if (!menu || menu.hidden) return { ok: false, reason: 'hidden' };
                      const r = menu.getBoundingClientRect();
                      const clippedBy = [];
                      let p = menu.parentElement;
                      while (p && p !== document.documentElement) {
                        const cs = getComputedStyle(p);
                        const ovX = (cs.overflowX || cs.overflow || '').toLowerCase();
                        const ovY = (cs.overflowY || cs.overflow || '').toLowerCase();
                        if (['hidden', 'clip', 'auto', 'scroll'].includes(ovX) || ['hidden', 'clip', 'auto', 'scroll'].includes(ovY)) {
                          const pr = p.getBoundingClientRect();
                          if (r.top < pr.top - 1 || r.bottom > pr.bottom + 1 || r.left < pr.left - 1 || r.right > pr.right + 1) {
                            clippedBy.push((p.id || p.className || p.tagName) + ':' + ovX + '/' + ovY);
                          }
                        }
                        p = p.parentElement;
                      }
                      return {
                        ok: r.width > 80 && r.height > 40 && r.left >= 0 && r.top >= 0 && r.right <= 1366 && r.bottom <= 900 && clippedBy.length === 0,
                        rect: { l: Math.round(r.left), t: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height), b: Math.round(r.bottom) },
                        clippedBy
                      };
                    }"""
                )
                page.click("#planner-effort-trigger")
                menu_closed = page.evaluate("document.getElementById('planner-effort-menu')?.hidden === true")
                check(
                    "3. sidebar_effort_dropdown: opens unclipped inside 1366x900 viewport and closes",
                    bool(has_set_mode) and bool(menu_geo.get("ok")) and menu_closed,
                    f"setMode={has_set_mode}, geo={menu_geo}, closed={menu_closed}",
                )

                # 4. model_profiles_modal (assert API-populated form fields, not synchronous list)
                page.click('.tab[data-p="models"]')
                page.wait_for_selector("#open-model-profiles-btn", state="visible", timeout=3000)
                page.click("#open-model-profiles-btn")
                page.wait_for_selector("#model-profiles-modal", state="visible", timeout=3000)
                page.wait_for_function(
                    "() => document.getElementById('mp-num-ctx')?.value === '16384'"
                    " && document.getElementById('mp-kv-cache-type')?.value === 'q4_0'"
                    " && (document.getElementById('mp-file-badge')?.textContent || '').includes('demo_7b.json')",
                    timeout=3000,
                )
                modal_populated = page.evaluate(
                    """() => ({
                      ctx: document.getElementById('mp-num-ctx')?.value,
                      kv: document.getElementById('mp-kv-cache-type')?.value,
                      file: document.getElementById('mp-file-badge')?.textContent,
                    })"""
                )
                page.evaluate("closeModelProfilesModal()")
                modal_hidden = page.evaluate("document.getElementById('model-profiles-modal').style.display === 'none'")
                check(
                    "4. model_profiles_modal: opens, populates profile fields from API, and closes cleanly",
                    modal_populated["ctx"] == "16384"
                    and modal_populated["kv"] == "q4_0"
                    and "demo_7b.json" in (modal_populated["file"] or "")
                    and modal_hidden,
                    f"populated={modal_populated}, hidden={modal_hidden}",
                )

                # 5. adv_drawer_and_feature_search
                page.click('.tab[data-p="configs"]')
                page.wait_for_selector("#adv-engine-settings-card summary", state="visible", timeout=3000)
                page.click("#adv-engine-settings-card summary")
                page.wait_for_selector("#adv-settings-list .adv-setting-row", timeout=4000)
                rows_all = page.locator("#adv-settings-list .adv-setting-row").count()
                page.fill("#adv-settings-search", "timeout")
                rows_filtered = page.locator("#adv-settings-list .adv-setting-row").count()
                page.fill("#adv-settings-search", "")

                page.keyboard.press("Control+k")
                page.wait_for_selector("#fs-overlay", state="visible", timeout=3000)
                fs_input = page.locator("#fs-overlay input")
                fs_input.fill("effort")
                fs_rows = page.locator("#fs-overlay .fs-row").count()
                page.wait_for_function("(document.getElementById('git-ws-remote-line')||{}).textContent", timeout=4000)
                git_line = page.evaluate("document.getElementById('git-ws-remote-line').textContent")
                amap_counts = page.evaluate("""() => {
                    S.currentAssignments = Object.assign({}, S.currentAssignments,
                        {analyst: {model: 'a-model'}, synthesizer: {model: 's-model'}});
                    setModeUI('code_duo'); const code = document.querySelectorAll('#h-agentmap .amap-chip').length;
                    setModeUI('pipeline'); const pipe = document.querySelectorAll('#h-agentmap .amap-chip').length;
                    setModeUI('code_duo'); return [code, pipe];
                }""")
                fs_found = {}
                for _q in ("keep awake", "repository url", "notifications", "chat name", "model may push",
                           "fallback repo", "git identity", "auto-push", "duo coder"):
                    fs_input.fill(_q)
                    fs_found[_q] = page.locator("#fs-overlay .fs-row").count() >= 1
                page.keyboard.press("Escape")
                fs_closed = page.evaluate("document.getElementById('fs-overlay')?.style.display === 'none'")
                check(
                    "5. adv_drawer_and_feature_search: loads/filters schema rows & Ctrl+K search opens/closes",
                    rows_all >= 3 and rows_filtered == 1 and fs_rows >= 1 and fs_closed
                    and all(fs_found.values()) and git_line == "This workspace pushes to: https://github.com/demo/app.git"
                    and amap_counts[0] == 0 and amap_counts[1] >= 2,
                    f"rows={rows_all}->{rows_filtered}, fs_rows={fs_rows}, fs_closed={fs_closed}, found={fs_found}, git={git_line!r}, amap={amap_counts}",
                )

                # 5b. run check: a blocking problem keeps the run and the message,
                # a warning shows once and the run starts
                payloads["preflight"] = [{"level": "error", "title": "The model x is not in your models folder.",
                                          "fix": "Run setup_models.bat to download it."}]
                page.fill("#input", "Smoke test streaming message")
                page.click("#send")
                page.wait_for_selector("#chat .run-check.blocking", timeout=4000)
                pf_block = page.evaluate("""() => ({ input: document.getElementById('input').value,
                    streaming: !!S.streaming, user: !!document.querySelector('#chat .msg-user'),
                    text: document.querySelector('#chat .run-check').innerText })""")
                pf_no_skip = page.evaluate("!document.querySelector('#chat .run-check-skip')")
                page.evaluate("document.querySelectorAll('#chat .run-check').forEach(e => e.remove())")
                check("5b. run check: an error is shown in the chat, the run does not start and the message stays",
                      pf_block["input"] == "Smoke test streaming message" and not pf_block["streaming"]
                      and not pf_block["user"] and "cannot start" in pf_block["text"]
                      and "setup_models.bat" in pf_block["text"] and pf_no_skip, repr(pf_block)[:300])
                payloads["preflight"] = [{"level": "warn", "title": "No project folder is set.", "fix": "Pick one."}]
                pf_warn = page.evaluate("""async () => {
                    const first = await _runCheckBlocks(), second = await _runCheckBlocks();
                    const n = document.querySelectorAll('#chat .run-check:not(.blocking)').length;
                    document.querySelectorAll('#chat .run-check').forEach(e => e.remove());
                    return [first, second, n]; }""")
                check("5b. run check: a warning does not stop the run and is shown once", pf_warn == [False, False, 1],
                      repr(pf_warn))

                # 6. stream_and_sticky_scroll (await double rAF after scrollBtmIfNearBottom);
                # the run starts with "Try anyway" on a VRAM estimate
                payloads["preflight"] = [{"level": "error", "title": "The coder's context needs about 9.8 GB VRAM.",
                                          "fix": "Lower the coder context.", "skippable": True}]
                page.click("#send")
                page.wait_for_selector("#chat .run-check-skip", timeout=4000)
                page.click("#chat .run-check-skip")
                page.wait_for_function(
                    "() => !S.streaming && document.querySelectorAll('#chat .ablock').length >= 1",
                    timeout=8000,
                )
                payloads["preflight"] = []
                check("5b. run check: 'Try anyway' starts the run with the VRAM gate off for that run",
                      (payloads.get("stream_body") or {}).get("vram_preflight_gate") is False
                      and not page.evaluate("!!document.querySelector('#chat .run-check')"),
                      repr((payloads.get("stream_body") or {}).get("vram_preflight_gate")))
                stream_dom = page.evaluate(
                    """() => {
                      const chat = document.getElementById('chat');
                      return {
                        hasUser: !!chat.querySelector('.msg-user'),
                        hasThink: !!chat.querySelector('.think-block'),
                        hasTc: !!chat.querySelector('.tool-call-row'),
                        hasTr: !!chat.querySelector('.tool-result-block'),
                        hasText: (chat.innerText || '').includes('Paragraph 28'),
                        overflow: chat.scrollHeight > chat.clientHeight,
                        followAtEnd: _chatFollow === true,
                      };
                    }"""
                )
                page.evaluate(
                    """() => {
                      const c = document.getElementById('chat');
                      c._userUpTs = Date.now();
                      c.scrollTop = 0;
                      c.dispatchEvent(new Event('scroll'));
                    }"""
                )
                paused_follow = page.evaluate(
                    """async () => {
                      scrollBtmIfNearBottom(120);
                      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
                      const c = document.getElementById('chat');
                      return { follow: _chatFollow, top: c.scrollTop };
                    }"""
                )
                # Wait past 180ms userUpTs grace window in scroll.js before scrolling back to bottom
                page.wait_for_function(
                    "() => (Date.now() - (document.getElementById('chat')._userUpTs || 0)) > 200",
                    timeout=2000,
                )
                resumed_follow = page.evaluate(
                    """() => {
                      const c = document.getElementById('chat');
                      c.scrollTop = c.scrollHeight;
                      c.dispatchEvent(new Event('scroll'));
                      return _chatFollow;
                    }"""
                )
                check(
                    "6. stream_and_sticky_scroll: renders SSE frames & toggles _chatFollow cleanly",
                    all(stream_dom.values())
                    and paused_follow["follow"] is False
                    and paused_follow["top"] == 0
                    and resumed_follow is True,
                    f"dom={stream_dom}, paused={paused_follow}, resumed={resumed_follow}",
                )

                # 6c. text before a write call becomes "Reasoning" as soon as the
                # call's code starts streaming, not when the call is finished
                pcr = page.evaluate("""() => {
                    EVENT_HANDLERS.agent({content: 'direct', model: 'demo:7b', role: 'Direct'});
                    EVENT_HANDLERS.token({content: 'I will **write** the file now.'});
                    EVENT_HANDLERS.tool_gen({name: 'write_file', index: 0, call_id: 'g1', content: '{"path": "a.py", "content": "pri'});
                    const body = document.getElementById('ab-' + S.curAgent.tid);
                    const box = body.querySelector('.pre-call-reasoning');
                    const chip = body.querySelector('.tg-card');
                    return {box: !!box, label: box ? box.querySelector('.pcr-label').textContent : '',
                            bold: !!(box && box.querySelector('.pcr-body strong')),
                            before: !!(box && chip && (box.compareDocumentPosition(chip) & Node.DOCUMENT_POSITION_FOLLOWING))}; }""")
                check("6c. reasoning before a write call is boxed when its code starts streaming",
                      pcr == {"box": True, "label": "Reasoning", "bold": True, "before": True}, repr(pcr))
                # 6d. the code panel's close button stays reachable with many file tabs
                cp_close = page.evaluate("""async () => {
                    toggleCodePanel(true);
                    for (let i = 0; i < 30; i++) _cpAddOrUpdateFile('src/some_long_module_name_' + i + '.py', 'x', 'write', 'plain');
                    await new Promise(r => setTimeout(r, 600));  // the panel slides open
                    const hdr = document.getElementById('code-panel-hdr');
                    hdr.scrollLeft = 0;
                    hdr.dispatchEvent(new WheelEvent('wheel', {deltaY: 120, cancelable: true}));
                    const wheelScrolled = hdr.scrollLeft > 0;
                    hdr.scrollLeft = 0;
                    hdr.dispatchEvent(new WheelEvent('wheel', {deltaY: 3, deltaMode: 1, cancelable: true}));
                    const lineScrolled = hdr.scrollLeft >= 32;
                    hdr.scrollLeft = hdr.scrollWidth;  // scrolled to the far end
                    const b = document.getElementById('code-panel-close').getBoundingClientRect();
                    const h = hdr.getBoundingClientRect();
                    const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
                    const res = {overflow: hdr.scrollWidth > hdr.clientWidth, inside: b.right <= h.right + 1 && b.left >= h.left,
                                 onTop: !!hit && hit.id === 'code-panel-close', wheelScrolled, lineScrolled};
                    toggleCodePanel(false);
                    return res; }""")
                check("6d. code panel close button stays reachable and tabs wheel-scroll with many files",
                      cp_close == {"overflow": True, "inside": True, "onTop": True, "wheelScrolled": True,
                                   "lineScrolled": True}, repr(cp_close))

                # 7. journal_reattach_banner
                page.evaluate(
                    """() => {
                      S._sseFrameSeq = 0;
                      S._sawDoneEvent = false;
                      _journalNote('Connection lost - reattaching via the run journal ...', { reattachBanner: true });
                      _journalStartTail('smoke-reattach-1');
                    }"""
                )
                page.wait_for_function(
                    "() => !S._journalTailing"
                    " && (document.getElementById('chat')?.innerText || '').includes('Reattached via run journal')"
                    " && (document.getElementById('chat')?.innerText || '').includes('Reattached frame ok')",
                    timeout=5000,
                )
                journal_ok = page.evaluate(
                    "!S._journalTailing && S._reattachBannerEl === null"
                )
                check(
                    "7. journal_reattach_banner: tails /run/journal and completes cleanly",
                    bool(journal_ok),
                    f"journal_ok={journal_ok}",
                )

                # 8. chat_switch_clean
                page.evaluate("S.wsForceUi = false; loadChat('chat-b')")
                page.wait_for_function(
                    "() => S.currentChatId === 'chat-b' && (document.getElementById('chat')?.innerText || '').includes('Alpha from Chat B verified.')",
                    timeout=5000,
                )
                ws_val = page.evaluate("document.getElementById('workspace-input')?.value || ''")
                old_gone = page.evaluate("!(document.getElementById('chat')?.innerText || '').includes('Paragraph 28')")
                page.evaluate("newChat()")
                page.wait_for_function(
                    "() => !S.currentChatId && (document.getElementById('chat')?.textContent || '').includes('New chat started.') && document.querySelectorAll('#chat .ablock, #chat .msg-user').length === 0",
                    timeout=3000,
                )
                check(
                    "8. chat_switch_clean: switches workspace/DOM to chat-b & newChat clears state",
                    ws_val == "C:/ws/chat-b" and old_gone,
                    f"ws={ws_val!r}, old_gone={old_gone}",
                )

                # 8b. why a run stopped stays readable, only success is green
                ends = page.evaluate(
                    """() => {
                      const chat = document.getElementById('chat');
                      const end = (ev) => {
                        handleEvent(Object.assign({ type: 'done', elapsed: 0 }, ev));
                        return [...chat.querySelectorAll('.divider')].filter(e => e.textContent.trim()).pop();
                      };
                      const color = (r) => end({ stop_reason: r }).style.color;
                      end({ stop_reason: 'model_load_failed', detail: 'Reason line.\\nNext step.' });
                      showStatus('a later status');
                      return { text: chat.innerText, ok: color('completed'), memory: color('memory_list'),
                               unknown: color('something_new'), failed: color('model_load_failed') };
                    }"""
                )
                check(
                    "8b. run_end: reason and next step stay, unknown reasons are not green",
                    "Reason line." in ends["text"] and "Next step." in ends["text"]
                    and ends["memory"] == ends["ok"]
                    and ends["unknown"] != ends["ok"] and ends["failed"] != ends["ok"],
                    repr(ends)[:300],
                )

                run_ends = page.evaluate(
                    "() => { _autosaveChatMessage(); return S.currentChatMessages.filter(m => m.agent === 'Run'); }")
                payloads["chat_details"]["chat-c"] = {
                    "id": "chat-c", "title": "Failed run", "workspace": "", "rev": 1,
                    "messages": [{"role": "user", "content": "hi"}, run_ends[0]] if run_ends else []}
                page.evaluate("loadChat('chat-c')")
                page.wait_for_function("() => S.currentChatId === 'chat-c'", timeout=5000)
                again = page.evaluate(
                    "() => { _autosaveChatMessage(); return [document.getElementById('chat').innerText,"
                    " S.currentChatMessages.filter(m => m.agent === 'Run').length]; }")
                check("8b. run_end: the reason is still there after a reload",
                      "Reason line." in again[0] and "Next step." in again[0] and again[1] == 1, repr(again)[:300])

                # 8c. the wait line names what is really running
                waits = page.evaluate(
                    """() => {
                      const line = (ev) => {
                        handleEvent(Object.assign({ type: 'heartbeat', elapsed: 45 }, ev));
                        return document.getElementById('status-el').textContent;
                      };
                      handleEvent({ type: 'tool_call', name: 'run_bash', args: { cmd: 'npm test' } });
                      const tool = line({ phase: 'tool' });
                      const model = line({});
                      S.perfToolStart = 0;
                      return { tool, model };
                    }"""
                )
                check(
                    "8c. heartbeat: names the tool while it runs, the context only while the model works",
                    "run_bash" in waits["tool"] and "context" not in waits["tool"] and "context" in waits["model"],
                    repr(waits),
                )

                # 8d. the phone continues the chat that is open here
                frames = ['data: {"type": "run_id", "run_id": "phone-1"}\n\n',
                          'data: {"type": "agent", "content": "direct", "role": "Direct"}\n\n',
                          'data: {"type": "token", "content": "Answer for the phone"}\n\n']

                def phone_run(done: bool) -> None:
                    end = ['data: {"type": "done", "stop_reason": "completed"}\n\n'] if done else []
                    payloads["journal"] = {
                        "active": True, "run_id": "phone-1", "source": "telegram", "chat_id": "chat-b",
                        "done": done, "aborted": False, "ts": time.time(), "frames": frames + end}

                def seen(text: str, shown: bool = True) -> bool:
                    try:
                        page.wait_for_function(
                            "([t, on]) => document.body.innerText.includes(t) === on", arg=[text, shown], timeout=5000)
                        return True
                    except PlaywrightError:
                        return False

                chat_b = payloads["chat_details"]["chat-b"]
                page.evaluate("newChat()")
                phone_run(done=False)
                page.evaluate("_journalInitAttach()")
                check("8d. phone_run: another chat says that a run is working", seen("A run is working in another chat"))
                chat_b["messages"] = [*chat_b["messages"], {"role": "user", "content": "Question from the phone"}]
                chat_b["rev"] = int(chat_b.get("rev") or 0) + 1
                page.click("#run-elsewhere button")
                check("8d. phone_run: one click shows question and live answer",
                      seen("Question from the phone") and seen("Answer for the phone")
                      and seen("A run is working in another chat", False))
                with lock:
                    before_close = len(requested_paths)
                page.evaluate("window.dispatchEvent(new Event('beforeunload')); window.dispatchEvent(new Event('pagehide'))")
                page.wait_for_timeout(200)
                with lock:
                    closed = [r for r in requested_paths[before_close:] if r.startswith("POST")]
                check("8d. phone_run: closing the PC tab does not stop it", closed == [], repr(closed))
                phone_run(done=True)
                page.wait_for_function("() => !S.streaming", timeout=5000)
                chat_b["messages"] = [*chat_b["messages"], {"role": "assistant", "content": "Answer for the phone"}]
                chat_b["rev"] += 1
                page.evaluate("_journalInitAttach()")
                page.wait_for_function("(rev) => S.currentRev === rev", arg=chat_b["rev"], timeout=5000)
                saved = page.evaluate(
                    "() => { _autosaveChatMessage(); return S.currentChatMessages.map(m => m.content).join('|'); }")
                check("8d. phone_run: the next save keeps question and answer once",
                      saved.count("Question from the phone") == 1 and saved.count("Answer for the phone") == 1, saved[-200:])
                payloads["journal"] = None

                # 8e. an edit with many blocks arrives complete
                lines = [f"+const value{i} = compute({i});" for i in range(400)]
                result = {"type": "tool_result", "name": "edit_file", "ok": True, "text": "edited",
                          "full": "ok\n\n[Diff — what changed]\n```diff\n[DIFFSTAT] added=400 removed=0 hunks=10 "
                                  "tokens=4000 truncated=0\n@@ -1,1 +1,400 @@\n" + "\n".join(lines)
                                  + "\n```\n[AUTO-TEST] passed"}
                page.evaluate(
                    """(ev) => { handleEvent({ type: 'agent', content: 'direct', role: 'Direct' });
                         handleEvent({ type: 'tool_call', name: 'edit_file', args: { path: 'a.js' } }); handleEvent(ev); }""",
                    result)
                shown = page.evaluate("[...document.querySelectorAll('.tool-result-pre')].pop().textContent")
                check("8e. edit: every changed line is there, the notes after it are not code",
                      all(f"value{i} =" in shown for i in range(400)) and "AUTO-TEST" not in shown and "```" not in shown,
                      shown[-160:])

                # an answer written next to task_complete comes a second time as the answer
                page.evaluate("""() => {
                    const ans = 'The zoom level now survives a reload.';
                    handleEvent({ type: 'agent', content: 'direct', role: 'Direct' });
                    handleEvent({ type: 'token', content: 'Let me look.' });
                    handleEvent({ type: 'tool_call', name: 'read_file', args: { path: 'a.js' } });
                    handleEvent({ type: 'token', content: ans });
                }""")
                page.wait_for_function("() => document.body.textContent.includes('survives a reload')", timeout=5000)
                page.evaluate("""() => {
                    handleEvent({ type: 'tool_call', name: 'task_complete', args: {} });
                    handleEvent({ type: 'token', content: 'The zoom level now survives a reload.', closing: true });
                }""")
                page.wait_for_function(
                    "() => [...document.querySelectorAll('.coder-md-text')].some("
                    "e => e.textContent.includes('survives a reload'))", timeout=5000)
                boxes = page.evaluate("[...document.querySelectorAll('.pre-call-reasoning .pcr-body')].map(b => b.textContent)")
                check("8e. closing answer: shown once as the answer, earlier notes stay",
                      not any("survives a reload" in b for b in boxes) and any("Let me look." in b for b in boxes),
                      repr(boxes)[:300])

                # 8f. the first-run guide
                payloads["problems"] = {"coder:14b": "Your llama.cpp (b5000) does not support coder:14b yet.\n"
                                                     "Close HiveMind, run update_llama.bat and start HiveMind again."}
                qs_pipe = page.evaluate("""() => {
                    const keep = S._lastSettings.mode;
                    S._lastSettings.mode = 'pipeline'; openQuickStartModal(false);
                    const r = {mode: document.getElementById('qs-mode').value,
                               cards: document.querySelectorAll('#quickstart-modal [id^=qs-mode-card-].selected').length};
                    closeQuickStartModal(false); S._lastSettings.mode = keep; return r; }""")
                check("8f0. Quick Start keeps a Pipeline mode instead of switching to Auto",
                      qs_pipe == {"mode": "pipeline", "cards": 0}, repr(qs_pipe))
                page.evaluate("S._lastSettings.mode = 'chat'; openQuickStartModal(true); qsSetStep(1)")
                warned = seen("does not support coder:14b yet")
                qs_problem = page.evaluate("""() => [...document.querySelectorAll('#qs-model-problem .model-problem')]
                    .map(p => [p.querySelector('.model-problem-t').textContent, p.querySelector('.model-problem-fix').textContent])""")
                code_problem = page.evaluate("""async () => {
                    S.duoCoderModel = 'coder:14b'; checkDuoModels();
                    const box = document.getElementById('duo-model-problem');
                    for (let i = 0; i < 40 && box.style.display === 'none'; i++) await new Promise(r => setTimeout(r, 50));
                    return box.style.display !== 'none' && box.textContent.includes('update_llama.bat');
                }""")
                payloads["problems"] = {}
                page.select_option("#qs-coder-model", "demo:7b")
                check("8f. model check: reason and next step, in the Quick Start and the Code panel; another pick clears it",
                      warned and qs_problem and qs_problem[0][0].startswith("\u26a0 Your llama.cpp")
                      and "update_llama.bat" in qs_problem[0][1] and code_problem
                      and seen("does not support coder:14b yet", False), repr((qs_problem, code_problem)))
                qs_loaded = page.evaluate("""() => ({
                    afterRun: document.getElementById('qs-after-run-evict').checked ? 'evict' : 'keep',
                    mode: document.getElementById('qs-mode-simple').checked ? 'simple'
                        : (document.getElementById('qs-mode-code_duo').checked ? 'code_duo' : 'auto'),
                    gitCp: document.getElementById('qs-git-checkpoints').checked,
                    notify: document.getElementById('qs-desktop-notify').checked,
                    gitTools: document.getElementById('qs-git-tools').checked })""")
                page.click("#qs-after-run-card-keep")
                qs_vram_ui = page.evaluate("""async () => {
                    for (let i = 0; i < 40 && !document.getElementById('qs-env-summary').textContent.includes('GPU VRAM'); i++) {
                        await new Promise(r => setTimeout(r, 50));
                    }
                    const envTxt = document.getElementById('qs-env-summary').textContent;
                    qsPickVram(24);
                    const chip24Sel = document.querySelector('#quickstart-modal .qs-chip[data-vram="24"]').classList.contains('selected');
                    const overWarn = document.getElementById('qs-vram-hint').classList.contains('qs-hint-warn');
                    document.getElementById('qs-vram-rec-chip').click();
                    const recVal = document.getElementById('qs-vram-gb').value;
                    const recSel = document.getElementById('qs-vram-rec-chip').classList.contains('selected');
                    const warnCleared = !document.getElementById('qs-vram-hint').classList.contains('qs-hint-warn');
                    return { envTxt, chip24Sel, overWarn, recVal, recSel, warnCleared };
                }""")
                check("8f. quickstart: VRAM summary shows detected GPU (no duplicate budget pill), highlights chips, warns over-VRAM and applies Recommended",
                      "GPU VRAM: 16.0 GB" in qs_vram_ui["envTxt"] and "VRAM Budget:" not in qs_vram_ui["envTxt"]
                      and qs_vram_ui["chip24Sel"] and qs_vram_ui["overWarn"]
                      and qs_vram_ui["recVal"] == "15.5" and qs_vram_ui["recSel"] and qs_vram_ui["warnCleared"],
                      repr(qs_vram_ui))
                page.evaluate("qsSetStep(3)")
                qs_think_loaded = page.eval_on_selector("#qs-thinking-blocks", "el => el.value")
                page.select_option("#qs-thinking-blocks", "open")
                page.uncheck("#qs-desktop-notify")
                qs_learn_loaded = page.evaluate("""() => ['qs-learn-notes', 'qs-skill-writing', 'qs-skills-model-select']
                    .map(id => document.getElementById(id).checked)""")
                page.check("#qs-skills-model-select")
                qs_skmodel_opts = page.eval_on_selector("#qs-skills-model", "el => [el.value, [...el.options].slice(0, 2).map(o => o.value)]")
                page.select_option("#qs-skills-model", "coder")
                page.select_option("#qs-direct-tools-tier", "off")
                git_det_closed_default = page.eval_on_selector("#qs-git-details", "el => !el.open")
                page.evaluate("qsSetStep(2); document.getElementById('qs-git-details').open = true;")
                page.check("#qs-approval")
                page.check("#qs-git-checkpoints")
                page.check("#qs-git-tools")
                git_hint = page.is_visible("#qs-git-hint")
                page.fill("#qs-git-username", "demo-dev")
                page.fill("#qs-git-email", "demo@example.com")
                git_hint_cleared = not page.is_visible("#qs-git-hint")
                page.select_option("#qs-git-push-policy", "auto")
                page.evaluate("saveQuickStartSettings()")
                page.wait_for_function("document.getElementById('quickstart-modal').style.display === 'none'", timeout=5000)
                saved_qs = payloads.get("saved", {})
                check("8f. quickstart: Learning & Skills loads the saved switches and saves the choice",
                      qs_learn_loaded == [False, False, False] and saved_qs.get("skills_model_select") is True
                      and saved_qs.get("soul_skill_distillation") is False and saved_qs.get("soul_skill_writing") is False
                      and qs_skmodel_opts == ["", ["", "coder"]] and saved_qs.get("skills_model") == "coder",
                      repr((qs_learn_loaded, {k: saved_qs.get(k) for k in ("soul_skill_distillation", "soul_skill_writing", "skills_model_select")})))
                check("8f. quickstart: starts in the recommended mode and saves the approval choice",
                      saved_qs.get("mode") == "simple" and saved_qs.get("duo_action_approval_enabled") is True
                      and saved_qs.get("duo_coder_model") == "demo:7b" and git_det_closed_default,
                      repr((git_det_closed_default, saved_qs))[:300])
                check("8f. quickstart: unload, git checkpoints and notifications load and save; checkpoints warn without a git identity",
                      qs_loaded == {"afterRun": "evict", "mode": "simple", "gitCp": False, "notify": True, "gitTools": False}
                      and git_hint and git_hint_cleared
                      and saved_qs.get("duo_coder_after_run") == "keep"
                      and saved_qs.get("duo_git_checkpoints") is True
                      and saved_qs.get("git_username") == "demo-dev"
                      and saved_qs.get("git_email") == "demo@example.com"
                      and saved_qs.get("git_model_push_policy") == "auto"
                      and saved_qs.get("desktop_notifications") is False,
                      repr((qs_loaded, git_hint, git_hint_cleared, {k: saved_qs.get(k) for k in
                            ("duo_coder_after_run", "duo_git_checkpoints", "git_username", "git_email", "git_model_push_policy", "desktop_notifications")})))
                qs_preset_default = (payloads.get("presets") or {}).get("Default") or {}
                check("8f. quickstart: Keep It Loaded pins Direct too and the Default preset carries both settings",
                      saved_qs.get("pin_direct_after_response") is True
                      and saved_qs.get("duo_coder_after_run") == "keep"
                      and qs_preset_default.get("pin_direct_after_response") is True
                      and qs_preset_default.get("duo_coder_after_run") == "keep",
                      repr(({k: saved_qs.get(k) for k in ("duo_coder_after_run", "pin_direct_after_response")},
                            {k: qs_preset_default.get(k) for k in ("duo_coder_after_run", "pin_direct_after_response")})))
                check("8f. quickstart: git tools ride on the default once an identity is saved; Off turns direct tools off",
                      "git_tools_enabled" not in saved_qs and saved_qs.get("direct_tools_enabled") is False
                      and "direct_tools_tier" not in saved_qs,
                      repr({k: saved_qs.get(k, "-") for k in ("git_tools_enabled", "direct_tools_enabled", "direct_tools_tier")}))
                check("8f. quickstart: shows the saved Thinking blocks choice and saves a new one",
                      qs_think_loaded == "closed" and saved_qs.get("ui_thinking_blocks") == "open",
                      repr((qs_think_loaded, saved_qs.get("ui_thinking_blocks"))))
                qs_preset_1 = page.evaluate("""() => ({
                    vramInp: document.getElementById('vram-budget-inp').value,
                    presets: [...document.querySelectorAll('#preset-list .preset-name')].map(e => e.textContent.trim()),
                    chat: document.getElementById('chat').textContent
                })""")
                page.evaluate("openQuickStartModal(false); saveQuickStartSettings()")
                page.wait_for_function("document.getElementById('quickstart-modal').style.display === 'none'", timeout=5000)
                page.evaluate("openQuickStartModal(false); saveQuickStartSettings()")
                page.wait_for_function("document.getElementById('quickstart-modal').style.display === 'none'", timeout=5000)
                qs_preset_3 = page.evaluate("""() => ({
                    presets: [...document.querySelectorAll('#preset-list .preset-name')].map(e => e.textContent.trim()),
                    chat: document.getElementById('chat').textContent
                })""")
                check("8f. quickstart: auto-saves Default -> Default1 -> Default2 presets, shows saved name, and refreshes UI",
                      saved_qs.get("vram_budget_gb") == 15.5
                      and "Default" in qs_preset_1["presets"]
                      and 'saved as preset "Default"' in qs_preset_1["chat"]
                      and all(p in qs_preset_3["presets"] for p in ("Default", "Default1", "Default2"))
                      and 'saved as preset "Default1"' in qs_preset_3["chat"]
                      and 'saved as preset "Default2"' in qs_preset_3["chat"],
                      repr((saved_qs.get("vram_budget_gb"), qs_preset_1["presets"], qs_preset_3["presets"])))

                # 8g. switching the mode during a run keeps the run (it used to abort it)
                with lock:
                    before_switch = len(requested_paths)
                switch = page.evaluate("""() => {
                    setModeUI('code_duo');
                    S.streaming = true; S.currentRunId = 'run-mode'; S._runMode = 'code_duo';
                    setMode('auto', document.querySelector('#mode-btns-row .mbtn[data-mode="auto"]'));
                    const during = document.getElementById('mode-desc').textContent;
                    _finalizeStreamUi();
                    return { during, after: document.getElementById('mode-desc').textContent, mode: S.mode };
                }""")
                page.wait_for_timeout(200)
                with lock:
                    aborted = [r for r in requested_paths[before_switch:] if "/abort" in r]
                routing = page.evaluate("""() => {
                    const say = (judge) => { S.routingDecider = 'off'; S.routingJudge = judge;
                                             updateModeDesc(); return document.getElementById('mode-desc').textContent; };
                    return { on: say('on'), off: say('off') };
                }""")
                check("8g. auto text: says whether the judge decides unclear requests",
                      "judge model" in routing["on"] and "judge is off" in routing["off"], repr(routing)[:300])
                check("8g. mode switch during a run: the run goes on, the new mode is for the next message",
                      not aborted and "next message" in switch["during"]
                      and "next message" not in switch["after"] and switch["mode"] == "auto",
                      f"aborted={aborted} {switch!r}"[:300])

                # 8h. thinking blocks: the setting decides open or closed, and the
                # chat wheel does not get caught in an open block
                loaded = page.evaluate("[S.thinkBlocks, document.getElementById('ui-thinking-blocks-sel').value]")
                blocks = page.evaluate("""() => {
                    const shown = (tb) => getComputedStyle(tb.querySelector('.think-body')).display !== 'none';
                    const mk = () => {
                        const tb = document.createElement('div'); tb.className = 'think-block live';
                        tb.innerHTML = '<div class="think-hdr"></div><div class="think-body">x</div>';
                        document.body.appendChild(tb); return tb;
                    };
                    const out = {};
                    for (const pref of ['auto', 'open', 'closed']) {
                        S.thinkBlocks = pref;
                        const tb = mk(); _thinkBlockStarted(tb);
                        const during = shown(tb);
                        _thinkBlockFinished(tb);
                        out[pref] = [during, shown(tb)]; tb.remove();
                    }
                    S.thinkBlocks = 'closed';
                    const own = mk(); _thinkBlockStarted(own); _toggleThinkBlock(own); _thinkBlockFinished(own);
                    out.own = shown(own); own.remove();
                    S.thinkBlocks = 'auto';
                    return out;
                }""")
                check("8h. thinking blocks: loaded from settings; auto opens while thinking, open/closed hold, a click wins",
                      loaded == ["closed", "closed"] and blocks["auto"] == [True, False]
                      and blocks["open"] == [True, True] and blocks["closed"] == [False, False] and blocks["own"],
                      repr((loaded, blocks))[:300])
                page.click('button.tab[data-p="configs"]')
                page.click("#chat-view-cfg-card summary")
                page.select_option("#ui-thinking-blocks-sel", "open")
                for _ in range(40):
                    if payloads.get("saved", {}).get("ui_thinking_blocks"):
                        break
                    page.wait_for_timeout(100)
                check("8h. thinking blocks: the choice is saved",
                      payloads.get("saved", {}).get("ui_thinking_blocks") == "open"
                      and page.evaluate("S.thinkBlocks") == "open", repr(payloads.get("saved"))[:200])
                box = page.evaluate("""() => {
                    const c = document.getElementById('chat');
                    const wrap = document.createElement('div'); wrap.id = 'latch-test';
                    let html = '';
                    for (let i = 0; i < 60; i++) html += '<div style="height:40px">line ' + i + '</div>';
                    html += '<div class="think-block open"><div class="think-hdr">t</div><div class="think-body">'
                         + Array.from({length: 200}, (_, i) => 'thought ' + i).join('\\n') + '</div></div>';
                    for (let i = 0; i < 6; i++) html += '<div style="height:40px">after ' + i + '</div>';
                    wrap.innerHTML = html; c.appendChild(wrap);
                    c.scrollTop = c.scrollHeight;
                    const tb = wrap.querySelector('.think-body'); tb.scrollTop = tb.scrollHeight;
                    const r = tb.getBoundingClientRect(), cr = c.getBoundingClientRect();
                    return { x: r.left + 20, y: r.top + 20, cx: cr.left + 20, cy: cr.bottom - 20,
                             tbTop: tb.scrollTop, chatTop: c.scrollTop };
                }""")
                # the pointer rests on the chat; scrolling brings the block under it
                page.mouse.move(box["cx"], box["cy"])
                page.mouse.wheel(0, -40)
                page.wait_for_timeout(400)
                page.evaluate(f"""() => {{ const c = document.getElementById('chat');
                    const r = document.querySelector('#latch-test .think-body').getBoundingClientRect();
                    c.scrollTop += r.top - ({box["cy"]} - 30); }}""")
                page.wait_for_timeout(700)
                under = page.evaluate(f"""() => !!document.elementFromPoint({box["cx"]}, {box["cy"]})
                    .closest('#latch-test .think-body')""")
                before = page.evaluate("""() => ({ tbTop: document.querySelector('#latch-test .think-body').scrollTop,
                    chatTop: document.getElementById('chat').scrollTop })""")
                page.mouse.wheel(0, -120)
                page.wait_for_timeout(400)
                latched = page.evaluate("""() => ({ tbTop: document.querySelector('#latch-test .think-body').scrollTop,
                    chatTop: document.getElementById('chat').scrollTop })""")
                # moving the mouse onto the block hands it the wheel
                page.evaluate(f"""() => {{ const c = document.getElementById('chat');
                    const r = document.querySelector('#latch-test .think-body').getBoundingClientRect();
                    c.scrollTop += r.top - ({box["cy"]} - 80); }}""")
                page.wait_for_timeout(700)
                page.mouse.move(box["cx"] + 20, box["cy"] - 20, steps=4)
                page.mouse.wheel(0, -120)
                page.wait_for_timeout(400)
                inner = page.evaluate("document.querySelector('#latch-test .think-body').scrollTop")
                page.evaluate("document.getElementById('latch-test').remove(); S.thinkBlocks = 'auto'")
                check("8h. a block that scrolled under the resting pointer leaves the wheel to the chat; pointing at it scrolls it",
                      under and latched["tbTop"] == before["tbTop"] and latched["chatTop"] < before["chatTop"] - 60
                      and inner < before["tbTop"], repr((under, before, latched, inner))[:300])
                # one gesture stays with the chat, also when text slides under the
                # pointer between two wheel turns; the box under it keeps following
                gesture = page.evaluate("""() => {
                    const c = document.getElementById('chat');
                    const wrap = document.createElement('div'); wrap.id = 'latch-test2';
                    let html = '';
                    for (let i = 0; i < 80; i++) html += '<div class="ln" style="height:40px">line ' + i + '</div>';
                    html += '<div class="think-block open"><div class="think-hdr">t</div>'
                         + '<div class="think-body" style="max-height:200px;overflow-y:auto">'
                         + Array.from({length: 200}, (_, i) => 'thought ' + i).join('<br>') + '</div></div>';
                    wrap.innerHTML = html; c.appendChild(wrap);
                    c.scrollTop = c.scrollHeight;
                    const tb = wrap.querySelector('.think-body'); tb.scrollTop = tb.scrollHeight;
                    _elEnsureFollowListener(tb); tb._followBottom = true;
                    c._ptrOn = null; c._wheelRedirTs = 0; c._chatWheelTs = 0;
                    const wheel = (el) => { const e = new WheelEvent('wheel', {deltaY: -100, bubbles: true, cancelable: true});
                                            el.dispatchEvent(e); return e.defaultPrevented; };
                    const start = c.scrollTop;
                    const first = wheel(tb), followKept = tb._followBottom === true;
                    const second = wheel(wrap.querySelector('.ln'));
                    const moved = start - c._wheelRedirTo;
                    // Continuous chat scroll: wheel on plain text then immediately on tb (even with _ptrOn=tb) stays with chat
                    c._wheelRedirTs = 0; c._chatWheelTs = 0; c._ptrOn = tb;
                    wheel(wrap.querySelector('.ln'));
                    const stayWithChat = wheel(tb);
                    const ptrMove = (el) => {
                        c._ptrTravel = 17;
                        const pm = new PointerEvent('pointermove', {bubbles: true});
                        Object.defineProperty(pm, 'movementX', {value: 20});
                        Object.defineProperty(pm, 'movementY', {value: 0});
                        el.dispatchEvent(pm);
                    };
                    // A chat-redirected wheel followed by a deliberate pointer move
                    // onto the box hands the next wheel turn to the box immediately.
                    c._wheelRedirTs = 0; c._chatWheelTs = 0; c._ptrOn = null;
                    const redirFirst = wheel(tb);
                    ptrMove(tb);
                    const redirHandoff = redirFirst && c._ptrOn === tb
                        && !c._wheelRedirTs && !c._chatWheelTs && !wheel(tb);
                    // Same handoff after a plain-text wheel latched the chat.
                    c._wheelRedirTs = 0; c._chatWheelTs = 0; c._ptrOn = null;
                    const textFirst = wheel(wrap.querySelector('.ln'));
                    ptrMove(tb);
                    const textHandoff = !textFirst && c._ptrOn === tb
                        && !c._chatWheelTs && !c._wheelRedirTs && !wheel(tb);
                    const res = {first, second, followKept, moved, stayWithChat, redirHandoff, textHandoff};
                    wrap.remove();
                    return res;
                }""")
                check("8h. one wheel gesture stays with the chat; the box under the pointer keeps following",
                      gesture == {"first": True, "second": True, "followKept": True, "moved": 200,
                                  "stayWithChat": True, "redirHandoff": True, "textHandoff": True}, repr(gesture))
                ends = page.evaluate("""() => {
                    const saved = S.curAgent, c = document.getElementById('chat'), out = {};
                    for (const pref of ['open', 'auto', 'closed']) {
                        S.thinkBlocks = pref;
                        const tid = 'smk-' + pref;
                        const body = document.createElement('div'); body.id = 'ab-' + tid; c.appendChild(body);
                        const tb = _buildAgentThinkBlock(tid); c.appendChild(tb);
                        S.curAgent = {tid: tid};
                        _tokenQueue = ['<think>weigh it']; _tokenFlushLoop();
                        if (pref === 'closed') _toggleThinkBlock(tb);  // the user opens it while it thinks
                        _tokenQueue = ['</think>Answer.']; _tokenFlushLoop();
                        out[pref] = tb.classList.contains('live') ? 'live' : (tb.classList.contains('open') ? 'open' : 'closed');
                        body.remove(); tb.remove();
                    }
                    S.thinkBlocks = 'auto';
                    const body = document.createElement('div'); body.id = 'ab-smk-tool'; c.appendChild(body);
                    const tb = _buildAgentThinkBlock('smk-tool'); c.appendChild(tb); _thinkBlockStarted(tb);
                    S.curAgent = {tid: 'smk-tool'}; S._thinkBlockId = tb.id;
                    _toolGenStream({name: 'write_file', index: 0, call_id: 'c-smk', args_delta: '{"path": "a.py"'});
                    out.tool = tb.classList.contains('live') ? 'live' : (tb.classList.contains('open') ? 'open' : 'closed');
                    body.remove(); tb.remove();
                    S.curAgent = saved; S._thinkBlockId = null; _tgCards = {}; _tokenQueue = [];
                    return out;
                }""")
                check("8h. a block that ends in the answer or in a file write follows the setting and the user's click",
                      ends == {"open": "open", "auto": "closed", "closed": "open", "tool": "closed"}, repr(ends))
                planner = page.evaluate("""async () => {
                    const tick = () => new Promise(r => setTimeout(r, 30));
                    const run = async (pref, click) => {
                        S.thinkBlocks = pref;
                        EVENT_HANDLERS.planner_start({thinking: true, model: 'planner-model'});
                        const det = document.getElementById('planner-think-block');
                        await tick();
                        if (click) det.querySelector('summary').click();
                        await tick();
                        EVENT_HANDLERS.planner_thinking_token({content: 'weighing the plan'});
                        EVENT_HANDLERS.planner_thinking({elapsed: 3});
                        const during = det.open;
                        EVENT_HANDLERS.planner_plan_token({content: '1. do it'});
                        const after = det.open;
                        clearInterval(window._plannerTickInterval); window._plannerTickInterval = null;
                        ['planner-think-block', 'planner-plan-block', 'planner-bubble'].forEach(rmEl);
                        return [during, after];
                    };
                    const out = {auto: await run('auto', false), closedByUser: await run('auto', true),
                                 openedByUser: await run('closed', true)};
                    S.thinkBlocks = 'auto';
                    return out;
                }""")
                check("8h. the planner block closes by itself when the plan starts, a click by the user holds",
                      planner == {"auto": [True, False], "closedByUser": [False, False], "openedByUser": [True, True]},
                      repr(planner))
                # a saved chat comes back as HTML without handlers: its blocks still toggle
                clicks = page.evaluate("""() => {
                    const c = document.getElementById('chat'), out = {};
                    const live = document.createElement('div'); live.className = 'think-block open';
                    live.innerHTML = '<div class="think-hdr"><span class="th-label">t</span></div><div class="think-body">x</div>';
                    c.appendChild(live); live.querySelector('.th-label').click();
                    out.liveClosed = !live.classList.contains('open'); live.remove();
                    const saved = '<div class="think-block"><div class="think-hdr" onclick="alert(1)">t</div>'
                        + '<div class="think-body">x</div></div>'
                        + '<div class="pre-call-reasoning open"><div class="pcr-hdr" role="button" tabindex="0">'
                        + '<span class="pcr-toggle">v</span></div><div class="pcr-body">out</div></div>'
                        + '<div class="tool-call-row"><span class="tool-call-chip">read</span><div class="tc-extra">d</div></div>';
                    const wrap = document.createElement('div'); wrap.innerHTML = _sanitizeChatHtml(saved); c.appendChild(wrap);
                    out.noInlineHandler = !wrap.querySelector('[onclick]');
                    wrap.querySelector('.think-hdr').click();
                    out.thinkOpened = wrap.querySelector('.think-block').classList.contains('open');
                    const pcr = wrap.querySelector('.pre-call-reasoning');
                    wrap.querySelector('.pcr-hdr').click(); out.outputClosed = !pcr.classList.contains('open');
                    wrap.querySelector('.pcr-hdr').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
                    out.outputReopenedByKey = pcr.classList.contains('open');
                    wrap.querySelector('.tool-call-chip').click();
                    out.detailsShown = wrap.querySelector('.tc-extra').classList.contains('open');
                    wrap.remove();
                    return out;
                }""")
                check("8h. thinking, tool output and tool details toggle live and after a reload, once per click",
                      clicks == {"liveClosed": True, "noInlineHandler": True, "thinkOpened": True, "outputClosed": True,
                                 "outputReopenedByKey": True, "detailsShown": True}, repr(clicks))
                # code blocks: copy live, and after the sanitizer
                code = page.evaluate("""async () => {
                    const got = [];
                    Object.defineProperty(navigator, 'clipboard', {configurable: true,
                        value: {writeText: (t) => { got.push(t); return Promise.resolve(); }}});
                    const c = document.getElementById('chat');
                    const html = _mdRender('```python\\ndef f():\\n    return \\'<b>\\'\\n```');
                    const live = document.createElement('div'); live.className = 'coder-md-text';
                    live.innerHTML = html; c.appendChild(live);
                    live.querySelector('.coder-code-copy').click();
                    await new Promise(r => setTimeout(r, 0));
                    const out = {liveText: got[0], liveLabel: live.querySelector('.coder-code-copy').textContent};
                    const saved = document.createElement('div'); saved.className = 'coder-md-text';
                    saved.innerHTML = _sanitizeChatHtml(html); c.appendChild(saved);
                    out.savedSpans = saved.querySelectorAll('pre code span[style]').length;
                    saved.querySelector('.coder-code-copy').click();
                    await new Promise(r => setTimeout(r, 0));
                    out.savedText = got[1];
                    out.savedLabel = saved.querySelector('.coder-code-copy').textContent;
                    live.remove(); saved.remove();
                    return out;
                }""")
                check("8i. a code block copies its code, live and after the sanitizer",
                      code == {"liveText": "def f():\n    return '<b>'", "liveLabel": "Copied", "savedSpans": 4,
                               "savedText": "def f():\n    return '<b>'", "savedLabel": "Copied"}, repr(code))
                # live markdown keeps finished blocks while the tail streams
                inc = page.evaluate("""() => {
                    const body = document.createElement('div');
                    document.getElementById('chat').appendChild(body);
                    _liveMdReset(body);
                    const full = 'First paragraph.\\n\\n```js\\nlet a = 1;\\n\\nlet b = 2;\\n```\\n\\nLast **line**';
                    let first = null, kept = true;
                    for (let i = 1; i <= full.length; i += 7) {
                        body._liveRaw = full.slice(0, i);
                        _liveMdRender(body, true);
                        const f = body._liveEl.firstChild;
                        if (first && f !== first) kept = false;
                        if (!first && body._liveDone > 0) first = f;
                    }
                    body._liveRaw = full; _liveMdRender(body, true);
                    const res = {kept, hasFirst: !!first, same: body._liveEl.innerHTML === _mdRender(full)};
                    body.remove();
                    return res;
                }""")
                check("8i. live markdown keeps finished blocks and ends like a full render",
                      inc == {"kept": True, "hasFirst": True, "same": True}, repr(inc))
                # the agent's thinking block and the files card survive save and load
                saved_msgs = page.evaluate("""() => {
                    const c = document.getElementById('chat'); c.innerHTML = '';
                    const wrap = document.createElement('div'); wrap.className = 'msg ablock';
                    wrap.innerHTML = '<div class="ahdr"><span class="aname">Answer</span></div>';
                    const tb = _buildAgentThinkBlock('smk-save'); tb.style.display = '';
                    tb.classList.remove('live'); tb.querySelector('.think-body').textContent = 'weighing it';
                    const body = document.createElement('div'); body.className = 'abody';
                    body.innerHTML = '<div class="coder-md-text">' + _mdRender('Done.\\n```py\\nx = 1\\n```') + '</div>';
                    wrap.appendChild(tb); wrap.appendChild(body); c.appendChild(wrap);
                    EVENT_HANDLERS.files_summary({files: [{path: 'src/a.py', op: 'edited', lines_added: 2, lines_removed: 1}],
                                                  n_files: 1});
                    _autosaveChatMessage();
                    return S.currentChatMessages;
                }""")
                answer = next((m for m in saved_msgs if m.get("agent") == "Answer"), {})
                check("8i. the saved answer text has no code head, the files card saves as a part",
                      "x = 1" in answer.get("content", "") and "Copy" not in answer.get("content", "")
                      and any(m.get("agent") == "Files" and m.get("part") for m in saved_msgs),
                      repr(saved_msgs)[:400])
                payloads["chat_details"]["chat-d"] = {"id": "chat-d", "title": "Saved blocks", "workspace": "",
                                                      "rev": 1, "messages": saved_msgs}
                page.evaluate("loadChat('chat-d')")
                page.wait_for_function("() => S.currentChatId === 'chat-d'", timeout=5000)
                restored = page.evaluate("""() => {
                    const c = document.getElementById('chat');
                    const tb = c.querySelector('.abody .think-block'), fs = c.querySelector('#chat > .files-summary');
                    if (!tb || !fs) return {tb: !!tb, fs: !!fs};
                    const out = {tb: true, fs: true, text: tb.querySelector('.think-body').textContent,
                                 noIds: !tb.id && !tb.querySelector('[id]')};
                    const was = tb.classList.contains('open');
                    tb.querySelector('.think-hdr').click(); out.thinkToggled = tb.classList.contains('open') !== was;
                    const fsWas = fs.classList.contains('expanded');
                    fs.querySelector('.fs-head').click(); out.filesToggled = fs.classList.contains('expanded') !== fsWas;
                    fs.querySelector('.fs-head').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
                    out.filesBackByKey = fs.classList.contains('expanded') === fsWas;
                    return out;
                }""")
                check("8i. after a reload the thinking block and the files card are back and still toggle",
                      restored == {"tb": True, "fs": True, "text": "weighing it", "noIds": True, "thinkToggled": True,
                                   "filesToggled": True, "filesBackByKey": True}, repr(restored))
                polish = page.evaluate("""async () => {
                    let copied = [];
                    const origClip = navigator.clipboard;
                    Object.defineProperty(navigator, 'clipboard', {
                        configurable: true,
                        value: { writeText: (t) => { copied.push(t); return Promise.resolve(); } }
                    });
                    const c = document.getElementById('chat');
                    addUserMsg('My exact prompt', []);
                    c.querySelector('.msg-copy-user').click();
                    const ansBtn = c.querySelector('.msg-copy-ans');
                    if (ansBtn) ansBtn.click();
                    await new Promise(r => setTimeout(r, 20));
                    _autosaveChatMessage();
                    const savedUser = S.currentChatMessages.find(m => m.role === 'user');
                    // Jump-to-bottom button: overflow #chat, scroll up, verify .show, click it
                    const spacer = document.createElement('div');
                    spacer.style.height = '2400px'; spacer.style.flexShrink = '0';
                    c.appendChild(spacer);
                    c.scrollTop = 0; _chatFollow = false; _updateJumpBtmBtn();
                    const btn = document.getElementById('chat-jump-btm');
                    const shown = !!(btn && btn.classList.contains('show'));
                    if (btn) btn.click();
                    const hiddenAfter = !!(btn && !btn.classList.contains('show'));
                    const followAfter = _chatFollow === true;
                    spacer.remove();
                    // Thinking: hovering the header adds a copy icon; it copies, the block stays as it was
                    const thdr = c.querySelector('.think-hdr');
                    let thinkCopied = false, thinkNoToggle = false;
                    if (thdr) {
                        const tb = thdr.parentElement, was = tb.classList.contains('open');
                        thdr.dispatchEvent(new MouseEvent('mouseover', {bubbles: true}));
                        const tbtn = thdr.querySelector('.msg-copy-think');
                        if (tbtn) { tbtn.click(); await new Promise(r => setTimeout(r, 20)); }
                        thinkCopied = copied.includes('weighing it');
                        thinkNoToggle = tb.classList.contains('open') === was;
                    }
                    const ub = c.querySelector('.msg-copy-user');
                    const iconOnly = !!ub && ub.textContent.trim() === '' && !!ub.querySelector('svg');
                    const footEl = c.querySelector('.ablock .amsg-foot');
                    const bodyEl = footEl && footEl.previousElementSibling;
                    const footLeftAligned = !!footEl && getComputedStyle(footEl).justifyContent === 'flex-start';
                    let liveFootHidden = false;
                    if (bodyEl && footEl) {
                        bodyEl.classList.add('live');
                        liveFootHidden = getComputedStyle(footEl).display === 'none';
                        bodyEl.classList.remove('live');
                    }
                    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: origClip });
                    return {
                        userCopied: copied[0] === 'My exact prompt',
                        savedUserClean: savedUser && savedUser.content === 'My exact prompt',
                        ansCopied: copied.length >= 2 && copied[1].includes('x = 1') && !copied[1].includes('weighing it'),
                        shown, hiddenAfter, followAfter, thinkCopied, thinkNoToggle, iconOnly,
                        footLeftAligned, liveFootHidden
                    };
                }""")
                check("8i. jump-to-bottom button and prompt/answer/thinking copy icons work cleanly",
                      polish == {"userCopied": True, "savedUserClean": True, "ansCopied": True,
                                 "shown": True, "hiddenAfter": True, "followAfter": True,
                                 "thinkCopied": True, "thinkNoToggle": True, "iconOnly": True,
                                 "footLeftAligned": True, "liveFootHidden": True}, repr(polish))
                ask_cards_ui = page.evaluate("""() => {
                    _renderAskCard({
                        run_id: 'run-ask-1',
                        decision_id: 'd1',
                        tool: 'run_bash',
                        destructive: true,
                        destructive_reason: 'Discards uncommitted file changes (git checkout/restore)',
                        destructive_cmd: 'git checkout HEAD -- src/civ.js'
                    });
                    const dCard = document.getElementById('ask-user-card');
                    const dStyle = dCard ? getComputedStyle(dCard) : null;
                    const dest = {
                        normalCase: !!dStyle && dStyle.textTransform === 'none',
                        leftAligned: !!dStyle && dStyle.textAlign === 'left',
                        hasTitle: !!dCard && dCard.textContent.includes('Confirm destructive action'),
                        hasTool: !!dCard && !!dCard.querySelector('.ask-card-tool') && dCard.querySelector('.ask-card-tool').textContent === 'run_bash',
                        hasReason: !!dCard && dCard.textContent.includes('Discards uncommitted file changes'),
                        hasCmd: !!dCard && dCard.querySelector('[data-ask-q]').textContent === 'git checkout HEAD -- src/civ.js',
                        hasAllowDeny: !!dCard && !!dCard.querySelector('.ask-btn-allow') && !!dCard.querySelector('.ask-btn-deny'),
                        noAutoClutter: !!dCard && !dCard.querySelector('.ask-aup-cb')
                    };
                    if (dCard) dCard.remove();
                    _renderAskCard({
                        run_id: 'run-ask-2',
                        decision_id: 'd2',
                        question: 'Should I keep the existing API format?'
                    });
                    const qCard = document.getElementById('ask-user-card');
                    const qStyle = qCard ? getComputedStyle(qCard) : null;
                    const qst = {
                        normalCase: !!qStyle && qStyle.textTransform === 'none',
                        leftAligned: !!qStyle && qStyle.textAlign === 'left',
                        hasTitle: !!qCard && qCard.textContent.includes('Agent needs your input'),
                        hasQ: !!qCard && qCard.querySelector('[data-ask-q]').textContent === 'Should I keep the existing API format?',
                        hasSendAndDecide: !!qCard && !!qCard.querySelector('.ask-btn-primary') && qCard.textContent.includes('Let agent decide')
                    };
                    if (qCard) qCard.remove();
                    return { dest, qst };
                }""")
                check("8j. ask_user and destructive-gate cards render clean, normal-case, left-aligned without regex/clutter",
                      all(ask_cards_ui["dest"].values()) and all(ask_cards_ui["qst"].values()),
                      repr(ask_cards_ui))
                ask_flow = page.evaluate("""async () => {
                    const card = () => document.getElementById('ask-user-card');
                    const ask = (over) => handleEvent({type: 'agent_asking', run_id: 'run-ask-3',
                        decision_id: 'd1', question: 'Q1', ...over});
                    const danger = {destructive: true, destructive_cmd: 'rm -rf build', decision_id: 'd2'};
                    const keep = [window.fetch, S.duoUntilFinished, S.askUserTimeoutSeconds];
                    const sent = [];
                    window.fetch = async (url, opt) => { sent.push(JSON.parse(opt.body)); return new Response('{}'); };
                    S.duoUntilFinished = true; S.askUserTimeoutSeconds = 60;
                    const out = {};
                    ask({});
                    out.questionCounts = !!document.getElementById('ask-user-countdown');
                    const first = card();
                    ask({question: 'Q1 again'});
                    out.sameDecisionKeepsCard = card() === first;
                    stopAskUserCountdown();
                    ask(danger);
                    out.newDecisionNewCard = card() !== first && card().classList.contains('ask-card-destructive');
                    out.dangerDoesNotCount = !document.getElementById('ask-user-countdown');
                    const type = (text) => { card().querySelector('input.ask-card-input').value = text; };
                    type('ok');
                    card().querySelector('.ask-btn-deny').click();
                    await new Promise(r => setTimeout(r, 30));
                    ask({...danger, decision_id: 'd3'});
                    type('yes');
                    card().querySelector('input.ask-card-input').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'}));
                    await new Promise(r => setTimeout(r, 30));
                    ask({...danger, decision_id: 'd4'});
                    card().querySelector('.ask-btn-allow').click();
                    await new Promise(r => setTimeout(r, 30));
                    out.sent = sent.map(x => x.decision_id + '=' + x.answer);
                    [window.fetch, S.duoUntilFinished, S.askUserTimeoutSeconds] = keep;
                    handleEvent({type: 'agent_resumed'});
                    if (card()) card().remove();
                    return out;
                }""")
                check("8j2. a decline note never confirms, a new decision gets a new card, no countdown on danger",
                      ask_flow == {"questionCounts": True, "sameDecisionKeepsCard": True,
                                   "newDecisionNewCard": True, "dangerDoesNotCount": True,
                                   "sent": ["d2=no: ok", "d3=no: yes", "d4=yes"]}, repr(ask_flow))
                plan_flow = page.evaluate("""async () => {
                    const card = () => document.getElementById('ask-user-card');
                    const plan = (id) => handleEvent({type: 'agent_asking', run_id: 'run-plan', decision_id: id,
                        tool: 'plan_review', question: 'Plan ready. Answer "go".\\n\\n1. a.py\\n   touch: main\\n\\n2. b.py'});
                    const keep = [window.fetch, S.duoUntilFinished, S.askUserTimeoutSeconds];
                    const sent = [];
                    window.fetch = async (url, opt) => { sent.push(JSON.parse(opt.body)); return new Response('{}'); };
                    S.duoUntilFinished = true; S.askUserTimeoutSeconds = 60;
                    const out = {};
                    plan('p1');
                    out.body = card().querySelector('.ask-card-q').textContent;
                    out.automatic = !!document.getElementById('ask-user-countdown') || !!card().querySelector('.ask-aup-toggle, .ask-btn-subtle');
                    card().querySelector('input.ask-card-input').value = 'leave b.py alone';
                    card().querySelector('.ask-btn-primary').click();
                    await new Promise(r => setTimeout(r, 30));
                    plan('p2');
                    card().querySelector('.ask-btn-allow').click();
                    await new Promise(r => setTimeout(r, 30));
                    out.sent = sent.map(x => x.decision_id + '=' + x.answer);
                    [window.fetch, S.duoUntilFinished, S.askUserTimeoutSeconds] = keep;
                    handleEvent({type: 'agent_resumed'});
                    if (card()) card().remove();
                    return out;
                }""")
                check("8j2b. the plan card shows the whole plan, starts or plans again, and never answers by itself",
                      plan_flow == {"body": "1. a.py\n   touch: main\n\n2. b.py", "automatic": False,
                                    "sent": ["p1=leave b.py alone", "p2=go"]}, repr(plan_flow))
                _keep_settings = payloads["settings"]
                payloads["settings"] = dict(_keep_settings, duo_planner_max_tokens=0, lsp_idle_timeout_s=0)
                zero_ui = page.evaluate("""async () => { await loadSettings();
                    return [S.duoPlannerMaxTokens, document.getElementById('duo-planner-maxtokens-inp').value,
                            document.getElementById('lsp-idle-input').value]; }""")
                planner_rows = []
                for _planner_on in (False, True):
                    payloads["settings"] = dict(_keep_settings, duo_planner_enabled=_planner_on)
                    planner_rows.append(page.evaluate("""async () => { await loadSettings();
                        return ['duo-plan-approval-row', 'duo-chunking-row'].map(id => document.getElementById(id).style.display !== 'none'); }"""))
                check("8j2c. the rows below the planner follow it when the page loads, not only on a click",
                      planner_rows == [[False, False], [True, True]], repr(planner_rows))
                payloads["settings"] = _keep_settings
                page.evaluate("loadSettings()")
                check("8j3. a saved 0 (no output limit, never close) is shown as 0",
                      zero_ui == [0, "0", "0"], repr(zero_ui))
                save_ui = page.evaluate("""async () => {
                    const keep = window.fetch;
                    const row = () => { const el = document.createElement('span'); return el; };
                    const save = async (reply) => {
                        window.fetch = async () => reply();
                        const entry = {key: 'lsp_wait_s_demo', value: 5, default: 5, apply_mode: 'live'};
                        const st = row();
                        await _advSaveEntry(entry, 9, st, null, null);
                        return [st.textContent, entry.value];
                    };
                    const out = {
                        http500: await save(() => new Response('{"error": "disk full"}', {status: 500})),
                        offline: await save(() => { throw new Error('offline'); }),
                        stale: await save(() => new Response(JSON.stringify({stripped: ['lsp_wait_s_demo']}))),
                        ok: await save(() => new Response('{"settings_rev": 1}')),
                    };
                    window.fetch = keep;
                    return out;
                }""")
                check("8j4. a failed or stale settings save says so and keeps the old value",
                      save_ui["http500"][0].startswith("Save failed") and "disk full" in save_ui["http500"][0]
                      and save_ui["offline"][0].startswith("Save failed")
                      and save_ui["stale"][0].startswith("Save failed")
                      and [v for _, v in (save_ui["http500"], save_ui["offline"], save_ui["stale"])] == [5, 5, 5]
                      and save_ui["ok"] == ["Saved", 9], repr(save_ui))
                chat_cards = page.evaluate("""async () => {
                    const keep = window.fetch;
                    const one = (id, ws) => ({id, title: 'Chat ' + id, workspace: ws, msg_count: 1, tokens: 300,
                                              bytes: 4900, updated_at: '2026-12-20T04:28:11'});
                    window.fetch = async (u, o) => String(u).startsWith('/chats')
                        ? new Response(JSON.stringify({chats: [one('w1', 'C:/work/proj'), one('w2', '')]}))
                        : keep(u, o);
                    const backTo = document.querySelector('.tab.on');
                    document.querySelector('.tab[data-p="chats"]').click();
                    await loadChatHistory();
                    window.fetch = keep;
                    const cards = [...document.querySelectorAll('#chat-history-list .chat-hist-item')].map(it => {
                        const ws = it.querySelector('.chat-hist-ws');
                        return {h: Math.round(it.getBoundingClientRect().height), ws: ws.textContent,
                                align: getComputedStyle(ws).textAlign,
                                meta: it.querySelector('.chat-hist-meta').textContent};
                    });
                    if (backTo) backTo.click();
                    return cards;
                }""")
                page.evaluate("loadChatHistory()")
                check("8j6. chat cards: the default-workspace line is a normal line, the time has no 'T'",
                      len(chat_cards) == 2 and min(c["h"] for c in chat_cards) > 20 and all(c["align"] != "center" for c in chat_cards)
                      and max(c["h"] for c in chat_cards) - min(c["h"] for c in chat_cards) < 12
                      and not any(re.search(r"\d{4}-\d\d-\d\dT\d", c["meta"]) for c in chat_cards),
                      repr(chat_cards))
                insight_groups = page.evaluate("""async () => {
                    const keep = window.fetch;
                    const n = (t, ws, at) => ({insight: t, workspace: ws, saved_at: at,
                                              merge_count: 1, source: 'run', trigger_path: ''});
                    window.fetch = async (u, o) => String(u).startsWith('/soul/insights')
                        ? new Response(JSON.stringify({total: 3, insights: [
                            n('newest b', 'C:/work/b', '2026-12-20T10:00:00'),
                            n('newer a', 'C:/work/a', '2026-12-10T10:00:00'),
                            n('older a', 'C:/work/a', '2026-12-01T10:00:00')]}))
                        : keep(u, o);
                    await loadSoulInsights();
                    window.fetch = keep;
                    return [...document.querySelectorAll('#insights-list .insight-group')].map(g => ({
                        title: g.querySelector('summary').title, open: g.open,
                        rows: [...g.querySelectorAll('.note-row')].map(r => r.textContent.includes('2026-12')
                            ? r.textContent.match(/(newest b|newer a|older a)/)[0] : '?')}));
                }""")
                check("8j7. insights grouped by project, the newest group open, newest note first",
                      insight_groups == [{"title": "C:/work/b", "open": True, "rows": ["newest b"]},
                                         {"title": "C:/work/a", "open": False, "rows": ["newer a", "older a"]}],
                      repr(insight_groups))
                skill_rows = page.evaluate("""async () => {
                    const keep = window.fetch;
                    const posted = [], deleted = [], delAsked = [];
                    window.fetch = async (u, o) => {
                        const path = String(u).split('?')[0];
                        if (path === '/skills') return new Response(JSON.stringify({skills: [
                            {name: 'pdf-tools', description: 'Work with PDF files.', trigger_keywords: ['pdf tools'],
                             trigger_paths: [], enabled: false, source: 'user', scope: 'global',
                             derived_triggers: true, path: 'C:/h/.hivemind/skills/pdf-tools/SKILL.md', body: '# PDF\\nUse pypdf.'}]}));
                        if (path === '/skills/toggle') { posted.push(JSON.parse(o.body)); return new Response('{"ok":true}'); }
                        if (path === '/skills/delete') { deleted.push(JSON.parse(o.body)); return new Response('{"ok":true}'); }
                        if (path === '/settings' && !(o && o.method)) return new Response('{"skills_model_select": false}');
                        return keep(u, o);
                    };
                    const backTo = document.querySelector('.tab.on');
                    document.querySelector('.tab[data-p="agents"]').click();
                    const sab = document.getElementById('special-agents-body');
                    const sabWas = sab.style.display;
                    sab.style.display = 'block';
                    await loadSkillsUI();
                    const item = document.querySelector('#skills-list details.skill-item');
                    item.querySelector('.skill-on label').click();
                    item.querySelector('.skill-auto label').click();
                    await new Promise(r => setTimeout(r, 50));
                    const openAfterSwitch = item.open;
                    item.querySelector('summary').click();
                    await loadSkillsUI('skills-list-soul');
                    const soulSw = document.querySelector('#skills-list-soul input[data-setting="skills_model_select"]');
                    const was = soulSw.checked;
                    soulSw.click();
                    const synced = document.querySelector('#skills-list input[data-setting="skills_model_select"]').checked === !was;
                    soulSw.click();
                    const res = {tools: !!document.querySelector('#skills-list .skill-tools .skill-import'),
                                 soulSettings: [...document.querySelectorAll('#skills-list-soul .skill-setting input')].map(i => i.dataset.setting),
                                 agentsSettings: [...document.querySelectorAll('#skills-list .skill-setting input')].map(i => i.dataset.setting),
                                 synced,
                                 modelSel: ['#skills-list', '#skills-list-soul'].map(id =>
                                     !!document.querySelector(id + ' select[data-setting="skills_model"]')),
                                 thinkSel: ['#skills-list', '#skills-list-soul'].map(id =>
                                     !!document.querySelector(id + ' select[data-setting="skills_thinking"]')),
                                 openAfterSwitch, open: item.open, posted,
                                 body: item.querySelector('.skill-body').textContent,
                                 bodyVisible: item.querySelector('.skill-body').getBoundingClientRect().height > 0,
                                 head: item.querySelector('summary').textContent};
                    const keepConfirm = window.confirm;
                    let yes = false;
                    window.confirm = t => { delAsked.push(t); return yes; };
                    const del = item.querySelector('.skill-del');
                    res.delVisible = del.getBoundingClientRect().height > 0;
                    del.click();
                    await new Promise(r => setTimeout(r, 30));
                    res.deletedOnNo = deleted.length;
                    yes = true;
                    del.click();
                    await new Promise(r => setTimeout(r, 50));
                    window.confirm = keepConfirm;
                    res.deleted = deleted;
                    res.delAsked = delAsked[0];
                    const chipEl = document.getElementById('h-skills-label');
                    res.chip = [
                        [[{name: 'a', enabled: true}, {name: 'b', enabled: false}], {}],
                        [[{name: 'a', enabled: true}], {skills_model_select: true}],
                        [[], {skills_model_select: true}],
                        [[{name: 'a', enabled: true, auto: false}], {skills_model_select: false}],
                    ].map(c => { _updateSkillsChip(c[0], c[1]); return chipEl.textContent; });
                    // clicking the header chip expands a collapsed sidebar
                    document.body.classList.add('sidebar-collapsed');
                    openSkillsPage();
                    res.chipExpandedSidebar = !document.body.classList.contains('sidebar-collapsed');
                    // an automation with chosen skills saves their names
                    let saved = null;
                    window.fetch = async (u, o) => {
                        if (String(u).startsWith('/skills')) return new Response(JSON.stringify({skills: [{name: 'pdf-tools'}, {name: 'other'}]}));
                        if (String(u).startsWith('/automations') && o && o.method) { saved = JSON.parse(o.body); return new Response('{"ok":true}'); }
                        return keep(u, o);
                    };
                    automationNew();
                    _autoField('auto-prompt', 'weekly report');
                    _autoField('auto-skills', 'pick');
                    await automationSkillsChanged();
                    document.querySelector('#auto-skills-pick input[value="pdf-tools"]').click();
                    await automationSave();
                    res.autoSkills = saved && saved.skills;
                    // a picked skill the new workspace lacks stays visible and can be unticked
                    automationNew();
                    _autoSetSkills(['gone', 'other']);
                    await automationSkillsChanged();
                    const gone = document.querySelector('#auto-skills-pick input[value="gone"]');
                    res.goneShown = !!gone && gone.checked;
                    if (gone) gone.click();
                    res.afterUntick = _autoSkillsPicked.slice();
                    automationCancel();
                    // a refused request is an error, and the settings above stay usable
                    window.fetch = async (u, o) => String(u).startsWith('/skills')
                        ? new Response('{"error":"workspace does not exist"}', {status: 400})
                        : String(u) === '/settings' && !(o && o.method) ? new Response('{}') : keep(u, o);
                    await loadSkillsUI();
                    const listEl = document.getElementById('skills-list');
                    res.refused = listEl.textContent.includes('workspace does not exist')
                        && !listEl.textContent.includes('No skills yet') && !!listEl.querySelector('.skill-head');
                    // the page's copy of the settings follows the server's merge
                    const keepLast = S._lastSettings;
                    S._lastSettings = {agents: {direct: {model: 'a', temperature: 1}, judge: {model: 'j'}}, x: 1};
                    _rememberSavedSettings({agents: {direct: {model: 'b'}}, git_token: 'secret', x: 2, y: 3}, ['y']);
                    res.merged = JSON.stringify(S._lastSettings);
                    S._lastSettings = keepLast;
                    // New Chat leaves the old chat's project: the skills follow
                    let asked = 0;
                    window.fetch = async (u, o) => {
                        if (String(u).startsWith('/skills')) { asked++; return new Response('{"skills":[{"name":"other"}]}'); }
                        if (u === '/soul/insights/forget') return new Response('{"ok":true}');
                        if (String(u).startsWith('/memory/clear_session')) return new Response('{"ok":true}');
                        if (String(u).startsWith('/workspace/placeholder')) return new Response('{"count":0}');
                        return keep(u, o);
                    };
                    await newChat();
                    await new Promise(r => setTimeout(r, 50));
                    res.newChatAsked = asked > 0;
                    // a step goes away again; a kept line stays and opens to its
                    // notes; a new skill comes with its own switch
                    const chat = document.getElementById('chat');
                    const say = (d) => EVENT_HANDLERS['status'](d);
                    say({content: 'Updating notes'});
                    say({content: 'Project notes: 1 new, 1 removed', keep: true, notes: [
                        {state: 'new', insight: '<b>Call</b> saveSlots() first', workspace: 'C:/w'},
                        {state: 'removed', insight: 'gone', workspace: 'C:/w'}]});
                    say({content: 'New skill: other', keep: true, skill: 'other'});
                    await new Promise(r => setTimeout(r, 100));
                    const line = chat.querySelector('details.run-note');
                    res.runNotes = {step: !!document.getElementById('status-el'),
                        lines: chat.querySelectorAll('.run-note').length,
                        text: line.querySelector('.note-text').textContent};
                    line.querySelector('.note-del').click();
                    await new Promise(r => setTimeout(r, 50));
                    res.runNotes.left = [...line.querySelectorAll('.note-text')].map(n => n.textContent);
                    const newSkill = chat.querySelector('.run-note .skill-item');
                    res.runNotes.sw = newSkill.querySelectorAll('.skill-on input').length;
                    newSkill.querySelector('.skill-use').click();
                    res.runNotes.input = document.getElementById('input').value;
                    document.getElementById('input').value = '';
                    res.runTime = _fmtRunTime(913.6) + ' / ' + _fmtRunTime(8.25);
                    // skills_thinking stays in sync across panels
                    const st1 = document.querySelector('#skills-list select[data-setting="skills_thinking"]');
                    const st2 = document.querySelector('#skills-list-soul select[data-setting="skills_thinking"]');
                    if (st1 && st2) {
                        st1.value = 'medium';
                        st1.dispatchEvent(new Event('change', {bubbles: true}));
                        res.thinkSynced = st2.value === 'medium';
                    } else {
                        res.thinkSynced = false;
                    }
                    window.fetch = keep;
                    sab.style.display = sabWas;
                    if (backTo) backTo.click();
                    return res;
                }""")
                check("8j8. skills: a row per skill, the switch toggles without opening, the row opens to the text",
                      skill_rows["tools"] and not skill_rows["openAfterSwitch"] and skill_rows["open"]
                      and [{k: v for k, v in p.items() if k != "workspace"} for p in skill_rows["posted"]]
                      == [{"name": "pdf-tools", "enabled": True},
                          {"name": "pdf-tools", "auto": False}]
                      and skill_rows["body"] == "# PDF\nUse pypdf." and skill_rows["bodyVisible"]
                      and "pdf-tools" in skill_rows["head"] and "all projects" in skill_rows["head"]
                      and skill_rows["soulSettings"] == skill_rows["agentsSettings"]
                      == ["soul_skill_distillation", "soul_skill_writing", "skills_model_select"] and skill_rows["synced"]
                      and skill_rows["chip"] == ["skills: 1", "skills: auto", "skills: off", "skills: off"]
                      and skill_rows["chipExpandedSidebar"]
                      and skill_rows["modelSel"] == [True, True]
                      and skill_rows["thinkSel"] == [True, True]
                      and skill_rows["autoSkills"] == ["pdf-tools"],
                      repr(skill_rows))
                check("8j8b. skills: delete asks first, names the folder and sends exactly this skill",
                      skill_rows["delVisible"] and skill_rows["deletedOnNo"] == 0
                      and [(d["name"], d["path"]) for d in skill_rows["deleted"]]
                      == [("pdf-tools", "C:/h/.hivemind/skills/pdf-tools/SKILL.md")]
                      and "C:/h/.hivemind/skills/pdf-tools (the whole folder)" in skill_rows["delAsked"]
                      and "all projects" in skill_rows["delAsked"], repr(skill_rows))
                check("8j9. skills: missing picks stay visible, errors show, saved settings merge, New Chat refreshes",
                      skill_rows["goneShown"] and skill_rows["afterUntick"] == ["other"] and skill_rows["refused"]
                      and json.loads(skill_rows["merged"]) == {
                          "agents": {"direct": {"model": "b", "temperature": 1}, "judge": {"model": "j"}},
                          "x": 2, "git_token_saved": True}
                      and skill_rows["newChatAsked"]
                      and skill_rows["runNotes"] == {"step": False, "lines": 2, "left": ["gone"], "sw": 1,
                                                     "text": "<b>Call</b> saveSlots() first", "input": "/other "}
                      and skill_rows["runTime"] == "15m 14s / 8.3s"
                      and skill_rows["thinkSynced"],
                      repr({k: skill_rows[k] for k in ("goneShown", "afterUntick", "refused", "merged", "newChatAsked", "runNotes")}))
                _layout_js = """() => {
                    const r = (s) => document.querySelector(s).getBoundingClientRect();
                    return {chatH: Math.round(r('.chat-col').height), sbLeft: Math.round(r('#sidebar').left),
                            chatRight: Math.round(r('.chat-col').right),
                            rows: getComputedStyle(document.body).gridTemplateRows.split(' ').length,
                            tabsFit: document.querySelector('.tabs').scrollWidth <= document.querySelector('.tabs').clientWidth};
                }"""
                _vp = page.viewport_size
                page.set_viewport_size({"width": 1024, "height": 768})
                lay_mid = page.evaluate(_layout_js)
                page.set_viewport_size({"width": 900, "height": 800})
                lay_narrow = page.evaluate(_layout_js)
                page.set_viewport_size(_vp)
                check("8j5. medium and narrow windows: chat stays usable, sidebar beside or below it, no empty row",
                      lay_mid["chatH"] > 300 and lay_mid["sbLeft"] >= lay_mid["chatRight"] and lay_mid["tabsFit"]
                      and lay_narrow["rows"] == 3 and lay_narrow["chatH"] > 200 and lay_narrow["tabsFit"],
                      repr((lay_mid, lay_narrow)))
                mask_cut_ui = page.evaluate("""() => {
                    handleEvent({type: 'agent', content: 'direct', role: 'Direct'});
                    handleEvent({type: 'tool_call', name: 'edit_file', args: {path: 'src/a.js'}});
                    handleEvent({type: 'status', content: '🧹 Context masked: 58 stale tool output(s) removed — no summary needed.'});
                    const body = document.getElementById('ab-' + S.curAgent.tid);
                    const pick = (el) => el ? {text: el.textContent.trim(), cls: el.className} : null;
                    const mask = pick([...body.querySelectorAll('.ctx-cut')].pop());
                    handleEvent({type: 'status', content: '🧹 Emergency context eviction (no compression left): 3 stale tool output(s) replaced by recall markers.'});
                    const emergency = pick([...body.querySelectorAll('.ctx-cut')].pop());
                    return {mask, emergency};
                }""")
                check("8k. context masking and emergency eviction show the chat cut indicator",
                      mask_cut_ui["mask"] is not None
                      and "Context masked" in mask_cut_ui["mask"]["text"]
                      and "ctx-cut" in mask_cut_ui["mask"]["cls"]
                      and "warn" not in mask_cut_ui["mask"]["cls"]
                      and mask_cut_ui["emergency"] is not None
                      and "Emergency context eviction" in mask_cut_ui["emergency"]["text"]
                      and "ctx-cut warn" in mask_cut_ui["emergency"]["cls"],
                      repr(mask_cut_ui))

                # 8l. The page is still starting: the engine has no model yet, the settings come late.
                late, sent = {**payloads["settings"], "mode": "code_duo", "chat_autosave_enabled": False, "duo_planner_enabled": True, "ui_quickstart_done": True}, []

                def starting_page():
                    early = context.new_page()
                    early.route("**/models", lambda route: route.fulfill(json={"models": []}))
                    early.route("**/settings", lambda route: (time.sleep(1), route.fulfill(json=late)))
                    early.route("**/stream", lambda route: (sent.append(route.request.post_data_json), route.abort()))
                    early.goto(base_url + "/", wait_until="domcontentloaded")
                    early.wait_for_function("typeof sendMsg === 'function' && typeof loadSettings === 'function'")
                    return early

                early = starting_page()
                early.evaluate("document.getElementById('input').value = 'hello'; sendMsg(); sendMsg(); null")
                early.wait_for_timeout(3000)
                check("8l. a message sent while the page starts goes out once, with the saved settings",
                      [(b["mode"], b["duo_planner"]) for b in sent] == [("code_duo", True)],
                      repr([(b["mode"], b["duo_planner"]) for b in sent]))
                early.close()
                early = starting_page()
                early.wait_for_timeout(4000)
                check("8m. the settings do not wait for a first model", early.evaluate("S.duoPlannerEnabled === true"))
                early.close()
                early = starting_page()
                early.evaluate("setMode('simple'); null")
                early.wait_for_timeout(4000)
                check("8n. a mode chosen while the page starts stays", early.evaluate("S.mode") == "simple", repr(early.evaluate("S.mode")))
                early.close()

                with lock:
                    unmocked = list(unexpected_routes)
                check(
                    "9. zero_runtime_errors: no pageerror, console.error, HTTP >= 400, unmocked routes, or unexpected externals",
                    not page_errors
                    and not console_errors
                    and not bad_responses
                    and not unmocked
                    and not blocked_external,
                    f"page_errors={page_errors}, console_errors={console_errors}, bad_responses={bad_responses}, unmocked={unmocked}, blocked_ext={blocked_external}",
                )
            except PlaywrightError as pw_exc:
                failed += 1
                with lock:
                    unmocked = list(unexpected_routes)
                print(
                    f"  FAIL playwright_execution :: {pw_exc}\n"
                    f"    diagnostics: page_errors={page_errors}, console_errors={console_errors}, "
                    f"bad_responses={bad_responses}, unmocked={unmocked}, blocked_ext={blocked_external}"
                )
            finally:
                if context is not None:
                    context.close()
                if browser is not None:
                    browser.close()
    finally:
        server.shutdown()
        server.server_close()

    print(f"\nSUMMARY ui_playwright_smoke: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
