# -*- coding: utf-8 -*-
"""Answer budgets of the roles: Direct and the synthesizer get room for a full
answer, and a saved budget that is still an old default (Direct 600 cut every
answer at about 450 words) is raised once on load. A value the user set stays."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check

import settings as S  # noqa: E402
from settings_defaults import DEFAULT_AGENT_CFG  # noqa: E402


def _load(saved: dict) -> dict:
    orig = (S.SETTINGS_FILE, S._load_cache_key, S._load_cache_data, S._last_sync_stat)
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "settings.json"
        sf.write_text(json.dumps(saved), encoding="utf-8")
        try:
            S.SETTINGS_FILE = sf
            S._load_cache_key = S._load_cache_data = S._last_sync_stat = None
            return S._load_settings_from_disk()
        finally:
            S.SETTINGS_FILE, S._load_cache_key, S._load_cache_data, S._last_sync_stat = orig


tok = {k: v["max_tokens"] for k, v in DEFAULT_AGENT_CFG.items()}
check("Direct and the synthesizer have room for a full answer, the refiner for the analyst's output",
      tok["direct"] >= 4096 and tok["synthesizer"] >= 2048 and tok["refiner"] >= tok["analyst"] * 0.8, repr(tok))

from hive_functions.pipeline import Pipeline  # noqa: E402

pipe = Pipeline()
check("the pipeline's own defaults are the same budgets",
      all(pipe.agents[k].max_tokens == tok[k] for k in ("analyst", "refiner", "critic", "synthesizer", "direct", "judge")),
      repr({k: a.max_tokens for k, a in pipe.agents.items()}))

old = _load({"agents": {"direct": {"model": "m", "max_tokens": 600},
                        "synthesizer": {"max_tokens": 900}, "refiner": {"max_tokens": 400},
                        "critic": {"max_tokens": 600}}})
check("an old default budget is raised on load",
      old["agents"]["direct"]["max_tokens"] == tok["direct"]
      and old["agents"]["synthesizer"]["max_tokens"] == tok["synthesizer"]
      and old["agents"]["refiner"]["max_tokens"] == tok["refiner"], repr(old["agents"]))
check("other roles and the model stay as saved",
      old["agents"]["critic"]["max_tokens"] == 600 and old["agents"]["direct"]["model"] == "m")

mine = _load({"agents": {"direct": {"max_tokens": 1500}}})
check("a budget the user set stays", mine["agents"]["direct"]["max_tokens"] == 1500)

again = _load({"_agent_budgets_raised": True, "agents": {"direct": {"max_tokens": 600}}})
check("after the one-time raise, 600 set by the user stays", again["agents"]["direct"]["max_tokens"] == 600)

sys.exit(h.finish("agent_budgets"))
