# HiveMind — Local Multi-Agent AI Coding Assistant


from __future__ import annotations
import copy
import json
import math
import os
import re
import logging
import threading
import time
from datetime import datetime as _dt
from pathlib import Path

_logger = logging.getLogger("hivemind.settings")

SETTINGS_FILE      = Path(__file__).parent / "settings.json"
PRESETS_FILE       = Path(__file__).parent / "presets.json"
CUSTOM_PROMPTS_DIR = Path(__file__).parent / "custom_prompts"

# DEFAULTS SPLIT (2026-11-05): DEFAULT_SETTINGS/DEFAULT_AGENT_CFG moved to
# settings_defaults.py (pure data, no I/O) — re-exported here so every
# existing `from settings import DEFAULT_SETTINGS` keeps working.
from settings_defaults import DEFAULT_SETTINGS, DEFAULT_AGENT_CFG, OLD_AGENT_MAX_TOKENS  # noqa: F401,E402


# ── Defaults ─────────────────────────────────────────────────────────────────
# Recommended models (setup_models.bat / fetch_models.py) as defaults — they
# are the models the installer downloads.
# CODER-TEMP (2026-08-31): higher than for Refiner/Critic — creative coding.



DEFAULT_PRESETS = {}

# ── Load / Save ───────────────────────────────────────────────────────────────

_load_cache_key: tuple | None = None
_load_cache_data: dict | None = None

# FORENSICS-WATERMARK (2026-10-25): (mtime_ns, size) of settings.json at the
# last read/write by THIS process. save_settings warns when the on-disk file
# changed in between — the live 2026-10-24/25 revert case (llama_mlock /
# duo_test_feedback_chunk) was unprovable because saves were silent.
_last_sync_stat: tuple | None = None
_settings_write_lock = threading.RLock()


def load_settings(*, strict: bool = False) -> dict:
    """Cached based on mtime.

    Avoids per-call disk read + JSON parse + ~60-line migration
    (which e.g. used to run per run_bash/run_python spawn via tools/sandbox.enabled()
    and is executed there). Each reader gets a flat copy so that
    mutations of the returned dict do not corrupt the cache. save_settings()
    changes the file

    When strict=True, bypasses the in-memory cache and propagates disk/parse
    failures (after brief retries on transient OSError/PermissionError) instead
    of falling back to DEFAULT_SETTINGS.
    """
    global _load_cache_key, _load_cache_data, _last_sync_stat
    with _settings_write_lock:
        _key = None
        try:
            _st = SETTINGS_FILE.stat()
            _key = (_st.st_mtime_ns, _st.st_size)
        except Exception:
            _key = None
        _last_sync_stat = _key
        if not strict and _key is not None and _key == _load_cache_key and _load_cache_data is not None:
            return copy.deepcopy(_load_cache_data)
        try:
            data = _load_settings_from_disk(strict=strict)
        except OSError as _io_err:
            if strict:
                raise
            # In use right now: go on with the last good state (or the
            # defaults) and do not cache it, the next call reads again.
            _logger.warning("[settings] settings.json is not readable right now: %s", _io_err)
            return copy.deepcopy(_load_cache_data if _load_cache_data is not None else DEFAULT_SETTINGS)
        if _key is not None:
            _load_cache_key = _key
            _load_cache_data = copy.deepcopy(data)
        elif strict:
            _load_cache_key = None
            _load_cache_data = None
        return data


def load_settings_at_start(wait_s: float = 10.0) -> dict:
    """The settings the server works with, and writes back, until it stops.

    A file that is locked right now (backup, virus scanner, cloud sync) must
    not turn into the defaults: the next save would replace the real ones."""
    end = time.monotonic() + wait_s
    while True:
        try:
            return load_settings(strict=True)
        except OSError as exc:
            if time.monotonic() >= end:
                raise SystemExit(f"settings.json is locked by another program ({exc}). "
                                 "Close that program and start HiveMind again.") from exc
            time.sleep(0.25)
        except (ValueError, TypeError, AttributeError, KeyError):
            return load_settings()  # damaged: save_settings() keeps a copy first


