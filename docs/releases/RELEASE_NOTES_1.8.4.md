# Release 1.8.4

This follow-up makes Linux installation and updates friendlier: the installer now asks where to install, normal local updates stay sudo-free, and a root-owned local install can recover via one sudo retry. Qwen4 n-gram/PLE tables can keep their original ISTA-DASLab names and subfolders, and HiveMind pairs them with the main model by GGUF header and passes them to llama.cpp via `--ple`. A Linux path audit also tightened custom-target copying and tilde expansion.

## Linux Installer & Updates

- **Choose the install directory:** interactive local installs and `--systemd` now ask for the target folder; Enter keeps the current folder locally or `/opt/hivemind` for systemd. `--install-dir`/`--dir` and `HIVEMIND_INSTALL_DIR` skip the prompt, while `--optionals`, `--lsp`, `--step` and `--move-to` never ask. Paths with `~`, relative paths and spaces are resolved before sudo.
- **Copy only when confirmed:** local full installs copy to a custom target only after the confirmation; answering `N` installs and copies nothing. Unwritable targets fail with a clear message and a `--systemd` hint instead of a silent root fallback.
- **Root-owned local updates:** normal local installs and updates stay as your user without sudo. If a local folder or its core update files are not writable (for example the folder is root-owned, or an earlier `sudo update.sh` left root-owned files inside a user-owned folder), `update.sh` retries once with sudo and preserves the caller's cwd and all arguments such as `--zip`; systemd keeps its existing service-user update path. The final install summary now names the chosen directory.
- **Linux path audit fixes:** a failed `rsync`/`tar` copy to a custom target now aborts before any install step runs, and `deploy/install_linux.sh` expands `~/...` paths correctly for `--install-dir`, `--log-dir` and `--models-dir`.
- **systemd preflight for custom paths:** `--systemd` warns immediately when systemd is not running. If the service user cannot traverse the chosen install directory (for example a private home folder), the installer stops before packages or files are installed and names the fix (`setfacl`/`chmod`) or a safer directory under `/opt` or `/srv`.

## Qwen4 Ngram/PLE Tables

- **Header-based autodetection:** n-gram tables that keep their original names and live in subfolders (for example `ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf`) are recognised by their GGUF `split.*` metadata and PLE-only tensors, then paired with the canonical `...-00001-of-NNNNN.gguf` main. No renaming, copying or hardlinks are needed.
- **Correct model and memory accounting:** auxiliary tables no longer appear as separate models, satisfy the main model's missing-shard check, and count toward `engram_gb` and total file size. When both Q8_0 and BF16 tables are present, BF16 wins; canonical second shards from another quant are not borrowed.
- **Clean llama.cpp start:** HiveMind passes each detected table via `--ple` when the installed llama.cpp supports it (for example b13413/b13418), with a clear warning and update/rename hint if not. The classic `...-00002-of-00002.gguf` layout keeps the previous no-`--ple` path; a genuinely missing table still reports the missing canonical shard.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Settings, presets, custom model profiles and downloaded models stay as they are. Linux users can now pick their install directory during installation and keep normal local updates sudo-free. For Qwen4 via llama.cpp with an external n-gram table, use a llama.cpp build that supports `--ple` (HiveMind's Qwen4 minimum build is b12969+).
