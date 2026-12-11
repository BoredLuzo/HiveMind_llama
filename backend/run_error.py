"""What the chat shows when a run fails: one plain reason and one next step."""
from __future__ import annotations

import json
import re

from .model_ready import LOAD_ERRORS, short_load_error

_RETRY = "Retry. If it happens again, "
# First match wins. (pattern, reason, next step)
_KNOWN = (
    (r"exceed\w*[^.\n]*context|context (?:overflow|size|length|window|could not be compressed|leaves no room)|prompt is too long",
     "The conversation does not fit into the model's context.",
     "Raise the context in the Agents tab, or continue in a new chat."),
    (r"out ?of ?(?:device|host)? ?memory|failed to allocate|alloc\w* failed",
     "The GPU ran out of memory while the model was answering.",
     "Lower the context in the Agents tab, pick a smaller model, or close other "
     "programs that use the GPU. Then retry."),
    (r"device ?(?:was )?lost|device removed",
     "The graphics driver reset while the model was answering.",
     _RETRY + "update the graphics driver and lower the context."),
    (r"empty answer",
     "The model returned an empty answer.",
     "Retry. If it happens again, start a new chat or pick another model."),
    (r"JSON parse error",
     "The model kept writing broken tool calls.",
     "Retry with a smaller task, or use a stronger model."),
    (r"reasoning.?effort",
     "The model does not accept this effort setting.",
     "Set Effort to Auto and retry."),
    (r"\b503\b|loading model",
     "The model server is still busy loading.",
     "Wait a moment, then retry."),
    (r"timed? ?out|timeout",
     "The model did not answer in time.",
     _RETRY + "use a smaller model or a shorter task."),
    (r"unreachable|disconnected|interrupted|peer closed|connection|readerror",
     "The model server stopped while the model was answering.",
     _RETRY + "lower the context or pick a smaller model."),
)


def _server_message(text: str) -> str:
    """The sentence inside a llama-server error body, else ''."""
    start = text.find("{")
    if start >= 0:
        try:
            err = json.loads(text[start:]).get("error")
            return str(err.get("message") or "") if isinstance(err, dict) else str(err or "")
        except (ValueError, AttributeError):
            pass
    m = re.search(r'"message"\s*:\s*"([^"]+)', text)
    return m.group(1) if m else ""


def explain_error(exc: BaseException | str | None) -> str:
    """Reason and next step, two lines. The raw error belongs in the log."""
    if isinstance(exc, LOAD_ERRORS):
        return short_load_error(exc)
    name = "" if isinstance(exc, str) or exc is None else type(exc).__name__
    text = str(exc or "")
    for pattern, reason, fix in _KNOWN:
        if re.search(pattern, f"{name}: {text}", re.IGNORECASE):
            return f"{reason}\n{fix}"
    http = re.search(r"(?:HTTP|llama-server) (\d{3})", text)
    if http:
        said = _server_message(text)[:200]
        return (f"The model server reported an error (HTTP {http.group(1)})"
                f"{': ' + said if said else '.'}\n{_RETRY}restart HiveMind.")
    short = " ".join(text.split())[:200]
    return (f"HiveMind hit an unexpected error: {short or name or 'unknown'}\n"
            f"{_RETRY}restart HiveMind. Details are in logs/hivemind.log.")
