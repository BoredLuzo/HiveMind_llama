# HiveMind — Local Multi-Agent AI Coding Assistant
from __future__ import annotations
import asyncio
from collections import deque
import itertools
from utils.bg_tasks import spawn  # noqa: E402
# Windows: Proactor loop for subprocess compatibility.
import sys as _sys_early
from pathlib import Path as _Path_early
_PROJECT_ROOT = str(_Path_early(__file__).parent.resolve())
if _PROJECT_ROOT not in _sys_early.path:
    _sys_early.path.insert(0, _PROJECT_ROOT)
if _sys_early.platform == "win32":
    import warnings as _warnings_early
    _warnings_early.filterwarnings("ignore", message=".*WindowsProactorEventLoopPolicy.*", category=DeprecationWarning)
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
import core.state as _state
from core.state import (
    registry_get, apply_settings_to_pipeline,
    _ws_configure, _refresh_safe_profile_policy,
)
import json
import logging
import traceback
import os
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
import time
import re
import threading
import contextvars as _contextvars
from typing import Any

# QUIET-POLL (2026-09-19): the UI polls /approval/pending every 2 s while a
# run streams (card recovery after a page reload, ask_user and destructive
# gate included). Those access-log lines carry no signal — drop them from
# the console. Added as a filter on the uvicorn access logger, which keeps
# it alive across uvicorn's own logging reconfiguration.
class _AccessPollQuietFilter(logging.Filter):
    def filter(self, record):
        _m = record.getMessage()
        if "/approval/pending/" in _m:
            return False
        # RUN-JOURNAL tail polls every 2 s while reattached — no signal either
        if "/run/journal" in _m:
            return False
        return True

logging.getLogger("uvicorn.access").addFilter(_AccessPollQuietFilter())

from core.duo_helpers import DEFAULT_VRAM_BUDGET_GB

# ─── Shadow-Def Replacements: imports from extracted modules ───
from vision.preprocess import init_vision_preprocess
from vision.preprocess import _vision_cfg
from core.duo_config import DuoConfig

# ─── Shadow-Def Imports from tools modules ───
from tools.runner import _run_inline_tool as _run_inline_tool_runner
from context.chat import (
    init_chat_context,
)
from context.resume import (
    init_resume_deps,
)
from context.compression import init_compression
from context.pause_state import init_pause_state
from infra.run_control import (
    init_run_control,
    _clear_abort_event,
    _is_aborted,
    run_is_watched,
)
from infra.run_counter import init_run_counter
from infra.token_stats import (
    init_token_stats,
)
from learning.insights import init_insights

_files_read_in_run: _contextvars.ContextVar[set | None] = _contextvars.ContextVar("_files_read_in_run", default=None)
import httpx
from utils.httpx_utils import LOCAL_HTTP as _LOCAL_HTTP
from pathlib import Path

# SINGLE SOURCE (2026-11-05): the version lives in core/version.py —
# infra/mcp_client and infra/lsp_client import it without pulling in server.
from core.version import HIVEMIND_VERSION

# UPDATE-COMPAT (2026-11-07): update.bat shipped with <=1.5.5 reads the
# version from THIS file (Select-String, first match) before applying a zip.
# The literal below is text only — core/version.py stays the executable
# source. Keep it in sync; test_split_audit_fixes (h2) pins the match.
# HIVEMIND_VERSION = "1.9.0"

# ─── Early logger definition ───
logger = logging.getLogger("hivemind.server")
_logger = logger
# llama.cpp-Backend
from backend import (
    BACKEND as _BACKEND, BACKEND_HOST as OLLAMA_HOST,
    api_ps as _api_ps,
    api_generate_load as _api_gen_load,
)
try:
    from backend.llama_compat import force_kill_all as _force_kill_all
except ImportError:
    _force_kill_all = None
from hive_functions.test_runner import run_tests as _run_test_suite, TestResult as _TestResult
from hive_functions.chunking import (
    load_resume_data,
    build_resume_block,
    # File signature helpers
    build_file_signature,
    file_signature_matches,
)
print(f"Hivemind v{HIVEMIND_VERSION} | Backend: {_BACKEND.upper()} ({OLLAMA_HOST})")

# ─── Pre-Explore Cache ───────────────────────────────────────────────────────────
# State + functions imported from explore.cache (via init_explore_cache dependency injection).

# ─── Early stubs: _cache_lock / _chats_cache ───
_cache_lock: threading.Lock = threading.Lock()
_chats_cache: dict = {}
_state._cache_lock = _cache_lock
_state._chats_cache = _chats_cache


_chat_abort_registry: dict[str, asyncio.Event] = {}
_chat_abort_lock: asyncio.Lock | None = None


# ─── Until-Finished: Budget-Resolver ───────────────────────────────────────────


from tools.websearch import (
    _safe_web_search,
    _safe_web_fetch,
)

_state._safe_web_search = _safe_web_search
# ─── Parallel Pre-Explore ───────────────────────────────────────────────────────
async def _bk_ps() -> list[dict]:
    """Currently loaded models."""
    return await _api_ps()


from fastapi import Depends, FastAPI, Request, HTTPException
from fastapi.staticfiles import StaticFiles

# ─── API-Router (endpoint organisation) ───
from routers import automap_router
from routers import automations_router
from routers import chats_router
from routers import config_router
from routers import context_router
from routers import core_router
from routers import git_router
from routers import learning_router
from routers import soul_router
from routers import vision_router
from routers import vram_router
from routers import mcp_router
from routers import websearch_router
from routers import skills_router
from routers import debug_router, models_router, openai_compat_router, voice_router, gateway_router
from fastapi.responses import (HTMLResponse, StreamingResponse, JSONResponse,
                            FileResponse, Response)

# ─── Uvicorn Access-Log Filter ──────────────────────────────────────────────────
from infra.log_noise import _install_uvicorn_noise_filter
from infra.request_body import empty_body_answer, require_json_object

_install_uvicorn_noise_filter()

from hive_functions.pipeline import Pipeline
from hive_functions.hivemind_feature.ast_tools import (
    get_signatures_report,
    edit_ast_file,
    find_references_report,
)
from hive_functions.memory import Memory
from hive_functions.prompts import (
    VISION_PREPROCESS_PROMPT,
)

_MAX_TREE_DEPTH = 4
_MAX_TREE_FILES = 200
from hive_functions.language_config import LANGUAGE_RUNNERS as _LANGUAGE_RUNNERS, detect_language as _detect_language
from settings import (
    is_settings_file_corrupt, load_settings_at_start, save_settings
)
from model_configs import (
    init_base_configs, get_effective_config
)
from routing.model_automap import (
    is_valid_preprocessing_model,
)

# ─── Model Capability Overrides (P1 FIX) ─────────────────────────────────────────
# Canonical implementation: core/model_sampling._model_profile
# (hardcoded hints + user config from model_configs/models/*.json + cap overrides).

# ─── Websearch ───────────────────────────────────────────────────────────────────
try:
    from tools import websearch as _websearch  # type: ignore
    _WEBSEARCH_AVAILABLE = True
except ImportError:
    _websearch = None  # type: ignore
    _WEBSEARCH_AVAILABLE = False

try:
    from hive_functions.git_tools import (
        exec_git_commit,
        exec_git_reset,
        exec_git_checkout,
        exec_git_stash,
        exec_git_status_detailed,
    )
    _GIT_TOOLS_AVAILABLE = True
except ImportError:
    _GIT_TOOLS_AVAILABLE = False
    exec_git_commit = None           # type: ignore[assignment,misc]
    exec_git_reset = None
    exec_git_checkout = None
    exec_git_stash = None
    exec_git_status_detailed = None
    _logger.warning("[GIT] hive_functions/git_tools.py not found - Git features disabled")

# -- Bootstrap -------------------------------------------------

THIS_FILE = Path(__file__)
app      = FastAPI(dependencies=[Depends(require_json_object)])
app.add_exception_handler(json.JSONDecodeError, empty_body_answer)

# ── CSRF/origin protection ────────────────────────────────────────────────────
# State-changing requests with an Origin header are only allowed from the same
# origin (origin host == host header). Blocks CSRF from arbitrary websites —
# including the "text/plain" variant without preflight, which would otherwise
# allow RCE via /internal/tool/exec. Non-browser clients (curl, httpx, MCP,
# CLI) send no Origin header and stay unaffected.

from infra.security import _csrf_origin_guard, _external_bind_guard

app.middleware("http")(_csrf_origin_guard)
# EXTERNAL-BIND GUARD (2026-10-21): active only when run.py resolved a
# non-loopback HIVEMIND_HOST - remote clients need the internal token.
app.middleware("http")(_external_bind_guard)

