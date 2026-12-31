"""Pre-loop coder setup (C2, 2026-11-07 maintainability sprint).

Model/VRAM/evict + tool-budget + coder-load block of run_code_duo, moved
VERBATIM behind an async-generator seam (the established duo_* split
pattern). Inputs/outputs travel through `ps`; early exits set
`ps.stop` and the runner returns after draining the generator.

Source block: core/duo_runner.py at 1.5.5 (b2216b4), lines 2800-3396.
No logic changes.
"""
from __future__ import annotations

import asyncio
import dataclasses
import httpx
from utils.httpx_utils import LOCAL_HTTP as _LOCAL_HTTP
import logging
import time
from pathlib import Path

from backend.model_ready import ModelNotReadyError, short_load_error
from context.pause_state import clear_pause_state as _clear_pause_state
from infra.ask_user_governor import cleanup_governor as _cleanup_governor
from infra.run_control import (
    clear_graceful_stop,
    cleanup_pause_state as _cleanup_pause_state,
)
from core.duo.preflight import write_pre_loop_resume as _pre_loop_resume
from core.duo_helpers import CODER_VISION_NOTE, effective_image_plan
from core.run_context import is_ctx_aborted, stop_detail_extra
from hive_functions.num_ctx_config import resolve_ctx

logger = logging.getLogger("hivemind.duo")


@dataclasses.dataclass
class _DuoCoderPreloopState:
    """In/out locals of the pre-loop coder setup."""
    # runner inputs
    done_tasks: list = dataclasses.field(default_factory=list)
    written_files: list = dataclasses.field(default_factory=list)
    subtasks: list = dataclasses.field(default_factory=list)
    explore_ctx: str = ""
    ws_str: str = ""
    coder_mdl: str = ""
    exec_mdl: str = ""
    planner_model: str = ""
    duo_coder_tok: int = 0
    duo_pinned: set = dataclasses.field(default_factory=set)
    worker_slots: list = dataclasses.field(default_factory=list)
    plan_ctx_final: int = 0
    plan_port: int | None = None
    use_parallel: bool = False
    xexplore_mdl: str = ""
    workers_were_loaded: bool = False
    skip_coder_pin: bool = False
    img_plan: dict = dataclasses.field(default_factory=dict)
    duo_hard_stop: bool = False
    # outputs
    duo_coder_sys: str = ""
    always_vision: bool = False
    coder_ctx_override: int = 0
    coder_port: int | None = None
    cached_coder_port: int | None = None
    cached_coder_port_ctx: int | None = None
    # early-exit signal (the runner returns after draining)
    stop: bool = False


async def _abort_preloop(
    ctx,
    stop_reason: str,
    status_msgs: list[str],
    ws_str: str,
    explore_ctx: str,
    done_tasks: list,
    written_files: list,
    *,
    hard_stop: bool = False,
    resume: bool = True,
):
    """Shared teardown + done_event emitter for early exits in _duo_coder_preloop."""
    if stop_reason == "aborted":
        ctx.stop_detail = ""  # stopped by the user, not by the last failed attempt
    for _msg in status_msgs:
        yield await ctx.emit({"type": "status", "content": _msg})
    ctx.phase_timer.skip("coder_loop")
    clear_graceful_stop(ctx.run_id)
    _cleanup_pause_state(ctx.run_id)
    if ctx.chat_id:
        _clear_pause_state(ctx.chat_id)
    _cleanup_governor(ctx.run_id or ctx.chat_id)
    if ctx.chat_id and ctx.chat_id != ctx.run_id:
        _cleanup_governor(ctx.chat_id)
    if not resume:
        pass
    elif hard_stop:
        _pre_loop_resume(ctx, ws_str, explore_ctx, done_tasks, written_files)
    else:
        _pre_loop_resume(ctx, ws_str, explore_ctx, done_tasks, written_files, stop_reason)
    ctx.duo_stop_reason = stop_reason
    yield await ctx.emit(ctx.done_event(
        round(time.time() - ctx.t_total, 1),
        ctx.duo_stop_reason,
        **stop_detail_extra(ctx),
        **ctx.collect_done_metrics(),
    ))


