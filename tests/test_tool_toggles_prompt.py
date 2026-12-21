"""The toggles decide which tools a model gets, and the prompt follows.

A switched-on tool (web, git, ...) must survive the schema fit of a small
context, and the system prompt may only name tools that are really sent.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import direct_runner as DR  # noqa: E402
from core.budgets import schema_budget_for  # noqa: E402
from core.duo_helpers import _build_duo_coder_sys  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tools import definitions as D  # noqa: E402
from tools import websearch as WS  # noqa: E402

h = Harness()
check = h.check

WEB = {"web_search", "web_fetch"}
GIT = set(D._GIT_TOOL_NAMES)
CORE = {"read_file", "edit_file", "write_file", "run_bash", "task_complete"}


def names(mode: str, ctx: int = 8192, **kw) -> set[str]:
    kw.setdefault("settings", {})
    return set(DR._tool_names(D._get_inline_tools(
        mode=mode, budget_chars=schema_budget_for(ctx, "m"), **kw)))


def direct_ctx(num_ctx: int = 8192, **cfg):
    return types.SimpleNamespace(
        settings={"git_tools_enabled": "auto", **cfg}, websearch_available=True,
        get_num_ctx=lambda _m, _r=None: num_ctx)


def note(tool_mode: str, **cfg) -> tuple[set[str], str]:
    sent = DR._tool_names(DR._direct_tool_list(direct_ctx(**cfg), "m", tool_mode))
    return set(sent), DR._direct_tools_note(sent)


USER_SENT: list[str] = []


def streamed_run(workspace: str = "", **cfg) -> tuple[set[str], str]:
    """One real run_direct; returns (tools sent, system prompt sent)."""
    import backend.llama_client as LC
    import core.tool_loop as TL
    from core.run_context import RunContext
    from hive_functions.pipeline import Pipeline

    seen: dict = {}

    class Loop:
        def __init__(self, config=None, **_kw):
            seen["tools"] = set(DR._tool_names(config.tools))
            self.state = TL.ToolLoopState()
            self._client = types.SimpleNamespace(aclose=self._close)

        async def _close(self):
            return None

        async def run(self, msgs):
            seen["sys"] = "\n".join(str(m["content"]) for m in msgs if m["role"] == "system")
            USER_SENT.append(str(msgs[-1]["content"]))
            self.state.content_parts = ["ok"]
            yield {"type": "token", "content": "ok"}

    class Manager:
        async def ensure_loaded(self, *_a, **_kw):
            return 8101

    async def emit(ev):
        return ev

    async def nothing(*_a, **_kw):
        return None

    ctx = RunContext()
    ctx.pipeline = Pipeline()
    ctx.user_input = "hi"
    ctx.settings = {"direct_tools_enabled": True, "direct_tools_tier": "full", **cfg}
    ctx.websearch_available = True
    ctx.workspace = workspace
    ctx.get_num_ctx = lambda _m, _r=None: 8192
    ctx.aborted = lambda: False
    ctx.emit = emit
    ctx.models_cache = ["m1"]
    ctx.vision_cfg = {}
    ctx.maybe_preload = nothing
    ctx.model_profile = lambda _m: {"tool_call": True}
    ctx.get_effective_prompt_with_override = lambda *_a, **_kw: "base"
    ctx.make_messages = lambda _p, sys_p, user, *_a, **_kw: [
        {"role": "system", "content": sys_p}, {"role": "user", "content": user}]

    async def go():
        async with contextlib.aclosing(DR.run_direct(ctx)) as stream:
            async for _ in stream:
                if "sys" in seen:
                    break

    saved = LC.manager, TL.ToolLoop, DR.unpin_previous_direct_model
    LC.manager, TL.ToolLoop, DR.unpin_previous_direct_model = Manager(), Loop, nothing
    try:
        asyncio.run(go())
    finally:
        LC.manager, TL.ToolLoop, DR.unpin_previous_direct_model = saved
    return seen.get("tools", set()), seen.get("sys", "")


D.init_websearch(True, WS)
try:
    # ── 1. the schema fit never drops a switched-on tool ────────────────
    for mode in ("direct_full", "duo_full", "duo_core", "tool_agent"):
        on = names(mode, include_websearch=True, include_git=True)
        check(f"{mode}: web and git survive an 8k context", WEB | GIT <= on, f"({(WEB | GIT) - on})")
        check(f"{mode}: the core tools stay", CORE <= on)
        off = names(mode, include_websearch=False, include_git=False)
        check(f"{mode}: switched off means gone", not (WEB | GIT) & off)
    check("duo_lean keeps its two git tools",
          {"git_status", "git_commit"} <= names("duo_lean", include_git=True))
    push = {p: names("direct_full", settings={"git_username": "u", "git_model_push_policy": p})
            for p in ("off", "ask", "auto")}
    check("'model may push' = never removes only git_push",
          push["ask"] - push["off"] == {"git_push"} and push["ask"] == push["auto"] >= GIT)
    for mode in ("direct", "direct_research", "direct_python", "direct_mcp", "direct_full"):
        got = names(mode, ctx=32768)
        check(f"{mode}: background output only where a process can be started",
              ("get_background_output" in got) == ("start_background" in got))
    every = names("duo_core", include_websearch=True, include_git=True,
                  include_view_image=True, include_send_file=True, include_subagent=True)
    check("every opt-in tool fits at once",
          WEB | GIT | CORE | {"view_image", "send_file", "subagent_research"} <= every)

    tight = names("duo_core", ctx=6144, include_websearch=True, include_git=True,
                  include_subagent=True)
    check("below 8k the rarer opt-in tools go first",
          CORE | WEB | {"git_status", "git_commit"} <= tight
          and "subagent_research" not in tight, f"({sorted(tight)})")

    # ── 2. the Direct prompt names exactly what is sent ─────────────────
    for mode in ("direct", "direct_research", "direct_python", "direct_full"):
        for web in (True, False):
            for creds in ({"git_username": "u"}, {}):
                sent, text = note(mode, duo_websearch_enabled=web, **creds)
                line = text.split("TOOLS ARE AVAILABLE: ")[1].split(".\n")[0]
                listed = set(line.split(", ")) - {"code intelligence (lsp_*)"}
                plain = {n for n in sent if not n.startswith("lsp_")}
                check(f"{mode} web={web} git={bool(creds)}: prompt list == sent list",
                      listed == plain, f"({listed ^ plain})")

    # ── 3. a whole run: each toggle moves tool and sentence together ────
    sent, text = streamed_run(duo_websearch_enabled=True, git_username="u")
    check("run: web on sends the tools and the sentence",
          WEB <= sent and "WEB SEARCH IS AVAILABLE" in text, f"({sorted(sent)})")
    check("run: git on sends the tools and names them",
          GIT <= sent and "git_commit" in text)
    sent, text = streamed_run(duo_websearch_enabled=False, git_username="u",
                              git_tools_enabled=False)
    check("run: both off leaves no tool and no word about them",
          bool(sent) and not (WEB | GIT) & sent
          and not any(w in text for w in ("web_search", "WEB SEARCH", "git_")), f"({text[-300:]!r})")

    # ── 4. Agentic / Code prompt ────────────────────────────────────────
    def coder_sys(**cfg) -> str:
        return _build_duo_coder_sys(types.SimpleNamespace(
            settings=cfg, websearch_available=True, workspace="", active_preset=None,
            use_learned=False, get_effective_prompt_with_override=lambda *_a: "",
            duo_config=types.SimpleNamespace(test_feedback_chunk=False, test_feedback_final=False,
                                             until_finished=False)),
            has_plan=False, has_subtasks=False, has_explore_ctx=False)

    check("coder: web sentence follows the toggle",
          "WEB SEARCH IS AVAILABLE" in coder_sys(duo_websearch_enabled=True)
          and "WEB SEARCH IS AVAILABLE" not in coder_sys(duo_websearch_enabled=False))
    check("coder: no send_file order for a tier without send_file",
          "FILE DELIVERY" in coder_sys(source="telegram")
          and "FILE DELIVERY" not in coder_sys(source="telegram", duo_coder_tool_tier="lean"))
    # An automation's chosen project skills arrive although Direct works in the temp folder
    import tempfile
    from hive_functions.skills import write_skill_md
    with tempfile.TemporaryDirectory(prefix="hm_dsk_") as td:
        write_skill_md(td, {"name": "weekly-report", "description": "d", "instructions": ["three bullets"]})
        streamed_run(workspace=td, skills_run=["weekly-report"], direct_workspace_mode="temp")
        check("direct: chosen project skills reach the model",
              "### Skill: weekly-report" in USER_SENT[-1] and "three bullets" in USER_SENT[-1], USER_SENT[-1][:200])
        streamed_run(workspace=td, skills_run="auto")
        check("direct: no skills without a choice", "### Skill:" not in USER_SENT[-1])
finally:
    D.init_websearch(False, None)

sys.exit(h.finish("tool_toggles_prompt"))
