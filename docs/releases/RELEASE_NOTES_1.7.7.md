# Release 1.7.7

After compressing a long conversation, HiveMind now tells the model that it has room again.

## What's new

- **The model knows what compression freed.** It is told roughly how many tokens were compressed and how much of the context window is free again. Until now only the UI showed this.
- **Fewer repeated searches.** The same message tells the model not to repeat searches and reads that are already in the summary. Before, long runs often redid work right after a compression. The model may still re-read a file when it needs the exact text for an edit.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Settings and downloaded models stay as they are.
