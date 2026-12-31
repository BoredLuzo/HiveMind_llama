# HiveMind

[![release](https://img.shields.io/github/v/release/BoredLuzo/HiveMind_llama?label=release&color=2ea44f)](https://github.com/BoredLuzo/HiveMind_llama/releases/latest)
[![downloads](https://img.shields.io/github/downloads/BoredLuzo/HiveMind_llama/total?label=downloads)](https://github.com/BoredLuzo/HiveMind_llama/releases)
[![license](https://img.shields.io/badge/license-BSL%201.1-blue)](LICENSE)
[![python](https://img.shields.io/badge/python-3.12--3.14-3776ab)](pyproject.toml)

**HiveMind is a local AI assistant for chatting and coding that runs in your
browser, on your own GPU or CPU.** It is built on `llama.cpp`, needs no cloud
API keys and has no per-token fees, and your code, chats and memories stay on
your machine. Ask a quick question, or hand it a coding task: it explores your
project, edits files, runs your tests and fixes what fails.

![HiveMind web UI — Simple/Direct chat with live web search and Agent Mode controls](docs/screenshot.png)

## What you get

- **One UI for quick answers and real coding work.** Use plain chat, with or
  without tools and web search, or switch to the coding agent for multi-step
  tasks. `Auto` mode picks for you.
- **Your own models.** Drop a `.gguf` file into `models/` and it shows up in the
  UI. HiveMind reads the file, picks sensible launch settings, and loads and
  unloads models to fit your GPU memory. An optional installer downloads tested
  models.
- **A coding agent that checks its work.** After it changes code, it has to run
  your tests (or a syntax check) before it may finish. If it cannot verify the
  result, it says so.
- **Safer edits.** Compiler and linter feedback after each edit, per-message chat
  rewind with optional file restore, an optional pause after the plan, and an
  approval step before anything is written or executed.
- **Long tasks.** The agent compresses its own context when it fills up, and a
  split task resumes after a restart.
- **Skills and project notes.** Teach the coder how your project works with short
  how-to files, or use the `SKILL.md` skills of other agents such as Claude Code.
- **Optional extras, all local:** web search, voice, Telegram remote control,
  scheduled runs, and MCP in both directions.

## Quick start

### Windows

```bat
install.bat          REM Python, llama.cpp and your first models
start_hivemind.bat   REM start the server
```

### Linux

```bash
./install.sh          # Python, llama.cpp and your first models
./start_hivemind.sh   # start the server
```

`./install.sh` asks where to install it (Enter keeps the current folder);
`--install-dir DIR` or `HIVEMIND_INSTALL_DIR` skips the prompt.
`./install.sh --systemd` installs as a service and asks too (default
`/opt/hivemind`), and `./install.sh --move-to DIR` moves an existing install
with all its data. Local installs and updates run as your user without sudo;
root is only needed for systemd or root-owned installs.

Open `http://localhost:8001`. A short guide opens on the first visit: it checks
your models and asks for your project folder. Every optional question in the
installer can be answered with No and added later.

Later, `setup_models` adds models and `update` installs the latest release.
Updates keep your settings, chats and models. More details:
[installation guide](docs/guide.md#installation).

## Hardware

| | |
|---|---|
| System | Windows 10/11 or Linux. Python 3.12–3.14 is installed for you. |
| GPU | 8 GB VRAM or more recommended: Vulkan (AMD, Intel), CUDA (NVIDIA) or ROCm (AMD). CPU-only works, but slowly. |
| RAM | 32 GB or more for large MoE models that do not fit into VRAM. |
| Disk | About 10 GB for the starter set of three small models. The full catalog has 11 models and needs about 108 GB. |

With 8 GB of VRAM, one model runs at a time, which is enough for chat and the
solo agent. For two large models at once or contexts above 100k tokens, plan for
16 GB or more. The [download catalog](docs/guide.md#download-catalog) lists every
model with its size.

## Modes

| Mode | Use it for |
|---|---|
| **Chat** *(default)* | Quick questions, with as many or as few tools as you allow. |
| **Agentic Coding** | Coding tasks. One model plans, edits, tests and fixes. |
| **Code · Critic Duo** | Like Agentic Coding, with a second model that reviews the changes. |
| **Pipeline** | Longer texts and analysis in four steps: analyst, refiner, critic, synthesizer. |
| **Auto** | Sends questions to chat and coding tasks to the agent. |

How many tools the agent gets is up to you: `lean` (8), `core` (the default) or
`full`. Fewer tools leave more context for the task, which helps small models.
See the [guide](docs/guide.md#run-modes).

![HiveMind agent in solo mode](docs/screenshot_coder.png)

![HiveMind agent with planner and subtasks](docs/screenshot_agentic.png)

## Benchmarks

All harnesses use the same model on the same `llama-server`, with the same time
limits and hidden tests. These are the last completed runs; newer versions have
not been measured on these suites yet.

**Aider Polyglot**, 34 Python tasks × 3 runs, `qwen3.6:35b-a3b-mtp`, A100 40 GB,
HiveMind 1.6.4 (2026-11-21):

| Harness | Solved per attempt | Solved within 3 runs | Median time | Tokens | Timeouts |
|---|---|---|---|---|---|
| HiveMind (`core`) | 58.8% | 79.4% | 26.9 s | 1.70 M | 2 |
| Hermes | 55.9% | 70.6% | 71.8 s | 3.41 M | 17 |
| Aider | 52.9% | 67.6% | 41.1 s | 0.91 M | 4 |
| HiveMind (`lean`) | 52.0% | 76.5% | 29.5 s | 1.63 M | 6 |
| Pi | 51.0% | 64.7% | 31.6 s | 1.28 M | 4 |

The differences in the first column are within the margin of error. HiveMind had
the lowest median time and the fewest timeouts, Aider needed the fewest tokens.
HiveMind turns thinking off in tool rounds, the others ran with the server
default, and that explains part of the speed difference.

**Starter suite**, 21 small tasks, `qwen3.5:4b-mtp`, HiveMind 1.6.3 (2026-11-18):
HiveMind solved 20 of 21 tasks (median 27.7 s), Aider 18 of 21 (median 20.9 s).

Method, confidence intervals and commands: [bench/README.md](bench/README.md).

## Optional extras

| Extra | What it does | Docs |
|---|---|---|
| Web search | Searches through your own SearXNG container | [guide](docs/guide.md#searxng-web-search) |
| Voice | Local speech to text, text to speech (incl. optional [Underdog Woof](https://underdog.ai), [non-commercial license](https://huggingface.co/ConwayResearch/Underdog-Woof/blob/main/LICENSE)), and two-way Duplex voice via `/v1/realtime` | [setup](docs/voice_setup.md), [licences](docs/voice_licenses.md) |
| Telegram | Start runs, get results and approve actions from your phone | [setup](docs/gateway_setup.md) |
| MCP | Use HiveMind's tools in your IDE, or external MCP servers in HiveMind | [server](docs/mcp.md), [client](docs/mcp_client.md) |
| Language servers | Compiler errors after each edit, go to definition, rename | [LSP](docs/lsp.md) |
| Images | Show screenshots to a vision model, or have them described first | [guide](docs/guide.md#image-processing) |
| Automations | One-time and recurring runs | [guide](docs/guide.md#ui-and-control) |
| API | OpenAI-compatible `/v1/chat/completions` | [guide](docs/guide.md#api) |

## Privacy

HiveMind sends no telemetry. Chats, settings, memories and logs stay in the
install folder. It goes online only for things you use: model downloads, updates,
web search, Telegram or MCP servers. At startup it also asks GitHub for a newer
version, which `HIVEMIND_NO_UPDATE_CHECK=1` turns off. The full list of
connections is in [docs/privacy.md](docs/privacy.md).

## Documentation

- [User guide](docs/guide.md): installation, modes, models, configuration, troubleshooting
- [Settings](docs/settings.md): every setting with its default
- [Architecture](docs/architecture.md): how context, compression and guards work
- [Contributing](CONTRIBUTING.md): branches, tests and releases

## License

Source-available under the [Business Source License 1.1](LICENSE). Private and
non-commercial use is free, commercial use needs a license from the author. The
code converts to MIT on 2030-09-01.

© 2026 Luzo ([BoredLuzo](https://github.com/BoredLuzo))
