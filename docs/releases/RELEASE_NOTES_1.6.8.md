# Release 1.6.8

Reliability, KV-cache stability, VRAM unload hygiene, and UI polish release:
hardens non-UTF-8 file edits against silent corruption (`EDIT_FILE_NOT_UTF8`),
pairs every `task_complete` accept path and mid-stream abort cleanly, fixes
pipeline aborts and gateway media-task blocking, keeps `messages[0]` immutable
across context compression with a lossless no-bloat guard, restores idle-unload
defaults across unpin/VRAM-load/stop flows (`stop_llama.bat` sweeps all
`llama.cpp` servers), honors Final Check OFF without forcing smoke checks,
redesigns the end-of-run `files_summary` card with exact pre-run net diff
counts, and keeps styled pre-call reasoning expanded while internal thinking
stays collapsed.

No settings are reset and no existing model has to be re-downloaded. Upgrade
with `update.bat` (or extract the release zip next to your old install —
`settings.json`, `models.json`, `sessions\`, `logs\`, `voice_models\`, `stt\`,
and `.venv` are kept).

## Deep-Audit Correctness & Reliability (Tier 1 & Tier 2)

- **Strict UTF-8 edit guard (`tools/handlers/file_ops.py`, `tools/handlers/patch_apply.py`, `tools/handlers/lsp.py`):**
  - Refuses edits/patches/formatting on non-UTF-8 files (`EDIT_FILE_NOT_UTF8`) instead of decoding with `errors="replace"` and silently corrupting Latin-1/CP1252 bytes into `U+FFFD`.
- **Tool-call pairing, abort hygiene & pipeline/gateway responsiveness (`core/tool_executor.py`, `core/llm_transport.py`, `core/pipeline_runner.py`, `infra/run_control.py`, `hivemind_gateway/main.py`):**
  - Routes all `task_complete` accept paths through `_accept_task_complete()` so trailing unexecuted tool calls are always paired.
  - Clears accumulated `tool_calls` with `finish_reason="abort"` on mid-stream aborts in `iter_tool_loop_post`.
  - Checks `ctx.aborted()` before pipeline refiner/critic/synthesizer stages and skips persisting empty/aborted turns; sweeps all per-run maps in `_unregister_abort` and hides Pause in pipeline mode.
  - Dispatches Telegram gateway voice/image/document handlers as background tasks so `getUpdates` is never blocked for 120–135 s.
- **Vision, routing, pre-explore & backend stability (`core/chat_vision_pre.py`, `core/chat_route_decision.py`, `core/duo/_pre_explore.py`, `backend/manager_load.py`, `backend/llama_client.py`, `core/tts_engine.py`, `watchdog_engine.bat`):**
  - Ensures outer vision preprocessing timeout is at least `vision_preprocess_load_timeout_seconds`, ignores `judge_cold` keyword verdicts, preserves completed worker results via `results_sink` on parallel pre-explore timeouts, protects in-flight streams during vision/jinja reloads, caps non-`ConnectError` transient exception retries at 3 attempts, removes premature TTS idle-stop calls before `_start()`, and caps consecutive `watchdog_engine.bat` restart loops.
  - Additional Tier-2 hardening: primary planner `pin=True`, `_duo_timed_out` reset on coder deadline rebase, `pending_send_files` in resume writers, `fix_agent` unpin in `finally`, `mask_only` `protect_paths`/`cache_horizon` + LRU rollback, `poll()` guard in `force_kill_all`, `resolve_default_idle_timeout()` on prefetch/adopt, expanded destructive-gate preview (1200 chars), locked preset save/delete, `Memory.add_to_session` empty-content guard, `bridge_relay` `catchup_tool_lines` reset, and `esc()` hardening in VRAM/learning panels.

## Lossless KV-Cache Stability, Unload Defaults & Final Check

- **Immutable `messages[0]` across compression & cache telemetry (`core/duo_compress_cycle.py`, `core/repomap_pin.py`, `core/telemetry.py`, `deploy/analyze_cache_telemetry.py`):**
  - Moves `[REPO-MAP-DELTA]` into `dtool_msgs[1]` instead of mutating `dtool_msgs[0]`, adds a lossless no-bloat guard discarding non-shrinking rewrites, enriches prefix hashes with `name`/`tool_call_id`/`tool_calls`, and adds `deploy/analyze_cache_telemetry.py`.
- **Clean VRAM unload defaults & `stop_llama.bat` (`backend/llama_manager_utils.py`, `backend/manager_health.py`, `routers/vram.py`, `settings_defaults.py`, `stop_llama.bat`):**
  - Restores `_idle_timeout` from `default_keep_alive` (`10m`) on `clear_pin`/`unpin`/`unpin_all`/`ensure_loaded`, defaults `duo_coder_after_run` to `"evict"` and `/vram/load` `keep_alive` to `default_keep_alive`, routes UI Force Kill to `/vram/kill_all?all=true`, and hardens `stop_llama.bat` to sweep all `llama.cpp` server processes.
- **Final Check OFF respected everywhere (`core/duo_task_complete_gate.py`, `core/tool_executor.py`, `core/duo_finalgate.py`, `core/duo_runner.py`):**
  - Disabling **Final test** (`duo_test_feedback_final = False`) skips forced test-suite vetoes, smoke checks (`[SMOKE CHECK REQUIRED]`), and post-loop unverified hard-stops.

## End-of-Run Files Summary & Reasoning UI

- **Git-accurate `files_summary` card (`tools/workspace.py`, `core/tool_exec_helpers.py`, `core/duo_runner.py`, `static/js/stream_handlers.js`, `static/style.css`):**
  - Reconciles per-file `+added/-removed` line counts against pre-run `WorkspaceTransaction` baselines (accumulating repeated edits, tracking `write_file`/`patch_file` accurately, and omitting reverted unchanged files).
  - Replaces the old flex-gapped banner with a collapsible dark diffstat card showing color-coded `+X`/`−Y` totals, op pills, and clickable per-file rows that open directly in the Code Panel.
- **Styled expanded Pre-Call Reasoning vs. collapsed Thinking (`static/js/stream_handlers.js`, `static/style.css`):**
  - Renders visible pre-call agent narration with Markdown inside a teal-accented callout expanded by default (collapsible via its header), while internal `<think>` blocks stay collapsed once done.
