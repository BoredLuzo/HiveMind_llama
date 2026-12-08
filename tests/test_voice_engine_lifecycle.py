# -*- coding: utf-8 -*-
"""Behavior tests for the voice engine process lifecycle (core/tts_engine.py, core/stt_engine.py).

test_tts_start_decay_pin.py already covers the 3-strikes failure budget. This suite
pins the remaining start / stop contracts:

  1. TTS _start(): the START-RACE fast path needs CONFIRMED health; a running but
     not ready sidecar is waited on outside the lock; the TOCTOU re-checks adopt a
     sidecar another caller spawned meanwhile; a sidecar that dies while being
     waited on is cleaned up before a fresh start; an env sidecar URL is probed
     lock-free; an unhealthy fresh start is torn down and counted.
  2. TTS stop(): Windows kills the whole process TREE (taskkill /T), gracefully
     first; POSIX signals the sidecar's own process group only - never the group
     of HiveMind itself; every fallback ends in proc.kill(); idempotent.
  3. STT stop_warm()/preload(): terminate then kill, never raises; a redundant
     whisper-server started while another thread already won the slot is terminated
     again and the winner is kept.

Offline: os / subprocess are fakes - nothing is spawned, killed or signalled.

Run: python tests/test_voice_engine_lifecycle.py
"""
from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import infra.child_env  # noqa: E402,F401  (patched below)
import core.stt_engine as _stt  # noqa: E402
import core.tts_engine as _tts  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

_TMP = Path(tempfile.mkdtemp(prefix="hm_voice_lifecycle_"))
(_TMP / "core").mkdir()
_REAL_OPEN = open
_OPENED: list = []


def _rec_open(*args, **kwargs):
    fh = _REAL_OPEN(*args, **kwargs)
    _OPENED.append(fh)
    return fh


class _Proc:
    """Popen fake: records terminate / kill / wait, optionally raises there."""

    def __init__(self, pid=4242, *, rc=None, wait_error=None, terminate_error=None, kill_error=None):
        self.pid = pid
        self._rc = rc
        self.wait_error = wait_error
        self.terminate_error = terminate_error
        self.kill_error = kill_error
        self.calls: list = []

    def poll(self):
        return self._rc

    def terminate(self):
        self.calls.append("terminate")
        if self.terminate_error is not None:
            raise self.terminate_error
        self._rc = 0

    def kill(self):
        self.calls.append("kill")
        if self.kill_error is not None:
            raise self.kill_error
        self._rc = -9

    def wait(self, timeout=None):
        self.calls.append(("wait", timeout))
        if self.wait_error is not None:
            raise self.wait_error
        return 0

    def named(self):
        return [c for c in self.calls if isinstance(c, str)]


def _subprocess_proxy(*, popen=None, run=None):
    return SimpleNamespace(
        Popen=popen, run=run, DEVNULL=subprocess.DEVNULL,
        SubprocessError=subprocess.SubprocessError,
        TimeoutExpired=subprocess.TimeoutExpired,
        CREATE_NO_WINDOW=0x08000000)


