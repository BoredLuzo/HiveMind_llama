"""Tool handlers: git tools (part of tools/handlers, extracted from tools/handlers.py)."""

from __future__ import annotations

from pathlib import Path
from utils.file import _inline_check_workspace, _inline_resolve_path
from tools.errors import tool_error_response as _tool_error_response
from infra.child_env import scrubbed_env as _scrubbed_env
import asyncio
import re
import shlex

from . import _shared


_GIT_STATUS_ALLOWED_SUBS = (
    "status", "diff", "log", "show", "blame",
    "branch", "remote", "tag", "stash",
)
_GIT_STATUS_SAFE_FLAGS = frozenset({
    "--short", "-s", "--stat", "--name-only", "--name-status",
    "--oneline", "--cached", "--staged", "--no-patch", "-w",
    "--porcelain", "--branch", "-b", "--graph", "--decorate",
    "-p", "--patch", "-v", "--verbose", "-a", "--all",
    "--list", "-r", "--remotes", "--abbrev-ref",
})
_GIT_STATUS_VALUE_FLAGS = frozenset({"-n", "--max-count", "-L"})


def _parse_git_status_cmd(raw_cmd: object) -> tuple[str, list[str]]:
    """Parse a read-only git subcommand + safe allowlisted flags/args."""
    text = str(raw_cmd or "status").strip()
    if not text:
        return "status", ["git", "status"]
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    if tokens and tokens[0].lower() == "git":
        tokens = tokens[1:]
    sub = tokens[0].lower() if tokens else "status"
    if sub not in _GIT_STATUS_ALLOWED_SUBS:
        return "status", ["git", "status"]
    extra: list[str] = []
    i = 1
    while i < len(tokens) and len(extra) < 8:
        tok = tokens[i]
        if not tok or "\x00" in tok or "\n" in tok or "\r" in tok:
            i += 1
            continue
        if tok in _GIT_STATUS_SAFE_FLAGS:
            extra.append(tok)
            i += 1
        elif tok in _GIT_STATUS_VALUE_FLAGS:
            if i + 1 < len(tokens):
                val = tokens[i + 1]
                if val and not val.startswith("-") and "\x00" not in val and "\n" not in val and "\r" not in val:
                    extra.extend([tok, val])
                i += 2
            else:
                i += 1
        elif tok.startswith("-"):
            # Drop unknown/dangerous flags (e.g. -c, --ext-diff, --config, --output).
            i += 1
        else:
            # Safe positional revision or relative path (block parent traversal).
            parts = tok.replace("\\", "/").split("/")
            if ".." not in parts:
                extra.append(tok)
            i += 1
    # READ-ONLY: branch/tag/remote/stash take names that WRITE (`branch foo`
    # creates, `remote set-url` rewires the push target). Only listing forms.
    flags = [t for t in extra if t.startswith("-")]
    names = [t for t in extra if not t.startswith("-")]
    if sub == "branch":
        return sub, ["git", "branch", "--list", *[f for f in flags if f in ("-a", "--all", "-r", "--remotes", "-v", "--verbose")]]
    if sub == "tag":
        return sub, ["git", "tag", "--list", *names[:1]]
    if sub == "remote":
        return sub, ["git", "remote", "-v"]
    if sub == "stash":
        if names[:1] == ["show"]:
            return sub, ["git", "stash", "show", "-p", *[n for n in names[1:2] if n.startswith("stash@{")]]
        return sub, ["git", "stash", "list"]
    if sub == "log":
        has_cap = any(t in ("-n", "--max-count") for t in extra)
        if not has_cap:
            if not extra:
                return sub, ["git", "log", "-n", "25", "--oneline"]
            return sub, ["git", "log", "-n", "25", *extra]
    return sub, ["git", sub, *extra]


_URL_CREDS_RE = re.compile(r"(https?://)([^/\s@]+)@")
_DIFF_GIT_HDR_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")


def _redact_url_creds(text: str) -> str:
    return _URL_CREDS_RE.sub(r"\1***@", text)


