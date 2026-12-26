"""Which port HiveMind's web UI uses, and who already listens on it.

Shared by start_hivemind.bat, start_hivemind.sh and run.py, so the three
always agree. Standard library only: the start scripts call it before the
dependency check.

    python tools/port_check.py [--host HOST]

Prints one line for the start script:

    free <port>                 nothing listens, start on <port>
    hivemind <port> <pid|->     a HiveMind answers there
    other <port> <pid|->        another program has <port>; <port> is now
                                the next free port to start on
    full <port> <pid|->         another program has it and no port is free

Explanations for the user go to stderr, so a script that reads stdout still
shows them. Only a HiveMind that answers its own /health is called
"hivemind": a start script may offer to stop that one, never anything else.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_PORT = 8001
FALLBACK_STEPS = 30
ROOT = Path(__file__).resolve().parent.parent
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _valid(port: object) -> int:
    """The port as int, or 0 when it is not a usable TCP port."""
    try:
        p = int(str(port).strip())
    except (TypeError, ValueError):
        return 0
    return p if 1024 <= p <= 65535 else 0


def resolve_port(root: Path = ROOT, warn=None) -> int:
    """HIVEMIND_PORT > settings.json "server_port" > 8001. A value that is
    not a port is reported and skipped instead of crashing the start."""
    env = os.environ.get("HIVEMIND_PORT", "").strip()
    if env:
        if _valid(env):
            return _valid(env)
        if warn:
            warn(f"HIVEMIND_PORT={env!r} is not a port between 1024 and 65535 - ignored.")
    try:
        with open(root / "settings.json", encoding="utf-8") as f:
            raw = json.load(f).get("server_port")
    except (OSError, ValueError, AttributeError):
        raw = None
    if raw not in (None, "", 0):
        if _valid(raw):
            return _valid(raw)
        if warn:
            warn(f'"server_port": {raw!r} in settings.json is not a port between '
                 f"1024 and 65535 - using {DEFAULT_PORT}.")
    return DEFAULT_PORT


def _loopback(host: str) -> bool:
    return host.lower() in ("127.0.0.1", "localhost", "::1", "")


def _any_host(host: str) -> bool:
    return host.lower() in ("0.0.0.0", "::", "*")


def is_port_busy(host: str, port: int) -> bool:
    """Something accepts connections on port. For loopback or wildcard hosts
    both IPv4 and IPv6 count (connect_ex to 0.0.0.0/:: fails on Windows)."""
    targets = [("127.0.0.1", socket.AF_INET), ("::1", socket.AF_INET6)] \
        if (_loopback(host) or _any_host(host)) else [(host, socket.AF_INET6 if ":" in host else socket.AF_INET)]
    for addr, family in targets:
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.settimeout(0.4)
                if s.connect_ex((addr, port)) == 0:
                    return True
        except OSError:
            continue
    return False


def is_hivemind(host: str, port: int) -> bool:
    """A HiveMind answers /health with its own fields. Anything else - a dev
    server, a hung process, a different app - is not one."""
    if _loopback(host) or _any_host(host):
        candidates = ["[::1]", "127.0.0.1"] if host.lower() in ("::1", "::") else ["127.0.0.1", "[::1]"]
    else:
        candidates = [f"[{host}]" if ":" in host else host]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for url_host in candidates:
        try:
            with opener.open(f"http://{url_host}:{port}/health", timeout=2.0) as r:
                data = json.loads((r.read(4096) or b"").decode("utf-8", "replace"))
            if isinstance(data, dict) and data.get("status") == "ok" \
                    and "version" in data and "llama_ok" in data:
                return True
        except (urllib.error.URLError, OSError, ValueError):
            continue
    return False


def find_free_port(host: str, start: int, steps: int = FALLBACK_STEPS) -> int | None:
    for p in range(start, min(start + steps, 65535) + 1):
        if not is_port_busy(host, p):
            return p
    return None


def _listener_windows(port: int) -> tuple[int, str]:
    out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=10,
                         creationflags=_NO_WINDOW).stdout
    pid = 0
    for line in out.splitlines():
        parts = line.split()
        # Proto Local Foreign State PID; the state word depends on the UI language
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[1].endswith(f":{port}") \
                and parts[2] in ("0.0.0.0:0", "[::]:0", "*:*") and parts[-1].isdigit():
            pid = int(parts[-1])
            break
    if pid <= 4:
        return 0, ""
    task = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=10, creationflags=_NO_WINDOW).stdout.strip()
    name = task.split(",", 1)[0].strip('"') if task.startswith('"') else ""
    return pid, name


def _listener_linux(port: int) -> tuple[int, str]:
    want = f"{port:04X}"
    inodes = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(table).read_text(encoding="utf-8", errors="replace").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) >= 10 and parts[3] == "0A" and parts[1].split(":")[-1].upper() == want:
                inodes.add(parts[9])
    if not inodes:
        return 0, ""
    for fd in Path("/proc").glob("[0-9]*/fd/*"):
        try:
            m = re.match(r"socket:\[(\d+)\]", os.readlink(fd))
        except OSError:
            continue
        if m and m.group(1) in inodes:
            pid = int(fd.parts[2])
            try:
                name = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
            except OSError:
                name = ""
            return pid, name
    return 0, ""  # owned by another user: the kernel hides it


def listener(port: int) -> tuple[int, str]:
    """(pid, program name) of the process listening on port, (0, "") if unknown."""
    try:
        if sys.platform == "win32":
            return _listener_windows(port)
        return _listener_linux(port)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0, ""


def own_server() -> str:
    """Address of the HiveMind that runs from this folder, "" when none does."""
    try:
        note = json.loads((ROOT / "logs" / "engine_heartbeat.json").read_text(encoding="utf-8"))
        port, pid = note["port"], note["pid"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return f"http://127.0.0.1:{port}" if listener(port)[0] == pid else ""


def check(host: str, root: Path = ROOT) -> tuple[str, int, int]:
    """(state, port, pid) as described in the module docstring."""
    note = lambda text: print(f"  [WARN] {text}", file=sys.stderr)  # noqa: E731
    port = resolve_port(root, note)
    if not is_port_busy(host, port):
        return "free", port, 0
    pid, name = listener(port)
    if is_hivemind(host, port):
        return "hivemind", port, pid
    who = f"{name} (PID {pid})" if name and pid else (f"PID {pid}" if pid else "another program")
    alt = find_free_port(host, port + 1)
    print("", file=sys.stderr)
    print(f"  [INFO] Port {port} is used by {who}, not by HiveMind.", file=sys.stderr)
    if alt is None:
        print(f"  [ERROR] Ports {port + 1}-{port + FALLBACK_STEPS} are taken too.", file=sys.stderr)
        print('         Set a free port as "server_port" in settings.json or in the',
              file=sys.stderr)
        print("         HIVEMIND_PORT environment variable, then start again.", file=sys.stderr)
        return "full", port, pid
    print(f"  [INFO] HiveMind starts on port {alt} instead. To keep one fixed port,",
          file=sys.stderr)
    print('         set "server_port" in settings.json or HIVEMIND_PORT.', file=sys.stderr)
    if name and re.search(r"python|hivemind", name, re.IGNORECASE):
        print("         If this is a HiveMind that no longer responds, close its window",
              file=sys.stderr)
        print(f"         or end PID {pid} in the task manager.", file=sys.stderr)
    return "other", alt, pid


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    ap.add_argument("--host", default=os.environ.get("HIVEMIND_HOST", "127.0.0.1").strip()
                    or "127.0.0.1")
    args = ap.parse_args(argv)
    state, port, pid = check(args.host)
    print(f"{state} {port} {pid or '-'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
