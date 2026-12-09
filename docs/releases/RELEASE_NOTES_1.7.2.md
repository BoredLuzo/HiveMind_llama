# Release 1.7.2

Linux gets the same setup, model download and update scripts as Windows.

## Linux

- **Installer.** `./install.sh` sets up Python, `llama.cpp` for your GPU, models, web search, voice and Telegram, with the same menu as on Windows. `./install.sh --systemd` installs HiveMind as a service instead.
- **Models.** `./setup_models.sh` downloads models, registers your own GGUF files and assigns them to the agents.
- **Updates.** `./update.sh` installs the latest release, makes a backup first and keeps your settings, chats and models.
- **Everything else.** Starting and stopping the server, updating `llama.cpp`, web search, MCP and the Telegram gateway have their own `.sh` scripts now.

## Fixed

- **Model features are recognized correctly.** A model with a similar name could be given features it does not have, such as vision or tool use. HiveMind now trusts the information in the model file first.
- **The final summary works with strict servers.** Some OpenAI-compatible servers rejected the last request of a run with error 400.

## Upgrading

Run `update.bat` (Windows). On Linux, `./update.sh` is new in this version and handles all later updates. Settings and downloaded models stay as they are.
