# -*- coding: utf-8 -*-
"""Fixes from an outside review (2026-12-13), each checked by what it does.

  - a thinking loop is found in any script, real text is not taken for one
  - a custom effort number waits as long as the level it is closest to
  - decider "auto" looks at the configured decider model at every caller
  - the build number comes from the engine's folders, never a user name
  - a tool result with many diffs stays bounded and closes its fence
  - a start that printed a crash waits for the exit instead of "running"
  - a held process that cannot be resumed is ended (Windows)
  - a server on 0.0.0.0 counts as a busy port
  - update.sh keeps the folder the sudo re-run passes on
"""
import random
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

# ── 1. loops in any script ───────────────────────────────────────────────────
from utils.tool import near_repeat_loop, text_has_loop  # noqa: E402

# a looping model in Chinese: varied sentences, no line repeats word for word
_ZH = ["等等，分数不对。", "让我先检查一下网格。", "其实我应该修复食物。", "我需要更新速度。", "嗯。",
       "让我再看看计时器。", "不对，菜单有问题。"]
ZH_LOOP = "".join(_ZH[(i * 5) % 7] for i in range(900))
check("a varied Chinese thinking loop is found", near_repeat_loop(ZH_LOOP) and text_has_loop(ZH_LOOP))
JA_LOOP = "".join(["待って、スコアが違う。", "まずグリッドを確認しよう。", "やはり食べ物を直すべきだ。",
                   "速度を更新する必要がある。"][(i * 3) % 4] for i in range(700))
check("a varied Japanese thinking loop is found", near_repeat_loop(JA_LOOP))
_DE = ["Moment, die Größe stimmt nicht. ", "Ich prüfe zuerst das Gitter. ",
       "Eigentlich sollte ich das Essen ändern. ", "Hmm. "]
DE_LOOP = "".join(_DE[(i * 3) % 4] for i in range(500))
check("a varied loop with umlauts is found", near_repeat_loop(DE_LOOP))

# real Chinese prose uses hundreds of characters: varied, not a loop
_rng = random.Random(7)
_POOL = [chr(c) for c in range(0x4E00, 0x4E00 + 900)]
ZH_TEXT = "".join("".join(_rng.choice(_POOL) for _ in range(_rng.randint(8, 20))) + "。"
                  for _ in range(400))
check("varied Chinese text is no loop", not near_repeat_loop(ZH_TEXT) and not text_has_loop(ZH_TEXT))

# identifiers stay whole: generated JSON with numbered keys is no loop
_JSON = "".join(f'{{"item_{i}": {{"value_{i % 7}": {i * 3}, "kind": "entry_{i % 5}"}}}},\n'
                for i in range(260))
check("repetitive JSON with numbered keys is no loop", not near_repeat_loop(_JSON[-5000:]))

# every real file of this project: not one window counts as a loop
_skip = {".git", "node_modules", ".venv", "venv", "site-packages", "__pycache__", "sessions"}
_bad = []
for _p in ROOT.rglob("*"):
    if _p.suffix not in (".py", ".js", ".css", ".html", ".md") or _skip & set(_p.parts) or not _p.is_file():
        continue
    try:
        _t = _p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        continue
    for _end in range(4096, len(_t) + 1, 2048):
        if near_repeat_loop(_t[_end - 4096:_end]):
            _bad.append(f"{_p.relative_to(ROOT)}@{_end}")
            break
check("no window of a real project file is taken for a loop", not _bad, ", ".join(_bad[:5]))

# ── 2. a custom effort number waits like its level ───────────────────────────
from core import state as _st  # noqa: E402
from core.duo_helpers import _resolve_duo_run_timeout_seconds as _run_timeout  # noqa: E402


def _timeout_for(effort) -> float:
    with mock.patch.object(_st, "settings", {"reasoning_effort": effort, "duo_run_timeout_seconds": 420}):
        return _run_timeout("balanced")


check("max waits an hour, high half of it, medium 15 min",
      (_timeout_for("max"), _timeout_for("high"), _timeout_for("medium")) == (3600.0, 1800.0, 900.0))
check("a number waits like the closest level (0.95 / 0.85 / 0.5)",
      (_timeout_for("0.95"), _timeout_for("0.85"), _timeout_for("0.5")) == (3600.0, 1800.0, 900.0))
check("low, a small number and no effort keep the normal limit",
      (_timeout_for("low"), _timeout_for("0.15"), _timeout_for("")) == (420.0, 420.0, 420.0))

# ── 3. decider "auto" sees the configured model ──────────────────────────────
import routing.decider as D  # noqa: E402

_default = D._model_from({})
with mock.patch.dict(D._INSTALLED, {"acme/Decide-Small": True, _default: False}, clear=True), \
        mock.patch("settings.load_settings", return_value={"routing_decider_model": "acme/Decide-Small"}):
    check("auto is on when the configured custom model is installed", D.normalise_mode("auto") == "on")
with mock.patch.dict(D._INSTALLED, {"acme/Decide-Small": True, _default: False}, clear=True), \
        mock.patch("settings.load_settings", return_value={}):
    check("auto stays off when only another model is installed", D.normalise_mode("auto") == "off")

# ── 4. build number ──────────────────────────────────────────────────────────
from backend.model_ready import _build_number  # noqa: E402

