# Release 1.7.5

Exact live-decode tracking across Direct, planner, and tool streams (server
token deltas, MTP/batched-chunk calibration, honest live rate in the UI), plus
a Duo fix that keeps read-only search/audit runs alive: repeated
`search_code` calls no longer end a run as `loop_detected`.

No settings are reset and no existing model has to be re-downloaded. Upgrade
with `update.bat` (Windows) or `./update.sh` (Linux).

## Exact Live Decode Tracking

- **`LiveDecodeTracker` (`core/llm_transport.py`):**
  - Short single BPE pieces still count as one token; multi-word/MTP batches are calibrated with a bounded `chars_per_token` (default 4.0) instead of the old flat `<=24 chars = 1 token` rule, which undercounted speculative-decoding bursts.
  - When the engine streams cumulative `usage.completion_tokens`, the tracker uses the exact server delta and emits `exact: true`; otherwise it falls back to the calibrated estimate.
  - Live events now carry the actual tool name for streamed tool-argument activity instead of the generic `tool`.
- **Direct runs & planner (`core/direct_runner.py`, `hive_functions/planner.py`):**
  - Both now emit `decode_live` events during streaming (thinking and normal branches), so the live rate is available outside `ToolLoop`.
- **Frontend (`static/js/stream_transport.js`, `static/js/planner_ui.js`):**
  - The run summary and planner rate pill prefer the live decode rate over wall-clock estimates; in-flight token estimates use the calibrated chars/token value (`S.perfCharsPerTok`).

## Read-Only Search Runs Stay Alive

- **`search_code` is exempt from identical/periodic loop detection (`core/tool_executor.py`):**
  - A repeated identical search is read-only, cannot corrupt the workspace, and legitimately happens after a context rewrite or while narrowing a hunt. `search_code` therefore no longer enters `call_sigs` and cannot trigger the identical/periodic abort (live: an audit run was stopped after 16 rounds with zero writes and the misleading "the model repeated itself" message).
  - `run_bash`, write/edit tools, `read_file`, `list_dir`, and `find_files` keep the full hard loop detection, including the same-file read guard.
- **Regression coverage (`tests/test_search_code_loop_exempt.py`):** three identical `search_code` calls in one round and across three rounds stay alive; an identical `list_dir` loop still aborts. Registered in `tests/run_regressions.py`; the two control-tool suites (`tests/test_bg_poll_loop.py`, `tests/test_wave3_guards_tools_prompts.py`) now use `list_dir`/`find_files`.

## Verification

- `python -m ruff check .` — clean.
- `python tests/run_regressions.py` — **473/473** standalone suites pass.
- `tests/test_mmproj_specs.py --network` — 11/11 vision specs resolve.
