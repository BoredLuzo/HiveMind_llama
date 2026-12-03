"""Regression tests for Zero-VRAM App Window toggle, launcher, Playwright --disable-gpu, and CSS.

Run: python tests/test_low_vram_ui_launch.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

passed = 0
failed = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {label}")
    else:
        failed += 1
        print(f"  FAIL  {label}{(' — ' + detail) if detail else ''}")


def test_settings_schema() -> None:
    from settings_defaults import DEFAULT_SETTINGS, SETTINGS_UI_META

    check("1a DEFAULT_SETTINGS exposes ui_low_vram_app_window=False",
          DEFAULT_SETTINGS.get("ui_low_vram_app_window") is False)
    meta = SETTINGS_UI_META.get("ui_low_vram_app_window") or {}
    check("1b SETTINGS_UI_META registers ui_low_vram_app_window",
          meta.get("group") == "general" and meta.get("apply_mode") == "restart", repr(meta))


def test_launch_ui_browser_and_endpoint() -> None:
    from routers import core as rc

    spawned: list[list[str]] = []

    def _fake_popen(cmd, **kw):
        spawned.append(list(cmd))
        return SimpleNamespace(pid=12345)

    with patch.object(rc, "_find_chromium_app_browser", return_value=r"C:\Edge\msedge.exe"), \
         patch.object(rc._subprocess, "Popen", side_effect=_fake_popen):
        ok, launcher = rc.launch_ui_browser("http://localhost:8001", low_vram_app=True)
    check("2a low_vram_app launches Edge/Chrome with --app, --disable-gpu, --disable-gpu-compositing, and --user-data-dir",
          ok is True
          and launcher == "msedge.exe"
          and len(spawned) == 1
          and "--app=http://localhost:8001" in spawned[0]
          and "--disable-gpu" in spawned[0]
          and "--disable-gpu-compositing" in spawned[0]
          and any(a.startswith("--user-data-dir=") for a in spawned[0]),
          repr(spawned))

    opened: list[str] = []
    with patch.object(rc, "_find_chromium_app_browser", return_value=None), \
         patch.object(rc._webbrowser, "open", side_effect=lambda u: opened.append(u)):
        ok_fb, launcher_fb = rc.launch_ui_browser("http://localhost:8001", low_vram_app=True)
    check("2b falls back cleanly to default browser when Chromium/Edge is absent",
          ok_fb is False and launcher_fb == "default_browser" and opened == ["http://localhost:8001"])

    bad_rejected = False
    try:
        rc.launch_ui_browser("https://evil.example.com", low_vram_app=True)
    except ValueError:
        bad_rejected = True
    check("2c refuses non-loopback UI URLs", bad_rejected)

    req_bad = SimpleNamespace(headers={"host": "evil.example.com:8001"})
    resp_bad = asyncio.run(rc.post_ui_open_app_window(req_bad))  # type: ignore[arg-type]
    check("2d POST /ui/open_app_window rejects non-loopback Host with 403",
          getattr(resp_bad, "status_code", None) == 403)

    req_ok = SimpleNamespace(headers={"host": "localhost:8001"})
    with patch.object(rc, "launch_ui_browser", return_value=(True, "msedge.exe")):
        resp_ok = asyncio.run(rc.post_ui_open_app_window(req_ok))  # type: ignore[arg-type]
    check("2e POST /ui/open_app_window succeeds on loopback Host",
          isinstance(resp_ok, dict) and resp_ok.get("ok") is True and resp_ok.get("launcher") == "msedge.exe",
          repr(resp_ok))


def test_playwright_and_ui_wiring() -> None:
    browser_src = (ROOT / "tools" / "browser.py").read_text(encoding="utf-8")
    check("3a tools/browser.py passes --disable-gpu to Playwright Chromium launch",
          '"--disable-gpu"' in browser_src and "args=_chromium_cpu_args" in browser_src)

    html = (ROOT / "index.html").read_text(encoding="utf-8")
    sio = (ROOT / "static" / "js" / "settings_io.js").read_text(encoding="utf-8")
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    check("3b index.html & settings_io.js wire #ui-low-vram-app-toggle and openLowVramAppWindow()",
          'id="ui-low-vram-app-toggle"' in html
          and 'onclick="openLowVramAppWindow()"' in html
          and "ui_low_vram_app_window" in sio
          and "async function openLowVramAppWindow()" in sio)
    check("3c static/style.css has no backdrop-filter:blur GPU render targets",
          "backdrop-filter:blur" not in css)


if __name__ == "__main__":
    test_settings_schema()
    test_launch_ui_browser_and_endpoint()
    test_playwright_and_ui_wiring()
    print(f"\nResult: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
