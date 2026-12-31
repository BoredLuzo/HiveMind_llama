"""Master regression runner.

Runs all standalone regression suites (tests/test_*.py) in one go and forces
exit 1 on any failure - so fixed behaviors do not silently regress. Each suite
is a standalone script with `sys.exit(0|1)`. If a suite file is missing, it
counts as FAIL.

Run:
    python tests/run_regressions.py            # all suites (6 workers)
    python tests/run_regressions.py --only stuck_bash   # name filter (substring)
    python tests/run_regressions.py --jobs 1   # strict sequential
    python tests/run_regressions.py --changed  # only suites plausibly affected
                                               # by the current working-tree changes
    python tests/run_regressions.py --changed-list                 # dry-run: print selection
    python tests/run_regressions.py --changed --changed-ref v1.5.5 # widen the diff
    python tests/run_regressions.py --flake-report [N]  # flake stats over the last N runs
    python tests/run_regressions.py --include-quarantined  # also run quarantined suites

Temp files: see tests/_test_tmp.py (HIVEMIND_TEST_TMP moves them elsewhere).
"""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests._silent_choice import (  # noqa: E402
    ensure_silent_choice_dir,
    prepend_silent_choice_to_path,
)
from tests._test_tmp import child_env, make_run_tmp, remove_tree, tmp_root  # noqa: E402

# FLAKE HISTORY (B9, 2026-11-07): every run appends pass/fail/duration per
# suite to a local, git-ignored file. `--flake-report` reads it; a suite that
# keeps flipping is added to quarantine.json instead of being retried, so a
# flake cannot hide behind a retry. Neither file ships in the release ZIP.
_HISTORY_FILE = ROOT / "tests" / ".regression_history.json"
_QUARANTINE_FILE = ROOT / "tests" / "quarantine.json"
_HISTORY_KEEP = 30  # runs kept; ~330 suites each, still a small JSON file

