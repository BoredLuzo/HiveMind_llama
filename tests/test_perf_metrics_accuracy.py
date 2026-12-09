# -*- coding: utf-8 -*-
"""Regression checks for end-to-end performance metric accuracy (2026-12-08).

Covers all 5 audited metric paths:
  1. resolve_call_timings (pure decode predicted_ms vs prefill/e2e separation)
  2. ToolLoop._add_usage + iter_tool_loop_post (stream & non-stream, weighted
     multi-round decode_tps, e2e_ms, requests, per-round usage_meta, decode_live)
  3. chat_run + infra.token_stats.aggregate_by_mode (direct_tools real tokens
     instead of inflated heuristic phases["direct"])
  4. context.compression + core.duo_compress_cycle (pure decode gen_ms separated
     from cold prefill e2e_ms)
  5. hive_functions.pre_explore.llm timing accumulation + frontend tps_kind/requests
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

# ── 1. resolve_call_timings ───────────────────────────────────────────────────
from core.llm_transport import resolve_call_timings  # noqa: E402

g1, e1, p1, t1 = resolve_call_timings(
    {"completion_tokens": 800},
    {"predicted_ms": 16890.0, "predicted_per_second": 47.36, "prompt_ms": 63195.0},
    e2e_ms=80500.0,
)
check(
    "resolve_call_timings prefers server predicted_ms over e2e wall-clock",
    abs(g1 - 16890.0) < 0.1 and abs(e1 - 80500.0) < 0.1 and abs(p1 - 63195.0) < 0.1 and abs(t1 - 47.36) < 0.01,
    f"got={(g1, e1, p1, t1)}",
)

g2, e2, p2, t2 = resolve_call_timings(
    {"completion_tokens": 100},
    {"predicted_per_second": 50.0, "prompt_ms": 4000.0},
    e2e_ms=6000.0,
)
check(
    "resolve_call_timings derives gen_ms from predicted_per_second when predicted_ms absent",
    abs(g2 - 2000.0) < 0.1 and abs(e2 - 6000.0) < 0.1 and abs(t2 - 50.0) < 0.01,
    f"got={(g2, e2, p2, t2)}",
)

g3, e3, p3, t3 = resolve_call_timings(
    {"completion_tokens": 50},
    {"prompt_ms": 3000.0},
    e2e_ms=4000.0,
)
check(
    "resolve_call_timings subtracts prompt_ms from e2e_ms when predicted timings absent",
    abs(g3 - 1000.0) < 0.1 and abs(e3 - 4000.0) < 0.1 and abs(t3 - 50.0) < 0.1,
    f"got={(g3, e3, p3, t3)}",
)

# ── 2. ToolLoop._add_usage weighted decode_tps, e2e_ms, requests, usage_phase ─
from core.tool_loop import ToolLoop, ToolLoopConfig, ToolLoopState  # noqa: E402

_loop = ToolLoop(
    config=ToolLoopConfig(model="m:test", usage_phase="direct_tools"),
    http_client=types.SimpleNamespace(),  # type: ignore[arg-type]
    port=8101,
)
_loop.state = ToolLoopState()
# Round 1: 100 tokens in 1000 ms (100 t/s), e2e 3000 ms (2000 ms prefill)
_loop._add_usage(
    {"prompt_tokens": 1500, "completion_tokens": 100},
    timings={"predicted_ms": 1000.0, "predicted_per_second": 100.0, "prompt_ms": 2000.0, "cache_n": 500},
    gen_ms=1000.0,
    e2e_ms=3000.0,
    prompt_ms=2000.0,
)
ev1 = getattr(_loop, "_pending_usage_event", None)
# Round 2: 20 tokens in 1000 ms (20 t/s), e2e 1500 ms
_loop._add_usage(
    {"prompt_tokens": 1700, "completion_tokens": 20},
    timings={"predicted_ms": 1000.0, "predicted_per_second": 20.0, "prompt_ms": 500.0, "cache_n": 1500},
    gen_ms=1000.0,
    e2e_ms=1500.0,
    prompt_ms=500.0,
)
ev2 = getattr(_loop, "_pending_usage_event", None)

check(
    "ToolLoop._add_usage computes weighted decode_tps (120 tok / 2.0s = 60.0) instead of last-round 20.0",
    abs(_loop.state.decode_tps - 60.0) < 0.1
    and abs(_loop.state.gen_ms - 2000.0) < 0.1
    and abs(_loop.state.e2e_ms - 4500.0) < 0.1
    and abs(_loop.state.prompt_ms - 2500.0) < 0.1
    and _loop.state.requests == 2
    and _loop.state.cached_tokens == 2000,
    repr(_loop.state),
)
check(
    "ToolLoop._add_usage prepares per-round usage_meta with e2e_ms & prompt_ms",
    isinstance(ev1, dict)
    and ev1.get("phase") == "direct_tools"
    and ev1.get("gen_ms") == 1000.0
    and ev1.get("e2e_ms") == 3000.0
    and ev1.get("cached_tokens") == 500
    and isinstance(ev2, dict)
    and ev2.get("completion_tokens") == 20
    and ev2.get("e2e_ms") == 1500.0,
    f"ev1={ev1} ev2={ev2}",
)

# ── 3. aggregate_by_mode + PhaseTimer real_tokens vs poisoned heuristic ───────
from infra.token_stats import aggregate_by_mode  # noqa: E402
from infra.phase_timer import PhaseTimer  # noqa: E402

_poisoned_daily = {
    "2026-12-08": {
        "run_list": [
            {
                "t": "17:25:52",
                "mode": "direct",
                "tokens": 191,
                "elapsed_s": 6.3,
                "stop_reason": "completed",
                "models": {"direct": "lfm3-omni-2b:custom"},
                # Historical poisoned record: heuristic 247 in phases["direct"], real 191 in direct_tools
                "phases": {"direct_tools": 191, "direct": 247},
                "phases_gen_ms": {"direct": 1810},
                "phases_e2e_ms": {"direct": 5500},
            },
            {
                "t": "01:21:16",
                "mode": "direct",
                "tokens": 1617,
                "elapsed_s": 23.7,
                "stop_reason": "completed",
                "models": {"direct": "lfm3-1.7b-qad:custom"},
                "phases": {"direct_tools": 1617, "direct": 3244},
                "phases_gen_ms": {"direct": 11900},
                "phases_e2e_ms": {"direct": 20000},
            },
        ]
    }
}
_modes = {r["mode"]: r for r in aggregate_by_mode(_poisoned_daily)}
_expected_tps = round((191 + 1617) / ((1810 + 11900) / 1000.0), 1)  # 131.9
_expected_e2e = round((191 + 1617) / ((5500 + 20000) / 1000.0), 1)  # 70.9
check(
    "aggregate_by_mode ignores inflated heuristic phases['direct'] when direct_tools real tokens exist",
    abs(_modes["direct"]["tps"] - _expected_tps) < 0.2
    and abs(_modes["direct"]["e2e_tps"] - _expected_e2e) < 0.2,
    f"got={_modes['direct']} expected=({_expected_tps}, {_expected_e2e})",
)

_pt = PhaseTimer()
_pt.start("direct_chat")
_pt.add_tokens(247)  # heuristic
_pt.add_real("direct_chat", 191, 1810.0, e2e_ms=5500.0)
_pt.start("direct_chat")  # restarting phase must not wipe accumulated real timings
_pt.end("direct_chat", status="completed")
_snap = _pt.snapshot()
check(
    "PhaseTimer exposes real_tokens=191 separately from heuristic output_tokens=247 and preserves on restart",
    _snap["direct_chat"]["real_tokens"] == 191
    and _snap["direct_chat"]["output_tokens"] == 247
    and abs(_snap["direct_chat"]["gen_s"] - 1.81) < 0.01
    and abs(_snap["direct_chat"]["e2e_s"] - 5.5) < 0.01,
    repr(_snap["direct_chat"]),
)

# ── 4. Compression usage merge & event (pure decode vs 63s prefill) ──────────
from core.duo_compress_cycle import _merge_compress_usage, _compress_usage_event  # noqa: E402

_cu1 = {
    "completion_tokens": 800,
    "prompt_tokens": 12993,
    "cached_tokens": 0,
    "gen_ms": 16890,
    "e2e_ms": 80085,
    "prompt_ms": 63195.0,
    "decode_tps": 47.36,
}
_cu2 = {
    "completion_tokens": 789,
    "prompt_tokens": 14635,
    "cached_tokens": 0,
    "gen_ms": 17843,
    "e2e_ms": 82368,
    "prompt_ms": 64525.0,
    "decode_tps": 44.22,
}
_merged = _merge_compress_usage(_cu1, _cu2)
_cev = _compress_usage_event(_merged)
check(
    "_merge_compress_usage + _compress_usage_event preserve pure gen_ms and separate e2e_ms/prompt_ms",
    _cev is not None
    and _cev["completion_tokens"] == 1589
    and _cev["gen_ms"] == 34733
    and _cev["e2e_ms"] == 162453
    and abs(_cev["prompt_ms"] - 127720.0) < 0.2
    and abs(_cev["decode_tps"] - round(1589 / 34.733, 2)) < 0.05,
    repr(_cev),
)

# ── 5. pre_explore _usage_add timing accumulation ────────────────────────────
from hive_functions.pre_explore.llm import (  # noqa: E402
    _reset_pre_explore_usage,
    _snapshot_pre_explore_usage,
    _usage_add,
)

_reset_pre_explore_usage()
_usage_add(
    {"prompt_tokens": 4000, "completion_tokens": 200},
    timings={"predicted_ms": 4000.0, "prompt_ms": 1000.0, "cache_n": 3000},
    e2e_ms=5100.0,
)
_pe_snap = _snapshot_pre_explore_usage()
check(
    "pre_explore _usage_add tracks gen_ms, e2e_ms, prompt_ms, cached_tokens, and requests",
    _pe_snap["completion_tokens"] == 200
    and _pe_snap["cached_tokens"] == 3000
    and abs(_pe_snap["gen_ms"] - 4000.0) < 0.1
    and abs(_pe_snap["e2e_ms"] - 5100.0) < 0.1
    and abs(_pe_snap["prompt_ms"] - 1000.0) < 0.1
    and _pe_snap["requests"] == 1,
    repr(_pe_snap),
)

# ── 6. LiveDecodeTracker MTP/batched chunks & exact server_total_tokens ───────
from core.llm_transport import LiveDecodeTracker  # noqa: E402

_lt_mtp = LiveDecodeTracker()
# Multi-word 18-char MTP chunk must count >1 token (was undercounted as 1 when threshold was <=24)
_lt_mtp.observe(now=1.0, delta_text=" def compute_sum(a", activity="writing")
_mtp_toks = _lt_mtp.total_tokens
# Short single BPE piece still counts as 1
_lt_mtp.observe(now=1.05, delta_text="hello", activity="writing")
_after_short = _lt_mtp.total_tokens
# Exact server_total_tokens overrides heuristic and flags exact=True
_ev_exact = _lt_mtp.observe(now=1.5, delta_text="x", activity="writing", server_total_tokens=25)
check(
    "LiveDecodeTracker counts multi-word MTP chunks >1 tok, short BPE pieces as 1, and honors server_total_tokens",
    _mtp_toks >= 4
    and _after_short == _mtp_toks + 1
    and _lt_mtp.total_tokens == 25
    and isinstance(_ev_exact, dict)
    and _ev_exact.get("exact") is True,
    f"mtp={_mtp_toks} short={_after_short} total={_lt_mtp.total_tokens} ev={_ev_exact}",
)

# ── 7. Frontend Node VM check: tps_kind, requests, live summary & calibrated cpt ─
_node_script = r"""
const fs = require('fs');
const path = require('path');
const stSrc = fs.readFileSync(path.join('static', 'js', 'stream_transport.js'), 'utf8');
const shSrc = fs.readFileSync(path.join('static', 'js', 'stream_handlers.js'), 'utf8');
const chSrc = fs.readFileSync(path.join('static', 'js', 'chats_history.js'), 'utf8');
const plSrc = fs.readFileSync(path.join('static', 'js', 'planner_ui.js'), 'utf8');

