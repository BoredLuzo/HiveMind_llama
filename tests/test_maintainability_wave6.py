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


_run_all()
sys.exit(h.finish("maintainability_wave6"))
