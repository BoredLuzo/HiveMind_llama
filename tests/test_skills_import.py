# -*- coding: utf-8 -*-
"""Skills from other tools, skills written by a model, and the switch.

Pinned here:
  1. a folder skill (<name>/SKILL.md, Claude format) is read; without
     HiveMind triggers its name in the prompt picks it
  2. importing copies a skill (file or folder with its files) switched off,
     and refuses a second skill of the same name or a path without a skill
  3. the switch also works on a skill that had no `enabled:` line
  4. a long skill body is cut in the coder prompt, with the path to the rest
  5. "Write skill" stores the model's skill switched off; a non-skill answer
     is reported and writes nothing
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import hive_functions.skills as SK  # noqa: E402

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {name} {extra}")
    else:
        failed += 1
        print(f"  FAIL {name} {extra}")


CLAUDE_SKILL = "---\nname: pdf-tools\ndescription: Work with PDF files.\n---\n\n# PDF\nUse pypdf.\n"

with tempfile.TemporaryDirectory(prefix="hm_skills_") as _td:
    td = Path(_td)
    home = td / "home"
    home.mkdir()
    _env_keep = {k: os.environ.get(k) for k in ("USERPROFILE", "HOME")}
    os.environ["USERPROFILE"] = os.environ["HOME"] = str(home)  # never the real ~/.hivemind
    try:
        ws = td / "proj"
        ws.mkdir()
        src = td / "elsewhere" / "pdf-tools"
        (src / "scripts").mkdir(parents=True)
        (src / "SKILL.md").write_text(CLAUDE_SKILL, encoding="utf-8")
        (src / "scripts" / "fill.py").write_text("print(1)\n", encoding="utf-8")

        # 1 + 2: folder import, switched off
        name, err = SK.import_skill(src, "project", ws)
        target = ws / ".hivemind" / "skills" / "pdf-tools"
        check("2a a folder skill is copied with its files",
              name == "pdf-tools" and not err and (target / "scripts" / "fill.py").is_file(), err)
        all_sk = SK.load_skills(ws, include_disabled=True)
        sk = next((s for s in all_sk if s["name"] == "pdf-tools"), None)
        check("2b it arrives switched off", sk is not None and sk["enabled"] is False
              and SK.load_skills(ws) == [])
        check("1a its name is its trigger", sk is not None and sk["derived_triggers"]
              and "pdf tools" in sk["trigger_keywords"])

        # 3: the switch adds the missing line, then flips it
        check("3a switching on works", SK.set_skill_enabled(sk["_path"], True)
              and [s["name"] for s in SK.load_skills(ws)] == ["pdf-tools"])
        check("1b the name in the prompt picks it",
              [s["name"] for s in SK.match_skills(SK.load_skills(ws), "fill the form with pdf tools")] == ["pdf-tools"]
              and SK.match_skills(SK.load_skills(ws), "fix the login page") == []
              and SK.match_skills([dict(sk, trigger_keywords=["ui"])], "build the parser") == [])
        check("3b switching on twice is still ok", SK.set_skill_enabled(sk["_path"], True))

        name2, err2 = SK.import_skill(src, "project", ws)
        check("2c the same name twice is refused", name2 == "" and "already exists" in err2, err2)
        name3, err3 = SK.import_skill(td / "elsewhere", "project", ws)
        check("2d a folder without a skill is refused", name3 == "" and "no skill found" in err3, err3)

        flat = td / "notes.md"
        flat.write_text("---\nname: Commit Style\ndescription: Short commit messages.\n---\nOne line.\n",
                        encoding="utf-8")
        name4, err4 = SK.import_skill(flat, "global", ws)
        check("2e a single file goes to the all-projects folder",
              name4 == "commit-style" and (home / ".hivemind" / "skills" / "commit-style.md").is_file(), err4)

        # 4: body cut
        long_sk = dict(sk, body="x" * (SK.SKILL_BODY_MAX_CHARS + 500))
        out = SK.format_skill_coder(long_sk)
        check("4 a long skill is cut in the coder prompt", len(out) < SK.SKILL_BODY_MAX_CHARS + 400
              and sk["_path"] in out)

        # 5: write endpoint
        import core.state as _state
        import learning.insights as LI
        import routers.skills as RSK

        answers = []

        class _Ollama:
            async def chat(self, **kw):
                return answers.pop(0)

        class _Pipe:
            ollama = _Ollama()

        class _Req:
            def __init__(self, body):
                self._b = body

            async def json(self):
                return self._b

        _keep = (_state.pipeline, LI._post_run_worker_model)
        try:
            _state.pipeline = _Pipe()
            LI._post_run_worker_model = lambda: "small:1b"
            answers.append('{"name": "api-endpoints", "description": "Use this when adding an endpoint.",'
                           ' "trigger_keywords": ["endpoint", "route"], "trigger_paths": ["routers/**"],'
                           ' "instructions": ["Add the route in routers/", "Register it in server.py"]}')
            res = asyncio.run(RSK.write_skill_ep(_Req({"request": "how we add API endpoints here",
                                                       "workspace": str(ws)})))
            written = next((s for s in SK.load_skills(ws, include_disabled=True) if s["name"] == "api-endpoints"), None)
            check("5a a written skill is stored switched off", res.get("ok") and written is not None
                  and written["enabled"] is False and "Register it in server.py" in written["body"], repr(res))
            answers.append("Sure! Here are some tips about endpoints.")
            before = sorted(p.name for p in (ws / ".hivemind" / "skills").iterdir())
            res2 = asyncio.run(RSK.write_skill_ep(_Req({"request": "how we add API endpoints here",
                                                        "workspace": str(ws)})))
            check("5b a non-skill answer is reported and writes nothing", not res2.get("ok") and res2.get("error")
                  and sorted(p.name for p in (ws / ".hivemind" / "skills").iterdir()) == before, repr(res2))
        finally:
            _state.pipeline, LI._post_run_worker_model = _keep
    finally:
        for k, v in _env_keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

print(f"\nSUMMARY skills_import: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
