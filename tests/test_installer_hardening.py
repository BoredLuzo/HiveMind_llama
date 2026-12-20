"""Installer hardening (audit r4): install_linux.sh + fetch_llamacpp.py.

Covers the crash / data-loss class found in the audit:
  1. rsync --delete semantics: every runtime/user-data path is excluded, so a
     re-run cannot wipe downloaded models (30 GB), llama.cpp builds, uv/HF
     caches or gateway/memory state. The tar fallback mirrors the same list.
  2. model_configs is RELEASE SOURCE (models_registry.py + per-model
     profiles) and must be installed; only the runtime-extended tag map is
     protected.
  3. error propagation: no silent `|| true`, package-manager/uv/curl failures
     warn and fall back instead of aborting a half-done install.
  4. temp collisions: no fixed /tmp names (TTS check wav via mktemp).
  5. non-systemd hosts: systemctl guarded, unit path reported.
  6. fetch_llamacpp: verify-before-delete staging swap, .staging dirs are
     not "installed builds", safe tar extraction (path traversal), chunked
     sha256.
  7. fetch_decider: `--dir` outside the repo root must not crash on the
     success path (target.relative_to raised ValueError).

Run: python tests/test_installer_hardening.py   (pure source guards + temp
dir simulations - no network, no install)
"""
from __future__ import annotations

import io
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

passed = failed = 0


def ok(name, extra=""):
    global passed
    passed += 1
    print(f"  PASS {name} {extra}")


def fail(name, extra=""):
    global failed
    failed += 1
    print(f"  FAIL {name} {extra}")


def check(name, cond, extra=""):
    (ok if cond else fail)(name, extra)


SH = (ROOT / "deploy" / "install_linux.sh").read_text(encoding="utf-8", errors="replace")
FL_SRC = (ROOT / "deploy" / "fetch_llamacpp.py").read_text(encoding="utf-8")

# ── 1. shell syntax gate ────────────────────────────────────────────────────
_bash = shutil.which("bash")
if _bash:
    r = subprocess.run([_bash, "-n", "deploy/install_linux.sh"],
                       cwd=str(ROOT), capture_output=True, text=True)
    check("bash -n install_linux.sh", r.returncode == 0, (r.stderr or "").strip()[:120])
else:
    check("bash -n install_linux.sh (bash unavailable - skipped)", True, "(no bash on PATH)")

LSP = (ROOT / "deploy" / "install_lsp_packs.bat").read_text(
    encoding="utf-8", errors="replace")
check("LSP check refreshes the PATH after winget/rustup installs",
      "PATH-REFRESH" in LSP
      and "GetEnvironmentVariable('Path','Machine')" in LSP
      and r"%ProgramFiles%\LLVM\bin" in LSP)

# ── 2. rsync --delete protection set (+ tar fallback parity) ───────────────
_rsync_block = SH[SH.index("rsync -a --delete"):SH.index('"$SCRIPT_DIR"/ "$INSTALL_DIR"/')]
_tar_block = SH[SH.index("tar -C \"$SCRIPT_DIR\""):SH.index('-cf - . | tar')]
_rsync_ex = set(re.findall(r"--exclude '([^']+)'", _rsync_block))
_tar_ex = {"./" + x if not x.startswith("./") else x
           for x in re.findall(r"--exclude='([^']+)'", _tar_block)}

# runtime data the update contract (update_prune.ps1 $protDirs) protects
for d in ("/models", "/llama", "/.cache", "/custom_prompts", "/.hive_uploads",
          "/learning_logs"):
    check(f"rsync protects {d}/ from --delete", d in _rsync_ex)
    check(f"tar fallback excludes .{d}", ("." + d) in _tar_ex)
# runtime state files (update_prune.ps1 $protFiles, not shipped by the repo)
for f in ("/models.json", "/memory.json", "/vision_model.json",
          "/routing_weights.json", "/gateway_state.json",
          "/gateway_audit.jsonl", "/gateway.disabled"):
    check(f"rsync protects {f}", f in _rsync_ex)
    check(f"tar fallback excludes .{f}", ("." + f) in _tar_ex)
# the runtime-extended tag map stays protected ...
check("runtime tag map protected",
      "/model_configs/gguf_filename_tags.json" in _rsync_ex
      and "./model_configs/gguf_filename_tags.json" in _tar_ex)
# ... while the REQUIRED SOURCE package is no longer skipped entirely
check("model_configs is installed (was wrongly excluded as user state)",
      "--exclude 'model_configs'" not in _rsync_block
      and "--exclude='./model_configs'" not in _tar_block)
# anchored: an unanchored `models` would also match model_configs/models/
check("models exclude is path-anchored", "/models" in _rsync_ex
      and "'models'" not in _rsync_block.replace("--exclude '/models'", ""))
