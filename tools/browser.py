# -*- coding: utf-8 -*-


from __future__ import annotations


import asyncio
import contextvars
import functools
import ipaddress as _ipa
import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

logger = logging.getLogger("hivemind.browser")

_playwright = None
_browser = None
_page = None
_raf_is_paused = False
_console_msgs: list[str] = []
_pageerrors: list[str] = []
_nav_blocked: str = ""

_idle_lock = threading.Lock()
_idle_timer: threading.Timer | None = None
_last_activity_ts: float = 0.0
_browser_gen: int = 0
# The end of a run closes the browser, this timer only catches a forgotten one. It must outlast the thinking of a
# local model: at 30 s the page was gone before the next call of the same run (live 2026-12-23).
_DEFAULT_IDLE_CLOSE_S = 600.0
_PW_EXC_CACHE: tuple[type[BaseException], ...] | None = None


def _pw_exc() -> tuple[type[BaseException], ...]:
    """Narrow exception tuple covering Playwright sync_api.Error + stdlib runtime/OS errors."""
    global _PW_EXC_CACHE
    if _PW_EXC_CACHE is not None:
        return _PW_EXC_CACHE
    base: list[type[BaseException]] = [RuntimeError, ValueError, TypeError, AttributeError, OSError]
    try:
        from playwright.sync_api import Error as _PwError
        base.append(_PwError)
    except ImportError:
        pass
    _PW_EXC_CACHE = tuple(base)
    return _PW_EXC_CACHE


def _get_browser_gen() -> int:
    with _idle_lock:
        return _browser_gen

# Pause requestAnimationFrame loops between browser tool calls so headless
# SwiftShader WebGL pages drop to 0% CPU while the LLM is generating tokens.
_RAF_PAUSE_INIT_SCRIPT = """(() => {
  if (typeof window.__hmSetRafPaused === 'function') return;
  const _origRAF = window.requestAnimationFrame.bind(window);
  const _origCAF = window.cancelAnimationFrame.bind(window);
  let _paused = false;
  let _nextId = 1000000;
  const _queued = new Map();
  Object.defineProperty(window, '__hmSetRafPaused', {
    value: (v) => {
      _paused = !!v;
      if (!_paused && _queued.size) {
        const entries = Array.from(_queued.values());
        _queued.clear();
        for (const cb of entries) _origRAF(cb);
      }
    },
    configurable: false,
    writable: false,
    enumerable: false,
  });
  window.requestAnimationFrame = (cb) => {
    if (_paused) {
      const id = ++_nextId;
      _queued.set(id, cb);
      return id;
    }
    return _origRAF(cb);
  };
  window.cancelAnimationFrame = (id) => {
    if (_queued.delete(id)) return;
    return _origCAF(id);
  };
})();"""


def is_browser_open() -> bool:
    """True while a Playwright browser or runtime instance is alive."""
    return _browser is not None or _playwright is not None


def _idle_close_seconds() -> float:
    raw = (os.environ.get("HIVEMIND_BROWSER_IDLE_CLOSE_S") or "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return _DEFAULT_IDLE_CLOSE_S


def _cancel_idle_timer() -> None:
    global _idle_timer, _last_activity_ts
    with _idle_lock:
        _last_activity_ts = time.monotonic()
        if _idle_timer is not None:
            _idle_timer.cancel()
            _idle_timer = None


def _shutdown_if_idle(idle_s: float, gen: int | None = None) -> None:
    with _idle_lock:
        if gen is not None and _browser_gen != gen:
            return
        elapsed = time.monotonic() - _last_activity_ts
    if not is_browser_open() or elapsed < max(0.05, idle_s - 0.1):
        return
    try:
        if _browser is not None:
            _browser.close()
        if _playwright is not None:
            _playwright.stop()
    except _pw_exc() as _err:
        logger.debug("[browser] idle auto-close error: %s", _err)
    finally:
        _stop_file_server()
        _reset_state()
    logger.info("[browser] auto-closed after %.0fs idle (freeing SwiftShader CPU/RAM)", idle_s)


def _arm_idle_timer(gen: int | None = None) -> None:
    global _idle_timer, _last_activity_ts
    idle_s = _idle_close_seconds()
    with _idle_lock:
        if gen is not None and _browser_gen != gen:
            return
        _gen = _browser_gen if gen is None else gen
        _last_activity_ts = time.monotonic()
        if _idle_timer is not None:
            _idle_timer.cancel()
            _idle_timer = None
        if idle_s <= 0 or not is_browser_open():
            return

        def _on_idle() -> None:
            with _idle_lock:
                if _browser_gen != _gen:
                    return
                elapsed = time.monotonic() - _last_activity_ts
                _exec = _BROWSER_EXECUTOR
            if not is_browser_open() or elapsed < max(0.05, idle_s - 0.1):
                return
            try:
                _exec.submit(_shutdown_if_idle, idle_s, _gen)
            except RuntimeError:
                pass

        t = threading.Timer(idle_s, _on_idle)
        t.daemon = True
        t.start()
        _idle_timer = t


def _set_raf_paused(page, paused: bool) -> None:
    global _raf_is_paused
    if page is None:
        return
    frames = getattr(page, "frames", None)
    targets = list(frames) if frames else [page]
    any_ok = False
    for frame in targets:
        try:
            frame.evaluate(
                "(v) => { if (typeof window.__hmSetRafPaused === 'function') window.__hmSetRafPaused(v); }",
                bool(paused),
            )
            any_ok = True
        except _pw_exc():
            pass
    if any_ok:
        _raf_is_paused = bool(paused)

# RUN-SCOPED blocked-navigation memory (2026-09-18): without this the model
# retries blocked targets (private LAN hosts, file:// outside the workspace)
# with reshuffled paths until the round budget dies (live: 3 navigates to the
# same blocked preview server). The second attempt on the same block escalates
# hard instead.
_blocked_navigations: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "blocked_navigations", default=None)


