# Release 1.6.3

Faster Gemma 4, a smaller model list with recommendations for your hardware, and many fixes for chat and the Windows installer.

## Models

- **Faster Gemma 4.** E2B and E4B use a draft model if it is installed.
- **Recommendations for your PC.** The installer looks at your VRAM and RAM and suggests matching models.
- **Shorter list.** 11 models instead of many overlapping ones. Ling 3.0 Tiny and Nemotron 3.5 Bolt E4B are new.
- **Stays on the GPU longer.** If a model does not fit, HiveMind first reduces the context and drops the draft model before it uses the CPU.

## Chat

- **Change tools in the middle of a chat.** The model notices when you switch web search or other tools on or off.
- **A safe default folder.** Without a chosen project, files go to `default_workspace` instead of the install folder. HiveMind asks before it empties that folder.
- **Answers appear again.** A script error could keep them from being shown.

## Code mode

- The coding mode is now called **Code**, with **Agentic** and **Critic-Duo** as options.
- Parallel requests to the same model wait for each other instead of colliding.

## API

- `/v1/chat/completions` supports conversation history, sampling settings and real token counts.

## Windows installer

- **Language servers** have their own menu entry `[L]` and work without a restart.
- **Voice** lets you choose between Underdog Woof, Pocket TTS or both.
- VRAM size and the matching CUDA version are detected on a fresh install.

## Upgrading

Run `update.bat`. Settings and downloaded models stay as they are.
