# -*- coding: utf-8 -*-
"""Project notes: few, kept up to date by the model, and never mixed between projects.

After a Code run the model sees what the run did and the project's numbered
notes. It adds at most two, confirms the ones that came up again and drops
the ones that are wrong now. A lesson from three runs may become a skill.
"""
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.duo_finalize import _learn_from_run_stream  # noqa: E402
from hive_functions import memory as M  # noqa: E402
from hive_functions import skills as SK  # noqa: E402
import learning.insights as LI  # noqa: E402
from tools.workspace import WorkspaceTransaction  # noqa: E402

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {name} {extra}")
    else:
        failed += 1
        print(f"  FAIL {name} {extra}")


class Model:
    """Answers the notes question with `notes`, the skill question with `skill`."""

    def __init__(self, notes="[]", skill="{}", delay=0.0):
        self.notes, self.skill, self.delay = notes, skill, delay
        self.asked: list[dict] = []

    async def chat(self, **kw):
        self.asked.append(kw)
        await asyncio.sleep(self.delay)
        answer = self.skill if kw["messages"][1]["content"].startswith("Insight:") else self.notes
        if isinstance(answer, Exception):
            raise answer
        return answer

    def questions(self, start):
        return [k["messages"][1]["content"] for k in self.asked if k["messages"][1]["content"].startswith(start)]


def memory(folder: Path) -> M.Memory:
    m = M.Memory()
    m._insight_path = folder / "notes.json"  # never the real store
    return m


events: list[dict] = []  # of the last learn() call


def learn(model, mem, ws, *, files=("app.py",), writing=False, stop=None, sem=None, **run) -> list[str]:
    """One finished run on ws; returns its status lines in the chat."""
    pipe = SimpleNamespace(ollama=model, memory=mem)
    ctx = SimpleNamespace(run_id="r1", aborted=lambda: bool(stop and stop()), user_input="do it", pipeline=pipe,
                          fixes=run.pop("fixes", []),
                          settings={"soul_skill_distillation": True, "soul_skill_writing": writing},
                          run_insight_extractor=LI._run_insight_extractor,
                          run_skill_distillation=LI._run_skill_distillation)

    async def _run():
        with mock.patch.multiple(LI, _bg_insight_sem=sem or asyncio.Semaphore(1), _registry_get=lambda r: "small:1b",
                                 _pipeline=pipe, _memory=mem, _low_ram_skip=lambda: False,
                                 _loaded_model_name=lambda: None):
            events[:] = [ev async for ev in _learn_from_run_stream(
                ctx, workspace=str(ws), files=list(files), issues=[], tx=run.pop("tx", None),
                preferred_model="coder:warm", **run)]
            return [ev["content"] for ev in events]
    return asyncio.run(_run())


def texts(mem, ws):
    return [(n["insight"], n["merge_count"]) for n in mem.project_notes(str(ws))]


