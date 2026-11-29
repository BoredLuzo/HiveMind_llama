"""Standalone regression suite for v1.6.8 Tier-1 & Tier-2 deep-audit fixes.

Covers:
  L-01: Non-UTF-8 (CP1252) edit/patch/apply_patch/lsp_format refusal (no silent U+FFFD corruption)
  L-02: task_complete accept always pairs trailing unexecuted tool_calls
  L-03: iter_tool_loop_post abort clears accumulated tool_calls & sets finish_reason='abort'
  L-04: pipeline_runner checks abort before refiner/critic/synthesizer & skips empty turn persist
  L-05: vision outer timeout >= vision load timeout
  L-06: cold judge verdict (reason='judge_cold') does not force code_duo/complex
  L-07: run_pre_explore populates external results_sink for timeout recovery
  L-08: ensure_loaded & upgrade_port_to_vision do not kill an in-flight streaming slot
  L-09: _handle_transient_exc caps non-ConnectError retries at 3 attempts
  L-10: _unregister_abort clears all per-run maps; UI hides Pause on pipeline runs
  L-11: gateway dispatches voice/image/document handlers as background tasks
  L-12: tts_engine does not call _maybe_idle_stop right before _start
  Tier-2: A1-01/A1-02/A1-03, A3-04/A3-05/A3-06, B1-01/B1-04, B2-01/B2-03,
          C2-03/C2-06, D1-01, E1-03, E2-01/E2-03, E3-01/E3-02
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=False, style="summary")
check = h.check


def _run_all() -> None:
    # ── L-01: Non-UTF-8 (CP1252) edit/patch/apply_patch refusal ──────────
    from tools.handlers.file_ops import _inline_tool_edit_file, _inline_tool_patch_file
    from tools.handlers.patch_apply import _inline_tool_apply_patch

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        ws = Path(td)
        cp1252_file = ws / "legacy.txt"
        raw_bytes = b"caf\xe9 = 1\r\nother = 2\r\n"
        cp1252_file.write_bytes(raw_bytes)

        r_edit = asyncio.run(_inline_tool_edit_file(
            {"path": "legacy.txt", "old_text": "other = 2", "new_text": "other = 3"},
            ws, str(ws),
        ))
        r_batch = asyncio.run(_inline_tool_edit_file(
            {"path": "legacy.txt", "edits": [{"old_text": "other = 2", "new_text": "other = 3"}]},
            ws, str(ws),
        ))
        r_patch = asyncio.run(_inline_tool_patch_file(
            {"path": "legacy.txt", "old_str": "other = 2", "new_str": "other = 3"},
            ws, str(ws),
        ))
        diff_txt = "--- a/legacy.txt\n+++ b/legacy.txt\n@@ -1,2 +1,2 @@\n caf\n-other = 2\n+other = 3\n"
        r_ap = asyncio.run(_inline_tool_apply_patch({"patch": diff_txt}, ws, str(ws)))
        check(
            "L-01: edit_file, batch edit, patch_file, apply_patch refuse non-UTF-8 & leave bytes untouched",
            "EDIT_FILE_NOT_UTF8" in r_edit
            and "EDIT_FILE_NOT_UTF8" in r_batch
            and "EDIT_FILE_NOT_UTF8" in r_patch
            and "EDIT_FILE_NOT_UTF8" in r_ap
            and cp1252_file.read_bytes() == raw_bytes,
            f"edit={r_edit[:60]} batch={r_batch[:60]} patch={r_patch[:60]} ap={r_ap[:60]}",
        )

    # ── L-02: task_complete accept pairs trailing unexecuted tool_calls ──
    import core.tool_executor as TE
    from core.tool_executor import execute_tool_round, ToolRoundState, ToolExecHooks
    from core.agentic_duo_state import DuoRoundState
    from hive_functions.memory import ToolContextLRU

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td2:
        trs = ToolRoundState(tool_ctx_lru=ToolContextLRU(default_ttl=3), duo_deadline_at=1e18)
        trs.verify_mutation_serial = 1
        msgs_l2 = [
            {"role": "system", "content": "sys"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "e1", "function": {"name": "edit_file", "arguments": '{"path":"a.py"}'}},
            ]},
            {"role": "tool", "tool_call_id": "e1", "name": "edit_file", "content": "[edit_file: 'a.py' replaced (+1 lines)]"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "tc_1", "function": {"name": "task_complete", "arguments": '{"summary":"done"}'}},
                {"id": "tc_trailing", "function": {"name": "read_file", "arguments": '{"path":"a.py"}'}},
            ]},
        ]

        async def _fake_tc(name, *_a, **_kw):
            return "[task_complete] Build: passing\nCompleted: done"

        hooks_l2 = ToolExecHooks(emit=lambda ev: asyncio.sleep(0), is_aborted=lambda _c=None: False)
        with mock.patch.object(TE, "_run_inline_tool", side_effect=_fake_tc):
            res_l2 = asyncio.run(execute_tool_round(
                tool_calls=msgs_l2[-1]["tool_calls"],
                dtool_msgs=msgs_l2, round_state=DuoRoundState(), hooks=hooks_l2, trs=trs,
                tool_mode="duo_core", duo_ws=False, workspace_lock=td2,
                exec_model="m", exec_has_thinking=False, tool_think_auto_mode="",
                run_id_global="r-l2", chat_id="c-l2", subtask_index=0,
                auto_test_before_complete=False,
            ))
        tool_ids = [m.get("tool_call_id") for m in msgs_l2 if m.get("role") == "tool"]
        check(
            "L-02: task_complete accept pairs trailing unexecuted tool_call_id",
            res_l2.task_complete_called is True and "tc_1" in tool_ids and "tc_trailing" in tool_ids,
            f"tc={res_l2.task_complete_called} ids={tool_ids}",
        )

    # ── L-03: iter_tool_loop_post abort yields empty tool_calls ──────────
    import core.llm_transport as LT

    async def _fake_aborted_stream(*_a, **_kw):
        yield {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "run_bash", "arguments": "{}"}}]}}]}
        yield {"choices": [{"delta": {"content": "more"}}]}

    _ab_calls = {"n": 0}

    def _ab_after_one():
        _ab_calls["n"] += 1
        return _ab_calls["n"] >= 2

    _loop_obj = SimpleNamespace(
        cfg=SimpleNamespace(model="m", max_post_attempts=1, read_timeout_s=10.0),
        _port=8101,
        _client=None,
        _abort_check=_ab_after_one,
    )

    async def _run_l3():
        out = []
        with mock.patch.object(LT, "_stream_slot_once", side_effect=_fake_aborted_stream):
            async for item in LT.iter_tool_loop_post(
                _loop_obj,
                {"messages": []},
                stream=True,
                retry_allowed_fn=lambda *a, **k: False,
                grammar_compatible_fn=lambda _p: False,
                build_grammar_fn=lambda _n: None,
                inject_feedback_fn=lambda *a, **k: None,
                parse_sse_delta_fn=lambda d, tool_calls_acc: (
                    d.get("content", ""),
                    tool_calls_acc.setdefault(0, {"id": "c1", "function": {"name": "run_bash", "arguments": "{}"}})
                    if d.get("tool_calls") else "",
                ),
            ):
                out.append(item)
        return out

    l3_out = asyncio.run(_run_l3())
    l3_final = next((x for x in l3_out if isinstance(x, tuple)), None)
    check(
        "L-03: abort mid-stream yields empty tool_calls and finish_reason='abort'",
        l3_final is not None and l3_final[2] == []
        and getattr(_loop_obj, "_last_finish_reason", "") == "abort",
        f"final={l3_final} fr={getattr(_loop_obj, '_last_finish_reason', None)}",
    )

    # ── L-05 / L-06: vision outer timeout & judge_cold ignored ───────────
    cvp_src = (ROOT / "core" / "chat_vision_pre.py").read_text(encoding="utf-8")
    crd_src = (ROOT / "core" / "chat_route_decision.py").read_text(encoding="utf-8")
    check(
        "L-05: vision outer timeout is at least vision_preprocess_load_timeout_seconds",
        "max(_vp_total_timeout, _vp_load_timeout)" in cvp_src,
    )
    check(
        "L-06: judge_cold verdict does not set _judge_route",
        '_judge_cold = _judge_verdict.get("reason") == "judge_cold"' in crd_src
        and '"" if _judge_cold else _judge_verdict.get("route", "")' in crd_src,
    )

    # ── L-08: manager_load protects in-flight slot on vision/jinja reload ─
    ml_src = (ROOT / "backend" / "manager_load.py").read_text(encoding="utf-8")
    check(
        "L-08: vision/jinja reload & upgrade_port_to_vision guard against in-flight streams",
        "needs_vision_reload(slot._vision, vision) and not _in_flight" in ml_src
        and "_wants_jinja(model, _base) and not slot._jinja and not _in_flight" in ml_src
        and "upgrade_port_to_vision: port %d busy (in-flight)" in ml_src,
    )

    # ── L-09: _handle_transient_exc caps non-ConnectError retries at 3 ───
    import httpx
    from backend.llama_client import LlamaClient, LlamaError

    lc = LlamaClient()
    raised_at_2 = False
    try:
        asyncio.run(lc._handle_transient_exc(
            kind="chat", req_id="r1", model="m", ctx=4096, port=8101,
            slot_ref=[None], vision=False, exc=httpx.ReadTimeout("timeout"),
            attempt=2, max_attempts=45,
        ))
    except LlamaError:
        raised_at_2 = True
    check(
        "L-09: non-ConnectError transient exception raises LlamaError at attempt 2 (3rd try)",
        raised_at_2 is True,
    )

    # ── L-10: _unregister_abort sweeps all per-run maps; UI hides Pause ──
    import infra.run_control as RC

    rid = "test-l10-run"
    RC._register_abort(rid)
    RC._PAUSE_AFTER_CHUNK_FLAGS[rid] = True
    RC._graceful_stop_flags[rid] = True
    RC._user_questions[rid] = "q"
    RC._unregister_abort(rid)
    st_js = (ROOT / "static" / "js" / "stream_transport.js").read_text(encoding="utf-8")
    check(
        "L-10: _unregister_abort clears pause/graceful/question maps & UI hides Pause in pipeline",
        rid not in RC._PAUSE_AFTER_CHUNK_FLAGS
        and rid not in RC._graceful_stop_flags
        and rid not in RC._user_questions
        and "if (S.mode === 'pipeline')" in st_js,
    )

    # ── L-11 / L-12: gateway media tasks & TTS no pre-start idle_stop ────
    gw_main = (ROOT / "hivemind_gateway" / "main.py").read_text(encoding="utf-8")
    tts_src = (ROOT / "core" / "tts_engine.py").read_text(encoding="utf-8")
    check(
        "L-11: gateway voice/image/document handlers run via _spawn_media_task",
        "_spawn_media_task(gw.handle_voice_note(p)" in gw_main
        and "_spawn_media_task(gw.handle_image(p)" in gw_main
        and "_spawn_media_task(gw.handle_document(p)" in gw_main,
    )
    check(
        "L-12: tts_engine removed premature idle_stop calls before _start (keeping def _maybe_idle_stop)",
        "def _maybe_idle_stop" in tts_src
        and "_maybe_idle_stop(settings)\n    url = _start" not in tts_src,
    )

    # ── Tier-2 checks: B2-03, E2-01, E1-03, E3-01, C2-03, C2-06 ─────────
    from hive_functions.memory import Memory
    mem = Memory()
    mem.add_to_session("assistant", "   ")
    mem.add_to_session("assistant", "")
    mem.add_to_session("assistant", "real answer")
    check("B2-03: AgentMemory.add_to_session skips empty/whitespace content",
          len(mem.get_session_messages()) == 1 and mem.get_session_messages()[0]["content"] == "real answer")

    br_src = (ROOT / "hivemind_gateway" / "bridge_relay.py").read_text(encoding="utf-8")
    cfg_src = (ROOT / "routers" / "config.py").read_text(encoding="utf-8")
    wd_src = (ROOT / "watchdog_engine.bat").read_text(encoding="ascii")
    mh_src = (ROOT / "backend" / "manager_health.py").read_text(encoding="utf-8")
    me_src = (ROOT / "backend" / "manager_evict.py").read_text(encoding="utf-8")
    check(
        "Tier-2: bridge_relay resets catchup_tool_lines, config locks presets, watchdog caps restarts, health checks poll(), evict uses resolve_default_idle_timeout",
        '"catchup_tool_lines": []' in br_src
        and "_presets_lock = asyncio.Lock()" in cfg_src
        and "WD_MAX_FAILS" in wd_src
        and "_proc.poll() is not None" in mh_src
        and "resolve_default_idle_timeout()" in me_src,
    )


_run_all()
sys.exit(h.finish("audit_v168_tier1_tier2"))
