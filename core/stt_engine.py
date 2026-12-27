"""Speech-to-text through the whisper.cpp / parakeet.cpp binaries.

OWNER DECISIONS (2026-10-17, docs/plan_1.4_voice.md)
====================================================
* **English only** in 1.4. Every request is forced to ``en`` (the model file is
  the only thing that changes between tiers). The key ``stt_language`` exists so
  a second language is a setting later, not a code change - but nothing else is
  tested or promised yet.
* **One CLI invocation per request.** No idle process, no port, no supervisor.
  ``stt_preload`` opts into a warm ``whisper-server`` for whisper models;
  parakeet has no server and loads in well under a second, so it is never
  preloaded. If the warm path fails for any reason the request falls back to the
  CLI, so preloading can never make things worse.
* **The model file is the tier**, measured on real English speech (73 LibriSpeech
  utterances, 481 s, micro-WER, 8 threads):

  ==========================  ======  ========  =====  ======
  model                       disk    WER       RTFx   RAM
  ==========================  ======  ========  =====  ======
  parakeet-tdt-0.6b-v3-q4_k   396 MB  3.57 %    18.7   552 MB
  ggml-small                  465 MB  7.30 %     4.1   582 MB
  ggml-base                   141 MB  9.91 %    14.1   317 MB
  ggml-tiny                    74 MB  12.43 %   23.6   205 MB
  ==========================  ======  ========  =====  ======

  Default is parakeet q4_k on a machine with >= 8 GB RAM, ``ggml-base`` below
  that. Nothing here loads a GPU: the binaries are CPU/BLAS builds.

The module is import-safe without the binaries, without ``soundfile`` and without
any model: every entry point raises :class:`SttError` with a stable code instead
of crashing, so the engine (and the test suite) runs on a machine that never
installed voice.
"""
from __future__ import annotations

import logging
import os
import re
import platform
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

_IS_WIN = platform.system() == "Windows"


