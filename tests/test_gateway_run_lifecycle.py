# -*- coding: utf-8 -*-
"""Behavior tests for the Telegram gateway lifecycle (hivemind_gateway/main.py) and
for the per-chat workspace isolation of /workspace (hivemind_gateway/bridge_commands.py).

main.run() owns two clients - the Telegram API and the engine (HiveMind) client
behind gw.hive - and has several ways out of the poll loop: kill switch at startup
(0), getUpdates failure at startup (1), a 409 poll conflict (3), keyboard interrupt
or task cancellation (0), the UI veto (0) and the regular loop exit (0). Every exit
must close BOTH clients exactly once and cancel the mirror task; offsets are
persisted before an update is handled (at-most-once).

/workspace writes the folder into the chat meta of the chat that is currently
targeted - pinned, followed-UI or the plain [TG] chat - and never copies pinned /
followed bookkeeping into the persisted [TG] mapping.

Offline: Telegram, engine, state and the instance lock are fakes patched on
hivemind_gateway.main; nothing is sent and no file is written.

Run: python tests/test_gateway_run_lifecycle.py
"""
from __future__ import annotations

import asyncio
import contextlib
import io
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

import hivemind_gateway.main as gm  # noqa: E402
from hivemind_gateway.bridge import RunBridge  # noqa: E402
from hivemind_gateway.config import GatewayConfig  # noqa: E402
from hivemind_gateway.hive_client import HiveUnreachable  # noqa: E402
from hivemind_gateway.telegram_api import TelegramApiError  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


