"""Shell environment: which POSIX tools really exist?

Background (external hint, Oct 21): models are often trained with GNU coreutils
and therefore write `grep -rn "foo" src/`, `head -50 x`, `sed -n`,
`awk`, `find . -name "*.py"`. On Windows these do not exist, and the agent
fails on commands that are a matter of course on Linux.

Windows Core Utils (Microsoft, official) close the gap:

    winget install Microsoft.CoreUtils

This module only checks what is available and gives the prompts one honest
line: either "these tools work in run_bash" or "use the HiveMind tools".

SHELL-TRUTH (2026-12-09): what counts is the shell run_bash STARTS, not the
PATH of the server process. Git for Windows puts only `Git\\cmd` on PATH while
its bash brings grep/sed/awk along in `usr\\bin` - the PATH-only probe told the
model "NO POSIX tools" next to "RUNTIME SHELL: bash", and the model burned
thinking on the contradiction.

No silent substitute commands, no flag translation - the model is supposed to
know what it is working with.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

# The commands models write most often and that Windows does NOT know out of
# the box. In PowerShell `ls`/`cat` are aliases with other flags,
# so we check for real executables via shutil.which.
POSIX_TOOLS = ("grep", "sed", "awk", "head", "tail", "find", "cat", "ls",
               "wc", "sort", "uniq", "cut", "xargs")

INSTALL_HINT = "winget install Microsoft.CoreUtils"

# Windows PowerShell resolves these to its own cmdlets before any .exe.
_PS_ALIASES = ("cat", "ls", "sort")


def _on_path(name: str) -> bool:
    """A real POSIX tool on PATH. System32 ships a `find.exe` and `sort.exe`
    that are different programs with other flags - those do not count."""
    hit = shutil.which(name)
    return bool(hit) and "system32" not in str(hit).lower()


def _bash_tool_dirs(bash_path: str) -> list[Path]:
    """Where a Windows bash keeps its tools: next to it (usr/bin/bash.exe) or
    in <root>/usr/bin (Git's bin/bash.exe is only a launcher)."""
    parent = Path(bash_path).parent
    return [parent, parent.parent / "usr" / "bin"]


def available(bash_path: str = "") -> dict[str, bool]:
    """{tool: found} for the common POSIX commands; with *bash_path* the tools
    which that Windows bash brings along count as well."""
    dirs = _bash_tool_dirs(bash_path) if bash_path else []
    return {name: _on_path(name) or any((d / f"{name}.exe").is_file() for d in dirs)
            for name in POSIX_TOOLS}


def coreutils_present() -> bool:
    """True when the most important core commands exist as real programs."""
    have = available()
    return all(have.get(t) for t in ("grep", "sed", "awk", "find"))


def git_bash_tools_present() -> bool:
    """Git for Windows with its POSIX tools (same check as install.bat)."""
    return any(os.path.isfile(os.path.join(root, "Git", "usr", "bin", "grep.exe"))
               for root in (os.environ.get("ProgramFiles"),
                            os.environ.get("ProgramFiles(x86)")) if root)


def missing() -> list[str]:
    have = available()
    return [t for t in POSIX_TOOLS if not have[t]]


def runtime_hint(shell_mode: str = "powershell", bash_path: str = "") -> str:
    """One line for the system prompt (or '' on Linux/macOS).

    *shell_mode* / *bash_path* describe the shell run_bash really starts."""
    if sys.platform != "win32":
        return ""
    in_bash = shell_mode == "bash"
    have = available(bash_path if in_bash else "")
    present = [t for t in POSIX_TOOLS if have[t]]
    absent = [t for t in POSIX_TOOLS if not have[t]]
    if in_bash:
        if not present:
            return ""   # the shell hint already names bash; claim nothing else
        return ("run_bash runs bash on this machine and these POSIX tools work "
                "there: " + ", ".join(present) + "."
                + (" Not installed: " + ", ".join(absent) + "." if absent else ""))
    aliases = [t for t in _PS_ALIASES if have[t]]
    alias_note = (" In PowerShell " + ", ".join(f"`{t}`" for t in aliases)
                  + " are aliases for cmdlets - call "
                  + ", ".join(f"`{t}.exe`" for t in aliases)
                  + " to get the POSIX versions.") if aliases else ""
    if all(have[t] for t in ("grep", "sed", "awk", "find")):
        return ("POSIX coreutils are installed: " + ", ".join(present)
                + " work in run_bash - use them the way you were trained."
                + alias_note)
    if present:
        return ("These POSIX tools are installed and work in run_bash: "
                + ", ".join(present) + "." + alias_note
                + " NOT installed: " + ", ".join(absent)
                + " - use the HiveMind tools (search_code, read_file, "
                "find_files) or PowerShell cmdlets instead of those.")
    return ("Attention: this Windows box has NO POSIX tools ("
            + ", ".join(absent[:6]) +
            "...). `grep`, `sed`, `head`, `tail`, `find` do not exist and "
            "`ls`/`cat` are PowerShell aliases with other flags. Use the "
            "HiveMind tools (search_code, read_file, find_files) or "
            "PowerShell cmdlets (Select-String, Get-Content, Get-ChildItem).")


def current_hint() -> str:
    """runtime_hint() for the shell run_bash will use right now
    (settings.run_bash_shell + the Git Bash probe)."""
    if sys.platform != "win32":
        return ""
    from tools.handlers.exec_tools import _run_bash_shell_mode, _windows_bash_path
    mode = _run_bash_shell_mode()
    return runtime_hint(mode, _windows_bash_path() if mode == "bash" else "")


def summary() -> dict:
    """Diagnostic record (for env_check / the UI)."""
    have = available()
    return {
        "platform": sys.platform,
        "coreutils": coreutils_present(),
        "git_bash": sys.platform == "win32" and git_bash_tools_present(),
        "present": [t for t, ok in have.items() if ok],
        "missing": [t for t, ok in have.items() if not ok],
        "install": INSTALL_HINT if sys.platform == "win32" else "",
    }
