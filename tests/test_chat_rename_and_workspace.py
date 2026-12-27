# -*- coding: utf-8 -*-
"""Behavior tests for editable chat names, workspace display in Saved Chats,
and full chat-name display in the 'Chat loaded:' divider."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


class _FakeReq:
    def __init__(self, payload: dict):
        self._payload = payload

    async def json(self):
        return self._payload


# ── 1. Backend: workspace metadata, index v2, rename PUT, search ─────────────
import core.state as ST  # noqa: E402
import context.chat as CC  # noqa: E402
import routers.chats as RC  # noqa: E402

_orig_st_sdir = ST._SESSIONS_DIR
_orig_cc_sdir = CC._SESSIONS_DIR
_orig_rc_loaded = RC._cache_loaded
_orig_rc_cache = dict(RC._chats_cache)
_orig_rc_lock = RC._cache_lock
_orig_blob_cache = dict(RC._blob_size_cache)
_orig_ctx_cache = dict(RC._ctx_interrupted_cache)

try:
    with tempfile.TemporaryDirectory(prefix="hm_chat_rename_ws_") as _td:
        _sdir = Path(_td) / "sessions"
        _sdir.mkdir()
        _ws_a = Path(_td) / "projects" / "tetris_app"
        _ws_a.mkdir(parents=True)
        _ws_legacy = Path(_td) / "projects" / "legacy_repo"
        _ws_legacy.mkdir(parents=True)

        _lock = threading.Lock()
        ST._SESSIONS_DIR = _sdir
        CC.init_chat_context(_sdir, cache_lock=_lock)
        RC._cache_lock = _lock
        RC._blob_size_cache.clear()
        RC._ctx_interrupted_cache.clear()
        RC._cache_loaded = False
        RC._chats_cache.clear()

        # Create a chat with workspace via POST /chats
        created = asyncio.run(RC.create_chat(_FakeReq({
            "title": "  My Tetris Build  ",
            "workspace": str(_ws_a),
            "messages": [
                {"role": "user", "content": "Build tetris"},
                {"role": "assistant", "agent": "Files", "part": True,
                 "content": "1 file changed 1 created +179 tetris.html"},
            ],
        })))
        cid_a = created["id"]
        check("create_chat trims title", created["chat"]["title"] == "My Tetris Build", repr(created))

        # Legacy chat whose workspace lives only in sidecar .context.json
        cid_leg = "beefcafe"
        f_leg = _sdir / f"2026-12-01T10-00-00_Legacy_{cid_leg}.json"
        f_leg.write_text(json.dumps({
            "id": cid_leg,
            "title": "Legacy Chat",
            "created_at": "2026-12-01T10:00:00",
            "updated_at": "2026-12-01T10:00:00",
            "messages": [{"role": "user", "content": "old prompt"}],
        }), encoding="utf-8")
        (_sdir / f"2026-12-01T10-00-00_Legacy_{cid_leg}.context.json").write_text(
            json.dumps({"workspace": str(_ws_legacy)}), encoding="utf-8",
        )

        # Cold reload populates workspace for both + writes index v2
        RC._cache_loaded = False
        RC._chats_cache.clear()
        listed = asyncio.run(RC.list_chats())["chats"]
        by_id = {c["id"]: c for c in listed}
        check(
            "list_chats exposes workspace for direct JSON and legacy sidecar",
            by_id.get(cid_a, {}).get("workspace") == str(_ws_a)
            and by_id.get(cid_leg, {}).get("workspace") == str(_ws_legacy),
            repr(by_id),
        )

        # Warm reload from index v2 skips re-reading unchanged chat JSONs
        RC._cache_loaded = False
        RC._chats_cache.clear()
        read_names: list[str] = []
        real_read_text = Path.read_text

        def _spy_read(self, *args, **kwargs):
            read_names.append(self.name)
            return real_read_text(self, *args, **kwargs)

        with mock.patch.object(Path, "read_text", _spy_read):
            RC._ensure_cache()
        check(
            "warm _ensure_cache (v2) skips re-reading chat JSONs and preserves workspace",
            f_leg.name not in read_names
            and RC._chats_cache.get(cid_leg, {}).get("workspace") == str(_ws_legacy),
            repr((read_names, RC._chats_cache.get(cid_leg))),
        )

        # Title-only PUT renames, bumps rev, preserves updated_at
        orig_updated = by_id[cid_leg]["updated_at"]
        upd = asyncio.run(RC.update_chat(cid_leg, _FakeReq({"title": "  Renamed Legacy  "})))
        check(
            "title-only PUT trims title and returns ok+rev+title",
            isinstance(upd, dict) and upd.get("ok") is True and upd.get("title") == "Renamed Legacy",
            repr(upd),
        )
        listed2 = {c["id"]: c for c in asyncio.run(RC.list_chats())["chats"]}
        check(
            "title-only PUT updates list_chats title and preserves updated_at",
            listed2[cid_leg]["title"] == "Renamed Legacy"
            and listed2[cid_leg]["updated_at"] == orig_updated,
            repr(listed2[cid_leg]),
        )

        # Empty/whitespace title is rejected with 400
        bad = asyncio.run(RC.update_chat(cid_leg, _FakeReq({"title": "   "})))
        check("empty title PUT returns 400", getattr(bad, "status_code", 0) == 400, repr(bad))

        # Search results include workspace
        sr = asyncio.run(RC.search_chats(q="tetris"))
        hits = sr.get("results") or []
        check(
            "search_chats includes workspace on hits",
            len(hits) == 1 and hits[0].get("workspace") == str(_ws_a),
            repr(hits),
        )
finally:
    ST._SESSIONS_DIR = _orig_st_sdir
    CC._SESSIONS_DIR = _orig_cc_sdir
    RC._cache_loaded = _orig_rc_loaded
    RC._chats_cache.clear()
    RC._chats_cache.update(_orig_rc_cache)
    RC._cache_lock = _orig_rc_lock
    RC._blob_size_cache.clear()
    RC._blob_size_cache.update(_orig_blob_cache)
    RC._ctx_interrupted_cache.clear()
    RC._ctx_interrupted_cache.update(_orig_ctx_cache)


# ── 2. Frontend syntax & Node VM behavior checks ─────────────────────────────
for rel in ("static/js/core_state.js", "static/js/chats_history.js", "static/app.js"):
    r = subprocess.run(["node", "--check", str(ROOT / rel)], capture_output=True, text=True, timeout=15)
    check(f"node --check {rel}", r.returncode == 0, r.stderr.strip())

node_script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');

function makeEl(tag, id) {
  const el = {
    tagName: String(tag || 'DIV').toUpperCase(),
    id: id || '',
    className: '',
    textContent: '',
    innerHTML: '',
    value: '',
    title: '',
    type: '',
    maxLength: 0,
    style: {},
    dataset: {},
    children: [],
    listeners: {},
    classList: {
      add() {}, remove() {}, toggle() {},
      contains(c) { return String(el.className || '').split(/\s+/).includes(c); }
    },
    setAttribute(k, v) { el[k] = v; },
    getAttribute(k) { return el[k] || ''; },
    appendChild(ch) { el.children.push(ch); return ch; },
    addEventListener(ev, fn) { (el.listeners[ev] = el.listeners[ev] || []).push(fn); },
    focus() {}, select() {},
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const ch of (n.children || [])) {
          if (sel === '.msg.divider[data-chat-loaded-id]' && ch.className === 'msg divider' && ch.dataset && ch.dataset.chatLoadedId) {
            out.push(ch);
          }
          walk(ch);
        }
      };
      walk(el);
      return out;
    },
  };
  return el;
}

const byId = {
  'chat': makeEl('div', 'chat'),
  'chat-history-list': makeEl('div', 'chat-history-list'),
  'chat-title-input': makeEl('input', 'chat-title-input'),
  'chat-search-input': makeEl('input', 'chat-search-input'),
  'workspace-input': makeEl('input', 'workspace-input'),
};

const statuses = [];
const fetchCalls = [];
const ctx = {
  console,
  setTimeout, clearTimeout, setInterval, clearInterval,
  S: {
    currentChatId: null,
    currentChatTitle: '',
    _savedChatTitle: '',
    currentRev: 0,
    currentChatWorkspace: '',
    currentChatMessages: [],
    workspace: '',
    streaming: false,
  },
  document: {
    getElementById(id) { return byId[id] || null; },
    createElement(tag) { return makeEl(tag); },
    querySelectorAll() { return []; },
  },
  window: {},
  _chatFollow: true,
  scrollBtm() {},
  scrollBtmIfNearBottom() {},
  setPauseBtnState() {},
  setStopBtnState() {},
  stopAskUserCountdown() {},
  _cpReset() {},
  showRunWorkspace() {},
  _journalInitAttach() {},
  showStatus(msg) { statuses.push(msg); },
  fetch: async (url, opts) => {
    fetchCalls.push({url, opts});
    if (url === '/chats') {
      return {
        ok: true,
        json: async () => ({
          chats: [{
            id: 'abcd1234',
            title: 'Tetris Single-File Game With Full Controls And Score',
            workspace: 'C:\\Projects\\Games\\TetrisApp',
            preview: '1 file changed 1 created +179 NEW tetris.html +179',
            msg_count: 1,
            tokens: 513,
            bytes: 78000,
            updated_at: '2026-12-14T15:19:00',
            interrupted: false,
          }]
        })
      };
    }
    if (url === '/chats/abcd1234' && (!opts || !opts.method || opts.method === 'GET')) {
      return {
        ok: true,
        json: async () => ({
          id: 'abcd1234',
          title: 'Tetris Single-File Game With Full Controls And Score',
          workspace: 'C:\\Projects\\Games\\TetrisApp',
          rev: 2,
          messages: [],
        })
      };
    }
    if (url === '/chats/abcd1234' && opts && opts.method === 'PUT') {
      const body = JSON.parse(opts.body || '{}');
      return {
        ok: true,
        json: async () => ({ok: true, rev: 3, title: body.title})
      };
    }
    return {ok: true, json: async () => ({})};
  },
};

vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(process.cwd(), 'static/js/chats_history.js'), 'utf8'), ctx);

(async () => {
  const shortWs = ctx._fmtWorkspaceLabel('C:\\work\\app');
  const longWs = ctx._fmtWorkspaceLabel('C:\\VeryLongRootFolderName\\SubFolder\\MyWorkspace\\TetrisApp');
  const loadedTitle = ctx._fmtChatLoadedTitle('Tetris Single-File Game With Full Controls And Score');

  await ctx.loadChatHistory();
  const listEl = byId['chat-history-list'];
  const collectText = (n) => [n.textContent || '', ...(n.children || []).flatMap(collectText)];
  const listTexts = collectText(listEl).join(' | ');
  const hasEditBtn = JSON.stringify(listEl).includes('chat-hist-edit');

  await ctx.loadChat('abcd1234', true);
  const titleInputAfterLoad = byId['chat-title-input'].value;
  const loadedDividerBefore = byId['chat'].children.find(c => c.className === 'msg divider');
  const loadedDividerBeforeText = loadedDividerBefore ? loadedDividerBefore.textContent : '';

  const renameOk = await ctx.renameChat('abcd1234', 'My Renamed Tetris');
  const titleInputAfterRename = byId['chat-title-input'].value;
  const revAfterRename = ctx.S.currentRev;
  const loadedDividerAfter = loadedDividerBefore ? loadedDividerBefore.textContent : '';

  console.log(JSON.stringify({
    shortWs,
    longWs,
    loadedTitle,
    listHasWorkspace: listTexts.includes('TetrisApp'),
    listHidesFileChangePreview: !listTexts.includes('1 file changed'),
    hasEditBtn,
    titleInputAfterLoad,
    loadedDividerBeforeText,
    renameOk,
    titleInputAfterRename,
    revAfterRename,
    loadedDividerAfter,
  }));
})();
"""

