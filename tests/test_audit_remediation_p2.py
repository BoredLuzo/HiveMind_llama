"""Regression tests for Audit Remediation Package 2 (5 hardening fixes).

Covers:
  1. Shared httpx.AsyncClient shutdown & loop-affinity fixes:
     - core.llm_transport.close_shared_local_client() detaches & closes client.
     - server.py:_shutdown calls _force_kill_all before _sm.shutdown() and closes LLM HTTP client.
     - tools.websearch recreates lock/client across event loops and detaches before aclose().
     - LlamaPrefetchMixin._get_shared_http_client() recreates client on a new event loop.
  2. core/duo_runner.py does NOT unconditionally reset _dr_invalid_tool_retries = 0 before
     tool execution; _duo_post_tool_round_checks triggers stop after 3 consecutive invalid
     tool rounds and resets to 0 on a valid round.
  3. tools.runner._redact_secret_text masks quoted, JSON, and bearer credentials while
     preserving surrounding command structure.
  4. tools.runner._enforce_read_write_guards checks workspace/secret containment before
     probing .exists() so out-of-workspace and secret paths never leak existence via
     READ_REQUIRED (for both write/edit and apply_patch).
  5. Cancelling a task blocked inside tools.runner._check_action_approval cleans up
     _pending_approvals, _approval_auto_off_events, and _rc._pause_events cleanly.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

passed = 0
failed = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {label}")
    else:
        failed += 1
        print(f"  FAIL  {label}{(' — ' + detail) if detail else ''}")


# ── 1. Shared httpx.AsyncClient shutdown & loop affinity ─────────────────────
def test_1_http_client_lifecycle() -> None:
    from core import llm_transport as lt
    from tools import websearch as ws
    from backend.manager_prefetch import LlamaPrefetchMixin

    async def _use_and_close_local():
        c = lt.get_shared_local_client()
        assert c is lt._shared_local_client
        await lt.close_shared_local_client()
        return c.is_closed, lt._shared_local_client, lt._shared_local_client_loop

    closed, ref, loop_ref = asyncio.run(_use_and_close_local())
    check("1a close_shared_local_client closes and detaches _shared_local_client",
          closed is True and ref is None and loop_ref is None,
          f"closed={closed} ref={ref} loop={loop_ref}")

    srv_src = (ROOT / "server.py").read_text(encoding="utf-8")
    sh_idx = srv_src.find("async def _shutdown():")
    sh_body = srv_src[sh_idx:sh_idx + 3500]
    fk_pos = sh_body.find("if _force_kill_all:")
    sm_pos = sh_body.find("await _sm.shutdown()")
    llm_pos = sh_body.find("close_shared_local_client")
    check("1b server._shutdown runs _force_kill_all before _sm.shutdown() and closes LLM HTTP client",
          0 < fk_pos < sm_pos < llm_pos,
          f"fk={fk_pos} sm={sm_pos} llm={llm_pos}")

    async def _ws_get():
        c = await ws._get_client_async()
        return id(c), id(ws._client_lock)

    c1, l1 = asyncio.run(_ws_get())
    c2, l2 = asyncio.run(_ws_get())
    check("1c websearch recreates client and lock across distinct event loops",
          c1 != c2 and l1 != l2, f"c1={c1} c2={c2} l1={l1} l2={l2}")

    detached_before_close = {"ok": False}

    class _SlowCloseClient:
        is_closed = False

        async def aclose(self):
            detached_before_close["ok"] = (ws._http_client is None and ws._client_lock is None)
            self.is_closed = True

    async def _ws_shutdown():
        ws._http_client = _SlowCloseClient()  # type: ignore[assignment]
        ws._client_lock = asyncio.Lock()
        await ws.shutdown()

    asyncio.run(_ws_shutdown())
    check("1d websearch.shutdown detaches globals before awaiting aclose()",
          detached_before_close["ok"] is True)

    class _DummyPrefetch(LlamaPrefetchMixin):
        def __init__(self):
            self._shared_http_client = None
            self._shared_http_client_loop = None

    mgr = _DummyPrefetch()

    async def _get_prefetch_client():
        c = mgr._get_shared_http_client()
        return id(c)

    p1 = asyncio.run(_get_prefetch_client())
    p2 = asyncio.run(_get_prefetch_client())
    check("1e LlamaPrefetchMixin._get_shared_http_client recreates client on new loop",
          p1 != p2, f"p1={p1} p2={p2}")


# ── 2. Invalid-tool 3-round loop detection ───────────────────────────────────
def test_2_invalid_tool_retries() -> None:
    from core import duo_runner as dr

    src = (ROOT / "core" / "duo_runner.py").read_text(encoding="utf-8")
    # Ensure the unconditional reset right after _dr_think_only_retries = 0 is gone.
    bad_block = "_dtool_msgs.append(_dr_msg)\n                        _dr_think_only_retries = 0\n                        _dr_invalid_tool_retries = 0"
    check("2a duo_runner no longer unconditionally resets _dr_invalid_tool_retries before tool exec",
          bad_block not in src)

    retries = 0
    stopped = False
    stop_msg = None
    for _r in range(3):
        dtool_msgs = [
            {"role": "assistant", "tool_calls": [{"id": "c1"}]},
            {"role": "tool", "content": '[TOOL_ERROR] {"error": {"code": "TOOL_NOT_FOUND", "message": "bad"}}'},
        ]
        retries, stopped, stop_msg, _ = dr._duo_post_tool_round_checks(
            dtool_msgs,
            dr_tcs=[{"id": "c1"}],
            invalid_tool_retries=retries,
            drop_notices=[],
            validated_tcs=[{"id": "c1"}],
            salvage_notes=[],
        )
    check("2b _duo_post_tool_round_checks stops after 3 consecutive invalid-tool rounds",
          retries == 3 and stopped is True and "3 rounds in a row" in str(stop_msg),
          f"retries={retries} stopped={stopped} msg={stop_msg!r}")

    # A valid round resets the counter back to 0.
    retries_ok, stopped_ok, _, _ = dr._duo_post_tool_round_checks(
        [
            {"role": "assistant", "tool_calls": [{"id": "c1"}]},
            {"role": "tool", "content": "ok: file read"},
        ],
        dr_tcs=[{"id": "c1"}],
        invalid_tool_retries=2,
        drop_notices=[],
        validated_tcs=[{"id": "c1"}],
        salvage_notes=[],
    )
    check("2c _duo_post_tool_round_checks resets invalid_tool_retries to 0 on valid round",
          retries_ok == 0 and stopped_ok is False,
          f"retries_ok={retries_ok} stopped_ok={stopped_ok}")


# ── 3. Quoted & JSON credential redaction ────────────────────────────────────
def test_3_quoted_credential_redaction() -> None:
    from tools.runner import _redact_secret_text as R

    c1 = R('export API_KEY="sk-live-12345" && echo ok')
    check("3a redacts double-quoted API_KEY preserving quotes",
          'API_KEY="***"' in c1 and "sk-live-12345" not in c1, f"got={c1!r}")

    c2 = R("PGPASSWORD='my secret pass' psql")
    check("3b redacts single-quoted password with spaces",
          "PASSWORD='***'" in c2 and "my secret pass" not in c2, f"got={c2!r}")

    c3 = R('{"api_key": "sk-proj-999", "token": "tok_abc", "user": "alice"}')
    check("3c redacts JSON-quoted api_key and token without touching user",
          '"api_key": "***"' in c3 and '"token": "***"' in c3
          and "sk-proj-999" not in c3 and "tok_abc" not in c3 and '"user": "alice"' in c3,
          f"got={c3!r}")

    c4 = R('curl -H "Authorization: Bearer eyJsecret123" https://example.com')
    check("3d redacts quoted Authorization Bearer header",
          "Bearer ***" in c4 and "eyJsecret123" not in c4 and "https://example.com" in c4,
          f"got={c4!r}")


# ── 4. Read-guard path existence oracle prevention ───────────────────────────
def test_4_read_guard_no_existence_oracle() -> None:
    from tools import runner as tr

    with tempfile.TemporaryDirectory(prefix="p2_oracle_") as td:
        root = Path(td)
        ws = root / "ws"
        ws.mkdir()
        outside = root / "outside_exists.txt"
        outside.write_text("exists\n", encoding="utf-8")
        inside = ws / "inside_exists.txt"
        inside.write_text("inside\n", encoding="utf-8")
        secret_in_ws = ws / ".env"
        secret_in_ws.write_text("API_KEY=1\n", encoding="utf-8")

        with patch.object(tr, "_read_guard_enabled", return_value=True), \
             patch.object(tr, "_write_guard_enabled", return_value=True):
            err_out, _ = tr._enforce_read_write_guards(
                "edit_file", {"path": str(outside)}, ws, "direct_full",
                set(), set(), set(), workspace_lock=str(ws),
            )
            err_sec, _ = tr._enforce_read_write_guards(
                "write_file", {"path": ".env"}, ws, "duo_full",
                set(), set(), set(), workspace_lock=str(ws),
            )
            err_in, _ = tr._enforce_read_write_guards(
                "edit_file", {"path": "inside_exists.txt"}, ws, "direct_full",
                set(), set(), set(), workspace_lock=str(ws),
            )
            patch_txt = "--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n-API_KEY=1\n+API_KEY=2\n"
            err_ap, _ = tr._enforce_read_write_guards(
                "apply_patch", {"patch": patch_txt}, ws, "direct_full",
                set(), set(), set(), workspace_lock=str(ws),
            )

        check("4a out-of-workspace existing file returns PATH_OUTSIDE_WORKSPACE (not READ_REQUIRED)",
              err_out is not None and "PATH_OUTSIDE_WORKSPACE" in err_out and "READ_REQUIRED" not in err_out,
              f"got={err_out!r}")
        check("4b secret existing file returns SECRET_PATH_DENIED (not READ_REQUIRED)",
              err_sec is not None and "SECRET_PATH_DENIED" in err_sec and "READ_REQUIRED" not in err_sec,
              f"got={err_sec!r}")
        check("4c in-workspace unread existing file still returns READ_REQUIRED",
              err_in is not None and "READ_REQUIRED" in err_in, f"got={err_in!r}")
        check("4d apply_patch on secret existing file returns SECRET_PATH_DENIED (not READ_REQUIRED)",
              err_ap is not None and "SECRET_PATH_DENIED" in err_ap and "READ_REQUIRED" not in err_ap,
              f"got={err_ap!r}")


# ── 5. _check_action_approval cancellation cleanup ───────────────────────────
def test_5_approval_cancel_cleanup() -> None:
    from tools import runner as tr
    import infra.run_control as rc

    async def _run():
        run_id = "p2_cancel_approval_run"
        rc._run_abort_registry[run_id] = asyncio.Event()
        tok = tr._current_run_id.set(run_id)
        try:
            with patch("core.state.settings", {
                "duo_action_approval_enabled": True,
                "duo_action_approval_timeout_s": 30,
            }):
                task = asyncio.create_task(
                    tr._check_action_approval(
                        "run_bash", {"cmd": "rm -rf ./tmp_demo"}, Path(tempfile.gettempdir())
                    )
                )
                # Let the task enter the approval wait state.
                for _ in range(30):
                    if run_id in tr._pending_approvals and run_id in rc._pause_events:
                        break
                    await asyncio.sleep(0.01)
                entered = (run_id in tr._pending_approvals and run_id in rc._pause_events)
                task.cancel()
                cancelled = False
                try:
                    await task
                except asyncio.CancelledError:
                    cancelled = True
                cleaned = (
                    run_id not in tr._pending_approvals
                    and str(run_id) not in tr._approval_auto_off_events
                    and run_id not in rc._pause_events
                )
                return entered, cancelled, cleaned
        finally:
            tr._current_run_id.reset(tok)
            rc._run_abort_registry.pop(run_id, None)

    entered, cancelled, cleaned = asyncio.run(_run())
    check("5a task entered approval wait and propagated CancelledError",
          entered and cancelled, f"entered={entered} cancelled={cancelled}")
    check("5b cancellation cleaned up _pending_approvals, auto_off_events, and pause state",
          cleaned, f"cleaned={cleaned}")


if __name__ == "__main__":
    test_1_http_client_lifecycle()
    test_2_invalid_tool_retries()
    test_3_quoted_credential_redaction()
    test_4_read_guard_no_existence_oracle()
    test_5_approval_cancel_cleanup()
    print(f"\nResult: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
