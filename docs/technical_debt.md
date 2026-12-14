# HiveMind Technical Debt, Architecture Health & Roadmap

Single tracked living ledger for open technical debt, quality/performance levers,
verification gaps, documentation drift, and post-`v1.8.0` roadmap items.

This document supersedes the older external backlog snapshots (`v1.2.0` structure
backlog, `v1.5.6` maintenance TODO) and is excluded from user release ZIPs via
`.gitattributes` (`export-ignore`). For current-state system design, see
[architecture.md](architecture.md).

**Snapshot:** `v1.8.0` (`dbfd9f0`, 2026-12-14)
**Priority legend:** `P0` = release blocker (none open) · `P1` = high-value next up · `P2` = planned / measurable gain · `P3` = structural / strategic · `ACCEPTED` = conscious trade-off or won't-do

---

## Snapshot & Health Summary

`v1.8.0` (`dbfd9f0`) is release-clean: **0 open P0 bugs**, **467/467** offline
regression suites passing (including 36/36 Playwright UI smoke checks), Pyright
covering **267/267** runtime non-`__init__` modules (**290** `TARGETS`, 1 accepted
baseline error), Ruff clean (16 correctness rules), `uv.lock` synchronized, and
all shipped `.jinja` templates audited clean.

### Codebase Footprint

| Area | Files | Lines (LOC) | Notes |
|---|---:|---:|---|
| Runtime Python (non-test) | 370 | 139,506 | 267 runtime non-`__init__` modules; 65 functions ≥ 200 LOC |
| Test Python (`tests/`) | 484 | 107,162 | 467 registered suites in `tests/run_regressions.py` |
| Frontend JS (`static/**/*.js`) | 22 | 20,731 | `static/app.js` reduced to 153 LOC entry shim |
| Frontend HTML (`index.html`) | 1 | 3,485 | Inline layout + settings cards |
| Frontend CSS (`static/style.css`) | 1 | 2,331 | Single stylesheet |

### Quality-Gate Baselines

| Gate | Config / Baseline | Current State |
|---|---|---|
| Silent / broad `except` | `tests/lint_baseline.json` | 502 runtime `broad_except`, 20 runtime `except_pass` (frozen; no new handlers) |
| Type checking (Pyright) | `deploy/pyright_baseline.json` | 1 accepted error (`core/duo_runner.py\|reportGeneralTypeIssues`) |
| Linting (Ruff) | `ruff.toml` | 16 correctness rules active; style/debt rules deferred |

---

## 1. Functional & Quality Gaps

- [x] **Q1 · P1 — Pre-Explore worker protocol & sampling** *(Fixed 2026-12-14: `partition.py` & `llm.py` emit paired `role="tool"` messages with `tool_call_id`/`name`, unbreaking `_build_touched_context`; `_compress_msgs` and `duo_dtool_setup` enforce pair integrity; nudges use one consistent tool-call phrasing; `presence_penalty` resolves via `resolve_presence_penalty()` with `0.0` default.)*

- [x] **Q2 · P1 — Rule-based router false positives** *(Fixed 2026-12-14: `routing/decider.py` tightens `has_path` so conceptual slash pairs like `client/server` do not match as paths, and suppresses non-code `prose_request` and `opinion_idiom` prompts when no file/path/fence is named.)*

- [x] **Q4 · P3 — `↓ Latest` jump-button position on input resize without scroll** *(Fixed 2026-12-14: guarded `ResizeObserver` on `#chat` in `static/js/scroll.js` refreshes `_updateJumpBtmBtn()` while scrolled up.)*

---

## 2. Performance & KV-Cache Levers

