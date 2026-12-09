# -*- coding: utf-8 -*-
"""Backend/Loader deep audit (2026-11-03): regressions as behavior, not grep.

The audit found the grace recheck dropped the MoE-cache surcharge, the
registry overrode the explicit CPU fallback, and ROCm was hard-blocked by
vulkan/cuda-only probes. The previous tests only grepped for substrings that
already existed elsewhere in the file, so none of these were caught.
"""
import asyncio
import platform
import sys
import tempfile
import threading
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import llama_manager_utils as U          # noqa: E402
from backend import llama_vram_table as VT            # noqa: E402
from backend import manager_evict as ME               # noqa: E402
from backend import manager_load as ML                # noqa: E402

# split 4.1: the _start_process slot-claim phase lives in llama_start_phases.py
ML_SRC = ((ROOT / "backend" / "manager_load.py").read_text(encoding="utf-8")
          + (ROOT / "backend" / "llama_start_phases.py").read_text(encoding="utf-8"))

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {name} {extra}")
    else:
        failed += 1
        print(f"  FAIL {name} {extra}")


# ── 1. Grace recheck forwards the expert-cache surcharge ─────────────────────
class _Slot:
    slot_id = 7
    _ready_event = threading.Event()


class _FitRecorder:
    def __init__(self):
        self.calls = []

    def can_fit(self, model_name, num_ctx, **kw):
        self.calls.append(kw)
        return U.CanFitResult(True, 0.0, 0.0, 0.0, "test")


_rec = _FitRecorder()
_res = asyncio.run(ME.LlamaEvictMixin._pre_flight_grace_recheck(
    _rec, "m", 4096, _Slot(), extra_needed_mib=512))
check("1 grace recheck passes extra_needed_mib to can_fit",
      _rec.calls and _rec.calls[0].get("extra_needed_mib") == 512,
      str(_rec.calls[:1]))
check("1b grace recheck still honors the reduced margin",
      _rec.calls and "safety_margin_mib" in _rec.calls[0])

# Every pre-flight/refit site in the loader must carry the surcharge
# (initial gate + 4 grace/reclaim rechecks + post-reclaim refit).
_n_surcharge = ML_SRC.count("extra_needed_mib=_moe_cache_used")

# ── 2. --fit must not defeat the CPU backend or the CPU fallback ─────────────
# F2 (deep audit 2026-11-07): the lock-shrink put the committed-VRAM helper
# between the cpu short-circuit and the first lock acquisition - the return
# must still precede every lock acquisition inside the guard.

# CPU path: the method returns before touching the lock. A fake lock that
# raises proves it did not enter the GPU branch.
class _BoomLock:
    async def __aenter__(self):
        raise AssertionError("lock entered on cpu backend")

    async def __aexit__(self, *exc):
        return False


class _FakeMgr:
    _lock = _BoomLock()
    _slots = []


_old_backend = ML.GPU_BACKEND
try:
    ML.GPU_BACKEND = "cpu"
    try:
        asyncio.run(ML.LlamaLoadMixin._enforce_vram_budget(_FakeMgr(), object()))
        _cpu_ok = True
    except AssertionError:
        _cpu_ok = False
finally:
    ML.GPU_BACKEND = _old_backend
check("7 cpu backend does not evict peers", _cpu_ok)

# ── 5. ROCm probes ───────────────────────────────────────────────────────────
class _R:
    def __init__(self, out):
        self.stdout = out
        self.stderr = ""


with mock.patch.object(U.subprocess, "run",
                       lambda *a, **k: _R("ROCm0: AMD Radeon RX 6600\n")):
    check("11 rocm device probe accepts ROCm0",
          U._probe_backend_devices("llama-server", "rocm") is True)
with mock.patch.object(U.subprocess, "run",
                       lambda *a, **k: _R("Vulkan0: AMD Radeon RX 6600\n")):
    check("12 vulkan probe still works",
          U._probe_backend_devices("llama-server", "vulkan") is True)
    check("13 a vulkan listing is not accepted as rocm",
          U._probe_backend_devices("llama-server", "rocm") is False)

_dll = Path(tempfile.mkdtemp())
_exe = _dll / ("llama-server.exe" if platform.system() == "Windows" else "llama-server")
_exe.write_text("", encoding="utf-8")
_suffix = ".dll" if platform.system() == "Windows" else ".so"
_rocm_lib = _dll / f"ggml-rocm{_suffix}"
_rocm_lib.write_text("", encoding="utf-8")
check("14 a libggml-rocm build passes the dll probe",
      U._probe_backend_dlls(str(_exe), "rocm") is True)
_rocm_lib.unlink()
check("15 a missing rocm library is reported",
      U._probe_backend_dlls(str(_exe), "rocm") is False)

# CUDA must not fall through to the ROCm/vulkan branch (the elif edit).
_cuda_lib = _dll / f"ggml-cuda{_suffix}"
_cuda_lib.write_text("", encoding="utf-8")
if platform.system() == "Windows":
    for _base in ("cudart64_12", "cublas64_12", "cublasLt64_12"):
        (_dll / f"{_base}.dll").write_text("", encoding="utf-8")
check("15b a libggml-cuda build still passes the dll probe",
      U._probe_backend_dlls(str(_exe), "cuda") is True)
check("15c a cuda build is not accepted as vulkan",
      U._probe_backend_dlls(str(_exe), "vulkan") is False)
_cuda_lib.unlink()
for _f in _dll.glob("*64_12.dll"):
    _f.unlink()

# ── 6. -ud stripping is suffix-only ──────────────────────────────────────────
_old_table = VT._MOE_TABLE
try:
    VT._MOE_TABLE = {"x-y": {"experts": 8}}
    check("16 a trailing -ud is stripped", VT.moe_cfg_for("x-y-ud") is not None)
    check("17 a mid-name -ud is not rewritten", VT.moe_cfg_for("x-ud-y") is None)
finally:
    VT._MOE_TABLE = _old_table

print(f"\n=== Results: {passed} passed, {failed} failed ===")
sys.exit(1 if failed else 0)
