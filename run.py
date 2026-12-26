#!/usr/bin/env python3
"""
run.py  Hivemind Launcher
=========================
Sets PYTHONPATH and sys.path BEFORE uvicorn starts.
os.environ is inherited by multiprocessing.spawn children (sys.path is not).
"""
from __future__ import annotations
import sys
import os
import warnings
import logging
from pathlib import Path
from logging.handlers import RotatingFileHandler
from typing import cast

# ── DEATH FORENSICS (2026-10-14, task 5): the engine died several times
# without any traceback (last: mid-coder-call, log ended on a console ^C).
# This block makes every exit path VISIBLE:
#   - faulthandler dumps threads on native crashes AND on SIGTERM/SIGBREAK
#   - signal handlers log which signal arrived
#   - atexit logs a normal-exit marker
#   - a heartbeat file (logs/engine_heartbeat.json) timestamps liveness
# Diagnosis rule: process gone + NO atexit/signal line = hard TerminateProcess
# from outside; signal line = console event; faulthandler dump = native crash.
_LOG_FMT = "%(asctime)s [%(name)s] %(levelname)s %(message)s"

_LOG_DIR_EARLY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
os.makedirs(_LOG_DIR_EARLY, exist_ok=True)
_DEATH_LOG_PATH = os.path.join(_LOG_DIR_EARLY, "engine_death.log")
_faulthandler_stream = None
try:
    import faulthandler as _fh
    import signal as _signal
    import time as _time_mod
    _T0 = _time_mod.time()
    _faulthandler_stream = open(_DEATH_LOG_PATH, "a", encoding="utf-8")
    _fh.enable(file=_faulthandler_stream)
    # WINDOWS-FIX (2026-10-17, live): faulthandler.register() is POSIX-only.
    # On Windows it raised AttributeError, the except below swallowed it and
    # the WHOLE forensics block (heartbeat, signal handlers, atexit marker)
    # never ran - every start logged "death forensics unavailable". Guard the
    # POSIX-only call instead of losing the feature.
    _sigusr1 = getattr(_signal, "SIGUSR1", None)
    if hasattr(_fh, "register") and _sigusr1 is not None:
        # Linux audit 2026-11-03: register(signum, file=...) - passing the
        # stream as the signum raised TypeError and skipped the whole block.
        # Dynamic access: faulthandler.register is POSIX-only (typeshed only
        # declares it off-win32), the hasattr guard above is authoritative.
        getattr(_fh, "register")(_sigusr1, file=_faulthandler_stream, all_threads=True)

    def _log_death_signal(signum, frame):
        try:
            with open(_DEATH_LOG_PATH, "a", encoding="utf-8") as _f:
                _f.write(f"{_time_mod.strftime('%Y-%m-%d %H:%M:%S')} SIGNAL signum={signum}\n")
        except Exception:
            pass
        # restore default so the process still terminates as expected
        _signal.signal(signum, _signal.SIG_DFL)
        _signal.raise_signal(signum)

    for _sig_name in ("SIGTERM", "SIGBREAK", "SIGABRT", "SIGINT"):
        _sig = getattr(_signal, _sig_name, None)
        if _sig is not None:
            try:
                _signal.signal(_sig, _log_death_signal)
            except (ValueError, OSError):
                pass

    import atexit as _atexit

    @_atexit.register
    def _death_forensics_atexit():
        try:
            with open(_DEATH_LOG_PATH, "a", encoding="utf-8") as _f:
                _f.write(f"{_time_mod.strftime('%Y-%m-%d %H:%M:%S')} ATEXIT normal exit "
                         f"uptime={_time_mod.time() - _T0:.0f}s\n")
        except Exception:
            pass

    _HEARTBEAT_ACTIVE_S = 30.0
    _HEARTBEAT_IDLE_S = 900.0

    def _heartbeat_active_runs() -> int:
        srv = sys.modules.get("server")
        journal = getattr(srv, "_RUN_JOURNAL", None) if srv is not None else None
        if not isinstance(journal, dict):
            return 0
        return sum(
            1 for r in list(journal.values())
            if isinstance(r, dict) and not r.get("done") and not r.get("aborted")
        )

    def _should_write_heartbeat(
        now: float,
        last_write: float | None,
        active_runs: int,
        last_active: int | None,
    ) -> bool:
        if last_write is None or active_runs != last_active:
            return True
        interval = _HEARTBEAT_ACTIVE_S if active_runs > 0 else _HEARTBEAT_IDLE_S
        return (now - last_write) >= interval

    def _heartbeat_loop():
        import json as _json
        import threading as _threading
        import time as _t2

        def _loop():
            last_write = None
            last_active = None
            while True:
                try:
                    now = _t2.monotonic()
                    active = _heartbeat_active_runs()
                    port = os.environ.get("HIVEMIND_BOUND_PORT")
                    if port and _should_write_heartbeat(now, last_write, active, last_active):
                        with open(os.path.join(_LOG_DIR_EARLY, "engine_heartbeat.json"),
                                  "w", encoding="utf-8") as _f:
                            _json.dump({"pid": os.getpid(),
                                        "port": int(port),  # port_check.own_server reads it
                                        "ts": _t2.strftime("%Y-%m-%d %H:%M:%S"),
                                        "uptime_s": round(_t2.time() - _T0),
                                        "active_runs": active}, _f)
                        last_write = now
                        last_active = active
                except Exception:
                    pass
                _t2.sleep(10)

        _t = _threading.Thread(target=_loop, daemon=True, name="engine-heartbeat")
        _t.start()

    _heartbeat_loop()
