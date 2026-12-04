# -*- coding: utf-8 -*-
"""Regression suite for Qwen4 + MoE/Engram VRAM sizing, universal Qwen4 profile
inheritance (aliases + GGUF architecture), binary min-build guard, and Engram
mmap/lazy-mode defaults.

Run: python tests/test_qwen4_vram_and_engram.py
Exit 0 = all pass, Exit 1 = failures.
"""
from __future__ import annotations

import asyncio
import struct
import sys
import tempfile
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import backend.gguf_meta as GM  # noqa: E402
import backend.llama_config as LC  # noqa: E402
import backend.llama_start_phases as LSP  # noqa: E402
import backend.llama_vram_table as LVT  # noqa: E402
import backend.manager_load as ML  # noqa: E402
from backend.llama_slots import ModelSlot  # noqa: E402
from backend.manager_evict import LlamaEvictMixin  # noqa: E402
import core.model_sampling as MS  # noqa: E402
import model_configs.models_registry as MR  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


def _pack_gguf_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def _pack_kv_str(k: str, v: str) -> bytes:
    return _pack_gguf_str(k) + struct.pack("<I", 8) + _pack_gguf_str(v)


def _pack_kv_u32(k: str, v: int) -> bytes:
    return _pack_gguf_str(k) + struct.pack("<II", 4, int(v))


def _pack_tensor(name: str, dims: tuple[int, ...], ttype: int) -> bytes:
    out = _pack_gguf_str(name) + struct.pack("<I", len(dims))
    for d in dims:
        out += struct.pack("<Q", int(d))
    out += struct.pack("<IQ", int(ttype), 0)
    return out


def _write_gguf(path: Path, kvs: list[bytes], tensors: list[bytes]) -> None:
    hdr = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(kvs))
    path.write_bytes(hdr + b"".join(kvs) + b"".join(tensors))


# ── 1. Synthetic 2-shard qwen4exp GGUF tensor breakdown ──────────────────────
with tempfile.TemporaryDirectory() as _td:
    _td_p = Path(_td)
    _s1 = _td_p / "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
    _s2 = _td_p / "Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf"
    _kvs = [
        _pack_kv_str("general.architecture", "qwen4exp"),
        _pack_kv_u32("qwen4exp.block_count", 41),
        _pack_kv_u32("qwen4exp.expert_count", 256),
        _pack_kv_u32("qwen4exp.expert_used_count", 8),
        _pack_kv_u32("qwen4exp.attention.head_count", 16),
        _pack_kv_u32("qwen4exp.attention.head_count_kv", 2),
        _pack_kv_u32("qwen4exp.attention.key_length", 256),
        _pack_kv_u32("qwen4exp.attention.value_length", 256),
        _pack_kv_u32("qwen4exp.full_attention_interval", 4),
    ]
    # Shard 1: MoE experts (IQ4_XS type 23: 256 elems -> 136 bytes; 41 * 409 MiB ≈ 16.38 GiB)
    # Use 256 * 3_221_225 = ~16.77 GiB total across 1 tensor + 2.33 GiB non-expert
    _t1 = [
        _pack_tensor("blk.0.ffn_gate_exps.weight", (256, 126_200_000), 23),  # ~15.98 GiB
        _pack_tensor("token_embd.weight", (2048, 250_000), 1),               # F16 ~0.95 GiB
        _pack_tensor("blk.0.attn_q.weight", (2048, 360_000), 1),             # F16 ~1.37 GiB
    ]
    # Shard 2: Engram/PLE table (IQ4_NL type 20: 32 elems -> 18 bytes; 128 * 160_003_584 -> 10.729 GiB)
    _t2 = [
        _pack_tensor("per_layer_token_embd.weight", (128, 160_003_584), 20),
        _pack_tensor("blk.1.ffn_up_exps.weight", (256, 6_200_000), 23),      # ~0.785 GiB
    ]
    _write_gguf(_s1, _kvs, _t1)
    _write_gguf(_s2, [], _t2)
    GM.clear_cache()
    _syn_meta = GM.read_gguf_metadata(_s1)

check(
    "1a synthetic 2-shard qwen4exp extracts exact moe_experts_gb, engram_gb, non_expert_gb, has_engram",
    _syn_meta.get("architecture") == "qwen4exp"
    and _syn_meta.get("is_moe") is True
    and _syn_meta.get("has_engram") is True
    and 10.5 <= float(_syn_meta.get("engram_gb") or 0) <= 11.0
    and 16.0 <= float(_syn_meta.get("moe_experts_gb") or 0) <= 17.5
    and 2.0 <= float(_syn_meta.get("non_expert_gb") or 0) <= 2.6
    and _syn_meta.get("kv_bytes_per_token_q4") == 5760,
    repr({k: _syn_meta.get(k) for k in ("architecture", "is_moe", "has_engram", "engram_gb", "moe_experts_gb", "non_expert_gb", "kv_bytes_per_token_q4")}),
)

