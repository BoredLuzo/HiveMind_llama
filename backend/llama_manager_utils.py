# -*- coding: utf-8 -*-
"""Pure helpers/constants extracted from backend/llama_server_manager.py (M3a)."""
from __future__ import annotations

import asyncio
import logging
import os
import platform
import socket
import subprocess
from collections import namedtuple
from pathlib import Path

from .llama_config import CONTEXT_SIZE_DEFAULT, MAX_SLOTS  # noqa: F401
from .llama_models import list_available_models, resolve_model_path, _strip_alias

logger = logging.getLogger("llama_manager")

CanFitResult = namedtuple("CanFitResult", ["ok", "needed_mib", "free_mib", "margin_mib", "source"])


class SlotAbortedError(RuntimeError):
    """Raised when an in-flight model load is aborted (slot killed/purged)."""

_WIN_CNF = getattr(subprocess, "CREATE_NO_WINDOW", 0) if platform.system() == "Windows" else 0

VRAM_BUDGET_GB: float = 7.5  # default budget: really usable
LLAMA_STARTUP_READY_TIMEOUT_SECONDS: float = 240.0

_OLLAMA_ONLY_BASES: set[str] = set()
_MMPROJ_REQUIRED_BASES: set[str] = set()
_VISION_CAPABLE_BASES: set[str] = set()


def reload_compat_views() -> None:
    """Populate base-model capability sets dynamically from arch_compat.json + registry."""
    try:
        from model_configs.models_registry import (
            iter_all_profiles as _iter_profiles,
            load_arch_compat as _load_compat,
        )
        compat = _load_compat()
        profiles = _iter_profiles()
    except (ImportError, OSError, ValueError, TypeError) as _e:
        logger.debug("llama_manager_utils compat reload skipped: %s", _e)
        return

    _OLLAMA_ONLY_BASES.clear()
    _OLLAMA_ONLY_BASES.update(
        str(x).lower() for x in (compat.get("ollama_only_bases") or []) if x
    )
    _MMPROJ_REQUIRED_BASES.clear()
    _MMPROJ_REQUIRED_BASES.update(
        str(x).lower() for x in (compat.get("mmproj_required_bases") or []) if x
    )
    vis_bases = {
        str(x).lower() for x in (compat.get("vision_capable_bases") or []) if x
    }
    for key, prof in profiles.items():
        if prof.get("mmproj_filename") or ((prof.get("capabilities") or {}).get("vision") is True):
            vis_bases.add(str(key).split(":")[0].lower())
    _VISION_CAPABLE_BASES.clear()
    _VISION_CAPABLE_BASES.update(vis_bases)


reload_compat_views()


def needs_vision_reload(slot_vision: bool, want_vision: bool) -> bool:
    """Upgrade-only reload rule (2026-10-01): kill+restart with projector ONLY
    from without -> with. want_vision=False must NEVER strip a vision slot —
    chat/compression/critic loads of the SAME model pass no vision flag and
    would otherwise strip the projector the coder depends on."""
    return bool(want_vision) and not bool(slot_vision)


def pick_mmproj_fallback(gguf_dir, model: str):
    """Size-tag-strict mmproj fallback (2026-10-01, was inline in
    manager_load): returns the mmproj file matching the model's parameter
    size (e.g. '4b' for qwen3.5:4b-ud — word-boundary checked, so 14b files
    never match a 4b model), else None — the old code took the FIRST mmproj
    in the directory, which put a 2B projector on a 4B model (broken
    vision, wrong dimensions)."""
    import re as _re
    from pathlib import Path as _P
    _tag_part = model.split(":")[1] if ":" in model else ""
    _m = _re.search(r"(\d+(?:\.\d+)?)b", _tag_part, _re.IGNORECASE)
    _size = _m.group(1) if _m else ""
    _d = _P(gguf_dir)
    if not _d.is_dir() or not _size:
        return None
    _all = sorted(list(_d.glob("*mmproj*.gguf")) + list(_d.glob("*projector*.gguf")))
    if not _all:
        return None
    _pat = _re.compile(r"(?<![\d.])" + _re.escape(_size) + r"b", _re.IGNORECASE)
    _matches = [p for p in _all if _pat.search(p.stem)]
    return _matches[0] if _matches else None


