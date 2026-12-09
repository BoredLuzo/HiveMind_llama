# Release 1.6.7

The agent can work through projects with hundreds of files, and chats with several coding tasks keep their history.

## Large projects

- **Reads more at once.** The agent can outline a whole folder in one call, read up to 20 files together and page through long file lists.
- **No more stall after about 30 files.** Reading many different files was mistaken for leaving the plan.
- **Knows what is still unread.** Progress through the project survives a context compression.
- **Better project map.** It now shows parameters, return types and line numbers, and understands more JavaScript and C++ styles.

## Code Duo

- **Follow-up tasks keep the conversation.** A second task in the same chat no longer starts with an empty history.
- **Checkpoints.** The agent can report a finished part without ending the whole task.
- **Loop check for reads.** Only reading the same part of a file again and again counts as a loop, not reading many files.

## Chat

- **Approvals in chat.** The approval switch is now available as soon as chat may run Python or change files.
- **The model knows its project folder** and whether it may write there.

## Models

- The download list is shorter: 9 models, with a starter set of 3 (about 8.6 GB).
- Nemotron 3.5 Bolt E4B is now a different build (4.8 GB) with vision.

## Upgrading

Run `update.bat`. Settings and downloaded models stay as they are.
