"""Explore-only round detection (F13, 2026-11-08).

The per-round exploration-loop detector and the write-tool reset lived
inline in run_code_duo. Moved into a small async helper because the
run_bash snapshot uses `asyncio.to_thread`; the runner keeps the break.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging

from core.duo_helpers import _collect_new_explore_paths
from core.tool_executor import WRITE_TOOLS as _BASE_WRITE_TOOLS
from hive_functions.chunking import compute_bash_changed, resolve_explore_reset

logger = logging.getLogger("hivemind.duo")

_EXPLORE_TOOLS = {
    "find_files", "search_code", "list_dir", "read_file",
    "get_signatures", "find_references",
}
_WRITE_TOOLS = set(_BASE_WRITE_TOOLS) | {"undo_last", "run_bash", "run_python", "run_tests"}


@dataclasses.dataclass
class _ExploreRoundResult:
    explore_only_rounds: int = 0
    explored_new: bool = False
    loop_detected: bool = False
    action: str = "proceed"          # "break" when the threshold is reached
    events: list = dataclasses.field(default_factory=list)
    nudge_message: str = ""


async def _explore_round_gate(
    ctx, *, round_tool_names, dr_tcs, seen_explore_paths,
    explore_only_rounds, contracts_raw, explore_ctx, exec_mdl,
    until_finished, snap_before, ws_str, pre_explore_msgs, written_files,
    snapshot_fn,
) -> _ExploreRoundResult:
    """Update the explore-only streak or reset it on write tools."""
    res = _ExploreRoundResult(explore_only_rounds=explore_only_rounds)
    if round_tool_names and round_tool_names.issubset(_EXPLORE_TOOLS):
        _new_explore = _collect_new_explore_paths(dr_tcs, seen_explore_paths)
        res.explored_new = bool(_new_explore)
        # consecutive rounds only: a new target is progress and starts over
        res.explore_only_rounds = 0 if _new_explore else res.explore_only_rounds + 1
        # EXPLORE-COUNT only (2026-12-11): no nudge, no stop. Reading new
        # files is progress (audits read hundreds); real repetition is caught
        # by the loop detector in core/tool_executor.py (same call, ABAB,
        # ABCABC, same file read again) with one hint, then a stop.
        if res.explore_only_rounds:
            logger.info("[EXPLORE-METER] explore_only_rounds=%d", res.explore_only_rounds)
        return res
    if round_tool_names & _WRITE_TOOLS:
        _bash_changed = None
        if round_tool_names == {"run_bash"} and snap_before is not None:
            _snap_after = await asyncio.to_thread(
                snapshot_fn, ws_str, explore_ctx, pre_explore_msgs,
                written_files, contracts_raw)
            _bash_changed = compute_bash_changed(snap_before, _snap_after)
        res.explore_only_rounds = resolve_explore_reset(
            round_tool_names, _bash_changed, res.explore_only_rounds)
    return res