check("archive folder, bin/ and build/bin/ give the build",
      (_build_number("/opt/llama-b5123/llama-server"), _build_number("/opt/llama-b5123/bin/llama-server"),
       _build_number("/opt/llama-b6001/build/bin/llama-server")) == (5123, 5123, 6001))
check("a user name like b12345 higher up is no build",
      _build_number("/home/b12345/apps/llama/llama-server") == 0)

# ── 5. many diffs in one tool result ─────────────────────────────────────────
from sse.events import make_tool_result_event  # noqa: E402
from tools.workspace import UI_DIFF_HEAD, UI_DIFF_MAX_CHARS, strip_ui_diff  # noqa: E402

_one = "\n".join(f"+line {i} of a long file that a patch rewrote" for i in range(500))
_many = ("Patched 3 files." + UI_DIFF_HEAD + "```diff\n"
         + "\n".join(f"--- a/f{n}.py\n+++ b/f{n}.py\n{_one}" for n in range(3)) + "\n```")
_full = make_tool_result_event("apply_patch", _many)["full"]
_diff = _full.partition(UI_DIFF_HEAD)[2]
check("the diff part stays within its limit", len(_diff) <= UI_DIFF_MAX_CHARS + 40, str(len(_diff)))
check("it ends on whole lines and closes the fence",
      _diff.endswith("\n... [diff truncated]\n```")
      and _diff.rsplit("\n... [diff truncated]", 1)[0].rsplit("\n", 1)[1] in _many.split("\n"))
check("the UI diff is still taken out for the model", strip_ui_diff(_full) == "Patched 3 files.")
_small = "Patched 1 file." + UI_DIFF_HEAD + "```diff\n+one\n```"
check("a small diff is untouched", make_tool_result_event("apply_patch", _small)["full"] == _small)

# ── 6. a crashing start ──────────────────────────────────────────────────────
import tools.background as bg  # noqa: E402


class _Proc:
    """Ends with *code* after *after* seconds (never if None)."""
    def __init__(self, after, code=3):
        self.t0, self.after, self.code, self.pid = time.monotonic(), after, code, 999

    def poll(self):
        return self.code if self.after is not None and time.monotonic() - self.t0 >= self.after else None


def _wait(buf: str, proc: _Proc, max_s: float = 4.0) -> tuple[int | None, float]:
    handle = f"t{id(proc)}"
    reader = threading.Thread(target=lambda: None)
    reader.start()
    bg._REGISTRY[handle] = {"proc": proc, "buf": buf, "reader": reader, "cmd": "x", "cwd": ""}
    t0 = time.monotonic()
    try:
        return bg.wait_for_start(handle, max_s=max_s, quiet_s=0.2), time.monotonic() - t0
    finally:
        bg._REGISTRY.pop(handle, None)


code, _ = _wait("Traceback (most recent call last):\n  File \"app.py\", line 3\nValueError: bad port\n",
                _Proc(after=1.2))
check("a Python crash that exits late is reported as ended", code == 3, str(code))
code, _ = _wait("Error: listen EADDRINUSE: address already in use :::3000\n", _Proc(after=1.0, code=1))
check("a Node crash that exits late is reported as ended", code == 1, str(code))
code, took = _wait("  Local: http://localhost:5173/\n  ready in 300 ms\n", _Proc(after=None))
check("a server that is up is reported running without waiting long", code is None and took < 1.5, f"{took:.1f}s")
code, took = _wait("ValueError: one bad row skipped\nServing on port 8000\n", _Proc(after=None), max_s=1.5)
check("an error line from a server that stays up still ends as running", code is None and took >= 1.4)

# ── 7. a held process that cannot be resumed ─────────────────────────────────
if sys.platform == "win32":
    import tools.sandbox as sb

    class _Held:
        killed = False

        def kill(self):
            self.killed = True

    _p = _Held()
    check("a held process without a handle is ended, not left waiting",
          sb.confine_and_start(_p) is None and _p.killed)

# ── 8. a server on all interfaces ────────────────────────────────────────────
from tools.port_check import is_port_busy  # noqa: E402

_s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
_s.bind(("0.0.0.0", 0))
_s.listen(1)
_port = _s.getsockname()[1]
check("a listener on 0.0.0.0 makes the port busy", is_port_busy("0.0.0.0", _port))
_s.close()
check("a closed port is free again", not is_port_busy("0.0.0.0", _port))

# ── 9. installers ────────────────────────────────────────────────────────────
_bash = next((c for c in [shutil.which("bash"), r"C:\Program Files\Git\bin\bash.exe"]
              if c and Path(c).is_file() and "system32" not in c.lower()), None)
_line = next(ln for ln in (ROOT / "update.sh").read_text(encoding="utf-8").splitlines()
             if ln.startswith("export HIVEMIND_CALL_CWD="))
if _bash:
    def _cwd_after(env_val: str | None) -> str:
        env = {"PATH": "/usr/bin:/bin"}
        if env_val is not None:
            env["HIVEMIND_CALL_CWD"] = env_val
        r = subprocess.run([_bash, "-c", f'cd / && {_line} && printf %s "$HIVEMIND_CALL_CWD"'],
                           capture_output=True, text=True, env=env, timeout=30)
        return r.stdout.strip()
    check("update.sh keeps the caller's folder that sudo passes on", _cwd_after("/srv/caller") == "/srv/caller")
    check("update.sh takes the current folder on the first run", _cwd_after(None) == "/")
else:
    check("update.sh folder (no usable bash - skipped)", True)

sys.exit(h.finish("review_fixes"))
