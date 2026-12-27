# -*- coding: utf-8 -*-
"""Settings changed in the browser arrive on the server and stay: the model of
"Speech to text", and several quick changes in a row.

Run: python tests/test_voice_card_page.py
Exit 0 = all pass (or skip without Playwright/Chromium), exit 1 = failure.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests._harness import Harness

TMP = Path(tempfile.mkdtemp(prefix="hm_voice_card_"))
os.environ["HIVEMIND_SESSIONS_DIR"] = str(TMP / "sessions")
os.environ["HIVEMIND_MODELS_DIR"] = str(TMP / "models")  # never a real model

import settings as settings_module

settings_module.SETTINGS_FILE = TMP / "settings.json"
settings_module.SETTINGS_FILE.write_text(json.dumps({"ui_quickstart_done": True, "stt_enabled": True,
                                                      "stt_model": "parakeet-q4k"}), encoding="utf-8")

import uvicorn

import server
from context.chat import init_chat_context
from core import state, stt_engine

h = Harness()
check = h.check


def soon(what, seconds: float = 5.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if what():
            return True
        time.sleep(0.02)
    return False


def saved(key: str):
    return settings_module.load_settings().get(key)


def model_choice(page) -> None:
    page.wait_for_function("document.getElementById('stt-model-sel').options.length > 3")
    chosen = "document.getElementById('stt-model-sel').selectedOptions[0]"
    before = page.evaluate(chosen + ".value")
    other = next(key for key in stt_engine.MODELS if key != before)
    page.evaluate("""key => { const s = document.getElementById('stt-model-sel');
        s.value = key; s.dispatchEvent(new Event('change')); }""", other)
    check("the status follows the choice", soon(
        lambda: stt_engine.MODELS[other].label in (page.text_content("#stt-status-line") or "")),
        str(page.text_content("#stt-status-line")))
    default = stt_engine.MODELS[stt_engine.resolve_model()].label
    hint = page.text_content("#stt-model-hint") or ""
    check("the hint names the default, not the choice", default in hint and " MB, " in hint and "GB RAM" in hint, hint)
    page.evaluate("_voiceCardRefresh()")
    check("the choice is saved and does not jump back",
          page.evaluate(chosen + ".value") == other and saved("stt_model") == other)
    check("it says what is missing", "(not installed)" in page.evaluate(chosen + ".textContent"))
    with mock.patch.object(stt_engine, "model_path", return_value=TMP / "model.bin"):
        page.evaluate("_voiceCardRefresh()")
        check("and no longer after the download", "(not installed)" not in page.evaluate(chosen + ".textContent"))


def shows_what_is_saved(page) -> None:
    shown = "['stt-threads-sel', 'stt-max-seconds'].map(id => document.getElementById(id).value)"
    check("no thread number chosen reads as auto", page.evaluate(shown) == ["0", "300"], str(page.evaluate(shown)))
    page.evaluate("Promise.all([postSettings({stt_threads: 6}), postSettings({stt_max_seconds: 90})])")
    page.reload()
    page.wait_for_function("S.sttEnabled && document.getElementById('stt-model-sel').options.length > 3")
    check("chosen numbers are shown after a reload", page.evaluate(shown) == ["6", "90"], str(page.evaluate(shown)))


def quick_changes(page) -> None:
    page.evaluate("""async () => {
        const real = window.fetch, wait = ms => new Promise(r => setTimeout(r, ms));
        let delay = 300;
        window.fetch = async (url, opts) => { if (url === '/settings' && opts) await wait(delay); return real(url, opts); };
        postSettings({stt_threads: 2}); await wait(200);
        postSettings({stt_language: 'de'}); await wait(200);
        delay = 0;
        postSettings({stt_max_seconds: 120}); await wait(500);
        window.fetch = real;
    }""")
    check("quick changes are all saved", soon(lambda: (saved("stt_threads"), saved("stt_language"), saved("stt_max_seconds"))
                                              == (2, "de", 120)))
    page.evaluate("void postSettings({stt_threads: 4})")
    check("and so is the next one", soon(lambda: saved("stt_threads") == 4), str(saved("stt_threads")))


def main() -> int:
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError:
        print("SKIP: playwright is not installed")
        return 0
    server.app.router.on_startup.clear()  # no model, tray or gateway in a test
    server.app.router.on_shutdown.clear()
    init_chat_context(TMP / "sessions")
    state._registry["direct"] = "demo:7b"  # without any model the page waits for one
    web = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=0, log_level="error"))
    threading.Thread(target=web.run, daemon=True).start()
    soon(lambda: web.started, 20)
    port = web.servers[0].sockets[0].getsockname()[1]
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except PlaywrightError as exc:
            print(f"SKIP: Chromium does not start: {exc}")
            return 0
        page = browser.new_page()
        page.set_default_timeout(8000)
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_function("S.sttEnabled", timeout=15000)
        model_choice(page)
        shows_what_is_saved(page)
        quick_changes(page)
        browser.close()
    web.should_exit = True
    return h.finish("voice_card_page")


if __name__ == "__main__":
    sys.exit(main())
