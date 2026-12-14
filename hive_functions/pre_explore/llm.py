"""Pre-explore: LLM client, prompts, usage tracking (part of hive_functions/pre_explore)."""

from __future__ import annotations

from core.duo_helpers import _apply_thinking_fields
import asyncio
import httpx
import json
import re
import time

from .contracts import logger

# RETRY-CAP (audit A4, 2026-10-23): the explorer used 30 attempts. A dead
# port cost ~30 x (connect + backoff) ~= 3.5 min of dead waiting, and a
# ReadTimeout (read window up to 300 s) could burn 30 x the window = the
# whole pre-explore budget. Connect-class failures retry 5x (a llama-server
# starting up recovers in seconds); a ReadTimeout is not retried at all.
_LLM_MAX_ATTEMPTS = 5

# MODULE GLOBALS (2026-10-20): these three names were used via `global` in functions
# but never declared at module level - every read raised NameError and the
# LLM-driven pre-explore ran 30 attempts into the error.
_llm_client: "httpx.AsyncClient | None" = None
_llm_client_lock: "asyncio.Lock | None" = None
_pre_explore_usage: dict = {
    "completion_tokens": 0, "prompt_tokens": 0, "cached_tokens": 0,
    "gen_ms": 0.0, "e2e_ms": 0.0, "prompt_ms": 0.0, "requests": 0,
}


async def _get_llm_client() -> httpx.AsyncClient:
    global _llm_client, _llm_client_lock
    if _llm_client_lock is None:
        _llm_client_lock = asyncio.Lock()
    async with _llm_client_lock:
        if _llm_client is None:
            _llm_client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
                timeout=httpx.Timeout(connect=5.0, read=300.0, write=5.0, pool=2.0),
            )
        return _llm_client
def _needs_no_think(model_name: str) -> bool:


    lo = model_name.lower()
    return any(x in lo for x in ("qwen3", "bonsai"))


def _is_thinking_model(model_name: str) -> bool:

    lo = model_name.lower()
    return any(x in lo for x in ("qwen3.6", "bonsai"))


def _resolve_worker_thinking(thinking_override: bool | None, model_name: str) -> bool:
    """Worker thinking decision: an explicit UI override wins 1:1,
    otherwise the model name heuristic (_is_thinking_model) applies."""
    if thinking_override is not None:
        return bool(thinking_override)
    return _is_thinking_model(model_name)


def _compress_msgs(msgs: list[dict], keep_system: bool = True, keep_tail: int = 6) -> list[dict]:
    """
    When msgs grows large, collapse old file-read results into a single
    'files already read' summary note. Keeps the system prompt + last N messages.
    
    This is the key mechanism preventing ctx overflow on small-ctx workers:
    instead of truncating arbitrarily, we explicitly summarise what was read.
    """
    if len(msgs) <= keep_tail + 1:
        return msgs

    system = [m for m in msgs if m["role"] == "system"] if keep_system else []
    non_sys = [m for m in msgs if m["role"] != "system"]
    tail   = list(non_sys[-keep_tail:])
    dropped = list(non_sys[:-keep_tail])
    # Pair integrity: never start the kept tail with an orphaned role="tool" message.
    while tail and tail[0].get("role") == "tool":
        dropped.append(tail.pop(0))

    # M4 FIX: Cap tail total chars to prevent overflow from very large file-read messages.
    # Each tail message can contain up to MAX_FILE_CHARS (20000+), so 6 tail msgs = 120k chars.
    # For small-ctx workers (8k ctx → COMPRESS_CHAR_THRESHOLD ~24k), this is 5x the budget.
    # Solution: trim tail messages to fit within a reasonable budget.
    _TAIL_CHAR_BUDGET = 24000  # ~6000 tokens at chars/4
    _tail_chars = sum(len(m.get("content") or "") for m in tail)
    if _tail_chars > _TAIL_CHAR_BUDGET:
        _trimmed_tail: list[dict] = []
        _remaining_budget = _TAIL_CHAR_BUDGET
        for _tm in reversed(tail):
            _tc = str(_tm.get("content") or "")
            if len(_tc) <= _remaining_budget:
                _trimmed_tail.insert(0, _tm)
                _remaining_budget -= len(_tc)
            else:
                _trimmed_tail.insert(0, {
                    **_tm,
                    "content": _tc[:_remaining_budget] + "\n… [tail trimmed to fit context budget]",
                })
                break
        while _trimmed_tail and _trimmed_tail[0].get("role") == "tool":
            dropped.append(_trimmed_tail.pop(0))
        tail = _trimmed_tail

    # Count files already read from the dropped messages
    read_paths: list[str] = []
    for m in dropped:
        content = m.get("content") or ""
        # Match [read_file: path] markers — tolerate quotes, backslashes and extra whitespace
        # M10 FIX: post-strip quotes from path + normalize backslashes
        for match in re.finditer(r"\[read_file:\s*([^\]\r\n]+?)\s*\]", content):
            p = match.group(1).strip().strip("\"'").replace("\\", "/")
            if p and p not in read_paths:
                read_paths.append(p)

    if read_paths:
        summary_note = {
            "role": "user",
            "content": (
                f"[CONTEXT COMPRESSED — {len(dropped)} old messages dropped]\n"
                f"Files already read and processed ({len(read_paths)}): "
                f"{', '.join(read_paths)}\n"
                "Their content has been analysed. Continue with remaining files."
            ),
        }
        return system + [summary_note] + tail

    # No paths extracted (edge case) — still trim, just without the summary note
    return system + tail


