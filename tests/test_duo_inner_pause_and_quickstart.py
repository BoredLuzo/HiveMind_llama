"""Regression suite for inner-round Duo pause/graceful-stop and Quick-Start modal.

Verifies:
1. `_duo_inner_round_pause_and_stop_gate` pauses cleanly inside the inner coder
   tool loop for non-chunk runs (`n_items=1`), emits `run_paused_manual` and
   `run_resumed_manual` with `phase="coder_round"`, records `pause_elapsed_s`,
   and preserves queued steer messages for `_duo_drain_round_steer`.
2. Abort during inner-round pause sets the run abort event, emits status, and
   returns `out["aborted"]=True`, `out["action"]="break"`.
3. Graceful stop in a non-chunk run (`n_items=1`) emits `run_halted_graceful`
   (`reason="graceful_after_round"`), clears the flag, and breaks immediately.
4. Graceful stop in a multi-chunk run (`n_items=3`) does NOT break mid-chunk
   (leaves chunk-boundary graceful stop intact).
5. Quick-Start setting (`ui_quickstart_done`), `docs/settings.md`, HTML modal,
   JS module (`static/js/quickstart.js`), zero `backdrop-filter`, and
   `stream_handlers.js` phase/reason branches.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from core.duo_runner import _duo_inner_round_pause_and_stop_gate  # noqa: E402
import infra.run_control as rc  # noqa: E402
from settings_defaults import DEFAULT_SETTINGS, SETTINGS_UI_META  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


def _make_ctx(run_id: str, chat_id: str | None = None):
    events: list[dict] = []

    async def _emit(ev: dict):
        events.append(dict(ev))
        return ev

    ctx = SimpleNamespace(user_input="the task", run_id=run_id, chat_id=chat_id, emit=_emit)
    return ctx, events


async def _run_async_checks() -> None:
    # 1. Manual pause + resume + steer queue preserved in non-chunk run
    rid1 = "test_inner_pause_resume_1"
    ctx1, evs1 = _make_ctx(rid1, chat_id=None)
    rc._register_abort(rid1)
    try:
        await rc.request_pause_after_chunk(rid1)
        out1: dict = {}

        async def _drive_pause():
            async for _ev in _duo_inner_round_pause_and_stop_gate(
                ctx1,
                di=0,
                n_items=1,
                total_tool_rounds=4,
                done_tasks=[],
                loop_items=["single task"],
                written_files=["a.py"],
                ws_str=".",
                explore_ctx="",
                pending_send_files=[],
                out=out1,
            ):
                pass

        task1 = asyncio.create_task(_drive_pause())
        for _ in range(50):
            if any(e.get("type") == "run_paused_manual" for e in evs1):
                break
            await asyncio.sleep(0.01)

        check("inner pause emitted run_paused_manual with phase=coder_round and round=4",
              any(e.get("type") == "run_paused_manual" and e.get("phase") == "coder_round" and e.get("round") == 4 for e in evs1),
              repr(evs1))
        check("inner pause stays blocked before resume", not task1.done())

        rc.queue_steer(rid1, "focus on tests first")
        resumed_ok = rc.signal_resume(rid1)
        check("signal_resume succeeded for inner pause", resumed_ok is True)
        await asyncio.wait_for(task1, timeout=3.0)

        check("inner resume emitted run_resumed_manual with phase=coder_round",
              any(e.get("type") == "run_resumed_manual" and e.get("phase") == "coder_round" and e.get("round") == 4 for e in evs1),
              repr(evs1))
        check("inner pause records non-negative pause_elapsed_s",
              isinstance(out1.get("pause_elapsed_s"), float) and out1["pause_elapsed_s"] >= 0.0,
              repr(out1))
        check("inner resume does not break loop", out1.get("action") is None, repr(out1))
        steers = rc.drain_steer_messages(rid1)
        check("steer queued during pause remains available right after resume",
              len(steers) == 1 and steers[0].get("text") == "focus on tests first",
              repr(steers))
    finally:
        rc.cleanup_pause_state(rid1)
        rc._unregister_abort(rid1)

    # 2. Abort during inner pause sets abort event & breaks
    rid2 = "test_inner_pause_abort_2"
    ctx2, evs2 = _make_ctx(rid2, chat_id=None)
    abort_ev2 = rc._register_abort(rid2)
    try:
        await rc.request_pause_after_chunk(rid2)
        out2: dict = {}

        async def _drive_abort():
            async for _ev in _duo_inner_round_pause_and_stop_gate(
                ctx2,
                di=0,
                n_items=1,
                total_tool_rounds=2,
                done_tasks=[],
                loop_items=["single task"],
                written_files=[],
                ws_str=".",
                explore_ctx="",
                pending_send_files=[],
                out=out2,
            ):
                pass

        task2 = asyncio.create_task(_drive_abort())
        for _ in range(50):
            if any(e.get("type") == "run_paused_manual" for e in evs2):
                break
            await asyncio.sleep(0.01)

        rc.signal_abort_during_pause(rid2)
        await asyncio.wait_for(task2, timeout=3.0)

        check("abort during inner pause sets out['aborted']=True and action='break'",
              out2.get("aborted") is True and out2.get("action") == "break",
              repr(out2))
        check("abort during inner pause sets run abort event for finalize stop_reason",
              abort_ev2.is_set() is True)
        check("abort during inner pause does not emit run_resumed_manual",
              not any(e.get("type") == "run_resumed_manual" for e in evs2),
              repr(evs2))
    finally:
        rc.cleanup_pause_state(rid2)
        rc._unregister_abort(rid2)

    # 3. Graceful stop in non-chunk run (n_items=1) breaks immediately after round
    rid3 = "test_inner_graceful_nonchunk_3"
    ctx3, evs3 = _make_ctx(rid3, chat_id=None)
    rc._register_abort(rid3)
    try:
        await rc.request_graceful_stop(rid3)
        out3: dict = {}
        async for _ev in _duo_inner_round_pause_and_stop_gate(
            ctx3,
            di=0,
            n_items=1,
            total_tool_rounds=5,
            done_tasks=[],
            loop_items=["single task"],
            written_files=[],
            ws_str=".",
            explore_ctx="",
            pending_send_files=[],
            out=out3,
        ):
            pass

        check("non-chunk graceful stop emits run_halted_graceful (graceful_after_round)",
              any(e.get("type") == "run_halted_graceful" and e.get("reason") == "graceful_after_round" and e.get("round") == 5 for e in evs3),
              repr(evs3))
        check("non-chunk graceful stop sets graceful_stopped=True and action='break'",
              out3.get("graceful_stopped") is True and out3.get("action") == "break",
              repr(out3))
        check("non-chunk graceful stop clears graceful flag",
              rc.is_graceful_stop_requested(rid3) is False)
    finally:
        rc.clear_graceful_stop(rid3)
        rc._unregister_abort(rid3)

    # 4. Graceful stop in multi-chunk run (n_items=3) defers to outer chunk boundary
    rid4 = "test_inner_graceful_chunked_4"
    ctx4, evs4 = _make_ctx(rid4, chat_id=None)
    rc._register_abort(rid4)
    try:
        await rc.request_graceful_stop(rid4)
        out4: dict = {}
        async for _ev in _duo_inner_round_pause_and_stop_gate(
            ctx4,
            di=0,
            n_items=3,
            total_tool_rounds=2,
            done_tasks=[],
            loop_items=["c1", "c2", "c3"],
            written_files=[],
            ws_str=".",
            explore_ctx="",
            pending_send_files=[],
            out=out4,
        ):
            pass

        check("multi-chunk graceful stop does NOT break mid-chunk",
              out4.get("action") is None and not evs4 and rc.is_graceful_stop_requested(rid4) is True,
              repr((out4, evs4)))
    finally:
        rc.clear_graceful_stop(rid4)
        rc._unregister_abort(rid4)


def _run_contract_checks() -> None:
    check("DEFAULT_SETTINGS['ui_quickstart_done'] is False",
          DEFAULT_SETTINGS.get("ui_quickstart_done") is False)
    check("ui_quickstart_done present in SETTINGS_UI_META",
          "ui_quickstart_done" in SETTINGS_UI_META)

    docs_md = (ROOT / "docs" / "settings.md").read_text(encoding="utf-8", errors="replace")
    check("docs/settings.md documents ui_quickstart_done",
          "ui_quickstart_done" in docs_md)

    html = (ROOT / "index.html").read_text(encoding="utf-8", errors="replace")
    check("index.html includes #quickstart-modal and #h-quickstart-btn",
          'id="quickstart-modal"' in html and 'id="h-quickstart-btn"' in html)
    check("index.html loads /static/js/quickstart.js with ?v= cache-buster",
          '/static/js/quickstart.js?v=' in html)

    qs_js = (ROOT / "static" / "js" / "quickstart.js").read_text(encoding="utf-8", errors="replace")
    check("quickstart.js defines openQuickStartModal, closeQuickStartModal, saveQuickStartSettings",
          all(fn in qs_js for fn in (
              "function openQuickStartModal(",
              "function closeQuickStartModal(",
              "async function saveQuickStartSettings(",
              "function _qsSyncVramUi(",
              "function qsPickRecommendedVram(",
              "function _qsNextDefaultPresetName(",
              "async function _qsSaveDefaultPreset(",
          )))
    vram_py = (ROOT / "routers" / "vram.py").read_text(encoding="utf-8", errors="replace")
    check("routers/vram.py exposes detected_vram_gb in /vram/status",
          '"detected_vram_gb":' in vram_py)
    check("quickstart.js has no backdrop-filter", "backdrop-filter" not in qs_js)

    qs_html_part = html.split('id="quickstart-modal"', 1)[-1].split('<script src="/static/feature_search_core.js', 1)[0]
    check("quickstart modal HTML has zero em-dashes", "\u2014" not in qs_html_part and "&mdash;" not in qs_html_part)
    check("quickstart modal frames Planner & Critic as optional and explains project workspace switching",
          "optional Planner" in qs_html_part and "manage separate projects" in qs_html_part)
    check("quickstart modal includes Step 4 Desktop & Voice controls (browser mode, STT, TTS, keep awake, autosave)",
          all(el in qs_html_part for el in (
              'id="qs-browser-normal"',
              'id="qs-browser-lowvram"',
              'id="qs-stt-enabled"',
              'id="qs-tts-enabled"',
              'id="qs-keep-awake"',
              'id="qs-chat-autosave"',
              'data-qs-step="3"',
          )))
    check("quickstart.js has zero em-dashes and frames Critic as optional",
          "\u2014" not in qs_js and "\\u2014" not in qs_js and "optional Planner and Critic" in qs_js)
    check("quickstart.js persists Desktop & Voice settings (browser, STT, TTS, keep awake, autosave)",
          all(k in qs_js for k in (
              "ui_low_vram_app_window:",
              "stt_enabled:",
              "tts_enabled:",
              "keep_awake_during_run:",
              "chat_autosave_enabled:",
          )))
    check("quickstart after-run choice covers both Direct pin and Coder keep",
          "pin_direct_after_response: afterRun === 'keep'" in qs_js
          and "duo_coder_after_run: afterRun" in qs_js
          and "s.pin_direct_after_response === true" in qs_js
          and "After a Run (Agent" in qs_html_part
          and "Direct is not pinned" in qs_html_part
          and "Pins the Direct model" in qs_html_part)
    check("quickstart recommends and preselects Chat on first run",
          "Chat (Recommended)" in qs_html_part
          and "Auto (Recommended)" not in qs_html_part
          and "if (_qsFirstRun) curMode = 'simple';" in qs_js)
    check("quickstart 1.9 includes Models Folder scan, GPU Auto-Pick, Workspace chips, Chunking, Browser internet, and Duplex",
          all(el in qs_html_part for el in (
              'id="qs-models-dir-details"',
              'id="qs-models-dir"',
              'id="qs-scan-gguf-btn"',
              'id="qs-autopick-btn"',
              'id="qs-ws-chips"',
              'id="qs-chunking"',
              'id="qs-browser-internet"',
              'id="qs-duplex-enabled"',
              'id="qs-duplex-model"',
              'so the Git panel can restore your files',
          ))
          and "function qsAutoPickModels(" in qs_js
          and "function _qsApplyFirstRunDetectedVram(" in qs_js
          and "function qsEnableChatProjectAccess(" in qs_js
          and "_rememberKnownWorkspace(wsVal)" in qs_js
          and "patch.duo_planner_enabled = true" in qs_js
          and "duplex_enabled:" in qs_js
          and "browser_internet_enabled:" in qs_js)
    from backend import llama_config as _lc_mod
    check("llama_config exposes sync_runtime_models_dir for live models_dir updates",
          callable(getattr(_lc_mod, "sync_runtime_models_dir", None)))

    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8", errors="replace")
    qs_css_part = css.split("/* Quick-Start Onboarding Modal", 1)[-1]
    check("Quick-Start CSS uses zero backdrop-filter",
          ".qs-backdrop" in qs_css_part and "backdrop-filter:" not in qs_css_part)
    check("Quick-Start CSS uses readable >= 12px typography",
          "font-size: 10px" not in qs_css_part and "font-size: 11px" not in qs_css_part and "font-size: 16px" in qs_css_part)

    sh_js = (ROOT / "static" / "js" / "stream_handlers.js").read_text(encoding="utf-8", errors="replace")
    check("stream_handlers.js handles coder_round pause/resume and graceful_after_round",
          "d.phase === 'coder_round'" in sh_js and "d.reason === 'graceful_after_round'" in sh_js)

    app_js = (ROOT / "static" / "app.js").read_text(encoding="utf-8", errors="replace")
    check("app.js uses strict === false guard for ui_quickstart_done auto-open",
          "ui_quickstart_done === false" in app_js)


def main() -> int:
    asyncio.run(_run_async_checks())
    _run_contract_checks()
    return h.finish("duo_inner_pause_and_quickstart")


if __name__ == "__main__":
    sys.exit(main())
