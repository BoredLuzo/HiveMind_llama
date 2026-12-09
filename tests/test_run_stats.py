"""The per-answer stats line must be engine-fed, persisted and restored.

Structural pinning (same style as test_verify_gate): the done event carries
the model, the direct path reports real usage, and the UI renders + saves +
reloads the stats line. A broken link in that chain shows as a silent
missing footer — this suite makes it loud instead.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from tests.ui_sources import read_all_ui_js  # noqa: E402
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace")


app = read_all_ui_js()
css = _read("static/style.css")

# ── UI: render, persist, restore ──────────────────────────────────────────
check("app.js renders a stats footer (renderRunStatsLine)",
      "function renderRunStatsLine(stats, footEl)" in app)
check("the done handler stashes + renders the stats",
      "S._lastRunStats = {elapsed:" in app
      and "renderRunStatsLine(S._lastRunStats)" in app)
check("a new run never inherits the previous stats line",
      app.count("S._lastRunStats = null") >= 1)
check("autosave attaches stats to the final assistant message, once per run",
      "msgs[_i].stats = S._lastRunStats" in app
      and "!S._lastRunStats._saved" in app)
check("loadChat restores the stats footer from msg.stats",
      "if (msg.stats && typeof renderRunStatsLine === 'function')" in app)
check("the footer is muted small text with hover detail (.msg-stats)",
      ".msg-stats{" in css and ".msg-stats:hover{" in css)

sys.exit(h.finish("run_stats"))
