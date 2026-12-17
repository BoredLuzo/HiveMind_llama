#!/usr/bin/env python3
"""Qwen4 ngram/PLE auxiliary-shard autodetection (header-based).

The ISTA-DASLab ngram table often keeps its original filename and lives in a
subfolder (e.g. `ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf`).  HiveMind must pair it
with the canonical `...-00001-of-NNNNN.gguf` main by GGUF header, pass it via
`--ple`, count it in Engram metadata, and never list it as its own model.

Run: python tests/test_ngram_shard_autodetect.py
"""
from __future__ import annotations

import asyncio
import os
import struct
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import backend.gguf_meta as GM  # noqa: E402
import backend.llama_config as LC  # noqa: E402
import backend.llama_models as LM  # noqa: E402
import backend.llama_start_phases as LSP  # noqa: E402
import backend.manager_load as ML  # noqa: E402
import model_configs.models_registry as MR  # noqa: E402
from backend.model_ready import _missing_shards  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


def _gstr(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def _kv_str(k: str, v: str) -> bytes:
    return _gstr(k) + struct.pack("<I", 8) + _gstr(v)


def _kv_u16(k: str, v: int) -> bytes:
    return _gstr(k) + struct.pack("<IH", 2, int(v))


def _kv_i32(k: str, v: int) -> bytes:
    return _gstr(k) + struct.pack("<Ii", 5, int(v))


def _kv_arr_u32(k: str, values: list[int]) -> bytes:
    return _gstr(k) + struct.pack("<IIQ", 9, 4, len(values)) + b"".join(
        struct.pack("<I", int(v)) for v in values
    )


def _tensor(name: str, dims: tuple[int, ...], ttype: int) -> bytes:
    out = _gstr(name) + struct.pack("<I", len(dims))
    for d in dims:
        out += struct.pack("<Q", int(d))
    out += struct.pack("<IQ", int(ttype), 0)
    return out


def _write_gguf(path: Path, kvs: list[bytes], tensors: list[bytes], pad: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    hdr = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(kvs))
    path.write_bytes(hdr + b"".join(kvs) + b"".join(tensors) + b"\0" * pad)


def _main_kvs() -> list[bytes]:
    return [
        _kv_str("general.architecture", "qwen4exp"),
        _kv_arr_u32("qwen4exp.ple.layers", [1]),
        _kv_u16("split.no", 0),
        _kv_u16("split.count", 2),
        _kv_i32("split.tensors.count", 2),
    ]


def _ngram_kvs(split_no: int = 1) -> list[bytes]:
    return [
        _kv_u16("split.no", split_no),
        _kv_u16("split.count", 2),
        _kv_i32("split.tensors.count", 2),
    ]


def _main_tensors() -> list[bytes]:
    return [_tensor("blk.0.attn_q.weight", (64, 64), 1)]


def _ngram_tensors(ttype: int = 8) -> list[bytes]:
    return [_tensor("per_layer_token_embd.weight", (128, 160003584), ttype)]


def _write_main(path: Path) -> None:
    _write_gguf(path, _main_kvs(), _main_tensors())


def _write_ngram(path: Path, *, split_no: int = 1, ttype: int = 8, pad: int = 0) -> None:
    _write_gguf(path, _ngram_kvs(split_no), _ngram_tensors(ttype), pad=pad)


def _mgr():
    defaults = dict(
        _binary_build_number=None, _device_flag_supported=None,
        _kv_flag_supported=None, _moe_flag_supported=None,
        _load_mode_supported=None, _dspark_flag_supported=None,
        _backend_dlls_ok=None, _backend_devices_ok=None,
        _reasoning_override=None,
    )
    return type("Mgr", (), defaults)()


def _registry_patch():
    base = dict(
        is_jinja=lambda m: None, get_reasoning=lambda m: None,
        is_distilled=lambda m: False, get_chat_template=lambda m: None,
        is_mtp=lambda m: False, get_profile=lambda m: {},
        get_dspark_draft_n_max=lambda m: None,
    )
    return mock.patch.multiple(MR, **base)


def _flags(root: Path, main_path: Path, *, ple_ok: bool = True,
           initial_cmd: list[str] | None = None):
    """Run _phase_model_flags with the registry/help probes mocked."""
    with mock.patch.dict(os.environ, {}), \
            mock.patch.object(LC, "_try_registry_mtp", return_value=None), \
            mock.patch.object(LC, "_try_registry_dspark_draft", return_value=None), \
            mock.patch.object(ML, "_help_supports", new=mock.AsyncMock(return_value=ple_ok)), \
            mock.patch.object(subprocess, "run",
                              return_value=types.SimpleNamespace(stdout="--ple", stderr="")), \
            _registry_patch(), \
            mock.patch.object(LM, "MODELS_DIR", root):
        return asyncio.run(LSP._phase_model_flags(
            _mgr(), list(initial_cmd or []), "qwen4:35b-a3b", "qwen4", main_path, False))


_MAIN_NAME = "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf"
_CANON2_NAME = "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00002-of-00002.gguf"


# ── 1. Original name in a subfolder: all layers agree ───────────────────────
with tempfile.TemporaryDirectory() as _td:
    _root = Path(_td)
    _main = _root / _MAIN_NAME
    _ngram = _root / "ngram" / "Qwen4-35B-A3B-ngram-Q8_0.gguf"
    _write_main(_main)
    _write_ngram(_ngram)
    GM.clear_cache()
    with mock.patch.object(LM, "MODELS_DIR", _root):
        _probe = GM.probe_auxiliary_ngram_shard(_ngram)
        check("1a original name/ngram/: probe recognizes the auxiliary table",
              _probe is not None and _probe.get("split_no") == 1
              and _probe.get("split_count") == 2
              and _probe.get("split_tensors_count") == 2
              and _probe.get("tensor_count") == 1,
              repr(_probe))
        check("1b probe rejects the main GGUF and unpaired files",
              GM.probe_auxiliary_ngram_shard(_main) is None)
        _extra = GM.extra_ngram_shards(_main)
        check("1c extra_ngram_shards returns the original path",
              _extra == [_ngram], repr(_extra))
        _shards = GM._list_split_shards(_main)
        check("1d _list_split_shards includes main + original-named ngram",
              _main in _shards and _ngram in _shards and len(_shards) == 2,
              repr([p.name for p in _shards]))
        _idx = LM._build_index()
        check("1e _build_index lists the main only, never the ngram table",
              _idx.get("qwen4:35b-a3b") == _main
              and all(v == _main for v in _idx.values())
              and not any("ngram" in k.lower() or "q8" in k.lower() for k in _idx),
              repr({k: str(v) for k, v in _idx.items()}))
        check("1f _missing_shards reports nothing once the auxiliary table matches",
              _missing_shards(_main) == [], repr(_missing_shards(_main)))
        _meta = GM.read_gguf_metadata(_main)
        _q8_gb = (128 * 160003584 // 32) * 34 / (1024 ** 3)
        check("1g read_gguf_metadata counts the Engram table and both files",
              _meta.get("has_engram") is True
              and abs(float(_meta.get("engram_gb") or 0) - _q8_gb) <= 0.01
              and 20.2 <= float(_meta.get("engram_gb") or 0) <= 20.4
              and GM._total_gguf_size_bytes(_main, _main.stat().st_size)
              == _main.stat().st_size + _ngram.stat().st_size,
              repr({k: _meta.get(k) for k in ("has_engram", "engram_gb", "file_size_gb", "architecture")}))
    GM.clear_cache()

    # ── 1h. Start command keeps --model <main> and adds --ple <ngram> ───────
    _ph = _flags(_root, _main, initial_cmd=["--model", str(_main)])
    check("1h --phase_model_flags keeps --model and appends --ple <ngram path>",
          _ph.cmd[:2] == ["--model", str(_main)]
          and "--ple" in _ph.cmd and _ph.cmd[_ph.cmd.index("--ple") + 1] == str(_ngram)
          and _ph.cmd.count("--ple") == 1,
          repr(_ph.cmd))

    # Unsupported --ple: warn, do not append a flag llama.cpp would reject.
    _ph_no = _flags(_root, _main, ple_ok=False, initial_cmd=["--model", str(_main)])
    check("1j --ple is omitted when llama.cpp does not advertise the flag",
          "--ple" not in _ph_no.cmd, repr(_ph_no.cmd))


# ── 2. Arbitrary filename + BF16/Q8_0 tie-break ────────────────────────────
with tempfile.TemporaryDirectory() as _td:
    _root2 = Path(_td)
    _main2 = _root2 / _MAIN_NAME
    _q8 = _root2 / "tables" / "irgendwas-q8.gguf"
    _bf16 = _root2 / "other" / "irgendwas-bf16.gguf"
    _write_main(_main2)
    _write_ngram(_q8, ttype=8)
    _write_ngram(_bf16, ttype=30, pad=8192)  # larger file: BF16 wins the tie
    GM.clear_cache()
    with mock.patch.object(LM, "MODELS_DIR", _root2):
        check("2a probe finds an arbitrarily named Q8 table by header",
              GM.probe_auxiliary_ngram_shard(_q8) is not None)
        check("2b probe finds an arbitrarily named BF16 table by header",
              GM.probe_auxiliary_ngram_shard(_bf16) is not None)
        check("2c BF16 wins over Q8_0 (same split facts, larger file)",
              GM.extra_ngram_shards(_main2) == [_bf16],
              repr(GM.extra_ngram_shards(_main2)))
        _idx2 = LM._build_index()
        check("2d arbitrary ngram names never appear as models",
              _idx2.get("qwen4:35b-a3b") == _main2
              and all(v == _main2 for v in _idx2.values())
              and not any("irgendwas" in k.lower() or "q8" in k.lower() for k in _idx2),
              repr(list(_idx2)))
        _meta2 = GM.read_gguf_metadata(_main2)
        _bf16_gb = 128 * 160003584 * 2 / (1024 ** 3)
        check("2e BF16 table is counted in Engram metadata",
              _meta2.get("has_engram") is True
              and abs(float(_meta2.get("engram_gb") or 0) - _bf16_gb) <= 0.01
              and 38.1 <= float(_meta2.get("engram_gb") or 0) <= 38.2,
              repr({k: _meta2.get(k) for k in ("has_engram", "engram_gb")}))
        check("2f BF16 selection still satisfies _missing_shards",
              _missing_shards(_main2) == [])
    GM.clear_cache()


# ── 3. Canonical second shard: unchanged legacy behaviour, no --ple ────────
with tempfile.TemporaryDirectory() as _td:
    _root3 = Path(_td)
    _main3 = _root3 / _MAIN_NAME
    _canon2 = _root3 / _CANON2_NAME
    _write_main(_main3)
    _write_ngram(_canon2)
    GM.clear_cache()
    with mock.patch.object(LM, "MODELS_DIR", _root3):
        check("3a canonical second shard needs no extras",
              GM.extra_ngram_shards(_main3) == [])
        _shards3 = GM._list_split_shards(_main3)
        check("3b _list_split_shards keeps just the two canonical shards",
              _shards3 == sorted([_main3, _canon2], key=lambda p: p.name.lower()),
              repr([p.name for p in _shards3]))
        check("3c canonical shard still satisfies _missing_shards",
              _missing_shards(_main3) == [])
        _meta3 = GM.read_gguf_metadata(_main3)
        check("3d canonical shard is still accounted as Engram",
              _meta3.get("has_engram") is True
              and 20.2 <= float(_meta3.get("engram_gb") or 0) <= 20.4,
              repr(_meta3.get("engram_gb")))
        _idx3 = LM._build_index()
        check("3e canonical shard 2 is not listed as a model either",
              _idx3.get("qwen4:35b-a3b") == _main3
              and all(v == _main3 for v in _idx3.values())
              and not any("ngram" in k.lower() or "q8" in k.lower() for k in _idx3),
              repr(list(_idx3)))
    GM.clear_cache()
    _ph3 = _flags(_root3, _main3, initial_cmd=["--model", str(_main3)])
    check("3f canonical second shard: no --ple (no double-loading)",
          "--ple" not in _ph3.cmd and _ph3.cmd[:2] == ["--model", str(_main3)],
          repr(_ph3.cmd))


# ── 4. Main without any table: still reports the missing canonical shard ────
with tempfile.TemporaryDirectory() as _td:
    _root4 = Path(_td)
    _main4 = _root4 / _MAIN_NAME
    _write_main(_main4)
    GM.clear_cache()
    with mock.patch.object(LM, "MODELS_DIR", _root4):
        check("4a no table: extra_ngram_shards is empty",
              GM.extra_ngram_shards(_main4) == [])
        check("4b no table: missing canonical shard is still reported",
              _missing_shards(_main4) == [_CANON2_NAME],
              repr(_missing_shards(_main4)))
        _meta4 = GM.read_gguf_metadata(_main4)
        check("4c no table: metadata has no Engram size", _meta4.get("has_engram") is False)
        check("4d no table: _list_split_shards does not invent an extra",
              GM._list_split_shards(_main4) == [_main4])
    GM.clear_cache()


# ── 5. Another quant's canonical second shard is not an auxiliary table ─────
with tempfile.TemporaryDirectory() as _td:
    _root5 = Path(_td)
    _gsq = _root5 / "GSQ" / _MAIN_NAME
    _ud_main = _root5 / "UD" / "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
    _ud_second = _root5 / "UD" / "Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf"
    _write_main(_gsq)
    _write_main(_ud_main)
    _write_ngram(_ud_second)
    GM.clear_cache()
    with mock.patch.object(LM, "MODELS_DIR", _root5):
        check("5a does not borrow another quant's canonical second shard",
              GM.extra_ngram_shards(_gsq) == [], repr(GM.extra_ngram_shards(_gsq)))
        check("5b other quant's canonical pair stays canonical-only",
              GM.extra_ngram_shards(_ud_main) == []
              and GM._list_split_shards(_ud_main) == sorted([_ud_main, _ud_second],
                                                            key=lambda p: p.name.lower()),
              repr([p.name for p in GM._list_split_shards(_ud_main)]))
        check("5c missing GSQ table is still reported",
              _missing_shards(_gsq) == [_CANON2_NAME], repr(_missing_shards(_gsq)))
        # A genuine arbitrary-named GSQ table still wins even while UD's
        # canonical second shard is present in the same MODELS_DIR tree.
        _gsq_ngram = _root5 / "tables" / "whatever-Qwen4-Q8_0.gguf"
        _write_ngram(_gsq_ngram)
        GM.clear_cache()
        check("5d genuine auxiliary table is selected, not the other quant's shard",
              GM.extra_ngram_shards(_gsq) == [_gsq_ngram],
              repr(GM.extra_ngram_shards(_gsq)))
        check("5e genuine auxiliary table satisfies GSQ missing shards",
              _missing_shards(_gsq) == [])
    GM.clear_cache()


sys.exit(h.finish("ngram_shard_autodetect"))
