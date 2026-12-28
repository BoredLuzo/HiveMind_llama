# -*- coding: utf-8 -*-
"""Behavior checks: core/duo/_pre_explore.py pure helpers (B8, 2026-11-09).

The module's phases talk to LLMs and the workspace; its pure seams do not.
tests/test_prefill_log_tail.py already covers _walk_code_partitions, and
tests/test_pre_explore_globals.py covers the hive_functions
runner. This suite drives the remaining pure helpers:

  * _validate_explore_plan: error tokens, action-token floor, partitions
  * _partitions_from_window: top-dir grouping, size-desc order, chunking
  * _get_analysis_window: memo hit, TTL-window cap eviction
  * _window_params / _rebuild_tree_ctx_from_window
  * the phase sections: shared locals written back on every exit
  * sequential timeout: budget and the partitions kept
  * explore cache signature follows raw worker settings
  * saving what was explored keeps the rest of the chat's side file
  * an explorer only reads, and the coder after it works undisturbed
"""
import asyncio
import dataclasses
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import core.duo._pre_explore as PE  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check

# ── _validate_explore_plan ─────────────────────────────────────────────────
ok_empty = PE._validate_explore_plan("", ["core:sz1"])
ok_error = PE._validate_explore_plan("[web_search failed] no plan", ["core"])
ok_short = PE._validate_explore_plan("Just describing the situation calmly.",
                                     ["core"], min_steps=2)
check("plan validation rejects empty, error-token and action-less plans",
      ok_empty == (False, "explore_ctx is empty")
      and ok_error[0] is False and "error token" in ok_error[1]
      and ok_short[0] is False and "action tokens" in ok_short[1],
      f" ({ok_empty}/{ok_error}/{ok_short})")

plan = ("Plan:\n1. read core:sz1 files\n2. edit core:sz1/a.py\n"
        "3. write tests:sz1/test_a.py\n4. run the suite")
ok_full = PE._validate_explore_plan(plan, ["core:sz1", "tests:sz1"])
ok_partial = PE._validate_explore_plan(plan, ["core:sz1", "never:sz1"])
ok_missing = PE._validate_explore_plan(plan, ["ghost:sz1", "phantom:sz1"])
check("plan validation: partition refs ok when touched, rejected if all missing",
      ok_full == (True, "ok")
      and ok_partial[0] is True          # one unmentioned label is tolerated
      and ok_missing[0] is False and "no touched partitions" in ok_missing[1],
      f" ({ok_full}/{ok_partial}/{ok_missing})")

# ── _partitions_from_window ────────────────────────────────────────────────
parts = PE._partitions_from_window(
    ["core/a.py", "core/b.py", "core/c.py", "docs/readme.md", "app.py"], 2)
got = [(p["label"], p["paths"]) for p in parts]
check("partitions: grouped by top dir, biggest first, chunked with sz labels",
      got == [("core:sz1", ["core/a.py", "core/b.py"]),
              ("core:sz2", ["core/c.py"]),
              ("__root__", ["app.py"]),
              ("docs", ["docs/readme.md"])],
      f" ({got})")

# ── _get_analysis_window (memo) ────────────────────────────────────────────
_calls = []


async def _fake_window(ws, max_files, max_depth):
    _calls.append((ws, max_files, max_depth))
    return [f"{ws}/f{len(_calls)}.py"]


async def _memo_scenario():
    with mock.patch.object(PE, "_WINDOW_MEMO", {}), \
            mock.patch.object(PE, "select_analysis_window_async", _fake_window):
        a1 = await PE._get_analysis_window("ws", 10, 2)
        a2 = await PE._get_analysis_window("ws", 10, 2)      # memo hit
        _ = await PE._get_analysis_window("ws", 20, 2)       # different key
        for i in range(9):                                   # push past the cap
            _ = await PE._get_analysis_window(f"w{i}", 10, 2)
        memo_len_mid = len(PE._WINDOW_MEMO)
        a4 = await PE._get_analysis_window("ws", 10, 2)      # evicted -> rewalk
    return a1, a2, a4, memo_len_mid