def _check_blocked_repeat(url: str, err: str) -> str | None:
    """First blocked attempt -> None (normal error). Second attempt on the
    same block -> escalation telling the model to stop navigating."""
    from urllib.parse import urlparse as _urlparse
    try:
        _host = (_urlparse(str(url)).hostname or str(url)).lower()
    except ValueError:
        _host = str(url)[:60]
    ident = f"{str(err)[:40]}|{_host}"
    _m = _blocked_navigations.get(None)
    if _m is None:
        _m = {}
        _blocked_navigations.set(_m)
    _m[ident] = _m.get(ident, 0) + 1
    if _m[ident] < 2:
        return None
    return (
        f"[browser error] {err} \u2014 attempt #{_m[ident]} on the SAME blocked "
        "target. STOP using the browser here: this target can never be reached "
        "(SSRF guard \u2014 only the tool's own file server origin is navigable). "
        "Do NOT retry navigation, not with other paths or hosts of the same "
        "server \u2014 continue the task without browser verification."
    )

_SNAPSHOT_MAX_CHARS = 8000

_BROWSER_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hivemind-browser")

_AFFINITY_MARKERS = ("Cannot switch to a different thread",)


_CGNAT_NETWORK = _ipa.ip_network("100.64.0.0/10")


def _internal_loopback_ports() -> frozenset[int]:
    """Ports owned by HiveMind itself (UI/API, llama-server slots, SearXNG, TTS).
    Blocked on loopback even though local dev servers are navigable."""
    ports: set[int] = set()
    srv_port = 8001
    searx_host = "http://localhost:8888"
    try:
        from core.state import settings as _st
        srv_port = int(_st.get("server_port") or 8001)
        searx_host = str(_st.get("searxng_host") or searx_host)
    except (ImportError, TypeError, ValueError):
        pass
    ports.add(srv_port)
    ports.update(range(srv_port + 100, srv_port + 116))
    for _env_key in ("HIVEMIND_BOUND_PORT", "HIVEMIND_PORT"):
        _raw_p = os.environ.get(_env_key, "").strip()
        if _raw_p.isdigit():
            _ep = int(_raw_p)
            if 1 <= _ep <= 65535:
                ports.add(_ep)
    try:
        from backend.llama_config import BASE_PORT as _llama_base
        _bp = int(_llama_base)
        if 1 <= _bp <= 65535:
            ports.update(p for p in range(_bp, _bp + 16) if 1 <= p <= 65535)
    except (ImportError, AttributeError, ValueError, TypeError) as _lb_err:
        logger.debug("Internal loopback port probe (llama_config) skipped: %s", _lb_err)
    try:
        from backend.llama_server_manager import manager as _lsm
        for _slot in getattr(_lsm, "_slots", ()) or ():
            _sp_slot = int(getattr(_slot, "port", 0) or 0)
            if 1 <= _sp_slot <= 65535:
                ports.add(_sp_slot)
    except (ImportError, AttributeError, ValueError, TypeError) as _ls_err:
        logger.debug("Internal loopback port probe (llama_server_manager) skipped: %s", _ls_err)
    try:
        from urllib.parse import urlparse as _up
        _sp = _up(searx_host).port
        if _sp:
            ports.add(int(_sp))
    except ValueError:
        pass
    try:
        from core.tts_engine import _state as _tts_st
        _tp = _tts_st.get("port")
        if _tp:
            ports.add(int(_tp))
    except (ImportError, AttributeError, TypeError, ValueError):
        pass
    return frozenset(ports)