def resolve_mmproj_strict(model: str, gguf_dir=None):
    """resolve_mmproj_path (registry/models.json/glob) + strict size-tag
    check — single source of truth for 'does this model have a projector
    file?'. The plain resolver globs *mmproj* next to the GGUF and happily
    returns a 2B projector for a 4B model; here the file must match the
    model's parameter size (word-boundary checked). Returns an existing
    Path or None."""
    import re as _re
    from pathlib import Path as _P
    from backend.llama_models import resolve_mmproj_path as _resolve
    try:
        _p = _resolve(model)
    except Exception:
        _p = None
    if _p:
        _pp = _P(_p)
        _tag_part = model.split(":")[1] if ":" in model else ""
        _m = _re.search(r"(\d+(?:\.\d+)?)b", _tag_part, _re.IGNORECASE)
        _size = _m.group(1) if _m else ""
        if _pp.exists() and (not _size or _re.search(
                r"(?<![\d.])" + _re.escape(_size) + r"b", _pp.stem, _re.IGNORECASE)):
            return _pp
    if gguf_dir:
        return pick_mmproj_fallback(gguf_dir, model)
    return None

_VRAM_BASE_OVERHEAD_GB: float = 2.5

_VRAM_PRE_FLIGHT_GRACE_S: float = 40.0

# ── Pre-flight margins / ctx-down policy (2026-09-06) ─────────────────────────
# 768 MiB used to be the only, hardcoded margin. With MoE models using CPU
# expert offloading (e.g. 35b-a3b, n-cpu-moe 35) the base weights dominate
# (~4.66 GB) and context costs almost nothing (40k ctx ≈ +245 MiB). As a
# result @40960 with a 768 margin blocked by ~200 MiB while @256 fits easily —
# the old policy silently degraded to 4096 and the coder ran into a useless
# compress loop. New policy: full margin → reduced margin → ladder (only for
# explicitly small requests / allow_graceful), otherwise a clear error.
VRAM_PRE_FLIGHT_MARGIN_MIB: int = 768
VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB: int = 256

# Lower bound for silent degradation: requests > CTX_DOWN_MIN are never
# silently driven below this value (strict coder requests do not degrade
# at all, they fail clearly).
CTX_DOWN_MIN: int = 8192
CTX_DOWN_LADDER: tuple[int, ...] = (16384, 12288, 8192)


def resolve_ctx_fit(requested_ctx: int, free_mib: float | None,
                    needs_at, *,
                    margin_mib: int | None = None,
                    reduced_margin_mib: int | None = None,
                    min_ctx: int = CTX_DOWN_MIN,
                    ladder: tuple[int, ...] = CTX_DOWN_LADDER,
                    allow_graceful: bool = False) -> tuple[int, int] | None:
    """Pure, testable ctx/margin decision without I/O.

    needs_at(ctx) returns the MiB required for a context (e.g.
    vram_of_moe*1024). free_mib = currently free VRAM (live or formula).

    Order:
    1. requested_ctx with full margin  → fits: (requested, margin)
    2. requested_ctx with reduced margin → fits: (requested, reduced)
      3. allow_graceful=True: ladder rungs below requested_ctx (each first
         full, then reduced margin); 4096 only if requested_ctx itself was
         small (<= min_ctx).
      4. otherwise None → caller decides (clear error instead of silent
         degradation).

    allow_graceful=False (strict coder requests) NEVER returns a smaller
    ctx rung: either full context (full/reduced margin) or None.
    """
    requested_ctx = max(1, int(requested_ctx))
    eff_margin = int(VRAM_PRE_FLIGHT_MARGIN_MIB) if margin_mib is None else int(margin_mib)
    eff_reduced = (
        int(VRAM_PRE_FLIGHT_REDUCED_MARGIN_MIB)
        if reduced_margin_mib is None
        else int(reduced_margin_mib)
    )

    def _fits(_ctx: int, _margin: int) -> bool:
        if free_mib is None:
            return False
        try:
            _need = float(needs_at(_ctx))
        except Exception:
            return False
        return (_need + float(_margin)) <= float(free_mib)

    if _fits(requested_ctx, eff_margin):
        return (requested_ctx, eff_margin)
    if _fits(requested_ctx, eff_reduced):
        return (requested_ctx, eff_reduced)
    if not allow_graceful:
        return None
    for _cand in ladder:
        if _cand >= requested_ctx:
            continue
        if _fits(_cand, eff_margin):
            return (_cand, eff_margin)
        if _fits(_cand, eff_reduced):
            return (_cand, eff_reduced)
    # Small requests (<= min_ctx) may also fall back to 4096.
    if requested_ctx <= min_ctx:
        for _margin in (eff_margin, eff_reduced):
            if _fits(4096, _margin):
                return (4096, _margin)
    return None

