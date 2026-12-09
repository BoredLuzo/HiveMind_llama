# Release 1.7.6

Preset loads stay config-only (no more unused judge warmup), and per-chunk
tests/thinking are strictly chunk-only: with chunking off they are forced off
on settings load, POST, preset save/apply and in the run, so a stale
saved/preset value can no longer run tests while the UI shows them off.

No settings are reset and no existing model has to be re-downloaded. Upgrade
with `update.bat` (Windows) or `./update.sh` (Linux).

## Preset Load: No Unused Judge Warmup

- **`load_preset_ep` (`routers/config.py`):**
  - The endpoint warmed the judge model unconditionally. With `routing_judge=off` that loaded LFM3 1.7B, evicted the active 15 GB coder from VRAM, and evicted LFM again when the run started (live log 2026-12-08: load + evict within 3 s, twice the churn).
  - `preset_judge_warmup_allowed()` now gates the warmup: a judge model must be configured, `routing_judge` must not be `off`, and `judge_prefetch_before_complexity` must be enabled (the existing opt-in). A preset load otherwise only changes settings, exactly like the agent-card save path.

## Per-Chunk Tests Are Chunk-Only

- **Settings invariant (`settings.py`, `routers/config.py`, `server.py`):**
  - `normalize_chunk_dependents()` clears `duo_test_feedback_chunk` and `duo_thinking_per_chunk` whenever `duo_chunking` is off, and clears chunking itself when the planner is off. It runs on settings load/defaults, `POST /settings`, preset save and preset apply; the run's `DuoConfig` enforces the same pair as defense in depth.
  - Live finding: an old preset/settings file carried `duo_chunking=false` + `duo_test_feedback_chunk=true`; the coder kept running the chunk auto-test while the UI showed the toggle off ("tests are off" but `run_tests` still ran).
  - `duo_test_feedback_chunk` now defaults to `false` (chunking is off by default). Enabling chunking does **not** silently enable tests — the toggle is the explicit opt-in. `docs/settings.md` regenerated.
- **UI (`static/js/panels_vram_models.js`):**
  - The chunking-off branch clears the chunk-test state and hides the row again, matching the server invariant; render calls still never POST, so a page load cannot rewrite settings by itself.
- **Unchanged:** `duo_test_feedback_final` is independent and the final verify gate still honours `false` (no forced final tests or smoke checks); auto-test-on-edit stays opt-in.

## Verification

- `python -m ruff check .` — clean.
- `python tests/run_regressions.py` — **475/475** standalone suites pass (new: `tests/test_preset_judge_warmup.py`, `tests/test_chunk_test_invariant.py`; extended: `tests/test_chunk_render_no_write_pin.py`, `tests/test_preset_never_keys_apply.py`).