def _internet_allowed() -> bool:
    try:
        from core.state import settings as _st
        return bool(_st.get("browser_internet_enabled"))
    except ImportError:
        return False


def _check_blocked_ip(ipo, parts, *, resolved: bool = False, page: bool = False) -> str | None:
    """Shared IP block check for both IP literals and DNS-resolved addresses.
    page: the address is opened as a page, not loaded by one."""
    if isinstance(ipo, _ipa.IPv6Address) and ipo.ipv4_mapped:
        ipo = ipo.ipv4_mapped
    if ipo.version == 4 and ipo in _CGNAT_NETWORK:
        return "CGNAT range is not navigable"
    # LOOPBACK (2026-11-30): local dev servers are the tool's purpose. Checked
    # before the reserved rule because Python flags ::1 as "reserved".
    # Own HiveMind / llama-server / SearXNG / TTS ports stay blocked.
    if ipo.is_loopback:
        try:
            _uport = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            return "invalid URL — bad port"
        _fs_port = _file_server.server_address[1] if _file_server is not None else None
        if _uport != _fs_port and _uport in _internal_loopback_ports():
            return f"loopback port {_uport} is reserved by HiveMind internal services — not navigable"
        return None
    if ipo.is_unspecified or ipo.is_link_local or ipo.is_reserved or ipo.is_multicast:
        return ("metadata/link-local/reserved/multicast IPs are not "
                "navigable — use web_fetch targets instead")
    # Private LAN ranges (the old SSRF concern) stay blocked.
    if ipo.is_private:
        if resolved:
            return ("hostname resolves to a private network - not navigable "
                    "(loopback dev servers are allowed)")
        return ("private network IPs are not navigable "
                "(loopback dev servers are allowed)")
    if page and not _internet_allowed():
        return ("internet pages are switched off for the browser tool, whatever the address "
                "(setting browser_internet_enabled, only the user can turn it on). Local dev servers "
                "and workspace files work")
    return None


def _guard_browser_url(url: str, *, page: bool = False) -> str | None:
    _low = (url or "").strip().lower()
    for _bad in ("file://", "javascript:", "data:", "blob:", "vbscript:"):
        if _low.startswith(_bad):
            return f"scheme '{_bad}' is not allowed — http/https only"
    if "://" in _low and not _low.startswith(("http://", "https://")):
        return "unsupported scheme — http/https only"
    from urllib.parse import urlparse as _up
    try:
        _parts = _up(url)
        _host = (_parts.hostname or "").lower()
    except ValueError:
        return "invalid URL — no hostname"
    if not _host:
        return "invalid URL — no hostname"
    _host_clean = _host.split("%", 1)[0]
    try:
        _ipo = _ipa.ip_address(_host_clean)
    except ValueError:
        # T3 (audit r2): resolve hostnames and apply the exact same IP rules
        # per resolved address to block DNS rebinding / nip.io-style tricks.
        import socket as _sock
        try:
            _infos = _sock.getaddrinfo(_host, None)
        except (OSError, UnicodeError):
            return "hostname does not resolve — refusing"
        if not _infos:
            return "hostname does not resolve — refusing"
        for _ai in _infos:
            _addr_raw = str(_ai[4][0]).split("%", 1)[0]
            try:
                _rip = _ipa.ip_address(_addr_raw)
            except ValueError:
                return "hostname resolved to unparseable address — refusing"
            if _err := _check_blocked_ip(_rip, _parts, resolved=True, page=page):
                return _err
    else:
        if _err := _check_blocked_ip(_ipo, _parts, page=page):
            return _err
    # Loopback hostnames need no extra check: _check_blocked_ip allows
    # loopback above (local dev servers). Private/LAN names are still refused.
    return None


def _browser_path_violation(raw_path: Path, root_raw: Path, root_resolved: Path) -> str | None:
    """Return a rejection reason when *raw_path* escapes *root_resolved*,
    traverses a symlink or Windows junction inside the workspace, targets an
    NTFS ADS, or matches the secret-path denylist."""
    from utils.file import _is_junction, is_secret_path

    def _has_bad_segment(rel_parts: tuple[str, ...]) -> bool:
        if sys.platform != "win32":
            return False
        for part in rel_parts:
            if ":" in part or part != part.rstrip(". "):
                return True
        return False

    try:
        if raw_path.is_symlink() or _is_junction(raw_path):
            return "symlinks and junctions are not allowed"
    except OSError:
        return "cannot inspect path"

    rel_walk = None
    walk_base = None
    for cand_root in (root_raw, root_resolved):
        try:
            rel_walk = raw_path.relative_to(cand_root)
            walk_base = cand_root
            break
        except ValueError:
            continue
    if rel_walk is not None and walk_base is not None:
        if _has_bad_segment(rel_walk.parts):
            return "invalid path segment"
        cur = walk_base
        for part in rel_walk.parts:
            cur = cur / part
            try:
                if cur.is_symlink() or _is_junction(cur):
                    return "symlinks and junctions are not allowed"
            except OSError:
                return "cannot inspect path"

    try:
        resolved = raw_path.resolve()
    except (OSError, RuntimeError):
        return "cannot resolve path"
    if not resolved.is_relative_to(root_resolved):
        return "outside the workspace"
    rel_res = resolved.relative_to(root_resolved)
    if _has_bad_segment(rel_res.parts):
        return "invalid path segment"
    if is_secret_path(raw_path, root_raw) or is_secret_path(resolved, root_resolved):
        return "target is a protected secret file (SECRET_PATH_DENIED)"
    return None


