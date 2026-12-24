# -*- coding: utf-8 -*-
"""LSP client: drive any installed language server over stdio (JSON-RPC).

HiveMind already *is* an MCP server; this module is a broad, generic LSP
CLIENT so the agent can use the language servers the user already has
installed (pyright, gopls, rust-analyzer, clangd, ...). There are no
per-language feature flags: for every language a server command is
auto-detected via the registry (`infra/lsp_registry.py`), overridable as a
whole through settings["lsp_servers"] (language -> command string/list).

Design rules (2026-10-31, mirroring infra/mcp_client.py where sensible):
  - one process per (workspace, language), started LAZILY on first use and
    shut down on close_all(). A dead connection (timeout, crash) is reaped
    and transparently restarted on the next request - no reload step.
  - Content-Length framing per the LSP spec, one JSON-RPC message per
    frame. A broken server must never break a run: transport/protocol
    failures raise LspError, which the tool layer renders as a tool error.
  - documents are synced full-text (didOpen/didChange/didSave/didClose) -
    full sync is accepted by every server and needs no diff machinery.
  - publishDiagnostics are stored per URI; diagnostics() waits up to
    wait_s for a FRESH publication (a per-URI generation counter closes
    the race where the server publishes between didOpen and the wait).
  - server->client requests are answered (workspace/configuration with
    nulls, client/registerCapability, window/workDoneProgress/create,
    workspace/applyEdit declined) so servers do not hang on the handshake;
    progress and other notifications are ignored.
  - shutdown is robust: shutdown request, exit notification, then
    terminate/taskkill-tree/kill - no zombie processes on Windows.

Positions are 0-based LSP-native (line/character); the tool layer converts
from 1-based editor positions.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import overload
from urllib.parse import urlparse
from urllib.request import url2pathname

from infra import lsp_registry as registry

logger = logging.getLogger("hivemind.lsp_client")

# ── workspace settings (.vscode/settings.json) ────────────────────────────
# Servers ask for their configuration via workspace/configuration; a
# rust-analyzer (for example) only enables check-on-save diagnostics when it
# sees its section. Read the workspace's .vscode/settings.json once per
# mtime and answer both the pull request and a didChangeConfiguration push
# with it. Tolerant: missing/broken file -> {}.
_WS_SETTINGS_CACHE: dict[str, tuple[tuple[float, int], dict]] = {}

# LSP-SECURITY (2026-11-03): a server (and any build script it starts) must
# not inherit the engine's secrets. Only tool discovery + toolchain homes are
# forwarded; tokens/keys/internal secrets stay in the engine process.
_LSP_ENV_ALLOW = {
    "PATH", "HOME", "USERPROFILE", "TEMP", "TMP", "SYSTEMROOT", "WINDIR",
    "COMSPEC", "PATHEXT", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "HOMEDRIVE", "HOMEPATH", "PWD",
    "SHELL", "LANG", "LC_ALL", "GOPATH", "GOROOT", "CARGO_HOME",
    "RUSTUP_HOME", "NODE_PATH", "NODE_OPTIONS",
}


def _lsp_child_env() -> dict:
    # ENV-NO-PREFIX (audit 2026-11-03): the old prefix rule forwarded every
    # RUST*/CARGO*/GO* variable, including CARGO_REGISTRY_TOKEN and GOAUTH,
    # to language servers that execute untrusted workspace code.
    env = {k: v for k, v in os.environ.items()
           if k.upper() in _LSP_ENV_ALLOW}
    if sys.platform == "win32":
        from infra.lsp_registry import windows_extra_bin_dirs
        extra = windows_extra_bin_dirs()
        if extra:
            cur = env.get("PATH", "")
            parts = [p for p in cur.split(os.pathsep) if p]
            have = {p.lower() for p in parts}
            for d in extra:
                if d.lower() not in have:
                    parts.append(d)
                    have.add(d.lower())
            env["PATH"] = os.pathsep.join(parts)
    return env


def read_workspace_settings(workspace: Path) -> dict:
    # EOD fix (lsp_tools 16b): the cache key used mtime only — two writes
    # within one mtime tick served STALE content (a broken file answered
    # with the previous good config). Size is part of the stamp now, and a
    # parse failure evicts the cached entry instead of leaving it behind.
    try:
        path = Path(workspace) / ".vscode" / "settings.json"
        if not path.is_file():
            return {}
        st = path.stat()
        stamp = (st.st_mtime, st.st_size)
        cached = _WS_SETTINGS_CACHE.get(str(path))
        if cached and cached[0] == stamp:
            return cached[1]
        import json
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            data = data if isinstance(data, dict) else {}
        except ValueError:
            _WS_SETTINGS_CACHE.pop(str(path), None)
            return {}
        if len(_WS_SETTINGS_CACHE) > 32:
            _WS_SETTINGS_CACHE.clear()   # audit R5: bounded, tiny entries
        _WS_SETTINGS_CACHE[str(path)] = (stamp, data)
        return data
    except OSError:
        return {}


def _resolve_workspace_python(workspace: Path) -> str:
    """Preferred Python executable for Python LSPs: workspace .venv > system Python > engine venv."""
    from infra.child_env import resolve_workspace_python
    py = resolve_workspace_python(workspace)
    return str(py) if py is not None else str(sys.executable or "")


def _default_server_settings(language_id: str, workspace: Path) -> dict:
    """Safe built-in LSP configuration defaults needed for accurate diagnostics.

    - python (pyright): point python.pythonPath at workspace/.venv or active
      sys.executable so packages installed via run_bash/install_package resolve.
    - css (vscode-css-language-server): enable validation (server disables
      diagnostics when workspace/configuration returns null for 'css').
    Explicit .vscode/settings.json values merge on top when opt-in forwarding is on.
    """
    lang = str(language_id or "").strip().lower()
    if lang == "python":
        py = _resolve_workspace_python(workspace)
        return {"python": {"pythonPath": py}} if py else {}
    if lang == "css":
        return {"css": {"validate": True}, "scss": {"validate": True}, "less": {"validate": True}}
    return {}


def _deep_merge_cfg(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_cfg(out[k], v)
        else:
            out[k] = v
    return out


def _lookup_section(settings: dict, section) -> object:
    """Resolve a dotted workspace/configuration section ("a.b" -> a.b)."""
    if not isinstance(settings, dict):
        return None
    if not section:
        return settings
    node: object = settings
    for part in str(section).split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None
    return node

INIT_TIMEOUT_S = 20.0        # initialize handshake cap (a hung server must not hold a run)
DEFAULT_TIMEOUT_S = 30.0     # per-request cap unless settings say otherwise
SHUTDOWN_TIMEOUT_S = 3.0     # shutdown request / final exit grace
KILL_WAIT_S = 5.0            # wait for a cooperative exit after terminate
KILL_WAIT_HARD_S = 3.0       # wait after kill
MAX_MESSAGE_BYTES = 16 * 1024 * 1024   # one frame; a source file result is far below this
STDERR_KEEP = 4000           # stderr tail kept for error messages (see mcp_client)
MAX_DOC_CHARS = 4_000_000    # full-text sync cap: refuse absurd files instead of ballooning RAM
DIAG_POLL_S = 0.05           # diagnostics wait poll interval
SETTLE_S = 15.0              # a server that has just started gets this long to read the project
DEFAULT_IDLE_TIMEOUT_S = 600  # close a language server after this idle time (0 = off)
REAPER_SWEEP_S = 60          # reaper check interval

# Declared client capabilities (2026-10-31): exactly what this client
# actually implements - full-sync text sync, the feature requests below,
# workspace/configuration + workspaceFolders, and workspace symbols.
# positionEncodings pins the LSP default (UTF-16 code units), so servers
# with LSP 3.17 support do not switch our offsets to UTF-8 bytes.
CLIENT_CAPABILITIES: dict = {
    "textDocument": {
        "synchronization": {"dynamicRegistration": False, "didSave": True,
                            "willSave": False, "willSaveWaitUntil": False},
        "publishDiagnostics": {"relatedInformation": True,
                               "versionSupport": True,
                               "codeDescriptionSupport": False,
                               "dataSupport": False},
        "hover": {"contentFormat": ["markdown", "plaintext"]},
        "definition": {"linkSupport": True},
        "references": {},
        "documentSymbol": {"symbolKind": {"valueSet": list(range(1, 27))},
                           "hierarchicalDocumentSymbolSupport": True},
        "rename": {"prepareProvider": False, "honorsChangeAnnotations": False},
        "codeAction": {"isPreferredSupport": True,
                       "codeActionLiteralSupport": {"codeActionKind": {
                           "valueSet": ["", "quickfix", "refactor",
                                        "refactor.extract", "refactor.inline",
                                        "refactor.rewrite", "source",
                                        "source.organizeImports"]}}},
    },
    "workspace": {
        "configuration": True,
        "workspaceFolders": True,
        "symbol": {"dynamicRegistration": False},
        "didChangeConfiguration": {"dynamicRegistration": False},
        "didChangeWatchedFiles": {"dynamicRegistration": True},
    },
    "general": {"positionEncodings": ["utf-16"]},
}


class LspError(Exception):
    """Any LSP client failure (transport, protocol, timeout). Callers turn
    it into a tool error string."""


class LspServerError(LspError):
    """The server answered a request with a JSON-RPC error object."""

    def __init__(self, language_id: str, err: object) -> None:
        text = err.get("message") if isinstance(err, dict) else str(err)
        super().__init__(f"{language_id}: {text or 'request failed'}")
        self.code = err.get("code") if isinstance(err, dict) else None


_VERSION: str | None = None


def _client_version() -> str:
    """Engine version for clientInfo, read lazily like mcp_client does so
    it cannot drift (a hardcoded version survived two releases there)."""
    global _VERSION
    if _VERSION is None:
        try:
            from core.version import HIVEMIND_VERSION as _ver
        except (ImportError, AttributeError):
            _ver = ""
        _VERSION = str(_ver or "")
    return _VERSION


# -- URIs ---------------------------------------------------------------

def path_to_uri(path: str | Path) -> str:
    """Local path -> file URI. as_uri() produces the correct
    file:///C:/... shape for Windows drive paths (and %XX-encodes spaces,
    umlauts and friends)."""
    text = str(path)
    if text.startswith(("\\\\", "//")):
        raise ValueError(f"UNC paths are not supported: {text}")
    return Path(text).resolve().as_uri()


def uri_to_path(uri: str) -> str:
    """file URI -> local path (url2pathname knows Windows drive letters).
    Non-file schemes (untitled:, jdt:, ...) or UNC file:// URIs have no safe
    local path - they pass through unchanged."""
    parsed = urlparse(str(uri))
    if parsed.scheme != "file":
        return str(uri)
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return str(uri)
    raw = url2pathname(parsed.path)
    if raw.startswith(("\\\\", "//")):
        return str(uri)
    # Pyright encodes the drive colon ("file:///c%3A/..."), which
    # url2pathname turns into "\\c:\\...". Strip the extra separator so the
    # path is a real Windows drive path again.
    if sys.platform == "win32" and re.match(r"^[/\\][A-Za-z]:[/\\]", raw):
        raw = raw[1:]
    if raw.startswith(("\\\\", "//")):
        return str(uri)
    return raw


def canonical_uri(uri: str) -> str:
    """Canonical key for a document URI.

    Servers disagree on casing and encoding: pyright publishes
    ``file:///c%3A/Users/...`` while the client opens
    ``file:///C:/Users/...``. Both name the same file; without
    normalization the diagnostics land under a key nobody reads.
    Non-file schemes, UNC hosts, and unresolvable paths are returned unchanged."""
    text = str(uri or "")
    parsed = urlparse(text)
    if parsed.scheme != "file":
        return text
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return text
    try:
        raw = uri_to_path(text)
        if raw.startswith(("\\\\", "//")) or raw == text:
            return text
        path = Path(raw)
        if not path.is_absolute():
            return text
        return path_to_uri(path)
    except (OSError, ValueError):
        return text


# URI keys in LSP result objects -> the local-path key we return instead.
_URI_KEYS = {"uri": "path", "targetUri": "targetPath"}


@overload
def _decode_uris(obj: dict) -> dict: ...
@overload
def _decode_uris(obj: list) -> list: ...
@overload
def _decode_uris(obj: object) -> object: ...


def _decode_uris(obj):
    """Recursively replace LSP uri fields with local paths, so callers never
    deal with file:///C:/... strings (2026-10-31: definition, references,
    symbols and code actions all carry them; ranges stay untouched)."""
    if isinstance(obj, list):
        return [_decode_uris(x) for x in obj]
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if key in _URI_KEYS and isinstance(value, str):
                out[_URI_KEYS[key]] = uri_to_path(value)
            else:
                out[key] = _decode_uris(value)
        return out
    return obj


def _decode_workspace_edit(edit: dict) -> dict:
    """Decode a rename WorkspaceEdit: the keys of `changes` are document
    URIs (not values), so they need their own pass; documentChanges entries
    carry the uri as a value and are covered by _decode_uris."""
    if not isinstance(edit, dict):
        return edit
    out = _decode_uris(edit)
    changes = out.get("changes")
    if isinstance(changes, dict):
        out["changes"] = {uri_to_path(k): v for k, v in changes.items()}
    return out


def _content_length(header: bytes) -> int | None:
    """Parse Content-Length out of a frame header block (case-insensitive,
    multiple headers tolerated - servers send Content-Type too)."""
    for line in header.split(b"\r\n"):
        if not line:
            continue
        name, _sep, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            try:
                return int(value.strip())
            except ValueError:
                return None
    return None


class _LspConnection:
    """One language server process: framing, dispatch, document state."""

    def __init__(self, language_id: str, argv: list[str], workspace: Path,
                 timeout_s: float) -> None:
        self.language_id = language_id
        self.argv = argv
        self.workspace = workspace
        self.timeout_s = timeout_s
        self.loop = asyncio.get_running_loop()
        self._proc: asyncio.subprocess.Process | None = None
        # per-client lifecycle lock: one request at a time, start/close
        # excluded by the manager's lifecycle lock
        self._lock = asyncio.Lock()
        self._stdin_lock = asyncio.Lock()
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._answer_tasks: set[asyncio.Task] = set()
        self._reader_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._stderr_tail = ""
        # publishDiagnostics per URI + a per-URI generation counter so a
        # wait can tell "fresh publication for THIS document" from noise
        self.diagnostics: dict[str, list[dict]] = {}
        self._diag_gen: dict[str, int] = {}
        # Document version the publication was computed for (None when the
        # server does not send one). Lets collect_diagnostics ignore a
        # delayed publication for the pre-didChange text.
        self._diag_version: dict[str, int | None] = {}
        # Last non-empty publication + its generation. rust-analyzer sends
        # the native result and then a version-less empty "clear" before the
        # cargo-check result; keeping the fresh non-empty result prevents the
        # clear from erasing the only actionable finding.
        self._diag_last_nonempty: dict[str, list[dict]] = {}
        self._diag_last_nonempty_gen: dict[str, int] = {}
        self.open_docs: dict[str, int] = {}   # uri -> sync version
        self._doc_text: dict[str, str] = {}
        self.init_params: dict = {}
        self.server_capabilities: dict = {}
        self._pull_unsupported: bool = False
        # .vscode/settings.json content, set by the manager before start()
        self.config_settings: dict = {}
        self.dead = False
        self.started_at = 0.0   # set when the handshake is done, see settle()
        self.last_error = ""

    # -- process -------------------------------------------------------
    async def start(self) -> None:
        # CMD-SHIM (2026-11-02): npm installs language servers as .cmd shims on
        # Windows ("typescript-language-server.CMD"). CreateProcess cannot run
        # those directly - the old code failed with OSError 193 and reported
        # "server not found" for a server that was installed and on PATH.
        _argv = list(self.argv)
        if (sys.platform == "win32" and _argv
                and str(_argv[0]).lower().endswith((".cmd", ".bat"))):
            _argv = registry._wrap_windows_shell(_argv)
        try:
            if sys.platform == "win32" and registry._is_cmd_wrapped(_argv):
                if any(c in "\x00\n\r" for tok in _argv[3:] for c in str(tok)):
                    raise ValueError("LSP command token contains NUL or newline characters")
                self._proc = await asyncio.create_subprocess_shell(
                    " ".join(_argv[3:]),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=str(self.workspace) if self.workspace.is_dir() else None,
                    env=_lsp_child_env(),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                self._proc = await asyncio.create_subprocess_exec(
                    *_argv,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=str(self.workspace) if self.workspace.is_dir() else None,
                    env=_lsp_child_env(),
                    # POSIX: own process group so the whole tree can be signalled.
                    # Windows: no console window (the engine often runs under
                    # pythonw); the tree kill itself happens in _kill().
                    start_new_session=(sys.platform != "win32"),
                    creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                                   if sys.platform == "win32" else 0),
                )
        except (OSError, ValueError) as exc:
            raise LspError(f"could not start {self.language_id} server "
                           f"({' '.join(self.argv)}): {exc}") from exc
        self._reader_task = asyncio.create_task(self._read_loop())
        self._stderr_task = asyncio.create_task(self._drain_stderr())
        try:
            await self._initialize()
        except (LspError, asyncio.CancelledError, asyncio.TimeoutError, OSError, RuntimeError) as exc:
            await self.close()
            if isinstance(exc, (LspError, asyncio.TimeoutError, OSError)):
                raise LspError(f"initializing {self.language_id} server failed: "
                               f"{exc}") from exc
            raise

    async def _initialize(self) -> None:
        root_uri = path_to_uri(self.workspace)
        self.init_params = {
            "processId": os.getpid(),
            "clientInfo": {"name": "hivemind", "version": _client_version()},
            "rootUri": root_uri,
            # deprecated since LSP 3.0, old servers still read it
            "rootPath": str(self.workspace),
            "workspaceFolders": [{"uri": root_uri,
                                  "name": self.workspace.name}],
            "initializationOptions": {},
            "capabilities": CLIENT_CAPABILITIES,
        }
        # the configured timeout wins, so a hung server cannot hold the
        # full 20 s default (same rule as the MCP handshake)
        limit = (self.timeout_s if self.timeout_s > DEFAULT_TIMEOUT_S
                 else max(5.0, min(INIT_TIMEOUT_S, self.timeout_s)))
        result = await self.request("initialize", self.init_params,
                                    timeout=limit)
        caps = result.get("capabilities") if isinstance(result, dict) else None
        self.server_capabilities = caps if isinstance(caps, dict) else {}
        await self.notify("initialized")
        self.started_at = self.loop.time()
        if self.config_settings:
            # Push the workspace settings so servers that do not use the
            # configuration pull (rust-analyzer) still see their section
            # (its keys live at the top level of .vscode/settings.json).
            await self.notify("workspace/didChangeConfiguration",
                              {"settings": dict(self.config_settings)})

    async def _drain_stderr(self) -> None:
        """Keep stderr flowing (a full pipe stalls some servers) and log it
        at debug; the tail is kept for error messages."""
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                chunk = await proc.stderr.read(2048)
                if not chunk:
                    return
                text = chunk.decode("utf-8", "replace")
                self._stderr_tail = (self._stderr_tail + text)[-STDERR_KEEP:]
                logger.debug("[LSP:%s] stderr: %s", self.language_id,
                             text.rstrip())
        except (asyncio.CancelledError, OSError, ValueError):
            return

    # -- json-rpc over stdio -------------------------------------------
    async def _send(self, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        frame = f"Content-Length: {len(data)}\r\n\r\n".encode("ascii") + data
        async with self._stdin_lock:
            proc = self._proc
            if proc is None or proc.stdin is None or proc.returncode is not None:
                self._die(f"{self.language_id} server is not running")
                raise LspError(f"{self.language_id} server is not running")
            try:
                # one frame = header block + JSON body, LSP Content-Length style
                proc.stdin.write(frame)
                await asyncio.wait_for(
                    proc.stdin.drain(),
                    timeout=min(float(self.timeout_s), 10.0),
                )
            except (OSError, ValueError, asyncio.TimeoutError) as exc:
                self._die(f"write to {self.language_id} server failed: {exc}")
                raise LspError(f"write to {self.language_id} server failed: "
                               f"{exc}") from exc

    async def notify(self, method: str, params: dict | None = None) -> None:
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        await self._send(payload)

    async def request(self, method: str, params: dict | None = None,
                      timeout: float | None = None):
        """One request, one matching response. Raises LspError on any
        problem; a timeout marks the connection dead and kills the process
        (a late response must not be able to confuse the next request)."""
        if self.dead:
            raise LspError(self.last_error
                           or f"{self.language_id} server is marked dead")
        limit = float(timeout or self.timeout_s)
        try:
            await asyncio.wait_for(self._lock.acquire(), timeout=limit)
        except asyncio.TimeoutError:
            raise LspError(f"{self.language_id} server is busy with another "
                           f"request (waited {limit:.1f}s)") from None
        rid = None
        try:
            proc = self._proc
            if proc is None or proc.returncode is not None:
                self._die(f"{self.language_id} server exited")
                raise LspError(f"{self.language_id} server is not running")
            self._next_id += 1
            rid = self._next_id
            fut = self.loop.create_future()
            self._pending[rid] = fut
            await self._send({"jsonrpc": "2.0", "id": rid, "method": method,
                              "params": params if params is not None else {}})
            try:
                return await asyncio.wait_for(fut, timeout=limit)
            except asyncio.TimeoutError:
                self._die(f"{self.language_id} server timed out after "
                          f"{limit:.1f}s ({method})")
                await self._kill()
                raise LspError(f"{self.language_id} server timed out after "
                               f"{limit:.1f}s ({method})") from None
        finally:
            if rid is not None:
                self._pending.pop(rid, None)
            self._lock.release()

    async def _read_loop(self) -> None:
        while True:
            msg = await self._read_message()
            if msg is None:
                # EOF or protocol garbage (already marked dead there):
                # fail pending requests NOW instead of letting them run
                # into their timeouts
                self._fail_pending()
                return
            self._dispatch(msg)

    async def _read_message(self) -> dict | None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return None
        try:
            header = await proc.stdout.readuntil(b"\r\n\r\n")
        except asyncio.IncompleteReadError:
            self._die(f"{self.language_id} server closed stdout (EOF)")
            return None                       # EOF: the server is gone
        except (asyncio.LimitOverrunError, ValueError):
            self._die(f"{self.language_id} server sent an oversized or "
                      f"malformed header block")
            return None
        except OSError:
            self._die(f"{self.language_id} server output pipe failed")
            return None
        length = _content_length(header)
        if length is None:
            self._die(f"{self.language_id} server sent a frame without "
                      f"Content-Length")
            return None
        if length < 0 or length > MAX_MESSAGE_BYTES:
            self._die(f"{self.language_id} server sent an invalid frame length "
                      f"({length} bytes)")
            return None
        try:
            body = await proc.stdout.readexactly(length)
        except (asyncio.IncompleteReadError, OSError):
            self._die(f"{self.language_id} server closed the stream "
                      f"mid-frame")
            return None
        try:
            msg = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            self._die(f"{self.language_id} server sent invalid JSON")
            return None
        if not isinstance(msg, dict):
            self._die(f"{self.language_id} server sent a non-object message")
            return None
        return msg

    def _dispatch(self, msg: dict) -> None:
        method = msg.get("method")
        if "id" in msg and method is not None:
            # server->client request: answered off the reader loop so a
            # slow answer never blocks incoming messages
            self._spawn(self._answer_server_request(msg))
        elif "id" in msg:
            self._resolve_response(msg)
        elif method == "textDocument/publishDiagnostics":
            params = msg.get("params")
            params = params if isinstance(params, dict) else {}
            uri = params.get("uri")
            diags = params.get("diagnostics")
            if isinstance(uri, str):
                uri = canonical_uri(uri)
                _ver = params.get("version")
                if isinstance(_ver, bool) or not isinstance(_ver, int):
                    _ver = None
                _prev = self._diag_version.get(uri)
                if _ver is not None and isinstance(_prev, int) and _ver < _prev:
                    # STALE-PUBLICATION (2026-10-31): a check started before
                    # the last didChange can land afterwards. Never let it
                    # overwrite the newer document's diagnostics or satisfy
                    # a freshness wait.
                    logger.debug("[LSP:%s] ignoring stale diagnostics v%s < v%s",
                                 self.language_id, _ver, _prev)
                    return
                self.diagnostics[uri] = ([d for d in diags if isinstance(d, dict)]
                                         if isinstance(diags, list) else [])
                if _ver is not None:
                    self._diag_version[uri] = _ver
                elif uri not in self._diag_version:
                    self._diag_version[uri] = None
                self._diag_gen[uri] = self._diag_gen.get(uri, 0) + 1
                if self.diagnostics[uri]:
                    self._diag_last_nonempty[uri] = list(self.diagnostics[uri])
                    self._diag_last_nonempty_gen[uri] = self._diag_gen[uri]
        # everything else ($/progress, window/logMessage, telemetry, ...)
        # is ignored by design

    def _resolve_response(self, msg: dict) -> None:
        rid = msg.get("id")
        key = None
        if isinstance(rid, bool):            # bool is an int subclass - never ours
            key = None
        elif isinstance(rid, int):
            key = rid
        elif isinstance(rid, str) and rid.strip().isdigit():
            key = int(rid.strip())           # a server echoing ids as strings
        fut = self._pending.pop(key, None) if key is not None else None
        if fut is None:
            logger.debug("[LSP:%s] dropping response for unknown id %r",
                         self.language_id, rid)
            return
        if "error" in msg:
            if not fut.done():
                fut.set_exception(LspServerError(self.language_id,
                                                  msg.get("error")))
            return
        if not fut.done():
            fut.set_result(msg.get("result"))

    async def _answer_server_request(self, msg: dict) -> None:
        """Answer the server->client requests this client supports. A null
        result is the spec-correct "no opinion" for registerCapability and
        workDoneProgress/create; configuration is answered with nulls
        matching params.items so servers get a well-formed answer without
        us inventing settings."""
        rid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params")
        params = params if isinstance(params, dict) else {}
        if method == "workspace/configuration":
            items = params.get("items")
            if isinstance(items, list):
                result = [_lookup_section(self.config_settings,
                                          (it or {}).get("section")
                                          if isinstance(it, dict) else None)
                          for it in items]
            else:
                result = None
        elif method in ("client/registerCapability",
                        "window/workDoneProgress/create"):
            result = None
        elif method == "workspace/applyEdit":
            # decline server-initiated edits: the agent owns the workspace
            result = {"applied": False,
                      "failureReason": "client does not apply "
                                       "server-initiated edits"}
        else:
            await self._try_send({"jsonrpc": "2.0", "id": rid,
                                  "error": {"code": -32601,
                                            "message": f"method not "
                                                       f"supported by the "
                                                       f"client: {method}"}})
            return
        await self._try_send({"jsonrpc": "2.0", "id": rid, "result": result})

    async def _try_send(self, payload: dict) -> None:
        try:
            await self._send(payload)
        except (LspError, OSError) as exc:
            logger.debug("[LSP:%s] answer dropped: %s", self.language_id, exc)

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._answer_tasks.add(task)
        task.add_done_callback(self._answer_tasks.discard)

    def _die(self, reason: str) -> None:
        if not self.dead:
            logger.info("[LSP] %s: %s", self.language_id, reason)
        self.dead = True
        self.last_error = reason

    def _fail_pending(self) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for fut in pending:
            if not fut.done():
                fut.set_exception(LspError(
                    self.last_error
                    or f"{self.language_id} server is gone"))

    # -- documents -----------------------------------------------------
    def has_publication(self, uri: str) -> bool:
        """True after the server published diagnostics for this URI once."""
        return self._diag_gen.get(canonical_uri(uri), 0) > 0

    def supports_pull_diagnostics(self) -> bool:
        """LSP 3.17 pull diagnostics (textDocument/diagnostic)."""
        return isinstance(self.server_capabilities.get("diagnosticProvider"),
                          dict)

    async def pull_diagnostics(self, uri: str) -> list[dict] | None:
        """Ask the server for a DocumentDiagnosticReport.

        Servers like rust-analyzer run their real check (cargo check) on this
        request, so type errors arrive even when the push channel only
        contains syntax diagnostics. None = no usable report.
        """
        result = await self.request(
            "textDocument/diagnostic",
            {"textDocument": {"uri": canonical_uri(uri)}})
        if isinstance(result, list):
            return [d for d in result if isinstance(d, dict)]
        if not isinstance(result, dict):
            return None
        if result.get("kind") == "unchanged":
            return [dict(d) for d in self.diagnostics.get(uri, [])]
        items = result.get("items")
        if isinstance(items, list):
            return [d for d in items if isinstance(d, dict)]
        return None

    def _read_doc(self, path: Path) -> str:
        max_bytes = MAX_DOC_CHARS * 4
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise LspError(f"cannot stat {path}: {exc}") from exc
        if size > max_bytes:
            raise LspError(f"{path} is over {max_bytes // (1024 * 1024)} MiB "
                           f"- too large to sync with a language server")
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except (OSError, UnicodeError) as exc:
            raise LspError(f"cannot read {path}: {exc}") from exc
        if len(text) > MAX_DOC_CHARS:
            raise LspError(f"{path} is over {MAX_DOC_CHARS // 1024} Ki chars "
                           f"- too large to sync with a language server")
        return text

    async def ensure_open(self, path: Path, uri: str | None = None,
                          language_id: str | None = None) -> tuple[str, bool]:
        """didOpen on first use, didChange (+didSave) when the file changed
        on disk since. Full sync: the change carries the whole text.
        Returns (uri, changed) - changed=True iff a sync was sent, so the
        diagnostics wait only runs after an actual open/change.

        language_id overrides the document language for TSX/JSX
        (typescriptreact/javascriptreact) while the server connection stays
        keyed by the base language from the registry."""
        if uri is None:
            uri = path_to_uri(path)
        doc_language = language_id or self.language_id
        text = self._read_doc(path)
        if uri in self.open_docs:
            if text != self._doc_text.get(uri):
                version = self.open_docs[uri] + 1
                self.open_docs[uri] = version
                self._doc_text[uri] = text
                await self.notify("textDocument/didChange", {
                    "textDocument": {"uri": uri, "version": version},
                    "contentChanges": [{"text": text}]})
                await self.notify("textDocument/didSave", {
                    "textDocument": {"uri": uri}, "text": text})
                return uri, True
            return uri, False
        self.open_docs[uri] = 1
        self._doc_text[uri] = text
        await self.notify("textDocument/didOpen", {
            "textDocument": {"uri": uri, "languageId": doc_language,
                             "version": 1, "text": text}})
        return uri, True

    async def collect_diagnostics(self, path: Path, wait_s: float,
                                  language_id: str | None = None,
                                  allow_pull: bool = True) -> list[dict]:
        """Open/refresh the document, then wait up to wait_s for a suitable
        diagnostics publication (per-URI generation counter: the publication
        may arrive between didOpen and the wait, it still counts as fresh).

        - changed document: wait for a publication NEWER than this call;
        - already open + already published: return immediately;
        - already open but NEVER published (cold server): wait too, instead
          of answering "(no diagnostics)" before analysis started. This is
          the cold-pyright case small models hit on the first tool call.

        Only a NON-EMPTY publication satisfies the wait: rust-analyzer first
        publishes an empty "clear" and fills the real result in afterwards
        (native, then cargo-check) - accepting the clear would answer
        "(no diagnostics)" while the check is still running.

        Version-aware servers: a publication for an older document version
        is discarded in _dispatch; the wait additionally requires the
        expected version, which closes the pre-didChange race.
        """
        uri = canonical_uri(path_to_uri(path))
        gen0 = self._diag_gen.get(uri, 0)
        _uri, changed = await self.ensure_open(path, uri, language_id)
        _cold = gen0 == 0
        if changed or (_cold and wait_s > 0):
            expected = self.open_docs.get(uri)
            deadline = self.loop.time() + wait_s
            while self.loop.time() < deadline:
                if (self._diag_gen.get(uri, 0) > gen0
                        and (self.diagnostics.get(uri) or self.language_id != "rust")):
                    got = self._diag_version.get(uri)
                    if got is None or expected is None or got >= expected:
                        break
                await asyncio.sleep(DIAG_POLL_S)
        if allow_pull and not self._pull_unsupported and self.supports_pull_diagnostics():
            try:
                pulled = await self.pull_diagnostics(uri)
            except LspServerError as exc:
                if exc.code == -32601:
                    self._pull_unsupported = True
                logger.debug("[LSP:%s] pull diagnostics failed: %s",
                             self.language_id, exc)
                pulled = None
            except (LspError, OSError, asyncio.TimeoutError) as exc:
                logger.debug("[LSP:%s] pull diagnostics failed: %s",
                             self.language_id, exc)
                pulled = None
            if pulled:
                # An empty pull report means "check still running" on
                # rust-analyzer; only a non-empty report is an answer.
                self.diagnostics[uri] = pulled
                self._diag_gen[uri] = self._diag_gen.get(uri, 0) + 1
                self._diag_last_nonempty[uri] = list(pulled)
                self._diag_last_nonempty_gen[uri] = self._diag_gen[uri]
                return [dict(d) for d in pulled]
        if not self.diagnostics.get(uri):
            # A later EMPTY publication (rust-analyzer's clear) must not
            # erase the fresh non-empty result from the same check cycle.
            if self._diag_last_nonempty_gen.get(uri, 0) > gen0:
                return [dict(d)
                         for d in self._diag_last_nonempty.get(uri, [])]
        return [dict(d) for d in self.diagnostics.get(uri, [])]

    async def settle(self) -> bool:
        """Wait until a server that has just started has read the project.

        Before that it answers from the open file alone: 1 reference instead
        of 241, a rename plan for one file (pyright and typescript, live
        2026-12-23). Its first diagnostics mean it is done. False: still
        reading, the answer may be incomplete. A server that never publishes
        costs the wait once and counts as done after a minute."""
        deadline = self.started_at + SETTLE_S
        while not self._diag_gen and not self.dead and self.loop.time() < deadline:
            await asyncio.sleep(DIAG_POLL_S)
        return bool(self._diag_gen) or self.loop.time() > self.started_at + 4 * SETTLE_S

    # -- shutdown ------------------------------------------------------
    async def close(self) -> None:
        """Robust shutdown: polite goodbye first (didClose, shutdown
        request, exit notification), then terminate/taskkill/kill so no
        zombie survives - on Windows via the tree kill."""
        proc = self._proc
        if proc is not None and proc.returncode is None and not self.dead:
            await self._goodbye()
        self.dead = True
        cur = asyncio.current_task()
        tasks_to_wait: list[asyncio.Task] = []
        for task in (self._reader_task, self._stderr_task, *list(self._answer_tasks)):
            if task is not None and task is not cur and not task.done():
                task.cancel()
                tasks_to_wait.append(task)
        self._reader_task = None
        self._stderr_task = None
        self._answer_tasks.clear()
        await self._kill()
        if tasks_to_wait:
            await asyncio.gather(*tasks_to_wait, return_exceptions=True)

    async def _goodbye(self) -> None:
        """LSP-polite goodbye, best effort: the kill path owns the failure
        cases, so every error here is swallowed narrowly."""
        for uri in list(self.open_docs):
            try:
                await self.notify("textDocument/didClose",
                                  {"textDocument": {"uri": uri}})
            except (LspError, OSError):
                break     # a broken pipe means the process is already gone
        self.open_docs.clear()
        self._doc_text.clear()
        try:
            await self.request("shutdown", {}, timeout=SHUTDOWN_TIMEOUT_S)
        except (LspError, asyncio.TimeoutError, OSError):
            pass
        try:
            await self.notify("exit")
        except (LspError, OSError):
            pass
        proc = self._proc
        if proc is None:
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=SHUTDOWN_TIMEOUT_S)
        except (asyncio.TimeoutError, OSError, ProcessLookupError):
            pass

    async def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            try:
                if proc.stdin is not None and not proc.stdin.is_closing():
                    proc.stdin.close()
            except (OSError, ValueError):
                pass
            if proc.returncode is None:
                # TREE-KILL first (see _kill_tree): taskkill /T on Windows,
                # killpg on POSIX, then terminate() as the direct-child fallback
                await kill_tree(proc)
                try:
                    proc.terminate()
                except (ProcessLookupError, OSError):
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=KILL_WAIT_S)
                    return
                except (asyncio.TimeoutError, ProcessLookupError, OSError):
                    pass
                await kill_tree(proc, force=True)
                try:
                    proc.kill()
                except (ProcessLookupError, OSError):
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=KILL_WAIT_HARD_S)
                except (asyncio.TimeoutError, ProcessLookupError, OSError):
                    pass
            else:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=KILL_WAIT_S)
                except (asyncio.TimeoutError, ProcessLookupError, OSError):
                    pass
        finally:
            # PROACTOR-CLOSE (2026-11-18): close subprocess pipe transports
            # before asyncio.run() tears down the loop so Windows Proactor GC
            # does not later call fileno() on an already-closed pipe.
            tr = getattr(proc, "_transport", None)
            if tr is not None:
                for fd in (0, 1, 2):
                    try:
                        ptr = tr.get_pipe_transport(fd) if hasattr(tr, "get_pipe_transport") else None
                        if ptr is not None:
                            ptr.close()
                    except (OSError, RuntimeError, ValueError):
                        pass
                try:
                    tr.close()
                except (OSError, RuntimeError, ValueError):
                    pass
            await asyncio.sleep(0)


async def kill_tree(proc, *, force: bool = False) -> None:
    """Best effort kill of the whole child process tree (delegates to infra.proc_kill)."""
    from infra.proc_kill import kill_tree as _shared_kill_tree
    await _shared_kill_tree(proc, force=force)


class LspManager:
    """Language servers for ONE workspace, started lazily per language.

    All positions are 0-based LSP-native (the tool layer converts from
    1-based). Feature methods raise LspError on transport/protocol/timeout
    failures - the tool layer renders those; only start_language() is
    exception-free (returns False) because a missing server is a normal
    state, not an error.
    """

    def __init__(self, workspace: str | Path,
                 settings: dict | None = None) -> None:
        ws = Path(str(workspace)).expanduser()
        if not ws.is_absolute():
            ws = Path.cwd() / ws
        self.workspace = ws.resolve()
        settings = settings if isinstance(settings, dict) else {}
        self._override = registry.normalize_override(
            settings.get("lsp_servers"))
        try:
            self._timeout_s = max(1.0, float(
                settings.get("lsp_client_timeout_s", DEFAULT_TIMEOUT_S)))
        except (TypeError, ValueError):
            self._timeout_s = DEFAULT_TIMEOUT_S
        # LSP-SECURITY (2026-11-03): repo-controlled .vscode/settings.json can
        # choose the command a server runs (rust-analyzer overrideCommand).
        # Forward it only when the user opts in.
        self._allow_ws_settings = bool(
            settings.get("lsp_forward_workspace_settings", False))
        self._lifecycle = asyncio.Lock()
        self._conns: dict[str, _LspConnection] = {}
        # IDLE REAPER (2026-10-31): language servers used to run until engine
        # shutdown, holding commit/RAM for hours after their last call. A
        # connection idle for lsp_idle_timeout_s is closed; the next call
        # restarts it lazily (same path as a dead connection). 0 disables.
        try:
            self._idle_timeout_s = max(0.0, float(
                settings.get("lsp_idle_timeout_s", DEFAULT_IDLE_TIMEOUT_S)))
        except (TypeError, ValueError):
            self._idle_timeout_s = DEFAULT_IDLE_TIMEOUT_S
        self._now = time.monotonic          # injectable clock for tests
        self._last_used: dict[str, float] = {}
        self._reaper_task: asyncio.Task | None = None
        # Tracked fire-and-forget tasks (audit R2/R7): GC can drop an
        # unreferenced task mid-close, and its exception would be unretrieved.
        self._bg_tasks: set[asyncio.Task] = set()
        # Restart backoff (audit P1 gap): a crashing server (bad config, OOM)
        # must not be restarted on every tool call with the full handshake.
        self._start_failed_at: dict[str, float] = {}
        self._start_backoff_s = 60.0
        self.last_workspace_complete = True   # False: the last workspace_symbols came too early, see settle()

    # -- connections ---------------------------------------------------
    async def _conn(self, language_id: str) -> _LspConnection:
        """The live connection for a language, started on first use. A dead
        connection is reaped and restarted here (lazy self-healing)."""
        async with self._lifecycle:
            self.reap_idle()   # FIRST (audit R1): a conn exactly at the idle
            # boundary is popped (and its close scheduled) here — fetching it
            # before the reap handed out a connection that was already dying.
            conn = self._conns.get(language_id)
            self._last_used[language_id] = self._now()
            if conn is not None:
                if isinstance(conn, _LspConnection):
                    _proc = conn._proc
                    _rtask = conn._reader_task
                    _alive = (
                        not conn.dead
                        and _proc is not None
                        and _proc.returncode is None
                        and (_rtask is None or not _rtask.done())
                    )
                else:
                    _alive = not conn.dead
                if _alive:
                    return conn
                self._conns.pop(language_id, None)
                self._last_used.pop(language_id, None)
                await conn.close()
            _failed_at = self._start_failed_at.get(language_id)
            if _failed_at is not None and                     (self._now() - _failed_at) < self._start_backoff_s:
                raise LspError(
                    f"{language_id} server failed to start less than "
                    f"{self._start_backoff_s:.0f}s ago - backing off instead "
                    f"of restarting on every call")
            argv = registry.resolve(language_id, self._override)
            if argv is None:
                self._start_failed_at[language_id] = self._now()
                tried = registry.candidates(language_id, self._override)
                names = ", ".join(" ".join(c) for c in tried) or "none"
                raise LspError(f"no language server found for "
                               f"'{language_id}' (tried: {names})")
            conn = _LspConnection(language_id, argv, self.workspace,
                                  self._timeout_s)
            conn.config_settings = _default_server_settings(language_id, self.workspace)
            if self._allow_ws_settings:
                conn.config_settings = _deep_merge_cfg(
                    conn.config_settings, read_workspace_settings(self.workspace))
            try:
                await conn.start()
            except LspError as exc:
                self._start_failed_at[language_id] = self._now()
                logger.info("[LSP] starting %s failed: %s", language_id, exc)
                raise
            self._start_failed_at.pop(language_id, None)
            self._conns[language_id] = conn
            self._last_used[language_id] = self._now()
            self._ensure_reaper()
            logger.info("[LSP] started %s: %s", language_id,
                        " ".join(argv))
            return conn

    def _spawn(self, coro) -> None:
        """Tracked fire-and-forget task (audit R2/R7): keep a strong
        reference and log (never raise) on unexpected completion errors."""
        try:
            task = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            return
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        def _log_exc(t: asyncio.Task) -> None:
            if not t.cancelled() and t.exception() is not None:
                logger.info("[LSP] background task failed: %s", t.exception())
        task.add_done_callback(_log_exc)

    def _ensure_reaper(self) -> None:
        if self._reaper_task is not None and not self._reaper_task.done():
            return
        if self._idle_timeout_s <= 0:
            return
        self._reaper_task = asyncio.create_task(self._reaper_loop())

    async def _reaper_loop(self) -> None:
        # Audit R3: a non-cancel exception must not kill the reaper silently —
        # log it and keep sweeping until cancelled or the conns are empty.
        while True:
            try:
                await asyncio.sleep(min(REAPER_SWEEP_S,
                                        max(5.0, self._idle_timeout_s / 4)
                                        if self._idle_timeout_s > 0
                                        else REAPER_SWEEP_S))
                self.reap_idle()
            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.info("[LSP] reaper sweep failed: %s", exc)

    def reap_idle(self, now: float | None = None) -> list[str]:
        """Close every connection idle beyond the timeout; returns languages.

        Synchronous and exception-free by design: called from _conn (the
        tool path) and from the reaper loop. Uses the injected clock so
        tests can advance time without sleeping."""
        if self._idle_timeout_s <= 0:
            return []
        now = self._now() if now is None else now
        closed: list[str] = []
        for lang, conn in list(self._conns.items()):
            last = self._last_used.get(lang, now)
            if conn.dead or (now - last) >= self._idle_timeout_s:
                if not conn.dead and getattr(conn, "_pending", None):
                    continue   # a request is in flight; do not kill mid-call
                self._conns.pop(lang, None)
                self._last_used.pop(lang, None)
                closed.append(lang)
                if not conn.dead:
                    logger.info("[LSP] idle reaper: closed %s (idle %.0fs)",
                                lang, now - last)
                if getattr(conn, "_proc", None) is not None or not conn.dead:
                    self._spawn(conn.close())
        if not self._conns and self._reaper_task is not None:
            self._reaper_task.cancel()
            self._reaper_task = None
        return closed

    async def start_language(self, language_id: str) -> bool:
        """Start (or reuse) the server for a language. False - never an
        exception - when no command was found or the server failed to
        start; a missing server is a normal state for a status tool."""
        try:
            await self._conn(str(language_id).strip().lower())
        except LspError as exc:
            logger.info("[LSP] start_language(%s) failed: %s",
                        language_id, exc)
            return False
        return True

    def available(self) -> list[dict]:
        """One row per known language: language, command, found. Never
        starts a process - the status tool can call it freely."""
        return registry.available(dict(self._override))

    def is_started(self, language_id: str) -> bool:
        """True when a live server for this language is already running."""
        conn = self._conns.get(str(language_id).strip().lower())
        return conn is not None and not conn.dead

    def broadcast_watched_change(self, paths, *, created: bool = False) -> int:
        """workspace/didChangeWatchedFiles for files HiveMind itself wrote.

        Keeps workspace-wide indexes (pyright, gopls, rust-analyzer) current
        without a real file watcher; pass created=True for newly created files
        so servers that cache directory listings (pyright) invalidate them.
        Returns conns notified."""
        change_type = 1 if created else 2
        changes = []
        for raw in (paths or []):
            try:
                p = self._resolve_path(raw)
                # Containment (audit 19a): a path outside the workspace must
                # not leak as a watched-change URI to the server.
                p.relative_to(self.workspace)
                changes.append({"uri": canonical_uri(path_to_uri(p)),
                                "type": change_type})
            except (OSError, ValueError):
                continue
        if not changes:
            return 0
        sent = 0
        for conn in list(self._conns.values()):
            if conn.dead:
                continue
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                continue
            self._spawn(conn.notify(
                "workspace/didChangeWatchedFiles", {"changes": changes}))
            sent += 1
        return sent

    def refresh_config(self, languages: tuple[str, ...] | None = None) -> int:
        """Re-apply built-in + workspace config and notify running servers.

        Used after package installs / venv creation so servers like Pyright
        re-scan site-packages without a full restart."""
        wanted = {str(x).strip().lower() for x in languages} if languages else None
        sent = 0
        for lang, conn in list(self._conns.items()):
            if conn.dead or (wanted is not None and lang not in wanted):
                continue
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                continue
            cfg = _default_server_settings(lang, self.workspace)
            if self._allow_ws_settings:
                cfg = _deep_merge_cfg(cfg, read_workspace_settings(self.workspace))
            conn.config_settings = cfg
            self._spawn(conn.notify("workspace/didChangeConfiguration",
                                    {"settings": dict(cfg)}))
            sent += 1
        return sent

    async def format(self, path, tab_size: int = 4,
                     insert_spaces: bool = True) -> list[dict] | None:
        """textDocument/formatting -> TextEdit[] (None = not offered)."""
        conn, uri = await self._open_for(path)
        if conn is None or uri is None:
            return []
        caps = conn.server_capabilities or {}
        if not (caps.get("documentFormattingProvider")
                or isinstance(caps.get("documentOnTypeFormattingProvider"), dict)
                or caps.get("documentRangeFormattingProvider")):
            return None
        result = await conn.request("textDocument/formatting", {
            "textDocument": {"uri": uri},
            "options": {"tabSize": max(1, int(tab_size)),
                        "insertSpaces": bool(insert_spaces)}})
        if result is None:
            # JSON null = the server refused because there is nothing to do
            # (rust-analyzer answers null on an already-formatted file —
            # re-audit 2026-11-01). An empty edit list, not a capability gap.
            return []
        if not isinstance(result, list):
            return None
        return [e for e in result if isinstance(e, dict)]

    def has_diagnostics(self, path) -> bool:
        """True when the server has published at least one diagnostics set
        for this document (empty set counts - the server did answer)."""
        p = self._resolve_path(path)
        lang = self._language_for(p)
        if lang is None:
            return False
        conn = self._conns.get(lang)
        if conn is None or conn.dead:
            return False
        return conn.has_publication(canonical_uri(path_to_uri(p)))

    def _resolve_path(self, path) -> Path:
        p = Path(str(path)).expanduser()
        if not p.is_absolute():
            p = self.workspace / p
        return p.resolve()

    def _language_for(self, path: Path) -> str | None:
        lang = registry.language_for_path(path)
        if lang is None:
            logger.info("[LSP] no language mapping for %s - request "
                        "answered empty", path)
        return lang

    async def _open_for(self, path) -> tuple[_LspConnection | None, str | None]:
        """Connection + open document URI for a path, or (None, None) when
        the extension has no language mapping."""
        p = self._resolve_path(path)
        lang = self._language_for(p)
        if lang is None:
            return None, None
        conn = await self._conn(lang)
        uri, _changed = await conn.ensure_open(
            p, language_id=registry.document_language_for_path(p))
        return conn, uri

    # -- features ------------------------------------------------------
    async def diagnostics(self, path, wait_s: float = 2.0,
                          allow_pull: bool = True) -> list[dict]:
        """The diagnostics for one document, waiting up to wait_s for the
        server's publication after open/change. Unknown extension -> []."""
        p = self._resolve_path(path)
        lang = self._language_for(p)
        if lang is None:
            return []
        conn = await self._conn(lang)
        return await conn.collect_diagnostics(
            p, max(0.0, float(wait_s)),
            language_id=registry.document_language_for_path(p),
            allow_pull=allow_pull)

    async def settle(self, path) -> bool:
        """See _LspConnection.settle; call it before a question that spans files."""
        conn, _uri = await self._open_for(path)
        return conn is None or await conn.settle()

    async def definition(self, path, line: int, character: int) -> list[dict]:
        conn, uri = await self._open_for(path)
        if conn is None or uri is None:
            return []
        result = await conn.request("textDocument/definition", {
            "textDocument": {"uri": uri},
            "position": {"line": int(line), "character": int(character)}})
        # LSP allows Location | Location[] | LocationLink[] | null
        if isinstance(result, dict):
            result = [result]
        if not isinstance(result, list):
            return []
        return [_decode_uris(x) for x in result if isinstance(x, dict)]

    async def references(self, path, line: int, character: int,
                         include_declaration: bool = True) -> list[dict]:
        conn, uri = await self._open_for(path)
        if conn is None or uri is None:
            return []
        result = await conn.request("textDocument/references", {
            "textDocument": {"uri": uri},
            "position": {"line": int(line), "character": int(character)},
            "context": {"includeDeclaration": bool(include_declaration)}})
        if not isinstance(result, list):
            return []
        return [_decode_uris(x) for x in result if isinstance(x, dict)]

    async def hover(self, path, line: int, character: int) -> dict | None:
        conn, uri = await self._open_for(path)
        if conn is None or uri is None:
            return None
        result = await conn.request("textDocument/hover", {
            "textDocument": {"uri": uri},
            "position": {"line": int(line), "character": int(character)}})
        return _decode_uris(result) if isinstance(result, dict) else None

    async def document_symbols(self, path) -> list[dict]:
        conn, uri = await self._open_for(path)
        if conn is None or uri is None:
            return []
        result = await conn.request("textDocument/documentSymbol", {
            "textDocument": {"uri": uri}})
        if not isinstance(result, list):
            return []
        return [_decode_uris(x) for x in result if isinstance(x, dict)]

    async def workspace_symbols(self, query: str) -> list[dict]:
        """workspace/symbol needs SOME server, not a document: prefer one
        that is already running, else start in preference order (python
        first - HiveMind's home turf - then the rest alphabetically)."""
        self.last_workspace_complete = True
        conn = await self._conn_for_workspace_query()
        if conn is None:
            return []
        while True:
            result = await conn.request("workspace/symbol",
                                        {"query": str(query or "")})
            # no document is open here, so there are no diagnostics to wait for
            if result or conn._diag_gen or conn.loop.time() > conn.started_at + SETTLE_S:
                break
            await asyncio.sleep(0.25)
        self.last_workspace_complete = bool(result) or await conn.settle()
        if not isinstance(result, list):
            return []
        return [_decode_uris(x) for x in result if isinstance(x, dict)]

    async def _conn_for_workspace_query(self) -> _LspConnection | None:
        async with self._lifecycle:
            for conn in self._conns.values():
                if not conn.dead:
                    return conn
        order = ["python"] + sorted(k for k in registry.SERVER_CANDIDATES
                                    if k != "python")
        for lang in order:
            try:
                return await self._conn(lang)
            except LspError:
                continue      # not installed - try the next language
        return None

    async def rename(self, path, line: int, character: int,
                     new_name: str) -> dict | None:
        conn, uri = await self._open_for(path)
        if conn is None or uri is None:
            return None
        result = await conn.request("textDocument/rename", {
            "textDocument": {"uri": uri},
            "position": {"line": int(line), "character": int(character)},
            "newName": str(new_name)})
        # null = the server refuses the rename (e.g. not a symbol)
        return _decode_workspace_edit(result) if isinstance(result, dict) else None

    async def code_actions(self, path, start_line: int, start_char: int,
                           end_line: int, end_char: int) -> list[dict]:
        conn, uri = await self._open_for(path)
        if conn is None or uri is None:
            return []
        # the stored diagnostics go into the context: quickfixes are
        # computed FROM the diagnostics the editor would show
        result = await conn.request("textDocument/codeAction", {
            "textDocument": {"uri": uri},
            "range": {"start": {"line": int(start_line),
                                "character": int(start_char)},
                      "end": {"line": int(end_line),
                              "character": int(end_char)}},
            "context": {"diagnostics": list(conn.diagnostics.get(uri, []))}})
        if not isinstance(result, list):
            return []
        return [_decode_uris(x) for x in result if isinstance(x, dict)]

    # -- shutdown ------------------------------------------------------
    async def close_all(self) -> None:
        """Shut every running language server down (engine exit, tests)."""
        reaper = self._reaper_task
        self._reaper_task = None
        if reaper is not None and not reaper.done():
            reaper.cancel()
        async with self._lifecycle:
            conns = list(self._conns.values())
            self._conns = {}
            self._last_used.clear()
        for conn in conns:
            try:
                await conn.close()
            except (OSError, LspError) as exc:
                logger.info("[LSP] closing %s failed: %s",
                            conn.language_id, exc)
        pending_bg = [t for t in list(self._bg_tasks) if not t.done()]
        if reaper is not None and not reaper.done():
            pending_bg.append(reaper)
        if pending_bg:
            await asyncio.gather(*pending_bg, return_exceptions=True)
