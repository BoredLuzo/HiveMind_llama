


from __future__ import annotations

import os as _os
import re as _re
import subprocess
from pathlib import Path

import logging

from infra.child_env import scrubbed_env as _scrubbed_env
from settings import load_settings as _load_settings

logger = logging.getLogger("hivemind.git_tools")
settings = _load_settings()  # Runtime settings dict


async def _git_run(workspace: str, *cmd: str,
                   timeout: int | None = None) -> subprocess.CompletedProcess:
    """THE one git subprocess runner (2026-11-03 audit): every helper in this
    module used to define its own identical `_git` closure (10 copies) or its
    own `to_thread(subprocess.run, ...)` inline (8 more). Same behavior:
    non-blocking, captured output, utf-8 with replacement on decode errors."""
    import asyncio as _asyncio
    return await _asyncio.to_thread(
        subprocess.run, list(cmd),
        cwd=workspace, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=timeout,
        env=_scrubbed_env())


async def _paths_on_disk_or_head(
    workspace: str, files: list[str], *, ref: str = "HEAD",
) -> list[str]:
    """Scope filter shared by commit / checkpoint / squash (GIT-AUDIT P1
    logic, unified 2026-11-03): a path qualifies when it exists on disk OR in
    ``ref`` (default HEAD) — a file the run DELETED is only at the base ref,
    and filtering it out silently restored the base version instead of
    committing the deletion. The caller has already contained the paths to
    the workspace; unknown paths (neither on disk nor in ``ref``) are dropped."""
    out: list[str] = []
    for f in files:
        if (Path(workspace) / f).exists():
            out.append(f)
        elif (await _git_run(workspace, "git", "cat-file", "-e", f"{ref}:{f}")
                ).returncode == 0:
            out.append(f)   # deleted file: still part of the commit
    return out


def _git_prefix() -> str:
    """Commit prefix from the runtime settings (read live, not an import snapshot)."""
    try:
        return (str(_load_settings().get("git_commit_prefix", "") or "").strip()
                or "hivemind:")
    except Exception:
        return "hivemind:"


def _checkpoint_marker() -> str:
    return f"{_git_prefix()} checkpoint:"


_SHA_RE = _re.compile(r"[0-9a-fA-F]{7,40}")


def _is_checkpoint_subject(subject: str, marker_low: str | None = None) -> bool:
    if marker_low is None:
        marker_low = _checkpoint_marker().lower()
    return subject.strip().lower().startswith(marker_low)


def _panel_git_identity() -> tuple[str, str]:
    """Identity configured in the Git panel (settings git_username/git_email)."""
    try:
        _s = _load_settings() or {}
        return (str(_s.get("git_username", "") or "").strip(),
                str(_s.get("git_email", "") or "").strip())
    except Exception:
        return ("", "")


def _hivemind_install_dir() -> str:
    try:
        return str(Path(__file__).resolve().parents[1])
    except (OSError, IndexError, TypeError, AttributeError):
        return ""


def auto_commit_block_reason(workspace: str) -> str:
    """Non-empty = Hivemind-initiated commits (checkpoints, auto-commit) must
    be skipped for this workspace, with this reason.

    The 2026-09-26 incident: with no git identity configured anywhere,
    checkpoint commits still ran — and with the workspace falling back to the
    HiveMind install directory they even landed in HiveMind's own repo.
    Auto-commits now require the panel identity and never touch the install
    directory itself."""
    _name, _email = _panel_git_identity()
    if not _name or not _email:
        return ("no git credentials configured in the Git panel "
                "(Username + Email below)")
    try:
        if workspace and _os.path.normcase(_os.path.abspath(workspace)) == \
                _os.path.normcase(_hivemind_install_dir()):
            return "workspace resolves to the HiveMind install directory"
    except (OSError, TypeError, ValueError, AttributeError):
        pass
    return ""


async def ensure_commit_identity(workspace: str) -> None:
    """Set repo-local user.name/user.email from the panel config if the repo
    has no identity yet — commits are attributed to the panel user instead of
    whatever machine-global git config happens to exist."""
    _name, _email = _panel_git_identity()
    if not _name and not _email:
        return

    async def _get_local(key: str) -> str:
        _r = await _git_run(workspace, "git", "config", "--local", key)
        return (_r.stdout or "").strip()

    if _name and not await _get_local("user.name"):
        await _git_run(workspace, "git", "config", "--local", "user.name", _name)
    if _email and not await _get_local("user.email"):
        await _git_run(workspace, "git", "config", "--local", "user.email", _email)


def _git_auto_push_enabled() -> bool:
    try:
        return bool((_load_settings() or {}).get("git_auto_push", False))
    except Exception:
        return False


def _redact_token(text: str, token: str) -> str:
    """Scrub raw and URL-encoded forms of *token* from git output/errors."""
    out = str(text or "")
    tok = str(token or "")
    if not tok:
        return out
    import urllib.parse as _up
    for variant in (
        tok,
        _up.quote(tok, safe=""),
        _up.quote(tok),
        tok.replace("@", "%40"),
    ):
        if variant:
            out = out.replace(variant, "***")
    return out


def _strip_url_creds(url: str) -> str:
    """Remove embedded user:pass@ from an https:// or http:// URL for display."""
    u = str(url or "").strip()
    if u.startswith(("https://", "http://")):
        scheme, rest = u.split("://", 1)
        if "@" in rest.split("/", 1)[0]:
            rest = rest.split("@", 1)[1]
        return f"{scheme}://{rest}"
    return u


def _github_token_kind(token: str) -> str:
    t = str(token or "").strip()
    if t.startswith("github_pat_"):
        return "fine_grained"
    if t.startswith("ghp_"):
        return "classic"
    return "unknown"


def _parse_oauth_scopes(headers: dict) -> list[str]:
    raw = ""
    for k, v in (headers or {}).items():
        if str(k).lower() == "x-oauth-scopes":
            raw = str(v or "")
            break
    return [s.strip() for s in raw.split(",") if s.strip()]