def _tts_env(*, state=None, state_obj=None, os_name=None, popen=None, run=None, healthy=None,
             killpg=None, getpgid=None, getpgrp=None, env_url=None):
    """Patch everything TTS _start()/stop() touch. Returns (exit stack, state dict)."""
    stack = contextlib.ExitStack()
    base = {"proc": None, "port": 0, "voice": "", "started_at": 0.0, "last_used": 0.0,
            "starts": 0, "failures": 0, "log": None, "broken_until": 0.0, "broken_reason": ""}
    base.update(state or {})
    st = state_obj if state_obj is not None else dict(base)
    stack.enter_context(mock.patch.object(_tts, "_state", st))
    env = dict(os.environ)
    env.pop("HIVEMIND_TTS_URL", None)
    if env_url is not None:
        env["HIVEMIND_TTS_URL"] = env_url
    os_px = SimpleNamespace(name=os_name or os.name, environ=env,
                            killpg=killpg, getpgid=getpgid, getpgrp=getpgrp)
    stack.enter_context(mock.patch.object(_tts, "os", os_px))
    stack.enter_context(mock.patch.object(_tts, "subprocess", _subprocess_proxy(popen=popen, run=run)))
    stack.enter_context(mock.patch.object(_tts, "__file__", str(_TMP / "core" / "tts_engine.py")))
    stack.enter_context(mock.patch.object(_tts, "_uvx", lambda: "uvx"))
    stack.enter_context(mock.patch.object(_tts, "_free_port", lambda: 41234))
    stack.enter_context(mock.patch.object(_tts, "_wait_healthy", healthy))
    stack.enter_context(mock.patch.object(_tts, "resolve_voice", lambda settings=None: "anna"))
    stack.enter_context(mock.patch("infra.child_env.scrubbed_env", lambda extra=None: {}))
    stack.enter_context(mock.patch.object(_tts.tts_woof, "stop", mock.Mock()))
    stack.enter_context(mock.patch.object(_tts, "_http_client", None))
    stack.enter_context(mock.patch("builtins.open", side_effect=_rec_open))
    return stack, st


def _tts_error(fn):
    try:
        fn()
        return None
    except _tts.TtsError as exc:
        return exc


# ── 1. TTS _start(): race-free startup ───────────────────────────────────────────────────────
_proc = _Proc(pid=111)
_healthy = mock.Mock(return_value=True)
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "started_at": time.time()}, healthy=_healthy)
with _stk:
    _url = _tts._start({})
check("1a running + confirmed ready returns the base URL from the fast path",
      _url == "http://127.0.0.1:4100" and _st["ready"] is True)
check("1b the pending wait is polled outside the lock with the remaining start budget",
      _healthy.call_count == 1 and _healthy.call_args.args[0] == "http://127.0.0.1:4100"
      and 15.0 <= _healthy.call_args.args[1] <= _tts.START_TIMEOUT_S)
check("1c a healthy pending sidecar is not spawned a second time", _st["starts"] == 0)
check("1d last_used is refreshed by the successful start", _st["last_used"] > 0)

# fast path: confirmed health -> no poll at all
_healthy.reset_mock()
_stk, _st = _tts_env(state={"proc": _Proc(pid=111), "port": 4100, "ready": True,
                            "last_used": 1.0}, healthy=_healthy)
with _stk:
    _url = _tts._start({})
check("1e confirmed-ready sidecar is returned without any health poll",
      _url == "http://127.0.0.1:4100" and _healthy.call_count == 0 and _st["last_used"] > 1.0)

# restarted on another port while we were waiting: adopt the new one (re-check)
_proc = _Proc(pid=112)


def _healthy_restarted(url, budget, require_proc=True):
    _st["port"] = 4200            # somebody restarted the sidecar meanwhile
    return True


_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "started_at": time.time()},
                     healthy=_healthy_restarted)
with _stk:
    _url = _tts._start({})
check("1f a sidecar restarted on another port during the wait is adopted after a re-check",
      _url == "http://127.0.0.1:4200" and _st["ready"] is True and _st["starts"] == 0)


# died while being waited on: torn down, then started fresh
class _HealthyDied:
    def __init__(self, proc):
        self.proc = proc
        self.calls: list = []

    def __call__(self, url, budget, require_proc=True):
        self.calls.append(url)
        if len(self.calls) == 1:
            self.proc._rc = 1      # the old sidecar dies during the wait
            return False
        return True


_proc = _Proc(pid=113)
_hd = _HealthyDied(_proc)
_popen = mock.Mock(return_value=_Proc(pid=114))
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "started_at": time.time()},
                     os_name="nt", popen=_popen, healthy=_hd, run=mock.Mock())
with _stk, mock.patch.object(_tts, "stop") as _stop:
    _url = _tts._start({})
