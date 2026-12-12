# -*- coding: utf-8 -*-
"""Thinking in the compressed context (no model, no GPU).

A tool chain sends every step's thinking (reasoning_content) back to the
server. Live 2026-12-12: one step thought for ~120k tokens, the size estimate
did not count it, and the compression re-injected it whole (157k prompt).

Checks:
  - every size check counts thinking (estimate, partial cut)
  - a full compression drops a thinking loop whole, cuts long thinking like
    tool output (the end stays) and leaves short thinking alone
  - the cut is stable: a second compression changes nothing
  - the kept tail stays within its budget even after very long thinking
  - partial compression keeps its tail byte-identical (KV cache)
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from context import compression as C  # noqa: E402
from context.ctx_guard import plan_partial_cut_index  # noqa: E402
from tests._harness import Harness  # noqa: E402
from utils.token import estimate_ctx_tokens  # noqa: E402
from utils.tool import thinking_drift  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

LOOP = "I need to do this. I need to do that. " * 500
_N = ["score", "snake", "food", "grid", "canvas", "timer", "input", "speed", "level", "menu"]
_V = ["update", "check", "fix", "handle", "draw", "reset", "test", "move"]
# a looping model varies its sentences, so no line repeats word for word
VARIED_LOOP = "".join(
    ("Wait, the {n} is wrong. ", "Let me {v} the {n} first. ", "Actually, I should {v} the {n}. ",
     "I need to {v} the {n}. ", "Hmm. ")[(i * 7) % 5].format(n=_N[(i * 3) % 10], v=_V[(i * 5) % 8])
    for i in range(400))
LONG_REAL = "".join(f"Step {i}: cell {i} holds value {i * 7}, so row {i % 13} sums to {i * 3}. "
                    for i in range(2500))
REAL = ("The snake moves one cell per tick. Food spawns on a free cell. "
        "If the head hits the wall the game ends. The score goes up by ten per food. ")


class _NoClient:
    def post(self, *a, **kw):
        raise AssertionError("local_only must not call the model")


def step(i, thinking, tool_out="ok"):
    return [
        {"role": "assistant", "content": "", "reasoning_content": thinking,
         "tool_calls": [{"id": f"c{i}", "type": "function",
                         "function": {"name": "read_file", "arguments": '{"path": "game.js"}'}}]},
        {"role": "tool", "tool_call_id": f"c{i}", "name": "read_file", "content": tool_out},
    ]


def chain(thinkings):
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "Build a snake game"}]
    for i, t in enumerate(thinkings):
        msgs += step(i, t)
    return msgs


# ── size checks count thinking ─────────────────────────────────────────────
_big = [{"role": "assistant", "content": "", "reasoning_content": "x" * 300_000}]
check("the size estimate counts thinking", estimate_ctx_tokens(_big) >= 90_000,
      f"({estimate_ctx_tokens(_big):.0f})")

# One early step thought 300k chars; the partial cut must land after it.
_msgs = chain(["x" * 300_000] + [REAL] * 8)
_cut = plan_partial_cut_index(_msgs, ctx_tokens=200_000, guard_tokens=150_000)
check("the partial cut sees long thinking and condenses that step", _cut >= 3, f"(cut {_cut})")

# ── loop detection, live and on finished blocks ────────────────────────────
check("a varied thinking loop is stopped live", thinking_drift(VARIED_LOOP))
_real = [(ROOT / "index.html").read_text(encoding="utf-8"),
         (ROOT / "context" / "compression.py").read_text(encoding="utf-8"),
         (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), LONG_REAL]
_hits = [i for i, t in enumerate(_real) for e in range(4096, len(t), 1024) if thinking_drift(t[:e])]
check("repetitive markup, code, prose and long reasoning are not stopped", not _hits, str(_hits[:5]))

# ── loops and the cut ──────────────────────────────────────────────────────
_out, _looped, _capped = C._trim_kept_thinking(chain([LOOP, REAL]), 8000)
check("a thinking loop is dropped as a whole block",
      "reasoning_content" not in _out[2] and _looped == 1 and _out[2]["tool_calls"])
_vout, _vlooped, _ = C._trim_kept_thinking(chain(["Plan the game. " + VARIED_LOOP + LONG_REAL[:3000]]), 8000)
check("a varied loop inside a longer block drops the block too",
      "reasoning_content" not in _vout[2] and _vlooped == 1)
check("short thinking without a loop is not changed", _out[4]["reasoning_content"] == REAL)

_mixed = ("".join(f"Cell {i} holds value {i * 7}. " for i in range(200))
          + "Let me check the file. " * 3
          + "".join(f"Row {i} sums to {i * 3}. " for i in range(200)))
_out, _looped, _ = C._trim_kept_thinking(chain([_mixed]), 0)
check("a sentence repeated now and then is no loop", _looped == 0
      and _out[2]["reasoning_content"] == _mixed)

_long = "".join(f"Step {i}: check cell {i} for food. " for i in range(3000)) + "DECISION: write game.js"
_out, _, _capped = C._trim_kept_thinking(chain([_long]), 8000)
_t = _out[2]["reasoning_content"]
check("long thinking keeps its end, like tool output",
      _capped == 1 and _t.endswith("DECISION: write game.js") and len(_t) <= 8000
      and _t.startswith("[thinking cut"), f"({len(_t)} chars)")
_again, _, _capped2 = C._trim_kept_thinking(_out, 8000)
check("a second compression leaves the cut thinking unchanged",
      _capped2 == 0 and _again[2]["reasoning_content"] == _t)

_orig = chain([_long])
C._trim_kept_thinking(_orig, 8000)
check("the live message list is not changed", _orig[2]["reasoning_content"] == _long)


# ── full and partial compression end to end ────────────────────────────────
async def run():
    # five steps that each thought ~120k chars, the newest one too
    msgs = chain([LONG_REAL[:120_000] + " Done planning."] * 5)
    out, _, _ = await C._compress_tool_context(
        msgs, "m:1b", 8199, _NoClient(), "sys", "Build a snake game", [], [],
        keep_recent_msgs=18, local_only=True, tail_tool_max_chars=8000, ctx_tokens=200_000)
    after = estimate_ctx_tokens(out)
    kept = [m.get("reasoning_content", "") for m in out if m.get("role") == "assistant"]
    check("after compression the prompt is small again (< 15% of 200k)",
          after < 30_000, f"({after:.0f} tokens)")
    check("each kept step's thinking is cut to the tool-output cap",
          kept and all(len(t) <= 8000 for t in kept), str([len(t) for t in kept]))

    rule_out, _ = C._compress_rule_based(msgs, target_tokens=30_000,
                                         keep_recent_msgs=12, tail_tool_max_chars=8000)
    check("the rule-based fallback cuts thinking too",
          estimate_ctx_tokens(rule_out) < 30_000, f"({estimate_ctx_tokens(rule_out):.0f} tokens)")

    # partial: the tail from the cut on must stay byte-identical
    pmsgs = chain([REAL * 40] * 12)
    cut = len(pmsgs) - 10
    pout, _, _ = await C._compress_tool_context(
        pmsgs, "m:1b", 8199, _NoClient(), "sys", "Build a snake game", [], [],
        keep_recent_msgs=18, local_only=True, compression_mode="partial", cut_index=cut,
        tail_tool_max_chars=8000, ctx_tokens=200_000)
    check("partial compression keeps its tail byte-identical (KV cache)",
          pout[-10:] == pmsgs[cut:])

asyncio.run(run())
sys.exit(h.finish("thinking_compression"))
