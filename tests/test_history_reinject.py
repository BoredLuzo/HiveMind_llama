# -*- coding: utf-8 -*-
"""Chat history a run sees again (2026-12-13).

A long chat lost its beginning without a trace: the seed kept 40 messages,
a window dropped older turns, and only what was left could be summarized.
A Hive run restarted after a shutdown no longer saw the first prompt that
set its rules. Now:
  - the budget is a share of the running model's context, per mode
    (direct: direct model, agentic: coder), "off" and auto included;
  - the first prompt stays as an anchor, then the newest turns;
  - direct mode summarizes what falls out, the agentic coder gets the
    earlier prompts as a dated block in its goal pin, which survives
    compression;
  - a plain direct request that does not fit the context is fitted;
  - the telemetry names each tool call (no file contents).
"""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

from context.history_window import (  # noqa: E402
    fit_to_context, history_budget, history_pct, pick_turns, prompt_block,
)
from utils.token import estimate_ctx_tokens  # noqa: E402

TS0 = 1765584000000  # ms


def chat(n: int, words_user: int = 60, words_reply: int = 120) -> list:
    out = []
    for k in range(n):
        out.append({"role": "user", "content": f"prompt-{k} " + "rule " * words_user, "ts": TS0 + k * 60000})
        out.append({"role": "assistant", "content": f"reply-{k} " + "done " * words_reply})
    return out


# ── 1. budget per mode ────────────────────────────────────────────────────────
check("auto is 35 % for direct and 10 % for agentic",
      history_pct({}, "direct") == 35 and history_pct({}, "agentic") == 10)
check("off turns the history off", history_budget({"history_reinject_pct_agentic": "off"}, "agentic", 32768) == 0)
check("a set share counts, above 100 counts as 100",
      history_budget({"history_reinject_pct_agentic": 20}, "agentic", 32768) == int(32768 * 0.2)
      and history_pct({"history_reinject_pct_direct": 250}, "direct") == 100)
check("the budget follows the model's context",
      abs(history_budget({}, "agentic", 65536) - 2 * history_budget({}, "agentic", 32768)) <= 2)
check("even 100 % leaves room for the system prompt and the answer",
      history_budget({"history_reinject_pct_direct": 100}, "direct", 32768) == 32768 - 4096)

import core.llm_stream as LS  # noqa: E402

check("a fixed token budget still wins in direct mode",
      LS._history_budget_tokens({"session_history_budget_tokens": 5000}) == 5000)

# ── 2. direct mode: anchor + newest turns ─────────────────────────────────────
h40 = chat(40)
pick = pick_turns(h40, 3000)
kept = pick.anchor + pick.recent
check("the first prompt and its reply stay as anchor",
      [m["content"].split()[0] for m in pick.anchor] == ["prompt-0", "reply-0"])
check("then the newest turns, the newest one last",
      pick.recent and pick.recent[-1]["content"].startswith("reply-39")
      and pick.recent[0]["role"] == "user")
check("the turns in between are left out, none twice, none lost",
      len(pick.dropped) + len(kept) == len(h40) and len(pick.dropped) > 0)
check("the pick stays within the budget",
      estimate_ctx_tokens(kept) <= 3000 + 50, int(estimate_ctx_tokens(kept)))
no_anchor = pick_turns(h40, 3000, anchor=False)
check("without the anchor only the newest turns",
      not no_anchor.anchor and no_anchor.recent[-1]["content"].startswith("reply-39")
      and all(not m["content"].startswith("prompt-0 ") for m in no_anchor.recent))
# a growing chat over the budget: the start of the history moves in steps, not
# with every message (each move makes the engine read the whole prompt again)
starts, fits = [], True
for n in range(20, 60):
    grown = pick_turns(chat(n), 3000)
    starts.append(grown.recent[0]["content"].split()[0])
    size = estimate_ctx_tokens(grown.anchor + grown.recent)
    fits = fits and 3000 * 0.6 <= size <= 3000 + 50
moves = sum(a != b for a, b in zip(starts, starts[1:]))
check("over the budget most new messages keep the start of the history", 0 < moves <= 20, moves)
check("and it stays under the budget without throwing half of it away", fits)
long_last = chat(6) + [{"role": "user", "content": "LAST " + "w " * 3200}, {"role": "assistant", "content": "done"}]
check("the newest exchange is never left out just to fill a step",
      pick_turns(long_last, 2600).recent[0]["content"].startswith("LAST"))
huge = [{"role": "user", "content": "START " + "x " * 20000 + " END"}, {"role": "assistant", "content": "ok"}]
cut = pick_turns(huge, 800)
check("an anchor larger than the budget keeps its start and its end",
      cut.anchor and cut.anchor[0]["content"].startswith("START") and cut.anchor[0]["content"].rstrip().endswith("END")
      and estimate_ctx_tokens(cut.anchor[:1]) <= 800 + 20)
