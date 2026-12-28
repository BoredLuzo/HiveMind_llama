# -*- coding: utf-8 -*-
"""DEFAULT_SETTINGS + DEFAULT_AGENT_CFG — pure data, no I/O.

Split from settings.py (2026-11-05 maintainability audit): settings.py was
imported by 63 modules and 700 of its 1,094 lines were this dict. Pure data
in its own module makes the schema diffable and shrinks the import surface;
settings.py re-exports both names, so no importer changes.
"""

DEFAULT_AGENT_CFG = {
    # AGENT-DEFAULTS (2026-10-05, no-hardcoded-models): fresh installs
    # ship WITHOUT model names — a run with an unconfigured/absent model
    # fails fast with a model-load error instead of aborting with a
    # "not found" on some hardcoded GGUF. Pick models in the UI, via
    # /setModel (phone) or setup_models.bat; existing settings.json
    # files are untouched by this.
    "analyst":     {"model": "", "temperature": 0.3, "max_tokens": 4096, "thinking": False, "thinking_budget": 0},
    "refiner":     {"model": "",    "temperature": 0.3, "max_tokens": 4096, "thinking": False, "thinking_budget": 0},
    "critic":      {"model": "", "temperature": 0.2, "max_tokens": 2048, "thinking": False, "thinking_budget": 0},
    # Direct and the synthesizer write the answer the user reads: their budget
    # is for a full answer (with code), not a short note. The refiner rewrites
    # the analyst's whole output.
    "synthesizer": {"model": "", "temperature": 0.2, "max_tokens": 4096, "thinking": False, "thinking_budget": 0},
    "direct":      {"model": "", "temperature": 0.4, "max_tokens": 4096, "thinking": False, "thinking_budget": 0},
    "judge":       {"model": "",   "temperature": 0.1, "max_tokens": 256, "thinking": False, "thinking_budget": 0},
    "duo_coder":   {"model": "", "temperature": None, "max_tokens": 8000, "thinking": False, "thinking_budget": 0},
    "duo_critic":  {"model": "", "temperature": 0.15, "max_tokens": 2048, "thinking": False, "thinking_budget": 0},
}


# Answer budgets older versions shipped. A saved value still equal to one of
# these was never changed by the user and is raised once to the current default.
OLD_AGENT_MAX_TOKENS = {
    "analyst": (1100,),
    "refiner": (400, 900),
    "critic": (600,),
    "synthesizer": (900, 2048),
    "direct": (600,),
    "judge": (120,),
    "duo_critic": (600,),
    "vision": (600,),
}