_static_dir = THIS_FILE.parent / "static"
if _static_dir.is_dir():
    # STATIC-NO-CACHE (2026-10-20): every UI deploy was invisible until a manual
    # Ctrl+F5 - the browser kept app.js from cache (the ?v= token only changes
    # when someone remembers to bump it). Revalidate instead: the 304 is cheap.
    @app.middleware("http")
    async def _static_no_cache(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response

    app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")
memory   = Memory(THIS_FILE.parent / "memory.json")  # FIX: persistent
# Ensure object identity: core.state.settings and server.py must use the SAME
# settings basis.
settings = _state.settings
settings.clear()
settings.update(load_settings_at_start())
_SESSIONS_DIR = Path(os.environ.get("HIVEMIND_SESSIONS_DIR", str(THIS_FILE.parent / "sessions"))).expanduser()
_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
_state._SESSIONS_DIR = _SESSIONS_DIR
init_pause_state(_SESSIONS_DIR)
_logger.info("[VRAM-BUDGET] Startup: settings['vram_budget_gb'] = %s (type=%s)",
             settings.get("vram_budget_gb"), type(settings.get("vram_budget_gb")).__name__)
def _sync_backend_runtime_config(cfg: dict | None = None) -> None:
    """Sync settings -> backend runtime globals across llama backend modules."""
    try:
        from backend.runtime_flags import apply_runtime_flags as _apply_rf
        import backend.llama_config as _lc_init

        _src_settings = cfg if isinstance(cfg, dict) else settings
        _boot_settings = dict(_src_settings)
        if _boot_settings.get("vram_budget_gb") is None:
            _boot_settings["vram_budget_gb"] = DEFAULT_VRAM_BUDGET_GB
        _boot_settings.setdefault("vram_preflight_gate", True)
        # Support legacy unprefixed alias keys only when canonical keys are absent.
        for _legacy_k, _canon_k in (
            ("kv_cache_type", "llama_kv_cache_type"),
            ("max_slots", "llama_max_slots"),
            ("gpu_device", "llama_gpu_device"),
            ("vram_pre_flight_margin_mib", "vram_preflight_margin_mib"),
        ):
            if _canon_k not in _boot_settings and _boot_settings.get(_legacy_k) is not None:
                _boot_settings[_canon_k] = _boot_settings[_legacy_k]
        _apply_rf(_boot_settings)

        _gb = str(_src_settings.get("gpu_backend", "") or "").strip().lower()
        # ENV-WINS (2026-09-19): HIVEMIND_GPU_BACKEND overrides settings.json.
        if str(os.environ.get("HIVEMIND_GPU_BACKEND", "") or "").strip():
            if _gb:
                _logger.info(
                    "gpu_backend: settings.json '%s' ignored — HIVEMIND_GPU_BACKEND env wins",
                    _gb,
                )
            _gb = ""
        if _gb in ("vulkan", "cuda", "rocm", "cpu"):
            _lc_init.sync_runtime_backend(_gb)
    except (ImportError, AttributeError, ValueError, TypeError, OSError) as _sync_err:
        _logger.debug("Backend runtime sync skipped: %s", _sync_err)


_sync_backend_runtime_config()
_refresh_safe_profile_policy()

init_base_configs(THIS_FILE)

_pipeline_run_counter_file = THIS_FILE.parent / "run_counter.json"
# In-Memory Counter-Cache.
_run_counter_cache: int | None = None
_run_counter_lock = threading.RLock()


pipeline = Pipeline(memory=memory)

_state.init_state(pipeline_obj=pipeline, memory_obj=memory, settings_dict=settings)

# ─── Token Tracker ─────────────────────────────────────────────────────────────
# Tracks generated tokens per run and aggregates daily stats.
# Persisted to token_stats.json ─ survives restarts.

_TOKEN_STATS_FILE = THIS_FILE.parent / "token_stats.json"
_token_stats_lock = threading.Lock()


# -- Soul ------------------------------------------------------

# HIVEMIND_SOUL, PEER_RATING_PROMPT, VISION_AGENT_PROMPT etc. ─ imported from hive_functions.prompts above.


# -- Runtime Model Registry ------------------------------------

REGISTRY_FILE = THIS_FILE.parent / "runtime_models.json"

def _load_registry() -> dict:


    base = {k: a.model for k, a in pipeline.agents.items()}
    if REGISTRY_FILE.exists():
        try:
            stored = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
            for k, v in stored.items():
                if k not in base:   # adopt extra keys from runtime, never overwrite settings
                    base[k] = v
        except (OSError, ValueError, TypeError, AttributeError) as _reg_err:
            _logger.warning("Failed to load runtime registry %s: %s", REGISTRY_FILE, _reg_err)
    return base

_registry: dict = _load_registry()

_state.init_state(
    registry_dict=_registry, registry_file=REGISTRY_FILE,
    websearch_available=_WEBSEARCH_AVAILABLE, websearch_obj=_websearch,
)
_state._GIT_TOOLS_AVAILABLE = _GIT_TOOLS_AVAILABLE
_state.exec_git_reset = exec_git_reset
_state.exec_git_checkout = exec_git_checkout
_state.exec_git_stash = exec_git_stash
_state.exec_git_status_detailed = exec_git_status_detailed

# Websearch config after init_state (state._ws_configure reads state globals).
if _WEBSEARCH_AVAILABLE:
    _ws_configure(
        host     = settings.get("searxng_host", "http://localhost:8888"),
        enabled  = settings.get("pipeline_websearch_enabled", False)
                   or settings.get("duo_websearch_enabled", False),
        engines  = settings.get("searxng_engines"),
        language = settings.get("searxng_language"),
    )

def _auto_resolve_empty_model_defaults(cfg: dict) -> None:
    """Resolve empty vision_agent_model and subagent_lite_model_ladder from installed GGUFs."""
    if not isinstance(cfg, dict):
        return
    try:
        from routing.model_automap import (
            pick_installed_small_tool_models,
            pick_installed_vision_model,
        )
        if not str(cfg.get("vision_agent_model") or "").strip():
            vis_model = pick_installed_vision_model()
            if vis_model:
                cfg["vision_agent_model"] = vis_model
                _logger.info("Auto-resolved empty vision_agent_model -> %s", vis_model)
        if not cfg.get("subagent_lite_model_ladder"):
            ladder = pick_installed_small_tool_models()
            if ladder:
                cfg["subagent_lite_model_ladder"] = ladder
                _logger.info("Auto-resolved empty subagent_lite_model_ladder -> %s", ladder)
    except (ImportError, OSError, RuntimeError, ValueError, TypeError) as _auto_err:
        _logger.debug("Empty model default auto-resolve skipped: %s", _auto_err)


_auto_resolve_empty_model_defaults(settings)
apply_settings_to_pipeline(settings)

# (Ollama size_vram includes KV cache + activations ─ too high)
try:
    from backend.llama_vram_table import VRAM_GB as _VRAM_LOOKUP_GB
    if not _VRAM_LOOKUP_GB:
        raise ValueError("VRAM_LOOKUP_GB is empty")
except (ImportError, ValueError) as e:
    import logging as _vram_log
    _vram_log.warning(f"VRAM table import/load failed ({type(e).__name__}), deriving from installed GGUFs")
    _VRAM_LOOKUP_GB: dict[str, float] = {}
    try:
        from backend.llama_models import list_available_models as _list_avail_vram
        from routing.model_automap import _estimate_vram_gb_for_model as _est_vram_gb
        for _im in _list_avail_vram() or []:
            _VRAM_LOOKUP_GB[_im] = float(_est_vram_gb(_im))
    except (ImportError, OSError, RuntimeError, ValueError, TypeError) as _vf_err:
        _vram_log.debug("Dynamic GGUF VRAM fallback skipped: %s", _vf_err)

# CTX-RESOLVER-ONE (2026-10-28, audit): this used to be a second full
# resolver (own ctx_overrides reader + hive table lookup) next to
# core.state._get_num_ctx_with_source - the chat path and the load path
# could disagree. One resolver now: core.state, which layers
# settings-overrides > model profile > family table and reports the source.
def _get_num_ctx(model: str, agent_role: str | None = None) -> int | None:
    from core.state import _get_num_ctx_with_source
    return _get_num_ctx_with_source(model, agent_role)[0]


# the family tables live in hive_functions/num_ctx_config.py - without it
# the resolver falls back to the model profiles only, which can overflow
# the KV cache on models without a profile entry.
try:
    import hive_functions.num_ctx_config  # noqa: F401
except ImportError:
    logging.getLogger("hivemind").warning(
        "num_ctx_config.py not found - num_ctx limits disabled! "
        "KV-cache overflow possible. Please put num_ctx_config.py into the main directory."
    )


# CYCLE-BREAK (2026-11-05): the implementation lives in core/llm_stream.py
# (peer_ratings/chat_route/chat_run import it there directly). server.py uses
# it only for the compression injection below.
from core.llm_stream import _pipeline_chat_stream  # noqa: E402


async def _mcp_startup_refresh() -> None:
    """Start the configured MCP servers once at boot (best effort).

    Runs as a background task so a slow or broken server cannot delay boot.
    Without it the tool list stayed empty until someone POSTed /mcp/reload.
    """
    try:
        from infra import mcp_client
        if not mcp_client.enabled():
            return
        status = await mcp_client.refresh()
        _logger.info("[MCP] startup: %s",
                     ", ".join(f"{s['name']}={'ok' if s['ok'] else s['error'][:40]}"
                               for s in status.get("servers") or []) or "no servers")
    except (ImportError, OSError, ValueError, RuntimeError, KeyError,
            TypeError, AttributeError) as exc:
        _logger.info("[MCP] startup refresh skipped: %s", exc)


_tts_idle_reaper_task: asyncio.Task | None = None


async def _tts_idle_reaper_tick() -> None:
    """Run one idle-eviction check for both Pocket TTS and Underdog Woof."""
    try:
        from core import tts_engine as _tts_eng
        await asyncio.to_thread(_tts_eng._maybe_idle_stop, settings)
        from core import tts_woof as _tts_woof
        _tts_woof.maybe_idle_stop(_tts_eng.resolve_idle_stop(settings))
    except (ImportError, OSError, RuntimeError, ValueError, TypeError) as _tts_exc:
        _logger.debug("[TTS] idle reaper tick skipped: %s", _tts_exc)


async def _tts_idle_reaper_loop() -> None:
    """Periodically evict idle TTS backends based on tts_idle_stop_s."""
    while True:
        await asyncio.sleep(60.0)
        await _tts_idle_reaper_tick()


@app.on_event("shutdown")
async def _shutdown():
    """Clean shutdown: terminate all llama-server processes."""
    global _tts_idle_reaper_task
    _logger.info("[Hivemind] Shutdown ─ terminating all llama-server processes…")
    if _tts_idle_reaper_task is not None:
        _tts_idle_reaper_task.cancel()
        try:
            await _tts_idle_reaper_task
        except asyncio.CancelledError:
            _logger.debug("[TTS] idle reaper cancelled")
        _tts_idle_reaper_task = None
    try:
        from scheduler.manager import get_manager as _get_auto_mgr
        _am = _get_auto_mgr()
        if _am is not None:
            await _am.stop()
            _logger.info("[AUTOMATION] scheduler stopped")
    except (ImportError, RuntimeError, OSError, ValueError, AttributeError,
            TypeError) as _auto_stop_exc:
        _logger.debug("[AUTOMATION] scheduler stop failed: %s", _auto_stop_exc)
    if _force_kill_all:
        try:
            _fk = _force_kill_all()
            if asyncio.iscoroutine(_fk):
                await _fk
        except Exception as _fk_err:
            _logger.debug("Shutdown force_kill_all skipped: %s", _fk_err)
    try:
        from backend.llama_server_manager import manager as _sm
        await _sm.shutdown()
    except Exception as _se:
        _logger.debug("[Hivemind] Manager-shutdown error: %s", _se)
    try:
        from core import tts_engine as _tts_mod
        _tts_mod.stop(force=True)
    except (ImportError, OSError, RuntimeError, ValueError, AttributeError) as _tts_stop_exc:
        _logger.debug("[Hivemind] TTS shutdown skipped: %s", _tts_stop_exc)
    try:
        from core import stt_engine as _stt_mod
        _stt_mod.stop_warm()
    except (ImportError, OSError, RuntimeError, ValueError, AttributeError) as _stt_stop_exc:
        _logger.debug("[Hivemind] STT shutdown skipped: %s", _stt_stop_exc)
    try:
        from core.llm_transport import close_shared_local_client as _close_llm_http
        await _close_llm_http()
    except (ImportError, OSError, RuntimeError) as _lte:
        _logger.debug("[Hivemind] LLM transport HTTP close skipped: %s", _lte)
    try:
        # MCP children are separate processes; without this they survive the
        # engine and pile up on the next start.
        from infra import mcp_client as _mc
        await _mc.close_all()
        _logger.info("[Hivemind] MCP client: server processes closed")
    except (ImportError, OSError, ValueError, RuntimeError,
            AttributeError) as _mce:
        _logger.debug("[Hivemind] MCP shutdown error: %s", _mce)
    try:
        # LSP children (pyright/gopls/rust-analyzer) are separate processes
        # too; close_all() was only called from tests before 2026-10-31.
        from tools.handlers.lsp import _MANAGERS as _lsp_managers
        _lsp_loop_id = id(asyncio.get_running_loop())
        _lsp_keys = [k for k in list(_lsp_managers)
                     if isinstance(k, tuple) and len(k) == 2
                     and k[1] == _lsp_loop_id]
        _lsp_live = [_lsp_managers.pop(k) for k in _lsp_keys]
        for _lm in _lsp_live:
            try:
                await asyncio.wait_for(_lm.close_all(), timeout=10.0)
            except (OSError, RuntimeError, ValueError, AttributeError,
                    asyncio.TimeoutError) as _lme:
                _logger.debug("[Hivemind] LSP manager close error: %s", _lme)
        if _lsp_live:
            _logger.info("[Hivemind] LSP: %d language-server manager(s) closed",
                         len(_lsp_live))
    except (ImportError, AttributeError) as _lspe:
        _logger.debug("[Hivemind] LSP shutdown error: %s", _lspe)
    if not bool(settings.get("image_uploads_persistent", False)):
        try:
            from context.chat import clear_all_image_context as _clear_imgs_all
            _clear_imgs_all(_SESSIONS_DIR)
        except (ImportError, OSError, ValueError):
            pass
# Flush pending writes on shutdown (preserve settings_saved_at so clean exit does not mark preset stale).
    if is_settings_file_corrupt():
        _logger.error(
            "[Hivemind] settings.json on disk is corrupt JSON — skipping shutdown save "
            "to preserve the existing file for manual recovery.")
    else:
        try:
            save_settings(settings, saved_at=settings.get("settings_saved_at"))
        except Exception as _e:
            _logger.debug("[Hivemind] flush_settings error: %s", _e)
    if _WEBSEARCH_AVAILABLE and _websearch is not None:
        try:
            await _websearch.shutdown()
        except Exception as _e:
            _logger.debug("[Hivemind] websearch.shutdown error: %s", _e)
    try:
        from tools.background import stop_all_background
        await asyncio.to_thread(stop_all_background)
    except (ImportError, OSError, RuntimeError, ValueError, TypeError) as _be:
        _logger.debug("[Hivemind] background shutdown error: %s", _be)
    try:
        from tools.browser import close_browser
        close_browser()
    except Exception as _e:
        _logger.debug("[Hivemind] browser shutdown error: %s", _e)
    _logger.info("[Hivemind] Shutdown complete.")


@app.on_event("startup")
async def _startup():


    global S_models_cache

    # IMAGE-CONTEXT-LIFETIME (2026-11-04): chat images survive while the
    # engine runs; a restart wipes them unless the persistent-uploads toggle
    # is on. A hard crash is covered on the next start.
    if not bool(settings.get("image_uploads_persistent", False)):
        try:
            from context.chat import clear_all_image_context as _clear_imgs_all
            _clear_imgs_all(_SESSIONS_DIR)
        except (ImportError, OSError, ValueError):
            pass

    # UX (2026-10-24): open the browser once the server is up — but ONLY
    # when the interactive launcher asked for it (HIVEMIND_OPEN_BROWSER=1).
    # Headless watchdog restarts must not spawn browser windows.
    if os.environ.get("HIVEMIND_OPEN_BROWSER", "").strip().lower() in ("1", "true", "yes"):
        def _open_browser():
            try:
                from routers.core import launch_ui_browser as _launch_ui_browser
                _p = (
                    os.environ.get("HIVEMIND_BOUND_PORT")
                    or os.environ.get("HIVEMIND_PORT")
                    or settings.get("server_port")
                    or 8001
                )
                _launch_ui_browser(
                    f"http://localhost:{_p}",
                    low_vram_app=bool(settings.get("ui_low_vram_app_window", False)),
                )
            except (ImportError, OSError, ValueError) as _exc_s:
                _logger.debug("Auto-open browser skipped: %s", _exc_s)
        _browser_timer = threading.Timer(1.5, _open_browser)
        _browser_timer.daemon = True   # never block interpreter exit
        _browser_timer.start()

    # [MEM] baseline right after boot (2026-10-31): the commit-charge line
    # every load/evict/run-end snapshot is compared against.
    try:
        from utils.mem_watch import log_snapshot as _mem_snap
        _mem_snap("startup")
    except Exception as _ms_err:
        _logger.debug("Startup mem snapshot skipped: %s", _ms_err)

    # AUTOMATIONS (2026-11-05): engine-owned scheduler. Jobs live outside
    # settings/presets and fire as normal /stream runs into their own chat.
    try:
        if not bool(settings.get("automations_enabled", True)):
            _logger.info("[AUTOMATION] scheduler disabled by settings")
        else:
            from scheduler.manager import init_manager as _init_automations
            # BOUND-PORT (2026-11-05 audit): run.py exports the REAL port
            # (HIVEMIND_PORT override / busy-port fallback); the settings
            # value alone could point at another HiveMind instance.
            _auto_port = int(os.environ.get("HIVEMIND_BOUND_PORT") or
                             settings.get("server_port") or 8001)
            _auto_mgr = _init_automations(
                Path(__file__).resolve().parent / "automations.json",
                f"http://127.0.0.1:{_auto_port}")
            spawn(_auto_mgr.start())
            _logger.info("[AUTOMATION] scheduler started on port %d (%d job(s))",
                         _auto_port, len(_auto_mgr.store.jobs()))
    except (ImportError, RuntimeError, OSError, ValueError, AttributeError,
            TypeError) as _auto_exc:
        _logger.warning("[AUTOMATION] scheduler not started: %s", _auto_exc)

    # MCP client: start the configured servers in the background (best
    # effort, a slow server must not delay boot).
    try:
        spawn(_mcp_startup_refresh())
    except (RuntimeError, AttributeError) as _mcp_err:
        _logger.debug("[Hivemind] MCP startup task not scheduled: %s", _mcp_err)

    global _tts_idle_reaper_task
    try:
        if _tts_idle_reaper_task is None or _tts_idle_reaper_task.done():
            _tts_idle_reaper_task = spawn(_tts_idle_reaper_loop())
    except (RuntimeError, AttributeError) as _tts_start_err:
        _logger.debug("[TTS] idle reaper task not scheduled: %s", _tts_start_err)

    # AGENT-MODEL-SANITIZE (2026-10-06, owner rule): persisted/default agent
    # models that are NOT on disk must not surface anywhere (UI selectors,
    # Telegram /setModel current, run bodies). Wipe them to unconfigured ONCE
    # at startup — runtime resolution re-picks from the DOWNLOADED models
    # (P9 fail-fast when nothing is downloaded). Guarded: only judged against
    # a models directory that actually contains GGUFs, so a scan hiccup can
    # never wipe every assignment.
    def _sanitize_agent_models() -> None:
        try:
            from settings import load_settings, save_settings
            from backend.llama_models import resolve_model_path
            from backend.llama_config import MODELS_DIR
            _s = load_settings()
            _ags = _s.get("agents")
            if not isinstance(_ags, dict):
                return
            try:
                from backend.llama_models import _walk_gguf_files
                if not Path(MODELS_DIR).exists() or not _walk_gguf_files(Path(MODELS_DIR)):
                    logger.info("[AGENT-MODEL-SANITIZE] models dir empty/missing — skip")
                    return
            except OSError:
                return
            _changed = False
            for _name, _cfg in sorted(_ags.items()):
                if not isinstance(_cfg, dict):
                    continue
                _m = str(_cfg.get("model") or "").strip()
                if not _m:
                    continue
                try:
                    _ok = bool(resolve_model_path(_m))
                except (OSError, ValueError, KeyError):
                    _ok = False
                if not _ok:
                    _cfg["model"] = ""
                    _changed = True
                    logger.warning(
                        "[AGENT-MODEL-SANITIZE] agents.%s: %r is not downloaded "
                        "— set to unconfigured (runtime re-picks from disk)",
                        _name, _m)
            if _changed:
                if is_settings_file_corrupt():
                    logger.error(
                        "[AGENT-MODEL-SANITIZE] settings.json on disk is corrupt JSON — "
                        "skipping automatic overwrite")
                else:
                    save_settings(_s)
                    logger.info("[AGENT-MODEL-SANITIZE] settings.json updated")
                if isinstance(_s.get("agents"), dict):
                    settings["agents"] = _s["agents"]
            _auto_resolve_empty_model_defaults(settings)
            apply_settings_to_pipeline(settings)
        except (ImportError, OSError, ValueError) as _san_exc:
            logger.warning("[AGENT-MODEL-SANITIZE] skipped: %s", _san_exc)

    _sanitize_agent_models()

    # Batch 2.1: Extracted Module Dependency Injection
    def _init_extracted_modules():
        """Batch 2.1: Dependency injection for extracted modules."""
        try:
            from tools.definitions import init_websearch
            from tools.handlers import init_runtime_deps
            from explore.cache import init_explore_cache
            from vram.loader import init_vram_loader
            from routing.complexity import init_complexity
            from routing.model_picker import init_model_picker

            init_websearch(_WEBSEARCH_AVAILABLE, _websearch if _WEBSEARCH_AVAILABLE else None)
            init_runtime_deps(
                get_signatures_report_fn=get_signatures_report,
                find_references_report_fn=find_references_report,
                edit_ast_file_fn=edit_ast_file,
                detect_language=_detect_language,
                language_runners=_LANGUAGE_RUNNERS,
                safe_web_search=_safe_web_search if _WEBSEARCH_AVAILABLE else None,
                safe_web_fetch=_safe_web_fetch if _WEBSEARCH_AVAILABLE else None,
                websearch_available=_WEBSEARCH_AVAILABLE,
                git_available=_GIT_TOOLS_AVAILABLE,
                exec_git_commit_fn=exec_git_commit,
                run_test_suite_fn=_run_test_suite,
                TestResult_class=_TestResult,
            )
            init_explore_cache(
                file_signature_matches_fn=file_signature_matches,
                build_file_signature_fn=build_file_signature,
                settings_dict=settings,
            )
            init_vram_loader(
                api_gen_load=_api_gen_load,
                bk_ps=_bk_ps,
                settings=settings,
                registry=_registry,
                get_num_ctx=_get_num_ctx,
                vram_lookup_gb=_VRAM_LOOKUP_GB,
                vram_budget_default=DEFAULT_VRAM_BUDGET_GB,
            )
            init_complexity(pipeline_obj=pipeline)
            init_model_picker(pipeline_obj=pipeline, settings_dict=settings,
                             simple_direct=_SIMPLE_DIRECT_MODELS, complex_direct=_COMPLEX_DIRECT_MODELS)
            init_chat_context(
                sessions_dir=_SESSIONS_DIR,
                chats_cache=_chats_cache,
                cache_lock=_cache_lock,
                file_signature_matches=file_signature_matches,
                build_file_signature=build_file_signature,
            )
            init_resume_deps(
                build_resume_block_fn=build_resume_block,
                load_resume_data_fn=load_resume_data,
                clear_abort_event_fn=_clear_abort_event,
                is_aborted_fn=_is_aborted,
            )
            init_vision_preprocess(
                settings_dict=settings,
                get_num_ctx_fn=_get_num_ctx,
                is_valid_preprocessing_fn=is_valid_preprocessing_model,
                vision_preprocess_prompt=VISION_PREPROCESS_PROMPT,
            )
            init_compression(
                settings_obj=settings,
                registry_get_fn=registry_get,
                pipeline_chat_stream_fn=_pipeline_chat_stream,
            )
            init_run_control(
                chats_cache=_chats_cache,
                cache_lock=_cache_lock,
                abort_registry=_chat_abort_registry,
                abort_lock=_chat_abort_lock,
            )
            init_run_counter(
                counter_file=_pipeline_run_counter_file,
                lock=_run_counter_lock,
            )
            init_token_stats(
                stats_file=_TOKEN_STATS_FILE,
                lock=_token_stats_lock,
            )
            init_insights(
                insight_sem=_bg_insight_sem,
                registry_get_fn=registry_get,
                pipeline_obj=pipeline,
                memory_obj=memory,
            )
# Peer ratings: inject the shared semaphore from server.py into the extracted module
            import learning.peer_ratings as _peer_ratings
            _peer_ratings._bg_rating_sem = _bg_rating_sem
        except Exception as _e:
                        logger.error("_init_extracted_modules() FAILED: %s ─ %s",
                         type(_e).__name__, str(_e))

    _init_extracted_modules()

    # ─── Preset auto-load at startup (2026-09-03) ─────────────────────────
    # The preset that was last explicitly Loaded is applied again so the full
    # configuration (models incl. duo_planner_model + planner ctx, context,
    # options, mode, prompts) survives a restart without a manual reload.
    # (2026-09-30: extracted to routers.config.startup_preset_autoload —
    # testable; a missing preset now clears active_preset so the UI does not
    # show something as active that was not loaded.)
    try:
        from routers.config import startup_preset_autoload as _ap_auto
        await _ap_auto()
    except Exception as _ap_err:
        logger.warning("[PRESET] startup auto-load failed: %s", _ap_err)

    # ─── Cleanup stale ports from previous crashes ───
    try:
        from backend.llama_server_manager import manager as _lsm_startup
        await _lsm_startup.startup_cleanup()
        # IDLE-MONITOR (audit 2026-11-03): start_idle_monitor had no caller,
        # so idle eviction and the pending-prefetch drain never ran.
        _lsm_startup.start_idle_monitor()
    except Exception as _sc_err:
        logger.warning("startup_cleanup failed: %s", _sc_err)

    #  Planner Warmup: MoE cold-start prevention 
    # qwen3.6:35b-a3b-ud uses --no-warmup in _start_process() (saves ~300 MiB
    # compute). Without a warmup forward-pass the first Planner request must
    # compile Vulkan shaders + load MoE experts, exceeding the 600s timeout.
    # This warmup forces the forward-pass at startup so the Planner is hot.
    _planner_warmup_model = str(settings.get("duo_planner_model", "") or "").strip()
    if _planner_warmup_model and bool(settings.get("startup_preload_enabled", False)):
        try:
            from backend.llama_server_manager import manager as _lsm_warmup
            _warmup_ctx = int(settings.get("duo_planner_ctx_target", 0) or 8192)
            _warmup_timeout = float(settings.get("duo_planner_thinking_timeout_s", 600.0))
            _warmup_port = await _lsm_warmup.ensure_loaded(
                _planner_warmup_model, num_ctx=_warmup_ctx, n_parallel=1
            )
            logger.info(
                "Planner warmup: %s port=%d ctx=%d timeout=%.0fs ─ sending forward-pass",
                _planner_warmup_model, _warmup_port, _warmup_ctx, _warmup_timeout,
            )
            async with httpx.AsyncClient(
                **_LOCAL_HTTP,
                timeout=httpx.Timeout(connect=10.0, read=_warmup_timeout, write=10.0, pool=5.0)
            ) as _wc:
                _wr = await _wc.post(
                    f"http://127.0.0.1:{_warmup_port}/v1/chat/completions",
                    json={
                        "model": _planner_warmup_model,
                        "messages": [{"role": "user", "content": "warmup"}],
                        "max_tokens": 1,
                        "temperature": 0.0,
                        "stream": False,
                        "cache_prompt": False,
                    },
                )
            logger.info("Planner warmup OK: status=%d", _wr.status_code)
        except httpx.ConnectError:
            logger.warning(
                "Planner warmup ConnectError ─ cold model, first real request will warm it"
            )
        except Exception as _wu_err:
            logger.warning("Planner warmup failed (non-critical): %s", _wu_err)

try:
    from routing.model_picker import (
        _SIMPLE_DIRECT_MODELS as _PICKER_SIMPLE_DIRECT,
        _COMPLEX_DIRECT_MODELS as _PICKER_COMPLEX_DIRECT,
    )
    _SIMPLE_DIRECT_MODELS: dict[str, str] = dict(_PICKER_SIMPLE_DIRECT)
    _COMPLEX_DIRECT_MODELS: dict[str, str] = dict(_PICKER_COMPLEX_DIRECT)
except (ImportError, AttributeError):
    _SIMPLE_DIRECT_MODELS = {}
    _COMPLEX_DIRECT_MODELS = {}


# ─── Code Duo ────────────────────────────────────────────────────────────────────
# Quality: qwen3.5:9b-ud(5.5) + qwen3.5:2b(1.5) = 7.0 GB ─ Strong Coder + Lightweight Critic


# PHASE B4-B6: Adaptive thinking budget ─ delegated to core.duo_helpers


# PHASE B2: Planner functions -> hive_functions.planner; DUO defaults -> core/duo_runner.py

# ─── run_stream core function ────────────────────────────────────────────────────


def apply_learned_configs_for_run():
    for agent_key in list(pipeline.agents.keys()):
        model_name = registry_get(agent_key)
        cfg = get_effective_config(THIS_FILE, model_name, agent_key, use_learned=True)
        if "temperature" in cfg:
            _lt = cfg["temperature"]
            pipeline.agents[agent_key].temperature = None if _lt is None else float(_lt)
        if "thinking" in cfg:
            _lth = cfg["thinking"]
            pipeline.agents[agent_key].thinking = None if _lth is None else bool(_lth)
        if "max_tokens" in cfg:
            pipeline.agents[agent_key].max_tokens  = int(cfg["max_tokens"])
def get_effective_prompt_with_override(agent_key, preset_name, use_learned):
    if use_learned:
        model_name = registry_get(agent_key)
        cfg        = get_effective_config(THIS_FILE, model_name, agent_key, use_learned=True)
        override   = cfg.get("system_prompt_override")
        if override:
            return override
    return get_effective_prompt(agent_key, preset_name)


from context.chat_util import (
    get_effective_prompt,
)




# NOTE: _run_inline_tool_legacy removed (~950 lines) ─ all call sites use _run_inline_tool


# _INLINE_TOOL_HANDLER_MAP removed ─ tool dispatch delegated to tools.runner._run_inline_tool


async def _run_inline_tool(
    name: str,
    args: dict,
    workspace_lock: str | None = None,
    *,
    workspace_dir: str | Path | None = None,
    tool_mode: str | None = None,
    include_websearch: bool = False,
    include_git: bool | None = None,
) -> str:
    """Delegates to tools.runner._run_inline_tool (single dispatch path)."""
    return await _run_inline_tool_runner(
        name, args, workspace_lock,
        workspace_dir=workspace_dir,
        tool_mode=tool_mode, include_websearch=include_websearch,
        include_git=include_git,
    )








# -- Message builder -------------------------------------------



# -- Runtime Model Cache ---------------------------------------

S_models_cache: list = []
_state.S_models_cache = S_models_cache  # share ref with routers

# ─── Background-Task VRAM Guard ─────────────────────────────────
_bg_rating_sem = asyncio.Semaphore(1)

_bg_insight_sem = asyncio.Semaphore(1)

# ─── Runtime VRAM Planner Override ──────────────────────────────


# -- Vision Model Config ---------------------------------------

_state._vision_cfg = _vision_cfg

# ─── KV cache poisoning detection ───────────────────────────────────────────────
# Marker for obvious prompt-leak / KV-poisoning.
_VISION_POISON_MARKERS: tuple[str, ...] = (
    "ich bin hivemind",
    "bin hivemind",
    "hivemind ist ein lokales",
    "ein lokales ki-system, das vollstaendig",
    "ein lokales ki-system, das vollst",
    "nachrichtenherkunft",
    "[nutzer]\n",
    "message origin",
    "[user]\n",
    "i am hivemind",
)

# VISION_AGENT_PROMPT ─ imported from hive_functions.prompts


# -- Run Abort Registry ----------------------------------------
# Maps run_id -> asyncio.Event so the client can signal abort.

# -- Run-Abort-Registry via infra.run_control (imported above) --

def _get_avg_elapsed(agent_key: str) -> float:
    return float(settings.get("prefetch_agent_avgs", {}).get(agent_key, 0))


def _update_prefetch_lead(agent_key: str, actual_elapsed: float, state: dict | None = None):
    if actual_elapsed <= 0:
        return

    target = state if isinstance(state, dict) else settings

    # Update the EMA average per agent
    avgs = target.setdefault("prefetch_agent_avgs", {})
    alpha = 0.25
    prev = avgs.get(agent_key, 0)
    new_avg = actual_elapsed if prev == 0 else round(alpha * actual_elapsed + (1 - alpha) * prev, 2)
    avgs[agent_key] = new_avg

    all_avgs = list(avgs.values())
    if all_avgs:
        target_lead = 3.0
        ideal_lead = round(max(2.0, min(15.0, max(all_avgs) - target_lead)), 1)
        current_lead = float(target.get("prefetch_lead_seconds", 8.0))
        if abs(ideal_lead - current_lead) > 1.0:
            target["prefetch_lead_seconds"] = ideal_lead


_prefetch_settings_lock = threading.Lock()


def _flush_prefetch_settings(run_prefetch_state: dict | None = None):
    """Persist prefetch_agent_avgs + prefetch_lead_seconds once after the run."""
    with _prefetch_settings_lock:
        if run_prefetch_state:
            src_avgs = dict(run_prefetch_state.get("prefetch_agent_avgs", {}) or {})
            dst_avgs = settings.setdefault("prefetch_agent_avgs", {})
            for k, v in src_avgs.items():
                try:
                    prev = float(dst_avgs.get(k, 0) or 0)
                    cur = float(v or 0)
                except Exception:
                    continue
                merged = cur if prev <= 0 else round((0.6 * cur) + (0.4 * prev), 2)
                dst_avgs[k] = merged

            try:
                lead_val = float(run_prefetch_state.get("prefetch_lead_seconds", settings.get("prefetch_lead_seconds", 8.0)))
                settings["prefetch_lead_seconds"] = max(2.0, min(20.0, lead_val))
            except (TypeError, ValueError) as _exc_s:
                _logger.debug("Invalid prefetch_lead_seconds ignored: %s", _exc_s)

        if is_settings_file_corrupt():
            _logger.error(
                "[prefetch] settings.json on disk is corrupt JSON — skipping "
                "automatic prefetch save to preserve file")
        else:
            save_settings(settings, saved_at=settings.get("settings_saved_at"))


# -- SSE Stream ------------------------------------------------




# ─── Auto-memory: detects facts in normal conversations ───



# ─── run_stream (extracted from server.py, M2b) ───
from backend.run_error import explain_error
from core.chat_run import run_stream


# CYCLE-BREAK (2026-11-05): both soul-evolution triggers moved to
# learning/soul_evolution.py (chat_run + peer_ratings import them
# server-free there); shims keep the server-internal call sites unchanged.
from learning.soul_evolution import (
    # noqa: F401 -- re-export: core.chat_run does `from server import _maybe_trigger_soul_evolution`
    _maybe_trigger_soul_evolution, _maybe_trigger_soul_evolution_forced,  # noqa: F401
    init_soul_evolution,
)
init_soul_evolution(base_path=THIS_FILE)


# -- REST Endpoints --------------------------------------------

# RUN-JOURNAL (2026-09-20): SSE frames of recent runs are journaled so the
# UI can reattach after a page reload or a silently dropped stream
# connection (GET /run/journal). Frames are the exact "data: ...\n\n"
# strings that went over the wire; the frontend counts them in delivery
# order (seq = list index) and fetches only the tail it has not seen.
_RUN_JOURNAL: dict = {}
_RUN_JOURNAL_KEEP_S = 1800
_RUN_JOURNAL_MAX_RUNS = 6
_RUN_JOURNAL_MAX_FRAMES = 100000           # the byte cap is the real limit
# One /run/journal answer: a reloaded tab replays it in one go, and 100,000
# token frames froze it for 12 s (20,000: 0.05 s). A tab that fell behind on
# its open stream still gets everything the journal holds.
_RUN_JOURNAL_REPLAY_MAX = 20000
_RUN_JOURNAL_MAX_BYTES = 8 * 1024 * 1024   # per run, frames are raw SSE strings
_KEEP_AWAKE_AFTER_RUN_S = 120
_RUN_JOURNAL_MAX_PENDING = 2000            # frames before run_id is known
# SSE-KEEPALIVE (2026-11-23): emit a comment frame every 15 s while the stream
# waits on long cold prefills / model loads so Firefox/Chromium/TCP never drops
# an idle chunked HTTP response mid-run (live log showed 169 s silent prefill ->
# client disconnect -> premature journal reattach).
_SSE_KEEPALIVE_INTERVAL_S = 15.0


def _run_journal_touch(run_id: str) -> dict:
    reg = _RUN_JOURNAL.get(run_id)
    if reg is None:
        reg = {"frames": deque(), "done": False, "aborted": False, "ts": time.time(),
               "bytes": 0}
        _RUN_JOURNAL[run_id] = reg
        try:
            while len(_RUN_JOURNAL) > _RUN_JOURNAL_MAX_RUNS:
                # Prefer finished runs; never evict a live one while a
                # finished journal is available (audit 2026-11-03).
                _finished = [k for k, r in _RUN_JOURNAL.items()
                             if r.get("done") or r.get("aborted")]
                _pool = _finished or list(_RUN_JOURNAL)
                _oldest = min(_pool, key=lambda k: _RUN_JOURNAL[k]["ts"])
                _RUN_JOURNAL.pop(_oldest, None)
        except (ValueError, KeyError, TypeError) as _exc_s:
            _logger.debug("Run journal eviction skipped: %s", _exc_s)
    return reg


def _journal_gap_frames(reg: dict | None, start: int, count: int):
    """The frames a slow client missed, taken from the journal. What the
    journal no longer has is reported as one stream_gap event."""
    frames = list(reg["frames"]) if reg else []
    base = int(reg.get("n_total") or 0) - len(frames) if reg else 0
    kept = frames[max(0, start - base):max(0, start + count - base)]
    if lost := count - len(kept):
        logger.warning("[SSE] client too slow: %d frame(s) lost for it", lost)
        yield f"data: {json.dumps({'type': 'stream_gap', 'dropped': lost})}\n\n"
    yield from kept


# VRAM PURGE (R4 + FIX 2026-10-07): /purge (phone) and the UI purge hit
# this route. It was MISSING entirely on the engine side - every /purge
# silently 404'd while llama-servers kept running and holding VRAM.
# force_kill_all does the taskkill sweep (every llama-server.exe, tree
# kill) plus per-slot http shutdown; manager.shutdown resets the registry.
@app.post("/vram/kill_all", include_in_schema=False)
async def vram_kill_all_ep(all: bool = False):
    """Free VRAM. Default: only this engine's own servers. `?all=true` also
    sweeps every llama-server by name (kills other apps' instances too)."""
    try:
        from backend.llama_compat import force_kill_all as _fka
        _res = await _fka(include_foreign=bool(all))
    except Exception as _e:
        logger.error("[VRAM-PURGE] force_kill_all failed: %s", _e)
        return JSONResponse({"ok": False, "error": str(_e)[:160]}, status_code=500)
    try:
        from backend.llama_server_manager import manager as _sm
        await _sm.shutdown()
        # shutdown() cancels the idle task; a purge should not disable idle
        # eviction for the rest of the process lifetime.
        _sm.start_idle_monitor()
    except Exception as _se:
        logger.debug("[VRAM-PURGE] manager shutdown: %s", _se)
    try:
        from routers.vram import _invalidate_vram_status_cache as _inv_vram_cache
        _inv_vram_cache()
    except (ImportError, AttributeError):
        pass
    logger.info("[VRAM-PURGE] killed: %s", (_res or {}).get("killed", []))
    return {"ok": True, "killed": (_res or {}).get("killed", [])}


@app.post("/stream")
async def stream(req: Request):
    # KEEP-WARM (2026-10-18): a run whose answer may be spoken must not lose the
    # sidecar to the idle timer mid-flight. touch() only refreshes the deadline.
    try:
        from core import tts_engine as _tts
        _tts.touch()
    except (ImportError, AttributeError):
        pass
    # INTAKE HARDENING (2026-10-07, live log): one empty POST /stream body
    # blew up as a 500 ASGI traceback (req.json -> JSONDecodeError). A
    # malformed intake is a 4xx for the caller, not an engine crash.
    try:
        body = await req.json()
    except (json.JSONDecodeError, ValueError):
        raise HTTPException(status_code=400,
                            detail="empty or invalid JSON body") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="JSON body must be an object")
    q = body.get("q", "")
    try:
        _prompt_ts = int(body.get("prompt_ts") or 0)
    except (TypeError, ValueError):
        _prompt_ts = 0
    images = body.get("images", [])
    # JOURNAL-CHAT-ID (audit 2026-11-03): the UI needs to know which chat a
    # detached run belongs to - attaching the newest journal regardless of
    # the open chat folded foreign frames into the wrong transcript.
    _journal_chat_id = str(body.get("chat_id") or "")
    _journal_source = str(body.get("source") or "")[:40]
    # IMAGE INTAKE CAP (2026-10-06 audit): /stream used to take ANY image
    # list unbounded — a huge body flowed straight into the run and every
    # downstream model POST. Same per-image ceiling as the steer route
    # (14 MB base64), max 8 parts; the UI sends 1-4. Surplus and garbage
    # entries are dropped here (logged), the run sees a clean list.
    if not isinstance(images, list):
        images = []
    _img_raw_count = len(images)
    images = [b for b in images if isinstance(b, str) and len(b.strip()) >= 32]
    images = [b for b in images if len(b) <= 14_000_000]
    if len(images) > 8:
        images = images[:8]
    if _img_raw_count != len(images):
        logger.warning("[STREAM] image intake clamped: %d -> %d part(s)",
                       _img_raw_count, len(images))
    raw_audio = body.get("audio", [])
    if not isinstance(raw_audio, list):
        raw_audio = []
    _aud_raw_count = len(raw_audio)
    audio: list[dict[str, str]] = []
    for _ai in raw_audio:
        if len(audio) >= 2:
            break
        if isinstance(_ai, dict):
            _ad = str(_ai.get("data") or "").strip()
            _af = str(_ai.get("format") or "wav").strip().lower()
            if _af not in ("wav", "mp3", "ogg", "flac"):
                _af = "wav"
        elif isinstance(_ai, str):
            _ad = _ai.strip()
            _af = "wav"
        else:
            continue
        if len(_ad) < 32 or len(_ad) > 14_000_000:
            continue
        audio.append({"data": _ad, "format": _af})
    if _aud_raw_count != len(audio):
        logger.warning("[STREAM] audio intake clamped: %d -> %d clip(s)",
                       _aud_raw_count, len(audio))
    mode = body.get("mode", settings.get("mode", "auto"))
    iters = body.get("iterations", body.get("iters", 1))
    preset = ""  # prompts come from built-ins unless a preset was explicitly Loaded
    if isinstance(settings, dict) and settings.get("active_preset"):
        preset = str(settings.get("active_preset"))
    cmode = body.get("constraint_mode", body.get("cmode", False))
    force_complexity = body.get("force_complexity")
    skip_agents = body.get("skip_agents", [])
    judge_bias = int(body.get("judge_bias", 50))

    #   1. body (sent by the frontend - user decision)
