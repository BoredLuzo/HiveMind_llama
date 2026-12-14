# Release 1.8.0

Chat history now carries over to the next prompt in both modes, thinking stays readable and under control, code in the chat has a head and a Copy button, and fast models no longer outrun the chat.

## Chat history

- **History per mode.** Tools & Optionals has a Chat history row for Direct and one for Agentic: off, auto (Direct 35 %, Agentic 10 % of the model's context) or a share you set. The first prompt stays in as an anchor, then the newest turns.
- **Agentic runs remember earlier prompts.** They arrive as a dated block marked as earlier instructions, so an old "start with step 0" is not started over, and the block survives every compression.
- **Direct chat summarizes what no longer fits** instead of losing the beginning of a long chat. A message too large for the context drops earlier turns first, then is shortened in the middle, with a note.

## Thinking

- **Thinking blocks setting.** Open while the model thinks (default), always open, or always closed. A block you open or close by hand keeps that state; the planner's block follows it too. The Quick Start asks for it.
- **Thinking loops are stopped while they run**, also when the model says the same things in changing words, and also in Chinese and Japanese.
- **Compression counts thinking.** A step that thought for 120k tokens no longer looks like a few hundred; a full compression drops looping thinking and cuts long thinking to its last part.
- **Custom thinking effort** gets as much time as the nearest level, and a wrong input brings back the value in effect.

## Chat and saved chats

- **Code blocks** have a head with the language and a Copy button, also in saved chats; code in a known language is colored like in the code panel. Prompts and full answers have a Copy button too, and scrolling up shows a floating **↓ Latest** button.
- **Fast streaming.** Answers at 150 tokens per second or more keep up with the stream, finished paragraphs stay put and can be selected.
- **Saved chats** keep each prompt's time, the agent's thinking block, the "files changed" card and working clicks after a reload.
- **Scrolling** stays with the chat when a thinking block or tool output slides under the mouse.
- **Formatting.** Code in backticks stays as written, and a code block still being written shows as code.

## Code Duo

- **Pre-explore timeout.** When the explore runs out of time, the partitions it finished are kept, with parallel workers and with one model. Before, the coder started with no explore context.
- **Background servers** that print a crash are reported as ended, a running server answers at once, and PowerShell mode gets the PowerShell form of a command.
- **Coder instructions** no longer disagree about editing pre-explored files without reading them.
- **Telemetry** lists each tool round's calls, without file contents.

## Speed

- **Faster local requests.** Requests to a local engine skip loading the system certificates (about 0.3 s each).
- **Fewer repeated probes.** Python lookup, sandbox settings, VRAM probes, `llama-server --help` and the llama.cpp architecture check are cached.
- **LSP before cold `pyright`.** Writes and edits query the warm LSP server first and only fall back to cold `pyright` when LSP did not handle the file.
- **Better KV-cache reuse.** Pre-explore workers reuse their prompt cache across tool rounds, Direct chat keeps `messages[0]` stable across turns, and observation masking frees headroom below the compression threshold.

## Telegram

- Short phone runs arrive once, runs after a broken stream are still delivered, refused auto-answers are sent again, and stopping the gateway stops its mirror step.

## Install and start

- **Quick Start** asks about unloading the coder's model, git checkpoints and Windows notifications.
- **Voice setup (Windows)** installs missing voice dependencies and goes on after a failed speech-to-text download, as on Linux.
- **Linux** `update.sh` keeps its folder after the `sudo` restart; `check_optionals.sh` repairs Playwright Chromium and retries the decider install.
- **llama.cpp** in a `bin/` or `build/bin/` folder shows its build number; a missing custom engine is named before the load.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Settings and downloaded models stay as they are.
