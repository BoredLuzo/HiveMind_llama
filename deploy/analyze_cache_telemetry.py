# -*- coding: utf-8 -*-
"""Analyze HiveMind round telemetry (`logs/telemetry/*.jsonl`) for KV-cache health.

Separates normal new-run cold starts from intra-run cache misses so harness
prefix mutations (`fdi < prev_n`, `tools_schema_changed`, bloat compressions)
are clearly distinguished from engine-side cache drops (`tail_append_cached_0`,
`post_compress_second_miss`).

Usage:
    python deploy/analyze_cache_telemetry.py [telemetry_dir] [--since YYYYMMDD]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def analyze_files(files: list[Path]) -> dict[str, Any]:
    """Return structured per-model and intra-run root-cause KV-cache stats."""
    buckets: dict[str, dict[str, float | int]] = {}
    by_model: dict[str, dict[str, float | int]] = {}
    bloat_compressions: list[dict[str, Any]] = []
    engine_drops: list[dict[str, Any]] = []
    new_runs = {"count": 0, "prefill_ms": 0.0}
    intra_total = {"count": 0, "prefill_ms": 0.0}

    for path in files:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        prev: dict[str, Any] | None = None
        prev_was_compress = False
        for raw in lines:
            raw = raw.strip()
            if not raw:
                continue
            try:
                r = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(r, dict) or (r.get("phase") != "coder" and "first_diff_idx" not in r):
                continue

            pt = int(r.get("prompt_tokens") or 0)
            ct = int(r.get("cached_tokens") or 0)
            pms = float(r.get("prompt_ms") or 0.0)
            gms = float(r.get("gen_ms") or 0.0)
            pn = int(r.get("prompt_n") or 0)
            fdi = r.get("first_diff_idx")
            nmsg = int(r.get("n_messages") or 0)
            cid = r.get("compression_id")
            tsc = r.get("tools_schema_chars")
            model = str(r.get("model") or "?")

            mrec = by_model.setdefault(
                model, {"rounds": 0, "prefill_ms": 0.0, "gen_ms": 0.0, "pt": 0, "ct": 0, "pn": 0}
            )
            mrec["rounds"] += 1
            mrec["prefill_ms"] += pms
            mrec["gen_ms"] += gms
            mrec["pt"] += pt
            mrec["ct"] += ct
            mrec["pn"] += pn

            prev_n = int(prev.get("n_messages") or 0) if prev else 0
            is_new_run = (
                prev is None
                or fdi == -1
                or (nmsg <= 5 and prev_n > nmsg + 2 and cid == prev.get("compression_id"))
            )
            if is_new_run or prev is None:
                new_runs["count"] += 1
                new_runs["prefill_ms"] += pms
                prev = r
                prev_was_compress = False
                continue

            intra_total["count"] += 1
            intra_total["prefill_ms"] += pms
            prev_pt = int(prev.get("prompt_tokens") or 0)
            prev_cid = prev.get("compression_id")
            prev_tsc = prev.get("tools_schema_chars")
            prev_port = prev.get("port")

            if prev_port != r.get("port"):
                cat = "port_switch"
            elif prev_cid != cid:
                cat = "compression_round"
                if prev_pt > 0 and pt >= prev_pt:
                    bloat_compressions.append({
                        "file": path.name, "ts": r.get("ts"), "model": model,
                        "pt_before": prev_pt, "pt_after": pt, "n_before": prev_n, "n_after": nmsg,
                    })
            elif prev_was_compress and pt > 4000 and ct < prev_pt * 0.85:
                cat = "post_compress_second_miss"
                engine_drops.append({
                    "file": path.name, "ts": r.get("ts"), "model": model, "kind": cat,
                    "prev_pt": prev_pt, "pt": pt, "ct": ct, "fdi": fdi,
                })
            elif prev_tsc != tsc:
                cat = "tools_schema_changed"
            elif fdi is not None and fdi < prev_n:
                cat = "system_msg_mutated" if fdi == 0 else "mid_prefix_mutated"
            elif pt > 4000 and ct == 0 and pn > 4000:
                cat = "tail_append_cached_0"
                engine_drops.append({
                    "file": path.name, "ts": r.get("ts"), "model": model, "kind": cat,
                    "prev_pt": prev_pt, "pt": pt, "ct": ct, "fdi": fdi,
                })
            elif pt > 4000 and ct < prev_pt * 0.85 and pn > 2000:
                cat = "tail_append_unexpected_drop"
                engine_drops.append({
                    "file": path.name, "ts": r.get("ts"), "model": model, "kind": cat,
                    "prev_pt": prev_pt, "pt": pt, "ct": ct, "fdi": fdi,
                })
            else:
                cat = "healthy_cache_reuse"

            brec = buckets.setdefault(cat, {"rounds": 0, "prefill_ms": 0.0, "prompt_n": 0})
            brec["rounds"] += 1
            brec["prefill_ms"] += pms
            brec["prompt_n"] += pn
            prev_was_compress = (prev_cid != cid)
            prev = r

    return {
        "files": len(files),
        "new_runs": new_runs,
        "intra_total": intra_total,
        "buckets": buckets,
        "by_model": by_model,
        "bloat_compressions": bloat_compressions,
        "engine_drops": engine_drops,
    }


def format_report(summary: dict[str, Any]) -> str:
    lines: list[str] = []
    nr = summary["new_runs"]
    it = summary["intra_total"]
    lines.append(f"Telemetry files: {summary['files']}")
    lines.append(f"Cold starts (new runs): {nr['count']} rounds | prefill={nr['prefill_ms'] / 1000:.1f}s")
    lines.append(f"Intra-run rounds:       {it['count']} rounds | prefill={it['prefill_ms'] / 1000:.1f}s")

    lines.append("\nIntra-run prefill by root cause:")
    total_ms = max(1.0, float(it["prefill_ms"]))
    for cat, rec in sorted(summary["buckets"].items(), key=lambda kv: kv[1]["prefill_ms"], reverse=True):
        pct = 100.0 * float(rec["prefill_ms"]) / total_ms
        lines.append(
            f"  {cat:28s}  n={int(rec['rounds']):4d}  "
            f"prefill={float(rec['prefill_ms']) / 1000:7.1f}s ({pct:5.1f}%)  "
            f"prompt_n={int(rec['prompt_n'])}"
        )

    lines.append("\nPer-model cache reuse:")
    for model, rec in sorted(summary["by_model"].items(), key=lambda kv: kv[1]["prefill_ms"], reverse=True):
        reuse = 100.0 * int(rec["ct"]) / max(1, int(rec["pt"]))
        avg_pn = int(rec["pn"]) / max(1, int(rec["rounds"]))
        lines.append(
            f"  {model:30s}  n={int(rec['rounds']):4d}  reuse={reuse:5.1f}%  "
            f"avg_pn={avg_pn:6.0f}  prefill={float(rec['prefill_ms']) / 1000:7.1f}s  "
            f"gen={float(rec['gen_ms']) / 1000:7.1f}s"
        )

    if summary["bloat_compressions"]:
        lines.append(f"\nBloat compressions (pt_after >= pt_before): {len(summary['bloat_compressions'])}")
        for item in summary["bloat_compressions"][-5:]:
            lines.append(
                f"  {item['ts']} {item['model']} pt:{item['pt_before']}->{item['pt_after']} "
                f"n:{item['n_before']}->{item['n_after']}"
            )
    if summary["engine_drops"]:
        lines.append(f"\nUnexpected tail-append / post-compress cache drops: {len(summary['engine_drops'])}")
        for item in summary["engine_drops"][-5:]:
            lines.append(
                f"  {item['ts']} {item['model']} [{item['kind']}] "
                f"prev_pt={item['prev_pt']} pt={item['pt']} ct={item['ct']} fdi={item['fdi']}"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze HiveMind KV-cache telemetry JSONL logs.")
    default_dir = Path(__file__).resolve().parent.parent / "logs" / "telemetry"
    parser.add_argument("telemetry_dir", nargs="?", default=str(default_dir),
                        help="Path to logs/telemetry directory")
    parser.add_argument("--since", default="", help="Only include files with name >= YYYYMMDD")
    args = parser.parse_args(argv)

    tdir = Path(args.telemetry_dir)
    if not tdir.is_dir():
        print(f"Telemetry directory not found: {tdir}", file=sys.stderr)
        return 1
    files = sorted(p for p in tdir.glob("*.jsonl") if not args.since or p.name >= args.since)
    summary = analyze_files(files)
    print(format_report(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
