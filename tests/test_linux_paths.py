"""Linux/POSIX support paths (2026-09-08): gpu_backend cpu, POSIX binary
discovery, /proc/meminfo parser, /proc port-kill helpers, CPU gating guards.
Pure functions + source guards — no GPU/llama-server needed."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

passed = failed = 0


def ok(m):
    global passed
    passed += 1
    print(f"  PASS  {m}")


def fail(m):
    global failed
    failed += 1
    print(f"  FAIL  {m}")


def test_gpu_backend_cpu():
    import importlib
    os.environ["HIVEMIND_GPU_BACKEND"] = "cpu"
    import backend.llama_config as lc
    importlib.reload(lc)
    if lc.GPU_BACKEND == "cpu":
        ok("HIVEMIND_GPU_BACKEND=cpu accepted")
    else:
        fail(f"GPU_BACKEND={lc.GPU_BACKEND}")
    os.environ.pop("HIVEMIND_GPU_BACKEND", None)
    importlib.reload(lc)


def test_binary_discovery_posix():
    from unittest.mock import patch
    import tempfile
    import backend.llama_config as lc
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "llama-b9999-bin-ubuntu-vulkan-x64").mkdir()
        (root / "llama-b9999-bin-ubuntu-vulkan-x64" / "llama-server").write_text("x")
        (root / "llama-b8888-bin-ubuntu-x64").mkdir()
        (root / "llama-b8888-bin-ubuntu-x64" / "llama-server").write_text("x")
        old_root = lc._LLAMA_ROOT
        old_env = os.environ.get("HIVEMIND_GPU_BACKEND")
        try:
            lc._LLAMA_ROOT = root
            with patch("platform.system", return_value="Linux"):
                p = lc._find_llama_server()
            if p.name == "llama-server" and "b9999" in str(p):
                ok("POSIX discovery: newest build, no .exe suffix")
            else:
                fail(f"POSIX discovery returned {p}")
            # cpu backend: prefers the plain ubuntu build over vulkan/cuda/rocm
            os.environ["HIVEMIND_GPU_BACKEND"] = "cpu"
            import importlib
            importlib.reload(lc)
            lc._LLAMA_ROOT = root  # reload re-derives _LLAMA_ROOT — re-patch
            with patch("platform.system", return_value="Linux"):
                p2 = lc._find_llama_server()
            if p2.name == "llama-server" and "b8888" in str(p2):
                ok("cpu backend prefers the non-vulkan/cuda build")
            else:
                fail(f"cpu discovery returned {p2}")
        finally:
            lc._LLAMA_ROOT = old_root
            if old_env is None:
                os.environ.pop("HIVEMIND_GPU_BACKEND", None)
            else:
                os.environ["HIVEMIND_GPU_BACKEND"] = old_env
            import importlib
            importlib.reload(lc)


def test_meminfo_parser():
    from backend.llama_manager_utils import _parse_proc_meminfo
    sample = "MemTotal:       16384000 kB\nMemFree:        1024 kB\nMemAvailable:    8388608 kB\n"
    v = _parse_proc_meminfo(sample)
    (ok if abs(v - 8.0) < 0.01 else fail)(f"meminfo MemAvailable 8388608 kB -> {v:.2f} GB")
    (ok if _parse_proc_meminfo("no useful line") == -1.0 else fail)("meminfo missing key -> -1.0")


def test_proc_net_parser():
    from backend.llama_manager_utils import _inodes_for_port
    sample = (
        "  sl local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        "   0: 0100007F:1FA9 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 12345\n"
        "   1: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 99999\n"
    )
    inodes = _inodes_for_port(sample, 8105)  # 0x1FA9 = 8105
    (ok if inodes == {"12345"} else fail)(f"/proc/net/tcp port->inode {inodes}")
    (ok if _inodes_for_port(sample, 9999) == set() else fail)("non-listening/wrong port -> empty")


def test_source_guards():
    root = Path(__file__).parent.parent
    guards = [
        ("backend/llama_start_phases.py", 'GPU_BACKEND != "cpu" and type(self)._device_flag_supported'),
        ("backend/llama_start_phases.py", '_gpu_layers = 0'),
        ("backend/llama_start_phases.py", 'GPU_BACKEND != "cpu" and type(self)._backend_devices_ok'),
        ("backend/llama_start_phases.py", 'if _moe_count > 0 and GPU_BACKEND != "cpu":'),
        ("backend/manager_evict.py", '"cpu-backend"'),
        ("backend/llama_vram_table.py", "no VRAM to reclaim"),
        ("deploy/fetch_llamacpp.py", '"cpu"'),
        ("deploy/fetch_llamacpp.py", "tarfile.open"),
        ("hive_functions/language_config.py", "head -30"),
        ("backend/llama_manager_utils.py", "_kill_port_via_proc"),
        ("backend/llama_config.py", '"llama-server"'),
        ("server.py", '"vulkan", "cuda", "rocm", "cpu"'),
    ]
    bad = []
    for rel, needle in guards:
        try:
            txt = (root / rel).read_text(encoding="utf-8")
            if needle not in txt:
                bad.append(f"{rel}::{needle[:40]}")
        except Exception as e:
            bad.append(f"{rel} (read fail {e})")
    (ok if not bad else fail)(f"source guards {'' if not bad else str(bad)}")


def test_installer_is_executable():
    """README says `sudo deploy/install_linux.sh` - that only works when the
    file carries the executable bit in git (a fresh clone has no local chmod)."""
    import subprocess
    root = Path(__file__).parent.parent
    r = subprocess.run(["git", "ls-files", "-s", "deploy/install_linux.sh"],
                       cwd=str(root), capture_output=True, text=True)
    out = (r.stdout or "").strip()
    (ok if out.startswith("100755") else fail)(f"install_linux.sh mode {out[:6] or '?'} (want 100755)")
    mode = os.stat(root / "deploy" / "install_linux.sh").st_mode
    (ok if mode & 0o111 or os.name == "nt" else fail)("install_linux.sh executable on disk (or Windows)")


def test_fetch_scripts_are_directly_runnable():
    """`./deploy/fetch_models.py` on Linux (live 2026-12-05): the file was
    executable there but carried no shebang, so the shell ran the Python
    source as a shell script (the `import` lines hit ImageMagick's `import`).
    A python3 shebang plus the executable bit make the direct call work. The
    shebang is checked in the COMMITTED blob: a trailing CR makes the kernel
    look for an interpreter named "python3\\r"."""
    import subprocess
    root = Path(__file__).parent.parent
    for rel in ("deploy/fetch_models.py", "deploy/fetch_llamacpp.py",
                "deploy/hardware_autofit.py"):
        src = (root / rel).read_text(encoding="utf-8")
        (ok if src.startswith("#!/usr/bin/env python3\n") else fail)(
            f"{rel} starts with a python3 shebang")
        r = subprocess.run(["git", "ls-files", "-s", rel],
                           cwd=str(root), capture_output=True, text=True)
        out = (r.stdout or "").strip()
        (ok if out.startswith("100755") else fail)(
            f"{rel} git mode {out[:6] or '?'} (want 100755)")
        b = subprocess.run(["git", "show", f":{rel}"], cwd=str(root), capture_output=True)
        first = (b.stdout or b"").split(b"\n", 1)[0]
        (ok if b.returncode != 0 or first == b"#!/usr/bin/env python3" else fail)(
            f"{rel} committed shebang is LF-terminated ({first[:30]!r})")
    fm = (root / "deploy" / "fetch_models.py").read_text(encoding="utf-8")
    (ok if "deploy\\fetch_models.py" not in fm else fail)(
        "fetch_models usage carries no Windows backslash path")


def test_shell_mode_is_posix_on_unix():
    """A bash-less distro (Alpine: /bin/sh only) must not be labelled
    'powershell' - execution already falls back to /bin/sh, the label lied."""
    from unittest.mock import patch
    from tools.handlers.exec_tools import _run_bash_shell_mode, shell_os_hint
    with patch("sys.platform", "linux"):
        m = _run_bash_shell_mode()
    (ok if m == "bash" else fail)(f"shell mode on linux = {m!r} (want 'bash')")
    hint = shell_os_hint("bash", "linux")
    # the unix branch says "bash/sh on Unix ... not PowerShell" - it must not
    # carry the Windows CRITICAL block
    (ok if "RUNTIME SHELL: bash" in hint and "CRITICAL - Windows PowerShell" not in hint
     else fail)("linux hint names bash and carries no Windows block")
    src = (Path(__file__).parent.parent / "tools" / "handlers" / "exec_tools.py"
           ).read_text(encoding="utf-8")
    (ok if 'if sys.platform != "win32":\n        return "bash"' in src
     else fail)("POSIX short-circuit present in _run_bash_shell_mode")


def test_fetch_llamacpp_documents_linux():
    src = (Path(__file__).parent.parent / "deploy" / "fetch_llamacpp.py"
           ).read_text(encoding="utf-8")
    head = src[:900]
    (ok if "Linux" in head else fail)("fetch_llamacpp docstring mentions Linux")
    (ok if "ubuntu" in src and "tarfile.open" in src else fail)("ubuntu assets + tarfile handling present")


def test_linux_path_hardening():
    """Verify P0/P1 Linux path fixes: wintypes gate, LD_LIBRARY_PATH in probes,
    POSIX chmod, tilde expansion, GGUF case/backslash/Ollama guards, LSP/TTS/STT."""
    import ast
    import tempfile
    from unittest.mock import patch

    root = Path(__file__).parent.parent

    # 1. tools/sandbox.py must gate `from ctypes import wintypes` behind `if _IS_WIN:`
    sb_src = (root / "tools" / "sandbox.py").read_text(encoding="utf-8")
    sb_tree = ast.parse(sb_src)
    top_wintypes = [
        n for n in sb_tree.body
        if isinstance(n, ast.ImportFrom) and n.module == "ctypes"
        and any(a.name == "wintypes" for a in n.names)
    ]
    (ok if not top_wintypes else fail)("tools/sandbox.py gates ctypes.wintypes behind _IS_WIN")

    # 2. build_llama_subprocess_env builds LD_LIBRARY_PATH with bin, bin/lib, ../lib, cudart
    from backend.llama_start_phases import build_llama_subprocess_env
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        bin_dir = base / "build" / "bin"
        bin_dir.mkdir(parents=True)
        cudart_dir = bin_dir / "cudart-12.4"
        cudart_dir.mkdir()
        (cudart_dir / "libcudart.so.12").write_bytes(b"ELF")
        fake_bin = bin_dir / "llama-server"
        fake_bin.write_bytes(b"ELF")
        with patch("platform.system", return_value="Linux"):
            env = build_llama_subprocess_env(fake_bin, for_probe=True)
        ldp = (env or {}).get("LD_LIBRARY_PATH", "")
        has_all = (
            str(bin_dir) in ldp
            and (str(bin_dir / "lib") in ldp or f"{bin_dir}/lib" in ldp)
            and str(base / "build" / "lib") in ldp
            and str(cudart_dir) in ldp
        )
        (ok if has_all else fail)(f"build_llama_subprocess_env LD_LIBRARY_PATH={ldp[:120]}")

    # 3. Probe sites & custom_engine pass env=
    for rel, needle in (
        ("backend/manager_load.py", "build_llama_subprocess_env"),
        ("backend/llama_manager_utils.py", "_build_llama_spawn_env"),
        ("backend/custom_engine.py", "_build_llama_spawn_env"),
        ("infra/proc_kill.py", "pgid != os.getpgrp()"),
        ("routers/gateway.py", '"start_new_session"'),
    ):
        txt = (root / rel).read_text(encoding="utf-8")
        (ok if needle in txt else fail)(f"{rel} contains {needle!r}")

    # 4. _make_owner_writable preserves r/x on POSIX instead of 0o200
    from utils import workspace_resolve as wr
    chmod_calls = []
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        with patch.object(wr.os, "name", "posix"), \
             patch.object(wr.os, "chmod", side_effect=lambda p, m: chmod_calls.append(m)):
            wr._make_owner_writable(d)
    (ok if chmod_calls and (chmod_calls[0] & 0o700) == 0o700 else fail)(
        f"_make_owner_writable POSIX dir mode={oct(chmod_calls[0]) if chmod_calls else '?'}")

    # 5. backend/llama_models.py: empty USERPROFILE must not probe CWD; _normalize_model_path expands ~
    from backend import llama_models as lm
    with patch.dict(os.environ, {"USERPROFILE": "", "LOCALAPPDATA": "", "OLLAMA_MODELS": ""}, clear=False):
        _p_tilde = lm._normalize_model_path("~/models/demo.gguf")
        (ok if "~" not in str(_p_tilde) else fail)(f"_normalize_model_path expands ~: {_p_tilde}")
    with patch.object(lm.os, "name", "posix"):
        _p_bs = lm._normalize_model_path(r"models\sub\foo.gguf")
        (ok if "\\" not in _p_bs.as_posix() else fail)(f"POSIX backslash normalized: {_p_bs}")

    # 6. infra/lsp_registry.py exposes POSIX extra_bin_dirs
    from infra import lsp_registry as lr
    with patch("sys.platform", "linux"):
        _dirs = lr.extra_bin_dirs()
    (ok if isinstance(_dirs, list) and len(_dirs) >= 1 else fail)(
        f"lsp_registry.extra_bin_dirs() on linux -> {len(_dirs)} dir(s)")

    # 7. core/tts_engine.py adds CPU PyTorch index on Linux; core/stt_engine.py adds ../lib to LD_LIBRARY_PATH
    tts_src = (root / "core" / "tts_engine.py").read_text(encoding="utf-8")
    (ok if "https://download.pytorch.org/whl/cpu" in tts_src and "_find_uvx" in tts_src else fail)(
        "core/tts_engine.py uses CPU PyTorch index on Linux and probes user uvx")
    from core import stt_engine as stt
    with tempfile.TemporaryDirectory() as td:
        stt_exe = Path(td) / "stt" / "bin" / "whisper-cli"
        with patch("sys.platform", "linux"):
            s_env = stt._stt_subprocess_env(stt_exe)
        sld = s_env.get("LD_LIBRARY_PATH", "")
        (ok if str(stt_exe.parent) in sld and str(stt_exe.parent.parent / "lib") in sld else fail)(
            f"stt_engine LD_LIBRARY_PATH={sld}")

    # 8. deploy/fetch_models.py wires probe_linux_sysfs_vram
    fm_src = (root / "deploy" / "fetch_models.py").read_text(encoding="utf-8")
    (ok if "probe_linux_sysfs_vram" in fm_src else fail)(
        "deploy/fetch_models.py wires probe_linux_sysfs_vram for AMD/Intel Linux GPUs")

    # 9. utils/file.py allows ':' in filenames on POSIX
    from utils import file as uf
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td)
        target = ws / "2026-12-07T16:00:00.log"
        with patch("sys.platform", "linux"):
            err = uf._inline_check_workspace(target, ws, "read_file")
        (ok if err is None else fail)(f"utils/file.py allows ':' on POSIX (got {err})")

    # 10. static/js/code_panel.js _cpFindEntry strips leading ./ and /
    cp_src = (root / "static" / "js" / "code_panel.js").read_text(encoding="utf-8")
    (ok if "normNoLead" in cp_src else fail)("code_panel.js _cpFindEntry strips leading ./ and /")


if __name__ == "__main__":
    test_gpu_backend_cpu()
    test_binary_discovery_posix()
    test_meminfo_parser()
    test_proc_net_parser()
    test_source_guards()
    test_installer_is_executable()
    test_fetch_scripts_are_directly_runnable()
    test_shell_mode_is_posix_on_unix()
    test_fetch_llamacpp_documents_linux()
    test_linux_path_hardening()
    print(f"\n=== {passed} passed, {failed} failed ===")
    sys.exit(1 if failed else 0)
