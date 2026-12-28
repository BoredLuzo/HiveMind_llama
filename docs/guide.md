# HiveMind user guide

Installation, modes, models, configuration and troubleshooting. For an overview
and the quick start see the [README](../README.md).

- **Set up:** [Requirements](#requirements) · [Installation](#installation) · [Updating](#updating) · [Download catalog](#download-catalog)
- **Use:** [Run modes](#run-modes) · [Image processing](#image-processing) · [Tools](#tools) · [UI and control](#ui-and-control) · [Extras](#voice-telegram-mcp-and-language-servers)
- **Tune:** [Adding your own models](#adding-your-own-models) · [Context compression](#context-compression) · [Configuration](#configuration)
- **Fix:** [Known limitations](#known-limitations) · [Troubleshooting](#troubleshooting)

## Requirements

- Windows 10/11 or Linux. Python 3.12–3.14 and `uv` are installed by the setup.
- A GPU with 8 GB of VRAM or more is recommended: Vulkan (AMD, Intel), CUDA
  (NVIDIA) or ROCm (AMD). CPU-only works, but slowly. Plan for 16 GB or more if
  you want several loaded models at once or contexts above 100k tokens.
- 32 GB of system RAM or more if large MoE models should run partly on the CPU.
- Disk: about 10 GB for the starter set of three small models, about 108 GB for all
  11 models of the [download catalog](#download-catalog).
- Optional: Git, and Docker for web search through SearXNG.
- Optional on Windows: Git for Windows or the Windows Core Utils
  (`winget install Microsoft.CoreUtils`). Models like to write `grep`, `sed` and
  `head`, and plain PowerShell does not have them. HiveMind tells the model which
  shell and tools are available. Check with `python tools/env_check.py`.

## Installation

### Windows

Run these in the HiveMind folder:

1. `install.bat` installs Python, the dependencies and `llama.cpp`, and asks for
   your GPU backend. It then offers the optional parts: Core Utils, desktop
   shortcut, models, web search, voice and Telegram. `[O]` runs only the optional
   parts, a number runs a single step.
2. `setup_models.bat` downloads models or registers your own:
   - `[E]` starter set, `[S]` single models, `[D]` everything in the catalog
   - `[R]` registers a folder with existing GGUF files, without network access
   - `[C]` adds your own model with its configuration
3. `start_hivemind.bat` starts the server. Open <http://localhost:8001>.

Without the installer:

1. Install Python 3.12–3.14 and `uv`.
2. `uv sync --all-extras --frozen --inexact`, then
   `.venv\Scripts\playwright.exe install chromium`.
3. Extract a llama.cpp build (`win-vulkan-x64.zip` or `win-cuda-x64.zip`) into
   `llama\`, or set `HIVEMIND_LLAMA_BIN`.
4. Put GGUF files into `models\`, or set `HIVEMIND_MODELS_DIR`.
5. Check `gpu_backend` and `vram_budget_gb` in `settings.json`, then run
   `python run.py`.

### Linux

```bash
./install.sh          # local install, asks for the directory, no sudo needed
./setup_models.sh     # download models or register your own
./start_hivemind.sh   # start the server
```

`./install.sh` and `./install.sh --systemd` ask for the install directory; Enter
keeps the default (current folder, or `/opt/hivemind` for systemd). Pass
`--install-dir DIR` / `--dir DIR` or set `HIVEMIND_INSTALL_DIR` to skip the
prompt. `--optionals`, `--lsp`, `--step` and `--move-to` do not ask.

Two more ways to run the installer:

```bash
./install.sh --systemd      # system service; asks for the dir (default /opt/hivemind)
./install.sh --move-to DIR  # move this install with settings, chats and models
```

`--move-to` also adjusts the Python environment, the desktop entry and the
systemd unit. `./install.sh --help` lists all options.

Environment variables (optional, they win over `settings.json`):

| Variable | Meaning |
|---|---|
| `HIVEMIND_HOST` | Bind address. `0.0.0.0` makes the server reachable from outside, for example in containers. |
| `HIVEMIND_PORT` | Port, default 8001 |
| `HIVEMIND_GPU_BACKEND` | `vulkan`, `cuda`, `rocm` or `cpu` |
| `HIVEMIND_LLAMA_BIN` | Path to your own `llama-server` |
| `HIVEMIND_MODELS_DIR` | Folder with GGUF files |

To use your own llama.cpp build:

```bash
cmake -B build -G Ninja -DGGML_CUDA=ON -DCMAKE_BUILD_TYPE=Release -DLLAMA_BUILD_TESTS=OFF
cmake --build build
export HIVEMIND_LLAMA_BIN=$PWD/build/bin/llama-server
```

Good to know:

- **Locked memory.** Weights are locked in RAM by default. If a model load fails
  on `mlock`, raise the limit (systemd: `LimitMEMLOCK=infinity`, Docker:
  `--ulimit memlock=-1`) or set `llama_mlock` to `false`.
- **CPU-only.** Reading the prompt takes most of the time, so avoid very large
  contexts. `duo_ubatch` is 512 by default, 256 saves memory.
- **Smoke test.** Load `lfm3:1.7b-qad`, send a short message and look for
  `[PRE-FLIGHT] ... -> OK` in `logs/hivemind.log`.

## Run modes

| Mode | When | What happens |
|------|------|--------------|
| Chat (Simple / Direct) | Quick questions, the default | One model answers directly, with tools if you allow them |
| Auto | Mixed daily work | Questions go to chat, real coding tasks go to the agent |
| Pipeline | Analysis, long texts | Analyst, Refiner, Critic and Synthesizer work one after the other |
| Code Duo | Coding | `Agentic`: one model with tools. `Critic-Duo`: a second model reviews the changes |

The mode buttons are in the sidebar under **Agents**. While a run is active you
can pause it, resume it or send another message to steer it.

### Direct chat tool tiers

In Simple/Direct chat the model can use tools through a tier
(`direct_tools_tier`, UI: "Tool tier"):

| Tier | Value | Tools |
|------|-------|-------|
| Off | `off` | pure chat |
| Basic | `readonly` | `ask_user`, `task_complete`, `get_datetime` (+ web when Websearch optional is on) |
| Research | `research` | read/search tools + optional web/subagent (no write/exec) |
| Python | `python` | read tools + optional web/subagent + `run_python` |
| MCP | `mcp` | read-only tools + optional `web_search`/`web_fetch` + connected `mcp_*` tools (+ `task_complete`, `send_file` on Telegram) |
| Full | `full` | read/write/exec: `edit_file`, `run_bash`, background, optionals, ... |

Choose `full` if chat should edit files or run commands.

### Action approval gate

With the approval gate on, a run stops before everything that changes something:
writing files, running commands or tests, installing packages, the browser, Git
commits and MCP tools. You see the exact command or code and decide. Turn it on
under **Agents → Execution → Action Approval** (`duo_action_approval_enabled`, off
by default). It also works in the middle of a run.

| Button | Effect |
|--------|--------|
| Approve once | This call runs, nothing is remembered |
| Approve and remember | The same file or exactly the same command is allowed for the rest of this chat |
| Deny | The model is told no, with your message, and has to find another way |
| Input only | Sends your message without deciding yet |

The card appears while the code is still being written, so you can read along. If
you have not decided by then, the run waits.

### Code Duo

- **Agentic** runs one model in a loop of reading, editing and testing. After an
  edit it has to run the tests before it may finish. Without a test suite, a
  command that checks the result is enough.
- **Critic-Duo** adds a second model that reviews the changes and either approves
  them or sends them back, for at most three rounds.
- **Planner** (on by default): writes a task list first. HiveMind reminds the model
  when it drifts away from the plan. With *Stop after the plan* (off by default) you
  see the plan first: the coder starts after your go, a correction makes a new plan.
- **Chunking** (optional, off): splits a large task into subtasks with a fresh
  context each. Finished subtasks are saved, so a restart continues with the next
  one.

### Codebase understanding

Before it codes, HiveMind builds a map of your project:

1. **Project tree and imports** show which files are central. On by default, no
   model involved.
2. **Repo map** lists the functions and classes of these files and goes into the
   prompt. On by default, no model involved.
3. **Pre-explore** lets a model read the code in advance
   (`duo_pre_explore`). Off by default, useful when the map is not enough.

It can also remember what it learned about a project
(`duo_repo_memory_enabled`). Details: [architecture.md](architecture.md).

### Image processing

Every mode has an **Image Processing** section in the sidebar with two choices:

- **Direct (multimodal):** the model sees the image. The vision part is loaded
  when it is needed.
- **Describe first:** a vision model describes the image once, and the text goes
  to your chat or coding model. Use this with text-only models.

In Code Duo and Pipeline you also choose which roles get the images. **No images
to Coder** saves VRAM, **Preload projector** avoids a reload if you add an image
during a run.

Uploads stay in memory. Turn on `image_uploads_persistent` to save them under
`<workspace>/.hive_uploads/`, so that scripts can use them too.

## Tools

| Area | Tools |
|------|-------|
| Explore | `read_file`, `get_signatures`, `find_references`, `list_dir`, `find_files`, `search_code` (+ optional `subagent_research`) |
| Write | `write_file`, `write_file_append`, `edit_file`, `apply_patch`, `undo_last` |
| Run | `run_bash`, `run_python`, `install_package`, `start_background`, `get_background_output`, `stop_background` |
| Test | `run_tests` (auto-detects pytest/npm/vitest/jest/cargo/go/maven/dotnet) |
| Git | `git_status`, `git_commit`, `git_branch`, `git_push`, `git_repo` (optional `+Git`; push/repo-create governed by `git_model_push_policy`) |
| Task | `task_complete`, `ask_user` (pause + resume) |
| Browser | `browser` (headless Chromium: navigate, snapshot, screenshot, click, type, evaluate, console, close). Opens local dev servers and workspace files; pages on the internet only with *Browser: internet pages* on |
| LSP | `lsp_status`, `lsp_diagnostics`, `lsp_definition`, `lsp_references`, `lsp_hover`, `lsp_symbols`, `lsp_workspace_symbols`, `lsp_code_actions`, `lsp_rename`, `lsp_format` |
| Misc | `get_datetime`, `remember`, `send_file` (Telegram), `hivemind_pipeline` |
| Web | `web_search`, `web_fetch` (SearXNG, optional `+Websearch` when available) |

The coding agent has three tool tiers (**Tools & Optionals** in the sidebar):

| Tier | Tools |
|---|---|
| `lean` | The 8 essentials: read, edit, write, search, find files, run commands, run tests, finish |
| `core` *(default)* | Adds patches, undo, code outlines, references, Python, diagnostics and questions to you |
| `full` | Adds package installs, background processes, the browser, all `lsp_*` tools and MCP tools |

Every tool description costs context. Small models usually do better with `lean`
or `core`. Web search, Git and the research subagent are separate switches.

## VRAM & models

Every loaded model runs in its own `llama-server`. Before a load, HiveMind
estimates the VRAM need and compares it with the free memory and
`vram_budget_gb`. If it does not fit, another model is unloaded first. For MoE
models, part of the experts can stay in system RAM (`moe_cpu_experts`).

In the UI you can pin a model, unload it or give it an idle timeout.

## Adding your own models

Three ways, easiest first. They use the llama.cpp that comes with HiveMind. For a
model that needs another engine see [Another engine](#another-engine).

### 1. Drop a GGUF in

Drop a `.gguf` into the models folder (`models\`, or `HIVEMIND_MODELS_DIR`).
The filename becomes the canonical tag (`Qwen3.5-4B-Q4_K_M.gguf` ->
`qwen3.5:4b`) and the model appears in the UI — no config needed.

### 2. Wizard: `setup_models.bat` -> `[C]ustom`

Asks for the GGUF source, the canonical name, capabilities and launch
settings, writes `models.json` plus a per-model config file, and can assign the
model to an agent role. Scriptable variant:

```bat
python deploy\add_model.py --json path\to\config.json
```

### 3. Per-model config files

`model_configs/models/<canonical-or-base>.json` configures a model without
touching code (loaded at startup, merged over the built-in tables: config file
-> hardcoded profiles -> heuristics).

```json
{
  "model": "my-model:7b",
  "capabilities": { "thinking": true, "vision": false, "tool_call": true },
  "num_ctx": 8192,
  "chat_template": null,
  "jinja": false,
  "mtp": false,
  "gpu_layers": null,
  "mmproj_filename": null,
  "sampling": { "thinking": { "temperature": 0.6, "top_k": 20, "seed": 42 } }
}
```
Field notes:

- `model` — canonical name (defaults to the file name; `:` becomes `_`).
- `capabilities` — thinking / vision / tool_call; drives AutoMap and the UI badges.
- `num_ctx*` — context per role (`num_ctx_analyst`, `num_ctx_duo_coder`, ...),
  the role-specific value wins.
- `chat_template` / `jinja` / `reasoning` / `distilled` — template file under
  `model_configs\`, `--jinja`, and `--reasoning` handling.
- `moe_cpu_experts` / `mtp` / `gpu_layers` / `mmproj_filename` /
  `vram_gb_override` / `kv_bytes_per_token` — llama.cpp launch overrides
  (`--n-cpu-moe`, `--spec-type draft-mtp`, `--n-gpu-layers`, projector, VRAM
  estimate). For a MoE whose VRAM was measured, `vram_gb_override` (active GPU
  part) plus `kv_bytes_per_token` give the pre-flight a correct estimate without
  a table entry.
- `sampling` — optional per-mode values (`thinking`, `non_thinking`,
  `sampling_thinking_code`, `sampling_thinking_text`, `sampling_text`) that beat
  the family profiles; only entered fields are stored.
- `mtp_draft_n_max` / `mtp_draft_p_min` — MTP draft limits for
  `--spec-draft-n-max` / `--spec-draft-p-min` when `mtp: true`.
- `kv_cache_type` (`q4_0`/`q8_0`/`f16`) and `load_mode`
  (`none`/`mmap`/`mlock`/`mmap+mlock`) — KV quantization and loader mode.

The wizard writes all of these for you.

### Another engine

llama.cpp is the engine of HiveMind and needs none of this. A model that only runs in
another engine can be connected, if that engine offers the OpenAI interface
(`/v1/chat/completions` with streaming and tool calls). HiveMind has no special code
for any of them, and it does not install or update them.

**Easiest: start the engine yourself.** Save a small file in `model_configs/user/`, one
per model, and press *Rescan GGUFs*. That adds the model, or says what is wrong with
the file.

```json
{
  "model": "qwen4-strata:custom",
  "external_port": 8080,
  "num_ctx": 32768,
  "capabilities": { "thinking": true, "tool_call": true }
}
```

- `model` is the name in HiveMind and is sent with every request. If the engine serves
  several models, it has to be the name the engine uses (its alias).
- `num_ctx` is the context you started the engine with. HiveMind cannot change it.
- `capabilities` says what the model can do. Without `"tool_call": true` it gets no tools
  and Code mode cannot change files.
- The engine must run on this PC and must not ask for an API key.
- HiveMind does not free its memory. Close other models if your graphics card is full.

**HiveMind starts the engine.** Then the file names the program (`server_bin`), the model
file (`gguf`, one file in any format the engine reads) and the arguments (`server_args`). `{model}`,
`{port}` and `{ctx}` are filled in, and the port has to be one of them. Write paths
with `/`.

```json
{
  "model": "qwen4-basalt:custom",
  "server_bin": "C:/basalt/bin/basalt.exe",
  "gguf": "D:/models/Qwen4-35B-A3B-NVFP4.basalt",
  "server_args": ["serve", "{model}", "--port", "{port}", "--max-context", "{ctx}"],
  "num_ctx": 32768,
  "capabilities": { "thinking": true, "tool_call": true }
}
```

It counts as started when `GET /health` and `GET /v1/models` answer with 200 and it does
not say `"loaded": false`. The program has to stay open until it is stopped; one that
starts a server and ends is a case for the first way, and so is an engine that reads a
folder instead of a file. Without `server_args` it gets the
arguments of llama.cpp: `--model`, `--host`, `--port`, `--ctx-size` and `--serve`.

| Engine | What to know |
|---|---|
| [Strata](https://github.com/niko1221/strata) | Start it yourself with `strata launch --no-api-key`, it uses port 8080. |
| [Basalt](https://github.com/jesdga95/basalt) | Both ways. It needs an NVIDIA card of the Blackwell generation and its own `.basalt` model files. |

These two are written after the documentation of the projects and were not tried out with
HiveMind.

### Sizing a model

For a model that HiveMind does not know, two values make the VRAM estimate right:

- `vram_gb_override`: the part that always stays on the GPU, including KV cache
  and compute buffers. Example for a 35B-A3B model: 2.6 GB of weights + 0.8 GB KV
  cache at 64k + 0.9 GB buffers ≈ 4.3 GB.
- `kv_bytes_per_token`: how much the KV cache grows per token.

For MoE models, `moe_cpu_experts` sets how many expert blocks stay in system RAM.
Each block frees 0.2–0.5 GB of VRAM. A starting point for a 35B-A3B model:

```
moe_cpu_experts = 40 - floor((VRAM_GB - 4.3) / 0.49)     # 33 on 8 GB
```

Then lower the value step by step and watch the speed: fewer blocks on the CPU
means faster output, until the GPU is full. Do not push the MTP head to the CPU.
It is the last block (40 on these models), and 41 switches it off.

A vision model also needs `mmproj_filename`, a model with an MTP head needs
`mtp: true`. Everything else has a sensible default.

### Which file applies

A file named after the base model (for example `gemma-4.json`) applies to all its
variants. A file with the full tag (for example `gemma-4_e4b-it.json`) applies to
that variant only.

### models.json

Maps canonical names to GGUF paths, highest-priority override, auto-generated
by `setup_models.bat` but hand-editable:

```json
{
  "qwen3.5:9b-mtp": "C:\\models\\Qwen3.5-9B-Q4_K_M.gguf",
  "my-model:7b": "D:\\ml\\my-model-7b.gguf",
  "my-model:7b_mmproj": "D:\\ml\\mmproj-bf16.gguf"
}
```

A `_` prefix skips a key, `TODO:` paths are ignored, `<model>_mmproj` pins a
vision projector.

### Per-agent and learned config

Which model does which job is set in the **Agents** tab, or in the `agents` block
of `settings.json`.

HiveMind can also keep its own tuning notes per model and agent in
`model_configs/learned/`. They apply only while `learning_preset_mode` is on,
which it is not by default. Deleting the folder resets them.

## Context compression

When the context fills up, HiveMind replaces older messages with a summary.
Writing the summary is quick. The expensive part comes after it: the beginning of
the prompt has changed, so `llama.cpp` has to read the whole prompt again. On a
large context and a small GPU that can take minutes. Fewer, larger compressions
are therefore better than many small ones.

| Setting | Default | Effect |
|---|---|---|
| `duo_coder_ctx_agentic` | model/profile | Context size of the coder. Larger means fewer compressions, but more VRAM. On 8 GB, 65k–100k is practical. |
| `duo_compress_threshold` | `0` | Token count that triggers compression. `0` derives it from the context size. |
| `duo_compress_local_only` | `false` | Skips the model summary and shortens by fixed rules. Fast and predictable. |
| `duo_compress_model` | `auto` | Model that writes the summary. |
| `duo_compress_tail_tool_max_chars` | `8000` | Characters kept of a tool output when a compression has no room for all of it; the newest ones stay whole while there is room. 3000–4000 helps in runs with many tool calls. |
| `duo_mask_before_compress` | `true` | Shortens old tool outputs first and compresses only if that is not enough. On a large model with a slow prompt, turning it off can be faster. |
| `duo_partial_compression` | `false` | Summarizes only the older part. Little gain on hybrid models such as qwen3.6. |
| `duo_max_compressions` | `80` | Limit per run. |
| `llama_cache_ram_mib` | `1024` | Prompt cache in system RAM. A 100k context needs about 1.8 GB. |
| `llama_ctx_checkpoints` | `4` | Restore points per model. Hybrid models can only resume from these. |
| `llama_cache_reuse` | `256` | Reuses matching parts of the prompt. Has no effect on hybrid models. |

A good start on 8 GB: 65k–100k context, `duo_compress_local_only` on, tool output
at 4000 and `llama_cache_ram_mib` at 2048.

If a run gets slow, look at the `[CACHE]` lines in `logs/hivemind.log` first. Low
reuse after a compression is normal and recovers over the next rounds.

## Download catalog

`setup_models` offers 10 tested models and suggests the ones that fit your GPU and
RAM. `python deploy/recommend_models.py --plan` shows the suggestion,
`python deploy/fetch_models.py --list-only` the current list.

| Model | Repo | Good for | Download |
|---|---|---|---|
| `gemma-4:e4b-it-qat` | unsloth/gemma-4-E4B-it-qat-GGUF | Starter set: all-rounder with vision | 4.2 GB + 0.9 GB mmproj + 60 MB MTP |
| `qwen3.5:4b-mtp` | unsloth/Qwen3.5-4B-MTP-GGUF | Starter set: coding and planning | 2.8 GB + 0.6 GB mmproj |
| `lfm3:1.7b-qad` | LiquidAI/LFM3-1.7B-GGUF | Starter set: small helper, runs on 4 GB | 1.1 GB |
| `lfm3-omni:2b` | LiquidAI/LFM3-Omni-2B-GGUF | Small vision model for 4–6 GB | 1.0 GB + 0.3 GB mmproj |
| `lfm3:1.7b-uncensored-ad` | AtomicChat/LFM3-1.7B-Uncensored-GGUF | Small uncensored helper | 1.1 GB |
| `nvidia-nemotron-3.5-bolt:e4b` | abenzerps/Nemotron-3.5-Bolt-E4B-GSQ-RCO-GGUF | Reasoning, coding and vision on 8 GB | 4.8 GB + 0.56 GB mmproj + 0.40 GB DFlash |
| `qwen3.5:9b-mtp` | unsloth/Qwen3.5-9B-MTP-GGUF | Coding and vision on 8–12 GB | 5.9 GB + 0.9 GB mmproj |
| `qwen3.6:35b-a3b-mtp` | unsloth/Qwen3.6-35B-A3B-MTP-GGUF | Large MoE coder: 24 GB, or 8 GB with 32 GB RAM | 18.2 GB + 0.9 GB mmproj |
| `inkling-2-mini` | ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF | MoE coder with vision: 16 GB, or 8 GB with 32 GB RAM | 9.8 GB + 0.6 GB mmproj |
| `qwen4:35b-a3b` | ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF | Newest large MoE coder with vision: 32 GB, or 8 GB with 48–64 GB RAM | 15.5 GB + 21.8 GB n-gram + 0.9 GB mmproj |
| `qwen4:35b-a3b-swift` | ukisai/Swift-Qwen4-35B-A3B-GSQ-RCO-GGUF | Finetune of `qwen4:35b-a3b` that thinks shorter, same needs | 15.5 GB + 21.8 GB n-gram + 0.9 GB mmproj, shared with `qwen4:35b-a3b` |

Which ones to pick:

- **4–6 GB VRAM or CPU only:** `lfm3:1.7b-qad`, `lfm3-omni:2b` and
  `qwen3.5:4b-mtp` with 8k–16k context.
- **8 GB VRAM, up to 24 GB RAM:** the starter set, plus
  `nvidia-nemotron-3.5-bolt:e4b` or `qwen3.5:9b-mtp`.
- **8 GB VRAM, 32 GB RAM or more:** additionally `qwen3.6:35b-a3b-mtp` or
  `inkling-2-mini`, and from 48 GB RAM `qwen4:35b-a3b` or
  `qwen4:35b-a3b-swift`.
- **12 GB VRAM or more:** the same models with more of them on the GPU.

Vision files and draft models are downloaded together with their model. Models you
already have can be registered with `[R]` or `[C]`. If a model needs a newer
llama.cpp, the download and the updater say so and offer the update.
Qwen4 n-gram tables may keep their original filename and subfolder; HiveMind pairs
them with the main model by GGUF header and passes them via `--ple`, without
listing them as separate models.

## UI and control

- **Questions from the agent** pause the run until you answer. If it asks too often,
  the run stops and waits for you.
- **Stop** ends a run. If the task is split into subtasks, the current one is
  finished first, and a second click stops at once. A paused or stopped run can be
  resumed.
- **Go back in a chat** (off by default, *Tools & Optionals*): a button on each of your
  messages takes the chat back to before it. On request the files that the later runs
  changed with their tools go back too, also without git. A file that somebody else
  changed since stays and is named. What shell commands changed stays as it is.
- **Context meter** shows how full the context is and warns at 70% and 90%.
- **Presets** save all settings, agent cards and prompts under one name. They are
  stored in `presets.json` and `custom_prompts/`. Copy both to move them to
  another install.
- **Notifications** appear on Windows when a run ends or needs you. The PC stays
  awake during a run (`keep_awake_during_run`).
- **Saved chats & chat history:** the **Chats** tab lets you name a new chat,
  rename any saved chat inline (`✎`), and see each chat's workspace at a glance.
  Per-mode **Chat history** budgets live under **Tools & Optionals** (Direct:
  35% of context with optional "Summarize the rest"; Agentic: 10% injected into
  the compression-proof GOAL pin).
- **Automations** run a prompt once or on a schedule, for example `every 40m` or a
  cron expression. The result goes to a chat or to Telegram.

## Voice, Telegram, MCP and language servers

All of these are optional. Each has its own page:

- **Voice** (beta): speech to text with Parakeet or Whisper and text to speech
  with Pocket TTS, Underdog Woof, or any OpenAI-compatible custom voice engine /
  active audio-capable model slot. Nothing is downloaded before you turn it on.
  [Setup](voice_setup.md), [licences](voice_licenses.md),
  [Hugging Face token](huggingface_token.md)
- **Duplex:** talk with your own voice engine: the microphone stays open, and you can
  interrupt the voice. It works in the modes Chat and Auto and needs an engine that
  offers `/v1/realtime`.
  [Setup](voice_setup.md)
- **Telegram:** start runs from your phone with text, voice notes, photos or PDFs,
  get files and results back, and approve actions. Only your paired account gets
  an answer. [Setup and commands](gateway_setup.md)
- **MCP:** use HiveMind's tools in your IDE ([server](mcp.md)), or use external
  MCP servers in HiveMind ([client](mcp_client.md)). Write and execute tools are
  off until you allow them.
- **Language servers:** compiler errors right after each edit, go to definition
  and rename. They are used automatically once the server for a language is
  installed. [LSP](lsp.md)

## Learning and memory

- **Memory:** say "remember that ..." and HiveMind keeps it in a local database
  and uses it when it fits the topic.
- **Project notes:** after a Code run HiveMind can keep a short list of notes about
  the project (`soul_skill_distillation`, off by default): what cost time or would trip
  the next run. Most runs add nothing. Notes that turn out wrong are removed, 12 stay
  at most, and every later Code run on that project reads them. The chat shows
  each change after the run; all of them are under **Notes**, where you can delete one.
- **Skills:** see below.
- **Soul** *(experimental)*: adapts the assistant's style over time.

### Skills

A skill is a short how-to for the coder: a Markdown file with a name, a
description and the steps. HiveMind reads its own format and the `SKILL.md` folders
other tools use.

| Where | Applies to |
|---|---|
| `<project>/.hivemind/skills/` | this project |
| `.hivemind/skills/` in your home folder | every project |
| `.claude/skills/`, `.agents/skills/` (project or home folder) | the same, once you turn them on |

The last row holds skills of other agents. HiveMind reads them, keeps your switch in
its own settings and never changes their files. If two skills have the same name, your
own comes first.

Click **skills** in the top bar to see them, import one from another tool, let the
model write one from a description, or delete one. Each skill has two switches:

- **On:** the model may use it.
- **Auto:** it is added by itself when your prompt has one of its keywords or names a
  file it is meant for. With Auto off, only the model or you pick it. A skill from
  another agent has no keywords; its name in the prompt picks it.

To pick a skill yourself, write `/skill-name` in your message, or click **Use in
message** in its row. The skill has to be on. With all skills off, a run is the
same as without skills.

More options under **Learning & Skills**:

- **Model picks skills** (`skills_model_select`, off by default): the model sees name and
  description of every skill that is on and reads the one it needs, with its scripts
  and other files. Costs about 130 tokens per skill, so turn on only what you use.
  This works in Code, and in Direct from the tool level **Research** up. If Direct
  works in the temp folder, it sees the skills of your home folder only.
- **Write skills from repeated notes** (`soul_skill_writing`, off by default): a lesson
  that came up in three runs becomes a skill. It stays off until you turn it on.
- **Model** and **Thinking for notes & skills** (`skills_model`, `skills_thinking`).

Automations have their own choice: by trigger, chosen skills only, or off. Read a
skill from someone else before you turn it on: the coder follows it.

## Safety and reliability

- **Approval:** with the [action approval gate](#action-approval-gate), nothing is
  written or executed without your click.
- **Undo:** file changes can be rolled back, and a failed multi-file edit is
  reverted as a whole.
- **Child processes** end together with the run (on Windows through a Job Object).
  This is not a container: commands run with your user rights.
- **Loops:** a model that repeats itself gets a hint and a fresh start. The run
  stops only if it keeps repeating.
- **Checks:** files are linted after each edit, and the tests run before a task
  counts as finished.

## API

- `/v1/chat/completions` is OpenAI-compatible. `model="agent"` runs the agent with
  tools and needs a token.
- `/stt`, `/tts` and `/documents/extract` handle speech and document text.
- `/model_configs/*` and `/automap/*` read and change model and routing profiles.

## Configuration

All settings live in `settings.json`. Change them in the UI: the running server
writes the file and would overwrite manual edits. `Ctrl+K` finds any setting by
name.

After a model download, `setup_models` assigns the installed models to the roles
that are still empty:

| Area | Installed-model preference |
|------|----------------------------|
| Mode | `chat` (direct answers); `code_duo` starts in **agentic** (one model, solo) |
| Planner | on, and shares the coder context — no second model load |
| Agent roles | `direct`/pipeline -> `gemma-4:e4b-it-qat`, `duo_coder`/`duo_planner` -> `qwen3.5:4b-mtp`, `duo_critic` -> `gemma-4:e4b-it-qat` (fallback `lfm3:1.7b-qad`), `refiner`/`judge` -> `lfm3:1.7b-qad`, subagent ladder `lfm3:1.7b-qad` -> `lfm3-omni:2b` -> `qwen3.5:4b-mtp` -> `minicpm5:2b-sharp` |
| Vision | `vision_agent_model` = gemma-4:e4b-it-qat (used when the vision agent is enabled) |
| Context | coder ctx follows the VRAM budget, planner = coder ctx, compression on |
| Unchanged / off | smart preload, pre-explore, chunking, git autocommit/checkpoints, web search, routing decider |

| Setting | Default | Description |
|---------|---------|-------------|
| `vram_budget_gb` | 7.5 | GPU VRAM limit for model loading |
| `duo_worker_slots` | 2 | parallel llama-server slots |
| `duo_tree_scout_enabled` | true | tree-scout codebase analysis |
| `duo_static_map_chars` | 0 | static repo-map budget (0 = auto) |
| `duo_pre_explore` | false | LLM pre-explore before planning |
| `duo_plan_approval` | false | stop after the plan until you give the go |
| `duo_chunking` | false | task decomposition into subtasks (opt-in) |
| `duo_agentic_mode` | true | agentic (single-model) instead of duo |
| `duo_git_autocommit` | false | auto-commit after each chunk |
| `duo_git_checkpoints` | false | snapshot under `refs/hivemind/checkpoints/*`, not in `git log`, never pushed. Undo brings back the files; commits made in the run stay in history |
| `duo_websearch_enabled` | false | web search as real tool calls in coding |
| `chat_rewind_enabled` | false | a button on each of your messages takes the chat, and on request the files, back to before it. Copies of the changed files stay next to the chat and go away with it |
| `browser_internet_enabled` | false | the browser tool may open pages on the internet |
| `searxng_host` | http://localhost:8888 | SearXNG instance URL |
| `duo_runtime_profile` | balanced | fast / balanced / critical |
| `duo_coder_fallback_model` | empty (off) | VRAM fallback for the coder |
| `duo_partial_compression` | false | keep a byte-identical raw tail at compression (KV-cache reuse) |
| `duo_compress_local_only` | false | skip the compression LLM summary, instant local fallback |
| `duo_test_feedback_final` | true | auto-run tests before task_complete |
| `disable_thinking_in_planner` | false | force planner to skip thinking |
| `model_capability_overrides` | {} | per-model capability overrides |
| `ctx_overrides` | empty | per-role / per-model context overrides |
| `duo_tool_sandbox` | true | Windows Job-Object tool sandbox |
| `keep_awake_during_run` | true | system wake-lock during runs |
| `desktop_notifications` | true | Windows toast notifications |

Token budgets (tool schema, tool results, injected hints, read caps) are
derived at run time from the model's context length; the planner output and
thinking budgets are set in the UI's Advanced section. All settings:
[settings.md](settings.md).

## SearXNG (web search)

```bat
searxng.bat install [port]   # generate secret, build image, start (default 8888)
searxng.bat start|stop|restart|status
searxng.bat external URL     # point at an already-running SearXNG (no Docker)
```

On Linux the script is `./searxng.sh`. Web search needs Docker, or a SearXNG that
already runs somewhere.

If it cannot be reached, start Docker and run `install` again. After errors like
`invalid mount config for type "bind"`, remove the old container first with
`docker rm -f hivemind-searxng`.

### Search engines

By default HiveMind uses every engine your SearXNG has enabled. If the results
look like junk, open `http://localhost:8888/search?q=test` and set
`searxng_engines` and `searxng_language` to what works for you.

## Scripts

Each script exists as `.bat` for Windows and `.sh` for Linux, unless noted.

| Script | Purpose |
|--------|---------|
| `start_hivemind` | Start the server |
| `stop_llama` | Stop the server and all models, frees the VRAM |
| `setup_models` | Download, register or add models |
| `update` | Update HiveMind |
| `update_llama` | Update llama.cpp |
| `start_gateway` | Telegram gateway |
| `start_mcp` | MCP server for IDEs, port 8090 |
| `searxng` | Web search container |
| `watchdog_engine.bat` | Windows only: restarts the server if it stops. `watchdog_engine.bat stop` ends it |

## Updating

Run `update.bat` (Windows) or `./update.sh` (Linux). It downloads the latest
release, checks it, backs up the current program files to
`update_backup_<version>` (the version you had before) and installs the new one. Settings, chats, models
and voice files are not touched.

- **systemd:** `./update.sh` stops the service, updates it as the service user and
  starts it again.
- **Permissions:** normal local installs and updates run as your user without
  sudo. Root is only needed for systemd installs (updated as the service user)
  or a root-owned local folder / root-owned core files: `./update.sh` retries once with sudo
  if its install directory or core update files are not writable
  (including leftovers from an earlier `sudo ./update.sh`).
- **From a file:** `update.bat --zip FILE` or `./update.sh --zip FILE`.
- **Rollback:** copy the content of `update_backup_<version>` back into the folder.
- **Git clone:** use `git pull`. The updater asks first there, because it writes the
  release over your own changes.

At startup HiveMind checks GitHub for a new version and asks before installing it.
`HIVEMIND_NO_UPDATE_CHECK=1` turns the check off,
`HIVEMIND_UPDATE_CHECK_PRERELEASES=1` includes pre-releases.

### Updating llama.cpp

Run `update_llama.bat` or `./update_llama.sh`. `llama_update_channel` decides
between the latest build and the one tested with this release (`pinned`).

## Running as a service

- **Linux:** `./install.sh --systemd`
- **Windows:** `deploy\install_windows.bat` as Administrator (uses NSSM)

Both restart HiveMind after a crash or a reboot. `/health` reports the status.
`--systemd` needs a running systemd; for a local install without systemd use
`./install.sh`. A custom install directory must be traversable by the service
user — the installer checks this before copying and suggests `setfacl`/`chmod`
or a directory under `/opt` or `/srv`.

## Known limitations

- **Large models are slower than cloud services.** Models with 1–4B parameters
  answer fast on any gaming GPU. Large MoE models do not, which matters in chat and
  less in long unattended runs.
- **Not every small model is fast on Vulkan.** On our RX 6600, a 4B model with a
  draft head (MTP) was roughly ten times as fast as a 4B hybrid model without one.
  Prefer MTP models for coding.
- **A crash repeats the current subtask.** Finished subtasks are saved, the one in
  progress is not.
- **Commands are not isolated.** They run with your user rights. Use the approval
  gate for projects you do not trust.
- **No vector database.** The agent finds code through the repo map and text
  search.

## Troubleshooting

**A model is not found.** Its GGUF file is neither in `models/` nor in
`models.json`. Run `setup_models` and register it.

**"Model could not be loaded".** The chat names the reason and the next step, for
example a llama.cpp that is too old for the model. `python deploy/check_engine.py`
checks all installed models at once.

**`llama-server` does not start.** Run `update_llama`, or set `HIVEMIND_LLAMA_BIN`
to a working build. On AMD and Intel use the Vulkan build, not CUDA, and update the
GPU driver. If a start on the GPU fails, HiveMind tries once on the CPU.

**The llama.cpp download fails.** Get a build from
<https://github.com/ggml-org/llama.cpp/releases> and extract it into `llama/`.

**Not enough VRAM.** Lower `vram_budget_gb` (6.5 on an 8 GB card), use a smaller
context or a smaller coder model.

**Port 8001 is in use.** The start window names the program on that port, and
HiveMind starts on the next free port and shows its address. To keep one fixed
port, set `server_port` in `settings.json` or the `HIVEMIND_PORT` variable. If
HiveMind already runs there, the start offers to stop it and start fresh.

**Web search finds nothing.** Open <http://localhost:8888/healthz>. If it does not
answer, start Docker and run `searxng.bat start`. If it does, see
[Search engines](#search-engines).

**`web_fetch` returns 403.** The site blocks automated access or needs JavaScript.
Use `web_search` for it.

**The page stays blank.** Check that you opened <http://localhost:8001>, reload with
Ctrl+Shift+R, and look at the server window for errors.
