"""Context compression (extracted from server.py)."""
from __future__ import annotations

import hashlib
import json
import logging
import httpx
import re
from collections.abc import Sequence
import time
from typing import Callable
from hive_functions.memory import ToolContextLRU, _recall_marker
from utils.file import (
    READ_HEADER_PATH_RE as _RE_READ_HEADER_PATH,
    paths_match as _paths_match,
)
from utils.token import estimate_ctx_tokens as _estimate_ctx_tokens
from utils.tool import text_has_loop as _text_has_loop

logger = logging.getLogger("hivemind.compression")

# matches both Windows drive paths and POSIX absolute paths in read_file outputs
_RE_READ_PATH = re.compile(
    r"(?:(?<![A-Za-z])[A-Za-z]:[\\/](?![\\/])[^\s\]'\"]+|(?<![A-Za-z0-9_/:])/(?:[^\s\]'\"/:]+/)+[^\s\]'\"/:]+)"
)
_RE_THINK_BLOCK = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.DOTALL | re.IGNORECASE)


def _extract_read_file_paths(msg: dict) -> list[str]:
    """Extract read_file target paths from an assistant tool_call or tool result message."""
    if not isinstance(msg, dict):
        return []
    out: list[str] = []
    role = msg.get("role")
    if role == "assistant":
        import json as _json
        for tc in (msg.get("tool_calls") or ()):
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            if not isinstance(fn, dict) or fn.get("name") != "read_file":
                continue
            raw_args = fn.get("arguments")
            if isinstance(raw_args, str):
                try:
                    raw_args = _json.loads(raw_args)
                except ValueError:
                    raw_args = {}
            if isinstance(raw_args, dict):
                p = str(raw_args.get("path") or "").strip()
                if p:
                    out.append(p)
                raw_ps = raw_args.get("paths")
                if isinstance(raw_ps, list):
                    for xp in raw_ps:
                        xs = str(xp or "").strip()
                        if xs and xs not in out:
                            out.append(xs)
        return out
    if role == "tool" and msg.get("name") == "read_file":
        content = msg.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                p.get("text", "") if isinstance(p, dict) else str(p)
                for p in content
            )
        text = str(content or "")
        for hdr in _RE_READ_HEADER_PATH.finditer(text):
            hp = hdr.group(1).strip()
            if hp:
                out.append(hp)
        for rm in _RE_READ_PATH.finditer(text):
            out.append(rm.group())
    return out


def _read_paths_for_tool_msg(msgs: list, idx: int) -> list[str]:
    """Extract read_file paths from tool message ``msgs[idx]`` and its matching assistant call."""
    msg = msgs[idx]
    paths = _extract_read_file_paths(msg)
    if isinstance(msg, dict) and msg.get("role") == "tool" and msg.get("name") == "read_file":
        tid = str(msg.get("tool_call_id") or "")
        if tid:
            for j in range(idx - 1, -1, -1):
                prev = msgs[j]
                if not isinstance(prev, dict) or prev.get("role") != "assistant":
                    continue
                for tc in (prev.get("tool_calls") or ()):
                    if isinstance(tc, dict) and str(tc.get("id") or "") == tid:
                        paths.extend(_extract_read_file_paths({"role": "assistant", "tool_calls": [tc]}))
                        return paths
                break
    return paths

_ERROR_MARKERS = ("[TOOL_ERROR", "Error:", "Traceback", "FAILED", "[stderr]", "SyntaxError", "TypeError")


def _weighted_ttl(content: str, base_ttl: int) -> int:
    if any(m in content for m in _ERROR_MARKERS):
        return base_ttl * 2
    return base_ttl


_settings: dict = {}
_registry_get: Callable | None = None
_pipeline_chat_stream: Callable | None = None
_SESSION_SUMMARY_CACHE: dict[tuple[str, str], dict] = {}
_SESSION_SUMMARY_CACHE_MAX = 32
SESSION_COMPRESS_RECOMPUTE_DELTA = 6


def init_compression(settings_obj=None, registry_get_fn=None,
                     pipeline_chat_stream_fn=None):
    global _settings, _registry_get, _pipeline_chat_stream
    _SESSION_SUMMARY_CACHE.clear()
    if settings_obj is not None:
        _settings = settings_obj
    if registry_get_fn:
        _registry_get = registry_get_fn
    if pipeline_chat_stream_fn:
        _pipeline_chat_stream = pipeline_chat_stream_fn

def evict_stale_reads_for_path(
    *,
    messages: list[dict],
    lru: ToolContextLRU,
    path: str,
    exclude_idx: int | None = None,
    cache_horizon: int = 0,
    superseded: list | None = None,
) -> int:
    """
    LRU-A: immediately evict read_file outputs for a path that was just
    edited/written - the cached content is stale and misleading. Replaces the
    tool-message payload in-place with a recall marker (keeps message indices
    stable) and marks the LRU entries evicted.

    LRU-B: when a NEW read_file for the same path is registered, *exclude_idx*
    keeps that newest copy alive while the older full duplicates are evicted.

    CACHE-HORIZON (2026-09-04): messages with index < cache_horizon were
    already sent to llama.cpp and form the cached prefix. Mutating them
    in-place kills the prefix cache, so they are NOT rewritten - their LRU
    entry is still marked evicted and the path is collected into *superseded*
    so the caller can append a cache-safe tail notice. Messages with
    index >= cache_horizon (this round's fresh tail) keep the old in-place
    marker behaviour.

    Returns the number of tool messages evicted in-place.
    """
    if not messages or not path:
        return 0
    evicted = 0
    superseded_added = False
    cache_horizon = int(cache_horizon or 0)
    _sup = superseded if isinstance(superseded, list) else None
    _ev_paths: list[str] = [path]
    # oldest first -> keep the newest read of the path alive
    for entry in lru.alive_by_path(path, kind="read_file"):
        idx = int(entry.get("idx", -1))
        if idx < 0 or idx >= len(messages):
            continue
        if exclude_idx is not None and idx == int(exclude_idx):
            continue
        msg = messages[idx]
        if msg.get("role") != "tool" or msg.get("name") != "read_file":
            continue
        old = str(msg.get("content", ""))
        if not old or old.startswith("[System: Content of"):
            lru.mark_evicted(idx)
            continue
        _entry_ps = [str(x) for x in (entry.get("paths") or ()) if str(x or "").strip()]
        if idx < cache_horizon:
            # Prefix message stays untouched in context so KV cache survives and
            # unedited sibling files in a batch read remain valid; only mark the
            # edited target path as superseded!
            _rem_ps = [xp for xp in _entry_ps if not _paths_match(xp, path)]
            if _rem_ps and len(_entry_ps) > 1:
                entry["paths"] = _rem_ps
                if _paths_match(str(entry.get("path") or ""), path):
                    entry["path"] = _rem_ps[0]
            else:
                lru.mark_evicted(idx)
            superseded_added = True
            if _sup is not None and path not in _sup:
                _sup.append(path)
            continue
        for _ep in _entry_ps:
            if _ep not in _ev_paths:
                _ev_paths.append(_ep)
        _marker_label = entry.get("path", "") or path
        if len(_entry_ps) > 1:
            _marker_label = f"{_marker_label} (+{len(_entry_ps) - 1} batch files)"
        messages[idx] = {
            **msg,
            "content": _recall_marker(_marker_label),
        }
        lru.mark_evicted(idx)
        evicted += 1
    if evicted or superseded_added:
        # SKIP-TRAP-FIX (2026-09-13): the read-guard set still contains the
        # path, so a fresh read_file returned "[SKIP: already read ... full
        # content is in your context]" — which is FALSE after eviction (the
        # content is gone). Drop all paths carried by an in-place evicted entry
        # (or just `path` when only superseded across the cache horizon).
        _drop_read_guard_paths(_ev_paths)
        _drop_read_signatures(_ev_paths, exclude_path=path if exclude_idx is not None else None)
    return evicted