class _QuietFileHandler(SimpleHTTPRequestHandler):
    # MIME-FIX (2026-11-30): Windows' registry maps .mjs to text/plain, so the
    # auto-served page refused to load ES modules. Pin the web types instead
    # of trusting the OS.
    extensions_map = {
        **getattr(SimpleHTTPRequestHandler, "extensions_map", {}),
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".json": "application/json",
        ".map": "application/json",
        ".css": "text/css",
        ".wasm": "application/wasm",
        ".svg": "image/svg+xml",
        ".webmanifest": "application/manifest+json",
    }

    def log_message(self, format: str, *args) -> None:
        logger.debug("[browser-fileserver] " + format, *args)

    def list_directory(self, path):
        self.send_error(403, "Directory listing is disabled")
        return None

    def send_head(self):
        root_raw = Path(self.directory)
        try:
            root_resolved = root_raw.resolve()
        except OSError:
            self.send_error(403, "Forbidden")
            return None
        fs_path = Path(self.translate_path(self.path))
        if _browser_path_violation(fs_path, root_raw, root_resolved) is not None:
            self.send_error(403, "Forbidden")
            return None
        if fs_path.is_dir():
            for index_name in self.index_pages:
                idx_path = fs_path / index_name
                if os.path.isfile(idx_path):
                    if _browser_path_violation(idx_path, root_raw, root_resolved) is not None:
                        self.send_error(403, "Forbidden")
                        return None
                    break
        return super().send_head()


_file_server = None
_file_server_root: str | None = None


def _plan_file_navigation(url: str, workspace) -> tuple[str, str]:
    """Map a workspace file:// URL onto the loopback file server.
    Returns (http_url, "") or ("", rejection reason)."""
    from urllib.parse import unquote as _unq, urlparse as _up
    try:
        _parts = _up(url)
    except ValueError:
        return "", "unparseable file:// URL"
    if _parts.netloc not in ("", "localhost"):
        return "", "file:// network hosts are not supported — use a path inside the workspace"
    _raw = _unq(_parts.path or "")
    if not _raw or "\x00" in _raw:
        return "", "file:// URL has no path"
    _orig_path = Path(_raw)
    if len(_raw) >= 3 and _raw[0] == "/" and _raw[2] == ":":
        _orig_path = Path(_raw[1:])          # "/C:/ws/x" -> "C:/ws/x"
    if not workspace:
        return "", ("no workspace set — file:// needs a workspace (files are "
                    "auto-served) or serve the folder yourself via run_bash "
                    "(python -m http.server <port> --directory <folder>) and "
                    "open http://localhost:<port>/")
    _ws_raw = Path(str(workspace))
    try:
        _ws = _ws_raw.resolve()
        _path = _orig_path.resolve()
    except OSError:
        return "", "cannot resolve the file:// path"
    _violation = _browser_path_violation(_orig_path, _ws_raw, _ws)
    if _violation is not None:
        if _violation == "outside the workspace":
            return "", ("file:// path is outside the workspace — move the file into "
                        "the workspace (it is then auto-served over loopback HTTP, "
                        "ES modules and fetch work) or serve the folder yourself via "
                        "run_bash (python -m http.server <port> --directory <folder>) "
                        "and open http://localhost:<port>/")
        return "", _violation
    if not _path.exists():
        return "", f"file not found: {_path}"
    _port = _ensure_file_server(str(_ws))
    from urllib.parse import quote as _url_quote
    _rel_q = _url_quote(_path.relative_to(_ws).as_posix(), safe="/")
    return f"http://127.0.0.1:{_port}/{_rel_q}", ""


