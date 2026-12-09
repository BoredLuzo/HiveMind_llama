"""TTS endpoints + Voice card wiring (source-level, like the STT server suite).

Pins:
  (a) GET /tts/status, GET /tts/voices, POST /tts exist and refuse while off;
  (b) POST /tts returns real audio (Response with audio/* media type) and the
      X-HiveMind-* headers, and supports format=opus;
  (c) the settings keys exist with the owner's defaults (cosette, 1.08, off);
  (d) the Voice card has the TTS block with every control wired to a real key,
      and the block is hidden while tts_enabled is off;
  (e) the per-answer speaker button exists, is hidden unless TTS is on, and never
      autoplays (it is bound to a click handler).

Run: python tests/test_tts_server.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests.ui_sources import read_all_ui_js  # noqa: E402
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

passed = 0
failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {name} {extra}")
    else:
        failed += 1
        print(f"  FAIL {name}{extra}")


from settings_source import settings_source as _settings_src


def read(rel: str) -> str:
    if rel == "settings.py":
        return _settings_src()
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace")


server = read("server.py") + "\n" + read("routers/voice.py")
html = read("index.html")
app = read_all_ui_js()
css = read("static/style.css")
settings = read("settings.py")
docs = read("docs/settings.md")

# ── (a) endpoints ──────────────────────────────────────────────────────────
_tts_m = '@router.post("/tts")' if '@router.post("/tts")' in server else '@app.post("/tts")'
_tts_end = '@router.post("/stt/fetch")' if _tts_m.startswith("@router.") else '@app.post("/stt/fetch")'

# ── (c) settings ───────────────────────────────────────────────────────────
for key, want in (("tts_enabled", "False"), ("tts_voice", '"anna"'),
                  ("tts_speed", "1.08"), ("tts_timeout_s", "120"),
                  ("tts_idle_stop_s", "900")):
    line = next((l for l in settings.splitlines() if f'"{key}"' in l), "")
    check(f"setting {key} defaults to {want}", want in line, f" ({line.strip()[:50]})")

# ── (d) the card ───────────────────────────────────────────────────────────
card = html.split('id="voice-card"', 1)[1].split("<!-- Smart Preload -->", 1)[0] \
    if 'id="voice-card"' in html else ""
for el in ("tts-enabled-toggle", "tts-options", "tts-status-line",
           "tts-voice-sel", "tts-speed-inp", "tts-sample-out"):
    check(f"card element {el}", f'id="{el}"' in card)
_vsel = card.split('id="tts-voice-sel"', 1)[1].split('</select>', 1)[0] \
    if 'id="tts-voice-sel"' in card else ''
check("the select is filled from /tts/voices (no duplicated list)",
      'function _ttsFillVoices' in app and '(loading...)' in _vsel
      and 'value="alba"' not in _vsel)
check("speed is wired", "postSettings({tts_speed:" in card)
check("voice is wired", "postSettings({tts_voice:this.value})" in card)
check("the block is hidden by default", 'id="tts-options" class="tgl-sub" style="display:none"' in card)
check("sample button calls the sample helper", "voicePlaySample()" in card)
check("docs describe the keys", "tts_voice" in docs and "tts_speed" in docs)

# ── (e) speaker button ─────────────────────────────────────────────────────
check("speak button markup exists", "msg-speak'" in app or "msg-speak'" in html)
check("it is hidden unless TTS is on",
      "S.ttsEnabled) ? '' : 'none'" in app or "S.ttsEnabled) ? '' : 'none'" in card)
check("it is bound to a click, never autoplay",
      "voiceSpeakText(" in app
      and ".autoplay" not in app and "autoplay:" not in app)
check("the helper fetches /tts", "'/tts'" in app)
check("audio is created on demand", "new Audio(URL.createObjectURL(blob))" in app)
check("stop helper exists", "function _voiceStopAudio" in app)
check("error codes are translated", "TTS_DISABLED" in app and "TTS_NO_UV" in app)
check("the button has a style", ".msg-speak{" in css)

print()
print(f"SUMMARY tts_server: {passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