def _drop_read_signatures(paths, *, exclude_path: str | None = None) -> int:
    """Remove evicted read_file paths from tools.runner._read_signatures."""
    _wanted = [str(p).strip() for p in (paths or []) if str(p or "").strip()]
    if not _wanted:
        return 0
    try:
        from tools.runner import _read_signatures as _rs_map
    except (ImportError, AttributeError):
        return 0
    if not isinstance(_rs_map, dict):
        return 0
    dropped = 0
    for _dp in _wanted:
        if exclude_path and _paths_match(_dp, exclude_path):
            continue
        for _k in [k for k in list(_rs_map) if _paths_match(k, _dp)]:
            _rs_map.pop(_k, None)
            dropped += 1
    return dropped


def release_evicted_reads(paths, *, exclude_path: str | None = None) -> int:
    """Atomically release evicted/compacted paths from read-guard AND read-signatures."""
    dropped = _drop_read_guard_paths(paths)
    _drop_read_signatures(paths, exclude_path=exclude_path)
    return dropped


def forget_reads_out_of_sight(messages: list) -> int:
    """A file counts as read only while the output of its read_file stands in
    *messages*; files that came in another way (the start of a run, an
    earlier part) can be read again when that text is gone."""
    from tools.runner import _files_read_in_run
    known = list(_files_read_in_run.get(None) or ())
    there = [p for i, m in enumerate(messages) if m.get("role") == "tool" for p in _read_paths_for_tool_msg(messages, i)]
    return release_evicted_reads([k for k in known if not any(_paths_match(str(k), t) for t in there)])


def _drop_read_guard_paths(paths) -> int:
    """Remove paths from tools.runner._files_read_in_run so a re-read is
    allowed again after their content was evicted from the context.

    PATH-FORM MISMATCH (2026-10-17): the read guard stores
    utils.file.normalize_tool_path() results - ABSOLUTE, forward-slash,
    lowercase - while the LRU keeps whatever the model sent, usually a
    workspace-relative path ("src/app.py"). A plain set.discard() therefore
    missed, which made the 2026-09-13 SKIP-TRAP fix and the mask-first path
    silent no-ops. Matching by trailing path segment covers both forms.

    Dropping an entry only means "a re-read is allowed" (a small token cost),
    never a correctness problem, so this errs towards dropping."""
    try:
        from tools.runner import _files_read_in_run as _fri
        _rs = _fri.get(None)
    except (ImportError, AttributeError) as _e:
        logging.debug("SKIP-TRAP read-guard drop skipped: %s", _e)
        return 0
    if _rs is None:
        return 0
    _wanted = [str(p).strip() for p in (paths or []) if str(p or "").strip()]
    if not _wanted:
        return 0
    _dropped = 0
    for _g in list(_rs):
        if any(_paths_match(str(_g), _w) for _w in _wanted):
            _rs.discard(_g)
            _dropped += 1
    if _dropped:
        logging.debug("SKIP-TRAP: read guard released %d path(s)", _dropped)
    return _dropped


