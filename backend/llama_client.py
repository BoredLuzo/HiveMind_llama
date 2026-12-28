


from __future__ import annotations

import asyncio
import contextlib
import httpx
from utils.httpx_utils import LOCAL_HTTP as _LOCAL_HTTP
import logging
import time
import uuid
from typing import AsyncIterator

from .llama_server_manager import manager
from .llama_config import CONTEXT_SIZE_DEFAULT


def _port_lock(port: int):
    from core.llm_transport import get_port_lock
    return get_port_lock(port)


def find_active_audio_slot():
    """Return ``(port, model_name, slot)`` for the best running audio slot, or ``None``.

    Generic helper used by TTS/STT ``omni_slot`` backends and direct chat audio
    routing without hardcoding any model family.
    """
    fn = getattr(manager, "find_audio_slot", None)
    if not callable(fn):
        return None
    slot = fn()
    if slot is None:
        return None
    port = getattr(slot, "port", None)
    if not isinstance(port, int) or port <= 0:
        return None
    return port, str(getattr(slot, "model", "") or ""), slot


class LlamaError(Exception):
    pass

_TRANSIENT_HTTP_STATUSES = {408, 429, 500, 502, 503, 504}
_TRANSIENT_HTTP_EXCEPTIONS = (
    httpx.ConnectError,
    httpx.ReadError,
    httpx.RemoteProtocolError,
    httpx.TimeoutException,
    httpx.WriteError,
    httpx.PoolTimeout,
)


def _retry_backoff(attempt: int, status_code: int = 0) -> float:
    if status_code == 503:
        return min(2.5, 0.5 * (attempt + 1))
    return min(1.5, 0.25 * (attempt + 1))


# RETRY-POLICY (F3, deep audit 2026-11-07): a deterministic 500 (context
# overflow, chat-template/grammar error) used to be retried 45x with the
# FULL prompt - hours of repeated 35B prefill while the run looked alive.
# 408/429/503 keep the long retry (timeouts, rate limits, model load and
# eviction are genuinely transient); generic 500/502/504 get a short cap
# and an overflow-shaped body never retries at all.
_OVERFLOW_MARKERS = ("exceed", "context", "too many tokens",
                     "context window", "n_predict")
_HTTP_SERVER_ERRORS = {500, 502, 504}


def _is_context_overflow_body(body: str) -> bool:
    """Heuristic: does the error body look like a context-overflow rejection?"""
    if not body:
        return False
    low = body.lower()
    return any(marker in low for marker in _OVERFLOW_MARKERS)


def _should_retry_http_status(status_code: int, body: str, attempt: int,
                              max_attempts: int = 45) -> bool:
    """True only when another attempt can plausibly succeed."""
    if status_code not in _TRANSIENT_HTTP_STATUSES:
        return False
    if attempt >= max_attempts - 1:
        return False
    if status_code in _HTTP_SERVER_ERRORS:
        if _is_context_overflow_body(body):
            return False
        # plain 5xx: 3 total attempts (attempt 0/1 may fire again,
        # attempt 2 is the last one) - enough for a real blip, harmless
        # for a deterministic error.
        return attempt < 2
    # 408/429/503: unchanged long retry
    return True


async def tokenize_count(port: int, text: str, timeout_s: float = 5.0) -> int | None:
    """Real token count for `text` from the running llama-server (/tokenize).

    Returns None on any problem (no slot, old build without the endpoint,
    timeout, malformed answer) - callers must fall back to their estimate.
    One short local call, no retry: this is instrumentation, not a
    correctness path."""
    if not port or not text:
        return None
    try:
        async with httpx.AsyncClient(
            **_LOCAL_HTTP,
            timeout=httpx.Timeout(connect=2.0, read=timeout_s, write=2.0, pool=2.0)
        ) as c:
            r = await c.post(f"http://127.0.0.1:{int(port)}/tokenize",
                             json={"content": text})
            if r.status_code != 200:
                return None
            data = r.json() or {}
            toks = data.get("tokens")
            if isinstance(toks, list) and toks:
                return len(toks)
    except (httpx.HTTPError, ValueError, TypeError, KeyError, OSError) as _e:
        logging.getLogger("hivemind.llama_client").debug(
            "tokenize probe on port %s failed: %s", port, _e)
    return None


