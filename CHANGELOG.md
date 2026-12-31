## [1.9.0] - 2026-12-31

### Added
- **Duplex: talk with your own voice engine.** An engine that offers `/v1/realtime` (OpenAI Realtime API) can hold a spoken conversation in the mode Chat: the microphone stays open, talking into the voice silences it, tools work, and everything is written into the chat. Code, links and tables are shown there instead of being spoken. It has its own switch and its own engine under *Configs → Voice → Duplex* (`duplex_enabled`, `duplex_model`), off by default. A running engine is added there by name and port. Guide: `docs/voice_setup.md`. Needs the Python package `websockets`.
- **Stop after the plan** (*Planner → Stop after the plan*, `duo_plan_approval`, off by default): you see the plan before the coder starts, in the browser and on the phone. Give the go, or write what should change and the planner plans again. Without a go nothing is changed. Automations do not stop.
- **Go back in a chat:** a button on each of your messages asks for confirmation, cuts the chat before it and puts its text back into the input. On request the files that the later runs changed are as they were before, in any folder, with or without git. A file that someone else changed since, or between two runs, is named and stays. What shell commands or a Duplex conversation changed is not taken back.
- **An own engine is one file.** A profile in `model_configs/user/` can name its model file (`"gguf"`), so an entry in `models.json` is no longer needed. *Rescan GGUFs* adds it and says what is wrong with it, deleting the file removes it.
- **Other engines are easier to connect.** `"server_args"` in the file of an engine is its whole command, so that a program does not need to know the arguments of llama.cpp. An engine that says `"loaded": true` or `"healthy"` instead of `"status": "ok"` counts as started, and every request names its model. llama.cpp stays the engine of HiveMind. Guide: *Another engine*, with examples for Strata and Basalt.
- **Swift Qwen4 35B-A3B in the model downloader** (`qwen4:35b-a3b-swift`): a finetune that thinks shorter, with the same size and needs as the normal Qwen4, which stays. Whoever has one of the two does not download the 21.8 GB n-gram table again.

### Changed
- **The browser tool opens pages on the internet only when you allow it** (*Tools & Optionals → Browser: internet pages*, `browser_internet_enabled`, off by default). It could be used to search the web although web search was off. Local dev servers and files of the workspace work as before, and local pages may still load libraries and fonts. It is no lock for the internet: the shell can still go online.
- **The Voice card has two parts, "Built in" and "Duplex".** Settings that are rarely needed are folded, the lists keep built-in models and your own engines apart, and the hint names the default of the machine instead of the chosen model.
- **Redesigned composer bar, Quick Start, and Configs layout.** Mode (`Chat`, `Agentic Coding`, `Code · Critic Duo`, `Pipeline`), unified Workspace selector (known projects, Isolated Temp, per-entry delete, and Chat access mode), and Thinking Effort sit in a compact bar below the input. Quick Start can point at an existing GGUF folder (`models_dir`) and scan it live, auto-pick Chat and Code models for the detected GPU VRAM, and set up workspace access, chunking, browser access, and Duplex in one flow. Configs cards collapse by group, `Soul & Stats` keeps evolution settings together, `Ctrl+K` searches every UI card and engine setting key, chunked runs render inline subtask progress and per-subtask metrics that persist across reloads, and all visible UI text is English.
- **Model Profiles badge and GGUF scan filtering.** Model Profiles mark `"shipped"` only for GGUFs from the HiveMind installer catalog (custom/merged local GGUFs still inherit family tuning as `"gguf_auto"`), raw LoRA/control-vector adapter GGUFs (`general.type == "adapter"`) are excluded from the base model list, and dormant user overrides without an installed GGUF no longer raise rescan errors.
- **Offline-safe web search and fetch.** When local SearXNG/Docker is unreachable, `web_search` and `web_fetch` are withheld instead of making external HTTP requests.
- **No prompt-path workspace hijacking.** Windows/POSIX paths mentioned inside a prompt no longer override the active workspace; `workspace_force_ui` now switches strictly between the pinned UI workspace and the chat's own workspace.
- **Longer timeout for downloads and fetches in `run_bash`.** Fetch, download, clone, and package-sync commands receive `duo_run_bash_build_timeout_s` (default 600s) instead of 90s, and `run_bash` accepts an optional `timeout` argument (10–3600s).
- **Duplex keeps more chat context.** Spoken conversations scale chat history up to 6,000 tokens with the opening prompt anchored and an omission marker when older turns are skipped.

### Fixed
- **A resumed run in parts never starts over with finished ones.** When a file of the run had changed in the meantime, by hand or by the part that was cut off, the saved state was dropped without a word: a new plan, and part 1 again. Now it goes on with the first open part, and you and the coder are told which files changed. After a second stop the parts from before the first one stay in the list as well.
- **After a pre-exploration the coder is no longer told to plan again.** A step counter compared every tool call with the plan and took harmless ones, such as running the program, for leaving it. It is gone, together with the check for open steps in *Until Finished* (which ran after a pre-exploration, or in the rare case of a numbered `file:` list in the planner's thinking). The plan, the parts, the tests at the end and the guard against loops stay.
- **An explorer that tries to write or run something is told that it only reads.** Nothing was ever written, but the answer was "ok".
- **A mistake in a file of `model_configs/user/` stays with that file.** A wrong value, such as a list instead of an object or a port that is no number, is named by *Rescan GGUFs* and the file is left out. Files saved with a byte order mark work, and two files for one model are named. A file that cannot be read is no longer written over by a save, and on Linux an engine without the right to run is named with the command that helps.
- **The closing text of a run in several parts is about the whole run.** The last part spoke only of itself and could end with "no changes needed" although an earlier part had changed files.
- **A redirect no longer leads the browser tool to a blocked address,** such as the private network or HiveMind itself. The guard saw only the first address. Now every step is checked before anything is sent, also in frames, workers and scripts of a page, and a WebSocket cannot open such an address either. A link that is blocked says why, the open page stays.
- **"Do not modify the tests" no longer takes the coder's writing tools away.** Any "do not modify" or "read-only" in a task did that, unless one of ten verbs stood next to it. Now only a request that means everything ("do not modify anything", "read-only please", "no edits") does.
- **The coder can read a file again when its content is no longer in front of it:** in the next part of a run, after the same prompt was sent once more, and after a compression. It was told that the content was in its context and had to guess.
- **Critic without chunking: a rejection leads to a second round instead of an endless loop.** The coder now gets what the reviewer said, *Iterations* is the limit, and a result that was rejected to the end is not called completed. A short answer that needs no review ends the run instead of starting a round with made-up criticism.
- **Critic with chunking: *Iterations* is the limit for each part.** A part could be rejected again and again until the time limit, with *Until Finished* for up to 24 hours. Now the run stops with the reason and can be resumed.
- **Critic with chunking: a part is committed after its tests, not before.** Code with red tests was in the history already. A part that is done also counts as done when the tests for each part are off.
- **Critic: a changed text or image file needs no green test,** as in agentic runs. In both, a readme changed after the tests no longer asks for them once more.
- **Critic: a short first answer is no longer approved unseen while the test for its change is missing.**
- **An agentic run does its task once, with all its tool rounds.** A fresh install went through the whole task twice, with a few rounds each. *Iterations* counts for Critic and Pipeline only.
- **Stop also ends the repair helper,** which could go on for up to 15 minutes.
- **A stopped run without parts remembers its task.** The next run was told to go on with "None".
- **A run without a round limit keeps it after a new plan;** the extra rounds had set it to 64.
- **Chunking is no longer offered while the planner is off.** The row was there after every page load and went away only when the planner was switched.
- **Settings are saved again after quick changes.** Three changes within a moment, while the server was slow to answer, left the page in a state in which it saved no setting at all until it was reloaded.
- **"Speech to text": the chosen model stays chosen.** The list jumped back to the old model, Download could fetch the wrong one, and "(not installed)" stayed after a download. Threads and the longest recording are shown as you saved them.
- **A lost connection no longer ends a coder run in the middle of an answer.** When the engine broke off after its first word, the run was over. The round is now asked again, up to three times, as it was before the first word.
- **Stop while the coder writes is saved like any other end:** the plan, the changed files and the reason. The next message started from nothing before. In a run in parts the stopped part is not committed and comes first next time.
- **Stop works at once in Direct,** also while the model still reads a long prompt, and the text that was already there stays in the chat for the next message. *New chat* during an answer now ends it the same way instead of dropping the text.
- **A steer is not lost** when the run ends before the model reads it: it becomes the next message.
- **A preset brings its own planner thinking.** After a preset with chunking the page kept the switch of that one until a reload, and runs used it. The recording limit in the Voice card stayed old as well.
- **A role without a model says so.** Its card showed the first model of the list, but a run ended with "No model is selected", and saving a preset stored a model nobody had chosen.
- **The workspace field shows the folder the next run works in.** With *Force UI Workspace* on it showed the folder of the open chat while the run wrote to the set one. *Retry in new chat* stays in the project of the chat when the switch is off, and a resumed run tests in the folder it writes to.
- **A run whose tests are red no longer ends as "completed".** The end says that the tests are not green and how many fail, in the browser, in the notification and on the phone.
- **`pytest | tail` is red when pytest is red,** also before `head`, `grep` and others. `run_bash` reported the result of the last command, which mostly works, so failed tests counted as passed.
- **`run_tests` goes by the exit code.** A green run with a test called "locks after 3 failed logins" was reported as red.
- **After a compression the coder still knows what it found out.** With one slot, the normal case, only the task and the file names were left. Now its own notes, a command that still fails and running background processes stay, also after the second time.
- **Long Direct chats get their summary again.** The request for it was larger than the context, failed every time, and the model saw only the first six questions.
- **A tool call with a crooked path is not run twice.** It ran, but was taken out of the history as "never executed", so the model called it again.
- **With Pre-Explore the coder learns that the tests of the first part are red.** The repair started with the files as they were before the run and without a word about the tests.
- **Source code is not locked because of its name.** Files such as `src/sessions/login.ts`, `credentials.py` and `.env.example` could not be read, their folder could not be searched, and the search left them out without a word. Chats, keys and passwords stay locked.
- **A deleted chat stays deleted,** also while it still answers or talks. It was saved again a moment later. When deleting fails, the page says so.
- **Duplex: a conversation can always be ended.** After a switch to Agentic the microphone button was gone while the conversation went on.
- **Model Defaults: "automatic" is saved.** A field that was set back kept its old value.
- **The Diff button of the Git panel shows every change since the last commit.** Staged changes and new files were missing, and it said "no uncommitted changes".
- **Windows: the shell keeps `/tmp/...` in texts.** A search for it found nothing, and a Dockerfile or `.env` written by the shell got the temp folder of the PC. `mkdir` and `touch` with `{a,b}`, `$VAR` or a comment are left to Git Bash; they made folders with these names.
- **The agent mode of `/v1/chat/completions` takes an answer as the answer.** It asked for a tool up to three times more and could lose the answer.
- **Going back in a chat waits while another chat works,** because both could change the same files.
- **The planner keeps every "<".** It dropped the sign wherever a piece of the answer began with it: `<table><th>` became `table>th>`, and the coder worked with that.
- **A long run with a small context no longer reads the same file again and again.** The summary threw away what the coder had just read, so it read it once more, without an end. What it did last now always stays.
- **A message or a change made while the page starts counts.** The message went out in Auto without your settings, a mode chosen in the first moment jumped back, and with no model loaded the settings took up to 27 seconds.
- **Auto-push pushes.** With auto-commit on, the parts of a run were committed on the way, the commit at the end found nothing left, and so nothing was ever pushed. A stopped run is still not pushed.
- **Tests that wait for a key no longer run into the time limit.** With HiveMind in a console window, runners such as Vitest saw a keyboard and stayed open.
- **Reading aloud can be stopped:** with a click on the speaker of the answer, with Escape, or by sending the next message. The click started it again from the beginning.
- **An album sent to the phone bot is one question.** Each photo started a run of its own, and only one of them had the caption.
- **A page from before a restart cannot put old settings back.** The count that tells old pages from new ones started at zero with HiveMind.
- **Model Defaults change a model that has its own file in `model_configs/user/`.** They were saved in the shipped file, which the own one covers.
- **A learned override changes only what you changed.** The form always began with temperature 0.3 and 400 tokens and saved both, and a second save dropped the prompt of the first. It now shows what the role uses.
- **"Load pipeline" says which model was not loaded, and why.**
- **Auto understands more requests:** "Can you explain ..." is a question, German words such as "refaktoriere", "benenne um" and "Fehler" count, and "multiple files" asks for the planner.
- **`/v1/chat/completions` streams as OpenAI does:** the first piece names the role, the last one the reason for the end and the tokens. Some programs waited for them.
- **The map of a project knows more imports:** JavaScript and TypeScript in every form and from subfolders, C and C++, Rust and Go. Before, it was nearly blind outside of Python.
- **`get_signatures` shows the whole head of a Python function** that is written over several lines. It stopped at the first type.
- **Recent stability fixes across rewind, planner, engines, and Windows shims.** Rewind keeps all runs in long chats without a 40-run cap and pins the exact prompt timestamp even when chat autosave is off; planner timeouts report `timeout` instead of "no go" without bypassing plan approval; Stop aborts in-flight model loads immediately; custom engine `/health` accepts truthy non-dict responses; auto-commit includes all written files without a 20/50-file cap; truncated or salvaged `write_file` calls are discarded across all cut reasons; Retry and Retry in new chat carry over attached images and audio; failed voice dictations keep the recording for one-click retry; restarting Duplex right after ending waits cleanly for teardown; Windows `mkdir`/`touch` shims allow safe braced workspace paths, quoted `$`, and trailing `&` comments; broken user model JSON can be deleted from the UI; and skipped skill notes are remembered instead of being re-evaluated after every run.

## [1.8.9] - 2026-12-27

### Changed
- **`undo_last` takes back only what the tools wrote in the current round.** It used to reset the whole project to the newest checkpoint, which could be days old, and moved files away that were yours. It now works from the copies kept for each write.
- **A rejected round keeps its files.** When the reviewer rejected, failed or a test run was missing, HiveMind rolled files back and wrote over what you had typed meanwhile. The coder now gets the reasons and corrects the files.
- **Reloading the page no longer stops a run.** The chat opens again and goes on with the running answer, also when the run is paused. Closing the tab still stops a working run, about 20 seconds later.
- **`write_file` needs to know what it replaces:** it refuses when the file changed since the model read it, or when the model has seen only a part of it, and names the lines that are missing.
- **A path that does not exist is an error.** `read_file`, `get_signatures` and `search_code` opened a file with a similar name instead. They now name it as a suggestion.
- **The updater asks before it writes over a git clone.** Enter cancels, `git pull` is the usual way there.

### Fixed
- **Runs that were not finished say so:** a coder run that used up its rounds in the middle of the work ended as "completed".
- **`run_tests` reports what really happened:** it called a run green when only some of the tests ran, when a test file did not even import, or when it had started Docker because of a Dockerfile.
- **Your messages during a run survive a compression.** The newest one could be dropped before the model had seen it.
- **`edit_file` no longer changes a similar place:** when the text is only roughly right and names other values, the edit is refused.
- **Files in the old Windows encoding keep their umlauts** when the model writes them with `write_file`.
- **Checkpoints that saved nothing are not reported as saved,** for example in the middle of a merge conflict. Restoring one first copies files that git no longer tracks, such as a local `config.json`, and says where they are.
- **`git_push` ends at its time limit,** and the error no longer shows the GitHub token.
- **More git commands ask first:** `git checkout .`, `git checkout -f`, `git switch --discard-changes` and similar ones throw away uncommitted changes and ran without a question.
- **Other websites can no longer make HiveMind open paths.** A foreign page could send a request with a network path, which passes on the Windows login hash.
- **Damaged files are kept:** a broken presets, memory, soul, models or chat file counted as empty and was written over by the next save. It is now copied to `<name>.corrupt-<time>` first. A `settings.json` that is locked for a moment at the start no longer leads to default values.
- **Chats over 64 KB are saved when the tab closes,** including the answer that was just being written.
- **"Chat saved." only when it is saved.** A refused save was reported as a success; now the message says why it failed.
- **Questions about your memory delete and store nothing:** "what is in my memory" could delete entries, and short questions with "remember" or "save this" were stored instead of answered. "merk dir: ..." stores each note under its own name.
- **An example call in an answer is not run.** A text counts as a tool call only when it is nothing else and names a tool that is on.
- **Saving a model profile keeps an own engine.** One click on Save removed its program, start options and notes from the profile.
- **`setup_models` works while HiveMind is running:** the model you assigned and the models folder were lost with the next save of the settings.
- **A one-time automation is not lost** when another run is active at its time: it waits. One that was missed because the PC was asleep stays in the list as missed.
- **The end of an answer is saved** when a run ends while the page is still drawing.

## [1.8.8] - 2026-12-24

### Added
- **The coder waits for background processes:** `get_background_output` has a `wait_s` option. It answers as soon as the process ends, at the latest after 240 seconds. Stop, pause and a new message from you end the wait at once. Until now the coder guessed with `sleep`: 4.0 of 5.6 shell hours in ten days.
- **Skills of other agents:** `.claude/skills` and `.agents/skills`, in the project and in your home folder, appear in the Skills list. They stay off until you turn them on, and HiveMind never changes their files.
- **Pick a skill yourself:** write `/skill-name` in the message, or click "Use in message" in its row.
- **`/setup` in Telegram:** one card shows what the next phone run uses (mode, models, planner, context, web search, effort). Buttons change it in the same message, so you always see the current state. The planner has its own model and context, and web search can be switched for the phone alone (`/web`).
- **Telegram says when the gateway is running:** one message after every start, with the `/setup` card and its buttons. Until now a start was silent, so you could not tell from the phone whether it had worked.
- **Skills in Direct:** when Direct may read files, the model sees the skills that are on. From the temp folder these are the ones in your home folder.

### Changed
- **The model picks the skill** (`skills_model_select`, off by default): it sees every skill that is on, with its whole description instead of 200 characters and without the limit of 20. When it reads one, it also gets the folder and the files next to it, so scripts are found. A short line next to the task reminds it of the list, and a skill that is already shown in full is not read a second time.
- **Long skills are no longer cut** at 6,000 characters. The model gets the path and reads them itself.
- **`trigger_paths` of a skill** fires when the prompt names such a file, not whenever the project contains one.
- **After a compression** the model is told which skill it was working by, so that it can read it again.
- **Project notes are fewer and smarter** (`soul_skill_distillation`, off by default): the model sees what the run did, what failed first and the notes so far. It adds at most 2 notes, confirms the ones that came up again and removes the ones that are wrong now. A project keeps 12, and the coder reads all of them. Before, up to 8 notes per run piled up, a word search picked two that often did not fit, and the same lesson in other words was never recognized.
- **A skill is written from a lesson of three runs** (`soul_skill_writing`, off by default), with the report of the run as its source.
- **What a run learned is visible in the chat:** one quiet line that opens to the notes themselves, each with a button to delete it, and no line when nothing changed. A new skill comes with its switch, so you can read it and turn it on right there. A skill that a run used is named above the answer.
- **Insights are called Notes everywhere.** The tab shows them in full instead of the first 100 characters.
- **A skill's row says when it is used** and about how many tokens it costs.

### Removed
- `duo_repo_memory_top_k` and `duo_repo_memory_min_score`: there is no search left to tune. The automatic "Fix applied after ..." notes are gone, also from existing lists.

### Fixed
- **Planner off means off.** In Auto the route decision switched the planner on again for bigger tasks. On the phone `/planner off` only cleared the planner's model, there was no way to turn the planner off.
- **The phone keeps its mode after a restart.** The preset HiveMind loads at every start counted as a mode picked in the browser and dropped the one set with `/mode`.
- **A mode picked in the browser reaches every phone chat.** A chat that had started with its own `/mode` kept running in it, although the bot already showed the browser's mode.
- **`/ctx` and `/models` on the phone also count for the chat.** The context reached only the coder, and in Auto a chat answer kept the browser's model.
- **`/ctx` on the phone beats a context saved in the browser** for the coder or the model. The phone showed the new number, but Code runs kept the saved one. Without `/ctx`, `/setup` now shows the context the model really gets.
- **Chat follow-ups are read faster:** the date, tool and search notes of a message stay in the chat history exactly as they were sent. They used to be dropped with the next message, so an engine that keeps the prompt had to read the last turns again. The chat itself still shows only what you typed. After an answer that used tools, the last turn is still read again.
- **Long runs lose less time near the context limit:** old tool outputs are masked only when that frees enough room. A masking that ended just below the limit made the engine read almost the whole prompt again and was followed by the next one a few rounds later; now the context is compressed right away, with the tool outputs intact. The repeated masking could also end a run with "context cannot be reduced".
- **Long chats answer sooner:** once a chat was over its history budget, every message pushed one more old turn out, so the engine read the whole history again each time. Old turns now leave in larger steps, and a summary of them is kept for several messages.
- **Pre-explore keeps the chat's data:** saving what was explored replaced the chat's whole side file, so the results of earlier test runs and the notes on the last run were lost.
- **Your skill stays when a project brings one of the same name:** a switched-off skill of another agent in the project hid the one you had turned on.
- **One time per run:** the Windows notification showed only the coder's part (14m29s) while the chat showed the whole run (15m 14s). The notification, the header and the line under the answer now show the same time.
- **The file read last survives a compression.** It was cut to its last 8,000 characters at any context size, or lost as a whole when a notice followed it. The newest tool outputs stay whole now as long as the result fills at most half of the compression threshold.
- **The project map leaves out `.claude`, `.agents` and `.hivemind`.** It counted the files of every skill there as project files: 20 skills took 61 of 200 places, and project files were missing.
- **Skill files with a colon in the description** or a byte order mark load instead of disappearing, and `disable-model-invocation` is respected.
- **The browser keeps its page during a run.** It closed after 30 seconds without a call, a local model often thinks longer, and the next call then read an empty page as if it were the real one. It now stays open until the run ends (at most 10 minutes without a call), and on an empty page every action says to navigate first.
- **`view_image` is named wherever Direct lists its tools.** The note at the end of the chat left it out and told the model to trust only that list, so it hesitated to look at its own screenshots.
- **Telegram counts calls per message:** `×10` stood behind a single call because the count ran through the whole run. Shortened thinking no longer starts in the middle of a word.
- **Code navigation right after a start is complete:** a language server closes after 10 quiet minutes, and the first question after its restart was answered from one file: 1 reference instead of 241, a rename plan for one file of 121. References, rename and symbol search now wait until the project is read, at most 15 seconds, and say so when it takes longer.
- **Code search says what it did not search.** Files over 512 KB, everything after the first 2,000 files (1,200 for `find_references`) and a time-out used to end in "search completed, nothing found". A folder that does not exist is an error now, and a large file is searched when it is named directly.
- **Direct keeps its model for the whole run.** With tools on, the model looked unused and could be unloaded 10 minutes after it was loaded, in the middle of an answer or a long command.
- **A blocked web search says so.** When every search engine refused, the model was told that there were no results.
- **Long background output says that its beginning is gone** instead of starting in the middle of a line.
- **Presets load without a warning** about an internal marker, and the telemetry names the error code of a failed tool call.
- **`duo_compress_mode: mask_only` no longer ends a Code run with an error** when masking alone frees too little room.

## [1.8.7] - 2026-12-22

### Changed
- **Delete a skill:** every skill in the list has a "Delete skill" button. It asks first and names the file or folder that goes.
- **No model names in the header:** the chip with the models of the selected mode is gone; the Agents tab shows them.

### Fixed
- **`apply_patch` tolerates miscounted `@@` hunk headers:** unified diffs where the model miscounts hunk line counts or omits counts in `@@ ... @@` now apply cleanly when the context matches uniquely, while genuinely truncated hunks are still rejected.
- **Telegram `/ctx` no longer forces Planner on:** setting `/ctx` previously sent `duo_planner: true` on every phone run even when Planner was disabled in desktop settings. The override now only sets the Planner context target for when Planner is enabled, and the run start note omits Planner when it is disabled.
- **Telegram commands edge cases:** `/planner Off` (mixed case) now clears `planner_model`, `/ctx 0k` clears context overrides instead of storing `0`, and non-ASCII digits (such as `²`) are rejected cleanly in `/ctx` and `/chat`.
- **Settings validation & request body guards:** `wrong_type()` now rejects `None` for non-nullable defaults, non-boolean strings for boolean keys, empty/non-integer strings or booleans for integer keys, and `NaN`/`Inf` for floats; `settings.json` with `agents: null` no longer wipes other settings; `git_token: null` cannot clear a saved token; `POST /documents/extract` accepts `Content-Type: text/plain`; missing `Content-Type` with invalid JSON returns `400` instead of `500`; and `POST /context/editor` keeps its 256 KB `413` limit.
- **Skills delete hardening:** `delete_skill()` only removes a folder when it is a direct `<root>/<slug>/SKILL.md` child and not a link (fail-closed). `GET /skills` reports `is_folder` so a top-level `.hivemind/skills/SKILL.md` is no longer mislabelled as a folder in the delete confirmation.
- **Skills only from notes that come back:** a single run's note could become a skill at once, although the switch says "repeated notes". Now a note must come up at least twice, and the model may only write what follows from the note instead of guessing the rest of the project.
- **Skills thinking has room and a real end:** Low, Medium and High are now 1024, 4096 and 8192 tokens (were 512, 1536 and 4096), with a context and time limit to match. The limit also reaches llama.cpp, which ignored it: a model could think until no room was left and the answer stayed empty.
- **A tab that fell behind keeps more:** open streams keep up to 8 MB / 100,000 frames in the run journal instead of stopping at 20,000 parts, while `/run/journal` tab reload/reattach replays up to the latest 20,000 frames. When something is still lost, the note says that only the view has a gap.
- **Narrow windows (such as 150 % scaling):** the header no longer shows a scroll bar over the chat, and the side tab "Panel" no longer covers the send button (the PANEL button in the header opens it).
- **Every edit streams into the code panel:** an `edit_file` call with several changes showed only the first one and then stood still until the call was finished. All of them now appear one below the other as they are written, including when a model emits `new_text` before `old_text`.
- **Web search header chip on unreachable server:** `#h-web` now switches to offline when the status check fails with a network error.
- The run time under an answer no longer shows "8m 60s" for nine minutes.

## [1.8.6] - 2026-12-21

### Changed
- **Telegram settings without typing:** `/models` shows one button per model, and just its number as the next message works too. `/planner`, `/preset`, `/ctx` and `/chat` do the same; `/tools`, `/gate`, `/restrict`, `/decider`, `/git`, `/follow` and the `/shutdown` confirmation have buttons. Any other message after such a list starts a run as usual.
- **Telegram runs without web search when it cannot work:** if web search is on but SearXNG does not answer (Docker not running), the run gets no web tools and the start note says so. Messages with a link keep them.
- `/tools` in Telegram also knows `research` and `browser` (the level set in the browser). `/mode automap` is gone.
- **Web search status in the header:** while Websearch is on, the header says "Web: on" or "Web: offline" (SearXNG does not answer). It is checked on page load and with every message; a click checks again.
- **Compression shows its time:** when the model summarizes the older context, the status names the model, the expected time and its speed, and afterwards what it took.
- **`HIVEMIND.md` in follow-up messages:** its full text goes in with the first message of a chat; later messages now tell the model that the file exists and still applies.
- **Up to 80 compressions per run** (`duo_max_compressions`, was 40), so the limit no longer ends a long run on a medium context before the 24-hour limit does. A saved 40 moves up once; other values stay.
- **Quieter log:** the health checks while a model loads and three empty step messages are gone from `hivemind.log`; a run that was stopped or left by the browser is no longer logged as a warning.

### Fixed
- **Whole answers in a slow browser:** when a tab fell far behind a long run, parts of the answer were left out and the chat was saved with the hole. The missing parts now come from the run journal; only what the journal no longer has is reported as lost.
- **Long runs survive single connection errors:** only four failed reconnects in a row end a run. Before, they were counted over the whole run, so the fourth one within hours ended it.
- **Stop ends a running compression at once** instead of after the summary, which can take minutes.
- **Broken requests get a clear answer:** a body that is not a JSON object is refused with 400 on every route instead of an internal error. A settings value of the wrong type is refused by name, and one in a hand-edited `settings.json` falls back to its default while all other settings stay.
- **Package updates:** `lxml-html-clean` (CVE-2026-141555) and `opentelemetry-api` (CVE-2026-126360) have a lowest safe version, so every install and update brings the fixed ones.
- `/cancel` in Telegram also resets the model of the chat you are in.
- `/chat <id>` in Telegram works for ids made of digits only, and presets with special characters in the name load.

## [1.8.5] - 2026-12-21

### Fixed
- **Skills & Insights hardening:** `import_skill` rejects file symlinks, broken links, self-nesting, `.git`, secret files, oversized single files and empty paths, and rolls back if disabling fails; `load_skills` and `set_skill_flag` skip symlinks/junctions; `write_skill_md` serializes YAML safely and `/skills/write` refuses overwriting existing skills; `changes_excerpt` runs off the event loop and skips binary/oversized/unchanged files; `project_key` preserves POSIX case, strips `\\?\` and keeps `/`; `SkillDistiller._decay` isolates other projects.
- **Skills UI sync & Feature Search:** fixed the `postSettings` debounce race on `#h-skills-label`, synced `S._lastSettings` so Quick Start step 3 never resets Learning & Skills switches, synced all three Skills blocks on toggle/import/write/workspace/chat changes, expanded a collapsed sidebar on chip click, added validation/error display for Automation skills, and added missing Ctrl+K search entries & aliases for Skills, Insights, Chat history budgets, LSP wait/idle close, Thinking blocks, Pin direct, and Planner Max Tokens.
- **Switched-on tools stay in small contexts:** web search, the git tools, the subagent, image viewing and Telegram file sending now come right after the five core tools when the tool list is fitted to the context. At 8k, web search and git were dropped from the Full toolset and from Code mode although they were switched on.
- **Tools that cannot work are not offered:** with "Model may push" set to Never, `git_push` is no longer in the tool list, and the read-only Direct toolsets no longer list `get_background_output`, which needs a process they cannot start.
- **Answers leave room for the tool list:** Direct and the tool agent now count the tool descriptions when they set the answer length and when they shrink old tool results. Before, a long chat with tools could run past the end of a small context.
- **The system prompt follows the toggles:** Direct and the tool agent now name exactly the tools that are sent, and the web search and file delivery hints only appear when the model has those tools.
- **"Model may push" covers every way to write a push:** a `git push` on its own line, in brackets, behind `if`, `for`, `eval`, a redirection or `cmd /c`, or inside `bash -ec` and `powershell -exec bypass -c` was not recognized, so "Never", the approval question and the force-push ban did not apply to it. The same goes for a force flag behind `$(...)`, `-4f`, `git.cmd`, `bash -c --`, `cmd /c"..."`, `env -C`/`-S`, `iex` and here-strings; the value of `git push -o` no longer counts as force.
- **The routing decider is found after an update:** the updater stores its model in the install folder, but "auto" looked only in the Hugging Face cache, so the decider stayed off.
- **Optional parts can be picked one by one:** after an update you choose all, single parts or none. Windows now offers Underdog Woof (no login) for voice output like Linux does, and incomplete earlier installs are repaired either way. "None" and "Select" also apply to the browser tool: its Chromium (~150 MB) was downloaded regardless.
- **Model recommendations match the hardware:** after a speed test the advisor proposed a 1.7B model for the main chat; it now keeps the tested defaults. Qwen3.6 and Qwen4 are no longer labelled as fitting on GPUs that are too small for them.
- **Model setup:** a failed download is reported as an error instead of a success, Enter keeps your configured models folder on Windows, and leaving the menu after a download still assigns the models to the roles.
- **Switching the llama.cpp backend works:** `update_llama` saves the backend you pick. Before, HiveMind kept starting the old build.
- **Updater:** the backup folder carries the version it contains, a second install in a folder with a similar name no longer blocks an update, and a stuck package download no longer reports the whole update as failed.
- **Quick Start keeps Pipeline:** opening the Quick Start while Pipeline was active and saving switched the mode to Auto.
- **A saved 0 stays 0:** "Planner Max Tokens" 0 (context as the limit) showed as 8000 after a reload, and "Idle close" for language servers could not be set to 0 (never close).
- **Setting descriptions in releases:** the settings panel showed a description for only part of the settings in a release, partly with internal notes. All of them now come from the same source as `docs/settings.md`.
- **Learned notes stay in their project:** a note (insight) from one project could show up in the coder prompt of another. Notes now carry their project, are only shown, merged and turned into skills there, and the model that writes them sees the actual changes of the run (all chunks) instead of only the file names. The learning steps of a run follow each other and save right away, a note that became a skill is not turned into one again and never overwrites an existing skill, "Write skills from repeated notes" works without the other switch, and notes without a file or project fade like the rest.
- **Insights view by project:** the SOUL tab's Insights list groups the notes by project folder, the project with the newest note first, and shows the newest note first with its date (was the top 50 by score, without project).
- **Skills list:** every skill is a row with its name and switch that opens to show what it does, its trigger and its text, marked as for this project or for all projects.
- **Skills from other tools:** a skill folder with `SKILL.md` (Claude format) is read like a HiveMind skill; without HiveMind triggers its name in the prompt (as a whole word) picks it. "Import…" copies a skill file or folder into the project or into the all-projects folder, switched off. A long skill text is cut in the coder prompt, with the path to the rest.
- **One place for learning and skills:** "Soul Skill Distillation" and "Skill Writing" moved from the Soul card into the Skills block as "Learn from Code runs" and "Write skills from repeated notes" (the names Quick Start uses), next to Model picks skills and the skills model, in the Agents, SOUL and Models tabs. Peer-Ratings stays with Soul.
- **Skills model:** choose which model writes notes and skills (including "Write skill"): the same warm model from the run (default, no extra load), the coder, or a named model. In every Skills list and in Quick Start.
- **Skills thinking & reliable JSON:** new `skills_thinking` setting (`off` default, `low`, `medium`, `high`) with a low-temperature JSON sampler and `ctx=8192` for insight extraction, skill distillation and Write skill, avoiding empty `[SIDE-SKIP]` replies on thinking models.
- **Visible in-run learning before unload:** when learning is switched on, insight extraction and skill distillation now run before `done` and before the coder slot is evicted, showing persistent `[Learning]` dividers in the chat instead of disappearing afterward. Timeouts scale with `skills_thinking` (30/75/120/240s warm, +60s for an explicit model load, with matching HTTP `read_timeout`), timeouts/errors report honestly instead of "No new project insights", skill distillation stops on the first timeout/transport error, and pressing Stop cancels the running learning step promptly.
- **Quick Start: Learning & Skills:** step 3 asks whether to learn from Code runs, write skills from repeated notes and let the model pick skills.
- **Skills per automation:** an automation has its own Skills choice: Auto (added by their trigger), Off, or chosen skills only. Chosen skills are all added in full, in Code, Direct and Pipeline runs, even while switched off for chats; ones the workspace does not have stay visible in the form. A Direct automation works in its own workspace instead of the temporary chat folder.
- **Skills in the header and the Models tab:** next to the loaded preset the header shows "skills: off", the number of switched-on skills, or "skills: auto" when the model picks them; a click opens the Skills page. The Models tab has the same Skills card.
- **Skills look:** the skill list, its switches and the Import / Write buttons use HiveMind's card and button style; the SOUL tab's Skills page also has the skill settings (Model picks skills, Skill writing), kept in step with the Agents tab. The open SOUL sub-tab is framed in its colour.
- **Auto switch per skill:** besides on/off each skill has an Auto switch. Off: its keywords and files no longer add it by themselves; the model can still pick it.
- **Model picks skills (option, off by default):** like Claude, the coder sees name, description and path of every switched-on skill and reads the one it needs with `read_file`, files next to it (templates, scripts) included. `read_file` may read the all-projects skills folder `~/.hivemind/skills`; writing there stays blocked.
- **Write skill:** describe what a skill should teach and the loaded model writes it in HiveMind's format, switched off until you check and enable it.
- **Skill Writing writes only real skills:** the switch also dumped the top 20 notes as German-labelled files into the install folder that nothing read. That writer is gone, and the SOUL tab's Skills list now shows the real skills of the project with their on/off switch.
- **Chat list:** chats without a project folder showed "Default workspace" as a large centred block, and times read "2026-12-17T20:18". Both look like the other cards now.
- **Layout on medium and narrow windows:** between 961 and 1180 px width the hidden code panel took the sidebar's column, so the chat shrank to a 2 px strip and the sidebar slid under it with squeezed tabs. Below 960 px a closed code panel no longer leaves an empty row, and an open one covers the chat.
- **Token stats:** a model without judged runs shows "–" instead of a red "0% (0/0)", and the critic's share of a run is marked "Cr" (was "K").
- **A project cannot redirect the skills folder:** when `.hivemind` or `.hivemind/skills` is a link, nothing is read, imported or written there. An account without a home folder can use the file tools again.
- **Settings survive a BOM and a busy file:** `settings.json` saved by a Windows editor with a BOM was replaced by the defaults, and a file that was in use for a moment left the defaults in memory.
- **`start_mcp.bat`** passes arguments with `&` or `|` on unchanged.
- **A failed settings save says so:** the advanced settings showed "Saved" even when the server refused the change or could not be reached, or when a newer value from another tab won.
- **Clearer labels:** the Quick Start says where the mode switch is (under Mode in the Agents tab), the empty model choice reads "(no change)", and the Basic chat tools read "web search, no files". The Pipeline role names are English everywhere ("Critic" instead of "Kritiker").
- **Declining stays declining:** a note such as "ok" on a declined destructive command counted as a yes. A new question always gets its own card, and the auto-answer countdown no longer shows on destructive commands.
- **Context counting in Code mode:** after a compression the same messages were counted twice, so the next compression came too early. The measured token ratio is kept.
- **Read-only Code tasks:** the system prompt no longer names tools that a read-only run does not have.
- **Downloads:** a dropped connection is retried, the disk check only asks for the missing part of a file, and a failed CUDA runtime download on Linux is an error instead of a build that cannot start.
- **Qwen4 n-gram tables:** they are found behind linked folders, are not offered as models of their own, and are not passed twice when `--ple` is already set.
- **Gateway start:** two starts at the same moment no longer damage each other's lock file, and `stop` says so when the lock cannot be removed. Several starts on an old lock no longer end with two running bots, a lock that is in use is not taken for an old one, and `stop` waits until the gateway has ended.
- **Loading a preset** that turns off "keep the Chat model loaded" releases the model.
- **Settings without any effect are gone:** `max_concurrent_models`, `max_model_size_gb`, `prefer_smaller_models`, `allow_cpu_offload`, `warn_on_cpu_offload`, `llama_ubatch_size` (use `duo_ubatch`) and two old web search timeouts. Almost all other settings now have a description in `docs/settings.md`.
- **Installers:** pure CPU can be chosen as the backend on Windows too, paths starting with `~` work for the log and models folder of a systemd install, an empty decider folder no longer counts as installed, an invalid port is refused right away, single steps find `uv` in an older terminal, Arch gets the AMD and Intel Vulkan drivers, and moving a systemd install also moves the home folder of the service user.
- Notes from a Code run that was stopped while it was learning are saved right away.

### Changed
- **Telegram `/mode` with buttons:** a bare `/mode` shows one button per mode and marks the one phone runs use now. "Same as in the browser" (`/mode browser`) replaces the unclear `/mode off`, which still works; the card and `/status` name the browser's current mode.
- **Telegram commands in answers:** complete commands such as `/mode chat` are copied with one tap; bare commands still run on a tap.

## [1.8.4] - 2026-12-17

This follow-up makes Linux installs ask for their target folder, keeps normal
local updates sudo-free while recovering root-owned local installs, and lets
Qwen4 n-gram/PLE tables keep their original names and subfolders. It also
includes the Linux path audit fixes.

### Added
- **Linux install directory and root-owned updates:** `install.sh` now asks for the install directory for interactive local and `--systemd` installs (Enter keeps the current folder / `/opt/hivemind`); `--install-dir`, `--dir` and `HIVEMIND_INSTALL_DIR` skip the prompt, while `--optionals`, `--lsp`, `--step` and `--move-to` do not ask. Local installs and updates stay sudo-free; `update.sh` retries once with sudo when a local folder or its core update files are not writable (root-owned, or left root-owned by an earlier sudo update), and systemd keeps its service-user path.
- **Qwen4 ngram/PLE tables keep their own names:** header-based autodetection pairs auxiliary n-gram tables (for example `ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf`) with their canonical split main, hides them from the model list, counts them in Engram/size metadata, and passes them to llama.cpp via `--ple`. Canonical `...-00002-of-00002.gguf` shards remain unchanged (no `--ple`); when both Q8_0 and BF16 tables exist, BF16 wins.

### Fixed
- **Linux custom-target copy and path expansion:** `install.sh` now aborts with a clear error when copying to a custom install directory fails (`rsync`/`tar`), before any install step runs. `deploy/install_linux.sh` now expands `~/...` paths correctly in `--install-dir`/`--log-dir`/`--models-dir` instead of leaving the tilde literal.
- **systemd preflight for custom paths:** `--systemd` now warns immediately when systemd is not running and aborts before installing when the service user cannot traverse the chosen install directory, with concrete `setfacl`/`chmod` or `/opt`/`/srv` guidance instead of a late service-start failure.

## [1.8.3] - 2026-12-15

A focused polish release for Quick Start, chat scrolling, destructive-gate
safety, Telegram gateway recovery, and Qwen4 sampling.

### Added
- **Quick Start after-run choice covers Direct too:** the same Keep It Loaded / Unload choice now drives both `duo_coder_after_run` and `pin_direct_after_response`; the auto-saved Quick Start preset carries both values.
- **Destructive gate timeout:** `duo_destructive_gate_timeout_s` caps an unanswered destructive-gate card (0 = legacy pause timeout, env override `HIVEMIND_DESTRUCTIVE_GATE_TIMEOUT_S`). The gate stays fail-closed.

### Changed
- **Quick Start recommendation:** first-run setup now recommends and preselects **Chat** instead of Auto; Auto and Code stay one click away in the same row and top bar.

### Fixed
- **Visible context masking:** mask-first and emergency-eviction notices now render in the chat as the persistent cut divider (green for masking, amber for emergency eviction), so a context drop is explained just like normal compression.
- **Coder budget after context shrink:** masking, emergency eviction and LLM compression now rebase real-token calibration to the post-shrink estimate instead of zeroing it, preventing the 1.35 unknown-estimate clamp from collapsing the next round to 512 output / 1 thinking token.
- **Qwen4 coding sampling:** Code/Duo thinking rounds now select `sampling_thinking_code` and non-thinking rounds `sampling_text`, so Qwen4 runs its official Thinking (T=1.0, top_p=0.95) and Non-Thinking (T=0.7, top_p=0.80, presence_penalty=1.5) profiles with mode-aware presence penalties instead of applying the thinking profile to both.
- **Qwen4 setup/updater:** `add_model.py` now seeds the official Qwen4 sampling profiles instead of generic 0.6 defaults; shipped Qwen4 base profiles and updater/Linux-installer preservation of `model_configs/user` custom profiles were verified.
- **Telegram gateway stale locks:** a stale lock whose delete is denied is moved aside and replaced; clearer live/concurrent start errors; retired lock files are cleaned up.
- **Idle SSD writes:** `engine_heartbeat.json` is written on activity changes, every 30 s while a run is active, and only every 15 min when idle (~99 % fewer idle writes).
- **Chat and code panel:** code-panel tabs scroll with the mouse wheel (pixel/line/page deltas) and the close button stays reachable; chat keeps following while content grows, with a wider scroll gutter and a deliberate pointer handoff to thinking blocks.
- **Prompt and gate UX:** ask_user and destructive-gate cards use clear normal-case text, plain-English destructive reasons, and cleaner Telegram cards; the WS badge is gone and the copy footer is left-aligned and hidden while streaming.

## [1.8.2] - 2026-12-15

Quick Start is now a cleaner 3-step setup with live GPU VRAM detection and
automatic preset saving, alongside a broad security, reliability, and quality
pass across Git, Direct/Agentic runs, Telegram, and installers.

### Added
- **Quick Start (3 steps):** streamlined into *1. Mode & Models*, *2. Workspace & Git*, and *3. Tools, Voice & Desktop*, with Direct Chat workspace access right beside the project folder, optional Git setup collapsed by default, and clearer everyday controls.
- **Quick Start GPU VRAM detection:** `/vram/status` exposes `detected_vram_gb`, replacing the duplicate budget pill with the detected GPU VRAM, highlighting active preset chips, adding a one-click `Recommended` budget chip (~0.5 GB below GPU VRAM), and warning when the entered budget exceeds detected GPU VRAM.
- **Quick Start automatic preset saving:** saving Quick Start automatically creates a non-clobbering preset (`Default` -> `Default1` -> `Default2` ...), refreshes the Presets tab and live UI, and displays the saved preset name.

### Fixed
- **Security & Git:**
  - Shell-tokenized `run_bash` and `start_background` git push guard now catches env prefixes, wrappers (`env`, `sudo`, `command`, `xargs`, `timeout`, `nice`), global git flags, quoted force flags / `+refspec`, subshells (`bash -c`), and Telegram `/gate off`.
  - SSH/scp remote host parsing and fail-closed token scoping prevent credentials from being sent to non-matching hosts; `git_status` redacts URL credentials and filters secret paths from git show/diff.
  - `undo_last(path)` preserves pre-existing untracked files instead of deleting them; `get_last_checkpoint` checks branch ancestry.
- **Data integrity & UI sync:**
  - Stale browser DOM or chat renaming no longer overwrites concurrent phone turns in shared chats.
  - `New Chat` resets the workspace input; `set_agent` keeps the model registry in sync; protected git settings are guarded against stale UI revisions; queued settings flush before git validation/init and preflight; thinking copy icons restore on reload; Default Branch updates live state.
- **Direct & Agentic quality:**
  - Raised default agent output budgets with a one-time migration and poisoned sampling-choice scrub; fixed sticky `0.0` / `0.4` Direct temperature and dynamic agent-card sliders; clamped Direct budgets to free context.
  - Tightened memory-request shortcuts so coding prompts are not hijacked; preserved repaired tool calls in history; matched multi-read touched context by `tool_call_id`; propagated Direct stop reasons; preserved anchor assistant replies in history windows; improved Turn-1 to Turn-2 Direct KV-cache reuse.
- **Telegram, Backend & Installers:**
  - Fixed Telegram slash-guard ordering for active mirrors/approvals, full question text on mirrored ask cards, and active chat routing for `/git` and `/workspace`.
  - Added stale fetch lock detection for Woof/Whisper, `slot.audio_active` flag sync, accurate preflight VRAM checks without phantom +512 MiB buffer, hardened `install.sh --dir` guard, and `SVC_GROUP` resolution in `deploy/install_linux.sh`.

## [1.8.1] - 2026-12-14

The model can work with git and GitHub on its own when you let it, the chat
says before a run what would stop it, and saved chats can be renamed.

### Added
- **Run check in the chat:** before a run starts, the chat shows what would stop it, each with the next step: a model that is missing or cannot start, a coder context that needs more VRAM than the budget, no models installed. The run does not start and the message stays in the input. Things that only surprise (no project folder in a code run, another model used for the chat) show once as a warning and the run starts.
  - **Try anyway:** the VRAM figure is an estimate, so that card has a button that starts this one run without the VRAM check. Your setting stays as it is, and other runs keep the check.
- **Model git tools:** besides status and commit, the model can list, create and switch branches (`git_branch`), push (`git_push`) and create a GitHub repository (`git_repo`). Git tab → Model Permissions sets pushing to off, ask (default) or auto; a force push is always refused, also through `run_bash`. With Coder Toolset = Lean the model only gets status and commit.
- **GitHub errors in plain words:** a wrong or expired token, a missing `repo` scope, a fine-grained token that cannot create repositories, a rate limit, SSO and an existing repository name each say what happened and what to do. Test Connection says what the token can do. A token is only ever sent to github.com.
- **Saved chats:** a chat can be renamed in the chat head and in Saved Chats, which also show each chat's project folder. "Chat loaded" shows the full name.
- **Telegram:** the bot's command menu is filled in, a typo such as `/stauts` gets a suggestion, `/git` shows branch, remote and push setting and changes it (`/git off|ask|auto`). Push and repository cards ask on the phone too when `/gate` is off. Ask-the-user cards have Decide yourself and Skip buttons.
- **Quick Start:** a "Let the model use git" switch and a token hint for classic and fine-grained tokens. The coder toolset step has an "Off (no tools)" option.

### Changed
- **Git checkpoints** are saved as hidden refs (`refs/hivemind/checkpoints/`) and no longer add commits to your branch or move `HEAD`. Undo restores them as before. A finished run no longer squashes or pushes checkpoints.
- **Each project pushes to its own `origin`.** The Fallback Repo URL in the Git tab is only used for a folder without a remote.
- **Git tab** is grouped into Identity, Automation, Remote & Repository, Model Permissions and Manual Actions, and shows the project folder's remote.
- **Model problems** in the Quick Start and the Code panel show as a short box with the model's name, the reason and the next step.
- **Agent map** pills in the header only show in pipeline mode, where they mean something.
- **Settings search** finds the new git settings and the agent cards by role name.
- **Copy buttons:** a prompt, an answer and a thinking block show a small copy icon (two squares) while the mouse is on them; it turns into a tick for a moment after copying. Before, prompts and answers had a "Copy" label that was always there, and thinking could not be copied.

### Fixed
- **Answer budgets:** Direct gets 4096 output tokens instead of 600, the synthesizer 2048 instead of 900, the refiner 900 instead of 400. Without thinking, Direct cut every answer at about 450 words. A saved budget that is still the old default is raised once on update; one you set yourself stays. The pipeline reads the same budgets as the agent cards.
- **Code shows while it is written in Direct too:** a `write_file` or `edit_file` call in Direct chat streams its code into the chat card and the code panel while the model writes it, as in Agentic mode. Before, the code only appeared when the call was finished.
- **Reasoning before a write is formatted at once:** the text the model writes before a write or edit call becomes its Reasoning box as soon as the call's code starts, not only when the whole call has arrived. Before, it stood there as plain text for the whole write.
- **Code panel close button:** the × stays at the right edge of the code panel when many file tabs are open; before, you had to scroll the tab row to reach it.
- **Desktop shortcut after an update (Windows):** an update only refreshes a shortcut that already starts this install. Before, updating a second copy of HiveMind pointed the user's HiveMind shortcut at that copy, and the shortcut broke when the copy was deleted.
- **llama.cpp CPU build (Windows):** the download looked for the old file name and never found the CPU build; it now finds `win-cpu-x64`.
- **Routing:** a slash between two words ("pros/cons", "read/write") no longer counts as a file path.
- **Pre-explore:** tool results are sent in the format the model expects, and a model without a profile is not pushed to change its words with a presence penalty.
- **Compression with one slot:** a coder that runs alone on its server compresses without an extra model call, so its prompt cache is kept.
- **Direct chat telemetry** lists each tool round's calls, like Code Duo.
- **Latest button** stays above the input when the input grows.

## [1.8.0] - 2026-12-14

Chat history carries over to the next prompt in both modes, thinking stays
readable and under control, code in the chat has a head and a Copy button,
and fast models no longer outrun the chat.

### Added
- **Chat history per mode:** Tools & Optionals has a Chat history row for Direct and one for Agentic, each shown in its mode. Off, auto (Direct 35 %, Agentic 10 % of the running model's context) or a share you set; a warning from 70 % / 30 %. The first prompt of the chat stays in as an anchor, then the newest turns.
  - Agentic runs get the earlier prompts as a block marked with date and as earlier instructions, so an old "start with step 0" is not started over. The block stays through every compression. Before, an agentic run saw a few recent turns, and the first compression removed them.
  - Direct chat summarizes the turns that no longer fit (option "Summarize the rest"). Before, a long chat lost its beginning without a trace: only the newest 40 messages were read, and only what fit could be summarized.
- **Code blocks in the chat:** a head with the language and a Copy button (it says "Copied" for a moment), also in saved chats. Code in a known language is colored like in the code panel; other code stays plain.
- **Back to the end, copy a message:** scrolling up in a chat shows a `↓ Latest` button that jumps back to the newest message. Each prompt and each answer has a Copy button, also in saved chats.
- **Telemetry:** each tool round lists its calls: tool, path, commit message, command (cut to 150 characters), line counts, test result, ok. No file contents.
- **Thinking blocks setting:** Configs → Chat view → Thinking blocks: open while the model thinks (default), always open, or always closed. A block you open or close by hand keeps that state. The planner's thinking follows it too. The Quick Start asks for it in step 4.
- **Quick Start:** three more first-run choices. Step 2: unload the coder's model after a run or keep it loaded. Step 3: git checkpoints, with what they do and a warning when no git name and email are set. Step 4: Windows notifications, which had no switch outside the advanced settings.

### Fixed
- **Pre-explore timeout:** when parallel workers time out, the partitions they finished are kept and only the rest get a placeholder. Before, this recovery failed on an import, and the coder started with no explore context.
- **Pre-explore timeout with one model:** the sequential explore keeps the partitions it finished too, and the status names the real time budget and how many partitions were kept. Before, a timeout dropped all of them while the status said "continuing with partial context".
- **Pre-explore fallbacks are logged:** a failed workspace tree, partitioning or plan tracker writes a warning instead of falling back without a trace. A worker context written as text (for example `8k`) no longer makes every explore cache entry share one key.
- **Voice setup (Windows):** a failed speech-to-text download warns and the setup goes on, as on Linux. Before, `setup_voice.bat` stopped there.
- **Scrolling past thinking:** scrolling up through the chat, an open thinking block or a long tool output that slid under the mouse took the wheel and scrolled itself instead of the chat. Such a box now gets the wheel only when you move the mouse onto it.
- **Compression and thinking:** the size checks count the model's thinking. One step that thought for 120k tokens looked like a few hundred, so the compression put it back whole and the next prompt had 157k tokens. A full compression now drops a thinking block that loops and cuts long thinking to its last part, with the same limit as tool output. Normal rounds and the unchanged tail of a partial compression are not touched, so the cache is reused as before.
- **Thinking loops:** thinking that says the same few things in changing words ("I need to update the score. Let me check the grid first. Wait, the food is wrong.") is stopped while it runs, and the model acts. Before, only word-for-word repeats were caught. A stretch counts as a loop when it packs very small and uses very few different words; repetitive HTML, code and long reasoning do not.
- **Custom thinking effort:** a wrong input brings back the value in effect and says what the field takes, then the field looks normal again. Escape cancels the input. Before, the field stayed empty while the old number still applied.
- **Thinking blocks:** a block that ends in the answer or in a file write follows the setting and your click. So does the planner's block. Before, the planner's block opened again on every token after you closed it, and never closed by itself.
- **Scrolling past thinking:** one turn of the wheel stays with the chat while text and blocks take turns under the mouse. Before, the chat could jump back. A thinking block it passes keeps following its newest line.
- **Thinking loops** are also found in Chinese and Japanese. Before, only Latin letters counted as words. A very small thinking limit in the compression no longer keeps all of the thinking.
- **Custom thinking effort** (a number) gets as much time as the level it is closest to, for the planner and the coder. Before, a number got the normal limit, and a long-thinking run could be cut.
- **Routing decider:** "auto" checks the decider model from the settings at every step. A custom decider model could count as not installed.
- **Custom engine:** a custom engine binary that is gone is named before the load, without a second load attempt.
- **llama.cpp version:** a llama.cpp in a `bin/` or `build/bin/` folder shows its build number, and its library is also found in `../lib`.
- **Port check:** a server listening on all interfaces (`0.0.0.0`) counts as busy.
- **Background servers:** a start that prints a crash (a Python traceback, Node's `Error: …`) is reported as ended with its output, also when the exit comes seconds later under load. Before, it could count as running. In PowerShell mode a background command gets its PowerShell form (for example with `&&`). A server that already runs answers at once. A command that cannot leave its held start is ended instead of hanging.
- **Tool output:** a patch over many files shows at most one diff's worth in the chat, cut at a whole line.
- **Linux updater:** `update.sh` run without root keeps the folder it was called from after its `sudo` restart, so a relative zip path still works.
- **Telegram:**
  - A phone run shorter than one mirror tick (~5 s) no longer arrives twice.
  - A run that ends right after a broken stream is still delivered.
  - An auto-answer the engine refused is sent again. The same call asked again after an auto-answer no longer waits forever.
  - A message sent while the run starts reaches it once.
  - A document sent during a phone run is no longer passed into that run.
  - The list of tool calls stays within one Telegram message, and an unknown tool name shows as text.
  - Start in the UI reports a gateway that ends at once (kill switch, UI veto) instead of "ok".
  - Stopping the gateway also stops its running mirror step.
- **Faster local requests:** a request to a local engine or to HiveMind itself no longer loads the system certificates first. That took about 0.3 s each time (0.7 s the first time) and held up everything else in the app meanwhile. Servers behind https keep the check.
- **Failed commands:** the model gets the output of a failed or timed-out command once, not a second time in the error details.
- **Coder instructions:** the coder edits a pre-explored file without reading it only when the lines it changes are in its context word for word. Before, two rules disagreed, and an edit on lines it had not seen could miss.
- **Chat formatting:**
  - Code in backticks stays as written: `**kwargs` and `a*b*c` no longer turn bold or italic.
  - A code block that is still being written shows as code. Before, a `# comment` in it showed as a heading until the block was closed.
- **Saved chats:** after a reload, thinking blocks, tool output and tool details open and close on a click again.
- **Wording:** the models list, the planner and the explore step no longer show German words.
- **Direct chat, full context:** a message too large for the context leaves out earlier turns first, then is shortened in the middle, with a note. Before, the request failed.
- **Saved chats** keep the time each prompt was sent. Before, every save stamped all messages with the time of saving.
- **Saved chats** keep the agent's own thinking block and the "files changed" card. Both open and close after a reload, and a file in the card opens in the code panel. A tool chip from a saved chat finds its file also when the chat named it by a relative path.
- **Fast streaming:** an answer at 150 tokens per second or more no longer falls behind the stream. Before, the chat showed at most three pieces of text per frame. While an answer streams, only its last block is drawn again, so finished paragraphs stay put and text in them can be selected. A very long answer is no longer rewritten as plain text 60 times per second.
- **Code panel while closed:** a file that the model writes is no longer parsed for the panel while the panel is closed. Opening the panel shows the current state at once.
- **Spawn, probe & VRAM caches:** system Python lookup caches per `PATH`, Windows sandbox reads settings once per spawn and caches `ntdll`, live VRAM probes reuse answers for 0.4 s (cleared on slot kill), `llama-server --help` runs once on first load, and the llama.cpp architecture check scans the library via `mmap` without keeping 15–50 MB of bytes in RAM.
- **Code check after a write:** the running language server checks a written or edited file first. The slower stand-alone `pyright` runs only when the server did not check the file. Before, both ran on every edit.
- **Prompt cache:** pre-explore workers keep their prompt cache from one tool round to the next. The second prompt of a direct chat reuses the cache of the first, because the date note now sits in the prompt itself. Freeing old tool output leaves some room below the compression limit, so the cache is no longer rebuilt every round or two.
- **MiniCPM5 chat template:** `sharp_minicpm5_chat_template.jinja` now guards unprefixed `</think>` splits against code fences, preserves text after the first `</think>`, and guards `part is mapping` for content-block messages.
- **Quality net & installer parity:** 22 more runtime modules are checked by Pyright (baseline unchanged), `linux-core.yml` runs the fast static gates, `windows-full.yml` syncs `--all-extras`, `setup_voice.bat` installs missing `requirements-voice.txt` dependencies, and `check_optionals.sh` refreshes Playwright Chromium and retries failed decider installs with `--reinstall`.

## [1.7.9] - 2026-12-12

Auto mode sends requests to the right place, runs that cannot start say why
and what to do, new model generations need no version entry, starting a
server no longer blocks a run, and phone and PC share one conversation.

### Added
- **Models:** one check before every run names the problem and the next step: no model selected, file or part missing, llama.cpp missing or too old, no usable GPU build. The reason stays in the chat and also reaches Telegram and automations.
- **llama.cpp:** HiveMind compares the architecture of a model file with the ones the installed llama.cpp knows. The list of minimum builds per model family is gone, except for one Qwen4 entry.
- **Telegram:** text sent during a run goes into that run. What it does not read in time starts as the next run in the same chat.
- **Telegram:** a run that did not finish has a Continue button, and the chat keeps the changed files and last steps. `/effort` has buttons.
- **Telegram:** what the agent says while it works arrives right away. It used to wait for the end of the run.
- **Thinking effort:** a Custom field takes any value from 0.01 to 0.99, on the phone with `/effort 0.85`. The share of the context for thinking follows it exactly. Models and engines that work with numbers get the value itself, all others the nearest level they know. The menu says which of the two applies to the selected model.
- **New models without an update:** after loading a model, HiveMind asks llama.cpp which thinking levels its template takes instead of relying on known wordings. A MoE model that does not fit on the card keeps its experts in RAM even if its name says nothing about its size.
- **Quick start:** it says before the first run whether the chosen models can start, asks whether the agent should wait for your OK before it acts, and can search for models again. On a new install it suggests the Auto mode.
- **UI:** when a run works in another chat, for example one from the phone, a line above the input opens it.
- **Updater and download:** `deploy/check_engine.py` offers a llama.cpp update when an installed model needs one.

### Changed
- **`run_bash`:** commands that end with `&` and server starts like `node serve.mjs` or `npm run dev` run in the background. The model gets the first output and a handle. The same command again returns the running server instead of a second one.
- **UI:** the wait line names the running tool. "Processing context" appears only while the model works.
- **Telegram:** the phone stays in its chat until `/new` or `/chat`. It used to jump to the newest browser chat and back after an hour. A button now offers the browser chat, and after the result of a PC run the next message continues that PC chat.
- **Errors:** a failed run ends with one reason and one next step in chat, code mode, pipeline, Telegram and the API. The raw server text is in the log. The reason stays in the chat after a reload.
- **Telegram:** tool calls have clear names, share one message and show why a step failed. The model's private thinking is called Thinking, folded up and only shown with `/verbose`.
- **Telegram:** approval cards say what "always" remembers and have a "Stop asking" button.
- **Load errors:** permanent problems are tried once instead of five times. The last real error is shown instead of "(VRAM/ctx)".

### Removed
- **Explore limit:** reading many files no longer stops a run or tells the model to "implement or edit now". Audits that only read and summarize run through. Real repetition (the same call, A-B-A-B, the same file again) is still caught, with one hint ("use what you have: answer, or make the change") and then a stop.
- **Agent hints that misled the model:** "[NO PROGRESS]" counted tests and browser checks as standing still, the TODO check reported every file that mentions the word, and at 72 % context the model was told to stop reading and finish although the context gets compressed anyway.

### Fixed
- **Telegram:** the result of a run is no longer lost when the PC goes to sleep or the network drops at the end. It is saved in the chat first and sent as soon as Telegram is reachable again, and the PC stays awake two more minutes after a run.
- **Telegram:** a short network drop during a run no longer ends it on the phone with half an answer, and a question that could not be sent is sent again.
- **Telegram:** a message from while the PC was asleep gets a reply that nothing was started. It used to vanish.
- **Final answer:** a run no longer ends with only "All done, calling task_complete" or a raw status block. Without a real answer the model is asked for a summary. An answer written next to the last tool call is shown once, not twice.
- **Speed:** a text answer or a thinking loop no longer switches thinking off right away. That made the engine read the whole context again, up to 340 seconds.
- **Finishing too early:** a run that changed nothing is asked once whether the request needs a change. Small models ended after two reads or one command. A question, a check or git work then ends with the next call. The agent used to be told to make "at least one edit" and thought about inventing one.
- **Finishing too early:** calling task_complete twice in a row no longer skips the checks, and rejections count again after each new change. In chunked runs each chunk is judged by its own work: a chunk that changed nothing was asked to verify the previous chunk's edits.
- **Auto mode:** requests to build or fix something reach Code, questions reach Chat. Short requests like "Build me a snake game" used to go to Chat without any check, and the judge spent its tokens thinking and answered nothing. Now the rules decide clear cases (also in German), and the judge decides the rest with thinking off and a clearer prompt. An empty judge answer leaves the decision to the rules. Measured on 96 beginner prompts: about 44 right before, 92 with LFM3 1.7B, 96 with Qwen3.5 4B. Chat points to Code mode when it is asked for a file.
- **Routing decider:** the new default "auto" switches the CPU decider on only when it is installed (gliner2 and the model files). Without it nothing extra is loaded and the rules or the judge decide. "off", "shadow" and "on" work as before.
- **Optional components after updates:** a component that was installed before and is now incomplete (for example the decider model is still there but gliner2 is gone after a rebuilt .venv) is repaired by the updater and the installer without a question. Only components you never had are still asked. When the decider is set to "on" but cannot load, the start window says so.
- **Installer on hardened Windows:** install.bat and start_hivemind.bat now call their helper scripts with their own folder path. With `NoDefaultCurrentDirectoryInExePath` set (security policies, AI tool shells) the model setup, the desktop shortcut, the Telegram setup and the watchdog stop were skipped before.
- **Auto mode:** learned routing only changes the route in Auto. It could turn an explicit Chat into Pipeline or Code.
- **Mode switch:** changing the mode during a run no longer stops the run. The new mode applies to the next message, and the line under the mode buttons says so.
- **Start scripts:** another program on the HiveMind port is no longer taken for HiveMind. The start moves to the next free port and names the program. Only a real HiveMind is offered to be stopped, after a Y, and only when its command line is HiveMind's. `server_port` in settings.json and `HIVEMIND_PORT` still set a fixed port, and an invalid value is reported instead of breaking the start.
- **Agent hints:** two edits of one file in the same round are no longer reported as overwriting each other, and a file written in parts counts as finished once it was checked.
- **Edits:** the whole diff of a large edit arrives in the UI. It was cut after 3,000 characters in the middle of a line.
- **Thinking:** the agent stops thinking that only announces ("Go. / Writing. / Done.") and never acts. One such block had 83,000 characters.
- An answer that breaks off, an empty answer and a failed pipeline step no longer count as a completed run.
- Code mode gives up on a lost model server after about a minute, not after several, and on a context that cannot get smaller.
- **Telegram and PC in one chat:** closing the PC tab no longer stops a phone run, and the tab no longer overwrites what the phone wrote.
- **Telegram:** when the gateway cannot start, the UI shows why.
- **Telegram:** `/gate off` and the switch in the browser now work for a phone run that has already started. It kept the setting from its start and went on asking.
- The download fetches both Qwen4 files in one go and reports a half-finished model.
- A running model is no longer unloaded for one that cannot start.
- **Windows:** a stopped background command is really gone. A server could survive the stop and keep its port when it started faster than HiveMind could take hold of it.
- `server & other command` returns when the command is done, not after 90 seconds.
- Unknown stop reasons no longer look like a completed run, and `error` events are shown.
- "Who are you?" works when a role has no model, and a coder without tools finishes its run.
- Download sizes in the menu, the README and the guide match the catalog.

## [1.7.8] - 2026-12-09

Loop detection is tolerant and stop reasons are honest, Linux installs can be
moved and updated like on Windows, and prefill speed is measured correctly.

### Added
- **Linux:** `install.sh --move-to DIR` moves an install with its data, repairs the venv launchers, the desktop entry and the systemd unit. `update.sh` updates local and systemd installs.
- **Prompt:** the coder gets a description of the shell `run_bash` really starts, and `HIVEMIND.md` complete up to 15% of the context window.
- **UI:** prefill rate in the perf bar and in the run stats.

### Changed
- **Loop detection:** every repeat detector gives a hint first, starts a fresh count and stops only when the model keeps going. New output from a repeated call counts as progress.
- **Edit errors:** one hint per failed call, taken from one table. Repeated reads are judged in one place, the unused read ladder is removed.
- **Logging:** routine run steps log as INFO. Early stops log a readable `[RUN-STOP]` reason.
- **Tests:** checks that only compared the wording of Python source are removed (481 to 451 suites). Six loop suites became one behavioural suite.

### Fixed
- A vision error on the newest image no longer ends a run: the image is dropped and the request retried.
- Server errors, timeouts, aborts and a full context report their own stop reason instead of `loop_detected`.
- Prefill speed divides prompt tokens by their own timings; aborted, timed-out and failed rounds keep theirs.
- The freed-context estimate is taken after the inventory message is added.

## [1.7.7] - 2026-12-09

The coder is now told what a context compression freed: after every successful
compression it receives a `[CONTEXT FREED]` notice with the estimated
compressed/available tokens and an explicit instruction not to repeat
searches/reads whose results are already summarized.

### Fixed
- **Compression reports freed/available context to the model (`core/duo_compress_cycle.py`, `tests/test_compression_freed_notice.py`):**
  - After a successful tool-context compression the coder gets a user-role notice: `~X tokens compressed (Y% smaller: ~before -> ~after est. tokens); ~Z tokens of the ~ctx-token window are free again`, plus "do not repeat searches/reads whose results are summarized above; re-read a file only when you need its exact content to edit it".
  - Previously the compression summary header said only "previous tool calls compressed" and the `✅ Context compressed (X -> Y)` status was UI-only, so the model re-ran already-summarized searches (observed as post-compression re-search loops).
  - The notice is appended through `_append_or_merge_user_msg` (role alternation preserved) for the LLM summary, partial escalation and the rule-based fallback; a non-shrinking context or the no-bloat restore emits none.

## [1.7.6] - 2026-12-09

Preset loads no longer warm an unused judge model (LFM3 loaded and evicted the
active coder), and per-chunk tests/thinking are now strictly chunk-only: with
chunking off they are forced off on settings load, POST, preset save/apply and
in the run, so a stale saved/preset value cannot force tests while the UI
shows them off.

### Fixed
- **Preset load no longer loads an unused judge (`routers/config.py`):**
  - `load_preset_ep` warmed the judge unconditionally. With `routing_judge=off` that loaded LFM3 1.7B, evicted the active 15 GB coder, and evicted LFM again when the run started (live log: load + evict within 3 s). `preset_judge_warmup_allowed()` now requires a configured judge model, `routing_judge != off` and the `judge_prefetch_before_complexity` opt-in.
- **Per-chunk tests/thinking require chunking (`settings.py`, `settings_defaults.py`, `routers/config.py`, `server.py`, `static/js/panels_vram_models.js`):**
  - `normalize_chunk_dependents()` forces `duo_test_feedback_chunk` and `duo_thinking_per_chunk` off when `duo_chunking` is off (and forces chunking off without the planner) on settings load/defaults, POST /settings, preset save/apply and in the run's `DuoConfig`. A saved/preset `true` kept running the chunk auto-test while the UI showed the toggle off.
  - `duo_test_feedback_chunk` now defaults to off (chunking is off by default); enabling chunking does not silently enable tests. `docs/settings.md` regenerated. The chunking-off UI branch clears the chunk-test state again while render calls still never POST.
- **Regression coverage (`tests/test_preset_judge_warmup.py`, `tests/test_chunk_test_invariant.py`, `tests/test_chunk_render_no_write_pin.py`, `tests/test_preset_never_keys_apply.py`):** judge-warmup gate, chunk/planner cascade, preset save/apply normalization and the render-must-not-write anchors.

## [1.7.5] - 2026-12-09

Exact live-decode tracking in Direct, planner, and tool streams (server token
deltas, MTP/batched-chunk calibration, live rate in the UI), a Duo fix that
keeps read-only search/audit runs alive (repeated `search_code` calls no
longer end a run as `loop_detected`), and the Qwen4 installer switching to the
ISTA-DASLab GSQ-RCO build with built-in MTP.

### Fixed
- **Exact Live Decode Tracking (`core/llm_transport.py`, `core/direct_runner.py`, `hive_functions/planner.py`, `static/js/stream_transport.js`, `static/js/planner_ui.js`, `tests/test_perf_metrics_accuracy.py`):**
  - `LiveDecodeTracker` counts short single BPE pieces as one token, calibrates multi-word/MTP batches with `chars_per_token`, prefers exact cumulative `usage.completion_tokens` deltas when the engine streams them (`exact: true`), and reports live tool-argument activity under the tool name.
  - Direct runs (thinking and normal streams) and the planner emit `decode_live` events; the run summary and the planner rate pill use the live decode rate instead of wall-clock estimates, and the frontend uses the calibrated chars/token for in-flight estimates.
- **Read-Only Search Loops No Longer Abort a Run (`core/tool_executor.py`, `tests/test_search_code_loop_exempt.py`):**
  - `search_code` is exempt from the identical/periodic tool-call loop detection: a repeated identical search is read-only, cannot damage the workspace, and legitimately happens after a context rewrite or while narrowing a hunt. The call no longer enters `call_sigs` and cannot end the run as `loop_detected` (live: an audit run was killed after 16 rounds with 0 writes). `run_bash`, edits, `read_file`, `list_dir`, and `find_files` keep the hard loop stop.
- **Qwen4 Installer → ISTA-DASLab GSQ-RCO + Custom-Engine MTP (`deploy/fetch_models.py`, `model_configs/models/qwen4_35b-a3b.json`, `backend/custom_engine.py`, `backend/llama_models.py`, `tests/test_model_catalog.py`, `tests/test_qwen4_hip_integration.py`, `docs/guide.md`):**
  - `qwen4:35b-a3b` now downloads `Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS` from `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF` (15.5 GB model + 21.8 GB Q8_0 n-gram table stored as the renamed second split file + 0.9 GB BF16 projector) instead of the unsloth `UD-IQ4_XS` 2-shard build. The n-gram sidecar is marked `required` (never skipped by `--no-drafters`), keeps its resume/disk-space checks, and lands as `...-00002-of-00002.gguf` so llama.cpp finds it next to the model.
  - The shipped profile points at ISTA's BF16 projector; existing installs still resolve their F16 projector through `models.json`/the sibling scan. Custom engines now pass `--enable-mtp` (plus `--mtp-draft N` when `mtp_draft_n_max` is set) when the profile/GGUF has an MTP layer and the probed binary lists the flag; an explicit `--dflash` in `server_extra_args` suppresses it. The ISTA model carries `nextn_predict_layers=1`, so MTP auto-activates from the GGUF header.

## [1.7.4] - 2026-12-08

Generic custom voice engine support (OpenAI-compatible HTTP TTS/STT, Active
Audio Model Slots, and direct `input_audio` chat), clean pure-decode vs.
end-to-end speed metrics with historical telemetry backfill, generic custom
engine CLI flag probing, and multi-phase deep audit hardening.

### Added
- **Generic Custom Voice Engines & Direct `input_audio` (`core/tts_engine.py`, `core/stt_engine.py`, `routers/voice.py`, `backend/llama_slots.py`, `backend/llama_server_manager.py`, `backend/llama_client.py`, `core/direct_runner.py`, `core/tool_loop.py`, `context/chat_util.py`, `utils/token.py`, `settings_defaults.py`, `docs/voice_setup.md`, `index.html`, `static/js/voice.js`, `static/js/stream_transport.js`, `tests/test_custom_voice_engines.py`):**
  - Added `custom_http` TTS (`POST /v1/audio/speech`, `response_format="wav"`) and STT (`POST /v1/audio/transcriptions`, standard OpenAI `multipart/form-data`) backends with configurable URL/model/voice settings and optional `HIVEMIND_CUSTOM_TTS_API_KEY` / `HIVEMIND_CUSTOM_STT_API_KEY` bearer auth.
  - Added generic `audio_slot` discovery via `/props -> modalities.audio` and `capabilities.audio`, dynamic profile `tts_voices`, cold-start auto-load, automatic TTS language detection (DE/FR/ES/EN), and direct `input_audio` chat turns with `ToolLoop` safety guarding, multi-round audio stripping, and audio token accounting.
  - Upgraded Read-Aloud to 3,600-char sentence-boundary chunking, skipped KV-wiping warmups for `audio_slot`/`custom_http`, added mic audio conditioning + silence trimming + peak normalization, and added right-click `#mic-btn` Direct Audio push-to-talk with auto-send.
- **Pure-Decode vs. End-to-End Speed Metrics & Backfill (`core/llm_transport.py`, `core/agentic_tool_loop.py`, `hive_functions/planner.py`, `core/direct_runner.py`, `core/chat_run.py`, `infra/phase_timer.py`, `infra/token_stats.py`, `deploy/backfill_speeds.py`, `static/js/stream_handlers.js`, `static/js/panels_token_stats.js`, `static/js/chats_history.js`, `tests/test_backfill_speeds.py`):**
  - Separated pure decode time (`gen_ms`/`gen_s`) from end-to-end time (`e2e_ms`, incl. prefill/ViT) across live displays, persisted chat history, and long-term model stats, with telemetry backfill support.
- **Generic Custom Engine CLI Flag Probing (`backend/custom_engine.py`, `tests/test_qwen4_hip_integration.py`):**
  - Added cached `--help` flag probing and profile overrides (`server_pass_parallel`, `server_pass_no_mmproj`) for custom inference binaries.

### Fixed
- **Performance Metric Accuracy Audit (`core/llm_transport.py`, `core/tool_loop.py`, `core/direct_runner.py`, `core/chat_tools_route.py`, `core/chat_run.py`, `infra/token_stats.py`, `context/compression.py`, `core/duo_compress_cycle.py`, `hive_functions/pre_explore/`, `static/js/stream_transport.js`, `static/js/stream_handlers.js`, `static/js/chats_history.js`, `tests/test_perf_metrics_accuracy.py`):**
  - Added `resolve_call_timings()` to separate pure decode (`predicted_ms`) from prefill/E2E across `ToolLoop` / `iter_tool_loop_post` (with live `decode_live`, per-round `usage_meta`, weighted multi-round `decode_tps`, and accurate `requests`), context compression, `direct_tools` / Direct-WS / `tool_agent`, and `pre_explore`; fixed `phases["direct"]` heuristic inflation in `chat_run.py` and `aggregate_by_mode`; and made frontend `tps_kind` (`decode` vs. `wall`) and request counts honest.
- **5-Phase Deep Audit & Lifecycle Hardening (`backend/`, `core/`, `tools/`, `deploy/`, `hivemind_gateway/`, `infra/`, `tests/test_deep_audit_fixes.py`, `tests/test_gateway_run_lifecycle.py`, `tests/test_duo_compress_failure_paths.py`, `tests/test_browser_executor_lifecycle.py`, `tests/test_voice_engine_lifecycle.py`):**
  - Hardened Linux custom installation paths, POSIX process/signal isolation, concurrency/security checks, browser/gateway/duo/voice lifecycle error paths, and pure LF line endings across all shell scripts and systemd units.

## [1.7.3] - 2026-12-07

Linux parity and runtime hardening release fixing `setup_models.sh` CLI flags,
`llama-server` `LD_LIBRARY_PATH` probing, updater `.cache/` protection, Linux
AMD/Intel VRAM probing, headless Telegram gateway token setup, POSIX process
isolation, and Linux CI coverage.

### Fixed
- **`setup_models.sh` CLI flags & full `setup_models.bat` parity (`setup_models.sh`, `tests/test_linux_parity.py`):**
  - Replaced `--dir "$MODELS_DIR"` with `--models-dir "$MODELS_DIR"` for `deploy/fetch_models.py` and positional `"$MODELS_DIR"` for `deploy/add_model.py`, added `$1` directory override, `mkdir -p` guard, `--print-essential` / `--print-catalog`, `--only-missing`, and the `[M]`/`[P]` loop.
- **`llama-server` `LD_LIBRARY_PATH` during capability/build probing (`backend/manager_load.py`, `backend/llama_manager_utils.py`):**
  - Added `_build_llama_spawn_env(llama_bin)` in `backend/llama_manager_utils.py` and passed it to `--version`, `-v`, `--help`, and `--list-devices` probes on POSIX so Ubuntu `llama.cpp` tarballs without `RPATH` report build numbers and flags reliably.
- **Updater & Git `.cache/` protection (`deploy/updater.py`, `.gitignore`):**
  - Added `".cache"` to `APPLY_XD`, `BACKUP_XD`, and `run_prune_posix` `prot_dirs` so `./update.sh` never copies or prunes runtime caches, and ignored `/.cache/` in `.gitignore`.
- **Linux AMD/Intel VRAM probing (`deploy/fetch_models.py`):**
  - Wired `probe_linux_sysfs_vram()` into `probe_hardware()` when `nvidia-smi` returns `0.0`.
- **Gateway headless Linux keyring handling & POSIX detach (`hivemind_gateway/main.py`, `routers/gateway.py`):**
  - Caught `NoKeyringError` / `KeyringError` in `perform_token_setup()` with `HIVEMIND_TG_TOKEN` guidance; added `start_new_session=True` on POSIX in `routers/gateway.py`.
- **Installer, LSP, TTS, systemd & POSIX process hardening (`start_hivemind.sh`, `install.sh`, `deploy/install_lsp_packs.sh`, `deploy/install_linux.sh`, `deploy/check_optionals.sh`, `deploy/fetch_llamacpp.py`, `stop_llama.sh`, `infra/lsp_registry.py`, `deploy/lsp_selftest.py`, `core/tts_engine.py`, `backend/llama_start_phases.py`, `backend/llama_slots.py`, `backend/manager_health.py`, `backend/llama_preflight.py`, `backend/custom_engine.py`, `backend/llama_manager_utils.py`, `backend/llama_models.py`, `routers/vram.py`, `deploy/fetch_decider.py`, `tools/browser.py`, `tools/env_check.py`, `deploy/recommend_models.py`, `tools/scan_models.py`):**
  - Removed Windows-only `keyring`/`tzdata` from `start_hivemind.sh`'s startup import check; added `posix_extra_bin_dirs()` in `infra/lsp_registry.py` and `~/.local/bin/uvx` fallback in `core/tts_engine.py`; fixed nested Ubuntu `llama.cpp` tarball discovery (`rglob`, sibling `../lib/`, versioned `.so.*`, no 90 s Defender wait on Linux); tightened `pgrep`/`pkill` to exact `-x` across `manager_health.py`, `llama_preflight.py`, and `routers/vram.py`; added POSIX `start_new_session=True` & `LD_LIBRARY_PATH` to `custom_engine.py` and guarded `killpg` to `llama_slots.py`/`llama_preflight.py`; fixed `.desktop` icon (`static/favicon.ico`) & quote-safe `Exec=` in `install.sh`; added `npm_install_global` in `deploy/install_lsp_packs.sh`; updated `deploy/install_linux.sh` (`/usr/local/bin/uv` when root-private, `playwright install-deps chromium`, ROCm/CPU auto-detect, `--woof` + `tts_backend`); added `/proc/net/tcp` fallback + systemd hint in `stop_llama.sh`; guarded `os.name == "nt"` path checks and OS-aware hints.
- **CI coverage (`.github/workflows/linux-core.yml`, `tests/test_linux_parity.py`):**
  - Added `tests/test_linux_parity.py` and `tests/test_linux_paths.py` to `.github/workflows/linux-core.yml` and expanded regression tests.

## [1.7.2] - 2026-12-06

Full Linux installer, model downloader, self-updater, and companion script
parity with Windows, plus audit follow-up hotfixes for capability
family-fallback matching and `tool_choice="none"` guarding in the final
summary turn.

### Added
- **Full Linux CLI & installer parity (`install.sh`, `setup_models.sh`, `start_hivemind.sh`, `update.sh`, `update_llama.sh`, `stop_llama.sh`, `start_gateway.sh`, `searxng.sh`, `start_mcp.sh`, `deploy/setup_voice.sh`, `deploy/install_lsp_packs.sh`, `deploy/check_optionals.sh`, `tests/test_linux_parity.py`):**
  - Added interactive 9-step local-user Linux installer `install.sh` matching `install.bat` (`[Y/N/O/L/1-9]` menu, `uv` + Python 3.14 + `.venv` + Playwright Chromium, GPU backend selection for `cuda`/`vulkan`/`rocm`/`cpu` + VRAM/port/Auto-Fit vs. 8 GB profile, `llama.cpp`, Linux/Playwright system deps check, `.desktop` launcher, models + Routing Decider + LSP packs, SearXNG, Voice STT + Underdog Woof / Pocket TTS, Telegram gateway, plus `--systemd` delegation to `sudo deploy/install_linux.sh`).
  - Added `setup_models.sh` with 1:1 parity to `setup_models.bat` (`models_dir` prompt, live catalog preview, `[E/S/D/C/R/A]` menu, `add_model.py`, and `apply_model_defaults.py`).
  - Ported `deploy/updater.py` and `tools/update_check.py` to POSIX (`update.sh` with atomic self-swap, socket port probe, `/proc` process guard, POSIX backup/apply/prune with full user-data protection and Unix `+x` permission restore on zip extraction, and `deploy/check_optionals.sh`).
  - Added Linux companion scripts (`start_hivemind.sh`, `update_llama.sh`, `stop_llama.sh`, `start_gateway.sh`, `searxng.sh`, `start_mcp.sh`, `deploy/setup_voice.sh`, `deploy/install_lsp_packs.sh`), `--woof` support in `deploy/install_linux.sh`, `#!/usr/bin/env python3` shebangs + LF + `100755` executable git modes on CLI scripts, OS-aware hints, updated `README.md` / `docs/guide.md`, and 117 regression checks in `tests/test_linux_parity.py`.

### Fixed
- **Restrict capability family-shrink fallback to trailing size/quant segments (`routing/model_automap.py`, `tests/test_tts_and_model_wiring_fixes.py`):**
  - Limited the `get_model_capabilities` family-shrink loop to `-`/`_` boundaries with trailing size/quant/packaging tokens (`35b`, `a3b`, `0.8b`, `ud`, `q4_k_m`, etc.) and excluded bare legacy `"qwen"`, preventing semantic or prefixed model names (`qwen-qwen3:14b-iq4-nl`, `qwen-2.5-coder:7b`, `lfm2.5-thinking:1.2b`, `gemma-4-e4b-it-obliterated:custom`, `hermes-3-llama:8b`) from being shadowed before GGUF header inspection while preserving sized family lookup (`qwen4-35b-a3b`, `qwen3.5-0.8b`, `qwen3.5-9b-ud`).
- **Guard `tool_choice="none"` on non-empty `tools` in final summary turn (`core/duo_runner.py`, `tests/test_task_complete_summary.py`):**
  - `_duo_final_summary_turn` now sets `tool_choice="none"` only when `tools` is present and non-empty (and omits `tool_choice` otherwise), avoiding HTTP 400 rejections on strict OpenAI-compatible servers.

## [1.7.1] - 2026-12-05

Hotfix release: the final summary turn after `task_complete` now reuses the
KV cache instead of re-prefilling the whole conversation, the Linux installer
scripts run directly, and one regression pin that had been failing since
`v1.7.0` measures what it protects again.

### Fixed
- **Final summary turn after `task_complete` no longer re-prefills the whole run (`core/duo_runner.py`, `tests/test_task_complete_summary.py`):**
  - The tool-free summary request used to drop `tools` from the payload. The tools block is rendered into the system-prompt prefix, so that changed the prefix and gave 0 % KV-cache reuse: every completion paid a full re-prefill of the conversation before the summary appeared (live on `qwen4-35b-a3b`: 164 s and 316 s of prefill at 18.9k and 30k prompt tokens, which looked like a hung run).
  - The summary payload now stays identical to the tool rounds (`tools` kept) and forbids calls with `tool_choice: "none"` instead. Measured on `llama-server b12676`: the same request went from 0 cached tokens to 973 of 977. The custom HIP engines ignore `tool_choice`, keep the tools in the prompt, and rely on the existing "Do not call tools" instruction; a stray call is never executed.
- **Linux installer scripts run directly (`deploy/fetch_models.py`, `deploy/fetch_llamacpp.py`, `deploy/hardware_autofit.py`, `tests/test_linux_paths.py`):**
  - `deploy/fetch_models.py` and `deploy/fetch_llamacpp.py` start with a `#!/usr/bin/env python3` shebang and all three scripts carry the executable bit in git, so `./deploy/fetch_models.py` works on a fresh clone. Live on Linux: an executable copy without a shebang was run by the shell as a shell script, the `import` lines called ImageMagick's `import`, and the run aborted at the first shell syntax error.
  - The `fetch_models.py` usage text names `python deploy/fetch_models.py` with a forward slash; the backslash form does not work on Linux.
- **Regression pin `installer_download_skip` 1d measures the download block (`tests/test_installer_download_skip.py`):**
  - The pin compared the first text occurrence of `spec["mmproj_regex"]` with the main-file download call. Since `e3b517c` (shipped in `v1.7.0`) the download-plan preview names the projector above the loop, so the suite failed although the skip guard is intact: declining the main file still skips the projector download.
  - The check now requires the function-level mmproj block to sit behind that `continue`, and fails when the block is moved above the decision, removed, or replaced by the plan line. Test-only, no runtime change.

## [1.7.0] - 2026-12-04

Full Qwen4-35B-A3B & Engram/PLE support (shard-aware GGUF tensor sizing,
universal Qwen4 config inheritance, `xhigh` effort wire-mapping, and
`llama.cpp b12969+` / `b12997` pin), 5-step Quick-Start onboarding wizard,
burst-safe live decode telemetry (`decode_live` with activity label),
Zero-VRAM CPU app-window launch option (with GPU-less Playwright and no CSS
`backdrop-filter`), cached tool-free final summaries after `task_complete`,
Direct workspace selector & Auto-mode tool separation, exact `file_ops` line
counts, inner-round & outer-chunk pause/stop hardening, hardened LLM Jinja
templates, deep P1/P2 audit remediation, Performance Batch A, and 268/269
Pyright + silent-except hygiene waves.

### Added
- **Qwen4-35B-A3B support, Engram/MoE VRAM sizing, universal profile inheritance & installer catalog (`deploy/fetch_models.py`, `setup_models.bat`, `model_configs/models/qwen4.json`, `model_configs/models/qwen4_35b-a3b.json`, `model_configs/models_registry.py`, `model_configs/arch_compat.json`, `backend/gguf_meta.py`, `backend/llama_vram_table.py`, `backend/llama_start_phases.py`, `backend/manager_load.py`, `backend/llama_models.py`, `deploy/llama_build_pin.txt`, `core/model_sampling.py`, `core/duo_helpers.py`, `tests/test_qwen4_and_compression_polish.py`, `tests/test_qwen4_vram_and_engram.py`, `tests/test_model_catalog.py`):**
  - Added `qwen4:35b-a3b` (`unsloth/Qwen4-35B-A3B-GGUF`, `UD-IQ4_XS` 2-shard split GGUF + `mmproj-Qwen4-35B-A3B-F16.gguf`) to the installer/model downloader with automatic multi-shard GGUF download support (`collect_split_shards`), official Thinking (`T=1.0, top_p=0.95, top_k=20, min_p=0.0, presence_penalty=0.0, reasoning_effort=high, preserve_thinking=true`) and Non-Thinking (`T=0.7, top_p=0.80, top_k=20, presence_penalty=1.5`) defaults, native GGUF Jinja template, and `qwen4exp` KV/MoE metadata (`5760 B/tok`, `ncmoe=40`, Vision enabled).
  - Added shard-aware GGUF tensor category breakdown (`moe_experts_gb`, `engram_gb`, `non_expert_gb`, `has_engram`) so lazy Engram/PLE tables (`per_layer_token_embd.weight`) are excluded from GPU VRAM guards, MoE CPU-expert step-up scaling, and all-GPU lift calculations, while automatically enforcing `--load-mode mmap` and `--lazy-mode auto` when an Engram table is detected.
  - Added the `qwen4.json` family base profile plus alias and GGUF-architecture (`qwen4exp` / `qwen4`) fallback in `models_registry` so all detected Qwen4 models automatically inherit Qwen4's official defaults; added `binary_min_build["qwen4"] = 12969` and updated `deploy/llama_build_pin.txt` to `b12997`.
  - Extended `inspect_template_reasoning` + `clamp_reasoning_effort_for_model` with `wire_map` translation so UI `Max` sends `"xhigh"` to Qwen4's Jinja template without crashing, and disabling thinking strips `reasoning_effort` cleanly (`enable_thinking=false` -> `effort='off'`).
- **5-Step Quick-Start onboarding wizard (`index.html`, `static/js/quickstart.js`, `static/style.css`, `static/js/settings_io.js`, `static/js/core_state.js`, `static/js/panels_feature_search.js`, `install.bat`, `tests/test_duo_inner_pause_and_quickstart.py`):**
  - Guided first-run modal (Overview, Models & VRAM, Workspace & Mode, Desktop & Voice — browser mode, STT/TTS, Keep Awake, Auto-Save — and Tools & Tips), reopenable via the compact `?` header button, with interactive VRAM prompting removed from `install.bat`.
- **Burst-safe live `decode_live` rate with activity label (`core/llm_transport.py`, `core/agentic_tool_loop.py`, `static/js/core_state.js`, `static/js/stream_handlers.js`, `static/js/stream_transport.js`, `index.html`, `tests/test_metrics_and_reasoning_ui.py`, `tests/test_ui_playwright_smoke.py`):**
  - Added `LiveDecodeTracker` (2.5 s sliding BPE-chunk window emitting `decode_live` at ~2.5 Hz across `thinking`, `writing`, and all tool calls including non-gated tools), live UI display (`decode: 38.2 t/s · write_file`), smooth 2.5 s sliding client fallback, and exact per-call `usage_meta` snap.
- **Zero-VRAM CPU app-window launch toggle (`settings_defaults.py`, `docs/settings.md`, `routers/core.py`, `server.py`, `tools/browser.py`, `index.html`, `static/style.css`, `tests/test_low_vram_ui_launch.py`):**
  - Added `ui_cpu_window` Configs toggle to open HiveMind in a software-rendered Edge/Chrome `--app` window (saving ~300–500 MB VRAM), added `--disable-gpu` to Playwright browser launches, and removed CSS `backdrop-filter` rules.
- **Direct workspace mode selector (`settings_defaults.py`, `core/direct_runner.py`, `core/tool_loop.py`, `tools/runner.py`, `server.py`, `index.html`, `static/js/settings_io.js`, `static/js/stream_transport.js`, `tests/test_direct_workspace_mode.py`):**
  - Added a 3-way `Direct Workspace` selector (`Temp` | `UI Workspace` | `No Lock`, default `temp`) inside Direct Chat Tools when a file/exec tier (`research`..`full`) is active.
  - `Temp` isolates Direct runs to `default_workspace`; `UI Workspace` surfaces the Workspace input directly in Direct Tools so you can set/edit the target path without leaving Direct mode; `No Lock` disables the workspace containment check (`workspace_lock=None`) while keeping HiveMind internal files, secret files, directory junctions, and Action Approval enforced (Telegram/phone runs clamp `unlocked` to `temp`).

### Fixed
- **Filtered sampling defaults for `inkling-2-mini` (`model_configs/models/inkling-2-mini.json`, `tests/test_b12631_inkling_loop_and_qwen36.py`):**
  - Replaced unfiltered `T=1.0, top_p=1.0, min_p=0.0, top_k=0` defaults with focused filtered sampling (`temperature: 0.7` for thinking-code / `0.75` for text/thinking, `top_p: 0.95`, `min_p: 0.05`, `top_k: 40`) to improve long-thinking focus and speculative-decoding acceptance.
- **Hardened LLM Jinja chat templates (`model_configs/chat_template22.5.jinja`, `model_configs/chat_template_sharp_v22.5.0.jinja`, `model_configs/qwen3.6_chat_template.jinja`, `model_configs/sharp_minicpm5_chat_template.jinja`, `tests/test_jinja_templates.py`):**
  - Normalized all 4 templates to LF, guarded edge cases (null/empty arguments, non-dict tool calls, empty messages, thinking/reasoning blocks), and added 31 regression checks.
- **Pause/stop, per-run `_read_signatures` isolation & locked settings cache (`core/duo_runner.py`, `tools/runner.py`, `settings.py`, `tests/test_duo_inner_pause_and_quickstart.py`, `tests/test_quickfix_pause_sigs_settings.py`):**
  - Added inner-round pause/stop checks and outer-chunk pause deadline/abort handling, isolated `_read_signatures` per run via a `dict`-backed `ContextVar`, and synchronized the settings cache with a lock.
- **Cached tool-free final summary after `task_complete`, exact `file_ops` line counts & Direct No-Lock paths (`core/duo_runner.py`, `tools/handlers/misc.py`, `tools/handlers/file_ops.py`, `tools/handlers/code_intel.py`, `tools/definitions.py`, `core/direct_runner.py`, `utils/file.py`, `tests/test_task_complete_summary.py`, `tests/test_file_ops_line_counts.py`, `tests/test_direct_workspace_mode.py`):**
  - Runs a cached tool-free final summary turn after `task_complete` (and accepts flexible `task_complete` arguments), reports exact line counts in `file_ops`/`code_intel`, and uses Home cwd, PC path anchors, tilde expansion, and unlocked hints in Direct No-Lock mode.
- **Audit remediation — security, concurrency & robustness hardening (`core/llm_transport.py`, `server.py`, `backend/llama_server_manager.py`, `backend/manager_health.py`, `backend/manager_prefetch.py`, `tools/websearch.py`, `core/duo_runner.py`, `tools/runner.py`, `tests/test_audit_remediation_p2.py`):**
  - Added `close_shared_local_client()` in `core/llm_transport.py`, reordered `server.py:_shutdown()` so `_force_kill_all()` runs before `_sm.shutdown()` (preventing health probes from reopening a closed client), and added event-loop affinity + detach-before-close handling in `LlamaPrefetchMixin` and `tools/websearch.py`.
  - Removed the unconditional `_dr_invalid_tool_retries = 0` reset before tool execution in `core/duo_runner.py` so the 3-round invalid-tool loop detector is reachable again.
  - Widened `tools/runner.py:_REDACT_SECRET_RE` to mask quoted and JSON-formatted credentials (`API_KEY="..."`, `password='...'`, `{"api_key": "..."}`, quoted `Authorization: Bearer ...`), moved `_inline_check_workspace` ahead of `.exists()` in `_enforce_read_write_guards` to close the `READ_REQUIRED` path-existence oracle, and added `try/finally` cancellation cleanup in `_check_action_approval`.
- **Audit remediation — MCP dispatch, secret-path traversal, browser SSRF, TTS reaper & batch/schema fixes (`tools/definitions.py`, `infra/mcp_server.py`, `tools/handlers/git_tools.py`, `tools/browser.py`, `utils/file.py`, `tools/handlers/misc.py`, `core/subagent_lite.py`, `backend/manager_health.py`, `update_llama.bat`, `server.py`, `settings_defaults.py`, `hive_functions/hivemind_feature/ast_tools.py`, `tests/test_audit_remediation_p1.py`):**
  - Restored MCP shared dispatch for `patch_file` (aliased to `edit_file`), `write_file(mode="append")` (aliased to `write_file_append`), `edit_ast`/`replace_lines` (added to `mcp_agent`), and `git_status` (sends `include_git=True` + parses read-only `status`/`diff`/`log`/`show`/`blame` safely while stripping dangerous flags); updated MCP `model_status` to query HiveMind's `/vram/ps` first.
  - Extended `tools/browser.py:_internal_loopback_ports` with runtime `HIVEMIND_BOUND_PORT`/`HIVEMIND_PORT` and `llama-server` slot ports; hardened unlocked `is_secret_path` against lexical `..` traversal and symlinked parent directories; forwarded `workspace_dir` into `subagent_research`; cleared `slot._loading` on cancellation in `force_kill_all`; wired the periodic TTS idle-eviction reaper in `server.py`; dropped hardcoded `--latest` from `update_llama.bat` so `llama_update_channel` is respected; added `"lean"` to `duo_coder_tool_tier` choices; and enforced strict UTF-8 decoding (`EDIT_FILE_NOT_UTF8`) in `edit_ast_file`.
- **Post-wave audit fixes & Ruff `B023` closure hardening (`core/duo_runner.py`, `core/chat_run.py`, `tools/runner.py`, `deploy/fetch_decider.py`, `backend/llama_slots.py`, `backend/custom_engine.py`, `deploy/bump_version.py`, `tools/websearch.py`, `hivemind_gateway/`, `ruff.toml`):**
  - Restored Telegram media dispatch and transport `ImportError` fallback, cleared stale coder port on failed reload, guarded `Path.resolve()` `ValueError`, added `AutoExtractor` probe in `fetch_decider.py`, reset `hybrid_swa_window = 0` on slot clear, fixed `bump_version.py` under `python -OO`, fixed all 47 `B023` loop-variable closures across 8 files, and enabled `B023` in `ruff.toml` (16 active rules).
- **Replan crash, preflight re-raise & narrow bugfixes (`core/plan_tracker.py`, `core/duo/preflight.py`, `routers/git.py`, `core/pipeline_runner.py`, `tools/handlers/linting.py`, `infra/mcp_server.py`, `ruff.toml`):**
  - Fixed `PlanTracker.replace_plan()` assigning a `set` to `completed_step_ids` (`list[str]`), which crashed with `AttributeError: 'set' object has no attribute 'append'` on step completion after any replan.
  - Fixed outer `except Exception: pass` in `warm_workers_after_run` swallowing explicit cancellation/system-exit re-raises; added missing `_name` guard in `routers/git.py`, hoisted `import logging` in `core/pipeline_runner.py`, guarded `r is not None` in `tools/handlers/linting.py`, and removed dead duplicate `ValueError` in `infra/mcp_server.py`.
  - Enabled `E711`, `E712`, `E721`, `B006`, `B015`, `B018`, `B025`, and `B033` in `ruff.toml` (ignoring only intentional benchmark fixtures in `bench/tasks/**` and `bench/tasks_polyglot/**`).
- **Until-finished completion governor & plan/doc re-injection (`core/duo_task_complete_gate.py`, `core/duo_runner.py`, `hive_functions/prompts.py`, `tests/test_until_finished_completion.py`):**
  - With `until_finished` a `task_complete` that would end the run is now deferred while the plan still has open steps: the tracker is refreshed from the run's written files, the completion is rejected once with the remaining steps, and a bounded, progress-based nudge (max 3; a retry without new writes is accepted with a warning) keeps the model working instead of ending after a single step (e.g. a docs-only edit). Non-last chunks and honest `blocked`/`failing` reports are untouched, and `until_finished=false` keeps the old behavior.
  - After every task-done checkpoint (`more_work_remaining=true`) and every deferred completion the plan/step list is re-injected as `[PLAN RE-ORIENTATION]` (goal, ✓/→/○ status, open steps) with an explicit instruction to re-read the plan and project documentation/spec.
  - `DUO_CODER_UNTIL_FINISHED` now stops on "all plan steps done and verified" instead of "all tests pass" (vacuous without a suite), asks for one functional smoke check per affected step when no suite exists, and aligns the grace-round wording.
- **Background polling no longer aborts the run (`core/tool_executor.py`, `core/tool_exec_helpers.py`, `core/duo_runner.py`, `tools/definitions.py`, `tests/test_bg_poll_loop.py`):**
  - `get_background_output` carries identical arguments on every legitimate poll, so three polls used to trip the identical-call loop detector and end the run (`loop_detected (tool=get_background_output)` in two live runs). Polls are now excluded from `call_sigs`; a run-persistent streak only injects doubling spacing hints (5, 10, 20, 40, …) telling the model to do other work or poll less often, and a non-poll call resets the streak. Real identical-call loops still abort.
- **Frontend smoke tests & completion honesty (`tools/browser.py`, `tools/handlers/misc.py`, `tools/definitions.py`, `tests/test_browser_local_and_honesty.py`):**
  - The workspace file server pins web MIME types (`.mjs`/`.js` as JavaScript, `.json`, `.css`, `.wasm`, `.svg`, `.webmanifest`) instead of trusting the Windows registry, which maps `.mjs` to `text/plain` and made ES modules fail to load.
  - Local dev servers (`127.0.0.1`/`localhost`/`::1`) are now navigable for browser smoke tests while HiveMind's own internal ports (`server_port`, `llama-server` slots, SearXNG, TTS), private LAN ranges, link-local/metadata IPs, and non-HTTP schemes stay blocked (`::1` is checked before the reserved rule).
  - `task_complete` no longer reports `Build: passing` when blockers are open: the badge becomes `tests_only` plus an explicit "Verification: tests only" line (checkpoint marker and `blocked`/`failing` reports unchanged).

### Changed
- **Compression cleanup & smart summary polish (`settings_defaults.py`, `routers/config.py`, `core/duo_runner.py`, `core/duo_compress_cycle.py`, `context/compression.py`, `docs/settings.md`, `docs/guide.md`, `docs/architecture.md`):**
  - Removed the dead `duo_compress_auto_floor` setting (superseded by `core/budgets.py` headroom + `duo_compress_threshold`), scaled the verbatim recent tail to ~5 % of `ctx` (1k–8k tokens, keeping recent turns even on short runs), included assistant `tool_calls` and a kept-tail preview in the summarizer prompt, and applied `set_disabled_reasoning_effort` to the summary POST.
- **Mode-aware compression headroom (`tools/limits.py`, `core/budgets.py`, `tests/test_budgets.py`):**
  - Keeps the wider `1.5×/2.0×` reserve headroom when in-context LLM handoff/summary modes (`auto`/`partial`/`full`) are active, while tightening trigger/rest to `1.1×/1.4×` when no in-context handoff is generated (`duo_compress_mode == "mask_only"` or `duo_compress_local_only == True`), unlocking ~3.2k more usable context at 70k without overflow risk.
- **Clear Direct vs. Coder toolset separation in Auto mode (`index.html`, `static/js/settings_io.js`, `static/style.css`):**
  - Visually separated Direct Chat Tools from Code-Duo Coder tool tiers when Auto routing is active.
- **Documentation, `setup_models.bat`, and `AGENTS.md` sync (Audit Package 3):** Updated `README.md`, `docs/guide.md`, `setup_models.bat`, `deploy/fetch_models.py`, `docs/mcp.md`, `docs/mcp_client.md`, `docs/gateway_setup.md`, `docs/lsp.md`, `docs/voice_setup.md`, `docs/architecture.md`, `docs/privacy.md`, `docs/settings.md`, and `AGENTS.md` to match current 3-essential / 9-catalog model counts, tool-tier counts, Telegram commands, MCP security defaults, and 16 active Ruff rules.
- **Silent-except paydown & guardrails regression suite (Waves 14–19):** Paid down 97 silent `except_pass` handlers across top runtime hotspots (including 40 in `hive_functions/planner.py`, `tools/runner.py`, and `core/chat_run.py` in Wave 19), tightening `tests/lint_baseline.json` from `248 -> 147 except_pass` (`742 broad_except`), and added `tests/test_wave14_wave15_guardrails.py`.
- **Pyright coverage expansion (Waves 16–18, `deploy/pyright_baseline.py`):** Expanded `deploy/pyright_baseline.py` from 71 to **268/269 runtime Python modules** at the 1-error baseline by adding `TYPE_CHECKING` contracts to 6 backend/gateway mixins and fixing 196 narrow type/None issues across `backend/`, `core/`, `deploy/`, `hive_functions/`, `hivemind_gateway/`, `infra/`, `learning/`, `routers/`, `tools/`, and `utils/`.
- **Duo runner phase helper extraction (Waves 15 & 17A):** Extracted 13 cohesive same-file phase helpers out of `run_code_duo` in `core/duo_runner.py` (5 in Wave 15 + 8 in Wave 17A, trimming `run_code_duo` by ~780 lines and reducing control-flow complexity `348 -> 279` without changing external contracts).
- **Tool executor decomposition & arg compaction module (Wave 14):** Extracted pure write/edit argument compaction helpers into `core/tool_arg_compact.py` (with narrowed exception handling and re-exports in `core/tool_executor.py`), removed dead `_auto_test_skips_gate`, and decomposed `_execute_tool_round_impl` into five cohesive phase helpers (`_handle_task_complete_call`, `_handle_tool_error_and_wedge`, `_handle_read_before_edit_and_lease`, `_handle_post_write_housekeeping`, `_handle_tool_loop_detection`).
- **Run-state lifecycle, shared pause wait & subagent unpin (Wave 13):** Added `tools.runner.clear_run_state(run_id)` and upgraded `infra.run_control._unregister_abort` to wake pending `_pause_events` waiters, sweep `ask_user_governor` and `tools.runner` per-run state, and back `_register_abort`'s stale sweep; extracted shared `wait_manual_pause` for Direct and Duo runs; removed redundant pause-button visibility toggle in `static/js/stream_transport.js`; routed the remaining two inline chunk advances in `core/duo_runner.py` through `_advance_chunk()`; fixed `core/subagent_lite.py` pin leak on pre-loaded unpinned slots (`tests/test_wave12_wave13.py`).
- **Backend runtime-flag unification & F401 cleanup (Wave 12):** Merged `backend/runtime_sync.py` into `backend/runtime_flags.py` (`apply_runtime_flags(..., load_missing=...)`, absorbing the 6 loader keys + legacy `kv_cache_type` alias), unified `sync_runtime_backend` via `_broadcast_attr`, pruned 112 dead by-value imports across `backend/` and removed all 3 `F401` per-file-ignores from `ruff.toml`, removed duplicate retry-policy fallback copies in `core/llm_transport.py`, and consolidated VRAM/GGUF model estimation into `backend.llama_vram_table.estimate_vram_gb_for_model`.
- **Performance Batch A (`backend/manager_load.py`, `backend/manager_evict.py`, `backend/manager_health.py`, `backend/llama_start_phases.py`, `backend/custom_engine.py`, `backend/llama_models.py`, `core/agentic_tool_loop.py`, `tools/handlers/exec_tools.py`, `tests/test_perf_batch_a.py`):**
  - `C1-04`: Only bump `_load_seq` when actually claiming a slot to spawn (eliminating 2–6 s false AMD Vulkan commit waits triggered by cache hits and same-model waiters) and gate the commit wait on the Vulkan backend.
  - `B1-03`: Flush `prefill_ema.json` once per POST off-loop via `asyncio.to_thread` after releasing the port lock instead of writing synchronously inside the per-chunk SSE loop.
  - `C2-05`: Release `self._lock` before `_kill_slot_async` in `evict` and `force_kill_all` using claim-for-kill state transitions.
  - `D2-03`: Offload Windows `mkdir`/`touch`/`rm` shims (`glob.glob`, `shutil.rmtree`, `Path.resolve`) from the asyncio event loop via `asyncio.to_thread`.
  - `C1-07`: Offload log-file open/write/archive/read and `subprocess.Popen` in `llama_start_phases.py` and `custom_engine.py` via `asyncio.to_thread` with cancellation orphan-process cleanup.
  - `C3-03`: Cache empty `MODELS_DIR` index (`{}`) and model name list (`[]`) using `is None` sentinels so empty model folders are not re-scanned on every lookup.
- **Dead-code sweep (Wave 11):** Removed ~1,000 LOC of unreachable/dead code across `infra/mcp_server.py` (9 unreachable local shared-tool handlers), `tools/handlers/file_ops.py` (`_inline_tool_patch_file`), `core/repomap_pin.py`, `core/pipeline_runner.py` (unwired truncation retry + dead `exec_ctrl`/`prefetch_run_active` plumbing), `core/duo_runner.py`, `backend/` (`_SpawnPhase`, redundant shutdown PID sweep, `evict_all_unpinned`), and `hivemind_gateway/` (`approvals.py`, `CronManager`); legacy `approval_expiry_s` in `gateway.toml` is warned and ignored on load.

## [1.6.8] - 2026-11-30

Deep-audit reliability & correctness hardening (12 Tier-1 + 17 Tier-2 fixes),
lossless KV-cache stability across compression, clean VRAM idle-unload defaults
& `stop_llama.bat` sweep, Final Check OFF honoring without forced smoke checks,
overhauled end-of-run `files_summary` diffstat card, styled expanded pre-call
reasoning, and architecture cleanup waves (custom-engine abstraction, loop
decomposition, router/gateway cycle removal).

### Added
- **Overhauled end-of-run `files_summary` diffstat card & pre-run net diff tracking (`tools/workspace.py`, `core/tool_exec_helpers.py`, `core/duo_runner.py`, `static/js/stream_handlers.js`, `static/style.css`):**
  - Captures first-wins pre-run baselines in `WorkspaceTransaction` (`run_line_diff()`) and reconciles `files_summary` via `build_files_summary_payload()` for exact Git-accurate `+added/-removed` totals while omitting unchanged/reverted files.
  - Accumulates repeated edits per normalized path, computes exact `SequenceMatcher` line diffs for `edit_file`, tracks `write_file`/`patch_file` accurately, and renders a collapsible dark diffstat card with op badges, color-coded `+X`/`−Y` totals, and clickable file rows opening in the Code Panel.
- **Lossless KV-cache stability & telemetry analyzer (`core/duo_compress_cycle.py`, `core/repomap_pin.py`, `core/telemetry.py`, `deploy/analyze_cache_telemetry.py`):**
  - Moves `[REPO-MAP-DELTA]` into `dtool_msgs[1]` so `dtool_msgs[0]` stays byte-identical across compressions, adds a lossless no-bloat guard discarding non-shrinking rewrites, enriches prefix hashes with `name`/`tool_call_id`/`tool_calls`, and adds `deploy/analyze_cache_telemetry.py`.
- **Generic custom-engine module & image token calibrator (`backend/custom_engine.py`, `utils/file.py`, `utils/token.py`, `core/agentic_tool_loop.py`, `tools/runner.py`):**
  - Centralizes custom-engine launch/probe handling, path/header helpers, `ImageTokenCalibrator`, `AgenticToolLoop.post_with_retry()` phase helpers, and `tools/runner.py` lifecycle/budget helpers (fixing missing `_mcp_call_count` init).

### Changed
- **VRAM idle-unload defaults & `stop_llama.bat` sweep (`backend/llama_manager_utils.py`, `backend/manager_health.py`, `routers/vram.py`, `settings_defaults.py`, `docs/settings.md`, `static/js/panels_vram_models.js`, `stop_llama.bat`):**
  - Restores `_idle_timeout` from `default_keep_alive` (`10m`) on `clear_pin`/`unpin`/`unpin_all`/`ensure_loaded`, defaults `duo_coder_after_run` to `"evict"` and `/vram/load` `keep_alive` to `default_keep_alive`, routes UI Force Kill to `/vram/kill_all?all=true`, and sweeps all `llama.cpp` server processes in `stop_llama.bat`.
- **Styled expanded Pre-Call Reasoning vs. collapsed Thinking (`static/js/stream_handlers.js`, `static/style.css`, `index.html`):**
  - Keeps `.pre-call-reasoning` expanded by default with Markdown rendering (`_mdRender`), header-only toggle, and teal callout styling while internal `.think-block` stays collapsed once done.
- **Final Check OFF skips forced smoke checks (`core/duo_task_complete_gate.py`, `core/tool_executor.py`, `core/duo_finalgate.py`, `core/duo_runner.py`):**
  - Honors `duo_test_feedback_final = False` across `duo_task_complete_gate`, `tool_executor`, `duo_finalgate`, and critic verify overrides so turning Final test off no longer forces `[SMOKE CHECK REQUIRED]` or `[VERIFY REQUIRED]`.

### Fixed
- **v1.6.8 Deep-Audit Tier-1 & Tier-2 fixes (`tests/test_audit_v168_tier1_tier2.py`):**
  - `L-01` (P0): Refuses edits/patches/formatting on non-UTF-8 files (`EDIT_FILE_NOT_UTF8`) at all 5 sites (`tools/handlers/{file_ops,patch_apply,lsp}.py`) so Latin-1/CP1252 bytes are never silently corrupted into `U+FFFD`.
  - `L-02`–`L-12`: Central `_accept_task_complete()` pairing on all `task_complete` accept exits; abort clears `tool_calls` + sets `finish_reason="abort"` in `core/llm_transport.py`; pipeline abort checks before refiner/critic/synthesizer + skip empty persist; vision outer timeout `>=` load timeout; ignore `judge_cold` route verdicts; `results_sink` preserves completed workers on parallel pre-explore timeout; `in_flight_active()` guard on vision/jinja reload & `upgrade_port_to_vision`; cap non-`ConnectError` transient retries at 3; `_unregister_abort` clears all per-run maps + hide Pause in pipeline mode; gateway voice/image/document handlers run as background tasks; remove premature TTS idle-stop before `_start()`.
  - Tier-2: Primary planner `pin=True`, `_duo_timed_out` reset on coder deadline rebase, `pending_send_files` in resume writers, Direct pin-handoff latch before spawn, `fix_agent` unpin in `finally`, `chat_tools_route` run-snapshot reads, `mask_only` `protect_paths`/`cache_horizon` + LRU rollback, `_pre_explore` bare-return state sync, `Memory.add_to_session` empty-content guard, `poll()` guard in `force_kill_all`, `resolve_default_idle_timeout()` on prefetch/adopt, 1200-char destructive-gate preview, locked preset save/delete, `bridge_relay` `catchup_tool_lines` reset, corrupt-state warning log, `watchdog_engine.bat` 10-restart cap, and `esc()` hardening in `panels_vram_models.js` & `panels_learning.js`.

## [1.6.7] - 2026-11-27

Large-repo exploration (400+ files across Agentic & Direct modes), continuous
multi-turn Agentic chat history, `task_complete` checkpoint continuation,
signature-rich static repo-map & JS IIFE/prototype extraction, same-file
read-loop abort replacing the cross-file Read-Ladder hint, Direct-mode Action
Approval & active workspace prompt, and a streamlined 9-model downloader
featuring `Nemotron-3.5-Bolt-E4B` `GSQ-RCO-IQ4_XS` (+ DFlash + Vision).

### Added
- **Large-repository exploration: directory `get_signatures`, batch `read_file`, paginated `find_files`, Direct rolling compaction & unread coverage tracking (`hive_functions/hivemind_feature/ast_tools.py`, `tools/handlers/code_intel.py`, `tools/handlers/file_ops.py`, `tools/runner.py`, `tools/definitions.py`, `core/tool_guards.py`, `core/direct_runner.py`, `core/chat_tools_route.py`, `core/duo_compress_cycle.py`, `tests/test_large_repo_exploration.py`):**
  - Extended `get_signatures` to scan whole directory trees with `offset` pagination inside the active read budget (secret-filtered), added `offset` + `limit` (up to `500`) to `find_files`, and added `paths=[...]` multi-file batch reading (up to 20 files per call) to `read_file` with automatic read-guard registration and budget deferral hints.
  - Added deterministic sliding tool-context compaction (`make_tool_context_compactor`) to Direct Mode and Tool-Agent loops, and upgraded Agentic post-compression workspace re-anchors (up to `duo_index_max_files = 2000`, secret-filtered) with `[EXPLORATION PROGRESS: X/N workspace files read; M unread remaining]` plus next unread batches.
- **Subtask checkpoint continuation for `task_complete` (`tools/definitions.py`, `tools/handlers/misc.py`, `core/tool_executor.py`, `hive_functions/prompts.py`, `tests/test_execute_tool_round.py`):**
  - Added optional boolean `more_work_remaining` parameter (plus nested `more_work_remaining` and `build_status` `"in_progress"`/`"partial"` handling) so models can log a subtask checkpoint (`[task_complete: CHECKPOINT - continuing run]`) and continue working inside the open run instead of ending prematurely after one subtask.
- **Direct-mode Action Approval controls & active workspace prompt (`index.html`, `static/js/settings_io.js`, `core/direct_runner.py`):**
  - Moves the Action Approval and Auto-answer `ask_user` controls into *Direct Chat Tools* whenever Direct/Auto mode uses a tier above `MCP` (`Python` or `Full`), restoring them to the Code-Duo panel otherwise without duplicating DOM IDs.
  - Announces `Active workspace: <path>` inside Direct tool-capable system prompts so models know their mounted workspace folder and write permissions.

### Changed
- **Streamlined model downloader & Nemotron `GSQ-RCO-IQ4_XS` + DFlash + Vision (`deploy/fetch_models.py`, `deploy/apply_model_defaults.py`, `deploy/recommend_models.py`, `backend/llama_models.py`, `model_configs/models/nvidia-nemotron-3.5-bolt_e4b.json`, `tests/test_model_catalog.py`, `tests/test_installer_download_skip.py`, `tests/test_default_config.py`):**
  - Switched `nvidia-nemotron-3.5-bolt:e4b` to `abenzerps/Nemotron-3.5-Bolt-E4B-GSQ-RCO-GGUF` (`Nemotron-3.5-Bolt-E4B-GSQ-RCO-IQ4_XS.gguf`, ~4.8 GB) with `Nemotron-3.5-Bolt-E4B-DFlash-Q8_0.gguf` and `mmproj-Q8_0.gguf` (`mmproj-nvidia-nemotron-3.5-bolt-e4b-q8_0.gguf`, enabling `capabilities.vision: true`).
  - Removed `air:26b-a4b`, `twil:8b`, and `minicpm5:2b-sharp` from the downloader catalog while preserving their shipped `model_configs/models/` profiles for existing local GGUFs, reducing the Essential Starter Set to 3 models (~8.6 GB: `gemma-4:e4b-it-qat`, `qwen3.5:4b-mtp`, `lfm3:1.7b-qad`) and total catalog to 9 models.
- **Same-file read-loop abort replacing cross-file Read-Ladder (`tools/limits.py`, `core/tool_exec_helpers.py`, `core/tool_executor.py`, `core/duo_runner.py`, `tests/test_read_ladder.py`, `tests/test_execute_tool_round.py`, `tests/test_wave1_guards_and_tools.py`):**
  - Removed the cross-file `[READ LADDER]` hint so reading many distinct repo files (including after compression) or sequential line ranges never triggers false hints.
  - Tracks repeated `read_file` calls per `(path, start_line, end_line)` — including `[SKIP: already read]` repeats — and aborts cleanly as `loop_detected` at `READ_SAME_FILE_ABORT = 5` (resetting on writes/edits/tests/bash and compression).

### Fixed
- **30-file exploration stall & false-positive Agentic exploration aborts (`core/plan_tracker.py`, `core/duo_runner.py`, `core/duo_ctx_meter.py`, `context/compression.py`, `core/duo_explore_gate.py`, `core/duo_helpers.py`, `core/tool_executor.py`, `tests/test_large_repo_exploration.py`):**
  - Fixed `PlanTracker` classifying non-destructive `read_file`/`get_signatures`/`search_code`/`find_files`/`list_dir` calls on unrelated repo files as hard `DEVIATES`, which previously exhausted the replan cap and injected `[CRITICAL STALL]` after ~30 reads.
  - Fixed `_dr` not resetting after context compression or observation masking, released masked `read_file` paths from `_seen_explore_paths`/`_read_counts`/`_same_file_reads`, suppressed `[NO PROGRESS]` nudges during new-target exploration, softened `[CTX CRITICAL]` while compressions remain available, and added a rolling `+240s` deadline lease every 10 newly read distinct files.
- **Multi-turn Agentic chat history continuity (`static/js/voice.js`, `index.html`, `context/chat.py`, `core/duo_runner.py`, `core/duo_epilogue.py`, `core/duo_dtool_setup.py`, `tests/test_chat_history_chrome_strip.py`):**
  - Preserves `task_complete` summaries in saved chat `content` and recovers them from persisted HTML/HIVEBLOB1 blobs for existing chats, populates Duo session history fallbacks, and carries recent conversation turns into pre-explore bridges so follow-up Agentic runs no longer start with an empty context.
- **Static repo-map signatures & JS IIFE/prototype/C++ extraction (`hive_functions/static_repomap.py`, `hive_functions/hivemind_feature/ast_tools.py`, `tests/test_static_repomap.py`, `tests/run_regressions.py`):**
  - Emits compact parameter lists, return types, class prefixes, exports, and `@L` line numbers in `static_repomap.py` instead of bare symbol names, adds JS/TS IIFE, `var X = function(...)`, `X.prototype.m = ...`, arrow function, namespace export, and C/C++ declarator extraction, and fixes Python variable multi-line header bleed and JS IIFE skipping in `ast_tools.py`.

## [1.6.6] - 2026-11-27

Modularized routers, gateway bridge, and UI panels, hot-path audit hardening,
post-compression & tail-cap read-guard fixes, Duo preloop ctx-cascade pinning,
and updated `inkling-2-mini` installer quant (`ISTA-DASLab` `GSQ-RCO-Q2_K_XL`).

### Changed
- **Installer `inkling-2-mini` quant (`deploy/fetch_models.py`, `backend/llama_models.py`, `model_configs/gguf_filename_tags.json`, `model_configs/models/inkling-2-mini.json`, `docs/guide.md`, `tests/test_model_catalog.py`):**
  - Switched the optional Tier-4 `inkling-2-mini` download target to `ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF` (`Inkling-2-Mini-GSQ-RCO-Q2_K_XL.gguf`, ~9.8 GB + 0.6 GB `mmproj-Inkling-2-Mini-BF16.gguf` -> `mmproj-Inkling-2-Mini-F16.gguf`) while keeping backwards-compatible canonical tag mapping for existing `GSQ-RCO-IQ3_XS` and `UD-IQ3_XXS` files.
- **Modularized backend, gateway, deploy, and UI modules (`routers/{gateway,openai_compat,voice}.py`, `hivemind_gateway/bridge_{commands,relay,voice}.py`, `static/js/panels_{automations,special_agents,token_stats}.js`, `deploy/_common.py`, `infra/proc_kill.py`, `model_configs/profile_validation.py`, `tools/handlers/_win_shims.py`):**
  - Extracted focused submodules from monolithic files and deduplicated shared helpers across deploy scripts, process cleanup, Windows shell shims, and profile validation.

### Fixed
- **Post-compression & pre-explore read-guard consistency (`context/compression.py`, `core/duo_dtool_setup.py`, `tests/test_compression_behavior.py`):**
  - Replaced contradictory `"ALREADY EXPLORED (do NOT read/list these again)"` and `"do NOT re-read already written files"` post-compression prompts with explicit guidance to call `read_file` before inspecting or editing compressed files.
  - Extracted `read_file` target paths from compressed `assistant` `tool_calls`, `[<path> total lines: ...]` headers (including relative paths and paths with spaces), and kept-tail `read_file` outputs truncated by `tail_tool_max_chars` (in both `_compress_tool_context` and `_compress_rule_based`), preventing false `[SKIP: already read]` blocks after compression.
  - Computed the 8000-char pre-explore history cap in `core/duo_dtool_setup.py` before composing the bridge message so trimmed pre-explore histories never instruct the coder to avoid re-reading missing file contents.
- **Duo preloop VRAM/timeout ctx-cascade reload loop (`core/duo_coder_preloop.py`, `tests/test_perf_and_cleanup_wave5.py`):**
  - Pins `_coder_ctx_override` whenever the preloop downshifts context during a VRAM/timeout cascade, preventing an immediate `Cached port ctx mismatch` kill/reload loop on the next round.
- **Hot-path reliability & concurrency hardening (`backend/llama_client.py`, `core/duo_runner.py`, `hivemind_gateway/bridge.py`, `static/js/markdown.js`, `routers/{chats,git,mcp,openai_compat,soul,voice}.py`, `tools/sandbox.py`):**
  - Fixed `LlamaClient` slot `in_flight` leak/double-release across recovery retries and cancellations; removed stale `ToolRoundState` chunk caching; latched `RunBridge` approval-card state synchronously before awaiting send; fixed `markdown.js` >25 KB trailing live-render tick drops; preserved live `load_settings()` reads and exact `persist_chat` / workspace resolution semantics in routers; fixed `tools/sandbox.py` `getrlimit` typing and FastAPI 0.146 `_IncludedRouter` test introspection.

## [1.6.5] - 2026-11-25

Template-driven reasoning effort controls & OpenRouter effort ratios, decoupled
sidebar Planner Effort, pure-stdlib `view_image` tool, modularized `static/js/`
frontend with live streaming metrics, Inkling-2-Mini (`inkling2_loop`) &
`llama.cpp b12676` support (incl. optional Tier-4 installer entry),
hardware-autofit installer, model-discovery dedup fixes, and full pre-release
audit hardening across security, performance, agentic loops, and stability.

### Added
- **Template-driven Reasoning Effort, OpenRouter effort ratios & decoupled Sidebar Planner Effort (`backend/gguf_meta.py`, `core/model_sampling.py`, `core/duo_helpers.py`, `core/duo_runner.py`, `core/direct_runner.py`, `core/tool_loop.py`, `hive_functions/planner.py`, `index.html`, `static/js/*`, `static/style.css`):**
  - Inspects GGUF and external `.jinja` chat templates to determine exact reasoning capabilities (`effort`, `binary` On/Off, or `none`) and clamps payloads safely to prevent strict-template crashes.
  - Chat composer carries a single clean Thinking effort button for Direct / Coder (showing only supported levels, transparent `Effort:` override badges, and Think-Budget sliders kept independent).
  - Explicit graduated efforts (`minimal`/`low`/`medium`/`high`/`max`) scale token budgets using documented OpenRouter ratios (`10% / 20% / 50% / 80% / 95%` over remaining free context) plus guaranteed answer/tool reserve and dynamic wall-clock timeout lifts (`Medium` `900s`, `High` `1800s`, `Max` `3600s`), while leaving `Auto` untouched and honoring manual Think-Budget slider overrides.
  - Adds opt-in `duo_concise_write_thinking` live toggle (Settings -> Advanced -> Agentic) to keep `<think>` concise instead of drafting full files before `write_file`/`edit_file`/`apply_patch`.
  - Planner Effort lives cleanly in the sidebar (`🧠 Thinking` in Code mode), graying out unsupported levels for the Planner model and staying fully decoupled from the chat composer across pre-coder, in-loop, and same-model `--reasoning on/off` slot handoffs; removes the legacy Coder `Escalation` UI control (`ttm_off` / `ttm_on_fail`).
  - User-controlled Planner thinking budgets (`thinking_budget = 0` by default instead of forced 750/2500 token caps) paired with a dynamic 70% `Planner Max Tokens` streaming cap and structured-step-only fallback extraction so raw thinking prose never leaks into Coder context.
- **Pure-stdlib `view_image` tool (`tools/handlers/view_image.py`, `tools/definitions.py`, `core/tool_executor.py`, `core/tool_loop.py`, `core/duo_runner.py`, `core/direct_runner.py`, `sse/events.py`):**
  - Lets vision-active (`mmproj`) Direct and Duo runs inspect local workspace images (PNG/JPEG/GIF/WebP/BMP up to `10 MB`, magic-byte validated via pure Python stdlib with zero new dependencies) and browser screenshots visually, with full workspace/symlink/secret-path containment.
- **Modularized `static/js/` UI architecture (`static/app.js`, `static/js/*`, `tests/test_ui_playwright_smoke.py`):**
  - Split monolithic UI logic into 16 focused `static/js/` ES modules covered by a headless Playwright UI smoke suite.
- **Inkling-2-Mini (`inkling2_loop`), Qwen3.6 MoE tuning & `llama.cpp b12676` (`deploy/llama_build_pin.txt`, `deploy/fetch_models.py`, `model_configs/models/inkling-2-mini.json`, `model_configs/arch_compat.json`, `backend/llama_start_phases.py`):**
  - Core-on-GPU looped-MoE offload (`ot15` outer/edge CPU layers, `load_mode=none`, `ubatch=512`, `moe_cache_mib=0`, `kv_bytes_per_token=9216`), `binary_min_build: 12600` guard, Qwen3.6 expert-cache CPU-share tuning (`0.90/0.95`), and `b12676` pin (verified A/B parity + faster load/Qwen3.5-MTP decode).
  - Added `inkling-2-mini` (`Inkling-2-Mini-UD-IQ3_XXS.gguf` + `mmproj-Inkling-2-Mini-F16.gguf`) as optional Tier-4 Hybrid-MoE model `#12` in `setup_models.bat` / `deploy/fetch_models.py` (with canonical filename tag mapping & backwards-compatible `inkling-2-mini-ud` resolution).
- **Hardware-autofit installer profile & Linux CUDA autodetect (`deploy/hardware_autofit.py`, `deploy/install_linux.sh`, `backend/llama_start_phases.py`):**
  - Recommends hardware-matched defaults during install and lifts MoE expert offload to full GPU at runtime when VRAM fits.

### Fixed
- **Mid-stream thinking/output repetition-drift cutoff & `/no_think` recovery (`utils/tool.py`, `core/agentic_tool_loop.py`, `core/duo_policies.py`, `core/duo_runner.py`):**
  - Detects cyclic token/phrase/line repetition collapses (`text_repetition_drift`) mid-stream during thinking or plain text output and cuts generation cleanly instead of waiting out the full output budget; automatically retries `thinking_drift` and reasoning `length` overruns directly with `/no_think` and prevents corrupted drift output from being accepted as a final summary.
- **Live streaming metrics, UI polishes & Gateway continuity (`static/js/stream_transport.js`, `static/js/stream_handlers.js`, `static/js/planner_ui.js`, `core/duo_ctx_meter.py`, `core/duo/_vram.py`, `hivemind_gateway/`, `routers/chats.py`):**
  - Separates live context occupancy (`perfCtxTokens`) from cumulative output tracking (`perfEstTokens` + `perfInFlightTokens`, including `tool_gen` bursts) and restricts decode timers to model-output token events so footer `out:`, `ctx:`, and `t/s` update smoothly in real time.
  - Consolidates Reasoning UI controls and override badges (`Effort:`), formats runtime CTX labels consistently in decimal `k` (`65k`), guards SWA hybrid attention compression on Round 0 (`total_tool_rounds <= 0`), and preserves Gateway thinking streams and chat continuity.
  - Sends 15s SSE `: keepalive` heartbeats while idle during long cold prefills so browsers do not drop `/stream`; stops enqueueing orphaned frames after client detach; polls `/run/journal` immediately and updates the amber warning banner to `✓ Reattached via run journal`; hardens stream reconnect & settings save error surfacing.
- **Model downloader & discovery (`backend/llama_models.py`, `deploy/fetch_models.py`):**
  - Deduplicates `models.json` overrides against parsed GGUF aliases (eliminating duplicate model picker entries on fresh installs), aligns `mmproj_dest` casing with shipped profiles, adds case-insensitive `mmproj` lookup for Linux, and strips `Authorization` headers on cross-origin HF redirects.
- **Tooling, containment & event-loop latency (`infra/mcp_server.py`, `tools/runner.py`, `tools/handlers/code_intel.py`, `tools/handlers/exec_tools.py`, `tools/patch_2_fuzzy_edit.py`, `utils/file.py`, `routing/agent_intent.py`):**
  - Closes destructive-gate flag-order/alias bypasses; eliminates event-loop freezes in `edit_file` fuzzy matching, ReDoS-vulnerable `search_code`/`detect_tool_request` regexes, and `find_files`; bounds `run_python` and MCP stdio/HTTP/pipe buffers; closes secret-path UNC/prefix/normalization bypasses and git-diff secret leaks.
- **Agentic loops, prompt cache & backend slot safety (`core/toolcall_sanitize.py`, `core/tool_loop.py`, `core/subagent_lite.py`, `core/direct_runner.py`, `core/agentic_tool_loop.py`, `context/chat_util.py`, `context/compression.py`, `backend/llama_client.py`, `backend/llama_slots.py`, `backend/gguf_meta.py`):**
  - Sanitizes malformed JSON `tool_call` history before POST (preventing `llama-server` HTTP 500 loops) and aborts cleanly on `finish_reason == "length"` truncation; keeps per-minute clock out of Direct system prompt prefixes to preserve KV cache reuse; reuses cached session compression summaries; blocks blind approvals while args are still streaming; balances slot `in_flight` counts and resets expired leaks; caps malformed GGUF `loop_count` allocations.
- **Windows / Live stability & deep-audit hardening (`backend/llama_manager_utils.py`, `watchdog_engine.bat`, `deploy/hardware_autofit.py`, `scheduler/manager.py`, `routers/automations.py`, `learning/peer_ratings.py`, `infra/notify.py`, `routers/chats.py`):**
  - Supports localized Windows `ABHÖREN` netstat states in port cleanup; fixes detached headless restart in `watchdog_engine.bat`; handles UTF-8 BOM / corrupt `settings.json` in `hardware_autofit.py`; fixes scheduler `once`/busy-lane next-run state and minimum intervals; fixes chronological peer-rating trend order; silences test desktop toasts via `HIVEMIND_NO_NOTIFY=1`; keeps clean Pyright baseline.

## [1.6.4] - 2026-11-19

Two-layer drop-in model registry & Model Profiles UI, `HIVEMIND.md` workspace
project rules, strict workspace `.venv` isolation, multi-chunk Markdown-cleaned
TTS, `run_bash`/LSP/security hardening (Waves 1–3), and Colab A100/L4 benchmark
updates for `qwen3.6:35b-a3b-mtp`.

### Added
- **Two-layer drop-in model registry & Model Profiles UI (`model_configs/arch_compat.json`, `model_configs/models_registry.py`, `routers/models.py`, `static/app.js`):**
  - Layered shipped profiles (`model_configs/models/`) beneath atomic user
    override profiles (`user_models/`) with sparse modal saves (only edited
    fields persisted) and one-click revert to shipped defaults.
  - Automatic drop-in GGUF discovery (`backend/llama_models.py`,
    `backend/gguf_meta.py`) with sibling sidecar detection (`mmproj`, `mtp`,
    `dflash`, `dspark`), `has_tool_call` chat-template inspection, dynamic
    architecture compatibility views from `arch_compat.json`, and
    `mtime`-stamped GGUF index refreshes (eliminating redundant 30s rebuilds
    and log spam when `models/` is unchanged).
- **13 exposed engine/runtime settings & `/settings/schema` (`settings.py`, `settings_defaults.py`, `routers/config.py`, `backend/runtime_flags.py`, `docs/settings.md`):**
  - Surfaced engine controls (`llama_extra_args`, `gpu_device`,
    `total_vram_mib_override`, `vram_pre_flight_margin_mib`, `spec_decode_mode`,
    `llama_update_channel`, etc.) in the Settings schema and Advanced UI, and
    wired `llama_update_channel` (`pinned` / `latest`) into
    `deploy/fetch_llamacpp.py` and `update_llama.bat`.
- **`HIVEMIND.md` workspace project rules (`hive_functions/project_rules.py`, `core/duo_runner.py`, `core/direct_runner.py`):**
  - Automatically injects workspace-root instructions (`HIVEMIND.md` >
    `.hivemind/HIVEMIND.md` > `AGENTS.md` > `CLAUDE.md` fallback) on the first
    turn of a chat only when present in the active workspace root, with
    symlink-escape guards, UTF-8 BOM stripping, case-insensitive fallback, and
    KV-cache-safe prompt placement.
- **Strict workspace `.venv` enforcement & 3-tier Python resolution (`infra/child_env.py`, `tools/handlers/exec_tools.py`, `hive_functions/test_runner.py`, `infra/lsp_client.py`):**
  - Unified `workspace_venv_python()` and `resolve_workspace_python()` across
    tool execution, test runner, and LSP (workspace `.venv` > real system Python
    skipping WindowsApps stubs and HiveMind's own `.venv` > engine venv
    fallback).
  - Blocked unscoped `pip install` in `run_bash` when no workspace `.venv`
    exists (`PIP_NO_WORKSPACE_VENV`) so workspace dependencies never pollute
    HiveMind's engine environment.
- **Multi-chunk Markdown-cleaned TTS (`core/tts_audio.py`, `core/tts_engine.py`):**
  - Added `clean_for_speech()` (strips Markdown formatting, fenced code blocks,
    URLs, and tables), `split_speech_chunks()` (sentence-boundary chunking up to
    `3600` chars in `<= 600`-char segments), and `concat_wavs()` (160ms pause
    joining), fixing mid-sentence Telegram voice truncation and long Web UI
    speech playback.

### Fixed & Improved
- **`run_bash`, `run_tests` & `task_complete` reliability (`tools/handlers/exec_tools.py`, `hive_functions/test_runner.py`, `core/tool_executor.py`):**
  - Switched subprocess output collection to 16 KiB chunked streaming
    (`_stream_proc`) with `stdin=DEVNULL` (preventing >64 KiB `LimitOverrunError`
    on verbose builds), added Windows `pip`/`pip3`/`python3` shims, fixed
    PowerShell `&&` chaining when `$LASTEXITCODE` is `$null` and `_cd_strip`
    subdirectory handling, added instant repeat-timeout rejection
    (`RUN_BASH_TIMEOUT_CMD:`), aligned `RUN_BASH_NONZERO` 3400-char tails on
    line boundaries, and accepted `[run_bash: exit 0]` plus zero-mutation
    smoke-test runs in the `task_complete` verification gate.
- **13-server live LSP audit & fixes (`infra/lsp_client.py`, `infra/lsp_registry.py`, `tools/handlers/lsp.py`, `tools/runner.py`):**
  - Fixed workspace-root initialization, executable resolution, diagnostics
    collection, and timeout handling verified across 13 language servers.
- **Web UI speech & tool-card polish (`static/app.js`, `index.html`):**
  - Fixed stuck speaker (`🔊`) button state while `.abody.live` is active or
    after `tool_call` collapses pre-call reasoning into `.pre-call-reasoning`,
    cleared stuck `.playing` state on stop/error, fixed multi-line `run_python`
    `<summary>` rendering, and fixed `task_complete` badge regex matching.
- **Security, concurrency, typing & updater hardening (Waves 1–3):**
  - Hardened Telegram gateway bridge/redaction/config, sandbox/taint/security
    validators, slot/VRAM/health locking, and LLM transport pooling across
    `hivemind_gateway/`, `infra/security.py`, `tools/sandbox.py`,
    `tools/taint.py`, `backend/llama_slots.py`, `backend/manager_health.py`,
    `backend/manager_load.py`, and `core/llm_transport.py`.
  - Resolved 19 Pyright errors back to baseline (`total errors: 1 (baseline 1)`),
    and scoped `deploy/updater.py` `running_install_processes()` strictly to the
    target installation path instead of matching any `llama-server.exe`
    system-wide.
- **Colab A100/L4 external benchmark pipeline (`bench/external/rent_bootstrap.sh`, `bench/external/hivemind_bench_colab_autopilot.ipynb`):**
  - Switched default 35B model from legacy `qwen3.6:35b-a3b-ud` to recommended
    `qwen3.6:35b-a3b-mtp` (`unsloth/Qwen3.6-35B-A3B-MTP-GGUF`, `UD-IQ4_XS`) with
    calibrated `17.0 GB` L4 MoE VRAM sizing.
  - Installed DeepSWE test dependencies into both `.venv` and Colab system
    `python3` for fair comparison across HiveMind, Aider, Hermes, and Pi while
    preserving HiveMind's strict workspace `.venv` isolation.

## [1.6.3] - 2026-11-18

Performance tuning, external Gemma-4 MTP wiring, condensed performance-class
installer catalog, and hardware-tier recommendations (`GPU VRAM x System RAM`).

### Added
- **Gemma-4 external MTP sidecar wiring (`mtp_draft_filename`):**
  - Added `get_mtp_draft()` (`model_configs/models_registry.py`),
    `_try_registry_mtp_draft()` (`backend/llama_config.py`), and external
    `--model-draft` + `--spec-draft-ngl 999` emission in
    `backend/llama_start_phases.py` (`_phase_model_flags`), plus disk-presence
    checks in `_speculation_planned()` (`backend/manager_load.py`).
  - When `mtp-gemma-4-E4B-it.gguf` / `mtp-gemma-4-E2B-it.gguf` is present on
    disk, Gemma-4 E4B/E2B runs natively with `--spec-type draft-mtp --spec-draft-n-max 2`
    (`65-77 t/s` decode, `~396 t/s` prefill on RX 6600 Vulkan `b12001`); when the
    sidecar is absent, MTP flags are omitted cleanly instead of failing startup.
- **Per-profile `--flash-attn` override with safe `f16` KV guard:**
  - Added `get_flash_attn()` (`model_configs/models_registry.py`) and
    `_try_registry_flash_attn_off()` (`backend/llama_config.py`), wired into
    `backend/manager_load.py` (`--flash-attn on|off`) and enforced in both
    `moe_kv_cache_types()` and `dense_kv_cache_type()` so profiles with
    `"flash_attn": false` automatically use `f16` KV cache (`llama-server`
    `b12001` rejects quantized `q4_0`/`q8_0` V-cache with `--flash-attn off`).
  - Enabled `"flash_attn": false` on `ling-3.0-tiny.json` (`+7.2x` prompt
    prefill, `+74%` decode in RX 6600 Vulkan A/B), `gemma-4_e4b-it.json`
    (`3.1x` prefill, plus calibrated SWA `kv_bytes_per_token=32768`),
    `gemma-4_e2b-it-qat.json`, `gemma-4_e4b-uncensored-hauhaucs-aggressive.json`,
    and `mellum2.1_12b-a2.5b-thinking.json` (`+56%` prefill).
- **Condensed performance-class model catalog & hardware-tier planner:**
  - Streamlined `deploy/fetch_models.py` `SPECS` from 17 to 11 distinct
    performance-class models (~63 GB full catalog vs ~106 GB): kept the
    4-model Essential Starter Set (~12.5 GB), added `ling-3.0-tiny` (`32k`
    ctx) and `nvidia-nemotron-3.5-bolt:e4b`
    (`unsloth/NVIDIA-Nemotron-3.5-Bolt-E4B-GGUF` `UD-Q4_K_XL` + opt-in
    `Q8_0` DFlash sidecar with `spec_enabled_default: false`), moved `twil:8b`
    to the specialist footnote, and pinned `qwen3.6:35b-a3b-mtp` to
    `UD-IQ4_XS` (`17.0 GB`, 4-bit precision with faster warm prefill
    `169.3 vs 114.9 t/s` than `UD-Q3_K_XL`).
  - Added shared `HARDWARE_TIERS`, Windows `winreg` + `nvidia-smi` physical
    VRAM probing (`probe_hardware()`), `detect_hardware_tier()`, and
    `format_hardware_plan()` across `deploy/fetch_models.py` (`--print-essential`,
    `--print-tiers`) and `deploy/recommend_models.py` (`--plan`, empty/populated
    reports), and extended `deploy/apply_model_defaults.py` `ROLE_PREFERENCE`
    (`duo_critic` prefers co-resident `minicpm5:2b-sharp` instead of colliding
    with `duo_coder`) and `SUBAGENT_LADDER`.
- **Missing & stale model profile calibration:**
  - Added `model_configs/models/cyber-tiel-coder_35b-a3b-mtp-ud.json`
    (`ncmoe=35`, `ubatch=1024`, `mtp=true`, `vram_gb_override=4.7`) and
    `_MOE_EXPERT_COUNTS` entries in `backend/llama_config.py`.
  - Updated `nvidia-nemotron-3.5-bolt_e4b.json` (`draft_overhead_mib=950`,
    `dflash_draft_alternates` fallback for `dflash-NVIDIA-Nemotron-3.5-Bolt-E4B-Q8_0.gguf`,
    opt-in `spec_enabled_default=false`, cleared stale `vram_gb_override`),
    `twil_8b.json` (`num_ctx=16384`, `flash_attn=true`, `kv_cache_type="q4_0"`),
    `qwen3.6_35b-a3b-mtp.json` (`ubatch=1024`),
    `hermes3.6_..._mtp-apex-compact.json` (`ubatch=1024`),
    `lfm2.5_8b-a1b.json` (`5.1 GB`), and `qwen3.5_2b.json` (`2.0 GB`).
  - Added built-in filename-tag pins in `backend/llama_models.py` for Nemotron
    Unsloth/NVIDIA, `TwIL-8B-Q4_K_M-balanced.gguf`, and Cyber-Tiel-Coder.

### Fixed & Improved
- **Loader preflight, DFlash & GPU-first retry ladder:**
  - Added DFlash `p_min` / `fit` / preflight handling, accounted `mmproj` and
    extras in the context ladder, stripped `--fit` on MoE configs, reordered
    draft-drop and context-step retries before CPU/RAM fallback, calibrated
    `b12001` MoE profiles (`air:26b-a4b`, `groot:19b-a3b`, `hermes3.6`,
    `minicpm-v-4.7:35b`), and added `mellum2.1_12b-a2.5b-thinking.json`
    (`backend/llama_start_phases.py`, `backend/manager_load.py`,
    `backend/llama_vram_table.py`).
- **Per-port run locking, KV retention & slot pinning:**
  - Serialized concurrent LLM HTTP calls per port via `get_port_lock` and
    shared httpx connection pooling (`core/llm_transport.py`, `core/chat_run.py`,
    `core/subagent_lite.py`), pinned the active coder slot across inter-round
    calls (`core/agentic_tool_loop.py`, `core/duo_coder_preloop.py`), and
    capped Critic context requests to active slot capacity when co-located
    (`core/duo_runner.py`).
  - Raised default `duo_ubatch` and `llama_ubatch_size` from `256` to `512`
    (`settings_defaults.py`, `backend/llama_config.py`), set Research subagent
    (`subagent_lite_enabled`) default to `False` on fresh installs
    (`settings_defaults.py`, `core/subagent_lite.py`, `tools/definitions.py`,
    `static/app.js`, `index.html`), and suppressed thinking during context
    compression (`context/compression.py`).
- **UI, metrics & `/v1/chat/completions` parity:**
  - Renamed the coding mode button to `Code` (`Critic-Duo` & `Agentic`
    submodes), added inline Critic model selector (`#duo-critic-model-sel`)
    plus `duo_critic_ctx` wiring, synced Engine Twin controls (`llama_fit`,
    `llama_fit_target_mib`, `moe_cache_mib`), indexed Code selectors in `Ctrl+K`
    Feature Search, excluded `smoke_test` runs from `token_stats.json` UI stats,
    preserved multi-turn message metric footers, and added live planner decode
    metrics in the overlay (`static/app.js`, `index.html`, `routers/config.py`,
    `routers/vram.py`, `core/direct_runner.py`).
  - Fixed `/v1/chat/completions` direct mode to pass `model_overrides`,
    multi-turn conversation history, `temperature`/`max_tokens`, and real
    usage counts (`server.py`).
  - Fixed fresh-install `WorkspaceForceInvalid('')` (`RUN BLOCKED`) when
    `workspace` is empty and `workspace_force_ui=True` (`mode="chat"` /
    `"simple"` / `"auto"` / `"code_duo"`), passed `_run_settings` + active
    `mode` into `resolve_workspace()`, and surfaced `done.summary` on
    `blocked` runs in the UI (`utils/workspace_resolve.py`,
    `core/chat_run.py`, `static/app.js`).
  - Fixed duplicate `_createThinkBlock` declaration shadowing (`static/app.js`
    `_buildAgentThinkBlock(tid)`), synced `#h-models` with active direct/automap
    model changes, emitted `run_meta` before `_run_direct_tools`, and injected
    post-history active capability trails (`_append_direct_capability_trail`) so
    toggling Websearch or upgrading `direct_tools_tier` mid-chat takes effect
    immediately (`core/direct_runner.py`).
  - Added an isolated `default_workspace/` placeholder folder for workspace-less
    runs, Direct chats without explicit workspaces, and Telegram chats without
    `/workspace` (never exposing the install root's `AGENTS.md` or inheriting
    stale `last_used`/`env` projects in Direct mode, never overwriting
    `last_workspace.json`), added `GET /workspace/placeholder` +
    `POST /workspace/placeholder/clear` (`routers/core.py`), sidecar reset in
    `PUT /chats/{id}` (`routers/chats.py`), Web-UI/Telegram confirmation before
    `/new` or `+ NEW CHAT` wipes files in `default_workspace/`, `/workspace
    default` reset, accurate workspace labels in Telegram (`hivemind_gateway`),
    and updater/prune protection across `.gitignore`, `deploy/update_prune.ps1`,
    `deploy/updater.py`, and `deploy/install_linux.sh`.
- **Windows installer & LSP setup:**
  - Quoted `nvidia-smi` query flags against `cmd.exe` `for /f` delimiter
    splitting (`install.bat`, `update_llama.bat`), auto-seeded physical GPU
    VRAM defaults via `probe_hardware()[0]` with `vram_budget_gb` override for
    APUs (`install.bat`, `deploy/fetch_models.py`), suppressed extra shortcut
    pauses (`install.bat`, `create_shortcut.bat`), and added `NVSMI` path
    discovery, `-q` parsing, and `<= driver CUDA` compatible asset selection
    (`deploy/fetch_llamacpp.py`).
  - Added `[L] language servers only (LSP)` and `[1-9]` single-step selection
    (`[Y/N/O/L/1-9]`), expanded `[O]` optionals-only mode (`Routing Decider`,
    `LSP`, `SearXNG`, `Voice`, `Telegram gateway`), removed the auto-skip timeout
    on LSP prompts, added `A`/`all` pack selection + `rustup` via `winget` /
    Python `uv` `pylsp` fallback (`deploy/install_lsp_packs.bat`), resolved
    Windows standard LSP install dirs without engine restart
    (`infra/lsp_registry.py`, `infra/lsp_client.py`), and added the Step `[8/9]`
    TTS provider picker (`[W] Underdog Woof` recommended default / `[P] Pocket
    TTS` / `[B] Both`) in `install.bat`.

## [1.6.2] - 2026-11-17

Hardening release resolving remaining clean-install, fetcher, Windows/Linux
installer, in-place updater, prune, and packaging edge cases on top of `1.6.1`.

### Fixed
- **Clean-install defaults, safe profile gating & runtime backend sync:**
  - Deep-copied `DEFAULT_SETTINGS` and `DEFAULT_AGENT_CFG` on initial load so
    runtime mutations never alias factory defaults (`settings.py`), and
    propagated sanitized agent settings back into the live settings/pipeline
    config on startup (`server.py`).
  - Gated `apply_safe_profile_policy(..., workspace_root=...)` against actually
    installed models (`list_available_models()` + existing `models.json` files)
    so fresh installs without downloaded models do not receive unloaded matrix
    model pins (`hive_functions/safe_profile_policy.py`).
  - Sorted `_find_llama_server()` candidates by `(backend_match, build, cuda_ver)`
    across all backends (`backend/llama_config.py`) so newer foreign builds no
    longer shadow the configured `GPU_BACKEND`.
  - Added built-in `_BUILTIN_FILENAME_TAGS` fallback before `fetch_models.py`
    writes `gguf_filename_tags.json`, widened multimodal projector size
    matching to `e?\d+(?:\.\d+)?b` (e.g. Gemma E2B vs E4B), and restricted
    legacy un-suffixed `mmproj` fallback (`backend/llama_models.py`).
  - Fixed dead hyphenated Gemma keys in `routing/model_automap.py` and added
    executable directory `LD_LIBRARY_PATH` forwarding for POSIX STT subprocesses
    (`core/stt_engine.py`).
  - Pinned pure `DEVICE_LOCAL` Vulkan allocations on Windows
    (`GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM=1`, controlled by
    `llama_vk_disable_host_visible_vidmem` in `settings_defaults.py` and
    `backend/llama_start_phases.py`) to prevent WDDM from silently demoting
    ReBAR model buffers into shared system RAM (`15-21x` faster Vulkan decode on
    RX 6600 under GPU commit contention).
  - Passed `--spec-draft-ngl 999` for DFlash/DSpark speculative drafters and
    calibrated `kv_bytes_per_token=5120` on `nvidia-nemotron-3.5-bolt_e4b.json`
    so full 64K context fits accurately inside 8 GB VRAM pre-flight checks.
- **Downloaders & setup CLIs (`deploy/fetch_*.py`, `add_model.py`, `apply_model_defaults.py`, `recommend_models.py`, `backfill_speeds.py`):**
  - Enabled UTF-8 stdout/stderr reconfiguration across Windows CLIs without
    introducing broad exception debt.
  - `deploy/fetch_llamacpp.py`: honored `--cuda-version` during release resolution,
    handled HTTP 416 / oversized partials & `Content-Range` mismatch restarts,
    added case-insensitive `sha256:` verification and lock-safe `.old` rename
    swaps that fail cleanly on running `llama-server.exe` locks, filtered
    `existing_build(backend)` cleanly while searching nested bins, and supported
    Linux split `cudart-llama-...-ubuntu-cuda-*.tar.gz` runtimes.
  - `deploy/fetch_whisper.py`: mapped Linux/Ubuntu `blas` to
    `whisper-bin-ubuntu-x64.tar.gz`, added resumable retries with exact
    `Content-Length` validation, located binaries inside nested archive folders
    while preserving POSIX `.so` symlinks + executable bits, warned if
    `parakeet-cli` is absent, and enforced an 85% model size floor instead of a
    flat 50 MB check.
  - `deploy/fetch_models.py`: URL-encoded Hugging Face paths, added retry/resume
    recovery with pre-skip SHA256 verification and authenticated 416 `HEAD`
    checks, dropped unsafe cross-family `mmproj` fallback, guarded workspace
    mutation during `--list-only`, and ensured `--only-missing` checks remote
    sizes and projector files accurately.
  - `deploy/fetch_woof.py`: added retry backoff and strict `Content-Length`
    completion checks before atomic rename.
  - `deploy/fetch_decider.py`, `deploy/add_model.py`,
    `deploy/apply_model_defaults.py`, `deploy/recommend_models.py`,
    `deploy/backfill_speeds.py`: resolved user `uv`/`uvx` fallback paths,
    skipped secondary split-GGUF shards and kept `duo_critic_model` synced,
    added non-essential installed-model fallback + atomic `settings.json` writes,
    fixed MoE/split-GGUF VRAM estimation on clean boxes, and matched Linux
    `llama-server` logs + `logs/archive/`.
- **Windows installer, voice setup, launcher scripts & SearXNG (`install.bat`, `deploy/*.bat`):**
  - `install.bat`: added `-e --accept-package-agreements --accept-source-agreements`
    and `uv/install.ps1` fallback for `uv`, fixed `$null` User `Path`
    `.TrimEnd(';')` crash, cleared `VRAM_IN`/`PORT_IN`/`LSP_PICK` before
    prompts, added `--silent` on `msstore` Core Utils fallback, wrapped child
    installers in `HIVEMIND_NO_PAUSE=1`, and wired `:lsp_done`.
  - `setup_models.bat`, `deploy/check_optionals.bat`, `deploy/setup_voice.bat`:
    guarded apostrophes/paths (`DisableDelayedExpansion`), detected Underdog Woof
    + real Chromium install + Git Bash grep, always refreshed `BROWSER-MATCH`,
    fixed `--woof` chaining after `--tts`, `--help`/`-h` clean exit, CPU PyTorch
    index flags for Pocket TTS & decider, and isolated `test_installer_sim.py`
    home env vars.
  - `update_llama.bat`, `watchdog_engine.bat`, `stop_llama.bat`,
    `create_shortcut.bat`, `start_hivemind.bat`, `start_gateway*.bat`,
    `searxng.bat`, `deploy/install_windows.bat`, `deploy/install_lsp_packs.bat`:
    stopped running `llama-server.exe` locks, preserved `cpu`/`rocm` in
    `update_llama.bat`, fixed apostrophe-safe `WDMARK`, checked `Win32_Process`
    `CommandLine` before killing PIDs in `stop_llama.bat`, aborted startup cleanly
    on failed update exit `11`, validated SearXNG port + env passing + default
    secret rotation, created `%PROGRAMDATA%\HiveMind\Logs` with NSSM error
    tracking, and preserved session `PATH` across LSP registry refreshes.
- **Updater, Prune, Packaging & Linux installer (`update.bat`, `deploy/updater.py`, `deploy/update_prune.ps1`, `deploy/package_release.bat`, `deploy/install_linux.sh`):**
  - `update.bat` + `deploy/updater.py`: preserved caller working directory via
    `HIVEMIND_CALL_CWD` for `--zip`, placed conditional pause after final
    atomic `.update_new.bat` self-swap, excluded `voice_models`/`stt`/`tts-venv`/
    `learning_logs`/`update_removed_*` from `BACKUP_XD` and runtime subpaths
    in `APPLY_XF`/`APPLY_SUB_XF`, anchored runtime subdirs in `apply_cmd()`,
    ordered pre-release stages `dev < alpha < beta < preview < rc` consistently,
    flagged running HiveMind processes, surfaced failure diagnostics in
    `refresh_deps`/`run_prune`/`_run_rc`, fixed 90s stale `watchdog.marker`
    and null User `Path`, pruned legacy orphan files cleanly on first
    manifest-based upgrade, and cleaned temp state on early `--zip` errors.
  - `deploy/update_prune.ps1`: normalized paths, protected runtime subpaths
    without blocking `context/` or `learning/` code cleanup, verified
    `Move-Item` success, removed empty pruned directories, and avoided creating
    empty trash directories.
  - `deploy/package_release.bat`, `scripts/release_zip_report.py`,
    `deploy/install_linux.sh`, `deploy/hivemind.service`: expanded release leak
    checks, wired Linux `render`/`video` groups, synced runtime excludes
    (`voice_models`/`stt`/`tts-venv`/`soul.json`/`automations.json`), added
    Chromium Playwright setup, injected `HIVEMIND_GPU_BACKEND` into the systemd
    unit, and raised service `MemoryMax`/`TasksMax`.
- **Search, UI & documentation alignment:**
  - Feature Search (`static/app.js`, `static/feature_search_core.js`): routed
    the 15 Voice entries cleanly to `#p-configs` (instead of `#p-agents`),
    replaced broken `configs` element IDs with real control IDs, added the
    `#p-automations` panel/tab and `#vision-accordion` / `#moe-model-select`
    entries, resolved `#duo-img-planner` vs `#duo-planner-toggle` dedup
    collision, removed retired `AutoMap` / `cosette` / `lfm2.5:2.6b` references,
    expanded DE/EN aliases, and wired `#chat-search-input` in `index.html` +
    `static/app.js` to `GET /chats/search` (sorted by `updated_at` in
    `routers/chats.py`).
  - Websearch & code search: fixed `searxng.bat external <url>` rejecting URLs at
    port validation, allowed `configure(language="")` in `tools/websearch.py` +
    prevented `_wiki_direct` from hijacking explicit non-Wikipedia `site:`
    queries, stopped `_inline_tool_search_code` from falling back to `findstr /i`
    on clean zero-hit `rg` runs, filtered secrets before line capping, pruned
    `.git`/`.venv`/`node_modules` in `_inline_tool_find_files` and
    `_python_content_search`, hardened `infra/mcp_server.py` `tool_search_code`,
    and forwarded `lsp_forward_workspace_settings` in `tools/handlers/lsp.py`.
  - Documentation refresh (`README.md`, `docs/guide.md`, `docs/architecture.md`,
    `docs/settings.md`, `docs/voice_setup.md`, `docs/voice_licenses.md`,
    `docs/privacy.md`, `docs/gateway_setup.md`, `docs/integrations.md`,
    `docs/lsp.md`, `docs/mcp.md`, `docs/mcp_client.md`,
    `docs/huggingface_token.md`, `CONTRIBUTING.md`, `AGENTS.md`, `bench/` docs):
    updated catalog counts/sizes (`17` models / ~106 GB), installer/updater/script
    details, Telegram/Voice/LSP/MCP/Privacy facts, and architecture accuracy.

### Tests
- Added standalone regression suite
  [tests/test_installer_updater_1_6_2.py](tests/test_installer_updater_1_6_2.py)
  registered in `tests/run_regressions.py`, and updated `tests/test_bat_encoding.py`,
  `tests/test_feature_search_coverage.py`, and `tests/test_update_flow_audit.py`.

## [1.6.1] - 2026-11-16

Consolidated 1.6.1 release combining Image Processing UI/backend coherence,
mid-load Vulkan slot aborts, adaptive MoE CPU-expert offloading under tight VRAM,
Windows installer/updater fixes, opt-in local CPU TTS via Underdog Woof,
Websearch/SearXNG quality & reliability fixes, long-term memory extraction
fixes, and repository root cleanup on top of `1.6.0`.

### Added & Improved
- **Coherent Image Processing & docs refresh:** Unified multimodal/preprocess
  handling across Direct, Code Duo (`resolve_image_plan`, `duo_steer_images_policy`,
  sentinel suppression), dynamic Agentic handoffs (`core/chat_run.py`), role
  selection (`routing/model_automap.py`), planner image attachment
  (`hive_functions/planner.py`), and Image Processing UI settings/descriptions
  (`index.html`, `static/app.js`, `settings_defaults.py`, `docs/settings.md`),
  alongside an updated landing page (`README.md`) and hardware/catalog guide
  (`docs/guide.md`).
- **Adaptive MoE CPU-expert offload & VRAM accuracy:** Added override-aware
  `vram_of_moe(..., n_cpu_moe=...)` / `moe_base_gb_for_experts`
  (`backend/llama_vram_table.py`, `routers/vram.py`) and
  `_auto_step_moe_cpu_offload()` in `backend/llama_start_phases.py` to scale
  `--n-cpu-moe` up to GGUF `block_count` when live GPU VRAM is tight.
- **CPU PyTorch decider setup & HF cache parity:** `deploy/check_optionals.bat`
  and `install.bat` now install `gliner2[local]` against the CPU PyTorch wheel
  index, install packages before `deploy/fetch_decider.py`, and recognize
  Hugging Face cached `fastino/GLiNER2.5-Decide` weights written by
  `install.bat`.
- **Optional Underdog Woof TTS backend (`ConwayResearch/Underdog-Woof`):** Added
  opt-in pure-NumPy int8 CPU synthesis (~40.6 MB, no PyTorch, no Hugging Face
  token required; Voice by Underdog Woof, `Underdog Non-Commercial License 1.0`)
  with voices `juno` and `mira` alongside the default Pocket TTS backend
  (`settings_defaults.py` `tts_backend`, `deploy/fetch_woof.py`,
  `core/tts_woof.py`, `core/tts_engine.py`), `GET /tts/voices` + `POST /tts/fetch`
  (`server.py`), Voice card backend selector / Download button / Underdog Woof
  links (`index.html`, `static/app.js`), `deploy/setup_voice.bat --woof`,
  `voice_models/` updater preservation (`deploy/updater.py`,
  `deploy/update_prune.ps1`), voice/privacy/settings documentation, and
  regression coverage (`tests/test_tts_woof.py`).
- **Repository root cleanup:** Moved `RELEASE_NOTES_*.md` files into
  `docs/releases/` and excluded them from release ZIP archives via
  `.gitattributes` (`CONTRIBUTING.md`, `deploy/bump_version.py`,
  `deploy/prepush_check.ps1`).

### Fixed
- **Websearch quality, relevance & SearXNG engines:** Converted legacy
  `"bing,duckduckgo"` + `"all"` pins to clean defaults (`settings.py`), enabled
  `duckduckgo web` + `yahoo` while keeping CAPTCHA/fallback-spam engines off in
  `searxng-config/settings.yml.example`, added URL tracking-param stripping +
  cross-engine deduplication, strict `site:` / `-site:` enforcement,
  query-overlap relevance filtering/ranking (rejecting zero-match fallback
  junk), automatic rescue fallback on CAPTCHA/rate-limited default engines,
  and accurate numbered hit counts in the UI tool summary (`tools/websearch.py`,
  `static/app.js`, `tests/test_websearch_quality.py`).
- **Memory Write (`nothing stored` on explicit `"remember that"` prompts):**
  Suppressed extraction-phase thinking noise before memory parsing, added a
  note-text fallback when structured extraction returned empty, and emitted the
  shortcut agent envelope cleanly (`context/chat_util.py`,
  `core/chat_shortcuts.py`, `hive_functions/pipeline.py`,
  `tests/test_memory_routing.py`).
- **240s slot-load deadlock & cross-task slot kill:** Added `SlotAbortedError`
  (`backend/llama_manager_utils.py`), generation-fenced `ModelSlot.abort_wait()`
  (`backend/llama_slots.py`), `force_kill_all()` wake-up
  (`backend/manager_health.py`), and ownership checks around `_vulkan_init_sem`
  and `ensure_loaded()` (`backend/llama_start_phases.py`,
  `backend/manager_load.py`) so cleared/killed loads unwind immediately instead
  of spinning 240s, falling back to `--n-gpu-layers 0`, or evicting a newer
  task's slot.
- **Pre-Flight VRAM MiB calculation:** Fixed missing `* 1024` MiB conversions
  for `_current_own` and `_min_needed` during slot Pre-Flight checks in
  `backend/llama_start_phases.py`.
- **Clean-install & updater decider/watchdog errors:** `watchdog_engine.bat`
  now creates `%LOCALAPPDATA%\HiveMindGateway` before logging and ignores absent
  `settings.json` cleanly; `deploy/check_optionals.bat` verifies
  `import torch, gliner2; from gliner2 import AutoExtractor` after `uv pip install`
  with an automatic `--reinstall` repair pass instead of printing `[OK]` on
  broken `.venv` imports.
- **TTS Speed/Volume UI wiring & dual-engine parity:** Fixed the `0 %` volume
  falsy-zero display bug, `#tts-speed-inp` reload sync and `[0.8, 1.5]` clamping,
  live audio volume updates while speaking, and dual-engine WSOLA speed hints
  (`index.html`, `static/app.js`, `tests/test_tts_and_model_wiring_fixes.py`).
- **Automap MoE/size scoring & model catalog/profile cleanup:** Fixed boundary
  parameter parsing, calibrated VRAM lookups, and small-role scoring in
  `routing/model_automap.py` (preventing 35B MoEs from mapping to `refiner` or
  `judge`); expanded quant/variant profile walkback in
  `model_configs/models_registry.py` and MoE prefix matching in
  `backend/llama_config.py`; added missing profiles for `lfm3:1.7b-qad`,
  `ternary-bonsai-2:27b`, `lfm2.5:8b-a1b`, `spark-x2.6:4b-uncensored-gsq-rco`,
  `qwen3.5:9b`, and `nvidia-nemotron-3.5-bolt:e4b` (with `draft-dflash`
  speculative drafter support in `backend/llama_start_phases.py` /
  `backend/manager_load.py` and `dflash` exclusion in `backend/llama_models.py`,
  plus `--lazy-mode off` for non-large-MoE `mmap` loads); aligned `lfm3-omni:2b`,
  `gemma-4`, `hermes3.6`, `minicpm-v-4.7`, and context defaults with official model
  cards; consolidated the installer catalog (`deploy/fetch_models.py`,
  `docs/guide.md`, pruning `minicpm5:2b-sharp-q4`, redundant non-MTP
  `qwen3.6:35b-a3b-ud`, and 15 obsolete model JSONs).

## [1.6.0] - 2026-11-15

Dedicated 1.6.0 release unifying capability-agnostic GGUF drop-in discovery
alongside catalog updates, Direct/Duo/Agentic transport & verification-gate
hardening, security & runtime containment, scheduler hardening, and Linux/Colab
benchmark parity.

### Added & Improved
- **GGUF drop-in discovery & catalog refresh:** Extracted
  `backend/gguf_meta.py` to inspect GGUF metadata, multi-part shards
  (`-NNNNN-of-NNNNN`), and paired `mmproj` projectors safely across shared model
  directories; added quant-variant profile fallback and isolated cached model
  profiles via `deepcopy` in `model_configs/models_registry.py` so capabilities
  follow detected metadata/profiles rather than parameter counts; refreshed the
  installer catalog (`deploy/fetch_models.py`, `docs/guide.md`, adding
  `twil:8b`, `air:26b-a4b`, and `qwen3.6:35b-a3b-mtp` and replacing the old
  `hermes3.6` default).
- **Duo verification gate & contract extraction:** Added post-edit verification
  depth gating and smoke-check enforcement (`core/duo_task_complete_gate.py`,
  `core/duo/preflight.py`, `core/tool_exec_helpers.py`, `core/tool_executor.py`),
  cross-edit failure streak tracking (`core/duo_runner.py`,
  `hive_functions/loop_machine.py`), workspace/src `PYTHONPATH` injection in
  `tools/handlers/exec_tools.py`, head+tail output preservation, and expanded
  Polyglot contract v2 extraction (`bench/import_polyglot.py`,
  `bench/runner.py`).
- **LLM transport & runtime reliability:** Extracted `core/llm_transport.py` for
  shared non-streaming/streaming payload normalization (`cache_prompt`,
  `preserve_thinking`, `thinking_budget`), prompt-only `usage_meta` reporting in
  Direct/Chat runs, idempotent Duo in-flight slot cleanup, Linux `mmap+mlock`
  down-grading when RLIMIT/RAM is tight, and `subagent_lite` / UI state sync.
- **Tools & scheduler:** Made `subagent_research` a toggleable `[+Subagent]`
  optional alongside `[+Websearch]` and `[+Git]` on `duo_core` (18 base +
  `+Subagent` = 19 default), streamlined `duo_lean` to the **8 orthogonal core
  tools** (`read_file`, `edit_file`, `write_file`, `search_code`, `find_files`,
  `run_bash`, `run_tests`, `task_complete`) with aligned prompts and gates
  (`tools/definitions.py`, `hive_functions/prompts.py`,
  `core/duo_task_complete_gate.py`), extracted target file paths for
  `apply_patch` `patch`/`diff` headers in `_approval_call_key` /
  `_norm_write_path` (`tools/runner.py`), fixed `apply_patch` EOF/newline parsing
  and `auto_test_note` settings propagation, and closed `SchedulerManager`
  spawn/fire race conditions.
- **Context KV-cache, Auto routing & Repo-Map deltas:** Appended editor context
  to preserve byte-0 prompt caching (`context/chat_util.py`), added
  `cache_horizon` tail-first eviction and post-shrink `guard_tokens` / stale real
  token resets (`context/compression.py`, `core/duo_ctx_meter.py`), attached
  top-level symbol deltas at each compression in `append_repo_map_delta`
  (`[REPO-MAP-DELTA — changed since the pin]`, `core/repomap_pin.py`), broadened
  `RepoIndex` identifier splitting and
  multi-language symbol indexing (`context/repo_index.py`), fixed
  `mode="auto"` routing when `duo_agentic_mode=true`
  (`core/chat_route_decision.py`, `routing/decider.py`), added `pause_gate` in
  `ToolLoop` (`core/tool_loop.py`), and gated `run_peer_ratings` behind
  `use_learned` (`core/direct_runner.py`, `hive_functions/pipeline.py`).

### Security & Privacy
- **Native secret-path denylist, MCP CSRF & workspace containment:** Enforced the shared
  secret-file denylist (`.env`, SSH/TLS keys, credentials, cloud/token configs)
  across native `read_file`, `list_files`, `find_by_name`, and `search_code`
  tools (`utils/file.py`, `tools/handlers/file_ops.py`,
  `tools/handlers/code_intel.py`), added Origin/Content-Type CSRF checks and
  `tool_shell` secret env scrubbing to `infra/mcp_server.py`, validated `run_tests` `paths`/`targets`
  arguments via `Path.relative_to` containment against workspace escape
  (`tools/handlers/exec_tools.py`, `hive_functions/test_runner.py`), and
  stripped unowned `conftest.py` files before installing hidden tests
  (`bench/runner.py`).
- **Supply-chain, model-store & installer hardening:** Switched `deploy/updater.py` release
  digest checks to fail-closed (`sha256:` verification required with no override
  when digests are missing or mismatched), pinned `llama.cpp` release tag `b12001`
  in `deploy/llama_build_pin.txt` (with `--tag` / `--latest` overrides),
  fixed Linux/Ubuntu key matching in `deploy/fetch_whisper.py`, pointed
  `deploy/install_windows.bat` NSSM setup at `.venv\Scripts\python.exe run.py`,
  and validated `model_configs` agent/model identifiers against path traversal.

### Fixed
- Reused warm/direct model slots with a 4k context cap for `_handle_memory_request`
  (`hive_functions/pipeline.py`) so memory shortcuts do not cold-load large judge profiles,
  and auto-refreshed dead MCP connections before scheduled runs (`scheduler/manager.py`).
- Guarded `_phase_claim` peer-slot eviction in `backend/llama_start_phases.py`
  to skip `_loading` peer slots (preventing concurrent weight-load thrash) and
  initialized `complexity` before the Stats closure in `core/chat_run.py` so
  intent-agent early exits complete cleanly without `UnboundLocalError`.
- Bounded `context/compression.py` message-merging with a `not _partial` guard so
  truncated/partial user turns are not coalesced unexpectedly.

### Benchmark Harness & Tests
- **Colab autopilot & external suites (3×3 per-run cells):** Removed `.approaches`
  solution spoilers from Polyglot tasks, enforced anti-cheat workspace isolation
  (`bench/runner.py`), lowered `requires-python` to `>=3.12,<3.15` for
  Linux/Colab compatibility, added automatic server restart on commit change in
  `bench/external/rent_bootstrap.sh`, and expanded
  `bench/external/hivemind_bench_colab_autopilot.ipynb` with dedicated per-run
  cells across **3 Suites × 3 Runs** (Core 23 tasks, Aider Polyglot 34 tasks,
  DeepSWE 3 real-world repo tasks — configurable for any local model), live 45s
  heartbeat/`[progress]` status, `STATUS_OVERVIEW.txt` deadlock age checks, and
  clean post-save pipe exit. Covered by **386/386** standalone regression suites.

## [1.5.6] - 2026-11-12

Maintainability sprint on top of 1.5.5, plus targeted routing and runtime
fixes found by live tests and the 2026-11-07 deep audit.

Routing: a persisted agentic mode no longer hijacks short read/list prompts
into Code Duo (`is_simple_tool_prompt`, coding verbs veto); explicit
`agentic_force` and explicit modes still win. The legacy tool route shares
the direct-tools prompt rules, uses `direct_tools_max_rounds` (1..300) and
nudges one identical repeated tool call, so a read-only task ends with an
answer instead of `max_tool_rounds`.

Tools: the coder now defaults to `duo_core` (18 advertised tools: 17
read/edit/run/test tools + LSP diagnostics; the 19th set member `send_file`
is request-gated; ~2.8k schema instead of ~5k); `duo_coder_tool_tier=full`
opts into git/web/MCP/browser/LSP extras. Direct gains a `research` tier
(web + read/search, no write/exec) and defaults to `readonly`. Writes now
warm the language server in the background (`lsp_auto_warm_on_write`) and
attach diagnostics autonomously; when the LSP is unavailable, the existing
pyright/per-language lint block stays as the fallback, and when the LSP ran
it replaces that block. The 3 s wait is bounded and failures stay silent.

Runtime: slot eviction kills off the event loop (`_evict_lru_async`), the
Windows process-count probe runs in a thread, and `tzdata` moved from the
dev group into the shipped dependencies so named timezones work on a fresh
install. Tool-loop requests set `cache_prompt`, and the direct prompt tells
the model to answer without another tool call when it is done (fewer
re-sent rounds).

Ask-user: the card no longer runs its own 30 s auto-answer timer; the engine
governor is the single source, so one question can never receive two
autonomous answers. The card checkbox still persists the global setting.

Direct run control: `/pause` now works on plain direct streams (A1) — the
runner gates at every safe boundary (before a model round, at token chunks,
where the suspended upstream backpressures llama-server), `/pause-state/
{chat_id}` becomes active and `/resume` continues; an abort during the pause
ends the run as `aborted`. Mid-run steering also reaches pure direct runs
(A2): a steer queued before the answer rides into the prompt, one queued
during the answer gets a bounded continuation round (assistant answer +
`[OWNER STEER]` message, max 2 continuations) so the model sees and answers
it; steers arriving after the last boundary still deliver after the run.
The UI shows plain "Run paused/resumed" dividers for direct runs (no chunk
counts).

Frontend: all `localStorage` access goes through `_hmStorageGet`/
`_hmStorageSet`. Browsers that block cookies/storage (Firefox throws
`SecurityError: The operation is insecure`) no longer get a frontend-error
toast on every load; the panel-width and perf-bar preferences simply fall
back to their defaults.

Benchmark: new `bench/` D1 harness (HiveMind direct/duo, Aider, Hermes, Pi;
raw/raw_files remain opt-in diagnostics only) with a 21-task starter corpus
and hidden, tamper-proof tests. It is developer-only and export-ignored.
First full core-tier comparison
(2026-11-09, one run/cell): core coder and Aider both pass 19/21; coder
54.3 s / 66,089 tokens per cell vs. Aider 22.1 s / 970. The core tier costs
~39 % fewer tokens than the 2026-11-08 full-tool run (108,378/cell) with the
same 19-20/21 quality band. The detailed run notes stay local, outside the
repository. A later three-way run added
`duo_lean` (10 tools): it tied at 19/21 but was slower (52.7 s vs. 35.8 s
median) and saved only 3.1 % net tokens, so `duo_core` stays the coder
baseline. The clean rerun after the GPU/VRAM reload: **HiveMind 20/21
(95.2 %), Aider 18/21 (85.7 %), median 27.7 s vs. 20.9 s, net 76,652 vs.
20,350 tokens** (Aider-only 0, HiveMind-only 2, McNemar p=0.5).

External anchors: `bench/tasks_polyglot` imports a fixed 10-task Python
subset of the Aider/Exercism polyglot benchmark with hidden tests (all
validated red-before/green-after). `bench/external/deepswe_qwen36.sh` and
`deepswe_qwen36_colab.ipynb` run a 5-task DeepSWE subset against the
official Qwen3.6-35B-A3B UD-Q4_K_XL with HiveMind's sharp template; the
profile now uses that template too.

Live verification: `tests/live_smoke.py` now passes Direct and Duo end to end
(Duo writes `hello.py`, runs the check, calls `task_complete`; 36.8 s). The
8k-context guard was fixed (no duplicated system prompt, calibrated 1.05
factor, context-aware minimum budget); `--ctx 8192` now passes in 29.2 s
without compression storms. The smoke default remains 16k.

Coder efficiency: tiny top-level workspaces (≤4 text files, context-scaled
cap) are pre-seeded into the first coder message, so round 0 can edit instead
of `read_file`. When the pre-seed produces nothing (deep/multi-file repos),
a bounded repo-index walk ranks nested files against the task text and the
first coder message gains a compact signature-hint block (path + size + top
symbols, never full contents; empty/no-match queries add nothing and the
≤4-file pre-seed bytes are unchanged) — `duo_deep_retrieval` disables it;
`WOULD_DROP_SYMBOLS` now includes the original definition line
(`Keep definition: MODE = "prod"`), which targets the `multi_config` retry
loop. MoE prefill keeps the full `--threads-batch` while decode keeps the
physical-core `--threads` split. Covered by 380/380 regression suites.

Audit batch: B3/B8 behavior coverage was added for `pipeline_runner`,
`chat_run`, `llama_start_phases`, `_pre_explore` and `manager_load` (the
pipeline suite found and fixed an abort-before-round-1 `UnboundLocalError`).
C4 adds `deploy/bump_version.py` (version.py + server anchor + pyproject,
`--dry-run`/`--check`); C5 adds an opt-in integration matrix for Telegram,
STT/TTS, vision, SearXNG, MCP and send_file. D1 adds relative-gain/net-token
reporting; D2 adds the incremental repo index + query-selected preseed plus
deep retrieval (bounded nested walk ranking signature hints into the coder
prompt; `duo_deep_retrieval*` / `duo_index_max_*` knobs); D3 adds batch
multi-edit (`edits=[...]`, one atomic write); D4 scopes `run_tests` through
the testmap (`duo_selective_tests`); D5's Job-Object sandbox was already
wired; D6 adds chat-scoped outcome hints (status only); D7 adds
`/git/diff`, checkpoint listing/restore and the panel; D8 adds the Claude
Code/Codex adapter scaffold. Residual: the D2 eval A/B backing
"fewer tokens at same or better success", D3 multi-file dependency
ordering, hosted C3 cron and real C5 credentials.

Dead code and single sources of truth: `_plan_state` slot transport,
`_dump_for_test`, 11 unused preflight re-exports, the `core/duo` package
re-exports and the `_pipeline_chat_stream` server shim are gone; the version
regex lives in `core/version.py` (updater + update_check import it); the
`server.py` compatibility anchor keeps the ≤1.5.5 updater able to read the
version for the next upgrade.

Structure: `duo_runner` shed the pre-loop model/VRAM/evict block
(`core/duo_coder_preloop.py`, -571 lines) and the task-complete verify gate
(`core/duo_task_complete_gate.py`, -190); `chat_run` replaced 13 nonlocals
with `RunTokenLedger`/`PrefetchCoordinator` and moved the inline tool route
to `core/chat_tools_route.py`; the `dir()`/`locals()` probe class is gone.
A post-split audit (2026-11-08) restored Guard-C telemetry
(`slot_ctx_floor_stop` now crosses the loop-guard seam) and the AUTO-STOP
drop diagnostics in the epilogue carry, removed dead round-input carry
reads, and extended `test_duo_split_integrity` to reject any `ps.carry` key
a helper reads without its call site passing it. Both deferred back-import
cycles are gone: `_history_budget_tokens` lives in `core/llm_stream.py`
and `duo_finalize`/`duo_finalgate` import resume/project-state helpers from
their canonical modules instead of `duo_runner`. Eleven verified dead
top-level names and two dead split-state fields were removed. The same
audit removed AST-verified dead stores from `run_code_duo`, extracted its
55-line TOOL-CALL-MISS diagnostic into a behavior-tested pure logging
helper, folded the byte-identical emergency-evict block into one bounded
two-pass loop, and merged the duplicated empty-answer branches — 3,604 →
3,492 lines without a new state object. A second pass removed the
remaining dead local unpacks in the split helpers and replaced the
0.90/0.70/0.62 eviction magic numbers with named `ctx_guard` constants.
The malformed/truncated tool-call policy now lives in
`_plan_dropped_tool_retry` (small result object, 4 behavior checks) instead
of 50 inline lines in the no-tool-call branch. The text-only/empty-answer
ladder moved to `_plan_text_only_round` (soft check, summary acceptance,
zero-activity nudge, empty retry; 6 behavior checks). Both helpers and
their small result objects now live in `core/duo_policies.py`; `duo_runner`
shrinks by another ~130 lines while `run_code_duo` keeps only the calls and
loop control. The grace-round gate and the shared post-chunk auto-test
policy moved to `core/duo_round_gate.py` (22 behavior checks); the runner
retains only `_di`/mark/break bookkeeping. The round-finish rollback/override
status policy moved to `core/duo_finish_round.py` (20 behavior checks), and
the repeated advance trio is one runner-local closure. The 111-line
PlanTracker round block moved to `core/duo_plan_round.py` (12 behavior
checks, including a fixed stall-counter f-string). The CTX-FULL tool-budget
ladder (4x stop / storm-guarded force compression / tiny-budget fallback)
moved into the same gate module. Truncated-write salvage moved to
`core/truncated_write_salvage.py` (6 behavior checks). The ctx-meter/SWA
round moved to `core/duo_ctx_meter.py` (8 checks). Explore-only detection + write reset
moved to `core/duo_explore_gate.py` (6 checks). The `[WRITE-TRUNCATION]`
diagnostic moved into `core/duo_policies.py` (behavior-tested). Seven state
dataclasses moved next to their helper modules (epilogue, round-input,
inloop-planner, dtool-setup, compress-cycle, finalgate, finalize). The
coder-POST wait/result seam moved to `_duo_coder_post_wait`; the evict/mask
decision moved to `core/duo_ctx_meter.py`; the DEBUG message-signature
diagnostics moved to `core/duo_helpers.py`. `duo_runner.py` is now 5,001
lines and `run_code_duo` 2,936 (from 5,934 at 1.5.5).

Runtime hardening: AgenticToolLoop now reuses the F3 5xx policy (500/502/504
max. 3 attempts, context-overflow bodies never retried; 408/429/503 keep the
long retry), and `ToolLoop` intersects phase tools with the mode tier when
`tool_mode` is set (phase-only behavior unchanged). LSP auto-diagnostics and
warm-on-write now verifiably honor the per-run settings snapshot, with the
missing-snapshot fallback test fixed. The UI sends `direct_tools_tier`,
`duo_coder_tool_tier` and `lsp_auto_diagnostics` with the request, so a
just-changed dropdown cannot race the async settings write.

Live smoke: `tests/live_smoke.py` runs a Direct answer and a Duo tool-layer
file write against a running engine, with the tool-round/budget pins needed
for small contexts. The earlier run passed both (Duo wrote, checked and
called `task_complete`); the latest local re-run was blocked because ComfyUI
held ~7 GB VRAM, so the manager correctly refused the coder load. Re-run on
a free GPU before quoting a fresh Duo smoke time.

The same audit caught two split regressions: the C2 preloop constructor no
longer received `duo_coder_sys`, so the helper rebuilt the coder prompt
from `""` and overwrote the base/dynamic/image/follow-up hints; and the
final-cleanup seam never synced `_project_state_run_counted`, so
`ProjectState.total_runs` was incremented twice per duo run. Both are fixed
and pinned by `test_duo_split_integrity`. Dead `_plan_tracker` and
`session_out` state fields were removed.

Efficiency: tool-call sanitizer scans only new messages (two reset points),
the prefill meter reads a 64 KB tail instead of the whole slot log, the
long-run diagnostics cache the newest slot-log path for 30 s, `/vram/log`
runs off the event loop, and the critic reads at most 2000 chars per written
file.

Patch-native editing: `apply_patch` takes a unified diff for one or more
files in a single tool call. The parser tolerates line drift, enforces
unique context matches, validates every path (`..`, absolute, drive-letter,
UNC and symlink escapes rejected) and writes every file atomically in patch
order; a write failure rolls the already-written files back from captured
originals. The old `old_text/new_text` and `edits=[...]` APIs are unchanged,
so the model only sends the diff instead of whole-file rewrites. Optional
`duo_auto_test_on_edit` runs the mapped tests in the same tool turn (mapped
tests only, bounded timeout plus per-run cap and signature dedup), and
`_compact_stale_edit_payloads` replaces old edit payloads in history with
an `[applied diff: path (+X/-Y)]` stub after the stale mass exceeds 12k
chars, keeping the last two rounds intact. Covered by `test_apply_patch`,
`test_auto_test_on_edit` and `test_edit_history_compact`.

35B performance: a large MoE GGUF (>12 GB) no longer inherits a global
`llama_mlock=true` as `mmap+mlock` (locked expert pages paged in from NVMe
and measured up to 4.7x slower decode); the profile and RAM guard still
decide, and `llama_mlock_skip_large_moe=false` restores the old behavior.
MoE models can raise the ubatch per profile (`"ubatch": 512/1024`) or via
`duo_ubatch_moe`, but only when the VRAM pre-flight fits the larger compute
buffer, with a baseline fallback otherwise. Text-only loads skip the vision
projector (`vision_mmproj_always=true` restores always-attach), and slot
matching canonicalizes `:latest`/`#N` plus casing so role switches no longer
reload a resident model.

Benchmark: the core harness now runs HiveMind `duo`/`duo_full`, Aider,
Hermes and Pi against the same hidden tests, and all adapters share
`_agent_timeout_s`, so one cell cannot get a longer budget than another.
Raw/raw_files are no longer default conditions or report rows. The Colab
autopilot runs 3 core rounds with the 4B model, then the 34-task Aider
Polyglot suite, with optional 35B and DeepSWE cells, per-cell atomic Drive
sync, `--resume`, intermediate status lines and a token-accounting caveat
(HiveMind/Hermes/Pi exact-ish, Aider rounded and cache-blind).

Post-audit fixes (2026-11-12): model profiles now resolve trailing `#N` /
`:latest` aliases and mixed casing instead of corrupting the key; pin
clearing uses the same canonical name; image_url parts (direct steers,
compressed histories) request the projector; every coder health/retry reload
preserves the vision choice; a non-numeric `duo_tool_thinking_budget_cap`
is ignored instead of crashing an active run; the MoE ubatch raise is
decided in the real pre-flight (after eviction/reclaim, gate-aware) with a
baseline fallback; a benchmark abort reaches direct runs and the planner;
Pi's no-JSON retry only fires on a rejected `--mode` flag; a missing
aider/hermes/pi binary aborts before the first cell instead of writing FAIL
rows into the resume checkpoint; overlapping checkpoints dedupe by cell
timestamp; the cell cap reserves real check time; the llama URL probe covers
slot 8103;
and the Cyber-Tiel-Coder profile uses the GGUF-visible base key so its MoE
sizing and flags apply again. `test_bench_external` is registered in the
gate (380 suites), CONTRIBUTING.md is export-ignored, and the Colab cell no
longer mixes `subprocess`/`_subprocess` or writes a Drive log without an
OSError fallback.

CI and quality: Python 3.14 in both workflows, `windows-full` runs
`--ci-subset --jobs 2` with an exclusive lane for socket/LSP suites,
checkout-safe guards in the five environment-dependent suites, ruff target
3.14, behavior suites for updater/vision-pre/start-phases, and a pyright
baseline lowered from 191 to 1 (0 NEW).

## [1.5.5] - 2026-11-05

Maintainability release on top of 1.5.4. The model registry audit fixes are
in: models.json is merged instead of rewritten (manual registrations survive
a scan), a single `invalidate_caches()` call drops every model cache,
`force_refresh` really rebuilds the index, the picker dedup prefers the
manifest/profile name over the longest parsed alias, ghost override keys
whose file is gone are no longer listed, quant-alias collisions fall back to
numbered aliases instead of dropping a file, `save_model_mapping` is atomic
and refuses llama.cpp slot ids, and `add_model` stores absolute paths.

Repo maintainability: `DEFAULT_SETTINGS` moved to `settings_defaults.py`
(pure data, no I/O; settings.py re-exports it), the regression runner runs
suites in parallel (6 workers — the full gate dropped from ~18 minutes to
under 2 minutes; `--jobs 1` restores the old behavior), and the settings-docs
generator is split-aware. Dead code removed from `fetch_models.py`
(`_sha256_of_file`, `ESSENTIAL_SKIP_KEYS`) and the stray `.orig` files are
gone.

## [1.5.4] - 2026-11-05

Automations: scheduled agent runs are now owned by the engine, not the
Telegram gateway. Each automation stores a prompt, a schedule (`every`, `once`
or `daily`), mode, tools tier, workspace and an overlap policy. It fires as a
normal engine run into its own `⏰ <name>` chat, so the transcript, run journal
and UI behave like an interactive run. A single scheduler lane never starts a
scheduled run while another run is live: `skip` is the default, `queue` holds
at most one pending fire per job, and a queued fire runs when the lane frees.
The UI has an Automations tab with create/edit/run-now/pause/delete and recent
run history. Automap is removed from the mode selector (old `mode=automap`
presets map to `auto`; engine support stays for compatibility).
An audit pass hardened the scheduler: fires target the actually bound
port, a job edited during a long run is not corrupted, zombie one-shot
jobs are swept, `PUT` validates like `POST`, shutdown aborts an
in-flight automation run, and the editor uses the standard dark form
controls.

Chat auto-save is serialized, so two saves can no longer create two chats
before the first one has an id. "Retry in new chat" is hidden after a
first-turn failure, where it only produced duplicate one-message history
entries. The Windows LSP install step refreshes the machine/user PATH before
its self-test, so a freshly installed clangd is detected instead of reported
as missing.

This release also includes the re-published 1.5.3 fixes: Python tools use the
engine or workspace interpreter instead of a bare `python` from PATH,
`run_bash`/`run_tests`/background jobs get the venv Python on PATH, the
destructive gate only treats absolute-path writes as destructive (read-only
file inspection no longer asks), and the Windows installer/updater persist
uv's `.local\bin` on the user PATH.

Update discovery and installer visibility: a cached "you are current" result
now expires after 4 hours instead of 24, so a release published after a
machine's daily check is offered on the same day (an "update available"
verdict keeps its 24-hour no-re-nag window). An offline machine says so in
one line — either "check skipped (offline)" or a stale-cache notice — instead
of silently skipping. The installer and updater print an `[OK]` line after
every step, so a stalled step is visible.

Coder prompts pin the platform on Windows (paths look like
`C:/Users/...`, `/Users/...` is macOS), point at the preinstalled browser
tool instead of Playwright installs, and tell the model to validate JS with
`node --check` rather than Python's `compile()`. `install_package` refuses
Playwright installs with the same pointer instead of running a doomed
download.

## [1.5.3] - 2026-11-04

Hardening release on top of 1.5.2. Telegram documents are binary-safe again:
secret redaction decodes known text types (UTF-8, UTF-16 and legacy
single-byte) and leaves binary payloads untouched, so PNG, PDF, DOCX and ZIP
bytes reach the phone unchanged. Own phone runs poll the pending
approval source, so approval cards appear while the engine is paused;
ask_user questions are relayed as questions with free-text answers; `/stop`
suppresses late cards and a late duplicate staged approval frame is ignored;
an expired engine-side pause clears the phone latch instead of swallowing the
next message, and a gateway restart leaves an ask question to its timeout
instead of answering the literal "3". A non-2xx abort is reported as a failure
instead of "Abort sent"; and `/purge` parses the engine body instead of
formatting an httpx.Response. Phone runs adopted as a mirror after a gateway
restart can deliver `send_file` to the phone too, and
a gateway restart keeps the phone chat unless
`HIVEMIND_GATEWAY_FRESH_CHAT_ON_RESTART=1` is set.

Documents cover plain text (UTF-8, UTF-16 and cp1252) alongside PDFs and use
`document_limit_chars` instead of the 4096-character message cap. Images sent
in a chat re-attach in every mode, and reattached context images are no longer
duplicated into `.hive_uploads`. `send_file` accepts files written by
`edit_file`, `patch_file`, `replace_lines`, `edit_ast`, `run_python` and
`run_bash`, maps equivalent path spellings to one canonical workspace path,
and a resumed chunked run restores its explicit send queue. The in-loop
planner's output is distilled before it reaches the coder, so planner markdown
and reasoning stay in the planner and UI. Agentic runs that only change static
assets (HTML, CSS, Markdown, SVG) no longer force the workspace test suite;
unrelated pre-existing test failures used to derail `task_complete` into an
edit/test loop. The `run_tests` tool itself is skipped for those runs before
an approval card appears, and the agentic prompt no longer asks for a test
run on static assets. If the loop guard still stops such a run, the explicitly
queued file is delivered instead of being dropped silently.

`install.bat` and `update.bat` sync with `uv sync --inexact`, keeping optional
decider and voice packages across updates, and update no longer installs the
dev group into the user venv. `pypdf` is a declared core dependency in
`pyproject.toml` and `uv.lock`. The Linux installer now resolves the repo root
from `deploy/`, installs uv into the directory it checks, passes `--inexact`,
protects the uv-managed `.local` runtime from re-sync, and installs
`python3-venv` for the pip fallback. The Linux push gate installs `pypdf` and
runs the gateway, document, image, send-file, planner-briefing and resume
suites.

Python tools now use the engine (or workspace) interpreter instead of a bare
`python` from PATH: on uv-only installs `run_python` no longer reports a
missing Python, and `run_bash`/`run_tests`/background jobs get the venv
Python on PATH. The Windows installer and updater add uv's `.local\bin` to
the user PATH once. The destructive gate only treats absolute-path opens in
write/append mode as destructive, so read-only file inspection no longer asks
for confirmation.

## [1.5.2] - 2026-11-04

Telegram file delivery and agent polish on top of 1.5.1. `/send <path>`
delivers a workspace file immediately; agentic phone runs queue `send_file`
and deliver only after final verification, with workspace confinement,
secret-name blocking and the 50 MB Telegram limit. A completed run with one
deliverable file sends it automatically even if the model forgot the tool.
Direct mode with full tools has the same file path: it writes, queues with
`send_file`, and delivers after the direct tool loop. Direct phone runs select
the UI tiers with `/tools off|websearch|python|full`, per phone run, without
changing the desktop setting; `full` stays workspace-locked and still needs
`/restrict off` for write/shell access. Phone runs now pass the chat workspace
in the run body, so `/workspace` actually wins over the desktop workspace.
Images sent in a direct chat stay in context: the next text-only turn
re-attaches the last image set. The image context is wiped when HiveMind
shuts down unless the persistent-image-uploads toggle is on; deleting the
chat always removes it.

The coder no longer receives planner markdown or planner reasoning, only a
distilled numbered execution list; with the planner off it receives only the
user prompt. The planner prompt is less absolute. The LSP panel lists
installed and missing language servers, Python has exactly one linter
(pyright, with a `py_compile` environment fallback), and the near-duplicate
web-search guard allows eight rephrased searches instead of three.

Installer and updater both install optional Python packages through uv
instead of assuming the venv has pip (uv-created venvs often do not); when uv
is missing, install.bat provisions it. The decider entry names its real
footprint (~2.5 GB) and prints the exact retry command on failure. A
model-only decider install is detected as missing the Python package.

The Linux `types` CI job no longer reports the optional Windows-only
`keyring` import as missing.

## [1.5.1] - 2026-11-03

Security and reliability release on top of 1.5.0. MCP file/search tools now
enforce the secret denylist on every path (including the forwarded engine
path), `/settings` no longer persists GET-only keys, preset exports are
scrubbed of tokens, and the approval gate fails closed without a run id.
The `/v1/chat/completions` agent mode requires `HIVEMIND_INTERNAL_TOKEN`,
read-tier MCP git/search tools cannot write files or execute option-injected
commands, presets can no longer flip the approval/phone posture or add MCP
servers, and model-chosen commands get a scrubbed environment (no engine or
API tokens). The served UI (`index.html`, `static/`), `sessions/` and engine
scripts are write-protected for file tools, the markdown renderer escapes
quotes, and the saved-chat sanitizer rejects entity-encoded script URLs.
The gateway restores its full state on restart (cron jobs, `/gate off`, chat
pins), adopts an orphaned live run as a mirror instead of wedging the phone,
and the idle monitor now runs. Chat ids up to 64 chars load correctly,
oversize saves report 413 instead of ok, SSE errors terminate the response,
and git/chat/VRAM/gateway-stop probes no longer block the event loop.
`run_tests` and dynamic MCP tools are covered by the approval set, and the
user's approval toggle is authoritative: tainted runs are marked, but no card
is forced while approvals are off. `/abort` during an approval pause actually
stops the run instead of reporting success. The repo-map delta survives the
compression it is appended for, the tail/decode guards keep counting across
rounds, and a queue-full drop at the end of a stream still delivers a gap
marker plus the done frame. Follow-up runs keep their last task/plan in the
chat sidecar even when the planner was skipped or the run was aborted, so
reopening an old chat and asking about it starts from the previous run
instead of blind. The
taint from web/MCP content survives prefetched tools, chat-id and gateway
stop/start races are fixed, and dropped SSE frames are marked as an incomplete
answer instead of being persisted silently. `write_file` preserves CRLF,
downloads verify the Hugging Face LFS SHA256, and git undo/consolidate no
longer lose untracked files or deletions.

New MoE expert cache (`moe_cache_mib`, `--moe-cache-mib`, opt-in) and a VRAM
fit toggle (`llama_fit`, `--fit`/`--fit-target`, on by default), both
capability-checked and part of the VRAM pre-flight; a failed cache load retries once without the flag.
The expert-cache surcharge now also survives the grace and post-reclaim
rechecks (it could previously be evicted into an overflow crash), an explicit
layer override wins over the model registry (the CPU fallback stays on the
CPU), the CPU backend no longer evicts peers for a VRAM budget that does not
apply, and ROCm devices are probed by their own device/library names instead
of being rejected as a missing Vulkan build.
MoE loads use half the logical CPUs. LSP now verifies 13 languages end to end
(the settings card shows installed vs missing servers on PATH; installer packs
for Python, TS/JS, web/YAML, Bash, Rust and C/C++; Go and Lua
are manual installs), runs servers with a scrubbed
environment and no repo-controlled settings by default.

Memory retrieval now uses SQLite FTS5 (bm25, porter stemming, prefix match)
instead of the 96-bin hash vectors, with the old cosine path as the fallback
when a sqlite build lacks FTS5. Soul skill distillation is off by default. The
README lists what leaves the machine and when, and the gateway guide states
that bot traffic is not end-to-end encrypted. `force_kill_all` kills only this
install's own servers (name-wide sweep behind `?all=true`), Linux VRAM is read
from sysfs for AMD/Intel, and the voice setup can log in to Hugging Face
itself.

## [1.5.0] - 2026-11-01

1.5.0 scope: MCP hardening, settings/preset improvements, the generic LSP
client, the code-panel/compression/update-check improvements, and
installer/updater rendering, git commit scoping and reprompt reliability
fixes on top of 1.4.14. Groot stays **experimental**. The
startup update check offers new releases directly (including pre-releases
for preview installs).

### MCP (both directions)
- **Exec and mutating tools over HTTP need the shared secret.**
  `run_bash`, `shell`, `run_python`, `start_background`, `install_package`,
  `run_tests`, `browser` and the mutating class (`write_file`, `edit_file`,
  `write_file_append`, `edit_ast`, `replace_lines`, `patch_file`,
  `git_commit`, all `mcp_*` names) are refused by `/internal/tool/exec`
  without `HIVEMIND_INTERNAL_TOKEN`; read-only tools stay available. The
  mutating set is imported from the runner's approval set, not copied.
- The SSE client raises on an id mismatch instead of returning a foreign
  message; `close_all()` takes the lifecycle lock (the refresh error path
  calls the unlocked body); HTTP close sends `DELETE` with `Mcp-Session-Id`.
- The local `search_code` fallback is argv-only (a quote in the pattern could
  inject commands); the advertised `shell` forwards as `run_bash` in the
  shared path only, after the tier check.
- `docs/mcp.md` / `docs/mcp_client.md` state the token-gated set, the real
  retry statuses (502/503/504) and that `has_auth` appears on both endpoints.
- **34 MCP fixes.** Client: streaming SSE with a
  body cap, 404 session recovery, JSON-id check, off-loop taskkill, stdio/URL
  redaction, config-decay warnings, string-id match, multi-line SSE,
  call/refresh guard, structuredContent + truncation marker, cmd quoting.
  Server: budget seeding for the IDE path, timeout log line,
  `notifications/cancelled` + stdio timeout, correct error codes, id-less
  notifications without a response, non-dict batches, narrow `isError`,
  log-name sanitizer, 2 MB stdio cap, body-read timeout + connection cap,
  version negotiation. Integration: `mcp_*` call budget, documented mode-less
  exception, destructive gate scans MCP args.
- **Protocol 2025-06-18**: `initialize` negotiates
  2024-11-05 / 2025-03-26 / 2025-06-18 (anything else falls back to the
  2024 baseline). 2025 HTTP sessions get a `Mcp-Session-Id`
  (`secrets.token_urlsafe(32)`), required on later POSTs (unknown/missing →
  404 with a JSON-RPC error body), 1h idle TTL (`MCP_SESSION_TTL_S`),
  64-session cap (`MCP_SESSION_MAX`), idempotent `DELETE /mcp`. `GET /mcp`
  opens the per-session SSE stream with a keep-alive heartbeat
  (`MCP_SSE_KEEPALIVE_S`), `Last-Event-ID` resumability over a 500-event
  ring and live fan-out of progress notifications. stdio needs no session.
  Sampling/elicitation/completions are unsupported (-32601).
- **Per-server client budgets + IDE configs**:
  `mcp_server_budgets` {server: calls per rolling hour} is enforced in the
  client's call path (`MCP_BUDGET_EXCEEDED` names server, limit and reset;
  reloads keep counters); remote tool `annotations` pass through into the
  host schema. `python tools/mcp_config_gen.py` generates ready-to-paste
  stdio configs for Claude Desktop / Cline / Zed / VS Code with a
  `<HIVEMIND_INTERNAL_TOKEN>` placeholder unless `--include-secret`.
- **Protocol 2026-07-28 minimal**: `server/discover` answers
  identity + versions + capabilities on both transports; per-request
  `_meta` protocol version is validated (unsupported → `-32022`); a 2026
  initialize echoes stateless with no session; batched initializes of any
  version are answered on the 2024 baseline. The 2026 revision removed
  sessions; support stays minimal (`resultType`, header enforcement,
  `ttlMs`/`cacheScope`, MRTR are not implemented yet).
- **Tool annotations and new tools**: all 23 tools carry MCP annotations
  (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`).
  New tools: `git_diff` (read, bounded), `git_commit` (write tier, explicit
  paths only, no `git add -A`), `run_tests` (exec tier, stdio-only, bounded
  output) and `model_status` (read, loads nothing). The server also speaks
  `resources/list`/`read`/`templates/list` (workspace-contained, text-only,
  secret denylist, 256 KB cap) and `prompts/list`/`get`
  (`review_diff`, `explain_file`, `fix_tests`); protocol stays 2024-11-05.

### Language servers (LSP)
- One generic LSP client (`infra/lsp_client.py`) with a broad auto-detected
  registry (pyright, typescript-language-server, gopls, rust-analyzer, clangd,
  bash/lua/json/yaml/html/css servers). No per-language on/off flags:
  `lsp_enabled` is the only switch, `lsp_servers` an optional command override.
- Tools: `lsp_status`, `lsp_diagnostics`, `lsp_definition`, `lsp_references`,
  `lsp_hover`, `lsp_symbols`, `lsp_workspace_symbols`, `lsp_code_actions`
  (titles only) and approval-gated `lsp_rename` (returns a summarized plan,
  writes nothing). A missing server answers `LSP_UNAVAILABLE` with an install
  hint; a server starts lazily on the first tool call.
- Diagnostics are read-tier; rename is mutating and gated. `lsp_status` and
  `lsp_diagnostics` are tier-1 in the schema fitter (small-ctx runs keep them);
  with `lsp_enabled=false` every `lsp_*` schema is removed instead of being
  offered and then answering `LSP_DISABLED`.
- **Agentic runs get diagnostics after writes**: when a language server is
  already warm, a successful write/edit appends a compact
  `[LSP auto-diagnostics …]` block (8-line cap); a cold server is never started
  by a write (only an explicit LSP call starts one). `lsp_auto_diagnostics` turns
  it off. A cold explicit `lsp_diagnostics` now waits up to 5s for the first
  publication (`lsp_diagnostics_wait_s=5`) and only then says "still
  analyzing" instead of falsely reporting a clean file.
- **Lifecycle fixes**: engine shutdown closes every
  cached LSP manager (previously pyright/gopls/rust-analyzer survived the
  engine), and manager-cache eviction closes the evicted servers instead of
  dropping them. Pyright's percent-encoded, lower-case drive URIs
  (`file:///c%3A/...`) are canonicalized before diagnostics are stored, so
  real pyright results reach the tool layer.
- **LSP fixes**: diagnostics carry the document version; a delayed
  publication for the pre-change text is discarded instead of satisfying the
  wait. `.tsx`/`.jsx` send `typescriptreact`/`javascriptreact` in `didOpen`
  while still using the TypeScript server. `lsp_rename` now includes the
  1-based edit lines in its plan. A real-pyright smoke suite checks the
  client end to end and skips cleanly when pyright is not installed.
- **Pull diagnostics + rust-analyzer**: `textDocument/diagnostic` is used when
  the server advertises `diagnosticProvider`. rust-analyzer sends the native
  type diagnostic, a version-less empty clear, and later a cargo-check result;
  the client keeps the fresh non-empty finding instead of returning the clear.
  A real-rust smoke suite covers it (skips without rust-analyzer).
- `docs/lsp.md` documents all ten tools, arguments, tiers, errors, the server
  registry and the known limits; the README now carries the tool table.
- **Idle reaper + workspace settings + lsp_format**: a
  language server is closed after 600s idle (`lsp_idle_timeout_s`, 0 = off)
  and restarted lazily. `.vscode/settings.json` is answered to
  `workspace/configuration` (per section) and pushed once via
  `workspace/didChangeConfiguration` — a workspace can finally configure
  rust-analyzer/pyright. The new approval-gated `lsp_format` applies the
  server's `textDocument/formatting` edits atomically, and every write fires
  a `didChangeWatchedFiles` hint for workspace indexes.
- **[MEM] commit-charge snapshots**: one line per startup, model load,
  eviction and run end — `commit=x/yGB engine=…MB llama[…]=…MB tts=…MB
  lsp[…]=…MB` (PrivateUsage via GetProcessMemoryInfo, PIDs from HiveMind's
  own managers; `mem_watch_enabled` switches it off). Commit growth across
  loads is now visible per process.

### Smart Preload: keep-warm pins
- **Keep workers warm after run now pins**: the reloaded pre-explore/planner
  workers get `keep_alive=-1` (the same primitive as "Pin direct") so
  prefetch and unrelated loads cannot evict them between runs. The next run
  start runs `unpin_all()`, so a stale pin never blocks a fresh load.
- The SMART PRELOAD rows carry visible explanations now (what prefetch
  does, why it is off by default, what keep-warm+pinned means).

### Duo core, Git, MCP, UI and installer fixes
- **Duo core**: the coder-load timeout retry ladder skipped the abort
  check (an aborted run burned ~10 min of load/kill churn) — abort is now
  checked at entry and after each retry wait. Whole-turn compression could
  join two user messages (`user,user` — strict-alternation templates reject
  that); the remainder is appended one-by-one with a guard now.
- **Git**: the checkpoint-squash fold commit was still BARE (foreign staged
  work folded) — now pathspec-scoped; `files=None` no longer keeps
  `add -A` (a squash without a list is refused); the empty-fold
  fallback is a safe mixed `git reset` instead of `--hard`; the
  `git_commit` tool rejects `.`/`..` paths.
- **MCP**: two spec-consistency notes are documented: a `_meta`-carried
  2025 version without a session header is served stateless;
  `Mcp-Protocol-Version` header values are not validated.
- **UI/installer**: the release-notes box is drawn inside the renderer (the
  update.bat pipe discarded the body — only the header printed);
  `warnings_digest` survives a second call and flags the plural
  "Warnings" now (word-boundary + German "keine" suppression);
  `style.css` cache buster bumped (the preset-badge CSS was stale).

### Installer / Updater
- **Release notes render properly**: the old inline render double-
  mangled UTF-8 (ANSI read → OEM `type` — every umlaut became `├ñ`),
  never wrapped 200-char lines (box 63 chars), misaligned the header box
  for every tag and erased code fences. `deploy/render_release_notes.ps1`
  now does UTF-8 read, markdown-light conversion, code-block markers,
  61-col wrapping and prints the box with a computed width.
- **Decider opt-in prompt never showed**: `choice /d N` without `/t`
  errored (errorlevel 255) on every install — the question never appeared.
  `/t 30 /d N` now, and the "ready" message gates on the torch/gliner2
  import probe AND the model download instead of only the snapshot exit.
- The startup update check prints a warnings digest (word-boundary regex,
  "Keine breaking changes" no longer triggers the scary prompt) and deletes
  the downloaded zip after a successful install.
- Startup check: 24h cache, pre-release policy, sha256 gate, silent when
  offline.

### Git
- **Auto-commit commits new files again**: the scoped
  commit (`git commit -- paths`) matches tracked paths only, so a run's
  brand-new files failed with "pathspec did not match". A scoped
  `git add -- <run files>` now precedes the scoped commit — foreign
  already-staged work is still never swept.
- **Checkpoint squash folds only run files**: the soft reset folds
  everything since the base into the index; the following `git add -A`
  swept foreign uncommitted work into the folded commit. The squash takes
  the run's file list now.
- **`git_commit` tool requires explicit paths**: the model-callable
  tool did `git add -A` + a bare commit, sweeping the whole index (the
  approval gate is off by default). `paths` is now required and the commit
  is scoped to them.
- **`undo_last` is recoverable**: the ungated `git reset --hard`
  destroyed all uncommitted work since the checkpoint. A `git stash create`
  safety snapshot is taken first and its recover sha is in the result.
- No security regression: argv-list subprocesses, URL vetting, masked
  token flows, no leak end to end.

### Code panel, startup update check, compression
- **Code panel performance**: streamed plain text now appends to one text node
  instead of rebuilding every line every 120 ms; finished file/diff HTML is
  cached per tab; paints coalesce per animation frame; files over 200k chars
  (or 6000 lines) fall back to plain text; diff rendering caps at 3000 lines
  and 400 chars per line.
- **Startup update check**: `start_hivemind.bat` asks GitHub for newer
  releases (pre-releases only for preview installs by default), caches the
  answer for 24h, prints one `[Y/n]` notice and installs an accepted ZIP
  through `update.bat --zip` after verifying GitHub's sha256 digest.
  `HIVEMIND_NO_UPDATE_CHECK=1` disables it; a failed check never blocks
  startup.
- **Whole-message compression**: when the summary plus the kept raw tail (or
  the rule-based result) is still above the compression threshold, the
  compressor drops the oldest whole tail turns, never splitting an assistant
  `tool_calls` message from its tool results, keeps the newest four messages,
  marks the drop and releases the read guard for dropped read paths. The
  rule-based fallback also accepts `duo_compress_tail_tool_max_chars` now
  (the caller already passed it; the parameter was missing).

### Settings, presets, UI, docs
- Missing defaults are persisted: `duo_compress_tail_tool_max_chars`,
  `duo_planner_enabled`, `duo_coder_always_vision`, the telegram mirror/
  approval/phone keys. `telegram_gateway_enabled` is deliberately not
  defaulted (absent = the gateway.toml switch decides; present and false is a
  veto).
- Save path: fsync (tolerated failure), temp cleanup, deepcopy at the async
  call sites, POST /settings applies the llama startup flags through the same
  helper as a preset load, presets migrate `llama_ubatch_size` to
  `duo_ubatch` and skip keys that no longer exist, and the bookkeeping keys
  are stripped on load.
- UI: the tool-round select can show the shipped 50; `.opt-name` rows and
  key-name entries are searchable; the VRAM gate jumps to the agents panel;
  the branch fields write `git_default_branch`.
- `docs/settings.md` regenerated (254 keys); the generator lifts block
  comments and skips banners. Groot's profile loses the dead `ubatch` and
  `side_call_sampling` keys and uses its native GGUF template.

### Maintainability
- 17 settings keys with no production reader are dropped on load (old UI and
  preset exports no longer round-trip them); preset apply skips unknown keys.
- `RUNTIME_FLAG_KEYS` is exported by `backend/runtime_flags` and imported by
  POST /settings, so the key list cannot drift from the helper.
- The three silent swallows are gone: POST /settings logs an ImportError, the
  VRAM profile merge logs, and the deadline cancel abandons the tool task
  without awaiting it (an outer cancellation is no longer swallowed).
- `_INTERNAL_TOKEN_GATED_TOOLS` names what it gates (exec + mutating); the dead
  `shell` clause in the shared dispatch and the stale `batch` note are gone.
- `docs/architecture.md` lists the new log markers; the settings generator's
  notes for the voice/telegram keys are restored.
- `tools/sync_to_installs.py` (dev-only, gitignored) keeps a manifest and
  prunes files it synced before that are no longer tracked.

Tests: 233/233 suites, ruff clean.

## [1.4.14] - 2026-10-31

### Tool loop
- `duo_tool_rounds` ships **50** (was 0). A fresh install could not write a
  file: `_tool_round_base` requires `> 0`, so agentic chunk runs attached no
  tools and produced text-only "implementations" (7/7 rounds, empty
  workspace). An explicit 0 still disables the loop.
- **Truncated `edit_file` no longer retries itself.** `write_file` already
  salvaged partial content with a marker; an `edit_file` cut at the output
  limit is dropped (a half edit would corrupt the file) and now forces a
  compression instead of retrying with the same clamped budget (a
  2404-token budget against a 20 455-token prompt, deterministic truncation).
- `min_viable_tool_budget`: a tool round must keep `max(1024, min(4096,
  request//2))` output tokens; the fixed 1024 floor let the 2404 budget ship.
- `write_file`/`edit_file` shrink guards are proportional: >=30 content lines
  and <=25 % now blocks without `confirm_shrink` (11 616 -> 1 716 bytes,
  ~40 -> 9 lines passed the old absolute limits).
- `[TOOL-CALL-MISS]` WARNING per failed tool round: thinking flag +
  chat_template_kwargs, tools count/schema/hash, tool_choice, slot/requested
  ctx, prompt/cached tokens, finish_reason, completion/max_tokens, all sampler
  values, and 500 chars of content, reasoning and raw SSE.

### Deadline
- The run deadline is enforced **inside** a tool round: the heartbeat cancels
  the executor (and the server-side generation). A cancelled round reports
  `timeout` in its own stop-reason bucket.
- A successful write grants at most **one** +300 s grace extension per run
  (auto-verify shares the ledger; the wedge handoff keeps its documented
  exemption); the unbounded extension let a 900 s run's coder phase reach
  1064 s.

### MoE sizing
- `vram_of()` uses the stored MoE split (`active_gpu_gb` + `n_cpu_moe`) for
  every table row and profile: hermes/qwen3.6 21.0 -> 4.66 GiB, minicpm
  21.0 -> 4.64, lfm2.5:24b 14.4 -> 5.91, mellum 7.2 -> 4.0.
  `_enforce_vram_budget` classifies by `moe_cfg_for` instead of name
  substrings.
- `vram_of_with_ctx` delegates all MoE models to `vram_of_moe`; the Groot
  profile carries `vram_gb_override 4.6` and `kv_bytes_per_token 6336`.
- `duo_ubatch` ships 256 (measured opt-in 512/1024); preset loads use the same
  resolver through one `apply_runtime_flags()` helper, so an explicit
  `duo_ubatch` survives a preset load and garbage ints cannot 500 the apply.

### Models and installer
- LFM3 1.7B QAD replaces the retired LFM2.5-2.6B line (direct/subagent roles,
  fallback ladders, `safe_profile_matrix`, docs).
  `BINARY_MIN_BUILD` gates `lfm3`/`lfm3-omni` at b12001.
- The installer no longer offers a dedicated judge-model download. The Judge
  role accepts any installed LLM; the optional CPU decider stays as the only
  routing extra. `setup_models.bat`/`fetch_models.py` now describe the
  essential set as core models plus the optional omni vision worker.
- Groot uses its native GGUF chat template (the Sharp v22.5 override is
  gone); b12001 parses the native XML tool calls with thinking off
  and on.
- Downloader: HTTP 416 with fewer bytes on disk than expected is no longer
  "Already complete" - the partial file is removed and the download retried.

### Hygiene
- Log-once for profile MoE resolutions; `_binary_help` no longer blocks the
  event loop (thread) and does not cache failures; slot-log telemetry reads a
  40 KB tail from a `__file__`-anchored path; `save_presets` uses a PID temp
  name + retry; the settings lock is an `RLock`; the Telegram start note shows
  the pinned chat mode; `/vram/table` includes profile-sized MoEs.

Tests: 232/232 suites, ruff clean.

## [1.4.13] - 2026-10-30

## Stability

- Preflight is **fail-closed**: an unknown model (alias or path that does
  not resolve) and a failing `tasklist` now BLOCK the guard instead of
  passing it. `gguf_size_gb() == 0` and `llama_process_count() == -1` are
  the two block signals; both were fail-open before (a bench with an
  unknown model could start with only the bare 8 GB headroom check, and a
  broken tasklist reported "0 processes").
- `langrun_load.py` aborts on `llama_process_count() <= 0` (was `== 0`, so
  an unknown count -1 passed and the load run started against an unknown
  engine state).
- **Context-compression storm guard**: the CTX-FULL path fired a force
  compression on every round when the tool-output inflow kept `est` above
  the SWA zone (40 compressions in 56 s, `after` stuck at
  4411). `context.ctx_guard.allow_force_compress` throttles to one force
  compression per 3 rounds; the rounds in between fall back to the
  existing tiny-output-budget clamp. Regression test replays the storm
  (3 FORCE in 8 rounds instead of 8).
  **The brake never blocks a hard limit**: when the guard is above 90 % of
  ctx or two rounds in a row got no viable output budget, the compression
  fires regardless (`emergency=True`). Without that, a throttled round would
  send `max_tokens 512` against `head <= 0`, the server would truncate or
  answer 400 and the tool-call history would be poisoned - exactly the case
  the MIN-VIABLE-GUARD exists for. Four regression checks cover it.
- Log retention: slot logs beyond the newest 10 per port are MOVED to
  `logs/archive/` - nothing is deleted before an archive copy exists, and
  an archive collision gets a numeric suffix instead of overwriting.

## Side calls

- **Empty-content policy**:
  models that ignore `chat_template_kwargs.enable_thinking` (measured:
  LFM2.5 2.6B, 800/800 tokens in the think block, `content = ""`) made every
  side call receive an empty string. `LlamaClient.chat()` and
  `core/fix_agent.py` now **log `[SIDE-SKIP]` and return ""** - reasoning is
  never substituted, because titles, memory entries and insights persist what
  they receive.
- Groot profile: `ncmoe 32`, `ub 1024`, `mtp true` (measured, see Models).

## Pre-flight and side calls

- The VRAM pre-flight now adds a **compute-buffer surcharge for the ubatch**
  (0.28 MiB per ubatch unit above 256, measured on the live server: Groot
  dedicated 5188 MiB at ub 512 vs 5333 at 1024). The load-time warning for a
  large ubatch fires above **1024** instead of 512.
- **Empty side-call content is skipped, not substituted**: a model that
  ignores `enable_thinking` (LFM2.5 2.6B) returns `content = ""` with only a
  think block. `LlamaClient.chat()` and `core/fix_agent.py` log
  `[SIDE-SKIP]` and return "" - reasoning text is never persisted as a
  title, memory entry or insight. The compression path has its own local
  fallback summary for an empty answer (previously it only fired on an
  exception, so an empty summary block reached the coder).
- Final Groot profile measured end to end (live server, b12001, ncmoe 32,
  ub 1024, MTP nmax2, ctx 131072): 10 tool-call rounds at **31.65 t/s mean**
  (min 25.00, max 33.91), 10/10 tool calls parsed, dedicated peak 6079 MiB,
  shared peak 1874 MiB, no crash.

## Engine build

- Default llama.cpp build is now **b12001** (auto-discovery picks the highest
  build number under `llama/`; b11889 stays installed). `--help` diff
  b11889 -> b12001: none of the flags used by the loader was removed or
  renamed, the `--spec-type` value list is identical, and b12001 is the first
  installed build that knows arch `lfm3` (PR #31252).
  Measured A/B (warm-up discarded, `-r 5`, ub 512, `-p 2048 -n 0` and
  `-p 0 -n 128`, medians with stddev):

  | model | build | tg128 | pp2048 |
  |---|---|---|---|
  | Hermes 35B (ncmoe 35) | b11889 | 17.30 +- 0.12 | 134.1 +- 2.2 |
  | Hermes 35B (ncmoe 35) | b12001 | 17.29 +- 0.13 | 133.8 +- 2.7 |
  | Groot 19B (ncmoe 28) | b11889 | 15.17 +- 0.03 | 168.6 +- 2.1 |
  | Groot 19B (ncmoe 28) | b12001 | 15.16 +- 0.06 | 169.6 +- 1.3 |

  Both stay inside the 3 % rule, so b12001 became the default. A 10-round
  mini run on Groot with b12001 held 14.84 t/s (min 14.28, max 15.20).

## Models

- **Groot 19B-A3B-261023** (`groot:19b-a3b-261023`, Q4_K_M, 11,657,618,560 B)
  added through the normal mechanism - profile
  `model_configs/models/groot_19b-a3b-261023.json` + `models.json` alias.
  Header: `qwen35moe`, 41 blocks, **128 experts (8 used)**, ctx 262144,
  `nextn_predict_layers=1` (MTP **on**: tools +60.7 %, prose -4.9 %), KV
  `2 x 256` per layer (576 B/token with q4_0). Expert stacks 9.33 GiB,
  216-249 MiB per block; `ncmoe 32` (real-server sweep 24/28/32, shared judged as delta to the 470 MiB idle baseline: 32 is the fastest AND has the smallest delta).
  Profile: ctx 131072, KV q4_0, ub 1024, mmap+mlock, jinja, thinking on.
  Sampler per model card (thinking temp 1.0/presence 1.5, code temp 0.6/
  presence 0.0). Hermes stays the default and is unchanged.
- **Downloader**: LFM2.5 2.6B is replaced by **LFM3-Omni 2B** (with mmproj)
  and the text-only **LFM3 1.7B QAD**. This works from b12001 on - b11889
  answered "unknown model architecture: 'lfm3'". Measured on b12001:
  LFM3-1.7B-QAD tg128 152.15 +- 0.27 t/s, pp2048 1477 +- 1.2 t/s (1 GB,
  fully on the GPU).
- **Side calls get an explicit sampler**: summaries, titles and memory calls
  now send temp 0.7, top_p 0.8, top_k 20, min_p 0, presence_penalty 1.5 and
  `chat_template_kwargs.enable_thinking=false` instead of inheriting the
  server defaults (top_k 40 / min_p 0.05). Every such call logs
  `[SAMPLER] kind=side ...` with the values that actually go on the wire.
## Prefill throughput

- New setting **`duo_ubatch`** (default **1024**; `llama_ubatch_size` stays as
  the older alias). `--batch-size` follows the ubatch and never drops below
  1024, so `ubatch <= batch` always holds. Prefill is 89-94 % of wall time
  on an 80k run, so this is the knob with the largest effect on
  total run time. Measured on the 35B MoE (b11889, pp 8192, fresh process
  per variant): ub 256 -> 77.64 t/s, **ub 512 -> 119.96 t/s** (shared 206
  MiB), ub 1024 -> aborted (shared 80 -> 340 MiB), ub 2048 -> 193.59 t/s
  but shared peak 2348 MiB (spills to system RAM). 512 is the fastest value
  that stays off the shared-memory path. **Against the idle baseline
  (~470 MiB shared):** on the real server
  at 18 011 prompt tokens, ub 512 -> 1024 gives 91.7 -> 113.6 t/s
  (+23.9 %) for +52 MiB of
  extra shared memory, so 1024 is the default. 2048 stays out.

## Compression cost

- New setting `duo_compress_tail_tool_max_chars` (default 8000) caps each
  tool output kept in the compression tail. Offline measurement on a
  61.7k-token list (local-only mode, no model): uncapped after-size
  ~22.2k tokens, at 8000 chars ~12.6k, at 16000 ~18.6k. The kept tail was
  the after-size driver (12-18 raw messages, single read_file dumps reach
  20k+ chars).
  **It keeps the END of a tool output, not the head**: test/build errors,
  tracebacks and diffs stand at the end, so the head is dropped with a
  visible marker (`[... first N of M chars dropped ...]`). `tool_call_id`
  pairing and message order are verified offline.

## Diagnostics (passive, opt-in)

- One `[PERF] kind=main|side ... p_tok= cache_n= prompt_n= prompt_ms=
  pred_n= tps=` line per llama request (`utils/perf_log.py`), wired into
  the coder main loop and into `backend/llama_client` (side calls:
  summaries, titles, memory). Missing fields print `-`, never `0`.
- `[DECODE-DROP]` warning when a round decodes below 50 % of the median of
  the previous rounds after >= 5 rounds - **warning only, no restart**
  (a restart would destroy the evidence).
- The memory/GPU sampler (`HiveMind_dev/memwatch.py`) is opt-in via
  `HiveMind_system_sampler=1`.

## Documentation

- README: the Vulkan speed note now states the measured numbers -
  Spark-X2.6 ~5.6 t/s vs Qwen3.5-4B-MTP ~55 t/s.

## Speed diagnosis and load safety

- The 35B coder loads with `load_mode: none` now: llama-bench tg128 measured
  2.92 t/s with mmap+mlock vs 13.77 t/s with none (15-16 t/s in real runs),
  because
  the expert pages page in from NVMe under RAM pressure. The profile-level
  `load_mode` override bypasses the SPEC+NONE guard - measured
  at 14.6-17.7 t/s without OOM when the slot is exclusive.
- A RAM-GUARD in the loader rejects `load_mode: none` when free RAM is
  unknown or below GGUF size + 8 GB (three stacked 18.3 GB hermes
  commits froze a machine at 56 GB commit) and falls back to plain mmap.
- The load-mode decision lives in one pure function
  (`backend/manager_load._resolve_load_mode`), unit-tested. It is
  evaluated **before** any profile override: a speculative model
  (`mtp: true`) resolves to `mmap+mlock` even if its profile says
  `none`, so the 35B profiles run on mmap+mlock unless
  `HIVEMIND_MTP_SPEC=0` is set.
- MiniCPM-V 4.7 is vision-capable again (projector wired, bench and
  real-run verified).
- Spark-X2.6 on Vulkan runs ~6 t/s - prefer Qwen3.5-4B-MTP for coding.

## More fixes in 1.4.13

- Presets: a load applies the llama startup flags immediately, warns about
  models missing locally, re-saving keeps custom prompts, the autoload
  guard survives daylight-saving stamp compares.
- MCP client: servers that never started no longer show as running,
  handshake error statuses fail loudly, `GET /mcp/servers` redacts
  env/header values.
- A trailing `-ud` in a model name reaches the KV family table again.
- One context resolver (chat, load, duo) instead of three copies.

## [1.4.12] - 2026-10-28

## New coder model in the installer

- The Hermes entry is now **Hermes3.6 Genesis APEX-Mini** from the author's
  Genesis-Hermes repository: 20.2 GB weights, the same projector, and the chat
  template the author ships with it is downloaded next to the weights and used
  for the model. Same architecture as before (MoE 35B with 3B active, MTP head,
  vision, 262k trained context), so MTP, CPU expert offloading and the VRAM
  estimate carry over unchanged.
- The old tag keeps its profile, so presets and installs that already have the
  larger file keep working. New installs get the Mini.

## MCP client: auth, version negotiation, retries

- HTTP server entries can authenticate: `headers` are sent verbatim, and
  `token_env` names an environment variable whose value goes out as
  `Authorization: Bearer ...`. A `token_env` whose variable is missing or
  empty fails the start with the variable name in the message - the server
  never starts unauthenticated by accident. An explicit `Authorization`
  header wins over `token_env`. Tokens never appear in logs; the reload
  response reports `has_auth`, never the value.
- HTTP 401/403 answer as `[TOOL_ERROR: MCP_AUTH_FAILED]` and keep the
  connection alive: a wrong token is a config mistake, not a dead server,
  so a fixed token works on the next call.
- Protocol versions are negotiated. The version a server accepted is stored
  and re-offered after a reload; a server that rejects the first offer gets
  exactly one retry with the version its error advertised. Newer version
  strings are accepted.
- HTTP requests retry connect errors, read timeouts and 502/503/504 with
  0.5/1.5/3.0 s backoff (±20 % jitter, capped by the call timeout).
  `tools/call` is the exception: only connect errors are retried there,
  because a read timeout means the tool may already have executed. A timed
  out tool call sends `notifications/cancelled`.

## Model profiles and the load log

- A model profile's `kv_cache_type` applies to dense models now (profile >
  family table > global), mirroring the MoE path - a profiled q8_0 no longer
  silently ran the global q4_0.
- `[VRAM-LOAD]` logs where the context came from (`ctx_source`:
  request/settings/profile/table), so a wrong context is traceable instead
  of guessed.

## UI

- `until_finished` defaults to on: a coding run finishes the job instead of
  stopping at the round limit.
- The context stats explain themselves: every perf field carries a tooltip.
- The model filter accepts several search terms: "qwen mtp" finds
  `qwen3.5:4b-mtp` now, before it only matched the whole query string.

## Long runs stay diagnosable

- Every coder round logs its own numbers now: generation time, decode rate,
  prompt tokens actually processed and the free VRAM afterwards. A run that
  slows down shows whether the model was busy or something else was.
- The read timeout takes the context into account. On an 8 GB card prefill runs
  at roughly 90-130 tokens per second, so a 38k prompt costs several minutes;
  that used to end as "timeout" while the server was still working.
- `llama_ctx_checkpoints` (default 4) and `llama_cache_ram_mib` (default 1024)
  are settings now instead of fixed flags. Both bound what llama.cpp keeps per
  slot; `0` disables them.

## Fixed

- The coder slot's in-use guard never ran: an async lookup was called without
  awaiting it, the error was swallowed, and the guard stayed off since it was
  added. A slot could therefore be evicted in the middle of a round.
- A load that only just fits now reports how much VRAM is left afterwards and
  warns that decoding will slow down as the context grows.
- The installer's judge download never ran: the path carried a 0x0C byte where
  the `\f` of `deploy\fetch_models.py` should have been. Fixed.
- The judge model and the routing decider are optional steps inside installer
  step 6 now, both off by default, both saying how to install them later;
  previously no installer step called the decider fetch at all.
- The release zip no longer ships a personal path inside
  `deploy/prepush_check.ps1` (the 1.4.10 and 1.4.11 releases carried it and
  were removed from GitHub).
- MiniCPM-V 4.7 is vision-capable again: the projector needs llama.cpp
  b11574+ and the shipped binary is newer, so the model profile carries
  `mmproj_filename` + vision again and the status line names the model that
  actually receives the image (it warns instead of lying when the direct
  model has no vision profile).
- A preset load now applies the llama startup flags it carries
  (`llama_cache_reuse`, `llama_cache_ram_mib`, `llama_ctx_checkpoints`,
  `llama_ubatch_size`, `llama_mlock`) instead of waiting for a restart, and
  warns about models the preset references that do not exist locally.
- One context resolver: the chat path (server.py) and the duo path
  (`num_ctx_config`) delegate to `core.state` instead of keeping their own
  copies of the settings > profile > table chain.
- MCP client fixes: a server whose start fails no longer shows as
  "ok" in `GET /mcp/servers` and every reload retries it; error statuses on
  the handshake confirmation fail the start instead of being waved through;
  a changed `token_env` applies after a reload; `close_all` forgets dead
  servers; `GET /mcp/servers` no longer ships env values or literal
  Authorization headers to the browser.
- `moe_kv_cache_types`/`dense_kv_cache_type`: a trailing `-ud` suffix is
  stripped once and reaches the family table - before, names containing
  `-ud` mid-string pulled a foreign profile and `-ud` names never hit the
  table.
- `update.bat` ignored `server_port` in settings.json (read without JSON
  parsing), so its running-instance guard always checked port 8001.
- Re-saving a preset destroyed its saved custom prompts; a re-save keeps
  them now and only a new preset starts from the base prompts.
- Applying a preset live-syncs `vram_preflight_gate`, bumps the settings
  revision against stale tabs, and no longer freezes bookkeeping keys into
  the snapshot. The preset auto-load guard parses ISO stamps, so a
  daylight-saving boundary can no longer revert newer user edits.

## [1.4.11] - 2026-10-27

## MCP client (beta) grows up

- A server entry can use `url` instead of `command` now: Streamable HTTP next to
  stdio. Answers may come as JSON or as an SSE stream, a `Mcp-Session-Id` from
  the server is carried on every call, and nothing is started, so there is no
  process to kill. Both transports share the tool prefix, the name cap, the mode
  gate and the approval gate.
- New card in the config page: enable, the server list as JSON, Save, Reload and
  a live status line. Until now the beta could only be configured by editing
  `settings.json`.
- The tool list follows `nextCursor`, so a paginating server no longer loses
  every tool after the first page.
- `mcp_reload` is a real tool: the model can restart the servers itself when a
  call reports a dead one. It uses the configuration the client was started
  with.
- Documentation says what the server process actually sees: proxy tools work in
  the engine's workspace, local ones in `HIVEMIND_WORKSPACE`.

## Settings changes no longer get lost

- Two writers that each changed a key used to lose one of them: `save_settings`
  is atomic per write, but the read-modify-write around it was not (measured:
  `a=111` and `b=222` ended as `a=0`, `b=222`). All changes go through
  `mutate_settings()` now, which holds the lock across read, change and write.
- The temp file carries the process id and one retry, so a vanished temp file
  cannot fail a save.

## Bash without leftovers

- The operator list was incomplete: a single `&` still created files named `&`,
  `echo` and `done`, and a newline silently dropped the second command. The
  guard covers `&`, `|`, `;`, `>`, `<`, backtick, `$(`, newline, CR and `^` now,
  and the shims report the tool name like their siblings.

## Model sizing without table edits

- A MoE model that is not in the VRAM table is estimated from its own profile:
  `moe_cpu_experts` plus `vram_gb_override`, with an optional
  `kv_bytes_per_token` for the KV cost. A local model with a profile needs no
  repo edit; before, a missing table line fell back to the dense estimate and
  the pre-flight refused the load.
- Two bugs on the way: an entry had been merged into another model's dict
  (valid Python, so nothing complained and that model was unreachable), and the
  MoE path raised `KeyError` for any entry without KV fields.

## Installer

- `--no-drafters` is an explicit opt-out that names its price; `--essential`
  does not skip drafters any more (they are in use since speculative decoding is
  back on).
- Model downloads resume with a Range request and check the final size instead
  of starting an 18 GB download from zero.

## Reliability

- 21 `asyncio.create_task` calls without a strong reference go through
  `utils/bg_tasks.spawn`: the task cannot be garbage-collected mid-flight and a
  failure is logged instead of lost.
- `_atomic_write` keeps the target file's POSIX mode (the 0o600 temp file
  stripped the executable bit from every rewritten script).
- The git helpers, the two PowerShell calls in the settings endpoint and the
  model downloads have timeouts; a held `.git/index.lock` can no longer hang a
  run step.
- `sync_to_installs` takes its file list from `git ls-files`, so a scratch file
  in the working tree no longer lands in the install.
- The regression runner fails when a registered suite is missing instead of
  skipping it silently; a UI test no longer asserts on the live install's
  presets.

## [1.4.10] - 2026-10-27

## Chunking plans what you asked for

- A request like "create greet.py and main.py" no longer becomes a project
  scaffold. Steps that only set up a shell (README, src/, requirements.txt,
  .gitignore, Dockerfile, ...) are dropped unless the request mentions them or
  asks for a project. When nothing but scaffolding was planned and the request
  names files, the plan is built from those files instead.
- The plan ends where "Completed Tasks" begins: finished work used to come back
  as extra chunks, so the coder re-ran what it had just done.
- The "Chunking is off" notice reads the run's own flag now. It used to read
  the saved setting, so a run started with chunking on announced that its plan
  was skipped while the chunks ran.
- A chunk is marked done after its test result, not before: a failing test
  re-processes the chunk instead of recording it as complete.
- The last chunk needs the critic's approval like every other chunk. It used to
  pass unreviewed, and it is the one carrying the integration work.
- `duo_chunking` and `duo_pre_explore` ship off: both are opt-in, and both work
  when switched on.

## Bash without junk files

- `run_bash` no longer creates files named after shell operators. The Windows
  shims for `touch`, `rm` and `mkdir` split their arguments on whitespace, so
  `touch a.py && echo done` also "touched" `&&`, `echo` and `done`. A command
  that contains a shell operator is refused with an explanation now: one
  command per call, `write_file` for files.

## MCP client (beta)

- HiveMind can use **external MCP servers** as tools, the other direction of the
  existing MCP server. Off by default: `mcp_client_enabled` plus a
  `mcp_servers` list of `{name, command, args, env, cwd, enabled}`.
- Tools appear as `mcp_<server>_<tool>` (capped at 64 characters) with the
  server's `inputSchema` passed through. A schema over 8 kB is replaced by an
  empty one instead of blowing up the request.
- `GET /mcp/servers` shows what is configured, running and discovered;
  `POST /mcp/reload` starts the servers and rebuilds the tool list. Servers
  start once at boot and every child is closed on shutdown.
- A server that hangs, crashes or prints garbage never breaks a run: the call
  returns a tool error and the connection is dead until the next reload. One
  child process per server, the whole tree is killed on a timeout, and an entry
  that leaves the config is closed. stdio only, 8 servers, 64 tools each.
- MCP tools follow the mode gate (write modes only), pass the approval gate,
  and stay blocked for phone runs.

## Coder speed: speculative decoding is back on

- The hermes 35B coder runs with draft-mtp again. Measured on b11889 with
  256-token answers: decode 20.0 -> 31.05 t/s (+55 %), prefill 122.1 -> 120.15
  (-1.6 %), acceptance 0.823.
- Reference measurement for `qwen3.5:4b-mtp`: decode 55.5 -> 85.35 t/s
  (+53.8 %), prefill 610 -> 568 (-6.9 %), acceptance 0.911.
- The trade is named: with speculative decoding the greedy output is not
  bit-identical to plain decoding (near-tie tokens flip). That is the price
  for the speed. `HIVEMIND_MTP_SPEC=0`
  restores byte-identical runs.

## Installer

- The judge/decider model is an optional step, asked like Voice: skipping it
  leaves the decider on its keyword fallback until you install it later.
- Playwright installs through the venv interpreter with the real error text and
  the manual retry spelled out; HiveMind runs without it, only the browser tool
  needs it.
- Setup offers an essential model set that leaves out the judge/decider helper.
- `--no-drafters` skips the drafter sidecars, explicitly only, and warns that
  it costs roughly half the decode speed for the models that need one (Gemma-4
  MTP, the DSpark pair). `--essential` does NOT skip them: the drafters are in
  use.

## Load and context

- `POST /vram/load` accepts `num_ctx` (or `ctx`) and reports the value it used
  plus where it came from: request, profile or the server default.
- The context card states the measured speed picture where you set it.

## Diagnostics

- A failed write under Desktop, Documents, Pictures or a OneDrive folder now
  names the real cause: Controlled Folder Access and OneDrive locking, with the
  way out. Every other folder keeps the plain message.

## Repository

- `deploy/promote_main.bat` moves `main` to the released state:
  fast-forward only, never a merge.
- `deploy/prepush_check.ps1` runs the 13 pre-push checks from the repo.
- README no longer pins a release number or a zip name.

## [1.4.9] - 2026-10-26

### Git integration

- **Test connection names the problem**: `missing_or_invisible`,
  `token_invalid`, `no_access`, `unreachable` or `not_github`, each with the
  matching next step. A repo that does not exist and a token that cannot see a
  private repo used to collapse into the same 404, and a rate-limited check
  read as a permission problem.
- **Create repo creates the remote first**: an empty workspace with a remote
  that does not exist yet no longer dead-ends in the clone step. New repos are
  private by default.
- **Existing-repo heal**: a local repo without a remote gets one created and
  `origin` attached instead of "already exists".
- **The panel acts on the project it shows**: validate, init, stash, reset,
  branches and config follow the workspace field (the loaded chat's project).
  Before, the panel showed one project and the buttons touched the default one.
- **Agent tab line**: branch and remote state with a Configure link; a
  successful Create repo refreshes it.
- **Clone into an empty workspace answered 500** after a successful clone.
  Fixed, and a failed clone no longer leaves a half-written `.git` behind.

### Scheduled jobs

- **A daily job fired once and never again**: `/cron at 09:00` recomputed its
  next slot from the wall clock, so it stayed on the same day whenever the
  slot had already passed. It now advances from the slot that fired.

### Speech

- **Cold start no longer fails**: a request that arrived during the first
  dependency install saw "process alive", skipped the health check and errored
  after about 8 s while the install takes about 40 s. The fast path requires
  confirmed health now.
- **Honest idle hint**: the Voice line states the real cold start (up to about
  a minute, later requests are instant).
- **Three failed starts no longer wedge TTS** until a restart; the failure
  counter decays after 10 minutes without a new failure.

### Models and context

- **`POST /vram/load` accepts `num_ctx` (or `ctx`)** and reports the value it
  used plus where it came from (request, profile, default). Before, a start was
  sized only from the table and settings, so a profile's context never reached
  llama-server.
- **Settings that the UI derived on a page render are no longer written back**,
  so a preset saved from the page keeps the values you set.
- **A `settings.json` changed on disk** since the engine read it now logs a
  warning with both states instead of silently overwriting.

### Hardening

- **Every `/git` endpoint rejects a workspace** that is not a directory on this
  machine, so reset, checkout and stash cannot fall back to the default repo.
- **`/chats` and `/skills` drop a dead workspace** instead of storing it, and
  chat autosave keeps the chat's own project.
- **`git init` rejects clone URLs** that git would read as an option or an
  `ext::` transport, and refuses to initialise inside the install directory
  when no workspace is set (that would put `settings.json` with the git token
  under version control).
- **Tool counter cap**: the per-run counter no longer grows without bound.

## [1.4.8] - 2026-10-25

### The EDIT→TEST→FIX loop, densified

- **Per-chunk test feedback ships ON** (`duo_test_feedback_chunk=True`): the
  chunk auto-test + self-fix loop was fully built but opt-in — most agentic
  runs finished without any test feedback. Both this and the final gate are
  on by default now.
- **Edit→test mapping** (`hive_functions/testmap.py`, pure stdlib): the auto
  test runs the test files that cover what was written instead of always the
  full suite. Name conventions (pytest/jest layouts, tests/ placement) plus a
  bounded python import probe; no match → full suite. The completion veto's
  auto-verify uses the same mapping.
- **Auto-Verify on veto**: the completion veto no longer asks the model to
  run tests (small models often ignored that, and the retry slipped through
  unverified). The harness runs the suite itself: green → completion accepted
  as verified and the gate re-arms; red → concrete failures into the coder
  context; no test suite → the smoke-test nudge (nothing ran is not a
  failure).
- **Scoped test runs**: `run_tests(paths=...)` with `test_cmd_scoped`
  templates (python/js/ts) and a no-match fallback to the full command — a
  jest "no tests found" must not read as red. `python -m pytest` replaces the
  bare `pytest` call, which is not on PATH everywhere (every auto-test read
  as a false red on such machines).
- Verify-gate suite grew 9 → 16 checks; new testmap suite (15 checks).

### Frontend

- **Streaming performance**: four hotspots fixed — the speaker-button sync
  deep-cloned and laid out every chat bubble 4×/s (now: active bubble only,
  detached clone, no forced layout), live markdown re-parsed the whole answer
  every frame (now ~8 renders/s with a trailing paint), think blocks rewrote
  their full text per frame/event (now delta appends on a persistent text
  node), and the perf bar painted on every token event (now 4 Hz).
- **Run stats line**: a muted DeepSeek-style footer under the final answer —
  elapsed, tokens, cached, t/s, model on hover. The `done` event now names
  the model, and the direct path reports real usage (include_usage) instead
  of a chars/3 guess. The stats persist on the assistant message (structured
  stash on the footer — every autosave re-attaches them, not only the first),
  so a reloaded chat shows the same line.
- **Context-fit warnings**: every context input (all four duo ctx fields, the
  per-agent sliders, on load and on model change) shows the real VRAM
  estimate and marks it red over budget — a warning only, never a block; the
  run-start preflight still decides. Per-agent slots render one compact line,
  full detail on hover.
- **Models chip**: the header shows which model(s) the selected mode calls
  (coder/planner in duo, analyst+synthesizer in pipeline, direct otherwise) —
  one muted chip, full names on hover.

### Preset autoload guard

- The startup auto-load re-applied the active preset snapshot at EVERY
  engine boot and persisted it — silently reverting everything the user
  saved since the last preset load. A preset application now stamps
  `preset_applied_at == settings_saved_at` in one write; the boot skips
  re-applying when settings are newer. Old files without stamps keep the
  historical apply-always behavior.

### Engine/watchdog and measured fixes

- **Watchdog handshake**: the headless watchdog had no marker — it raced a
  manual `start_hivemind.bat` for port 8001 (winerror 10048). It now writes
  a heartbeat marker, supports `stop`, and `start_hivemind.bat` stops it in
  the kill path only (answering "N" keeps the watchdog protecting the kept
  instance).
- **GET /chats off the event loop**: per-chat disk-bytes glob+walk measured
  a 1.77 s loop stall on 480 chats — one `to_thread` for the whole map.
- **Gateway journal cursor**: the mirror re-downloaded the FULL frame window
  twice per 5 s tick; it now sends the cursor it always tracked, and the
  second-run peek fetches meta-only.
- **Blob store binary-safe + html blobified**: text-mode writes corrupted
  any payload containing literal CRLF (`\r\n` → `\n\n`, lossy for chats
  written since early October; found by the real-chat roundtrip suite);
  blobs are bytes now
  with a magic prefix, legacy files repaired on read (Windows). The rendered
  `html` — the biggest inline payload (1.1–2.7 MB per chat) — is blobified
  like cp/images.
- **Monotonic run/slot clocks**: run deadlines, `last_used` and `pinned_at`
  ran on wall clock (NTP jump = spurious run expiry / mass eviction). The
  idle monitor kills outside the manager lock (the kill held it ~10 s) with
  a freshness re-check, excludes mid-load slots, and stamps last_used at
  claim time. The pre-explore LLM client retries 5× instead of 30 and never
  retries a ReadTimeout (was: up to 30 × the read window).
- **Queue-aware AMD commit wait**: the 2–6 s Vulkan commit sleep ran after
  every load; it now fires only when a successor is actually pending
  (load-sequence bump / queued prefetch). The collision retry remains the
  net.
- **MoE KV cache profile override** (`kv_cache_type` profile key; default
  stays q4_0) and **`llama_gpu_layers_auto`** (omit `--n-gpu-layers` so
  llama.cpp fits layers to free VRAM itself; default off).
- **Whisper warm server wired**: `preload()` spawned `whisper-server` since
  1.3.11 but transcription always paid the CLI's model load. The warm path
  is used first now; any transport error falls back to the CLI.
- **Planner-handoff ctx pin**: planner==coder loads the planner slot at
  `max(planner_ctx, coder_ctx)` so the coder reuses the slot instead of a
  kill+reload (15–60 s + KV loss). The pin is announced; the graceful
  cascade keeps the worst case identical.
- **run_tests parallel with reads**: one run_tests in a read-only round runs
  concurrently with the reads (up to 90 s no longer serialized behind it);
  any stateful/write tool keeps the fully serial path.
- **duo e2e smoke**: `run_code_duo` is driven end-to-end on a scripted
  llama-server (regression coverage for the duo core).
- Completion-veto auto-verify hardening: the status
  events actually reach the stream, the inline verify run emits heartbeats
  and grants a deadline grace, and "no tests ran" (manifest but zero tests)
  is a smoke-test nudge, not a red suite.

### Hardening, simplification and measured tuning

- **Simplification of the grown subsystems** (behavior-preserving,
  180 suites green): dead retry branches in the llama client removed,
  the VRAM budget guard extracted from ensure_loaded, the
  duplicated /props adoption unified, six atomic-write closures collapsed
  into one.
- **Windows blocklist bypass closed**: the POSIX drive rewrite
  (`/c/users` → `C:/users`) could complete a dangerous pattern after the
  entry check — the rewritten command is re-checked now.
- **UX quick wins**: `lang="en"` + the last German failure strings, the
  auto-mode description names what actually routes (keyword rules vs
  decider), every non-green run-end reason carries a one-line actionable
  hint, opt-in browser autostart (env-gated, headless restarts never
  spawn windows).
- **Measured flag tuning** (see above): hermes coder without draft-mtp
  and with eager loading; `llama_mlock` actually works now; the
  registry-MTP env bypass closed; speculative models keep mmap (Vulkan
  OOM guard).
- MiniCPM-V-4_7: the DSpark drafter moved to the Q6_K build; the retired
  AD variant and old drafters removed from the shared model folder.

### Voice over Telegram

- A voice note now runs the full chain: transcription -> decider ->
  run. The from_voice flag was dead code since 1.4.6 (frozen-dataclass
  assignment silently failed) - spoken notes always ran as
  settings[mode] instead of letting the decider route them.
- to_wav16k defaulted to tmp_dir=None: every voice note 500ed at
  Path(None) before the audio was decoded. Defaults to %TEMP% now.

### Decider

- /decider <on|off|shadow> over Telegram (bare = status incl. model).
  OFF unloads the encoder model (~1.8 GB RAM) immediately via the new
  settings-react hook; ON loads it lazily at the next decision.
- DecisionCache survives engine restarts (context/decider_cache.json,
  7-day TTL, best-effort IO).
- German input: routing matchers carry German stems.

### Security

- External-bind guard: a non-loopback HIVEMIND_HOST bind requires
  HIVEMIND_INTERNAL_TOKEN from non-local clients (the API can write
  files and execute commands). Loopback unaffected.
- The risk of `duo_action_approval_enabled=False` is documented next to
  the setting.

### Updater / Installer

- Prune logic extracted to deploy/update_prune.ps1 (the inline
  PowerShell broke in cmd quoting - prune and manifest rewrite were
  silently skipped).
- Installer: Models step skippable; optional decider environment
  (gliner2 + torch CPU + transformers + model weights).
- frontend: parallel write_file streams get per-card pending tabs (the
  "stuck in generation" hang); dead voiceEnableDefaults /
  updateComposerToolStatus calls removed.


### Telegram

- `/status` shows the engine's active run, so a run started in the browser is
  visible on the phone.
- The phone sees WHAT the routing decider decided, not only that it ran.

## [1.4.7] - 2026-10-21

### Installer

- `install.bat` offers Microsoft Core Utils as a new optional step [4/9]. It
  detects an existing install (`where grep`), asks before installing and runs
  `winget install --id Microsoft.CoreUtils`. Every outcome (already there,
  winget missing, install failed, skipped) continues the install; nothing
  aborts. Without them the coder prompt points at the built-in tools, with them
  the model can use `grep`, `sed`, `awk`, `find` as it was trained.
- The remaining steps are renumbered to 9.

### Windows shell awareness

- The coder prompt now states whether this Windows box has POSIX tools. Models
  are trained on GNU coreutils and write `grep`, `sed`, `awk`, `head`, `find`;
  without them those calls fail. With Microsoft Core Utils installed
  (`winget install Microsoft.CoreUtils`) the prompt says so and the model can
  use them as it was trained. Without them it names the built-in tools
  (`search_code`, `read_file`, `find_files`) and the PowerShell cmdlets instead
  of guessing.
- `tools/env_check.py` reports the coreutils state and the install command.

### Telegram

- The browser owns the run mode. A phone `/mode` override only survives while
  the engine mode is unchanged; switching modes in the UI makes Telegram follow
  the frontend again instead of running the old override forever.
- New `/follow on|off` (default on): a phone message continues the chat the
  browser used last while it is fresh (one hour). A run started in the UI can
  be continued with a plain "go" from the phone. Off, the phone keeps its own
  `[TG]` chat.

### Fixes

- The post-run hooks (insight extractor, skill distiller) no longer pick
  `agents.judge.model` as their worker. They used to load the judge at ctx 4096
  after every run and evicted the still-warm coder to make room, so the next
  run paid a full coder load. They reuse whatever model is already loaded and
  only fall back to refiner, analyst, judge in that order.
- Text to speech: when the sidecar answers 200 without audio, the engine now
  reports `TTS_ENGINE_BROKEN` with the sidecar log hint, retries once with the
  shipped default voice and then holds a five minute cooldown instead of paying
  a synthesis round trip for every sentence. The read-aloud prefetch keeps a
  no-op catch, so a superseded fetch can no longer surface as
  `Uncaught (in promise)`, and a broken engine clears the queue.

## [1.4.6] - 2026-10-21

### Routing decider (no GPU judge needed)

- One decision engine (`decide_from_signals`) for both the sync and the async
  path - the precedence logic used to exist twice.
- The encoder now classifies **concrete actions** (`asks_a_question`,
  `write_new_file`, `edit_existing_code`, `debug_a_problem`, ...) instead of
  abstract `direct|agentic`: 14/14 on the probe set vs 9-10/14, ~630 ms per
  decision (one forward pass for route + planner).
- The plan decision is a local heuristic (no model, 11/12 on the probe set);
  `routing_planner` gained `heuristic` as a value and `auto` now means it.
- Threshold calibrated to the new score range (0.55, was 0.85 - that escalated
  almost everything); `latency_ms` reports inference time, not model load.
- Fixed: `shadow` mode no longer silences the judge; the short-prompt shortcut
  no longer bypasses the decider (a 9-word code task used to run as chat).

### IDE integration

- New `POST/GET/DELETE /context/editor`: an IDE reports the open file,
  selection and diagnostics (per workspace, 300 s TTL, 4k char selection cap).
- The block reaches the prompts (direct/pipeline via `_make_messages`, agentic
  via the duo coder prompt) and the run record only keeps a summary
  (`file`, `selection_chars`, `diagnostics`) - never the code.
- MCP server hardened: paths outside the workspace are rejected
  (`PATH_OUTSIDE_WORKSPACE`) instead of silently rewritten; the governance tiers
  are enforced on every dispatch path; header (32 KB), body (2 MB), concurrency
  (8), batch (16) and request-timeout (300 s) limits; stdio answers an oversized
  line instead of dropping it; per-call log line (`[MCP-CALL] ...`).
- `/internal/tool/exec` (the endpoint MCP and IDEs proxy into) got a loopback
  host guard and requires `HIVEMIND_INTERNAL_TOKEN` for exec tools; read/write
  stay available, the workspace lock is server-side.
- Docs: `docs/mcp.md` (both directions, tiers, limits, env reference).

### Telegram

- `/help` is generated from the command spec, so every command is listed
  (22 instead of the curated subset) and ships an inline keyboard: tapping a
  command runs it - it never starts a run.
- A command that needs a value asks first; the next message is the value,
  `stop` cancels.
- Voice notes now go through the decider: `mode=auto` plus an explicit
  `duo_agentic_mode=false`, so a spoken note is not forced into a coder run.

### UI

- The agentic context block is a card now: header, label column, compact
  fields with a `tok` unit and a muted VRAM estimate instead of a stack of
  orange number inputs. The planner row only shows when "Planner = Coder" is
  off.
- The plan step offers three choices only: always plan, decider decides, never
  plan. Older values (`auto`, `heuristic`, `judge`) still resolve and stay
  visible in the status line instead of being rewritten silently.
- The routing card sits under MODE in the Agents tab and only appears while
  the mode is `auto`: decider, judge and the plan step. The plan row is called
  "Plan step" and says that the planning MODEL lives in Agents, because the
  old "Planner" label read like a model choice. Live line: `Auto -> decider (encoder, CPU) · planner:
  heuristic (free) · threshold 0.55`, plus a warning when a fixed mode
  bypasses the routing entirely.

### Fixes

- In `auto` mode the persisted `duo_agentic_mode` no longer hijacks the route:
  a stored agentic flag (a preset sets it) used to send every auto run straight
  to code_duo, before the decider was asked. A simple question ended up in a
  coder run. Now the flag only forces agentic when the decider is off; an
  explicit request travels as `agentic_force` (the Telegram `/mode agentic`
  sends it), so an intentional agentic run still works.
- The feature search finds voice and routing: "tts", "stt", "routing", "auto"
  and their German twins expand to the real labels, and explicit index entries
  cover the Voice card (TTS/STT toggles, voice, speed, volume) plus the mode
  row, the routing selects and the plan step. Multi-word aliases now expand to
  a list of terms instead of one phrase that could never match.

### Fixes

- Text to speech no longer fails silently per sentence: when the sidecar
  answers 200 without audio (pocket-tts raised `string keys in translate table
  must be of length 1` for the fetched voice config), the engine classifies it
  as `TTS_ENGINE_BROKEN`, retries once with the shipped default voice, and then
  holds a five minute cooldown instead of paying a synthesis round trip for
  every sentence. The error carries the sidecar log hint.
- The read-aloud prefetch keeps a no-op catch, so a superseded fetch can no
  longer surface as `Uncaught (in promise)`, and a broken engine clears the
  queue instead of retrying the rest of the answer.

### Telegram follows the frontend

- The mode you pick in the browser is now the default for phone runs. A
  `/mode` override from the phone only survives while the engine mode is
  unchanged; as soon as the UI switches modes, Telegram follows it again.
- New `/follow on|off` (default on): a phone message continues the chat the
  browser used last while it is fresh (one hour), so a run started in the UI
  can be continued with a plain "go" from the phone. Off, the phone keeps its
  own `[TG]` chat as before.

### Cleanup

- Removed dead code (`_maybe_add_until_finished_block`,
  `reset_read_guard_after_compression`, `_fallback_explore_prompt`,
  `wait_approval_decision`, `reset_to_base_configs`) and the never-read
  `routing_pipeline_allowed` setting; `mcp_servers` is marked reserved.
- `deploy/recommend_models.py`: suggests a start config from the detected
  VRAM/RAM plus the measured tok/s per model.
- Model catalog: `spark-x2.6:4b` pinned to `XHToken/Spark-X2.6-4B-GGUF`
  (replaces the Spark-X2.5 entries) and `lfm2.5:24b-a2b` pinned to
  `LiquidAI/LFM2.5-24B-A2B-GGUF` with its DSpark drafter sidecar
  (`LFM2.5-24B-A2B-DSpark-F16.gguf`, 0.6 GB). The profile carries the
  calibrated `moe_cpu_experts` (24, measured 6051 MiB @c4096) so the VRAM
  pre-flight and the loader agree: 5.91 GB @4k, 6.54 GB @32k on an 8 GB card. Both have profiles and automap
  entries; `tests/test_model_catalog.py` pins repo, filename and drafter so a
  renamed asset cannot silently download nothing again.
- `model_configs/models/spark-x2.6_4b.json` for Spark-X2.6 (4B, Q4_K_M): sampling
  per model card, thinking on by default (`spark-x2.6` joined the reasoning
  bases), tool calls work through the embedded template
  (`tool_calls` + `finish_reason=tool_calls` on b11456) - no external
  `spark25` parser needed on llama.cpp.
- Docs: profile-naming example clarified; the docs no longer reference
  `deploy/fetch_tts.py`, `core/sidecar.py` or `RESULTS.md` (none ship).

## [1.4.5] - 2026-10-20

### Fixed

- **LLM pre-explore could never run: three module globals were missing.**
  `hive_functions/pre_explore/llm.py` used `global _llm_client, _llm_client_lock,
  _pre_explore_usage` but never defined them at module level, so the first read
  raised `NameError: name '_llm_client_lock' is not defined`. Every pre-explore
  LLM call burned 30 retries and ended in `LLM FAILED after 30 attempts` - the
  whole exploration silently never happened. The names are defined now, and a
  test walks the AST of every pre-explore module to make sure a `global`
  statement always has a matching module-level definition.
- **Parallel pre-explore crashed on `asyncio.gather`.** `runner.py` wrapped the
  gather in `asyncio.create_task()`, which requires a coroutine - `gather()`
  returns a future, so the step failed with `a coroutine was expected, got
  <_GatheringFuture pending>`. It uses `ensure_future` now.
- **A pre-explore failure can no longer take the run down.** `_xparallel_results`
  was only bound on some paths, so an early error (for example a failed VRAM
  pre-flight check for the explorer model) ended in `UnboundLocalError` at
  `state.update`. The variable is pre-initialised, and the pre-explore phase is
  wrapped: it logs the full traceback, tells the user, and continues with the
  static repo map instead of aborting.

### Added

- **Opt-in downloader for the routing decider.** The release zip still ships no
  weights; `deploy/fetch_decider.py` fetches `fastino/GLiNER2.5-Decide` into
  `models/decider/` and prints the two settings to use. The Python dependency
  (`gliner2` + torch) stays out of the normal install and lives in
  `requirements-decider.txt`. Without both, `routing_decider` stays off and the
  LLM judge decides as before.

## [1.4.4] - 2026-10-20

### Added

- **Token statistics now answer "which model, how fast, how stable" instead of
  only "how many tokens".** Each run records the phase durations
  (`phases_ms`) and both the requested and the resolved mode, and
  `/soul/token-stats` returns three aggregations: `by_model` (per model *and*
  role: coder, planner, critic, pre-explore, direct — plus the pipeline stages
  analyst, refiner, synthesizer, vision), `by_model_by_day`, and `by_mode`
  (which route actually ran: `code_duo`, `direct`, `pipeline`).
  The Soul panel renders a compact model list (speed · crash-free) and a mode
  list; clicking a model filters the run list below to the runs that model
  touched.
- **Real decode-speed fallback from the llama-server logs.**
  `deploy/backfill_speeds.py` parses `eval time … tokens per second` out of
  `logs/llama_server_*.log`, maps the GGUF file name to a model tag via
  `models.json` and stores a median per model in `token_stats.json`. Records
  without phase timing show that measured rate (marked `~`) instead of nothing.
- **Pipeline runs are measurable now.** The pipeline runner reported no usage at
  all: `requests 0`, `prompt_tokens 0`, no phase data, and its token count was a
  characters/3 guess. `chat_stream` gained an opt-in `usage_out` (default off, so
  direct and duo paths are untouched) and the run wrapper around
  `pipeline_chat_stream` reports every stage as `usage_meta` + `run_meta`, with
  its own PhaseTimer bucket. A pipeline run now records e.g.
  `requests 4`, `prompt_tokens 4205`, `phases {analyst 1100, refiner 133,
  critic 600, synthesizer 172}` and the matching `phases_ms`.

### Fixed

- **`/static/*` no longer hides a deploy behind the browser cache.** The
  `?v=` token only changed when someone remembered to bump it; a middleware now
  sends `Cache-Control: no-cache, must-revalidate`, so a normal reload is
  enough.
- **User stops no longer count as failures.** `crash-free` is
  `completed / (runs − abort − graceful_stop)`: stopping a run yourself says
  nothing about the model.
- **Roles that were configured but never ran are not counted.** The critic
  appeared in 70 duo records without a single critic round, which made the model
  list report runs that never happened.

- **The stream handler no longer swallows error tracebacks.** It logged
  `logger.exception` from a different block than the `except`, so every
  `/stream` failure printed `NoneType: None` and the cause was unreadable. The
  traceback is now captured where the exception happens and logged with it.
- **Routing groundwork (opt-in, inert by default).** `routing/decider.py` adds a
  resolver with three independent switches - `routing_decider` (a CPU encoder,
  GLiNER2.5, no VRAM), `routing_judge` (the existing LLM judge) and
  `routing_planner` - each `off | shadow | on`. Defaults reproduce today's
  behaviour exactly (`decider=off, judge=on, planner=auto`); an existing
  `settings.json` without the keys is resolved through `DEFAULT_SETTINGS`, so a
  missing key never silently disables the judge. The encoder is an optional
  dependency: without `gliner2` the resolver logs one warning and falls back to
  the judge. The decider can only pick `direct` or `agentic` - it never selects
  the pipeline route. A missing dependency, a timeout or a broken judge falls
  back instead of failing the run.

## [1.4.3] - 2026-10-19

### Fixed

- **write_file could hang forever on a folder the engine may not write into.**
  The atomic write used `tempfile.mkstemp(dir=<target>)`. CPython treats
  `PermissionError` there as a name collision while `os.access(dir, W_OK)` says
  the folder is writable - and on Windows that check reads the read-only
  *attribute*, not the ACL, so it is nearly always true. In a sandboxed/ACL-locked
  workspace the call looped up to `TMP_MAX` (2**31-1) at 100 % CPU: the coder
  called `write_file`, the UI sat on "Processing context..." for eleven minutes,
  and the file was never created. All seven atomic write paths now create the temp
  file through `_mkstemp_bounded()` (`O_CREAT|O_EXCL`, at most 16 names, a real
  permission error propagates on the first try), and `write_file` answers the model
  with `WRITE_FILE_PERMISSION` naming the sandbox/ACL cause instead of spinning.
- **Same trap in the STT temp WAV** (`core/stt_audio.py`): a locked-down `%TEMP%`
  could hang a transcription. It now creates the file the same bounded way.
- Settings panel nesting (regressed in 1.4.1, fixed in 1.4.2) and the gated
  `/prefetch/stats` route stay as they are; nothing else changed.

### Note

Start HiveMind by double-clicking `start_hivemind.bat`, not from inside an
agent's restricted terminal - otherwise the engine inherits a write sandbox that
only covers the HiveMind folder.

## [1.4.2] - 2026-10-19

Hotfix for 1.4.1: the settings sidebar came up broken and the Prefetch card had
lost its endpoint. It also includes additional fixes that followed 1.4.1.

### Fixed

- **Broken sidebar in 1.4.1**: an extra `</div>` (left over from removing the
  per-role preload rows) closed the Configs panel right after the "Startup
  Preload" card. Everything below it — Keep-Alive, Voice, Smart Preload, Model
  Config, Energy, Git, Telegram — rendered outside any panel, so those cards
  stayed visible under *every* tab and could not be scrolled. Memory, Soul,
  Models and Chats fell out of `#sidebar` into `<body>` and their tabs went
  blank. One line removed; the panel nesting matches 1.4.0 again.
- **`/prefetch/stats` returned 404**: the endpoint lived in the debug router,
  which is gated behind `debug_api_enabled` since 1.4.1 — and that defaults to
  off. The Prefetch card loads the stats on every panel open, so the route now
  lives in the always-mounted core router. No user-facing setting to change.

### DSpark drafter (Sharp-MiniCPM)

- **Ships with the installer**: the two Sharp-MiniCPM5-2B specs download
  `openbmb/MiniCPM5-2B-DSpark-GGUF` (`MiniCPM5-2.6B-DSpark.gguf`, ~650 MB) as a
  sidecar — never registered as a model. Sidecars are now checked *before* the
  `--only-missing` skip, so an existing install gets the drafter on a re-run.
- **Enabled for the Sharp-MiniCPM profiles**: `model_configs/models/`
  `minicpm5_2b-sharp.json` carries `dspark_draft_filename` + `dspark_draft_n_max: 2`.
  Measured with the app's own llama flags (AMD Radeon iGPU, Vulkan0, 16 threads):
  target alone 14.1 tok/s, DSpark n-max 2 10.6 (49% acceptance), n-max 4 7.7
  (34%) — slower on this laptop class. `HIVEMIND_DSPARK_SPEC=0` turns the
  drafter off machine-wide without editing a profile.
- **`dspark_draft_n_max` is honoured**: the profile field existed but nothing
  read it; every DSpark model ran with the global default (10).

### Under the hood

- `core/duo_runner.py`: the module-level helpers and the stable callbacks
  moved into `core/duo/preflight.py` (no behavior change, re-exported).
- Stuck handler: `loop_detected` is initialized before the extracted handler
  runs — the `UnboundLocalError` aborted every run after the first tool call.
- Verify gate: a completion accepted after one veto is now marked unverified
  and reported instead of silently passing.

## [1.4.1] - 2026-10-18

Reproducible installs, no dead switches, less information disclosure.

### Added

- **`deploy/gen_settings_docs.py`** - the generator behind `docs/settings.md`.
  The table had drifted (204 of the then-236 keys); it is now regenerated
  (237 keys) and `--check` fails the suite when the doc is stale.

### Fixed

- **Reproducible installs**: `uv.lock` ships (64 pinned packages) and both
  installers sync from it (`uv sync --frozen`), so a release installs exactly the
  versions it was tested with instead of whatever is newest that day.
- **Dead switches removed**: `automap_code_duo_enabled`,
  `automap_duo_pre_explore`, `automap_duo_parallel_preexplore`,
  `automap_pipeline_websearch_enabled`, `duo_distilled_executor` and the per-role
  `startup_preload_{analyst,coder,judge_in_agentic}` were read by nothing. The
  Automap card now drives the real settings (`duo_pre_explore`,
  `duo_parallel_preexplore`, `pipeline_websearch_enabled`), startup preload has
  one honest switch, and the three per-role preload rows are gone.
- **Debug API closed by default**: `/debug/tasks` (asyncio task stacks with file
  paths), `/debug/models`, `/thinking/debug` and `/budget/debug` were mounted on an
  unauthenticated loopback API. New `debug_api_enabled` (default off) gates the
  whole router.
- **Write-truncation log no longer stores user code**: `logs/write_truncations.jsonl`
  kept the full raw `write_file` call (up to 64 KB of generated file content per
  entry, never rotated). It now records `path`, `raw_len`, `finish_reason` and
  `json_complete` only - still enough to see that a call was cut off mid-JSON.

## [1.4.0] - 2026-10-17

Voice, end to end: speak answers here, dictate runs from the phone, and hear the
answer back. Everything is opt-in and nothing starts until you turn it on.

### Added

- **Text to speech (Pocket TTS, CPU only, off by default).** A Voice card block
  with a master switch, seven shipped English voices (default `anna` - `cosette`
  is a non-commercial recording, see `docs/voice_licenses.md`) a speed control
  (`1.08` - Pocket TTS has no speed parameter, so HiveMind time-stretches the audio
  with WSOLA and keeps the pitch), a "Play sample" button and a clear engine
  status line. The speaker button on every answer reads that answer - it is
  hidden unless TTS is on, reads the bubble at click time (works on a still
  streaming answer) and never autoplays.
- **The TTS engine is a supervised sidecar, not a dependency.** It starts through
  `uvx` on the first request (isolated environment, PyTorch never enters
  HiveMind's venv), answers `/health` when ready, is stopped at exit, and shuts
  itself down after `tts_idle_stop_s` (default 900 s). Without `uvx` it fails with
  a clear code instead of downloading 200 MB.
- **Read aloud** (four switches in the Voice card): direct mode reads the whole
  answer; agentic runs read the plan first and then the coder's answer; ask-user
  questions and the defensive gate / approval cards can be spoken too. One item at
  a time, stopped by Stop, long text cut at a sentence boundary.
- **Telegram voice notes in** (`voice_in` / the switch in the Telegram card): the
  note is downloaded (20 MB, 300 s caps), transcribed by the local engine and the
  transcript runs exactly like typed text - same owner/private gates, same
  approvals. Every `STT_*` code is translated into a sentence.
- **Telegram answers as voice notes** (`voice_out` / the switch in the Telegram
  card): the final answer is additionally sent as a voice note (`sendVoice`,
  Ogg/Opus) through the same owner-only `send()` boundary. A TTS failure is a log
  note, never a broken run.
- **Installer voice step** (opt-in, four choices): speech to text only, both, text
  to speech only, or skip - plus `deploy\setup_voice.bat [model] [--tts|--both]`
  for later and `install_linux.sh --voice|--tts|--both`. Whatever you skip stays
  one click away in the Voice card, and all three paths call the same fetch code.
- **`GET /tts/status`, `GET /tts/voices`, `POST /tts`** (`format=wav|opus`,
  `X-HiveMind-Duration/Voice/Speed` headers). The voice list is served from one
  place; the UI builds its dropdown from it.
- **Settings search** finds the new features by their everyday names (English and
  German: `tts`, `vorlesen`, `read aloud`, `diktieren`, `microphone`, `voice note`,
  `telegram voice`).

### Fixed

- **Every `/stt` request returned `STT_EMPTY`.** The temporary WAV was created
  with `tempfile.mkstemp(...)` and the fd was never closed; on Windows the file
  stayed open for writing, the parakeet/whisper child could not read it
  ("failed to read audio data") and the endpoint reported "no speech". The
  regression
  test now requires the decoded WAV to be readable *and* deletable by a second
  process.
- **Speech blocked the whole UI.** `/tts` ran the sidecar start (20-30 s on the
  first request) directly on the event loop: SSE, status polling and every other
  request stalled. Synthesis, Opus encoding, audio decode and transcription now
  run in a worker thread; `/tts/status` answers in ~20 ms during a synthesis.
- **The TTS restart budget counted successful starts:** after three normal idle
  shutdowns the fourth start refused to run ("failed to start three times"). Only
  consecutive failures count now, and a healthy start clears the budget.
- **The mic button rendered as a small white box** (the stylesheet still carried
  an old cache-buster) and the "speech to text" sub-block stayed visible after
  switching it off (the toggle did not update the in-memory setting). The button
  now has the send button's footprint (40x40, 7 px radius, red, pulsing while
  recording) and both master switches collapse their blocks immediately.
- **Installer step numbering** said `[x/7]` for the first five steps and `[x/8]`
  for the last three after the voice step was inserted.

### Changed (tools, sandbox, Linux)

- **Write tools that were never gated now ask**: `edit_ast`, `replace_lines` and
  `patch_file` write files and were missing from the approval list - with phone
  approvals on, the model could rewrite a file without a card. The policy (what is
  gated and, more importantly, what is deliberately not) is now written next to
  the list.
- **The dispatcher refuses what the run does not offer**: a name outside every
  mode's tool list (`patch_file`, a resurrected legacy handler) and a
  machine-changing tool outside the current mode (a chat or read-only run calling
  `write_file`/`run_bash`) are rejected before a handler runs.
- **Malformed tool arguments are an error again** in the agentic loop: broken JSON
  used to become "no arguments" and the tool ran with defaults (a `list_dir` on
  the workspace root instead of the intended folder). The duo path already did
  this; the agentic loop now matches.
- **`start_background` goes through the destructive gate** like `run_bash` (it
  runs the same kind of shell command and was only protected by the approval
  switch).
- **`search_code` runs without a shell**: the backends were shell strings built
  from the model's pattern and path (`rg … "pattern" 2>nul`, `grep … | head -50`).
  A read-only tool that runs without an approval prompt must not hand cmd a
  string; every backend is an argument list now and the 50-line cap is applied in
  Python.
- **Linux gets per-tool limits**: Windows job objects have no twin on POSIX, so
  the only limit was the service-wide `MemoryMax` - a runaway `run_python` could
  take the whole server down. `RLIMIT_AS` / `RLIMIT_NPROC` / `RLIMIT_CPU` are
  applied per child (same settings keys, `0` = off), and the unit now carries
  `HOME`, `UV_CACHE_DIR` and `HF_HOME` for the speech sidecar.
- **Linux installer**: no longer copies `settings.json`/`sessions`/`logs` from a
  developer checkout into `/opt/hivemind`, runs its voice step as its own step
  after llama.cpp, installs `requirements-voice.txt` when the extras are missing,
  and pre-warms the TTS cache for the service user instead of root.

### Fixed (voice polish)

- **License documentation for the audio stack** (`docs/voice_licenses.md`): the Pocket TTS
  model is CC BY 4.0, the code MIT, and the shipped voices come from four sources
  with different terms. **`cosette` is Expresso = CC BY-NC 4.0 (non-commercial
  only)**, so the shipped default is `anna` (CC BY 4.0) now; `cosette` stays
  selectable and is labelled non-commercial. The Voice card prints the license per
  voice and the attribution line, the README links the table.
- The "Play sample" button wrapped onto two lines (it borrowed the 40x40 icon
  button); it has its own text-button style now.
- The per-answer speaker button moved from the header into a footer under the text
  and only appears once the answer has content - in the header it floated over an
  empty bubble and looked attached to the user's message.
- **Read aloud starts ~7x sooner**: the text is queued in chunks (first one ~60
  characters, then up to 240) instead of one 600-character request, the next chunk
  is fetched while the current one plays, and the engine reuses one keep-alive HTTP
  client. Measured warm: 49 characters -> 0.9 s, 98 -> 1.6 s, 320 -> 6.5 s before
  the first sound (the sidecar is pre-warmed on page load when TTS is on).
- Turning the TTS master on now enables the two answer switches (direct + agentic)
  when none was set, so "voice on" actually speaks without a second visit.

- **Volume control and a louder default**: the sidecar returns speech at about
  -15.5 dBFS peak (measured), i.e. 12-15 dB quieter than a normal speech file. The
  engine now levels every chunk to -1.5 dBFS (`tts_normalize`) and the Voice card
  has a volume slider (`tts_volume`) that applies to read-aloud, the per-answer
  speaker and the sample.

- **Read aloud no longer narrates the tool output**: the extractor strips tool
  chips, websearch result blocks, tool-call rows, think blocks and code panels
  before speaking, so a direct-mode answer is read as the answer - previously the
  whole bubble (every search result included) went to the engine.

- **Voice notes for mirrored runs**: a run started in the browser now sends the
  voice note to the phone as well. The mirror path relayed text only, so "answers
  as voice notes" never fired for anything but a phone-started run.
- **A gateway restart no longer looks like a dead bot**: the replay protection
  discards what arrived while it was offline; the owner now gets one short note
  telling them to resend.

- **Presets are complete snapshots and loads are non-destructive.** Loading a
  preset now MERGES the per-agent config instead of replacing the whole dict, so a
  preset saved before a role or field existed can no longer wipe its
  `max_tokens`/`thinking_budget` (the reported "output budget resets and answers
  get cut"). The live pipeline is refreshed right after a load (it used to keep the
  pre-load budgets, which the next save then stored back), the save carries the
  agent cards that are on screen, and the load no longer blocks the UI with an
  alert. A regression test asserts that a snapshot contains every persisted
  setting (secrets and machine paths stay out).
- **Download catalog fixed**: the Hermes entry pinned file names the upstream repo
  had renamed, so a fresh install fetched neither weights nor projector. The
  README table now lists the real repo and the measured download sizes.

### Telegram output contract

- **Choose what a phone run sends back**: `telegram_result_mode` = `both` (text
  plus a voice note), `text`, or `voice` - the last one is a results-only channel
  where the model-generated answer arrives as a voice note and nothing else. A
  failed synthesis falls back to text; an error always stays text.
- **`telegram_progress_msgs`** silences the status line and the tool-call lines.
  Approval cards and the final result are unaffected - they are safety and result,
  not progress.
- **`tts_preload_run`** (Voice card) warms the speech engine when a run starts, so
  a phone-only flow speaks in about a second instead of paying the cold start. The
  gateway calls the new `POST /tts/preload` right after the user turn is written.

- **A broken Python environment is diagnosed instead of guessed.** A fresh
  1.3.8 install on Python 3.14 reported `cannot import name 'ArgsKwargs' from
  'pydantic_core._pydantic_core'`. The
  launcher's env check now prints the interpreter, the pydantic/core versions and
  the compiled module's size, names a shadowing copy, reinstalls **wheels only**
  (`--only-binary :all:` - a source build is how a half-written extension
  happens), and then walks the real causes in order: antivirus quarantine, a
  mismatched pair, a fresh venv, a fresh folder. `pydantic>=2.11` is now an
  explicit dependency, because an old `pydantic_core` next to a new `pydantic` is
  exactly what raises that error.

- **Installer: the venv is pinned to Python 3.14.** `uv python install
  3.14` failed when an unmanaged `python3.14.exe` existed in `~/.local\bin`; the
  installer noted it and continued, uv then chose **3.15**, where `tree-sitter`
  has no wheel - the source build needs MSVC and killed the install. The
  interpreter is now pinned (`uv venv --python 3.14`, `uv sync --python 3.14`), a
  `--force` retry replaces the foreign executable, a missing 3.14 stops with
  instructions instead of falling back, and the finished venv is asserted to be
  3.14. A leftover `.venv` without `python.exe` is cleared first (that used to
  fail with "not a valid Python environment" on the second run).
- **A stray line in `install.bat`** printed `Der Befehl "ERROR-every-second-run"
  ...` at the start: an unterminated quote in a REM made the next line a command.
- **Telegram card: the voice controls grey out with voice off.** The
  result-format select and the hint lines are now greyed out and disabled together
  with the voice-note toggles.
- **Complete licence table for the audio stack** in the README: Pocket TTS model
  (CC BY 4.0 + gate terms) and code (MIT), the voice recordings per dataset
  (VCTK/Alba CC BY 4.0, Voice-Zero CC0, Expresso **CC BY-NC 4.0**), whisper models
  (MIT), whisper.cpp/parakeet binaries and the parakeet GGUF (MIT, upstream
  CC BY 4.0). Also states that no model is vendored - everything is downloaded at
  first use.

- **Env check without imports**: it reports the resolved paths, shadowing copies
  (PYTHONPATH / user site), the compiled module's size and a missing __init__.py
  (namespace package -> "unknown location"), and escalates the repair to
  uninstall + install so orphaned files are actually removed.

### Notes

- English only. Speech to text models: `parakeet-q4k` 396 MB (3.6 % micro-WER),
  `base` 141 MB, `small` 465 MB, `tiny` 74 MB - pick by RAM, the installer prompts
  once.
- Warm TTS runs at 1.25-1.85x realtime (320 chars -> 19 s of audio in 10 s). The
  first request after idle pays the sidecar start once. Text is capped at 600
  characters per request.
- Speech to text + text to speech cost ~1.4 GB of models and two uv caches, all
  outside the release zip and the repository.
- Chat push-to-talk (V2) is not in this release; the mic button appends a
  transcript to the message box, and the read-aloud switches read answers,
  the plan, the coder answer, ask-user questions and approval cards.

## [1.3.11] - 2026-10-17

Web search that actually answers, a planner-briefing cap, and the voice work
from 1.4 (all off by default).

### Fixed

- **Web search returned the same junk for every query.** Four separate causes:
  the shipped SearXNG config replaced every upstream default instead of merging
  (so no outgoing User-Agent - Wikimedia answered 403 and the wikipedia engine
  silently returned nothing), google was bot-blocked and poisoned general
  queries, `bing` answered English queries with another region's pages, and the
  tool itself pinned `engines="bing,duckduckgo"` + `language="all"`, overriding
  whatever the instance had enabled.
- **Rebuilding the SearXNG image changed nothing** in the running container: the
  image declares `/etc/searxng` as a volume, so an old anonymous volume kept
  shadowing the baked config. Every `compose up` in `searxng.bat` now passes
  `--renew-anon-volumes`.
- **A query that names Wikipedia is answered by the MediaWiki API directly**
  (descriptive User-Agent, shorter-prefix retries, ranked by title overlap) when
  the search engines return nothing useful - the case that used to return shop
  homepages. An empty engine result falls back there too.
- **A web-search budget wall no longer kills the run.** It used to set
  `loop_detected` after two exhausted calls; a run ended after 24 rounds
  with zero files written. Now the first exhaustion disables `web_search` for the
  rest of the run (the coder keeps working with its other tools) and only a model
  that keeps calling the disabled tool four more times ends the run.
- **Near-identical searches are recognised.** The dedup compared exact strings,
  so "RDP processor RAM memory" and "RDP processor graphics memory" were
  different searches. Token overlap (or three shared words) now counts, and the
  third such attempt stops the topic with a clear instruction instead of burning
  the budget.
- The result header printed the literal `{_ws_today}` instead of the date.

### Added

- **Coder briefing limit** (`duo_coder_briefing_think_tokens`, default 1500): the
  planner's thinking is injected into the coder as a briefing only up to that many
  estimated tokens; above it the coder gets the pure plan - a planner that thinks
  8-16k tokens before writing a plan otherwise poisons it. `0` = plan only,
  `-1` = always inject (old behaviour). The decision is logged as
  `[CODER-BRIEFING] mode=... think_tokens=... limit=...`.
- **Speech to text (English only, off by default):** a Voice card in the settings
  with a status line showing engine / model / ready, a Download button with
  progress for the whisper.cpp + Parakeet binaries and models, a 3 s microphone
  test, model/language/preload/thread controls, and a red mic button left of send
  that appends the transcript to the message box. Nothing runs until the switch
  is turned on; the optional audio packages live in `requirements-voice.txt`.
- `deploy/fetch_whisper.py` fetches the whisper.cpp release (whisper-cli,
  whisper-server, parakeet-cli) and the model tiers.

### Notes

- Search engines enabled in the shipped config: duckduckgo, mojeek (general) plus
  github/stackoverflow/pypi/npm/lib.rs/arxiv. google, bing, brave, wikidata are
  disabled with the reason in the file.
- Voice is English only in this release and has no chat push-to-talk beyond the
  transcript button described above.

## [1.3.10] - 2026-10-17

Workspace regression fix, plus the first, disabled piece of the voice work.

### Fixed

- **Workspace regression (introduced in 1.3.9).** The web UI sends the global
  *Workspace* field with every run, and 1.3.9 let that value beat every other
  source. Consequences on a machine whose settings came from somewhere else: a
  chat's own workspace was overridden (files landed in the wrong project), and a
  path that only exists on another machine left the run with **no** workspace at
  all - `write_file` had no root and the model looked like it had forgotten the
  project. The UI value is now treated as the default it is; only a value that
  *differs* from the setting counts as an explicit request.
- A stale workspace value no longer ends a run empty-handed: the normal chain
  (task path, chat workspace, UI setting, last used) decides, auto-commit stays
  off, and the run says which directory it used.
- A workspace fallback to the engine directory is no longer stored as "last
  used" - one accidental run used to pin the install folder for every later run.
- `searxng.bat` no longer closes silently: it probes the Docker **daemon**
  (not just the CLI on PATH), explains a stopped Docker Desktop, keeps the
  window open when double-clicked, and reports a stopped container instead of
  "[OK] SearXNG is running".
- A CPU-only install with a large context now says so (`[PERF-WARN]` with the
  real number and the practical 8k-16k range) instead of looking like a hang.
  This is the "one write_file took 25 minutes on a laptop" class of problem.

### Added (off by default, no UI yet)

- Speech-to-text groundwork, English only: `POST /stt` and `GET /stt/status`,
  `deploy/fetch_whisper.py` to fetch the whisper.cpp / Parakeet binaries and
  models, and the `stt_*` settings. Nothing runs until `stt_enabled` is turned
  on, and the optional audio packages are only pulled in by
  `requirements-voice.txt`. First step of the 1.4 voice work.

## [1.3.9] - 2026-10-15

Chunk-resume verification run + resume durability:

- chunk checkpoints now cover EVERY done path: the persist call existed
  only on the skip branch (the "after every done chunk" comment
  overstated it) - all seven normal completion paths (critic-skipped,
  auto-approve, auto-test skipped/passed/exhausted, normal completion)
  write the resume block after advancing
- _halt_with_resume does NOT halt anything (name misleading) - it only
  writes the resume block; the chunk loop continues on its own
- RESUME DURABILITY: resume-block
  writes for API-driven runs (no chat session file) silently no-opped -
  the context path resolved to None while the log claimed "Block
  saved"; a hard kill then lost the checkpoint. Every chat_id now gets
  a standalone context file under sessions/, and _write_resume_block
  VERIFIES the write and logs honestly when it did not persist
- end-to-end: planner reads index.html in one call, chunk
  1 committed then chunk 2 starts without pause, the plan is injected
  into the chunk-2 coder context, exactly ONE final test message, and
  after a hard engine kill + restart the resume intake reports
  "Resuming: 2/3 chunks already done" and continues at chunk 3
- ui: short tool results rendered the same text twice (summary carried
  the full text AND the force-opened pre repeated it - every green
  run_tests row); the pre is skipped when the summary IS the content
- the smoke-test nudge now INSTRUCTS the model to include at least one real
  assertion or explicit output check ("a file that cannot fail does not
  count as a test"). This is prompt text only: the auto-test gate checks the
  command string of the last run_bash (it looks like a test run), not the
  content of the written test file - a test that cannot fail still passes
  the gate

Budgets redesign: no model-class staffels

- core/budgets.py: Budgets.resolve(n_ctx, cpt, max_out, settings) derives
  every cap from measured sizes ONCE per run and freezes them (schema-
  visible values must not change mid-run — prefix cache). Settings keys
  "budget_<field>" override single values; None/absent = auto. tools/
  limits.py now holds ONLY fractions and named floors/ceilings — the
  only hard numbers left in the codebase
- the fixed staffels are gone: tool-result cap = 0.12 × n_ctx × cpt
  (clamp 2k-24k; ~7.7k at 16k, practically yesterday's 8k), read refusal
  by estimated SIZE against the read budget instead of a 1200-line
  count, anchor window and outline derived from the injection budget,
  compression trigger headroom-based (reserve = clamped max_out + p90
  growth; free < 1.5 × reserve triggers, reproducing ~0.70 at 16k/8k)
  — write-heavy runs trigger earlier without a special case
- tool schema is a CONTINUUM, not compact/full: every tool has a
  priority (tier-0 core always kept), three description levels, and the
  fitter upgrades by priority while the schema budget (0.25 × n_ctx ×
  cpt) holds; what does not fit minimally is dropped. At 16k MiniCPM
  keeps the full schema; an 8k model shortens automatically — no model
  names anywhere (grep test enforces it)
- chars/token is a per-model EMA now (update from every real response:
  sent chars vs usage.prompt_tokens), start value 3.92 measured via
  /tokenize — Budgets use it instead of the 3.0 constant
- resolved budgets are logged ([BUDGETS] line) and written as a
  phase="budgets" telemetry row so every run shows what was derived
- new tests: test_budgets (monotonicity in n_ctx, the 16k base case
  reproduces the tuned values, override rule, floors/ceilings at
  extremes, cpt EMA convergence, schema continuum, and a grep test that
  keeps model names/size staffels out of budget and tool-selection
  code); test_schema_truth now pins the schema text to the RESOLVED
  run budgets

Compression, injections, tool profiles and web search:

- compression without slot eviction: deterministic observation masking
  (stale tool outputs -> recall markers, the same machinery as the old
  >90% emergency valve) now runs BEFORE the LLM summary and can resolve
  the threshold crossing without it - no LLM call, no coder evict
  (settings: duo_mask_before_compress, default on)
- the light compression model (duo_compress_model) is only loaded when
  it fits NEXT TO the coder (can_fit excludes the coder's slot) - the
  documented live case (light model evicted the coder: ~20s reload +
  reuse=0%) can no longer happen; otherwise the coder compresses itself
- edit_file failure anchor: instead of a fixed 60-line file head (up to
  4.3k chars per failed attempt) the error now shows +-5 lines around
  the CLOSEST match to the failed old_text (best_match_location in
  patch_2_fuzzy_edit), capped at 1200 chars - the retry loop edits from
  the right region on the first retry
- bash-loop reinject menu is names-only (~300 instead of ~5.2k chars -
  the model already carries the full descriptions in its schema); the
  too-large-read signature outline dropped 200 -> 60 items
- tool descriptions are fitted to the schema budget instead of a
  profile switch (see the budgets section): every tool has a priority,
  core tools are always kept, non-core tools that do not fit even at the
  minimal description level are dropped
- web_fetch has its OWN call budget (webfetch_max_calls, default 20) -
  pure doc-fetching no longer drains the web_search budget
- trafilatura extraction runs in a worker thread - a heavy page no
  longer freezes all streaming on the event loop
- browser click returns only the CHANGED content vs the previous
  snapshot (capped 2000, explicit snapshot for the full page); evaluate
  is capped at 8000 like every other browser action

Tool-pipeline ordering and budgets:
cache hygiene and measurement first):

- measurement basis first: one phase="tools" telemetry row per round
  (tool-result chars before/after the 8k cap, user-role injection
  chars, re-read count, round ms) plus cache_miss flag and shipped
  tools_schema_chars on the coder row - baselines are measurable
  before/after each lever
- real chars/token measured via /tokenize on the running server: 3.92 for a
  code+prose mix, not the 3.0 constant (schema ~4.3k tokens, not 5.6k;
  the chars/4 estimator overestimates by ~30%)
- schema truth from constants: tools/limits.py is the single source,
  read_file's schema text is generated from it and now states the real
  limits (REFUSED above 1200 lines / capped 32000 chars) - the stale
  "capped at 200 lines" text sent small models into 200-line ritual
  reads the handler no longer needs; the write-result BIG_FILE_NOTE
  400-line lie and the handler's stale comments are gone; a new test
  (test_schema_truth) pins handler, constants and schema text together
- run_bash schema slimmed 1006 -> ~590 chars: the PowerShell traps
  (backticks, -e one-liners, stderr, curl -m) moved into the coder
  system prompt's OS hint (once per run instead of once per round in
  the schema; the routing + UTF-16/no-shell-writes core stays in the
  schema)
- compression trigger gap closed: the guard already prefers the
  server's real prompt_tokens (GUARD-REAL-BASIS), but that value is
  one round stale - the chars appended since that POST are now added
  with the measured real/estimator ratio (DELTA-ON-REAL), so a full
  big-write round can no longer slip past the trigger
- prefix-cache hygiene: the reactive-think activation used to rewrite
  EVERY system message mid-run ("<|think_on|>" prefix), which forced a
  full re-prefill on 8 GB Vulkan. Thinking is now re-enabled
  payload-side (chat_template_kwargs keys off think_runtime, overriding
  no-think) and the only in-context change is one appended note; new
  test (test_prefix_stability) pins the append-only behavior

/vram/estimate fix:

- /vram/estimate now resolves _MOE_TABLE with the same exact/-ud/
  prefix logic as vram_of_moe (new moe_cfg_for helper) - the UI
  estimate previously fell through to the dense heuristic and showed
  the dense size for a large MoE where the pre-flight gate used the
  MoE row

Host-RAM caps (the "compression frees RAM, then swap fills" report):

- b11456-era context features defaulted to host-RAM-heavy values: the
  prompt cache could grow to 8192 MiB (idle-slot snapshots are NOT
  cleared with per-slot KV, which is how HiveMind slots run) and each
  slot kept 32 context checkpoints in host RAM. On long installs this
  filled RAM and then swap; a compression rewrites the prefix, so the
  cached old state was dead weight anyway
- slots now start with --cache-ram 1024 and --ctx-checkpoints 4. The
  effective override path is the environment: HIVEMIND_CACHE_RAM_MIB /
  HIVEMIND_CTX_CHECKPOINTS (read in backend/llama_config.py). The settings
  keys llama_cache_ram_mib / llama_ctx_checkpoints are read by server.py,
  but they have no entry in DEFAULT_SETTINGS, no UI field and no
  documentation - they only take effect if written into settings.json by
  hand, and a settings.json entry then also overrides the env variables

task_complete badge honesty ("untested" despite green tests):

- the badge showed the model-supplied build_status default ("untested")
  even when the run itself had green tests on record. The run's own
  test outcome (model-invoked run_tests, auto-test, or a bash run that
  looks like a test invocation) is now tracked per run and upgrades ONLY
  the default: untested -> passing/failing; an explicit model status like
  "blocked" stays

MoE is now a question, not a name guess:

- the 30B+ heuristic silently decided which models get expert offload.
  Model profiles accept "moe": true/false (config > heuristic), the
  config UI asks per model (Auto / MoE / Dense, POST /config/moe-pin)
  and the hint shows whether the default is pinned, table-calibrated
  or name-autodetected

Tool use and context:

- the tool schema is fitted to the context window on EVERY tool path, not
  only in the duo coder: the direct tiers and the tool agent shipped the
  full set (~14.6k chars) against an 8k window before. At 8k they now send
  the tools that fit with the descriptions that fit; at 16k nothing changes
- git_status and git_commit only appear when git is configured for this
  install (git_tools_enabled: auto | true | false, auto = a git credential
  is set). Tools that need no service stay where they are
- a mistyped tool name used to be corrected with the first eight tool names
  alphabetically - a list that contained none of read_file, write_file,
  run_bash, run_tests or task_complete. The correction now names the most
  important tools first and says how many exist
- content masked or deduplicated out of the context is re-readable again:
  the read guard was not released, so a fresh read answered "already read,
  the content is in your context above" while it was gone
- the "image left the window" note is appended once per run instead of on
  every round
- the read ladder ("exploring but not implementing") now fires for a model
  that only reads - 8 files without a single write - and stays silent in
  read-only modes and in the middle of normal multi-file exploration
- chars-per-token is measured on the running server (/tokenize on the exact
  tool schema) instead of assuming the 3.92 default; every cap in the run
  derives from that measurement. Falls back to the per-model EMA
- the injection budget is enforced instead of only logged, so hint text
  cannot stack without a cap
- wedge-handoff repair: the fix agent inherits the coder's context size
  (it used to reload the warm slot) and its output budget is configurable
  (duo_wedge_handoff_max_tokens)
- **Unload coder after run** (Configs tab toggle, `duo_coder_after_run`): OFF leaves
  the coder warm for the next prompt (the Coder TTL decides when it is released),
  ON releases the slot at the end of the run - also on abort - so the next prompt
  can load any model or mode without evicting something first
- `install_package` reports its own failure (`INSTALL_FAILED`, not a `run_bash`
  label) and, when pip has no wheel for the venv's Python, says so with the
  three ways out - the same hint now also fires when pip is run through
  `run_bash`, which is the only path left once the tool list is trimmed

## [1.3.8] - 2026-10-11

Chunking and long-term-memory reliability:

- chunk progress is persisted (resume block) after every completed
  chunk - a hard kill previously lost all in-memory chunk progress
  and a resumed run repeated chunks from zero
- the auto-test anti-spoof check now recognizes bare python test-file
  runs (python3 test_smoke.py counted as "no test run", which stacked
  auto-test + nudge + unknown-runner on top of a passing test)
- read_file limits are char-based instead of the 200/400-line double
  gate - large files no longer force the model to assemble content
  from many small range reads
- memory discipline prompt: the coder must call the remember tool for
  durable facts; plain-text storage claims no longer count as saved
- telegram: planner thinking tail is relayed (💭 Planning: …) when the
  plan lands

## [1.3.7] - 2026-10-11

Telegram mirror visibility + coder vision honesty:

- browser screenshots for coders running without mmproj now state that
  the model cannot view the image and point at snapshot/evaluate text
  output (source of truth: slot.vision_active from /props)
- telegram mirror relays tool calls made before the mirror attached
  (last 6 ride the adoption note, newest last)
- pre-explore partition_done events are relayed (one line per
  partition - early read/search work is no longer invisible)
- per-tick tool-line cap raised from 12 to 20

## [1.3.6] - 2026-10-10

Follow-up fixes:

- write_file calls cut at the output limit are no longer salvaged and
  executed - a half-written file that looks complete caused rewrite
  loops; cut writes are dropped with a clear notice so the model
  re-sends in smaller pieces
- read_file's too-large message now states the file on disk is
  complete, and write results on big files carry a note that full
  reads above 400 lines need line ranges - stops rewrite loops caused
  by partial views of fresh writes
- /stream model overrides now patch the agent card dict as well as the
  flat key; overrides used to silently lose to the card
- ui: finished run journals no longer replay frames over the chat
  transcript, so the end block renders once
- log hygiene: gateway poll lines no longer flood the supervisor log
  (~1.8 MB per two days), the engine httpx log, or the uvicorn access
  log on the console
- VRAM pre-flight gate toggle (settings, on by default): turning it off
  attempts loads the estimate does not trust - real OOM failures drive
  the ctx cascade instead of the estimate
- coder load ctx cascade raised from 3 to 5 attempts (120832 now
  reaches the 8192 floor), and models registered for the new
  K2-Horizon-7B/3.7B and Mellum2.1-12B-A2.5B-Thinking GGUFs

## [1.3.5] - 2026-10-10

Reliability and observability fixes for local runs:

- tool loop requests usage via stream_options.include_usage; llama.cpp
  b11456 ships usage/timings only with this flag, so cache-reuse and
  per-call metrics now arrive on every coder round
- speculative decoding for MTP models: fixed the flag name to
  --spec-draft-n-max and validate it against the binary's --help
  (unsupported binaries start undrafted instead of failing the load)
- VRAM pre-flight: qwen3.5 hybrid KV correction (only 8 of 33 layers
  carry KV, 9.08 KB/token measured) - the old estimate overshot ~2x
  and could block loads that fit
- slot logs: timestamped filenames per server start (no more overwrite)
  and automatic cleanup keeping the newest 10 per port
- telemetry: one JSONL row per coder call under logs/telemetry/
  (prompt/decode timings, cache reuse, time-to-first-byte, compression
  id, prefix divergence index)
- round labels no longer print 'chunk 1/1: None' when a subtask is
  missing
- lint guardrail now fails on unparseable files and scan-count
  mismatches
- Linux install path: windows-only packages are
  platform-gated in the dependency lists, all windows imports are
  guarded, the pre-flight falls back to estimates where live GPU
  counters are unavailable, and the uv-based installer needs nothing
  but curl

## [1.3.4] - 2026-10-08

Follow-up fixes:

- planner parse diagnosis redacts token-like strings in logged heads
- model list collapses same-file aliases (minicpm was listed three
  times for two files)
- git token field: empty field plus saved placeholder instead of the
  cryptic mask; empty and mask-echo saves can never wipe the stored
  token; browser autofill suppressed on the field
- steering divider note placed inside the run block like the steer card
- steer frame: mid-run user messages packaged as the highest
  priority instruction at both injection sites
- tool-round steer drain drops image parts under images_off/preprocess
  like the chunk-boundary drain

- full compression as the shipped default (partial off everywhere)
- re-anchor: current file excerpt on old_text errors + project
  inventory after compression
- loop-detected runs commit and push their written files like
  completed runs
- speculative decoding (draft-mtp) flags for MTP models behind a
  registry guard

## [1.3.3] - 2026-10-07

Telegram gateway hardening:

- takeover relay hardening: fazit on every end path, late-result relay
  for never-adopted runs, silent catch-up on adoption (answer + tool
  dedupe), no more bare "finished" lines
- /gate: G1 force rides body overrides only (mid-run /gate off reaches
  running UI runs); /gate off lifts the toml force floor instead of
  silently degrading phone runs to deny; honest /gate, /help, /status
  texts
- visibility: duo_start model label, ctx meter milestones + compression
  note, file-change lines, coder output deltas, own-path parity, 429
  retry, journal cap resync (logical n + window base), adoption
  state-sync, reattach wording
- ask cards: Yes / No / Wait-later buttons on UI and Telegram (free
  text stays for own commentary); ask cards state they are not the
  approval gate
- coder "takes no images" toggle (duo_coder_images_off); mmproj
  toggles visible in the duo image block
- banner byline back (by: Luzo), /stream 400 on empty body
- git: credentials gate needs Username AND Email - empty git_email
  silently blocked every auto-commit/push

## [1.3.1] - 2026-10-06

Hardening release: 34 fixes across the whole harness, plus the
takeover/steering/vision work that landed during 1.3.0's lifecycle.

### Highlights
- Approval integrity: the approval card now shows the REAL command
  (run_bash's cmd key) instead of a 60-char fallback; expired and
  superseded cards answer honestly on every phone path.
- Slot manager: the steer-image vision upgrade is lock-protected with a
  loading guard and a zombie-slot kill on any start failure; a stale
  ready-event can no longer hand out a dead port; the planner slot is
  truly evicted when the coder needs more context; vision loads of
  unlisted models no longer crash; prefetched/unpinned models age out.
- Containment: browser screenshots are workspace-gated, install_package
  rejects shell-redirect characters, task-path workspaces refuse drive
  roots and files, protected-path matching survives Win32 trailing-dot
  and case tricks, write_file_append checks containment before probing.
- Visibility: takeover runs now deliver the run's RESULT to the phone
  (not just "completed"); ask_user pauses actually pause in direct mode
  (run_id was never propagated); agent-mode OpenAI streaming works
  (frames carried literal backslash-n).
- Hygiene: steer queues / step-skip / pause maps swept at registration
  time, models cache mutates in place, git_token mask can no longer be
  persisted by a stale tab, /vram and first-chat scans off the event
  loop, agent models not on disk wipe to unconfigured at startup.

## [1.2.4] - 2026-10-03

One-click self-updates, a real image pipeline for the agentic duo, and
reliability work on writes, approvals and model loading.

### Highlights
- `update.bat` updates an installation in place from the latest GitHub
  release: automatic backup, release notes with warning surfacing,
  a dependency refresh for the existing .venv, and rollback
  instructions. Downgrades are refused and the download is verified
  against the release tag.
- Images work end to end: an image plan decides per role whether the
  planner/coder run with a vision projector or receive the raw image,
  projectors resolve per model size, and uploads can optionally be kept
  in the workspace. Previews and chat thumbnails open in a zoom
  lightbox.
- Runs survive a page reload or a dropped connection: the UI reattaches
  and replays what it missed, and mid-run steering is wired in.
- Writes: looping output is caught early, truncations are diagnosed and
  salvaged instead of producing broken files.
- Approvals: an unanswered card auto-approves once after a configurable
  timeout instead of blocking the run forever.
- VRAM: a slot that was just killed no longer tricks the pre-flight
  gate into blocking the next load.
- Git: auto-commits and auto-push only run when credentials are
  configured in the Git panel, and the model installer ships a
  projector for every vision-capable model it offers.

### Also
- Code panel tabs with a remembered view mode; reloading a chat
  restores the panel state and tool-call chips.
- Per-instance llama ports, so two HiveMinds can run on one machine.
- New in the installer catalog: Sharp-MiniCPM5-2B. Duo compression
  defaults to Auto (Coder).
- Chat continuity: continuing a loaded chat feeds the model the saved
  conversation (last 40 turns, up to 8k characters each) instead of a
  small sidecar window; complex runs persist their history too; the
  per-chat workspace is stored with the chat and survives reloads; and
  conversation summaries reach the prompt instead of being filtered out.
- Developers: a pre-commit hook ships under `scripts/hooks` (see
  README for the one-time activation).

## [1.3.0] - 2026-10-05

The installation baseline. Everything below is included:
image upload paths (collision-free, real formats), chat continuity
(transcript seeding, token-budget window, summary fix), the hardened
self-updater (including
preview-aware version ordering), rev compare-and-set with server-wins
409, fail-closed approval timeout, the edit shrink guard, planner/
thinking/checklist persistence (small variant, out of the model seed),
one-file-per-chat fork guard with rev-based adoption, a 200 MB save
brake, concurrent-writer coverage.

Also added:
- feature search palette (/ or Ctrl+K in the web UI): indexes every
  panel's sections, toggles, agent cards, settings fields (alias ctx ->
  context) and the seven tabs themselves (soul, tokens -> token budgets,
  chats...); results are mode-independent, a click jumps to the setting
  and reveals mode-hidden wrappers - the startup banner shows a TIP
  line for it
- chat list shows each chat's disk size (json + blobs) in the meta line
- steering with screenshots: /steer accepts images (max 4), injected as
  content parts at the next round boundary - the workaround for images
  falling out of the compressed window
- image path hardening: the direct-chat send gate uses the model
  registry (legacy name matching silently discarded images for every
  shipped vision model), GIF/WebP are re-encoded to JPEG in the browser,
  the flow card refreshes on mode changes
- qwen3.5 MTP models are vision-capable (projector pinned per model)

Not in this release:
- message edit / regenerate controls in the chat UI do not exist yet
  (history edits are only possible via the chats API; the seed path
  handles them, but there is no button for them)
- steering notes, status lines and approval/ask cards are not persisted
  (approval cards recover server-side only while the run lives)
- chat cleanup UI (the sizes are now displayed, but there is no button
  to shrink a chat yet)
- no live warning at the ctx slider when the set ctx cannot fit the
  VRAM budget (the guard only fires when a run starts; the observed
  failure class - 35B @ ctx 71680 with a pinned planner, 9B @ 40960 -
  is only caught there); /vram/estimate ignores pinned slots too, and
  the preflight waits ~18 s on VRAM that will never free instead of
  failing immediately with the concrete numbers
- an orphaned run (browser/tab died) keeps its VRAM until it finishes
  or /abort arrives; server-side continuation works, but UI
  completeness after reconnect (planner parts, thinking foldout) is
  incomplete
- the per-round image trace is observe-only: when an image falls out
  of the compressed window (round 1 carries it, later
  rounds do not), nothing re-attaches it - the coder now gets an
  explicit "[VISION UPDATE]: image no longer in context, do not invent
  details" replacement note plus one visible status line instead
- session compression never runs in agentic chat
  - the summary path is only exercised with agentic_mode off
- the planner's visual details survive the compression summary via
  the anchor (full plan re-injected every compression);
  what the summary does to surrounding context is untested

Partially addressed (known):
- blob versions are add-only until a chat is deleted (no per-chat GC)
- message html/content stay inline in the chat json (the bulk of large
  chats); images double-store (chat + .hive_uploads) when persistence
  is on
- restored tool chips stay silent when their path spelling differs from
  the panel key
- the judge-duo uncompressed re-read gate never triggers (unreachable
  threshold) - judge-routed duo runs keep the compressed window
- the history budget estimator under-counts short messages by ~1.5x
  (measured with the real /tokenize endpoint: 340 chars filler = 131
  real tokens vs 85 estimated); calibration open
- killing llama-server mid-run aborts cleanly (hard_stop /
  runtime_load_error, no loop_detected); what a SUCCESSFUL reload does
  to partial results is untested
- chat continuity: the chat json is re-seeded on every run (edits and
  regenerations included); sidecars written before that fix may contain
  foreign history and still serve as fallback for chats without json
- a future Telegram gateway sharing one server with an open UI would
  multiplex the (global) in-process session memory - needs a per-chat
  session store before that lands

Vision:
- the server's real vision capability is read back from /props after
  every load and stored on the slot; when an image plan says "raw" but
  the loaded model runs without a projector, the run downgrades that
  role to the image description (or skips the image) with a visible
  warning instead of prompting a blind model to describe what it
  cannot see
- the coder's [VISION] prompt note is only added when the plan really
  routes the image to it, and is retracted when the post-load check
  says the projector dropped; the planner note distinguishes whether
  the coder will see the image too
- every model call that carries images logs images_in_request=N (and
  the planner POST logs it too), so "did the model see the image" is
  checkable in the log
- GIF/WebP uploads are re-encoded to JPEG in the browser (first frame)
  before upload - the formats the server-side decoder chokes on no
  longer reach the pipeline; a failed conversion is dropped with a
  visible notice
- release zips embed BUILD_INFO.txt (git describe + commit date) and
  the start banner prints the exact build a zip-installed copy runs
- repo syncs write the same BUILD_INFO.txt into the install, so a
  synced live/test copy can also say which commit it runs
- direct chat mode strips images (with a loud log line) when the
  loaded server reports vision:false instead of sending a request the
  server would reject
- image panel: the duo block carries its own multimodal info line (the
  generic one used to vanish permanently in duo mode); the chat hint
  names the planner first and follows planner/coder model changes live
  without re-attaching the image
- qwen3.5 MTP specs are vision-capable now (projector pinned per
  model); if a projector fails to load, the /props gate downgrades the
  run with a warning instead of pretending

### Telegram gateway (opt-in, new)

Control HiveMind from your phone: plain message in, the PC runs the
agent, status and result come back as Telegram messages. Off by
default — nothing starts, nothing is installed until you run it
yourself. Setup guide with a security walkthrough:
`docs/gateway_setup.md`.

- Pairing is anchored to the PC: a one-time code is printed on the
  gateway console (5 min, single use), `/pair` binds exactly one
  Telegram account, then pairing closes. Wrong tries count on the
  console, five lock it until restart. Nobody pairs from a distance.
- Text runs end to end: the message starts a run in a dedicated `[TG]`
  chat, the conversation is written back into the HiveMind transcript
  (both turns, so the UI shows it and the next run seeds from it),
  status edits update one message instead of streaming, long results
  arrive as a .txt document.
- Commands from the phone: /new, /stop (abort a running job), /status,
  /verbose, /mode (phone-side run mode via the /stream body — the
  browser UI keeps its own mode), /models + /setModel (numbered model
  pick, then one-line preset/ctx answers; ctx overrides ride the run
  body, preset load is global), /cancel, /help. One run at a time — if the browser already runs
  something, the phone gets a busy note instead of a queue.
- Failure is readable: model load blocked by VRAM, engine offline or a
  run error all produce a plain-language message instead of silence.
- Restart behavior: the gateway survives its own crashes without
  double-running anything (Telegram queue position saved before a run
  starts), recognizes an orphaned run at startup and asks the phone
  whether to abort it.
- Security posture: allowlist-only access, no webhook and no open port
  (outbound long-polling only), the bot token is read from the
  environment or the Windows Credential Manager and scrubbed from every
  log line, model/tool output is filtered for secrets before sending,
  a kill-switch file on the PC overrides everything the phone sends,
  and phone paths/usernames are collapsed before they reach Telegram.
- Approval policy for phone runs (/gate in the chat, select in the UI):
  deny = gated calls (shell/write/git) are auto-denied (default);
  ask = they pause the run and arrive as tappable cards on the phone
  (1 once / 2 always-this-chat / 3 deny); off = no gate force.
- Restrict phone runs (default ON): phone runs may only use web and
  read-only tools plus text — the single biggest safety switch.
- Mirror/takeover: a run started in the browser UI appears on the phone
  with tappable approval cards; phone texts steer the run.
- Supervisor: Start/Stop/status for the gateway process live in the UI
  card; one-time token setup via `start_gateway.bat setup` (Credential
  Manager), `start_gateway.bat stop` for detached instances.
- Model selection now also applies to simple/direct runs.

Not included in 1.3: photos and voice messages from the
phone, group chats, queues, token streaming, skills, cron. The bot's
phone-side texts are English.

## [1.2.3] - 2026-09-26

Hotfix: fresh installs crashed on startup before the server ever bound
its port.

### Startup
- The v1.2.2 duo_coder settings preset ships `temperature: null` (the
  coder temperature stays pipeline-controlled by design). On the first
  start, `apply_settings_to_pipeline` hit that null with `float()` during
  the server import: an uncaught `TypeError: float() argument must be a
  string or a real number, not 'NoneType'` killed the process right after
  the start banner printed its localhost link, and the console closed
  before any error could be read. The server never bound its port.
- Agent temperatures of `null` are now skipped instead of cast, keeping
  the pipeline-controlled semantics. Every other agent field is applied
  unchanged and no settings edit is needed: existing settings.json files
  with the shipped null start cleanly.

## [1.2.2] - 2026-09-20

Agentic coder pipeline repair: events, context, approvals, code panel.

### Coder core
- Coder events (tokens, tool chips, results) reach the browser reliably
  again: the SSE queue insert of the event bridge was dead code, runs
  worked server-side while the UI sat on an empty bubble.
- The coder's exec context follows the agentic context setting again
  instead of silently running truncated 8k prompts; empty instant-answer
  rounds from that are gone.
- Hermes Final sampling matches the model card again (seed 42, top_p
  disabled in the agent profile).
- Zero-activity guard: a text-only summary with zero reads and zero
  writes is no longer accepted as run completion. The model could echo
  the plan briefing for three rounds and finish as "completed" without
  touching a file. One targeted start-working nudge is sent first; if it
  keeps talking, the run aborts as a loop instead of faking completion.

### Approvals
- Approval and ask_user scope keyed on the persisted chat id while the
  UI polls with the registered run id. In saved chats the poll missed
  the pending entry, wiped the staged card, and the run waited forever
  behind a stale "Processing context" counter. Scope is run id first
  now; the card handler also clears the stale heartbeat line.

### UI
- Run journal: every SSE frame is journaled per run and replayable. A
  page reload or a silently dropped stream no longer detaches the UI
  from a running run. The frontend reattaches on load and tails the
  journal when the live stream ends without a done event.
- Prefill meter: the coder heartbeat shows real llama-server prefill
  progress (percent, tokens, tok/s), interpolated between the log's
  batch lines and hidden below 3k tokens. Long post-compression
  re-prefills stop looking like a hang.
- Code panel: `file_change` ships again for `replaced` edit results
  (the v1.2.1 result phrasing matched none of the tracker patterns, so
  the File view stayed empty for whole runs), the File view shows the
  streamed text while an edit generates, and every finished chip carries
  its diff id so a click pins that exact call instead of the first one.
- Code panel follows streams strictly on click: a newly streaming write
  updates its tab silently and never switches the view on its own —
  clicking the generating tool call (or its tab) follows the live text,
  opening the panel mid-stream jumps to it.

### Tools and models
- run_bash description warns off shell-written file contents on
  Windows: no heredocs, `>` redirects write UTF-16, backticks are
  PowerShell escapes. File content belongs to write_file/edit_file.
- min_p fix: a declared min_p 0.0 now ships in coder and critic
  payloads. The old guards dropped it, re-enabling the server's 0.05
  default that model cards explicitly warn against.
- The explore meter no longer logs a LOOP-DETECT warning on every
  healthy read round (it reported a streak of 0 at warning level).

## [1.2.1] - 2026-09-19

Pause lifecycle and tool metrics fixes from the first full Linux/Docker E2E pass.

- A resolved pause now leaves the pause registry (`wait_for_resume` cleans
  up after a successful resume, not only on timeout). Until now an
  answered ask_user left a dead entry in `_pause_events`/`_decision_ids`,
  so `/approval/decide` kept routing staged-card decisions into the dead
  pause: the pre-decision was silently lost and the gate paused a second
  time after generation finished.
- Decision endpoints (`/api/run/{id}/resume`, `/approval/decide/{id}`)
  route on a *waiting* pause only (`is_pause_waiting`) instead of bare
  registry membership, so stale entries can no longer swallow fresh
  decisions.
- The destructive gate publishes its pause like the approval gate does
  (`/approval/pending`, kind "ask"). Previously the gate paused without a
  card: the UI poll reported nothing, nobody could answer, and the run sat
  silent for the full pause timeout before declining. Button answers
  ("1", "approve", "once") now count as confirmation.
- Tool chips no longer show a line count next to the path. What a call
  changed lives in the result metrics below (added, removed, changed
  blocks), now including the call's estimated token size.
- Auto-split continuation calls no longer report the marker token's line
  count as if it were content.

## [1.2.0] - 2026-09-19

Action approval gate, websearch reliability, live code panel, Linux fixes.

### Action Approval
- Write file tool calls are reworked for efficiency on local models: a
  call generates exactly once. Approving during generation runs the write
  with zero extra decoding; denying aborts the stream mid-generation. The
  earlier hold design regenerated the entire call after the decision,
  doubling decode time on every approved write_file (a 3k-token write is
  over a minute of extra decoding at 40 tok/s) and a denied hold wasted
  the full generation. This makes large writes viable on small models,
  alongside the existing auto-split and truncation salvage paths.
- Opt in gate (`duo_action_approval_enabled`, toggle in the agentic settings,
  effective mid run): the coder pauses before run_bash, run_python,
  install_package, start_background, file writes and git_commit.
- Buttons: Approve once, Approve and remember (writes per file, commands per
  exact arguments), Deny, Input only, plus an optional note to the agent.
  Chat scoped memory, nothing survives a restart.
- The card appears the moment the tool name streams in and stays pinned at
  the chat bottom while the call generates. Approving during generation
  runs the call without a pause and without regenerating; deny aborts the
  generation immediately. A decision racing the pause setup is consumed
  instead of deadlocking the run.
- Card state survives page reloads (pending approval poll) and clears on
  decision, abort and run end. No silent bypass in until_finished runs;
  pauses and decisions are logged ([APPROVAL] lines).
- Decisions carry the pause's id (decision nonce): a stale tab or a late
  answer for an already resolved pause is dropped instead of silently
  overwriting the next question.
- `ask_user` goes through the same card: question, answer input, buttons for
  sending the answer or proceeding autonomously. In until_finished runs it
  now really pauses instead of silently throttling; the governor (max
  questions per 10 min, timeout auto-answer) stays as the runaway guard.
  A card toggle with a 30s timer auto answers questions while it is on;
  the toggle is a setting (`ask_user_auto_proceed`) and part of presets.

### Websearch
- SearXNG default engines `bing,duckduckgo` (google CAPTCHA suspended,
  wikipedia dead under most tags, github flooded); safesearch on; per
  hostname result cap.
- Budget exhaustion stops the run after 2 consecutive hits instead of
  burning rounds. No result answers carry a reformulation hint.

### UI
- Generated code streams into the right code panel (tab per file, plain
  render, throttled, drag resizable) instead of inline under the tool call.
- Sticky follow for chat and panel: pinned while you sit at the bottom,
  scrolling up pauses, returning resumes. Panel stream survives reloads.
- DIFFSTAT blocks start collapsed and show `@@ line N @@`.
- Tool gen streaming card keyed by tool call index, parallel writes no
  longer mix arguments.

### Fixes
- Error cap `duo_max_tool_errors` (12) decays on successful calls.
- run_python child IO forced to UTF 8, so check and cross marks no longer
  crash on cp1252.
- Browser: repeated navigate attempts to a blocked target escalate after
  the second try.
- start_hivemind.bat restart: stale PID no longer aborts a successful kill.
- run_state refs survive round re creation.
- edit diffs on repeat writes compare against the pre edit content
  (workspace snapshots re capture when the file changed between rounds).
- Tool chips report real line counts; a trailing newline no longer adds a
  phantom line. Pending approval and ask cards pin back to back at the
  chat end when both are pending.

### Linux
- Live VRAM via nvidia-smi (was Windows PDH only). The reclaim wait no
  longer spins its full timeout when no live source exists.
- `HIVEMIND_GPU_BACKEND` beats a `gpu_backend` key in settings.json.
- mlock warns once on Linux; Docker needs `--ulimit memlock=-1` because the
  default 64 MiB limit breaks the model load.
- Port cleanup no longer falls back to a name based pkill that would kill
  every llama-server on the host; the /proc scan stays port scoped.
- run_tests kills the whole test tree on POSIX (`start_new_session` plus
  `killpg`) instead of orphaning pytest and npm children.
- start_background commands run under /bin/bash on POSIX; plain `chmod +x`
  no longer trips the destructive gate there, recursive chmod still does.
- DLL and device probes are Windows only; Linux skips them, which removes
  the false `cudaGetDeviceCount=0` abort in CUDA containers.
- Desktop notifications are a silent no op off Windows.
- run.py error output no longer dies with EOFError without a TTY.

## [1.1.5] - 2026-09-17

UI polish and streaming fix.

### UI

- Reasoning blocks now render ```-fenced code as styled code blocks (was
  plain text) — formatting applies when the block closes.
- Fixed: whitespace-only stream chunks were dropped, gluing words together
  around numbers ("September2026", "um20 Uhr"). Chat history was always
  correct server-side; this was display only.
- vram_guard stop reason now shows as an error with retry buttons instead
  of a green "completed".

## [1.1.4] - 2026-09-13

Tools: 14 fixes across the tool loop, file ops and external tools.

### Verify chain (was effectively dead)

- `verify_last_ok_serial` was bumped by every tool type — the duo verify
  gate, critic veto and final hard-stop could never fire. Only a passing
  run_bash bumps now.
- Verification spoofing closed: echoing `[TEST-RESULT] ✅`/`pytest` into
  run_bash output no longer satisfies the auto-test gate (only real run_tests
  results or test-command evidence count); the exit-code scan takes the LAST
  `[exit code: N]` match; a failing run_tests (❌) counts as a failure.

### Correctness

- Four hint-escalation branches replaced the tool result without appending
  the tool message → dangling tool_call in history (API 400 risk).
- CRLF files are no longer silently rewritten as LF by edit_file /
  patch_file / replace_lines / edit_ast (universal-newline reads fixed).
- write_file_append: a >250k-char remainder was silently truncated with a
  success message; empty content destroyed a pending auto-split remainder.
  Both are honest errors now.
- run_python: non-empty output no longer swallows a non-zero exit (same
  `[exit code: N]` marker as run_bash).
- task_complete "blocked" detection actually matches the handler output.

### Safety

- Browser tool: loopback/private IPs and "localhost" are no longer navigable
  (llama-server, SearXNG, the UI were reachable) — only the tool's own file
  server origin.
- critic_verify now runs with the workspace lock (was unconstrained).
- install_package pip requires a workspace venv (can no longer install into
  HiveMind's own venv).
- test_runner timeout kills the whole process tree (taskkill /T), not just
  the shell; post-eviction read-guard SKIP trap removed; patch_file-branded
  hint no longer fires on unrelated tool failures.

## [1.1.3] - 2026-09-13

Linux native-lib check fix.

### Fixes

- The installer hung forever in "DLL check pending (ggml-vulkan.so)" on
  Linux: the check globbed for a FLAT ggml-vulkan.so next to the binary,
  but the ubuntu tarballs ship lib/libggml-vulkan.so (lib prefix + lib/
  subdir). Both the installer check and the backend runtime probe now
  accept both layouts (rglob); Windows .dll behavior unchanged. Backend
  error message names the correct file per platform.

## [1.1.2] - 2026-09-13

Tree-scout workspace fix.

### Fixes

- The repo map could be built from the WRONG folder: a Windows path inside
  the task text (e.g. copied from another machine) won over the resolved
  UI workspace, and non-existent paths were accepted without an existence
  check. The resolved workspace now always wins when valid; text-extracted
  paths are only a fallback for workspace-less chats and must exist.
  Ignored text paths are logged.

## [1.1.1] - 2026-09-11

Agentic-run fixes, run-state persistence and installer model-setup rework.

### Fixes — agentic runs

- Coder load with a context mismatch (planner slot at a smaller ctx than the
  agentic coder target, e.g. 10240 vs 32768) now reloads the model instead of
  instantly stopping with `loop_detected` after 0 tool rounds.
- Runs without planner and without chunking no longer hit an
  `UnboundLocalError` (`_planner_model`) in the post-explore worker evict.
- The smoke-test nudge (`[AUTO-TEST] No test suite`) fired every tool round
  instead of once per run; TC-DE-NAG and the READ-LADDER counters suffered
  the same per-round reset — all run-state is run-persistent now.

### Model setup

- Curated 7-model download catalog, every entry pinned to an exact Hugging
  Face repo (no fuzzy search — it could pull wrong lookalike repos):
  gemma-4 E4B/E2B it-QAT (UD-Q4_K_XL, mmproj, MTP drafter),
  qwen3.6:35b-a3b-ud, Hermes3.6 Genesis V13 MTP-APEX-Compact,
  qwen3.5:4b-mtp, qwen3.5:2b-mtp, lfm2.5:2.6b (+DSpark drafter).
- A custom models folder (e.g. another drive) is asked for ONCE and kept:
  one pass downloads missing models AND registers the whole folder (the
  installer previously asked twice and could not be used with an own
  folder at all).
- setup_models.bat renders its menu from the catalog (single source of
  truth).
- The desktop-shortcut step now runs BEFORE the long download steps, so a
  first install gets its icon even if the user aborts during the model
  downloads.

### Docs

- architecture.md mermaid fix + freshness pass; README download-catalog
  section rewritten.

### Launcher, settings, thinking toggle

- Windows launcher: the console-kill job object is created with
  `CreateJobObject()` (the previous `CreateJob()` call does not exist in
  pywin32 and crashed the launcher on startup).
- `POST /settings` no longer returns 500 for request bodies without an
  `agents` block (`UnboundLocalError` on the model-sync role list).

### Thinking toggle (planner vs. tool rounds)

- The `--reasoning on/off` server flag is now scoped per model: the duo
  tool-thinking override previously landed on whichever model loaded first
  (typically the planner) and left the coder server at template default —
  so tool rounds thought even with the toggle off, and the planner's
  thinking was suppressed despite being enabled. Now the planner thinks
  and tool rounds don't, exactly as configured.

### Model choice & recommendations (user over policy)

- Explicit model choices from the UI are recorded persistently
  (`agents_user_model_choice`) and always win: the safe-profile policy
  matrix no longer reverts a card to its own model — including when the
  user re-picks the shipped default (the old CARDS-WIN heuristic could not
  express that and silently swapped e.g. duo_coder back to lfm2.5:2.6b).
- Explicit card temperatures are recorded too (`agents_user_sampling_choice`)
  and beat both the policy matrix and the model recommendation.
- On a pure model change the card adopts the model's recommended
  temperature from `model_configs/models/*.json` — the model itself, ctx
  and thinking are never touched by recommendations.
- The safe-profile matrix no longer pushes fixed ctx defaults
  (`duo_coder_ctx_agentic/normal`) or `thinking`/`thinking_budget` onto
  agent cards; ctx is a per-model/per-user decision only.
- New regression suite `tests/test_safe_profile_choice.py` (12 checks)
  registered in `tests/run_regressions.py`.

### Models & defaults

- `qwen3.5:4b-mtp` is the default coder/planner/subagent model (MTP
  speculative decoding) and was added to the model downloader.

### Tool loop & stability

- `patch_file` removed from the model-facing tool list (`edit_file`
  fuzzy-matches SEARCH blocks internally).
- Final-summary accept, escalate-now for <10% partial compressions, adaptive
  no-think retries, per-chunk tool budgets, planner plan re-injection.
- Coder VRAM fallback slot runs at >=20k context; an incompressible round-0
  payload runs with a minimal budget instead of tripping the 3-strike stop.
- Grace round actually runs now; a failing chunk ends itself instead of
  halting the run.
- Browser tool serves workspace `file://` URLs over a loopback HTTP server
  (ES modules/fetch work; everything else stays rejected).

### Launcher & installer

- `start_hivemind.bat` can kill + restart an already-running instance.
- Windows: the whole process tree (python + llama-servers) is bound to a
  kill-on-close job object — closing the console ends the stack.
- Installer: `uv sync` falls back to plain venv + `requirements.txt`,
  parenthesized install paths no longer break the dependency step.

### Language & cleanup

- English-only across MCP tool descriptions, JSON-RPC errors, user-visible
  strings and LLM-facing scaffolding; memory extraction understands English
  phrasing (data keys unchanged).
- Dead settings removed; `hivemind.service` ExecStart points at `.venv`.


## [1.1.0] - 2026-09-09

Context flow and run stability release: compression, planner→coder handoff
and the agentic tool loop got a round of fixes, plus new model support and
installer hardening.

### Context flow & stability

- Compression works now where it silently did nothing before: the cut index
  no longer counts the pinned system prompt, no-ops are logged loudly and
  escalate instead of tripping the fail guard invisibly.
- `duo_partial_compression` is on by default: summary + raw tail keeps the
  llama.cpp prefix cache alive and the raw tail readable for the coder.
- Grace tool rounds, per-chunk budget resets and chunk containment in the
  agentic loop: a chunk that runs out of budget no longer eats the loop's
  detection logic or leaks rounds into the next chunk.
- Deadline grace: a successful write/edit extends the run deadline (+300s),
  so long productive rounds on slow backends are no longer killed mid-task
  while loops still abort on schedule.
- Planner deadline abort is clean: cancelling the planner task at the run
  deadline no longer produces an "InvalidStateError: Result is not set"
  traceback, and falls back to best-effort coding as intended.
- Read ladder path-reset: only repeated reads of the SAME file escalate the
  "exploring but not implementing" hint — reading different files resets the
  counter instead of falsely flagging normal multi-file exploration.
- Real token numbers in the UI context meter (estimated vs. real, per-round
  cache-reuse display).
- Stale-tab protection: settings posts carry a revision; outdated tabs get
  rejected on protected compression keys instead of silently overwriting.
- Default duo coder budget lowered to 8000 max tokens (was 12000): a single
  huge completion round could eat half the post-compression headroom on
  32-60k contexts; big files are written in multiple appends instead.

### Tool calling

- ARG-COMPACT stub now nudges read-before-write; a new STUB-ECHO-GUARD
  rejects write/edit calls that try to write the internal stub back into a
  file (observed with small models).
- Memory/forget keyword routing requires short command-like messages, so a
  long task spec containing "store"/"note"/"delete" is no longer swallowed
  by the memory early-return.

### Models

- Spark-X2.5 (4B/1.7B) profiles and per-model configs, tested against
  llama.cpp b10872+ (thinking + tool calling, ~60 tok/s on Vulkan).
- Ling-3.0-tiny sampling profile per model card.

### UI

- Three compression toggles surfaced (cache-friendly / partial / local-only);
  the absolute "Compression Limit" field was removed — the auto floor (70% of
  ctx) is the baseline, `duo_compress_threshold` stays a settings.json
  override.
- Preset loading is reliable (UTF-8 BOM tolerant) and reports success/failure
  instead of failing silently.

### Installer

- uv-based install on Windows AND Linux (`uv python install 3.14` +
  `uv sync --all-extras`; requirements.txt stays as legacy fallback), with a
  fresh machine needing no preinstalled Python at all.
- Paste-safe interactive answers (pasted multi-line replies no longer crash
  the dependency step with a syntax error).
- `clean_release.bat` strips `.venv` and verifies installer inputs before
  packaging (a zip without `pyproject.toml` used to crash on first run).
- English-only keyword matchers and system-facing strings throughout;
  `AGENTS.md` documents repo conventions.

## [1.0.13] - 2026-09-08

### Added

- `duo_compress_local_only` (default off): skips the compression LLM summary call
  entirely and builds the local fallback summary instead. For setups where that call
  always runs into the read timeout (MoE with CPU experts, slow prefill). Also skips
  the light compressor load and the mini-shrink retry. Combines with
  `duo_partial_compression`.
- Linux/POSIX support for the llama.cpp backend: `gpu_backend` accepts `cpu` (env
  `HIVEMIND_GPU_BACKEND`), platform-aware binary discovery, RAM via /proc/meminfo,
  port-kill chain fuser -> /proc inode scan -> pkill, `.so` probe on POSIX.
- CPU backend load path: `--n-gpu-layers 0`, no `--device`, VRAM pre-flight
  short-circuited, CPU-count thread defaults on POSIX (Windows keeps 16/8).
- `deploy/fetch_llamacpp.py` downloads linux assets (ubuntu vulkan/cpu/rocm, zip and
  tar.gz, chmod +x); rocm regex accepts versioned names (`rocm-10.0-x64`).
- POSIX tool-command ladder (`hive_functions/language_config.py`): `python` -> `python3`,
  PowerShell pipe cmdlets -> `head`/`tail`.
- `deploy/install_linux.sh` (system deps, venv, llama.cpp fetch, systemd) +
  `deploy/hivemind.service`; README linux sections.
- `tests/test_linux_paths.py`.
- Model config `hermes3.6_35b-a3b-uncensored-genesis-v13-mtp-apex-compact.json`
  (mirror of the v12 config, `mtp: true`).
- `llama_ubatch_size` setting (default 256), wired through to `--ubatch-size`. Larger
  values (512/1024) speed up prefill for MoE models with CPU expert offload at the
  cost of a bigger compute buffer.

### Fixed

- The installer never accepted downloaded DLLs (release blocker):
  `_verify_backend_dlls` checked `ggml-vulkan` without the `.dll` extension on Windows,
  so every vulkan/cuda install failed at step 4 and deleted the intact build. Now:
  correct extension via directory enumeration (survives antivirus scanning fresh
  files), ~90s retry window, archive cross-check (a quarantined DLL keeps the build
  and prints restore instructions instead of deleting), and no more HTTP 416 when the
  temp file is already fully downloaded.
- The documented per-model `sampling` block in `model_configs/models/*.json` is now
  applied at runtime (`models_registry.get_sampling`, fallback in
  `core/model_sampling.py`). It previously had no effect; `_model_sampling_overrides`
  still wins when set.
- Documentation brought in line with the code: README no longer claims `Auto` is the default
  mode, that AutoMap is judge-driven, that the custom wizard collects `sampling`, that
  `GITHUB_TOKEN` or `SEARXNG_SETTINGS_PATH` exist, or a `--no-vulkan` flag. Tool table
  completed, tool-tier values documented.
- `direct_tools_tier` accepts the `websearch` alias (a literal `websearch` value used
  to disable all tools).
- `docs/settings.md` regenerated (197 keys, was stale at 189).
- Four reachable NameErrors (found by the ruff gate): missing `import re` in
  `core/duo/_pre_explore.py`, undefined `RE_THINK_CLEANUP` in `core/duo_helpers.py`,
  missing `save_learned_config` import in `learning/peer_ratings.py`, and
  `llm_read_timeout` never passed to the pre-explore workers.
- Lint guardrails: `ruff.toml` (E9, F821, F601, F811, F841, W605) enforced by
  `tests/test_lint.py`, plus `tests/test_no_new_silent_excepts.py` with a frozen AST
  baseline that fails on new silent except handlers.
- User-visible strings (SSE status, model-load errors, RuntimeErrors) translated to
  english across core/, backend/, hive_functions/, tools/ and app.js. Functional
  german intent keywords stay on purpose.
- `duo_compress_auto_floor` default 0.78 -> 0.70: the request overflow zone starts at
  ~72-73% of ctx (prompt + clamped max_tokens + template overhead), so the old floor
  forced `trigger=force` compressions through it, each costing a full cache-losing
  re-prefill.
- Silent CPU fallback no longer applies to coder-class models: the VRAM threshold for
  the one-time `--n-gpu-layers 0` retry dropped from 5.0 to 3.0 GB. The coder sat just
  under 5 GB and could reload fully on CPU (~1-2 tok/s) instead of failing loudly.

### Removed

- Dead setting `automap_mode` (defined, documented, never read).

### Tests

- Registered the unregistered suites `auto_split_pending`, `ctx_guard`,
  `planner_model_persist`, `read_only_detect`, `tool_arg_compact` plus the new
  `lint` and `no_new_silent_excepts`; sampling-override coverage in
  `test_models_registry.py`.

## [1.0.12] - 2026-09-06

### Added

- Token estimator calibrated to 3.0 chars/token (`utils/token.py CHARS_PER_TOKEN`),
  shared by ctx guard, UI meters and compression notices; the UI shows integers now.
- `clamp_request_max_tokens` (`context/ctx_guard.py`): each tool round clamps
  `max_tokens` so prompt + output fits the ctx. The compression threshold is
  floor-driven again (`duo_compress_auto_floor`) instead of binding to the full output
  reserve.
- `duo_compress_model` (default `lfm2.5:2.6b`): compressions run on a small model when
  it fits without evicting the coder, otherwise on the coder. Read timeout configurable
  via `duo_compress_llm_timeout_s` (default 180).
- `ling-3.0-tiny` as recommended low-resource coder (registry config, downloader entry,
  setup menu, README).

### Changed

- Recommended coder/hermes model switched to `qwen3.6:...-genesis-final-apex-compact`
  (~17 GB, MTP, 35 CPU experts) — replaces hermes3.6 v12 in the downloader, setup menu,
  README and per-model config.
- New default `duo_compress_auto_floor = 0.78`.

### Fixed

- Compression notices show integer estimates instead of raw float values.

## [1.0.11] - 2026-09-04

### Added

- Cache-friendly context management for long runs (`context/ctx_guard.py`,
  `core/duo_runner.py`): the llama.cpp prefix cache stays alive between compressions.
  Auto threshold is `min(auto_floor*ctx, ctx - reserve)`; in-place recall-marker
  eviction only as emergency (>90%, no compression left). New settings:
  `duo_cache_friendly_ctx`, `duo_partial_compression`, `duo_compress_auto_floor`,
  `duo_compress_overflow_reserve`, `duo_min_free_ctx_tokens`, `duo_max_compressions`.
- `duo_partial_compression` (default off): only the older part of the history is
  condensed, the recent tail stays byte-identical so KV-shift reuse can salvage the
  suffix after a rebuild.
- `[CACHE] prompt/cached/reuse%` telemetry per coder round plus compression and
  eviction counters.
- `deploy/analyze_cache_log.py` (A/B analyzer over hivemind.log) and
  `deploy/ab_phase1.ps1` (live A/B toggle + log snapshot).

### Changed

- Compression is the primary shrink, in-place eviction the exception. The tool history
  is append-only between compressions, so `[CACHE] reuse` stays ~100%.
- Rule-based compression fallback: if the LLM summary fails validation, a deterministic
  pass replaces old tool outputs with recall markers instead of keeping full context.
- AUTO-SPLIT continuation marker detection is robust: quotes/backticks, short replies,
  literal marker lines at the file end get healed, pending keys canonicalised.
- Presets save and load the coder context deterministically (overlay body + UI flush
  before save, no more race with the debounced settings POST).
- `models_dir` is never stored into or restored from presets; the safe-profile matrix
  no longer overwrites explicitly set `duo_coder_ctx_*`.
- Compression HTTP timeouts raised (connect 10s, read 120s).
- UI: compression label/help in english, app.js cache-busted.
- Context compaction of executed write calls (`core/tool_executor.py`): after a
  successful oversized write, the unsent tool-call arguments are replaced with a stub
  (path + arg chars + sha1 prefix). The prefix cache stays alive and ~20-30k tokens no
  longer sit in the context until the next compression.

### Fixed

- Oversized `write_file`/`write_file_append` with a quoted AUTO-SPLIT marker no longer
  truncates files by writing the marker as literal content.
- Preset coder context no longer resets to the safe-profile default after reload.
- Long runs no longer degrade into per-round full re-prefills in cache-friendly mode.
- Post-run insight extraction no longer stalls up to 240s loading a small model while
  the evicted big model still holds RAM; skipped entirely when no model is loaded.
- `read_file` aborts oversized full reads early (binary sniff + streaming newline
  count) instead of reading the whole file just to answer FILE_TOO_LARGE.
- Transport-level stream drops show a neutral "run stopped / possibly parked" notice
  instead of a red model error.
- Skip during the planner aborts the planner and starts the coder (previously a long
  planner finished and the run ended with zero coder output). Skip on a single
  non-chunk round is ignored.

## [1.0.10] - 2026-09-04

### Changed

- Chat template updated to qwen3.8-froggeric v22.5 (`model_configs/chat_template22.5.jinja`,
  versioned filename so you can tell the template version at a glance). 22.4 removed;
  the qwen3.5/3.6 and hermes3.6 configs plus the code fallback point at it.

## [1.0.9] - 2026-09-03

### Added

- Server-side AUTO-SPLIT for oversized writes (`tools/handlers/file_ops.py`): when a
  write exceeds the per-call char limit, the leading chunk is written immediately and
  the remainder is cached server-side. The model finishes with one tiny
  `write_file_append(path, content="<AUTO_SPLIT_CONTINUE>")` call instead of
  regenerating everything. Pending entries expire after 5 minutes.
- The last explicitly loaded preset is applied again on startup.
- Read-only detection understands content constraints (`core/duo_helpers.py`):
  `is_read_only_request()` needs a read-only phrase AND no non-negated implementation
  intent, so "DO NOT MODIFY" inside a build task no longer disables the tool round.

### Changed

- Coder WRITE RULES + the dynamic char cap are injected into the system prompt; tool
  schemas advertise `maxLength: 20000` and the AUTO-SPLIT marker; `write_file_append`
  appends received content in one go.

### Removed

- Tiel-Coder model recommendations and their default configs (downloader, setup menu,
  README table, per-model configs, launch defaults).

### Fixed

- Context compression crash: the empty-history early return handed back a 2-tuple
  where the caller unpacks 3, mis-stamped as loop_detected and hard-stopped healthy
  runs.
- The planner model was wiped to None on every settings reload, silently falling back
  to the coder model. Stored value persists now.

## [1.0.7] - 2026-09-02

### Added

- Tool-loop bash reinjection: repeated `run_bash` loops (3x identical, ABAB, ABCABC)
  no longer abort the run. The available toolset is re-injected as a menu message and
  the loop signature resets so the model can pick a different tool. Non-bash loops
  keep the abort; the round budget still bounds everything.
- Tiel-Coder 35B-A3B MTP models (Compact ~18 GB, APEX ~26 GB) as recommended downloads
  with per-model configs: `--jinja` + embedded template, full offload, temp 1.0 /
  top_p 0.95 / top_k 20 (0.6 agentic), vision via the shared mmproj.

### Fixed

- Safe-profile policy no longer overwrites the user's saved `vram_budget_gb` on every
  reload (user-preference key, policy value is informational).

## [1.0.6] - 2026-09-02

### Changed

- MoE CPU experts dropdown lists only installed models; `-ud` variants stored/read via
  the backend-compatible key so overrides actually apply.
- Hermes3.6 Genesis V12 MTP-APEX-Compact is a recommended downloader model again
  (+mmproj, per-model config ships with the release).
- Optional desktop shortcut (`create_shortcut.bat`, installer step 7/7), custom name
  via argument.

## [1.0.5] - 2026-09-02

### Added

- Presets are back: save/load/delete named configurations incl. per-agent prompts.
  Load replaces the whole configuration, only on an explicit click. No auto-load at
  startup, no preset override in the agentic coder, `git_token` never stored.

### Changed

- Agentic/duo context is user-controlled: the per-agent Context setting is honoured in
  the duo/agentic paths, the 16k agentic floor is a minimum only, slider goes to 128k.
- `pip` installs use `python -m pip` so a stale pip.exe cannot fail silently.
- Tool-thinking off by default (`duo_coder_tool_thinking_auto_mode` = off).

### Fixed

- Duo/agentic context honours a user-set override even when a persisted duo_* default
  exists.
- The llama.cpp updater fetches the newest nightly straight from the releases list
  (the old nightly-tag.txt pointer lagged ~100 builds); transient failures print a
  clear message instead of a traceback.
- Duo context inputs persist while typing; the effective context is logged
  (`[CTX-EFFECTIVE]`).
- The context chosen in the frontend is sent with the /stream request and applied to
  that run, so display and reality can't drift apart.
- `NameError: workspace_lock` in `_inject_tool_error_hints` crashed every tool round
  that hit an `EDIT_FILE_NO_BLOCKS_APPLIED` hint.
- MoE CPU experts dropdown shows the full model key (no ambiguous duplicates).
- CUDA nightlies (b10760+) split the runtime into
  `cudart-llama-bin-win-cuda-<ver>-x64.zip`; the updater downloads and places it next
  to llama-server.exe.

## [1.0.4] - 2026-09-02

### Added

- Direct-chat tool tiers redesigned: off -> Websearch (`web_search`/`web_fetch` only)
  -> read + python -> full.
- `web_fetch` sends a real browser User-Agent to reduce 403s; strict sites may still
  block, prefer `web_search` there.
- Semantic LRU reclaims more context: stale `read_file` outputs are evicted after a
  successful write to the same path, repeated full reads dedupe to the newest copy,
  path-less outputs age out via half-rate TTL decay (errors keep double TTL).

### Fixed

- run.py missing-file guard blocked fresh installs after the pre_explore module became
  a package ("Missing files: hive_functions/pre_explore.py").
- Agentic coder crashed on every code_duo run: the extracted pre-explore phases lost
  several locals, now read from state.
- 8 GB setup works out of the box: direct/duo_coder default to `lfm2.5:2.6b`,
  `default_8gb_v1` no longer forces the 9B model, agent-card choice always wins.
- VRAM pre-flight suggests fitting models instead of a generic hint.
- llama.cpp download is resumable + CRC-verified; installer survives parenthesized
  install folders.

## [1.0.3] - 2026-09-01

### Fixed

- Installer crashed silently when the install folder contained parentheses (cmd
  for-block parsing); the recursive checks now run via PowerShell with the path from
  an env var.
- SearXNG stale-container bind-mount error survived `docker rm`; the compose fallback
  runs `docker compose down --remove-orphans` before retrying.
- The installer window could close without a message: steps are logged to
  install.log, downloads are wrapped in try/except, all installer scripts have a
  top-level crash guard.
- Safe-profile policy reset `vram_budget_gb` 8.0 -> 7.5 on every start; the policy
  value is a safety ceiling now, an explicitly set higher budget wins.
- PRE-FLIGHT VRAM block on high context: before failing, the loader auto-downgrades
  the context (16384 -> 8192 -> 4096) and rewrites --ctx-size.
- The updater failed on freshly-published nightlies; it now only picks a build that
  already exposes a matching asset.
- Agent-card temperature was overwritten by the model sampling profile; an explicit
  agent temperature wins now.
- "Run completed" divider is a subtle line in simple chat, full marker elsewhere.
- Agent-card context slider cap raised 32k -> 65536.

### Changed

- Hermes3.6 V12 compact config aligned to the qwen3.5:9b-ud launch parameters
  (num_ctx 4096, duo_coder 8192) so the 35B MoE runs on 8 GB.
- Sampling profiles aligned to the official Qwen model cards.

## [1.0.2] - 2026-09-01

### Added

- `tests/test_release_integrity.py`: missing-file check accepts the pre_explore
  package layout, searxng engine lists are consistent across settings/websearch/yml,
  the SearXNG config is valid YAML with a secret placeholder.

### Fixed

- "models folder missing" note suppressed when `models_dir` is configured.
- VRAM budget display syncs with the server response after save.
- MoE dropdown deduplicated by base name.
- SearXNG install on a stale container: `--force-recreate`, remove + retry on failure.
- run.py guard accepts `hive_functions/pre_explore/` as a package.

### Changed

- Default engine list: brave, bing, github, wikipedia, mojeek, stackoverflow, pypi
  (google removed for captcha/rate-limit reasons, mojeek added).
- Websearch toggle checks status immediately; host input read live.
- Preload defaults off (`startup_preload_enabled`, `startup_preload_judge_in_agentic`,
  `smart_preload_enabled`, `judge_keepalive_enabled`).
- Configs tab regrouped into Model Preload & VRAM / Learning & Model Config / System;
  the duplicated git toggle in the Agents tab is gone.
- "Use Presets" panel removed from the agentic coder; `duo_runtime_profile` stays
  "balanced" as the backend default.
- Composer tool-status line removed; the header Chat-Tools badge is the indicator.

## [1.0.1] - 2026-09-01

### Added

- `deploy/backup_data.py`: backs up sessions/, memory.json, soul.json, presets.json,
  settings.json, learned configs, learning_logs to backups/<timestamp>/.
- LICENSE (BUSL 1.1) and this changelog.
- Sandbox hardening: the Windows Job Object also caps job memory and process count
  (`duo_tool_sandbox_max_mem_mb`, `duo_tool_sandbox_max_procs`); POSIX subprocesses
  run in their own process group and die via killpg.
- Hermes3.6 Genesis V12 MTP-APEX-Compact in the downloader + per-model config; strict
  producer sampling (temperature + top_k only, everything else disabled).
- searxng_repair.bat: auto-starts Docker, recreates the container, verifies /healthz,
  rebuilds on a stale baked-in config.
- SearXNG settings installed to /usr/local/searxng/settings-hivemind.yml and selected
  via SEARXNG_SETTINGS_PATH — the /etc/searxng volume shadowed the baked config and
  caused HTTP 500 / KeyError: default_doi_resolver.
- Per-model sampling stats: `sampling` block in model_configs/models/*.json keyed by
  the runtime mode keys, highest priority over the built-in family profiles,
  collected by the custom-model wizard.
- `seed` support in the OpenAI payload builders.
- `GET /health`, requirements-dev.txt, generated docs/settings.md, 8 new regression
  suites (17 total).

### Changed

- Memory and registry writes are atomic now, persistence errors logged not swallowed.
- Dead env var `HIVEMIND_AUTO_RESUME` removed.
- server<->state consolidation: 7 duplicated helpers removed, canonical versions live
  in core/state.py; backend config sync lives in `server._sync_backend_runtime_config`.
- Pre-explore fallback defaults aligned with settings.py DEFAULT_SETTINGS.
- 7 previously hidden settings keys are explicit in DEFAULT_SETTINGS.

### Removed

- ~40 dead imports from server.py and core/duo_runner.py (AST-verified unused).

### Fixed

- parse_tool_error leaked the [TOOL_ERROR_META] block in format-B messages.
- UTF-8 BOM removed from 5 files (breaks AST tooling).
- Mojibake fix in the 3 functional regex lines of server.py (double-encoded UTF-8) —
  german greetings/questions match again.
- `_model_profile` consolidated into core/model_sampling (incl. user-config merge).
- README staleness (fallback model 4b-ud, planner thinking budget 8000).

### Refactored

- server.py 3000 -> 1573 lines in stages: tools/handlers package, pre_explore package,
  chat_util/security/log_noise extractions, run_stream -> core/chat_run.py.
- backend/llama_server_manager.py (2406 lines) split into llama_manager_utils,
  llama_slots and 5 mixins (load/evict/process/prefetch/health).
- execute_tool_round: helpers moved to core/tool_exec_helpers.py, mutable slots boxed
  into a ToolRoundState dataclass (32 -> 16 parameters).
- pre_explore sub-phases extracted as functions.
- Fixed along the way: git_commit referenced workspace_lock instead of _workspace_lock
  and crashed with a NameError whenever git was available.
