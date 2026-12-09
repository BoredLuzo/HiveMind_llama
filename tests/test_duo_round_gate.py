# -*- coding: utf-8 -*-
"""Behavior test: the round-gate policies extracted from run_code_duo
(F13 maintainability sprint, 2026-11-08).

core/duo_round_gate.py holds three verbatim moves; the runner keeps loop
control and syncs the results back. This suite pins their behavior with a
minimal fake ChunkState (no model runs):

  1. grace-round gate: proceed / one-shot nudge (continue) / expired stop
     (break, budget exhausted),
  2. max-rounds gate: below-budget no-op / first exhaustion arms the grace
     round (budget +1 + exact nudge + status) / second exhaustion ends the
     chunk (break, budget exhausted) / the optional
     unverified-files warning,
  3. auto-test gate: clean verdict, flaky rerun, re-awaken fix round and
     the max-retries note - with the EXACT status wordings of the two
     call sites (agentic "remain" vs critic-approved "persist") and the
     exact run_auto_test / handle_auto_test_result arguments
     (chat_id only where the old call sites passed it).

Source pins: the runner keeps loop control (the loop guard and the break)
and the caller-specific bookkeeping (mark_chunk_done / _di advance /
chunk_checkpoint).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import core.duo_round_gate as _G  # noqa: E402
from core.duo_round_gate import (  # noqa: E402
    _grace_round_gate, _max_rounds_gate, _run_auto_test_gate,
    _tool_budget_gate,
)
from hive_functions.chunking import ChunkAction  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


# ── 1. grace-round gate ──────────────────────────────────────────────────
_g = _grace_round_gate(grace_round_active=False, dr_tcs=[{"function": {"name": "edit_file"}}],
                       grace_round_used=False)
check("grace inactive: falls through to the exec round",
      _g.action == "proceed" and not _g.events
      and _g.grace_round_used is False and not _g.chunk_budget_exhausted
      and not _g.loop_detected)

_g = _grace_round_gate(grace_round_active=True,
                       dr_tcs=[{"function": {"name": "task_complete"}}],
                       grace_round_used=False)
check("task_complete-only round proceeds to the exec round",
      _g.action == "proceed" and not _g.events and _g.grace_round_used is False)

_g = _grace_round_gate(grace_round_active=True,
                       dr_tcs=[{"function": {"name": "edit_file"}},
                               {"function": {"name": "task_complete"}}],
                       grace_round_used=False)
check("first bundled round gets the one-shot nudge (continue)",
      _g.action == "continue" and _g.grace_round_used is True
      and not _g.chunk_budget_exhausted and not _g.loop_detected
      and len(_g.events) == 1)
check("nudge names the rejected tools and the message shape",
      _g.events[0]["role"] == "user"
      and _g.events[0]["content"].startswith("[GRACE ROUND] Call ONLY task_complete")
      and "bundled 1 other tool(s) (edit_file)" in _g.events[0]["content"])

_g = _grace_round_gate(grace_round_active=True,
                       dr_tcs=[{"function": {"name": "run_bash"}}],
                       grace_round_used=True)
check("expired grace round stops with budget exhaustion",
      _g.action == "break" and _g.chunk_budget_exhausted is True
      and _g.loop_detected is True and _g.grace_round_used is True
      and len(_g.events) == 1
      and _g.events[0]["content"].startswith("[GRACE ROUND EXPIRED]"))


# ── 2. max-rounds gate ───────────────────────────────────────────────────
_fc = {"a.py": 1, "b.py": 2}

# below budget: no-op (nothing emitted, nothing stamped, inputs echoed)
_g = _max_rounds_gate(total_tool_rounds=9, max_tool_rounds=10,
                      grace_round_active=False,
                      verify_mutation_serial=5, verify_last_ok_serial=2,
                      file_changes=_fc)
check("max rounds: below budget is a no-op",
      _g.action == "proceed" and _g.grace_round_active is False
      and _g.max_tool_rounds == 10 and _g.chunk_budget_exhausted is False
      and not _g.events and not _g.messages)

# first exhaustion: arms the grace round
_g = _max_rounds_gate(total_tool_rounds=10, max_tool_rounds=10,
                      grace_round_active=False,
                      verify_mutation_serial=3, verify_last_ok_serial=3,
                      file_changes=_fc)
check("max rounds: first exhaustion arms the grace round (+1 budget)",
      _g.action == "proceed" and _g.grace_round_active is True
      and _g.max_tool_rounds == 11 and _g.chunk_budget_exhausted is False
      and len(_g.messages) == 1 and len(_g.events) == 1)
check("max rounds: exact [GRACE ROUND] wrap-up nudge message",
      _g.messages[0]["role"] == "user"
      and _g.messages[0]["content"] == (
          "[GRACE ROUND] You have 1 final round. "
          "Call task_complete now with what was completed, "
          "any blockers, and build_status. No other tool calls."))
check("max rounds: exact grace status (renders the pre-arming budget)",
      _g.events[0] == {"type": "status",
          "content": "\u23f8 Tool budget exhausted (10/10 rounds) "
                     "\u2014 granting one grace round to wrap up."})

# second exhaustion: chunk containment stop
_g = _max_rounds_gate(total_tool_rounds=11, max_tool_rounds=11,
                      grace_round_active=True,
                      verify_mutation_serial=3, verify_last_ok_serial=3,
                      file_changes=_fc)
check("max rounds: second exhaustion ends the chunk (break)",
      _g.action == "break" and _g.chunk_budget_exhausted is True
      and _g.grace_round_active is True and _g.max_tool_rounds == 11
      and not _g.messages and len(_g.events) == 1)
check("max rounds: exact expired status (budget minus the grace slot)",
      _g.events[0]["content"] ==
      "\u23f9 Tool budget exhausted (11/10 rounds incl. grace) "
      "\u2014 ending this chunk.")

# unverified-files warning: prepended when the mutation serial is ahead
_fc12 = {f"f{i}.py": i for i in range(12)}
_g = _max_rounds_gate(total_tool_rounds=10, max_tool_rounds=10,
                      grace_round_active=False,
                      verify_mutation_serial=5, verify_last_ok_serial=2,
                      file_changes=_fc12)
check("max rounds: unverified-files status first, exact wording",
      len(_g.events) == 2
      and _g.events[0]["content"] ==
      "\u26a0\ufe0f Budget exhausted with 12 unverified file(s): "
      "f0.py, f1.py, f10.py, f11.py, f2.py, f3.py, f4.py, f5.py, f6.py, "
      "f7.py and 2 more \u2014 changes may be broken."
      and _g.events[1]["content"].startswith("\u23f8 Tool budget exhausted"))
_g = _max_rounds_gate(total_tool_rounds=10, max_tool_rounds=10,
                      grace_round_active=False,
                      verify_mutation_serial=5, verify_last_ok_serial=2,
                      file_changes={})
check("max rounds: no unverified status with matching serials or no changes",
      len(_g.events) == 1
      and _g.events[0]["content"].startswith("\u23f8 Tool budget exhausted"))


# ── 3. auto-test gate ────────────────────────────────────────────────────
class _FakeTestResult:
    language = "python"
    failure_count = 3


class _FakeCS:
    """Minimal ChunkState double: records the exact kwargs it is called with."""

    def __init__(self, is_clean, action=None, rerun=False):
        self._is_clean = is_clean
        self._action = action
        self.rerun_without_fix = rerun
        self.test_retries = 1
        self.max_test_retries = 2
        self.run_kwargs = None
        self.handle_kwargs = None

    async def run_auto_test(self, **kw):
        self.run_kwargs = kw
        return _FakeTestResult(), self._is_clean

    def handle_auto_test_result(self, **kw):
        self.handle_kwargs = kw
        return self._action


class _FakeEmit:
    pass  # identity marker: the helper must pass emit_fn through untouched


_emit = _FakeEmit()


def _run(cs, **over):
    kw = dict(workspace="/ws", di=3, n_items=5, subtask="task b",
              emit_fn=_emit, chat_id="chat-9")
    kw.update(over)
    return asyncio.run(_run_auto_test_gate(cs, **kw))


# clean verdict (both call sites share this wording)
_cs = _FakeCS(is_clean=True)
_r = _run(_cs)
check("clean: no failure policy runs, action None",
      _r.is_clean is True and _r.action is None
      and _cs.handle_kwargs is None and len(_r.events) == 1)
check("clean: exact status wording",
      _r.events[0]["content"] == "\u2705 Tests passed (python)")
check("clean: run_auto_test called without chat_id (agentic site)",
      _cs.run_kwargs == {"workspace": "/ws", "di": 3, "n_items": 5,
                         "emit_fn": _emit, "test_timeout": 90})

_cs = _FakeCS(is_clean=True)
_run(_cs, include_chat_id=True)
check("clean: run_auto_test receives chat_id on the critic site",
      _cs.run_kwargs.get("chat_id") == "chat-9"
      and _cs.run_kwargs.get("test_timeout") == 90)

# flaky rerun without LLM
_cs = _FakeCS(is_clean=False, action=ChunkAction.CONTINUE, rerun=True)
_r = _run(_cs)
check("flaky: rerun_without_fix is reset exactly in the flaky branch",
      _cs.rerun_without_fix is False
      and _r.action == ChunkAction.CONTINUE and len(_r.events) == 1)
check("flaky: exact status wording (1/2 retries)",
      _r.events[0]["content"]
      == "🔁 Flaky test detected — re-running without LLM (1/2)")

# re-awaken fix round (rerun_without_fix stays untouched)
_cs = _FakeCS(is_clean=False, action=ChunkAction.CONTINUE, rerun=False)
_r = _run(_cs)
check("fix round: rerun_without_fix is NOT reset",
      _cs.rerun_without_fix is False
      and _r.action == ChunkAction.CONTINUE)
check("fix round: exact status wording",
      _r.events[0]["content"]
      == "\U0001f501 Chunk 4: 3 test failures — fix round (1/2)")
check("fix round: handle_auto_test_result gets the full kwargs",
      _cs.handle_kwargs == {"test_result": _cs.handle_kwargs["test_result"],
                            "subtask": "task b", "di": 3, "n_items": 5,
                            "emit_fn": _emit, "chat_id": "chat-9"})

# max retries reached — the two call-site wordings differ by one word
_cs = _FakeCS(is_clean=False, action=ChunkAction.INCREMENT, rerun=True)
_r = _run(_cs)
check("max retries (agentic): rerun_without_fix reset, 'remain' wording",
      _cs.rerun_without_fix is False
      and _r.action == ChunkAction.INCREMENT
      and _r.events[0]["content"]
      == "\u26a0\ufe0f Chunk 4: test failures remain after 3 attempts — note and continue")

_cs = _FakeCS(is_clean=False, action=ChunkAction.BREAK)
_r = _run(_cs, fail_final_verb="persist")
check("max retries (critic site): 'persist' wording",
      _r.events[0]["content"]
      == "\u26a0\ufe0f Chunk 4: test failures persist after 3 attempts — note and continue")

# ── 4. tool-budget gate ──────────────────────────────────────────────────


def _tb(**over):
    kw = dict(max_tokens_round=2000, min_viable_budget=4096,
              ctx_full_skips=0, est_now=9000, dtool_ctx=10000,
              guard_tokens=5000, can_compress=False, total_tool_rounds=3,
              dr=5, last_force_compress_round=None)
    kw.update(over)
    return _tool_budget_gate(**kw)


_t = _tb(max_tokens_round=5000, ctx_full_skips=2)
check("budget above the floor resets the skip streak",
      _t.action == "proceed" and _t.ctx_full_skips == 0
      and _t.max_tokens_round == 5000 and not _t.events)

_t = _tb(max_tokens_round=300)
check("budget below the floor keeps the 512-token fallback",
      _t.action == "proceed" and _t.ctx_full_skips == 1
      and _t.max_tokens_round == 512)

_t = _tb(ctx_full_skips=3)
check("fourth unusable round stops the run",
      _t.action == "break" and _t.loop_detected is True
      and _t.ctx_full_skips == 4
      and len(_t.events) == 1)

_orig_afc = _G._allow_force_compress
try:
    _G._allow_force_compress = lambda *_a, **_k: True
    _t = _tb(can_compress=True)
    check("allowed force compression continues with a status",
          _t.action == "continue" and _t.force_compress_next is True
          and _t.last_force_compress_round == 5 and len(_t.events) == 1)

    _G._allow_force_compress = lambda *_a, **_k: False
    _t = _tb(can_compress=True, ctx_full_skips=1)
    check("storm guard throttles the force compression",
          _t.action == "continue" and _t.force_compress_next is False
          and _t.last_force_compress_round is None and not _t.events)
finally:
    _G._allow_force_compress = _orig_afc

sys.exit(h.finish("duo_round_gate"))
