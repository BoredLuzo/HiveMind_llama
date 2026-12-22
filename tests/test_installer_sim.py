# -*- coding: utf-8 -*-
"""Simulation tests for the Windows installer batches.

A real installer run downloads gigabytes, writes settings.json and touches
the user's Desktop - so these tests never run IN the repo. Each case builds a
throwaway sandbox under %TEMP% with the REAL .bat file copied in, fake
stand-ins for the Python helpers it calls, and a PATH stripped down to
System32 + the test python (no npm / uv / winget / docker / git), then drives
the batch through cmd.exe with piped answers.

Covered here because a real run is unsafe or the failure was live:

- install paths with parentheses ("HiveMind (1)"): cmd's block parser eats a
  ')' that lands in it - the 2026-09 PAREN-PATH-FIX class. Both the model
  setup prompt flow and the install.bat top/optionals flow must survive.
- a failing models-folder mkdir used to vanish behind `2>nul` and the script
  "registered" a folder that was never created.
- install_lsp_packs.bat with a bad pack number used to hit a missing
  `:pack_9` label (localized "batch label not found").
- setup_voice.bat STT / TTS / TTS-failure flows with a fake uvx.
- the optionals-only install path with garbage voice-menu input (9) must
  print the skip hint instead of falling through silently.

Run: python tests/test_installer_sim.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).parent.parent))

from tests._harness import Harness  # noqa: E402
from tests._silent_choice import ensure_silent_choice_dir  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


_EMPTY_HOME = Path(tempfile.gettempdir()) / "hmsim_empty_home"
_EMPTY_HOME.mkdir(exist_ok=True)
_SILENT_CHOICE_DIR = ensure_silent_choice_dir()


def build_env(fakebin=None, extra=None):
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    parts = [str(windir / "System32"),
             str(windir / "System32" / "WindowsPowerShell" / "v1.0"),
             str(Path(sys.executable).parent)]
    if _SILENT_CHOICE_DIR:
        # Place the silent choice.exe shim strictly ahead of System32 so
        # C:\Windows\System32\choice.exe never invokes kernel32!Beep during tests.
        parts.insert(0, _SILENT_CHOICE_DIR)
    if fakebin:
        parts.insert(parts.index(str(windir / "System32")) + 2, str(fakebin))
    env = {
        **os.environ,
        "PATH": os.pathsep.join(parts),
        "USERPROFILE": str(_EMPTY_HOME),
        "LOCALAPPDATA": str(_EMPTY_HOME),
        # install_lsp_packs.bat looks for npm here: with a real one the sim
        # would install packages for real (GitHub's Windows runner has it).
        "APPDATA": str(_EMPTY_HOME),
        "PROGRAMFILES": str(_EMPTY_HOME),
        "PROGRAMW6432": str(_EMPTY_HOME),  # Windows resets ProgramFiles from this one
    }
    # The sandbox must see the machine the way a fresh install does: a leaked
    # HIVEMIND_MODELS_DIR would make setup_models.bat skip its folder prompt.
    env.pop("HIVEMIND_MODELS_DIR", None)
    # Hardened Windows (and AI tool shells) set this: cmd then no longer
    # finds a bare "x.bat" in the current folder. Always on here, so a
    # script that calls a sibling without "%~dp0" fails in the sim too.
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    if extra:
        env.update(extra)
    return env


def run_cmd(simdir, script, args=(), stdin="", env=None, timeout=90):
    return subprocess.run(
        ["cmd", "/d", "/c", str(Path(simdir) / script), *args],
        cwd=str(simdir), input=stdin, env=env or build_env(),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout)


def assert_no_cmd_crash(out, err, label):
    combined = (out + "\n" + err).lower()
    check(f"{label}: no cmd syntax abort", "syntaktisch" not in combined
          and "was unexpected at this time" not in combined)
    check(f"{label}: every called script found",
          "nicht gefunden werden" not in combined
          and "is not recognized as an internal or external command" not in combined)
    check(f"{label}: no missing-label error",
          "wurde nicht gefunden" not in combined
          and "batch label" not in combined)


FAKE_FETCH_MODELS = (
    "import sys\n"
    "if '--print-essential' in sys.argv:\n"
    "    print('  [1] demo-4b (fake catalog entry for the sim)')\n"
    "    print('  [2] demo-9b (fake catalog entry for the sim)')\n"
    "sys.exit(0)\n"
)


def case_setup_models_paren_path():
    label = "setup_models on 'HiveMind (1)' path"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_paren_")) / "HiveMind (1)"
    sim.mkdir(parents=True)
    try:
        shutil.copy2(ROOT / "setup_models.bat", sim / "setup_models.bat")
        (sim / "deploy").mkdir()
        (sim / "deploy" / "fetch_models.py").write_text(FAKE_FETCH_MODELS,
                                                        encoding="utf-8")
        (sim / "deploy" / "apply_model_defaults.py").write_text(
            "import sys\nsys.exit(0)\n", encoding="utf-8")
        (sim / "deploy" / "add_model.py").write_text(
            "import sys\nsys.exit(0)\n", encoding="utf-8")
        r = run_cmd(sim, "setup_models.bat", stdin="\nA\n")
        check(f"{label}: clean abort exit code", r.returncode == 0,
              f"(rc={r.returncode})")
        check(f"{label}: paren default folder accepted",
              "Target folder:" in r.stdout)
        check(f"{label}: default models folder created",
              (sim / "models").is_dir())
        assert_no_cmd_crash(r.stdout, r.stderr, label)
    finally:
        shutil.rmtree(sim.parent, ignore_errors=True)


def case_setup_models_mkdir_failure():
    label = "setup_models mkdir failure"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_mkdir_"))
    try:
        shutil.copy2(ROOT / "setup_models.bat", sim / "setup_models.bat")
        (sim / "blocker").write_text("a file, not a folder\n",
                                     encoding="utf-8")
        r = run_cmd(sim, "setup_models.bat", args=["blocker\\sub"],
                    stdin="A\n")
        check(f"{label}: fails loudly", r.returncode == 1,
              f"(rc={r.returncode})")
        check(f"{label}: clear error message",
              "[ERROR] Could not create the models folder" in r.stdout)
        check(f"{label}: the blocker file was not touched",
              (sim / "blocker").is_file())
    finally:
        shutil.rmtree(sim, ignore_errors=True)


def case_setup_models_configured_folder():
    """Enter keeps the folder from settings.json; leaving after a finished
    step still assigns the models to the roles."""
    label = "setup_models with a configured folder"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_cfg_"))
    own = sim / "Modelle ü"
    try:
        shutil.copy2(ROOT / "setup_models.bat", sim / "setup_models.bat")
        (sim / "deploy").mkdir()
        (sim / "deploy" / "fetch_models.py").write_text(FAKE_FETCH_MODELS, encoding="utf-8")
        (sim / "deploy" / "apply_model_defaults.py").write_text("print('ROLES ASSIGNED')\n", encoding="utf-8")
        (sim / "settings.json").write_text(json.dumps({"models_dir": str(own)}, ensure_ascii=False), encoding="utf-8")
        r = run_cmd(sim, "setup_models.bat", stdin="\n")  # set /p takes the whole pipe, choice sees its end
        check(f"{label}: Enter keeps it", own.is_dir() and not (sim / "models").exists(), r.stdout[-300:])
        check(f"{label}: a direct abort changes nothing",
              r.returncode == 0 and "ROLES ASSIGNED" not in r.stdout)
        r = run_cmd(sim, "setup_models.bat", args=[str(own)], stdin="RMA")
        check(f"{label}: roles are assigned after [M] then [A]",
              r.returncode == 0 and "ROLES ASSIGNED" in r.stdout and "nothing was downloaded" not in r.stdout,
              r.stdout[-300:])
    finally:
        shutil.rmtree(sim, ignore_errors=True)


def case_lsp_bad_token():
    label = "install_lsp_packs bad token"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_lsp_"))
    try:
        (sim / "deploy").mkdir()
        shutil.copy2(ROOT / "deploy" / "install_lsp_packs.bat",
                     sim / "deploy" / "install_lsp_packs.bat")
        r = run_cmd(sim, "deploy\\install_lsp_packs.bat",
                    args=["1", "9"], stdin="")
        check(f"{label}: unknown pack warned in plain text",
              '[WARN] Unknown pack "9"' in r.stdout)
        check(f"{label}: valid pack still processed",
              "[SKIP] npm not found" in r.stdout)
        check(f"{label}: verification step still reached",
              "Checking which language servers actually answer" in r.stdout)
        assert_no_cmd_crash(r.stdout, r.stderr, label)
    finally:
        shutil.rmtree(sim, ignore_errors=True)


def _compile_fake_uvx(fakebin: Path) -> bool:
    """Build a uvx.exe that ignores its args and exits 0.

    A .cmd/.bat fake would trigger cmd's no-call chaining - invoking a batch
    from a batch without `call` never returns - and swallow the rest of
    setup_voice.bat. The real uvx is uvx.exe, so an exe fake is required; the
    .NET-Framework compiler ships with every Windows and compiles the stub.
    """
    csc = (Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET"
           / "Framework64" / "v4.0.30319" / "csc.exe")
    if not csc.exists():
        return False
    src = fakebin / "_stub.cs"
    src.write_text('class X { static int Main(string[] a) { return 0; } }\n',
                   encoding="ascii")
    r = subprocess.run([str(csc), "/nologo", "/out:uvx.exe", str(src.name)],
                       cwd=str(fakebin), capture_output=True, text=True)
    src.unlink(missing_ok=True)
    return r.returncode == 0


def _voice_sandbox(sim, uvx_ok=True):
    (sim / "deploy").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "deploy" / "setup_voice.bat",
                 sim / "deploy" / "setup_voice.bat")
    (sim / "deploy" / "fetch_whisper.py").write_text(
        "import sys\nprint('fake whisper ok')\nsys.exit(0)\n",
        encoding="utf-8")
    fakebin = sim / "fakebin"
    fakebin.mkdir(exist_ok=True)
    if uvx_ok and not _compile_fake_uvx(fakebin):
        print("  SKIP uvx.exe stub (no .NET csc on this machine)")
    return fakebin


def case_voice_stt_default():
    label = "setup_voice default (STT only)"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_voice1_"))
    try:
        fakebin = _voice_sandbox(sim, uvx_ok=False)
        r = run_cmd(sim, "deploy\\setup_voice.bat", stdin="",
                    env=build_env(fakebin, {"HIVEMIND_NO_PAUSE": "1"}))
        check(f"{label}: speech to text ran with the default model",
              "[1/2] Speech to text - engine + model: parakeet-q4k"
              in r.stdout and "fake whisper ok" in r.stdout)
        check(f"{label}: TTS skipped", "[2/2] Text to speech - skipped"
              in r.stdout)
        check(f"{label}: exit 0", r.returncode == 0, f"(rc={r.returncode})")
        check(f"{label}: uvx never invoked",
              not (fakebin / "uvx.exe").exists())
    finally:
        shutil.rmtree(sim, ignore_errors=True)


def case_voice_tts_happy():
    label = "setup_voice --tts happy path"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_voice2_"))
    try:
        fakebin = _voice_sandbox(sim, uvx_ok=True)
        r = run_cmd(sim, "deploy\\setup_voice.bat", args=["--tts"], stdin="",
                    env=build_env(fakebin, {"HIVEMIND_NO_PAUSE": "1"}))
        check(f"{label}: STT skipped", "[1/2] Speech to text - skipped"
              in r.stdout)
        if (fakebin / "uvx.exe").exists():
            check(f"{label}: env ready + model ready reported",
                  "[OK] Environment ready" in r.stdout
                  and "[OK] Model ready" in r.stdout)
        check(f"{label}: exit 0", r.returncode == 0, f"(rc={r.returncode})")
    finally:
        shutil.rmtree(sim, ignore_errors=True)


def case_voice_tts_env_fail():
    label = "setup_voice --tts without uvx"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_voice3_"))
    try:
        _voice_sandbox(sim, uvx_ok=False)
        r = run_cmd(sim, "deploy\\setup_voice.bat", args=["--tts"], stdin="",
                    env=build_env(None, {"HIVEMIND_NO_PAUSE": "1"}))
        check(f"{label}: graceful warning",
              "[WARN] Could not prepare the Pocket TTS environment"
              in r.stdout)
        check(f"{label}: still exits 0 (optional step)", r.returncode == 0,
              f"(rc={r.returncode})")
    finally:
        shutil.rmtree(sim, ignore_errors=True)


def case_install_abort_paren_path():
    label = "install.bat abort on 'HiveMind (2)' path"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_inst_")) / "HiveMind (2)"
    sim.mkdir(parents=True)
    try:
        shutil.copy2(ROOT / "install.bat", sim / "install.bat")
        r = run_cmd(sim, "install.bat", stdin="N\n")
        check(f"{label}: clean abort", r.returncode == 0
              and "Aborted - nothing was installed." in r.stdout,
              f"(rc={r.returncode})")
        assert_no_cmd_crash(r.stdout, r.stderr, label)
    finally:
        shutil.rmtree(sim.parent, ignore_errors=True)


def case_install_optionals_garbage_voice_pick():
    label = "install.bat optionals-only with voice pick 9"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_opt_")) / "HiveMind (3)"
    sim.mkdir(parents=True)
    try:
        shutil.copy2(ROOT / "install.bat", sim / "install.bat")
        # GitHub's Windows runner has docker.exe in System32, which the stripped
        # PATH keeps: the installer must report what is really there and, when
        # Docker is found, asks whether to set up SearXNG right after step 7.
        has_docker = shutil.which("docker", path=build_env()["PATH"]) is not None
        # Pipe exact 1-char answers for choice prompts and a real
        # newline-terminated "9" for `set /p VOICE_PICK=` so garbage-input
        # normalization runs without sending stray CR/LF bytes to choice.
        stdin_seq = "ONNN9\nNX\n" if has_docker else "ONN9\nNX\n"
        r = run_cmd(sim, "install.bat", stdin=stdin_seq)
        check(f"{label}: optionals path entered",
              "Optional parts only" in r.stdout)
        check(f"{label}: docker presence reported correctly",
              ("Docker not found" in r.stdout) is not has_docker, f"(docker={has_docker})")
        if has_docker:
            check(f"{label}: SearXNG prompt shown when Docker is present",
                  "Set up SearXNG now?" in r.stdout)
        check(f"{label}: garbage voice pick shows the skip hint",
              "Skipped - add it later with no reinstall" in r.stdout)
        check(f"{label}: summary reached with default port",
              "Installation finished!" in r.stdout
              and "http://localhost:8001" in r.stdout)
        check(f"{label}: exit 0", r.returncode == 0, f"(rc={r.returncode})")
        assert_no_cmd_crash(r.stdout, r.stderr, label)
    finally:
        shutil.rmtree(sim.parent, ignore_errors=True)


def case_install_single_step_7():
    label = "install.bat single step 7 (SearXNG)"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_step7_"))
    try:
        shutil.copy2(ROOT / "install.bat", sim / "install.bat")
        has_docker = shutil.which("docker", path=build_env()["PATH"]) is not None
        r = run_cmd(sim, "install.bat", stdin="7\nNX\n" if has_docker else "7\nX\n")
        check(f"{label}: only step 7 ran",
              "[7/9] SearXNG (web search" in r.stdout
              and "[OK] step 7/9 SearXNG - done." in r.stdout
              and "[8/9] Voice (optional:" not in r.stdout
              and "[OK] step 8/9" not in r.stdout
              and "[1/9] Setting up Python" not in r.stdout)
        check(f"{label}: summary reached",
              "Installation finished!" in r.stdout and r.returncode == 0,
              f"(rc={r.returncode})")
        assert_no_cmd_crash(r.stdout, r.stderr, label)
    finally:
        shutil.rmtree(sim, ignore_errors=True)


def case_install_single_step_8_woof():
    label = "install.bat single step 8 (Voice -> Underdog Woof)"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_step8_"))
    try:
        shutil.copy2(ROOT / "install.bat", sim / "install.bat")
        (sim / "deploy").mkdir()
        (sim / "deploy" / "setup_voice.bat").write_text(
            "@echo off\r\necho FAKE_SETUP_VOICE_ARGS=[%*]\r\nexit /b 0\r\n",
            encoding="ascii",
        )
        ans = sim / "_ans.txt"
        ans.write_bytes(b"83\r\nW\r\nX\r\n")
        with open(ans, "rb") as fh:
            r = subprocess.run(
                ["cmd", "/d", "/c", str(sim / "install.bat")],
                cwd=str(sim), stdin=fh, env=build_env(),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=90,
            )
        check(f"{label}: TTS provider prompt shown and Woof passed",
              "TTS provider [W/P/B, default W]:" in r.stdout
              and "FAKE_SETUP_VOICE_ARGS=[--woof]" in r.stdout)
        check(f"{label}: stopped after step 8",
              "[OK] step 8/9 Voice - done." in r.stdout
              and "[9/9] Telegram gateway (optional)" not in r.stdout
              and "Installation finished!" in r.stdout and r.returncode == 0,
              f"(rc={r.returncode})")
        assert_no_cmd_crash(r.stdout, r.stderr, label)
    finally:
        shutil.rmtree(sim, ignore_errors=True)


def case_install_lsp_only_and_all():
    label = "install.bat [L] LSP-only + install_lsp_packs all"
    sim = Path(tempfile.mkdtemp(prefix="hmsim_lspL_"))
    try:
        shutil.copy2(ROOT / "install.bat", sim / "install.bat")
        (sim / "deploy").mkdir()
        shutil.copy2(ROOT / "deploy" / "install_lsp_packs.bat",
                     sim / "deploy" / "install_lsp_packs.bat")
        ans = sim / "_ans.txt"
        ans.write_bytes(b"L\r\n")
        with open(ans, "rb") as fh:
            r = subprocess.run(
                ["cmd", "/d", "/c", str(sim / "install.bat")],
                cwd=str(sim), stdin=fh, env=build_env(),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=90,
            )
        check(f"{label}: [L] reaches LSP picker directly and skips cleanly",
              "Running language-server setup only [L]" in r.stdout
              and "Pack numbers (e.g. 1,2,3 or A = all - Enter = skip):" in r.stdout
              and "Installation finished!" in r.stdout
              and r.returncode == 0,
              f"(rc={r.returncode})")
        assert_no_cmd_crash(r.stdout, r.stderr, label)

        r_all = run_cmd(sim, "deploy\\install_lsp_packs.bat", args=["all"], stdin="")
        check(f"{label}: 'all' expands to packs 1-6 without Unknown pack",
              "Installing language-server packs:" in r_all.stdout
              and "1 2 3 4 5 6" in r_all.stdout
              and 'Unknown pack "all"' not in r_all.stdout)
        assert_no_cmd_crash(r_all.stdout, r_all.stderr, label + " all")
    finally:
        shutil.rmtree(sim, ignore_errors=True)


def main() -> int:
    if os.name == "nt":
        resolved_choice = shutil.which("choice", path=build_env()["PATH"])
        silent_ok = bool(
            _SILENT_CHOICE_DIR
            and resolved_choice
            and os.path.normcase(str(Path(resolved_choice).parent))
            == os.path.normcase(str(Path(_SILENT_CHOICE_DIR)))
        )
        check("silent choice.exe shim active ahead of System32", silent_ok,
              f"(resolved={resolved_choice!r})")
        if not silent_ok:
            return h.finish("installer_sim")
    case_setup_models_paren_path()
    case_setup_models_mkdir_failure()
    case_setup_models_configured_folder()
    case_lsp_bad_token()
    case_voice_stt_default()
    case_voice_tts_happy()
    case_voice_tts_env_fail()
    case_install_abort_paren_path()
    case_install_optionals_garbage_voice_pick()
    case_install_single_step_7()
    case_install_single_step_8_woof()
    case_install_lsp_only_and_all()
    return h.finish("installer_sim")


if __name__ == "__main__":
    sys.exit(main())
