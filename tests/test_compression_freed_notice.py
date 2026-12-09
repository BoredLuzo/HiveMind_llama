# -*- coding: utf-8 -*-
"""Model-facing CONTEXT FREED notice after tool-context compression.

The compression summary header says "previous tool calls compressed", but the
model never learned HOW MUCH was compressed / how much room came back — it
kept re-running searches/reads whose results were already summarized. The
compress cycle now appends a user-role notice with the estimated freed/available
tokens and an explicit no-repeat instruction.

Run: python tests/test_compression_freed_notice.py
Exit 0 = all pass, Exit 1 = failures.
"""
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import duo_compress_cycle as CC  # noqa: E402

from tests._harness import Harness  # noqa: E402

h = Harness(style="results")
check = h.check


def _notice(before, after, ctx):
    return CC.build_context_freed_notice(before, after, ctx)


_n = _notice(58000, 9000, 60000)
check("notice names the freed amount", "~49000 tokens compressed" in _n, _n)
check("notice names the reduction", "84% smaller" in _n and "~58000 -> ~9000" in _n, _n)
check("notice names the free window", "~51000 tokens of the ~60000-token window are free again" in _n, _n)
check("notice forbids repeating summarized searches/reads",
      "Do NOT repeat searches/reads" in _n and "re-read a file only" in _n, _n)

check("no notice when the context did not shrink", _notice(10000, 10000, 60000) == "")
check("no notice when the context grew", _notice(10000, 12000, 60000) == "")
check("no notice without a before estimate", _notice(0, 0, 60000) == "")
check("invalid input degrades to no notice", _notice("x", None, None) == "")

_n_ctx0 = _notice(8000, 2000, 0)
check("no-window variant still reports the freed tokens",
      "~6000 tokens compressed" in _n_ctx0 and "window are free again" not in _n_ctx0,
      _n_ctx0)

# The notice must be appended as a user message at the end of the (possibly
# tool-last) compressed list, merging into a trailing user message.
_msgs_tool = [{"role": "tool", "content": "x"}]
CC._append_or_merge_user_msg(_msgs_tool, _n)
check("notice appended after a tool message",
      len(_msgs_tool) == 2 and _msgs_tool[-1]["role"] == "user"
      and "[CONTEXT FREED]" in _msgs_tool[-1]["content"], repr(_msgs_tool))
_msgs_user = [{"role": "user", "content": "plan pin"}]
CC._append_or_merge_user_msg(_msgs_user, _n)
check("notice merges into a trailing user message (alternation kept)",
      len(_msgs_user) == 1 and "plan pin" in _msgs_user[0]["content"]
      and "[CONTEXT FREED]" in _msgs_user[0]["content"], repr(_msgs_user))

_src = inspect.getsource(CC._duo_compress_cycle)
check("compress cycle builds and appends the notice",
      "build_context_freed_notice(" in _src
      and "_append_or_merge_user_msg(_dtool_msgs, _freed_notice)" in _src)

sys.exit(h.finish("compression_freed_notice"))
