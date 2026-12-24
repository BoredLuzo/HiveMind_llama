"""Regression tests for v1.8.1:
1. GitHub token & API error diagnostics (diagnose_github_response, probe_github_token).
2. run_bash git push guard (force push always blocked, policy=off blocked, policy=ask gated).
3. Telegram Gateway 1.8.1 polish (setMyCommands payload, backslash/typo suggestions,
   phone approval for git_push/git_repo under /gate off, /git command).
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_PASS = 0
_FAIL = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  PASS: {label}")
    else:
        _FAIL += 1
        print(f"  FAIL: {label}{detail}")


def done() -> None:
    print(f"\n{_PASS} passed, {_FAIL} failed")
    sys.exit(1 if _FAIL else 0)


from hive_functions import git_tools as GT
from tools.handlers import exec_tools as EX
from tools.handlers import git_tools as HGIT
from tools import runner as R
from hivemind_gateway import commands as GW_CMD
from hivemind_gateway.bridge import RunBridge


# ── 1. GitHub error diagnostics ─────────────────────────────────────────────
d401 = GT.diagnose_github_response(401, json.dumps({"message": "Bad credentials"}), {}, token="ghp_SECRET123")
check("401 diagnosed as token_invalid with actionable next_step",
      d401["state"] == "token_invalid" and "401" in d401["reason"] and "ghp_SECRET123" not in d401["reason"])

d403_fg = GT.diagnose_github_response(
    403,
    json.dumps({"message": "Resource not accessible by personal access token"}),
    {},
    action="create",
    repo_name="demo",
    token="github_pat_ABC123",
)
check("403 fine-grained PAT on create diagnosed cleanly",
      d403_fg["state"] == "fine_grained_cannot_create"
      and "fine-grained" in d403_fg["reason"].lower()
      and "Administration: Read and write" in d403_fg["next_step"])

d403_scope = GT.diagnose_github_response(
    403,
    json.dumps({"message": "Forbidden"}),
    {"X-OAuth-Scopes": "read:user"},
    action="create",
    token="ghp_CLASSIC123",
)
check("403 classic PAT missing repo scope diagnosed cleanly",
      d403_scope["state"] == "missing_scope" and "repo" in d403_scope["next_step"].lower())

d403_rate = GT.diagnose_github_response(
    403,
    json.dumps({"message": "API rate limit exceeded"}),
    {"X-RateLimit-Remaining": "0"},
)
check("403 rate limit diagnosed as rate_limited", d403_rate["state"] == "rate_limited")

d403_sso = GT.diagnose_github_response(
    403,
    json.dumps({"message": "Resource protected by organization SAML enforcement"}),
    {"X-GitHub-SSO": "required; url=https://github.com/orgs/x/sso"},
)
check("403 SAML SSO diagnosed as sso_required", d403_sso["state"] == "sso_required")

d404 = GT.diagnose_github_response(404, json.dumps({"message": "Not Found"}), {})
check("404 diagnosed as missing_or_invisible", d404["state"] == "missing_or_invisible")

d422 = GT.diagnose_github_response(
    422,
    json.dumps({"message": "Repository creation failed.", "errors": [{"message": "name already exists on this account"}]}),
    {},
    action="create",
    repo_name="my-app",
)
check("422 already exists diagnosed with repo name",
      d422["state"] == "already_exists" and "my-app" in d422["reason"])


class _FakeResp:
    def __init__(self, status_code: int, body: dict, headers: dict | None = None):
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body)
        self.headers = headers or {}

    def json(self):
        return self._body


class _FakeClient:
    def __init__(self, resp: _FakeResp):
        self._resp = resp

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, *a, **kw):
        return self._resp


import httpx as _hx

with mock.patch.object(_hx, "AsyncClient", return_value=_FakeClient(
    _FakeResp(200, {"login": "octocat"}, {"X-OAuth-Scopes": "repo, workflow"})
)):
    p_ok = asyncio.run(GT.probe_github_token("ghp_test123"))
check("probe_github_token classic with repo -> ok & can_create_repos=True",
      p_ok["ok"] is True and p_ok["can_create_repos"] is True and p_ok["login"] == "octocat")

with mock.patch.object(_hx, "AsyncClient", return_value=_FakeClient(
    _FakeResp(200, {"login": "octocat"}, {"X-OAuth-Scopes": "read:user"})
)):
    p_noscope = asyncio.run(GT.probe_github_token("ghp_test123"))
check("probe_github_token classic missing repo -> missing_scope",
      p_noscope["ok"] is False and p_noscope["state"] == "missing_scope" and p_noscope["can_create_repos"] is False)

with mock.patch.object(_hx, "AsyncClient", return_value=_FakeClient(
    _FakeResp(200, {"login": "octocat"}, {})
)):
    p_fg = asyncio.run(GT.probe_github_token("github_pat_test123"))
check("probe_github_token fine-grained -> ok_fine_grained, creating repos unknown",
      p_fg["ok"] is True and p_fg["state"] == "ok_fine_grained" and p_fg["can_create_repos"] is None)


# The token never goes to api.github.com when it belongs to another host.
_sent: list = []
with mock.patch.object(GT, "_load_settings", return_value={"git_repo_url": "https://gitlab.com/me/app.git"}), \
     mock.patch.object(_hx, "AsyncClient", side_effect=lambda *a, **k: _sent.append(1) or _FakeClient(_FakeResp(200, {}))):
    p_gl = asyncio.run(GT.probe_github_token("glpat_x"))
check("probe_github_token keeps a non-GitHub token away from GitHub",
      not _sent and p_gl["state"] == "not_github")

# ── 2. run_bash git push guard ──────────────────────────────────────────────
check("_detect_bash_git_push detects normal push", EX._detect_bash_git_push("git push origin main") == (True, False))
check("_detect_bash_git_push detects force push (-f)", EX._detect_bash_git_push("git push -f origin main") == (True, True))
check("_detect_bash_git_push detects --force-with-lease", EX._detect_bash_git_push("git -C sub push --force-with-lease") == (True, True))
check("_detect_bash_git_push ignores git status", EX._detect_bash_git_push("git status && git diff") == (False, False))
for _cmd, _want in (
    ("bash -c 'git push -f'", (True, True)),
    ("sh -c \"git push\"", (True, False)),
    ('"C:/Program Files/Git/bin/git.exe" push -f', (True, True)),
    ("/usr/bin/git push", (True, False)),
    ("git push origin +main", (True, True)),
    ("git push -fu origin main", (True, True)),
    ("git push --mirror", (True, True)),
    ("git push -u origin feature/x", (True, False)),
    ("git commit -m 'push it'", (False, False)),
):
    check(f"_detect_bash_git_push {_cmd!r}", EX._detect_bash_git_push(_cmd) == _want)

with tempfile.TemporaryDirectory() as td:
    ws = Path(td)
    res_force = asyncio.run(EX._inline_tool_run_bash({"cmd": "git push --force origin main"}, ws, str(ws)))
    check("run_bash blocks git push --force", "RUN_BASH_BLOCKED" in res_force)

    with mock.patch.object(HGIT, "_current_push_policy", return_value="off"):
        res_off = asyncio.run(EX._inline_tool_run_bash({"cmd": "git push origin main"}, ws, str(ws)))
    check("run_bash blocks git push when policy=off", "RUN_BASH_BLOCKED" in res_off)

with mock.patch.object(R, "_git_model_push_policy", return_value="ask"), \
     mock.patch.object(R, "_approval_gate_on", return_value=False):
    check("runner gates run_bash(git push) under policy=ask even when global gate off",
          R._needs_approval("run_bash", False, {"cmd": "git push origin main"}) is True)
    check("runner does NOT gate run_bash(git status) when global gate off",
          R._needs_approval("run_bash", False, {"cmd": "git status"}) is False)


# ── 3. Telegram Gateway 1.8.1 polish ────────────────────────────────────────
payload = GW_CMD.bot_commands_payload()
check("bot_commands_payload excludes pair and includes git",
      all(c["command"] != "pair" for c in payload)
      and any(c["command"] == "git" for c in payload)
      and all(c["command"].islower() and len(c["description"]) <= 256 for c in payload))

check("suggest_command suggests status for /stauts", GW_CMD.suggest_command("/stauts") == "status")
check("suggest_command suggests help for \\help", GW_CMD.suggest_command("\\help") == "help")
check("suggest_command returns None for nonsense", GW_CMD.suggest_command("/zzzzzzzz") is None)


class _FakeHive:
    def __init__(self):
        self.set_calls: list[tuple[str, object]] = []
        self.decided: list[tuple] = []

    async def settings(self):
        return {
            "telegram_approval_mode": "off",
            "duo_action_approval_enabled": False,
            "git_model_push_policy": "ask",
            "workspace": "",
        }

    async def set_setting(self, k, v):
        self.set_calls.append((k, v))
        return mock.Mock(status_code=200)

    async def git_status(self, workspace=""):
        return {"branch": "main", "workspace_remote": "https://github.com/demo/app.git"}

    async def decide_approval(self, *a, **kw):
        self.decided.append((a, kw))
        return mock.Mock(status_code=200)


class _FakeState:
    def __init__(self):
        self.data = {}

    def save(self):
        pass


class _FakeCfg:
    force_approval_gate = False
    update_max_age_s = 60


fake_hive = _FakeHive()
bridge = RunBridge(fake_hive, _FakeState(), _FakeCfg(), mock.Mock())
relayed: list[dict] = []


async def _fake_relay(ev):
    relayed.append(ev)


bridge._relay_own_approval = _fake_relay
verdict = asyncio.run(bridge._settle_approval(
    {"run_id": "r1", "decision_id": "d1", "tool": "git_push", "preview": "git push origin (main)", "kind": "approval"},
    "off",
))
check("_settle_approval relays git_push card even under /gate off when git_model_push_policy=ask",
      verdict == "asked" and len(relayed) == 1 and len(fake_hive.decided) == 0)

git_info = asyncio.run(bridge.git_text(""))
check("/git bare shows branch, origin, and policy",
      "main" in git_info and "https://github.com/demo/app.git" in git_info and "ask" in git_info)

git_set = asyncio.run(bridge.git_text("auto"))
check("/git auto updates git_model_push_policy",
      "auto" in git_set and ("git_model_push_policy", "auto") in fake_hive.set_calls)


# ── 4. Cleaned-up approval & ask_user cards (buttons stripped on resolve) ───
class _FakeMs:
    def __init__(self):
        self.sent: list[tuple[str, dict | None]] = []
        self.edits: list[tuple[int, str, dict | None]] = []
        self._next_id = 100

    async def send_message(self, text, parse_mode=None, reply_markup=None):
        self._next_id += 1
        self.sent.append((text, reply_markup))
        return {"message_id": self._next_id}

    async def edit_message(self, message_id, text, reply_markup=None, parse_mode=None):
        self.edits.append((message_id, text, reply_markup))


ms2 = _FakeMs()
hive2 = _FakeHive()
br2 = RunBridge(hive2, _FakeState(), _FakeCfg(), ms2)

# git_push card has 2 clean buttons (Approve / Deny, no Always or Stop asking)
did_gp = asyncio.run(br2._send_approval_or_ask_card(
    "r-gp", "d-gp", "git_push", "git push origin (main)", kind="approval", ui_mirror=False
))
gp_txt, gp_kb = ms2.sent[-1]
gp_btns = [b for row in (gp_kb or {}).get("inline_keyboard", []) for b in row]
check("git_push card has exactly 2 clean buttons (Approve/Deny)",
      len(gp_btns) == 2 and all(b["callback_data"].startswith("appr:r-gp:") for b in gp_btns))

# Open-ended ask_user card has quick-reply buttons (Decide yourself / Skip)
did_ask = asyncio.run(br2._send_approval_or_ask_card(
    "r-ask", "d-ask", "ask_user", "Which database should I use?", kind="ask",
    question="Which database should I use?", ui_mirror=False
))
ask_txt, ask_kb = ms2.sent[-1]
ask_btns = [b for row in (ask_kb or {}).get("inline_keyboard", []) for b in row]
check("open ask_user card has Decide yourself & Skip quick-reply buttons",
      any(":auto:" in b["callback_data"] for b in ask_btns)
      and any(":skip:" in b["callback_data"] for b in ask_btns)
      and "server preview truncated" not in ask_txt)

# Tapping 'auto' on phone ask_user delivers answer & strips buttons via edit_message
br2._open_own_approval = {
    "rid": "r-ask", "decision_id": "d-ask", "card_did": did_ask,
    "tool": "ask_user", "sig": "s", "base_sig": "bs", "kind": "ask",
    "msg_id": br2._last_sent_card["msg_id"], "msg_text": br2._last_sent_card["text"],
}
toast_ask = asyncio.run(br2.approval_callback("cb1", f"ask:r-ask:auto:{did_ask}"))
check("tapping ask:auto delivers best-judgment answer & strips buttons",
      "delivered" in toast_ask
      and len(hive2.decided) == 1 and "best judgment" in hive2.decided[0][0][1].lower()
      and len(ms2.edits) == 1 and ms2.edits[0][2] == {"inline_keyboard": []})

# ── 4. Command highlighting & /mode inline buttons ──────────────────────────
import re  # noqa: E402
from hivemind_gateway import render as GW_RENDER  # noqa: E402
from hivemind_gateway import main as GW_MAIN  # noqa: E402

_hl = GW_RENDER.mark_commands_html(
    "• /mode agentic - thorough\n"
    "• /mode chat - web only\n"
    "/ctx <number> asks, /ctx coder 32k, /restrict on|off, /cron add every 10m\n"
    "Bare /mode and /help stay clickable. Ignore /usr/bin/git and /gate off!"
)
check("only complete commands become copyable; placeholders and bare commands stay tappable",
      re.findall("<code>(.*?)</code>", _hl) == ["/mode agentic", "/mode chat", "/gate off"]
      and "/ctx &lt;number&gt;" in _hl and "<code>/ctx coder</code>" not in _hl, repr(_hl))
_help = GW_RENDER.mark_commands_html(GW_CMD.HELP_TEXT)
check("/help keeps every command tappable",
      all(f"\n{s['usage'].split(' ')[0]}" in _help for s in GW_CMD.COMMAND_SPEC.values()) and "<code>/mode chat</code>" in _help)

_kb_simple = GW_CMD.mode_keyboard("chat")
_kb_off = GW_CMD.mode_keyboard("browser")
_kb_ag = GW_CMD.mode_keyboard("agentic")
check("mode_keyboard marks active mode and uses mode:* callbacks",
      any(b["text"] == "✓ /mode chat" and b["callback_data"] == "mode:chat"
          for r in _kb_simple["inline_keyboard"] for b in r)
      and any(b["text"] == "✓ Same as in the browser" and b["callback_data"] == "mode:browser"
              for r in _kb_off["inline_keyboard"] for b in r)
      and any(b["text"] == "✓ /mode agentic" and b["callback_data"] == "mode:agentic"
              for r in _kb_ag["inline_keyboard"] for b in r))


class _FakeApiMode:
    def __init__(self):
        self.sent: list[dict] = []
        self.edited: list[dict] = []
        self.toasts: list[str] = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append({"chat_id": chat_id, "text": text, **kw})
        return {"ok": True, "result": {"message_id": 77}}

    async def edit_message_text(self, chat_id, message_id, text, **kw):
        self.edited.append({"chat_id": chat_id, "message_id": message_id, "text": text, **kw})
        return {"ok": True}

    async def answer_callback_query(self, cb_id, text=""):
        self.toasts.append(text)


_gw_mode = object.__new__(GW_MAIN.Gateway)
_gw_mode.api = _FakeApiMode()
_gw_mode.owner_id = "42"
_gw_mode.state = _FakeState()
_gw_mode.bridge = RunBridge(_FakeHive(), _gw_mode.state, _FakeCfg(), mock.Mock())

_mt = asyncio.run(_gw_mode.bridge.mode_text(""))
check("mode_text('') explicitly lists /mode auto, /mode agentic, /mode chat",
      "/mode auto" in _mt and "/mode agentic" in _mt and "/mode chat" in _mt, repr(_mt))

_p_mode = GW_MAIN.gw_auth.ParsedUpdate(
    update_id=1, kind="message", from_id=42, chat_id="42", chat_type="private",
    text="/mode", date=None, is_forwarded=False, message_id=10, callback_id=None,
)
asyncio.run(_gw_mode._dispatch_named(_p_mode, "mode", ""))
check("Gateway bare /mode sends HTML with <code>/mode agentic</code> and inline buttons",
      len(_gw_mode.api.sent) == 1
      and _gw_mode.api.sent[0].get("parse_mode") == "HTML"
      and "<code>/mode agentic</code>" in _gw_mode.api.sent[0]["text"]
      and bool(_gw_mode.api.sent[0].get("reply_markup", {}).get("inline_keyboard")))

_p_cb = GW_MAIN.gw_auth.ParsedUpdate(
    update_id=2, kind="callback_query", from_id=42, chat_id="42", chat_type="private",
    text="mode:agentic", date=None, is_forwarded=False, message_id=77, callback_id="cb-mode",
)
asyncio.run(_gw_mode.handle_mode_callback(_p_cb))
check("handle_mode_callback switches state to agentic and updates card",
      _gw_mode.state.data.get("mode") == "agentic"
      and len(_gw_mode.api.edited) == 1
      and _gw_mode.api.edited[0].get("parse_mode") == "HTML"
      and any(b["text"] == "✓ /mode agentic"
              for r in _gw_mode.api.edited[0]["reply_markup"]["inline_keyboard"] for b in r))

done()
