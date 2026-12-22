"""Deep preset audit, offline: a snapshot must carry every persisted setting.

GET /settings decorates its response with derived keys (settings_rev,
git_token_saved, moe_pins, moe_autodetect, moe_expert_defaults, ctx_defaults)
that are NOT stored settings - they are built per request. Everything else must
be in the snapshot, or a preset load silently drops it.
"""
import copy
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import routers.config as rc          # noqa: E402
from settings import DEFAULT_SETTINGS  # noqa: E402

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

_GET_ONLY = {"settings_rev", "git_token_saved", "moe_pins", "moe_autodetect",
             "moe_expert_defaults", "ctx_defaults"}
_EXPECTED_EXCLUDED = {"git_token", "_registry", "models_dir",
                      "image_processing_mode", "vision_agent_mode",
                      # SECURITY-POSTURE (audit 2026-11-03): a shared preset
                      # must not flip approvals/phone restrictions or add an
                      # MCP server.
                      "duo_action_approval_enabled",
                      "duo_action_approval_timeout_s",
                      "duo_destructive_gate_timeout_s",
                      "telegram_phone_restricted",
                      "telegram_approval_mode",
                      "telegram_gateway_enabled",
                      "git_model_push_policy", "git_tools_enabled",
                      "mcp_client_enabled", "mcp_servers",
                      "lsp_servers", "lsp_forward_workspace_settings",
                      "llama_extra_args", "duo_tool_sandbox",
                      "duo_tool_sandbox_max_mem_mb", "duo_tool_sandbox_max_procs",
                      "duo_tool_sandbox_max_cpu_s", "duo_tool_sandbox_posix_rlimits",
                      "debug_api_enabled",
                      "workspace",
                      "skills_foreign_on",  # only the user turns on another agent's skill
                      # BOOKKEEPING (2026-10-28): written by the apply path
                      # itself, never stored in a snapshot
                      "active_preset", "settings_saved_at", "preset_applied_at"}

saved = copy.deepcopy(rc.settings)
try:
    rc.settings.clear()
    rc.settings.update(copy.deepcopy(DEFAULT_SETTINGS))
    snap = rc._preset_snapshot()

    missing = sorted(k for k in DEFAULT_SETTINGS
                     if k not in snap and k not in _EXPECTED_EXCLUDED
                     and k not in _GET_ONLY)
    check("every default setting is in the snapshot", not missing, f"({missing})")
    check("secrets and machine paths stay out",
          not ({"git_token", "models_dir"} & set(snap)))
    check("no GET-only decoration leaks in",
          not (_GET_ONLY & set(snap)), f"({sorted(_GET_ONLY & set(snap))})")

    # nested structures survive as-is (security-posture keys excluded above)
    for k in ("agents", "automap_excluded", "ctx_overrides"):
        if k in DEFAULT_SETTINGS:
            a = DEFAULT_SETTINGS[k]
            b = snap.get(k)
            same = (b == a) if not isinstance(a, dict) else (
                set(a) <= set(b or {}))
            check(f"nested '{k}' survives", same)

    # a value check on a few representative types
    for k in ("tts_volume", "duo_planner_max_tokens", "telegram_result_mode",
              "duo_chunking", "run_bash_shell"):
        if k in DEFAULT_SETTINGS:
            check(f"value of {k} is copied", snap.get(k) == DEFAULT_SETTINGS[k],
                  f"({snap.get(k)!r})")
finally:
    rc.settings.clear()
    rc.settings.update(saved)

sys.exit(h.finish("preset_snapshot_complete"))
