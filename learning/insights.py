"""Insight extractor and skill distillation that run after a completed Code run."""
from __future__ import annotations

import asyncio, ctypes, json, logging, re, sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

from utils.file import project_key

logger = logging.getLogger("hivemind.insights")


class _OllamaLike(Protocol):
    """Subset of the pipeline's ollama client used here."""

    def chat(self, **kwargs: Any) -> Awaitable[str]: ...


class _PipelineLike(Protocol):
    """Subset of the pipeline object injected by init_insights()."""

    ollama: _OllamaLike


class _InsightMemory(Protocol):
    """Subset of hive_functions.memory.Memory used here."""

    _insights: list[dict]
    _insight_lock: Any

    def project_notes(self, workspace: str) -> list[dict]: ...

    def update_project_notes(self, workspace: str, new: list[dict],
                             repeated: set[str], outdated: set[str]) -> None: ...

    def _persist_insights(self) -> None: ...


# New notes one run may add, and how many runs must have come across a lesson
# before it becomes a skill.
MAX_NEW_NOTES = 2
SKILL_AFTER_RUNS = 3

_bg_insight_sem: asyncio.Semaphore | None = None
_registry_get: Callable[[str], str] | None = None
_pipeline: _PipelineLike | None = None
_memory: _InsightMemory | None = None

# POST-RUN-GUARD (2026-09-04): after long runs the RAM of an evicted (mlock)
# big model is often not free yet (live: 1.4 GB free -> a small llama-server
# hung 240 s at startup and the insight extractor waited for it). Below this
# threshold extraction and distillation are skipped instead of loading a new
# model into scarce RAM.
_INSIGHT_MIN_RAM_GB = 3.5


def _available_ram_gb() -> float | None:
    """Available physical RAM in GB (Windows via GlobalMemoryStatusEx,
    Linux via /proc/meminfo). None when it cannot be determined."""
    try:
        if sys.platform == "win32":
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            _m = _MEMORYSTATUSEX()
            _m.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(_m)):
                return _m.ullAvailPhys / (1024.0 ** 3)
            return None
        try:
            with open("/proc/meminfo", encoding="utf-8") as _fh:
                for _line in _fh:
                    if _line.startswith("MemAvailable:"):
                        return int(_line.split()[1]) / 1048576.0
        except Exception:
            pass
        return None
    except Exception:
        return None


_SKILLS_THINKING_TIMEOUTS: dict[str, float] = {
    "off": 60.0,
    "low": 90.0,
    "medium": 180.0,
    "high": 330.0,
}


def _post_run_worker_timeout(mode: str | None = None) -> float:
    """Scale timeout with skills_thinking and add cold-load allowance for explicit models."""
    try:
        from core.state import settings as _st_settings
    except ImportError:
        _st_settings = {}
    _cfg = _st_settings or {}
    raw = mode if (mode is not None and str(mode).strip()) else _cfg.get("skills_thinking", "off")
    key = str(raw or "off").strip().lower()
    base = _SKILLS_THINKING_TIMEOUTS.get(key, _SKILLS_THINKING_TIMEOUTS["off"])
    cold_extra = 60.0 if str(_cfg.get("skills_model") or "").strip() else 0.0
    return base + cold_extra


# Low-temperature sampler for strict JSON side calls (insight extraction,
# skill distillation, Write skill). Deliberately omits repeat_penalty so
# _build_payload()'s Qwen4HIP repeat_penalty=1.0 guard still fires.
_JSON_SIDE_SAMPLING: dict[str, Any] = {
    "temperature": 0.2,
    "top_p": 0.85,
    "top_k": 20,
    "min_p": 0.0,
    "presence_penalty": 0.2,
}

_SKILLS_THINKING_BUDGETS: dict[str, int] = {
    "off": 0,
    "low": 1024,
    "medium": 4096,
    "high": 8192,
}


def resolve_skills_thinking(mode: str | None = None, *, base_max_tokens: int = 1000) -> tuple[bool, int, int]:
    """Return (think, thinking_budget, max_tokens) for insight/skill generation."""
    raw = mode
    if raw is None or not str(raw).strip():
        try:
            from core.state import settings as _st_settings
        except ImportError:
            _st_settings = {}
        raw = (_st_settings or {}).get("skills_thinking", "off")
    key = str(raw or "off").strip().lower()
    if key not in _SKILLS_THINKING_BUDGETS:
        key = "off"
    budget = _SKILLS_THINKING_BUDGETS[key]
    if budget <= 0:
        return False, 0, base_max_tokens
    return True, budget, base_max_tokens + budget + 128


