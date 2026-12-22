# -*- coding: utf-8 -*-
"""Learned insights and skills stay inside the project they came from.

Pinned here:
  1. a note saved for project A is never shown in a run on project B
  2. the distiller does not merge notes of two projects into one
  3. skill candidates come only from the project the skill is written into
  4. the insight extractor sees what the run changed (a diff, not only names)
  5. the old top-20 skill dump is gone: a soul cycle writes no skill files
  6. the Insights view gets every note with its project, newest first
"""
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hive_functions import memory as M  # noqa: E402
from hive_functions.skill_distiller import SkillDistiller  # noqa: E402
from hive_functions.skills import select_skill_candidates  # noqa: E402
from hive_functions.soul_engine import run_soul_cycle  # noqa: E402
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


with tempfile.TemporaryDirectory(prefix="hm_insights_") as _td:
    A, B = Path(_td) / "proj_a", Path(_td) / "proj_b"
    A.mkdir()
    B.mkdir()

    # 1. retrieval is per project
    m = M.Memory()
    m._insights = []
    m._insight_path = Path(_td) / "db_a.json"  # never the real store
    m.remember_repo_insight("Always close the database session in repo.py after a query",
                            trigger_path="repo.py", workspace=str(A))
    hits_a = m.query_repo_insights("database session query", trigger_path=str(A), workspace=str(A))
    hits_b = m.query_repo_insights("database session query", trigger_path=str(B), workspace=str(B))
    hits_none = m.query_repo_insights("database session query")
    check("1a the project's own note is found", len(hits_a) == 1, repr(hits_a)[:120])
    check("1b another project never sees it", hits_b == [] and hits_none == [])

    # 2. no merging across projects
    same_text = "Run the migrations before the tests in this repo"
    notes = [
        {"insight": same_text, "trigger_path": "", "workspace": M.project_key(str(A)),
         "embedding": M._hash_embedding(same_text), "relevance_score": 0.8, "merge_count": 1},
        {"insight": same_text, "trigger_path": "", "workspace": M.project_key(str(B)),
         "embedding": M._hash_embedding(same_text), "relevance_score": 0.8, "merge_count": 1},
        {"insight": same_text + ".", "trigger_path": "", "workspace": M.project_key(str(A)),
         "embedding": M._hash_embedding(same_text + "."), "relevance_score": 0.8, "merge_count": 1},
    ]
    merged = SkillDistiller()._merge_similar(notes)
    by_ws = sorted((n["workspace"].rsplit("/", 1)[-1], n.get("merge_count", 1)) for n in merged)
    check("2 similar notes merge within a project, never across two", by_ws == [("proj_a", 2), ("proj_b", 1)],
          repr(by_ws))

    # 3. skill candidates per project
    cands = [dict(n, source="insight_extractor:pattern", merge_count=2) for n in notes[:2]]
    picked = select_skill_candidates(cands, workspace=str(B))
    check("3 skill candidates come from the target project only",
          len(picked) == 1 and picked[0]["workspace"] == M.project_key(str(B)))
    once = [dict(n, source="insight_extractor:pattern", relevance_score=1.0) for n in notes[:2]]
    check("3b a note seen once becomes no skill, even as a sure pattern",
          select_skill_candidates(once, workspace=str(B)) == [])

    # 4. the extractor sees the change
    f = A / "app.py"
    f.write_text("value = 1\n", encoding="utf-8")
    tx = WorkspaceTransaction()
    tx.begin()
    tx.capture_before(f)
    f.write_text("value = 2\n", encoding="utf-8")
    (A / "new.py").write_text("print('hi')\n", encoding="utf-8")
    excerpt = LI.changes_excerpt(["app.py", "new.py"], str(A), tx)
    check("4a a diff for a file the run changed", "-value = 1" in excerpt and "+value = 2" in excerpt, excerpt[:200])
    check("4b the first lines of a file the snapshot did not see", "print('hi')" in excerpt)

    sent = {}

    class _Ollama:
        async def chat(self, **kw):
            sent["user"] = kw["messages"][1]["content"]
            return '[{"insight": "app.py keeps its value as a module constant", "type": "pattern",' \
                   ' "trigger_path": "app.py", "confidence": 0.9}]'

    class _Pipe:
        ollama = _Ollama()

    m2 = M.Memory()
    m2._insights = []
    m2._insight_path = Path(_td) / "db_b.json"
    _keep = (LI._bg_insight_sem, LI._pipeline, LI._memory, LI._registry_get, LI._low_ram_skip)
    try:
        LI.init_insights(insight_sem=asyncio.Semaphore(1), registry_get_fn=lambda r: "small:1b",
                         pipeline_obj=_Pipe(), memory_obj=m2)
        LI._low_ram_skip = lambda: False
        _orig_loaded = LI._loaded_model_name
        LI._loaded_model_name = lambda: None
        asyncio.run(LI._run_insight_extractor("make value 2", ["app.py"], "ok", [], str(A), changes=excerpt))
        LI._loaded_model_name = _orig_loaded
    finally:
        LI._bg_insight_sem, LI._pipeline, LI._memory, LI._registry_get, LI._low_ram_skip = _keep
    check("4c the extractor prompt carries the diff", "+value = 2" in sent.get("user", ""))
    check("4d the saved note belongs to the run's project",
          [M.project_key(n["workspace"]) for n in m2._insights] == [M.project_key(str(A))]
          and m2._insights[0]["workspace"] == str(A.resolve()))

    # 5. no skill files from a soul cycle
    class _Mem:
        _insights = list(notes)
        _insight_lock = None

        def _persist_insights(self):
            pass

    legacy = ROOT / "learning_logs" / "skills"
    existed = legacy.exists()
    run_soul_cycle(_Mem(), {"soul_skill_distillation": True, "soul_skill_writing": True}, [])
    check("5 a soul cycle writes no skill files", legacy.exists() == existed and not existed)