check("1g a sidecar that died while being waited on is torn down before the fresh start",
      _stop.call_count == 1 and _stop.call_args.kwargs == {"force": True})
check("1h the fresh start after the death returns the new port",
      _url == "http://127.0.0.1:41234" and _popen.call_count == 1
      and _hd.calls == ["http://127.0.0.1:4100", "http://127.0.0.1:41234"])

# alive but never healthy: reported, nothing spawned, nothing torn down
_healthy = mock.Mock(return_value=False)
_popen = mock.Mock()
_stk, _st = _tts_env(state={"proc": _Proc(pid=115), "port": 4100, "started_at": time.time()},
                     popen=_popen, healthy=_healthy)
with _stk, mock.patch.object(_tts, "stop") as _stop:
    _err = _tts_error(lambda: _tts._start({}))
check("1i a pending sidecar that never answers /health raises TTS_FAILED",
      isinstance(_err, _tts.TtsError) and _err.code == "TTS_FAILED" and "/health" in str(_err))
check("1j ... without spawning or tearing anything down",
      _popen.call_count == 0 and _stop.call_count == 0 and not _st.get("ready"))


# TOCTOU: another caller spawned the sidecar between the two locked sections
class _SeqState(dict):
    def __init__(self, base, seq):
        super().__init__(base)
        self.seq = list(seq)

    def get(self, key, default=None):
        if key == "proc" and self.seq:
            return self.seq.pop(0)
        return super().get(key, default)


_other = _Proc(pid=116)
_healthy = mock.Mock(return_value=True)
_popen = mock.Mock()
_st = _SeqState({"proc": _other, "port": 4300, "ready": True, "started_at": time.time()}, [None])
_stk, _ = _tts_env(state_obj=_st, popen=_popen, healthy=_healthy)
with _stk:
    _url = _tts._start({})
check("1k TOCTOU: a sidecar spawned meanwhile (already ready) is used, not spawned again",
      _url == "http://127.0.0.1:4300" and _popen.call_count == 0 and _healthy.call_count == 0)

_other = _Proc(pid=117)
_healthy = mock.Mock(return_value=True)
_popen = mock.Mock()
_st = _SeqState({"proc": _other, "port": 4300, "ready": False, "started_at": time.time()}, [None])
_stk, _ = _tts_env(state_obj=_st, popen=_popen, healthy=_healthy)
with _stk:
    _url = _tts._start({})
check("1l TOCTOU: a sidecar spawned meanwhile (not ready yet) is waited on, not spawned again",
      _url == "http://127.0.0.1:4300" and _popen.call_count == 0
      and _healthy.call_count == 1 and _st["ready"] is True)

# env sidecar URL: probed lock-free, never spawned
_healthy = mock.Mock(return_value=True)
_popen = mock.Mock()
_stk, _st = _tts_env(popen=_popen, healthy=_healthy, env_url="http://10.0.0.5:9000/")
with _stk:
    _url = _tts._start({})
check("1m HIVEMIND_TTS_URL: the external sidecar URL is returned as is (trailing slash cut)",
      _url == "http://10.0.0.5:9000" and _popen.call_count == 0)
check("1n ... probed for 20s without requiring our own child process",
      _healthy.call_args.args == ("http://10.0.0.5:9000", 20.0)
      and _healthy.call_args.kwargs == {"require_proc": False})
_stk, _st = _tts_env(healthy=mock.Mock(return_value=False), env_url="http://10.0.0.5:9000")
with _stk:
    _err = _tts_error(lambda: _tts._start({}))
check("1o an external sidecar that does not answer raises TTS_FAILED naming the URL",
      isinstance(_err, _tts.TtsError) and _err.code == "TTS_FAILED" and "10.0.0.5:9000" in str(_err))

