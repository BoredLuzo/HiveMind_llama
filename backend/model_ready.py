"""Can this model start at all? One answer for every place that asks.

Covers the problems that do not go away by trying again: nothing selected,
files missing, llama.cpp missing or too old for the model, no usable GPU build.
VRAM is decided elsewhere (VRAMPreFlightError) because a smaller context or a
freed GPU can fix it.

Whether llama.cpp is new enough needs no version table: a GGUF names its
architecture, and the llama library contains the names it supports. A model
whose architecture is known but whose file still cannot be read is recognised
from the server log (``problem_from_log``).
"""
from __future__ import annotations

import asyncio
import logging
import mmap
import os
import re
from pathlib import Path
from typing import Iterable

from .llama_manager_utils import VRAMPreFlightError

logger = logging.getLogger("llama_manager")

_SHARD_RE = re.compile(r"-(\d{5})-of-(\d{5})$", re.IGNORECASE)
# Present in every llama.cpp of the last years. If one is absent, the library
# was not readable the way we expect and we must not judge by it.
_REFERENCE_ARCHS = (b"llama", b"qwen3", b"gemma3")
# (library, mtime_ns, arch) -> verdict. Only the verdict is kept: the library
# itself is 15-50 MB and used to stay in memory for the process lifetime.
_ARCH_CACHE: dict[tuple[str, int, str], bool | None] = {}

# What llama.cpp logs when it cannot read a file. Lower case.
_LOG_UNSUPPORTED = (
    "unknown model architecture",
    "unknown pre-tokenizer type",
    "wrong number of tensors",
    "missing tensor",
    "invalid ggml type",
    "key not found in model",
    "has wrong array length",
    "error loading model hyperparameters",
    "error loading model vocabulary",
)
_LOG_BROKEN_FILE = (
    "failed to load gguf split",
    "cannot open model file",
    "failed to open gguf file",
    "not within the file bounds",
    "corrupted or incomplete",
    "invalid magic characters",
)


class ModelNotReadyError(RuntimeError):
    """The model cannot start until the user changes something. Never retry."""

    def __init__(self, reason: str, fix: str):
        super().__init__(f"{reason}\n{fix}")
        self.reason = reason
        self.fix = fix


class ModelLoadError(RuntimeError):
    """A failed start that may work on the next try. *short* is for the chat,
    the full text with the server log is for the log file."""

    def __init__(self, message: str, *, short: str = ""):
        super().__init__(message)
        self.short = short


# Every way a model load can fail with a reason worth showing.
LOAD_ERRORS = (ModelNotReadyError, ModelLoadError, VRAMPreFlightError)


def script_name(stem: str) -> str:
    return f"{stem}.bat" if os.name == "nt" else f"./{stem}.sh"


def _update_engine_fix() -> str:
    if os.environ.get("HIVEMIND_LLAMA_BIN", "").strip():
        return ("HIVEMIND_LLAMA_BIN points to your own llama.cpp. Update that one, "
                "then start HiveMind again.")
    return f"Close HiveMind, run {script_name('update_llama')} and start HiveMind again."


def _download_again_fix() -> str:
    return f"Run {script_name('setup_models')} and download the model again."


def _build_number(llama_bin: Path | str) -> int:
    """Build number from the folder name of the official archives, else 0.
    Some archives nest the binary in bin/ or build/bin/: only those folders
    are climbed, never the whole path, where a user name like b12345 sits."""
    folder = Path(llama_bin).parent
    while True:
        m = re.search(r"b(\d{4,})", folder.name, re.IGNORECASE)
        if m:
            return int(m.group(1))
        if folder.name.lower() not in ("bin", "build") or folder.parent == folder:
            return 0
        folder = folder.parent


def engine_label(llama_bin: Path | str | None = None) -> str:
    build = _build_number(llama_bin or _llama_bin())
    return f"llama.cpp (b{build})" if build else "llama.cpp"


def _llama_bin() -> Path:
    from backend import llama_config
    return Path(llama_config.LLAMA_BIN)


# ── the model file ───────────────────────────────────────────────────────────

def file_problem(model: str, path: Path | str | None) -> ModelNotReadyError | None:
    """Nothing selected, or no file for *model* at its resolved *path*."""
    if not str(model or "").strip():
        return ModelNotReadyError(
            "No model is selected.",
            f"Pick one in the Agents tab, or run {script_name('setup_models')} to download one.")
    if not path or not Path(path).is_file():
        from backend.llama_config import MODELS_DIR
        return ModelNotReadyError(
            f"The model {model} is not in your models folder ({MODELS_DIR}).",
            f"Run {script_name('setup_models')} to download it, or pick another model "
            "in the Agents tab.")
    return None