def _ensure_file_server(root: str) -> int:
    """(Re)start the loopback file server for the workspace root; return port."""
    global _file_server, _file_server_root
    import threading as _th
    if _file_server is not None and _file_server_root == root:
        return _file_server.server_address[1]
    _stop_file_server()
    _file_server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        functools.partial(_QuietFileHandler, directory=root),
    )
    _file_server.daemon_threads = True
    _file_server_root = root
    _th.Thread(target=_file_server.serve_forever, daemon=True,
               name="hivemind-browser-fileserver").start()
    logger.info("[browser] file server: %s -> http://127.0.0.1:%s/",
                root, _file_server.server_address[1])
    return _file_server.server_address[1]


def _stop_file_server():
    global _file_server, _file_server_root
    if _file_server is not None:
        try:
            _file_server.shutdown()
            _file_server.server_close()
        except OSError as e:
            logger.debug("[browser] file server shutdown error: %s", e)
    _file_server = None
    _file_server_root = None


def _is_thread_affinity_error(e: BaseException) -> bool:
    if "greenlet" in type(e).__name__.lower():
        return True
    return any(m in str(e) for m in _AFFINITY_MARKERS)


def _reset_state() -> None:
    global _playwright, _browser, _page, _raf_is_paused, _browser_gen, _nav_blocked
    _playwright = None
    _browser = None
    _page = None
    _raf_is_paused = False
    _nav_blocked = ""
    with _idle_lock:
        _browser_gen += 1


def _cleanup_failed_launch() -> None:
    global _playwright, _browser
    try:
        if _browser is not None:
            try:
                _browser.close()
            except _pw_exc() as _br_err:
                logger.debug("[browser] browser.close() after failed launch: %s", _br_err)
        if _playwright is not None:
            try:
                _playwright.stop()
            except _pw_exc() as _pw_err:
                logger.debug("[browser] playwright.stop() after failed launch: %s", _pw_err)
    finally:
        _reset_state()


def _retire_stalled_executor(expected_exec=None) -> None:
    """Replace the single-worker executor after a hard timeout so subsequent calls never queue behind a stuck thread."""
    global _BROWSER_EXECUTOR
    with _idle_lock:
        if expected_exec is not None and _BROWSER_EXECUTOR is not expected_exec:
            return
        old = _BROWSER_EXECUTOR
        _BROWSER_EXECUTOR = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="hivemind-browser"
        )
    try:
        old.shutdown(wait=False, cancel_futures=True)
    except (RuntimeError, OSError) as _ex_err:
        logger.debug("[browser] stalled executor shutdown: %s", _ex_err)
    _cancel_idle_timer()
    _stop_file_server()
    _reset_state()


def _apply_route_guard(route) -> None:
    """Enforce URL/SSRF guard on every intercepted browser request, failing closed."""
    req, page = route.request, False
    try:
        # A local page may load libraries, fonts or an embedded frame from the
        # internet; leaving for a page there needs the switch.
        page = req.is_navigation_request() and req.frame.parent_frame is None
        blocked = _guard_browser_url(req.url, page=page)
    except _pw_exc() as _guard_err:
        logger.warning("[browser] route guard failed closed: %s", _guard_err)
        blocked = "route guard error"
    if blocked and page:   # "aborted": the page that is open stays, and says why nothing happened
        global _nav_blocked
        _nav_blocked = f"opening {req.url[:200]} was blocked: {blocked}"
        _pageerrors.append(_nav_blocked)
        route.abort("aborted")
    elif blocked:
        route.abort()
    else:
        route.continue_()


def _guard_every_hop(session, main_frame: str, event: dict) -> None:
    """The route guard sees only the first address of a redirect. The browser
    asks here before each request it sends, for frames, workers and scripts too."""
    global _nav_blocked
    url = str(event["request"]["url"])
    is_main = event.get("resourceType") == "Document" and event.get("frameId") == main_frame
    try:
        blocked = _guard_browser_url(url, page=is_main)
    except _pw_exc() as _guard_err:
        logger.warning("[browser] hop guard failed closed: %s", _guard_err)
        blocked = "guard error"
    try:
        if blocked:
            msg = f"opening {url[:200]} was blocked: {blocked}"
            _pageerrors.append(msg)
            if is_main:
                _nav_blocked = msg
            session.send("Fetch.failRequest", {"requestId": event["requestId"], "errorReason": "Aborted"})
        else:
            session.send("Fetch.continueRequest", {"requestId": event["requestId"]})
    except _pw_exc() as _gone:      # the page or the browser closed meanwhile
        logger.debug("[browser] a waiting request is gone: %s", _gone)


def _unreachable_hosts() -> str:
    """The closed addresses once more, as a rule for Chromium itself: it asks no
    guard before it opens a WebSocket. A name that only DNS leads to the private
    network is not known here."""
    closed = [f"{host}:{port}" for port in sorted(_internal_loopback_ports())
              for host in ("localhost", "*.localhost", "localhost.", "*.localhost.", "127.*.*.*", "[::1]")]
    closed += ["10.*.*.*", "192.168.*.*", "169.254.*.*", "0.0.0.0", "[::]", "[fc*", "[fd*", "[fe80:*", "[::ffff:*",
               *(f"172.{n}.*.*" for n in range(16, 32)), *(f"100.{n}.*.*" for n in range(64, 128))]
    return "--host-resolver-rules=" + ", ".join(f"MAP {host} ~NOTFOUND" for host in closed)