# audit 2026-12-09: runtime session/learning data inside source packages
for d in ("/infra/sessions", "/model_configs/learning_logs"):
    check(f"rsync protects {d}/ from --delete", d in _rsync_ex)
    check(f"tar fallback excludes .{d}", ("." + d) in _tar_ex)
check("every rsync exclude has a tar fallback twin",
      {"./" + x.lstrip("/") for x in _rsync_ex} ==
      {x for x in _tar_ex})

# ── 3. error propagation ────────────────────────────────────────────────────
check("no silent || true left", "|| true" not in SH.replace(
    "# ERROR-PROPAGATION (audit r4): this was `... || true`, which hid the", ""))
check("voice pip failure warns instead of dying silently",
      "if ! \"$INSTALL_DIR/.venv/bin/pip\" install -q -r" in SH
      and "requirements-voice.txt could not be installed" in SH)
check("package-manager failures are non-fatal warnings",
      "apt-get update -qq || echo" in SH
      and "dnf install -y curl python3 python3-pip" in SH
      and "dnf install failed (offline?) - continuing" in SH
      and "pacman install failed (offline?) - continuing" in SH)
check("uv install failure falls through to the pip fallback",
      "if ! curl -LsSf https://astral.sh/uv/install.sh" in SH
      and "uv could not be installed (offline?)" in SH)
check("uv is installed where the script looks for it",
      'UV_INSTALL_DIR="/usr/local/bin"' in SH)
check("the script resolves the repo root from deploy/",
      'SCRIPT_DIR/../pyproject.toml' in SH)
check("Linux sync keeps optional packages (--inexact)",
      "--frozen --inexact" in SH)
check("the uv-managed .local runtime is excluded from re-sync",
      "--exclude '/.local'" in SH and "--exclude='./.local'" in SH)
check("uv sync failure falls back instead of aborting",
      "uv sync --all-extras --frozen --inexact; then" in SH
      and "falling back to python3+pip" in SH)
check("pip fallback still present", "python3 -m venv \"$INSTALL_DIR/.venv\"" in SH)

# ── 4. temp collisions / concurrency ────────────────────────────────────────
check("TTS check wav uses mktemp (no fixed /tmp name)",
      "mktemp \"${TMPDIR:-/tmp}/hivemind_tts_check.XXXXXXXX.wav\"" in SH
      and "/tmp/hivemind_tts_check.wav" not in SH)
check("fetch_llamacpp downloads into a per-process temp dir",
      "tempfile.mkdtemp(prefix=\"hivemind-llamacpp-\")" in FL_SRC
      and 'Path(tempfile.gettempdir()) / asset["name"]' not in FL_SRC)

# ── 5. systemd / ownership ──────────────────────────────────────────────────
check("systemctl guarded on non-systemd hosts",
      '[ -d /run/systemd/system ]' in SH
      and SH.index("[ -d /run/systemd/system ]") < SH.index("systemctl daemon-reload"))
check("non-systemd path reports the unit + manual start",
      "systemd is not running (container?)" in SH)
check("install_linux.sh warns about a non-systemd host before installing",
      "systemd is not running on this host" in SH
      and SH.index("systemd is not running on this host") < SH.index("Creating $SVC_USER user"))
check("destination chowned to the service user",
      'chown -R "$SVC_USER:$SVC_GROUP" "$INSTALL_DIR" "$LOG_DIR"' in SH)
check("uv python provisioned under the install dir (not root's 0700 home)",
      "UV_PYTHON_INSTALL_DIR=\"$INSTALL_DIR/.cache/uv/python\"" in SH)

# quoting spot checks (paths with spaces must stay quoted)
check("rsync src/dst quoted", '"$SCRIPT_DIR"/ "$INSTALL_DIR"/' in SH)
check("service copy quoted", '"$INSTALL_DIR/deploy/hivemind.service" "$SERVICE_FILE"' in SH)

# ── 5b. Linux audit 2026-12-09: target guard, GPU runtime, small fixes ─────
INST_SH = (ROOT / "install.sh").read_text(encoding="utf-8", errors="replace")
LSP_SH = (ROOT / "deploy" / "install_lsp_packs.sh").read_text(encoding="utf-8", errors="replace")
UPD_SH = (ROOT / "update.sh").read_text(encoding="utf-8", errors="replace")
STOP_SH = (ROOT / "stop_llama.sh").read_text(encoding="utf-8", errors="replace")
_TOUCHED_SH = ("deploy/install_linux.sh", "install.sh", "update.sh", "stop_llama.sh",
               "deploy/install_lsp_packs.sh")
