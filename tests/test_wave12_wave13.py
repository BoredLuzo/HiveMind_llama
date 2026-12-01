# -*- coding: utf-8 -*-
"""Wave 12 & Wave 13 regression tests.

Wave 12: unified runtime_flags (6 absorbed loader keys, partial-dict preservation,
canonical kv_cache_type preference, runtime_sync deleted, zero ruff F401 ignores,
estimate_vram_gb_for_model).

Wave 13: unified per-run cleanup in _unregister_abort (pause wake, tools.runner
clear_run_state, ask_user_governor cleanup, _register_abort stale delegation),
shared wait_manual_pause (resume, abort-during-pause, chat abort, run abort,
CancelledError), and subagent_lite unpin of pre-loaded unpinned slots.
"""
from __future__ import annotations

import asyncio
import copy
import sys
import time
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests._harness import Harness  # noqa: E402

h = Harness(style="plain", pad=True)
check = h.check


# ── Wave 12: unified runtime flags & F401 cleanup ─────────────────────────────
def _test_wave12() -> None:
    import backend.llama_config as lc
    import backend.llama_manager_utils as lmu
    import backend.llama_vram_table as lvt
    from backend.runtime_flags import RUNTIME_FLAG_KEYS, apply_runtime_flags

    check("W12: backend/runtime_sync.py is deleted",
          not (ROOT / "backend" / "runtime_sync.py").exists())
    ruff_toml = (ROOT / "ruff.toml").read_text(encoding="utf-8")
    pfi_section = ruff_toml.split("[lint.per-file-ignores]", 1)[1] if "[lint.per-file-ignores]" in ruff_toml else ""
    check("W12: ruff.toml has no F401 per-file-ignores",
          '"F401"' not in pfi_section)

    expected_loader_keys = {
        "moe_cpu_experts",
        "moe_cache_mib",
        "llama_fit",
        "llama_fit_target_mib",
        "llama_vk_disable_host_visible_vidmem",
        "vram_budget_gb",
    }
    check("W12: RUNTIME_FLAG_KEYS includes all 6 absorbed loader keys",
          expected_loader_keys.issubset(RUNTIME_FLAG_KEYS))

    saved = (
        copy.deepcopy(lc.MOE_CPU_EXPERTS),
        lc.MOE_CACHE_MIB,
        lc.LLAMA_FIT,
        lc.LLAMA_FIT_TARGET_MIB,
        lc.VK_DISABLE_HOST_VISIBLE_VIDMEM,
        lc.KV_CACHE_TYPE,
        lmu.VRAM_BUDGET_GB,
        lc.LLAMA_UBATCH,
    )
    try:
        apply_runtime_flags({
            "moe_cpu_experts": {"qwen3:30b": 24},
            "moe_cache_mib": 1024,
            "llama_fit": False,
            "llama_fit_target_mib": 512,
            "llama_vk_disable_host_visible_vidmem": False,
            "vram_budget_gb": 14.5,
            "llama_kv_cache_type": "q8_0",
            "kv_cache_type": "f16",
        }, load_missing=False)
        check("W12: apply_runtime_flags applies all 6 loader keys",
              lc.MOE_CPU_EXPERTS == {"qwen3:30b": 24}
              and lc.MOE_CACHE_MIB == 1024
              and lc.LLAMA_FIT is False
              and lc.LLAMA_FIT_TARGET_MIB == 512
              and lc.VK_DISABLE_HOST_VISIBLE_VIDMEM is False
              and lmu.VRAM_BUDGET_GB == 14.5)
        check("W12: canonical llama_kv_cache_type beats legacy kv_cache_type",
              lc.KV_CACHE_TYPE == "q8_0")

        # Partial dict must NOT clobber omitted loader keys
        apply_runtime_flags({"llama_ubatch_size": 384}, load_missing=False)
        check("W12: partial dict preserves omitted loader keys",
              lc.MOE_CPU_EXPERTS == {"qwen3:30b": 24}
              and lc.MOE_CACHE_MIB == 1024
              and lc.LLAMA_FIT is False
              and lc.LLAMA_FIT_TARGET_MIB == 512
              and lc.VK_DISABLE_HOST_VISIBLE_VIDMEM is False
              and lmu.VRAM_BUDGET_GB == 14.5
              and lc.KV_CACHE_TYPE == "q8_0")

        # Legacy kv_cache_type works when canonical key is absent
        apply_runtime_flags({"kv_cache_type": "f16"}, load_missing=False)
        check("W12: legacy kv_cache_type accepted when canonical absent",
              lc.KV_CACHE_TYPE == "f16")
    finally:
        (
            lc.MOE_CPU_EXPERTS,
            lc.MOE_CACHE_MIB,
            lc.LLAMA_FIT,
            lc.LLAMA_FIT_TARGET_MIB,
            lc.VK_DISABLE_HOST_VISIBLE_VIDMEM,
            lc.KV_CACHE_TYPE,
            lmu.VRAM_BUDGET_GB,
            lc.LLAMA_UBATCH,
        ) = saved

    with mock.patch("backend.gguf_meta.read_gguf_metadata", return_value={"file_size_gb": 10.0}):
        est = lvt.estimate_vram_gb_for_model("unknown-custom-model-w12:q4")
    check("W12: estimate_vram_gb_for_model uses GGUF file_size_gb * 1.08 fallback",
          est == 10.8, f"got={est!r}")


