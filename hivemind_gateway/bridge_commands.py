"""Telegram gateway slash-command & run-override mixin for RunBridge."""
from __future__ import annotations

import copy
import dataclasses
import datetime as _dt
import re
from typing import Any, TYPE_CHECKING

from httpx import HTTPError

from .hive_client import HiveUnreachable

if TYPE_CHECKING:
    import asyncio

STALE_JOURNAL_S = 180.0
# Run modes accepted via /mode (the /stream BODY field - the browser
# UI's own mode in settings stays untouched). Friendly aliases map to
# the engine's names (index.html mode buttons). "agentic" is a phone-side
# COMPOSITE: engine mode "auto" + duo_agentic_mode body flag (the engine
# reads that key straight from the /stream body).
MODE_CHOICES = ("auto", "agentic", "simple", "pipeline")
MODE_ALIASES = {"chat": "simple", "direct": "simple"}
_MODE_COMMANDS = {"simple": "chat"}  # engine name -> what is typed after /mode
_MODE_DESCRIPTIONS = {
    "auto": "duo agent with full tools (files/shell/git) - use for tasks",
    "agentic": "duo + agentic loop (thorough, slower)",
    "simple": "quick chat: talking + web only, NO file tools",
    "pipeline": "pipeline run",
}



def _ctx_label(tokens) -> str:
    """32768 -> 32k, 70000 -> 70k, 31744 -> 31k."""
    n = int(tokens)
    return f"{n // (1000 if n % 1000 == 0 else 1024)}k"


