"""Regression suite for v1.6.7 post-audit fixes (F1-F9) and Live-Run UI fixes."""

from __future__ import annotations

import asyncio
import base64
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


async def _run_all() -> None:
    import core.state as _st
    from context.chat import _extract_task_complete_from_html
    from context.compression import _evict_stale_tool_outputs
    from core import budgets as _budgets
    from core.agentic_duo_state import DuoRoundState
    from core.duo_compress_cycle import _format_compress_inventory, _walk_workspace_inventory
    from core.duo_loop_guards import _DuoLoopGuardsState, _duo_loop_guards
    from core.duo_runner import _duo_final_test
    from core.tool_exec_helpers import ToolRoundState
    from core.tool_executor import _cap_for_tool, _cap_tool_result, execute_tool_round
    from core.tool_guards import make_tool_context_compactor
    from hive_functions.chunking import ChunkState
    from hive_functions.hivemind_feature.ast_tools import get_directory_signatures_report
    from hive_functions.memory import ToolContextLRU
    from tools.handlers.code_intel import _inline_tool_find_files, _inline_tool_get_signatures
    from tools.runner import (
        _files_read_in_run,
        _files_seen_in_run,
        _files_written_in_run,
        _read_signatures,
        _run_inline_tool,
    )

    prev_lsp = _st.settings.get("lsp_enabled")
    _st.settings["lsp_enabled"] = False
    try:
        # ── Live Bug A: view_image base64 does not inflate DELTA-ON-REAL ──
        b64_blob = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n" + b"x" * 450_000).decode("ascii")
        dtool_msgs_vi = [
            {"role": "system", "content": "You are a coder."},
            {"role": "user", "content": "Inspect the game screenshot."},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "[view_image] Attached screenshot"},
                    {"type": "image_url", "image_url": {"url": b64_blob}},
                ],
            },
        ]
        real_tok = [17128]
        est_at_real = [16500]
        at_len = [2]
        lg_ctx = SimpleNamespace(
            settings={"duo_pin_static_map": False},
            exec_ctrl=SimpleNamespace(aborted=False),
        )
        lg_ps = _DuoLoopGuardsState(
            exec_mdl="local:coder",
            actual_ctx=70000,
            dtool_ctx_requested=70000,
            slot_degraded=False,
            total_tool_rounds=3,
            dtool_msgs=dtool_msgs_vi,
            dtool_opts={"num_ctx": 70000},
            coder_real_prompt_tokens=real_tok,
            coder_est_at_real=est_at_real,
            coder_real_at_msgs_len=at_len,
            dport=None,
            cached_coder_port=None,
            cached_coder_port_ctx=70000,
            est_tokens=18600,
            guard_tokens=17128,
            slot_ctx_floor_stop=False,
        )
        async for _ in _duo_loop_guards(lg_ctx, lg_ps):
            pass
        check(
            "view_image base64 does not spike guard_tokens into emergency-90",
            17000 <= lg_ps.guard_tokens < 25000,
            f"guard_tokens={lg_ps.guard_tokens}",
        )

        # ── Live Bug B & C: _duo_final_test static-only + no-suite + JS checks ──
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ws_empty:
            emitted_static: list[dict] = []

            async def _emit_static(ev: dict):
                emitted_static.append(ev)
                return ev

            ft_ctx = SimpleNamespace(
                duo_config=SimpleNamespace(test_feedback_final=True),
                workspace=ws_empty,
                chat_id="ft_chat",
                aborted=lambda: False,
                exec_ctrl=SimpleNamespace(aborted=False),
                emit=_emit_static,
            )
            cs_static = ChunkState(written_files=["index.html", "styles.css"])
            async for _ in _duo_final_test(
                ft_ctx, {"_ws_str": ws_empty}, cs_static, 1, _eff_run_ws=lambda a, b: a or b
            ):
                pass
            check("static-only final test skipped cleanly", len(emitted_static) == 0 and not cs_static.completion_notes)

            emitted_nosuite: list[dict] = []

            async def _emit_nosuite(ev: dict):
                emitted_nosuite.append(ev)
                return ev

            ft_ctx.emit = _emit_nosuite
            cs_code = ChunkState(written_files=["app.py"])
            async for _ in _duo_final_test(
                ft_ctx, {"_ws_str": ws_empty}, cs_code, 1, _eff_run_ws=lambda a, b: a or b
            ):
                pass
            check(
                "no-suite workspace does not emit failing test_result or completion_notes",
                not any(e.get("type") == "test_result" for e in emitted_nosuite)
                and not cs_code.completion_notes
                and any("No test suite configured" in str(e.get("content", "")) for e in emitted_nosuite),
                f"events={emitted_nosuite} notes={cs_code.completion_notes}",
            )

        js_src = (ROOT / "static" / "js" / "stream_handlers.js").read_text(encoding="utf-8")
        fc_idx = js_src.index("'file_change': function(d)")
        fs_idx = js_src.index("'files_summary': function(d)", fc_idx)
        fc_slice = js_src[fc_idx:fs_idx]
        check(
            "stream_handlers file_change no longer injects .tool-act or .fc-preview in chat",
            "tool-act" not in fc_slice and "fc-preview" not in fc_slice and "_cpAddOrUpdateFile" in fc_slice,
        )
        check(
            "stream_handlers test_result renders neutral No test suite configured state",
            "No test suite configured" in js_src,
        )

        # ── F1 (P0): Batch read_file x Masking releases files 2..N ──
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ws_f1:
            ws_p = Path(ws_f1)
            for name in ("a.txt", "b.txt", "c.txt"):
                (ws_p / name).write_text((f"line-{name}\n" * 120), encoding="utf-8")

            tok_r = _files_read_in_run.set(set())
            tok_s = _files_seen_in_run.set(set())
            tok_w = _files_written_in_run.set(set())
            _read_signatures.clear()
            try:
                lru = ToolContextLRU(default_ttl=2)
                msgs_f1: list[dict] = [
                    {"role": "system", "content": "sys"},
                    {"role": "user", "content": "task"},
                ]
                hooks_f1 = SimpleNamespace(
                    emit=lambda ev: asyncio.sleep(0),
                    is_aborted=lambda cid: False,
                    on_tool_result=lambda n, a, r: asyncio.sleep(0),
                    remember_insight=lambda *a, **k: asyncio.sleep(0),
                    evict_model=lambda m: asyncio.sleep(0),
                )
                trs_f1 = ToolRoundState(
                    tool_ctx_lru=lru,
                    duo_deadline_at=time.monotonic() + 60,
                    reads_seen={},
                    freshness_warned={},
                )
                tcs_f1 = [{
                    "id": "tc_batch_1",
                    "function": {
                        "name": "read_file",
                        "arguments": {"path": "a.txt", "paths": ["b.txt", "c.txt"]},
                    },
                }]
                msgs_f1.append({"role": "assistant", "content": "", "tool_calls": tcs_f1})
                await execute_tool_round(
                    tool_calls=tcs_f1,
                    dtool_msgs=msgs_f1,
                    round_state=DuoRoundState(),
                    hooks=hooks_f1,
                    trs=trs_f1,
                    tool_mode="duo_full",
                    duo_ws=False,
                    workspace_lock=str(ws_p),
                    exec_model="local:coder",
                    auto_test_before_complete=False,
                    exec_has_thinking=False,
                    tool_think_auto_mode="off",
                    run_id_global="f1_run",
                    chat_id="f1_chat",
                    subtask_index=0,
                )
                evicted_out: list[str] = []
                ev_n = _evict_stale_tool_outputs(
                    messages=msgs_f1,
                    lru=lru,
                    target_token_budget=10,
                    hard_floor_tokens=5,
                    protect_paths=[],
                    cache_horizon=0,
                    evicted_paths_out=evicted_out,
                )
                ev_join = " | ".join(evicted_out).replace("\\", "/").lower()
                check(
                    "F1: batch eviction reports all 3 files",
                    ev_n == 1 and "a.txt" in ev_join and "b.txt" in ev_join and "c.txt" in ev_join,
                    f"ev_n={ev_n} evicted_out={evicted_out}",
                )
                reread_b = await _run_inline_tool(
                    "read_file", {"path": "b.txt"}, workspace_lock=str(ws_p), tool_mode="duo_full"
                )
                reread_c = await _run_inline_tool(
                    "read_file", {"path": "c.txt"}, workspace_lock=str(ws_p), tool_mode="duo_full"
                )
                check(
                    "F1: re-reading file 2 and 3 after masking returns real content (not SKIP/UNCHANGED)",
                    "line-b.txt" in reread_b and "[SKIP:" not in reread_b and "UNCHANGED" not in reread_b
                    and "line-c.txt" in reread_c and "[SKIP:" not in reread_c and "UNCHANGED" not in reread_c,
                    f"b={reread_b[:120]} c={reread_c[:120]}",
                )

                # Direct-mode sliding compactor (Pass 1 stub + Pass 2 group drop F9a)
                batch_res = await _run_inline_tool(
                    "read_file",
                    {"path": "a.txt", "paths": ["b.txt", "c.txt"]},
                    workspace_lock=str(ws_p),
                    tool_mode="tool_agent",
                )
                compactor = make_tool_context_compactor(num_ctx=2048, keep_recent_tools=1)
                dm_msgs = [
                    {"role": "system", "content": "sys"},
                    {"role": "user", "content": "u"},
                    {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "function": {"name": "read_file", "arguments": '{"path":"a.txt","paths":["b.txt","c.txt"]}'}}]},
                    {"role": "tool", "tool_call_id": "1", "name": "read_file", "content": batch_res},
                    {"role": "assistant", "content": "", "tool_calls": [{"id": "2", "function": {"name": "list_dir", "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": "2", "name": "list_dir", "content": "ok"},
                ]
                await compactor(dm_msgs, -1)
                reread_dm_c = await _run_inline_tool(
                    "read_file", {"path": "c.txt"}, workspace_lock=str(ws_p), tool_mode="tool_agent"
                )
                check(
                    "F1/Direct: sliding compactor releases file 3 of batch read",
                    "line-c.txt" in reread_dm_c and "[SKIP:" not in reread_dm_c and "UNCHANGED" not in reread_dm_c,
                )

                # F9a: Pass-2 group drop releases short (<260 chars) read_file outputs
                (ws_p / "tiny.txt").write_text("tiny-body\n", encoding="utf-8")
                tiny_res = await _run_inline_tool(
                    "read_file", {"path": "tiny.txt"}, workspace_lock=str(ws_p), tool_mode="tool_agent"
                )
                gd_msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "u"}]
                gd_msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": "t0", "function": {"name": "read_file", "arguments": '{"path":"tiny.txt"}'}}]})
                gd_msgs.append({"role": "tool", "tool_call_id": "t0", "name": "read_file", "content": tiny_res})
                for gi in range(1, 20):
                    gd_msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"g{gi}", "function": {"name": "list_dir", "arguments": "{}"}}]})
                    gd_msgs.append({"role": "tool", "tool_call_id": f"g{gi}", "name": "list_dir", "content": "x" * 200})
                gd_compacted = await compactor(gd_msgs, -1)
                reread_tiny = await _run_inline_tool(
                    "read_file", {"path": "tiny.txt"}, workspace_lock=str(ws_p), tool_mode="tool_agent"
                )
                check(
                    "F9a: group-dropped short read_file releases read guard",
                    len(gd_compacted) < len(gd_msgs)
                    and "tiny-body" in reread_tiny
                    and "[SKIP:" not in reread_tiny
                    and "UNCHANGED" not in reread_tiny,
                    f"msgs={len(gd_msgs)}->{len(gd_compacted)} reread={reread_tiny[:100]}",
                )
            finally:
                _files_read_in_run.reset(tok_r)
                _files_seen_in_run.reset(tok_s)
                _files_written_in_run.reset(tok_w)

        # ── F2 & F6: get_signatures dir mode + find_files fit tool_result_cap & 5000 ceiling ──
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ws_f2:
            ws2 = Path(ws_f2)
            for idx in range(65):
                (ws2 / f"module_number_{idx:03d}_service_handler.py").write_text(
                    f"class Handler{idx}:\n    SECRET = ('a', 'b')\n    def run_{idx}(self, alpha: int, beta: str) -> bool:\n        return True\n",
                    encoding="utf-8",
                )
            prev_bgt = _budgets.active()
            b16 = _budgets.resolve(16384, prefill_tps=400.0)
            _budgets.set_active(b16)
            try:
                sig_out = await _inline_tool_get_signatures({"path": "."}, ws2, str(ws2))
                capped_sig = _cap_tool_result(sig_out, tool_name="get_signatures")
                check(
                    "F2a: directory get_signatures stays within executor cap (no middle omitted)",
                    len(sig_out) <= _cap_for_tool("get_signatures") and sig_out == capped_sig and "middle omitted" not in capped_sig,
                    f"len={len(sig_out)} cap={_cap_for_tool('get_signatures')}",
                )
                ff_out = await _inline_tool_find_files({"pattern": "*.py", "limit": 500}, ws2, str(ws2))
                capped_ff = _cap_tool_result(ff_out, tool_name="find_files")
                check(
                    "F2b: find_files(limit=500) stays within executor cap (no middle omitted)",
                    len(ff_out) <= _cap_for_tool("find_files") and ff_out == capped_ff and "middle omitted" not in capped_ff,
                    f"len={len(ff_out)} cap={_cap_for_tool('find_files')}",
                )
            finally:
                _budgets.set_active(prev_bgt)
            ff_ceil = await _inline_tool_find_files({"offset": 5000}, ws2, str(ws2))
            check(
                "F6: find_files(offset=5000) reports scan ceiling honestly",
                "scan ceiling" in ff_ceil and "no more matches" not in ff_ceil,
                ff_ceil,
            )
            dir_rep = get_directory_signatures_report(ws2, max_items=15)
            check(
                "Bonus: class-level variable in directory signatures strips RHS tuple",
                "('a', 'b')" not in dir_rep and "variable Handler000.SECRET" in dir_rep.replace("Handler0", "Handler000") or "('a', 'b')" not in dir_rep,
            )

        # ── F3: task_complete explicit more_work_remaining=false & checkpoint loop detection ──
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ws_f3:
            tc_done = await _run_inline_tool(
                {
                    "status": {"build_status": "in_progress", "completed": ["step 1"]},
                    "more_work_remaining": False,
                } if False else "task_complete",
                {
                    "status": {"build_status": "in_progress", "completed": ["step 1"]},
                    "more_work_remaining": False,
                },
                workspace_lock=ws_f3,
                tool_mode="duo_full",
            )
            check(
                "F3a: explicit more_work_remaining=false overrides in_progress build_status",
                tc_done.startswith("[task_complete] Build: in_progress") and "CHECKPOINT" not in tc_done,
                tc_done,
            )
            tc_implicit_cp = await _run_inline_tool(
                "task_complete",
                {"status": {"build_status": "in_progress", "completed": ["step 1"]}},
                workspace_lock=ws_f3,
                tool_mode="duo_full",
            )
            check(
                "F3a-default: omitted more_work_remaining on in_progress still checkpoints",
                tc_implicit_cp.startswith("[task_complete: CHECKPOINT"),
            )
            from tools.limits import LOOP_RECOVERIES_MAX
            trs_f3 = ToolRoundState(tool_ctx_lru=ToolContextLRU(), duo_deadline_at=time.monotonic() + 60)
            msgs_f3: list[dict] = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
            hooks_f3 = SimpleNamespace(
                emit=lambda ev: asyncio.sleep(0),
                is_aborted=lambda cid: False,
                on_tool_result=lambda n, a, r: asyncio.sleep(0),
                remember_insight=lambda *a, **k: asyncio.sleep(0),
                evict_model=lambda m: asyncio.sleep(0),
            )
            res_f3 = None
            # 3 calls per detected loop: two recovery hints, then the stop
            for r_i in range(3 * (LOOP_RECOVERIES_MAX + 1)):
                tcs_cp = [{
                    "id": f"cp_{r_i}",
                    "function": {
                        "name": "task_complete",
                        "arguments": {"status": {"build_status": "partial"}, "more_work_remaining": True},
                    },
                }]
                msgs_f3.append({"role": "assistant", "content": "", "tool_calls": tcs_cp})
                res_f3 = await execute_tool_round(
                    tool_calls=tcs_cp,
                    dtool_msgs=msgs_f3,
                    round_state=DuoRoundState(),
                    hooks=hooks_f3,
                    trs=trs_f3,
                    tool_mode="duo_full",
                    duo_ws=False,
                    workspace_lock=ws_f3,
                    exec_model="local:coder",
                    auto_test_before_complete=False,
                    exec_has_thinking=False,
                    tool_think_auto_mode="off",
                    run_id_global="f3_run",
                    chat_id="f3_chat",
                    subtask_index=0,
                )
            check(
                "F3b: endless identical task_complete checkpoints end as a loop",
                bool(res_f3 and res_f3.loop_detected),
            )

        # ── F4: Explore-Lease ignores nonexistent paths & caps extensions at 5 ──
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ws_f4:
            ws4 = Path(ws_f4)
            dl_init = time.monotonic() + 30.0
            trs_f4 = ToolRoundState(
                tool_ctx_lru=ToolContextLRU(),
                duo_deadline_at=dl_init,
                reads_seen={},
                freshness_warned={},
                explore_lease_count=[0],
            )
            msgs_f4: list[dict] = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
            hooks_f4 = SimpleNamespace(
                emit=lambda ev: asyncio.sleep(0),
                is_aborted=lambda cid: False,
                on_tool_result=lambda n, a, r: asyncio.sleep(0),
                remember_insight=lambda *a, **k: asyncio.sleep(0),
                evict_model=lambda m: asyncio.sleep(0),
            )
            fake_tcs = [{
                "id": "fake_batch",
                "function": {
                    "name": "read_file",
                    "arguments": {"path": "ghost_0.py", "paths": [f"ghost_{i}.py" for i in range(1, 20)]},
                },
            }]
            msgs_f4.append({"role": "assistant", "content": "", "tool_calls": fake_tcs})
            res_fake = await execute_tool_round(
                tool_calls=fake_tcs,
                dtool_msgs=msgs_f4,
                round_state=DuoRoundState(),
                hooks=hooks_f4,
                trs=trs_f4,
                tool_mode="duo_full",
                duo_ws=False,
                workspace_lock=str(ws4),
                exec_model="local:coder",
                auto_test_before_complete=False,
                exec_has_thinking=False,
                tool_think_auto_mode="off",
                run_id_global="f4_run",
                chat_id="f4_chat",
                subtask_index=0,
            )
            check(
                "F4a: 20 nonexistent batch paths record 0 reads_seen and 0 deadline lease",
                len(trs_f4.reads_seen) == 0 and not res_fake.deadline_extended_to and trs_f4.explore_lease_count[0] == 0,
            )
            for idx in range(70):
                (ws4 / f"real_{idx:02d}.py").write_text(f"X = {idx}\n", encoding="utf-8")
            for batch_i in range(7):
                slice_names = [f"real_{batch_i * 10 + j:02d}.py" for j in range(10)]
                trs_f4.duo_deadline_at = time.monotonic() + 10.0
                real_tcs = [{
                    "id": f"real_b_{batch_i}",
                    "function": {"name": "read_file", "arguments": {"path": slice_names[0], "paths": slice_names[1:]}},
                }]
                msgs_f4.append({"role": "assistant", "content": "", "tool_calls": real_tcs})
                res_real = await execute_tool_round(
                    tool_calls=real_tcs,
                    dtool_msgs=msgs_f4,
                    round_state=DuoRoundState(),
                    hooks=hooks_f4,
                    trs=trs_f4,
                    tool_mode="duo_full",
                    duo_ws=False,
                    workspace_lock=str(ws4),
                    exec_model="local:coder",
                    auto_test_before_complete=False,
                    exec_has_thinking=False,
                    tool_think_auto_mode="off",
                    run_id_global="f4_run",
                    chat_id="f4_chat",
                    subtask_index=0,
                )
            check(
                "F4b: explore lease caps at 5 extensions across 70 distinct files",
                trs_f4.explore_lease_count[0] == 5 and not res_real.deadline_extended_to,
                f"count={trs_f4.explore_lease_count[0]} last_ext={res_real.deadline_extended_to}",
            )

        # ── F5: Post-Compress-Inventory venv filter before cap, POSIX case, dotfiles ──
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ws_f5:
            ws5 = Path(ws_f5)
            (ws5 / ".venv" / "lib").mkdir(parents=True)
            for idx in range(25):
                (ws5 / ".venv" / "lib" / f"pkg_{idx:02d}.py").write_text("x = 1\n", encoding="utf-8")
            (ws5 / ".gitignore").write_text("*.pyc\n", encoding="utf-8")
            (ws5 / "src").mkdir()
            (ws5 / "src" / "main.py").write_text("print(1)\n", encoding="utf-8")
            walked = _walk_workspace_inventory(str(ws5), cap=10, extra_ignore_dirs=(".venv", "venv"))
            check(
                "F5a: extra_ignore_dirs prunes .venv before cap so project files survive",
                ".gitignore" in walked and "src/main.py" in walked and not any(".venv" in p for p in walked),
                f"walked={walked}",
            )
            fmt = _format_compress_inventory(
                [".gitignore", "src/main.py"],
                "/Users/Dev/MixedCaseRepo",
                ["/Users/Dev/MixedCaseRepo/.gitignore"],
            )
            check(
                "F5b: POSIX mixed-case workspace and dotfile .gitignore match as already read",
                "1/2 workspace files read" in fmt and "src/main.py" in fmt and "\n.gitignore" not in fmt.split("Next unread files:")[-1],
                fmt,
            )

        # ── F7 & F8: Batch deferred footer cap & paths=[""] single-file registration ──
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ws_f78:
            ws78 = Path(ws_f78)
            long_names: list[str] = []
            for idx in range(20):
                sub = ws78 / "deeply_nested_module_directory" / f"subpackage_{idx:02d}"
                sub.mkdir(parents=True, exist_ok=True)
                rel_n = f"deeply_nested_module_directory/subpackage_{idx:02d}/component_controller_{idx:02d}.py"
                (ws78 / rel_n).write_text("y = 1\n" * 500, encoding="utf-8")
                long_names.append(rel_n)

            prev_bgt2 = _budgets.active()
            b8 = _budgets.resolve(8192, prefill_tps=400.0)
            tok_r2 = _files_read_in_run.set(set())
            tok_s2 = _files_seen_in_run.set(set())
            tok_w2 = _files_written_in_run.set(set())
            try:
                _budgets.set_active(b8)
                try:
                    bout = await _run_inline_tool(
                        "read_file",
                        {"path": long_names[0], "paths": long_names[1:]},
                        workspace_lock=str(ws78),
                        tool_mode="duo_full",
                    )
                    capped_bout = _cap_tool_result(bout, tool_name="read_file")
                    check(
                        "F7: batch read with long deferred paths fits strictly inside read_char_cap",
                        len(bout) <= b8.read_char_cap and bout == capped_bout and bout.rstrip().endswith("]"),
                        f"len={len(bout)} cap={b8.read_char_cap} tail={bout[-120:]}",
                    )
                finally:
                    _budgets.set_active(prev_bgt2)

                (ws78 / "single_target.py").write_text("VALUE = 1\n", encoding="utf-8")
                r_f8 = await _run_inline_tool(
                    "read_file",
                    {"path": "single_target.py", "paths": [""]},
                    workspace_lock=str(ws78),
                    tool_mode="tool_agent",
                )
                e_f8 = await _run_inline_tool(
                    "edit_file",
                    {"path": "single_target.py", "old_text": "VALUE = 1", "new_text": "VALUE = 2"},
                    workspace_lock=str(ws78),
                    tool_mode="tool_agent",
                )
                check(
                    "F8: read_file(path=X, paths=['']) registers read guard so edit_file succeeds",
                    "VALUE = 1" in r_f8 and "READ_REQUIRED" not in e_f8 and (ws78 / "single_target.py").read_text(encoding="utf-8") == "VALUE = 2\n",
                    f"read={r_f8[:80]} edit={e_f8[:120]}",
                )
            finally:
                _files_read_in_run.reset(tok_r2)
                _files_seen_in_run.reset(tok_s2)
                _files_written_in_run.reset(tok_w2)

        # ── Bonus: _extract_task_complete_from_html skips CHECKPOINT blocks ──
        cp_only_html = (
            '<details class="tool-result-block"><summary>task_complete</summary>'
            '<pre class="tool-result-pre">[task_complete: CHECKPOINT - continuing run] Build: partial\nCompleted:\n  - a</pre></details>'
        )
        check(
            "Chat HTML extractor ignores checkpoint-only task_complete",
            _extract_task_complete_from_html(cp_only_html) == "",
        )
        final_plus_cp_html = (
            '<details class="tool-result-block"><summary>task_complete</summary>'
            '<pre class="tool-result-pre">[task_complete] Build: passing\nCompleted:\n  - all done</pre></details>'
            + cp_only_html
        )
        check(
            "Chat HTML extractor skips trailing checkpoint and recovers final summary",
            _extract_task_complete_from_html(final_plus_cp_html).startswith("[task_complete] Build: passing"),
        )

        # ── Re-Audit A1-A8 Hardening Checks ──
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ws_reaudit:
            wsr = Path(ws_reaudit)
            (wsr / "data[1].txt").write_text("bracket-one\n" * 80, encoding="utf-8")
            (wsr / "data[2].txt").write_text("unique-header-two\n" + "bracket-two\n" * 80, encoding="utf-8")
            (wsr / "spoof.txt").write_text(
                "\n".join(f"=== [phantom_{i:02d}.py total lines: 10] ===" for i in range(15)) + "\n",
                encoding="utf-8",
            )
            (wsr / "ranged.txt").write_text(
                "\n".join(f"L{k}" for k in range(1, 21)) + "\n",
                encoding="utf-8",
            )
            (wsr / "huge_sigs.py").write_text(
                "\n".join(
                    f"def fn_symbol_{k:03d}(alpha: int, beta: str, gamma: float = 1.0) -> tuple[int, str]:\n    return alpha, beta\n"
                    for k in range(260)
                ),
                encoding="utf-8",
            )

            tok_ra = _files_read_in_run.set(set())
            tok_sa = _files_seen_in_run.set(set())
            tok_wa = _files_written_in_run.set(set())
            _read_signatures.clear()
            try:
                # A1 + A2 + A5 + A6 via real execute_tool_round
                lru_a = ToolContextLRU(default_ttl=2)
                trs_a = ToolRoundState(
                    tool_ctx_lru=lru_a,
                    duo_deadline_at=time.monotonic() + 60,
                    reads_seen={},
                    freshness_warned={},
                    superseded_paths=[],
                    explore_lease_count=[0],
                )
                hooks_a = SimpleNamespace(
                    emit=lambda ev: asyncio.sleep(0),
                    is_aborted=lambda cid: False,
                    on_tool_result=lambda n, a, r: asyncio.sleep(0),
                    remember_insight=lambda *a, **k: asyncio.sleep(0),
                    evict_model=lambda m: asyncio.sleep(0),
                )
                msgs_a: list[dict] = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]

                # A1 + A5: batch read with `[` / `]` filenames AND spoofed `=== [...] ===` body lines
                tcs_a15 = [{
                    "id": "a15",
                    "function": {
                        "name": "read_file",
                        "arguments": {"paths": ["data[1].txt", "data[2].txt", "spoof.txt"]},
                    },
                }]
                msgs_a.append({"role": "assistant", "content": "", "tool_calls": tcs_a15})
                await execute_tool_round(
                    tool_calls=tcs_a15,
                    dtool_msgs=msgs_a,
                    round_state=DuoRoundState(),
                    hooks=hooks_a,
                    trs=trs_a,
                    tool_mode="duo_full",
                    duo_ws=False,
                    workspace_lock=str(wsr),
                    exec_model="local:coder",
                    auto_test_before_complete=False,
                    exec_has_thinking=False,
                    tool_think_auto_mode="off",
                    run_id_global="ra_run",
                    chat_id="ra_chat",
                    subtask_index=0,
                )
                check(
                    "A5+A6: spoofed === [...] === lines in file content do not inflate reads_seen or lease, and paths-only sets focus",
                    len(trs_a.reads_seen) == 3
                    and trs_a.explore_lease_count[0] == 0
                    and "data[1].txt" in trs_a.recent_focus_paths,
                    f"seen={trs_a.reads_seen} focus={trs_a.recent_focus_paths}",
                )

                # A2: relative edit_file on batch member 2 across cache_horizon marks ONLY data[2].txt superseded
                trs_a.cache_horizon = len(msgs_a)
                tcs_edit2 = [{
                    "id": "ed2",
                    "function": {
                        "name": "edit_file",
                        "arguments": {
                            "path": "data[2].txt",
                            "old_text": "unique-header-two\nbracket-two",
                            "new_text": "edited-header-two\nbracket-two",
                        },
                    },
                }]
                msgs_a.append({"role": "assistant", "content": "", "tool_calls": tcs_edit2})
                await execute_tool_round(
                    tool_calls=tcs_edit2,
                    dtool_msgs=msgs_a,
                    round_state=DuoRoundState(),
                    hooks=hooks_a,
                    trs=trs_a,
                    tool_mode="duo_full",
                    duo_ws=False,
                    workspace_lock=str(wsr),
                    exec_model="local:coder",
                    auto_test_before_complete=False,
                    exec_has_thinking=False,
                    tool_think_auto_mode="off",
                    run_id_global="ra_run",
                    chat_id="ra_chat",
                    subtask_index=0,
                )
                _tail_msg = str(msgs_a[-1].get("content") or "")
                check(
                    "A2: relative edit_file on batch member 2 marks only that file superseded",
                    "[CTX-HORIZON]" in _tail_msg
                    and "data[2].txt" in _tail_msg
                    and "data[1].txt" not in _tail_msg
                    and len(lru_a.alive_by_path("data[2].txt", kind="read_file")) == 0
                    and len(lru_a.alive_by_path("data[1].txt", kind="read_file")) == 1,
                    f"tail={_tail_msg[-180:]} alive1={len(lru_a.alive_by_path('data[1].txt', kind='read_file'))} alive2={len(lru_a.alive_by_path('data[2].txt', kind='read_file'))}",
                )

                # A1: masking the remaining batch read releases data[1].txt despite `[1]` brackets
                ev_a1: list[str] = []
                _evict_stale_tool_outputs(
                    messages=msgs_a,
                    lru=lru_a,
                    target_token_budget=10,
                    hard_floor_tokens=5,
                    protect_paths=[],
                    cache_horizon=0,
                    evicted_paths_out=ev_a1,
                )
                reread_br = await _run_inline_tool(
                    "read_file", {"path": "data[1].txt"}, workspace_lock=str(wsr), tool_mode="duo_full"
                )
                check(
                    "A1: bracketed filename data[1].txt is released after masking (no SKIP/UNCHANGED)",
                    "bracket-one" in reread_br and "[SKIP:" not in reread_br and "UNCHANGED" not in reread_br,
                    reread_br[:120],
                )

                # A4: start_line/end_line honored in batch read_file
                batch_rng = await _run_inline_tool(
                    "read_file",
                    {"paths": ["ranged.txt", "spoof.txt"], "start_line": 5, "end_line": 7},
                    workspace_lock=str(wsr),
                    tool_mode="duo_full",
                )
                check(
                    "A4: batch read_file honors start_line/end_line range slice",
                    "lines 5-7 / 20" in batch_rng and "L5\nL6\nL7" in batch_rng and "L1\n" not in batch_rng,
                    batch_rng[:180],
                )

                # A3: single-file get_signatures respects read_char_cap without middle omission
                prev_b_a3 = _budgets.active()
                b8_a3 = _budgets.resolve(8192, prefill_tps=400.0)
                _budgets.set_active(b8_a3)
                try:
                    sig_huge = await _inline_tool_get_signatures({"path": "huge_sigs.py"}, wsr, str(wsr))
                    capped_huge = _cap_tool_result(sig_huge, tool_name="get_signatures")
                    check(
                        "A3: single-file get_signatures budgets inside read_char_cap with honest symbol count",
                        len(sig_huge) <= _cap_for_tool("get_signatures")
                        and sig_huge == capped_huge
                        and "middle omitted" not in capped_huge
                        and "[signatures truncated at " in sig_huge,
                        f"len={len(sig_huge)} cap={_cap_for_tool('get_signatures')}",
                    )
                finally:
                    _budgets.set_active(prev_b_a3)

                # v1.6.8 Lever A: calibrated image_tokens override in estimate_ctx_tokens + _duo_loop_guards
                from utils.token import count_ctx_images, estimate_ctx_tokens
                img_msgs_cal = [
                    {"role": "system", "content": "s"},
                    {"role": "user", "content": "u"},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Inspect"},
                            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + ("B" * 200_000)}},
                        ],
                    },
                ]
                check(
                    "v1.6.8-A1: count_ctx_images and estimate_ctx_tokens honor calibrated image_tokens",
                    count_ctx_images(img_msgs_cal) == 1
                    and estimate_ctx_tokens(img_msgs_cal, image_tokens=280)
                    < estimate_ctx_tokens(img_msgs_cal, image_tokens=1024) - 700,
                    f"c={count_ctx_images(img_msgs_cal)} e280={estimate_ctx_tokens(img_msgs_cal, image_tokens=280):.1f}",
                )
                ps_cal = _DuoLoopGuardsState(
                    exec_mdl="local:bolt",
                    actual_ctx=24576,
                    dtool_ctx_requested=24576,
                    dtool_msgs=img_msgs_cal,
                    coder_real_prompt_tokens=[12000],
                    coder_est_at_real=[12000],
                    coder_real_at_msgs_len=[2],
                    coder_img_tok_est=[280],
                )
                async for _ in _duo_loop_guards(SimpleNamespace(settings={"duo_pin_static_map": False}, emit=lambda ev: asyncio.sleep(0)), ps_cal):
                    pass
                check(
                    "v1.6.8-A2: _duo_loop_guards uses calibrated coder_img_tok_est (280 instead of 1024)",
                    12250 <= ps_cal.guard_tokens <= 12350,
                    f"guard_tokens={ps_cal.guard_tokens}",
                )
            finally:
                _files_read_in_run.reset(tok_ra)
                _files_seen_in_run.reset(tok_sa)
                _files_written_in_run.reset(tok_wa)
    finally:
        if prev_lsp is None:
            _st.settings.pop("lsp_enabled", None)
        else:
            _st.settings["lsp_enabled"] = prev_lsp


asyncio.run(_run_all())
sys.exit(h.finish("glm54_v167_audit_fixes"))
