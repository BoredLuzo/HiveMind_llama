"""Ask a running llama-server which thinking levels its chat template takes.

Reading the template text only gives a good guess for wordings that are already
known. The server renders the template itself, so this also works for models
that came out after this code was written. Rendering needs no GPU time.
"""
from __future__ import annotations

import asyncio
import logging

import httpx
from utils.httpx_utils import LOCAL_HTTP as _LOCAL_HTTP

from backend.gguf_meta import get_effective_reasoning_info, replace_reasoning_info

logger = logging.getLogger("llama_manager")

_WORDS = ("minimal", "low", "medium", "high", "xhigh", "max")
_NAMES = ("low", "medium", "high", "max")
_NONSENSE = "qqqq"


async def learn_effort_levels(port: int, model: str) -> None:
    """Correct what is known about a model's levels, once per model file."""
    try:
        info = await asyncio.to_thread(get_effective_reasoning_info, model)
        if info["mode"] != "effort" or info.get("asked_server"):
            return
        async with httpx.AsyncClient(**_LOCAL_HTTP, timeout=4.0) as client:
            new = await asyncio.wait_for(_ask(client, port, info), timeout=8.0)
    except (httpx.HTTPError, asyncio.TimeoutError, OSError, ValueError, TypeError, KeyError) as exc:
        logger.debug("[EFFORT] %s: server not asked: %s", model, exc)
        return
    if new is None:
        return
    replace_reasoning_info(model, new)
    if new["levels"] != info["levels"]:
        logger.info("[EFFORT] %s takes %s (template text suggested %s)",
                    model, ", ".join(new["levels"]), ", ".join(info["levels"]))


async def _ask(client: httpx.AsyncClient, port: int, info: dict) -> dict | None:
    from core.model_sampling import EFFORT_SCALE

    async def render(**kwargs: object) -> str | None:
        """The finished prompt, None if the template refuses the values."""
        resp = await client.post(
            f"http://127.0.0.1:{port}/apply-template",
            json={"messages": [{"role": "user", "content": "hi"}], "chat_template_kwargs": kwargs})
        return str(resp.json().get("prompt") or "") if resp.status_code == 200 else None

    if not await render(enable_thinking=True):
        return None  # engine without this endpoint
    values = (*_WORDS, _NONSENSE, 0.3, 0.6)
    prompts: dict[object, str | None] = dict(zip(values, await asyncio.gather(
        *(render(enable_thinking=True, reasoning_effort=v) for v in values))))
    nonsense = prompts[_NONSENSE]
    # A template that prints any text does not say what the model understands.
    prints_anything = nonsense is not None and _NONSENSE in nonsense
    # Words the template treats in their own way.
    known = [w for w in _WORDS if prompts[w] not in (None, nonsense)]
    new = {**info, "asked_server": True}
    off = [lvl for lvl in info["levels"] if lvl == "none"]
    if not prints_anything:
        numbers = None not in (prompts[0.3], prompts[0.6]) and prompts[0.3] != prompts[0.6]
        if numbers:
            new["takes_numbers"] = "model"
        if not known:
            # No word makes a difference: send every name as a number or nothing.
            new["wire_map"] = {w: str(EFFORT_SCALE[w]) for w in _NAMES} if numbers else {}
            new["levels"] = off + list(_NAMES)
            if not numbers:
                new.update(mode="binary", levels=["none", "on"], takes_numbers="")
        else:
            wire = {"max": "xhigh"} if "xhigh" in known and "max" not in known else {}
            names = {*known, *wire} - {"xhigh"}
            new["wire_map"] = wire
            if nonsense is not None:
                # Unknown words are fine here, so only add what is really missing.
                have = {prompts.get(info.get("wire_map", {}).get(lvl, lvl)) for lvl in info["levels"]}
                names = {w for w in names if prompts[wire.get(w, w)] not in have} | {*info["levels"]}
                new["wire_map"] = {**info.get("wire_map", {}), **wire}
            new["levels"] = off + [w for w in _WORDS if w in names]
    if info.get("accepts_none_effort"):
        new["accepts_none_effort"] = await render(enable_thinking=False, reasoning_effort="none") is not None
    return new