# ── 2. Optional real local Qwen4 GGUF sanity ─────────────────────────────────
_real_q4 = Path(r"C:\Users\NtheP\Desktop\Models\Qwen4-35B-A3B\UD-IQ4_XS\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf")
if _real_q4.is_file():
    GM.clear_cache()
    _rm = GM.read_gguf_metadata(_real_q4)
    check(
        "2a real local Qwen4-35B-A3B UD-IQ4_XS breakdown matches (~16.8G MoE, ~10.7G Engram, ~2.3G backbone)",
        _rm.get("has_engram") is True
        and 10.5 <= float(_rm.get("engram_gb") or 0) <= 11.0
        and 16.3 <= float(_rm.get("moe_experts_gb") or 0) <= 17.2
        and 2.1 <= float(_rm.get("non_expert_gb") or 0) <= 2.6,
        repr({k: _rm.get(k) for k in ("file_size_gb", "engram_gb", "moe_experts_gb", "non_expert_gb", "has_engram")}),
    )

# ── 3. Universal Qwen4 profile inheritance (aliases + GGUF architecture) ─────
MR.refresh()
_q4_variants = [
    ("qwen4:35b-a3b", True),
    ("qwen4:35b-a3b-ud", True),
    ("qwen4:35b", True),
    ("unsloth-qwen4:35b-a3b-ud", True),
    ("qwen-qwen4:35b-a3b", True),
    ("qwen4-35b-a3b:q4_k_m", True),
    ("qwen4:122b-a10b", False),
]
for _name, _expect_35b in _q4_variants:
    _p = MR.get_profile(_name) or {}
    _smp = MS.get_sampling_profile(_name, True, {}, mode="sampling_thinking_code")
    _ok = (
        MR.get_profile_source(_name) == "shipped"
        and _p.get("jinja") is True
        and _p.get("reasoning") == "on"
        and _p.get("moe") is True
        and _p.get("load_mode") == "mmap"
        and _p.get("lazy_mode") == "auto"
        and _smp.get("temperature") == 1.0
        and _smp.get("top_p") == 0.95
        and _smp.get("top_k") == 20
        and _smp.get("reasoning_effort") == "high"
        and _smp.get("preserve_thinking") is True
        and (not _expect_35b or (_p.get("moe_cpu_experts") == 40 and _p.get("kv_bytes_per_token") == 5760))
    )
    check(f"3a universal Qwen4 profile for {_name}", _ok, repr((_p.get("moe_cpu_experts"), _p.get("lazy_mode"), _smp.get("temperature"))))

# Arbitrarily renamed GGUF detected purely by GGUF architecture == "qwen4exp"
_fake_q4_meta = {
    "architecture": "qwen4exp",
    "block_count": 41,
    "expert_count": 256,
    "expert_used_count": 8,
    "is_moe": True,
    "has_engram": True,
    "file_size_gb": 29.836,
    "moe_experts_gb": 16.766,
    "engram_gb": 10.729,
    "non_expert_gb": 2.331,
    "kv_bytes_per_token_q4": 5760,
    "kv_bytes_per_token_f16": 20480,
}
MR.refresh()
with mock.patch.object(GM, "read_gguf_metadata", return_value=_fake_q4_meta):
    _renamed_prof = MR.get_profile("my-custom-local-model:v1")
    _renamed_src = MR.get_profile_source("my-custom-local-model:v1")
check(
    "3b arbitrarily named GGUF with architecture=qwen4exp inherits Qwen4 shipped profile",
    _renamed_src == "shipped"
    and _renamed_prof.get("jinja") is True
    and _renamed_prof.get("load_mode") == "mmap"
    and _renamed_prof.get("lazy_mode") == "auto"
    and _renamed_prof.get("moe_cpu_experts") == 40,
    repr((_renamed_src, _renamed_prof.get("moe_cpu_experts"), _renamed_prof.get("lazy_mode"))),
)
MR.refresh()

# ── 4. VRAM guard & estimation across all Qwen4 aliases + unprofiled MoE+Engram
LVT.reload_compat_views()
LC.reload_compat_views()


class _Mgr(LlamaEvictMixin):
    def __init__(self, slot: ModelSlot):
        self._slots = [slot]

    def _metric_inc(self, key, amount=1):
        pass