def diagnose_github_response(
    status_code: int,
    body_text: str,
    headers: dict | None = None,
    *,
    action: str = "access",
    repo_name: str = "",
    token: str = "",
) -> dict:
    """Translate a GitHub REST API error response into a structured, actionable
    diagnosis: {'state', 'reason', 'next_step'}. Tokens are always redacted."""
    import json as _json
    hdrs = {str(k).lower(): str(v or "") for k, v in (headers or {}).items()}
    tok_kind = _github_token_kind(token)
    scopes = _parse_oauth_scopes(hdrs)
    msg = ""
    err_bits: list[str] = []
    try:
        payload = _json.loads(body_text or "{}")
        if isinstance(payload, dict):
            msg = str(payload.get("message") or "").strip()
            for item in (payload.get("errors") or []):
                if isinstance(item, dict):
                    em = str(item.get("message") or item.get("code") or "").strip()
                    if em:
                        err_bits.append(em)
                elif item:
                    err_bits.append(str(item).strip())
    except (ValueError, TypeError):
        msg = str(body_text or "").strip()[:180]
    msg = _redact_token(msg, token)
    combined = (msg + " " + " ".join(err_bits)).lower()

    if status_code == 401:
        return {
            "state": "token_invalid",
            "reason": "GitHub rejected the token (HTTP 401: Bad credentials).",
            "next_step": "The token is expired, revoked, or mistyped. Generate a fresh token on GitHub and paste it in Configs -> Git Integration.",
        }
    if status_code in (403, 429) and hdrs.get("x-ratelimit-remaining") == "0":
        return {
            "state": "rate_limited",
            "reason": f"GitHub API rate limit reached (HTTP {status_code}).",
            "next_step": "Wait for the rate-limit window to reset, or save a GitHub token for a 5,000 req/h quota.",
        }
    if status_code == 403 and hdrs.get("x-github-sso"):
        return {
            "state": "sso_required",
            "reason": "Organization requires SAML SSO token authorization (HTTP 403).",
            "next_step": "Open the token on GitHub -> Configure SSO and authorize the organization.",
        }
    if status_code == 403 and action == "create" and (
        "resource not accessible by personal access token" in combined
        or tok_kind == "fine_grained"
    ):
        return {
            "state": "fine_grained_cannot_create",
            "reason": "GitHub refused to create the repository with this fine-grained token (HTTP 403).",
            "next_step": "A fine-grained token (github_pat_...) can create repositories only with Repository access 'All repositories' and the permission 'Administration: Read and write'. Edit the token on GitHub (Settings -> Developer settings -> Fine-grained tokens), or use a classic token (ghp_...) with the 'repo' scope.",
        }
    if status_code == 403 and tok_kind == "classic" and "repo" not in scopes:
        sc_txt = ", ".join(scopes) if scopes else "none"
        return {
            "state": "missing_scope",
            "reason": f"Classic PAT is missing the 'repo' scope (HTTP 403; current scopes: {sc_txt}).",
            "next_step": "Edit your Classic PAT on GitHub, check the 'repo' scope, and save the updated token.",
        }
    if status_code == 403:
        acc_perm = hdrs.get("x-accepted-github-permissions", "").strip()
        extra = f" Required permission: {acc_perm}." if acc_perm else ""
        return {
            "state": "no_access",
            "reason": f"GitHub denied access (HTTP 403: {msg or 'Forbidden'}).",
            "next_step": f"Check token permissions ('repo' scope for Classic PAT, or Contents: Read & write on this repo for Fine-grained PAT).{extra}",
        }
    if status_code == 404:
        return {
            "state": "missing_or_invisible",
            "reason": "Repository not found or hidden from this token (HTTP 404).",
            "next_step": "Either the repo does not exist yet (use Init / Create repo), or it is private and missing from your fine-grained token's Repository access list.",
        }
    if status_code == 422 and "exist" in combined:
        label = repo_name or "this name"
        return {
            "state": "already_exists",
            "reason": f"Repository '{label}' already exists on this GitHub account (HTTP 422).",
            "next_step": "Pick a different name, or attach the existing repository URL.",
        }
    return {
        "state": "api_error",
        "reason": f"GitHub returned HTTP {status_code}: {msg or 'request failed'}.",
        "next_step": "Check GitHub status or token permissions and retry.",
    }


async def probe_github_token(token: str) -> dict:
    """Validate a GitHub token via GET /user and report token type, scopes, and
    whether it can create new personal repositories via POST /user/repos."""
    tok = str(token or "").strip()
    if not tok:
        return {
            "ok": False,
            "state": "missing",
            "token_kind": "none",
            "login": "",
            "scopes": [],
            "can_create_repos": False,
            "summary": "No GitHub token saved.",
            "next_step": "Paste a Classic PAT (ghp_... with 'repo' scope) to push or auto-create GitHub repos.",
        }
    tok_kind = _github_token_kind(tok)
    if not github_token_allowed():
        return {
            "ok": None,
            "state": "not_github",
            "token_kind": tok_kind,
            "login": "",
            "scopes": [],
            "can_create_repos": False,
            "summary": "The token belongs to the Repository URL's server, not GitHub - not checked.",
            "next_step": "",
        }
    import httpx as _hx
    try:
        async with _hx.AsyncClient(timeout=15.0) as _c:
            r = await _c.get(
                "https://api.github.com/user",
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {tok}",
                },
            )
    except (_hx.HTTPError, OSError, ValueError) as exc:
        return {
            "ok": False,
            "state": "unreachable",
            "token_kind": tok_kind,
            "login": "",
            "scopes": [],
            "can_create_repos": False,
            "summary": f"Could not reach api.github.com: {_redact_token(str(exc)[:120], tok)}",
            "next_step": "Check your internet connection and retry.",
        }
    if r.status_code == 200:
        try:
            body = r.json() if isinstance(r.json(), dict) else {}
        except (ValueError, TypeError):
            body = {}
        login = str(body.get("login") or "?")
        scopes = _parse_oauth_scopes(dict(r.headers))
        if tok_kind == "fine_grained":
            return {
                "ok": True,
                "state": "ok_fine_grained",
                "token_kind": tok_kind,
                "login": login,
                "scopes": scopes,
                "can_create_repos": None,
                "summary": f"Token OK (@{login} · fine-grained token)",
                "next_step": "Pushing needs 'Contents: Read and write' on the repository. A fine-grained token (github_pat_...) can create repositories only with Repository access 'All repositories' and the permission 'Administration: Read and write'.",
            }
        if tok_kind == "classic":
            if "repo" in scopes:
                return {
                    "ok": True,
                    "state": "ok",
                    "token_kind": tok_kind,
                    "login": login,
                    "scopes": scopes,
                    "can_create_repos": True,
                    "summary": f"Token OK (@{login} · classic PAT with 'repo' scope)",
                    "next_step": "",
                }
            return {
                "ok": False,
                "state": "missing_scope",
                "token_kind": tok_kind,
                "login": login,
                "scopes": scopes,
                "can_create_repos": False,
                "summary": f"Token valid (@{login}), but missing 'repo' scope (scopes: {', '.join(scopes) or 'none'})",
                "next_step": "Edit your Classic PAT on GitHub -> Settings -> Developer settings -> Tokens (classic) and check 'repo'.",
            }
        return {
            "ok": True,
            "state": "ok",
            "token_kind": tok_kind,
            "login": login,
            "scopes": scopes,
            "can_create_repos": True,
            "summary": f"Token OK (@{login})",
            "next_step": "",
        }
    diag = diagnose_github_response(
        r.status_code, r.text, dict(r.headers), action="probe", token=tok
    )
    return {
        "ok": False,
        "state": diag["state"],
        "token_kind": tok_kind,
        "login": "",
        "scopes": _parse_oauth_scopes(dict(r.headers)),
        "can_create_repos": False,
        "summary": diag["reason"],
        "next_step": diag["next_step"],
    }