duplex_long_tail = [
    {"role": "user", "content": "hi"},
    {"role": "assistant", "content": "hello"},
    {"role": "user", "content": "explain primes"},
    {"role": "assistant", "content": "PRIME_START " + ("detail " * 1200) + " PRIME_END"},
]
duplex_pick = pick_turns(duplex_long_tail, 1000, anchor=True, anchor_max_tokens=500)
check("with anchor + oversized last reply, newest exchange is trimmed instead of dropped",
      len(duplex_pick.anchor) == 2 and len(duplex_pick.recent) == 2
      and duplex_pick.recent[0]["content"] == "explain primes"
      and "PRIME_START" in duplex_pick.recent[1]["content"]
      and not duplex_pick.dropped)

from core.chat_history_seed import history_turns  # noqa: E402

turns, dropped, marker = history_turns(h40, 3000, {})
check("a marker stands where turns were left out",
      marker == 2 and "left out here" in turns[marker]["content"] and str(len(dropped)) in turns[marker]["content"])
check("history off: no turns", history_turns(h40, 0, {})[0] == [])
short_turns, short_dropped, short_marker = history_turns(chat(3), 3000, {})
check("a short chat fits whole, no marker", len(short_turns) == 6 and not short_dropped and short_marker == -1)

from context.chat import _normalize_seed  # noqa: E402

big_first = [{"role": "user", "content": "FIRST " + "a " * 3000, "ts": TS0},
             {"role": "assistant", "content": "r0 " + "b " * 50}] + chat(5, 400, 400)[0:]
t_big, d_big, m_big = history_turns(big_first, 900, {})
kept_big = _normalize_seed([dict(m) for m in t_big])
check("a large anchor with nothing newer still reaches the prompt with its marker",
      len(kept_big) >= 2 and kept_big[0]["content"].startswith("FIRST")
      and any("left out here" in m["content"] for m in kept_big), [m["role"] for m in t_big])
check("direct turns carry role and content only (no ts in the request)",
      all(set(m) == {"role", "content"} for m in pick.anchor + pick.recent))

# summary of what falls out (direct model faked)
import context.compression as CMP  # noqa: E402

_seen = {}


async def _fake_stream(model, msgs, temp, max_tok, **kw):
    _seen["prompt"] = msgs[0]["content"]
    yield "- the user set rules in prompt-1"


_saved = (CMP._registry_get, CMP._pipeline_chat_stream)
CMP._registry_get, CMP._pipeline_chat_stream = (lambda role: "direct-model"), _fake_stream
CMP._SESSION_SUMMARY_CACHE.clear()
try:
    summ = asyncio.run(CMP.summarize_dropped(pick.dropped, 65536))
finally:
    CMP._registry_get, CMP._pipeline_chat_stream = _saved
check("the left-out turns are summarized, not lost",
      summ and summ["role"] == "user" and "prompt-1" in _seen.get("prompt", "")
      and "rules in prompt-1" in summ["content"] and str(len(pick.dropped)) in summ["content"])

# the summary is made on the direct path, after routing
import core.direct_runner as DR  # noqa: E402
from types import SimpleNamespace as NS  # noqa: E402

_calls = []


async def _fake_summary(dropped, _ctx_tokens):
    _calls.append(len(dropped))
    return {"role": "user", "content": "[CONVERSATION SUMMARY - fake]"}


_saved_sd = CMP.summarize_dropped
CMP.summarize_dropped = _fake_summary
try:
    sess = list(turns)
    run_ctx = NS(pipeline_history_marker=marker, pipeline_history_dropped=dropped,
                 pipeline_sess_msgs=sess, settings={}, registry_get=lambda _r: "m", get_num_ctx=lambda *_a: 8192)
    asyncio.run(DR._summarize_left_out(run_ctx))
    asyncio.run(DR._summarize_left_out(run_ctx))
    off_sess = list(turns)
    off_ctx = NS(pipeline_history_marker=marker, pipeline_history_dropped=dropped,
                 pipeline_sess_msgs=off_sess, settings={"history_summarize_direct": False})
    asyncio.run(DR._summarize_left_out(off_ctx))
finally:
    CMP.summarize_dropped = _saved_sd
check("the direct path puts the summary where the marker stood, once",
      sess[marker]["content"] == "[CONVERSATION SUMMARY - fake]" and _calls == [len(dropped)])
check("with the summary off the marker stays and no model is asked",
      "left out here" in off_sess[marker]["content"] and _calls == [len(dropped)])

# ── 3. agentic: dated block of earlier prompts ───────────────────────────────
blk = prompt_block(h40, 2000)
check("the block marks earlier prompts as earlier instructions",
      blk.startswith("[EARLIER INSTRUCTIONS IN THIS CHAT") and "do not start them over" in blk
      and blk.rstrip().endswith("[END EARLIER INSTRUCTIONS]"))
check("the first prompt comes first, with its date",
      "(1) first prompt of this chat, 2025-12-13" in blk.replace("2025-12-12", "2025-12-13")
      and blk.index("prompt-0 ") < blk.index("prompt-39 "))
