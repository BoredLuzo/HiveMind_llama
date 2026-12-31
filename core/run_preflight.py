"""Before a run starts: can it work with the current setup?

One list of plain problems for the chat, each with a next step. "error"
means the run would stop anyway, so the UI does not start it; "warn" means
it runs, but probably not the way the user expects. A VRAM error is only an
estimate: it carries "skippable", and the UI offers to try the run anyway
(that run then skips the VRAM gate, see llama_config.skip_vram_gate_for_run).

Uses the same inputs as the run itself: model_problem() for the model files
and llama.cpp, resolve_ctx() and vram_of_moe() for the coder's VRAM guard
(core/duo/_vram.py), and the workspace resolver's placeholder rule.
"""
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("hivemind.preflight")

_PIPELINE_ROLES = ("analyst", "refiner", "critic", "synthesizer")
_VRAM_FIX = ("Lower the coder context in the Code panel, pick a smaller coder model, "
             "or raise the VRAM budget in the Models tab if your GPU has more.")


def _agent_model(settings: dict, role: str) -> str:
    agents = settings.get("agents") or {}
    return str(((agents.get(role) or {}).get("model")) or "").strip()


def _problem(level: str, title: str, fix: str = "", skippable: bool = False) -> dict:
    return {"level": level, "title": title, "fix": fix, "skippable": skippable}


def _models_for(settings: dict, mode: str, skip: set[str]) -> dict[str, str]:
    """{role: model} the run in *mode* needs. Resolved like the runners do:
    the agent card first, then the flat key, then the coder default
    (core/duo/_vram.py). An empty direct or pipeline role is left out: the
    run picks an installed model for it."""
    coder = (_agent_model(settings, "duo_coder")
             or str(settings.get("duo_coder_model") or "").strip() or "qwen3.5:4b")
    out: dict[str, str] = {}
    if mode in ("simple", "auto") and _agent_model(settings, "direct"):
        out["direct"] = _agent_model(settings, "direct")
    if mode in ("code_duo", "auto"):
        out["coder"] = coder
        if mode == "code_duo":
            if settings.get("duo_planner_enabled", True):
                planner = str(settings.get("duo_planner_model") or "").strip()
                if planner and planner != coder:
                    out["planner"] = planner
            if not settings.get("duo_agentic_mode", True):
                out["critic"] = (_agent_model(settings, "duo_critic")
                                 or str(settings.get("duo_critic_model") or "").strip() or coder)
    if mode == "pipeline":
        for role in _PIPELINE_ROLES:
            if role not in skip and _agent_model(settings, role):
                out[role] = _agent_model(settings, role)
    return out


def _model_problems(models: dict[str, str], soft_roles: set[str]) -> list[dict]:
    from backend.model_ready import model_problem
    out: list[dict] = []
    seen: set[str] = set()
    for role, model in models.items():
        if model in seen:
            continue
        seen.add(model)
        problem = model_problem(model)
        if not problem:
            continue
        if role == "direct":
            # The direct runner swaps a model it cannot use for an installed one.
            out.append(_problem("warn", problem.reason,
                                "HiveMind uses another installed model for this chat. " + problem.fix))
        else:
            out.append(_problem("warn" if role in soft_roles else "error", problem.reason, problem.fix))
    return out


