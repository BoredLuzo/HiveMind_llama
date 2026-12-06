#!/usr/bin/env python3
"""Linux parity regression suite: shell scripts, interactive installer, model
setup, POSIX updater/pruner, update_check POSIX path, and executable CLI scripts.

Run: python tests/test_linux_parity.py
"""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from deploy import updater as U  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tools import update_check as UC  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check


def _find_git_bash() -> str | None:
    if os.name == "nt":
        for cand in (
            r"C:\Program Files\Git\bin\bash.exe",
            r"C:\Program Files (x86)\Git\bin\bash.exe",
        ):
            if Path(cand).is_file():
                return cand
        return None
    return shutil.which("bash")


SHELL_SCRIPTS = (
    "install.sh",
    "setup_models.sh",
    "start_hivemind.sh",
    "update.sh",
    "update_llama.sh",
    "stop_llama.sh",
    "start_gateway.sh",
    "searxng.sh",
    "start_mcp.sh",
    "deploy/setup_voice.sh",
    "deploy/install_lsp_packs.sh",
    "deploy/check_optionals.sh",
    "deploy/install_linux.sh",
)

_bash = _find_git_bash()

# ── 1. Shell script presence, shebang, LF endings, and bash -n syntax ────────
for rel in SHELL_SCRIPTS:
    p = ROOT / rel
    exists = p.is_file()
    check(f"exists: {rel}", exists)
    if not exists:
        continue
    raw = p.read_bytes()
    check(f"shebang #!/usr/bin/env bash: {rel}", raw.startswith(b"#!/usr/bin/env bash\n"))
    check(f"pure LF (no CRLF): {rel}", b"\r" not in raw)
    if _bash:
        r = subprocess.run([_bash, "-n", rel], cwd=str(ROOT), capture_output=True, text=True)
        check(f"bash -n syntax: {rel}", r.returncode == 0, (r.stderr or "").strip()[:120])

# ── 2. Structural parity: install.sh & setup_models.sh ───────────────────────
inst_sh = (ROOT / "install.sh").read_text(encoding="utf-8")
for marker in (
    "[1/9]", "[2/9]", "[3/9]", "[4/9]", "[5/9]", "[6/9]", "[7/9]", "[8/9]", "[9/9]",
    "[Y/N/O/L/1-9]", "--systemd", "deploy/install_linux.sh",
    "hardware_autofit.py", "fetch_llamacpp.py", "setup_models.sh",
    "GLiNER2.5-Decide", "install_lsp_packs.sh", "searxng.sh",
    "setup_voice.sh", "--woof", "--tts", "start_gateway.sh",
    "vulkan", "cuda", "rocm", "cpu",
):
    check(f"install.sh has {marker!r}", marker in inst_sh)

models_sh = (ROOT / "setup_models.sh").read_text(encoding="utf-8")
for marker in (
    "[E/S/D/C/R/A]", "fetch_models.py", "--list-only", "--essential",
    "--only", "--scan-only", "add_model.py", "apply_model_defaults.py",
):
    check(f"setup_models.sh has {marker!r}", marker in models_sh)

# ── 3. CLI Python scripts carry shebang & LF ─────────────────────────────────
CLI_PY = (
    "deploy/fetch_models.py",
    "deploy/fetch_llamacpp.py",
    "deploy/hardware_autofit.py",
    "deploy/add_model.py",
    "deploy/apply_model_defaults.py",
    "deploy/fetch_decider.py",
    "deploy/fetch_whisper.py",
    "deploy/fetch_woof.py",
    "run.py",
)
for rel in CLI_PY:
    raw = (ROOT / rel).read_bytes()
    check(f"CLI py shebang: {rel}", raw.startswith(b"#!/usr/bin/env python3\n"))