def shard_problem(model: str, path: Path | str) -> ModelNotReadyError | None:
    """Missing part of a split GGUF. Only llama.cpp needs every part: a custom
    engine may keep some tables in its own files."""
    missing = _missing_shards(Path(path))
    if not missing:
        return None
    return ModelNotReadyError(
        f"The model {model} is incomplete, missing: {', '.join(missing)}.",
        f"Run {script_name('setup_models')} and choose the model again. "
        "The download continues where it stopped.")


def _missing_shards(path: Path) -> list[str]:
    m = _SHARD_RE.search(path.stem)
    if not m:
        return []
    total = int(m.group(2))
    base = path.stem[:m.start()]
    names = [f"{base}-{i:05d}-of-{total:05d}{path.suffix}" for i in range(1, total + 1)]
    missing = [i for i, n in enumerate(names, start=1) if not (path.parent / n).is_file()]
    if not missing:
        return []
    # A pure ngram/PLE auxiliary shard detected by GGUF header covers its
    # canonical slot even when it kept its original filename in a subfolder.
    try:
        from backend.gguf_meta import extra_ngram_shards, probe_auxiliary_ngram_shard
        covered: set[int] = set()
        for extra in extra_ngram_shards(path):
            info = probe_auxiliary_ngram_shard(extra) or {}
            no = info.get("split_no")
            # GGUF split.no is zero-based; shard names are one-based.
            if isinstance(no, int) and 1 <= no + 1 <= total:
                covered.add(no + 1)
    except (ImportError, OSError, ValueError, TypeError):
        covered = set()
    return [names[i - 1] for i in missing if i not in covered]


# ── llama.cpp ────────────────────────────────────────────────────────────────

def engine_missing_problem(llama_bin: Path | str | None = None) -> ModelNotReadyError | None:
    if Path(llama_bin or _llama_bin()).is_file():
        return None
    if os.environ.get("HIVEMIND_LLAMA_BIN", "").strip():
        return ModelNotReadyError(
            "The llama.cpp that HIVEMIND_LLAMA_BIN points to does not exist.",
            "Correct or remove HIVEMIND_LLAMA_BIN, then start HiveMind again.")
    return ModelNotReadyError("llama.cpp is not installed.", _update_engine_fix())


def llama_cpp_problem(model: str, path: Path | str | None,
                      llama_bin: Path | str | None = None) -> ModelNotReadyError | None:
    """Problem that stops llama.cpp (not a custom engine) from reading *path*."""
    if path and (problem := shard_problem(model, path)):
        return problem
    engine = Path(llama_bin or _llama_bin())
    return unsupported_problem(model, engine) if engine_too_old(path or model, engine) else None


def engine_too_old(source: Path | str, llama_bin: Path | str | None = None) -> bool:
    """True when llama.cpp does not know the architecture of this GGUF. When in
    doubt False: the server log still names the problem then."""
    from backend.gguf_meta import read_gguf_metadata
    arch = str((read_gguf_metadata(source) or {}).get("architecture") or "").strip()
    engine = Path(llama_bin or _llama_bin())
    return bool(arch) and (_engine_knows(engine, arch) is False or _below_min_build(engine, arch))


def _below_min_build(llama_bin: Path, arch: str) -> bool:
    """Exceptions: the architecture is known, but older builds run it wrong."""
    from backend.llama_config import BINARY_MIN_BUILD
    need = BINARY_MIN_BUILD.get(arch.lower(), 0)
    have = _build_number(llama_bin)
    return 0 < have < need


def unsupported_problem(model: str, llama_bin: Path | str | None = None) -> ModelNotReadyError:
    return ModelNotReadyError(
        f"Your {engine_label(llama_bin)} does not support {model} yet.",
        _update_engine_fix() + " If it is already the newest one, pick another model.")


def _engine_knows(llama_bin: Path, arch: str) -> bool | None:
    """True/False when the library lists *arch* or not, None when unclear."""
    try:
        lib = _llama_library_path(llama_bin)
        key = (str(lib), lib.stat().st_mtime_ns, arch)
    except OSError as exc:
        logger.debug("[MODEL-READY] llama library not readable: %s", exc)
        return None
    if key in _ARCH_CACHE:
        return _ARCH_CACHE[key]
    needles = [ref + b"\0" for ref in _REFERENCE_ARCHS] + [arch.encode("utf-8", "replace") + b"\0"]
    found = _library_contains(lib, needles)
    if found is None:
        return None  # not readable now: ask again next time
    verdict = found[-1] if all(found[:-1]) else None
    if len(_ARCH_CACHE) > 64:
        _ARCH_CACHE.clear()
    _ARCH_CACHE[key] = verdict
    return verdict


