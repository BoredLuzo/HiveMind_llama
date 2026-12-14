# -*- coding: utf-8 -*-
"""create_shortcut.bat --quiet (the update's refresh) only rewrites a desktop
shortcut that already starts this install: it never creates one and never
takes over a shortcut of another install. Runs against a temporary desktop
(HIVEMIND_DESKTOP_DIR), never the real one. Windows only."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


def _ps(script: str, **env: str) -> str:
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True,
                         text=True, timeout=60, env={**os.environ, **env})
    return out.stdout.strip()


def _target(lnk: Path) -> str:
    return _ps("(New-Object -ComObject WScript.Shell).CreateShortcut($env:L).TargetPath", L=str(lnk))


def _make(lnk: Path, target: str) -> None:
    _ps("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:L); $s.TargetPath=$env:T; $s.Save()",
        L=str(lnk), T=target)


def _run(install: Path, desktop: Path, *args: str) -> None:
    subprocess.run(["cmd", "/c", str(install / "create_shortcut.bat"), *args], capture_output=True,
                   timeout=120, env={**os.environ, "HIVEMIND_DESKTOP_DIR": str(desktop), "HIVEMIND_NO_PAUSE": "1"},
                   stdin=subprocess.DEVNULL)


if os.name != "nt":
    check("Windows only (skipped)", True)
    sys.exit(h.finish("desktop_shortcut"))

with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    install, other, desktop = base / "install", base / "other", base / "desktop"
    for d in (install / "static", other, desktop):
        d.mkdir(parents=True)
    shutil.copy(ROOT / "create_shortcut.bat", install)
    lnk = desktop / "HiveMind.lnk"
    own = str(install / "start_hivemind.bat")

    _run(install, desktop, "--quiet")
    check("an update does not create a shortcut the user does not have", not lnk.exists())

    foreign = str(other / "start_hivemind.bat")
    _make(lnk, foreign)
    _run(install, desktop, "--quiet")
    check("an update leaves another install's shortcut alone", _target(lnk).lower() == foreign.lower(),
          _target(lnk))

    _make(lnk, own)
    (install / "static" / "favicon.ico").write_bytes(b"\0")
    _run(install, desktop, "--quiet")
    icon = _ps("(New-Object -ComObject WScript.Shell).CreateShortcut($env:L).IconLocation", L=str(lnk))
    check("an update refreshes this install's shortcut (icon)", "favicon.ico" in icon, icon)

    lnk.unlink()
    _run(install, desktop)
    check("running it by hand creates the shortcut", _target(lnk).lower() == own.lower(), _target(lnk))

sys.exit(h.finish("desktop_shortcut"))
