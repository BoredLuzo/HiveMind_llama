# -*- coding: utf-8 -*-
"""Behavioral regression tests for DeepSeek v1.8.1 Audit — Paket A:
F-23, F-01, F-02, F-03, F-06, F-07, F-08, F-10, F-15.
"""
from __future__ import annotations

import asyncio
import copy
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


# ── F-23: set_agent restores registry_set(key, _model) ───────────────────────
import routers.config as rc  # noqa: E402


class _FakeReq:
    def __init__(self, payload: dict):
        self._payload = payload

    async def json(self):
        return self._payload


async def _test_f23():
    orig_s = copy.deepcopy(rc.settings)
    orig_p = rc._state.pipeline
    reg_calls: list[tuple[str, str]] = []
    fake_ag = SimpleNamespace(temperature=None, max_tokens=4096, thinking=False, thinking_budget=0)
    try:
        rc._state.pipeline = SimpleNamespace(agents={"direct": fake_ag})
        rc.settings.clear()
        rc.settings.update({"agents": {"direct": {"model": "old:model", "temperature": None}}})
        with mock.patch.object(rc, "registry_set", new=lambda k, m: reg_calls.append((k, m))), \
                mock.patch.object(rc, "save_settings", new=lambda *a: None), \
                mock.patch.object(rc, "_unpin_old_direct_model_if_changed", new=mock.AsyncMock()):
            await rc.set_agent(_FakeReq({"agent": "direct", "model": "new:model"}))
    finally:
        rc._state.pipeline = orig_p
        rc.settings.clear()
        rc.settings.update(orig_s)
    check("F-23: set_agent calls registry_set(key, model)", reg_calls == [("direct", "new:model")], repr(reg_calls))


asyncio.run(_test_f23())


# ── F-10: git_model_push_policy & git_tools_enabled protected ────────────────
check("F-10a: git_model_push_policy in _UI_REV_PROTECTED_KEYS and _PRESET_NEVER_KEYS",
      "git_model_push_policy" in rc._UI_REV_PROTECTED_KEYS
      and "git_model_push_policy" in rc._PRESET_NEVER_KEYS)
check("F-10b: git_tools_enabled in _UI_REV_PROTECTED_KEYS and _PRESET_NEVER_KEYS",
      "git_tools_enabled" in rc._UI_REV_PROTECTED_KEYS
      and "git_tools_enabled" in rc._PRESET_NEVER_KEYS)


# ── F-01: undo_last(path) never deletes pre-existing untracked files ─────────
from hive_functions.git_tools import exec_git_checkpoint, exec_git_undo_file  # noqa: E402
from tools.handlers.file_ops import _inline_tool_undo_last  # noqa: E402
from tools.workspace import get_transaction  # noqa: E402


