# -*- coding: utf-8 -*-
"""Models that came out after this code: nothing here may depend on a name list.

Run: python tests/test_unknown_models.py
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from unittest import mock

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import effort_probe, gguf_meta, llama_config, llama_vram_table  # noqa: E402
from core import model_sampling as ms  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


class Refused(Exception):
    pass


def one_of(*words, default):
    def render(v):
        if v is not None and v not in words:
            raise Refused
        return f"level {v or default}"
    return render


def scale(v):
    if isinstance(v, str):
        if v not in ("low", "high"):
            raise Refused
        v = {"low": 0.2, "high": 0.9}[v]
    return f"effort {v}"


def number_only(v):
    return f"effort {v if isinstance(v, float) else 0.0}"


# What a template does with the effort, and what HiveMind must end up with:
# (renderer, levels it offers, what "high" and "max" are sent as, exact number)
STYLES = {
    "own list": (one_of("low", "medium", "high", "xhigh", default="high"),
                 ["none", "low", "medium", "high", "max"], "high", "xhigh", False),
    "short list": (one_of("low", "high", default="low"), ["none", "low", "high"], "high", "high", False),
    "own words": (one_of("fast", "deep", default="fast"), ["none", "on"], "", "", False),
    "scale": (scale, ["none", "low", "high"], "high", "high", True),
    "numbers only": (number_only, ["none", "low", "medium", "high", "max"], 0.9, 0.99, True),
    "prints any text": (lambda v: f"Reasoning: {v}", ["none", "low", "medium", "high"], "high", "high", False),
    "ignores it": (lambda v: "same", ["none", "on"], "", "", False),
}
GUESS = {"mode": "effort", "levels": ["none", "low", "medium", "high"], "accepts_none_effort": False,
         "supports_enable_thinking": True, "template_default": None, "takes_numbers": ""}


def server(render, calls):
    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if render is None:
            return httpx.Response(404)
        try:
            kwargs = json.loads(request.content)["chat_template_kwargs"]
            return httpx.Response(200, json={"prompt": "<user>hi " + render(kwargs.get("reasoning_effort"))})
        except Refused:
            return httpx.Response(500, json={"error": "template"})
    real = httpx.AsyncClient
    return mock.patch.object(effort_probe.httpx, "AsyncClient",
                             lambda **_kw: real(transport=httpx.MockTransport(handle)))


def effort_levels(folder: Path):
    path = folder / "future.gguf"
    path.write_bytes(b"GGUF")
    name = str(path)
    for style, (render, levels, high, top, exact) in STYLES.items():
        gguf_meta._REASONING_INFO_CACHE.clear()
        gguf_meta._SERVER_REASONING_INFO.clear()
        calls: list[str] = []
        with mock.patch.object(gguf_meta, "inspect_template_reasoning", return_value=dict(GUESS)), \
                mock.patch.object(ms, "_model_profile", return_value={"thinking": True}), \
                mock.patch.object(ms, "model_supports_thinking", return_value=True), server(render, calls):
            asyncio.run(effort_probe.learn_effort_levels(1, name))
            info = gguf_meta.get_effective_reasoning_info(name)
            check(f"{style}: the menu offers what the model takes", info["levels"] == levels, str(info))
            check(f"{style}: an exact number only counts if the model reads it",
                  (info["takes_numbers"] == "model") is exact, str(info))
            sent = {}
            for level in ("minimal", "low", "medium", "high", "max", "0.3"):
                body: dict = {}
                ms.set_effort(body, ms.clamp_reasoning_effort_for_model(name, level))
                sent[level] = body.get("reasoning_effort") or (body.get("chat_template_kwargs") or {}).get(
                    "reasoning_effort") or ""
            refused = []
            for level, value in sent.items():
                try:
                    render(value or None)
                except Refused:
                    refused.append(level)
            check(f"{style}: no level can break a run", not refused, f"{refused} {sent}")
            check(f"{style}: high and max arrive as the model knows them",
                  (sent["high"], sent["max"]) == (high, top), str(sent))
            asked = len(calls)
            ms.update_model_capability_overrides()  # saving a profile clears the first cache
            asyncio.run(effort_probe.learn_effort_levels(1, name))
            check(f"{style}: each model file is asked once", len(calls) == asked)

    gguf_meta._REASONING_INFO_CACHE.clear()
    gguf_meta._SERVER_REASONING_INFO.clear()
    with mock.patch.object(gguf_meta, "inspect_template_reasoning", return_value=dict(GUESS)), \
            mock.patch.object(ms, "_model_profile", return_value={"thinking": True}), server(None, []):
        asyncio.run(effort_probe.learn_effort_levels(1, name))
        check("a server without this function changes nothing",
              gguf_meta.get_effective_reasoning_info(name)["levels"] == GUESS["levels"])


def moe_memory():
    def experts(size_gb, card_gb, **meta):
        info = {"is_moe": True, "file_size_gb": size_gb, "block_count": 24, **meta}
        with mock.patch.object(gguf_meta, "read_gguf_metadata", return_value=info), \
                mock.patch.object(llama_config, "GPU_BACKEND", "vulkan"), \
                mock.patch.object(llama_vram_table, "_effective_total_vram_mib", return_value=card_gb * 1024):
            return llama_config.detect_moe_count("borealis-mini")

    check("an unknown MoE model too big for the card keeps its experts in RAM", experts(9.1, 8) == 24)
    check("it stays on the GPU when the card is big enough", experts(9.1, 16) == 0 and experts(5.0, 8) == 0)
    check("lookup tables that never go to the GPU do not count", experts(9.1, 8, engram_gb=4.0) == 0)
    check("a dense model is never treated as MoE", experts(9.1, 8, is_moe=False) == 0)


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        effort_levels(Path(tmp))
    moe_memory()
    sys.exit(h.finish("unknown_models"))