except Exception as _forensics_err:
    print(f"[WARN] death forensics unavailable: {_forensics_err}")

# CONSOLE-KILL (2026-09-10, Windows): bind the whole process tree (python +
# all spawned llama-server children) to a Job object with kill-on-close.
# Closing the console window then reliably terminates the entire stack
# instead of leaving orphaned llama-servers on the GPU. Linux/uv-managed
# setups use systemd which already reaps children.
# NOTE (2026-10-14 forensics): this job also makes the process die with the
# console on ^C — engine_wmi.log ended on a console ^C mid-request. When
# starting the engine detached (pythonw/WMI), console events cannot reach it.
if sys.platform == "win32":
    _win32job = None
    _win32_api = None
    try:
        import win32api as _win32_api
        import win32job as _win32job
    except ImportError as _pw_exc:
        # PYWIN32-HINT (2026-10-18): two different failures look identical here.
        #   a) the package is not installed at all -> install it with UV (a uv
        #      venv has no pip, so "-m pip install" answers "No module named pip")
        #   b) the package IS installed but its DLLs are not registered ->
        #      pywin32_postinstall fixes that.
        # The hint names both, so nobody is sent to a command that cannot work.
        _pw_have_pkg = False
        try:
            import importlib.util as _ilu
            _pw_have_pkg = _ilu.find_spec("win32api") is not None
        except (ImportError, ValueError):
            _pw_have_pkg = False
        print(f"[WARN] pywin32 not usable ({type(_pw_exc).__name__}: {_pw_exc})")
        print("       console-close will not kill llama-servers; everything else runs.")
        print("       Fix (uv venv - there is no pip inside):")
        print("         uv pip install --python .venv\\Scripts\\python.exe pywin32")
        if _pw_have_pkg:
            print("       The package IS installed - then a file is blocked or the")
            print("       bootstrap did not run. Reinstall it and check the")
            print("       antivirus log:")
            print("         uv pip install --python .venv\\Scripts\\python.exe "
                  "--reinstall pywin32")
        print("       Or simply re-run install.bat (it re-syncs the environment).")
    if _win32job is not None and _win32_api is not None:
        try:
            # typeshed's pywin32 stub declares CreateJobObject -> None, but the
            # real pywin32 returns a handle; cast to int for the *JobObject calls.
            _hjob = cast(int, _win32job.CreateJobObject(None, ""))
            _info = _win32job.QueryInformationJobObject(_hjob, _win32job.JobObjectExtendedLimitInformation)
            _info["BasicLimitInformation"]["LimitFlags"] = _win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            _win32job.SetInformationJobObject(_hjob, _win32job.JobObjectExtendedLimitInformation, _info)
            _win32job.AssignProcessToJobObject(_hjob, _win32_api.GetCurrentProcess())
        except _win32job.error as _job_err:
            # best-effort: startup_cleanup still kills leftovers by port scan
            print(f"[WARN] Job-object console-kill unavailable: {_job_err}")

logging.basicConfig(
    level=logging.INFO,
    format=_LOG_FMT,
)

class _GatewayPollFilter(logging.Filter):
    """LOG-HYGIENE (2026-10-10): the gateway polls the engine every few
    seconds; httpx logged every poll as INFO and reached ~30% of the
    engine log. LLM POST lines stay visible."""
    _QUIET = ("/gateway/heartbeat", "/gateway/poll", "/gateway/status",
              "/run/journal", "/approval/pending", "/settings",
              "/health")  # asked twice a second while a model loads

    def filter(self, record):
        try:
            msg = record.getMessage()
        except Exception:
            return True
        return not any(q in msg for q in self._QUIET)


logging.getLogger("httpx").addFilter(_GatewayPollFilter())
# the uvicorn access log prints every INCOMING request server-side -
# the same poll flood (owner paste, 1-2 lines per poll cycle)
logging.getLogger("uvicorn.access").addFilter(_GatewayPollFilter())

warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", category=PendingDeprecationWarning)
os.environ.setdefault("PYTHONWARNINGS", "ignore::DeprecationWarning")

THIS_DIR = os.path.dirname(os.path.abspath(__file__))

# Growth (10 MB per file, 3 backups). [COMPRESSION]/[PLAN-INJECT]/[PASS-FILES]
_LOG_DIR = os.path.join(THIS_DIR, "logs")
os.makedirs(_LOG_DIR, exist_ok=True)
try:
    _file_handler = RotatingFileHandler(
        os.path.join(_LOG_DIR, "hivemind.log"),
        maxBytes=10 * 1024 * 1024,   # 10 MB
        backupCount=3,               # 3 Backups -> max ~40 MB
        encoding="utf-8",
    )
    _file_handler.setLevel(logging.INFO)            # same as the console
    _file_handler.setFormatter(logging.Formatter(_LOG_FMT))
    logging.getLogger().addHandler(_file_handler)
