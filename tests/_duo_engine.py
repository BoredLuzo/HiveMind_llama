"""A scripted llama-server and the context of a run, shared by the suites that
drive run_code_duo from end to end."""
import contextlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS

import httpx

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


def _handler(request: httpx.Request) -> httpx.Response:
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
        clear_step_skip=lambda *a: None,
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


@contextlib.contextmanager
def scripted_engine():
    """Every client of a run talks to the script. The run notes its folder as the last
    one used; a real engine in this checkout must not start with that."""
    import core.duo_runner as DR
    from utils.workspace_resolve import _LAST_WS_FILE
    existed = _LAST_WS_FILE.exists()
    DR.httpx = _HttpxShim()
    try:
        yield
    finally:
        DR.httpx = httpx
        if not existed and _LAST_WS_FILE.exists():
            _LAST_WS_FILE.unlink()
