# -*- coding: utf-8 -*-
"""Gateway WP2: command wiring + restart recovery at the Gateway level.

FakeApi records calls; the real HiveClient is swapped for a FakeHive.
Covers: /new, /stop, /status, /verbose, text-length limit, rate limit
with the /stop exemption, orphan-run recovery (still active -> owner
notice; finished -> cleared).
"""
import asyncio
import json
import sys
import tempfile
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass

from hivemind_gateway.bridge import RunBridge
from hivemind_gateway.config import GatewayConfig
from hivemind_gateway.main import Gateway, process_update, recover_orphan_run
from hivemind_gateway.state import GatewayState

from tests._harness import Harness  # noqa: E402

h = Harness(style="counts")
check = h.check


OWNER = 111


class FakeResponse:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body or {}

    def json(self):
        return self._body

    def raise_for_status(self):
        pass


class FakeApi:
    def __init__(self):
        self.sent = []       # (chat_id, text)
        self.edits = []
        self.docs = []

    async def send_message(self, chat_id, text, reply_to_message_id=None,
                           disable_web_page_preview=True,
                           parse_mode=None, reply_markup=None):
        self.sent.append((str(chat_id), text))
        return {"message_id": 500 + len(self.sent)}

    async def edit_message_text(self, chat_id, message_id, text):
        self.edits.append((str(chat_id), message_id, text))
        return {"ok": True}

    async def send_document(self, chat_id, data, filename, caption=None,
                            reply_to_message_id=None):
        self.docs.append((str(chat_id), filename))
        return {"ok": True}

    async def answer_callback_query(self, callback_query_id, text=None):
        if not hasattr(self, "callback_answers"):
            self.callback_answers = []
        self.callback_answers.append((callback_query_id, text))
        return {"ok": True}


class FakeHive:
    def __init__(self):
        self.created = []
        self.journal_body = {"active": False}
        self.aborts = []
        self.workspace = ""

    async def create_chat(self, title):
        self.created.append(title)
        return {"ok": True, "id": f"chat{len(self.created)}", "rev": 1,
                "chat": {"created_at": "2026-10-05T12:00:00"}}

    async def journal(self, run_id="", after=0):
        return dict(self.journal_body)

    async def decide_approval(self, run_id, answer, decision_id="",
                              tool=""):
        if not hasattr(self, "denied"):
            self.denied = []
        self.denied.append((run_id, answer))
        return FakeResponse(200, {"ok": True})

    async def abort_run(self, run_id):
        self.aborts.append(run_id)
        return FakeResponse(200, {"ok": True})

    async def settings(self):
        return {}

    async def get_models(self):
        return {"models": ["m-one", "m-two", "m-three"], "profiles": []}

    async def get_chats(self):
        return []

    async def get_chat(self, chat_id):
        return FakeResponse(200, {"workspace": self.workspace})


class FakeBridge(RunBridge):
    """Bridge stub: records requested runs, sends nothing."""

    async def start_text_run(self, q, **kwargs):   # from_voice=... is new
        if not hasattr(self, "runs"):
            self.runs = []
        self.runs.append(q)
        return None

    async def mirror_send(self, text):
        if not hasattr(self, "mirrored"):
            self.mirrored = []
        self.mirrored.append(text)
        return "🧭 test"

    async def approval_callback(self, callback_id, data):
        if not hasattr(self, "callbacks"):
            self.callbacks = []
        self.callbacks.append((callback_id, data))
        return "ok"


def _gw(tmp_name):
    tmp = Path(tempfile.mkdtemp(prefix=tmp_name))
    st = GatewayState(tmp / "gateway_state.json")
    api = FakeApi()
    gw = Gateway(api, GatewayConfig(), st)
    gw.hive = FakeHive()
    gw.bridge = FakeBridge(gw.hive, st, gw.cfg, gw)
    gw.bridge.runs = []
    gw.owner_id = OWNER
    return gw, st, api


def _msg(text, uid=1):
    import time as _t
    return {
        "update_id": uid,
        "message": {
            "message_id": 10 + uid,
            "from": {"id": OWNER, "is_bot": False},
            "chat": {"id": OWNER, "type": "private"},
            "text": text,
            "date": int(_t.time()) - 5,
        },
    }


def _p(text, uid=1):
    from hivemind_gateway.auth import parse_update
    return parse_update(_msg(text, uid))


