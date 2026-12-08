# -*- coding: utf-8 -*-
"""Regression tests for Deep Audit fixes (routers, Qwen4 preserve_thinking/cache,
slot VRAM reset, model registry, update_check URL validation, gateway pinned guard)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests._harness import Harness

h = Harness()
check = h.check

# 1. routers/git.py & routers/openai_compat.py workspace handling
_git_src = (ROOT / "routers" / "git.py").read_text(encoding="utf-8")
check("routers/git.py expands ~ in _git_body_ws and git_init_ep",
      _git_src.count(".expanduser()") >= 2)
check("routers/git.py git_init_ep checks _ws_reject_reason before git init",
      "_ws_reject_reason" in _git_src)

_oai_src = (ROOT / "routers" / "openai_compat.py").read_text(encoding="utf-8")
check("routers/openai_compat.py uses get_placeholder_workspace and expanduser",
      "get_placeholder_workspace" in _oai_src and ".expanduser()" in _oai_src)

# 2. Qwen4 preserve_thinking reasoning_content & side-call cache_prompt=False
_atl_src = (ROOT / "core" / "agentic_tool_loop.py").read_text(encoding="utf-8")
check("agentic_tool_loop attaches reasoning_content when preserve_thinking is active",
      'preserve_thinking' in _atl_src and 'reasoning_content' in _atl_src)
check("agentic_tool_loop resets _dr_stream_partial per attempt",
      "for _post_attempt in range(self.cfg.max_post_attempts):\n            _dr_stream_partial = False" in _atl_src)

_lt_src = (ROOT / "core" / "llm_transport.py").read_text(encoding="utf-8")
check("llm_transport attaches reasoning_content when preserve_thinking is active",
      'preserve_thinking' in _lt_src and 'msg["reasoning_content"]' in _lt_src)

_pl_src = (ROOT / "hive_functions" / "planner.py").read_text(encoding="utf-8")
check("planner.py sets cache_prompt=False on planner and in-loop planner payloads",
      'payload["cache_prompt"] = False' in _pl_src and '_plan_payload["cache_prompt"] = False' in _pl_src)

_sl_src = (ROOT / "core" / "subagent_lite.py").read_text(encoding="utf-8")
check("subagent_lite sets cache_prompt=False and repeat_penalty=1.0",
      '"cache_prompt": False' in _sl_src and '"repeat_penalty": 1.0' in _sl_src)

_fa_src = (ROOT / "core" / "fix_agent.py").read_text(encoding="utf-8")
check("fix_agent sets cache_prompt=False and repeat_penalty=1.0",
      '"cache_prompt": False' in _fa_src and '"repeat_penalty": 1.0' in _fa_src)

_dr_src = (ROOT / "core" / "duo_runner.py").read_text(encoding="utf-8")
check("duo_runner _build_critic_payload sets cache_prompt=False",
      'payload["cache_prompt"] = False' in _dr_src)

_cmp_src = (ROOT / "context" / "compression.py").read_text(encoding="utf-8")
check("compression _compress_chat_session passes think=False, no_cache=True and strips think blocks",
      '_ps_kw["think"] = False' in _cmp_src
      and '_ps_kw["no_cache"] = True' in _cmp_src
      and "_RE_THINK_BLOCK.sub" in _cmp_src)

# 3. ModelSlot._reported_vram_mib init & reset
from backend.llama_slots import ModelSlot
_slot = ModelSlot(0)
check("ModelSlot.__init__ initializes _reported_vram_mib to 0.0",
      getattr(_slot, "_reported_vram_mib", None) == 0.0)
_slot._reported_vram_mib = 12345.0
_slot.kill()
check("ModelSlot.kill() resets _reported_vram_mib to 0.0",
      _slot._reported_vram_mib == 0.0)

# 4. model_configs: gemma-4:e4b-it & qwen4:35b-a3b-mtp / instruct lookup
_g4_cfg = json.loads((ROOT / "model_configs" / "models" / "gemma-4_e4b-it.json").read_text(encoding="utf-8"))
check("gemma-4_e4b-it.json has exact model key gemma-4:e4b-it",
      _g4_cfg.get("model") == "gemma-4:e4b-it")

from model_configs.models_registry import _normalize_qwen4_alias
check("qwen4:35b-a3b-mtp normalizes to qwen4:35b-a3b",
      _normalize_qwen4_alias("qwen4:35b-a3b-mtp", "qwen4") == ("qwen4:35b-a3b", "qwen4"))
check("qwen4:35b-a3b-instruct normalizes to qwen4:35b-a3b",
      _normalize_qwen4_alias("qwen4:35b-a3b-instruct", "qwen4") == ("qwen4:35b-a3b", "qwen4"))

# 5. tools/update_check.py _asset_url_ok hostname & userinfo validation
from tools.update_check import _asset_url_ok
check("_asset_url_ok accepts valid github.com https URL",
      _asset_url_ok("https://github.com/BoredLuzo/HiveMind/releases/download/v1.7.3/app.zip"))
check("_asset_url_ok accepts objects.githubusercontent.com",
      _asset_url_ok("https://objects.githubusercontent.com/github-production-release-asset/123"))
check("_asset_url_ok rejects userinfo spoof https://github.com@evil.com/a.zip",
      not _asset_url_ok("https://github.com@evil.com/a.zip"))
check("_asset_url_ok rejects http:// scheme",
      not _asset_url_ok("http://github.com/a.zip"))
check("_asset_url_ok rejects suffix spoof evilgithub.com",
      not _asset_url_ok("https://evilgithub.com/a.zip"))

# 6. hivemind_gateway pinned mapping guard
_bc_src = (ROOT / "hivemind_gateway" / "bridge_commands.py").read_text(encoding="utf-8")
check("bridge_commands skips overwriting tg_chat when mapping is pinned",
      'if not mapping.get("followed") and not mapping.get("pinned"):' in _bc_src)

# 7. Quickstart mode normalization
_idx_html = (ROOT / "index.html").read_text(encoding="utf-8")
check("index.html quickstart mode uses simple instead of chat",
      '<option value="simple">Direct Chat</option>' in _idx_html)

# 8. Clean Decode vs End-to-End metrics across transport, PhaseTimer, and token_stats
from core.llm_transport import parse_usage as _parse_usage
_pu = _parse_usage(
    {"prompt_tokens": 500, "completion_tokens": 100},
    gen_ms=2000,
    decode_tps=50.0,
    e2e_ms=3500,
    prompt_ms=1500.0,
)
check("parse_usage preserves pure-decode gen_ms alongside e2e_ms and prompt_ms",
      isinstance(_pu, dict)
      and _pu.get("gen_ms") == 2000
      and _pu.get("decode_tps") == 50.0
      and _pu.get("e2e_ms") == 3500
      and _pu.get("prompt_ms") == 1500.0)

from infra.phase_timer import PhaseTimer as _PT
_pt = _PT()
_pt.start("coder_loop")
_pt.add_real("coder_loop", 200, 4000.0, e2e_ms=6500.0, prompt_ms=2500.0)
_pt.end("coder_loop", status="completed")
_pt_snap = _pt.snapshot()
check("PhaseTimer separates gen_s (decode), e2e_s (incl. prefill), and prompt_s",
      _pt_snap["coder_loop"]["gen_s"] == 4.0
      and _pt_snap["coder_loop"]["e2e_s"] == 6.5
      and _pt_snap["coder_loop"]["prompt_s"] == 2.5
      and _pt_snap["total"]["gen_s"] == 4.0
      and _pt_snap["total"]["e2e_s"] == 6.5)

import infra.token_stats as _ts
_ts_daily = {
    "2026-12-07": {"run_list": [
        {
            "t": "22:00:00", "tokens": 500, "elapsed_s": 60.0, "stop_reason": "completed",
            "mode": "code_duo", "models": {"coder": "qwen4:35b-a3b"},
            "phases": {"coder": 500}, "phases_ms": {"coder": 50000},
            "phases_gen_ms": {"coder": 10000}, "phases_e2e_ms": {"coder": 16000},
        },
        {
            "t": "22:05:00", "tokens": 200, "elapsed_s": 12.0, "stop_reason": "completed",
            "mode": "direct", "models": {"direct": "qwen4:35b-a3b"},
            "phases": {"direct": 200}, "phases_ms": {"direct": 12000},
            "phases_gen_ms": {"direct": 4000}, "phases_e2e_ms": {"direct": 5000},
        },
    ]}
}
_by_m = {(r["role"], r["model"]): r for r in _ts.aggregate_by_model(_ts_daily)}
check("aggregate_by_model uses pure-decode phases_gen_ms (50.0 tok/s) and reports e2e_tps for coder & direct",
      _by_m[("coder", "qwen4:35b-a3b")]["tps"] == 50.0
      and _by_m[("coder", "qwen4:35b-a3b")]["speed_source"] == "decode"
      and abs(_by_m[("coder", "qwen4:35b-a3b")]["e2e_tps"] - 31.2) < 0.2
      and _by_m[("direct", "qwen4:35b-a3b")]["tps"] == 50.0
      and _by_m[("direct", "qwen4:35b-a3b")]["speed_source"] == "decode")

check("agentic_tool_loop prefers predicted_ms / first-token for pure-decode gen_ms",
      "_dr_pred_ms" in _atl_src and "_t_first_tok_mono" in _atl_src and "e2e_ms=_e2e_ms" in _atl_src)

# 9. Long-term stats isolation (aggregate_by_mode + speeds preference + telemetry backfill)
_mixed_daily = {
    "2026-12-06": {"run_list": [
        {
            "t": "18:00:00", "tokens": 1000, "elapsed_s": 120.0, "stop_reason": "completed",
            "mode": "code_duo", "models": {"coder": "legacy-model"},
            "phases": {"coder": 1000}, "phases_ms": {"coder": 100000},  # 10 tok/s wall clock
        },
    ]},
    "2026-12-07": {"run_list": [
        {
            "t": "22:00:00", "tokens": 500, "elapsed_s": 40.0, "stop_reason": "completed",
            "mode": "code_duo", "models": {"coder": "new-model"},
            "phases": {"coder": 500}, "phases_ms": {"coder": 40000},
            "phases_gen_ms": {"coder": 10000}, "phases_e2e_ms": {"coder": 15000},  # 50 tok/s pure decode
        },
    ]},
}
_by_mode = {r["mode"]: r for r in _ts.aggregate_by_mode(_mixed_daily)}
check("aggregate_by_mode isolates pure-decode runs from legacy wall-clock runs",
      _by_mode["code_duo"]["tps"] == 50.0 and _by_mode["code_duo"].get("speed_source") == "decode")

_by_m_log = {(r["role"], r["model"]): r for r in _ts.aggregate_by_model(
    _mixed_daily, speeds={"legacy-model": {"tps": 44.5, "samples": 80}}
)}
check("aggregate_by_model prefers measured speeds over legacy wall-clock phases_ms",
      _by_m_log[("coder", "legacy-model")]["tps"] == 44.5
      and _by_m_log[("coder", "legacy-model")]["speed_source"] == "log"
      and _by_m_log[("coder", "new-model")]["tps"] == 50.0
      and _by_m_log[("coder", "new-model")]["speed_source"] == "decode")

import tempfile as _tf
import deploy.backfill_speeds as _bfs
with _tf.TemporaryDirectory(prefix="hm_bf_") as _btd:
    _broot = Path(_btd)
    _tel = _broot / "logs" / "telemetry"
    _tel.mkdir(parents=True)
    (_tel / "20261207-qwen4.jsonl").write_text(
        json.dumps({
            "ts": "2026-12-07 21:10:00", "phase": "coder", "model": "qwen4-35b-a3b:custom",
            "completion_tokens": 500, "decode_tps": 50.0, "gen_ms": 14000, "prompt_ms": 4000,
        }) + "\n",
        encoding="utf-8",
    )
    _st_file = _broot / "token_stats.json"
    _st_file.write_text(json.dumps({
        "daily": {"2026-12-07": {"run_list": [{
            "t": "21:15:00", "tokens": 500, "elapsed_s": 600.0, "stop_reason": "completed",
            "mode": "code_duo", "models": {"coder": "qwen4-35b-a3b:custom"},
            "phases": {"coder": 500}, "phases_ms": {"coder": 590000},
        }]}}
    }), encoding="utf-8")
    _bf_n = _bfs.backfill_runs_from_telemetry(_broot / "logs", _st_file)
    _bf_doc = json.loads(_st_file.read_text(encoding="utf-8"))
    _bf_run = _bf_doc["daily"]["2026-12-07"]["run_list"][0]
check("backfill_speeds backfills exact phases_gen_ms and phases_e2e_ms from telemetry JSONL",
      _bf_n == 1
      and _bf_run.get("phases_gen_ms", {}).get("coder") == 10000
      and _bf_run.get("phases_e2e_ms", {}).get("coder") == 14000)

sys.exit(h.finish("deep_audit_fixes"))
