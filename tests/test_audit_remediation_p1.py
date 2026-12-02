"""Regression tests for Audit Remediation Package 1 (10 bug fixes).

Covers:
  1. MCP patch_file -> edit_file alias, write_file(mode='append') -> write_file_append,
     and edit_ast/replace_lines in mcp_agent allowlist.
  2. MCP git_status sends include_git=True; _inline_tool_git_status parses
     'git diff'/'git log'/'git show'/'git blame'/'git status --short' safely
     and drops dangerous flags (-c, --ext-diff).
  3. MCP model_status queries HiveMind /vram/ps first and formats loaded models,
     with an honest offline fallback containing 'loaded models:'.
  4. tools/browser._internal_loopback_ports includes HIVEMIND_BOUND_PORT,
     HIVEMIND_PORT, llama_config.BASE_PORT..+15, and active slot ports.
  5. utils/file.is_secret_path blocks '..' traversal and symlinked parent dirs
     even when workspace_lock is None, without false-positiving on normal paths.
  6. subagent_research forwards workspace_dir when workspace_lock is None.
  7. backend/manager_health.force_kill_all clears slot._loading on cancellation.
  8. update_llama.bat omits hardcoded --latest while preserving --force and ROCm.
  9. server.py wires _tts_idle_reaper_loop in startup/shutdown and tick invokes
     both Pocket TTS and Underdog Woof idle eviction hooks.
 10. settings_defaults.py duo_coder_tool_tier includes 'lean' and edit_ast_file
     rejects invalid UTF-8 bytes with EDIT_FILE_NOT_UTF8 without modifying the file.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

passed = 0
failed = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {label}")
    else:
        failed += 1
        print(f"  FAIL  {label}{(' — ' + detail) if detail else ''}")


# ── 1. MCP patch_file, write_file(append), mcp_agent allowlist ───────────────
def test_1_mcp_dispatch_and_allowlist() -> None:
    from tools.definitions import _TOOL_MODE_ALLOWLISTS
    from infra import mcp_server as mcp

    mcp_allow = _TOOL_MODE_ALLOWLISTS.get("mcp_agent", set())
    check("1a mcp_agent allows edit_ast and replace_lines",
          {"edit_ast", "replace_lines"} <= mcp_allow)

    captured: list[tuple[str, dict]] = []

    async def _fake_shared(name: str, args: dict):
        captured.append((name, dict(args)))
        return True, "ok"

    old_write = os.environ.get("MCP_ALLOW_WRITE")
    os.environ["MCP_ALLOW_WRITE"] = "1"
    try:
        with patch.object(mcp, "_try_shared_tool_exec", side_effect=_fake_shared):
            asyncio.run(mcp._dispatch_tool(
                "patch_file",
                {"path": "demo.py", "old_str": "foo", "new_str": "bar"},
                transport="stdio",
            ))
            asyncio.run(mcp._dispatch_tool(
                "write_file",
                {"path": "notes.txt", "content": "hi\n", "mode": "append"},
                transport="stdio",
            ))
            asyncio.run(mcp._dispatch_tool(
                "write_file",
                {"path": "notes.txt", "content": "hi\n", "mode": "write"},
                transport="stdio",
            ))
    finally:
        if old_write is None:
            os.environ.pop("MCP_ALLOW_WRITE", None)
        else:
            os.environ["MCP_ALLOW_WRITE"] = old_write

    check("1b patch_file forwards as edit_file with edits list",
          len(captured) >= 1
          and captured[0][0] == "edit_file"
          and captured[0][1].get("path") == "demo.py"
          and captured[0][1].get("edits") == [{"old_text": "foo", "new_text": "bar"}],
          f"got={captured[0] if captured else None}")
    check("1c write_file(mode='append') forwards as write_file_append without mode",
          len(captured) >= 2
          and captured[1][0] == "write_file_append"
          and "mode" not in captured[1][1]
          and captured[1][1].get("content") == "hi\n",
          f"got={captured[1] if len(captured) > 1 else None}")
    check("1d write_file(mode='write') still forwards as write_file",
          len(captured) >= 3 and captured[2][0] == "write_file",
          f"got={captured[2] if len(captured) > 2 else None}")


# ── 2. MCP git_status include_git + safe subcommand parsing ──────────────────
def test_2_git_status_payload_and_parser() -> None:
    from infra import mcp_server as mcp
    from tools.handlers.git_tools import _parse_git_status_cmd

    posted: list[dict] = []

    class _FakeResp:
        status_code = 200
        content = b'{"result": "clean"}'

        def json(self):
            return {"result": "clean"}

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None):
            posted.append(dict(json or {}))
            return _FakeResp()

    with patch.object(mcp.httpx, "AsyncClient", _FakeClient):
        ok, res = asyncio.run(mcp._try_shared_tool_exec("git_status", {"cmd": "git diff --stat"}))
    check("2a _try_shared_tool_exec sends include_git=True for git_status",
          ok and bool(posted) and posted[0].get("include_git") is True,
          f"ok={ok} posted={posted}")

    sub_d, argv_d = _parse_git_status_cmd("git diff --stat")
    check("2b parses 'git diff --stat'", sub_d == "diff" and argv_d == ["git", "diff", "--stat"], f"{argv_d}")
    sub_b, argv_b = _parse_git_status_cmd("git blame -L 1,5 server.py")
    check("2c parses 'git blame -L 1,5 server.py'",
          sub_b == "blame" and argv_b == ["git", "blame", "-L", "1,5", "server.py"], f"{argv_b}")
    sub_s, argv_s = _parse_git_status_cmd("git status --short")
    check("2d parses 'git status --short'",
          sub_s == "status" and argv_s == ["git", "status", "--short"], f"{argv_s}")
    sub_l, argv_l = _parse_git_status_cmd("log")
    check("2e plain 'log' retains capped oneline default",
          sub_l == "log" and argv_l == ["git", "log", "-n", "25", "--oneline"], f"{argv_l}")
    sub_x, argv_x = _parse_git_status_cmd("git diff --ext-diff -c core.pager=evil ../secret.txt")
    check("2f strips dangerous flags and parent traversal",
          sub_x == "diff" and "--ext-diff" not in argv_x and "-c" not in argv_x and "../secret.txt" not in argv_x,
          f"{argv_x}")


# ── 3. MCP model_status queries /vram/ps first ───────────────────────────────
def test_3_model_status_vram_ps() -> None:
    from infra import mcp_server as mcp

    urls_seen: list[str] = []

    class _FakeResp:
        status_code = 200

        def json(self):
            return {
                "models": [
                    {"name": "qwen3.5:35b", "size_vram_gb": 19.5, "size_total_gb": 21.0}
                ],
                "count": 1,
            }

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            urls_seen.append(url)
            return _FakeResp()

    with patch.object(mcp.httpx, "AsyncClient", _FakeClient):
        out = asyncio.run(mcp.tool_model_status())
    check("3a model_status queries /vram/ps on HiveMind engine",
          bool(urls_seen) and urls_seen[0].endswith("/vram/ps"), f"urls={urls_seen}")
    check("3b model_status formats loaded models from /vram/ps",
          "loaded models: 1" in out and "qwen3.5:35b" in out and "vram=19.50GB" in out,
          f"out={out!r}")

    class _FailClient(_FakeClient):
        async def get(self, url):
            raise mcp.httpx.ConnectError("offline")

    old_oll = os.environ.pop("OLLAMA_URL", None)
    try:
        with patch.object(mcp.httpx, "AsyncClient", _FailClient):
            out_off = asyncio.run(mcp.tool_model_status())
    finally:
        if old_oll is not None:
            os.environ["OLLAMA_URL"] = old_oll
    check("3c model_status offline message includes 'loaded models:'",
          "loaded models: unknown" in out_off and "engine not reachable" in out_off,
          f"out={out_off!r}")


# ── 4. Browser loopback SSRF guard dynamic ports ─────────────────────────────
def test_4_browser_loopback_ports() -> None:
    from tools import browser as tb
    from backend import llama_config as lc
    from backend import llama_server_manager as lsm

    old_bp = os.environ.get("HIVEMIND_BOUND_PORT")
    old_hp = os.environ.get("HIVEMIND_PORT")
    os.environ["HIVEMIND_BOUND_PORT"] = "18001"
    os.environ["HIVEMIND_PORT"] = "18002"
    fake_slots = [SimpleNamespace(port=19123)]
    try:
        with patch.object(lsm.manager, "_slots", fake_slots):
            ports = tb._internal_loopback_ports()
    finally:
        if old_bp is None:
            os.environ.pop("HIVEMIND_BOUND_PORT", None)
        else:
            os.environ["HIVEMIND_BOUND_PORT"] = old_bp
        if old_hp is None:
            os.environ.pop("HIVEMIND_PORT", None)
        else:
            os.environ["HIVEMIND_PORT"] = old_hp

    check("4a includes HIVEMIND_BOUND_PORT & HIVEMIND_PORT",
          18001 in ports and 18002 in ports, f"ports={sorted(ports)[:10]}")
    check("4b includes llama_config.BASE_PORT range",
          int(lc.BASE_PORT) in ports and (int(lc.BASE_PORT) + 15) in ports)
    check("4c includes active llama_server_manager slot port", 19123 in ports)


# ── 5. is_secret_path unlocked traversal & symlinked parent ──────────────────
def test_5_is_secret_path_unlocked() -> None:
    from utils.file import is_secret_path

    check("5a blocks '..' traversal into .kube/config when workspace_lock=None",
          is_secret_path(Path("/home/u/.kube/x/../config"), None) is True)
    check("5b allows normal relative source path when workspace_lock=None",
          is_secret_path(Path("src/main.py"), None) is False)

    with tempfile.TemporaryDirectory(prefix="p1_secret_sym_") as td:
        base = Path(td)
        kube = base / ".kube"
        kube.mkdir()
        cfg = kube / "config"
        cfg.write_text("secret: true\n", encoding="utf-8")
        link_dir = base / "alias_dir"
        try:
            os.symlink(kube, link_dir, target_is_directory=True)
            check("5c blocks symlinked parent dir to .kube/config when workspace_lock=None",
                  is_secret_path(link_dir / "config", None) is True)
        except OSError:
            # Windows without Developer Mode / SeCreateSymbolicLinkPrivilege
            check("5c symlink test skipped cleanly (OS denied symlink creation)", True)


# ── 6. subagent_research forwards workspace_dir when workspace_lock=None ─────
def test_6_subagent_workspace_forward() -> None:
    from tools.handlers import misc as hm
    from core import subagent_lite as sl

    seen: dict = {}

    async def _fake_run_research(task, workspace_lock=None, workspace_dir=None):
        seen["task"] = task
        seen["workspace_lock"] = workspace_lock
        seen["workspace_dir"] = workspace_dir
        return "ok"

    ws = Path(tempfile.gettempdir()) / "p1_ws_test"
    with patch.object(sl, "run_research", side_effect=_fake_run_research):
        res = asyncio.run(hm._inline_tool_subagent_research({"task": "check files"}, ws, None))
    check("6a _inline_tool_subagent_research passes workspace_dir=workspace",
          res == "ok" and seen.get("workspace_lock") is None and seen.get("workspace_dir") == ws,
          f"seen={seen}")

    import inspect
    sig_rr = inspect.signature(sl.run_research)
    sig_loop = inspect.signature(sl._run_sub_loop)
    check("6b run_research and _run_sub_loop accept workspace_dir",
          "workspace_dir" in sig_rr.parameters and "workspace_dir" in sig_loop.parameters)


# ── 7. force_kill_all clears _loading on cancellation ────────────────────────
def test_7_force_kill_all_cancel_cleanup() -> None:
    from backend.manager_health import LlamaHealthMixin

    class _DummyMgr(LlamaHealthMixin):
        def __init__(self, slots):
            self._lock = asyncio.Lock()
            self._slots = slots
            self._pending_prefetch = []
            self._prefetch_tasks = {}

        def _prune_prefetch_tasks(self):
            return None

        def _get_shared_http_client(self):
            class _NoopClient:
                async def get(self, *_a, **_kw):
                    raise OSError("no server")
            return _NoopClient()

    _fake_proc = SimpleNamespace(poll=lambda: None, pid=999999, kill=lambda: None)
    s1 = SimpleNamespace(slot_id=0, process=_fake_proc, _orphan_port=None, _loading=False,
                         model="m1", port=9001, in_flight=0, pinned=False, _lifecycle_gen=0)
    s2 = SimpleNamespace(slot_id=1, process=_fake_proc, _orphan_port=None, _loading=False,
                         model="m2", port=9002, in_flight=0, pinned=False, _lifecycle_gen=0)
    mgr = _DummyMgr([s1, s2])

    async def _raise_cancel(_slot):
        raise asyncio.CancelledError()

    async def _run():
        with patch("backend.manager_health._kill_slot_async", side_effect=_raise_cancel), \
             patch("backend.manager_health._kill_port_sync", return_value=False), \
             patch("backend.manager_health.subprocess.run", return_value=SimpleNamespace(stdout="", returncode=0)):
            try:
                await mgr.force_kill_all()
            except asyncio.CancelledError:
                return True
        return False

    cancelled = asyncio.run(_run())
    check("7a force_kill_all re-raises CancelledError", cancelled)
    check("7b force_kill_all clears _loading on all remaining slots",
          s1._loading is False and s2._loading is False,
          f"s1={s1._loading} s2={s2._loading}")


# ── 8. update_llama.bat respects llama_update_channel ────────────────────────
def test_8_update_llama_bat() -> None:
    bat = (ROOT / "update_llama.bat").read_text(encoding="utf-8")
    check("8a update_llama.bat does not hardcode --latest",
          "--latest" not in bat)
    check("8b update_llama.bat keeps --backend %BACKEND% --force and ROCm branch",
          "--backend %BACKEND% --force" in bat and 'if /i "%BACKEND%"=="rocm"' in bat)


# ── 9. server.py TTS idle reaper wired and functional ────────────────────────
def test_9_tts_idle_reaper() -> None:
    src = (ROOT / "server.py").read_text(encoding="utf-8")
    check("9a server.py defines and wires _tts_idle_reaper_loop in startup & shutdown",
          "async def _tts_idle_reaper_loop()" in src
          and "spawn(_tts_idle_reaper_loop())" in src
          and "_tts_idle_reaper_task.cancel()" in src)

    import server as srv
    from core import tts_engine as te
    from core import tts_woof as tw

    called = {"pocket": 0, "woof": 0}

    def _fake_pocket(cfg):
        called["pocket"] += 1

    def _fake_woof(idle_s):
        called["woof"] += 1

    with patch.object(te, "_maybe_idle_stop", side_effect=_fake_pocket), \
         patch.object(tw, "maybe_idle_stop", side_effect=_fake_woof):
        asyncio.run(srv._tts_idle_reaper_tick())
    check("9b _tts_idle_reaper_tick invokes both Pocket TTS and Woof idle checks",
          called["pocket"] == 1 and called["woof"] == 1, f"called={called}")


# ── 10. duo_coder_tool_tier choices + edit_ast_file UTF-8 strict ─────────────
def test_10_tier_choices_and_ast_utf8() -> None:
    from settings_defaults import SETTINGS_UI_META
    from hive_functions.hivemind_feature.ast_tools import edit_ast_file

    choices = SETTINGS_UI_META["duo_coder_tool_tier"]["choices"]
    check("10a duo_coder_tool_tier choices include lean, core, full",
          choices == ["lean", "core", "full"], f"choices={choices}")

    with tempfile.TemporaryDirectory(prefix="p1_ast_utf8_") as td:
        bad = Path(td) / "bad.py"
        raw = b"def foo():\n    return '\xff\xfe'\n"
        bad.write_bytes(raw)
        ok, msg = edit_ast_file(str(bad), "function", "foo", "def foo():\n    return 1\n")
        check("10b edit_ast_file rejects non-UTF-8 with EDIT_FILE_NOT_UTF8",
              ok is False and "EDIT_FILE_NOT_UTF8" in msg, f"ok={ok} msg={msg!r}")
        check("10c edit_ast_file leaves non-UTF-8 file untouched",
              bad.read_bytes() == raw)


if __name__ == "__main__":
    test_1_mcp_dispatch_and_allowlist()
    test_2_git_status_payload_and_parser()
    test_3_model_status_vram_ps()
    test_4_browser_loopback_ports()
    test_5_is_secret_path_unlocked()
    test_6_subagent_workspace_forward()
    test_7_force_kill_all_cancel_cleanup()
    test_8_update_llama_bat()
    test_9_tts_idle_reaper()
    test_10_tier_choices_and_ast_utf8()
    print(f"\nResult: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