async def _test_f01():
    with tempfile.TemporaryDirectory(prefix="hm_f01_") as tmp:
        ws = Path(tmp)
        subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=ws, check=True, capture_output=True)
        tracked = ws / "tracked.txt"
        tracked.write_text("v1\n", encoding="utf-8")
        subprocess.run(["git", "add", "tracked.txt"], cwd=ws, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=ws, check=True, capture_output=True)

        # Pre-existing untracked user file BEFORE checkpoint
        notes = ws / "notes.md"
        notes.write_text("precious user notes\n", encoding="utf-8")

        # Make tracked.txt dirty before checkpoint so git stash create emits a snapshot
        tracked.write_text("v1-pre\n", encoding="utf-8")
        with mock.patch("hive_functions.git_tools.auto_commit_block_reason", return_value=""), \
                mock.patch("hive_functions.git_tools.ensure_commit_identity", new=mock.AsyncMock()):
            await exec_git_checkpoint("pre-run", str(ws))

        # Model edits pre-existing untracked file via transaction
        tx = get_transaction()
        tx.begin()
        tx.capture_before(notes)
        notes.write_text("corrupted by model\n", encoding="utf-8")

        with mock.patch("tools.handlers._shared._GIT_TOOLS_AVAILABLE", True):
            out = await _inline_tool_undo_last({"path": "notes.md"}, ws, str(ws))
            check("F-01a: undo_last(path) restores pre-existing untracked file instead of deleting it",
                  notes.exists() and notes.read_text(encoding="utf-8") == "precious user notes\n",
                  repr((out, notes.exists(), notes.read_text(encoding="utf-8") if notes.exists() else None)))

            # Direct exec_git_undo_file with allow_untracked_remove=True moves to backup instead of unlink
            out_bak = await exec_git_undo_file(str(ws), str(notes), allow_untracked_remove=True)
            bak_files = list((ws / ".git" / "hive_undo_backup").rglob("notes.md"))
            check("F-01b: exec_git_undo_file moves untracked file to backup (never unlinks)",
                  bool(bak_files) and bak_files[0].read_text(encoding="utf-8") == "precious user notes\n"
                  and "backup" in out_bak.lower(),
                  repr((out_bak, bak_files)))

            # Tracked file still restores from checkpoint
            tracked.write_text("v2\n", encoding="utf-8")
            out_tr = await _inline_tool_undo_last({"path": "tracked.txt"}, ws, str(ws))
            check("F-01c: undo_last(path) on tracked file still restores from checkpoint",
                  tracked.read_text(encoding="utf-8") == "v1-pre\n", repr(out_tr))


asyncio.run(_test_f01())


# ── F-02: shell-tokenized git push guard across run_bash, start_background, runner, bridge ──
from tools.handlers.exec_tools import (  # noqa: E402
    _detect_bash_git_push,
    _inline_tool_start_background,
)
import tools.runner as tr  # noqa: E402

_F02_CASES = [
    ("GIT_TERMINAL_PROMPT=0 git push origin main", (True, False)),
    ("FOO=1 git push --force origin main", (True, True)),
    ("git --no-pager push --force origin main", (True, True)),
    ('git push origin "--force"', (True, True)),
    ("git push origin '+main'", (True, True)),
    ("command git push origin main", (True, False)),
    ("sudo git push -f origin main", (True, True)),
    ("xargs git push origin main", (True, False)),
    ("bash -c 'git push -f'", (True, True)),
    ("git status && git diff", (False, False)),
    ("echo git push", (False, False)),
    # a newline, a bracket or a shell keyword starts a new command
    ("git add .\ngit commit -m x\ngit push --force", (True, True)),
    ("git status # it's fine\ngit push", (True, False)),
    ("(git push)", (True, False)),
    ("if true; then git push -f; fi", (True, True)),
    ("for r in a b; do git push $r; done", (True, False)),
    ("{ git push; }", (True, False)),
    ("eval 'git push -f'", (True, True)),
    ("cmd /c git push", (True, False)),
    ("git \\\n  push --force", (True, True)),
    ("git commit -m \"first\ngit push notes\"", (False, False)),
    ("git push 2>&1 | tee push.log", (True, False)),
]
for _cmd, _want in _F02_CASES:
    _got = _detect_bash_git_push(_cmd)
    check(f"F-02 detect {_cmd!r}", _got == _want, f"got={_got} want={_want}")


