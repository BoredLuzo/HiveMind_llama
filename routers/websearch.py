"""Websearch API router."""
import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from settings import mutate_settings, wrong_type
from core.state import (
    settings,
    _ws_configure,
)
import core.state as _state


def _ws_available() -> bool:
    return bool(_state._WEBSEARCH_AVAILABLE and _state._websearch is not None)


def _ws_module():
    return _state._websearch

router = APIRouter(prefix="/websearch", tags=["Websearch"])


@router.get("/status")
async def websearch_status(search: bool = True):
    """search=false only asks whether SearXNG answers, without a test search."""
    if not _ws_available():
        return JSONResponse({"ok": False, "reason": "websearch.py_missing"})
    return await _ws_module().check_status(search=search)


@router.post("/config")
async def websearch_config(req: Request):
    data = await req.json()
    allowed = {"searxng_host", "pipeline_websearch_enabled",
               "duo_websearch_enabled", "websearch_auto_trigger",
               "searxng_engines", "searxng_language",
               "duo_websearch_timeout_seconds"}
    for _k in allowed & data.keys():
        if _bad := wrong_type(_k, data[_k]):
            return JSONResponse({"error": _bad}, status_code=400)
    # RMW under the settings lock: another writer between the read above and
    # this save would otherwise be lost. `settings` is the core.state singleton,
    # so the lock-protected dict is copied back into it instead of rebinding.
    def _apply(_cur):
        for _k in allowed:
            if _k in data:
                _cur[_k] = data[_k]

    settings.update(await asyncio.to_thread(lambda: mutate_settings(_apply)))
    _ws_configure(
        host=settings.get("searxng_host", "http://localhost:8888"),
        enabled=settings.get("pipeline_websearch_enabled", False)
        or settings.get("duo_websearch_enabled", False),
        engines=settings.get("searxng_engines"),
        language=settings.get("searxng_language"),
    )
    return {"ok": True, "settings": {k: settings.get(k) for k in allowed}}


@router.post("/test")
async def websearch_test(req: Request):
    if not _ws_available():
        return JSONResponse({"ok": False, "reason": "websearch.py_missing"})
    data = await req.json()
    query = data.get("query", "Python FastAPI docs")
    _safe: Any = _state._safe_web_search
    if not callable(_safe):
        return JSONResponse({"ok": False, "reason": "safe_web_search_not_wired"})
    _res_aw: Any = _safe(query, max_results=2, phase="websearch_test")
    result = await _res_aw
    return {"ok": True, "result": result}
