# Release 1.7.4

Generic custom voice engine support (OpenAI-compatible external HTTP TTS/STT
servers, Active Audio Model Slots, and direct `input_audio` chat), clean
pure-decode vs. end-to-end speed metrics with historical telemetry backfill,
generic custom-engine CLI flag probing, and multi-phase deep audit hardening
across Linux/Windows installers, concurrency, and lifecycle tests.

No settings are reset and no existing model has to be re-downloaded. Upgrade
with `update.bat` (Windows) or `./update.sh` (Linux).

## Custom Voice Engines & Direct Audio-In

- **Custom OpenAI-compatible HTTP TTS & STT (`core/tts_engine.py`, `core/stt_engine.py`, `routers/voice.py`, `settings_defaults.py`, `docs/voice_setup.md`):**
  - Added `custom_http` backends for both TTS (`POST /v1/audio/speech` with `response_format="wav"`, configurable `tts_custom_url`, `tts_custom_model`, `tts_custom_voice`, and optional `HIVEMIND_CUSTOM_TTS_API_KEY`) and STT (`POST /v1/audio/transcriptions` via standard OpenAI `multipart/form-data`, configurable `stt_custom_url`, `stt_custom_model`, and optional `HIVEMIND_CUSTOM_STT_API_KEY`). Works out of the box with servers such as Kokoro-FastAPI, OpenedAI-Speech, Chatterbox, Piper HTTP, Speaches / faster-whisper-server, and whisper.cpp server.
- **Generic Active Audio Model Slot (`audio_slot`) & Direct `input_audio` (`backend/llama_slots.py`, `backend/llama_server_manager.py`, `backend/llama_client.py`, `core/direct_runner.py`, `core/tool_loop.py`, `context/chat_util.py`, `utils/token.py`):**
  - Added generic `/props -> modalities.audio` (`ModelSlot.audio_active`) and `capabilities.audio` discovery (`LlamaServerManager.find_audio_slot()`), dynamic profile-defined `tts_voices`, cold-start auto-load of a configured audio-capable direct model, and automatic per-chunk TTS language detection (DE/FR/ES/EN) while respecting explicit overrides.
  - Added direct `input_audio` attachment support on `POST /stream` -> `/v1/chat/completions` (alongside `image_url` + text), with language-neutral audio-turn prompting, `ToolLoop` `audio_active` safety guarding + multi-round audio stripping, and `estimate_ctx_tokens()` audio token accounting.
- **Read-Aloud, Microphone Conditioning & Push-to-Talk UX (`static/js/voice.js`, `static/js/stream_transport.js`, `index.html`):**
  - Raised Read-Aloud and per-message speaker caps from 600 to 3,600 characters (matching `tts_audio.MAX_TOTAL_CHARS`), switched chunking to strict sentence boundaries (no mid-sentence comma splits), and skipped throwaway `"Ready."` warmups for `audio_slot`/`custom_http`.
  - Enabled browser `echoCancellation` / `noiseSuppression` / `autoGainControl` with leading/trailing silence trimming and gentle peak normalization in `_voiceBlobToWav16k()`.
  - Added right-click `#mic-btn` live mode switching between **STT** and **Direct Audio (`input_audio`)**, with automatic send on recording stop when the text box is empty.

## Pure-Decode vs. End-to-End Speed Metrics & Historical Backfill

- **Clean decode vs. end-to-end timing (`core/llm_transport.py`, `core/agentic_tool_loop.py`, `hive_functions/planner.py`, `core/direct_runner.py`, `core/chat_run.py`, `infra/phase_timer.py`, `infra/token_stats.py`, `static/js/stream_handlers.js`, `static/js/panels_token_stats.js`, `static/js/chats_history.js`):**
  - Separated pure decode time (`gen_ms`/`gen_s` from `timings.predicted_ms` / first-token delta) from end-to-end request time (`e2e_ms` including prefill and vision encoding) across live run badges, persisted chat history, and long-term model speed stats.
  - Added `resolve_call_timings()` pure-decode vs. prefill separation across `ToolLoop` / `iter_tool_loop_post` (stream + non-stream, live `decode_live`, per-round `usage_meta`, weighted multi-round `decode_tps`, and accurate `requests`), context compression (`context/compression.py`, `core/duo_compress_cycle.py`), `direct_tools` / `_direct_websearch_tool_round` / `tool_agent`, and `pre_explore`, fixed `phases["direct"]` heuristic inflation in `core/chat_run.py` and `infra/token_stats.py` (`aggregate_by_mode`), and made frontend `tps_kind` (`decode` vs. `wall`) and request counts honest.
  - Extended `deploy/backfill_speeds.py` to backfill exact `phases_gen_ms` and `phases_e2e_ms` from `logs/telemetry/*.jsonl` onto historical runs.

## Custom Engine Flag Probing & Deep Audit Hardening

- **Generic Custom Engine CLI Flag Probing (`backend/custom_engine.py`):**
  - Added cached `--help` flag probing and per-profile overrides (`server_pass_parallel`, `server_pass_no_mmproj`) so custom inference servers without llama.cpp-specific flags launch cleanly without hardcoding.
- **5-Phase Deep Audit & Linux Parity Hardening (`backend/`, `core/`, `tools/`, `deploy/`, `hivemind_gateway/`, `infra/`, `tests/`):**
  - Hardened Linux custom installation paths, POSIX process/signal handling, browser executor / gateway / duo compression / voice engine lifecycles, and pure LF line endings across all shell scripts and systemd units.
  - Added standalone regression suites (`tests/test_custom_voice_engines.py`, `tests/test_perf_metrics_accuracy.py`, `tests/test_deep_audit_fixes.py`, `tests/test_backfill_speeds.py`, `tests/test_gateway_run_lifecycle.py`, `tests/test_duo_compress_failure_paths.py`, `tests/test_browser_executor_lifecycle.py`, `tests/test_voice_engine_lifecycle.py`, `tests/test_qwen4_hip_integration.py`) — 472/472 suites passing.