class SttError(RuntimeError):
    """A speech-to-text failure with a stable, user-facing code."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message

    def as_dict(self) -> dict:
        return {"code": self.code, "error": self.message}


@dataclass(frozen=True)
class SttModel:
    """One downloadable model file (= one quality/speed tier)."""

    key: str
    filename: str
    engine: str          # "whisper-cli" or "parakeet-cli"
    repo: str            # Hugging Face repo the file comes from
    size_mb: int
    ram_mb: int
    wer: float           # measured English WER, real speech
    rtfx: float
    label: str
    notes: str = ""


# Order matters: the first entry is the recommendation for a strong machine.
MODELS: dict[str, SttModel] = {
    "parakeet-q4k": SttModel(
        "parakeet-q4k", "ggml-parakeet-tdt-0.6b-v3-q4_k.bin", "parakeet-cli",
        "ggml-org/parakeet-GGUF", 396, 552, 0.0357, 18.7,
        "Parakeet 0.6B v3 (q4_k)", "best English accuracy per byte, default",
    ),
    "base": SttModel(
        "base", "ggml-base.bin", "whisper-cli", "ggerganov/whisper.cpp",
        141, 317, 0.0991, 14.1, "Whisper base", "light default, multilingual",
    ),
    "tiny": SttModel(
        "tiny", "ggml-tiny.bin", "whisper-cli", "ggerganov/whisper.cpp",
        74, 205, 0.1243, 23.6, "Whisper tiny", "weak CPUs",
    ),
    "small": SttModel(
        "small", "ggml-small.bin", "whisper-cli", "ggerganov/whisper.cpp",
        465, 582, 0.0730, 4.1, "Whisper small", "accurate but slow",
    ),
}

#: **Officially supported** languages (owner decision 2026-10-17): English only.
#: Other valid two-letter codes pass through as experimental - a later release may
#: use Whisper's translation ("down the road, if it is good enough"), so the
#: plumbing must not have to be rewritten for it. Verified: ``-l de`` transcribes
#: German correctly; only the whisper *server* misbehaves when no language is set.
LANGUAGES = ("en",)
_LANG_RE = re.compile(r"^[a-z]{2}$")

#: Fallback tiers by total system RAM (GB). Highest first.
DEFAULT_BY_RAM = ((8, "parakeet-q4k"), (0, "base"))

_TRANSCRIPT_SKIP = ("load_backend", "whisper_", "parakeet_", "ggml_",
                    "error", "warning", "usage:", "supported audio formats")
_BLANK_MARKERS = ("[blank_audio]", "[silence]", "[music]", "(silence)")


# ── paths ───────────────────────────────────────────────────────────────────
def stt_root() -> Path:
    """Where the binaries and models live (``HIVEMIND_STT_DIR`` wins)."""
    env = (os.environ.get("HIVEMIND_STT_DIR") or "").strip()
    if env:
        return Path(env).expanduser()
    return Path(__file__).resolve().parent.parent / "stt"


def _exe(name: str) -> str:
    return f"{name}.exe" if _IS_WIN else name


def binary_path(engine: str, root: Path | None = None) -> Path | None:
    """Absolute path of an engine binary, or None when it is not installed."""
    base = root or stt_root()
    for cand in (base / "bin" / _exe(engine), base / "bin" / engine):
        if cand.is_file():
            return cand
    if root is None:
        import shutil as _shutil
        hit = _shutil.which(_exe(engine)) or _shutil.which(engine)
        if hit:
            return Path(hit)
    return None


def model_path(key: str, root: Path | None = None) -> Path | None:
    m = MODELS.get(key)
    if not m:
        return None
    p = (root or stt_root()) / "models" / m.filename
    return p if p.is_file() else None


def installed_models() -> list[str]:
    return [k for k in MODELS if model_path(k)]


# ── settings resolution ─────────────────────────────────────────────────────
def total_ram_gb() -> float:
    """Total physical RAM in GB; 0.0 when it cannot be read (never raises)."""
    try:
        from deploy.fetch_models import probe_hardware
        return float(probe_hardware()[1] or 0.0)
    except (ImportError, OSError, ValueError, AttributeError):
        return 0.0


AUDIO_SLOT_KEY = "audio_slot"
AUDIO_SLOT_LABEL = "Active Audio Model Slot (OpenAI /v1/audio/transcriptions)"
CUSTOM_HTTP_KEY = "custom_http"
CUSTOM_HTTP_LABEL = "Custom STT Engine (OpenAI-compatible HTTP)"
# Backward-compatible alias for earlier audio-slot configs.
OMNI_SLOT_KEY = AUDIO_SLOT_KEY


def _find_audio_slot():
    """Return ``(port, model_name, slot)`` for an active audio-capable slot, or None."""
    try:
        from backend.llama_client import find_active_audio_slot
        return find_active_audio_slot()
    except (ImportError, AttributeError, RuntimeError):
        return None


def _normalize_openai_stt_url(raw_url: str) -> str:
    """Normalize a user-configured OpenAI-compatible STT base or endpoint URL."""
    url = str(raw_url or "").strip().rstrip("/")
    if not url:
        raise SttError("STT_NO_CUSTOM_URL", "custom STT URL is not configured in settings")
    low = url.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        raise SttError("STT_BAD_URL", "custom STT URL must start with http:// or https://")
    if low.endswith("/audio/transcriptions") or low.endswith("/transcriptions") or low.endswith("/inference"):
        return url
    if low.endswith("/v1"):
        return f"{url}/audio/transcriptions"
    return f"{url}/v1/audio/transcriptions"


def resolve_model(settings: dict | None = None) -> str:
    """Model key for this machine: explicit setting, else the RAM-based default."""
    want = str((settings or {}).get("stt_model") or "").strip()
    if want in (AUDIO_SLOT_KEY, "omni_slot"):
        return AUDIO_SLOT_KEY
    if want == CUSTOM_HTTP_KEY:
        return CUSTOM_HTTP_KEY
    if want and want in MODELS:
        return want
    if want:
        logger.warning("[STT] unknown stt_model %r - using the RAM default", want)
    ram = total_ram_gb()
    for floor, key in DEFAULT_BY_RAM:
        if ram >= floor:
            return key
    return DEFAULT_BY_RAM[-1][1]


def resolve_language(settings: dict | None = None) -> str:
    """Language code for the CLI: ``en`` unless a valid 2-letter code was set.

    Only ``en`` is **officially** supported (docs + tests). A different valid code
    is allowed through as *experimental* - the point is that a later release can
    use Whisper's translation without rewriting this module - and anything that is
    not a language code degrades to ``en``.
    """
    want = str((settings or {}).get("stt_language") or "").strip().lower()
    if not want:
        return "en"
    if want in LANGUAGES:
        return want
    if _LANG_RE.match(want):
        logger.info("[STT] language %r is experimental (English is the only "
                    "supported one) - passing it to the engine", want)
        return want
    logger.info("[STT] %r is not a language code - using en", want)
    return "en"


def resolve_translate(settings: dict | None = None) -> bool:
    """Whisper translation into English (off by default, English target only)."""
    return bool((settings or {}).get("stt_translate"))


def resolve_threads(settings: dict | None = None) -> int:
    try:
        want = int((settings or {}).get("stt_threads") or 0)
    except (TypeError, ValueError):
        want = 0
    if want > 0:
        return max(1, min(16, want))
    return max(1, min(4, (os.cpu_count() or 4) // 2))


def resolve_timeout(settings: dict | None = None) -> float:
    try:
        want = float((settings or {}).get("stt_timeout_s") or 120)
    except (TypeError, ValueError):
        want = 120.0
    return max(10.0, min(900.0, want))



# ── transcript parsing ──────────────────────────────────────────────────────
def parse_transcript(stdout: str) -> str:
    """Transcript from CLI stdout, minus backend/log noise."""
    lines = []
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if any(low.startswith(skip) for skip in _TRANSCRIPT_SKIP):
            continue
        lines.append(line)
    return " ".join(lines).strip()


def is_blank_transcript(text: str) -> bool:
    low = (text or "").strip().lower()
    if not low:
        return True
    return any(marker in low for marker in _BLANK_MARKERS) and len(low) < 40


# ── the engine ──────────────────────────────────────────────────────────────

def is_wav_file(path) -> bool:
    """True for a RIFF/WAVE file (cheap magic check, never raises)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(12)
    except OSError:
        return False
    return head[:4] == b"RIFF" and head[8:12] == b"WAVE"