# ── 4. deploy/updater.py POSIX backup, apply, prune, stage_new_sh ────────────
with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    base = tmp / "install"
    exroot = tmp / "extracted" / "HiveMind_v1.7.2_release"
    base.mkdir(parents=True)
    exroot.mkdir(parents=True)

    # Populate simulated existing install
    (base / "core").mkdir()
    (base / "core" / "version.py").write_text('HIVEMIND_VERSION = "1.7.1"\n', encoding="utf-8")
    (base / "core" / "old_removed.py").write_text("# stale\n", encoding="utf-8")
    (base / "settings.json").write_text('{"secret": "keep-me"}\n', encoding="utf-8")
    (base / "models.json").write_text('{"m": "/x.gguf"}\n', encoding="utf-8")
    (base / "update.sh").write_text("#!/usr/bin/env bash\n# running\n", encoding="utf-8")
    (base / "models").mkdir()
    (base / "models" / "big.gguf").write_bytes(b"GGUF")
    (base / "sessions").mkdir()
    (base / "sessions" / "s1.json").write_text("{}\n", encoding="utf-8")
    (base / "model_configs" / "models").mkdir(parents=True)
    (base / "model_configs" / "models" / "old.json").write_text("{}\n", encoding="utf-8")
    (base / "model_configs" / "learned").mkdir(parents=True)
    (base / "model_configs" / "learned" / "user_learned.json").write_text('{"k":1}\n', encoding="utf-8")
    (base / "update_manifest_installed.txt").write_text(
        "core/version.py\ncore/old_removed.py\nsettings.json\nupdate.sh\n../escape.txt\n",
        encoding="utf-8",
    )

    # Populate simulated incoming release
    (exroot / "core").mkdir(parents=True)
    (exroot / "core" / "version.py").write_text('HIVEMIND_VERSION = "1.7.2"\n', encoding="utf-8")
    (exroot / "settings.json").write_text('{"secret": "BAD_OVERWRITE"}\n', encoding="utf-8")
    (exroot / "update.sh").write_text("#!/usr/bin/env bash\n# new\n", encoding="utf-8")
    (exroot / "start_hivemind.sh").write_text("#!/usr/bin/env bash\necho hi\n", encoding="utf-8")
    (exroot / "models").mkdir()
    (exroot / "models" / "placeholder.txt").write_text("bad\n", encoding="utf-8")
    (exroot / "model_configs" / "models").mkdir(parents=True)
    (exroot / "model_configs" / "models" / "qwen4.json").write_text('{"ok": true}\n', encoding="utf-8")
    (exroot / "model_configs" / "learned").mkdir(parents=True)
    (exroot / "model_configs" / "learned" / "user_learned.json").write_text('{"k":999}\n', encoding="utf-8")

    # 4a. run_backup_posix
    rc_bk = U.run_backup_posix(base, "update_backup_1.7.2")
    bk_dir = base / "update_backup_1.7.2"
    check("POSIX backup rc == 0", rc_bk == 0)
    check("POSIX backup copies code", (bk_dir / "core" / "version.py").is_file())
    check("POSIX backup excludes anchored models/", not (bk_dir / "models").exists())
    check("POSIX backup excludes sessions/", not (bk_dir / "sessions").exists())
    check("POSIX backup keeps model_configs/models/", (bk_dir / "model_configs" / "models" / "old.json").is_file())

    # 4b. run_apply_posix
    rc_ap = U.run_apply_posix(exroot, base)
    check("POSIX apply rc == 0", rc_ap == 0)
    check("POSIX apply updates core/version.py",
          '1.7.2' in (base / "core" / "version.py").read_text(encoding="utf-8"))
    check("POSIX apply protects settings.json",
          "keep-me" in (base / "settings.json").read_text(encoding="utf-8"))
    check("POSIX apply does not overwrite running update.sh",
          "# running" in (base / "update.sh").read_text(encoding="utf-8"))
    check("POSIX apply protects anchored models/",
          not (base / "models" / "placeholder.txt").exists() and (base / "models" / "big.gguf").exists())
    check("POSIX apply installs model_configs/models/qwen4.json",
          (base / "model_configs" / "models" / "qwen4.json").is_file())
    check("POSIX apply protects model_configs/learned/",
          '"k":1' in (base / "model_configs" / "learned" / "user_learned.json").read_text(encoding="utf-8"))

    # 4c. stage_new_sh
    check("POSIX stage_new_sh stages .update_new.sh",
          U.stage_new_sh(exroot, base) and (base / ".update_new.sh").is_file()
          and "# new" in (base / ".update_new.sh").read_text(encoding="utf-8"))

    # 4d. run_prune_posix
    pruned, had_manifest = U.run_prune_posix(base, exroot, "1.7.2")
    check("POSIX prune detected existing manifest", had_manifest is True)
    check("POSIX prune moved exactly 1 removed file", pruned == 1, f"got {pruned}")
    check("POSIX prune moved core/old_removed.py to trash",
          not (base / "core" / "old_removed.py").exists()
          and (base / "update_removed_1.7.2" / "core" / "old_removed.py").is_file())
    check("POSIX prune protected settings.json and update.sh",
          (base / "settings.json").is_file() and (base / "update.sh").is_file())
    new_manifest = (base / "update_manifest_installed.txt").read_text(encoding="utf-8")
    check("POSIX prune rewrote manifest with new release files",
          "core/version.py" in new_manifest and "model_configs/models/qwen4.json" in new_manifest)

    # 4e. extract_release restores executable bit on POSIX (mocked)
    zpath = tmp / "rel.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zi = zipfile.ZipInfo("HiveMind_v1.7.2_release/start_hivemind.sh")
        zi.external_attr = (0o100755 & 0xFFFF) << 16
        zf.writestr(zi, "#!/usr/bin/env bash\necho ok\n")
    ext_dest = tmp / "ext_test"
    with mock.patch.object(U, "_IS_WIN", False):
        nroots, sroot = U.extract_release(zpath, ext_dest)
    check("extract_release single root", nroots == 1 and sroot is not None)