class _BridgeCommandsMixin:
    if TYPE_CHECKING:
        # Cross-mixin contract: bound on RunBridge or sibling mixins.
        hive: Any
        state: Any
        ms: Any
        _run_lock: asyncio.Lock
        _stop_requested: bool
        _ended_by_stop: bool
        verbose: bool

        def _tg_chat(self) -> dict | None: ...
        def follow_ui_enabled(self) -> bool: ...
        def _pinned_chat(self) -> dict | None: ...
        async def _ui_chat_target_info(self, after_phone: bool = True) -> tuple[str, str]: ...
        async def _auto_chat(self) -> tuple[str, str]: ...
        def use_browser_chat(self, chat_id: str) -> None: ...
        def leave_browser_chat(self) -> None: ...
        async def _mirror_notes_left(self, rid: str) -> None: ...
        _open_own_approval: dict | None
        async def own_answer(self, text: str) -> str: ...
        async def current_chat_id(self) -> str: ...
        async def mirror_send(self, text: str) -> str: ...
        async def _ensure_chat(self) -> dict: ...
        async def _placeholder_info(self) -> dict: ...
        async def resolve_chat_workspace(self, chat_id: str) -> tuple[str, bool]: ...
        def _format_workspace_label(
            self, ws: str, is_placeholder: bool, *, short_name: bool = False
        ) -> str: ...
        def _busy_note(self) -> str: ...
        @staticmethod
        def _short_path(path: str) -> str: ...
        def _clear_run(self) -> None: ...
        def _mirror(self) -> dict: ...
        def _mirror_reset(self, m: dict) -> None: ...

    # -- busy heuristic against the server journal ------------------------

    async def _journal_busy(self) -> str | None:
        from . import bridge as _b
        try:
            j = await self.hive.journal()
        except (HiveUnreachable, OSError):
            return None  # offline is handled by the run itself
        if not isinstance(j, dict) or not j.get("active"):
            return None
        if j.get("done") or j.get("aborted"):
            return None
        age = _b.time.time() - float(j.get("ts") or 0)
        if age > _b.STALE_JOURNAL_S:
            return None
        rid = str(j.get("run_id") or "?")
        return (f"⏳ A run is already active ({rid}) - probably started "
                "from the browser/UI. There is deliberately no "
                "queue.")

    # -- commands -----------------------------------------------------------

    async def stop(self) -> str:
        run = self.state.data.get("active_run") or {}
        rid = run.get("run_id")
        if run:
            self._ended_by_stop = True
        if not rid:
            if run:
                # P0 (edge audit 2026-11-03): the engine may still be starting.
                # Clearing the latch here made the late run_id frame crash and
                # left the engine run alive. Ask for a stop; the run_id frame
                # aborts as soon as it arrives.
                self._stop_requested = True
                return ("⏹ Stop requested - the run will be aborted as soon "
                        "as the engine confirms it.")
            # ORPHAN-STOP (audit 2026-11-03): after a restart the latch may
            # be cleared while the engine still runs (adopted as mirror).
            # /stop must still be able to abort it via the journal.
            try:
                _j = await self.hive.journal() if hasattr(self.hive, "journal") else None
            except (HiveUnreachable, OSError):
                _j = None
            _jid = ""
            if isinstance(_j, dict) and _j.get("active") and not _j.get("done"):
                _jid = str(_j.get("run_id") or "")
            if _jid:
                try:
                    await self.hive.abort_run(_jid)
                    return f"⏹ Abort sent for {_jid}."
                except (HiveUnreachable, OSError, HTTPError) as exc:
                    return f"❌ /stop failed ({exc}) - the run may still be running."
            return "No run active."
        try:
            resp = await self.hive.abort_run(rid)
            code = getattr(resp, "status_code", 500)
            if code == 404:
                # 2026-10-05 (live): 404 = the engine no longer knows this
                # run (it already ended). Clear the latch EITHER WAY - a
                # failed fallback must not leave active_run latched, or
                # every further text gets the busy note until restart.
                # The run's own chat_id is the reliable fallback target
                # (tg_chat can be absent after a state wipe).
                self._clear_run()
                chat_id = (run.get("chat_id")
                           or (self._tg_chat() or {}).get("hive_chat_id")
                           or "")
                if chat_id:
                    await self.hive.abort_chat(chat_id)
                    return (f"⏹ Run {rid} was unknown to the server - "
                            "chat abort sent as fallback; run cleared.")
                return (f"⏹ Run {rid} was unknown to the server - it "
                        "had already ended; run cleared.")
            if code < 300:
                self._stop_requested = True
                return f"⏹ Abort sent for {rid}."
            # A rejected abort is NOT a success: the run may still hold VRAM.
            return (f"❌ /stop not accepted (HTTP {code}) - run {rid} may "
                    "still be running, please check the PC!")
        except HTTPError as exc:
            # deep audit N6: raise_for_status in the fallback must not
            # break the visible-failure invariant of /stop
            return (f"❌ /stop failed ({exc}) - run {rid} may still "
                    "be running, please check the PC!")
        except (HiveUnreachable, OSError) as exc:
            # /stop must fail VISIBLY: an orphaned run holds VRAM
            return f"❌ /stop failed ({exc}) - run {rid} may still " \
                   "be running, please check the PC!"

    async def new_chat_busy_note(self) -> str | None:
        """Return a busy message if an own or UI/engine run is active, else None."""
        if self._run_lock.locked() or self.state.data.get("active_run"):
            return self._busy_note()
        return await self._journal_busy()

    async def prepare_new_chat(self) -> dict:
        """Check whether /new should ask before clearing default_workspace files."""
        busy = await self.new_chat_busy_note()
        if busy:
            return {"status": "busy", "text": busy}
        fn = getattr(self.hive, "placeholder_status", None)
        ph: dict = {}
        if fn is not None:
            res = await fn()
            ph = res if isinstance(res, dict) else {}
        files = list(ph.get("files") or [])
        if files:
            return {
                "status": "confirm",
                "files": files,
                "count": int(ph.get("count") or len(files)),
                "path": str(ph.get("path") or ""),
            }
        text = await self.new_chat(clear_placeholder=True)
        return {"status": "done", "text": text}

    async def new_chat(self, *, clear_placeholder: bool = True) -> str:
        busy = await self.new_chat_busy_note()
        if busy:
            return busy
        cleared = 0
        if clear_placeholder:
            clear_fn = getattr(self.hive, "clear_placeholder", None)
            if clear_fn is not None:
                try:
                    res = await clear_fn()
                except (HTTPError, HiveUnreachable) as exc:
                    _code = getattr(exc, "status_code", None)
                    if _code is None:
                        _code = getattr(getattr(exc, "response", None), "status_code", None)
                    if _code == 409:
                        return ("⏳ An active HiveMind run is in progress — "
                                "cannot clear default_workspace.")
                    raise
                if isinstance(res, dict):
                    cleared = int(res.get("cleared") or 0)
        from . import bridge as _b
        now_ts = _b.time.time()
        title = "[TG] Telegram " + _dt.datetime.now().astimezone() \
            .strftime("%Y-%m-%d %H:%M")
        created = await self.hive.create_chat(title)
        mapping = {
            "hive_chat_id": str(created["id"]),
            "title": title,
            "created_at": created.get("chat", {}).get("created_at", ""),
            "new_chat_ts": now_ts,
        }
        self.state.data["tg_chat"] = mapping
        self.state.data.pop("followed_chat", None)
        self.state.data.pop("pinned_chat", None)
        self.state.save()
        extra = (f"\n🧹 Cleared {cleared} file(s) from default_workspace."
                 if cleared > 0 else "")
        return f"🆕 New HiveMind chat: {title} ({mapping['hive_chat_id']}).{extra}"

    async def decider_text(self, arg: str) -> str:
        """DECIDER (2026-10-22): /decider bare = status, on|off|shadow =
        set routing_decider in the ENGINE settings. off frees the encoder
        model (~1.8 GB RAM); on loads it lazily at the next decision."""
        _a = (arg or "").strip().lower()
        try:
            s = await self.hive.settings()
        except (HiveUnreachable, OSError) as exc:
            return f"❌ Engine unreachable: {exc}"
        if not _a:
            _m = (s or {}).get("routing_decider") or "off"
            _mdl = (s or {}).get("routing_decider_model") or "default"
            return (f"🎛 Decider: {_m} (on|off|shadow)\n"
                    f"model: {_mdl}\n"
                    "off frees the encoder RAM; on routes via the CPU encoder.")
        if _a not in ("on", "off", "shadow"):
            return "❌ /decider on|off|shadow"
        try:
            await self.hive.patch_settings({"routing_decider": _a})
        except (HiveUnreachable, OSError) as exc:
            return f"❌ Engine unreachable: {exc}"
        extra = (" - the encoder model is freed from RAM." if _a == "off"
                 else " - the model loads at the next decision.")
        return f"🎛 Decider: {_a}{extra}"

    async def status_text(self) -> str:
        run = self.state.data.get("active_run") or {}
        mapping = self._tg_chat() or {}
        ov = self.state.data.get("run_overrides") or {}
        tools = self.state.data.get("tools")
        tools_txt = ("on" if tools is True else "off" if tools is False
                     else "engine default")
        _restr = getattr(self.ms, "phone_restricted", True)
        restr_txt = ("web + text only" if _restr
                     else "off" if _restr is False else "unknown")
        # audit G1 + version-skew detection: state the invariant plainly -
        # the gateway forces the approval gate for every phone run, but
        # ONLY if the engine lifts the body key (gateway_overrides marker).
        if getattr(self.ms, "engine_gate_support", True):
            gate_line = ("approvals: phone runs gated (ask/deny per /gate; "
                         "UI runs follow the engine toggle live)")
        else:
            gate_line = ("⚠️ gate enforcement INACTIVE - engine too old; "
                         "switch on duo_action_approval_enabled in the UI")
        # ACTIVE-RUN VISIBILITY (2026-10-16, live report): /status showed
        # "active run: none" while an agentic coder run was active in the
        # UI - the gateway state only tracks PHONE runs. Ask the engine
        # journal (unscoped = most recently active run) so a UI run shows
        # too; when it IS the phone run, no extra line.
        own = str(run.get("run_id") or "")
        engine_extra = ""
        try:
            j = await self.hive.journal()
        except (HiveUnreachable, OSError, ValueError):
            engine_extra = "engine run: unknown (engine unreachable)"
        else:
            _jid = str((j or {}).get("run_id") or "")
            if _jid and (j or {}).get("active") \
                    and not (j or {}).get("done") \
                    and not (j or {}).get("aborted") \
                    and _jid != own:
                engine_extra = f"engine run (UI): {_jid[:18]}…"
        active_txt = f"active run: {own}" if own else "active run: none"
        if engine_extra:
            active_txt += "\n" + engine_extra
        # ROUTING VISIBILITY (2026-10-22, user request): /status shows the
        # decider state, planner source and model — so a spoken note's route
        # is explainable from the phone.
        try:
            _settings_fn = getattr(self.hive, "settings", None)
            _rs = await _settings_fn() if _settings_fn else {}
        except (HiveUnreachable, OSError, AttributeError):
            _rs = {}  # fakes/old engines without a settings endpoint
        _rd = str((_rs or {}).get("routing_decider") or "").strip()
        mode = self._mode_label(_rs or {})
        if self.effective_phone_mode(_rs or {})[0] in ("chat", "simple", "direct"):
            # ROUTING-N/A: a conversational mode answers directly; the decider
            # is never consulted, so naming it here only caused confusion.
            _routing = "routing: not used in chat mode"
        elif _rd:
            _routing = (f"routing: decider {_rd}"
                        + (f" · planner {(_rs or {}).get('routing_planner') or 'auto'}"
                           if (_rs or {}).get("routing_planner") else "")
                        + f" · model {(_rs or {}).get('routing_decider_model') or 'default'}")
        else:
            _routing = "routing: decider off (keyword rules)"
        _pin = self._pinned_chat()
        _ui_cid, _ui_title = ("", "")
        if _pin is None and hasattr(self.hive, "get_chats"):
            _ui_cid, _ui_title = await self._auto_chat()
        if _pin:
            _active_cid = str(_pin["hive_chat_id"])
            _active_title = str(_pin.get("title") or "").strip()
            _chat_line = (f"{_active_title[:42]} ({_active_cid}) [pinned]"
                          if _active_title and _active_title != _active_cid
                          else f"{_active_cid} [pinned]")
        elif _ui_cid:
            _active_cid = _ui_cid
            _chat_line = (f"{_ui_title[:42]} ({_ui_cid}) [PC chat]"
                          if _ui_title and _ui_title != _ui_cid
                          else f"{_ui_cid} [PC chat]")
        else:
            _active_cid = str(mapping.get("hive_chat_id") or "")
            _chat_line = (_active_cid + " [TG]") if _active_cid else "- none yet"
        _ws_cid = _active_cid
        _ws_map = mapping.get("workspace") or ""
        if _ws_cid:
            _ws_res, _ws_is_ph = await self.resolve_chat_workspace(_ws_cid)
            _ws_txt = self._format_workspace_label(_ws_res, _ws_is_ph)
        elif _ws_map:
            _ws_txt = self._short_path(_ws_map)
        else:
            _ws_ph = await self._placeholder_info()
            _ws_txt = ("default_workspace (placeholder)"
                       if _ws_ph.get("path") else "engine default")
        _eff_m = str(ov.get("reasoning_effort") or (_rs or {}).get("reasoning_effort") or "auto")
        _eff_p = str(ov.get("planner_reasoning_effort") or (_rs or {}).get("planner_reasoning_effort") or "auto")
        _eff_txt = _eff_m + (f" · planner: {_eff_p}" if _eff_p != "auto" else "")
        _git_pol = str((_rs or {}).get("git_model_push_policy") or "ask").strip().lower()
        _mirror_on = bool((_rs or {}).get("telegram_mirror_enabled"))
        _stale_s = int(getattr(self.cfg, "update_max_age_s", 60) or 60)
        import time as _t_st
        _now_st = _t_st.time()
        _up_s = max(0, int(_now_st - float(getattr(self, "_proc_start", _now_st) or _now_st)))
        _up_txt = f"{_up_s // 3600}h {(_up_s % 3600) // 60}m" if _up_s >= 3600 else f"{_up_s // 60}m"
        return (
            "📡 Gateway status\n"
            "\n"
            f"chat: {_chat_line}\n"
            f"workspace: {_ws_txt}\n"
            f"mode (phone runs): {mode}\n"
            f"effort: {_eff_txt}\n"
            + "".join(f"{line}\n" for line in self._setup_lines(_rs or {})) +
            f"tools (simple runs): {tools_txt}\n"
            f"phone restrict: {restr_txt}\n"
            f"thinking (/verbose): {'on' if self.verbose else 'off'}\n"
            f"{_routing}\n"
            f"git push policy (/git): {_git_pol}\n"
            f"mirror: {'on' if _mirror_on else 'off'} · stale window: {_stale_s}s · uptime: {_up_txt}\n"
            "\n"
            f"{gate_line}\n"
            f"engine: {getattr(self.ms, 'engine_version', '?')}\n"
            "\n"
            f"{active_txt}")

    async def git_text(self, arg: str) -> str:
        """Show workspace git remote & push policy, or set git_model_push_policy."""
        a = (arg or "").strip().lower()
        if a in ("ask", "auto", "off"):
            try:
                r = await self.hive.set_setting("git_model_push_policy", a)
            except (HiveUnreachable, OSError) as exc:
                return f"🔌 could not set git push policy: {exc}"
            if getattr(r, "status_code", 200) >= 300:
                return f"❌ git push policy not changed (HTTP {r.status_code})"
            desc = {
                "ask": "model asks before git_push / git_repo create (recommended).",
                "auto": "model may push and create GitHub repos without asking.",
                "off": "model push & repo creation blocked (local git only).",
            }[a]
            return f"🌿 Git push policy: {a} — {desc}"
        if a:
            return "❌ /git [ask|auto|off]"
        try:
            s = await self.hive.settings()
        except (HiveUnreachable, OSError) as exc:
            return f"❌ Engine unreachable: {exc}"
        pol = str((s or {}).get("git_model_push_policy") or "ask").strip().lower()
        ws_path = ""
        _cur_cid = ""
        if hasattr(self, "current_chat_id"):
            try:
                _cur_cid = str(await self.current_chat_id() or "")
            except (HiveUnreachable, OSError, AttributeError, ValueError):
                _cur_cid = ""
        _cur_cid = _cur_cid or str((self._tg_chat() or {}).get("hive_chat_id") or "")
        if _cur_cid and hasattr(self, "resolve_chat_workspace"):
            try:
                _res_ws, _ = await self.resolve_chat_workspace(_cur_cid)
                ws_path = str(_res_ws or "").strip()
            except (HiveUnreachable, OSError, ValueError):
                ws_path = ""
        if not ws_path:
            ws_path = str((self._tg_chat() or {}).get("workspace") or (s or {}).get("workspace") or "").strip()
        branch = "-"
        remote = "(none)"
        try:
            gs_fn = getattr(self.hive, "git_status", None)
            if gs_fn:
                gs = await gs_fn(ws_path)
                if isinstance(gs, dict):
                    branch = str(gs.get("branch") or "-")
                    remote = str(gs.get("workspace_remote") or "(none — local only)")
        except (HiveUnreachable, OSError, ValueError):
            remote = "(unavailable)"
        return (
            "🌿 Git status\n"
            f"branch: {branch}\n"
            f"origin: {remote}\n"
            f"model push policy: {pol}\n"
            "Change with: /git ask | /git auto | /git off"
        )

    def toggle_verbose(self) -> str:
        self.verbose = not self.verbose
        self.state.data["verbose"] = self.verbose
        self.state.save()
        return ("💭 Thinking: on - the model's private thinking is shown, folded up."
                if self.verbose else
                "💭 Thinking: off - you still see what the agent tells you and its steps.")

    # -- /mode: telegram-side run mode (stream BODY field, never settings)

    def effective_phone_mode(self, engine_settings: dict) -> tuple[str, str]:
        """(mode, source) for a phone run.

        The UI owns the default: a `/mode` override only survives while the
        engine mode is unchanged since it was set. Changing the mode in the
        browser therefore flips Telegram back to the frontend mode.
        """
        override = str(self.state.data.get("mode") or "").strip()
        if override and override not in (*MODE_CHOICES, *MODE_ALIASES):  # saved by an older version
            override = self.state.data["mode"] = ""
            self._invalidate_chat_runconf()
            self.state.save()
        engine_mode = str((engine_settings or {}).get("mode") or "").strip()
        seen = str(self.state.data.get("mode_engine_seen") or "")
        if override:
            if engine_mode and seen and engine_mode != seen:
                self.state.data["mode"] = ""
                self.state.data["mode_engine_seen"] = ""
                self._invalidate_chat_runconf()
                self.state.save()
                return (engine_mode, "frontend")
            return (override, "phone")
        return (engine_mode or "auto", "frontend")

    def _mode_label(self, engine_settings: dict) -> str:
        """The mode phone runs use now, in the words of /mode and the browser."""
        mode, source = self.effective_phone_mode(engine_settings)
        if source == "phone":
            mode = MODE_ALIASES.get(mode, mode)
            return _MODE_COMMANDS.get(mode, mode)
        browser = {"simple": "Chat", "code_duo": "Code"}.get(mode, mode.capitalize())
        return "same as in the browser" + (f" (now {browser})" if (engine_settings or {}).get("mode") else "")

    async def mode_text(self, arg: str) -> str:
        """/mode            -> current mode + per-mode explanations
        /mode <name>      -> set for TELEGRAM runs only
        /mode browser     -> no own mode, follow the browser (also: off)
        Aliases: chat|direct -> simple."""
        from . import bridge as _b
        arg = (arg or "").strip().lower()
        listing = "\n".join(
            [f"  • /mode {_MODE_COMMANDS.get(name, name)} - {_b._MODE_DESCRIPTIONS[name]}"
             for name in _b.MODE_CHOICES]
            + ["  • /mode browser - no own mode, use the one set in the browser"])
        if not arg:
            try:
                _s = await self.hive.settings() or {}
            except (HiveUnreachable, OSError, ValueError):
                _s = {}
            return (f"Mode (Telegram): {self._mode_label(_s)}\n\n{listing}\n\n"
                    "Only for phone runs; the browser keeps its own mode. "
                    "Changing the mode in the browser resets this one.")
        if arg in ("browser", "off", "aus", "default"):
            self.state.data["mode"] = ""
            self.state.data["mode_engine_seen"] = ""
            self._invalidate_chat_runconf()
            self.state.save()
            return ("Mode (Telegram): same as in the browser\n\n"
                    "Phone runs now use the mode set in the browser.")
        name = _b.MODE_ALIASES.get(arg, arg)
        if name not in _b.MODE_CHOICES:
            return "❌ Unknown mode.\n\n" + listing
        self.state.data["mode"] = name
        # MODE-BASELINE: remember the engine mode AT THE MOMENT of the
        # override. Filling it lazily on the next run meant a UI change made
        # in between never counted as a change, and a stale "auto" override
        # kept the phone on the decider route while the browser said chat.
        try:
            _s = await self.hive.settings()
            self.state.data["mode_engine_seen"] = str((_s or {}).get("mode") or "")
        except (HiveUnreachable, OSError, AttributeError, ValueError):
            self.state.data["mode_engine_seen"] = ""
        self._invalidate_chat_runconf()
        self.state.save()
        why = ("File-capable - use this for tasks."
               if name != "simple" else
               "NO file tools here - talk + web only!")
        return (f"Mode (Telegram): {_MODE_COMMANDS.get(name, name)}\n\n"
                f"  • {_b._MODE_DESCRIPTIONS[name]}\n"
                f"{why}\n\n"
                "Phone-only - the browser UI keeps its own mode.")

    async def mode_card(self, arg: str = "") -> tuple[str, dict]:
        """Answer to /mode and the buttons to change it."""
        from .commands import mode_keyboard
        text = await self.mode_text(arg)
        own = str(self.state.data.get("mode") or "")
        return text, mode_keyboard(_MODE_COMMANDS.get(own, own) or "browser")

    # -- /models, /setModel, /cancel: model + ctx/preset selection -------

    PENDING_TTL_S = 600

    def _stream_overrides(self, ov_store=None) -> dict:
        """Model/ctx keys for a run: from the chat's pinned run config
        (chat_runconf, ov_store) or the owner's current defaults. Merged
        into the run's settings snapshot by the engine (chat_run.py:154).
        Empty unless configured."""
        ov = (ov_store if ov_store is not None
              else self.state.data.get("run_overrides")) or {}
        out: dict = {}
        model = ov.get("model")
        if model:
            out["duo_planner_model"] = out["duo_coder_model"] = out["direct_model"] = model
        if "planner_on" in ov:
            out["duo_planner"] = bool(ov["planner_on"])
        if "web" in ov:
            out["duo_websearch_enabled"] = out["pipeline_websearch_enabled"] = bool(ov["web"])
        # /planner override: a SEPARATE planner model (duo runs)
        planner_model = ov.get("planner_model")
        if planner_model:
            out["duo_planner_model"] = planner_model
        # deep audit N5: clamp - the engine clamps the planner ctx at
        # 131072 but NOT the coder ctx; a fat-fingered phone value must
        # not wedge the shared VRAM
        pctx = ov.get("planner_ctx")
        if pctx:
            out["duo_planner_ctx_target"] = min(int(pctx), 131072)
        cctx = ov.get("coder_ctx")
        if cctx:
            for _ck in ("duo_coder_ctx_agentic", "duo_coder_ctx_normal", "direct_ctx_target"):
                out[_ck] = min(int(cctx), 131072)
        if pctx and pctx != cctx:
            out["duo_planner_use_coder_ctx"] = False
        tools = self.state.data.get("tools")
        tier = str(self.state.data.get("direct_tools_tier") or "").strip().lower()
        if tier in ("off", "websearch", "readonly", "research", "mcp", "python", "full"):
            tier = "readonly" if tier in ("websearch", "readonly") else tier
            out["direct_tools_tier"] = tier
            out["direct_tools_enabled"] = tier != "off"
        elif tools is not None:
            out["direct_tools_enabled"] = bool(tools)
        for _rk in ("reasoning_effort", "planner_reasoning_effort"):
            _rv = str(ov.get(_rk) or "").strip().lower()
            if _rv and _rv != "auto":
                out[_rk] = _rv
        # audit G1: FORCE the engine's approval gate for every phone run -
        # this restores the documented "gated tools are auto-denied from
        # the phone" invariant even when the engine-global toggle
        # (duo_action_approval_enabled, default false) is off. The body
        # can only raise the gate to ON, never lower it. 2026-10-05: the
        # owner can opt out for assistant-style use (phone runs that
        # SHOULD write files) via gateway.toml force_approval_gate=false -
        # with it off, the engine-global toggle alone governs the gate.
        if self.cfg.force_approval_gate:
            out["duo_action_approval_enabled"] = True
        return out

    async def _web_search_down(self, prompt: str, web_on: bool) -> bool:
        """True when web search is switched on but SearXNG does not answer. The
        run then gets no web tools: small models went on to fetch search pages
        by hand. A prompt with a link keeps them, reading a page needs no SearXNG."""
        if not web_on or re.search(r"https?://", prompt):
            return False
        try:
            return not await self.hive.web_search_up()
        except (HiveUnreachable, HTTPError, OSError, ValueError):
            return False  # unknown: leave the run as it is

    def _chat_runconf(self, chat_id: str, engine_settings: dict) -> dict:
        """The phone-side parameters this chat started with.

        Owner rule (2026-10-28): UI runs use the UI settings, phone chats
        use the phone settings, and ANSWERING inside an existing chat keeps
        the parameters that chat started with. Only a phone command
        (/mode, /setModel, /ctx, /planner) changes them - it drops the pin
        (_invalidate_chat_runconf) and the next run re-snapshots the new
        defaults. The engine settings stay shared with the UI; only these
        overrides are pinned per chat."""
        store = self.state.data.setdefault("chat_runconf", {})
        conf = store.get(chat_id)
        if conf is None:
            _eff, _src = self.effective_phone_mode(engine_settings)
            conf = {"run_overrides": copy.deepcopy(
                        self.state.data.get("run_overrides") or {}),
                    "mode": (_eff if _src == "phone" else "")}
            store[chat_id] = conf
            self.state.save()
        return conf

    def _invalidate_chat_runconf(self) -> None:
        """A phone command changed the phone defaults - drop every chat pin
        so the next run re-snapshots them (the command wins over the pin)."""
        if self.state.data.pop("chat_runconf", None) is not None:
            self.state.save()

    def _pending(self) -> dict | None:
        from . import bridge as _b
        p = self.state.data.get("pending_setup")
        if not p:
            return None
        if _b.time.time() - float(p.get("ts", 0)) > self.PENDING_TTL_S:
            self.state.data["pending_setup"] = None
            self.state.save()
            return None
        return p

    MODEL_BUTTONS_MAX = 60  # Telegram takes 100 buttons and ~10 KB per message

    def _phone_setup(self, s: dict, chosen: dict | None = None) -> dict:
        """What a phone run uses: the phone's own choice, else the browser's."""
        from core.ctx_overrides import _ctx_override_lookup
        ov: dict = (self.state.data.get("run_overrides") if chosen is None else chosen) or {}
        agents = s.get("agents") or {}
        mode, source = self.effective_phone_mode(s)
        agentic = mode == "agentic" or (source == "frontend" and s.get("duo_agentic_mode"))
        coder = ov.get("model") or (agents.get("duo_coder") or {}).get("model") or s.get("duo_coder_model")
        coder_ctx = (ov.get("coder_ctx")
                     or _ctx_override_lookup(s.get("ctx_overrides") or {}, coder or "", "duo_coder")
                     or s.get("duo_coder_ctx_agentic" if agentic else "duo_coder_ctx_normal"))
        chat_ctx = s.get("direct_ctx_target") or ((s.get("ctx_overrides") or {}).get("roles") or {}).get("direct")
        shared = s.get("duo_planner_use_coder_ctx", True)
        web = s.get("pipeline_websearch_enabled" if mode == "pipeline" else "duo_websearch_enabled")
        return {
            "chat": ov.get("model") or (agents.get("direct") or {}).get("model"),
            "chat_ctx": ov.get("coder_ctx") or chat_ctx,
            "coder": coder, "coder_ctx": coder_ctx,
            "planner_on": bool(ov.get("planner_on", s.get("duo_planner_enabled"))),
            "planner": ov.get("planner_model") or ov.get("model") or s.get("duo_planner_model") or coder,
            "planner_ctx": ov.get("planner_ctx") or (coder_ctx if shared else s.get("duo_planner_ctx_target")),
            "web": bool(ov.get("web", web)),
        }

    def _setup_lines(self, s: dict) -> list[str]:
        """Models, planner, context and web search of phone runs, one line each."""
        ov = self.state.data.get("run_overrides") or {}
        use = self._phone_setup(s)

        def line(label: str, text: str, *own: str) -> str:
            return f"{label}: {text}" + (" 📱" if any(k in ov for k in own) else "")

        def model(role: str) -> str:
            size = use[f"{role}_ctx"]
            return (use[role] or "automatic") + (f" · {_ctx_label(size)} context" if size else "")

        return [line("Chat", model("chat"), "model", "coder_ctx"),
                line("Coder", model("coder"), "model", "coder_ctx"),
                line("Planner", f"on · {model('planner')}", "planner_on", "planner_model", "model", "planner_ctx")
                if use["planner_on"] else line("Planner", "off", "planner_on"),
                line("Web search", "on" if use["web"] else "off", "web")]

    async def _setup_card(self) -> tuple[str, dict]:
        """/setup: what the next phone run uses, and the buttons to change it."""
        from .commands import value_keyboard
        try:
            s = await self.hive.settings() or {}
        except (HiveUnreachable, OSError, ValueError):
            s = {}
        ov = self.state.data.get("run_overrides") or {}
        use = self._phone_setup(s)
        mode, source = self.effective_phone_mode(s)
        note = {"simple": "Chat mode uses the chat model only; coder and planner work in auto and agentic.",
                "auto": "Auto: questions go to the chat model, tasks to the coder. Small tasks skip the planner.",
                }.get(MODE_ALIASES.get(mode, mode), "")
        efforts = [str(ov.get(k) or s.get(k) or "auto").replace("none", "off")
                   for k in ("reasoning_effort", "planner_reasoning_effort")]
        text = "\n".join([
            "⚙️ The next phone run uses\n",
            f"Mode: {self._mode_label(s)}" + (" 📱" if source == "phone" else ""),
            *self._setup_lines(s),
            f"Effort: {efforts[0]} · planner {efforts[1]}"
            + (" 📱" if "reasoning_effort" in ov or "planner_reasoning_effort" in ov else ""),
            "\n📱 = set on the phone, the rest is as in the browser.",
            note if s else "🔌 HiveMind is not reachable, so the browser's values are missing here."]).rstrip()

        def switch(command: str, label: str, on: bool) -> list[dict]:
            return value_keyboard(command, [(("✓ " if on else "") + f"{label} on", "on"),
                                            (("" if on else "✓ ") + f"{label} off", "off")], 2)["inline_keyboard"][0]

        return text, {"inline_keyboard": [
            [{"text": "Mode …", "callback_data": "mode:"}, {"text": "Effort …", "callback_data": "effort:coder:"}],
            switch("planner", "Planner", use["planner_on"]),
            switch("web", "Web search", use["web"]),
            *value_keyboard("setup", [("Model …", "setmodel"), ("Planner model …", "planner"),
                                      ("Context …", "ctx_coder"), ("Planner context …", "ctx_planner"),
                                      ("Preset …", "preset"), ("All as in the browser", "browser")],
                            per_row=2)["inline_keyboard"]]}

    async def setup_change(self, name: str, value: str) -> str:
        """Set one value of the /setup card; returns what was done."""
        change = {"setmodel": self.set_model, "planner": self.planner_text, "ctx": self.ctx_text,
                  "preset": self.preset_text, "web": self.web_text}.get(name)
        if change:
            return await change(value)
        if name == "cancel" or (name == "setup" and (value or "").strip().lower() == "browser"):
            return self.reset_overrides()
        return "Settings"

    async def picker(self, name: str) -> tuple[str, dict]:
        """What /setup and a bare /models, /planner, /preset, /ctx or /chat show:
        the current value and a button per choice, numbered like the command."""
        from .commands import BACK_TO_SETUP, item_value, value_keyboard
        ov = self.state.data.get("run_overrides") or {}
        if name == "chat":
            text = await self.chat_text("")
            chats = self.state.data.get("last_chat_list") or []
            return text, value_keyboard("chat", [
                (f"{i}. {c['title'][:38]}", c["id"]) for i, c in enumerate(chats, 1)
            ] + [("Last PC chat", "auto")])
        if name.startswith("ctx"):
            role = "planner" if name == "ctx_planner" else "coder"
            own = ov.get(f"{role}_ctx")
            sizes = [(f"{k}k", str(k * 1024)) for k in (8, 16, 32, 48, 64, 96, 128)]
            keyboard = value_keyboard("ctx", [
                (("✓ " if value == str(own or "off") else "") + label, f"{role} {value}")
                for label, value in [*sizes, ("As in the browser", "off")]], per_row=4)
            keyboard["inline_keyboard"].append([BACK_TO_SETUP])
            return (f"{'Planner context' if role == 'planner' else 'Context of chat and coder'}: "
                    f"{_ctx_label(own) if own else 'as in the browser'}\n"
                    "Tap a size or send a number (32k or 32768).", keyboard)
        if name == "preset":
            names = self._preset_names(await self.hive.get_presets())
            keyboard = value_keyboard("preset", [
                (f"{i}. {n}", item_value("preset", n, i)) for i, n in enumerate(names, 1)])
            keyboard["inline_keyboard"].append([BACK_TO_SETUP])
            return (("Load which preset? It applies to the phone and the browser.\n"
                     "Tap it or send its number.") if names else "No presets saved yet.", keyboard)
        if name not in ("setmodel", "planner"):
            return await self._setup_card()
        planner = name == "planner"
        data = await self.hive.get_models()
        models = data.get("models") or []
        if not models:
            return "No models found (empty engine response).", value_keyboard("setmodel", [])
        profs = {p.get("name"): p for p in (data.get("profiles") or [])}
        current = ov.get("planner_model" if planner else "model") or ""
        labels = [f"{'✓ ' if m == current else ''}{i}. {m}"
                  + "".join(icon for key, icon in (("thinking", " 💭"), ("vision", " 👁"), ("tool_call", " 🔧"))
                            if profs.get(m, {}).get(key))
                  for i, m in enumerate(models, 1)]
        reset = "Same as in the browser"
        head = (f"{'Planner model (picking one switches the planner on)' if planner else 'Model for phone runs'}: "
                f"{current or reset[0].lower() + reset[1:]}\n"
                "Tap a model or send its number. 💭 thinks · 👁 sees images · 🔧 uses tools")
        shown = self.MODEL_BUTTONS_MAX
        command = "planner" if planner else "setmodel"
        options = [(("" if current else "✓ ") + reset, "browser")]
        options += [(label, item_value(command, m, i))
                    for i, (label, m) in enumerate(zip(labels[:shown], models), 1)]
        keyboard = value_keyboard(command, options)
        keyboard["inline_keyboard"].append([BACK_TO_SETUP])
        return "\n".join([head, *labels[shown:]]), keyboard

    @staticmethod
    def _pick(items: list[str], arg: str) -> str | None:
        """The item called arg (buttons) or with that number in the list."""
        if arg in items:
            return arg
        return items[int(arg) - 1] if arg.isdecimal() and 1 <= int(arg) <= len(items) else None

    @staticmethod
    def _preset_names(raw) -> list[str]:
        """Preset names in the order /preset <number> counts them."""
        if isinstance(raw, dict):
            return sorted(raw)
        return [x if isinstance(x, str) else str(x.get("name", "?")) for x in (raw or [])]

    async def set_model(self, arg: str) -> str:
        """Pick a model by /models number or name - applies IMMEDIATELY to
        upcoming runs (no quiz). ctx via /ctx, preset via /preset."""
        arg = (arg or "").strip()
        if arg.lower() in ("off", "browser", "default"):
            self._set_override(model=None)
            return "✅ Model for phone runs: same as in the browser"
        try:
            data = await self.hive.get_models()
        except (HiveUnreachable, OSError) as exc:
            return f"🔌 HiveMind unreachable: {exc}"
        models = data.get("models") or []
        name = self._pick(models, arg)
        if name is None:
            return f"❌ No model '{arg}' in the list (1–{len(models)}): /models"
        prof = next((p for p in (data.get("profiles") or [])
                     if p.get("name") == name), {})
        can_think = bool(prof.get("thinking"))
        self.state.data["pending_setup"] = None
        self._set_override(model=name)
        return f"✅ Model set: {name}" + ("" if can_think else " (cannot think)")

    def _set_override(self, **values) -> None:
        """Store phone choices (None = as in the browser), also for the current chat."""
        ov = self.state.data.setdefault("run_overrides", {})
        for key, value in values.items():
            ov.pop(key, None)
            if value is not None:
                ov[key] = value
        self._invalidate_chat_runconf()
        self.state.save()

    async def web_text(self, arg: str) -> str:
        """/web <on|off|browser> - web search for phone runs."""
        a = (arg or "").strip().lower()
        if a not in ("on", "off", "browser"):
            return "❌ /web on, /web off or /web browser."
        self._set_override(web=None if a == "browser" else a == "on")
        if a == "on":
            try:
                if not await self.hive.web_search_up():
                    return "⚠️ Web search: on, but SearXNG does not answer (is Docker running?)"
            except (HiveUnreachable, HTTPError, OSError, ValueError):
                return "✅ Web search: on (HiveMind unreachable, SearXNG not checked)"
        return f"✅ Web search: {'as in the browser' if a == 'browser' else a}"

    async def ctx_text(self, arg: str) -> str:
        """/ctx [coder|planner] <number|off> - context of phone runs. "coder" is
        also the chat's; without a role it is set for all of them."""
        words = (arg or "").lower().split()
        roles = [words.pop(0)] if words and words[0] in ("coder", "planner") else ["coder", "planner"]
        a = "".join(words)
        label = "Planner context" if roles == ["planner"] else "Context"
        if a in ("off", "aus", "browser") or (a.removesuffix("k").isdecimal() and not int(a.removesuffix("k"))):
            self._set_override(**{f"{r}_ctx": None for r in roles})
            return f"✅ {label}: as in the browser"
        if not a.removesuffix("k").isdecimal():
            return "❌ /ctx 32k, /ctx planner 32k or /ctx off."
        tokens = int(a.removesuffix("k"))
        if a.endswith("k") or tokens < 1024:  # 32 and 32k both mean 32768
            tokens *= 1024
        tokens = min(tokens, 131072)
        self._set_override(**{f"{r}_ctx": tokens for r in roles})
        return f"✅ {label}: {tokens} tokens"

    async def planner_text(self, arg: str) -> str:
        """/planner <on|off|browser|number|name> - the planner of phone runs."""
        a = (arg or "").strip()
        if a.lower() in ("on", "off", "aus"):
            on = a.lower() == "on"
            self._set_override(planner_on=on)
            return f"✅ Planner: {'on' if on else 'off'}"
        if a.lower() == "browser":
            self._set_override(planner_on=None, planner_model=None)
            return "✅ Planner: as in the browser"
        try:
            data = await self.hive.get_models()
        except (HiveUnreachable, OSError) as exc:
            return f"🔌 HiveMind unreachable: {exc}"
        models = data.get("models") or []
        name = self._pick(models, a)
        if name is None:
            return f"❌ No model '{a}' in the list (1–{len(models)}): /planner"
        self._set_override(planner_on=True, planner_model=name)
        return f"✅ Planner: on, with {name}"

    async def preset_text(self, arg: str) -> str:
        """/preset <no> - load a preset globally (phone + UI)."""
        a = (arg or "").strip()
        try:
            raw = await self.hive.get_presets()
        except (HiveUnreachable, OSError) as exc:
            return f"🔌 Presets unavailable: {exc}"
        names = self._preset_names(raw)
        name = self._pick(names, a)
        if name is None:
            return f"❌ No preset '{a}' in the list (1–{len(names)}): /preset"
        resp = await self.hive.load_preset(name)
        if getattr(resp, "status_code", 500) >= 300:
            return (f"❌ Preset '{name}' could not be loaded - "
                    "nothing changed.")
        return (f"✅ Preset '{name}' loaded (global - phone + "
                "UI).")

    async def chat_text(self, arg: str) -> str:
        """/chat [number|id|auto] - inspect or pin active HiveMind chat."""
        a = (arg or "").strip()
        al = a.lower()
        if al in ("auto", "off", "unpin", "clear", "reset"):
            had = self.state.data.pop("pinned_chat", None) is not None
            if had:
                self.state.save()
            # "auto" = the chat the browser used last, else the phone's own one
            cid, title = await self._ui_chat_target_info(after_phone=False)
            if cid:
                self.use_browser_chat(cid)
            else:
                self.leave_browser_chat()
            where = (f"PC chat: {title[:48] or cid}" if cid else "the phone's own [TG] chat")
            return ("🔓 Chat unpinned. " if had else "") + f"Now in {where}."
        if a:
            cached = list(self.state.data.get("last_chat_list") or [])
            if a.isdecimal() and not cached:
                chats = await self.hive.get_chats()
                cached = [
                    {"id": str(c.get("id") or ""), "title": str(c.get("title") or "Untitled")}
                    for c in (chats or [])[:10] if isinstance(c, dict) and c.get("id")
                ]
            picked = None
            if a.isdecimal() and len(a) < 8:  # 8 digits are a chat id
                idx = int(a)
                if 1 <= idx <= len(cached):
                    picked = cached[idx - 1]
                elif cached:
                    return f"❌ {idx} out of range 1–{len(cached)}. List: /chat"
            if picked is None:
                chats = await self.hive.get_chats()
                for c in chats or []:
                    if not isinstance(c, dict):
                        continue
                    cid = str(c.get("id") or "")
                    if cid == a or cid.startswith(a):
                        picked = {"id": cid, "title": str(c.get("title") or "Untitled")}
                        break
            if picked is None or not picked.get("id"):
                return f"❌ Chat '{a}' not found. Run /chat to list recent chats."
            cid = str(picked["id"])
            title = str(picked.get("title") or "Untitled")
            self.state.data["pinned_chat"] = {"hive_chat_id": cid, "title": title}
            self.state.data.pop("followed_chat", None)
            self._invalidate_chat_runconf()
            self.state.save()
            return (f"📌 Pinned chat: {title[:48]} ({cid})\n"
                    "All Telegram messages stay in this chat until /new or /chat auto.")

        chats = await self.hive.get_chats()
        pin = self._pinned_chat()
        tg = self._tg_chat() or {}
        ui_cid, _ = await self._auto_chat()
        active_cid = (str(pin["hive_chat_id"]) if pin
                      else (ui_cid or str(tg.get("hive_chat_id") or "")))
        items = [c for c in (chats or []) if isinstance(c, dict) and c.get("id")][:10]
        self.state.data["last_chat_list"] = [
            {"id": str(c.get("id")), "title": str(c.get("title") or "Untitled")}
            for c in items
        ]
        self.state.save()
        if pin:
            hdr = f"📌 Pinned: {str(pin.get('title') or pin['hive_chat_id'])[:42]} ({pin['hive_chat_id']})"
        elif ui_cid:
            hdr = f"🔗 PC chat: {ui_cid}"
        elif active_cid:
            hdr = f"💬 Phone chat: {active_cid}"
        else:
            hdr = "💬 No active chat yet"
        lines = [hdr, ""]
        if not items:
            lines.append("No saved HiveMind chats found.")
        else:
            lines.append("Recent chats:")
            for i, c in enumerate(items, 1):
                cid = str(c.get("id"))
                title = str(c.get("title") or "Untitled").replace("\n", " ")[:38]
                cnt = int(c.get("msg_count") or 0)
                mark = " ◀ active" if cid == active_cid else ""
                lines.append(f"{i}. {title} ({cid}, {cnt}m){mark}")
        lines.append("")
        lines.append("Tap a chat or send its number. Fresh chat: /new")
        return "\n".join(lines)

    async def effort_card(self, target: str) -> tuple[str, dict]:
        """Current thinking effort and the buttons to change it."""
        from .commands import effort_keyboard
        try:
            engine = await self.hive.settings() or {}
        except (HiveUnreachable, OSError, ValueError):
            engine = {}
        phone = self.state.data.get("run_overrides") or {}

        def _now(key: str) -> str:
            own = str(phone.get(key) or "")
            return (f"{own} (phone)" if own
                    else f"{engine.get(key) or 'auto'} (engine)").replace("none", "off")

        key = "planner_reasoning_effort" if target == "planner" else "reasoning_effort"
        return ("🧠 Thinking effort for phone runs:\n"
                f"  Direct / Coder: {_now('reasoning_effort')}\n"
                f"  Planner: {_now('planner_reasoning_effort')}\n\n"
                f"Buttons set: {'Planner' if target == 'planner' else 'Direct / Coder'}. "
                "Applies from the next run. auto follows the engine. "
                "Own value: /effort 0.85 (a model with fixed levels runs the nearest one)",
                effort_keyboard(target, str(phone.get(key) or "")))

    async def effort_text(self, arg: str) -> str:
        """/effort [planner] [level|auto] - thinking effort override for phone runs."""
        aliases = {
            "auto": "auto", "default": "auto", "reset": "auto",
            "off": "none", "none": "none", "disabled": "none", "false": "none", "0": "none",
            "on": "on", "enabled": "on", "true": "on", "1": "on",
            "min": "minimal", "minimal": "minimal",
            "low": "low", "med": "medium", "medium": "medium",
            "high": "high", "max": "max", "xhigh": "max", "maximum": "max",
        }
        tokens = [t.strip().lower() for t in (arg or "").split() if t.strip()]
        ov = self.state.data.setdefault("run_overrides", {})
        if not tokens or tokens == ["planner"]:
            return (await self.effort_card("planner" if tokens else "coder"))[0]
        target_key = "reasoning_effort"
        target_lbl = "Direct / Coder"
        if tokens[0] in ("planner", "plan"):
            target_key = "planner_reasoning_effort"
            target_lbl = "Planner"
            tokens = tokens[1:]
        level = aliases.get(tokens[0], "") if len(tokens) == 1 else ""
        if len(tokens) == 1 and re.fullmatch(r"0?[.,]\d+", tokens[0]):
            number = round(float(tokens[0].replace(",", ".")), 2)
            level = f"{min(0.99, number):g}" if number else ""
        if not level:
            return ("❌ Use /effort [planner] <auto|off|on|minimal|low|medium|high|max> "
                    "or a number from 0.01 to 0.99.")
        if level == "auto":
            ov.pop(target_key, None)
            msg = f"🧠 Effort ({target_lbl}): auto (follows engine/UI defaults)."
        else:
            ov[target_key] = level
            msg = f"🧠 Effort ({target_lbl}): {level} (applies to upcoming phone runs)."
        self._invalidate_chat_runconf()
        self.state.save()
        return msg

    def reset_overrides(self) -> str:
        self.state.data.update(run_overrides={}, pending_setup=None, mode="", mode_engine_seen="")
        self._invalidate_chat_runconf()
        self.state.save()
        return "✅ Phone runs use everything as in the browser again"

    async def gate_text(self, arg: str) -> str:
        """Chat control of the phone approval policy (ask|deny|off) plus
        the MID-RUN TOGGLE (R4, owner): /gate on|off flips the ENGINE-WIDE
        duo_action_approval_enabled - that key is read per gated call, so
        a mirrored UI run picks it up live (cards start/stop mid-run).
        Posts EXACTLY one gateway-owned key to /settings - the blanket
        'never touch POST /settings' taboo is amended for this single
        surgical write by owner decision 2026-10-05 (the UI select writes
        the same key)."""
        arg = (arg or "").strip().lower()
        if arg in ("on", "off"):
            # R5 (audit): explicit semantics - on = approvals everywhere
            # (engine-wide toggle + phone ask), off = everywhere off. The
            # phone policy keys ride along so both surfaces stay consistent.
            _on = arg == "on"
            try:
                await self.hive.set_setting("duo_action_approval_enabled", _on)
                await self.hive.set_setting(
                    "telegram_approval_mode", "ask" if _on else "off")
            except (HiveUnreachable, OSError) as exc:
                return f"🔌 could not set: {exc}"
            if hasattr(self.ms, "telegram_approval_mode"):
                self.ms.telegram_approval_mode = "ask" if _on else "off"
            # OWNER OVERRIDE (2026-10-07, live, translated: "turn the gate off on
            # the phone - it acts weird"): the chat command is the owner's voice
            # - it lifts the gateway.toml force_approval_gate floor as
            # well. Without this, /gate off degraded phone runs to DENY
            # (floor re-pinned the gate: no questions, but shell/write/git
            # silently refused) while the chat claimed approvals were off.
            # Persisted in the gateway state; /gate ask|deny does NOT touch
            # it, and a fresh install falls back to the toml default.
            self.cfg = dataclasses.replace(
                self.cfg, force_approval_gate=_on)
            try:
                self.state.data["gate_force"] = _on
                self.state.save()
            except (OSError, AttributeError, TypeError):
                pass  # runtime override still active for this process
            if not _on:
                await self._allow_waiting_call()
            return ("🛡 Approvals " + ("ON - approval cards for gated calls, "
                    "everywhere (UI + phone); phone runs gated again."
                    if _on else
                    "OFF - gated calls run without asking, in browser and "
                    "phone runs, also in the one that is working now. "
                    "Careful. /gate ask brings the questions back."))
        arg = (arg or "").strip().lower()
        if arg in ("ask", "deny", "off"):
            try:
                await self.hive.set_setting("telegram_approval_mode", arg)
            except (HiveUnreachable, OSError) as exc:
                return f"🔌 could not set: {exc}"
            if hasattr(self.ms, "telegram_approval_mode"):
                self.ms.telegram_approval_mode = arg
            why = {
                "ask": "gated calls wait for YOUR tap (1 once / "
                       "2 always-this-chat / 3 deny).",
                "deny": "gated calls are auto-denied (safe default).",
                "off": "no gate force - the engine global toggle "
                       "decides (ungated when it is off).",
            }[arg]
            return (f"🛡 Approval mode (phone runs): {arg}\n\n"
                    f"  • {why}\n\n"
                    "A running phone run that asks or denies follows from its "
                    "next call, others from the next run. The browser shows "
                    "the same setting under Telegram.")
        cur = getattr(self.ms, "telegram_approval_mode", None)
        cur_txt = cur if cur in ("ask", "deny", "off") else "deny (default)"
        _floor = ("safety force ON" if self.cfg.force_approval_gate
                  else "safety force lifted by /gate")
        return ("🛡 Approval mode (phone runs): " + cur_txt + "\n"
                + _floor + "\n\n"
                "  • ask - gated calls wait for YOUR tap\n"
                "  • deny - gated calls are auto-denied (safe default)\n"
                "  • off - no gate force (engine global toggle decides)\n\n"
                "Set with /gate ask|deny|off; /gate on|off is the master.")

    async def _allow_waiting_call(self) -> None:
        """Approvals were just switched off: the call that waits for a tap
        right now goes ahead as well."""
        if self._open_own_approval and self._open_own_approval.get("kind") != "ask":
            await self.own_answer("1")
        elif self._mirror().get("approval_sig") and self._mirror().get("approval_kind") != "ask":
            await self.mirror_send("1")

    async def workspace_text(self, arg: str) -> str:
        """/workspace <path|default> - set the workspace of the [TG] chat so
        phone runs execute there (chat workspace wins at resolve time)."""
        path = (arg or "").strip().strip('"').strip("'")
        if not path:
            cid = ""
            if hasattr(self, "current_chat_id"):
                try:
                    cid = str(await self.current_chat_id() or "")
                except (HiveUnreachable, OSError, AttributeError, ValueError):
                    cid = ""
            cid = cid or str((self._tg_chat() or {}).get("hive_chat_id") or "")
            if cid:
                cur, is_ph = await self.resolve_chat_workspace(cid)
                label = self._format_workspace_label(cur, is_ph)
            else:
                ph = await self._placeholder_info()
                label = ("default_workspace (placeholder)"
                         if ph.get("path") else "- not set (engine default)")
            return (f"Workspace (Telegram): {label}.\n"
                    "Set with /workspace <path> (or /workspace default).")
        if path.lower() in ("default", "clear", "reset", "placeholder"):
            mapping = await self._ensure_chat()
            chat_id = mapping["hive_chat_id"]
            r = await self.hive.get_chat(chat_id)
            r.raise_for_status()
            chat = r.json()
            rev = int(chat.get("rev") or 0)
            for _attempt in (0, 1):
                resp = await self.hive.put_chat_meta(
                    chat_id, {"workspace": "", "base_rev": rev})
                if resp.status_code == 409:
                    body = resp.json()
                    rev = int(body.get("rev") or 0)
                    continue
                resp.raise_for_status()
                tg_map = self._tg_chat()
                if isinstance(tg_map, dict):
                    tg_map.pop("workspace", None)
                    self.state.data["tg_chat"] = tg_map
                    self.state.save()
                return ("📁 Workspace (Telegram) reset to default_workspace "
                        "(placeholder).\nFiles in default_workspace stay "
                        "until /new.")
            raise HiveUnreachable("workspace reset conflict (409 twice)")
        # audit G11 / deep-audit N9: the chat workspace IS the tool
        # confinement root for phone runs - a typo must not silently
        # re-point the agent. The gateway runs on the same machine, so a
        # local existence check is authoritative here (POST /settings does
        # the same for its workspace key). Drive roots are refused: with
        # G1's gate force they would be safe-ish, but "agent rooted at C:\"
        # is never what a typo meant.
        from pathlib import Path as _Path
        _p = _Path(path).expanduser()
        if not _p.exists():
            return (f"❌ Path does not exist: {path}\n"
                    "/workspace needs an existing folder.")
        if not _p.is_dir():
            return (f"❌ Path is not a folder: {path}\n"
                    "/workspace needs an existing folder.")
        try:
            _p_res = _p.resolve()
        except OSError:
            _p_res = _p
        if _p.parent == _p or _p_res.parent == _p_res:
            return (f"❌ Drive root ({path}) is deliberately not "
                    "allowed - please name a concrete folder.")
        mapping = await self._ensure_chat()
        chat_id = mapping["hive_chat_id"]
        if not mapping.get("followed") and not mapping.get("pinned"):
            tg_map = self._tg_chat()
            if isinstance(tg_map, dict) and str(tg_map.get("hive_chat_id") or "") == chat_id:
                from . import bridge as _b
                tg_map["last_active_ts"] = _b.time.time()
                self.state.data["tg_chat"] = tg_map
                self.state.save()
        r = await self.hive.get_chat(chat_id)
        r.raise_for_status()
        chat = r.json()
        rev = int(chat.get("rev") or 0)
        for _attempt in (0, 1):
            resp = await self.hive.put_chat_meta(
                chat_id, {"workspace": path, "base_rev": rev})
            if resp.status_code == 409:
                body = resp.json()
                rev = int(body.get("rev") or 0)
                continue
            resp.raise_for_status()
            mapping["workspace"] = path
            if not mapping.get("followed") and not mapping.get("pinned"):
                self.state.data["tg_chat"] = mapping
                self.state.save()
            return (f"📁 Workspace (Telegram) set: {self._short_path(path)}\n"
                    "Phone runs now work there - the agent can read "
                    "from this folder. /workspace without an argument "
                    "shows the current path.")
        raise HiveUnreachable("workspace write conflict (409 twice)")

    def tools_text(self, arg: str) -> str:
        """/tools <off|websearch|research|mcp|python|full|browser> - per-run direct access level.

        Mirrors the UI's Chat Tools radio group. It rides the run body
        (direct_tools_enabled + direct_tools_tier), so the desktop setting
        stays untouched. File access is still confined to the workspace.
        """
        aliases = {"on": "full", "an": "full", "1": "full",
                   "off": "off", "aus": "off", "0": "off",
                   "web": "readonly", "websearch": "readonly",
                   "read": "readonly", "readonly": "readonly",
                   "research": "research", "mcp": "mcp",
                   "py": "python", "python": "python",
                   "full": "full", "all": "full"}
        labels = {"off": "off (plain chat)", "readonly": "websearch only",
                  "research": "web + read", "mcp": "MCP + web + read",
                  "python": "read + python", "full": "full (read/write/shell)"}
        a = (arg or "").strip().lower()
        cur = str(self.state.data.get("direct_tools_tier") or "").strip().lower()
        if not cur:
            cur = "full" if self.state.data.get("tools") is True else (
                "off" if self.state.data.get("tools") is False else "")
        if not a:
            cur_txt = labels.get(cur, "same as in the browser")
            return (f"Direct access (Telegram): {cur_txt}.\n\n"
                    "  /tools off        - plain chat, no tools\n"
                    "  /tools websearch  - web search/fetch only\n"
                    "  /tools research   - web + read files\n"
                    "  /tools mcp        - connected MCP servers + web + read\n"
                    "  /tools python     - read files + run_python\n"
                    "  /tools full       - read/write/shell (workspace-locked)\n"
                    "  /tools browser    - same as in the browser")
        if a == "browser":
            self.state.data["direct_tools_tier"], self.state.data["tools"] = "", None
            self.state.save()
            return "Direct access (Telegram): same as in the browser, from the next phone run on."
        if a not in aliases:
            return ("❌ Use /tools off | websearch | research | mcp | python | full | browser.")
        tier = aliases[a]
        self.state.data["direct_tools_tier"] = tier
        self.state.data["tools"] = tier != "off"
        self.state.save()
        return (f"Direct access (Telegram): {labels[tier]}. "
                "Applies to the next phone run; the workspace lock stays on. "
                "For file/shell access also check /restrict off.")

    async def stop_mirror(self) -> str | None:
        """Abort the mirrored engine run, if any. Returns the note or
        None when no mirror session is active."""
        m = self._mirror()
        rid = m.get("run_id")
        if not rid:
            return None
        try:
            resp = await self.hive.abort_run(rid)
            code = getattr(resp, "status_code", 500)
        except (HiveUnreachable, OSError) as exc:
            return (f"❌ /stop for mirror run {rid} failed "
                    f"({exc}) - may still be running, check the PC!")
        self._mirror_reset(m)
        await self._mirror_notes_left(str(rid))
        if code == 404:
            return (f"⏹ Mirror run {rid} was unknown to the server - "
                    "mirror ended.")
        return f"⏹ Abort sent for mirror run {rid}."
