#!/usr/bin/env python3
"""Qwen4HIP custom-engine integration tests.

Verifies:
1. start_custom_engine_process deduplicates --ctx-size when --ctx is in server_extra_args,
   spawns with cwd=bin_path.parent, and adopts n_ctx + vram_mib from GET /props.
2. _build_payload keeps repeat_penalty == 1.0 & repetition_penalty == 1.0 for Qwen4 /
   custom-engine models even when sampler omits them (e.g. SIDE_CALL_SAMPLING),
   preserving SIDE_CALL_SAMPLING untouched and keeping 1.05 for generic models.
3. Independent side-calls (LlamaClient.chat, compression, tree_scout, pre_explore)
   send cache_prompt=False so Qwen4HIP snapshots & restores the active KV session.

Run: python tests/test_qwen4_hip_integration.py
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from backend import custom_engine as CE  # noqa: E402
from backend.llama_client import SIDE_CALL_SAMPLING, _build_payload  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


async def _test_start_custom_engine_props_and_ctx_dedup() -> None:
    with tempfile.TemporaryDirectory() as td:
        bdir = Path(td) / "build"
        bdir.mkdir()
        exe = bdir / "qwen4_hip.exe"
        exe.write_bytes(b"MZ")
        gguf = Path(td) / "qwen4.gguf"
        gguf.write_bytes(b"GGUF")

        captured: dict = {}

        class _FakeProc:
            pid = 42424

            def poll(self):
                return None

            def terminate(self):
                pass

        def _fake_popen(cmd, **kw):
            captured["cmd"] = list(cmd)
            captured["cwd"] = kw.get("cwd")
            return _FakeProc()

        class _FakeResp:
            def json(self):
                return {
                    "n_ctx": 102400,
                    "vram_mib": 5632,
                    "modalities": {"vision": True},
                    "engine": "qwen4-hip",
                }

        class _FakeClient:
            is_closed = False

            async def get(self, url, timeout=None):
                captured["props_url"] = url
                return _FakeResp()

        class _FakeSlot:
            slot_id = 0
            port = 18089
            process = None
            model = ""
            loaded_at = 0.0
            _vision = False
            _num_ctx = 0
            _n_parallel = 1
            _jinja = True
            _reasoning_on = None
            _loading = True
            _lifecycle_gen = 1
            last_warning = ""
            swa_window = 0
            hybrid_swa_window = 0
            vision_active = False

            def __init__(self):
                self._ready_event = asyncio.Event()

            async def wait_ready(self, **_kw):
                return True

        class _FakeManager:
            def __init__(self):
                self._vulkan_init_sem = asyncio.Semaphore(1)

            async def _kill_port(self, _port):
                pass

            def _get_shared_http_client(self):
                return _FakeClient()

        slot = _FakeSlot()
        mgr = _FakeManager()
        ce_prof = {
            "engine_label": "Qwen4HIP",
            "server_bin": str(exe),
            "server_extra_args": ["--ctx", "102400", "--kv-init", "4096", "--threads", "8", "--pin-mb", "-1"],
            "capabilities": {"thinking": True, "vision": True, "tool_call": True},
            "jinja": True,
            "reasoning": "on",
        }
        with mock.patch.object(CE.subprocess, "Popen", side_effect=_fake_popen), \
             mock.patch("backend.manager_load._archive_old_slot_logs"), \
             mock.patch("backend.manager_load._get_reasoning_override", return_value=None), \
             mock.patch("backend.manager_load._omit_mmproj_for", return_value=False):
            await CE.start_custom_engine_process(
                mgr, slot, "qwen4-35b-a3b-iq3:custom", gguf, 16384, 1, ce_prof, vision=True,
            )

        cmd = captured.get("cmd", [])
        check("1a --ctx-size omitted when --ctx is in server_extra_args",
              "--ctx-size" not in cmd and "--ctx" in cmd and "102400" in cmd)
        check("1b --serve --host 127.0.0.1 --port 18089 present",
              "--serve" in cmd and "--host" in cmd and "127.0.0.1" in cmd and "18089" in cmd)
        check("1c cwd is bin_path.parent (so qwen4_ema.bin auto-loads)",
              captured.get("cwd") == str(bdir))
        check("1d slot._num_ctx updated from /props n_ctx=102400",
              slot._num_ctx == 102400, f"got {slot._num_ctx}")
        check("1e slot._reported_vram_mib recorded from /props vram_mib=5632",
              getattr(slot, "_reported_vram_mib", 0.0) == 5632.0)
        check("1f slot.vision_active adopted from /props",
              slot.vision_active is True and slot._vision is True)


asyncio.run(_test_start_custom_engine_props_and_ctx_dedup())

# ── 2. _build_payload Qwen4 repeat_penalty=1.0 guard & SIDE_CALL_SAMPLING ────
p_q4_side = _build_payload(
    [{"role": "user", "content": "summarize"}],
    temperature=0.3, max_tokens=200, stream=False, cache_prompt=False,
    sampler=SIDE_CALL_SAMPLING, model="qwen4-35b-a3b-iq3:custom",
)
check("2a Qwen4 side-call keeps repeat_penalty == 1.0",
      p_q4_side.get("repeat_penalty") == 1.0 and p_q4_side.get("repetition_penalty") == 1.0)
check("2b Qwen4 side-call sends cache_prompt == False",
      p_q4_side.get("cache_prompt") is False)
check("2c SIDE_CALL_SAMPLING dict remains untouched",
      "repeat_penalty" not in SIDE_CALL_SAMPLING and SIDE_CALL_SAMPLING["presence_penalty"] == 1.5)

p_generic = _build_payload(
    [{"role": "user", "content": "hi"}],
    temperature=0.7, max_tokens=200, stream=False,
    sampler=SIDE_CALL_SAMPLING, model="gemma-4:e4b-it-qat",
)
check("2d non-Qwen4 generic model keeps legacy repeat_penalty == 1.05",
      p_generic.get("repeat_penalty") == 1.05)

# ── 3. Independent side-call source pins for cache_prompt=False ──────────────
lc_src = (ROOT / "backend" / "llama_client.py").read_text(encoding="utf-8")
comp_src = (ROOT / "context" / "compression.py").read_text(encoding="utf-8")
ts_src = (ROOT / "hive_functions" / "tree_scout.py").read_text(encoding="utf-8")
pe_src = (ROOT / "hive_functions" / "pre_explore" / "llm.py").read_text(encoding="utf-8")

check("3a LlamaClient.chat passes cache_prompt=False",
      "stream=False,\n                                 cache_prompt=False," in lc_src)
check("3b context/compression.py sets cache_prompt: False",
      '"cache_prompt":   False,' in comp_src and '"repeat_penalty": 1.0,' in comp_src)
check("3c hive_functions/tree_scout.py sets cache_prompt: False",
      '"cache_prompt":   False,' in ts_src)
check("3d hive_functions/pre_explore/llm.py sets cache_prompt: False",
      '"cache_prompt": False,' in pe_src)

# ── 4. GGUF nextn_predict_layers auto-MTP for Qwen4 & drop-in models ─────────
import os  # noqa: E402
import struct  # noqa: E402
from backend import gguf_meta as GM  # noqa: E402
from backend import llama_start_phases as LSP  # noqa: E402
from model_configs import models_registry as MR  # noqa: E402


def _write_min_gguf(path: Path, kv_items: list[tuple[str, int, object]]) -> None:
    def _enc_str(s: str) -> bytes:
        b = s.encode("utf-8")
        return struct.pack("<Q", len(b)) + b

    buf = bytearray()
    buf += b"GGUF"
    buf += struct.pack("<I", 3)
    buf += struct.pack("<QQ", 0, len(kv_items))
    for k, vt, val in kv_items:
        buf += _enc_str(k)
        buf += struct.pack("<I", vt)
        if vt == 8:
            buf += _enc_str(str(val))
        elif vt == 4:
            buf += struct.pack("<I", int(val))
    path.write_bytes(bytes(buf))


with tempfile.TemporaryDirectory() as td:
    GM.clear_cache()
    g_mtp = Path(td) / "Qwen4-35B-A3B-Test.gguf"
    _write_min_gguf(g_mtp, [
        ("general.architecture", 8, "qwen4exp"),
        ("qwen4exp.block_count", 4, 41),
        ("qwen4exp.nextn_predict_layers", 4, 1),
    ])
    g_nomtp = Path(td) / "Qwen4-35B-A3B-NoMTP.gguf"
    _write_min_gguf(g_nomtp, [
        ("general.architecture", 8, "qwen4exp"),
        ("qwen4exp.block_count", 4, 40),
    ])
    m_yes = GM.read_gguf_metadata(g_mtp)
    m_no = GM.read_gguf_metadata(g_nomtp)
    check("4a gguf_meta detects nextn_predict_layers=1 -> has_mtp=True",
          m_yes.get("nextn_predict_layers") == 1 and m_yes.get("has_mtp") is True)
    check("4b gguf_meta without nextn_predict_layers -> has_mtp=False",
          m_no.get("nextn_predict_layers") == 0 and m_no.get("has_mtp") is False)

    check("4c qwen4 & qwen4:35b-a3b profiles use tri-state mtp=None (auto)",
          MR.is_mtp("qwen4") is None and MR.is_mtp("qwen4:35b-a3b") is None)

    class _DummyMgr:
        _binary_build_number = 13000

    async def _test_auto_mtp_resolver() -> None:
        mgr = _DummyMgr()
        with mock.patch.object(LSP, "resolve_model_path", return_value=g_mtp), \
             mock.patch.dict(os.environ, {"HIVEMIND_MTP_SPEC": "1"}, clear=False):
            spec_yes = await LSP._resolve_spec_config(mgr, "qwen4:35b-a3b", log_warnings=False)
        check("4d qwen4:35b-a3b with nextn_predict_layers=1 enables draft-mtp",
              spec_yes is not None and spec_yes.is_mtp is True and spec_yes.spec_type == "draft-mtp")

        with mock.patch.object(LSP, "resolve_model_path", return_value=g_nomtp), \
             mock.patch.dict(os.environ, {"HIVEMIND_MTP_SPEC": "1"}, clear=False):
            spec_no = await LSP._resolve_spec_config(mgr, "qwen4:35b-a3b", log_warnings=False)
        check("4e qwen4:35b-a3b without nextn_predict_layers runs without MTP",
              spec_no is None)

        with mock.patch.object(LSP, "resolve_model_path", return_value=g_mtp), \
             mock.patch.dict(os.environ, {"HIVEMIND_MTP_SPEC": "0"}, clear=False):
            spec_off = await LSP._resolve_spec_config(mgr, "qwen4:35b-a3b", log_warnings=False)
        check("4f HIVEMIND_MTP_SPEC=0 disables auto-MTP on Qwen4",
              spec_off is None)

        # Explicit mtp:false profile stays disabled even if GGUF has has_mtp=True
        with mock.patch.object(LSP, "resolve_model_path", return_value=g_mtp), \
             mock.patch.dict(os.environ, {"HIVEMIND_MTP_SPEC": "1"}, clear=False):
            spec_explicit_false = await LSP._resolve_spec_config(mgr, "qwen3.5:0.8b-ud", log_warnings=False)
        check("4g explicit mtp:false profile is never overridden by GGUF has_mtp",
              spec_explicit_false is None)

        # Sibling DFlash drafter takes priority over built-in MTP
        dflash_dir = Path(td) / "with_dflash"
        dflash_dir.mkdir()
        g_q4_df = dflash_dir / "Qwen4-35B-A3B-UD-IQ4_XS.gguf"
        _write_min_gguf(g_q4_df, [
            ("general.architecture", 8, "qwen4exp"),
            ("qwen4exp.block_count", 4, 41),
            ("qwen4exp.nextn_predict_layers", 4, 1),
        ])
        g_df = dflash_dir / "dflash2-Qwen4-35B-A3B-Q8_0.gguf"
        g_df.write_bytes(b"GGUF")
        GM.clear_cache()
        with mock.patch.object(LSP, "resolve_model_path", return_value=g_q4_df), \
             mock.patch("backend.manager_load._help_supports", new=mock.AsyncMock(return_value=True)), \
             mock.patch.dict(os.environ, {"HIVEMIND_MTP_SPEC": "1", "HIVEMIND_DFLASH_SPEC": "1"}, clear=False):
            spec_df = await LSP._resolve_spec_config(mgr, "qwen4:35b-a3b", log_warnings=False)
        check("4h sibling DFlash drafter takes priority over built-in MTP",
              spec_df is not None and spec_df.is_mtp is False and spec_df.spec_type == "draft-dflash")

        # 4i embedded MTP must NOT attach an unrelated sibling mtp-*.gguf sidecar
        mtp_sib_dir = Path(td) / "with_mtp_sib"
        mtp_sib_dir.mkdir()
        g_q4_emb = mtp_sib_dir / "Qwen4-35B-A3B-UD-IQ4_XS.gguf"
        _write_min_gguf(g_q4_emb, [
            ("general.architecture", 8, "qwen4exp"),
            ("qwen4exp.block_count", 4, 41),
            ("qwen4exp.nextn_predict_layers", 4, 1),
        ])
        (mtp_sib_dir / "mtp-Qwen4-35B-A3B-Q8_0.gguf").write_bytes(b"GGUF")
        GM.clear_cache()
        with mock.patch.object(LSP, "resolve_model_path", return_value=g_q4_emb), \
             mock.patch.dict(os.environ, {"HIVEMIND_MTP_SPEC": "1"}, clear=False):
            spec_emb = await LSP._resolve_spec_config(mgr, "qwen4:35b-a3b", log_warnings=False)
        check("4i embedded MTP does not attach sibling mtp-*.gguf sidecar",
              spec_emb is not None and spec_emb.is_mtp is True and spec_emb.draft_path is None)

        # 4j _append_spec_flags clamps --spec-draft-n-max to 1 on qwen4exp with --parallel 2
        cmd_par2 = ["llama-server", "--parallel", "2"]
        cmd_par1 = ["llama-server", "--parallel", "1"]
        with mock.patch("backend.manager_load._help_supports", new=mock.AsyncMock(return_value=True)):
            await LSP._append_spec_flags(mgr, cmd_par2, "qwen4:35b-a3b", spec_emb)
            await LSP._append_spec_flags(mgr, cmd_par1, "qwen4:35b-a3b", spec_emb)
        idx2 = cmd_par2.index("--spec-draft-n-max") + 1
        idx1 = cmd_par1.index("--spec-draft-n-max") + 1
        check("4j qwen4exp clamps --spec-draft-n-max to 1 when --parallel 2",
              cmd_par2[idx2] == "1", f"got {cmd_par2[idx2]}")
        check("4k qwen4exp keeps --spec-draft-n-max 2 when --parallel 1",
              cmd_par1[idx1] == "2", f"got {cmd_par1[idx1]}")

    asyncio.run(_test_auto_mtp_resolver())

    # ── 5. _speculation_planned, slot_effective_vram_gb, routers/models.py ───
    from backend import llama_vram_table as LVT  # noqa: E402
    from backend import manager_load as ML  # noqa: E402
    from routers import models as RM  # noqa: E402

    _ml_inst = ML.LlamaLoadMixin()
    with mock.patch.object(ML, "resolve_model_path", return_value=g_mtp), \
         mock.patch.dict(os.environ, {"HIVEMIND_MTP_SPEC": "1"}, clear=False):
        check("5a _speculation_planned returns True for qwen4 auto-MTP GGUF",
              _ml_inst._speculation_planned("qwen4:35b-a3b") is True)
    with mock.patch.object(ML, "resolve_model_path", return_value=g_nomtp), \
         mock.patch.dict(os.environ, {"HIVEMIND_MTP_SPEC": "1"}, clear=False):
        check("5b _speculation_planned returns False for qwen4 GGUF without MTP",
              _ml_inst._speculation_planned("qwen4:35b-a3b") is False)
    with mock.patch.object(ML, "resolve_model_path", return_value=g_mtp), \
         mock.patch.dict(os.environ, {"HIVEMIND_MTP_SPEC": "1"}, clear=False):
        check("5c _speculation_planned respects explicit mtp:false profile",
              _ml_inst._speculation_planned("qwen3.5:0.8b-ud") is False)

    class _RepSlot:
        model = "qwen4-35b-a3b-iq3:custom"
        _num_ctx = 102400
        _reported_vram_mib = 5632.0

    class _NoRepSlot:
        model = "qwen4:35b-a3b"
        _num_ctx = 16384
        _reported_vram_mib = 0.0

    check("5d slot_effective_vram_gb honors _reported_vram_mib (5632 MiB -> 5.5 GB)",
          LVT.slot_effective_vram_gb(_RepSlot()) == 5.5)
    check("5e slot_effective_vram_gb falls back to vram_fn when _reported_vram_mib == 0",
          LVT.slot_effective_vram_gb(_NoRepSlot(), vram_fn=lambda *_a: 4.8) == 4.8)

    with mock.patch.object(RM._gguf_meta, "read_gguf_metadata", return_value={"has_mtp": True}), \
         mock.patch.object(RM._gguf_meta, "get_effective_reasoning_info", return_value={"mode": "effort", "levels": ["none", "low", "high", "max"], "template_source": "gguf"}):
        _profs = RM._build_models_profiles(["qwen4:35b-a3b"])
    check("5f routers/models reports mtp=True for auto-MTP qwen4 with has_mtp=True",
          bool(_profs) and _profs[0].get("mtp") is True)


async def _test_custom_engine_optional_flags() -> None:
    with tempfile.TemporaryDirectory() as td:
        bdir = Path(td) / "build"
        bdir.mkdir()
        exe = bdir / "lfm3_hip.exe"
        exe.write_bytes(b"MZ")
        gguf = Path(td) / "lfm3.gguf"
        gguf.write_bytes(b"GGUF")

        class _FakeProc:
            pid = 51515

            def poll(self):
                return None

            def terminate(self):
                pass

        class _FakeResp:
            def json(self):
                return {"n_ctx": 32768, "vram_mib": 1780, "modalities": {"vision": False}}

        class _FakeClient:
            is_closed = False

            async def get(self, _url, timeout=None):
                return _FakeResp()

        class _FakeSlot:
            slot_id = 1
            port = 18193
            process = None
            model = ""
            loaded_at = 0.0
            _vision = False
            _num_ctx = 0
            _n_parallel = 1
            _jinja = True
            _reasoning_on = None
            _loading = True
            _lifecycle_gen = 1
            last_warning = ""
            swa_window = 0
            hybrid_swa_window = 0
            vision_active = False

            def __init__(self):
                self._ready_event = asyncio.Event()

            async def wait_ready(self, **_kw):
                return True

        class _FakeManager:
            def __init__(self):
                self._vulkan_init_sem = asyncio.Semaphore(1)

            async def _kill_port(self, _port):
                pass

            def _get_shared_http_client(self):
                return _FakeClient()

        # 6a. Auto-probe omits --parallel and --no-mmproj when --help doesn't list them
        cap_auto: list[str] = []
        with mock.patch.object(CE, "_probe_custom_bin_flags", return_value=frozenset({"--model", "--host", "--port", "--ctx-size", "--serve"})), \
             mock.patch.object(CE.subprocess, "Popen", side_effect=lambda cmd, **_kw: cap_auto.extend(cmd) or _FakeProc()), \
             mock.patch("backend.manager_load._archive_old_slot_logs"), \
             mock.patch("backend.manager_load._get_reasoning_override", return_value=None), \
             mock.patch("backend.manager_load._omit_mmproj_for", return_value=True):
            await CE.start_custom_engine_process(
                _FakeManager(), _FakeSlot(), "lfm3-1.7b-qad:custom", gguf, 32768, 1,
                {"engine_label": "Lfm3HIP", "server_bin": str(exe), "capabilities": {"vision": False}},
                vision=False,
            )
        check("6a _probe_custom_bin_flags auto-omits unsupported --parallel & --no-mmproj",
              "--parallel" not in cap_auto and "--no-mmproj" not in cap_auto
              and "--ctx-size" in cap_auto and "--serve" in cap_auto,
              f"cmd={cap_auto}")

        # 6b. Explicit profile overrides omit --parallel & --no-mmproj even when probe returns None
        cap_prof: list[str] = []
        with mock.patch.object(CE, "_probe_custom_bin_flags", return_value=None), \
             mock.patch.object(CE.subprocess, "Popen", side_effect=lambda cmd, **_kw: cap_prof.extend(cmd) or _FakeProc()), \
             mock.patch("backend.manager_load._archive_old_slot_logs"), \
             mock.patch("backend.manager_load._get_reasoning_override", return_value=None), \
             mock.patch("backend.manager_load._omit_mmproj_for", return_value=True):
            await CE.start_custom_engine_process(
                _FakeManager(), _FakeSlot(), "lfm3-1.7b-qad:custom", gguf, 32768, 1,
                {
                    "engine_label": "Lfm3HIP",
                    "server_bin": str(exe),
                    "server_pass_parallel": False,
                    "server_pass_no_mmproj": False,
                    "capabilities": {"vision": False},
                },
                vision=False,
            )
        check("6b server_pass_parallel=False & server_pass_no_mmproj=False omit both flags",
              "--parallel" not in cap_prof and "--no-mmproj" not in cap_prof and "--serve" in cap_prof,
              f"cmd={cap_prof}")

        # 6c. MTP layer auto-enables --enable-mtp (and the drafted-token count)
        # when the profile asks for it and the probed binary lists the flags.
        cap_mtp: list[str] = []
        with mock.patch.object(CE, "_probe_custom_bin_flags", return_value=frozenset({
                "--model", "--host", "--port", "--ctx-size", "--serve",
                "--enable-mtp", "--mtp-draft"})), \
             mock.patch.object(CE.subprocess, "Popen", side_effect=lambda cmd, **_kw: cap_mtp.extend(cmd) or _FakeProc()), \
             mock.patch("backend.manager_load._archive_old_slot_logs"), \
             mock.patch("backend.manager_load._get_reasoning_override", return_value=None), \
             mock.patch("backend.manager_load._omit_mmproj_for", return_value=True):
            await CE.start_custom_engine_process(
                _FakeManager(), _FakeSlot(), "qwen4-35b-a3b-iq3:custom", gguf, 32768, 1,
                {
                    "engine_label": "Qwen4HIP",
                    "server_bin": str(exe),
                    "mtp": True,
                    "mtp_draft_n_max": 2,
                    "capabilities": {"vision": False},
                },
                vision=False,
            )
        check("6c MTP profile enables --enable-mtp + --mtp-draft 2",
              "--enable-mtp" in cap_mtp
              and any(cap_mtp[i] == "--mtp-draft" and cap_mtp[i + 1] == "2"
                      for i in range(len(cap_mtp) - 1)),
              f"cmd={cap_mtp}")

        # 6d. An explicit --dflash in server_extra_args must suppress built-in MTP
        # (Qwen4HIP: --dflash skips blk.40), and a false probe must not pass it.
        cap_dflash: list[str] = []
        with mock.patch.object(CE, "_probe_custom_bin_flags", return_value=frozenset({
                "--model", "--host", "--port", "--ctx-size", "--serve", "--enable-mtp"})), \
             mock.patch.object(CE.subprocess, "Popen", side_effect=lambda cmd, **_kw: cap_dflash.extend(cmd) or _FakeProc()), \
             mock.patch("backend.manager_load._archive_old_slot_logs"), \
             mock.patch("backend.manager_load._get_reasoning_override", return_value=None), \
             mock.patch("backend.manager_load._omit_mmproj_for", return_value=True):
            await CE.start_custom_engine_process(
                _FakeManager(), _FakeSlot(), "qwen4-35b-a3b-iq3:custom", gguf, 32768, 1,
                {
                    "engine_label": "Qwen4HIP",
                    "server_bin": str(exe),
                    "mtp": True,
                    "capabilities": {"vision": False},
                    "server_extra_args": ["--dflash", "dflash2.gguf"],
                },
                vision=False,
            )
        check("6d explicit --dflash suppresses --enable-mtp",
              "--enable-mtp" not in cap_dflash and "--dflash" in cap_dflash,
              f"cmd={cap_dflash}")


asyncio.run(_test_custom_engine_optional_flags())

sys.exit(h.finish("qwen4_hip_integration"))
