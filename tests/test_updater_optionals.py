# -*- coding: utf-8 -*-
"""Updater offers the optional components that are not installed yet.

A release can add optional pieces (voice in/out, routing decider, browser
engine, POSIX tools). After an update the user is asked ONCE for the ones
that are missing; a fully equipped install gets a single line and no prompt.
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests._harness import Harness  # noqa: E402
from tests._silent_choice import ensure_silent_choice_dir  # noqa: E402

h = Harness(style="results", pad=True)
check = h.check


UPDATE = (ROOT / "deploy" / "updater.py").read_text(encoding="utf-8", errors="replace")
SCRIPT_PATH = ROOT / "deploy" / "check_optionals.bat"
SCRIPT = SCRIPT_PATH.read_text(encoding="utf-8", errors="replace") if SCRIPT_PATH.exists() else ""

# ── 1. wiring ───────────────────────────────────────────────────────────────
check("1a the updater calls the optional step", "check_optionals.bat" in UPDATE)
_i = UPDATE.index("check_optionals.bat") if "check_optionals.bat" in UPDATE else -1
check("1b it runs after the dependency refresh",
      _i > 0 and UPDATE.index("Refreshing deps  : ") < _i)
check("1c it runs before the watchdog re-arm (the shim self-swap is a shim step)",
      _i > 0 and "arm_watchdog(base)" in UPDATE[_i:])
check("1d the call is guarded (older zips without the file still update)",
      "if co.exists():" in UPDATE)

# ── 2. detection markers ────────────────────────────────────────────────────
for marker, what in (
        ("stt\\bin\\*.exe", "speech-to-text binaries"),
        ("stt\\models\\*", "speech-to-text model"),
        ("models--kyutai--pocket-tts", "text-to-speech cache"),
        ("models\\decider\\gliner25-decide", "routing decider"),
        ('import playwright', "browser engine (package probe)"),
        ("Git\\usr\\bin\\grep.exe", "Git Bash covers POSIX")):
    check(f"2 detects {what}", marker in SCRIPT)

# ── 3. install actions ──────────────────────────────────────────────────────
for action, what in (
        ("setup_voice.bat\"", "voice download"),
        ("fetch_decider.py", "decider download"),
        ("playwright install chromium", "browser install"),
        ("winget install --id Microsoft.CoreUtils", "POSIX tools")):
    check(f"3 installs {what}", action in SCRIPT)
check("3f every install is failure-tolerant (no bare exit /b)",
      "exit /b" not in SCRIPT)

# ── 4. the answers decide what is installed (real script, stubbed installers) ─
import os as _os  # noqa: E402
import shutil as _shutil  # noqa: E402
import tempfile as _tempfile  # noqa: E402


def _git_bash() -> str | None:
    if _os.name != "nt":
        return _shutil.which("bash")
    cand = Path(_os.environ.get("ProgramFiles", "C:/Program Files")) / "Git" / "bin" / "bash.exe"
    return str(cand) if cand.is_file() else None


def _answer(stdin: str, shell: str = "bat", stt_bin: bool = False,
            empty_decider: bool = False, pw_package: bool = False) -> tuple[list[str], str]:
    """Run check_optionals with every part missing; (installers started, output)."""
    with _tempfile.TemporaryDirectory(prefix="hvm_ans_") as td:
        root, home = Path(td) / "inst", Path(td) / "home"
        deploy, log = root / "deploy", Path(td) / "log.txt"
        deploy.mkdir(parents=True)
        home.mkdir()
        (deploy / "fetch_decider.py").write_text(
            f"open({str(log)!r}, 'a').write('decider\\n')\n", encoding="utf-8")
        if stt_bin:
            (root / "stt" / "bin").mkdir(parents=True)
            (root / "stt" / "bin" / "whisper.exe").write_bytes(b"MZ")
        if empty_decider:
            (root / "models" / "decider" / "gliner25-decide").mkdir(parents=True)
        env = dict(_os.environ, USERPROFILE=str(home), HOME=home.as_posix(), LOCALAPPDATA=str(home),
                   HF_HOME=str(home / "hf"), PLAYWRIGHT_BROWSERS_PATH=(home / "pw").as_posix())
        for name in ("HIVEMIND_STT_DIR", "HIVEMIND_WOOF_DIR", "HIVEMIND_MODELS_DIR", "VIRTUAL_ENV"):
            env.pop(name, None)
        if shell == "bat":
            lib = Path(td) / "lib"
            lib.mkdir()
            (lib / "gliner2.py").write_text("raise ImportError('missing')\n", encoding="utf-8")
            (lib / "playwright.py").write_text(
                "if __name__ != '__main__':\n    raise ImportError('missing')\n"
                f"open({str(log)!r}, 'a').write('browser\\n')\n", encoding="utf-8")
            if pw_package:  # installed with HiveMind, but no Chromium was ever loaded
                (lib / "playwright").mkdir()
                (lib / "playwright" / "__init__.py").write_text("", encoding="utf-8")
                (lib / "playwright.py").rename(lib / "playwright" / "__main__.py")
            (deploy / "setup_voice.bat").write_text(
                f'@echo off\r\n>>"{log}" echo voice[%*]\r\n', encoding="ascii")
            _shutil.copy2(SCRIPT_PATH, deploy / "check_optionals.bat")
            windir = _os.environ.get("WINDIR", "C:/Windows")
            env.update(PYTHONPATH=str(lib), ProgramFiles=str(home), PATH=_os.pathsep.join(
                [d for d in (ensure_silent_choice_dir(),) if d]
                + [str(Path(sys.executable).parent), str(Path(windir) / "System32")]))
            env["ProgramFiles(x86)"] = str(home)
            cmd = ["cmd", "/d", "/c", str(deploy / "check_optionals.bat")]
        else:
            py = root / ".venv" / "bin" / "python"
            py.parent.mkdir(parents=True)
            py.write_text('#!/usr/bin/env bash\ncase "$*" in\n'
                          + ('  "-c import playwright") exit 0 ;;\n' if pw_package else "")
                          + '  -c*) exit 1 ;;\n'
                          f'  *fetch_decider*) echo decider >> "{log.as_posix()}" ;;\n'
                          f'  *playwright*) echo browser >> "{log.as_posix()}" ;;\nesac\n',
                          encoding="utf-8", newline="\n")
            py.chmod(0o755)
            (deploy / "setup_voice.sh").write_text(
                f'echo "voice[$*]" >> "{log.as_posix()}"\n', encoding="utf-8", newline="\n")
            _shutil.copy2(ROOT / "deploy" / "check_optionals.sh", deploy / "check_optionals.sh")
            cmd = [str(_git_bash()), str(deploy / "check_optionals.sh")]
        r = subprocess.run(cmd, cwd=str(root), env=env, input=stdin, capture_output=True,
                           text=True, errors="replace", timeout=60)
        started = log.read_text(encoding="utf-8").split() if log.exists() else []
        return started, (r.stdout or "") + (r.stderr or "")


_ALL_WOOF = ["voice[]", "voice[--woof]", "decider", "browser"]
for _sh, _nl in (("bat", ""), ("sh", "\n")):
    if (_os.name != "nt") if _sh == "bat" else (_git_bash() is None):
        continue
    _posix = "N" if _sh == "bat" else ""  # only Windows asks for the POSIX tools
    _got, _out = _answer("N" + _nl, _sh)
    check(f"4a {_sh}: none installs nothing and says how to add it later",
          _got == [] and "check_optionals" in _out, f"({_got})")
    _got, _out = _answer("", _sh)
    check(f"4b {_sh}: no answer at all installs nothing", _got == [], f"({_got})")
    _got, _out = _answer(_nl.join("YW") + _nl, _sh)
    check(f"4c {_sh}: all installs every part, voice output without a login",
          _got == _ALL_WOOF, f"({_got})")
    _got, _out = _answer(_nl.join("SNYNN" + _posix + "P") + _nl, _sh)
    check(f"4d {_sh}: select installs only the chosen part", _got == ["voice[--tts]"], f"({_got})")
    _got, _out = _answer("N" + _nl, _sh, empty_decider=True)
    check(f"4f {_sh}: an empty decider folder still counts as missing",
          "[missing] routing decider" in _out)
    _got, _out = _answer("N" + _nl, _sh, pw_package=True)
    check(f"4g {_sh}: none also skips a browser that was never downloaded", _got == [], f"({_got})")
    if _sh == "bat":  # "executable" has no meaning for a plain file in Git Bash
        _got, _out = _answer("N", _sh, stt_bin=True)
        check("4e bat: an incomplete earlier install is repaired even with none",
              _got == ["voice[]"], f"({_got})")

# ── 5. dry run really installs nothing ─────────────────────────────────────
if SCRIPT_PATH.exists():
    r = subprocess.run(["cmd", "/c", str(SCRIPT_PATH), "--dry-run"],
                       cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    out = (r.stdout or "") + (r.stderr or "")
    check("5a --dry-run exits clean", r.returncode == 0, f"(rc={r.returncode})")
    check("5b --dry-run prints the table", "Optional components" in out)
    check("5c --dry-run reaches no installer",
          "dry run" in out.lower() or "already installed" in out)
else:
    check("5 the script exists", False)

# ── 6. decider CPU torch, HF cache detection, & post-install import check ───
INSTALL_BAT = (ROOT / "install.bat").read_text(encoding="utf-8", errors="replace")
FETCH_DEC = (ROOT / "deploy" / "fetch_decider.py").read_text(encoding="utf-8", errors="replace")
WD_BAT = (ROOT / "watchdog_engine.bat").read_text(encoding="utf-8", errors="replace")

check("6a decider package install runs before fetch_decider.py",
      SCRIPT.index("requirements-decider.txt") < SCRIPT.index("fetch_decider.py"))
check("6b check_optionals uses CPU PyTorch index for decider",
      "download.pytorch.org/whl/cpu" in SCRIPT
      and "unsafe-best-match -r requirements-decider.txt" in SCRIPT)
check("6c check_optionals verifies real torch+gliner2 import AFTER uv",
      SCRIPT.count("import torch, gliner2; from gliner2 import AutoExtractor") >= 3)
check("6d check_optionals retries --reinstall when uv fast-path leaves broken imports",
      "pip install --reinstall" in SCRIPT
      and "routing decider package install failed or remained incomplete" in SCRIPT)
check("6e check_optionals recognizes HF cache from install.bat",
      "models--fastino--GLiNER2.5-Decide*" in SCRIPT)
check("6f install.bat installs gliner2[local] with AutoExtractor check",
      "gliner2[local]" in INSTALL_BAT
      and "import torch, gliner2; from gliner2 import AutoExtractor" in INSTALL_BAT)
check("6g fetch_decider checks torch + AutoExtractor",
      ("import torch" in FETCH_DEC or 'import_module("torch")' in FETCH_DEC)
      and "AutoExtractor" in FETCH_DEC)

# Sandbox check: check_optionals detects broken vs working decider via PYTHONPATH
with _tempfile.TemporaryDirectory(prefix="hvm_opt_") as _td:
    _sim = Path(_td) / "inst"
    (_sim / "deploy").mkdir(parents=True)
    (_sim / "stt" / "bin").mkdir(parents=True)
    (_sim / "stt" / "models").mkdir(parents=True)
    (_sim / "stt" / "bin" / "whisper.exe").write_bytes(b"")
    (_sim / "stt" / "models" / "ggml.bin").write_bytes(b"")
    _shutil.copy2(SCRIPT_PATH, _sim / "deploy" / "check_optionals.bat")

    _fake_pylib = Path(_td) / "pylib"
    _fake_pylib.mkdir()
    (_fake_pylib / "torch.py").write_text("X = 1\n", encoding="utf-8")
    (_fake_pylib / "gliner2.py").write_text("class AutoExtractor:\n    pass\n", encoding="utf-8")
    (_fake_pylib / "playwright.py").write_text("X = 1\n", encoding="utf-8")

    _fake_prof = Path(_td) / "home"
    (_fake_prof / ".cache" / "huggingface" / "hub" / "models--kyutai--pocket-tts").mkdir(parents=True)
    (_fake_prof / ".cache" / "huggingface" / "hub" / "models--fastino--GLiNER2.5-Decide").mkdir(parents=True)

    _env = dict(_os.environ)
    _windir = _os.environ.get("WINDIR", r"C:\Windows")
    _silent_dir = ensure_silent_choice_dir()
    _path_parts = [
        str(Path(sys.executable).parent),
        rf"{_windir}\System32",
        rf"{_windir}\System32\WindowsPowerShell\v1.0",
    ]
    if _silent_dir:
        _path_parts.insert(0, _silent_dir)
    _env["PATH"] = _os.pathsep.join(_path_parts)
    _env["PYTHONPATH"] = str(_fake_pylib)
    _env["USERPROFILE"] = str(_fake_prof)
    _env["HF_HOME"] = str(_fake_prof / "hf_home")
    _env.pop("VIRTUAL_ENV", None)

    # Mock git bash path? Even if POSIX shows missing, routing decider must NOT show missing
    _r_ok = subprocess.run(
        ["cmd", "/d", "/c", str(_sim / "deploy" / "check_optionals.bat"), "--dry-run"],
        cwd=str(_sim), env=_env, capture_output=True, text=True, timeout=60)
    _out_ok = (_r_ok.stdout or "") + (_r_ok.stderr or "")
    check("6h HF-cached decider + working torch/gliner2 is NOT flagged missing",
          _r_ok.returncode == 0 and "[missing] routing decider" not in _out_ok,
          f"(rc={_r_ok.returncode})")

    # Now break gliner2 import (same failure mode as Checked 1 package + ImportError)
    (_fake_pylib / "gliner2.py").write_text(
        "raise ImportError('broken transitive dep')\n", encoding="utf-8")
    _r_bad = subprocess.run(
        ["cmd", "/d", "/c", str(_sim / "deploy" / "check_optionals.bat"), "--dry-run"],
        cwd=str(_sim), env=_env, capture_output=True, text=True, timeout=60)
    _out_bad = (_r_bad.stdout or "") + (_r_bad.stderr or "")
    check("6i broken gliner2 import IS flagged missing despite HF cache weights",
          _r_bad.returncode == 0 and "[missing] routing decider" in _out_bad,
          f"(rc={_r_bad.returncode})")

# ── 7. watchdog_engine.bat stop creates %LOCALAPPDATA%\HiveMindGateway ───────
check("7a watchdog_engine ensures WDDIR exists before logging",
      "mkdir \"%WDDIR%\"" in WD_BAT)
with _tempfile.TemporaryDirectory(prefix="hvm_wd_") as _td:
    _wd_dir = Path(_td) / "inst"
    _wd_dir.mkdir()
    _shutil.copy2(ROOT / "watchdog_engine.bat", _wd_dir / "watchdog_engine.bat")
    _local = Path(_td) / "fresh_localappdata"
    _local.mkdir()  # NO HiveMindGateway subdir inside yet
    _env_wd = dict(_os.environ, LOCALAPPDATA=str(_local))
    _r_wd = subprocess.run(
        ["cmd", "/d", "/c", str(_wd_dir / "watchdog_engine.bat"), "stop"],
        cwd=str(_wd_dir), env=_env_wd, capture_output=True, text=True, timeout=60)
    _wd_out = (_r_wd.stdout or "") + (_r_wd.stderr or "")
    _wd_low = _wd_out.lower()
    _log_file = _local / "HiveMindGateway" / "watchdog.log"
    check("7b watchdog stop exits 0 cleanly without path/settings errors on clean machine",
          _r_wd.returncode == 0
          and not _wd_out.strip()
          and "pfad nicht gefunden" not in _wd_low
          and "cannot find the path specified" not in _wd_low,
          f"(rc={_r_wd.returncode}, out={_wd_out.strip()!r})")
    check("7c watchdog stop writes watchdog.log inside created dir",
          _log_file.is_file()
          and "watchdog stop requested" in _log_file.read_text(encoding="utf-8", errors="replace"))

sys.exit(h.finish())