check("then the newest prompts, the skipped ones counted",
      "prompt-39 " in blk and "earlier prompts omitted]" in blk and "prompt-5 " not in blk)
check("the block stays within its budget",
      estimate_ctx_tokens([{"role": "user", "content": blk}]) <= 2000 + 120)
roomy = prompt_block(chat(2), 4000)
check("with room to spare the replies come along, shortened",
      "your reply then (shortened)" in roomy and "reply-1 " in roomy)
check("no earlier prompt or history off: no block",
      prompt_block([], 2000) == "" and prompt_block(h40, 0) == "")

# the goal pin carries it through a compression (local, no LLM)
pin = {"role": "user", "content": "[GOAL — this is your fixed objective for this chunk, do not lose track of it]\n"
                                  "continue C2\n\n" + blk}
msgs = [{"role": "system", "content": "sys"}, pin]
for k in range(30):
    msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{k}", "type": "function",
                 "function": {"name": "read_file", "arguments": json.dumps({"path": f"src/f{k}.js"})}}]})
    msgs.append({"role": "tool", "tool_call_id": f"c{k}", "name": "read_file", "content": "code " * 400})
out, _paths, _info = asyncio.run(CMP._compress_tool_context(
    msgs, model="m", port=0, client=None, system_prompt="sys", original_task="continue C2",
    written_files=[], done_tasks=[], goal_pin=pin, keep_recent_msgs=4, local_only=True))
joined = "\n".join(str(m.get("content") or "") for m in out)
check("after a compression the earlier prompts are still there",
      "[EARLIER INSTRUCTIONS IN THIS CHAT" in joined and "prompt-0 " in joined and "prompt-39 " in joined)

# ── 4. a plain direct request that does not fit ──────────────────────────────
base = [{"role": "system", "content": "sys"}] + chat(6) + [{"role": "system", "content": "date"}]
fits = base + [{"role": "user", "content": "short question"}]
same, note0 = fit_to_context(fits, 32768, 2048)
check("a request that fits stays as it is", same == fits and note0 == "")
big = base + [{"role": "user", "content": "BEGIN " + "data " * 12000 + " FINISH"}]
fitted, note = fit_to_context(big, 8192, 1024)
roles = [m["role"] for m in fitted]
check("earlier turns go first, then the message is shortened in the middle",
      "left out" in note and "shortened" in note
      and fitted[-1]["content"].startswith("BEGIN") and fitted[-1]["content"].rstrip().endswith("FINISH"))
check("the fitted request is within the context",
      estimate_ctx_tokens(fitted) <= 8192 - 1024 + 64, int(estimate_ctx_tokens(fitted)))
check("the history never starts with a reply",
      all(not (roles[i] == "assistant" and roles[i - 1] == "system") for i in range(1, len(roles))), roles)

# ── 5. transcript keeps each prompt's time ───────────────────────────────────
import context.chat as CC  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_hist_") as td:
    _orig = CC._read_chat_json
    CC._read_chat_json = lambda cid: {"messages": [
        {"role": "user", "content": "first", "ts": TS0},
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "second", "ts": TS0 + 1000}]}
    try:
        tr = CC.load_chat_transcript("abc", limit=100000)
    finally:
        CC._read_chat_json = _orig
check("the transcript carries when each prompt was sent",
      tr[0].get("ts") == TS0 and tr[2].get("ts") == TS0 + 1000)

# ── 6. telemetry: one record per tool call ───────────────────────────────────
from core.telemetry import call_record  # noqa: E402

rec = call_record("write_file", {"path": "src/a.js", "content": "SECRET-BODY\nline2\n"}, "ok")
check("a write names path and lines, never the content",
      rec == {"tool": "write_file", "path": "src/a.js", "lines": "+3", "ok": True} and "SECRET" not in json.dumps(rec))
check("a commit names its message and file count",
      call_record("git_commit", {"message": "Fix C2, C3", "paths": ["a", "b"]}, "ok")
      == {"tool": "git_commit", "msg": "Fix C2, C3", "files": 2, "ok": True})
check("a command is cut to about 150 chars",
      len(call_record("run_bash", {"command": "x" * 500}, "ok")["cmd"]) <= 150)
check("a test run names its count", call_record("run_tests", {}, "Tests: 195/195 pass")["result"] == "195/195 pass")
check("an unknown tool only says whether it worked",
      call_record("mystery_tool", {"blob": "data"}, "[TOOL_ERROR:X] boom")
      == {"tool": "mystery_tool", "ok": False, "err": "other"})
check("a failed call names its error code, not the message",
      call_record("run_bash", {"command": "x"}, "[TOOL_ERROR:RUN_BASH_TIMEOUT] run_bash: SECRET")
      == {"tool": "run_bash", "cmd": "x", "ok": False, "err": "RUN_BASH_TIMEOUT"})

sys.exit(h.finish("history_reinject"))
