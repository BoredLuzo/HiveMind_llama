# -*- coding: utf-8 -*-
"""Behavioral regression tests for DeepSeek v1.8.1 Audit — Paket B:
Agent-Card Budgets v2 migration, Direct-Temp 0.4 fix, F-04, F-05, F-16, F-19, F-20, F-21, F-30.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check

# ── 1. Budget v2 migration & poisoned agents_user_sampling_choice scrub ──────
import settings as S  # noqa: E402


def _load(saved: dict) -> dict:
    orig = (S.SETTINGS_FILE, S._load_cache_key, S._load_cache_data, S._last_sync_stat)
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "settings.json"
        sf.write_text(json.dumps(saved), encoding="utf-8")
        try:
            S.SETTINGS_FILE = sf
            S._load_cache_key = S._load_cache_data = S._last_sync_stat = None
            return S._load_settings_from_disk()
        finally:
            S.SETTINGS_FILE, S._load_cache_key, S._load_cache_data, S._last_sync_stat = orig


clobbered = _load({
    "_agent_budgets_raised": True,
    "agents": {
        "direct": {"max_tokens": 600, "temperature": 0.4},
        "synthesizer": {"max_tokens": 900},
        "refiner": {"max_tokens": 400},
        "analyst": {"max_tokens": 1100},
        "critic": {"max_tokens": 600},
        "duo_critic": {"max_tokens": 600},
        "duo_coder": {"max_tokens": 8000, "temperature": None},
    },
    "agents_user_sampling_choice": {"duo_coder": ["temperature"], "direct": ["temperature"]},
})
check("v2 migration raises burned v1 clobbered budgets",
      clobbered["agents"]["direct"]["max_tokens"] == 4096
      and clobbered["agents"]["synthesizer"]["max_tokens"] == 4096
      and clobbered["agents"]["refiner"]["max_tokens"] == 4096
      and clobbered["agents"]["analyst"]["max_tokens"] == 4096
      and clobbered["agents"]["critic"]["max_tokens"] == 2048
      and clobbered["agents"]["duo_critic"]["max_tokens"] == 2048,
      repr(clobbered["agents"]))
check("poisoned agents_user_sampling_choice scrubbed when temperature is None",
      "duo_coder" not in clobbered.get("agents_user_sampling_choice", {})
      and "temperature" in clobbered.get("agents_user_sampling_choice", {}).get("direct", []),
      repr(clobbered.get("agents_user_sampling_choice")))


# ── 2. Direct-Temp 0.4 bug fix ───────────────────────────────────────────────
from core import model_sampling as MS  # noqa: E402

_ag04 = SimpleNamespace(temperature=0.4, thinking=False, thinking_budget=0)
_t_res, _, _, _ = MS.resolve_agent_sampling(
    "qwen4:35b-a3b", agent=_ag04, temperature_override=None, use_agent_temperature=False
)
check("Direct-Temp: use_agent_temperature=False lets model profile win over agent.temperature=0.4",
      abs(_t_res - 0.4) > 1e-6, f"got {_t_res}")


# ── 3. F-04: resolve_effort_max_tokens clamps when free_ctx <= base ──────────
_clamped = MS.resolve_effort_max_tokens(
    4096, "medium", thinking=True, ctx_tokens=4096, input_tokens=2800, reserve_tokens=512
)
check("F-04: resolve_effort_max_tokens does not exceed free_ctx (4096 - 2800 - 512 = 784)",
      256 <= _clamped <= 784, f"got {_clamped}")


# ── 4. F-05: Memory / Forget / List-Memory shortcuts do not hijack normal tasks ──
from hive_functions.pipeline import Pipeline  # noqa: E402

pipe = Pipeline()
check("F-05a: 'delete unused imports from app.py' is NOT a forget request",
      not pipe._is_forget_request("delete unused imports from app.py"))
check("F-05b: 'remove unused imports' is NOT a forget request",
      not pipe._is_forget_request("remove unused imports"))
check("F-05c: 'delete my name' IS a forget request",
      pipe._is_forget_request("delete my name"))
check("F-05d: 'Remember to run the tests before pushing' is NOT a memory request",
      not pipe._is_memory_request("Remember to run the tests before pushing"))
check("F-05e: 'What do you know about Python asyncio?' is NOT a list-memory request",
      not pipe._is_list_memory_request("What do you know about Python asyncio?"))
check("F-05f: 'What do you know about me?' IS a list-memory request",
      pipe._is_list_memory_request("What do you know about me?"))


# ── 5. F-19: _build_touched_context maps multi-read tool results by tool_call_id ──
from core.duo.preflight import _build_touched_context  # noqa: E402

_msgs_f19 = [
    {
        "role": "assistant",
        "tool_calls": [
            {"id": "c1", "function": {"name": "read_file", "arguments": '{"path": "src/other.py"}'}},
            {"id": "c2", "function": {"name": "read_file", "arguments": '{"path": "src/app.py"}'}},
        ],
    },
    {"role": "tool", "name": "read_file", "tool_call_id": "c1", "content": "OTHER_FILE_CONTENT"},
    {"role": "tool", "name": "read_file", "tool_call_id": "c2", "content": "APP_FILE_CONTENT"},
]
_ctx_f19 = _build_touched_context(_msgs_f19, {"src/app.py"})
check("F-19: multi-read assigns APP_FILE_CONTENT to src/app.py, not OTHER_FILE_CONTENT",
      "APP_FILE_CONTENT" in _ctx_f19 and "OTHER_FILE_CONTENT" not in _ctx_f19, repr(_ctx_f19))


# ── 6. F-20: _DirectToolsResult carries stop_reason ──────────────────────────
from core.direct_runner import _DirectToolsResult  # noqa: E402

_dtr = _DirectToolsResult()
_dtr.stop_reason = "max_tool_rounds"
check("F-20: _DirectToolsResult has stop_reason slot", _dtr.stop_reason == "max_tool_rounds")


# ── 7. F-21: pick_turns does not silently drop anchor reply ──────────────────
from context.history_window import pick_turns  # noqa: E402

_long_q = "word " * 800
_pick = pick_turns([
    {"role": "user", "content": _long_q},
    {"role": "assistant", "content": "important anchor reply"},
], budget_tokens=900, anchor=True)
check("F-21: omitted anchor reply lands in dropped (not lost)",
      len(_pick.anchor) == 1 and len(_pick.dropped) == 1
      and _pick.dropped[0]["content"] == "important anchor reply",
      repr((len(_pick.anchor), len(_pick.recent), _pick.dropped)))


# ── 8. F-30: Direct Turn-1 and Turn-2 share [USER] prefix on messages[1] ─────
import context.chat_util as CU  # noqa: E402

_fp = SimpleNamespace(memory=SimpleNamespace(as_context_string=lambda: "", get_session_messages=lambda: []))
_m1 = CU._make_messages(_fp, "SYS", "Hello world", [], False, False)
_m2 = CU._make_messages(
    _fp, "SYS", "Follow up", [], True, False,
    cached_sess_msgs=[{"role": "user", "content": "Hello world"}, {"role": "assistant", "content": "Hi!"}],
)
check("F-30: Turn 1 and Turn 2 share [USER]\\nHello world prefix on messages[1]",
      _m1[1]["content"].startswith(_m2[1]["content"]) and _m2[1]["content"] == "[USER]\nHello world",
      repr((_m1[1]["content"][:40], _m2[1]["content"])))

sys.exit(h.finish("audit_v181_paket_b"))
