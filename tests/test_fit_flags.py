# -*- coding: utf-8 -*-
"""--fit on/off toggle: layers/ctx sized to VRAM when enabled."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from settings import DEFAULT_SETTINGS          # noqa: E402

# split 4.2: the flag resolution lives in llama_start_phases.py now
HTML = (ROOT / "index.html").read_text(encoding="utf-8")

from tests._harness import Harness  # noqa: E402

h = Harness(style="results", pad=True)
check = h.check


check("1 fit is ON by default (toggle it off for a custom MoE split)",
      DEFAULT_SETTINGS.get("llama_fit") is True)
check("7 the model tab has the toggle", 'id="llama-fit-toggle"' in HTML
      and 'id="llama-fit-target"' in HTML)

sys.exit(h.finish())