def _library_contains(lib: Path, needles: list[bytes]) -> list[bool] | None:
    """Which byte strings occur in *lib*; the file is mapped, not copied."""
    try:
        with open(lib, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            return [mm.find(n) != -1 for n in needles]
    except (OSError, ValueError) as exc:  # ValueError: an empty file cannot be mapped
        logger.debug("[MODEL-READY] llama library not readable: %s", exc)
        return None


def _llama_library_path(llama_bin: Path) -> Path:
    """The llama library next to *llama_bin* or in a sibling lib/ (the binary if static)."""
    _search_dirs = [llama_bin.parent]
    _sib_lib = llama_bin.parent.parent / "lib"
    if _sib_lib.is_dir():
        _search_dirs.append(_sib_lib)
    libs = sorted(
        p for d in _search_dirs for p in d.iterdir()
        if re.fullmatch(r"(?:lib)?llama\.(?:dll|dylib|so(?:\.\d+)*)",
                        p.name, re.IGNORECASE) and p.is_file()
    )
    return libs[0] if libs else llama_bin


def gpu_files_problem(backend: str) -> ModelNotReadyError:
    return ModelNotReadyError(
        f"{engine_label()} is missing its {backend.upper()} files.",
        _update_engine_fix() + " If it happens again, check whether your antivirus "
        "removed files from the llama folder.")


def no_gpu_problem(backend: str) -> ModelNotReadyError:
    return ModelNotReadyError(
        f"{engine_label()} finds no {backend.upper()} GPU.",
        _update_engine_fix() + " Choose CUDA for NVIDIA, otherwise Vulkan. "
        "If it stays like this, update your GPU driver.")


def problem_from_log(model: str, log_text: str,
                     llama_bin: Path | str | None = None) -> ModelNotReadyError | None:
    """Permanent problem the server log names, None for anything else."""
    low = str(log_text or "").lower()
    if any(p in low for p in _LOG_BROKEN_FILE):
        return ModelNotReadyError(f"A file of the model {model} is missing or damaged.",
                                  _download_again_fix())
    if any(p in low for p in _LOG_UNSUPPORTED):
        return unsupported_problem(model, llama_bin)
    return None


# ── everything together ──────────────────────────────────────────────────────

def model_problem(model: str) -> ModelNotReadyError | None:
    """First permanent problem that keeps *model* from starting, or None."""
    from backend.custom_engine import custom_engine_profile
    from backend.llama_models import resolve_model_path
    name = str(model or "").strip()
    engine = custom_engine_profile(name) if name else {}
    if engine.get("external_port"):
        return None
    path = resolve_model_path(name, quiet=True) if name else None
    problem = file_problem(name, path)
    if problem:
        return problem
    server_bin = str(engine.get("server_bin") or "").strip()
    if server_bin:  # its own engine: the llama.cpp checks do not apply
        if not Path(server_bin).is_file():
            return ModelNotReadyError(
                f"The custom engine for {name} does not exist: {server_bin}.",
                "Correct server_bin in the model profile (model_configs/user).")
        if not os.access(server_bin, os.X_OK):
            return ModelNotReadyError(
                f"The custom engine for {name} may not be started: {server_bin}.",
                f'Allow it once in a terminal: chmod +x "{server_bin}"')
        return None
    return engine_missing_problem() or llama_cpp_problem(name, path)


async def first_model_problem(models: Iterable[str]) -> ModelNotReadyError | None:
    """model_problem() for the models a run needs, off the event loop."""
    for model in dict.fromkeys(str(m or "").strip() for m in models):
        problem = await asyncio.to_thread(model_problem, model)
        if problem:
            logger.warning("[MODEL-READY] run not started: %s", problem.reason)
            return problem
    return None


def short_load_error(exc: BaseException | None, *, max_lines: int = 3) -> str:
    """What the chat shows for a failed load: the reason, never the server log."""
    if exc is None:
        return ""
    if isinstance(exc, VRAMPreFlightError):
        return (f"{exc.model} does not fit into VRAM at context {exc.num_ctx}: "
                f"needs {exc.needed_mib:.0f} MiB, {exc.free_mib:.0f} MiB free.\n"
                "Lower the context in the Agents tab, pick a smaller model, or close "
                "other programs that use the GPU.")
    text = exc.short if isinstance(exc, ModelLoadError) and exc.short else str(exc)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return type(exc).__name__
    return "\n".join(ln[:300] for ln in lines[:max_lines])