def _stt_subprocess_env(exe: Path | str) -> dict[str, str]:
    """Build scrubbed subprocess env adding `exe` parent to LD_LIBRARY_PATH on POSIX."""
    from infra.child_env import scrubbed_env

    env = scrubbed_env()
    if sys.platform != "win32":
        try:
            bin_dir = Path(exe).parent
            cur = env.get("LD_LIBRARY_PATH", "")
            parts = [p for p in cur.split(":") if p]
            prepend: list[str] = []
            for cand_dir in (bin_dir, bin_dir / "lib", bin_dir.parent / "lib"):
                s = str(cand_dir)
                if s and s not in parts and s not in prepend:
                    prepend.append(s)
            if prepend:
                env["LD_LIBRARY_PATH"] = ":".join(prepend + parts)
        except (TypeError, ValueError):
            pass
    return env


def build_argv(engine: str, exe: Path, model: Path, wav: Path, *, threads: int,
               language: str = "en", translate: bool = False) -> list[str]:
    """argv for one transcription (list form only - never a shell string)."""
    if engine == "parakeet-cli":
        return [str(exe), "-m", str(model), "-f", str(wav), "-t", str(threads)]
    argv = [str(exe), "-m", str(model), "-f", str(wav), "-l", language,
            "-t", str(threads), "-nt"]
    if translate:
        argv.append("--translate")
    return argv


