# -*- coding: utf-8 -*-
"""Pyright baseline: fail on NEW type errors, allow the existing debt.

pyright has no native baseline. This compares the current error set with
deploy/pyright_baseline.json, keyed by (file, rule) and count - line shifts do
not invalidate the baseline, a new file/rule or a higher count does.

    python deploy/pyright_baseline.py --write   # regenerate after a fix
    python deploy/pyright_baseline.py           # check (CI)
"""
from __future__ import annotations

import argparse
import collections
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "deploy" / "pyright_baseline.json"

# The core surface: the files the audits touched. Extend deliberately.
TARGETS = [
    "tools/runner.py",
    "core/duo_runner.py",
    "core/tool_loop.py",
    "core/tool_executor.py",
    "core/chat_run.py",
    # Split surface (2026-11-06): the modules the carve moved code into.
    "core/duo_finalize.py",
    "core/duo_epilogue.py",
    "core/duo_finalgate.py",
    "core/duo_round_input.py",
    "core/duo_dtool_setup.py",
    "core/duo_inloop_planner.py",
    "core/duo_coder_load.py",
    "core/duo_coder_preloop.py",
    "core/duo_task_complete_gate.py",
    "core/duo_loop_guards.py",
    "core/duo_compress_cycle.py",
    "core/duo_policies.py",
    "core/duo_round_gate.py",
    "core/duo_finish_round.py",
    "core/duo_plan_round.py",
    "core/truncated_write_salvage.py",
    "core/duo_ctx_meter.py",
    "core/duo_explore_gate.py",
    "core/chat_shortcuts.py",
    "core/chat_tools_route.py",
    "core/chat_vision_pre.py",
    "core/chat_history_seed.py",
    "core/chat_route.py",
    "core/chat_route_decision.py",
    # Cycle-break / extracted surface (Sprint 1).
    "core/llm_stream.py",
    "core/ctx_overrides.py",
    "core/run_context.py",
    "core/stream.py",
    "learning/soul_evolution.py",
    "backend/llama_start_phases.py",
    "deploy/updater.py",
    "infra/mcp_server.py",
    "hive_functions/git_tools.py",
    "deploy/fetch_models.py",
    "routers/config.py",
    "backend/llama_slots.py",
    "infra/run_control.py",
    "infra/lsp_registry.py",
    "vision/preprocess.py",
    # Agentic-loop / helper surface (2026-11-07): high-value modules batch 3.
    "core/agentic_tool_loop.py",
    "core/tool_exec_helpers.py",
    "backend/llama_client.py",
    "backend/llama_config.py",
    "backend/llama_models.py",
    "backend/manager_prefetch.py",
    "backend/manager_load.py",
    "tools/definitions.py",
    "tools/sandbox.py",
    # D3 patch-native editing + G#2 auto-test (2026-11-11).
    "tools/patch_diff.py",
    "tools/handlers/patch_apply.py",
    "tools/auto_test.py",
    "context/chat.py",
    "context/compression.py",
    "context/resume.py",
    "context/pause_state.py",
    "context/ctx_guard.py",
    "infra/ask_user_governor.py",
    "infra/lsp_client.py",
    "infra/mcp_client.py",
    "learning/insights.py",
    "server.py",
    "hivemind_gateway/bridge.py",
    "hivemind_gateway/main.py",
    "hivemind_gateway/render.py",
    "run.py",
    "settings.py",
    # Expanded coverage (2026-12-01): 124 clean + 24 newly-cleaned modules across all runtime dirs.
    "backend/__init__.py",
    "backend/gguf_meta.py",
    "backend/llama_compat.py",
    "backend/llama_manager_utils.py",
    "backend/llama_preflight.py",
    "backend/llama_server_manager.py",
    "backend/llama_vram_table.py",
    "backend/runtime_flags.py",
    "context/__init__.py",
    "context/chat_util.py",
    "context/project_state.py",
    "context/repo_index.py",
    "core/__init__.py",
    "core/agentic_duo_state.py",
    "core/budgets.py",
    "core/documents.py",
    "core/duo/__init__.py",
    "core/duo/_portcheck.py",
    "core/duo/_utils.py",
    "core/duo/_vram.py",
    "core/duo_config.py",
    "core/duo_helpers.py",
    "core/error_rollup.py",
    "core/fix_agent.py",
    "core/harness_stats.py",
    "core/model_sampling.py",
    "core/pipeline_runner.py",
    "core/plan_tracker.py",
    "core/repomap_pin.py",
    "core/run_audit.py",
    "core/send_files.py",
    "core/state.py",
    "core/stt_engine.py",
    "core/subagent_lite.py",
    "core/telemetry.py",
    "core/tool_arg_compact.py",
    "core/tool_guards.py",
    "core/toolcall_sanitize.py",
    "core/tts_engine.py",
    "core/version.py",
    "core/wedge_handoff.py",
    "hive_functions/__init__.py",
    "hive_functions/chunking.py",
    "hive_functions/ctx_utils.py",
    "hive_functions/hivemind_feature/__init__.py",
    "hive_functions/hivemind_feature/ast_tools.py",
    "hive_functions/language_config.py",
    "hive_functions/loop_machine.py",
    "hive_functions/memory.py",
    "hive_functions/num_ctx_config.py",
    "hive_functions/planner.py",
    "hive_functions/pre_explore/__init__.py",
    "hive_functions/pre_explore/context.py",
    "hive_functions/pre_explore/llm.py",
    "hive_functions/pre_explore/partition.py",
    "hive_functions/pre_explore/runner.py",
    "hive_functions/pre_explore/tooling.py",
    "hive_functions/project_rules.py",
    "hive_functions/prompts.py",
    "hive_functions/safe_profile_policy.py",
    "hive_functions/skill_distiller.py",
    "hive_functions/skills.py",
    "hive_functions/soul_engine.py",
    "hive_functions/static_repomap.py",
    "hive_functions/testmap.py",
    "hivemind_gateway/__init__.py",
    "hivemind_gateway/auth.py",
    "hivemind_gateway/commands.py",
    "hivemind_gateway/config.py",
    "hivemind_gateway/cron.py",
    "hivemind_gateway/cron_proxy.py",
    "hivemind_gateway/hive_client.py",
    "hivemind_gateway/redaction.py",
    "hivemind_gateway/send.py",
    "hivemind_gateway/state.py",
    "hivemind_gateway/telegram_api.py",
    "infra/__init__.py",
    "infra/child_env.py",
    "infra/config.py",
    "infra/editor_context.py",
    "infra/gateway_supervisor.py",
    "infra/keep_awake.py",
    "infra/log_noise.py",
    "infra/notify.py",
    "infra/phase_timer.py",
    "infra/proc_kill.py",
    "infra/security.py",
    "infra/shell_env.py",
    "infra/token_stats.py",
    "learning/__init__.py",
    "learning/peer_ratings.py",
    "routers/__init__.py",
    "routers/automap.py",
    "routers/automations.py",
    "routers/context.py",
    "routers/core.py",
    "routers/gateway.py",
    "routers/git.py",
    "routers/learning.py",
    "routers/mcp.py",
    "routers/models.py",
    "routers/openai_compat.py",
    "routers/skills.py",
    "routers/vision.py",
    "routers/voice.py",
    "routers/vram.py",
    "routing/__init__.py",
    "routing/agent_intent.py",
    "routing/model_automap.py",
    "routing/model_picker.py",
    "routing/outcome_hints.py",
    "tools/__init__.py",
    "tools/bench_container.py",
    "tools/env_check.py",
    "tools/errors.py",
    "tools/handlers/__init__.py",
    "tools/handlers/_shared.py",
    "tools/handlers/_win_shims.py",
    "tools/handlers/exec_tools.py",
    "tools/handlers/file_ops.py",
    "tools/handlers/git_tools.py",
    "tools/handlers/linting.py",
    "tools/handlers/misc.py",
    "tools/handlers/send_file.py",
    "tools/handlers/view_image.py",
    "tools/handlers/web_tools.py",
    "tools/limits.py",
    "tools/mcp_config_gen.py",
    "tools/patch_2_fuzzy_edit.py",
    "tools/scan_models.py",
    "tools/taint.py",
    "tools/update_check.py",
    "tools/workspace.py",
    "utils/__init__.py",
    "utils/bg_tasks.py",
    "utils/file.py",
    "utils/httpx_utils.py",
    "utils/math.py",
    "utils/mem_watch.py",
    "utils/messages.py",
    "utils/patterns.py",
    "utils/perf_log.py",
    "utils/text.py",
    "utils/token.py",
    "utils/tool.py",
    "utils/workspace_resolve.py",
    "vision/__init__.py",
    "vram/__init__.py",
    # Wave 16 (2026-12-02): typed backend & gateway mixins.
    "backend/manager_evict.py",
    "backend/manager_health.py",
    "backend/manager_process.py",
    "hivemind_gateway/bridge_commands.py",
    "hivemind_gateway/bridge_relay.py",
    "hivemind_gateway/bridge_voice.py",
    # Wave 17 B1 (2026-12-02): 17 already-clean + 14 core/backend/router/infra/vram modules.
    "deploy/_common.py",
    "deploy/add_model.py",
    "deploy/apply_model_defaults.py",
    "deploy/backfill_speeds.py",
    "deploy/fetch_whisper.py",
    "deploy/fetch_woof.py",
    "deploy/gen_settings_docs.py",
    "deploy/hardware_autofit.py",
    "deploy/lsp_selftest.py",
    "deploy/pyright_baseline.py",
    "deploy/recommend_models.py",
    "deploy/settings_ui_scan.py",
    "model_configs/__init__.py",
    "model_configs/models_registry.py",
    "model_configs/profile_validation.py",
    "settings_defaults.py",
    "settings_descriptions.py",
    "tools/sync_to_installs.py",
    "vram/loader.py",
    "core/duo/preflight.py",
    "routers/chats.py",
    "core/direct_runner.py",
    "core/llm_transport.py",
    "infra/run_counter.py",
    "backend/custom_engine.py",
    "core/stt_audio.py",
    "routers/soul.py",
    "core/tts_audio.py",
    "core/tts_woof.py",
    "routers/debug.py",
    "routers/websearch.py",
    "hive_functions/pre_explore/contracts.py",
    # Wave 18 B2 (2026-12-02): final 12 tools/hive_functions/deploy modules.
    "tools/websearch.py",
    "tools/handlers/lsp.py",
    "tools/background.py",
    "tools/handlers/code_intel.py",
    "tools/browser.py",
    "hive_functions/test_runner.py",
    "hive_functions/pipeline.py",
    "hive_functions/tree_scout.py",
    "deploy/analyze_cache_telemetry.py",
    "deploy/fetch_decider.py",
    "deploy/bump_version.py",
    "deploy/fetch_llamacpp.py",
    # 2026-12-14: the runtime modules added since (bench task repos stay out).
    "backend/effort_probe.py",
    "backend/model_ready.py",
    "backend/run_error.py",
    "context/history_window.py",
    "core/duo/_pre_explore.py",
    "deploy/check_engine.py",
    "deploy/linux_install_tools.py",
    "explore/__init__.py",
    "explore/cache.py",
    "hivemind_gateway/bridge_followup.py",
    "hivemind_gateway/bridge_show.py",
    "routing/complexity.py",
    "routing/decider.py",
    "scheduler/__init__.py",
    "scheduler/manager.py",
    "scheduler/spec.py",
    "scheduler/store.py",
    "scripts/bench_tts_latency.py",
    "scripts/release_zip_report.py",
    "sse/__init__.py",
    "sse/events.py",
    "tools/port_check.py",
]


