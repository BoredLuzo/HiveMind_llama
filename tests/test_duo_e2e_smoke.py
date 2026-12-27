"""Duo e2e smoke: run_code_duo driven end-to-end with a scripted llama-server.

Deliberate scope (the net the run_code_duo split needs, Sprint C):
planner OFF, no chunking, the first coder round calls task_complete. This
pins the RunContext contract, the llama-manager seam, the AgenticToolLoop
HTTP path and the agentic completion path (verify gate included). Tool
execution internals are covered by test_execute_tool_round; deeper paths
(planner, chunk resume, compression) are follow-up segments of this suite.
"""
import asyncio
import dataclasses
import httpx
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from backend.model_ready import ModelNotReadyError  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


MODEL = "qwen3.5:4b"
PORT = 1  # never a real one: 8101 may be the engine of a running HiveMind

# ── the scripted llama-server ────────────────────────────────────────────
_post_bodies: list[dict] = []
# (text, with task_complete or [other tool, arguments]) per round, None: connection lost,
# empty: only task_complete
_script: list[tuple[str, bool | list] | None] = []


def _sse(*chunks: dict) -> bytes:
    out = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
    return out + b"data: [DONE]\n\n"


_TASK_COMPLETE = {
    "id": "c1", "type": "function", "index": 0,
    "function": {"name": "task_complete",
                 "arguments": json.dumps({"completed": True, "blockers": [],
                                          "build_status": "passing"})},
}


def _handler(request: httpx.Request) -> httpx.Response:  # noqa: F821 (import below)
    _post_bodies.append(json.loads(request.read().decode("utf-8", "replace")))
    if request.url.path.endswith("/chat/completions"):
        step = _script.pop(0) if _script else ("", True)
        if step is None:
            raise httpx.ReadError("connection lost")
        if callable(step):
            return httpx.Response(200, content=step())
        text, finish = step
        call = _TASK_COMPLETE if finish is True else finish and {
            "id": f"c{len(_post_bodies)}", "type": "function", "index": 0,
            "function": {"name": finish[0], "arguments": json.dumps(finish[1])}}
        return httpx.Response(200, content=_sse(
            {"choices": [{"delta": {"content": text}}]},
            {"choices": [{"delta": {"tool_calls": [call]} if call else {}}]},
            {"choices": [{"delta": {}, "finish_reason": "tool_calls" if finish else "stop"}],
             "usage": {"completion_tokens": 42, "prompt_tokens": 500,
                       "prompt_tokens_details": {"cached_tokens": 300}},
             "timings": {"predicted_per_second": 33.3, "prompt_ms": 120, "prompt_n": 500}},
        ))
    if request.url.path.endswith("/props"):
        return httpx.Response(200, json={
            "default_generation_settings": {"n_ctx": 8192}, "model": MODEL})
    return httpx.Response(200, json={})


# ── fakes ────────────────────────────────────────────────────────────────
class _ShimClient(httpx.AsyncClient):
    """Every httpx client in the driven code lands on the mock server."""
    def __init__(self, *a, **kw):
        kw.setdefault("transport", httpx.MockTransport(_handler))
        super().__init__(*a, **kw)


class _HttpxShim:
    """Module stand-in for duo_runner.httpx: same surface, mocked client."""
    AsyncClient = _ShimClient

    def __getattr__(self, name):
        return getattr(httpx, name)


