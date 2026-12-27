# -*- coding: utf-8 -*-
"""Shared HTTP transport, retry, recovery, SSE parsing, and usage helpers."""
from __future__ import annotations

import asyncio
from collections import deque
import contextlib
from dataclasses import dataclass, field
import json
import logging
import re
import time
from typing import Any, AsyncGenerator, Awaitable, Callable

import httpx
from utils.httpx_utils import LOCAL_HTTP as _LOCAL_HTTP

from core.duo_helpers import RE_THINK_CLEANUP as _RE_THINK_CLEANUP
from utils.messages import normalize_system_messages

_log = logging.getLogger("hivemind.llm_transport")

_ORIG_ASYNC_CLIENT = httpx.AsyncClient

_port_locks: dict[int, asyncio.Lock] = {}
_port_locks_loop: asyncio.AbstractEventLoop | None = None
_shared_local_client: httpx.AsyncClient | None = None
_shared_local_client_loop: asyncio.AbstractEventLoop | None = None


def get_port_lock(port: int) -> asyncio.Lock:
    """Return an asyncio.Lock serializing llama-server requests on `port` (--parallel 1)."""
    global _port_locks_loop
    loop = asyncio.get_running_loop()
    if loop is not _port_locks_loop:
        _port_locks.clear()
        _port_locks_loop = loop
    key = int(port or 0)
    lock = _port_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _port_locks[key] = lock
    return lock


def get_shared_local_client() -> httpx.AsyncClient:
    """Return a loop-scoped pooled httpx.AsyncClient for local llama-server calls."""
    global _shared_local_client, _shared_local_client_loop
    loop = asyncio.get_running_loop()
    if (
        _shared_local_client is None
        or getattr(_shared_local_client, "is_closed", False)
        or loop is not _shared_local_client_loop
    ):
        _shared_local_client = httpx.AsyncClient(
            **_LOCAL_HTTP,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
            timeout=httpx.Timeout(connect=10.0, read=120.0, write=10.0, pool=10.0),
        )
        _shared_local_client_loop = loop
    return _shared_local_client


async def close_shared_local_client() -> None:
    """Detach and close the loop-scoped pooled llama-server HTTP client."""
    global _shared_local_client, _shared_local_client_loop
    client = _shared_local_client
    _shared_local_client = None
    _shared_local_client_loop = None
    if client is not None and not getattr(client, "is_closed", False):
        try:
            await client.aclose()
        except (OSError, RuntimeError) as _ce:
            _log.debug("[HTTP] close_shared_local_client skipped: %s", _ce)


def is_context_overflow_body(body: str) -> bool:
    """Return True when an error body looks like a context-window overflow."""
    try:
        from backend.llama_client import _is_context_overflow_body as _impl
        return bool(_impl(body))
    except ImportError:
        if not body:
            return False
        low = body.lower()
        return any(
            m in low
            for m in ("exceed", "context", "too many tokens", "context window", "n_predict")
        )


# Tools whose arguments (the code) stream to the chat and code panel while the
# model writes them, as in the agentic loop.
_LIVE_ARG_TOOLS = frozenset({"write_file", "write_file_append", "edit_file"})


def retry_backoff(attempt: int, status_code: int = 0) -> float:
    """Delegate retry delay calculation to backend.llama_client."""
    try:
        from backend.llama_client import _retry_backoff as _impl
        return float(_impl(attempt, status_code))
    except ImportError:
        if status_code == 503:
            return min(2.5, 0.5 * (attempt + 1))
        return min(1.5, 0.25 * (attempt + 1))


def should_retry_http_status(
    status_code: int,
    body: str,
    attempt: int,
    max_attempts: int = 45,
) -> bool:
    """Apply unified F3 HTTP retry policy (reusing backend.llama_client)."""
    try:
        from backend.llama_client import _should_retry_http_status as _impl
        return bool(_impl(status_code, body, attempt, max_attempts))
    except ImportError:
        if status_code not in (408, 429, 500, 502, 503, 504):
            return False
        if attempt >= max_attempts - 1:
            return False
        if status_code in (500, 502, 504):
            if is_context_overflow_body(body):
                return False
            return attempt < 2
        return True


def build_chat_url(port: int) -> str:
    return f"http://127.0.0.1:{int(port)}/v1/chat/completions"


def build_health_url(port: int) -> str:
    return f"http://127.0.0.1:{int(port)}/health"


def normalize_chat_payload(payload: dict) -> dict:
    """Normalize payload messages once before POST without mutating caller dict."""
    if isinstance(payload, dict) and isinstance(payload.get("messages"), list):
        return {**payload, "messages": normalize_system_messages(payload["messages"])}
    return payload


def disable_thinking_in_payload(
    payload: dict,
    *,
    max_tokens: int | None = None,
) -> dict:
    """Return a copy of payload with thinking disabled via kwargs and fields."""
    out = {
        **payload,
        "thinking": False,
        "thinking_budget": 0,
    }
    from core.model_sampling import set_disabled_reasoning_effort as _set_dt_disabled_re
    _set_dt_disabled_re(out, str(payload.get("model") or ""), empty_keeps_none=True)
    if max_tokens is not None and int(max_tokens) > 0:
        out["max_tokens"] = int(max_tokens)
    ctk = dict(out.get("chat_template_kwargs") or {})
    ctk["enable_thinking"] = False
    ctk.pop("preserve_thinking", None)
    out["chat_template_kwargs"] = ctk
    return out


def strip_payload_extras(payload: dict) -> dict:
    """Return a copy with non-essential sampler/cache extras stripped on 500 fallback."""
    out = dict(payload)
    out.pop("cache_prompt", None)
    out.pop("min_p", None)
    out["thinking"] = False
    out.pop("thinking_budget", None)
    out.pop("reasoning_effort", None)
    ctk = dict(out.get("chat_template_kwargs") or {})
    ctk["enable_thinking"] = False
    ctk.pop("preserve_thinking", None)
    ctk.pop("reasoning_effort", None)
    out["chat_template_kwargs"] = ctk
    return out


