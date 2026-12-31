# -*- coding: utf-8 -*-
"""Duplex: a spoken conversation with a model.

The engine hears and speaks: it offers the WebSocket /v1/realtime with the
messages of the OpenAI Realtime API, as llama.cpp does. HiveMind loads the
model, gives it the Direct prompt, the Direct tools and the end of the chat,
passes every message on at once and runs the tools. The page
(static/js/talk.js) records, plays and writes the chat.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from datetime import datetime
from types import SimpleNamespace

from starlette.websockets import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from backend.run_error import explain_error
from infra import run_control

logger = logging.getLogger("hivemind.talk")

# The engine reads prompt and chat before it can answer: scale the history
# window with the model context and keep the opening turn anchored.
_CHAT_TOKENS_MIN = 1500
_CHAT_TOKENS_MAX = 6000
_RESULT_TOKENS = 2000
_STEP_S = 60.0  # the engine has this long for each step until the talk is open
_NOT_SPOKEN = {"ask_user", "task_complete"}  # the model just asks; a talk has no end to report

# Everything the model writes is spoken, so what has to be read takes this way into the chat.
_SHOW = {"type": "function", "function": {
    "name": "show_text",
    "description": "Show text in the chat instead of speaking it: code, commands, links, tables, anything to read or copy.",
    "parameters": {"type": "object", "required": ["text"], "properties": {
        "text": {"type": "string", "description": "The complete text in Markdown, code in a fenced block"}}}}}
_SHOW_NOTE = (
    " Code, commands, links and tables cannot be spoken: call show_text with the complete text and say in one short "
    "sentence what it is. The user sees nothing of them otherwise, so never just say that you wrote something."
)

# for an engine that does not bring its own instructions
_SPOKEN = (
    "You talk with the user by voice: what you write is spoken aloud. Write plain spoken sentences, "
    "no lists, no markdown, no emojis. Start with one short sentence, then add one or two more only if "
    "they help. The user's words come from speech recognition and may contain small mistakes. If your "
    "last answer ends with [interrupted], the user cut you off there: just react to what they say now, "
    "and never write [interrupted] yourself."
)


class TalkError(RuntimeError):
    """The conversation cannot go on. The text is for the user."""


def engines() -> list[dict]:
    """The models that can hold a conversation; ``file`` is the profile of an own engine."""
    from backend.custom_engine import is_custom_engine_model
    from backend.llama_models import list_available_models
    from model_configs.models_registry import find_profile_file, get_profile
    found = []
    for name in list_available_models():
        if ((get_profile(name) or {}).get("capabilities") or {}).get("realtime"):
            file = find_profile_file(name) if is_custom_engine_model(name) else None
            found.append({"name": name, "file": file.name if file else ""})
    return found


async def status(cfg: dict) -> dict:
    """What the Duplex part of the Voice card shows."""
    from backend.custom_engine import custom_engine_profile, user_file_problems
    from backend.llama_client import manager
    from backend.model_ready import first_model_problem
    model, problem = str(cfg.get("duplex_model") or ""), ""
    if model:
        port = custom_engine_profile(model).get("external_port")
        if not_ready := await first_model_problem([model]):
            problem = f"{not_ready.reason} {not_ready.fix}"
        elif port and not await manager._port_alive(int(port)):
            problem = f"Nothing answers on port {port}. Start your engine."
    return {"model": model, "problem": problem, "engines": await asyncio.to_thread(engines),
            "files": await asyncio.to_thread(user_file_problems)}


def add_running_engine(name: str, port: int) -> str:
    """Write the profile for a server that the user starts. Returns the model name."""
    from model_configs import models_registry
    name = name.strip()
    name, _ = models_registry._validate_user_slug(name if not name or ":" in name else f"{name}:custom")
    if models_registry.find_profile_file(name):
        raise ValueError(f"There is already a model called {name}.")
    if not 1024 <= port <= 65535:
        raise ValueError("The port must be a number from 1024 to 65535.")
    models_registry.save_user_profile(name, {
        "model": name, "external_port": port, "capabilities": {"tool_call": True, "realtime": True}})
    return name


_talk_closing = 0


async def talk(page: WebSocket, chat_id: str) -> None:
    """Hold one conversation until the page, the engine or a stop ends it."""
    global _talk_closing
    lock = run_control.get_top_run_lock()
    if lock.locked():
        if not _talk_closing:
            await _say_why(page, TalkError("A run is still working. Start the conversation when it is done."))
            return
        try:
            await asyncio.wait_for(lock.acquire(), timeout=2.5)
        except asyncio.TimeoutError:
            await _say_why(page, TalkError("A run is still working. Start the conversation when it is done."))
            return
    else:
        await lock.acquire()
    # a run like any other: others wait for it, automations too, and Stop ends it
    closing_marked = False
    try:
        run_id = f"{int(time.time())}-{uuid.uuid4().hex[:8]}"
        stop = run_control._register_abort(run_id)
        run_control.set_active_top_run_id(run_id)
        held = _Talk(page, chat_id, run_id)
        ends: list[asyncio.Task] = []
        try:
            if chat_id:
                await run_control.claim_chat_run(chat_id, run_id)
            ends = [asyncio.create_task(c) for c in (held.hold(), held.listen(), stop.wait())]
            await asyncio.wait(ends, return_when=asyncio.FIRST_COMPLETED)
            if ends[0].done() and (problem := ends[0].exception()):
                logger.warning("[TALK] ended: %s: %s", type(problem).__name__, problem)
                await _say_why(page, problem)
        finally:
            _talk_closing += 1
            closing_marked = True
            stop.set()  # also for a tool that is still working
            for task in (*ends, *held.tasks):
                task.cancel()
            run_control.set_active_top_run_id("")
            run_control._unregister_abort(run_id)
            await asyncio.gather(*ends, *held.tasks, return_exceptions=True)
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):  # the page left first
                await page.close()
    finally:
        lock.release()
        if closing_marked:
            _talk_closing = max(0, _talk_closing - 1)


async def _say_why(page: WebSocket, problem: BaseException) -> None:
    text = str(problem) if isinstance(problem, TalkError) else explain_error(problem)
    with contextlib.suppress(Exception):  # the page may be the one that is gone
        await page.send_json({"type": "talk.error", "message": text})


class _Talk:
    def __init__(self, page: WebSocket, chat_id: str, run_id: str) -> None:
        self.page, self.chat_id, self.run_id = page, chat_id, run_id
        self.engine = None
        self.tasks: set[asyncio.Task] = set()
        self.calls: dict[str, list[asyncio.Task]] = {}  # response id -> its tools
        self.names: dict[str, str] = {}       # call id -> tool
        self.one_tool = asyncio.Lock()        # a run has one approval card

    async def listen(self) -> None:
        """Everything the page sends is for the engine: sound, typed text, what was heard."""
        async for text in self.page.iter_text():
            if self.engine is not None:
                with contextlib.suppress(ConnectionClosed):  # hold() says so
                    await self.engine.send(text)

    async def hold(self) -> None:
        from backend.custom_engine import is_custom_engine_model
        from backend.llama_client import manager
        from backend.llama_models import resolve_mmproj_path
        from backend.model_ready import first_model_problem
        from core import state
        from core.direct_runner import unpin_previous_direct_model

        model = str(state.settings.get("duplex_model") or "") if state.settings.get("duplex_enabled") else ""
        if not model:
            raise TalkError("Duplex is off. Turn it on and choose an engine: Configs, Voice, Duplex.")
        if problem := await first_model_problem([model]):
            raise problem
        _ws_live = bool(state._WEBSEARCH_AVAILABLE)
        if _ws_live and state.settings.get("duo_websearch_enabled", False):
            try:
                from tools import websearch as _ws_mod
                _ws_live = await _ws_mod.searxng_reachable()
            except (ImportError, AttributeError):
                _ws_live = False
        self.ctx = SimpleNamespace(
            settings=state.settings, websearch_available=_ws_live,
            workspace=self._workspace(state.settings),
            get_num_ctx=lambda m, role: state._get_num_ctx_with_source(m, role)[0])
        await unpin_previous_direct_model(model)
        port = await manager.ensure_loaded(
            model, num_ctx=self.ctx.get_num_ctx(model, "direct") or 8192,
            # llama.cpp hears through the projector; asking for one that is not there loads the model anew each time
            vision=not is_custom_engine_model(model) and bool(await asyncio.to_thread(resolve_mmproj_path, model)))
        self.slot = manager.get_slot_by_port(port)  # None: the user runs this engine
        pin = self.slot is not None and not self.slot.pinned
        if pin:
            self.slot.set_pinned(True)  # no other load may push the engine out
        try:
            engine = await self._connect(port, model)
            try:
                await self._open(engine, model)
                await self._pass_on(engine)
                raise TalkError("The engine ended the conversation.")
            except ConnectionClosed as exc:
                raise TalkError("The connection to the engine broke off.") from exc
            finally:
                await engine.close()
        finally:
            if pin:
                manager.clear_pin(model)

    def _workspace(self, settings: dict) -> str:
        from context.chat import get_chat_workspace
        return get_chat_workspace(self.chat_id) or str(settings.get("workspace") or "")

    async def _connect(self, port: int, model: str):
        try:
            return await connect(
                f"ws://127.0.0.1:{port}/v1/realtime", proxy=None, compression=None,
                max_size=None, ping_interval=None, open_timeout=_STEP_S)
        except InvalidStatus as exc:
            code = exc.response.status_code
            if code == 503:
                raise TalkError(f"The engine of {model} is not ready to talk yet. Try again in a moment.") from exc
            raise TalkError(
                f"{model} cannot hold a conversation: its engine has no /v1/realtime (HTTP {code}).") from exc

    async def _open(self, engine, model: str) -> None:
        async def answer(*kinds: str) -> dict:
            while True:
                msg = json.loads(await asyncio.wait_for(engine.recv(), _STEP_S))
                if msg.get("type") in kinds:
                    return msg

        async def update(session: dict) -> dict:
            await engine.send(json.dumps({"type": "session.update", "session": session}))
            return await answer("session.updated", "error")

        created = (await answer("session.created")).get("session") or {}
        prompt, tools = await asyncio.to_thread(self._prompt_and_tools, model, created.get("instructions") or _SPOKEN)
        session = {"type": "realtime", "instructions": prompt, "output_modalities": ["text", "audio"],
                   "max_output_tokens": 4096}  # a file or a piece of code is longer than what is spoken
        if tools:
            session["tools"] = tools
        ready = await update(session)
        if ready["type"] == "error":
            raise TalkError("The engine did not accept the conversation: "
                            + str((ready.get("error") or {}).get("message") or "no reason given"))
        # on its own: an engine that does not listen for pauses may refuse it, then the user holds the button
        free = await update({"type": "realtime", "audio": {"input": {"turn_detection": {"type": "server_vad"}}}})
        audio = (ready.get("session") or {}).get("audio") or created.get("audio") or {}
        heard = ((free.get("session") or {}).get("audio") or {}).get("input") or {}

        def rate(side: str, default: int) -> int:
            return int(((audio.get(side) or {}).get("format") or {}).get("rate") or default)

        self._before_tools()
        self.engine = engine  # from here on the page is heard
        await self.page.send_json({
            "type": "talk.ready", "run_id": self.run_id, "model": model, "hands_free": bool(heard.get("turn_detection")),
            "in_rate": rate("input", 16000), "out_rate": rate("output", 24000)})
        logger.info("[TALK] open run=%s model=%s hands_free=%s tools=%d",
                    self.run_id, model, bool(heard.get("turn_detection")), len(tools))

    def _prompt_and_tools(self, model: str, spoken: str) -> tuple[str, list[dict]]:
        """What the engine gets once. It never changes during the talk, or the engine would read all of it again."""
        from context.chat import history_seed_provenance
        from context.chat_util import get_effective_prompt
        from context.history_window import pick_turns
        from core import state
        from core.direct_runner import (
            _DIRECT_WS_NOTE, _direct_tool_list, _direct_tools_note, _resolve_direct_workspace, _tool_names,
            direct_tool_mode)
        from hive_functions.soul_engine import build_soul_prompt_layer, load_soul
        cfg = self.ctx.settings
        self.mode = direct_tool_mode(cfg) if cfg.get("direct_tools_enabled", True) else ""
        self.dir, self.lock, _ = _resolve_direct_workspace(self.ctx)
        tools = [t for t in (_direct_tool_list(self.ctx, model, self.mode) if self.mode else [])
                 if t["function"]["name"] not in _NOT_SPOKEN]
        if tools:
            tools.append(_SHOW)
            spoken += _SHOW_NOTE
        self.tools = _tool_names(tools)
        prompt = "\n\n".join(filter(None, (
            build_soul_prompt_layer(load_soul(state._HIVEMIND_ROOT / "server.py"), style_only=True),
            get_effective_prompt("direct", cfg.get("active_preset")))))
        if "web_search" in self.tools:
            prompt += _DIRECT_WS_NOTE
        if tools:
            prompt += _direct_tools_note(self.tools, workspace=self.dir, workspace_unlocked=self.lock is None, spoken=True)
        if memory := state.pipeline.memory.as_context_string():
            prompt += "\n\n" + memory
        prompt += f"\n\nToday is {datetime.now().strftime('%A, %Y-%m-%d')}.\n\n=== SPOKEN CONVERSATION ===\n{spoken}"
        ctx_size = int(self.ctx.get_num_ctx(model, "direct") or 8192)
        chat_budget = min(_CHAT_TOKENS_MAX, max(min(_CHAT_TOKENS_MIN, ctx_size // 2), ctx_size // 4))
        seed = history_seed_provenance(self.chat_id, limit=1000)[0] if self.chat_id else []
        pick = pick_turns(seed, chat_budget, anchor=True, anchor_max_tokens=chat_budget // 2)
        lines = [f"{'User' if t['role'] == 'user' else 'You'}: {t['content']}" for t in pick.anchor]
        if pick.dropped:
            lines.append(f"[{len(pick.dropped)} earlier messages of this chat omitted here]")
        lines += [f"{'User' if t['role'] == 'user' else 'You'}: {t['content']}" for t in pick.recent]
        if lines:
            prompt += "\n\n=== THE CHAT SO FAR ===\n" + "\n".join(lines)
        return prompt, [{"type": "function", **t["function"]} for t in tools]

    def _before_tools(self) -> None:
        """What every tool of this talk shares, set where their tasks start."""
        from tools.runner import _tool_loop_emit, init_run_budgets, init_run_file_tracking
        from tools.workspace import new_transaction
        init_run_budgets(run_id=self.run_id, pause_timeout_s=600)
        init_run_file_tracking(self.run_id)
        _tool_loop_emit.set(self.page.send_json)  # approval cards
        new_transaction().begin()                 # undo_last

    async def _pass_on(self, engine) -> None:
        async for text in engine:
            await self.page.send_text(text)
            msg = json.loads(text)
            kind = msg.get("type")
            if kind == "response.output_item.added":
                item = msg.get("item") or {}
                if item.get("type") == "function_call":
                    self.names[item.get("call_id")] = item.get("name")
            elif kind == "response.function_call_arguments.done":
                self._start_tool(msg)
            elif kind == "response.done":
                if self.slot is not None and self.slot.pinned:
                    self.slot.set_pinned(True)  # a pin runs out after 30 minutes
                if calls := self.calls.pop((msg.get("response") or {}).get("id"), None):
                    self._spawn(self._send_results(calls))

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def _start_tool(self, msg: dict) -> None:
        """At once: the voice still says what it is going to do."""
        from core.tool_loop import _parse_tool_args
        call_id = msg.get("call_id")
        name = str(msg.get("name") or self.names.get(call_id) or "")
        args = _parse_tool_args(msg.get("arguments") or "{}")
        self.calls.setdefault(msg.get("response_id"), []).append(
            self._spawn(self._run_tool(call_id, name, args)))

    async def _run_tool(self, call_id: str, name: str, args: dict) -> dict:
        from context.history_window import cut_middle
        from core.tool_loop import strip_ui_diff
        from sse.events import make_tool_call_event, make_tool_result_event
        from tools.runner import _run_inline_tool
        async with self.one_tool:
            if name == "show_text" and name in self.tools:
                text = str(args.get("text") or "").strip()
                await self.page.send_json({"type": "talk.show", "text": text})
                return {"type": "function_call_output", "call_id": call_id,
                        "output": "The user sees it in the chat now." if text
                        else "[TOOL_ERROR] show_text: the text is missing or was cut off"}
            await self.page.send_json(make_tool_call_event(name, args))
            try:
                if name not in self.tools:
                    raise ValueError("there is no such tool in this conversation")
                result = str(await _run_inline_tool(
                    name, args, workspace_lock=self.lock, workspace_dir=self.dir, tool_mode=self.mode,
                    include_websearch="web_search" in self.tools, include_git="git_status" in self.tools))
            except Exception as exc:  # the engine waits for a result, whatever happens
                logger.warning("[TALK] tool %s failed: %s", name, exc)
                result = f"[TOOL_ERROR] {name}: {exc}"
            await self.page.send_json(make_tool_result_event(name, result))
        return {"type": "function_call_output", "call_id": call_id,
                "output": cut_middle(strip_ui_diff(result), _RESULT_TOKENS)}

    async def _send_results(self, calls: list[asyncio.Task]) -> None:
        """All results of one answer together, then the engine goes on once."""
        try:
            for item in await asyncio.gather(*calls):
                await self.engine.send(json.dumps({"type": "conversation.item.create", "item": item}))
            await self.engine.send(json.dumps({"type": "response.create"}))
        except ConnectionClosed:
            logger.debug("[TALK] engine closed before tool results were sent")
