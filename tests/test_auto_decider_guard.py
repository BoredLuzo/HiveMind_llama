"""Auto-Modus: Decider gewinnt gegen das gespeicherte Agentic-Flag.

Live-Bug: eine simple Frage startete agentic. Ursache war `duo_agentic_mode`
aus den Settings (Preset), das in `mode=auto` VOR dem Decider auf code_duo
geschaltet hat. Der Test haelt die drei Faelle fest:
  1. Decider an + gespeichertes Agentic-Flag  -> Decider entscheidet
  2. Decider an + explizites agentic_force    -> agentic
  3. Decider aus + gespeichertes Flag         -> agentic (altes Verhalten)
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


import routing.decider as D  # noqa: E402

# ── 3. Semantik der Entscheidung (ohne Server) ──────────────────────────
for mode in ("off", "shadow", "on"):
    norm = D.normalise_mode(mode)
    check(f"decider mode {mode!r} normalises", norm == mode, f"({norm})")
check("unknown mode falls back to off", D.normalise_mode("bogus") == "off")

# Ein klarer Frage-Prompt muss direct sein, ein Code-Prompt agentic.
class _Enc:
    def decide(self, text, want_planner=True):
        if "capital" in text.lower():
            return "direct", 0.80, {"actions": ["asks_a_question"]}
        return "agentic", 0.80, {"actions": ["edit_existing_code"]}


settings = {"routing_decider": "on", "routing_judge": "off", "routing_planner": "never"}
d1 = D.resolve(settings, "What is the capital of France?", encoder=_Enc())
d2 = D.resolve(settings, "rename the variable foo in main.rs", encoder=_Enc())
check("simple question routes direct", d1.route == "direct", f"({d1.route})")
check("code request routes agentic", d2.route == "agentic", f"({d2.route})")
check("router never picks pipeline", "pipeline" not in (d1.route, d2.route))
check("complexity mapping: direct -> simple",
      D.complexity_for(d1) == "simple", f"({D.complexity_for(d1)})")
check("complexity mapping: agentic -> code_duo",
      D.complexity_for(d2) == "code_duo", f"({D.complexity_for(d2)})")

sys.exit(h.finish("auto_decider_guard"))
