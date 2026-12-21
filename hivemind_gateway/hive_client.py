"""HiveMind client — SSE + REST (WP2 wires the real flows; the shapes
here follow docs/gateway_contract.md).

Every transport failure surfaces as HiveUnreachable: the bridge turns
that into a readable phone message. Raw httpx exceptions must never
escape this module — realrun bug #4 (2026-10-05) was exactly that: a
ConnectError from create_chat killed the whole gateway instead of
answering the phone with "offline".
"""
from __future__ import annotations

import json
from urllib.parse import quote
from typing import Any

import httpx

DONE_STOP_REASONS = (
    "completed", "error", "model_load_failed", "timeout", "hard_stop",
    "graceful_stop", "loop_detected", "wedge_escalated", "halted",
    "aborted", "max_tool_rounds", "verification_required_after_write",
    "tool_round_error",
)


class HiveUnreachable(RuntimeError):
    def __init__(self, message: str = "", *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class HiveClient:
    @staticmethod
    def _check_status(r: httpx.Response, path: str) -> None:
        if r.status_code >= 400:
            raise HiveUnreachable(
                f"{path} HTTP {r.status_code}", status_code=r.status_code)

    def __init__(self, base_url: str):
        self._base = base_url.rstrip("/")
        # trust_env=False: loopback traffic must NEVER detour through a
        # proxy configured in the environment (HTTP_PROXY etc.) — the
        # engine hop is local by contract.
        self._client = httpx.AsyncClient(
            base_url=self._base, trust_env=False,
            timeout=httpx.Timeout(60.0, connect=5.0))

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict | None = None) -> httpx.Response:
        try:
            return await self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise HiveUnreachable(str(exc)) from None

    async def _post_json(self, path: str, body: dict) -> httpx.Response:
        try:
            return await self._client.post(path, json=body)
        except httpx.HTTPError as exc:
            raise HiveUnreachable(str(exc)) from None

    async def _put_json(self, path: str, body: dict) -> httpx.Response:
        try:
            return await self._client.put(path, json=body)
        except httpx.HTTPError as exc:
            raise HiveUnreachable(str(exc)) from None

    async def health(self) -> dict:
        r = await self._get("/health")
        if r.status_code != 200:
            raise HiveUnreachable(f"/health HTTP {r.status_code}")
        return r.json()

    async def journal(self, run_id: str = "", after: int = 0) -> dict:
        """GET /run/journal — {active, run_id, done, aborted, ts, frames, n, base}.
        Busiest heuristic the server offers until the WP3 409 guard.
        With run_id: THAT run's journal (audit G7: always scope when the
        id is known — the unscoped endpoint answers with the most recently
        ACTIVE run, which can be the wrong one when two runs are alive).
        JOURNAL-AFTER (audit A2, 2026-10-23): `after` is the logical frame
        cursor the server already understands (frames[after-base:]) — the
        mirror used to re-download ALL frames on every 5 s tick."""
        params: dict[str, object] | None = {"run_id": run_id} if run_id else None
        if after:
            params = dict(params or {})
            params["after"] = int(after)
        r = await self._get("/run/journal", params=params)
        if r.status_code != 200:
            raise HiveUnreachable(f"/run/journal HTTP {r.status_code}")
        return r.json()

    async def patch_settings(self, patch: dict) -> dict:
        """POST /settings (partial update) - gateway commands like /decider
        write single engine keys this way. Raises HiveUnreachable on any
        non-200 (the caller answers the phone user)."""
        r = await self._post_json("/settings", patch)
        if r.status_code != 200:
            raise HiveUnreachable(f"/settings HTTP {r.status_code}: {r.text[:120]}")
        return r.json() if r.content else {}

    async def settings(self) -> dict:
        """GET /settings — the gateway reads (never writes) it so the
        HiveMind UI can veto the whole integration
        (telegram_gateway_enabled=false => the gateway shuts down)."""
        r = await self._get("/settings")
        if r.status_code != 200:
            raise HiveUnreachable(f"/settings HTTP {r.status_code}")
        return r.json()

    async def git_status(self, workspace: str = "") -> dict:
        """GET /git/status for the active workspace (best-effort)."""
        params = {"workspace": workspace} if workspace else None
        r = await self._get("/git/status", params=params)
        if r.status_code != 200:
            raise HiveUnreachable(f"/git/status HTTP {r.status_code}")
        data = r.json()
        return data if isinstance(data, dict) else {}

    async def set_setting(self, key: str, value) -> httpx.Response:
        """POST /settings with EXACTLY one gateway-owned key (2026-10-05
        owner decision: the chat may toggle the phone approval policy —
        the old blanket 'gateway never touches POST /settings' taboo is
        amended for this surgical single-key write; the UI select writes
        the same key)."""
        return await self._post_json("/settings", {key: value})

    async def extract_document(self, raw: bytes) -> dict:
        """POST /documents/extract with the raw file body.

        Returns {"text", "pages", ...} on success or {"code", "error"} - the
        engine answers 4xx with a DOC_* code for every handled failure, so a
        caller never sees an exception for a bad PDF.
        """
        try:
            r = await self._client.post(
                "/documents/extract", content=raw,
                headers={"Content-Type": "application/pdf"},
                timeout=httpx.Timeout(120.0, connect=5.0))
        except httpx.HTTPError as exc:
            return {"code": "DOC_TRANSPORT",
                    "error": f"transport: {type(exc).__name__}"}
        try:
            data = r.json()
        except ValueError:
            return {"code": "DOC_BAD_RESPONSE",
                    "error": "engine answered without JSON"}
        return data if isinstance(data, dict) else {"code": "DOC_BAD_RESPONSE"}

    async def stt(self, audio: bytes) -> tuple[str, str]:
        """Transcribe an audio blob. Returns (text, error_code).

        The engine's POST /stt takes the RAW body, so no multipart here. Every
        failure becomes a code the caller can translate (STT_DISABLED, ...).
        """
        try:
            # STT-TIMEOUT (2026-10-22, audit): the client's global timeout is
            # 60 s, but the engine allows stt_timeout_s up to 120 s for clips
            # up to 300 s - a long clip lost the race and came back as
            # "transport: ReadTimeout" instead of a transcript. The engine's
            # documented budget wins here (read = transcribe+respond).
            r = await self._client.post(
                "/stt", content=audio,
                headers={"Content-Type": "audio/ogg"},
                timeout=httpx.Timeout(135.0, connect=5.0))
        except httpx.HTTPError as exc:
            return "", f"transport: {type(exc).__name__}"
        try:
            payload = r.json()
        except ValueError:
            return "", f"http {r.status_code}"
        if r.status_code == 200 and isinstance(payload, dict):
            text = str(payload.get("text") or "").strip()
            return (text, "") if text else ("", "STT_EMPTY")
        code = str((payload or {}).get("code") or f"http {r.status_code}")
        return "", code

    async def warm_voice(self) -> bool:
        """Ask the engine to start the TTS sidecar now (POST /tts/preload).

        Returns False when the engine answers "not enabled" - the caller only
        logs it. Never raises for a missing endpoint (older engine).
        """
        try:
            r = await self._client.post("/tts/preload", json={}, timeout=30.0)
        except httpx.HTTPError:
            return False
        if r.status_code == 200:
            try:
                return bool((r.json() or {}).get("warm"))
            except ValueError:
                return True
        return False

    async def tts(self, text: str, voice: str = "", speed: float | None = None) -> tuple[bytes, str]:
        """Synthesise a voice note (Ogg/Opus). Returns (audio, error_code)."""
        body: dict = {"text": text, "format": "opus"}
        if voice:
            body["voice"] = voice
        if speed:
            body["speed"] = speed
        try:
            r = await self._client.post("/tts", json=body, timeout=120.0)
        except httpx.HTTPError as exc:
            return b"", f"transport: {type(exc).__name__}"
        if r.status_code == 200 and r.content:
            return r.content, ""
        try:
            payload = r.json()
        except ValueError:
            payload = {}
        return b"", str((payload or {}).get("code") or f"http {r.status_code}")

    async def heartbeat(self, pid: int, data: dict) -> None:
        """POST /gateway/heartbeat (P8-lite supervisor liveness, sent
        every mirror-loop tick). Fire-and-forget: an unreachable engine
        is logged at debug and otherwise ignored — the heartbeat must
        never disturb the poll/mirror loops."""
        try:
            await self._post_json("/gateway/heartbeat",
                                  {"pid": pid, "data": data})
        except (HiveUnreachable, httpx.HTTPError) as exc:
            import logging
            logging.getLogger("hivemind_gateway.hive_client").debug(
                "heartbeat skipped: %s", exc)

    async def create_chat(self, title: str, workspace: str | None = None) \
            -> dict:
        body: dict[str, Any] = {"title": title, "messages": []}
        if workspace:
            body["workspace"] = workspace
        r = await self._post_json("/chats", body)
        self._check_status(r, "/chats")
        return r.json()

    async def put_chat_messages(self, chat_id: str, messages: list,
                                base_rev: int) -> httpx.Response:
        """Transcript write; 409 means server-wins: adopt r.json()['messages']."""
        return await self._put_json(
            f"/chats/{chat_id}", {"messages": messages, "base_rev": base_rev})

    async def put_chat_meta(self, chat_id: str, fields: dict) -> httpx.Response:
        """Partial chat update (workspace, title, ...) — same CAS: 409
        means server-wins, adopt r.json()."""
        return await self._put_json(f"/chats/{chat_id}", fields)

    async def get_chats(self) -> list:
        """Chat list of the engine (id, title, updated_at, msg_count ...)."""
        r = await self._get("/chats")
        self._check_status(r, "/chats")
        data = r.json()
        if isinstance(data, dict):
            data = data.get("chats") or []
        return data if isinstance(data, list) else []

    async def get_chat(self, chat_id: str) -> httpx.Response:
        return await self._get(f"/chats/{chat_id}")

    async def placeholder_status(self) -> dict:
        """GET /workspace/placeholder — path and current file list, {} on 404."""
        r = await self._get("/workspace/placeholder")
        if r.status_code == 404:
            return {}
        self._check_status(r, "/workspace/placeholder")
        data = r.json()
        return data if isinstance(data, dict) else {}

    async def clear_placeholder(self) -> dict:
        """POST /workspace/placeholder/clear — empty the placeholder folder."""
        r = await self._post_json("/workspace/placeholder/clear", {})
        if r.status_code == 404:
            return {"ok": True, "cleared": 0}
        self._check_status(r, "/workspace/placeholder/clear")
        data = r.json()
        return data if isinstance(data, dict) else {}

    async def abort_chat(self, chat_id: str, silent: bool = False) -> dict:
        # /abort takes chat_id as QUERY param (contract divergence #1).
        try:
            r = await self._client.post(
                "/abort",
                params={"chat_id": chat_id, "silent": str(silent).lower()})
        except httpx.HTTPError as exc:
            raise HiveUnreachable(str(exc)) from None
        self._check_status(r, "/abort")
        return r.json()

    async def purge_models(self) -> dict:
        """/purge on the phone - kill ALL loaded
        llama-servers (free VRAM). Engine route: POST /vram/kill_all."""
        r = await self._post_json("/vram/kill_all", {})
        self._check_status(r, "/vram/kill_all")
        try:
            data = r.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    async def abort_run(self, run_id: str) -> httpx.Response:
        return await self._post_json(f"/abort/{run_id}", {})

    async def decide_approval(self, run_id: str, answer: str,
                              decision_id: str = "",
                              tool: str = "") -> httpx.Response:
        """answer "1"=once, "3"=deny. The gateway NEVER sends "2".
        decision_id + tool echo the relayed card (audit G2): the engine
        uses them to drop a duplicate decision for an already-resolved
        card and to refuse a stale decision aimed at a DIFFERENT tool."""
        body: dict = {"answer": answer}
        if decision_id:
            body["decision_id"] = decision_id
        if tool:
            body["tool"] = tool
        return await self._post_json(f"/approval/decide/{run_id}", body)

    async def pending_approval(self, run_id: str) -> httpx.Response:
        return await self._get(f"/approval/pending/{run_id}")

    async def get_models(self) -> dict:
        """GET /models — {models: [names], profiles: [{name, thinking,
        vision, tool_call, ...}]}."""
        r = await self._get("/models")
        if r.status_code != 200:
            raise HiveUnreachable(f"/models HTTP {r.status_code}")
        return r.json()

    async def web_search_up(self) -> bool:
        """Does SearXNG answer? Without a real search, so it costs nothing."""
        r = await self._get("/websearch/status", params={"search": "false"})
        return r.status_code == 200 and bool((r.json() or {}).get("ok"))

    async def get_presets(self) -> dict:
        r = await self._get("/presets")
        if r.status_code != 200:
            raise HiveUnreachable(f"/presets HTTP {r.status_code}")
        return r.json()

    async def load_preset(self, name: str) -> httpx.Response:
        """POST /presets/{name}/load — GLOBAL state: sets the engine's
        active preset for UI and phone alike. The bridge warns about
        that in its confirmation."""
        return await self._post_json(f"/presets/{quote(name, safe='')}/load", {})

    # -- Automations (engine-owned scheduler, 2026-11-05) -----------------
    # The gateway owns the /cron UX; the engine owns the schedule + firing.
    # One scheduler: these methods proxy, they never evaluate next_ts.

    async def automations(self) -> dict:
        r = await self._get("/automations")
        if r.status_code != 200:
            raise HiveUnreachable(f"/automations HTTP {r.status_code}")
        return r.json()

    async def create_automation(self, job: dict) -> dict:
        r = await self._post_json("/automations", job)
        if r.status_code != 201:
            try:
                why = str((r.json() or {}).get("error") or "")
            except (ValueError, TypeError):
                why = ""
            raise HiveUnreachable(
                f"create rejected (HTTP {r.status_code}): {why}")
        return r.json()

    async def delete_automation(self, job_id: str) -> bool:
        try:
            r = await self._client.delete(f"/automations/{job_id}")
        except httpx.HTTPError as exc:
            raise HiveUnreachable(f"DELETE /automations/{job_id}: {exc}") from exc
        return r.status_code == 200

    async def run_automation(self, job_id: str) -> dict:
        r = await self._post_json(f"/automations/{job_id}/run", {})
        try:
            body = r.json() or {}
        except (ValueError, TypeError):
            body = {}
        return {"ok": r.status_code == 200, "note": str(body.get("note") or "")}

    async def automation_runs(self, job_id: str, limit: int = 10) -> dict:
        r = await self._get(f"/automations/{job_id}/runs",
                            params={"limit": str(max(1, min(100, limit)))})
        if r.status_code != 200:
            raise HiveUnreachable(
                f"/automations/{job_id}/runs HTTP {r.status_code}")
        return r.json()

    async def steer(self, run_id: str, text: str) -> httpx.Response:
        """POST /api/run/{run_id}/steer — queue a mid-run message for an
        engine run (receipt = queued, injection at the next boundary)."""
        return await self._post_json(f"/api/run/{run_id}/steer",
                                     {"text": text})

    async def stream(self, q: str, chat_id: str, images: list | None = None,
                     mode: str = "", overrides: dict | None = None,
                     workspace: str = ""):
        """Yield parsed SSE data payloads of a run. No token streaming is
        rendered — the caller decides what becomes a status update.
        `mode` travels in the REQUEST BODY only (never via POST /settings,
        which is taboo for the gateway): a Telegram-side mode therefore
        never touches what the browser UI runs. `overrides` are the
        model/ctx keys the engine merges into the run's settings
        snapshot (duo_planner_model, duo_coder_model, duo_planner_ctx_target,
        duo_coder_ctx_agentic, duo_coder_ctx_normal — verified
        chat_run.py:154). Transport breaks raise HiveUnreachable."""
        body: dict[str, Any] = {"q": q, "images": images or [],
                                "chat_id": chat_id}
        if mode:
            body["mode"] = mode
        if workspace:
            # /workspace on the phone sets the chat metadata; without this
            # body field the engine's workspace_force_ui setting won and the
            # run landed in the desktop workspace (2026-11-04 live).
            body["workspace"] = workspace
        if overrides:
            body.update(overrides)
        try:
            # STREAM-TIMEOUT (2026-10-06, live 19:47+20:20): the shared
            # client's 60 s read timeout killed the SSE connection exactly
            # during cold-engine model loads (preflight + load ≈ 60 s of
            # silence) - both stream breaks tonight were that pattern. SSE
            # frames may legitimately pause for minutes (model load, long
            # thinking, run_bash): 10 min read, 10 s connect. A genuinely
            # wedged engine still breaks the stream, and the bridge's
            # stream-broke handover takes over.
            _stream_timeout = httpx.Timeout(600.0, connect=10.0)
            async with self._client.stream("POST", "/stream", json=body,
                                           timeout=_stream_timeout) as r:
                r.raise_for_status()
                async for line in r.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    try:
                        yield json.loads(line[6:])
                    except ValueError:
                        continue  # keep-alive or malformed frame: skip
        except httpx.HTTPError as exc:
            raise HiveUnreachable(
                f"stream broke ({type(exc).__name__}: {exc or 'no detail'})"
            ) from None