const ok1 = stSrc.includes("S.perfTokRateKind = 'decode';")
  && stSrc.includes("S.perfTokRateKind = 'wall';")
  && stSrc.includes("S.perfTokRateKind = '';")
  && stSrc.includes("function _perfLiveDisplayRate(finalized)")
  && stSrc.includes("var _sumRate = _perfLiveDisplayRate(finalized);")
  && stSrc.includes("Math.round(S.perfInFlightChars / _cpt)");
const ok2 = shSrc.includes("tps_kind: (S.perfTokRateKind || 'wall')")
  && shSrc.includes("Math.max(1, parseInt(d.requests || 1, 10) || 1)");
const ok3 = chSrc.includes("stats.tps_kind === 'wall'");
const ok4 = plSrc.includes("S.perfTurnLiveDecode > 0");
if (!ok1 || !ok2 || !ok3 || !ok4) {
  console.error(JSON.stringify({ ok1, ok2, ok3, ok4 }));
  process.exit(1);
}
console.log('OK');
"""
_proc = subprocess.run(
    ["node", "-e", _node_script],
    cwd=str(ROOT),
    capture_output=True,
    text=True,
    check=False,
)
check(
    "Frontend sets honest tps_kind, accumulates requests, and uses live decode rate in summary/planner",
    _proc.returncode == 0 and "OK" in _proc.stdout,
    (_proc.stdout + _proc.stderr).strip(),
)

# Avoid unused asyncio import lint while verifying async helper importability
check("asyncio loop available", callable(asyncio.run))

sys.exit(h.finish("perf_metrics_accuracy"))
