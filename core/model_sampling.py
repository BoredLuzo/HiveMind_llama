# -*- coding: utf-8 -*-
"""Per-model sampling resolution (model JSON -> optional UI/runtime override -> DEFAULT_PROFILE)."""

from __future__ import annotations

import logging
import math

_smp_log = logging.getLogger("hivemind.sampling")


DEFAULT_PROFILE = {
    # Generic fallback for unprofiled GGUFs without a model_configs/models/*.json entry:
    # keep presence_penalty=0.0 so unknown models do not break JSON/tool-call syntax.
    "thinking": {
        "temperature": 0.8, "top_p": 0.9, "top_k": 40,
        "min_p": 0.0, "presence_penalty": 0.0, "repetition_penalty": 1.0,
        "preserve_thinking": False, "cache_prompt": True,
    },
    "non_thinking": {
        "temperature": 0.8, "top_p": 0.9, "top_k": 40,
        "min_p": 0.0, "presence_penalty": 0.0, "repetition_penalty": 1.0,
        "cache_prompt": True,
    },
}

_FALLBACK_UNPROFILED_SAMPLING: dict[str, float | int] = {
    "temperature": 0.7,
    "top_p": 0.9,
    "top_k": 40,
    "min_p": 0.05,
    "repeat_penalty": 1.05,
    "presence_penalty": 0.0,
}

# Synced at boot and on POST /settings via backend.runtime_flags.apply_runtime_flags.
DEFAULT_UNPROFILED_SAMPLING: dict[str, float | int] = dict(_FALLBACK_UNPROFILED_SAMPLING)


_FLAT_SAMPLING_KEYS = (
    "temperature", "top_p", "top_k", "min_p",
    "presence_penalty", "repeat_penalty", "repetition_penalty", "seed",
)

VALID_REASONING_EFFORTS = ("auto", "none", "on", "minimal", "low", "medium", "high", "max")
# A level can also be a number between 0 and 1, kept as text like "0.85". The
# names sit on the same scale, as in the chat templates that work with numbers.
EFFORT_SCALE = {"minimal": 0.1, "low": 0.2, "medium": 0.7, "high": 0.9, "max": 0.99}
_EFFORT_USER_ROLES = frozenset({"direct", "duo_coder", "duo_planner", "synthesizer"})
_EFFORT_NONE_ROLES = frozenset({"direct", "duo_coder", "duo_planner", "synthesizer", "analyst", "refiner", "critic", "vision"})


def effort_number(effort: object) -> float | None:
    """0.85 for "0.85" or "0,85", None for a name."""
    text = str(effort or "").strip().replace(",", ".", 1)
    if "." not in text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return min(0.99, max(0.01, round(value, 2))) if 0.0 < value <= 1.0 else None


def is_positive_effort(effort: str) -> bool:
    """True for every level that asks the model to think."""
    return effort == "on" or effort in EFFORT_SCALE or effort_number(effort) is not None


def effort_ratio(effort: str) -> float | None:
    """Share of the free context a level may use for thinking, None if it sets none."""
    number = effort_number(effort)
    return OPENROUTER_EFFORT_RATIOS.get(effort) if number is None else number


def set_effort(payload: dict, effort: str) -> None:
    """Write a level into a request, in the form the engine reads.

    llama.cpp hands a number to the chat template only inside
    chat_template_kwargs. As reasoning_effort it ignores a number and fails on
    the same number as text.
    """
    number = effort_number(effort)
    kwargs = dict(payload.get("chat_template_kwargs") or {})
    kwargs.pop("reasoning_effort", None)
    payload.pop("reasoning_effort", None)
    if number is not None:
        kwargs["reasoning_effort"] = number
    elif effort:
        payload["reasoning_effort"] = effort
    if kwargs or "chat_template_kwargs" in payload:
        payload["chat_template_kwargs"] = kwargs


