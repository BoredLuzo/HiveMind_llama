"""One place that decides where the suites put their temporary files.

Never inside the checkout: Windows Search indexes everything below C:\\Users
except AppData, so hundreds of short-lived git repos in the project folder make
it rewrite its index all the time. TMP/TEMP are ignored on Windows because a
wrapper or sandbox can point them at the project, and Python itself falls back
to the current folder when no temp folder is writable.

HIVEMIND_TEST_TMP moves the files elsewhere (second SSD, RAM disk).
"""
from __future__ import annotations

import atexit
import os
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PREFIX = "hm_regr_"
_STALE_SECONDS = 24 * 3600
_ACTIVE = "HIVEMIND_TEST_RUN_TMP"  # set for every child of a run
_NOT_CONTENT_INDEXED = 0x2000


def tmp_root() -> Path:
    """Folder that holds the run folders; exits when it cannot be used."""
    custom = os.environ.get("HIVEMIND_TEST_TMP", "").strip()
    if custom:
        root = Path(custom).expanduser()
    elif os.name == "nt":
        local = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        root = Path(local) / "Temp" / "hivemind_tests"
    else:
        root = Path(tempfile.gettempdir())
    root = root.resolve()
    hint = "Set HIVEMIND_TEST_TMP to a writable folder outside the project."
    if root.is_relative_to(ROOT):
        raise SystemExit(f"ERROR: test temp folder {root} is inside the project. {hint}")
    try:
        if not root.is_dir():
            root.mkdir(parents=True, exist_ok=True)
            _skip_indexing(root)
    except OSError as exc:
        raise SystemExit(f"ERROR: cannot create test temp folder {root}: {exc}. {hint}") from exc
    return root


def make_run_tmp() -> str:
    """Create the folder of one run and drop what killed runs left behind."""
    root = tmp_root()
    for old in root.glob(PREFIX + "*"):
        try:
            stale = time.time() - old.stat().st_mtime > _STALE_SECONDS
        except OSError:
            continue
        if stale:
            remove_tree(old, tries=1)
    try:
        run = tempfile.mkdtemp(prefix=PREFIX, dir=root)
    except OSError as exc:
        raise SystemExit(f"ERROR: test temp folder {root} is not writable: {exc}. "
                         "Set HIVEMIND_TEST_TMP to a writable folder outside the project.") from exc
    _skip_indexing(Path(run))
    return run


def child_env(run: str) -> dict[str, str]:
    """Variables that keep a suite and everything it starts inside *run*."""
    return {"TMP": run, "TEMP": run, "TMPDIR": run, _ACTIVE: run}


def use_run_tmp() -> None:
    """Give a suite that was started on its own the same folder and cleanup."""
    if os.environ.get(_ACTIVE):
        return
    run = make_run_tmp()
    os.environ.update(child_env(run))
    tempfile.tempdir = run
    atexit.register(remove_tree, run)


def remove_tree(path: str | Path, tries: int = 4) -> bool:
    """Delete a run folder; waits briefly for processes that still hold files."""
    def _writable_retry(func, target, _exc):
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except OSError:
            pass  # still locked: the next try or the next run gets it

    for attempt in range(tries):
        if attempt:
            time.sleep(0.5)
        shutil.rmtree(path, onexc=_writable_retry)
        if not os.path.lexists(path):
            return True
    return False


def _skip_indexing(path: Path) -> None:
    """Windows: exclude the content from Windows Search; new children inherit it."""
    if sys.platform != "win32":
        return
    import ctypes
    k32 = ctypes.windll.kernel32
    attrs = k32.GetFileAttributesW(str(path))
    if attrs != -1:
        k32.SetFileAttributesW(str(path), attrs | _NOT_CONTENT_INDEXED)
