# Release 1.7.5

Accurate live speed while the model is writing, search-heavy runs that are no longer cut short, and a better Qwen4 download.

## What's new

- **Accurate live speed.** The tokens-per-second display uses the server's own token count when it is available and a calibrated estimate otherwise. Models with speculative decoding used to show too low a number. Direct chats and the planner now show a live speed too.
- **New Qwen4 build.** The installer now downloads the GSQ-RCO build of Qwen4 35B from ISTA-DASLab, which has multi-token prediction built in. The download is about 38 GB in total: 15.5 GB model, 21.8 GB n-gram table and 0.9 GB vision projector.
- **Multi-token prediction for custom engines.** It is switched on automatically when both the model and the engine support it. Your own engine arguments always take priority.

## Fixed

- **Repeated code searches no longer stop a run.** A read-only audit could end early with "the model repeated itself" although nothing was wrong.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Your settings stay as they are, and an existing Qwen4 install keeps working without a new download.