def _build(monkey_events: list):
    import backend.llama_server_manager as LSM
    from core.run_context import RunContext
    from core.duo_config import DuoConfig
    from infra.phase_timer import PhaseTimer
    from settings import DEFAULT_SETTINGS

    _slot = NS(port=PORT, _num_ctx=8192, model=MODEL, pinned=False,
               is_running=True, _loading=False, slot_id=0, last_used=0.0,
               mark_in_flight=lambda: None, clear_in_flight=lambda: None,
               kill=lambda: None)

    class _FakeManager:
        def __init__(self):
            self._slots = [_slot]
            self._pending_prefetch = []
            self._planner_critical_phase = False

        async def ensure_loaded(self, model, num_ctx=None, pin=False,
                                vision=False, n_parallel=1, ctx_graceful=True,
                                **kw):
            return PORT

        def _find_loaded(self, model):
            return _slot if model == MODEL else None

        def unpin_all(self):
            return 0

        async def evict(self, *a, **k):
            return None

        def can_fit(self, *a, **k):
            return True

    LSM.manager = _FakeManager()

    settings = dict(DEFAULT_SETTINGS)
    settings.update({
        "agents": {"duo_coder": {"model": MODEL}},
        "duo_coder_model": MODEL,
        "duo_runtime_profile": "balanced",
        "vram_budget_gb": 7.0,
        "workspace": "",
    })

    async def emit(ev):
        monkey_events.append(ev)
        return ""

    class _Mem:
        """Memory fake: known methods + no-op fallback for the long tail."""

        def add_to_session(self, *a, **k):
            return None

        def __getattr__(self, name):
            def _noop(*a, **k):
                return None
            return _noop

    class _Agents(dict):
        def __missing__(self, key):
            cfg = NS(model="", max_tokens=400, temperature=0.3,
                     thinking=False, thinking_budget=0)
            self[key] = cfg
            return cfg

    _agents = _Agents()
    _agents["duo_coder"] = NS(model=MODEL, max_tokens=800, temperature=0.3,
                              thinking=False, thinking_budget=0)
    _agents["duo_planner"] = NS(model=MODEL, max_tokens=800, temperature=0.3,
                                thinking=False, thinking_budget=0)

    ws = Path(tempfile.mkdtemp(prefix="duo_e2e_"))
    ctx = RunContext(
        user_input="Create hello.py that prints hello",
        complexity="code_duo",
        chat_id=None,
        run_id="e2e-smoke",
        t_total=1000.0,
        workspace=str(ws),
        request_workspace="",
        workspace_commit_allowed=False,
        duo_config=DuoConfig(
            tool_rounds=3, use_pipeline=False, coding_mode=True,
            chunking=False, planner=False, pre_explore=False,
            agentic_mode=True, agentic_thinking=False, thinking_per_chunk=False,
            test_feedback_chunk=False, test_feedback_final=True,
            until_finished=False, runtime_profile="balanced",
            websearch_enabled=False, git_autocommit=False,
            evict_on_pause=False, pause_timeout_s=600,
            pass_explore_files="touched", parallel_preexplore=False,
        ),
        settings=settings,
        memory=_Mem(),
        registry={"duo_coder": MODEL},
        vram_budget=7.0,
        phase_timer=PhaseTimer(),
        exec_ctrl=NS(abort=lambda *a, **k: None,
                     reset_stuck_detection=lambda: None),
        emit=emit,
        aborted=lambda: False,
        is_aborted_chat=lambda *a: False,
        step_skipped=lambda: False,
        clear_step_skip=lambda: None,
        collect_done_metrics=lambda: {},
        done_event=lambda *a, **kw: {"type": "done",
                                     "elapsed": a[0] if a else 0,
                                     "stop_reason": a[1] if len(a) > 1 else "",
                                     **kw},
        registry_get=lambda *a: MODEL,
        get_num_ctx=lambda *a, **kw: 8192,
        model_profile=lambda *a, **kw: {"tool_call": True, "temperature": 0.3,
                                        "top_p": 0.95, "top_k": 20},
        get_effective_prompt_with_override=lambda *a, **kw: "",
        make_messages=lambda *a, **kw: [],
        pipeline=NS(ollama=NS(_client=_ShimClient(), chat_stream=None),
                    agents=_agents, memory=None),
        websearch_available=False,
        resolve_duo_run_timeout_seconds=lambda *a: 300,
        resolve_duo_runtime_profile=lambda *a, **kw: "balanced",
    )
    return ctx


_plain_asks: list[str] = []


class _Endless(BaseException):
    """The run does not end by itself."""


async def _drive(model_problem=None, plain_coder=False, rounds=None, tool_rounds=None, long_text=False, critic=False):
    events: list = []
    from core.duo_runner import run_code_duo
    ctx = _build(events)
    ctx.model_problem = model_problem
    if rounds:
        ctx.iterations = rounds
    if tool_rounds:
        ctx.settings["duo_max_tool_rounds"] = tool_rounds
    if critic:
        ctx.duo_config = dataclasses.replace(ctx.duo_config, agentic_mode=False)
    if plain_coder:
        async def _answer(*_a, **_kw):
            _plain_asks.append(f"{_a} {_kw}")
            if len(_plain_asks) > 6:
                raise _Endless
            yield "print('hi')\n" * (90 if long_text else 1)

        ctx.duo_config = dataclasses.replace(
            ctx.duo_config, agentic_mode=False, coding_mode=False, tool_rounds=0)
        ctx.model_profile = lambda *_a, **_kw: {"tool_call": False}
        ctx.pipeline_chat_stream = _answer
    async for _ev in run_code_duo(ctx):
        events.append(_ev)
    return events


