# Release 1.8.2

Quick Start is now a cleaner 3-step setup with live GPU VRAM detection and automatic preset saving, alongside a broad security, reliability, and quality pass across Git, Direct/Agentic runs, Telegram, and installers.

## Quick Start & Presets

- **3-step onboarding:** streamlined into *1. Mode & Models*, *2. Workspace & Git*, and *3. Tools, Voice & Desktop*, with Direct Chat workspace access right next to the project folder and optional Git setup collapsed by default.
- **Live GPU VRAM detection:** Quick Start shows your detected GPU VRAM, highlights active preset chips, offers a one-click `Recommended` budget chip (~0.5 GB below GPU VRAM), and warns if your budget exceeds detected VRAM.
- **Automatic preset saving:** clicking **Save & Start** automatically saves your setup as `Default` (or `Default1`, `Default2`, ... if previous defaults exist), refreshes the UI and Presets tab, and shows the saved preset name.

## Security & Git

- **Hardened bash git-push guard:** catches env prefixes, wrappers (`env`, `sudo`, `command`, `xargs`, `timeout`, `nice`), global git flags, quoted force flags / `+refspec`, subshells, `start_background`, and Telegram `/gate off`.
- **Fail-closed token scoping & redaction:** SSH/scp remote hosts are parsed accurately, URL credentials are redacted in `git_status`, and secret paths are filtered from git show/diff.
- **Safer undo & checkpoints:** `undo_last(path)` preserves pre-existing untracked files, and checkpoint lookup checks branch ancestry.

## Chat, Direct & Agentic Quality

- **Shared-chat safety:** stale browser tabs or chat renames no longer overwrite concurrent phone turns.
- **Better budgets & sampling:** raised default output budgets (with one-time migration), fixed sticky `0.0` / `0.4` Direct temperature and dynamic agent-card sliders, and clamped Direct budgets to free context.
- **Cleaner tool & context handling:** tightened memory-request shortcuts so coding prompts are not hijacked, preserved repaired tool calls in history, matched multi-read context by `tool_call_id`, preserved anchor assistant replies in history windows, and improved Direct Turn-1 to Turn-2 KV-cache reuse.

## Telegram, Backend & Installers

- Fixed Telegram slash-guard ordering for active mirrors/approvals, full question text on mirrored ask cards, and active chat routing for `/git` and `/workspace`.
- Added stale fetch lock detection for Woof/Whisper, `slot.audio_active` flag sync, accurate preflight VRAM checks without phantom +512 MiB buffer, hardened `install.sh --dir` guard, and `SVC_GROUP` resolution in `deploy/install_linux.sh`.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Settings, presets, and downloaded models stay as they are.
