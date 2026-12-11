# -*- coding: utf-8 -*-
"""Behavior test: the TOOL-CALL-MISS warning (2026-10-30).

Live Groot run: 7/7 coder rounds emitted tool calls as plain text and
nothing parsed; the request state of the failing round is the only evidence.
The logging helper must emit exactly that state once, at WARNING, and must
never break the round when formatting fails.

2026-11-08: converted from a source pin inside run_code_duo to a behavior
test of the extracted `_log_tool_call_miss` helper.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core.duo_policies import (  # noqa: E402
    _log_tool_call_miss, _log_write_truncation,
    _final_answer, _plan_dropped_tool_retry, _plan_text_only_round,
)
from core.duo_helpers import _log_msgsig_drift  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check

_REQUIRED = (
    "thinking=", "ctk=", "tools=", "schema_chars=", "hash=",
    "tool_choice=", "slot_ctx=", "req_ctx=", "prompt_tokens=", "cached=",
    "finish=", "completion=", "max_tokens=",
    "temp=", "presence=", "top_p=", "top_k=", "min_p=", "seed=",
    "content[0:500]=", "reasoning[0:500]=", "raw[0:500]=",
)


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)


_logger = logging.getLogger("hivemind.duo")
_cap = _Capture()
_old_level = _logger.level
_logger.addHandler(_cap)
_logger.setLevel(logging.DEBUG)

try:
    _log_tool_call_miss(
        round_no=3,
        coder_mdl="coder:4b",
        thinking=True,
        tool_payload={
            "tools": [{"name": "read_file"}],
            "tool_choice": "auto",
            "max_tokens": 900,
            "temperature": 0.2,
            "presence_penalty": 1.5,
            "top_p": 0.95,
            "top_k": 20,
            "min_p": 0.0,
            "seed": 7,
            "chat_template_kwargs": {"enable_thinking": True},
        },
        dtool_opts={"num_ctx": 8192},
        coder_ctx_eff=8000,
        result={
            "dr_usage_final": {
                "prompt_tokens": 120, "cached_tokens": 30,
                "completion_tokens": 40,
            },
            "dr_finish_reason": "stop",
            "dr_thinking_parts": ["reasoning text"],
            "dr_content_parts": ["raw text"],
        },
        dr_msg={"content": "hello world"},
    )
    _msg = next((r.getMessage() for r in _cap.records
                 if "[TOOL-CALL-MISS]" in r.getMessage()), "")
    check("warning emitted at WARNING",
          any(r.levelno == logging.WARNING and "[TOOL-CALL-MISS]" in r.getMessage()
              for r in _cap.records))
    _missing = [f for f in _REQUIRED if f not in _msg]
    check("every incident field is logged", not _missing, f"missing={_missing}")
    check("content and reasoning are sliced to 500 chars",
          "content[0:500]='hello world'" in _msg
          and "reasoning[0:500]='reasoning text'" in _msg)
    check("tools are identified by a stable hash",
          "hash=" in _msg and len(_msg.split("hash=")[1].split()[0]) == 12)

    _cap.records.clear()
    _log_write_truncation(
        coder_mdl="coder:4b", round_no=7, finish_reason="length",
        had_tool_calls=True, has_tool_call=False, content_len=123,
        usage={"completion_tokens_details": {"reasoning_tokens": 9}},
        thinking_parts=["abc", "de"],
    )
    _wt = next(r.getMessage() for r in _cap.records
               if "[WRITE-TRUNCATION]" in r.getMessage())
    check("write truncation logs had/has and reasoning tokens",
          "had_tool_call=True" in _wt and "has_tool_call=False" in _wt
          and "reasoning_tokens=9" in _wt and "think_chars=5" in _wt)
    check("write truncation content length is logged",
          "content_len=123" in _wt and "round=7" in _wt)

    # Formatting failure must not escape into the run.
    class _Bad:
        def get(self, *a, **kw):
            raise TypeError("boom")

    _cap.records.clear()
    try:
        _log_tool_call_miss(
            round_no=1, coder_mdl="m", thinking=False, tool_payload=_Bad(),
            dtool_opts={}, coder_ctx_eff=0, result={}, dr_msg={},
        )
        _raised = False
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        _raised = True
    check("formatting failure cannot break the round", not _raised)
    check("formatting failure is debug-logged",
          any("[TOOL-CALL-MISS] log failed" in r.getMessage()
              for r in _cap.records))
finally:
    _logger.removeHandler(_cap)
    _logger.setLevel(_old_level)

# The helper is called only for real tool rounds.
_src = (_ROOT / "core" / "duo_runner.py").read_text(encoding="utf-8",
                                                    errors="replace")
_call = _src.find("_log_tool_call_miss(\n")
_seg = _src[_src.rfind("if not _dr_tcs:", 0, _call):_call] if _call > 0 else ""

# ── dropped/truncated tool-call policy ───────────────────────────────────
def _plan(**over):
    _kw = dict(
        result={"dr_finish_reason": "length"},
        drop_names=["edit_file"], drop_len="", dr=0, max_tool_rounds=10,
        max_tokens_round=800, messages=[], think_only_retries=2,
        dropped_tool_retries=0, force_compress_next=False,
        loop_detected=False,
        should_compress=lambda _f, _n: False,
        build_retry=lambda names: "retry " + ",".join(names),
    )
    _kw.update(over)
    return _plan_dropped_tool_retry(**_kw)


_msgs: list = []
_r = _plan(messages=_msgs)
check("dropped call: retry continues with counters reset",
      _r.action == "continue" and _r.dropped_tool_retries == 1
      and _r.think_only_retries == 0 and len(_r.events) == 1)
check("dropped call: targeted repair message is appended",
      len(_msgs) == 1 and "retry edit_file" in _msgs[0].get("content", ""))

_r2 = _plan(dropped_tool_retries=2)
check("third dropped call aborts the loop",
      _r2.action == "break" and _r2.loop_detected is True
      and len(_r2.events) == 1)

_msgs3: list = []
_r3 = _plan(messages=_msgs3, should_compress=lambda _f, _n: True)
check("truncated edit forces compression instead of retrying",
      _r3.action == "continue" and _r3.force_compress_next is True
      and not _r3.events and len(_msgs3) == 1
      and "OUTPUT LIMIT" in _msgs3[0].get("content", ""))

_msgs_ov: list = []
_rov = _plan(drop_names=[], messages=_msgs_ov, max_tokens_round=7300, has_thinking=True)
check("unnamed length-cut with thinking forces direct no-think retry with clear hint",
      _rov.action == "continue"
      and _rov.coder_no_think is True
      and _rov.dropped_tool_retries == 1
      and len(_rov.events) == 1
      and "Reasoning 1/3 exceeded output limit" in _rov.events[0].get("content", "")
      and len(_msgs_ov) == 1
      and "[REASONING LIMIT]" in _msgs_ov[0].get("content", ""))

_msgs_dr: list = []
_rdr = _plan(
    result={"dr_finish_reason": "thinking_drift"},
    drop_names=[],
    messages=_msgs_dr,
    max_tokens_round=32388,
    has_thinking=True,
)
check("thinking_drift is retried with a hint and keeps thinking on (and so the prompt cache)",
      _rdr.action == "continue"
      and _rdr.coder_no_think is False
      and _rdr.dropped_tool_retries == 1
      and len(_rdr.events) == 1
      and len(_msgs_dr) == 1)
check("a second drift in a row turns thinking off",
      _plan(result={"dr_finish_reason": "thinking_drift"}, drop_names=[],
            dropped_tool_retries=1, has_thinking=True).coder_no_think is True)

_msgs_od: list = []
_rod = _plan(
    result={"dr_finish_reason": "drift"},
    drop_names=[],
    messages=_msgs_od,
    max_tokens_round=32388,
    has_thinking=False,
)
check("output drift without thinking forces clean retry without fallthrough",
      _rod.action == "continue"
      and _rod.coder_no_think is False
      and _rod.dropped_tool_retries == 1
      and len(_rod.events) == 1
      and "Output 1/3 collapsed into repetition drift" in _rod.events[0].get("content", "")
      and len(_msgs_od) == 1
      and "[OUTPUT DRIFT]" in _msgs_od[0].get("content", ""))

_rod_last = _plan(
    result={"dr_finish_reason": "drift"},
    drop_names=[],
    dr=9,
    max_tool_rounds=10,
    messages=[],
    has_thinking=False,
)
check("output drift on final round aborts instead of falling through to text summary",
      _rod_last.action == "break"
      and len(_rod_last.events) == 1
      and "repetition drift" in _rod_last.events[0].get("content", ""))

from utils.tool import text_repetition_drift as _trd  # noqa: E402
check("text_repetition_drift catches zero/phrase/line collapse without false-positiving code or dividers",
      _trd("prefix " + (" 0" * 160)) is True
      and _trd("0" * 320) is True
      and _trd("Wait, let me check. " * 20) is True
      and _trd("Let me verify this line carefully.\n" * 16 + "partial") is True
      and _trd("-" * 120) is False
      and _trd("const arr = [" + ("0, " * 50) + "0];\n") is False
      and _trd("normal reasoning with varied sentences and code\n" * 10) is False)

from utils.tool import thinking_drift as _thd  # noqa: E402
_stall = ["Writing it.", "Go.", "Now.", "Done.", "OK.", "Let me start.", "Here it comes.", "Starting."]
_tiny = "\n\n".join(_stall[(i * i + i // 3) % len(_stall)] for i in range(90)) + "\npart"
check("thinking that only announces in tiny lines is a drift, real short lines are not",
      _trd(_tiny) is False and _thd(_tiny) is True
      and _thd("\n".join(_stall * 4)) is False
      and _thd("\n".join(f"handler_{i}" for i in range(120)) + "\n") is False
      and _thd("\n".join("|" + "." * (i * i % 11) + "#|" for i in range(120)) + "\n") is False)

# ── text-only / empty-answer policy ──────────────────────────────────────
def _txt(**over):
    _kw = dict(
        final="short text", result={"dr_finish_reason": "stop"}, dr_msg={},
        thinking_parts=[], file_changes={}, seen_explore_paths=set(),
        dr=0, max_tool_rounds=10, messages=[], parts=[],
        think_only_retries=0,
        zero_activity_nudged=False, coder_no_think=False,
        loop_detected=False, coder_mdl="m",
    )
    _kw.update(over)
    return _plan_text_only_round(**_kw)


_msgs_s: list = []
_ts = _txt(file_changes={"a.py": 1}, messages=_msgs_s,
           dr_msg={"content": "short text", "reasoning_content": "why", "tool_calls": []})
check("after a text answer the model sees what it said and is asked once, thinking stays on",
      _ts.action == "continue" and _ts.coder_no_think is False
      and _msgs_s[0] == {"role": "assistant", "content": "short text", "reasoning_content": "why"}
      and [m["role"] for m in _msgs_s] == ["assistant", "user"])

_done = "Everything is finished, calling task_complete."
_long = "The map now keeps its zoom level after a reload. " * 10
check("only a real answer replaces the final summary",
      _final_answer(_done, "") == ""
      and _final_answer("", "") == ""
      and _final_answer(_long, "") == _long
      and _final_answer(_done, _long) == _long
      and _final_answer(_done, "The server listens on port 8001, it is set in config.py and "
                               "can be changed there at any time.") != "")

_parts_a: list = []
_ta = _txt(final="x" * 200, file_changes={"a.py": 1},
           think_only_retries=2, parts=_parts_a)
check("substantial summary with activity is accepted",
      _ta.action == "break" and not _ta.loop_detected
      and _parts_a == ["x" * 200] and len(_ta.events) == 1)

_tz = _txt(think_only_retries=2)
check("zero-activity summary gets one start nudge",
      _tz.action == "continue" and _tz.zero_activity_nudged is True
      and _tz.think_only_retries == 0 and len(_tz.events) == 0)

_tl = _txt(think_only_retries=2,
           file_changes={"a.py": 1})
check("text-only loop aborts after the summary ladder",
      _tl.action == "break" and _tl.loop_detected is True
      and len(_tl.events) == 1)

_me: list = []
_te = _txt(final="", messages=_me)
check("empty answer retries with a nudge",
      _te.action == "continue" and len(_me) == 1
      and "empty response" in _me[0].get("content", "")
      and len(_te.events) == 1
      and _te.coder_no_think is False
      and _txt(final="", think_only_retries=1).coder_no_think is True)

_tf = _txt(final="", dr=9, max_tool_rounds=10)
_tg = _txt(final="", think_only_retries=2)
check("a model that stays empty ends the run with that error",
      _tf.action == _tg.action == "break" and bool(_tf.stop_error) and bool(_tg.stop_error)
      and not _te.stop_error)

# ── DEBUG message-signature diagnostics ─────────────────────────────────
_sig_log = logging.getLogger("hivemind.duo")
_sig_cap = _Capture()
_sig_old = _sig_log.level
_sig_log.addHandler(_sig_cap)
_sig_log.setLevel(logging.DEBUG)
try:
    _prev = [None]
    _log_msgsig_drift([{"role": "user", "content": "a"}], _prev,
                      round_no=2, chunk_no=1)
    check("role dump is emitted at DEBUG",
          any("[ROLE-DUMP]" in r.getMessage() for r in _sig_cap.records)
          and _prev[0] == [("user", 1)])
    _sig_cap.records.clear()
    _log_msgsig_drift([{"role": "user", "content": "a" * 20}], _prev,
                      round_no=3, chunk_no=1)
    _warn = [r.getMessage() for r in _sig_cap.records
             if "[MSGSIG-CHANGE]" in r.getMessage()]
    check("a shape change is logged once with round + size",
          len(_warn) == 1 and "round=3" in _warn[0] and "(msgs=1)" in _warn[0])
finally:
    _sig_log.removeHandler(_sig_cap)
    _sig_log.setLevel(_sig_old)

import inspect  # noqa: E402
import json as _json_hyg  # noqa: E402
import tempfile as _tf_hyg  # noqa: E402
from pathlib import Path as _Path_hyg  # noqa: E402
import tools.runner as _tr_hyg  # noqa: E402
from hive_functions.skill_distiller import SkillDistiller as _SD_hyg  # noqa: E402
from hive_functions.soul_engine import run_soul_cycle as _rsc_hyg  # noqa: E402
import vision.preprocess as _vp_hyg  # noqa: E402
import core.budgets as _cb_hyg  # noqa: E402

_orig_am = dict(_tr_hyg._approval_memory)
try:
    _tr_hyg._approval_memory.clear()
    for _si in range(70):
        _tok_s = _tr_hyg._current_run_id.set(f"scope-{_si}")
        try:
            _tr_hyg._remember_repo_approval("/tmp", "write_file", {"path": "a.py"})
        finally:
            _tr_hyg._current_run_id.reset(_tok_s)
    check("tools.runner _approval_memory is bounded at <=64 scopes",
          len(_tr_hyg._approval_memory) == 64)
finally:
    _tr_hyg._approval_memory.clear()
    _tr_hyg._approval_memory.update(_orig_am)

check("mutable list defaults replaced with None on SkillDistiller.run and run_soul_cycle",
      inspect.signature(_SD_hyg.run).parameters["focus_paths"].default is None
      and inspect.signature(_rsc_hyg).parameters["focus_paths"].default is None)

with _tf_hyg.TemporaryDirectory(ignore_cleanup_errors=True) as _td_hyg:
    _tdp = _Path_hyg(_td_hyg)
    _orig_vmf = _vp_hyg.VISION_MODEL_FILE
    _orig_pfs = _cb_hyg._PREFILL_STATE
    try:
        _vp_hyg.VISION_MODEL_FILE = _tdp / "vision_model.json"
        _cb_hyg._PREFILL_STATE = _tdp / "sub" / "prefill_ema.json"
        _vp_hyg._save_vision_model_cfg({"model": "gemma", "enabled": True})
        _ema_val = _cb_hyg.update_prefill_ema("m:test", 42.5, prompt_n=1024)
        check("vision_model.json and prefill_ema.json write valid JSON atomically",
              _json_hyg.loads(_vp_hyg.VISION_MODEL_FILE.read_text(encoding="utf-8"))["enabled"] is True
              and _ema_val == 42.5
              and _json_hyg.loads(_cb_hyg._PREFILL_STATE.read_text(encoding="utf-8"))["m:test"] == 42.5)
    finally:
        _vp_hyg.VISION_MODEL_FILE = _orig_vmf
        _cb_hyg._PREFILL_STATE = _orig_pfs

sys.exit(h.finish("tool_call_miss_log"))
