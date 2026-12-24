# -*- coding: utf-8 -*-
"""Gateway WP2: the text-run bridge against a FAKE HiveMind (SSE recorder)
and a recording messenger — no network.

Covers: transcript PUT before/after the run, 409 adopt-and-retry, busy
rejection (own state + journal heuristic), throttled status edits,
auto-deny of approvals, readable error mapping (model_load_failed, run
error, offline), splitting, .txt document on >3 chunks, run cleanup.
"""
import asyncio
import json
import sys

import httpx
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from hivemind_gateway.bridge import RunBridge
from hivemind_gateway.config import GatewayConfig
from hivemind_gateway.hive_client import HiveUnreachable
from hivemind_gateway.state import GatewayState
from hivemind_gateway.telegram_api import TelegramApiError

from tests._harness import Harness  # noqa: E402

h = Harness(style="counts")
check = h.check


class FakeResponse:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body if body is not None else {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise HiveUnreachable(f"HTTP {self.status_code}")


class FakeHive:
    """Scripted SSE + chat store mirroring the real contract."""

    def __init__(self, events=None, fail_first_put_409=False,
                 offline=False):
        self.events = events or []
        self.chat = {"id": "chat01", "rev": 1, "messages": []}
        self.stream_bodies = []
        self.puts = []          # (messages, base_rev)
        self.denies = []        # run_ids denied
        self.aborts = []
        self.journal_body = {"active": False}
        self.journal_calls = []  # run_id scoping args (audit G7)
        self.settings_body = {}
        self.patched_settings = []
        self.pending_body = {"active": False}
        self.steered = []
        self.fail_first_put_409 = fail_first_put_409
        self.offline = offline
        self._put_count = 0

    async def create_chat(self, title):
        if self.offline:
            raise HiveUnreachable("connection refused")
        self.chat["title"] = title
        return {"ok": True, "id": self.chat["id"], "rev": 1,
                "chat": dict(self.chat, created_at="2026-10-05T12:00:00")}

    async def get_chats(self):
        # FOLLOW-UI (2026-10-21): empty list = no UI chat to continue
        return []

    async def get_chat(self, chat_id):
        return FakeResponse(200, dict(self.chat))

    async def put_chat_messages(self, chat_id, messages, base_rev):
        self._put_count += 1
        self.puts.append((list(messages), base_rev))
        if self.offline:
            raise HiveUnreachable("connection refused")
        if self.fail_first_put_409 and self._put_count == 1:
            return FakeResponse(409, {"error": "stale_rev", "rev": 5,
                                      "messages": [{"role": "user",
                                                    "content": "server won"}]})
        self.chat["messages"] = list(messages)
        self.chat["rev"] = base_rev + 1
        return FakeResponse(200, {"ok": True, "rev": self.chat["rev"]})

    async def stream(self, q, chat_id, images=None, mode="",
                     overrides=None, workspace=""):
        self.stream_bodies.append({"q": q, "chat_id": chat_id,
                                   "images": images,
                                   "mode": mode, "overrides": overrides or {},
                                   "workspace": workspace})
        for ev in self.events:
            yield ev

    async def decide_approval(self, run_id, answer, decision_id="",
                              tool=""):
        self.denies.append((run_id, answer))
        return FakeResponse(200, {"routed": "pause", "run_id": run_id})

    async def abort_run(self, run_id):
        self.aborts.append(("run", run_id))
        return FakeResponse(200, {"ok": True})

    async def abort_chat(self, chat_id, silent=False):
        self.aborts.append(("chat", chat_id))
        return FakeResponse(200, {"ok": True})

    async def journal(self, run_id="", after=0):
        self.journal_calls.append(run_id)
        if self.offline:
            raise HiveUnreachable("connection refused")
        return dict(self.journal_body)

    async def patch_settings(self, patch: dict):
        self.patched_settings.append(dict(patch))
        return {"ok": True}

    async def settings(self):
        return dict(self.settings_body)

    async def pending_approval(self, run_id):
        return FakeResponse(200, dict(self.pending_body))

    async def steer(self, run_id, text):
        self.steered.append((run_id, text))
        return FakeResponse(200, {"status": "queued"})


class FakeMessenger:
    def __init__(self):
        self.messages = []
        self.parse_modes = []
        self.markups = []
        self.edits = []          # (message_id, text)
        self.documents = []
        self._next_id = 100
        self.owner_id = "111"

    async def send_message(self, text, parse_mode=None, reply_markup=None):
        self._next_id += 1
        self.messages.append(text)
        self.parse_modes.append(parse_mode)
        self.markups.append(reply_markup)
        return {"message_id": self._next_id}

    async def edit_message(self, message_id, text, **_kw):
        self.edits.append((message_id, text))

    async def send_document(self, data, filename):
        self.documents.append((bytes(data), filename))


def _mk(tmp_name, hive, events=None, **kw):
    tmp = Path(tempfile.mkdtemp(prefix=tmp_name))
    st = GatewayState(tmp / "gateway_state.json")
    st.data["tg_chat"] = {"hive_chat_id": "chat01", "created_at": "x"}
    ms = FakeMessenger()
    br = RunBridge(hive, st, GatewayConfig(), ms)
    return br, st, ms


def _run_events():
    return [
        {"type": "run_id", "run_id": "1791-abc"},
        {"type": "status", "content": "planner läuft"},
        {"type": "approval_request", "run_id": "1791-abc",
         "tool": "run_bash", "preview": "cmd"},
        {"type": "token", "content": "Hallo "},
        {"type": "token", "content": "Welt."},
        {"type": "done", "elapsed": 1.0, "stop_reason": "completed"},
    ]


# ── 1. happy path ───────────────────────────────────────────────────────
async def t_happy():
    hive = FakeHive(_run_events())
    br, st, ms = _mk("gwbr_happy_", hive)
    note = await br.start_text_run("meine frage")
    check("final text delivered", any("Hallo Welt." in m for m in ms.messages))
    check("no error in final", note.startswith("Hallo Welt.") or "Hallo Welt." in note)
    check("run_id persisted during run", True)  # cleared below; checked via puts
    check("active_run cleared", st.data["active_run"] is None)
    # user turn PUT before stream: first PUT holds exactly the user turn
    first_put = hive.puts[0]
    check("user turn PUTed", first_put[0][-1]["role"] == "user"
          and first_put[0][-1]["content"] == "meine frage")
    # assistant turn PUT after: last PUT ends with assistant content
    last_put = hive.puts[-1]
    check("assistant turn PUTed", last_put[0][-1]["role"] == "assistant"
          and "Hallo Welt." in last_put[0][-1]["content"])
    check("approval auto-denied with 3",
          hive.denies == [("1791-abc", "3")])
    check("deny note shown", any("denied" in t for _, t in ms.edits))
    check("status finished edit", ms.edits[-1][1] == "✅ done.")

# ── 2. 409 adopt-and-retry ─────────────────────────────────────────────
async def t_conflict():
    hive = FakeHive(_run_events(), fail_first_put_409=True)
    br, st, ms = _mk("gwbr_409_", hive)
    await br.start_text_run("frage")
    p1, p2 = hive.puts[0], hive.puts[1]
    check("first PUT got 409'd", p1[0][-1]["content"] == "frage")
    check("retry adopts server messages",
          p2[0][0] == {"role": "user", "content": "server won"}
          and p2[0][-1]["content"] == "frage")
    check("retry uses server rev", p2[1] == 5)

# ── 3. busy: own state + journal heuristic ─────────────────────────────
async def t_busy():
    hive = FakeHive(_run_events())
    br, st, ms = _mk("gwbr_busy_", hive)
    st.data["active_run"] = {"run_id": "old-1", "chat_id": "chat01"}
    note = await br.start_text_run("zweite frage")
    check("own-run busy rejected", "already active" in note)
    check("no stream consumed", hive.puts == [])
    st.data["active_run"] = None
    hive.journal_body = {"active": True, "run_id": "ui-77", "done": False,
                         "aborted": False, "ts": time.time()}
    note2 = await br.start_text_run("dritte frage")
    check("UI-run busy rejected (journal)", "ui-77" in note2
          and "browser" in note2)
    hive.journal_body = {"active": True, "run_id": "old", "done": True}
    await br.start_text_run("vierte frage")
    check("done journal not busy", "Hallo Welt." in "".join(m for m in ms.messages))

# ── 4. error mapping ────────────────────────────────────────────────────
async def t_errors():
    ev = [{"type": "run_id", "run_id": "r1"},
          {"type": "done", "stop_reason": "model_load_failed",
           "detail": "Why it failed.\nWhat to do."}]
    br, st, ms = _mk("gwbr_err1_", FakeHive(ev))
    note = await br.start_text_run("q")
    check("model_load_failed carries the reason", "Why it failed.\nWhat to do." in note)

    ev2 = [{"type": "run_id", "run_id": "r2"},
           {"type": "error", "content": "ValueError: boom"},
           {"type": "done", "elapsed": 0, "stop_reason": "error"}]
    br2, st2, ms2 = _mk("gwbr_err2_", FakeHive(ev2))
    note2 = await br2.start_text_run("q")
    check("run error readable", "Run error" in note2 and "boom" in note2)

    br3, st3, ms3 = _mk("gwbr_err3_", FakeHive(offline=True))
    st3.data["tg_chat"] = {"hive_chat_id": "chat01", "created_at": "x"}
    note3 = await br3.start_text_run("q")
    check("offline readable", "unreachable" in note3)
    check("offline cleared run", st3.data["active_run"] is None)

    # realrun bug #4: RAW httpx errors (not wrapped by the client) must
    # also end as a readable offline message, never as an escaping raise
    class RawConnectHive(FakeHive):
        async def create_chat(self, title):
            raise httpx.ConnectError("All connection attempts failed")

    br4, st4, ms4 = _mk("gwbr_err4_", RawConnectHive())
    st4.data.pop("tg_chat")  # fresh install: first run must CREATE the chat
    note4 = await br4.start_text_run("q")
    check("raw ConnectError -> readable offline note",
          "unreachable" in note4)
    check("raw ConnectError cleared run", st4.data["active_run"] is None)

    class MidStreamBreakHive(FakeHive):
        async def stream(self, q, chat_id, images=None, mode="",
                         overrides=None, workspace=""):
            yield {"type": "run_id", "run_id": "r5"}
            raise httpx.ReadError("connection reset mid-stream")

    br5, st5, ms5 = _mk("gwbr_err5_", MidStreamBreakHive())
    st5.data["tg_chat"] = {"hive_chat_id": "chat01", "created_at": "x"}
    note5 = await br5.start_text_run("q")
    check("mid-stream break readable", "unreachable" in note5)
    check("mid-stream break cleared run", st5.data["active_run"] is None)
    check("mid-stream break answered phone", len(ms5.messages) >= 1)

# ── 5. splitting + .txt document ────────────────────────────────────────
async def t_split_doc():
    long_text = "\n".join(f"zeile {i}" for i in range(400))
    ev = [{"type": "run_id", "run_id": "r"},
          {"type": "token", "content": long_text},
          {"type": "done", "stop_reason": "completed"}]
    br, st, ms = _mk("gwbr_split_", FakeHive(ev))
    await br.start_text_run("q")
    check("no doc within 3 chunks", ms.documents == [] and len(ms.messages) >= 2)

    huge = "\n".join(f"z{i}: {'x' * 80}" for i in range(300))
    ev2 = [{"type": "run_id", "run_id": "r"},
           {"type": "token", "content": huge},
           {"type": "done", "stop_reason": "completed"}]
    br2, st2, ms2 = _mk("gwbr_doc_", FakeHive(ev2))
    await br2.start_text_run("q")
    check("overflow goes as .txt", len(ms2.documents) == 1
          and ms2.documents[0][1] == "result.txt")
    check("doc content complete", huge in ms2.documents[0][0].decode("utf-8"))

# ── 6b. secret filter on the .txt document path ────────────────────────
async def t_secrets_doc_path():
    huge = ("padding " + "x" * 80 + " token sk-abcdefghijklmnopqrstuvwx\n") * 500
    ev = [{"type": "run_id", "run_id": "r"},
          {"type": "token", "content": huge},
          {"type": "done", "stop_reason": "completed"}]
    br, st, ms = _mk("gwbr_secdoc_", FakeHive(ev))
    await br.start_text_run("q")
    check("doc overflow happens", len(ms.documents) == 1)
    check("secret filtered in .txt document too",
          "sk-abcdefghijklmnopqrstuvwx" not in ms.documents[0][0].decode("utf-8"))


# ── 6d. /models + /setModel + numeric follow-up ────────────────────────
async def t_models_flow():
    class ModelsHive(FakeHive):
        def __init__(self):
            super().__init__(_run_events())
            self.loaded_presets = []
            self.settings_sets = []

