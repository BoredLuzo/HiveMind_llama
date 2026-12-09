# Release 1.6.6

A stability release for long coding runs.

## Fixed

- **After a compression, the agent reads files again.** It was told that it already knew a file even though the content had just been removed from the context.
- **No reload loop when VRAM is short.** If the context had to be reduced, the model was loaded again and again.
- **Approval cards** no longer get mixed up when several arrive at once from Telegram.
- **Long answers** are shown completely. Messages above 25 KB could lose their end.
- **Cancelled requests** release their model again instead of keeping it marked as busy.

## Models

- The optional Inkling-2-Mini download is now a smaller build (9.8 GB plus 0.6 GB for vision). Files you already have still work.

## Upgrading

Run `update.bat`. Settings and downloaded models stay as they are.