# ── /new ────────────────────────────────────────────────────────────────
async def t_new():
    gw, st, api = _gw("gwcmd_new_")
    await gw.handle_owner_update(_p("/new"))
    check("/new creates chat [TG]", gw.hive.created
          and gw.hive.created[0].startswith("[TG]"))
    check("/new persists mapping",
          st.data["tg_chat"]["hive_chat_id"] == "chat1")
    check("/new replies", any("New HiveMind chat" in t
                              for _, t in api.sent))

# ── /status + /verbose ──────────────────────────────────────────────────
async def t_status_verbose():
    gw, st, api = _gw("gwcmd_sv_")
    await gw.handle_owner_update(_p("/status", 2))
    check("/status shows chat", any("workspace:" in t
                                    for _, t in api.sent))
    st.data["tg_chat"] = {"hive_chat_id": "c9", "created_at": ""}
    api.sent.clear()
    await gw.handle_owner_update(_p("/status", 3))
    check("/status shows mapping", any("c9" in t for _, t in api.sent))
    await gw.handle_owner_update(_p("/verbose", 4))
    check("/verbose toggles on", st.data["verbose"] is True
          and gw.bridge.verbose is True)
    await gw.handle_owner_update(_p("/verbose", 5))
    check("/verbose toggles off", st.data["verbose"] is False)

# ── text -> run, length limit ───────────────────────────────────────────
async def t_run_route():
    gw, st, api = _gw("gwcmd_run_")
    await process_update(gw, _msg("Hallo Lauf", 6))
    await asyncio.sleep(0)  # G2: the run executes as a task - yield to it
    check("plain text routed to bridge",
          gw.bridge.runs == ["Hallo Lauf"])
    long = "x" * (gw.cfg.max_text_chars + 1)
    api.sent.clear()
    await process_update(gw, _msg(long, 7))
    check("overlong text rejected", any("too long" in t for _, t in api.sent))
    await asyncio.sleep(0)  # let the first run task finish
    check("overlong text did not run",
          gw.bridge.runs == ["Hallo Lauf"])

# ── rate limit + /stop exemption ────────────────────────────────────────
async def t_rate_limit():
    gw, st, api = _gw("gwcmd_rate_")
    for _ in range(gw.cfg.rate_limit_per_min):
        gw.limiter.allow(str(OWNER))
    await process_update(gw, _msg("Hallo", 8))
    check("rate-limited message dropped with note",
          any("Rate limit" in t for _, t in api.sent))
    check("rate-limited text did not run", gw.bridge.runs == [])
    st.data["active_run"] = {"run_id": "r1", "chat_id": "c1"}
    await process_update(gw, _msg("/stop", 9))
    check("/stop exempt from rate limit", gw.hive.aborts == ["r1"])

# ── orphan recovery ─────────────────────────────────────────────────────
async def t_recover():
    gw, st, api = _gw("gwcmd_rec_")
    check("no orphan -> no-op", await recover_orphan_run(gw) is None)

    st.data["active_run"] = {"run_id": "orph-1", "chat_id": "c1"}
    gw.hive.journal_body = {"active": True, "run_id": "orph-1",
                            "done": False, "aborted": False, "ts": 1.0}
    await recover_orphan_run(gw)
    check("still-active orphan adopted as mirror (latch cleared)",
          st.data.get("active_run") is None)
    check("owner warned about orphan",
          any("orph-1" in t and "stop" in t.lower() for _, t in api.sent))

    st.data["open_approvals"] = {"n1": {"x": 1}}
    gw.hive.journal_body = {"active": True, "run_id": "orph-1",
                            "done": True, "aborted": False, "ts": 1.0}
    await recover_orphan_run(gw)
    check("finished orphan cleared", st.data["active_run"] is None)
    check("open approvals denied at recovery",
          st.data["open_approvals"] == {})