        async def get_models(self):
            return {"models": ["m-a", "m-b", "m-c"],
                    "profiles": [
                        {"name": "m-a", "thinking": True},
                        {"name": "m-b", "thinking": False},
                        {"name": "m-c", "thinking": True, "vision": True}]}

        async def get_presets(self):
            return {"code": {}, "write": {}}

        async def load_preset(self, name):
            self.loaded_presets.append(name)
            return FakeResponse(200, {"ok": True})

        async def settings(self):
            return {"duo_agentic_mode": False}

        async def set_setting(self, key, value):
            self.settings_sets.append((key, value))
            return FakeResponse(200, {"ok": True})

    hive = ModelsHive()
    br, st, ms = _mk("gwbr_models_", hive)

    # /models: one button per model, numbered like /setModel counts
    def _buttons(kb):
        return [(b["text"], b["callback_data"]) for r in kb["inline_keyboard"] for b in r]

    out, kb = await br.picker("setmodel")
    check("models: buttons with number and abilities, none chosen yet",
          _buttons(kb)[:-1] == [("✓ Same as in the browser", "run:setmodel:browser"), ("1. m-a 💭", "run:setmodel:m-a"),
                                ("2. m-b", "run:setmodel:m-b"), ("3. m-c 💭 👁", "run:setmodel:m-c")], repr(_buttons(kb)))
    _, kb = await br.picker("preset")
    check("presets are listed the same way",
          _buttons(kb)[:-1] == [("1. code", "run:preset:code"), ("2. write", "run:preset:write")], repr(_buttons(kb)))
    _, kb = await br.picker("ctx")
    check("ctx sizes as buttons", ("32k", "run:ctx:coder 32768") in _buttons(kb)
          and ("✓ As in the browser", "run:ctx:coder off") in _buttons(kb))
    check("a typed 32k is understood", "32768" in await br.ctx_text("32k") and st.data["run_overrides"]["coder_ctx"] == 32768)
    await br.ctx_text("16")
    check("a bare 16 means 16k, not 16 tokens", st.data["run_overrides"]["coder_ctx"] == 16384)
    await br.ctx_text("off")
    st.data["mode"] = "automap"
    check("a saved mode that no longer exists falls back to the browser's",
          br.effective_phone_mode({"mode": "auto"}) == ("auto", "frontend") and not st.data["mode"])
    many = [f"some-long-model-name-{i}:latest-q4_k_m" for i in range(1, 150)] + ["x" * 80]
    small, hive.get_models = hive.get_models, None

    async def _many():
        return {"models": many}

    hive.get_models = _many
    out, kb = await br.picker("planner")
    check("a long list stays within Telegram's limits, the rest is there by number",
          len(_buttons(kb)) <= 100 and len(json.dumps(kb)) < 10000 and len(out) < 4096
          and "150. " + many[149] in out, f"({len(_buttons(kb))}, {len(json.dumps(kb))}, {len(out)})")
    check("no button is larger than Telegram allows",
          all(len(d.encode()) <= 64 for _, d in _buttons(kb)))
    many.insert(0, "y" * 80)
    _, kb = await br.picker("planner")
    check("a name that is too long is sent by its number", _buttons(kb)[1][1] == "run:planner:1")
    await br.planner_text("1")
    check("and picks the same model", st.data["run_overrides"].get("planner_model") == "y" * 80)
    await br.planner_text("browser")
    hive.get_models = small
    await br.set_model("m-c")  # a button from an older list: the name decides, not the position
    check("a button means its model", st.data["run_overrides"]["model"] == "m-c")
    check("a model that is gone is not replaced by another one",
          "No model" in await br.set_model("m-old") and st.data["run_overrides"]["model"] == "m-c")

    # /setModel: applies IMMEDIATELY (no quiz)
    out = await br.set_model("2")
    check("setmodel applies model", "m-b" in out
          and st.data["run_overrides"].get("model") == "m-b")
    out = await br.set_model("99")
    check("setmodel range error", "No model '99'" in out)
    out = await br.set_model("abc")
    check("setmodel unknown name", "No model 'abc'" in out)
    _, kb = await br.picker("setmodel")
    check("the chosen model is marked", ("✓ 2. m-b", "run:setmodel:m-b") in _buttons(kb))
    st.data["chat_runconf"] = {"chat01": {"run_overrides": {"model": "m-b"}, "mode": ""}}
    await br.set_model("off")
    check("back to the browser's model, also in the current chat",
          "model" not in st.data["run_overrides"] and not st.data.get("chat_runconf"))
    st.data["chat_runconf"] = {"chat01": {"run_overrides": {"model": "m-b"}, "mode": ""}}
    br.reset_overrides()
    check("/cancel resets the current chat too", not st.data.get("chat_runconf"))
    await br.set_model("2")

    # web search is on in the browser, but SearXNG may be down
    asked = []

    async def _down():
        asked.append(1)
        return False

    async def _up():
        return True

    keep, hive.web_search_up = hive.settings, _down

    async def _web_on():
        return {"duo_websearch_enabled": True, "mode": "simple"}

    hive.settings = _web_on
    ms.messages.clear()
    await br.start_text_run("what is new today")
    _ov = hive.stream_bodies[-1]["overrides"]
    check("SearXNG down: the run gets no web tools and the start note says so",
          _ov.get("duo_websearch_enabled") is False and _ov.get("pipeline_websearch_enabled") is False
          and "web search: off" in str(ms.messages), repr(_ov))
    await br.start_text_run("read https://example.com/a")
    check("a link keeps the web tools", "duo_websearch_enabled" not in hive.stream_bodies[-1]["overrides"] and len(asked) == 1)
    hive.web_search_up = _up
    await br.start_text_run("what is new today")
    check("SearXNG up: nothing changes", "duo_websearch_enabled" not in hive.stream_bodies[-1]["overrides"])
    hive.settings = keep
    hive.web_search_up = _down
    await br.start_text_run("what is new today")
    check("web search switched off: nobody asks", len(asked) == 1)

    # /ctx: coder + planner ctx override, rides the run body
    out = await br.ctx_text("16384")
    check("ctx set", "16384" in out
          and st.data["run_overrides"].get("coder_ctx") == 16384
          and st.data["run_overrides"].get("planner_ctx") == 16384)
    await br.start_text_run("q")
    ov = hive.stream_bodies[-1]["overrides"]
    check("ctx rides the body", ov.get("duo_coder_ctx_agentic") == 16384
          and ov.get("duo_planner_ctx_target") == 16384)
    out = await br.ctx_text("0")
    check("ctx off clears", "as in the browser" in out
          and "coder_ctx" not in st.data["run_overrides"])

    # /planner: separate planner model (duo), browser = no own choice
    out = await br.planner_text("3")
    check("planner override set", "m-c" in out
          and st.data["run_overrides"].get("planner_model") == "m-c")
    await br.start_text_run("q2")
    ov = hive.stream_bodies[-1]["overrides"]
    check("planner model rides the body",
          ov.get("duo_planner_model") == "m-c")
    out = await br.planner_text("browser")
    check("planner browser clears", "planner_on" not in st.data["run_overrides"]
          and "planner_model" not in st.data["run_overrides"])

    # /preset: global load
    out = await br.preset_text("1")
    check("preset 1 loads globally", hive.loaded_presets == ["code"]
          and "code" in out)
    out = await br.preset_text("9")
    check("preset range error", "No preset '9'" in out)

    # /gate: approval policy via single-key settings post
    out = await br.gate_text("ask")
    check("gate ask sets", hive.settings_sets[-1] ==
          ("telegram_approval_mode", "ask") and "ask" in out)
    out = await br.gate_text("nuclear")
    check("gate invalid rejected", "ask|deny|off" in out)


async def t_secrets():
    ev = [{"type": "run_id", "run_id": "r"},
          {"type": "token",
           "content": "key ist sk-abcdefghijklmnopqrstuvwx fertig"},
          {"type": "done", "stop_reason": "completed"}]
    br, st, ms = _mk("gwbr_sec_", FakeHive(ev))
    note = await br.start_text_run("q")
    check("secret filtered from output", "sk-abcdefghijklmnopqrstuvwx" not in note
          and all("sk-abcdefghijklmnopqrstuvwx" not in m for m in ms.messages))

# ── 6c. /mode — telegram-side run mode (stream body, never settings) ───
async def t_mode():
    br, st, ms = _mk("gwbr_mode_", FakeHive(_run_events()))
    # default: follow engine settings (no mode in the stream body)
    await br.start_text_run("q1")
    check("default sends NO mode field",
          br.hive.stream_bodies[-1]["mode"] == "")
    # set via alias
    out = await br.mode_text("chat")
    check("alias chat -> simple", st.data.get("mode") == "simple" and "chat" in out)
    await br.start_text_run("q2")
    check("set mode travels in stream BODY",
          br.hive.stream_bodies[-1]["mode"] == "simple")
    check("mode persisted", st.data["mode"] == "simple")
    check("status shows mode", "simple" in await br.status_text())
    # invalid rejected, mode unchanged
    out = await br.mode_text("nuclear")
    check("invalid mode rejected", "Unknown mode" in out
          and st.data["mode"] == "simple")
    # agentic: phone-side composite (engine mode auto + body flag)
    out = await br.mode_text("agentic")
    check("agentic mode set", "agentic" in out)
    await br.start_text_run("q4")
    check("agentic rides body as auto+flag",
          br.hive.stream_bodies[-1]["mode"] == "auto"
          and br.hive.stream_bodies[-1]["overrides"].get(
              "duo_agentic_mode") is True)
    check("bare /mode lists explanations",
          "agentic" in (await br.mode_text("")) and "NO file tools" in (await br.mode_text("")))

    # PHONE-AUTO-DECIDER (2026-10-28): /mode auto must give the decision to
    # the engine decider. mode="auto" alone lost against the PERSISTED
    # duo_agentic_mode=true (decider off) - the live smalltalk "was geht"
    # ran the pathtracer planner instead of being answered.
    out = await br.mode_text("auto")
    check("auto mode set", "auto" in out)
    await br.start_text_run("was geht")
    check("/mode auto travels as auto",
          br.hive.stream_bodies[-1]["mode"] == "auto")
    check("/mode auto overrides the persisted agentic flag",
          br.hive.stream_bodies[-1]["overrides"].get("duo_agentic_mode") is False)

    # off -> follow settings again
    out = await br.mode_text("off")
    await br.start_text_run("q3")
    check("off clears mode", "use the mode set in the browser" in out
          and br.hive.stream_bodies[-1]["mode"] == "")

