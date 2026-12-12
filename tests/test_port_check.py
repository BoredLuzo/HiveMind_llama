"""tools/port_check.py: which port the UI takes and who may be stopped.

Live (2026-12-11): any program on port 8001 made the start scripts claim
"HiveMind is already running", and the start was refused, although run.py
could have used the next free port. Now one shared check decides for both
scripts and run.py. These cases use real sockets on free ports: a fake
HiveMind, an unrelated HTTP server, a server that only looks similar.
"""
import http.server
import json
import os
import socket
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402
from tools import port_check as pc  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(health: dict | None) -> http.server.HTTPServer:
    """An HTTP server on a free port; /health answers `health` as JSON."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if health is not None and self.path == "/health":
                body = json.dumps(health).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", _free_port()), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _root_with(settings: object | None) -> Path:
    root = Path(tempfile.mkdtemp(prefix="hm_port_"))
    if settings is not None:
        (root / "settings.json").write_text(
            settings if isinstance(settings, str) else json.dumps(settings), encoding="utf-8")
    return root


def main():
    os.environ.pop("HIVEMIND_PORT", None)

    # -- which port --------------------------------------------------------
    check("no settings: 8001", pc.resolve_port(_root_with(None)) == 8001)
    check("server_port from settings.json", pc.resolve_port(_root_with({"server_port": 8123})) == 8123)
    warned = []
    check("a broken settings.json does not stop the start",
          pc.resolve_port(_root_with("{not json"), warned.append) == 8001)
    for bad in ("abc", 99999, 80, -1):
        warned.clear()
        got = pc.resolve_port(_root_with({"server_port": bad}), warned.append)
        check(f"server_port {bad!r} is reported and replaced by 8001", got == 8001 and warned,
              f" got={got}")
    os.environ["HIVEMIND_PORT"] = "8200"
    check("HIVEMIND_PORT wins over settings.json",
          pc.resolve_port(_root_with({"server_port": 8123})) == 8200)
    os.environ["HIVEMIND_PORT"] = "nope"
    warned.clear()
    check("an invalid HIVEMIND_PORT is reported, settings.json applies",
          pc.resolve_port(_root_with({"server_port": 8123}), warned.append) == 8123 and warned)
    os.environ.pop("HIVEMIND_PORT", None)

    # -- who is there ------------------------------------------------------
    free = _free_port()
    state, port, _ = pc.check("127.0.0.1", _root_with({"server_port": free}))
    check("a free port is used as it is", (state, port) == ("free", free))

    hive = _serve({"status": "ok", "version": "9.9.9", "llama_ok": False, "model_count": 0})
    state, port, pid = pc.check("127.0.0.1", _root_with({"server_port": hive.server_port}))
    check("a running HiveMind is recognised, with its process", state == "hivemind"
          and port == hive.server_port and pid == os.getpid(), f" {state} {port} {pid}")

    for label, health in (("an unrelated web server", None),
                          ("a server whose /health only looks similar", {"status": "ok"})):
        srv = _serve(health)
        state, port, _ = pc.check("127.0.0.1", _root_with({"server_port": srv.server_port}))
        check(f"{label} is not HiveMind: start on the next free port",
              state == "other" and port > srv.server_port and not pc.is_port_busy("127.0.0.1", port),
              f" {state} {port}")
        srv.shutdown()

    srv = _serve(None)
    real_find = pc.find_free_port
    pc.find_free_port = lambda host, start, steps=pc.FALLBACK_STEPS: None
    try:
        state, _, _ = pc.check("127.0.0.1", _root_with({"server_port": srv.server_port}))
    finally:
        pc.find_free_port = real_find
        srv.shutdown()
    check("no free port at all: the start stops with a reason", state == "full")
    hive.shutdown()

    return h.finish("port_check")


if __name__ == "__main__":
    sys.exit(main())
