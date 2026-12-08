"""Extract pure-decode speeds per model from llama-server logs and telemetry JSONL,
and backfill exact phases_gen_ms / phases_e2e_ms onto historical runs in token_stats.json.

Usage (from install dir):
    python deploy/backfill_speeds.py [--dry-run] [--log-dir logs] [--stats token_stats.json]

Writes into token_stats.json:
  - "speeds": {tag: {"tps": float, "samples": int, "updated": iso}}
  - historical run_list entries lacking "phases_gen_ms": exact "phases_gen_ms" & "phases_e2e_ms"
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    _reconf = getattr(_s, "reconfigure", None)
    if callable(_reconf):
        try:
            _reconf(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
STATS = ROOT / "token_stats.json"

# 81.50.718.157 I slot print_timing: id  0 | task 14898 | eval time = 37172.26 ms / 874 tokens (42.58 ms per token, 23.49 tokens per second)
_EVAL_RE = re.compile(
    r"eval time\s*=\s*[\d.]+\s*ms\s*/\s*(\d+)\s*tokens\s*\([^)]*?([\d.]+)\s*tokens per second"
)
_CMD_RE = re.compile(r"--model\s+(\"[^\"]+\"|\S+)")


def _write_json_atomic(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _model_tag(logfile: Path) -> str | None:
    """Extract GGUF stem from the llama-server command line at the top of the log."""
    try:
        with io.open(logfile, encoding="utf-8", errors="replace") as fh:
            for _ in range(200):
                line = fh.readline()
                if not line:
                    break
                if "--model" in line and ("llama-server" in line):
                    m = _CMD_RE.search(line)
                    if m:
                        return Path(m.group(1).strip('"')).stem
    except OSError:
        return None
    return None


def _tag_map(models_json: Path | None = None) -> dict[str, str]:
    """GGUF stem -> canonical model tag from models.json."""
    path = models_json or (ROOT / "models.json")
    out: dict[str, str] = {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return out
    if not isinstance(doc, dict):
        return out
    items = [
        (tag, value) for tag, value in doc.items()
        if isinstance(tag, str) and isinstance(value, str)
        and not tag.endswith(("_mmproj", "_drafter"))
    ]
    items.sort(key=lambda kv: ("-mtp" not in kv[0], -len(kv[0]), kv[0]))
    for tag, value in items:
        stem = Path(value).stem
        out.setdefault(stem, tag)
        out.setdefault(stem.lower(), tag)
    return out


def _parse_local_ts(ts_str: str) -> float | None:
    try:
        return datetime.strptime(ts_str.strip(), "%Y-%m-%d %H:%M:%S").timestamp()
    except (ValueError, TypeError):
        return None


def collect_telemetry_rounds(log_dir: Path = LOG_DIR) -> list[dict]:
    """Read per-round coder telemetry entries from logs/telemetry/*.jsonl."""
    tel_dir = log_dir / "telemetry"
    if not tel_dir.is_dir():
        return []
    rounds: list[dict] = []
    for jf in sorted(tel_dir.glob("*.jsonl")):
        try:
            with io.open(jf, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(rec, dict) or rec.get("phase") != "coder":
                        continue
                    ts_val = _parse_local_ts(str(rec.get("ts") or ""))
                    model = str(rec.get("model") or "").strip()
                    ct = int(rec.get("completion_tokens") or 0)
                    if ts_val is None or not model or ct <= 0:
                        continue
                    dtps = float(rec.get("decode_tps") or 0.0)
                    gms = float(rec.get("gen_ms") or 0.0)
                    pms = float(rec.get("prompt_ms") or 0.0)
                    ems = float(rec.get("e2e_ms") or 0.0)
                    rounds.append({
                        "ts": ts_val,
                        "model": model,
                        "ct": ct,
                        "decode_tps": dtps,
                        "gen_ms": gms,
                        "prompt_ms": pms,
                        "e2e_ms": ems,
                    })
        except OSError:
            continue
    return rounds


def collect(log_dir: Path = LOG_DIR) -> dict[str, list[float]]:
    """Returns {model_tag_or_stem: [tok/s, ...]} - pure decode rates only."""
    samples: dict[str, list[float]] = {}
    logfiles = list(log_dir.glob("llama_server_*.log"))
    arch_dir = log_dir / "archive"
    if arch_dir.is_dir():
        logfiles.extend(arch_dir.glob("llama_server_*.log"))
    for logfile in sorted(logfiles):
        tag = _model_tag(logfile)
        if not tag:
            continue
        bucket = samples.setdefault(tag, [])
        try:
            with io.open(logfile, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if "eval time" not in line:
                        continue
                    m = _EVAL_RE.search(line)
                    if not m:
                        continue
                    ntokens, tps = int(m.group(1)), float(m.group(2))
                    if ntokens >= 32 and 0 < tps < 5000:
                        bucket.append(tps)
        except OSError:
            continue
    for rec in collect_telemetry_rounds(log_dir):
        if rec["ct"] >= 16 and 0 < rec["decode_tps"] < 5000:
            samples.setdefault(rec["model"], []).append(rec["decode_tps"])
    return {k: v for k, v in samples.items() if v}


def backfill_runs_from_telemetry(
    log_dir: Path = LOG_DIR,
    stats_path: Path = STATS,
    *,
    dry_run: bool = False,
) -> int:
    """Backfill exact phases_gen_ms & phases_e2e_ms onto legacy runs in token_stats.json."""
    if not stats_path.exists():
        return 0
    rounds = collect_telemetry_rounds(log_dir)
    if not rounds:
        return 0
    try:
        doc = json.loads(stats_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    if not isinstance(doc, dict):
        return 0

    by_model: dict[str, list[dict]] = {}
    for rec in rounds:
        by_model.setdefault(rec["model"], []).append(rec)

    updated = 0
    daily = doc.get("daily") or {}
    for day, entry in daily.items():
        if not isinstance(entry, dict):
            continue
        for run in (entry.get("run_list") or []):
            if not isinstance(run, dict) or run.get("phases_gen_ms"):
                continue
            models = run.get("models") or {}
            phases = run.get("phases") or {}
            coder_model = models.get("coder")
            if isinstance(coder_model, list):
                coder_model = coder_model[0] if coder_model else ""
            coder_tok = int(phases.get("coder") or 0)
            if not coder_model or coder_tok <= 0:
                continue
            cand_rounds = by_model.get(str(coder_model))
            if not cand_rounds:
                continue
            end_ts = _parse_local_ts(f"{day} {run.get('t') or ''}")
            elapsed = float(run.get("elapsed_s") or 0.0)
            if end_ts is None or elapsed <= 0:
                continue
            win_lo = end_ts - elapsed - 5.0
            win_hi = end_ts + 5.0
            ct_sum = 0
            dec_ms_sum = 0.0
            e2e_ms_sum = 0.0
            for rec in cand_rounds:
                if not (win_lo <= rec["ts"] <= win_hi):
                    continue
                ct = rec["ct"]
                dtps = rec["decode_tps"]
                gms = rec["gen_ms"]
                pms = rec["prompt_ms"]
                ems = rec["e2e_ms"]
                if dtps > 0:
                    d_ms = (ct / dtps) * 1000.0
                elif gms > pms > 0:
                    d_ms = max(1.0, gms - pms)
                elif gms > 0:
                    d_ms = gms
                else:
                    continue
                e_ms = ems if ems > 0 else (gms if gms >= d_ms else d_ms + pms)
                ct_sum += ct
                dec_ms_sum += d_ms
                e2e_ms_sum += max(d_ms, e_ms)
            if ct_sum <= 0 or dec_ms_sum <= 0:
                continue
            dec_tps = ct_sum / (dec_ms_sum / 1000.0)
            e2e_tps = ct_sum / (e2e_ms_sum / 1000.0) if e2e_ms_sum > 0 else dec_tps
            run["phases_gen_ms"] = {"coder": int(round((coder_tok / dec_tps) * 1000.0))}
            run["phases_e2e_ms"] = {"coder": int(round((coder_tok / e2e_tps) * 1000.0))}
            updated += 1

    if updated > 0 and not dry_run:
        _write_json_atomic(stats_path, doc)
    return updated


def write_speeds(samples: dict[str, list[float]], stats_path: Path = STATS) -> dict:
    """Write median pure-decode speeds per model into token_stats.json."""
    doc: dict = {}
    if stats_path.exists():
        try:
            doc = json.loads(stats_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            doc = {}
    speeds = doc.setdefault("speeds", {})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for tag, values in samples.items():
        speeds[tag] = {
            "tps": round(statistics.median(values), 1),
            "samples": len(values),
            "updated": now,
        }
    _write_json_atomic(stats_path, doc)
    return speeds


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Backfill pure-decode rates from logs and telemetry")
    ap.add_argument("--dry-run", action="store_true", help="show only, write nothing")
    ap.add_argument("--log-dir", default=str(LOG_DIR))
    ap.add_argument("--stats", default=str(STATS))
    args = ap.parse_args(argv)

    log_dir = Path(args.log_dir)
    stats_path = Path(args.stats)
    samples = collect(log_dir)
    mj_cand = log_dir.parent / "models.json"
    tags = _tag_map(mj_cand if mj_cand.is_file() else None)
    if tags:
        mapped: dict[str, list[float]] = {}
        for stem, values in samples.items():
            for key in (stem, stem.lower()):
                tag = tags.get(key)
                if tag:
                    mapped.setdefault(tag, []).extend(values)
                    break
            else:
                mapped.setdefault(stem, []).extend(values)
        samples = mapped
    if not samples:
        print("no usable logs or telemetry found")
        return 1
    print(f"{len(samples)} models, {sum(len(v) for v in samples.values())} decode samples")
    for tag, values in sorted(samples.items(), key=lambda kv: -statistics.median(kv[1])):
        print(f"  {statistics.median(values):7.1f} tok/s  n={len(values):5d}  {tag[:70]}")
    if args.dry_run:
        n_runs = backfill_runs_from_telemetry(log_dir, stats_path, dry_run=True)
        print(f"would backfill {n_runs} historical run(s) in {stats_path}")
        return 0
    speeds = write_speeds(samples, stats_path)
    n_runs = backfill_runs_from_telemetry(log_dir, stats_path, dry_run=False)
    print(f"wrote {len(speeds)} speed entries and backfilled {n_runs} historical run(s) in {stats_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
