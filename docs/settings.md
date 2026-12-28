# HiveMind Settings

Generated from `settings.py` + `settings_defaults.py` (`DEFAULT_SETTINGS`) by
`python deploy/gen_settings_docs.py` - do not edit by hand; edit the default (and
its comment) in either file, then re-run the generator.

**328 settings keys.**

| Key | Type | Default | UI | Note |
|---|---|---|---|---|
| `_thinking_before_chunking` | null | `None` | yes | persisted user-preference before chunking forced thinking ON |
| `active_preset` | null | `None` | yes |  |
| `agents` | object | `{...}` | yes | Model, temperature, output budget and thinking per role. The agent cards edit this. |
| `agents_user_model_choice` | object | `{}` | - | CARD-BOOKKEEPING (written by the agent-card save path; read by presets) |
| `agents_user_sampling_choice` | object | `{}` | - |  |
| `ask_user_auto_answer` | str | `Use best judgment, document decision ...` | yes | Answer given for you when you do not reply in time. |
| `ask_user_auto_proceed` | bool | `False` | yes | Real engine setting. When on, the ENGINE auto-answers an open ask_user question after 30 s (AUTO_PROCEED_TIMEOUT_S, infra/ask_user_governor.py) - the safety net behind the per-card "Auto 30s" timer. until_finished runs keep their own… |
| `ask_user_max_per_10min` | int | `5` | yes | Most questions the model may ask in 10 minutes. |
| `ask_user_throttle_pause_message` | str | `Agent is asking too many questions — ...` | - |  |
| `ask_user_timeout_until_finished_seconds` | int | `300` | yes | Until Finished: seconds to wait for your answer to a question before the run goes on alone. |
| `automap_excluded` | list | `[]` | - |  |
| `automations_enabled` | bool | `True` | - | engine-owned scheduled runs (UI tab "Automations"). False is the kill switch; jobs live in automations.json, not here. |
| `browser_internet_enabled` | bool | `False` | yes | The browser tool may open pages on the internet. Off = only local dev servers and files of the workspace. |
| `chat_autosave_enabled` | bool | `True` | yes | UI-side only: gates the browser's chat autosave - it flushes the chat json before /stream and after edits. The engine never reads it, and that is intentional: persistence is a client decision. Listed here so the checkbox is discoverable and round-trips through… |
| `chat_rewind_enabled` | bool | `False` | yes | Go back to before one of your messages: the chat is cut there and the files that the later runs changed can be put back. Keeps a copy of each changed file next to the chat. |
| `constraint_mode` | bool | `True` | yes | Pipeline: later passes only fix what the critic found instead of rewriting the answer. |
| `ctx_overrides` | object | `{...}` | yes | Context size in tokens per role or model. The agent cards write the role values. |
| `debug_api_enabled` | bool | `False` | yes | /debug/tasks returns asyncio task stacks with file paths, /debug/models registry and filesystem internals, /thinking/debug and /budget/debug expose internals - all on an unauthenticated loopback API. Off by default; the router is not even mounted… |
| `debug_dump_request` | bool | `False` | yes | Request instrumentation. Off by default; when set, every model request is written to logs/telemetry/dump_<role>_<chatid>_<ts>.json exactly as sent (core/telemetry.py, role "planner" or "coder"). The key is listed here so the switch is discoverable and… |
| `default_keep_alive` | str | `10m` | yes | How long an unused model stays loaded (10m, 300 for seconds; a negative number = never unload). |
| `default_unprofiled_sampling` | object | `{...}` | yes | Default sampling parameters for unprofiled GGUF models. |
| `desktop_notifications` | bool | `True` | yes | Windows toasts for run start/end and approval cards. |
| `dflash_draft_p_min` | float | `0.4` | yes | Minimum draft token acceptance probability for DFlash. |
| `direct_tools_enabled` | bool | `True` | yes | Let the Chat model use tools. Which ones is set by the tools tier. |
| `direct_tools_max_rounds` | int | `12` | yes | Most tool rounds for one Chat answer. |
| `direct_tools_tier` | str | `readonly` | yes | off \| readonly \| research \| python \| mcp \| full |
| `direct_workspace_mode` | str | `temp` | yes | temp \| workspace \| unlocked |
| `disable_thinking_in_planner` | bool | `False` | yes | Planner does not think unless Planner Thinking is on. |
| `document_max_chars` | int | `120000` | yes | PDF/text extraction limits (engine /documents/extract). The gateway sends bytes, the engine answers text or a DOC_* code. |
| `document_max_pages` | int | `40` | yes | Most pages read from an uploaded document. |
| `duo_action_approval_enabled` | bool | `False` | yes | When on, pauses before mutating/exec tools (run_bash, run_python, install_package, start_background, run_tests, write_file, edit_file, apply_patch, write_file_append, undo_last, browser, lsp_rename, lsp_format, git_commit, dynamic MCP tools). Approve once, remember per exact… |
| `duo_action_approval_timeout_s` | int | `0` | yes | Auto-DENY an unanswered approval card after N seconds (0 = off, attended runs wait as before). With N > 0 and nobody at the desk the gated call is DENIED once - the gate wait ends… |
| `duo_agentic_mode` | bool | `True` | yes | The agentic coder (one model, solo in VRAM) is the default; the Critic-Duo is one click away and costs a second model. |
| `duo_agentic_thinking` | bool | `False` | yes | Let the planner think before it writes the plan. |
| `duo_auto_test_max_per_run` | int | `2` | yes | Most automatic test runs per Code run. |
| `duo_auto_test_on_edit` | bool | `False` | yes | After a successful edit/write/apply_patch, run the testmap-mapped tests of that file in the SAME tool turn and append an [AUTO-TEST] note to the result. Default OFF (opt-in): nothing runs unless enabled. Bounds: mapped test files only… |
| `duo_auto_test_timeout` | int | `60` | yes | Time limit in seconds for one automatic test run (10 to 180). |
| `duo_caps` | object | `{}` | - |  |
| `duo_chunking` | bool | `False` | yes | Stays a working opt-in, but a fresh install runs one coder pass (the planner subtasks are skipped with an honest status) instead of silently chunking. |
| `duo_coder_after_run` | str | `evict` | yes | Evict (default) = release the coder slot at run end so VRAM is freed unless the user explicitly sets "keep" in Configs. |
| `duo_coder_always_vision` | bool | `False` | yes | Preload --mmproj on the coder slot even on text-only tasks so mid-run image steers skip a reload (costs projector VRAM; ignored if Coder off). |
| `duo_coder_ctx_agentic` | null | `None` | yes | Coder context in tokens for agentic runs. Empty = automatic. |
| `duo_coder_ctx_normal` | null | `None` | yes | Coder context in tokens for Critic-Duo. Empty = automatic. |
| `duo_coder_explore_chars` | int | `0` | yes | Characters of explorer notes the coder receives (0 = from the context size). |
| `duo_coder_fallback_model` | str | `` | yes | Model to use when the planner's model cannot be loaded. Empty = pick an installed one. |
| `duo_coder_images_off` | bool | `False` | yes | Explicit toggle: hard "the coder takes NO images" — plan says none for the coder, the coder slot never loads the projector, and image-carrying steers to the coder are dropped. Saves the mmproj VRAM even when an image arrives in the run. |
| `duo_coder_model` | str | `` | yes | Automatic/override keys that DEFAULT_SETTINGS now exposes explicitly (previously only implicit read fallbacks in the consumers). |
| `duo_coder_tool_thinking` | bool | `False` | yes | Let the coder think before every tool call. |
| `duo_coder_tool_thinking_auto_mode` | str | `off` | yes | When the coder thinks before a tool call: off, on_fail (after a failed call) or always. |
| `duo_coder_tool_tier` | str | `core` | yes | Default "core" (read/edit/apply_patch/write/run/tests/ lsp_diagnostics + optional subagent) instead of "full" (adds git, web, MCP, browser and the other LSP tools). Full is opt-in. |
| `duo_coder_ttl_seconds` | int | `0` | yes | 0 = auto (420s), >0 = Override |
| `duo_coding_mode` | bool | `True` | yes | Treat Code runs as coding tasks (files, tests). Off = the critic judges general answers. |
| `duo_compress_llm_timeout_s` | int | `180` | yes | Longest wait in seconds for the summary before a simple built-in one is used. |
| `duo_compress_local_only` | bool | `False` | yes | Skip the model summary and always use the fast built-in one. |
| `duo_compress_mode` | str | `auto` | yes | Context compression strategy ("auto", "mask_only", "partial", or "full"). |
| `duo_compress_model` | str | `auto` | yes | Model that writes the summary. auto = a light model when it fits, else the coder's model. |
| `duo_compress_overflow_reserve` | int | `1024` | yes | Tokens kept free for the answer when the compression point is calculated. |
| `duo_compress_tail_tool_max_chars` | int | `8000` | yes | Chars kept from a tool output when a compression has no room for all of it. |
| `duo_compress_threshold` | int | `0` | yes | Tokens at which the coder's history is compressed (0 = automatic, from the context size). |
| `duo_concise_write_thinking` | bool | `False` | yes | Opt-in concise-thinking hint for file writes: tells reasoning models not to draft full file contents inside <think> before calling write_file, edit_file, or apply_patch. Off by default; live toggle in Advanced Settings -> Agentic. |
| `duo_context_budget_chars` | int | `8000` | yes | Upper char cap for the tiny-workspace pre-seed block (core/duo_helpers.build_preseed_context). The effective cap is min(this, ctx_tokens/4, floor 2000); 8000 keeps the old behavior. |
| `duo_critic_ctx` | null | `None` | yes | Critic context in tokens. Empty = same as the Critic-Duo coder. |
| `duo_critic_model` | str | `` | yes | Critic model in Critic-Duo. Empty = the coder's model. |
| `duo_critic_tools` | bool | `False` | yes | Let the critic read files with tools instead of judging from the text alone. |
| `duo_deep_retrieval` | bool | `True` | yes | When the tiny-workspace pre-seed produces nothing, the repo index (context/repo_index.py, BOUNDED walk: hidden/heavy dirs pruned, depth + file caps) ranks nested repo files against the task text and the coder's first message gets a compact hint… |
| `duo_deep_retrieval_max_chars` | int | `3000` | yes | Upper char cap for the hint block; ranked hints that do not fit are dropped (never truncated mid-line). |
| `duo_deep_retrieval_max_files` | int | `5` | yes | How many ranked files may appear in the hint block (clamped 1..32). |
| `duo_destructive_gate_timeout_s` | int | `0` | yes | A destructive gate card (rm -rf, git restore/checkout --, force-push, ...) used to wait the full pause_timeout_s (600 s). When nobody answered the card, the run sat idle for 10 minutes before failing closed. This is an… |
| `duo_error_rollup` | bool | `True` | yes | Deterministic dedup of repeating test/compile failures in the fix-loop (core/error_rollup.py). First failure full, repeats rendered as PERSISTS/FIXED/REOPENED. Runtime state per run. |
| `duo_evict_on_pause` | bool | `False` | yes | While a run waits for an ask_user answer the coder sits in VRAM untouched. On a small card that blocks every other model load; this releases it until the run resumes. Off by default - the reload costs a few seconds. Approval cards keep the model… |
| `duo_evict_planner_on_coder` | bool | `True` | yes | Unload the planner when the coder phase starts and the models differ (frees VRAM for coder ctx; costs one reload when switching back). |
| `duo_git_autocommit` | bool | `False` | yes | Commit the changed files after a Code run. |
| `duo_git_checkpoints` | bool | `False` | yes | Safety snapshots that the Git panel can restore. Not commits: they do not show in the git history and are never pushed (refs/hivemind/checkpoints/). |
| `duo_image_mode` | null | `None` | yes | Duo image plan: how the agentic duo run handles attached images. None = derived (active vision_model.json -> "preprocess", else "direct"); explicit "direct"/"preprocess" wins. duo_image_to_planner/_coder are the per-role switches for… |
| `duo_image_to_coder` | bool | `False` | yes | Give attached images directly to the coder. |
| `duo_image_to_planner` | bool | `False` | yes | Give attached images directly to the planner. |
| `duo_index_max_depth` | int | `6` | yes | max directory levels below the root |
| `duo_index_max_files` | int | `2000` | yes | hard file cap for the index walk |
| `duo_install_max_calls` | int | `3` | yes | Most package installs per run. |
| `duo_llm_slow_timeout_s` | int | `300` | yes | Longest wait in seconds for model output in Chat, critic and vision calls. |
| `duo_mask_before_compress` | bool | `True` | yes | Deterministic observation masking (stale tool outputs -> recall markers) runs before the LLM summary and can resolve the threshold crossing without it — no LLM call, no slot evict. |
| `duo_max_compressions` | int | `80` | yes | Most compressions per run. |
| `duo_max_tool_errors` | int | `12` | yes | Tool-error hard-stop cap for agentic runs. Successful non-write calls decay the counter by 1, successful writes reset it to 0 — only a no-progress run (this many fails with nothing succeeded in between) is stopped. |
| `duo_max_tool_rounds` | int | `64` | yes | Tool rounds of a run when Until Finished is off (the balanced profile uses 70 % of it). |
| `duo_max_tool_rounds_runtime_cap` | int | `300` | yes | Upper limit for tool rounds of a run when Until Finished is off. |
| `duo_noop_hint_enabled` | bool | `True` | yes | NO-OP hint: injects a read_file nudge after 2x ineffective edits on the same path (Python run-state, compression-proof). |
| `duo_pair` | str | `focused` | yes | UI state only: remembers the Duo "pair" selector position. The same request also sets agents.duo_coder.model, which IS what the engine reads. |
| `duo_parallel_preexplore` | bool | `False` | yes | Run several explorers at once. Needs VRAM for each of them. |
| `duo_partial_compression` | bool | `False` | yes | Compress only the older part of the history and keep the recent messages unchanged (more prompt cache reuse, less space freed). |
| `duo_partition_max_files` | int | `30` | yes | Most files one explorer is given. |
| `duo_pass_explore_files` | str | `touched` | yes | Explorer file contents the coder receives: all, touched (files the plan changes) or none. |
| `duo_peer_ratings_agentic` | bool | `False` | yes | Let models rate each other after agentic runs too, not only after Critic-Duo. |
| `duo_pin_static_map` | bool | `True` | yes | Put "## Static Repo-Map" into the system message (byte-stable = cache-stable across compressions). Deltas/TODO consolidation see core/repomap_pin.py. Baseline: post-compress cached was ~6905/7137 (system+tools) and… |
| `duo_plan_approval` | bool | `False` | yes | Show the plan and wait for the user's go before the coder starts. An answer with a correction makes a new plan. |
| `duo_planner_ctx_cap` | null | `None` | yes | Upper limit in tokens for the planner's context. Empty = no limit of its own. |
| `duo_planner_ctx_target` | null | `None` | yes | Planner context in tokens when it does not share the coder's. Empty = automatic. |
| `duo_planner_default_thinking` | bool | `True` | yes | Planner thinks by default when Planner Thinking was never set. |
| `duo_planner_enabled` | bool | `True` | yes | Planner on/off for the request path (server.py reads this key). DEFAULT-PLANNER: plan first. The planner shares the coder context (duo_planner_use_coder_ctx), so this costs no second model load. |
| `duo_planner_ensure_load_timeout_s` | int | `300` | yes | Longest wait in seconds until the planner model is loaded. |
| `duo_planner_max_steps` | int | `0` | yes | Most steps in a plan (0 = the planner decides). |
| `duo_planner_max_tokens` | int | `8000` | yes | PLANNER-OUTPUT-BUDGET (0.99.2, user decision): visible task budget |
| `duo_planner_model` | null | `None` | yes | Own model for the planner. Empty = the coder's model. |
| `duo_planner_thinking_budget` | int | `8000` | yes | Thinking budget of the planner. 4k was too tight for complex plans. |
| `duo_planner_thinking_timeout_s` | int | `600` | yes | Time limit in seconds for a plan with thinking. |
| `duo_planner_ttl_seconds` | int | `0` | yes | 0 = auto (450s), >0 = Override |
| `duo_planner_use_coder_ctx` | bool | `True` | yes | Planner shares the coder's model and context, so no second model is loaded. |
| `duo_planner_use_exec_model` | bool | `True` | yes | Planner runs on the model that executes the plan. The two planner model settings below win over it. |
| `duo_pre_explore` | bool | `False` | yes | Let explorer models read the project before the planner starts. |
| `duo_pre_explore_ctx` | int | `4096` | yes | Context size in tokens of an explorer. |
| `duo_pre_explore_ctx_char_ratio` | float | `3.0` | yes | Characters counted per token when explorer input is cut to size (1.8 to 8). |
| `duo_pre_explore_llm_timeout_s` | int | `600` | yes | Longest wait in seconds for one explorer answer. |
| `duo_pre_explore_max_files_est` | int | `15` | yes | File count assumed when the exploration time limit is estimated. |
| `duo_pre_explore_max_tools` | int | `20` | yes | Most tool calls per explorer. |
| `duo_pre_explore_timeout_per_file_s` | int | `20` | yes | Seconds added to the exploration time limit per file. |
| `duo_pre_explore_timeout_seconds` | int | `600` | yes | Time limit in seconds for the whole exploration; large projects get more. |
| `duo_pre_explore_tokens` | int | `700` | yes | Most output tokens of one explorer answer. |
| `duo_profile_quality_model` | str | `` | yes | Model behind the Quality entry of the Critic-Duo model pair. |
| `duo_profile_speed_model` | str | `` | yes | Model behind the Speed entry of the Critic-Duo model pair. |
| `duo_pyright_path` | str | `` | yes | Full path of pyright when HiveMind does not find it by itself. |
| `duo_read_timeout` | int | `390` | yes | Longest wait in seconds for the next piece of model output during coder tool rounds. |
| `duo_repo_memory_enabled` | bool | `True` | yes | Show the coder notes from earlier runs in the same project. |
| `duo_rounds_balanced_cap` | int | `3` | yes | Most coder and critic rounds in Critic-Duo with the balanced profile. |
| `duo_run_bash_build_timeout_s` | int | `600` | yes | Time limit in seconds for build and install commands in run_bash. |
| `duo_run_timeout_critical_seconds` | int | `900` | yes | Time limit in seconds of a run with the critical profile. |
| `duo_run_timeout_seconds` | int | `420` | yes | Time limit in seconds of a Code run when Until Finished is off. |
| `duo_runtime_profile` | str | `balanced` | - |  |
| `duo_selective_tests` | bool | `True` | yes | run_tests scopes pytest/npm to the testmap-mapped tests of this run's written files; [] falls back to the full suite. Explicit paths/targets win; set false to always run all. |
| `duo_soft_planner_wall_timeout_s` | int | `300` | yes | Time limit in seconds for a plan without thinking. |
| `duo_static_map_chars` | int | `0` | yes | 0 = tier-derived (rich: 8000); >0 = explicit static repo-map char budget |
| `duo_symbol_ref_enabled` | bool | `True` | yes | Show the coder where the functions it will touch are used. |
| `duo_symbol_ref_max_items` | int | `120` | yes | Most symbols searched for these hints (40 to 400). |
| `duo_symbol_ref_top_k` | int | `2` | yes | How many of these hints (1 to 4). |
| `duo_test_feedback` | bool | `False` | yes | Old switch for both test settings. Only used when the two below are missing. |
| `duo_test_feedback_chunk` | bool | `False` | yes | per-chunk tests require chunking. With duo_chunking=false the value is forced off on settings load, POST and preset apply, and the coder gates on it - a saved/preset true used to keep running the chunk auto-test while the UI showed the toggle… |
| `duo_test_feedback_final` | bool | `True` | yes | The final auto-test is on by default |
| `duo_thinking_per_chunk` | bool | `False` | yes | Think again before each step when the plan runs in chunks. |
| `duo_tool_autopromote_max_rounds` | int | `4` | yes | Tool rounds a run may add by itself when the coder is still making progress (0 = none). |
| `duo_tool_output_ttl` | int | `3` | yes | How many rounds an old tool output stays in full before it may be shortened. |
| `duo_tool_rounds` | int | `50` | yes | Agentic tool rounds per chunk. 50: a fresh install must be able to write files; 0 silently disabled the whole tool loop and chunking then produced text-only "implementations". |
| `duo_tool_sandbox` | bool | `True` | yes | Sandbox subprocesses (run_bash/run_python/background) via Windows Job Objects (KILL_ON_JOB_CLOSE). |
| `duo_tool_sandbox_max_cpu_s` | int | `0` | yes | POSIX only (Linux/macOS): RLIMIT_CPU seconds per tool child. 0 = unset. |
| `duo_tool_sandbox_max_mem_mb` | int | `4096` | yes | Job resource limits (0 = unlimited) for run_bash/run_python/background. |
| `duo_tool_sandbox_max_procs` | int | `64` | yes | Most processes one command may start (0 = no limit). |
| `duo_tool_sandbox_posix_rlimits` | bool | `False` | yes | POSIX only: opt-in enforcement of RLIMIT_AS/RLIMIT_NPROC (off by default). |
| `duo_tool_thinking_budget_cap` | int | `0` | yes | Upper bound for the per-round thinking budget in agentic tool rounds (only has an effect when tool thinking is on via duo_coder_tool_thinking / the reactive auto mode). 0 = no cap (model default). On a 35B-A3B at ~14-20 tok/s every <think> block before… |
| `duo_tree_scout_enabled` | bool | `True` | yes | Give the explorers a listing of the project tree. |
| `duo_tree_scout_max_depth` | int | `4` | yes | Folder levels in that listing. |
| `duo_tree_scout_max_files` | int | `200` | yes | Files in that listing. |
| `duo_ubatch` | int | `512` | yes | Prompt-processing chunk size (llama.cpp --ubatch-size). Larger values (512/1024) speed up prefill substantially for MoE models with CPU expert offloading (fewer RAM-streaming passes over the expert weights), at the cost of a larger VRAM compute buffer. Test lever for slow… |
| `duo_ubatch_moe` | int | `0` | yes | MoE UBATCH RAISE: 0 = the model profile decides ("ubatch" key, MoE models only — e.g. the 35B-A3B profile ships 512 for the measured +24..55% prefill); a value > 0 forces this ubatch for every MoE model; a negative value vetoes any raise and keeps duo_ubatch everywhere. A raise… |
| `duo_until_finished_cap` | int | `999999` | yes | Most tool rounds of an Until Finished run. |
| `duo_until_finished_max_hours` | int | `24` | yes | until-finished runs are meant to work for hours - the operator can always kill a run (/stop, the Stop button, the phone). The wall clock is therefore generous by default (24 h) and only there so a wedged model cannot hold the machine forever;… |
| `duo_use_pipeline` | bool | `False` | yes | Run the Pipeline agents before the coder in Critic-Duo. |
| `duo_websearch_enabled` | bool | `False` | yes | Web search tools in Chat and Code. |
| `duo_websearch_max_calls` | int | `20` | yes | Most web searches per run. |
| `duo_websearch_timeout_seconds` | int | `20` | yes | Time limit in seconds for one web search (5 to 60). |
| `duo_wedge_handoff_enabled` | bool | `True` | yes | When the coder fails the same edit on one file repeatedly (streak threshold, or identical call twice within a streak), delegates that edit to a fresh-context fix agent (same model weights, clean window). Default ON (includes run_bash wedges; see EDIT_FAMILY_TOOLS). |
| `duo_wedge_handoff_max_per_run` | int | `2` | yes | How often the fix agent may step in per run. |
| `duo_wedge_handoff_max_rounds` | int | `10` | yes | Tool rounds of the fix agent. |
| `duo_wedge_handoff_max_tokens` | int | `1200` | yes | Output limit of the fix agent per round. |
| `duo_wedge_handoff_model` | str | `` | yes | empty = coder model (fresh context, same weights) |
| `duo_wedge_handoff_streak_threshold` | int | `4` | yes | Failed edits on one file in a row before the fix agent takes over. |
| `duo_wedge_handoff_timeout_s` | int | `900` | yes | Time limit in seconds for the fix agent. |
| `duo_worker_slots` | int | `2` | - |  |
| `duo_write_chars_per_token` | float | `2.5` | yes | truncated at the output-token limit (finish_reason=length -> DROPPED -> loop), coupled to the token budget: max_chars ~ budget_tokens * factor - overhead. Step; cap 3.3 (documented measured value). |
| `duo_write_guard_enabled` | bool | `True` | yes | WRITE-GUARD duo_full: blocks write_file on existing files never seen in this run (rollback lever like duo_error_rollup / duo_pin_static_map). False = old behavior (blind write_file allowed). |
| `duplex_enabled` | bool | `False` | yes | The microphone button holds a conversation in the Auto and Chat modes. |
| `duplex_model` | str | `` | yes | The engine for it, a model whose profile says "realtime": true. |
| `exploration_agent` | object | `{...}` | yes | Models that read the project before planning, one entry per explorer. |
| `git_auto_push` | bool | `False` | yes | Push after every automatic commit. |
| `git_commit_prefix` | str | `hivemind:` | yes | Text in front of automatic commit messages. |
| `git_default_branch` | str | `main` | yes | Branch name for new repositories. |
| `git_email` | str | `` | yes | Email address for commits. |
| `git_model_push_policy` | str | `ask` | yes | Whether the model may push (git_push) and create GitHub repos (git_repo create). "ask" asks you each time, also with action approval off (default); "auto" lets it without asking; "off" never. |
| `git_repo_url` | str | `` | yes | Remote repository to push to. |
| `git_token` | str | `` | yes |  |
| `git_tools_enabled` | str | `auto` | yes | git_status/git_commit require configured git credentials (repo_url / username / email / token) AND not being toggled off ("false"). Without credentials they remain effectively off. |
| `git_username` | str | `` | yes | Name for commits, and the GitHub account for pushes. |
| `gpu_backend` | str | `` | yes | llama.cpp build to use: vulkan, cuda, rocm or cpu. Empty = detect. update_llama saves the build it installed. |
| `history_anchor_agentic` | bool | `True` | yes | Always keep the first prompt of the chat in a Code run's history. |
| `history_anchor_direct` | bool | `True` | yes | Always keep the first prompt of the chat in a Chat run's history. |
| `history_reinject_pct_agentic` | str | `auto` | yes | Chat history a Code run sees: off, auto (10 %) or a share of the coder's context in percent. |
| `history_reinject_pct_direct` | str | `auto` | yes | Chat history a run sees again: "off", "auto" or a share in percent of the running model's context (direct model / coder). Auto = 35 % for direct, 10 % for agentic; the UI warns from 70 % / 30 %. The first prompt of the chat stays as an anchor, then the newest turns;… |
| `history_summarize_direct` | bool | `True` | yes | Direct mode: summarize the turns that no longer fit (direct model). |
| `image_desc_full_pipeline` | bool | `False` | yes | Give the image description to every Pipeline agent, not only the analyst. |
| `image_uploads_persistent` | bool | `False` | yes | False = uploads live only as base64 inside the run (nothing on disk); True = kept under <workspace>/.hive_uploads and referenced by path for Direct, Duo Coder, and Pipeline Analyst runs. |
| `intent_agent` | object | `{...}` | yes | Small model that detects what a message wants (tool, memory, SOUL) before the run. |
| `judge_keepalive_enabled` | bool | `False` | yes | Keep the judge model loaded between runs when it fits next to the others. |
| `judge_prefetch_before_complexity` | bool | `False` | yes | Warms the judge model before the routing decision - pure latency win on a big card, an eviction risk on a small one. Opt-in. |
| `keep_awake_during_run` | bool | `True` | yes | Keep the PC from going to sleep while a run is active. |
| `learning_preset_mode` | bool | `False` | yes | Use the learned SOUL text instead of the normal one. |
| `llama_cache_ram_mib` | int | `1024` | yes | System RAM in MiB for llama.cpp's prompt cache per model (0 = off). |
| `llama_cache_reuse` | int | `256` | yes | 0 = off, 256 = llama.cpp recommendation. |
| `llama_ctx_checkpoints` | int | `4` | yes | llama.cpp keeps context checkpoints and a host-side prompt cache per slot, and both grow with how much a slot has processed. A long run got slower the longer it ran. 0 disables. |
| `llama_extra_args` | str | `` | yes | Extra CLI flags appended to llama-server launches. |
| `llama_fit` | bool | `True` | yes | Default ON - llama.cpp --fit sizes unset args (layers, ctx) to the free VRAM. Turn it OFF when you set your own MoE distribution (moe_cpu_experts) or a fixed --n-gpu-layers. Target is the per-device margin in MiB (0 = llama default). |
| `llama_fit_target_mib` | int | `0` | yes | Free VRAM in MiB that llama.cpp auto-fit leaves on the card (0 = llama.cpp default). |
| `llama_gpu_device` | int | `0` | yes | GPU device index passed to llama-server (--device). |
| `llama_gpu_layers_auto` | bool | `False` | yes | Auto-fit: omit --n-gpu-layers so llama.cpp fits the layers to the free VRAM itself — it refuses while the flag pins 99. Default keeps the explicit full-offload behavior. |
| `llama_kv_cache_type` | str | `q4_0` | yes | Global KV cache quantization type ("q4_0", "q8_0", or "f16"). |
| `llama_max_slots` | int | `3` | yes | Max concurrent llama-server slots. |
| `llama_mlock` | bool | `True` | yes | Lock model memory in RAM so Windows or Linux cannot swap it out. |
| `llama_mlock_skip_large_moe` | bool | `True` | yes | llama_mlock=True forces --load-mode mmap+mlock, which on large MoE GGUFs (>12 GB, experts streamed from RAM) measures up to 4.7x slower decode than load-mode none (llama-bench tg128 on the 35B-A3B: 2.92 t/s mmap+mlock vs 13.77 t/s none) because the locked… |
| `llama_update_channel` | str | `latest` | yes | llama.cpp binary update channel ("latest" or "pinned"). |
| `llama_vk_disable_host_visible_vidmem` | bool | `True` | yes | On Windows Vulkan (AMD/Intel/Nvidia dGPUs with ReBAR), ggml-vulkan prefers HOST_VISIBLE\|DEVICE_LOCAL heaps that WDDM can silently demote into shared system RAM under GPU commit pressure (measured 15-21x decode drops on RX 6600). Pinning… |
| `lsp_auto_diagnostics` | bool | `True` | yes | Attach a compact diagnostics block to a successful write/edit. A warm server is used directly; a cold one is started in the background (lsp_auto_warm_on_write) and the write waits at most 3 s for it. Failures are silent - a broken/missing server never fails a write. |
| `lsp_auto_warm_on_write` | bool | `True` | yes | Start the language server in the background on the first edit, so diagnostics are ready sooner. |
| `lsp_client_timeout_s` | int | `30` | yes | Per-request timeout in seconds for one LSP request; also caps the initialize handshake. A hung server is killed and lazily restarted on the next call. |
| `lsp_diagnostics_wait_s` | float | `5.0` | yes | How long lsp_diagnostics waits for the server's diagnostics publication after open/change before returning what it has. |
| `lsp_enabled` | bool | `True` | yes | lsp_enabled is the ONLY switch - there are deliberately no per-language on/off flags. True = the lsp_* tools exist; a language server process still starts LAZILY on the first tool call, never at boot. A language without a found server command answers LSP_UNAVAILABLE (with an… |
| `lsp_forward_workspace_settings` | bool | `False` | yes | Repo .vscode/settings.json can select the command a server runs; forward it only in trusted workspaces. |
| `lsp_idle_timeout_s` | int | `600` | yes | Close a language server after this many idle seconds (0 = off). The next lsp_* call restarts it lazily; keeps commit/RAM down in long sessions where a server is used once and never again. |
| `lsp_max_diagnostics` | int | `50` | yes | Output caps for the lsp_* tools (results per call). |
| `lsp_max_results` | int | `50` | yes | cap for locations/symbols/actions lists |
| `lsp_servers` | object | `{}` | yes | Optional command override per language id, read by the LSP client: {"python": "pyright-langserver --stdio", "rust": ["rust-analyzer"]} A configured command REPLACES the default candidates for that language and must resolve (otherwise the language reports as missing - no silent… |
| `max_iterations` | int | `2` | yes | Refiner and critic passes in Pipeline, coder and critic rounds in Critic-Duo. |
| `mcp_client_enabled` | bool | `False` | yes | MCP client (beta): connect external MCP servers over stdio or HTTP. Off by default; phone runs stay gated by telegram_phone_restricted. |
| `mcp_client_max_calls_per_run` | int | `40` | yes | Most MCP tool calls per run. |
| `mcp_client_timeout_s` | int | `30` | yes | Time limit in seconds for one MCP tool call. |
| `mcp_server_budgets` | object | `{}` | yes | Per-server MCP client call budgets: {"server-name": max calls per rolling hour}. Absent/0 = unlimited (previous behavior). |
| `mcp_servers` | list | `[]` | yes | {"name": "...", "command": "npx", "args": ["-y", "@playwright/mcp@latest"]} (stdio) {"name": "...", "url": "http://localhost:9000/mcp"} (streamable HTTP) as additional tools. External MCP servers (client direction): every entry is a stdio or… |
| `mem_watch_enabled` | bool | `True` | yes | [MEM] commit-charge snapshots at startup/load/evict/run-end. |
| `mode` | str | `chat` | yes | chat, auto, pipeline or code_duo. "simple" is the old name of chat. |
| `model_capability_overrides` | object | `{}` | yes | Per model: correct what HiveMind assumes about tools, thinking or vision. |
| `models_dir` | str | `` | - |  |
| `moe_cache_mib` | int | `0` | yes | opt-in llama.cpp --moe-cache-mib. Keeps hot MoE experts in VRAM (decode only, small batches). 0 = off. Vulkan builds can crash at load (#30697); the loader retries once without the flag. |
| `moe_cpu_experts` | object | `{}` | yes | Per model: how many expert layers of a MoE model stay in system RAM. Empty = the model profile decides. |
| `mtp_draft_n_max` | int | `2` | yes | Maximum speculative draft tokens per step for MTP models. |
| `mtp_draft_p_min` | float | `0.0` | yes | Minimum draft token acceptance probability for MTP (0.0-0.95). |
| `pin_direct_after_response` | bool | `False` | yes | Keep the Chat model loaded after an answer, so the next message starts faster. |
| `pipeline_vision_direct` | bool | `False` | yes | Feed images directly to multimodal pipeline agents? |
| `pipeline_vision_roles` | object | `{}` | yes | Per-role direct-image flags, e.g. {"analyst": true}. |
| `pipeline_websearch_enabled` | bool | `True` | yes | Web search in Pipeline runs. |
| `plan_tracker_classifier` | str | `heuristic` | - |  |
| `planner_reasoning_effort` | str | `auto` | yes | Independent sidebar reasoning effort for the Code Duo Planner ("auto" follows Planner Thinking + planner model default). |
| `prefetch_agent_avgs` | object | `{}` | - |  |
| `prefetch_lead_seconds` | float | `8.0` | yes | How many seconds before an agent is due its model starts loading. |
| `preload_workers_after_run` | bool | `False` | yes | Load the explorer models again after a run, ready for the next one. |
| `read_guard_enabled` | bool | `True` | yes | Skip reading a file again that has not changed since the model last read it. |
| `reasoning_effort` | str | `auto` | yes | template-driven composer reasoning effort / thinking toggle ("auto" inherits per-agent sidebar/card settings + model profile defaults; independent of Think-Budget sliders). A number between 0 and 1 such as "0.85" works as well. |
| `routing_decider` | str | `auto` | yes | Two independent deciders, each switchable: The LLM judge costs a model load into VRAM (60 s + eviction) and returns text that has to be parsed. The decider is an encoder (GLiNER2.5, CPU, ~0.5-1.2 s, no VRAM) and is optional (pip install… |
| `routing_decider_model` | str | `fastino/GLiNER2.5-Decide` | yes | Decider model: a Hugging Face name or a local folder. |
| `routing_decider_threshold` | float | `0.55` | yes | Below this confidence the decision is marked uncertain (and goes to the judge when active). Calibrated on the multi-label action labels: hits were 0.49-0.92 (median 0.72) - 0.85 would have escalated almost everything. |
| `routing_judge` | str | `on` | yes | Judge model that routes Auto messages the rules and the decider leave open: off, shadow (log only) or on. |
| `routing_planner` | str | `auto` | yes | Who decides whether a run gets the planner? A planner that is switched off stays off. auto = decider when running, otherwise judge (avoids the GPU hit) decider \| judge = fixed always \| never = planner always / never |
| `run_bash_shell` | str | `auto` | yes | run_bash shell on Windows: "auto" = Git Bash when present (small models emit POSIX bash; powershell chokes on every line), else powershell. "bash"/"powershell" force one. |
| `safe_profile_matrix_file` | str | `model_configs/safe_profile_matrix.json` | - |  |
| `safe_profile_policy` | str | `default_8gb_v1` | - |  |
| `searxng_engines` | str | `` | yes | Leave empty: HiveMind lets SearXNG query its healthy enabled general engines (yahoo, duckduckgo web, google cse — bing/duckduckgo-api stay disabled). Legacy "bing,duckduckgo" pins are auto-cleared on load. |
| `searxng_host` | str | `http://localhost:8888` | yes | Address of your SearXNG server for web search. |
| `searxng_language` | str | `en` | yes | Keep "en" by default so technical/developer searches stay in English regardless of host IP geolocation (multilingual engines like yahoo and duckduckgo web still return native results when querying in German). |
| `server_port` | int | `8001` | - |  |
| `session_compress_threshold` | int | `20` | yes | Number of chat messages after which older ones are summarized. |
| `session_history_budget_tokens` | int | `0` | yes | Fixed token budget for the direct-mode chat history; 0 (default) uses history_reinject_pct_direct instead. |
| `skills_foreign_on` | list | `[]` | yes | Skills of other agents (.agents/skills, .claude/skills) that are on: the paths of their SKILL.md. Set by the switches in the Skills list. |
| `skills_model` | str | `` | yes | Model that writes notes and skills: empty = same/loaded model (default), "coder" = the coder model, or a model name. |
| `skills_model_select` | bool | `False` | yes | The model sees name and description of every skill that is on and reads the one it needs (Code, and Direct with file tools). |
| `skills_thinking` | str | `off` | yes | Thinking for insight extraction, skill distillation and Write skill: off (default, fast JSON), low, medium, high. |
| `smart_preload_enabled` | bool | `False` | yes | OFF by default: prefetch/keep-warm loads the NEXT agent's model while the current one works - great on a big card, but on a tight VRAM budget it can evict the model that is actually answering. Opt in when the card has room. |
| `smart_preload_keep_alive` | str | `10m` | yes | How long models stay loaded after a Code or Pipeline run releases them. |
| `soul_evolve_agent` | object | `{...}` | yes | Model that rewrites the SOUL text from what was learned. |
| `soul_skill_distillation` | bool | `False` | yes | After a Code run the model keeps a short list of notes about the project (12 at most): what cost time or would trip the next coder. |
| `soul_skill_writing` | bool | `False` | yes | Turn a lesson that came up in three runs into a skill file in the project's .hivemind/skills/ (off until enabled). Keeps notes as well. |
| `spec_decode_mode` | str | `auto` | yes | Speculative decoding mode ("auto" or "off"). |
| `startup_preload_enabled` | bool | `False` | yes | Load the planner model when HiveMind starts. Needs an own planner model. |
| `stt_custom_model` | str | `` | yes | Model name sent to the custom speech-to-text server. Empty = whisper-1. |
| `stt_custom_url` | str | `` | yes | Optional custom OpenAI-compatible STT HTTP server (when stt_model == "custom_http"). |
| `stt_direct_audio` | bool | `False` | yes | Send recorded mic WAV directly as input_audio to an audio-capable chat model instead of running a separate STT transcription step first. |
| `stt_enabled` | bool | `False` | yes | English only: one CLI call per request, tier chosen by RAM unless set. |
| `stt_language` | str | `en` | yes | English only |
| `stt_log_transcripts` | bool | `False` | yes | Write recognized text to the log. Off keeps it private. |
| `stt_max_seconds` | int | `300` | yes | Longest recording in seconds. |
| `stt_model` | str | `` | yes | "" = RAM default (parakeet q4_k >= 8 GB) |
| `stt_preload` | bool | `False` | yes | warm whisper-server (whisper models only) |
| `stt_threads` | int | `0` | yes | 0 = min(4, cpu//2) |
| `stt_timeout_s` | int | `120` | yes | Time limit in seconds for one transcription. |
| `stt_translate` | bool | `False` | yes | whisper --translate (English target; whisper tiers only) |
| `subagent_lite_cooldown_s` | int | `60` | yes | Pause in seconds after the helper agent could not start. |
| `subagent_lite_ctx_default` | int | `8192` | yes | Context in tokens of the helper agent. |
| `subagent_lite_enabled` | bool | `False` | yes | serial, default off so fresh installs do not spawn extra delegate loads unless enabled. |
| `subagent_lite_max_tokens` | int | `700` | yes | Most output tokens per helper agent answer. |
| `subagent_lite_max_tools` | int | `12` | yes | Most tool calls of the helper agent. |
| `subagent_lite_min_free_ram_gb` | float | `5.0` | yes | Free system RAM in GB needed to start the helper agent. |
| `subagent_lite_model_ladder` | list | `[]` | yes | Ordered model ladder for subagent-lite ([] = auto-pick). |
| `subagent_lite_safety_margin_mib` | int | `256` | yes | Free VRAM in MiB that must remain when the helper agent's model loads. |
| `subagent_lite_timeout_s` | int | `120` | yes | Time limit in seconds for one helper agent answer. |
| `telegram_approval_mode` | str | `deny` | yes | Actions that need your OK in phone runs: deny, ask on the phone, or off (allow). |
| `telegram_image_in` | bool | `True` | yes | A photo sent to the bot becomes a run with the caption as prompt and the picture attached (engine /stream images). Needs a vision-capable model for the active route, or a configured vision agent that preprocesses the picture into text. |
| `telegram_mirror_enabled` | bool | `False` | yes | Gateway-owned keys (phone UI and /gate write them). telegram_gateway_enabled is deliberately NOT defaulted: the gateway treats "key absent" as "not configured, the toml master switch decides" and "key present and false" as a veto. A shipped False would shut down every toml-only… |
| `telegram_phone_restricted` | bool | `True` | yes | Limit phone runs to web search and text. |
| `telegram_progress_msgs` | bool | `True` | yes | Send progress messages to the phone during a run. |
| `telegram_result_mode` | str | `both` | yes | What a phone run sends back (1.4.2). "both" = text + voice note, "text" = text only, "voice" = only the model-generated answer as a voice note (the progress lines stay text). telegram_progress_msgs turns the info lines off entirely for a pure "results only" channel. |
| `telegram_voice_in` | bool | `False` | yes | Telegram gateway voice (per bot, opt-in). The gateway reads these from the engine, so the UI switches drive it; greying follows stt_enabled / tts_enabled (a voice note needs STT, a voice answer needs TTS). |
| `telegram_voice_out` | bool | `False` | yes | Send answers to the phone as voice notes too. Needs text-to-speech. |
| `total_vram_mib_override` | int | `0` | yes | Manual total GPU VRAM override in MiB (0 = auto-detect). |
| `tts_backend` | str | `pocket` | yes | TTS engine: "pocket", "woof", "audio_slot" (active audio-capable model slot), or "custom_http" (any OpenAI-compatible /v1/audio/speech server). |
| `tts_custom_model` | str | `` | yes | Model name sent to that server. Empty = tts-1. |
| `tts_custom_url` | str | `` | yes | Address of a custom OpenAI-compatible text-to-speech server. |
| `tts_custom_voice` | str | `` | yes | Voice name sent to that server. |
| `tts_enabled` | bool | `False` | yes | Opt-in like STT: nothing starts until tts_enabled is on. Default voice is anna (CC BY 4.0) at 1.08x; WSOLA applies speed factor. |
| `tts_idle_stop_s` | int | `900` | yes | Stop the voice engine after this many seconds without use. |
| `tts_normalize` | bool | `True` | yes | Server-side levelling of the sidecar output (measured -15.5 dBFS peak). |
| `tts_preload_run` | bool | `True` | yes | Warm the TTS engine when a run starts instead of when the first chunk is ready - the sidecar then needs ~1 s per sentence instead of a 12 s cold start. Useful for phone runs where nobody touched the PC. |
| `tts_read_agentic` | bool | `False` | yes | Read the plan and the answer of Code runs aloud. |
| `tts_read_ask` | bool | `False` | yes | Read questions from the model aloud. |
| `tts_read_direct` | bool | `False` | yes | Read-aloud (frontend): what the UI speaks on its own when TTS is on. Direct = the whole answer; agentic = the plan first, then the coder's answer; ask/gate read the interactive cards. All default off. |
| `tts_read_gate` | bool | `False` | yes | Read approval requests aloud. |
| `tts_speed` | float | `1.08` | yes | Speaking speed (1.0 = normal). |
| `tts_timeout_s` | int | `120` | yes | Time limit in seconds for one sentence. |
| `tts_voice` | str | `anna` | yes | Voice used for reading aloud. |
| `tts_volume` | float | `1.0` | yes | Browser playback level (0..1). The engine already normalises the WAV to -1.5 dBFS peak, so this is the user's "how loud do I want it here" knob. |
| `ui_low_vram_app_window` | bool | `False` | yes | Open HiveMind in a browser window that does not use the GPU. Frees about 300 to 500 MB of VRAM. |
| `ui_quickstart_done` | bool | `False` | yes | Quick Start was finished or skipped. Off = it opens again on the next page load. |
| `ui_thinking_blocks` | str | `auto` | yes | auto = open while the model thinks, closed when it is done |
| `until_finished` | bool | `True` | yes | ON by default: a coding run should finish the job instead of stopping at the round limit. Turn off for a quick answer. |
| `vision_agent_enabled` | bool | `False` | yes | Let a vision model describe images for models that cannot see them. |
| `vision_agent_mode` | str | `sequential` | yes | Pipeline: describe the image before the analyst (sequential) or at the same time (parallel, needs VRAM for both). |
| `vision_agent_model` | str | `` | yes | Vision agent model ("" = auto-pick smallest capable installed model). |
| `vision_mmproj_always` | bool | `False` | yes | MMPROJ ON TEXT-ONLY LOADS (default False = skip): the vision projector (--mmproj, ~0.8-1.3 GB VRAM) is attached only when the request actually carries images; a text-only load of a vision-capable model starts without it, and the first image request pays a one-time upgrade reload… |
| `vision_preprocess_load_timeout_seconds` | int | `120` | yes | Longest wait in seconds until the vision model is loaded. |
| `vision_preprocess_timeout_seconds` | int | `30` | yes | Time limit in seconds for describing images, at least the load limit below. |
| `vram_budget_gb` | float | `7.5` | yes | GPU memory HiveMind may use for models. About 0.5 GB below the card's total leaves room for the desktop. |
| `vram_preflight_gate` | bool | `True` | yes | VRAM pre-flight gate: when True (default), loads estimated not to fit are refused before llama-server starts (estimate can be wrong for foreign models - turning this OFF makes the engine attempt the load and halve ctx on real failures instead). |
| `vram_preflight_margin_mib` | int | `768` | yes | Safety headroom in MiB reserved by the VRAM pre-flight check. |
| `vram_refresh_interval_s` | int | `8` | yes | UI-side only: VRAM panel refresh interval (static/app.js). The engine never reads it; listed so the postSettings key is discoverable. |
| `websearch_auto_trigger` | bool | `True` | yes | Pipeline searches the web by itself when the question needs it. Off = only with /search. |
| `workspace` | str | `` | yes | Project folder for Code, and for Chat when its workspace access is set to the project folder. Empty = the isolated default workspace. |
| `workspace_force_ui` | bool | `True` | yes | On = runs always use the workspace set here. Off = a project path in the prompt can win. Chat mode ignores this. |