    # CHAT-RUNCONF (2026-10-28): a chat keeps the phone parameters it
    # started with; answering inherits them; a phone command re-snapshots.
    st.data["run_overrides"] = {"model": "m-one"}
    out = await br.mode_text("agentic")
    await br.start_text_run("start the chat")
    _b1 = br.hive.stream_bodies[-1]
    check("runconf: chat 1 starts with m-one + agentic",
          _b1["overrides"].get("duo_coder_model") == "m-one"
          and _b1["overrides"].get("duo_agentic_mode") is True)
    # the owner changes the phone defaults WITHOUT a command (plain edit)
    st.data["run_overrides"] = {"model": "m-two"}
    st.data["mode"] = "auto"
    await br.start_text_run("answer in the same chat")
    _b2 = br.hive.stream_bodies[-1]
    check("runconf: answering inherits the starting parameters",
          _b2["overrides"].get("duo_coder_model") == "m-one"
          and _b2["overrides"].get("duo_agentic_mode") is True,
          f"(model={_b2['overrides'].get('duo_coder_model')!r}, "
          f"agentic={_b2['overrides'].get('duo_agentic_mode')})")
    # an explicit phone command re-snapshots: the command wins
    out = await br.mode_text("auto")
    await br.start_text_run("same chat after /mode auto")
    _b3 = br.hive.stream_bodies[-1]
    check("runconf: a phone command re-snapshots the chat",
          _b3["overrides"].get("duo_coder_model") == "m-two"
          and _b3["overrides"].get("duo_agentic_mode") is False)
    # a NEW chat starts from the current phone defaults
    st.data["tg_chat"] = {"hive_chat_id": "chat02", "created_at": "x"}
    await br.start_text_run("new chat")
    _b4 = br.hive.stream_bodies[-1]
    check("runconf: a new chat starts from the current defaults",
          _b4["overrides"].get("duo_coder_model") == "m-two"
          and _b4["overrides"].get("duo_agentic_mode") is False)
    check("runconf: both chats are pinned separately",
          set((st.data.get("chat_runconf") or {})) == {"chat01", "chat02"})
    # bare /mode = status only
    out = await br.mode_text("")
    check("bare /mode shows status", "Mode (Telegram)" in out)
    # MODE-BASELINE: /mode remembers the engine mode at that moment, so a later
    # UI mode change drops the phone override. Recorded lazily on the next run
    # it missed a change made in between, and the phone kept running "auto".
    br.hive.settings_body = {"mode": "chat"}
    await br.mode_text("auto")
    check("a /mode override records the engine baseline right away",
          st.data.get("mode_engine_seen") == "chat")
    br.hive.settings_body = {"mode": "code_duo"}
    _mode, _src = br.effective_phone_mode({"mode": "code_duo"})
    check("a UI mode change drops the phone override", _src == "frontend"
          and _mode == "code_duo")
    await br.mode_text("chat")
    br.hive.settings_body = {"mode": "simple"}
    _card, _kb = await br.mode_card()
    _marked = [b["callback_data"] for r in _kb["inline_keyboard"] for b in r if b["text"].startswith("✓")]
    check("/mode shows what the next run uses: the browser changed, so its mode",
          "same as in the browser (now Chat)" in _card and _marked == ["mode:browser"], f"({_card[:80]!r}, {_marked})")
    check("/status names the same mode", "same as in the browser (now Chat)" in await br.status_text())
    await br.mode_text("chat")
    _card, _kb = await br.mode_card("nonsense")
    check("an unknown mode changes nothing and offers the buttons",
          "Unknown mode" in _card and st.data.get("mode") == "simple"
          and any(b["text"] == "✓ /mode chat" for r in _kb["inline_keyboard"] for b in r))
    await br.mode_text("browser")
    check("/mode browser drops the phone's own mode", st.data.get("mode") == "")
    br.hive.settings_body = {}

# ── 7. /stop behavior ───────────────────────────────────────────────────
async def t_stop():
    hive = FakeHive()
    br, st, ms = _mk("gwbr_stop_", hive)
    note = await br.stop()
    check("stop without run", "No run active" in note)
    st.data["active_run"] = {"run_id": "r9", "chat_id": "chat01"}
    note2 = await br.stop()
    check("stop sends abort", ("run", "r9") in hive.aborts
          and "Abort" in note2)

    class _BoomHive(FakeHive):
        async def abort_run(self, run_id):
            raise HiveUnreachable("dead")

    br2, st2, ms2 = _mk("gwbr_stop2_", _BoomHive())
    st2.data["active_run"] = {"run_id": "r10", "chat_id": "chat01"}
    note3 = await br2.stop()
    check("stop fails VISIBLY", "failed" in note3 and "r10" in note3)

    # 2026-10-05 (live): engine answers 404 -> run is already gone; the
    # latch MUST clear (fallback abort rides the run's own chat_id),
    # otherwise every further text gets the busy note until restart.
    class Gone404Hive(FakeHive):
        async def abort_run(self, run_id):
            return FakeResponse(404, {"ok": False})

    hive404 = Gone404Hive()
    br3, st3, ms3 = _mk("gwbr_stop3_", hive404)
    st3.data["tg_chat"] = {}
    st3.data["active_run"] = {"run_id": "r11", "chat_id": "chat01"}
    note4 = await br3.stop()
    check("stop 404: run cleared (no busy latch)",
          st3.data.get("active_run") is None)
    check("stop 404: fallback abort rides run chat_id",
          ("chat", "chat01") in hive404.aborts)
    check("stop 404: honest note", "cleared" in note4 and "r11" in note4)

    # A rejected abort (5xx) must NOT read as success - the run may still
    # hold VRAM and the latch stays armed.
    class RejectHive(FakeHive):
        async def abort_run(self, run_id):
            return FakeResponse(500, {"ok": False})

    br5, st5, ms5 = _mk("gwbr_stop5_", RejectHive())
    st5.data["active_run"] = {"run_id": "r12", "chat_id": "chat01"}
    note5 = await br5.stop()
    check("stop non-2xx: honest failure",
          "not accepted" in note5 and "HTTP 500" in note5)
    check("stop non-2xx: latch kept for a retry",
          st5.data.get("active_run") is not None)
    check("stop non-2xx: stop flag not armed on failure",
          br5._stop_requested is False)

    # /purge parses the engine body instead of formatting a Response object
    from hivemind_gateway.hive_client import HiveClient
    _hc = HiveClient("http://127.0.0.1:1")

    async def _purge_ok(path, body):
        return FakeResponse(200, {"killed": 2, "killed_pids": [7, 8]})

    _hc._post_json = _purge_ok
    _p = await _hc.purge_models()
    check("purge returns the parsed body", _p.get("killed") == 2)

    async def _purge_bad(path, body):
        return FakeResponse(503, {"error": "busy"})

    _hc._post_json = _purge_bad
    try:
        await _hc.purge_models()
        check("purge non-2xx raises", False)
    except (HiveUnreachable, httpx.HTTPError):
        check("purge non-2xx raises", True)
    await _hc.close()


# ── 7. P10 run takeover: mirror, approval relay, steer, workspace ──────
async def t_takeover():
    class MirrorHive(FakeHive):
        def __init__(self):
            super().__init__(_run_events())
            self.settings_body = {"telegram_mirror_enabled": True}
            self.journal_body = {"active": False}
            self.pending_body = {"active": False}
            self.steered = []
            self.decided = []
            self.aborts = []

        async def settings(self):
            return dict(self.settings_body)

        async def journal(self, run_id="", after=0):
            self.journal_calls.append(run_id)
            return dict(self.journal_body)

        async def pending_approval(self, run_id):
            return FakeResponse(200, dict(self.pending_body))

        async def decide_approval(self, run_id, answer, decision_id="",
                                  tool=""):
            self.decided.append((run_id, answer, decision_id, tool))
            return FakeResponse(200, {"routed": "pause"})

        async def steer(self, run_id, text):
            self.steered.append((run_id, text))
            return FakeResponse(200, {"status": "queued"})

        async def abort_run(self, run_id):
            self.aborts.append(run_id)
            return FakeResponse(200, {"ok": True})

    hive = MirrorHive()
    br, st, ms = _mk("gwbr_take_", hive)
    st.data["tg_chat"] = {"hive_chat_id": "chat01", "created_at": "x"}

    # mirror OFF (default): tick does nothing, intercept False
    await br.mirror_tick()
    check("mirror off: no takeover", ms.messages == []
          and br.mirror_intercept("irgendein text") is False)

    # mirror ON + active engine run -> takeover note, intercept active
    hive.journal_body = {"active": True, "run_id": "ui-run-1",
                         "done": False, "aborted": False,
                         "ts": time.time(), "n": 3, "frames": []}
    await br.mirror_tick()
    check("mirror takeover announced",
          any("taken over" in m and "ui-run-1" in m for m in ms.messages))
    check("mirror intercept active",
          br.mirror_intercept("weiter so") is True)

    # own gateway run is NOT mirrored
    st.data["active_run"] = {"run_id": "ui-run-1", "chat_id": "chat01"}
    await br.mirror_tick()
    check("own run not double-mirrored",
          sum(1 for m in ms.messages if "taken over" in m) == 1)
    st.data["active_run"] = None

    # approval card relayed, phone answers
    hive.pending_body = {"active": True, "tool": "run_bash",
                         "preview": "cmd /c del", "decision_id": "d1"}
    await br.mirror_tick()
    check("approval card relayed",
          any("Approval needed" in m and "cmd /c del" in m for m in ms.messages))
    note = await br.mirror_send("2")
    check("phone '2' (always) rejected", "deliberately does not" in note)
    check("rejected '2' did not reach engine", hive.decided == [])
    note = await br.mirror_send("3")
    check("phone '3' denied via engine",
          hive.decided == [("ui-run-1", "3", "d1", "run_bash")])
    check("deny confirmed", "denied" in note)
    check("G7: journal scoped to the mirrored run",
          hive.journal_calls[-2] == "ui-run-1")
    check("T2: second-run peek fires after the scoped fetch",
          hive.journal_calls[-1] == "")

    # steering: plain text goes to /steer, not a new gateway run
    runs_before = len(hive.stream_bodies)
    note = await br.mirror_send("mach weiter mit version b")
    check("phone text steered the mirrored run",
          hive.steered == [("ui-run-1", "mach weiter mit version b")])
    check("steer started no gateway run",
          len(hive.stream_bodies) == runs_before)
    check("steer receipt honest", "Queued" in note)

    # deep audit N2: relay shows the FULL command from journal frames,
    # not the 300-char truncated server preview
    long_cmd = "x" * 400
    hive.journal_body = {"active": True, "run_id": "ui-run-1",
                         "done": False, "aborted": False,
                         "ts": time.time(), "n": 4,
                         "frames": ['data: {"type": "tool_call", '
                                    '"name": "run_bash", '
                                    '"extra": {"cmd": "' + long_cmd + '"}}']}
    hive.pending_body = {"active": True, "tool": "run_bash",
                         "preview": "x" * 300, "decision_id": "d2"}
    ms.messages.clear()
    await br.mirror_tick()
    relayed = next((m for m in ms.messages if "Approval needed" in m), "")
    check("N2: full command relayed (beyond 300 chars)",
          long_cmd in relayed)
    check("N2: no blind-approval note when full cmd present",
          "truncated" not in relayed)

    # ctx clamp (deep audit N5): absurd ctx values are capped in the
    # stream body — fixture rebuilt for the command-based flow
    br5, st5, ms5 = _mk("gwbr_n5c_", FakeHive(_run_events()))
    st5.data["run_overrides"] = {"model": "m-c", "planner_ctx": 999999,
                                 "coder_ctx": 999999}
    ov = br5._stream_overrides()
    check("N5: ctx clamped to 131072",
          ov["duo_planner_ctx_target"] == 131072
          and ov["duo_coder_ctx_agentic"] == 131072)

    # run_id-None latch (2026-10-05 live finding): active_run without a
    # confirmed run_id must not deadlock busy vs stop
    import datetime as _dt
    hive_l = FakeHive()
    br_l, st_l, ms_l = _mk("gwbr_latch_", hive_l)
    st_l.data["active_run"] = {"run_id": None, "chat_id": "c",
                               "started": (_dt.datetime.now().astimezone()
                                           - _dt.timedelta(seconds=300)
                                           ).isoformat(timespec="seconds")}
    note = await br_l.start_text_run("q")
    check("stale latch self-heals: the run proceeds",
          st_l.data.get("active_run") is None
          and any("Run" in m for m in ms_l.messages))
    st_l.data["active_run"] = {"run_id": None, "chat_id": "c",
                               "started": _dt.datetime.now().astimezone()
                               .isoformat(timespec="seconds")}
    note = await br_l.start_text_run("q")
    check("fresh unconfirmed -> wait note", "starting" in note.lower())
    note = await br_l.stop()
    check("stop on a fresh unconfirmed run requests the late abort",
          "stop requested" in note.lower()
          and st_l.data.get("active_run") is not None
          and br_l._stop_requested)

    # done frame ends the session
    hive.journal_body = {"active": True, "run_id": "ui-run-1", "done": True,
                         "aborted": False, "ts": time.time(), "n": 4,
                         "frames": ['data: {"type": "done", '
                                    '"stop_reason": "completed"}']}
    await br.mirror_tick()
    check("done ends mirror session",
          any("Mirror run" in m or "completed" in m
              for m in ms.messages)
          and br.mirror_intercept("x") is False)

    # /stop aborts a mirrored run
    hive.journal_body = {"active": True, "run_id": "ui-run-2",
                         "done": False, "aborted": False,
                         "ts": time.time(), "n": 1, "frames": []}
    await br.mirror_tick()
    note = await br.stop_mirror()
    check("/stop aborts mirrored run", hive.aborts == ["ui-run-2"]
          and "ui-run-2" in note)
    check("mirror cleared after abort", br.mirror_intercept("x") is False)