# fresh start that never becomes healthy: counted, torn down, log closed
_popen = mock.Mock(return_value=_Proc(pid=118))
_run = mock.Mock(return_value=SimpleNamespace(returncode=0))
_stk, _st = _tts_env(os_name="nt", popen=_popen, healthy=mock.Mock(return_value=False), run=_run)
with _stk:
    _err = _tts_error(lambda: _tts._start({}))
    _log_handle = _OPENED[-1]
check("2a an unhealthy fresh start raises TTS_FAILED", isinstance(_err, _tts.TtsError)
      and _err.code == "TTS_FAILED" and "did not answer /health" in str(_err))
check("2b the failure is counted with a timestamp", _st["failures"] == 1 and _st["failures_at"] > 0)
check("2c the dead start is torn down (process tree killed, state cleared)",
      _st["proc"] is None and _st["port"] == 0 and _st["ready"] is False
      and _run.call_count == 1
      and _run.call_args.args[0][:4] == ["taskkill", "/F", "/T", "/PID"]
      and _run.call_args.args[0][4] == "118")
check("2d the sidecar log handle is closed by the teardown", _log_handle.closed is True)

# healthy fresh start: counters and spawn arguments
for _os_name in ("nt", "posix"):
    _popen = mock.Mock(return_value=_Proc(pid=119))
    _stk, _st = _tts_env(os_name=_os_name, popen=_popen, healthy=mock.Mock(return_value=True),
                         state={"failures": 2, "failures_at": time.time()})
    with _stk:
        _url = _tts._start({})
        _log_handle = _st["log"]
    _kw = _popen.call_args.kwargs
    _cmd = _popen.call_args.args[0]
    _tail = _cmd[_cmd.index("pocket-tts"):]
    check(f"2e({_os_name}) healthy fresh start returns the URL and clears the failure budget",
          _url == "http://127.0.0.1:41234" and _st["failures"] == 0 and _st["ready"] is True
          and _st["starts"] == 1)
    check(f"2f({_os_name}) the sidecar is started on loopback with the resolved voice",
          _tail == ["pocket-tts", "serve", "--host", "127.0.0.1", "--port", "41234",
                    "--default-voice", "anna"] and _cmd[:2] == ["uvx", "--python", "3.12"][:2])
    check(f"2g({_os_name}) the sidecar is detached from our console / session",
          (_kw.get("creationflags") == 0x08000000 and "start_new_session" not in _kw)
          if _os_name == "nt" else
          (_kw.get("start_new_session") is True and "creationflags" not in _kw))
    check(f"2h({_os_name}) stdio is wired to the log file, stdin is closed, env is scrubbed",
          _kw.get("stdout") is _log_handle and _kw.get("stderr") is _log_handle
          and _kw.get("stdin") == subprocess.DEVNULL and _kw.get("env") == {})
    _log_handle.close()

# Popen failure: reported, log handle closed, nothing stored
_popen = mock.Mock(side_effect=OSError("uvx blocked"))
_stk, _st = _tts_env(os_name="nt", popen=_popen, healthy=mock.Mock(return_value=True))
with _stk:
    _err = _tts_error(lambda: _tts._start({}))
    _log_handle = _OPENED[-1]
check("2i a failing spawn raises TTS_FAILED naming the cause",
      isinstance(_err, _tts.TtsError) and "could not start uvx" in str(_err) and "uvx blocked" in str(_err))
check("2j a failing spawn leaves no process behind and closes the log handle",
      _st["proc"] is None and _st["log"] is None and _log_handle.closed is True)


# ── 2. TTS stop(): process tree kill ──────────────────────────────────────────────────────────
_SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)      # Windows has no SIGKILL
_TASKKILL = ["taskkill", "/F", "/T", "/PID", "4242"]
_RUN_KW = {"capture_output": True, "timeout": 5, "creationflags": 0x08000000}

# Windows, force: the whole tree, no graceful terminate first
_run = mock.Mock(return_value=SimpleNamespace(returncode=0))
_proc = _Proc(pid=4242)
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="nt", run=_run)
with _stk:
    _tts.stop(force=True)
