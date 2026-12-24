"""Chat-run history seed (2026-11-06 split 3.3).

The session/history bootstrap of run_stream: the per-chat json/sidecar
seed (re-seeded every run), long-term memory context, the token-budget
session window and the session compression trigger. Verbatim code
motion — no logic changes. Outputs flow back through `ps`.
"""
from __future__ import annotations

import dataclasses
import logging

from context.compression import SESSION_COMPRESS_THRESHOLD
from context.history_window import history_anchor, pick_turns
from core import state as _state
from core.state import settings

logger = logging.getLogger("hivemind.chat_run")
_logger = logger


@dataclasses.dataclass
class _ChatHistorySeedState:
    """History-seed in/out (split 3.3)."""
    chat_id: str | None = None
    mode: str = ""
    duo_config: object = None
    run_settings: dict | None = None
    _pipeline_mem_ctx: str = ""
    _pipeline_sess_msgs: list = dataclasses.field(default_factory=list)
    _pipeline_history: list = dataclasses.field(default_factory=list)
    _history_dropped: list = dataclasses.field(default_factory=list)
    _history_marker: int = -1
    _sess_compress_threshold: int = 0


def history_turns(full: list, budget: int, cfg, sent: list | None = None) -> tuple[list, list, int]:
    """(turns for the prompt, turns that did not fit, marker index or -1).

    Anchor + newest turns. A marker stands where turns were left out; the
    caller may replace it with a summary of the left-out turns. *sent* is
    *full* as the model got it (with_sent_text): the prompt repeats that, the
    left-out turns stay plain for the summary.
    """
    if budget <= 0:
        return [], list(full or []), -1
    sent = sent or full or []
    # the turns pick_turns counts; an empty one would shift what was left out
    used = [i for i, m in enumerate(sent)
            if m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip()]
    pick = pick_turns([sent[i] for i in used], budget, anchor=history_anchor(cfg, "direct"))
    if not pick.dropped:
        return pick.anchor + pick.recent, [], -1
    marker = {
        "role": "user",
        "content": f"[{len(pick.dropped)} earlier messages of this chat left out here]",
    }
    # the history must end with a reply: a trailing user turn is taken for
    # the new prompt and cut off (_normalize_seed) - with the anchor
    close = [] if pick.recent else [{"role": "assistant", "content": "Noted."}]
    end = len(used) - len(pick.recent)
    dropped = [full[i] for i in used[end - len(pick.dropped):end]]
    return pick.anchor + [marker] + close + pick.recent, dropped, len(pick.anchor)


async def _chat_history_seed(ps):
    from core.llm_stream import _history_budget_tokens
    chat_id = ps.chat_id
    # HISTORY SOURCE (2026-10-03): the chat json transcript is the ONE
    # continuation source - UI and model now share the same story. The
    # sidecar "session" key demotes to a fallback for chats without a json.
    # RE-SEED EVERY RUN (2026-10-04): the chat-switch tag
    # alone only fixed A->B. Same-chat EDIT/REGENERATE kept the discarded
    # history in memory (same chat_id -> no clear -> seed skips a filled
    # memory). The json is ALWAYS fresher than the memory (the frontend PUTs
    # every turn), so whenever a chat json exists it is re-seeded; the memory
    # stays a fallback for chats without json, tagged per chat, and a new
    # chat without id never inherits anything.
    # LABEL-LIE FIX (2026-10-05, TG-PROBE experiment): history_seed() falls
    # back to the sidecar INTERNALLY while this probe labelled the result
    # 'source=json' - a live run on an empty-main-json chat logged
    # 'source=json seeded 2' that was actually sidecar history. The
    # provenance probe decides the label; history_seed only normalises.
    _json_seed: list = []
    _seed_source = "none"
    if chat_id:
        try:
            from context.chat import history_seed_provenance as _seed_prov
            # the whole chat: its first prompt stays as an anchor
            _raw_seed, _raw_src = _seed_prov(chat_id, limit=100000)
        except (OSError, ValueError):
            _raw_seed, _raw_src = [], "none"
        # BRANCH ON ORIGIN, NOT ON SEED EMPTINESS (2026-10-05, edge
        # case): a main json holding ONLY the edited trailing user message
        # normalizes to an empty seed - falling back on emptiness would
        # resurrect the discarded sidecar/memory history. json/sidecar own
        # the history: clear ALWAYS, seed whatever normalized (even empty).
        if _raw_src in ("json", "sidecar"):
            _json_seed = _raw_seed
            _seed_source = _raw_src
    _mem_cid = getattr(_state.memory, "_session_chat_id", None)
    if _seed_source in ("json", "sidecar"):
        # ALWAYS-RESEED: the chat files are fresher than the memory - every run.
        _state.memory.clear_session()
        if _json_seed:
            _state.memory.seed_session(_json_seed)
        try:
            _state.memory._session_chat_id = chat_id or ""
        except AttributeError:
            pass
        _logger.info("[HISTORY-SEED] chat=%s source=%s seeded %d message(s)",
                     chat_id, _seed_source, len(_json_seed))
    else:
        # no turns anywhere (new chat, or only a trailing user that IS the q):
        # never inherit another chat's history - clear unless the memory is
        # already tagged for THIS chat.
        if _mem_cid != (chat_id or ""):
            _state.memory.clear_session()
            try:
                _state.memory._session_chat_id = chat_id or ""
            except AttributeError:
                pass
        elif not chat_id and _state.memory.get_session_messages():
            _state.memory.clear_session()
            try:
                _state.memory._session_chat_id = ""
            except AttributeError:
                pass

    _pipeline_mem_ctx  = _state.pipeline.memory.as_context_string()
    # HISTORY WINDOW (2026-12-13): pick from the WHOLE chat - the first
    # prompt as anchor, then the newest turns under the direct budget.
    # Before, the seed kept 40 messages, a window then dropped older turns
    # and only what was left could be summarized: a long chat lost its
    # beginning without a trace. Now the turns that do not fit are
    # summarized (direct mode; the agentic run gets a marker - a summary
    # would load the direct model next to the coder).
    if _seed_source in ("json", "sidecar"):
        _full = list(_json_seed)
    else:
        _full = _state.memory.get_session_messages(
            limit=40, user_cap=8000, assistant_cap=8000,
        )
    _cfg = ps.run_settings if isinstance(ps.run_settings, dict) else settings
    _budget = _history_budget_tokens(_cfg)
    # the left-out turns are summarized later, on the direct path only
    # (direct_runner): here the route is not decided yet, and an agentic
    # run must not load the direct model for a summary it never reads
    from context.chat import with_sent_text
    _pipeline_sess_msgs, _dropped, _marker = history_turns(
        _full, _budget, _cfg, sent=with_sent_text(chat_id or "", _full))
    _logger.info("[SESSION-WINDOW] chat=%d kept=%d left_out=%d budget=%d",
                 len(_full), len(_pipeline_sess_msgs), len(_dropped), _budget)
    _sess_compress_threshold = int(_cfg.get("session_compress_threshold", SESSION_COMPRESS_THRESHOLD))


    # Natural agent routing is controlled by the Intent-Agent toggle.

    # ── sync back: everything the runner consumes after this block ──
    ps._pipeline_mem_ctx = _pipeline_mem_ctx
    ps._pipeline_sess_msgs = _pipeline_sess_msgs
    ps._pipeline_history = _full
    ps._history_dropped = _dropped
    ps._history_marker = _marker
    ps._sess_compress_threshold = _sess_compress_threshold