def apply_tool_call_grammar(
    payload: dict,
    grammar_compatible_fn: Callable[[dict], bool],
    build_grammar_fn: Callable[[list[str]], str | None],
) -> tuple[dict, str]:
    """Attach GBNF tool-call grammar if compatible. Returns (payload, status_kind)."""
    if not grammar_compatible_fn(payload):
        return payload, "skipped_tools_active"
    tool_names = [
        t.get("function", {}).get("name", "")
        for t in (payload.get("tools") or [])
        if isinstance(t, dict)
    ]
    grammar = build_grammar_fn([n for n in tool_names if n])
    if grammar:
        return {**payload, "grammar": grammar}, "applied"
    return payload, "empty"


def parse_usage(
    usage_raw: dict | None,
    *,
    gen_ms: int | None = None,
    decode_tps: float | None = None,
    e2e_ms: int | None = None,
    prompt_ms: float | None = None,
) -> dict | None:
    """Normalize OpenAI/llama-server usage dictionary when prompt or completion tokens > 0."""
    if not isinstance(usage_raw, dict):
        return None
    _ct = int(usage_raw.get("completion_tokens") or 0)
    _pt = int(usage_raw.get("prompt_tokens") or 0)
    if _ct <= 0 and _pt <= 0:
        return None
    details = usage_raw.get("prompt_tokens_details")
    cached = 0
    for cand in (
        usage_raw.get("cached_tokens"),
        details.get("cached_tokens") if isinstance(details, dict) else None,
        usage_raw.get("cache_n"),
    ):
        if cand:
            try:
                cached = int(cand)
                break
            except (TypeError, ValueError):
                cached = 0
    out: dict[str, Any] = {
        "completion_tokens": _ct,
        "prompt_tokens": _pt,
        "cached_tokens": cached,
    }
    if gen_ms is not None:
        out["gen_ms"] = int(gen_ms)
    if decode_tps:
        out["decode_tps"] = float(decode_tps)
    if e2e_ms is not None and e2e_ms > 0:
        out["e2e_ms"] = int(round(e2e_ms))
    if prompt_ms is not None and prompt_ms > 0:
        out["prompt_ms"] = round(float(prompt_ms), 1)
    return out


def parse_timings(timings_raw: dict | None) -> dict | None:
    """Extract normalized prompt timings from a llama-server chunk or response."""
    if not isinstance(timings_raw, dict) or timings_raw.get("prompt_ms") is None:
        return None
    return {
        "prompt_n": int(timings_raw.get("prompt_n") or 0),
        "prompt_ms": float(timings_raw.get("prompt_ms") or 0.0),
        "prompt_per_second": float(timings_raw.get("prompt_per_second") or 0.0),
    }


class LiveDecodeTracker:
    """Burst-safe sliding-window live decode tracker for SSE token streams.

    Counts actual BPE SSE chunks (1 token per short single-piece delta,
    calibrated round(len / chars_per_token) for multi-word/MTP batched chunks,
    or exact server token deltas when an engine streams cumulative
    ``usage.completion_tokens``) across a true sliding window so speculative
    decoding bursts and short code/JSON tokens are reported accurately without
    boundary-reset drops.
    """

    def __init__(
        self,
        *,
        window_s: float = 2.5,
        emit_interval_s: float = 0.4,
        chars_per_token: float = 4.0,
    ) -> None:
        self.window_s = max(0.5, float(window_s))
        self.emit_interval_s = max(0.1, float(emit_interval_s))
        self.chars_per_token = max(2.0, min(6.0, float(chars_per_token or 4.0)))
        self.win: deque[tuple[float, int]] = deque()
        self.win_tokens: int = 0
        self.total_tokens: int = 0
        self.start_ts: float = 0.0
        self.last_emit_ts: float = 0.0
        self.ema_tps: float = 0.0
        self.activity: str = ""
        self.exact: bool = False

    def _estimate_chunk_tokens(self, delta_text: str) -> int:
        n = len(delta_text)
        if n <= 8:
            return 1
        stripped = delta_text.strip()
        if n <= 14 and stripped and not any(ch.isspace() for ch in stripped):
            return 1
        return max(1, round(n / self.chars_per_token))

    def observe(
        self,
        *,
        now: float,
        delta_text: str,
        activity: str = "",
        server_total_tokens: int | None = None,
    ) -> dict[str, Any] | None:
        if not delta_text and not (server_total_tokens and server_total_tokens > self.total_tokens):
            return None
        if server_total_tokens is not None and server_total_tokens > self.total_tokens:
            tok = int(server_total_tokens) - self.total_tokens
            self.exact = True
        else:
            tok = self._estimate_chunk_tokens(delta_text)
        if self.start_ts <= 0.0:
            self.start_ts = now
        self.win.append((now, tok))
        self.win_tokens += tok
        self.total_tokens += tok
        if activity:
            self.activity = activity
        cutoff = now - self.window_s
        while self.win and self.win[0][0] < cutoff:
            _, _old_tok = self.win.popleft()
            self.win_tokens -= _old_tok
        elapsed = now - self.start_ts
        if self.total_tokens < 4 or elapsed < 0.35:
            return None
        if self.last_emit_ts > 0.0 and (now - self.last_emit_ts) < self.emit_interval_s:
            return None
        span = min(elapsed, self.window_s)
        raw_tps = self.win_tokens / span
        avg_tps = self.total_tokens / elapsed
        self.ema_tps = raw_tps if self.ema_tps <= 0.0 else (self.ema_tps * 0.45 + raw_tps * 0.55)
        self.last_emit_ts = now
        ev: dict[str, Any] = {
            "type": "decode_live",
            "tps": round(self.ema_tps, 1),
            "avg_tps": round(avg_tps, 1),
            "tokens": self.total_tokens,
            "activity": self.activity,
        }
        if self.exact:
            ev["exact"] = True
        return ev