check("3a Windows force: taskkill /F /T on the sidecar pid kills the process TREE",
      _run.call_count == 1 and _run.call_args.args[0] == _TASKKILL
      and _run.call_args.kwargs == _RUN_KW)
check("3b Windows force: no graceful terminate of the parent alone", _proc.named() == [])

# Windows, graceful: terminate, wait, escalate to taskkill only on timeout
_run = mock.Mock(return_value=SimpleNamespace(returncode=0))
_proc = _Proc(pid=4242)
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="nt", run=_run)
with _stk:
    _tts.stop()
check("3c Windows graceful: terminate + wait(10), no taskkill",
      _proc.calls == ["terminate", ("wait", 10)] and _run.call_count == 0)

_run = mock.Mock(return_value=SimpleNamespace(returncode=0))
_proc = _Proc(pid=4242, wait_error=subprocess.TimeoutExpired("sidecar", 10))
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="nt", run=_run)
with _stk:
    _tts.stop()
check("3d Windows graceful: a terminate that hangs escalates to taskkill /T",
      _proc.named() == ["terminate"] and _run.call_count == 1 and _run.call_args.args[0] == _TASKKILL)

_run = mock.Mock(side_effect=OSError("taskkill missing"))
_proc = _Proc(pid=4242, wait_error=subprocess.TimeoutExpired("sidecar", 10))
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="nt", run=_run)
with _stk:
    _tts.stop()
check("3e Windows: taskkill failing (twice) never raises from stop()",
      _run.call_count == 2 and _proc.named() == ["terminate"])

_proc = _Proc(pid=None)
_run = mock.Mock()
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="nt", run=_run)
with _stk:
    _tts.stop(force=True)
# without a pid taskkill is impossible: stop() falls through to the plain Popen handle
_proc = _Proc(pid=None)
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="nt", run=_run)
with _stk:
    _tts.stop()
check("3f Windows: a process without a pid skips taskkill and uses terminate() / kill() on the handle",
      _proc.named() == ["terminate"] and _run.call_count == 0)

# POSIX: the sidecar's own process group is signalled - never ours
_killpg = mock.Mock()
_proc = _Proc(pid=4242)
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="posix",
                     killpg=_killpg, getpgid=lambda pid: 5555, getpgrp=lambda: 999)
with _stk:
    _tts.stop(force=True)
check("4a POSIX force: SIGKILL to the sidecar's process group, then wait",
      _killpg.call_args == mock.call(5555, _SIGKILL)
      and _proc.calls == [("wait", 10)])

_killpg = mock.Mock()
_proc = _Proc(pid=4242)
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="posix",
                     killpg=_killpg, getpgid=lambda pid: 5555, getpgrp=lambda: 999)
with _stk:
    _tts.stop()
check("4b POSIX graceful: SIGTERM to the sidecar's process group",
      _killpg.call_args == mock.call(5555, signal.SIGTERM) and _proc.named() == [])

# the sidecar lives in OUR process group -> killpg would kill HiveMind: use proc.terminate/kill
_killpg = mock.Mock()
_proc = _Proc(pid=4242)
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="posix",
                     killpg=_killpg, getpgid=lambda pid: 999, getpgrp=lambda: 999)
with _stk:
    _tts.stop()
check("4c POSIX: a sidecar in HiveMind's own process group is NOT signalled via killpg",
      _killpg.call_count == 0 and _proc.named() == ["terminate"])

_killpg = mock.Mock()
_proc = _Proc(pid=4242)
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="posix",
                     killpg=_killpg, getpgid=lambda pid: 999, getpgrp=lambda: 999)
with _stk:
    _tts.stop(force=True)
check("4d POSIX force without a separate group: proc.kill()", _killpg.call_count == 0
      and _proc.named() == ["kill"])

_killpg = mock.Mock()
_proc = _Proc(pid=4242)
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="posix",
                     killpg=None, getpgid=lambda pid: 5555, getpgrp=lambda: 999)
