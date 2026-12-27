"""Katalog-Pins: die neuen Eintraege muessen auf echte HF-Dateien zeigen.

Hintergrund: der Hermes-Eintrag zeigte monatelang auf einen Dateinamen, den das
Repo nicht mehr hatte - der Installer lud stillschweigend nichts. Dieser Test
pinnt Repo + Dateiname + Drafter fuer die neuen Eintraege und prueft, dass die
Regex genau die dokumentierte Datei trifft (und nicht mehr).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(ROOT / "deploy"))
import fetch_models as fm  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


specs = {s["key"]: s for s in fm.SPECS}
check("catalog is non-empty condensed performance set", len(specs) >= 9, f"({len(specs)} entries)")

# ── Shipped profiles preserved for unlisted local models ────────────────
prof_spark_p = ROOT / "model_configs" / "models" / "spark-x2.6_4b.json"
check("spark profile stays shipped for existing GGUFs", prof_spark_p.exists())
if prof_spark_p.exists():
    import json
    p = json.loads(prof_spark_p.read_text(encoding="utf-8"))
    check("spark profile targets the tag", p.get("model") == "spark-x2.6:4b", f"({p.get('model')})")
    check("spark profile enables jinja", p.get("jinja") is True)
    check("spark profile uses the model card sampling",
          (p.get("sampling") or {}).get("thinking", {}).get("temperature") in (None, 1.0),
          f"({(p.get('sampling') or {}).get('thinking')})")

# ── Nemotron-3.5-Bolt E4B GSQ-RCO-IQ4_XS + mmproj + DFlash Q8_0 ────────
nem = specs.get("nvidia-nemotron-3.5-bolt:e4b")
check("nvidia-nemotron-3.5-bolt:e4b is in the condensed catalog", nem is not None)
if nem:
    check("nemotron repo pinned to abenzerps/Nemotron-3.5-Bolt-E4B-GSQ-RCO-GGUF",
          nem["repo"] == "abenzerps/Nemotron-3.5-Bolt-E4B-GSQ-RCO-GGUF", f"({nem['repo']})")
    check("nemotron regex matches GSQ-RCO-IQ4_XS",
          any(re.match(p, "Nemotron-3.5-Bolt-E4B-GSQ-RCO-IQ4_XS.gguf") for p in nem["file_regex"]))
    check("nemotron ships mmproj Q8_0/BF16 with unique dest",
          any(re.match(p, "mmproj-Q8_0.gguf") for p in nem.get("mmproj_regex") or [])
          and nem.get("mmproj_dest") == "mmproj-nvidia-nemotron-3.5-bolt-e4b-q8_0.gguf")
    side_nem = (nem.get("sidecar") or [])
    check("nemotron ships DFlash Q8_0 drafter sidecar",
          len(side_nem) == 1
          and side_nem[0]["repo"] == "abenzerps/Nemotron-3.5-Bolt-E4B-GSQ-RCO-GGUF"
          and side_nem[0]["path"] == "Nemotron-3.5-Bolt-E4B-DFlash-Q8_0.gguf",
          f"({side_nem})")
    import json as _json_nem
    _np = _json_nem.loads((ROOT / "model_configs" / "models" / "nvidia-nemotron-3.5-bolt_e4b.json").read_text(encoding="utf-8"))
    check("nemotron profile enables vision, mmproj and DFlash Q8_0",
          (_np.get("capabilities") or {}).get("vision") is True
          and _np.get("mmproj_filename") == "mmproj-nvidia-nemotron-3.5-bolt-e4b-q8_0.gguf"
          and _np.get("dflash_draft_filename") == "Nemotron-3.5-Bolt-E4B-DFlash-Q8_0.gguf")

# ── Redundant bloated entries condensed out of catalog ──────────────────
for dropped in (
    "gemma-4:e2b-it-qat",
    "gemma-4:e4b-uncensored-hauhaucs-aggressive",
    "spark-x2.6:4b",
    "lfm2.5:24b-a2b",
    "groot:19b-a3b-261023",
    "qwen3.5:2b-mtp",
    "qwen3.5:0.8b-ud",
    "minicpm5:2b-sharp",
    "twil:8b",
    "air:26b-a4b",
):
    check(f"condensed catalog omits redundant {dropped}", dropped not in specs)

# ── Drafter werden nie als Modell registriert ───────────────────────────
from backend.llama_models import is_non_model_gguf as _is_non_model  # noqa: E402
check("drafter names are excluded from models.json",
      _is_non_model("Nemotron-3.5-Bolt-E4B-DFlash-Q8_0.gguf")
      and _is_non_model("dflash-NVIDIA-Nemotron-3.5-Bolt-E4B-Q8_0.gguf")
      and _is_non_model("mtp-gemma-4-E4B-it.gguf")
      and _is_non_model("MiniCPM5-2.6B-DSpark.gguf"))

# ── Spark: Karte vs. Profil (verifiziert live auf b11456) ───────────────
prof_spark = json.loads((ROOT / "model_configs" / "models" / "spark-x2.6_4b.json")
                        .read_text(encoding="utf-8"))
_card = {"temperature": 1.0, "top_p": 0.95, "top_k": 0,
         "presence_penalty": 0.0, "repetition_penalty": 1.0}
for variant in ("thinking", "non_thinking", "sampling_text"):
    got = {k: prof_spark["sampling"][variant].get(k) for k in _card}
    check(f"spark {variant} sampling matches the card", got == _card, f"({got})")
check("spark profile documents the verified tool-call path",
      "finish_reason=tool_calls" in prof_spark.get("_notes", ""))
check("spark profile is not a MoE/vision model",
      int(prof_spark.get("moe_cpu_experts") or 0) == 0
      and prof_spark.get("mmproj_filename") is None
      and prof_spark.get("capabilities", {}).get("vision") is False)


# ── MTP-Policy (2026-10-27, measured) ──────────────────────────────────
# The hermes coder ran with mtp=false since 2026-10-24, based on 220-token
# answers on an older build. Re-measured on b11889 with 256 tokens: decode
# 20.0 -> 31.05 t/s (+55%), prefill 122.1 -> 120.15 (-1.6%), acceptance 0.823.
# The profile has to keep mtp on or the coder silently loses half its decode.
_HERMES = ROOT / "model_configs" / "models" / (
    "hermes3.6_35b-a3b-uncensored-genesis-mtp-apex-compact.json")
if _HERMES.exists():
    import json as _json
    _hd = _json.loads(_HERMES.read_text(encoding="utf-8"))
    check("hermes coder keeps mtp on (measured +55% decode)", _hd.get("mtp") is True,
          f"(mtp={_hd.get('mtp')})")
    check("hermes keeps its 35 CPU experts", _hd.get("moe_cpu_experts") == 35,
          f"(moe={_hd.get('moe_cpu_experts')})")


# ── Drafter-Skip (2026-10-27, GLM-Audit) ───────────────────────────────
# `--essential` must NOT skip the drafter sidecars any more: speculative
# decoding is on again for the profiles that ship an MTP head, and a load
# without the drafter silently loses ~50 % decode. Only the explicit flag skips.
# argparse formats help strings with %, so the source carries "%%" and the
# rendered text says "~50%".
_CH = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8", errors="replace")
_CH_FLAT = " ".join(_CH.split())
check("changelog states the determinism price",
      "not bit-identical" in _CH_FLAT or "byte-identical" in _CH_FLAT)
check("changelog drops the old essential-skip claim",
      "`--essential` implies it" not in _CH)

# ── LFM3 1.7B Uncensored AD (2026-11-13) ────────────────────────────────
# Must live ONLY in fetch_models SPECS (and docs/guide.md catalog table) so
# no extra profile file ships in model_configs/models/ by default; defaults
# are written into model_configs/models/ only when the user downloads it.
_lfm_u = specs.get("lfm3:1.7b-uncensored-ad")
check("lfm3:1.7b-uncensored-ad is in the catalog", _lfm_u is not None)
if _lfm_u:
    check("lfm3 uncensored repo pinned to AtomicChat",
          _lfm_u["repo"] == "AtomicChat/LFM3-1.7B-Uncensored-GGUF", f"({_lfm_u['repo']})")
    check("lfm3 uncensored regex matches Q4_K_M",
          any(re.match(p, "LFM3-1.7B-Uncensored-AD-Q4_K_M.gguf") for p in _lfm_u["file_regex"]))
    check("lfm3 uncensored regex matches Q6_K fallback",
          any(re.match(p, "LFM3-1.7B-Uncensored-AD-Q6_K.gguf") for p in _lfm_u["file_regex"]))
    check("lfm3 uncensored regex rejects unrelated quant",
          not any(re.match(p, "LFM3-1.7B-Uncensored-AD-Q8_0.gguf") for p in _lfm_u["file_regex"]))
    check("lfm3 uncensored tag matches key",
          _lfm_u.get("tag") == "lfm3:1.7b-uncensored-ad")
    check("lfm3 uncensored stays optional (not in ESSENTIAL_KEYS)",
          "lfm3:1.7b-uncensored-ad" not in fm.ESSENTIAL_KEYS)
    _shipped_u = ROOT / "model_configs" / "models" / "lfm3_1.7b-uncensored-ad.json"
    check("lfm3 uncensored profile file does NOT ship in repo",
          not _shipped_u.exists(), f"({_shipped_u})")

    import json as _json
    import tempfile as _tempfile
    import model_configs.models_registry as _mr

    _orig_models_dir = _mr._MODELS_DIR
    try:
        with _tempfile.TemporaryDirectory() as _tmp:
            _mr._MODELS_DIR = Path(_tmp)
            _mr.refresh()
            _seeded = fm._seed_spec_default_profile(_lfm_u)
            check("on-download seeding writes lfm3_1.7b-uncensored-ad.json",
                  _seeded is not None and _seeded.name == "lfm3_1.7b-uncensored-ad.json")
            if _seeded and _seeded.exists():
                _data = _json.loads(_seeded.read_text(encoding="utf-8"))
                check("seeded profile targets lfm3:1.7b-uncensored-ad",
                      _data.get("model") == "lfm3:1.7b-uncensored-ad")
                check("seeded profile carries expected num_ctx & jinja/reasoning defaults",
                      _data.get("num_ctx") == 32768
                      and _data.get("jinja") is True
                      and _data.get("reasoning") == "on"
                      and (_data.get("sampling") or {}).get("thinking", {}).get("temperature") == 0.7)
                _data["num_ctx"] = 65536
                _mr.save_profile("lfm3:1.7b-uncensored-ad", _data)
                _second = fm._seed_spec_default_profile(_lfm_u)
                check("re-seeding never overwrites an existing user profile",
                      _second is None and _mr.get_profile("lfm3:1.7b-uncensored-ad").get("num_ctx") == 65536)
    finally:
        _mr._MODELS_DIR = _orig_models_dir
        _mr.refresh()

# ── Hermes & redundant sharp-q4/non-MTP Qwen3.6 removed from catalog ──────
check("hermes3.6:35b-a3b-uncensored-genesis-apex-mini removed from installer catalog",
      "hermes3.6:35b-a3b-uncensored-genesis-apex-mini" not in specs)
check("minicpm5:2b-sharp-q4 removed from installer catalog",
      "minicpm5:2b-sharp-q4" not in specs)
check("qwen3.6:35b-a3b-ud consolidated to qwen3.6:35b-a3b-mtp in installer catalog",
      "qwen3.6:35b-a3b-ud" not in specs and "qwen3.6:35b-a3b-mtp" in specs)

# ── TwIL-8B & Air-26B-A4B: removed from downloader, shipped profiles preserved ──
twil_prof_p = ROOT / "model_configs" / "models" / "twil_8b.json"
check("twil shipped profile preserved for existing GGUFs", twil_prof_p.exists())
if twil_prof_p.exists():
    import json as _json_tw
    tp = _json_tw.loads(twil_prof_p.read_text(encoding="utf-8"))
    check("twil profile targets twil:8b", tp.get("model") == "twil:8b")

air_prof_p = ROOT / "model_configs" / "models" / "air_26b-a4b.json"
check("air shipped profile preserved for existing GGUFs", air_prof_p.exists())
if air_prof_p.exists():
    import json as _json_air
    ap = _json_air.loads(air_prof_p.read_text(encoding="utf-8"))
    check("air profile targets air:26b-a4b", ap.get("model") == "air:26b-a4b")
from backend.llama_config import is_moe_model, moe_kv_cache_types
from backend.llama_models import _parse_gguf_filename
from backend.llama_vram_table import moe_cfg_for
check("air:26b-a4b is recognized as MoE with 26 calibrated experts & q4_0 KV",
      is_moe_model("air:26b-a4b")
      and moe_kv_cache_types("air:26b-a4b") == "q4_0"
      and (moe_cfg_for("air:26b-a4b") or {}).get("calibrated_n_cpu_moe") == 26)
check("_parse_gguf_filename maps TwIL & Air GGUFs cleanly",
      "twil:8b" in _parse_gguf_filename("TwIL-8B-Q4_K_M-balanced.gguf")
      and _parse_gguf_filename("Air-26B-A4B.gguf")[0] == "air:26b-a4b")

# ── Qwen3.6 35B-A3B MTP + sharp Jinja template ────────────────────────────
q36_mtp = specs.get("qwen3.6:35b-a3b-mtp")
check("qwen3.6:35b-a3b-mtp is in the catalog", q36_mtp is not None)
if q36_mtp:
    check("qwen3.6:35b-a3b-mtp repo pinned to unsloth/Qwen3.6-35B-A3B-MTP-GGUF",
          q36_mtp["repo"] == "unsloth/Qwen3.6-35B-A3B-MTP-GGUF", f"({q36_mtp['repo']})")
    check("qwen3.6:35b-a3b-mtp sets unique file_dest & mmproj_dest",
          q36_mtp.get("file_dest") == "Qwen3.6-35B-A3B-MTP-UD-IQ4_XS.gguf"
          and q36_mtp.get("mmproj_dest") == "mmproj-qwen3.6-35b-a3b-mtp-f16.gguf",
          f"({q36_mtp.get('file_dest')}, {q36_mtp.get('mmproj_dest')})")

    import json as _json_q36
    import tempfile as _tempfile_q36

    for _pname in (
        "qwen3.6_35b-a3b-ud.json",
        "qwen3.6_35b-a3b-mtp.json",
    ):
        _pp = ROOT / "model_configs" / "models" / _pname
        check(f"{_pname} exists and pins chat_template_sharp_v22.5.0.jinja",
              _pp.exists() and _json_q36.loads(_pp.read_text(encoding="utf-8")).get("chat_template")
              == "chat_template_sharp_v22.5.0.jinja")

    _ud_prof = _json_q36.loads((ROOT / "model_configs" / "models" / "qwen3.6_35b-a3b-ud.json").read_text(encoding="utf-8"))
    _mtp_prof = _json_q36.loads((ROOT / "model_configs" / "models" / "qwen3.6_35b-a3b-mtp.json").read_text(encoding="utf-8"))
    check("qwen3.6_35b-a3b-mtp.json enables mtp + 40 CPU experts + 2560 cache (0.95 share) + ubatch 1024",
          _mtp_prof.get("mtp") is True
          and int(_mtp_prof.get("moe_cpu_experts") or 0) == 40
          and int(_mtp_prof.get("moe_cache_mib") or 0) == 2560
          and float(_mtp_prof.get("moe_cache_cpu_share") or 0.0) == 0.95
          and int(_mtp_prof.get("ubatch") or 0) == 1024)
    check("qwen3.6_35b-a3b-ud.json keeps mtp disabled",
          _ud_prof.get("mtp") is False)

    with _tempfile_q36.TemporaryDirectory() as _tmp_q36:
        _mdir = Path(_tmp_q36)
        _f_mtp = _mdir / "Qwen3.6-35B-A3B-MTP-UD-IQ4_XS.gguf"
        _f_mtp.write_bytes(b"mtp")
        (_mdir / "model_configs").mkdir(exist_ok=True)
        _out = _mdir / "models.json"
        _orig_fm_root = fm.ROOT
        fm.ROOT = _mdir
        try:
            fm.write_models_json(_mdir, out=_out)
        finally:
            fm.ROOT = _orig_fm_root
        _mj = _json_q36.loads(_out.read_text(encoding="utf-8"))
        check("Qwen3.6 Unsloth MTP registers cleanly",
              Path(_mj.get("qwen3.6:35b-a3b-mtp", "")).name == _f_mtp.name,
              f"({_mj})")

# ── Inkling-2-Mini GSQ-RCO-Q2_K_XL (optional Tier-4 Looped MoE + Vision) ───
ink = specs.get("inkling-2-mini")
check("inkling-2-mini is in the catalog as optional upgrade",
      ink is not None and "inkling-2-mini" not in fm.ESSENTIAL_KEYS)
if ink:
    check("inkling-2-mini repo pinned to ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF",
          ink["repo"] == "ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF", f"({ink['repo']})")
    check("inkling-2-mini file_regex matches GSQ-RCO-Q2_K_XL and rejects other variants",
          any(re.match(p, "Inkling-2-Mini-GSQ-RCO-Q2_K_XL.gguf") for p in ink["file_regex"])
          and not any(re.match(p, "Inkling-2-Mini-GSQ-RCO-IQ3_S.gguf") for p in ink["file_regex"])
          and not any(re.match(p, "Inkling-2-Mini-GSQ-RCO-IQ3_XXS.gguf") for p in ink["file_regex"])
          and not any(re.match(p, "Inkling-2-Mini-GSQ-RCO-IQ2_S.gguf") for p in ink["file_regex"])
          and not any(re.match(p, "dspark-Inkling-2-Mini-Q8_0.gguf") for p in ink["file_regex"]))
    check("inkling-2-mini mmproj matches BF16/F16 with unique dest and ships no DSpark sidecar yet",
          any(re.match(p, "mmproj-Inkling-2-Mini-BF16.gguf") for p in ink["mmproj_regex"])
          and any(re.match(p, "mmproj-F16.gguf") for p in ink["mmproj_regex"])
          and ink.get("mmproj_dest") == "mmproj-Inkling-2-Mini-F16.gguf"
          and not ink.get("sidecar"))

    import json as _json_ink
    import tempfile as _tempfile_ink
    _ink_prof_p = ROOT / "model_configs" / "models" / "inkling-2-mini.json"
    check("inkling-2-mini profile exists with looped-MoE & projector settings",
          _ink_prof_p.exists())
    if _ink_prof_p.exists():
        _ip = _json_ink.loads(_ink_prof_p.read_text(encoding="utf-8"))
        check("inkling-2-mini profile sets ncmoe=15, ubatch=512, load_mode=none, q4_0 KV & mmproj",
              _ip.get("model") == "inkling-2-mini"
              and int(_ip.get("moe_cpu_experts") or 0) == 15
              and int(_ip.get("ubatch") or 0) == 512
              and _ip.get("load_mode") == "none"
              and _ip.get("kv_cache_type") == "q4_0"
              and _ip.get("mmproj_filename") == "mmproj-Inkling-2-Mini-F16.gguf")

    with _tempfile_ink.TemporaryDirectory() as _tmp_ink:
        _mdir_i = Path(_tmp_ink)
        _f_ink = _mdir_i / "Inkling-2-Mini-GSQ-RCO-Q2_K_XL.gguf"
        _f_mm = _mdir_i / "mmproj-Inkling-2-Mini-F16.gguf"
        _f_ink.write_bytes(b"inkling")
        _f_mm.write_bytes(b"mmproj")
        (_mdir_i / "model_configs").mkdir(exist_ok=True)
        _out_i = _mdir_i / "models.json"
        _orig_fm_root_i = fm.ROOT
        fm.ROOT = _mdir_i
        try:
            fm.write_models_json(_mdir_i, out=_out_i)
        finally:
            fm.ROOT = _orig_fm_root_i
        _mj_i = _json_ink.loads(_out_i.read_text(encoding="utf-8"))
        check("write_models_json registers inkling-2-mini + inkling-2-mini_mmproj",
              Path(_mj_i.get("inkling-2-mini", "")).name == _f_ink.name
              and Path(_mj_i.get("inkling-2-mini_mmproj", "")).name == _f_mm.name,
              f"({_mj_i})")

        import backend.llama_models as _lm_i
        _f_ink.write_bytes(b"\x00" * (1024 * 1024 + 4096))
        _orig_lm_dirs = (_lm_i.MODELS_DIR, _lm_i._MODELS_JSON, _lm_i._index_cache,
                         _lm_i._index_ts, _lm_i._index_stamp, _lm_i._names_cache,
                         _lm_i._names_cache_ts, _lm_i._filename_tag_map)
        _lm_i.MODELS_DIR = _mdir_i
        _lm_i._MODELS_JSON = _out_i
        _lm_i._index_cache = None
        _lm_i._names_cache = None
        _lm_i._filename_tag_map = None
        try:
            _res_canon = _lm_i.resolve_model_path("inkling-2-mini")
            _res_alias = _lm_i.resolve_model_path("inkling-2-mini-gsq-rco")
            _avail = _lm_i.list_available_models(force_refresh=True)
            check("llama_models resolves both inkling-2-mini and inkling-2-mini-gsq-rco without duplicates",
                  _res_canon == _f_ink and _res_alias == _f_ink
                  and "inkling-2-mini" in _avail and "inkling-2-mini-gsq-rco" not in _avail,
                  f"(canon={_res_canon}, alias={_res_alias}, avail={_avail})")
        finally:
            (_lm_i.MODELS_DIR, _lm_i._MODELS_JSON, _lm_i._index_cache,
             _lm_i._index_ts, _lm_i._index_stamp, _lm_i._names_cache,
             _lm_i._names_cache_ts, _lm_i._filename_tag_map) = _orig_lm_dirs

    with _tempfile_ink.TemporaryDirectory() as _tmp_ink_ud:
        _mdir_u = Path(_tmp_ink_ud)
        _f_ud = _mdir_u / "Inkling-2-Mini-UD-IQ3_XXS.gguf"
        _f_ud.write_bytes(b"\x00" * (1024 * 1024 + 4096))
        _orig_lm_dirs_u = (_lm_i.MODELS_DIR, _lm_i._MODELS_JSON, _lm_i._index_cache,
                           _lm_i._index_ts, _lm_i._index_stamp, _lm_i._names_cache,
                           _lm_i._names_cache_ts, _lm_i._filename_tag_map)
        _lm_i.MODELS_DIR = _mdir_u
        _lm_i._MODELS_JSON = _mdir_u / "missing_models.json"
        _lm_i._index_cache = None
        _lm_i._names_cache = None
        _lm_i._filename_tag_map = None
        try:
            _res_ud = _lm_i.resolve_model_path("inkling-2-mini")
            check("llama_models still maps legacy UD-IQ3_XXS filename to inkling-2-mini",
                  _res_ud == _f_ud, repr(_res_ud))
        finally:
            (_lm_i.MODELS_DIR, _lm_i._MODELS_JSON, _lm_i._index_cache,
             _lm_i._index_ts, _lm_i._index_stamp, _lm_i._names_cache,
             _lm_i._names_cache_ts, _lm_i._filename_tag_map) = _orig_lm_dirs_u

# ── Qwen4-35B-A3B GSQ-RCO (ISTA-DASLab, n-gram split + Vision mmproj) ──────
q4 = specs.get("qwen4:35b-a3b")
check("qwen4:35b-a3b is in the catalog as optional upgrade",
      q4 is not None and "qwen4:35b-a3b" not in fm.ESSENTIAL_KEYS)
if q4:
    check("qwen4:35b-a3b repo pinned to ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF",
          q4["repo"] == "ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF", f"({q4['repo']})")
    check("qwen4:35b-a3b file_regex matches GSQ-RCO IQ3_XXS shard 1 and rejects shard 2 / other quants",
          any(re.match(p, "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf") for p in q4["file_regex"])
          and not any(re.match(p, "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00002-of-00002.gguf") for p in q4["file_regex"])
          and not any(re.match(p, "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf") for p in q4["file_regex"]))
    check("qwen4:35b-a3b mmproj matches ISTA BF16 with unique dest mmproj-Qwen4-35B-A3B-BF16.gguf",
          any(re.match(p, "mmproj-Qwen4-35B-A3B-BF16.gguf") for p in q4["mmproj_regex"])
          and q4.get("mmproj_dest") == "mmproj-Qwen4-35B-A3B-BF16.gguf")
    _sc_q4 = (q4.get("sidecar") or [{}])[0]
    check("qwen4:35b-a3b ships the n-gram table as required renamed shard 2",
          str(_sc_q4.get("path", "")).endswith("ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf")
          and _sc_q4.get("dest_name") == "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00002-of-00002.gguf"
          and _sc_q4.get("required") is True,
          repr(_sc_q4))
    _fake_q4_tree = [
        {"type": "file", "path": "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf", "size": 15537914144},
        {"type": "file", "path": "ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf", "size": 21760487616},
        {"type": "file", "path": "mmproj-Qwen4-35B-A3B-BF16.gguf", "size": 902822048},
    ]
    _picked_q4 = fm.pick_file(_fake_q4_tree, q4["file_regex"], exclude_mmproj=True)
    _shards_q4 = fm.collect_split_shards(_fake_q4_tree, _picked_q4) if _picked_q4 else []
    check("collect_split_shards keeps the single ISTA model file (n-gram is a sidecar)",
          len(_shards_q4) == 1
          and _shards_q4[0]["path"].endswith("IQ3_XXS-00001-of-00002.gguf"),
          repr(_shards_q4))
    import json as _json_q4
    import tempfile as _tempfile_q4
    with _tempfile_q4.TemporaryDirectory() as _tmp_q4:
        _mdir_q4 = Path(_tmp_q4)
        _s1 = _mdir_q4 / "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf"
        _s2 = _mdir_q4 / "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00002-of-00002.gguf"
        _mm_q4 = _mdir_q4 / "mmproj-Qwen4-35B-A3B-BF16.gguf"
        _s1.write_bytes(b"q4s1")
        _s2.write_bytes(b"q4s2")
        _mm_q4.write_bytes(b"mmq4")
        (_mdir_q4 / "model_configs").mkdir(exist_ok=True)
        _out_q4 = _mdir_q4 / "models.json"
        _orig_fm_root_q4 = fm.ROOT
        fm.ROOT = _mdir_q4
        try:
            fm.write_models_json(_mdir_q4, out=_out_q4)
        finally:
            fm.ROOT = _orig_fm_root_q4
        _mj_q4 = _json_q4.loads(_out_q4.read_text(encoding="utf-8"))
        check("write_models_json registers only the model file as qwen4:35b-a3b + qwen4_mmproj",
              Path(_mj_q4.get("qwen4:35b-a3b", "")).name == _s1.name
              and Path(_mj_q4.get("qwen4_mmproj", "")).name == _mm_q4.name
              and not any(Path(v).name == _s2.name for v in _mj_q4.values()),
              f"({_mj_q4})")

# ── Swift, a finetune of the same model, next to the normal one ─────────────
swift, SWIFT, SWIFT_FILE = specs.get("qwen4:35b-a3b-swift"), "qwen4:35b-a3b-swift", "Swift-Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf"
check("Swift Qwen4 is in the catalog as optional upgrade", swift is not None and SWIFT not in fm.ESSENTIAL_KEYS)
if swift and q4:
    from backend import llama_models as _lm_sw
    from model_configs import models_registry as _mr_sw
    check("each file belongs to one of the two only",
          fm._spec_matches_file(swift, Path(SWIFT_FILE)) and not fm._spec_matches_file(q4, Path(SWIFT_FILE))
          and not fm._spec_matches_file(swift, Path("Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf")))
    check("Swift gets the profile of the normal model", _mr_sw.get_profile(SWIFT) == _mr_sw.get_profile("qwen4:35b-a3b"))
    with _tempfile_q4.TemporaryDirectory() as _tmp_sw, mock.patch.object(fm, "ROOT", Path(_tmp_sw)):
        for _name in (SWIFT_FILE, _s1.name, _mm_q4.name):
            (Path(_tmp_sw) / _name).write_bytes(b"x")
        fm.write_models_json(Path(_tmp_sw), out=Path(_tmp_sw) / "models.json")
        _mj_sw = _json_q4.loads((Path(_tmp_sw) / "models.json").read_text(encoding="utf-8"))
    check("both are registered next to each other", Path(_mj_sw.get(SWIFT, "")).name == SWIFT_FILE
          and Path(_mj_sw.get("qwen4:35b-a3b", "")).name == _s1.name, str(_mj_sw))
    check("a file copied in by hand gets the same name", _lm_sw._BUILTIN_FILENAME_TAGS.get(SWIFT_FILE.lower()) == SWIFT)

sys.exit(h.finish("model_catalog"))