a1, a2, a4, memo_len_mid = asyncio.run(_memo_scenario())
check("analysis window memoizes per key and caps the memo at 8 entries",
      a1 == a2 and len(_calls) == 2 + 9 + 1
      and memo_len_mid <= 8
      and a4 == ["ws/f12.py"],
      f" (calls={len(_calls)}/memo={memo_len_mid}/a4={a4})")

# ── _window_params ─────────────────────────────────────────────────────────
params_default = PE._window_params(type("C", (), {"settings": {}})())
params_custom = PE._window_params(type("C", (), {"settings": {
    "duo_tree_scout_max_files": 50, "duo_tree_scout_max_depth": 7}})())
check("window params: defaults 200/4, settings overrides win",
      params_default == (200, 4) and params_custom == (50, 7),
      f" ({params_default}/{params_custom})")

# ── _rebuild_tree_ctx_from_window ──────────────────────────────────────────
def _fake_tree(ws, window, max_depth):
    body = f"📁 {ws}\n  " + "\n  ".join(sorted(window))
    return body


async def _rebuild_scenario():
    with mock.patch("hive_functions.tree_scout.build_tree_from_paths",
                    _fake_tree):
        rebuilt = await PE._rebuild_tree_ctx_from_window(
            "HEADER\n📁 ws_old\n  stale.py", "ws", ["core/a.py", "b.py"], 3)
        untouched_empty = await PE._rebuild_tree_ctx_from_window(
            "tree", "ws", [], 3)
    return rebuilt, untouched_empty


rebuilt, untouched_empty = asyncio.run(_rebuild_scenario())
check("tree rebuild swaps the window body under the marker, empty window no-op",
      rebuilt.startswith("HEADER\n📁 ws\n  b.py")
      and "stale.py" not in rebuilt and "core/a.py" in rebuilt
      and untouched_empty == "tree",
      f" ({rebuilt!r}/{untouched_empty!r})")


# ── phase sections share their locals through sc ───────────────────────────
class _Slot:
    model, port, is_running = "explorer", 0, False


class _Lsm:
    _slots = [_Slot()]

    async def ensure_loaded(self, model, num_ctx=0):
        return 8123


class _Ctx:
    def __init__(self, fail_at=None):
        self.sent, self.fail_at = [], fail_at

    async def emit(self, data):
        if self.fail_at and self.fail_at in data.get("content", ""):
            raise RuntimeError("emit failed")
        self.sent.append(data)
        return data


def _bridge_sc():
    sc = dict.fromkeys(PE._PE_SHARED)
    sc.update(_lsm2=_Lsm(), _use_parallel=True, _worker_slots=[],
              _workers_were_loaded=False, _xexplore_mdl="explorer",
              _xopts={"num_ctx": 4096}, _xport=0)
    return sc


async def _bridge_scenario():
    ctx, sc = _Ctx(), _bridge_sc()
    async for _ in PE._pe_bridge(ctx, {}, sc):
        pass
    await sc["_xemit_bridge"]({"type": "status", "content": "queued"})
    sc["_xq_gate"]["open"] = False
    await sc["_xemit_bridge"]({"type": "status", "content": "dropped"})
    queued = sc["_xq"].qsize()

    failing, sc_fail = _Ctx(fail_at="falling back"), _bridge_sc()
    raised = False
    try:
        async for _ in PE._pe_bridge(failing, {}, sc_fail):
            pass
    except RuntimeError:
        raised = True
    return sc, queued, raised, sc_fail


sc, queued, raised, sc_fail = asyncio.run(_bridge_scenario())
check("bridge section: no workers falls back to one explorer, gate stops the queue",
      sc["_use_parallel"] is False and sc["_xport"] == 8123 and queued == 1,
      f" ({sc['_use_parallel']}/{sc['_xport']}/{queued})")
