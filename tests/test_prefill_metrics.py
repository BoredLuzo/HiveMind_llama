#!/usr/bin/env python3
"""Prefill-pill regression suite (2026-12-09).

Covers the frontend prompt-processing pill (perf bar + run footer) and the
persisted per-phase prefill timing used by the token-stats panel:

- aggregate_by_model exposes recomputed prompt tok/s (prompt - cached)
- _record_run persists phases_prompt_ms
- the JS helpers render live/round pill text and compute the rate
- source guards keep the heartbeat/usage_meta/footer wiring in place
"""
import json
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import infra.token_stats as ts  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

# ── 1. aggregate_by_model: prefill rate from prompt_ms + recomputed tokens ──
daily = {
    "2026-12-09": {"run_list": [
        {"t": "10:00:00", "tokens": 100, "elapsed_s": 5, "stop_reason": "completed",
         "models": {"coder": "m-prefill"},
         "phases": {"coder": 100},
         "phases_ms": {"coder": 5000},
         "phases_gen_ms": {"coder": 3000},
         "phases_e2e_ms": {"coder": 5000},
         "phases_prompt": {"coder": 1000},
         "phases_cached": {"coder": 600},
         "phases_prompt_ms": {"coder": 2000},
         "prompt_tokens": 1000, "cached_tokens": 600, "requests": 1},
    ]},
}
rows = ts.aggregate_by_model(daily)
row = next((r for r in rows if r["model"] == "m-prefill"), {})
check("prefill tokens exclude cached prompt tokens",
      row.get("prefill_tokens") == 400, f"({row.get('prefill_tokens')})")
check("prefill seconds come from phases_prompt_ms",
      abs(float(row.get("prefill_seconds") or 0) - 2.0) < 0.001,
      f"({row.get('prefill_seconds')})")
check("prefill_tps = recomputed / prefill seconds (400 / 2 s = 200)",
      abs(float(row.get("prefill_tps") or 0) - 200.0) < 0.05,
      f"({row.get('prefill_tps')})")
check("decode tps stays untouched (100 / 3 s = 33.3)",
      abs(float(row.get("tps") or 0) - 33.3) < 0.2, f"({row.get('tps')})")
check("cached-only prompt reports no bogus prefill rate",
      not any(r.get("prefill_tps") for r in ts.aggregate_by_model(
          {"2026-12-09": {"run_list": [
              {"t": "10:05:00", "tokens": 10, "elapsed_s": 2,
               "stop_reason": "completed", "models": {"coder": "m-cached"},
               "phases": {"coder": 10}, "phases_ms": {"coder": 1000},
               "phases_prompt": {"coder": 500}, "phases_cached": {"coder": 500},
               "phases_prompt_ms": {"coder": 1000}, "requests": 1}]}})))

# ── 2. recorder round-trip: phases_prompt_ms survives the write ────────────
tmp = Path(tempfile.mkdtemp(prefix="hm_prefill_")) / "token_stats.json"
ts.init_token_stats(str(tmp), threading.Lock())
ts._record_run({
    "run_id": "prefill-r1", "tokens": 300, "elapsed_s": 12.5,
    "stop_reason": "completed", "models": {"coder": "m-prefill"},
    "phases": {"coder": 300}, "phases_ms": {"coder": 5000},
    "phases_gen_ms": {"coder": 3000}, "phases_e2e_ms": {"coder": 5000},
    "phases_prompt": {"coder": 1000}, "phases_cached": {"coder": 400},
    "phases_prompt_ms": {"coder": 2000},
    "prompt_tokens": 1000, "cached_tokens": 400, "requests": 1,
})
_doc = json.loads(tmp.read_text(encoding="utf-8"))
_rec = next(iter(_doc["daily"].values()))["run_list"][0]
check("phases_prompt_ms persisted in token_stats.json",
      _rec.get("phases_prompt_ms") == {"coder": 2000},
      f"({_rec.get('phases_prompt_ms')})")

check("phases_prefill_tokens persisted (empty map for callers without it)",
      _rec.get("phases_prefill_tokens") == {}, f"({_rec.get('phases_prefill_tokens')})")

# ── 2b. exact pairing: phases_prefill_tokens wins over ledger prompt-cached ─
# A critic round books its prompt time into the coder pot (coder_loop) but its
# tokens under the ledger key "critic": the old formula divided coder-only
# tokens by coder+critic time. phases_prefill_tokens pairs them.
_paired = ts.aggregate_by_model({"2026-12-09": {"run_list": [
    {"t": "11:00:00", "tokens": 100, "elapsed_s": 5, "stop_reason": "completed",
     "models": {"coder": "m-pair"}, "phases": {"coder": 100},
     "phases_gen_ms": {"coder": 3000},
     "phases_prompt": {"coder": 1000, "critic": 600},
     "phases_cached": {"coder": 600, "critic": 0},
     "phases_prompt_ms": {"coder": 5000},
     "phases_prefill_tokens": {"coder": 1000},
     "requests": 2}]}})
