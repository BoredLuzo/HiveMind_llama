


import logging
import re
from pathlib import Path
from typing import Any
import subprocess
import threading
import time
import uuid

logger = logging.getLogger("hivemind.background")

_MAX_OUTPUT_CHARS = 20000
_READ_CHUNK_CHARS = 4096
_MAX_PROCESSES = 8

# A single & (not &&, 2>&1 or &>) and everything else that separates commands.
_TRAILING_AMP = re.compile(r"(?<![&>])&\s*$")
_SEPARATORS = re.compile(r"&&|\|\||[;\n|]|(?<![>&])&(?![>&])")
# Commands that only end when someone stops them. Matched against the last part
# of a command line, without env assignments, nohup and package runners.
_SERVER = re.compile(
    r"(?:(?:node|bun|deno run|tsx|ts-node|python3?|py)(?: -\S+)* (?:\S*[/\\])?"
    r"(?:dev[-_.]?)?serve(?:r)?\.(?:[cm]?[jt]s|py)"
    r"|(?:npm|pnpm|yarn|bun)(?: run)? (?:dev|start|serve|preview|watch)(?::\S+)?"
    r"|(?:python3?|py)(?: -\S+)* (?:http\.server|(?:uvicorn|hypercorn|flask|streamlit) .+)"
    r"|(?:python3?|py) \S*manage\.py runserver"
    r"|uvicorn \S+|gunicorn \S+|hypercorn \S+|flask .*run|streamlit run \S+"
    r"|(?:next|nuxt|astro) (?:dev|start|preview)"
    r"|ng serve|webpack serve|webpack-dev-server|http-server|live-server|serve|nodemon"
    r"|rails s(?:erver)?|php -S \S+)(?: .*)?"
    r"|vite(?: dev| serve| preview)?(?: -.*)?",
)
_PREFIX = re.compile(r"(?:\w+=\S*|nohup|exec|npx(?: -y| --yes)?|bunx|uv run|poetry run)\s+")

_REGISTRY: dict[str, dict] = {}
_LOCK = threading.Lock()


def _terminate(entry: dict):
    # SANDBOX: job terminate first (tree, race-free); legacy kill as fallback.
    _job = entry.get("job")
    if _job is not None:
        try:
            _job.terminate()
        except (OSError, ValueError, RuntimeError) as exc:
            logger.debug("[bg] job.terminate failed: %s", exc)
        finally:
            try:
                _job.close()
            except (OSError, ValueError, RuntimeError) as exc:
                logger.debug("[bg] job.close failed: %s", exc)
    try:
        proc = entry.get("proc")
        if proc is not None and proc.poll() is None:
            from tools.sandbox import kill_tree as _kill_tree
            _kill_tree(proc)
            try:
                proc.terminate()
            except (OSError, RuntimeError) as exc:
                logger.debug("[bg] proc.terminate failed: %s", exc)
            try:
                proc.wait(timeout=3)
            except (OSError, subprocess.SubprocessError, RuntimeError):
                try:
                    proc.kill()
                except (OSError, RuntimeError) as exc:
                    logger.debug("[bg] proc.kill failed: %s", exc)
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        logger.debug("[bg] process cleanup failed: %s", exc)


def _append_bg_line(handle: str, line: str) -> bool:
    with _LOCK:
        entry = _REGISTRY.get(handle)
        if entry is None:
            return False
        buf = entry["buf"] + line
        entry["dropped"] = entry.get("dropped", 0) + max(0, len(buf) - _MAX_OUTPUT_CHARS)
        entry["buf"] = buf[-_MAX_OUTPUT_CHARS:]
        return True


def _reader(handle: str, proc: subprocess.Popen):
    try:
        stream = proc.stdout
        if stream is None:
            return
        if callable(getattr(stream, "readline", None)):
            while True:
                _line = stream.readline(_READ_CHUNK_CHARS)
                if not _line:
                    break
                if not _append_bg_line(handle, _line):
                    return
        else:
            for _line in stream:
                if _line and not _append_bg_line(handle, _line):
                    return
    except (OSError, ValueError, RuntimeError) as exc:
        logger.debug("[bg] reader stopped for %s: %s", handle, exc)


def background_part(cmd: str) -> str | None:
    """The command to run in the background, or None if it ends by itself.

    Background is what the model asked for with a trailing ``&``, or a command
    line that ends in a server. A wrong guess costs nothing: whoever starts it
    waits for a quick end and then has the normal result.
    """
    cmd = (cmd or "").strip()
    if _TRAILING_AMP.search(cmd):
        return _TRAILING_AMP.sub("", cmd).strip() or None
    last = " ".join(_SEPARATORS.split(cmd)[-1].split())
    if last.count('"') % 2 or last.count("'") % 2:  # the separator was inside quotes
        return None
    while (m := _PREFIX.match(last)):
        last = last[m.end():]
    program, _, args = last.partition(" ")
    program = re.split(r"[/\\]", program)[-1].removesuffix(".exe")
    return cmd if _SERVER.fullmatch(f"{program} {args}".strip()) else None


