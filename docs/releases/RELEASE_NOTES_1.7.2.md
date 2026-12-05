# Release 1.7.2

Hotfix release bundling the `1.7.1` KV-cache & Linux installer fixes together
with post-release audit hardening for model capability detection and strict
OpenAI-compatible `tool_choice` handling.

No settings are reset and no existing model has to be re-downloaded. Upgrade
with `update.bat`.

## Duo KV-Cache & Summary Turn

- **Final summary turn after `task_complete` reuses the KV cache (`core/duo_runner.py`, `tests/test_task_complete_summary.py`):**
  - Keeps `tools` in the summary payload so the system-prompt prefix stays byte-identical to the tool rounds (preventing 0% cache reuse / multi-minute re-prefills on large contexts) and forbids tool calls via `tool_choice: "none"` when `tools` is non-empty (omitting `tool_choice` when `tools` is absent/empty for strict OpenAI-compatible servers).

## Model Capability & Vision Detection

- **Sized-name family fallback hardened (`routing/model_automap.py`, `tests/test_tts_and_model_wiring_fixes.py`):**
  - Sized model names (`qwen4-35b-a3b`, `qwen4-35b-a3b:custom`, `qwen3.5-0.8b`, `qwen3.5-9b-ud`) inherit their family's vision/thinking/tool capabilities cleanly.
  - Restricted shrinking to trailing size/quant/packaging segments on `-`/`_` boundaries and excluded bare legacy `qwen` so semantic/prefixed names (`qwen-qwen3:14b-iq4-nl`, `lfm2.5-thinking:1.2b`, `gemma-4-e4b-it-obliterated:custom`, `hermes-3-llama:8b`) fall through to GGUF header metadata without being shadowed.

## Installer & Linux Scripts

- **Qwen4 F16 projector preference & download plan (`deploy/fetch_models.py`, `tests/test_installer_download_skip.py`):**
  - Prefers `mmproj-F16.gguf` over `mmproj-BF16.gguf` for `qwen4:35b-a3b` (matching `mmproj-Qwen4-35B-A3B-F16.gguf`) and prints the planned Vision projector up front before long split-shard downloads.
- **Linux fetch scripts directly runnable (`deploy/fetch_models.py`, `deploy/fetch_llamacpp.py`, `deploy/hardware_autofit.py`, `tests/test_linux_paths.py`):**
  - Added LF-terminated `#!/usr/bin/env python3` shebangs, executable `100755` git permissions, and POSIX forward-slash usage strings.