def parse_nonstream_chat_response(
    data: dict,
    *,
    strip_content: bool = True,
) -> tuple[dict, str, list[dict]]:
    """Extract (message, content_text, tool_calls) from a non-stream JSON response."""
    if not isinstance(data, dict):
        return {}, "", []
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0] if isinstance(choices[0], dict) else {}
        msg = first.get("message") or {}
    elif isinstance(data.get("message"), dict):
        msg = data.get("message") or {}
    else:
        msg = {}
    if not isinstance(msg, dict):
        msg = {}
    raw_content = msg.get("content", "") or ""
    content = raw_content.strip() if (strip_content and isinstance(raw_content, str)) else str(raw_content)
    tool_calls = msg.get("tool_calls") or []
    if not isinstance(tool_calls, list):
        tool_calls = []
    return msg, content, tool_calls


async def extract_response_error_text(resp: httpx.Response, limit: int = 300) -> str:
    """Safely read an error response body and clip to `limit` characters."""
    try:
        await resp.aread()
    except (httpx.HTTPError, RuntimeError) as exc:
        _log.debug("Failed to read HTTP error body (status=%s): %s", getattr(resp, "status_code", "?"), exc)
    return (getattr(resp, "text", "") or "")[:limit]


# IMAGE-FAIL (2026-12-09, live): one screenshot the vision encoder had no VRAM
# for (HTTP 400 invalid_image_error) ended a 59-minute coder run.
_IMAGE_ERROR_RE = re.compile(
    r"invalid_image_error|vision encode"
    r"|(?:fail|unable|could not|cannot)[^.\n]{0,40}\bimage"
    r"|\bimage[^.\n]{0,40}(?:fail|invalid|unsupported|not supported)", re.IGNORECASE)

IMAGE_DROPPED_NOTE = (
    "[IMAGE NOT SHOWN: the server could not process this image (often too "
    "little free VRAM). You have NOT seen it - do not describe or judge its "
    "content. Continue with text-based checks and do not load the same image "
    "again right away.]")


def is_image_error(status_code: int, body: str) -> bool:
    """True when the server rejected the request because of an image part."""
    return int(status_code) in (400, 413, 415, 422, 500) and bool(
        _IMAGE_ERROR_RE.search(body or ""))


def drop_failed_images(messages: list, *, newest_only: bool) -> int:
    """Replace image parts by IMAGE_DROPPED_NOTE, in place. Returns the count.

    newest_only touches just the last message that carries images: everything
    before it stays byte-identical, so the KV-cache prefix survives. The dicts
    are shared with the caller's history - a dropped image is not sent again."""
    dropped = 0
    for msg in reversed(messages or []):
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        rest = [p for p in content
                if not (isinstance(p, dict) and p.get("type") == "image_url")]
        if len(rest) == len(content):
            continue
        dropped += len(content) - len(rest)
        texts = [str(p.get("text") or "") for p in rest if isinstance(p, dict)]
        msg["content"] = "\n\n".join([t for t in texts if t] + [IMAGE_DROPPED_NOTE])
        if newest_only:
            break
    return dropped


class StreamError(RuntimeError):
    """The model server failed or stopped in the middle of an answer."""


async def iter_sse_json(resp: httpx.Response) -> AsyncGenerator[dict, None]:
    """Yield parsed JSON chunk dicts from an OpenAI/llama-server SSE response.

    Raises StreamError for an error chunk and for a stream that just stops:
    half an answer must not look like a finished one."""
    finished = False
    async for line in resp.aiter_lines():
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if raw == "[DONE]":
            finished = True
            break
        if not raw:
            continue
        try:
            chunk = json.loads(raw)
        except (json.JSONDecodeError, ValueError) as exc:
            _log.debug("Skipping malformed SSE JSON chunk: %s", exc)
            continue
        if not isinstance(chunk, dict):
            continue
        if chunk.get("error"):
            err = chunk["error"]
            code = err.get("code") if isinstance(err, dict) else None
            raise StreamError(f"HTTP {code or 500} from llama-server: {raw[:400]}")
        finished = finished or any(
            isinstance(c, dict) and c.get("finish_reason") for c in chunk.get("choices") or [])
        yield chunk
    if not finished:
        raise StreamError("connection to the model server closed before the answer was complete")


async def probe_and_evict_slot(
    model: str,
    *,
    client: httpx.AsyncClient | None = None,
    port: int | None = None,
    check_health: bool = False,
    evict_first: bool = True,
) -> bool:
    """Optionally probe /health on `port` and evict `model` if dead or requested.

    Returns True when /health responded HTTP 200.
    """
    server_alive = False
    if check_health and client is not None and port:
        try:
            hr = await client.get(
                build_health_url(port),
                timeout=httpx.Timeout(connect=2.0, read=2.0, write=1.0, pool=1.0),
            )
            server_alive = hr.status_code == 200
        except (httpx.HTTPError, OSError) as exc:
            _log.debug("Health check failed on port %s: %s", port, exc)

    if evict_first and (not check_health or not server_alive):
        try:
            from backend.llama_server_manager import manager as _lsm
            await _lsm.evict(model)
        except (ImportError, RuntimeError, OSError, httpx.HTTPError) as exc:
            _log.debug("Slot evict failed for %s: %s", model, exc)
    return server_alive


@dataclass
class ChatJsonResponse:
    """Normalized non-stream /v1/chat/completions response with telemetry."""

    message: dict
    content_text: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    usage: dict | None = None
    timings: dict | None = None
    status_code: int = 200
    attempts: int = 1
    raw: dict = field(default_factory=dict)
    finish_reason: str = ""


def _error_response_message(status_code: int, body: str) -> str:
    clipped = (body or "")[:200]
    return f"HTTP {status_code}: {clipped}" if clipped else f"HTTP {status_code}"