except Exception as _log_err:
    print(f"[WARN] FileHandler logs/hivemind.log could not be activated: {_log_err}")

if THIS_DIR not in sys.path:
    sys.path.insert(0, THIS_DIR)

existing = os.environ.get("PYTHONPATH", "")
if THIS_DIR not in existing:
    os.environ["PYTHONPATH"] = THIS_DIR + os.pathsep + existing if existing else THIS_DIR

os.chdir(THIS_DIR)

_missing = [f for f in [
    "server.py", "backend/__init__.py", "settings.py",
    "backend/llama_server_manager.py", "backend/llama_config.py", "backend/llama_models.py",
] if not os.path.exists(os.path.join(THIS_DIR, f))]

_hf_dir = os.path.join(THIS_DIR, "hive_functions")
if not os.path.isdir(_hf_dir):
    _missing.append("hive_functions/")
else:
    _required_hf = ["__init__.py", "planner.py", "pipeline.py", "memory.py",
                    "pre_explore/__init__.py", "prompts.py", "soul_engine.py"]
    for f in _required_hf:
        if not os.path.exists(os.path.join(_hf_dir, f)):
            _missing.append(f"hive_functions/{f}")

if _missing:
    print("[ERROR] Missing files:")
    for f in _missing:
        print(f"  {f}")
    # TTY-GUARD (2026-09-19): detached/container starts have no TTY — the
    # input() would die with EOFError and mask the actual error listing.
    if sys.stdin.isatty():
        input("\nPress Enter to exit...")
    sys.exit(1)

import asyncio
import uvicorn

def _warn_decider_missing(root: Path) -> None:
    """routing_decider "on" without gliner2 or the model falls back to the
    keyword rules silently (live: unnoticed for weeks) - say it once here."""
    try:
        import json as _json
        _s = _json.loads((root / "settings.json").read_text(encoding="utf-8"))
        if str(_s.get("routing_decider") or "").strip().lower() != "on":
            return
        from routing.decider import decider_installed
        if decider_installed(str(_s.get("routing_decider_model") or "")):
            return
    except (OSError, ValueError, ImportError):
        return
    _fix = "deploy\\check_optionals.bat" if os.name == "nt" else "./deploy/check_optionals.sh"
    print("[WARN] The routing decider is on, but gliner2 or its model is missing.")
    print(f"       Keyword rules decide instead. To install it, run {_fix}")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    reload_enabled = os.environ.get("HIVEMIND_RELOAD", "0").strip().lower() in {
        "1", "true", "yes", "on"
    }
    bind_host = os.environ.get("HIVEMIND_HOST", "127.0.0.1").strip() or "127.0.0.1"
    # EXTERNAL-BIND GUARD (2026-10-21): non-loopback binds expose the whole
    # API to the network. Flip the security middleware on and warn loudly -
    # remote clients must send HIVEMIND_INTERNAL_TOKEN
    # (x-hivemind-internal-token header), loopback stays unaffected.
    if bind_host.lower() not in ("127.0.0.1", "::1", "localhost"):
        os.environ["HIVEMIND_EXTERNAL_BIND"] = "1"
        try:
            from infra import security as _bind_sec
            _bind_sec.EXTERNAL_BIND["on"] = True
        except ImportError:
            pass  # stripped checkout - the middleware simply never engages
        print("[WARN] HIVEMIND_HOST binds a NON-loopback interface (" + bind_host + ").")
        print("       Remote clients must send HIVEMIND_INTERNAL_TOKEN as the")
        print("       'x-hivemind-internal-token' header - local UI unaffected.")
    else:
        os.environ["HIVEMIND_EXTERNAL_BIND"] = "0"
    # Port: HIVEMIND_PORT > settings.json "server_port" > 8001, the same rule
    # and the same busy-port handling as the start scripts (tools/port_check).
    from tools import port_check as _ports
    _state, base_port, _ = _ports.check(bind_host, Path(THIS_DIR))
    if _state == "hivemind":
        print(f"[INFO] HiveMind is already running on http://localhost:{base_port} - no second start needed.")
        sys.exit(0)
    if _state == "full":
        sys.exit(1)

    # BOUND-PORT (2026-11-05): the automations scheduler fires via loopback
    # /stream and must know the REAL port - the settings value can differ
    # (HIVEMIND_PORT override, busy-port fallback above).
    os.environ["HIVEMIND_BOUND_PORT"] = str(base_port)
    _warn_decider_missing(Path(THIS_DIR))

    uvicorn.run(
        "server:app",
        host=bind_host,
        port=base_port,
        loop="auto",
        reload=reload_enabled,
        reload_dirs=[THIS_DIR] if reload_enabled else None,
    )