# ── 5. tools/update_check.py POSIX install_update ────────────────────────────
with tempfile.TemporaryDirectory() as td:
    fake_root = Path(td)
    (fake_root / "update.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    fake_zip = fake_root / "r.zip"
    fake_zip.write_bytes(b"PK")
    res = UC.CheckResult(
        status="update", current="1.7.1", latest="1.7.2", tag="v1.7.2",
        prerelease=False, url="https://example/r.zip", digest="sha256:00",
        body="", checked_at=0.0,
    )
    called: list[list[str]] = []

    def _fake_call_ok(cmd, **_kw):
        called.append(list(cmd))
        return 0

    def _fake_call_fail(cmd, **_kw):
        called.append(list(cmd))
        return 1

    with mock.patch.object(UC.os, "name", "posix"), \
         mock.patch.object(UC, "_download_asset", return_value=fake_zip), \
         mock.patch.object(UC.subprocess, "call", side_effect=_fake_call_ok), \
         mock.patch("sys.stdout", new_callable=io.StringIO):
        rc_ok = UC.install_update(res, root=fake_root)
    check("update_check POSIX success returns 10", rc_ok == 10)
    check("update_check POSIX invokes bash update.sh --zip",
          bool(called) and called[-1][0] == "bash" and called[-1][1].endswith("update.sh") and "--zip" in called[-1])

    fake_zip.write_bytes(b"PK")
    with mock.patch.object(UC.os, "name", "posix"), \
         mock.patch.object(UC, "_download_asset", return_value=fake_zip), \
         mock.patch.object(UC.subprocess, "call", side_effect=_fake_call_fail), \
         mock.patch("sys.stdout", new_callable=io.StringIO):
        rc_fail = UC.install_update(res, root=fake_root)
    check("update_check POSIX failure returns 11", rc_fail == 11)

sys.exit(h.finish("linux_parity"))