async def post_chat_json(
    port: int,
    payload: dict,
    *,
    timeout: httpx.Timeout | None = None,
    max_attempts: int = 1,
    retry_statuses: tuple[int, ...] = (408, 429, 500, 502, 503, 504),
    retry_sleep_s: float | None = None,
    connect_sleep_s: float = 3.0,
    use_f3_policy: bool = True,
    client: httpx.AsyncClient | None = None,
    normalize_system: bool = False,
    raise_on_status: bool = True,
    log_label: str = "chat_json",
) -> ChatJsonResponse:
    """Send a non-stream /v1/chat/completions JSON POST with unified retry & error handling."""
    eff_timeout = timeout or httpx.Timeout(connect=5.0, read=120.0, write=10.0, pool=10.0)
    eff_attempts = max(1, int(max_attempts or 1))
    send_payload = normalize_chat_payload(payload) if normalize_system else payload
    url = build_chat_url(port)

    async def _execute(http_client: httpx.AsyncClient) -> ChatJsonResponse:
        last_status = 0
        last_body = ""
        for attempt in range(eff_attempts):
            t0 = time.monotonic()
            try:
                async with get_port_lock(port):
                    resp = await http_client.post(url, json=send_payload, timeout=eff_timeout)
                last_status = resp.status_code
                last_body = resp.text[:2000] if resp.status_code >= 400 else ""
                if resp.status_code in retry_statuses and attempt < eff_attempts - 1:
                    should_retry = (
                        should_retry_http_status(resp.status_code, last_body, attempt, eff_attempts)
                        if use_f3_policy
                        else True
                    )
                    if should_retry:
                        delay = (
                            float(retry_sleep_s)
                            if retry_sleep_s is not None
                            else retry_backoff(attempt, resp.status_code)
                        )
                        _log.debug(
                            "[%s] retryable HTTP %d (attempt %d/%d) — sleeping %.2fs",
                            log_label, resp.status_code, attempt + 1, eff_attempts, delay,
                        )
                        await asyncio.sleep(delay)
                        continue
                if resp.status_code >= 400:
                    if raise_on_status:
                        resp.raise_for_status()
                    raise RuntimeError(
                        f"{log_label} {_error_response_message(resp.status_code, last_body)}"
                    )
                data = resp.json()
                msg, content_text, tool_calls = parse_nonstream_chat_response(data)
                finish_reason = ""
                if isinstance(data, dict):
                    _choices = data.get("choices")
                    if isinstance(_choices, list) and _choices and isinstance(_choices[0], dict):
                        finish_reason = str(_choices[0].get("finish_reason") or "")
                _e2e_ms = int((time.monotonic() - t0) * 1000)
                _raw_tim = data.get("timings") if isinstance(data, dict) else None
                _raw_usage = data.get("usage") if isinstance(data, dict) else None
                _pred_ms = 0.0
                _pred_tps = 0.0
                _prompt_ms = 0.0
                if isinstance(_raw_tim, dict):
                    try:
                        _pred_ms = float(_raw_tim.get("predicted_ms") or 0.0)
                    except (TypeError, ValueError):
                        _pred_ms = 0.0
                    try:
                        _pred_tps = float(_raw_tim.get("predicted_per_second") or 0.0)
                    except (TypeError, ValueError):
                        _pred_tps = 0.0
                    try:
                        _prompt_ms = float(_raw_tim.get("prompt_ms") or 0.0)
                    except (TypeError, ValueError):
                        _prompt_ms = 0.0
                _raw_ct = int(_raw_usage.get("completion_tokens") or 0) if isinstance(_raw_usage, dict) else 0
                if _pred_ms > 0:
                    _dec_ms = _pred_ms
                elif _pred_tps > 0 and _raw_ct > 0:
                    _dec_ms = (_raw_ct / _pred_tps) * 1000.0
                elif _prompt_ms > 0 and _e2e_ms > _prompt_ms:
                    _dec_ms = max(1.0, _e2e_ms - _prompt_ms)
                else:
                    _dec_ms = float(_e2e_ms)
                if _pred_tps <= 0 and _raw_ct > 0 and _dec_ms > 0:
                    _pred_tps = _raw_ct / (_dec_ms / 1000.0)
                usage = parse_usage(
                    _raw_usage,
                    gen_ms=int(round(_dec_ms)),
                    decode_tps=(round(_pred_tps, 2) if _pred_tps > 0 else None),
                    e2e_ms=_e2e_ms,
                    prompt_ms=(_prompt_ms if _prompt_ms > 0 else None),
                )
                timings = parse_timings(_raw_tim)
                return ChatJsonResponse(
                    message=msg,
                    content_text=content_text,
                    tool_calls=tool_calls,
                    usage=usage,
                    timings=timings,
                    status_code=resp.status_code,
                    attempts=attempt + 1,
                    raw=data if isinstance(data, dict) else {},
                    finish_reason=finish_reason,
                )
            except httpx.ConnectError as exc:
                _log.debug("[%s] ConnectError on port %s (attempt %d/%d): %s",
                           log_label, port, attempt + 1, eff_attempts, exc)
                if attempt < eff_attempts - 1:
                    await asyncio.sleep(float(connect_sleep_s))
                    continue
                raise
            except (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError) as exc:
                _log.debug("[%s] transient stream/read error on port %s (attempt %d/%d): %s",
                           log_label, port, attempt + 1, eff_attempts, exc)
                if attempt < eff_attempts - 1:
                    await asyncio.sleep(retry_backoff(attempt))
                    continue
                raise
        raise RuntimeError(
            f"{log_label} POST failed after {eff_attempts} attempts"
            + (f" ({_error_response_message(last_status, last_body)})" if last_status else "")
        )

    if client is not None:
        return await _execute(client)
    if httpx.AsyncClient is not _ORIG_ASYNC_CLIENT:
        async with httpx.AsyncClient(timeout=eff_timeout) as owned_client:
            return await _execute(owned_client)
    return await _execute(get_shared_local_client())


@dataclass
class _SlotStreamError:
    """HTTP >= 400 details captured before releasing port lock and closing stream."""

    status_code: int
    body_bytes: bytes
    response: httpx.Response