# 6. the endpoint behind the Insights view
import threading  # noqa: E402
import core.state as _state  # noqa: E402
import routers.soul as RS  # noqa: E402

class _MemView:
    _insight_lock = threading.Lock()
    _insights = [
        {"insight": "old a", "workspace": "C:/p/a", "saved_at": "2026-12-01T10:00:00", "relevance_score": 0.9},
        {"insight": "new b", "workspace": "C:/p/b", "saved_at": "2026-12-20T10:00:00", "relevance_score": 0.2},
        {"insight": "new a", "workspace": "C:/p/a", "saved_at": "2026-12-10T10:00:00", "relevance_score": 0.5},
    ]

class _PipeView:
    memory = _MemView()

_keep_pipe = _state.pipeline
try:
    _state.pipeline = _PipeView()
    view = asyncio.run(RS.get_soul_insights())
finally:
    _state.pipeline = _keep_pipe
check("6 the Insights view lists every note with its project, newest first",
      [(i["insight"], i["workspace"]) for i in view["insights"]]
      == [("new b", "C:/p/b"), ("new a", "C:/p/a"), ("old a", "C:/p/a")] and view["total"] == 3)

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

_d_a = {"insight": "a", "workspace": "C:/proj/a", "trigger_path": "app.py",
        "saved_at": "2020-01-01T00:00:00", "relevance_score": 0.8}
_d_b = {"insight": "b", "workspace": "C:/proj/b", "trigger_path": "app.py",
        "saved_at": "2020-01-01T00:00:00", "relevance_score": 0.8}
_decayed = SkillDistiller()._decay([_d_a, _d_b], ["app.py"], workspace="C:/proj/a")
check("7d SkillDistiller._decay leaves other projects untouched",
      _decayed[0]["relevance_score"] > 0.8 and _decayed[1]["relevance_score"] == 0.8, repr(_decayed))