async def _kill_slot_async(slot) -> None:
    """Execute slot.kill() off the event loop.

    slot.kill() may run blocking taskkill/netstat/tasklist calls (up to ~10 s).
    Async callers use this helper so the event loop stays responsive for other
    sessions; on cancellation it waits briefly for the dispatched thread cleanup
    so a peer cannot reclaim the slot while kill() is still resetting it.
    """
    if slot is None:
        return
    kill_task = asyncio.create_task(asyncio.to_thread(slot.kill))
    cancelled: asyncio.CancelledError | None = None
    logged = False
    while not kill_task.done():
        try:
            await asyncio.shield(kill_task)
        except asyncio.CancelledError as exc:
            cancelled = exc
            try:
                await asyncio.wait_for(asyncio.shield(kill_task), timeout=1.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
            break
        except Exception as _ke:
            logged = True
            logger.warning("_kill_slot_async failed: %s", type(_ke).__name__)
            break
    if not kill_task.done():
        def _consume_exc(task: asyncio.Task) -> None:
            if not task.cancelled():
                task.exception()
        kill_task.add_done_callback(_consume_exc)
    elif not logged and not kill_task.cancelled():
        exc = kill_task.exception()
        if exc is not None:
            logger.warning("_kill_slot_async failed: %s", type(exc).__name__)
    if cancelled is not None:
        raise cancelled

def _parse_proc_meminfo(text: str) -> float:
    """MemAvailable in GB from /proc/meminfo content; -1.0 when unreadable."""
    for _line in text.splitlines():
        if _line.startswith("MemAvailable:"):
            try:
                return float(_line.split()[1]) / (1024 * 1024)  # kB -> GB
            except (IndexError, ValueError, TypeError):
                return -1.0
    return -1.0


def _available_ram_gb() -> float:
    """Free physical RAM in GB (Linux: /proc/meminfo, Windows: GlobalMemoryStatusEx). -1.0 on error."""
    try:
        if platform.system() != "Windows":
            with open("/proc/meminfo", "r", encoding="utf-8") as _mi:
                return _parse_proc_meminfo(_mi.read())
    except (OSError, ValueError, TypeError):
        return -1.0
    try:
        import ctypes

        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_uint32),
                ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        _ms = _MEMORYSTATUSEX()
        _ms.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(_ms)):
            return -1.0
        return _ms.ullAvailPhys / (1024 ** 3)
    except Exception:
        return -1.0

class VRAMPreFlightError(RuntimeError):
    def __init__(self, model: str, num_ctx: int, needed_mib: float, free_mib: float,
                 source: str, external_usage_est_mib: int, fixed_cost_dominant: bool,
                 message: str):
        super().__init__(message)
        self.model = model
        self.num_ctx = num_ctx
        self.needed_mib = needed_mib
        self.free_mib = free_mib
        self.source = source
        self.external_usage_est_mib = external_usage_est_mib
        self.fixed_cost_dominant = fixed_cost_dominant

def _mmproj_always_enabled() -> bool:
    """Setting `vision_mmproj_always` (default False): when True, the
    projector families below attach --mmproj even for text-only loads (the
    old behavior). Read live so a settings save applies to the next load."""
    try:
        from settings import load_settings as _ls
        return bool(_ls().get("vision_mmproj_always", False))
    except (ImportError, AttributeError, TypeError, ValueError):
        return False