# ── pair_window flow (integration: the path a real unpaired run hits) ──
async def t_pair_flow():
    gw, st, api = _gw("gwcmd_pair_")
    gw.owner_id = None                      # UNPAIRED — the real first start
    code = gw.pairing.start_window()

    # a non-pair message while unpaired: silently dropped, no answer
    await process_update(gw, _msg("hello bot", 20))
    check("unpaired non-pair dropped silently", api.sent == [])

    # /pair with the console code -> owner bound, pairing disabled
    await process_update(gw, _msg(f"/pair {code}", 21))
    check("pair_window /pair binds owner", gw.owner_id == OWNER)
    check("owner persisted in state", st.owner_telegram_id == OWNER)
    check("pairing disabled after success", gw.pairing.enabled is False)
    check("confirmation sent", any("Paired" in t for _, t in api.sent))

    # /pair again after binding: answered, nothing changes
    await process_update(gw, _msg("/pair WHATEVER", 22))
    check("post-pair /pair harmless", gw.owner_id == OWNER
          and any("Already paired" in t for _, t in api.sent))

    # wrong code from an unpaired gateway: attempt counts, NO answer goes
    # out (brief: no answer to strangers — even in the pair window)
    gw2, st2, api2 = _gw("gwcmd_pair2_")
    gw2.owner_id = None
    gw2.pairing.start_window()
    await process_update(gw2, _msg("/pair WRONGCODE1", 23))
    check("wrong code stays SILENT", api2.sent == [])
    check("wrong code counted", gw2.pairing.failed_attempts == 1)
    check("still unpaired", gw2.owner_id is None)