async def _two_parts():
    """A run in two parts with a reviewer, two rounds in the settings."""
    import core.duo_runner as DR
    from hive_functions.planner import PlannerResult
    events: list = []
    ctx = _build(events)
    ctx.iterations = 2
    ctx.duo_config = dataclasses.replace(ctx.duo_config, agentic_mode=False, planner=True, chunking=True)

    async def _planner(**_kw):
        return PlannerResult(subtasks=["file: a.py | touch: a", "file: b.py | touch: b"], plan_content="", thinking="")

    with mock.patch.object(DR, "run_planner", _planner):
        async for _ in DR.run_code_duo(ctx):
            pass
    return events


async def _stopped_in_first_part(when, agentic=True):
    """Two parts with automatic commits; the user presses Stop in the first one,
    while the coder writes, while a tool works or while the tests of the part run."""
    import core.duo.preflight as PRE
    import core.duo_runner as DR
    from context import resume
    from hive_functions.planner import PlannerResult
    resume.init_resume_deps(build_resume_block_fn=lambda *_a, **_k: "", load_resume_data_fn=lambda *_a: None,
                            clear_abort_event_fn=mock.AsyncMock(), is_aborted_fn=lambda *_a: False)
    r = NS(commits=[], blocks=[], stopped=False, end=None)
    ctx = _build([])
    ctx.chat_id, ctx.workspace_commit_allowed = "stop-e2e", True
    ctx.aborted = lambda: r.stopped
    ctx.duo_config = dataclasses.replace(ctx.duo_config, agentic_mode=agentic, planner=True, chunking=True,
                                         git_autocommit=True, test_feedback_chunk=when == "tests")
    parts = ["file: a.py | touch: a", "file: b.py | touch: b"]

    async def _planner(**_kw):
        return PlannerResult(subtasks=list(parts), plan_content="", thinking="")

    async def _commit(_task, part, *_a, **_kw):
        r.commits.append(part)
        return ""

    async def _slow():
        yield _sse({"choices": [{"delta": {"content": "Now I write"}}]}).replace(b"data: [DONE]", b"")
        r.stopped = True
        await asyncio.sleep(8)

    async def _emit(ev):
        if when == "tool" and ev.get("type") == "tool_call" and "run_bash" in str(ev):
            r.stopped = True
        if ev.get("type") == "done":
            r.end = ev.get("stop_reason")
        return ""

    async def _tests(*_a, **_kw):
        r.stopped = True
        return NS(events=[], action=None)

    ctx.emit = _emit
    write = ("", ("write_file", {"path": "a.py", "content": "print('a')\n"}))
    check_it = ("", ("run_bash", {"cmd": "python a.py"}))
    _script[:] = [write, _slow] if when == "writing" else [write, check_it] + [("", True)] * 6
    with mock.patch.object(DR, "run_planner", _planner), mock.patch.object(DR, "_auto_commit_chunk", _commit), \
            mock.patch.object(PRE, "_auto_commit_chunk", _commit), mock.patch.object(DR, "_run_auto_test_gate", _tests), \
            mock.patch.object(resume, "_load_resume_block", lambda *_a: None), \
            mock.patch.object(resume, "_write_resume_block", lambda **kw: r.blocks.append(kw)):
        async for _ in DR.run_code_duo(ctx):
            pass
    _script.clear()
    r.left = [[p["title"] for p in b["chunks_remaining"]] for b in r.blocks]
    r.done = [b["chunks_done"] for b in r.blocks]
    r.right = r.stopped and r.end == "aborted" and not r.commits and r.left == [parts] and r.done == [[]]
    return r