def _close_unexpected_popup(popup) -> None:
    if popup is None or popup is _page:
        return
    try:
        popup.close()
    except _pw_exc():
        pass


def _ensure_page():
    global _playwright, _browser, _page, _console_msgs, _pageerrors, _nav_blocked
    if _page is not None:
        _alive = True
        try:
            _is_closed_fn = getattr(_page, "is_closed", None)
            if callable(_is_closed_fn) and _is_closed_fn():
                _alive = False
            elif _browser is not None:
                _is_conn_fn = getattr(_browser, "is_connected", None)
                if callable(_is_conn_fn) and not _is_conn_fn():
                    _alive = False
        except _pw_exc():
            _alive = False
        if _alive:
            return _page
        _cleanup_failed_launch()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RuntimeError(
            "Playwright is not installed. Install: "
            "pip install playwright && playwright install chromium"
        )
    _playwright = sync_playwright().start()
    _chromium_cpu_args = [
        "--disable-gpu",
        "--disable-gpu-compositing",
        "--mute-audio",
        "--disable-dev-shm-usage",
        _unreachable_hosts(),
    ]
    try:
        _browser = _playwright.chromium.launch(headless=True, args=_chromium_cpu_args)
    except Exception as _launch_err:  # browser build/launch failures
        # BROWSER-BINARIES (2026-11-02): a requirement refresh can bump
        # playwright past the installed browser build ("Executable doesn't
        # exist ... chromium_headless_shell-1248"). Try the full browser
        # first (it ships with the same build), then say exactly what to run.
        _msg = str(_launch_err)
        if "Executable doesn't exist" not in _msg:
            _cleanup_failed_launch()
            raise
        try:
            _browser = _playwright.chromium.launch(
                headless=True, channel="chromium", args=_chromium_cpu_args)
        except Exception:            # the fallback failed too - explain it
            _cleanup_failed_launch()
            _py_hint = ".venv\\Scripts\\python.exe" if sys.platform == "win32" else ".venv/bin/python"
            raise RuntimeError(
                "The Playwright browser build does not match the installed "
                "playwright package. Fix once with: "
                + f"{_py_hint} -m playwright install chromium "
                + f"(original error: {_msg.splitlines()[0][:160]})"
            ) from None
    _page_ok = False
    try:
        _page = _browser.new_page()
        _page.add_init_script(_RAF_PAUSE_INIT_SCRIPT)
        _console_msgs = []
        _pageerrors = []
        _nav_blocked = ""
        _page.on("console", lambda m: _console_msgs.append(f"[{m.type}] {m.text}"))
        _page.on("pageerror", lambda e: _pageerrors.append(str(e)))

        _ctx = _page.context
        _ctx.route("**/*", _apply_route_guard)
        _ctx.on("page", _close_unexpected_popup)
        _hops = _browser.new_browser_cdp_session()
        _page_cdp = _ctx.new_cdp_session(_page)
        try:
            _tree = _page_cdp.send("Page.getFrameTree")
        finally:
            try:
                _page_cdp.detach()
            except _pw_exc():
                pass
        _main_frame = _tree["frameTree"]["frame"]["id"]
        _hops.on("Fetch.requestPaused", lambda event: _guard_every_hop(_hops, _main_frame, event))
        _hops.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
        _page_ok = True
    finally:
        if not _page_ok:
            _cleanup_failed_launch()
    return _page


def _snapshot(page) -> str:
    try:
        text = page.inner_text("body")
    except _pw_exc():
        text = ""
    out = (text or "").strip()
    if len(out) > _SNAPSHOT_MAX_CHARS:
        out = out[:_SNAPSHOT_MAX_CHARS] + "\n… [truncated]"
    if _console_msgs:
        out += "\n\n[JS-Console]\n" + "\n".join(_console_msgs[-20:])
    if _pageerrors:
        out += "\n\n[JS-Errors]\n" + "\n".join(_pageerrors[-10:])
    return out or "(empty page)"


def _leave_blocked(page) -> str:
    """A redirect can lead to an internet page that is switched off, and the
    switch can change. Such a page is closed before anything is read from it."""
    url = str(getattr(page, "url", ""))
    if not url.startswith(("http://", "https://")):
        return ""
    err = _guard_browser_url(url, page=True)
    if not err:
        return ""
    page.goto("about:blank")
    _console_msgs.clear()
    _pageerrors.clear()
    return f"[browser error] the page led to {url[:200]}, which was closed: {err}"


