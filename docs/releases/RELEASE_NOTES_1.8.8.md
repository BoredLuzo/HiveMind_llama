# Release 1.8.8

HiveMind 1.8.8 adds a settings card to Telegram that always shows what the next phone run uses, lets the coder wait for background processes instead of guessing with `sleep`, loses less time re-reading the prompt in long runs and long chats, and reworks skills and project notes. The new options for skills and notes are off by default.

## Telegram

- **`/setup` card:** mode, models, planner, context, web search and effort of the next phone run on one card. Its buttons change the same message, so you always see the current state. The planner has its own model and context, and `/web` switches web search for the phone alone.
- **The bot says when it is running:** one message after every start, with the `/setup` card.
- **Phone settings count everywhere:** `/planner off` turns the planner off, `/mode` survives a restart, `/ctx` and `/models` also apply to chat answers, and `/ctx` beats a context saved in the browser. A mode picked in the browser reaches every phone chat.

## Long Runs

- **Waiting instead of `sleep`:** `get_background_output` has a `wait_s` option. It answers as soon as the process ends, at the latest after 240 seconds. Stop, pause and a new message end the wait at once.
- **Less time lost near the context limit:** old tool outputs are masked only when that frees enough room; otherwise the context is compressed right away. Repeated masking no longer ends a run with "context cannot be reduced".
- **More survives a compression:** the file read last stays whole while there is room, and the model is told which skill it was working by.
- **Planner off means off:** in Auto, bigger tasks no longer switch it on again.
- **`duo_compress_mode: mask_only`** no longer ends a Code run with an error when masking alone frees too little room.

## Chat & Direct

- **Faster follow-ups:** an engine that keeps the prompt re-reads far less with each message, and long chats drop old turns in larger steps instead of one per message.
- **Direct keeps its model for the whole run.** With tools on, the model could be unloaded in the middle of an answer or a long command.
- **The browser keeps its page during a run** instead of closing after 30 seconds without a call.
- **A blocked web search says so** instead of reporting no results.
- **One time per run:** the notification, the header and the line under the answer now agree.

## Skills & Project Notes

- **Skills of other agents:** `.claude/skills` and `.agents/skills`, in the project and in your home folder, appear in the Skills list. They stay off until you turn them on, and HiveMind never changes their files.
- **Pick a skill yourself** with `/skill-name` or "Use in message", or let the model pick (`skills_model_select`, off by default). Long skills are no longer cut at 6,000 characters, and Direct can use skills too when it may read files.
- **Fewer, smarter notes** (`soul_skill_distillation`, off by default): at most 2 new notes per run and 12 per project. Lessons that come up again are confirmed, wrong ones are removed. The chat shows what changed, and each note has a button to delete it.
- **A skill is written only from a lesson of three runs** (`soul_skill_writing`, off by default).

## Code Navigation & Search

- **Complete right after a start:** references, rename and symbol search wait until the language server has read the project, at most 15 seconds, instead of answering from one file.
- **Search says what it did not cover:** skipped large files, the file limit and time-outs used to end in "nothing found".
- **The project map leaves out `.claude`, `.agents` and `.hivemind`**, so skill files no longer push out project files.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Your `settings.json`, presets, custom model profiles, and downloaded models stay intact.

`duo_repo_memory_top_k` and `duo_repo_memory_min_score` are gone; old values are ignored. The automatic "Fix applied after ..." notes are removed from existing lists.