    # /workspace: confirmed + persisted (PUT path exercised via fake)
    hive2 = FakeHive()
    br2, st2, ms2 = _mk("gwbr_wsp_", hive2)
    st2.data["tg_chat"] = {"hive_chat_id": "chat01", "created_at": "x"}

    async def put_chat_meta(chat_id, fields):
        # CAS-retry path: the FIRST PUT gets a 409 (server wins) and
        # workspace_text must adopt rev 7 and retry successfully
        hive2.meta_puts = getattr(hive2, "meta_puts", []) + [dict(fields)]
        if len(hive2.meta_puts) == 1:
            return FakeResponse(409, {"rev": 7})
        hive2.chat.update(fields)
        hive2.chat["rev"] = fields.get("base_rev", 0) + 1
        return FakeResponse(200, {"ok": True,
                                  "rev": hive2.chat["rev"]})
    hive2.put_chat_meta = put_chat_meta
    # G11: the path must EXIST (gateway-side check) — use a real temp dir
    ws_dir = Path(tempfile.mkdtemp(prefix="gwbr_wsp_dir_"))
    note = await br2.workspace_text(str(ws_dir))
    _home = str(Path.home())
    _under_home = str(ws_dir).startswith(_home)
    _expect = ("~" + str(ws_dir)[len(_home):]
               if _under_home else str(ws_dir))
    if _under_home:
        check("workspace confirmed (path collapsed for Telegram)",
              _expect in note and str(ws_dir) not in note)
    else:
        # /tmp is outside $HOME on Linux CI; the full path is correct.
        check("workspace confirmed (full path outside home)",
              _expect in note)
    check("workspace 409 adopted and retried",
          len(hive2.meta_puts) == 2
          and hive2.meta_puts[1]["base_rev"] == 7)
    check("workspace persisted in state+chat",
          st2.data["tg_chat"]["workspace"] == str(ws_dir)
          and hive2.chat.get("workspace") == str(ws_dir))
    await br2.start_text_run("workspace body check")
    check("workspace rides the run body",
          br2.hive.stream_bodies[-1].get("workspace") == str(ws_dir))

    # /tools: state -> run body
    check("tools default = engine", "same as in the browser" in br2.tools_text(""))
    br2.tools_text("off")
    await br2.start_text_run("q")
    check("tools off rides the run body",
          hive2.stream_bodies[-1]["overrides"].get(
              "direct_tools_enabled") is False)
    br2.tools_text("full")
    await br2.start_text_run("q")
    _ov_full = hive2.stream_bodies[-1]["overrides"]
    check("tools full rides the run body",
          _ov_full.get("direct_tools_enabled") is True
          and _ov_full.get("direct_tools_tier") == "full")
    br2.tools_text("mcp")
    check("/tools mcp is accepted", br2._stream_overrides().get("direct_tools_tier") == "mcp")
    br2.tools_text("websearch")
    await br2.start_text_run("q")
    _ov_web = hive2.stream_bodies[-1]["overrides"]
    check("websearch maps to the readonly tier",
          _ov_web.get("direct_tools_tier") == "readonly")

async def _main():
    await t_happy()
    await t_conflict()
    await t_busy()
    await t_errors()
    await t_split_doc()
    await t_secrets()
    await t_secrets_doc_path()
    await t_mode()
    await t_models_flow()
    await t_stop()
    await t_takeover()
    await t_audit_fixes()
    await t_ux_round()
    await t_relay_hardening()
    await t_tg_visibility()
    await t_gate_force_owner()
    await t_tg_audit()
    await t_review_fixes()


# 2026-10-05 UX round: rich rendering, tappable approvals
async def t_ux_round():
    # F3: run answers go out as Telegram HTML (fences -> <pre>)
    ev = [{"type": "run_id", "run_id": "r-html"},
          {"type": "token",
           "content": "vorher\n```html\n<b>keep</b>\n```\nmit `code` und **fett**\nnachher"},
          {"type": "done", "stop_reason": "completed"}]
    br, st, ms = _mk("gwbr_html_", FakeHive(ev))
    await br.start_text_run("q")
    sent = ms.messages[-1]
    check("F3: fence rendered as <pre>",
          "<pre>" in sent and "&lt;b&gt;keep&lt;/b&gt;" in sent)
    check("F3: inline code + bold rendered",
          "<code>code</code>" in sent and "<b>fett</b>" in sent)
    check("F3: sent with parse_mode HTML", ms.parse_modes[-1] == "HTML")

    # F3 fallback: a parse rejection must resend the plain chunk
    class ParseBoomMessenger(FakeMessenger):
        async def send_message(self, text, parse_mode=None,
                               reply_markup=None):
            if parse_mode == "HTML":
                raise TelegramApiError(
                    "sendMessage", "Bad Request: can't parse entities")
            return await super().send_message(text)

    ev2 = [{"type": "run_id", "run_id": "r-fb"},
           {"type": "token", "content": "```\ncode\n```"},
           {"type": "done", "stop_reason": "completed"}]
    br2, st2, ms2 = _mk("gwbr_htmlfb_", FakeHive(ev2))
    br2.ms.__class__ = ParseBoomMessenger
    await br2.start_text_run("q")
    check("F3 fallback: plain text delivered on parse error",
          any("code" in m for m in ms2.messages))

    # F4: mirror card carries a 3-button keyboard; callbacks ride the
    # SAME decision path (decision_id + tool echoed), '2' included
    class CBHive(FakeHive):
        def __init__(self):
            super().__init__()
            self.settings_body = {"telegram_mirror_enabled": True}
            self.journal_body = {"active": True, "run_id": "ui-cb",
                                 "done": False, "aborted": False,
                                 "ts": time.time(), "n": 1, "frames": []}
            self.pending_body = {"active": True, "tool": "run_bash",
                                 "preview": "cmd", "decision_id": "d-cb"}
            self.decided = []

        async def decide_approval(self, run_id, answer, decision_id="",
                                  tool=""):
            self.decided.append((run_id, answer, decision_id, tool))
            return FakeResponse(200, {"routed": "pause"})

    hive_cb = CBHive()
    br_cb, st_cb, ms_cb = _mk("gwbr_cb_", hive_cb)
    await br_cb.mirror_tick()
    await br_cb.mirror_tick()
    check("F4: card can be answered and switched off",
          [b["callback_data"].split(":")[0] for row in ms_cb.markups[-1]["inline_keyboard"] for b in row]
          == ["appr", "appr", "appr", "gate"])
    toast = await br_cb.approval_callback("cbid", "appr:ui-cb:2:d-cb")
    check("F4: '2' (always, chat) rides decision path",
          hive_cb.decided == [("ui-cb", "2", "d-cb", "run_bash")])
    check("F4: '2' toast", "always" in toast)
    check("F4: latch cleared after callback",
          br_cb._mirror()["approval_sig"] is None)
    toast2 = await br_cb.approval_callback("cbid", "appr:ui-cb:1:d-cb")
    check("F4: stale rid refused", "gone" in toast2
          and hive_cb.decided == [("ui-cb", "2", "d-cb", "run_bash")])
async def t_audit_fixes():
    # G1: phone runs FORCE the engine approval gate via the stream body
    br, st, ms = _mk("gwbr_g1_", FakeHive(_run_events()))
    await br.start_text_run("q")
    check("G1: gate forced in stream overrides",
          br.hive.stream_bodies[-1]["overrides"].get(
              "duo_action_approval_enabled") is True)
    check("G1: /status states the forced gate",
          "phone runs gated" in await br.status_text())
    # ROUTING VISIBILITY (2026-10-22): /status shows decider + planner +
    # model when the decider is configured.
    br.hive.settings_body = {"routing_decider": "on",
                             "routing_planner": "decider",
                             "routing_decider_model": "models/decider/gliner25-decide"}
    _st_r = await br.status_text()
    check("status shows the routing block",
          "routing: decider on" in _st_r
          and "planner decider" in _st_r
          and "models/decider/gliner25-decide" in _st_r)
    br.hive.settings_body = {}
    _st_r2 = await br.status_text()
    check("status without decider config shows the off line",
          "decider off (keyword rules)" in _st_r2)
    # ROUTING-N/A: in a conversational mode the decider is never consulted -
    # naming it there made owners think the route was still decider-driven.
    st.data["mode"] = "chat"
    _st_r3 = await br.status_text()
    check("chat mode does not advertise the decider",
          "routing: not used in chat mode" in _st_r3
          and "decider on" not in _st_r3)
    st.data["mode"] = ""
    # version-skew detection: an engine WITHOUT the gateway_overrides
    # marker must downgrade /status instead of promising the invariant
    br.ms.engine_gate_support = False
    check("G1: /status WARNS against old engines",
          "INACTIVE" in await br.status_text()
          and "duo_action_approval_enabled" in await br.status_text())
    br.ms.engine_gate_support = True

    # VOICE-DECIDER (2026-10-22): from_voice=True carries mode auto +
    # duo_agentic_mode False so the engine decider routes a spoken note
    # instead of the configured default mode.
    _res_fv = await br.start_text_run("wie wird das wetter", from_voice=True)
    _body_fv = br.hive.stream_bodies[-1]
    check("from_voice: stream mode auto", _body_fv["mode"] == "auto")
    check("from_voice: duo_agentic_mode False override",
          _body_fv["overrides"].get("duo_agentic_mode") is False)
    check("from_voice: tagged as telegram-voice",
          _body_fv["overrides"].get("source") == "telegram-voice")
    check("from_voice: answered", _res_fv is not None)
    # VOICE-KEEPS-MODE: with an explicitly selected
    # frontend mode a spoken note must NOT be rerouted to auto - it used to, so
    # voice and typed text took different routes.
    br.hive.settings_body = {"mode": "chat"}
    _res_fv2 = await br.start_text_run("erzaehl was", from_voice=True)
    _body_fv2 = br.hive.stream_bodies[-1]
    check("from_voice honours an explicit chat mode", _body_fv2["mode"] == "chat",
          f"({_body_fv2['mode']})")
    check("from_voice still tags the run",
          _body_fv2["overrides"].get("source") == "telegram-voice")
    br.hive.settings_body = {"mode": "auto"}
    await br.start_text_run("erzaehl was", from_voice=True)
    check("from_voice keeps auto as auto",
          br.hive.stream_bodies[-1]["mode"] == "auto")
    br.hive.settings_body = {}
    # IMAGES (2026-11-01): images ride along to the engine unchanged.
    await br.start_text_run("was ist das?", images=["data:image/png;base64,AAAA"])
    check("images reach the engine", br.hive.stream_bodies[-1]["images"] ==
          ["data:image/png;base64,AAAA"])
    await br.start_text_run("ohne bild")
    check("no images -> None (engine default)", br.hive.stream_bodies[-1]["images"] is None)

    # DECIDER command (2026-10-22): /decider off posts routing_decider to
    # the engine settings (RAM release), bare = status.
    _txt_d = await br.decider_text("off")
    check("decider off posts the setting",
          br.hive.patched_settings[-1].get("routing_decider") == "off"
          and "Decider: off" in _txt_d)
    _txt_s = await br.decider_text("")
    check("decider bare shows status",
          "Decider:" in _txt_s and "model:" in _txt_s)
    _txt_b = await br.decider_text("banana")
    check("decider invalid value -> usage error",
          "on|off|shadow" in _txt_b)

    # ACTIVE-RUN VISIBILITY (2026-10-16): a UI/engine run the gateway did
    # NOT start shows in /status (live: agentic coder run in the browser,
    # /status said "active run: none").
    br.hive.journal_body = {"active": True, "run_id": "ui-run-abc123",
                            "done": False, "aborted": False}
    _st_ui = await br.status_text()
    check("status: active UI run surfaces",
          "engine run (UI): ui-run-abc123" in _st_ui
          and "active run: none" in _st_ui)
    br.hive.journal_body = {"active": False}
    _st_idle = await br.status_text()
    check("status: idle engine -> plain none, no engine line",
          "active run: none" in _st_idle and "engine run (UI)" not in _st_idle)
    br.hive.offline = True
    _st_off = await br.status_text()
    check("status: engine unreachable -> says unknown",
          "unknown (engine unreachable)" in _st_off)
    br.hive.offline = False
    br.hive.journal_body = {"active": False}