async def until_stopped(stream: AsyncGenerator, stopped: Callable[[], object]) -> AsyncGenerator[Any, None]:
    """The items of `stream`. Ends and closes it once `stopped()` is true, also while
    the engine still reads the prompt and sends nothing."""
    step: asyncio.Future | None = None
    try:
        while True:
            step = asyncio.ensure_future(stream.__anext__())
            while not step.done():
                await asyncio.wait({step}, timeout=0.25)
                if not step.done() and stopped():
                    return
            try:
                item = step.result()
            except StopAsyncIteration:
                return
            yield item
    finally:
        if step is not None and not step.done():
            step.cancel()
            await asyncio.wait({step})
        await stream.aclose()


async def _stream_slot_once(
    port: int,
    http_client: httpx.AsyncClient,
    url: str,
    payload: dict,
    timeout: httpx.Timeout,
    *,
    stream_sse: bool = True,
    port_lock_fn: Callable[[int], asyncio.Lock] | None = None,
) -> AsyncGenerator[Any, None]:
    """Execute one POST attempt holding `get_port_lock(port)` only around the active stream.

    Must be consumed inside `contextlib.aclosing(...)` so early breaks, errors, or
    cancellation close the HTTP stream and release the port lock immediately.
    """
    lock_fn = port_lock_fn or get_port_lock
    async with lock_fn(port), http_client.stream(
        "POST", url, json=payload, timeout=timeout,
    ) as resp:
        if resp.status_code >= 400:
            body_bytes = await resp.aread()
            yield _SlotStreamError(
                status_code=resp.status_code,
                body_bytes=body_bytes,
                response=resp,
            )
            return
        if not stream_sse:
            await resp.aread()
            yield resp.json()
            return
        async with contextlib.aclosing(iter_sse_json(resp)) as sse_chunks:
            async for chunk in sse_chunks:
                yield chunk


async def stream_chat_chunks(
    port: int,
    payload: dict,
    *,
    timeout: httpx.Timeout | None = None,
    max_attempts: int = 3,
    connect_sleep_s: float = 2.0,
    client: httpx.AsyncClient | None = None,
    normalize_system: bool = False,
    log_label: str = "chat_stream",
) -> AsyncGenerator[dict, None]:
    """Stream SSE JSON chunks from /v1/chat/completions with F3 retry prior to first chunk."""
    eff_timeout = timeout or httpx.Timeout(connect=10.0, read=120.0, write=10.0, pool=5.0)
    eff_attempts = max(1, int(max_attempts or 1))
    send_payload = normalize_chat_payload(payload) if normalize_system else payload
    url = build_chat_url(port)

    async def _open_and_yield(http_client: httpx.AsyncClient) -> AsyncGenerator[dict, None]:
        for attempt in range(eff_attempts):
            partial = False
            retry_delay: float | None = None
            try:
                async with contextlib.aclosing(
                    _stream_slot_once(port, http_client, url, send_payload, eff_timeout)
                ) as slot_stream:
                    async for item in slot_stream:
                        if isinstance(item, _SlotStreamError):
                            err_body = (item.response.text or "")[:2000]
                            if should_retry_http_status(item.status_code, err_body, attempt, eff_attempts):
                                retry_delay = retry_backoff(attempt, item.status_code)
                                _log.debug(
                                    "[%s] retryable stream HTTP %d (attempt %d/%d) — sleeping %.2fs",
                                    log_label, item.status_code, attempt + 1, eff_attempts, retry_delay,
                                )
                                break
                            raise RuntimeError(
                                f"{log_label} HTTP {item.status_code}: {err_body[:200]}"
                            )
                        partial = True
                        yield item
                    else:
                        return
            except httpx.ConnectError as exc:
                if partial or attempt >= eff_attempts - 1:
                    raise
                _log.debug("[%s] ConnectError before stream on port %s (attempt %d/%d): %s",
                           log_label, port, attempt + 1, eff_attempts, exc)
                retry_delay = float(connect_sleep_s)
            except (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError) as exc:
                if partial or attempt >= eff_attempts - 1:
                    raise
                _log.debug("[%s] read interruption before stream on port %s (attempt %d/%d): %s",
                           log_label, port, attempt + 1, eff_attempts, exc)
                retry_delay = retry_backoff(attempt)
            if retry_delay is not None:
                await asyncio.sleep(retry_delay)

    if client is not None:
        async with contextlib.aclosing(_open_and_yield(client)) as chunks:
            async for chunk in chunks:
                yield chunk
        return
    if httpx.AsyncClient is not _ORIG_ASYNC_CLIENT:
        async with httpx.AsyncClient(timeout=eff_timeout) as owned_client:
            async with contextlib.aclosing(_open_and_yield(owned_client)) as chunks:
                async for chunk in chunks:
                    yield chunk
        return
    async with contextlib.aclosing(_open_and_yield(get_shared_local_client())) as chunks:
        async for chunk in chunks:
            yield chunk


