# -*- coding: utf-8 -*-
"""Chunk-dependent settings invariant (2026-12-09).

Per-chunk tests/thinking only exist while chunking runs, and chunking needs
the planner. A saved/preset pair with duo_chunking=false +
duo_test_feedback_chunk=true used to keep running the chunk auto-test while
the UI showed the toggle off ("tests are off" but run_tests still ran).

The invariant is enforced in four places:
  1. settings load / defaults fallback (settings.normalize_chunk_dependents)
  2. POST /settings
  3. preset apply (_apply_preset_internal)
  4. the run's DuoConfig construction (server.py) — defense in depth

Run: python tests/test_chunk_test_invariant.py
Exit 0 = all pass, Exit 1 = failures.
"""
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import settings as S  # noqa: E402
from routers import config as rc  # noqa: E402

from tests._harness import Harness  # noqa: E402

h = Harness(style="results")
check = h.check


def _case(label, start, expected, expect_changed):
    s = dict(start)
    changed = S.normalize_chunk_dependents(s)
    check(f"{label}: {changed}", changed is expect_changed)
    check(f"{label}: normalized flags", all(s.get(k) == v for k, v in expected.items()), repr(s))


_case(
    "planner off cascades chunking + chunk test/thinking off",
    {"duo_planner_enabled": False, "duo_chunking": True,
     "duo_test_feedback_chunk": True, "duo_thinking_per_chunk": True,
     "duo_test_feedback_final": True},
    {"duo_chunking": False, "duo_test_feedback_chunk": False,
     "duo_thinking_per_chunk": False, "duo_test_feedback_final": True},
    True,
)
_case(
    "chunking off clears chunk test/thinking, leaves final untouched",
    {"duo_planner_enabled": True, "duo_chunking": False,
     "duo_test_feedback_chunk": True, "duo_thinking_per_chunk": True,
     "duo_test_feedback_final": True},
    {"duo_chunking": False, "duo_test_feedback_chunk": False,
     "duo_thinking_per_chunk": False, "duo_test_feedback_final": True},
    True,
)
_case(
    "valid chunking config is left alone",
    {"duo_planner_enabled": True, "duo_chunking": True,
     "duo_test_feedback_chunk": True, "duo_thinking_per_chunk": True},
    {"duo_chunking": True, "duo_test_feedback_chunk": True,
     "duo_thinking_per_chunk": True},
    False,
)

check("duo_test_feedback_chunk default is off (chunking off by default)",
      S.DEFAULT_SETTINGS.get("duo_test_feedback_chunk") is False)

_src_load = inspect.getsource(S._load_settings_from_disk)
check("settings load normalizes the pair", "normalize_chunk_dependents(data)" in _src_load)
_src_post = inspect.getsource(rc.post_settings)
check("POST /settings normalizes the pair", "normalize_chunk_dependents(settings)" in _src_post)
_src_apply = inspect.getsource(rc._apply_preset_internal)
check("preset apply normalizes the pair", "normalize_chunk_dependents(settings)" in _src_apply)

_srv = (ROOT / "server.py").read_text(encoding="utf-8")
check("run gate clears chunk test/thinking when chunking is off",
      "TEST-CHUNK-INVARIANT" in _srv
      and "if not duo_chunking:" in _srv
      and "duo_test_feedback_chunk = False" in _srv
      and "duo_thinking_per_chunk = False" in _srv)

sys.exit(h.finish("chunk_test_invariant"))