async def get_workspace_remote_url(workspace: str, remote: str = "origin") -> str:
    """Return the clean remote URL configured in *workspace* ('' if absent)."""
    rem = str(remote or "origin").strip()
    if not rem or rem.startswith("-"):
        return ""
    r = await _git_run(workspace, "git", "remote", "get-url", rem, timeout=10)
    if r.returncode != 0:
        return ""
    return _strip_url_creds((r.stdout or "").strip())


def _url_host(url: str) -> str:
    u = _strip_url_creds(url).strip()
    if not u:
        return ""
    if "://" in u:
        auth = u.split("://", 1)[1].split("/", 1)[0]
        host = auth.rsplit("@", 1)[-1].split(":", 1)[0].strip()
        return host.lower()
    if (
        ":" in u
        and not (len(u) >= 2 and u[1] == ":" and u[0].isalpha())
        and not u.startswith(("/", "\\", "."))
    ):
        left = u.split(":", 1)[0]
        host = left.rsplit("@", 1)[-1].strip()
        if host and not any(ch in host for ch in ("/", "\\", " ", "\t")):
            return host.lower()
    return ""


def github_token_allowed() -> bool:
    """True when the Git panel token belongs to github.com (and may go to its API)."""
    return _token_host_ok("https://github.com/")


def _token_host_ok(remote_url: str) -> bool:
    """The Git panel token belongs to the host of the configured repository
    URL (github.com when none is set). It is never sent to another host: a
    workspace origin elsewhere pushes with git's own credentials."""
    host = _url_host(remote_url)
    if not host:
        return False
    _repo = str((_load_settings() or {}).get("git_repo_url", "") or "").strip()
    if _repo:
        _allowed = _url_host(_repo)
        if not _allowed:
            return False
    else:
        _allowed = "github.com"
    return host == _allowed


def _build_auth_url(remote_url: str, username: str, token: str) -> str:
    """Build an inline auth URL for ONE git push invocation (never persisted)."""
    u = _strip_url_creds(remote_url).rstrip("/")
    if not u:
        return ""
    tok = str(token or "").strip()
    if u.startswith("https://") and tok and _token_host_ok(u):
        from urllib.parse import quote as _url_quote
        usr = str(username or "").strip() or "x-access-token"
        return f"https://{_url_quote(usr, safe='')}:{_url_quote(tok, safe='')}@{u[len('https://'):]}"
    return u


def _push_url() -> str:
    """Inline push URL from global git_repo_url (legacy fallback only)."""
    _s = _load_settings() or {}
    _repo = str(_s.get("git_repo_url", "") or "").strip().rstrip("/")
    _user = str(_s.get("git_username", "") or "").strip()
    _token = str(_s.get("git_token", "") or "").strip()
    if not (_repo and _user and _token) or not _repo.startswith("https://"):
        return ""
    return _build_auth_url(_repo, _user, _token)


async def push_after_commit(workspace: str) -> str:
    """Auto-push HEAD after a successful hivemind commit.

    Resolves the current workspace's own `origin` remote first (never pushes
    workspace A to workspace B's global git_repo_url). Falls back to global
    `git_repo_url` only when the workspace has no `origin` remote configured.
    """
    if not _git_auto_push_enabled():
        return ""
    _block = auto_commit_block_reason(workspace)
    if _block:
        return f"ℹ️ auto-push skipped: {_block}"
    _s = _load_settings() or {}
    _user = str(_s.get("git_username", "") or "").strip()
    _token = str(_s.get("git_token", "") or "").strip()
    _ws_remote = await get_workspace_remote_url(workspace, "origin")
    if _ws_remote:
        _url = _build_auth_url(_ws_remote, _user, _token)
    else:
        _url = _push_url()
    if not _url:
        return ("ℹ️ auto-push skipped: Repository URL / Username / Token "
                "missing in the Git panel")
    _r = await _git_run(workspace, "git", "push", _url, "HEAD", timeout=120)
    if _r.returncode == 0:
        _disp = _ws_remote or _strip_url_creds(str(_s.get("git_repo_url", "") or ""))
        return f"✅ auto-pushed HEAD to {_disp or 'origin'}"
    _err = _redact_token((_r.stderr or _r.stdout or "").strip(), _token)
    return f"❌ auto-push failed: {_err[:200]}"


_SAFE_BRANCH_RE = _re.compile(r"^[A-Za-z0-9._/-]+$")


def _valid_branch_name(name: str) -> bool:
    n = str(name or "").strip()
    if not n or n.startswith("-") or n.startswith("/") or n.endswith("/") or n.endswith(".lock"):
        return False
    if ".." in n or "//" in n or "@{" in n:
        return False
    return bool(_SAFE_BRANCH_RE.fullmatch(n))


