# Release 1.7.9

Auto mode sends requests to the right place, failed runs say why and what to do next, new models work without a HiveMind update, and phone and PC share one chat.

## Auto mode

- **Build requests reach Code, questions reach Chat.** Clear cases are decided by rules (also in German), the judge decides the rest with thinking off. Measured on 96 beginner prompts: about 44 right before, 92 with LFM3 1.7B, 96 with Qwen3.5 4B.
- **The CPU decider switches itself on.** The new default `auto` uses the routing decider when it is installed and loads nothing extra when it is not.
- **Your mode stays your mode.** Learned routing only acts in Auto, and switching the mode during a run applies to the next message instead of stopping the run.

## Code Duo

- **No more finishing too early.** A run that changed nothing is asked once whether the request needs a change. Questions, checks and git work still end cleanly. In chunked runs each chunk is judged by its own work.
- **Read-only audits run through.** The explore limit is gone. Real repetition is still caught by the loop detection.
- **Better final answers.** A run always ends with a real answer, not with "calling task_complete" or a status block.
- **Background servers.** `npm run dev` and commands that end with `&` run in the background, and the same command again returns the running server.

## Errors and models

- **One reason, one next step.** A failed run names the problem (no model, missing file, llama.cpp too old) in chat, code mode, Telegram and the API.
- **New models without an update.** HiveMind checks the model's architecture against the installed llama.cpp and asks it which thinking levels the template takes.
- **Thinking effort** takes any value from 0.01 to 0.99.

## Telegram

- **Phone and PC share one chat.** Messages sent during a run go into that run, and a run that did not finish has a Continue button.
- **No lost results.** A result is saved first and sent once Telegram is reachable again, also after the PC went to sleep.

## Install and start

- **Port check.** Another program on the HiveMind port is no longer taken for HiveMind. The start moves to the next free port and names the program. `server_port` and `HIVEMIND_PORT` still set a fixed port.
- **Optional components repair themselves.** A component you had before that is now incomplete, for example the decider after a rebuilt `.venv`, is reinstalled by the updater without a question.
- **Hardened Windows.** The installer no longer skips the model setup, the shortcut and the Telegram setup when `NoDefaultCurrentDirectoryInExePath` is set.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Settings and downloaded models stay as they are. If you had the routing decider installed and its package went missing, the updater installs it again.