def _is_model_loaded(model_name: str) -> bool:
    target = str(model_name or "").strip()
    if not target:
        return False
    try:
        from backend.llama_server_manager import manager as _lsm
        for _s in (getattr(_lsm, "_slots", None) or []):
            if _s.is_running and str(getattr(_s, "model", "") or "").strip() == target:
                return True
    except Exception:
        pass
    return False


def _post_run_worker_model(preferred_model: str = "") -> str:
    """Model for the post-run hooks (insight extractor, skill distiller).

    settings skills_model:
      - '' (default): same/loaded model first (preferred_model if warm -> any
        running slot -> preferred_model -> refiner/analyst/judge fallback).
      - 'coder': the configured coder model.
      - anything else: that model name.
    """
    try:
        from core.state import settings as _st_settings
    except ImportError:
        _st_settings = {}
    _choice = str((_st_settings or {}).get("skills_model", "") or "").strip()
    if _choice == "coder":
        from core.duo_helpers import resolve_duo_role_models
        _coder = resolve_duo_role_models(_st_settings)[1]
        if _coder:
            return _coder
    elif _choice:
        return _choice
    _pref = str(preferred_model or "").strip()
    if _pref and _is_model_loaded(_pref):
        return _pref
    warm = _loaded_model_name()
    if warm:
        return warm
    if _pref:
        return _pref
    for _role in ("refiner", "analyst", "judge"):
        _m = _registry_get(_role) if _registry_get else ""
        if _m:
            return _m
    return ""


def _loaded_model_name() -> str | None:
    """First llama model that is loaded right now (no new load needed)."""
    try:
        from backend.llama_server_manager import manager as _lsm
        for _s in (getattr(_lsm, "_slots", None) or []):
            _m = str(getattr(_s, "model", "") or "").strip()
            if _m and _s.is_running:
                return _m
    except Exception:
        pass
    return None


def _low_ram_skip() -> bool:
    """True when there is too little RAM for ONE MORE load AND no model is
    loaded yet (a loaded model is reused instead).

    Seen live: after long runs the evicted big model (mlock) still held ~17 GB
    of RAM, a new small-model load hung 240 s and the extractor blocked idle.
    """
    try:
        _avail = _available_ram_gb()
        if _avail is None:
            return False
        if _avail < _INSIGHT_MIN_RAM_GB:
            if _loaded_model_name():
                return False  # warmes Modell nutzen, kein Zusatz-Load
            logger.info(
                "[InsightExtractor] Skipped - low RAM (%.1f GB available) and no model loaded",
                _avail,
            )
            return True
    except Exception:
        pass
    return False


def init_insights(insight_sem=None, registry_get_fn=None, pipeline_obj=None, memory_obj=None):
    global _bg_insight_sem, _registry_get, _pipeline, _memory
    if insight_sem is not None:
        _bg_insight_sem = insight_sem
    if registry_get_fn:
        _registry_get = registry_get_fn
    if pipeline_obj:
        _pipeline = pipeline_obj
    if memory_obj:
        _memory = memory_obj


def run_report(task: str, files: list[str], answer: str = "", fixes: list[str] | None = None,
               issues: list[str] | None = None, changes: str = "") -> str:
    """What a run did, for the model that keeps the notes and writes skills."""
    parts = [f"Task: {task[:1000]}"]
    if answer:
        parts.append(f"The coder's closing answer:\n{answer[:2500]}")
    if fixes:
        parts.append("Failed first, worked after a change:\n" + "\n".join(f"- {f}" for f in fixes[-5:]))
    if issues:
        parts.append("Found by the reviewer:\n" + "\n".join(f"- {i}" for i in issues[:5]))
    parts.append("Files changed:\n" + "\n".join(f"- {f}" for f in files[:20]))
    if changes:
        parts.append(f"Changes (excerpts):\n{changes}")
    return "\n\n".join(parts)


