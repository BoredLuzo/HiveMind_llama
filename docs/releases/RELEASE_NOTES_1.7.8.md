# Release 1.7.8

Long runs are no longer stopped too early, Linux installs can be moved and updated like on Windows, and the speed numbers are more accurate.

## Code Duo

- **Fewer false "loop detected" stops.** The model first gets a hint and a fresh start. A run only stops if it keeps repeating itself after that. A repeated command that returns something new counts as progress.
- **Honest stop reasons.** Server errors, timeouts and a full context window are now reported as what they are, not as a loop.
- **One bad image no longer ends a run.** If the model cannot process the newest image, HiveMind drops it and continues.
- **The model knows its shell.** On Windows it was told that Unix tools are missing even when Git Bash provides them. It now gets a description of the shell that is really in use.
- **`HIVEMIND.md` is read in full.** The project file is passed to the coder completely as long as it fits into 15% of the context window. Before, longer files were cut off.
- **One clear hint per failed edit** instead of up to three at once.

## Linux

- **Move an install.** `./install.sh --move-to DIR` moves HiveMind with its settings, chats and models, and adjusts the systemd service and the desktop entry.
- **Update a systemd install.** `./update.sh` stops the service, updates as the service user and starts it again.

## Speed and statistics

- **Prompt reading speed** is now shown in the performance bar and in the run statistics.
- **More accurate averages.** Prompt tokens are matched with their own timings, and stopped runs keep their numbers.

## Logs

- **Warnings mean something again.** Routine messages are now logged as info, so real problems are easy to find.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Settings and downloaded models stay as they are.

**Linux as a systemd service:** the updater in 1.7.7 cannot stop the service itself yet, so stop it by hand this one time:

```bash
cd /opt/hivemind   # or your own install folder
sudo systemctl stop hivemind
sudo ./update.sh
sudo systemctl start hivemind
```

From 1.7.8 on, `./update.sh` does all of this.
