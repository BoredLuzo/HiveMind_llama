# -*- coding: utf-8 -*-
"""Regression tests for Direct workspace mode selector (temp | workspace | unlocked).

Run: python tests/test_direct_workspace_mode.py
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=False, style="summary")
check = h.check


def test_defaults_and_meta() -> None:
    from settings_defaults import DEFAULT_SETTINGS, SETTINGS_UI_META

    check("default direct_workspace_mode is 'temp'",
          DEFAULT_SETTINGS.get("direct_workspace_mode") == "temp",
          repr(DEFAULT_SETTINGS.get("direct_workspace_mode")))
    meta = SETTINGS_UI_META.get("direct_workspace_mode") or {}
    check("SETTINGS_UI_META exposes choices ['temp', 'workspace', 'unlocked']",
          meta.get("choices") == ["temp", "workspace", "unlocked"] and meta.get("apply_mode") == "live",
          repr(meta))


def test_resolve_direct_workspace() -> None:
    from core.direct_runner import _resolve_direct_workspace
    from utils.workspace_resolve import get_placeholder_workspace

    ph = str(get_placeholder_workspace())

    # 1. temp mode ignores ctx.workspace and locks to default_workspace
    ctx_temp = types.SimpleNamespace(workspace=r"C:\some\project", settings={"direct_workspace_mode": "temp"})
    ws, lock, mode = _resolve_direct_workspace(ctx_temp)
    check("temp mode isolates to placeholder workspace and locks",
          ws == ph and lock == ph and mode == "temp", f"got={(ws, lock, mode)}")

    # 2. workspace mode uses ctx.workspace and locks to it
    ctx_ws = types.SimpleNamespace(workspace=r"C:\some\project", settings={"direct_workspace_mode": "workspace"})
    ws, lock, mode = _resolve_direct_workspace(ctx_ws)
    check("workspace mode uses ctx.workspace and locks to it",
          ws == r"C:\some\project" and lock == r"C:\some\project" and mode == "workspace",
          f"got={(ws, lock, mode)}")

    # 3. workspace mode falls back to placeholder when ctx.workspace is empty
    ctx_empty = types.SimpleNamespace(workspace="", settings={"direct_workspace_mode": "workspace"})
    ws, lock, mode = _resolve_direct_workspace(ctx_empty)
    check("workspace mode with empty ctx.workspace falls back to placeholder",
          ws == ph and lock == ph and mode == "workspace", f"got={(ws, lock, mode)}")

    # 4. unlocked mode sets workspace_lock=None while keeping cwd
    ctx_unl = types.SimpleNamespace(workspace=r"C:\some\project", settings={"direct_workspace_mode": "unlocked"})
    ws, lock, mode = _resolve_direct_workspace(ctx_unl)
    check("unlocked mode sets workspace_lock=None while keeping cwd",
          ws == r"C:\some\project" and lock is None and mode == "unlocked",
          f"got={(ws, lock, mode)}")

    # 5. invalid value defaults to temp
    ctx_bad = types.SimpleNamespace(workspace=r"C:\some\project", settings={"direct_workspace_mode": "bogus"})
    ws, lock, mode = _resolve_direct_workspace(ctx_bad)
    check("invalid direct_workspace_mode falls back to temp",
          ws == ph and lock == ph and mode == "temp", f"got={(ws, lock, mode)}")

    # 6. Telegram / phone runs clamp unlocked -> temp
    ctx_tg = types.SimpleNamespace(
        workspace=r"C:\some\project",
        settings={"direct_workspace_mode": "unlocked", "source": "telegram:123"},
    )
    ws, lock, mode = _resolve_direct_workspace(ctx_tg)
    check("telegram run clamps unlocked to temp",
          ws == ph and lock == ph and mode == "temp", f"got={(ws, lock, mode)}")

    ctx_pr = types.SimpleNamespace(
        workspace=r"C:\some\project",
        settings={"direct_workspace_mode": "unlocked", "phone_restricted": True},
    )
    ws, lock, mode = _resolve_direct_workspace(ctx_pr)
    check("phone_restricted run clamps unlocked to temp",
          ws == ph and lock == ph and mode == "temp", f"got={(ws, lock, mode)}")


def test_unlocked_tool_dispatch_and_security() -> None:
    import tools.runner as R

    async def _run():
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td1, \
                tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td2:
            ws_dir = Path(td1)
            ext_dir = Path(td2)
            ext_file = ext_dir / "outside.txt"
            ext_file.write_text("hello external\n", encoding="utf-8")
            secret_file = ext_dir / ".env"
            secret_file.write_text("API_KEY=topsecret\n", encoding="utf-8")

            # Read external file when workspace_lock=None + workspace_dir=ws_dir
            r_ext = await R._run_inline_tool(
                "read_file", {"path": str(ext_file)},
                workspace_lock=None, workspace_dir=str(ws_dir), tool_mode="direct_full",
            )
            # Write relative file resolves inside ws_dir
            _old_gate = R._approval_gate_on
            R._approval_gate_on = lambda: False
            try:
                r_rel = await R._run_inline_tool(
                    "write_file", {"path": "rel_note.txt", "content": "inside cwd"},
                    workspace_lock=None, workspace_dir=str(ws_dir), tool_mode="direct_full",
                )
            finally:
                R._approval_gate_on = _old_gate
            rel_exists = (ws_dir / "rel_note.txt").exists()

            # Secret .env MUST STILL be blocked even with workspace_lock=None
            r_sec = await R._run_inline_tool(
                "read_file", {"path": str(secret_file)},
                workspace_lock=None, workspace_dir=str(ws_dir), tool_mode="direct_full",
            )

            # HiveMind internal file (server.py) MUST STILL be blocked
            r_prot = await R._run_inline_tool(
                "read_file", {"path": str(ROOT / "server.py")},
                workspace_lock=None, workspace_dir=str(ws_dir), tool_mode="direct_full",
            )
            return r_ext, r_rel, rel_exists, r_sec, r_prot

    r_ext, r_rel, rel_exists, r_sec, r_prot = asyncio.run(_run())
    check("unlocked _run_inline_tool reads external absolute path",
          "hello external" in r_ext, r_ext[:80])
    check("unlocked _run_inline_tool resolves relative write inside workspace_dir",
          rel_exists and "TOOL_ERROR" not in r_rel, f"exists={rel_exists} res={r_rel[:80]}")
    check("unlocked _run_inline_tool STILL blocks .env secrets",
          "SECRET_PATH_DENIED" in r_sec and "topsecret" not in r_sec, r_sec[:80])
    check("unlocked _run_inline_tool STILL blocks HiveMind internal server.py",
          "PATH_PROTECTED" in r_prot, r_prot[:80])


def test_tool_loop_forwarding_and_prompt() -> None:
    import core.tool_loop as TL
    from core.direct_runner import _direct_tools_note

    captured: list[dict] = []

    async def _spy_run(name, args, workspace_lock=None, **kw):
        captured.append({"name": name, "workspace_lock": workspace_lock, "workspace_dir": kw.get("workspace_dir")})
        return "ok"

    cfg = TL.ToolLoopConfig(tool_mode="direct_full")
    loop_default = TL.ToolLoop(cfg, mock.MagicMock(), 8101, workspace="/ws/locked")
    loop_unlocked = TL.ToolLoop(cfg, mock.MagicMock(), 8101, workspace="/ws/cwd", workspace_lock=None)

    async def _run():
        with mock.patch.object(TL, "_run_inline_tool", side_effect=_spy_run):
            await loop_default._run_tool("read_file", {"path": "a.py"})
            await loop_unlocked._run_tool("read_file", {"path": "a.py"})

    asyncio.run(_run())
    check("ToolLoop default locks to workspace",
          captured[0]["workspace_lock"] == "/ws/locked" and captured[0]["workspace_dir"] == "/ws/locked",
          repr(captured[0]))
    check("ToolLoop explicit workspace_lock=None forwards None lock + workspace_dir",
          captured[1]["workspace_lock"] is None and captured[1]["workspace_dir"] == "/ws/cwd",
          repr(captured[1]))

    note_locked = _direct_tools_note("direct_full", workspace="/ws/p", workspace_unlocked=False)
    note_unlocked = _direct_tools_note("direct_full", workspace="/ws/p", workspace_unlocked=True)
    check("locked prompt advertises Active workspace",
          "Active workspace: /ws/p" in note_locked and "workspace lock OFF" not in note_locked)
    check("unlocked prompt advertises workspace lock OFF + protected internals/secrets",
          "workspace lock OFF" in note_unlocked and "HiveMind internal files and secrets remain protected" in note_unlocked)


def test_ui_and_stream_wiring() -> None:
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    sio = (ROOT / "static" / "js" / "settings_io.js").read_text(encoding="utf-8")
    st = (ROOT / "static" / "js" / "stream_transport.js").read_text(encoding="utf-8")
    srv = (ROOT / "server.py").read_text(encoding="utf-8")

    check("index.html has 3-way direct_workspace_mode control + workspace-settings-block",
          all(tok in html for tok in (
              'id="direct-ws-wrap"',
              'id="dt-ws-temp"',
              'id="dt-ws-workspace"',
              'id="dt-ws-unlocked"',
              'id="direct-workspace-slot"',
              'id="workspace-settings-block"',
          )))
    check("settings_io.js wires setDirectWorkspaceMode + updateDirectWorkspaceUI",
          all(tok in sio for tok in (
              "function setDirectWorkspaceMode(",
              "function updateDirectWorkspaceUI(",
              "direct_workspace_mode",
              "workspace-settings-block",
              "direct-workspace-slot",
          )))
    check("stream_transport.js sends direct_workspace_mode on /stream",
          "direct_workspace_mode: S.directWorkspaceMode" in st)
    check("server.py parses direct_workspace_mode in /stream",
          'if "direct_workspace_mode" in body:' in srv)


def main() -> int:
    test_defaults_and_meta()
    test_resolve_direct_workspace()
    test_unlocked_tool_dispatch_and_security()
    test_tool_loop_forwarding_and_prompt()
    test_ui_and_stream_wiring()
    return h.finish("direct_workspace_mode")


if __name__ == "__main__":
    sys.exit(main())