with tempfile.TemporaryDirectory(prefix="hm_notes_") as _td:
    A, B = Path(_td) / "proj_a", Path(_td) / "proj_b"
    for _p in (A, B):
        _p.mkdir()
        (_p / "app.py").write_text("value = 1\n", encoding="utf-8")
    mem = memory(Path(_td))

    # 1. what the model sees
    tx = WorkspaceTransaction()
    tx.begin()
    tx.capture_before(A / "app.py")
    (A / "app.py").write_text("value = 2\n", encoding="utf-8")
    model = Model('[{"insight": "Close the session in app.py after a query", "trigger_path": "app.py"}]')
    lines = learn(model, mem, A, tx=tx, answer="Moved the value.", fixes=["'pytest' failed (x), it works since app.py changed"])
    asked = model.asked[0]["messages"][1]["content"]
    check("1a the model sees the task, the answer, what failed first and the diff",
          all(s in asked for s in ("Task: do it", "Moved the value.", "'pytest' failed", "+value = 2")), asked)
    check("1b the new note is stored and the chat says so",
          texts(mem, A) == [("Close the session in app.py after a query", 1)]
          and lines[-1].endswith("Project notes: 1 new"), repr(lines))
    check("1b2 only the result stays in the chat, with the note itself",
          [ev.get("keep") for ev in events] == [None, True]
          and [(n["state"], n["insight"]) for n in events[-1]["notes"]]
          == [("new", "Close the session in app.py after a query")], repr(events))
    check("1c another project never sees it", mem.project_notes(str(B)) == [] and mem.project_notes("") == [])

    # 2. the same lesson, an outdated one, nothing new
    model = Model('[{"same_as": 1, "insight": "in other words"}]')
    learn(model, mem, A)
    check("2a the notes so far are shown with numbers",
          "1. Close the session in app.py after a query" in model.asked[0]["messages"][1]["content"])
    check("2b a lesson that came up again counts up, without a second note",
          texts(mem, A) == [("Close the session in app.py after a query", 2)])
    check("2c a run that teaches nothing leaves no line and no change",
          len(learn(Model("[]"), mem, A)) == 1 and not events[0].get("keep") and len(texts(mem, A)) == 1)
    learn(Model('[{"insight": "Run the migrations before the tests", "same_as": null, "trigger_path": "gone.py"}]'), mem, A)
    check("2d a file the project does not have is not stored with the note",
          [n["trigger_path"] for n in mem.project_notes(str(A))] == ["app.py", ""])
    lines = learn(Model('[{"outdated": 1}, {"outdated": 9}, {"outdated": "x"}]'), mem, A)
    check("2e a note that is wrong now goes, wrong numbers change nothing",
          texts(mem, A) == [("Run the migrations before the tests", 1)] and lines[-1].endswith("1 removed"), repr(lines))
    check("2f the store on disk says the same",
          [n["insight"] for n in json.loads(mem._insight_path.read_text(encoding="utf-8"))]
          == ["Run the migrations before the tests"])

    # 3. the list stays short
    learn(Model(json.dumps([{"insight": f"lesson number {i}"} for i in range(5)])), mem, B)
    check("3a one run adds two notes at most", len(texts(mem, B)) == 2)
    learn(Model('[{"same_as": 2}]'), mem, B)
    kept = texts(mem, B)[0]
    for i in range(10):
        learn(Model(json.dumps([{"insight": f"run {i} lesson {j}"} for j in range(2)])), mem, B)
    check("3b a full list keeps the confirmed note and the newest",
          len(texts(mem, B)) == M.MAX_PROJECT_NOTES and texts(mem, B)[0] == kept
          and {"run 9 lesson 0", "run 9 lesson 1"} <= {n for n, _ in texts(mem, B)}, repr(texts(mem, B)))
    check("3c the other project kept its own", len(texts(mem, A)) == 1)

    # 4. a note about a deleted file, and the store of an older version
    (A / "old.py").write_text("x = 1\n", encoding="utf-8")
    learn(Model('[{"insight": "old.py needs a restart", "trigger_path": "old.py"}]'), mem, A, files=["old.py"])
    check("4a (the note is there)", len(texts(mem, A)) == 2)
    (A / "old.py").unlink()
    check("4b a note about a deleted file is not shown", len(texts(mem, A)) == 1)
    learn(Model('[{"same_as": 1}]'), mem, A)
    (A / "old.py").write_text("x = 1\n", encoding="utf-8")
    check("4b2 a run on a branch without the file does not delete the note",
          ("old.py needs a restart", 1) in texts(mem, A), repr(texts(mem, A)))
    (Path(_td) / "learning_logs").mkdir()
    (Path(_td) / "learning_logs" / "memories_db.json").write_text(json.dumps([
        {"insight": "a real note", "workspace": str(A), "source": "insight_extractor:gotcha", "trigger_path": "app.py",
         "embedding": [0.1], "embedding_v": 2, "relevance_score": 0.8, "saved_at": "2026-12-01T10:00:00"},
        {"insight": "Fix applied after 'x' failed", "workspace": str(A), "source": "critic_fail_fix_loop"}]),
        encoding="utf-8")
    (Path(_td) / "memory.json").write_text("{}", encoding="utf-8")
    old = M.Memory(Path(_td) / "memory.json")
    check("4c an old store loads without the automatic fix notes and the search data",
          [sorted(n) for n in old.project_notes(str(A))] == [["insight", "saved_at", "source", "trigger_path", "workspace"]])
    learn(Model('[{"same_as": 1}]'), old, A)
    check("4d an old note can be confirmed", texts(old, A) == [("a real note", 2)])

    # 4e. the next run on the project reads them
    from core.duo_runner import _duo_build_preloop_hints

    async def _hints(on: bool) -> str:
        out: dict = {}
        ctx = SimpleNamespace(settings={"duo_repo_memory_enabled": on, "duo_symbol_ref_enabled": False}, memory=old,
                              user_input="something else entirely", emit=lambda ev: asyncio.sleep(0, ev))
        async for _ in _duo_build_preloop_hints(ctx, str(A), False, out):
            pass
        return out["coder_dyn_hints"]

    check("4e the coder reads all notes, whatever the task is; off means none",
          "- a real note\n" in asyncio.run(_hints(True)) and "a real note" not in asyncio.run(_hints(False)))

    # 5. a skill needs a lesson from three runs, and is written once
    ws = Path(_td) / "proj_c"
    ws.mkdir()
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
    mem = memory(Path(_td))
    skill = '{"name": "db-migrations", "description": "d", "instructions": ["migrate first"]}'
    md = ws / ".hivemind" / "skills" / "db-migrations.md"
    learn(Model('[{"insight": "Run the migrations before the tests"}]', skill), mem, ws, writing=True)
    learn(Model('[{"same_as": 1}, {"same_as": 1}]', skill), mem, ws, writing=True)
    check("5a one run counts once, two runs write no skill", texts(mem, ws)[0][1] == 2 and not md.exists())
    model = Model('[{"same_as": 1}]', skill)
    lines = learn(model, mem, ws, writing=True, answer="Migrated, then tested.")
    check("5b the third run writes it, switched off",
          "enabled: false" in md.read_text(encoding="utf-8") and events[-1]["skill"] == "db-migrations"
          and events[-1]["keep"], repr(lines))
    check("5c the skill is written from the lesson and what the run did",
          "Migrated, then tested." in model.questions("Insight:")[0])
    md.write_text("---\nname: db-migrations\n---\nedited by the user\n", encoding="utf-8")
    model = Model('[{"same_as": 1}]', skill)
    learn(model, mem, ws, writing=True)
    check("5d the next run does not write it again", model.questions("Insight:") == [])
    mem._insights[0].pop("distilled_skill")  # another lesson, same skill name from the model
    learn(Model("[]", skill), mem, ws, writing=True)
    check("5e a skill of that name stays as the user left it", "edited by the user" in md.read_text(encoding="utf-8")
          and mem._insights[0]["distilled_skill"] == "db-migrations")
    (ws / ".hivemind" / "skills" / "folder-one").mkdir()
    check("5f a folder skill counts as existing", SK.skill_file_exists(ws, "folder-one"))

    # 8. what can go wrong
    check("8a no changed file, no question", learn(Model(), mem, ws, files=[]) == [])
    for name, answer, said in (("a timeout", asyncio.TimeoutError(), "timed out"), ("an empty answer", "", "empty answer"),
                               ("a broken engine", RuntimeError("x"), "RuntimeError")):
        lines = learn(Model(answer), mem, ws)
        check(f"8b {name} is reported", said in lines[-1] and "failed" in lines[-1], repr(lines))
    mem._insights = [{"insight": f"lesson {i} for a skill", "workspace": str(ws), "merge_count": 3} for i in range(3)]
    model = Model("[]", asyncio.TimeoutError())
    lines = learn(model, mem, ws, writing=True)
    check("8c skill writing stops at the first timeout and says so",
          len(model.questions("Insight:")) == 1 and "timed out" in lines[-1], repr(lines))
    busy = asyncio.Semaphore(1)
    asyncio.run(busy.acquire())
    lines = learn(Model(), mem, ws, writing=True, sem=busy)
    check("8d a busy model is not asked", "skipped (busy)" in lines[1] and "busy" in lines[-1], repr(lines))
    t0 = time.monotonic()
    lines = learn(Model(delay=10.0), mem, ws, stop=lambda: time.monotonic() - t0 > 0.2)
    check("8e Stop ends the learning at once", len(lines) == 1 and time.monotonic() - t0 < 2.0)
    with mock.patch.object(M, "write_json_atomic", side_effect=OSError("disk busy")):
        lines = learn(Model('[{"insight": "kept in memory"}]'), mem, ws)
    check("8f a full disk does not end the run with an error", lines[-1].endswith("Project notes: 1 new"))
    model = Model()
    learn(model, mem, ws)
    check("8g the warm coder model is asked, without thinking by default",
          [(k["model"], k["think"], k["ctx"]) for k in model.asked] == [("coder:warm", False, 8192)])