def _dispatch(args: dict, workspace, workspace_lock=None) -> str:
    global _browser, _playwright, _page
    action = str(args.get("action", "")).strip().lower()
    _cancel_idle_timer()

    if action == "close":
        try:
            if _browser is not None:
                _browser.close()
            if _playwright is not None:
                _playwright.stop()
        finally:
            _stop_file_server()
            _reset_state()
        return "[browser] closed"

    page = _ensure_page()
    gen = _get_browser_gen()
    was_paused = _raf_is_paused

    try:
        if was_paused and action != "navigate":
            _set_raf_paused(page, False)
        # before: the page may have gone on by itself since the last action
        if action != "navigate" and (gone := _leave_blocked(page)):
            return gone
        result = _dispatch_action(action, args, page, workspace, workspace_lock, was_paused)
        return _leave_blocked(page) or result
    finally:
        if _get_browser_gen() == gen:
            if _page is not None:
                _set_raf_paused(_page, True)
            if is_browser_open():
                _arm_idle_timer(gen)


def _dispatch_action(
    action: str,
    args: dict,
    page,
    workspace,
    workspace_lock,
    was_paused: bool,
) -> str:
    if action != "navigate" and getattr(page, "url", "") == "about:blank":
        # a new browser after an idle close, a crash or a timeout: never let a result of the empty page look real
        return ("[browser error] no page is open: the browser was just started, an earlier page and its state are "
                "gone. Call action='navigate' first.")
    if action == "navigate":
        url = str(args.get("url", "")).strip()
        if not url:
            return "[browser error] action='navigate' requires 'url'"
        _orig_url = url
        _served_via = ""
        if url.lower().startswith("file://"):
            # LOCAL-FILE-SERVE (2026-09-08): file:// inside the workspace is
            # transparently served over a loopback HTTP server, so ES modules
            # and fetch() work like on a real site. Outside -> guided reject.
            url, _ferr = _plan_file_navigation(url, workspace)
            if _ferr:
                _esc = _check_blocked_repeat(_orig_url, _ferr)
                return _esc or f"[browser error] {_ferr}"
            _served_via = url
        else:
            # S-SEC (2026-08-23/25): scheme blocklist + host guard (metadata /
            # local dev testing).
            _gerr = _guard_browser_url(url, page=True)
            if _gerr:
                _esc = _check_blocked_repeat(url, _gerr)
                return _esc or f"[browser error] {_gerr}"
        _console_msgs.clear()
        _pageerrors.clear()
        global _nav_blocked
        _nav_blocked = ""
        try:
            resp = page.goto(url, timeout=40000, wait_until="domcontentloaded")
        except _pw_exc():
            if _nav_blocked:
                _esc = _check_blocked_repeat(_orig_url, _nav_blocked)
                return _esc or f"[browser error] {_nav_blocked}"
            raise
        status = resp.status if resp else "?"
        _head = f"[browser] navigated to {_orig_url} (status {status})"
        if _served_via:
            _head += f"\n[local file served via {_served_via}]"
        return _head + "\n\n" + _snapshot(page)

    if action == "snapshot":
        return _snapshot(page)

    if action == "screenshot":
        _raw_p = str(args.get("path") or "").strip() or "screenshot.png"
        from utils.file import (
            _inline_check_workspace as _bws_check,
            _inline_resolve_path as _bws_resolve,
        )
        _ws_str = str(workspace or "").strip()
        _ws_path = Path(_ws_str) if _ws_str else Path(".")
        _out = _bws_resolve(_ws_path, _raw_p)
        if _err := _bws_check(_out, workspace_lock, "browser"):
            return _err
        try:
            _hint_path = _out.resolve().relative_to(_ws_path.resolve()).as_posix()
        except (OSError, ValueError, RuntimeError):
            _hint_path = _raw_p
        _out.parent.mkdir(parents=True, exist_ok=True)
        full = bool(args.get("full_page", False))
        if was_paused:
            try:
                page.wait_for_timeout(35)
            except _pw_exc():
                pass
        page.screenshot(path=str(_out), full_page=full)
        try:
            from tools.handlers._shared import coder_vision_truth as _cvt
            _vt = _cvt()
            if _vt is False:
                return (f"[browser] screenshot saved to {_out} "
                        "(this coder runs WITHOUT vision/mmproj - you cannot view "
                        "this image. Inspect the page via browser snapshot/evaluate "
                        "text output instead.)")
            if _vt is True:
                return f"[browser] screenshot saved to {_out} (call view_image(path='{_hint_path}') to inspect it visually)"
        except (ImportError, AttributeError, TypeError):
            pass
        return f"[browser] screenshot saved to {_out}"

    if action == "click":
        selector = str(args.get("selector", "")).strip()
        if not selector:
            return "[browser error] action='click' requires 'selector'"
        # CLICK-DELTA (2026-10-14, audit phase 7): a click used to re-send the
        # FULL page snapshot (up to 8k chars) per interaction. Send only the
        # CHANGED lines against the last snapshot (capped) — the model just
        # saw the rest; explicit action='snapshot' still returns everything.
        _before = ""
        try:
            _before = (page.inner_text("body") or "").strip()
        except _pw_exc():
            _before = ""
        page.click(selector, timeout=15000)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=5000)
        except _pw_exc() as exc:
            logger.debug("post-navigation load-state wait skipped: %s", exc)
        _after = _snapshot(page)
        _after_body = _after.split("\n\n[JS-Console]")[0].split("\n\n[JS-Errors]")[0]
        _before_lines = set(_before.splitlines())
        _changed = [ln for ln in _after_body.splitlines() if ln not in _before_lines]
        _delta = "\n".join(_changed).strip()
        if not _delta:
            return (f"[browser] clicked {selector} — page content unchanged "
                    "(call action='snapshot' for the full page if needed)" + _after[len(_after_body):])
        if len(_delta) > 2000:
            _delta = _delta[:2000] + "\n… [delta truncated — action='snapshot' for full page]"
        return f"[browser] clicked {selector} — changed content:\n{_delta}" + _after[len(_after_body):]

    if action == "type":
        selector = str(args.get("selector", "")).strip()
        text = str(args.get("text", "")).strip()
        if not selector:
            return "[browser error] action='type' requires 'selector'"
        page.fill(selector, text, timeout=15000)
        return f"[browser] typed into {selector}"

    if action == "evaluate":
        js = str(args.get("js", "")).strip()
        if not js:
            return "[browser error] action='evaluate' requires 'js'"
        result = page.evaluate(js)
        _out = "[browser] evaluate result:\n" + str(result)
        # EVALUATE-CAP (2026-10-14, audit phase 7): evaluate was the only
        # browser action with NO cap at all (only the executor's universal
        # 8k bounded it in duo mode).
        if len(_out) > _SNAPSHOT_MAX_CHARS:
            _out = _out[:_SNAPSHOT_MAX_CHARS] + "\n… [truncated]"
        return _out

    if action == "console":
        if not _console_msgs and not _pageerrors:
            return "[browser] no console messages captured"
        out = "\n".join(_console_msgs[-30:])
        if _pageerrors:
            out += "\n[JS-Errors]\n" + "\n".join(_pageerrors[-10:])
        return out

    return (
        f"[browser error] unknown action '{action}'. "
        "Valid: navigate, snapshot, screenshot, click, type, evaluate, console, close"
    )


