# Release 1.8.3

This is a focused polish release: Quick Start and chat controls are clearer, an unanswered destructive gate can no longer hang forever, the Telegram gateway recovers from stale locks, and Qwen4 coding uses its official Thinking/Non-Thinking sampling profiles.

## Quick Start & Chat

- **Keep It Loaded covers Direct too:** the "After a Run (Agent & Direct)" choice now controls both the Coder slot and the Direct model pin. Keep It Loaded keeps the Coder slot warm and pins Direct after its reply; Unload releases both. The auto-saved Quick Start preset stores both values.
- **Chat is the recommended start:** first-run Quick Start now recommends and preselects Chat. Auto and Code remain one click away in the same row and in the top bar; reopening Quick Start later keeps your saved mode.
- **Clearer cards:** ask_user and destructive-gate cards use normal-case text and plain reasons, and mirrored Telegram cards are cleaner. The WS badge is gone, and the copy footer stays left-aligned and hides while streaming.
- **Steadier scrolling:** chat keeps following new content, code-panel tabs scroll with the mouse wheel and the close button stays reachable, and thinking blocks take over the wheel only when you deliberately point at them.
- **Fewer idle writes:** the engine heartbeat writes on activity changes and every 30 seconds during a run, and only every 15 minutes while idle (about 99% fewer idle writes).

## Context & Coding Budget

- **Stable tool budgets after context masking:** masking, emergency eviction and LLM compression now rebase the token calibration to the post-shrink estimate. The next code round keeps a usable output and thinking budget instead of collapsing to 512 tokens / 1 thinking token, so larger edits are not cut off.
- **Visible context masking:** mask-first now shows a green "Context masked..." cut divider in the chat, and emergency eviction an amber one, matching the normal compression indicator. A context drop is now visible instead of only changing the context meter.

## Safety & Gateway

- **Destructive gate timeout:** the new `duo_destructive_gate_timeout_s` setting caps how long an unanswered destructive-gate card waits (0 keeps the legacy pause timeout; `HIVEMIND_DESTRUCTIVE_GATE_TIMEOUT_S` overrides it). The gate remains fail-closed.
- **Telegram gateway stale locks:** when Windows denies deleting an old gateway lock, the stale file is moved aside and a fresh lock is taken. Startup errors now distinguish a live instance from a concurrent start.

## Qwen4 & Model Setup

- **Correct Thinking/Non-Thinking coder sampling:** Code/Duo thinking rounds use `sampling_thinking_code`, non-thinking rounds use `sampling_text`, and the presence penalty is resolved per mode. Qwen4 therefore runs its official profiles: Thinking T=1.0, top_p=0.95, presence=0.0; Non-Thinking T=0.7, top_p=0.80, presence=1.5.
- **Adding Qwen4 models:** the add-model helper detects Qwen4 and seeds the official sampling block instead of generic 0.6 defaults.
- **Update-safe custom profiles:** shipped Qwen4 base profiles are correct, and custom `model_configs/user` profiles are excluded from the release zip and preserved by the updater and the Linux installer.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Settings, presets, custom model profiles, and downloaded models stay as they are.
