"""Skills API router: list, toggle, import, write and delete skills."""
import logging

from fastapi import APIRouter, Request

from hive_functions.skills import (
    SKILLS_ROOT_ERROR, _safe_skill_slug, delete_skill, foreign_skill_key, import_skill, load_skills,
    set_skill_flag, skill_name_taken, skills_root, write_skill_md,
)

logger = logging.getLogger("hivemind.server")

router = APIRouter(prefix="/skills", tags=["Skills"])


def _workspace() -> str:
    try:
        from core.state import settings
        _ws = settings.get("workspace", "") or ""
    except (ImportError, AttributeError, TypeError, ValueError):
        _ws = ""
    if not _ws:
        import os
        _ws = os.environ.get("HIVEMIND_WORKSPACE", ".") or "."
    return _ws


def _resolve_ws_param(ws_param: str) -> tuple[str | None, str | None]:
    """WS-PARAM (2026-10-25 audit): /skills listed the DEFAULT workspace's
    .hivemind/skills even while the active chat ran in another project.
    An explicit workspace must exist (same contract as the /git endpoints);
    empty/absent keeps the default resolution."""
    cand = str(ws_param or "").strip()
    if not cand:
        return None, None
    from pathlib import Path as _P
    _p = _P(cand).expanduser()
    if not _p.is_dir():
        return None, f"workspace does not exist on this machine: {cand}"
    return str(_p), None


@router.get("")
async def list_skills(workspace: str = ""):
    ws, err = _resolve_ws_param(workspace)
    if err:
        from fastapi.responses import JSONResponse
        return JSONResponse({"error": err}, status_code=400)
    ws = ws or _workspace()
    from pathlib import Path as _P
    from hive_functions.skills import _skill_dirs
    skills = load_skills(ws, include_disabled=True)
    roots = {d for _, d in _skill_dirs(ws)}
    def _is_folder(s: dict) -> bool:
        p = s.get("_path", "")
        if not p:
            return False
        ep = _P(p)
        return ep.name == "SKILL.md" and ep.parent.parent in roots
    return {"workspace": ws, "skills": [
        {
            "name": s["name"],
            "description": s["description"],
            "trigger_keywords": s["trigger_keywords"],
            "trigger_paths": s["trigger_paths"],
            "priority": s["priority"],
            "enabled": s["enabled"],
            "auto": s.get("auto", True),
            "source": s["source"],
            "version": s["version"],
            "path": s.get("_path", ""),
            "is_folder": _is_folder(s),
            "scope": s["scope"],
            "derived_triggers": bool(s.get("derived_triggers")),
            "model_pick": s["model_pick"],
            "foreign": s["foreign"],
            "body_chars": len(s.get("body", "")),
            "body": s.get("body", "")[:4000],
        }
        for s in skills
    ]}


def _scope(body: dict) -> str:
    return "global" if str(body.get("scope", "")).strip() == "global" else "project"


@router.post("/import")
async def import_skill_ep(req: Request):
    """Copy a skill from another tool (a .md file or a folder with SKILL.md)."""
    body = await req.json()
    ws, err = _resolve_ws_param(body.get("workspace"))
    if err:
        return {"ok": False, "error": err}
    import asyncio
    name, error = await asyncio.to_thread(import_skill, body.get("path", ""), _scope(body), ws or _workspace())
    return {"ok": not error, "name": name, "error": error}