# (name, relPath, timeout seconds) - only actually present tests.
SUITES = [
    ("schema_truth",              "tests/test_schema_truth.py",                  60),
    ("budgets",                   "tests/test_budgets.py",                       60),
    ("prefix_stability",          "tests/test_prefix_stability.py",              60),
    ("chunk_resume",              "tests/test_chunk_resume.py",                  60),
    ("testmap",                   "tests/test_testmap.py",                       60),
    ("audit_b",                   "tests/test_audit_b.py",                       60),
    ("ux_quickwins",              "tests/test_ux_quickwins.py",                  60),
    ("duo_e2e_smoke",             "tests/test_duo_e2e_smoke.py",                120),
    ("duo_stop",                  "tests/test_duo_stop.py",                     120),
    ("run_stats",                 "tests/test_run_stats.py",                     60),
    ("preset_autoload_guard",     "tests/test_preset_autoload_guard.py",         60),
    ("debug_dump",                "tests/test_debug_dump.py",                    60),
    ("steer_card",                "tests/test_steer_card.py",                    60),
    ("reaudit_polish",            "tests/test_reaudit_polish.py",                60),
    ("compression_plan_anchor",   "tests/test_compression_plan_anchor.py",     120),
    ("feature_search_core",       "tests/test_feature_search_core.py",          60),
    ("transcript_glob",           "tests/test_transcript_glob.py",              60),

    ("compress_plan_reinject",    "tests/test_compress_plan_reinject.py",      120),
    ("destructive_gate",          "tests/test_destructive_gate.py",            120),
    ("direct_tools",              "tests/test_direct_tools.py",                120),
    ("duo_core_tier",             "tests/test_duo_core_tier.py",                30),
    ("direct_pause_steer",        "tests/test_direct_pause_steer.py",            60),
    ("loop_detect_run_bash",      "tests/test_loop_detect_run_bash.py",        120),
    ("models_registry",           "tests/test_models_registry.py",              60),
    ("safe_profile_choice",       "tests/test_safe_profile_choice.py",          60),
    ("linux_paths",               "tests/test_linux_paths.py",                  60),
    ("tool_error_taxonomy",       "tests/test_tool_error_taxonomy.py",          60),
    ("tool_arg_schemas",          "tests/test_tool_arg_schemas.py",             60),
    ("run_audit",                 "tests/test_run_audit.py",                    60),
    ("workspace_guards",          "tests/test_workspace_guards.py",             60),
    ("workspace_provenance",      "tests/test_workspace_provenance.py",         60),
    ("fuzzy_autojunk",            "tests/test_fuzzy_autojunk.py",               60),
    ("chats_ws_guard",            "tests/test_chats_ws_guard.py",               60),
    ("read_after_write",          "tests/test_read_after_write.py",             60),
    ("run_bash_shell_hint",       "tests/test_run_bash_shell_hint.py",          60),
    ("update_zip_layout",         "tests/test_update_zip_layout.py",           120),
    ("restored_caps_truth",       "tests/test_restored_caps_truth.py",          60),
    ("mtp_off_switch",            "tests/test_mtp_off_switch.py",               90),
    ("git_tool_gating",           "tests/test_git_tool_gating.py",              60),
    ("cpt_probe",                 "tests/test_cpt_probe.py",                    60),
    ("skip_trap",                 "tests/test_skip_trap.py",                    60),
    ("tool_feedback",             "tests/test_tool_feedback.py",                60),
    ("schema_fit_paths",          "tests/test_schema_fit_paths.py",             60),
    ("wedge_ctx",                 "tests/test_wedge_ctx.py",                    60),
    ("wedge_ui_toggle",           "tests/test_wedge_ui_toggle.py",              60),
    ("until_finished_completion", "tests/test_until_finished_completion.py",    30),
    ("bg_poll_loop",              "tests/test_bg_poll_loop.py",                  30),
    ("browser_local_and_honesty", "tests/test_browser_local_and_honesty.py",    30),
    ("duo_loop_guards",           "tests/test_duo_loop_guards.py",              30),
    ("coverage_setup",            "tests/test_coverage_setup.py",               30),
    ("tool_loop_nonstream",       "tests/test_tool_loop_nonstream.py",          30),
    ("agentic_5xx_policy",        "tests/test_agentic_5xx_policy.py",           30),
    ("image_error_recovery",      "tests/test_image_error_recovery.py",         30),
    ("loop_tolerance",            "tests/test_loop_tolerance.py",               30),
    ("tool_loop_phase_mode",      "tests/test_tool_loop_phase_mode.py",         30),
    ("project_state_behavior",    "tests/test_project_state_behavior.py",        60),
    ("background_behavior",       "tests/test_background_behavior.py",           60),
    ("log_noise_behavior",        "tests/test_log_noise_behavior.py",            60),
    ("keep_awake_behavior",       "tests/test_keep_awake_behavior.py",           60),
    ("testmap_behavior",          "tests/test_testmap_behavior.py",              60),
    ("manager_health_behavior",   "tests/test_manager_health_behavior.py",       60),
    ("compression_behavior",      "tests/test_compression_behavior.py",          90),
    ("chat_route_decision_behavior", "tests/test_chat_route_decision_behavior.py", 60),
    ("tool_descriptions",         "tests/test_tool_descriptions.py",            60),
    ("live_findings",             "tests/test_live_findings.py",                60),
    ("content_budget_tokens",     "tests/test_content_budget_tokens.py",        60),
    ("preflight_evict_guard",      "tests/test_preflight_evict_guard.py",      60),
    ("coder_after_run",           "tests/test_coder_after_run.py",           60),
    ("inline_think_format",        "tests/test_inline_think_format.py",        60),
    ("installer_uv_path",         "tests/test_installer_uv_path.py",         60),
    ("run_bash_drive_paths",       "tests/test_run_bash_drive_paths.py",      60),
    ("test_detection_fallback",   "tests/test_test_detection_fallback.py",   60),
    ("install_package_errors",    "tests/test_install_package_errors.py",    60),
    ("harness_stats",             "tests/test_harness_stats.py",             60),
    ("readme_currency",           "tests/test_readme_currency.py",           60),
    ("searxng_bat",                "tests/test_searxng_bat.py",               90),
    ("workspace_cpu_guards",       "tests/test_workspace_and_cpu_guards.py",   30),
    ("stt_engine",               "tests/test_stt_engine.py",                 60),
    ("stt_audio",                "tests/test_stt_audio.py",                  90),
    ("stt_server",               "tests/test_stt_server.py",                 60),
    ("voice_card",               "tests/test_voice_card.py",                 45),
    ("voice_card_page",          "tests/test_voice_card_page.py",            60),
    ("websearch_quality",         "tests/test_websearch_quality.py",          60),
    ("coder_briefing",            "tests/test_coder_briefing.py",             30),
    ("tts_audio",                 "tests/test_tts_audio.py",                  60),
    ("tts_engine",                "tests/test_tts_engine.py",                 90),
    ("tts_woof",                  "tests/test_tts_woof.py",                   60),
    ("tts_server",                "tests/test_tts_server.py",                 45),
    ("gateway_voice",             "tests/test_gateway_voice.py",              45),
    ("gateway_voice_out",         "tests/test_gateway_voice_out.py",          30),
    ("tool_registry_consistency",  "tests/test_tool_registry_consistency.py",  30),
    ("injection_budget",          "tests/test_injection_budget.py",             60),
    ("vision_strict",             "tests/test_vision_strict.py",                60),
    ("env_check",                 "tests/test_env_check.py",                   120),
    ("port_check",                "tests/test_port_check.py",                   60),
    ("update_prune",              "tests/test_update_prune.py",                120),
    ("update_flow_audit",         "tests/test_update_flow_audit.py",           180),
    ("bind_guard",                "tests/test_bind_guard.py",                   60),
    ("decider_cache",             "tests/test_decider_cache.py",                60),
    ("decider_unload",            "tests/test_decider_unload.py",               60),
    ("tool_budgets",              "tests/test_tool_budgets.py",                 60),
    ("ctx_budget",                "tests/test_ctx_budget.py",                   60),
    ("dispatch_smoke",            "tests/test_dispatch_smoke.py",               60),
    ("destructive_python",        "tests/test_destructive_python.py",           60),
    ("execute_tool_round",        "tests/test_execute_tool_round.py",           60),
    ("ctx_lru_invalidation",      "tests/test_ctx_lru_invalidation.py",          60),
    ("planner_connect_recovery",  "tests/test_planner_connect_recovery.py",    120),
    ("planner_thinking_cap",      "tests/test_planner_thinking_cap.py",        120),
    ("error_rollup",              "tests/test_error_rollup.py",                  60),
    ("repomap_pin",               "tests/test_repomap_pin.py",                   60),
    ("static_repomap",            "tests/test_static_repomap.py",                60),
    ("toolcall_sanitize",         "tests/test_toolcall_sanitize.py",             60),
    ("ctx_fit_and_floor_guard",   "tests/test_ctx_fit_and_floor_guard.py",       60),
    ("write_guard_and_explore_truth", "tests/test_write_guard_and_explore_truth.py", 60),
    ("noop_hint_and_zero_lines",  "tests/test_noop_hint_and_zero_lines.py",       60),
    ("gguf_tag_pinning",       "tests/test_gguf_tag_pinning.py",               60),
    ("mmproj_specs",           "tests/test_mmproj_specs.py",                    30),
    ("git_gate",               "tests/test_git_gate.py",                        120),
    ("chat_blobs",             "tests/test_chat_blobs.py",                      60),
    ("chat_real_roundtrip",    "tests/test_chat_real_roundtrip.py",             60),
    ("history_source",         "tests/test_history_source.py",                  60),
    ("image_plan",             "tests/test_image_plan.py",                      60),
    ("image_context",          "tests/test_image_context.py",                   60),
    ("approval_timeout",       "tests/test_approval_timeout.py",                 60),
    ("chat_concurrency",       "tests/test_chat_concurrency.py",                 90),
    ("bat_encoding",           "tests/test_bat_encoding.py",                     30),
    ("native_lib_check",       "tests/test_native_lib_check.py",               60),
    ("websearch_budget_stop",  "tests/test_websearch_budget_stop.py",          60),
    ("toolgen_stream_card",    "tests/test_toolgen_stream_card.py",            60),
    ("error_cap_decay",        "tests/test_error_cap_decay.py",                60),
    ("action_approval",        "tests/test_action_approval.py",                60),
    ("ask_user_auto_proceed",  "tests/test_ask_user_auto_proceed.py",          60),
    ("run_python_encoding",    "tests/test_run_python_encoding.py",            60),
    ("browser_blocked_dedup",  "tests/test_browser_blocked_dedup.py",          60),
    ("appjs_error_net",        "tests/test_appjs_error_net.py",                60),
    ("edit_tool_layer",        "tests/test_edit_tool_layer.py",                120),
    ("wedge_handoff",          "tests/test_wedge_handoff.py",                 120),
    ("tools_audit_fixes",      "tests/test_tools_audit_fixes.py",             120),
    ("output_reserve",         "tests/test_output_reserve.py",                  60),
    ("ctx_guard",              "tests/test_ctx_guard.py",                       60),
    ("planner_model_persist",  "tests/test_planner_model_persist.py",           60),
    ("read_only_detect",       "tests/test_read_only_detect.py",                60),
    ("search_code_loop_exempt", "tests/test_search_code_loop_exempt.py",         60),
    ("tool_arg_compact",       "tests/test_tool_arg_compact.py",                60),
    ("lint",                   "tests/test_lint.py",                            60),
    ("no_new_silent_excepts",  "tests/test_no_new_silent_excepts.py",           60),
    ("no_personal_context",    "tests/test_no_personal_context.py",         45),
    ("updater_optionals",      "tests/test_updater_optionals.py",           90),
    ("default_config",         "tests/test_default_config.py",             30),
    ("read_aloud_routing",     "tests/test_read_aloud_routing.py",        20),
    ("bat_block_parens",       "tests/test_bat_block_parens.py",           20),
    ("lfm3_tool_calls",        "tests/test_lfm3_tool_calls.py",            20),
    ("insights_per_project",   "tests/test_insights_per_project.py",       30),
    ("skills_import",          "tests/test_skills_import.py",              30),
    ("safety_review_fixes",    "tests/test_safety_review_fixes.py",        30),
    ("coder_plan_dup_guard",   "tests/test_coder_plan_dup_guard.py",        20),
    ("preseed_context",        "tests/test_preseed_context.py",            30),
    ("taint",                  "tests/test_taint.py",                      20),
    ("compress_local_only",    "tests/test_compress_local_only.py",             60),
    ("thinking_compression",   "tests/test_thinking_compression.py",            60),
    ("review_fixes",           "tests/test_review_fixes.py",                    120),
    ("speed_render_fixes",     "tests/test_speed_render_fixes.py",              60),
    ("chat_code_and_stream",   "tests/test_chat_code_and_stream.py",            60),
    ("spawn_probe_caches",     "tests/test_spawn_probe_caches.py",              60),
    ("lsp_first_and_kv_cache", "tests/test_lsp_first_and_kv_cache.py",          60),
    ("history_reinject",       "tests/test_history_reinject.py",                60),
    ("chat_prompt_stable",     "tests/test_chat_prompt_stable.py",              60),
    ("pre_explore_globals",  "tests/test_pre_explore_globals.py",     25),
    ("installer_coreutils", "tests/test_installer_coreutils.py",      20),
    ("installer_download_skip", "tests/test_installer_download_skip.py",     40),
    ("installer_labels", "tests/test_installer_labels.py",             20),
    ("installer_settings_writer", "tests/test_installer_settings_writer.py", 30),
    ("installer_sim", "tests/test_installer_sim.py",                 180),
    ("installer_hardening", "tests/test_installer_hardening.py",      60),
    ("linux_parity",        "tests/test_linux_parity.py",             30),
    ("shell_env",           "tests/test_shell_env.py",               20),
    ("follow_ui",           "tests/test_follow_ui.py",               30),
    ("gateway_followup",    "tests/test_gateway_followup.py",        60),
    ("gateway_show",        "tests/test_gateway_show.py",            60),
    ("effort_numbers",      "tests/test_effort_numbers.py",          60),
    ("unknown_models",      "tests/test_unknown_models.py",          60),
    ("post_run_model",      "tests/test_post_run_model.py",          20),
    ("tts_broken_engine",    "tests/test_tts_broken_engine.py",       30),
    ("feature_search_coverage", "tests/test_feature_search_coverage.py",    40),
    ("ui_context_card",     "tests/test_ui_context_card.py",         20),
    ("vram_guard_lfm",      "tests/test_vram_guard_lfm.py",          20),
    ("model_catalog",      "tests/test_model_catalog.py",           20),
    ("command_flow",       "tests/test_gateway_command_flow.py",    40),
    ("auto_decider_guard",  "tests/test_auto_decider_guard.py",      20),
    ("voice_decider",       "tests/test_voice_decider.py",           30),
    ("mcp_hardening",       "tests/test_mcp_hardening.py",           60),
    ("router_exports",     "tests/test_router_exports.py",          20),
    ("editor_injection",    "tests/test_editor_injection.py",        20),
    ("editor_context",      "tests/test_editor_context.py",          20),
    ("routing_decider",     "tests/test_routing_decider.py",         15),
    ("token_stats",          "tests/test_token_stats_by_model.py",       15),
    ("prefill_metrics",      "tests/test_prefill_metrics.py",            20),
    ("custom_engine_denylist", "tests/test_custom_engine_denylist.py",   15),
    ("linux_install_tools",  "tests/test_linux_install_tools.py",      30),
    ("write_hang",            "tests/test_write_hang_bounded.py",       20),
    ("verify_gate",           "tests/test_verify_gate.py",               15),
    ("audit_fixes",           "tests/test_audit_fixes_lock_debug.py",      30),
    ("deep_audit_fixes",      "tests/test_deep_audit_fixes.py",            30),
    ("custom_voice_engines",  "tests/test_custom_voice_engines.py",        30),
    ("perf_metrics_accuracy", "tests/test_perf_metrics_accuracy.py",       30),
    ("presets_bom",            "tests/test_presets_bom.py",                     30),
    ("preset_never_keys",      "tests/test_preset_never_keys_apply.py",          30),
    ("preset_agent_merge",     "tests/test_preset_agent_merge.py",               30),
    ("preset_judge_warmup",    "tests/test_preset_judge_warmup.py",               30),
    ("preset_snapshot",        "tests/test_preset_snapshot_complete.py",    30),
    ("browser_fileserve",      "tests/test_browser_fileserve.py",               30),
    ("partial_cut",            "tests/test_partial_cut.py",                     30),
    ("memory_routing",         "tests/test_memory_routing.py",                  30),
    ("gateway_auth",           "tests/test_gateway_auth.py",                    60),
    ("gateway_send",           "tests/test_gateway_send.py",                    60),
    ("gateway_redaction",      "tests/test_gateway_redaction.py",               60),
    ("gateway_state",          "tests/test_gateway_state.py",                   60),
    ("gateway_config",         "tests/test_gateway_config.py",                  60),
    ("gateway_render",         "tests/test_gateway_render.py",                  60),
    ("gateway_lint_gate",      "tests/test_gateway_lint_gate.py",               60),
    ("gateway_state_path",     "tests/test_gateway_state_path.py",              60),
    ("gateway_bridge",         "tests/test_gateway_bridge.py",                  60),
    ("gateway_images",         "tests/test_gateway_images.py",                  40),
    ("documents",              "tests/test_documents.py",                    40),
    ("gateway_commands2",      "tests/test_gateway_commands2.py",               60),
    ("send_file",              "tests/test_send_file.py",                       60),
    ("gateway_transport",      "tests/test_gateway_transport.py",               60),
    ("gateway_confinement",    "tests/test_gateway_confinement.py",             90),
    ("webfetch_guard",         "tests/test_webfetch_guard.py",                  60),
    ("csrf_host_guard",        "tests/test_csrf_host_guard.py",                 60),
    ("gateway_supervisor",     "tests/test_gateway_supervisor.py",              60),
    ("phone_restriction",      "tests/test_phone_restriction.py",               60),
    ("verification_honesty",   "tests/test_verification_honesty.py",          60),
    ("profile_launch_flags",   "tests/test_profile_launch_flags.py",         60),
    ("model_filter",            "tests/test_model_filter.py",                  30),
    ("preset_prompts_refix",    "tests/test_preset_prompts_refix.py",          30),
    ("preset_prompt_roles",     "tests/test_preset_prompt_roles.py",           40),
    ("mcp_audit_fixes",         "tests/test_mcp_audit_fixes.py",               60),
    ("mcp_client",              "tests/test_mcp_client.py",                    150),
    ("mcp_client_budgets",      "tests/test_mcp_client_budgets.py",             90),
    ("write_folder_hint",      "tests/test_write_folder_hint.py",         20),
    ("settings_atomic",       "tests/test_settings_atomic.py",            40),
    ("branch_model",           "tests/test_branch_model.py",              20),
    ("planner_scaffold_guard", "tests/test_planner_scaffold_guard.py",    30),
    ("shell_chain_guard",    "tests/test_shell_chain_guard.py",         30),
    ("chunking_fixes",         "tests/test_chunking_fixes.py",               60),
    ("split_audit_fixes",      "tests/test_split_audit_fixes.py",           60),
    ("git_init_clone",        "tests/test_git_init_clone.py",               180),
    ("chunk_render_no_write",  "tests/test_chunk_render_no_write_pin.py",      30),
    ("chunk_test_invariant",   "tests/test_chunk_test_invariant.py",           30),
    ("settings_foreign_write", "tests/test_settings_foreign_write_warning.py", 30),
    ("git_ws_guard_init",      "tests/test_git_ws_guard_and_init.py",          150),
    ("ws_guards_chats_skills", "tests/test_ws_guards_chats_skills.py",         60),
    ("tts_start_decay",        "tests/test_tts_start_decay_pin.py",            30),
    ("audit_architecture_fixes", "tests/test_audit_architecture_fixes.py",     40),
    ("manager_lock",            "tests/test_manager_lock.py",                  30),
    ("find_loaded_race",        "tests/test_find_loaded_race.py",              30),
    ("git_clone_cleanup",       "tests/test_git_clone_cleanup.py",              90),
    ("cron",                    "tests/test_cron.py",                           60),
    ("mmproj_fallback",         "tests/test_mmproj_fallback.py",                60),
    ("tree_scout_workspace",    "tests/test_tree_scout_workspace.py",           60),
    ("wait_ready",              "tests/test_wait_ready.py",                     60),
    ("chat_search",             "tests/test_chat_search.py",                  60),
    ("compression_plan_survival", "tests/test_compression_plan_survival.py",   60),
    ("smoke_harness",           "tests/test_smoke_harness.py",                 60),
    ("vision_gate",             "tests/test_vision_gate.py",                   60),
    ("steer_images",            "tests/test_steer_images.py",                  60),
    ("log_archive",             "tests/test_log_archive.py",                   30),
    ("load_mode_ram_guard",     "tests/test_load_mode_ram_guard.py",           60),
    ("35b_perf_levers",         "tests/test_35b_perf_levers.py",               60),
    ("load_preflight",          "tests/test_load_preflight.py",                60),
    ("preflight_failclosed",    "tests/test_preflight_failclosed.py",          60),
    ("langrun_guard_failclosed", "tests/test_langrun_guard_failclosed.py",     30),
    ("ctx_full_storm",          "tests/test_ctx_full_storm.py",               30),
    ("perf_logging",           "tests/test_perf_logging.py",                30),
    ("duo_ubatch",             "tests/test_duo_ubatch.py",                  30),
    ("cmd_flags",              "tests/test_cmd_flags.py",                  30),
    ("preflight_matrix",       "tests/test_preflight_matrix.py",           60),
    ("groot_profile",          "tests/test_groot_profile.py",               30),
    ("duo_split_integrity",    "tests/test_duo_split_integrity.py",        30),
    ("duo_round_gate",         "tests/test_duo_round_gate.py",             30),
    ("duo_finish_round",       "tests/test_duo_finish_round.py",           30),
    ("truncated_write_salvage", "tests/test_truncated_write_salvage.py",   30),
    ("duo_ctx_meter",          "tests/test_duo_ctx_meter.py",              30),
    ("duo_ctx_shrink",         "tests/test_duo_ctx_shrink.py",             30),
    ("duo_coder_post_wait",    "tests/test_duo_coder_post_wait.py",         30),
    ("duo_explore_gate",       "tests/test_duo_explore_gate.py",           30),
    ("cache_budget",           "tests/test_cache_budget.py",               30),
    ("tail_cap",               "tests/test_tail_cap.py",                    30),
    ("compression_empty_summary", "tests/test_compression_empty_summary.py", 30),
    ("vram_profile_sizing",     "tests/test_vram_profile_sizing.py",       30),
    ("tool_call_miss_log",      "tests/test_tool_call_miss_log.py",         30),
    ("tool_round_default",      "tests/test_tool_round_default.py",         30),
    ("runtime_flags",           "tests/test_runtime_flags.py",              60),
    ("mcp_security_gate",       "tests/test_mcp_security_gate.py",          60),
    ("mcp_phase2",              "tests/test_mcp_phase2.py",                 120),
    ("mcp_2025",                "tests/test_mcp_2025.py",                    120),
    ("mcp_2026",                "tests/test_mcp_2026.py",                     30),
    ("lsp_client",              "tests/test_lsp_client.py",                  90),
    ("lsp_tools",               "tests/test_lsp_tools.py",                   60),
    ("lsp_real_pyright",        "tests/test_lsp_real_pyright.py",            120),
    ("lsp_real_rust",           "tests/test_lsp_real_rust.py",               180),
    ("update_check",            "tests/test_update_check.py",                30),
    ("compression_whole_drop",  "tests/test_compression_whole_drop.py",      30),
    ("mem_watch",               "tests/test_mem_watch.py",                   30),
    ("worker_warm_pin",         "tests/test_worker_warm_pin.py",             30),
    # audit 2026-11-03 P0 coverage
    ("write_file_crlf",         "tests/test_write_file_crlf.py",             30),
    ("mcp_secret_guard",        "tests/test_mcp_secret_guard.py",            60),
    ("approval_no_run_id",      "tests/test_approval_no_run_id.py",          20),
    ("git_consolidate_scope",   "tests/test_git_consolidate_scope.py",       240),
    ("git_commit_scope",        "tests/test_git_commit_scope.py",           240),
    ("settings_ui",             "tests/test_settings_ui.py",                 20),
    ("settings_split",          "tests/test_settings_split.py",              10),
    ("tool_args_nonobject",     "tests/test_tool_args_nonobject.py",         20),
    ("tool_python_interpreter", "tests/test_tool_python_interpreter.py",     60),
    ("scheduler_core",          "tests/test_scheduler_core.py",              30),
    ("cron_proxy",              "tests/test_cron_proxy.py",                  20),
    ("multi_quant_models",      "tests/test_multi_quant_models.py",          30),
    ("model_registry_audit",    "tests/test_model_registry_audit.py",        30),
    ("max_rounds_truth",        "tests/test_max_rounds_truth.py",            20),
    ("backend_slot_invariants", "tests/test_backend_slot_invariants.py",     20),
    ("manager_vram_lock",       "tests/test_manager_vram_lock.py",           30),
    ("unpin_resolution",        "tests/test_unpin_resolution.py",            30),
    ("undo_last",               "tests/test_undo_last.py",                   60),
    ("damaged_state_files",     "tests/test_damaged_state_files.py",         60),
    ("chat_save",               "tests/test_chat_save.py",                   90),
    ("setup_while_running",     "tests/test_setup_while_running.py",         60),
    ("write_keeps_foreign_content", "tests/test_write_keeps_foreign_content.py", 30),
    ("settings_roundtrip",      "tests/test_settings_roundtrip.py",          20),
    ("model_download_integrity", "tests/test_model_download_integrity.py",   60),
    ("pause_state_sanitized",   "tests/test_pause_state_sanitized.py",       20),
    ("gate_redaction",          "tests/test_gate_redaction.py",              20),
    ("inflight_age",            "tests/test_inflight_age.py",                20),
    ("mcp_write_without_run_id", "tests/test_mcp_write_without_run_id.py",   30),
    ("posix_run_bash",          "tests/test_posix_run_bash.py",              30),
    ("claim_path_normalize",    "tests/test_claim_path_normalize.py",        20),
    ("memory_request_detector", "tests/test_memory_request_detector.py",     20),
    ("pause_registry",          "tests/test_pause_registry.py",              20),
    ("telegram_split",          "tests/test_telegram_split.py",              20),
    ("safe_profile_models",     "tests/test_safe_profile_models.py",         20),
    ("preset_token_scrub",      "tests/test_preset_token_scrub.py",          20),
    ("gpu_backend",             "tests/test_gpu_backend.py",                 30),
    ("path_case",               "tests/test_path_case.py",                   20),
    ("moe_cache",               "tests/test_moe_cache.py",                   20),
    ("fit_flags",               "tests/test_fit_flags.py",                   20),
    ("loader_audit",            "tests/test_loader_audit_2026_11_03.py",     30),
    ("agentic_audit",           "tests/test_agentic_audit_2026_11_03.py",    30),
    ("slow_client_bad_input",   "tests/test_slow_client_and_bad_input.py",   60),
    ("audit_fixes_p0",          "tests/test_audit_fixes_2026_11_03.py",       30),
    ("audit_v181_paket_a",      "tests/test_audit_v181_paket_a.py",           60),
    ("audit_v181_paket_b",      "tests/test_audit_v181_paket_b.py",           60),
    ("audit_v181_paket_c",      "tests/test_audit_v181_paket_c.py",           60),
    ("lsp_security",            "tests/test_lsp_security.py",                20),
    # D-package behavior coverage (2026-11-07 audit)
    ("updater_behavior",        "tests/test_updater_behavior.py",           180),
    ("chat_vision_pre",         "tests/test_chat_vision_pre.py",             60),
    ("llama_start_phases",      "tests/test_llama_start_phases.py",          90),
    # B9 runner mechanics (flake history/quarantine/changed patterns)
    ("regression_runner_b9",    "tests/test_regression_runner_b9.py",        30),
    # B8 helper coverage for the weakest core modules
    ("pipeline_runner_helpers", "tests/test_pipeline_runner_helpers.py",     30),
    ("chat_run_helpers",        "tests/test_chat_run_helpers.py",            30),
    # A3/A4 routing + repeat-guard behavior
    ("simple_tool_routing",     "tests/test_simple_tool_routing.py",         30),
    ("chat_tools_route_guards", "tests/test_chat_tools_route_guards.py",     30),
    ("tool_route_repeat_guard", "tests/test_tool_route_repeat_guard.py",     30),
    ("bench_runner",            "tests/test_bench_runner.py",                120),
    ("bench_analyze",           "tests/test_bench_analyze.py",               30),
    ("bench_polyglot",          "tests/test_bench_polyglot.py",              30),
    ("bench_external",          "tests/test_bench_external.py",             60),
    ("external_deepswe",        "tests/test_external_deepswe.py",           20),
    ("deepswe_hivemind",        "tests/test_deepswe_hivemind.py",           120),
    ("bench_container",         "tests/test_bench_container.py",            20),
    ("swebench_hivemind",       "tests/test_swebench_hivemind.py",          45),
    # F3 retry policy (deep audit 2026-11-07): 5xx cap + overflow no-retry
    ("llama_client_retry",      "tests/test_llama_client_retry.py",          30),
    # F4 sync-I/O off the loop (deep audit 2026-11-07): prefill meter reads
    # the newest timestamped slot log via to_thread; walk helpers likewise
    ("prefill_log_tail",        "tests/test_prefill_log_tail.py",            30),
    ("duo_compress_cycle_behavior", "tests/test_duo_compress_cycle_behavior.py", 30),
    ("compression_freed_notice", "tests/test_compression_freed_notice.py",  30),
    # B3/B8 behavior coverage (2026-11-09)
    ("pipeline_runner_behavior", "tests/test_pipeline_runner_behavior.py", 60),
    ("chat_run_behavior",       "tests/test_chat_run_behavior.py",          60),
    ("llama_start_phases_behavior", "tests/test_llama_start_phases_behavior.py", 30),
    ("pre_explore_behavior",     "tests/test_pre_explore_behavior.py",       30),
    ("manager_load_behavior",    "tests/test_manager_load_behavior.py",      30),
    # C4/C5/D4/D6/D7 (2026-11-09)
    ("version_bump",             "tests/test_version_bump.py",               90),
    ("live_integrations_offline", "tests/test_live_integrations_offline.py", 30),
    ("selective_tests",          "tests/test_selective_tests.py",            30),
    ("outcome_hints",            "tests/test_outcome_hints.py",              20),
    ("git_diff_route",           "tests/test_git_diff_route.py",             20),
    ("git_checkpoints",          "tests/test_git_checkpoints.py",            30),
    # D2 context engine + D3 multi-edit (2026-11-09)
    ("repo_index",               "tests/test_repo_index.py",                 30),
    ("deep_retrieval",           "tests/test_deep_retrieval.py",             30),
    ("multi_edit",               "tests/test_multi_edit.py",                 90),
    # D3 patch-native editing + G#2/#3 levers (2026-11-11)
    ("apply_patch",              "tests/test_apply_patch.py",               180),
    ("auto_test_on_edit",        "tests/test_auto_test_on_edit.py",          30),
    ("edit_history_compact",     "tests/test_edit_history_compact.py",       30),
    ("audit_behavior_batch",     "tests/test_audit_behavior_batch.py",     45),
    ("gguf_dropin_and_profile_api", "tests/test_gguf_dropin_and_profile_api.py", 45),
    ("llm_transport",              "tests/test_llm_transport.py",              45),
    ("direct_agent_card",          "tests/test_direct_agent_card.py",          30),
    ("glm_deep_audit_wave2",       "tests/test_glm_deep_audit_wave2.py",       45),
    ("image_coherence",            "tests/test_image_coherence.py",            45),
    ("wait_ready_abort",           "tests/test_wait_ready_abort.py",           30),
    ("moe_auto_cpu",               "tests/test_moe_auto_cpu.py",               30),
    ("tts_and_model_wiring",       "tests/test_tts_and_model_wiring_fixes.py", 30),
    ("installer_updater_1_6_2",    "tests/test_installer_updater_1_6_2.py",    45),
    ("dflash_and_recovery_fixes",  "tests/test_dflash_and_recovery_fixes.py",  30),
    ("catalog_tiers_and_wiring",   "tests/test_catalog_tiers_and_wiring.py",   30),
    ("audit_1_6_3_fixes",          "tests/test_audit_1_6_3_fixes.py",          30),
    ("direct_ui_and_thinkblock",   "tests/test_direct_ui_and_thinkblock.py",   30),
    ("placeholder_workspace",      "tests/test_placeholder_workspace.py",      30),
    ("audit_wave1_security",       "tests/test_audit_wave1_security.py",       45),
    ("audit_wave1_gateway",        "tests/test_audit_wave1_gateway.py",        45),
    ("audit_wave1_perf",           "tests/test_audit_wave1_perf.py",           30),
    ("audit_wave2_locks_sandbox",  "tests/test_audit_wave2_locks_sandbox.py",  45),
    ("audit_wave2_slot_locks",     "tests/test_audit_wave2_slot_locks.py",     45),
    ("audit_wave2_vram_spec",      "tests/test_audit_wave2_vram_spec.py",      45),
    ("audit_wave2_backend_duo",    "tests/test_audit_wave2_backend_duo.py",    45),
    ("dropin_model_registry",      "tests/test_dropin_model_registry.py",      45),
    ("settings_ui_schema",         "tests/test_settings_ui_schema.py",         45),
    ("ui_advanced_and_profiles",   "tests/test_ui_advanced_and_profiles.py",   45),
    ("project_rules_and_venv_guard", "tests/test_project_rules_and_venv_guard.py", 30),
    ("gemma4_and_direct_pin",        "tests/test_gemma4_and_direct_pin.py",        30),
    ("headless_gate_and_abort_wake", "tests/test_headless_gate_and_abort_wake.py", 30),
    ("planner_preseed_and_briefing", "tests/test_planner_preseed_and_briefing.py", 30),
    ("chat_history_chrome_strip",    "tests/test_chat_history_chrome_strip.py",    30),
    ("audit_wave1_quickwins",        "tests/test_audit_wave1_quickwins.py",        30),
    ("audit_wave2a_security_backend", "tests/test_audit_wave2a_security_backend.py", 45),
    ("audit_wave2b1_core_ui_tools",   "tests/test_audit_wave2b1_core_ui_tools.py",   45),
    ("audit_wave2b2_server_gw_sched", "tests/test_audit_wave2b2_server_gw_sched.py", 45),
    ("audit_wave3_perf_levers",       "tests/test_audit_wave3_perf_levers.py",       45),
    ("audit_wave3b_pyright_offline",  "tests/test_audit_wave3b_pyright_offline.py",  45),
    ("hardware_autofit_and_moe_lift", "tests/test_hardware_autofit_and_moe_lift.py", 45),
    ("audit_wave3c_deep_fixes",       "tests/test_audit_wave3c_deep_fixes.py",       45),
    ("b12631_inkling_loop_and_qwen36", "tests/test_b12631_inkling_loop_and_qwen36.py", 45),
    ("live_pip_think_codepanel_fixes", "tests/test_live_pip_think_codepanel_fixes.py", 45),
    ("notify_chats_speed_and_think_order", "tests/test_notify_chats_speed_and_think_order.py", 45),
    ("reasoning_effort_and_pip_pipe", "tests/test_reasoning_effort_and_pip_pipe.py", 45),
    ("glm54_slice1_fixes", "tests/test_glm54_slice1_fixes.py", 30),
    ("ui_sources_harness", "tests/test_ui_sources_harness.py", 30),
    ("ui_playwright_smoke", "tests/test_ui_playwright_smoke.py", 90),
    ("silent_test_suite", "tests/test_silent_test_suite.py", 45),
    ("test_tmp", "tests/test_test_tmp.py", 60),
    ("audit_v185_fixes", "tests/test_audit_v185_fixes.py", 60),
    ("glm54_slice2a_fixes", "tests/test_glm54_slice2a_fixes.py", 60),
    ("audit_p0_p1_wave_infra", "tests/test_audit_p0_p1_wave_infra.py", 60),
    ("final_release_batch", "tests/test_final_release_batch.py", 60),
    ("metrics_and_reasoning_ui", "tests/test_metrics_and_reasoning_ui.py", 60),
    ("gateway_thinking_and_chat_continuity", "tests/test_gateway_thinking_and_chat_continuity.py", 60),
    ("view_image_tool", "tests/test_view_image_tool.py", 30),
    ("run_bash_audit_fixes", "tests/test_run_bash_audit_fixes.py", 60),
    ("wave1_guards_and_tools", "tests/test_wave1_guards_and_tools.py", 60),
    ("wave2_tools_and_bash", "tests/test_wave2_tools_and_bash.py", 60),
    ("wave3_guards_tools_prompts", "tests/test_wave3_guards_tools_prompts.py", 60),
    ("wave4_audit_consolidation", "tests/test_wave4_audit_consolidation.py", 60),
    ("perf_and_cleanup_wave5", "tests/test_perf_and_cleanup_wave5.py", 45),
    ("large_repo_exploration", "tests/test_large_repo_exploration.py", 45),
    ("glm54_v167_audit_fixes", "tests/test_glm54_v167_audit_fixes.py", 45),
    ("maintainability_wave6", "tests/test_maintainability_wave6.py", 45),
    ("audit_v168_tier1_tier2", "tests/test_audit_v168_tier1_tier2.py", 45),
    ("perf_batch_a", "tests/test_perf_batch_a.py", 45),
    ("direct_workspace_mode", "tests/test_direct_workspace_mode.py", 30),
    ("wave12_wave13", "tests/test_wave12_wave13.py", 30),
    ("wave14_wave15_guardrails", "tests/test_wave14_wave15_guardrails.py", 30),
    ("audit_remediation_p1", "tests/test_audit_remediation_p1.py", 30),
    ("audit_remediation_p2", "tests/test_audit_remediation_p2.py", 30),
    ("task_complete_summary", "tests/test_task_complete_summary.py", 30),
    ("low_vram_ui_launch", "tests/test_low_vram_ui_launch.py", 30),
    ("file_ops_line_counts", "tests/test_file_ops_line_counts.py", 30),
    ("duo_inner_pause_and_quickstart", "tests/test_duo_inner_pause_and_quickstart.py", 30),
    ("quickfix_pause_sigs_settings", "tests/test_quickfix_pause_sigs_settings.py", 30),
    ("jinja_templates", "tests/test_jinja_templates.py", 30),
    ("qwen4_and_compression_polish", "tests/test_qwen4_and_compression_polish.py", 30),
    ("qwen4_vram_and_engram", "tests/test_qwen4_vram_and_engram.py", 30),
    ("qwen4_hip_integration", "tests/test_qwen4_hip_integration.py", 30),
    ("ngram_shard_autodetect", "tests/test_ngram_shard_autodetect.py", 60),
    ("fetch_required_sidecar", "tests/test_fetch_required_sidecar.py", 30),
    ("model_ready",            "tests/test_model_ready.py",            60),
    ("run_error",              "tests/test_run_error.py",              60),
    ("run_bash_servers",       "tests/test_run_bash_servers.py",      120),
    ("background_wait",        "tests/test_background_wait.py",       120),
    ("skills_other_agents",    "tests/test_skills_other_agents.py",   120),
    ("check_engine",           "tests/test_check_engine.py",           30),
    # polish & technical-debt sweep (2026-12-08): behavior suites for edges the
    # earlier suites left unpinned (see the module docstrings).
    ("backfill_speeds", "tests/test_backfill_speeds.py", 30),
    ("gateway_run_lifecycle", "tests/test_gateway_run_lifecycle.py", 30),
    ("phone_context", "tests/test_phone_context.py", 60),
    ("duo_compress_failure_paths", "tests/test_duo_compress_failure_paths.py", 30),
    ("browser_executor_lifecycle", "tests/test_browser_executor_lifecycle.py", 30),
    ("voice_engine_lifecycle", "tests/test_voice_engine_lifecycle.py", 30),
    ("chat_rename_and_workspace", "tests/test_chat_rename_and_workspace.py", 30),
    ("quality_and_cache_pack", "tests/test_quality_and_cache_pack.py", 30),
    ("git_redesign", "tests/test_git_redesign.py", 45),
    ("github_errors_and_telegram_181", "tests/test_github_errors_and_telegram_181.py", 30),
    ("run_preflight", "tests/test_run_preflight.py", 30),
    ("tool_toggles_prompt", "tests/test_tool_toggles_prompt.py", 30),
    ("tool_schema_room", "tests/test_tool_schema_room.py", 30),
    ("desktop_shortcut", "tests/test_desktop_shortcut.py", 120),
    ("live_tool_args", "tests/test_live_tool_args.py", 30),
    ("agent_budgets", "tests/test_agent_budgets.py", 30),
    ("talk", "tests/test_talk.py", 60),
    ("talk_page", "tests/test_talk_page.py", 90),
    ("page_flows", "tests/test_page_flows.py", 120),
    ("test_results", "tests/test_test_results.py", 60),
    ("git_diff_panel", "tests/test_git_diff_panel.py", 60),
    ("compression_handover", "tests/test_compression_handover.py", 60),
    ("engine_file", "tests/test_engine_file.py", 45),
    ("chat_rewind", "tests/test_chat_rewind.py", 60),
    ("read_again", "tests/test_read_again.py", 45),

]


