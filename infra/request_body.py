"""One check for every request that carries JSON: the body is an object.

The routes read it with ``await req.json()`` and then use it as a dict, so a
list, a number or broken JSON ended as an internal error."""
from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.requests import HTTPConnection
from fastapi.responses import JSONResponse

# audio, PDF, plain-text document uploads and self-validated routes pass;
# browsers and curl may omit Content-Type or label JSON as text/plain or form
_JSON_TYPES = ("", "application/json", "text/plain", "application/x-www-form-urlencoded")
_RAW_BODY_PATHS = frozenset({"/documents/extract", "/stt", "/context/editor"})


async def require_json_object(request: HTTPConnection) -> None:
    """App-wide dependency. Starlette caches the parsed body for the route."""
    if request.scope["type"] != "http" or request.url.path in _RAW_BODY_PATHS:  # a WebSocket has no body
        return
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind not in _JSON_TYPES or not (await request.body()).strip():
        return
    try:
        body = await request.json()
    except ValueError:  # also text that is not UTF-8
        raise HTTPException(400, "the request body is not valid JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "the request body must be a JSON object")


async def empty_body_answer(_request: Request, exc: Exception):
    """A route that needs a body got none. Other bad JSON is a real error."""
    if getattr(exc, "doc", ""):
        raise exc
    return JSONResponse({"detail": "the request body is empty"}, status_code=400)
