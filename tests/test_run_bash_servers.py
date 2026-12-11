# -*- coding: utf-8 -*-
"""run_bash and commands that never end by themselves.

`node serve.mjs &` used to block a run for the full 90 s: the shell was done at
once, but the server kept the output open. Real processes, no mocks.

Run: python tests/test_run_bash_servers.py
"""
from __future__ import annotations

import asyncio
import re
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests._harness import Harness  # noqa: E402
from tools import background as bg  # noqa: E402
from tools import sandbox  # noqa: E402
from tools.handlers import exec_tools as et  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

# ── 1. what counts as a server ───────────────────────────────────────────────
for cmd in ("node serve.mjs &", "node serve.mjs", "cd app && node ./src/server.js --port 1",
            "PORT=3000 node server.js", "npm run dev -- --port 3000", "npm start",
            "python -m http.server 8000", "nohup node x.js > log.txt 2>&1 &", "npx vite",
            "uvicorn main:app --reload", "python manage.py runserver", "python server.py",
            ".venv/Scripts/python.exe server.py"):
    check(f"background: {cmd}", bg.background_part(cmd) is not None)
for cmd in ("npm run build", "npx vite build", "node serve.mjs | head", "timeout 5 node serve.mjs",
            "node serve.mjs & curl localhost", 'git commit -m "fix; npm start now"', "echo hi 2>&1",
            "cat server.js", "node server.test.js", "npm install serve", "npm test && echo ok"):
    check(f"normal: {cmd}", bg.background_part(cmd) is None)


# ── 2. the real thing ────────────────────────────────────────────────────────
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _answers(port: int, wait_s: float = 45.0) -> bool:
    end = time.monotonic() + wait_s
    while True:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2):
                return True
        except (urllib.error.URLError, OSError):
            if time.monotonic() >= end:
                return False
            time.sleep(0.2)


def _gone(port: int) -> bool:
    """Windows ends a process tree shortly after the call that stops it."""
    end = time.monotonic() + 5
    while _answers(port, 0):
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)
    return True


def _run(cmd: str, ws: Path) -> tuple[str, float]:
    t0 = time.monotonic()
    out = asyncio.run(et._inline_tool_run_bash({"cmd": cmd}, ws, str(ws)))
    return out, time.monotonic() - t0


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
    ws = Path(td)
    (ws / "server.py").write_text(
        "import http.server, sys\n"
        "print('listening')\n"
        "http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])),"
        " http.server.SimpleHTTPRequestHandler).serve_forever()\n", encoding="utf-8")
    try:
        for name, suffix in (("server &", " &"), ("server without &", "")):
            port = _free_port()
            out, took = _run(f"python server.py {port}{suffix}", ws)
            m = re.search(r"handle=(\w+)", out)
            check(f"{name}: returns quickly with handle and output",
                  took < 30 and m is not None and ("listening" in out or took >= 6), f"({took:.1f}s, {out[:200]!r})")
            check(f"{name}: keeps running and its output can be read",
                  _answers(port) and m is not None and "listening" in bg.background_buffer(m.group(1)))
            again, _ = _run(f"python server.py {port}{suffix}", ws)
            check(f"{name}: the same command again gives the running server, no second one",
                  m is not None and f"handle={m.group(1)}" in again and "already running" in again
                  and len(bg.list_background()) == 1, f"({again[:200]!r})")
            check(f"{name}: can be stopped",
                  m is not None and bg.stop_background(m.group(1)) and _gone(port))

        # The first call of a session is slow to set up the job. The server
        # must not get away in that time.
        real_confine = sandbox.ToolJob.confine

        def _slow_confine(proc):
            time.sleep(1.5)
            return real_confine(proc)

        port = _free_port()
        with mock.patch.object(sandbox.ToolJob, "confine", side_effect=_slow_confine):
            out, _ = _run(f"python server.py {port}", ws)
        m = re.search(r"handle=(\w+)", out)
        check("a slow start of the job: the server still runs and can be stopped",
              m is not None and _answers(port) and bg.stop_background(m.group(1)) and _gone(port), f"({out[:200]!r})")

        if sys.platform != "win32" or et._run_bash_shell_mode() == "bash":
            port = _free_port()
            out, took = _run(f"python server.py {port} & echo done", ws)
            check("server & other: returns quickly with the output of both",
                  took < 15 and "done" in out, f"({took:.1f}s, {out[:200]!r})")
            check("server & other: the server does not survive, the model is told",
                  not _answers(port, 0) and "start_background" in out)

        out, _ = _run(f"python server.py not-a-port", ws)
        check("a server that fails at once gives the normal result",
              "handle=" not in out and "ValueError" in out and "[exit code: 1]" in out, f"({out[-200:]!r})")
        check("nothing is left in the registry", not bg.list_background(), str(bg.list_background()))
        out, took = _run("echo hello", ws)
        check("ordinary commands stay ordinary", "hello" in out and "handle=" not in out and took < 5, f"({took:.1f}s, {out!r})")
    finally:
        bg.stop_all_background()

sys.exit(h.finish("run_bash_servers"))