async def exec_git_push(workspace: str, branch: str = "") -> str:
    """Push a branch to the workspace's own `origin` (never forced) and
    track it there, like `git push -u origin <branch>`."""
    _block = auto_commit_block_reason(workspace)
    if _block:
        return f"ℹ️ git_push skipped: {_block}"
    rem = "origin"
    check = await _git_run(workspace, "git", "rev-parse", "--git-dir", timeout=15)
    if check.returncode != 0:
        return f"⚠️ git_push: {workspace} is not a git repository. Use git_repo(action='init') first."
    ws_url = await get_workspace_remote_url(workspace, rem)
    if not ws_url:
        return (
            "⚠️ git_push: workspace has no 'origin' remote. "
            "Create one with git_repo(action='create')."
        )
    br = str(branch or "").strip()
    if br:
        if not _valid_branch_name(br):
            return f"❌ git_push: invalid branch name '{br}'."
    else:
        br_r = await _git_run(workspace, "git", "rev-parse", "--abbrev-ref", "HEAD", timeout=15)
        br = (br_r.stdout or "").strip() if br_r.returncode == 0 else ""
        if not br or br == "HEAD":
            return "⚠️ git_push: detached HEAD — specify a branch name or switch to a branch first."
    _s = _load_settings() or {}
    _user = str(_s.get("git_username", "") or "").strip()
    _token = str(_s.get("git_token", "") or "").strip()
    auth_url = _build_auth_url(ws_url, _user, _token)
    r = await _git_run(workspace, "git", "push", auth_url, f"{br}:{br}", timeout=120)
    if r.returncode != 0:
        _err = _redact_token((r.stderr or r.stdout or "").strip(), _token)
        return f"❌ git_push failed: {_err[:300]}"
    # The push went to a URL, so git updated no tracking ref: set what
    # `push -u origin` would have set.
    await _git_run(workspace, "git", "update-ref", f"refs/remotes/{rem}/{br}", br, timeout=15)
    await _git_run(workspace, "git", "config", f"branch.{br}.remote", rem, timeout=15)
    await _git_run(workspace, "git", "config", f"branch.{br}.merge", f"refs/heads/{br}", timeout=15)
    return f"✅ Pushed '{br}' to {rem} ({ws_url})"


async def exec_git_branch(
    workspace: str,
    action: str = "list",
    name: str = "",
    switch: bool = True,
) -> str:
    """List, create, or switch local git branches safely (no force/delete)."""
    check = await _git_run(workspace, "git", "rev-parse", "--git-dir", timeout=15)
    if check.returncode != 0:
        return f"⚠️ git_branch: {workspace} is not a git repository."
    act = str(action or "list").strip().lower()
    if act == "list":
        r = await _git_run(workspace, "git", "branch", "--list", "--no-color", "-v", timeout=15)
        if r.returncode != 0:
            return f"❌ git_branch list failed: {(r.stderr or '').strip()[:200]}"
        return (r.stdout or "").strip() or "(no branches yet)"
    br = str(name or "").strip()
    if not _valid_branch_name(br):
        return f"❌ git_branch: invalid branch name '{br}'."
    # `git switch`, not `git checkout <name>`: checkout falls back to a PATH
    # of that name and silently overwrites its uncommitted changes.
    if act == "create":
        cmd = ("git", "switch", "-c", br) if switch else ("git", "branch", br)
        r = await _git_run(workspace, *cmd, timeout=30)
        if r.returncode != 0:
            return f"❌ git_branch create failed: {(r.stderr or '').strip()[:200]}"
        return f"✅ Created{' and switched to' if switch else ''} branch '{br}'"
    if act == "switch":
        r = await _git_run(workspace, "git", "switch", br, timeout=30)
        if r.returncode != 0:
            return f"❌ git_branch switch failed: {(r.stderr or '').strip()[:200]}"
        return f"✅ Switched to branch '{br}'"
    return f"⚠️ git_branch: unknown action '{act}' (use create or switch)"


async def exec_git_commit(message: str, workspace: str,
                          files: list[str] | None = None) -> str:

    # CREDENTIAL GATE (2026-10-03): this is the single funnel for ALL
    # HiveMind-initiated commits - the per-chunk/final auto-commit AND the
    # git_commit TOOLCALL (tools/handlers/git_tools.py). The toolcall path
    # used to bypass auto_commit_block_reason: without panel credentials the
    # commit still ran, attributed to whatever machine-global git config
    # existed (the 2026-09-26 incident class, toolcall variant). The gate
    # lives here so both paths share it; the auto-commit path checks it
    # earlier as well, which is idempotent.
    _block = auto_commit_block_reason(workspace)
    if _block:
        return f"ℹ️ git_commit skipped: {_block}"

    check = await _git_run(workspace, "git", "rev-parse", "--git-dir")
    if check.returncode != 0:
        return f"⚠️ git_commit: {workspace} is not a git repository. No commit."

    await ensure_commit_identity(workspace)

    status = await _git_run(workspace, "git", "status", "--porcelain")
    if not status.stdout.strip():
            return "ℹ️ git_commit: No changes to commit."

    if not files:
        # NO `git add -A` (2026-10-14 policy, enforced 2026-11-03): the old
        # allow_add_all=True default kept a bare `git add -A` + commit branch
        # that no production caller used - exactly the index sweep the
        # gravSandbox incident banned. Scoping to the run's files is the only
        # staging strategy now; a call without a file list refuses.
        return "ℹ️ git_commit: no file list — refusing to commit the whole index."

    _existing = await _paths_on_disk_or_head(workspace, files)
    if not _existing:
        return "ℹ️ git_commit: none of the listed files exist — no commit."
    # RUN-SCOPED COMMIT (2026-10-14, security fix): `git commit -- paths`
    # commits ONLY those paths and ignores everything else in the index.
    # The previous `git add -- files` + bare `git commit` committed the
    # WHOLE index — foreign already-staged work (the owner's, in the
    # gravSandbox incident: 1186 files / 819k lines) was swept into the
    # run's chunk commit.
    # GIT-AUDIT P1-1 (2026-11-01): the scoped add must stay —
    # `git commit -- paths` matches TRACKED paths only, so a run's
    # brand-new files failed with "pathspec did not match" and nothing
    # was committed. Scoping the add to exactly the run's files keeps
    # the foreign-index protection AND commits new files.
    add_result = await _git_run(workspace, "git", "add", "--", *_existing)
    if add_result.returncode != 0:
        return f"❌ git add failed: {add_result.stderr.strip()}"
    _subject = (message.splitlines()[0].strip() if message else "")[:100] or "hivemind: update"
    commit_result = await _git_run(
        workspace, "git", "commit", "-m", _subject, "--", *_existing)
    if commit_result.returncode != 0:
        _err = commit_result.stderr.strip()
        if "nothing to commit" in _err.lower() or "no changes added" in _err.lower():
            return "ℹ️ git_commit: no changes in the listed files — no commit."
        return f"❌ git commit failed: {_err}"
    hash_result = await _git_run(workspace, "git", "rev-parse", "--short", "HEAD")
    short_hash = hash_result.stdout.strip()
    return f"✅ Committed: [{short_hash}] {_subject}"


# ── 2.1 GIT-CHECKPOINTS (hidden snapshot refs under refs/hivemind/checkpoints/) ─
# Checkpoints are stored as hidden snapshot refs so they NEVER add empty or
# synthetic commits to HEAD / git log and are NEVER pushed to remotes.
# Legacy `hivemind: checkpoint:` commits on HEAD remain readable/restorable.