for _rel in _TOUCHED_SH:
    check(f"{_rel} is LF-only", b"\r" not in (ROOT / _rel).read_bytes())
    if _bash and _rel != "deploy/install_linux.sh":
        r = subprocess.run([_bash, "-n", _rel], cwd=str(ROOT), capture_output=True, text=True)
        check(f"bash -n {_rel}", r.returncode == 0, (r.stderr or "").strip()[:120])


def _sh_func(src: str, name: str) -> str:
    m = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", src, re.S | re.M)
    return m.group(0) if m else ""


_GUARD_FN = _sh_func(SH, "_guard_target_dir")
check("install_linux.sh defines _guard_target_dir", bool(_GUARD_FN))
_g_inst = SH.find('_guard_target_dir install "$INSTALL_DIR"')
_g_log = SH.find('_guard_target_dir log "$LOG_DIR"')
check("guard is called for --dir and --log-dir", _g_inst > 0 and _g_log > 0)
check("guard runs after the realpath resolution",
      SH.index('INSTALL_DIR="$(_expand_and_resolve_path "$INSTALL_DIR")"') < _g_inst
      and SH.index('LOG_DIR="$(_expand_and_resolve_path "$LOG_DIR")"') < _g_log)
_first_use = min(SH.index(x) for x in ("useradd --system", 'mkdir -p "$INSTALL_DIR"',
                                       "rsync -a --delete", 'tar -C "$SCRIPT_DIR"',
                                       'chown -R "$SVC_USER', 'mkdir -p "$LOG_DIR"'))
check("guard runs before useradd/mkdir/rsync/tar/chown",
      0 < _g_inst < _first_use and 0 < _g_log < _first_use)
_roots_m = re.search(r"system_roots=\(([^)]*)\)", _GUARD_FN)
_roots = set((_roots_m.group(1) if _roots_m else "").split())
for _r in ("/opt", "/usr", "/etc", "/var", "/var/log", "/var/lib", "/home", "/root",
           "/tmp", "/bin", "/boot", "/dev", "/lib", "/lib64", "/proc", "/run", "/sbin",
           "/srv", "/sys"):
    check(f"guard refuses system root {_r}", _r in _roots)
check("guard refuses / and $HOME itself",
      '"$dir" = "/"' in _GUARD_FN and '"${HOME:-}"' in _GUARD_FN)
check("guard accepts a non-empty install dir only with the HiveMind marker",
      '"$dir/server.py"' in _GUARD_FN and '"$dir/core/version.py"' in _GUARD_FN)
check("guard accepts a non-empty log dir only with hivemind.log",
      '"$dir/hivemind.log"' in _GUARD_FN)

_ROCM_FN = _sh_func(SH, "_has_rocm_userspace")
check("rocm needs ROCm user-space (rocminfo + /opt/rocm or libamdhip64)",
      "rocminfo" in _ROCM_FN and "/opt/rocm" in _ROCM_FN and "libamdhip64" in _ROCM_FN
      and 'elif _has_rocm_userspace; then\n  LLAMA_BACKEND="rocm"' in SH)
check("/dev/kfd alone no longer selects rocm",
      not re.search(r"\[ -e /dev/kfd \] \|\|", SH) and not re.search(r"\[ -e /dev/kfd \] \|\|", INST_SH))
check("ldconfig -p is never piped into grep -q (pipefail SIGPIPE)",
      "ldconfig -p | grep" not in SH and "ldconfig -p | grep" not in INST_SH)
check("vulkan runtime installed by the package step",
      "_apt_vk=(libvulkan1 mesa-vulkan-drivers)" in SH
      and "_dnf_vk=(vulkan-loader mesa-vulkan-drivers)" in SH
      and "_pac_vk=(vulkan-icd-loader vulkan-radeon vulkan-intel)" in SH)
_pkg_i = SH.index("[2/8] Installing system dependencies")
_vk_fb = SH.find('LLAMA_BACKEND="cpu"', _pkg_i)
check("vulkan verified via libvulkan.so.1 after packages, cpu fallback before llama fetch",
      "_ldconfig_has libvulkan.so.1" in SH and 0 < _vk_fb < SH.index("[4b/8]")
      and "falling back to cpu" in SH)
check("install.sh uses the same rocm/vulkan detection",
      "libamdhip64" in _sh_func(INST_SH, "hm_has_rocm_userspace")
      and "libvulkan.so.1" in _sh_func(INST_SH, "hm_has_vulkan_runtime")
      and 'BACKEND="$(hm_detect_backend)"' in INST_SH)
check("install.sh installs no distro packages (hints only)",
      not re.search(r"^\s*(sudo\s+)?(apt-get|apt|dnf|pacman|zypper)\s+(install|-S)", INST_SH, re.M))
check("install.sh --systemd warns early without a running systemd",
      "systemd is not running on this host" in INST_SH
      and INST_SH.index("systemd is not running on this host") < INST_SH.index('_ask_install_dir "/opt/hivemind"'))
