# Release 1.6.1

A small local voice without a login, better web search, and fixes for loading models.

## New

- **Underdog Woof voice.** An optional text to speech voice that runs on the CPU, needs about 41 MB and no Hugging Face login. Voice by [Underdog Woof](https://underdog.ai), non-commercial use only.
- **Images work the same in every mode.** You decide whether the model sees the image itself or gets a description.

## Improved

- **Web search** uses engines that actually answer, sorts results by relevance and respects `site:` filters.
- **MoE models on small cards.** HiveMind moves more of the model into system RAM if the GPU is nearly full.

## Fixed

- **"Remember that ..."** saved an empty note if the model was thinking.
- **Stopping a model while it loads** could block the next start for four minutes and push it to the CPU.
- **The watchdog** failed on a fresh install because a folder was missing.
- **The optional routing model** is checked after installation and repaired if something is missing.
- **Speed and volume** of the voice are saved correctly.

## Models

- The download list is shorter, and LFM3 and a vision variant of it are new.

## Upgrading

Run `update.bat`. Settings and downloaded models stay as they are.