def normalize_reasoning_effort(raw: object) -> str:
    """Normalize user or profile reasoning_effort strings to VALID_REASONING_EFFORTS
    or a number like "0.85"."""
    val = str(raw or "").strip().lower()
    number = effort_number(val)
    if number is not None:
        return f"{number:g}"
    if val in ("off", "disabled", "false", "0", "0.0"):
        return "none"
    if val in ("true", "1", "enabled"):
        return "on"
    if val == "med":
        return "medium"
    if val in ("xhigh", "maximum"):
        return "max"
    return val if val in VALID_REASONING_EFFORTS else "auto"


def resolve_planner_effort_settings(settings: dict | None) -> dict:
    """Return settings with Planner's independent reasoning_effort.

    Planner effort is controlled by `planner_reasoning_effort` in the sidebar,
    independent of the chat composer's `reasoning_effort` (which targets Direct/Coder).
    Bare caller dicts that omit `planner_reasoning_effort` keep `reasoning_effort`
    for direct helper/test compatibility.
    """
    s = dict(settings or {})
    if "planner_reasoning_effort" in s:
        s["reasoning_effort"] = normalize_reasoning_effort(s.get("planner_reasoning_effort"))
    return s


def format_reasoning_effort_status(
    model_name: str,
    user_eff: str,
    *,
    supported: bool | None = None,
    scope_label: str = "Reasoning effort",
    source_label: str = "composer",
    disable_target: str = "thinking",
) -> str | None:
    """Format the UI/log status line for an explicit reasoning_effort override."""
    if user_eff == "none":
        return f"🧠 {scope_label}: none ({source_label} override — {disable_target} disabled)"
    if is_positive_effort(user_eff):
        is_sup = model_supports_thinking(model_name) if supported is None else bool(supported)
        if is_sup:
            mapped = clamp_reasoning_effort_for_model(model_name, user_eff)
            sfx = f" → {mapped}" if (mapped and mapped != user_eff) else ""
            return f"🧠 {scope_label}: {user_eff} ({source_label} override){sfx}"
        return f"ℹ️ {scope_label} ({user_eff}) skipped — {model_name} does not support reasoning"
    return None


def set_disabled_reasoning_effort(
    payload: dict, model_name: str, *, empty_keeps_none: bool = True
) -> bool:
    """Apply 'none' or strip payload['reasoning_effort'] safely for model_name."""
    if model_name:
        off = clamp_reasoning_effort_for_model(model_name, "none")
    else:
        off = "none" if empty_keeps_none else ""
    set_effort(payload, off)
    return bool(off)


def clamp_reasoning_effort_for_model(model_name: str, effort: str) -> str:
    """Map normalized reasoning_effort safely onto what model_name's template accepts."""
    eff = normalize_reasoning_effort(effort)
    if eff == "auto":
        return ""
    try:
        from backend.gguf_meta import get_effective_reasoning_info
        info = get_effective_reasoning_info(model_name)
    except (ImportError, OSError, ValueError, TypeError, AttributeError):
        return "" if eff == "on" else eff
    if str(info.get("mode") or "none") != "effort":
        return ""
    levels: list[str] = list(info.get("levels") or [])
    wire_map: dict[str, str] = dict(info.get("wire_map") or {})
    if eff == "none":
        if info.get("accepts_none_effort"):
            return str(wire_map.get("none", "none"))
        return ""
    if eff == "on":
        return ""
    number = effort_number(eff)
    if number is not None and info.get("takes_numbers"):
        return eff
    if eff in levels:
        return str(wire_map.get(eff, eff))
    pos = [lvl for lvl in ("minimal", "low", "medium", "high", "max") if lvl in levels]
    if not pos:
        return ""
    if number is not None:
        best = min(pos, key=lambda cand: (abs(EFFORT_SCALE[cand] - number), -EFFORT_SCALE[cand]))
        return str(wire_map.get(best, best))
    scale = {"minimal": 0, "low": 1, "medium": 2, "high": 3, "max": 4}
    target_rank = scale.get(eff, 2)
    best = min(pos, key=lambda cand: (abs(scale[cand] - target_rank), -scale[cand]))
    return str(wire_map.get(best, best))