async def _duo_coder_preloop(ctx, ps: _DuoCoderPreloopState):
    _done_tasks = ps.done_tasks
    _written_files = ps.written_files
    _subtasks = ps.subtasks
    _explore_ctx = ps.explore_ctx
    _ws_str = ps.ws_str
    coder_mdl = ps.coder_mdl
    exec_mdl = ps.exec_mdl
    _planner_model = ps.planner_model
    _duo_coder_tok = ps.duo_coder_tok
    _duo_pinned = ps.duo_pinned
    _worker_slots = ps.worker_slots
    _plan_ctx_final = ps.plan_ctx_final
    _plan_port = ps.plan_port
    _use_parallel = ps.use_parallel
    _xexplore_mdl = ps.xexplore_mdl
    _workers_were_loaded = ps.workers_were_loaded
    _skip_coder_pin = ps.skip_coder_pin
    _img_plan = ps.img_plan
    _duo_hard_stop = ps.duo_hard_stop
    _duo_coder_sys = ps.duo_coder_sys
    _always_vision = ps.always_vision
    _coder_ctx_override = ps.coder_ctx_override
    _coder_port = ps.coder_port
    _cached_coder_port = ps.cached_coder_port
    _cached_coder_port_ctx = ps.cached_coder_port_ctx
    try:
        # WEBSEARCH-DEDUP (audit 2026-10-24): the availability guidance now
        # lives ONLY in _build_duo_coder_sys (duo_helpers gates on the same
        # per-run flag) - this second copy burned ~110 tokens per run saying
        # the same thing twice.
        # Writes were being truncated by the token limit or rejected as too large
        # AFTER full generation (7-minute total loss). Instruct proactively with
        # an exact per-call char cap (same source as the runtime tool check:
        # resolve_write_char_limits).
        try:
            _wb_hint_budget = max(1024, int(_duo_coder_tok))
            _wb_hint_cpt = float(ctx.settings.get("duo_write_chars_per_token", 2.5))
            _wb_limit = 20000
            try:
                from utils.tool import resolve_write_char_limits as _wcl
                _wb_limit = int((_wcl(exec_mdl, _wb_hint_budget, _wb_hint_cpt) or (20000, 20000))[0] or _wb_limit)
            except (ImportError, AttributeError, TypeError, ValueError, IndexError):
                pass
            _wb_hint_safe = max(2000, int(_wb_limit) - 1000)
            from core.duo_helpers import (
                resolve_coder_tool_mode as _rctm,
                is_read_only_request as _iror,
            )
            from tools.definitions import _tool_names_for_mode as _tnfm
            _pre_ro = bool(
                getattr(ctx, "read_only", False)
                or _iror(getattr(ctx, "user_input", "") or "")
            )
            _pre_tools = _tnfm(_rctm(ctx.settings, read_only=_pre_ro))
            _apply_patch_hint = (
                " To change SEVERAL files in one step (refactor: move + import "
                "update, rename caller + definition), prefer apply_patch with a "
                "unified diff (exact context lines required)."
                if "apply_patch" in _pre_tools else ""
            )
            _append_hint = (
                " If a write call is cut off by the output limit, the server keeps "
                "everything up to the last complete line and tells you the line — "
                "continue from there with write_file_append, never by rewriting "
                "from the start."
                if "write_file_append" in _pre_tools else ""
            )
            _sig_hint = (
                " For quick API/signature inspection without full reads, prefer "
                "get_signatures."
                if "get_signatures" in _pre_tools else ""
            )
            # WRITE-RULES-DEDUPE (2026-09-17): the full chunk/marker contract
            # also lives in the write_file/write_file_append tool descriptions
            # — the system block now carries only the per-model numbers.
            if not _pre_ro:
                _duo_coder_sys += (
                    f"\n\nWRITE RULES (soft target): write_file accepts at most ~{_wb_limit} "
                    f"characters per call (chunks well below ~{_wb_hint_safe}) and writes the "
                    f"COMPLETE file (create or overwrite). To change parts of an existing "
                    f"file: edit_file with old_text copied VERBATIM from your last read_file "
                    f"(must be unique in the file) and new_text as the replacement."
                    f"{_apply_patch_hint} NEVER drop "
                    f"existing module-level constants, functions, or imports when adding to a "
                    f"file; when moving a symbol to another module for backward compatibility, "
                    f"re-export it directly via `from new_module import symbol` (not a wrapper `def`)."
                    f"{_append_hint}{_sig_hint}"
                )
        except (AttributeError, KeyError, IndexError, TypeError, ValueError) as exc:
            logger.debug("[DUO] write-hint block skipped: %s", exc)

        try:
            _planner_is_coder = (
                _planner_model is not None
                and _planner_model == coder_mdl
            )
        except (NameError, UnboundLocalError):
            _planner_is_coder = False
        try:
            _plan_port_available = _plan_port is not None
        except (NameError, UnboundLocalError):
            _plan_port_available = False
        # STALE-PORT-GUARD (2026-08-31): "Planner=Coder" may only take over the
        # planner port as coder port if a server is really listening there.
        # Otherwise the coder inherits a phantom slot (dead port) and crashes
        # immediately with ConnectError (observed live in the planner path).
        _plan_port_alive = False
        _lsm_pv = None
        if _plan_port_available and _plan_port is not None:
            try:
                from backend.llama_server_manager import manager as _lsm_pv
                _plan_port_alive = await _lsm_pv._port_alive(_plan_port)
            except Exception:
                _plan_port_alive = False
        # CTX-ACTUAL-FOR-PLANNER (2026-09-06): the manager may have silently
        # degraded the slot to a smaller ctx (old: 768-MiB margin → 4096).
        # planner==coder must then NOT inherit the slot as coder — the coder
        # needs its full configured context and otherwise loads fresh.
        _plan_port_actual_ctx = 0
        _plan_port_vision = False
        if _plan_port_available and _plan_port_alive and _lsm_pv is not None:
            try:
                for _s_pp in _lsm_pv._slots:
                    if getattr(_s_pp, "port", None) == _plan_port and getattr(_s_pp, "_num_ctx", 0):
                        _plan_port_actual_ctx = int(_s_pp._num_ctx)
                        _plan_port_vision = bool(getattr(_s_pp, "_vision", False))
                        break
                if not _plan_port_actual_ctx:
                    async with httpx.AsyncClient(
                        **_LOCAL_HTTP,
                        timeout=httpx.Timeout(connect=3.0, read=3.0, write=3.0, pool=3.0),
                    ) as _c_pp:
                        _props_pp = (await _c_pp.get(f"http://127.0.0.1:{_plan_port}/props")).json()
                    _plan_port_actual_ctx = int((_props_pp.get("default_generation_settings") or {}).get("n_ctx") or 0)
            except Exception:
                _plan_port_actual_ctx = 0
        try:
            _plan_ctx_req = int(_plan_ctx_final or 0)
        except (NameError, TypeError):
            _plan_ctx_req = 0
        # CODER ALWAYS-VISION TOGGLE (2026-10-06, owner idea): when the
        # owner steers images regularly, the mid-run projector upgrade
        # (~15 s stall) is avoidable — load the coder WITH the projector
        # from the start. Opt-in (default OFF): the mmproj costs VRAM every
        # run even when no image ever arrives.
        _always_vision = (bool(ctx.settings.get("duo_coder_always_vision", False))
                          and not bool(ctx.settings.get("duo_coder_images_off", False)))
        # PLANNER-EVICT-BEFORE-CODER (2026-10-06, owner decision): the
        # planner slot may only be REUSED as the coder slot when it already
        # runs at the CODER's effective ctx. The old check compared against
        # the PLANNER's own ctx target — a planner at 8192 handed the coder
        # an 8192 slot while the coder budget said 80896, the exact
        # cached-port ctx mismatch that kills tool rounds (LD-SET 2497,
        # live 2026-10-06 13:03: "[Planner=Coder] stays in VRAM" with
        # ctx=8192 vs budget 80896). With the honest requirement, a normal
        # agentic run always evicts the planner slot before the coder
        # loads: same model → the ctx-mismatch kill+reload in ensure_loaded,
        # different model → the SERIAL-SLOTS evict below.
        try:
            _coder_ctx_need = (
                resolve_ctx(ctx.settings.get("duo_coder_ctx_agentic"), coder_mdl, "agentic")
                if ctx.duo_config.agentic_mode
                else resolve_ctx(ctx.settings.get("duo_coder_ctx_normal"), coder_mdl, "coder")
            )
        except (NameError, TypeError, ValueError):
            _coder_ctx_need = 0
        # Reuse only if the slot runs at >= planner req AND >= coder need.
        # Query errors (actual==0) → conservatively no reuse (a clean
        # reload is safer).
        _planner_ctx_ok = bool(
            _plan_port_actual_ctx
            and _plan_port_actual_ctx >= _plan_ctx_req
            and (_coder_ctx_need <= 0 or _plan_port_actual_ctx >= _coder_ctx_need)
        )
        _need_raw_vision = (_img_plan.get("coder") == "raw")
        from core.model_sampling import (
            is_positive_effort as _cp_reuse_is_pos_re,
            model_supports_thinking as _cp_reuse_mst,
            normalize_reasoning_effort as _cp_reuse_norm_re,
        )
        _cp_reuse_eff = _cp_reuse_norm_re((ctx.settings or {}).get("reasoning_effort"))
        _coder_wants_reasoning_on = bool(
            (_cp_reuse_is_pos_re(_cp_reuse_eff) or (_cp_reuse_eff == "auto" and bool(getattr(ctx.duo_config, "coder_tool_thinking", False))))
            and _cp_reuse_mst(exec_mdl)
        )
        _plan_port_reasoning_ok = True
        if _coder_wants_reasoning_on and _plan_port is not None and _lsm_pv is not None:
            try:
                _get_sbp = getattr(_lsm_pv, "get_slot_by_port", None)
                _pslot_ro = _get_sbp(int(_plan_port)) if callable(_get_sbp) else None
                if _pslot_ro is not None and getattr(_pslot_ro, "_reasoning_on", None) is False:
                    _plan_port_reasoning_ok = False
            except (AttributeError, TypeError, ValueError):
                pass
        if _planner_is_coder and _plan_port_available and _plan_port_alive \
                and _planner_ctx_ok and _plan_port_reasoning_ok \
                and (not _always_vision or _plan_port_vision) \
                and (not _need_raw_vision or _plan_port_vision):
            _cached_coder_port = _plan_port
            _cached_coder_port_ctx = _plan_port_actual_ctx  # honest slot ctx (>= coder need)
            try:
                for _s_pin in getattr(_lsm_pv, "_slots", ()):
                    if getattr(_s_pin, "port", None) == _plan_port and hasattr(_s_pin, "set_pinned"):
                        _s_pin.set_pinned(True)
                _duo_pinned.add(exec_mdl)
            except (AttributeError, TypeError, RuntimeError):
                pass
            logger.info("[Planner=Coder] Model stays in VRAM - slot ctx=%d covers coder need=%d (vision=%s)",
                        _plan_port_actual_ctx, max(_plan_ctx_req, _coder_ctx_need),
                        _plan_port_vision)
            yield await ctx.emit({
                "type": "status",
                "content": (
                    f"⚡ Planner=Coder — {_planner_model.split(':')[0]} stays in VRAM, "
                    f"slot ctx={_plan_port_actual_ctx} covers the coder"
                ),
            })
        elif _planner_is_coder and _plan_port_available and _plan_port_alive \
                and (not _planner_ctx_ok or (_always_vision and not _plan_port_vision)
                     or (_need_raw_vision and not _plan_port_vision)):
            _ctx_need_eff = max(_plan_ctx_req, _coder_ctx_need)
            if _planner_ctx_ok and (_always_vision or _need_raw_vision) and not _plan_port_vision:
                logger.info(
                    "[PLANNER=CODER] vision reload needed: planner slot has no projector — "
                    "planner slot evicted, coder loads fresh WITH mmproj")
                yield await ctx.emit({
                    "type": "status",
                    "content": (
                        "⚡ Coder needs vision projector — freeing planner slot "
                        "for fresh mmproj load."
                    ),
                })
            else:
                logger.warning(
                    "[PLANNER=CODER-CTX-MISMATCH] slot ctx=%d < required %d "
                    "(planner=%d, coder=%d) — planner slot evicted, coder "
                    "loads fresh at full ctx",
                    _plan_port_actual_ctx, _ctx_need_eff,
                    _plan_ctx_req, _coder_ctx_need,
                )
            # TRUE EVICTION (2026-10-06, steer retest): the fresh coder load
            # takes a FREE slot — without an explicit kill the planner slot
            # stayed resident. Two slots holding the same model then broke
            # every name-based lookup (incl. the steer-image vision upgrade
            # hitting the planner slot while the coder POSTed the other).
            try:
                from backend.llama_server_manager import manager as _lsm_pev
                await _lsm_pev.evict(_planner_model)
            except (RuntimeError, OSError) as _pev_err:
                logger.warning("[PLANNER=CODER] planner evict failed: %s", _pev_err)
            if not _planner_ctx_ok:
                yield await ctx.emit({
                    "type": "status",
                    "content": (
                        f"⚡ Planner=Coder — slot runs at ctx={_plan_port_actual_ctx} only, "
                        f"coder needs {_ctx_need_eff} — planner slot freed, "
                        "loading coder model fresh (full context)."
                    ),
                })
        elif _planner_is_coder and _plan_port_available and not _plan_port_alive:
            logger.warning(
                "[Planner=Coder] Planner port %s dead (phantom slot) — cache discarded, "
                "normal coder load runs.",
                _plan_port,
            )
            yield await ctx.emit({
                "type": "status",
                "content": "⚠ Planner=Coder port unreachable — reloading coder model",
            })

        try:
            _scp = _skip_coder_pin
        except (NameError, UnboundLocalError):
            _scp = False
        from backend.llama_server_manager import manager as _lsm2
        from backend.llama_manager_utils import VRAMPreFlightError as _VRAMPreFlightError
        _coder_load_ok = False
        # VRAM-FALLBACK-CTX (2026-09-07): when the coder is pushed to a smaller
        # model at a reduced ctx (_fb_ctx), this override pins _coder_ctx_eff
        # to the fallback ctx for the rest of the run — otherwise the tool
        # round keeps demanding the full target ctx and stops in the cached
        # ctx mismatch (LD-SET 2497). The override is RUN-local: a new run
        # starts again with the full target ctx; within this run there is
        # deliberately no mid-run upgrade path back to the original model
        # (fallback = model switch for the run), so no reset is needed
        # (only fresh across runs).
        _coder_ctx_override = 0
        if (_explore_ctx or _workers_were_loaded) and _scp:
            try:
                yield await ctx.emit({"type": "status", "content": "🧹 Freeing VRAM (unloading worker models)…"})
                _evicted_workers = 0
                from backend.llama_manager_utils import _nm as _canon_model
                _exec_canon = _canon_model(exec_mdl)
                _planner_canon = _canon_model(_planner_model)
                if _use_parallel:
                    for _ws_entry in _worker_slots:
                        _wm = _ws_entry.get("model", "")
                        if _canon_model(_wm) != _exec_canon:
                            await _lsm2.evict(_wm)
                            _evicted_workers += 1
                if _canon_model(_xexplore_mdl) != _exec_canon:
                    await _lsm2.evict(_xexplore_mdl)
                    _evicted_workers += 1
                try:
                    _loaded_after = await _lsm2.list_loaded()
                    for _lm in _loaded_after:
                        _lname = str(_lm.get("name") or _lm.get("model") or "")
                        if not _lname:
                            continue
                        if _canon_model(_lname) not in (_exec_canon, _planner_canon):
                            await _lsm2.evict(_lname)
                            _evicted_workers += 1
                # AttributeError: duck-typed managers (test fakes) may not expose list_loaded().
                except (AttributeError, RuntimeError, ValueError, OSError, httpx.HTTPError) as exc:
                    logger.debug("[DUO] stale-worker evict skipped: %s", exc)
                if _evicted_workers > 0:
                    await asyncio.sleep(1.5)
                if _cached_coder_port is not None:
                    _coder_load_ok = True
                    if _img_plan.get("coder") == "raw" and _plan_port_vision is True \
                            and CODER_VISION_NOTE not in _duo_coder_sys:
                        _duo_coder_sys += CODER_VISION_NOTE
                        logger.info("[DUO][VISION-GATE] [VISION] note added on Planner=Coder reuse")
                    yield await ctx.emit({"type": "status",
                        "content": f"✅ Coder ready ({exec_mdl.split(':')[0]} — Planner=Coder, no reload)"})
                    # FIX (2026-08-31): The fast path did not emit the "agent"
                    # event (coder phase switch in the frontend) → after
                    # "coder ready" nothing happened in the UI anymore.
                    if _subtasks:
                        yield await ctx.emit({"type": "status",
                            "content": f"🖊️ Coder active — {len(_subtasks)} subtask(s), starting with chunk 1"})
                    yield await ctx.emit({
                        "type": "agent",
                        "content": "Code",
                        "model": exec_mdl.split(":")[0] if exec_mdl else "Agentic",
                        "role": "Writes code",
                    })
                else:
                    # Keep the real resolve here (not the guarded
                    # `_coder_ctx_need` probe): a resolve failure must fail
                    # this load path as before, not silently load ctx=0.
                    _coder_ctx_post = (
                        resolve_ctx(ctx.settings.get("duo_coder_ctx_agentic"), coder_mdl, "agentic")
                        if ctx.duo_config.agentic_mode
                        else resolve_ctx(ctx.settings.get("duo_coder_ctx_normal"), coder_mdl, "coder")
                    )
                    yield await ctx.emit({"type": "status",
                        "content": f"⏳ Loading coder ({exec_mdl.split(':')[0]}, ctx={_coder_ctx_post})…"})
                    _coder_load_ok = False
                    _coder_ctx_try = _coder_ctx_post
                    _coder_ttl_s = float(ctx.settings.get("duo_coder_ttl_seconds", 0) or 0)
                    _coder_load_timeout = _coder_ttl_s if _coder_ttl_s > 0 else 150.0
                    # SERIAL-SLOTS (2026-09-10): evict the planner before the
                    # coder loads when the models differ. Previously both slots
                    # stayed resident when they fit side by side, which traded
                    # coder ctx headroom for a reload-free transition.
                    if bool(ctx.settings.get("duo_evict_planner_on_coder", True)):
                        try:
                            # SLOT-REUSE CANONICALIZATION (35B lever 8): the
                            # same-model decision must match the manager's
                            # slot matching (_nm): ':latest'/alias-suffix and
                            # label-casing differences are NOT different
                            # models — evicting the resident planner slot on
                            # such a label difference forced a full 15-35 s
                            # reload of identical weights.
                            from backend.llama_manager_utils import _nm as _canon_model
                            if _canon_model(_planner_model) != _canon_model(exec_mdl):
                                await _lsm2.evict(_planner_model)
                                logger.info(
                                    "[SERIAL-SLOTS] planner %s evicted for coder %s",
                                    _planner_model, exec_mdl,
                                )
                                yield await ctx.emit({"type": "status",
                                    "content": f"🧹 Planner unloaded — full VRAM for the coder."})
                        except (RuntimeError, OSError, asyncio.TimeoutError) as _serial_err:
                            logger.debug("[SERIAL-SLOTS] planner evict failed: %s", _serial_err)
                    # WORKER-PIN RELEASE (EOD-audit P2-1, 2026-11-01):
                    # unpin_all used to live only in the planner phase —
                    # planner-off/resume/skip runs never released the
                    # keep-warm pins, so pinned workers could block this
                    # coder pre-flight. Released here, right before the
                    # ladder; the planner phase re-pins nothing.
                    try:
                        _lsm2.unpin_all()
                    except Exception as _ua_err:
                        logger.debug("[SERIAL-SLOTS] unpin_all failed: %s", _ua_err)
                    for _cl_attempt in range(5):
                        try:
                            # VISION RELOAD HINT (2026-10-01): if the coder
                            # needs the projector but its slot runs without
                            # one, ensure_loaded will kill + restart with
                            # mmproj — tell the user up front.
                            if _img_plan.get("coder") == "raw":
                                try:
                                    _prev_slot = await _lsm2._find_loaded(exec_mdl)
                                except Exception:
                                    _prev_slot = None
                                if _prev_slot is not None and not _prev_slot._vision:
                                    _gguf_gb = 1.5
                                    try:
                                        from backend.llama_models import resolve_model_path as _rmp
                                        _gp = _rmp(exec_mdl)
                                        if _gp and Path(_gp).exists():
                                            _gguf_gb = Path(_gp).stat().st_size / (1024 ** 3)
                                    except (ImportError, AttributeError, OSError, RuntimeError, TypeError, ValueError, KeyError, IndexError):
                                        pass
                                    yield await ctx.emit({"type": "status",
                                        "content": f"loading with image support (mmproj), ~{max(15, int(_gguf_gb * 8))} s — one-time reload"})
                            yield await ctx.emit({"type": "status",
                                "content": f"⏳ Loading coder ({exec_mdl.split(':')[0]}, ctx={_coder_ctx_try})…"})
                            from core.model_sampling import (
                                is_positive_effort as _cp_is_pos_re,
                                model_supports_thinking as _cp_mst,
                                normalize_reasoning_effort as _cp_norm_re,
                            )
                            _cp_eff = _cp_norm_re((ctx.settings or {}).get("reasoning_effort"))
                            _cp_wants_think = (
                                _cp_is_pos_re(_cp_eff)
                                or (_cp_eff == "auto" and bool(ctx.duo_config.coder_tool_thinking))
                            )
                            if _cp_wants_think and _cp_mst(exec_mdl):
                                from backend.manager_load import set_reasoning_override as _set_cp_ro
                                _set_cp_ro(_lsm2, exec_mdl, True)
                            _coder_port = await asyncio.wait_for(
                                # STRICT-CTX: the coder needs its configured
                                # full ctx OR a clear error — never a silently
                                # degraded slot (manager: 768→256→error).
                                _lsm2.ensure_loaded(exec_mdl, num_ctx=_coder_ctx_try,
                                                    n_parallel=1, ctx_graceful=False, pin=True,
                                                    vision=(_img_plan.get("coder") == "raw" or _always_vision)),
                                timeout=_coder_load_timeout,
                            )
                            _coder_load_ok = True
                            ctx.stop_detail = ""
                            if _coder_ctx_try < _coder_ctx_post:
                                _coder_ctx_override = _coder_ctx_try
                            _coder_ctx_post = _coder_ctx_try
                            _cached_coder_port = _coder_port
                            _cached_coder_port_ctx = _coder_ctx_try
                            _duo_pinned.add(exec_mdl)
                            break
                        except asyncio.TimeoutError:
                            logger.warning(
                                "Coder load timeout (attempt %d/5) ctx=%d",
                                _cl_attempt + 1, _coder_ctx_try,
                            )
                            # LOAD-RACE FIX (2026-11-01): a timeout is usually
                            # a STALE half-initialized server from a racing
                            # load (live: a queued groot@131072 preload from
                            # run-end starved the real run's coder load — the
                            # old code logged "attempt 1/3" and hard-stopped
                            # IMMEDIATELY, no attempt 2 ever ran). Evict the
                            # stuck attempt and ride the same ctx ladder the
                            # other branches use; hard-stop only at the floor.
                            # EOD-AUDIT P1-1: the abort check MUST run before
                            # the retry — /stop is a cooperative Event (the
                            # emit succeeds anyway), so without this an
                            # aborted run burned ~10 min of load/kill churn.
                            if is_ctx_aborted(ctx):
                                async for _ev in _abort_preloop(
                                    ctx, "aborted", ["⏹ Coder load aborted (run was stopped)"],
                                    _ws_str, _explore_ctx, _done_tasks, _written_files,
                                ):
                                    yield _ev
                                ps.stop = True
                                return
                            try:
                                from backend.llama_server_manager import manager as _lsm_to
                                await _lsm_to.evict(exec_mdl)
                            except (ImportError, RuntimeError, ValueError, OSError, httpx.HTTPError) as exc:
                                logger.debug("[DUO] evict before context retry skipped: %s", exc)
                            if _cl_attempt < 4 and _coder_ctx_try > 8192:
                                _next_ctx = max(8192, int(_coder_ctx_try / 2))
                                yield await ctx.emit({"type": "status",
                                    "content": f"⟳ Coder load timeout at ctx={_coder_ctx_try} — evicting the "
                                              f"stuck load, retry {_cl_attempt+2}/5 with ctx={_next_ctx} in 4s…"})
                                await asyncio.sleep(4.0)
                                if is_ctx_aborted(ctx):
                                    # the sleep is the second abort window
                                    async for _ev in _abort_preloop(
                                        ctx, "aborted",
                                        ["⏹ Coder load aborted (run was stopped during retry wait)"],
                                        _ws_str, _explore_ctx, _done_tasks, _written_files,
                                    ):
                                        yield _ev
                                    ps.stop = True
                                    return
                                _coder_ctx_try = _next_ctx
                                continue
                            _duo_hard_stop = True
                            ctx.stop_detail = (
                                f"Loading {exec_mdl} took longer than {int(_coder_load_timeout)}s "
                                f"at context {_coder_ctx_try}.\n"
                                "Lower the context in the Agents tab or pick a smaller model.")
                            async for _ev in _abort_preloop(
                                ctx, "model_load_failed", [],
                                _ws_str, _explore_ctx, _done_tasks, _written_files,
                                hard_stop=True,
                            ):
                                yield _ev
                            ps.stop = True
                            return
                        except ModelNotReadyError as _not_ready:
                            # Trying again cannot help, and neither can a resume.
                            ctx.stop_detail = str(_not_ready)
                            _duo_hard_stop = True
                            async for _ev in _abort_preloop(
                                ctx, "model_load_failed", [],
                                _ws_str, _explore_ctx, _done_tasks, _written_files,
                                resume=False,
                            ):
                                yield _ev
                            ps.stop = True
                            return
                        except _VRAMPreFlightError as _vpf:
                            ctx.stop_detail = short_load_error(_vpf)
                            # NO-SILENT-FALLBACK (2026-09-15, user decision): a
                            # different (smaller) model must NEVER take over the
                            # coder role — a fallback model edits files it does
                            # not understand (live: 9b request, 4b fallback
                            # edited files blind). Abort with the exact reason
                            # instead. The ctx/VRAM guard (vram_guard) already
                            # catches the worst mismatches pre-run; this branch
                            # is for everything the guard's table misses.
                            # VRAM-BLOCK-CTX-CASCADE (2026-10-11): a pre-flight block is not a
                            # model mismatch - same model, smaller ctx. Cascade like the generic
                            # retry instead of hard-stopping (mellum @120832 blocked, @49152
                            # fits). Falls through to hard_stop on the last attempt or at floor.
                            if _cl_attempt < 4 and _coder_ctx_try > 8192:
                                _next_ctx = max(8192, int(_coder_ctx_try / 2))
                                logger.warning(
                                    "[CODER-VRAM] %s not loadable at ctx=%s (free=%d MiB, external=%d MiB) — "
                                    "retrying at ctx=%s",
                                    exec_mdl, _coder_ctx_try, _vpf.free_mib,
                                    _vpf.external_usage_est_mib, _next_ctx,
                                )
                                yield await ctx.emit({"type": "status",
                                    "content": f"⟳ Coder does not fit at ctx={_coder_ctx_try} "
                                              f"(only {_vpf.free_mib} MiB free) — retrying "
                                              f"attempt {_cl_attempt+2}/5 with ctx={_next_ctx} in 4s…"})
                                await asyncio.sleep(4.0)
                                if is_ctx_aborted(ctx):
                                    async for _ev in _abort_preloop(
                                        ctx, "aborted",
                                        ["⏹ Coder load aborted (run was stopped during retry wait)"],
                                        _ws_str, _explore_ctx, _done_tasks, _written_files,
                                    ):
                                        yield _ev
                                    ps.stop = True
                                    return
                                _coder_ctx_try = _next_ctx
                                continue
                            logger.warning(
                                "[CODER-VRAM] %s not loadable (free=%d MiB, external=%d MiB, ctx_try=%s) — "
                                "aborting, no fallback",
                                exec_mdl, _vpf.free_mib, _vpf.external_usage_est_mib, _coder_ctx_try,
                            )
                            _duo_hard_stop = True
                            _pre_loop_resume(ctx, _ws_str, _explore_ctx, _done_tasks, _written_files)
                            break
                        except Exception as _cl_err:
                            ctx.stop_detail = short_load_error(_cl_err)
                            if is_ctx_aborted(ctx):
                                async for _ev in _abort_preloop(
                                    ctx, "aborted", ["⏹ Coder load aborted (run was stopped)"],
                                    _ws_str, _explore_ctx, _done_tasks, _written_files,
                                ):
                                    yield _ev
                                ps.stop = True
                                return
                            logger.warning(
                                "Coder-load attempt %d/5 failed (%s): %s",
                                _cl_attempt + 1, type(_cl_err).__name__, str(_cl_err)[:120],
                            )
                            if _cl_attempt < 4:
                                _next_ctx = max(8192, int(_coder_ctx_try / 2))
                                yield await ctx.emit({"type": "status",
                                    "content": f"⟳ Coder load error ({type(_cl_err).__name__}), retry {_cl_attempt+2}/5 with ctx={_next_ctx} in 4s…"})
                                await asyncio.sleep(4.0)
                                _coder_ctx_try = _next_ctx
                                if is_ctx_aborted(ctx):
                                    async for _ev in _abort_preloop(
                                        ctx, "aborted", ["⏹ Coder load aborted (run was stopped)"],
                                        _ws_str, _explore_ctx, _done_tasks, _written_files,
                                    ):
                                        yield _ev
                                    ps.stop = True
                                    return
                    if not _coder_load_ok:
                        _duo_hard_stop = True
                        async for _ev in _abort_preloop(
                            ctx, "model_load_failed", [],
                            _ws_str, _explore_ctx, _done_tasks, _written_files,
                            hard_stop=True,
                        ):
                            yield _ev
                        ps.stop = True
                        return
                    yield await ctx.emit({"type": "status",
                        "content": f"✅ Coder ready ({exec_mdl.split(':')[0]})"})
                    # VISION-TRUTH GATE post-load (2026-10-04):
                    # /props.modalities.vision is read AFTER every load (also
                    # the in-loop reload). A dropped projector must not leave
                    # the raw-image plan + [VISION] note claiming the coder
                    # sees the image. None (/props unreachable) trusts the plan.
                    if _img_plan.get("coder") == "raw" and _coder_port is not None:
                        try:
                            from backend.llama_server_manager import manager as _lsm_vgate2
                            _cslot2 = _lsm_vgate2.get_slot_by_port(int(_coder_port))
                            _cv2 = getattr(_cslot2, "vision_active", None) if _cslot2 is not None else None
                            if _cv2 is False:
                                _img_plan, _vg_warns2 = effective_image_plan(
                                    _img_plan, coder_slot_vision=_cv2,
                                    has_description=bool(str(getattr(ctx, "image_description", "") or "").strip()))
                                # RETRACT EVIDENCE (2026-10-04): the
                                # negative test grades THIS line - it proves
                                # the note left the actually-sent system
                                # prompt (note present=True beforehand).
                                _had_note = CODER_VISION_NOTE in _duo_coder_sys
                                _duo_coder_sys = _duo_coder_sys.replace(CODER_VISION_NOTE, "")
                                logger.info("[DUO][VISION-GATE] [VISION] note retracted "
                                               "from coder system prompt (was present=%s)", _had_note)
                                for _w in _vg_warns2:
                                    logger.warning("[DUO][VISION-GATE] %s", _w)
                                    yield await ctx.emit({"type": "status", "content": "⚠ " + _w})
                            elif _cv2 is True:
                                # STRICT-VISION (2026-10-17): the projector IS
                                # loaded, so the claim is now proven. The
                                # pre-prompt build could not know it (this slot
                                # was loaded in this run) - add the note here.
                                if _img_plan.get("coder") == "raw" \
                                        and CODER_VISION_NOTE not in _duo_coder_sys:
                                    _duo_coder_sys += CODER_VISION_NOTE
                                    logger.info("[DUO][VISION-GATE] [VISION] note added "
                                                "(projector confirmed by /props)")
                            else:
                                # None = unproven (/props unreachable or no
                                # modalities field). Do not claim the model can
                                # see the image.
                                if CODER_VISION_NOTE in _duo_coder_sys:
                                    _duo_coder_sys = _duo_coder_sys.replace(CODER_VISION_NOTE, "")
                                    logger.warning("[DUO][VISION-GATE] coder vision state UNKNOWN "
                                                   "(/props reports no modalities?) - [VISION] note "
                                                   "not claimed (strict rule)")
                        except (ImportError, AttributeError, TypeError, ValueError) as _vg_err2:
                            logger.debug("[DUO][VISION-GATE] coder post-load check skipped: %s", _vg_err2)
                    if _subtasks:
                        yield await ctx.emit({"type": "status",
                            "content": f"🖊️ Coder active — {len(_subtasks)} subtask(s), starting with chunk 1"})
                    yield await ctx.emit({
                        "type": "agent",
                        "content": "Code",
                        "model": exec_mdl.split(":")[0] if exec_mdl else "Agentic",
                        "role": "Writes code",
                    })
            except Exception as _evict_err:
                # hits a dead port → TCP close → frontend: "Error in input stream".
                logger.warning("Worker-evict/coder-load after explore failed: %s", _evict_err)
                if not _coder_load_ok:
                    _duo_hard_stop = True
                    async for _ev in _abort_preloop(
                        ctx, "hard_stop",
                        [f"⛔ Coder could not be loaded after evict error: {str(_evict_err)[:80]}"],
                        _ws_str, _explore_ctx, _done_tasks, _written_files,
                        hard_stop=True,
                    ):
                        yield _ev
                    ps.stop = True
                    return
    finally:
        ps.duo_coder_sys = _duo_coder_sys
        ps.always_vision = _always_vision
        ps.coder_ctx_override = _coder_ctx_override
        ps.coder_port = _coder_port
        ps.cached_coder_port = _cached_coder_port
        ps.cached_coder_port_ctx = _cached_coder_port_ctx
        ps.img_plan = _img_plan
        ps.duo_hard_stop = _duo_hard_stop