class LlamaClient:


    def __init__(self):
        # Localhost calls: saves the TCP handshake (~0.5-2ms) per agent call.
        # limits: max 4 concurrent connections (MAX_SLOTS=2, 1 chat+health each is enough).
        self._client = httpx.AsyncClient(
            **_LOCAL_HTTP,
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
            timeout=httpx.Timeout(connect=10.0, read=300.0, write=10.0, pool=5.0),
        )
        self._log = logging.getLogger("hivemind.llama_client")

    @staticmethod
    def _req_id(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:8]}"

    @staticmethod
    def _has_images(messages: list) -> bool:
        # RAW `images` key OR OpenAI-style image_url parts. Direct steers and
        # compressed histories carry image_url parts; checking only the raw
        # key let a projector-less slot receive them (POST 500).
        for _m in messages:
            if not isinstance(_m, dict):
                continue
            if _m.get("images"):
                return True
            _content = _m.get("content")
            if isinstance(_content, list) and any(
                    isinstance(_p, dict) and _p.get("type") == "image_url"
                    for _p in _content):
                return True
        return False

    @staticmethod
    def _has_audio(messages: list) -> bool:
        for _m in messages:
            if not isinstance(_m, dict):
                continue
            if _m.get("audio"):
                return True
            _content = _m.get("content")
            if isinstance(_content, list) and any(
                isinstance(_p, dict) and _p.get("type") in ("input_audio", "audio", "audio_url")
                for _p in _content
            ):
                return True
        return False

    @staticmethod
    def _strip_audio_parts(messages: list) -> list:
        cleaned = [dict(_m) if isinstance(_m, dict) else _m for _m in messages]
        for _m in cleaned:
            if isinstance(_m, dict):
                _m.pop("audio", None)
                if isinstance(_m.get("content"), list):
                    _m["content"] = [
                        _p for _p in _m["content"]
                        if not (
                            isinstance(_p, dict)
                            and _p.get("type") in ("input_audio", "audio", "audio_url")
                        )
                    ]
        return cleaned

    @staticmethod
    def _slot_for_port(port: int):
        fn = getattr(manager, "get_slot_by_port", None)
        if callable(fn):
            return fn(port)
        return None

    @staticmethod
    def _touch_slot(slot) -> None:
        touch_fn = getattr(slot, "touch", None)
        if callable(touch_fn):
            touch_fn()

    @classmethod
    def _acquire_slot(cls, port: int):
        slot = cls._slot_for_port(port)
        if slot is not None:
            cls._touch_slot(slot)
            mark_fn = getattr(slot, "mark_in_flight", None)
            if callable(mark_fn):
                mark_fn()
        return slot

    @classmethod
    def _release_slot(cls, slot) -> None:
        if slot is not None:
            cls._touch_slot(slot)
            clear_fn = getattr(slot, "clear_in_flight", None)
            if callable(clear_fn):
                clear_fn()

    async def _recover_model_port(self, model: str, ctx: int, old_port: int | None = None,
                                  vision: bool = False) -> int:
        """Best-effort recovery for stale/broken model slots, then return a fresh port."""
        slots = getattr(manager, "_slots", None)
        same_fn = getattr(manager, "_same_model", None)

        def _same_m(a: str, b: str) -> bool:
            if callable(same_fn):
                return bool(same_fn(a, b))
            from backend.llama_manager_utils import _nm
            return _nm(str(a or "")) == _nm(str(b or ""))

        if isinstance(slots, (list, tuple)):
            for s in slots:
                s_port = getattr(s, "port", None)
                if (
                    s_port is not None
                    and s_port != old_port
                    and getattr(s, "is_running", False)
                    and not getattr(s, "_loading", False)
                    and (not vision or bool(getattr(s, "_vision", False)))
                    and _same_m(getattr(s, "model", ""), model)
                ):
                    self._log.info(
                        "Adopting already-recovered slot for model=%s old_port=%s new_port=%s",
                        model, old_port, s_port,
                    )
                    return int(s_port)

        should_evict = True
        if old_port is not None and isinstance(slots, (list, tuple)) and self._slot_for_port(old_port) is None:
            should_evict = False
        if should_evict:
            try:
                await manager.evict(model)
            except (RuntimeError, OSError, httpx.HTTPError, ValueError):
                pass
        new_port = await manager.ensure_loaded(model, num_ctx=ctx, vision=vision)
        self._log.warning(
            "Recovered llama-server slot for model=%s old_port=%s new_port=%s vision=%s",
            model,
            old_port,
            new_port,
            vision,
        )
        return int(new_port)

    async def _maybe_retry_http_status(
        self, *, kind: str, req_id: str, model: str, ctx: int,
        port: int, slot_ref: list, vision: bool,
        status_code: int, body_preview: str, attempt: int, max_attempts: int,
    ) -> tuple[bool, int]:
        """Handle 404 slot recovery or transient HTTP status retry; return (should_retry, port)."""
        if status_code == 404 and attempt < max_attempts - 1:
            backoff = _retry_backoff(attempt)
            self._log.warning(
                "req=%s %s 404 -> recover model=%s attempt=%d/%d port=%s backoff=%.2fs",
                req_id, kind, model, attempt + 1, max_attempts, port, backoff,
            )
            self._release_slot(slot_ref[0])
            slot_ref[0] = None
            new_port = await self._recover_model_port(model, ctx, old_port=port, vision=vision)
            slot_ref[0] = self._acquire_slot(new_port)
            await asyncio.sleep(backoff)
            return True, new_port
        if _should_retry_http_status(status_code, body_preview, attempt, max_attempts):
            backoff = _retry_backoff(attempt, status_code)
            self._log.warning(
                "req=%s %s transient status=%s model=%s attempt=%d/%d port=%s backoff=%.2fs",
                req_id, kind, status_code, model, attempt + 1, max_attempts, port, backoff,
            )
            await asyncio.sleep(backoff)
            return True, port
        return False, port

    async def _handle_transient_exc(
        self, *, kind: str, req_id: str, model: str, ctx: int,
        port: int, slot_ref: list, vision: bool,
        exc: BaseException, attempt: int, max_attempts: int,
    ) -> int:
        """Wait backoff and recover port on ConnectError; raise LlamaError if exhausted."""
        _eff_max = max_attempts if isinstance(exc, httpx.ConnectError) else min(max_attempts, 3)
        if attempt >= _eff_max - 1:
            raise LlamaError(f"[{req_id}] llama-server for '{model}' unreachable (port {port})")
        backoff = _retry_backoff(attempt)
        self._log.warning(
            "req=%s %s transient error=%s model=%s attempt=%d/%d port=%s backoff=%.2fs",
            req_id, kind, type(exc).__name__, model, attempt + 1, _eff_max, port, backoff,
        )
        new_port = port
        if isinstance(exc, httpx.ConnectError):
            self._release_slot(slot_ref[0])
            slot_ref[0] = None
            new_port = await self._recover_model_port(model, ctx, old_port=port, vision=vision)
            slot_ref[0] = self._acquire_slot(new_port)
        await asyncio.sleep(backoff)
        return new_port

    async def chat(self, model: str, messages: list, temperature: float = 0.3,
                   max_tokens: int = 600, ctx: int = CONTEXT_SIZE_DEFAULT,
                   think: bool | None = None,
                   thinking_budget: int | None = None,
                   sampler: dict | None = None,
                   read_timeout: float = 180.0) -> str:
        """Non-streaming chat. Equivalent to OllamaClient.chat()."""
        req_id = self._req_id("chat")
        t0 = time.perf_counter()
        _vision = self._has_images(messages)
        _audio = self._has_audio(messages)
        port = await manager.ensure_loaded(model, num_ctx=ctx, vision=_vision)
        if _audio:
            try:
                _slot = manager.get_slot_by_port(port)
                _aa = getattr(_slot, "audio_active", None) if _slot is not None else None
                if _aa is False:
                    messages = self._strip_audio_parts(messages)
                    self._log.warning(
                        "req=%s model='%s': server runs WITHOUT audio support "
                        "(audio_active=False) - audio dropped, request goes text-only",
                        req_id, model)
            except (ImportError, AttributeError, TypeError, ValueError) as _at_err:
                self._log.debug("req=%s audio-truth check skipped: %s", req_id, _at_err)
        payload = _build_payload(messages, temperature, max_tokens, stream=False,
                                 cache_prompt=False,
                                 thinking=think, thinking_budget=thinking_budget,
                                 sampler=(SIDE_CALL_SAMPLING if sampler is None else sampler),
                                 model=model)
        if think and thinking_budget:
            # llama-server's own name for the limit: it ends the thinking there,
            # so max_tokens still has room for the answer
            payload["thinking_budget_tokens"] = thinking_budget
        # SAMPLER-PROOF (2026-10-30): log what really goes on the wire - the
        # only way to show top_k/min_p/presence_penalty arrive at the server.
        self._log.info(
            "[SAMPLER] kind=side model=%s port=%s temp=%s top_p=%s top_k=%s "
            "min_p=%s presence=%s thinking=%s",
            model, port, payload.get("temperature"), payload.get("top_p"),
            payload.get("top_k"), payload.get("min_p"),
            payload.get("presence_penalty"),
            (payload.get("chat_template_kwargs") or {}).get("enable_thinking"),
        )
        max_attempts = 45
        _slot_ref = [self._acquire_slot(port)]
        try:
            for attempt in range(max_attempts):
                try:
                    async with _port_lock(port):
                        r = await self._client.post(
                            f"http://127.0.0.1:{port}/v1/chat/completions",
                            json=payload,
                            timeout=httpx.Timeout(
                                connect=5.0,
                                read=max(10.0, float(read_timeout)),
                                write=10.0,
                                pool=5.0,
                            ),
                        )
                    if r.status_code >= 400:
                        self._log.error(
                            "req=%s llama-server %s for '%s' (chat) | body: %s",
                            req_id,
                            r.status_code,
                            model,
                            r.text[:400],
                        )
                    _do_retry, port = await self._maybe_retry_http_status(
                        kind="chat", req_id=req_id, model=model, ctx=ctx,
                        port=port, slot_ref=_slot_ref, vision=_vision,
                        status_code=r.status_code, body_preview=r.text[:2000],
                        attempt=attempt, max_attempts=max_attempts,
                    )
                    if _do_retry:
                        continue
                    r.raise_for_status()
                    data = r.json()
                    self._log.debug(
                        "req=%s chat success model=%s port=%s elapsed=%.2fs attempts=%d",
                        req_id,
                        model,
                        port,
                        time.perf_counter() - t0,
                        attempt + 1,
                    )
                    # PERF-TRACE (2026-10-30): one grep-able line per side call -
                    # without it the compression/summary calls were invisible in
                    # the cache-loss analysis.
                    try:
                        from utils.perf_log import perf_line as _perf_line
                        self._log.info(_perf_line(
                            kind="side", model=model, port=str(port),
                            usage=data.get("usage") or {},
                            timings=data.get("timings") or {}))
                    except (ImportError, AttributeError, TypeError) as _perf_err:
                        self._log.debug("perf line skipped: %s", _perf_err)
                    # EMPTY-CONTENT-POLICY (2026-10-30, revised): some models
                    # ignore chat_template_kwargs.enable_thinking and spend the
                    # whole max_tokens budget inside the think block, so `content`
                    # comes back empty (measured: LFM2.5 2.6B - 800/800 tokens,
                    # 0 chars content, 125+ chars reasoning).
                    # POLICY: the reasoning text is NOT substituted. Titles,
                    # memory writes and insights persist what they get, and a
                    # think-block fragment must never end up as stored knowledge.
                    # Log it and return "" - the caller skips the result.
                    _choices = data.get("choices") or []
                    if not _choices or not isinstance(_choices[0], dict):
                        self._log.warning("[SIDE-SKIP] model=%s returned empty choices", model)
                        return ""
                    _msg = _choices[0].get("message") or {}
                    _content = _msg.get("content") or ""
                    if not _content.strip():
                        _reason = (_msg.get("reasoning_content")
                                   or _msg.get("reasoning") or "").strip()
                        self._log.warning(
                            "[SIDE-SKIP] model=%s returned empty content "
                            "(reasoning_chars=%d, thinking not suppressed) - result skipped",
                            model, len(_reason))
                        return ""
                    return _content
                except _TRANSIENT_HTTP_EXCEPTIONS as e:
                    port = await self._handle_transient_exc(
                        kind="chat", req_id=req_id, model=model, ctx=ctx,
                        port=port, slot_ref=_slot_ref, vision=_vision,
                        exc=e, attempt=attempt, max_attempts=max_attempts,
                    )
                    continue
                except httpx.HTTPStatusError as e:
                    # the 404/transient retries already ran pre-raise_for_status();
                    # every path reaching here is final
                    raise LlamaError(f"[{req_id}] HTTP {e.response.status_code} from llama-server")
            raise LlamaError(f"[{req_id}] llama-server chat failure for '{model}' after retry")
        finally:
            self._release_slot(_slot_ref[0])
            _slot_ref[0] = None

    async def chat_stream(self, model: str, messages: list, temperature: float | None = 0.3,
                          max_tokens: int = 600, ctx: int = CONTEXT_SIZE_DEFAULT,
                          think: bool | None = None, no_cache: bool = False,
                          thinking_budget: int | None = None,
                          split_thinking: bool = False,
                          usage_out: dict | None = None,
                          sampler: dict | None = None) -> AsyncIterator[str | tuple[str, str]]:


        req_id = self._req_id("stream")
        t0 = time.perf_counter()
        _vision = self._has_images(messages)
        _audio = self._has_audio(messages)
        port = await manager.ensure_loaded(model, num_ctx=ctx, vision=_vision)
        # VISION TRUTH (2026-10-04): direct mode used to trust the
        # profile flag + the requested load flag only. If the loaded server
        # really runs WITHOUT a projector (/props vision:false), sending the
        # image would 400 the whole request - degrade to text-only with a
        # loud log line instead (the images_in_request trace then shows 0).
        if _vision:
            try:
                _slot = manager.get_slot_by_port(port)
                _va = getattr(_slot, "vision_active", None) if _slot is not None else None
                if _va is False:
                    messages = [dict(_m) if isinstance(_m, dict) else _m for _m in messages]
                    for _m in messages:
                        if isinstance(_m, dict):
                            _m.pop("images", None)
                            if isinstance(_m.get("content"), list):
                                _m["content"] = [
                                    _p for _p in _m["content"]
                                    if not (isinstance(_p, dict) and _p.get("type") == "image_url")
                                ]
                    self._log.warning(
                        "req=%s model='%s': server runs WITHOUT vision projector "
                        "(vision_active=False) - images dropped, request goes text-only",
                        req_id, model)
            except (ImportError, AttributeError, TypeError, ValueError) as _vt_err:
                self._log.debug("req=%s vision-truth check skipped: %s", req_id, _vt_err)
        if _audio:
            try:
                _slot = manager.get_slot_by_port(port)
                _aa = getattr(_slot, "audio_active", None) if _slot is not None else None
                if _aa is False:
                    messages = self._strip_audio_parts(messages)
                    self._log.warning(
                        "req=%s model='%s': server runs WITHOUT audio support "
                        "(audio_active=False) - audio dropped, request goes text-only",
                        req_id, model)
            except (ImportError, AttributeError, TypeError, ValueError) as _at_err:
                self._log.debug("req=%s audio-truth check skipped: %s", req_id, _at_err)
        _eff_temp = temperature
        if _eff_temp is None:
            if isinstance(sampler, dict) and sampler.get("temperature") is not None:
                _eff_temp = float(sampler["temperature"])
            else:
                from core.model_sampling import get_sampling_profile as _gsp
                _eff_temp = float(_gsp(model, thinking=bool(think)).get("temperature", 0.3))
        payload = _build_payload(messages, _eff_temp, max_tokens, stream=True,
                                 cache_prompt=not no_cache, thinking=think,
                                 thinking_budget=thinking_budget,
                                 sampler=sampler, model=model)
        # USAGE-REPORT (2026-10-20): only when the caller asks for it, so that
        # existing paths (direct, duo) stay unchanged.
        if usage_out is not None:
            payload["stream_options"] = {"include_usage": True}
        from core.llm_transport import _SlotStreamError, _stream_slot_once
        stream_timeout = httpx.Timeout(connect=10.0, read=300.0, write=10.0, pool=5.0)
        max_attempts = 45
        _yielded_any = False
        _slot_ref = [self._acquire_slot(port)]
        try:
            for attempt in range(max_attempts):
                err_info: _SlotStreamError | None = None
                try:
                    async with contextlib.aclosing(
                        _stream_slot_once(
                            port,
                            self._client,
                            f"http://127.0.0.1:{port}/v1/chat/completions",
                            payload,
                            stream_timeout,
                            port_lock_fn=_port_lock,
                        )
                    ) as slot_stream:
                        async for item in slot_stream:
                            if isinstance(item, _SlotStreamError):
                                err_info = item
                                break
                            chunk = item
                            self._touch_slot(_slot_ref[0])  # an answer may take longer than the idle time
                            if usage_out is not None:
                                _u = chunk.get("usage")
                                if isinstance(_u, dict) and _u:
                                    usage_out.update(_u)
                                _t = chunk.get("timings")
                                if isinstance(_t, dict) and _t:
                                    usage_out["timings"] = _t
                            delta = ((chunk.get("choices") or [{}])[0] or {}).get("delta") or {}
                            _content = delta.get("content", "")
                            # AGENT-THINKING: collect reasoning fields separately
                            _thinking = ""
                            for _k in ("thinking", "reasoning_content", "reasoning"):
                                _thinking = delta.get(_k, "") or ""
                                if _thinking:
                                    break
                            if split_thinking:
                                if think is False:
                                    _thinking = ""
                                if (_content and _content != "\0") or (_thinking and _thinking != "\0"):
                                    _yielded_any = True
                                    yield _content, _thinking
                            else:
                                if think is False:
                                    token = _content
                                else:
                                    token = _content or _thinking
                                if token and token != "\0":
                                    _yielded_any = True
                                    yield token
                    if err_info is not None:
                        r = err_info.response
                        body = err_info.body_bytes
                        self._log.error(
                            "req=%s llama-server %s for '%s' | payload-keys: %s | msg-roles: %s | body: %s",
                            req_id,
                            r.status_code,
                            model,
                            list(payload.keys()),
                            [m.get("role") for m in payload.get("messages", [])],
                            body.decode(errors="replace")[:400],
                        )
                        _do_retry, port = await self._maybe_retry_http_status(
                            kind="stream", req_id=req_id, model=model, ctx=ctx,
                            port=port, slot_ref=_slot_ref, vision=_vision,
                            status_code=r.status_code,
                            body_preview=body.decode(errors="replace")[:2000],
                            attempt=attempt, max_attempts=max_attempts,
                        )
                        if _do_retry:
                            continue
                        raise LlamaError(
                            f"[{req_id}] HTTP {r.status_code} from llama-server: "
                            f"{body.decode(errors='replace')[:400]}")
                    self._log.debug(
                        "req=%s stream success model=%s port=%s elapsed=%.2fs attempts=%d",
                        req_id,
                        model,
                        port,
                        time.perf_counter() - t0,
                        attempt + 1,
                    )
                    return
                except _TRANSIENT_HTTP_EXCEPTIONS as e:
                    if _yielded_any:
                        raise LlamaError(
                            f"[{req_id}] stream interrupted after partial output ({type(e).__name__})"
                        ) from e
                    port = await self._handle_transient_exc(
                        kind="stream", req_id=req_id, model=model, ctx=ctx,
                        port=port, slot_ref=_slot_ref, vision=_vision,
                        exc=e, attempt=attempt, max_attempts=max_attempts,
                    )
                    continue
                except httpx.HTTPStatusError as e:
                    # the 404/transient retries already ran pre-raise_for_status();
                    # every path reaching here is final
                    raise LlamaError(f"[{req_id}] HTTP {e.response.status_code} from llama-server")
            raise LlamaError(f"[{req_id}] llama-server stream failure for '{model}' after retry")
        finally:
            self._release_slot(_slot_ref[0])
            _slot_ref[0] = None

    async def close(self):
        """Called on app shutdown."""
        try:
            await self._client.aclose()
        except Exception as exc:
            self._log.debug("aclose() during shutdown failed: %s", exc)
        await manager.shutdown()