# A start that printed an error is dying, not up: under load its exit can
# come seconds after the last line (Python's traceback, Node's "Error: ...").
_CRASH_LINE = re.compile(r"Traceback \(most recent call last\)|^\s*\w*(?:Error|Exception)\b[^\n]*:", re.M)


def wait_for_start(handle: str, max_s: float = 6.0, quiet_s: float = 1.0) -> int | None:
    """Wait for an early end or the first output. Exit code, None if still running."""
    with _LOCK:
        entry = _REGISTRY.get(handle)
    if entry is None:
        return None
    deadline = time.monotonic() + max_s
    size, changed = 0, time.monotonic()
    while time.monotonic() < deadline:
        code = entry["proc"].poll()
        if code is not None:
            entry["reader"].join(timeout=1.0)
            return code
        with _LOCK:
            buf = entry["buf"]
        if len(buf) != size:
            size, changed = len(buf), time.monotonic()
        elif size and time.monotonic() - changed >= quiet_s and not _CRASH_LINE.search(buf):
            break
        time.sleep(0.05)
    code = entry["proc"].poll()
    if code is not None:
        entry["reader"].join(timeout=1.0)
        return code
    return None


def _running_twin(cmd: str, cwd: str | Path | None) -> dict | None:
    with _LOCK:
        for handle, entry in _REGISTRY.items():
            if (entry["cmd"], entry.get("cwd")) == (cmd, str(cwd or "")) and entry["proc"].poll() is None:
                return {"ok": True, "handle": handle, "pid": entry["proc"].pid, "already_running": True}
    return None


def start_background(cmd: str, cwd: str | Path | None = None) -> dict:
    """Start *cmd*, or return the running process if the same command already
    runs in the same folder: a second server would only fight for the port."""
    cmd = (cmd or "").strip()
    if not cmd:
        return {"ok": False, "error": "start_background requires a non-empty 'cmd'."}
    if twin := _running_twin(cmd, cwd):
        return twin

    import os as _os_bg
    import tools.handlers.exec_tools as _et_bg
    _bg_bash = getattr(_et_bg, "_BASH_BIN", "/bin/sh")
    _win_bash = ""
    _win_ps = False
    if _os_bg.name == "nt":
        _mode_fn = getattr(_et_bg, "_run_bash_shell_mode", None)
        _path_fn = getattr(_et_bg, "_windows_bash_path", None)
        if callable(_mode_fn) and callable(_path_fn):
            _mode_val = _mode_fn()
            if _mode_val == "bash":
                _win_bash = _path_fn() or ""
            elif _mode_val == "powershell":
                _win_ps = True

    _bl_fn = getattr(_et_bg, "_bash_blocklisted", None)
    if callable(_bl_fn):
        _bl_hit = _bl_fn(cmd)
        if _bl_hit:
            return {"ok": False, "error": f"Command blocked: dangerous pattern '{_bl_hit}' detected."}

    _bg_cmd = cmd
    if _win_bash:
        _norm_venv_fn = getattr(_et_bg, "_normalize_win_bash_venv_paths", None)
        _rewrite_drv_fn = getattr(_et_bg, "_rewrite_posix_drive_paths", None)
        _rewrite_tmp_fn = getattr(_et_bg, "_rewrite_win_tmp_paths", None)
        _rewrite_null_fn = getattr(_et_bg, "_rewrite_win_native_dev_null", None)
        _bg_cmd = _norm_venv_fn(cmd) if callable(_norm_venv_fn) else cmd
        if callable(_rewrite_drv_fn):
            _bg_cmd = _rewrite_drv_fn(_bg_cmd)
        if callable(_rewrite_tmp_fn):
            _bg_cmd = _rewrite_tmp_fn(_bg_cmd)
        if callable(_rewrite_null_fn):
            _bg_cmd = _rewrite_null_fn(_bg_cmd)
        if callable(_bl_fn):
            _bl_hit = _bl_fn(_bg_cmd)
            if _bl_hit:
                return {"ok": False, "error": f"Command blocked: dangerous pattern '{_bl_hit}' detected."}

    evicted = None
    _oldest_handle: str = ""
    with _LOCK:
        if len(_REGISTRY) >= _MAX_PROCESSES:
            _exited = [
                h for h, e in _REGISTRY.items()
                if e.get("proc") is None or e["proc"].poll() is not None
            ]
            _oldest_handle = min(_exited or _REGISTRY, key=lambda h: _REGISTRY[h]["started"])
            _oldest_entry = _REGISTRY.pop(_oldest_handle)
        else:
            _oldest_entry = None
    if _oldest_entry:
        _terminate(_oldest_entry)
        _oldest_proc = _oldest_entry.get("proc")
        evicted = {
            "handle": _oldest_handle,
            "pid": (_oldest_proc.pid if _oldest_proc is not None else None),
            "cmd": str(_oldest_entry.get("cmd", ""))[:120],
        }

    try:
        from tools.sandbox import confine_and_start as _confine_and_start, spawn_kwargs as _spawn_kwargs
        # POSIX-SHELL (2026-09-19): shell=True runs under /bin/sh (dash) on
        # Ubuntu where bashisms fail; on Windows match run_bash (Git Bash when
        # available, fallback shell=True otherwise).
        from infra.child_env import tool_env as _tool_env
        try:
            _bg_env = _tool_env(workspace=cwd) if cwd is not None else _tool_env()
        except TypeError:
            _bg_env = _tool_env()
        # Python holds output back when it goes into a pipe.
        _bg_env = {"PYTHONUNBUFFERED": "1", **_bg_env}

        _build_win_cmd: Any = getattr(_et_bg, "_build_win_shell_cmd", None)
        _popen_kw = {
            "shell": False,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": _bg_env,
            **_spawn_kwargs(held=True),
        }
        if cwd is not None:
            _popen_kw["cwd"] = str(cwd)

        if _win_bash and callable(_build_win_cmd):
            _argv: Any = _build_win_cmd(_bg_cmd, mode="bash", win_bash=_win_bash, orig_cmd=cmd)
            proc = subprocess.Popen(_argv, **_popen_kw)
        elif _win_ps and callable(_build_win_cmd):
            _argv_ps: Any = _build_win_cmd(cmd, mode="powershell", orig_cmd=cmd)
            proc = subprocess.Popen(_argv_ps, **_popen_kw)
        else:
            _popen_kw["shell"] = True
            if _os_bg.name != "nt":
                _popen_kw["executable"] = _bg_bash
            proc = subprocess.Popen(cmd, **_popen_kw)
        _job = _confine_and_start(proc)
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}

    handle = uuid.uuid4().hex[:12]
    reader = threading.Thread(target=_reader, args=(handle, proc), daemon=True)
    entry = {"proc": proc, "buf": "", "started": time.time(), "cmd": cmd, "cwd": str(cwd or ""),
             "job": _job, "reader": reader}
    with _LOCK:
        _REGISTRY[handle] = entry
    reader.start()
    logger.info("[BACKGROUND] started %s pid=%d cmd=%s", handle, proc.pid, cmd[:120])
    result = {"ok": True, "handle": handle, "pid": proc.pid}
    if evicted:
        result["evicted"] = evicted
    return result


