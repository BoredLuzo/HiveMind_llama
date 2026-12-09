# -*- coding: utf-8 -*-
"""Preset load must not warm an unused judge model.

Live finding (2026-12-08): loading a preset evicted the 15 GB coder and loaded
LFM3 1.7B as a "judge warmup" — with routing_judge=off the judge is never
consulted, and the run right after loaded the coder again (LFM loaded and
evicted within 3 s). The load endpoint now gates the warmup on
preset_judge_warmup_allowed(): judge model configured, routing_judge not off,
and the judge_prefetch_before_complexity opt-in.

Run: python tests/test_preset_judge_warmup.py
Exit 0 = all pass, Exit 1 = failures.
"""
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from routers import config as rc  # noqa: E402

from tests._harness import Harness  # noqa: E402

h = Harness(style="results")
check = h.check

_BASE = {
    "agents": {"judge": {"model": "lfm3:1.7b-qad"}},
    "routing_judge": "on",
    "judge_prefetch_before_complexity": True,
}


def _case(label, expected, **over):
    s = {**_BASE, **over}
    got = rc.preset_judge_warmup_allowed(s)
    check(f"{label}: {got}", got is expected)


_case("judge on + prefetch on + model set", True)
_case("routing_judge=off (live case)", False, routing_judge="off")
_case("prefetch opt-in off", False, judge_prefetch_before_complexity=False)
_case("no judge model configured", False, agents={"judge": {"model": ""}})
_case("shadow judge may still be consulted", True, routing_judge="shadow")

_src = inspect.getsource(rc.load_preset_ep)
check("load endpoint routes the warmup through the gate",
      "preset_judge_warmup_allowed(settings)" in _src)

sys.exit(h.finish("preset_judge_warmup"))