# ── Payload Builder ───────────────────────────────────────────────────────────

def _normalize_audio_part(item) -> dict | None:
    """Normalize a raw base64/data-URL string or dict into an OpenAI input_audio part."""
    fmt = "wav"
    if isinstance(item, dict):
        raw = str(item.get("data") or "").strip()
        f_cand = str(item.get("format") or "wav").strip().lower()
        if f_cand in ("wav", "mp3", "ogg", "flac"):
            fmt = f_cand
    elif isinstance(item, str):
        raw = item.strip()
    else:
        return None
    if not raw:
        return None
    if raw.startswith("data:") and "," in raw:
        header, raw = raw.split(",", 1)
        raw = raw.strip()
        if "audio/" in header:
            h_fmt = header.split("audio/", 1)[1].split(";", 1)[0].strip().lower()
            if h_fmt in ("wav", "mp3", "ogg", "flac"):
                fmt = h_fmt
    if not raw:
        return None
    return {
        "type": "input_audio",
        "input_audio": {"data": raw, "format": fmt},
    }


def _convert_messages(messages: list) -> list:
    if not any(isinstance(m, dict) and ("images" in m or "audio" in m) for m in messages):
        return messages

    result = []
    for msg in messages:
        if not isinstance(msg, dict):
            result.append(msg)
            continue
        images = msg.get("images")
        audio = msg.get("audio")
        if not images and not audio:
            if "images" in msg or "audio" in msg:
                result.append({k: v for k, v in msg.items() if k not in ("images", "audio")})
            else:
                result.append(msg)
            continue

        content_parts: list = []
        for b64 in (images or []):
            if not isinstance(b64, str) or not b64.strip():
                continue
            if not b64.startswith("data:"):
                b64 = f"data:image/jpeg;base64,{b64}"
            content_parts.append({
                "type": "image_url",
                "image_url": {"url": b64},
            })

        for a_item in (audio or []):
            part = _normalize_audio_part(a_item)
            if part is not None:
                content_parts.append(part)

        existing = msg.get("content", "")
        if isinstance(existing, list):
            content_parts.extend(existing)
        elif existing:
            content_parts.append({"type": "text", "text": existing})

        result.append({"role": msg["role"], "content": content_parts})
    return result