@router.post("/write")
async def write_skill_ep(req: Request):
    """Let the loaded (or a role) model write a skill from a description."""
    body = await req.json()
    request = str(body.get("request", "")).strip()
    if len(request) < 10:
        return {"ok": False, "error": "describe what the skill should do (a sentence or more)"}
    ws, err = _resolve_ws_param(body.get("workspace"))
    if err:
        return {"ok": False, "error": err}
    import asyncio
    import core.state as _st
    from hive_functions.prompts import SKILL_WRITER
    from learning.insights import (
        _JSON_SIDE_SAMPLING,
        _parse_skill_json,
        _post_run_worker_model,
        _post_run_worker_timeout,
        resolve_skills_thinking,
    )
    model = _post_run_worker_model()
    pipe = getattr(_st, "pipeline", None)
    if not model or pipe is None:
        return {"ok": False, "error": "no model available; load a model first"}
    import httpx
    _think, _tbudget, _max_toks = resolve_skills_thinking(body.get("thinking"), base_max_tokens=2000)
    _write_timeout = max(240.0, _post_run_worker_timeout(body.get("thinking")) + 60.0)
    try:
        raw = await asyncio.wait_for(pipe.ollama.chat(
            model=model,
            messages=[{"role": "system", "content": SKILL_WRITER},
                      {"role": "user", "content": request[:6000]}],
            temperature=0.2, max_tokens=_max_toks, ctx=8192 + _tbudget,
            think=_think, thinking_budget=_tbudget,
            sampler=_JSON_SIDE_SAMPLING,
            read_timeout=_write_timeout + 10.0), timeout=_write_timeout)
    except (asyncio.TimeoutError, OSError, RuntimeError, ValueError, httpx.HTTPError) as e:
        return {"ok": False, "error": f"the model did not answer: {e}"}
    skill = _parse_skill_json(raw)
    if skill is None or not str(skill.get("name", "")).strip():
        return {"ok": False, "error": "the model's answer was not a skill; try again or rephrase"}
    slug = _safe_skill_slug(skill.get("name", ""))
    if not slug:
        return {"ok": False, "error": "the skill name is not usable as a file name"}
    target_skills_dir = skills_root(_scope(body), ws or _workspace())
    if target_skills_dir is None:
        return {"ok": False, "error": SKILLS_ROOT_ERROR}
    if skill_name_taken(target_skills_dir, slug):
        return {"ok": False, "error": f"a skill called {slug} already exists in {target_skills_dir}"}
    skill.update({"name": slug, "enabled": False, "source": "written", "version": "1.0.0"})
    root_base = target_skills_dir.parent.parent
    if not await asyncio.to_thread(write_skill_md, root_base, skill):
        return {"ok": False, "error": "the skill file could not be written"}
    return {"ok": True, "name": slug, "model": model}


async def _switch_foreign_skill(path: str, on: bool) -> bool:
    """A skill of another agent: the switch goes into the settings, not into its file."""
    from core.state import persist_settings_update

    def _switch(s: dict) -> None:
        paths = set(s.get("skills_foreign_on") or []) - {foreign_skill_key(path)}
        s["skills_foreign_on"] = sorted(paths | ({foreign_skill_key(path)} if on else set()))
    try:
        await persist_settings_update(_switch)
    except (OSError, ValueError) as e:
        logger.warning("[SKILLS] Could not save the switch of %s: %s", path, e)
        return False
    return True


@router.post("/toggle")
async def toggle_skill(req: Request):
    body = await req.json()
    name = str(body.get("name", "")).strip()
    key = "auto" if "auto" in body else "enabled"
    value = bool(body.get(key, True))
    if not name:
        return {"ok": False, "reason": "name required"}
    ws, err = _resolve_ws_param(body.get("workspace"))
    if err:
        from fastapi.responses import JSONResponse
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    ws = ws or _workspace()
    skills = load_skills(ws, include_disabled=True)
    target = next((s for s in skills if s["name"] == name), None)
    if target is None:
        return {"ok": False, "reason": f"skill '{name}' not found"}
    path = target.get("_path", "")
    if target["foreign"]:
        ok = key == "enabled" and await _switch_foreign_skill(path, value)
    else:
        ok = set_skill_flag(path, key, value) if path else False
    return {"ok": ok, "name": name, key: value}


@router.post("/delete")
async def delete_skill_ep(req: Request):
    """Delete the skill file or folder the list showed (name + path)."""
    body = await req.json()
    ws, err = _resolve_ws_param(body.get("workspace"))
    if err:
        return {"ok": False, "error": err}
    import asyncio
    error = await asyncio.to_thread(
        delete_skill, str(body.get("name", "")), str(body.get("path", "")), ws or _workspace())
    return {"ok": not error, "error": error}