def _dispatch_on_executor(args: dict, workspace, workspace_lock=None) -> str:


    try:
        return _dispatch(args, workspace, workspace_lock)
    except Exception as e:
        if not _is_thread_affinity_error(e):
            raise
        logger.warning(
            "[browser] thread-affinity error (%s: %.120s) - self-heal: "
            "state reset + retry on browser thread",
            type(e).__name__, e,
        )
        _reset_state()
        return _dispatch(args, workspace, workspace_lock)


async def browser_tool(args: dict, workspace, workspace_lock) -> str:
    """Inline-Tool-Handler (blocking Playwright sync API, pinned to ONE thread)."""
    loop = asyncio.get_running_loop()
    if _blocked_navigations.get(None) is None:
        _blocked_navigations.set({})
    _ctx = contextvars.copy_context()
    with _idle_lock:
        _exec = _BROWSER_EXECUTOR
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(
                _exec,
                lambda: _ctx.run(_dispatch_on_executor, args or {}, workspace, workspace_lock),
            ),
            timeout=65.0,
        )
    except asyncio.TimeoutError:
        _retire_stalled_executor(expected_exec=_exec)
        return "[browser error] browser action timed out after 65s"
    except RuntimeError as e:
        return f"[browser error] {e}"
    except Exception as e:
        return f"[browser error] {type(e).__name__}: {e}"


def close_browser(timeout: float = 15.0) -> None:
    _cancel_idle_timer()

    def _shutdown():
        try:
            if _browser is not None:
                _browser.close()
            if _playwright is not None:
                _playwright.stop()
        finally:
            _stop_file_server()
            _reset_state()

    with _idle_lock:
        _exec = _BROWSER_EXECUTOR
    try:
        _exec.submit(_shutdown).result(timeout=timeout)
    except Exception as e:
        logger.debug("[browser] shutdown error: %s", e)
        _retire_stalled_executor(expected_exec=_exec)
