"""One check for every request that carries JSON: the body is an object.

The routes read it with ``await req.json()`` and then use it as a dict, so a
list, a number or broken JSON ended as an internal error."""
from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

# audio and PDF uploads are raw bytes and pass; browsers and curl label JSON
# as text/plain or as a form when the caller sets no type
_JSON_TYPES = ("application/json", "text/plain", "application/x-www-form-urlencoded")


async def require_json_object(request: Request) -> None:
    """App-wide dependency. Starlette caches the parsed body for the route."""
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind not in _JSON_TYPES or not await request.body():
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
