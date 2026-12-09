# Release 1.6.4

New models work by dropping them into a folder, projects can bring their own rules, and long texts are read aloud completely.

## Models

- **Drop in a GGUF file and use it.** HiveMind reads architecture, tool support and matching vision or draft files by itself.
- **Edit model profiles in the UI.** Your changes are stored separately from the shipped profiles, and one click restores the original.
- **More engine settings in the UI,** including the GPU to use, extra `llama.cpp` options and the update channel.

## Projects

- **Project rules.** Put a `HIVEMIND.md` into your project and the model reads it at the start of a chat. `AGENTS.md` and `CLAUDE.md` work too.
- **Your project's Python environment is used.** Commands, tests and language servers use the project's `.venv`. Packages are no longer installed into HiveMind's own environment by accident.

## Voice

- **Long texts are read aloud completely.** The old limit of 600 characters is now 3600, and Markdown, code and links are cleaned up first.

## Fixed

- Commands with very long output no longer fail.
- 13 language servers were tested and their startup problems fixed.
- The speaker button no longer gets stuck.
- The updater only stops processes that belong to the install being updated.

## Upgrading

Run `update.bat`. Settings and downloaded models stay as they are.