def _pyright_cmd() -> list[str]:
    exe = shutil.which("pyright")
    if exe:
        return [exe, "--level", "error", "--outputjson", *TARGETS]
    return ["npx", "--yes", "pyright", "--level", "error",
            "--outputjson", *TARGETS]


def _run() -> collections.Counter:
    proc = subprocess.run(_pyright_cmd(), cwd=ROOT, capture_output=True,
                          text=True, timeout=900)
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError:
        print(proc.stdout[-2000:], file=sys.stderr)
        print(proc.stderr[-2000:], file=sys.stderr)
        raise SystemExit("pyright produced no JSON output")
    counts: collections.Counter = collections.Counter()
    for diag in data.get("generalDiagnostics") or []:
        if diag.get("severity") != "error":
            continue
        try:
            rel = Path(diag["file"]).resolve().relative_to(ROOT).as_posix()
        except (KeyError, ValueError):
            rel = str(diag.get("file") or "?")
        counts[f"{rel}|{diag.get('rule') or 'unknown'}"] += 1
    return counts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true",
                    help="write the current errors as the baseline")
    args = ap.parse_args()
    current = _run()
    total = sum(current.values())
    if args.write:
        BASELINE.write_text(json.dumps(dict(sorted(current.items())), indent=2)
                            + "\n", encoding="utf-8")
        print(f"baseline written: {total} errors in {len(current)} buckets")
        return 0
    if not BASELINE.exists():
        print("no baseline - run with --write first", file=sys.stderr)
        return 1
    base = collections.Counter(json.loads(BASELINE.read_text(encoding="utf-8")))
    new = {k: current[k] - base.get(k, 0) for k in current
           if current[k] > base.get(k, 0)}
    fixed = {k: base[k] - current.get(k, 0) for k in base
             if current.get(k, 0) < base[k]}
    if new:
        print(f"NEW pyright errors: {sum(new.values())}")
        for key, n in sorted(new.items()):
            print(f"  +{n} {key}")
    if fixed:
        print(f"resolved since baseline: {sum(fixed.values())} "
              "(run --write to lower it)")
    print(f"total errors: {total} (baseline {sum(base.values())})")
    return 1 if new else 0


if __name__ == "__main__":
    raise SystemExit(main())
