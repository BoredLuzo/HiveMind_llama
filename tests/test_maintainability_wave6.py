# -*- coding: utf-8 -*-
"""Regression suite for maintainability wave 6:
- Track 1: Generic backend/custom_engine.py helpers (allowed stems, orphan /props resolution)
- Track 2: Centralized path normalization/matching & read_file header extraction in utils/file.py
- Track 3: Standalone ImageTokenCalibrator in utils/token.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests._harness import Harness

h = Harness()
check = h.check


def _run_all() -> None:
    # ── Track 2: utils.file centralized path matching & read header extraction ──
    from utils.file import extract_read_header_paths, norm_rel_path, paths_match

    check(
        "norm_rel_path preserves dotfiles like .gitignore while stripping ./ and collapsing //",
        norm_rel_path(".gitignore") == ".gitignore"
        and norm_rel_path("./src//App.py") == "src/app.py"
        and norm_rel_path("././.env.example") == ".env.example",
        f"gi={norm_rel_path('.gitignore')} src={norm_rel_path('./src//App.py')}",
    )
    check(
        "paths_match matches relative vs absolute across slashes and case",
        paths_match(r"C:\Repo\src\data[1].txt", "src/data[1].txt")
        and paths_match("src/data[1].txt", r"C:\Repo\src\data[1].txt")
        and paths_match(r"C:\Repo\.gitignore", ".gitignore")
        and not paths_match("src/app.py", "src/other_app.py"),
    )
    sample_batch = (
        "=== [src/data[1].txt total lines: 42] ===\nbody1\n\n"
        "=== [src/slice.py lines 10-20 / 100] ===\nbody2\n"
    )
    extracted = extract_read_header_paths(sample_batch, batch_only=True)
    check(
        "extract_read_header_paths extracts bracketed paths and full-vs-partial flags",
        extracted == [("src/data[1].txt", True), ("src/slice.py", False)],
        f"got={extracted}",
    )

    # ── Track 1: backend.custom_engine generic helpers ──
    from backend.custom_engine import (
        allowed_engine_bin_stems,
        resolve_custom_model_from_props,
    )

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        root = Path(td)
        user_dir = root / "model_configs" / "user"
        user_dir.mkdir(parents=True)
        (user_dir / "sample_custom.json").write_text(
            json.dumps({
                "model": "demo-model:custom",
                "server_bin": str(root / "bin" / "my_custom_srv.exe"),
                "capabilities": {"vision": True},
            }),
            encoding="utf-8",
        )
        (user_dir / "unsafe_custom.json").write_text(
            json.dumps({
                "model": "unsafe:custom",
                "server_bin": r"C:\Windows\System32\cmd.exe",
            }),
            encoding="utf-8",
        )
        (user_dir / "short_custom.json").write_text(
            json.dumps({
                "model": "short:custom",
                "server_bin": r"C:\bin\in.exe",
            }),
            encoding="utf-8",
        )
        stems = allowed_engine_bin_stems(root)
        check(
            "allowed_engine_bin_stems includes user server_bin stem and rejects system/short stems",
            "llama-server" in stems
            and "my_custom_srv" in stems
            and "cmd" not in stems
            and "in" not in stems,
            f"stems={stems}",
        )

        (root / "models.json").write_text(
            json.dumps({
                "demo-model:custom": {"path": str(root / "models" / "Demo-Q4.gguf")},
                "demo-model:q4": {"path": str(root / "models" / "Demo-Q4.gguf")},
            }),
            encoding="utf-8",
        )
        resolved = resolve_custom_model_from_props(
            {"engine": "custom-hip", "modalities": {"vision": True}},
            str(root / "models" / "Demo-Q4.gguf"),
            root_dir=root,
        )
        check(
            "resolve_custom_model_from_props maps non-llama engine to :custom entry",
            resolved == "demo-model:custom",
            f"resolved={resolved}",
        )
        ignored = resolve_custom_model_from_props(
            {"engine": "llama.cpp"},
            str(root / "models" / "Demo-Q4.gguf"),
            root_dir=root,
        )
        check(
            "resolve_custom_model_from_props ignores standard llama.cpp props",
            ignored is None,
            f"ignored={ignored}",
        )

    # ── Track 3: ImageTokenCalibrator ──
    from utils.token import ImageTokenCalibrator

    cal = ImageTokenCalibrator(initial=1024)
    msgs_base = [{"role": "system", "content": "x" * 3000}]  # 1000 est text tokens
    # Round 1: text only (1000 real tokens)
    r1 = cal.observe(
        new_real_prompt=1000,
        prev_real_prompt=0,
        prev_est_at_real=0,
        prev_msgs_len=0,
        messages=msgs_base,
    )
    check("ImageTokenCalibrator stays at 1024 before any images", r1 == 1024, f"r1={r1}")

    # Round 2: add 1 image (real cost = 280 tokens) + 30 chars (10 est tokens)
    msgs_img1 = msgs_base + [{
        "role": "user",
        "content": [
            {"type": "text", "text": "a" * 30},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + ("X" * 100_000)}},
        ],
    }]
    r2 = cal.observe(
        new_real_prompt=1290,
        prev_real_prompt=1000,
        prev_est_at_real=1000,
        prev_msgs_len=len(msgs_base),
        messages=msgs_img1,
    )
    check("ImageTokenCalibrator snaps to observed 280 tok/img on first image", r2 == 280, f"r2={r2}")

    # Round 3: masking shrunk text by 200 tokens while adding image #2 (real 320 tokens)
    msgs_img2 = [
        {"role": "system", "content": "x" * 2400},  # -200 text tokens (masked)
        msgs_img1[1],
        {
            "role": "user",
            "content": [
                {"type": "text", "text": ""},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + ("Y" * 100_000)}},
            ],
        },
    ]
    r3 = cal.observe(
        new_real_prompt=1290 - 200 + 320,
        prev_real_prompt=1290,
        prev_est_at_real=1290,
        prev_msgs_len=len(msgs_img1),
        messages=msgs_img2,
    )
    check(
        "ImageTokenCalibrator handles signed text delta during masking and smooths to 300",
        r3 == 300,
        f"r3={r3}",
    )

    # ── Wave 7: unified read-eviction, pre_explore fail-count reset, load() wrapper, auto-test serial ──
    import asyncio
    from types import SimpleNamespace
    from unittest import mock
    from context.compression import release_evicted_reads
    from core.duo_compress_cycle import _evict_condensed_from_read_guard
    from tools.runner import _files_read_in_run, _read_signatures

    tok_w7 = _files_read_in_run.set({"c:/repo/src/alpha.py"})
    _read_signatures["c:/repo/src/alpha.py"] = ("sig", 123.0)
    try:
        _evict_condensed_from_read_guard(["src/alpha.py"], "C:/repo")
        check(
            "Wave 7: _evict_condensed_from_read_guard clears BOTH _files_read_in_run and _read_signatures",
            "c:/repo/src/alpha.py" not in _files_read_in_run.get()
            and "c:/repo/src/alpha.py" not in _read_signatures,
            f"read={_files_read_in_run.get()} sigs={list(_read_signatures)}",
        )
        _files_read_in_run.get().add("c:/repo/src/beta.py")
        _read_signatures["c:/repo/src/beta.py"] = ("sig", 456.0)
        release_evicted_reads(["src/beta.py"], exclude_path="src/beta.py")
        check(
            "Wave 7: release_evicted_reads honors exclude_path for _read_signatures",
            "c:/repo/src/beta.py" in _read_signatures,
        )
        _read_signatures.pop("c:/repo/src/beta.py", None)
    finally:
        _files_read_in_run.reset(tok_w7)

    from hive_functions.pre_explore import contracts as _pe_contracts
    _pe_contracts.reset_contract_fail_count()
    c1 = _pe_contracts.record_contract_fail()
    c2 = _pe_contracts.record_contract_fail()
    _pe_contracts.reset_contract_fail_count()
    c3 = _pe_contracts.record_contract_fail()
    check(
        "Wave 7: pre_explore contract_fail_count resets cleanly across modules",
        (c1, c2, c3) == (1, 2, 1),
        f"counts={(c1, c2, c3)}",
    )

    # Verify manager_load.load() delegates directly to ensure_loaded()
    from backend.manager_load import LlamaLoadMixin
    from backend.llama_slots import ModelSlot

    class _FakeMgr(LlamaLoadMixin):
        def __init__(self):
            self._lock = asyncio.Lock()
            s0 = ModelSlot(0)
            s0.port = 8199
            s0.model = "demo:1b"
            self._slots = [s0]
            self.calls = []

        async def ensure_loaded(self, model, **kw):
            self.calls.append((model, kw))
            return 8199

    fm = _FakeMgr()
    loaded_slot = asyncio.run(fm.load("demo:1b", keep_alive_seconds=120.0, num_ctx=16384, pin=True))
    check(
        "Wave 7: manager.load() delegates to ensure_loaded() and returns matching slot",
        loaded_slot.port == 8199
        and len(fm.calls) == 1
        and fm.calls[0][1]["keep_alive_seconds"] == 120.0
        and fm.calls[0][1]["pin"] is True,
        f"calls={fm.calls}",
    )

    # Verify auto_test_before_complete green pass bumps verify_last_ok_serial (prevents Gate 2 double-run)
    from core.tool_executor import execute_tool_round, ToolRoundState
    from core.agentic_duo_state import DuoRoundState
    from hive_functions.memory import ToolContextLRU

    trs_tc = ToolRoundState(
        tool_ctx_lru=ToolContextLRU(default_ttl=3),
        verify_mutation_serial=2,
        verify_last_ok_serial=0,
        run_written_files={"app.py"},
    )
    hooks_tc = SimpleNamespace(
        emit=lambda ev: asyncio.sleep(0),
        is_aborted=lambda cid: False,
        on_tool_result=lambda n, a, r: asyncio.sleep(0),
        remember_insight=lambda *a, **k: asyncio.sleep(0),
        evict_model=lambda m: asyncio.sleep(0),
    )
    tc_calls = [{"id": "tc1", "function": {"name": "task_complete", "arguments": '{"summary":"done"}'}}]
    tc_msgs = [
        {"role": "system", "content": "s"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "w1", "function": {"name": "write_file", "arguments": '{"path":"app.py"}'}}]},
        {"role": "tool", "name": "write_file", "tool_call_id": "w1", "content": "[Written: app.py]"},
        {"role": "assistant", "content": "", "tool_calls": tc_calls},
    ]

    async def _fake_inline(name, args, **kw):
        if name == "task_complete":
            return "[task_complete] Build: passing"
        if name == "run_tests":
            return "[TEST-RESULT] ✅ 5 passed"
        return "ok"

    with mock.patch("core.tool_executor._run_inline_tool", side_effect=_fake_inline):
        res_tc = asyncio.run(execute_tool_round(
            tool_calls=tc_calls, dtool_msgs=tc_msgs, round_state=DuoRoundState(),
            hooks=hooks_tc, trs=trs_tc, tool_mode="duo_full", duo_ws=False,
            workspace_lock=str(ROOT), exec_model="local:coder",
            auto_test_before_complete=True, exec_has_thinking=False,
            tool_think_auto_mode="off", run_id_global="w7", chat_id="w7", subtask_index=0,
        ))
    check(
        "Wave 7: auto_test_before_complete green pass bumps verify_last_ok_serial to prevent double test run",
        res_tc.task_complete_called is True
        and res_tc.verify_last_ok_serial == res_tc.verify_mutation_serial == 2,
        f"called={res_tc.task_complete_called} ok={res_tc.verify_last_ok_serial} mut={res_tc.verify_mutation_serial}",
    )

    # ── Wave 8: MCP dead router pruned & transport forwarding fixed ──────
    from infra import mcp_server as MCP
    check(
        "Wave 8: dead Ollama NL-router & unreachable local handlers removed from mcp_server",
        not any(hasattr(MCP, sym) for sym in (
            "_REGEX_ROUTES", "_regex_route", "_router_model_classify",
            "_find_router_model", "route", "tool_shell", "tool_list_dir",
            "tool_write_file_append", "tool_run_bash", "tool_git_status",
        )),
    )

    seen_transports: list[str] = []

    async def _capture_dispatch(tool_name, args, local_handler=None, transport="stdio"):
        seen_transports.append(f"{tool_name}:{transport}")
        return "ok"

    with mock.patch.object(MCP, "_dispatch_tool", side_effect=_capture_dispatch):
        with mock.patch.object(MCP, "_tool_allowed", return_value=(True, "")):
            resp = asyncio.run(MCP.handle_request(
                {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                 "params": {"name": "read_file", "arguments": {"path": "x.py"}}},
                transport="http",
            ))
    check(
        "Wave 8: handle_request forwards transport='http' through TOOL_FNS into _dispatch_tool",
        resp is not None and seen_transports == ["read_file:http"],
        f"seen={seen_transports}",
    )

    # ── Wave 8: Router -> server circular imports removed ────────────────
    gw_src = (ROOT / "routers" / "gateway.py").read_text(encoding="utf-8")
    oac_src = (ROOT / "routers" / "openai_compat.py").read_text(encoding="utf-8")
    check(
        "Wave 8: routers/gateway.py and routers/openai_compat.py have no 'import server' cycles",
        "import server" not in gw_src and "import server" not in oac_src,
    )

    # ── Wave 8: HiveClient HTTP errors surface as HiveUnreachable ────────
    import httpx
    from hivemind_gateway.hive_client import HiveClient, HiveUnreachable

    async def _run_hc_checks():
        client = HiveClient("http://127.0.0.1:1")
        try:
            async def _fake_get(path, params=None):
                return httpx.Response(503, text="down", request=httpx.Request("GET", f"http://127.0.0.1:1{path}"))

            async def _fake_post(path, body):
                code = 409 if "clear" in path else 500
                return httpx.Response(code, text="err", request=httpx.Request("POST", f"http://127.0.0.1:1{path}"))

            client._get = _fake_get  # type: ignore[method-assign]
            client._post_json = _fake_post  # type: ignore[method-assign]
            results = {}
            for label, coro in (
                ("get_chats", client.get_chats()),
                ("create_chat", client.create_chat("t")),
                ("placeholder_status", client.placeholder_status()),
                ("clear_placeholder", client.clear_placeholder()),
                ("purge_models", client.purge_models()),
            ):
                try:
                    await coro
                    results[label] = None
                except HiveUnreachable as exc:
                    results[label] = exc.status_code
            return results
        finally:
            await client.close()

    hc_res = asyncio.run(_run_hc_checks())
    check(
        "Wave 8: HiveClient converts 4xx/5xx into HiveUnreachable with status_code",
        hc_res == {
            "get_chats": 503,
            "create_chat": 500,
            "placeholder_status": 503,
            "clear_placeholder": 409,
            "purge_models": 500,
        },
        f"hc_res={hc_res}",
    )

    # ── Wave 8: persist_settings_update leaves RAM untouched on save failure
    import core.state as CS
    orig_k = CS.settings.get("_w8_test_key", "__MISSING__")
    try:
        CS.settings["_w8_test_key"] = "before"

        def _failing_save(_d):
            raise OSError("disk full")

        raised = False
        try:
            asyncio.run(CS.persist_settings_update(
                lambda s: s.__setitem__("_w8_test_key", "after"),
                save_fn=_failing_save,
            ))
        except OSError:
            raised = True
        check(
            "Wave 8: persist_settings_update does not mutate RAM settings when disk save fails",
            raised and CS.settings.get("_w8_test_key") == "before",
            f"raised={raised} val={CS.settings.get('_w8_test_key')}",
        )
    finally:
        if orig_k == "__MISSING__":
            CS.settings.pop("_w8_test_key", None)
        else:
            CS.settings["_w8_test_key"] = orig_k

    # ── Wave 9: tools/runner lifecycle helpers + MCP budget init ─────────
    import tools.runner as TR
    outer_r = {"outer.py"}
    tok_r = TR._files_read_in_run.set(outer_r)
    try:
        try:
            with TR.isolated_file_state():
                TR._files_read_in_run.get().add("inner.py")
                check(
                    "Wave 9: isolated_file_state isolates nested file sets",
                    TR._files_read_in_run.get() == {"inner.py"} and outer_r == {"outer.py"},
                )
                raise ValueError("boom")
        except ValueError:
            pass
        check(
            "Wave 9: isolated_file_state restores outer ContextVars even on exception",
            TR._files_read_in_run.get() is outer_r and outer_r == {"outer.py"},
        )
    finally:
        TR._files_read_in_run.reset(tok_r)

    TR.init_run_budgets(run_id="w9-run", pause_timeout_s=123)
    check(
        "Wave 9: init_run_budgets seeds run_id, pause_timeout_s, and all 4 budgets including _mcp_call_count",
        TR._current_run_id.get() == "w9-run"
        and TR._pause_timeout_s.get() == 123
        and TR._web_search_count.get() == [0]
        and TR._web_fetch_count.get() == [0]
        and TR._install_count.get() == [0]
        and TR._mcp_call_count.get() == [0],
    )

    # ── Wave 9: AgenticToolLoop decomposed helpers ───────────────────────
    from core.agentic_tool_loop import AgenticToolLoop
    from core.agentic_duo_state import DuoRoundState
    from core.tool_loop import ToolLoopConfig
    rs = DuoRoundState(think_runtime=True, parse_errors=2)
    atl = AgenticToolLoop(ToolLoopConfig(model="demo:1b"), None, round_state=rs)  # type: ignore[arg-type]
    msgs = [{"role": "system", "content": "sys"}]
    out_p = atl._disable_thinking_for_retry({"messages": msgs, "enable_thinking": True}, msgs, reset_parse_errors=True)
    check(
        "Wave 9: AgenticToolLoop._disable_thinking_for_retry disables thinking, resets parse_errors, sets force_grammar",
        rs.think_runtime is False
        and rs.parse_errors == 0
        and rs.inject_no_think is True
        and rs.force_grammar is True
        and any("[THINKING OFF]" in str(m.get("content", "")) for m in out_p["messages"]),
    )

    # ── Wave 9/12: runtime_flags absorbs runtime_sync and uses _broadcast_attr(load_missing=...) ──
    from backend import runtime_flags as RFLAGS
    rf_src = (ROOT / "backend" / "runtime_flags.py").read_text(encoding="utf-8")
    check(
        "Wave 9/12: runtime_flags uses _broadcast_attr(..., load_missing=...) and runtime_sync is merged",
        "_broadcast_attr" in rf_src
        and "load_missing=load_missing" in rf_src
        and not (ROOT / "backend" / "runtime_sync.py").exists(),
    )
    n_upd = RFLAGS._broadcast_attr("NONEXISTENT_ATTR_W9_XYZ", 1, load_missing=False)
    check("Wave 9: _broadcast_attr(load_missing=False) updates 0 modules for unknown attr", n_upd == 0)

    # ── Wave 10: lossless KV-cache stability, no-bloat guard, honest telemetry ─
    from core.repomap_pin import build_repo_map_delta_block
    import core.duo_compress_cycle as DCC
    import core.telemetry as TEL
    from deploy import analyze_cache_telemetry as ACT

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td10:
        ws10 = Path(td10)
        (ws10 / "mod_w10.py").write_text("def w10_api():\n    return 1\n", encoding="utf-8")
        delta_blk = build_repo_map_delta_block(["mod_w10.py"], workspace=ws10)
        check(
            "Wave 10: build_repo_map_delta_block formats symbol-enriched delta without touching messages[0]",
            "[REPO-MAP-DELTA" in delta_blk and "mod_w10.py [w10_api]" in delta_blk,
            delta_blk,
        )

        # Verify _duo_compress_cycle keeps dtool_msgs[0] byte-identical and injects delta into dtool_msgs[1]
        sys_pinned = "SYS PROMPT\n\n[REPO-MAP PINNED]\n## Static Repo-Map\n- old.py"
        msgs_d = [
            {"role": "system", "content": sys_pinned},
            {"role": "user", "content": "TASK: update"},
            *[{"role": "assistant" if i % 2 == 0 else "tool",
               "content": ("x" * 1600) if i % 2 else f"step {i}",
               **({"name": "read_file", "tool_call_id": f"c{i}"} if i % 2 else {})}
              for i in range(14)],
        ]
        ctx10 = SimpleNamespace(
            emit=lambda ev: asyncio.sleep(0, result=ev),
            user_input="update",
            settings={"duo_pin_static_map": True, "duo_compress_tail_tool_max_chars": 4000},
            duo_config=SimpleNamespace(until_finished=False),
            exec_ctrl=SimpleNamespace(sync_tool_rounds=lambda n: None),
        )

        async def _drain_gen(g):
            out = []
            async for item in g:
                out.append(item)
            return out

        ps10 = DCC._DuoCompressCycleState(
            _call_sigs=[], _coder_est_at_real=[6000], _coder_real_prompt_tokens=[6000],
            _comp_llm_cfg="", _comp_llm_timeout_s=30, _compress_local_only=True,
            _compress_threshold=3000, _di=0, _done_tasks=[], _dport=8081, _dtc=None,
            _dtool_ctx=8192, _dtool_sys_eff=sys_pinned, _explore_ctx="", _goal_pin_msg=None,
            _guard_decision=SimpleNamespace(reason="threshold"), _guard_tokens=6000.0,
            _last_test_status="", _lifetime_tool_rounds=4, _max_tool_rounds=25, _n_items=1,
            _partial_compression=False, _plan_result=None, _plan_tracker=None,
            _read_counts={}, _seen_explore_paths=set(), _subtasks=[],
            _tool_ctx_lru=SimpleNamespace(reset=lambda: None),
            _written_files=["mod_w10.py"], _ws_str=str(ws10), _MAX_COMPRESSIONS=5,
            _compress_fail_streak=0, _ctx_compressions=0, _ctx_critical_warned=False,
            _ctx_full_skips=0, _ctx_pressure_warned=False, _dtool_msgs=list(msgs_d),
            _est_tokens=6000, _explore_only_rounds=0, _force_compress_next=False,
            _llm_compress_fails=0, _loop_detected=False, _no_write_nudged=False,
            _no_write_rounds=0, _partial_escalated=False, _rule_compress_fails=0,
            _rule_compress_used=False, _total_tool_rounds=4, carry={"exec_mdl": "demo:1b"},
        )
        asyncio.run(_drain_gen(DCC._duo_compress_cycle(ctx10, ps10)))
        check(
            "Wave 10: compression keeps dtool_msgs[0] byte-identical and attaches [REPO-MAP-DELTA] to dtool_msgs[1]",
            ps10._dtool_msgs[0]["content"] == sys_pinned
            and "[REPO-MAP-DELTA" in str(ps10._dtool_msgs[1].get("content", ""))
            and "mod_w10.py [w10_api]" in str(ps10._dtool_msgs[1].get("content", "")),
            f"m0_same={ps10._dtool_msgs[0]['content'] == sys_pinned}",
        )

        # Verify no-bloat guard discards non-shrinking non-forced compression and keeps original messages + counters
        orig_bloat = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "a" * 900}]
        ps_nb = DCC._DuoCompressCycleState(
            _call_sigs=["s1"], _coder_est_at_real=[300], _coder_real_prompt_tokens=[300],
            _comp_llm_cfg="", _comp_llm_timeout_s=30, _compress_local_only=True,
            _compress_threshold=250, _di=0, _done_tasks=[], _dport=8081, _dtc=None,
            _dtool_ctx=4096, _dtool_sys_eff="SYS", _explore_ctx="", _goal_pin_msg=None,
            _guard_decision=SimpleNamespace(reason="threshold"), _guard_tokens=300.0,
            _last_test_status="", _lifetime_tool_rounds=3, _max_tool_rounds=25, _n_items=1,
            _partial_compression=False, _plan_result=None, _plan_tracker=None,
            _read_counts={}, _seen_explore_paths=set(), _subtasks=[],
            _tool_ctx_lru=SimpleNamespace(reset=lambda: None),
            _written_files=[], _ws_str="", _MAX_COMPRESSIONS=5,
            _compress_fail_streak=0, _ctx_compressions=1, _ctx_critical_warned=False,
            _ctx_full_skips=0, _ctx_pressure_warned=False, _dtool_msgs=list(orig_bloat),
            _est_tokens=300, _explore_only_rounds=0, _force_compress_next=False,
            _llm_compress_fails=0, _loop_detected=False, _no_write_nudged=False,
            _no_write_rounds=0, _partial_escalated=False, _rule_compress_fails=0,
            _rule_compress_used=False, _total_tool_rounds=3, carry={"exec_mdl": "demo:1b"},
        )

        async def _bloating_compress(**kwargs):
            return (
                [{"role": "system", "content": "SYS"}, {"role": "user", "content": "b" * 1500}],
                ["x.py"],
                {},
            )

        with mock.patch.object(DCC, "_compress_tool_context", side_effect=_bloating_compress), \
             mock.patch("context.compression._validate_compression_summary", return_value=True):
            ev_nb = asyncio.run(_drain_gen(DCC._duo_compress_cycle(ctx10, ps_nb)))
        check(
            "Wave 10: no-bloat guard discards non-shrinking rewrite and preserves original messages & counters",
            ps_nb._dtool_msgs == orig_bloat
            and ps_nb._ctx_compressions == 1
            and ps_nb._total_tool_rounds == 3
            and ps_nb._coder_real_prompt_tokens[0] == 300
            and any("no net reduction" in str(e.get("content", "")) for e in ev_nb),
        )

        # Verify telemetry.message_hashes catches tool_calls mutation (previously blind)
        saved_last = TEL._last_hashes
        try:
            TEL._last_hashes = None
            m_a = [
                {"role": "system", "content": "sys"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "function": {"name": "read_file", "arguments": '{"path":"a.py"}'}}]},
                {"role": "tool", "name": "read_file", "tool_call_id": "1", "content": "ok"},
            ]
            m_b = [
                {"role": "system", "content": "sys"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "function": {"name": "read_file", "arguments": '{"path":"b.py"}'}}]},
                {"role": "tool", "name": "read_file", "tool_call_id": "1", "content": "ok"},
            ]
            TEL.message_hashes(m_a)
            _, fdi_tc = TEL.message_hashes(m_b)
            check("Wave 10: telemetry.message_hashes detects tool_calls mutation at idx 1", fdi_tc == 1, f"fdi={fdi_tc}")
        finally:
            TEL._last_hashes = saved_last

        # Verify cache telemetry analyzer CLI classifies buckets accurately
        jl = ws10 / "20261129-demo.jsonl"
        jl.write_text("\n".join(json.dumps(row) for row in [
            {"ts": "2026-11-29 01:00:00", "phase": "coder", "model": "demo", "port": 8101,
             "prompt_tokens": 5000, "cached_tokens": 0, "prompt_n": 5000, "prompt_ms": 1000,
             "n_messages": 3, "first_diff_idx": -1, "compression_id": 0, "tools_schema_chars": 1000},
            {"ts": "2026-11-29 01:00:05", "phase": "coder", "model": "demo", "port": 8101,
             "prompt_tokens": 6000, "cached_tokens": 5000, "prompt_n": 1000, "prompt_ms": 200,
             "n_messages": 5, "first_diff_idx": 3, "compression_id": 0, "tools_schema_chars": 1000},
            {"ts": "2026-11-29 01:00:10", "phase": "coder", "model": "demo", "port": 8101,
             "prompt_tokens": 7000, "cached_tokens": 0, "prompt_n": 7000, "prompt_ms": 1500,
             "n_messages": 7, "first_diff_idx": 5, "compression_id": 0, "tools_schema_chars": 1000},
        ]) + "\n", encoding="utf-8")
        rep = ACT.analyze_files([jl])
        check(
            "Wave 10: analyze_cache_telemetry classifies healthy reuse and tail_append_cached_0 drops",
            rep["new_runs"]["count"] == 1
            and rep["buckets"]["healthy_cache_reuse"]["rounds"] == 1
            and rep["buckets"]["tail_append_cached_0"]["rounds"] == 1
            and len(rep["engine_drops"]) == 1,
            str(rep["buckets"]),
        )

    # ── Unload defaults, clear_pin/unpin_all idle-timeout restoration & stop_llama ──
    from backend.llama_manager_utils import resolve_default_idle_timeout
    from backend.manager_evict import LlamaEvictMixin
    from backend.manager_health import _idle_evictable
    from settings import DEFAULT_SETTINGS as _DEF_S

    check(
        "Unload defaults: duo_coder_after_run=evict, pin_direct_after_response=False, default_keep_alive=10m",
        _DEF_S.get("duo_coder_after_run") == "evict"
        and _DEF_S.get("pin_direct_after_response") is False
        and _DEF_S.get("default_keep_alive") == "10m",
    )

    class _FakeUnpinMgr(LlamaEvictMixin):
        def __init__(self, slots):
            self._slots = slots

    orig_dka = CS.settings.get("default_keep_alive", "__MISSING__")
    try:
        CS.settings["default_keep_alive"] = "5m"
        check("resolve_default_idle_timeout reads live default_keep_alive=5m -> 300.0",
              resolve_default_idle_timeout() == 300.0)
        slot_p = SimpleNamespace(
            model="demo:1b", pinned=True, pinned_at=1.0, _idle_timeout=None,
            is_running=True, _loading=False, in_flight=0, last_used=10.0,
            touch=lambda: None,
        )
        mgr_p = _FakeUnpinMgr([slot_p])
        mgr_p.clear_pin("demo:1b")
        check(
            "clear_pin restores _idle_timeout from settings so previously pinned slot becomes idle-evictable",
            slot_p.pinned is False
            and slot_p._idle_timeout == 300.0
            and _idle_evictable(slot_p, 315.0) is True,
            f"to={slot_p._idle_timeout}",
        )

        slot_u = SimpleNamespace(
            model="demo:2b", pinned=True, pinned_at=1.0, _idle_timeout=None,
            is_running=True, _loading=False, in_flight=0, last_used=10.0,
            touch=lambda: None,
        )
        mgr_u = _FakeUnpinMgr([slot_u])
        mgr_u.unpin_all()
        check(
            "unpin_all restores _idle_timeout so stale pinned slots can idle-evict",
            slot_u.pinned is False and slot_u._idle_timeout == 300.0,
        )

        CS.settings["default_keep_alive"] = "-1"
        check("resolve_default_idle_timeout honors explicit default_keep_alive=-1 -> None",
              resolve_default_idle_timeout() is None)
    finally:
        if orig_dka == "__MISSING__":
            CS.settings.pop("default_keep_alive", None)
        else:
            CS.settings["default_keep_alive"] = orig_dka

    vram_r_src = (ROOT / "routers" / "vram.py").read_text(encoding="utf-8")
    vram_js_src = (ROOT / "static" / "js" / "panels_vram_models.js").read_text(encoding="utf-8")
    stop_bat_src = (ROOT / "stop_llama.bat").read_text(encoding="utf-8")
    check(
        "/vram/load defaults keep_alive from settings (not permanent -1) and UI Force Kill calls ?all=true",
        'data.get("keep_alive", "-1")' not in vram_r_src
        and "/vram/kill_all?all=true" in vram_js_src,
    )
    check(
        "stop_llama.bat sweeps all llama.cpp servers (image kill + Win32_Process sweep + verification)",
        "llama-server.exe" in stop_bat_src
        and "llama[-_]server" in stop_bat_src
        and "Win32_Process" in stop_bat_src
        and "LLAMA_LEFT" in stop_bat_src,
    )

    # ── Files-summary tracking accuracy, accumulation & UI card ───────────
    from core.tool_exec_helpers import (
        _track_file_changes,
        build_files_summary_payload,
    )
    from tools.workspace import WorkspaceTransaction

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tdfs:
        ws_fs = Path(tdfs)
        (ws_fs / "src").mkdir()
        f_exist = ws_fs / "src" / "app.py"
        f_exist.write_text("a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n", encoding="utf-8")
        f_revert = ws_fs / "src" / "tmp.py"
        f_revert.write_text("keep = True\n", encoding="utf-8")

        tx = WorkspaceTransaction()
        tx.begin()
        fc_map: dict = {}
        fc_ev: list[dict] = []
        fc_res = SimpleNamespace(last_run_bash_failure=None, changed_since_failure=set())

        class _HookSink:
            async def emit(self, ev):
                fc_ev.append(ev)

        hooks_fs = _HookSink()

        # 1) edit_file replacing 4 lines with 2 different lines: real +2/-4 (not 0/-2!)
        tx.capture_before(f_exist)
        f_exist.write_text("a = 1\nx = 20\ny = 30\n", encoding="utf-8")
        asyncio.run(_track_file_changes(
            "edit_file",
            {
                "path": "./src\\app.py",
                "old_text": "b = 2\nc = 3\nd = 4\ne = 5",
                "new_text": "x = 20\ny = 30",
            },
            "[edit_file: 'src/app.py' replaced (-2 lines)]",
            fc_res, fc_map, [], hooks_fs, False, str(ws_fs),
        ))
        check(
            "edit_file tracks real +added/-removed from old_text/new_text instead of net -2",
            "src/app.py" in fc_map
            and fc_map["src/app.py"]["lines_added"] == 2
            and fc_map["src/app.py"]["lines_removed"] == 4,
            f"fc_map={fc_map}",
        )

        # 2) Second edit to same normalized path accumulates instead of overwriting
        tx.capture_before(f_exist)
        f_exist.write_text("a = 1\nx = 20\ny = 30\nz = 40\n", encoding="utf-8")
        asyncio.run(_track_file_changes(
            "edit_file",
            {"path": "src/app.py", "old_text": "y = 30", "new_text": "y = 30\nz = 40"},
            "[edit_file: 'src/app.py' replaced (+1 lines)]",
            fc_res, fc_map, [], hooks_fs, False, str(ws_fs),
        ))
        check(
            "repeated edits to the same normalized path accumulate without duplicating keys",
            list(fc_map.keys()) == ["src/app.py"]
            and fc_map["src/app.py"]["lines_added"] == 3
            and fc_map["src/app.py"]["lines_removed"] == 4,
            f"fc_map={fc_map}",
        )

        # 3) write_file creating a new file + follow-up edit preserves op='created'
        f_new = ws_fs / "src" / "helper.py"
        tx.capture_before(f_new)
        f_new.write_text("def h():\n    return 1\n", encoding="utf-8")
        asyncio.run(_track_file_changes(
            "write_file",
            {"path": "src/helper.py", "content": "def h():\n    return 1\n"},
            "[write_file: created 'src/helper.py' (+2 lines)]",
            fc_res, fc_map, [], hooks_fs, False, str(ws_fs),
        ))
        tx.capture_before(f_new)
        f_new.write_text("def h():\n    return 2\n    # note\n", encoding="utf-8")
        asyncio.run(_track_file_changes(
            "edit_file",
            {"path": "src/helper.py", "old_text": "    return 1", "new_text": "    return 2\n    # note"},
            "[edit_file: 'src/helper.py' replaced (+1 lines)]",
            fc_res, fc_map, [], hooks_fs, False, str(ws_fs),
        ))
        check(
            "write_file records op='created' + lines_added and follow-up edits preserve 'created'",
            fc_map.get("src/helper.py", {}).get("op") == "created"
            and fc_map.get("src/helper.py", {}).get("lines_added") == 4,
            f"helper={fc_map.get('src/helper.py')}",
        )

        # 4) File edited then reverted back to exact original is omitted by build_files_summary_payload
        tx.capture_before(f_revert)
        f_revert.write_text("keep = False\n", encoding="utf-8")
        asyncio.run(_track_file_changes(
            "edit_file",
            {"path": "src/tmp.py", "old_text": "keep = True", "new_text": "keep = False"},
            "[edit_file: 'src/tmp.py' replaced (+0 lines)]",
            fc_res, fc_map, [], hooks_fs, False, str(ws_fs),
        ))
        tx.capture_before(f_revert)
        f_revert.write_text("keep = True\n", encoding="utf-8")

        # 5) patch_file (+N/-M lines) format parses added & removed
        fc_pf: dict = {}
        asyncio.run(_track_file_changes(
            "patch_file",
            {"path": "src/p.py"},
            "[patch_file: src/p.py patched (+7/-3 lines)]",
            fc_res, fc_pf, [], hooks_fs, False, str(ws_fs),
        ))
        check(
            "patch_file parses (+N/-M lines) result header accurately",
            fc_pf.get("src/p.py", {}).get("lines_added") == 7
            and fc_pf.get("src/p.py", {}).get("lines_removed") == 3,
            f"fc_pf={fc_pf}",
        )

        # 6) Reconciled final payload matches exact pre-run -> post-run net diff
        payload = build_files_summary_payload(fc_map, ws_fs, tx)
        by_p = {item["path"]: item for item in (payload or {}).get("files", [])}
        check(
            "build_files_summary_payload reconciles exact net pre-run diff & drops reverted files",
            payload is not None
            and payload["n_files"] == 2
            and "src/tmp.py" not in by_p
            and by_p["src/app.py"]["op"] == "edited"
            and by_p["src/app.py"]["lines_added"] == 3
            and by_p["src/app.py"]["lines_removed"] == 4
            and by_p["src/helper.py"]["op"] == "created"
            and by_p["src/helper.py"]["lines_added"] == 3
            and by_p["src/helper.py"]["lines_removed"] == 0
            and payload["summary"]["created"] == 1
            and payload["summary"]["edited"] == 1
            and payload["summary"]["lines_added"] == 6
            and payload["summary"]["lines_removed"] == 4,
            f"payload={payload}",
        )

    sh_js = (ROOT / "static" / "js" / "stream_handlers.js").read_text(encoding="utf-8")
    css_src = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    check(
        "files_summary UI renders per-file rows, color-coded +/- totals, and fixes flex-gap layout",
        "fs-head" in sh_js
        and "fs-row" in sh_js
        and "fs-add" in sh_js
        and "fs-del" in sh_js
        and "_cpFindEntry" in sh_js
        and ".files-summary .fs-head{" in css_src
        and ".files-summary .fs-add{" in css_src
        and ".files-summary .fs-del{" in css_src,
    )

    # ── Pre-call reasoning expanded & styled; Final Check OFF skips smoke check ─
    check(
        "pre-call reasoning starts expanded, renders markdown, toggles on header, hides summary when open",
        "pre-call-reasoning open" in sh_js
        and "_mdRender(_preText)" in sh_js
        and "_preHdr.addEventListener('click'" in sh_js
        and ".pre-call-reasoning.open .pcr-summary { display: none; }" in css_src
        and ".pre-call-reasoning .pcr-body code" in css_src,
    )

    import core.duo_task_complete_gate as _tcg_fc
    from core.duo_finalgate import _duo_final_verify_gate, _DuoFinalGateState
    from core.tool_executor import execute_tool_round as _exec_tr_fc, ToolRoundState as _TrsFc
    from hive_functions.memory import ToolContextLRU as _LruFc
    from core.agentic_duo_state import DuoRoundState as _DrsFc
    import core.tool_executor as _te_mod_fc

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tdfc:
        ws_fc = Path(tdfc)
        (ws_fc / "mod.py").write_text("x = 1\n", encoding="utf-8")

        _suite_called = {"n": 0}
        _orig_rts = _tcg_fc._run_test_suite

        async def _forbid_suite(**_kw):
            _suite_called["n"] += 1
            raise AssertionError("suite must not run when test_feedback_final=False")

        _tcg_fc._run_test_suite = _forbid_suite
        try:
            async def _fake_emit_fc(ev):
                return ev

            _ctx_off = SimpleNamespace(
                duo_config=SimpleNamespace(agentic_mode=True, test_feedback_final=False),
                chat_id="fc-off",
                emit=_fake_emit_fc,
                is_aborted_chat=False,
            )
            _ex_off = SimpleNamespace(task_complete_called=True)
            _st_off: dict = {}
            _msgs_off: list = []
            _ps_off = _tcg_fc._DuoTaskCompleteGateState(
                exec_result=_ex_off, written_files=["mod.py"], dtool_msgs=_msgs_off,
                ws_str=str(ws_fc), verify_mutation_serial=1, state=_st_off,
                verify_warned=False, verify_last_ok_serial=0, verify_gate_blocks=0,
                duo_deadline_at=1e18,
            )

            async def _drain_fc():
                async for _ in _tcg_fc._duo_task_complete_gate(_ctx_off, _ps_off):
                    pass

            asyncio.run(_drain_fc())
            check(
                "Final Check OFF skips _duo_task_complete_gate suite & smoke check",
                _ex_off.task_complete_called is True
                and _suite_called["n"] == 0
                and not _st_off.get("_smoke_check_nudged")
                and not any("SMOKE CHECK REQUIRED" in str(m.get("content", "")) for m in _msgs_off),
                f"called={_ex_off.task_complete_called} suite={_suite_called['n']} st={_st_off}",
            )

            _fg_state = _DuoFinalGateState(
                _written_files=["mod.py"], _verify_mutation_serial=1,
                _verify_last_ok_serial=0, _verify_warned=False, _ws_str=str(ws_fc),
            )

            async def _drain_fg():
                async for _ in _duo_final_verify_gate(_ctx_off, _fg_state):
                    pass

            asyncio.run(_drain_fg())
            check(
                "Final Check OFF skips _duo_final_verify_gate unverified hard-stop",
                _fg_state._duo_hard_stop is False and not _fg_state.final_verdict,
                f"hard_stop={_fg_state._duo_hard_stop} verdict={_fg_state.final_verdict}",
            )
        finally:
            _tcg_fc._run_test_suite = _orig_rts

        # execute_tool_round with auto_test_before_complete=False accepts task_complete after edits
        _trs_off = _TrsFc(tool_ctx_lru=_LruFc(default_ttl=3), duo_deadline_at=1e18)
        _trs_off.verify_mutation_serial = 1
        _msgs_te = [
            {"role": "system", "content": "sys"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "e1", "function": {"name": "edit_file", "arguments": '{"path":"mod.py"}'}}
            ]},
            {"role": "tool", "tool_call_id": "e1", "name": "edit_file", "content": "[edit_file: 'mod.py' replaced (+1 lines)]"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "tc1", "function": {"name": "task_complete", "arguments": '{"summary":"done"}'}}
            ]},
        ]

        async def _fake_tc_run(name, *_a, **_kw):
            return "[task_complete] Build: passing\nCompleted: done"

        from core.tool_executor import ToolExecHooks as _TehFc
        _hooks_te = _TehFc(emit=lambda ev: asyncio.sleep(0), is_aborted=lambda _cid=None: False)
        with mock.patch.object(_te_mod_fc, "_run_inline_tool", side_effect=_fake_tc_run):
            _res_te = asyncio.run(_exec_tr_fc(
                tool_calls=[{"id": "tc1", "function": {"name": "task_complete", "arguments": '{"summary":"done"}'}}],
                dtool_msgs=_msgs_te, round_state=_DrsFc(), hooks=_hooks_te, trs=_trs_off,
                tool_mode="duo_core", duo_ws=False, workspace_lock=str(ws_fc),
                exec_model="m", exec_has_thinking=False, tool_think_auto_mode="",
                run_id_global="r-off", chat_id="c-off", subtask_index=0,
                auto_test_before_complete=False,
            ))
        check(
            "Final Check OFF accepts task_complete after edits without [VERIFY REQUIRED]",
            _res_te.task_complete_called is True
            and not any("[VERIFY REQUIRED]" in str(m.get("content", "")) for m in _msgs_te),
            f"tc_called={_res_te.task_complete_called}",
        )


_run_all()
sys.exit(h.finish("maintainability_wave6"))