check("no partial-upgrade pacman -Sy",
      "pacman -Sy" not in SH and "pacman -Sy" not in LSP_SH
      and "pacman -S --needed" in SH and "pacman -S --needed" in LSP_SH)
check("su traverse check passes the path as $1 (sh as $0)",
      """su -s /bin/sh "$SVC_USER" -c 'test -x "$1"' sh "$INSTALL_DIR\"""" in SH
      and """'test -x "$1"' -- "$INSTALL_DIR\"""" not in SH)
check("service-user traversal is checked before system packages/files are installed",
      "_traverse_probe" in SH and "cannot traverse '$_traverse_probe'" in SH
      and SH.index("cannot traverse '$_traverse_probe'") < SH.index("[2/8] Installing system dependencies"))
check("traversal preflight checks as the service user and suggests ACL/chmod or /opt-/srv",
      'runuser -u "$SVC_USER" -- test -x "$_traverse_probe"' in SH
      and "setfacl -m u:$SVC_USER:x" in SH and "chmod o+x" in SH
      and "under /opt or /srv" in SH)
_upd_last = UPD_SH.rstrip().splitlines()[-1]
check("update.sh self-swap failure warns and exits non-zero",
      "FINAL SELF-SWAP" in UPD_SH and "self-swap failed" in _upd_last
      and "exit 1" in _upd_last and _upd_last.endswith('exit "$UPD_RC"'))
check("stop_llama.sh pgrep count defaults to 0 (no `|| echo 1`)",
      "|| echo 1" not in STOP_SH and 'LLAMA_LEFT="${LLAMA_LEFT:-0}"' in STOP_SH)


