# -*- coding: utf-8 -*-
"""Behavioral regression tests for DeepSeek v1.8.1 Audit — Paket C:
F-09, F-11, F-12, F-13, F-14, F-17, F-18, F-22, F-24, F-25, F-26, F-27, F-28, F-29.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


# ── F-09: Branch-scoped hidden checkpoints ───────────────────────────────────
from hive_functions.git_tools import exec_git_checkpoint, get_last_checkpoint  # noqa: E402


async def _test_f09():
    with tempfile.TemporaryDirectory(prefix="hm_f09_") as tmp:
        ws = Path(tmp)
        subprocess.run(["git", "init", "-b", "main"], cwd=ws, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=ws, check=True, capture_output=True)
        (ws / "a.txt").write_text("main1\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.txt"], cwd=ws, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "main init"], cwd=ws, check=True, capture_output=True)

        subprocess.run(["git", "checkout", "-b", "feature"], cwd=ws, check=True, capture_output=True)
        (ws / "b.txt").write_text("feat1\n", encoding="utf-8")
        subprocess.run(["git", "add", "b.txt"], cwd=ws, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "feat commit"], cwd=ws, check=True, capture_output=True)
        (ws / "b.txt").write_text("feat2\n", encoding="utf-8")
        with mock.patch("hive_functions.git_tools.auto_commit_block_reason", return_value=""), \
                mock.patch("hive_functions.git_tools.ensure_commit_identity", new=mock.AsyncMock()):
            await exec_git_checkpoint("feat-cp", str(ws))
        cp_on_feat = await get_last_checkpoint(str(ws))
        subprocess.run(["git", "checkout", "-f", "main"], cwd=ws, check=True, capture_output=True)
        cp_on_main = await get_last_checkpoint(str(ws))
        check("F-09: checkpoint on feature branch is NOT returned after switching to main",
              bool(cp_on_feat) and cp_on_main is None, repr((cp_on_feat, cp_on_main)))


asyncio.run(_test_f09())


# ── F-11: Telegram slash-guard order & /workspace path acceptance ────────────
main_src = (ROOT / "hivemind_gateway" / "main.py").read_text(encoding="utf-8")
idx_mirror = main_src.find("self.bridge.mirror_intercept(q)")
idx_own = main_src.find("self.bridge.own_approval_pending()", idx_mirror)
idx_pend = main_src.find("self._run_pending_as_arg(p)", idx_own)
idx_slash = main_src.find("gw_commands.suggest_command(q)", idx_pend)
check("F-11a: slash guard runs AFTER mirror_intercept, own_approval_pending, and _run_pending_as_arg",
      0 < idx_mirror < idx_own < idx_pend < idx_slash,
      repr((idx_mirror, idx_own, idx_pend, idx_slash)))
check("F-11b: _run_pending_as_arg only rejects known commands starting with '/'",
      "gw_commands.COMMAND_SPEC" in main_src)


# ── F-12: Stale .fetch_state.json recovery ───────────────────────────────────
from deploy import fetch_woof  # noqa: E402
from core import stt_engine  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_f12_") as tmp:
    tdir = Path(tmp)
    sf = tdir / ".fetch_state.json"
    sf.write_text(json.dumps({"state": "running", "percent": 50.0, "pid": 99999999}), encoding="utf-8")
    old_t = time.time() - 1200
    os.utime(sf, (old_t, old_t))
    st_woof = fetch_woof.fetch_state(tdir)
    check("F-12a: deploy.fetch_woof.fetch_state resets stale running state to idle",
          st_woof.get("state") == "idle", repr(st_woof))

    with mock.patch.object(stt_engine, "stt_root", return_value=tdir):
        st_stt = stt_engine.fetch_state()
    check("F-12b: core.stt_engine.fetch_state resets stale running state to idle",
          st_stt.get("state") == "idle", repr(st_stt))


# ── F-13: _apply_slot_props sets slot.audio_active ───────────────────────────
ml_src = (ROOT / "backend" / "manager_load.py").read_text(encoding="utf-8")
check("F-13: _apply_slot_props sets slot.audio_active alongside slot.vision_active",
      "_aud = bool(_modalities.get(\"audio\"))" in ml_src
      and "slot.audio_active = _aud" in ml_src)


# ── F-14 & F-22: install.sh target guard/excludes & install_linux.sh SVC_GROUP ──
ish = (ROOT / "install.sh").read_text(encoding="utf-8")
check("F-14: install.sh defines _guard_target_dir and excludes private user data",
      "_guard_target_dir()" in ish
      and "memory.json" in ish
      and "soul.json" in ish
      and "gateway_state.json" in ish
      and ".env" in ish)

ilsh = (ROOT / "deploy" / "install_linux.sh").read_text(encoding="utf-8")
check("F-22: deploy/install_linux.sh resolves SVC_GROUP via id -gn and uses Group={svc_group}",
      'SVC_GROUP="$(id -gn' in ilsh
      and 'chown -R "$SVC_USER:$SVC_GROUP"' in ilsh
      and "Group={svc_group}" in ilsh)


# ── F-17: run_preflight respects duo_planner_enabled=False ───────────────────
from core import run_preflight as RP  # noqa: E402

_m_disabled = RP._models_for(
    {"duo_coder_model": "qwen3.5:4b", "duo_planner_model": "missing:planner", "duo_planner_enabled": False},
    "code_duo", set(),
)
_m_enabled = RP._models_for(
    {"duo_coder_model": "qwen3.5:4b", "duo_planner_model": "missing:planner", "duo_planner_enabled": True},
    "code_duo", set(),
)
check("F-17: _models_for omits planner when duo_planner_enabled=False",
      "planner" not in _m_disabled and _m_enabled.get("planner") == "missing:planner",
      repr((_m_disabled, _m_enabled)))


# ── F-18: bridge_relay passes full question= on mirrored ask cards ───────────
br_src = (ROOT / "hivemind_gateway" / "bridge_relay.py").read_text(encoding="utf-8")
check("F-18: bridge_relay passes question=_q_body to _send_approval_or_ask_card",
      '_q_body = str(body.get("question") or "").strip()' in br_src
      and "question=_q_body" in br_src)


# ── F-24: _ensureThinkCopy refills empty .msg-copy-think button after reload ──
node_f24 = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync('static/js/markdown.js', 'utf8');
const ctx = { window: {}, document: {}, console };
vm.createContext(ctx);
vm.runInContext(src, ctx);
const btn = { innerHTML: '', querySelector: (sel) => (sel === 'svg' && btn.innerHTML.includes('<svg')) ? {} : null };
const hdr = { querySelector: (sel) => sel === '.msg-copy-think' ? btn : null };
ctx._ensureThinkCopy(hdr);
console.log(JSON.stringify({ refilled: btn.innerHTML.includes('<svg') }));
"""
res_f24 = subprocess.run(["node", "-e", node_f24], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=15)
check("F-24: _ensureThinkCopy refills missing SVG icon on restored button",
      res_f24.returncode == 0 and json.loads(res_f24.stdout.strip().splitlines()[-1])["refilled"] is True,
      res_f24.stderr.strip() or res_f24.stdout.strip())