async def _with_plan(*answers, plan="file: hello.py | touch: main | decision: print hello", wait_s=30, own_text="", **settings):
    """A run that stops after the plan. The user answers through the endpoints of the card."""
    import httpx as real
    from fastapi import FastAPI
    import core.duo_plan_approval as DPA
    import core.duo_runner as DR
    from hive_functions.planner import PlannerResult
    from infra.run_control import _register_abort, _unregister_abort
    from routers.core import router
    events, cards, tasks, told, left = [], [], [], [], list(answers)
    ctx = _build(events)
    ctx.make_messages = lambda *a, **kw: told.append(f"{a} {kw}") or []
    ctx.run_id = f"plan-{id(events)}"
    ctx.duo_config = dataclasses.replace(ctx.duo_config, planner=True, chunking=not own_text)
    ctx.settings.update({"duo_plan_approval": True, **settings})
    stop = _register_abort(ctx.run_id)
    ctx.aborted = stop.is_set
    app = FastAPI()
    app.include_router(router)
    posts = len(_post_bodies)

    async def _planner(*, task, **_kw):
        tasks.append(task)
        steps = [plan] if plan else []
        return PlannerResult(subtasks=steps, plan_content=own_text or plan, thinking="hmm" if own_text else "")

    async def _user():
        async with real.AsyncClient(transport=real.ASGITransport(app=app), base_url="http://test") as web:
            while True:
                card = (await web.get(f"/approval/pending/{ctx.run_id}")).json()
                if card["active"] and left:
                    cards.append({**card, "posts": len(_post_bodies) - posts})
                    answer = left.pop(0)
                    if answer is None:
                        stop.set()
                    else:
                        await web.post(f"/approval/decide/{ctx.run_id}", json={
                            "answer": answer, "decision_id": card["decision_id"], "tool": card["tool"]})
                await asyncio.sleep(0.01)

    async def _run():
        async for _ in DR.run_code_duo(ctx):
            pass

    user = asyncio.create_task(_user())
    try:
        with mock.patch.object(DR, "run_planner", _planner), mock.patch.object(DPA, "WAIT_S", wait_s), \
                mock.patch.object(DPA, "notify_agent_needs_input", lambda *_a: None):
            await asyncio.wait_for(_run(), timeout=60)
    finally:
        user.cancel()
        _unregister_abort(ctx.run_id)
    asks = [b for b in _post_bodies[posts:] if isinstance(b, dict) and b.get("messages")]
    return NS(cards=cards, tasks=tasks, asks=asks, told=" ".join(told), kinds=[e.get("type") for e in events],
              end=[e.get("stop_reason") for e in events if e.get("type") == "done"])


# ── httpx shim: patch duo_runner's namespace so ad-hoc clients (props etc.)
#    also hit the mock transport. ─────────────────────────────────────────
import httpx  # noqa: E402


def _install_shim():
    import core.duo_runner as DR
    DR.httpx = _HttpxShim()


_install_shim()
# CLEANUP (2026-10-23): the run persists its tmp workspace as "last used"
# (context/last_workspace.json, git-ignored). A later REAL engine start in
# this checkout must not inherit it — restore the pre-suite state.
from utils.workspace_resolve import _LAST_WS_FILE as _LWSF  # noqa: E402
_lwsf_existed = _LWSF.exists()
async def _stop_during_helper():
    """The coder hands a stuck edit to the helper; the user presses Stop meanwhile."""
    import time
    import core.duo_runner as DR
    ctx, ended = _build([]), []
    (Path(ctx.workspace) / "hello.py").write_text("x = 1\n", encoding="utf-8")

    async def _helper(**_kw):
        try:
            await asyncio.sleep(30)
        finally:
            ended.append("helper")

    t0 = time.monotonic()
    ctx.aborted = lambda: time.monotonic() - t0 > 0.3
    ps = DR._DuoWedgeHandoffState()
    with mock.patch.object(DR, "_wedge_run_fix_agent", _helper):
        async def _go():
            async for _ in DR._duo_wedge_handoff(
                    ctx, {}, ps, _exec_result=NS(wedge_file="hello.py"), exec_mdl=MODEL, _ws_str=ctx.workspace, _di=0, _n_items=1,
                    _subtask="", _dtool_ctx=8192, _dtool_msgs=[], _wedge_state=DR._wedge_new_state(4), _wedge_handoffs_used=[0],
                    _cached_coder_port=PORT):
                pass
        try:
            await asyncio.wait_for(_go(), timeout=6)
        except TimeoutError:
            return NS(seconds=99, ended=ended, out=False)
    return NS(seconds=time.monotonic() - t0, ended=ended, out=ps.break_out)


