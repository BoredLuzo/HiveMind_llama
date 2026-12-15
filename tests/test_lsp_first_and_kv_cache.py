# -*- coding: utf-8 -*-
"""Regression suite for LSP-first post-write diagnostics and KV-cache preservation.

Verifies:
1. When LSP handles a write/edit/apply_patch, cold `_auto_lint_result` is NOT called.
2. When LSP does not handle a file, `_auto_lint_result` runs as fallback before `[Diff]`.
3. `write_file_append` gets the same fallback lint once.
4. Pre-explore requests send `cache_prompt=True`.
5. Direct chat Turn-1 -> Turn-2 produces byte-identical `messages[0]` after
   `normalize_system_messages()`, while Turn 2 still carries both date and capability notes
   in the trailing user message.
The masking headroom is checked in test_duo_ctx_shrink.
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


async def _test_lsp_first() -> None:
    import tools.handlers.linting as lint_mod
    import tools.handlers.lsp as lsp_mod
    import tools.runner as runner

    lint_calls: list[str] = []

    async def _fake_pyright(_cmd, p: Path, _ws: Path) -> str:
        lint_calls.append(Path(p).name)
        return "\n[lint/python ERROR — fix before continuing]:\nfake lint error"

    with tempfile.TemporaryDirectory(prefix="hm_lsp_first_") as td:
        ws = Path(td)

        # 1. LSP handled=True -> 0 calls to _pyright_lint_result
        async def _lsp_ok(_ws, _path, return_status=False):
            return ("", True) if return_status else ""

        lint_calls.clear()
        with mock.patch.object(lint_mod, "_resolve_pyright_cmd", return_value=["pyright"]), \
                mock.patch.object(lint_mod, "_pyright_lint_result", side_effect=_fake_pyright), \
                mock.patch.object(lsp_mod, "auto_diagnostics_block", side_effect=_lsp_ok), \
                mock.patch.object(lsp_mod, "notify_watched_change", return_value=False):
            res_w = await runner._run_inline_tool(
                "write_file", {"path": "a.py", "content": "x = 1\n"}, ws,
            )
            res_e = await runner._run_inline_tool(
                "edit_file", {"path": "a.py", "old_text": "x = 1", "new_text": "x = 2"}, ws,
            )
            res_ap = await runner._run_inline_tool(
                "apply_patch",
                {"patch": "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 2\n+x = 3\n"},
                ws,
            )
        check("LSP handled=True skips cold _auto_lint_result on write/edit/apply_patch",
              lint_calls == []
              and not res_w.startswith("[TOOL_ERROR")
              and not res_e.startswith("[TOOL_ERROR")
              and not res_ap.startswith("[TOOL_ERROR"),
              f"lint_calls={lint_calls}")

        # 2. LSP handled=False -> fallback _auto_lint_result runs once
        async def _lsp_miss(_ws, _path, return_status=False):
            return ("", False) if return_status else ""

        lint_calls.clear()
        with mock.patch.object(lint_mod, "_resolve_pyright_cmd", return_value=["pyright"]), \
                mock.patch.object(lint_mod, "_pyright_lint_result", side_effect=_fake_pyright), \
                mock.patch.object(lsp_mod, "auto_diagnostics_block", side_effect=_lsp_miss), \
                mock.patch.object(lsp_mod, "notify_watched_change", return_value=False):
            res_fb = await runner._run_inline_tool(
                "write_file", {"path": "b.py", "content": "y = 1\n"}, ws,
            )
        check("LSP handled=False falls back to _auto_lint_result once",
              lint_calls == ["b.py"] and "fake lint error" in res_fb,
              f"lint_calls={lint_calls} res={res_fb[:160]!r}")

        # 3. write_file_append gets the fallback lint once, like other writes
        lint_calls.clear()
        with mock.patch.object(lint_mod, "_resolve_pyright_cmd", return_value=["pyright"]), \
                mock.patch.object(lint_mod, "_pyright_lint_result", side_effect=_fake_pyright), \
                mock.patch.object(lsp_mod, "auto_diagnostics_block", side_effect=_lsp_miss), \
                mock.patch.object(lsp_mod, "notify_watched_change", return_value=False):
            res_app = await runner._run_inline_tool(
                "write_file_append", {"path": "b.py", "content": "y = 2\n"}, ws,
            )
        check("write_file_append falls back to _auto_lint_result once",
              lint_calls == ["b.py"] and "fake lint error" in res_app,
              f"lint_calls={lint_calls}")


asyncio.run(_test_lsp_first())

# 4. Pre-explore LLM requests ask the engine to keep the prompt cache
import hive_functions.pre_explore.llm as PE_LLM  # noqa: E402

_pe_sent: list[dict] = []


class _PeFakeClient:
    async def post(self, _url, json=None, timeout=None):
        _pe_sent.append(json or {})
        return SimpleNamespace(status_code=500, text="stop")


async def _pe_fake_client():
    return _PeFakeClient()


with mock.patch.object(PE_LLM, "_get_llm_client", side_effect=_pe_fake_client):
    asyncio.run(PE_LLM._llm("m", 1, [{"role": "user", "content": "hi"}]))
check("pre-explore requests send cache_prompt=True",
      len(_pe_sent) == 1 and _pe_sent[0].get("cache_prompt") is True,
      str(_pe_sent[:1]))

# 5. Direct chat Turn-1 -> Turn-2 messages[0] byte-identical after normalize_system_messages
import context.chat_util as CU  # noqa: E402
import core.direct_runner as DR  # noqa: E402
from utils.messages import normalize_system_messages  # noqa: E402

fake_pipe = SimpleNamespace(memory=SimpleNamespace(
    as_context_string=lambda: "",
    get_session_messages=lambda: [],
))
m1 = CU._make_messages(fake_pipe, "STABLE_SYS", "Turn 1?", [], False, False)
DR._append_direct_capability_trail(
    m1, direct_tools_active=True, tool_mode="direct_research",
    ws_ok=True, git_ok=False, send_file_ok=False,
)
n1 = normalize_system_messages(m1)

m2 = CU._make_messages(
    fake_pipe, "STABLE_SYS", "Turn 2?", [], True, False,
    cached_sess_msgs=[
        {"role": "user", "content": "Turn 1?"},
        {"role": "assistant", "content": "Answer 1."},
    ],
)
DR._append_direct_capability_trail(
    m2, direct_tools_active=True, tool_mode="direct_research",
    ws_ok=True, git_ok=False, send_file_ok=False,
)
n2 = normalize_system_messages(m2)

check("Direct Turn-1 and Turn-2 share byte-identical messages[0] for KV-cache reuse",
      n1[0] == n2[0] and n1[0]["content"].startswith("STABLE_SYS"),
      f"n1[0]={n1[0]!r} n2[0]={n2[0]!r}")
check("Direct Turn-1 and Turn-2 share [USER] prefix on messages[1] for KV-cache reuse",
      n1[1]["content"].startswith(n2[1]["content"]) and n2[1]["content"].startswith("[USER]\nTurn 1?"),
      f"n1[1]={n1[1]!r} n2[1]={n2[1]!r}")
check("Direct Turn-2 still carries date and capability reminders in trailing user turn",
      "[System note: today is " in n2[-1]["content"]
      and "[System note: current active tools for this turn =" in n2[-1]["content"])

sys.exit(h.finish("lsp_first_and_kv_cache"))
