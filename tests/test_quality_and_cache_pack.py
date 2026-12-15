# -*- coding: utf-8 -*-
"""Behavior tests for Q2 (router false positives), Q1 (pre-explore protocol &
sampling), P1 (single-slot compression KV-cache protection), R3 (Direct ToolLoop
calls telemetry), and Q4 (scroll.js ResizeObserver)."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


# ── 1. Q2: Router rule false positives ───────────────────────────────────────
import routing.decider as RD  # noqa: E402

for prompt in (
    "Write a poem about a video game",
    "Why does client/server fail?",
    "Change my mind about Python",
    "Explain input/output buffering in OS kernels",
    "Schreib mir ein kurzes Gedicht über ein Computerspiel",
):
    dec = RD.rule_decision(prompt)
    check(f"Q2 direct: {prompt[:42]}", dec.route == "direct", repr(dec))

for prompt in (
    "Fix the bug in src/app.py",
    "Schreibe ein Snake-Spiel in HTML",
    "Change the port in core/config.py",
    "Refactor ./utils/parser to handle empty input",
):
    dec = RD.rule_decision(prompt)
    check(f"Q2 agentic: {prompt[:42]}", dec.route == "agentic", repr(dec))

check("Q2 has_path rejects conceptual slash pairs",
      RD.extract_features("client/server and input/output")["has_path"] is False)
check("Q2 has_path accepts real paths",
      RD.extract_features("edit src/app.py")["has_path"] is True
      and RD.extract_features("look at ./foo/bar")["has_path"] is True
      and RD.extract_features("check a/b/c")["has_path"] is True)


# ── 2. Q1: Pre-Explore protocol, pair integrity & sampling ───────────────────
import inspect  # noqa: E402
import hive_functions.pre_explore.llm as PE_LLM  # noqa: E402
import hive_functions.pre_explore.partition as PE_PART  # noqa: E402
from core.duo.preflight import _build_touched_context  # noqa: E402

sig = inspect.signature(PE_LLM._llm)
check("Q1 _llm default presence_penalty is 0.0",
      sig.parameters["presence_penalty"].default == 0.0,
      repr(sig.parameters["presence_penalty"].default))

# _compress_msgs never leaves an orphan leading role="tool" message
_comp_in = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "start"},
    {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "function": {"name": "read_file", "arguments": '{"path":"a.py"}'}}]},
    {"role": "tool", "tool_call_id": "c1", "name": "read_file", "content": "[read_file: a.py]\nprint(1)"},
    {"role": "assistant", "content": None, "tool_calls": [{"id": "c2", "function": {"name": "read_file", "arguments": '{"path":"b.py"}'}}]},
    {"role": "tool", "tool_call_id": "c2", "name": "read_file", "content": "[read_file: b.py]\nprint(2)"},
]
_comp_out = PE_LLM._compress_msgs(_comp_in, keep_system=True, keep_tail=1)
_non_sys_out = [m for m in _comp_out if m.get("role") != "system"]
check("Q1 _compress_msgs drops orphaned leading role=tool and preserves read_paths",
      all(m.get("role") != "tool" for m in _non_sys_out[:1])
      and any("a.py" in str(m.get("content") or "") and "b.py" in str(m.get("content") or "") for m in _non_sys_out),
      repr(_comp_out))

# End-to-end _explore_partition emits paired role="tool", uses resolved presence_penalty,
# and feeds _build_touched_context cleanly.
with tempfile.TemporaryDirectory(prefix="hm_pe_q1_") as _td:
    _ws = Path(_td)
    (_ws / "app.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
    _seen_calls: list[dict] = []

    async def _fake_pe_llm(model, port, messages, **kwargs):
        _seen_calls.append({"messages": [dict(m) for m in messages], "presence_penalty": kwargs.get("presence_penalty")})
        if len(_seen_calls) == 1:
            return {"content": "", "tool_calls": [{"id": "tc_read_1", "name": "read_file", "args": {"path": "app.py"}}]}
        return {"content": "", "tool_calls": [{
            "id": "tc_wc_1",
            "name": "write_contract",
            "args": {"contract": json.dumps({
                "partition": "core", "role": "app", "exports": ["hello"],
                "files_read": ["app.py"], "touched_by_task": True, "complexity_score": 0.2,
            })},
        }]}

    async def _pe_emit(_ev):
        return None

    with mock.patch.object(PE_PART, "_llm", side_effect=_fake_pe_llm):
        _pe_res = asyncio.run(PE_PART._explore_partition(
            part={"label": "core", "paths": ["app.py"]},
            slot={"model": "unprofiled-test-model:2b", "port": 8199, "num_ctx": 8192},
            workspace=str(_ws),
            tree_ctx="app.py",
            task="check hello",
            worker_idx=0,
            worker_total=1,
            sid="s1",
            msg_cap=0,
            aborted_fn=lambda: False,
            emit_fn=_pe_emit,
            max_tool_rounds=4,
        ))
    _msgs_r2 = _seen_calls[1]["messages"] if len(_seen_calls) >= 2 else []
    _tool_msgs = [m for m in _msgs_r2 if m.get("role") == "tool"]
    check("Q1 _explore_partition sends paired role=tool with tool_call_id and name",
          len(_tool_msgs) == 1
          and _tool_msgs[0].get("tool_call_id") == "tc_read_1"
          and _tool_msgs[0].get("name") == "read_file",
          repr(_tool_msgs))
    check("Q1 _explore_partition does not default presence_penalty to 1.5 for unprofiled model",
          _seen_calls and float(_seen_calls[0]["presence_penalty"]) <= 0.2,
          repr(_seen_calls[0]["presence_penalty"] if _seen_calls else None))
    _touched = _build_touched_context(_pe_res.get("messages") or [], {"app.py"})
    check("Q1 _build_touched_context extracts file contents from role=tool pre-explore messages",
          "def hello():" in _touched, repr(_touched[:200]))

_part_src = (ROOT / "hive_functions" / "pre_explore" / "partition.py").read_text(encoding="utf-8")
check("Q1 partition nudges no longer contain conflicting <function=write_contract> XML prompt",
      "<function=write_contract><parameter=contract>" not in _part_src)


# ── 3. P1: Single-slot compression KV-cache protection ───────────────────────
import core.duo_compress_cycle as DCC  # noqa: E402
import backend.llama_server_manager as LSM  # noqa: E402

check("P1 _slot_parallelism reads _n_parallel / n_parallel / None",
      DCC._slot_parallelism(None) is None
      and DCC._slot_parallelism(SimpleNamespace(_n_parallel=1)) == 1
      and DCC._slot_parallelism(SimpleNamespace(_n_parallel=2)) == 2)


class _FakeLRU:
    def reset(self):
        pass


class _FakeExecCtrl:
    def sync_tool_rounds(self, n):
        pass


def _run_compress_probe(*, slot_np: int | None, duo_mode: str = "auto", light_fits: bool = False):
    captured: list[dict] = []

    async def _fake_emit(ev):
        return ev

    async def _fake_compress(**kwargs):
        captured.append(dict(kwargs))
        return ([{"role": "system", "content": "SYS"}, {"role": "user", "content": "SUMMARY OK"}], set(), {})

    ctx = SimpleNamespace(
        emit=_fake_emit,
        user_input="task",
        settings={"duo_pin_static_map": False, "duo_compress_mode": duo_mode},
        duo_config=SimpleNamespace(until_finished=False),
        exec_ctrl=_FakeExecCtrl(),
    )
    ps = DCC._DuoCompressCycleState(
        _call_sigs=[], _coder_est_at_real=[1000], _coder_real_prompt_tokens=[1000],
        _comp_llm_cfg=("light:2b" if light_fits else ""),
        _comp_llm_timeout_s=30, _compress_local_only=False, _compress_threshold=3000,
        _di=0, _done_tasks=[], _dport=8101, _dtc=None, _dtool_ctx=8192,
        _dtool_sys_eff="SYS", _explore_ctx="", _goal_pin_msg=None,
        _guard_decision=SimpleNamespace(reason="threshold"), _guard_tokens=4000.0,
        _last_test_status="", _lifetime_tool_rounds=3, _max_tool_rounds=20,
        _n_items=1, _partial_compression=False, _plan_result=None, _plan_tracker=None,
        _seen_explore_paths=set(), _subtasks=[], _tool_ctx_lru=_FakeLRU(),
        _written_files=[], _ws_str="", _MAX_COMPRESSIONS=5, _compress_fail_streak=0,
        _ctx_compressions=0, _ctx_critical_warned=False, _ctx_full_skips=0,
        _ctx_pressure_warned=False,
        _dtool_msgs=[{"role": "system", "content": "SYS"}, {"role": "user", "content": "x" * 16000}],
        _est_tokens=4000, _explore_only_rounds=0, _force_compress_next=False,
        _llm_compress_fails=0, _loop_detected=False, _partial_escalated=False,
        _rule_compress_fails=0, _rule_compress_used=False, _total_tool_rounds=3,
        carry={"exec_mdl": "coder:9b"},
    )
    fake_slot = SimpleNamespace(_n_parallel=slot_np, slot_id="s0") if slot_np is not None else None
    fake_mgr = SimpleNamespace(
        get_slot_by_port=lambda p: fake_slot,
        can_fit=lambda *a, **kw: SimpleNamespace(ok=light_fits, needed_mib=1000, free_mib=4000),
        ensure_loaded=mock.AsyncMock(return_value=8102),
    )

    async def _go():
        with mock.patch.object(LSM, "manager", fake_mgr), \
             mock.patch.object(DCC, "_compress_tool_context", side_effect=_fake_compress):
            async for _ in DCC._duo_compress_cycle(ctx, ps):
                pass

    asyncio.run(_go())
    return captured[0] if captured else {}


_c1 = _run_compress_probe(slot_np=1, duo_mode="auto", light_fits=False)
_c2 = _run_compress_probe(slot_np=2, duo_mode="auto", light_fits=False)
_c3 = _run_compress_probe(slot_np=1, duo_mode="full", light_fits=False)
_c4 = _run_compress_probe(slot_np=1, duo_mode="auto", light_fits=True)
check("P1 single-slot coder (auto) switches to local_only to preserve KV cache",
      _c1.get("local_only") is True and _c1.get("port") == 8101, repr(_c1))
check("P1 multi-slot coder (n_parallel=2) keeps LLM compression enabled",
      _c2.get("local_only") is False, repr(_c2))
check("P1 explicit duo_compress_mode=full keeps LLM compression enabled",
      _c3.get("local_only") is False, repr(_c3))
check("P1 separate light compressor on another port keeps LLM compression enabled",
      _c4.get("local_only") is False and _c4.get("port") == 8102, repr(_c4))


# ── 4. R3: Direct ToolLoop calls telemetry ───────────────────────────────────
import core.telemetry as TEL  # noqa: E402
from core.tool_loop import ToolLoop, ToolLoopConfig  # noqa: E402

_tel_rows: list[dict] = []


async def _fake_exec(name: str, args: dict) -> str:
    if name == "read_file":
        return "SECRET_FILE_BODY_SHOULD_NOT_BE_IN_TELEMETRY"
    return "[TOOL_ERROR:FAIL] boom"


_tl_cfg = ToolLoopConfig(
    stream=False, max_rounds=3, model="direct-test:4b",
    tools=[
        {"type": "function", "function": {"name": "read_file"}},
        {"type": "function", "function": {"name": "run_bash"}},
    ],
    tool_mode="direct", usage_phase="direct",
)
_tl = ToolLoop(config=_tl_cfg, http_client=None, port=8101, custom_executor=_fake_exec)
_post_n = {"n": 0}


async def _fake_post(_payload):
    _post_n["n"] += 1
    if _post_n["n"] == 1:
        tcs = [
            {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"foo.py"}'}},
            {"id": "c2", "type": "function", "function": {"name": "run_bash", "arguments": '{"command":"pytest -q"}'}},
        ]
        return {"role": "assistant", "content": "", "tool_calls": tcs}, "", tcs, []
    return {"role": "assistant", "content": "Done."}, "Done.", [], []


async def _run_tl():
    with mock.patch.object(_tl, "_post_with_retry", side_effect=_fake_post), \
         mock.patch.object(TEL, "append_round", side_effect=_tel_rows.append):
        async for _ in _tl.run([{"role": "user", "content": "check foo"}]):
            pass


asyncio.run(_run_tl())
check("R3 Direct ToolLoop emits structured calls telemetry without file contents",
      len(_tel_rows) == 1
      and _tel_rows[0].get("phase") == "direct_tools"
      and len(_tel_rows[0].get("calls") or []) == 2
      and _tel_rows[0]["calls"][0].get("tool") == "read_file"
      and _tel_rows[0]["calls"][0].get("path") == "foo.py"
      and _tel_rows[0]["calls"][0].get("ok") is True
      and _tel_rows[0]["calls"][1].get("tool") == "run_bash"
      and _tel_rows[0]["calls"][1].get("ok") is False
      and "SECRET_FILE_BODY" not in json.dumps(_tel_rows[0]),
      repr(_tel_rows))


# ── 5. Q4: scroll.js ResizeObserver ──────────────────────────────────────────
_nc = subprocess.run(["node", "--check", str(ROOT / "static/js/scroll.js")],
                     capture_output=True, text=True, timeout=15)
check("Q4 node --check static/js/scroll.js", _nc.returncode == 0, _nc.stderr.strip())

_ro_node = r"""
const fs = require('fs');
const vm = require('vm');
let roCb = null;
const btn = { style: {}, classList: { toggle() {} } };
const chat = {
  scrollHeight: 1200, scrollTop: 100, clientHeight: 400,
  parentElement: { getBoundingClientRect: () => ({ bottom: 900 }) },
  getBoundingClientRect: () => ({ bottom: 720 }),
  addEventListener() {},
};
const ctx = {
  console,
  document: {
    readyState: 'complete',
    addEventListener() {},
    getElementById: (id) => id === 'chat' ? chat : (id === 'chat-jump-btm' ? btn : null),
  },
  window: {},
  ResizeObserver: class { constructor(cb) { roCb = cb; } observe() {} },
  requestAnimationFrame: (fn) => fn(),
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync('static/js/scroll.js', 'utf8'), ctx);
ctx._chatFollow = false;
roCb();
console.log(JSON.stringify({ bottom: btn.style.bottom }));
"""
_ro_res = subprocess.run(["node", "-e", _ro_node], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
check("Q4 ResizeObserver updates #chat-jump-btm bottom while scrolled up",
      _ro_res.returncode == 0 and json.loads(_ro_res.stdout.strip()).get("bottom") == "192px",
      _ro_res.stdout + _ro_res.stderr)

_sticky_node = r"""
const fs = require('fs');
const vm = require('vm');
let roCb = null;
const handlers = {};
const btn = { style: {}, classList: { toggle() {} } };
const chat = {
  scrollHeight: 1200, scrollTop: 800, clientHeight: 400,
  parentElement: { getBoundingClientRect: () => ({ bottom: 900 }) },
  getBoundingClientRect: () => ({ bottom: 720 }),
  addEventListener(ev, fn) { (handlers[ev] = handlers[ev] || []).push(fn); },
};
const ctx = {
  console, Date,
  document: {
    readyState: 'complete',
    addEventListener() {},
    getElementById: (id) => id === 'chat' ? chat : (id === 'chat-jump-btm' ? btn : null),
  },
  window: {},
  ResizeObserver: class { constructor(cb) { roCb = cb; } observe() {} },
  requestAnimationFrame: (fn) => fn(),
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync('static/js/scroll.js', 'utf8'), ctx);
// 1. Content grows by +300px while following and a scroll event fires without user moving up -> must stay pinned
chat.scrollHeight = 1500;
handlers.scroll.forEach(fn => fn());
const stayedFollowing = ctx._chatFollow === true && chat.scrollTop === 1500;
// 2. ResizeObserver while following re-pins to bottom
chat.scrollHeight = 1700;
chat.clientHeight = 320;
roCb();
const resizeRepinned = ctx._chatFollow === true && chat.scrollTop === 1700;
// 3. Real user scroll up detaches follow
chat.scrollTop = 100;
handlers.scroll.forEach(fn => fn());
const userDetached = ctx._chatFollow === false;
console.log(JSON.stringify({ stayedFollowing, resizeRepinned, userDetached }));
"""
_st_res = subprocess.run(["node", "-e", _sticky_node], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
_st_out = json.loads(_st_res.stdout.strip()) if _st_res.returncode == 0 and _st_res.stdout.strip() else {}
check("Q4b scroll.js stays pinned on content growth/resize and detaches on user scroll up",
      _st_res.returncode == 0 and _st_out == {"stayedFollowing": True, "resizeRepinned": True, "userDetached": True},
      _st_res.stdout + _st_res.stderr)

sys.exit(h.finish("quality_and_cache_pack"))
