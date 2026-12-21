


import copy
import json
import time
import logging
from contextlib import nullcontext
from pathlib import Path
from typing import Optional, Callable

from utils.file import write_json_atomic

from settings import load_settings as _load_settings
settings = _load_settings()  # Runtime settings dict

_logger = logging.getLogger("hivemind.soul_engine")

MIN_RUNS_FOR_EVOLUTION   = 10
EVOLUTION_INTERVAL_RUNS  = 5
FORCED_EVOLUTION_COOLDOWN = 10

_SOUL_FILENAME = "soul.json"

_SEED_SOUL = {
    "selbstverstaendnis": "",
    "version":            1,
    "evolution_count":    0,
    "run_count":          0,
    "last_evolved":       "",
    "last_reason":        "",
    "evolution_log":      [],
}


# ── Persistence ────────────────────────────────────────────────────────────────

def _soul_path(base_path: Path) -> Path:
    return base_path.parent / _SOUL_FILENAME


def load_soul(base_path: Path) -> dict:
    p = _soul_path(base_path)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            for k, v in _SEED_SOUL.items():
                data.setdefault(k, copy.deepcopy(v))
            return data
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            _logger.debug("soul file not loaded from %s: %s", p, exc)
    return copy.deepcopy(_SEED_SOUL)


def save_soul(base_path: Path, soul: dict):
    write_json_atomic(_soul_path(base_path), soul)


def reset_soul(base_path: Path):
    save_soul(base_path, copy.deepcopy(_SEED_SOUL))


def get_soul_summary(base_path: Path) -> dict:
    soul = load_soul(base_path)
    text = soul.get("selbstverstaendnis", "")
    return {
        "version":         soul.get("version", 1),
        "evolution_count": soul.get("evolution_count", 0),
        "run_count":       soul.get("run_count", 0),
        "last_evolved":    soul.get("last_evolved", ""),
        "last_reason":     soul.get("last_reason", ""),
        "preview":         text[:200] if text else "",
        "has_learned":     bool(text),
        "evolution_log":   soul.get("evolution_log", [])[-5:],
    }


# ── Prompt-Layer ──────────────────────────────────────────────────────────────

def build_soul_prompt_layer(soul: dict, style_only: bool = False) -> str:


    text = soul.get("selbstverstaendnis", "").strip()
    if not text:
        return ""
    if style_only:
        return f"[Hivemind character hint]\n{text[:300]}"
    version    = soul.get("version", 1)
    evolutions = soul.get("evolution_count", 0)
    return (
        f"[Learned self-understanding — version {version}, {evolutions} evolutions]\n"
        f"{text}\n[End of self-understanding]"
    )


# ── Evolution ─────────────────────────────────────────────────────────────────

_EVOLUTION_PROMPT = """You are the reflection agent of Hivemind.
Analyze the recent peer-rating logs and formulate an improved self-understanding.

Current self-understanding:
{current}

Recent rating events:
{log_summary}

Active agents: {agents_summary}

Formulate a precise self-understanding for Hivemind (max. 400 words).
Answer ONLY with the new text, no preamble, no JSON."""


