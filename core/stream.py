"""Orchestrator — refactored run_stream() delegating to extracted runners."""

import logging
import time

from backend.model_ready import LOAD_ERRORS, short_load_error
from backend.run_error import explain_error
from utils.bg_tasks import spawn


async def run_stream_orchestrated(ctx):
    """Orchestrate a stream run by routing to the appropriate runner.

    Replaces the 7,400-line run_stream() body in server.py.
    The RunContext must be fully populated before calling.
    """
    if ctx.complexity == "code_duo":
        async for event in run_code_duo(ctx):
            yield event
        return

    # Shared preamble for direct/pipeline modes
    yield await ctx.emit({"type": "complexity", "content": ctx.complexity, "source": ctx.complexity_source})
    if ctx.auto_memory_from_input:
        spawn(ctx.auto_memory_from_input(ctx.user_input), name="auto_memory")

    runner = run_direct if ctx.complexity in ("trivial", "simple") else run_pipeline
    try:
        async for event in runner(ctx):
            yield event
    except LOAD_ERRORS as exc:
        yield await ctx.emit(ctx.done_event(
            round(time.time() - ctx.t_total, 1), "model_load_failed",
            detail=short_load_error(exc), **ctx.collect_done_metrics()))
    except Exception as exc:
        logging.getLogger("hivemind.server").exception("[RUN-STOP] %s run failed", ctx.complexity)
        yield await ctx.emit(ctx.done_event(
            round(time.time() - ctx.t_total, 1), "error",
            detail=explain_error(exc), **ctx.collect_done_metrics()))


# Late imports to avoid circular dependencies at module level
from core.direct_runner import run_direct
from core.pipeline_runner import run_pipeline
from core.duo_runner import run_code_duo