def resolve_call_timings(
    usage: dict | None,
    timings: dict | None,
    e2e_ms: float,
    *,
    fallback_gen_ms: float = 0.0,
) -> tuple[float, float, float, float]:
    """Resolve (gen_ms, e2e_ms, prompt_ms, decode_tps) for one LLM call.

    Prefers server-reported ``timings.predicted_ms`` / ``predicted_per_second``
    over wall-clock measurements so prompt prefill never pollutes pure decode.
    """
    _tim = timings if isinstance(timings, dict) else {}
    _u = usage if isinstance(usage, dict) else {}
    try:
        _ct = int(_u.get("completion_tokens") or 0)
    except (TypeError, ValueError):
        _ct = 0
    try:
        _pred_ms = float(_tim.get("predicted_ms") or 0.0)
    except (TypeError, ValueError):
        _pred_ms = 0.0
    try:
        _pred_tps = float(_tim.get("predicted_per_second") or 0.0)
    except (TypeError, ValueError):
        _pred_tps = 0.0
    try:
        _prompt_ms = float(_tim.get("prompt_ms") or 0.0)
    except (TypeError, ValueError):
        _prompt_ms = 0.0
    _raw_e2e = max(0.0, float(e2e_ms or 0.0))
    _fb_gen = max(0.0, float(fallback_gen_ms or 0.0))
    if _pred_ms > 0.0:
        _gen_ms = _pred_ms
    elif _pred_tps > 0.0 and _ct > 0:
        _gen_ms = (_ct / _pred_tps) * 1000.0
    elif _fb_gen > 0.0:
        _gen_ms = _fb_gen
    elif _prompt_ms > 0.0 and _raw_e2e > _prompt_ms:
        _gen_ms = max(1.0, _raw_e2e - _prompt_ms)
    else:
        _gen_ms = _raw_e2e
    _eff_e2e = max(_raw_e2e, _gen_ms)
    if _pred_tps > 0.0:
        _dtps = _pred_tps
    elif _ct > 0 and _gen_ms > 0.0:
        _dtps = _ct / (_gen_ms / 1000.0)
    else:
        _dtps = 0.0
    return _gen_ms, _eff_e2e, _prompt_ms, _dtps


def _record_tool_loop_usage(
    loop_obj: Any,
    usage: dict | None,
    timings: dict | None = None,
    gen_ms: float = 0.0,
    e2e_ms: float = 0.0,
    prompt_ms: float = 0.0,
) -> None:
    """Accumulate server prompt/completion/cached token counters onto ToolLoop + state."""
    add_fn = getattr(loop_obj, "_add_usage", None)
    if callable(add_fn):
        if getattr(loop_obj, "_add_usage_supports_e2e", False):
            add_fn(usage, timings=timings, gen_ms=gen_ms, e2e_ms=e2e_ms, prompt_ms=prompt_ms)
        else:
            add_fn(usage, timings=timings, gen_ms=gen_ms)


async def _handle_tool_loop_http_error(
    loop_obj: Any,
    resp: httpx.Response,
    payload: dict,
    attempt: int,
    *,
    retry_allowed_fn: Callable[[Any, str, int], bool],
    inject_feedback_fn: Callable[..., None],
    build_grammar_fn: Callable[[list[str]], str | None],
    grammar_compatible_fn: Callable[[dict], bool],
    use_gbnf_grammar: bool,
    fdbk_injected: list[bool],
    events_out: list[dict],
) -> tuple[str, dict]:
    """Handle HTTP >= 400 in ToolLoop. Returns (action, updated_payload).

    action is one of: 'retry', 'raise'.
    """
    cfg = loop_obj.cfg
    err_body = await extract_response_error_text(resp, limit=300)

    if attempt < cfg.max_post_attempts - 1 and is_image_error(resp.status_code, err_body):
        dropped = drop_failed_images(payload.get("messages") or [], newest_only=attempt == 0)
        if dropped:
            _log.warning("[IMAGE-FAIL] HTTP %s: %s - retrying without %d image(s)",
                         resp.status_code, err_body[:200], dropped)
            events_out.append({"type": "status", "content":
                f"⚠ The server could not process {dropped} image(s) — continuing without them."})
            return "retry", payload

    if resp.status_code in (500, 502, 503, 504):
        low = err_body.lower()
        if resp.status_code == 500 and cfg.retry_on_grammar_crash and "CallExpression" in err_body and attempt < cfg.max_post_attempts - 1:
            if not fdbk_injected[0]:
                inject_feedback_fn(
                    payload["messages"],
                    error_type="parse_error",
                    bad_content="",
                    model=getattr(cfg, "model", ""),
                )
                fdbk_injected[0] = True
            if cfg.thinking:
                cfg.thinking = False
                cfg.thinking_budget = 0
                setattr(cfg, "_thinking_disabled_by_error", True)
                payload = dict(payload)
                payload.pop("thinking", None)
                payload.pop("thinking_budget", None)
                from core.model_sampling import set_disabled_reasoning_effort as _set_err_re
                _err_mdl = str(getattr(cfg, "model", "") or payload.get("model") or "")
                _set_err_re(payload, _err_mdl, empty_keeps_none=False)
                _ctk = dict(payload.get("chat_template_kwargs") or {})
                _ctk["enable_thinking"] = False
                _ctk.pop("preserve_thinking", None)
                payload["chat_template_kwargs"] = _ctk
                if use_gbnf_grammar:
                    payload, _ = apply_tool_call_grammar(payload, grammar_compatible_fn, build_grammar_fn)
                events_out.append({"type": "status", "content": "⚠ Grammar-Crash (CallExpression) — retry without thinking…"})
                return "retry", payload
            payload = dict(payload)
            payload.pop("cache_prompt", None)
            payload.pop("min_p", None)
            payload.pop("chat_template_kwargs", None)
            events_out.append({"type": "status", "content": "⚠ Grammar-Crash — stripping extras and retry…"})
            return "retry", payload

        if resp.status_code == 500 and cfg.retry_on_parse_error and "parse" in low and attempt < cfg.max_post_attempts - 1:
            if not fdbk_injected[0]:
                inject_feedback_fn(
                    payload["messages"],
                    error_type="parse_error",
                    bad_content="",
                    model=getattr(cfg, "model", ""),
                )
                fdbk_injected[0] = True
            events_out.append({"type": "status", "content": "⚠ JSON parse error — retry…"})
            return "retry", payload

        if retry_allowed_fn(cfg, "5xx", attempt) and should_retry_http_status(
            resp.status_code, resp.text[:2000], attempt, cfg.max_post_attempts
        ):
            await asyncio.sleep(1.5 + min(1.0, attempt * 0.1))
            events_out.append({"type": "status", "content": f"⏳ Server {resp.status_code}, retry {attempt + 1}/{cfg.max_post_attempts}…"})
            return "retry", payload
        raise RuntimeError(f"Tool-POST HTTP {resp.status_code}: {err_body}")

    if resp.status_code == 404 and retry_allowed_fn(cfg, "404", attempt):
        await asyncio.sleep(2.0)
        events_out.append({"type": "status", "content": f"⚠ HTTP 404, retry {attempt + 1}…"})
        return "retry", payload

    if resp.status_code == 400 and attempt < cfg.max_post_attempts - 1:
        low = err_body.lower()
        if cfg.retry_on_context_overflow and any(k in low for k in ("exceed", "context", "token", "prompt")):
            on_compress: Any = getattr(loop_obj, "_on_compress", None)
            if callable(on_compress):
                cur_msgs = list(payload.get("messages") or [])
                prev_chars = sum(len(str(m.get("content") or "")) for m in cur_msgs)
                _compressed_aw: Any = on_compress(cur_msgs, -1)
                new_msgs = await _compressed_aw
                new_chars = (
                    sum(len(str(m.get("content") or "")) for m in new_msgs)
                    if isinstance(new_msgs, list) and new_msgs
                    else prev_chars
                )
                if (
                    isinstance(new_msgs, list)
                    and new_msgs
                    and (len(new_msgs) < len(cur_msgs) or new_chars < prev_chars)
                ):
                    cleaned = dict(payload)
                    cleaned["messages"] = new_msgs
                    if hasattr(loop_obj, "__dict__"):
                        loop_obj._last_compressed_messages = new_msgs
                    events_out.append({"type": "status", "content": "⚠ Context overflow — compressed and retrying…"})
                    events_out.append({"type": "ctx_overflow", "content": "compress"})
                    return "retry", cleaned
            raise RuntimeError(f"Tool-POST HTTP 400 (context overflow): {err_body}")
        if payload.get("grammar") and "grammar" in low:
            cleaned = dict(payload)
            cleaned.pop("grammar", None)
            events_out.append({"type": "status", "content": "⚠ Grammar+tools rejected by server — stripped grammar, retrying…"})
            return "retry", cleaned

    raise RuntimeError(f"Tool-POST HTTP {resp.status_code}: {err_body}")


