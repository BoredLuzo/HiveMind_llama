"""VRAM API-Router."""
import asyncio
import hashlib as _hashlib
import logging
import os
import time
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from settings import load_settings, save_settings
from vram.loader import _bk_load, _bk_evict
import vram.loader as _vldr
from backend.model_ready import short_load_error
from core.duo_helpers import DEFAULT_VRAM_BUDGET_GB
import core.state as _state
from core.state import settings, registry_get, _get_num_ctx, _get_num_ctx_with_source

try:
    from backend.llama_vram_table import (
        VRAM_GB as _VRAM_LOOKUP_GB,
        detect_gpu_total_vram_mib as _detect_gpu_total_vram_mib,
    )
    if not _VRAM_LOOKUP_GB:
        _VRAM_LOOKUP_GB = {}
except Exception:
    _VRAM_LOOKUP_GB: dict[str, float] = {}
    _detect_gpu_total_vram_mib = None

logger = logging.getLogger("hivemind.server")

router = APIRouter(prefix="/vram", tags=["VRAM"])

_vram_status_cache = {"ts": 0.0, "payload": None, "etag": ""}
_VRAM_STATUS_CACHE_TTL = 30.0


def _invalidate_vram_status_cache() -> None:
    _vram_status_cache["ts"] = 0.0
    _vram_status_cache["payload"] = None
    _vram_status_cache["etag"] = ""


@router.get("/stats")
async def get_prefetch_stats():
    avgs = settings.get("prefetch_agent_avgs", {})
    lead = float(settings.get("prefetch_lead_seconds", 8.0))
    enabled = settings.get("smart_preload_enabled", False)
    agents_info = {}
    for agent_key in ["analyst", "refiner", "critic", "synthesizer"]:
        avg = avgs.get(agent_key, 0)
        fire_at = round(max(1.0, avg - lead), 1) if avg > 0 else None
        agents_info[agent_key] = {
            "model": registry_get(agent_key),
            "avg_seconds": avg,
            "prefetch_fires_at": fire_at,
        }
    return {
        "enabled": enabled,
        "prefetch_lead_seconds": lead,
        "agents": agents_info,
        "runs_logged": sum(1 for v in avgs.values() if v > 0),
    }


def _slot_warning(model: str) -> str:
    """VRAM headroom warning recorded at load time, or "".

    Best effort: a missing manager or an unknown model must never fail /ps,
    which is why this does not raise.
    """
    if not model:
        return ""
    try:
        from backend.llama_server_manager import manager as _mgr
        slot = _mgr._find_loaded_sync(model)
        return getattr(slot, "last_warning", "") or "" if slot else ""
    except (ImportError, AttributeError, TypeError, RuntimeError):
        return ""


@router.get("/ps")
async def ollama_ps():
    try:
        models = await _vldr._bk_ps()
        result = []
        for m in models:
            vram = m.get("size_vram", 0)
            total = m.get("size", 0)
            result.append({
                "name": m.get("name", ""),
                "size_vram": vram,
                "size_total": total,
                "size_vram_gb": round(vram / 1024**3, 2),
                "size_total_gb": round(total / 1024**3, 2),
                "expires_at": m.get("expires_at", ""),
                # VRAM-HEADROOM (2026-10-27): a load that only just fits runs
                # slow once the KV cache grows. The loader records it here.
                "warning": _slot_warning(m.get("name", "")),
            })
        return {"models": result, "count": len(result)}
    except Exception as e:
        return JSONResponse({"models": [], "error": str(e)}, status_code=200)