_prow = next((r for r in _paired if r["model"] == "m-pair"), {})
check("paired prefill uses phases_prefill_tokens (1000 / 5 s = 200)",
      abs(float(_prow.get("prefill_tps") or 0) - 200.0) < 0.05, f"({_prow.get('prefill_tps')})")
_legacy = ts.aggregate_by_model({"2026-12-09": {"run_list": [
    {"t": "11:05:00", "tokens": 100, "elapsed_s": 5, "stop_reason": "completed",
     "models": {"direct": "m-legacy"}, "phases": {"direct": 100},
     "phases_gen_ms": {"direct": 3000}, "phases_prompt_ms": {"direct": 2000},
     "prompt_tokens": 900, "cached_tokens": 500, "requests": 1}]}})
_lrow = next((r for r in _legacy if r["model"] == "m-legacy"), {})
check("legacy record (no phases_prefill_tokens) falls back to run prompt - cached",
      abs(float(_lrow.get("prefill_tps") or 0) - 200.0) < 0.05, f"({_lrow.get('prefill_tps')})")

# ── 2c. PhaseTimer: prompt_n pairs with prompt_ms; skip/end keep counters ───
from infra.phase_timer import PhaseTimer  # noqa: E402

_pt = PhaseTimer()
_pt.start("coder_loop")
_pt.add_real("coder_loop", 50, 1000.0, e2e_ms=3000.0, prompt_ms=2000.0, prompt_n=400)
_pt.add_real("coder_loop", 50, 1000.0, e2e_ms=1000.0, prompt_ms=0.0, prompt_n=900)
_snap = _pt.snapshot()
check("prompt_n is only booked with a positive prompt_ms",
      _snap["coder_loop"]["prompt_n"] == 400 and _snap["total"]["prompt_n"] == 400,
      f"({_snap['coder_loop'].get('prompt_n')})")
_pt.skip("coder_loop", status="aborted")
_snap = _pt.snapshot()
check("skip() on a phase that ran ends it and keeps its timings",
      _snap["coder_loop"]["status"] == "aborted"
      and _snap["coder_loop"]["real_tokens"] == 100
      and _snap["coder_loop"]["gen_s"] == 2.0
      and _snap["coder_loop"]["prompt_s"] == 2.0
      and _snap["coder_loop"]["duration_s"] is not None,
      f"({_snap['coder_loop']})")
_pt2 = PhaseTimer()
_pt2.add_real("coder_loop", 10, 500.0, prompt_ms=100.0, prompt_n=50)
_pt2.end("coder_loop", status="aborted")
_s2 = _pt2.snapshot()["coder_loop"]
check("end() after add_real-only booking keeps counters",
      _s2["real_tokens"] == 10 and _s2["prompt_n"] == 50 and _s2["status"] == "aborted",
      f"({_s2})")
_pt3 = PhaseTimer()
_pt3.skip("soft_planner")
check("skip() on a never-run phase still marks it skipped",
      _pt3.snapshot()["soft_planner"]["status"] == "skipped")
_pt4 = PhaseTimer()
_pt4.start("coder_loop")
_pt4.add_real("coder_loop", 5, 100.0, prompt_ms=200.0, prompt_n=20)
_pt4.start("coder_loop")
check("start() restart keeps prompt_n",
      _pt4.snapshot()["coder_loop"]["prompt_n"] == 20)

# ── 3. source guards: wiring stays in place ────────────────────────────────
_transport = (ROOT / "static" / "js" / "stream_transport.js").read_text(encoding="utf-8")
_handlers = (ROOT / "static" / "js" / "stream_handlers.js").read_text(encoding="utf-8")
_chats = (ROOT / "static" / "js" / "chats_history.js").read_text(encoding="utf-8")
_panel = (ROOT / "static" / "js" / "panels_token_stats.js").read_text(encoding="utf-8")
_chat_run = (ROOT / "core" / "chat_run.py").read_text(encoding="utf-8")
_token_stats = (ROOT / "infra" / "token_stats.py").read_text(encoding="utf-8")

check("perf bar builds the prefill pill",
      'id="pbb-prefill"' in _transport and "prefill: --" in _transport)
check("perf render uses the prefill helper",
      "_prefillPillText(S.perfPrefillLive, S.perfPrefillTps, S.perfPrefillMs)" in _transport)