def _check_git_status_secret_args(argv: list[str], workspace: Path, workspace_lock: str | None) -> str | None:
    from utils.file import is_secret_path
    skip = False
    for tok in argv[2:]:
        if skip or tok in ("-n", "--max-count", "-L"):
            skip = not skip and tok in ("-n", "--max-count", "-L")
            continue
        if tok.startswith("-"):
            continue
        for cand in (tok, tok.split(":", 1)[1]) if ":" in tok else (tok,):
            c = cand.strip()
            if c and is_secret_path(workspace / c, workspace_lock):
                return _tool_error_response(
                    "SECRET_PATH_DENIED",
                    f"Access to protected secret/credential file '{c}' via git_status is denied.",
                    tool="git_status", details={"path": c})
    return None


def _filter_secret_diff_sections(text: str, workspace: Path, workspace_lock: str | None) -> str:
    if "diff --git " not in text:
        return text
    from utils.file import is_secret_path
    out, redacting = [], False
    for line in text.splitlines():
        if m := _DIFF_GIT_HDR_RE.match(line):
            redacting = any(is_secret_path(workspace / p, workspace_lock) for p in m.groups())
            out.append(line)
            if redacting:
                out.append("[redacted secret file]")
        elif not redacting:
            out.append(line)
    return "\n".join(out)


async def _inline_tool_git_status(args: dict, workspace: Path, _workspace_lock: str | None) -> str:
    # 3.7-FIX (2026-08-24): gate on _shared._GIT_TOOLS_AVAILABLE like git_commit —
    if not _shared._GIT_TOOLS_AVAILABLE:
        return _tool_error_response(
            "GIT_UNAVAILABLE",
            "git tools not loaded - git features disabled",
            tool="git_status")
    cmd, argv = _parse_git_status_cmd(
        f"{args.get('cmd') or 'status'} {args.get('args') or ''}".strip())
    if cmd in ("show", "diff", "log", "blame"):
        _sec_err = _check_git_status_secret_args(argv, workspace, _workspace_lock)
        if _sec_err:
            return _sec_err
    r = None
    try:
        r = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=str(workspace), env=_scrubbed_env())
        out, err = await asyncio.wait_for(r.communicate(), 15)
        stdout_str = out.decode(errors="replace").strip()
        stderr_str = err.decode(errors="replace").strip()
        if r.returncode != 0:
            return _tool_error_response(
                "GIT_STATUS_FAILED",
                f"git {cmd} exited with code {r.returncode}: {_redact_url_creds(stderr_str[:500])}",
                tool="git_status",
                details={"cmd": cmd, "exit_code": r.returncode})
        out_text = (stdout_str or stderr_str)[:4000]
        if cmd in ("diff", "show", "log", "stash"):
            out_text = _filter_secret_diff_sections(out_text, workspace, _workspace_lock)
        out_text = _redact_url_creds(out_text)
        try:
            from settings import load_settings as _ls_gs
            from hive_functions.git_tools import _redact_token as _rt_gs
            _tok_gs = str((_ls_gs() or {}).get("git_token") or "")
            if _tok_gs:
                out_text = _rt_gs(out_text, _tok_gs)
        except (ImportError, OSError, ValueError, TypeError):
            pass
        return out_text
    except Exception as e:
        if r is not None and getattr(r, "returncode", 0) is None:
            from tools.sandbox import kill_tree_and_reap as _gs_kill_reap
            await _gs_kill_reap(r)
        return _tool_error_response(
            "GIT_STATUS_FAILED",
            f"git {cmd} failed: {e}",
            tool="git_status" )


