"""Two fixes for a workspace + CPU-only regression report.

Symptom: the model forgets the workspace and cannot get a write_file done;
a write_file with a 2B model on CPU took 1500 s.

1. WS-FALLBACK-WARN (`core/chat_run.py`): with no workspace configured the
   resolver falls back to the process CWD (= the engine folder) and the run then
   persisted THAT as "last used" - one accidental run pinned the install
   directory as the workspace, so later runs (and chats) kept their files next to
   the app and the model "forgot" the real project. A fallback run now logs a
   warning, tells the user in the UI, is never written to last-used, and cannot
   auto-commit.

2. CPU-CONTEXT-GUARD (`core/duo_helpers.cpu_prefill_warning` + call in
   `core/duo_runner.py`): without GPU offload n_ctx is a *time* setting. A
   CPU-only install with a large ctx (the owner's settings carry 70656) pays the
   whole prompt on the CPU - minutes per round, which looks exactly like a hang.
   The run now says so once, with the number, and points at 8k-16k.

Run: python tests/test_workspace_and_cpu_guards.py
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


from core.duo_helpers import cpu_prefill_warning, CPU_CTX_WARN_TOKENS  # noqa: E402

# ── 2. CPU/ctx warning helper ───────────────────────────────────────────────
check("threshold is a sane laptop range", 16384 <= CPU_CTX_WARN_TOKENS <= 65536,
      f" ({CPU_CTX_WARN_TOKENS})")
check("no warning on a GPU backend",
      cpu_prefill_warning(70656, "vulkan") == ""
      and cpu_prefill_warning(70656, "cuda") == "")
check("no warning for a small CPU ctx",
      cpu_prefill_warning(8192, "cpu") == ""
      and cpu_prefill_warning(CPU_CTX_WARN_TOKENS, "cpu") == "")
_w = cpu_prefill_warning(70656, "cpu")
check("warns on a large CPU ctx", bool(_w))
check("the warning carries the real number", "70656" in _w)
check("the warning explains the consequence",
      "first prompt" in _w and "re-prefill" in _w)
check("the warning names the practical range", "8k-16k" in _w)
check("backend match is case/space tolerant",
      bool(cpu_prefill_warning(70656, " CPU ")))
check("junk input is safe",
      cpu_prefill_warning(None, "cpu") == "" and cpu_prefill_warning("x", "cpu") == "")


# ── 1. workspace fallback ───────────────────────────────────────────────────

# resolver contract: the fallback is the LAST resort and returns the flag
from utils import workspace_resolve as _wsr                                # noqa: E402
import tempfile as _tmpf                                                   # noqa: E402
# ISOLATION (2026-10-23): the resolver reads the REAL context/
# last_workspace.json — a suite that runs a complete duo run before this
# one (test_duo_e2e_smoke) persists its tmp workspace there and these
# checks read that instead of the empty-file contract they pin.
_wsr._LAST_WS_FILE = Path(_tmpf.mkdtemp(prefix="wsguards_")) / "last_workspace.json"
from utils.workspace_resolve import (                                      # noqa: E402
    WorkspaceForceInvalid,
    fallback_for_invalid_request,
    resolve_workspace,
)
from settings_defaults import DEFAULT_SETTINGS                               # noqa: E402
_ws, _src = resolve_workspace({}, None, "")
check("empty settings resolve to the cwd fallback",
      _src == "cwd_fallback", f" (source={_src})")

_fresh = dict(DEFAULT_SETTINGS)
_ws_f, _src_f = resolve_workspace(_fresh, None, "")
check("fresh DEFAULT_SETTINGS (chat, empty workspace, force_ui=True) resolves to cwd_fallback",
      _src_f == "cwd_fallback", f" (source={_src_f})")
for _fm in ("auto", "code_duo"):
    _, _src_fm = resolve_workspace({**_fresh, "mode": _fm}, None, "")
    check(f"DEFAULT_SETTINGS with mode={_fm!r} and empty workspace resolves to cwd_fallback",
          _src_fm == "cwd_fallback", f" (source={_src_fm})")

_bad_ui = os.path.join(os.sep, "definitely", "not", "here")
_wfi_raised = False
try:
    resolve_workspace({**_fresh, "mode": "code_duo", "workspace": _bad_ui}, None, "")
except WorkspaceForceInvalid:
    _wfi_raised = True
check("non-empty invalid UI workspace still raises WorkspaceForceInvalid in code_duo",
      _wfi_raised)
for _cm in ("chat", "simple"):
    _, _src_cm = resolve_workspace({**_fresh, "mode": _cm, "workspace": _bad_ui}, None, "")
    check(f"mode={_cm!r} does not force non-empty invalid UI workspace",
          _src_cm == "cwd_fallback", f" (source={_src_cm})")

# ── 3. invalid request workspace (the 1.3.9 regression) ─────────────────────
# 1.3.9 made the /stream workspace parameter win over everything. When the UI
# sends a path that does not exist on this machine, the run lost its workspace
# entirely ("the model forgot the project", no write_file) while 1.3.8 ignored
# the parameter and worked. Interactive sessions now fall back, without commit.
_bad = os.path.join(os.sep, "definitely", "not", "here")
_ws2, _src2 = resolve_workspace({}, None, "", request_workspace=_bad)
check("an invalid request workspace is still flagged",
      _ws2 == "" and _src2 == "request_invalid", f" ({_src2})")
check("the resolver still refuses to guess (contract kept)",
      resolve_workspace({"workspace": str(ROOT)}, None, "",
                        request_workspace=_bad)[1] == "request_invalid")
_fb_ws, _fb_src = fallback_for_invalid_request({"workspace": str(ROOT)}, None)
check("an interactive session gets a usable fallback",
      _fb_ws == str(ROOT) and _fb_src == "ui_setting", f" ({_fb_src})")
_fb_ws2, _fb_src2 = fallback_for_invalid_request({}, {"workspace": str(ROOT)})
check("a persisted chat workspace is used when the UI field is empty",
      _fb_ws2 == str(ROOT) and _fb_src2 == "chat_ctx", f" ({_fb_src2})")
_fb_ws3, _fb_src3 = fallback_for_invalid_request({}, None)
check("with nothing configured the fallback is only the cwd",
      _fb_src3 == "cwd_fallback", f" ({_fb_src3})")
check("a valid explicit request is routed as a request, not re-routed",
      fallback_for_invalid_request is not None
      and resolve_workspace({"workspace": str(ROOT.parent)}, None, "",
                            request_workspace=str(ROOT))[1] == "request")

# ── 4. UI default vs explicit request (the actual trigger) ──────────────────
# The web UI sends the global Workspace field with EVERY run
# (static/app.js: `workspace: S.workspace || ''`). Treating that as an explicit
# request is what broke the chat's own workspace and the stale-path case.
check("a request identical to the UI setting is not explicit",
      resolve_workspace({"workspace": str(ROOT)}, None, "",
                        request_workspace=str(ROOT))[1] == "ui_setting")
check("a chat workspace beats the UI value sent in the body",
      resolve_workspace({"workspace": str(ROOT)}, {"workspace": str(ROOT.parent)},
                        "", request_workspace=str(ROOT))[1] == "chat_ctx")
check("a STALE UI value no longer empties the workspace",
      resolve_workspace({"workspace": _bad}, None, "",
                        request_workspace=_bad)[1] != "request_invalid")
check("an explicit request still wins over the setting",
      resolve_workspace({"workspace": _bad}, None, "",
                        request_workspace=str(ROOT))[1] == "request")
check("an explicit invalid request is still refused",
      resolve_workspace({"workspace": str(ROOT)}, None, "",
                        request_workspace=_bad)[1] == "request_invalid")
_no_hijack_ws, _no_hijack_src = resolve_workspace(
    {"workspace": str(ROOT), "workspace_force_ui": False},
    None,
    f"compare this with {ROOT.parent}",
)
check("a folder path mentioned in the prompt never hijacks the workspace",
      _no_hijack_ws == str(ROOT.resolve()) and _no_hijack_src == "ui_setting",
      repr((_no_hijack_ws, _no_hijack_src)))
_wsr.save_last_workspace(str(ROOT.parent))
_empty_ws, _empty_src = resolve_workspace({"mode": "code_duo", "workspace": ""}, None, "")
check("empty UI workspace never falls back to last_used (resolves to cwd_fallback)",
      _empty_src == "cwd_fallback", repr((_empty_ws, _empty_src)))

sys.exit(h.finish("workspace_and_cpu_guards"))
