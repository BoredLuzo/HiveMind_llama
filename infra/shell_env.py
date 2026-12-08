"""Shell environment: which POSIX tools really exist?

Background (external hint, Oct 21): models are often trained with GNU coreutils
and therefore write `grep -rn "foo" src/`, `head -50 x`, `sed -n`,
`awk`, `find . -name "*.py"`. On Windows these do not exist, and the agent
fails on commands that are a matter of course on Linux.

Windows Core Utils (Microsoft, official) close the gap:

    winget install Microsoft.CoreUtils

This module only checks what is available and gives the coder prompt one
honest line: either "coreutils are there" or "use the HiveMind tools".
No silent substitute commands, no flag translation - the model is supposed to
know what it is working with.
"""
from __future__ import annotations

import shutil
import sys

# The commands models write most often and that Windows does NOT know out of
# the box. In PowerShell `ls`/`cat` are aliases with other flags,
# so we check for real executables via shutil.which.
POSIX_TOOLS = ("grep", "sed", "awk", "head", "tail", "find", "cat", "ls",
               "wc", "sort", "uniq", "cut", "xargs")

INSTALL_HINT = "winget install Microsoft.CoreUtils"


def available() -> dict[str, bool]:
    """{tool: found} for the common POSIX commands."""
    return {name: bool(shutil.which(name)) for name in POSIX_TOOLS}


def coreutils_present() -> bool:
    """True when the most important core commands exist as real programs."""
    have = available()
    return all(have.get(t) for t in ("grep", "sed", "awk", "find"))


def missing() -> list[str]:
    have = available()
    return [t for t in POSIX_TOOLS if not have[t]]


def runtime_hint() -> str:
    """One line for the system prompt (or '' on Linux/macOS)."""
    if sys.platform != "win32":
        return ""
    if coreutils_present():
        return ("POSIX coreutils are installed: grep, sed, awk, head, tail, "
                "find, cat, ls, wc work in run_bash - use them the way you "
                "were trained.")
    _miss = ", ".join(missing()[:6])
    return ("Attention: this Windows box has NO POSIX tools (" + _miss +
            "...). `grep`, `sed`, `head`, `tail`, `find` do not exist and "
            "`ls`/`cat` are PowerShell aliases with other flags. Use the "
            "HiveMind tools (search_code, read_file, find_files) or "
            "PowerShell cmdlets (Select-String, Get-Content, Get-ChildItem).")


def summary() -> dict:
    """Diagnostic record (for env_check / the UI)."""
    have = available()
    return {
        "platform": sys.platform,
        "coreutils": coreutils_present(),
        "present": [t for t, ok in have.items() if ok],
        "missing": [t for t, ok in have.items() if not ok],
        "install": INSTALL_HINT if sys.platform == "win32" else "",
    }
