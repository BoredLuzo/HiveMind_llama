# -*- coding: utf-8 -*-
"""Generic support for user-configured local/external custom inference binaries.

Profiles under ``model_configs/user/*.json`` may declare ``server_bin`` (a
local OpenAI-compatible server binary) or ``external_port`` (an already-running
local server). Keeping all custom-engine logic isolated here avoids hardcoding
engine-specific branches in ``manager_load.py`` or maintaining live-only forks.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import sys
import time
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

import httpx
from utils.httpx_utils import LOCAL_HTTP as _LOCAL_HTTP

from utils.file import paths_match

if TYPE_CHECKING:
    from backend.llama_slots import ModelSlot

logger = logging.getLogger("hivemind.custom_engine")

_WIN_CNF = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
_REPO_ROOT = Path(__file__).resolve().parent.parent
# Interpreters, shells and system processes must never become "engine"
# stems: stale-port cleanup terminates processes by stem. Regex-based so
# versioned names (python3.12, pythonw, node18, ...) are covered too.
_DENY_BIN_RE = re.compile(
    r"(?:python\d*(?:\.\d+)*[tw]?|pypy\d*(?:\.\d+)*|node\d*|nodejs|deno|bun"
    r"|perl\d*(?:\.\d+)*|ruby\d*(?:\.\d+)*|php\d*(?:\.\d+)*"
    r"|cmd|powershell|pwsh|bash\d*|sh|dash|ash|zsh|fish|ksh\d*|mksh|csh|tcsh|busybox"
    r"|env|sudo|su|explorer|svchost|conhost|system|init|systemd|services|wininit|lsass)",
    re.IGNORECASE,
)


def _is_denied_bin_stem(server_bin: str) -> bool:
    """True when *server_bin* names an interpreter, shell or system process."""
    # PureWindowsPath splits on both / and \ - a Windows-style server_bin
    # is still recognised when checked on POSIX.
    p = PureWindowsPath(server_bin.strip())
    name = p.name.strip().lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return any(_DENY_BIN_RE.fullmatch(c) for c in (name, p.stem.strip().lower()) if c)


_CLI_FLAG_RE = re.compile(r"--[a-z0-9][a-z0-9_-]*", re.IGNORECASE)
_PROBED_FLAGS_CACHE: dict[tuple[str, int, int], frozenset[str] | None] = {}


def _probe_custom_bin_flags(bin_path: Path) -> frozenset[str] | None:
    """Probe ``<bin> --help`` once (cached by path/mtime/size) to detect supported CLI flags."""
    try:
        st = bin_path.stat()
        if int(st.st_size) < 1024:
            return None
        cache_key = (str(bin_path), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None
    if cache_key in _PROBED_FLAGS_CACHE:
        return _PROBED_FLAGS_CACHE[cache_key]
    flags: frozenset[str] | None = None
    try:
        from backend.llama_manager_utils import _build_llama_spawn_env
        run_kw: dict = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 3.0,
            "cwd": str(bin_path.parent),
            "env": _build_llama_spawn_env(bin_path, for_probe=True),
        }
        if sys.platform == "win32":
            run_kw["creationflags"] = _WIN_CNF
        res = subprocess.run([str(bin_path), "--help"], **run_kw)
        combined = f"{res.stdout or ''}\n{res.stderr or ''}"
        found = frozenset(m.group(0).lower() for m in _CLI_FLAG_RE.finditer(combined))
        if found & {"--model", "--serve", "--help"}:
            flags = found
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        flags = None
    _PROBED_FLAGS_CACHE[cache_key] = flags
    return flags


def custom_engine_profile(model: str) -> dict:
    """Return profile dict when *model* configures ``server_bin`` or ``external_port``."""
    try:
        from model_configs.models_registry import get_profile as _get_profile
        prof = _get_profile(model) or {}
        if prof.get("server_bin") or prof.get("external_port"):
            return dict(prof)
    except (ImportError, OSError, ValueError, TypeError, AttributeError):
        pass
    return {}


def engine_reads_effort_itself(model: str) -> bool:
    """True for an own engine without Jinja: it gets the exact effort number.

    A llama.cpp fork renders the model's template, which may reject numbers.
    """
    server_bin = str(custom_engine_profile(model).get("server_bin") or "").strip()
    flags = _probe_custom_bin_flags(Path(server_bin)) if server_bin else None
    return bool(flags) and not flags & {"--jinja", "--chat-template", "--chat-template-file"}


def is_custom_engine_model(model: str) -> bool:
    """Return True when *model* uses a user-configured custom server binary or external port."""
    return bool(custom_engine_profile(model))


def models_from_user_files() -> dict[str, str]:
    """name -> model file, for profiles in ``model_configs/user`` that bring their own model.

    ``gguf`` names the file; a server that HiveMind does not start has none ("").
    """
    from model_configs import models_registry
    models_registry._ensure_cache()
    return {name: str(prof.get("gguf") or "").strip()
            for name, prof in models_registry._user_cache.items()
            if prof.get("gguf") or prof.get("external_port")}


def user_file_problems() -> list[str]:
    """What keeps an engine file in ``model_configs/user`` from working, one line each."""
    from backend import llama_models as _lm
    from backend.model_ready import model_problem
    from model_configs import models_registry
    out: list[str] = []
    first: dict[str, str] = {}  # model -> its file
    for path in sorted(models_registry.USER_DIR.glob("*.json")):
        try:
            data = models_registry.read_file(path)
        except json.JSONDecodeError as exc:
            out.append(f"{path.name} is not valid JSON: {exc}. Write paths with / instead of \\.")
            continue
        except (OSError, ValueError) as exc:
            out.append(f"{path.name}: {exc}")
            continue
        model = models_registry._canonical_from_file(path, data)
        if (other := first.setdefault(model.casefold(), path.name)) != path.name:
            out.append(f"{path.name}: {other} is for {model} too. Keep one of the two files.")
        gguf = str(data.get("gguf") or "").strip()
        if gguf and not Path(gguf).is_file():
            out.append(f"{path.name}: the model file does not exist: {gguf}")
        elif gguf or (data.get("server_bin") and _lm.resolve_model_path(model, quiet=True) is not None):
            problem = model_problem(model)
            if problem:
                out.append(f"{path.name}: {problem.reason} {problem.fix}")
    return out


def allowed_engine_bin_stems(root_dir: Path | None = None) -> set[str]:
    """Return lowercase executable stems safe to terminate during stale-port cleanup."""
    allowed = {"llama-server", "llama_server"}
    from model_configs.models_registry import read_file
    user_dir = (root_dir or _REPO_ROOT) / "model_configs" / "user"
    try:
        if not user_dir.is_dir():
            return allowed
        for prof_file in user_dir.glob("*.json"):
            try:
                server_bin = str(read_file(prof_file).get("server_bin") or "").strip()
                if server_bin:
                    stem = Path(server_bin).stem.strip().lower()
                    if len(stem) >= 3 and not _is_denied_bin_stem(server_bin):
                        allowed.add(stem)
            except (OSError, ValueError, TypeError):
                continue
    except (OSError, RuntimeError):
        pass
    return allowed


def resolve_custom_model_from_props(
    props: dict,
    model_path: str,
    root_dir: Path | None = None,
) -> str | None:
    """Resolve an orphan custom-engine server's ``/props`` back to its ``:custom`` model key."""
    if not isinstance(props, dict) or not model_path:
        return None
    eng_tag = str(props.get("engine") or "").strip().lower()
    if not eng_tag or eng_tag in ("llama", "llama.cpp", "llama-server"):
        return None
    models_file = (root_dir or _REPO_ROOT) / "models.json"
    try:
        if not models_file.is_file():
            return None
        mapping = json.loads(models_file.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(mapping, dict):
            return None
    except (OSError, ValueError, TypeError):
        return None

    matches: list[str] = []
    for mk, mv in mapping.items():
        if ":custom" not in str(mk).lower():
            continue
        cand_p = str(mv.get("path") if isinstance(mv, dict) else (mv or "")).strip()
        if cand_p and paths_match(model_path, cand_p):
            matches.append(str(mk))
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]
    # Tie-break multiple :custom profiles sharing one GGUF by live vision modality.
    live_vision = bool((props.get("modalities") or {}).get("vision")) if isinstance(props.get("modalities"), dict) else None
    if live_vision is not None:
        for mk in matches:
            prof = custom_engine_profile(mk)
            _caps_raw = prof.get("capabilities")
            caps: dict = _caps_raw if isinstance(_caps_raw, dict) else {}
            if "vision" in caps and bool(caps.get("vision")) == live_vision:
                return mk
    return matches[0]