DEFAULT_SETTINGS = {
    # ════════════════════════════════════════════════════════════════════════
    # A) WORKSPACE & BASICS
    # ════════════════════════════════════════════════════════════════════════
    "workspace":               "",  # Project folder for Code, and for Chat when its workspace access is set to the project folder. Empty = the isolated default workspace.
    "workspace_force_ui":      True,  # On = runs always use the workspace set here. Off = a project path in the prompt can win. Chat mode ignores this.
    "server_port":             8001,
    "models_dir":              "",
    "agents":                  DEFAULT_AGENT_CFG,  # Model, temperature, output budget and thinking per role. The agent cards edit this.
    # CARD-BOOKKEEPING (written by the agent-card save path; read by presets)
    "agents_user_model_choice": {},
    "agents_user_sampling_choice": {},
    "max_iterations":          2,  # Refiner and critic passes in Pipeline, coder and critic rounds in Critic-Duo.
    # DEFAULT-MODE: chat, auto, pipeline or code_duo. "simple" is the old name of chat.
    "mode":                    "chat",
    "active_preset":           None,

    # ════════════════════════════════════════════════════════════════════════
    # B) VRAM & GPU
    # ════════════════════════════════════════════════════════════════════════
    "vram_budget_gb":          7.5,  # GPU memory HiveMind may use for models. About 0.5 GB below the card's total leaves room for the desktop.
    "safe_profile_policy":     "default_8gb_v1",
    "safe_profile_matrix_file": "model_configs/safe_profile_matrix.json",
    "default_keep_alive":      "10m",  # How long an unused model stays loaded (10m, 300 for seconds; a negative number = never unload).
    # DEBUG-DUMP (2026-10-16): request instrumentation. Off by default; when
    # set, every model request is written to
    # logs/telemetry/dump_<role>_<chatid>_<ts>.json exactly as sent
    # (core/telemetry.py, role "planner" or "coder"). The key is listed here so
    # the switch is discoverable and round-trips through settings.json instead
    # of requiring a hand-edited file.
    "debug_dump_request":      False,
    "smart_preload_keep_alive": "10m",  # How long models stay loaded after a Code or Pipeline run releases them.
    "pin_direct_after_response": False,  # Keep the Chat model loaded after an answer, so the next message starts faster.
    "judge_keepalive_enabled": False,  # Keep the judge model loaded between runs when it fits next to the others.
    "duo_worker_slots":        2,
    "moe_cpu_experts":         {},  # Per model: how many expert layers of a MoE model stay in system RAM. Empty = the model profile decides.
    # EXPERT-CACHE (2026-11-03): opt-in llama.cpp --moe-cache-mib. Keeps hot
    # MoE experts in VRAM (decode only, small batches). 0 = off. Vulkan builds
    # can crash at load (#30697); the loader retries once without the flag.
    "moe_cache_mib":           0,
    "llama_mlock":             True,  # Lock model memory in RAM so Windows or Linux cannot swap it out.
    # LARGE-MOE MLOCK SKIP: llama_mlock=True forces --load-mode mmap+mlock,
    # which on large MoE GGUFs (>12 GB, experts streamed from RAM) measures
    # up to 4.7x slower decode than load-mode none (llama-bench tg128 on the
    # 35B-A3B: 2.92 t/s mmap+mlock vs 13.77 t/s none) because the locked
    # expert pages page in from NVMe under RAM pressure. Default True: for
    # those models the llama_mlock intent is NOT forced into mmap+mlock —
    # the resolver falls through to the model profile / RAM guard (none or
    # plain mmap), and a one-time warning names the models affected. A
    # profile "load_mode" still wins explicitly (e.g. groot ships
    # mmap+mlock), and small models keep the old mlock behavior. Set false
    # to restore the old always-mlock behavior.
    "llama_mlock_skip_large_moe": True,
    # Auto-fit (audit B3): omit --n-gpu-layers so llama.cpp fits the layers
    # to the free VRAM itself — it refuses while the flag pins 99. Default
    # keeps the explicit full-offload behavior.
    "llama_gpu_layers_auto":   False,
    # FIT (2026-11-03): default ON - llama.cpp --fit sizes unset args
    # (layers, ctx) to the free VRAM. Turn it OFF when you set your own MoE
    # distribution (moe_cpu_experts) or a fixed --n-gpu-layers. Target is the
    # per-device margin in MiB (0 = llama default).
    "llama_fit":               True,
    "llama_fit_target_mib":    0,  # Free VRAM in MiB that llama.cpp auto-fit leaves on the card (0 = llama.cpp default).
    "gpu_backend":             "",  # llama.cpp build to use: vulkan, cuda, rocm or cpu. Empty = detect. update_llama saves the build it installed.
    # VULKAN-WDDM-PIN (2026-11-17): on Windows Vulkan (AMD/Intel/Nvidia dGPUs
    # with ReBAR), ggml-vulkan prefers HOST_VISIBLE|DEVICE_LOCAL heaps that WDDM
    # can silently demote into shared system RAM under GPU commit pressure
    # (measured 15-21x decode drops on RX 6600). Pinning DEVICE_LOCAL-only via
    # GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM=1 keeps weights in real GDDR6 VRAM;
    # set False (or export GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM=0) to opt out.
    "llama_vk_disable_host_visible_vidmem": True,
    # 0 = off, 256 = llama.cpp recommendation.
    "llama_cache_reuse":       256,
    # Prompt-processing chunk size (llama.cpp --ubatch-size). Larger values
    # (512/1024) speed up prefill substantially for MoE models with CPU expert
    # offloading (fewer RAM-streaming passes over the expert weights), at the
    # cost of a larger VRAM compute buffer. Test lever for slow post-compression
    # prefill; revert to 256 if a load OOMs on tight GPUs.
    # Canonical key (legacy llama_ubatch_size in old settings/presets is still accepted as an alias).
    # 512 is the shipped >=6 GB baseline (+~70% prefill on 4B vs unset/256 for
    # ~72 MiB compute buffer); tight <6 GB GPUs can lower to 256.
    "duo_ubatch":              512,
    # MoE UBATCH RAISE: 0 = the model profile decides ("ubatch" key, MoE
    # models only — e.g. the 35B-A3B profile ships 512 for the measured
    # +24..55% prefill); a value > 0 forces this ubatch for every MoE model;
    # a negative value vetoes any raise and keeps duo_ubatch everywhere.
    # A raise above duo_ubatch is applied per load ONLY when the VRAM
    # pre-flight still fits (compute-buffer surcharge ~0.28 MiB per ubatch
    # unit above 256); otherwise the load silently keeps duo_ubatch. Small
    # cards are unaffected: models without a profile "ubatch" key keep
    # duo_ubatch (512 shipped default).
    "duo_ubatch_moe":          0,
    # HOST-RAM / VRAM TREND (2026-10-27): llama.cpp keeps context checkpoints
    # and a host-side prompt cache per slot, and both grow with how much a slot
    # has processed. A long run got slower the longer it ran. 0 disables.
    "llama_ctx_checkpoints":   4,
    "llama_cache_ram_mib":     1024,  # System RAM in MiB for llama.cpp's prompt cache per model (0 = off).
    # VRAM pre-flight gate (2026-10-11): when True (default), loads estimated
    # not to fit are refused before llama-server starts (estimate can be
    # wrong for foreign models - turning this OFF makes the engine attempt
    # the load and halve ctx on real failures instead).
    "vram_preflight_gate":     True,
    "llama_kv_cache_type":     "q4_0",  # Global KV cache quantization type ("q4_0", "q8_0", or "f16").
    "llama_max_slots":         3,       # Max concurrent llama-server slots.
    "llama_gpu_device":        0,       # GPU device index passed to llama-server (--device).
    "llama_extra_args":        "",      # Extra CLI flags appended to llama-server launches.
    "llama_update_channel":    "latest",  # llama.cpp binary update channel ("latest" or "pinned").
    "spec_decode_mode":        "auto",  # Speculative decoding mode ("auto" or "off").
    "mtp_draft_n_max":         2,       # Maximum speculative draft tokens per step for MTP models.
    "mtp_draft_p_min":         0.0,     # Minimum draft token acceptance probability for MTP (0.0-0.95).
    "dflash_draft_p_min":      0.4,     # Minimum draft token acceptance probability for DFlash.
    "total_vram_mib_override": 0,       # Manual total GPU VRAM override in MiB (0 = auto-detect).
    "vram_preflight_margin_mib": 768,   # Safety headroom in MiB reserved by the VRAM pre-flight check.
    "default_unprofiled_sampling": {"temperature": 0.7, "top_p": 0.9, "top_k": 40, "min_p": 0.05, "repeat_penalty": 1.05, "presence_penalty": 0.0},  # Default sampling parameters for unprofiled GGUF models.

    # ════════════════════════════════════════════════════════════════════════
    # C) CODE AGENT: TOOLS, ROLES & ROUTING
    # ════════════════════════════════════════════════════════════════════════
    # Agentic tool rounds per chunk. 50 (2026-10-31): a fresh install must
    # be able to write files; 0 silently disabled the whole tool loop and
    # chunking then produced text-only "implementations".
    "duo_tool_rounds":         50,
    # CORE CODER TIER: default "core" (read/edit/apply_patch/write/run/tests/
    # lsp_diagnostics + optional subagent) instead of "full" (adds git, web,
    # MCP, browser and the other LSP tools). Full is opt-in.
    "duo_coder_tool_tier":     "core",
    "duo_use_pipeline":        False,  # Run the Pipeline agents before the coder in Critic-Duo.
    "duo_critic_tools":        False,  # Let the critic read files with tools instead of judging from the text alone.
    # CHUNKING DEFAULT OFF (2026-10-27, owner): stays a working opt-in, but a
    # fresh install runs one coder pass (the planner subtasks are skipped
    # with an honest status) instead of silently chunking.
    "duo_chunking":            False,
    "duo_coding_mode":         True,  # Treat Code runs as coding tasks (files, tests). Off = the critic judges general answers.
    "duo_pre_explore":         False,  # Let explorer models read the project before the planner starts.
    # UI state only: remembers the Duo "pair" selector position. The same
    # request also sets agents.duo_coder.model, which IS what the engine reads.
    "duo_pair":                "focused",
    # ON by default (2026-10-27, owner): a coding run should finish the job
    # instead of stopping at the round limit. Turn off for a quick answer.
    "until_finished":          True,
    "duo_runtime_profile":     "balanced",
    "duo_profile_speed_model": "",  # Model behind the Speed entry of the Critic-Duo model pair.
    "duo_profile_quality_model": "",  # Model behind the Quality entry of the Critic-Duo model pair.
    # DEFAULT-SUBMODE: the agentic coder (one model, solo in VRAM) is the
    # default; the Critic-Duo is one click away and costs a second model.
    "duo_agentic_mode":        True,
    # ── ROUTING (2026-10-20): two independent deciders, each switchable ──
    # The LLM judge costs a model load into VRAM (60 s + eviction) and
    # returns text that has to be parsed. The decider is an encoder
    # (GLiNER2.5, CPU, ~0.5-1.2 s, no VRAM) and is optional
    # (pip install hivemind[decider]). Each can be turned off on its own;
    # "shadow" computes and logs but does not decide.
    #   auto (on when the decider is installed) | off | shadow | on
    "routing_decider":          "auto",
    "routing_judge":            "on",  # Judge model that routes Auto messages the rules and the decider leave open: off, shadow (log only) or on.
    # Who decides whether a run gets the planner? A planner that is switched off stays off.
    #   auto    = decider when running, otherwise judge (avoids the GPU hit)
    #   decider | judge = fixed
    #   always | never  = planner always / never
    "routing_planner":          "auto",
    "routing_decider_model":    "fastino/GLiNER2.5-Decide",  # Decider model: a Hugging Face name or a local folder.
    # Below this confidence the decision is marked uncertain (and goes to
    # the judge when active). Calibrated on the multi-label action labels:
    # hits were 0.49-0.92 (median 0.72) - 0.85 would have escalated almost
    # everything.
    "routing_decider_threshold": 0.55,
    "duo_agentic_thinking":    False,  # Let the planner think before it writes the plan.
    "_thinking_before_chunking": None,  # persisted user-preference before chunking forced thinking ON
    # Automatic/override keys that DEFAULT_SETTINGS now exposes explicitly
    # (previously only implicit read fallbacks in the consumers).
    "duo_coder_model":          "",
    "duo_critic_model":         "",  # Critic model in Critic-Duo. Empty = the coder's model.
    "duo_caps":                 {},
    "duo_pyright_path":         "",  # Full path of pyright when HiveMind does not find it by itself.

    # ════════════════════════════════════════════════════════════════════════
    # D) RUN LIMITS & CONTEXT COMPRESSION
    # ════════════════════════════════════════════════════════════════════════
    "duo_run_timeout_seconds": 420,  # Time limit in seconds of a Code run when Until Finished is off.
    "duo_run_timeout_critical_seconds": 900,  # Time limit in seconds of a run with the critical profile.
    "duo_until_finished_cap":  999999,  # Most tool rounds of an Until Finished run.
    # UNTIL-FINISHED-BOUND (2026-11-02): until-finished runs are meant to work
    # for hours - the owner can always kill a run (/stop, the Stop button, the
    # phone). The wall clock is therefore generous by default (24 h) and only
    # there so a wedged model cannot hold the machine forever; raise it up to
    # 72 h when a task genuinely needs it.
    "duo_until_finished_max_hours": 24,
    "duo_rounds_balanced_cap": 3,  # Most coder and critic rounds in Critic-Duo with the balanced profile.
    "duo_read_timeout":        390,  # Longest wait in seconds for the next piece of model output during coder tool rounds.
    "duo_run_bash_build_timeout_s": 600,  # Time limit in seconds for build and install commands in run_bash.
    "duo_llm_slow_timeout_s":  300,  # Longest wait in seconds for model output in Chat, critic and vision calls.
    "duo_max_tool_rounds_runtime_cap": 300,  # Upper limit for tool rounds of a run when Until Finished is off.
    "duo_max_tool_rounds":     64,  # Tool rounds of a run when Until Finished is off (the balanced profile uses 70 % of it).
    "duo_tool_output_ttl":     3,  # How many rounds an old tool output stays in full before it may be shortened.
    "duo_compress_threshold":  0,  # Tokens at which the coder's history is compressed (0 = automatic, from the context size).
    # CACHE-FRIENDLY (2026-09-04): protect the llama.cpp prefix cache.
    # LEGACY-REMOVAL (2026-09-09): duo_cache_friendly_ctx was removed —
    # compression-first is the only regime.
    # - duo_partial_compression: condense only the old part and keep the raw
    #   tail byte-identical at the end (KV shift reuse). Keeps the llama.cpp
    #   prefix cache and a readable raw tail, but frees less space; off by
    #   default (see below).
    # - duo_compress_threshold > 0 = exact override in absolute tokens
    #   (settings.json / power user, Advanced Settings);
    #   0 = auto: headroom-derived trigger from core/budgets.py (mode-aware
    #   1.5x reserve for in-context LLM handoff vs 1.1x for mask_only/local_only).
    # - duo_compress_model: light model for the compression summary
    #   (if VRAM suffices without evicting the coder, else falls back to the coder model).
    # - duo_compress_llm_timeout_s: read timeout of the compression LLM (120s was
    #   too tight for the 35B CPU MoE -> ReadTimeout -> fallback summaries).
    # - duo_compress_local_only: skip the LLM summary entirely and build the
    #   local (instant) fallback summary directly. For hardware where the
    #   summary call routinely runs into the read timeout (MoE with CPU
    #   experts, slow prefill): there the LLM attempt only costs dead time
    #   and the local summary is also more cache-friendly.
    # SHIPPED DEFAULT CHANGE (2026-10-08): full compression only. Partial
    # kept the raw tail for prefix-cache reuse, but on slow-prefill hardware
    # (Vulkan) the barely-shrunken large prompts cost far more in per-round
    # prefill/decode than the occasional cache miss; in a live test the full
    # mode was fast and actually freed the context.

    # Compress only the older part of the history and keep the recent messages
    # unchanged (more prompt cache reuse, less space freed).
    "duo_partial_compression":   False,
    "duo_compress_mode":         "auto",  # Context compression strategy ("auto", "mask_only", "partial", or "full").
    # MASK-FIRST (2026-10-14, audit phase 4): deterministic observation
    # masking (stale tool outputs -> recall markers) runs before the LLM
    # summary and can resolve the threshold crossing without it — no LLM
    # call, no slot evict.
    "duo_mask_before_compress":  True,
    "duo_compress_overflow_reserve": 1024,  # Tokens kept free for the answer when the compression point is calculated.
    # Chars kept from a tool output when a compression has no room for all of it.
    "duo_compress_tail_tool_max_chars": 8000,
    "duo_max_compressions":      80,  # Most compressions per run.
    "duo_compress_model":        "auto",  # Model that writes the summary. auto = a light model when it fits, else the coder's model.
    "duo_compress_llm_timeout_s": 180,  # Longest wait in seconds for the summary before a simple built-in one is used.
    "duo_compress_local_only":   False,  # Skip the model summary and always use the fast built-in one.
    "session_compress_threshold": 20,  # Number of chat messages after which older ones are summarized.
    # Fixed token budget for the direct-mode chat history; 0 (default) uses
    # history_reinject_pct_direct instead.
    "session_history_budget_tokens": 0,
    # Chat history a run sees again (2026-12-13): "off", "auto" or a share
    # in percent of the running model's context (direct model / coder).
    # Auto = 35 % for direct, 10 % for agentic; the UI warns from 70 % /
    # 30 %. The first prompt of the chat stays as an anchor, then the
    # newest turns; the agentic coder gets them as a marked block that
    # survives compression.
    "history_reinject_pct_direct": "auto",
    "history_anchor_direct": True,  # Always keep the first prompt of the chat in a Chat run's history.
    # Direct mode: summarize the turns that no longer fit (direct model).
    "history_summarize_direct": True,
    "history_reinject_pct_agentic": "auto",  # Chat history a Code run sees: off, auto (10 %) or a share of the coder's context in percent.
    "history_anchor_agentic": True,  # Always keep the first prompt of the chat in a Code run's history.

    # ════════════════════════════════════════════════════════════════════════
    # E) EXPLORE, REPO-MAP & MEMORY
    # ════════════════════════════════════════════════════════════════════════
    "duo_tree_scout_enabled":  True,  # Give the explorers a listing of the project tree.
    "duo_tree_scout_max_depth": 4,  # Folder levels in that listing.
    "duo_tree_scout_max_files": 200,  # Files in that listing.
    "duo_static_map_chars":    0,   # 0 = tier-derived (rich: 8000); >0 = explicit static repo-map char budget
    # REPO-MAP-PIN (2026-09-06): put "## Static Repo-Map" into the system message
    # (byte-stable = cache-stable across compressions). Deltas/TODO consolidation
    # see core/repomap_pin.py. Baseline (live 2026-09-06, PacMan/8 files):
    # post-compress cached was ~6905/7137 (system+tools) and rose to ~8003 with
    # pinning - reference value in case a change breaks prefix stability.
    "duo_pin_static_map":      True,
    "duo_coder_explore_chars": 0,  # Characters of explorer notes the coder receives (0 = from the context size).
    "duo_parallel_preexplore": False,  # Run several explorers at once. Needs VRAM for each of them.
    "duo_partition_max_files": 30,  # Most files one explorer is given.
    "duo_pass_explore_files":  "touched",  # Explorer file contents the coder receives: all, touched (files the plan changes) or none.
    "duo_pre_explore_timeout_seconds": 600,  # Time limit in seconds for the whole exploration; large projects get more.
    "duo_pre_explore_max_tools": 20,  # Most tool calls per explorer.
    "duo_pre_explore_ctx":     4096,  # Context size in tokens of an explorer.
    "duo_pre_explore_ctx_char_ratio": 3.0,  # Characters counted per token when explorer input is cut to size (1.8 to 8).
    "duo_pre_explore_tokens":  700,  # Most output tokens of one explorer answer.
    "duo_pre_explore_llm_timeout_s": 600,  # Longest wait in seconds for one explorer answer.
    "duo_pre_explore_max_files_est": 15,  # File count assumed when the exploration time limit is estimated.
    "duo_pre_explore_timeout_per_file_s": 20,  # Seconds added to the exploration time limit per file.
    "duo_repo_memory_enabled": True,  # Show the coder notes from earlier runs in the same project.
    "duo_symbol_ref_enabled":  True,  # Show the coder where the functions it will touch are used.
    "duo_symbol_ref_top_k":    2,  # How many of these hints (1 to 4).
    "duo_symbol_ref_max_items": 120,  # Most symbols searched for these hints (40 to 400).

    # ════════════════════════════════════════════════════════════════════════
    # F) PLANNER
    # ════════════════════════════════════════════════════════════════════════
    "duo_planner_use_exec_model": True,  # Planner runs on the model that executes the plan. The two planner model settings below win over it.
    "duo_planner_model":       None,  # Own model for the planner. Empty = the coder's model.
    "duo_planner_default_thinking": True,  # Planner thinks by default when Planner Thinking was never set.
    "duo_planner_max_steps":   0,  # Most steps in a plan (0 = the planner decides).
    "duo_thinking_per_chunk":  False,  # Think again before each step when the plan runs in chunks.
    "disable_thinking_in_planner": False,  # Planner does not think unless Planner Thinking is on.
    # PLANNER-OUTPUT-BUDGET (0.99.2, user decision): visible task budget
    "duo_planner_max_tokens":  8000,
    # Planner on/off for the request path (server.py reads this key).
    # DEFAULT-PLANNER: plan first. The planner shares the coder context
    # (duo_planner_use_coder_ctx), so this costs no second model load.
    "duo_planner_enabled":     True,
    "duo_plan_approval":       False,  # Show the plan and wait for the user's go before the coder starts. An answer with a correction makes a new plan.
    # Thinking budget of the planner. 4k was too tight for complex plans.
    "duo_planner_thinking_budget": 8000,
    "duo_planner_ctx_cap":     None,  # Upper limit in tokens for the planner's context. Empty = no limit of its own.
    "duo_planner_ctx_target":  None,  # Planner context in tokens when it does not share the coder's. Empty = automatic.
    "duo_planner_use_coder_ctx": True,  # Planner shares the coder's model and context, so no second model is loaded.
    "duo_planner_ensure_load_timeout_s": 300,  # Longest wait in seconds until the planner model is loaded.
    "duo_planner_thinking_timeout_s": 600,  # Time limit in seconds for a plan with thinking.
    "duo_soft_planner_wall_timeout_s": 300,  # Time limit in seconds for a plan without thinking.
    "duo_planner_ttl_seconds": 0,    # 0 = auto (450s), >0 = Override
    "duo_coder_ttl_seconds":   0,    # 0 = auto (420s), >0 = Override
    # Preload --mmproj on the coder slot even on text-only tasks so mid-run
    # image steers skip a reload (costs projector VRAM; ignored if Coder off).
    "duo_coder_always_vision": False,
    # CODER LIFETIME: evict (default) = release the coder slot at run end so
    # VRAM is freed unless the user explicitly sets "keep" in Configs.
    "duo_coder_after_run":     "evict",
    "plan_tracker_classifier": "heuristic",

    # ════════════════════════════════════════════════════════════════════════
    # G) CODER & MODEL SLOTS
    # ════════════════════════════════════════════════════════════════════════
    # SERIAL-SLOTS (2026-09-10): unload the planner when the coder phase
    # starts and the models differ (frees VRAM for coder ctx; costs one
    # reload when switching back).
    "duo_evict_planner_on_coder": True,
    "duo_coder_ctx_agentic":   None,  # Coder context in tokens for agentic runs. Empty = automatic.
    "duo_coder_ctx_normal":    None,  # Coder context in tokens for Critic-Duo. Empty = automatic.
    "duo_coder_tool_thinking": False,  # Let the coder think before every tool call.
    "duo_coder_tool_thinking_auto_mode": "off",  # When the coder thinks before a tool call: off, on_fail (after a failed call) or always.
    # REASONING-EFFORT (2026-11-22): template-driven composer reasoning effort /
    # thinking toggle ("auto" inherits per-agent sidebar/card settings + model
    # profile defaults; independent of Think-Budget sliders). A number between
    # 0 and 1 such as "0.85" works as well.
    "reasoning_effort": "auto",
    # PLANNER-REASONING-EFFORT (2026-11-23): independent sidebar reasoning effort
    # for the Code Duo Planner ("auto" follows Planner Thinking + planner model default).
    "planner_reasoning_effort": "auto",
    # TOOL-THINKING BUDGET CAP: upper bound for the per-round thinking budget
    # in agentic tool rounds (only has an effect when tool thinking is on via
    # duo_coder_tool_thinking / the reactive auto mode). 0 = no cap (model
    # default). On a 35B-A3B at ~14-20 tok/s every <think> block before a
    # read_file/edit_file call costs ~15-25 s, so a cap of 256-512 saves
    # 1-2.5k decode tokens per task. TRADE-OFF: too low a cap can degrade
    # tool-call planning quality on complex steps - this is why the default
    # is 0 (no silent quality change); set it explicitly after judging your
    # model's tool-round behavior.
    "duo_tool_thinking_budget_cap": 0,
    # Opt-in concise-thinking hint for file writes: tells reasoning models not
    # to draft full file contents inside <think> before calling write_file,
    # edit_file, or apply_patch. Off by default; live toggle in Advanced
    # Settings -> Agentic.
    "duo_concise_write_thinking": False,
    # truncated at the output-token limit (finish_reason=length -> DROPPED -> loop),
    # coupled to the token budget: max_chars ~ budget_tokens * factor - overhead.
    # Step; cap 3.3 (documented measured value).
    "duo_write_chars_per_token": 2.5,
    "duo_coder_fallback_model": "",  # Model to use when the planner's model cannot be loaded. Empty = pick an installed one.
    "duo_critic_ctx":          None,  # Critic context in tokens. Empty = same as the Critic-Duo coder.

    # ════════════════════════════════════════════════════════════════════════
    # H) CRITIC, TESTS & PEER-RATINGS
    # ════════════════════════════════════════════════════════════════════════
    "duo_peer_ratings_agentic": False,  # Let models rate each other after agentic runs too, not only after Critic-Duo.
    "duo_tool_autopromote_max_rounds": 4,  # Tool rounds a run may add by itself when the coder is still making progress (0 = none).
    "duo_test_feedback":       False,  # Old switch for both test settings. Only used when the two below are missing.
    # TEST-CHUNK-INVARIANT (2026-12-09): per-chunk tests require chunking.
    # With duo_chunking=false the value is forced off on settings load, POST
    # and preset apply, and the coder gates on it - a saved/preset true used
    # to keep running the chunk auto-test while the UI showed the toggle off
    # ("tests are off" but run_tests still ran). Turning chunking on does NOT
    # silently force tests on: this toggle is the explicit opt-in for the
    # EDIT→TEST→FIX loop.
    "duo_test_feedback_chunk": False,
    # TESTING-DEFAULT (2026-08-12): the final auto-test is on by default —
    "duo_test_feedback_final": True,
    # SELECTIVE-TESTS (D4, 2026-11-09): run_tests scopes pytest/npm to the
    # testmap-mapped tests of this run's written files; [] falls back to the
    # full suite. Explicit paths/targets win; set false to always run all.
    "duo_selective_tests": True,
    # CONTEXT BUDGET (D2, 2026-11-09): upper char cap for the tiny-workspace
    # pre-seed block (core/duo_helpers.build_preseed_context). The effective
    # cap is min(this, ctx_tokens/4, floor 2000); 8000 keeps the old behavior.
    "duo_context_budget_chars": 8000,
    # DEEP RETRIEVAL (D2, 2026-11-11): when the tiny-workspace pre-seed
    # produces nothing, the repo index (context/repo_index.py, BOUNDED walk:
    # hidden/heavy dirs pruned, depth + file caps) ranks nested repo files
    # against the task text and the coder's first message gets a compact
    # hint block (path + size + top symbols), never full file contents.
    # Empty/no-match queries emit nothing; false restores the old prompt.
    "duo_deep_retrieval": True,
    # How many ranked files may appear in the hint block (clamped 1..32).
    "duo_deep_retrieval_max_files": 5,
    # Upper char cap for the hint block; ranked hints that do not fit are
    # dropped (never truncated mid-line).
    "duo_deep_retrieval_max_chars": 3000,
    # INDEX SCAN CAPS for the deep walk: the index stops at max_files
    # entries (a bigger repo is truncated, never scanned unbounded) and
    # descends at most max_depth directory levels below the workspace root.
    "duo_index_max_files": 2000,  # hard file cap for the index walk
    "duo_index_max_depth": 6,     # max directory levels below the root
    # AUTO-TEST-ON-EDIT (G#2 lever, 2026-11-11): after a successful
    # edit/write/apply_patch, run the testmap-mapped tests of that file in the
    # SAME tool turn and append an [AUTO-TEST] note to the result. Default OFF
    # (opt-in): nothing runs unless enabled. Bounds: mapped test files only
    # (no full-suite fallback), timeout 10..180 s, and at most
    # duo_auto_test_max_per_run auto-tests per run (unchanged files are never
    # re-tested) so edit/test loops stay impossible.
    "duo_auto_test_on_edit":   False,
    "duo_auto_test_max_per_run": 2,  # Most automatic test runs per Code run.
    "duo_auto_test_timeout":   60,  # Time limit in seconds for one automatic test run (10 to 180).
    # ERROR ROLLUP (2026-09-06): deterministic dedup of repeating test/compile
    # failures in the fix-loop (core/error_rollup.py). First failure full,
    # repeats rendered as PERSISTS/FIXED/REOPENED. Runtime state per run.
    "duo_error_rollup":        True,

    # AUTOMATIONS (2026-11-05): engine-owned scheduled runs (UI tab
    # "Automations"). False is the kill switch; jobs live in
    # automations.json, not here.
    "automations_enabled":     True,

    # ════════════════════════════════════════════════════════════════════════
    # I) GIT, SANDBOX & SYSTEM
    # ════════════════════════════════════════════════════════════════════════
    "duo_git_autocommit":      False,  # Commit the changed files after a Code run.
    # Safety snapshots that the Git panel can restore. Not commits: they do not show
    # in the git history and are never pushed (refs/hivemind/checkpoints/).
    "duo_git_checkpoints":     False,
    # Whether the model may push (git_push) and create GitHub repos
    # (git_repo create). "ask" asks you each time, also with action approval
    # off (default); "auto" lets it without asking; "off" never.
    "git_model_push_policy":   "ask",
    # Sandbox subprocesses (run_bash/run_python/background) via Windows Job
    # Objects (KILL_ON_JOB_CLOSE).
    "duo_tool_sandbox":        True,
    # Job resource limits (0 = unlimited) for run_bash/run_python/background.
    "duo_tool_sandbox_max_mem_mb": 4096,
    "duo_tool_sandbox_max_procs": 64,  # Most processes one command may start (0 = no limit).
    # POSIX only (Linux/macOS): RLIMIT_CPU seconds per tool child. 0 = unset.
    "duo_tool_sandbox_max_cpu_s": 0,
    # POSIX only: opt-in enforcement of RLIMIT_AS/RLIMIT_NPROC (off by default).
    "duo_tool_sandbox_posix_rlimits": False,

    # DEBUG API (2026-10-18, audit): /debug/tasks returns asyncio task stacks with
    # file paths, /debug/models registry and filesystem internals, /thinking/debug
    # and /budget/debug expose internals - all on an unauthenticated loopback API.
    # Off by default; the router is not even mounted until this is true.
    "debug_api_enabled":       False,
    "read_guard_enabled":      True,  # Skip reading a file again that has not changed since the model last read it.
    # WRITE-GUARD duo_full (2026-09-06): blocks write_file on existing files
    # never seen in this run (rollback lever like duo_error_rollup /
    # duo_pin_static_map). False = old behavior (blind write_file allowed).
    "duo_write_guard_enabled": True,
    # NO-OP hint (2026-09-07): injects a read_file nudge after 2x ineffective
    # edits on the same path (Python run-state, compression-proof).
    "duo_noop_hint_enabled":    True,
    # WEDGE-HANDOFF: when the coder fails the same edit on one file repeatedly
    # (streak threshold, or identical call twice within a streak), delegates
    # that edit to a fresh-context fix agent (same model weights, clean window).
    # Default ON (includes run_bash wedges; see EDIT_FAMILY_TOOLS).
    "duo_wedge_handoff_enabled":         True,
    "duo_wedge_handoff_streak_threshold": 4,  # Failed edits on one file in a row before the fix agent takes over.
    "duo_wedge_handoff_max_per_run":     2,  # How often the fix agent may step in per run.
    "duo_wedge_handoff_timeout_s":       900,  # Time limit in seconds for the fix agent.
    "duo_wedge_handoff_max_rounds":      10,  # Tool rounds of the fix agent.
    # Output limit of the fix agent per round.
    "duo_wedge_handoff_max_tokens":      1200,
    "duo_wedge_handoff_model":           "",   # empty = coder model (fresh context, same weights)
    "keep_awake_during_run":   True,  # Keep the PC from going to sleep while a run is active.
    # Windows toasts for run start/end and approval cards.
    "desktop_notifications":   True,
    # UI-side only (B5, 2026-11-07): gates the browser's chat autosave - it
    # flushes the chat json before /stream and after edits. The engine never
    # reads it, and that is intentional: persistence is a client decision.
    # Listed here so the checkbox is discoverable and round-trips through
    # settings.json instead of depending on a hand-edited key.
    "chat_autosave_enabled":   True,
    # UI-side only: VRAM panel refresh interval (static/app.js). The engine
    # never reads it; listed so the postSettings key is discoverable.
    "vram_refresh_interval_s": 8,
    "constraint_mode":         True,  # Pipeline: later passes only fix what the critic found instead of rewriting the answer.
    "git_repo_url":            "",  # Remote repository to push to.
    "git_username":            "",  # Name for commits, and the GitHub account for pushes.
    "git_email":               "",  # Email address for commits.
    "git_token":               "",
    "git_default_branch":      "main",  # Branch name for new repositories.
    "git_commit_prefix":       "hivemind:",  # Text in front of automatic commit messages.
    "git_auto_push":           False,  # Push after every automatic commit.
    # GIT-TOOLS-GATE (2026-11-12): git_status/git_commit require configured
    # git credentials (repo_url / username / email / token) AND not being
    # toggled off ("false"). Without credentials they remain effectively off.
    "git_tools_enabled":       "auto",

    # ════════════════════════════════════════════════════════════════════════
    # J) WEBSEARCH & SEARXNG
    # ════════════════════════════════════════════════════════════════════════
    "searxng_host":            "http://localhost:8888",  # Address of your SearXNG server for web search.
    # --- Voice: speech-to-text (English only) ----------------------------
    # English only: one CLI call per request, tier chosen by RAM unless set.
    "stt_enabled":              False,
    "stt_model":                "",      # "" = RAM default (parakeet q4_k >= 8 GB)
    "stt_language":             "en",    # English only
    "stt_translate":            False,   # whisper --translate (English target; whisper tiers only)
    "stt_threads":              0,        # 0 = min(4, cpu//2)
    "stt_preload":              False,    # warm whisper-server (whisper models only)
    "stt_max_seconds":          300,  # Longest recording in seconds.
    "stt_timeout_s":            120,  # Time limit in seconds for one transcription.
    "stt_log_transcripts":      False,  # Write recognized text to the log. Off keeps it private.
    # Send recorded mic WAV directly as input_audio to an audio-capable chat
    # model instead of running a separate STT transcription step first.
    "stt_direct_audio":         False,
    # Optional custom OpenAI-compatible STT HTTP server (when stt_model == "custom_http").
    "stt_custom_url":           "",
    "stt_custom_model":         "",  # Model name sent to the custom speech-to-text server. Empty = whisper-1.
    # --- Voice: duplex, a spoken conversation with an engine that hears and speaks itself ---
    "duplex_enabled":           False,  # The microphone button holds a conversation in the Auto and Chat modes.
    "duplex_model":             "",  # The engine for it, a model whose profile says "realtime": true.
    # --- Voice: text-to-speech (Pocket TTS, Underdog Woof, Active Audio Slot, or Custom HTTP) ---
    # Opt-in like STT: nothing starts until tts_enabled is on.
    # Default voice is anna (CC BY 4.0) at 1.08x; WSOLA applies speed factor.
    "tts_enabled":               False,
    # TTS engine: "pocket", "woof", "audio_slot" (active audio-capable model slot),
    # or "custom_http" (any OpenAI-compatible /v1/audio/speech server).
    "tts_backend":               "pocket",
    "tts_custom_url":            "",  # Address of a custom OpenAI-compatible text-to-speech server.
    "tts_custom_model":          "",  # Model name sent to that server. Empty = tts-1.
    "tts_custom_voice":          "",  # Voice name sent to that server.
    "tts_voice":                 "anna",  # Voice used for reading aloud.
    "tts_speed":                 1.08,  # Speaking speed (1.0 = normal).
    "tts_timeout_s":             120,  # Time limit in seconds for one sentence.
    "tts_idle_stop_s":           900,  # Stop the voice engine after this many seconds without use.
    # Read-aloud (frontend): what the UI speaks on its own when TTS is on.
    # Direct = the whole answer; agentic = the plan first, then the coder's
    # answer; ask/gate read the interactive cards. All default off.
    "tts_read_direct":           False,
    "tts_read_agentic":          False,  # Read the plan and the answer of Code runs aloud.
    "tts_read_ask":              False,  # Read questions from the model aloud.
    "tts_read_gate":             False,  # Read approval requests aloud.
    # Telegram gateway voice (per bot, opt-in). The gateway reads these from
    # the engine, so the UI switches drive it; greying follows stt_enabled /
    # tts_enabled (a voice note needs STT, a voice answer needs TTS).
    "telegram_voice_in":         False,
    "telegram_voice_out":        False,  # Send answers to the phone as voice notes too. Needs text-to-speech.
    # IMAGES (2026-11-01): a photo sent to the bot becomes a run with the
    # caption as prompt and the picture attached (engine /stream images).
    # Needs a vision-capable model for the active route, or a configured
    # vision agent that preprocesses the picture into text.
    "telegram_image_in":         True,
    # PDF/text extraction limits (engine /documents/extract). The gateway
    # sends bytes, the engine answers text or a DOC_* code.
    "document_max_chars":        120000,
    "document_max_pages":        40,  # Most pages read from an uploaded document.
    # What a phone run sends back (1.4.2). "both" = text + voice note, "text" =
    # text only, "voice" = only the model-generated answer as a voice note (the
    # progress lines stay text). telegram_progress_msgs turns the info lines off
    # entirely for a pure "results only" channel.
    "telegram_result_mode":      "both",
    "telegram_progress_msgs":    True,  # Send progress messages to the phone during a run.
    # Warm the TTS engine when a run starts instead of when the first chunk is
    # ready - the sidecar then needs ~1 s per sentence instead of a 12 s cold
    # start. Useful for phone runs where nobody touched the PC.
    "tts_preload_run":           True,
    # Browser playback level (0..1). The engine already normalises the WAV to
    # -1.5 dBFS peak, so this is the user's "how loud do I want it here" knob.
    "tts_volume":                1.0,
    # Server-side levelling of the sidecar output (measured -15.5 dBFS peak).
    "tts_normalize":             True,

    # Leave empty: HiveMind lets SearXNG query its healthy enabled general
    # engines (yahoo, duckduckgo web, google cse — bing/duckduckgo-api stay
    # disabled). Legacy "bing,duckduckgo" pins are auto-cleared on load.
    "searxng_engines":         "",
    # Keep "en" by default so technical/developer searches stay in English
    # regardless of host IP geolocation (multilingual engines like yahoo and
    # duckduckgo web still return native results when querying in German).
    "searxng_language":        "en",
    "pipeline_websearch_enabled": True,  # Web search in Pipeline runs.
    "duo_websearch_enabled":   False,  # Web search tools in Chat and Code.
    "websearch_auto_trigger":  True,  # Pipeline searches the web by itself when the question needs it. Off = only with /search.
    "duo_websearch_max_calls": 20,  # Most web searches per run.
    "duo_install_max_calls":   3,  # Most package installs per run.
    "duo_websearch_timeout_seconds": 20,  # Time limit in seconds for one web search (5 to 60).
    "chat_rewind_enabled":     False,  # Go back to before one of your messages: the chat is cut there and the files that the later runs changed can be put back. Keeps a copy of each changed file next to the chat.
    "browser_internet_enabled": False,  # The browser tool may open pages on the internet. Off = only local dev servers and files of the workspace.

    # ════════════════════════════════════════════════════════════════════════
    # J2) DIRECT-CHAT-TOOLS (Simple/Direct-Mode Tool-Use, 2026-08-31)
    # ════════════════════════════════════════════════════════════════════════
    "direct_tools_enabled":    True,  # Let the Chat model use tools. Which ones is set by the tools tier.
    # run_bash shell on Windows: "auto" = Git Bash when present (small
    # models emit POSIX bash; powershell chokes on every line), else
    # powershell. "bash"/"powershell" force one.
    "run_bash_shell":          "auto",
    "direct_tools_tier":       "readonly",   # off | readonly | research | python | mcp | full
    "direct_tools_max_rounds": 12,  # Most tool rounds for one Chat answer.
    "direct_workspace_mode":   "temp",       # temp | workspace | unlocked

    # ════════════════════════════════════════════════════════════════════════
    # K) VISION
    # ════════════════════════════════════════════════════════════════════════
    "vision_agent_enabled":    False,  # Let a vision model describe images for models that cannot see them.
    "vision_agent_model":      "",  # Vision agent model ("" = auto-pick smallest capable installed model).
    "vision_agent_mode":       "sequential",  # Pipeline: describe the image before the analyst (sequential) or at the same time (parallel, needs VRAM for both).
    # MMPROJ ON TEXT-ONLY LOADS (default False = skip): the vision projector
    # (--mmproj, ~0.8-1.3 GB VRAM) is attached only when the request actually
    # carries images; a text-only load of a vision-capable model starts
    # without it, and the first image request pays a one-time upgrade reload
    # (needs_vision_reload / upgrade_port_to_vision). True = the old
    # behavior: multimodal GGUF families with paired mmproj (qwen3.5, qwen3.6,
    # gemma-4, hermes, llava, ...) always carry the projector even for pure
    # text/code runs.
    "vision_mmproj_always":    False,
    "vision_preprocess_timeout_seconds": 30,  # Time limit in seconds for describing images, at least the load limit below.
    "vision_preprocess_load_timeout_seconds": 120,  # Longest wait in seconds until the vision model is loaded.
    # PIPELINE-VISION (2026-08-19): feed images directly to multimodal pipeline agents?
    "pipeline_vision_direct":  False,
    # Per-role direct-image flags, e.g. {"analyst": true}.
    "pipeline_vision_roles":   {},
    "image_desc_full_pipeline": False,  # Give the image description to every Pipeline agent, not only the analyst.

    # ════════════════════════════════════════════════════════════════════════
    # L) PRELOAD & PREFETCH
    # ════════════════════════════════════════════════════════════════════════
    # OFF by default (2026-10-18): prefetch/keep-warm loads the NEXT agent's
    # model while the current one works - great on a big card, but on a tight
    # VRAM budget it can evict the model that is actually answering. Opt in when
    # the card has room.
    "smart_preload_enabled":   False,
    "startup_preload_enabled": False,  # Load the planner model when HiveMind starts. Needs an own planner model.
    "ui_low_vram_app_window":  False,  # Open HiveMind in a browser window that does not use the GPU. Frees about 300 to 500 MB of VRAM.
    "ui_quickstart_done":      False,  # Quick Start was finished or skipped. Off = it opens again on the next page load.
    # auto = open while the model thinks, closed when it is done
    "ui_thinking_blocks":      "auto",
    # OFF (2026-10-18): warms the judge model before the routing decision - pure
    # latency win on a big card, an eviction risk on a small one. Opt-in.
    "judge_prefetch_before_complexity": False,
    "prefetch_agent_avgs":     {},
    "prefetch_lead_seconds":   8.0,  # How many seconds before an agent is due its model starts loading.
    "preload_workers_after_run": False,  # Load the explorer models again after a run, ready for the next one.

    # ════════════════════════════════════════════════════════════════════════
    # M) AUTOMAP / ROUTING
    # ════════════════════════════════════════════════════════════════════════
    "automap_excluded":        [],
    "model_capability_overrides": {},  # Per model: correct what HiveMind assumes about tools, thinking or vision.

    # ════════════════════════════════════════════════════════════════════════
    # N) SUBAGENT-LITE
    # ════════════════════════════════════════════════════════════════════════
    # SUBAGENT-LITE (2026-08-24, option A from the feasibility report): serial,
    # default off so fresh installs do not spawn extra delegate loads unless enabled.
    "subagent_lite_enabled":   False,
    "subagent_lite_model_ladder": [],  # Ordered model ladder for subagent-lite ([] = auto-pick).
    "subagent_lite_ctx_default": 8192,  # Context in tokens of the helper agent.
    "subagent_lite_min_free_ram_gb": 5.0,  # Free system RAM in GB needed to start the helper agent.
    "subagent_lite_max_tools": 12,  # Most tool calls of the helper agent.
    "subagent_lite_max_tokens": 700,  # Most output tokens per helper agent answer.
    "subagent_lite_timeout_s": 120,  # Time limit in seconds for one helper agent answer.
    "subagent_lite_cooldown_s": 60,  # Pause in seconds after the helper agent could not start.
    "subagent_lite_safety_margin_mib": 256,  # Free VRAM in MiB that must remain when the helper agent's model loads.

    # ════════════════════════════════════════════════════════════════════════
    # O) SOUL & LEARNING
    # ════════════════════════════════════════════════════════════════════════
    # DEFAULT OFF: the distiller spends one extra LLM call after a run. It is
    # useful, but a fresh install should not grow background model work
    # nobody asked for - switch it on in the SOUL tab.
    "soul_skill_distillation": False,  # After a Code run the model keeps a short list of notes about the project (12 at most): what cost time or would trip the next coder.
    "skills_model":            "",     # Model that writes notes and skills: empty = same/loaded model (default), "coder" = the coder model, or a model name.
    "skills_thinking":         "off",  # Thinking for insight extraction, skill distillation and Write skill: off (default, fast JSON), low, medium, high.
    "skills_model_select":     False,  # The model sees name and description of every skill that is on and reads the one it needs (Code, and Direct with file tools).
    "skills_foreign_on":       [],     # Skills of other agents (.agents/skills, .claude/skills) that are on: the paths of their SKILL.md. Set by the switches in the Skills list.
    "soul_skill_writing":      False,  # Turn a lesson that came up in three runs into a skill file in the project's .hivemind/skills/ (off until enabled). Keeps notes as well.
    "learning_preset_mode":    False,  # Use the learned SOUL text instead of the normal one.

    # ════════════════════════════════════════════════════════════════════════
    # P) ASK-USER (Pause + Resume)
    # ════════════════════════════════════════════════════════════════════════
    "ask_user_timeout_until_finished_seconds": 300,  # Until Finished: seconds to wait for your answer to a question before the run goes on alone.
    # ASK-USER-AUTO-PROCEED (W2-3, 2026-11-07): real engine setting. When on,
    # the ENGINE auto-answers an open ask_user question after 30 s
    # (AUTO_PROCEED_TIMEOUT_S, infra/ask_user_governor.py) - the safety net
    # behind the per-card "Auto 30s" timer. until_finished runs keep their
    # own ask_user_timeout_until_finished_seconds (that configured timeout
    # wins over the fixed 30 s). Read at question time, so toggling applies
    # mid-run without a restart.
    "ask_user_auto_proceed":     False,
    "ask_user_max_per_10min":  5,  # Most questions the model may ask in 10 minutes.
    "ask_user_auto_answer":    "Use best judgment, document decision in commit message.",  # Answer given for you when you do not reply in time.
    "ask_user_throttle_pause_message": "Agent is asking too many questions \u2014 manual help required. Check the agent status and Resume with clarification.",

    # ════════════════════════════════════════════════════════════════════════
    # P2) ACTION APPROVAL (user confirms code/cmd execution) + ERROR CAP
    # ════════════════════════════════════════════════════════════════════════
    # When on, pauses before mutating/exec tools (run_bash, run_python,
    # install_package, start_background, run_tests, write_file, edit_file,
    # apply_patch, write_file_append, undo_last, browser, lsp_rename,
    # lsp_format, git_commit, dynamic MCP tools). Approve once, remember per
    # exact call/file for the current chat, or deny. Works mid-run. False =
    # destructive gate + workspace confinement + loopback guards still apply.
    "duo_action_approval_enabled": False,
    # Auto-DENY an unanswered approval card after N seconds (0 = off,
    # attended runs wait as before). With N > 0 and nobody at the desk the
    # gated call is DENIED once (fail closed, 2026-10-03 review: the old
    # auto-approve-once behavior approved unseen actions) - the gate wait
    # ends immediately, the model sees a timeout note and picks a
    # different approach. The NEXT late user decision is discarded once,
    # so a stale click can never approve the following gated call.
    "duo_action_approval_timeout_s": 0,
    # DESTRUCTIVE-GATE-TIMEOUT (2026-12-15, live idle finding): a destructive
    # gate card (rm -rf, git restore/checkout --, force-push, ...) used to
    # wait the full pause_timeout_s (600 s). When nobody answered the card,
    # the run sat idle for 10 minutes before failing closed. This is an
    # optional CAP on that wait: 0 = keep the legacy pause timeout, N > 0 =
    # wait at most N seconds (never longer than pause_timeout_s; it can only
    # shorten the wait). The env override
    # HIVEMIND_DESTRUCTIVE_GATE_TIMEOUT_S wins over this setting.
    "duo_destructive_gate_timeout_s": 0,
    # EVICT-ON-PAUSE (2026-11-02): while a run waits for an ask_user answer
    # the coder sits in VRAM untouched. On a small card that blocks every
    # other model load; this releases it until the run resumes. Off by
    # default - the reload costs a few seconds. Approval cards keep the model
    # loaded: that answer usually arrives within seconds.
    "duo_evict_on_pause":        False,

    # Duo image plan (2026-10-01, replaces duo_coder_raw_images): how the
    # agentic duo run handles attached images. None = derived (active
    # vision_model.json -> "preprocess", else "direct"); explicit
    # "direct"/"preprocess" wins. duo_image_to_planner/_coder are the
    # per-role switches for the raw path. resolve_image_plan() decides per
    # role: raw | description | none. Presets may carry None back in — the
    # derivation is deterministic, so a preset load resets an explicit mode
    # to "derived" (documented, tested).
    "duo_image_mode": None,
    "duo_image_to_planner": False,  # Give attached images directly to the planner.
    "duo_image_to_coder": False,  # Give attached images directly to the coder.
    # Explicit toggle (2026-10-07): hard "the coder takes NO images" — plan
    # says none for the coder, the coder slot never loads the projector,
    # and image-carrying steers to the coder are dropped. Saves the mmproj
    # VRAM even when an image arrives in the run.
    "duo_coder_images_off": False,
    # False = uploads live only as base64 inside the run (nothing on disk);
    # True = kept under <workspace>/.hive_uploads and referenced by path
    # for Direct, Duo Coder, and Pipeline Analyst runs.
    "image_uploads_persistent": False,
    # Tool-error hard-stop cap for agentic runs. Successful non-write calls
    # decay the counter by 1, successful writes reset it to 0 — only a
    # no-progress run (this many fails with nothing succeeded in between)
    # is stopped.
    "duo_max_tool_errors": 12,

    # ════════════════════════════════════════════════════════════════════════
    # P3) TELEGRAM GATEWAY
    # ════════════════════════════════════════════════════════════════════════
    # Gateway-owned keys (phone UI and /gate write them).
    # telegram_gateway_enabled is deliberately NOT defaulted: the gateway
    # treats "key absent" as "not configured, the toml master switch decides"
    # and "key present and false" as a veto. A shipped False would shut down
    # every toml-only gateway on the next start.
    "telegram_mirror_enabled":    False,
    "telegram_approval_mode":     "deny",  # Actions that need your OK in phone runs: deny, ask on the phone, or off (allow).
    "telegram_phone_restricted":  True,  # Limit phone runs to web search and text.

    # ════════════════════════════════════════════════════════════════════════
    # Q) MCP & AGENT SUB-CONFIGURATIONS
    # ════════════════════════════════════════════════════════════════════════
    #   {"name": "...", "command": "npx", "args": ["-y", "@playwright/mcp@latest"]}   (stdio)
    #   {"name": "...", "url": "http://localhost:9000/mcp"}                            (streamable HTTP)
    # as additional tools.
    # External MCP servers (client direction): every entry is a stdio or
    # streamable-HTTP server; infra/mcp_client.py reads this list, and
    # docs/mcp_client.md documents the shape.
    "mcp_servers":             [],
    # MCP client (beta): connect external MCP servers over stdio or HTTP.
    # Off by default; phone runs stay gated by telegram_phone_restricted.
    "mcp_client_enabled":      False,
    "mcp_client_timeout_s":    30,  # Time limit in seconds for one MCP tool call.
    "mcp_client_max_calls_per_run": 40,  # Most MCP tool calls per run.

    # ════════════════════════════════════════════════════════════════════════
    # Q2) LANGUAGE SERVERS (LSP, 2026-10-31)
    # ════════════════════════════════════════════════════════════════════════
    # lsp_enabled is the ONLY switch - there are deliberately no per-language
    # on/off flags. True = the lsp_* tools exist; a language server process
    # still starts LAZILY on the first tool call, never at boot. A language
    # without a found server command answers LSP_UNAVAILABLE (with an
    # install hint) instead of silently degrading; lsp_status lists what is
    # installed without starting anything.
    "lsp_enabled":             True,
    # Optional command override per language id, read by the LSP client:
    #   {"python": "pyright-langserver --stdio", "rust": ["rust-analyzer"]}
    # A configured command REPLACES the default candidates for that language
    # and must resolve (otherwise the language reports as missing - no
    # silent fallback to a different server).
    "lsp_servers":             {},
    # LSP-SECURITY (2026-11-03): repo .vscode/settings.json can select the
    # command a server runs; forward it only in trusted workspaces.
    "lsp_forward_workspace_settings": False,
    # Per-request timeout in seconds for one LSP request; also caps the
    # initialize handshake. A hung server is killed and lazily restarted on
    # the next call.
    "lsp_client_timeout_s":    30,
    # How long lsp_diagnostics waits for the server's diagnostics
    # publication after open/change before returning what it has.
    "lsp_diagnostics_wait_s":  5.0,
    # Attach a compact diagnostics block to a successful write/edit. A warm
    # server is used directly; a cold one is started in the background
    # (lsp_auto_warm_on_write) and the write waits at most 3 s for it.
    # Failures are silent - a broken/missing server never fails a write.
    "lsp_auto_diagnostics":    True,
    "lsp_auto_warm_on_write":  True,  # Start the language server in the background on the first edit, so diagnostics are ready sooner.
    # Output caps for the lsp_* tools (results per call).
    "lsp_max_diagnostics":     50,
    "lsp_max_results":         50,   # cap for locations/symbols/actions lists
    # Close a language server after this many idle seconds (0 = off). The
    # next lsp_* call restarts it lazily; keeps commit/RAM down in long
    # sessions where a server is used once and never again.
    "lsp_idle_timeout_s":      600,
    # Per-server MCP client call budgets: {"server-name": max calls per
    # rolling hour}. Absent/0 = unlimited (previous behavior).
    "mcp_server_budgets":      {},
    # [MEM] commit-charge snapshots at startup/load/evict/run-end.
    "mem_watch_enabled":       True,

    "soul_evolve_agent": {  # Model that rewrites the SOUL text from what was learned.
        "enabled":     False,
        "model": "",
        "temperature": 0.65,
        "max_tokens":  800,
    },
    "intent_agent": {  # Small model that detects what a message wants (tool, memory, SOUL) before the run.
        "enabled":     False,
        "model": "",
        "temperature": 0.1,
        "max_tokens":  400,
    },
    "exploration_agent": {  # Models that read the project before planning, one entry per explorer.
        "enabled": True,
        "model": "",
        "workers": [
            {"model": "", "ctx": 8192},
            {"model": "", "ctx": 8192},
        ],
    },
    "ctx_overrides": {  # Context size in tokens per role or model. The agent cards write the role values.
        "default": None,
        "roles": {},
        "models": {},
    },
}