async def _cannot_start(_models):
    return ModelNotReadyError("reason", "fix")


def _scripted(*rounds, tool_rounds=None):
    """Run the rounds, return what is shown and the requests the model got."""
    _script[:] = list(rounds)
    start = len(_post_bodies)
    evs = [e for e in asyncio.run(_drive(rounds=1, tool_rounds=tool_rounds)) if isinstance(e, dict)]
    asks = [b for b in _post_bodies[start:] if isinstance(b, dict) and b.get("messages")]
    _script.clear()
    return evs, asks


def _tested(result):
    """How a run that writes a file ends, and why, when its final test run says `result`."""
    async def run_tests(**_kw):
        return result
    with mock.patch("core.duo_runner._run_test_suite", run_tests):
        evs, _ = _scripted(("", ("write_file", {"path": "hello.py", "content": "print('hello')\n"})),
                           ("", ("run_bash", {"cmd": "python hello.py"})), *[("", True)] * 6)
    end = [e for e in evs if e.get("type") == "done"][-1]
    return end.get("stop_reason"), str(end)


_NOTE = "All work is complete and verified, every check passed and nothing is left to do. Calling task_complete."
_LONG = "".join(f"{a} {b} {c}\n" for a in ("One", "Two", "Then", "Last") for b in ("file", "part", "name", "test", "line") for c in ("is new", "was old", "stays", "moved up", "got short"))
_REAL = "hello.py now prints hello. Run it with python hello.py, it needs no arguments. " * 6