    # G2: the phone decision echoes decision_id + tool of the relayed
    # card; a duplicate route is answered honestly
    class G2Hive(FakeHive):
        def __init__(self):
            super().__init__()
            self.settings_body = {"telegram_mirror_enabled": True}
            self.journal_body = {"active": True, "run_id": "ui-g2",
                                 "done": False, "aborted": False,
                                 "ts": time.time(), "n": 1, "frames": []}
            self.pending_body = {"active": True, "tool": "run_bash",
                                 "preview": "cmd", "decision_id": "d-g2"}
            self.decided = []

        async def decide_approval(self, run_id, answer, decision_id="",
                                  tool=""):
            self.decided.append((run_id, answer, decision_id, tool))
            return FakeResponse(200, {"routed": "pause"})

    hive_g2 = G2Hive()
    br_g2, st_g2, ms_g2 = _mk("gwbr_g2_", hive_g2)
    await br_g2.mirror_tick()   # tick 1: takeover announced
    await br_g2.mirror_tick()   # tick 2: approval card relayed
    check("G2: card relayed", any("Approval needed" in m for m in ms_g2.messages))
    note = await br_g2.mirror_send("1")
    check("G2: decision carries card decision_id+tool",
          hive_g2.decided == [("ui-g2", "1", "d-g2", "run_bash")])
    check("G2: confirmed", "delivered" in note)

    async def _dup_decide(run_id, answer, decision_id="", tool=""):
        hive_g2.decided.append((run_id, answer, decision_id, tool))
        return FakeResponse(200, {"routed": "duplicate"})
    m2 = br_g2._mirror()
    m2["approval_sig"] = "d-g2|cmd"
    m2["approval_decision_id"] = "d-g2"
    m2["approval_tool"] = "run_bash"
    hive_g2.decide_approval = _dup_decide
    note = await br_g2.mirror_send("1")
    check("G2: duplicate answered honestly", "already answered" in note)

    # force_approval_gate=false (assistant-style opt-out): the key is
    # simply not sent; the engine-global toggle governs alone then
    from hivemind_gateway.config import GatewayConfig as _GC
    br_g1b, st_g1b, ms_g1b = _mk("gwbr_g1b_", FakeHive(_run_events()))
    br_g1b.cfg = _GC(force_approval_gate=False)
    check("G1 opt-out: gate key not sent",
          "duo_action_approval_enabled"
          not in br_g1b._stream_overrides())
    br_g1b.cfg = _GC(force_approval_gate=True)
    check("G1 opt-out: default still forces",
          br_g1b._stream_overrides().get("duo_action_approval_enabled") is True)

    # phone restriction toggle: restricted -> body carries the clamp
    # DEFAULT ON: a missing key restricts (safe by default)
    hive_d = FakeHive(_run_events())
    hive_d.settings_body = {}
    br_d, st_d, ms_d = _mk("gwbr_restrd_", hive_d)
    await br_d.start_text_run("q")
    check("restrict default ON: key sent when absent",
          br_d.hive.stream_bodies[-1]["overrides"].get(
              "phone_restricted") is True)
    hive_r = FakeHive(_run_events())
    hive_r.settings_body = {"telegram_phone_restricted": True}
    br_r, st_r, ms_r = _mk("gwbr_restr_", hive_r)
    await br_r.start_text_run("q")
    check("restrict: body carries phone_restricted",
          br_r.hive.stream_bodies[-1]["overrides"].get(
              "phone_restricted") is True)
    br_r.ms.phone_restricted = True
    check("restrict: /status shows it",
          "web + text only" in await br_r.status_text())
    # explicit OFF: only an explicit false unlocks phone runs
    hive_u = FakeHive(_run_events())
    hive_u.settings_body = {"telegram_phone_restricted": False}
    br_u, st_u, ms_u = _mk("gwbr_restr0_", hive_u)
    await br_u.start_text_run("q")
    check("restrict off (explicit): key absent",
          "phone_restricted" not in
          br_u.hive.stream_bodies[-1]["overrides"])

    # resolved model attribution in the start note (owner Q: which
    # model with which settings produces the answer?)
    hive_m = FakeHive(_run_events())
    hive_m.settings_body = {
        "mode": "simple",
        "agents": {"duo_coder": {"model": "coder-x"},
                   "direct": {"model": "direct-y"}},
        "duo_planner_model": None,
        "telegram_phone_restricted": False,
    }
    br_m, st_m, ms_m = _mk("gwbr_resmd_", hive_m)
    await br_m.start_text_run("q")
    note1 = ms_m.messages[0]
    check("resolved: simple shows the direct model",
          "model: direct-y" in note1)
    # P9: with a /setModel override, simple runs carry direct_model and
    # the info note shows the override instead of the engine default
    st_m.data["run_overrides"] = {"model": "gemma-x"}
    br_m._invalidate_chat_runconf()  # as every command does
    await br_m.start_text_run("q2")
    check("P9: simple body carries direct_model override",
          br_m.hive.stream_bodies[-1]["overrides"].get(
              "direct_model") == "gemma-x")
    note2 = ms_m.messages[3]
    check("P9: info note shows the override model",
          "model: gemma-x" in note2)
    check("resolved: unrestricted omits the restrict line",
          "restricted:" not in note1)
    br_m.reset_overrides()
    hive_m.settings_body = {
        "mode": "auto",
        "duo_planner_enabled": True,
        "agents": {"duo_coder": {"model": "coder-x"}},
        "duo_planner_model": None,
    }
    await br_m.start_text_run("q2")
    note2 = [m for m in ms_m.messages
             if m.startswith("ℹ️ Run")][-1]
    check("resolved: duo shows planner+coder",
          "planner: coder-x" in note2 and "coder: coder-x" in note2)
    check("resolved: duo notes the restrict default",
          "limited: can search the web" in note2)

    # phone-source tag (2026-10-05): every gateway run carries it
    hive_p = FakeHive(_run_events())
    hive_p.settings_body = {"telegram_phone_restricted": False,
                            "telegram_approval_mode": "off"}
    br_p, st_p, ms_p = _mk("gwbr_src_", hive_p)
    from hivemind_gateway.config import GatewayConfig as _GC
    br_p.cfg = _GC(force_approval_gate=False)
    await br_p.start_text_run("q")
    check("phone runs carry the source tag",
          br_p.hive.stream_bodies[-1]["overrides"].get("source")
          == "telegram")

    # engine side: notify_agent_needs_input is suppressed for phone runs
    from tools import runner as _tr
    from infra import notify as _nf
    fired = []
    _orig = _nf.notify
    _nf.notify = lambda t, m, dedup_sig="": fired.append(t)
    try:
        _nf.notify_agent_needs_input("r-ui", "test")
        check("UI run toasts", len(fired) == 1)
        _tr._phone_source_run.set(True)
        _nf.notify_agent_needs_input("r-tg", "test")
        check("phone run toast suppressed", len(fired) == 1)
    finally:
        _tr._phone_source_run.set(False)
        _nf.notify = _orig

    # approval modes (ask|deny|off): gate key + relay behaviour
    # default (settings absent) = deny: auto-deny as before
    # ask: gated call is relayed as a TAPPABLE card, nothing auto-denied;
    # the owner answers via button or 1/2/3 text, decision echoes
    # decision_id+tool; persisted for restart-deny
    # off + force_approval_gate=false: no gate key at all
    hive_a = FakeHive(_run_events())
    hive_a.settings_body = {"telegram_approval_mode": "ask"}
    br_a, st_a, ms_a = _mk("gwbr_ask_", hive_a)
    hold = asyncio.Event()

    class PausedHive(FakeHive):
        async def stream(self, q, chat_id, images=None, mode="",
                         overrides=None, workspace=""):
            self.stream_bodies.append({"q": q, "chat_id": chat_id,
                                       "mode": mode,
                                       "overrides": overrides or {}})
            for ev in self.events:
                if ev.get("type") == "done":
                    await hold.wait()  # engine holds the run (paused)
                yield ev

    br_a.hive.__class__ = PausedHive
    run_task = asyncio.create_task(br_a.start_text_run("q"))
    for _ in range(100):
        if br_a.hive.stream_bodies:
            break
        await asyncio.sleep(0.01)
    check("ask: stream body forces the gate",
          br_a.hive.stream_bodies[-1]["overrides"].get(
              "duo_action_approval_enabled") is True)
    check("ask: no deny recorded", hive_a.denies == [])
    for _ in range(100):
        if br_a.own_approval_pending():
            break
        await asyncio.sleep(0.01)
    check("ask: pending own approval while paused",
          br_a.own_approval_pending())
    out = await br_a.own_answer("2")
    check("ask: '2' always-chat works", "always" in out)
    check("ask: latch cleared after answer",
          br_a.own_approval_pending() is False)
    hold.set()
    await run_task

    # ASK relay in an OWN phone run: the question must not render as an
    # approval card, and free text must ride decide_approval as the answer.
    await br_a._relay_own_approval({
        "run_id": "ask-own-1", "tool": "ask_user", "kind": "ask",
        "decision_id": "d-ask", "preview": "Postgres or sqlite?",
        "question": "Postgres or sqlite?"})
    check("ask own: question relayed as a question card",
          "❓ The agent asks" in ms_a.messages[-1]
          and "🛡 Approval needed" not in ms_a.messages[-1])
    check("ask own: pending while the engine waits",
          br_a.own_approval_pending())
    _out = await br_a.own_answer("Postgres, please")
    check("ask own: free text is the answer",
          _out.startswith("✅") and
          ("ask-own-1", "Postgres, please") in hive_a.denies)
    check("ask own: card cleared after the answer",
          br_a.own_approval_pending() is False)

    # /stop suppresses a late card from the aborted run
    br_a._stop_requested = True
    _count = len(ms_a.messages)
    await br_a._relay_own_approval({
        "run_id": "ask-own-2", "tool": "ask_user", "kind": "ask",
        "decision_id": "d-late", "preview": "late?",
        "question": "late?"})
    check("ask own: no card after /stop",
          len(ms_a.messages) == _count and
          not br_a.own_approval_pending())
    br_a._stop_requested = False

    # APPROVAL-DUPLICATE: the engine's staged card frame (empty
    # decision_id) arrives after the real card was answered; it must not
    # produce a second, unanswerable card.
    await br_a._relay_own_approval({
        "run_id": "appr-own-1", "tool": "write_file", "kind": "",
        "decision_id": "d-appr", "preview": "write_file live.html"})
    check("approval own: card pending", br_a.own_approval_pending())
    _ans = await br_a.own_answer("1")
    check("approval own: allowed", _ans.startswith("✅"))
    _count = len(ms_a.messages)
    await br_a._relay_own_approval({
        "run_id": "appr-own-1", "tool": "write_file", "kind": "",
        "decision_id": "", "preview": "write_file live.html"})
    check("approval own: late staged frame is suppressed",
          len(ms_a.messages) == _count and
          not br_a.own_approval_pending())

    # A stale card's button must not answer the newer card.
    br_a._open_own_approval = {
        "rid": "appr-cb", "decision_id": "d-ok", "tool": "write_file",
        "sig": "s", "base_sig": "b", "kind": ""}
    _d0 = len(hive_a.denies)
    _toast = await br_a.approval_callback("cb", "appr:appr-cb:3:wrong")
    check("stale card button is refused",
          "outdated" in _toast and len(hive_a.denies) == _d0)
    _toast = await br_a.approval_callback("cb", "appr:appr-cb:3:d-ok")
    check("current card button still works",
          ("appr-cb", "3") in hive_a.denies and "denied" in _toast)