def _vram_problems(settings: dict, coder: str, level: str) -> list[dict]:
    """The coder's context against the VRAM budget, like the run-start guard."""
    if not coder:
        return []
    from backend import llama_vram_table as _lvt
    vram_of_moe = _lvt.vram_of_moe
    _overflow_models = getattr(_lvt, "VRAM_OVERFLOW_MODELS", ()) or ()
    from hive_functions.num_ctx_config import resolve_ctx
    out: list[dict] = []
    budget = float(settings.get("vram_budget_gb") or 0) or 7.5
    agentic = bool(settings.get("duo_agentic_mode", True))
    base = coder.rsplit("#", 1)[0]
    if coder in _overflow_models or base in _overflow_models:
        _ov_lvl = "warn" if not settings.get("vram_preflight_gate", True) else level
        out.append(_problem(
            _ov_lvl,
            f"{coder} is marked as exceeding VRAM on this GPU.",
            _VRAM_FIX, skippable=True))
    ctx = (resolve_ctx(settings.get("duo_coder_ctx_agentic"), coder, "agentic") if agentic
           else resolve_ctx(settings.get("duo_coder_ctx_normal"), coder, "coder"))
    try:
        need = float(vram_of_moe(base, int(ctx)))
    except (ValueError, TypeError, KeyError, OSError) as exc:
        logger.debug("[PREFLIGHT] no VRAM estimate for %s: %s", coder, exc)
        return out
    if need > budget:
        if not settings.get("vram_preflight_gate", True):
            level = "warn"
        out.append(_problem(
            level,
            f"The coder's context of {ctx:,} tokens needs about {need:.1f} GB VRAM, "
            f"your budget is {budget:.1f} GB.",
            _VRAM_FIX, skippable=True))
    if not agentic:
        critic = (_agent_model(settings, "duo_critic")
                  or str(settings.get("duo_critic_model") or "").strip() or coder)
        if critic:
            c_base = critic.rsplit("#", 1)[0]
            c_ctx = resolve_ctx(settings.get("duo_critic_ctx"), critic, "critic")
            try:
                c_need = float(vram_of_moe(c_base, int(c_ctx)))
            except (ValueError, TypeError, KeyError, OSError):
                c_need = 0.0
            if c_need > budget:
                _c_lvl = "warn" if not settings.get("vram_preflight_gate", True) else level
                out.append(_problem(
                    _c_lvl,
                    f"The critic's context of {c_ctx:,} tokens needs about {c_need:.1f} GB VRAM, "
                    f"your budget is {budget:.1f} GB.",
                    _VRAM_FIX, skippable=True))
    return out


def _workspace_problems(settings: dict, workspace: str) -> list[dict]:
    ws = str(workspace or settings.get("workspace") or "").strip()
    if not ws:
        return [_problem(
            "warn",
            "No project folder is set: the agent works in an empty temporary folder.",
            "Pick your project folder in the Workspace selector below the chat input.")]
    if not Path(ws).expanduser().is_dir():
        return [_problem(
            "warn",
            f"The project folder {ws} does not exist on this PC.",
            "Pick an existing folder in the Workspace selector below the chat input.")]
    return []


def run_preflight(settings: dict, mode: str, workspace: str = "",
                  installed: list[str] | None = None, skip: set[str] | None = None) -> list[dict]:
    """Problems for a run in *mode*; errors first. *installed* is the model
    list; an empty one means nothing can run at all. *skip* are the pipeline
    roles the user switched off for this run (the runner skips them too)."""
    mode = "simple" if mode in ("chat", "direct") else (mode or "auto")
    if installed is not None and not installed:
        from backend.model_ready import script_name
        return [_problem("error", "No models are installed yet.",
                         f"Run {script_name('setup_models')} in the HiveMind folder: it suggests "
                         "models for your PC and downloads them.")]
    models = _models_for(settings, mode, skip or set())
    # In auto the coder only runs for coding requests: never block on it.
    soft = {"coder"} if mode == "auto" else set()
    out = _model_problems(models, soft)
    coder_broken = any(p["level"] == "error" for p in out) and "coder" in models
    if mode in ("code_duo", "auto") and not coder_broken:
        out += _vram_problems(settings, models.get("coder", ""),
                              "error" if mode == "code_duo" else "warn")
    # Only a code run is sure to work in the project folder; in auto a plain
    # chat question never touches it.
    if mode == "code_duo":
        out += _workspace_problems(settings, workspace)
    return sorted(out, key=lambda p: p["level"] != "error")
