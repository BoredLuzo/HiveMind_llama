"""R7 (owner, 1.3.2 finale): scheduled agent runs — cron for the phone.

Jobs live in the gateway state, fire as NORMAL phone runs (result
relays to the phone, transcript persists to the web UI), and the
prompt is free text — e.g. "lies die Datei X im Workspace und arbeite
an den Resten des letzten Laufs weiter" continues a previous agent's
work.

Spec formats (all local time):
  /cron every 10m <prompt>   recurring, every 10 minutes
  /cron every 2h <prompt>    recurring, every 2 hours
  /cron in 30m <prompt>      one-shot, in 30 minutes
  /cron at 09:00 <prompt>    recurring daily at 09:00

Pure helpers here are unit-testable; the fire itself calls
gw.bridge.start_text_run(prompt) as a normal phone run.
"""
from __future__ import annotations

import re

_RE_EVERY = re.compile(r"every\s+(\d+)\s*([smhd])\b", re.I)
_RE_IN = re.compile(r"in\s+(\d+)\s*([smhd])\b", re.I)
_RE_AT = re.compile(r"at\s+(\d{1,2}):(\d{2})\b", re.I)
_UNIT_S = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_spec(arg: str) -> dict | None:
    """Parse a /cron add spec -> {'kind', 'interval_s'|'at_hm', 'prompt'}.
    None = unparseable. Prompt must be non-empty."""
    if not arg:
        return None
    arg = arg.strip()
    _me = _RE_EVERY.match(arg)
    if _me:
        n, u = int(_me.group(1)), _me.group(2).lower()
        interval = max(60, n * _UNIT_S[u])
        prompt = arg[_me.end():].strip()
        if not prompt:
            return None
        return {"kind": "every", "interval_s": interval, "prompt": prompt}
    _mi = _RE_IN.match(arg)
    if _mi:
        n, u = int(_mi.group(1)), _mi.group(2).lower()
        interval = max(60, n * _UNIT_S[u])
        prompt = arg[_mi.end():].strip()
        if not prompt:
            return None
        return {"kind": "in", "interval_s": interval, "prompt": prompt}
    _ma = _RE_AT.match(arg)
    if _ma:
        hh, mm = int(_ma.group(1)), int(_ma.group(2))
        if hh > 23 or mm > 59:
            return None
        prompt = arg[_ma.end():].strip()
        if not prompt:
            return None
        return {"kind": "at", "at_hm": f"{hh:02d}:{mm:02d}", "prompt": prompt}
    return None
