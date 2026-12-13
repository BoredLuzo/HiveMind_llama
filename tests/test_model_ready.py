# -*- coding: utf-8 -*-
"""A model that cannot start: recognised up front, one attempt, reason at the end.

No version table is involved: the GGUF names its architecture and the llama
library lists the ones it supports, so an invented architecture works here too.

Run: python tests/test_model_ready.py
"""
from __future__ import annotations

import asyncio
import os
import struct
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import backend.llama_config as LC  # noqa: E402
import backend.model_ready as MR  # noqa: E402
from backend.llama_manager_utils import VRAMPreFlightError  # noqa: E402
from core import chat_shortcuts as CS  # noqa: E402
from core import chat_tools_route as CTR  # noqa: E402
from core import duo_coder_load as DCL  # noqa: E402
from core import stream as ST  # noqa: E402
from core.run_context import RunContext, run_model_problem  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check
KNOWN = b"\0llama\0qwen3\0gemma3\0"


def _gguf(path: Path, arch: str) -> Path:
    def _s(text: str) -> bytes:
        raw = text.encode()
        return struct.pack("<Q", len(raw)) + raw
    path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, 1)
                     + _s("general.architecture") + struct.pack("<I", 8) + _s(arch))
    return path


def _engine(root: Path, folder: str, lib: bytes) -> Path:
    d = root / folder
    d.mkdir(exist_ok=True)
    (d / ("llama.dll" if os.name == "nt" else "libllama.so")).write_bytes(lib)
    exe = d / "llama-server"
    exe.write_bytes(b"x")
    return exe


def _problem(model: str, path, engine: Path, profile: dict | None = None):
    with mock.patch("backend.llama_models.resolve_model_path", return_value=path), \
            mock.patch("backend.custom_engine.custom_engine_profile", return_value=profile or {}), \
            mock.patch.object(LC, "LLAMA_BIN", engine), \
            mock.patch.dict(os.environ, {"HIVEMIND_LLAMA_BIN": ""}):
        return MR.model_problem(model)


# ── 1. every permanent problem has its own answer ────────────────────────────
with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    brand_new = _gguf(root / "new.gguf", "neverseen9")
    usual = _gguf(root / "usual.gguf", "qwen3")
    part1 = _gguf(root / "big-00001-of-00002.gguf", "qwen3")
    old = _engine(root, "llama-b1000-bin", KNOWN)
    new = _engine(root, "llama-b2000-bin", KNOWN + b"neverseen9\0")
    odd = _engine(root, "llama-b3000-bin", b"packed differently")

    check("nothing selected", _problem("", None, old) is not None)
    check("file missing", _problem("m:1b", root / "gone.gguf", old) is not None)
    check("llama.cpp missing", _problem("m:1b", usual, root / "nope" / "llama-server") is not None)
    part = _problem("m:1b", part1, old)
    check("second part missing is named",
          part is not None and "big-00002-of-00002.gguf" in part.reason, str(part))
    unsupported = _problem("m:1b", brand_new, old)
    check("unknown architecture is refused without any table entry",
          unsupported is not None and "b1000" in unsupported.reason, str(unsupported))
    check("a newer llama.cpp accepts the same file", _problem("m:1b", brand_new, new) is None)
    check("a normal model passes", _problem("m:1b", usual, old) is None)
    check("an unreadable library never blocks", _problem("m:1b", brand_new, odd) is None)
    check("own engine skips the llama.cpp checks",
          _problem("m:1b", part1, old, {"server_bin": str(old)}) is None
          and _problem("m:1b", None, old, {"external_port": 9999}) is None)
    gone_bin = _problem("m:1b", usual, old, {"server_bin": str(root / "gone" / "my-server")})
    check("an own engine that is gone is named before the start",
          gone_bin is not None and "my-server" in gone_bin.reason, str(gone_bin))

    with mock.patch.object(MR, "model_problem", side_effect=lambda m: unsupported if m == "bad" else None):
        found = asyncio.run(MR.first_model_problem(["good", "good", "bad"]))
        none = asyncio.run(MR.first_model_problem(["good"]))
    check("a run reports the first model that cannot start", found is unsupported and none is None)

# ── 2. the server log names problems the architecture does not show ──────────
for line in ("llama_model_load: error loading model: missing tensor 'blk.0.x'",
             "unknown model architecture: 'abc'", "unknown pre-tokenizer type: 'abc'",
             "failed to load GGUF split from big-00002-of-00002.gguf"):
    check(f"permanent: {line[:44]}", MR.problem_from_log("m:1b", line) is not None)
for line in ("ErrorOutOfDeviceMemory", "couldn't bind HTTP server socket", ""):
    check(f"may work next time: {line[:40] or 'empty log'}", MR.problem_from_log("m:1b", line) is None)

long_log = MR.ModelLoadError("\n".join(f"log line {i}" for i in range(400)), short="It crashed.")
check("the chat never shows the server log",
      MR.short_load_error(long_log) == "It crashed."
      and len(MR.short_load_error(RuntimeError("\n".join("x" * 900 for _ in range(50))))) < 1000)

# ── 3. no pointless attempts ─────────────────────────────────────────────────
NOT_READY = MR.ModelNotReadyError("reason", "fix")


def _load_attempts(error: Exception) -> tuple[int, str]:
    events: list = []

    async def _emit(ev):
        events.append(ev)
        return ev

    manager = SimpleNamespace(ensure_loaded=mock.AsyncMock(side_effect=error))
    state = DCL._DuoCoderPortCacheState()

    async def _go():
        gen = DCL._duo_resolve_coder_port_cache(
            SimpleNamespace(emit=_emit, settings={},
                            duo_config=SimpleNamespace(coder_tool_thinking=False)), state, exec_mdl="m:1b",
            _dtool_opts={"num_ctx": 4096}, _img_plan={}, _always_vision=False, _lsm3=manager)
        async for _ in gen:
            pass

    with mock.patch.object(DCL.asyncio, "sleep", new=mock.AsyncMock()):
        asyncio.run(_go())
    return manager.ensure_loaded.await_count, state.load_error