# Suites that spawn real stdio/socket subprocesses and flaked under
# parallel load run sequentially after the batch (2026-11-05).
# 2026-11-07: the real LSP servers and the HTTP-poll suite joined the lane
# for the same reason (CI runners are slower and share two cores).
_EXCLUSIVE_SUITES = {
    "mcp_client", "mcp_client_budgets", "lsp_client", "wait_ready", "wait_ready_abort",
    "lsp_real_pyright", "lsp_real_rust", "ui_playwright_smoke", "talk_page", "page_flows",
}

# Suites that spawn git/nested python subprocesses or stage temp workspaces
# suffer severe Windows NTFS/process contention when >2 run concurrently under
# LPT. Cap them to 2 workers while fast in-process suites use the main pool.
_SUBPROCESS_HEAVY_SUITES = {
    "apply_patch", "multi_edit", "searxng_bat", "edit_tool_layer",
    "bench_runner", "bench_external", "deepswe_hivemind", "load_mode_ram_guard",
    "35b_perf_levers", "read_after_write", "swebench_hivemind",
    "feature_search_core", "update_flow_audit", "installer_updater_1_6_2",
    "installer_sim", "update_zip_layout", "chat_real_roundtrip",
    "tts_engine", "stt_audio", "agentic_audit",
    "write_guard_and_explore_truth", "preflight_matrix",
    "run_bash_drive_paths", "run_bash_audit_fixes", "wave2_tools_and_bash", "wave3_guards_tools_prompts", "wave4_audit_consolidation", "duo_e2e_smoke", "duo_stop", "gateway_lint_gate",
    "glm_deep_audit_wave2", "updater_optionals",
}