async def start_custom_engine_process(
    manager,
    slot: ModelSlot,
    model: str,
    gguf_path,
    num_ctx: int,
    n_parallel: int,
    ce_prof: dict,
    *,
    vision: bool = False,
) -> None:
    """Spawn a user-configured custom server binary (``server_bin`` in user profile).

    Skips llama-server-only CLI flags and rigid llama-server VRAM pre-flight so
    self-balancing custom engines manage GPU/CPU placement themselves.
    """
    from backend.llama_manager_utils import (
        LLAMA_STARTUP_READY_TIMEOUT_SECONDS,
        SlotAbortedError,
        _kill_slot_async,
    )
    from backend.model_ready import ModelLoadError, ModelNotReadyError
    from backend.manager_load import (
        _archive_old_slot_logs,
        _get_reasoning_override,
        _omit_mmproj_for,
    )

    bin_raw = str(ce_prof.get("server_bin") or "").strip()
    bin_path = Path(bin_raw)
    if not await asyncio.to_thread(bin_path.is_file):
        raise ModelNotReadyError(
            f"The custom engine for {model} does not exist: {bin_path}.",
            "Correct server_bin in the model profile (model_configs/user).")
    engine_label = str(ce_prof.get("engine_label") or bin_path.stem).strip() or "CustomEngine"
    extra_raw = ce_prof.get("server_extra_args")
    extra_args: list[str] = []
    if isinstance(extra_raw, str):
        extra_args = [tok for tok in extra_raw.split() if tok]
    elif isinstance(extra_raw, list):
        extra_args = [str(tok).strip() for tok in extra_raw if str(tok).strip()]

    own_args = ce_prof.get("server_args")  # the whole command, for a program with other arguments
    probed_flags = None if own_args else await asyncio.to_thread(_probe_custom_bin_flags, bin_path)

    def _supports_flag(prof_key: str, flag_name: str) -> bool:
        override = ce_prof.get(prof_key)
        if override is True:
            return True
        if override is False:
            return False
        if probed_flags is None:
            return True
        return flag_name in probed_flags

    ea_low = {a.lower() for a in extra_args}
    # CUSTOM-MTP (2026-12-09): Qwen4 GSQ-RCO GGUFs carry a built-in MTP layer
    # (blk.40, --enable-mtp in Qwen4HIP). Enable it only when the profile asks
    # for it (or the GGUF header says has_mtp) AND the probed binary lists the
    # flag; explicit --enable-mtp/--mtp-draft/--dflash in server_extra_args
    # always wins. Passing an unknown flag would kill the engine at startup,
    # so a failed probe does NOT count as support here.
    mtp_args: list[str] = []
    _mtp_want = ce_prof.get("mtp")
    if _mtp_want is None:
        try:
            from backend.gguf_meta import read_gguf_metadata as _read_mtp_meta
            _mtp_want = bool((_read_mtp_meta(str(gguf_path)) or {}).get("has_mtp"))
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
            _mtp_want = False
    _mtp_probe_ok = ("--enable-mtp" in probed_flags) if probed_flags is not None else False
    _mtp_pass = ce_prof.get("server_pass_enable_mtp")
    if _mtp_pass is not None:
        _mtp_probe_ok = bool(_mtp_pass)
    if (_mtp_want
            and not ({"--enable-mtp", "--mtp-draft", "--dflash"} & ea_low)
            and _mtp_probe_ok):
        mtp_args.append("--enable-mtp")
        _mtp_n = ce_prof.get("mtp_draft_n_max")
        if _mtp_n is not None:
            try:
                _mtp_n = max(1, min(7, int(_mtp_n)))
            except (TypeError, ValueError):
                _mtp_n = None
            if _mtp_n is not None and probed_flags is not None and ("--mtp-draft" in probed_flags):
                mtp_args.extend(["--mtp-draft", str(_mtp_n)])
    vis_args: list[str] = []
    _ce_caps_raw = ce_prof.get("capabilities")
    caps: dict = _ce_caps_raw if isinstance(_ce_caps_raw, dict) else {}
    vis_cap = caps.get("vision")
    mmp_fn = str(ce_prof.get("mmproj_filename") or "").strip()
    if not ({"--mmproj", "--no-mmproj", "--no-vision"} & ea_low):
        if vis_cap is False or _omit_mmproj_for(model, vision=bool(vision or vis_cap)):
            if _supports_flag("server_pass_no_mmproj", "--no-mmproj"):
                vis_args.append("--no-mmproj")
        elif mmp_fn:
            def _resolve_custom_mmproj() -> Path | None:
                cand = Path(gguf_path).resolve().parent / mmp_fn
                if not cand.is_file():
                    from backend.llama_models import resolve_mmproj_path
                    alt = resolve_mmproj_path(model)
                    if alt and Path(alt).is_file():
                        cand = Path(alt)
                return cand if cand.is_file() else None

            mmp_cand = await asyncio.to_thread(_resolve_custom_mmproj)
            if mmp_cand is not None:
                vis_args.extend(["--mmproj", str(mmp_cand)])

    ctx_args: list[str] = (
        []
        if ({"--ctx", "-c", "--ctx-size"} & ea_low)
        else ["--ctx-size", str(num_ctx)]
    )
    parallel_args: list[str] = (
        ["--parallel", str(max(1, n_parallel))]
        if (not ({"--parallel", "-np"} & ea_low) and _supports_flag("server_pass_parallel", "--parallel"))
        else []
    )
    cmd = [
        str(bin_path),
        "--model", str(gguf_path),
        "--host", "127.0.0.1",
        "--port", str(slot.port),
        *ctx_args,
        *parallel_args,
        "--serve",
        *vis_args,
        *mtp_args,
        *extra_args,
    ]
    if own_args:
        values = {"{model}": gguf_path, "{port}": slot.port, "{ctx}": num_ctx}
        cmd = [str(bin_path)] + [re.sub(r"\{(model|port|ctx)\}", lambda m: str(values[m[0]]), str(a)) for a in own_args]

    log_path = (
        _REPO_ROOT / "logs"
        / f"llama_server_{slot.port}_{time.strftime('%Y%m%d-%H%M%S')}.log"
    )

    def _open_custom_log():
        log_path.parent.mkdir(parents=True, exist_ok=True)
        return open(log_path, "w", encoding="utf-8", errors="replace")

    log_file = await asyncio.to_thread(_open_custom_log)
    try:
        await asyncio.to_thread(_archive_old_slot_logs, log_path.parent, slot.port)
    except OSError as cleanup_exc:
        logger.warning("SLOT-LOG-CLEANUP failed: %s", cleanup_exc)
    log_file_closed = False
    entry_slot_gen = getattr(slot, "_lifecycle_gen", None)
    try:
        header_txt = (
            f"=== {engine_label} START ===\n"
            f"Model   : {model}\n"
            f"Binary  : {bin_path}\n"
            f"GGUF    : {gguf_path}\n"
            f"Port    : {slot.port}\n"
            f"ctx     : {num_ctx}\n"
            f"CMD     : {' '.join(cmd)}\n"
            f"========================\n\n"
        )

        def _write_custom_header() -> None:
            log_file.write(header_txt)
            log_file.flush()

        await asyncio.to_thread(_write_custom_header)

        await manager._kill_port(slot.port)
        logger.info("Starting %s: model=%s port=%d ctx=%d", engine_label, model, slot.port, num_ctx)
        logger.info("GGUF path: %s", gguf_path)
        logger.info("CMD: %s", " ".join(cmd))

        if entry_slot_gen is not None and getattr(slot, "_lifecycle_gen", entry_slot_gen) != entry_slot_gen:
            raise SlotAbortedError(f"Model load for '{model}' aborted before process spawn.")
        slot._ready_event.clear()

        wait_aborted = False
        spawned_proc = None
        async with manager._vulkan_init_sem:
            if entry_slot_gen is not None and getattr(slot, "_lifecycle_gen", entry_slot_gen) != entry_slot_gen:
                raise SlotAbortedError(
                    f"Model load for '{model}' aborted while waiting for GPU-init semaphore."
                )

            def _spawn_custom_proc():
                from backend.llama_manager_utils import _build_llama_spawn_env
                _popen_kw: dict = {
                    "stdout": log_file,
                    "stderr": log_file,
                    "cwd": str(bin_path.parent),
                    "env": _build_llama_spawn_env(bin_path),
                }
                if sys.platform == "win32":
                    _popen_kw["creationflags"] = _WIN_CNF
                else:
                    _popen_kw["start_new_session"] = True
                proc = subprocess.Popen(cmd, **_popen_kw)
                log_file.close()
                return proc

            spawn_task = asyncio.create_task(asyncio.to_thread(_spawn_custom_proc))
            try:
                slot.process = await spawn_task
            except asyncio.CancelledError:
                def _kill_orphan_custom(t: asyncio.Task) -> None:
                    if not t.cancelled() and t.exception() is None:
                        _p = t.result()
                        if _p is not None and _p.poll() is None:
                            try:
                                _p.terminate()
                            except OSError:
                                pass
                    try:
                        log_file.close()
                    except OSError:
                        pass
                spawn_task.add_done_callback(_kill_orphan_custom)
                raise
            log_file_closed = True
            spawned_proc = slot.process
            spawned_gen = getattr(slot, "_lifecycle_gen", None)
            slot.model = model
            slot.loaded_at = time.time()
            slot._vision = False
            slot._num_ctx = num_ctx
            slot._n_parallel = max(1, n_parallel)
            slot._jinja = bool(ce_prof.get("jinja", True))
            ro = _get_reasoning_override(manager, model)
            if ro is not None:
                slot._reasoning_on = bool(ro)
            else:
                rv = str(ce_prof.get("reasoning") or "").strip().lower()
                slot._reasoning_on = True if rv == "on" else (False if rv == "off" else None)

            wait_done = False
            try:
                ready = await slot.wait_ready(
                    timeout=LLAMA_STARTUP_READY_TIMEOUT_SECONDS,
                    http_client=manager._get_shared_http_client(),
                    expected_process=spawned_proc,
                    lifecycle_gen=spawned_gen,
                )
                wait_aborted = (
                    (spawned_gen is not None and getattr(slot, "_lifecycle_gen", spawned_gen) != spawned_gen)
                    or slot.process is not spawned_proc
                )
                wait_done = True
            finally:
                if not wait_done:
                    if spawned_proc is not None and spawned_proc.poll() is None:
                        try:
                            spawned_proc.terminate()
                        except OSError:
                            pass
                    if slot.process is spawned_proc:
                        slot._loading = False
        if wait_aborted:
            if slot.process is spawned_proc:
                await _kill_slot_async(slot)
            elif spawned_proc is not None and spawned_proc.poll() is None:
                try:
                    spawned_proc.terminate()
                except OSError:
                    pass
            raise SlotAbortedError(f"Model load for '{model}' aborted (slot killed or purged).")
        if not ready:
            slot._loading = False
            exit_code = slot.process.poll() if slot.process else -1
            log_content = (
                await asyncio.to_thread(log_path.read_text, encoding="utf-8", errors="replace")
            )[-8000:]
            await _kill_slot_async(slot)
            short = (
                f"{engine_label} for '{model}' crashed (exit={exit_code})."
                if exit_code is not None else
                f"{engine_label} for '{model}' was not ready after "
                f"{int(LLAMA_STARTUP_READY_TIMEOUT_SECONDS)}s."
            )
            raise ModelLoadError(f"{short}\nLog ({log_path}):\n{log_content}",
                                 short=f"{short}\nLog: {log_path}")

        slot.last_warning = ""
        props_timeout = httpx.Timeout(connect=2.0, read=10.0, write=2.0, pool=2.0)
        try:
            shared_c = (
                manager._get_shared_http_client()
                if hasattr(manager, "_get_shared_http_client")
                else None
            )
            if shared_c is not None and not getattr(shared_c, "is_closed", False):
                props = (
                    await shared_c.get(f"http://127.0.0.1:{slot.port}/props", timeout=props_timeout)
                ).json()
            else:
                async with httpx.AsyncClient(**_LOCAL_HTTP, timeout=props_timeout) as client:
                    props = (await client.get(f"http://127.0.0.1:{slot.port}/props")).json()
            if isinstance(props, dict):
                dgs = props.get("default_generation_settings")
                dgs_dict = dgs if isinstance(dgs, dict) else {}
                props_ctx = props.get("n_ctx") or dgs_dict.get("n_ctx")
                if props_ctx is not None:
                    try:
                        n_ctx_int = int(props_ctx)
                        if n_ctx_int > 0:
                            slot._num_ctx = n_ctx_int
                    except (TypeError, ValueError):
                        pass
                vram_mib_raw = props.get("vram_mib")
                if vram_mib_raw is not None:
                    try:
                        vram_mib_f = float(vram_mib_raw)
                        if vram_mib_f > 0:
                            setattr(slot, "_reported_vram_mib", vram_mib_f)
                    except (TypeError, ValueError):
                        pass
            attn = props.get("attention", {}) if isinstance(props, dict) else {}
            slot.swa_window = int(
                attn.get("sliding_window_size")
                or attn.get("sliding_window")
                or attn.get("rope_sliding_window")
                or 0
            )
            slot.hybrid_swa_window = int(attn.get("hybrid_swa_window") or 0)
            _mods = (props.get("modalities") or {}) if isinstance(props, dict) else {}
            slot.vision_active = bool(_mods.get("vision"))
            slot._vision = slot.vision_active
            slot.audio_active = bool(_mods.get("audio"))
        except (OSError, RuntimeError, ValueError, TypeError, KeyError,
                AttributeError, IndexError, httpx.HTTPError):
            slot.swa_window = 0
            slot.hybrid_swa_window = 0
            setattr(slot, "_reported_vram_mib", 0.0)

        if entry_slot_gen is not None and getattr(slot, "_lifecycle_gen", entry_slot_gen) != entry_slot_gen:
            raise SlotAbortedError(f"Model load for '{model}' aborted (slot killed or purged).")
        slot._loading = False
        slot._ready_event.set()
        logger.info("Slot %d: %s (%s) ready on port %d", slot.slot_id, model, engine_label, slot.port)
    finally:
        if entry_slot_gen is None or getattr(slot, "_lifecycle_gen", entry_slot_gen) == entry_slot_gen:
            slot._loading = False
        if not log_file_closed:
            try:
                log_file.close()
            except OSError:
                pass