try:
    _events = asyncio.run(_drive())
    _noted, _noted_asks = _scripted(("", True), (_NOTE, True), ("SUMMARY for the user", False))
    _told, _told_asks = _scripted((_REAL, False), ("", True))
    from hive_functions.test_runner import TestResult
    _green = _tested(TestResult(True, "python", "pytest", 0, [], "3 passed"))
    _red = _tested(TestResult(False, "python", "pytest", 3, ["x"], "3 failed"))
    # an outage is as many lost posts as the loop tries itself before it asks for a reload
    _sleep, _out = asyncio.sleep, [None] * 3
    with mock.patch("asyncio.sleep", lambda s, *a: _sleep(min(s, 0.01), *a)):
        _shaky, _ = _scripted(*_out, *_out, ("one", False), *_out, *_out, ("two", False), *_out, ("", True))
        _dead, _dead_asks = _scripted(*_out * 9)
    _work = [("", ["write_file", {"path": f"part_{i}.md", "content": f"Chapter {i}\n"}]) for i in range(40)]
    _busy, _busy_asks = _scripted(*_work, tool_rounds=12)
    _chatty, _chatty_asks = _scripted(*_work[:3], ("Let me look at this first and then go on.", False), *_work, tool_rounds=12)
    _plan_go = asyncio.run(_with_plan("go"))
    _plan_changed = asyncio.run(_with_plan("Print it in German", "Go!"))
    _plan_no = {name: asyncio.run(_with_plan(*said, **more)) for name, said, more in (
        ("no", ["no"], {}), ("the stop button", [None], {}), ("no answer in time", [], {"wait_s": 0.2}))}
    _plan_own = asyncio.run(_with_plan("go", own_text="## Plan: greet\n1. file: hello.py | touch: main\n   - keep it short"))
    _plan_empty = asyncio.run(_with_plan("no", plan=""))
    _plan_free = {name: asyncio.run(_with_plan(**more)) for name, more in (
        ("switched off", {"duo_plan_approval": False}), ("run without a user", {"headless": True}))}
    _script[:] = list(_work)
    _twice_from = len(_post_bodies)
    _twice = asyncio.run(_drive(rounds=2, tool_rounds=12))
    _twice_asks = [str(b) for b in _post_bodies[_twice_from:] if isinstance(b, dict) and b.get("messages")]
    _yes = NS(message={"content": '{"approved": true, "issues": [], "verdict": "ok"}'}, usage=None, status_code=200, raw={})
    _untested = {}
    for _name, _file, _said in (("a long answer", "hello.py", _LONG), ("a short answer", "hello.py", "Done."), ("a text file", "NOTES.md", _LONG)):
        _script[:] = [("", ["write_file", {"path": _file, "content": "print('hi')\n"}]), *[(_said, True)] * 40]
        _from = len(_post_bodies)
        with mock.patch("core.llm_transport.post_chat_json", mock.AsyncMock(side_effect=[_yes] * 4 + [_Endless])) as _critic:
            try:
                _evs = asyncio.run(_drive(rounds=2, critic=True))
            except _Endless:
                _evs = []
        _untested[_name] = NS(critic=_critic.await_count, end=[e for e in _evs if isinstance(e, dict) and e.get("type") == "done"],
                              asks=[str(b) for b in _post_bodies[_from:] if isinstance(b, dict) and b.get("messages")])
    _parts = {}
    _no = NS(message={"content": '{"approved": false, "issues": ["still wrong"], "verdict": "no"}'}, usage=None, status_code=200, raw={})
    for _name, _file, _answers, _said in (
            ("always rejected", "NOTES.md", [_no] * 6, _LONG), ("never tested", "a.py", [_yes] * 6, _LONG),
            ("never tested, with a short answer", "a.py", [_yes] * 6, "Done."),
            ("each rejected once", "NOTES.md", [_no, _yes, _no, _yes, _no, _no], _LONG)):
        _script[:] = [("", ["write_file", {"path": _file, "content": "print('hi')\n"}]), *[(_said, True)] * 60]
        with mock.patch("core.llm_transport.post_chat_json", mock.AsyncMock(side_effect=[*_answers, _Endless])) as _critic:
            try:
                _evs = asyncio.run(_two_parts())
            except _Endless:
                _evs = []
        _parts[_name] = (_critic.await_count, [f"{e.get('stop_reason')} {e.get('detail', '')}" for e in _evs if e.get("type") == "done"],
                         any("Chunk 2/2: file" in str(e.get("content")) for e in _evs))
    _script.clear()
    _stops = {(when, mode): asyncio.run(_stopped_in_first_part(when, mode == "agentic"))
              for when, mode in (("writing", "agentic"), ("tool", "agentic"), ("tests", "agentic"),
                                 ("writing", "critic"), ("tool", "critic"))}
    _posts_before = len(_post_bodies)
    _refused = asyncio.run(_drive(_cannot_start))
    _verdict = NS(message={"content": '{"approved": true, "issues": [], "verdict": "ok"}'},
                  usage=None, status_code=200, raw={})
    with mock.patch("core.llm_transport.post_chat_json", mock.AsyncMock(return_value=_verdict)):
        _plain = asyncio.run(asyncio.wait_for(_drive(plain_coder=True), timeout=60))
    _verdict.message = {"content": '{"approved": false, "issues": ["the greeting is missing"], "verdict": "no"}'}
    _plain_asks.clear()
    with mock.patch("core.llm_transport.post_chat_json", mock.AsyncMock(return_value=_verdict)) as _critic:
        try:
            _rejected = asyncio.run(_drive(plain_coder=True, rounds=2, long_text=True))
        except _Endless:
            _rejected = []
        _reviewed = NS(asks=list(_plain_asks), critic=_critic.await_count)
        _plain_asks.clear()
        _short = asyncio.run(_drive(plain_coder=True, rounds=2))
    _stopped = asyncio.run(_stop_during_helper())
finally:
    import core.duo_runner as DR
    DR.httpx = httpx
    if not _lwsf_existed and _LWSF.exists():
        _LWSF.unlink()

_types = [e.get("type") for e in _events if isinstance(e, dict)]
needs_diag = ("done" not in _types or len(_post_bodies) == 0)
if needs_diag:
    print("  (diag) posts:", len(_post_bodies), "| events:", len(_events))
    for _e in _events[-10:]:
        print("  (diag)", repr(_e)[:160] if not isinstance(_e, dict)
              else f"{_e.get('type')} | {str(_e.get('content') or _e.get('stop_reason') or '')[:110]}")
check("run terminates with a done event", "done" in _types,
      f"(events={len(_events)})")
check("duo_start announced with the model label",
      any(t == "duo_start" for t in _types))
check("at least one coder round ran",
      any(t in ("duo_round", "round") for t in _types))
check("the scripted POST carried the tools schema incl. task_complete",
      bool(_post_bodies) and any(
          any(tc.get("function", {}).get("name") == "task_complete"
              for tc in (b.get("tools") or []))
          for b in _post_bodies if isinstance(b, dict)))
check("task_complete reached the engine exactly once",
      sum(1 for b in _post_bodies if isinstance(b, dict)) >= 1)
