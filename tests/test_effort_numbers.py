# -*- coding: utf-8 -*-
"""A number as thinking effort: 0.85 instead of low, high or max.

Run: python tests/test_effort_numbers.py
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import custom_engine, gguf_meta, llama_client  # noqa: E402
from core import model_sampling as ms  # noqa: E402
from core.duo.preflight import _apply_thinking_kwargs  # noqa: E402
from core.duo_helpers import _apply_thinking_fields, _calculate_thinking_tokens  # noqa: E402
from core.llm_transport import strip_payload_extras  # noqa: E402
from model_configs.profile_validation import validate_sampling_block  # noqa: E402
from tests._gateway_phone import Engine, Phone  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

# The effort part of the official Inkling-2 and Qwen4 templates.
INKLING = """{%- set effort_map = {"none": 0.0, "low": 0.2, "medium": 0.7, "high": 0.9, "max": 0.99} -%}
{%- set eff = reasoning_effort if reasoning_effort is defined else 0.9 -%}
{%- if eff is string -%}{%- set num = effort_map[eff] -%}{%- else -%}{%- set num = eff | float -%}{%- endif -%}"""
QWEN4 = """{%- if reasoning_effort is not none and reasoning_effort not in ('xhigh', 'high', 'low', 'off') -%}
{{- raise_exception('Unexpected reasoning effort') -}}{%- endif -%}{%- if enable_thinking -%}{%- endif -%}"""
INFO = {"numbers": gguf_meta.inspect_template_reasoning(INKLING, has_thinking=True),
        "words": gguf_meta.inspect_template_reasoning(QWEN4, has_thinking=True)}


def backend():
    for raw, want in (("0.85", "0.85"), (0.85, "0.85"), ("0,9", "0.9"), (".5", "0.5"), ("0.999", "0.99"),
                      ("1.0", "0.99"), ("0.0", "none"), ("1.5", "auto"), ("-0.5", "auto"), ("nan", "auto"),
                      ("1", "on"), ("0", "none"), ("high", "high")):
        check(f"{raw!r} is read as {want}", ms.normalize_reasoning_effort(raw) == want,
              ms.normalize_reasoning_effort(raw))
    check("only a template that works with numbers is listed as such",
          INFO["numbers"]["takes_numbers"] and not INFO["words"]["takes_numbers"])
    check("a profile may use a number as its default, but not any text",
          validate_sampling_block({"reasoning_effort": 0.85}) is None
          and validate_sampling_block({"reasoning_effort": "turbo"}) is not None)

    with mock.patch.object(gguf_meta, "get_effective_reasoning_info", side_effect=lambda m: dict(INFO[m])), \
            mock.patch.object(ms, "model_supports_thinking", return_value=True):
        got = [ms.clamp_reasoning_effort_for_model("words", n) for n in ("0.1", "0.3", "0.6", "0.9", "0.97")]
        check("a template with names gets the nearest one, so it never fails",
              got == ["low", "low", "high", "high", "xhigh"], str(got))

        def ways(model):
            return {
                "coder": _apply_thinking_kwargs({"model": model}, {}, True, True, {"reasoning_effort": "0.85"}),
                "planner": _apply_thinking_fields({}, True, 500, reasoning_effort="0.85", model_name=model),
                "chat": llama_client._build_payload([], 1.0, 64, False, thinking=True, model=model,
                                                    sampler={"reasoning_effort": "0.85"}),
            }
        for who, body in ways("numbers").items():
            # as reasoning_effort llama.cpp ignores a number and fails on "0.85"
            check(f"{who}: the exact number goes out where llama.cpp reads it",
                  body["chat_template_kwargs"].get("reasoning_effort") == 0.85 and "reasoning_effort" not in body,
                  str(body))
        for who, body in ways("words").items():
            check(f"{who}: the name goes out as before",
                  body.get("reasoning_effort") == "high" and "reasoning_effort" not in body["chat_template_kwargs"],
                  str(body))

        body = ways("numbers")["coder"]
        off = {**body, "chat_template_kwargs": dict(body["chat_template_kwargs"])}
        ms.set_disabled_reasoning_effort(off, "numbers")
        check("switching thinking off removes the number",
              off.get("reasoning_effort") == "none" and "reasoning_effort" not in off["chat_template_kwargs"]
              and "reasoning_effort" not in strip_payload_extras(body)["chat_template_kwargs"], str(off))

        budget = {e: _calculate_thinking_tokens("words", {"reasoning_effort": e}, 1000, 100_000)
                  for e in ("high", "0.9", "max", "0.3", "low")}
        check("the thinking budget follows the number also between two names",
              budget["low"] < budget["0.3"] < budget["high"] < budget["0.9"] < budget["max"], str(budget))
        status = ms.format_reasoning_effort_status("words", "0.9") or ""
        check("the run says what was set and what the model gets", "0.9" in status and "high" in status, status)

    exe = str(ROOT / "engine.exe")
    for flags, prof, want, name in (
            ({"--model", "--effort"}, {"server_bin": exe}, True, "an own engine without Jinja gets the number"),
            ({"--model", "--jinja"}, {"server_bin": exe}, False, "a llama.cpp fork does not"),
            (None, {"server_bin": exe}, False, "an engine that cannot be checked does not"),
            ({"--model"}, {"external_port": 8080}, False, "a server HiveMind does not start does not")):
        with mock.patch.object(custom_engine, "custom_engine_profile", return_value=prof), \
                mock.patch.object(custom_engine, "_probe_custom_bin_flags",
                                  return_value=None if flags is None else frozenset(flags)):
            check(name, custom_engine.engine_reads_effort_itself("m") is want)


async def phone():
    p = Phone(Engine())
    await p.text("/effort 0,85")
    over = p.gw.bridge.state.data["run_overrides"]
    check("/effort takes a number", over.get("reasoning_effort") == "0.85", str(over))
    await p.text("/effort planner 0.3")
    check("/effort planner takes a number", over.get("planner_reasoning_effort") == "0.3", str(over))
    await p.text("/effort 5")
    check("a wrong number changes nothing and names the range",
          over.get("reasoning_effort") == "0.85" and "0.99" in p.tg.sent[-1]["text"], p.tg.sent[-1]["text"])


def browser():
    script = r"""
