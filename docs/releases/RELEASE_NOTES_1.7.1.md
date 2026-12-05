# Release 1.7.1

Hotfix for the final summary turn after `task_complete`: it used to re-prefill
the whole conversation (0 % KV-cache reuse, several minutes without output on a
large context, which looked like a hung run). The summary now reuses the cache.
The Linux installer scripts also run directly now, and one regression pin that
had been failing since 1.7.0 is repaired.

No settings are reset and no existing model has to be re-downloaded. Upgrade
with `update.bat`.

## Linux installer scripts

- **Fetch scripts run directly on Linux (`deploy/fetch_models.py`, `deploy/fetch_llamacpp.py`, `deploy/hardware_autofit.py`, `tests/test_linux_paths.py`):**
  - `deploy/fetch_models.py` and `deploy/fetch_llamacpp.py` start with a `#!/usr/bin/env python3` shebang and all three scripts carry the executable bit in git, so `./deploy/fetch_models.py` works on a fresh clone.
  - Before, an executable copy without a shebang was run by the shell as a shell script: the `import` lines called ImageMagick's `import` and the run aborted at the first shell syntax error. Nothing was downloaded or written by that.
  - The `fetch_models.py` usage text now names `python deploy/fetch_models.py` with a forward slash.

## Final summary turn after `task_complete`

- **KV cache is reused instead of a full re-prefill (`core/duo_runner.py`, `tests/test_task_complete_summary.py`):**
  - The tool-free summary request dropped `tools` from the payload. The tools block is rendered into the system-prompt prefix, so that changed the prefix and gave 0 % cache reuse: every completion re-prefilled the whole conversation before the summary appeared (live on `qwen4-35b-a3b`: 164 s and 316 s of prefill at 18.9k and 30k prompt tokens).
  - The summary payload now stays identical to the tool rounds (`tools` kept) and forbids calls with `tool_choice: "none"` instead. Measured on `llama-server b12676`: 973 of 977 prompt tokens cached (was 0).
  - Custom engines that ignore `tool_choice` keep the tools in the prompt and rely on the "Do not call tools" instruction; a stray call is never executed.

## Tests

- **Regression pin `installer_download_skip` 1d measures the download block (`tests/test_installer_download_skip.py`):**
  - The pin compared the first text occurrence of `spec["mmproj_regex"]` with the main-file download call. Since the 1.7.0 change that shows the projector in the download plan, that first occurrence is the plan preview, so the suite failed although the skip guard is intact: declining the main file still skips the projector download.
  - The check now requires the mmproj download block to sit behind the `continue`, and fails when the block is moved above the decision or removed. Test-only, no runtime change.