# ── 1. main.run() exits ────────────────────────────────────────────────────────────────────
class _Api:
    """Telegram API fake: get_updates replays `script` (the last entry repeats)."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0
        self.closed = 0

    async def get_updates(self, offset=None, timeout_s=0):
        await asyncio.sleep(0)            # let the mirror task start like a real poll would
        self.calls += 1
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, BaseException):
            raise item
        return item

    async def close(self):
        self.closed += 1


class _Hive:
    def __init__(self):
        self.closed = 0

    async def close(self):
        self.closed += 1

    async def health(self):
        return {"gateway_overrides": True, "version": "test"}


class _State:
    def __init__(self, data=None):
        self.data = data if data is not None else {}
        self.offset = 0
        self.saves = 0

    def set_offset(self, value):
        self.offset = value

    def save(self):
        self.saves += 1

    def mark_seen(self, uid):
        return True


class _Gateway:
    instances: list = []

    def __init__(self, api, cfg, state, *, owner_id=5):
        self.api, self.cfg, self.state = api, cfg, state
        self.hive = _Hive()
        self.owner_id = owner_id
        self.replies = []
        self.pairing = SimpleNamespace(start_window=lambda: "PAIR-CODE")
        self.bridge = SimpleNamespace(
            new_chat=self._new_chat, picker=self._picker,
            ms=SimpleNamespace(send_message=self._send_message))
        self._redaction = SimpleNamespace(add_secret=lambda secret: None)
        self._bg_tasks = set()
        self.engine_gate_support = None
        _Gateway.instances.append(self)

    async def _new_chat(self):
        return "New HiveMind chat"

    async def _picker(self, name):
        return f"<{name} card>", {"inline_keyboard": []}

    async def _send_message(self, text):
        return {"message_id": 1}

    async def reply(self, chat_id, text, **kwargs):
        self.replies.append(text)
        return {"message_id": 1}


async def _nothing(*args, **kwargs):
    return None


class _AsyncioProxy:
    """Delegates to the real asyncio module, only sleep() becomes a recorded no-op."""

    def __init__(self):
        self.slept: list = []

    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def sleep(self, delay):
        self.slept.append(delay)


def _run(script, *, kill_switch=None, veto=False, owner_id=5, on_update=None, slow_asyncio=None):
    """Drive gm.run() with every external dependency faked.

    kill_switch: callable -> bool (polled at startup and once per loop iteration);
    None = kill switch active from the start.
    """
    api = _Api(script)
    state = _State()
    ks = kill_switch or (lambda: True)
    _Gateway.instances = []
    handled = []
    mirror = {"started": 0, "cancelled": 0}

    async def _mirror_loop(gw):
        mirror["started"] += 1
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            mirror["cancelled"] += 1
            raise

    async def _process_update(gw, raw):
        handled.append(raw)
        if on_update is not None:
            on_update()

    async def _veto(gw):
        return veto

    err = io.StringIO()
    with contextlib.ExitStack() as stack:
        for name, value in (
            ("resolve_config_path", lambda start=None: None),
            ("ensure_enabled", lambda cfg: None),
            ("resolve_token", lambda: "TEST-TOKEN"),
            ("acquire_instance_lock", lambda: None),
            ("GatewayState", lambda: state),
            ("TelegramApi", lambda token: api),
            ("Gateway", lambda a, cfg, st: _Gateway(a, cfg, st, owner_id=owner_id)),
            ("_migrate_cron_to_engine", _nothing),
            ("recover_orphan_run", _nothing),
            ("_ui_veto_active", _veto),
            ("kill_switch_active", ks),
            ("process_update", _process_update),
            ("_mirror_loop", _mirror_loop),
        ):
            stack.enter_context(mock.patch.object(gm, name, value))
        stack.enter_context(mock.patch.object(gm.gw_render, "register_secret", lambda token: None))
        if slow_asyncio is not None:
            stack.enter_context(mock.patch.object(gm, "asyncio", slow_asyncio))
        stack.enter_context(contextlib.redirect_stderr(err))
        code = asyncio.run(gm.run())
    assert len(_Gateway.instances) == 1
    return SimpleNamespace(code=code, api=api, state=state, gw=_Gateway.instances[0],
                           handled=handled, mirror=mirror, stderr=err.getvalue())


def _both_closed(r):
    return r.api.closed == 1 and r.gw.hive.closed == 1


_OFF = lambda: False  # noqa: E731  (kill switch off)

# startup kill switch: exit 0 before the first poll, both clients closed once
_r = _run([[]])
check("1a kill switch at startup returns 0", _r.code == 0)
check("1b startup exit closes the Telegram client once", _r.api.closed == 1)
check("1c startup exit closes the engine client once", _r.gw.hive.closed == 1)
check("1d startup exit never polls Telegram", _r.api.calls == 0)
check("1e engine probe ran before the exit (gate support recorded)",
      _r.gw.engine_gate_support is True)

# getUpdates failure at startup: exit 1
_r = _run([TelegramApiError("getUpdates", "Network error")], kill_switch=_OFF)
check("2a startup getUpdates failure returns 1", _r.code == 1)
check("2b exit 1 closes both clients once", _both_closed(_r))

# 409 conflict in the poll loop: exit 3, mirror task cancelled
_conflict = TelegramApiError("getUpdates", "Conflict: terminated by other getUpdates request")
_r = _run([[], _conflict], kill_switch=_OFF)
check("3a getUpdates conflict returns 3", _r.code == 3)
check("3b exit 3 closes both clients once", _both_closed(_r))
check("3c exit 3 cancels the running mirror task",
      _r.mirror["started"] == 1 and _r.mirror["cancelled"] == 1)

# keyboard interrupt / task cancellation: logged as "stopped", exit 0
for _label, _exc in (("4a", KeyboardInterrupt()), ("4b", asyncio.CancelledError())):
    _r = _run([_exc], kill_switch=_OFF)
    check(f"{_label} {type(_exc).__name__} returns 0 and closes both clients",
          _r.code == 0 and _both_closed(_r))

# retry_after: the loop sleeps and keeps polling instead of exiting
_px = _AsyncioProxy()
_r = _run([[], TelegramApiError("getUpdates", "Too Many Requests", retry_after=7), KeyboardInterrupt()],
          kill_switch=_OFF, slow_asyncio=_px)
check("4c retry_after sleeps retry_after+1 and keeps polling",
      _px.slept == [8] and _r.code == 0 and _r.api.calls == 3)

# regular loop exit: the kill switch flips after one handled update
_ks = {"on": False}


def _flip():
    _ks["on"] = True


_r = _run([[], [{"update_id": 41}]], kill_switch=lambda: _ks["on"], on_update=_flip)
check("5a regular loop exit returns 0", _r.code == 0)
check("5b update is handled exactly once", _r.handled == [{"update_id": 41}])
check("5c offset is persisted past the handled update", _r.state.offset == 42)
check("5d regular exit closes both clients and cancels the mirror task",
      _both_closed(_r) and _r.mirror["cancelled"] == 1)

# UI veto: telegram_gateway_enabled=false shuts the gateway down with exit 0
_r = _run([[]], kill_switch=_OFF, veto=True)
check("6 UI veto returns 0, handles nothing and closes both clients",
      _r.code == 0 and _both_closed(_r) and _r.handled == [])

# every start tells a known owner once, with the current settings
_r = _run([[], KeyboardInterrupt()], kill_switch=_OFF)
check("7 a start is announced once, without a word about skipped messages",
      len(_r.gw.replies) == 1 and "is running" in _r.gw.replies[0]
      and "<setup card>" in _r.gw.replies[0] and "skipped" not in _r.gw.replies[0], str(_r.gw.replies))

# backlog drop: the start note says so, offset starts behind the backlog
_r = _run([[{"update_id": 100}], KeyboardInterrupt()], kill_switch=_OFF)
check("7a the start note names the skipped backlog, in the same message",
      len(_r.gw.replies) == 1 and "skipped" in _r.gw.replies[0], str(_r.gw.replies))
check("7b backlog offset is set behind the newest backlog update", _r.state.offset == 101)
check("7c backlog update itself is not handled (replay protection)", _r.handled == [])

# pairing window when no owner is bound
_r = _run([[], KeyboardInterrupt()], kill_switch=_OFF, owner_id=None)
check("8a unbound owner starts the pairing window (code printed to stderr)",
      "PAIR-CODE" in _r.stderr and "/pair <code>" in _r.stderr)
check("8b pairing path closes both clients", _both_closed(_r))
check("8c nobody is written to before pairing", _r.gw.replies == [])


# ── 2. /workspace: pinned / followed / plain [TG] isolation ───────────────────────────────
class _Resp:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body if body is not None else {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise HiveUnreachable(f"HTTP {self.status_code}")


class _HiveFake:
    def __init__(self, *, workspace="", rev=7, put_results=None, chats=None, placeholder=None):
        self.workspace = workspace
        self.rev = rev
        self.meta_puts = []            # (chat_id, payload)
        self.put_results = list(put_results or [])
        self.chats = chats or []
        self.placeholder = placeholder

    async def get_chat(self, chat_id):
        return _Resp(200, {"id": chat_id, "rev": self.rev, "workspace": self.workspace,
                           "messages": []})

    async def put_chat_meta(self, chat_id, fields):
        self.meta_puts.append((chat_id, dict(fields)))
        return self.put_results.pop(0) if self.put_results else _Resp(200, {"ok": True})

    async def get_chats(self):
        return self.chats

    async def placeholder_status(self):
        return self.placeholder if self.placeholder is not None else {"path": "default_workspace"}

    async def create_chat(self, title):
        raise AssertionError("workspace_text must not create a chat here")


class _Ms:
    owner_id = 5


def _bridge(state, hive):
    return RunBridge(hive, state, GatewayConfig(), _Ms())


_with = tempfile.TemporaryDirectory(prefix="hm_gw_run_ws_")
_ws_dir = Path(_with.name) / "project"
_ws_dir.mkdir()
_ws = str(_ws_dir)

# plain [TG] chat: the workspace lands in the [TG] mapping and is saved
_st = _State({"tg_chat": {"hive_chat_id": "tg-1", "last_active_ts": 0}})
_hv = _HiveFake()
_br = _bridge(_st, _hv)
_out = asyncio.run(_br.workspace_text(_ws))
check("9a plain [TG] chat: success text with the short path",
      _out.startswith("📁 Workspace (Telegram) set:"), _out[:80])
check("9b plain [TG] chat: PUT goes to the [TG] chat with the current rev",
      _hv.meta_puts == [("tg-1", {"workspace": _ws, "base_rev": 7})])
check("9c plain [TG] chat: workspace is persisted in tg_chat",
      _st.data["tg_chat"].get("workspace") == _ws and _st.saves >= 1)
check("9d plain [TG] chat: last_active_ts is bumped before the write",
      _st.data["tg_chat"]["last_active_ts"] > 0)
check("9e plain [TG] chat: mapping stays a plain mapping (no pin/follow keys)",
      not {"pinned", "followed"} & set(_st.data["tg_chat"]))

# reset to default clears the persisted workspace again
_out = asyncio.run(_br.workspace_text("default"))
check("10a reset PUTs an empty workspace",
      _hv.meta_puts[-1] == ("tg-1", {"workspace": "", "base_rev": 7}))
check("10b reset clears the persisted [TG] workspace",
      "workspace" not in _st.data["tg_chat"] and "reset to default_workspace" in _out)

# pinned chat: the write targets the pinned chat, the [TG] mapping is never touched
_st = _State({"tg_chat": {"hive_chat_id": "tg-1"},
              "pinned_chat": {"hive_chat_id": "pin-1", "title": "UI chat"}})
_hv = _HiveFake()
_out = asyncio.run(_bridge(_st, _hv).workspace_text(_ws))
check("11a pinned chat: PUT targets the pinned chat",
      _hv.meta_puts == [("pin-1", {"workspace": _ws, "base_rev": 7})])
check("11b pinned chat: no state write at all", _st.saves == 0)
check("11c pinned chat: [TG] mapping is unchanged",
      _st.data["tg_chat"] == {"hive_chat_id": "tg-1"})
check("11d pinned chat: pin record is not extended with a workspace key",
      _st.data["pinned_chat"] == {"hive_chat_id": "pin-1", "title": "UI chat"})

# followed UI chat: only followed_chat is remembered, never written into tg_chat
_st = _State({"tg_chat": {"hive_chat_id": "tg-1", "last_active_ts": 0}, "followed_chat": "ui-1"})
_hv = _HiveFake(chats=[{"id": "ui-1", "title": "UI chat", "msg_count": 3, "updated_at": time.time()}])
_out = asyncio.run(_bridge(_st, _hv).workspace_text(_ws))
check("12a followed chat: PUT targets the fresh UI chat",
      _hv.meta_puts == [("ui-1", {"workspace": _ws, "base_rev": 7})])
check("12b followed chat: nothing else is persisted",
      _st.data.get("followed_chat") == "ui-1" and _st.saves == 0)
check("12c followed chat: [TG] mapping keeps its id and gains no workspace/pin keys",
      _st.data["tg_chat"] == {"hive_chat_id": "tg-1", "last_active_ts": 0})

# 409 twice: HiveUnreachable, no workspace persisted
_st = _State({"tg_chat": {"hive_chat_id": "tg-1"}})
_hv = _HiveFake(put_results=[_Resp(409, {"rev": 9}), _Resp(409, {"rev": 10})])
_br = _bridge(_st, _hv)
try:
    asyncio.run(_br.workspace_text(_ws))
    _raised = False
except HiveUnreachable:
    _raised = True
check("13a two 409s raise HiveUnreachable", _raised)
check("13b two 409s: both attempts carry the server revs",
      [p["base_rev"] for _, p in _hv.meta_puts] == [7, 9])
check("13c failed write persists no workspace", "workspace" not in _st.data["tg_chat"])

# query: the label of the chat the [TG] mapping points at (the engine chat meta wins)
_st = _State({"tg_chat": {"hive_chat_id": "tg-1"}})
_hv = _HiveFake(workspace="D:/ws/alpha")
_out = asyncio.run(_bridge(_st, _hv).workspace_text(""))
check("14a query shows the workspace stored on the chat", "D:/ws/alpha" in _out, _out[:90])
# a stale [TG] workspace key never overrides a workspace the chat carries now
_st = _State({"tg_chat": {"hive_chat_id": "tg-1", "workspace": "D:/old/value"}})
_out = asyncio.run(_bridge(_st, _HiveFake(workspace="D:/ws/alpha")).workspace_text(""))
check("14a2 chat meta beats a stale [TG] workspace key",
      "D:/ws/alpha" in _out and "D:/old/value" not in _out, _out[:90])
# only when the chat meta is empty does the [TG] key decide
_st = _State({"tg_chat": {"hive_chat_id": "tg-1", "workspace": "D:/ws/legacy"}})
_out = asyncio.run(_bridge(_st, _HiveFake()).workspace_text(""))
check("14a3 empty chat meta falls back to the [TG] workspace key",
      "D:/ws/legacy" in _out, _out[:90])

_out = asyncio.run(_bridge(_State(), _HiveFake()).workspace_text(""))
check("14b query without a chat shows the placeholder label",
      "default_workspace (placeholder)" in _out, _out[:90])
_out = asyncio.run(_bridge(_State(), _HiveFake(placeholder={})).workspace_text(""))
check("14c query with an engine without placeholder info shows 'not set'",
      "not set (engine default)" in _out, _out[:90])

# validation short-circuits before any PUT / state write
_st = _State({"tg_chat": {"hive_chat_id": "tg-1"}})
_hv = _HiveFake()
_br = _bridge(_st, _hv)
_missing = asyncio.run(_br.workspace_text(str(_ws_dir / "does_not_exist")))
check("15a missing path is refused before any PUT",
      "Path does not exist" in _missing and _hv.meta_puts == [] and _st.saves == 0)
_file = _ws_dir / "a.txt"
_file.write_text("x", encoding="utf-8")
_not_dir = asyncio.run(_br.workspace_text(str(_file)))
check("15b a file is refused as 'not a folder'", "not a folder" in _not_dir and _hv.meta_puts == [])
_drive = asyncio.run(_br.workspace_text(_ws_dir.anchor))     # "C:\\" / "/"
check("15c a drive / filesystem root is refused", "Drive root" in _drive and _hv.meta_puts == [])

_with.cleanup()

sys.exit(h.finish("gateway_run_lifecycle"))