def _evict_stale_tool_outputs(
    *,
    messages: list[dict],
    lru: ToolContextLRU,
    target_token_budget: int,
    hard_floor_tokens: int,
    protect_paths: list[str] | None = None,
    cache_horizon: int = 0,
    evicted_paths_out: list[str] | None = None,
) -> int:
    """
    Phase 2 semantic eviction:
    - keeps conversational turns intact
    - evicts lowest-TTL tool outputs first
    - replaces evicted payloads with strict recall markers
    - protect_paths (WORKING SET, audit 2026-10-24): read_file outputs for
      the run's current focus files are never evicted — masking the file the
      model is actively editing is the direct cause of memory-based edits
      ("old_text not found" loops after compression).
    - cache_horizon: prefer masking messages at idx >= cache_horizon (uncached
      tail) before falling back to earlier prefix entries when more room is needed.
    """
    if not messages:
        return 0
    _protect = {str(p).replace("\\", "/").rstrip("/").lower()
                for p in (protect_paths or [])}

    est = _estimate_ctx_tokens(messages)
    if est <= target_token_budget:
        return 0

    horizon = max(0, int(cache_horizon or 0))
    candidates = (
        sorted(lru.candidates(), key=lambda e: int(e.get("idx", -1)) < horizon)
        if horizon > 0 else lru.candidates()
    )

    evicted = 0
    _evicted_read_paths: list[str] = []
    for entry in candidates:
        if est <= target_token_budget:
            break
        idx = int(entry.get("idx", -1))
        if idx < 0 or idx >= len(messages):
            continue
        msg = messages[idx]
        if msg.get("role") != "tool":
            continue
        if _protect and str(msg.get("name", "")) == "read_file":
            # a protected focus file's read output stays verbatim. The content
            # carries the path as str(Path) — backslashes and original case on
            # Windows — while _protect is forward-slash lowercase: normalize
            # both sides or the match never fires outside POSIX.
            _msg_text = str(msg.get("content", "")).replace("\\", "/").lower()
            if any(pp and (pp in _msg_text) for pp in _protect):
                continue
        old = str(msg.get("content", ""))
        if not old:
            continue
        if old.startswith("[System: Content of"):
            continue

        p = entry.get("path", "") or msg.get("name", "tool output")
        _entry_ps = [str(x) for x in (entry.get("paths") or ()) if str(x or "").strip()]
        if p and str(entry.get("kind", "") or "") == "read_file" and str(p) not in _entry_ps:
            _entry_ps.insert(0, str(p))
        _marker_p = f"{p} (+{len(_entry_ps) - 1} batch files)" if len(_entry_ps) > 1 else p
        placeholder = _recall_marker(_marker_p)
        messages[idx] = {
            **msg,
            "content": placeholder,
        }
        lru.mark_evicted(idx)
        if str(entry.get("kind", "") or "") == "read_file":
            for _ep in (_entry_ps or ([str(p)] if p else [])):
                if _ep not in _evicted_read_paths:
                    _evicted_read_paths.append(_ep)
        # P1-4 FIX: Incremental token delta instead of O(n) full re-scan.
        # Previously: est = _estimate_ctx_tokens(messages) — O(n) per eviction.
        # Now: adjust by the delta of old vs placeholder content.
        est -= (len(old) // 3) - (len(placeholder) // 3)
        evicted += 1
        if est <= hard_floor_tokens:
            break

    # SKIP-TRAP (2026-10-17): this is the mask-first path (default on) and it
    # returned only a COUNT, so the caller could not clean the read guard - the
    # same trap as in evict_stale_reads_for_path, plus the path-form mismatch
    # documented on _drop_read_guard_paths. A masked read_file stayed in
    # _files_read_in_run, so a fresh full read answered "[SKIP: ... already
    # read ... the full content is in your context above]" while the content
    # was gone.
    if _evicted_read_paths:
        if evicted_paths_out is not None:
            evicted_paths_out.extend(_evicted_read_paths)
        release_evicted_reads(_evicted_read_paths)

    return evicted


# ── Rule-based compression (fallback on LLM failure) ─────────────────────────
_RULE_NOTICE_MARKERS = (
    "[RUNTIME NOTICE]", "[CTX CRITICAL:", "[CTX: ~", "[CTX:",
    "[PLAN-PIN", "[SYSTEM]", "[READ LADDER]", "[LOOP DETECTED]",
    "[GRACE ROUND", "[TIMEOUT]", "[JSON parse error", "[CTX-HORIZON]",
    "[CONTEXT DROPPED",
)


# What the user writes while a run is working starts with this line.
STEER_HEAD = "[OWNER STEER"


def pin_steers(pin: dict, steers: list[str]) -> dict:
    """*pin* plus the mid-run messages that are not in it yet. The goal block
    is the one message that outlives compression and the change of chunk."""
    new = [s for s in steers if s not in str(pin.get("content") or "")]
    if not new:
        return pin
    return {**pin, "content": str(pin.get("content") or "")
            + f"\n\n{STEER_HEAD}S so far, in this order - they still apply, the last one wins]\n"
            + "\n".join(f"- {s}" for s in new)}


def _append_message(out: list[dict], msg: dict) -> None:
    """Append *msg*; two user messages in a row become one, no word is lost."""
    if not (out and msg.get("role") == "user" and out[-1].get("role") == "user"):
        out.append(msg)
        return
    a, b = out[-1].get("content"), msg.get("content")
    if isinstance(a, list) or isinstance(b, list):
        both: list | str = [part for c in (a, b) for part in (
            c if isinstance(c, list) else [{"type": "text", "text": str(c or "")}])]
    else:
        both = f"{a or ''}\n\n{b or ''}"
    out[-1] = {**out[-1], "content": both}


def _drop_whole_oldest(
    messages: list,
    target_tokens: int,
    *,
    protect_prefix: int = 0,
    keep_recent: int = 0,
    protected_ids: set | None = None,
    protect_first_user: bool = True,
) -> tuple[list, int, list[str]]:
    """Drop the oldest whole messages/turns until the estimate fits.

    Whole-message dropping is the last deterministic lever: masking tool
    outputs (phase 1) and removing notices (phase 2) can leave many small
    messages that still add up. This helper never splits an assistant
    ``tool_calls`` message from its tool results and never touches the
    protected prefix (system + summary), the recent tail, or the first user
    task message.

    Returns (messages, dropped_count, evicted_paths).
    """
    if not messages:
        return [], 0, []
    # ids() returns int - keep the set explicitly typed so additions type-check.
    protected: set[int] = set(protected_ids or ())
    for _i, _m in enumerate(messages):
        if (_i < max(0, int(protect_prefix or 0)) or _m.get("role") == "system"
                or (_m.get("role") == "user" and STEER_HEAD in str(_m.get("content")))):
            protected.add(id(_m))
    if keep_recent and int(keep_recent) > 0:
        for _m in messages[-int(keep_recent):]:
            protected.add(id(_m))
    if protect_first_user:
        for _m in messages:
            if _m.get("role") == "user":
                protected.add(id(_m))
                break

    _est = _estimate_ctx_tokens(messages)
    _target = max(0, int(target_tokens or 0))
    out: list[dict] = []
    dropped = 0
    evicted: list[str] = []
    # EOD-AUDIT P1-2 (2026-11-01): appending the remainder as one block can
    # join two user messages once the span between them was dropped —
    # strict-alternation templates reject user,user right after compression.
    # _append_message() therefore joins the two into one message.
    _i = 0
    while _i < len(messages):
        _m = messages[_i]
        if id(_m) in protected:
            _append_message(out, _m)
            _i += 1
            continue
        if _est <= _target:
            for _rest in messages[_i:]:
                _append_message(out, _rest)
            break
        # A write/edit/read call and its results are one turn. DROP-INTEGRITY
        # (2026-10-31): deleting the assistant half alone leaves an orphaned
        # role=tool message, which the server rejects.
        _group = [_m]
        _j = _i + 1
        if _m.get("role") == "assistant" and _m.get("tool_calls"):
            _ids = {
                str((_tc or {}).get("id") or "")
                for _tc in (_m.get("tool_calls") or [])
                if isinstance(_tc, dict)
            }
            while _j < len(messages) and messages[_j].get("role") == "tool":
                _t = messages[_j]
                _tid = str(_t.get("tool_call_id") or "")
                # Missing ids are tolerated (group by position); a concrete
                # foreign id means this tool result belongs to another turn.
                if _ids and _tid and _tid not in _ids:
                    break
                _group.append(_t)
                _j += 1
        if any(id(_x) in protected for _x in _group):
            # The turn straddles the protected tail boundary; leave it intact.
            out.extend(_group)
            _i = _j
            continue
        for _x in _group:
            _ep = _extract_read_file_paths(_x)
            if _ep:
                evicted.extend(_ep)
            elif _x.get("role") == "tool":
                evicted.extend(_RE_READ_PATH.findall(str(_x.get("content") or "")))
        _est -= _estimate_ctx_tokens(_group)
        dropped += len(_group)
        _i = _j
    return out, dropped, evicted


def _trim_kept_thinking(msgs: list, cap: int) -> tuple[list, int, int]:
    """THINKING-TRIM (2026-12-12): only at a full compression, where the
    prompt after the system part is rebuilt anyway. Thinking counts as much
    as tool output:
      - a thinking loop is context poison: the whole block is dropped
        (utils.tool.text_has_loop, the detector that also stops it live);
      - long thinking keeps its last ``cap`` chars (0 = uncut), like
        TAIL-TOOL-CAP keeps the end of tool output;
      - short thinking stays as it is.
    The result is idempotent (a second compression leaves it unchanged),
    so later rounds reuse the KV cache again. Normal rounds and the
    byte-stable partial tail are not touched.

    Returns (messages, blocks dropped as loops, blocks cut); changed
    messages are copies.
    """
    _cap = max(0, int(cap or 0))
    out = list(msgs)
    looped = capped = 0
    for _i, _m in enumerate(out):
        if not (isinstance(_m, dict) and _m.get("role") == "assistant"
                and _m.get("reasoning_content")):
            continue
        _r = str(_m.get("reasoning_content"))
        if _text_has_loop(_r):
            out[_i] = {k: v for k, v in _m.items() if k != "reasoning_content"}
            looped += 1
            continue
        if _cap and len(_r) > _cap:
            _mark = f"[thinking cut: the last part of {len(_r)} chars is kept]\n"
            _keep = max(0, _cap - len(_mark))
            out[_i] = {**_m, "reasoning_content": _mark + (_r[-_keep:] if _keep else "")}
            capped += 1
    return out, looped, capped


def _merge_drop_marker(out: list, dropped: int) -> None:
    """Tell the model that older turns were removed, without a second user
    turn in a row: prepend to the first remaining user message."""
    if dropped <= 0:
        return
    _msg = (
        f"[CONTEXT DROPPED: {dropped} older message(s) removed to fit the "
        f"context window. Re-read a file before editing if its content is "
        f"missing.]"
    )
    _pos = 0
    while _pos < len(out) and out[_pos].get("role") == "system":
        _pos += 1
    for _j in range(_pos, len(out)):
        if out[_j].get("role") == "user":
            out[_j] = {**out[_j],
                       "content": _msg + "\n\n" + str(out[_j].get("content") or "")}
            return
    out.insert(_pos, {"role": "user", "content": _msg})


def _compress_rule_based(messages: list, target_tokens: int = 0,
                         keep_recent_msgs: int = 12,
                         tail_tool_max_chars: int = 0) -> tuple:
    """Deterministic, rule-based compression.

    Fallback for when the LLM summary fails repeatedly or is too
    expensive: replaces older large tool outputs (outside the last
    keep_recent_msgs) with recall markers, removes redundant
    notices and finally drops whole old messages/turns until
    target_tokens is undershot. System, the first user task and the
    recent tail are preserved.

    A deliberate cache bust (like every compression); the caller then resets
    LRU/horizon. Purely deterministic and without further inference.

    Returns (messages, evicted_paths) — evicted_paths for the read guard.
    """
    if not messages:
        return list(messages), []
    out = [dict(m) for m in messages]  # shallow copies, indices stay stable
    out, _th_looped, _th_capped = _trim_kept_thinking(out, tail_tool_max_chars)
    if _th_looped or _th_capped:
        logger.info("[CTX-COMPRESS] rule-based: %d thinking loop(s) dropped, %d thinking block(s) cut",
                    _th_looped, _th_capped)
    target_tokens = max(0, int(target_tokens or 0))
    _keep = max(0, int(keep_recent_msgs or 0))
    _est = _estimate_ctx_tokens(out)
    _evicted_paths: list[str] = []

    # Protected: system, first user task, recent tail. Identity-based so
    # deleting earlier messages cannot accidentally shift the tail.
    _protected: set = {id(m) for m in out if m.get("role") == "system"}
    if _keep:
        for _m in out[-_keep:]:
            _protected.add(id(_m))
    for _m in out:
        if _m.get("role") == "user":
            _protected.add(id(_m))
            break

    # 1) Oldest large tool outputs -> recall marker
    for _m in out:
        if _est <= target_tokens:
            break
        if id(_m) in _protected or _m.get("role") != "tool":
            continue
        if not isinstance(_m.get("content"), str):
            continue
        _old = _m["content"]
        if not _old or _old.startswith("[System: Content of"):
            continue
        _paths_in = _extract_read_file_paths(_m) or _RE_READ_PATH.findall(_old)
        _p0 = (_paths_in[0] if _paths_in else (_m.get("name") or "tool output"))
        _marker = _recall_marker(str(_p0))
        _est -= (len(_old) // 3) - (len(_marker) // 3)
        _m["content"] = _marker
        if _paths_in:
            _evicted_paths.extend(_paths_in)

    # 2) Remove redundant notice user messages
    if _est > target_tokens:
        _kept: list = []
        for _m in out:
            if (id(_m) not in _protected and _m.get("role") == "user"
                    and str(_m.get("content") or "").startswith(_RULE_NOTICE_MARKERS)):
                _est -= len(str(_m.get("content") or "")) // 3
                continue
            _kept.append(_m)
        out = _kept

    # 3) Drop whole old messages/turns (not only payloads)
    if _est > target_tokens and target_tokens > 0:
        out, _dropped, _drop_paths = _drop_whole_oldest(
            out, target_tokens, keep_recent=_keep, protect_first_user=True)
        if _dropped:
            _merge_drop_marker(out, _dropped)
            _evicted_paths.extend(_drop_paths)

    # 4) Tail-Tool-Cap: kept tool outputs are the after-size driver
    _cap = max(0, int(tail_tool_max_chars or 0))
    if _cap and _keep:
        for _i in range(max(0, len(out) - _keep), len(out)):
            _m = out[_i]
            if _m.get("role") != "tool":
                continue
            _c = str(_m.get("content") or "")
            if len(_c) > _cap:
                _evicted_paths.extend(_read_paths_for_tool_msg(out, _i))
                _dropped_chars = len(_c) - _cap
                out[_i] = {
                    **_m,
                    "content": (
                        f"[... first {_dropped_chars} of {len(_c)} chars dropped "
                        f"(duo_compress_tail_tool_max_chars={_cap})]\n" + _c[-_cap:]
                    ),
                }

    # Deduplicate path strings; the read guard handles both path forms.
    return out, list(dict.fromkeys(_evicted_paths))


def _validate_compression_summary(summary: str,
                                   written_files: list[str],
                                   done_tasks: list[str],
                                   known_partitions: list[str] | None = None,
                                   plan_anchor: str = "") -> bool:
    if known_partitions is None:
        known_partitions = []
    if len(summary.strip()) < 80:
        return False
    if written_files:
        if not any(f.split("/")[-1] in summary
                   for f in written_files):
            return False
    hallucination_phrases = [
        "task complete", "all done", "successfully completed",
        "finished all", "implementation complete"
    ]
    if not written_files:
        if any(p in summary.lower() for p in hallucination_phrases):
            return False
    if known_partitions:
        _present = [p for p in known_partitions if p in summary]
        if len(_present) < len(known_partitions) // 2:
            _missing = [p for p in known_partitions if p not in summary]
            logger.warning(
                "[COMPRESSION] Summary dropped %d/%d partition labels. Missing: %s",
                len(_missing), len(known_partitions), ", ".join(_missing[:5]))
            return False
    if plan_anchor:
        # Minimum of 2 hits (25% of the plan words): forces real content takeover, tolerates omissions
        import re as _re_plan
        _plan_words = list(dict.fromkeys(
            w.lower() for w in _re_plan.findall(
                r"[A-Za-z\xc4\xd6\xdc\xe4\xf6\xfc0-9_]{4,}", plan_anchor)
        ))
        if _plan_words:
            _hit = sum(1 for w in _plan_words if w in summary.lower())
            if _hit < max(2, int(len(_plan_words) * 0.25)):
                logger.warning(
                    "[COMPRESSION] Summary dropped plan anchor (%d/%d words).",
                    _hit, len(_plan_words))
                return False
    return True

    

_SUMMARY_RE = re.compile(r"\[CONTEXT SUMMARY[^\]]*\]\n(.*?)\n\[END SUMMARY\]", re.DOTALL)
_LOCAL = "## State Reconstruction (compression model unavailable)\n"
_NOTED = "**What you noted so far:**\n"
_FAILED = "**The last command failed, this is still open:**\n"
_RUNNING = "**Background processes that run:**\n"
_COMMAND_TOOLS = ("run_bash", "run_tests")


def _newest(texts: list, max_chars: int) -> list:
    """The last of `texts` that fit into `max_chars`, in their order."""
    out: list = []
    for text in reversed(texts):
        max_chars -= len(text)
        if max_chars < 0:
            break
        out.insert(0, text)
    return out


def _handover(older: Sequence, tail: Sequence) -> str:
    """What a summary without a model can still pass on from the `older` messages: what
    the coder wrote itself, a command that still fails (both also from the summary
    before), running processes. The `tail` stays in the chat."""
    from tools.background import list_background
    from utils.tool import run_bash_failed
    notes, failed = [], ""
    for m in older:
        text = _session_msg_text(m).strip()
        if m.get("role") == "user":
            for before in _SUMMARY_RE.findall(text):
                before = before.partition("\nContinue implementing")[0].partition(_RUNNING)[0]
                before, _, failed = before.partition(_FAILED)
                failed = failed.strip()
                frame, own, listed = before.partition(_NOTED)
                listed = listed if own else "" if _LOCAL in frame else frame[:2500]  # what a model summed up
                notes = [line for line in listed.splitlines() if line.strip()]
        elif m.get("role") == "assistant" and text:
            said = " ".join(_RE_THINK_BLOCK.sub("", text).split())
            notes += ["- " + said[:600]] if said else []
        elif m.get("name") in _COMMAND_TOOLS:
            failed = "" if not run_bash_failed(text) else text if len(text) < 900 else text[:200] + " ... " + text[-600:]
    if any(m.get("name") in _COMMAND_TOOLS for m in tail):
        failed = ""  # a newer result says how things are
    running = [f"- {p['handle']}: {p['cmd']}" for p in list_background() if p["running"]]
    parts = ((_NOTED, "\n".join(_newest(notes, 4000))),
             (_FAILED, failed), (_RUNNING, "\n".join(running)))
    return "".join(f"\n{title}{text}\n" for title, text in parts if text)


def _build_local_fallback_summary(original_task: str, written_files: list,
                                  done_tasks: list, explore_ctx: str, older: Sequence = (), tail: Sequence = ()) -> str:
    """Local (no-LLM) compression summary — instant, deterministic.

    Used when the compression-LLM call fails (e.g. ReadTimeout) or when
    duo_compress_local_only is set. Keeps the anchors a later round needs:
    original task, written files, completed subtasks, partition labels and
    what _handover() finds.
    """
    _fallback_files = ", ".join(written_files[:10]) if written_files else "none"
    _fallback_done  = ", ".join(done_tasks[:5])    if done_tasks    else "none"
    import re as _re_fb
    _fb_parts = _re_fb.findall(r'partition\s*=\s*"([^"]+)"', explore_ctx or "")
    _summary = (
        f"{_LOCAL}\n"
        f"**Original Task:** {original_task[:300]}\n\n"
        f"**Written Files:** {_fallback_files}\n"
        f"**Completed Subtasks:** {_fallback_done}\n"
    )
    if _fb_parts:
        _summary += "\n**Preserved Partitions:**\n"
        for _p in list(dict.fromkeys(_fb_parts))[:12]:
            _summary += f"- partition: {_p}\n"
    _summary += _handover(older, tail)
    _summary += (
        "\nContinue implementing — do not re-write completed files unless fixing a bug; "
        "call read_file before inspecting or editing any file whose content was compressed."
    )
    return _summary


async def _compress_tool_context(
    messages: list,
    model: str,
    port: int,
    client,
    system_prompt: str,
    original_task: str,
    written_files: list,
    done_tasks: list,
    goal_pin: dict | None = None,
    keep_recent_msgs: int = 12,
    plan_state: str = "",
    plan_anchor_text: str = "",
    last_test_status: str = "",
    explore_ctx: str = "",
    tool_rounds: int = 0,
    max_tool_rounds: int = 0,
    compression_mode: str = "full",
    cut_index: int = -1,
    read_timeout: float = 180.0,
    local_only: bool = False,
    aggressive_retry: bool = False,
    tail_tool_max_chars: int = 0,
    target_tokens: int = 0,
    ctx_tokens: int = 0,
) -> tuple[list, set, dict]:


    _keep_recent = max(0, int(keep_recent_msgs or 0))
    _partial = (str(compression_mode or "full").lower() == "partial")
    _cut = int(cut_index or -1)
    _history_msgs = [m for m in messages if m.get("role") != "system"]
    if goal_pin:
        _history_msgs = [
            m for m in _history_msgs
            if not (m.get("role") == goal_pin.get("role") and m.get("content") == goal_pin.get("content"))
        ]
    if not (_partial and 0 < _cut < len(messages)):
        _history_msgs, _th_looped, _th_capped = _trim_kept_thinking(
            _history_msgs, tail_tool_max_chars)
        if _th_looped or _th_capped:
            logger.info(
                "[CTX-COMPRESS] %d thinking loop(s) dropped, %d thinking block(s) cut to %d chars",
                _th_looped, _th_capped, int(tail_tool_max_chars or 0))
    if _partial and 0 < _cut < len(messages):
        # PARTIAL COMPRESSION (2026-09-04): condense only the messages up to _cut.
        # The tail from _cut on stays byte-identical at the end -> the
        # llama.cpp --cache-reuse KV shift can reuse this suffix after the rebuild.
        # _cut references indexes of the ORIGINAL messages
        # (system sits at [0] and is rebuilt separately below as _system_msg).
        _older_msgs = list(messages[:_cut])
        _recent_tail_msgs = list(messages[_cut:])
    elif _keep_recent > 0 and int(ctx_tokens or 0) > 0:
        # CTX-SCALED TAIL (5% of ctx, clamped 1k..8k tokens): scales recent
        # verbatim messages with context size and keeps at least the newest turn:
        # a file read last and dropped here is read again, over and over.
        _tail_tok_budget = max(1024, min(8192, int(int(ctx_tokens) * 0.05)))
        _max_tail_msgs = max(1, min(_keep_recent, len(_history_msgs) - 2))
        _tail_acc: list = []
        _tail_toks = 0
        for _cand_m in reversed(_history_msgs):
            _cm_tok = max(1, _estimate_ctx_tokens([_cand_m]))
            # A tool result without its call would be thrown away below, so the
            # call comes along even when a notice stands after the result.
            if any(_m.get("role") == "assistant" for _m in _tail_acc) and (
                    len(_tail_acc) >= _max_tail_msgs
                    or (len(_tail_acc) >= 2 and _tail_acc[-1].get("role") != "tool"
                        and (_tail_toks + _cm_tok) > _tail_tok_budget)):
                break
            _tail_acc.append(_cand_m)
            _tail_toks += _cm_tok
        _tail_acc.reverse()
        _split_i = len(_history_msgs) - len(_tail_acc)
        _older_msgs = list(_history_msgs[:_split_i])
        _recent_tail_msgs = _tail_acc
    elif _keep_recent > 0 and len(_history_msgs) > _keep_recent:
        _older_msgs = list(_history_msgs[:-_keep_recent])
        _recent_tail_msgs = list(_history_msgs[-_keep_recent:])
    else:
        _older_msgs = list(_history_msgs)
        _recent_tail_msgs = []

    # PAIR-INTEGRITY (2026-10-03): the count-based tail boundary can land
    # between an assistant tool_calls message and its tool result. A tail
    # STARTING with an orphan role=="tool" message is rejected by the
    # server ("tool message must follow tool_calls") - trim until the
    # first tail message is not an orphaned tool result, and record
    # moved tool outputs in _older_msgs so their paths enter _condensed_files.
    while _recent_tail_msgs and _recent_tail_msgs[0].get("role") == "tool":
        _older_msgs.append(_recent_tail_msgs.pop(0))

    _condensed_files: set = set()
    for _om in _older_msgs:
        for _rp in _extract_read_file_paths(_om):
            _condensed_files.add(_rp)

    _history_text = []
    for m in _older_msgs:
        role = m.get("role", "")
        content = m.get("content", "")
        if isinstance(content, list):
            # Tool-result messages
            content = " ".join(
                p.get("text", "") if isinstance(p, dict) else str(p)
                for p in content
            )
        if role == "assistant":
            _tc_list = m.get("tool_calls") or []
            if _tc_list and isinstance(_tc_list, list):
                _tc_parts: list[str] = []
                for _tc in _tc_list:
                    if not isinstance(_tc, dict):
                        continue
                    _fn_obj = _tc.get("function") or {}
                    _fn_name = str(_fn_obj.get("name") or _tc.get("name") or "").strip()
                    if not _fn_name:
                        continue
                    _raw_a = _fn_obj.get("arguments", _tc.get("arguments", ""))
                    if isinstance(_raw_a, dict):
                        try:
                            _arg_s = json.dumps(_raw_a, ensure_ascii=False)
                        except (TypeError, ValueError):
                            _arg_s = str(_raw_a)
                    else:
                        _arg_s = str(_raw_a or "")
                    _arg_s = " ".join(_arg_s.split())
                    if len(_arg_s) > 140:
                        _arg_s = _arg_s[:140] + "..."
                    _tc_parts.append(f"{_fn_name}({_arg_s})" if _arg_s else f"{_fn_name}()")
                if _tc_parts:
                    _history_text.append(f"[ASSISTANT TOOL_CALLS]: {', '.join(_tc_parts)}")
        if role in ("assistant", "tool") and content:
            _limit = 1500 if role == "tool" else 800
            _history_text.append(f"[{role.upper()}]: {content[:_limit]}")

    if not _history_text:
        # CUT-FIX companion (2026-09-08): returning silently looked like a
        # successful "done before=X after=X" and fed the 3-strike stop.
        logger.warning(
            "[CTX-COMPRESS] noop — nothing condensable before the cut "
            "(msgs=%d mode=%s cut=%d); returning original",
            len(messages), compression_mode, _cut,
        )
        return messages, set(), {"noop": True}

    _before = [s for m in messages if m.get("role") == "user" for s in _SUMMARY_RE.findall(_session_msg_text(m))]
    if _before:
        _history_text.insert(0, f"[SUMMARY OF THE WORK BEFORE]: {_before[-1][:4000]}")
    _compress_prompt = (
        f"Summarize the following coding session for context compression.\n\n"
        f"ORIGINAL TASK: {original_task}\n\n"
        f"ALREADY WRITTEN FILES: {', '.join(written_files) if written_files else 'none'}\n"
        f"COMPLETED SUBTASKS: {', '.join(done_tasks) if done_tasks else 'none'}\n"
        + (f"Current plan state: {plan_state}\n" if plan_state else "")
        + (f"LAST TEST RUN: {last_test_status}\n" if last_test_status else "")
        + (f"PROGRESS: round {tool_rounds} of ~{max_tool_rounds}\n" if max_tool_rounds else "")
        + "\n"
        f"SESSION HISTORY:\n" + "\n".join(_history_text) + "\n\n"
        f"Write a compact summary (max 400 words) covering:\n"
        f"1. What files were read and their key contents/structure\n"
        f"2. What was discovered (classes, methods, patterns, dependencies)\n"
        f"3. What was already implemented/written\n"
        f"4. What still needs to be done\n"
        f"5. Any important constraints or issues found\n"
        f"\n"
        f"Your summary MUST include these three sections, in this order:\n"
        f"1. KEY DECISIONS: The 3 most important choices made so far. If none yet, write 'none'.\n"
        f"2. CURRENT BLOCKER: If any test or build is currently failing, copy the exact error message (max 3 lines). If nothing is failing, write 'none'.\n"
        f"3. PROGRESS: X/Y files written, last tool round was {tool_rounds}.\n"
        f"\n"
        f"Be dense and technical. This replaces the full history."
    )

    # MINI-SHRINK-ESCALATION (2026-09-07): soft escalation on retry instead of
    # a hard token target — relevance stays the guiding principle, but the
    # second attempt may cut far more aggressively (else it just repeats the weakness).
    if aggressive_retry:
        _compress_prompt += (
            "\n\nYOUR PREVIOUS SUMMARY CUT TOO LITTLE (the session barely shrank). "
            "THIS TIME CUT AGGRESSIVELY: drop exhaustively described, no-longer-needed "
            "tool history and read_file dumps; keep only what later rounds still need. "
            "Relevance before quota, but do not shy away from a large reduction."
        )

    if explore_ctx:
        import re as _re_anchor
        _partitions = _re_anchor.findall(r'partition\s*=\s*"([^"]+)"', explore_ctx)
        if _partitions:
            _anchor = "\n\n## NON-COMPRESSIBLE CONTRACT ANCHORS\n"
            _anchor += "These partition labels and their key fields MUST appear verbatim in your summary:\n"
            for _p in list(dict.fromkeys(_partitions))[:12]:
                _anchor += f"- partition: {_p}\n"
            _anchor += (
                "Also preserve for each partition: exports, imports_internal, "
                "imports_external, touched_by_task, complexity_score.\n"
                "| PRESERVE THESE PARTITIONS EXACTLY AS LISTED ABOVE |"
            )
            _compress_prompt += _anchor

    if _recent_tail_msgs:
        _tail_items: list[str] = []
        for _tm in _recent_tail_msgs:
            _tr = str(_tm.get("role") or "")
            if _tr == "assistant" and isinstance(_tm.get("tool_calls"), list):
                for _ttc in _tm["tool_calls"]:
                    if isinstance(_ttc, dict):
                        _tfn = str((_ttc.get("function") or {}).get("name") or _ttc.get("name") or "").strip()
                        if _tfn:
                            _tail_items.append(f"call:{_tfn}")
            elif _tr == "tool":
                _tname = str(_tm.get("name") or "tool").strip()
                _tail_items.append(f"result:{_tname}")
            elif _tr in ("assistant", "user"):
                _tc_txt = str(_tm.get("content") or "").strip()
                if _tc_txt:
                    _tail_items.append(f"{_tr}:{' '.join(_tc_txt.split())[:80]}")
        if _tail_items:
            _tail_preview = "; ".join(_tail_items)
            if len(_tail_preview) > 400:
                _tail_preview = _tail_preview[:397] + "..."
            _compress_prompt += (
                "\n\nKEPT VERBATIM TAIL (already preserved right after your summary — "
                "do not repeat in detail):\n" + _tail_preview
            )

    if plan_anchor_text:
        _compress_prompt += (
            "\n\n## NON-COMPRESSIBLE PLAN ANCHOR\n"
            "The following plan must survive compression. Preserve its step "
            "intents and target files as verbatim as possible:\n"
            f"| PLAN: {plan_anchor_text} |"
        )

    _compress_usage: dict = {}
    if local_only:
        # LOCAL-ONLY (2026-09-08, duo_compress_local_only): skip the LLM
        # summary POST entirely. For hardware where that call routinely hits
        # the ReadTimeout (MoE with CPU experts, slow prefill) it is pure
        # dead time — and the local summary is more cache-friendly, since it
        # only lightly edits the summary message instead of rewriting it
        # (observed live: LLM summary -> 0% reuse, local summary -> 33%+).
        logger.info("Context compression: local-only mode - skipping the LLM summary call")
        _summary = _build_local_fallback_summary(
            original_task, written_files, done_tasks, explore_ctx, _older_msgs, _recent_tail_msgs)
    else:
        try:
            _c_gen_t0 = time.monotonic()  # GEN-TIME: duration of the compression POST
            _comp_req_payload = {
                "model":          model,
                "messages":       [{"role": "user", "content": _compress_prompt}],
                "stream":         False,
                "cache_prompt":   False,
                "temperature":    0.1,
                "repeat_penalty": 1.0,
                "repetition_penalty": 1.0,
                "max_tokens":     800,
                "thinking": False, "thinking_budget": 0,
                "reasoning_format": "none",
                "chat_template_kwargs": {"enable_thinking": False},
            }
            from core.model_sampling import set_disabled_reasoning_effort as _set_comp_re
            _set_comp_re(_comp_req_payload, model, empty_keeps_none=False)
            _resp = await client.post(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                json=_comp_req_payload,
                timeout=httpx.Timeout(connect=10.0, read=float(read_timeout or 180.0), write=10.0, pool=5.0),
            )
            _data = _resp.json()
            _u = _data.get("usage") or {}
            _tim = _data.get("timings") if isinstance(_data, dict) else None
            if _u.get("completion_tokens"):
                # TOKEN-TRACKER (2026-08-25): cached_tokens from prompt_tokens_details or timings.cache_n.
                try:
                    _cu_cached = int((_u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                except (AttributeError, TypeError, ValueError, KeyError):
                    _cu_cached = 0
                if not _cu_cached and isinstance(_tim, dict):
                    try:
                        _cu_cached = int(_tim.get("cache_n") or 0)
                    except (TypeError, ValueError):
                        _cu_cached = 0
                _c_e2e_ms = max(0.0, (time.monotonic() - _c_gen_t0) * 1000.0)
                from core.llm_transport import resolve_call_timings as _resolve_comp_timings
                _c_dec_ms, _c_eff_e2e, _c_pms, _c_dtps = _resolve_comp_timings(_u, _tim, _c_e2e_ms)
                _compress_usage = {
                    "completion_tokens": int(_u["completion_tokens"]),
                    "prompt_tokens": int(_u.get("prompt_tokens") or 0),
                    "cached_tokens": _cu_cached,
                    "gen_ms": int(round(_c_dec_ms)),
                    "e2e_ms": int(round(_c_eff_e2e)),
                    "prompt_ms": round(_c_pms, 1) if _c_pms > 0 else 0.0,
                    "decode_tps": round(_c_dtps, 2) if _c_dtps > 0 else 0.0,
                }
            if "choices" in _data:
                _summary = _data["choices"][0].get("message", {}).get("content", "").strip()
            else:
                _summary = _data.get("message", {}).get("content", "").strip()
            if _summary and "<think" in _summary.lower():
                _summary = _RE_THINK_BLOCK.sub("", _summary).strip()
            # EMPTY-SUMMARY-FALLBACK (2026-10-30): a model that ignores
            # enable_thinking answers with an empty content (only a think
            # block). That is NOT an exception, so the fallback below never
            # fired and the coder got an empty summary block. Treat it like
            # a failed call.
            if not _summary:
                logger.warning(
                    "[CTX-COMPRESS] LLM summary came back empty "
                    "(model=%s, thinking not suppressed) - using local fallback",
                    model)
                _summary = _build_local_fallback_summary(
                    original_task, written_files, done_tasks, explore_ctx, _older_msgs, _recent_tail_msgs)
        except Exception as _compress_err:
            logger.warning(
                "Context compression failed (%s: %s) - using fallback summary",
                type(_compress_err).__name__, _compress_err
            )
            _summary = _build_local_fallback_summary(
                original_task, written_files, done_tasks, explore_ctx, _older_msgs, _recent_tail_msgs)

    # New compressed message list
    _explored = list(dict.fromkeys(p for m in reversed(_older_msgs)
                                   if m.get("role") == "assistant" for p in _extract_read_file_paths(m)))[:40]
    _explored_str = "\n".join(f"  - {p}" for p in _explored) or "  (none recorded)"

    _system_msg = {"role": "system", "content": system_prompt}
    # PLAN-REINJECT-FIX (2026-08-31): the plan anchor is written not only into
    # the compression prompt, but also into the RESULTING summary message.
    # Previously the plan was completely lost on an LLM compression error
    # (fallback summary) — the coder no longer knew which subtask was running
    # and what was coming next (observed live: CTX-COMPRESS -> 3 tool calls
    # -> loop_detected stop). The anchor is cheap (a few hundred tokens) and
    # guarantees the plan ALWAYS survives compression.
    _plan_reinject = ""
    if plan_anchor_text:
        _plan_reinject = (
            f"[PLAN - must continue, do NOT deviate from these steps]\n{plan_anchor_text}\n\n"
        )
    _summary_msg = {
        "role": "user",
        "content": (
            f"TASK: {original_task}\n\n"
            + _plan_reinject
            + (f"[PLAN STATE: {plan_state}]\n\n" if plan_state else "")
            + (f"[LAST TEST: {last_test_status[:120]}]\n" if last_test_status else "") +
            f"[CONTEXT SUMMARY — previous tool calls compressed]\n{_summary}\n"
            f"[END SUMMARY]\n\n"
            f"[RECENT CONTEXT KEPT RAW: {len(_recent_tail_msgs)} latest messages]\n\n"
            f"PREVIOUSLY EXPLORED (earlier file contents were compressed — call read_file if you need to inspect or edit a file):\n{_explored_str}\n\n"
            f"[FILES ALREADY WRITTEN — do not re-write unless fixing a bug; call read_file before editing]:\n"
            + ("\n".join(f"  - {f}" for f in written_files) if written_files else "  (none yet)") + "\n\n"
            + "Continue implementing directly — re-read any compressed file before editing it."
        )
    }
    # BUG-F FIX: goal_pin (role:user) followed by _summary_msg (role:user) = consecutive user turns
    if goal_pin:
        _summary_msg = {
            **_summary_msg,
            "content": goal_pin.get("content", "") + "\n\n" + _summary_msg["content"]
        }
    _compressed = [_system_msg, _summary_msg]
    # TAIL-TOOL-CAP (2026-10-30, user decision "after: typically <= 15k"):
    # kept-tail tool outputs are the after-size driver (12-18 raw messages,
    # single read_file dumps reach 20k+ chars). Cap each kept tool output;
    # 0 = off. Setting: duo_compress_tail_tool_max_chars.
    # WHOLE WHILE THERE IS ROOM (2026-12-22): newest first, an output stays
    # whole as long as the result fills at most half of the target. The file
    # read last was cut at any context size, and the model guessed the rest.
    _cap = max(0, int(tail_tool_max_chars or 0))
    if _cap:
        _capped = 0
        _room = int(target_tokens or 0) // 2 - _estimate_ctx_tokens(_compressed)
        for _i, _m in reversed(list(enumerate(_recent_tail_msgs))):
            _toks = _estimate_ctx_tokens([_m])
            if _m.get("role") != "tool":
                _room -= _toks
                continue
            if _toks <= _room:
                _room -= _toks
                continue
            _room -= min(_toks, _cap // 3)  # what stays of it
            _c = _m.get("content") or ""
            if isinstance(_c, str) and len(_c) > _cap:
                # KEEP-THE-END (Audit 30.10): test/build errors, tracebacks
                # and diffs stand at the END of a tool output; keeping the
                # head would hide exactly the part the next round needs.
                # Head is dropped with a visible marker instead.
                # Release read_file paths whose head was dropped so the
                # read-guard never answers "[SKIP: full content is above]".
                _condensed_files.update(_read_paths_for_tool_msg(_recent_tail_msgs, _i))
                _dropped = len(_c) - _cap
                _recent_tail_msgs[_i] = dict(_m)
                _recent_tail_msgs[_i]["content"] = (
                    f"[... first {_dropped} of {len(_c)} chars dropped "
                    f"(duo_compress_tail_tool_max_chars={_cap})]\n"
                    + _c[-_cap:]
                )
                _capped += 1
            elif isinstance(_c, list):
                _new_parts = []
                _part_changed = False
                for _p in _c:
                    if isinstance(_p, dict) and _p.get("type") == "text":
                        _pt = _p.get("text") or ""
                        if isinstance(_pt, str) and len(_pt) > _cap:
                            _dropped = len(_pt) - _cap
                            _np = dict(_p)
                            _np["text"] = (
                                f"[... first {_dropped} of {len(_pt)} chars dropped "
                                f"(duo_compress_tail_tool_max_chars={_cap})]\n"
                                + _pt[-_cap:]
                            )
                            _new_parts.append(_np)
                            _part_changed = True
                            continue
                    _new_parts.append(_p)
                if _part_changed:
                    _condensed_files.update(_read_paths_for_tool_msg(_recent_tail_msgs, _i))
                    _recent_tail_msgs[_i] = dict(_m)
                    _recent_tail_msgs[_i]["content"] = _new_parts
                    _capped += 1
        if _capped:
            logger.info(
                "[CTX-COMPRESS] tail-tool-cap: %d kept tool output(s) truncated to %d chars",
                _capped, _cap,
            )
    _compressed.extend(_recent_tail_msgs)
    # WHOLE-TAIL-DROP (2026-10-31): the summary can be small while the kept
    # raw tail alone still exceeds the threshold (12-18 messages with several
    # read_file dumps). Cap only trims single tool payloads; this drops the
    # oldest whole tail turns until the target is met, keeping the newest
    # four messages (two turns) so the coder still sees its last action.
    if target_tokens and int(target_tokens) > 0:
        _compressed, _dropped_tail, _drop_paths = _drop_whole_oldest(
            _compressed, int(target_tokens), protect_prefix=2, keep_recent=4)
        if _dropped_tail:
            _compressed[1] = {
                **_compressed[1],
                "content": str(_compressed[1].get("content") or "")
                + f"\n\n[CONTEXT DROPPED: {_dropped_tail} older tail message(s) "
                  f"removed to fit the context window. Re-read a file before "
                  f"editing if its content is missing.]",
            }
            if _drop_paths:
                _condensed_files.update(str(_p) for _p in _drop_paths)
            logger.warning(
                "[CTX-COMPRESS] whole-tail-drop: removed %d message(s) to reach %d tokens",
                _dropped_tail, int(target_tokens),
            )
    if (
        not _partial
        and len(_compressed) > 2
        and _compressed[1].get("role") == "user"
        and _compressed[2].get("role") == "user"
    ):
        _c1 = str(_compressed[1].get("content") or "")
        _c2 = _compressed[2].get("content")
        if isinstance(_c2, list):
            _compressed[1] = {
                **_compressed[2],
                "content": ([{"type": "text", "text": _c1 + "\n\n"}] if _c1 else []) + list(_c2),
            }
        else:
            _compressed[1] = {
                **_compressed[2],
                "content": (_c1 + "\n\n" + str(_c2 or "")).strip(),
            }
        del _compressed[2]
    return _compressed, _condensed_files, _compress_usage


# -- Chat Session Compression ----------------------------------
# Difference to _compress_tool_context (code focus):

SESSION_COMPRESS_THRESHOLD = 20  # messages (= 10 turns) → compress
SESSION_COMPRESS_KEEP      = 6


def _session_msg_text(msg: dict) -> str:
    content = msg.get("content", "") if isinstance(msg, dict) else ""
    if isinstance(content, list):
        content = " ".join(
            p.get("text", "") if isinstance(p, dict) else str(p)
            for p in content
        )
    return str(content or "")


def _session_prefix_digest(msgs: list) -> str:
    """Deterministic digest over message roles and truncated normalized text."""
    h = hashlib.sha256()
    for m in msgs:
        role = str(m.get("role", "") if isinstance(m, dict) else "")
        text = _session_msg_text(m)[:600]
        h.update(role.encode("utf-8", errors="replace"))
        h.update(b"\x00")
        h.update(text.encode("utf-8", errors="replace"))
        h.update(b"\x01")
    return h.hexdigest()


async def _session_summary(_old_msgs: list, ctx_tokens: int = 0) -> tuple[str, int]:
    """Summary of older chat turns: (text, how many of them it covers).

    Cached per chat prefix; a cached summary that covers most of the turns
    is reused, so the count can be smaller than len(_old_msgs). The model gets
    what fits into half of its context, the newest turns first.
    """
    _history_lines = []
    for m in _old_msgs:
        role    = m.get("role", "")
        content = _session_msg_text(m)
        if role in ("user", "assistant") and content:
            label = "USER" if role == "user" else "ASSISTANT"
            _history_lines.append(f"[{label}]: {content[:600]}")

    if not _history_lines:
        return "", 0

    _reg_get = _registry_get
    _pipe_stream = _pipeline_chat_stream
    _sum_model = ""
    if _reg_get is not None:
        try:
            _sum_model = str(_reg_get("direct") or _reg_get("analyst") or "")
        except (TypeError, ValueError, RuntimeError):
            _sum_model = ""

    _covered_count = len(_old_msgs)
    _summary = ""
    _cache_key: tuple[str, str] | None = None
    if len(_old_msgs) >= 2 and _sum_model:
        _cache_key = (_sum_model, _session_prefix_digest(_old_msgs[:2]))
        _cached = _SESSION_SUMMARY_CACHE.get(_cache_key)
        if isinstance(_cached, dict):
            _cached_len = int(_cached.get("covered") or 0)
            if (
                2 <= _cached_len <= len(_old_msgs)
                and (len(_old_msgs) - _cached_len) < SESSION_COMPRESS_RECOMPUTE_DELTA
                and _session_prefix_digest(_old_msgs[:_cached_len]) == _cached.get("digest")
            ):
                _summary = str(_cached.get("summary") or "")
                _covered_count = _cached_len

    _used_llm_summary = False
    _fitting = _newest(_history_lines, int(ctx_tokens or 8192) * 3 // 2)  # half of it, at 3 characters a token
    if not _summary:
        if len(_fitting) < len(_history_lines):
            _older = _SESSION_SUMMARY_CACHE.get(_cache_key) if _cache_key else None
            _fitting.insert(0, f"[SUMMARY OF THE OLDER PART]: {_older['summary']}" if _older else "[The older part is left out.]")
        _compress_prompt = (
            "You are compressing a conversation history for a chat system. "
            "Create a compact but information-dense summary that preserves what matters for future responses.\n\n"
            "CONVERSATION HISTORY TO COMPRESS:\n"
            + "\n".join(_fitting)
            + "\n\n"
            "Write a compact summary (max 300 words) covering:\n"
            "1. Main topics discussed (most recent first)\n"
            "2. User preferences, style, or constraints they expressed\n"
            "3. Decisions made or conclusions reached\n"
            "4. Ongoing tasks or open questions the user has\n"
            "5. Any important context about the user or their project\n\n"
            "Be dense and factual. Use bullet points. "
            "This replaces older messages — the most recent messages are kept separately."
        )

        try:
            # Local aliases: the injectables are Callable | None until
            # init_compression() wires them; a None here lands in the except
            # below exactly like a failed call did before.
            if _reg_get is None or _pipe_stream is None:
                raise RuntimeError("compression pipeline not initialized")
            if _sum_model:
                import inspect as _inspect
                _ps_kw: dict = {}
                try:
                    _ps_params = _inspect.signature(_pipe_stream).parameters
                    _has_varkw = any(
                        p.kind == _inspect.Parameter.VAR_KEYWORD
                        for p in _ps_params.values()
                    )
                    if _has_varkw or "think" in _ps_params:
                        _ps_kw["think"] = False
                    if _has_varkw or "no_cache" in _ps_params:
                        _ps_kw["no_cache"] = True
                except (TypeError, ValueError):
                    pass
                _parts: list[str] = []
                async for tok in _pipe_stream(
                    _sum_model,
                    [{"role": "user", "content": _compress_prompt}],
                    0.1, 400,
                    **_ps_kw,
                ):
                    _parts.append(tok)
                _summary = _RE_THINK_BLOCK.sub("", "".join(_parts)).strip()
                if _summary:
                    _used_llm_summary = True
        except Exception as _sess_compress_err:
            logger.warning(
                "Session compression failed (%s: %s) - using plaintext fallback",
                type(_sess_compress_err).__name__, _sess_compress_err
            )

        if _used_llm_summary and _cache_key is not None:
            if len(_SESSION_SUMMARY_CACHE) >= _SESSION_SUMMARY_CACHE_MAX:
                _oldest_key = next(iter(_SESSION_SUMMARY_CACHE), None)
                if _oldest_key is not None:
                    _SESSION_SUMMARY_CACHE.pop(_oldest_key, None)
            _SESSION_SUMMARY_CACHE[_cache_key] = {
                "covered": len(_old_msgs),
                "digest": _session_prefix_digest(_old_msgs),
                "summary": _summary,
            }

    if not _summary:
        _summary = "Previous conversation covered: " + "; ".join(
            line[:120] for line in _history_lines[::2][-6:]
        )
    return _summary, _covered_count


async def summarize_dropped(dropped: list, ctx_tokens: int = 0) -> dict | None:
    """User-role summary of earlier turns that did not fit the history budget."""
    if not dropped:
        return None
    _summary, _covered = await _session_summary(dropped, ctx_tokens)
    if not _summary:
        return None
    _left = len(dropped) - _covered
    return {
        "role": "user",
        "content": (
            f"[CONVERSATION SUMMARY - {len(dropped)} earlier messages that no longer fit]\n"
            f"{_summary}\n"
            + (f"[{_left} more recent of them not in this summary]\n" if _left > 0 else "")
            + "[END SUMMARY - the conversation continues below]"
        ),
    }


async def _compress_chat_session(sess_msgs: list) -> list:


    _threshold = int(_settings.get("session_compress_threshold", SESSION_COMPRESS_THRESHOLD))
    if len(sess_msgs) <= _threshold:
        return sess_msgs

    # Split: old history (to compress) + fresh history (keep)
    _old_msgs  = sess_msgs[:-SESSION_COMPRESS_KEEP]
    _keep_msgs = sess_msgs[-SESSION_COMPRESS_KEEP:]

    _summary, _covered_count = await _session_summary(_old_msgs)
    if not _summary:
        return sess_msgs
    if _covered_count < len(_old_msgs):
        _keep_msgs = _old_msgs[_covered_count:] + _keep_msgs

    # ROLE FIX (2026-10-03): the summary used to be role="system" and was
    # silently filtered by _make_messages (chat_util drops system-role
    # session messages) - the model paid the LLM call and never saw the
    # summary. As a user-role block it reaches the prompt.
    _compressed_block = {
        "role":    "user",
        "content": (
            f"[CONVERSATION SUMMARY - {_covered_count} older messages compressed]\n"
            f"{_summary}\n"
            f"[END SUMMARY - current conversation continues below]"
        )
    }
    # ALTERNATION (2026-10-03): some chat templates (gemma/mistral
    # families) require strict user/assistant alternation. When the first
    # kept message is a user message, merge the summary into it instead of
    # emitting two user messages back to back.
    if _keep_msgs and _keep_msgs[0].get("role") == "user":
        _keep_msgs[0] = dict(_keep_msgs[0])
        _k0c = _keep_msgs[0].get("content")
        if isinstance(_k0c, list):
            _keep_msgs[0]["content"] = (
                [{"type": "text", "text": _compressed_block["content"] + "\n\n"}]
                + list(_k0c)
            )
        else:
            _keep_msgs[0]["content"] = _compressed_block["content"] + "\n\n" + str(_k0c or "")
        return _keep_msgs
    return [_compressed_block] + _keep_msgs

