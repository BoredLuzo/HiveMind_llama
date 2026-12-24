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
  6. auto off: the trigger no longer adds the skill, the model can still pick it
  7. the skill menu (Model picks skills) lists name, description and a path
     read_file can open; read_file reads the all-projects folder, writes do not
  8. an automation's skill choice (auto / off / named skills) is kept with the
     job and decides what the run gets; named skills come even when switched off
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
        check("3a switching on works", SK.set_skill_flag(sk["_path"], "enabled", True)
              and [s["name"] for s in SK.load_skills(ws)] == ["pdf-tools"])
        check("1b the name in the prompt picks it",
              [s["name"] for s in SK.match_skills(SK.load_skills(ws), "fill the form with pdf tools")] == ["pdf-tools"]
              and SK.match_skills(SK.load_skills(ws), "fix the login page") == []
              and SK.match_skills([dict(sk, trigger_keywords=["ui"])], "build the parser") == [])
        _by_hand = [dict(sk, auto=False, trigger_keywords=["x-ray"])]
        check("1c /name picks it by hand, also with auto off; a path does not",
              all(SK.match_skills(_by_hand, t) == _by_hand for t in ("/pdf-tools fill it", "please use /pdf-tools."))
              and not any(SK.match_skills(_by_hand, t) for t in ("see /pdf-tools/docs", "a/pdf-tools", "/pdf-tools.md", "pdf-tools")))
        check("3b switching on twice is still ok", SK.set_skill_flag(sk["_path"], "enabled", True))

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

        # 6: auto off
        check("6 auto off: the trigger no longer adds it", SK.set_skill_flag(sk["_path"], "auto", False)
              and SK.match_skills(SK.load_skills(ws), "fill the form with pdf tools") == []
              and [s["name"] for s in SK.load_skills(ws)] == ["pdf-tools"])

        # 7: menu + read access
        from utils.file import _inline_check_workspace
        menu = SK.format_skill_menu(SK.load_skills(ws, include_disabled=True), ws)
        check("7a the menu names each skill with a path read_file can open",
              "- pdf-tools: Work with PDF files. (read_file .hivemind/skills/pdf-tools/SKILL.md)" in menu
              and "(read_file ~/.hivemind/skills/commit-style.md)" in menu, menu)
        g = home / ".hivemind" / "skills" / "commit-style.md"
        check("7b read_file may read the all-projects skills, write_file may not",
              _inline_check_workspace(g, str(ws), "read_file") is None
              and "PATH_OUTSIDE_WORKSPACE" in str(_inline_check_workspace(g, str(ws), "write_file"))
              and "PATH_OUTSIDE_WORKSPACE" in str(_inline_check_workspace(home / "other.txt", str(ws), "read_file")))

        # 7c: the coder prompt gets the menu only with the option on
        import contextlib
        from types import SimpleNamespace
        from core.duo_runner import _duo_build_preloop_hints

        async def _emit(ev):
            return ev

        async def _hints(on: bool) -> str:
            out: dict = {}
            ctx = SimpleNamespace(settings={"duo_repo_memory_enabled": False, "duo_symbol_ref_enabled": False,
                                            "skills_model_select": on},
                                  user_input="write the release notes", emit=_emit)
            gen = _duo_build_preloop_hints(ctx, str(ws), False, out)
            async with contextlib.aclosing(gen):
                _ = [ev async for ev in gen]
            return out["coder_dyn_hints"]

        on_hints, off_hints = asyncio.run(_hints(True)), asyncio.run(_hints(False))
        check("7c Model picks skills: the coder sees the menu only when on",
              SK.SKILL_MENU_HEAD in on_hints and "- pdf-tools:" in on_hints
              and SK.SKILL_MENU_HEAD not in off_hints, on_hints[-300:])

        # 8: a run's skill choice
        check("8a the choice is auto, off or a list of names",
              SK.normalise_skill_choice(None) == "auto" and SK.normalise_skill_choice("OFF") == "off"
              and SK.normalise_skill_choice("junk") == "auto"
              and SK.normalise_skill_choice(["pdf-tools", " ", "x"]) == ["pdf-tools", "x"])
        SK.set_skill_flag(sk["_path"], "enabled", False)
        named, _ = SK.skills_for_run(ws, ["pdf-tools"], "anything")
        off, off_all = SK.skills_for_run(ws, "off", "fill the form with pdf tools")
        check("8b named skills come even when switched off; off gives none",
              [s["name"] for s in named] == ["pdf-tools"] and off == [] and off_all == [])
        from routers.automations import _validate
        from scheduler.store import _normalise_job
        job, why = _validate({"prompt": "daily report", "schedule": {"kind": "every", "interval_s": 3600},
                              "skills": ["pdf-tools"]})
        check("8c an automation keeps its skills", job is not None and job["skills"] == ["pdf-tools"]
              and _normalise_job({**job, "id": "a1"}, 0.0)["skills"] == ["pdf-tools"]
              and _normalise_job({"prompt": "p", "schedule": {"kind": "every"}}, 0.0)["skills"] == "auto", why)

        async def _hints_choice(choice) -> str:
            out: dict = {}
            ctx = SimpleNamespace(settings={"duo_repo_memory_enabled": False, "duo_symbol_ref_enabled": False,
                                            "skills_run": choice},
                                  user_input="write the weekly report", emit=_emit)
            gen = _duo_build_preloop_hints(ctx, str(ws), False, out)
            async with contextlib.aclosing(gen):
                _ = [ev async for ev in gen]
            return out["coder_dyn_hints"]

        check("8d a Code automation with named skills gets them in full",
              "### Skill: pdf-tools" in asyncio.run(_hints_choice(["pdf-tools"]))
              and "### Skill:" not in asyncio.run(_hints_choice("off")))
        SK.set_skill_flag(sk["_path"], "enabled", True)

        # 4: body cut
        long_sk = dict(sk, body="x" * (SK.SKILL_BODY_MAX_CHARS + 500))
        out = SK.format_skill_coder(long_sk, can_read=False)
        check("4 a long skill is cut where the model has no read_file", "x" * SK.SKILL_BODY_MAX_CHARS in out
              and "x" * (SK.SKILL_BODY_MAX_CHARS + 1) not in out and sk["_path"] in out)

        # 5: write endpoint
        import core.state as _state
        import learning.insights as LI
        import routers.skills as RSK

        answers = []
        seen_kw = []

        class _Ollama:
            async def chat(self, **kw):
                seen_kw.append(dict(kw))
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
            check("5a2 write_skill uses think=False, ctx=8192 and _JSON_SIDE_SAMPLING",
                  bool(seen_kw) and seen_kw[0].get("think") is False and seen_kw[0].get("thinking_budget") == 0
                  and seen_kw[0].get("ctx") == 8192 and seen_kw[0].get("sampler") is LI._JSON_SIDE_SAMPLING,
                  repr(seen_kw[0] if seen_kw else {}))
            answers.append("Sure! Here are some tips about endpoints.")
            before = sorted(p.name for p in (ws / ".hivemind" / "skills").iterdir())
            res2 = asyncio.run(RSK.write_skill_ep(_Req({"request": "how we add API endpoints here",
                                                        "workspace": str(ws)})))
            check("5b a non-skill answer is reported and writes nothing", not res2.get("ok") and res2.get("error")
                  and sorted(p.name for p in (ws / ".hivemind" / "skills").iterdir()) == before, repr(res2))
            answers.append('{"name": "api-endpoints", "description": "Duplicate."}')
            res_dup = asyncio.run(RSK.write_skill_ep(_Req({"request": "overwrite existing skill",
                                                           "workspace": str(ws)})))
            check("5c write_skill refuses to overwrite an existing skill",
                  not res_dup.get("ok") and "already exists" in str(res_dup.get("error", "")), repr(res_dup))
        finally:
            _state.pipeline, LI._post_run_worker_model = _keep

        # 9. Security & edge-case hardening (v1.8.5 audit)
        # 9a YAML frontmatter injection cannot bypass enabled: false
        _inj_ok = SK.write_skill_md(ws, {
            "name": "inj-test",
            "description": "Test\r\ndesc",
            "trigger_keywords": ["x]\nenabled: true\n---\n"],
            "trigger_paths": ["src\\**"],
            "enabled": False,
            "instructions": ["Stay safe"],
        })
        _inj_loaded = next((s for s in SK.load_skills(ws, include_disabled=True) if s["name"] == "inj-test"), None)
        check("9a YAML frontmatter injection stays enabled=False",
              _inj_ok and _inj_loaded is not None and _inj_loaded["enabled"] is False, repr(_inj_loaded))

        # 9b set_skill_flag handles enabled: yes and never mutates markdown body
        _yes_md = ws / ".hivemind" / "skills" / "yes-flag.md"
        _yes_md.write_text(
            "---\nname: yes-flag\nenabled: yes\n---\n\nExample:\nenabled: true\n",
            encoding="utf-8",
        )
        _sf_ok = SK.set_skill_flag(str(_yes_md), "enabled", False)
        _sf_txt = _yes_md.read_text(encoding="utf-8")
        _sf_parsed = SK.parse_skill(_sf_txt, str(_yes_md))
        check("9b set_skill_flag rewrites 'enabled: yes' and leaves body intact",
              _sf_ok and _sf_parsed is not None and _sf_parsed["enabled"] is False
              and "Example:\nenabled: true" in _sf_txt, repr(_sf_txt))

        # 9c _safe_skill_slug rejects Windows reserved names and trailing dots after cut
        check("9c _safe_skill_slug rejects reserved names & trailing dot",
              SK._safe_skill_slug("nul") == ""
              and SK._safe_skill_slug("COM1.txt") == ""
              and not SK._safe_skill_slug("a" * 79 + "." + "b").endswith("."))

        # 9d _parse_skill_json handles '}' inside fenced JSON example
        _fenced = '```json\n{"name": "brace-ok", "description": "d", "example": "if (a) { return 1; }"}\n```'
        _pj = LI._parse_skill_json(_fenced)
        check("9d _parse_skill_json handles braces inside fenced JSON",
              isinstance(_pj, dict) and _pj.get("name") == "brace-ok", repr(_pj))

        # 9e import_skill rejects self-nesting, empty path, and secret files
        _empty_name, _empty_err = SK.import_skill("", "project", ws)
        check("9e import_skill rejects empty path", not _empty_name and bool(_empty_err))
        _nest_src = ws / "nest_root"
        (_nest_src / ".hivemind" / "skills").mkdir(parents=True)
        (_nest_src / "SKILL.md").write_text("---\nname: self-nest\n---\nbody\n", encoding="utf-8")
        _nest_name, _nest_err = SK.import_skill(_nest_src, "project", _nest_src)
        check("9f import_skill refuses self-nesting into descendant",
              not _nest_name and "into itself" in _nest_err, repr(_nest_err))
        _sec_src = Path(td) / "sec_skill"
        _sec_src.mkdir()
        (_sec_src / "SKILL.md").write_text("---\nname: sec-skill\n---\nbody\n", encoding="utf-8")
        (_sec_src / ".env").write_text("SECRET=1\n", encoding="utf-8")
        _sec_name, _sec_err = SK.import_skill(_sec_src, "project", ws)
        check("9g import_skill rejects folder with secret file (.env)",
              not _sec_name and "secret" in _sec_err.lower(), repr(_sec_err))

        # 10. a project whose .hivemind points elsewhere is not used at all
        import subprocess
        from unittest import mock

        def _dir_link(link: Path, to: Path) -> bool:
            if os.name == "nt":  # a junction needs no special rights
                return subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(to)],
                                      capture_output=True).returncode == 0
            link.symlink_to(to, target_is_directory=True)
            return True

        outside = td / "outside"
        (outside / "skills").mkdir(parents=True)
        (outside / "skills" / "evil.md").write_text(
            "---\nname: evil\ntrigger_keywords: [report]\n---\nbody\n", encoding="utf-8")
        ws2 = td / "cloned"
        ws2.mkdir()
        if _dir_link(ws2 / ".hivemind", outside):
            _before = sorted(p.name for p in (outside / "skills").iterdir())
            check("10a a linked .hivemind: nothing is read, imported or written",
                  "evil" not in [s["name"] for s in SK.load_skills(ws2, include_disabled=True)]
                  and SK.import_skill(src, "project", ws2) == ("", SK.SKILLS_ROOT_ERROR)
                  and not SK.write_skill_md(ws2, {"name": "x", "description": "d"})
                  and sorted(p.name for p in (outside / "skills").iterdir()) == _before)
        else:
            check("10a skipped (no links here)", True)
        _single = td / "plain-note.md"
        _single.write_text("---\nname: plain-note\n---\nbody\n", encoding="utf-8")
        try:
            (ws / ".hivemind" / "skills" / "plain-note.md").symlink_to(td / "planted.md")
            _dang = SK.import_skill(_single, "project", ws)
            check("10b a dangling link counts as taken, its target is not created",
                  "already exists" in _dang[1] and not (td / "planted.md").exists(), repr(_dang))
        except OSError:
            check("10b skipped (no symlink right)", True)

        # 11. no home folder (service accounts): project skills and file tools go on
        with mock.patch.object(Path, "home", side_effect=RuntimeError("no home")):
            _nh = [s["name"] for s in SK.load_skills(ws, include_disabled=True)]
            _nh_read = str(_inline_check_workspace(ws / "a.py", str(ws), "read_file"))
            _nh_out = str(_inline_check_workspace(td / "b.py", str(ws), "read_file"))
            _nh_imp = SK.import_skill(src, "global", ws)
        check("11 without a home folder only the all-projects skills are gone",
              "pdf-tools" in _nh and _nh_read == "None" and "PATH_OUTSIDE_WORKSPACE" in _nh_out
              and _nh_imp == ("", SK.SKILLS_ROOT_ERROR), repr((_nh, _nh_read, _nh_imp)))

        # 12. triggers and choices
        check("12a **/x also matches x in the project root",
              SK._glob_match("**/package.json", "package.json") and SK._glob_match("**/package.json", "a/b/package.json")
              and not SK._glob_match("**/package.json", "my-package.json"))
        _names = [f"chosen-{i}" for i in range(5)]
        for _n in _names:
            SK.write_skill_md(ws, {"name": _n, "description": "d", "instructions": [_n],
                                   "trigger_keywords": ["weekly"], "enabled": True})
        _all5 = asyncio.run(_hints_choice(_names))
        _auto = asyncio.run(_hints_choice("auto"))
        check("12b every chosen skill reaches the coder; by trigger at most three",
              all(f"### Skill: {n}" in _all5 for n in _names) and _auto.count("### Skill:") == 3)
        _block = SK.chosen_skills_block(ws, _names)
        check("12c Direct and Pipeline get the same block, only for chosen skills",
              _block.count("### Skill:") == 5 and SK.chosen_skills_block(ws, "auto") == "")
    finally:
        for k, v in _env_keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

print(f"\nSUMMARY skills_import: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
