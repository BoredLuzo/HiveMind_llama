# Release 1.6.9

Onboarding, live decode telemetry, Zero-VRAM UI launch, template hardening, and
deep reliability/hygiene release: adds a guided 5-step Quick-Start onboarding
wizard (including Desktop & Voice preferences), burst-safe live `decode_live`
throughput reporting with live activity labels (`write_file`, `thinking`,
`writing`), a Zero-VRAM CPU app-window launch option (plus `--disable-gpu`
Playwright and no CSS `backdrop-filter`), cached tool-free final summaries after
`task_complete`, Direct workspace mode selection & Auto-mode tool separation,
exact `file_ops` line counts, inner-round & outer-chunk pause/stop hardening,
LF-normalized and edge-case-hardened LLM Jinja templates, P1/P2 audit
remediation, Performance Batch A, and 268/269 Pyright + silent-except hygiene
waves.

No settings are reset and no existing model has to be re-downloaded. Upgrade
with `update.bat` (or extract the release zip next to your old install —
`settings.json`, `models.json`, `sessions\`, `logs\`, `voice_models\`, `stt\`,
and `.venv` are kept).

## Quick-Start Onboarding & Zero-VRAM UI

- **5-Step Quick-Start modal (`index.html`, `static/js/quickstart.js`, `static/style.css`, `install.bat`):**
  - Walks first-time users through Overview, Models & VRAM, Workspace & Mode, Desktop & Voice (Zero-VRAM CPU app window vs. regular browser, STT/TTS, Keep Awake, Auto-Save), and Tools & Tips, and can be reopened anytime via the compact `?` header button.
  - Removed the redundant interactive VRAM prompt from `install.bat` now that VRAM setup lives in Quick Start.
- **Zero-VRAM CPU app-window launch (`routers/core.py`, `server.py`, `tools/browser.py`, `settings_defaults.py`, `static/style.css`):**
  - Adds the `ui_cpu_window` Configs toggle to open HiveMind in a software-rendered Edge/Chrome `--app` window (saving ~300–500 MB VRAM), launches Playwright with `--disable-gpu`, and removes CSS `backdrop-filter` rules.

## Live Decode Telemetry, Direct Workspace & Duo UX

- **Burst-safe `decode_live` rate with activity label (`core/llm_transport.py`, `core/agentic_tool_loop.py`, `static/js/stream_handlers.js`, `static/js/stream_transport.js`):**
  - Adds `LiveDecodeTracker` (2.5 s sliding BPE-chunk window at ~2.5 Hz across `thinking`, `writing`, and all tool calls including non-gated tools) so speculative-decoding bursts (DSpark / MTP / DFlash) and short code/JSON tokens report accurately live (`decode: 38.2 t/s · write_file`) and snap cleanly to exact server `decode_tps` on `usage_meta`.
- **Direct workspace selector & Auto-mode tool separation (`core/direct_runner.py`, `tools/runner.py`, `index.html`, `static/js/settings_io.js`):**
  - Adds the 3-way `Direct Workspace` selector (`Temp` | `UI Workspace` | `No Lock`) with Home cwd, PC path anchors, tilde expansion, and unlocked hints in No-Lock mode, plus clear visual separation between Direct and Coder tool tiers in Auto mode.
- **Cached tool-free final summaries & exact `file_ops` line counts (`core/duo_runner.py`, `tools/handlers/misc.py`, `tools/handlers/file_ops.py`, `tools/handlers/code_intel.py`):**
  - Runs a cached tool-free final summary turn after `task_complete` (accepting flexible `task_complete` arguments) and reports exact line counts across `file_ops` and `code_intel`.

## Hardening, Jinja Templates, Performance & Quality Gates

- **Filtered `inkling-2-mini` sampling defaults (`model_configs/models/inkling-2-mini.json`):**
  - Replaced unfiltered `T=1.0, top_p=1.0, min_p=0.0, top_k=0` defaults with `temperature: 0.7–0.75`, `top_p: 0.95`, `min_p: 0.05`, `top_k: 40` for higher thinking focus and speculative-decoding acceptance.
- **Mode-aware compression headroom (`tools/limits.py`, `core/budgets.py`):**
  - Retains wider `1.5×/2.0×` headroom for in-context LLM handoff/summary modes while using tighter `1.1×/1.4×` headroom for non-handoff local/mask compression (`mask_only`, `duo_compress_local_only`), unlocking more usable context and fewer premature KV-cache resets.
- **Qwen4-35B-A3B support, installer download & compression summary polish (`deploy/fetch_models.py`, `model_configs/models/qwen4_35b-a3b.json`, `backend/gguf_meta.py`, `core/model_sampling.py`, `context/compression.py`):**
  - Adds `qwen4:35b-a3b` (`unsloth/Qwen4-35B-A3B-GGUF`, `UD-IQ4_XS` 2-shard split GGUF + Vision `mmproj`) to the installer/model downloader with automatic multi-shard GGUF support, ships official Qwen4-35B-A3B Thinking/Non-Thinking defaults + `xhigh` reasoning-effort wire-mapping for Qwen4's native GGUF Jinja template, removes the dead `duo_compress_auto_floor` setting, scales the kept verbatim compression tail to ~5 % of `ctx`, and includes assistant `tool_calls` + kept-tail previews in compression summaries.
- **Hardened LLM Jinja templates (`model_configs/*.jinja`, `tests/test_jinja_templates.py`):**
  - Normalized all 4 model Jinja templates to LF and hardened edge cases (null/empty arguments, non-dict tool calls, empty messages, thinking/reasoning blocks) with 31 regression checks.
- **Pause/stop, concurrency & P1/P2 audit fixes (`core/duo_runner.py`, `tools/runner.py`, `settings.py`, `infra/mcp_server.py`, `tools/browser.py`, `core/llm_transport.py`):**
  - Added inner-round pause/stop checks and outer-chunk pause deadline/abort handling, per-run `_read_signatures` `ContextVar` isolation, locked settings cache reads/writes, until-finished completion governor, background-poll loop exclusion, local dev-server browser smoke access, and P1/P2 security/concurrency fixes.
- **Performance Batch A & code-health waves (`backend/`, `core/`, `deploy/pyright_baseline.py`, `tests/lint_baseline.json`):**
  - Eliminated false AMD Vulkan commit waits, offloaded `prefill_ema.json` flushes, Windows file shims, and server spawn/log I/O off the event loop, expanded Pyright coverage to 268/269 runtime modules, paid down 97 silent `except_pass` handlers, and verified 460/460 regression suites passing.