# 6. the endpoints behind the Notes tab
import threading  # noqa: E402
import core.state as _state  # noqa: E402
import routers.soul as RS  # noqa: E402

class _MemView:
    _insight_lock = threading.Lock()
    _insights = [
        {"insight": "old a", "workspace": "C:/p/a", "saved_at": "2026-12-01T10:00:00"},
        {"insight": "new b", "workspace": "C:/p/b", "saved_at": "2026-12-20T10:00:00"},
        {"insight": "new a", "workspace": "C:/p/a", "saved_at": "2026-12-10T10:00:00"},
    ]

class _PipeView:
    memory = _MemView()

_keep_pipe = _state.pipeline
try:
    _state.pipeline = _PipeView()
    view = asyncio.run(RS.get_soul_insights())
finally:
    _state.pipeline = _keep_pipe
check("6a the Notes tab lists every note with its project, newest first",
      [(i["insight"], i["workspace"]) for i in view["insights"]]
      == [("new b", "C:/p/b"), ("new a", "C:/p/a"), ("old a", "C:/p/a")] and view["total"] == 3)

with tempfile.TemporaryDirectory(prefix="hm_forget_") as _ftd:
    _m = memory(Path(_ftd))
    _m._insights = [{"insight": "same words", "workspace": w} for w in ("C:/p/a", "C:/p/b")]
    _req = SimpleNamespace(json=lambda: asyncio.sleep(0, {"workspace": "C:/p/a", "insight": "same words"}))
    with mock.patch.object(_state, "pipeline", SimpleNamespace(memory=_m)):
        _first, _again = (asyncio.run(RS.forget_insight(_req)) for _ in range(2))
    check("6b the button deletes one note, of this project only",
          (_first, _again) == ({"ok": True}, {"ok": False}) and [n["workspace"] for n in _m._insights] == ["C:/p/b"])

