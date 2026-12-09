"""Shell-Umgebung: weiss der Agent, welche POSIX-Werkzeuge es gibt?

Hinweis von aussen (21.10.): Modelle sind mit GNU coreutils trainiert und
schreiben `grep -rn`, `head -50`, `sed -n`, `awk`, `find`. Auf Windows fehlen
die, und der Coder scheitert an Befehlen, die auf Linux normal sind.
Microsoft Core Utils schliessen die Luecke (`winget install Microsoft.CoreUtils`).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

from infra import shell_env as S  # noqa: E402

DUO = (ROOT / "core" / "duo_helpers.py").read_text(encoding="utf-8", errors="replace")
ENVCHECK = (ROOT / "tools" / "env_check.py").read_text(encoding="utf-8", errors="replace")

# ── 1. Probe: echte Executables, keine Aliase ───────────────────────────
real_which = S.shutil.which
try:
    S.shutil.which = lambda name: f"/usr/bin/{name}"      # alles vorhanden
    full = S.available()
    check("a complete set is reported present", all(full.values()), f"({full})")
    check("coreutils_present() is true then", S.coreutils_present() is True)
    check("nothing is missing", S.missing() == [])

    S.shutil.which = lambda name: None                    # nichts vorhanden
    empty = S.available()
    check("a bare Windows reports everything missing",
          not any(empty.values()), f"({empty})")
    check("coreutils_present() is false then", S.coreutils_present() is False)
    check("missing() lists the tools", "grep" in S.missing())

    S.shutil.which = lambda name: "/usr/bin/grep" if name in ("grep", "find") else None
    check("a partial install is not 'present'", S.coreutils_present() is False)
    check("partial: present part is reported",
          set(S.summary()["present"]) == {"grep", "find"},
          f"({S.summary()['present']})")
finally:
    S.shutil.which = real_which

# ── 2. Prompt-Zeile: ehrlich, je nach Lage ─────────────────────────────
hint_win = None
try:
    S.shutil.which = lambda name: None
    sys.platform = "win32"
    hint_win = S.runtime_hint()
    hint_full = None
    S.shutil.which = lambda name: f"/usr/bin/{name}"
    hint_full = S.runtime_hint()
    S.shutil.which = lambda name: None
    sys.platform = "linux"
    hint_linux = S.runtime_hint()
finally:
    S.shutil.which = real_which
    sys.platform = "win32"

check("missing tools produce a warning", "NO POSIX tools" in (hint_win or ""), f"({hint_win[:60]})")
check("the warning names the workaround",
      "search_code" in (hint_win or "") and "Select-String" in (hint_win or ""))
check("a full install yields a positive line", "coreutils are installed" in (hint_full or ""),
      f"({(hint_full or '')[:60]})")
check("non-Windows gets no line", hint_linux == "")

# ── 2b. SHELL-TRUTH (2026-12-09): the shell run_bash starts decides, not PATH ──
import os  # noqa: E402
import tempfile  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_git_") as _td:
    _git = Path(_td) / "Git"
    (_git / "bin").mkdir(parents=True)
    (_git / "usr" / "bin").mkdir(parents=True)
    _bash = _git / "bin" / "bash.exe"
    _bash.write_bytes(b"")
    _real_platform = sys.platform
    try:
        sys.platform = "win32"
        # live case: nothing but Windows' own find.exe on PATH, Git Bash active
        S.shutil.which = lambda name: (r"C:\WINDOWS\system32\find.exe" if name == "find" else None)
        check("System32 find.exe is not the POSIX find", S.available()["find"] is False)
        check("a bash without tools claims nothing", S.runtime_hint("bash", str(_bash)) == "")
        for _t in ("grep", "sed", "awk", "find"):
            (_git / "usr" / "bin" / f"{_t}.exe").write_bytes(b"")
        _hb = S.runtime_hint("bash", str(_bash))
        check("Git Bash tools are announced although PATH has none",
              "grep, sed, awk, find." in _hb and "NO POSIX" not in _hb, f"({_hb})")
        check("tools the bash lacks are named", "Not installed: head" in _hb, f"({_hb})")
        check("usr/bin/bash.exe finds its neighbours",
              S.available(str(_git / "usr" / "bin" / "bash.exe"))["grep"] is True)
        check("PowerShell mode still warns on the same machine",
              "NO POSIX tools" in S.runtime_hint("powershell", str(_bash)))
        S.shutil.which = lambda name: f"C:/cu/{name}.exe" if name in ("grep", "ls") else None
        _hp = S.runtime_hint("powershell")
        check("a partial install names both sides and the PowerShell alias",
              "work in run_bash: grep, ls." in _hp and "`ls.exe`" in _hp
              and "NOT installed: sed, awk" in _hp and "NO POSIX" not in _hp, f"({_hp})")

        from tools.handlers import exec_tools as _et
        _mode_fn, _path_fn = _et._run_bash_shell_mode, _et._windows_bash_path
        try:
            S.shutil.which = lambda name: None
            _et._windows_bash_path = lambda: str(_bash)
            _et._run_bash_shell_mode = lambda: "bash"
            check("current_hint follows run_bash into Git Bash", S.current_hint() == _hb)
            _et._run_bash_shell_mode = lambda: "powershell"
            check("current_hint warns when PowerShell is forced",
                  "NO POSIX tools" in S.current_hint())
            # one prompt, one truth: the hint must not contradict the shell line
            _et._run_bash_shell_mode = lambda: "bash"
            from core.direct_runner import _direct_tools_note
            check("direct_full prompt carries the hint", _hb in _direct_tools_note("direct_full"))
            check("direct tiers without run_bash do not",
                  _hb not in _direct_tools_note("direct_research"))
        finally:
            _et._run_bash_shell_mode, _et._windows_bash_path = _mode_fn, _path_fn
        _old_pf = os.environ.get("ProgramFiles")
        try:
            os.environ["ProgramFiles"] = _td
            check("env_check data knows Git Bash covers the tools",
                  S.summary()["git_bash"] is True)
        finally:
            if _old_pf is None:
                del os.environ["ProgramFiles"]
            else:
                os.environ["ProgramFiles"] = _old_pf
    finally:
        S.shutil.which = real_which
        sys.platform = _real_platform

# ── 3. Verdrahtung: Coder-Prompt und env_check ─────────────────────────
check("the coder prompt imports the probe", "from infra import shell_env" in DUO)
check("the coder prompt asks for the hint of the ACTIVE shell",
      "_shell_env.current_hint()" in DUO)
check("the hint is appended to the runtime line", "_env_line += \" \" + _sh" in DUO)
check("the probe failure cannot break the prompt",
      "except (ImportError, AttributeError, TypeError)" in DUO)
check("env_check reports the coreutils state", "POSIX coreutils" in ENVCHECK)
check("env_check prints the install command", "_sh.get('install')" in ENVCHECK)
check("env_check shows the state on the happy path too",
      "_print_shell_tools()" in ENVCHECK and "POSIX coreutils: yes" in ENVCHECK)

# ── 4. Install-Hinweis ist der offizielle Weg ──────────────────────────
check("install hint uses winget", S.INSTALL_HINT == "winget install Microsoft.CoreUtils",
      f"({S.INSTALL_HINT})")
check("POSIX_TOOLS covers what models write",
      {"grep", "sed", "awk", "head", "tail", "find"} <= set(S.POSIX_TOOLS))

sys.exit(h.finish("shell_env"))
