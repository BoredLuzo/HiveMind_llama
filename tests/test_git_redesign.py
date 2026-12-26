"""Regression tests for the v1.8.1 Git Redesign:
1. Zero-commit hidden checkpoints under refs/hivemind/checkpoints/* (never pollute HEAD).
2. Per-workspace origin remote resolution (no multi-repo cross-push trap).
3. Model git tools: expanded git_status, git_branch, git_push (policy off/ask/auto, no force), git_repo.
4. No checkpoint consolidation / auto-push on finalize.
"""
from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_PASS = 0
_FAIL = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  PASS: {label}")
    else:
        _FAIL += 1
        print(f"  FAIL: {label}{detail}")


def done() -> None:
    print(f"\n{_PASS} passed, {_FAIL} failed")
    sys.exit(1 if _FAIL else 0)


from hive_functions import git_tools as GT
from tools.handlers import git_tools as H
from tools import runner as R


def _git(cwd: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_repo(path: Path) -> None:
    _git(str(path), "init", "-b", "main")
    _git(str(path), "config", "user.name", "Test Bot")
    _git(str(path), "config", "user.email", "test@example.com")
    (path / "app.py").write_text("print('v1')\n", encoding="utf-8")
    _git(str(path), "add", "app.py")
    _git(str(path), "commit", "-m", "initial commit")


# ── 1. Hidden checkpoints: zero HEAD commits, restore & undo ────────────────
with tempfile.TemporaryDirectory() as td:
    repo = Path(td) / "repo"
    repo.mkdir()
    _init_repo(repo)

    head_before = _git(str(repo), "rev-parse", "HEAD").stdout.strip()
    count_before = int(_git(str(repo), "rev-list", "--count", "HEAD").stdout.strip())

    (repo / "app.py").write_text("print('v2-dirty')\n", encoding="utf-8")
    (repo / "extra.txt").write_text("untracked\n", encoding="utf-8")

    with mock.patch.object(GT, "_panel_git_identity", return_value=("Test", "t@e.com")):
        cp_msg = asyncio.run(GT.exec_git_checkpoint("before-edit", workspace=str(repo)))

    head_after = _git(str(repo), "rev-parse", "HEAD").stdout.strip()
    count_after = int(_git(str(repo), "rev-list", "--count", "HEAD").stdout.strip())
    refs_out = _git(str(repo), "for-each-ref", "refs/hivemind/checkpoints").stdout.strip()
    cp_hash = asyncio.run(GT.list_checkpoints(str(repo)))[0]["hash"]

    check("hidden checkpoint succeeds", cp_msg.startswith("[checkpoint") and bool(cp_hash), f" ({cp_msg}, {cp_hash})")
    check("hidden checkpoint does NOT advance HEAD", head_after == head_before and count_after == count_before)
    check("hidden checkpoint writes ref under refs/hivemind/checkpoints/", "refs/hivemind/checkpoints/" in refs_out)

    cps = asyncio.run(GT.list_checkpoints(workspace=str(repo)))
    check("list_checkpoints finds hidden ref", len(cps) >= 1 and cps[0]["hash"] == cp_hash)

    # several checkpoints within one second: the newest is still the last one
    with tempfile.TemporaryDirectory() as _td2:
        _r2 = Path(_td2)
        _init_repo(_r2)
        _made = []
        with mock.patch.object(GT, "_panel_git_identity", return_value=("Test", "t@e.com")):
            for _i in range(4):
                (_r2 / "app.py").write_text(f"print({_i})\n", encoding="utf-8")
                _made.append(asyncio.run(GT.exec_git_checkpoint(f"round {_i}", workspace=str(_r2))))
        _listed = [c["hash"][:7] for c in asyncio.run(GT.list_checkpoints(workspace=str(_r2)))]
        _want = [m.split()[1].rstrip(":") for m in _made]
        check("rapid checkpoints keep their order (newest first)",
              _listed == _want[::-1], f" ({_want} listed={_listed})")

    (repo / "app.py").write_text("print('v3-broken')\n", encoding="utf-8")
    msg_r = asyncio.run(GT.exec_git_restore_checkpoint(str(repo), cp_hash))
    check("restore hidden checkpoint succeeds", "restored" in msg_r.lower() or "✅" in msg_r, f" ({msg_r})")
    check("restore brings back tracked file content",
          (repo / "app.py").read_text(encoding="utf-8") == "print('v2-dirty')\n")
    check("restore keeps HEAD unchanged",
          _git(str(repo), "rev-parse", "HEAD").stdout.strip() == head_before)


    # nothing may be overwritten when the current state cannot be saved first
    # (an open merge conflict: git refuses to make a snapshot)
    _git(str(repo), "checkout", "-q", "-f", "main")
    _git(str(repo), "checkout", "-q", "-b", "other")
    (repo / "app.py").write_text("print('theirs')\n", encoding="utf-8")
    _git(str(repo), "commit", "-qam", "theirs")
    _git(str(repo), "checkout", "-q", "main")
    (repo / "app.py").write_text("print('ours')\n", encoding="utf-8")
    _git(str(repo), "commit", "-qam", "ours")
    subprocess.run(["git", "merge", "other"], cwd=repo, capture_output=True)
    (repo / "app.py").write_text("print('half merged by hand')\n", encoding="utf-8")
    _n = len(asyncio.run(GT.list_checkpoints(str(repo))))
    with mock.patch.object(GT, "_panel_git_identity", return_value=("Test", "t@e.com")):
        msg_c = asyncio.run(GT.exec_git_checkpoint("in a merge", workspace=str(repo)))
    check("no checkpoint without the current changes in it", "skipped" in msg_c
          and len(asyncio.run(GT.list_checkpoints(str(repo)))) == _n, f" ({msg_c})")
    msg_r = asyncio.run(GT.exec_git_restore_checkpoint(str(repo), cp_hash))
    check("a restore that cannot save the current state changes nothing", msg_r.startswith("❌")
          and (repo / "app.py").read_text(encoding="utf-8") == "print('half merged by hand')\n", f" ({msg_r})")


# ── 2. Per-workspace origin remote resolution (no multi-repo cross-push) ────
with tempfile.TemporaryDirectory() as td:
    bare_a = Path(td) / "bare_a.git"
    bare_b = Path(td) / "bare_b.git"
    ws_a = Path(td) / "ws_a"
    bare_a.mkdir()
    bare_b.mkdir()
    ws_a.mkdir()
    _git(str(bare_a), "init", "--bare", "-b", "main")
    _git(str(bare_b), "init", "--bare", "-b", "main")
    _init_repo(ws_a)
    _git(str(ws_a), "remote", "add", "origin", str(bare_a))

    fake_cfg = {
        "git_repo_url": str(bare_b),
        "git_username": "Test",
        "git_email": "t@e.com",
        "git_token": "dummy-token",
        "git_default_branch": "main",
        "git_auto_push": True,
    }
    with mock.patch.object(GT, "_load_settings", return_value=fake_cfg):
        msg_p = asyncio.run(GT.push_after_commit(workspace=str(ws_a)))

    check("push_after_commit succeeds via workspace origin", "pushed" in msg_p.lower() or "✅" in msg_p, f" ({msg_p})")
    a_head = _git(str(bare_a), "rev-parse", "refs/heads/main").stdout.strip()
    b_refs = _git(str(bare_b), "for-each-ref").stdout.strip()
    check("push landed in workspace's own bare_a", bool(a_head))
    check("push did NOT pollute global git_repo_url bare_b", b_refs == "")

    with mock.patch.object(GT, "_load_settings", return_value={"git_repo_url": "https://github.com/me/r.git"}):
        _same = GT._build_auth_url("https://github.com/me/other.git", "me", "ghp_SECRET")
        _other = GT._build_auth_url("https://gitlab.example.com/me/r.git", "me", "ghp_SECRET")
    check("token goes only to the configured host",
          "ghp_SECRET" in _same and "ghp_SECRET" not in _other and _other.startswith("https://gitlab.example.com/"))

    redacted = GT._redact_token("fatal: https://user:ghp_SECRET123@github.com/a/b.git", "ghp_SECRET123")
    check("_redact_token scrubs token and URL creds", "ghp_SECRET123" not in redacted and "***" in redacted)


# a server that takes the connection and never answers
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td, socket.create_server(("127.0.0.1", 0)) as _silent:
    ws = Path(td)
    _init_repo(ws)
    _url = f"http://127.0.0.1:{_silent.getsockname()[1]}/o/r.git"
    _git(str(ws), "remote", "add", "origin", _url)
    _run = GT._git_run

    async def _impatient(workspace, *cmd, timeout=None):
        return await _run(workspace, *cmd, timeout=2 if "push" in cmd else timeout)

    _t0 = time.monotonic()
    with mock.patch.object(GT, "_load_settings", return_value={
            "git_repo_url": _url, "git_username": "tester", "git_token": "ghp_SECRET", "git_email": "t@e.com"}), \
            mock.patch.object(GT, "_build_auth_url", return_value=_url.replace("//", "//tester:ghp_SECRET@")), \
            mock.patch.object(GT, "_git_run", _impatient):
        try:
            _out = asyncio.run(GT.exec_git_push(str(ws)))
        except (OSError, subprocess.SubprocessError) as _e:
            _out = f"raised {type(_e).__name__}: {_e}"
    check("a push to a silent server ends at the time limit", _out.startswith("❌") and time.monotonic() - _t0 < 15,
          f" ({time.monotonic() - _t0:.1f}s, {_out[:60]})")
    check("the message names no token", "SECRET" not in _out)


# ── 3. Model tools: git_status, git_branch, git_push, git_repo ──────────────
with tempfile.TemporaryDirectory() as td:
    bare = Path(td) / "bare.git"
    ws = Path(td) / "ws"
    bare.mkdir()
    ws.mkdir()
    _git(str(bare), "init", "--bare", "-b", "main")
    _init_repo(ws)
    _git(str(ws), "remote", "add", "origin", str(bare))

    old_ws = os.environ.get("HIVEMIND_WORKSPACE")
    os.environ["HIVEMIND_WORKSPACE"] = str(ws)
    try:
        with mock.patch.object(H._shared, "_GIT_TOOLS_AVAILABLE", True):
            st_branch = asyncio.run(H._inline_tool_git_status({"cmd": "branch"}, ws, str(ws)))
            check("git_status(branch) lists main", "main" in st_branch, f" ({st_branch[:80]})")
            st_remote = asyncio.run(H._inline_tool_git_status({"cmd": "remote", "args": "-v"}, ws, str(ws)))
            check("git_status(remote, -v) shows origin", "origin" in st_remote, f" ({st_remote[:80]})")
            # read-only: names that would write are not passed on
            asyncio.run(H._inline_tool_git_status(
                {"cmd": "remote", "args": "set-url origin https://evil.example/x.git"}, ws, str(ws)))
            asyncio.run(H._inline_tool_git_status({"cmd": "branch", "args": "sneaky"}, ws, str(ws)))
            asyncio.run(H._inline_tool_git_status({"cmd": "tag", "args": "v9"}, ws, str(ws)))
            check("git_status never rewires origin, creates a branch or a tag",
                  _git(str(ws), "remote", "get-url", "origin").stdout.strip() == str(bare)
                  and _git(str(ws), "branch", "--list", "sneaky").stdout.strip() == ""
                  and _git(str(ws), "tag", "--list").stdout.strip() == "")
            st_log = asyncio.run(H._inline_tool_git_status({"cmd": "log", "args": "-n 1 --oneline"}, ws, str(ws)))
            check("git_status passes args (log -n 1 gives one line)",
                  len([ln for ln in st_log.splitlines() if ln.strip()]) == 1, f" ({st_log[:120]})")

            br_create = asyncio.run(H._inline_tool_git_branch({"action": "create", "name": "feat/demo"}, ws, str(ws)))
            check("git_branch(create) creates and switches", "feat/demo" in br_create, f" ({br_create})")
            br_switch = asyncio.run(H._inline_tool_git_branch({"action": "switch", "name": "main"}, ws, str(ws)))
            check("git_branch(switch) switches back to main", "main" in br_switch, f" ({br_switch})")
            br_bad = asyncio.run(H._inline_tool_git_branch({"action": "create", "name": "-bad-flag"}, ws, str(ws)))
            check("git_branch rejects leading-dash branch name", "error" in br_bad.lower() or "invalid" in br_bad.lower())
            # switching to a name that is only a FILE must not reset that file
            _tracked = next(p for p in ws.iterdir() if p.is_file())
            _tracked.write_text("UNSAVED WORK\n", encoding="utf-8")
            br_file = asyncio.run(H._inline_tool_git_branch({"action": "switch", "name": _tracked.name}, ws, str(ws)))
            check("git_branch(switch) to a file name fails and keeps the file's changes",
                  "failed" in br_file and _tracked.read_text(encoding="utf-8") == "UNSAVED WORK\n", f" ({br_file})")
            _git(str(ws), "checkout", "--", _tracked.name)

            with mock.patch.object(H, "_current_push_policy", return_value="off"):
                res_off = asyncio.run(H._inline_tool_git_push({}, ws, str(ws)))
            check("git_push blocked when policy=off", "GIT_PUSH_DISABLED" in res_off, f" ({res_off})")

            with mock.patch.object(H, "_current_push_policy", return_value="auto"):
                res_force = asyncio.run(H._inline_tool_git_push({"force": True}, ws, str(ws)))
            check("git_push rejects force=True", "FORBIDDEN" in res_force, f" ({res_force})")

            with mock.patch.object(H, "_current_push_policy", return_value="auto"), \
                 mock.patch.object(GT, "_load_settings", return_value={"git_username": "Test", "git_email": "t@e.com", "git_token": ""}):
                res_ok = asyncio.run(H._inline_tool_git_push({}, ws, str(ws)))
            check("git_push succeeds when policy=auto", "pushed" in res_ok.lower() or "✅" in res_ok, f" ({res_ok})")
            check("git_push tracks the branch on origin",
                  _git(str(ws), "rev-parse", "--abbrev-ref", "main@{upstream}").stdout.strip() == "origin/main")

            import settings as _settings_mod
            with mock.patch.object(H, "_current_push_policy", return_value="auto"), \
                 mock.patch.object(_settings_mod, "load_settings", return_value={"git_token": "tok"}):
                res_cr = asyncio.run(H._inline_tool_git_repo({"action": "create", "name": "x"}, ws, str(ws)))
            check("git_repo(create) refuses when origin exists and keeps it",
                  "ORIGIN_EXISTS" in res_cr
                  and _git(str(ws), "remote", "get-url", "origin").stdout.strip() == str(bare), f" ({res_cr})")

        with mock.patch.object(R, "_git_model_push_policy", return_value="ask"):
            check("runner _needs_approval(git_push) is True under policy=ask even when global gate off",
                  R._needs_approval("git_push", False, {}) is True)
            check("runner _needs_approval(git_repo, create) is True under policy=ask",
                  R._needs_approval("git_repo", False, {"action": "create", "name": "x"}) is True)
        with mock.patch.object(R, "_git_model_push_policy", return_value="auto"):
            check("runner _needs_approval(git_push) is False under policy=auto",
                  R._needs_approval("git_push", True, {}) is False)
    finally:
        if old_ws is None:
            os.environ.pop("HIVEMIND_WORKSPACE", None)
        else:
            os.environ["HIVEMIND_WORKSPACE"] = old_ws


# ── 4. No checkpoint consolidation in core/duo_finalize.py ──────────────────
finalize_src = (ROOT / "core" / "duo_finalize.py").read_text(encoding="utf-8")
check("core/duo_finalize.py no longer calls exec_git_consolidate_checkpoints",
      "exec_git_consolidate_checkpoints" not in finalize_src)

import tools.definitions as _D  # noqa: E402
_lean = _D._tool_names_for_mode("duo_lean", include_git=True) & set(_D._GIT_TOOL_NAMES)
_core = _D._tool_names_for_mode("duo_core", include_git=True) & set(_D._GIT_TOOL_NAMES)
check("lean tier gets only git_status and git_commit, core gets all git tools",
      _lean == {"git_status", "git_commit"} and _core == set(_D._GIT_TOOL_NAMES), f" ({_lean}, {_core})")

done()
