"""Gateway entrypoint — config, token, state, pairing, poll loop.

WP1 scope: the bot runs, pairs the owner, and answers whitelisted
commands that do not touch HiveMind. HiveMind calls (/new, /stop, runs)
arrive with WP2 — non-pair commands answer honestly as "not in this
build".

Hard rules implemented here:
  - token ONLY from env (HIVEMIND_TG_TOKEN) or Windows Credential Manager;
    never from a file, never logged (redaction filter on every handler)
  - backlog drop at startup (offset to the newest update)
  - updates older than update_max_age_s are dropped
  - dedupe by update_id; offset persisted BEFORE an update is processed
    (at-most-once)
  - unknown users: silently dropped, rate-limited log
  - kill switch: gateway.disabled file or HIVEMIND_GATEWAY_DISABLED env
  - exactly one gateway process per token (lock file with liveness check)
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import logging
import os
import re
import sys
import time
from collections import defaultdict, deque
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from httpx import HTTPError

from . import auth as gw_auth
from . import commands as gw_commands
from . import render as gw_render
from . import send as gw_send
from . import state as gw_state
from .bridge import RunBridge
from .bridge_followup import CONTINUE_PROMPT
from .config import GatewayConfig, load_gateway_config, resolve_config_path
from .hive_client import HiveClient, HiveUnreachable
from .redaction import attach_redaction_to_root
from .state import GatewayState, kill_switch_active
from .telegram_api import TelegramApi, TelegramApiError

log = logging.getLogger("hivemind_gateway")

TOKEN_ENV_VAR = "HIVEMIND_TG_TOKEN"


STOP_WAIT_S = 10.0
ALBUM_WAIT_S = 1.0  # without another photo for so long, an album is complete
MAX_IMAGES = 8  # what the engine takes in one run


class StartupError(RuntimeError):
    """Fatal, human-readable startup condition (fail fast)."""


# -- token ----------------------------------------------------------------


def resolve_token() -> str:
    """Environment first, then Windows Credential Manager (keyring).
    Never accepts a token from a file."""
    tok = os.environ.get(TOKEN_ENV_VAR, "").strip()
    if tok:
        return tok
    try:
        # Optional Windows dependency. Imported through importlib so the
        # Linux CI type check does not report a missing module that the
        # platform marker deliberately does not install.
        from importlib import import_module as _import_module
        _keyring = _import_module("keyring")
        _keyring_errors = _import_module("keyring.errors")
        try:
            tok = (_keyring.get_password(
                "hivemind_gateway", "bot_token") or "").strip()
        except _keyring_errors.NoKeyringError:
            # Linux audit 2026-11-03: headless Linux has no keyring backend;
            # this raised NoKeyringError (not ImportError) and killed startup.
            tok = ""
    except ImportError:
        tok = ""
    if tok:
        return tok
    raise StartupError(
        "no bot token is stored yet. Run the one-time setup in the HiveMind "
        "folder: start_gateway.bat setup (Windows) or ./start_gateway.sh setup "
        f"(Linux). On a server you can set {TOKEN_ENV_VAR} instead.")


# -- single instance ------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    """Liveness probe. Two Windows traps handled here:
    - os.kill(pid, 0) KILLS the target on Windows (TerminateProcess) —
      never use it.
    - OpenProcess SUCCEEDS for a TERMINATED process as long as anyone
      (e.g. the parent shell) still holds its handle — tasklist shows
      nothing, yet the lock check would refuse forever (realrun bug #5).
      GetExitCodeProcess must confirm STILL_ACTIVE (259)."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False,
                                 pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(handle,
                                          ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _process_birth(pid: int) -> int | None:
    """Creation timestamp of the process (Windows FILETIME, 100 ns since
    1601 / posix boot-time ticks), or None if it cannot be read.

    Why: PIDs are recycled. A lock that only stores the pid claims the
    gateway is 'still running' when the pid now belongs to some random
    other process — the second gateway then refuses to start forever
    (realrun bug #3, 2026-10-05). Comparing the birth stamp makes
    pid-reuse detectable."""
    if pid <= 0:
        return None
    if sys.platform == "win32":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False,
                                 pid)
        if not handle:
            return None
        try:
            created, exited, kernel, user = (ctypes.c_ulonglong(),
                                             ctypes.c_ulonglong(),
                                             ctypes.c_ulonglong(),
                                             ctypes.c_ulonglong())
            if not k32.GetProcessTimes(handle,
                                       ctypes.byref(created),
                                       ctypes.byref(exited),
                                       ctypes.byref(kernel),
                                       ctypes.byref(user)):
                return None
            return created.value
        finally:
            k32.CloseHandle(handle)
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        # field 22 (1-based) = starttime, sits after the ')' of the comm
        return int(stat.rsplit(")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def _lock_holder_is_live(record: dict) -> bool:
    """True only when the recorded pid is alive AND was born before the
    lock was written — i.e. it is really the process that took the lock,
    not a recycled pid."""
    pid = record.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return False
    if not _pid_alive(pid):
        return False
    birth = _process_birth(pid)
    if birth is None:
        # cannot verify identity; refuse to steal a live pid's lock
        return True
    stored = record.get("birth")
    if not isinstance(stored, int):
        return True  # unknown identity — conservative, keep refusing
    return stored == birth


def _retire_stale_lock(p: Path) -> None:
    """Move a dead holder's lock out of the way before creating a fresh one.

    On Windows, unlinking a file that another handle still holds can leave it
    in ``STATUS_DELETE_PENDING`` and block an immediate ``O_CREAT|O_EXCL``.
    Rename it aside first on Windows, then remove best-effort.
    """
    if os.name == "nt":
        _stale = p.with_name(
            f"{p.name}.stale-{os.getpid()}-{time.time_ns()}")
        try:
            p.rename(_stale)
        except FileNotFoundError:
            return
        except OSError as rexc:
            raise StartupError(
                f"stale gateway lock could not be replaced: {p} "
                f"(move aside: {rexc}). No gateway is running; "
                f"delete the file manually or close the program holding it."
            ) from None
        try:
            _stale.unlink()
        except OSError as cexc:
            log.debug("[LOCK] retired stale lock left at %s: %s",
                      _stale, cexc)
        return
    try:
        p.unlink()
        return
    except FileNotFoundError:
        return
    except OSError as exc:
        _stale = p.with_name(
            f"{p.name}.stale-{os.getpid()}-{time.time_ns()}")
        try:
            p.rename(_stale)
        except FileNotFoundError:
            return
        except OSError as rexc:
            raise StartupError(
                f"stale gateway lock could not be replaced: {p} "
                f"(delete: {exc}; move aside: {rexc}). No gateway is running; "
                f"delete the file manually or close the program holding it."
            ) from None
        try:
            _stale.unlink()
        except OSError as cexc:
            log.debug("[LOCK] retired stale lock left at %s: %s",
                      _stale, cexc)


def _set_file_lock(fd: int, on: bool) -> None:
    """Exclusive OS lock on an open file; OSError when another process has it."""
    if sys.platform == "win32":
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_NBLCK if on else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB if on else fcntl.LOCK_UN)


@contextmanager
def _lock_guard(p: Path) -> Iterator[None]:
    """Only one process at a time checks, replaces or removes the instance
    lock. Without it two starts could both see a stale lock, and the second
    one threw away the lock the first had just taken. The OS frees the guard
    when its process ends; the empty file stays."""
    guard = p.with_name(p.name + ".guard")
    try:
        fd = os.open(guard, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise StartupError(f"gateway lock guard cannot be opened ({guard}: {exc})") from None
    try:
        deadline = time.monotonic() + 3.0
        while True:
            try:
                _set_file_lock(fd, True)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise StartupError("another gateway start or stop is running right now - "
                                       "retry in a few seconds") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            _set_file_lock(fd, False)
    finally:
        os.close(fd)


def _read_lock_record_waiting(p: Path) -> dict:
    """Read lock JSON, waiting briefly while it is being written or in use.
    {} means there is no usable record; a file that stays unreadable is an
    error, since a live gateway may hold it."""
    import json
    denied: OSError | None = None
    for _attempt in range(5):
        try:
            denied = None
            rec = json.loads(p.read_text(encoding="utf-8"))
            return rec if isinstance(rec, dict) else {}
        except FileNotFoundError:
            return {}
        except OSError as exc:
            denied = exc
        except ValueError:  # empty or half written
            try:
                if time.time() - p.stat().st_mtime >= 1.0:
                    return {}
            except OSError:
                return {}
        time.sleep(0.05)
    if denied is not None:
        raise StartupError(f"gateway lock file cannot be read ({p}: {denied}). Retry in a few seconds.")
    return {}


def _remove_lock_best_effort(p: Path) -> bool:
    """Remove or retire a lock file and report whether the lock path is clear."""
    try:
        _retire_stale_lock(p)
        return not p.exists()
    except (OSError, StartupError) as exc:
        log.warning("[LOCK] could not remove %s: %s", p, exc)
        return not p.exists()


def _cleanup_retired_locks(p: Path) -> None:
    """Remove ``gateway.lock.stale-*`` files from earlier fallbacks."""
    try:
        retired = list(p.parent.glob(p.name + ".stale-*"))
    except OSError as exc:
        log.debug("[LOCK] retired-lock scan skipped: %s", exc)
        return
    for old in retired:
        try:
            old.unlink()
        except OSError as exc:
            log.debug("[LOCK] retired lock left at %s: %s", old, exc)


def acquire_instance_lock() -> None:
    """One gateway process per bot token. A stale lock (dead pid, or a
    recycled pid belonging to someone else) is replaced, a live one is
    fatal."""
    p = gw_state.lock_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with _lock_guard(p):
        _take_instance_lock(p)


def _take_instance_lock(p: Path) -> None:
    import json
    if p.exists():
        record = _read_lock_record_waiting(p)
        if not record:
            try:
                if p.exists() and p.stat().st_size == 0 and (time.time() - p.stat().st_mtime) < 1.0:
                    raise StartupError(
                        "another gateway start is initializing the lock right now - "
                        "retry in a few seconds") from None
            except OSError:
                pass
        if _lock_holder_is_live(record):
            raise StartupError(
                f"another gateway instance seems to run (pid "
                f"{record.get('pid')}, started from "
                f"{record.get('cwd') or 'unknown folder'}).\n"
                f"  Stop it:  start_gateway.bat stop\n"
                f"  (or the HiveMind UI: Telegram Gateway card -> "
                f"Process -> Stop)\n"
                f"  Lock: {p}")
        log.info("[LOCK] stale gateway lock replaced (pid %s)",
                 record.get("pid"))
        _retire_stale_lock(p)
    birth = _process_birth(os.getpid())
    payload = json.dumps({"pid": os.getpid(), "birth": birth,
                          "cwd": os.getcwd()})
    for _try in range(2):
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            break
        except PermissionError as exc:
            if _try == 0:
                time.sleep(0.05)
                continue
            raise StartupError(
                f"gateway lock file is temporarily inaccessible ({p}: {exc}). "
                f"Retry in a few seconds.") from None
        except FileExistsError:
            _other = _read_lock_record_waiting(p)
            if _lock_holder_is_live(_other):
                raise StartupError(
                    f"another gateway instance is starting (pid "
                    f"{_other.get('pid')}). Wait a few seconds and retry; if it "
                    f"is stuck, stop it first.") from None
            raise StartupError(
                "another gateway start is taking the lock at the same time - "
                "retry in a few seconds") from None
    _cleanup_retired_locks(p)


def stop_instance(killer=None) -> str:
    """CLI 'stop': stop the recorded instance and clear the lock. The
    birth-stamp check makes sure a recycled pid is never killed (same
    guard as acquire_instance_lock). `killer` is injectable for tests."""
    if killer is None:
        def _killer(pid: int) -> None:
            if os.name == "nt":
                import subprocess as _sp
                _sp.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                        capture_output=True)
            else:
                # X3 (audit r2): taskkill is Windows-only - Linux stop died
                # with FileNotFoundError and left the lock behind.
                import signal as _sig
                try:
                    os.kill(pid, _sig.SIGTERM)
                except OSError:
                    pass
        killer = _killer
    p = gw_state.lock_path()
    if not p.exists():
        return ("No gateway lock found — no instance is recorded as "
                "running. Nothing to stop.")
    try:
        with _lock_guard(p):
            return _stop_recorded_instance(p, killer)
    except StartupError as exc:
        return f"Not stopped: {exc}"


def _stop_recorded_instance(p: Path, killer) -> str:
    rec = _read_lock_record_waiting(p)
    if not rec:
        if _remove_lock_best_effort(p):
            return "Lock file was unreadable — removed. You can start now."
        return f"Lock file was unreadable — could not remove {p}. Remove it manually."
    pid = rec.get("pid")
    if not isinstance(pid, int) or pid <= 0 or not _pid_alive(pid):
        if _remove_lock_best_effort(p):
            return (f"Stale lock (pid {pid} is gone) — removed. "
                    "You can start now.")
        return f"Stale lock (pid {pid} is gone) — could not remove {p}. Remove it manually."
    real = _process_birth(pid)
    stored = rec.get("birth")
    if stored is not None and real is not None and real != stored:
        if _remove_lock_best_effort(p):
            return (f"Stale lock (pid {pid} was recycled by another "
                    "process) — removed. You can start now.")
        return f"Stale lock (pid {pid} was recycled) — could not remove {p}. Remove it manually."
    killer(pid)
    # Two instances on one bot token lose messages: the lock goes only after
    # the process has.
    deadline = time.monotonic() + STOP_WAIT_S
    while _lock_holder_is_live(rec):
        if time.monotonic() > deadline:
            return (f"Gateway instance (pid {pid}) was told to stop but is still running after "
                    f"{STOP_WAIT_S:.0f} s. Wait a moment and run stop again.")
        time.sleep(0.1)
    if _remove_lock_best_effort(p):
        return (f"Gateway instance stopped (pid {pid}, from "
                f"{rec.get('cwd') or 'unknown folder'}).")
    return (f"Gateway instance stopped (pid {pid}, from "
            f"{rec.get('cwd') or 'unknown folder'}) — WARNING: could not remove lock {p}.")


# -- rate limiting --------------------------------------------------------


class RateLimiter:
    def __init__(self, per_min: int):
        self._per_min = per_min
        self._hits: dict[str, deque] = defaultdict(lambda: deque())

    def allow(self, key: str, now: float | None = None) -> bool:
        now = now if now is not None else time.time()
        q = self._hits[key]
        while q and now - q[0] > 60.0:
            q.popleft()
        if len(q) >= self._per_min:
            return False
        q.append(now)
        return True

    def should_log_drop(self, key: str, min_gap_s: float = 30.0) -> bool:
        """Rate-limited logging for dropped strangers: at most one line
        per key per min_gap_s."""
        now = time.time()
        key = "log:" + key
        q = self._hits[key]
        if q and now - q[-1] < min_gap_s:
            return False
        q.append(now)
        return True


# -- update handling ------------------------------------------------------


class Gateway:
    def __init__(self, api: TelegramApi, cfg: GatewayConfig,
                 state: GatewayState):
        self.api = api
        self.cfg = cfg
        self.state = state
        self.pairing = gw_auth.PairingManager()
        self.limiter = RateLimiter(cfg.rate_limit_per_min)
        self.owner_id: int | None = state.owner_telegram_id
        # HiveMind loads its preset at every start and with it a mode. That is no
        # choice in the browser: the phone keeps its mode, the next run notes the new one.
        state.data["mode_engine_seen"] = ""
        _env_tok = os.environ.get(TOKEN_ENV_VAR, "")
        self._redaction = attach_redaction_to_root([_env_tok])
        gw_render.register_secret(_env_tok)
        self.hive = HiveClient(cfg.hive_base_url)
        self.bridge = RunBridge(self.hive, state, cfg, self)
        self.stale_noted_at = 0.0
        # Set by the startup health probe: True only when the engine's
        # /health carries gateway_overrides=True, i.e. the engine lifts
        # duo_action_approval_enabled (and the other /stream overrides)
        # from the run body. False means VERSION SKEW (new gateway, old
        # engine): the body key would be silently ignored there and the
        # forced approval gate would be dead — /status says so, the owner
        # must update the engine or switch the global toggle on.
        self.engine_gate_support = True
        self.engine_version = "?"
        # phone restriction (UI toggle): boot default = restricted
        # (safe by default); the first settings fetch corrects it.
        self.phone_restricted = True
        self._bg_tasks: set[asyncio.Task] = set()
        self._albums: dict[str, list[gw_auth.ParsedUpdate]] = {}  # albums that still arrive

    # -- outbound (always via send()) ------------------------------------

    async def reply(self, chat_id: str | int | None, text: str,
                    reply_to_message_id: int | None = None,
                    reply_markup: dict | None = None) -> None:
        """Answer to a command; the commands named in it can be tapped."""
        await gw_send.send(self.api, self.owner_id, chat_id,
                           text=gw_render.mark_commands_html(text),
                           parse_mode="HTML",
                           reply_to_message_id=reply_to_message_id,
                           reply_markup=reply_markup)

    # -- messenger interface for the bridge (owner-addressed by policy) --

    async def send_message(self, text: str, parse_mode: str | None = None,
                           reply_markup: dict | None = None) -> dict:
        return await gw_send.send(self.api, self.owner_id, self.owner_id,
                                  text=text, parse_mode=parse_mode,
                                  reply_markup=reply_markup)

    async def edit_message(self, message_id: int, text: str,
                           reply_markup: dict | None = None,
                           parse_mode: str | None = None) -> None:
        await gw_send.send(self.api, self.owner_id, self.owner_id,
                           new_text=text, message_id=message_id,
                           reply_markup=reply_markup, parse_mode=parse_mode)

    async def send_document(self, data: bytes, filename: str) -> None:
        await gw_send.send(self.api, self.owner_id, self.owner_id,
                           document_bytes=data, filename=filename)

    async def send_voice(self, ogg: bytes, duration_s: int = 0) -> None:
        """VOICE OUT (1.4): owner-only voice note via the central send()."""
        await gw_send.send(self.api, self.owner_id, self.owner_id,
                           voice_bytes=ogg, voice_duration=duration_s)

    # -- commands ---------------------------------------------------------

    # ── pending command (ask-back for missing values, 2026-10-21) ──────
    def _pending_clear(self) -> None:
        self._pending_cmd = None

    def _pending_get(self) -> dict | None:
        """Active pending command or None (expires after 5 minutes)."""
        pend = getattr(self, "_pending_cmd", None)
        if not pend:
            return None
        if time.time() - float(pend.get("ts") or 0) > 300:
            self._pending_cmd = None
            return None
        return pend

    async def _ask_command_arg(self, p, name: str) -> None:
        """Ask for the missing value instead of running with an empty one."""
        self._pending_cmd = {"name": name, "ts": time.time()}
        await self.reply(
            p.chat_id, gw_commands.param_hint(name),
            reply_to_message_id=p.message_id,
            reply_markup={"inline_keyboard": [[
                {"text": "✖ Cancel", "callback_data": "cmdcancel"}]]},
        )

    async def _show_picker(self, p, name: str) -> None:
        """List the choices; a tap or just the number as the next message picks."""
        try:
            text, keyboard = await self.bridge.picker(name)
        except (HiveUnreachable, HTTPError, OSError) as exc:
            await self.reply(p.chat_id, f"🔌 HiveMind unreachable: {exc}",
                             reply_to_message_id=p.message_id)
            return
        self._await_number(name)
        await self.reply(p.chat_id, text, reply_to_message_id=p.message_id,
                         reply_markup=keyboard)

    def _await_number(self, view: str) -> None:
        """The next message may be just the number for the list that is shown now."""
        name, _, role = view.partition("_")
        self._pending_cmd = None if view in ("setup", "web") else {
            "name": name, "prefix": f"{role} " if role else "", "ts": time.time(), "number": True}

    async def _setup_command(self, p, name: str, arg: str) -> None:
        """/planner off, /ctx 32k, /setModel 3: apply it, answer with what is set now."""
        try:
            note = await self.bridge.setup_change(name, arg)
            text, keyboard = await self.bridge.picker("setup")
        except (HiveUnreachable, HTTPError, OSError) as exc:
            await self.reply(p.chat_id, f"🔌 HiveMind unreachable: {exc}",
                             reply_to_message_id=p.message_id)
            return
        await self.reply(p.chat_id, f"{note}\n\n{text}", reply_to_message_id=p.message_id,
                         reply_markup=keyboard)

    async def _setup_tap(self, p, name: str, value: str) -> None:
        """A tap on the /setup card: open a list or set a value, in the same message."""
        opens = name == "setup" and value != "browser"
        view = (value or "setup") if opens else "setup"
        try:
            note = "Settings" if opens else await self.bridge.setup_change(name, value)
            text, keyboard = await self.bridge.picker(view)
        except (HiveUnreachable, HTTPError, OSError) as exc:
            return await self._toast(p, f"🔌 HiveMind unreachable: {exc}")
        self._await_number(view)
        await self._toast(p, note.splitlines()[0])
        try:
            await self.edit_message(int(p.message_id or 0), text, reply_markup=keyboard)
        except (TelegramApiError, OSError) as exc:  # e.g. "message is not modified"
            log.debug("[SETUP] card edit failed: %s", exc)

    async def handle_run_callback(self, p: gw_auth.ParsedUpdate) -> None:
        """A tap on a value button: the same as typing "/name value"."""
        _, name, value = str(p.text).split(":", 2)
        if name not in gw_commands.COMMAND_SPEC:
            log.info("[BUTTON] unknown command callback %r", p.text)
            return
        self._pending_clear()
        if name in gw_commands.SETUP_COMMANDS:
            return await self._setup_tap(p, name, value)
        await self._toast(p, f"/{name} {value}")
        await self._dispatch_named(p, name, value)

    async def _dispatch_named(self, p, name: str, arg: str = "") -> None:
        """Run a command by name through the normal typed-command path."""
        text = f"/{name}" + (f" {arg}" if arg else "")
        synth = gw_auth.ParsedUpdate(
            update_id=p.update_id, kind="message", from_id=p.from_id,
            chat_id=p.chat_id, chat_type=p.chat_type, text=text,
            date=p.date, is_forwarded=False, message_id=p.message_id,
            callback_id=None)
        await self.handle_owner_update(synth, _internal=True)

    async def handle_command_callback(self, p) -> None:
        """A tap on a /help button: dispatch as a command, never as a prompt."""
        data = str(p.text or "")
        if data == "cmdcancel":
            self._pending_clear()
            if p.callback_id:
                try:
                    await self.api.answer_callback_query(p.callback_id,
                                                         text="Cancelled")
                except TelegramApiError as exc:
                    log.warning("[HELP] toast failed: %s", exc)
            return
        name = data.split(":", 1)[1].strip().lower() if ":" in data else ""
        if name not in gw_commands.COMMAND_WHITELIST:
            log.info("[HELP] unknown command callback %r", data)
            return
        if p.callback_id:
            try:
                await self.api.answer_callback_query(p.callback_id,
                                                     text=f"/{name}")
            except TelegramApiError as exc:
                log.warning("[HELP] toast failed: %s", exc)
        if name == "help":
            await self.reply(p.chat_id, gw_commands.HELP_TEXT,
                             reply_markup=gw_commands.help_keyboard())
            return
        await self._dispatch_named(p, name, "")

    async def _run_pending_as_arg(self, p) -> bool:
        """Pending command + a plain message = the value. True if consumed."""
        pend = self._pending_get()
        if not pend or p is None or p.kind != "message":
            return False
        # PHOTO-NOT-AN-ARGUMENT (2026-11-02): an open command prompt (/setModel
        # without a number) swallowed the NEXT message - including a photo with
        # a caption, which then became an invalid command argument instead of a
        # run. Media never answers a command.
        if p.is_forwarded or p.voice_file_id or p.image_file_id or p.document_file_id:
            return False
        value = str(p.text or "").strip()
        if not value:
            return False
        if pend.get("number") and not (re.fullmatch(r"\d+k?|off", value.lower()) or gw_commands.is_cancel(value)):
            # a list was open, but this is a new prompt or command
            self._pending_clear()
            return False
        if value.startswith("/"):
            _first_tok = value.split(None, 1)[0].lstrip("/").split("@", 1)[0].lower()
            if _first_tok in gw_commands.COMMAND_SPEC:
                return False
        self._pending_clear()
        if gw_commands.is_cancel(value):
            await self.reply(p.chat_id, "🛑 Cancelled.",
                             reply_to_message_id=p.message_id)
            return True
        await self._dispatch_named(p, str(pend["name"]), pend.get("prefix", "") + value)
        return True


    async def handle_owner_update(self, p: gw_auth.ParsedUpdate,
                                  _internal: bool = False) -> None:
        # POLL-DEBUG (2026-10-22): the gateway consumed a voice note silently
        # once (no Transcribing reply, no error) - log the entry decision at
        # INFO so a silent drop between poll and voice handler is visible.
        # PHOTO-DIAG (2026-11-02): a photo message produced a plain text run
        # with no image at the engine - log what the parser saw, or the next
        # report is guesswork again.
        log.info("[OWNER-UPDATE] kind=%s voice_file=%s photo=%s doc=%s text=%r",
                 p.kind, bool(p.voice_file_id), bool(p.image_file_id),
                 bool(p.document_file_id), str(p.text or "")[:40])
        if not _internal and await self._run_pending_as_arg(p):
            return
        cmd = gw_commands.command_from_message(p)
        if cmd is None:
            if p.kind == "message" and p.voice_file_id:
                # VOICE (1.4, opt-in): a voice note becomes the run prompt. The
                # switch lives in the UI (engine setting) with gateway.toml as
                # the fallback, so flipping it in the settings takes effect on
                # the next voice note without a restart.
                if await self._voice_in_enabled():
                    await self.handle_voice_note(p)
                    return
                await self.reply(p.chat_id,
                                 "Voice notes are off. Enable 'voice_in' in "
                                 "the gateway config to dictate runs.",
                                 reply_to_message_id=p.message_id)
                return
            if p.kind == "message" and p.image_file_id:
                # IMAGES (2026-11-01): a photo or an image document becomes a
                # normal run with the caption as prompt. Was rejected with
                # "Text only in this build" - the engine's vision path already
                # existed, only the gateway dropped the picture.
                await self.handle_image(p)
                return
            if p.kind == "message" and p.document_file_id:
                # DOCUMENTS (2026-11-01): a PDF/text file is extracted by the
                # engine and becomes a normal run with the caption as question.
                await self.handle_document(p)
                return
            if p.kind == "message" and not p.is_forwarded:
                # non-text update (sticker, unsupported document): rejected
                await self.reply(p.chat_id,
                                 "Text, voice notes and images only "
                                 "(stickers and other files are not run).",
                                 reply_to_message_id=p.message_id)
            return
        name, arg = cmd
        if name == "models":  # /models 3 = /setModel 3
            name = "setmodel"
        if not arg and name in gw_commands.PICKERS:
            return await self._show_picker(p, name)
        if name in gw_commands.SETUP_COMMANDS:
            return await self._setup_command(p, name, arg)
        if not arg and gw_commands.wants_arg_first(name):
            # ASK-BACK (2026-10-21): never run a command that needs a value
            # with an empty one - ask, then take the value as the next message.
            return await self._ask_command_arg(p, name)
        if name == "pair":
            await self.cmd_pair(p, arg)
        elif name == "start":
            await self.reply(p.chat_id,
                             "HiveMind gateway active. Send any text "
                             "to start a run. /help for commands.",
                             reply_to_message_id=p.message_id)
        elif name == "help":
            await self.reply(p.chat_id, gw_commands.HELP_TEXT,
                             reply_to_message_id=p.message_id,
                             reply_markup=gw_commands.help_keyboard())
        elif name == "new":
            await self.cmd_new(p, arg)
        elif name == "chat":
            await self._owner_bridge_call(p, self.bridge.chat_text(arg))
        elif name == "shutdown":
            # R5+R6 (owner): secret /shutdown - two-step confirm with an
            # optional seconds BUFFER so the owner has time to wrap up.
            # /shutdown            -> arm with the default buffer (60 s)
            # /shutdown <n>        -> arm with an n-second buffer (30..86400)
            # /shutdown <code>     -> confirm while armed: shutdown /s /t n
            # /shutdown cancel     -> disarm + abort a pending OS shutdown
            # Owner-only by dispatch. Works BETWEEN LLM calls: commands are
            # dispatched before any model path and runs execute as tasks.
            # An active run only earns a warning - it dies with the PC.
            import secrets as _secrets, time as _time, subprocess as _sp
            now = _time.time()
            _armed = getattr(self, "_shutdown_armed", None)
            if _armed and (now - _armed[0] > 900):
                self._shutdown_armed = None
                _armed = None
            a = (arg or "").strip()
            if a.startswith("confirm "):  # the button on the card
                a = a.removeprefix("confirm ")
                if not _armed:
                    # without this the old code would count as seconds
                    await self.reply(p.chat_id, "⌛ This confirmation has expired. /shutdown starts a new one.",
                                     reply_to_message_id=p.message_id)
                    return

            if a == "cancel":
                self._shutdown_armed = None
                if os.name == "nt":
                    _sp.run(["shutdown", "/a"], capture_output=True)
                else:
                    _sp.run(["shutdown", "-c"], capture_output=True)
                await self.reply(p.chat_id,
                                 "🛑 Shutdown disarmed / pending OS shutdown "
                                 "aborted.",
                                 reply_to_message_id=p.message_id)
                return
            if _armed and a == _armed[1]:
                self._shutdown_armed = None
                _buf = int(_armed[2])
                await self.reply(p.chat_id,
                                 f"🔴 Confirmed — the PC shuts down in "
                                 f"{_buf} s. /shutdown cancel aborts.",
                                 reply_to_message_id=p.message_id)
                if os.name == "nt":
                    _sp.run(["shutdown", "/s", "/t", str(_buf)],
                            capture_output=True)
                else:
                    _sp.run(["shutdown", "-h", f"+{max(1, _buf // 60)}"],
                            capture_output=True)
                return
            if _armed and a.isdigit():
                return await self.reply(p.chat_id,
                                        f"❌ Wrong code — confirm with "
                                        f"/shutdown {_armed[1]} "
                                        "(or /shutdown cancel).",
                                        reply_to_message_id=p.message_id)
            _buf = 60
            if a.isdigit():
                _buf = max(30, min(86400, int(a)))
            _code = f"{_secrets.randbelow(10000):04d}"
            self._shutdown_armed = (now, _code, _buf)
            _run_note = ("\n⚠️ A run is active — it dies with the PC."
                         if self.state.data.get("active_run") else "")
            await self.reply(p.chat_id,
                             f"🔴 Will SHUT DOWN THE PC in {_buf} s. Confirm "
                             f"within 15 min:\n/shutdown {_code}\n"
                             f"(/shutdown cancel aborts){_run_note}",
                             reply_to_message_id=p.message_id,
                             reply_markup=gw_commands.value_keyboard(
                                 "shutdown", [("🔴 Shut down", f"confirm {_code}"), ("Cancel", "cancel")], per_row=2))
        elif name == "restrict":
            # R6 (owner): /restrict on|off from the phone - the UI toggle's
            # chat twin. ON: phone runs limited to web/reading/chat; OFF:
            # same tools as desktop, gated calls still need approval.
            arg_l = (arg or "").strip().lower()
            if arg_l not in ("on", "off"):
                cur = "on" if getattr(self, "phone_restricted", True) else "off"
                await self.reply(p.chat_id,
                                 f"Phone restriction: {cur}. Use /restrict on|off.",
                                 reply_to_message_id=p.message_id,
                                 reply_markup=gw_commands.fixed_keyboard(name, ""))
                return
            _ron = arg_l == "on"
            try:
                await self.hive.set_setting("telegram_phone_restricted", _ron)
            except (HiveUnreachable, HTTPError, OSError) as _rs_exc:
                await self.reply(p.chat_id, f"❌ could not set: {_rs_exc}",
                                 reply_to_message_id=p.message_id)
                return
            self.phone_restricted = _ron
            await self.reply(p.chat_id,
                             ("🔒 Phone runs restricted: web + reading + chat "
                              "only (no shell/writes/git)." if _ron else
                              "🔓 Phone runs unrestricted: full tools — gated "
                              "calls follow your /gate policy (ask or auto-deny)."),
                             reply_to_message_id=p.message_id)
        elif name == "cron":
            # R8 (2026-11-05): /cron is a PROXY to the engine's
            # /automations API now. One scheduler lives in the engine; the
            # gateway owns only the phone UX. Every error is contained -
            # /cron must never take the gateway down.
            a_c = (arg or "").strip()
            try:
                from hivemind_gateway.cron_proxy import (
                    cron_help, job_line, spec_to_body)
                if not a_c or a_c in ("help", "list"):
                    _jobs = (await self.hive.automations()).get(
                        "automations") or []
                    _lines = [cron_help()]
                    _lines.extend(job_line(_j) for _j in _jobs)
                    await self.reply(p.chat_id, "\n".join(_lines),
                                     reply_to_message_id=p.message_id)
                elif a_c.startswith("add "):
                    from hivemind_gateway.cron import parse_spec
                    _spec = parse_spec(a_c[4:].strip())
                    if not _spec:
                        await self.reply(
                            p.chat_id,
                            "❌ Unparseable — /cron add every 10m <prompt> | "
                            "in 30m <prompt> | at 09:00 <prompt>",
                            reply_to_message_id=p.message_id)
                        return
                    _created = await self.hive.create_automation(
                        spec_to_body(_spec))
                    await self.reply(
                        p.chat_id,
                        f"⏰ Automation {_created.get('id')} added — first "
                        f"fire {str(_created.get('name') or '')}: "
                        f"{str(_created.get('prompt'))[:80]}",
                        reply_to_message_id=p.message_id)
                elif a_c.startswith("del "):
                    _ok = await self.hive.delete_automation(
                        a_c[4:].strip())
                    await self.reply(
                        p.chat_id,
                        "🗑 Deleted." if _ok else
                        f"❌ No job {a_c[4:].strip()}.",
                        reply_to_message_id=p.message_id)
                elif a_c.startswith("run "):
                    _res = await self.hive.run_automation(a_c[4:].strip())
                    await self.reply(
                        p.chat_id,
                        "⏱ Fired now." if _res.get("ok") else
                        f"⚠ {_res.get('note') or 'not started'}",
                        reply_to_message_id=p.message_id)
                else:
                    await self.reply(p.chat_id,
                                     "❌ /cron add|list|del|run — see /cron.",
                                     reply_to_message_id=p.message_id)
            except (HiveUnreachable, HTTPError, OSError) as _cron_cmd_exc:
                await self.reply(p.chat_id,
                                 f"🔌 engine unreachable: {_cron_cmd_exc}",
                                 reply_to_message_id=p.message_id)
        elif name == "purge":
            # /purge kills ALL loaded models - instant
            # VRAM freed, next run reloads on demand.
            try:
                _res = await self.hive.purge_models()
                _killed = _res.get("killed") or _res.get("killed_pids") or []
                if isinstance(_killed, list):
                    _kn = len(_killed)
                elif _killed:
                    _kn = 1
                else:
                    _kn = 0
                _detail = (f"{_kn} model process(es) stopped."
                           if _kn else "No model process was loaded.")
                await self.reply(p.chat_id,
                                 f"🧹 VRAM purged. {_detail}"[:300],
                                 reply_to_message_id=p.message_id)
            except (HiveUnreachable, HTTPError, OSError) as _pg_exc:
                await self.reply(p.chat_id, f"❌ purge failed: {_pg_exc}",
                                 reply_to_message_id=p.message_id)
        elif name == "stop":
            # never rate-limited: the safety valve must always work
            note = await self.bridge.stop()
            mirror_note = await self.bridge.stop_mirror()
            if mirror_note:
                # STOP-NOTE (2026-10-06, audit T1): during a takeover the
                # own-run answer is "No run active." — leading with that
                # before the mirror abort note read like a refusal.
                note = mirror_note if note == "No run active." \
                    else (note + "\n" + mirror_note)
            await self.reply(p.chat_id, note,
                             reply_to_message_id=p.message_id)
        elif name == "workspace":
            await self._owner_bridge_call(p, self.bridge.workspace_text(arg))
        elif name == "send":
            await self.cmd_send_file(p, arg)
        elif name == "tools":
            await self.reply(p.chat_id, self.bridge.tools_text(arg),
                             reply_to_message_id=p.message_id,
                             reply_markup=gw_commands.fixed_keyboard(name, arg))
        elif name == "gate":
            await self.reply(p.chat_id,
                             await self.bridge.gate_text(arg),
                             reply_to_message_id=p.message_id,
                             reply_markup=gw_commands.fixed_keyboard(name, arg))
        elif name == "git":
            await self.reply(p.chat_id,
                             await self.bridge.git_text(arg),
                             reply_to_message_id=p.message_id,
                             reply_markup=gw_commands.fixed_keyboard(name, arg))
        elif name == "effort":
            _target = {"": "coder", "planner": "planner", "plan": "planner"}.get(arg.lower())
            if _target:
                _txt, _kb = await self.bridge.effort_card(_target)
                await self.reply(p.chat_id, _txt, reply_to_message_id=p.message_id,
                                 reply_markup=_kb)
            else:
                await self._owner_bridge_call(p, self.bridge.effort_text(arg))
        elif name == "status":
            await self.reply(p.chat_id, await self.bridge.status_text(),
                             reply_to_message_id=p.message_id)
        elif name == "decider":
            await self.reply(p.chat_id, await self.bridge.decider_text(arg),
                             reply_to_message_id=p.message_id,
                             reply_markup=gw_commands.fixed_keyboard(name, arg))
        elif name == "verbose":
            await self.reply(p.chat_id, self.bridge.toggle_verbose(),
                             reply_to_message_id=p.message_id)
        elif name == "mode":
            text, keyboard = await self.bridge.mode_card(arg)
            await self.reply(p.chat_id, text, reply_to_message_id=p.message_id,
                             reply_markup=keyboard)
        elif name == "follow":
            a = (arg or "").strip().lower()
            if a in ("on", "an", "1", "true"):
                self.bridge.set_follow_ui(True)
            elif a in ("off", "aus", "0", "false"):
                self.bridge.set_follow_ui(False)
            state = "on" if self.bridge.follow_ui_enabled() else "off"
            extra = ("" if a in ("on", "an", "1", "true", "off", "aus", "0", "false")
                     else " (unchanged)")
            await self.reply(
                p.chat_id,
                f"Offer the PC chat: {state}{extra}\n\n"
                "on = when the browser used another chat in the last hour, a "
                "button lets you switch to it.\noff = no button.\n"
                "The phone never changes chats by itself.",
                reply_to_message_id=p.message_id,
                reply_markup=gw_commands.fixed_keyboard(name, arg))
        elif name == "lock":
            await self.reply(p.chat_id,
                             "/lock ships with WP6 (kill switch).",
                             reply_to_message_id=p.message_id)
        else:
            await self.reply(p.chat_id,
                             f"/{name} is not in this build.",
                             reply_to_message_id=p.message_id)

    async def _owner_bridge_call(self, p: gw_auth.ParsedUpdate, coro) -> None:
        try:
            note = await coro
        except (HiveUnreachable, HTTPError, OSError) as exc:
            note = f"🔌 HiveMind unreachable: {exc}"
        await self.reply(p.chat_id, note,
                         reply_to_message_id=p.message_id)

    async def cmd_new(self, p: gw_auth.ParsedUpdate, arg: str = "") -> None:
        """Start a fresh chat, confirming first when files exist in default_workspace."""
        if str(arg or "").strip().lower() in ("confirm", "force", "clear"):
            await self._owner_bridge_call(
                p, self.bridge.new_chat(clear_placeholder=True))
            return
        try:
            prep = await self.bridge.prepare_new_chat()
        except (HiveUnreachable, HTTPError, OSError) as exc:
            await self.reply(p.chat_id, f"🔌 HiveMind unreachable: {exc}",
                             reply_to_message_id=p.message_id)
            return
        if prep.get("status") != "confirm":
            await self.reply(p.chat_id, str(prep.get("text") or ""),
                             reply_to_message_id=p.message_id)
            return
        import secrets as _secrets
        files = list(prep.get("files") or [])
        count = int(prep.get("count") or len(files))
        nonce = _secrets.token_hex(4)
        self._pending_newchat = {
            "nonce": nonce,
            "ts": time.time(),
            "chat_id": p.chat_id,
        }
        shown = files[:8]
        listing = "\n".join(f"• {f}" for f in shown)
        if len(files) > 8:
            listing += f"\n• … +{len(files) - 8} more"
        prompt_text = (
            f"⚠️ Default workspace still contains {count} file(s):\n"
            f"{listing}\n\n"
            "Are you sure you want to start a new chat and permanently "
            "delete these files?"
        )
        kb = {"inline_keyboard": [[
            {"text": "🗑 Yes, delete & new chat",
             "callback_data": f"newchat:y:{nonce}"},
            {"text": "❌ Cancel",
             "callback_data": f"newchat:n:{nonce}"},
        ]]}
        await self.reply(p.chat_id, prompt_text,
                         reply_to_message_id=p.message_id,
                         reply_markup=kb)

    async def handle_approval_callback(self, p: gw_auth.ParsedUpdate) -> None:
        """Handle 'appr:' and 'ask:' inline-keyboard taps via the bridge."""
        if not p.callback_id:
            log.info("[DROP] owner callback %s", p.update_id)
            return
        note = await self.bridge.approval_callback(p.callback_id, p.text)
        try:
            await self.api.answer_callback_query(p.callback_id, text=note)
        except TelegramApiError as exc:
            log.warning("[APPR] toast failed: %s", exc)

    async def _toast(self, p: gw_auth.ParsedUpdate, text: str) -> None:
        try:
            await self.api.answer_callback_query(str(p.callback_id), text=text[:190])
        except TelegramApiError as exc:
            log.warning("[BUTTON] toast failed: %s", exc)

    async def handle_continue_callback(self, p: gw_auth.ParsedUpdate) -> None:
        """"Continue" below a run that did not finish: the next run in that chat."""
        refused = await self.bridge.continue_refused(str(p.text).split(":", 1)[1])
        await self._toast(p, refused or "Continuing")
        if not refused:
            await self._start_run(str(p.chat_id or ""), CONTINUE_PROMPT,
                                  reply_to=p.message_id)

    async def handle_effort_callback(self, p: gw_auth.ParsedUpdate) -> None:
        """A tap on an /effort button; without a level it only changes the view."""
        _, target, level = (str(p.text) + "::").split(":")[:3]
        target = "planner" if target == "planner" else "coder"
        done = ""
        if level:
            done = await self.bridge.effort_text(
                f"planner {level}" if target == "planner" else level)
        await self._toast(p, done or f"{target.capitalize()} effort")
        text, keyboard = await self.bridge.effort_card(target)
        try:
            await self.edit_message(int(p.message_id or 0), text, reply_markup=keyboard)
        except (TelegramApiError, OSError) as exc:  # e.g. "message is not modified"
            log.debug("[EFFORT] card edit failed: %s", exc)

    async def handle_mode_callback(self, p: gw_auth.ParsedUpdate) -> None:
        """A tap on a /mode button sets the mode and updates the card."""
        done = await self.bridge.mode_text(str(p.text or "").split(":", 1)[1])
        await self._toast(p, done.splitlines()[0])
        text, keyboard = await self.bridge.mode_card()
        try:
            await self.edit_message(int(p.message_id or 0),
                                    gw_render.mark_commands_html(text),
                                    reply_markup=keyboard, parse_mode="HTML")
        except (TelegramApiError, OSError) as exc:  # e.g. "message is not modified"
            log.debug("[MODE] card edit failed: %s", exc)

    async def handle_gate_callback(self, p: gw_auth.ParsedUpdate) -> None:
        """"Stop asking" below an approval card: the same as /gate off."""
        await self._toast(p, "Approvals off")
        await self._owner_bridge_call(p, self.bridge.gate_text("off"))

    async def handle_usechat_callback(self, p: gw_auth.ParsedUpdate) -> None:
        await self._toast(p, "Switching")
        await self._owner_bridge_call(
            p, self.bridge.switch_chat(str(p.text).split(":", 1)[1]))

    async def handle_newchat_callback(self, p: gw_auth.ParsedUpdate) -> None:
        """Handle confirmation buttons for /new when default_workspace has files."""
        parts = str(p.text or "").split(":", 2)
        action = parts[1] if len(parts) > 1 else ""
        nonce = parts[2] if len(parts) > 2 else ""
        pend = getattr(self, "_pending_newchat", None)
        valid = (isinstance(pend, dict)
                 and nonce
                 and pend.get("nonce") == nonce
                 and (time.time() - float(pend.get("ts") or 0)) <= 900)
        if not valid or action not in ("y", "n"):
            if p.callback_id:
                try:
                    await self.api.answer_callback_query(
                        p.callback_id,
                        text="Confirmation expired — run /new again.")
                except TelegramApiError as exc:
                    log.warning("[NEWCHAT] toast failed: %s", exc)
            return
        self._pending_newchat = None
        if action == "n":
            if p.callback_id:
                try:
                    await self.api.answer_callback_query(
                        p.callback_id, text="Cancelled")
                except TelegramApiError as exc:
                    log.warning("[NEWCHAT] toast failed: %s", exc)
            if p.message_id and hasattr(self.api, "edit_message_text"):
                try:
                    await self.edit_message(
                        p.message_id, "❌ New chat cancelled (files kept).")
                except (TelegramApiError, OSError) as exc:
                    log.debug("[NEWCHAT] card edit failed: %s", exc)
            await self.reply(
                p.chat_id,
                "❌ New chat cancelled — current chat and files kept.",
                reply_to_message_id=p.message_id)
            return
        # Check busy state BEFORE claiming deletion in the card edit so a
        # delayed tap during an active run never displays a misleading status.
        busy = ""
        try:
            busy = await self.bridge.new_chat_busy_note() or ""
        except (HiveUnreachable, HTTPError, OSError) as exc:
            busy = f"🔌 HiveMind unreachable: {exc}"
        if busy:
            if p.callback_id:
                try:
                    toast = ("Engine unreachable" if busy.startswith("🔌")
                             else "Run active — cannot start /new yet.")
                    await self.api.answer_callback_query(
                        p.callback_id, text=toast)
                except TelegramApiError as exc:
                    log.warning("[NEWCHAT] toast failed: %s", exc)
            if p.message_id and hasattr(self.api, "edit_message_text"):
                try:
                    await self.edit_message(p.message_id, busy)
                except (TelegramApiError, OSError) as exc:
                    log.debug("[NEWCHAT] card edit failed: %s", exc)
            await self.reply(p.chat_id, busy, reply_to_message_id=p.message_id)
            return
        if p.callback_id:
            try:
                await self.api.answer_callback_query(
                    p.callback_id, text="Starting new chat…")
            except TelegramApiError as exc:
                log.warning("[NEWCHAT] toast failed: %s", exc)
        try:
            note = await self.bridge.new_chat(clear_placeholder=True)
        except (HiveUnreachable, HTTPError, OSError) as exc:
            note = f"🔌 HiveMind unreachable: {exc}"
        if p.message_id and hasattr(self.api, "edit_message_text"):
            try:
                status_msg = (
                    note if note.startswith(("⏳", "🔌", "❌"))
                    else "🗑 Deleting default_workspace & starting new chat…")
                await self.edit_message(p.message_id, status_msg)
            except (TelegramApiError, OSError) as exc:
                log.debug("[NEWCHAT] card edit failed: %s", exc)
        await self.reply(p.chat_id, note, reply_to_message_id=p.message_id)

    async def _voice_in_enabled(self) -> bool:
        """cfg.voice_in (gateway.toml) OR the engine's telegram_voice_in.

        The UI switch lives in the Gateway card and is stored as an engine
        setting, so flipping it takes effect on the next voice note without a
        restart. The toml key stays as the offline fallback.
        """
        if self.cfg.voice_in:
            return True
        try:
            s = await self.hive.settings()
        except (HiveUnreachable, HTTPError, OSError):
            return False
        _enabled = bool((s or {}).get("telegram_voice_in", False))
        # POLL-DEBUG (2026-10-22): cfg says off, engine setting decides.
        log.info("[VOICE-IN] cfg.voice_in=%s -> engine telegram_voice_in=%s",
                 self.cfg.voice_in, _enabled)
        return _enabled

    async def handle_voice_note(self, p: gw_auth.ParsedUpdate) -> None:
        """Download the voice note, transcribe it via the engine, run the text.

        Everything stays behind the owner/private/rate-limit gates that already
        ran before this call; the transcript is treated exactly like typed text
        (same length cap, same approval behaviour).
        """
        if p.voice_duration and p.voice_duration > self.cfg.voice_max_seconds:
            await self.reply(p.chat_id,
                             f"❌ Voice note too long ({p.voice_duration}s > "
                             f"{self.cfg.voice_max_seconds}s).",
                             reply_to_message_id=p.message_id)
            return
        try:
            audio = await self.api.download_file(p.voice_file_id,
                                                 max_bytes=self.cfg.voice_max_bytes)
        except TelegramApiError as exc:
            await self.reply(p.chat_id, f"❌ Could not download the voice note: {exc}",
                             reply_to_message_id=p.message_id)
            return
        await self.reply(p.chat_id, "🎙 Transcribing...",
                         reply_to_message_id=p.message_id)
        text, code = await self.hive.stt(audio)
        if not text:
            hints = {
                "STT_DISABLED": "speech-to-text is off in HiveMind's settings",
                "STT_NO_ENGINE": "the STT engine is not installed (run deploy/fetch_whisper.py)",
                "STT_NO_MODEL": "the STT model is not installed",
                "STT_NO_AUDIO_LIB": "audio support is missing (pip install -r requirements-voice.txt)",
                "STT_DECODE_FAILED": "the audio could not be decoded",
                "STT_EMPTY": "no speech detected",
                "STT_TIMEOUT": "transcription timed out",
            }
            await self.reply(p.chat_id,
                             "❌ " + hints.get(code, f"transcription failed ({code})"),
                             reply_to_message_id=p.message_id)
            return
        transcript = text.strip()
        if len(transcript) > self.cfg.max_text_chars:
            await self.reply(p.chat_id,
                             f"❌ Transcript too long ({len(transcript)} > "
                             f"{self.cfg.max_text_chars} characters).",
                             reply_to_message_id=p.message_id)
            return
        # run it as if the owner had typed it - same gates, same approvals
        # VOICE-DECIDER (2026-10-21/22): mark the run as spoken, so the bridge
        # lets the engine decide mode + model instead of the configured
        # default. The flag lives ON the dataclass now (the old
        # `voiced.from_voice = True` raised FrozenInstanceError on the frozen
        # dataclass and was silently swallowed - the flag never reached the
        # bridge and every spoken note ran as settings["mode"]).
        voiced = gw_auth.ParsedUpdate(
            update_id=p.update_id, kind=p.kind, from_id=p.from_id,
            chat_id=p.chat_id, chat_type=p.chat_type,
            text=transcript, date=p.date, is_forwarded=p.is_forwarded,
            message_id=p.message_id, callback_id=p.callback_id,
            from_voice=True)
        await self.start_owner_run(voiced)

    async def handle_image(self, p: gw_auth.ParsedUpdate) -> None:
        """Download a photo/image document and run it with the caption.

        Same owner/private/rate gates as text (they ran before this call).
        Telegram sends every photo of an album on its own and the caption with
        one of them: the first waits for the others, all become one run.
        """
        photos = [p]
        if p.media_group_id:
            photos = self._albums.setdefault(p.media_group_id, [])
            photos.append(p)
            if len(photos) > 1:
                return
            try:
                seen = 0
                while seen < len(photos):
                    seen = len(photos)
                    await asyncio.sleep(ALBUM_WAIT_S)
            finally:
                self._albums.pop(p.media_group_id, None)
            photos.sort(key=lambda photo: photo.message_id or 0)
        if not await self._image_in_enabled():
            await self.reply(p.chat_id,
                             "Images are off. Enable 'Images in' in HiveMind's "
                             "settings (or image_in in the gateway config).",
                             reply_to_message_id=p.message_id)
            return
        caption = next((t for photo in photos if (t := (photo.text or "").strip())), "")
        if len(caption) > self.cfg.max_text_chars:
            await self.reply(p.chat_id,
                             f"❌ Caption too long ({len(caption)} > "
                             f"{self.cfg.max_text_chars} characters).",
                             reply_to_message_id=p.message_id)
            return
        if self.bridge.mirror_intercept(caption or "image") or self.bridge.own_approval_pending():
            await self.reply(p.chat_id,
                             "⏳ A run or approval prompt is waiting - the image was not sent "
                             "into it. Send it again afterwards.",
                             reply_to_message_id=p.message_id)
            return
        images = [url for photo in photos[:MAX_IMAGES] if (url := await self._image_url(photo))]
        if not images:
            return
        if self.bridge.mirror_intercept(caption or "image") or self.bridge.own_approval_pending():
            await self.reply(p.chat_id,
                             "⏳ A run or approval prompt is waiting - the image was not sent "
                             "into it. Send it again afterwards.",
                             reply_to_message_id=p.message_id)
            return
        # no caption: describe it. The model answers in the chat language
        # it is prompted with, so this stays neutral.
        one = len(images) == 1
        await self.reply(p.chat_id, "🖼 Got it - looking at the image..." if one
                         else f"🖼 Got it - looking at {len(images)} images"
                              + (f" (of {len(photos)}, more do not fit into one run)" if len(photos) > MAX_IMAGES else "") + "...",
                         reply_to_message_id=p.message_id)
        withimg = gw_auth.ParsedUpdate(
            update_id=p.update_id, kind=p.kind, from_id=p.from_id,
            chat_id=p.chat_id, chat_type=p.chat_type,
            text=caption or ("Describe this image." if one else "Describe these images."),
            date=p.date, is_forwarded=p.is_forwarded,
            message_id=p.message_id, callback_id=p.callback_id,
            images=tuple(images))
        await self.start_owner_run(withimg)

    async def _image_url(self, p: gw_auth.ParsedUpdate) -> str:
        """The photo as the engine takes it, capped by bytes so a 50 MP scan does
        not blow the request body. "" after telling the owner what was wrong."""
        cap = int(getattr(self.cfg, "image_max_bytes", 10 * 1024 * 1024))
        try:
            blob = await self.api.download_file(p.image_file_id, max_bytes=cap)
        except TelegramApiError as exc:
            await self.reply(p.chat_id,
                             f"❌ Could not download the image: {exc}",
                             reply_to_message_id=p.message_id)
            return ""
        if not blob:
            await self.reply(p.chat_id, "❌ The image arrived empty.",
                             reply_to_message_id=p.message_id)
            return ""
        import base64 as _b64
        mime = (p.image_mime or "image/jpeg").lower()
        data_url = f"data:{mime};base64," + _b64.b64encode(blob).decode("ascii")
        # the engine drops anything above ~14 MB per data URL (server.py)
        if len(data_url) > 14_000_000:
            await self.reply(p.chat_id,
                             "❌ Image too large after encoding - send it "
                             "smaller (Telegram compresses photos in chat, "
                             "'send as file' does not).",
                             reply_to_message_id=p.message_id)
            return ""
        return data_url

    async def handle_document(self, p: gw_auth.ParsedUpdate) -> None:
        """Extract a PDF/text document and run it as prompt text.

        The engine owns the extraction (pypdf for PDFs, UTF-8/UTF-16 for
        text), so the gateway stays dependency-free; a scanned PDF comes
        back as DOC_NO_TEXT and the reply tells the owner to send photos.
        """
        cap = int(getattr(self.cfg, "document_max_bytes", 25 * 1024 * 1024))
        name = p.document_name or "document"
        try:
            blob = await self.api.download_file(p.document_file_id, max_bytes=cap)
        except TelegramApiError as exc:
            await self.reply(p.chat_id,
                             f"❌ Could not download {name}: {exc}",
                             reply_to_message_id=p.message_id)
            return
        if not blob:
            await self.reply(p.chat_id, "❌ The document arrived empty.",
                             reply_to_message_id=p.message_id)
            return
        await self.reply(p.chat_id, f"📄 Reading {name}...",
                         reply_to_message_id=p.message_id)
        info = await self.hive.extract_document(blob)
        text = str(info.get("text") or "").strip()
        if not text:
            hints = {
                "DOC_NO_TEXT": ("the PDF has no text layer (scanned?) - send the "
                                "pages as photos and I read them as images"),
                "DOC_UNSUPPORTED": ("PDF support is missing on the engine "
                                    "(re-run install.bat or update.bat)"),
                "DOC_UNREADABLE": "the file is not a readable PDF or text file",
                "DOC_EMPTY": "the file contains no text",
                "DOC_TOO_LARGE": "the file is too large",
                "DOC_TRANSPORT": "the engine did not answer in time",
            }
            code = str(info.get("code") or "DOC_ERROR")
            await self.reply(p.chat_id,
                             "❌ " + hints.get(code, f"could not read it ({code})"),
                             reply_to_message_id=p.message_id)
            return
        pages = int(info.get("pages") or 0)
        read = int(info.get("pages_read") or pages or 0)
        caption = (p.text or "").strip()
        if len(caption) > self.cfg.max_text_chars:
            await self.reply(p.chat_id,
                             f"❌ Caption too long ({len(caption)} > "
                             f"{self.cfg.max_text_chars} characters).",
                             reply_to_message_id=p.message_id)
            return
        header = f"[FILE: {name} - {read}/{pages} page(s)"
        if info.get("truncated"):
            header += ", CUT - only the first part is below"
        header += "]"
        question = caption or "Summarize this document."
        prompt = "\n\n".join([header, text, "---", question])
        if len(prompt) > self.cfg.document_limit_chars:
            # a 120k character PDF does not fit Telegram's input cap - the
            # engine gets the text, the phone gets an honest note
            await self.reply(p.chat_id,
                             f"📄 {name}: {len(text)} characters of text - more "
                             f"than one phone run accepts. Ask about a part "
                             f"(e.g. \"summarize page 3\") or use the desktop UI.",
                             reply_to_message_id=p.message_id)
            return
        # A document must not become steering for an unrelated active run
        # (the extracted text can be very large). Ask the owner to resend it
        # when the current run is done.
        if (self.bridge.mirror_intercept(prompt) or self.bridge.own_approval_pending()
                or self.bridge.own_run_active()):
            await self.reply(p.chat_id,
                             "⏳ A run is active - the document was not injected "
                             "into it. Send it again when the run has finished.",
                             reply_to_message_id=p.message_id)
            return
        withdoc = gw_auth.ParsedUpdate(
            update_id=p.update_id, kind=p.kind, from_id=p.from_id,
            chat_id=p.chat_id, chat_type=p.chat_type,
            text=prompt, date=p.date, is_forwarded=p.is_forwarded,
            message_id=p.message_id, callback_id=p.callback_id,
            document_prompt=True)
        await self.start_owner_run(withdoc)

    async def _image_in_enabled(self) -> bool:
        """Engine setting wins, gateway config is the fallback - same rule the
        voice switches use, so flipping it in the UI needs no restart."""
        try:
            _s = await self.hive.settings()
            if isinstance(_s, dict) and "telegram_image_in" in _s:
                return bool(_s.get("telegram_image_in"))
        except (HiveUnreachable, OSError, ValueError):
            pass
        return bool(getattr(self.cfg, "image_in", True))

    async def start_owner_run(self, p: gw_auth.ParsedUpdate) -> None:
        """A plain owner text message = a run — unless a mirrored engine
        run consumes it (approval answer / steering, checked FIRST: audit
        G8 — an open approval card must never be eaten by a pending
        /setModel flow) or a /setModel flow is pending (numeric answer)."""
        q = p.text.strip()
        if not q:
            return
        # Narrow once: ParsedUpdate.chat_id is str | None.
        _chat_id = p.chat_id if p.chat_id is not None else ""
        # P10 takeover: while a mirrored engine run is active, phone
        # texts belong to that run (approval answers / steering), they
        # never start a second run.
        if self.bridge.mirror_intercept(q):
            if getattr(p, "images", ()):
                await self.reply(_chat_id,
                                 "⏳ A run or approval prompt is waiting - the image was not sent "
                                 "into it. Send it again afterwards.",
                                 reply_to_message_id=p.message_id)
                return
            note = await self.bridge.mirror_send(q)
            await self.reply(_chat_id, note,
                             reply_to_message_id=p.message_id)
            return
        # ask mode: an OWN phone-run approval is waiting — 1/2/3 answers
        # it, anything else gets the waiting hint (the run is paused; a
        # second run would only get the busy note anyway).
        if self.bridge.own_approval_pending():
            if getattr(p, "images", ()):
                await self.reply(_chat_id,
                                 "⏳ A run or approval prompt is waiting - the image was not sent "
                                 "into it. Send it again afterwards.",
                                 reply_to_message_id=p.message_id)
                return
            note = await self.bridge.own_answer(q)
            await self.reply(_chat_id, note,
                             reply_to_message_id=p.message_id)
            return
        # PENDING-ARG (2026-11-04): an approval/steering answer wins over a
        # pending /setModel ask-back (audit G8), so consume the numeric
        # command value only after the intercepts above.
        if await self._run_pending_as_arg(p):
            return
        # SLASH-GUARD (2026-11-04, extended 2026-12-14): known commands are
        # dispatched before this method; a standalone prompt starting with "/"
        # or "\cmd" is a mistyped command and must never start a chat run.
        if q.startswith("/") or (q.startswith("\\") and len(q) > 1 and q[1].isalpha()):
            sug = gw_commands.suggest_command(q)
            if sug:
                msg_unk = (
                    f"Unknown command. Did you mean /{sug}? "
                    "(/help lists the available commands - a run never starts with '/' or '\\')."
                )
            else:
                msg_unk = (
                    "Unknown command. /help lists the available commands - "
                    "a run never starts with '/'."
                )
            await self.reply(_chat_id, msg_unk, reply_to_message_id=p.message_id)
            return
        _limit = (self.cfg.document_limit_chars
                  if getattr(p, "document_prompt", False)
                  else self.cfg.max_text_chars)
        if len(q) > _limit:
            await self.reply(_chat_id,
                             f"❌ Text too long ({len(q)} > "
                             f"{_limit} characters).",
                             reply_to_message_id=p.message_id)
            return
        # G2 (audit r2): the run executes as a TASK - awaiting it inline
        # blocked getUpdates for minutes, so /stop and every approval
        # tap were unreachable while an own run streamed (ask-mode cards
        # then always resolved via the fail-closed timeout, never the
        # owner). Commands/intercepts above stay synchronous on purpose.
        await self._start_run(
            str(_chat_id), q, reply_to=p.message_id,
            from_voice=bool(getattr(p, "from_voice", False)),
            images=list(getattr(p, "images", ()) or ()) or None)

    async def _start_run(self, chat_id: str, q: str, *, reply_to: int | None,
                         from_voice: bool = False, images: list | None = None) -> None:
        async def _own_run_task() -> None:
            note = await self.bridge.start_text_run(
                q, from_voice=from_voice, images=images)
            if note and note.startswith(("⏳", "🔌", "❌", "🧭")):
                await self.reply(chat_id, note, reply_to_message_id=reply_to)
        _t = asyncio.create_task(_own_run_task())
        self._bg_tasks.add(_t)

        def _on_own_run_done(t: asyncio.Task) -> None:
            self._bg_tasks.discard(t)
            if t.cancelled():
                return
            _exc = t.exception()
            if _exc is not None:
                log.warning("[RUN] own run task failed: %s", _exc)

        _t.add_done_callback(_on_own_run_done)

    async def cmd_send_file(self, p: gw_auth.ParsedUpdate, arg: str) -> None:
        """/send <path> - deliver one workspace file to this chat.

        Explicit chat request, so no run and no approval card. The same
        confinement/secret/size guards as the agentic send_file tool apply.
        """
        raw = str(arg or "").strip().strip('"').strip("'")
        from core.send_files import SendFileError, read_sendable
        chat_id = str(p.chat_id or "")
        try:
            mapping = await self.bridge._ensure_chat()
            ws = await self.bridge.workspace_for_chat(
                str(mapping.get("hive_chat_id") or ""))
            data, name = await asyncio.to_thread(read_sendable, ws, raw)
        except SendFileError as exc:
            await self.reply(chat_id, f"❌ {exc}",
                             reply_to_message_id=p.message_id)
            return
        except (HiveUnreachable, HTTPError, OSError, ValueError) as exc:
            await self.reply(chat_id, f"🔌 /send failed: {exc}",
                             reply_to_message_id=p.message_id)
            return
        try:
            await self.send_document(data, name)
        except (TelegramApiError, OSError) as exc:
            await self.reply(chat_id, f"❌ upload failed: {exc}",
                             reply_to_message_id=p.message_id)
            return
        await self.reply(chat_id,
                         f"📎 Sent {name} ({len(data)} bytes).",
                         reply_to_message_id=p.message_id)

    async def cmd_pair(self, p: gw_auth.ParsedUpdate, arg: str) -> None:
        if self.owner_id is not None:
            await self.reply(p.chat_id, "Already paired.",
                             reply_to_message_id=p.message_id)
            return
        if p.chat_type != "private":
            log.info("[PAIR] rejected: non-private chat from=%s", p.from_id)
            return
        try:
            ok = self.pairing.verify(arg)
        except gw_auth.PairingLocked:
            # NO reply to an unpaired sender: until the owner is bound,
            # everyone is a stranger (brief: "No answer to strangers").
            # The console is the pairing interface — it shows attempts.
            log.warning("[PAIR] LOCKED — restart the gateway for a fresh "
                        "window (sender=%s)", _mask_tid(p.from_id))
            return
        except gw_auth.PairingDisabled:
            log.info("[PAIR] attempt while already paired (sender=%s)",
                     _mask_tid(p.from_id))
            return
        except gw_auth.PairingError:
            log.warning("[PAIR] failed attempt (sender=%s, %d/%d) — "
                        "code wrong or expired",
                        _mask_tid(p.from_id), self.pairing.failed_attempts,
                        gw_auth.MAX_FAILED_ATTEMPTS)
            return
        if not ok:  # pragma: no cover - verify returns True or raises
            return
        if p.from_id is None:
            return
        self.owner_id = p.from_id
        self.state.set_owner(
            p.from_id,
            _dt.datetime.now().astimezone().isoformat(timespec="seconds"))
        self.state.save()
        log.info("[PAIR] owner bound (telegram id %s)", _mask_tid(p.from_id))
        await self.reply(p.chat_id,
                         "Paired. This Telegram account is now the owner.",
                         reply_to_message_id=p.message_id)


def _mask_tid(tid) -> str:
    """Telegram ids in log lines: last 3 digits only. Logs end up in
    backups; the full id lives in Telegram itself if the owner ever
    really needs it."""
    s = str(tid or "")
    return "…" + s[-3:] if len(s) > 3 else "…"


def _is_stale(p: gw_auth.ParsedUpdate, max_age_s: int) -> bool:
    if p.date is None:
        return False
    return time.time() - p.date > max_age_s


async def announce_start(gw: Gateway, skipped: bool) -> None:
    """Tell the owner that the phone works now, with the settings of the next run.

    skipped: messages that came while the gateway was off were dropped (replay
    protection), which would look like a dead bot without a word about it."""
    if gw.owner_id is None:
        return
    note = "🟢 The Telegram gateway is running."
    if skipped:
        note += "\n⚠️ What you sent while it was off was skipped. Please send it again."
    try:
        text, keyboard = await gw.bridge.picker("setup")
        await gw.reply(gw.owner_id, f"{note}\n\n{text}", reply_markup=keyboard)
        log.info("[STARTUP] start note sent to the owner")
    except (TelegramApiError, HiveUnreachable, HTTPError, OSError) as exc:
        log.warning("[STARTUP] start note failed: %s", exc)


async def recover_orphan_run(gw: Gateway) -> None:
    """Restart with a running run (brief: SECURITY/Operations): check
    run_active against the server, deny persisted open approvals, and ask
    the owner about aborting. Never restart the run automatically."""
    run = gw.state.data.get("active_run")
    # DENY-BEFORE-LATCH (audit 2026-11-03): open approvals must be denied even
    # when the latch was already cleared (adopted mirror), otherwise a second
    # restart leaves them answerable forever.
    if gw.state.data.get("open_approvals"):
        # restart-deny contract (ask mode): a waiting approval must not
        # silently survive the gateway restart — deny it on the engine.
        for _rid, _oa in list(gw.state.data["open_approvals"].items()):
            if (_oa or {}).get("kind") == "ask":
                # A persisted ask question has no safe auto-answer: posting
                # "3" would reach the agent as the literal reply "3". Let the
                # engine's ask timeout decide instead.
                log.warning("[RECOVER] ask question for %s left to timeout",
                            _rid)
                continue
            try:
                _resp = await gw.hive.decide_approval(
                    _rid, "3",
                    decision_id=(_oa or {}).get("decision_id") or "",
                    tool=(_oa or {}).get("tool") or "")
                _code = getattr(_resp, "status_code", 500)
                if _code >= 300:
                    log.warning("[RECOVER] deny for %s answered HTTP %s",
                                _rid, _code)
                else:
                    log.warning("[RECOVER] denied persisted approval for %s",
                                _rid)
            except (HiveUnreachable, OSError) as exc:
                log.warning("[RECOVER] deny failed for %s: %s", _rid, exc)
        gw.state.data["open_approvals"] = {}
        gw.state.save()
    if not run:
        return
    rid = run.get("run_id")
    try:
        j = await gw.hive.journal()
        still_active = (isinstance(j, dict) and bool(j.get("active"))
                        and not j.get("done") and not j.get("aborted")
                        and (not rid or str(j.get("run_id")) == str(rid)))
    except (HiveUnreachable, OSError):
        still_active = True  # assume the worst; do not silently clear
    if not still_active:
        gw.state.set_active_run(None)
        gw.state.save()
        log.info("[RECOVER] orphan run %s is no longer active — cleared",
                 rid)
        return
    log.warning("[RECOVER] orphan run %s still active", rid)
    # ADOPT-AS-MIRROR (audit 2026-11-03): keeping the latch made every phone
    # text answer "busy" forever and the mirror skipped the run as our own,
    # so its result was never relayed. Clear the latch; the mirror task
    # watches the journal and relays the orphan, /stop falls back to the
    # journal run id.
    gw.state.set_active_run(None)
    gw.state.save()
    if gw.owner_id is not None:
        try:
            await gw.reply(
                gw.owner_id,
                f"⚠️ Run {rid} was still active when the gateway "
                "restarted. It keeps running and is mirrored here — /stop aborts it.")
        except TelegramApiError as exc:
            log.error("[RECOVER] notice failed: %s", exc)


async def _dispatch_owner_callback(gw: Gateway, p: gw_auth.ParsedUpdate) -> None:
    """Route an owner callback_query by prefix (commands, newchat, approvals/asks)."""
    data = str(p.text or "")
    if data == "cmdcancel" or data.startswith("cmd:"):
        # /help buttons: a tap runs the COMMAND, never a prompt
        await gw.handle_command_callback(p)
        return
    if not p.callback_id:
        log.info("[DROP] owner callback %s", p.update_id)
        return
    prefix_handlers = (
        ("newchat:", gw.handle_newchat_callback),
        ("appr:", gw.handle_approval_callback),
        ("ask:", gw.handle_approval_callback),
        ("cont:", gw.handle_continue_callback),
        ("usechat:", gw.handle_usechat_callback),
        ("effort:", gw.handle_effort_callback),
        ("mode:", gw.handle_mode_callback),
        ("run:", gw.handle_run_callback),
        ("gate:", gw.handle_gate_callback),
    )
    for prefix, handler in prefix_handlers:
        if data.startswith(prefix):
            await handler(p)
            return
    log.info("[DROP] owner callback %s", p.update_id)


async def process_update(gw: Gateway, raw: dict) -> None:
    p = gw_auth.parse_update(raw)
    if p is None:
        return
    verdict = gw_auth.classify(p, gw.owner_id)
    if verdict == "owner":
        if p.kind != "callback_query" \
                and _is_stale(p, gw.cfg.update_max_age_s):
            # G4 (audit r2): callback `date` is the CARD's send time -
            # taps on cards older than the window were silently dropped
            # (the engine's decision_id already guards replay).
            log.info("[DROP] stale update %s (%s)", p.update_id, p.kind)
            # one note for everything that piled up while the PC was away
            if p.kind == "message" and time.time() - gw.stale_noted_at > 60:
                gw.stale_noted_at = time.time()
                _age_s = max(0, int(time.time() - float(p.date or time.time())))
                await gw.reply(
                    p.chat_id,
                    f"⏰ Dropped a stale message ({_age_s}s old, limit {gw.cfg.update_max_age_s}s) — "
                    "the PC was asleep or offline when you wrote this, so nothing was started. "
                    "Send it again if you still want it.",
                    reply_to_message_id=p.message_id)
            return
        cmd = gw_commands.command_from_message(p)
        if cmd and cmd[0] == "stop":
            # the safety valve is never rate-limited
            await gw.handle_owner_update(p)
            return
        _album_cont = (not cmd and p.kind == "message" and bool(p.image_file_id) and bool(p.media_group_id)
                       and p.media_group_id in gw._albums)
        if not _album_cont and not gw.limiter.allow(str(p.from_id)):
            log.warning("[RATE] owner hit the rate limit (drop)")
            await gw.reply(p.chat_id,
                           "⏳ Rate limit reached — wait a moment.",
                           reply_to_message_id=p.message_id)
            return
        if cmd:
            await gw.handle_owner_update(p)
        elif p.kind == "callback_query":
            await _dispatch_owner_callback(gw, p)
        elif p.kind == "edited_message":
            # audit G9: an edit of a recent text arrives as a NEW update
            # (fresh update_id — dedupe passes) with the ORIGINAL date, so
            # an edit inside the 60 s window would start a second run for
            # text that already ran. Edits never re-run; commands in edits
            # still work (handled above).
            log.info("[DROP] edited_message %s (edits never re-run)",
                     p.update_id)
        else:
            def _spawn_media_task(coro, label: str) -> None:
                _mt = asyncio.create_task(coro)
                _bg = getattr(gw, "_bg_tasks", None)
                if isinstance(_bg, set):
                    _bg.add(_mt)

                def _on_media_done(t: asyncio.Task) -> None:
                    if isinstance(_bg, set):
                        _bg.discard(t)
                    if t.cancelled():
                        return
                    _exc = t.exception()
                    if _exc is not None:
                        log.warning("[%s] media task failed: %s", label, _exc)

                _mt.add_done_callback(_on_media_done)

            # VOICE (1.4 / fixed 2026-10-22): a voice note has NO text — it
            # used to fall into start_owner_run, whose empty-text check
            # returned SILENTLY before the voice handler ever ran (live:
            # "audio sent, nothing happens"). Route it to the voice handler.
            if p.kind == "message" and p.voice_file_id:
                if await gw._voice_in_enabled():
                    _spawn_media_task(gw.handle_voice_note(p), "VOICE")
                else:
                    await gw.reply(p.chat_id,
                                   "Voice notes are off. Enable 'voice_in' in "
                                   "the gateway config to dictate runs.",
                                   reply_to_message_id=p.message_id)
                return
            # MEDIA-DISPATCH (2026-11-02): a photo/document reached
            # start_owner_run directly, which only sees the caption - the
            # image itself stayed empty (`images` is filled by handle_image),
            # so the model answered "I cannot see an image". Route media to
            # its handlers; text keeps the old path.
            if p.kind == "message" and p.image_file_id:
                if p.media_group_id:
                    gw._albums.setdefault(p.media_group_id, [])
                _spawn_media_task(gw.handle_image(p), "IMAGE")
                return
            if p.kind == "message" and p.document_file_id:
                _spawn_media_task(gw.handle_document(p), "DOCUMENT")
                return
            await gw.start_owner_run(p)
        return
    if verdict == "pair_window":
        # Unpaired: the ONLY thing anyone may do here is /pair with the
        # one-time console code. Everything else is silently dropped —
        # no answers to strangers, even before an owner exists.
        if p.is_forwarded or _is_stale(p, gw.cfg.update_max_age_s):
            log.info("[PAIR] dropped (forwarded or stale) from=%s",
                     p.from_id)
            return
        cmd = gw_commands.command_from_message(p)
        if cmd and cmd[0] == "pair":
            log.info("[PAIR] attempt from=%s", p.from_id)
            await gw.handle_owner_update(p)
        elif gw.limiter.should_log_drop(str(p.from_id)):
            log.info("[DROP] %s from=%s (only /pair accepted while "
                     "unpaired)", verdict, p.from_id)
        return
    # everyone else: silent. rate-limited log only, NEVER an answer.
    if gw.limiter.should_log_drop(str(p.from_id)):
        log.info("[DROP] %s from=%s chat_type=%s kind=%s",
                 verdict, p.from_id, p.chat_type, p.kind)


def ensure_enabled(cfg: GatewayConfig) -> None:
    """MASTER SWITCH (fail-closed): the gateway must be turned on
    deliberately, in exactly one of two places, or it refuses to start.
    An attacker gains nothing from a feature that is off by default."""
    if cfg.telegram_enabled:
        return
    env = os.environ.get("HIVEMIND_GATEWAY_ENABLED", "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        log.info("gateway enabled via HIVEMIND_GATEWAY_ENABLED env "
                    "(config telegram_enabled is false)")
        return
    raise StartupError(
        "gateway is DISABLED (fail-closed master switch). Turn it on in "
        "ONE of these places:\n"
        "  1. one-time setup (writes it for you):  start_gateway.bat setup\n"
        "  2. gateway.toml next to the gateway:  telegram_enabled = true\n"
        "  3. environment:  $env:HIVEMIND_GATEWAY_ENABLED = \"1\"\n"
        "Nothing polls Telegram while the switch is off.")


async def _ui_veto_active(gw: Gateway) -> bool:
    """True when the HiveMind settings EXPLICITLY switch the link off
    (telegram_gateway_enabled=false). Key absent = not configured = the
    local master switch decides. Any error reaching the server (offline,
    broken JSON) keeps the gateway up — the runs report engine problems
    readably, the control plane must not flap with them."""
    try:
        s = await gw.hive.settings()
    except (HiveUnreachable, OSError, ValueError):
        return False
    return "telegram_gateway_enabled" in s and not s["telegram_gateway_enabled"]


async def _migrate_cron_to_engine(gw: Gateway) -> None:
    """R8 (2026-11-05): one-time import of legacy gateway cron_jobs into
    the engine's /automations store. Skips silently when there is nothing
    to migrate; keeps the legacy entries on engine-unreachable so a later
    start retries. Never fatal - the phone must still start."""
    jobs = gw.state.data.get("cron_jobs") or []
    if not jobs:
        return
    from hivemind_gateway.cron_proxy import legacy_to_engine
    migrated, skipped, failed = 0, 0, 0
    try:
        for _job in jobs:
            _body = legacy_to_engine(_job)
            if _body is None:
                skipped += 1
                continue
            try:
                await gw.hive.create_automation(_body)
                migrated += 1
            except (HiveUnreachable, HTTPError, OSError):
                failed += 1
    except (HiveUnreachable, OSError) as _mig_exc:
        log.warning("[CRON-MIGRATE] engine unreachable: %s - legacy jobs "
                    "kept, retry on next start", _mig_exc)
        return
    if failed:
        log.warning("[CRON-MIGRATE] %d migrated, %d skipped, %d FAILED - "
                    "legacy jobs kept", migrated, skipped, failed)
        return
    gw.state.data.pop("cron_jobs", None)
    gw.state.save()
    log.info("[CRON-MIGRATE] %d job(s) migrated to the engine, %d skipped",
             migrated, skipped)


async def _mirror_loop(gw: Gateway) -> None:
    """P10: watch the engine journal for UI runs and mirror them to the
    phone (status, approvals relayed as 1/3, steering). Runs next to the
    Telegram poll loop; every error is contained — the mirror must
    never take the gateway down."""
    tick: asyncio.Task | None = None
    try:
        while True:
            if kill_switch_active():
                break
            # P8-lite supervisor heartbeat: the UI's start/stop/status reads
            # this liveness beacon (fire-and-forget, see hive_client). The
            # process birth (FILETIME) lets /gateway/stop verify the pid was
            # not recycled by another process inside the freshness window
            # (deep audit 2026-10-05).
            # C8 (audit 2026-11-03): a single unexpected error in heartbeat or
            # mirror_tick used to kill the whole loop (heartbeat, cron and the
            # approval relay) while the process stayed alive. One bad tick must
            # not take the gateway down.
            try:
                await gw.hive.heartbeat(os.getpid(), {
                    "paired": gw.owner_id is not None,
                    "mode": gw.state.data.get("mode") or "",
                    "restricted": getattr(gw, "phone_restricted", None),
                    "birth": _process_birth(os.getpid()),
                })
                # a result that waits for the network must not stop the heartbeat
                if tick is None or tick.done():
                    tick = asyncio.create_task(gw.bridge.mirror_tick())
                await asyncio.wait({tick}, timeout=15.0)
                if tick.done():
                    tick.result()
            except (HiveUnreachable, OSError, ValueError, TypeError, KeyError,
                    IndexError, RuntimeError, AttributeError, TimeoutError) as _hb_exc:
                log.warning("[HEARTBEAT] tick failed: %s", _hb_exc)
            await asyncio.sleep(5.0)
    finally:
        # a cancelled loop does not cancel the tick it waits for: a tick left
        # running could talk to Telegram after the client was closed
        if tick is not None and not tick.done():
            tick.cancel()
            await asyncio.gather(tick, return_exceptions=True)


async def run() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # LOG-HYGIENE (2026-10-10): the gateway polls every few seconds and
    # httpx logged every poll request - 1.8 MB of supervisor log in two
    # days. Poll lines carry no diagnosis value.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg_path = resolve_config_path(start=os.getcwd())
    cfg = GatewayConfig()
    if cfg_path is not None:
        cfg = load_gateway_config(cfg_path)
        log.info("config loaded from %s", cfg_path)
    ensure_enabled(cfg)
    token = resolve_token()
    acquire_instance_lock()
    state = GatewayState()
    # /gate on|off is the OWNER's voice (2026-10-07): a persisted override
    # on the toml force_approval_gate floor. Without it, /gate off silently
    # degraded phone runs to DENY (the floor re-pinned the gate) while the
    # chat claimed approvals were off - the reported "weird" case.
    if "gate_force" in state.data:
        # FROZEN-DATACLASS (audit 2026-11-03): GatewayConfig is frozen; the
        # old direct assignment raised FrozenInstanceError once the state
        # file actually kept gate_force (state restore now preserves it).
        from dataclasses import replace as _dc_replace
        cfg = _dc_replace(cfg, force_approval_gate=bool(state.data.get("gate_force")))
        log.info("gate force overridden by chat state: %s",
                 cfg.force_approval_gate)
    api = TelegramApi(token)
    gw = Gateway(api, cfg, state)
    mirror_task: asyncio.Task | None = None
    try:
        # R8 (2026-11-05): the ENGINE owns scheduling now. Migrate legacy
        # gateway cron_jobs into the engine's /automations store once, then
        # drop them from the gateway state (the proxy reads only the engine).
        await _migrate_cron_to_engine(gw)
        # 2026-10-05: the startup filter only carries the ENV token — a token
        # from the Credential Manager would never be in the literal scrub
        # list. Feed the RESOLVED token to the same filter (its docstring
        # promised exactly this).
        gw._redaction.add_secret(token)
        gw_render.register_secret(token)

        # audit F3 + version-skew detection: probe the engine once. Not fatal
        # (runs report engine problems readably), but the console should say
        # upfront when nothing is listening — and WHEN THE ENGINE IS TOO OLD
        # to honor the gateway's forced approval gate (gateway_overrides
        # marker missing): in that state the body key would be ignored and
        # phone runs would only be gated by the engine-global toggle.
        try:
            h = await gw.hive.health()
            gw.engine_gate_support = bool(h.get("gateway_overrides"))
            gw.engine_version = str(h.get("version") or "?")
            log.info("[HIVE] engine reachable at %s (gateway_overrides=%s)",
                     cfg.hive_base_url, gw.engine_gate_support)
            if not gw.engine_gate_support:
                log.warning(
                    "[HIVE] ENGINE TOO OLD for the forced approval gate — "
                    "duo_action_approval_enabled from the run body will be "
                    "IGNORED. Update the engine, or switch the toggle on "
                    "globally in the UI (/status shows this too).")
        except (HiveUnreachable, OSError, ValueError) as exc:
            log.warning("[HIVE] engine NOT reachable at startup (%s) — runs "
                        "will report offline until it is up", exc)

        if hasattr(api, "set_my_commands"):
            try:
                await api.set_my_commands(gw_commands.bot_commands_payload())
                log.info("[TG] registered native '/' command menu (%d commands)",
                         len(gw_commands.bot_commands_payload()))
            except (TelegramApiError, OSError) as exc:
                log.warning("[TG] setMyCommands skipped: %s", exc)

        if kill_switch_active():
            log.warning("kill switch active (gateway.disabled or env) — exiting")
            return 0

        if gw.owner_id is None:
            code = gw.pairing.start_window()
            print("=" * 60, file=sys.stderr)
            print("  PAIRING CODE (valid 5 min, one-time):", file=sys.stderr)
            print(f"      {code}", file=sys.stderr)
            print("  Send:  /pair <code>   from your Telegram account",
                  file=sys.stderr)
            print("=" * 60, file=sys.stderr)
        else:
            log.info("owner already bound (%s) — pairing disabled",
                        _mask_tid(gw.owner_id))
            # CHAT-CONTINUITY (2026-11-04): keep the existing phone chat across
            # gateway restarts by default. The old "fresh chat on every restart"
            # reset history/workspace/image context and made continuity tests
            # meaningless. Opt in with
            # HIVEMIND_GATEWAY_FRESH_CHAT_ON_RESTART=1 if a clean chat is wanted.
            _fresh_restart = os.environ.get(
                "HIVEMIND_GATEWAY_FRESH_CHAT_ON_RESTART", "").strip().lower() in (
                    "1", "true", "yes", "on")
            if _fresh_restart:
                try:
                    _nc = await gw.bridge.new_chat()
                    log.info("[STARTUP] fresh chat for the phone: %s", _nc)
                    if "New HiveMind chat" in _nc:
                        await gw.bridge.ms.send_message(
                            "🆕 Fresh chat started (gateway restarted) - the old "
                            "conversation is archived in the UI.")
                    else:
                        log.warning("[STARTUP] fresh chat postponed: %s", _nc)
                except (HiveUnreachable, HTTPError, OSError, TelegramApiError) as _nc_exc:
                    log.warning("[STARTUP] fresh chat failed (non-fatal): %s", _nc_exc)
            else:
                _keep = (state.data.get("tg_chat") or {}).get("hive_chat_id")
                log.info("[STARTUP] keeping phone chat across restart: %s",
                         _keep or "(none yet)")

        # BACKLOG DROP: jump to the newest update, discard everything older.
        try:
            newest = await api.get_updates(offset=-1, timeout_s=0)
        except TelegramApiError as exc:
            log.error("getUpdates failed at startup: %s", exc)
            return 1
        if newest:
            state.set_offset(newest[-1]["update_id"] + 1)
            state.save()
            log.info("backlog dropped: starting at offset %s", state.offset)

        await announce_start(gw, skipped=bool(newest))
        await recover_orphan_run(gw)

        mirror_task = asyncio.create_task(_mirror_loop(gw))

        while True:
            if kill_switch_active():
                log.warning("kill switch activated — stopping")
                break
            # UI VETO (the remote off switch): when the HiveMind settings
            # explicitly carry telegram_gateway_enabled=false, the whole
            # link shuts down from the browser. Key absent = the local
            # master switch decides; server errors keep the gateway up.
            if await _ui_veto_active(gw):
                log.warning("telegram_gateway_enabled=false in "
                            "HiveMind settings — shutting down")
                break
            try:
                updates = await api.get_updates(offset=state.offset,
                                                timeout_s=cfg.long_poll_timeout_s)
            except TelegramApiError as exc:
                if "conflict" in exc.description.lower():
                    # 409 from Telegram: a webhook or a SECOND poller is
                    # active on this token. Retrying forever would just
                    # fight the other poller — fail loudly instead.
                    log.error(
                        "getUpdates CONFLICT: another poller or a webhook "
                        "is active on this bot token. Stop the other "
                        "instance / delete the webhook, then restart. (%s)",
                        exc)
                    return 3
                if exc.retry_after:
                    await asyncio.sleep(exc.retry_after + 1)
                    continue
                log.error("getUpdates failed: %s — retrying in 5s", exc)
                await asyncio.sleep(5)
                continue
            for raw in updates:
                uid = raw.get("update_id")
                if not isinstance(uid, int):
                    continue
                # AT-MOST-ONCE: persist offset BEFORE processing.
                state.set_offset(uid + 1)
                if state.mark_seen(uid):
                    state.save()
                    # POLL-CONTAINMENT (2026-10-22): broadened to Exception.
                    # The narrow list let unlisted types (RuntimeError,
                    # IndexError, JSON decode) kill the POLL TASK while the
                    # process stayed alive - the gateway then consumed
                    # updates silently and replied to nothing (live: voice
                    # note after a /help produced zero reaction, 22.10.).
                    # A dead poll is strictly worse than a logged failure:
                    # log loudly and keep polling.
                    try:
                        await process_update(gw, raw)
                    except Exception as exc:
                        log.error("update %s handling failed: %s: %s",
                                  uid, type(exc).__name__, exc)
    except (KeyboardInterrupt, asyncio.CancelledError):
        log.warning("gateway stopped")
    finally:
        if mirror_task is not None:
            mirror_task.cancel()
        _pending_bg = list(getattr(gw, "_bg_tasks", ()))
        for _bt in _pending_bg:
            _bt.cancel()
        _to_gather = ([mirror_task] if mirror_task is not None else []) + _pending_bg
        if _to_gather:
            await asyncio.gather(*_to_gather, return_exceptions=True)
        await api.close()
        await gw.hive.close()
    return 0


async def perform_token_setup(token: str, store=None) -> str:
    """WP6 setup path: validate the token against Telegram (getMe) and
    store it in the Windows Credential Manager. Returns the bot username
    for the confirmation line. The token is never printed and never
    written to a file. Injectable `store` for tests."""
    token = (token or "").strip()
    if not token:
        raise StartupError("no token entered")
    api = TelegramApi(token)
    try:
        me = await api.get_me()
    finally:
        await api.close()
    username = str(me.get("username") or "?")
    _no_keyring_exc: tuple[type[BaseException], ...] = ()
    if store is None:
        try:
            from importlib import import_module as _import_module
            _keyring = _import_module("keyring")
        except ImportError:
            _venv_py = ".venv\\Scripts\\python.exe" if os.name == "nt" else ".venv/bin/python"
            if sys.platform != "win32":
                raise StartupError(
                    f"keyring is not installed (optional on Linux). Set {TOKEN_ENV_VAR} "
                    "in your environment or systemd service, or install keyring into "
                    f"{_venv_py} (uv pip install --python {_venv_py} keyring)."
                ) from None
            raise StartupError(
                "keyring not installed — install it into the SAME "
                "interpreter that runs the gateway:  python -m pip "
                "install keyring   (project-venv installs, which ship "
                f"without pip:  uv pip install --python {_venv_py} keyring)"
            ) from None
        try:
            _ke = _import_module("keyring.errors")
            _no_keyring_exc = tuple(
                c for c in (getattr(_ke, "NoKeyringError", None),
                            getattr(_ke, "KeyringError", None))
                if isinstance(c, type) and issubclass(c, BaseException)
            )
        except ImportError:
            _no_keyring_exc = ()
        store = _keyring.set_password
    else:
        try:
            from importlib import import_module as _import_module
            _ke = _import_module("keyring.errors")
            _no_keyring_exc = tuple(
                c for c in (getattr(_ke, "NoKeyringError", None),
                            getattr(_ke, "KeyringError", None))
                if isinstance(c, type) and issubclass(c, BaseException)
            )
        except ImportError:
            _no_keyring_exc = ()
    try:
        store("hivemind_gateway", "bot_token", token)
    except _no_keyring_exc as exc:
        raise StartupError(
            f"no system keyring backend available ({exc}) — on headless Linux, "
            f"set {TOKEN_ENV_VAR} in the environment (or systemd service) "
            "instead of using setup-token."
        ) from None
    return username


def _setup_token_cli() -> int:
    import getpass
    _store_name = "Windows Credential Manager" if os.name == "nt" else "system keyring"
    print(f"Telegram bot token setup — validates the token and stores it "
          f"in the {_store_name} (hivemind_gateway / "
          "bot_token). Nothing is written to disk, history or logs.")
    try:
        tok = getpass.getpass("Bot token (input hidden): ")
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled — no token was stored.")
        return 0
    try:
        username = asyncio.run(perform_token_setup(tok))
    except TelegramApiError as exc:
        print(f"setup failed: the token was rejected by Telegram ({exc})",
              file=sys.stderr)
        return 2
    except StartupError as exc:
        print(f"setup failed: {exc}", file=sys.stderr)
        return 2
    from .config import ensure_enabled_config
    try:
        cfg_note = ensure_enabled_config(Path.cwd())
    except OSError as exc:
        cfg_note = f"gateway.toml write failed ({exc}) — enable it manually"
    print(f"OK — token validated and stored. Bot: @{username}")
    print(cfg_note)
    if os.name == "nt":
        print("Start the gateway with start_gateway.bat (double-click) or:")
    else:
        print("Start the gateway with ./start_gateway.sh or:")
    print("  python -m hivemind_gateway.main")
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "setup-token":
        return _setup_token_cli()
    if len(sys.argv) > 1 and sys.argv[1] == "stop":
        print(stop_instance())
        return 0
    try:
        return asyncio.run(run())
    except StartupError as exc:
        print(f"startup error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("gateway stopped (Ctrl+C)", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())