def wrong_type(key: str, value) -> str:
    """What is wrong with the type of a settings value, or "".

    None is accepted only for keys whose default is None (and unknown keys).
    Numbers may arrive as text (finite integers for int keys, finite numbers
    for float keys), and a key that ships as "auto"/"on"/"off" may also hold
    a number or a switch."""
    default = DEFAULT_SETTINGS.get(key)
    if default is None:
        return ""
    if value is None:
        return f"{key} must be of type {type(default).__name__}"
    if default in ("auto", "on", "off"):
        ok = (isinstance(value, (bool, int, float, str))
              and not (isinstance(value, float) and not math.isfinite(value)))
    elif isinstance(default, bool):
        ok = isinstance(value, bool)
    elif isinstance(default, (str, list, dict)):
        ok = isinstance(value, type(default))
    elif isinstance(default, (int, float)):
        if isinstance(value, bool):
            ok = False
        elif isinstance(value, (int, float)):
            ok = math.isfinite(value)
        elif isinstance(value, str):
            s = value.strip()
            if not s:
                ok = False
            elif isinstance(default, int):
                ok = bool(re.fullmatch(r"[+-]?\d+", s))
            else:
                try:
                    ok = math.isfinite(float(s))
                except ValueError:
                    ok = False
        else:
            ok = False
    else:
        ok = isinstance(value, type(default))
    return "" if ok else f"{key} must be of type {type(default).__name__}"


def normalize_chunk_dependents(s: dict) -> bool:
    """Clear chunk-dependent flags when their prerequisite is off (in place).

    TEST-CHUNK-INVARIANT (2026-12-09): per-chunk tests and per-chunk thinking
    only exist while chunking runs, and chunking needs the planner. Old
    settings/presets could carry ``duo_test_feedback_chunk=true`` with
    ``duo_chunking=false``; the coder then kept running the chunk auto-test
    while the UI showed the toggle off ("tests are off" but run_tests ran).
    Returns True when something was changed.
    """
    changed = False
    if not bool(s.get("duo_planner_enabled", False)) and bool(s.get("duo_chunking", False)):
        s["duo_chunking"] = False
        changed = True
    if not bool(s.get("duo_chunking", False)):
        for _k in ("duo_test_feedback_chunk", "duo_thinking_per_chunk"):
            if bool(s.get(_k, False)):
                s[_k] = False
                changed = True
    return changed


