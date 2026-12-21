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
    cands = [dict(n, source="insight_extractor:pattern") for n in notes[:2]]
    picked = select_skill_candidates(cands, workspace=str(B))
    check("3 skill candidates come from the target project only",
          len(picked) == 1 and picked[0]["workspace"] == M.project_key(str(B)))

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

print(f"\nSUMMARY insights_per_project: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