@router.get("/status")
async def vram_status(req: Request):
    now = time.time()
    if now - _vram_status_cache["ts"] < _VRAM_STATUS_CACHE_TTL and _vram_status_cache["payload"] is not None:
        if req.headers.get("If-None-Match") == _vram_status_cache["etag"]:
            return Response(status_code=304, headers={"ETag": _vram_status_cache["etag"], "Cache-Control": "max-age=5"})
        return JSONResponse(content=_vram_status_cache["payload"],
                           headers={"ETag": _vram_status_cache["etag"], "Cache-Control": "max-age=5"})
    try:
        raw_models = await _vldr._bk_ps()
    except Exception:
        raw_models = []

    _raw = settings.get("vram_budget_gb")
    budget_gb = float(_raw) if _raw is not None else DEFAULT_VRAM_BUDGET_GB
    models = []
    loaded_names = set()
    for m in raw_models:
        name = m.get("name", "")
        loaded_names.add(name)
        lookup = _VRAM_LOOKUP_GB.get(name)
        if lookup is None:
            lookup = next(
                (v for k, v in _VRAM_LOOKUP_GB.items()
                 if name.startswith(k.split(":")[0] + ":") and k.split(":")[-1] == name.split(":")[-1]),
                None
            )
        if lookup is None:
            name_base = name.split(":")[0]
            lookup = next(
                (v for k, v in _VRAM_LOOKUP_GB.items()
                 if name_base == k.split(":")[0]),
                None
            )
        vram_gb = lookup if lookup is not None else round(m.get("size_vram", 0) / 1024**3, 2)
        models.append({
            "name": name,
            "vram_gb": vram_gb,
            "total_gb": round(m.get("size", 0) / 1024**3, 2),
            "expires_at": m.get("expires_at", ""),
            "from_lookup": lookup is not None,
        })

    used_gb = sum(m["vram_gb"] for m in models)

    if _state.pipeline:
        agent_to_model = {k: registry_get(k) for k in _state.pipeline.agents}
    else:
        agent_to_model = {}
    loaded_agents = {}
    for agent_key, model_name in agent_to_model.items():
        name_base = model_name.split(":")[0]
        matched = next((ln for ln in loaded_names if ln.split(":")[0] == name_base), None)
        if matched:
            loaded_agents.setdefault(matched, []).append(agent_key)

    _judge_model = _state._registry.get("judge", "")
    judge_gb = round(_VRAM_LOOKUP_GB.get(_judge_model, 2.5), 1)
    budget_eff = budget_gb - 0.4
    solo_mode = False
    if models:
        _judge_base = _judge_model.split(":")[0] if _judge_model else ""
        non_judge = [m["vram_gb"] for m in models if m["name"].split(":")[0] != _judge_base]
        if non_judge:
            biggest = max(non_judge)
            solo_mode = (biggest + judge_gb > budget_eff)

    # ORPHAN-DETECT (2026-09-20): llama-server processes holding no VRAM
    # model (zombie after a restart — mmap RAM only, no port) are invisible
    # to the models list but still eat RAM/CPU. The Force Kill button shows
    # whenever a llama-server process exists without a matching loaded slot.
    _llama_procs = -1
    try:
        import subprocess as _sp
        if os.name == "nt":
            _r = await asyncio.to_thread(
                _sp.run, ["tasklist", "/FI", "IMAGENAME eq llama-server.exe"],
                capture_output=True, text=True, timeout=8,
                encoding="utf-8", errors="replace")
            _llama_procs = sum(1 for _l in _r.stdout.splitlines()
                               if "llama-server.exe" in _l)
        else:
            _r = await asyncio.to_thread(
                _sp.run, ["pgrep", "-c", "-x", "llama-server"],
                capture_output=True, text=True, timeout=8)
            _llama_procs = int((_r.stdout or "0").strip() or 0)
    except Exception:
        _llama_procs = -1

    _det_mib = _detect_gpu_total_vram_mib() if callable(_detect_gpu_total_vram_mib) else None
    detected_vram_gb = round(_det_mib / 1024.0, 1) if _det_mib and _det_mib > 0 else None

    payload = {
        "models": models,
        "used_gb": round(used_gb, 2),
        "budget_gb": budget_gb,
        "detected_vram_gb": detected_vram_gb,
        "pct": round(min(100, used_gb / budget_gb * 100), 1) if budget_gb else 0,
        "loaded_count": len(models),
        "loaded_agents": loaded_agents,
        "solo_mode": solo_mode,
        "judge_gb": judge_gb,
        "llama_procs": _llama_procs,
    }

    _etag_src = (f"{[m['name'] for m in models]}:{round(used_gb, 1)}:"
                 f"{round(budget_gb, 2)}:{_llama_procs}")
    etag = '"' + _hashlib.md5(_etag_src.encode()).hexdigest()[:12] + '"'
    _vram_status_cache["ts"] = time.time()
    _vram_status_cache["payload"] = payload
    _vram_status_cache["etag"] = etag
    if req.headers.get("If-None-Match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "max-age=5"})
    return JSONResponse(content=payload, headers={"ETag": etag, "Cache-Control": "max-age=5"})


@router.get("/table")
async def vram_table():
    try:
        from backend.llama_vram_table import VRAM_GB, moe_cfg_for
        # PROFILE-MERGE (2026-10-31, audit): the static dict has no profile
        # models; the panel showed e.g. Groot at the 4.0 fallback.
        _out = dict(VRAM_GB)
        try:
            from model_configs import models_registry as _reg
            for _name in list(_reg._ensure_cache()):
                _cfg = moe_cfg_for(_name)
                if _cfg and _cfg.get("source") == "profile":
                    _out.setdefault(_name, round(float(_cfg["active_gpu_gb"]), 2))
        except (ImportError, AttributeError) as exc:
            logger.warning("[VRAM] profile merge skipped: %s", exc)
        return JSONResponse(content={"vram_gb": _out})
    except ImportError:
        return JSONResponse(content={"vram_gb": _VRAM_LOOKUP_GB})


@router.get("/estimate")
async def vram_estimate(model: str = "", ctx: int = 4096):
    if not model:
        return JSONResponse({"error": "model required"}, status_code=400)
    try:
        from backend.llama_vram_table import (
            moe_base_gb_for_experts, moe_cfg_for, vram_of, vram_of_moe, vram_of_with_ctx,
        )
        # moe_cfg_for: same exact/-ud/prefix resolution as vram_of_moe — the
        # estimate shown in the UI must agree with the pre-flight gate.
        _moe = moe_cfg_for(model)
        if _moe:
            total = vram_of_moe(model, int(ctx))
            base_gb = moe_base_gb_for_experts(model, _moe)
            kv_gb = round(max(0, total - base_gb), 2)
            ram_gb = round(20.6, 1)
        else:
            total = vram_of_with_ctx(model, int(ctx))
            base = float(vram_of(model))
            kv_gb = round(max(0, total - base), 2)
            ram_gb = 0.0
        return {"model": model, "ctx": int(ctx), "vram_gb": round(total, 2), "vram_kv_gb": kv_gb, "ram_gb": ram_gb}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


def _vram_log_scan(model: str = ""):
    """Sync log scan (runs in a worker thread, not on the event loop)."""
    import glob as _glob
    log_dir = Path(__file__).parent.parent / "logs"
    log_dir.mkdir(exist_ok=True)
    log_files = sorted(_glob.glob(str(log_dir / "llama_server_*.log")), key=os.path.getmtime, reverse=True)
    if not log_files:
        return {"error": "No log files found"}
    errors = []
    for lf in log_files[:6]:
        try:
            content = Path(lf).read_text(encoding="utf-8", errors="replace")
            if model and model not in content:
                continue
            for line in content.splitlines():
                ll = line.lower()
                if any(kw in ll for kw in ("error", "failed", "cuda error", "out of memory", "oom",
                                              "invalid", "cannot", "unable", "exception", "traceback")):
                    errors.append(line.strip()[:200])
        except (OSError, ValueError, TypeError) as exc:
            logger.debug("VRAM log scan skipped %s: %s", lf, exc)
    if errors:
        return {"error": errors[-1] if len(errors) == 1 else f"{len(errors)} errors: " + errors[-1]}
    return {"error": "No errors found in logs"}


@router.get("/log")
async def vram_log(model: str = ""):
    # Up to six complete logs synchronously in an async handler blocked the
    # event loop (2026-11-07 audit) - the scan is plain IO, move it off.
    return await asyncio.to_thread(_vram_log_scan, model)


@router.post("/budget")
async def set_vram_budget(req: Request):
    data = await req.json()
    gb = data.get("gb") or data.get("vram_budget_gb")
    logger.info("[VRAM-BUDGET] POST /vram/budget: raw gb=%s, data=%s", gb, data)
    if gb is None:
        return {"ok": False, "error": "No 'gb' value provided"}
    try:
        gb = float(gb)
    except (ValueError, TypeError):
        return {"ok": False, "error": f"Invalid value: {gb}"}
    if not (1.0 <= gb <= 256.0):
        return {"ok": False, "error": f"Value outside 1-256 GB: {gb}"}
    await _state.persist_settings_update(
        lambda s: s.__setitem__("vram_budget_gb", gb), save_fn=save_settings
    )
    try:
        from backend.runtime_flags import apply_runtime_flags as _sync_vram_budget
        _sync_vram_budget(settings, load_missing=False)
    except Exception as exc:
        logger.debug("runtime flag sync after VRAM budget change skipped: %s", exc)
    _invalidate_vram_status_cache()
    return {"ok": True, "vram_budget_gb": gb}


@router.get("/budget/debug")
async def vram_budget_debug():
    if not settings.get("debug_api_enabled", False):
        return JSONResponse({"error": "Debug API disabled"}, status_code=404)
    _result = {
        "in_memory": settings.get("vram_budget_gb"),
        "in_memory_type": type(settings.get("vram_budget_gb")).__name__,
    }
    try:
        _reloaded = load_settings()
        _result["reloaded"] = _reloaded.get("vram_budget_gb")
        _result["reloaded_type"] = type(_reloaded.get("vram_budget_gb")).__name__
    except Exception as e:
        _result["reloaded_error"] = str(e)
    try:
        import backend.llama_manager_utils as _lmu_dbg
        _result["lsm_VRAM_BUDGET_GB"] = getattr(_lmu_dbg, "VRAM_BUDGET_GB", "NOT_SET")
    except Exception as e:
        _result["lsm_error"] = str(e)
    try:
        _BASE = Path(__file__).parent.parent
        _sf = _BASE / "settings.json"
        if _sf.exists():
            import json as _json_dbg
            _raw = _json_dbg.loads(_sf.read_text(encoding="utf-8"))
            _result["file_raw"] = _raw.get("vram_budget_gb")
            _result["file_keys_sample"] = list(_raw.keys())[:20]
        else:
            _result["file_error"] = "settings.json not found at " + str(_sf)
    except Exception as e:
        _result["file_error"] = str(e)
    return _result


@router.post("/preload_judge")
async def ollama_preload_judge():
    try:
        if not _state.pipeline:
            return JSONResponse({"ok": False, "error": "Pipeline not initialized"}, status_code=400)
        judge = _state.pipeline.agents.get("judge")
        if not judge or not judge.model:
            return JSONResponse({"ok": False, "error": "No judge configured"}, status_code=400)
        _pj_ctx = _get_num_ctx(judge.model)
        await _bk_load(judge.model, keep_alive="10m", num_ctx=_pj_ctx)
        _invalidate_vram_status_cache()
        return {"ok": True, "model": judge.model}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@router.post("/load")
async def ollama_load(req: Request):
    model = ""
    _load_ctx = None
    try:
        data = await req.json()
        model = data.get("model", "")
        keep_alive = data.get("keep_alive")
        if keep_alive is None or str(keep_alive).strip() == "":
            keep_alive = settings.get("default_keep_alive") or "10m"
        if not model:
            return JSONResponse({"error": "model missing"}, status_code=400)
        # CTX-PARAM (2026-10-26, measurement finding): accept an explicit
        # num_ctx like /vram/estimate already does. CTX-SOURCE (2026-10-27):
        # the resolver (_get_num_ctx_with_source) is profile-aware now, so
        # the source is reported precisely (request > settings > profile >
        # table > default) and logged below - a profile num_ctx that
        # silently degrades to 4096 is visible in the log. DEAD-INIT
        # (2026-10-28, audit): the two initializers below were written but
        # always overwritten before any read.
        try:
            _load_ctx = int(data.get("num_ctx") or data.get("ctx") or 0) or None
        except (TypeError, ValueError):
            _load_ctx = None
        if _load_ctx is not None:
            _ctx_src = "request"
        else:
            _load_ctx, _ctx_src = _get_num_ctx_with_source(model)
        if _load_ctx is None:
            # neither a caller value nor a profile/settings/table match: the
            # loader applies CONTEXT_SIZE_DEFAULT (4096) as --ctx-size, so
            # report THAT instead of null or a wrong "llama-server default"
            # label (the engine chooses it, not llama-server).
            _load_ctx = 4096
            _ctx_src = "default"
        logger.info("[VRAM-LOAD] %s ctx=%d ctx_source=%s",
                    model, _load_ctx, _ctx_src)
        await _bk_load(model, keep_alive=keep_alive, num_ctx=_load_ctx)
        _invalidate_vram_status_cache()
        return {"ok": True, "model": model, "keep_alive": keep_alive,
                "num_ctx": _load_ctx, "ctx_source": _ctx_src}
    except Exception as e:
        logger.exception("[VRAM-LOAD-ERROR] Failed to load %s (ctx=%s): %s", model, _load_ctx, e)
        return JSONResponse({"ok": False, "error": short_load_error(e)}, status_code=500)


@router.post("/unload")
async def ollama_unload(req: Request):
    try:
        data = await req.json()
        model = data.get("model", "")
        if not model:
            return JSONResponse({"error": "model missing"}, status_code=400)
        await _bk_evict(model)
        _invalidate_vram_status_cache()
        return {"ok": True, "model": model}
    except Exception as e:
        import traceback
        logger.error("[VRAM-UNLOAD-500] %s\n%s", e, traceback.format_exc())
        return JSONResponse({"ok": False, "error": str(e), "tb": traceback.format_exc()[-500:]}, status_code=500)


@router.post("/preload_pipeline")
async def ollama_preload_pipeline():
    try:
        keep = settings.get("default_keep_alive", "10m")
        seen = set()
        models_to_load = []
        if _state.pipeline:
            for a in sorted(_state.pipeline.agents.values(), key=lambda x: _VRAM_LOOKUP_GB.get(x.model, 99)):
                if a.model not in seen:
                    seen.add(a.model)
                    models_to_load.append(a.model)
        results = {}
        for model in models_to_load:
            try:
                _pp_ctx = _get_num_ctx(model)
                await _bk_load(model, keep_alive=keep, num_ctx=_pp_ctx)
                results[model] = "loaded"
            except Exception as e:
                results[model] = f"error: {str(e)[:200]}"
        _invalidate_vram_status_cache()
        return {"ok": all(r == "loaded" for r in results.values()), "results": results}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