async def _test_f02_bg_and_bridge():
    ws = Path(tempfile.gettempdir())
    r_force = await _inline_tool_start_background({"cmd": "git push --force origin main"}, ws, None)
    check("F-02 start_background blocks force push", "COMMAND_BLOCKED" in r_force, r_force[:120])

    with mock.patch("tools.handlers.git_tools._current_push_policy", return_value="off"):
        r_off = await _inline_tool_start_background({"cmd": "git push origin main"}, ws, None)
        check("F-02 start_background blocks push when policy=off", "COMMAND_BLOCKED" in r_off, r_off[:120])

    with mock.patch.object(tr, "_git_model_push_policy", return_value="ask"), \
            mock.patch.object(tr, "_approval_gate_on", return_value=False):
        check("F-02 _needs_approval(start_background, git push) is True under ask",
              tr._needs_approval("start_background", args={"cmd": "git push origin main"}) is True)

    from hivemind_gateway.bridge import RunBridge
    b = RunBridge.__new__(RunBridge)
    b._log_note = lambda *a, **kw: None
    b._effective_approval_mode = lambda s: "off"
    relayed: list[dict] = []
    decided: list[tuple] = []

    async def _fake_relay(ev):
        relayed.append(ev)

    async def _fake_decide(*a, **kw):
        decided.append((a, kw))
        return SimpleNamespace(status_code=200)

    b._relay_own_approval = _fake_relay
    b.hive = SimpleNamespace(
        settings=mock.AsyncMock(return_value={"duo_action_approval_enabled": False, "git_model_push_policy": "ask"}),
        decide_approval=_fake_decide,
    )
    res1 = await b._settle_approval({"tool": "run_bash", "preview": "git -C repo push origin main", "run_id": "r1"}, "off")
    res2 = await b._settle_approval({"tool": "run_bash", "preview": "long truncated cmd...", "git_push": True, "run_id": "r2"}, "off")
    check("F-02 bridge /gate off + ask relays git -C repo push and git_push=True instead of auto-approving",
          res1 == "asked" and res2 == "asked" and len(relayed) == 2 and not decided,
          repr((res1, res2, len(relayed), len(decided))))


asyncio.run(_test_f02_bg_and_bridge())


# ── F-06: SSH / scp-style URL host parsing & fail-closed token host binding ──
from hive_functions import git_tools as gt  # noqa: E402

check("F-06a _url_host parses scp-style gitlab", gt._url_host("git@gitlab.com:me/app.git") == "gitlab.com")
check("F-06b _url_host parses ssh:// github", gt._url_host("ssh://git@github.com/me/app.git") == "github.com")
check("F-06c _url_host returns empty for local path", gt._url_host("/tmp/local_repo") == "")

with mock.patch.object(gt, "_load_settings", return_value={"git_repo_url": "git@gitlab.com:me/app.git"}):
    check("F-06d _token_host_ok denies github.com when git_repo_url is GitLab SSH",
          gt._token_host_ok("https://github.com/") is False)
with mock.patch.object(gt, "_load_settings", return_value={"git_repo_url": "/tmp/local_repo"}):
    check("F-06e _token_host_ok fails closed when git_repo_url is local path",
          gt._token_host_ok("https://github.com/") is False)
with mock.patch.object(gt, "_load_settings", return_value={"git_repo_url": ""}):
    check("F-06f _token_host_ok allows github.com when git_repo_url is empty",
          gt._token_host_ok("https://github.com/") is True)


# ── F-07 & F-08: git_status credential redaction & secret-path denylist ──────
from tools.handlers import git_tools as th_gt  # noqa: E402

check("F-07 _redact_url_creds masks embedded PAT",
      th_gt._redact_url_creds("origin https://user:ghp_SECRET123@github.com/o/r.git (fetch)")
      == "origin https://***@github.com/o/r.git (fetch)")

with tempfile.TemporaryDirectory(prefix="hm_f08_") as tmp:
    ws = Path(tmp)
    err = th_gt._check_git_status_secret_args(["git", "show", "HEAD:.env"], ws, str(ws))
    check("F-08a git_status blocks HEAD:.env via SECRET_PATH_DENIED",
          bool(err) and "SECRET_PATH_DENIED" in str(err), repr(err))
    diff_txt = (
        "diff --git a/app.py b/app.py\n+ok\n"
        "diff --git a/.env b/.env\n+API_KEY=supersecret\n"
        "diff --git a/b.py b/b.py\n+ok2\n"
    )
    filtered = th_gt._filter_secret_diff_sections(diff_txt, ws, str(ws))
    check("F-08b _filter_secret_diff_sections redacts .env hunk but keeps app.py/b.py",
          "supersecret" not in filtered and "[redacted secret file]" in filtered and "+ok2" in filtered,
          repr(filtered))