def _is_heavy_spawn_suite(name: str) -> bool:
    return name.startswith("git_") or name in _SUBPROCESS_HEAVY_SUITES

# Suites whose fixtures only exist on a developer box. `--ci-subset` drops
# them; a normal local run still executes them (2026-11-07 CI audit).
_CI_EXCLUDED_SUITES = {
    "langrun_guard_failclosed",  # reads ../HiveMind_dev/langrun_load.py
    "vram_guard_lfm",            # live-only model profile
    "model_catalog",             # live-only model profile
}


# ---------------------------------------------------------------------------
# --changed mode: map working-tree changes onto plausibly affected suites.
# Deliberately a cheap text heuristic: a suite runs when its own file changed
# or its source mentions a changed file/module. Over-selection is acceptable;
# a missed match (suite skipped that should have run) is not.
# ---------------------------------------------------------------------------
_DOC_STEMS = ("readme", "changelog", "license", "notice", "contributing")


def _git_lines(args: list[str]) -> list[str] | None:
    """Stdout lines of a git command, or None if git fails/unavailable."""
    try:
        r = subprocess.run(
            ["git", *args], cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if r.returncode != 0:
        return None
    # rstrip only: `git status --porcelain` paths are preceded by the
    # two-char status plus one space, a leading strip would eat the path.
    return [ln.rstrip() for ln in r.stdout.splitlines() if ln.rstrip()]


def _changed_files(ref: str) -> list[str]:
    """Repo-relative POSIX paths of changed files.

    Primary source: `git status --porcelain` (staged, unstaged, untracked).
    `git diff --name-only <ref>` widens the set (--changed-ref v1.5.5) and
    doubles as the fallback when porcelain is unavailable.
    """
    files: set[str] = set()
    status = _git_lines(["status", "--porcelain"])
    if status is not None:
        for ln in status:
            path = ln[3:] if len(ln) > 3 else ""
            if " -> " in path:  # rename: track the new path only
                path = path.split(" -> ", 1)[1]
            if path.startswith('"') and path.endswith('"'):
                path = path[1:-1]
            if path:
                files.add(path)
    else:
        print(f"note: git status --porcelain failed; "
              f"falling back to git diff --name-only {ref}")
    diff: list[str] | None = None
    if status is None or ref != "HEAD":  # vs HEAD the porcelain output already covers it
        diff = _git_lines(["diff", "--name-only", ref])
        if diff is None:
            print(f"note: git diff --name-only {ref} failed"
                  + ("; relying on status output" if status is not None else ""))
    for ln in diff or []:
        path = ln.split(" -> ", 1)[1] if " -> " in ln else ln
        if path:
            files.add(path)
    return sorted(f.replace("\\", "/") for f in files)


def _is_doc_file(rel: str) -> bool:
    """True for docs-only paths (they never select suites on their own)."""
    low = rel.lower().replace("\\", "/")
    if low.endswith((".md", ".rst", ".adoc")) or low.startswith("docs/"):
        return True
    return low.rsplit("/", 1)[-1].split(".", 1)[0] in _DOC_STEMS


def _change_patterns(rel: str) -> list[str]:
    """Substrings tying one changed file to suites that mention it.

    core/duo_runner.py -> core/duo_runner.py | core/duo_runner |
                          core.duo_runner    | duo_runner
    static/app.js      -> static/app.js | app.js | static
    """
    low = rel.lower().replace("\\", "/").rstrip("/")
    pats = {low}
    if low == "index.html":
        pats.add("ui_sources")
        pats.add("app.js")
    if low == "tests/ui_sources.cjs":
        pats.add("ui_sources")
    if low.endswith(".py"):
        mod = low[:-3]
        pats.add(mod)  # core/duo_runner
        if "/" in mod:
            d, stem = mod.rsplit("/", 1)
            pats.add(stem)                              # duo_runner
            pats.add(d.replace("/", ".") + "." + stem)  # core.duo_runner
    elif "/" in low:
        d, base = low.rsplit("/", 1)
        pats.add(base)  # app.js
        if low == "static/app.js" or low.startswith("static/js/"):
            pats.add("ui_sources")
            pats.add("app.js")
        # A changed test fixture/data file must not select every suite via the
        # "tests" directory pattern (B9, 2026-11-07: tests/quarantine.json
        # matched 253/331 suites). Docs are already filtered before selection,
        # but keep the same guard here for direct callers.
        if d.split("/", 1)[0] not in ("tests", "docs"):
            pats.add(d)  # static
    return sorted(pats)


def _select_affected(changed: list[str]) -> list[tuple[str, str, int]]:
    """SUITES entries plausibly affected by the changed files."""
    changed_set = set(changed)
    pats = [p for f in changed for p in _change_patterns(f)]
    out: list[tuple[str, str, int]] = []
    for name, rel, timeout in SUITES:
        if rel in changed_set:  # the suite file itself changed
            out.append((name, rel, timeout))
            continue
        try:
            text = (ROOT / rel).read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            continue  # missing on disk: the main loop reports/FAILs on it
        if any(p in text for p in pats):
            out.append((name, rel, timeout))
    return out


# ---------------------------------------------------------------------------
# Flake history + quarantine (B9, 2026-11-07). History is written on every
# normal run; `--flake-report` summarises it. Quarantine is an explicit,
# reviewed JSON file (no automatic quarantine): a suite is skipped with a
# reason until someone fixes it or passes --include-quarantined.
# ---------------------------------------------------------------------------
def _load_json_object(path: Path) -> dict:
    """Parsed JSON object from `path`; {} for missing/corrupt/wrong-shaped."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _load_quarantine() -> dict[str, dict]:
    """Suite-name -> {reason, since, ...}; keys starting with '_' are notes."""
    raw = _load_json_object(_QUARANTINE_FILE)
    return {str(k): v for k, v in raw.items()
            if not str(k).startswith("_") and isinstance(v, dict)}


def _load_history() -> list[dict]:
    runs = _load_json_object(_HISTORY_FILE).get("runs")
    if not isinstance(runs, list):
        return []
    return [r for r in runs if isinstance(r, dict)]


def _failure_tail(proc: object, max_lines: int = 5) -> list[str]:
    """Return the last non-empty output lines of a failed suite process."""
    if proc is None:
        return []
    out = (getattr(proc, "stdout", None) or "").strip()
    err = (getattr(proc, "stderr", None) or "").strip()
    combined = "\n".join(part for part in (out, err) if part)
    if not combined:
        return []
    lines = [line.rstrip() for line in combined.splitlines() if line.strip()]
    return lines[-max_lines:]


def _history_entry(ok: bool, dur: float, proc: object) -> dict:
    entry: dict = {"ok": bool(ok), "dur": round(dur, 1)}
    if not ok:
        tail = _failure_tail(proc)
        if tail:
            entry["tail"] = tail
    return entry


def _suite_est_durations() -> dict[str, float]:
    """Return median recorded durations from history for LPT scheduling."""
    try:
        if not _HISTORY_FILE.exists():
            return {}
        raw = json.loads(_HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    runs = raw.get("runs") if isinstance(raw, dict) else None
    if not isinstance(runs, list):
        return {}
    samples: dict[str, list[float]] = {}
    for run in runs:
        res = run.get("results") if isinstance(run, dict) else None
        if not isinstance(res, dict):
            continue
        for name, item in res.items():
            if isinstance(item, dict) and isinstance(item.get("dur"), (int, float)):
                samples.setdefault(name, []).append(float(item["dur"]))
    medians: dict[str, float] = {}
    for name, durs in samples.items():
        durs.sort()
        medians[name] = durs[len(durs) // 2]
    return medians


def _record_history(results: list[tuple], changed_mode: bool,
                    jobs: int, *, partial: bool = False) -> None:
    """Append this run's pass/fail/duration per suite to the history file."""
    if "--no-history" in sys.argv:
        return
    head = _git_lines(["rev-parse", "--short", "HEAD"])
    run = {
        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "head": head[0] if head else "",
        "jobs": jobs,
        "changed": changed_mode,
        # PARTIAL-RUNS (deep audit 2026-11-07): --only/--changed runs cover a
        # subset; the flake report must not compute flips across them.
        "partial": bool(partial),
        "results": {name: _history_entry(ok, dur, r)
                    for name, ok, dur, r in results},
    }
    runs = _load_history()
    runs.append(run)
    tmp = _HISTORY_FILE.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps({"runs": runs[-_HISTORY_KEEP:]}, indent=1),
                       encoding="utf-8")
        os.replace(tmp, _HISTORY_FILE)
    except OSError as exc:
        print(f"note: could not write flake history: {exc}")


