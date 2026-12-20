"""Suite temp files stay out of the project folder and are cleaned up.

Run: python tests/test_test_tmp.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests import _test_tmp as tt  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


def _run(code: str, **env: str) -> subprocess.CompletedProcess:
    """Run *code* in a fresh Python that is not part of the current run."""
    base = {k: v for k, v in os.environ.items()
            if k not in ("HIVEMIND_TEST_TMP", "HIVEMIND_TEST_RUN_TMP")}
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**base, **env},
                          capture_output=True, text=True, timeout=60)


_HARNESS = ("import tempfile, pathlib; from tests._harness import Harness;"
            "d = tempfile.mkdtemp(prefix='w_'); pathlib.Path(d, 'f').write_text('x'); print(d)")

with tempfile.TemporaryDirectory(prefix="hm_tt_") as _td:
    base = Path(_td).resolve()

    # A wrapper that points TMP at the project must not win.
    bad = {"TMP": str(ROOT), "TEMP": str(ROOT), "TMPDIR": str(ROOT)}
    if os.name == "nt":
        r = _run("from tests._test_tmp import tmp_root; print(tmp_root())",
                 **bad, LOCALAPPDATA=str(base / "local"))
        check("TMP in the project is ignored",
              r.stdout.strip() == str(base / "local" / "Temp" / "hivemind_tests"),
              f"({r.stdout!r} {r.stderr!r})")
    else:
        r = _run("from tests._test_tmp import tmp_root; tmp_root()", **bad)
        check("TMPDIR in the project is refused", r.returncode != 0
              and "HIVEMIND_TEST_TMP" in r.stderr, f"({r.returncode} {r.stderr!r})")

    r = _run("from tests._test_tmp import tmp_root; tmp_root()",
             HIVEMIND_TEST_TMP=str(ROOT / ".tmp_tests"))
    check("a custom folder inside the project is refused",
          r.returncode != 0 and "inside the project" in r.stderr, f"({r.stderr!r})")
    check("the refused folder is not created", not (ROOT / ".tmp_tests").exists())

    # A suite started on its own uses the custom folder and leaves nothing.
    custom = base / "custom"
    r = _run(_HARNESS, HIVEMIND_TEST_TMP=str(custom))
    made = Path(r.stdout.strip() or "missing")
    check("a single suite works in HIVEMIND_TEST_TMP",
          made.is_relative_to(custom) and made.parent.name.startswith(tt.PREFIX),
          f"({r.stdout!r} {r.stderr!r})")
    check("a single suite leaves nothing behind", list(custom.iterdir()) == [])

    r = _run(_HARNESS, HIVEMIND_TEST_TMP=str(custom), **tt.child_env(str(base)))
    check("a suite inside a run keeps the folder of the run",
          Path(r.stdout.strip() or "missing").parent == base, f"({r.stdout!r} {r.stderr!r})")

    # Leftovers of killed runs go, everything else stays.
    old, fresh, foreign = (custom / n for n in ("hm_regr_old", "hm_regr_new", "my_files"))
    for d in (old, fresh, foreign):
        d.mkdir()
    (old / "ro.txt").write_text("x", encoding="utf-8")
    (old / "ro.txt").chmod(0o400)
    for d in (old, foreign):
        os.utime(d, (time.time() - 3 * 86400,) * 2)
    r = _run("from tests._test_tmp import make_run_tmp; print(make_run_tmp())",
             HIVEMIND_TEST_TMP=str(custom))
    run = Path(r.stdout.strip() or "missing")
    check("an old run folder is removed", not old.exists())
    check("a running run and foreign folders stay", fresh.is_dir() and foreign.is_dir())

    if os.name == "nt":
        child = run / "repo" / "a.txt"
        child.parent.mkdir()
        child.write_text("x", encoding="utf-8")
        check("run files are excluded from the Windows Search content index",
              all(p.stat().st_file_attributes & 0x2000 for p in (run, child.parent, child)))
    check("remove_tree reports success", tt.remove_tree(run) and not run.exists())

sys.exit(h.finish("test_tmp"))