check("a section that fails mid-way still writes back what it changed",
      raised and sc_fail["_use_parallel"] is False,
      f" ({raised}/{sc_fail['_use_parallel']})")


# ── sequential timeout keeps finished partitions ───────────────────────────
_parts10 = [{"label": "core", "paths": [f"f{i}.py" for i in range(10)]}]
check("sequential budget grows with files, bad setting falls back to base",
      PE._seq_explore_timeout(_parts10, {}, 300) == 320.0
      and PE._seq_explore_timeout(_parts10, {"duo_pre_explore_timeout_per_file_s": "x"}, 300) == 300.0,
      f" ({PE._seq_explore_timeout(_parts10, {}, 300)})")
_done = [{"label": "core", "importance": 4,
          "contract": {"role": "request routing", "touched_by_task": "yes"}},
         {"label": "docs", "contract": None}]
_kept = PE._timed_out_explore_ctx(_done, 320)
check("timeout keeps finished partitions, nothing finished gives the marker",
      "core" in _kept and "request routing" in _kept and "docs" not in _kept
      and PE._timed_out_explore_ctx([{"label": "docs", "contract": None}], 320)
      == "[Pre-Explore timeout guard after 320s]",
      f" ({_kept[:80]!r})")


async def _save_scenario(folder):
    import context.chat as CC
    with mock.patch.object(CC, "_SESSIONS_DIR", Path(folder)):
        CC._save_chat_context("c1", {"test_history": {"t": {"outcomes": ["fail"]}},
                                     "session": [{"role": "user", "content": "hi"}], "explore_ctx": "old"})
        ctx = _Ctx()
        ctx.chat_id, ctx.user_input, ctx.settings = "c1", "add a button", {}
        ctx.run_id, ctx.clear_step_skip = "r1", lambda _rid: None
        ctx.phase_timer = mock.Mock()
        async for _ in PE._phase_pre_explore_finalize(ctx, {
                "_explore_ctx": "1. read app.py 2. edit app.py", "_pre_explore_msgs": [],
                "_ws_str": str(folder), "_chat_ctx_loaded": {}}):
            pass
        return CC._load_chat_context("c1")


with tempfile.TemporaryDirectory(prefix="hm_preexp_") as _td:
    _side = asyncio.run(_save_scenario(_td))
check("saving what was explored keeps test history and turns of the chat",
      _side.get("explore_ctx", "").startswith("1. read") and "test_history" in _side and "session" in _side,
      f" ({sorted(_side)})")

import explore.cache as EC  # noqa: E402


def _sig(ctx_value):
    with mock.patch.object(EC, "settings", {"exploration_agent": {
            "workers": [{"model": "m", "ctx": ctx_value}]}}):
        return EC._explore_cache_settings_sig()


check("cache signature changes with a worker ctx written as text",
      _sig("8k") != _sig("16k") and "0" not in (_sig("8k"), _sig(8192))
      and _sig(8192) == _sig(8192),
      f" ({_sig('8k')}/{_sig('16k')})")


# ── an explorer only reads ─────────────────────────────────────────────────
async def _busy_explorer(ws):
    """An explorer that writes, edits and runs a command before it reads."""
    from hive_functions.pre_explore import partition as PART
    asked = []
    tries = [("write_file", {"path": "new.py", "content": "x"}), ("edit_file", {"path": "a.py", "edits": "gone"}),
             ("run_bash", {"command": "echo hi > ran.txt"}), ("read_file", {"path": "a.py"})]

    async def _llm(_mdl, _port, msgs, **_kw):
        asked.append([dict(m) for m in msgs])
        if len(asked) == 1:
            return {"content": "", "tool_calls": [{"name": n, "args": a} for n, a in tries]}
        return {"content": '[contract]\nsummary="ok"', "tool_calls": []}

    with mock.patch.object(PART, "_llm", _llm):
        await PART._explore_partition(
            part={"label": "root", "paths": ["a.py"]}, slot={"model": "m:1b", "port": 1}, worker_idx=0, worker_total=1,
            sid="w0", workspace=str(ws), tree_ctx="a.py", msg_cap=8, aborted_fn=lambda: False, emit_fn=None)
    return {m["name"]: m["content"] for m in asked[1] if m.get("role") == "tool"}


