# Release 1.9.0

HiveMind 1.9.0 brings live two-way voice (**Duplex**), per-message chat rewind with optional file restore, plan review before the coder edits anything (**Stop after the plan**), a redesigned composer and Configs layout, and faster first-run setup.

## Highlights

- **Duplex: talk with your own voice engine.** Connect any local engine that serves `/v1/realtime` (OpenAI Realtime API) under *Configs -> Voice -> Duplex* (`duplex_enabled`, off by default). Talk freely in Chat mode, interrupt the model mid-sentence, run Direct tools by voice, and keep code, links, and tables readable in the chat instead of spoken aloud.
- **Stop after the plan (`duo_plan_approval`, off by default).** Inspect the plan in the browser or on your phone before the coder touches any file. Approve it to proceed, or tell the planner what to adjust and re-plan.
- **Go back in a chat.** Every user message has a rewind button that trims later turns, puts the message back into the input, and optionally restores files changed by later tool runs (while leaving files untouched if they were modified externally in the meantime).
- **Compact composer bar & collapsible Configs.** Switch Mode (`Chat`, `Agentic Coding`, `Code · Critic Duo`, `Pipeline`), Workspace folder (known projects, `Isolated Temp`, pin toggle, and Chat workspace access), and Thinking Effort directly below the chat input. Configs cards fold cleanly by category, `Soul & Stats` groups evolution and token stats together, and `Ctrl+K` searches every UI control and engine setting key.
- **Faster Quick Start & cleaner GGUF discovery.** Point Quick Start at an existing `.gguf` folder and scan it live without restarting, or click *Auto-pick for my GPU* to select fitting Chat and Code models for your VRAM budget. Single-file custom engines in `model_configs/user/` can declare `"gguf"` and `"server_args"` directly, LoRA adapter sidecars (`general.type == "adapter"`) stay out of the base model list, and `"shipped"` badges appear only for installer-catalog models.
- **Chunked runs stay clear on screen and after reloads.** Each subtask block shows inline progress, an expandable subtask plan, and per-subtask token/speed stats, all preserved when saving and reloading a chat.

## Safety & Reliability

- **Browser internet switch (`browser_internet_enabled`, off by default).** The built-in browser tool stays on localhost and workspace files unless internet pages are explicitly enabled, and every redirect hop, frame, worker, and WebSocket target is checked against private-network guards.
- **Offline-safe web search & longer build/download timeouts.** When local SearXNG is unreachable, `web_search` and `web_fetch` make no external fallback requests. Build, clone, fetch, and download commands in `run_bash` automatically use `duo_run_bash_build_timeout_s` (600 s default) or an explicit `timeout` in seconds.
- **No prompt-path workspace hijacking.** File paths mentioned inside a prompt never switch your active workspace behind your back, and selecting `Isolated Temp` always runs in the temporary folder rather than falling back to the last project.
- **Hardened multi-part runs, Critic rounds, stop-during-load, and resume.** Resumed chunked runs continue from the first unfinished part even if files changed, Critic loops respect *Iterations* with or without chunking, failed test runs never report `"completed"`, Stop cancels in-flight model loads immediately, truncated `write_file` calls never overwrite files with partial output, auto-commit includes every file written in the run, auto-push only pushes completed runs, Retry / Retry in new chat preserve attached images, and failed voice dictations keep their recording for one-click retry.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux), or `git pull` on a git clone. Existing `settings.json`, presets, chats, custom model profiles, and downloaded models remain intact, and all new switches default to off (note: the built-in browser tool now restricts external internet pages unless `browser_internet_enabled` is turned on).
