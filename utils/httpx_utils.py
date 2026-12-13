"""httpx utility functions (extracted from server.py)."""
from urllib.parse import urlsplit

import httpx

_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def make_httpx_timeout(read_s: float = 300.0, *, connect: float = 10.0, write: float = 10.0, pool: float = 5.0) -> httpx.Timeout:
    """Factory for httpx.Timeout with consistent default values."""
    return httpx.Timeout(connect=connect, read=read_s, write=write, pool=pool)


def local_http_opts(url: str = "") -> dict:
    """AsyncClient options for HiveMind's own servers (engines, the app itself).

    A client with the defaults builds the system certificate store: ~0.3 s
    (the first ~0.7 s) that block the event loop on Windows, for every
    request that makes one. Plain http:// needs no certificates, and a
    loopback address no proxy. *url* names the target when it can be
    configured; without one the target is a loopback http:// port.
    """
    parts = urlsplit(url) if url else None
    opts: dict = {}
    if parts is None or parts.scheme == "http":
        opts["verify"] = False
    if parts is None or (parts.hostname or "") in _LOOPBACK_HOSTS:
        opts["trust_env"] = False
    return opts


# for the fixed loopback ports
LOCAL_HTTP: dict = local_http_opts()
