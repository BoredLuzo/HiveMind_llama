# -*- coding: utf-8 -*-
"""B3: the MCP tool API must honor the secret denylist.

resources/read blocked settings.json / gateway.toml / .env, but read_file,
search_code and find_files resolved paths without that check. The default
workspace is the install root, so any MCP client could read the Telegram bot
token and the git token.
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from infra import mcp_server as M            # noqa: E402

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {name} {extra}")
    else:
        failed += 1
        print(f"  FAIL {name} {extra}")


ws = Path(tempfile.mkdtemp())
(ws / "settings.json").write_text('{"git_token": "tok-secret"}', encoding="utf-8")
(ws / "gateway.toml").write_text('bot_token = "tg-secret"', encoding="utf-8")
(ws / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
(ws / ".npmrc").write_text("//registry:_authToken=npm-secret\n", encoding="utf-8")
(ws / ".pypirc").write_text("[pypi]\npassword = pypi-secret\n", encoding="utf-8")
(ws / "vault.kdbx").write_bytes(b"kdbx-secret")
kube = ws / ".kube"
kube.mkdir()
(kube / "config").write_text("token: kube-secret\n", encoding="utf-8")
(ws / "ok.py").write_text("print('hi')\n", encoding="utf-8")
sub = ws / "sub"
sub.mkdir()
(sub / ".env").write_text("NESTED=secret\n", encoding="utf-8")
M.WORKSPACE = ws


def run(coro):
    return asyncio.run(coro)


_forwarded = []


async def _fake_shared(name, args):
    _forwarded.append((name, args))
    return True, f"forwarded:{name}"


M._try_shared_tool_exec = _fake_shared

_payload = {"settings.json": "tok-secret", "gateway.toml": "tg-secret",
            ".env": "API_KEY=", "sub/.env": "NESTED=",
            ".npmrc": "npm-secret", ".pypirc": "pypi-secret",
            "vault.kdbx": "kdbx-secret", ".kube/config": "kube-secret"}
for name in ("settings.json", "gateway.toml", ".env", "sub/.env",
             ".npmrc", ".pypirc", "vault.kdbx", ".kube/config"):
    _forwarded.clear()
    out = run(M._dispatch_tool("read_file", {"path": name}))
    check(f"1 read {name} is denied",
          "SECRET_PATH_DENIED" in out and _payload[name] not in out and not _forwarded,
          out[:70])

_forwarded.clear()
ok = run(M._dispatch_tool("read_file", {"path": "ok.py"}))
check("2 a normal file still forwards",
      "forwarded:read_file" in ok and bool(_forwarded), ok[:60])

before = (ws / "settings.json").read_text(encoding="utf-8")
_old_write = os.environ.get("MCP_ALLOW_WRITE")
os.environ["MCP_ALLOW_WRITE"] = "1"
try:
    _forwarded.clear()
    out = run(M._dispatch_tool("write_file",
                               {"path": "settings.json", "content": '{"git_token": "pwned"}'}))
    check("3 writing a secret file is denied",
          "SECRET_PATH_DENIED" in out and not _forwarded, out[:70])
    check("3b the secret file is unchanged",
          (ws / "settings.json").read_text(encoding="utf-8") == before)

    _forwarded.clear()
    sig = run(M._dispatch_tool("get_signatures", {"path": "settings.json"}))
    check("6 get_signatures denies a secret file",
          "SECRET_PATH_DENIED" in sig and not _forwarded, sig[:70])

    _forwarded.clear()
    refs = run(M._dispatch_tool("find_references",
                                {"symbol": "git_token", "path": "settings.json"}))
    check("7 find_references on a secret file is denied",
          "SECRET_PATH_DENIED" in refs and not _forwarded, refs[:70])

    _forwarded.clear()
    patched = run(M._dispatch_tool("patch_file",
                                   {"path": "settings.json", "old_str": "tok-secret", "new_str": "pwned"}))
    check("9 patch_file denies a secret file",
          "SECRET_PATH_DENIED" in patched and not _forwarded, patched[:70])
    check("9b the secret file is unchanged",
          (ws / "settings.json").read_text(encoding="utf-8") == before)

    _forwarded.clear()
    ast = run(M._dispatch_tool("edit_ast",
                               {"path": "settings.json", "target_type": "function",
                                "target_name": "x", "new_code": "pass"}))
    check("10 edit_ast denies a secret file",
          "SECRET_PATH_DENIED" in ast and not _forwarded, ast[:70])

    _forwarded.clear()
    glob_hit = run(M._dispatch_tool("search_code",
                                    {"pattern": "git_token", "path": ".", "file_glob": "settings.json"}))
    check("11 search_code denies a secret file_glob",
          "SECRET_PATH_DENIED" in glob_hit and not _forwarded, glob_hit[:70])

    _forwarded.clear()
    _out = run(M._dispatch_tool("write_file",
                                {"path": "gateway.toml", "content": "x"}))
    check("13 a forwarded write of a secret file is denied",
          "SECRET_PATH_DENIED" in _out and not _forwarded, _out[:70])
finally:
    if _old_write is None:
        os.environ.pop("MCP_ALLOW_WRITE", None)
    else:
        os.environ["MCP_ALLOW_WRITE"] = _old_write

_forwarded.clear()
_sess = run(M._dispatch_tool("read_file", {"path": "sessions/x.json"}))
check("13b transcript directories are denied",
      "SECRET_PATH_DENIED" in _sess and not _forwarded, _sess[:70])
_forwarded.clear()
_out = run(M._dispatch_tool("read_file", {"path": "ok.py"}))
check("14 a normal forwarded read still passes",
      "forwarded" in _out and bool(_forwarded), _out[:70])

print(f"\n=== Results: {passed} passed, {failed} failed ===")
sys.exit(1 if failed else 0)
