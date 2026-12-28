"""RunContext — shared state passed to extracted runner modules."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable
import asyncio


@dataclass
class RunContext:
    """Bundle of all shared-state variables from run_stream().

    Contains both data and callable references to
    inner functions and module-level helpers.
    """
    # ── Request-level data ──
    user_input: str = ""
    images: list = field(default_factory=list)
    audio: list = field(default_factory=list)
    owner_steers: list[str] = field(default_factory=list)  # what the user wrote while the run was working
    fixes: list[str] = field(default_factory=list)  # commands that failed first and worked after a change
    mode: str = "auto"
    iterations: int = 2
    active_preset: str = ""
    constraint_mode: bool = True
    force_complexity: str | None = None
    skip_agents: set | frozenset = field(default_factory=frozenset)
    judge_bias: int = 50
    duo_config: Any = None  # DuoConfig instance
    chat_id: str | None = None

    # ── Run-level IDs ──
    run_id: str = ""
    t_total: float = 0.0

    # ── Complexity / routing ──
    complexity: str = "simple"
    complexity_source: str = ""
    effective_task_type: str = "general"
    use_learned: bool = False

    # ── Workspace (resolved per run) ──
    workspace: str = ""
    # WS-PROVENANCE (2026-10-15): the raw /stream workspace parameter. Empty
    # = request carried none. Lets run-internal consumers (pre-explore
    # bootstrap, duo pre-phase) honor request-wins without re-resolving.
    request_workspace: str = ""
    # COMMIT-GATE (2026-10-14, security fix): False = the run got no explicit
    # workspace and continues no chat session with one (stray API run shape,
    # the gravSandbox incident) - auto-commits and checkpoints are skipped.
    workspace_commit_allowed: bool = True
    committed: bool = False  # a part of this run was committed: its end may push

    # ── Vision / prepro ──
    prepro_success: bool = False
    image_description: str = ""
    image_paths: list = field(default_factory=list)  # saved copies in workspace/.hive_uploads
    effective_images: list = field(default_factory=list)
    vision_cfg: dict = field(default_factory=dict)
    vision_agent_prompt: str = ""

    # ── Models cache & routing tables ──
    models_cache: list = field(default_factory=list)
    simple_direct_models: dict = field(default_factory=dict)
    complex_direct_models: dict = field(default_factory=dict)
    vram_lookup_gb: dict = field(default_factory=dict)

    # ── Pipeline / settings / memory references ──
    pipeline: Any = None
    settings: dict = field(default_factory=dict)
    memory: Any = None
    registry: dict = field(default_factory=dict)
    exec_ctrl: Any = None
    pipeline_soul: dict = field(default_factory=dict)
    duo_stop_reason: str = ""
    # Why the run could not go on and what to do, shown with the stop reason.
    stop_detail: str = ""
    unverified: str = ""  # why the result of a finished run does not count as verified
    duo_timed_out: bool = False
    chunks_total: int = 0
    chunks_done: int = 0
    duo_start: float = 0.0
    duo_deadline_at: float = 0.0
    vram_budget: float = 7.5
    vram_cache: set = field(default_factory=set)
    websearch_available: bool = False

    # ── Context cache ──
    pipeline_mem_ctx: str = ""
    pipeline_sess_msgs: list = field(default_factory=list)
    # the whole chat before this prompt (oldest first), for the agentic
    # coder's history block; pipeline_sess_msgs is the direct-mode window
    pipeline_history: list = field(default_factory=list)
    # turns that did not fit the direct budget, and where their marker sits
    # in pipeline_sess_msgs (-1 = none); the direct path summarizes them
    pipeline_history_dropped: list = field(default_factory=list)
    pipeline_history_marker: int = -1

    # ── Per-run mutable state ──
    agent_elapsed: dict = field(default_factory=dict)
    tool_round_durations: list = field(default_factory=list)
    prefetch_state: dict = field(default_factory=dict)
    phase_timer: Any = None
    this_file: Any = None

    # ── Callable references (inner functions from run_stream) ──
    emit: Callable[[dict], Awaitable[Any]] = lambda _: asyncio.sleep(0)
    done_event: Callable = lambda *a, **kw: {}
    aborted: Callable[[], bool] = lambda: False
    step_skipped: Callable[[], bool] = lambda: False
    maybe_preload: Any = None
    # async (models) -> ModelNotReadyError | None, see backend/model_ready.py
    model_problem: Any = None
    maybe_trigger_soul_evolution: Callable = lambda *a: None
    auto_memory_from_input: Callable = lambda *a: None

    # ── Module-level function references ──
    pick_direct_model: Callable = lambda *a: ""
    get_num_ctx: Callable = lambda *a, **kw: None
    bk_load: Any = None
    bk_pin: Any = None
    bk_evict: Any = None
    get_loaded_models_set: Any = None
    smart_preload_if_needed: Any = None
    safe_web_search: Any = None
    extract_ws_query: Callable = lambda *a: ""
    make_messages: Callable = lambda *a, **kw: []
    pipeline_chat_stream: Any = None
    refresh_judge_keepalive: Any = None
    model_profile: Callable = lambda *a: {}

    # ── Registry helpers ──
    increment_run_counter: Callable = lambda: 0
    collect_done_metrics: Callable = lambda: {}
    unregister_abort: Callable = lambda *a: None
    unregister_step_skip: Callable = lambda *a: None
    register_abort: Callable = lambda *a: None
    register_step_skip: Callable = lambda *a: None
    clear_step_skip: Callable = lambda *a: None
    schedule_prefetch: Callable = lambda *a, **kw: None
    update_prefetch_lead: Callable = lambda *a, **kw: None
    flush_prefetch_settings: Callable = lambda *a: None

    # ── Prefetch / runtime helpers ──
    prefetch_judge_once: Any = None
    runtime_telemetry_snapshot: Callable = lambda: {}
    runtime_delta: Callable = lambda *a: 0
    resolve_duo_runtime_profile: Callable = lambda *a, **kw: "balanced"
    resolve_duo_run_timeout_seconds: Callable = lambda *a: 300
    # Additional module-level function references
    registry_get: Callable = lambda *a: ""
    get_effective_prompt_with_override: Callable = lambda *a, **kw: ""
    run_peer_ratings: Callable | None = None
    get_effective_config: Callable = lambda *a, **kw: {}
    is_aborted_global: Callable = lambda *a: False
    clear_resume_block: Callable = lambda *a: None
    run_insight_extractor: Callable = lambda *a, **kw: None
    run_skill_distillation: Callable = lambda *a, **kw: None
    resolve_resume_block: Callable | None = None
    load_resume_block: Callable = lambda *a, **kw: {}
    is_aborted_chat: Callable = lambda *a: False
    append_learning_log: Callable = lambda *a, **kw: None
    build_soul_prompt_layer: Callable = lambda *a, **kw: ""


def is_ctx_aborted(ctx: Any) -> bool:
    """Return True if the run or its owning chat was aborted."""
    if ctx is None:
        return False
    aborted = getattr(ctx, "aborted", None)
    chat_id = getattr(ctx, "chat_id", None)
    is_aborted_chat = getattr(ctx, "is_aborted_chat", None)
    return bool(
        (callable(aborted) and aborted())
        or (chat_id and callable(is_aborted_chat) and is_aborted_chat(chat_id))
    )


async def run_model_problem(ctx, models):
    """Permanent problem with a model this run cannot do without, or None."""
    check = getattr(ctx, "model_problem", None)
    return await check(models) if check is not None else None


def stop_detail_extra(ctx) -> dict:
    """Extra done-event fields: the reason of the stop, if there is one."""
    detail = getattr(ctx, "stop_detail", "")
    return {"detail": detail} if isinstance(detail, str) and detail else {}