with _stk:
    _tts.stop()
check("4e POSIX without os.killpg (exotic platform): proc.terminate()",
      _proc.named() == ["terminate", ("wait", 10)] or _proc.named() == ["terminate"])

_proc = _Proc(pid=4242)
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="posix",
                     killpg=mock.Mock(), getpgid=mock.Mock(side_effect=OSError("no such process")),
                     getpgrp=lambda: 999)
with _stk:
    _tts.stop(force=True)
check("4f POSIX: getpgid failing falls back to proc.kill()",
      _proc.named() == ["kill"] and _proc.calls[-1] == ("wait", 10))


def _raise_wait_error(*a, **k):
    raise subprocess.TimeoutExpired("sidecar", 10)


_proc = _Proc(pid=4242, wait_error=subprocess.TimeoutExpired("sidecar", 10))
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="posix",
                     killpg=mock.Mock(), getpgid=lambda pid: 999, getpgrp=lambda: 999)
with _stk:
    _tts.stop()
check("4g POSIX: a hanging wait ends in proc.kill()",
      _proc.named() == ["terminate", "kill", ("wait", 10)] or _proc.named() == ["terminate", "kill"])

_proc = _Proc(pid=4242, wait_error=subprocess.TimeoutExpired("sidecar", 10),
              kill_error=OSError("already gone"))
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="posix",
                     killpg=None, getpgid=lambda pid: 999, getpgrp=lambda: 999)
with _stk:
    _tts.stop()
check("4h POSIX: a kill() that fails as well never raises", True)

# idempotent + bookkeeping
_proc = _Proc(pid=4242)
_stk, _st = _tts_env(state={"proc": _proc, "port": 4100, "ready": True}, os_name="nt",
                     run=mock.Mock())
with _stk:
    _tts.stop()
    _tts.stop(force=True)
    _tts.stop()
    _woof_stop = _tts.tts_woof.stop
check("5a stop() is idempotent (the process is touched once; later calls are no-ops)",
      _proc.named() == ["terminate"] and _st["proc"] is None and _st["port"] == 0
      and _st["ready"] is False and _st["voice"] == "")

_client = SimpleNamespace(close=mock.Mock())
_log = SimpleNamespace(close=mock.Mock())
_run = mock.Mock()
_stk, _st = _tts_env(state={"port": 4100, "ready": True}, os_name="nt", run=_run)
with _stk:
    _tts._http_client = _client
    _st["log"] = _log
    _tts.stop()
check("5b without a sidecar: HTTP client and log handle are still released, nothing is killed",
      _client.close.call_count == 1 and _log.close.call_count == 1
      and _st["log"] is None and _run.call_count == 0)
check("5c the warm CPU model (tts_woof) is unloaded on every stop()",
      _woof_stop.call_count == 3)


# ── 3. STT warm whisper-server: stop_warm() / preload() ──────────────────────────────────────
def _stt_env(*, popen=None, port_fn=None, atexit_registered=True):
    stack = contextlib.ExitStack()
    warm = {"proc": None, "port": 0, "model": "", "log": None}
    stack.enter_context(mock.patch.object(_stt, "_WARM", warm))
    stack.enter_context(mock.patch.object(_stt, "_WARM_ATEXIT_REGISTERED", atexit_registered))
    stack.enter_context(mock.patch.object(_stt, "__file__", str(_TMP / "core" / "stt_engine.py")))
    stack.enter_context(mock.patch.object(_stt, "binary_path", lambda engine, root=None: _TMP / "whisper-server.exe"))
    stack.enter_context(mock.patch.object(_stt, "model_path", lambda key, root=None: _TMP / "ggml-base.bin"))
    stack.enter_context(mock.patch.object(_stt, "_free_port", port_fn or (lambda: 45555)))
    stack.enter_context(mock.patch.object(_stt, "_stt_subprocess_env", lambda exe: {"PATH": "x"}))
    stack.enter_context(mock.patch.object(_stt, "resolve_threads", lambda settings=None: 2))
    stack.enter_context(mock.patch.object(_stt, "resolve_language", lambda settings=None: "en"))
    stack.enter_context(mock.patch.object(_stt, "subprocess", _subprocess_proxy(popen=popen)))
    stack.enter_context(mock.patch("builtins.open", side_effect=_rec_open))
    return stack, warm


