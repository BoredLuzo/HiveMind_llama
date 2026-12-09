


from __future__ import annotations

import time
from typing import Optional


_PHASE_LABELS: dict[str, str] = {
    "pre_explore":  "Pre-Explore",
    "soft_planner": "Planner",
    "coder_loop":   "Coder",
    "direct_chat":  "Direct",
}

# Accumulated per-phase counters. They must survive a restart (start()) and an
# early stop (skip() after the phase already ran), otherwise aborted runs lose
# their decode/e2e/prefill timings in token_stats.
_COUNTER_KEYS: tuple[str, ...] = (
    "output_tokens", "real_tokens", "gen_s", "e2e_s", "prompt_s", "prompt_n",
)


class PhaseTimer:


    def __init__(self) -> None:
        self._phases: dict[str, dict] = {}
        self._order:  list[str]       = []

    # -- Control ------------------------------------------------------------

    def start(self, phase: str) -> None:
        """Starts a phase. Preserves any accumulated token/timing counters if restarted."""
        if phase not in self._order:
            self._order.append(phase)
        _prev = self._phases.get(phase) or {}
        _entry: dict = {
            "start":   time.monotonic(),
            "end":     None,
            "status":  "running",
            "skipped": False,
        }
        for _k in _COUNTER_KEYS:
            if _k in _prev:
                _entry[_k] = _prev[_k]
        self._phases[phase] = _entry

    def end(self, phase: str, status: str = "ok") -> None:


        now = time.monotonic()
        if phase not in self._phases:
            if phase not in self._order:
                self._order.append(phase)
            self._phases[phase] = {
                "start":   now,
                "end":     now,
                "status":  status,
                "skipped": False,
            }
            return
        entry = self._phases[phase]
        if entry["end"] is not None:
            return
        entry["end"]    = now
        entry["status"] = status

    def skip(self, phase: str, status: str = "skipped") -> None:
        """Marks a phase as skipped. A phase that already ran (started or has
        accumulated counters) is ended with `status` instead, so its timings
        are kept."""
        if phase not in self._order:
            self._order.append(phase)
        _now = time.monotonic()
        _prev = self._phases.get(phase)
        if _prev and (_prev.get("start") is not None
                      or any(_k in _prev for _k in _COUNTER_KEYS)):
            if _prev.get("end") is None:
                _prev["end"] = _now
                _prev["status"] = status
            if _prev.get("start") is None:
                _prev["start"] = _prev["end"]
            return
        self._phases[phase] = {
            "start":   _now,
            "end":     _now,
            "status":  "skipped",
            "skipped": True,
        }

    # -- Queries -------------------------------------------------------------

    def is_ended(self, phase: str) -> bool:
        entry = self._phases.get(phase)
        return entry is not None and entry["end"] is not None

    def elapsed(self, phase: str) -> Optional[float]:


        entry = self._phases.get(phase)
        if entry is None:
            return None
        if entry["skipped"]:
            return 0.0
        if entry["end"] is not None:
            return round(entry["end"] - entry["start"], 3)
        if entry["start"] is not None:
            return round(time.monotonic() - entry["start"], 3)
        return None

    # -- Token-Tracking -------------------------------------------------------

    def add_tokens(self, n: int) -> None:
        """Add n output tokens to the currently active (unended) phase."""
        for phase in reversed(self._order):
            ph = self._phases.get(phase)
            if ph and not ph.get("skipped") and ph.get("end") is None:
                ph.setdefault("output_tokens", 0)
                ph["output_tokens"] += n
                return

    def add_real(
        self,
        phase: str,
        tokens: int,
        gen_ms: float = 0.0,
        *,
        e2e_ms: float = 0.0,
        prompt_ms: float = 0.0,
        prompt_n: int = 0,
    ) -> None:
        """Books one LLM call. `prompt_n` (recomputed prompt tokens = prompt -
        cached) is only counted together with a positive `prompt_ms`, so the
        prefill rate prompt_n / prompt_s always pairs tokens with their time."""
        if phase not in self._order:
            self._order.append(phase)
        ph = self._phases.setdefault(phase, {
            "start": None, "end": None, "status": "running", "skipped": False,
        })
        ph.setdefault("real_tokens", 0)
        ph.setdefault("gen_s", 0.0)
        ph.setdefault("e2e_s", 0.0)
        ph.setdefault("prompt_s", 0.0)
        ph.setdefault("prompt_n", 0)
        ph["real_tokens"] += int(tokens or 0)
        _gms = float(gen_ms or 0.0)
        _ems = float(e2e_ms or 0.0) or _gms
        _pms = float(prompt_ms or 0.0)
        ph["gen_s"] += _gms / 1000.0
        ph["e2e_s"] += _ems / 1000.0
        if _pms > 0:
            ph["prompt_s"] += _pms / 1000.0
            ph["prompt_n"] += max(0, int(prompt_n or 0))

    # -- Output ---------------------------------------------------------------

    def snapshot(self) -> dict:
        """
        Serializable dict of all phases + the "total" aggregate.
        Backward compatible with server.py (_collect_done_metrics).

        Example:
        {
          "pre_explore":  {"duration_s": 8.2,   "status": "ok"},
          "soft_planner": {"duration_s": 42.1,  "status": "timeout"},
          "coder_loop":   {"duration_s": 185.0, "status": "completed"},
          "total":        {"duration_s": 235.3, "status": "aggregated"},
        }
        """
        out: dict = {}
        for phase in self._order:
            entry = self._phases[phase]
            if entry["skipped"]:
                duration = 0.0
            elif entry["end"] is not None and entry["start"] is not None:
                duration = round(entry["end"] - entry["start"], 2)
            else:
                duration = None
            out[phase] = {
                "duration_s": duration,
                "status":     entry["status"],
                "output_tokens": entry.get("output_tokens", 0),
                "real_tokens":   entry.get("real_tokens", 0),
                "gen_s":         round(entry.get("gen_s", 0.0), 2),
                "e2e_s":         round(entry.get("e2e_s", 0.0), 2),
                "prompt_s":      round(entry.get("prompt_s", 0.0), 2),
                "prompt_n":      int(entry.get("prompt_n", 0)),
            }

        total_s = sum(
            v["duration_s"] for v in out.values()
            if v["duration_s"] is not None
        )
        total_gen_s = round(sum(v["gen_s"] for v in out.values()), 2)
        total_e2e_s = round(sum(v["e2e_s"] for v in out.values()), 2)
        total_prompt_s = round(sum(v["prompt_s"] for v in out.values()), 2)
        total_real = sum(int(v["real_tokens"]) for v in out.values())
        total_prompt_n = sum(int(v["prompt_n"]) for v in out.values())
        out["total"] = {
            "duration_s": round(total_s, 2),
            "status":     "aggregated",
            "gen_s":      total_gen_s,
            "e2e_s":      total_e2e_s,
            "prompt_s":   total_prompt_s,
            "prompt_n":   total_prompt_n,
            "real_tokens": total_real,
        }
        return out

    def ui_summary(self) -> str:
        """
        Short one-line summary for logs + the phase_summary field in the done event.

        Example:
          "Pre-Explore 8s . Planner 42s (timeout) . Coder 3m05s"
        """
        parts: list[str] = []
        for phase in self._order:
            label = _PHASE_LABELS.get(phase, phase)
            entry = self._phases.get(phase, {})
            status = entry.get("status", "")

            if status == "skipped":
                parts.append(f"{label} -")
                continue

            start = entry.get("start")
            end   = entry.get("end")
            if start is None:
                continue

            raw_s = (end - start) if end is not None else (time.monotonic() - start)
            m, s  = divmod(int(raw_s), 60)
            ts    = f"{m}m{s:02d}s" if m else f"{s}s"
            flag  = f" ({status})" if status not in ("ok", "completed", "running") else ""
            parts.append(f"{label} {ts}{flag}")

        return " . ".join(parts) if parts else ""