check("done event consumes PhaseTimer total.prompt_s",
      "_ptTot.prompt_s" in _transport and "S.perfPrefillLive = null" in _transport)
check("heartbeat feeds the live prefill state",
      "S.perfPrefillLive = {progress:" in _handlers)
check("usage_meta computes recomputed prompt tokens",
      "Math.max(0, _pfPt - _pfCt)" in _handlers and "_prefillTps(_pfRec, _pfPms)" in _handlers)
check("run stats persist prefill_tps/prefill_s",
      "prefill_tps:" in _handlers and "prefill_s:" in _handlers)
check("footer tooltip shows prefill rate and time",
      "stats.prefill_tps" in _chats and "prefill ' +" in _chats)
check("chat_run records phases_prompt_ms",
      "_phases_prompt_ms" in _chat_run and '"phases_prompt_ms": _phases_prompt_ms' in _chat_run)
check("chat_run books prompt_n with prompt_ms and records phases_prefill_tokens",
      "prompt_n=max(0," in _chat_run
      and '"phases_prefill_tokens": _phases_prefill_tokens' in _chat_run)
check("done rate prefers PhaseTimer total prompt_n / prompt_s",
      "_ptTot.prompt_n" in _transport and "S.runRecomputedTokens" in _transport
      and "d.prompt_tokens_total" not in _transport)
_duo = (ROOT / "core" / "duo_runner.py").read_text(encoding="utf-8")
check("duo abort/timeout/error paths END coder_loop instead of skipping it",
      'phase_timer.skip("coder_loop")' not in _duo
      and _duo.count('phase_timer.end("coder_loop"') >= 3)
check("token stats stores and aggregates prefill",
      '"phases_prompt_ms": dict(run_record.get("phases_prompt_ms") or {})' in _token_stats
      and 'row["prefill_tps"]' in _token_stats)
check("token stats panel renders a prefill column",
      "prefillTimed" in _panel and "f.prefillTps" in _panel and ">prefill<" in _panel.replace(
          "<span style=\"flex:0 0 68px;text-align:right\">prefill</span>", ">prefill<"))

# ── 4. JS behavior: helper text/rate (Node VM) ─────────────────────────────
_node = shutil.which("node")
if _node:
    _runner = Path(tempfile.mkdtemp(prefix="hm_prefill_js_")) / "runner.js"
    _runner.write_text(r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[2], 'utf8');
const start = src.indexOf('// PREFILL-PILL (2026-12-09): prompt-processing rate.');
const end = src.indexOf('function _perfRender(finalized)');
if (start < 0 || end <= start) {
  console.error('prefill helpers not found');
  process.exit(5);
}
const sandbox = {window: {}, console: console, S: {}};
vm.createContext(sandbox);
vm.runInContext(src.slice(start, end), sandbox, {filename: 'prefill_helpers.js'});
function eq(actual, want, label) {
  if (actual !== want) {
    console.error(label + ': got ' + JSON.stringify(actual) + ', want ' + JSON.stringify(want));
    process.exit(3);
  }
}
eq(sandbox._prefillPillText({tps: 185, progress: 0.45}, 0, 0),
   'prefill: 185 t/s (45%)', 'live pill');
eq(sandbox._prefillPillText(null, 192, 14200),
   'prefill: 192 t/s \u00b7 14.2s', 'round pill');
eq(sandbox._prefillPillText(null, 0, 0), 'prefill: --', 'empty pill');
if (Math.abs(sandbox._prefillTps(400, 2000) - 200) > 1e-9) {
  console.error('prefill tps: ' + sandbox._prefillTps(400, 2000));
  process.exit(4);
}
console.log('ok');
""", encoding="utf-8")
    _res = subprocess.run([_node, str(_runner), str(ROOT / "static" / "js" / "stream_transport.js")],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    check("node: prefill helper text + rate math", _res.returncode == 0,
          (_res.stderr or _res.stdout or "").strip()[:160])
    for _rel in ("stream_transport.js", "stream_handlers.js",
                 "chats_history.js", "panels_token_stats.js"):
        _chk = subprocess.run([_node, "--check", str(ROOT / "static" / "js" / _rel)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        check(f"node --check {_rel}", _chk.returncode == 0,
              (_chk.stderr or "").strip()[:120])
else:
    h.skip("node: prefill helper text + rate math", "node not installed")
    for _rel in ("stream_transport.js", "stream_handlers.js",
                 "chats_history.js", "panels_token_stats.js"):
        h.skip(f"node --check {_rel}", "node not installed")

sys.exit(h.finish("prefill_metrics"))
