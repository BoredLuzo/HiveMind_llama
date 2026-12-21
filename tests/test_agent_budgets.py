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
      old["agents"]["critic"]["max_tokens"] == tok["critic"] and old["agents"]["direct"]["model"] == "m")

mine = _load({"agents": {"direct": {"max_tokens": 1500}}})
check("a budget the user set stays", mine["agents"]["direct"]["max_tokens"] == 1500)

again = _load({"_agent_budgets_v2_raised": True, "agents": {"direct": {"max_tokens": 600}}})
check("after the one-time raise, 600 set by the user stays", again["agents"]["direct"]["max_tokens"] == 600)

_caps = [_load(d)["duo_max_compressions"] for d in (
    {"duo_max_compressions": 40}, {"duo_max_compressions": 25},
    {"duo_max_compressions": 40, "_max_compressions_raised": True})]
check("a saved old compression limit moves up once, a limit the user set stays", _caps == [80, 25, 40], repr(_caps))

# Safe-profile matrix must match the raised defaults and never clobber existing max_tokens
from hive_functions.safe_profile_policy import apply_safe_profile_policy  # noqa: E402

matrix_data = json.loads((ROOT / "model_configs" / "safe_profile_matrix.json").read_text(encoding="utf-8"))
ov = matrix_data["default_8gb_v1"]["model_overrides"]
check("safe_profile_matrix budgets match raised defaults",
      ov["direct"]["max_tokens"] >= 4096
      and ov["synthesizer"]["max_tokens"] >= 2048
      and ov["refiner"]["max_tokens"] >= 900, repr(ov))

with tempfile.TemporaryDirectory() as tmp:
    mpath = Path(tmp) / "matrix.json"
    mpath.write_text(json.dumps({
        "default_8gb_v1": {
            "model_overrides": {
                "direct": {"model": "lfm3:1.7b-qad", "max_tokens": 600},
            }
        }
    }), encoding="utf-8")
    s_keep = {
        "safe_profile_policy": "default_8gb_v1",
        "safe_profile_matrix_file": str(mpath),
        "agents": {"direct": {"model": "m", "max_tokens": 4096}},
    }
    apply_safe_profile_policy(s_keep, None)
    check("safe_profile_policy does not clobber existing direct.max_tokens (4096)",
          s_keep["agents"]["direct"]["max_tokens"] == 4096, repr(s_keep["agents"]["direct"]))

    s_user = {
        "safe_profile_policy": "default_8gb_v1",
        "safe_profile_matrix_file": str(mpath),
        "agents": {"direct": {"model": "m", "max_tokens": 2048}},
    }
    apply_safe_profile_policy(s_user, None)
    check("safe_profile_policy does not clobber user direct.max_tokens (2048)",
          s_user["agents"]["direct"]["max_tokens"] == 2048, repr(s_user["agents"]["direct"]))

    s_empty = {
        "safe_profile_policy": "default_8gb_v1",
        "safe_profile_matrix_file": str(mpath),
        "agents": {"direct": {"model": "m"}},
    }
    apply_safe_profile_policy(s_empty, None)
    check("safe_profile_policy fills missing max_tokens",
          s_empty["agents"]["direct"]["max_tokens"] == 600, repr(s_empty["agents"]["direct"]))

# Sticky temperature = 0.0 fix: switching away from a 0.0 model to an unprofiled model resets to None
import asyncio  # noqa: E402
import copy  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402
import routers.config as rc  # noqa: E402

s_sync = {
    "agents": {"direct": {"model": "lfm3:1.7b-custom-nonexistent", "temperature": 0.0}},
    "agents_user_sampling_choice": {},
}
rc._sync_recommended_sampling(s_sync, ["direct"])
check("_sync_recommended_sampling clears sticky 0.0 when switching to unprofiled model",
      s_sync["agents"]["direct"]["temperature"] is None, repr(s_sync["agents"]["direct"]))

s_to_omni = {
    "agents": {"direct": {"model": "lfm3-omni:2b", "temperature": None}},
    "agents_user_sampling_choice": {},
}
rc._sync_recommended_sampling(s_to_omni, ["direct"])
check("_sync_recommended_sampling applies 0.0 when switching to lfm3-omni:2b from None",
      s_to_omni["agents"]["direct"]["temperature"] == 0.0, repr(s_to_omni["agents"]["direct"]))

s_user_t = {
    "agents": {"direct": {"model": "lfm3:1.7b-custom-nonexistent", "temperature": 0.55}},
    "agents_user_sampling_choice": {"direct": ["temperature"]},
}
rc._sync_recommended_sampling(s_user_t, ["direct"])
check("_sync_recommended_sampling preserves explicit user temperature",
      s_user_t["agents"]["direct"]["temperature"] == 0.55, repr(s_user_t["agents"]["direct"]))


class _FakeReq:
    def __init__(self, payload: dict):
        self._payload = payload

    async def json(self):
        return self._payload


async def _check_set_agent():
    orig_settings = copy.deepcopy(rc.settings)
    orig_pipe = rc._state.pipeline
    fake_agent = SimpleNamespace(temperature=0.0, max_tokens=4096, thinking=False, thinking_budget=0)
    fake_pipe = SimpleNamespace(agents={"direct": fake_agent})
    try:
        rc._state.pipeline = fake_pipe
        rc.settings.clear()
        rc.settings.update({
            "agents": {"direct": {"model": "lfm3-omni:2b", "temperature": 0.0, "max_tokens": 4096}},
            "agents_user_sampling_choice": {},
        })
        with mock.patch.object(rc, "registry_set", new=lambda *a: None), \
                mock.patch.object(rc, "save_settings", new=lambda *a: None), \
                mock.patch.object(rc, "_unpin_old_direct_model_if_changed", new=mock.AsyncMock()):
            # 1. Saving unchanged auto-synced temperature (0.0) must NOT mark it as user choice
            await rc.set_agent(_FakeReq({"agent": "direct", "model": "lfm3-omni:2b", "temperature": 0.0}))
            check("set_agent with unchanged auto-synced temperature does not lock user choice",
                  "temperature" not in (rc.settings.get("agents_user_sampling_choice", {}).get("direct") or []),
                  repr(rc.settings.get("agents_user_sampling_choice")))

            # 2. Switching to unprofiled model clears both settings and pipeline temperature to None
            res = await rc.set_agent(_FakeReq({"agent": "direct", "model": "lfm3:1.7b-custom-nonexistent"}))
            check("set_agent switching to unprofiled model clears settings + pipeline temp and reports sync",
                  rc.settings["agents"]["direct"]["temperature"] is None
                  and fake_agent.temperature is None
                  and res == {"ok": True, "temperature": None, "temperature_synced": True},
                  repr((rc.settings["agents"]["direct"], fake_agent.temperature, res)))

            # 3. Explicitly changing temperature DOES record user choice
            await rc.set_agent(_FakeReq({"agent": "direct", "temperature": 0.55}))
            check("set_agent with changed temperature records user choice",
                  "temperature" in (rc.settings.get("agents_user_sampling_choice", {}).get("direct") or [])
                  and rc.settings["agents"]["direct"]["temperature"] == 0.55
                  and fake_agent.temperature == 0.55,
                  repr((rc.settings.get("agents_user_sampling_choice"), rc.settings["agents"]["direct"])))
    finally:
        rc._state.pipeline = orig_pipe
        rc.settings.clear()
        rc.settings.update(orig_settings)


asyncio.run(_check_set_agent())

sys.exit(h.finish("agent_budgets"))
