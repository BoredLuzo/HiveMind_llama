"""Text-to-speech through Kyutai Pocket TTS (``uvx pocket-tts serve``).

WHY A SIDECAR
=============
``pocket-tts generate`` loads the model per call (seconds). The ``serve`` mode
keeps it warm - measured here: ``POST /tts`` returns ``audio/wav`` in ~1.5 s for a
5 s sentence. So the engine starts one child process lazily, on the first
synthesis request, and stops it again when it has been idle for
``tts_idle_stop_s``. Nothing runs while TTS is off.

DEPENDENCY STORY (owner constraint: no bloat)
=============================================
The sidecar runs through ``uvx`` - an isolated uv environment - so PyTorch never
enters HiveMind's venv. ``uv`` is already part of the install path. If ``uvx`` is
missing we fail with ``TTS_NO_UV`` instead of pulling 200 MB.

SPEED
=====
Pocket TTS has no speed parameter, so the factor is applied here (WSOLA in
``core.tts_audio``): measured 1.08x -> 5.48 s instead of 5.96 s with the pitch
unchanged. Shipped default voice: anna (CC BY 4.0). cosette stays selectable but is
a non-commercial recording (Expresso, CC BY-NC 4.0) - see docs/voice_licenses.md.

API of the sidecar (verified against pocket-tts 2026.10):
  GET  /health           -> {"status": "healthy"}
  POST /tts (multipart)  -> audio/wav   fields: text, voice_url
"""
from __future__ import annotations

import atexit
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

from core import tts_audio
from core import tts_woof

logger = logging.getLogger(__name__)

BACKENDS = [
    {"key": "pocket", "label": "Pocket TTS (Kyutai - CC BY 4.0, HF login)"},
    {"key": "woof", "label": "Underdog Woof (CPU NumPy, 41 MB, no HF login, non-commercial)"},
    {"key": "audio_slot", "label": "Active Audio Model Slot (OpenAI /v1/audio/speech)"},
    {"key": "custom_http", "label": "Custom TTS Engine (OpenAI-compatible HTTP)"},
]
DEFAULT_BACKEND = "pocket"

AUDIO_SLOT_DEFAULT_VOICES: list[tuple[str, str, str, str, str]] = [
    ("female", "Female", "model voice", "custom", "Active audio model slot"),
    ("male", "Male", "model voice", "custom", "Active audio model slot"),
    ("default", "Default", "engine default voice", "custom", "Active audio model slot"),
]
DEFAULT_AUDIO_SLOT_VOICE = "female"
DEFAULT_CUSTOM_HTTP_VOICE = "alloy"
AUDIO_SLOT_ATTRIBUTION = "Voice: Active Audio Model Slot (local OpenAI-compatible /v1/audio/speech)"
CUSTOM_HTTP_ATTRIBUTION = "Voice: Custom OpenAI-compatible TTS endpoint"

#: The shipped voices: (key, label, note, license, source). The license column is
#: the reason this table is the single source - see docs/voice_licenses.md.
#:
#:  cc0          public domain (no obligations)
#:  cc-by-4.0    attribution required (commercial use allowed)
#:  cc-by-nc-4.0 NON-COMMERCIAL ONLY - the recording may not be used in a paid
#:                product; fine for private use, so it stays selectable
#:
#: Provenance comes from pocket_tts/utils/utils.py `_ORIGINS_OF_PREDEFINED_VOICES`
#: (verified 2026-10-17 against the installed package, not from memory).
VOICES = [
    ("anna", "Anna", "female, soft", "cc-by-4.0", "VCTK p228 (CC BY 4.0)"),
    ("cosette", "Cosette", "female, clear", "cc-by-nc-4.0",
     "Expresso ex04 (CC BY-NC 4.0) - non-commercial only"),
    ("alba", "Alba", "female, reference voice", "cc-by-4.0", "Alba MacKenna (CC BY 4.0)"),
    ("eve", "Eve", "female, bright", "cc-by-4.0", "VCTK p361 (CC BY 4.0)"),
    ("jane", "Jane", "female, calm", "cc-by-4.0", "VCTK p339 (CC BY 4.0)"),
    ("vera", "Vera", "female, warm", "cc-by-4.0", "VCTK p229 (CC BY 4.0)"),
    ("bill_boerst", "Bill Boerst", "male, serious", "cc0", "Voice-Zero/LibriVox (CC0)"),
]
#: The shipped default is a commercially usable voice. `cosette` stays available
#: (and is what the owner's own settings pin), but a fresh install must not start
#: on a non-commercial recording.
DEFAULT_VOICE = "anna"

#: Obligations that ship with the audio: model CC BY 4.0, code MIT, Most voices
#: CC BY 4.0 (attribution) with one CC BY-NC (non-commercial). Shown in the UI.
ATTRIBUTION = ("Voice: Kyutai Pocket TTS (model CC BY 4.0, code MIT) - "
               "voice recordings: VCTK / Alba MacKenna (CC BY 4.0), "
               "Voice-Zero (CC0), Expresso (CC BY-NC 4.0, non-commercial)")
DEFAULT_SPEED = 1.08
START_TIMEOUT_S = 180.0      # first start downloads nothing (uvx cache) but loads torch
IDLE_STOP_S = 900.0


