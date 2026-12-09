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
    "[E/S/D/C/R/A]", "fetch_models.py", "--print-essential", "--print-catalog",
    "--models-dir", "--only-missing", "--essential",
    "--only", "--scan-only", "add_model.py", "apply_model_defaults.py",
    "mkdir -p", "[M]", "[P]", "${1:-}",
):
    check(f"setup_models.sh has {marker!r}", marker in models_sh)
check("setup_models.sh does NOT pass invalid --dir flag", " --dir " not in models_sh)

# ── 2b. Linux desktop launcher, start_hivemind PATH/deps, updater excludes ───
check("install.sh .desktop Exec= avoids invalid single-quoted bash -lc",
      "Exec=bash -lc '" not in inst_sh and 'start_hivemind.sh"' in inst_sh)
start_sh = (ROOT / "start_hivemind.sh").read_text(encoding="utf-8")
check("start_hivemind.sh skips Windows-only keyring/tzdata in Linux dep check",
      "keyring, tzdata" not in start_sh and "export PATH" in start_sh)
for _xd in (".cache", ".local", ".git", "node_modules"):
    check(f"updater BACKUP_XD excludes {_xd!r}", _xd in U.BACKUP_XD)
    check(f"updater APPLY_XD excludes {_xd!r}", _xd in U.APPLY_XD)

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
    (base / ".cache" / "uv").mkdir(parents=True)
    (base / ".cache" / "uv" / "cached.bin").write_bytes(b"CACHE")
    (base / "model_configs" / "models").mkdir(parents=True)
    (base / "model_configs" / "models" / "old.json").write_text("{}\n", encoding="utf-8")
    (base / "model_configs" / "learned").mkdir(parents=True)
    (base / "model_configs" / "learned" / "user_learned.json").write_text('{"k":1}\n', encoding="utf-8")
    (base / "update_manifest_installed.txt").write_text(
        "core/version.py\ncore/old_removed.py\nsettings.json\nupdate.sh\n.cache/uv/cached.bin\n../escape.txt\n",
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
    check("POSIX backup excludes .cache/", not (bk_dir / ".cache").exists() and ".cache" in U.BACKUP_XD)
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
    check("POSIX prune protected .cache/",
          (base / ".cache" / "uv" / "cached.bin").is_file())
    _gi_txt = (ROOT / ".gitignore").read_text(encoding="utf-8")
    check(".gitignore ignores /.cache/", "/.cache/" in _gi_txt.splitlines())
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

# ── 6. llama-server probing passes LD_LIBRARY_PATH on Linux & case guard ─────
from backend import llama_manager_utils as LMU  # noqa: E402
from backend import manager_load as ML  # noqa: E402

_fake_bin = "/opt/hivemind/llama/b9999/llama-server"
_expected_dir = str(Path(_fake_bin).parent)
_seen_envs: list[dict[str, str] | None] = []


def _fake_probe_run(cmd, **kw):
    _seen_envs.append(kw.get("env"))
    m = mock.MagicMock()
    if "--help" in cmd:
        m.stdout = "--device --cache-type-k --n-cpu-moe --load-mode --draft-dspark"
        m.stderr = ""
    elif "--list-devices" in cmd:
        m.stdout = "Vulkan0: AMD Radeon"
        m.stderr = ""
    else:
        m.stdout = "version: 9999 (abc1234)"
        m.stderr = ""
    m.returncode = 0
    return m


with mock.patch.object(LMU.platform, "system", return_value="Linux"), \
     mock.patch.object(ML.subprocess, "run", side_effect=_fake_probe_run), \
     mock.patch.object(LMU.subprocess, "run", side_effect=_fake_probe_run):
    _seen_envs.clear()
    _res_all = ML._probe_all(_fake_bin)
    check("_probe_all passes LD_LIBRARY_PATH on Linux",
          len(_seen_envs) >= 2 and all(
              isinstance(e, dict) and f"{_expected_dir}:{_expected_dir}/lib" in e.get("LD_LIBRARY_PATH", "")
              for e in _seen_envs
          ))
    check("_probe_all detects flags from probe output", _res_all[4] is True and _res_all[5] is True)

    _seen_envs.clear()
    _bnum = LMU._probe_binary_build(_fake_bin)
    check("_probe_binary_build passes LD_LIBRARY_PATH on Linux",
          _bnum == 9999 and bool(_seen_envs) and all(
              isinstance(e, dict) and f"{_expected_dir}:{_expected_dir}/lib" in e.get("LD_LIBRARY_PATH", "")
              for e in _seen_envs
          ))

    _seen_envs.clear()
    _dev_ok = LMU._probe_backend_devices(_fake_bin, "vulkan")
    check("_probe_backend_devices passes LD_LIBRARY_PATH on Linux",
          _dev_ok is True and bool(_seen_envs) and all(
              isinstance(e, dict) and f"{_expected_dir}:{_expected_dir}/lib" in e.get("LD_LIBRARY_PATH", "")
              for e in _seen_envs
          ))

# Case-sensitive path comparison on POSIX in _gguf_path_to_model_name
_lmu_src = (ROOT / "backend" / "llama_manager_utils.py").read_text(encoding="utf-8")
check("_gguf_path_to_model_name guards .lower() on os.name == 'nt'",
      'os.name == "nt"' in _lmu_src and "if _is_win:" in _lmu_src)

# ── 7. deploy/fetch_models.py Linux sysfs VRAM fallback ──────────────────────
from deploy import _common as DC  # noqa: E402
from deploy import fetch_models as FM  # noqa: E402

with mock.patch.object(DC, "probe_windows_registry_vram", return_value=(0.0, "")), \
     mock.patch.object(DC, "probe_nvidia_smi_vram", return_value=(0.0, "")), \
     mock.patch.object(DC, "probe_linux_sysfs_vram", return_value=16.0), \
     mock.patch.object(DC, "probe_ram_gb", return_value=32.0):
    _v_gb, _r_gb, _g_name = FM.probe_hardware()
check("fetch_models.probe_hardware uses Linux sysfs VRAM fallback",
      _v_gb >= 16.0 and _r_gb == 32.0, f"got vram={_v_gb}, ram={_r_gb}, gpu={_g_name!r}")

# ── 8. Gateway NoKeyringError handling & POSIX start_new_session ─────────────
import asyncio  # noqa: E402
import types  # noqa: E402
from hivemind_gateway import main as GWM  # noqa: E402


class _FakeKeyringError(Exception):
    pass


class _FakeNoKeyringError(_FakeKeyringError):
    pass


_fake_ke_mod = types.ModuleType("keyring.errors")
setattr(_fake_ke_mod, "KeyringError", _FakeKeyringError)
setattr(_fake_ke_mod, "NoKeyringError", _FakeNoKeyringError)


class _FakeApi:
    def __init__(self, _tok: str):
        pass

    async def get_me(self) -> dict:
        return {"username": "test_bot"}

    async def close(self) -> None:
        pass


def _raising_store(_svc: str, _key: str, _val: str) -> None:
    raise _FakeNoKeyringError("No recommended backend was available.")


_caught_startup = False
_caught_msg = ""
with mock.patch.dict(sys.modules, {"keyring.errors": _fake_ke_mod}), \
     mock.patch.object(GWM, "TelegramApi", _FakeApi):
    try:
        asyncio.run(GWM.perform_token_setup("123:abc", store=_raising_store))
    except GWM.StartupError as exc:
        _caught_startup = True
        _caught_msg = str(exc)
check("perform_token_setup catches NoKeyringError as StartupError",
      _caught_startup and GWM.TOKEN_ENV_VAR in _caught_msg, _caught_msg[:120])

_gw_router_src = (ROOT / "routers" / "gateway.py").read_text(encoding="utf-8")
check("routers/gateway.py sets start_new_session=True on POSIX",
      'start_new_session' in _gw_router_src)

# ── 9. CI linux-core.yml runs Linux parity & path suites ─────────────────────
_ci_yml = (ROOT / ".github" / "workflows" / "linux-core.yml").read_text(encoding="utf-8")
check("linux-core.yml runs test_linux_parity.py", "tests/test_linux_parity.py" in _ci_yml)
check("linux-core.yml runs test_linux_paths.py", "tests/test_linux_paths.py" in _ci_yml)

# ── 10. Polishing regression pins ────────────────────────────────────────────
# Step 5 delegates to deploy/linux_install_tools.py (shared with update/move).
from deploy import linux_install_tools as _LIT  # noqa: E402
check("install.sh step 5 uses the shared desktop-entry generator",
      "linux_install_tools.py\" desktop --base" in inst_sh)
_de_txt = _LIT.desktop_entry_text(ROOT)
check("desktop entry icon points to an existing PNG (rendered by every desktop)",
      "static/favicon-32x32.png" in _de_txt.replace("\\", "/")
      and (ROOT / "static" / "favicon-32x32.png").is_file())
check("desktop entry Exec= is quote-safe",
      _LIT._desktop_exec_escape('/a "b" $c `d` 50%') == '/a \\"b\\" \\$c \\`d\\` 50%%')

_lsp_sh = (ROOT / "deploy" / "install_lsp_packs.sh").read_text(encoding="utf-8")
check("install_lsp_packs.sh uses npm_install_global helper with permission/prefix check",
      "npm_install_global()" in _lsp_sh and "npm prefix -g" in _lsp_sh and "--prefix" in _lsp_sh)

_inst_linux_sh = (ROOT / "deploy" / "install_linux.sh").read_text(encoding="utf-8")
check("install_linux.sh runs playwright install-deps chromium",
      "playwright install-deps chromium" in _inst_linux_sh)
check("install_linux.sh auto-detects ROCm and CPU fallback",
      "/dev/kfd" in _inst_linux_sh and 'LLAMA_BACKEND="rocm"' in _inst_linux_sh
      and 'LLAMA_BACKEND="cpu"' in _inst_linux_sh)
check("install_linux.sh persists tts_backend for --woof/--tts",
      "tts_backend" in _inst_linux_sh and '--woof' in _inst_linux_sh)

_stop_sh = (ROOT / "stop_llama.sh").read_text(encoding="utf-8")
check("stop_llama.sh has /proc/net/tcp fallback and systemd hint",
      "/proc/net/tcp" in _stop_sh and "systemctl is-active" in _stop_sh)

_start_phases_src = (ROOT / "backend" / "llama_start_phases.py").read_text(encoding="utf-8")
check("llama_start_phases.py sets start_new_session=True on POSIX",
      'start_new_session' in _start_phases_src)

_slots_src = (ROOT / "backend" / "llama_slots.py").read_text(encoding="utf-8")
check("llama_slots.py uses guarded killpg on POSIX",
      "killpg" in _slots_src and "getpgrp" in _slots_src)

_health_src = (ROOT / "backend" / "manager_health.py").read_text(encoding="utf-8")
check("manager_health.py uses exact pkill -x instead of broad pkill -9 -f llama-server",
      '["pkill", "-9", "-x", name]' in _health_src
      and '["pkill", "-9", "-f", "llama-server"]' not in _health_src
      and '["kill", "-9"' not in _health_src)

_decider_src = (ROOT / "deploy" / "fetch_decider.py").read_text(encoding="utf-8")
check("fetch_decider.py probes Path.home() on POSIX", "Path.home()" in _decider_src)

for _rel, _needle in (
    ("tools/browser.py", ".venv/bin/python"),
    ("tools/env_check.py", "./install.sh"),
    ("deploy/recommend_models.py", "./setup_models.sh"),
    ("tools/scan_models.py", "./start_hivemind.sh"),
):
    _txt = (ROOT / _rel).read_text(encoding="utf-8")
    check(f"{_rel} has POSIX hint {_needle!r}", _needle in _txt)

# ── 11. Second-pass Linux audit fixes ────────────────────────────────────────
_start_sh = (ROOT / "start_hivemind.sh").read_text(encoding="utf-8")
_start_sh_code = "\n".join(
    ln for ln in _start_sh.splitlines() if not ln.lstrip().startswith("#")
)
check("start_hivemind.sh does not require win32-only keyring/tzdata",
      "keyring" not in _start_sh_code and "tzdata" not in _start_sh_code and "watchfiles" in _start_sh_code)

from infra import lsp_registry as LR  # noqa: E402
check("lsp_registry defines posix_extra_bin_dirs", callable(getattr(LR, "posix_extra_bin_dirs", None)))
with tempfile.TemporaryDirectory() as _lsp_td:
    _fake_bin_dir = Path(_lsp_td) / ".local" / "bin"
    _fake_bin_dir.mkdir(parents=True)
    _fake_srv = _fake_bin_dir / "fake-lsp-bin"
    _fake_srv.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    with mock.patch.object(LR.sys, "platform", "linux"), \
         mock.patch.object(LR.shutil, "which", side_effect=lambda n, path=None: str(_fake_srv) if path and str(_fake_bin_dir) in path else None), \
         mock.patch.object(LR, "posix_extra_bin_dirs", return_value=[str(_fake_bin_dir)]):
        _resolved = LR._find_exe("fake-lsp-bin")
check("lsp_registry._find_exe uses posix_extra_bin_dirs on Linux", _resolved == str(_fake_srv))

from deploy import fetch_llamacpp as FL  # noqa: E402
with tempfile.TemporaryDirectory() as _fl_td:
    _root_fl = Path(_fl_td) / "llama-b9999"
    (_root_fl / "bin").mkdir(parents=True)
    (_root_fl / "lib").mkdir(parents=True)
    _fl_exe = _root_fl / "bin" / "llama-server"
    _fl_exe.write_text("", encoding="utf-8")
    (_root_fl / "lib" / "libggml-vulkan.so.0").write_text("", encoding="utf-8")
    with mock.patch.object(FL, "_IS_WIN", False):
        _miss_vk = FL._verify_backend_dlls(_fl_exe, "vulkan")
    with mock.patch.object(LMU.platform, "system", return_value="Linux"):
        _sib_env = LMU._build_llama_spawn_env(_fl_exe)
check("fetch_llamacpp._verify_backend_dlls finds sibling ../lib/libggml-vulkan.so.0", _miss_vk == [])
check("_build_llama_spawn_env includes sibling ../lib for bin/llama-server",
      isinstance(_sib_env, dict) and str(_root_fl / "lib") in _sib_env.get("LD_LIBRARY_PATH", ""))

_fl_src = (ROOT / "deploy" / "fetch_llamacpp.py").read_text(encoding="utf-8")
check("fetch_llamacpp uses rglob for nested llama-server", "target.rglob(SERVER_NAME)" in _fl_src)
check("fetch_llamacpp skips 90s Defender wait on Linux", "_verify_attempts = 10 if _IS_WIN else 1" in _fl_src)

_pf_src = (ROOT / "backend" / "llama_preflight.py").read_text(encoding="utf-8")
check("llama_preflight uses pgrep -x and guarded killpg",
      '["pgrep", "-x", image]' in _pf_src and '["pgrep", "-f"' not in _pf_src and "killpg" in _pf_src)

_vram_r_src = (ROOT / "routers" / "vram.py").read_text(encoding="utf-8")
check("routers/vram.py uses pgrep -c -x llama-server",
      '["pgrep", "-c", "-x", "llama-server"]' in _vram_r_src and '["pgrep", "-c", "-f"' not in _vram_r_src)

_ce_src = (ROOT / "backend" / "custom_engine.py").read_text(encoding="utf-8")
check("custom_engine.py passes _build_llama_spawn_env and start_new_session on POSIX",
      "_build_llama_spawn_env(bin_path)" in _ce_src and "start_new_session" in _ce_src)

_tts_src = (ROOT / "core" / "tts_engine.py").read_text(encoding="utf-8")
check("tts_engine.py defines _find_uvx fallback and uses it in status()",
      "def _find_uvx()" in _tts_src and '"uv": bool(_find_uvx())' in _tts_src)
_fake_tts_audio = types.ModuleType("core.tts_audio")
setattr(_fake_tts_audio, "MAX_CHARS", 1000)
_fake_tts_woof = types.ModuleType("core.tts_woof")
setattr(_fake_tts_woof, "stop", lambda: None)
with mock.patch.dict(sys.modules, {"core.tts_audio": _fake_tts_audio, "core.tts_woof": _fake_tts_woof}):
    from core import tts_engine as TE  # noqa: E402
    with tempfile.TemporaryDirectory() as _uv_td:
        _uv_home = Path(_uv_td)
        (_uv_home / ".local" / "bin").mkdir(parents=True)
        _fake_uvx = _uv_home / ".local" / "bin" / "uvx"
        _fake_uvx.write_text("#!/bin/sh\n", encoding="utf-8")
        # _find_uvx() requires os.access(X_OK) on POSIX; write_text leaves 0644.
        _fake_uvx.chmod(0o755)
        with mock.patch.object(TE.os, "name", "posix"), \
             mock.patch.object(TE.shutil, "which", return_value=None), \
             mock.patch("pathlib.Path.home", return_value=_uv_home):
            _found_uvx = TE._find_uvx()
check("tts_engine._find_uvx finds ~/.local/bin/uvx fallback on POSIX", _found_uvx == str(_fake_uvx))

check("install_linux.sh installs uv to /usr/local/bin when only /root/* exists",
      '"$_UV_BIN" == /root/*' in _inst_linux_sh)

_lm_src = (ROOT / "backend" / "llama_models.py").read_text(encoding="utf-8")
check("llama_models.py guards USERPROFILE/LOCALAPPDATA on os.name == 'nt'",
      'if os.name == "nt":' in _lm_src)

check("install.sh uses safe empty array expansion for PASSTHROUGH_ARGS",
      '${PASSTHROUGH_ARGS[@]+"${PASSTHROUGH_ARGS[@]}"}' in inst_sh)

_co_sh = (ROOT / "deploy" / "check_optionals.sh").read_text(encoding="utf-8")
check("check_optionals.sh guards find | head under pipefail", "|| true; } | head -n 1" in _co_sh)

# Custom Linux installation paths & escaping (Deep Audit #1)
check("install_linux.sh supports --dir/--log-dir/--models-dir/--service-user",
      "--install-dir" in _inst_linux_sh and "--log-dir" in _inst_linux_sh
      and "--models-dir" in _inst_linux_sh and "--service-user" in _inst_linux_sh)
check("install_linux.sh uses .venv/bin/python -m pip (no shebang path-length trap)",
      ".venv/bin/python" in _inst_linux_sh and "-m pip" in _inst_linux_sh)
_svc_txt = (ROOT / "deploy" / "hivemind.service").read_text(encoding="utf-8")
check("hivemind.service includes .npm-global/bin in PATH", "/opt/hivemind/.npm-global/bin" in _svc_txt)
check("install.sh forwards HIVEMIND_INSTALL_DIR/LOG_DIR/MODELS_DIR/SERVICE_USER via sudo env",
      "HIVEMIND_INSTALL_DIR" in inst_sh and "HIVEMIND_MODELS_DIR" in inst_sh)

# MCP _TEST_CMD_RE allows safe relative .venv/venv python paths
from infra import mcp_server as _MS  # noqa: E402
check("mcp_server _is_safe_test_cmd accepts .venv/bin/python -m pytest",
      _MS._is_safe_test_cmd(".venv/bin/python -m pytest -q"))
check("mcp_server _is_safe_test_cmd accepts .venv\\Scripts\\python.exe -m pytest",
      _MS._is_safe_test_cmd(r".venv\Scripts\python.exe -m pytest -q"))
check("mcp_server _is_safe_test_cmd rejects parent-traversal venv path",
      not _MS._is_safe_test_cmd("../.venv/bin/python -m pytest"))

sys.exit(h.finish("linux_parity"))