def _load_settings_from_disk(*, strict: bool = False) -> dict:
    if SETTINGS_FILE.exists():
        _max_attempts = 4
        for _attempt in range(_max_attempts):
            try:
                # utf-8-sig: Windows editors may add a BOM
                data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict):
                    raise ValueError(
                        f"settings.json must contain a JSON object, got {type(data).__name__}"
                    )
                if "image_forces_pipeline" in data and "image_desc_full_pipeline" not in data:
                    data["image_desc_full_pipeline"] = data.pop("image_forces_pipeline")
                data.pop("duo_important_task_default", None)
                for _dead_key in ("duo_agentic_post_review_enabled",
                                  "duo_agentic_post_review_max_tokens",
                                  "duo_agentic_post_review_context_injection"):
                    data.pop(_dead_key, None)
                # MIGRATION (presets re-enabled 2026-09-02): `active_preset` persists
                # so the UI can highlight the loaded preset; the removed runtime
                # override keys (duo presets/runtime-profile) stay stripped.
                for _dead_preset_key in ("duo_use_presets",
                                         "duo_use_preset_models",
                                         "duo_runtime_profile_lock_override"):
                    data.pop(_dead_preset_key, None)
                # MIGRATION (0.99.2): duo_planner_content_tokens -> duo_planner_max_tokens.
                _old_cap = data.get("duo_planner_content_tokens")
                if "duo_planner_max_tokens" not in data:
                    if _old_cap is not None:
                        try:
                            _old_cap_i = int(_old_cap)
                        except (TypeError, ValueError):
                            _old_cap_i = 0
                        data["duo_planner_max_tokens"] = _old_cap_i if _old_cap_i > 0 else DEFAULT_SETTINGS["duo_planner_max_tokens"]
                    else:
                        data["duo_planner_max_tokens"] = DEFAULT_SETTINGS["duo_planner_max_tokens"]
                data.pop("duo_planner_content_tokens", None)
                _xa = data.get("exploration_agent")
                if isinstance(_xa, dict) and _xa.get("enabled") and not (_xa.get("model") or "").strip():
                    _xa["model"] = DEFAULT_SETTINGS["exploration_agent"]["model"]
                # if data.get("disable_thinking_in_planner") is True:
                #     data["disable_thinking_in_planner"] = False
                _tbc = data.get("_thinking_before_chunking")
                if isinstance(_tbc, bool) and data.get("duo_chunking"):
                    data["duo_agentic_thinking"] = _tbc
                if data.get("duo_parallel_preexplore") == "auto":
                    data["duo_parallel_preexplore"] = True
                # MIGRATION (1.6.2): drop legacy pinned "bing,duckduckgo" + "all" defaults
                # so upgraded installs use healthy SearXNG engines instead of Bing-only spam.
                if str(data.get("searxng_engines") or "").strip().lower() in ("bing,duckduckgo", "bing, duckduckgo"):
                    data["searxng_engines"] = DEFAULT_SETTINGS["searxng_engines"]
                    if str(data.get("searxng_language") or "").strip().lower() == "all":
                        data["searxng_language"] = DEFAULT_SETTINGS["searxng_language"]
                for _ws_key in ("searxng_engines", "searxng_language"):
                    _ws_val = data.get(_ws_key)
                    if _ws_val is not None and not str(_ws_val).strip():
                        data[_ws_key] = ""
                data.pop("pre_explore_parallel", None)
                # STALE-KEYS (2026-10-31, audit): keys from older UI/preset
                # exports with no production reader. OUT of DEFAULT_SETTINGS and
                # dropped on load so they cannot round-trip forever.
                for _stale_key in (
                        "automap_code_duo_enabled", "automap_duo_pre_explore",
                        "automap_duo_parallel_preexplore",
                        "automap_pipeline_websearch_enabled",
                        "duo_distilled_executor", "startup_preload_analyst",
                        "startup_preload_coder", "startup_preload_judge_in_agentic",
                        "searxng_enabled", "tool_profile", "budget_schema_budget",
                        "budget_tool_result_cap", "judge_bias",
                        "duo_candidate_models", "plan_tracker_classifier",
                        "duo_planner_separate_effort",
                        "git_branch",
                        "max_concurrent_models", "allow_cpu_offload",
                        "warn_on_cpu_offload", "max_model_size_gb",
                        "prefer_smaller_models",
                        "duo_websearch_timeout_fast_seconds",
                        "duo_websearch_timeout_critical_seconds",
                        "chat_rewind_enabled"):
                    data.pop(_stale_key, None)
                # MIGRATION: duo_test_feedback → new split toggles (chunk/final)
                _legacy_tf = data.get("duo_test_feedback") if "duo_test_feedback" in data else None
                if "duo_test_feedback_chunk" not in data and _legacy_tf is not None:
                    data["duo_test_feedback_chunk"] = bool(_legacy_tf)
                if "duo_test_feedback_final" not in data and _legacy_tf is not None:
                    data["duo_test_feedback_final"] = bool(_legacy_tf)
                # duo_planner_model persists across restarts. (The forced None here
                # wiped a user/preset-selected planner model on every reload —
                # live: preset "1" Loaded hermes as planner model, after a restart
                # the planner silently fell back to the coder model.)
                if "duo_planner_model" not in data:
                    data["duo_planner_model"] = None
                # MIGRATION: moe_cpu_experts int (globaler Override) -> dict (per-Model)
                if not isinstance(data.get("moe_cpu_experts"), dict):
                    data["moe_cpu_experts"] = {}
                for k, v in DEFAULT_SETTINGS.items():
                    if k in data and (_bad := wrong_type(k, data[k])):
                        _logger.warning("[settings] %s - the default is used", _bad)
                        del data[k]
                    if k not in data:
                        data[k] = copy.deepcopy(v)
                # Fix: merge individual agent keys from DEFAULT_AGENT_CFG.
                if not isinstance(data.get("agents"), dict):
                    data["agents"] = {}
                _sa = data["agents"]
                for _ak, _av in DEFAULT_AGENT_CFG.items():
                    if _ak not in _sa:
                        _sa[_ak] = copy.deepcopy(_av)
                # MIGRATION (1.8.1 v2): answer budgets that are still an old default
                # (including installs whose v1 flag was set before safe_profile_matrix
                # stopped clobbering budgets) move up once.
                if not data.get("_agent_budgets_v2_raised"):
                    for _ak, _old_vals in OLD_AGENT_MAX_TOKENS.items():
                        _acfg = _sa.get(_ak)
                        _olds = _old_vals if isinstance(_old_vals, (tuple, list, set)) else (_old_vals,)
                        _target_mt = (DEFAULT_AGENT_CFG.get(_ak) or {}).get(
                            "max_tokens", 2048 if _ak == "vision" else None
                        )
                        if isinstance(_acfg, dict) and _target_mt and _acfg.get("max_tokens") in _olds:
                            _acfg["max_tokens"] = _target_mt
                    data["_agent_budgets_raised"] = True
                    data["_agent_budgets_v2_raised"] = True
                # MIGRATION (2026-12-21): the old default 40 ended long runs, move up once
                if not data.get("_max_compressions_raised"):
                    if data.get("duo_max_compressions") == 40:
                        data["duo_max_compressions"] = DEFAULT_SETTINGS["duo_max_compressions"]
                    data["_max_compressions_raised"] = True
                for _ak, _av in DEFAULT_AGENT_CFG.items():
                    if _ak in _sa and isinstance(_sa[_ak], dict):
                        _sa[_ak].setdefault("model", _av.get("model", ""))
                        _sa[_ak].setdefault("temperature", _av.get("temperature", 0.3))
                        _sa[_ak].setdefault("max_tokens", _av.get("max_tokens", 400))
                        _sa[_ak].setdefault("thinking", _av.get("thinking", False))
                        _sa[_ak].setdefault("thinking_budget", _av.get("thinking_budget", 0))
                _usc = data.get("agents_user_sampling_choice")
                if isinstance(_usc, dict):
                    for _rk, _rvals in list(_usc.items()):
                        if isinstance(_rvals, list) and "temperature" in _rvals:
                            _rcfg = _sa.get(_rk)
                            if isinstance(_rcfg, dict) and _rcfg.get("temperature") is None:
                                _rvals[:] = [x for x in _rvals if x != "temperature"]
                                if not _rvals:
                                    _usc.pop(_rk, None)
                # TEST-CHUNK-INVARIANT: repair old chunk-dependent pairs on load
                # (the persisted true is what kept forcing chunk auto-tests).
                if normalize_chunk_dependents(data):
                    _logger.info(
                        "[settings] normalized chunk-dependent flags: chunking=%s "
                        "chunk_test=%s thinking_per_chunk=%s",
                        bool(data.get("duo_chunking")),
                        bool(data.get("duo_test_feedback_chunk")),
                        bool(data.get("duo_thinking_per_chunk")),
                    )
                return data
            except (PermissionError, OSError) as _io_err:
                if _attempt + 1 == _max_attempts:
                    raise
                _logger.debug("[settings] settings.json busy, retrying: %s", _io_err)
                time.sleep(0.02 * (_attempt + 1))
            except Exception as _parse_err:
                if strict:
                    raise
                _logger.warning("[settings] failed to parse settings.json: %s", _parse_err)
                break
    _defaults = copy.deepcopy(DEFAULT_SETTINGS)
    normalize_chunk_dependents(_defaults)
    return _defaults