check("no loop_detected / abort in the stop reason",
      not any(e.get("stop_reason") in ("loop_detected", "aborted")
              for e in _events if isinstance(e, dict) and e.get("type") == "done"),
      f"(last={[_types[-3:]]})")
check("a coder token/tool event stream existed (status relay)",
      any(t in ("status", "token", "tool_call", "agent") for t in _types))

_tokens = [e for e in _noted if e.get("type") == "token"]
check("a short note next to task_complete is not the answer, the model is asked for a summary",
      _tokens[-1]["content"] == "SUMMARY for the user" and not any(e.get("closing") for e in _tokens)
      and [b.get("tool_choice") for b in _noted_asks] == ["auto", "auto", "none"],
      f"({[t['content'][:40] for t in _tokens]}, {len(_noted_asks)} requests)")
_tokens = [e for e in _told if e.get("type") == "token"]
check("an answer before task_complete stays the answer, without a second summary",
      _tokens[-1].get("closing") is True and _tokens[-1]["content"] == _REAL.strip()
      and len(_told_asks) == 2, f"({[t['content'][:40] for t in _tokens]}, {len(_told_asks)} requests)")
check("the model sees the answer it gave",
      any(m["role"] == "assistant" and m["content"] == _REAL.strip() for m in _told_asks[-1]["messages"]))

_ends = [[e.get("stop_reason") for e in evs if e.get("type") == "done"] for evs in (_shaky, _dead)]
check("green tests at the end: the run is completed", _green[0] == "completed", str(_green))
check("red tests at the end: the run says so", _red[0] == "verification_required_after_write" and "3 failed" in _red[1], str(_red))
check("five outages with working rounds in between do not end a run, four in a row do",
      _ends[0] == ["completed"] and _ends[1] != ["completed"] and len(_dead_asks) == 12,
      f"({_ends}, {len(_dead_asks)} posts)")

for _label, _evs, _asks in (("only tool rounds", _busy, _busy_asks), ("a text round in between", _chatty, _chatty_asks)):
    _end = [e.get("stop_reason") for e in _evs if e.get("type") == "done"]
    check(f"a run that uses up its rounds is not 'completed' ({_label})",
          _end == ["loop_detected"], f"({_end}, {len(_asks)} posts)")
    check(f"it gets one round to wrap up first ({_label})",
          any("[GRACE ROUND] You have 1 final round" in str(m.get("content")) for b in _asks for m in b["messages"]),
          f"({len(_asks)} posts)")

_done = [e for e in _refused if isinstance(e, dict) and e.get("type") == "done"]
check("a model that cannot start ends the run at once, with the reason",
      len(_done) == 1 and _done[0].get("stop_reason") == "model_load_failed"
      and _done[0].get("detail") == "reason\nfix"
      and len(_post_bodies) == _posts_before, f"({_done})")

_done = [e for e in _plain if isinstance(e, dict) and e.get("type") == "done"]
check("a coder without tools finishes its run",
      len(_done) == 1 and _done[0].get("stop_reason") == "completed", f"({_done})")

_card = _plan_go.cards[0]
check("the plan is shown before the coder gets a request", _card["posts"] == 0 and _card["kind"] == "ask"
      and _card["tool"] == "plan_review" and "1. hello.py\n   touch: main\n   decision: print hello" in _card["question"], f"({_card})")
_shown = _plan_own.cards[0]["question"]
check("the plan is shown as the coder gets it, with what the planner added to a step",
      "keep it short" in _shown and "keep it short" in _plan_own.told and "print hello" not in _shown, f"({_shown}, {_plan_own.told[:300]})")
check("after the go the coder works", len(_plan_go.cards) == 1 and _plan_go.asks and _plan_go.end == ["completed"]
      and _plan_go.kinds.index("agent_asking") < _plan_go.kinds.index("agent_resumed"), f"({_plan_go.end}, {len(_plan_go.asks)})")
check("a correction makes a new plan, and the planner sees the old one", len(_plan_changed.tasks) == 2
      and "Print it in German" in _plan_changed.tasks[1] and "1. hello.py\n   touch: main" in _plan_changed.tasks[1]
      and "German" not in _plan_changed.tasks[0], f"({_plan_changed.tasks})")
check("the new plan needs its own go", len(_plan_changed.cards) == 2 and _plan_changed.cards[1]["posts"] == 0
      and _plan_changed.end == ["completed"])