def _needs_mmproj(model: str, vision: bool = False) -> bool:
    want_attach = bool(vision) or _mmproj_always_enabled()
    try:
        from model_configs.models_registry import get_profile as _gp
        _prof = _gp(model) or {}
        _caps = _prof.get("capabilities") or {}
        if _prof.get("mmproj_filename") or _caps.get("vision") is True or _caps.get("realtime"):  # it hears through it
            return want_attach
        if _caps.get("vision") is False:
            return False
    except (ImportError, AttributeError, TypeError, ValueError) as _e:
        logger.debug("_needs_mmproj registry check failed for %s: %s", model, _e)

    base = model.split(":")[0].lower()
    if base in _MMPROJ_REQUIRED_BASES or base in _VISION_CAPABLE_BASES:
        return want_attach

    if want_attach:
        try:
            from backend.gguf_meta import read_gguf_metadata as _read_gguf_meta
            if _read_gguf_meta(model).get("has_vision"):
                return True
        except (ImportError, OSError, ValueError, TypeError) as _e:
            logger.debug("_needs_mmproj gguf_meta check failed for %s: %s", model, _e)
    return False

def _gguf_path_to_model_name(gguf_path: str) -> str | None:


    if not gguf_path:
        return None
    from pathlib import Path as _P
    _is_win = os.name == "nt"
    gguf_norm = str(_P(gguf_path).expanduser().resolve()).replace("\\", "/")
    if _is_win:
        gguf_norm = gguf_norm.lower()

    try:
        for name in list_available_models():
            p = resolve_model_path(name)
            if p:
                p_norm = str(_P(p).resolve()).replace("\\", "/")
                if _is_win:
                    p_norm = p_norm.lower()
                if p_norm == gguf_norm:
                    return name
    except Exception as exc:
        logger.debug("_gguf_path_to_model_name exact lookup skipped: %s", exc)

    stem = _P(gguf_path).stem.lower().replace(".", "-").replace("_", "-")
    best: str | None = None
    best_score = 0
    try:
        for name in list_available_models():
            base = name.split(":")[0].lower().replace(".", "-")
            tag  = name.split(":")[1].lower() if ":" in name else ""
            score = (base in stem) + (bool(tag) and tag.replace("b", "") in stem)
            if score > best_score:
                best_score = score
                best = name
    except Exception as exc:
        logger.debug("_gguf_path_to_model_name fuzzy lookup skipped: %s", exc)

    return best if best_score > 0 else None

def _build_llama_spawn_env(
    llama_bin: str | Path | None = None,
    *,
    for_probe: bool = False,
) -> dict[str, str] | None:
    """Return child env overrides for llama-server (spawn + probes) or None.

    On POSIX, Ubuntu llama.cpp tarballs ship shared libraries (libllama.so,
    libggml-*.so) next to the binary, in lib/, ../lib/, or a nested cudart
    subdir without rpath — prepend all to LD_LIBRARY_PATH so startup and
    --version/--help/--list-devices probes load them reliably.
    """
    from . import llama_config as _llama_cfg
    if platform.system() != "Windows":
        spawn_env = dict(os.environ)
        bin_path = Path(llama_bin) if llama_bin else Path(_llama_cfg.LLAMA_BIN)
        bin_dir = bin_path.parent
        ld_parts = [str(bin_dir), f"{bin_dir}/lib"]
        sib_lib = bin_dir.parent / "lib"
        sib_str = str(sib_lib)
        if sib_str and sib_str not in ld_parts:
            ld_parts.append(sib_str)
        try:
            if bin_dir.is_dir():
                for child in sorted(bin_dir.iterdir()):
                    if child.is_dir() and any(child.glob("libcudart.so*")):
                        c_str = str(child)
                        if c_str not in ld_parts:
                            ld_parts.append(c_str)
        except OSError:
            pass
        ldp = ":".join(ld_parts)
        existing = spawn_env.get("LD_LIBRARY_PATH")
        spawn_env["LD_LIBRARY_PATH"] = f"{ldp}:{existing}" if existing else ldp
        return spawn_env
    if not for_probe and getattr(_llama_cfg, "GPU_BACKEND", "") == "vulkan":
        if (
            getattr(_llama_cfg, "VK_DISABLE_HOST_VISIBLE_VIDMEM", True)
            and "GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM" not in os.environ
        ):
            spawn_env = dict(os.environ)
            spawn_env["GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM"] = "1"
            return spawn_env
    return None


