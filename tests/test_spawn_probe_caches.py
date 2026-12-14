# -*- coding: utf-8 -*-
"""Spawn and probe overhead (2026-12-14).

  - the system Python lookup is cached per PATH value; another PATH is looked
    up anew
  - a sandboxed spawn reads the settings once
  - the live VRAM reading is reused for a moment; force and a killed slot
    get a fresh one
  - the first load runs `llama-server --help` once
  - the architecture check keeps only its verdict, not the library bytes, and
    a changed library is checked again
"""
import asyncio
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

# ── 1. system Python per PATH ────────────────────────────────────────────────
from infra import child_env as CE  # noqa: E402

_py_name = "python.exe" if sys.platform == "win32" else "python3"
with tempfile.TemporaryDirectory(prefix="hm_syspy_") as td:
    with_py, without = Path(td) / "a", Path(td) / "b"
    with_py.mkdir()
    without.mkdir()
    (with_py / _py_name).write_text("", encoding="ascii")
    CE._find_system_python.cache_clear()
    found = CE._find_system_python(str(with_py))
    none = CE._find_system_python(str(without))
    (without / _py_name).write_text("", encoding="ascii")
    with mock.patch.object(Path, "is_file", side_effect=AssertionError("filesystem read")):
        again = CE._find_system_python(str(with_py))
        still_none = CE._find_system_python(str(without))
    other_path = CE._find_system_python(str(without) + os.pathsep)
check("the same PATH reuses its answer without touching the disk",
      found == with_py / _py_name and again == found and none is None and still_none is None,
      f"{found} {again} {none} {still_none}")
check("another PATH value is looked up anew", other_path == without / _py_name, str(other_path))

# ── 2. one settings read per sandboxed spawn ────────────────────────────────
if sys.platform == "win32":
    import tools.sandbox as SB

    reads = []

    def _load():
        reads.append(1)
        return {"duo_tool_sandbox": True, "duo_tool_sandbox_max_mem_mb": 512, "duo_tool_sandbox_max_procs": 8}

    fake_k32 = mock.Mock()
    fake_k32.CreateJobObjectW.return_value = 4242
    fake_k32.SetInformationJobObject.return_value = 1
    fake_k32.AssignProcessToJobObject.return_value = 1
    with mock.patch("settings.load_settings", side_effect=_load), \
         mock.patch.object(SB, "_proc_handle", return_value=99), \
         mock.patch.object(SB, "_k32", return_value=fake_k32):
        job = SB.ToolJob.confine(object())
    info = fake_k32.SetInformationJobObject.call_args[0][2]._obj
    check("confine reads the settings once and still applies both limits",
          len(reads) == 1 and job is not None and job.handle == 4242
          and info.JobMemoryLimit == 512 * 1024 * 1024
          and info.BasicLimitInformation.ActiveProcessLimit == 8,
          f"reads={len(reads)} job={job}")
else:
    check("sandbox job objects are Windows only - skipped", True)

# ── 3. live VRAM reading ─────────────────────────────────────────────────────
import backend.llama_vram_table as LVT  # noqa: E402

queries = []
clock = [1000.0]


def _query():
    queries.append(1)
    return 4000.0 + len(queries)


with mock.patch.object(LVT, "_query_live_gpu_free_mib", side_effect=_query), \
     mock.patch.object(LVT.time, "monotonic", side_effect=lambda: clock[0]):
    LVT.invalidate_live_gpu_free()
    a = LVT.get_live_gpu_free_mib()
    clock[0] += 0.1
    b = LVT.get_live_gpu_free_mib()
    c = LVT.get_live_gpu_free_mib(force=True)
    LVT.invalidate_live_gpu_free()
    d = LVT.get_live_gpu_free_mib()
    clock[0] += 0.5
    e = LVT.get_live_gpu_free_mib()
    LVT.invalidate_live_gpu_free()
check("a reading is reused for a moment; force, a kill and time get a fresh one",
      (a, b, c, d, e) == (4001.0, 4001.0, 4002.0, 4003.0, 4004.0) and len(queries) == 4,
      repr((a, b, c, d, e)))

from backend.llama_slots import ModelSlot  # noqa: E402

LVT._live_free_cache = (10**9, 1.0)
ModelSlot(0).kill()
check("killing a slot clears the reading", LVT._live_free_cache is None)

# ── 4. --help once on the first load ─────────────────────────────────────────
import backend.manager_load as ML  # noqa: E402

help_runs = []


def _run(args, **_k):
    if "--help" in args:
        help_runs.append(1)
        return subprocess.CompletedProcess(args, 0, "usage: --spec-draft-p-min --cache-type-k", "")
    return subprocess.CompletedProcess(args, 0, "version: 9100 (abc)", "")


_bin = str(Path(tempfile.gettempdir()) / "llama-server-probe-test.exe")
with mock.patch.object(ML, "_BIN_HELP_CACHE", {}), \
     mock.patch.object(subprocess, "run", side_effect=_run):
    ML._probe_all(_bin)
    txt = asyncio.run(ML._binary_help(_bin))
check("the probe's --help output serves the flag check, one run in all",
      len(help_runs) == 1 and "--spec-draft-p-min" in txt, f"runs={len(help_runs)}")

# ── 5. architecture check keeps its verdict only ─────────────────────────────
import backend.model_ready as MR  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_lib_") as td:
    bin_dir = Path(td) / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "llama-server.exe"
    exe.write_bytes(b"MZ")
    lib = bin_dir / "llama.dll"
    lib.write_bytes(b"\0" * 64 + b"llama\0qwen3\0gemma3\0newarch\0")
    MR._ARCH_CACHE.clear()
    knows_new = MR._engine_knows(exe, "newarch")
    knows_other = MR._engine_knows(exe, "otherarch")
    held = [v for v in vars(MR).values() if isinstance(v, (bytes, bytearray)) and len(v) > 32]
    cached = all(isinstance(v, bool) or v is None for v in MR._ARCH_CACHE.values())
    lib.write_bytes(b"\0" * 64 + b"llama\0qwen3\0gemma3\0")  # the file is not held open
    st = lib.stat()
    os.utime(lib, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    knows_after = MR._engine_knows(exe, "newarch")
    lib.write_bytes(b"")
    os.utime(lib, ns=(st.st_atime_ns, st.st_mtime_ns + 2 * 10**9))
    empty = MR._engine_knows(exe, "newarch")
check("the check answers from the library and keeps no bytes",
      knows_new is True and knows_other is False and not held and cached,
      f"{knows_new} {knows_other} held={len(held)}")
check("a changed library is read again; an empty one is unclear",
      knows_after is False and empty is None, f"{knows_after} {empty}")

sys.exit(h.finish("spawn_probe_caches"))
