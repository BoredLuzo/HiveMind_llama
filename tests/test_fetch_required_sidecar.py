#!/usr/bin/env python3
"""A model made of two files: one question, both files in a row, OK only if complete.

Run: python tests/test_fetch_required_sidecar.py
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "deploy")]

import fetch_models as fm  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

MAIN, PART2 = "demo-00001-of-00002.gguf", "demo-00002-of-00002.gguf"
SIZES = {MAIN: 30, "table.gguf": 50}
SPEC = {"key": "demo:1b", "desc": "demo", "repo": "demo/demo",
        "file_regex": [r"(?i)^demo-00001-of-00002\.gguf$"], "mmproj_regex": [],
        "sidecar": [{"repo": "demo/demo", "path": "table.gguf", "dest_name": PART2,
                     "size": 50, "required": True}]}


def run(on_disk: dict[str, int], failing: str = "", *flags: str, room: float = 100.0,
        in_repo: tuple = (), sha256: str = "") -> tuple[int, dict[str, int], str]:
    """Run the downloader; *failing* is the repo file whose download fails, *room* the GB
    that are free when the parts are added up."""
    free = iter((100.0, room))
    with tempfile.TemporaryDirectory() as td:
        root, models = Path(td) / "root", Path(td) / "models"
        root.mkdir()
        models.mkdir()
        for name, size in on_disk.items():
            (models / name).write_bytes(b"x" * size)

        def _download(_repo, f, dest_dir, auto_yes, dest_name=None):
            if f["path"] == failing:
                return False
            (dest_dir / (dest_name or f.get("dest_name") or f["path"])).write_bytes(b"x" * SIZES[f["path"]])
            return True

        out = io.StringIO()
        with mock.patch.multiple(
                fm, ROOT=root, SPECS=[SPEC], download_file=_download,
                disk_space_free_gb=lambda _p: next(free), _persist_models_dir=lambda _p: None,
                _seed_spec_default_profile=lambda _s: None, write_models_json=lambda _p: 0,
                _hf_lfs_sha256=lambda _r, _p: sha256,
                list_repo_files=lambda _r: [{"type": "file", "path": MAIN, "size": 30}, *in_repo]), \
                mock.patch.object(sys, "argv", ["x", "--models-dir", str(models), "--yes", *flags]), \
                contextlib.redirect_stdout(out):
            rc = fm.main()
        return rc, {p.name: p.stat().st_size for p in models.iterdir()}, out.getvalue()


BOTH = {MAIN: 30, PART2: 50}
rc, files, _ = run({})
check("fresh download gets both files", rc == 0 and files == BOTH, str(files))
rc, files, out = run({}, "table.gguf")
check("part 2 fails: reported as an error", rc == 1 and "demo:1b" in out, out[-300:])
rc, files, out = run({MAIN: 30}, "table.gguf", "--only-missing")
check("part 1 alone is reported as an error", rc == 1 and "demo:1b" in out, out[-300:])
rc, files, _ = run({MAIN: 30, PART2: 20}, "", "--only-missing")
check("half finished part 2 is completed", rc == 0 and files == BOTH, str(files))
rc, files, _ = run(BOTH, "table.gguf", "--only-missing")
check("complete model is left alone", rc == 0 and files == BOTH, str(files))
rc, files, out = run({}, "", in_repo=({"type": "file", "path": PART2, "size": 90},))
check("the table named in the catalog replaces the larger one of the repo", rc == 0 and files == BOTH, out[-300:])

# Two models with the same table: the second one takes the file that is there.
SAME = hashlib.sha256(b"x" * 50).hexdigest()
rc, files, out = run({"other-00002-of-00002.gguf": 50}, "table.gguf", sha256=SAME)
check("the same table is not downloaded twice", rc == 0 and files.get(PART2) == 50, out[-300:])
gb = lambda size: size / 1024 ** 3  # noqa: E731
rc, files, out = run({"other-00002-of-00002.gguf": 50}, "table.gguf", sha256=SAME, room=1 + gb(40))
check("nor does it need room on the disk", rc == 0 and files.get(PART2) == 50, out[-300:])
rc, files, out = run({"other-00002-of-00002.gguf": 50}, "table.gguf", sha256=SAME, room=0.5)
check("without room for the rest nothing is left behind", rc == 1 and list(files) == ["other-00002-of-00002.gguf"], out[-300:])
rc, files, out = run({"other-00002-of-00002.gguf": 50}, "table.gguf", sha256="0" * 64)
check("a different table of the same size is downloaded", rc == 1 and PART2 not in files, out[-300:])


# One question for the whole model, never one per file.
BIG = {MAIN: 15 * 1024 ** 3, "table.gguf": 21 * 1024 ** 3}


def ask(answer: str, free_gb: float = 100.0) -> tuple[int, list[str], list[str]]:
    """(exit code, questions asked, files fetched) for a 36 GB model without --yes."""
    questions: list[str] = []
    fetched: list[str] = []

    def _input(text=""):
        questions.append(text)
        return answer

    def _download(_repo, f, _dir, auto_yes, **_kw):
        if not auto_yes:
            _input(f["path"])
        fetched.append(f["path"])
        return True

    big = {**SPEC, "sidecar": [{**SPEC["sidecar"][0], "size": BIG["table.gguf"]}]}
    with tempfile.TemporaryDirectory() as td, mock.patch.multiple(
            fm, ROOT=Path(td), SPECS=[big], download_file=_download,
            disk_space_free_gb=lambda _p: free_gb, _persist_models_dir=lambda _p: None,
            _record_known_filename=lambda *_a: None,
            _seed_spec_default_profile=lambda _s: None, write_models_json=lambda _p: 0,
            list_repo_files=lambda _r: [{"type": "file", "path": MAIN, "size": BIG[MAIN]}]), \
            mock.patch.object(sys, "argv", ["x", "--models-dir", str(Path(td) / "m")]), \
            mock.patch("builtins.input", _input), contextlib.redirect_stdout(io.StringIO()):
        return fm.main(), questions, fetched


rc, asked, got = ask("y")
check("yes: one question with the total size", len(asked) == 1 and "36.0 GB" in asked[0], str(asked))
check("yes: both files back to back", rc == 0 and got == [MAIN, "table.gguf"], str(got))
rc, asked, got = ask("n")
check("no: nothing is fetched, no error", rc == 0 and len(asked) == 1 and not got, str((rc, asked, got)))
rc, asked, got = ask("y", free_gb=25.0)
check("room for one file only: nothing is fetched", rc == 1 and not got, str((rc, asked, got)))



# A failed download is an error, a declined one is not.
def single(result: bool | None) -> int:
    plain = {**SPEC, "sidecar": []}
    with tempfile.TemporaryDirectory() as td, mock.patch.multiple(
            fm, ROOT=Path(td), SPECS=[plain], download_file=lambda *_a, **_kw: result,
            disk_space_free_gb=lambda _p: 100.0, _persist_models_dir=lambda _p: None,
            _seed_spec_default_profile=lambda _s: None, write_models_json=lambda _p: 0,
            list_repo_files=lambda _r: [{"type": "file", "path": MAIN, "size": 30}]), \
            mock.patch.object(sys, "argv", ["x", "--models-dir", str(Path(td) / "m")]), \
            contextlib.redirect_stdout(io.StringIO()):
        return fm.main()


check("failed single-file download: error", single(False) == 1)
check("declined single-file download: no error", single(None) == 0)
with tempfile.TemporaryDirectory() as _td, mock.patch("builtins.input", lambda *_a: "n"), \
        contextlib.redirect_stdout(io.StringIO()):
    check("the question before a large file answers None on no",
          fm.download_file("demo/demo", {"path": MAIN, "size": 9 * 1024 ** 3}, Path(_td), False) is None)

with tempfile.TemporaryDirectory() as _td, contextlib.redirect_stdout(io.StringIO()):
    _there = {n: Path(_td) / n for n in ("other.gguf", "same.gguf")}
    _there["other.gguf"].write_bytes(b"other")
    _there["same.gguf"].write_bytes(b"table")
    with mock.patch.object(fm, "_hf_lfs_sha256", lambda *_a: hashlib.sha256(b"table").hexdigest()):
        _linked = fm._link_same_file("demo/demo", {"path": "t.gguf", "size": 5}, Path(_td) / "new.gguf", _there)
    check("a file that is already there is found among several of the same size",
          _linked and (Path(_td) / "new.gguf").read_bytes() == b"table")

sys.exit(h.finish("fetch_required_sidecar"))
