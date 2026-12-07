# Release 1.7.3

Linux parity and runtime hardening release fixing model-setup CLI flags,
`llama-server` shared-library probing, updater cache protection, AMD/Intel
Linux VRAM detection, headless Telegram gateway setup, and POSIX process
lifecycle handling.

No settings are reset and no existing model has to be re-downloaded. Upgrade
with `update.bat` (Windows) or `./update.sh` (Linux).

## Linux Model Setup & Installer Parity

- **`setup_models.sh` CLI flags & full `setup_models.bat` parity (`setup_models.sh`, `tests/test_linux_parity.py`):**
  - Replaced the invalid `--dir "$MODELS_DIR"` flag with `--models-dir "$MODELS_DIR"` for `deploy/fetch_models.py` and positional `"$MODELS_DIR"` for `deploy/add_model.py`.
  - Added `$1` CLI directory override, `mkdir -p` creation guard, `--print-essential` / `--print-catalog` catalog views, `--only-missing` for `[E]`/`[D]`, and the `[M]`ore / `[P]`roceed post-action loop.
- **Linux AMD/Intel VRAM probing (`deploy/fetch_models.py`):**
  - Wired `probe_linux_sysfs_vram()` into `probe_hardware()` when `nvidia-smi` is absent or returns `0.0`, so Linux AMD/Intel GPUs get accurate VRAM tier detection instead of falling back to `low_vram` / hardcoded 8 GB.
- **Desktop launcher, LSP packs, systemd installer, `start_hivemind.sh` & stop script (`install.sh`, `start_hivemind.sh`, `deploy/install_lsp_packs.sh`, `deploy/install_linux.sh`, `deploy/check_optionals.sh`, `stop_llama.sh`):**
  - Removed Windows-only `keyring` and `tzdata` (marked `sys_platform == 'win32'` in `pyproject.toml`) from `start_hivemind.sh`'s startup dependency check so fresh Linux installs no longer trigger an unnecessary online install on first launch.
  - Fixed `install.sh` `.desktop` icon lookup to point to the existing `static/favicon.ico` (with `static/favicon-32x32.png` fallback), made `Exec=` quote-safe for paths containing spaces or apostrophes, and guarded empty `PASSTHROUGH_ARGS` expansion for older Bash under `set -u`.
  - Added an `npm_install_global` helper in `deploy/install_lsp_packs.sh` that checks global npm prefix writability and falls back to `sudo` or `--prefix "$HOME/.npm-global"` instead of failing with `EACCES`.
  - Updated `deploy/install_linux.sh` to install `uv` into `/usr/local/bin` when `root` only has a private `/root/.local/bin/uv`, run `playwright install-deps chromium` (across both `uv` and `requirements.txt` paths), auto-detect ROCm (`/dev/kfd`/`rocminfo`) and CPU-only servers, map `--both` to Underdog Woof (`--woof`), and persist `tts_backend` in `settings.json`.
  - Added the pure-Python `/proc/net/tcp` + `/proc/net/tcp6` fallback and an active `hivemind.service` systemd hint to `stop_llama.sh`, and guarded `find ... | head -n 1` under `pipefail` in `deploy/check_optionals.sh`.
- **Nested Ubuntu `llama.cpp` tarballs (`deploy/fetch_llamacpp.py`, `backend/llama_manager_utils.py`, `backend/llama_start_phases.py`):**
  - Switched `deploy/fetch_llamacpp.py` binary lookup to recursive `rglob`, extended `_verify_backend_dlls` and `_build_llama_spawn_env` to also check sibling `../lib/` and versioned `.so.*` libraries (for `bin/llama-server` + `lib/libggml-*.so` tarballs), skipped the 90 s Windows Defender retry wait on Linux, and made manual download hints OS-aware.

## Linux Runtime, Updater & Gateway Stability

- **`llama-server` shared-library probing on Linux (`backend/manager_load.py`, `backend/llama_manager_utils.py`):**
  - Added `_build_llama_spawn_env(llama_bin)` in `backend/llama_manager_utils.py` and passed `env=_build_llama_spawn_env(llama_bin)` (`LD_LIBRARY_PATH={bin_dir}:{bin_dir}/lib`) into `_probe_all()` (`--version`, `-v`, `--help`), `_probe_binary_build()`, and `_probe_backend_devices()`, preventing silent capability-probe failures on Ubuntu `llama.cpp` tarballs without `RPATH`.
- **Updater & Git `.cache/` protection (`deploy/updater.py`, `.gitignore`):**
  - Added `".cache"` to `APPLY_XD`, `BACKUP_XD`, and `run_prune_posix` `prot_dirs` so `./update.sh` never copies multi-hundred-MB runtime caches into `update_backup_*` or prunes them, and added `/.cache/` to `.gitignore`.
- **Telegram gateway headless Linux hardening (`hivemind_gateway/main.py`, `routers/gateway.py`):**
  - Caught `keyring.errors.NoKeyringError` / `KeyringError` in `perform_token_setup()` so `setup-token` on headless Linux exits cleanly with `HIVEMIND_TG_TOKEN` guidance instead of an uncaught traceback.
  - Passed `start_new_session=True` on POSIX when spawning the supervised gateway from `routers/gateway.py`.
- **POSIX process-group handling, LSP/TTS discovery & OS-aware hints (`backend/llama_start_phases.py`, `backend/llama_slots.py`, `backend/manager_health.py`, `backend/llama_preflight.py`, `backend/custom_engine.py`, `backend/llama_manager_utils.py`, `backend/llama_models.py`, `routers/vram.py`, `infra/lsp_registry.py`, `deploy/lsp_selftest.py`, `core/tts_engine.py`, `deploy/fetch_decider.py`, `tools/browser.py`, `tools/env_check.py`, `deploy/recommend_models.py`, `tools/scan_models.py`):**
  - Spawn `llama-server` and custom inference binaries (`backend/custom_engine.py`) with `start_new_session=True` and `LD_LIBRARY_PATH` on POSIX, and signal isolated process groups via guarded `os.killpg` (never signaling our own process group) in `ModelSlot.kill()`, `force_kill_all()`, and `kill_process_tree()`.
  - Tightened POSIX process matching to exact `pgrep -x` / `pkill -9 -x` across `backend/manager_health.py`, `backend/llama_preflight.py`, and `routers/vram.py` (preventing false positives from terminals/editors with `llama-server` in arguments) and replaced `subprocess.run(["kill", "-9", ...])` with direct `os.kill`.
  - Added `posix_extra_bin_dirs()` in `infra/lsp_registry.py` (and matching POSIX paths in `deploy/lsp_selftest.py`) plus `~/.local/bin/uvx` / `/usr/local/bin/uvx` fallback in `core/tts_engine.py` so LSP servers and Pocket TTS are found even when `.venv/bin` or `~/.local/bin` is not on `PATH`.
  - Guarded `.lower()` in `_gguf_path_to_model_name()` and `USERPROFILE`/`LOCALAPPDATA` in `_find_ollama_root()` behind `os.name == "nt"`.
  - Updated `deploy/fetch_decider.py` to probe `Path.home()` / POSIX user bins and made error/CLI hints OS-aware across `tools/browser.py`, `tools/env_check.py`, `deploy/recommend_models.py`, and `tools/scan_models.py`.

## CI & Regression Tests

- **Linux CI coverage (`.github/workflows/linux-core.yml`, `tests/test_linux_parity.py`):**
  - Added `tests/test_linux_parity.py` and `tests/test_linux_paths.py` to the `linux-core` GitHub Actions workflow and expanded `tests/test_linux_parity.py` with regression checks covering all `v1.7.3` fixes.
