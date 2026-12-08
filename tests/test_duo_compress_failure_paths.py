# -*- coding: utf-8 -*-
"""Behavior tests for the early-return paths of core/duo_compress_cycle.py.

test_duo_compress_cycle_behavior.py covers the happy path and the two stop paths.
This suite pins what the NON-stopping early returns must and must not do:

  1. failed compression (invalid summary, rule-based fallback cannot shrink either):
     the original messages are restored, one "Compression failed" status is emitted,
     no plan pin is injected, no false "Context compressed" status, counters and
     token calibration stay untouched, the ctx_meter ends with compressing=False.
  2. NO-BLOAT guard (a non-forced compression with no net reduction): the rewrite is
     discarded, the compression count and the tool rounds are restored, no plan pin.
  3. success path: the plan pin is injected exactly once and the pin builder failing
     never breaks the compression.

Offline: no model, no server - the compression call is patched.

Run: python tests/test_duo_compress_failure_paths.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import core.duo_compress_cycle as _CC  # noqa: E402
from core.duo_compress_cycle import _DuoCompressCycleState, _duo_compress_cycle  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


# ── fakes (same shape as test_duo_compress_cycle_behavior.py) ─────────────────────────────
class _FakeLRU:
    def __init__(self) -> None:
        self.reset_calls = 0

    def reset(self) -> None:
        self.reset_calls += 1


class _FakeExecCtrl:
    def __init__(self) -> None:
        self.synced: list[int] = []

    def sync_tool_rounds(self, n: int) -> None:
        self.synced.append(n)


def _make_ctx():
    emitted: list[dict] = []

    async def _emit(ev: dict) -> dict:
        emitted.append(ev)
        return ev

    return SimpleNamespace(
        emit=_emit,
        emitted=emitted,
        user_input="Refactor module A and add tests",
        settings={"duo_pin_static_map": False, "duo_compress_tail_tool_max_chars": 4000},
        duo_config=SimpleNamespace(until_finished=False),
        exec_ctrl=_FakeExecCtrl(),
    )


def _big_msgs() -> list[dict]:
    msgs: list[dict] = [
        {"role": "system", "content": "SYS PROMPT"},
        {"role": "user", "content": "TASK: Refactor module A"},
    ]
    for i in range(8):
        msgs.append({
            "role": "assistant",
            "content": f"reading file {i}",
            "tool_calls": [{"id": f"tc_{i}", "function": {"name": "read_file", "arguments": "{}"}}],
        })
        msgs.append({
            "role": "tool",
            "name": "read_file",
            "tool_call_id": f"tc_{i}",
            "content": f"[C:/ws/file_{i}.py total lines: 100]\n" + ("x = 1\n" * 400),
        })
    return msgs


def _make_state(msgs: list[dict], **overrides) -> _DuoCompressCycleState:
    base = dict(
        _call_sigs=["sig1", "sig2"],
        _coder_est_at_real=[4200],
        _coder_real_prompt_tokens=[4500],
        _comp_llm_cfg="",
        _comp_llm_timeout_s=30,
        _compress_local_only=True,
        _compress_threshold=3000,
        _di=0,
        _done_tasks=["step 1"],
        _dport=8081,
        _dtc=None,
        _dtool_ctx=8192,
        _dtool_sys_eff="SYS PROMPT",
        _explore_ctx="",
        _goal_pin_msg=None,
        _guard_decision=SimpleNamespace(reason="threshold"),
        _guard_tokens=4800.0,
        _last_test_status="PASS",
        _lifetime_tool_rounds=5,
        _max_tool_rounds=25,
        _n_items=2,
        _partial_compression=False,
        _plan_result=None,
        _plan_tracker=None,
        _read_counts={"a.py": 2},
        _seen_explore_paths={"a.py"},
        _subtasks=["step 1", "step 2"],
        _tool_ctx_lru=_FakeLRU(),
        _written_files=["a.py"],
        _ws_str="",
        _MAX_COMPRESSIONS=5,
        _compress_fail_streak=0,
        _ctx_compressions=0,
        _ctx_critical_warned=True,
        _ctx_full_skips=2,
        _ctx_pressure_warned=True,
        _dtool_msgs=list(msgs),
        _est_tokens=5000,
        _explore_only_rounds=2,
        _force_compress_next=True,
        _llm_compress_fails=0,
        _loop_detected=False,
        _no_write_nudged=True,
        _no_write_rounds=3,
        _partial_escalated=False,
        _rule_compress_fails=0,
        _rule_compress_used=False,
        _total_tool_rounds=5,
        carry={"exec_mdl": "qwen3.5:4b"},
    )
    base.update(overrides)
    return _DuoCompressCycleState(**base)


async def _drain(gen) -> list[dict]:
    out: list[dict] = []
    async for ev in gen:
        out.append(ev)
    return out


def _statuses(events: list[dict]) -> list[str]:
    return [str(e.get("content", "")) for e in events if e.get("type") == "status"]


def _count(events: list[dict], needle: str) -> int:
    return sum(1 for s in _statuses(events) if needle in s)


def _meters(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("type") == "ctx_meter"]


_ORIG = [{"role": "system", "content": "SYS"},
         {"role": "user", "content": "x" * 900}]
# the sentinel must sit in the LAST message: that is where the cycle looks for it
_DEGRADED = [
    {"role": "system", "content": "SYS"},
    {"role": "user", "content": "summary of the work"},
    {"role": "assistant",
     "content": "COMPRESSION FAILED - degraded summary that must never reach the model"},
]


async def _fake_bad_compress(**kwargs):
    return (list(_DEGRADED), ["a.py"], {})


# ── 1. failed compression, rule-based fallback cannot shrink either (no stop) ─────────────
_ctx = _make_ctx()
_ps = _make_state(_ORIG, _est_tokens=300)
with mock.patch.object(_CC, "_compress_tool_context", side_effect=_fake_bad_compress), \
     mock.patch.object(_CC, "_compress_rule_based", return_value=(list(_ORIG), [])) as _rule, \
     mock.patch.object(_CC, "_build_plan_pin_msg", return_value="[PLAN PIN]") as _pin:
    _events = asyncio.run(_drain(_duo_compress_cycle(_ctx, _ps)))

check("1a failed compression does not stop the run",
      _ps.stop is False and _ps._loop_detected is False)
check("1b failed compression emits exactly one 'Compression failed' status",
      _count(_events, "Compression failed") == 1, f"{_statuses(_events)}")
check("1c failed compression never claims success", _count(_events, "Context compressed") == 0)
check("1d failed compression emits no stop / no-bloat status",
      _count(_events, "run stopped") == 0 and _count(_events, "no net reduction") == 0)
check("1e original messages are restored (degraded summary discarded)",
      _ps._dtool_msgs == _ORIG and _ps._dtool_msgs is not _ORIG)
check("1f no plan pin is injected after a failed compression", _pin.call_count == 0)
check("1g failure counters: one LLM fail, one rule fail; the fail streak is only touched "
      "once the rule fallback has failed three times",
      _ps._llm_compress_fails == 1 and _ps._rule_compress_fails == 1
      and _ps._compress_fail_streak == 0)
check("1h compression count stays untouched", _ps._ctx_compressions == 0)
check("1i tool rounds are NOT reset on failure (no sync to the executor)",
      _ps._total_tool_rounds == 5 and _ctx.exec_ctrl.synced == [])
check("1j token estimate and real-token calibration stay untouched",
      _ps._est_tokens == 300 and _ps._coder_real_prompt_tokens == [4500]
      and _ps._coder_est_at_real == [4200])
check("1k forced trigger is consumed by the attempt", _ps._force_compress_next is False)
check("1l ctx_meter: starts compressing, ends not compressing",
      _meters(_events)[0].get("compressing") is True
      and _meters(_events)[-1].get("compressing") is False)
check("1m rule-based fallback ran once on the pre-compression messages",
      _rule.call_count == 1 and _rule.call_args.kwargs["messages"] == _ORIG)
check("1n ctx-full skip / warning flags survive the failed attempt",
      _ps._ctx_full_skips == 2 and _ps._ctx_pressure_warned is True)

# ── 2. NO-BLOAT guard: non-forced compression without net reduction ───────────────────────
async def _fake_same_compress(**kwargs):
    return (list(kwargs["messages"]), [], {})


_msgs_b = _big_msgs()
_ctx_b = _make_ctx()
_ps_b = _make_state(_msgs_b, _force_compress_next=False, _compress_fail_streak=0,
                    _total_tool_rounds=4, _ctx_compressions=2, _rule_compress_fails=1)
with mock.patch.object(_CC, "_compress_tool_context", side_effect=_fake_same_compress), \
     mock.patch("context.compression._validate_compression_summary", return_value=True), \
     mock.patch.object(_CC, "_build_plan_pin_msg", return_value="[PLAN PIN]") as _pin_b:
    _events_b = asyncio.run(_drain(_duo_compress_cycle(_ctx_b, _ps_b)))

check("2a no-bloat guard emits exactly one 'no net reduction' status",
      _count(_events_b, "no net reduction") == 1, f"{_statuses(_events_b)}")
check("2b no-bloat guard never claims success", _count(_events_b, "Context compressed") == 0)
check("2c no-bloat guard restores the original messages", _ps_b._dtool_msgs == _msgs_b)
check("2d no-bloat guard injects no plan pin", _pin_b.call_count == 0)
check("2e compression count is rolled back to the pre-compression value",
      _ps_b._ctx_compressions == 2)
check("2f tool rounds are rolled back and re-synced to the executor",
      _ps_b._total_tool_rounds == 4 and _ctx_b.exec_ctrl.synced == [0, 4])
check("2g no-bloat path does not stop the run",
      _ps_b.stop is False and _ps_b._loop_detected is False)
check("2h ctx_meter ends with compressing=False", _meters(_events_b)[-1].get("compressing") is False)
check("2i a valid but useless summary counts as ONE failed compression (streak 1, no stop)",
      _ps_b._compress_fail_streak == 1 and _ps_b._llm_compress_fails == 0
      and _ps_b._rule_compress_fails == 0)

# ── 3. success path: exactly one plan pin, and a failing pin builder is harmless ──────────
_ctx_c = _make_ctx()
_ps_c = _make_state(_big_msgs())
with mock.patch.object(_CC, "_build_plan_pin_msg", return_value="[PLAN PIN] sentinels") as _pin_c:
    _events_c = asyncio.run(_drain(_duo_compress_cycle(_ctx_c, _ps_c)))
_user_texts = [str(m.get("content", "")) for m in _ps_c._dtool_msgs if m.get("role") == "user"]
check("3a success path builds the plan pin exactly once", _pin_c.call_count == 1)
check("3b success path emits exactly one 'Context compressed' status",
      _count(_events_c, "Context compressed") == 1)
check("3c the plan pin text reaches the compressed history",
      any("[PLAN PIN] sentinels" in t for t in _user_texts))
check("3d success path counts the compression once", _ps_c._ctx_compressions == 1)
check("3e success path ends the ctx_meter with compressing=False",
      _meters(_events_c)[-1].get("compressing") is False)
check("3f plan pin is built from the live plan position",
      _pin_c.call_args.args[0] == ["step 1", "step 2"] and _pin_c.call_args.args[1] == 0)

with mock.patch.object(_CC, "_build_plan_pin_msg", side_effect=ValueError("pin exploded")):
    _ps_d = _make_state(_big_msgs())
    _events_d = asyncio.run(_drain(_duo_compress_cycle(_make_ctx(), _ps_d)))
check("3g a failing plan-pin builder never breaks the compression",
      _count(_events_d, "Context compressed") == 1 and _ps_d._ctx_compressions == 1
      and _ps_d.stop is False)

# ── 4. the stop path (3x rule fallback failure) injects no plan pin either ────────────────
with mock.patch.object(_CC, "_compress_tool_context", side_effect=_fake_bad_compress), \
     mock.patch.object(_CC, "_compress_rule_based", return_value=(list(_ORIG), [])), \
     mock.patch.object(_CC, "_build_plan_pin_msg", return_value="[PLAN PIN]") as _pin_e:
    _ps_e = _make_state(_ORIG, _est_tokens=300, _rule_compress_fails=2, _compress_fail_streak=2)
    _events_e = asyncio.run(_drain(_duo_compress_cycle(_make_ctx(), _ps_e)))
check("4a third consecutive failure stops the run",
      _ps_e.stop is True and _ps_e._loop_detected is True)
check("4b stop path: one stop status, no success status, no plan pin",
      _count(_events_e, "run stopped") == 1 and _count(_events_e, "Context compressed") == 0
      and _pin_e.call_count == 0)
check("4c stop path restores the original messages", _ps_e._dtool_msgs == _ORIG)

sys.exit(h.finish("duo_compress_failure_paths"))