with mock.patch.object(GM, "read_gguf_metadata", return_value=_fake_q4_meta), \
     mock.patch.object(LC, "MOE_CPU_EXPERTS", {}), \
     mock.patch.object(LC, "LLAMA_UBATCH", 512), \
     mock.patch("backend.manager_evict.get_live_gpu_free_mib", return_value=7200.0):
    _slot = ModelSlot(0)
    _mgr = _Mgr(_slot)
    for _m in (
        "qwen4:35b-a3b",
        "qwen4:35b-a3b-ud",
        "qwen4:35b",
        "unsloth-qwen4:35b-a3b-ud",
        "qwen-qwen4:35b-a3b",
        "qwen4-35b-a3b:q4_k_m",
        "foreign-engram-moe:35b-a3b",
    ):
        _v16 = LVT.vram_of_moe(_m, 16384)
        _vbase = LVT.vram_of(_m)
        _vest = LVT.estimate_vram_gb_for_model(_m)
        _fit = _mgr.can_fit(_m, 16384, exclude_slot_id=_slot.slot_id)
        check(
            f"4a {_m} fits 7.5GB/8GB VRAM guard (not 32GB)",
            3.0 <= _vbase <= 6.5
            and 3.0 <= _v16 <= 6.5
            and _vest is not None and 3.0 <= _vest <= 6.5
            and _fit.ok is True,
            f"(base={_vbase}, 16k={_v16}, est={_vest}, fit={_fit})",
        )

# ── 5. Monotonic moe_base_gb_for_experts & _auto_step_moe_cpu_offload ────────
with mock.patch.object(GM, "read_gguf_metadata", return_value=_fake_q4_meta), \
     mock.patch.object(LC, "MOE_CPU_EXPERTS", {}):
    _v40 = LVT.vram_of_moe("qwen4:35b-a3b-ud", 16384, n_cpu_moe=40)
    _v41 = LVT.vram_of_moe("qwen4:35b-a3b-ud", 16384, n_cpu_moe=41)
    _v35 = LVT.vram_of_moe("qwen4:35b-a3b-ud", 16384, n_cpu_moe=35)
    _v0 = LVT.vram_of_moe("qwen4:35b-a3b-ud", 16384, n_cpu_moe=0)
check(
    "5a Qwen4 n_cpu_moe scaling is strictly monotonic (41 < 40 < 35 < 0) and excludes 10.7G Engram",
    _v41 < _v40 < _v35 < _v0 and _v0 < 22.0,
    f"(41={_v41}, 40={_v40}, 35={_v35}, 0={_v0})",
)

_step_slot = ModelSlot(0)
_step_mgr = _Mgr(_step_slot)
_step_cmd = [
    "llama-server", "--ctx-size", "16384", "--batch-size", "1024",
    "--ubatch-size", "512", "--n-cpu-moe", "40",
]
with mock.patch.object(GM, "read_gguf_metadata", return_value=_fake_q4_meta), \
     mock.patch.object(LC, "MOE_CPU_EXPERTS", {}), \
     mock.patch.object(LC, "LLAMA_UBATCH", 512), \
     mock.patch("backend.manager_evict.get_live_gpu_free_mib", return_value=5400.0):
    _init_fit = _step_mgr.can_fit("qwen4:35b-a3b-ud", 16384, exclude_slot_id=_step_slot.slot_id)
    _res_fit, _, _, _res_moe = LSP._auto_step_moe_cpu_offload(
        _step_mgr, _step_slot, _step_cmd, "qwen4:35b-a3b-ud", "C:/fake/qwen4.gguf",
        16384, _init_fit, 0.0, 512, 512, "base", 0.0,
    )
check(
    "5b _auto_step_moe_cpu_offload steps Qwen4 40 -> 41 on tight 5400 MiB VRAM",
    _init_fit.ok is False
    and _res_fit.ok is True
    and _res_moe == 41
    and _step_cmd[_step_cmd.index("--n-cpu-moe") + 1] == "41",
    f"(init={_init_fit}, res={_res_fit}, moe={_res_moe})",
)

# ── 6. _moe_full_gpu_vram_mib excludes lazy Engram table ─────────────────────
with mock.patch.object(GM, "read_gguf_metadata", return_value=_fake_q4_meta):
    _full_mib, _cal_mib = LSP._moe_full_gpu_vram_mib("qwen4:35b-a3b-ud", 16384)
check(
    "6a _moe_full_gpu_vram_mib excludes 10.7G Engram (~20.7 GiB instead of ~32.2 GiB)",
    _full_mib is not None and 19000.0 <= _full_mib <= 22500.0 and _cal_mib < 5200.0,
    f"(full_mib={_full_mib}, cal_mib={_cal_mib})",
)

# ── 7. Binary min-build guard for qwen4 / qwen4exp (>= 12969) ────────────────
class _FlagMgr:
    _binary_build_number = 12676


