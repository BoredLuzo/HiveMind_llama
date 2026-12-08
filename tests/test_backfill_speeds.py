# -*- coding: utf-8 -*-
"""Behavior tests for deploy/backfill_speeds.py (pure-decode metrics backfill).

Covers the edges the happy path in test_deep_audit_fixes.py leaves out:
  1. telemetry JSONL parsing: malformed lines, blanks, non-dicts, non-coder
     phases and incomplete records are skipped WITHOUT aborting the file.
  2. llama-server log merging: eval-line regex, the 32-token floor, the
     plausibility ceiling, the archive directory, and logs without a model tag.
  3. _model_tag / _tag_map: quoted and bare --model paths, mmproj/drafter
     exclusion, case-insensitive stem fallback, missing or non-dict models.json.
  4. backfill idempotency: already-backfilled runs are never touched again and a
     second pass reports 0 with the file bytes unchanged.
  5. run selection: runs outside the telemetry window or without coder tokens
     stay untouched; exact decode / end-to-end milliseconds are derived.
  6. atomic write: the stats file is replaced in one step, no *.tmp.* file is
     left behind, unrelated top-level keys survive; --dry-run writes nothing.
  7. write_speeds / main(): median speeds merge into an existing document,
     the CLI exits 1 without usable input and 0 on a dry run.

Offline: every path is a temp directory, the repo's own logs/ and
token_stats.json are never read or written.

Run: python tests/test_backfill_speeds.py
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import deploy.backfill_speeds as bfs  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


def _tel(ts: str, model: str, ct: int, *, dtps: float = 50.0, gen_ms: float = 14000.0,
         prompt_ms: float = 4000.0, e2e_ms: float = 16000.0, phase: str = "coder") -> str:
    return json.dumps({"ts": ts, "phase": phase, "model": model, "completion_tokens": ct,
                       "decode_tps": dtps, "gen_ms": gen_ms, "prompt_ms": prompt_ms,
                       "e2e_ms": e2e_ms})


# ── 1. telemetry JSONL parsing ──────────────────────────────────────────────
with tempfile.TemporaryDirectory(prefix="hm_bfs_tel_") as _td:
    _logs = Path(_td) / "logs"
    _tel_dir = _logs / "telemetry"
    _tel_dir.mkdir(parents=True)
    (_tel_dir / "20261207-a.jsonl").write_text("\n".join([
        _tel("2026-12-07 21:10:00", "model-a", 500),
        "{this is not json",
        "",
        "[1, 2, 3]",
        _tel("2026-12-07 21:11:00", "model-a", 900, phase="planner"),
        _tel("2026-12-07 21:12:00", "", 900),
        _tel("2026-12-07 21:13:00", "model-b", 0),
        _tel("2026-12-07 21:14:00", "model-b", 700),
        "null",
    ]) + "\n", encoding="utf-8")
    (_tel_dir / "notes.txt").write_text("ignored: not a jsonl file", encoding="utf-8")

    _rounds = bfs.collect_telemetry_rounds(_logs)
    check("1a malformed / blank / non-dict JSONL lines are skipped, later lines still parsed",
          [r["model"] for r in _rounds] == ["model-a", "model-b"],
          f"models={[r['model'] for r in _rounds]}")
    _r0 = _rounds[0] if _rounds else {}
    check("1b a telemetry round carries ts, model, token count and the three timings",
          _r0.get("model") == "model-a" and _r0.get("ct") == 500
          and isinstance(_r0.get("ts"), float) and _r0.get("decode_tps") == 50.0
          and _r0.get("gen_ms") == 14000.0 and _r0.get("prompt_ms") == 4000.0
          and _r0.get("e2e_ms") == 16000.0, f"round={_r0}")
    check("1c non-coder phases, empty models and zero-token rounds are dropped",
          all(r["model"] in ("model-a", "model-b") and r["ct"] > 0 for r in _rounds))

    check("1d a log dir without a telemetry directory yields no rounds",
          bfs.collect_telemetry_rounds(Path(_td) / "elsewhere") == [])


# ── 2. llama-server log merging ─────────────────────────────────────────────
_EVAL_OK = ("srv  pub  print_timing: eval time = 37172.26 ms / 874 tokens "
            "(42.58 ms per token, 23.49 tokens per second)")
_EVAL_SMALL = "eval time = 1000.00 ms / 10 tokens (100.00 ms per token, 10.00 tokens per second)"
_EVAL_BOGUS = "eval time = 1000.00 ms / 500 tokens (2.00 ms per token, 9999.00 tokens per second)"
_EVAL_NO_MATCH = "eval time = 1000.00 ms / 900 tokens with no rate at all"

with tempfile.TemporaryDirectory(prefix="hm_bfs_log_") as _td:
    _logs = Path(_td) / "logs"
    (_logs / "archive").mkdir(parents=True)
    (_logs / "llama_server_8081.log").write_text("\n".join([
        'INFO: launching: C:\\llama\\llama-server.exe --model "C:\\models\\Qwen3.5-4B-Q4_K_M.gguf" --port 8081',
        _EVAL_OK, _EVAL_SMALL, _EVAL_BOGUS, _EVAL_NO_MATCH,
    ]) + "\n", encoding="utf-8")
    (_logs / "archive" / "llama_server_8082.log").write_text("\n".join([
        "INFO: launching: /opt/llama/llama-server --model /opt/models/other-model-Q8_0.gguf --port 8082",
        _EVAL_OK, _EVAL_OK,
    ]) + "\n", encoding="utf-8")
    (_logs / "llama_server_8083.log").write_text(
        "INFO: launching: llama-server --port 8083\n" + _EVAL_OK + "\n", encoding="utf-8")
    (_logs / "llama_server_8084.log").write_text("\n".join([
        "INFO: starting something-else --model C:\\models\\no-server-tag.gguf",
        _EVAL_OK,
    ]) + "\n", encoding="utf-8")
    (_logs / "unrelated.log").write_text(_EVAL_OK + "\n", encoding="utf-8")

    _samples = bfs.collect(_logs)
    check("2a quoted --model path yields the GGUF stem with the plausible eval sample",
          _samples.get("Qwen3.5-4B-Q4_K_M") == [23.49], f"samples={_samples}")
    check("2b eval lines below the 32-token floor or above the rate ceiling are dropped",
          len(_samples.get("Qwen3.5-4B-Q4_K_M", [])) == 1)
    check("2c archived logs are merged under their own model stem",
          _samples.get("other-model-Q8_0") == [23.49, 23.49])
    check("2d logs without a model tag, without llama-server on the command line, "
          "or outside the naming scheme contribute nothing",
          "no-server-tag" not in _samples and len(_samples) == 2, f"samples={sorted(_samples)}")

    check("2e _model_tag reads a bare (unquoted) model path",
          bfs._model_tag(_logs / "archive" / "llama_server_8082.log") == "other-model-Q8_0")
    check("2f _model_tag ignores --model lines that are not the llama-server command line",
          bfs._model_tag(_logs / "llama_server_8084.log") is None)
    check("2g _model_tag returns None for a log without --model and for a missing file",
          bfs._model_tag(_logs / "llama_server_8083.log") is None
          and bfs._model_tag(_logs / "does-not-exist.log") is None)
    check("2h an empty log dir collects no samples", bfs.collect(Path(_td) / "none") == {})


# ── 3. _tag_map ─────────────────────────────────────────────────────────────
with tempfile.TemporaryDirectory(prefix="hm_bfs_tag_") as _td:
    _td = Path(_td)
    _mj = _td / "models.json"
    _mj.write_text(json.dumps({
        "qwen3.5:4b": "models/Qwen3.5-4B-Q4_K_M.gguf",
        "qwen3.5:4b-mtp": "models/Qwen3.5-4B-Q4_K_M-mtp.gguf",
        "qwen3.5:4b_mmproj": "models/mmproj-Qwen3.5.gguf",
        "qwen3.5:4b_drafter": "models/draft-Qwen3.5.gguf",
    }), encoding="utf-8")
    _tags = bfs._tag_map(_mj)
    check("3a GGUF stems map to their canonical model tag (exact and lower-case key)",
          _tags.get("Qwen3.5-4B-Q4_K_M") == "qwen3.5:4b"
          and _tags.get("qwen3.5-4b-q4_k_m") == "qwen3.5:4b"
          and _tags.get("Qwen3.5-4B-Q4_K_M-mtp") == "qwen3.5:4b-mtp")
    check("3b mmproj and drafter entries are never offered as model tags",
          not any(v.endswith(("_mmproj", "_drafter")) for v in _tags.values())
          and "mmproj-Qwen3.5" not in _tags and "draft-Qwen3.5" not in _tags)
    check("3c a missing models.json yields an empty map", bfs._tag_map(_td / "nope.json") == {})
    (_td / "list.json").write_text('["a", "b"]', encoding="utf-8")
    (_td / "broken.json").write_text("{not json", encoding="utf-8")
    check("3d non-dict and unparseable models.json yield an empty map",
          bfs._tag_map(_td / "list.json") == {} and bfs._tag_map(_td / "broken.json") == {})


# ── 4-6. backfill: selection, idempotency, atomic write ─────────────────────
def _stats_doc() -> dict:
    """Four legacy runs on one day; only run A is a backfill candidate."""
    def _run(t: str, coder_tok: int, elapsed: float, **extra) -> dict:
        run = {"t": t, "tokens": coder_tok, "elapsed_s": elapsed, "stop_reason": "completed",
               "mode": "code_duo", "models": {"coder": "model-a"},
               "phases": {"coder": coder_tok}, "phases_ms": {"coder": int(elapsed * 1000)}}
        run.update(extra)
        return run
    return {
        "schema": 3,
        "speeds": {"other": {"tps": 12.5, "samples": 4, "updated": "2026-11-01T00:00:00+00:00"}},
        "daily": {"2026-12-07": {"run_list": [
            # A: ends 21:15:00 after 600 s -> window covers the 21:10:00 round
            _run("21:15:00", 500, 600.0),
            # B: already carries exact decode timings -> must stay byte-identical
            _run("21:16:00", 500, 600.0, phases_gen_ms={"coder": 1}, phases_e2e_ms={"coder": 2}),
            # C: ends hours after the telemetry round -> outside the window
            _run("23:50:00", 500, 60.0),
            # D: no coder tokens recorded -> nothing to scale
            _run("21:15:00", 0, 600.0),
        ]}, "2026-12-06": {"run_list": [_run("10:00:00", 300, 60.0)]}, "2026-12-05": "not-a-dict"},
    }


def _tmp_leftovers(directory: Path) -> list[str]:
    return [p.name for p in directory.iterdir() if ".tmp." in p.name]


with tempfile.TemporaryDirectory(prefix="hm_bfs_run_") as _td:
    _td = Path(_td)
    _logs = _td / "logs"
    (_logs / "telemetry").mkdir(parents=True)
    # 21:10:00: 500 tokens at 50 tok/s decode, 14 s generation, 16 s end-to-end
    (_logs / "telemetry" / "20261207-a.jsonl").write_text(
        _tel("2026-12-07 21:10:00", "model-a", 500) + "\n" + "{broken line\n", encoding="utf-8")
    _stats = _td / "token_stats.json"
    _stats.write_text(json.dumps(_stats_doc(), indent=1), encoding="utf-8")
    _before_bytes = _stats.read_bytes()

    # dry run first: counts the candidate but must not touch the file at all
    _n_dry = bfs.backfill_runs_from_telemetry(_logs, _stats, dry_run=True)
    check("6a --dry-run reports the candidate run and leaves the stats file untouched",
          _n_dry == 1 and _stats.read_bytes() == _before_bytes and _tmp_leftovers(_td) == [])

    _n1 = bfs.backfill_runs_from_telemetry(_logs, _stats)
    _doc = json.loads(_stats.read_text(encoding="utf-8"))
    _runs = _doc["daily"]["2026-12-07"]["run_list"]
    check("4a the first pass backfills exactly the one eligible legacy run", _n1 == 1)
    check("5a exact decode and end-to-end milliseconds derive from the telemetry round "
          "(500 tok at 50 tok/s = 10 s decode, 16 s end-to-end)",
          _runs[0].get("phases_gen_ms") == {"coder": 10000}
          and _runs[0].get("phases_e2e_ms") == {"coder": 16000}, f"run={_runs[0]}")
    check("5b an already-backfilled run keeps its own exact timings",
          _runs[1].get("phases_gen_ms") == {"coder": 1} and _runs[1].get("phases_e2e_ms") == {"coder": 2})
    check("5c runs outside the telemetry window or without coder tokens stay untouched",
          "phases_gen_ms" not in _runs[2] and "phases_gen_ms" not in _runs[3])
    check("5d other days are not backfilled and a non-dict day entry is skipped",
          "phases_gen_ms" not in _doc["daily"]["2026-12-06"]["run_list"][0]
          and _doc["daily"]["2026-12-05"] == "not-a-dict")
    check("6b the atomic replace leaves no temp file and preserves unrelated keys",
          _tmp_leftovers(_td) == [] and _doc.get("schema") == 3
          and _doc["speeds"]["other"]["tps"] == 12.5)

    _after_first = _stats.read_bytes()
    _n2 = bfs.backfill_runs_from_telemetry(_logs, _stats)
    check("4b a second pass is a no-op: 0 runs and the file bytes are unchanged",
          _n2 == 0 and _stats.read_bytes() == _after_first)

    _missing = _td / "absent" / "token_stats.json"
    check("4c a missing stats file reports 0 and is never created",
          bfs.backfill_runs_from_telemetry(_logs, _missing) == 0 and not _missing.exists())
    (_td / "corrupt.json").write_text("{not json", encoding="utf-8")
    check("4d an unparseable stats file reports 0 and stays untouched",
          bfs.backfill_runs_from_telemetry(_logs, _td / "corrupt.json") == 0
          and (_td / "corrupt.json").read_text(encoding="utf-8") == "{not json")
    check("4e without telemetry rounds nothing is backfilled",
          bfs.backfill_runs_from_telemetry(_td / "no-logs", _stats) == 0)

    # decode rate missing -> fall back to generation minus prompt time
    with tempfile.TemporaryDirectory(prefix="hm_bfs_fb_") as _td2:
        _td2 = Path(_td2)
        (_td2 / "logs" / "telemetry").mkdir(parents=True)
        (_td2 / "logs" / "telemetry" / "b.jsonl").write_text(
            _tel("2026-12-07 21:10:00", "model-a", 400, dtps=0.0, gen_ms=20000.0,
                 prompt_ms=5000.0, e2e_ms=0.0) + "\n", encoding="utf-8")
        _st2 = _td2 / "token_stats.json"
        _st2.write_text(json.dumps({"daily": {"2026-12-07": {"run_list": [
            {"t": "21:15:00", "elapsed_s": 600.0, "models": {"coder": "model-a"},
             "phases": {"coder": 400}}]}}}), encoding="utf-8")
        _n3 = bfs.backfill_runs_from_telemetry(_td2 / "logs", _st2)
        _r = json.loads(_st2.read_text(encoding="utf-8"))["daily"]["2026-12-07"]["run_list"][0]
        # 400 tok in (20 s - 5 s) = 15 s -> 26.67 tok/s -> 400 tok take 15 s; e2e = max(15 s, 15 s + 5 s)
        check("5e a round without a decode rate falls back to generation time minus prompt time",
              _n3 == 1 and _r.get("phases_gen_ms") == {"coder": 15000}
              and _r.get("phases_e2e_ms") == {"coder": 20000}, f"run={_r}")


# ── 7. write_speeds and the CLI ─────────────────────────────────────────────
with tempfile.TemporaryDirectory(prefix="hm_bfs_cli_") as _td:
    _td = Path(_td)
    _logs = _td / "logs"
    (_logs / "telemetry").mkdir(parents=True)
    (_logs / "telemetry" / "a.jsonl").write_text(
        _tel("2026-12-07 21:10:00", "Model-A", 500) + "\n"
        + _tel("2026-12-07 21:11:00", "Model-A", 500, dtps=60.0) + "\n"
        + _tel("2026-12-07 21:12:00", "Model-A", 500, dtps=40.0) + "\n", encoding="utf-8")
    (_td / "models.json").write_text(json.dumps({"model-a:tag": "models/model-a.gguf"}), encoding="utf-8")
    _stats = _td / "token_stats.json"
    _stats.write_text(json.dumps({"daily": {"2026-12-07": {"run_list": [
        {"t": "21:20:00", "elapsed_s": 900.0, "models": {"coder": "Model-A"}, "phases": {"coder": 500}}]}}}),
        encoding="utf-8")

    _speeds = bfs.write_speeds({"x": [10.0, 20.0, 30.0], "y": [5.0]}, _stats)
    _doc = json.loads(_stats.read_text(encoding="utf-8"))
    check("7a write_speeds stores the median, the sample count and a timestamp per model",
          _speeds["x"]["tps"] == 20.0 and _speeds["x"]["samples"] == 3
          and _speeds["y"] == {"tps": 5.0, "samples": 1, "updated": _speeds["y"]["updated"]}
          and bool(_speeds["x"]["updated"]))
    check("7b write_speeds merges into the existing document instead of replacing it",
          "daily" in _doc and _doc["speeds"]["x"]["tps"] == 20.0)
    bfs.write_speeds({"z": [1.0]}, _stats)
    _doc = json.loads(_stats.read_text(encoding="utf-8"))
    check("7c earlier speed entries survive a later write",
          set(_doc["speeds"]) == {"x", "y", "z"} and _tmp_leftovers(_td) == [])

    _buf = io.StringIO()
    with redirect_stdout(_buf):
        _rc_none = bfs.main(["--log-dir", str(_td / "empty"), "--stats", str(_td / "never.json")])
    check("7d the CLI exits 1 without usable logs or telemetry and writes no stats file",
          _rc_none == 1 and "no usable logs" in _buf.getvalue() and not (_td / "never.json").exists())

    _stats_before = _stats.read_bytes()
    _buf = io.StringIO()
    with redirect_stdout(_buf):
        _rc_dry = bfs.main(["--dry-run", "--log-dir", str(_logs), "--stats", str(_stats)])
    check("7e --dry-run exits 0, reports the models and the planned backfill, writes nothing",
          _rc_dry == 0 and "tok/s" in _buf.getvalue() and "would backfill 1 historical run" in _buf.getvalue()
          and _stats.read_bytes() == _stats_before)

    _buf = io.StringIO()
    with redirect_stdout(_buf):
        _rc = bfs.main(["--log-dir", str(_logs), "--stats", str(_stats)])
    _doc = json.loads(_stats.read_text(encoding="utf-8"))
    _run = _doc["daily"]["2026-12-07"]["run_list"][0]
    # three rounds of 500 tokens at 50 / 60 / 40 tok/s = 10.0 + 8.333 + 12.5 s for
    # 1500 tokens -> 48.65 tok/s, so the run's 500 coder tokens take 10.278 s;
    # end-to-end every round took 16 s -> 31.25 tok/s -> 16.0 s
    check("7f a real CLI run exits 0, writes the speeds and backfills the legacy run",
          _rc == 0 and "backfilled 1 historical run" in _buf.getvalue()
          and _run.get("phases_gen_ms") == {"coder": 10278}
          and _run.get("phases_e2e_ms") == {"coder": 16000},
          f"gen={_run.get('phases_gen_ms')} e2e={_run.get('phases_e2e_ms')}")
    check("7g the raw telemetry model name is normalised to the models.json tag",
          "model-a:tag" in _doc["speeds"] and "Model-A" not in _doc["speeds"]
          and _doc["speeds"]["model-a:tag"]["samples"] == 3,
          f"speeds={sorted(_doc.get('speeds', {}))}")

sys.exit(h.finish("backfill_speeds"))
