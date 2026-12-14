# Release 1.8.1

The model can work with git and GitHub on its own when you let it, the chat says before a run what would stop it, and saved chats can be renamed.

## Run check in the chat

- **Before a run starts**, the chat shows what would stop it, each with the next step: a missing model, a model that cannot start, a coder context that needs more VRAM than your budget. The run does not start and your message stays in the input.
- **Try anyway.** The VRAM figure is an estimate. That card has a button that starts this one run without the VRAM check; your setting stays as it is.
- **Warnings show once**, for example a code run without a project folder, and the run starts.

## Git and GitHub

- **More model git tools.** Besides status and commit, the model can work with branches, push and create a GitHub repository. Git tab → Model Permissions sets pushing to off, ask (default) or auto. A force push is always refused. With Coder Toolset = Lean the model only gets status and commit.
- **Checkpoints no longer touch your branch.** They are saved as hidden refs, Undo works as before, and a finished run no longer squashes or pushes them.
- **Each project pushes to its own `origin`.** The Fallback Repo URL is only used for a folder without a remote.
- **GitHub errors in plain words**, with the next step: wrong token, missing scope, fine-grained token that cannot create repositories, rate limit, SSO. A token is only ever sent to github.com.
- **Git tab** is grouped into sections and shows the project folder's remote.

## Chat

- **Saved chats** can be renamed and show their project folder.
- **Copy icons** on prompts, answers and thinking appear while the mouse is on them.
- **Model problems** show as a short box with the model, the reason and the next step.

## Telegram

- The command menu is filled in, typos get a suggestion, and `/git` shows and sets the push permission. Push cards ask on the phone too when `/gate` is off; ask-the-user cards have Decide yourself and Skip.

## Fixes

- **Answer budgets.** Direct gets 4096 output tokens instead of 600 (it cut answers at about 450 words), the synthesizer 2048, the refiner 900. Old default values are raised once on update; values you set stay.
- **Code shows while it is written** in Direct too, and the text before a write is formatted as Reasoning at once.
- **Agent cards** are open in the Agents tab again, and the code panel's × stays reachable with many tabs.
- **Desktop shortcut (Windows):** an update only refreshes the shortcut of its own install.
- **llama.cpp CPU build (Windows)** is found again under its current file name.
- **Routing** no longer takes "pros/cons" for a file path.
- **Pre-explore** sends tool results in the format the model expects.
- **Compression with one slot** keeps the coder's prompt cache.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Settings and downloaded models stay as they are.
