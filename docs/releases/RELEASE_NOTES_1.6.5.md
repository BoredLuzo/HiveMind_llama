# Release 1.6.5

Control over how much a model thinks, image viewing for the agent, and a more reliable live display.

## Thinking

- **One effort button.** Choose how much the model should think, right next to the input field. Only levels the model supports are offered.
- **Separate setting for the planner** in the sidebar.
- **Budgets that fit.** Higher effort gets more tokens and more time. Your own thinking budgets still apply.
- **No thoughts in the plan.** If planning is cut off, only the finished steps reach the coder.

## Code Duo

- **The agent can look at images** in your project and at browser screenshots, if the model supports vision.
- **Stuck output is cut off.** If a model starts repeating the same lines, HiveMind stops it within seconds and tries again without thinking.

## Interface

- **The connection survives long waits.** The page no longer disconnects while a large prompt is being read, and picks up the run again after an interruption.
- **Correct order.** Thinking, tool calls and notices appear in the order they happened, and scrolling up in a live thinking block stays where you are.
- **Live counters** no longer freeze while the model thinks or writes a tool call.
- **Saved chats load faster.**

## Models and setup

- **Inkling-2-Mini** is available as an optional download.
- **Defaults that fit your hardware.** The installer adjusts its settings to your GPU, and finds CUDA on Linux.
- **No duplicate models** in the list after a fresh install.

## Security

- The approval gate covers more ways of running destructive commands, and an approval card is never accepted without showing its content.
- Login data is no longer passed on when a download is redirected to another server.

## Upgrading

Run `update.bat`. Settings and downloaded models stay as they are.
