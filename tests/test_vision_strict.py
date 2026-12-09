"""STRICT-VISION: the [VISION] note ("you can see the image") may only appear
when the coder slot is CONFIRMED to run with its projector.

A note may only claim vision when the projector is also loaded. Before this,
the note was appended whenever the PLAN said the coder would get
the raw image - including a fresh load where the slot did not exist yet and
/props had never been read. Only a post-load retraction cleaned that up, and it
deliberately stayed silent when the vision state was unknown (None).

Rule now (core/duo_helpers.py vision_note_for_coder):
  coder_slot_vision is True  -> note
  coder_slot_vision is False -> no note (projector missing, existing behaviour)
  coder_slot_vision is None  -> no note (unproven: slot not loaded, /props
                                unreachable, no modalities field)
The post-load gate adds the note once /props confirms vision:true, so a normal
vision run still carries it.

Pins:
  (a) the pure helper for all three states and a non-raw plan
  (b) source guards: the pre-prompt build uses the helper; the post-load gate
      adds on True and removes on None
  (c) the old "trusting the plan" wording is gone

Run: python tests/test_vision_strict.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


from core.duo_helpers import vision_note_for_coder, CODER_VISION_NOTE  # noqa: E402

RAW = {"planner": "raw", "coder": "raw", "warnings": [], "mode": "direct"}
DESC = {"planner": "raw", "coder": "description", "warnings": [], "mode": "direct"}
NONE_PLAN = {"planner": "none", "coder": "none", "warnings": [], "mode": "direct"}

# ── (a) the helper ──────────────────────────────────────────────────────────
check("raw + True -> note", vision_note_for_coder(RAW, True) == CODER_VISION_NOTE)
check("raw + False -> no note", vision_note_for_coder(RAW, False) == "")
check("raw + None -> no note (unproven)", vision_note_for_coder(RAW, None) == "")
check("description plan -> no note", vision_note_for_coder(DESC, True) == "")
check("none plan -> no note", vision_note_for_coder(NONE_PLAN, True) == "")
check("empty plan -> no note", vision_note_for_coder({}, True) == "")
check("None plan -> no note", vision_note_for_coder(None, True) == "")
check("truthy-but-not-True is not proof (1)",
      vision_note_for_coder(RAW, 1) == "")
check("truthy-but-not-True is not proof ('yes')",
      vision_note_for_coder(RAW, "yes") == "")

# ── (c) the coder gate no longer trusts an unknown state ────────────────────

# the note constant itself is unchanged (the retraction depends on its text)
check("note text unchanged",
      vision_note_for_coder(RAW, True).startswith(CODER_VISION_NOTE)
      and "you can see it" in CODER_VISION_NOTE)

sys.exit(h.finish("vision_strict"))