_log = SimpleNamespace(close=mock.Mock())
_proc = _Proc(pid=5100)
_stk, _warm = _stt_env()
with _stk:
    _warm.update({"proc": _proc, "port": 45555, "model": "base", "log": _log})
    _stt.stop_warm()
check("6a stop_warm: terminate + wait(10), state cleared, log closed",
      _proc.calls == ["terminate", ("wait", 10)] and _warm == {"proc": None, "port": 0, "model": "", "log": None}
      and _log.close.call_count == 1)

_log = SimpleNamespace(close=mock.Mock())
_proc = _Proc(pid=5100, terminate_error=OSError("refused"))
_stk, _warm = _stt_env()
with _stk:
    _warm.update({"proc": _proc, "port": 45555, "model": "base", "log": _log})
    _stt.stop_warm()
check("6b stop_warm: a failing terminate escalates to kill + wait(3)",
      _proc.named() == ["terminate", "kill"] and _proc.calls[-1] == ("wait", 3))

_proc = _Proc(pid=5100, terminate_error=OSError("refused"), kill_error=OSError("gone"))
_stk, _warm = _stt_env()
with _stk:
    _warm.update({"proc": _proc, "port": 45555, "model": "base", "log": SimpleNamespace(close=mock.Mock(side_effect=OSError("ebadf")))})
    _stt.stop_warm()
check("6c stop_warm never raises (kill and log.close failing as well)", _warm["proc"] is None)

_stk, _warm = _stt_env()
with _stk:
    _stt.stop_warm()
    _warm.update({"proc": _Proc(pid=1), "port": 1, "model": "base"})
    _active_alive = _stt.warm_is_active("base")
    _active_other = _stt.warm_is_active("tiny")
    _active_any = _stt.warm_is_active("")
    _warm["proc"]._rc = 0
    _active_dead = _stt.warm_is_active("base")
check("6d stop_warm without a warm server is a no-op", _warm["port"] == 1)
check("6e warm_is_active: alive + same model / any model key -> True, other model or dead -> False",
      _active_alive is True and _active_any is True and _active_other is False and _active_dead is False)

# preload: the normal path
_popen = mock.Mock(return_value=_Proc(pid=5200))
_stk, _warm = _stt_env(popen=_popen, atexit_registered=False)
with _stk:
    _ok = _stt.preload({"stt_model": "base"}, model_key="base")
    _log_handle = _warm["log"]
    _cmd = _popen.call_args.args[0]
    _kw = _popen.call_args.kwargs
    _active_after = _stt.warm_is_active("base")
    _atexit_flag = _stt._WARM_ATEXIT_REGISTERED
check("7a preload starts whisper-server with the model on a loopback port",
      _ok is True and _warm["port"] == 45555 and _warm["model"] == "base"
      and _cmd[1:3] == ["-m", str(_TMP / "ggml-base.bin")]
      and _cmd[-8:] == ["--host", "127.0.0.1", "--port", "45555", "-t", "2",
                        "--language", "en"])
check("7b preload keeps the process and the log and registers the atexit stop once",
      _warm["proc"].pid == 5200 and _warm["log"] is _log_handle
      and _atexit_flag is True and _active_after is True)
check("7c preload wires stdio to the log and passes the scrubbed env",
      _kw.get("stdout") is _log_handle and _kw.get("stderr") is _log_handle
      and _kw.get("stdin") == subprocess.DEVNULL and _kw.get("env") == {"PATH": "x"})
_log_handle.close()

