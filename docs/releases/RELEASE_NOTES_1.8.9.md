# Release 1.8.9

HiveMind 1.8.9 is about trust: it protects the files you are working on, says honestly how a run ended, and a reload of the page no longer costs you a running answer. No new options, nothing to set up.

## Your Files

- **`undo_last` takes back only what the tools wrote in the current round.** It used to reset the whole project to the newest checkpoint, which could be days old, and moved your own files away.
- **A rejected round keeps its files.** When the reviewer rejected or a test run was missing, HiveMind rolled files back and wrote over what you had typed meanwhile. The coder now gets the reasons and corrects the files.
- **`write_file` needs to know what it replaces.** It refuses when the file changed since the model read it, or when the model has seen only a part of it.
- **`edit_file` no longer changes a similar place,** and a path that does not exist is an error instead of a file with a similar name.
- **More git commands ask first:** `git checkout .`, `git checkout -f`, `git switch --discard-changes` and similar ones threw away uncommitted changes without a question.
- **Damaged files are kept.** A broken presets, memory, soul, models or chat file is copied to `<name>.corrupt-<time>` before anything writes over it.
- **Files in the old Windows encoding keep their umlauts.**

## Runs

- **Reloading the page no longer stops a run.** The chat opens again and goes on with the running answer, also when the run is paused. Closing the tab still stops a working run, about 20 seconds later.
- **Runs that were not finished say so.** A coder run that used up its rounds in the middle of the work ended as "completed".
- **`run_tests` reports what really happened.** It called a run green when only some of the tests ran or when a test file did not even import.
- **Your messages during a run survive a compression,** and the end of an answer is saved when a run ends while the page is still drawing.
- **An example call in an answer is not run.** A text counts as a tool call only when it is nothing else.
- **Checkpoints that saved nothing are not reported as saved,** and `git_push` ends at its time limit.

## Chats, Memory & Automations

- **"Chat saved." only when it is saved.** A refused save was reported as a success. Chats over 64 KB are now saved when the tab closes.
- **Questions about your memory delete and store nothing.** "What is in my memory" could delete entries.
- **A one-time automation is not lost** when another run is active at its time.
- **Saving a model profile keeps an own engine.** One click on Save removed its program and start options.
- **`setup_models` works while HiveMind is running.** Its changes were lost with the next save of the settings.

## Security

- **Other websites can no longer make HiveMind open paths.** A foreign page could send a request with a network path, which passes on the Windows login hash. Updating is recommended.
- **The error of `git_push` no longer shows the GitHub token.**

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Your `settings.json`, presets, custom model profiles, and downloaded models stay intact. The updater now asks before it writes over a git clone; there, `git pull` is the usual way.