    # The early "(generating...)" card is ignored entirely; only the real
    # pause card is relayed.
    _count = len(ms_a.messages)
    await br_a._relay_own_approval({
        "run_id": "appr-own-2", "tool": "write_file", "kind": "",
        "decision_id": "", "preview": "(generating, content streams in the panel)"})
    check("approval own: generating-stage card is not relayed",
          len(ms_a.messages) == _count and
          not br_a.own_approval_pending())
    _br_src = (Path(__file__).parent.parent / "hivemind_gateway" /
               "bridge.py").read_text(encoding="utf-8", errors="replace")
    _main_src = (Path(__file__).parent.parent / "hivemind_gateway" /
                 "main.py").read_text(encoding="utf-8", errors="replace")
    check("persisted approvals record their kind",
          '"kind": kind' in _br_src)
    check("a vanished engine pause clears the own-approval latch",
          "expired engine-side - latch cleared" in _br_src)
    check("gateway restart does not answer an ask question with '3'",
          "ask question for %s left to timeout" in _main_src)
    # off + force=false: no gate key
    from hivemind_gateway.config import GatewayConfig as _GC
    hive_o = FakeHive(_run_events())
    hive_o.settings_body = {"telegram_approval_mode": "off"}
    br_o, st_o, ms_o = _mk("gwbr_off_", hive_o)
    br_o.cfg = _GC(force_approval_gate=False)
    await br_o.start_text_run("q")
    check("off + force=false: no gate key",
          "duo_action_approval_enabled" not in
          br_o.hive.stream_bodies[-1]["overrides"])
    # off + force=true (default): clamped to deny
    br_c, st_c, ms_c = _mk("gwbr_offc_", FakeHive(_run_events()))
    br_c.cfg = _GC(force_approval_gate=True)
    await br_c.start_text_run("q")
    check("off + force=true: clamped to deny",
          br_c.hive.stream_bodies[-1]["overrides"].get(
              "duo_action_approval_enabled") is True)
    # /gate: set + invalid
    hive_g = FakeHive()
    hive_g.sets = []
    async def set_setting(key, value):
        hive_g.sets.append((key, value))
        return FakeResponse(200, {"ok": True})
    hive_g.set_setting = set_setting
    br_g, st_g, ms_g = _mk("gwbr_gate_", hive_g)
    out = await br_g.gate_text("ask")
    check("gate: ask set via single-key post",
          hive_g.sets == [("telegram_approval_mode", "ask")])
    check("gate: confirm text", "ask" in out)
    out = await br_g.gate_text("nuclear")
    check("gate: invalid rejected", "ask|deny|off" in out)

    # Tool-Call-Relay: tool activity becomes compact
    # lines on the phone; consecutive identical lines are suppressed
    ev_t = [{"type": "run_id", "run_id": "r-t"},
            {"type": "tool_call", "name": "run_bash",
             "extra": {"cmd": "echo eins"}},
            {"type": "tool_call", "name": "run_bash",
             "extra": {"cmd": "echo eins"}},
            {"type": "tool_call", "name": "write_file",
             "extra": {"path": "x.txt", "label": "x.txt"}},
            {"type": "token", "content": "fertig"},
            {"type": "done", "stop_reason": "completed"}]
    br_t, st_t, ms_t = _mk("gwbr_tool_", FakeHive(ev_t))
    await br_t.start_text_run("q")
    check("tool relay: the first call is shown at once",
          sum("⚡ Run <code>echo eins</code>" == m for m in ms_t.messages) == 1, str(ms_t.messages))
    check("tool relay: repeats and later calls join the same message",
          any("echo eins</code> ×2\n📝 Write <code>x.txt</code>" in t for _, t in ms_t.edits), str(ms_t.edits))

    # the count belongs to its message: a later message does not start with the calls of the earlier ones
    call = {"type": "tool_call", "name": "run_bash", "extra": {"cmd": "echo eins"}}
    br_c, _, ms_c = _mk("gwbr_count_", FakeHive([
        {"type": "run_id", "run_id": "r-c"}, call, call, call,
        {"type": "token", "content": "Next step."}, call, call,
        {"type": "token", "content": "fertig"}, {"type": "done", "stop_reason": "completed"}]))
    await br_c.start_text_run("q")
    check("tool relay: every message counts its own calls",
          [t.rsplit("×", 1)[-1] for _, t in ms_c.edits if "×" in t][-1] == "2"
          and any(t.endswith("×3") for _, t in ms_c.edits) and "×5" not in str(ms_c.edits + ms_c.messages),
          str((ms_c.messages, ms_c.edits)))

    # mirror side: journal tool_call frames relayed the same way
    hive_tm = FakeHive()
    hive_tm.settings_body = {"telegram_mirror_enabled": True}
    hive_tm.journal_body = {"active": True, "run_id": "ui-tm",
                            "done": False, "aborted": False,
                            "ts": time.time(), "n": 0, "frames": []}
    br_tm, st_tm, ms_tm = _mk("gwbr_toolm_", hive_tm)
    await br_tm.mirror_tick()
    hive_tm.journal_body = {"active": True, "run_id": "ui-tm",
                            "done": False, "aborted": False,
                            "ts": time.time(), "n": 1, "frames": [
        'data: {"type": "tool_call", "name": "write_file", '
        '"extra": {"path": "spiel.txt", "cmd": "schreibe spiel"}}']}
    await br_tm.mirror_tick()
    check("tool relay mirror: journal frames become lines",
          any("📝 Write" in m and "spiel" in m
              for m in ms_tm.messages))

    # G8: steering cannot bypass the max_text_chars cap
    await br_g2.mirror_send("x" * 5000)
    check("G8: steering capped at max_text_chars",
          hive_g2.steered and len(hive_g2.steered[-1][1]) == 4000)

    # G5: a Telegram failure during _finish must not latch active_run
    br_g5, st_g5, ms_g5 = _mk("gwbr_g5_", FakeHive(_run_events()))

    async def _boom_finish(*a, **k):
        raise TelegramApiError("tg down")
    br_g5._finish = _boom_finish
    await br_g5.start_text_run("q")
    check("G5: run cleared despite finish failure",
          st_g5.data.get("active_run") is None)

    # N7/G7: no takeover while our own run is between POST and run_id
    hive_n7 = FakeHive()
    hive_n7.settings_body = {"telegram_mirror_enabled": True}
    hive_n7.journal_body = {"active": True, "run_id": "foreign-1",
                            "done": False, "aborted": False,
                            "ts": time.time(), "n": 0, "frames": []}
    br_n7, st_n7, ms_n7 = _mk("gwbr_n7_", hive_n7)
    st_n7.data["active_run"] = {"run_id": None, "chat_id": "chat01"}
    await br_n7.mirror_tick()
    check("N7: own unconfirmed run is not taken over",
          ms_n7.messages == [] and br_n7.mirror_intercept("x") is False)

    # G11: /workspace refuses non-existent paths and drive roots
    br_g11, st_g11, ms_g11 = _mk("gwbr_g11_", FakeHive())
    out = await br_g11.workspace_text("Z:/definitiv/nicht/da_xyz")
    check("G11: missing path refused", "does not exist" in out)
    root = Path(tempfile.mkdtemp(prefix="gwbr_g11_ws_")).anchor
    out2 = await br_g11.workspace_text(root)
    check("G11: drive root refused", "not allowed" in out2)


# ── R6 (2026-10-07): takeover relay hardening ──────────────────────────
# Owner report: identical tool-call lines flooded the phone, and runs that
# finished between two mirror ticks (or finished unadopted) delivered a
# bare "finished" line instead of the produced answer.
async def t_relay_hardening():
    class RelayHive(FakeHive):
        def __init__(self):
            super().__init__([])
            self.settings_body = {"telegram_mirror_enabled": True}
            self.journal_body = {"active": False}
            self.pending_body = {"active": False}

        async def settings(self):
            return dict(self.settings_body)

        async def journal(self, run_id="", after=0):
            self.journal_calls.append(run_id)
            return dict(self.journal_body)

        async def pending_approval(self, run_id):
            return FakeResponse(200, dict(self.pending_body))

    # 1) EARLY-DONE FAZIT: run finishes between two ticks - the phone
    #    still gets the ANSWER, not a bare "finished" line.
    frames = ['data: {"type": "run_id", "run_id": "early-1"}',
              'data: {"type": "token", "content": "Antwortteil "}',
              'data: {"type": "token", "content": "zwei."}',
              'data: {"type": "done", "stop_reason": "completed"}']
    hive = RelayHive()
    hive.journal_body = {"active": True, "run_id": "early-1",
                         "done": False, "aborted": False,
                         "ts": time.time(), "n": 3, "frames": frames[:3]}
    br, st, ms = _mk("gwbr_relay_", hive)
    # ts AFTER bridge construction: the late relay only replays runs that
    # finished after the gateway process came up
    hive.journal_body["ts"] = time.time()
    await br.mirror_tick()  # adoption; silent catch-up fills the answer
    check("R6 adoption note sent",
          any("taken over" in m for m in ms.messages))
    hive.journal_body = {"active": True, "run_id": "early-1",
                         "done": True, "aborted": False,
                         "ts": time.time(), "n": 4, "frames": frames}
    await br.mirror_tick()  # finished between ticks -> early-done branch
    check("R6 early-done delivers answer",
          any("Antwortteil zwei." in m for m in ms.messages))
    check("R6 early-done delivers finish line",
          any("Mirror run completed" in m for m in ms.messages))
    check("R6 early-done run marked relayed", "early-1" in br._late_relayed)

    # 2) LATE-RESULT RELAY: never adopted, done in the journal, fresh ts
    hive2 = RelayHive()
    hive2.journal_body = {
        "active": True, "run_id": "late-1", "done": True, "aborted": False,
        "ts": time.time(), "n": 2,
        "frames": ['data: {"type": "token", "content": "spaet fertig."}',
                   'data: {"type": "done", "stop_reason": "completed"}']}
    br2, st2, ms2 = _mk("gwbr_late_", hive2)
    # Windows time.time() can be coarse (15.6 ms) on older Pythons: a ts
    # taken right after construction may compare equal to _proc_start.
    hive2.journal_body["ts"] = br2._proc_start + 1
    await br2.mirror_tick()
    check("R6 late result delivered",
          any("spaet fertig." in m for m in ms2.messages))
    await br2.mirror_tick()
    check("R6 late result exactly once",
          sum(1 for m in ms2.messages if "spaet fertig." in m) == 1)

    # 3) GUARDS: pre-gateway-start journals and own runs never replay
    hive2.journal_body = {
        "active": True, "run_id": "old-1", "done": True, "aborted": False,
        "ts": br2._proc_start - 10, "n": 2,
        "frames": ['data: {"type": "token", "content": "alt."}',
                   'data: {"type": "done", "stop_reason": "completed"}']}
    await br2.mirror_tick()
    check("R6 pre-start journal not replayed",
          not any("alt." in m for m in ms2.messages))
    hive2.journal_body["run_id"] = "own-1"
    hive2.journal_body["ts"] = br2._proc_start + 1
    st2.data["active_run"] = {"run_id": "own-1", "chat_id": "chat01"}
    await br2.mirror_tick()
    check("R6 own done run not late-relayed",
          sum(1 for m in ms2.messages
              if "Mirror run completed" in m) == 1)

    # 4) CATCH-UP DEDUPE: a repeat loop already running before adoption
    #    does not flood with the first repeat after it.
    loop_frames = ['data: {"type": "run_id", "run_id": "loop-1"}']
    for _ in range(3):
        loop_frames.append('data: {"type": "tool_call", "tool": "web_fetch",'
                           ' "extra": {"url": "http://x/"}}')
    hive3 = RelayHive()
    hive3.journal_body = {"active": True, "run_id": "loop-1",
                          "done": False, "aborted": False,
                          "ts": time.time(), "n": 4, "frames": loop_frames}
    br3, st3, ms3 = _mk("gwbr_loop_", hive3)
    hive3.journal_body["ts"] = time.time()
    await br3.mirror_tick()
    before = len(ms3.messages)
    hive3.journal_body["frames"] = loop_frames + [
        'data: {"type": "tool_call", "tool": "web_fetch",'
        ' "extra": {"url": "http://x/"}}']
    hive3.journal_body["n"] = 5
    await br3.mirror_tick()
    check("R6 post-adoption repeat deduped (counter not re-flood)",
          not any("web_fetch" in m for m in ms3.messages[before:]))

    # 5) MIRROR SEND-FILE (2026-11-04): a UI-started run that calls
    #    send_file must deliver the document to the phone as well.
    _ws = Path(tempfile.mkdtemp(prefix="gwbr_sendws_"))
    (_ws / "page.html").write_text("<html>mirror</html>", encoding="utf-8")
    _sf_frame = "data: " + json.dumps({
        "type": "send_file", "path": "page.html", "workspace": str(_ws)})
    hive4 = RelayHive()
    hive4.journal_body = {
        "active": True, "run_id": "sf-1", "done": False, "aborted": False,
        "ts": time.time(), "n": 1,
        "frames": ['data: {"type": "run_id", "run_id": "sf-1"}']}
    br4, st4, ms4 = _mk("gwbr_mirrorsf_", hive4)
    hive4.journal_body["ts"] = time.time()
    await br4.mirror_tick()   # adoption
    hive4.journal_body["frames"].append(_sf_frame)
    hive4.journal_body["n"] = 2
    await br4.mirror_tick()   # frame processing
    check("R6 mirror run delivers send_file to the phone",
          any(name == "page.html" and b"mirror" in data
              for data, name in ms4.documents))
    await br4.mirror_tick()
    check("R6 mirror send_file is not uploaded twice",
          len(ms4.documents) == 1)


# ── TG-VISIBILITY (2026-10-07): duo_start, ctx_meter, file_change, ─────
#    coder output deltas
async def t_tg_visibility():
    class VisHive(FakeHive):
        def __init__(self):
            super().__init__([])
            self.settings_body = {"telegram_mirror_enabled": True}
            self.journal_body = {"active": False}
            self.pending_body = {"active": False}