# Pure internal bookkeeping / machine-only keys excluded from /settings/schema
# (kept in sync with deploy/settings_ui_exempt.txt).
SETTINGS_INTERNAL_KEYS = frozenset({
    "agents_user_model_choice",
    "agents_user_sampling_choice",
    "ask_user_throttle_pause_message",
    "automap_excluded",
    "automations_enabled",
    "duo_caps",
    "duo_runtime_profile",
    "duo_worker_slots",
    "models_dir",
    "plan_tracker_classifier",
    "prefetch_agent_avgs",
    "safe_profile_matrix_file",
    "safe_profile_policy",
    "server_port",
})

# Keys excluded from GET /settings/schema (internal bookkeeping + secrets/UI state).
SETTINGS_SCHEMA_EXCLUDED_KEYS = SETTINGS_INTERNAL_KEYS | frozenset({
    "git_token",
    "active_preset",
    "_thinking_before_chunking",
})

# Compact UI schema metadata overrides for Advanced/Engine settings and toggles.
# Keys not listed here infer type/default/description/group cleanly from DEFAULT_SETTINGS.
SETTINGS_UI_META = {
    "llama_kv_cache_type": {"group": "engine", "apply_mode": "next_load", "choices": ["q4_0", "q8_0", "f16"]},
    "llama_max_slots": {"group": "engine", "apply_mode": "restart", "min": 1, "max": 8, "step": 1},
    "llama_gpu_device": {"group": "engine", "apply_mode": "next_load", "min": 0, "max": 16, "step": 1},
    "llama_extra_args": {"group": "engine", "apply_mode": "next_load"},
    "llama_update_channel": {"group": "engine", "apply_mode": "restart", "choices": ["latest", "pinned"]},
    "gpu_backend": {"group": "engine", "apply_mode": "restart", "choices": ["", "vulkan", "cuda", "rocm", "cpu"]},
    "llama_mlock": {"group": "engine", "apply_mode": "next_load"},
    "llama_mlock_skip_large_moe": {"group": "engine", "apply_mode": "next_load"},
    "llama_gpu_layers_auto": {"group": "engine", "apply_mode": "next_load"},
    "llama_fit": {"group": "engine", "apply_mode": "next_load"},
    "llama_fit_target_mib": {"group": "engine", "apply_mode": "next_load", "min": 0, "max": 8192, "step": 64},
    "llama_vk_disable_host_visible_vidmem": {"group": "engine", "apply_mode": "next_load"},
    "llama_cache_reuse": {"group": "engine", "apply_mode": "next_load", "min": 0, "max": 4096, "step": 64},
    "llama_cache_ram_mib": {"group": "engine", "apply_mode": "next_load", "min": 0, "max": 32768, "step": 256},
    "llama_ctx_checkpoints": {"group": "engine", "apply_mode": "next_load", "min": 0, "max": 64, "step": 1},
    "duo_ubatch": {"group": "engine", "apply_mode": "next_load", "min": 64, "max": 4096, "step": 32},
    "duo_ubatch_moe": {"group": "engine", "apply_mode": "next_load", "min": -1, "max": 4096, "step": 32},
    "moe_cache_mib": {"group": "engine", "apply_mode": "next_load", "min": 0, "max": 16384, "step": 128},
    "spec_decode_mode": {"group": "spec_decode", "apply_mode": "next_load", "choices": ["auto", "off"]},
    "mtp_draft_n_max": {"group": "spec_decode", "apply_mode": "next_load", "min": 1, "max": 4, "step": 1},
    "mtp_draft_p_min": {"group": "spec_decode", "apply_mode": "next_load", "min": 0.0, "max": 0.95, "step": 0.05},
    "dflash_draft_p_min": {"group": "spec_decode", "apply_mode": "next_load", "min": 0.0, "max": 0.95, "step": 0.05},
    "total_vram_mib_override": {"group": "vram", "apply_mode": "live", "min": 0, "max": 262144, "step": 256},
    "vram_preflight_margin_mib": {"group": "vram", "apply_mode": "live", "min": 0, "max": 8192, "step": 64},
    "vram_budget_gb": {"group": "vram", "apply_mode": "live", "min": 1.0, "max": 256.0, "step": 0.5},
    "vram_preflight_gate": {"group": "vram", "apply_mode": "live"},
    "vram_refresh_interval_s": {"group": "vram", "apply_mode": "live", "min": 1, "max": 300, "step": 1},
    "duo_compress_mode": {"group": "compression", "apply_mode": "live", "choices": ["auto", "mask_only", "partial", "full"]},
    "duo_compress_threshold": {"group": "compression", "apply_mode": "live", "min": 0, "max": 262144, "step": 512},
    "duo_compress_overflow_reserve": {"group": "compression", "apply_mode": "live", "min": 0, "max": 16384, "step": 256},
    "duo_mask_before_compress": {"group": "compression", "apply_mode": "live"},
    "duo_partial_compression": {"group": "compression", "apply_mode": "live"},
    "duo_compress_local_only": {"group": "compression", "apply_mode": "live"},
    "default_unprofiled_sampling": {"group": "sampling", "apply_mode": "live"},
    "duo_tool_sandbox": {"group": "sandbox", "apply_mode": "live"},
    "duo_tool_sandbox_max_mem_mb": {"group": "sandbox", "apply_mode": "live", "min": 0, "max": 65536, "step": 256},
    "duo_tool_sandbox_max_procs": {"group": "sandbox", "apply_mode": "live", "min": 0, "max": 1024, "step": 8},
    "duo_tool_sandbox_max_cpu_s": {"group": "sandbox", "apply_mode": "live", "min": 0, "max": 3600, "step": 10},
    "run_bash_shell": {"group": "sandbox", "apply_mode": "live", "choices": ["auto", "bash", "powershell"]},
    "read_guard_enabled": {"group": "sandbox", "apply_mode": "live"},
    "duo_deep_retrieval": {"group": "retrieval", "apply_mode": "live"},
    "duo_deep_retrieval_max_files": {"group": "retrieval", "apply_mode": "live", "min": 1, "max": 32, "step": 1},
    "duo_deep_retrieval_max_chars": {"group": "retrieval", "apply_mode": "live", "min": 500, "max": 20000, "step": 250},
    "duo_index_max_files": {"group": "retrieval", "apply_mode": "live", "min": 100, "max": 20000, "step": 100},
    "duo_index_max_depth": {"group": "retrieval", "apply_mode": "live", "min": 1, "max": 16, "step": 1},
    "duo_context_budget_chars": {"group": "retrieval", "apply_mode": "live", "min": 2000, "max": 32000, "step": 500},
    "duo_auto_test_on_edit": {"group": "testing", "apply_mode": "live"},
    "duo_auto_test_max_per_run": {"group": "testing", "apply_mode": "live", "min": 1, "max": 20, "step": 1},
    "duo_auto_test_timeout": {"group": "testing", "apply_mode": "live", "min": 10, "max": 180, "step": 5},
    "duo_selective_tests": {"group": "testing", "apply_mode": "live"},
    "duo_tool_thinking_budget_cap": {"group": "agentic", "apply_mode": "live", "min": 0, "max": 32768, "step": 128},
    "duo_concise_write_thinking": {"group": "agentic", "apply_mode": "live"},
    "duo_coder_tool_tier": {"group": "agentic", "apply_mode": "live", "choices": ["lean", "core", "full"]},
    "reasoning_effort": {"group": "agentic", "apply_mode": "live", "choices": ["auto", "none", "on", "minimal", "low", "medium", "high", "max"]},
    "planner_reasoning_effort": {"group": "agentic", "apply_mode": "live", "choices": ["auto", "none", "on", "minimal", "low", "medium", "high", "max"]},
    "duo_coder_after_run": {"group": "agentic", "apply_mode": "live", "choices": ["keep", "evict"]},
    "direct_tools_tier": {"group": "agentic", "apply_mode": "live", "choices": ["off", "readonly", "research", "python", "mcp", "full"]},
    "direct_workspace_mode": {"group": "agentic", "apply_mode": "live", "choices": ["temp", "workspace", "unlocked"]},
    "mode": {"group": "general", "apply_mode": "live", "choices": ["auto", "chat", "pipeline", "code_duo"]},
    "ui_low_vram_app_window": {"group": "general", "apply_mode": "restart"},
    "ui_quickstart_done": {"group": "general", "apply_mode": "live"},
    "ui_thinking_blocks": {"group": "general", "apply_mode": "live", "choices": ["auto", "open", "closed"]},
    "vision_mmproj_always": {"group": "vision", "apply_mode": "next_load"},
    "vision_agent_mode": {"group": "vision", "apply_mode": "live", "choices": ["sequential", "parallel"]},
    "routing_decider": {"group": "routing", "apply_mode": "live", "choices": ["auto", "off", "shadow", "on"]},
    "routing_judge": {"group": "routing", "apply_mode": "live", "choices": ["off", "shadow", "on"]},
    "routing_planner": {"group": "routing", "apply_mode": "live", "choices": ["auto", "heuristic", "decider", "judge", "always", "never"]},
    "stt_direct_audio": {"group": "voice", "apply_mode": "live"},
    "duplex_enabled": {"group": "voice", "apply_mode": "live"},
    "duplex_model": {"group": "voice", "apply_mode": "live"},
    "stt_custom_url": {"group": "voice", "apply_mode": "live"},
    "stt_custom_model": {"group": "voice", "apply_mode": "live"},
    "tts_backend": {"group": "voice", "apply_mode": "live", "choices": ["pocket", "woof", "audio_slot", "custom_http"]},
    "tts_custom_url": {"group": "voice", "apply_mode": "live"},
    "tts_custom_model": {"group": "voice", "apply_mode": "live"},
    "tts_custom_voice": {"group": "voice", "apply_mode": "live"},
    "telegram_result_mode": {"group": "telegram", "apply_mode": "live", "choices": ["both", "text", "voice"]},
    "telegram_approval_mode": {"group": "telegram", "apply_mode": "live", "choices": ["deny", "ask", "off"]},
    "git_tools_enabled": {"group": "git", "apply_mode": "live", "choices": ["auto", "true", "false"]},
    "git_model_push_policy": {"group": "git", "apply_mode": "live", "choices": ["off", "ask", "auto"]},
    "debug_api_enabled": {"group": "debug", "apply_mode": "restart"},
    "debug_dump_request": {"group": "debug", "apply_mode": "live"},
    "mem_watch_enabled": {"group": "debug", "apply_mode": "live"},
    "skills_thinking": {"group": "soul", "apply_mode": "live", "choices": ["off", "low", "medium", "high"]},
}