def _reset_pre_explore_usage() -> None:
    global _pre_explore_usage
    _pre_explore_usage = {
        "completion_tokens": 0, "prompt_tokens": 0, "cached_tokens": 0,
        "gen_ms": 0.0, "e2e_ms": 0.0, "prompt_ms": 0.0, "requests": 0,
    }


def _snapshot_pre_explore_usage() -> dict:
    return dict(_pre_explore_usage)


def _usage_add(
    _u: dict,
    timings: dict | None = None,
    *,
    gen_ms: float = 0.0,
    e2e_ms: float = 0.0,
    prompt_ms: float = 0.0,
) -> None:
    if not _u or not _u.get("completion_tokens"):
        return
    try:
        _cached = int((_u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    except (AttributeError, TypeError, ValueError, KeyError):
        _cached = 0
    _tim = timings if isinstance(timings, dict) else (_u.get("timings") if isinstance(_u.get("timings"), dict) else None)
    if not _cached and isinstance(_tim, dict):
        try:
            _cached = int(_tim.get("cache_n") or 0)
        except (TypeError, ValueError):
            _cached = 0
    from core.llm_transport import resolve_call_timings as _resolve_pe_timings
    _g_ms, _e_ms, _p_ms, _ = _resolve_pe_timings(
        _u, _tim, e2e_ms or gen_ms, fallback_gen_ms=gen_ms,
    )
    if prompt_ms > 0 and _p_ms <= 0:
        _p_ms = float(prompt_ms)
    _pre_explore_usage["completion_tokens"] += int(_u["completion_tokens"])
    _pre_explore_usage["prompt_tokens"] += int(_u.get("prompt_tokens") or 0)
    _pre_explore_usage["cached_tokens"] += _cached
    _pre_explore_usage["gen_ms"] = float(_pre_explore_usage.get("gen_ms") or 0.0) + max(0.0, _g_ms)
    _pre_explore_usage["e2e_ms"] = float(_pre_explore_usage.get("e2e_ms") or 0.0) + max(0.0, _e_ms)
    _pre_explore_usage["prompt_ms"] = float(_pre_explore_usage.get("prompt_ms") or 0.0) + max(0.0, _p_ms)
    _pre_explore_usage["requests"] = int(_pre_explore_usage.get("requests") or 0) + 1


async def _llm(
    model, port, messages, *,
    stream=False, temp=0.7, max_tok=1024,
    top_p=1.0, top_k=20, min_p=0.0,
    penalty=1.0, presence_penalty=0.0,
    msg_cap=0, emit_tok=None,
    tools=None, thinking=False, thinking_budget=0,
    no_think=False,
    read_timeout: float = 300.0,
) -> dict:
    """
    Returns: {"content": str, "tool_calls": list[{"name": str, "args": dict}]}
    emit_tok receives only content tokens (no thinking, no tool JSON).
    """
    ms = list(messages[-msg_cap:] if msg_cap > 0 else messages)

    payload = {
        "model": model, "messages": ms, "stream": stream,
        # Multi-turn partition workers append tool results to the same growing
        # prefix: keep the KV cache alive across rounds (3-5x less prefill).
        "cache_prompt": True,
        "temperature": temp, "max_tokens": max_tok, "n_predict": max_tok,
        "repeat_penalty": penalty, "repeat_last_n": 128, "frequency_penalty": 0.1,
        "top_p": top_p, "top_k": top_k, "min_p": min_p,
        "presence_penalty": presence_penalty,
        "stream_options": {"include_usage": True},
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "required"
    _apply_thinking_fields(payload, thinking, thinking_budget)

    for attempt in range(_LLM_MAX_ATTEMPTS):
        content = ""
        tool_calls = []
        try:
            _c = await _get_llm_client()
            _req_timeout = httpx.Timeout(connect=5.0, read=read_timeout, write=5.0, pool=2.0)
            _t0 = time.monotonic()
            _t_first: float | None = None
            if stream:
                _last_u: dict | None = None
                _last_tim: dict | None = None
                async with _c.stream(
                    "POST", f"http://127.0.0.1:{port}/v1/chat/completions",
                    json=payload, timeout=_req_timeout,
                ) as r:
                    if r.status_code in (404, 503) and attempt < _LLM_MAX_ATTEMPTS - 1:
                        await asyncio.sleep(min(2.5, 0.4 * (attempt + 1)))
                        continue
                    if r.status_code != 200:
                        logger.warning("LLM stream HTTP %d port=%d", r.status_code, port)
                        return {"content": "", "tool_calls": []}
                    async for ln in r.aiter_lines():
                        ln = ln.strip()
                        if not ln or ln == "data: [DONE]":
                            continue
                        if ln.startswith("data: "):
                            ln = ln[6:]
                        try:
                            _chunk = json.loads(ln)
                        except json.JSONDecodeError:
                            continue
                        _u = _chunk.get("usage")
                        if isinstance(_u, dict) and _u.get("completion_tokens"):
                            _last_u = _u
                        _ctim = _chunk.get("timings")
                        if isinstance(_ctim, dict):
                            _last_tim = _ctim
                        d = (_chunk.get("choices") or [{}])[0].get("delta", {})
                        t = d.get("content", "")
                        if t:
                            if _t_first is None:
                                _t_first = time.monotonic()
                            content += t
                            if emit_tok:
                                await emit_tok(t)
                if _last_u is not None:
                    _now = time.monotonic()
                    _usage_add(
                        _last_u,
                        timings=_last_tim,
                        gen_ms=(max(0.0, (_now - _t_first) * 1000.0) if _t_first is not None else 0.0),
                        e2e_ms=max(0.0, (_now - _t0) * 1000.0),
                    )
            else:
                r = await _c.post(
                    f"http://127.0.0.1:{port}/v1/chat/completions",
                    json=payload, timeout=_req_timeout,
                )
                if r.status_code in (404, 503) and attempt < _LLM_MAX_ATTEMPTS - 1:
                    await asyncio.sleep(min(2.5, 0.4 * (attempt + 1)))
                    continue
                if r.status_code != 200:
                    logger.warning("LLM HTTP %d port=%d: %s", r.status_code, port, r.text[:200])
                    return {"content": "", "tool_calls": []}
                _rd = r.json()
                _msg = _rd["choices"][0]["message"]
                _usage_add(
                    _rd.get("usage") or {},
                    timings=_rd.get("timings") if isinstance(_rd, dict) else None,
                    e2e_ms=max(0.0, (time.monotonic() - _t0) * 1000.0),
                )
                content = _msg.get("content") or ""
                for tc in (_msg.get("tool_calls") or []):
                    fn = tc.get("function", {})
                    args_raw = fn.get("arguments", "{}")
                    try:
                        args_parsed = json.loads(args_raw) if isinstance(args_raw, str) else args_raw or {}
                    except (ValueError, TypeError):
                        args_parsed = {}
                    tool_calls.append({
                        "id": str(tc.get("id") or f"call_{len(tool_calls)}"),
                        "name": fn.get("name", ""),
                        "args": args_parsed,
                    })
            return {"content": content, "tool_calls": tool_calls}

        except httpx.ConnectError:
            logger.warning("LLM ConnectError port=%d attempt=%d", port, attempt + 1)
            await asyncio.sleep(min(2.0, 0.3 * (attempt + 1)))
        except httpx.ReadTimeout:
            # RETRY-CAP: the model hung for the full read window — retrying
            # the same prompt on the same port burns window x attempts. One
            # attempt, then the caller's fallback (static repo map) takes over.
            logger.warning("LLM ReadTimeout port=%d attempt=%d - not retrying", port, attempt + 1)
            return {"content": "", "tool_calls": []}
        except Exception as e:
            logger.error("LLM error port=%d attempt=%d: %s", port, attempt + 1, e)
            await asyncio.sleep(min(1.5, 0.2 * (attempt + 1)))

    logger.error("LLM FAILED after %d attempts port=%d model=%s", _LLM_MAX_ATTEMPTS, port, model)
    return {"content": "", "tool_calls": []}