def background_buffer(handle: str) -> str:
    with _LOCK:
        entry = _REGISTRY.get(handle)
        return entry["buf"] if entry else ""


def is_running(handle: str) -> bool:
    with _LOCK:
        entry = _REGISTRY.get(handle)
    return entry is not None and entry["proc"].poll() is None


def get_background_output(handle: str) -> str:
    with _LOCK:
        entry = _REGISTRY.get(handle)
    if entry is None:
        return f"[background: no process '{handle}' — stopped or never started]"
    proc = entry["proc"]
    running = proc.poll() is None
    if not running and entry.get("reader"):
        entry["reader"].join(timeout=1.0)  # its last lines
    status = "running" if running else f"exited (code {proc.returncode})"
    with _LOCK:
        buf, dropped = entry["buf"], entry.get("dropped", 0)
    cut = f"[the first {dropped} characters are gone, only the newest {_MAX_OUTPUT_CHARS} are kept]\n" if dropped else ""
    return f"[background {handle} {status}]\n{cut}{buf or '(no output yet)'}"


def stop_background(handle: str) -> bool:
    with _LOCK:
        entry = _REGISTRY.pop(handle, None)
    if entry is None:
        return False
    _terminate(entry)
    logger.info("[BACKGROUND] stopped %s", handle)
    return True


def stop_all_background() -> int:
    """Terminate all active background processes on shutdown."""
    with _LOCK:
        entries = list(_REGISTRY.values())
        _REGISTRY.clear()
    stopped = 0
    for entry in entries:
        try:
            _terminate(entry)
            stopped += 1
        except (OSError, RuntimeError, ValueError) as exc:
            logger.debug("[BACKGROUND] error stopping entry: %s", exc)
    if stopped:
        logger.info("[BACKGROUND] stopped %d background process(es)", stopped)
    return stopped


def list_background() -> list[dict]:
    with _LOCK:
        out = []
        for h, e in _REGISTRY.items():
            running = e["proc"].poll() is None
            out.append({"handle": h, "pid": e["proc"].pid, "running": running, "cmd": e["cmd"][:120]})
    return out