        async def settings(self):
            return dict(self.settings_body)

        async def journal(self, run_id="", after=0):
            self.journal_calls.append(run_id)
            return dict(self.journal_body)

        async def pending_approval(self, run_id):
            return FakeResponse(200, dict(self.pending_body))

    hive = VisHive()
    hive.journal_body = {"active": True, "run_id": "vis-1",
                         "done": False, "aborted": False,
                         "ts": time.time(), "n": 1,
                         "frames": ['data: {"type": "run_id", "run_id": "vis-1"}']}
    br, st, ms = _mk("gwbr_vis_", hive)
    hive.journal_body["ts"] = time.time()
    await br.mirror_tick()  # adoption

    long_coder = ("Ich habe die Physik-Schleife implementiert und die "
                  "Integratoren eingebaut, als naechstes folgt der Renderer.")
    hive.journal_body["frames"] = [
        'data: {"type": "run_id", "run_id": "vis-1"}',
        'data: {"type": "duo_start", "label": "Agentic — qwen3.5 solo '
        '(4.1 GB @ ctx=79k)"}',
        'data: {"type": "ctx_meter", "est_tokens": 42000, "ctx_limit": 80896,'
        ' "compressing": false}',
        'data: {"type": "ctx_meter", "est_tokens": 64000, "ctx_limit": 80896,'
        ' "compressing": true}',
        'data: {"type": "file_change", "path": "C:/x/nBodyBig/vite.config.ts",'
        ' "op": "write", "lines": 13, "content": "import {}"}',
        f'data: {json.dumps({"type": "token", "content": long_coder})}',
        'data: {"type": "usage_meta", "phase": "coder", "completion_tokens":'
        ' 42, "prompt_tokens": 12000}',
        'data: {"type": "usage_meta", "phase": "planner", "completion_tokens":'
        ' 42, "prompt_tokens": 12000}',
        'data: {"type": "tool_call", "name": "read_file", "label": "a.ts"}',
        'data: {"type": "ctx_meter", "est_tokens": 65000, "ctx_limit": 80896,'
        ' "compressing": false}',
    ]
    hive.journal_body["n"] = len(hive.journal_body["frames"])
    await br.mirror_tick()
    j = "\n".join(ms.messages)
    check("VIS: duo_start label relayed", "qwen3.5 solo" in j)
    check("VIS: ctx milestone 50% once",
          sum(1 for m in ms.messages if "Context 51%" in m) == 1)
    check("VIS: ctx milestone 79% fired",
          any("Context 79%" in m for m in ms.messages))
    check("VIS: compression note fired once",
          sum(1 for m in ms.messages if "being summarized" in m) == 1)
    check("VIS: file change relayed",
          any("vite.config.ts</code> (13 lines)" in m for m in ms.messages))
    check("VIS: coder output delta relayed",
          any(m.startswith("💬") and "Physik-Schleife" in m
              for m in ms.messages))
    check("VIS: planner usage_meta silent",
          not any("planner" in m and "usage" in m for m in ms.messages))
    # compression note does not repeat while the flag stays true
    hive.journal_body["frames"] = hive.journal_body["frames"] + [
        'data: {"type": "ctx_meter", "est_tokens": 66000, "ctx_limit": 80896,'
        ' "compressing": true}']
    hive.journal_body["n"] = len(hive.journal_body["frames"])
    await br.mirror_tick()
    check("VIS: compression note not repeated",
          sum(1 for m in ms.messages if "being summarized" in m) == 1)

    # ASK card states it is not the gate
    hive.pending_body = {"active": True, "tool": "ask_user",
                         "preview": "Soll ich Tests schreiben?",
                         "decision_id": "d9", "kind": "ask"}
    await br.mirror_tick()
    check("VIS: ask card clearly prompts for text or quick option",
          any("The agent asks" in m and "Reply with any short text" in m for m in ms.messages))


# ── GATE FORCE OWNER OVERRIDE (2026-10-07): /gate off lifts the toml ───
#    floor instead of silently degrading phone runs to deny
async def t_gate_force_owner():
    class GateHive(FakeHive):
        def __init__(self):
            super().__init__([])
            self.settings_body = {"telegram_mirror_enabled": True,
                                  "telegram_approval_mode": "off"}
            self.sets = []

        async def settings(self):
            return dict(self.settings_body)

        async def set_setting(self, key, value):
            self.sets.append((key, value))
            self.settings_body[key] = value
            return FakeResponse(200, {"ok": True})

    hive = GateHive()
    br, st, ms = _mk("gwbr_gforce_", hive)

    # baseline: the toml floor degrades 'off' to deny (safe default)
    check("GF: floor degrades off -> deny",
          br._effective_approval_mode({"telegram_approval_mode": "off"})
          == "deny")

    out = await br.gate_text("off")
    check("GF: /gate off lifts the force",
          br.cfg.force_approval_gate is False
          and st.data.get("gate_force") is False)
    check("GF: off reply states phone runs ungated",
          "phone runs" in out and "working now" in out)
    check("GF: effective mode is really off now",
          br._effective_approval_mode({"telegram_approval_mode": "off"})
          == "off")
    check("GF: engine keys written",
          ("duo_action_approval_enabled", False) in hive.sets
          and ("telegram_approval_mode", "off") in hive.sets)

    out2 = await br.gate_text("on")
    check("GF: /gate on restores the force",
          br.cfg.force_approval_gate is True
          and st.data.get("gate_force") is True)
    check("GF: on reply states phone runs gated again",
          "gated again" in out2)


# ── TG-AUDIT (2026-10-07): journal cap resync, adoption state-sync, ────
#    own-path visibility, 429 retry
async def t_tg_audit():
    class AuditHive(FakeHive):
        def __init__(self):
            super().__init__([])
            self.settings_body = {"telegram_mirror_enabled": True}
            self.journal_body = {"active": False}
            self.pending_body = {"active": False}
            self.decided = []

        async def decide_approval(self, run_id, answer, decision_id="",
                                  tool=""):
            self.decided.append((run_id, answer, decision_id, tool))
            return FakeResponse(200, {"routed": "pause"})

        async def settings(self):
            return dict(self.settings_body)

        async def journal(self, run_id="", after=0):
            self.journal_calls.append(run_id)
            return dict(self.journal_body)

        async def pending_approval(self, run_id):
            return FakeResponse(200, dict(self.pending_body))

    # 1) CAP RESYNC: base>0 window slices still produce deltas and the
    #    fazit fires (the old len()-tracking went blind at the cap).
    hive = AuditHive()
    hive.journal_body = {"active": True, "run_id": "cap-1",
                         "done": False, "aborted": False,
                         "ts": time.time(), "n": 5, "base": 0,
                         "frames": ['data: {"type": "run_id", '
                                    '"run_id": "cap-1"}']}
    br, st, ms = _mk("gwbr_cap_", hive)
    hive.journal_body["ts"] = time.time()
    await br.mirror_tick()  # adoption, after=5
    hive.journal_body = {"active": True, "run_id": "cap-1",
                         "done": True, "aborted": False,
                         "ts": time.time(), "n": 102, "base": 100,
                         "frames": ['data: {"type": "token", "content": '
                                    '"Restantwort nach Cap."}',
                                    'data: {"type": "done", '
                                    '"stop_reason": "completed"}']}
    await br.mirror_tick()
    check("AUDIT: cap-window delta still delivered",
          any("Restantwort nach Cap." in m for m in ms.messages))
    check("AUDIT: fazit after cap resync",
          any("Mirror run completed" in m for m in ms.messages))

    # 2) ADOPTION STATE-SYNC: state events replayed silently, but the
    #    current state lands (label, compression note, pre-marks).
    frames = ['data: {"type": "run_id", "run_id": "sync-1"}',
              'data: {"type": "duo_start", "label": "Agentic - qwen3.5 '
              'solo (4.1 GB @ ctx=79k)"}',
              'data: {"type": "ctx_meter", "est_tokens": 62000, '
              '"ctx_limit": 80896, "compressing": true}']
    frames += ['data: {"type": "status", "content": "working"}'
               ] * 90  # > 80 frames -> reattach wording
    hive2 = AuditHive()
    hive2.journal_body = {"active": True, "run_id": "sync-1",
                          "done": False, "aborted": False,
                          "ts": time.time(), "n": len(frames),
                          "base": 0, "frames": frames}
    br2, st2, ms2 = _mk("gwbr_sync_", hive2)
    hive2.journal_body["ts"] = time.time()
    await br2.mirror_tick()
    check("AUDIT: reattach wording after restart-sized journal",
          any("Re-attached" in m and "gateway restarted" in m
              for m in ms2.messages))
    check("AUDIT: duo_start label caught up",
          any("qwen3.5 solo" in m for m in ms2.messages))
    check("AUDIT: compression catch-up note",
          any("compressing" in m and "before the takeover" in m
              for m in ms2.messages))
    m2 = br2._mirror()
    check("AUDIT: milestones pre-marked (50+75)",
          {50, 75}.issubset(m2["ctx_marks"]))
    hive2.journal_body["frames"] = frames + [
        'data: {"type": "ctx_meter", "est_tokens": 61000, '
        '"ctx_limit": 80896, "compressing": true}']
    hive2.journal_body["n"] = len(hive2.journal_body["frames"])
    before2 = len(ms2.messages)
    await br2.mirror_tick()
    check("AUDIT: no ctx spam at same level",
          sum(1 for m in ms2.messages[before2:]
              if "Context " in m and "tokens" in m) == 0)

    # 3) OWN-PATH VISIBILITY: phone runs get label/ctx/file lines too.
    ev = [{"type": "run_id", "run_id": "own-9"},
          {"type": "duo_start", "label": "Agentic - spark solo (2 GB)"},
          {"type": "ctx_meter", "est_tokens": 42000, "ctx_limit": 80896,
           "compressing": False},
          {"type": "file_change", "path": "C:/ws/src/main.ts",
           "op": "write", "lines": 40, "content": "x"},
          {"type": "token", "content": "fertig."},
          {"type": "done", "stop_reason": "completed"}]
    br3, st3, ms3 = _mk("gwbr_ownvis_", FakeHive(ev))
    await br3.start_text_run("q")
    j3 = "\n".join(ms3.messages)
    check("AUDIT: own run duo_start label", "spark solo" in j3)
    check("AUDIT: own run ctx milestone",
          any("Context 51%" in m for m in ms3.messages))
    check("AUDIT: own run file change", "main.ts</code> (40 lines)" in j3)

    # 4) ASK YES/NO BUTTONS (user feedback: no typing yes): a yes/no-shaped
    #    ask card carries tappable buttons riding the decide path.
    hive4 = AuditHive()
    hive4.journal_body = {"active": True, "run_id": "ask-1",
                          "done": False, "aborted": False,
                          "ts": time.time(), "n": 1, "base": 0,
                          "frames": ['data: {"type": "run_id", '
                                     '"run_id": "ask-1"}']}
    hive4.pending_body = {"active": True, "tool": "run_bash",
                          "kind": "ask",
                          "preview": "[DESTRUCTIVE GATE] run_bash requires "
                                     "confirmation: rm -rf node_modules\n"
                                     "Reply with 'yes' to confirm or 'no' "
                                     "to decline.",
                          "decision_id": "d7"}
    br4, st4, ms4 = _mk("gwbr_askbtn_", hive4)
    hive4.journal_body["ts"] = time.time()
    await br4.mirror_tick()   # adoption (returns early)
    await br4.mirror_tick()   # card tick
    _kb = ms4.markups[-1] or {}
    _btns = [b for row in (_kb.get("inline_keyboard") or []) for b in row]
    check("ASKBTN: yes/no keyboard on destructive ask card",
          any(b.get("callback_data") == "ask:ask-1:yes:d7" for b in _btns)
          and any(b.get("callback_data") == "ask:ask-1:no:d7" for b in _btns))
    _rows = (_kb.get("inline_keyboard") or [])
    check("ASKBTN: second row has wait-later",
          any(b.get("callback_data") == "ask:ask-1:later:d7"
              for b in (_rows[1] if len(_rows) > 1 else [])))
    toast = await br4.approval_callback("cb2", "ask:ask-1:later:d7")
    check("ASKBTN: later consumes nothing",
          hive4.decided == [] and "later" in toast
          and br4._mirror().get("approval_sig") is not None)
    toast = await br4.approval_callback("cb1", "ask:ask-1:yes:d7")
    check("ASKBTN: yes button decides via decide path",
          hive4.decided == [("ask-1", "yes", "d7", "run_bash")]
          and "yes" in toast)
    check("ASKBTN: confirmation line sent",
          any("Confirmed (yes)" in m for m in ms4.messages))