async def maybe_evolve_soul(
    base_path: Path,
    ollama_client,
    model: str,
    learning_log_reader: Callable,
    registry_all_fn: Callable,
    total_runs: int,
) -> Optional[dict]:


    soul     = load_soul(base_path)
    last_run = soul.get("run_count", 0)

    if total_runs < MIN_RUNS_FOR_EVOLUTION:
        return None
    if last_run >= total_runs:
        return None

    agents   = registry_all_fn()
    all_logs = []
    for model_name in set(agents.values()):
        try:
            entries = learning_log_reader(base_path, model_name, limit=30)
            all_logs.extend([e for e in entries if e.get("event") == "peer_rating"])
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
            _logger.debug("learning log read for %s skipped: %s", model_name, exc)

    all_logs.sort(key=lambda e: e.get("ts", ""), reverse=True)
    recent = all_logs[:20]

    if not recent:
        soul["run_count"] = total_runs
        save_soul(base_path, soul)
        return None

    avg_score  = sum(e.get("score", 0.5) for e in recent) / len(recent)
    log_lines  = []
    for e in recent[:10]:
        score = e.get("score", "?")
        rater = e.get("rater", "?")
        rated = e.get("rated_agent", "?")
        w     = "; ".join(e.get("weaknesses", [])[:2])
        log_lines.append(f"  {rater}→{rated}: score={score}" + (f" | {w}" if w else ""))

    log_summary     = f"Ø {avg_score:.2f} / {len(recent)} Ratings\n" + "\n".join(log_lines)
    agents_summary  = ", ".join(f"{k}={v}" for k, v in agents.items()
                                if k not in ("duo_coder", "duo_critic", "vision"))
    current_text    = soul.get("selbstverstaendnis", "(empty)")

    prompt = _EVOLUTION_PROMPT.format(
        current=current_text[:600],
        log_summary=log_summary,
        agents_summary=agents_summary,
    )

    try:
        new_text = await ollama_client.chat(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.4,
            max_tokens=600,
        )
        new_text = new_text.strip()
        if not new_text or len(new_text) < 50:
            return None

        log_entry = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "version":   soul.get("version", 1),
            "avg_score": round(avg_score, 3),
            "reason":    f"Run {total_runs}: avg_score={avg_score:.2f}",
            "text":      current_text[:300],
        }
        evo_log = soul.get("evolution_log", [])
        evo_log.append(log_entry)

        soul["selbstverstaendnis"] = new_text
        soul["version"]            = soul.get("version", 1) + 1
        soul["evolution_count"]    = soul.get("evolution_count", 0) + 1
        soul["run_count"]          = total_runs
        soul["last_evolved"]       = time.strftime("%Y-%m-%dT%H:%M:%S")
        soul["last_reason"]        = f"avg_score={avg_score:.2f}, runs={total_runs}"
        soul["evolution_log"]      = evo_log[-20:]

        save_soul(base_path, soul)
        return soul

    except Exception:
        return None


def resolve_reflection_model(
    settings_dict: dict,
    direct_model: str | None,
    *,
    require_enabled: bool = True,
) -> str:
    """Resolve the Soul evolution reflection model with direct-model fallback.

    When `require_enabled` is True (automatic triggers), a disabled dict
    setting returns "" to skip evolution; when False (manual evolve), a
    disabled dict falls back to `direct_model`.
    """
    sea = settings_dict.get("soul_evolve_agent", "direct")
    if isinstance(sea, dict):
        if not sea.get("enabled", False):
            if require_enabled:
                return ""
            raw = ""
        else:
            raw = str(sea.get("model") or "").strip()
    else:
        raw = str(sea or "").strip()
    if not raw or raw.lower() == "direct":
        return str(direct_model or "").strip()
    return raw


def run_soul_cycle(memory, settings: dict, focus_paths: list[str] | None = None,
                   workspace: str = ""):
    """Weaken, merge and thin out the stored insights after a completed run.

    Args:
        memory: Memory instance (has ._insights, ._persist_insights(), ._insight_lock).
        settings: Settings dict (soul_skill_distillation or soul_skill_writing
            switches the pass on: only merged notes count as repeated).
        focus_paths: Files the run worked on; their insights gain weight.
        workspace: Project folder of the run; notes of other projects do not decay.
    """
    _focus_paths = list(focus_paths or [])
    # Distillation: Decay, Merge, Evict
    _current_insights: list[dict] = []
    _distilled = False
    _raw_lock = getattr(memory, '_insight_lock', None)
    lock = _raw_lock if _raw_lock is not None else nullcontext()
    if settings.get('soul_skill_distillation', False) or settings.get('soul_skill_writing', False):
        try:
            from .skill_distiller import SkillDistiller
            distiller = SkillDistiller()
            with lock:
                memory._insights = distiller.run(
                    memory._insights, focus_paths=_focus_paths, workspace=workspace,
                )
                memory._persist_insights()  # Distiller always flushes — this is the main persist point
                _distilled = True
                _current_insights = list(memory._insights)  # snapshot under lock
            _logger.info("[SkillDistiller] Ran distillation: %d insights remaining, focus_paths=%s",
                        len(_current_insights), _focus_paths[:3])
        except Exception as e:
            _logger.warning("[SkillDistiller] Failed: %s", e)

    # PERF-3: If distillation was disabled or skipped but insights are dirty,
    # flush them to disk so no data is lost between cycles.
    if not _distilled and hasattr(memory, 'flush_insights_if_dirty'):
        try:
            memory.flush_insights_if_dirty()
        except (OSError, TypeError, ValueError, AttributeError) as exc:
            _logger.debug("insight flush skipped: %s", exc)