res = subprocess.run(["node", "-e", node_script], cwd=str(ROOT), capture_output=True, text=True,
                     encoding="utf-8", timeout=20)
check("Node VM chat rename & workspace behavior ran cleanly", res.returncode == 0, res.stderr.strip())
if res.returncode == 0:
    out = json.loads(res.stdout.strip().splitlines()[-1])
    check("_fmtWorkspaceLabel keeps short path", out["shortWs"] == "C:\\work\\app", repr(out))
    check("_fmtWorkspaceLabel compacts long path to last 2 segments",
          out["longWs"] == "\u2026/MyWorkspace/TetrisApp", repr(out))
    check("_fmtChatLoadedTitle keeps full title > 40 chars",
          out["loadedTitle"] == "Tetris Single-File Game With Full Controls And Score", repr(out))
    check("loadChatHistory shows workspace and hides file-change preview",
          out["listHasWorkspace"] and out["listHidesFileChangePreview"] and out["hasEditBtn"],
          repr(out))
    check("loadChat populates #chat-title-input and shows full chat name in divider",
          out["titleInputAfterLoad"] == "Tetris Single-File Game With Full Controls And Score"
          and out["loadedDividerBeforeText"] == "Chat loaded: Tetris Single-File Game With Full Controls And Score",
          repr(out))
    check("renameChat updates rev, #chat-title-input, and live Chat loaded divider",
          out["renameOk"] is True
          and out["revAfterRename"] == 3
          and out["titleInputAfterRename"] == "My Renamed Tetris"
          and out["loadedDividerAfter"] == "Chat loaded: My Renamed Tetris",
          repr(out))

sys.exit(h.finish("chat_rename_and_workspace"))