# 8. which notes fade, and what the merge keeps
_old = "2020-01-01T00:00:00"
_pathless, _ownerless, _kept = SkillDistiller()._decay([
    {"insight": "a", "workspace": "C:/proj/a", "trigger_path": "", "saved_at": _old, "relevance_score": 0.8},
    {"insight": "b", "workspace": "", "trigger_path": "x.py", "saved_at": _old, "relevance_score": 0.8},
    {"insight": "c", "workspace": "C:/proj/c", "trigger_path": "x.py", "saved_at": _old, "relevance_score": 0.8},
], ["app.py"], workspace="C:/proj/a")
check("8a a note without a file fades like the others, so does one without a project",
      _pathless["relevance_score"] < 0.8 and _ownerless["relevance_score"] < 0.8 and _kept["relevance_score"] == 0.8)
_merged = SkillDistiller()._merge_cluster([{"insight": "short", "distilled_skill": "my-skill"},
                                           {"insight": "a longer text"}])
check("8b a merged note remembers the skill already written from it", _merged.get("distilled_skill") == "my-skill")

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
    _tx_new = new_transaction()
    check("10b a new run starts without it", not _tx_new.has_initial_snapshot(_c1))

# 11. the learning steps of a run follow each other; a skill is written once
from types import SimpleNamespace  # noqa: E402
from core.duo_finalize import _learn_from_run  # noqa: E402
from hive_functions import skills as SK  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_ins_learn_") as _ltd:
    _ws = Path(_ltd) / "proj"
    _ws.mkdir()
    (_ws / "app.py").write_text("x = 1\n", encoding="utf-8")
    _db = Path(_ltd) / "notes.json"
    m3 = M.Memory()
    m3._insights = []
    m3._insight_path = _db
    _note = "Run the database migrations before the tests in this project"
    m3.remember_repo_insight(_note, source="critic", workspace=str(_ws), relevance_score=0.9)
    _asked = []

    class _Ollama3:
        async def chat(self, **kw):
            _asked.append(kw["messages"][1]["content"])
            if "Insight:" in _asked[-1]:
                return '{"name": "db-migrations", "description": "d", "instructions": ["migrate first"]}'
            return '[{"insight": "%s", "type": "gotcha", "confidence": 0.9}]' % _note

    _pipe3 = SimpleNamespace(ollama=_Ollama3(), memory=m3)
    _keep3 = (LI._bg_insight_sem, LI._pipeline, LI._memory, LI._registry_get, LI._low_ram_skip, LI._loaded_model_name)
    _ctx3 = SimpleNamespace(user_input="make the tests run", pipeline=_pipe3, run_soul_cycle=run_soul_cycle,
                            settings={"soul_skill_writing": True},  # writing alone merges too
                            run_insight_extractor=LI._run_insight_extractor,
                            run_skill_distillation=LI._run_skill_distillation)

    async def _learn():
        LI.init_insights(insight_sem=asyncio.Semaphore(1), registry_get_fn=lambda r: "small:1b",
                         pipeline_obj=_pipe3, memory_obj=m3)
        await _learn_from_run(_ctx3, workspace=str(_ws), files=["app.py"], verdict="ok", issues=[], focus=[], tx=None)

    try:
        LI._low_ram_skip = lambda: False
        LI._loaded_model_name = lambda: None
        asyncio.run(_learn())
        import json as _json
        _saved = _json.loads(_db.read_text(encoding="utf-8"))
        _skill_md = _ws / ".hivemind" / "skills" / "db-migrations.md"
        check("11a the repeated note is merged, saved and became a skill in one pass",
              len(_saved) == 1 and _saved[0]["merge_count"] == 2
              and _saved[0].get("distilled_skill") == "db-migrations" and _skill_md.is_file(),
              repr([(n["insight"][:20], n["merge_count"], n.get("distilled_skill")) for n in _saved]))
        _skill_md.write_text("---\nname: db-migrations\n---\nedited by the user\n", encoding="utf-8")
        _n = len([a for a in _asked if "Insight:" in a])
        asyncio.run(_learn())
        check("11b the next run does not write it again", len([a for a in _asked if "Insight:" in a]) == _n)
        m3._insights[0].pop("distilled_skill")  # another note, same skill name from the model
        asyncio.run(LI._run_skill_distillation(str(_ws)))
        check("11c a skill of that name is kept as the user left it",
              "edited by the user" in _skill_md.read_text(encoding="utf-8")
              and m3._insights[0].get("distilled_skill") == "db-migrations")
    finally:
        (LI._bg_insight_sem, LI._pipeline, LI._memory, LI._registry_get, LI._low_ram_skip,
         LI._loaded_model_name) = _keep3
    check("11d a folder skill counts as existing", not SK.skill_file_exists(_ws, "folder-one")
          and (_ws / ".hivemind" / "skills" / "folder-one").mkdir() is None
          and SK.skill_file_exists(_ws, "folder-one"))