# ── Wave 13: unified per-run cleanup ──────────────────────────────────────────
def _test_wave13_cleanup() -> None:
    import infra.ask_user_governor as gov
    import infra.run_control as rc
    import tools.runner as tr

    rid = "w13_cleanup_run"
    rc._register_abort(rid)
    rc._register_step_skip(rid)
    pause_ev = asyncio.Event()
    rc._pause_events[rid] = pause_ev
    rc._user_answers[rid] = "yes"
    rc._user_questions[rid] = "q?"
    rc._decision_ids[rid] = "dec1"
    rc._steer_queue[rid] = [{"text": "hi", "images": []}]
    gov.record_ask_user(rid)
    tr._pending_approvals[rid] = {"tool": "write_file"}
    tr._approval_pre_decisions[rid] = {"decision": "allow"}
    tr._card_staged[rid] = {"tool": "write_file"}
    tr._approval_expired[rid] = True
    tr._approval_resolved_ids[rid] = {"id1"}
    tr._approval_free_pass[rid] = "write"
    tr._files_written_by_run[rid] = {"a.py"}
    tr._approval_once_paths[rid] = {"a.py"}
    tr._approval_memory[rid] = {"write_file": "allow"}
    auto_off_ev = asyncio.Event()
    tr._approval_auto_off_events[rid] = auto_off_ev

    rc._unregister_abort(rid)

    check("W13: _unregister_abort wakes pending _pause_events before popping",
          pause_ev.is_set() and rid not in rc._pause_events)
    check("W13: _unregister_abort clears step_skip, steer, and pause maps",
          rid not in rc._step_skip_registry
          and rid not in rc._steer_queue
          and rid not in rc._user_answers
          and rid not in rc._decision_ids)
    check("W13: _unregister_abort cleans ask_user_governor state",
          rid not in gov._ASK_USER_HISTORY)
    check("W13: _unregister_abort invokes tools.runner.clear_run_state and wakes auto_off",
          auto_off_ev.is_set()
          and rid not in tr._pending_approvals
          and rid not in tr._approval_pre_decisions
          and rid not in tr._card_staged
          and rid not in tr._approval_expired
          and rid not in tr._approval_resolved_ids
          and rid not in tr._approval_free_pass
          and rid not in tr._files_written_by_run
          and rid not in tr._approval_once_paths
          and rid not in tr._approval_memory
          and rid not in tr._approval_auto_off_events)

    # Stale sweep in _register_abort delegates to _unregister_abort
    stale_rid = "w13_stale_run"
    rc._register_abort(stale_rid)
    rc._run_abort_registry_ts[stale_rid] = time.time() - 9000
    tr._files_written_by_run[stale_rid] = {"stale.py"}
    stale_pause = asyncio.Event()
    rc._pause_events[stale_rid] = stale_pause

    fresh_rid = "w13_fresh_run"
    try:
        rc._register_abort(fresh_rid)
        check("W13: _register_abort stale sweep delegates to _unregister_abort",
              stale_pause.is_set()
              and stale_rid not in rc._run_abort_registry
              and stale_rid not in tr._files_written_by_run)
    finally:
        rc._unregister_abort(fresh_rid)