# ── instance lock: dead pid, recycled pid (realrun bug #3), live pid ───
async def t_lock():
    import os
    import hivemind_gateway.state as S
    import hivemind_gateway.main as M
    tmp = Path(tempfile.mkdtemp(prefix="gwcmd_lock_"))
    lock = tmp / "gateway.lock"
    orig_home = S.state_home
    S.state_home = lambda: tmp  # type: ignore[assignment]
    try:
        M.acquire_instance_lock()
        try:
            M.acquire_instance_lock()
            check("double start refused", False)
        except M.StartupError:
            check("double start refused", True)

        # dead pid -> stale -> silently replaced
        lock.write_text('{"pid": 999999999, "birth": 1}', encoding="utf-8")
        M.acquire_instance_lock()
        check("dead-pid lock replaced", True)

        # THE realrun bug: pid belongs to a LIVE but DIFFERENT process
        # (recycled pid) -> must NOT count as "gateway still running"
        live_pid = os.getpid()
        real_birth = M._process_birth(live_pid)
        assert real_birth is not None
        lock.write_text(
            f'{{"pid": {live_pid}, "birth": {real_birth - 1000}}}',
            encoding="utf-8")
        M.acquire_instance_lock()
        check("recycled-pid lock replaced", True)

        # same pid AND same birth -> a real other gateway -> refused
        lock.write_text(
            f'{{"pid": {live_pid}, "birth": {real_birth}}}',
            encoding="utf-8")
        try:
            M.acquire_instance_lock()
            check("matching live lock refused", False)
        except M.StartupError:
            check("matching live lock refused", True)

        # legacy plain-text lock (old format) -> stale -> replaced
        lock.write_text("12345", encoding="utf-8")
        M.acquire_instance_lock()
        check("legacy lock format replaced", True)

        # realrun bug #5: a TERMINATED process whose handle the parent
        # still holds stays openable via OpenProcess — tasklist lists
        # nothing, the old probe said "alive". Reproduced with a real
        # exited child: Popen keeps its handle, the pid must count as dead.
        import subprocess as sp
        child = sp.Popen([sys.executable, "-c", "pass"])
        child.wait()
        check("exited child with open handle counts as DEAD",
              M._pid_alive(child.pid) is False)
        lock.write_text(
            f'{{"pid": {child.pid}, "birth": 1}}', encoding="utf-8")
        M.acquire_instance_lock()
        check("terminated-child lock replaced", True)

        # Windows can deny DeleteFile while a scanner/handle holds the old
        # lock, even though renaming it works. The old code swallowed that
        # and reported "taken concurrently" forever. The stale lock must be
        # moved aside and a fresh one created.
        lock.write_text('{"pid": 999999999, "birth": 1}', encoding="utf-8")
        orig_unlink = Path.unlink

        def _deny_stale_unlink(self, *a, **kw):
            if self.name == "gateway.lock":
                raise PermissionError(13, "in use", str(self))
            return orig_unlink(self, *a, **kw)

        with mock.patch.object(Path, "unlink", _deny_stale_unlink):
            M.acquire_instance_lock()
        try:
            _rec = json.loads(lock.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _rec = {}
        check("stale lock with denied delete is moved aside and replaced",
              _rec.get("pid") == os.getpid()
              and not list(tmp.glob("gateway.lock.stale-*")),
              f"rec={_rec!r} leftovers={[p.name for p in tmp.glob('gateway.lock.stale-*')]}")

        # If neither delete nor rename works, the error must name the stale
        # lock problem instead of blaming a concurrent start.
        lock.write_text('{"pid": 999999999, "birth": 1}', encoding="utf-8")
        with mock.patch.object(Path, "unlink",
                               side_effect=PermissionError(13, "in use")), \
                mock.patch.object(Path, "rename",
                                  side_effect=PermissionError(13, "in use")):
            try:
                M.acquire_instance_lock()
                check("undeletable stale lock gives a clear error", False)
            except M.StartupError as exc:
                _msg = str(exc).lower()
                check("undeletable stale lock gives a clear error",
                      "stale gateway lock" in _msg
                      and "taken concurrently" not in _msg, repr(str(exc)))
    finally:
        S.state_home = orig_home  # type: ignore[assignment]
        if lock.exists():
            lock.unlink()


# ── UI veto semantics (N6): remote off switch, fail-safe on errors ─────
async def t_ui_veto():
    import hivemind_gateway.main as M

    class Gw:
        def __init__(self, hive):
            self.hive = hive

    class Hive:
        def __init__(self, body=None, boom=None):
            self.body = body
            self.boom = boom

        async def settings(self):
            if self.boom is not None:
                raise self.boom
            return self.body

    check("veto: key false shuts down",
          await M._ui_veto_active(Gw(Hive({"telegram_gateway_enabled": False}))) is True)
    check("veto: key true does NOT shut down",
          await M._ui_veto_active(Gw(Hive({"telegram_gateway_enabled": True}))) is False)
    check("veto: key ABSENT does not shut down (local switch rules)",
          await M._ui_veto_active(Gw(Hive({}))) is False)
    check("veto: engine offline keeps gateway up",
          await M._ui_veto_active(Gw(Hive(boom=M.HiveUnreachable("down")))) is False)
    check("veto: broken JSON keeps gateway up",
          await M._ui_veto_active(Gw(Hive(boom=ValueError("bad json")))) is False)

    # the UI can never OVERRIDE a locally disabled gateway (already
    # covered in the config suite; repeated here as the contract pair)
    from hivemind_gateway.config import GatewayConfig
    try:
        M.ensure_enabled(GatewayConfig())
        check("veto pair: local OFF stays OFF regardless of UI", False)
    except M.StartupError:
        check("veto pair: local OFF stays OFF regardless of UI", True)

    # N7: loopback client must ignore proxy environment variables
    from hivemind_gateway.hive_client import HiveClient
    hc = HiveClient("http://127.0.0.1:8001")
    check("hive client ignores proxy env (trust_env=False)",
          hc._client.trust_env is False)
    await hc.close()


# ── audit G8: mirror intercept beats a pending /setModel flow ──────────
async def t_g8_order():
    import time as _t
    gw, st, api = _gw("gwcmd_g8_")
    st.data["pending_setup"] = {"model": "m", "agentic": False,
                                "ts": _t.time()}
    gw.bridge._mirror()["run_id"] = "ui-x"
    await process_update(gw, _msg("1", 30))
    check("G8: open approval card beats pending setup",
          getattr(gw.bridge, "mirrored", []) == ["1"]
          and st.data.get("pending_setup") is not None)


# ── audit G9: an edited message never re-runs ──────────────────────────
async def t_g9_edits():
    gw, st, api = _gw("gwcmd_g9_")

    def _edit(text, uid):
        m = _msg(text, uid)
        m["edited_message"] = m.pop("message")
        return m

    await process_update(gw, _edit("zweiter Lauf", 40))
    check("G9: edited text starts no second run", gw.bridge.runs == [])
    await process_update(gw, _msg("echter Lauf", 41))
    await asyncio.sleep(0)  # G2: yield to the run task
    check("G9: normal text still starts a run",
          gw.bridge.runs == ["echter Lauf"])


# /help: a real instruction list, not a whitelist dump
async def t_help():
    gw, st, api = _gw("gwcmd_help_")
    await gw.handle_owner_update(_p("/help", 50))
    text = next((t for _, t in api.sent if "quick guide" in t), "")
    check("/help: instruction list title", bool(text))
    # help rewrite: restrict wording + new commands (/purge /shutdown,
    # /gate, free-text ask answers)
    for needle in ("/stop", "/mode auto", "/setModel", "/workspace",
                   "restricted by default", "1 (allow once)",
                   "/purge", "/shutdown", "/gate off", "free text"):
        check(f"/help: mentions {needle[:24]!r}", needle in text)


# setup-token: validate via getMe, store via injectable store
async def t_setup_token():
    import hivemind_gateway.main as M

    class FakeSetupApi:
        def __init__(self, token):
            self.token = token
            self.closed = False

        async def get_me(self):
            if not self.token.strip():
                raise M.TelegramApiError("getMe", "Unauthorized")
            return {"username": "fritz_hivemind_bot", "id": 42}

        async def close(self):
            self.closed = True

    stored = []
    orig_api = M.TelegramApi
    M.TelegramApi = FakeSetupApi
    try:
        user = await M.perform_token_setup(
            "  tok123  ", store=lambda *a: stored.append(a))
        check("setup: bot username returned",
              user == "fritz_hivemind_bot")
        check("setup: token stored under service/key",
              stored == [("hivemind_gateway", "bot_token", "tok123")])
        try:
            await M.perform_token_setup("   ", store=lambda *a: None)
            check("setup: empty token refused", False)
        except M.StartupError:
            check("setup: empty token refused", True)
    finally:
        M.TelegramApi = orig_api


# F4: owner callback_query routes into the bridge (tappable approvals)
async def t_f4_callback():
    import time as _t
    gw, st, api = _gw("gwcmd_cb_")
    gw.bridge._mirror()["run_id"] = "ui-x"
    gw.bridge._mirror()["approval_sig"] = "d|x"
    cb = {
        "update_id": 60,
        "callback_query": {
            "id": "cb-1",
            "from": {"id": OWNER, "is_bot": False},
            "message": {"message_id": 77,
                        "chat": {"id": OWNER, "type": "private"},
                        "date": int(_t.time()) - 5},
            "data": "appr:ui-x:3",
        },
    }
    await process_update(gw, cb)
    check("F4: callback routed to bridge",
          getattr(gw.bridge, "callbacks", []) == [("cb-1", "appr:ui-x:3")])
    check("F4: toast answered via answerCallbackQuery",
          any(c == "cb-1" for c, *_ in getattr(api, "callback_answers", [])))


# stop verb: stale/recycled locks clear safely; a live match is killed
# via the injected killer (never a real kill in tests)
def t_stop_verb():
    import json
    import os
    import hivemind_gateway.main as M
    import hivemind_gateway.state as S
    tmp = Path(tempfile.mkdtemp(prefix="gwcmd_stopv_"))
    lock = tmp / "gateway.lock"
    orig = S.lock_path
    S.lock_path = lambda: lock  # type: ignore[assignment]
    try:
        out = M.stop_instance()
        check("stop: no lock -> nothing to do", "No gateway lock" in out)

        lock.write_text('{"pid": 999999999, "birth": 1}', encoding="utf-8")
        out = M.stop_instance()
        check("stop: dead pid -> stale cleared", "Stale lock" in out
              and not lock.exists())

        live_pid = os.getpid()
        real_birth = M._process_birth(live_pid)
        lock.write_text(json.dumps(
            {"pid": live_pid, "birth": (real_birth or 0) - 5,
             "cwd": "somewhere"}), encoding="utf-8")
        killed = []
        out = M.stop_instance(killer=lambda p: killed.append(p))
        check("stop: recycled pid NOT killed, cleared",
              killed == [] and not lock.exists())

        import subprocess
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        lock.write_text(json.dumps(
            {"pid": child.pid, "birth": M._process_birth(child.pid), "cwd": "somewhere"}),
            encoding="utf-8")
        with mock.patch.object(M, "STOP_WAIT_S", 0.3):
            out = M.stop_instance(killer=lambda p: killed.append(p))
        check("stop: the lock stays while the process is still running",
              killed == [child.pid] and lock.exists() and "still running" in out, repr(out))

        def _end(pid):
            child.kill()
            child.wait()

        out = M.stop_instance(killer=_end)
        check("stop: live match killed + lock removed",
              not lock.exists() and "somewhere" in out, repr(out))
    finally:
        S.lock_path = orig  # type: ignore[assignment]


# ask mode restart-deny contract: persisted open approvals are denied
# on the engine when the gateway restarts (recover_orphan_run)
async def t_recover_deny():
    gw, st, api = _gw("gwcmd_rcdeny_")
    gw.hive.journal_body = {"active": False}
    st.data["open_approvals"] = {
        "run-x": {"decision_id": "dx", "tool": "run_bash"}}
    st.data["active_run"] = {"run_id": "run-x", "chat_id": "c1"}
    await recover_orphan_run(gw)
    check("restart-deny: persisted approval denied on engine",
          getattr(gw.hive, "denied", []) == [("run-x", "3")])
    check("restart-deny: open_approvals cleared",
          st.data.get("open_approvals") == {})


async def t_slash_and_pending():
    """2026-11-04: a slash prompt never runs; /setModel + separate number is
    consumed as the argument instead of starting a run."""
    gw, st, api = _gw("gwcmd_slash_")
    await gw.start_owner_run(_p("/definitely-not-a-command"))
    check("unknown slash starts no run", gw.bridge.runs == [])
    check("unknown slash is rejected",
          any("Unknown command" in t for _, t in api.sent))

    api.sent.clear()
    await gw.handle_owner_update(_p("/setModel", 2))
    check("setModel without a number lists the models",
          (gw._pending_cmd or {}).get("name") == "setmodel" and any("send its number" in t for _, t in api.sent))
    check("ask-back starts no run", gw.bridge.runs == [])

    api.sent.clear()
    await gw.start_owner_run(_p("2", 3))
    check("the numeric answer is consumed, not run",
          gw._pending_cmd is None and gw.bridge.runs == [],
          f"(pending={gw._pending_cmd}, runs={gw.bridge.runs})")
    check("the numeric answer applied the model",
          any("Model set: m-two" in t for _, t in api.sent),
          f"({[t[:40] for _, t in api.sent]})")


async def t_pick_then_talk():
    """/models + "2" picks; after /models any other text is a normal prompt."""
    gw, st, api = _gw("gwcmd_pick_")
    await process_update(gw, _msg("/models", 60))
    await process_update(gw, _msg("3", 61))
    await process_update(gw, _msg("/models 1", 65))
    check("/models with the number right away", st.data["run_overrides"].get("model") == "m-one")
    await process_update(gw, _msg("/ctx 8k", 66))
    await process_update(gw, _msg("/ctx", 67))
    await process_update(gw, _msg("off", 68))
    check("'off' answers the list too", "coder_ctx" not in st.data["run_overrides"] and gw.bridge.runs == [])
    await process_update(gw, _msg("/models", 69))
    await process_update(gw, _msg("3", 70))
    check("/models, then just the number", st.data["run_overrides"].get("model") == "m-three" and gw.bridge.runs == [])
    await process_update(gw, _msg("/models", 62))
    await process_update(gw, _msg("how are you", 63))
    await asyncio.sleep(0)
    await process_update(gw, _msg("2", 64))
    await asyncio.sleep(0)
    check("other text starts a run and closes the list",
          gw.bridge.runs == ["how are you", "2"] and st.data["run_overrides"].get("model") == "m-three",
          f"({gw.bridge.runs})")


async def t_old_shutdown_button():
    """A tap on an expired card must not arm a new shutdown (code read as seconds)."""
    gw, st, api = _gw("gwcmd_shutdown_")
    await gw._dispatch_named(_p("x"), "shutdown", "confirm 0042")
    check("expired shutdown button arms nothing",
          getattr(gw, "_shutdown_armed", None) is None and "expired" in api.sent[-1][1], f"({api.sent})")
    await gw._dispatch_named(_p("x"), "shutdown")
    check("/shutdown arms and asks", gw._shutdown_armed is not None)
    await gw._dispatch_named(_p("x"), "shutdown", "confirm 99999")
    check("an old button does not confirm a newer card",
          gw._shutdown_armed is not None and "Wrong code" in api.sent[-1][1])


async def t_send_file():
    """SEND-FILE (2026-11-04): /send uploads a workspace file, rejects escape."""
    gw, st, api = _gw("gwcmd_send_")
    ws = Path(tempfile.mkdtemp(prefix="gw_send_ws_"))
    (ws / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    gw.hive.workspace = str(ws)
    await gw.cmd_send_file(_p("/send index.html"), "index.html")
    check("/send uploads the workspace file",
          bool(api.docs) and api.docs[0][1] == "index.html",
          f"({api.docs})")
    check("/send confirms with the byte count",
          any("Sent index.html" in t for _, t in api.sent), f"({api.sent})")

    api.docs.clear()
    api.sent.clear()
    await gw.cmd_send_file(_p("/send ../outside.html"), "../outside.html")
    check("/send refuses path traversal", api.docs == [], f"({api.docs})")
    check("/send reports the refusal",
          any("inside the workspace" in t for _, t in api.sent), f"({api.sent})")


async def t_review_fixes():
    """Outside review 2026-12-13: documents, the start route, the mirror loop."""
    import dataclasses
    gw, st, api = _gw("gwcmd_doc_")

    async def _download(file_id, max_bytes=0):
        return b"%PDF-1.4 invented"

    async def _extract(blob):
        return {"text": "Quarterly numbers: 42.", "pages": 1, "pages_read": 1}
    api.download_file = _download
    gw.hive.extract_document = _extract
    started = []

    async def _start(p):
        started.append(p.text)
    gw.start_owner_run = _start
    doc = dataclasses.replace(_p("what changed?"), document_file_id="f1", document_name="report.pdf")
    async with gw.bridge._run_lock:  # a phone run works right now
        await gw.handle_document(doc)
    check("REVIEW: a document is not steered into a working phone run",
          not started and any("not injected" in t for _, t in api.sent), f"({api.sent})")
    await gw.handle_document(doc)
    check("REVIEW: after the run it starts as its own run",
          len(started) == 1 and "Quarterly numbers" in started[0])

    # the start route: an exit with code 0 right away is no running gateway
    import subprocess
    from unittest import mock
    import routers.gateway as RG
    from infra import gateway_supervisor as SUP

    class _Proc:
        def __init__(self, rc):
            self.rc = rc

        def wait(self, timeout=None):
            if self.rc is None:
                raise subprocess.TimeoutExpired("gateway", timeout)
            return self.rc

    async def _start_with(rc):
        with mock.patch.object(RG, "_THIS_DIR", Path(tempfile.mkdtemp(prefix="gw_start_"))), \
                mock.patch.object(SUP, "is_loopback_request", return_value=True), \
                mock.patch.object(SUP, "status", return_value={"running": False}), \
                mock.patch.object(subprocess, "Popen", return_value=_Proc(rc)), \
                mock.patch.object(RG, "_START_WATCH_S", 0.1):
            res = await RG.gateway_start(None)
        return res if isinstance(res, dict) else {"ok": False, "status": res.status_code}
    check("REVIEW: a gateway that ends at once with 0 (kill switch, veto) is reported",
          (await _start_with(0)).get("ok") is False)
    check("REVIEW: a failing start is still reported", (await _start_with(2)).get("ok") is False)
    check("REVIEW: a gateway that keeps running is ok", (await _start_with(None)).get("ok") is True)

    # the mirror loop: its running tick ends with it
    from hivemind_gateway import main as M
    gw2, _, _ = _gw("gwcmd_loop_")
    began, cancelled = asyncio.Event(), []

    async def _hb(pid, data):
        return None

    async def _tick():
        began.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
    gw2.hive.heartbeat = _hb
    gw2.bridge.mirror_tick = _tick
    loop_task = asyncio.create_task(M._mirror_loop(gw2))
    await asyncio.wait_for(began.wait(), 5)
    loop_task.cancel()
    await asyncio.gather(loop_task, return_exceptions=True)
    check("REVIEW: stopping the mirror loop stops its running tick", cancelled == [True])


async def _main():
    await t_new()
    await t_status_verbose()
    await t_run_route()
    await t_rate_limit()
    await t_recover()
    await t_pair_flow()
    await t_lock()
    await t_ui_veto()
    await t_g8_order()
    await t_g9_edits()
    await t_f4_callback()
    t_stop_verb()
    await t_recover_deny()
    await t_slash_and_pending()
    await t_pick_then_talk()
    await t_old_shutdown_button()
    await t_help()
    await t_setup_token()
    await t_send_file()
    await t_review_fixes()

asyncio.run(_main())
sys.exit(h.finish())