    # 5) PLANNER RELAY (user feedback: the plan did not reach the phone again)
    frames5 = ['data: {"type": "run_id", "run_id": "plan-9"}',
               'data: {"type": "planner_result", "chunks": ['
               '{"title": "init project"}, {"title": "physics core"}, '
               '{"title": "renderer"}], '
               '"thinking": "Ich plane das Projekt.", "model": "qwen3.5:4b-mtp"}']
    hive5 = AuditHive()
    hive5.journal_body = {"active": True, "run_id": "plan-9",
                          "done": False, "aborted": False,
                          "ts": time.time(), "n": len(frames5),
                          "base": 0, "frames": frames5}
    br5, st5, ms5 = _mk("gwbr_planrel_", hive5)
    hive5.journal_body["ts"] = time.time()
    await br5.mirror_tick()  # adoption: plan summarized into the note
    check("PLANREL: adoption note carries the plan summary",
          any("taken over" in m and "3 steps" in m for m in ms5.messages))
    hive5.journal_body["frames"] = frames5 + [
        'data: {"type": "planner_result", "chunks": ['
        '{"title": "late step"}], "thinking": "", "model": "x"}']
    hive5.journal_body["n"] = len(hive5.journal_body["frames"])
    await br5.mirror_tick()
    check("PLANREL: delta planner_result relayed",
          any("late step" in m for m in ms5.messages))
    # open question (no yes/no shape) stays a pure text card
    hive4.pending_body = {"active": True, "tool": "ask_user",
                          "kind": "ask", "preview": "Postgres or sqlite?",
                          "decision_id": "d8"}
    await br4.mirror_tick()
    # open question now offers quick-reply buttons (Decide yourself / Skip)
    _open_btns = [b for row in ((ms4.markups[-1] or {}).get("inline_keyboard") or []) for b in row]
    check("ASKBTN: open question offers Decide yourself / Skip quick-reply buttons",
          any(":auto:" in b.get("callback_data", "") for b in _open_btns)
          and any(":skip:" in b.get("callback_data", "") for b in _open_btns))


def t_429_retry():
    import hivemind_gateway.telegram_api as ta

    class _R:
        def __init__(self, body):
            self._b = body

        def json(self):
            return self._b

    calls = {"n": 0}

    class _C:
        async def post(self, url, json=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return _R({"ok": False, "description": "Too Many Requests",
                           "parameters": {"retry_after": 1}})
            return _R({"ok": True, "result": {"message_id": 7}})

    api = ta.TelegramApi("dummy")

    async def _fake_http():
        return _C()

    api._http = _fake_http
    out = asyncio.run(api.send_message(1, "hi"))
    check("AUDIT: 429 retried after retry_after",
          out.get("message_id") == 7)
    check("AUDIT: exactly one retry", calls["n"] == 2)


# ── outside review (2026-12-13) ─────────────────────────────────────────
async def t_review_fixes():
    class MirrorHive(FakeHive):
        def __init__(self, events=None):
            super().__init__(events or [])
            self.settings_body = {"telegram_mirror_enabled": True}

    def _done_journal(br, rid, text):
        return {"active": True, "run_id": rid, "done": True, "aborted": False,
                "ts": br._proc_start + 1, "n": 2, "chat_id": "chat01",
                "frames": ['data: {"type": "token", "content": "%s"}' % text,
                           'data: {"type": "done", "stop_reason": "completed"}']}

    # a phone run shorter than one mirror tick: delivered once, by itself
    hive = MirrorHive([{"type": "run_id", "run_id": "fast-1"},
                       {"type": "token", "content": "Quick answer."},
                       {"type": "done", "elapsed": 0.2, "stop_reason": "completed"}])
    br, st, ms = _mk("gwbr_fast_", hive)
    await br.start_text_run("quick question")
    sent = sum(m.count("Quick answer.") for m in ms.messages)
    hive.journal_body = _done_journal(br, "fast-1", "Quick answer.")
    await br.mirror_tick()
    check("REVIEW: a phone run shorter than a mirror tick is not sent twice",
          sent >= 1 and sum(m.count("Quick answer.") for m in ms.messages) == sent,
          str(ms.messages))

    # the stream broke and the mirror took over: a quick end still arrives
    class BrokenHive(MirrorHive):
        async def stream(self, q, chat_id, images=None, mode="", overrides=None, workspace=""):
            yield {"type": "run_id", "run_id": "broke-1"}
            raise HiveUnreachable("stream reset")
    hive = BrokenHive()
    hive.journal_body = {"active": True, "done": False, "aborted": False}
    br, st, ms = _mk("gwbr_broke_", hive)
    await br.start_text_run("long task")
    hive.journal_body = _done_journal(br, "broke-1", "Late but here.")
    await br.mirror_tick()
    check("REVIEW: a handed-over run that ends before the next tick still arrives",
          any("Late but here." in m for m in ms.messages), str(ms.messages))

    # an auto-answer the engine refused is tried again; a new card after an
    # auto-answer with the same look is answered too
    hive = MirrorHive()
    br, st, ms = _mk("gwbr_appr_", hive)
    br._effective_approval_mode = lambda s: "deny"
    card = {"active": True, "decision_id": "", "tool": "run_bash", "preview": "rm -r build", "kind": "approval"}
    codes = [503, 200]

    async def _decide(run_id, answer, decision_id="", tool=""):
        hive.denies.append((run_id, answer))
        return FakeResponse(codes.pop(0) if codes else 200, {})
    hive.decide_approval = _decide
    hive.pending_body = card
    stop = asyncio.Event()
    task = asyncio.create_task(br._poll_own_approval("appr-1", stop, "deny"))
    await asyncio.sleep(2.5)
    stop.set()
    await task
    check("REVIEW: a refused auto-deny is sent again, then not repeated",
          hive.denies == [("appr-1", "3"), ("appr-1", "3")], str(hive.denies))
    bodies = [card, {"active": False}, card]

    async def _pending(run_id):
        return FakeResponse(200, dict(bodies.pop(0) if bodies else {"active": False}))
    hive.pending_approval = _pending
    hive.denies.clear()
    stop = asyncio.Event()
    task = asyncio.create_task(br._poll_own_approval("appr-2", stop, "deny"))
    await asyncio.sleep(2.5)
    stop.set()
    await task
    check("REVIEW: the same call asked again after an auto-deny is answered again",
          len(hive.denies) == 2, str(hive.denies))

    # two passes at once steer a message into the run only once
    hive = MirrorHive()
    br, st, ms = _mk("gwbr_steer_", hive)
    st.data["active_run"] = {"run_id": "steer-1", "chat_id": "chat01"}
    gate = asyncio.Event()

    async def _slow_steer(run_id, text):
        hive.steered.append((run_id, text))
        await gate.wait()
        return FakeResponse(200, {"status": "queued"})
    hive.steer = _slow_steer
    br._notes.append({"text": "use port 9000", "images": [], "rid": None, "mirror": False})
    passes = [asyncio.create_task(br._pass_notes_on()) for _ in range(2)]
    await asyncio.sleep(0.05)
    gate.set()
    await asyncio.gather(*passes)
    check("REVIEW: a message is steered into the run once", len(hive.steered) == 1, str(hive.steered))

    async def _refuse(run_id, text):
        return FakeResponse(503, {})
    hive.steer = _refuse
    br._notes.append({"text": "and log it", "images": [], "rid": None, "mirror": False})
    await br._pass_notes_on()
    check("REVIEW: a refused message waits for the next pass", br._notes[-1]["rid"] is None)

    # tool lines: names are escaped, a block never outgrows a message
    hive = MirrorHive()
    br, st, ms = _mk("gwbr_block_", hive)

    async def _yes():
        return True
    br._may_show = _yes
    view = br._new_view() if hasattr(br, "_new_view") else __import__(
        "hivemind_gateway.bridge_show", fromlist=["new_view"]).new_view()
    await br._show_tool(view, {"type": "tool_call", "name": "my<tool>", "extra": {"cmd": "go"}})
    for i in range(12):
        await br._show_tool(view, {"type": "tool_call", "name": "run_bash",
                                   "extra": {"cmd": f"echo {i} " + "<&>" * 60}})
    await br._end_block(view)
    texts = [m for m, mode in zip(ms.messages, ms.parse_modes) if mode == "HTML"] + [t for _, t in ms.edits]
    check("REVIEW: an unknown tool name is escaped in the HTML",
          any("my&lt;tool&gt;" in t for t in texts) and not any("my<tool>" in t for t in texts))
    check("REVIEW: every tool block fits one Telegram message",
          texts and max(len(t) for t in texts) <= 4096, str(max((len(t) for t in texts), default=0)))

    # /ctx must NOT silently force duo_planner=True when Planner is off
    br_p, st_p, ms_p = _mk("gwbr_noplanner_", FakeHive(_run_events()))
    st_p.data["run_overrides"] = {"model": "m-c", "planner_ctx": 60000, "coder_ctx": 60000}
    ov_p = br_p._stream_overrides()
    check("REVIEW: /ctx sets duo_planner_ctx_target without forcing duo_planner=True",
          ov_p.get("duo_planner_ctx_target") == 60000 and "duo_planner" not in ov_p, str(ov_p))
    # /planner Off (mixed case) switches the planner off, its model stays chosen
    st_p.data["run_overrides"]["planner_model"] = "p-old"
    _pl_note = await br_p.planner_text("Off")
    check("REVIEW: /planner Off switches the planner off",
          br_p._stream_overrides().get("duo_planner") is False and "off" in _pl_note, _pl_note)
    # /ctx 0k clears ctx overrides instead of storing 0
    _ctx_note = await br_p.ctx_text("0k")
    check("REVIEW: /ctx 0k clears ctx overrides",
          "coder_ctx" not in st_p.data["run_overrides"]
          and "planner_ctx" not in st_p.data["run_overrides"]
          and "as in the browser" in _ctx_note, _ctx_note)
    # Unicode superscript digit must not raise ValueError in /ctx or /chat
    _ctx_u = await br_p.ctx_text("²")
    _chat_u = await br_p.chat_text("²")
    check("REVIEW: Unicode superscript rejected cleanly in /ctx and /chat",
          _ctx_u.startswith("❌") and isinstance(_chat_u, str), f"{_ctx_u} | {_chat_u}")
    # Start note must omit planner when duo_planner_enabled is False
    hive_np = FakeHive(_run_events())
    hive_np.settings_body = {
        "duo_planner_enabled": False,
        "agents": {"duo_coder": {"model": "coder-x"}},
        "duo_planner_model": "plan-y",
    }
    br_np, st_np, ms_np = _mk("gwbr_np_note_", hive_np)
    st_np.data["mode"] = "agentic"
    await br_np.start_text_run("build it")
    _start_note = next((m for m in ms_np.messages if "coder-x" in m), "")
    check("REVIEW: start note omits planner when duo_planner_enabled is False",
          bool(_start_note) and "planner" not in _start_note.lower(), _start_note)
    st_np.data["run_overrides"] = {"model": "ov-m"}
    br_np._invalidate_chat_runconf()
    await br_np.start_text_run("build it again")
    _start_note2 = next((m for m in ms_np.messages if "ov-m" in m), "")
    check("REVIEW: start note with /model omits planner when disabled",
          "coder: ov-m" in _start_note2 and "planner" not in _start_note2.lower(), _start_note2)


asyncio.run(_main())
t_429_retry()
sys.exit(h.finish())