# ── F-25 & F-26: Default Branch sync & settings queue flush ──────────────────
idx_html = (ROOT / "index.html").read_text(encoding="utf-8")
sio_js = (ROOT / "static" / "js" / "settings_io.js").read_text(encoding="utf-8")
cp_js = (ROOT / "static" / "js" / "code_panel.js").read_text(encoding="utf-8")
st_js = (ROOT / "static" / "js" / "stream_transport.js").read_text(encoding="utf-8")
check("F-25: git-default-branch-inp updates S.gitBranch immediately",
      "S.gitBranch=(this.value||'').trim()||'main'" in idx_html)
check("F-26: flushQueuedSettingsNow defined and called before git/validate, git/init, and preflight",
      "async function flushQueuedSettingsNow()" in sio_js
      and cp_js.count("flushQueuedSettingsNow()") >= 2
      and "flushQueuedSettingsNow()" in st_js)


# ── F-27: /git uses active current_chat_id workspace ─────────────────────────
bc_src = (ROOT / "hivemind_gateway" / "bridge_commands.py").read_text(encoding="utf-8")
check("F-27: git_text and bare workspace_text prefer current_chat_id()",
      bc_src.count("self.current_chat_id()") >= 2)


# ── F-28: _save_chat preserves sidecar workspace on title-only rename ────────
chats_src = (ROOT / "routers" / "chats.py").read_text(encoding="utf-8")
check("F-28: _save_chat preserves existing/sidecar workspace when stored.workspace is empty",
      "_sidecar_workspace(chat_id, _file)" in chats_src
      and '"workspace": _ws_cache' in chats_src)


# ── F-29: _buffered_total_vram_mib does not inflate 8192/16384 by +512 MiB ───
from backend.llama_vram_table import _buffered_total_vram_mib  # noqa: E402

check("F-29a: 8176 MiB with 7.5 GB budget rounds to 8192 MiB",
      _buffered_total_vram_mib(8176, 7.5) == 8192, _buffered_total_vram_mib(8176, 7.5))
check("F-29b: 8192 MiB with 8.0 GB budget stays 8192 MiB (no +512 phantom)",
      _buffered_total_vram_mib(8192, 8.0) == 8192, _buffered_total_vram_mib(8192, 8.0))
check("F-29c: 16384 MiB with 16.0 GB budget stays 16384 MiB",
      _buffered_total_vram_mib(16384, 16.0) == 16384, _buffered_total_vram_mib(16384, 16.0))

sys.exit(h.finish("audit_v181_paket_c"))