with tempfile.TemporaryDirectory(prefix="hm_readonly_") as _td:
    (Path(_td) / "a.py").write_text("SIZE = 1\n", encoding="utf-8")
    _said = asyncio.run(_busy_explorer(Path(_td)))
    _left = {p.name: p.read_text("utf-8") for p in Path(_td).iterdir()}
check("an explorer that tries to write or run something changes nothing and is told so",
      _left == {"a.py": "SIZE = 1\n"} and "SIZE = 1" in _said["read_file"]
      and all("ignored" in _said[n] for n in ("write_file", "edit_file", "run_bash")), f" ({_left}/{_said})")


# ── the coder after an exploration ─────────────────────────────────────────
async def _coder_after(explored):
    """What a run tells its coder on the way through eight ordinary tool calls."""
    import core.duo_runner as DR
    from context.chat_util import _make_messages
    from hive_functions.planner import PlannerResult
    from tests._duo_engine import _build, _post_bodies, _script, scripted_engine
    ctx = _build([])
    ws = Path(ctx.workspace)
    for name in ("app.py", "util.py"):
        (ws / name).write_text("SIZE = 1\n", encoding="utf-8")
    ctx.user_input, ctx.make_messages = "Make SIZE 2 in app.py and util.py", _make_messages
    ctx.duo_config = dataclasses.replace(ctx.duo_config, pre_explore=explored, planner=True, tool_rounds=12)

    async def _explore(**_kw):
        return ("## Codebase Architecture Map\napp.py and util.py hold SIZE. Plan: 1. edit app.py 2. edit util.py", [], [], [])

    async def _plan(**_kw):
        return PlannerResult(subtasks=[], plan_content="1. Edit app.py: SIZE = 2\n2. Edit util.py: SIZE = 2", thinking="")

    calls = [("read_file", {"path": "app.py"}), ("read_file", {"path": "util.py"}), ("run_bash", {"cmd": "python app.py"}),
             ("write_file", {"path": "app.py", "content": "SIZE = 2\n"}), ("run_bash", {"cmd": "python app.py"}),
             ("write_file", {"path": "util.py", "content": "SIZE = 2\n"}), ("run_bash", {"cmd": "python util.py"}),
             ("run_bash", {"cmd": "python -c \"import app, util\""})]
    with scripted_engine():
        first = len(_post_bodies)
        _script[:] = [("", c) for c in calls] + [("", True)] * 6
        with mock.patch.object(PE, "run_pre_explore", _explore), mock.patch.object(DR, "run_planner", _plan):
            async for _ in DR.run_code_duo(ctx):
                pass
        _script.clear()
    last = _post_bodies[-1]["messages"]
    work = last[next(i for i, m in enumerate(last) if m["role"] == "assistant"):]
    return {"requests": len(_post_bodies) - first, "end": ctx.duo_stop_reason, "seen": "hold SIZE" in str(last),
            "extra": [str(m.get("content"))[:120] for m in work if m["role"] in ("user", "system")]}


_plain, _explored = asyncio.run(_coder_after(False)), asyncio.run(_coder_after(True))
check("after an exploration the coder works through ordinary tool calls as undisturbed as without one",
      _explored["seen"] and not _plain["seen"] and _explored["end"] == "completed"
      and (_explored["requests"], _explored["extra"]) == (_plain["requests"], _plain["extra"]), f" ({_plain}/{_explored})")

sys.exit(h.finish("pre_explore_behavior"))