# SIDE-CALL SAMPLER (2026-10-30, user decision): summaries, titles and
# memory calls are not creative work - the model cards ask for a narrow
# distribution (top_p 0.8) plus a mild repetition brake. These keys are sent
# EXPLICITLY (llama-server defaults would otherwise apply: top_k 40,
# min_p 0.05, presence 0) and logged once per request as [SAMPLER].
SIDE_CALL_SAMPLING = {
    "temperature": 0.7,
    "top_p": 0.8,
    "top_k": 20,
    "min_p": 0.0,
    "presence_penalty": 1.5,
}


def _build_payload(messages: list, temperature: float, max_tokens: int,
                   stream: bool, cache_prompt: bool = True,
                   thinking: bool | None = None,
                   thinking_budget: int | None = None,
                   sampler: dict | None = None,
                   model: str = "") -> dict:


    payload = {
        "messages":          _convert_messages(messages),
        "temperature":       temperature,
        "max_tokens":        max_tokens,
        "stream":            stream,
        "repeat_penalty":    1.05,
        "repeat_last_n":     128,
        "frequency_penalty": 0.0,
        "cache_prompt":      cache_prompt,
    }
    if model:  # llama.cpp needs no name, an engine with several models does
        payload["model"] = model
    # SIDE-CALL SAMPLER, OPT-IN ONLY (2026-10-30, audit fix): this used to
    # be applied unconditionally, which silently rewrote the sampler of the
    # MAIN chat path (chat_stream -> _build_payload) to temp 0.7 / top_p 0.8
    # / presence 1.5 and overrode the user's temperature. Side calls pass
    # sampler=SIDE_CALL_SAMPLING explicitly; every other caller keeps the
    # sampler it asked for.
    if sampler:
        for _k, _v in sampler.items():
            payload[_k] = _v
        if "repetition_penalty" in sampler and "repeat_penalty" not in sampler:
            payload["repeat_penalty"] = sampler["repetition_penalty"]
        elif "repeat_penalty" in sampler and "repetition_penalty" not in sampler:
            payload["repetition_penalty"] = sampler["repeat_penalty"]
    # Keep repeat_penalty=1.0 for Qwen4 / custom engines unless explicitly set:
    # values != 1.0 disable Qwen4HIP's fast GPU logits filter.
    _has_explicit_rep = bool(
        sampler and ("repeat_penalty" in sampler or "repetition_penalty" in sampler)
    )
    if not _has_explicit_rep and model:
        _is_qwen4_or_ce = "qwen4" in model.lower()
        if not _is_qwen4_or_ce:
            try:
                from backend.custom_engine import is_custom_engine_model as _is_ce_m
                _is_qwen4_or_ce = bool(_is_ce_m(model))
            except ImportError:
                _is_qwen4_or_ce = False
        if _is_qwen4_or_ce:
            payload["repeat_penalty"] = 1.0
            payload["repetition_penalty"] = 1.0
    # Explicit cache_prompt=False (e.g. no_cache=True) must never be clobbered by profile defaults.
    if not cache_prompt:
        payload["cache_prompt"] = False
    _raw_re = str(payload.get("reasoning_effort") or "").strip().lower()
    if _raw_re in ("", "auto", "on", "true", "1", "enabled"):
        payload.pop("reasoning_effort", None)
    elif _raw_re in ("off", "disabled", "false", "0"):
        payload["reasoning_effort"] = "none"
    if "preserve_thinking" in payload:
        _pt_val = payload.pop("preserve_thinking")
        if _pt_val is not None:
            payload.setdefault("chat_template_kwargs", {}).setdefault("preserve_thinking", bool(_pt_val))
    _re_clamped_none = False
    if thinking is not None:
        payload["thinking"] = thinking
        payload.setdefault("chat_template_kwargs", {})["enable_thinking"] = bool(thinking)
        if not thinking:
            payload["thinking_budget"] = 0
            from core.model_sampling import set_disabled_reasoning_effort as _set_lc_re
            _re_clamped_none = _set_lc_re(payload, model or "", empty_keeps_none=True) if model else _set_lc_re(payload, "", empty_keeps_none=True)
        elif str(payload.get("reasoning_effort") or "").strip().lower() in ("none", "off", "disabled", "false", "0"):
            payload.pop("reasoning_effort", None)
    if model and "reasoning_effort" in payload and not _re_clamped_none:
        from core.model_sampling import clamp_reasoning_effort_for_model as _clamp_re_lc2, set_effort as _set_re_lc
        _clamped_re = _clamp_re_lc2(model, str(payload.get("reasoning_effort") or ""))
        _set_re_lc(payload, "" if thinking is True and _clamped_re == "none" else _clamped_re)
    if thinking_budget is not None:
        payload["thinking_budget"] = thinking_budget
    return payload


