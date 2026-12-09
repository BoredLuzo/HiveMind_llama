# Release 1.7.6

Loading a preset no longer pushes your model out of VRAM, and chunk tests really stay off when they are switched off.

## Fixed

- **Loading a preset only changes settings.** It used to load the small judge model even when the judge was turned off, which evicted the active coder model. The judge is now preloaded only if it is in use and preloading is enabled.
- **Chunk tests and chunk thinking need chunking.** An old preset could keep per-chunk tests running while the UI showed them as off. Both are now switched off whenever chunking is off.

## Changed

- **Per-chunk tests are off by default.** Turning on chunking does not turn them on; use their own switch. The test at the end of a run is a separate setting and works as before.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Downloaded models stay as they are.
