# -*- coding: utf-8 -*-
"""undo_last takes back what the tools of this run wrote, and nothing else.

In a git repo it used to go back to the last checkpoint. That checkpoint can be
hours old, so the user's own changes since then were gone as well.
"""
import asyncio
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core import direct_runner as DR  # noqa: E402
from hive_functions import git_tools as G  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tools.handlers import _shared  # noqa: E402
from tools.handlers.file_ops import _inline_tool_undo_last, _inline_tool_write_file  # noqa: E402
from tools.workspace import new_transaction  # noqa: E402

h = Harness(style="plain")
check = h.check


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True,
                          text=True, encoding="utf-8", errors="replace").stdout


def make_repo() -> Path:
    """One commit, then a checkpoint from an earlier run, then the user's own work."""
    repo = Path(tempfile.mkdtemp(prefix="hm_undo_"))
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    for name in ("app.py", "mine.txt"):
        (repo / name).write_text("v1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "init")
    with mock.patch.object(G, "auto_commit_block_reason", return_value=""):
        assert asyncio.run(G.exec_git_checkpoint("earlier run", str(repo))).startswith("[checkpoint")
    (repo / "mine.txt").write_text("written by the user\n", encoding="utf-8")
    (repo / "notes.txt").write_text("untracked, by the user\n", encoding="utf-8")
    (repo / "app.py").write_text("v2 by the user\n", encoding="utf-8")
    return repo


async def run(repo: Path, undo: dict) -> str:
    new_transaction().begin()
    for path, text in (("app.py", "by the model\n"), ("new.py", "by the model\n")):
        out = await _inline_tool_write_file({"path": path, "content": text}, repo, str(repo))
        assert "TOOL_ERROR" not in out, out
    return await _inline_tool_undo_last(undo, repo, str(repo))


async def direct_run(repo: Path) -> str:
    """The same tools in a Direct chat: the run itself has to keep the copies."""
    said = []

    async def tools(ctx, model, msgs, tool_mode, result, vision=False):
        await _inline_tool_write_file({"path": "app.py", "content": "by the model\n"}, repo, str(repo))
        said.append(await _inline_tool_undo_last({}, repo, str(repo)))
        result.content = "done"
        yield {"type": "token", "content": "done"}

    def nothing(*_a, **_kw):
        return asyncio.sleep(0)

    ctx = SimpleNamespace(
        user_input="hi", chat_id="", run_id="r1", t_total=0.0, workspace=str(repo), active_preset="default",
        complexity="simple", effective_task_type="chat", models_cache=["m1"], use_learned=False, websearch_available=False,
        vision_cfg={}, prepro_success=False, images=[], effective_images=[], image_description="", image_paths=[],
        pipeline_soul=None, pipeline_mem_ctx="", pipeline_sess_msgs=[],
        settings={"direct_tools_enabled": True, "direct_tools_tier": "full", "direct_model": "m1"},
        pipeline=SimpleNamespace(agents={"direct": SimpleNamespace(model="m1", max_tokens=256, temperature=0.4, thinking_budget=0)}),
        memory=SimpleNamespace(add_to_session=lambda *_: None, get_session_messages=lambda **_: []),
        model_profile=lambda _m: {"tool_call": True}, get_num_ctx=lambda *_: 8192,
        get_effective_prompt_with_override=lambda *_a, **_kw: "sys",
        make_messages=lambda *_a, **_kw: [{"role": "user", "content": "hi"}],
        emit=lambda ev: asyncio.sleep(0, result=ev), done_event=lambda *_a, **_kw: {"type": "done"},
        collect_done_metrics=dict, increment_run_counter=lambda: 1, maybe_preload=nothing,
        maybe_trigger_soul_evolution=nothing, unregister_abort=lambda _r: None, unregister_step_skip=lambda _r: None)
    with mock.patch.object(DR, "_run_direct_tools", tools), \
            mock.patch.object(DR, "unpin_previous_direct_model", nothing), \
            mock.patch.object(DR, "_refresh_judge_keepalive", nothing):
        async for _ in DR.run_direct(ctx):
            pass
    return said[0] if said else "the tools never ran"


def read(repo: Path, name: str) -> str:
    return (repo / name).read_text(encoding="utf-8") if (repo / name).exists() else "(gone)"


with mock.patch.object(_shared, "_GIT_TOOLS_AVAILABLE", True):
    for label, args in (("everything", {}), ("one file", {"path": "app.py"})):
        r = make_repo()
        head = git(r, "rev-parse", "HEAD")
        out = asyncio.run(run(r, args))
        check(f"{label}: the edited file is back to what the user had", read(r, "app.py") == "v2 by the user\n", out)
        check(f"{label}: the user's other work is untouched",
              read(r, "mine.txt") == "written by the user\n" and read(r, "notes.txt") == "untracked, by the user\n", out)
        check(f"{label}: a file the run created is {'kept' if args else 'gone'}",
              read(r, "new.py") == ("by the model\n" if args else "(gone)"), out)
        check(f"{label}: no commit moved", git(r, "rev-parse", "HEAD") == head)

    r = make_repo()
    out = asyncio.run(direct_run(r))
    check("Direct chat: the edited file is back to what the user had",
          "restored" in out and read(r, "app.py") == "v2 by the user\n", out)

    r = make_repo()
    new_transaction().begin()
    out = asyncio.run(_inline_tool_undo_last({}, r, str(r)))
    check("nothing written: nothing undone", "UNDO_LAST_NO_CHANGES" in out and read(r, "app.py") == "v2 by the user\n", out)

sys.exit(h.finish("undo_last"))
