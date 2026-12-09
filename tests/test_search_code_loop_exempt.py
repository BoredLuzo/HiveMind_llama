"""Behavioral test: search_code is exempt from the identical/periodic loop stop.

Live finding (2026-12-08, qwen3.6 audit run): the coder searched a codebase for
suspicious API usage, repeated a few identical search_code calls, and the
tool executor aborted the whole run as "loop_detected" after 16 rounds with 0
writes. search_code is read-only: an identical repeat cannot damage anything
and legitimately happens after a context rewrite or while narrowing a hunt.
It must not abort the run; every other tool keeps the hard loop detection.

Run: python tests/test_search_code_loop_exempt.py
Exit 0 = all pass, Exit 1 = failures.
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import core.tool_executor as TE  # noqa: E402
from core.agentic_duo_state import DuoRoundState  # noqa: E402
from core.tool_exec_helpers import ToolRoundState  # noqa: E402

from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check

_HANDLERS: dict = {}


async def _fake_run_inline(name, args, workspace_lock=None, tool_mode=None, include_websearch=False):
    _res = _HANDLERS.get(name)
    if _res is None:
        return ""
    if callable(_res):
        return _res(name, args)
    return _res


TE._run_inline_tool = _fake_run_inline
try:
    import core.tool_exec_helpers as _helpers
    _helpers._run_inline_tool = _fake_run_inline
except ImportError:
    pass


class _LRU:
    default_ttl = 600

    def __init__(self):
        self.registered = []

    def decay(self, path):
        pass

    def register(self, idx, **kw):
        self.registered.append((idx, kw))


class _Hooks:
    def __init__(self):
        self.events = []

    async def emit(self, ev):
        self.events.append(ev)

    def is_aborted(self, chat_id):
        return False

    async def on_tool_result(self, name, args, result):
        return None

    async def remember_insight(self, *a, **k):
        pass

    async def evict_model(self, model):
        pass


def _fresh_state():
    return ToolRoundState(
        tool_ctx_lru=_LRU(),
        duo_deadline_at=time.monotonic() + 60,
        verify_mutation_serial=0, verify_last_ok_serial=0,
        last_run_bash_failure=None, changed_since_failure=set(),
        last_learned_insight_sig="", last_too_large_path=[None],
        attempts_per_file={}, tool_error_retries={}, call_sigs=[],
        recent_focus_paths=[], file_changes={}, duo_seen_web_queries=set(),
        cached_coder_port=[None], task_complete_blocked_count=None,
        total_tool_errors=None, allow_send_file=False,
    )


def run_round(tool_calls, trs=None, msgs=None):
    trs = trs if trs is not None else _fresh_state()
    msgs = msgs if msgs is not None else []
    hooks = _Hooks()
    res = asyncio.run(TE.execute_tool_round(
        tool_calls=tool_calls, dtool_msgs=msgs,
        round_state=DuoRoundState(), hooks=hooks, trs=trs,
        tool_mode="tool_agent", duo_ws=False,
        workspace_lock=str(Path.cwd()), exec_model="m:9b",
        auto_test_before_complete=False, exec_has_thinking=True,
        tool_think_auto_mode="on_fail", run_id_global="eval",
        chat_id="eval_chat", subtask_index=0, _MAX_FOCUS_PATHS=5,
    ))
    return res, hooks, msgs, trs


def tc(name, args=None):
    return {"function": {"name": name, "arguments": args or {}}, "id": name}


_HANDLERS["search_code"] = "[search_code: needle]\napp.py:1:needle"
_HANDLERS["list_dir"] = "app.py\nreadme.md"

# 1. Three identical search_code calls in ONE round: no loop stop, no sigs.
_res, _hooks, _msgs, _trs = run_round([
    tc("search_code", {"pattern": "needle"}),
    tc("search_code", {"pattern": "needle"}),
    tc("search_code", {"pattern": "needle"}),
])
check("3x identical search_code does not abort", _res.loop_detected is False)
check("search_code calls stay out of call_sigs", _trs.call_sigs == [])
check("all search_code calls executed",
      sum(1 for m in _msgs if m.get("role") == "tool") == 3)

# 2. Identical search_code calls across THREE rounds share one state: still no stop.
_trs = _fresh_state()
_msgs = []
_loop = False
for _ in range(3):
    _res, _hooks, _msgs, _trs = run_round(
        [tc("search_code", {"pattern": "needle"})], trs=_trs, msgs=_msgs)
    _loop = _loop or _res.loop_detected
check("3 rounds of the same search_code do not abort", _loop is False)

# 3. Non-search tools keep the hard loop stop once the recovery hints are spent.
_trs = _fresh_state()
_trs.loop_recoveries[0] = 99
_res, _hooks, _msgs, _trs = run_round([
    tc("list_dir", {"path": "."}),
    tc("list_dir", {"path": "."}),
    tc("list_dir", {"path": "."}),
], trs=_trs)
check("3x identical list_dir still aborts", _res.loop_detected is True)

if __name__ == "__main__":
    sys.exit(h.finish("search_code_loop_exempt"))
