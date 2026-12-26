# -*- coding: utf-8 -*-
"""The model scripts and a HiveMind that is running at the same time.

The scripts wrote settings.json, the server never read it again and replaced
it with its own state on the next save: the assigned model and the models
folder were gone. Now a running HiveMind of the same folder gets the change.
"""
import ast
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
_TMP = Path(tempfile.mkdtemp(prefix="hm_setup_run_"))
os.environ["HIVEMIND_SESSIONS_DIR"] = str(_TMP / "sessions")
os.environ["HIVEMIND_NO_NOTIFY"] = "1"

import settings as st  # noqa: E402

st.SETTINGS_FILE = _TMP / "settings.json"
st.PRESETS_FILE = _TMP / "presets.json"

import server as srv  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from deploy import add_model as am  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tools import port_check  # noqa: E402

h = Harness(style="plain")
check = h.check
api = TestClient(srv.app, base_url="http://127.0.0.1")
NOTE = _TMP / "logs" / "engine_heartbeat.json"
port_check.ROOT = _TMP
posted: list[str] = []


class Handler(BaseHTTPRequestHandler):
    def _forward(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.command == "POST":
            posted.append(self.path)
        r = api.request(self.command, self.path, content=body, headers={"content-type": "application/json"})
        self.send_response(r.status_code)
        self.send_header("Content-Length", str(len(r.content)))
        self.end_headers()
        self.wfile.write(r.content)

    do_GET = do_POST = _forward

    def log_message(self, *a):
        pass


def disk():
    return json.loads(st.SETTINGS_FILE.read_text(encoding="utf-8"))


def start_note():
    """Let the code of run.py write down its server, without starting one."""
    ns = {"os": os, "_LOG_DIR_EARLY": str(NOTE.parent), "_T0": 0, "_heartbeat_active_runs": lambda: 0}
    for node in ast.walk(ast.parse((ROOT / "run.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.FunctionDef) and node.name in ("_should_write_heartbeat", "_heartbeat_loop"):
            exec(compile(ast.Module([node], []), "run.py", "exec"), ns)
    NOTE.parent.mkdir()
    ns["_heartbeat_loop"]()
    for _ in range(100):
        if NOTE.is_file() and NOTE.stat().st_size:
            return
        time.sleep(0.05)


def assign(role, model):
    with mock.patch.object(am, "_ask", return_value=role):
        am.assign_agent(model)


http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=http.serve_forever, daemon=True).start()
os.environ["HIVEMIND_BOUND_PORT"] = str(http.server_address[1])
start_note()

st.save_settings(json.loads(json.dumps(dict(srv.settings))))
assign("duo_coder", "new:35b")
am._persist_models_dir(_TMP / "models")
seen = api.get("/settings").json()
check("the running HiveMind uses the model at once",
      seen["agents"]["duo_coder"]["model"] == "new:35b" and seen.get("duo_coder_model") == "new:35b", seen["agents"]["duo_coder"]["model"])
api.post("/settings", json={"desktop_notifications": False})
after = disk()
check("model and folder survive the next saved setting",
      after["agents"]["duo_coder"]["model"] == "new:35b" and after["models_dir"] == str(_TMP / "models"),
      str((after["agents"]["duo_coder"]["model"], after["models_dir"])))

mine = NOTE.read_text(encoding="utf-8")
NOTE.write_text(json.dumps({**json.loads(mine), "pid": os.getpid() + 1}), encoding="utf-8")
posted.clear()
assign("judge", "other:1b")
check("a HiveMind of another folder is left alone, the file gets the change",
      not posted and disk()["agents"]["judge"]["model"] == "other:1b", str(posted))
NOTE.write_text(mine, encoding="utf-8")
http.shutdown()
http.server_close()
assign("critic", "third:1b")
s = disk()
check("nothing runs: the file gets the change",
      s["agents"]["critic"]["model"] == "third:1b" and s["agents_user_model_choice"]["critic"] == "third:1b"
      and "critic" in s["automap_excluded"])

sys.exit(h.finish("setup_while_running"))
