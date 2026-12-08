"""Pre-explore: run_pre_explore orchestration (part of hive_functions/pre_explore)."""

from __future__ import annotations

from backend.llama_models import _strip_alias
import asyncio
import time

from .context import _build_explore_ctx
from .partition import _make_fallback_partition
from .context import _merge_partition_messages
from .llm import _reset_pre_explore_usage
from .llm import _snapshot_pre_explore_usage
from .partition import _worker_drain
from .contracts import logger, reset_contract_fail_count

async def run_pre_explore(
    *,
    model:         str,
    port:          int,
    partitions:    list[dict],
    workspace:     str,
    tree_ctx:      str = "",
    user_input:    str = "",
    worker_slots:  list[dict] | None = None,
    parallel:      bool = True,
    msg_cap:       int = 14,
    max_tool_rounds: int = 20,
    websearch_fn=None,
    aborted_fn=None,
    emit_fn=None,
    pctx:          int = 0,
    thinking_override: bool | None = None,
    llm_read_timeout: float = 300.0,
    results_sink: list[dict] | None = None,
) -> tuple[str, list, list, list]:


    reset_contract_fail_count()
    _reset_pre_explore_usage()
    if not partitions:
        partitions = await _make_fallback_partition(workspace, tree_ctx, user_input)
        if not partitions:
            logger.warning("run_pre_explore: no partitions and fallback empty - skipping explore")
            return "", [], [], []
        logger.info("run_pre_explore: fallback partition generated (%d files)", len(partitions[0].get("paths", [])))

    # Build the worker slots
    slots: list[dict] = []
    if parallel and worker_slots:
        slots = list(worker_slots)
    if not slots:
        slots = [{
            "model": _strip_alias(model),
            "port":  port,
            "key":   f"{_strip_alias(model)}@{port}",
            "ctx":   pctx,
        }]

    n_workers = len(slots)
    n_parts = len(partitions)
    logger.info(
        "run_pre_explore: %d partitions, %d workers, pctx=%d (LLM-based)",
        n_parts, n_workers, pctx,
    )

    # Precompute the sibling map
    _sibling_map: dict[str, list[str]] = {}
    for part in partitions:
        if part is None:
            continue
        _lbl = part.get("label", "?")
        _base = _lbl.split(":sz")[0]
        _sibling_map.setdefault(_base, []).append(_lbl)

    queue: asyncio.Queue = asyncio.Queue()
    for part in partitions:
        if part is not None:
            await queue.put(part)

    results: list[dict] = results_sink if results_sink is not None else []

    # Worker starten
    tasks = []
    for i, slot in enumerate(slots):
        slot_ctx = int(slot.get("ctx") or slot.get("num_ctx") or pctx)
        task = asyncio.create_task(
            _worker_drain(
                worker_model=slot.get("model", model),
                worker_port=int(slot.get("port", port)),
                worker_key=slot.get("key", f"{_strip_alias(slot.get('model', model))}@{slot.get('port', port)}"),
                worker_idx=i,
                worker_total=n_workers,
                queue=queue,
                results=results,
                workspace=workspace,
                tree_ctx=tree_ctx,
                pctx=slot_ctx,
                task=user_input,
                sibling_map=_sibling_map,
                max_tool_rounds=max_tool_rounds,
                emit_fn=emit_fn,
                aborted_fn=aborted_fn,
                thinking_override=thinking_override,
                llm_read_timeout=llm_read_timeout,
            )
        )
        tasks.append(task)

    # GATHER-FIX (2026-10-20): gather() returns a future, create_task() wants
    # a coroutine -> TypeError, the parallel exploration never ran.
    _gather_task = asyncio.ensure_future(asyncio.gather(*tasks, return_exceptions=True))
    _last_live_emit = 0.0
    _emitted_comp = 0
    _emitted_prompt = 0
    _emitted_cached = 0
    _emitted_gen_ms = 0.0
    _emitted_e2e_ms = 0.0
    _emitted_prompt_ms = 0.0
    _emitted_reqs = 0
    try:
        while not _gather_task.done():
            await asyncio.sleep(0.5)
            _now_mono = time.monotonic()
            if emit_fn and (_now_mono - _last_live_emit) >= 2.0 and any(t and not t.done() for t in tasks):
                _last_live_emit = _now_mono
                try:
                    _lu = _snapshot_pre_explore_usage()
                    _cur_comp = int(_lu.get("completion_tokens") or 0)
                    _cur_prompt = int(_lu.get("prompt_tokens") or 0)
                    _cur_cached = int(_lu.get("cached_tokens") or 0)
                    _cur_gms = float(_lu.get("gen_ms") or 0.0)
                    _cur_ems = float(_lu.get("e2e_ms") or 0.0)
                    _cur_pms = float(_lu.get("prompt_ms") or 0.0)
                    _cur_reqs = int(_lu.get("requests") or 0)
                    _d_comp = max(0, _cur_comp - _emitted_comp)
                    _d_prompt = max(0, _cur_prompt - _emitted_prompt)
                    _d_cached = max(0, _cur_cached - _emitted_cached)
                    _d_gms = max(0.0, _cur_gms - _emitted_gen_ms)
                    _d_ems = max(0.0, _cur_ems - _emitted_e2e_ms)
                    _d_pms = max(0.0, _cur_pms - _emitted_prompt_ms)
                    _d_reqs = max(0, _cur_reqs - _emitted_reqs)
                    if _d_comp or _d_prompt:
                        _emitted_comp = max(_emitted_comp, _cur_comp)
                        _emitted_prompt = max(_emitted_prompt, _cur_prompt)
                        _emitted_cached = max(_emitted_cached, _cur_cached)
                        _emitted_gen_ms = max(_emitted_gen_ms, _cur_gms)
                        _emitted_e2e_ms = max(_emitted_e2e_ms, _cur_ems)
                        _emitted_prompt_ms = max(_emitted_prompt_ms, _cur_pms)
                        _emitted_reqs = max(_emitted_reqs, _cur_reqs)
                        _d_tps = round(_d_comp / (_d_gms / 1000.0), 2) if (_d_comp > 0 and _d_gms > 0) else 0.0
                        await emit_fn({"type": "usage_meta", "phase": "pre_explore",
                                       "completion_tokens": _d_comp,
                                       "prompt_tokens": _d_prompt,
                                       "cached_tokens": _d_cached,
                                       "gen_ms": round(_d_gms, 1),
                                       "e2e_ms": round(_d_ems, 1),
                                       "prompt_ms": round(_d_pms, 1),
                                       "decode_tps": _d_tps,
                                       "requests": max(1, _d_reqs)})
                    if pctx and int(pctx) > 0:
                        _est = _cur_prompt + _cur_comp
                        await emit_fn({"type": "ctx_meter", "est_tokens": _est,
                                       "ctx_limit": int(pctx), "compressing": False})
                except Exception as exc:
                    logger.debug("pre-explore usage emit skipped: %s", exc)
        _gather_out = await _gather_task
    finally:
        for _wt in tasks:
            if not _wt.done():
                _wt.cancel()
        if not _gather_task.done():
            _gather_task.cancel()

    # Log task-level exceptions from gather (crashes BEFORE results.append)
    if _gather_out:
        import traceback as _tb_ex2
        for _i, _r in enumerate(_gather_out):
            if isinstance(_r, BaseException):
                logger.error("[PRE-EXPLORE-GATHER-EXCEPTION] Worker %d crashed: %s\n%s", _i, _r, _tb_ex2.format_exception(type(_r), _r, _r.__traceback__))

    # Filter non-dict results — log exceptions instead of silently dropping them
    _valid = []
    for _i, _r in enumerate(results):
        if isinstance(_r, BaseException):
            import traceback as _tb_ex
            logger.error("[PRE-EXPLORE-EXCEPTION] Worker %d crashed: %s\n%s", _i, _r, _tb_ex.format_exception(type(_r), _r, _r.__traceback__))
        elif isinstance(_r, dict):
            _valid.append(_r)
        else:
            logger.warning("[PRE-EXPLORE-UNKNOWN] Worker %d returned non-dict: %s", _i, type(_r).__name__)
    results = _valid

    contracts = [r.get("contract", {}) for r in results if r.get("contract")]

    # Build the explore context
    explore_ctx = _build_explore_ctx(results)

    # Statistics
    total_files_read = sum(r.get("n_files_read", 0) for r in results)
    total_read_calls = sum(r.get("read_calls", 0) for r in results)
    total_files = sum(len(p.get("paths") or p.get("files") or []) for p in partitions if p is not None)

    # Collect chat messages from all workers for coder bridge
    all_msgs = _merge_partition_messages(results)

    logger.info(
        "run_pre_explore done — %d partitions, %d/%d files read (%d tool calls), %d contracts, ctx=%d chars, %d bridge msgs",
        len(results), total_files_read, total_files, total_read_calls,
        len(contracts), len(explore_ctx), len(all_msgs),
    )

    _u = _snapshot_pre_explore_usage()
    if emit_fn:
        _fin_comp = int(_u.get("completion_tokens") or 0)
        _fin_prompt = int(_u.get("prompt_tokens") or 0)
        _fin_cached = int(_u.get("cached_tokens") or 0)
        _fin_gms = float(_u.get("gen_ms") or 0.0)
        _fin_ems = float(_u.get("e2e_ms") or 0.0)
        _fin_pms = float(_u.get("prompt_ms") or 0.0)
        _fin_reqs = int(_u.get("requests") or 0)
        _d_comp = max(0, _fin_comp - _emitted_comp)
        _d_prompt = max(0, _fin_prompt - _emitted_prompt)
        _d_cached = max(0, _fin_cached - _emitted_cached)
        _d_gms = max(0.0, _fin_gms - _emitted_gen_ms)
        _d_ems = max(0.0, _fin_ems - _emitted_e2e_ms)
        _d_pms = max(0.0, _fin_pms - _emitted_prompt_ms)
        _d_reqs = max(0, _fin_reqs - _emitted_reqs)
        if _d_comp or _d_prompt:
            _d_tps = round(_d_comp / (_d_gms / 1000.0), 2) if (_d_comp > 0 and _d_gms > 0) else 0.0
            try:
                await emit_fn({"type": "usage_meta", "phase": "pre_explore",
                               "completion_tokens": _d_comp,
                               "prompt_tokens": _d_prompt,
                               # TOKEN-TRACKER (2026-08-25): pass cached along — this was missing,
                               "cached_tokens": _d_cached,
                               "gen_ms": round(_d_gms, 1),
                               "e2e_ms": round(_d_ems, 1),
                               "prompt_ms": round(_d_pms, 1),
                               "decode_tps": _d_tps,
                               "requests": max(1, _d_reqs)})
            except Exception as exc:
                logger.debug("pre-explore usage emit skipped: %s", exc)

    return explore_ctx, results, contracts, all_msgs