- [x] **P1 · P1 — Single-slot coder KV-cache overwrite during self-compression** *(Fixed 2026-12-14: `core/duo_compress_cycle.py` checks `_slot_parallelism()` and automatically uses the instant local summary when `_comp_port == _dport` on a single-slot coder (`n_parallel <= 1`) in `auto`/`partial` mode, preserving the coder's KV prefix; multi-slot and explicit `duo_compress_mode="full"` still run LLM compression.)*

- [ ] **P2 · P2 — Unmeasured live GPU A/B for `v1.6`–`v1.8` speed & context levers**
  - **Where:** `bench/`, `README.md`
  - **Issue:** Public benchmark numbers in `README.md` are still from `v1.6.3` / `v1.6.4` (2026-11-18/21). Several landed levers lack clean, unloaded-GPU A/B numbers:
    - `build_preseed_context` + `context/repo_index.py` deep retrieval (`D2`)
    - `apply_patch` multi-file diff editing (`D3`)
    - `duo_auto_test_on_edit` and `_compact_stale_edit_payloads`
    - `duo_partial_compression` and `_MASK_HEADROOM_FACTOR = 0.80`
    - 35B MoE levers (`llama_mlock_skip_large_moe`, `duo_ubatch_moe`, `n-cpu-moe` tuning, tool-round thinking cap)
  - **Impact:** Hard to verify net token/latency gains and detect regressions across releases.

- [ ] **P3 · P3 — Optional startup preload blocks server boot**
  - **Where:** `server.py` (L863, `startup_preload_enabled`, default `False`)
  - **Issue:** When enabled, model warmup awaits during startup lifespan rather than running asynchronously in the background. Low priority while default-off.

- [ ] **P4 · P3 — Three HTTP middlewares in `server.py`**
  - **Where:** `server.py` (L240–L250: `_csrf_origin_guard`, `_external_bind_guard`, inline middleware)
  - **Issue:** Every request traverses three HTTP middlewares. Overhead is microsecond-scale; low leverage unless profiling shows otherwise.

---

## 3. Architecture & Maintainability Debt

- [ ] **A1 · P2 — Monolithic modules & oversized functions (65 runtime functions ≥ 200 LOC)**
  - **Top Python monoliths:**

    | File | File LOC | Largest Functions (LOC) |
    |---|---:|---|
    | `core/duo_runner.py` | 6,177 | `run_code_duo` (2,562), `_duo_planner_phase` (829) |
    | `infra/mcp_server.py` | 2,922 | — |
    | `backend/llama_start_phases.py` | 2,810 | `_phase_preflight_and_spawn` (777), `_phase_moe` (368) |
    | `tools/runner.py` | 2,794 | — |
    | `core/duo/_pre_explore.py` | 2,766 | `_pe_run_parallel` (559), `_pe_load_workers` (527) |
    | `backend/manager_load.py` | 2,052 | `ensure_loaded` (602), `_start_process` (364) |
    | `hive_functions/planner.py` | 2,005 | — |
    | `hivemind_gateway/main.py` | 2,004 | — |
    | `server.py` | 1,900 | `stream` (545) |
    | `core/chat_run.py` | 1,333 | `_run_stream_locked` (1,104) |
    | `hive_functions/pre_explore/partition.py` | 1,207 | `_explore_partition` (948) |

  - **Top Frontend monoliths:** `index.html` (3,485 LOC), `static/js/stream_handlers.js` (2,567 LOC), `static/style.css` (2,331 LOC), `static/js/settings_io.js` (2,272 LOC), `static/js/stream_transport.js` (2,259 LOC). *(Note: `static/app.js` modularization is complete — 153 LOC entry shim across 22 JS modules.)*
  - **Extraction guardrail:** Never extract a 40–60 field state bag. Only pull cohesive sub-blocks with ≤ 10–15 outputs and a characterization test written beforehand.

- [ ] **A2 · P2 — Eight parallel tool-execution loop hosts**
  - **Where:** `core/duo_runner.py`, `core/tool_loop.py`, `core/direct_runner.py`, `core/chat_tools_route.py`, `core/fix_agent.py`, `core/subagent_lite.py`, `routers/openai_compat.py`, `hive_functions/pre_explore/partition.py`
  - **Issue:** Each loop orchestrates tool rounds with partially overlapping guards, retry policies, truncation, and telemetry (for example, structured per-round `calls` telemetry is currently emitted only by the agentic loop).
  - **Direction:** Share small, composable guard/telemetry helpers rather than forcing a single mega-loop abstraction.

- [ ] **A3 · P3 — Remaining inline routes in `server.py`**
  - **Where:** `server.py` — `POST /stream` (L1181, 545 LOC), `/vram/kill_all` (L1154), `/run/journal` (L1728), `/lsp/status` (L1804), `/health` (L1849).
  - **Note:** `routers/openai_compat.py` is already extracted; moving `/stream` into `routers/stream.py` would complete the router split.

- [ ] **A4 · P3 — Multiple output-truncation policies**
  - **Where:** `core/tool_executor.py::_cap_tool_result` (context-scaled 65% head + 35% tail, special `read_file` tail) vs. `tools/handlers/exec_tools.py` (`run_python` 2,200 + 1,700 char cap; `run_bash` 16,000-char hard cap + 300-line head/tail buffer; background output 4,000-char tail).
  - **Direction:** Consolidate around one documented policy or clearly document why handler-level caps precede `_cap_tool_result`.

- [ ] **A5 · P3 — 12-argument service locator in `tools/handlers/_shared.py`**
  - **Where:** `tools/handlers/_shared.py::init_runtime_deps` (12 optional injected parameters).
  - **Direction:** Replace with a typed runtime-dependencies dataclass to clarify ownership and simplify isolated handler tests.

- [ ] **A6 · P3 — Two rollback transaction classes with diverging semantics**
  - **Where:** `WorkspaceTransaction` (`tools/workspace.py`, re-capture semantics) vs. `FileTransaction` (`hive_functions/pre_explore/tooling.py`, first-wins semantics).
  - **Note:** Divergence is documented at both class headers; unify only if a shared semantic contract is proven safe for both callers.

- [ ] **A7 · P3 — Frozen exception, lint & typing debt**
  - **Silent / broad `except` (`tests/lint_baseline.json`):** 502 runtime `broad_except` and 20 runtime `except_pass`.
    - Top `broad_except` files: `core/duo/_pre_explore.py` (43), `core/duo_runner.py` (33), `core/duo/preflight.py` (20), `server.py` (19), `hive_functions/planner.py` (19), `routers/vram.py` (14), `tools/runner.py` (12), `tools/handlers/exec_tools.py` (12), `routers/config.py` (12), `backend/llama_manager_utils.py` (12).
    - Top `except_pass` files: `run.py` (5), `learning/insights.py` (4), `routing/model_automap.py` (3), `vram/loader.py` (2).
    - Critical Direct and Agentic request paths were audited in `9beec0f`; narrow remaining handlers opportunistically when touching those files.
  - **Ruff (`ruff.toml`):** 16 correctness rules enabled; `F541`, `BLE001`, `S110`, import sorting (`I`), and `pyupgrade` (`UP`) remain deferred.
  - **Pyright (`deploy/pyright_baseline.json`):** 1 frozen error (`core/duo_runner.py|reportGeneralTypeIssues`), coupled to `A1`.

---

## 4. Testing, Verification & Release-Ops Gaps

- [ ] **T1 · P1 — No automated real-LLM end-to-end smoke in the regression gate**
  - **Issue:** All 467 suites in `tests/run_regressions.py` are offline/mocked. Real-model E2E behavior (`tests/live_smoke.py`, 10-prompt Direct + Agentic matrix, long-chat history reinjection, and newcomer first-run failure paths such as missing model, wrong GPU, or occupied port) is currently manual.
  - **Goal:** Establish a repeatable local live-smoke checklist/script run before minor/major releases.

- [ ] **T2 · P1 — External integration smoke matrix unrecorded for `v1.8.0`**
  - **Where:** `tests/live_integrations.py`, [integrations.md](integrations.md)
  - **Issue:** All 7 opt-in checks (`telegram`, `stt`, `tts`, `vision`, `searxng`, `mcp`, `send_file`) have an offline contract test, but live passes with real credentials/fixtures are not yet recorded for `v1.8.0`.

- [ ] **T3 · P2 — Observe first hosted `windows-full.yml` weekly cron on `main` post-`v1.8.0`**
  - **Verify:** `--all-extras` sync passes, `lsp_real_pyright` runs (not skipped), total runtime stays well under the 60-minute cap, and 0 `WinError-10053` socket flakes occur.

- [ ] **T4 · P3 — Manual browser visual sign-off & legacy pin conversion**
  - **Visual checks pending:** Dynamic `↓ Latest` button positioning under growing input/follow-up bars (`dbfd9f0`), and the new per-mode "Chat history" controls in "Tools & Optionals" (`0a61fc8`) — both passed syntax and Playwright smoke checks, not yet visually signed off in live use.
  - **Test pins:** Legacy source-grep pins are converted to behavior tests only when touched (per-touch policy; no bulk rewrite).

---

## 5. Documentation Drift

- [x] **D1 · P2 — Update `docs/architecture.md` for `v1.7`–`v1.8` subsystems** *(Done 2026-12-14: updated §1, §6, and §7 for `static/js/`, `hivemind_gateway/`, `routers/voice.py`, `history_window.py`, Direct prefix stability, LSP-first diagnostics, masking headroom, and single-slot KV-cache protection.)*

- [x] **D2 · P2 — Update `docs/guide.md` for `v1.8.0` user-facing features** *(Done 2026-12-14: added Saved Chats rename/workspace, per-mode Chat History budgets, and custom voice / active audio-slot cross-link.)*

- [ ] **D3 · P3 — Refresh `README.md` benchmark table**
  - **Issue:** Still cites `v1.6.3` / `v1.6.4` runs (accurately labeled as last completed runs). Update after a clean `v1.8.x` benchmark pass (`P2`).

---

## 6. Post-`v1.8.0` Feature & Strategic Roadmap

- [ ] **R1 · P2 — Full-duplex Live-Voice mode (`/v1/realtime` WebSocket)**
  - **Current state:** Voice chains STT / `input_audio` → `/v1/chat/completions` → `/v1/audio/speech` (works generically with any OpenAI-compatible custom voice engine or active audio slot; single-slot audio endpoints reset KV checkpoints).
  - **Target:** WebSocket bridge to `/v1/realtime`, browser `AudioWorklet` + client-side VAD (`echoCancellation: true`), 24 kHz PCM16 streaming, barge-in (`response.cancel`), and live tool calls.

- [ ] **R2 · P2 — Edit/diff engine follow-up (`apply_patch`)**
  - **Target:** Evaluate Aider-style hunk fuzz matching and run `bench/` multi-file tasks through `apply_patch` to verify whole-file rewrite churn reduction.

- [x] **R3 · P3 — Structured `calls` telemetry parity for Direct tool loops** *(Done 2026-12-14: `core/tool_loop.py` emits per-round `calls` via `core.telemetry.call_record` + `append_round` for Direct, Tool-Agent, and OpenAI-compat tool runs.)*

- [ ] **R4 · P3 — Multi-slot (`-np 2`) or dedicated light/CPU compressor scheduling**
  - **Target:** Eliminate single-slot coder KV-cache eviction during compression (`P1`).

---

## 7. Deliberately Accepted Trade-Offs & Won't-Do Decisions

Recorded here so future audits do not re-open settled decisions without new evidence:

- **`run_code_duo` monolith + single Pyright baseline entry:** Extracting a 40–60 field state bag worsens maintainability. The loop stays intact unless small cohesive sub-blocks can be pulled cleanly.
- **No bulk test-harness migration or coverage-% target:** Coverage is diagnostic only; new tests follow the per-touch behavior-test policy.
- **Observation masking at 80% of `compress_threshold` (`_MASK_HEADROOM_FACTOR = 0.80`):** Conscious trade-off favoring KV-cache prefix stability over retaining slightly older raw tool outputs.
- **Intentional German stems in `routing/decider.py` and `static/js/panels_feature_search.js`:** Documented in `AGENTS.md` to preserve classification and feature-search accuracy for German input.
- **Client-side-only UI settings (`chat_autosave_enabled`, `duo_pair`):** Deliberately owned by the browser UI; no engine reader required.
- **`arg_compact` stripping old written payloads from history:** Documented trade-off in [architecture.md](architecture.md) §10 (reduces prompt growth at the cost of occasional re-reads on later rounds).
- **Alternating `run_bash` cycles (`A, B, A, B`, formerly `Q3`):** Deliberately left unflagged; alternating shell commands often have legitimate diagnostic reasons, and existing identical-call / progress / round-budget guards suffice.