def _transcribe_openai_http(
    url: str,
    wav: Path,
    *,
    model: str,
    language: str,
    timeout: float,
    api_key: str = "",
    slot=None,
    allow_raw_fallback: bool = False,
) -> str:
    """Transcribe a WAV file via any OpenAI-compatible ``POST /v1/audio/transcriptions`` endpoint."""
    import httpx

    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    form_data: dict[str, str] = {}
    if model:
        form_data["model"] = model
    if language:
        form_data["language"] = language
    if slot is not None:
        touch_fn = getattr(slot, "touch", None)
        if callable(touch_fn):
            touch_fn()
        mark_fn = getattr(slot, "mark_in_flight", None)
        if callable(mark_fn):
            mark_fn()
    try:
        raw_wav = wav.read_bytes()
        with httpx.Client(
            timeout=httpx.Timeout(connect=5.0, read=timeout, write=15.0, pool=5.0),
            follow_redirects=False,
        ) as client:
            resp = client.post(
                url,
                files={"file": (wav.name or "audio.wav", raw_wav, "audio/wav")},
                data=form_data or None,
                headers=headers or None,
            )
            if allow_raw_fallback and resp.status_code in (400, 415):
                raw_headers = dict(headers)
                raw_headers["Content-Type"] = "audio/wav"
                resp = client.post(url, content=raw_wav, headers=raw_headers)
            resp.raise_for_status()
            ctype = str(resp.headers.get("content-type") or "").lower()
            if "json" in ctype or resp.text.lstrip().startswith("{"):
                data = resp.json()
                text = str((data.get("text") if isinstance(data, dict) else "") or "").strip()
            else:
                text = str(resp.text or "").strip()
    except httpx.TimeoutException as exc:
        raise SttError("STT_TIMEOUT", f"STT endpoint took longer than {timeout:.0f}s") from exc
    except (httpx.HTTPError, ValueError, TypeError, OSError) as exc:
        raise SttError("STT_FAILED", f"custom STT endpoint error: {type(exc).__name__}") from exc
    finally:
        if slot is not None:
            touch_fn = getattr(slot, "touch", None)
            if callable(touch_fn):
                touch_fn()
            clear_fn = getattr(slot, "clear_in_flight", None)
            if callable(clear_fn):
                clear_fn()
    if is_blank_transcript(text):
        raise SttError("STT_EMPTY", "no speech detected in the audio")
    return text


def _transcribe_audio_slot(wav: Path, settings: dict) -> str:
    """Transcribe a WAV file via a running audio-capable model slot."""
    found = _find_audio_slot()
    if found is None:
        raise SttError(
            "STT_NO_AUDIO_SLOT",
            "no running audio-capable model slot is loaded (load an audio-capable model first)",
        )
    port, model_name, slot = found
    return _transcribe_openai_http(
        f"http://127.0.0.1:{int(port)}/v1/audio/transcriptions",
        wav,
        model=model_name or "whisper-1",
        language=resolve_language(settings),
        timeout=resolve_timeout(settings),
        slot=slot,
        allow_raw_fallback=True,
    )


def _transcribe_custom_http(wav: Path, settings: dict) -> str:
    """Transcribe a WAV file via a user-configured OpenAI-compatible STT HTTP endpoint."""
    url = _normalize_openai_stt_url(str(settings.get("stt_custom_url") or ""))
    model = str(settings.get("stt_custom_model") or "").strip() or "whisper-1"
    api_key = str(os.environ.get("HIVEMIND_CUSTOM_STT_API_KEY") or "").strip()
    return _transcribe_openai_http(
        url,
        wav,
        model=model,
        language=resolve_language(settings),
        timeout=resolve_timeout(settings),
        api_key=api_key,
        allow_raw_fallback=False,
    )