async def iter_tool_loop_post(
    loop_obj: Any,
    payload: dict,
    *,
    stream: bool,
    retry_allowed_fn: Callable[[Any, str, int], bool],
    grammar_compatible_fn: Callable[[dict], bool],
    build_grammar_fn: Callable[[list[str]], str | None],
    inject_feedback_fn: Callable[..., None],
    parse_sse_delta_fn: Callable[..., tuple[str, str]],
    use_gbnf_grammar: bool = True,
) -> AsyncGenerator[dict | tuple[dict, str, list[dict]], None]:
    """Execute ToolLoop stream or non-stream POST with unified retry & SSE parsing.

    Yields UI events ('status', 'ctx_overflow', 'token') and concludes with the
    3-tuple (msg, content_text, tool_calls).
    """
    cfg = loop_obj.cfg
    send_payload = normalize_chat_payload(payload)
    port = int(loop_obj._port)
    timeout = httpx.Timeout(connect=10.0, read=cfg.read_timeout_s, write=10.0, pool=5.0)
    fdbk_injected = [False]
    url = build_chat_url(port)
    _ab_chk = getattr(loop_obj, "_abort_check", None)
    _stopped = _ab_chk if callable(_ab_chk) else (lambda: False)

    for attempt in range(max(1, int(cfg.max_post_attempts or 1))):
        partial_stream = False
        err_info: _SlotStreamError | None = None
        nonstream_data: dict | None = None
        _ns_t0 = time.monotonic()
        content_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls_acc: dict[int, dict] = {}
        finish_reason = ""
        _st_t0 = time.monotonic()
        _st_first: float | None = None
        _last_timings: dict | None = None
        _last_usage: dict | None = None
        _decode_tracker = LiveDecodeTracker()
        try:
            async with contextlib.aclosing(until_stopped(
                _stream_slot_once(
                    port,
                    loop_obj._client,
                    url,
                    send_payload,
                    timeout,
                    stream_sse=stream,
                ), _stopped)
            ) as slot_stream:
                async for item in slot_stream:
                    if _stopped():
                        break
                    if isinstance(item, _SlotStreamError):
                        err_info = item
                        break
                    if not stream:
                        nonstream_data = item if isinstance(item, dict) else {}
                        break
                    chunk = item
                    _cu = chunk.get("usage")
                    _ctim = chunk.get("timings")
                    if isinstance(_ctim, dict):
                        _last_timings = _ctim
                    if isinstance(_cu, dict) and (_cu.get("completion_tokens") or _cu.get("prompt_tokens")):
                        _last_usage = _cu
                    choices = chunk.get("choices") or [{}]
                    first_choice = choices[0] if isinstance(choices[0], dict) else {}
                    if first_choice.get("finish_reason"):
                        finish_reason = str(first_choice.get("finish_reason") or "")
                    delta = first_choice.get("delta", {})
                    if not isinstance(delta, dict):
                        continue
                    ct, _ = parse_sse_delta_fn(delta, tool_calls_acc=tool_calls_acc)
                    th = str(delta.get("reasoning_content") or delta.get("thinking") or delta.get("reasoning") or "")
                    _tc_live_parts: list[str] = []
                    _tc_act_name = ""
                    for _tcd in (delta.get("tool_calls") or ()):
                        if not isinstance(_tcd, dict):
                            continue
                        _tc_idx = _tcd.get("index", 0)
                        _acc_fn = str(((tool_calls_acc.get(_tc_idx) or {}).get("function") or {}).get("name") or "")
                        if _acc_fn:
                            _tc_act_name = _acc_fn
                        _tcf = _tcd.get("function") or {}
                        _tc_args = str(_tcf.get("arguments") or "")
                        _tc_fn_d = str(_tcf.get("name") or "")
                        if _tc_args:
                            _tc_live_parts.append(_tc_args)
                        elif _tc_fn_d:
                            _tc_live_parts.append(_tc_fn_d)
                        if _tc_args and _acc_fn in _LIVE_ARG_TOOLS:
                            yield {"type": "tool_gen", "name": _acc_fn, "index": _tc_idx,
                                   "call_id": str((tool_calls_acc.get(_tc_idx) or {}).get("id") or ""),
                                   "content": _tc_args}
                    _tc_live_txt = "".join(_tc_live_parts)
                    if _st_first is None and (ct or _tc_live_txt or th):
                        _st_first = time.monotonic()
                    if th:
                        thinking_parts.append(th)
                        yield {"type": "thinking_token", "content": th}
                        partial_stream = True
                    if ct:
                        content_parts.append(ct)
                        yield {"type": "token", "content": ct}
                        partial_stream = True
                    _dl_txt = ""
                    _dl_act = ""
                    if _tc_live_txt:
                        _dl_txt = _tc_live_txt
                        _dl_act = _tc_act_name or "tool"
                    elif th:
                        _dl_txt = th
                        _dl_act = "thinking"
                    elif ct:
                        _dl_txt = ct
                        _dl_act = "writing"
                    _srv_ct = int(_cu.get("completion_tokens") or 0) if isinstance(_cu, dict) else 0
                    if _dl_txt or _srv_ct > 0:
                        _dl_ev = _decode_tracker.observe(
                            now=time.monotonic(),
                            delta_text=_dl_txt,
                            activity=_dl_act,
                            server_total_tokens=(_srv_ct if _srv_ct > 0 else None),
                        )
                        if _dl_ev is not None:
                            yield _dl_ev

            if _stopped():
                if hasattr(loop_obj, "__dict__"):
                    loop_obj._last_finish_reason = "abort"
                _shown = "".join(content_parts)
                yield ({"role": "assistant", "content": _shown or None, "tool_calls": []}, _shown, [])
                return

            if err_info is not None:
                err_events: list[dict] = []
                action, send_payload = await _handle_tool_loop_http_error(
                    loop_obj,
                    err_info.response,
                    send_payload,
                    attempt,
                    retry_allowed_fn=retry_allowed_fn,
                    inject_feedback_fn=inject_feedback_fn,
                    build_grammar_fn=build_grammar_fn,
                    grammar_compatible_fn=grammar_compatible_fn,
                    use_gbnf_grammar=use_gbnf_grammar,
                    fdbk_injected=fdbk_injected,
                    events_out=err_events,
                )
                for ev in err_events:
                    yield ev
                if action == "retry":
                    continue

            if not stream:
                data = nonstream_data if nonstream_data is not None else {}
                _ns_e2e_ms = max(0.0, (time.monotonic() - _ns_t0) * 1000.0)
                _ns_u = data.get("usage") if isinstance(data, dict) else None
                _ns_tim = data.get("timings") if isinstance(data, dict) else None
                _ns_dec_ms, _ns_eff_e2e, _ns_pms, _ = resolve_call_timings(
                    _ns_u, _ns_tim, _ns_e2e_ms, fallback_gen_ms=0.0,
                )
                _record_tool_loop_usage(
                    loop_obj,
                    _ns_u,
                    timings=_ns_tim,
                    gen_ms=_ns_dec_ms,
                    e2e_ms=_ns_eff_e2e,
                    prompt_ms=_ns_pms,
                )
                msg, content_text, tcs = parse_nonstream_chat_response(data, strip_content=False)
                ns_finish_reason = ""
                if isinstance(data, dict):
                    _ns_choices = data.get("choices")
                    if isinstance(_ns_choices, list) and _ns_choices and isinstance(_ns_choices[0], dict):
                        ns_finish_reason = str(_ns_choices[0].get("finish_reason") or "")
                if hasattr(loop_obj, "__dict__"):
                    loop_obj._last_finish_reason = ns_finish_reason
                yield (msg, content_text, tcs)
                return

            if _last_usage is not None:
                _st_now = time.monotonic()
                _st_e2e_ms = max(0.0, (_st_now - _st_t0) * 1000.0)
                _st_fb_gen = max(0.0, (_st_now - _st_first) * 1000.0) if _st_first is not None else 0.0
                _st_dec_ms, _st_eff_e2e, _st_pms, _ = resolve_call_timings(
                    _last_usage, _last_timings, _st_e2e_ms, fallback_gen_ms=_st_fb_gen,
                )
                _record_tool_loop_usage(
                    loop_obj,
                    _last_usage,
                    timings=_last_timings,
                    gen_ms=_st_dec_ms,
                    e2e_ms=_st_eff_e2e,
                    prompt_ms=_st_pms,
                )

            tcs_sorted = [tool_calls_acc[k] for k in sorted(tool_calls_acc.keys())]
            content = "".join(content_parts).strip()
            if content and "<think" in content:
                content = _RE_THINK_CLEANUP.sub("", content).strip()
            msg = {
                "role": "assistant",
                "content": content or None,
                "tool_calls": tcs_sorted,
            }
            _ctk = send_payload.get("chat_template_kwargs")
            if isinstance(_ctk, dict) and _ctk.get("preserve_thinking") and thinking_parts:
                msg["reasoning_content"] = "".join(thinking_parts)
            if hasattr(loop_obj, "__dict__"):
                loop_obj._last_finish_reason = finish_reason
            yield (msg, content or "", tcs_sorted)
            return

        except httpx.ConnectError:
            if retry_allowed_fn(cfg, "connect", attempt):
                await asyncio.sleep(5.0)
                yield {"type": "status", "content": f"⟳ Connection error, retry {attempt + 2}…"}
                continue
            raise
        except (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError):
            if partial_stream:
                raise
            if retry_allowed_fn(cfg, "read", attempt):
                await asyncio.sleep(3.0)
                yield {"type": "status", "content": f"⚠ Read timeout, retry {attempt + 1}…"}
                continue
            raise

    raise RuntimeError(f"Tool-POST: all {cfg.max_post_attempts} attempts failed")


PostJsonFn = Callable[[int, dict], Awaitable[ChatJsonResponse]]