def _probe_binary_build(llama_bin: str) -> int:


    import re as _re
    _probe_env = _build_llama_spawn_env(llama_bin, for_probe=True)

    def _parse_build(text: str) -> int:
        for pattern in [r'build[:\s]+(\d{4,})', r'build_info[:\s]+b(\d{4,})', r'version[:\s]+(\d+)', r'\bb(\d{4,})\b']:
            m = _re.search(pattern, text, _re.IGNORECASE)
            if m:
                return int(m.group(1))
        return 0

    for flag in ["--version", "-v", "--help"]:
        try:
            r = subprocess.run(
                [llama_bin, flag],
                capture_output=True, text=True, timeout=10,
                encoding="utf-8", errors="replace",
                env=_probe_env,
                creationflags=_WIN_CNF,
            )
            text = (r.stdout or "") + (r.stderr or "")
            build = _parse_build(text)
            if build > 0:
                return build
        except Exception:
            continue
    _fm = _re.search(r'b(\d{4,})', str(llama_bin), _re.IGNORECASE)
    if _fm:
        return int(_fm.group(1))
    return 0

def _probe_backend_devices(llama_bin: str, backend: str) -> bool | None:


    import re as _re_dev
    _probe_env = _build_llama_spawn_env(llama_bin, for_probe=True)
    try:
        r = subprocess.run(
            [llama_bin, "--list-devices"],
            capture_output=True, text=True, timeout=15,
            encoding="utf-8", errors="replace",
            env=_probe_env,
            creationflags=_WIN_CNF,
        )
        text = (r.stdout or "") + (r.stderr or "")
        if not text.strip():
            return None
        # ROCM-PROBE (audit 2026-11-03): a ROCm build lists devices as
        # "ROCm0"/"ROCm1" and ships libggml-rocm (older: libggml-hip). The
        # vulkan/cuda-only probes hard-blocked every ROCm load.
        _kw = {"cuda": "cuda", "rocm": r"(?:rocm|hip)"}.get(backend, "vulkan")
        return bool(_re_dev.search(rf"{_kw}\s*\d+", text.lower()))
    except Exception:
        return None

def _probe_backend_dlls(llama_bin: str, backend: str) -> bool | None:


    if backend == "cpu":
        return True  # CPU-BACKEND: no backend runtime libs needed
    import glob as _glob_dll
    exe = Path(llama_bin)
    dll_dir = exe.parent
    _posix = platform.system() != "Windows"
    _so = ".so" if _posix else ".dll"
    _search_dirs = [dll_dir]
    if _posix and (dll_dir.parent / "lib").is_dir():
        _search_dirs.append(dll_dir.parent / "lib")

    def _has_lib(stem: str) -> bool:
        pat = f"*{stem}{_so}*" if _posix else f"*{stem}{_so}"
        return any(list(d.rglob(pat)) for d in _search_dirs if d.is_dir())

    try:
        if backend == "cuda":
            # SO-LAYOUT (2026-09-13): ubuntu tarballs ship lib/libggml-cuda.so
            # (lib prefix + lib/ or ../lib/ subdir) — rglob covers all layouts.
            if not _has_lib("ggml-cuda"):
                return False
            if not _posix:
                for _base in ("cudart64", "cublas64", "cublasLt64"):
                    if not _glob_dll.glob(str(dll_dir / f"{_base}*.dll")):
                        return False
        elif backend == "rocm":
            # ROCM-PROBE (audit 2026-11-03): llama.cpp ROCm builds ship
            # libggml-rocm.so (older releases: libggml-hip.so). Both are
            # valid HIP/ROCm runtime libraries.
            if not (_has_lib("ggml-rocm") or _has_lib("ggml-hip")):
                return False
        else:
            # Enumerate, don't stat: while antivirus scans a fresh DLL, stat()
            # can fail while the name is still listed in the directory.
            if not _has_lib("ggml-vulkan"):
                return False
        return True
    except Exception:
        return None

