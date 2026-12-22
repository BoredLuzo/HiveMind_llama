# HiveMind Technical Debt & Roadmap

The one list of open technical debt, unmeasured claims, verification gaps and
next steps. It is tracked, but left out of the release ZIPs (`.gitattributes`,
`export-ignore`). How the system works today: [architecture.md](architecture.md).

**Snapshot:** `v1.8.7` (`3abefab`, 2026-12-22) plus the changes listed under
`[Unreleased]` in the [changelog](../CHANGELOG.md).

**Priority:** `P1` = next up, clear gain · `P2` = planned · `P3` = when touching
that area. Release blockers (`P0`): none open.

**IDs are stable.** A finished item leaves this list; the changelog and the git
history keep it.

---

## 1. State

| Area | Files | Lines | Notes |
|---|---:|---:|---|
| Runtime Python | 372 | 143,404 | 4,437 functions, 69 with 200+ lines, 17 with 500+ |
| Tests | 507 | 114,520 | 489 registered suites |
| Frontend JS | 22 | 21,946 | `static/app.js` is a 154-line entry |
| `index.html` / `static/style.css` | 2 | 6,095 | 3,556 + 2,539 |
| Settings | – | – | 325 keys, all read somewhere; 132 have no control in the UI |

| Gate | State |
|---|---|
| Ruff (16 correctness rules) | clean |
| Pyright (291 targets) | 1 accepted error (`core/duo_runner.py`) |
| Silent / broad `except` (`tests/lint_baseline.json`) | 20 / 502 in runtime code, frozen: none may be added |

Growth since `v1.8.0` (8 days): +3,900 lines of runtime code, +7,000 lines of
tests, +1,200 lines of JS. The code grows faster than it is simplified (`A1`).

### What real use shows

Ten days of telemetry on one machine (8 GB VRAM, 35B MoE coder, 3,344 coder
rounds, 2,637 tool calls):

| Measure | Value | Reading |
|---|---|---|
| Failed tool calls | 73 (2.8 %) | good; `edit_file` 3.3 %, `run_bash` 5.2 % |
| Rounds without a usable tool call | 24 (0.7 %) | good |
| Model writing / reading the prompt | 12.3 h / 2.8 h | the prompt cache works |
| 20 rounds that re-read for over a minute | 1.0 h of the 2.8 h | after masking or compression (`P5`) |
| Shell commands | 5.6 h, of which 4.0 h `sleep` | **largest avoidable loss; the tool can wait now (`H1`)** |
| Runs ended by a full context | 1 | masking kept missing its target; fixed in `[Unreleased]` |
| Notes learned / merged / turned into a skill now | 12 / 0 / 0 | **learning does not add up yet (`K1`)** |

---

## 2. Coding harness

- [ ] **H1 · P2 — Does the agent still wait with `sleep`?**
  - **Where:** `wait_s` of `get_background_output` (`tools/handlers/exec_tools.py`)
  - **Issue:** 180 of 867 shell calls were `sleep 45…120`, 146 of them while a
    process from `start_background` was running. The tool can wait by itself now
    (`tests/test_background_wait.py`). One run with
    a real model used it (a 70 s build, one call, no `sleep`); long runs are open.
  - **Done when:** `sleep` drops clearly in the telemetry of the next long runs.

- [ ] **P5 · P2 — Masking may cost more than it saves**
  - **Where:** `core/duo_ctx_meter.py`, `duo_mask_before_compress` (default on)
  - **Issue:** masking changes old messages, so everything behind them is read
    again: 140–270 s each on a large MoE model, and the room it made lasted
    3–124 rounds. A full compression took 10–22 s and lasted 62–608 rounds.
  - **Direction:** A/B on two models with long runs. If the numbers hold,
    compress first when the re-read would cost more than the summary.

- [ ] **P6 · P2 — The thinking limit does not reach stock llama.cpp**
  - **Where:** `core/duo_helpers.py::_apply_thinking_fields`,
    `core/duo_runner.py`, `core/tool_loop.py`
  - **Issue:** the tool loops send `thinking_budget`. `llama-server` only knows
    `thinking_budget_tokens` (the plain chat call already sends both), so
    HiveMind has to break off a thinking round itself and the round is lost
    (`thinking_drift`, 11 rounds in ten days).
  - **Direction:** send both names in the shared helper. Needs a real-model test
    first: it changes how every thinking model ends a round.