n, why = _load_attempts(NOT_READY)
check("permanent problem: one attempt", n == 1 and why == "reason\nfix", f"({n}, {why!r})")
n, why = _load_attempts(RuntimeError("busy"))
check("other failures are retried, last reason kept", n == 3 and why == "busy", f"({n}, {why!r})")

# ── 4. chat and pipeline end with exactly one done that carries the reason ───


def _run_mode(complexity: str, error: Exception) -> list[dict]:
    async def _emit(ev):
        return ev

    async def _check(_models):
        raise error

    ctx = RunContext()
    ctx.complexity, ctx.emit, ctx.model_problem = complexity, _emit, _check
    ctx.auto_memory_from_input = None
    ctx.done_event = lambda elapsed, reason, **extra: {"type": "done", "stop_reason": reason, **extra}

    async def _runner(c):
        yield await c.emit({"type": "status", "content": "starting"})
        await run_model_problem(c, ["m:1b"])

    async def _collect():
        return [ev async for ev in ST.run_stream_orchestrated(ctx)]

    with mock.patch.object(ST, "run_direct", _runner), mock.patch.object(ST, "run_pipeline", _runner):
        return asyncio.run(_collect())


NO_VRAM = VRAMPreFlightError("m:1b", 8192, 9000.0, 4000.0, "test", 0, False, "too big")
for mode in ("simple", "complex"):
    for error in (NOT_READY, NO_VRAM):
        done = [e for e in _run_mode(mode, error) if e["type"] == "done"]
        check(f"{mode} / {type(error).__name__}: one done with the reason",
              len(done) == 1 and done[0]["stop_reason"] == "model_load_failed"
              and bool(done[0].get("detail")), str(done))



def _run_tool_route() -> list[dict]:
    async def _emit(ev):
        return ev

    async def _check(_models):
        return NOT_READY

    state = CTR._ChatToolsRouteState(
        judge_toolsize="small", models_cache=["qwen3.5:2b"], user_input="list files",
        run_id="model-ready-test", emit=_emit, model_problem=_check,
        done_event=lambda elapsed, reason, **extra: {"type": "done", "stop_reason": reason, **extra})

    async def _collect():
        return [ev async for ev in CTR._chat_tools_route(state)]

    session = SimpleNamespace(add_to_session=lambda *_a: None)
    with mock.patch.object(CTR._state, "memory", session), \
            mock.patch.object(CTR, "_make_messages", return_value=[]):
        return asyncio.run(_collect())


done = [e for e in _run_tool_route() if e["type"] == "done"]
check("tool route: one done with the reason",
      len(done) == 1 and done[0]["stop_reason"] == "model_load_failed"
      and done[0].get("detail") == "reason\nfix", str(done))



# ── 5. "Who are you?" lists every role, also one without a model ─────────────
def _self_question(direct_model: str) -> tuple[list[dict], list[str]]:
    prompts: list[str] = []

    async def _emit(ev):
        return ev

    async def _answer(_model, messages, *_a, **_kw):
        prompts.append(str(messages))
        yield "I am HiveMind."

    def _agent(name: str, model: str) -> SimpleNamespace:
        return SimpleNamespace(name=name, model=model, temperature=0.3, max_tokens=100,
                               thinking=False, thinking_budget=0)

    pipeline = SimpleNamespace(
        agents={"direct": _agent("Direct", direct_model), "judge": _agent("Judge", "")},
        _is_list_memory_request=lambda _t: False, _is_forget_request=lambda _t: False,
        _is_memory_request=lambda _t: False, _is_self_question=lambda _t: True)
    memory = SimpleNamespace(list_memories=lambda: [], add_to_session=lambda *_a: None)
    state = CS._ChatShortcutState(
        user_input="Who are you?", run_id="model-ready-self", run_settings={},
        carry={"emit": _emit, "_done_event": lambda elapsed, reason, **extra:
               {"type": "done", "stop_reason": reason, **extra}})

    async def _collect():
        return [ev async for ev in CS._chat_memory_shortcuts(state)]

    with mock.patch.object(CS._state, "pipeline", pipeline), \
            mock.patch.object(CS._state, "memory", memory), \
            mock.patch.object(CS, "registry_all", return_value={}), \
            mock.patch.object(CS, "get_learned_config", side_effect=lambda _p, m, _a: None if m else 1 / 0), \
            mock.patch.object(CS, "read_learning_log", return_value=[]), \
            mock.patch.object(CS, "first_model_problem",
                              new=mock.AsyncMock(side_effect=lambda m: None if m[0] else NOT_READY)), \
            mock.patch.object(CS, "_make_messages", side_effect=lambda _p, system, *_a: [system]), \
            mock.patch("core.llm_stream._pipeline_chat_stream", _answer), \
            mock.patch.dict(sys.modules, {"server": SimpleNamespace(S_models_cache=[], THIS_FILE=ROOT / "server.py")}):
        return asyncio.run(_collect()), prompts


events, prompts = _self_question("m:1b")
check("self question: a role without a model does not crash it",
      events[-1].get("stop_reason") == "self_query_completed" and "Judge" in prompts[0], str(events[-1]))
events, prompts = _self_question("")
check("self question: without a chat model the reason is shown",
      events[-1].get("stop_reason") == "model_load_failed" and events[-1].get("detail") == "reason\nfix"
      and not prompts, str(events[-1]))

sys.exit(h.finish("model_ready"))