# 12. a full store stays fast: the project folder is looked up once per project, not per pair
import time as _time  # noqa: E402
_many = [{"insight": f"note {i} on topic {i * 7}", "trigger_path": f"src/f{i}.py", "workspace": f"C:/work/p{i % 3}",
          "relevance_score": 0.8, "saved_at": _old, "embedding": M._hash_embedding(f"x{i}")} for i in range(400)]
_t0 = _time.monotonic()
SkillDistiller().run(_many, ["src/f1.py"], workspace="C:/work/p1")
check("12 a learning pass over 400 notes takes seconds at most", _time.monotonic() - _t0 < 5.0)

# 13. skills_thinking resolver, JSON sampler, [Learning] stream events, sem & OSError guard
from core.duo_finalize import _learn_from_run_stream  # noqa: E402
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

with tempfile.TemporaryDirectory(prefix="hm_ins_stream_") as _std:
    _ws13 = Path(_std) / "proj"
    _ws13.mkdir()
    (_ws13 / "app.py").write_text("a = 1\n", encoding="utf-8")
    _m13 = M.Memory()
    # the same note from an earlier run: this run's note is the second one
    _note13 = "Always use stream events for visible learning"
    _m13._insights = [{"insight": _note13, "trigger_path": "", "workspace": M.project_key(str(_ws13)),
                       "embedding": M._hash_embedding(_note13), "relevance_score": 0.8, "merge_count": 1,
                       "source": "insight_extractor:pattern",
                       "saved_at": _time.strftime("%Y-%m-%dT%H:%M:%S")}]
    _m13._insight_path = Path(_std) / "notes.json"
    _seen_kw: list[dict] = []

    class _Ollama13:
        async def chat(self, **kw):
            _seen_kw.append(dict(kw))
            if "Insight:" in kw["messages"][1]["content"]:
                return '{"name": "stream-skill", "description": "d", "instructions": ["step 1"]}'
            return '[{"insight": "Always use stream events for visible learning", "type": "pattern", "confidence": 0.9}]'

    _pipe13 = SimpleNamespace(ollama=_Ollama13(), memory=_m13)
    _keep13 = (LI._bg_insight_sem, LI._pipeline, LI._memory, LI._registry_get, LI._low_ram_skip, LI._loaded_model_name, _st13.settings)
    _ctx13 = SimpleNamespace(
        user_input="wire stream events", pipeline=_pipe13, run_soul_cycle=run_soul_cycle,
        settings={"soul_skill_writing": True, "skills_thinking": "off"},
        run_insight_extractor=LI._run_insight_extractor,
        run_skill_distillation=LI._run_skill_distillation,
    )

    async def _run13():
        _st13.settings = {"skills_thinking": "off", "skills_model": ""}
        LI.init_insights(insight_sem=asyncio.Semaphore(1), registry_get_fn=lambda r: "small:1b",
                         pipeline_obj=_pipe13, memory_obj=_m13)
        evs = []
        async for ev in _learn_from_run_stream(
            _ctx13, workspace=str(_ws13), files=["app.py"], verdict="ok", issues=[], focus=[],
            tx=None, preferred_model="coder:warm",
        ):
            evs.append(ev)
        # locked semaphore skips distillation
        _locked_sem = asyncio.Semaphore(1)
        await _locked_sem.acquire()
        LI._bg_insight_sem = _locked_sem
        _skipped = await LI._run_skill_distillation(str(_ws13))
        # _mark_insight_distilled survives OSError on persist
        _orig_persist = _m13._persist_insights
        _m13._persist_insights = lambda: (_ for _ in ()).throw(OSError("disk busy"))
        try:
            LI._mark_insight_distilled(_m13._insights[0], "oserror-ok")
            _oserr_ok = True
        except OSError:
            _oserr_ok = False
        finally:
            _m13._persist_insights = _orig_persist
        return evs, _skipped, _oserr_ok

    try:
        LI._low_ram_skip = lambda: False
        LI._loaded_model_name = lambda: None
        _evs13, _skip13, _oserr13 = asyncio.run(_run13())
    finally:
        (LI._bg_insight_sem, LI._pipeline, LI._memory, LI._registry_get, LI._low_ram_skip,
         LI._loaded_model_name, _st13.settings) = _keep13

    _msgs13 = [e.get("content", "") for e in _evs13]
    check("13g _learn_from_run_stream emits [Learning] status events",
          any("Extracting project insights" in m for m in _msgs13)
          and any("Saved 1 project insight(s) (coder:warm)" in m for m in _msgs13)
          and any("Created skill 'stream-skill'" in m for m in _msgs13),
          repr(_msgs13))
    check("13h extractor and distiller pass think=False, ctx=8192, _JSON_SIDE_SAMPLING, preferred_model",
          len(_seen_kw) == 2
          and all(k.get("think") is False and k.get("thinking_budget") == 0 and k.get("ctx") == 8192
                  and k.get("sampler") is LI._JSON_SIDE_SAMPLING and k.get("model") == "coder:warm"
                  for k in _seen_kw),
          repr([(k.get("model"), k.get("think"), k.get("ctx")) for k in _seen_kw]))
    check("13i _run_skill_distillation skips when semaphore is locked", _skip13 == "")
    check("13j _mark_insight_distilled survives OSError", _oserr13)