async def _inline_tool_git_commit(args: dict, workspace: Path, _workspace_lock: str | None) -> str:
    """Git commit tool — delegates to git_tools._shared.exec_git_commit."""
    if not _shared._GIT_TOOLS_AVAILABLE or _shared.exec_git_commit is None:
        return _tool_error_response("GIT_UNAVAILABLE", "git_tools.py not loaded — git features disabled", tool="git_commit")
    message = str(args.get("message", "")).strip()
    if not message:
        return _tool_error_response("MISSING_ARG", "message is required", tool="git_commit")
    raw_ws = str(args.get("workspace", "") or "").strip()
    ws = str(_inline_resolve_path(workspace, raw_ws)) if raw_ws else str(workspace)
    if err := _inline_check_workspace(Path(ws), _workspace_lock, "git_commit"):
        return err
    # GIT-AUDIT P1-3 (2026-11-01): the model-callable tool did
    # `git add -A` + a bare commit (which swept the whole index — exactly
    # what the 2026-10-14 policy bans). Paths are required and the commit is
    # scoped to them; the add -A branch is gone from exec_git_commit entirely
    # (2026-11-03).
    _paths = args.get("paths")
    if not isinstance(_paths, list) or not [str(x) for x in _paths if str(x).strip()]:
        return _tool_error_response(
            "MISSING_ARG",
            "paths is required: list the files you changed in this run "
            "(workspace-relative). The whole index is never swept.",
            tool="git_commit")
    _paths = [str(x).strip() for x in _paths if str(x).strip()]
    # EOD-GIT-AUDIT: "." / ".." sweep the whole workspace through a scoped
    # pathspec — reject them explicitly alongside pathspec magic (":"),
    # symlinks/junctions escaping the workspace, root aliases ("./", "sub/.."),
    # and secret paths.
    import os as _os
    from utils.file import is_secret_path as _is_secret_path, _is_junction as _is_junction

    ws_path = Path(ws)
    try:
        ws_res = ws_path.resolve()
    except OSError as _ws_exc:
        return _tool_error_response(
            "INVALID_ARGUMENT",
            f"git_commit invalid workspace {ws}: {_ws_exc}",
            tool="git_commit",
        )

    _clean_paths: list[str] = []
    _bad: list[str] = []
    for _raw in _paths:
        if (
            _raw in (".", "..")
            or _raw.startswith("../")
            or _raw.startswith("..\\")
            or _raw.startswith(":")
        ):
            _bad.append(_raw)
            continue
        _cand_raw = Path(_raw)
        _cand = _cand_raw if _cand_raw.is_absolute() else (ws_path / _cand_raw)
        _escaped = False
        try:
            _rel_parts = Path(_os.path.normpath(str(_cand))).relative_to(
                Path(_os.path.normpath(str(ws_path)))
            ).parts
            _cur = ws_path
            for _part in _rel_parts:
                _cur = _cur / _part
                if _cur.is_symlink() or _is_junction(_cur):
                    try:
                        _cur_res = _cur.resolve()
                    except OSError:
                        _escaped = True
                        break
                    if not _cur_res.is_relative_to(ws_res) or (
                        _is_junction(_cur) and _cur_res == _cur
                    ):
                        _escaped = True
                        break
        except (ValueError, OSError):
            pass
        if _escaped:
            _bad.append(_raw)
            continue
        try:
            _cand_res = _cand.resolve()
        except OSError:
            _bad.append(_raw)
            continue
        if (
            not _cand_res.is_relative_to(ws_res)
            or _cand_res == ws_res
            or _cand_res.is_dir()
            or _is_secret_path(_cand_res, ws_res)
            or _is_secret_path(_raw, ws_res)
        ):
            _bad.append(_raw)
            continue
        _clean_paths.append(_cand_res.relative_to(ws_res).as_posix())

    if _bad:
        return _tool_error_response(
            "INVALID_ARGUMENT",
            f"git_commit paths must stay inside the workspace and must not "
            f"target root, secrets, or pathspec magic — got: {', '.join(_bad[:3])}",
            tool="git_commit")
    _paths = list(dict.fromkeys(_clean_paths))
    if not _paths:
        return _tool_error_response(
            "INVALID_ARGUMENT",
            "git_commit requires at least one valid workspace-relative path",
            tool="git_commit",
        )
    try:
        # exec_git_commit is the single funnel; scoping to `_paths` is its
        # only staging strategy (the add -A escape hatch was removed with the
        # 2026-11-03 audit - a commit without a file list refuses).
        result = await _shared.exec_git_commit(message=message, workspace=ws,
                                               files=_paths)
        return result
    except Exception as e:
        return _tool_error_response(
            "GIT_COMMIT_FAILED",
            f"git_commit failed: {e}",
            tool="git_commit" )


