"""Post-Run-Hooks: warmes Modell zuerst, Judge zuletzt.

Anlass (live): nach jedem Run wurde `agents.judge.model` (LFM) geladen, dafuer
der warme Coder evictet. Der Test pinnt die Prioritaet und den Quelltext.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")

check = h.check


from learning import insights as I  # noqa: E402


# ── 1. Prioritaet: warmes Modell gewinnt ───────────────────────────────
_orig_loaded = I._loaded_model_name
_orig_reg = I._registry_get

I._loaded_model_name = lambda: "hermes3.6:35b-coder"
I._registry_get = lambda role: {"refiner": "qwen3.5:2b", "analyst": "qwen3.5:4b-mtp",
                                "judge": "lfm2.5:2.6b"}.get(role, "")
try:
    warm = I._post_run_worker_model()
finally:
    I._loaded_model_name = _orig_loaded
    I._registry_get = _orig_reg
check("a warm model wins over any role lookup", warm == "hermes3.6:35b-coder", f"({warm})")

# ── 2. Ohne warmes Modell: refiner -> analyst -> judge ─────────────────
def _pick(roles: dict) -> str:
    I._loaded_model_name = lambda: None
    I._registry_get = lambda role: roles.get(role, "")
    try:
        return I._post_run_worker_model()
    finally:
        I._loaded_model_name = _orig_loaded
        I._registry_get = _orig_reg


check("refiner is preferred", _pick({"refiner": "R", "analyst": "A", "judge": "J"}) == "R")
check("analyst beats the judge", _pick({"analyst": "A", "judge": "J"}) == "A")
check("judge is the last resort", _pick({"judge": "J"}) == "J")
check("no roles at all yields empty", _pick({}) == "")

sys.exit(h.finish("post_run_model"))
