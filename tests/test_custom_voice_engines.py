"""Generic Custom Voice Engines tests (OpenAI-compatible HTTP + Active Audio Slots).

Runs a tiny local HTTP stub simulating any OpenAI-compatible audio engine
(/props, /v1/audio/speech, /v1/audio/transcriptions) so the full stack is
verified without GPU or external binaries.

Covers:
  (a) ModelSlot.audio_active lifecycle & LlamaServerManager.find_audio_slot()
      generic discovery (server /props truth > profile capabilities.audio);
  (b) core/tts_engine.py audio_slot + custom_http backends: URL normalization,
      dynamic profile tts_voices, OpenAI response_format='wav' + model + voice,
      optional Bearer auth env var, TTS_NO_AUDIO_SLOT / TTS_NO_CUSTOM_URL /
      TTS_BAD_URL, legacy omni_slot alias, and Pocket cooldown isolation;
  (c) core/stt_engine.py audio_slot + custom_http backends: OpenAI standard
      multipart/form-data upload, raw WAV fallback on 415 for audio_slot,
      status() without polluting MODELS, STT_NO_AUDIO_SLOT / STT_NO_CUSTOM_URL /
      STT_BAD_URL / STT_EMPTY;
  (d) backend/llama_client.py input_audio conversion (alone and combined with
      image_url + text), _has_audio detection, and _strip_audio_parts safety;
  (e) routers/voice.py, settings_defaults.py, index.html, voice.js,
      docs/voice_setup.md wiring pins & zero private-engine hardcoding.

Run: python tests/test_custom_voice_engines.py
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from backend.llama_client import LlamaClient, _convert_messages  # noqa: E402
from backend.llama_server_manager import LlamaServerManager  # noqa: E402
from backend.llama_slots import ModelSlot  # noqa: E402
from core import stt_engine, tts_audio, tts_engine  # noqa: E402
from settings_defaults import DEFAULT_SETTINGS, SETTINGS_UI_META  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tests.ui_sources import read_all_ui_js  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


def _make_wav(seconds: float = 1.5, sr: int = 24000) -> bytes:
    n = int(seconds * sr)
    t = np.arange(n) / sr
    sig = (0.35 * np.sin(2 * np.pi * 220 * t)) * 12000
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(sig.astype("<i2").tobytes())
    return buf.getvalue()


STUB_WAV = _make_wav()


class _StubVoiceHandler(BaseHTTPRequestHandler):
    speech_payloads: list[dict] = []
    speech_auth: list[str] = []
    stt_requests: list[tuple[str, bytes, str]] = []
    stt_reply: str = "Hello from custom voice engine."
    stt_reject_multipart: bool = False

    def log_message(self, *args):
        pass

    def do_GET(self):  # noqa: N802
        if self.path == "/props":
            body = json.dumps({
                "engine": "stub-audio",
                "total_slots": 1,
                "modalities": {"vision": True, "audio": True},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        ctype = str(self.headers.get("Content-Type") or "")
        auth = str(self.headers.get("Authorization") or "")
        if self.path == "/v1/audio/speech":
            _StubVoiceHandler.speech_auth.append(auth)
            try:
                _StubVoiceHandler.speech_payloads.append(json.loads(raw.decode("utf-8")))
            except (ValueError, UnicodeDecodeError):
                _StubVoiceHandler.speech_payloads.append({})
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(STUB_WAV)))
            self.end_headers()
            self.wfile.write(STUB_WAV)
            return
        if self.path == "/v1/audio/transcriptions":
            if _StubVoiceHandler.stt_reject_multipart and "multipart/form-data" in ctype.lower():
                self.send_response(415)
                self.end_headers()
                return
            _StubVoiceHandler.stt_requests.append((ctype, raw, auth))
            body = json.dumps({"text": _StubVoiceHandler.stt_reply}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


class _DummyProc:
    def poll(self):
        return None


def main() -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _StubVoiceHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    try:
        # ── (a) Generic slot discovery & audio_active lifecycle ──────────────
        slot = ModelSlot(0)
        check("ModelSlot.audio_active defaults to None", slot.audio_active is None)
        slot.audio_active = True
        slot.model = "generic-audio:custom"
        slot.kill()
        check("ModelSlot.kill() resets audio_active to None", slot.audio_active is None)

        mgr = LlamaServerManager()
        s0, s1 = mgr._slots[0], mgr._slots[1]
        s0.model = "text-only:7b"
        s0.process = _DummyProc()
        s0.audio_active = False
        s0.last_used = 100.0
        s1.model = "any-audio-model:custom"
        s1.process = _DummyProc()
        s1.audio_active = True
        s1.last_used = 50.0
        found = mgr.find_audio_slot()
        check("find_audio_slot picks running slot with audio_active=True",
              found is s1 and found.model == "any-audio-model:custom")

        s1._loading = True
        check("find_audio_slot skips slots that are still loading",
              mgr.find_audio_slot() is None)
        s1._loading = False

        s1.audio_active = None
        with mock.patch("core.model_sampling._model_profile",
                        side_effect=lambda m: {"audio": m == "any-audio-model:custom"}):
            check("find_audio_slot falls back to profile capabilities.audio when audio_active is None",
                  mgr.find_audio_slot() is s1)

        # ── (b) TTS audio_slot & custom_http backends ────────────────────────
        backend_keys = {b["key"] for b in tts_engine.BACKENDS}
        check("audio_slot and custom_http are listed in tts_engine.BACKENDS",
              "audio_slot" in backend_keys and "custom_http" in backend_keys)
        check("resolve_backend maps legacy omni_slot to audio_slot and keeps custom_http",
              tts_engine.resolve_backend({"tts_backend": "omni_slot"}) == "audio_slot"
              and tts_engine.resolve_backend({"tts_backend": "custom_http"}) == "custom_http")
        check("custom_http is never hijacked by Pocket/Woof voice names",
              tts_engine.resolve_backend({"tts_backend": "custom_http"}, voice="anna") == "custom_http")

        # URL normalization
        check("TTS URL normalizer expands base URL, /v1, and keeps full path",
              tts_engine._normalize_openai_tts_url(base_url) == f"{base_url}/v1/audio/speech"
              and tts_engine._normalize_openai_tts_url(f"{base_url}/v1") == f"{base_url}/v1/audio/speech"
              and tts_engine._normalize_openai_tts_url(f"{base_url}/v1/audio/speech") == f"{base_url}/v1/audio/speech")

        bad_code = ""
        try:
            tts_engine._normalize_openai_tts_url("ftp://127.0.0.1:8880")
        except tts_engine.TtsError as exc:
            bad_code = exc.code
        check("non-HTTP custom TTS URL raises TTS_BAD_URL", bad_code == "TTS_BAD_URL")

        no_url_code = ""
        try:
            tts_engine.synthesize("Hi", {"tts_enabled": True, "tts_backend": "custom_http"})
        except tts_engine.TtsError as exc:
            no_url_code = exc.code
        check("empty custom TTS URL raises TTS_NO_CUSTOM_URL", no_url_code == "TTS_NO_CUSTOM_URL")

        fake_slot = ModelSlot(0)
        fake_slot.port = port
        fake_slot.model = "stub-audio:custom"
        fake_slot.audio_active = True

        # Dynamic profile tts_voices discovery for audio_slot
        with (
            mock.patch.object(tts_engine, "_find_audio_slot", return_value=(port, "stub-audio:custom", fake_slot)),
            mock.patch("model_configs.models_registry.get_profile",
                       return_value={"tts_voices": ["af_bella", {"key": "am_adam", "label": "Adam"}]}),
        ):
            vlist, def_v, _ = tts_engine.voices_for("audio_slot")
            check("audio_slot reads dynamic tts_voices from model profile",
                  [v[0] for v in vlist] == ["af_bella", "am_adam"] and def_v == "af_bella")

        with mock.patch.object(tts_engine, "_find_audio_slot", return_value=None):
            err_code = ""
            try:
                tts_engine.synthesize(
                    "Hello world.",
                    {"tts_enabled": True, "tts_backend": "audio_slot", "tts_voice": "female"},
                )
            except tts_engine.TtsError as exc:
                err_code = exc.code
            check("missing audio slot raises TTS_NO_AUDIO_SLOT", err_code == "TTS_NO_AUDIO_SLOT")

        # Pocket cooldown isolation + OpenAI payload verification
        tts_engine._cache.clear()
        prev_broken = tts_engine._state.get("broken_until", 0.0)
        tts_engine._state["broken_until"] = 9e12
        try:
            with mock.patch.object(
                tts_engine, "_find_audio_slot", return_value=(port, "stub-audio:custom", fake_slot)
            ):
                res = tts_engine.synthesize(
                    "Hallo aus HiveMind.",
                    {
                        "tts_enabled": True,
                        "tts_backend": "audio_slot",
                        "tts_voice": "male",
                        "tts_speed": 1.2,
                        "stt_language": "de",
                    },
                )
                last_p = _StubVoiceHandler.speech_payloads[-1]
                check("audio_slot TTS succeeds while Pocket cooldown is active and sends OpenAI WAV payload",
                      tts_audio.looks_like_wav(res["wav"])
                      and last_p.get("response_format") == "wav"
                      and last_p.get("model") == "stub-audio:custom"
                      and last_p.get("voice") == "male"
                      and last_p.get("language") == "de")
                check("audio_slot TTS clears slot in_flight counter after call",
                      fake_slot.in_flight == 0)

            with mock.patch.dict(os.environ, {"HIVEMIND_CUSTOM_TTS_API_KEY": "sk-test-tts"}):
                res_c = tts_engine.synthesize(
                    "Custom HTTP voice test.",
                    {
                        "tts_enabled": True,
                        "tts_backend": "custom_http",
                        "tts_custom_url": base_url,
                        "tts_custom_model": "kokoro",
                        "tts_custom_voice": "af_bella",
                        "tts_speed": 1.0,
                        "stt_language": "en",
                    },
                )
                last_c = _StubVoiceHandler.speech_payloads[-1]
                check("custom_http TTS sends OpenAI JSON, custom voice/model and Bearer auth",
                      tts_audio.looks_like_wav(res_c["wav"])
                      and last_c.get("model") == "kokoro"
                      and last_c.get("voice") == "af_bella"
                      and last_c.get("response_format") == "wav"
                      and _StubVoiceHandler.speech_auth[-1] == "Bearer sk-test-tts")
        finally:
            tts_engine._state["broken_until"] = prev_broken

        # ── (c) STT audio_slot & custom_http backends ────────────────────────
        check("audio_slot and custom_http are NOT inserted into stt_engine.MODELS",
              stt_engine.AUDIO_SLOT_KEY not in stt_engine.MODELS
              and stt_engine.CUSTOM_HTTP_KEY not in stt_engine.MODELS)
        check("stt_engine.resolve_model recognizes audio_slot, legacy omni_slot and custom_http",
              stt_engine.resolve_model({"stt_model": "audio_slot"}) == "audio_slot"
              and stt_engine.resolve_model({"stt_model": "omni_slot"}) == "audio_slot"
              and stt_engine.resolve_model({"stt_model": "custom_http"}) == "custom_http")

        with tempfile.TemporaryDirectory(prefix="hm_custom_stt_") as tmp:
            wav_p = Path(tmp) / "sample.wav"
            wav_p.write_bytes(STUB_WAV)

            with mock.patch.object(stt_engine, "_find_audio_slot", return_value=None):
                err_code = ""
                try:
                    stt_engine.transcribe(wav_p, settings={"stt_enabled": True, "stt_model": "audio_slot"})
                except stt_engine.SttError as exc:
                    err_code = exc.code
                check("missing audio slot raises STT_NO_AUDIO_SLOT", err_code == "STT_NO_AUDIO_SLOT")

            no_stt_url = ""
            try:
                stt_engine.transcribe(wav_p, settings={"stt_enabled": True, "stt_model": "custom_http"})
            except stt_engine.SttError as exc:
                no_stt_url = exc.code
            check("empty custom STT URL raises STT_NO_CUSTOM_URL", no_stt_url == "STT_NO_CUSTOM_URL")

            # Custom HTTP STT sends standard OpenAI multipart/form-data + optional Bearer auth
            _StubVoiceHandler.stt_reject_multipart = False
            _StubVoiceHandler.stt_reply = "Transcribed via custom HTTP server."
            with mock.patch.dict(os.environ, {"HIVEMIND_CUSTOM_STT_API_KEY": "sk-test-stt"}):
                txt_c = stt_engine.transcribe(
                    wav_p,
                    settings={
                        "stt_enabled": True,
                        "stt_model": "custom_http",
                        "stt_custom_url": base_url,
                        "stt_custom_model": "Systran/faster-whisper-small",
                        "stt_language": "en",
                    },
                )
                last_ct, last_raw, last_auth = _StubVoiceHandler.stt_requests[-1]
                check("custom_http STT posts OpenAI multipart/form-data and Bearer auth",
                      txt_c == "Transcribed via custom HTTP server."
                      and "multipart/form-data" in last_ct.lower()
                      and b"RIFF" in last_raw
                      and b"faster-whisper-small" in last_raw
                      and last_auth == "Bearer sk-test-stt")

            # audio_slot falls back to raw audio/wav if a minimal server rejects multipart with 415
            _StubVoiceHandler.stt_reject_multipart = True
            _StubVoiceHandler.stt_reply = "Raw WAV fallback transcript."
            with mock.patch.object(
                stt_engine, "_find_audio_slot", return_value=(port, "stub-audio:custom", fake_slot)
            ):
                txt_fb = stt_engine.transcribe(
                    wav_p, settings={"stt_enabled": True, "stt_model": "audio_slot"}
                )
                last_ct_fb, last_raw_fb, _ = _StubVoiceHandler.stt_requests[-1]
                check("audio_slot STT falls back cleanly to raw audio/wav on 415",
                      txt_fb == "Raw WAV fallback transcript."
                      and "audio/wav" in last_ct_fb.lower()
                      and last_raw_fb[:4] == b"RIFF"
                      and fake_slot.in_flight == 0)

                _StubVoiceHandler.stt_reject_multipart = False
                _StubVoiceHandler.stt_reply = "   "
                empty_code = ""
                try:
                    stt_engine.transcribe(wav_p, settings={"stt_enabled": True, "stt_model": "audio_slot"})
                except stt_engine.SttError as exc:
                    empty_code = exc.code
                check("blank STT transcript raises STT_EMPTY", empty_code == "STT_EMPTY")

            st_stt = stt_engine.status({"stt_enabled": True, "stt_model": "custom_http", "stt_custom_url": base_url})
            avail_keys = {m.get("key") for m in st_stt.get("available_models", [])}
            check("stt_engine.status exposes both audio_slot and custom_http",
                  "audio_slot" in avail_keys and "custom_http" in avail_keys
                  and st_stt.get("custom_configured") is True)

        # ── (d) Direct input_audio message conversion & safety guard ─────────
        b64_wav = base64.b64encode(STUB_WAV).decode("ascii")
        msgs_audio_only = [{"role": "user", "content": "What did I say?", "audio": [{"data": b64_wav, "format": "wav"}]}]
        conv = _convert_messages(msgs_audio_only)
        parts = conv[0]["content"]
        check("_convert_messages converts audio key into input_audio content part",
              isinstance(parts, list)
              and parts[0] == {"type": "input_audio", "input_audio": {"data": b64_wav, "format": "wav"}}
              and parts[1] == {"type": "text", "text": "What did I say?"})

        msgs_both = [{
            "role": "user",
            "content": "Describe both",
            "images": ["AAAA"],
            "audio": [f"data:audio/wav;base64,{b64_wav}"],
        }]
        conv_both = _convert_messages(msgs_both)
        p_types = [p.get("type") for p in conv_both[0]["content"]]
        check("_convert_messages supports images + audio + text together and strips data URL prefix",
              p_types == ["image_url", "input_audio", "text"]
              and conv_both[0]["content"][1]["input_audio"]["data"] == b64_wav)

        check("LlamaClient._has_audio detects raw audio key and input_audio parts",
              LlamaClient._has_audio(msgs_audio_only) is True
              and LlamaClient._has_audio(conv) is True
              and LlamaClient._has_audio([{"role": "user", "content": "plain"}]) is False)
        stripped = LlamaClient._strip_audio_parts(conv)
        check("LlamaClient._strip_audio_parts removes input_audio parts cleanly",
              LlamaClient._has_audio(stripped) is False
              and stripped[0]["content"] == [{"type": "text", "text": "What did I say?"}])

        # ── (e) Settings, Router, HTML, JS, Docs & zero private hardcoding ───
        choices = (SETTINGS_UI_META.get("tts_backend") or {}).get("choices", [])
        check("settings_defaults exposes audio_slot, custom_http and all custom voice keys",
              "audio_slot" in choices and "custom_http" in choices
              and all(k in DEFAULT_SETTINGS and k in SETTINGS_UI_META
                      for k in ("stt_direct_audio", "stt_custom_url", "stt_custom_model",
                                "tts_custom_url", "tts_custom_model", "tts_custom_voice")))

        voice_router = (ROOT / "routers" / "voice.py").read_text(encoding="utf-8", errors="replace")
        html_src = (ROOT / "index.html").read_text(encoding="utf-8", errors="replace")
        js_src = read_all_ui_js()
        voice_doc = (ROOT / "docs" / "voice_setup.md").read_text(encoding="utf-8", errors="replace")
        tts_src = (ROOT / "core" / "tts_engine.py").read_text(encoding="utf-8", errors="replace")
        stt_src = (ROOT / "core" / "stt_engine.py").read_text(encoding="utf-8", errors="replace")

        check("routers/voice.py allows audio_slot and custom_http",
              '"audio_slot"' in voice_router and '"custom_http"' in voice_router)
        check("index.html wires custom TTS/STT inputs and audio_slot/custom_http options",
              'value="audio_slot"' in html_src and 'value="custom_http"' in html_src
              and 'id="tts-custom-url"' in html_src and 'id="stt-custom-url"' in html_src
              and 'id="stt-direct-audio-toggle"' in html_src)
        check("JS wires custom_http error codes, status and pendingAudio",
              "TTS_NO_CUSTOM_URL" in js_src and "STT_NO_CUSTOM_URL" in js_src
              and "pendingAudio" in js_src and "sttDirectAudio" in js_src)
        check("docs/voice_setup.md documents generic custom voice engines without private hardcoding",
              "Custom Voice Engines" in voice_doc
              and "custom_http" in voice_doc
              and "audio_slot" in voice_doc
              and "lfm3" not in voice_doc.lower()
              and "lfm3" not in tts_src.lower()
              and "lfm3" not in stt_src.lower())

        # ── (f) Voice audit P0/P1 fixes ──────────────────────────────────────
        check("TTS auto-detects DE/FR/ES from text while honoring explicit language override",
              tts_engine._detect_speech_language("Hallo, wie geht es dir heute?", "en") == "de"
              and tts_engine._detect_speech_language("Bonjour, merci beaucoup pour votre aide.", "en") == "fr"
              and tts_engine._detect_speech_language("Hola, gracias por todo amigo.", "en") == "es"
              and tts_engine._detect_speech_language("Hello, how are you doing today?", "en") == "en"
              and tts_engine._detect_speech_language("Hello world.", "fr") == "fr")

        from utils.token import estimate_ctx_tokens
        tok_plain = estimate_ctx_tokens([{"role": "user", "content": "Hi"}])
        tok_raw_audio = estimate_ctx_tokens([{"role": "user", "content": "Hi", "audio": [{"data": b64_wav, "format": "wav"}]}])
        tok_part_audio = estimate_ctx_tokens(conv)
        check("estimate_ctx_tokens accounts for raw audio and input_audio content parts",
              tok_raw_audio > tok_plain + 30 and tok_part_audio > tok_plain + 30)

        from context.chat_util import _make_messages
        class _DummyMem:
            def as_context_string(self):
                return ""
            def get_session_messages(self):
                return []
        class _DummyPipe:
            memory = _DummyMem()
        audio_only_msgs = _make_messages(
            _DummyPipe(), "sys", "", [], False, False,
            cached_mem_ctx="", cached_sess_msgs=[], audio=[{"data": b64_wav, "format": "wav"}],
        )
        check("audio-only user turn omits English [USER]/[System note] text bias",
              audio_only_msgs[-1]["content"] == ""
              and bool(audio_only_msgs[-1].get("audio")))

        check("routers/voice.py defines _ensure_audio_slot_loaded and calls it in /tts and /stt",
              "async def _ensure_audio_slot_loaded" in voice_router
              and voice_router.count("await _ensure_audio_slot_loaded(") >= 2)

        check("voice.js skips warmup on audio_slot/custom_http, raises cap to 3600 and exposes voiceToggleMicMode",
              "S.ttsBackend === 'audio_slot'" in js_src
              and "Math.max(3600," in js_src
              and "function voiceToggleMicMode" in js_src
              and "echoCancellation: true" in js_src)
    finally:
        srv.shutdown()
        srv.server_close()

    return h.finish("custom_voice_engines")


if __name__ == "__main__":
    sys.exit(main())