def transcribe(wav_path: str | Path, *, settings: dict | None = None,
               model_key: str | None = None) -> str:
    """Transcribe a 16 kHz mono WAV file and return the text.

    Raises :class:`SttError` with one of STT_DISABLED / STT_NO_ENGINE /
    STT_NO_MODEL / STT_NO_AUDIO_SLOT / STT_NO_CUSTOM_URL / STT_BAD_URL /
    STT_FAILED / STT_TIMEOUT / STT_EMPTY.
    """
    settings = settings or {}
    if not settings.get("stt_enabled", False):
        raise SttError("STT_DISABLED", "speech-to-text is disabled in the settings")
    key = model_key or resolve_model(settings)
    if key == "omni_slot":
        key = AUDIO_SLOT_KEY
    if key in (AUDIO_SLOT_KEY, CUSTOM_HTTP_KEY):
        wav = Path(wav_path)
        if not wav.is_file():
            raise SttError("STT_DECODE_FAILED", f"audio file not found: {wav.name}")
        if not is_wav_file(wav):
            raise SttError(
                "STT_DECODE_FAILED",
                f"{wav.name} is not a WAV file - decode it with core.stt_audio first",
            )
        if key == AUDIO_SLOT_KEY:
            return _transcribe_audio_slot(wav, settings)
        return _transcribe_custom_http(wav, settings)
    m = MODELS.get(key)
    if not m:
        raise SttError("STT_NO_MODEL", f"unknown model {key!r}")
    exe = binary_path(m.engine)
    if not exe:
        raise SttError(
            "STT_NO_ENGINE",
            f"{m.engine} is not installed - run: python deploy/fetch_whisper.py",
        )
    mp = model_path(key)
    if not mp:
        raise SttError(
            "STT_NO_MODEL",
            f"model {m.filename} is missing - run: python deploy/fetch_whisper.py "
            f"--model {key}",
        )
    wav = Path(wav_path)
    if not wav.is_file():
        raise SttError("STT_DECODE_FAILED", f"audio file not found: {wav.name}")
    # WAV-ONLY (2026-10-17, e2e finding): both CLIs read WAV natively and nothing
    # else without ffmpeg. Handed a real Ogg/Opus they fail *silently* (miniaudio
    # yields no samples) and the run looked like "no speech detected". Say what
    # is actually wrong: decode with core.stt_audio first.
    if not is_wav_file(wav):
        raise SttError(
            "STT_DECODE_FAILED",
            f"{wav.name} is not a WAV file - decode it with core.stt_audio first "
            "(the CLI reads WAV only without ffmpeg)",
        )

    _translate = resolve_translate(settings)
    if _translate and m.engine != "whisper-cli":
        raise SttError(
            "STT_TRANSLATE_UNSUPPORTED",
            f"{m.label} cannot translate - pick a whisper tier (base/tiny/small) or "
            "turn stt_translate off",
        )
    # WARM-FIRST (audit B4): use the preloaded whisper-server when it serves
    # this model; the CLI below stays the fallback (translate forces the CLI —
    # the warm server was started without a translate flag).
    if not _translate:
        _warm_text = transcribe_via_warm_server(key, wav, settings)
        if _warm_text is not None:
            if is_blank_transcript(_warm_text):
                raise SttError("STT_EMPTY", "no speech detected in the audio")
            return _warm_text
    argv = build_argv(m.engine, exe, mp, wav,
                      threads=resolve_threads(settings),
                      language=resolve_language(settings),
                      translate=_translate)
    env = _stt_subprocess_env(exe)
    try:
        _run_kwargs: dict = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": resolve_timeout(settings),
            "env": env,
            "check": False,
        }
        if os.name == "nt":
            _run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(argv, **_run_kwargs)
    except subprocess.TimeoutExpired as exc:
        raise SttError("STT_TIMEOUT",
                       f"transcription took longer than {resolve_timeout(settings):.0f}s") from exc
    except OSError as exc:
        raise SttError("STT_FAILED", f"could not start {m.engine}: {exc}") from exc

    text = parse_transcript(proc.stdout or "")
    if proc.returncode != 0 and not text:
        tail = (proc.stderr or "").strip().splitlines()[-1:] or [""]
        raise SttError("STT_FAILED", f"{m.engine} exited {proc.returncode}: {tail[0][:200]}")
    if is_blank_transcript(text):
        raise SttError("STT_EMPTY", "no speech detected in the audio")
    return text


# ── optional warm whisper-server ────────────────────────────────────────────
_WARM_LOCK = __import__("threading").Lock()
_WARM: dict = {"proc": None, "port": 0, "model": "", "log": None}
_WARM_ATEXIT_REGISTERED = False


def warm_is_active(model_key: str = "") -> bool:
    with _WARM_LOCK:
        proc = _WARM.get("proc")
        poll = getattr(proc, "poll", None)
        if proc is None or (callable(poll) and poll() is not None):
            return False
        return not model_key or _WARM.get("model") == model_key


def stop_warm() -> None:
    """Stop the preloaded whisper-server (idempotent, never raises)."""
    with _WARM_LOCK:
        proc = _WARM.get("proc")
        log = _WARM.get("log")
        _WARM.update({"proc": None, "port": 0, "model": "", "log": None})
    if proc is not None:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except (OSError, subprocess.SubprocessError):
            try:
                proc.kill()
                proc.wait(timeout=3)
            except (OSError, subprocess.SubprocessError):
                pass
    if log is not None:
        try:
            log.close()
        except OSError:
            pass


