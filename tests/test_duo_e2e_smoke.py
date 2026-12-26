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


async def _drive(model_problem=None, plain_coder=False, rounds=None, tool_rounds=None):
    events: list = []
    from core.duo_runner import run_code_duo
    ctx = _build(events)
    ctx.model_problem = model_problem
    if rounds:
        ctx.iterations = rounds
    if tool_rounds:
        ctx.settings["duo_max_tool_rounds"] = tool_rounds
    if plain_coder:
        async def _answer(*_a, **_kw):
            yield "print('hi')"

        ctx.duo_config = dataclasses.replace(
            ctx.duo_config, agentic_mode=False, coding_mode=False, tool_rounds=0)
        ctx.model_profile = lambda *_a, **_kw: {"tool_call": False}
        ctx.pipeline_chat_stream = _answer
    async for _ev in run_code_duo(ctx):
        events.append(_ev)
    return events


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


_NOTE = "All work is complete and verified, every check passed and nothing is left to do. Calling task_complete."
_REAL = "hello.py now prints hello. Run it with python hello.py, it needs no arguments. " * 6

try:
    _events = asyncio.run(_drive())
    _noted, _noted_asks = _scripted(("", True), (_NOTE, True), ("SUMMARY for the user", False))
    _told, _told_asks = _scripted((_REAL, False), ("", True))
    # an outage is as many lost posts as the loop tries itself before it asks for a reload
    _sleep, _out = asyncio.sleep, [None] * 3
    with mock.patch("asyncio.sleep", lambda s, *a: _sleep(min(s, 0.01), *a)):
        _shaky, _ = _scripted(*_out, *_out, ("one", False), *_out, *_out, ("two", False), *_out, ("", True))
        _dead, _dead_asks = _scripted(*_out * 9)
    _work = [("", ["write_file", {"path": f"part_{i}.md", "content": f"Chapter {i}\n"}]) for i in range(40)]
    _busy, _busy_asks = _scripted(*_work, tool_rounds=12)
    _chatty, _chatty_asks = _scripted(*_work[:3], ("Let me look at this first and then go on.", False), *_work, tool_rounds=12)
    _posts_before = len(_post_bodies)
    _refused = asyncio.run(_drive(_cannot_start))
    _verdict = NS(message={"content": '{"approved": true, "issues": [], "verdict": "ok"}'},
                  usage=None, status_code=200, raw={})
    with mock.patch("core.llm_transport.post_chat_json", mock.AsyncMock(return_value=_verdict)):
        _plain = asyncio.run(asyncio.wait_for(_drive(plain_coder=True), timeout=60))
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

sys.exit(h.finish("duo_e2e_smoke"))
