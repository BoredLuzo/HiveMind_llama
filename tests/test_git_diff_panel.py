# -*- coding: utf-8 -*-
"""The Diff button of the Git panel shows every change since the last commit."""
import pathlib
import subprocess
import sys
import tempfile

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1]), str(pathlib.Path(__file__).resolve().parent)]

import _harness  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from routers import git as git_router  # noqa: E402

h = _harness.Harness()
ws = pathlib.Path(tempfile.mkdtemp(prefix="hm_diff_"))
app = FastAPI()
app.include_router(git_router.router)
client = TestClient(app)


def git(*args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false", *args],
                   cwd=ws, check=True, capture_output=True)


def diff():
    path = next(r.path for r in git_router.router.routes if r.path.endswith("/diff"))
    return client.get(path, params={"workspace": str(ws)}).json()


git("init")
(ws / "a.txt").write_text("one\n", "utf-8")
git("add", "a.txt")
first = diff()
h.check("before the first commit: the staged file is shown", first.get("ok") and "+one" in first["diff"], str(first))
git("commit", "-m", "one")
h.check("nothing changed: nothing is shown", diff()["stat"] == diff()["diff"] == "", str(diff()))
(ws / "a.txt").write_text("two\n", "utf-8")
git("add", "a.txt")
(ws / "new.txt").write_text("x\n", "utf-8")
now = diff()
h.check("a staged change is shown", "+two" in now["diff"] and "a.txt" in now["stat"], str(now))
h.check("a new file is named", "new file: new.txt" in now["stat"], str(now))
sys.exit(h.finish("git_diff_panel"))
