# -*- coding: utf-8 -*-
"""After an update or download: ask for a newer llama.cpp only when one is needed.

Run: python tests/test_check_engine.py
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "deploy")]

import check_engine as ce  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


def run(found: tuple, answer: str = "n", *flags: str, tty: bool = True, own: str = "",
        updated: bool = True) -> tuple[int, int, bool, str]:
    """(questions asked, updates started, checked again, output)"""
    out, again = io.StringIO(), mock.Mock()
    with mock.patch.object(ce, "find_problems", return_value=found), \
            mock.patch.object(ce.sys, "stdin", mock.Mock(isatty=lambda: tty)), \
            mock.patch.object(ce, "run_update", return_value=updated) as update, \
            mock.patch.object(ce.subprocess, "run", again), \
            mock.patch("builtins.input", return_value=answer) as ask, \
            mock.patch.dict(os.environ, {"HIVEMIND_LLAMA_BIN": own}), \
            contextlib.redirect_stdout(out):
        rc = ce.main(list(flags))
    check(f"never fails the caller {found[:2]} {flags}", rc == 0)
    return ask.call_count, update.call_count, again.called, out.getvalue()


FINE = ("llama.cpp (b2000)", [], 3)
OLD = ("llama.cpp (b1000)", ["new-model:4b"], 3)
MISSING = ("", [], 0)

check("all models supported: no question", run(FINE)[:2] == (0, 0))
asked, updates, again, text = run(OLD, "n")
check("too old: names the model and asks, No changes nothing",
      (asked, updates) == (1, 0) and "new-model:4b" in text, repr(text))
check("too old: Yes updates and checks again", run(OLD, "y")[:3] == (1, 1, True))
check("a failed update is not reported as checked", run(OLD, "y", updated=False)[:3] == (1, 1, False))
check("llama.cpp missing: asks too", run(MISSING, "y")[:2] == (1, 1))
check("no console: hint only", run(OLD, "y", tty=False)[:2] == (0, 0))
check("--dry-run: hint only", run(OLD, "y", "--dry-run")[:2] == (0, 0))
check("own llama.cpp: hint only", run(OLD, "y", own="/opt/llama-server")[:2] == (0, 0))
check("still too old after the update: says so, no endless loop",
      run(OLD, "y", "--after-update")[:2] == (0, 0))

sys.exit(h.finish("check_engine"))