def transcribe_via_warm_server(model_key: str, wav: Path,
                               settings: dict | None) -> str | None:
    """Warm-server path for the preloaded whisper-server (audit B4)."""
    if not warm_is_active(model_key):
        return None
    with _WARM_LOCK:
        port = int(_WARM.get("port") or 0)
    if not port:
        return None
    budget = resolve_timeout(settings)
    try:
        with httpx.Client(
                timeout=httpx.Timeout(
                    connect=5.0, read=float(budget), write=30.0, pool=5.0),
                follow_redirects=False) as _c:
            r = _c.post(
                f"http://127.0.0.1:{port}/inference",
                files={"file": (wav.name, wav.read_bytes(), "audio/wav")},
                data={"response_format": "json"},
            )
        if r.status_code != 200:
            logger.warning("[STT] warm server HTTP %d - falling back to CLI", r.status_code)
            return None
        text = str((r.json() or {}).get("text") or "")
        logger.info("[STT] warm server transcript (%d chars)", len(text))
        return text
    except httpx.TimeoutException:
        raise SttError(
            "STT_TIMEOUT",
            f"transcription took longer than {budget:.0f}s") from None
    except (httpx.HTTPError, OSError, ValueError) as exc:
        logger.warning("[STT] warm server unreachable (%s) - falling back to CLI",
                       type(exc).__name__)
        return None


def preload(settings: dict | None = None, *, model_key: str | None = None) -> bool:
    """Start a warm ``whisper-server`` for whisper models. Best effort."""
    global _WARM_ATEXIT_REGISTERED
    settings = settings or {}
    key = model_key or resolve_model(settings)
    m = MODELS.get(key)
    if not m or m.engine != "whisper-cli":
        logger.info("[STT] preload not available for %s (CLI loads in <1 s)", key)
        return False
    if warm_is_active(key):
        return True
    stop_warm()
    exe = binary_path("whisper-server")
    mp = model_path(key)
    if not exe or not mp:
        return False
    port = _free_port()
    _log_path = Path(__file__).resolve().parent.parent / "logs" / "hivemind_stt_warm.log"
    _log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(_log_path, "w", encoding="utf-8")
    try:
        _popen_kwargs: dict = {
            "stdout": log,
            "stderr": log,
            "stdin": subprocess.DEVNULL,
            "env": _stt_subprocess_env(exe),
        }
        if os.name == "nt":
            _popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            [str(exe), "-m", str(mp), "--host", "127.0.0.1", "--port", str(port),
             "-t", str(resolve_threads(settings)), "--language", resolve_language(settings)],
            **_popen_kwargs,
        )
    except OSError as exc:
        try:
            log.close()
        except OSError:
            pass
        logger.warning("[STT] preload failed to start: %s", exc)
        return False
    _redundant_proc = None
    _redundant_log = None
    with _WARM_LOCK:
        _cur_proc = _WARM.get("proc")
        if (
            _WARM.get("model") == key
            and _cur_proc is not None
            and _cur_proc.poll() is None
        ):
            _redundant_proc = proc
            _redundant_log = log
        else:
            _WARM.update({"proc": proc, "port": port, "model": key, "log": log})
            if not _WARM_ATEXIT_REGISTERED:
                import atexit as _stt_atexit
                _stt_atexit.register(stop_warm)
                _WARM_ATEXIT_REGISTERED = True
    if _redundant_proc is not None:
        try:
            _redundant_proc.terminate()
            _redundant_proc.wait(timeout=3)
        except (OSError, subprocess.SubprocessError):
            try:
                _redundant_proc.kill()
            except OSError:
                pass
        if _redundant_log is not None:
            try:
                _redundant_log.close()
            except OSError:
                pass
        return True
    logger.info("[STT] preloaded %s (whisper-server on 127.0.0.1:%d)", key, port)
    return True