# ── ENGINE-BROKEN (2026-10-21) ──────────────────────────────────────────
# pocket-tts 4.0.0 raised inside prepare_text_prompt for the voice config that
# ships with the HF voice repo ("string keys in translate table must be of
# length 1"). The sidecar still answered 200 with an empty body, so HiveMind
# saw "not a WAV" and the UI retried per sentence, every time paying the
# synthesis round trip.
BROKEN_COOLDOWN_S = 300.0
_LOG_TAIL_LINES = 80


def _engine_log_path() -> Path:
    return Path(__file__).resolve().parent.parent / "logs" / "pocket_tts.log"


def _engine_failure_hint() -> str:
    """Last error line from the sidecar log, shortened for the UI."""
    from collections import deque

    try:
        path = _engine_log_path()
        if not path.exists():
            return ""
        size = path.stat().st_size
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            if size > 65536:
                fh.seek(size - 65536)
                fh.readline()  # discard partial line at seek offset
            tail = list(deque(fh, maxlen=_LOG_TAIL_LINES))
    except OSError:
        return ""
    for line in reversed(tail):
        low = line.lower()
        if "translate table" in low:
            return ("the voice config is incompatible with the installed "
                    "pocket-tts (translate table)")
        if line.startswith(("ValueError:", "RuntimeError:", "TypeError:")):
            return line.strip()[:160]
        if "Error" in line and ":" in line:
            return line.strip()[:160]
    return ""


def _mark_broken(reason: str) -> None:
    _state["broken_until"] = time.time() + BROKEN_COOLDOWN_S
    _state["broken_reason"] = reason[:200]


def _broken_remaining() -> float:
    until = float(_state.get("broken_until") or 0.0)
    return max(0.0, until - time.time())