def resolve_reasoning_effort(
    settings: dict | None = None,
    profile: dict | None = None,
    thinking: bool | None = None,
    model_name: str = "",
) -> str:
    """Resolve effective reasoning_effort ('none'|'minimal'|'low'|'medium'|'high'|'max' or '')."""
    user_eff = normalize_reasoning_effort((settings or {}).get("reasoning_effort"))
    if user_eff == "none":
        return clamp_reasoning_effort_for_model(model_name, "none") if model_name else "none"
    if user_eff != "auto":
        if model_name:
            if not model_supports_thinking(model_name):
                return ""
            if user_eff == "on":
                prof_eff = normalize_reasoning_effort((profile or {}).get("reasoning_effort"))
                if prof_eff != "on" and is_positive_effort(prof_eff):
                    return clamp_reasoning_effort_for_model(model_name, prof_eff)
                return ""
            return clamp_reasoning_effort_for_model(model_name, user_eff)
        return "" if user_eff == "on" else user_eff
    if thinking is False:
        return clamp_reasoning_effort_for_model(model_name, "none") if model_name else "none"
    if model_name and not model_supports_thinking(model_name):
        return ""
    prof_eff = normalize_reasoning_effort((profile or {}).get("reasoning_effort"))
    if prof_eff not in ("auto", "on"):
        return clamp_reasoning_effort_for_model(model_name, prof_eff) if model_name else prof_eff
    return ""


# Documented OpenRouter reasoning.effort token-budget ratios:
# minimal=10%, low=20%, medium=50%, high=80%, max/xhigh=95%.
OPENROUTER_EFFORT_RATIOS: dict[str, float] = {
    "minimal": 0.10,
    "low":     0.20,
    "medium":  0.50,
    "high":    0.80,
    "max":     0.95,
}


def resolve_effort_thinking_budget(
    effort: str,
    *,
    free_ctx_tokens: int,
    answer_reserve_tokens: int = 0,
    min_budget: int = 1024,
) -> int:
    """Compute thinking token budget from OpenRouter effort_ratio over free context."""
    eff = normalize_reasoning_effort(effort)
    ratio = effort_ratio(eff)
    if ratio is None:
        return 0
    pool = max(0, int(free_ctx_tokens or 0) - max(0, int(answer_reserve_tokens or 0)))
    if pool < 64:
        return 0
    raw = int(round(pool * ratio))
    return min(pool, max(min(pool, int(min_budget)), raw))


