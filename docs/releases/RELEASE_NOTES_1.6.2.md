# Release 1.6.2

This release makes fresh installs, downloads and updates more reliable.

## Fixed

- **Fresh installs** no longer assign models that are not installed, and always use the `llama.cpp` build for your GPU.
- **Downloads** are checked for completeness, continue after an interruption and never replace a working file with a broken one.
- **Updates** back up the right files, remove leftovers from older versions and keep your data. `update.bat --zip` also accepts relative paths.
- **Much faster on Windows with Vulkan when VRAM is tight.** Windows could move the model into slower system memory without telling anyone. In our tests this made it 15 to 21 times slower.
- **Nemotron 3.5 Bolt E4B** fits on 8 GB cards with a 64k context.

## Linux

- The installer sets up GPU permissions and the headless browser, and supports the separate CUDA packages of `llama.cpp`.

## Interface

- **Search in saved chats.**
- Feature search finds voice, automations, image processing and MCP.
- Web search respects `site:` filters.

## Upgrading

Run `update.bat`. Settings and downloaded models stay as they are.