class TtsError(RuntimeError):
    """A text-to-speech failure with a stable, user-facing code."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message

    def as_dict(self) -> dict:
        return {"code": self.code, "error": self.message}


_state: dict = {
    "proc": None,
    "port": 0,
    "voice": "",
    "started_at": 0.0,
    "last_used": 0.0,
    "starts": 0,        # how often we started it (diagnostics only)
    "failures": 0,      # consecutive failed starts (the restart budget)
    "log": None,        # kept open by the child, closed on stop
    "broken_until": 0.0,  # ENGINE-BROKEN cooldown (see _mark_broken)
    "broken_reason": "",
}
_lock = threading.RLock()
_client_lock = threading.Lock()
_http_client = None


# ── settings helpers ────────────────────────────────────────────────────────
def resolve_backend(settings: dict | None = None, *, voice: str = "") -> str:
    """Resolve the active TTS backend (``pocket``, ``woof``, ``audio_slot``, or ``custom_http``)."""
    raw = str((settings or {}).get("tts_backend") or DEFAULT_BACKEND).strip().lower()
    if raw == "omni_slot":
        raw = "audio_slot"
    if raw in ("audio_slot", "custom_http"):
        return raw
    v = str(voice or "").strip().lower()
    if v:
        if v in {item[0] for item in tts_woof.WOOF_VOICES}:
            return "woof"
        if v in {item[0] for item in VOICES}:
            return "pocket"
    return "woof" if raw == "woof" else DEFAULT_BACKEND


def _find_audio_slot():
    """Return ``(port, model_name, slot)`` for an active audio-capable slot, or None."""
    try:
        from backend.llama_client import find_active_audio_slot
        return find_active_audio_slot()
    except (ImportError, AttributeError, RuntimeError):
        return None


def _audio_slot_voices() -> tuple[list[tuple[str, str, str, str, str]], str]:
    """Return ``(voices, default_voice)`` for the active audio model slot.

    Reads optional ``tts_voices`` from the running slot's model profile
    (list of strings or ``{"key", "label", "note"}`` dicts) so any custom
    audio model can advertise its own voice IDs without hardcoding.
    """
    found = _find_audio_slot()
    if found is not None:
        _port, model_name, _slot = found
        try:
            from model_configs.models_registry import get_profile
            prof = get_profile(model_name) or {}
            raw_voices = prof.get("tts_voices")
            if isinstance(raw_voices, list) and raw_voices:
                parsed: list[tuple[str, str, str, str, str]] = []
                for item in raw_voices:
                    if isinstance(item, str) and item.strip():
                        k = item.strip()
                        parsed.append((k, k.replace("_", " ").title(), "profile voice",
                                       "custom", f"Active slot ({model_name})"))
                    elif isinstance(item, dict):
                        k = str(item.get("key") or item.get("id") or "").strip()
                        if not k:
                            continue
                        lbl = str(item.get("label") or k.replace("_", " ").title()).strip()
                        note = str(item.get("note") or "profile voice").strip()
                        parsed.append((k, lbl, note, "custom", f"Active slot ({model_name})"))
                if parsed:
                    return parsed, parsed[0][0]
        except (ImportError, AttributeError, TypeError, ValueError, OSError):
            pass
    return list(AUDIO_SLOT_DEFAULT_VOICES), DEFAULT_AUDIO_SLOT_VOICE


def _normalize_openai_tts_url(raw_url: str) -> str:
    """Normalize a user-configured OpenAI-compatible TTS base or endpoint URL."""
    url = str(raw_url or "").strip().rstrip("/")
    if not url:
        raise TtsError("TTS_NO_CUSTOM_URL", "custom TTS URL is not configured in settings")
    low = url.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        raise TtsError("TTS_BAD_URL", "custom TTS URL must start with http:// or https://")
    if low.endswith("/audio/speech") or low.endswith("/speech") or low.endswith("/tts"):
        return url
    if low.endswith("/v1"):
        return f"{url}/audio/speech"
    return f"{url}/v1/audio/speech"


def voices_for(backend: str | None = None, settings: dict | None = None):
    """Return ``(voices_list, default_voice, attribution)`` for ``backend``."""
    b = str(backend or "").strip().lower()
    if b == "omni_slot":
        b = "audio_slot"
    if b == "woof":
        return tts_woof.WOOF_VOICES, tts_woof.DEFAULT_WOOF_VOICE, tts_woof.WOOF_ATTRIBUTION
    if b == "audio_slot":
        vlist, def_v = _audio_slot_voices()
        return vlist, def_v, AUDIO_SLOT_ATTRIBUTION
    if b == "custom_http":
        cv = str((settings or {}).get("tts_custom_voice") or "").strip() or DEFAULT_CUSTOM_HTTP_VOICE
        vlist = [(cv, cv, "custom engine voice", "custom", "Custom TTS endpoint")]
        return vlist, cv, CUSTOM_HTTP_ATTRIBUTION
    return VOICES, DEFAULT_VOICE, ATTRIBUTION


_LANG_DE_WORDS = frozenset({
    "ich", "nicht", "und", "das", "ist", "ein", "eine", "wir", "mit", "auf",
    "für", "aber", "auch", "oder", "wie", "kann", "dir", "dich", "mein", "dein",
    "hallo", "danke", "bitte", "gerne", "heute", "morgen", "warum", "sehr",
    "sind", "hast", "haben", "wird", "dass", "hier", "noch", "schon", "geht",
})
_LANG_FR_WORDS = frozenset({
    "bonjour", "merci", "avec", "pour", "dans", "vous", "nous", "mais",
    "très", "c'est", "est", "une", "les", "des", "pas", "je", "suis", "qui",
})
_LANG_ES_WORDS = frozenset({
    "hola", "gracias", "para", "como", "está", "pero", "muy", "con",
    "los", "las", "una", "por", "qué", "esto", "todo", "bien",
})


def _resolve_custom_language(settings: dict | None = None) -> str:
    """Return configured 2-letter ISO language code (or ``auto``/``en``)."""
    import re
    raw = str((settings or {}).get("stt_language") or "en").strip().lower()
    if raw == "auto":
        return "auto"
    return raw if re.fullmatch(r"[a-z]{2}", raw) else "en"


def _detect_speech_language(text: str, configured: str = "en") -> str:
    """Resolve TTS language: honor explicit non-English settings, else auto-detect clear DE/FR/ES cues."""
    import re
    cfg = str(configured or "").strip().lower()
    if cfg and cfg not in ("en", "auto") and re.fullmatch(r"[a-z]{2}", cfg):
        return cfg
    s = str(text or "")
    if not s:
        return "en"
    words = set(re.findall(r"[a-zA-ZäöüßÄÖÜéèêëàùçœæñáíóú']+", s.lower()))
    if any(ch in s for ch in "äöüßÄÖÜ") or len(words & _LANG_DE_WORDS) >= 2:
        return "de"
    if (any(ch in s for ch in "çœæéèêëàù") and len(words & _LANG_FR_WORDS) >= 1) or len(words & _LANG_FR_WORDS) >= 3:
        return "fr"
    if (any(ch in s for ch in "ñ¿¡") and len(words & _LANG_ES_WORDS) >= 1) or len(words & _LANG_ES_WORDS) >= 3:
        return "es"
    return "en"


def resolve_voice(settings: dict | None = None, *, backend: str | None = None) -> str:
    b = backend or resolve_backend(settings)
    if b == "custom_http":
        cv = str((settings or {}).get("tts_custom_voice") or "").strip()
        return cv or DEFAULT_CUSTOM_HTTP_VOICE
    want = str((settings or {}).get("tts_voice") or "").strip()
    voices, default_v, _ = voices_for(b, settings=settings)
    keys = {v[0] for v in voices}
    if want in keys:
        return want
    if want:
        logger.info("[TTS] unknown voice %r for backend=%s - using %s", want, b, default_v)
    return default_v


def resolve_speed(settings: dict | None = None) -> float:
    return tts_audio.clamp_speed((settings or {}).get("tts_speed", DEFAULT_SPEED))


def resolve_idle_stop(settings: dict | None = None) -> float:
    try:
        val = float((settings or {}).get("tts_idle_stop_s") or IDLE_STOP_S)
    except (TypeError, ValueError):
        val = IDLE_STOP_S
    return max(60.0, min(7200.0, val))


def _find_uvx() -> str | None:
    """Locate uvx on PATH or standard user/system install directories."""
    exe = shutil.which("uvx")
    if exe:
        return exe
    cands: list[Path] = []
    try:
        home = Path.home()
    except RuntimeError:
        home = None
    if os.name == "nt":
        if os.environ.get("USERPROFILE"):
            cands.append(Path(os.environ["USERPROFILE"]) / ".local" / "bin" / "uvx.exe")
        if home is not None:
            cands.append(home / ".local" / "bin" / "uvx.exe")
        if os.environ.get("LOCALAPPDATA"):
            cands.append(Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "WinGet" / "Links" / "uvx.exe")
    else:
        if home is not None:
            cands.append(home / ".local" / "bin" / "uvx")
            cands.append(home / ".cargo" / "bin" / "uvx")
        cands.extend([Path("/usr/local/bin/uvx"), Path("/usr/bin/uvx")])
    for cand in cands:
        if cand.is_file() and (os.name == "nt" or os.access(cand, os.X_OK)):
            return str(cand)
    return None


def _uvx() -> str:
    exe = _find_uvx()
    if not exe:
        raise TtsError("TTS_NO_UV",
                       "uv is not installed - install it from https://docs.astral.sh/uv/ "
                       "or switch TTS off")
    return exe


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def base_url() -> str:
    env = (os.environ.get("HIVEMIND_TTS_URL") or "").strip()
    if env:
        return env.rstrip("/")
    port = _state.get("port") or 0
    return f"http://127.0.0.1:{port}" if port else ""


# ── lifecycle ───────────────────────────────────────────────────────────────
def _pocket_running() -> bool:
    proc = _state.get("proc")
    return proc is not None and proc.poll() is None


def is_running(settings: dict | None = None) -> bool:
    if settings is not None:
        b = resolve_backend(settings)
        if b == "woof":
            return tts_woof.is_running()
        if b == "audio_slot":
            return _find_audio_slot() is not None
        if b == "custom_http":
            return bool(str(settings.get("tts_custom_url") or "").strip())
    return _pocket_running() or tts_woof.is_running()


def stop(force: bool = False) -> None:
    """Stop the sidecar and unload any warm CPU TTS model (idempotent)."""
    global _http_client
    tts_woof.stop()
    with _lock:
        proc = _state.get("proc")
        log = _state.get("log")
        _state.update({"proc": None, "port": 0, "voice": "", "log": None,
                       "ready": False})
    with _client_lock:
        client, _http_client = _http_client, None
    if client is not None:
        try:
            client.close()
        except OSError:
            pass
    if log is not None:
        try:
            log.close()
        except OSError:
            pass
    if proc is None:
        return
    _pid = getattr(proc, "pid", None)
    try:
        if os.name == "nt" and _pid:
            if force:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(_pid)],
                    capture_output=True, timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(_pid)],
                        capture_output=True, timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
        else:
            import signal as _sig
            _killpg = getattr(os, "killpg", None)
            _getpgid = getattr(os, "getpgid", None)
            _getpgrp = getattr(os, "getpgrp", None)
            _pgid = None
            if _pid and callable(_killpg) and callable(_getpgid) and callable(_getpgrp):
                try:
                    _cand = _getpgid(int(_pid))
                    if isinstance(_cand, int) and _cand > 0 and _cand != _getpgrp():
                        _pgid = _cand
                except OSError:
                    _pgid = None
            if _pgid is not None and callable(_killpg):
                _sigkill = getattr(_sig, "SIGKILL", _sig.SIGTERM)
                _killpg(_pgid, _sigkill if force else _sig.SIGTERM)
            elif force:
                proc.kill()
            else:
                proc.terminate()
            proc.wait(timeout=10)
    except (OSError, subprocess.SubprocessError):
        try:
            if os.name == "nt" and _pid:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(_pid)],
                    capture_output=True, timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                proc.kill()
        except (OSError, subprocess.SubprocessError):
            pass


atexit.register(lambda: stop(force=True))


def _maybe_idle_stop(settings: dict | None) -> None:
    if not is_running():
        return
    last = float(_state.get("last_used") or 0.0)
    if last and (time.time() - last) > resolve_idle_stop(settings):
        logger.info("[TTS] idle for %.0fs - stopping the sidecar",
                    time.time() - last)
        stop()


def _wait_healthy(url: str, timeout_s: float, require_proc: bool = True) -> bool:
    """Poll /health. ``require_proc=False`` for an externally managed sidecar
    (HIVEMIND_TTS_URL): there is no child process of ours to watch."""
    import urllib.error
    import urllib.request

    if not str(url or "").lower().startswith(("http://", "https://")):
        return False
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if require_proc and not _pocket_running():
            return False
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=3) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(2.0)
    return False


def _start(settings: dict | None = None, voice: str = "") -> str:
    """Start the sidecar if needed and return its base URL."""
    # START-RACE (live 2026-10-25): a second request while the first is
    # still booting the sidecar saw "process alive", skipped the health
    # wait and connected to a port nobody listens on yet (ConnectError
    # -> 400 after 8 s while the install takes ~40 s). The fast path now
    # requires CONFIRMED health (_state["ready"]). A running-but-not-ready
    # sidecar is waited on OUTSIDE the lock - _wait_healthy polls up to the
    # remaining start budget and stop()/synthesize share this lock.
    # EXTERNAL-SIDECAR (env URL) first and LOCK-FREE (2026-10-25 audit): the
    # check used to run inside the fresh-start lock — with a dead external
    # sidecar every _start held the engine lock for up to 20 s of /health
    # polling and stop() starved on it (the same contention 9b067c9 fixed
    # for the pending path). The env is immutable at runtime; nothing here
    # needs the lock.
    env_url = (os.environ.get("HIVEMIND_TTS_URL") or "").strip()
    if env_url:
        url = env_url.rstrip("/")
        if _wait_healthy(url, 20.0, require_proc=False):
            _state["last_used"] = time.time()
            return url
        raise TtsError("TTS_FAILED", f"HIVEMIND_TTS_URL {url} is not answering /health")
    _pending_url, _pending_budget = None, 0.0
    with _lock:
        if _pocket_running():
            if _state.get("ready"):
                _state["last_used"] = time.time()
                return base_url()
            _pending_url = base_url()
            _pending_budget = max(
                15.0, START_TIMEOUT_S - (time.time() - float(_state.get("started_at") or 0)))
    if _pending_url is not None:
        if _wait_healthy(_pending_url, _pending_budget):
            with _lock:
                if _pocket_running() and base_url() == _pending_url:
                    _state["ready"] = True
                    _state["last_used"] = time.time()
                    return _pending_url
            return _start(settings, voice)   # restarted meanwhile - recheck
        with _lock:
            if _pocket_running():
                raise TtsError("TTS_FAILED",
                               "the TTS engine did not answer /health in time - see logs/pocket_tts.log")
            stop(force=True)
        # process died while waiting - fall through to a fresh start
    with _lock:
        # TOCTOU re-check: a concurrent _start() may have spawned the sidecar
        # while we were waiting outside the lock.
        if _pocket_running():
            if _state.get("ready"):
                _state["last_used"] = time.time()
                return base_url()
            _recheck_pending = True
        else:
            _recheck_pending = False
        if not _recheck_pending:
            # FAILURE-BUDGET DECAY (2026-10-25 audit): the 3-strikes counter had
            # no reset path short of a process restart - three slow/hung startups
            # (cold disk, missing HF token) wedged TTS permanently, even after
            # the user fixed the cause. Failures older than 10 minutes no longer
            # count; a healthy start still clears the budget.
            _fails = int(_state.get("failures", 0))
            _fails_at = float(_state.get("failures_at") or 0.0)
            if _fails >= 3 and _fails_at and (time.time() - _fails_at) > 600.0:
                _fails = 0
                _state["failures"] = 0
            if _fails >= 3:
                raise TtsError("TTS_FAILED",
                               "the TTS engine failed to start three times - see logs/")
    if _recheck_pending:
        return _start(settings, voice)
    with _lock:
        if _pocket_running():
            if _state.get("ready"):
                _state["last_used"] = time.time()
                return base_url()
            return _start(settings, voice)
        uvx = _uvx()
        port = _free_port()
        voice = voice or resolve_voice(settings)
        import sys as _sys
        cmd = [uvx, "--python", "3.12"]
        if _sys.platform == "linux":
            cmd.extend([
                "--index-url", "https://download.pytorch.org/whl/cpu",
                "--extra-index-url", "https://pypi.org/simple",
                "--index-strategy", "unsafe-best-match",
            ])
        cmd.extend([
            "pocket-tts", "serve",
            "--host", "127.0.0.1", "--port", str(port),
            "--default-voice", voice,
        ])
        log_path = Path(__file__).resolve().parent.parent / "logs" / "pocket_tts.log"
        log = None
        try:
            from infra.child_env import scrubbed_env

            hf_extra = {
                k: os.environ[k]
                for k in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN")
                if os.environ.get(k)
            }
            popen_env = scrubbed_env(extra=hf_extra or None)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log = open(log_path, "a", encoding="utf-8")
            popen_kwargs: dict = {
                "stdout": log,
                "stderr": log,
                "stdin": subprocess.DEVNULL,
                "env": popen_env,
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            else:
                popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except OSError as exc:
            if log is not None:
                try:
                    log.close()
                except OSError:
                    pass
            raise TtsError("TTS_FAILED", f"could not start uvx: {exc}") from exc
        _state["log"] = log
        _state.update({"proc": proc, "port": port, "voice": voice,
                       "started_at": time.time(), "last_used": time.time(),
                       "starts": int(_state.get("starts", 0)) + 1})
        url = base_url()
    logger.info("[TTS] sidecar starting on %s (voice=%s, pid=%s)", url, voice, proc.pid)
    if not _wait_healthy(url, START_TIMEOUT_S):
        with _lock:
            _state["failures"] = int(_state.get("failures", 0)) + 1
            _state["failures_at"] = time.time()
        stop(force=True)
        raise TtsError("TTS_FAILED",
                       "the TTS engine did not answer /health in time - see logs/pocket_tts.log")
    with _lock:
        _state["failures"] = 0          # a healthy start clears the budget
        _state["ready"] = True          # START-RACE: fast path may return now
        started_at = float(_state.get("started_at") or time.time())
    logger.info("[TTS] sidecar ready after %.1fs", time.time() - started_at)
    return url


# SYNTH-CACHE (2026-10-18): keyed by (voice, speed, text). Repeated texts are
# common (a re-read after Stop, the same short status line, the warm-up "Ready.")
# and the model is the only expensive part. 16 entries of a few hundred KB.
_CACHE_MAX = 16
_cache: dict = {}
_cache_order: list = []
_cache_lock = threading.Lock()


def _cache_get(key):
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None:
            try:
                _cache_order.remove(key)
            except ValueError:
                pass
            _cache_order.append(key)
        return hit


def _cache_put(key, value) -> None:
    with _cache_lock:
        _cache[key] = value
        _cache_order.append(key)
        while len(_cache_order) > _CACHE_MAX:
            old = _cache_order.pop(0)
            _cache.pop(old, None)



def _client():
    """One keep-alive httpx client for the sidecar (created lazily)."""
    global _http_client
    with _client_lock:
        if _http_client is None:
            import httpx
            _http_client = httpx.Client(
                timeout=httpx.Timeout(connect=5.0, read=600.0, write=10.0, pool=5.0),
                limits=httpx.Limits(max_keepalive_connections=4, max_connections=8),
                follow_redirects=False)
        return _http_client


def touch() -> None:
    """Refresh the idle deadline without starting anything.

    Called at run start: the sidecar must not idle-stop in the middle of a run
    whose answer will be spoken (live 2026-10-18: the idle check fired while a
    mirrored run was finishing, so the voice note paid a 48 s cold start).
    """
    if _state.get("proc") is not None:
        _state["last_used"] = time.time()


def preload(settings: dict | None = None) -> bool:
    """Warm the active TTS backend ahead of the first request (``tts_preload_run``).

    Cheap and safe to call at the start of every run: it returns immediately when
    TTS is off. Never raises.
    """
    settings = settings or {}
    if not settings.get("tts_enabled", False):
        return False
    if not settings.get("tts_preload_run", True):
        return False
    b = resolve_backend(settings)
    if b == "woof":
        return tts_woof.preload(resolve_voice(settings, backend="woof"))
    if b == "audio_slot":
        return _find_audio_slot() is not None
    if b == "custom_http":
        return bool(str(settings.get("tts_custom_url") or "").strip())
    if _pocket_running() and _state.get("ready"):
        _state["last_used"] = time.time()
        return True
    try:
        _start(settings)
        return True
    except TtsError as exc:
        logger.info("[TTS] preload skipped: %s", exc)
        return False


def _synthesize_woof(text: str, voice: str, settings: dict) -> bytes:
    """Render raw 24 kHz mono PCM WAV through ConwayResearch/Underdog-Woof."""
    try:
        return tts_woof.synthesize_wav(text, voice=voice, auto_download=True)
    except RuntimeError as exc:
        msg = str(exc)
        if "numpy" in msg.lower():
            raise TtsError("TTS_NO_NUMPY", msg) from exc
        raise TtsError("TTS_FAILED", f"Underdog Woof failed: {msg[:160]}") from exc
    except OSError as exc:
        raise TtsError("TTS_FAILED", f"Underdog Woof download/load failed: {exc}") from exc


def _synthesize_openai_http(
    url: str,
    *,
    text: str,
    voice: str,
    model: str,
    language: str,
    timeout: float,
    api_key: str = "",
    slot=None,
) -> bytes:
    """Render WAV audio via any OpenAI-compatible ``POST /v1/audio/speech`` endpoint."""
    import httpx

    payload = {
        "model": model or "tts-1",
        "input": text,
        "voice": voice,
        "response_format": "wav",
        "language": language,
    }
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if slot is not None:
        touch_fn = getattr(slot, "touch", None)
        if callable(touch_fn):
            touch_fn()
        mark_fn = getattr(slot, "mark_in_flight", None)
        if callable(mark_fn):
            mark_fn()
    try:
        resp = _client().post(
            url,
            json=payload,
            headers=headers or None,
            timeout=httpx.Timeout(connect=5.0, read=timeout, write=10.0, pool=5.0),
        )
        resp.raise_for_status()
        part_wav = resp.content
    except httpx.TimeoutException as exc:
        raise TtsError("TTS_TIMEOUT", f"the TTS endpoint took longer than {timeout:.0f}s") from exc
    except httpx.HTTPError as exc:
        raise TtsError("TTS_FAILED", f"custom TTS endpoint error: {type(exc).__name__}") from exc
    finally:
        if slot is not None:
            touch_fn = getattr(slot, "touch", None)
            if callable(touch_fn):
                touch_fn()
            clear_fn = getattr(slot, "clear_in_flight", None)
            if callable(clear_fn):
                clear_fn()
    if len(part_wav) > 32 * 1024 * 1024:
        raise TtsError("TTS_FAILED", "TTS endpoint returned an oversized audio payload")
    if not tts_audio.looks_like_wav(part_wav):
        raise TtsError(
            "TTS_FAILED",
            "TTS endpoint did not return WAV audio (ensure it supports response_format='wav')",
        )
    return part_wav


def _synthesize_audio_slot(text: str, voice: str, settings: dict) -> bytes:
    """Render WAV audio via a running audio-capable model slot."""
    found = _find_audio_slot()
    if found is None:
        raise TtsError(
            "TTS_NO_AUDIO_SLOT",
            "no running audio-capable model slot is loaded (load an audio-capable model first)",
        )
    port, model_name, slot = found
    try:
        timeout = float(settings.get("tts_timeout_s") or 120)
    except (TypeError, ValueError):
        timeout = 120.0
    timeout = max(5.0, min(600.0, timeout))
    return _synthesize_openai_http(
        f"http://127.0.0.1:{int(port)}/v1/audio/speech",
        text=text,
        voice=voice,
        model=model_name or "tts-1",
        language=_detect_speech_language(text, _resolve_custom_language(settings)),
        timeout=timeout,
        slot=slot,
    )


def _synthesize_custom_http(text: str, voice: str, settings: dict) -> bytes:
    """Render WAV audio via a user-configured OpenAI-compatible TTS HTTP endpoint."""
    url = _normalize_openai_tts_url(str(settings.get("tts_custom_url") or ""))
    model = str(settings.get("tts_custom_model") or "").strip() or "tts-1"
    api_key = str(os.environ.get("HIVEMIND_CUSTOM_TTS_API_KEY") or "").strip()
    try:
        timeout = float(settings.get("tts_timeout_s") or 120)
    except (TypeError, ValueError):
        timeout = 120.0
    timeout = max(5.0, min(600.0, timeout))
    return _synthesize_openai_http(
        url,
        text=text,
        voice=voice,
        model=model,
        language=_detect_speech_language(text, _resolve_custom_language(settings)),
        timeout=timeout,
        api_key=api_key,
    )


# ── synthesis ───────────────────────────────────────────────────────────────
def synthesize(text: str, settings: dict | None = None, *,
               voice: str = "", speed: float | None = None,
               _allow_fallback: bool = True) -> dict:
    """Text -> {"wav": bytes, "duration": float, "voice": ..., "speed": ...}."""
    import httpx

    settings = settings or {}
    if not settings.get("tts_enabled", False):
        raise TtsError("TTS_DISABLED", "text-to-speech is disabled in the settings")
    backend = resolve_backend(settings, voice=voice)
    if backend == "pocket":
        _cool = _broken_remaining()
        if _cool > 0:
            raise TtsError(
                "TTS_ENGINE_BROKEN",
                f"{_state.get('broken_reason') or 'the voice engine failed'} "
                f"(retrying in {int(_cool)}s)")
    text = (text or "").strip()
    if not text:
        raise TtsError("TTS_EMPTY", "nothing to say")
    spoken = tts_audio.clean_for_speech(text)
    chunks = tts_audio.split_speech_chunks(
        spoken,
        chunk_chars=tts_audio.MAX_CHARS,
        max_total_chars=tts_audio.MAX_TOTAL_CHARS,
    )
    if not chunks:
        raise TtsError("TTS_EMPTY", "nothing to say")
    cache_text = "\n".join(chunks)
    if backend == "custom_http":
        voice = str(voice or "").strip() or resolve_voice(settings, backend="custom_http")
    else:
        voice = (
            voice
            if voice in {v[0] for v in voices_for(backend, settings=settings)[0]}
            else resolve_voice(settings, backend=backend)
        )
    spd = tts_audio.clamp_speed(speed if speed is not None else resolve_speed(settings))
    if backend == "audio_slot":
        _lang = _detect_speech_language(cache_text, _resolve_custom_language(settings))
        _cache_voice = f"audio_slot:{voice}:{_lang}"
    elif backend == "custom_http":
        _lang = _detect_speech_language(cache_text, _resolve_custom_language(settings))
        _curl = str(settings.get("tts_custom_url") or "").strip()
        _cmod = str(settings.get("tts_custom_model") or "").strip()
        _cache_voice = f"custom_http:{_curl}:{_cmod}:{voice}:{_lang}"
    else:
        _cache_voice = voice
    _key = (_cache_voice, spd, cache_text)
    _hit = _cache_get(_key)
    if _hit is not None:
        _state["last_used"] = time.time()
        return dict(_hit)

    if backend == "woof":
        wav_parts = [_synthesize_woof(ch, voice, settings) for ch in chunks]
        wav = tts_audio.concat_wavs(wav_parts)
        _state["last_used"] = time.time()
        stretched = tts_audio.stretch_wav(wav, spd, normalize_out=bool(settings.get(
            "tts_normalize", True)))
        result = {"wav": stretched, "duration": tts_audio.duration_seconds(stretched),
                  "voice": voice, "speed": spd}
        _cache_put(_key, result)
        return dict(result)

    if backend in ("audio_slot", "custom_http"):
        synth_fn = _synthesize_audio_slot if backend == "audio_slot" else _synthesize_custom_http
        wav_parts = [synth_fn(ch, voice, settings) for ch in chunks]
        wav = tts_audio.concat_wavs(wav_parts)
        _state["last_used"] = time.time()
        stretched = tts_audio.stretch_wav(wav, spd, normalize_out=bool(settings.get(
            "tts_normalize", True)))
        result = {"wav": stretched, "duration": tts_audio.duration_seconds(stretched),
                  "voice": voice, "speed": spd}
        _cache_put(_key, result)
        return dict(result)

    url = _start(settings, voice)

    try:
        timeout = float(settings.get("tts_timeout_s") or 120)
    except (TypeError, ValueError):
        timeout = 120.0
    deadline = time.monotonic() + timeout
    wav_parts = []
    for ch in chunks:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TtsError("TTS_TIMEOUT", f"the engine took longer than {timeout:.0f}s")
        try:
            import httpx as _httpx_call
            resp = _client().post(
                f"{url}/tts",
                data={"text": ch, "voice_url": voice},
                timeout=_httpx_call.Timeout(connect=5.0, read=rem,
                                            write=10.0, pool=5.0))
            resp.raise_for_status()
            part_wav = resp.content
            if len(part_wav) > 32 * 1024 * 1024:
                raise TtsError("TTS_FAILED", "engine returned an oversized audio payload")
        except httpx.TimeoutException as exc:
            raise TtsError("TTS_TIMEOUT", f"the engine took longer than {timeout:.0f}s") from exc
        except httpx.HTTPError as exc:
            raise TtsError("TTS_FAILED", f"engine error: {type(exc).__name__}") from exc
        if not tts_audio.looks_like_wav(part_wav):
            # ENGINE-BROKEN (2026-10-21): the sidecar answered 200 without audio.
            # One retry with the shipped default voice, because the usual cause is
            # a single voice config (not the engine itself).
            _hint = _engine_failure_hint()
            if _allow_fallback and voice != DEFAULT_VOICE:
                logger.warning("[TTS] voice %s produced no audio (%s) - retrying with %s",
                               voice, _hint or "no log hint", DEFAULT_VOICE)
                try:
                    return synthesize(text, settings, voice=DEFAULT_VOICE,
                                      speed=speed, _allow_fallback=False)
                except TtsError as exc:
                    _mark_broken(f"{exc.message} {('· ' + _hint) if _hint else ''}".strip())
                    raise TtsError("TTS_ENGINE_BROKEN",
                                   f"{exc.message} {('· ' + _hint) if _hint else ''}".strip()) from exc
            _reason = ("the voice engine produced no audio"
                       + (f": {_hint}" if _hint else ""))
            _mark_broken(_reason)
            raise TtsError("TTS_ENGINE_BROKEN", _reason)
        wav_parts.append(part_wav)
    wav = tts_audio.concat_wavs(wav_parts)
    _state["last_used"] = time.time()
    stretched = tts_audio.stretch_wav(wav, spd, normalize_out=bool(settings.get(
        "tts_normalize", True)))
    result = {"wav": stretched, "duration": tts_audio.duration_seconds(stretched),
              "voice": voice, "speed": spd}
    _cache_put(_key, result)
    return dict(result)


def hf_token_set() -> bool:
    """True when a Hugging Face token is available for the gated model download.

    Checks the env vars the hub libraries read and the token file `hf auth login`
    writes. The VALUE is never returned - only the fact, so the UI can point at
    docs/huggingface_token.md instead of failing with a bare 401.
    """
    if os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN"):
        return True
    home = os.environ.get("HF_HOME") or ""
    cand = []
    if home:
        cand.append(os.path.join(os.path.expanduser(home), "token"))
    cand.append(os.path.join(os.path.expanduser("~"), ".cache",
                             "huggingface", "token"))
    return any(os.path.isfile(p) and os.path.getsize(p) > 8 for p in cand)


def status(settings: dict | None = None) -> dict:
    settings = settings or {}
    backend = resolve_backend(settings)
    voices, default_v, attr = voices_for(backend, settings=settings)
    audio_slot = _find_audio_slot()
    custom_url = str(settings.get("tts_custom_url") or "").strip()
    custom_model = str(settings.get("tts_custom_model") or "").strip()
    custom_voice = str(settings.get("tts_custom_voice") or "").strip()
    if backend == "pocket":
        port = _state.get("port") or 0
    elif backend == "audio_slot":
        port = audio_slot[0] if audio_slot else 0
    else:
        port = 0
    return {
        "enabled": bool(settings.get("tts_enabled", False)),
        "backend": backend,
        "backends": list(BACKENDS),
        "running": is_running(settings),
        "voice": resolve_voice(settings, backend=backend),
        "default_voice": default_v,
        "speed": resolve_speed(settings),
        "uv": bool(_find_uvx()),
        "woof_installed": tts_woof.is_installed(),
        "woof_fetch": tts_woof.fetch_state(),
        "audio_slot_ready": bool(audio_slot),
        "audio_slot_model": audio_slot[1] if audio_slot else "",
        "custom_url": custom_url,
        "custom_model": custom_model,
        "custom_voice": custom_voice,
        "custom_configured": bool(custom_url),
        "voices": [{"key": k, "label": label, "note": note, "license": lic,
                    "source": src} for k, label, note, lic, src in voices],
        "attribution": attr,
        "idle_stop_s": resolve_idle_stop(settings),
        "max_chars": tts_audio.MAX_CHARS,
        "port": port,
        # gated model: without a token the first download fails with 401. The UI
        # turns this into a pointer to docs/huggingface_token.md.
        "hf_token": hf_token_set(),
    }