# ── F-03 & F-15: chats_history.js rename/409 protection & newChat workspace reset ──
node_script = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync('static/js/chats_history.js', 'utf8');
const byId = {
  'chat': { innerHTML: '', children: [], querySelectorAll: () => [], appendChild: () => {} },
  'img-preview': { innerHTML: '' },
  'h-complexity': { style: {} },
  'workspace-input': { value: 'C:\\projX' },
  'chat-title-input': { value: 'Old' },
};
let loadChatCalls = 0;
let putCalls = 0;
const ctx = {
  S: {
    currentChatId: 'c1',
    currentRev: 10,
    currentChatWorkspace: 'C:\\projX',
    workspace: 'C:\\projY',
    currentChatMessages: [{ role: 'user', content: 'hi' }],
    busy: false,
    _savedChatTitle: 'Old',
  },
  document: {
    getElementById: (id) => byId[id] || null,
    querySelectorAll: () => [],
    createElement: () => ({ className: '', textContent: '', style: {}, appendChild: () => {} }),
  },
  window: {},
  _chatFollow: true,
  _tokenRafId: null,
  _tokenQueue: [],
  _cpFiles: {},
  _cpReset: () => {},
  _cleanupLoadTimers: () => {},
  scrollBtmIfNearBottom: () => {},
  setPauseBtnState: () => {},
  setStopBtnState: () => {},
  stopAskUserCountdown: () => {},
  _setPresetHeader: () => {},
  showInfo: () => {},
  showStatus: () => {},
  loadChatHistory: () => {},
  _syncChatTitleInput: () => {},
  _updateLoadedDividerTitle: () => {},
  _autosaveChatMessage: () => {},
  fetch: async (url, opts) => {
    putCalls++;
    if (opts && opts.body && opts.body.includes('"title":"NewTitle"')) {
      return { ok: true, status: 200, json: async () => ({ ok: true, title: 'NewTitle', rev: 13 }) };
    }
    return { ok: false, status: 409, json: async () => ({ rev: 15, messages: [{ role: 'user', content: 'phone' }] }) };
  },
  console,
  encodeURIComponent,
  Date,
  String,
  Boolean,
  JSON,
};
vm.createContext(ctx);
vm.runInContext(src, ctx);
// Override loadChat after loading script
ctx.loadChat = async () => { loadChatCalls++; ctx.S.currentRev = 13; ctx.S._chatDomStaleFrom409 = false; };

(async () => {
  // F-03a: renameChat when server rev jumped (10 -> 13) triggers reload instead of blind rev bump while busy
  ctx.S.busy = true;
  await ctx.renameChat('c1', 'NewTitle');
  const revAfterConcurrentRename = ctx.S.currentRev;
  const staleFlag = ctx.S._chatDomStaleFrom409;

  // F-03b: _persistCurrentChatNow refuses to PUT when _chatDomStaleFrom409 is true
  const putsBefore = putCalls;
  await ctx._persistCurrentChatNow(true);
  const putsAfter = putCalls;

  // F-15: newChat resets #workspace-input back to S.workspace
  ctx.S.busy = false;
  await ctx.newChat();
  const wsAfterNewChat = byId['workspace-input'].value;

  console.log(JSON.stringify({ revAfterConcurrentRename, staleFlag, putsBlocked: putsAfter === putsBefore, wsAfterNewChat }));
})();
"""
res = subprocess.run(["node", "-e", node_script], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=20)
check("F-03/F-15 Node VM ran cleanly", res.returncode == 0, res.stderr.strip())
if res.returncode == 0:
    out = json.loads(res.stdout.strip().splitlines()[-1])
    check("F-03a: renameChat with concurrent server rev does not bump S.currentRev while busy",
          out["revAfterConcurrentRename"] == 10 and out["staleFlag"] is True, repr(out))
    check("F-03b: _persistCurrentChatNow refuses to overwrite server when DOM is stale",
          out["putsBlocked"] is True, repr(out))
    check("F-15: newChat resets #workspace-input to S.workspace",
          out["wsAfterNewChat"] == "C:\\projY", repr(out))

sys.exit(h.finish("audit_v181_paket_a"))