def resolve_effort_max_tokens(
    base_max_tokens: int,
    effort: str,
    *,
    thinking: bool = True,
    ctx_tokens: int = 0,
    input_tokens: int = 0,
    explicit_thinking_budget: int = 0,
    reserve_tokens: int = 1024,
) -> int:
    """Compute total max_tokens (answer + thinking) using OpenRouter effort ratios
    and llama.cpp free-context semantics.

    Leaves `auto`, `none`, and `on` untouched (`base_max_tokens`). For explicit
    graduated efforts (`minimal`/`low`/`medium`/`high`/`max` or a number), reserves `answer_budget`
    for visible output/tool-calls and adds `effort_ratio * remaining_free_ctx` on top,
    bounded by `ctx_tokens - input_tokens - reserve_tokens`.
    """
    base = max(1, int(base_max_tokens or 0))
    if not thinking:
        return base
    eff = normalize_reasoning_effort(effort)
    ratio = effort_ratio(eff)
    if ratio is None:
        return base
    ctx = int(ctx_tokens or 0)
    if ctx <= 0:
        extra = int(round(base * (ratio / max(0.05, 1.0 - ratio))))
        if explicit_thinking_budget > 0:
            extra = max(extra, int(explicit_thinking_budget))
        return min(65536, max(base, base + max(1024, extra)))
    free_ctx = max(0, ctx - max(0, int(input_tokens or 0)) - max(256, int(reserve_tokens or 0)))
    if free_ctx <= base:
        return max(256, min(base, free_ctx)) if free_ctx > 0 else min(base, 256)
    ans_floor = 2048 if ratio >= OPENROUTER_EFFORT_RATIOS["medium"] else base
    answer_budget = min(free_ctx, max(base, min(ans_floor, free_ctx // 4)))
    if explicit_thinking_budget > 0:
        think_add = min(max(0, free_ctx - answer_budget), int(explicit_thinking_budget))
    else:
        think_add = resolve_effort_thinking_budget(
            eff,
            free_ctx_tokens=free_ctx,
            answer_reserve_tokens=answer_budget,
            min_budget=1024,
        )
    return max(base, min(free_ctx, answer_budget + think_add))


def _sync_repeat_penalty(target: dict, source: dict) -> None:
    """Keep repeat_penalty / repetition_penalty aligned across layers."""
    has_rep = "repeat_penalty" in source
    has_repi = "repetition_penalty" in source
    if has_rep and not has_repi:
        target["repetition_penalty"] = source["repeat_penalty"]
    elif has_repi and not has_rep:
        target["repeat_penalty"] = source["repetition_penalty"]


def _settings_sampling_override(model_name: str, settings: dict | None = None) -> dict:
    if not (settings and isinstance(settings, dict)):
        return {}
    ovr = settings.get("_model_sampling_overrides")
    if not isinstance(ovr, dict):
        return {}
    entry = ovr.get(model_name, ovr.get(model_name.split(":")[0]))
    return entry if isinstance(entry, dict) else {}


def _registry_sampling(model_name: str) -> dict:
    try:
        from model_configs.models_registry import get_sampling as _reg_sampling
        entry = _reg_sampling(model_name)
        return entry if isinstance(entry, dict) else {}
    except (ImportError, AttributeError, TypeError, ValueError, OSError, KeyError):
        return {}


def _select_override_mode_dict(model_override: dict, _mode_key: str, thinking: bool) -> dict | None:
    """Pick the matching mode sub-dict inside a per-model sampling block."""
    if not model_override:
        return None
    mode_dict = model_override.get(_mode_key)
    if not mode_dict or not isinstance(mode_dict, dict):
        if thinking or _mode_key in ("thinking", "sampling_thinking_text"):
            mode_dict = model_override.get("thinking", model_override.get("sampling_thinking_text"))
        else:
            mode_dict = model_override.get("non_thinking", model_override.get("sampling_text"))
    return mode_dict if isinstance(mode_dict, dict) else None


def _has_explicit_presence(layer: dict, _mode_key: str, thinking: bool) -> bool:
    if not layer:
        return False
    mode_dict = _select_override_mode_dict(layer, _mode_key, thinking)
    if mode_dict and "presence_penalty" in mode_dict:
        return True
    return "presence_penalty" in layer and not isinstance(layer["presence_penalty"], dict)


def _apply_override_layer(base: dict, layer: dict, _mode_key: str, thinking: bool) -> None:
    if not layer:
        return
    flat = {
        k: layer[k]
        for k in _FLAT_SAMPLING_KEYS
        if k in layer and not isinstance(layer[k], dict)
    }
    if flat:
        base.update(flat)
        _sync_repeat_penalty(base, flat)
    mode_dict = _select_override_mode_dict(layer, _mode_key, thinking)
    if isinstance(mode_dict, dict):
        base.update(mode_dict)
        _sync_repeat_penalty(base, mode_dict)


def resolve_presence_penalty(
    profile: dict,
    model_name: str,
    thinking: bool = False,
    settings: dict | None = None,
    *,
    mode: str = "",
    default_cap: float = 0.2,
) -> float:
    """Return presence_penalty, honoring explicit model JSON or UI overrides."""
    raw = float((profile or {}).get("presence_penalty", 0.0))
    _mode_key = mode or ("thinking" if thinking else "non_thinking")
    explicit = (
        _has_explicit_presence(_settings_sampling_override(model_name, settings), _mode_key, thinking)
        or _has_explicit_presence(_registry_sampling(model_name), _mode_key, thinking)
    )
    return raw if explicit else min(raw, default_cap)


def _pick_profile_subdict(profile: dict, _mode_key: str, thinking: bool) -> dict:
    if _mode_key in profile:
        return dict(profile[_mode_key])
    if thinking or _mode_key in ("thinking", "sampling_thinking_text"):
        for k in ("thinking", "sampling_thinking_text", "non_thinking", "sampling_text"):
            if k in profile:
                return dict(profile[k])
    else:
        for k in ("non_thinking", "sampling_text"):
            if k in profile:
                return dict(profile[k])
    return {}


def _sanitize_unprofiled_sampling(raw: object) -> dict[str, float | int]:
    """Extract valid numeric sampling fields from settings or runtime globals."""
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, float | int] = {}
    for k in _FLAT_SAMPLING_KEYS:
        if k not in raw:
            continue
        v = raw[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        if not math.isfinite(float(v)):
            continue
        clean[k] = int(v) if k in ("top_k", "seed") else float(v)
    return clean


def _apply_unprofiled_layer(target: dict[str, float | int], layer: dict[str, float | int]) -> None:
    if not layer:
        return
    if "repetition_penalty" in layer and "repeat_penalty" not in layer:
        target["repeat_penalty"] = layer["repetition_penalty"]
    elif "repeat_penalty" in layer and "repetition_penalty" not in layer:
        target["repetition_penalty"] = layer["repeat_penalty"]
    target.update(layer)
    _sync_repeat_penalty(target, target)


def _resolve_unprofiled_sampling_layer(settings: dict | None = None) -> dict[str, float | int]:
    """Merge fallback -> runtime DEFAULT_UNPROFILED_SAMPLING -> settings override."""
    resolved: dict[str, float | int] = dict(_FALLBACK_UNPROFILED_SAMPLING)
    _apply_unprofiled_layer(resolved, _sanitize_unprofiled_sampling(DEFAULT_UNPROFILED_SAMPLING))
    if isinstance(settings, dict):
        _apply_unprofiled_layer(
            resolved, _sanitize_unprofiled_sampling(settings.get("default_unprofiled_sampling")),
        )
    return resolved


def coder_profile_mode(thinking: bool) -> str:
    """Sampling profile mode key for a Code/Duo coder round."""
    return "sampling_thinking_code" if thinking else "sampling_text"


def get_sampling_profile(model_name: str, thinking: bool = False, settings: dict | None = None, *, mode: str = "") -> dict:
    """Resolve sampling for model_name: DEFAULT_PROFILE (+ unprofiled defaults) <- model JSON <- UI/runtime override."""
    _mode_key = mode or ("thinking" if thinking else "non_thinking")
    base = _pick_profile_subdict(DEFAULT_PROFILE, _mode_key, thinking)
    _sync_repeat_penalty(base, base)

    reg_sampling = _registry_sampling(model_name)
    if not reg_sampling:
        _apply_override_layer(
            base, _resolve_unprofiled_sampling_layer(settings), _mode_key, thinking,
        )
    else:
        _apply_override_layer(base, reg_sampling, _mode_key, thinking)
    _apply_override_layer(base, _settings_sampling_override(model_name, settings), _mode_key, thinking)

    _sync_repeat_penalty(base, base)
    return base


from routing.model_automap import MODEL_PROFILES as _MODEL_PROFILES_CACHE

_model_cap_overrides: dict = {}


def update_model_capability_overrides(overrides: dict | None = None):
    _model_cap_overrides.clear()
    _model_cap_overrides.update(overrides or {})
    try:
        from backend.gguf_meta import _REASONING_INFO_CACHE
        _REASONING_INFO_CACHE.clear()
    except (ImportError, AttributeError):
        pass


def _model_profile(model: str) -> dict:
    _m_low = str(model or "").lower()
    _prefix = model.split(":")[0]
    _prefix_low = _m_low.split(":")[0]
    base = (
        _MODEL_PROFILES_CACHE.get(_prefix)
        or _MODEL_PROFILES_CACHE.get(model)
        or _MODEL_PROFILES_CACHE.get(_prefix_low)
        or _MODEL_PROFILES_CACHE.get(_m_low)
        or {}
    )
    result = dict(base)
    try:
        from model_configs.models_registry import get_capabilities as _reg_caps
        _user_caps = _reg_caps(model)
        if _user_caps:
            result.update(_user_caps)
    except (ImportError, AttributeError, TypeError, ValueError, OSError):
        pass
    _ovr = (
        _model_cap_overrides.get(model)
        or _model_cap_overrides.get(_m_low)
        or _model_cap_overrides.get(_prefix)
        or _model_cap_overrides.get(_prefix_low)
    )
    if _ovr:
        for _k in ("thinking", "tool_call", "vision", "audio"):
            if _k in _ovr:
                result[_k] = bool(_ovr[_k])
    return result


def _model_thinking_default(model_name: str) -> bool:
    """Resolve default thinking capability for model_name (profile -> gguf_meta)."""
    prof = _model_profile(model_name)
    if "thinking" in prof:
        return bool(prof["thinking"])
    try:
        from routing.model_automap import get_model_capabilities
        caps = get_model_capabilities(model_name)
        if "thinking" in caps:
            return bool(caps["thinking"])
    except (ImportError, AttributeError, TypeError, ValueError, OSError) as _exc:
        _smp_log.debug("thinking capability fallback for %s failed: %s", model_name, _exc)
    return False


def model_supports_thinking(model_name: str) -> bool:
    """Return True when model_name natively supports thinking/reasoning."""
    if _model_thinking_default(model_name):
        return True
    prof = _model_profile(model_name)
    if prof.get("thinking") is False:
        return False
    try:
        from backend.gguf_meta import get_effective_reasoning_info
        return str(get_effective_reasoning_info(model_name).get("mode") or "none") != "none"
    except (ImportError, OSError, ValueError, TypeError, AttributeError):
        return False


def resolve_agent_sampling(
    model_name: str,
    *,
    agent: object | None = None,
    temperature_override: float | None = None,
    thinking_override: bool | None = None,
    thinking_budget_override: int | None = None,
    settings: dict | None = None,
    role: str = "",
    mode: str = "",
    fallback_temp: float = 0.3,
    default_cap: float = 0.2,
    use_agent_temperature: bool = True,
) -> tuple[float, bool, int, dict]:
    """Resolve (temperature, thinking, thinking_budget, sampler) for an agent call.

    - thinking=None inherits the model capability (_model_profile / gguf_meta).
    - temperature=None ("Model Default") resolves from get_sampling_profile().
    - Returns a sampler dict with resolved presence_penalty and aligned repeat keys.
    """
    raw_think = thinking_override
    if raw_think is None and agent is not None:
        raw_think = getattr(agent, "thinking", None)
    _supports_think = model_supports_thinking(model_name)
    eff_think = _supports_think if raw_think is None else bool(raw_think)

    raw_budget = thinking_budget_override
    if raw_budget is None and agent is not None:
        raw_budget = getattr(agent, "thinking_budget", 0)
    try:
        eff_budget = max(0, int(raw_budget or 0))
    except (TypeError, ValueError):
        eff_budget = 0

    _raw_user_eff = normalize_reasoning_effort((settings or {}).get("reasoning_effort"))
    _effort_settings = settings if role in _EFFORT_USER_ROLES else None
    _user_eff = normalize_reasoning_effort((_effort_settings or {}).get("reasoning_effort"))
    if _raw_user_eff == "none" and role in _EFFORT_NONE_ROLES:
        eff_think = False
        eff_budget = 0
        _effort_settings = settings
    elif _user_eff == "none":
        eff_think = False
        eff_budget = 0
    elif is_positive_effort(_user_eff) and _supports_think:
        eff_think = True

    smp = get_sampling_profile(model_name, thinking=eff_think, settings=settings, mode=mode)
    _resolved_eff = resolve_reasoning_effort(
        _effort_settings, smp, thinking=eff_think, model_name=model_name,
    )
    if _resolved_eff:
        smp["reasoning_effort"] = _resolved_eff
    else:
        smp.pop("reasoning_effort", None)
    smp["presence_penalty"] = resolve_presence_penalty(
        smp, model_name, thinking=eff_think, settings=settings, mode=mode, default_cap=default_cap,
    )

    raw_temp = temperature_override
    if raw_temp is None and agent is not None and use_agent_temperature:
        raw_temp = getattr(agent, "temperature", None)
    if raw_temp is not None:
        try:
            eff_temp = float(raw_temp)
        except (TypeError, ValueError):
            eff_temp = float(smp.get("temperature", fallback_temp))
    else:
        eff_temp = float(smp.get("temperature", fallback_temp))
    smp["temperature"] = eff_temp
    return eff_temp, eff_think, eff_budget, smp