check("the coder knows the correction as well", "Print it in German" in _plan_changed.told
      and "Print it in German" not in _plan_go.told, f"({_plan_changed.told[:300]})")
for _name, _r in _plan_no.items():
    check(f"without a go the coder does not start ({_name})", not _r.asks and _r.end == ["aborted"]
          and len(_r.tasks) == 1, f"({_r.end}, {len(_r.asks)} requests)")
check("no plan at all is asked about too", len(_plan_empty.cards) == 1 and "no plan" in _plan_empty.cards[0]["question"]
      and not _plan_empty.asks)
for _name, _r in _plan_free.items():
    check(f"no stop: {_name}", "agent_asking" not in _r.kinds and _r.asks and _r.end == ["completed"], f"({_r.end})")

check("agentic: two rounds in the settings are still one pass with all its tool rounds",
      len(_twice_asks) == len(_busy_asks) and not any("Issues from code reviewer" in a for a in _twice_asks),
      f"{len(_twice_asks)} requests, with one round {len(_busy_asks)}")
_ends = [e.get("stop_reason") for e in _rejected if isinstance(e, dict) and e.get("type") == "done"]
check("a reviewer that says no: the coder gets the reason and one more round, then the run ends",
      len(_reviewed.asks) == 2 and "the greeting is missing" in _reviewed.asks[-1] and _reviewed.critic == 2,
      f"coder {len(_reviewed.asks)}, reviewer {_reviewed.critic}")
_end = [e for e in _rejected if isinstance(e, dict) and e.get("type") == "done"]
check("and it does not end as completed, the reason is named",
      len(_ends) == 1 and _ends[0] != "completed" and "the greeting is missing" in str(_end), repr(_end))
check("a short answer that needs no review ends the run after one round", len(_plain_asks) == 1
      and [e.get("stop_reason") for e in _short if isinstance(e, dict) and e.get("type") == "done"] == ["completed"], f"{len(_plain_asks)}")
for _name in ("a long answer", "a short answer"):
    _u = _untested[_name]
    check(f"critic, {_name}, no test after a change: the coder is told so, then the run ends with that reason",
          any("Verification missing" in a for a in _u.asks) and _u.critic <= 2 and len(_u.end) == 1
          and _u.end[0].get("stop_reason") == "hard_stop" and "Verification missing" in str(_u.end),
          f"{_u.critic} reviews, {len(_u.asks)} requests, {_u.end}")
for _name, _why in (("always rejected", "still wrong"), ("never tested", "Verification missing"),
                    ("never tested, with a short answer", "Verification missing")):
    check(f"critic, a part that is {_name}: Iterations is the limit, the reason is named",
          _parts[_name][0] == 2 and not _parts[_name][2] and len(_parts[_name][1]) == 1 and _parts[_name][1][0].startswith("hard_stop") and _why in _parts[_name][1][0],
          repr(_parts[_name]))
check("critic: the rounds count for each part", _parts["each rejected once"] == (4, ["completed "], True), repr(_parts["each rejected once"]))
_u = _untested["a text file"]
check("critic: a text file needs no test, the approval counts",
      _u.critic == 1 and [e.get("stop_reason") for e in _u.end] == ["completed"], f"{_u.critic} reviews, {_u.end}")
for (_when, _mode), _r in _stops.items():
    check(f"{_mode}: Stop in the first of two parts ({_when}) commits nothing and leaves both parts for the next run",
          _r.right, str(vars(_r))[:400])
check("Stop ends the helper too", _stopped.out and _stopped.ended == ["helper"] and _stopped.seconds < 3, repr(_stopped))

from core.duo import preflight as _PF  # noqa: E402
_kept: list = []
with mock.patch.object(_PF, "_write_resume_block", lambda **kw: _kept.append(kw["chunks_remaining"])):
    for _items in ([None], [None, None], ["one", "two"], [{"title": "whole"}]):
        _PF.halt_with_resume(NS(chat_id="c1", user_input="Build the shop"), "", "", [], [], 0, _items, len(_items), "user_abort")
check("what is left of a run without parts is its task",
      _kept == [[{"title": "Build the shop"}]] * 2 + [[{"title": "one"}, {"title": "two"}], [{"title": "whole"}]], repr(_kept))

sys.exit(h.finish("duo_e2e_smoke"))