# 7. project_key edge cases, binary excerpt skip, and per-project decay (v1.8.5 audit)
from utils.file import project_key as _pkey  # noqa: E402
check("7a project_key preserves '/' and strips Windows extended prefix",
      _pkey("/") == "/" and _pkey(r"\\?\C:\Foo\Bar") == _pkey(r"C:\Foo\Bar"))
with tempfile.TemporaryDirectory(prefix="hm_ins_bin_") as _btd:
    _bp = Path(_btd) / "data.bin"
    _bp.write_bytes(b"\x00\x01\x02binary")
    check("7b changes_excerpt skips binary files",
          LI.changes_excerpt(["data.bin"], _btd, None) == "")
    _up = Path(_btd) / "same.py"
    _up.write_text("x = 1\n", encoding="utf-8")
    _tx_same = WorkspaceTransaction()
    _tx_same.begin()
    _tx_same.capture_before(_up)
    check("7c changes_excerpt skips tracked unchanged file",
          LI.changes_excerpt(["same.py"], _btd, _tx_same) == "")

# 9. the notes in the answer may contain brackets
_raw_notes = 'Here you go [2 notes]:\n```json\n[{"insight": "use items[0] and list[str]", "type": "pattern"},' \
             ' {"insight": "second"}]\n```'
check("9 brackets inside a note do not end the list",
      [n["insight"] for n in LI._parse_insight_list(_raw_notes)] == ["use items[0] and list[str]", "second"]
      and LI._parse_insight_list("no notes [none]") == [])