def _now_iso() -> str:
    return _dt.now().astimezone().isoformat(timespec="seconds")


def save_settings(settings: dict, *, saved_at: str | None = None):
    """Persist the settings dict atomically.

    saved_at: explicit stamp for callers that must keep two keys in lockstep
    (the preset load writes preset_applied_at == settings_saved_at, so the
    autoload guard sees "applied at the latest save", not "one write older").

    FOREIGN-WRITE GUARD (2026-10-25): if the on-disk file changed since this
    process last read/saved it, that is a writer outside this process (hand
    edit, another install) - say so in the log before overwriting it with the
    in-memory state. Detection only; the save itself always proceeds.

    Callers that change a key must use mutate_settings() instead: this function
    writes the dict it is given and cannot see a change made after its read.
    """
    global _last_sync_stat
    with _settings_write_lock:
        _pre_stat = None
        try:
            _st = SETTINGS_FILE.stat()
            _pre_stat = (_st.st_mtime_ns, _st.st_size)
        except OSError:
            _pre_stat = None
        if (_pre_stat is not None and _last_sync_stat is not None
                and _pre_stat != _last_sync_stat):
            _logger.warning(
                "[settings] foreign write detected: on-disk %s != last sync %s - "
                "overwriting with the in-memory state. If a hand edit just "
                "disappeared, this line is why.", _pre_stat, _last_sync_stat)
        _write_settings_unlocked(settings, saved_at=saved_at)


