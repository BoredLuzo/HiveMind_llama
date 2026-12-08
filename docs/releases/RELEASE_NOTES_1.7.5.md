# Release 1.7.5

Exact live-decode tracking across Direct, planner, and tool streams (server
token deltas, MTP/batched-chunk calibration, honest live rate in the UI), a
Duo fix that keeps read-only search/audit runs alive, and the Qwen4 installer
switching to the ISTA-DASLab GSQ-RCO build with built-in MTP.

No settings are reset. Existing Qwen4 installs keep working (the F16 projector
still resolves); a fresh Qwen4 install now downloads the ISTA GSQ-RCO layout.
Upgrade with `update.bat` (Windows) or `./update.sh` (Linux).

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

## Qwen4 Installer: ISTA-DASLab GSQ-RCO + MTP

- **Installer spec (`deploy/fetch_models.py`):**
  - `qwen4:35b-a3b` now downloads `Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS` from `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF` (100.2% of the base model's task average at 3.25 bpw) instead of the unsloth `UD-IQ4_XS` build: 15.5 GB model + 21.8 GB Q8_0 n-gram table + 0.9 GB BF16 vision projector.
  - The n-gram table is the model's second split file in llama.cpp's Qwen4 layout. It is downloaded as a renamed sidecar (`...-00002-of-00002.gguf`), marked `required` so `--no-drafters` cannot drop it, and keeps resume/disk-space checks.
- **Profile & registry (`model_configs/models/qwen4_35b-a3b.json`, `backend/llama_models.py`):**
  - The shipped profile now names `mmproj-Qwen4-35B-A3B-BF16.gguf`; existing installs still resolve their F16 projector through `models.json` and the sibling scan.
  - The ISTA `...GSQ-RCO-IQ3_XXS-00001-of-00002.gguf` filename is a known `qwen4:35b-a3b` tag mapping for manual installs.
- **Custom-engine MTP (`backend/custom_engine.py`):**
  - Custom profiles with an MTP layer (profile `mtp: true` or GGUF `has_mtp`) now start with `--enable-mtp` when the probed binary lists it; `--mtp-draft N` follows when `mtp_draft_n_max` is set. Explicit `--enable-mtp`/`--mtp-draft`/`--dflash` in `server_extra_args` always wins, and an explicit `--dflash` suppresses built-in MTP.
  - The ISTA IQ3_XXS file carries `nextn_predict_layers=1` (verified from the GGUF header), so llama.cpp's auto-MTP path and Qwen4HIP both see the layer.

## Verification

- `python -m ruff check .` — clean.
- `python tests/run_regressions.py` — **473/473** standalone suites pass (incl. the new catalog/custom-engine MTP checks).
- `python deploy/fetch_models.py --only qwen4:35b-a3b --list-only` — shows the ISTA model, n-gram sidecar and BF16 projector.
- `tests/test_mmproj_specs.py --network` — 11/11 vision specs resolve.