def _flake_report(limit: int) -> int:
    """Print pass/fail flips and persistent failures over the last runs."""
    runs = [r for r in _load_history()[-limit:] if not r.get("partial")]
    if not runs:
        rel = _HISTORY_FILE.relative_to(ROOT)
        print(f"No full flake history yet ({rel}); a normal full run writes it.")
        return 0
    seqs: dict[str, list[bool]] = {}
    durs: dict[str, list[float]] = {}
    for run in runs:
        for name, res in (run.get("results") or {}).items():
            if not isinstance(res, dict) or "ok" not in res:
                continue
            seqs.setdefault(str(name), []).append(bool(res["ok"]))
            dur = res.get("dur")
            if isinstance(dur, (int, float)):
                durs.setdefault(str(name), []).append(float(dur))
    rows = []
    persistent = []
    for name, seq in seqs.items():
        flips = sum(1 for a, b in zip(seq, seq[1:]) if a != b)
        if flips:
            rows.append((flips, name, len(seq), sum(seq), seq[-1]))
        elif len(seq) >= 2 and not any(seq):
            # CHRONIC-FAILURE (deep audit 2026-11-07): a suite failing every
            # run never flipped, so the old report could not see it at all.
            persistent.append((name, len(seq), seq[-1]))
    rows.sort(key=lambda r: (-r[0], r[1]))
    print(f"FLAKE REPORT: {len(runs)} full run(s), "
          f"{runs[0].get('at', '?')} .. {runs[-1].get('at', '?')}")
    if not rows and not persistent:
        print("  no suite flipped pass/fail and none failed in every run")
        return 0
    if rows:
        print(f"  {'suite':24s} {'flips':>5s} {'runs':>5s} {'pass':>5s}  last   median")
        for flips, name, n, npass, last in rows:
            ds = sorted(durs.get(name) or [0.0])
            median = ds[len(ds) // 2]
            print(f"  {name:24s} {flips:5d} {n:5d} {npass:5d}  "
                  f"{'PASS' if last else 'FAIL':4s}  {median:.0f}s")
    if persistent:
        print("  CHRONIC (failed in every recorded run):")
        for name, n, last in sorted(persistent):
            print(f"  {name:24s} {n:5d} {'FAIL':4s}")
    return 0


def main() -> int:
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    only = ""
    if "--only" in sys.argv:
        i = sys.argv.index("--only")
        if i + 1 >= len(sys.argv) or sys.argv[i + 1].startswith("-"):
            print("error: --only needs a name filter", file=sys.stderr)
            return 2
        only = sys.argv[i + 1].lower()
    ci_subset = "--ci-subset" in sys.argv
    jobs = 6
    if "--jobs" in sys.argv:
        i = sys.argv.index("--jobs")
        try:
            jobs = max(1, int(sys.argv[i + 1]) if i + 1 < len(sys.argv) else 6)
        except ValueError:
            print("error: --jobs needs an integer", file=sys.stderr)
            return 2
    if "--help" in sys.argv or "-h" in sys.argv:
        print(__doc__)
        return 0
    if "--flake-report" in sys.argv:
        i = sys.argv.index("--flake-report")
        n = 20
        if i + 1 < len(sys.argv) and sys.argv[i + 1].isdigit():
            n = max(1, int(sys.argv[i + 1]))
        return _flake_report(n)
    changed_ref = "HEAD"
    if "--changed-ref" in sys.argv:
        i = sys.argv.index("--changed-ref")
        if i + 1 < len(sys.argv):
            changed_ref = sys.argv[i + 1]
    changed_list = "--changed-list" in sys.argv
    changed_mode = changed_list or "--changed" in sys.argv
    all_on_empty = "--all-on-empty" in sys.argv

    # CHANGED MODE: narrow the run to suites plausibly touched by the current
    # changes. --only / --ci-subset / --allow-missing keep applying on top.
    active = SUITES
    changed: list[str] = []
    if changed_mode:
        changed = _changed_files(changed_ref)
        meaningful = [f for f in changed if not _is_doc_file(f)]
        if not meaningful and not all_on_empty:
            if not changed:
                print("CHANGED MODE: no changed files detected (clean tree or"
                      " git unavailable) - nothing to run, exit 0.")
            else:
                print(f"CHANGED MODE: only docs/README/CHANGELOG changed"
                      f" ({len(changed)} file(s)) - nothing to run, exit 0."
                      f" (--all-on-empty to run everything anyway)")
            return 0
        if meaningful:
            # DOCS-EXCLUDE (B9, 2026-11-07): select from `meaningful`, not
            # `changed`. docs/settings.md used to contribute the pattern
            # "settings" and pull ~260/331 suites into a docs-only diff.
            active = _select_affected(meaningful)
        # all_on_empty with an empty/doc-only set: keep the full SUITES list.
        if changed_list:  # dry run: print the selection, run nothing
            if only:
                active = [s for s in active if only in s[0].lower()]
            head = ", ".join(changed[:10])
            more = f" ... (+{len(changed) - 10} more)" if len(changed) > 10 else ""
            print(f"CHANGED MODE: {len(changed)} file(s) -> {len(active)} suite(s)"
                  f"  [ref: {changed_ref}]")
            if changed:
                print(f"  changed: {head}{more}")
            for name, _rel, _t in active:
                print(f"  {name}")
            return 0

    print("=" * 64)
    print(f"REGRESSION RUN - HiveMind Feature-Checks ({jobs} worker(s))")
    print("=" * 64)
    if changed_mode:
        print(f"CHANGED MODE: {len(changed)} file(s) -> {len(active)} suite(s)"
              f"  [ref: {changed_ref}]")

    _run_tmp = ""  # created right before the suites start
    _silent_choice_dir = ensure_silent_choice_dir(tmp_root())

    # PARALLEL RUNNER (2026-11-05 maintainability audit): 313 sequential
    # subprocess suites took ~18 min wall clock. Suites are independent
    # scripts; a small worker pool cuts that ~4x. Output stays in SUITES
    # order (results are printed as the in-order iterator reaches them),
    # so diffs against sequential runs stay comparable.
    # Missing-file check BEFORE submitting (SKIP-ONLY-BY-FLAG, 2026-10-27
    # audit): a registered suite missing on a full checkout is a defect.
    results: list[tuple[str, bool, float, object]] = []
    pending: list[tuple[int, str, str, int]] = []
    exclusive: list[tuple[int, str, str, int]] = []
    failed_total = 0
    quarantine = _load_quarantine()
    include_quarantined = "--include-quarantined" in sys.argv
    for name, rel, timeout in active:
        if only and only not in name.lower():
            continue
        if name in quarantine and not include_quarantined:
            # QUARANTINE (B9): an explicitly reviewed known flake is skipped,
            # with a reason, instead of being retried into a green run.
            reason = str(quarantine[name].get("reason") or "known flake")
            print(f"[QUAR] {name:24s} (quarantined: {reason};"
                  f" --include-quarantined to run)")
            continue
        if ci_subset and name in _CI_EXCLUDED_SUITES:
            print(f"[SKIP] {name:24s} (--ci-subset: developer-only fixtures)")
            continue
        if not (ROOT / rel).exists():
            if "--allow-missing" in sys.argv:
                print(f"[SKIP] {name:24s} (--allow-missing: file not present)")
                continue
            results.append((name, False, 0.0, None))
            print(f"[FAIL] {name:<20} ({rel} missing - registered but not on"
                  f" disk; --allow-missing to skip on partial checkouts)")
            continue
        # EXCLUSIVE LANE (2026-11-05): suites that spawn real stdio/socket
        # subprocesses flaked under parallel load (mcp_client: WinError
        # 10053). They run sequentially after the parallel batch.
        if name in _EXCLUSIVE_SUITES:
            exclusive.append((-1, name, rel, timeout))
            continue
        pending.append((len(results), name, rel, timeout))
        results.append(None)  # type: ignore[list-item]
    for _i, _ex in enumerate(exclusive):
        # Take the next free slot as-is: adding _i double-counts the
        # placeholders appended by earlier iterations (latent bug, exposed
        # 2026-11-07 when the lane grew past one suite).
        exclusive[_i] = (len(results), _ex[1], _ex[2], _ex[3])
        results.append(None)  # type: ignore[list-item]

    def _run_suite(pos: int, rel: str, timeout: int) -> tuple[bool, float, object]:
        target = ROOT / rel
        t0 = time.time()
        # ENC-FIX (2026-10-15): force UTF-8 for every child, independent of
        # the invoking console's locale.
        _suite_env = {
            **os.environ,
            "PYTHONIOENCODING": "utf-8:replace",
            "HIVEMIND_NO_NOTIFY": "1",
            **child_env(_run_tmp),
        }
        if _silent_choice_dir:
            _suite_env["PATH"] = prepend_silent_choice_to_path(
                _suite_env.get("PATH", ""), _silent_choice_dir
            )
        try:
            r = subprocess.run(
                [sys.executable, str(target)],
                capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                env=_suite_env,
                cwd=str(ROOT), timeout=timeout)
        except subprocess.TimeoutExpired:
            return False, time.time() - t0, None
        except (OSError, subprocess.SubprocessError) as exc:
            # A broken spawn must be a FAIL row, not a runner traceback that
            # loses the whole run and its history entry (deep audit 2026-11-07).
            print(f"note: could not start {rel}: {exc}", file=sys.stderr)
            return False, time.time() - t0, None
        return r.returncode == 0, time.time() - t0, r

    _ran: list[tuple[int, str, str, int]] = []

    def _report(pos: int, name: str, ok: bool, dur: float, r: object) -> None:
        nonlocal failed_total
        failed_total += 0 if ok else 1
        results[pos] = (name, ok, dur, r)
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<20} ({dur:.0f}s)")
        if not ok:
            out = ((r.stdout or "") if r else "").strip().splitlines()
            # the failed checks themselves, then how the suite ended
            tail = [l for l in out[:-8] if l.lstrip().startswith(("FAIL", "[FAIL]"))][:20] + out[-8:]
            errtail = ((r.stderr or "") if r else "").strip().splitlines()[-5:]
            for l in tail:
                print(f"    | {l}")
            for l in errtail:
                print(f"    ! {l}")

    _est_durs = _suite_est_durations()
    _heavy_pending = sorted(
        (item for item in pending if _is_heavy_spawn_suite(item[1])),
        key=lambda item: _est_durs.get(item[1], 0.0),
        reverse=True,
    )
    _light_pending = sorted(
        (item for item in pending if not _is_heavy_spawn_suite(item[1])),
        key=lambda item: _est_durs.get(item[1], 0.0),
        reverse=True,
    )
    _run_tmp = make_run_tmp()
    try:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            _light_futs = {
                pos: pool.submit(_run_suite, pos, rel, timeout)
                for pos, _name, rel, timeout in _light_pending
            }
            for pos, _name, _rel, _timeout in _light_pending:
                _light_futs[pos].result()
        with ThreadPoolExecutor(max_workers=min(2, max(1, jobs))) as heavy_pool:
            _heavy_futs = {
                pos: heavy_pool.submit(_run_suite, pos, rel, timeout)
                for pos, _name, rel, timeout in _heavy_pending
            }
            for pos, _name, _rel, _timeout in _heavy_pending:
                _heavy_futs[pos].result()
        _fut_by_pos = {**_light_futs, **_heavy_futs}
        for pos, name, _rel, _timeout in pending:
            ok, dur, r = _fut_by_pos[pos].result()
            _report(pos, name, ok, dur, r)
        _ran.extend(pending)
        # exclusive lane: sequential, after the parallel batch
        for pos, name, rel, timeout in exclusive:
            ok, dur, r = _run_suite(pos, rel, timeout)
            _report(pos, name, ok, dur, r)
        _ran.extend(exclusive)
    finally:
        if not remove_tree(_run_tmp):
            print(f"note: {_run_tmp} is still in use; a later run removes it")

    results = [r for r in results if r is not None]
    print("=" * 64)
    ran = len(results)
    npass = sum(1 for _, ok, _, _ in results if ok)
    print(f"Suites: {npass}/{ran} PASS, {failed_total} suite(s) failed")
    _record_history(results, changed_mode, jobs,
                    partial=bool(only or changed_mode))
    return 1 if failed_total else 0


if __name__ == "__main__":
    sys.exit(main())
