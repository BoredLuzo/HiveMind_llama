# -*- coding: utf-8 -*-
"""Skills of other agents (open SKILL.md standard) in HiveMind.

90 real skills were tried on 2026-12-22: they could be imported, but the model
hardly saw them. Checked here: `.claude/skills` and `.agents/skills` are found
and stay off until the user turns them on, the model gets every description in
full, reads the skill itself (with its folder and files), in Direct too, and is
told to read it again after a compression.

Run: python tests/test_skills_other_agents.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core.direct_runner as DR  # noqa: E402
import core.state as state  # noqa: E402
import settings as settings_file  # noqa: E402
from core.duo_compress_cycle import build_context_freed_notice  # noqa: E402
from hive_functions import skills as SK  # noqa: E402
from hive_functions.tree_scout import walk_repo_paths  # noqa: E402
from routers import skills as API  # noqa: E402
from routers.config import _PRESET_NEVER_KEYS  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tests.test_direct_pause_steer import _Ctx, _FakeStream, _async_noop, _recorder  # noqa: E402
from tools import runner  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


class Req:
    def __init__(self, **body):
        self.body = body

    async def json(self):
        return self.body


def add(root: Path, name: str, desc: str, body: str = "Do it.", extra: str = "", files: dict | None = None) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n{extra}---\n{body}\n", encoding="utf-8")
    for rel, text in (files or {}).items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, encoding="utf-8")
    return folder / "SKILL.md"


def names(skills) -> list[str]:
    return [s["name"] for s in skills]


def tool(name: str, ws: Path, **args) -> str:
    return str(asyncio.run(runner._run_inline_tool(
        name, args, workspace_lock=str(ws), workspace_dir=str(ws), tool_mode="duo_full")))


def direct_prompt(text: str, ws: Path, tier: str, **cfg) -> tuple[str, str]:
    """(system prompt, user message) a Direct run sends at this tool level."""
    sent: list = []

    async def _tools(_ctx, _model, msgs, _mode, result, **_kw):
        sent.extend(msgs)
        result.content = "ok"
        result.final_msgs = msgs
        for ev in ():
            yield ev

    async def _run():
        ctx = _Ctx("r1", "c1", _FakeStream([]), _recorder([]))
        ctx.user_input, ctx.workspace = text, str(ws)
        ctx.settings.update({"direct_tools_enabled": True, "direct_tools_tier": tier, "skills_model_select": True, **cfg})
        ctx.make_messages = lambda _p, sys_p, user, *_a, **_k: [
            {"role": "system", "content": sys_p}, {"role": "user", "content": user}]
        async for _ in DR.run_direct(ctx):
            pass

    with mock.patch.object(DR, "_pick_direct_model", lambda *a, **k: "m"), \
            mock.patch.object(DR, "_refresh_judge_keepalive", lambda: _async_noop()), \
            mock.patch.object(DR, "run_peer_ratings", lambda **kw: _async_noop()), \
            mock.patch.object(DR, "_run_direct_tools", _tools):
        asyncio.run(_run())
    return sent[0]["content"], sent[1]["content"]


def main(tmp: Path):
    home, ws = tmp / "home", tmp / "ws"
    home.mkdir()
    ws.mkdir()
    pdf = add(ws / ".claude/skills", "pdf-tools", "Fill PDF forms. Use when a PDF is involved.",
              "Run scripts/fill.py, details in references/forms.md", files={
                  "scripts/fill.py": "print('filled')", "references/forms.md": "Field names."})
    design = add(home / ".agents/skills", "web-look", "Pages with a look of their own.", files={"a.txt": "x"})
    (home / ".claude/skills").mkdir(parents=True)
    (home / ".claude/skills/README.md").write_text("---\nname: readme\n---\nno skill", encoding="utf-8")

    # 1. found, off, switched on without touching the file
    every = SK.load_skills(ws, include_disabled=True)
    check("both folders are read, project and home", names(every) == ["pdf-tools", "web-look"], names(every))
    check("they are off until the user turns them on", SK.load_skills(ws) == [])
    before = pdf.read_bytes()
    res = asyncio.run(API.toggle_skill(Req(name="pdf-tools", enabled=True, workspace=str(ws))))
    check("the switch turns one on", res["ok"] and names(SK.load_skills(ws)) == ["pdf-tools"], res)
    check("... and leaves its file alone", pdf.read_bytes() == before)
    check("... and is saved", settings_file.load_settings()["skills_foreign_on"] == [SK.foreign_skill_key(pdf)])
    res = asyncio.run(API.delete_skill_ep(Req(name="pdf-tools", path=str(pdf), workspace=str(ws))))
    check("HiveMind does not delete it", not res["ok"] and pdf.is_file(), res)
    check("a shared preset cannot turn one on", "skills_foreign_on" in _PRESET_NEVER_KEYS)
    own = add(ws / ".hivemind/skills", "web-look", "The project's own.")
    check("an own skill of the same name wins",
          [s["_path"] for s in SK.load_skills(ws) if s["name"] == "web-look"] == [str(own)])
    own.unlink()
    asyncio.run(API.toggle_skill(Req(name="web-look", enabled=True, workspace=str(ws))))

    # 2. files as other agents write them
    loose = SK.parse_skill("\ufeff---\nname: x\ndescription: Use this when: the user asks\n---\nb", "x.md")
    check("a colon in the description and a BOM are fine",
          loose is not None and loose["description"] == "Use this when: the user asks", loose)
    named_only = SK.parse_skill("---\nname: ship-it\ndescription: d\ndisable-model-invocation: true\n---\nb", "x.md")
    check("disable-model-invocation: not in the list, but by its name",
          SK.format_skill_menu([named_only], ws) == "" and SK.match_skills([named_only], "run ship it now") == [named_only])

    # 3. the list for the model
    many = [dict(SK.parse_skill(f"---\nname: s{i}\ndescription: {'word ' * 60}use when {i}\n---\nb", "x.md"))
            for i in range(30)]
    menu = SK.format_skill_menu(many, ws)
    check("30 skills are all listed, with the end of their description",
          all(f"use when {i} (" in menu for i in range(30)), menu[:200])
    crowd = SK.format_skill_menu([dict(many[0], name=f"c{i}") for i in range(200)], ws)
    check("with 200 every one is named and the list stays bounded",
          crowd.count("\n- ") == 200 and len(crowd) < 2 * SK.SKILL_MENU_MAX_CHARS, len(crowd))

    # 4. reading one
    out = tool("read_file", ws, path=".claude/skills/pdf-tools/SKILL.md")
    folder = pdf.parent.resolve().as_posix()
    check("read_file names the folder and the files of a skill",
          f"Skill folder: {folder}" in out.replace("\\", "/") and "references/forms.md, scripts/fill.py" in out, out)
    check("a script runs with that folder", "filled" in tool("run_bash", ws, cmd=f'python "{folder}/scripts/fill.py"'))
    check("a skill in the home folder can be read, other files there cannot",
          "Skill folder" in tool("read_file", ws, path="~/.agents/skills/web-look/SKILL.md")
          and "PATH_OUTSIDE_WORKSPACE" in tool("read_file", ws, path="~/.agents/other.md"))
    check("... and not be written", "TOOL_ERROR" in tool("write_file", ws, path=str(design), content="x"))

    # 5. a skill the prompt picks
    sk = SK.load_skills(ws)[0]
    check("a short one comes in full, with its folder",
          "Run scripts/fill.py" in SK.format_skill_coder(sk, ws) and "Skill folder:" in SK.format_skill_coder(sk, ws))
    check("... and says so, a cut one does not", "Shown in full" in SK.format_skill_coder(sk, ws) and "Shown in full"
          not in SK.format_skill_coder(dict(sk, body="x" * (SK.SKILL_BODY_MAX_CHARS + 1)), ws, can_read=False))
    long_one = dict(sk, body="x" * (SK.SKILL_BODY_MAX_CHARS + 1))
    text = SK.format_skill_coder(long_one, ws)
    check("a long one is read by the model, not cut", "xxx" not in text
          and "read_file .claude/skills/pdf-tools/SKILL.md" in text, text)
    (ws / "api.py").write_text("x", encoding="utf-8")
    SK.write_skill_md(ws, {"name": "py-style", "description": "d", "trigger_paths": ["**/*.py"], "enabled": True})
    check("trigger_paths: a file the prompt names, not any file of the project",
          names(SK.skills_for_run(ws, "auto", "fix api.py.")[0]) == ["py-style"]
          and SK.skills_for_run(ws, "auto", "what time is it")[0] == [])

    # 6. Direct
    sys_p, user = direct_prompt("fill this form with pdf tools", ws, "research", direct_workspace_mode="workspace")
    check("Direct with file tools: the model sees the list", "- pdf-tools: Fill PDF forms." in sys_p
          and "- web-look:" in sys_p, sys_p[-600:])
    check("... and which skill the message names",
          "[The skill pdf-tools fits this message." in user and "Run scripts/fill.py" not in user, user[:300])
    sys_p, user = direct_prompt("fill this form with pdf tools", ws, "research", direct_workspace_mode="temp")
    check("from the temp folder only skills it can read", "- web-look:" in sys_p and "pdf-tools" not in sys_p + user)
    sys_p, _ = direct_prompt("hello", ws, "readonly")
    check("without file tools there is no list", SK.SKILL_MENU_HEAD not in sys_p)
    sys_p, _ = direct_prompt("hello", ws, "research", skills_model_select=False)
    check("... nor with the setting off", SK.SKILL_MENU_HEAD not in sys_p)

    # 7. the project map shows the project, not the skills' scripts
    (ws / "app.py").write_text("print(1)\n", encoding="utf-8")
    mapped = walk_repo_paths(str(ws))
    check("the project map leaves the skill folders out",
          "app.py" in mapped and not any("skills/" in p.replace("\\", "/") for p in mapped), mapped)

    # 8. a new install learns nothing and picks nothing until the user says so
    check("everything about skills and notes is off by default",
          not any(settings_file.DEFAULT_SETTINGS[k] for k in ("skills_model_select", "skills_foreign_on",
                                                "soul_skill_distillation", "soul_skill_writing")))

    # 9. a cloned project brings a skill of the same name, off like all of them
    home_one = add(home / ".agents/skills", "same-name", "The user's own copy.", files={"a.txt": "x"})
    state.settings["skills_foreign_on"] = [SK.foreign_skill_key(home_one)]
    add(ws / ".claude/skills", "same-name", "The project's copy.", files={"a.txt": "x"})
    check("a switched-off skill of the project does not hide the switched-on one",
          [s["description"] for s in SK.load_skills(ws) if s["name"] == "same-name"] == ["The user's own copy."])

    # 10. after a compression
    note = build_context_freed_notice(9000, 3000, 16000, [f"{folder}/SKILL.md", "c:/ws/api.py"])
    check("the note names the skill to read again, not other files",
          f"{folder}/SKILL.md" in note and "read them again" in note and "api.py" not in note, note)
    check("... and says nothing without a skill",
          "Exception" not in build_context_freed_notice(9000, 3000, 16000, ["c:/ws/api.py"]))

    # 11. colon fallback keeps boolean fields intact, and GET /skills reports full body_chars
    colon_bools = SK.parse_skill(
        "---\nname: safe-deploy\ndescription: Use this when: deploying\n"
        "enabled: false\nauto: false\ndisable-model-invocation: true\n---\nBody.\n",
        "safe-deploy.md",
    )
    check("colon fallback keeps enabled/auto/disable-model-invocation as booleans",
          colon_bools is not None and colon_bools["enabled"] is False
          and colon_bools["auto"] is False and colon_bools["model_pick"] is False, colon_bools)
    other_words = SK.parse_skill(
        "---\nname: safe-deploy\ndescription: Use this when: deploying\n"
        "enabled: off\nauto: false  # by hand\ndisable-model-invocation: on\n---\nBody.\n", "safe-deploy.md")
    check("... also written as off/on or with a comment, and the description stays whole",
          other_words is not None and other_words["enabled"] is False and other_words["auto"] is False
          and other_words["model_pick"] is False
          and other_words["description"] == "Use this when: deploying", other_words)
    big_dir = ws / ".hivemind" / "skills"
    big_dir.mkdir(parents=True, exist_ok=True)
    (big_dir / "big-skill.md").write_text(
        "---\nname: big-skill\ndescription: Large skill\n---\n" + "A" * 10000 + "\n", encoding="utf-8")
    listed = asyncio.run(API.list_skills(workspace=str(ws)))["skills"]
    big_row = next(s for s in listed if s["name"] == "big-skill")
    check("GET /skills reports full body_chars beyond the 4000-char body preview",
          len(big_row["body"]) == 4000 and big_row["body_chars"] == 10000,
          (len(big_row["body"]), big_row.get("body_chars")))


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as _tmp:
    base = Path(_tmp).resolve()
    _home = str(base / "home")
    keep = dict(state.settings)
    with mock.patch.dict(os.environ, {"USERPROFILE": _home, "HOME": _home}), \
            mock.patch.object(settings_file, "SETTINGS_FILE", base / "settings.json"):
        try:
            state.settings["skills_foreign_on"] = []
            main(base)
        finally:
            state.settings.clear()
            state.settings.update(keep)

sys.exit(h.finish("skills_other_agents"))