# ── Wave 13: shared wait_manual_pause ─────────────────────────────────────────
async def _test_wave13_wait_manual_pause() -> None:
    import infra.run_control as rc

    # 1. Resume returns False and clears manual-pause dicts
    rid1 = "w13_pause_resume"
    rc._register_abort(rid1)
    try:
        task = asyncio.create_task(rc.wait_manual_pause(rid1, "chat_w13_1"))
        await asyncio.sleep(0.01)
        rc.signal_resume(rid1)
        aborted = await task
        check("W13: wait_manual_pause returns False on resume and cleans signals",
              aborted is False
              and rid1 not in rc._RESUME_SIGNALS
              and rid1 not in rc._ABORT_DURING_PAUSE_SIGNALS)
    finally:
        rc._unregister_abort(rid1)

    # 2. Abort-during-pause returns True
    rid2 = "w13_pause_abort_sig"
    rc._register_abort(rid2)
    try:
        task = asyncio.create_task(rc.wait_manual_pause(rid2, "chat_w13_2"))
        await asyncio.sleep(0.01)
        rc.signal_abort_during_pause(rid2)
        aborted = await task
        check("W13: wait_manual_pause returns True on abort_during_pause",
              aborted is True and rid2 not in rc._ABORT_DURING_PAUSE_SIGNALS)
    finally:
        rc._unregister_abort(rid2)

    # 3. Chat abort returns True
    rid3 = "w13_pause_chat_abort"
    cid3 = "chat_w13_3"
    rc._register_abort(rid3)
    await rc._clear_abort_event(cid3)
    try:
        task = asyncio.create_task(rc.wait_manual_pause(rid3, cid3))
        await asyncio.sleep(0.01)
        (await rc._get_abort_event(cid3)).set()
        aborted = await task
        check("W13: wait_manual_pause returns True on chat abort", aborted is True)
    finally:
        rc._unregister_abort(rid3)
        rc._chat_abort_registry.pop(cid3, None)

    # 4. Run abort returns True
    rid4 = "w13_pause_run_abort"
    run_ev4 = rc._register_abort(rid4)
    try:
        task = asyncio.create_task(rc.wait_manual_pause(rid4, None))
        await asyncio.sleep(0.01)
        run_ev4.set()
        aborted = await task
        check("W13: wait_manual_pause returns True on run abort", aborted is True)
    finally:
        rc._unregister_abort(rid4)

    # 5. CancelledError cleans up manual pause state
    rid5 = "w13_pause_cancel"
    rc._register_abort(rid5)
    try:
        task = asyncio.create_task(rc.wait_manual_pause(rid5, None))
        await asyncio.sleep(0.01)
        task.cancel()
        cancelled = False
        try:
            await task
        except asyncio.CancelledError:
            cancelled = True
        check("W13: wait_manual_pause cleans signals on CancelledError",
              cancelled is True
              and rid5 not in rc._RESUME_SIGNALS
              and rid5 not in rc._ABORT_DURING_PAUSE_SIGNALS)
    finally:
        rc._unregister_abort(rid5)


# ── Wave 13: subagent_lite unpin of pre-loaded unpinned slot ──────────────────
async def _test_wave13_subagent_unpin() -> None:
    import backend.llama_server_manager as lsm
    import core.subagent_lite as sl

    async def _run_case(pre_pinned: bool) -> tuple[list[str], list[str]]:
        evicted: list[str] = []
        unpinned: list[str] = []
        slot = types.SimpleNamespace(model="qwen3:8b", is_running=True, pinned=pre_pinned)

        class _FakeMgr:
            _slots = [slot]

            async def ensure_loaded(self, model: str, num_ctx: int = 8192, pin: bool = False) -> int:
                if pin:
                    slot.pinned = True
                return 18099

            async def evict(self, model: str) -> None:
                evicted.append(model)

            async def unpin(self, model: str) -> None:
                unpinned.append(model)
                slot.pinned = False

        async def _fake_call(_port, _model, _messages):
            return {"content": "done summary", "tool_calls": []}

        with mock.patch.object(lsm, "manager", _FakeMgr()), \
             mock.patch.object(sl, "_call_model", side_effect=_fake_call):
            out = await sl._run_sub_loop("check files", None, "qwen3:8b", 8192, cfg={})
        assert "done summary" in out
        return evicted, unpinned

    ev1, unp1 = await _run_case(pre_pinned=False)
    check("W13: subagent_lite unpins pre-loaded unpinned slot without evicting",
          ev1 == [] and unp1 == ["qwen3:8b"], f"ev={ev1} unp={unp1}")

    ev2, unp2 = await _run_case(pre_pinned=True)
    check("W13: subagent_lite preserves pre-existing pin on pre-loaded slot",
          ev2 == [] and unp2 == [], f"ev={ev2} unp={unp2}")


def main() -> int:
    _test_wave12()
    _test_wave13_cleanup()
    asyncio.run(_test_wave13_wait_manual_pause())
    asyncio.run(_test_wave13_subagent_unpin())
    return h.finish("wave12_wave13")


if __name__ == "__main__":
    sys.exit(main())
