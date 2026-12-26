# -*- coding: utf-8 -*-
"""CSRF guard Host allowlist (audit G4): DNS-rebinding defense.

A rebound page's Origin and Host are BOTH the attacker domain — the old
Origin==Host check alone passed for such requests, and the page was
same-origin (reads included). The engine now answers only to an allowlist
of hostnames (loopback by default, HIVEMIND_TRUSTED_HOSTS to extend).
Unit-level: the middleware only reads .method/.headers, so a stub request
is enough. Offline.
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.responses import JSONResponse

from infra.security import _csrf_origin_guard, _host_hostname

from tests._harness import Harness  # noqa: E402

h = Harness(style="counts")
check = h.check


def _req(method="POST", host="127.0.0.1:8001", origin=None, site=None, path="/api"):
    headers = {"host": host}
    if site is not None:
        headers["sec-fetch-site"] = site
    if origin is not None:
        headers["origin"] = origin
    return SimpleNamespace(method=method, headers=headers, url=SimpleNamespace(path=path))


async def _call_next(req):
    return "OK"


def _is_pass(result):
    return not isinstance(result, JSONResponse)


def main() -> int:
    import os

    # hostname extraction (IPv6 brackets, ports)
    check("host split ipv4", _host_hostname("127.0.0.1:8001") == "127.0.0.1")
    check("host split ipv6", _host_hostname("[::1]:8001") == "::1")
    check("host bare", _host_hostname("localhost") == "localhost")

    # loopback hosts pass on every method
    for method in ("GET", "POST", "PUT"):
        r = asyncio.run(_csrf_origin_guard(
            _req(method, "127.0.0.1:8001"), _call_next))
        check(f"loopback host passes ({method})", _is_pass(r))
    r = asyncio.run(_csrf_origin_guard(_req("POST", "localhost:8000"),
                                       _call_next))
    check("localhost passes", _is_pass(r))
    r = asyncio.run(_csrf_origin_guard(_req("POST", "[::1]:8001"),
                                       _call_next))
    check("ipv6 loopback passes", _is_pass(r))

    # G4 core: a rebinding domain as Host is blocked — even GET reads
    for method in ("GET", "POST"):
        r = asyncio.run(_csrf_origin_guard(
            _req(method, "attacker.example:8001"), _call_next))
        check(f"rebinding host blocked ({method})",
              isinstance(r, JSONResponse) and r.status_code == 403)

    # the original Origin check still works on top
    r = asyncio.run(_csrf_origin_guard(
        _req("POST", "127.0.0.1:8001", "http://attacker.example:8001"),
        _call_next))
    check("cross-origin POST still blocked",
          isinstance(r, JSONResponse) and r.status_code == 403)
    r = asyncio.run(_csrf_origin_guard(
        _req("POST", "127.0.0.1:8001", "http://127.0.0.1:8001"),
        _call_next))
    check("same-origin POST passes", _is_pass(r))
    r = asyncio.run(_csrf_origin_guard(_req("POST", "127.0.0.1:8001"),
                                       _call_next))
    check("no-Origin POST passes (CLI/curl)", _is_pass(r))

    # another website: no reads either, only a link to the start page
    def _status(**kw):
        r = asyncio.run(_csrf_origin_guard(_req("GET", **kw), _call_next))
        return 200 if _is_pass(r) else r.status_code
    check("a foreign page cannot read", _status(site="cross-site", path="/git/status") == 403)
    check("a foreign page can link to the start page", _status(site="cross-site", path="/") == 200)
    for site in ("same-origin", "same-site", "none", None):
        check(f"own page, typed address and tools pass ({site})", _status(site=site, path="/git/status") == 200)

    # through the real app: the path never reaches the disk
    from pathlib import Path
    from unittest import mock
    from fastapi.testclient import TestClient
    import server
    seen, real = [], Path.is_dir

    def _spy(self, *a, **kw):
        if "evil.invalid" in str(self):
            seen.append(str(self))
            return False
        return real(self, *a, **kw)

    client = TestClient(server.app, base_url="http://127.0.0.1")
    with mock.patch.object(Path, "is_dir", _spy):
        for url in ("/git/status", "/git/detail", "/git/diff", "/git/checkpoints", "/skills"):
            r = client.get(url, params={"workspace": "\\\\evil.invalid\\share"}, headers={"Sec-Fetch-Site": "cross-site"})
            check(f"cross-site GET {url} blocked", r.status_code == 403 and not seen, f"{r.status_code} {seen}")
    check("the UI itself still loads", client.get("/", headers={"Sec-Fetch-Site": "none"}).status_code == 200)

    # env extension for deliberately non-local binds
    os.environ["HIVEMIND_TRUSTED_HOSTS"] = "hive.lan, 192.168.7.9"
    try:
        r = asyncio.run(_csrf_origin_guard(_req("POST", "hive.lan:8001"),
                                           _call_next))
        check("trusted host env accepted", _is_pass(r))
        r = asyncio.run(_csrf_origin_guard(_req("POST", "other.example"),
                                           _call_next))
        check("non-listed host still blocked", isinstance(r, JSONResponse))
    finally:
        os.environ.pop("HIVEMIND_TRUSTED_HOSTS", None)

    return h.finish()


if __name__ == "__main__":
    sys.exit(main())