def is_settings_file_corrupt(path: Path | None = None) -> bool:
    """Return True when `settings.json` exists on disk but fails strict JSON dict parsing."""
    target = path if path is not None else SETTINGS_FILE
    if not target.exists():
        return False
    try:
        raw = target.read_text(encoding="utf-8-sig")
        parsed = json.loads(raw)
        return not isinstance(parsed, dict)
    except OSError as exc:
        _logger.warning("[settings] could not read %s during corruption check: %s", target.name, exc)
        return False
    except (ValueError, UnicodeDecodeError):
        return True


def _backup_corrupt_settings_unlocked() -> Path | None:
    """Preserve any unparseable `SETTINGS_FILE` as `settings.json.corrupt-*` before overwriting."""
    if not is_settings_file_corrupt(SETTINGS_FILE):
        return None
    stamp = _dt.now().strftime("%Y%m%d-%H%M%S")
    backup = SETTINGS_FILE.with_name(f"{SETTINGS_FILE.name}.corrupt-{stamp}")
    suffix = 1
    while backup.exists():
        backup = SETTINGS_FILE.with_name(f"{SETTINGS_FILE.name}.corrupt-{stamp}-{suffix}")
        suffix += 1
    try:
        backup.write_bytes(SETTINGS_FILE.read_bytes())
        _logger.error(
            "[settings] CORRUPT %s backed up to %s before overwrite",
            SETTINGS_FILE.name, backup.name,
        )
        return backup
    except OSError as exc:
        _logger.error(
            "[settings] failed to back up corrupt %s to %s: %s",
            SETTINGS_FILE.name, backup.name, exc,
        )
        return None


def _write_settings_unlocked(settings: dict, *, saved_at: str | None = None) -> None:
    """One atomic write. Callers hold _settings_write_lock."""
    global _last_sync_stat, _load_cache_key, _load_cache_data
    _backup_corrupt_settings_unlocked()
    settings["settings_saved_at"] = saved_at or _now_iso()
    _data = json.dumps(settings, ensure_ascii=False, indent=2)
    # PID in the name: two processes can carry the same thread id, and two
    # writers sharing one temp file can interleave into invalid JSON.
    # Replacement can lose a race against a foreign cleaner or a second writer
    # in the same process; one retry with a fresh name is enough and keeps the
    # write atomic.
    for _attempt in range(2):
        _tmp = SETTINGS_FILE.with_name(
            f".settings_{os.getpid()}_{threading.get_ident()}_{_attempt}.tmp")
        try:
            with open(_tmp, "w", encoding="utf-8") as _fh:
                _fh.write(_data)
                _fh.flush()
                try:
                    os.fsync(_fh.fileno())   # data before the atomic replace
                except OSError as _fs_err:
                    _logger.warning("[settings] fsync failed (%s) - continuing",
                                    _fs_err)
            _tmp.replace(SETTINGS_FILE)      # atomar, OS-Garantie
            _load_cache_key = None
            _load_cache_data = None
            break
        except PermissionError:
            if _attempt:
                raise
        finally:
            # a failed write must not leave .settings_*.tmp behind
            if _tmp.exists():
                try:
                    _tmp.unlink()
                except OSError:
                    pass
    try:
        _st = SETTINGS_FILE.stat()
        _last_sync_stat = (_st.st_mtime_ns, _st.st_size)
    except OSError:
        pass