# 10. a run in chunks: the diff covers the whole run
from tools.workspace import new_transaction  # noqa: E402
with tempfile.TemporaryDirectory(prefix="hm_ins_chunk_") as _ctd:
    _c1, _c2 = Path(_ctd) / "one.py", Path(_ctd) / "two.py"
    _c1.write_text("one = 1\n", encoding="utf-8")
    _c2.write_text("two = 1\n", encoding="utf-8")
    new_transaction().begin()
    from tools.workspace import get_transaction
    get_transaction().capture_before(_c1)
    _c1.write_text("one = 2\n", encoding="utf-8")
    new_transaction(same_run=True).begin()
    get_transaction().capture_before(_c2)
    _c2.write_text("two = 2\n", encoding="utf-8")
    _ex = LI.changes_excerpt(["one.py", "two.py"], _ctd, get_transaction())
    check("10a the first chunk's change is still in the excerpt", "-one = 1" in _ex and "-two = 1" in _ex, _ex)
    big = LI.changes_excerpt(["one.py", "two.py"], _ctd, None, max_chars=60)
    check("10c a big file leaves room for the next one", "one.py" in big and "two.py" in big, big)
    _tx_new = new_transaction()
    check("10b a new run starts without it", not _tx_new.has_initial_snapshot(_c1))

# 13. the thinking setting
import core.state as _st13  # noqa: E402

_st13_keep = _st13.settings
try:
    _st13.settings = {"skills_thinking": "off"}
    check("13a resolve_skills_thinking off", LI.resolve_skills_thinking(base_max_tokens=1000) == (False, 0, 1000))
    check("13b resolve_skills_thinking low", LI.resolve_skills_thinking("low", base_max_tokens=1000) == (True, 1024, 2152))
    check("13c resolve_skills_thinking medium", LI.resolve_skills_thinking("medium", base_max_tokens=1000) == (True, 4096, 5224))
    check("13d resolve_skills_thinking high", LI.resolve_skills_thinking("high", base_max_tokens=1000) == (True, 8192, 9320))
    check("13e resolve_skills_thinking unknown falls back to off", LI.resolve_skills_thinking("bogus", base_max_tokens=1000) == (False, 0, 1000))
    check("13f _JSON_SIDE_SAMPLING omits repeat_penalty", "repeat_penalty" not in LI._JSON_SIDE_SAMPLING and LI._JSON_SIDE_SAMPLING["temperature"] == 0.2)
finally:
    _st13.settings = _st13_keep