def _read_note_answer(raw: str, shown: list[dict], workspace: str) -> tuple[list[dict], set[str], set[str]]:
    """(new notes, texts of repeated ones, texts of outdated ones) from the model's answer."""
    known = {n["insight"] for n in shown}
    seen_new: set[str] = set()
    new: list[dict] = []
    marked: dict[str, set[str]] = {"same_as": set(), "outdated": set()}
    for entry in _parse_insight_list(raw):
        if not isinstance(entry, dict):
            continue
        key = next((k for k in marked if entry.get(k) is not None), "")
        if key:
            number = str(entry[key])
            if number.isdecimal() and 1 <= int(number) <= len(shown):
                marked[key].add(shown[int(number) - 1]["insight"])
            continue
        text = str(entry.get("insight") or "").strip()[:400]
        if text in known:
            marked["same_as"].add(text)
        elif text not in seen_new and len(text) >= 10 and len(new) < MAX_NEW_NOTES:
            seen_new.add(text)
            path = str(entry.get("trigger_path") or "").strip()
            new.append({"insight": text, "trigger_path": path if path and (Path(workspace) / path).is_file() else ""})
    return new, marked["same_as"] - marked["outdated"], marked["outdated"]


async def _run_insight_extractor(report: str, workspace: str, preferred_model: str = "") -> tuple[list[dict], str, str]:
    """Let the model bring the project's notes up to date after a run.

    Returns (the notes that changed, each with its `state`: new, confirmed or
    removed; model_used; issue). issue is '' on normal completion.
    """
    # Use own semaphore — independent from peer ratings
    _sem = _bg_insight_sem
    if _sem is None or _sem.locked():
        return [], "", "busy"
    # POST-RUN-GUARD: no new model load into scarce RAM (240 s stall otherwise)
    if _low_ram_skip():
        return [], "", "low RAM"

    try:
        from hive_functions.prompts import INSIGHT_EXTRACTOR
    except ImportError:
        return [], "", "missing prompt"

    _mem = _memory
    if _mem is None:
        return [], "", "memory unavailable"
    _shown = await asyncio.to_thread(_mem.project_notes, workspace)
    _notes = "\n".join(f"{i}. {n['insight']}" for i, n in enumerate(_shown, 1)) or "(none yet)"
    _user_msg = f"{report}\n\nNotes so far:\n{_notes}"

    # POST-RUN-WORKER: same/warm model first, judge only as last resort
    _extractor_model = _post_run_worker_model(preferred_model) if preferred_model else _post_run_worker_model()
    if not _extractor_model:
        return [], "", "no model available"
    # POST-RUN-GUARD: with scarce RAM keep using the loaded (warm) model
    # instead of loading a new one (avoids the 240 s stall).
    _avail_gb = _available_ram_gb()
    if _avail_gb is not None and _avail_gb < _INSIGHT_MIN_RAM_GB:
        _warm = _loaded_model_name()
        if _warm:
            _extractor_model = _warm
            logger.debug("[InsightExtractor] Low RAM (%.1f GB) - reusing loaded model %s", _avail_gb, _warm)

    _pipe = _pipeline
    if _pipe is None:
        return [], "", "no model available"  # deps not injected (init_insights)
    _timeout_s = _post_run_worker_timeout()
    _think, _tbudget, _max_toks = resolve_skills_thinking(base_max_tokens=1000)
    async with _sem:
        try:
            _messages = [
                {"role": "system", "content": INSIGHT_EXTRACTOR},
                {"role": "user", "content": _user_msg},
            ]
            _raw = await asyncio.wait_for(
                _pipe.ollama.chat(
                    model=_extractor_model,
                    messages=_messages,
                    temperature=0.2,
                    max_tokens=_max_toks,
                    ctx=8192 + _tbudget,
                    think=_think,
                    thinking_budget=_tbudget,
                    sampler=_JSON_SIDE_SAMPLING,
                    read_timeout=max(180.0, _timeout_s + 10.0),
                ),
                timeout=_timeout_s,
            )
            _raw = _raw.strip()
            if not _raw:
                return [], _extractor_model, "empty answer"

            _new, _repeated, _outdated = _read_note_answer(_raw, _shown, workspace)
            if _new or _repeated or _outdated:
                await asyncio.to_thread(_mem.update_project_notes, workspace, _new, _repeated, _outdated)
            _changed = [{"state": "new", "insight": n["insight"], "workspace": workspace} for n in _new] + [
                {"state": state, "insight": text, "workspace": workspace}
                for state, group in (("confirmed", _repeated), ("removed", _outdated)) for text in sorted(group)]
            logger.info("[InsightExtractor] %d note(s) changed (model=%s)", len(_changed), _extractor_model)
            return _changed, _extractor_model, ""

        except asyncio.TimeoutError:
            logger.warning("[InsightExtractor] Timeout (%.0fs) — skipping", _timeout_s)
            return [], _extractor_model, f"timed out after {int(_timeout_s)}s"
        except Exception as _ie_err:
            logger.warning("[InsightExtractor] Failed: %s", _ie_err)
            return [], _extractor_model, f"error: {type(_ie_err).__name__}"


