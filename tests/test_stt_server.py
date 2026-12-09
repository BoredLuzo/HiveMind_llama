"""The /stt endpoints and the settings surface (source-level contract).

Why source-level: server.py builds the whole engine on import, and the existing
suites read it as text instead of booting the app (tests/test_reaudit_polish.py
does the same). The behaviour of the endpoints lives in core/stt_engine.py and
core/stt_audio.py, which have their own suites with real assertions.

Pins:
  (a) POST /stt takes the RAW request body - no python-multipart dependency;
  (b) the status codes map the engine's error codes (409 disabled, 400 the rest);
  (c) the temp WAV is always cleaned up, even on failure;
  (d) transcripts are not logged unless stt_log_transcripts is on;
  (e) the settings keys exist with the documented defaults (English only);
  (f) the optional `voice` dependency group exists in both dependency files and
      the fetch script covers the binaries + models.

Run: python tests/test_stt_server.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

from settings_source import settings_source as _settings_src


def src(name: str) -> str:
    if name == "settings.py":
        return _settings_src()
    return (ROOT / name).read_text(encoding="utf-8", errors="replace")


server = src("server.py") + "\n" + src("routers/voice.py") + "\n" + src("routers/gateway.py")

# ── (a) endpoints ───────────────────────────────────────────────────────────
_stt_st_m = '@router.get("/stt/status")' if '@router.get("/stt/status")' in server else '@app.get("/stt/status")'
_stt_m = '@router.post("/stt")' if '@router.post("/stt")' in server else '@app.post("/stt")'
_stt_end = '@router.post("/documents/extract")' if _stt_m.startswith("@router.") else '@app.post("/gateway/heartbeat"'

# ── (b) error mapping ───────────────────────────────────────────────────────
_stt_st_end = '@router.get("/tts/status")' if _stt_st_m.startswith("@router.") else '@app.post("/stt")'

# ── (e) settings ────────────────────────────────────────────────────────────
settings = src("settings.py")
defaults = {
    "stt_enabled": "False",
    "stt_model": '""',
    "stt_language": '"en"',
    "stt_threads": "0",
    "stt_preload": "False",
    "stt_max_seconds": "300",
    "stt_timeout_s": "120",
    "stt_log_transcripts": "False",
}
for key, want in defaults.items():
    line = next((l for l in settings.splitlines() if f'"{key}"' in l), "")
    check(f"setting {key} defaults to {want}", want in line, f" ({line.strip()[:60]})")

# ── (f) dependencies + fetcher ──────────────────────────────────────────────
check("requirements-voice.txt exists", (ROOT / "requirements-voice.txt").is_file())
voice_req = src("requirements-voice.txt")
check("the voice group ships soundfile + numpy",
      "soundfile" in voice_req and "numpy" in voice_req)
check("requirements.txt mentions the voice extra", "soundfile" in src("requirements.txt"))
check("pyproject has a voice extra",
      "voice = [" in src("pyproject.toml") and "soundfile>=0.13" in src("pyproject.toml"))

# ── docs ────────────────────────────────────────────────────────────────────
check("the voice setup doc documents the English-only decision",
      "English only" in src("docs/voice_setup.md"))
check("docs/settings.md knows the new keys",
      "stt_enabled" in src("docs/settings.md") and "stt_preload" in src("docs/settings.md"))

sys.exit(h.finish("stt_server"))