- [ ] **P2 · P2 — Speed and context levers without a clean A/B**
  - **Where:** `bench/`, `README.md` (numbers are from `v1.6.3` / `v1.6.4`)
  - **Unmeasured:** deep retrieval hints, `apply_patch`,
    `duo_auto_test_on_edit`, `duo_partial_compression`, the MoE levers, masking
    (`P5`).
  - **Then:** refresh the README table (formerly `D3`).

- [ ] **R2 · P3 — `apply_patch` is hardly used**
  - Two calls in ten days, both failed; `edit_file` had 396 calls. The headers
    are tolerant since `v1.8.7`. If the next telemetry shows no use, remove it
    from the `core` tier: every tool description costs context.

- [ ] **A2 · P2 — Eight hosts for tool rounds**
  - **Where:** `core/duo_runner.py`, `core/tool_loop.py`,
    `core/direct_runner.py`, `core/chat_tools_route.py`, `core/fix_agent.py`,
    `core/subagent_lite.py`, `routers/openai_compat.py`,
    `hive_functions/pre_explore/partition.py`
  - **Issue:** guards, retries, truncation and telemetry overlap only in part.
    A fix in one loop is easily missing in the others (`P6` is an example).
  - **Direction:** small shared helpers, no single mega-loop.

- [ ] **A8 · P3 — The "touched files" filter has no source**
  - **Where:** `core/duo_dtool_setup.py`, `core/duo/_pre_explore.py`,
    `duo_pass_explore_files`
  - **Issue:** with pre-explore on, the coder should get the files the plan
    touches. The list was filled behind an import of a module that was never
    part of the repo, so it is always empty and the code falls back to "all".
    The dead import is gone; the filter still waits for its data.
  - **Direction:** fill the list from the parsed contracts and test it with a
    real model, or remove the filter (about 60 lines). Pre-explore is off by
    default.

---

## 3. Knowledge harness

- [ ] **K1 · P1 — The same lesson is not recognized twice**
  - **Where:** `hive_functions/skill_distiller.py` (`MERGE_THRESHOLD = 0.72`),
    `hive_functions/memory.py::_hash_embedding`, `learning/insights.py`
  - **Issue:** notes merge by word overlap. Four of five reworded pairs score
    0.36–0.60 and stay separate. An automatic skill needs a note that was
    learned twice, so it practically never happens. A lower threshold is no way
    out: different notes about one file score about the same.
  - **Direction:** show the extractor the project's existing notes, numbered. It
    answers with new notes and with the numbers this run confirmed. A confirmed
    note gains weight and counts as repeated. No second model, no vector store.
  - **Done when:** a test with a reworded lesson raises the count, and a real
    project gets its first skill after repeated runs.

- [ ] **K6 · P2 — Skills: what is still missing**
  - **Where:** `hive_functions/skills.py`, `skills_for_chat` in Direct
  - **State:** skills of other agents are found, listed with their description
    and read on demand (`tests/test_skills_other_agents.py`). With the old
    name trigger, 2 of 12 natural prompts found their skill.
  - **Measured** (Qwen4 35B-A3B Swift IQ3, 20 skills on, 2026-12-22): Direct 12 of
    12 prompts, Code 21 of 22 runs. No skill was read in 12 runs that needed
    none. A skill with a script ran to the end in both modes. After a compression
    the model read its skill again in 6 of 6 runs.
  - **Open:** a task that starts with "first read these files" is the weak spot: the
    skill was found in 19 of 25 runs, without the reminder next to the task in 14
    of 28. Only one model was measured. Skills inside Claude plugins
    (`~/.claude/plugins/…`) are not listed, they can be imported. There is no
    `/skill-name` in the chat, and the list shows no token cost.
  - **Done when:** `/skill-name` works, so the user can name the skill, and the
    list shows what each skill costs.