def _parse_insight_list(raw: str) -> list:
    """The first JSON array with an object in it, also inside prose or a code
    fence; brackets in the notes' own text do not end it."""
    for m in re.finditer(r"\[", raw):
        try:
            data, _ = json.JSONDecoder().raw_decode(raw, m.start())
        except json.JSONDecodeError:
            continue
        if any(isinstance(d, dict) for d in data):
            return data
    return []


def changes_excerpt(files: list[str], workspace: str, tx=None, max_chars: int = 10000) -> str:
    """What a run changed, for the extractor: per file a unified diff against
    the state the run found (when *tx* saw the file), else its first lines."""
    _MAX_EXCERPT_FILE_BYTES = 256 * 1024
    parts: list[str] = []
    room = max_chars
    files = files[:8]
    for i, f in enumerate(files):
        p = Path(f) if Path(f).is_absolute() or not workspace else Path(workspace) / f
        saw_file = bool(
            tx is not None and (
                tx.has_initial_snapshot(p)
                if hasattr(tx, "has_initial_snapshot")
                else False
            )
        )
        text = tx.run_diff(p) if tx is not None else ""
        if not text:
            if saw_file:
                continue  # unchanged, binary, or oversized tracked file
            try:
                if not p.is_file() or p.stat().st_size > _MAX_EXCERPT_FILE_BYTES:
                    continue
                with p.open("rb") as _fh:
                    _sample = _fh.read(65536)
                if b"\x00" in _sample:
                    continue
                head = _sample.decode("utf-8", errors="replace").splitlines()[:30]
            except OSError:
                continue
            text = f"--- {f} (as it is now, first lines)\n" + "\n".join(head)
        parts.append(text[:room // (len(files) - i)])  # a big file leaves room for the next ones
        room -= len(parts[-1])
    return "\n\n".join(parts)


def _slugify(text: str) -> str:
    import re as _re
    _slug = _re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return _slug[:40]


def _parse_skill_json(raw: str) -> dict | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    cleaned = re.sub(r"^```(?:json)?\s*\r?\n?", "", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"\r?\n?```\s*$", "", cleaned).strip()
    data = None
    for cand in (raw, cleaned):
        try:
            data = json.loads(cand)
            break
        except json.JSONDecodeError:
            pass
    if data is None:
        idx = cleaned.find("{")
        if idx >= 0:
            try:
                data, _ = json.JSONDecoder().raw_decode(cleaned, idx)
            except json.JSONDecodeError:
                _jm = re.search(r"\{[\s\S]*\}", cleaned)
                if _jm:
                    try:
                        data = json.loads(_jm.group())
                    except json.JSONDecodeError:
                        return None
    if not isinstance(data, dict):
        return None
    return data


async def _run_skill_distillation(
    workspace: str,
    *,
    report: str = "",
    preferred_model: str = "",
    errors_out: list[str] | None = None,
) -> str:
    """Turn at most one recurring note of *workspace* into a disabled skill.

    Returns the created skill name, or '' if none was created.
    """
    if not _memory or not _pipeline or not _registry_get:
        return ""
    _sem = _bg_insight_sem
    if _sem is not None and _sem.locked():
        if errors_out is not None:
            errors_out.append("busy")
        return ""
    # Locals: pyright cannot narrow the module-level injectables, and the
    # guard above is the single init check for this task.
    _pipe = _pipeline
    # POST-RUN-GUARD: no new model load into scarce RAM (240 s stall otherwise)
    if _low_ram_skip():
        if errors_out is not None:
            errors_out.append("low RAM")
        return ""
    from hive_functions.skills import skill_file_exists, write_skill_md
    try:
        from hive_functions.prompts import SKILL_DISTILLER
    except ImportError:
        return ""

    _candidates = [n for n in await asyncio.to_thread(_memory.project_notes, workspace)
                   if n.get("merge_count", 1) >= SKILL_AFTER_RUNS and not n.get("distilled_skill")]
    if not _candidates:
        return ""

    # POST-RUN-WORKER: same/warm model first, judge only as last resort
    _distiller_model = _post_run_worker_model(preferred_model) if preferred_model else _post_run_worker_model()
    if not _distiller_model:
        return ""
    # POST-RUN-GUARD: with scarce RAM keep using the loaded (warm) model
    # instead of loading a new one (avoids the 240 s stall).
    _avail_gb = _available_ram_gb()
    if _avail_gb is not None and _avail_gb < _INSIGHT_MIN_RAM_GB:
        _warm = _loaded_model_name()
        if _warm:
            _distiller_model = _warm
            logger.debug("[SkillDistillation] Low RAM (%.1f GB) - reusing loaded model %s", _avail_gb, _warm)

    _think, _tbudget, _max_toks = resolve_skills_thinking(base_max_tokens=1200)
    _timeout_s = _post_run_worker_timeout()
    async with (_sem if _sem is not None else nullcontext()):
        for _cand in _candidates:
            _slug = _slugify(str(_cand.get("insight", "")) or "")
            if not _slug:
                continue
            if skill_file_exists(workspace, _slug):
                _mark_insight_distilled(_cand, _slug)
                continue

            _user_msg = (
                f"Insight: {_cand['insight']}\n"
                f"File: {_cand.get('trigger_path') or '(none)'}\n\n"
                f"One run it came up in:\n{report or '(not available)'}"
            )
            import httpx as _httpx
            try:
                _raw = await asyncio.wait_for(
                    _pipe.ollama.chat(
                        model=_distiller_model,
                        messages=[
                            {"role": "system", "content": SKILL_DISTILLER},
                            {"role": "user", "content": _user_msg},
                        ],
                        temperature=0.2,
                        max_tokens=_max_toks,
                        ctx=8192 + _tbudget,
                        think=_think,
                        thinking_budget=_tbudget,
                        sampler=_JSON_SIDE_SAMPLING,
                        read_timeout=max(180.0, _timeout_s + 10.0),
                    ),
                    timeout=_timeout_s,
                )
            except asyncio.TimeoutError:
                logger.warning("[SkillDistillation] Timeout (%.0fs) on %s — stopping", _timeout_s, _distiller_model)
                if errors_out is not None:
                    errors_out.append(f"timed out after {int(_timeout_s)}s ({_distiller_model})")
                break
            except (OSError, RuntimeError, _httpx.HTTPError) as _sd_err:
                logger.warning("[SkillDistillation] Model error on %s: %s", _distiller_model, _sd_err)
                if errors_out is not None:
                    errors_out.append(f"model error ({_distiller_model}): {type(_sd_err).__name__}")
                break
            except Exception as _sd_err:
                logger.debug("[SkillDistillation] LLM failed: %s", _sd_err)
                if errors_out is not None:
                    errors_out.append(f"error ({_distiller_model}): {type(_sd_err).__name__}")
                continue

            if not (_raw or "").strip():
                if errors_out is not None:
                    errors_out.append(f"empty answer ({_distiller_model})")
                continue

            _skill = _parse_skill_json(_raw)
            if _skill is None:
                continue
            if _skill.get("skip"):
                _mark_insight_distilled(_cand, "__skipped__")
                continue
            if not str(_skill.get("name", "")).strip():
                _skill["name"] = _slug
            if skill_file_exists(workspace, str(_skill["name"])):
                # the project has that skill, maybe edited by the user: keep it
                _mark_insight_distilled(_cand, str(_skill["name"]))
                continue
            _skill["source"] = "distilled"
            _skill["enabled"] = False
            _skill["version"] = "1.0.0"

            _ok = write_skill_md(workspace, _skill)
            if _ok:
                _name = str(_skill["name"]).strip()
                _mark_insight_distilled(_cand, _name)
                logger.info("[SkillDistillation] Skill '%s' distilled from an insight (enabled=false)", _name)
                return _name  # at most one skill per run
    return ""


def _mark_insight_distilled(insight: dict, skill_name: str) -> None:
    """Mark the note as distilled (no second distillation)."""
    if not _memory:
        return
    _key = (insight["insight"], project_key(insight.get("workspace")))
    with _memory._insight_lock:
        for _note in _memory._insights:
            if (_note.get("insight"), project_key(_note.get("workspace"))) == _key:
                _note["distilled_skill"] = skill_name
        _memory._persist_insights()

# ── Runtime VRAM Planner Override ─────────────────────────────