#   2. settings (settings.json ─ persisted user preference)

    _MISSING = object()
    def _body_or_settings(key: str, settings_key: str | None = None, default: Any = False):
        """body ─ settings ─ default. body ALWAYS wins (including explicit False)."""
        _sk = settings_key or key
        body_val = body.get(key, _MISSING)
        if body_val is not _MISSING:
            return body_val
        if _sk in settings:
            return settings[_sk]
        return default

    def _as_bool(v, default=False):
        """String/bool/number -> bool. Prevents bool("false") == True."""
        if v is None or v is _MISSING:
            return bool(default)
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return v != 0
        _s = str(v).strip().lower()
        if _s in {"1", "true", "yes", "on", "y"}:
            return True
        if _s in {"0", "false", "no", "off", "n", ""}:
            return False
        return bool(default)

    _model_overrides = {}
    for _model_key in ("duo_planner_model", "duo_coder_model", "duo_critic_model",
                       "direct_model"):
        if _model_key in body and str(body.get(_model_key) or "").strip():
            _model_overrides[_model_key] = str(body.get(_model_key)).strip()
    # MODEL-OVERRIDE CARD-PARITY (2026-10-10): the duo runner resolves the
    # coder/critic model from agents.<role>.model FIRST (AGENT-CARD-FIRST,
    # core/duo/_vram.py). A body override that only patches the flat key
    # loses to the card dict - the override silently did nothing. Patch the
    # card dict too (same pattern as the safe-profile policy: it writes
    # BOTH the card AND the flat key).
    if _model_overrides.get("duo_coder_model") or _model_overrides.get("duo_critic_model"):
        _sa = dict(settings.get("agents") or {})
        for _mk, _rk in (("duo_coder_model", "duo_coder"),
                         ("duo_critic_model", "duo_critic")):
            if _model_overrides.get(_mk):
                _rc = dict(_sa.get(_rk) or {})
                _rc["model"] = _model_overrides[_mk]
                _sa[_rk] = _rc
        _model_overrides["agents"] = _sa

    # CTX-OVERRIDE-WITH-RUN (2026-09-02): the context the user chose in the
    # frontend (Duo "Context Coder (Agentic)/Normal/Planner") is sent with the
    # /stream request and applied to this run's settings snapshot. This makes
    # the run use the UI value even if the settings.json write lagged/failed —
    # no more "16k despite having set 32k".
    for _ctx_key in ("duo_coder_ctx_agentic", "duo_coder_ctx_normal",
                     "duo_planner_ctx_target", "duo_critic_ctx", "direct_ctx_target"):
        _cv = body.get(_ctx_key)
        if _cv is not None:
            try:
                _ci = int(_cv)
            except (TypeError, ValueError):
                _ci = 0
            if _ci > 0:
                # G13 (full audit 2026-10-05): intake sanity cap — coder ctx
                # has no engine-side clamp downstream (num_ctx_config honors
                # overrides verbatim), so a fat-fingered body value could
                # wedge shared VRAM. 262144 covers every current model;
                # the planner cap (131072, duo_runner) still applies on top.
                _ci = min(_ci, 262144)
                _model_overrides[_ctx_key] = _ci

    for _bool_key in (
        "direct_tools_enabled", "duo_websearch_enabled", "pipeline_websearch_enabled", "subagent_lite_enabled",
        "lsp_auto_diagnostics", "lsp_auto_warm_on_write", "smoke_test", "headless",
        "duo_planner_use_coder_ctx",   # false: a phone run has its own planner context
        "duo_plan_approval",           # false: nobody is there to read an automation's plan
        "vram_preflight_gate",   # sent as false by "Try anyway" on the chat's run check
    ):
        if _bool_key in body:
            _model_overrides[_bool_key] = _as_bool(body.get(_bool_key))

    # /tools <off|websearch|python|full> on the phone. Invalid values ignored.
    if "direct_tools_tier" in body:
        _dt_tier = str(body.get("direct_tools_tier") or "").strip().lower()
        if _dt_tier in ("off", "readonly", "research", "mcp", "python", "full"):
            _model_overrides["direct_tools_tier"] = _dt_tier
        elif _dt_tier in ("websearch", "web"):
            _model_overrides["direct_tools_tier"] = "readonly"

    if "direct_workspace_mode" in body:
        _dw_mode = str(body.get("direct_workspace_mode") or "").strip().lower()
        if _dw_mode in ("temp", "workspace", "unlocked"):
            _model_overrides["direct_workspace_mode"] = _dw_mode

    if "duo_coder_tool_tier" in body:
        _dct_tier = str(body.get("duo_coder_tool_tier") or "").strip().lower()
        if _dct_tier in ("core", "full", "lean", "mcp", "readonly"):
            _model_overrides["duo_coder_tool_tier"] = _dct_tier

    if "skills" in body:  # automations: 'auto' | 'off' | [skill names]
        from hive_functions.skills import normalise_skill_choice
        _model_overrides["skills_run"] = normalise_skill_choice(body.get("skills"))

    if "git_tools_enabled" in body:
        _gt_raw = body.get("git_tools_enabled")
        if isinstance(_gt_raw, bool):
            _model_overrides["git_tools_enabled"] = "true" if _gt_raw else "false"
        else:
            _gt_s = str(_gt_raw or "").strip().lower()
            if _gt_s in ("auto", "true", "false"):
                _model_overrides["git_tools_enabled"] = _gt_s
            elif _gt_s in ("1", "on", "yes", "always"):
                _model_overrides["git_tools_enabled"] = "true"
            elif _gt_s in ("0", "off", "no", "never"):
                _model_overrides["git_tools_enabled"] = "false"

    # G1 (full audit 2026-10-05): the Telegram gateway sends
    # duo_action_approval_enabled=true with its runs so the documented
    # "gated tools are auto-denied from the phone" invariant holds even
    # when the global toggle is off. Body can only force the gate ON —
    # a falsy/absent value never lowers it below the global setting.
    if "duo_action_approval_enabled" in body and _as_bool(
            body.get("duo_action_approval_enabled")):
        _model_overrides["duo_action_approval_enabled"] = True

    # Phone restriction (2026-10-05 UI toggle): the gateway lifts the UI
    # toggle into the run so the runner clamps phone runs to web +
    # read-only tools. Force-ON only, same pattern as the gate key.
    if "phone_restricted" in body and _as_bool(
            body.get("phone_restricted")):
        _model_overrides["phone_restricted"] = True

    # Phone-source marker (2026-10-05): the gateway tags its runs so the
    # engine can suppress redundant DESKTOP toasts (the phone surface
    # answers approvals/questions; a Windows toast for an auto-answered
    # approval is noise). Only the exact tag value is accepted.
    _source_tag = str(body.get("source") or "").strip()
    if _source_tag in ("telegram", "telegram-voice"):
        _model_overrides["source"] = _source_tag
        if _model_overrides.get("duo_coder_ctx_agentic"):
            # /ctx, like the model above: a context saved for the card or the
            # model would win. The page only repeats what its field says.
            _model_overrides["ctx_overrides"] = {
                **(settings.get("ctx_overrides") or {}),
                "duo_coder": _model_overrides["duo_coder_ctx_agentic"]}

    _duo_tool_rounds_raw = body.get("duo_tool_rounds", None)
    if _duo_tool_rounds_raw is None:
        _duo_tool_rounds_raw = settings.get("duo_tool_rounds", 50)
    duo_tool_rounds = int(_duo_tool_rounds_raw)
    duo_coding_mode = _as_bool(_body_or_settings("duo_coding_mode", default=True), default=True)
    duo_chunking    = _as_bool(_body_or_settings("duo_chunking",   default=False))
    logger.debug(
        "[DIAG-TOGGLE] duo_chunking: body=%r settings=%r final=%r",
        body.get("duo_chunking", "<ABSENT>"),
        settings.get("duo_chunking", "<ABSENT>"),
        duo_chunking,
    )
    duo_planner     = _as_bool(_body_or_settings("duo_planner", "duo_planner_enabled", default=False))
    duo_use_pipeline = bool(body.get("duo_use_pipeline", False))
    duo_pre_explore  = _as_bool(_body_or_settings("duo_pre_explore", default=False))
    duo_parallel_preexplore = _as_bool(_body_or_settings("duo_parallel_preexplore", default=False))
    duo_git_autocommit = _as_bool(_body_or_settings("duo_git_autocommit", default=False))

    duo_agentic_mode       = _as_bool(body.get("duo_agentic_mode",       settings.get("duo_agentic_mode",       False)))
    duo_thinking_per_chunk = _as_bool(_body_or_settings("duo_thinking_per_chunk", default=False))
    duo_agentic_thinking   = _as_bool(body.get("duo_agentic_thinking",   settings.get("duo_agentic_thinking",   False)))
    if "duo_agentic_thinking" in body:
        _model_overrides["duo_agentic_thinking"] = duo_agentic_thinking
    _duo_tf_legacy = _body_or_settings("duo_test_feedback", default=False)
    duo_test_feedback_chunk = _as_bool(_body_or_settings("duo_test_feedback_chunk", default=_duo_tf_legacy))
    duo_test_feedback_final = _as_bool(_body_or_settings("duo_test_feedback_final", default=_duo_tf_legacy))
    # TEST-CHUNK-INVARIANT (2026-12-09): per-chunk tests/thinking only exist
    # while chunking runs, and chunking needs the planner. A stale saved/preset
    # true (or a body override) must not force chunk tests with chunking off.
    if not duo_planner and duo_chunking:
        duo_chunking = False
    if not duo_chunking:
        duo_test_feedback_chunk = False
        duo_thinking_per_chunk = False
    _duo_coder_tool_thinking_explicit = "duo_coder_tool_thinking" in body
    duo_coder_tool_thinking = _as_bool(_body_or_settings("duo_coder_tool_thinking", default=False))
    duo_coder_tool_thinking_auto_mode = str(_body_or_settings("duo_coder_tool_thinking_auto_mode", default="off")).strip().lower()
    if "reasoning_effort" in body:
        from core.model_sampling import normalize_reasoning_effort as _norm_re
        _model_overrides["reasoning_effort"] = _norm_re(body.get("reasoning_effort"))
    if "planner_reasoning_effort" in body:
        from core.model_sampling import normalize_reasoning_effort as _norm_pre
        _model_overrides["planner_reasoning_effort"] = _norm_pre(body.get("planner_reasoning_effort"))
    chat_id                = body.get("chat_id") or None
    # B1 (audit 2026-11-03): the same shape check routers/chats.py applies.
    # A garbage id fed the adoption glob (*_{id}.json) and the sessions path
    # (standalone_{id}.context.json) - "*" matched a foreign chat and ".."
    # escaped the directory.
    if chat_id is not None and not re.fullmatch(r"[a-f0-9-]{4,64}", str(chat_id)):
        from fastapi.responses import JSONResponse as _JSONRespChat
        return _JSONRespChat({"detail": "invalid chat_id"}, status_code=400)
    # REQUEST-WINS (2026-10-14, security fix): an explicit workspace in the
    # body overrides last-used/settings for THIS run; a run WITHOUT one is
    # commit-gated (workspace_commit_allowed=False in chat_run).
    request_workspace      = str(body.get("workspace") or "").strip()
    # FLUSH-FAIL IMPORT (2026-10-03): when the frontend could not persist
    # before this run, /stream carries the DOM messages; the server writes
    # them as the chat truth (rev bumped) so the run seeds fresh state
    # instead of the stale pre-edit json.
    if chat_id and body.get("flush_ok") is False:
        try:
            from routers.chats import import_dom_messages
            _dom = body.get("dom_messages")
            if isinstance(_dom, list) and _dom:
                # H-audit: full chat-json read+write off the event loop.
                await asyncio.to_thread(
                    import_dom_messages, str(chat_id), _dom,
                    str(body.get("workspace") or "") or None)
        except (OSError, ValueError) as _flush_import_exc:
            logger.warning("[STREAM] dom import failed (chat=%s): %s",
                           chat_id, _flush_import_exc)
    until_finished         = _as_bool(_body_or_settings("until_finished",          default=True))
    duo_runtime_profile    = body.get("duo_runtime_profile") or settings.get("duo_runtime_profile") or "balanced"
    duo_runtime_profile_lock_override = _as_bool(_body_or_settings(
        "duo_runtime_profile_lock_override", default=False
    ))
    important_task         = bool(body.get(
        "important_task",
        body.get("critical_task", False),
    ))
    if "duo_critic_tools" in body:
        _model_overrides["duo_critic_tools"] = _as_bool(
            body.get("duo_critic_tools"),
            default=bool(settings.get("duo_critic_tools", False)),
        )

    # AGENTIC-FORCE (2026-10-21): explicit "run agentic" from the gateway. The
    # persisted duo_agentic_mode no longer hijacks mode="auto" while the decider
    # is on, so an explicit request needs its own channel.
    _agentic_force = _as_bool(body.get("agentic_force", False))

    _stream_gen = run_stream(q, images, mode, int(iters), preset, bool(cmode),
                   force_complexity=force_complexity,
                   agentic_force=_agentic_force,
                   skip_agents=skip_agents,
                   judge_bias=judge_bias,
                   chat_id=chat_id,
                   prompt_ts=_prompt_ts,
                   request_workspace=request_workspace,
                   model_overrides=_model_overrides,
                   audio=audio,
                   duo_config=DuoConfig.from_legacy_params(
                       duo_tool_rounds=duo_tool_rounds,
                       duo_coding_mode=duo_coding_mode,
                       duo_chunking=duo_chunking,
                       duo_planner=duo_planner,
                       duo_use_pipeline=duo_use_pipeline,
                       duo_pre_explore=duo_pre_explore,
                       duo_agentic_mode=duo_agentic_mode,
                       duo_agentic_thinking=duo_agentic_thinking,
                       duo_thinking_per_chunk=duo_thinking_per_chunk,
                       duo_test_feedback_chunk=duo_test_feedback_chunk,
                       duo_test_feedback_final=duo_test_feedback_final,
                       duo_coder_tool_thinking=duo_coder_tool_thinking,
                       duo_coder_tool_thinking_explicit=_duo_coder_tool_thinking_explicit,
                       duo_coder_tool_thinking_auto_mode=duo_coder_tool_thinking_auto_mode,
                       duo_evict_on_pause=bool(settings.get("duo_evict_on_pause", False)),
                       until_finished=until_finished,
                       duo_runtime_profile=duo_runtime_profile,
                       duo_runtime_profile_lock_override=duo_runtime_profile_lock_override,
                        important_task=important_task,
                        duo_pass_explore_files=str(_body_or_settings("duo_pass_explore_files", default="touched")).lower(),
                        duo_parallel_preexplore=duo_parallel_preexplore,
                        duo_git_autocommit=duo_git_autocommit,
                    ))

    async def _safe_stream_gen():
        # DETACHED PRODUCER (2026-09-21): the run lives in its own task, the
        # SSE generator only bridges frames from a queue. A client disconnect
        # cancels the BRIDGE, not the run: an until_finished run keeps
        # working detached, the journal keeps filling, and a page reload
        # reattaches to a still-running run instead of finding it parked.
        _q: asyncio.Queue = asyncio.Queue()
        _state = {"events": 0, "saw_done": False, "jr_id": "", "jr_reg": None, "jr_pending": [], "aborted": False, "error": None, "detached": False, "gap_from": 0, "dropped": 0}

        def _jr_record(_chunk):
            try:
                if isinstance(_chunk, str) and _chunk:
                    if _state["jr_reg"] is None and not _state["jr_id"] and '"type": "run_id"' in _chunk:
                        try:
                            _jd = json.loads(_chunk[6:])
                            if isinstance(_jd, dict) and _jd.get("type") == "run_id":
                                _state["jr_id"] = str(_jd.get("run_id") or "")
                                if _state["jr_id"]:
                                    _state["jr_reg"] = _run_journal_touch(_state["jr_id"])
                                    _state["jr_reg"]["chat_id"] = _journal_chat_id
                                    _state["jr_reg"]["source"] = _journal_source
                                    if _state["jr_pending"]:
                                        _pend = _state["jr_pending"]
                                        _state["jr_reg"]["frames"].extend(_pend)
                                        _state["jr_reg"]["bytes"] = (
                                            int(_state["jr_reg"].get("bytes") or 0)
                                            + sum(len(_pf) for _pf in _pend)
                                        )
                                        _state["jr_reg"]["n_total"] = (
                                            int(_state["jr_reg"].get("n_total") or 0)
                                            + len(_pend)
                                        )
                                        _state["jr_pending"] = []
                        except Exception as _jp_err:
                            _logger.debug("Run journal pending flush skipped: %s", _jp_err)
                    if _state["jr_reg"] is not None:
                        _state["jr_reg"]["frames"].append(_chunk)
                        _state["jr_reg"]["bytes"] = int(
                            _state["jr_reg"].get("bytes") or 0) + len(_chunk)
                        # TG-AUDIT (2026-10-07): logical frame count - the
                        # window slice below keeps len(frames) pinned at the
                        # cap, clients need the true count to stay in sync.
                        _state["jr_reg"]["n_total"] = int(
                            _state["jr_reg"].get("n_total") or 0) + 1
                        _state["jr_reg"]["ts"] = time.time()
                        _fr = _state["jr_reg"]["frames"]
                        while _fr and (len(_fr) > _RUN_JOURNAL_MAX_FRAMES
                                       or int(_state["jr_reg"].get("bytes") or 0)
                                       > _RUN_JOURNAL_MAX_BYTES):
                            _dropped = _fr.popleft() if isinstance(_fr, deque) else _fr.pop(0)
                            _state["jr_reg"]["bytes"] = int(
                                _state["jr_reg"].get("bytes") or 0) - len(_dropped)
                    elif not _state["jr_id"]:
                        _state["jr_pending"].append(_chunk)
                        if len(_state["jr_pending"]) > _RUN_JOURNAL_MAX_PENDING:
                            _state["jr_pending"] = _state["jr_pending"][-_RUN_JOURNAL_MAX_PENDING:]
            except Exception as _jr_err:
                _logger.debug("Run journal record skipped: %s", _jr_err)

        async def _flush_gap():
            if _state["dropped"]:
                await _q.put(("gap", (_state["gap_from"], _state["dropped"])))
                _state["dropped"] = 0

        async def _produce():
            # Keep system awake for the full lifetime of the producer (even when
            # the SSE client disconnects and the run continues detached).
            _ka_release = None
            try:
                from infra.keep_awake import acquire as _ka_acq, release as _ka_rel
                _ka_acq()
                _ka_release = _ka_rel
            except (ImportError, OSError, RuntimeError):
                pass
            try:
                async for _chunk in _stream_gen:
                    _state["events"] += 1
                    if not _state["saw_done"] and isinstance(_chunk, str) and '"type": "done"' in _chunk:
                        _state["saw_done"] = True
                        if _state["jr_reg"] is not None:
                            _state["jr_reg"]["done"] = True
                    _jr_record(_chunk)
                    # Once the SSE consumer has detached, keep recording into the
                    # journal only — do not pile up frames in the orphaned queue.
                    if _state.get("detached"):
                        continue
                    # A client that falls behind gets no more frames queued until
                    # it has caught up; the bridge reads the rest from the journal.
                    _is_done_frame = isinstance(_chunk, str) and '"type": "done"' in _chunk
                    if _q.qsize() < (1000 if _state["dropped"] else 5000) or _is_done_frame:
                        await _flush_gap()
                        await _q.put(("chunk", _chunk))
                    else:
                        if not _state["dropped"]:
                            _state["gap_from"] = int((_state["jr_reg"] or {}).get("n_total") or 1) - 1
                            logger.info("[SSE] client is behind, the journal holds its frames")
                        _state["dropped"] += 1
            except BaseException as _se:
                if isinstance(_se, (GeneratorExit, asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                    _state["aborted"] = True
                    if _state["jr_reg"] is not None:
                        _state["jr_reg"]["aborted"] = True
                        _state["jr_reg"]["done"] = True
                        _state["jr_reg"]["ts"] = time.time()
                    if not _state.get("detached"):
                        await _flush_gap()
                        await _q.put(("aborted", None))
                else:
                    _state["error"] = _se
                    # TRACEBACK-KEEP (2026-10-20): the handler logs in a different
                    # block, which is why the traceback was lost so far
                    # ("NoneType: None") and every error was impossible to find.
                    _state["error_tb"] = traceback.format_exc()
                    if _state["jr_reg"] is not None:
                        _state["jr_reg"]["aborted"] = True
                        _state["jr_reg"]["done"] = True
                        _state["jr_reg"]["ts"] = time.time()
                    if not _state.get("detached"):
                        await _flush_gap()
                        await _q.put(("error", _se))
                    else:
                        logger.error("/stream detached producer error: mode=%s chat_id=%s\n%s",
                                     mode, chat_id, _state["error_tb"])
            else:
                if _state["jr_reg"] is not None:
                    _state["jr_reg"]["done"] = True
                    _state["jr_reg"]["ts"] = time.time()
                if not _state.get("detached"):
                    await _flush_gap()
                    await _q.put(("done", None))
            finally:
                if _ka_release:
                    # A PC that only the run kept awake sleeps the moment this
                    # is released: leave time to send the result to the phone.
                    asyncio.get_running_loop().call_later(_KEEP_AWAKE_AFTER_RUN_S, _ka_release)
                # H-audit: run-scoped ContextVars die with the TASK context -
                # reset them anyway so any future host that reuses a task
                # never inherits the previous run's gate/restriction flags.
                try:
                    from tools import runner as _tr_cvr
                    _tr_cvr._approval_gate_run_override.set(False)
                    _tr_cvr._tools_restricted_run.set(False)
                    _tr_cvr._phone_source_run.set(False)
                    _tr_cvr._current_run_id.set("")
                except (ImportError, AttributeError):
                    pass

        _producer = spawn(_produce(), name=f"stream-producer-{chat_id or mode}")
        try:
            while True:
                try:
                    _kind, _payload = await asyncio.wait_for(
                        _q.get(), timeout=_SSE_KEEPALIVE_INTERVAL_S,
                    )
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if _kind == "chunk":
                    yield _payload
                elif _kind == "gap":
                    for _frame in _journal_gap_frames(_state["jr_reg"], *_payload):
                        yield _frame
                elif _kind == "aborted":
                    logger.warning(
                        "/stream producer cancelled mid-run: mode=%s chat_id=%s events=%d",
                        mode, chat_id, _state["events"],
                    )
                    break
                elif _kind == "error":
                    _se = _payload
                    logger.error("/stream unhandled error: mode=%s duo_agentic=%s pre_explore=%s\n%s",
                                 mode, duo_agentic_mode, duo_pre_explore,
                                 _state.get("error_tb") or "(no traceback captured)")
                    yield f"data: {json.dumps({'type': 'done', 'elapsed': 0, 'stop_reason': 'error', 'detail': explain_error(_se)}, ensure_ascii=False)}\n\n"
                    # TERMINAL (audit 2026-11-03): without this break the
                    # consumer waited on an empty queue forever, so the SSE
                    # response never closed after a producer error.
                    break
                else:  # done
                    break
        finally:
            # DETACH: never cancel the producer here. If the client is gone,
            # the run drains to completion detached and the journal keeps
            # recording; spawn() keeps the strong task ref and logs errors.
            _state["detached"] = True
            while not _q.empty():
                try:
                    _q.get_nowait()
                except asyncio.QueueEmpty:
                    break
            if not _producer.done():
                logger.info(
                    "/stream client gone — run continues detached (journal replay available) chat=%s events=%d",
                    chat_id, _state["events"],
                )
            if _state["saw_done"]:
                logger.info(
                    "[RUN-TRACE] /stream generator NORMAL end — %d events, done sent",
                    _state["events"],
                )
                try:
                    from utils.mem_watch import log_snapshot as _mem_snap
                    _mem_snap("run_end")
                except Exception as _ms_err:
                    _logger.debug("Run-end mem snapshot skipped: %s", _ms_err)
            elif _producer.done():  # else: only the client left, logged above
                logger.warning(
                    "[RUN-TRACE] /stream generator ended without done — %d events",
                    _state["events"],
                )

    return StreamingResponse(
        _safe_stream_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )

@app.get("/run/journal", include_in_schema=False)
async def run_journal(run_id: str = "", after: int = 0):
    """RUN-JOURNAL: replay frames of the current/most recent run for UI reattach.

    without run_id -> the most recently active journal; `after` = first frame
    index the caller already has (0 = full replay)."""
    try:
        _now = time.time()
        for _k in list(_RUN_JOURNAL.keys()):
            _r = _RUN_JOURNAL[_k]
            if (_r["done"] or _r["aborted"]) and _now - float(_r["ts"]) > _RUN_JOURNAL_KEEP_S:
                _RUN_JOURNAL.pop(_k, None)
        reg = None
        if run_id:
            run_is_watched(run_id)
            reg = _RUN_JOURNAL.get(run_id)
        else:
            for _k, _r in _RUN_JOURNAL.items():
                if reg is None or float(_r["ts"]) > float(reg["ts"]):
                    reg = _r
                    run_id = _k
        if not reg:
            return {"active": False}
        _frames = reg["frames"]
        # TG-AUDIT (2026-10-07): once the cap slices the deque, frame[0] is
        # NOT logical frame 0 anymore. Clients track `n` (the logical count),
        # not len(frames).
        _n_total = int(reg.get("n_total") or len(_frames))
        _base = max(0, _n_total - len(_frames))
        # `base` is the logical index of the first frame sent: above `after`
        # it tells the caller how much it missed
        _first = min(len(_frames), max(0, int(after) - _base, len(_frames) - _RUN_JOURNAL_REPLAY_MAX))
        return {
            "active": True,
            "run_id": run_id,
            "n": _n_total,
            "base": _base + _first,
            "done": bool(reg["done"]),
            "aborted": bool(reg["aborted"]),
            "ts": float(reg["ts"]),
            "chat_id": str(reg.get("chat_id") or ""),
            "source": str(reg.get("source") or ""),
            "frames": list(itertools.islice(_frames, _first, None)),
        }
    except Exception as e:
        return JSONResponse({"active": False, "error": str(e)[:200]}, status_code=500)

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    _ico = Path(__file__).parent / "static" / "favicon.ico"
    if _ico.exists():
        return FileResponse(_ico)
    return Response(status_code=204)

# -- Extracted routers: re-exports preserve direct server.<handler> imports --
from routers.openai_compat import (  # noqa: E402, F401
    _v1_agent_mode,
    _v1_direct_mode,
    v1_chat_completions,
)
from routers.voice import (  # noqa: E402, F401
    stt_status,
    tts_status,
    tts_voices,
    tts_preload,
    tts_fetch,
    tts_speak,
    stt_fetch,
    stt_transcribe,
    documents_extract,
)
from routers.gateway import (  # noqa: E402, F401
    gateway_heartbeat,
    gateway_status,
    gateway_start,
    gateway_stop,
)

@app.get("/lsp/status", include_in_schema=False)
async def lsp_status_ep():
    """Installed/missing language servers for the settings card.

    LSP-STATUS (2026-11-03): the card listed install commands but never told
    the user which servers their machine actually has. Read-only: available()
    is which()-only and never starts a process.
    """
    try:
        from infra import lsp_registry as _lreg
        from core.state import settings as _st
        _rows = _lreg.available(dict(_st.get("lsp_servers") or {}))
        return {"ok": True,
                "enabled": bool(_st.get("lsp_enabled", True)),
                "rows": _rows}
    except (ImportError, OSError, TypeError, ValueError) as _lsp_exc:
        logger.warning("[LSP-STATUS] failed: %s", _lsp_exc)
        return JSONResponse({"ok": False, "error": str(_lsp_exc)[:200]},
                            status_code=500)


@app.get("/", response_class=HTMLResponse)
async def index():
    _here = Path(__file__).parent
    for _candidate in [
        _here / "index.html",
        _here / "templates" / "index.html",
        Path.cwd() / "index.html",
    ]:
        if _candidate.exists():
            return HTMLResponse(
                _candidate.read_text(encoding="utf-8"),
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )
    return HTMLResponse(
        "<html><body><h2>index.html not found</h2>"
        f"<p>Expected at: {_here / 'index.html'}</p>"
        "<p>Please put index.html into the same folder as server.py.</p></body></html>",
        status_code=500
    )

# -- Abort Endpoint --------------------------------------------

# -- Health Endpoint -------------------------------------------

@app.get("/health")
async def health():
    """Global health probe: {status, version, llama_ok, model_count}."""
    try:
        from backend.llama_server_manager import manager as _hm_mgr
        _hm_slots = getattr(_hm_mgr, "_slots", None) or []
        _hm_running = [s for s in _hm_slots if getattr(s, "is_running", False)]
        _hm_models = {getattr(s, "model", None) for s in _hm_slots if getattr(s, "model", None)}
    except Exception:
        _hm_running, _hm_models = [], set()
    return {
        "status": "ok",
        "version": HIVEMIND_VERSION,
        "llama_ok": bool(_hm_running),
        "model_count": len(_hm_models),
        # TEST-MODE VISIBILITY (2026-10-04): a negative-test env
        # must never hide - an install silently running with omitted
        # projectors would poison every following vision test.
        "test_omit_mmproj": os.environ.get("HIVEMIND_TEST_OMIT_MMPROJ", "") or None,
        # Gateway capability marker (2026-10-05): True = this engine lifts
        # duo_action_approval_enabled (plus the model/ctx/direct_tools
        # overrides) from the /stream body into the run settings. The
        # Telegram gateway probes this at startup — a missing field means
        # an OLD engine that would silently ignore those keys, so the
        # gateway warns and /status downgrades the gate guarantee.
        "gateway_overrides": True,
    }

# -- Router Registration --
app.include_router(automap_router)
app.include_router(automations_router)
app.include_router(mcp_router)
app.include_router(chats_router)
app.include_router(config_router)
app.include_router(context_router)
app.include_router(core_router)
# DEBUG-GATE (2026-10-18): the debug endpoints leak internals (asyncio task
# stacks, registry paths) on an unauthenticated API - mount them only when
# the setting explicitly enables them.
if settings.get("debug_api_enabled", False):
    app.include_router(debug_router)
app.include_router(git_router)
app.include_router(learning_router)
app.include_router(models_router)
app.include_router(soul_router)
app.include_router(vision_router)
app.include_router(vram_router)
app.include_router(websearch_router)
app.include_router(skills_router)
app.include_router(openai_compat_router)
app.include_router(voice_router)
app.include_router(gateway_router)