- [ ] **K7 · P3 — Does the model use the file that survives a compression?**
  - **Where:** `_compress_tool_context` (`context/compression.py`)
  - **State:** the newest tool outputs stay whole while there is room
    (`tests/test_tail_cap.py`). Before, the file read last was cut to 8,000
    characters or lost as a whole.
  - **Open:** old and new code have not been compared with a real model.
  - **Done when:** a long task needs fewer re-reads after a compression.

- [ ] **K2 · P2 — Good notes fade within about ten runs**
  - **Where:** `SkillDistiller._decay` (`-0.08` per run in the project)
  - **Issue:** a note survives only while runs edit its file. A rule such as
    "call A after B" is just as true when nobody touched the file for ten runs.
  - **Direction:** notes of type `contract` and `gotcha` rest instead of fading,
    or fade only when their file changed and the note was not confirmed (`K1`).

- [ ] **K3 · P2 — Notes reach the coder only, and only two of them**
  - **Where:** `core/duo_runner.py::_duo_build_preloop_hints`
    (`duo_repo_memory_top_k`, default 2)
  - **Issue:** the planner, the direct chat and automations without a coder run
    never see them. A question about the project in chat starts from zero.
  - **Direction:** offer the notes to the planner and to direct chat with a
    project folder. `[REPO-MEMORY]` in the log now counts what was shown.

- [ ] **K4 · P3 — Memory depends on being asked**
  - "Remember that …" is the only way into the personal memory. After more than
    900 runs the one install we measured held no entry.
  - **Direction:** suggest a memory after a chat and let the user confirm it.
    Never store silently.

- [ ] **K5 · P3 — No search over own documents**
  - The agent reads files and searches text; there is no index over PDFs or
    notes with answers that name their source.
  - **Direction:** a project "library": extracted text (`/documents/extract`
    exists), SQLite FTS5 (already used for notes), answers with file and page.

---

## 4. Architecture

- [ ] **A1 · P2 — Very large functions**

  | File | Lines | Largest functions |
  |---|---:|---|
  | `core/duo_runner.py` | 6,199 | `run_code_duo` (2,568), `_duo_planner_phase` (829) |
  | `tools/runner.py` | 2,939 | – |
  | `infra/mcp_server.py` | 2,922 | – |
  | `backend/llama_start_phases.py` | 2,844 | `_phase_preflight_and_spawn` (777), `_phase_moe` (368) |
  | `core/duo/_pre_explore.py` | 2,736 | `_pe_run_parallel` (559), `_pe_load_workers` (527) |
  | `hivemind_gateway/main.py` | 2,265 | – |
  | `backend/manager_load.py` | 2,055 | `ensure_loaded` (602), `_start_process` (364) |
  | `hive_functions/planner.py` | 2,005 | – |
  | `server.py` | 1,932 | `stream` (554) |
  | `core/chat_run.py` | – | `_run_stream_locked` (1,105) |
  | `hive_functions/pre_explore/partition.py` | – | `_explore_partition` (960) |
  | `core/duo_compress_cycle.py` | – | `_duo_compress_cycle` (800) |
  | `core/direct_runner.py` | 1,637 | `_run_direct_inner` (736) |

  - Frontend: `index.html` (3,556), `stream_handlers.js` (2,571), `style.css`
    (2,539), `stream_transport.js` (2,390), `settings_io.js` (2,344).
  - **Rule:** never move 40–60 fields into a state bag. Only take out blocks
    with at most 10–15 outputs, with a behavior test written first. When a
    change touches one of these functions, it should end up shorter, not longer.