# 14. the timeout grows with the thinking setting
_st14_keep = _st13.settings
try:
    _st13.settings = {"skills_thinking": "off", "skills_model": ""}
    check("14a timeout warm off=60s", LI._post_run_worker_timeout() == 60.0)
    _st13.settings = {"skills_thinking": "low", "skills_model": ""}
    check("14b timeout warm low=90s", LI._post_run_worker_timeout() == 90.0)
    _st13.settings = {"skills_thinking": "medium", "skills_model": ""}
    check("14c timeout warm medium=180s", LI._post_run_worker_timeout() == 180.0)
    _st13.settings = {"skills_thinking": "high", "skills_model": ""}
    check("14d timeout warm high=330s", LI._post_run_worker_timeout() == 330.0)
    _st13.settings = {"skills_thinking": "off", "skills_model": "small:1b"}
    check("14e timeout explicit model off=120s", LI._post_run_worker_timeout() == 120.0)
    _st13.settings = {"skills_thinking": "high", "skills_model": "small:1b"}
    check("14f timeout explicit model high=390s", LI._post_run_worker_timeout() == 390.0)
finally:
    _st13.settings = _st14_keep


# 15. the thinking limit reaches llama-server under the name it reads
import json as _json15  # noqa: E402
from unittest import mock as _mock15  # noqa: E402

import httpx as _httpx15  # noqa: E402

from backend import llama_client as _LC  # noqa: E402


async def _sent_payload(think, budget):
    sent = {}

    def _answer(req):
        sent.update(_json15.loads(req.content))
        return _httpx15.Response(200, json={"choices": [{"message": {"content": "[]"}}]})

    async def _port(*_a, **_kw):
        return 65000

    client = _LC.LlamaClient()
    client._client = _httpx15.AsyncClient(transport=_httpx15.MockTransport(_answer))
    with _mock15.patch.object(_LC.manager, "ensure_loaded", _port):
        await client.chat("m:7b", [{"role": "user", "content": "x"}], think=think, thinking_budget=budget)
    await client._client.aclose()
    return sent

check("15a thinking on: llama-server gets the limit",
      asyncio.run(_sent_payload(True, 4096)).get("thinking_budget_tokens") == 4096)
check("15b thinking off: no limit is sent",
      "thinking_budget_tokens" not in asyncio.run(_sent_payload(False, 0)))

# 16. duplicate new notes in one answer and strict 12-note cap on bulk writes
with tempfile.TemporaryDirectory(prefix="hm_cap16_") as _td16:
    _dup_raw = _json15.dumps([
        {"insight": "Always run migrations before tests"},
        {"insight": "Always run migrations before tests"},
    ])
    _dup_new, _dup_rep, _dup_out = LI._read_note_answer(_dup_raw, [], _td16)
    check("16a duplicate new note in one answer is kept once, not confirmed",
          len(_dup_new) == 1 and not _dup_rep and not _dup_out, (_dup_new, _dup_rep))
    _m16 = M.Memory(persist_path=None)
    _m16._insight_path = Path(_td16) / "ins.json"
    _m16.update_project_notes(_td16, [{"insight": f"old note {i:02d}", "trigger_path": ""} for i in range(5)], set(), set())
    _m16.update_project_notes(_td16, [{"insight": f"new note {i:02d}", "trigger_path": ""} for i in range(13)], set(), set())
    check("16b update_project_notes never exceeds 12 notes even with >12 new entries",
          len(_m16._insights) == 12, len(_m16._insights))
    (Path(_td16) / "README.md").write_text("x", encoding="utf-8")
    _m16.update_project_notes(_td16, [{"insight": "a note with a file", "trigger_path": "README.md"}], set(), set())
    check("16c the file keeps its spelling: Linux has no readme.md",
          [n["trigger_path"] for n in _m16._insights if n["trigger_path"]] == ["README.md"])
    _m16.update_project_notes(_td16, [], {"a note with a file"}, set())  # confirmed more often than the others
    (Path(_td16) / "README.md").unlink()
    _m16.update_project_notes(_td16, [{"insight": "one more note", "trigger_path": ""}], set(), set())
    check("16d a full list loses the note without its file first",
          len(_m16.project_notes(_td16)) == 12 and not any(n["trigger_path"] for n in _m16._insights))

print(f"\nSUMMARY insights_per_project: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