def _free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def status(settings: dict | None = None) -> dict:
    """What the UI shows in the Voice card (never raises)."""
    settings = settings or {}
    key = resolve_model(settings)
    m = MODELS.get(key)
    audio_slot = _find_audio_slot()
    custom_url = str(settings.get("stt_custom_url") or "").strip()
    custom_model = str(settings.get("stt_custom_model") or "").strip()
    avail = [
        {"key": k, "label": v.label, "size_mb": v.size_mb, "wer": v.wer,
         "installed": bool(model_path(k))}
        for k, v in MODELS.items()
    ]
    avail.append({
        "key": AUDIO_SLOT_KEY,
        "label": AUDIO_SLOT_LABEL,
        "size_mb": 0,
        "wer": 0.0,
        "installed": bool(audio_slot),
        "downloadable": False,
    })
    avail.append({
        "key": CUSTOM_HTTP_KEY,
        "label": CUSTOM_HTTP_LABEL,
        "size_mb": 0,
        "wer": 0.0,
        "installed": bool(custom_url),
        "downloadable": False,
    })
    if key == AUDIO_SLOT_KEY:
        model_label = f"{AUDIO_SLOT_LABEL} ({audio_slot[1]})" if audio_slot else AUDIO_SLOT_LABEL
        model_installed = bool(audio_slot)
        engine_name = AUDIO_SLOT_KEY
        engine_installed = True
        warm = bool(audio_slot)
    elif key == CUSTOM_HTTP_KEY:
        model_label = f"{CUSTOM_HTTP_LABEL} ({custom_model or 'default'})" if custom_url else CUSTOM_HTTP_LABEL
        model_installed = bool(custom_url)
        engine_name = CUSTOM_HTTP_KEY
        engine_installed = True
        warm = bool(custom_url)
    else:
        model_label = m.label if m else key
        model_installed = bool(model_path(key))
        engine_name = m.engine if m else ""
        engine_installed = bool(binary_path(m.engine)) if m else False
        warm = warm_is_active(key)
    return {
        "enabled": bool(settings.get("stt_enabled", False)),
        "model": key,
        "default_model": resolve_model(),
        "model_label": model_label,
        "model_installed": model_installed,
        "engine": engine_name,
        "engine_installed": engine_installed,
        "language": resolve_language(settings),
        "threads": resolve_threads(settings),
        "preload": bool(settings.get("stt_preload")),
        "warm": warm,
        "ram_gb": total_ram_gb(),
        "installed_models": installed_models(),
        "available_models": avail,
        "audio_slot_ready": bool(audio_slot),
        "audio_slot_model": audio_slot[1] if audio_slot else "",
        "custom_url": custom_url,
        "custom_model": custom_model,
        "custom_configured": bool(custom_url),
        "root": str(stt_root()),
        "fetch": fetch_state(),
    }


FETCH_STATE_NAME = ".fetch_state.json"


def fetch_state() -> dict:
    """Progress of a running deploy/fetch_whisper.py (written by the script).

    Never raises: a missing or half-written file simply means "idle". The card
    polls this while a download runs, so it has to be cheap and total.
    """
    import json

    p = stt_root() / FETCH_STATE_NAME
    try:
        with open(p, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return {"state": "idle", "percent": 0.0, "model": "", "message": ""}
    if not isinstance(raw, dict):
        return {"state": "idle", "percent": 0.0, "model": "", "message": ""}
    try:
        pct = float(raw.get("percent") or 0.0)
    except (TypeError, ValueError):
        pct = 0.0
    state = str(raw.get("state") or "idle").lower()
    if state not in ("idle", "running", "done", "error"):
        state = "idle"
    if state == "running":
        from deploy.fetch_woof import is_fetch_running
        if not is_fetch_running(p, raw):
            state = "idle"
    return {"state": state, "percent": max(0.0, min(100.0, pct)),
            "model": str(raw.get("model") or ""),
            "message": str(raw.get("message") or "")}


def _selftest() -> int:  # pragma: no cover - manual CLI
    print("root:", stt_root())
    print("ram:", total_ram_gb(), "GB")
    print("model:", resolve_model({}), "| threads:", resolve_threads({}))
    print("binaries:", {e: bool(binary_path(e)) for e in ("whisper-cli", "parakeet-cli")})
    print("models:", installed_models() or "none")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(_selftest())
