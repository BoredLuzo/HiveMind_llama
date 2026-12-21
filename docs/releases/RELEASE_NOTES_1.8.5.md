# Release 1.8.5

HiveMind 1.8.5 completes the new per-project **Skills & Learning** workflow (opt-in, off by default), tightens tool gating and context budgeting for smaller models, closes every remaining `git push` guard bypass, hardens the Telegram gateway instance lock, and improves Windows/Linux installers, the updater, and UI responsiveness.

## Skills & Per-Project Learning

- **Skills library & Claude-format support:** read both flat `.md` skills and folder skills (`<name>/SKILL.md`), import from other tools into a project or globally (`~/.hivemind/skills`), or generate a new skill with **Write skill**. Every imported, written, or distilled skill starts disabled until you review and enable it.
- **Unified Skills controls:** **Learn from Code runs**, **Write skills from repeated notes**, **Model picks skills**, **Skills model**, and the new **Skills thinking** selector (`off` default, `low`, `medium`, `high`) stay in sync across the Agents, SOUL, and Models tabs and Quick Start step 3. The header now shows a clickable `skills:` status chip.
- **Same/warm model by default & visible in-run learning:** leaving **Skills model** at its default reuses the warm model from the run (no extra load). When learning is enabled, insight extraction and skill distillation run before `done` and before the coder slot is evicted, showing persistent `[Learning]` dividers in the chat instead of disappearing afterward. Timeouts scale with **Skills thinking** (30/75/120/240s warm, +60s for an explicit model load, with matching HTTP `read_timeout`), timeouts/errors report honestly instead of "No new project insights", skill distillation stops on the first timeout or transport error, and pressing **Stop** cancels the running learning step immediately.
- **Reliable JSON & per-project isolation:** insight extraction, skill distillation, and **Write skill** use `ctx=8192` and a low-temperature JSON sampler (avoiding empty replies on thinking models). Learned notes carry their project folder, are grouped by project in **SOUL > Insights**, include diffs across all run chunks, merge and persist reliably without losing `distilled_skill`, and never overwrite existing skills.
- **Skills per automation & security hardening:** automations support `Auto`, `Off`, or chosen skills across Code, Direct, and Pipeline runs. Symlink/junction checks protect `.hivemind`, `.hivemind/skills`, imports, toggles, writes, and the read-only global skills allowance; YAML frontmatter is serialized safely; `project_key` preserves POSIX case, UNC paths, and drive roots.

## Tool Toggles, Context & Push Guard

- **Switched-on tools stay in small contexts:** web search, git tools, subagent, image viewing, and file delivery are prioritised right after the five core tools when fitting schemas into small windows.
- **Prompt and schema alignment:** Direct and Agentic prompts match the exact tools sent; `git_push` is omitted when **Model may push** is set to **Never** (including when `settings` is loaded from disk); read-only Direct toolsets omit `get_background_output`.
- **Tool schema token accounting:** Direct and Agentic runs account for tool description tokens when computing output room and shrinking old tool results.
- **Push guard hardening:** detects `git push` and force flags across subshells, `$(...)` substitutions, `-4f`/`-6f`, `git.cmd`, `bash -c --`, `cmd /c"..."`, `powershell -exec bypass -c`, `env -C`/`-S`, `iex`, here-strings, and leading redirections, while no longer treating `git push -o +value` as a force push.

## Installers, Updater & Hardware

- **Optional component selection:** `check_optionals` respects **None** and **Select** for the browser tool (Chromium is no longer downloaded unconditionally), offers Underdog Woof on Windows, and detects empty decider folders as missing.
- **Model setup & recommendations:** failed downloads report errors instead of success, `update_llama` persists the chosen backend, Qwen4 n-gram/PLE tables are handled cleanly, hardware recommendations keep tested defaults, and pure CPU is selectable on Windows.
- **Updater & scripts:** versioned backup folders, safer sibling-install detection, `start_mcp.bat` preserves `&` and `|` in arguments, and `deploy/settings_descriptions.py` serves one clean description source to both `/config` and `docs/settings.md`.

## UI, Settings & Gateway Fixes

- **Telegram `/mode` with buttons:** a bare `/mode` shows one button per mode and marks the one in use. **Same as in the browser** (`/mode browser`) replaces the unclear `/mode off`, which still works; the card and `/status` name the browser's current mode. Complete commands in answers, such as `/mode chat`, are copied with one tap.
- **Gateway lock safety:** an OS-level lock guard serialises concurrent gateway starts and stops so stale-lock recovery can never launch two bots on one token, and `stop` waits until the process exits.
- **Settings resilience:** `settings.json` reads UTF-8 with BOM cleanly, avoids caching defaults on transient file locks, drops removed dead keys on load, preserves saved `0` values, keeps Pipeline mode in Quick Start, and reports failed or stale-tab saves clearly.
- **Layout, chat cards & Feature Search:** fixed medium/narrow window layouts (`961–1180 px` and `< 960 px`), tightened chat card workspace/timestamp display, updated token stats (`–` without judged runs, `Cr` for Critic), ensured `New Chat` refreshes Skills panels, kept missing automation skill picks visible, and expanded Ctrl+K Feature Search coverage.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Your `settings.json`, presets, custom model profiles, and downloaded models stay intact. The new learning and skill-writing features remain **off by default** until you enable them in the Skills panel or Quick Start.