- [ ] **A9 · P2 — 325 settings, 132 of them without a control**
  - **Issue:** every setting is read, but nobody can judge which combinations
    still work. Many were added as an off switch for one fix.
  - **Direction:** per release, make a handful of never-changed settings a
    constant. Principle 4 in [architecture.md](architecture.md#14-design-principles)
    asks for a switch per guard; keep that for guards that can stop a run.

- [ ] **A7 · P3 — Broad exception handlers**
  - 502 broad and 20 silent handlers in runtime code. Most: `_pre_explore.py`,
    `duo_runner.py`, `duo/preflight.py`, `server.py`, `planner.py`.
  - They hide real faults: the missing module in `A8` went unnoticed since
    `v1.0.1` because the import error was swallowed. Narrow them when touching a
    file; the baseline is frozen.

- [ ] **A10 · P3 — Code that only tests use**
  - `context/compression.py::_compress_chat_session` (45 lines, replaced by
    `summarize_dropped`), `infra/security.py::external_bind_decision`,
    `context/repo_index.py::deep_search_workspace` and about a dozen one-liners.
    Remove them together with their tests.

- [ ] **A3 · P3 — Routes still in `server.py`**: `/stream`, `/vram/kill_all`,
  `/run/journal`, `/lsp/status`, `/health`. `/stream` would complete the split.

- [ ] **A4 · P3 — Several rules for cutting tool output**:
  `core/tool_executor.py::_cap_tool_result` and the caps in
  `tools/handlers/exec_tools.py`. One rule, or a note why both are needed.

- [ ] **A5 · P3 — `init_runtime_deps` with 12 optional parameters**
  (`tools/handlers/_shared.py`): a typed dataclass would show who owns what.

- [ ] **A6 · P3 — Two rollback classes**: `WorkspaceTransaction`
  (`tools/workspace.py`) and `FileTransaction`
  (`hive_functions/pre_explore/tooling.py`) differ on purpose, as noted in both
  headers. Merge only with a proven common contract.

- [ ] **P3 · P3 — Startup preload blocks the boot** (`startup_preload_enabled`,
  off by default): the warmup is awaited instead of running in the background.

---

## 5. Direct chat

- [ ] **C1 · P3 — A follow-up forgets the tool results of earlier answers**
  - Only the texts of earlier turns are kept. A follow-up question about a file
    or a web page reads it again. Images are attached again from disk, but the
    prompt start changes, so they are read again too.
  - **Direction:** keep a short list "read in the last answer: …" with the turn.

---

## 6. Verification

- [ ] **T1 · P1 — No test with a real model in the release gate**
  - All 487 suites run offline. Faults in the interplay with an engine show up
    only in daily use; the masking loop and the chat re-reads were found in logs.
  - **Direction:** one script, about ten minutes, before each minor release: a
    chat with three follow-ups (cache reuse must be high), a small coding task,
    a forced compression, a stop and a resume. `tests/live_smoke.py` is a start.

- [ ] **T2 · P2 — Integrations without a recorded live pass**
  (`tests/live_integrations.py`, [integrations.md](integrations.md)): Telegram,
  voice in and out, vision, web search, MCP, sending files.

- [ ] **T3 · P2 — Weekly Windows gate**: the first scheduled run on `main`
  (2026-12-21) failed on assumptions about the developer's machine; fixed the
  same day and green twice by hand. Open: the first green scheduled run.

- [ ] **T4 · P3 — Tests that pin source text** are turned into behavior tests
  when touched, not in bulk.

---

## 7. Roadmap

- [ ] **R1 · P2 — Live voice** (`/v1/realtime` WebSocket): browser audio with
  voice detection, interrupting the answer, tool calls while speaking.
- [ ] **R4 · P3 — A second slot or a small CPU model for summaries**, so that
  compressing does not push the coder's prompt out of the cache.

---

## 8. Settled decisions

Not to be reopened without new evidence:

- **`run_code_duo` stays one function** with its one Pyright exception until
  small blocks can be taken out cleanly.
- **No bulk test migration, no coverage target.**
- **Masking frees 20 % below the compression threshold or does not happen**
  (`_MASK_HEADROOM_FACTOR = 0.80`): a masking that misses its target is taken
  back and the run compresses instead.
- **Chat history leaves out turns in steps** of a third of its budget: fewer
  turns on average, but the engine re-reads the prompt far less often.
- **German word stems** in `routing/decider.py` and
  `static/js/panels_feature_search.js` stay (see `AGENTS.md`).
- **Settings that only the browser reads** (`chat_autosave_enabled`,
  `duo_pair`, the `tts_read_*` group) belong to the UI.
- **`arg_compact` removes old written content from the history**
  ([architecture.md](architecture.md), section 10): less growth, an occasional
  re-read.
- **Alternating shell commands (A, B, A, B)** are not treated as a loop.
- **The time limit ends a long run, not the compression cap**
  (`duo_max_compressions`, 80): after the cap only the oldest messages go.
