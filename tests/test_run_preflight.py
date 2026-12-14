"""Run check before a run starts (core/run_preflight.py).

Behaviour: which setups stop a run (error), which only warn, and that the
models are resolved the way the runners resolve them.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

import backend.llama_vram_table as VT  # noqa: E402
import backend.model_ready as MR  # noqa: E402
import hive_functions.num_ctx_config as NC  # noqa: E402
from core.run_preflight import run_preflight  # noqa: E402

_BROKEN: set[str] = set()


def _problem(model):
    if model in _BROKEN:
        return MR.ModelNotReadyError(f"The model {model} is not in your models folder.",
                                     "Run setup_models to download it.")
    return None


def run(settings, mode, ws="", need_gb=4.0, gpu_mib=8192, installed=("m",), skip=None):
    with mock.patch.object(MR, "model_problem", side_effect=_problem), \
         mock.patch.object(VT, "vram_of_moe", return_value=need_gb), \
         mock.patch.object(VT, "detect_gpu_total_vram_mib", return_value=gpu_mib), \
         mock.patch.object(NC, "_live_ctx_override", return_value=0):
        return run_preflight(settings, mode, ws, list(installed), skip)


def levels(problems):
    return [p["level"] for p in problems]


with tempfile.TemporaryDirectory() as td:
    base = {"agents": {"direct": {"model": "chat:4b"}, "duo_coder": {"model": "coder:9b"}},
            "duo_coder_model": "old:1b", "vram_budget_gb": 8.0, "duo_coder_ctx_agentic": 32768,
            "workspace": td}

    check("a working setup has no problems", run(base, "code_duo") == [] and run(base, "auto") == [])

    _BROKEN.clear(); _BROKEN.add("coder:9b")
    p = run(base, "code_duo")
    check("a coder model that cannot start stops a code run, with its next step",
          levels(p) == ["error"] and "coder:9b" in p[0]["title"] and "setup_models" in p[0]["fix"])
    check("a model that cannot start is not skippable", p[0]["skippable"] is False)
    check("in auto the coder problem only warns (the request may go to the chat)",
          levels(run(base, "auto")) == ["warn"])
    check("the agent card wins over the old flat key, like the runner",
          not any("old:1b" in x["title"] for x in p))

    _BROKEN.clear(); _BROKEN.add("chat:4b")
    p = run(base, "simple")
    check("a broken direct model only warns: the chat picks another installed model",
          levels(p) == ["warn"] and "another installed model" in p[0]["fix"])
    _BROKEN.clear()

    check("an empty direct model is not a problem (picked automatically)",
          run({**base, "agents": {"duo_coder": {"model": "coder:9b"}}}, "simple") == [])
    check("no installed models at all stops every run",
          levels(run(base, "simple", installed=())) == ["error"])

    p = run(base, "code_duo", need_gb=9.5)
    check("a coder context too big for the budget stops a code run and names the numbers",
          levels(p) == ["error"] and "32,768 tokens" in p[0]["title"] and "9.5 GB" in p[0]["title"]
          and "Lower the coder context" in p[0]["fix"])
    check("the VRAM estimate can be skipped ('Try anyway'), a missing model cannot",
          p[0]["skippable"] is True)
    check("with the VRAM gate off it only warns",
          levels(run({**base, "vram_preflight_gate": False}, "code_duo", need_gb=9.5)) == ["warn"])
    check("a budget above the GPU's size is no problem of its own (the loader checks real free VRAM)",
          run({**base, "vram_budget_gb": 8.5}, "code_duo", gpu_mib=8192) == [])

    p = run({**base, "workspace": ""}, "code_duo")
    check("no project folder in a code run warns about the temporary folder",
          levels(p) == ["warn"] and "temporary folder" in p[0]["title"])
    check("a project folder that does not exist warns",
          levels(run(base, "code_duo", ws=str(Path(td) / "missing"))) == ["warn"])
    check("chat and auto do not ask for a project folder (a chat question never uses it)",
          run({**base, "workspace": ""}, "simple") == [] and run({**base, "workspace": ""}, "auto") == [])
    _BROKEN.add("crit:4b")
    pipe = {**base, "agents": {**base["agents"], "critic": {"model": "crit:4b"}}}
    check("a pipeline role the user skipped is not checked, like the runner",
          levels(run(pipe, "pipeline")) == ["error"] and run(pipe, "pipeline", skip={"critic"}) == [])
    _BROKEN.discard("crit:4b")

    _BROKEN.add("coder:9b")
    p = run({**base, "workspace": ""}, "code_duo")
    check("errors come first", levels(p) == ["error", "warn"])
    _BROKEN.clear()


# "Try anyway" skips the loader's VRAM gate for that run's task only.
import asyncio  # noqa: E402

import backend.llama_config as LC  # noqa: E402


async def _two_runs():
    async def tried_anyway():
        LC.skip_vram_gate_for_run()
        await asyncio.sleep(0)
        return LC.vram_gate_on()

    async def other_run():
        await asyncio.sleep(0)
        return LC.vram_gate_on()

    return await asyncio.gather(asyncio.create_task(tried_anyway()), asyncio.create_task(other_run()))


with mock.patch.object(LC, "VRAM_PREFLIGHT_GATE", True):
    skipped, other = asyncio.run(_two_runs())
    check("the run that tried anyway skips the gate, another run keeps it",
          skipped is False and other is True and LC.vram_gate_on() is True)

sys.exit(h.finish("run_preflight"))
