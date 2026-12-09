# Release 1.7.0

Support for Qwen4-35B-A3B, a short introduction for new users, and a live speed display.

## Models

- **Qwen4-35B-A3B** can be downloaded with `setup_models.bat`, including vision and recommended settings. It needs `llama.cpp` b12969 or newer.
- **Better memory estimates for large MoE models.** Parts that stay in system RAM no longer count as GPU memory, so these models load on smaller cards.
- **Inkling-2-Mini** got safer sampling defaults.

## Interface

- **Quick start.** Five short steps explain models, workspace, modes and voice. Open them again with the `?` button.
- **Window without GPU memory.** HiveMind can open in its own window that is drawn by the CPU, which leaves about 300–500 MB more VRAM for the model.
- **Live speed.** Tokens per second are shown while the model is thinking, writing or calling a tool.

## Chat and coding

- **Workspace for chat.** Choose between a temporary folder, your project or no restriction.
- **A summary at the end.** The agent closes a finished task with a short summary.
- **Better context compression.** Compressed runs keep more of the recent messages and the tool calls that belong to them.

## Fixed

- Pause and Stop react inside a running step instead of only after it.
- Parallel runs no longer mix up which files they have already read.
- Slow file access no longer blocks the interface, and AMD cards start models without an unnecessary wait.

## Upgrading

Run `update.bat`. Run `update_llama.bat` as well if you want to use Qwen4. Settings and downloaded models stay as they are.
