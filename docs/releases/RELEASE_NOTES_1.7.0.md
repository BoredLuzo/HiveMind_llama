# Release 1.7.0

Full **Qwen4-35B-A3B & Engram/PLE** support on `llama.cpp` (`b12969+`, pinned
`b12997`), 5-step Quick-Start onboarding wizard, burst-safe live `decode_live`
telemetry, Zero-VRAM CPU app-window launch, Direct workspace modes, compression
headroom & summary polish, hardened LLM Jinja templates, P1/P2 audit
remediation, Performance Batch A, and 268/269 Pyright + silent-except hygiene
waves (`462/462` regression suites passing).

No settings are reset and no existing model has to be re-downloaded. Upgrade
with `update.bat` (and run `update_llama.bat` if you plan to run Qwen4 so
`llama-server` updates to `b12969+` / `b12997`).

## Qwen4-35B-A3B, Engram/PLE & MoE VRAM Guard

- **Full Qwen4-35B-A3B support & installer download (`deploy/fetch_models.py`, `setup_models.bat`, `model_configs/models/qwen4.json`, `model_configs/models/qwen4_35b-a3b.json`):**
  - Adds `qwen4:35b-a3b` (`unsloth/Qwen4-35B-A3B-GGUF`, `UD-IQ4_XS` 2-shard split GGUF + Vision `mmproj`) to the model downloader with automatic multi-shard GGUF support (`collect_split_shards`), official Thinking (`T=1.0, top_p=0.95, top_k=20, min_p=0.0, presence_penalty=0.0, reasoning_effort=high, preserve_thinking=true`) and Non-Thinking (`T=0.7, top_p=0.80, top_k=20, presence_penalty=1.5`) defaults, native GGUF Jinja template, and `xhigh` reasoning-effort wire-mapping (`Max` -> `xhigh`).
- **Shard-aware Engram/MoE VRAM accounting (`backend/gguf_meta.py`, `backend/llama_vram_table.py`, `backend/llama_start_phases.py`, `backend/manager_load.py`):**
  - Parses shard-aggregated `moe_experts_gb`, `engram_gb` (`per_layer_token_embd.weight`), `non_expert_gb`, and `has_engram` from GGUF tensor headers so lazy Engram/N-gram tables (e.g. ~10.7 GiB on Qwen4-35B-A3B) are excluded from GPU VRAM guards, MoE CPU-expert auto-step scaling, and all-GPU lift calculations.
  - Automatically applies `--load-mode mmap` and `--lazy-mode auto` for GGUFs with Engram/PLE tables so `llama.cpp` keeps `per_layer_token_embd.weight` lazy on CPU/mmap instead of exhausting RAM/VRAM.
- **Universal Qwen4 config inheritance & `b12969+` build guard (`model_configs/models_registry.py`, `model_configs/arch_compat.json`, `deploy/llama_build_pin.txt`):**
  - Any detected Qwen4 model (by family alias, publisher prefix, or GGUF `architecture == "qwen4exp"`) automatically inherits Qwen4's shipped profile defaults.
  - Enforces `binary_min_build["qwen4"] = 12969` (first `llama.cpp` build with Qwen4 pre-tokenizer/parser) and updates the pinned fallback release to `b12997`.

## Quick-Start Onboarding & Zero-VRAM UI

- **5-Step Quick-Start modal (`index.html`, `static/js/quickstart.js`, `static/style.css`, `install.bat`):**
  - Walks first-time users through Overview, Models & VRAM, Workspace & Mode, Desktop & Voice (Zero-VRAM CPU app window vs. regular browser, STT/TTS, Keep Awake, Auto-Save), and Tools & Tips, reopenable anytime via the compact `?` header button.
- **Zero-VRAM CPU app-window launch (`routers/core.py`, `server.py`, `tools/browser.py`, `settings_defaults.py`, `static/style.css`):**
  - Adds the `ui_cpu_window` Configs toggle to open HiveMind in a software-rendered Edge/Chrome `--app` window (saving ~300–500 MB VRAM), launches Playwright with `--disable-gpu`, and removes CSS `backdrop-filter` rules.

## Live Decode Telemetry, Direct Workspace & Compression

- **Burst-safe `decode_live` rate with activity label (`core/llm_transport.py`, `core/agentic_tool_loop.py`, `static/js/stream_handlers.js`, `static/js/stream_transport.js`):**
  - Adds `LiveDecodeTracker` (2.5 s sliding BPE-chunk window at ~2.5 Hz across `thinking`, `writing`, and all tool calls) with clean snap to exact server `decode_tps` on `usage_meta`.
- **Direct workspace selector & Auto-mode tool separation (`core/direct_runner.py`, `tools/runner.py`, `index.html`, `static/js/settings_io.js`):**
  - Adds the 3-way `Direct Workspace` selector (`Temp` | `UI Workspace` | `No Lock`) with Home cwd, PC path anchors, tilde expansion, and unlocked hints in No-Lock mode, plus clear visual separation between Direct and Coder tool tiers in Auto mode.
- **Mode-aware compression headroom & smart summary polish (`tools/limits.py`, `core/budgets.py`, `context/compression.py`):**
  - Retains wider `1.5x/2.0x` headroom for in-context LLM handoff/summary modes while using tighter `1.1x/1.4x` headroom for non-handoff local/mask compression, removes the dead `duo_compress_auto_floor` setting, scales the kept verbatim tail to ~5% of `ctx`, and includes assistant `tool_calls` + kept-tail previews in compression summaries.
- **Cached tool-free final summaries & exact `file_ops` line counts (`core/duo_runner.py`, `tools/handlers/misc.py`, `tools/handlers/file_ops.py`, `tools/handlers/code_intel.py`):**
  - Runs a cached tool-free final summary turn after `task_complete` and reports exact line counts across `file_ops` and `code_intel`.

## Hardening, Jinja Templates, Performance & Quality Gates

- **Filtered `inkling-2-mini` sampling defaults (`model_configs/models/inkling-2-mini.json`):**
  - Replaced unfiltered `T=1.0, top_p=1.0, min_p=0.0, top_k=0` defaults with `temperature: 0.7–0.75`, `top_p: 0.95`, `min_p: 0.05`, `top_k: 40`.
- **Hardened LLM Jinja templates (`model_configs/*.jinja`, `tests/test_jinja_templates.py`):**
  - Normalized all 4 model Jinja templates to LF and hardened edge cases with 31 regression checks.
- **Pause/stop, concurrency & P1/P2 audit fixes (`core/duo_runner.py`, `tools/runner.py`, `settings.py`, `infra/mcp_server.py`, `tools/browser.py`, `core/llm_transport.py`):**
  - Added inner-round pause/stop checks and outer-chunk pause deadline/abort handling, per-run `_read_signatures` `ContextVar` isolation, locked settings cache reads/writes, until-finished completion governor, background-poll loop exclusion, local dev-server browser smoke access, and P1/P2 security/concurrency fixes.
- **Performance Batch A & code-health waves (`backend/`, `core/`, `deploy/pyright_baseline.py`, `tests/lint_baseline.json`):**
  - Eliminated false AMD Vulkan commit waits, offloaded `prefill_ema.json` flushes, Windows file shims, and server spawn/log I/O off the event loop, expanded Pyright coverage to 268/269 runtime modules, paid down 97 silent `except_pass` handlers, and verified `462/462` regression suites passing.