def mutate_settings(fn):
    """Read, change and write settings as ONE locked step.

    save_settings() is atomic per write, but the read-modify-write around it is
    not: two callers that each load(), set a key and save() lose one key
    (measured: a=111 and b=222 ended as a=0, b=222). Everything that changes
    settings goes through here.

    fn gets the current dict, mutates it and may return a replacement.
    Returns the dict that was written.
    """
    with _settings_write_lock:
        current = load_settings(strict=True)
        result = fn(current)
        data = result if isinstance(result, dict) else current
        _write_settings_unlocked(data)
    return data



# ── Presets (user config snapshots) ──────────────────────────────────────────
def load_presets() -> dict:
    from utils.file import read_json_state
    data = read_json_state(PRESETS_FILE, dict(DEFAULT_PRESETS))
    # PRESET-HYGIENE (2026-10-31, audit): old exports carry the apply
    # bookkeeping; it is skipped on load but stays as stale dust in
    # every re-export.
    for _p in data.values():
        if isinstance(_p, dict):
            for _k in ("active_preset", "settings_saved_at",
                       "preset_applied_at", "git_token",
                       "models_dir", "_registry"):
                _p.pop(_k, None)
    return data


_presets_write_lock = threading.Lock()


def save_presets(presets: dict):
    # ATOMIC-WRITE (2026-10-31, audit): the hardened settings path carries a
    # PID in the temp name and retries once on Windows PermissionError; the
    # preset path had neither, so two processes could interleave.
    _data = json.dumps(presets, ensure_ascii=False, indent=2)
    with _presets_write_lock:
        _tmp = PRESETS_FILE.with_name(
            f".presets_{os.getpid()}_{threading.get_ident()}.tmp")
        try:
            _tmp.write_text(_data, encoding="utf-8")
            try:
                _tmp.replace(PRESETS_FILE)
            except PermissionError:
                time.sleep(0.1)
                _tmp.replace(PRESETS_FILE)
        finally:
            try:
                _tmp.unlink(missing_ok=True)
            except OSError:
                pass


# PRESET-PROMPT-ROLES (2026-11-01): the ONE list of prompt keys a preset can
# really override at runtime, with the base prompt each one falls back to.
# The prompt editor used to build its dropdown from the UI's agent metadata,
# so it offered `intent` (rule-based intent detection - no prompt at all) and
# `duo_critic` (the Duo runner reads duo_critic_code / duo_critic_general),
# while hiding the two real critic keys and duo_synthesizer. Editing a role
# that nothing reads writes a file that is never loaded - a silent no-op.
# `base` is the key in hive_functions.prompts.PROMPTS the role falls back to.
PRESET_PROMPT_ROLES = (
    {"key": "analyst", "label": "Analyst", "base": "analyst",
     "hint": "Pipeline: breaks the problem into components"},
    {"key": "refiner", "label": "Refiner", "base": "refiner",
     "hint": "Pipeline: fixes the constraints the critic found"},
    {"key": "critic", "label": "Critic", "base": "critic",
     "hint": "Pipeline: ERR / MISS / FIX / CONTRA verdict"},
    {"key": "synthesizer", "label": "Synthesizer", "base": "synthesizer",
     "hint": "Pipeline: integrates the roles into the final answer"},
    {"key": "duo_synthesizer", "label": "Duo Synthesizer", "base": "duo_synthesizer",
     "hint": "Agentic runs: the final report"},
    {"key": "direct", "label": "Direct", "base": "direct",
     "hint": "Direct chat answers (simple mode)"},
    {"key": "vision_agent", "label": "Vision Agent", "base": "vision_agent",
     "hint": "Image preprocessing before a run"},
    {"key": "duo_coder", "label": "Duo Coder", "base": "duo_coder",
     "hint": "Agentic coder (tool calls + thinking)"},
    {"key": "duo_critic_code", "label": "Duo Critic (code)", "base": "duo_critic_code",
     "hint": "Critic in code mode (Duo + agentic review)"},
    {"key": "duo_critic_general", "label": "Duo Critic (general)", "base": "duo_critic_general",
     "hint": "Critic in non-code Duo mode"},
)

