# -*- coding: utf-8 -*-
"""Behavior test: background polling must never trip the loop abort.

Live finding (2026-11-30): two runs ended with
"loop_detected gesetzt (tool=get_background_output)" after three
identical polls of a still-running handle. Polling is the tool's normal
usage, so it is now excluded from call_sigs and only produces doubling
spacing hints (5, 10, 20, ...). Real identical-call loops still abort.
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import core.tool_executor as TE  # noqa: E402
from core.tool_exec_helpers import (  # noqa: E402
    ToolRoundState, BG_POLL_TOOLS, BG_POLL_HINT_START,
    track_background_poll, should_hint_background_poll,
)
from core.agentic_duo_state import DuoRoundState  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


# ── Mocks (the executor's inline-tool seam) ──────────────────────────────
_HANDLERS: dict = {}


async def _fake_run_inline(name, args, workspace_lock=None, tool_mode=None,
                           include_websearch=False):
    _h = _HANDLERS.get(name)
    if _h is None:
        return ""
    return _h(name, args) if callable(_h) else _h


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


def run_round(tool_calls, *, poll_state, call_sigs=None, loop_recoveries=None):
    hooks = _Hooks()
    msgs: list = []
    trs = ToolRoundState(
        tool_ctx_lru=_LRU(),
        duo_deadline_at=time.monotonic() + 60,
        call_sigs=call_sigs if call_sigs is not None else [],
        poll_state=poll_state,
        task_complete_blocked_count=[0],
        total_tool_errors=[0],
        loop_recoveries=loop_recoveries or [0],
        allow_send_file=False,
    )
    res = asyncio.run(TE.execute_tool_round(
        tool_calls=tool_calls, dtool_msgs=msgs, round_state=DuoRoundState(),
        hooks=hooks, trs=trs, tool_mode="tool_agent", duo_ws=False,
        workspace_lock=str(Path.cwd()), exec_model="m:9b",
        auto_test_before_complete=False, exec_has_thinking=True,
        tool_think_auto_mode="on_fail", run_id_global="eval",
        chat_id="eval_chat", subtask_index=0, _MAX_FOCUS_PATHS=5,
    ))
    return res, hooks, msgs


def tc(name, args=None):
    return {"function": {"name": name, "arguments": args or {}}, "id": name}


# ── 1. pure helpers ──────────────────────────────────────────────────────
_st: dict = {}
check("get_background_output is the poll tool", BG_POLL_TOOLS == {"get_background_output"})
check("first poll starts the streak", track_background_poll(_st, "get_background_output", "s1") == 1)
check("same poll increments", track_background_poll(_st, "get_background_output", "s1") == 2)
check("different handle resets the streak",
      track_background_poll(_st, "get_background_output", "s2") == 1)
check("non-poll tool resets the streak",
      track_background_poll(_st, "read_file", "r1") == 0
      and _st["n"] == 0 and _st["sig"] == "")

_st2: dict = {}
check("hint thresholds double (5, 10, 20)",
      [should_hint_background_poll(_st2, n) for n in
       (BG_POLL_HINT_START - 1, BG_POLL_HINT_START, 9, 10, 19, 20)]
      == [False, True, False, True, False, True])

# ── 2. three identical polls must not abort the run ──────────────────────
_HANDLERS["get_background_output"] = "[background 9fdadec5cbb9 running]\n(no output yet)"
_HANDLERS["list_dir"] = "x.py"
_poll_state: dict = {}
_sigs: list = []
_aborted = False
_hint_seen = False
for _i in range(5):
    _res, _hooks, _msgs = run_round(
        [tc("get_background_output", {"handle": "9fdadec5cbb9"})],
        poll_state=_poll_state, call_sigs=_sigs)
    if _res.loop_detected:
        _aborted = True
    _hint_seen = _hint_seen or any(
        "[BACKGROUND STILL RUNNING]" in str(m.get("content") or "")
        for m in _msgs)
check("5 identical polls do not set loop_detected", _aborted is False)
check("polls never enter call_sigs", _sigs == [])
check("poll streak counts across rounds", _poll_state.get("n") == 5)
check("spacing hint fires at the 5th poll", _hint_seen is True)
check("no loop-abort marker in the poll history",
      all("[loop-detection: aborted]" not in str(m.get("content") or "")
          for m in _msgs))

# ── 3. a non-poll call resets the streak ────────────────────────────────
_res, _hooks, _msgs = run_round(
    [tc("read_file", {"path": "x.py"})], poll_state=_poll_state, call_sigs=_sigs)
check("non-poll tool resets the poll streak", _poll_state.get("n") == 0)

# ── 4. regression: real identical-call loops still abort ────────────────
# search_code is deliberately excluded from call_sigs (read-only repeat,
# 2026-12-09), so use list_dir as the non-poll control tool here.
_sigs_loop: list = []
_loop_state: dict = {}
_aborted_real = False
for _i in range(3):
    _res, _hooks, _msgs = run_round(
        [tc("list_dir", {"path": "."})],
        poll_state=_loop_state, call_sigs=_sigs_loop,
        loop_recoveries=[99])  # recovery hints already used up
    _aborted_real = _aborted_real or _res.loop_detected
check("3x identical non-poll tool still aborts (loop protection intact)",
      _aborted_real is True)
check("abort marker present for the real loop",
      any("[loop-detection: aborted]" in str(m.get("content") or "")
          for m in _msgs))

sys.exit(h.finish("bg_poll_loop"))