def _usable_bash() -> str | None:
    """A bash that shares this filesystem (Git Bash on Windows, not WSL's)."""
    cands = [shutil.which("bash")]
    if sys.platform == "win32":
        cands = [c for c in cands if c and "system32" not in c.lower()]
        cands += [r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe"]
    for c in cands:
        if c and Path(c).is_file():
            try:
                r = subprocess.run([c, "-c", "d=$(mktemp -d) && rm -rf \"$d\" && echo ok"],
                                   capture_output=True, text=True, timeout=30)
            except (OSError, subprocess.SubprocessError):
                continue
            if r.returncode == 0 and r.stdout.strip() == "ok":
                return c
    return None


def test_guard_target_dir_behavior():
    """Run the real _guard_target_dir in bash against temp dirs."""
    bash = _usable_bash()
    if not bash:
        check("guard behaviour (bash unavailable - skipped)", True, "(no usable bash)")
        return
    resolve_fn = _sh_func(SH, "_expand_and_resolve_path")
    script = "\n".join([
        "set -u", 'CALL_CWD="$PWD"', "unset SUDO_USER", resolve_fn, _GUARD_FN,
        'T="$(mktemp -d)"', 'export HOME="$T/home"', 'mkdir -p "$HOME"',
        '_run() { local n="$1"; shift; ( _guard_target_dir "$@" ) >/dev/null 2>&1; echo "$n=$?"; }',
        "_run root install /",
        "_run opt install /opt",
        "_run usr install /usr",
        "_run varlog log /var/log",
        '_run home install "$(_expand_and_resolve_path "$HOME")"',
        '_run fresh install "$T/new/hivemind"',
        'mkdir -p "$T/empty"; _run empty install "$T/empty"',
        'mkdir -p "$T/foreign"; echo x > "$T/foreign/data.txt"; _run foreign install "$T/foreign"',
        'mkdir -p "$T/hm/core"; : > "$T/hm/server.py"; : > "$T/hm/core/version.py"; _run marker install "$T/hm"',
        'mkdir -p "$T/logs"; : > "$T/logs/hivemind.log"; _run logmarker log "$T/logs"',
        '_run logforeign log "$T/foreign"',
        ': > "$T/afile"; _run notdir install "$T/afile"',
        'rm -rf "$T"',
    ]) + "\n"
    # bytes, not text=True: Windows text pipes would turn \n into \r\n.
    r = subprocess.run([bash, "-s"], input=script.encode("utf-8"), capture_output=True, timeout=60)
    out = r.stdout.decode("utf-8", "replace")
    err = r.stderr.decode("utf-8", "replace")
    res = dict(ln.strip().split("=", 1) for ln in out.splitlines() if "=" in ln)
    expect = {"root": "1", "opt": "1", "usr": "1", "varlog": "1", "home": "1",
              "fresh": "0", "empty": "0", "foreign": "1", "marker": "0",
              "logmarker": "0", "logforeign": "1", "notdir": "1"}
    for name, want in expect.items():
        check(f"guard {name}: exit {want}", res.get(name) == want,
              f"(got {res.get(name)!r}; stderr={err.strip()[:120]!r})")


# ── 6. fetch_llamacpp: verify-before-delete + staging ──────────────────────
check("extraction+swap factored (_extract_and_swap)", "def _extract_and_swap(" in FL_SRC)
check("old build removed only after verification",
      FL_SRC.index("def _extract_and_swap(") <
      FL_SRC.index('print(f"    Removing old version:'))
check("staging dirs are not 'installed builds'",
      'if ".staging" in exe.parent.name:' in FL_SRC)
check("safe tar extraction present", "filter=\"data\"" in FL_SRC)
check("digest hashed in chunks (no read_bytes RAM spike)",
      "def _sha256_file(" in FL_SRC and "tmp_zip.read_bytes()" not in FL_SRC)
check("cudart digest mismatch fails hard (not a warning)",
      "except RuntimeError as _cud_dig:" in FL_SRC)


def _import_llamacpp():
    import deploy.fetch_llamacpp as fl
    return fl


def test_existing_build_skips_staging():
    fl = _import_llamacpp()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        staging = root / "llama-b1200-bin-win-vulkan-x64.staging"
        (staging / "lib").mkdir(parents=True)
        (staging / fl.SERVER_NAME).write_text("half-extracted")
        good = root / "llama-b1100-bin-win-vulkan-x64"
        good.mkdir()
        (good / fl.SERVER_NAME).write_text("installed")
        old = fl.LLAMA_DIR
        fl.LLAMA_DIR = root
        try:
            have = fl.existing_build()
        finally:
            fl.LLAMA_DIR = old
        check("existing_build ignores .staging dirs",
              have is not None and have[0] == 1100, f"got {have}")


def test_extract_and_swap_preserves_old_build():
    fl = _import_llamacpp()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        target = root / "llama-b1000-bin-win-vulkan-x64"
        target.mkdir()
        (target / "keep.txt").write_text("working install")
        # corrupt archive: the old build must survive untouched
        bad = root / "llama-b1000-bin-win-vulkan-x64.zip"
        bad.write_bytes(b"PK\x03\x04 this is not a real zip")
        raised = False
        try:
            fl._extract_and_swap(bad, target, None)
        except (zipfile.BadZipFile, tarfile.TarError, OSError, EOFError, RuntimeError):
            raised = True
        check("corrupt archive raises", raised)
        check("corrupt archive keeps the old build", (target / "keep.txt").exists())
        check("no .staging leftovers after failure",
              not list(root.glob("*.staging")))
        # digest mismatch: same guarantee
        good_zip = root / "good.zip"
        with zipfile.ZipFile(good_zip, "w") as zf:
            zf.writestr("llama-server", "MZ fake binary")
        raised = False
        try:
            fl._extract_and_swap(good_zip, target, "sha256:" + "0" * 64)
        except RuntimeError:
            raised = True
        check("digest mismatch raises RuntimeError", raised)
        check("digest mismatch keeps the old build", (target / "keep.txt").exists())
        # valid archive + matching digest: atomic swap
        import hashlib
        digest = hashlib.sha256(good_zip.read_bytes()).hexdigest()
        fl._extract_and_swap(good_zip, target, "sha256:" + digest)
        check("valid archive replaces the old build",
              target.is_dir() and (target / "llama-server").exists()
              and not (target / "keep.txt").exists())
        check("swap leaves no staging dir", not list(root.glob("*.staging")))


def test_safe_tar_extract_rejects_traversal():
    fl = _import_llamacpp()
    # ".." members must be REJECTED outright
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        dest = root / "out"
        dest.mkdir()
        bad = root / "bad.tar.gz"
        with tarfile.open(bad, "w:gz") as tf:
            data = b"evil"
            ti = tarfile.TarInfo("../evil.txt")
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        raised = False
        try:
            with tarfile.open(bad) as tf:
                fl._safe_tar_extractall(tf, dest)
        except tarfile.TarError:
            raised = True
        check("traversal rejected: ../evil.txt", raised)
        check("nothing written outside dest: ../evil.txt",
              not (root / "evil.txt").exists() and not (dest / "evil.txt").exists())
    # absolute members: either rejected (old-Python fallback) or sanitized
    # INTO the destination by tarfile's data filter - never outside.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        dest = root / "out"
        dest.mkdir()
        bad = root / "abs.tar.gz"
        with tarfile.open(bad, "w:gz") as tf:
            data = b"evil"
            ti = tarfile.TarInfo("/abs-evil.txt")
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        raised = False
        try:
            with tarfile.open(bad) as tf:
                fl._safe_tar_extractall(tf, dest)
        except tarfile.TarError:
            raised = True
        contained = raised or ((dest / "abs-evil.txt").exists()
                               and not (root / "abs-evil.txt").exists())
        check("absolute member cannot escape dest", contained)


def test_sha256_file_chunked_matches():
    fl = _import_llamacpp()
    import hashlib
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "blob.bin"
        blob = bytes(range(256)) * 70000  # ~17.9 MB > one 1 MB chunk
        p.write_bytes(blob)
        check("_sha256_file matches hashlib",
              fl._sha256_file(p) == hashlib.sha256(blob).hexdigest())


def test_decider_outside_root_no_crash():
    import deploy.fetch_decider as fd
    with tempfile.TemporaryDirectory() as td:
        outside = Path(td) / "elsewhere" / "decider"
        with mock.patch.object(shutil, "which", return_value=str(Path(td) / "hf")), \
                mock.patch.object(fd.subprocess, "call", return_value=0):
            rc = fd.main(["--dir", str(outside)])
        check("fetch_decider --dir outside ROOT does not crash", rc == 0)
        check("decider target parent created", outside.parent.exists())


def test_linux_install_dir_prompt_and_root_update():
    """Install-dir prompt/sync (install.sh) and root-owned local updates (update.sh)."""
    ask_fn = _sh_func(INST_SH, "_ask_install_dir")
    sync_fn = _sh_func(INST_SH, "_sync_to_target_dir")
    expand_fn = _sh_func(INST_SH, "_expand_and_resolve_dir")
    check("install.sh defines _ask_install_dir and _sync_to_target_dir",
          bool(ask_fn) and bool(sync_fn))
    check("install-dir prompt asks, defaults on Enter and keeps prose off stdout",
          "Where should HiveMind be installed?" in ask_fn
          and "Enter = default" in ask_fn
          and 'if [ -z "$raw" ]' in ask_fn
          and '>&2' in ask_fn)
    check("install-dir expansion handles ~ before arbitrary ~/ paths",
          '${raw:2}' in expand_fn)
    check("install_linux.sh path expansion resolves ~/ paths too",
          '${raw:2}' in _sh_func(SH, "_expand_and_resolve_path"))

    _local_prompt = 'TARGET_DIR="$(_ask_install_dir "$SCRIPT_DIR")"'
    _systemd_prompt = 'TARGET_DIR="$(_ask_install_dir "/opt/hivemind")"'
    check("prompt defaults are current folder (local) and /opt/hivemind (--systemd)",
          _local_prompt in INST_SH and _systemd_prompt in INST_SH)
    _menu = INST_SH.index("Install HiveMind now? [Y/N/O/L/1-9]")
    _local_i = INST_SH.index(_local_prompt)
    _dispatch = INST_SH.index('case "$MODE" in')
    check("local install-dir prompt runs after confirmation and before dispatch",
          _menu < _local_i < _dispatch)
    check("local prompt is gated on FULL and non-explicit target",
          'if [ "$MODE" = "FULL" ] && [ "$TARGET_EXPLICIT" -eq 0 ]; then' in INST_SH)
    _sys_begin = INST_SH.index('if [ "$USE_SYSTEMD" -eq 1 ]; then')
    _sys_prompt_i = INST_SH.index(_systemd_prompt, _sys_begin)
    _sys_arg_i = INST_SH.index('PASSTHROUGH_ARGS+=(--install-dir "$TARGET_DIR")', _sys_begin)
    _sys_sudo_i = INST_SH.index("exec sudo env", _sys_begin)
    check("--systemd asks before sudo and forwards the resolved --install-dir",
          _sys_begin < _sys_prompt_i < _sys_arg_i < _sys_sudo_i)
    check("--systemd prompt is skipped by an explicit --dir/env target",
          'if [ "$TARGET_EXPLICIT" -eq 0 ]; then\n    TARGET_DIR="$(_ask_install_dir "/opt/hivemind")"' in INST_SH)
    check("explicit --dir/--install-dir and env mark the target explicit",
          "TARGET_EXPLICIT=1" in INST_SH
          and 'TARGET_DIR="${HIVEMIND_INSTALL_DIR:-}"' in INST_SH)
    check("only local FULL and --systemd call _ask_install_dir",
          len(re.findall(r'_ask_install_dir "', INST_SH)) == 2)
    _sync_calls = [m.start() for m in re.finditer(r"^  _sync_to_target_dir$", INST_SH, re.M)]
    check("custom-target sync never runs before menu confirmation",
          bool(_sync_calls) and all(i > _menu for i in _sync_calls))
    check("custom local sync uses the existing guard and clear unwritable error",
          '_guard_target_dir "$TARGET_DIR"' in sync_fn
          and "not writable" in sync_fn and "--systemd" in sync_fn)
    check("custom-target copy failures abort before install steps",
          "if ! rsync -a" in sync_fn and "if ! tar -C" in sync_fn
          and "Copying HiveMind to '$TARGET_DIR' failed (rsync)." in sync_fn
          and "Copying HiveMind to '$TARGET_DIR' failed (tar)." in sync_fn)
    check("install summary names the actual install directory",
          "   Directory:    $SCRIPT_DIR" in INST_SH)
    check("install.sh --help documents the prompt and explicit skip",
          "asks for the install directory" in INST_SH
          and "skip the install-directory prompt" in INST_SH)

    _upd_systemd = UPD_SH.index("runuser -u")
    _upd_fb = UPD_SH.index("ROOT-OWNED / MIXED-OWNERSHIP LOCAL INSTALL")
    _upd_direct = UPD_SH.index('"$PY" "$SCRIPT_DIR/deploy/updater.py" "$@"', _upd_fb)
    check("root-owned update fallback sits in the local else branch only",
          0 < _upd_systemd < _upd_fb < _upd_direct)
    check("local sudo retry requires Linux + non-root + non-writable dir/core files",
          '[ "$(uname -s 2>/dev/null)" = "Linux" ] && [ "$(id -u)" -ne 0 ]' in UPD_SH
          and '[ ! -w "$SCRIPT_DIR" ]' in UPD_SH
          and '[ ! -w "$SCRIPT_DIR/update.sh" ]' in UPD_SH
          and '[ ! -w "$SCRIPT_DIR/core/version.py" ]' in UPD_SH
          and '[ ! -w "$SCRIPT_DIR/deploy/updater.py" ]' in UPD_SH)
    check("local sudo retry preserves caller cwd and all arguments (including --zip)",
          'exec sudo env HIVEMIND_CALL_CWD="$HIVEMIND_CALL_CWD" bash "$SCRIPT_DIR/update.sh" "$@"'
          in UPD_SH)
    check("missing sudo gives an actionable error instead of a root fallback",
          "not writable and sudo is unavailable" in UPD_SH
          and "Re-run the update as the directory owner or as root" in UPD_SH)

    _readme = (ROOT / "README.md").read_text(encoding="utf-8")
    _guide = (ROOT / "docs" / "guide.md").read_text(encoding="utf-8")
    check("README documents the install-dir prompt and sudo-free local updates",
          "asks where to install" in _readme and "without sudo" in _readme)
    check("guide documents the install-dir prompt and root-owned update fallback",
          "ask for the install directory" in _guide
          and "root-owned local folder" in _guide
          and "retries once with sudo" in _guide)

    bash = _usable_bash()
    if not bash:
        check("install-dir prompt/sync behaviour (bash unavailable - skipped)", True,
              "(no usable bash)")
        return
    guard_fn = _sh_func(INST_SH, "_guard_target_dir")

    _ask_script = "\n".join([
        "set -u",
        'T="$(mktemp -d)"',
        'trap \'rm -rf "$T"\' EXIT',
        'export HOME="$T/home"',
        'mkdir -p "$HOME" "$T/caller"',
        'CALL_CWD="$(cd "$T/caller" && pwd -P)"',
        expand_fn, ask_fn,
        r'ask() { local n="$1" i="$2" d="$3" w="$4" got; got="$(printf "%s\n" "$i" | _ask_install_dir "$d" 2>/dev/null)"; if [ "$got" = "$w" ]; then echo "ask_$n=1"; else echo "ask_$n=0"; printf "ASK %s got=<%s> want=<%s>\n" "$n" "$got" "$w" >&2; fi; }',
        'ask default "" "$T/home/my hive" "$(realpath -m "$T/home/my hive")"',
        'ask relative "rel folder" "$T/home/default" "$(realpath -m "$CALL_CWD/rel folder")"',
        'ask home "~/sub dir" "$T/home/default" "$(realpath -m "$HOME/sub dir")"',
        'ask spaces "$T/space dir/hm" "$T/home/default" "$(realpath -m "$T/space dir/hm")"',
    ]) + "\n"
    _ar = subprocess.run([bash, "-s"], input=_ask_script.encode("utf-8"),
                         capture_output=True, timeout=60)
    _aout = _ar.stdout.decode("utf-8", "replace")
    _aerr = _ar.stderr.decode("utf-8", "replace")
    _ares = dict(ln.strip().split("=", 1) for ln in _aout.splitlines() if "=" in ln)
    check("prompt: Enter keeps default; relative/~ and spaces resolve in caller env",
          _ar.returncode == 0
          and all(_ares.get(k) == "1" for k in ("ask_default", "ask_relative", "ask_home", "ask_spaces")),
          f"out={_aout.strip()[:240]} err={_aerr.strip()[:240]}")

    _sync_script = "\n".join([
        "set -u",
        'T="$(mktemp -d)"',
        'trap \'rm -rf "$T"\' EXIT',
        'export HOME="$T/home"',
        'mkdir -p "$HOME" "$T/src/core" "$T/foreign"',
        'CALL_CWD="$T"',
        expand_fn, guard_fn, sync_fn,
        'printf "ok\\n" > "$T/src/README.md"',
        'printf "secret\\n" > "$T/src/settings.json"',
        ': > "$T/src/server.py"',
        ': > "$T/src/core/version.py"',
        'printf "stay\\n" > "$T/foreign/data.txt"',
        'SCRIPT_DIR="$(cd "$T/src" && pwd -P)"',
        'TARGET_DIR="$T/custom target/hm"',
        '_sync_to_target_dir >"$T/sync.log" 2>&1; echo "sync_rc=$?"',
        '[ -f "$TARGET_DIR/server.py" ] && [ -f "$TARGET_DIR/README.md" ] && [ -f "$TARGET_DIR/core/version.py" ] && echo "sync_copied=1" || echo "sync_copied=0"',
        '[ ! -e "$TARGET_DIR/settings.json" ] && echo "sync_excluded=1" || echo "sync_excluded=0"',
        '[ "$SCRIPT_DIR" = "$(cd "$TARGET_DIR" && pwd -P)" ] && echo "sync_script_dir=1" || echo "sync_script_dir=0"',
        'SCRIPT_DIR="$(cd "$T/src" && pwd -P)"; TARGET_DIR="$T/foreign"',
        '( _sync_to_target_dir ) >"$T/foreign.log" 2>&1; echo "foreign_rc=$?"',
        '[ "$(cat "$T/foreign/data.txt")" = "stay" ] && echo "foreign_kept=1" || echo "foreign_kept=0"',
        'SCRIPT_DIR="$(cd "$T/src" && pwd -P)"; TARGET_DIR="$SCRIPT_DIR"',
        '_sync_to_target_dir >/dev/null 2>&1; echo "samedir_rc=$?"',
        'mkdir -p "$T/fakebin"',
        r'printf "#!/usr/bin/env bash\nexit 1\n" > "$T/fakebin/tar"; chmod +x "$T/fakebin/tar"',
        r'cp "$T/fakebin/tar" "$T/fakebin/rsync"',
        'SCRIPT_DIR="$(cd "$T/src" && pwd -P)"; TARGET_DIR="$T/fail target"',
        '( PATH="$T/fakebin:$PATH" _sync_to_target_dir ) >"$T/fail.log" 2>&1; echo "copyfail_rc=$?"',
        'grep -q "Copying HiveMind" "$T/fail.log" && echo "copyfail_msg=1" || echo "copyfail_msg=0"',
    ]) + "\n"
    _sr = subprocess.run([bash, "-s"], input=_sync_script.encode("utf-8"),
                         capture_output=True, timeout=90)
    _sout = _sr.stdout.decode("utf-8", "replace")
    _serr = _sr.stderr.decode("utf-8", "replace")
    _sres = dict(ln.strip().split("=", 1) for ln in _sout.splitlines() if "=" in ln)
    check("custom sync copies code, excludes settings.json, and updates SCRIPT_DIR",
          _sres.get("sync_rc") == "0" and _sres.get("sync_copied") == "1"
          and _sres.get("sync_excluded") == "1" and _sres.get("sync_script_dir") == "1",
          f"out={_sout.strip()} err={_serr.strip()[:240]}")
    check("custom sync refuses foreign target and is a no-op for the source dir",
          _sres.get("foreign_rc") not in (None, "0")
          and _sres.get("foreign_kept") == "1" and _sres.get("samedir_rc") == "0",
          f"out={_sout.strip()}")
    check("custom sync aborts cleanly when the copy command fails",
          _sres.get("copyfail_rc") not in (None, "0") and _sres.get("copyfail_msg") == "1",
          f"out={_sout.strip()}")

    with tempfile.TemporaryDirectory() as _td:
        _r = subprocess.run(
            [bash, str(ROOT / "install.sh"), "--dir", "should_not_exist"],
            cwd=_td, input="N\n", capture_output=True, text=True, encoding="utf-8",
            timeout=60,
        )
        check("menu N with --dir copies nothing and asks no directory question",
              _r.returncode == 0
              and not (Path(_td) / "should_not_exist").exists()
              and "Aborted - nothing was installed." in _r.stdout
              and "Where should HiveMind be installed?" not in (_r.stdout + _r.stderr),
              f"rc={_r.returncode} stdout={_r.stdout[-200:]!r} stderr={_r.stderr[-200:]!r}")


if __name__ == "__main__":
    test_existing_build_skips_staging()
    test_extract_and_swap_preserves_old_build()
    test_safe_tar_extract_rejects_traversal()
    test_sha256_file_chunked_matches()
    test_decider_outside_root_no_crash()
    test_guard_target_dir_behavior()
    test_linux_install_dir_prompt_and_root_update()
    print()
    print(f"SUMMARY installer_hardening: {passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