# LEGACY-KEYS (2026-11-01): the old editor saved the Duo critic under the bare
# key `duo_critic`, which no runner reads. Reading it as a fallback for both
# real critic keys makes those existing edits effective instead of dead; new
# saves always write the specific key.
_PROMPT_READ_ALIASES = {
    "duo_critic_code": ("duo_critic",),
    "duo_critic_general": ("duo_critic",),
}


_UNSAFE_PRESET_CHARS = frozenset('/\\\x00*?[]<>:"|')
_ALL_PROMPT_ROLE_KEYS = frozenset(
    {r["key"] for r in PRESET_PROMPT_ROLES}
    | set(DEFAULT_AGENT_CFG.keys())
    | set(_PROMPT_READ_ALIASES.keys())
    | {alias for aliases in _PROMPT_READ_ALIASES.values() for alias in aliases}
    | {"vision", "vision_agent", "duo_critic"}
)


def _validate_preset_name(preset_name: str) -> str:
    """Validate preset name as a single safe filename segment without traversal or glob chars."""
    if not isinstance(preset_name, str):
        raise ValueError("Preset name must be a string")
    if not preset_name or not preset_name.strip():
        raise ValueError("Preset name must not be empty")
    if len(preset_name) > 128:
        raise ValueError("Preset name is too long")
    if preset_name in (".", "..") or ".." in preset_name:
        raise ValueError("Preset name must not contain '..'")
    if any(ch in _UNSAFE_PRESET_CHARS or ord(ch) < 32 for ch in preset_name):
        raise ValueError("Preset name contains unsafe characters")
    if not preset_name.rstrip(". "):
        raise ValueError("Preset name is invalid")
    if Path(preset_name).name != preset_name:
        raise ValueError("Preset name must be a single filename segment")
    return preset_name


def _validate_agent_key(agent_key: str) -> str:
    """Validate prompt agent key against known prompt roles and pipeline agents."""
    if not isinstance(agent_key, str) or agent_key not in _ALL_PROMPT_ROLE_KEYS:
        raise ValueError(f"Unknown or invalid prompt agent key: {agent_key!r}")
    return agent_key


def _prompt_file_path(preset_name: str, agent_key: str) -> Path:
    """Resolve and verify containment of a custom prompt file in CUSTOM_PROMPTS_DIR."""
    pname = _validate_preset_name(preset_name)
    akey = _validate_agent_key(agent_key)
    prompts_dir = CUSTOM_PROMPTS_DIR.resolve()
    path = (prompts_dir / f"{pname}_{akey}.txt").resolve()
    if path.parent != prompts_dir:
        raise ValueError("Prompt path escapes custom_prompts directory")
    return path


def get_custom_prompt(preset_name: str, agent_key: str) -> str | None:
    path = _prompt_file_path(preset_name, agent_key)
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    for _legacy in _PROMPT_READ_ALIASES.get(agent_key, ()):
        _lp = _prompt_file_path(preset_name, _legacy)
        if _lp.exists():
            return _lp.read_text(encoding="utf-8").strip()
    return None


def save_custom_prompt(preset_name: str, agent_key: str, content: str):
    path = _prompt_file_path(preset_name, agent_key)
    CUSTOM_PROMPTS_DIR.mkdir(exist_ok=True)
    path.write_text(content, encoding="utf-8")


def delete_custom_prompts_for_preset(preset_name: str):
    _validate_preset_name(preset_name)
    if not CUSTOM_PROMPTS_DIR.exists():
        return
    for _ak in _ALL_PROMPT_ROLE_KEYS:
        path = _prompt_file_path(preset_name, _ak)
        if path.exists():
            path.unlink()


def copy_prompts_to_preset(src_preset: str | None, dst_preset: str,
                            agent_keys: list[str], base_prompts: dict):
    _validate_preset_name(dst_preset)
    if src_preset:
        _validate_preset_name(src_preset)
    for key in agent_keys:
        _validate_agent_key(key)
        src_content = get_custom_prompt(src_preset, key) if src_preset else None
        content = src_content or base_prompts.get(key, "")
        if content:
            save_custom_prompt(dst_preset, key, content)
