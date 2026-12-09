# Release 1.7.4

Bring your own voice server, talk directly to audio models, and see honest speed numbers.

## Voice and audio

- **Use your own voice server.** Any server with an OpenAI-compatible API works for speech output and speech recognition, for example Kokoro-FastAPI, OpenedAI-Speech, Speaches or whisper.cpp. Setup is described in `docs/voice_setup.md`.
- **Talk directly to audio models.** If the loaded model understands audio, your recording goes straight to it without a transcription step. Right-click the microphone button to switch between transcription and direct audio.
- **Better read-aloud.** Up to 3,600 characters instead of 600, pauses only between sentences, and automatic detection of German, French, Spanish and English.
- **Cleaner recordings.** Echo cancellation, noise suppression and silence trimming are on.

## Speed numbers

- **Writing speed and total time are separate.** Reading the prompt and processing images no longer lower the tokens-per-second number. This applies to live runs, chat history and the long-term statistics.
- **Old runs can be corrected.** `deploy/backfill_speeds.py` recalculates past runs from the saved telemetry.

## Fixed

- **Custom engines start more reliably.** HiveMind checks which options an engine supports and leaves out the ones it does not know.
- **More reliable on Linux.** Fixes for custom install folders, stopping processes and script line endings.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Settings and downloaded models stay as they are.
