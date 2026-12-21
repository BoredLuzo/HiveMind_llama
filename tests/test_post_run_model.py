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

# ── 3. The user's choice (skills_model) wins ───────────────────────────
import core.state as _state  # noqa: E402

_orig_settings = _state.settings


def _choose(value: str) -> str:
    _state.settings = {"skills_model": value, "agents": {"duo_coder": {"model": "coder:14b"}}}
    I._loaded_model_name = lambda: "warm:7b"
    I._registry_get = lambda role: {"refiner": "R"}.get(role, "")
    try:
        return I._post_run_worker_model()
    finally:
        _state.settings = _orig_settings
        I._loaded_model_name = _orig_loaded
        I._registry_get = _orig_reg


check("skills_model empty keeps the warm model", _choose("") == "warm:7b")
check("skills_model coder takes the coder model", _choose("coder") == "coder:14b")
check("skills_model with a name takes that model", _choose("small:1b") == "small:1b")

# ── 4. preferred_model wins when warm (and before role fallback) ───────
_orig_is_loaded = I._is_model_loaded
_state.settings = {"skills_model": "", "agents": {"duo_coder": {"model": "coder:14b"}}}
I._loaded_model_name = lambda: "vision:3b"
I._registry_get = lambda role: {"refiner": "R", "analyst": "A", "judge": "J"}.get(role, "")
try:
    I._is_model_loaded = lambda m: m == "coder:14b"
    check("preferred_model wins over another warm slot when loaded",
          I._post_run_worker_model("coder:14b") == "coder:14b")
    I._is_model_loaded = lambda m: False
    check("another warm slot beats an unloaded preferred_model",
          I._post_run_worker_model("coder:14b") == "vision:3b")
    I._loaded_model_name = lambda: None
    check("preferred_model beats refiner/analyst/judge fallback when unloaded",
          I._post_run_worker_model("coder:14b") == "coder:14b")
finally:
    _state.settings = _orig_settings
    I._loaded_model_name = _orig_loaded
    I._registry_get = _orig_reg
    I._is_model_loaded = _orig_is_loaded

sys.exit(h.finish("post_run_model"))
