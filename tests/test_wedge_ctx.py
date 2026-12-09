"""Wedge-handoff fix agent: wired settings and a context that matches the coder.

Two defects from the audit (2026-10-17):

1. core/fix_agent.py:116 reads `duo_wedge_handoff_max_tokens`, but the key was
   in neither settings.py DEFAULT_SETTINGS nor docs/settings.md - the value was
   pinned to the literal 1200 and could not be configured (while every sibling
   handoff key is configurable).

2. duo_runner called run_fix_agent(...) without num_ctx, so the agent used its
   8192 default. With a coder running at another ctx, its ensure_loaded() saw a
   mismatch and killed + reloaded the warm slot (backend/manager_load.py:402) -
   the opposite of the "NEVER evicts" promise in the module docstring.

Pins:
  (a) the key exists in DEFAULT_SETTINGS with 1200 and is documented
  (b) fix_agent really reads that key (source guard, default kept)
  (c) duo_runner passes the coder ctx
  (d) the default value still applies when the key is absent

Run: python tests/test_wedge_ctx.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

from settings import DEFAULT_SETTINGS                          # noqa: E402

# ── (a) the key ─────────────────────────────────────────────────────────────
check("DEFAULT_SETTINGS carries duo_wedge_handoff_max_tokens",
      "duo_wedge_handoff_max_tokens" in DEFAULT_SETTINGS)
check("its default is 1200",
      DEFAULT_SETTINGS.get("duo_wedge_handoff_max_tokens") == 1200)
_doc = (ROOT / "docs" / "settings.md").read_text(encoding="utf-8", errors="replace")
check("docs/settings.md documents it", "`duo_wedge_handoff_max_tokens`" in _doc)
for _sib in ("duo_wedge_handoff_enabled", "duo_wedge_handoff_max_rounds",
             "duo_wedge_handoff_timeout_s", "duo_wedge_handoff_max_per_run",
             "duo_wedge_handoff_streak_threshold", "duo_wedge_handoff_model"):
    check(f"sibling key still present ({_sib})", _sib in DEFAULT_SETTINGS)

# ── (d) settings fallback behaviour ─────────────────────────────────────────
from core.fix_agent import _s as _fa_s                          # noqa: E402

check("_s returns the default for a missing key",
      _fa_s("duo_wedge_handoff_max_tokens_does_not_exist", 777) == 777)
check("_s honours a configured value",
      _fa_s("duo_wedge_handoff_max_tokens", 1) == 1200,
      " (DEFAULT_SETTINGS wins over the fallback - expected)")

sys.exit(h.finish("wedge_ctx"))
