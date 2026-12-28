# Voice setup (optional)

HiveMind runs without any of this. Voice is opt-in in every direction: nothing is
downloaded, started or recorded until you enable it.

| Piece | What it costs | Who fetches it |
|---|---|---|
| Audio codecs (`soundfile`, `numpy`) | ~20 MB wheels | **the installer** (`pyproject.toml` `[voice]` extra via `uv sync`, fallback `requirements.txt`) — also used by Underdog Woof |
| Speech-to-text engine + model | ~21 MB binaries + 74–465 MB model | **you choose**: installer step `[8/9]`, `deploy\setup_voice.bat`, or Download in *Configs → Voice* |
| Text-to-speech (Pocket TTS, default) | PyTorch CPU in `uv`'s cache (~200 MB) + ~200 MB model | **you choose**: installer step `[8/9]` (`--tts`/`--both`), `deploy\setup_voice.bat --tts`, or first request; needs `hf auth login` (gated) |
| Text-to-speech (Underdog Woof, optional) | ~41 MB (`woof_int8.npz` + pure-NumPy runtime) in `voice_models/underdog_woof/` | **you choose**: *Voice model* → `Underdog Woof` + *Download (~41 MB)*, `deploy\setup_voice.bat --woof`, or first synthesis (**no PyTorch, no HF token**, non-commercial) |

Full guide for gated Hugging Face downloads (accepting the gate, token types, `HF_TOKEN`, systemd, 401/403 troubleshooting): [huggingface_token.md](huggingface_token.md).

The installer asks once (`[1]` STT only, `[2]` STT + TTS, `[3]` TTS only, `[4]` Skip; when TTS is chosen, `[W]` Underdog Woof, `[P]` Pocket TTS, or `[B]` Both); add STT, Pocket TTS, or Underdog Woof any time later via `deploy\setup_voice.bat` or *Configs → Voice* (`stt/`, `voice_models/underdog_woof/`, `logs/pocket_tts.log`, plus `uv`/HF caches; overridable via `HIVEMIND_STT_DIR`, `HIVEMIND_WOOF_DIR`, `HIVEMIND_TTS_URL`).

## Speech to text

English only in this release. The model tiers (all CPU):

| Tier | Size | Measured English WER | When |
|---|---|---|---|
| `parakeet-q4k` (default) | 396 MB | **3.6 %** | best accuracy per byte, >= 8 GB RAM |
| `base` | 141 MB | 9.9 % | light tier, fast CPU fallback |
| `tiny` | 74 MB | 12.4 % | weak CPUs |
| `small` | 465 MB | 7.3 % | slower, accurate |

Run these any time; they are idempotent (existing files are skipped):

```bat
deploy\setup_voice.bat                 REM RAM default (parakeet q4k)
deploy\setup_voice.bat tiny            REM pick a tier
deploy\setup_voice.bat --tts           REM Pocket TTS (pre-warm + model)
deploy\setup_voice.bat --woof          REM Underdog Woof (~41 MB, no HF token)
deploy\setup_voice.bat --both          REM STT + Pocket TTS
python deploy\fetch_whisper.py --check REM what STT models are installed?
python deploy\fetch_woof.py --check    REM is Underdog Woof installed?
```

Linux: `sudo deploy/install_linux.sh --voice` (speech to text), `--tts` (text to
speech) or `--both`; env equivalents `HIVEMIND_VOICE=1` / `HIVEMIND_TTS=1`.
`--woof` adds Underdog Woof; `--both` of `install_linux.sh` is speech to text plus
Underdog Woof, because a service install cannot walk you through the Pocket TTS
login. A local install uses `deploy/setup_voice.sh` with the options listed above.

Then: *Configs → Voice → Speech to text*. A Telegram voice note works once
`voice_in = true` in `gateway.toml` (or the switch in *Settings → Telegram
Gateway*).

## Text to speech

HiveMind supports two opt-in local CPU backends under *Configs → Voice → Text
to speech*:

### Option A: Pocket TTS (default)

The model is gated, so even the installer needs your login first - it can pre-warm
PyTorch and fetch the model, but not accept the terms for you:

1. `hf auth login` (once, with your Hugging Face account) and accept the terms on
   <https://huggingface.co/kyutai/pocket-tts>.
2. *Configs → Voice → Text to speech*: keep *Voice model* on `Pocket TTS`, pick a
   voice (default `anna`; `cosette` is non-commercial — see
   [voice_licenses.md](voice_licenses.md)), speed (`1.08`), and volume (`1.0`).
3. First request starts `uvx --python 3.12 pocket-tts serve` in an isolated cache
   (warm ~1.5 s per sentence; evicted after idle timeout `tts_idle_stop_s`).

### Option B: Underdog Woof (pure NumPy, ~41 MB, no token)

1. In *Configs → Voice → Text to speech*, set *Voice model* to `Underdog Woof`
   and click *Download (~41 MB)* (or run `deploy\setup_voice.bat --woof`).
2. Pick `juno` (default) or `mira`, speed, and volume.
3. No Hugging Face login, PyTorch, or sidecar process needed —
   `ConwayResearch/Underdog-Woof` weights + `LICENSE`/`NOTICE` fetch once into
   `voice_models/underdog_woof/` and unload when idle (`Underdog Non-Commercial
   License 1.0`, see [voice_licenses.md](voice_licenses.md)).

### Playback & preload

- **Manual & Telegram:** speaker button on messages, *Play sample* in *Settings →
  Voice*, and *Answers as voice notes* (`telegram_voice_out`) in Telegram Gateway.
- **Read aloud (UI, all off by default):** optional toggles per surface (`Direct`,
  `Agentic`, `Questions`, `Approvals`) + *Pre-load the engine when a run starts*
  (`tts_preload_run`, default on; *Keep engine warm* for Whisper STT).

