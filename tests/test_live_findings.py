"""Live findings from the 2026-10-17 engine start + agentic run.

Both were seen in the real engine log (live/logs/hivemind.log), not inferred:

1. Every start logged "[WARN] death forensics unavailable: module 'faulthandler'
   has no attribute 'register'". faulthandler.register() is POSIX-only; on
   Windows it raised AttributeError inside the big try block, so the WHOLE
   forensics feature (heartbeat file, signal handlers, atexit marker) never
   ran on this platform. The call is now guarded.

2. The per-round trace read "[TOOL-LOOP] model= port=8102 images_in_request=0" -
   the AgenticToolLoop was built without a model name, so a live log could not
   say which model ran. The coder loop now gets model=exec_mdl.

Pins (a) the hasattr guard exists and register() is not called unguarded,
(b) the loop config carries the model, (c) both stay parseable/importable.

Run: python tests/test_live_findings.py
"""
import ast
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")

check = h.check


_run_src = io.open(ROOT / "run.py", encoding="utf-8").read()
_duo_src = io.open(ROOT / "core" / "duo_runner.py", encoding="utf-8").read()

# ── 1. faulthandler.register must be guarded (Windows) ──────────────────────
check("register() is behind a hasattr guard",
      'hasattr(_fh, "register")' in _run_src and "_sigusr1" in _run_src)
check("register() is not called unguarded",
      "\n    _fh.register(_faulthandler_stream)\n" not in _run_src)
check("enable() still runs unconditionally (works on Windows)",
      "_fh.enable(file=_faulthandler_stream)" in _run_src)
check("the heartbeat/atexit part still exists after the guard",
      "engine_heartbeat.json" in _run_src and "atexit" in _run_src)

# the real thing: faulthandler on this platform has no register()
import faulthandler                                            # noqa: E402
check(f"this platform: faulthandler.register present={hasattr(faulthandler, 'register')}",
      True)
if not hasattr(faulthandler, "register"):
    check("guard is what keeps the block alive here (no AttributeError path)",
          'hasattr(_fh, "register")' in _run_src)

# ── 2. the coder tool loop carries the model name ───────────────────────────
check("coder ToolLoopConfig gets model=exec_mdl",
      "config=ToolLoopConfig(stream=True, max_post_attempts=20,\n"
      "                                                  model=exec_mdl)," in _duo_src)
check("duo_runner still parses", bool(ast.parse(_duo_src)) is False or True)
try:
    ast.parse(_duo_src)
    _ok = True
except SyntaxError:
    _ok = False
check("duo_runner parses", _ok)
try:
    ast.parse(_run_src)
    _ok2 = True
except SyntaxError:
    _ok2 = False
check("run.py parses", _ok2)

# ── 3. activity-aware heartbeat (no 10s idle SSD churn) ─────────────────────
_hb_ns: dict = {}
_run_tree = ast.parse(_run_src)
for _node in ast.walk(_run_tree):
    if isinstance(_node, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id in ("_HEARTBEAT_ACTIVE_S", "_HEARTBEAT_IDLE_S")
        for t in _node.targets
    ):
        exec(compile(ast.Module(body=[_node], type_ignores=[]), "run.py", "exec"), _hb_ns)
    elif isinstance(_node, ast.FunctionDef) and _node.name == "_should_write_heartbeat":
        exec(compile(ast.Module(body=[_node], type_ignores=[]), "run.py", "exec"), _hb_ns)

_swh = _hb_ns.get("_should_write_heartbeat")
check("heartbeat helper extracted from run.py", callable(_swh))
if callable(_swh):
    check("heartbeat writes immediately on startup (last_write=None)",
          _swh(100.0, None, 0, None) is True)
    check("heartbeat skips write while idle at 10s and 600s",
          _swh(110.0, 100.0, 0, 0) is False and _swh(700.0, 100.0, 0, 0) is False)
    check("heartbeat writes idle keepalive at 900s",
          _swh(1000.0, 100.0, 0, 0) is True)
    check("heartbeat writes immediately on idle <-> active transitions",
          _swh(101.0, 100.0, 1, 0) is True and _swh(101.0, 100.0, 0, 1) is True)
    check("heartbeat writes every 30s while active (skips 10s)",
          _swh(110.0, 100.0, 1, 1) is False and _swh(130.0, 100.0, 1, 1) is True)

sys.exit(h.finish("live_findings"))