async def _check_phase_flags(model_name: str, build_num: int, meta: dict) -> str:
    _FlagMgr._binary_build_number = build_num
    mgr = _FlagMgr()
    with mock.patch.object(GM, "read_gguf_metadata", return_value=meta), \
         mock.patch.object(LSP, "_resolve_spec_config", new=mock.AsyncMock(return_value=None)), \
         mock.patch.object(ML, "_help_supports", new=mock.AsyncMock(return_value=False)):
        try:
            await LSP._phase_flags(mgr, model_name, None)
            return "ok"
        except RuntimeError as exc:
            return str(exc)


_old_q4 = asyncio.run(_check_phase_flags("qwen4:35b-a3b-ud", 12676, _fake_q4_meta))
_old_arch = asyncio.run(_check_phase_flags("custom-renamed:1", 12676, _fake_q4_meta))
_new_q4 = asyncio.run(_check_phase_flags("qwen4:35b-a3b-ud", 12969, _fake_q4_meta))
check(
    "7a _phase_flags blocks build 12676 (<12969) for qwen4 and qwen4exp arch, allows 12969+",
    "12969" in _old_q4 and "12969" in _old_arch and _new_q4 == "ok",
    repr((_old_q4[:80], _old_arch[:80], _new_q4)),
)

# ── 8. Engram GGUF forces --load-mode mmap and --lazy-mode auto ──────────────
_pin_text = (_ROOT / "deploy" / "llama_build_pin.txt").read_text(encoding="utf-8")
check(
    "8a llama_build_pin.txt is >= b12969 and qwen4 is in _JINJA_BASES / _REASONING_ON_BASES",
    "b12997" in _pin_text
    and "qwen4" in ML._JINJA_BASES
    and "qwen4" in ML._REASONING_ON_BASES,
    repr((_pin_text.strip().splitlines()[-1], "qwen4" in ML._JINJA_BASES, "qwen4" in ML._REASONING_ON_BASES)),
)

# Verify _start_process applies --load-mode mmap + --lazy-mode auto for an unprofiled Engram GGUF
_captured_cmds: list[list[str]] = []


class _SpawnMgr(ML.LlamaLoadMixin):
    _device_flag_supported = True
    _kv_flag_supported = True
    _moe_flag_supported = True
    _load_mode_supported = True
    _dspark_flag_supported = False
    _binary_build_number = 12997

    def __init__(self):
        self._slots = [ModelSlot(0)]
        self._lock = asyncio.Lock()
        self._pending_prefetch = []
        self._memlock_warned = False
        self._large_moe_mlock_warned = False


async def _run_engram_load_test() -> list[str]:
    mgr = _SpawnMgr()
    slot = mgr._slots[0]
    _unprof_engram_meta = dict(_fake_q4_meta, architecture="future_engram_arch")

    async def _fake_preflight(self, slot, cmd, *args, **kwargs):
        _captured_cmds.append(list(cmd))

    with mock.patch.object(ML, "_phase_claim", new=mock.AsyncMock(return_value=LSP._ClaimPhase(gguf_path=Path("C:/fake/engram.gguf"), evicted=False))), \
         mock.patch.object(ML, "_phase_flags", new=mock.AsyncMock(return_value=LSP._FlagsPhase(gpu_layers=99, fit_supported=False, fit_target=0, def_threads=16, def_threads_batch=8, model_base="future"))), \
         mock.patch.object(ML, "_phase_capabilities", new=mock.AsyncMock(side_effect=lambda s, c, u: LSP._CapsPhase(cmd=c, load_mode="none"))), \
         mock.patch.object(ML, "_phase_moe", new=mock.AsyncMock(side_effect=lambda s, sl, c, *a, **kw: LSP._MoePhase(cmd=c))), \
         mock.patch.object(ML, "_phase_model_flags", new=mock.AsyncMock(side_effect=lambda s, c, *a, **kw: LSP._ModelFlagsPhase(cmd=c))), \
         mock.patch.object(ML, "_phase_preflight_and_spawn", new=_fake_preflight), \
         mock.patch.object(ML, "_help_supports", new=mock.AsyncMock(return_value=True)), \
         mock.patch.object(ML, "_free_ram_gb", return_value=128.0), \
         mock.patch.object(ML, "_ram_guard_blocks", return_value=False), \
         mock.patch.object(GM, "read_gguf_metadata", return_value=_unprof_engram_meta):
        await mgr._start_process(slot, "future-engram:10b", 8192)
    return _captured_cmds[-1] if _captured_cmds else []


_engram_cmd = asyncio.run(_run_engram_load_test())
check(
    "8b unprofiled has_engram=True GGUF gets --load-mode mmap and --lazy-mode auto",
    "--load-mode" in _engram_cmd
    and _engram_cmd[_engram_cmd.index("--load-mode") + 1] == "mmap"
    and "--lazy-mode" in _engram_cmd
    and _engram_cmd[_engram_cmd.index("--lazy-mode") + 1] == "auto",
    repr(_engram_cmd),
)

sys.exit(h.finish("qwen4_vram_and_engram"))