def _prefetch_key(model: str, num_ctx: int) -> tuple[str, int]:
    return (_strip_alias(model), int(num_ctx or CONTEXT_SIZE_DEFAULT))

def _tcp_alive(port: int, timeout: float = 0.4) -> bool:
    """Blocking TCP check — call only via run_in_executor."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False

def _inodes_for_port(proc_net: str, port: int) -> set:
    """Listening-socket inodes for port from /proc/net/tcp{,6} content (pure)."""
    _inodes: set = set()
    _want = f"{port:04X}"
    for _line in proc_net.splitlines()[1:]:
        _parts = _line.split()
        if len(_parts) < 10:
            continue
        if _parts[3] != "0A":  # TCP_LISTEN
            continue
        if _parts[1].split(":")[-1].upper() != _want:
            continue
        _inodes.add(_parts[9])
    return _inodes


def _kill_port_via_proc(port: int) -> bool:
    """Port -> PID via /proc/net/tcp + /proc/<pid>/fd, kill after cmdline check."""
    import glob as _g
    import re as _re_p
    _inodes: set = set()
    for _pf in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(_pf, "r", encoding="utf-8", errors="replace") as _f:
                _inodes |= _inodes_for_port(_f.read(), port)
        except (OSError, ValueError, TypeError, IndexError, KeyError):
            continue
    if not _inodes:
        return False
    _killed = False
    for _fd_path in _g.glob("/proc/[0-9]*/fd/*"):
        try:
            _target = os.readlink(_fd_path)
        except OSError:
            continue
        _m = _re_p.match(r"socket:\[(\d+)\]", _target)
        if not _m or _m.group(1) not in _inodes:
            continue
        _pid = int(_fd_path.split("/")[2])
        try:
            with open(f"/proc/{_pid}/cmdline", "rb") as _cf:
                _cmd = _cf.read().decode("utf-8", "replace")
        except OSError:
            continue
        from backend.custom_engine import allowed_engine_bin_stems
        _allowed_bins = allowed_engine_bin_stems()
        _argv0_stem = Path(_cmd.split("\x00", 1)[0]).stem.strip().lower()
        if _argv0_stem not in _allowed_bins:
            logger.warning(f"Port-Cleanup: PID {_pid} on port {port} is not an allowed engine binary ({_argv0_stem or '?'}) - skip")
            continue
        try:
            os.kill(_pid, 9)
            _killed = True
            logger.info(f"Port-Cleanup: PID {_pid} on port {port} killed (proc-scan)")
        except OSError as exc:
            logger.debug("Port-Cleanup: os.kill(%s) skipped: %s", _pid, exc)
    return _killed


def _kill_port_sync(port: int):


    if platform.system() != "Windows":
        # POSIX (Linux audit 2026-11-03): `fuser -k` killed whatever owned the
        # port - including a user's dev server on 8101-8103. Only the
        # cmdline-checked /proc scan may kill, and only a llama-server.
        try:
            _kill_port_via_proc(port)
        except Exception as _pe:
            logger.warning("Port-Cleanup: proc scan failed: %s", _pe)
        # PKILL-DROPPED (2026-09-19): the old last resort 'pkill -9 -f
        # llama-server' was name-based and killed EVERY llama-server on the
        # host — other slots and foreign processes included. The /proc scan
        # above is port-scoped and cmdline-checked; if it finds nothing,
        # startup port-conflict handling takes over.
        return
    try:
        r = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True, text=True, timeout=10,
            encoding="utf-8", errors="replace",
            creationflags=_WIN_CNF,
        )
        pids = set()
        for line in r.stdout.splitlines():
            # Windows-Format: Proto LocalAddress ForeignAddress State PID
            parts = line.split()
            if len(parts) < 5:
                continue
            if parts[0].upper() != "TCP":
                continue
            local_addr = parts[1]
            foreign_addr = parts[2].upper()
            state = parts[3].upper()
            # Match LISTENING regardless of Windows UI locale (e.g. German "ABHÖREN" or OEM codepage artifacts).
            is_listening = (
                state in ("LISTENING", "LISTEN", "ABHÖREN", "ABHOREN")
                or state.startswith("ABH")
                or foreign_addr in ("0.0.0.0:0", "[::]:0", "*:*")
            )
            if not is_listening:
                continue
            if not local_addr.endswith(f":{port}"):
                continue
            try:
                pids.add(int(parts[-1]))
            except ValueError:
                continue
        from backend.custom_engine import allowed_engine_bin_stems
        _allowed_bins = allowed_engine_bin_stems()
        for pid in pids:
            if pid <= 4:
                continue
            try:
                tr = subprocess.run(
                    ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                    capture_output=True, text=True, timeout=5,
                    encoding="utf-8", errors="replace",
                    creationflags=_WIN_CNF,
                )
                tline = (tr.stdout or "").strip()
                _first_col = tline.split(",", 1)[0].strip().strip('"')
                _img_stem = Path(_first_col).stem.strip().lower() if _first_col else ""
                if _img_stem not in _allowed_bins:
                    logger.warning(f"Port-Cleanup: PID {pid} on port {port} is not an allowed engine binary ({_img_stem or '?'}) - skip")
                    continue
            except Exception:
                logger.warning(f"Port-Cleanup: PID {pid} on port {port} could not be verified - skip")
                continue
            try:
                # Same as the /T in the own-process kill (see kill()).
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True, timeout=5,
                    creationflags=_WIN_CNF,
                )
                logger.info(f"Port-Cleanup: PID {pid} on port {port} killed (incl. process tree)")
            except (OSError, subprocess.SubprocessError) as exc:
                logger.debug("Port-Cleanup: taskkill(%s) skipped: %s", pid, exc)
    except Exception as e:
        logger.debug(f"Port-Cleanup failed for port {port}: {e}")

def resolve_default_idle_timeout() -> float | None:
    """Resolve the default idle unload timeout (seconds) from live settings.

    Reads ``default_keep_alive`` from ``core.state.settings`` (e.g. ``"10m"``,
    ``"5m"``, ``"0"``, ``"-1"``) and falls back to
    ``DEFAULT_IDLE_TIMEOUT_SECONDS``. Returns ``None`` only when the user
    explicitly configured infinite keep-alive (``"-1"``).
    """
    import re as _re
    from .llama_config import DEFAULT_IDLE_TIMEOUT_SECONDS as _DEF_TO

    raw = None
    try:
        from core.state import settings as _st
        if isinstance(_st, dict):
            raw = _st.get("default_keep_alive")
    except (ImportError, AttributeError):
        raw = None
    if raw is None or str(raw).strip() == "":
        return float(_DEF_TO)
    if isinstance(raw, (int, float)):
        v = float(raw)
        return None if v < 0 else v
    s = str(raw).strip().lower()
    if s in ("-1", "-1s", "inf", "infinite", "forever"):
        return None
    if s in ("0", "0s"):
        return 0.0
    m = _re.match(r"^(\d+(?:\.\d+)?)\s*([smhd]?)$", s)
    if m:
        n = float(m.group(1))
        unit = m.group(2)
        return n * {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0, "": 1.0}.get(unit, 1.0)
    try:
        v = float(s)
        return None if v < 0 else v
    except ValueError:
        return float(_DEF_TO)


def _nm(m):
    import re
    # SLOT-MATCH CANONICALIZATION: strip :latest (any casing) AND #N aliases,
    # then case-fold. #N is a pre-explore auto-alias decorator that must not
    # prevent reusing an already-loaded slot for the same base model.
    # CASE-FOLD (35B lever 8, 2026-11-12): role configs / orphan adoption can
    # hand over the same model with different label casing ("Qwen3.6:35B...")
    # — a case-sensitive compare then reloaded a perfectly resident slot on
    # every role switch (15-35 s thrash). GGUF/model keys have no
    # case-significant distinction, so matching folds to lower case.
    s = re.sub(r"#\d+$", "", str(m or "").strip())
    s = re.sub(r":latest$", "", s, flags=re.IGNORECASE)
    return s.lower()