## Custom Voice Engines (OpenAI-compatible HTTP & Active Audio Slots)

HiveMind can connect to any custom local or OpenAI-compatible voice server without hardcoding a specific engine or model family:

### Custom TTS / STT HTTP endpoints (`custom_http`)

- **TTS** (*Configs → Voice → Voice model → `Custom TTS Engine (OpenAI-compatible HTTP)`*):
  Set **Custom TTS URL** (e.g. `http://127.0.0.1:8880` for Kokoro-FastAPI, OpenedAI-Speech, Chatterbox, Piper HTTP, or any custom server), optional **Custom TTS model** (default `tts-1`), and **Custom voice ID** (e.g. `alloy`, `af_bella`, `female`). HiveMind sends `POST /v1/audio/speech` with `{"model", "input", "voice", "response_format": "wav", "language"}` and applies WSOLA speed adjustment and Opus encoding as usual. Optional bearer auth can be provided via `HIVEMIND_CUSTOM_TTS_API_KEY`.
- **STT** (*Configs → Voice → Model → `Custom STT Engine (OpenAI-compatible HTTP)`*):
  Set **Custom STT URL** (e.g. `http://127.0.0.1:8000` for Speaches / faster-whisper-server, whisper.cpp server, or any custom server) and optional **Custom STT model** (default `whisper-1`). HiveMind sends standard OpenAI `multipart/form-data` (`file`, `model`, `language`) to `POST /v1/audio/transcriptions` and reads `{"text": "..."}`. Optional bearer auth can be provided via `HIVEMIND_CUSTOM_STT_API_KEY`.

### Active Audio Model Slot (`audio_slot`) & Direct `input_audio`

- Any loaded HiveMind model slot (whether `llama-server` or a custom engine configured in `model_configs/user/*.json`) that advertises `modalities.audio: true` on `GET /props` or `capabilities.audio: true` in its profile is automatically discovered as an **Active Audio Model Slot**.
- Selecting `audio_slot` routes TTS to that slot's `POST /v1/audio/speech` and STT to `POST /v1/audio/transcriptions`. A model profile may optionally declare `tts_voices` (list of voice IDs or `{"key", "label", "note"}` objects) to populate the Voice dropdown dynamically.
- Enabling **Direct audio to model (`stt_direct_audio`)** attaches recorded microphone WAV audio directly to `POST /v1/chat/completions` as an OpenAI `{"type": "input_audio", "input_audio": {"data": "<base64>", "format": "wav"}}` content part when the active model supports audio.

## Duplex: talk with your own voice engine

Speech to text and Text to speech are the built-in helpers. **Duplex** is separate from them (*Configs → Voice → Duplex*): one engine hears, thinks and speaks. It works in the modes Chat and Auto, not in Code or Pipeline. The microphone stays open, the voice plays as it is made, and talking into it silences it at once. Question and answer are written into the chat as normal text. What has to be read, such as code or links, is shown there instead of being spoken (when *Direct Chat Tools* is not off). The tools of the Direct chat work as usual, with the same questions before risky actions.

**What the engine must offer:** the WebSocket `/v1/realtime` on the port of its other endpoints, with the messages of the OpenAI Realtime API (16-bit PCM). HiveMind knows no model names here, any engine that speaks it works:

- **It finds the pauses itself** (`turn_detection` in its `session.updated`): just talk.
- **It does not:** hold the microphone button while you talk; a short tap ends the conversation.
- **It writes no transcript:** your part is shown as "Audio clip".

**Setup**

1. Turn on *Configs → Voice → Duplex*. If there is an engine already, it is chosen and you can go to step 3.
2. Open **Add or remove an engine**. There are three ways:
   - **It is already running:** enter a name and its port, press **Add**.
   - **HiveMind starts it:** save a file in `model_configs/user/`, for example `my_voice.json`, and press **Check files**. That adds it, or says what is wrong with it. Write paths with `/`. The program can only be set in the file, so that nobody can start one on your PC through the page.

     ```json
     {
       "model": "my-voice:custom",
       "server_bin": "C:/engines/my_voice_server.exe",
       "gguf": "D:/models/my_voice_model.gguf",
       "num_ctx": 32768,
       "capabilities": {"tool_call": true, "realtime": true}
     }
     ```

     HiveMind starts the program with `--model <gguf> --host 127.0.0.1 --port <port> --ctx-size <n> --serve` and waits until `GET /health` answers with 200. More arguments go into `"server_extra_args": ["--name", "value"]`. For a program with other arguments write the whole command into `"server_args"` ([how](guide.md#another-engine)), or start it yourself and add it by its port.

   - **A model that runs with the llama.cpp of HiveMind** needs no file: *Model Profiles → `talk: on`* (needs a build with `/v1/realtime`).
3. Click the microphone in the chat, in the modes Auto and Chat, and wait until it pulses. Loading a model can take a minute: the chat counts the seconds, **Esc** or Stop cancels. Then just talk. Click it again to end. Use a headset, or the voice interrupts itself. **Esc** silences the voice, and typed text goes into the conversation too.

With **Speech to text** on as well, a right click on the microphone swaps between talking and dictating (or sending the recording, with *Direct audio to model*). **Remove** deletes the file of an own engine; the program and the model stay on your disk.

After the conversation, typed messages go to the Direct model again. If your graphics card has room for one model only, choose the engine as the Direct model too, otherwise each change between talking and typing loads a model.

While a conversation is open it counts as a run: other runs and automations wait. The engine gets the instructions, the tools and the end of the chat once at the start, so a change to them works from the next conversation. In all other modes the microphone dictates as before.