const vm = require('vm');
const { readAllUiJs } = require('./tests/ui_sources.cjs');
const src = readAllUiJs({ normalizeNewlines: true });
const a = src.indexOf('var _REASONING_EFFORT_LABELS ='), b = src.indexOf('\n// removed: updateToolThinkingModeVis', a);
const levels = ['none', 'low', 'high', 'max'];
const ctx = { S: { mode: 'code_duo', reasoningEffort: 'auto', plannerReasoningEffort: 'auto', agentsCfg: {}, modelProfiles: {
  words: { thinking: true, reasoning_mode: 'effort', reasoning_levels: levels, reasoning_numbers: '' },
  engine: { thinking: true, reasoning_mode: 'effort', reasoning_levels: levels, reasoning_numbers: 'engine' },
  numbers: { thinking: true, reasoning_mode: 'effort', reasoning_levels: levels, reasoning_numbers: 'model' } } } };
let timer = null;
ctx.setTimeout = f => { timer = f; }; ctx.clearTimeout = () => {};
vm.createContext(ctx); vm.runInContext(src.slice(a, b), ctx);
const label = (m, v) => { ctx.S.duoCoderModel = m; return ctx._getActiveEffortState(v).trigLabel; };
const note = (m, v) => {
  const parts = { input: { value: '', dataset: {} }, '.effort-opt-desc': { dataset: {} } }, cls = {};
  const box = { classList: { toggle: (c, on) => { cls[c] = on; } }, querySelector: q => parts[q] };
  ctx.S.duoCoderModel = m;
  ctx._renderEffortNumber({ querySelector: () => box }, ctx._getActiveEffortState(v));
  return [parts['.effort-opt-desc'].textContent, cls.inexact];
};
const read = v => { const i = { value: v, placeholder: '0.85', dataset: {}, closest: () => null }; return ctx._readEffortNumber(i); };
// a wrong input while 0.85 is in effect
const cls = new Set(), desc = { textContent: 'note', dataset: { note: 'note' } };
const box = { classList: { add: c => cls.add(c), remove: c => cls.delete(c) }, querySelector: () => desc };
const inp = { value: '7x', placeholder: '0.85', dataset: { current: '0.85' }, closest: () => box };
const wrongSent = ctx._readEffortNumber(inp);
const wrong = { sent: wrongSent, value: inp.value, placeholder: inp.placeholder, invalid: cls.has('invalid'), desc: desc.textContent };
if (timer) timer();
wrong.after = { invalid: cls.has('invalid'), desc: desc.textContent };
inp.value = 'typing'; ctx._restoreEffortNumber(inp); wrong.escape = inp.value;
console.log(JSON.stringify({ scale: ctx._EFFORT_SCALE, norm: ['0,9', '.5', '1.5', 'high', '0'].map(ctx._normalizeReasoningEffort),
  notes: { numbers: note('numbers', '0.9'), engine: note('engine', '0.9'), words: note('words', '0.3'), empty: note('words', 'auto') },
  exact: label('numbers', '0.85'), mapped: label('words', '0.9'), read: [read('0,85'), read('abc'), read('')], wrong }));
"""
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    got = json.loads(run.stdout) if run.returncode == 0 else {}
    check("browser and server use the same scale", got.get("scale") == ms.EFFORT_SCALE, run.stderr[-300:])
    check("the browser reads numbers like the server", got.get("norm") == ["0.9", "0.5", "auto", "high", "none"], str(got))
    check("the button shows the number, and the level when the model gets one",
          got.get("exact") == "0.85" and got.get("mapped") == "High (from 0.9)", str(got))
    notes = got.get("notes") or {}
    check("the menu marks every model that does not read the exact number",
          {k: v[1] for k, v in notes.items()} == {"numbers": False, "engine": True, "words": True, "empty": True}, str(notes))
    check("it names the levels the model knows and the one a number becomes",
          all("Low, High, Max" in notes[k][0] for k in ("engine", "words", "empty"))
          and "0.3 runs as Low" in notes["words"][0] and "runs as" not in notes["engine"][0], str(notes))
    check("a wrong input is not sent", got.get("read") == ["0,85", "", ""], str(got))
    w = got.get("wrong") or {}
    check("a wrong input brings back the number in effect and keeps the placeholder",
          w.get("sent") == "" and w.get("value") == "0.85" and w.get("placeholder") == "0.85", str(w))
    check("a wrong input says what the field takes, then the note returns",
          w.get("invalid") is True and "0.01 to 0.99" in w.get("desc", "")
          and w.get("after") == {"invalid": False, "desc": "note"}, str(w))
    check("Escape brings back the number in effect", w.get("escape") == "0.85", str(w))


backend()
asyncio.run(phone())
browser()
sys.exit(h.finish("effort_numbers"))