# preload while the same model is already active: no second process
_popen = mock.Mock()
_stk, _warm = _stt_env(popen=_popen)
with _stk:
    _warm.update({"proc": _Proc(pid=5300), "port": 45556, "model": "base"})
    _ok = _stt.preload({}, model_key="base")
check("7d preload for the already active model spawns nothing", _ok is True and _popen.call_count == 0)

# preload for another model: the old warm server is stopped first
_popen = mock.Mock(return_value=_Proc(pid=5301))
_old = _Proc(pid=5300)
_stk, _warm = _stt_env(popen=_popen)
with _stk:
    _warm.update({"proc": _old, "port": 45556, "model": "base"})
    _ok = _stt.preload({}, model_key="tiny")
    _warm["log"].close()
check("7e preload for another model stops the running warm server and replaces it",
      _ok is True and _old.named() == ["terminate"] and _warm["model"] == "tiny"
      and _warm["proc"].pid == 5301)

# not available / missing binaries / spawn failure
_popen = mock.Mock()
_stk, _warm = _stt_env(popen=_popen)
with _stk:
    _ok = _stt.preload({}, model_key="parakeet-q4k")
check("7f preload is unavailable for non-whisper (CLI) models", _ok is False and _popen.call_count == 0)

_stk, _warm = _stt_env(popen=_popen)
with _stk, mock.patch.object(_stt, "binary_path", lambda engine, root=None: None):
    _ok = _stt.preload({}, model_key="base")
check("7g preload without the whisper-server binary gives up before spawning",
      _ok is False and _popen.call_count == 0)

_popen = mock.Mock(side_effect=OSError("binary blocked"))
_stk, _warm = _stt_env(popen=_popen)
with _stk:
    _ok = _stt.preload({}, model_key="base")
    _log_handle = _OPENED[-1]
check("7h a failing preload spawn reports False, closes the log and stores nothing",
      _ok is False and _log_handle.closed is True and _warm["proc"] is None)

# REDUNDANT-PROC GUARD: another thread won the slot while this one was spawning
_winner = _Proc(pid=5400)
_redundant = _Proc(pid=5401)


def _port_hook():
    # runs after stop_warm() and before the state lock: the concurrent preload wins here
    _warm.update({"proc": _winner, "port": 45999, "model": "base", "log": None})
    return 45555


_popen = mock.Mock(return_value=_redundant)
_stk, _warm = _stt_env(popen=_popen, port_fn=_port_hook)
with _stk:
    _ok = _stt.preload({}, model_key="base")
    _redundant_log = _OPENED[-1]
check("8a redundant whisper-server: the late spawn is terminated again",
      _ok is True and _redundant.named() == ["terminate"] and _redundant.calls[-1] == ("wait", 3))
check("8b redundant whisper-server: the winner keeps the slot untouched",
      _warm["proc"] is _winner and _warm["port"] == 45999 and _winner.calls == [])
check("8c redundant whisper-server: the log of the late spawn is closed",
      _redundant_log.closed is True and _warm["log"] is None)

_redundant = _Proc(pid=5402, terminate_error=OSError("refused"))


def _port_hook2():
    _warm.update({"proc": _winner, "port": 45999, "model": "base", "log": None})
    return 45555


_popen = mock.Mock(return_value=_redundant)
_stk, _warm = _stt_env(popen=_popen, port_fn=_port_hook2)
with _stk:
    _ok = _stt.preload({}, model_key="base")
    _OPENED[-1].close()
check("8d redundant whisper-server: a failing terminate escalates to kill()",
      _ok is True and _redundant.named() == ["terminate", "kill"] and _warm["proc"] is _winner)


# ── cleanup ───────────────────────────────────────────────────────────────────────────────────
for _fh in _OPENED:
    if not _fh.closed:
        _fh.close()
shutil.rmtree(_TMP, ignore_errors=True)

sys.exit(h.finish("voice_engine_lifecycle"))
