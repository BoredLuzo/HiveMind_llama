# -*- coding: utf-8 -*-
"""Regression suite for Qwen4-35B-A3B support (xhigh wire-map, shipped defaults)
and compression cleanup/polish (duo_compress_auto_floor removal, 5%-ctx tail
scaling, assistant tool_calls in summarizer, safe reasoning_effort disable).

Run: python tests/test_qwen4_and_compression_polish.py
Exit 0 = all pass, Exit 1 = failures.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check

# ── 1. Qwen4 template reasoning inspection & xhigh wire-mapping ──────────────
import backend.gguf_meta as GM  # noqa: E402
import core.model_sampling as MS  # noqa: E402
from core.duo_helpers import _apply_thinking_fields  # noqa: E402

_QWEN4_TPL = """
{%- set enable_thinking = enable_thinking | default(none) -%}
{%- set reasoning_effort = reasoning_effort | default(none) -%}
{%- if reasoning_effort is not none and reasoning_effort not in ('xhigh', 'high', 'low', 'off') -%}
    {{- raise_exception('Unexpected reasoning effort ' ~ reasoning_effort ~ '.') -}}
{%- endif -%}
{%- if enable_thinking is none -%}
    {%- set effort = reasoning_effort if reasoning_effort is not none else 'high' -%}
{%- elif enable_thinking -%}
    {%- set effort = reasoning_effort if reasoning_effort is not none else 'high' -%}
{%- else -%}
    {%- set effort = 'off' -%}
{%- endif -%}
"""

_q4_info = GM.inspect_template_reasoning(_QWEN4_TPL, has_thinking=True)
check(
    "Qwen4 Jinja template inspection detects levels=[none,low,high,max], wire_map max->xhigh, default=high",
    _q4_info.get("mode") == "effort"
    and _q4_info.get("levels") == ["none", "low", "high", "max"]
    and _q4_info.get("wire_map") == {"max": "xhigh"}
    and _q4_info.get("template_default") == "high"
    and _q4_info.get("accepts_none_effort") is False
    and _q4_info.get("supports_enable_thinking") is True,
    repr(_q4_info),
)

with mock.patch.object(GM, "get_effective_reasoning_info", return_value=dict(_q4_info)):
    _c_max = MS.clamp_reasoning_effort_for_model("qwen4:35b-a3b-ud", "max")
    _c_xhi = MS.clamp_reasoning_effort_for_model("qwen4:35b-a3b-ud", "xhigh")
    _c_hi = MS.clamp_reasoning_effort_for_model("qwen4:35b-a3b-ud", "high")
    _c_med = MS.clamp_reasoning_effort_for_model("qwen4:35b-a3b-ud", "medium")
    _c_low = MS.clamp_reasoning_effort_for_model("qwen4:35b-a3b-ud", "low")
    _c_min = MS.clamp_reasoning_effort_for_model("qwen4:35b-a3b-ud", "minimal")
    _c_none = MS.clamp_reasoning_effort_for_model("qwen4:35b-a3b-ud", "none")
    _p_dis: dict = {"reasoning_effort": "high", "chat_template_kwargs": {"enable_thinking": False}}
    _dis_set = MS.set_disabled_reasoning_effort(_p_dis, "qwen4:35b-a3b-ud")
    _p_xhi = _apply_thinking_fields(
        {"model": "qwen4:35b-a3b-ud"}, True, 8192, reasoning_effort="max", model_name="qwen4:35b-a3b-ud",
    )

check(
    "clamp_reasoning_effort_for_model maps Qwen4 levels safely (max/xhigh->xhigh, med->high, min->low, none->'')",
    _c_max == "xhigh"
    and _c_xhi == "xhigh"
    and _c_hi == "high"
    and _c_med == "high"
    and _c_low == "low"
    and _c_min == "low"
    and _c_none == ""
    and _dis_set is False
    and "reasoning_effort" not in _p_dis
    and _p_xhi.get("reasoning_effort") == "xhigh",
    repr((_c_max, _c_xhi, _c_hi, _c_med, _c_low, _c_min, _c_none, _p_dis, _p_xhi)),
)

# ── 2. Qwen4-35B-A3B shipped profile & official sampling defaults ────────────
import model_configs.models_registry as MR  # noqa: E402

_q4_prof = MR.get_profile("qwen4:35b-a3b-ud") or {}
_q4_smp_code = MS.get_sampling_profile("qwen4:35b-a3b-ud", True, {}, mode=MS.coder_profile_mode(True))
_q4_smp_nt = MS.get_sampling_profile("qwen4:35b-a3b-ud", False, {}, mode=MS.coder_profile_mode(False))

check(
    "qwen4:35b-a3b-ud resolves shipped profile with kv=5760, ncmoe=40, Vision mmproj, native GGUF template & explore tolerance",
    MR.get_profile_source("qwen4:35b-a3b-ud") == "shipped"
    and _q4_prof.get("chat_template") is None
    and (_q4_prof.get("capabilities") or {}).get("vision") is True
    and _q4_prof.get("mmproj_filename") == "mmproj-Qwen4-35B-A3B-BF16.gguf"
    and _q4_prof.get("moe") is True
    and _q4_prof.get("moe_cpu_experts") == 40
    and _q4_prof.get("kv_bytes_per_token") == 5760,
    repr(_q4_prof),
)

check(
    "qwen4:35b-a3b-ud official Thinking & Non-Thinking sampling defaults match spec",
    _q4_smp_code.get("temperature") == 1.0
    and _q4_smp_code.get("top_p") == 0.95
    and _q4_smp_code.get("top_k") == 20
    and _q4_smp_code.get("min_p") == 0.0
    and _q4_smp_code.get("presence_penalty") == 0.0
    and _q4_smp_code.get("reasoning_effort") == "high"
    and _q4_smp_code.get("preserve_thinking") is True
    and _q4_smp_nt.get("temperature") == 0.7
    and _q4_smp_nt.get("top_p") == 0.8
    and _q4_smp_nt.get("top_k") == 20
    and _q4_smp_nt.get("presence_penalty") == 1.5,
    repr((_q4_smp_code, _q4_smp_nt)),
)

check(
    "coder_profile_mode routes thinking to sampling_thinking_code and non-thinking to sampling_text",
    MS.coder_profile_mode(True) == "sampling_thinking_code"
    and MS.coder_profile_mode(False) == "sampling_text",
)

_q4_pres_code = MS.resolve_presence_penalty(
    _q4_smp_code, "qwen4:35b-a3b-ud", True, {}, mode=MS.coder_profile_mode(True),
)
_q4_pres_nt = MS.resolve_presence_penalty(
    _q4_smp_nt, "qwen4:35b-a3b-ud", False, {}, mode=MS.coder_profile_mode(False),
)
check(
    "Qwen4 presence_penalty resolves per mode (0.0 thinking, 1.5 non-thinking)",
    _q4_pres_code == 0.0 and _q4_pres_nt == 1.5,
    repr((_q4_pres_code, _q4_pres_nt)),
)

_duo_src = (_ROOT / "core" / "duo_runner.py").read_text(encoding="utf-8")
check(
    "duo_runner coder tool + plain rounds choose sampling mode by thinking state",
    "coder_profile_mode(_thinking)" in _duo_src
    and "coder_profile_mode(_plain_think_on)" in _duo_src
    and "mode=_coder_profile_mode" in _duo_src
    and "mode=_plain_coder_profile_mode" in _duo_src,
)

import deploy.add_model as _AM  # noqa: E402
from deploy import updater as _UPD  # noqa: E402
from deploy.linux_install_tools import STATE_GLOBS as _LINUX_STATE_GLOBS  # noqa: E402

_q4_add_model_smp = _AM._qwen4_sampling_defaults()
check(
    "add_model seeds official Qwen4 thinking/non-thinking sampling instead of generic 0.6 defaults",
    _q4_add_model_smp.get("sampling_thinking_code", {}).get("temperature") == 1.0
    and _q4_add_model_smp.get("sampling_thinking_code", {}).get("top_p") == 0.95
    and _q4_add_model_smp.get("sampling_thinking_code", {}).get("presence_penalty") == 0.0
    and _q4_add_model_smp.get("sampling_text", {}).get("temperature") == 0.7
    and _q4_add_model_smp.get("sampling_text", {}).get("top_p") == 0.8
    and _q4_add_model_smp.get("sampling_text", {}).get("presence_penalty") == 1.5,
    repr(_q4_add_model_smp),
)
with mock.patch.object(_AM, "_ask_bool", side_effect=lambda q, d=False: "official Qwen4" in q), \
        mock.patch.object(_AM, "_ask_int", return_value=None), \
        mock.patch.object(_AM, "_ask_float", return_value=0.6), \
        mock.patch.object(_AM, "_ask", return_value=""):
    _q4_collected = _AM.collect_config(
        Path("Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf"),
        "qwen4:35b-a3b",
        Path("."),
    )
check(
    "add_model collect_config routes Qwen4 names to the official sampling block",
    _q4_collected.get("sampling") == _q4_add_model_smp,
    repr(_q4_collected.get("sampling")),
)

_apply_cmd = [str(x) for x in _UPD.apply_cmd(Path("exroot"), Path("base"))]
check(
    "updater apply keeps model_configs/user (Qwen4 custom sampling survives updates)",
    str(Path("exroot") / "model_configs" / "user") in _apply_cmd,
    repr(_apply_cmd[-8:]),
)
check(
    "Linux installer preserves model_configs/user as user state",
    "model_configs/user/*.json" in _LINUX_STATE_GLOBS,
)

# ── 3. Dead duo_compress_auto_floor removed everywhere ───────────────────────
import settings_defaults as SD  # noqa: E402
import routers.config as RC  # noqa: E402

check(
    "duo_compress_auto_floor removed from DEFAULT_SETTINGS, SETTINGS_UI_META, and _UI_REV_PROTECTED_KEYS",
    "duo_compress_auto_floor" not in SD.DEFAULT_SETTINGS
    and "duo_compress_auto_floor" not in SD.SETTINGS_UI_META
    and "duo_compress_auto_floor" not in RC._UI_REV_PROTECTED_KEYS,
)

# ── 4. Smart compression: 5%-ctx tail scaling, tool_calls in summarizer, safe reasoning disable ──
from context.compression import _compress_tool_context  # noqa: E402

_captured_payloads: list[dict] = []


class _FakeResp:
    def json(self) -> dict:
        return {
            "choices": [{
                "message": {
                    "content": (
                        "1. KEY DECISIONS: Built sim.js.\n"
                        "2. CURRENT BLOCKER: none\n"
                        "3. PROGRESS: 2/4 files written, last tool round was 5."
                    )
                }
            }],
            "usage": {"completion_tokens": 30, "prompt_tokens": 200},
        }


class _FakeClient:
    async def post(self, url, json=None, timeout=None):
        _captured_payloads.append(dict(json or {}))
        return _FakeResp()


_short_msgs = [
    {"role": "system", "content": "sys prompt"},
    {"role": "user", "content": "Build a particle sandbox"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": '{"path": "index.html"}'}},
    ]},
    {"role": "tool", "tool_call_id": "c1", "name": "write_file", "content": "wrote index.html (+40 lines)"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c2", "type": "function", "function": {"name": "write_file", "arguments": '{"path": "sim.js"}'}},
    ]},
    {"role": "tool", "tool_call_id": "c2", "name": "write_file", "content": "wrote sim.js (+120 lines)"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c3", "type": "function", "function": {"name": "edit_file", "arguments": '{"path": "sim.js"}'}},
    ]},
    {"role": "tool", "tool_call_id": "c3", "name": "edit_file", "content": "edited sim.js (+5 lines)"},
]

with mock.patch.object(GM, "get_effective_reasoning_info", return_value=dict(_q4_info)):
    _out_msgs, _condensed, _usage = asyncio.run(
        _compress_tool_context(
            messages=_short_msgs,
            model="qwen4:35b-a3b-ud",
            port=8101,
            client=_FakeClient(),
            system_prompt="sys prompt",
            original_task="Build a particle sandbox",
            written_files=["index.html", "sim.js"],
            done_tasks=[],
            keep_recent_msgs=18,
            ctx_tokens=70000,
        )
    )

_sent_prompt = ""
_sent_payload: dict = {}
if _captured_payloads:
    _sent_payload = _captured_payloads[-1]
    _sent_prompt = str((_sent_payload.get("messages") or [{}])[0].get("content") or "")

check(
    "_compress_tool_context keeps recent tail on short runs when ctx_tokens>0, includes tool_calls & tail preview, and avoids Qwen4 reasoning conflict",
    len(_out_msgs) > 2
    and "[ASSISTANT TOOL_CALLS]: write_file" in _sent_prompt
    and "KEPT VERBATIM TAIL" in _sent_prompt
    and "reasoning_effort" not in _sent_payload
    and (_sent_payload.get("chat_template_kwargs") or {}).get("enable_thinking") is False,
    f"out_len={len(_out_msgs)}, payload_keys={sorted(_sent_payload.keys())}, has_tc={'[ASSISTANT TOOL_CALLS]' in _sent_prompt}",
)

sys.exit(h.finish("qwen4_and_compression_polish"))