def _current_push_policy() -> str:
    """Resolve git_model_push_policy ('off' | 'ask' | 'auto', default 'ask')."""
    try:
        from tools.runner import _run_settings_snapshot
        snap = _run_settings_snapshot.get()
        if isinstance(snap, dict) and "git_model_push_policy" in snap:
            raw = str(snap.get("git_model_push_policy") or "ask").strip().lower()
            return raw if raw in ("off", "ask", "auto") else "ask"
    except (ImportError, AttributeError, TypeError, ValueError):
        pass
    try:
        from settings import load_settings as _ls_pol
        raw = str((_ls_pol() or {}).get("git_model_push_policy") or "ask").strip().lower()
        return raw if raw in ("off", "ask", "auto") else "ask"
    except (ImportError, OSError, TypeError, ValueError):
        return "ask"


async def _inline_tool_git_branch(args: dict, workspace: Path, _workspace_lock: str | None) -> str:
    """List, create, or switch local git branches safely."""
    if not _shared._GIT_TOOLS_AVAILABLE:
        return _tool_error_response("GIT_UNAVAILABLE", "git tools not loaded — git features disabled", tool="git_branch")
    raw_ws = str(args.get("workspace", "") or "").strip()
    ws = str(_inline_resolve_path(workspace, raw_ws)) if raw_ws else str(workspace)
    if err := _inline_check_workspace(Path(ws), _workspace_lock, "git_branch"):
        return err
    action = str(args.get("action") or "list").strip().lower()
    name = str(args.get("name") or "").strip()
    switch = bool(args.get("switch", True))
    if action in ("create", "switch") and not name:
        return _tool_error_response("MISSING_ARG", f"name is required for git_branch action='{action}'", tool="git_branch")
    try:
        from hive_functions.git_tools import exec_git_branch
        return await exec_git_branch(ws, action=action, name=name, switch=switch)
    except (OSError, ValueError, TypeError, RuntimeError) as e:
        return _tool_error_response("GIT_BRANCH_FAILED", f"git_branch failed: {e}", tool="git_branch")


async def _inline_tool_git_push(args: dict, workspace: Path, _workspace_lock: str | None) -> str:
    """Push the current branch (or named branch) to the workspace's own remote."""
    if not _shared._GIT_TOOLS_AVAILABLE:
        return _tool_error_response("GIT_UNAVAILABLE", "git tools not loaded — git features disabled", tool="git_push")
    if _current_push_policy() == "off":
        return _tool_error_response(
            "GIT_PUSH_DISABLED",
            "Pushing is turned off by the user (Git panel: 'Model may push and create repos' = Never). Do not retry; tell the user the commit is ready to push.",
            tool="git_push",
        )
    if args.get("force") is True:
        return _tool_error_response("FORBIDDEN", "Force push is never allowed.", tool="git_push")
    raw_ws = str(args.get("workspace", "") or "").strip()
    ws = str(_inline_resolve_path(workspace, raw_ws)) if raw_ws else str(workspace)
    if err := _inline_check_workspace(Path(ws), _workspace_lock, "git_push"):
        return err
    try:
        from hive_functions.git_tools import exec_git_push
        return await exec_git_push(ws, branch=str(args.get("branch") or "").strip())
    except (OSError, ValueError, TypeError, RuntimeError) as e:
        return _tool_error_response("GIT_PUSH_FAILED", f"git_push failed: {e}", tool="git_push")