_CHECKPOINT_REF_PREFIX = "refs/hivemind/checkpoints/"
_MAX_HIDDEN_CHECKPOINTS = 50
# Checkpoint ref names sort in creation order (newest = last by name). The
# commit date only has seconds, so several checkpoints in one second could
# not be ordered by it.
_CP_SORT = "--sort=-refname"
_last_cp_stamp = [""]


def _checkpoint_stamp() -> str:
    import time as _time
    ns = _time.time_ns()
    stamp = _time.strftime("%Y%m%d-%H%M%S", _time.localtime(ns // 1_000_000_000)) + f"-{ns % 1_000_000_000:09d}"
    if stamp <= _last_cp_stamp[0]:
        stamp = _last_cp_stamp[0][:-9] + f"{int(_last_cp_stamp[0][-9:]) + 1:09d}"
    _last_cp_stamp[0] = stamp
    return stamp


async def _is_hidden_checkpoint_hash(workspace: str, sha: str) -> str | None:
    """Return the hidden checkpoint refname if *sha* matches a ref under
    refs/hivemind/checkpoints/, else None."""
    tgt = str(sha or "").strip().lower()
    if not tgt:
        return None
    r = await _git_run(
        workspace, "git", "for-each-ref",
        "--format=%(objectname)%09%(refname)", _CHECKPOINT_REF_PREFIX,
        timeout=15,
    )
    if r.returncode != 0:
        return None
    for line in (r.stdout or "").splitlines():
        obj, _, refname = line.partition("\t")
        if obj and (obj.lower() == tgt or obj.lower().startswith(tgt)):
            return refname.strip()
    return None


async def _prune_hidden_checkpoints(workspace: str) -> None:
    """Keep at most _MAX_HIDDEN_CHECKPOINTS newest hidden checkpoint refs."""
    r = await _git_run(
        workspace, "git", "for-each-ref",
        _CP_SORT, "--format=%(refname)", _CHECKPOINT_REF_PREFIX,
        timeout=15,
    )
    if r.returncode != 0:
        return
    refs = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
    for old_ref in refs[_MAX_HIDDEN_CHECKPOINTS:]:
        await _git_run(workspace, "git", "update-ref", "-d", old_ref, timeout=10)


async def exec_git_checkpoint(label: str, workspace: str,
                              files: list[str] | None = None) -> str:
    """Create a hidden snapshot ref under refs/hivemind/checkpoints/ without
    moving HEAD or adding commits to the branch history."""
    _block = auto_commit_block_reason(workspace)
    if _block:
        return f"ℹ️ checkpoint skipped: {_block}"

    check = await _git_run(workspace, "git", "rev-parse", "--git-dir")
    if check.returncode != 0:
        return ""
    await ensure_commit_identity(workspace)
    head = await _git_run(workspace, "git", "rev-parse", "--verify", "HEAD")
    if head.returncode != 0:
        return ""
    head_sha = (head.stdout or "").strip()
    status = await _git_run(workspace, "git", "status", "--porcelain")
    msg = f"{_checkpoint_marker()} {label}"[:100]

    snap_sha = ""
    if (status.stdout or "").strip():
        st = await _git_run(workspace, "git", "stash", "create", msg, timeout=30)
        if st.returncode == 0 and (st.stdout or "").strip():
            snap_sha = (st.stdout or "").strip()
    if not snap_sha:
        ct = await _git_run(
            workspace, "git", "commit-tree", "HEAD^{tree}",
            "-p", head_sha, "-m", msg, timeout=15,
        )
        if ct.returncode != 0 or not (ct.stdout or "").strip():
            return ""
        snap_sha = (ct.stdout or "").strip()

    slug = _re.sub(r"[^a-zA-Z0-9._-]+", "-", str(label or "cp").strip()).strip("-")[:24] or "cp"
    refname = f"{_CHECKPOINT_REF_PREFIX}{_checkpoint_stamp()}-{snap_sha[:6]}-{slug}"
    upd = await _git_run(workspace, "git", "update-ref", refname, snap_sha, timeout=15)
    if upd.returncode != 0:
        return ""
    await _prune_hidden_checkpoints(workspace)
    return f"[checkpoint {snap_sha[:7]}: {label[:50]}]"


async def get_last_checkpoint(workspace: str) -> str | None:
    """Latest checkpoint hash (hidden snapshot ref first, then legacy HEAD commit)."""
    r_ref = await _git_run(
        workspace, "git", "for-each-ref",
        _CP_SORT, "--format=%(objectname)", _CHECKPOINT_REF_PREFIX,
        timeout=15,
    )
    if r_ref.returncode == 0:
        for line in (r_ref.stdout or "").splitlines():
            h = line.strip()
            if h:
                anc = await _git_run(
                    workspace, "git", "merge-base", "--is-ancestor", f"{h}^1", "HEAD",
                    timeout=10,
                )
                if anc.returncode == 0:
                    return h
    r = await _git_run(workspace, "git", "log", "--pretty=%H %s", "-n", "80",
                       timeout=30)
    if r.returncode != 0:
        return None
    marker = _checkpoint_marker().lower()
    for line in r.stdout.strip().splitlines():
        if not line:
            continue
        h, _, subj = line.partition(" ")
        if subj.strip().lower().startswith(marker):
            return h.strip()
    return None


async def list_checkpoints(workspace: str, limit: int = 20) -> list[dict]:
    """Checkpoint snapshots & legacy commits for the review panel, newest first."""
    try:
        n = max(1, min(100, int(limit or 20)))
    except (TypeError, ValueError):
        n = 20
    marker = _checkpoint_marker()
    marker_low = marker.lower()
    marker_len = len(marker)
    seen: set[str] = set()
    out: list[dict] = []

    def _clean_label(subj: str) -> str:
        s = subj.strip()
        if s.lower().startswith(marker_low):
            return s[marker_len:].strip()[:120]
        # `git stash create` prefixes "On <branch>: <msg>"
        if ": " in s:
            _, _, rest_s = s.partition(": ")
            if rest_s.lower().startswith(marker_low):
                return rest_s[marker_len:].strip()[:120]
        return s[:120]

    r_ref = await _git_run(
        workspace, "git", "for-each-ref",
        _CP_SORT,
        "--format=%(objectname)%09%(committerdate:unix)%09%(contents:subject)",
        _CHECKPOINT_REF_PREFIX,
        timeout=20,
    )
    if r_ref.returncode == 0:
        for line in (r_ref.stdout or "").splitlines():
            h, _, rest = line.partition("\t")
            ts, _, subj = rest.partition("\t")
            h = h.strip()
            if not h or h in seen:
                continue
            seen.add(h)
            out.append({
                "hash": h,
                "short": h[:10],
                "ts": int(ts) if str(ts).isdigit() else 0,
                "label": _clean_label(subj),
                "kind": "snapshot",
            })

    r = await _git_run(workspace, "git", "log",
                       "--pretty=%H%x09%at%x09%s", "-n", "200", timeout=30)
    if r.returncode == 0:
        for line in r.stdout.splitlines():
            h, _, rest = line.partition("\t")
            ts, _, subj = rest.partition("\t")
            h = h.strip()
            if not h or h in seen or not subj.strip().lower().startswith(marker_low):
                continue
            seen.add(h)
            out.append({
                "hash": h,
                "short": h[:10],
                "ts": int(ts) if str(ts).isdigit() else 0,
                "label": _clean_label(subj),
                "kind": "legacy",
            })

    out.sort(key=lambda item: int(item.get("ts") or 0), reverse=True)
    return out[:n]


async def exec_git_restore_checkpoint(workspace: str, target: str) -> str:
    """Restore tracked files to a specific checkpoint (hidden snapshot ref or legacy commit).

    Only checkpoint targets are accepted. A safety stash snapshot is created
    first so a restore can never silently destroy uncommitted tracked work;
    untracked files are left in place (documented limitation).
    """
    tgt = str(target or "").strip()
    if not _SHA_RE.fullmatch(tgt):
        return "❌ restore: target must be a 7-40 character git hash"
    hidden_ref = await _is_hidden_checkpoint_hash(workspace, tgt)
    if hidden_ref:
        safety = await _git_run(workspace, "git", "stash", "create",
                                "checkpoint restore safety snapshot", timeout=30)
        safety_sha = safety.stdout.strip() if safety.returncode == 0 else ""
        co = await _git_run(workspace, "git", "checkout", tgt, "--", ".", timeout=60)
        if co.returncode != 0:
            return f"❌ restore: checkout failed: {co.stderr.strip()[:300]}"
        msg = f"restored to checkpoint [{tgt[:7]}] (branch history unchanged)"
        if safety_sha:
            msg += (f"; safety snapshot {safety_sha[:10]} "
                    f"(recover with: git stash apply {safety_sha[:10]})")
        return msg
    subj = await _git_run(workspace, "git", "show", "-s", "--format=%s", tgt,
                          timeout=15)
    if subj.returncode != 0 or not _is_checkpoint_subject(subj.stdout):
        return "❌ restore: target is not a checkpoint commit"
    safety = await _git_run(workspace, "git", "stash", "create",
                            "checkpoint restore safety snapshot", timeout=30)
    safety_sha = safety.stdout.strip() if safety.returncode == 0 else ""
    reset = await _git_run(workspace, "git", "reset", "--hard", tgt, timeout=60)
    if reset.returncode != 0:
        return f"❌ restore: reset failed: {reset.stderr.strip()[:300]}"
    h = await _git_run(workspace, "git", "rev-parse", "--short", "HEAD")
    msg = f"restored to checkpoint [{h.stdout.strip()}]"
    if safety_sha:
        msg += (f"; safety snapshot {safety_sha[:10]} "
                f"(recover with: git stash apply {safety_sha[:10]})")
    return msg


async def _find_fold_base(workspace: str) -> str | None:
    r = await _git_run(workspace, "git", "log", "--pretty=%H %s", "-n", "200")
    if r.returncode != 0:
        return None
    marker_low = _checkpoint_marker().lower()
    for line in r.stdout.strip().splitlines():
        if not line:
            continue
        h, _, subj = line.partition(" ")
        if not _is_checkpoint_subject(subj, marker_low):
            return h.strip()
    return None


async def exec_git_squash_checkpoints(message: str, workspace: str,
                                      consolidate_only: bool = False,
                                      files: list[str] | None = None) -> str:

    check = await _git_run(workspace, "git", "rev-parse", "--git-dir")
    if check.returncode != 0:
        return ""

    if consolidate_only:
        _block = auto_commit_block_reason(workspace)
        if _block:
            return f"ℹ️ checkpoint consolidation skipped: {_block}"
    await ensure_commit_identity(workspace)

    cp_count = 0
    _cp_shas: list[str] = []
    _marker_low = _checkpoint_marker().lower()
    log = await _git_run(workspace, "git", "log", "--pretty=%H%x09%s", "-n", "200")
    for _row in log.stdout.strip().splitlines():
        _sha, _, subj = _row.partition("\t")
        if subj and _is_checkpoint_subject(subj, _marker_low):
            cp_count += 1
            _cp_shas.append(_sha)
        else:
            break
    if cp_count == 0:
        return ""

    # B4 (audit 2026-11-03): the fold scope is what the checkpoint commits
    # actually touched. The old no-list branch ran `git add -A` + a
    # pathspec-less commit, sweeping foreign staged/untracked work in.
    _cp_files: set[str] = set()
    for _sha in _cp_shas:
        _show = await _git_run(workspace, "git", "show", "--pretty=format:",
                               "--name-only", _sha)
        _cp_files.update(x.strip() for x in _show.stdout.splitlines() if x.strip())

    base = await _find_fold_base(workspace)
    if base is None:
        root = await _git_run(workspace, "git", "rev-list", "--max-parents=0", "HEAD")
        roots = root.stdout.strip().splitlines()
        if not roots or cp_count <= 1:
            return ""
        target_base = roots[-1].strip()
    else:
        target_base = base

    # Validate arguments and non-empty scope against target_base BEFORE running
    # `git reset --soft` — otherwise an empty/invalid scope leaves HEAD
    # permanently reset and destroys checkpoints.
    if consolidate_only:
        _candidates = list(files) if files else sorted(_cp_files)
        _fold_scope = await _paths_on_disk_or_head(
            workspace, _candidates, ref=target_base
        )
        if not _fold_scope:
            return ("ℹ️ squash-consolidate: none of the checkpoint/run files "
                    "exist — nothing to fold.")
        _scope = _fold_scope
    else:
        if not files:
            return ("ℹ️ squash: no run file list — refusing to fold the whole "
                    "index (2026-10-14 policy).")
        _scope = await _paths_on_disk_or_head(
            workspace, list(files), ref=target_base
        )
        if not _scope:
            return "ℹ️ squash: none of the run files exist — nothing to fold."
        _fold_scope = _scope

    reset = await _git_run(workspace, "git", "reset", "--soft", target_base)
    if reset.returncode != 0:
        return f"❌ squash: git reset failed: {reset.stderr.strip()}"

    if consolidate_only:
        msg = f"{_checkpoint_marker()} session consolidated ({cp_count} checkpoints)"
        # Deletions are already staged by the soft reset; `git add` on a
        # missing path is a pathspec error, so only existing files are added.
        _add_list = [f for f in _fold_scope if (Path(workspace) / f).exists()]
        if _add_list:
            add = await _git_run(workspace, "git", "add", "-A", "--", *_add_list)
            if add.returncode != 0:
                return f"❌ git add failed: {add.stderr.strip()}"
        staged = await _git_run(workspace, "git", "diff", "--cached",
                                "--name-only", "--", *_fold_scope)
        cc = await _git_run(workspace, "git", "commit", "-m", msg[:72],
                            *(["--allow-empty"] if not staged.stdout.strip() else []),
                            "--", *_fold_scope)
        if cc.returncode != 0:
            return f"❌ squash-consolidate failed: {cc.stderr.strip()}"
        return f"✅ {cp_count} checkpoints consolidated"

    _add_list = [f for f in _scope if (Path(workspace) / f).exists()]
    if _add_list:
        add = await _git_run(workspace, "git", "add", "-A", "--", *_add_list)
        if add.returncode != 0:
            return f"❌ git add failed: {add.stderr.strip()}"
    staged = await _git_run(workspace, "git", "diff", "--cached",
                            "--name-only", "--", *_scope)
    if not staged.stdout.strip():
        # nothing of ours to fold — NEVER hard-reset here: the soft reset
        # above moved foreign work into the index and a --hard would wipe
        # foreign UNSTAGED edits with it (probed data loss).
        await _git_run(workspace, "git", "reset")
        return ""
    cc = await _git_run(workspace, "git", "commit", "-m", message[:72], "--", *_scope)
    if cc.returncode != 0:
        return f"❌ squash-commit failed: {cc.stderr.strip()}"
    h = await _git_run(workspace, "git", "rev-parse", "--short", "HEAD")
    return f"✅ Committed (checkpoints folded): [{h.stdout.strip()}] {message[:72]}"


async def _files_new_since_cp(workspace: str, cp_hash: str) -> list[str]:
    d = await _git_run(workspace, "git", "diff", "--name-only", cp_hash)
    changed = {l for l in d.stdout.strip().splitlines() if l}
    u = await _git_run(workspace, "git", "ls-files", "--others",
                       "--exclude-standard")
    untracked = {l for l in u.stdout.strip().splitlines() if l}

    new_files = []
    for rel in sorted(changed | untracked):
        exists_at_cp = await _git_run(workspace, "git", "cat-file", "-e",
                                      f"{cp_hash}:{rel}")
        if exists_at_cp.returncode != 0:
            new_files.append(rel)
    return new_files


async def file_changed_since(workspace: str, cp_hash: str, rel_path: str) -> bool:
    r = await _git_run(workspace, "git", "diff", "--name-only", cp_hash,
                       "--", rel_path)
    return r.returncode == 0 and bool(r.stdout.strip())


def _undo_backup_root(workspace: str) -> Path:
    """Where undo_full moves untracked files (P1, deep audit 2026-11-03).

    A linked worktree has `.git` as a FILE, so a backup under .git is not
    possible there; fall back to the temp dir instead of deleting the file.
    """
    import tempfile as _tempfile
    import time as _time
    _stamp = _time.strftime("%Y%m%d-%H%M%S") + f"-{_os.getpid()}"
    _git_dir = Path(workspace) / ".git"
    if _git_dir.is_dir():
        return _git_dir / "hive_undo_backup" / _stamp
    return Path(_tempfile.gettempdir()) / "hivemind_undo_backup" / _stamp


async def exec_git_undo_full(workspace: str) -> str:

    cp = await get_last_checkpoint(workspace)
    if not cp:
        return ""
    added = await _files_new_since_cp(workspace, cp)
    # GIT-AUDIT P1-4 (2026-11-01): reset --hard destroyed ALL uncommitted
    # work since the checkpoint, and undo_last is deliberately un-gated —
    # a model could silently wipe the owner's uncommitted changes. Capture
    # a stash snapshot first (dangling commit, working tree untouched);
    # the result names it so the destruction is always recoverable.
    _safety = await _git_run(workspace, "git", "stash", "create",
                             "undo_last safety snapshot")
    _safety_sha = _safety.stdout.strip() if _safety.returncode == 0 else ""
    _is_hidden = bool(await _is_hidden_checkpoint_hash(workspace, cp))
    if _is_hidden:
        co = await _git_run(workspace, "git", "checkout", cp, "--", ".")
        if co.returncode != 0:
            return f"❌ undo: checkout failed: {co.stderr.strip()}"
    else:
        reset = await _git_run(workspace, "git", "reset", "--hard", cp)
        if reset.returncode != 0:
            return f"❌ undo: reset failed: {reset.stderr.strip()}"
    # B5 (audit 2026-11-03): the untracked cleanup could not tell a file the
    # run created from one the user had before it — stash create covers
    # tracked changes only, so unlinking destroyed user data. Move them into
    # .git/hive_undo_backup instead (outside the worktree, ignored by git).
    _backup_root = _undo_backup_root(workspace)
    _backed_up = 0
    removed = []
    for rel in added:
        p = Path(workspace) / rel
        try:
            tracked = await _git_run(workspace, "git", "ls-files",
                                     "--error-unmatch", "--", rel)
            if p.is_file() and tracked.returncode != 0:
                try:
                    _dst = _backup_root / rel
                    _dst.parent.mkdir(parents=True, exist_ok=True)
                    p.replace(_dst)
                    _backed_up += 1
                except OSError:
                    # Never delete: keep the content next to the original.
                    try:
                        p.rename(p.with_name(p.name + ".undo-bak"))
                    except OSError:
                        pass
                removed.append(rel)
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError, TypeError) as exc:
            logger.debug("git undo: untracked file %s not backed up: %s", rel, exc)
    h = await _git_run(workspace, "git", "rev-parse", "--short", "HEAD")
    msg = f"restored to checkpoint [{h.stdout.strip()}]"
    if _backed_up:
        msg += (f"; {_backed_up} untracked file(s) backed up to "
                f"{_backup_root}")
    if removed:
        msg += f"; removed new files: {', '.join(removed[:8])}"
    if _safety_sha:
        msg += (f"; safety snapshot {_safety_sha[:10]} "
                f"(recover with: git stash apply {_safety_sha[:10]})")
    return msg


async def exec_git_undo_file(workspace: str, abs_path: str, *, allow_untracked_remove: bool = True) -> str:

    cp = await get_last_checkpoint(workspace)
    if not cp:
        return ""
    rel = _os.path.relpath(abs_path, workspace).replace("\\", "/")
    tracked_changed = await file_changed_since(workspace, cp, rel)
    untracked = await _git_run(workspace, "git", "ls-files", "--others",
                               "--exclude-standard", "--", rel)
    is_untracked = bool(untracked.stdout.strip())
    if not tracked_changed and not is_untracked:
        return ""
    exists_at_cp = await _git_run(workspace, "git", "cat-file", "-e", f"{cp}:{rel}")
    if exists_at_cp.returncode == 0:
        co = await _git_run(workspace, "git", "checkout", cp, "--", rel)
        if co.returncode != 0:
            return f"❌ undo-file: checkout failed: {co.stderr.strip()}"
        return f"restored '{rel}' from checkpoint"
    if not allow_untracked_remove:
        return ""
    p = Path(abs_path)
    if p.exists():
        _backup_root = _undo_backup_root(workspace)
        try:
            _dst = _backup_root / rel
            _dst.parent.mkdir(parents=True, exist_ok=True)
            p.replace(_dst)
            return f"moved untracked '{rel}' to backup ({_dst})"
        except OSError:
            _bak = p.with_name(p.name + ".undo-bak")
            try:
                p.rename(_bak)
                return f"moved untracked '{rel}' to backup ({_bak})"
            except OSError:
                return ""
    return ""


# DEAD CODE REMOVED (2026-11-03 audit): get_git_diff_ctx(_async) and
# get_git_log_oneline(_async) had no caller anywhere (only a dead import in
# server.py, also removed) - each was additionally a sync+async double of the
# other. git status/log for the model goes through the git_status tool
# (tools/handlers/git_tools.py), for the panel through /git/detail.


# ── v0.96.5: Additional Git Operations ──────────────────────────────────────

async def exec_git_reset(workspace: str, target: str = "HEAD", hard: bool = False) -> str:
    """Reset workspace to target commit/branch. If hard=True, discards all uncommitted changes.
    Use with caution — hard reset cannot be undone."""
    target = str(target or "").strip()
    if not target or target.startswith("-"):
        return "❌ git_reset: invalid target ref."
    check = await _git_run(workspace, "git", "rev-parse", "--git-dir", timeout=30)
    if check.returncode != 0:
        return f"⚠️ git_reset: {workspace} is not a git repository."

    mode = "--hard" if hard else "--soft"
    result = await _git_run(workspace, "git", "reset", mode, target, timeout=30)
    if result.returncode != 0:
        return f"❌ git reset {mode} {target} failed: {result.stderr.strip()}"
    return f"✅ Reset {mode} → {target}"


async def exec_git_checkout(workspace: str, target: str) -> str:
    """Checkout a branch or restore files. Supports branch switching and file restoration."""
    target = str(target or "").strip()
    if not target or target.startswith("-"):
        return "❌ git_checkout: invalid target ref or path."
    check = await _git_run(workspace, "git", "rev-parse", "--git-dir", timeout=30)
    if check.returncode != 0:
        return f"⚠️ git_checkout: {workspace} is not a git repository."

    result = await _git_run(workspace, "git", "checkout", target, timeout=30)
    if result.returncode != 0:
        return f"❌ git checkout {target} failed: {result.stderr.strip()}"
    return f"✅ Checkout → {target}"


async def exec_git_stash(workspace: str, action: str = "push", message: str = "") -> str:
    """Git stash operations: push, pop, list, drop.
    action: 'push' (default), 'pop', 'list', 'drop'"""
    check = await _git_run(workspace, "git", "rev-parse", "--git-dir", timeout=30)
    if check.returncode != 0:
        return f"⚠️ git_stash: {workspace} is not a git repository."

    if action == "push":
        cmd = ["git", "stash", "push"]
        if message:
            cmd.extend(["-m", message])
        result = await _git_run(workspace, *cmd, timeout=30)
        if result.returncode != 0:
            return f"❌ git stash push failed: {result.stderr.strip()}"
        return f"✅ Stash created" + (f": {message}" if message else "")
    elif action == "pop":
        result = await _git_run(workspace, "git", "stash", "pop", timeout=30)
        if result.returncode != 0:
            return f"❌ git stash pop failed: {result.stderr.strip()}"
        return f"✅ Stash applied (popped)"
    elif action == "list":
        result = await _git_run(workspace, "git", "stash", "list", timeout=30)
        return result.stdout.strip() or "No stashes available."
    elif action == "drop":
        result = await _git_run(workspace, "git", "stash", "drop", timeout=30)
        if result.returncode != 0:
            return f"❌ git stash drop failed: {result.stderr.strip()}"
        return f"✅ Latest stash deleted"
    else:
        return f"⚠️ Unknown stash action: {action} (push/pop/list/drop)"


async def exec_git_status_detailed(workspace: str) -> dict:
    """Returns detailed git status as dict: branch, staged, unstaged, untracked, stash_count."""
    check = await _git_run(workspace, "git", "rev-parse", "--git-dir", timeout=15)
    if check.returncode != 0:
        return {"valid": False}

    branch_r = await _git_run(workspace, "git", "rev-parse", "--abbrev-ref",
                              "HEAD", timeout=15)
    branch = branch_r.stdout.strip() if branch_r.returncode == 0 else "?"

    status_r = await _git_run(workspace, "git", "status", "--porcelain", timeout=15)
    _raw_status = status_r.stdout or ""
    lines = (_raw_status.rstrip("\r\n").replace("\r\n", "\n").split("\n")
             if _raw_status.strip() else [])
    staged = [l[3:].strip() for l in lines
              if len(l) >= 4 and l[0] not in (" ", "?")]
    unstaged = [l[3:].strip() for l in lines
                if len(l) >= 4 and not l.startswith("??") and l[1] not in (" ", "?")]
    untracked = [l[3:].strip() for l in lines if l.startswith("??")]

    stash_r = await _git_run(workspace, "git", "stash", "list", timeout=15)
    stash_count = len(stash_r.stdout.strip().split("\n")) if stash_r.stdout.strip() else 0

    return {
        "valid": True,
        "branch": branch,
        "staged": staged[:20],
        "unstaged": unstaged[:20],
        "untracked": untracked[:20],
        "staged_count": len(staged),
        "unstaged_count": len(unstaged),
        "untracked_count": len(untracked),
        "stash_count": stash_count,
    }