# 14. scaling timeout, honest error/timeout messages, break on timeout, prompt abort
_st14_keep = _st13.settings
try:
    _st13.settings = {"skills_thinking": "off", "skills_model": ""}
    check("14a timeout warm off=30s", LI._post_run_worker_timeout() == 30.0)
    _st13.settings = {"skills_thinking": "low", "skills_model": ""}
    check("14b timeout warm low=90s", LI._post_run_worker_timeout() == 90.0)
    _st13.settings = {"skills_thinking": "medium", "skills_model": ""}
    check("14c timeout warm medium=180s", LI._post_run_worker_timeout() == 180.0)
    _st13.settings = {"skills_thinking": "high", "skills_model": ""}
    check("14d timeout warm high=330s", LI._post_run_worker_timeout() == 330.0)
    _st13.settings = {"skills_thinking": "off", "skills_model": "small:1b"}
    check("14e timeout explicit model off=90s", LI._post_run_worker_timeout() == 90.0)
    _st13.settings = {"skills_thinking": "high", "skills_model": "small:1b"}
    check("14f timeout explicit model high=390s", LI._post_run_worker_timeout() == 390.0)
finally:
    _st13.settings = _st14_keep

with tempfile.TemporaryDirectory(prefix="hm_ins_err_") as _etd:
    _ws14 = Path(_etd) / "proj"
    _ws14.mkdir()
    (_ws14 / "app.py").write_text("x = 1\n", encoding="utf-8")
    _m14 = M.Memory()
    _m14._insights = [
        {"insight": f"Recurring pattern number {i} in this project", "source": "insight_extractor:pattern",
         "relevance_score": 0.9, "merge_count": 2, "workspace": str(_ws14), "trigger_path": "app.py"}
        for i in range(3)
    ]
    _m14._insight_path = Path(_etd) / "notes.json"
    _keep14 = (LI._bg_insight_sem, LI._pipeline, LI._memory, LI._registry_get,
               LI._low_ram_skip, LI._loaded_model_name, _st13.settings)

    async def _run14():
        _st13.settings = {"skills_thinking": "off", "skills_model": ""}
        _sd_calls = 0

        class _TimeoutOllama:
            async def chat(self, **kw):
                nonlocal _sd_calls
                if "Insight:" in kw["messages"][1]["content"]:
                    _sd_calls += 1
                raise asyncio.TimeoutError()

        _p_to = SimpleNamespace(ollama=_TimeoutOllama(), memory=_m14)
        LI.init_insights(insight_sem=asyncio.Semaphore(1), registry_get_fn=lambda r: "warm:7b",
                         pipeline_obj=_p_to, memory_obj=_m14)
        _c_to = SimpleNamespace(
            user_input="do work", pipeline=_p_to, run_soul_cycle=lambda *a, **kw: None,
            settings={"soul_skill_writing": True, "skills_thinking": "off"},
            run_insight_extractor=LI._run_insight_extractor,
            run_skill_distillation=LI._run_skill_distillation,
        )
        _evs_to = [ev async for ev in _learn_from_run_stream(
            _c_to, workspace=str(_ws14), files=["app.py"], verdict="ok", issues=[], focus=[], tx=None)]

        class _EmptyOllama:
            async def chat(self, **kw):
                return ""

        _p_em = SimpleNamespace(ollama=_EmptyOllama(), memory=_m14)
        LI._pipeline = _p_em
        _ie_empty = await LI._run_insight_extractor("t", ["app.py"], "ok", [], str(_ws14))

        class _SlowOllama:
            async def chat(self, **kw):
                await asyncio.sleep(10.0)
                return "[]"

        _p_sl = SimpleNamespace(ollama=_SlowOllama(), memory=_m14)
        LI._pipeline = _p_sl
        _abort_flag = [False]
        _c_ab = SimpleNamespace(
            run_id="r-abort-14", aborted=lambda: _abort_flag[0],
            user_input="do work", pipeline=_p_sl, run_soul_cycle=lambda *a, **kw: None,
            settings={"soul_skill_distillation": True, "skills_thinking": "off"},
            run_insight_extractor=LI._run_insight_extractor,
            run_skill_distillation=LI._run_skill_distillation,
        )

        async def _trigger_abort():
            await asyncio.sleep(0.15)
            _abort_flag[0] = True

        _t0_ab = _time.monotonic()
        _ab_task = asyncio.create_task(_trigger_abort())
        _evs_ab = [ev async for ev in _learn_from_run_stream(
            _c_ab, workspace=str(_ws14), files=["app.py"], verdict="ok", issues=[], focus=[], tx=None)]
        await _ab_task
        _ab_dt = _time.monotonic() - _t0_ab
        return _evs_to, _sd_calls, _ie_empty, _evs_ab, _ab_dt

    try:
        LI._low_ram_skip = lambda: False
        LI._loaded_model_name = lambda: "warm:7b"
        _evs_to, _sd_calls, _ie_empty, _evs_ab, _ab_dt = asyncio.run(_run14())
    finally:
        (LI._bg_insight_sem, LI._pipeline, LI._memory, LI._registry_get,
         LI._low_ram_skip, LI._loaded_model_name, _st13.settings) = _keep14

    _to_msgs = [e.get("content", "") for e in _evs_to]
    check("14g timeout reports failure instead of 'No new project insights'",
          any("Insight extraction failed" in m and "timed out" in m for m in _to_msgs)
          and not any("No new project insights" in m for m in _to_msgs),
          repr(_to_msgs))
    check("14h skill distillation breaks on first timeout (1 call, not 3) and reports it",
          _sd_calls == 1 and any("Skill writing skipped" in m and "timed out" in m for m in _to_msgs),
          repr((_sd_calls, _to_msgs)))
    check("14i empty extractor reply reports issue instead of silent empty",
          _ie_empty == (0, "warm:7b", "empty answer"), repr(_ie_empty))
    _ab_msgs = [e.get("content", "") for e in _evs_ab]
    check("14j abort cancels learning promptly (<1.5s) and emits Stopped",
          _ab_dt < 1.5 and any("[Learning] Stopped." in m for m in _ab_msgs),
          repr((_ab_dt, _ab_msgs)))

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

print(f"\nSUMMARY insights_per_project: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