async def _inline_tool_git_repo(args: dict, workspace: Path, _workspace_lock: str | None) -> str:
    """git init the workspace, or create a GitHub repo and attach it as origin."""
    if not _shared._GIT_TOOLS_AVAILABLE:
        return _tool_error_response("GIT_UNAVAILABLE", "git tools not loaded — git features disabled", tool="git_repo")
    raw_ws = str(args.get("workspace", "") or "").strip()
    ws = str(_inline_resolve_path(workspace, raw_ws)) if raw_ws else str(workspace)
    if err := _inline_check_workspace(Path(ws), _workspace_lock, "git_repo"):
        return err
    action = str(args.get("action") or "").strip().lower()
    from hive_functions.git_tools import (
        _git_run, _redact_token, _hivemind_install_dir,
        ensure_commit_identity, get_workspace_remote_url,
    )
    from settings import load_settings as _ls_repo
    _s = _ls_repo() or {}
    _token = str(_s.get("git_token") or "").strip()

    if action == "init":
        import os as _os
        if _os.path.normcase(_os.path.abspath(ws)) == _os.path.normcase(_hivemind_install_dir()):
            return _tool_error_response(
                "FORBIDDEN",
                "Refusing to run git init inside the HiveMind install directory.",
                tool="git_repo",
            )
        default_br = str(args.get("default_branch") or _s.get("git_default_branch") or "main").strip()
        chk = await _git_run(ws, "git", "rev-parse", "--git-dir", timeout=10)
        if chk.returncode == 0:
            return f"Workspace '{ws}' is already a git repository."
        ir = await _git_run(ws, "git", "init", "-b", default_br, timeout=15)
        if ir.returncode != 0:
            return _tool_error_response("GIT_INIT_FAILED", (ir.stderr or "").strip()[:200], tool="git_repo")
        await ensure_commit_identity(ws)
        return f"✅ Initialized git repository in '{ws}' (branch: {default_br})"

    if action == "create":
        if _current_push_policy() == "off":
            return _tool_error_response(
                "GIT_PUSH_DISABLED",
                "Creating repositories is turned off by the user (Git panel: 'Model may push and create repos' = Never). Do not retry.",
                tool="git_repo",
            )
        from hive_functions.git_tools import github_token_allowed
        if not _token or not github_token_allowed():
            return _tool_error_response(
                "GIT_TOKEN_MISSING",
                "No GitHub token configured in the Git panel — cannot create a GitHub repository.",
                tool="git_repo",
            )
        import os as _os
        import re as _re
        if _os.path.normcase(_os.path.abspath(ws)) == _os.path.normcase(_hivemind_install_dir()):
            return _tool_error_response(
                "FORBIDDEN",
                "Refusing to create/attach a repo in the HiveMind install directory.",
                tool="git_repo",
            )
        if await get_workspace_remote_url(ws, "origin"):
            return _tool_error_response(
                "ORIGIN_EXISTS",
                "This workspace already has an 'origin' remote; push there with git_push.",
                tool="git_repo",
            )
        repo_name = str(args.get("name") or "").strip()
        if not repo_name or not _re.fullmatch(r"[A-Za-z0-9._-]{1,100}", repo_name):
            return _tool_error_response(
                "INVALID_ARGUMENT",
                "name must be 1-100 chars of letters, digits, '.', '_', or '-'.",
                tool="git_repo",
            )
        private = bool(args.get("private", True))
        desc = str(args.get("description") or "").strip()[:200]
        import httpx
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {_token}",
        }
        try:
            async with httpx.AsyncClient(timeout=25.0) as client:
                r = await client.post(
                    "https://api.github.com/user/repos",
                    headers=headers,
                    json={"name": repo_name, "private": private, "description": desc, "auto_init": False},
                )
            if r.status_code != 201:
                from hive_functions.git_tools import diagnose_github_response as _diag_gh
                diag = _diag_gh(
                    r.status_code, r.text, dict(r.headers),
                    action="create", repo_name=repo_name, token=_token,
                )
                return _tool_error_response(
                    "GITHUB_CREATE_FAILED",
                    f"{diag['reason']}\nNext step: {diag['next_step']}",
                    tool="git_repo",
                    details={"state": diag["state"], "http_status": r.status_code},
                )
            payload = r.json() if isinstance(r.json(), dict) else {}
            clone_url = str(payload.get("clone_url") or payload.get("html_url") or "").strip()
            html_url = str(payload.get("html_url") or clone_url).strip()
            chk = await _git_run(ws, "git", "rev-parse", "--git-dir", timeout=10)
            if chk.returncode != 0:
                default_br = str(args.get("default_branch") or _s.get("git_default_branch") or "main").strip()
                await _git_run(ws, "git", "init", "-b", default_br, timeout=15)
            await ensure_commit_identity(ws)
            if clone_url:
                await _git_run(ws, "git", "remote", "add", "origin", clone_url, timeout=10)
            return f"✅ Created GitHub repo ({'private' if private else 'public'}): {html_url} and attached as origin"
        except (OSError, ValueError, TypeError, RuntimeError, httpx.HTTPError) as e:
            return _tool_error_response("GITHUB_CREATE_FAILED", _redact_token(str(e)[:200], _token), tool="git_repo")

    return _tool_error_response(
        "INVALID_ARGUMENT",
        f"Unknown git_repo action '{action}' (use init or create).",
        tool="git_repo",
    )
