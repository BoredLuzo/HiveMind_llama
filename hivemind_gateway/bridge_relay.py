"""Engine-run mirror, approval-card callback, and steering mixin for RunBridge."""
from __future__ import annotations

import json
import time
from typing import Any, TYPE_CHECKING

from httpx import HTTPError

from . import render
from .bridge_show import new_view
from .hive_client import HiveUnreachable
from .telegram_api import TelegramApiError

# JOURNAL-AFTER (audit A2): a cursor past the window makes the server return
# the response meta with EMPTY frames — used by the second-run peek, which
# reads only run_id/active/done/aborted.
JOURNAL_META_ONLY_AFTER = 1 << 30

def _now() -> float:
    return time.monotonic()


def _card_did_matches(expected_did: str, card_did: str) -> bool:
    """Fail-closed check: require exact card_did when expected_did is non-empty."""
    if expected_did:
        return bool(card_did) and card_did == expected_did
    return not card_did




class _BridgeRelayMixin:
    if TYPE_CHECKING:
        # Cross-mixin contract: bound on RunBridge or sibling mixins.
        hive: Any
        state: Any
        cfg: Any
        ms: Any
        _handed_over: dict[str, str]
        _late_relayed: set[str]
        _sent_files: set[str]
        _proc_start: float
        _voice_sent: bool

        async def _write_turn(self, chat_id: str, turn: dict) -> int: ...
        async def _edit_status(self, message_id: Any, text: Any) -> None: ...
        def _log_note(self, text: str) -> None: ...
        async def _show_event(self, view: dict, ev: dict) -> None: ...
        async def _send_result(self, text: str, markup: dict | None, note: str = "") -> None: ...
        async def _show_thinking(self, view: dict) -> None: ...
        async def _update_block(self, view: dict, now: bool = False) -> None: ...
        async def _end_block(self, view: dict) -> None: ...
        def _final_text(self, view: dict) -> str: ...
        @staticmethod
        def _plan_text(ev: dict) -> str: ...
        async def _deliver_send_file(self, ev: dict, fallback_ws: str = "") -> None: ...
        @staticmethod
        def _format_steer_note(ev: dict) -> str: ...
        @staticmethod
        def _compute_card_did(
            rid: str, decision_id: str, preview: str, *, kind: str, ui_mirror: bool = False
        ) -> str: ...
        async def _send_approval_or_ask_card(
            self,
            rid: str,
            decision_id: str,
            tool: str,
            preview: str,
            *,
            kind: str,
            question: str = "",
            ui_mirror: bool = False,
            did_tok: str | None = None,
        ) -> str: ...
        async def _resolve_card_message(
            self, msg_id: Any, orig_text: str, badge: str
        ) -> None: ...
        @staticmethod
        def _tool_line(ev: dict) -> str | None: ...
        async def _preload_voice(self) -> None: ...
        async def _result_mode(self) -> str: ...
        async def _maybe_voice_answer(self, answer: str) -> None: ...
        def _mirror_note(self, rid: str, text: str) -> None: ...
        def _follow_mirrored_chat(self, rid: str, chat_id: str) -> str: ...
        async def _mirror_note_read(self, rid: str, ev: dict) -> None: ...
        async def _mirror_notes_left(self, rid: str) -> None: ...

    # -- P10: run takeover - mirror a UI/engine run to the phone ---------

    def _mirror(self) -> dict:
        if not hasattr(self, "_mirror_state"):
            self._mirror_state = {"run_id": None, "after": 0,
                                  "status_msg_id": None,
                                  "last_status": "", "approval_sig": None,
                                  "approval_decision_id": "",
                                  "approval_card_did": "",
                                  "approval_tool": "",
                                  "other_run_noted": "", **new_view(),
                                  "last_tick": 0.0}
        return self._mirror_state

    def _mirror_reset(self, m: dict) -> None:
        """End a mirror session - every reset site must clear the approval
        card metadata too (G2: decision_id/tool of the relayed card)."""
        m.update({"run_id": None, "chat_id": "", "after": 0, "status_msg_id": None,
                  "last_status": "", "approval_sig": None,
                  "approval_decision_id": "", "approval_card_did": "",
                  "approval_tool": "",
                  "other_run_noted": "", **new_view(),
                  "catchup_tool_lines": []})
        # A new mirror run may legitimately send the same filename again.
        self._sent_files.clear()

    def _own_run_id(self) -> str | None:
        run = self.state.data.get("active_run") or {}
        return run.get("run_id")

    def _mirror_enabled(self, engine_settings: dict) -> bool:
        """The UI toggle (telegram_mirror_enabled) gates the takeover.
        Key absent = off (fail-closed, same rule as the veto)."""
        return bool(engine_settings.get("telegram_mirror_enabled"))

    async def mirror_tick(self) -> None:
        """One mirror step (called every few seconds from the mirror
        task). Watches the engine journal for an active run that is NOT
        the gateway's own, relays it to the phone, relays approval
        cards. Never raises."""
        try:
            await self._mirror_tick_inner()
        except (HiveUnreachable, OSError) as exc:
            self._log_note(f"mirror tick: engine unreachable ({exc})")
        except (TelegramApiError, ValueError, TypeError, KeyError,
                AttributeError) as exc:
            # deep audit N3: a malformed frame must not silently kill the
            # mirror task - log and continue with the next tick
            self._log_note(f"mirror tick failed: {type(exc).__name__}: {exc}")

    def _parse_done(self, frames: list | None) -> str | None:
        """stop_reason of the LAST done frame in the journal, if any."""
        for raw in reversed(frames or []):
            if isinstance(raw, str) and '"type": "done"' in raw:
                try:
                    payload = json.loads(raw[6:])
                    return str(payload.get("stop_reason") or "completed")
                except (ValueError, TypeError):
                    continue
        return None

    async def _mirror_tick_inner(self) -> None:
        m = self._mirror()
        try:
            s = await self.hive.settings()
        except (HiveUnreachable, OSError, ValueError):
            return  # engine unreachable: nothing to mirror, keep quiet
        # UI toggle telegram_phone_restricted: stash for /status + the
        # supervisor heartbeat (best-effort view, refreshed every tick);
        # missing key = restricted (safe default)
        if hasattr(self.ms, "phone_restricted"):
            self.ms.phone_restricted = bool(s.get("telegram_phone_restricted",
                                                  True))
        if not self._mirror_enabled(s):
            if m["run_id"]:
                _off_rid = str(m["run_id"])
                self._mirror_reset(m)
                await self.ms.send_message(
                    "📴 Mirror ended (setting off in the UI).")
                await self._mirror_notes_left(_off_rid)
            return
        # audit G7: once a session is active, fetch THAT run's journal -
        # the unscoped endpoint answers with the most recently ACTIVE run,
        # which can be the wrong one when a second run starts.
        # JOURNAL-AFTER (audit A2, 2026-10-23): m["after"] is the logical
        # frame cursor this mirror already maintains — send it so the server
        # slices and the tick stops re-downloading the whole window. The
        # done/abort branch below still receives the tail frames it parses
        # (they lie AFTER the cursor by definition).
        from . import bridge as _b
        j = await self.hive.journal(m["run_id"], after=int(m.get("after") or 0)) \
            if m["run_id"] else await self.hive.journal(after=_b.JOURNAL_META_ONLY_AFTER)
        if not isinstance(j, dict) or not j.get("active") \
                or j.get("done") or j.get("aborted"):
            # nothing active: end a session, report how it ended
            if m["run_id"]:
                rid, frames = m["run_id"], j.get("frames") \
                    if isinstance(j, dict) else None
                # a run that finished between two ticks still has its last
                # frames here: show them before the result
                await self._mirror_show(m, str(rid), frames or [])
                await self._mirror_end(m, str(rid), self._parse_done(frames) or "finished")
            elif isinstance(j, dict) and j.get("done") and not j.get("aborted"):
                # R6 LATE RESULT (user feedback: messages must arrive): a run
                # that started AND finished while the mirror was not
                # attached still delivers its result - once per run id,
                # only for runs finished during THIS gateway process.
                _lr_id = str(j.get("run_id") or "")
                _lr_chat = str(j.get("chat_id") or "")
                if (_lr_id and float(j.get("ts") or 0) > self._proc_start
                        and _lr_id not in self._late_relayed
                        and _lr_id != str(self._own_run_id() or "")):
                    self._late_relayed.add(_lr_id)
                    if not j.get("frames") and int(j.get("n") or 0) > 0:
                        _full = await self.hive.journal(_lr_id, after=0)
                        if isinstance(_full, dict):
                            j = _full
                    _lr_ans, _ = self._accumulate_frames(j.get("frames") or [])
                    await self._mirror_fazit(
                        _lr_id, _lr_ans,
                        self._parse_done(j.get("frames")) or "completed",
                        chat_id=_lr_chat)
            return
        rid = str(j.get("run_id") or "")
        # deep audit N7 (confirmed as G7): while OUR run sits between
        # POST /stream and its run_id frame, active_run exists with
        # run_id None - the unscoped journal is then necessarily our own
        # run. Skip the takeover decision this tick instead of announcing
        # the gateway's own run as a takeover.
        _own = self.state.data.get("active_run")
        if not m["run_id"] and isinstance(_own, dict) \
                and not _own.get("run_id"):
            return
        if rid == str(self._own_run_id() or ""):
            self._late_relayed.add(rid)  # own path relays it
            return  # our own run reports natively; do not double-mirror
        fresh = m["run_id"] != rid
        if fresh:
            if not j.get("frames") and int(j.get("n") or 0) > 0:
                _full = await self.hive.journal(rid, after=0)
                if isinstance(_full, dict):
                    j = _full
            # VOICE-PRELOAD for mirrored runs: the phone gets a voice note for a
            # desktop run too, so the sidecar must be warm BEFORE the answer is
            # done (a cold start here cost 48 s on 2026-10-18).
            await self._preload_voice()
        if fresh:
            m.update({"run_id": rid, "chat_id": str(j.get("chat_id") or ""),
                      "after": int(j.get("n") or 0),
                      "status_msg_id": None, "last_status": "",
                      "approval_sig": None, "approval_decision_id": "",
                      "approval_card_did": "",
                      "approval_tool": "", "other_run_noted": "",
                      **new_view()})
            # R6 CATCH-UP (user feedback: messages must arrive): process the
            # pre-adoption frames SILENTLY - the answer accumulates so
            # the fazit relay at done carries the FULL result, and tool
            # repeats dedupe against pre-adoption calls. No sends here.
            _catchup_pct = 0
            _catchup_comp = False
            _catchup_lim = 0
            _duo_label = ""
            _plan_catchup = ""
            for _raw in (j.get("frames") or []):
                if not isinstance(_raw, str):
                    continue
                try:
                    _cev = json.loads(
                        _raw[6:] if _raw.startswith("data: ") else _raw)
                except ValueError:
                    continue
                if _cev.get("type") == "token":
                    if not _cev.get("closing"):  # repeats what is there
                        m["answer_parts"].append(str(_cev.get("content") or ""))
                elif _cev.get("type") == "agent" and m["answer_parts"]:
                    m["answer_parts"], m["answer_sent_upto"] = [], 0  # last phase wins
                elif _cev.get("type") == "tool_call":
                    # text before a past step is history, the phone gets
                    # what comes after it
                    if _cev.get("name") != "task_complete":
                        m["answer_sent_upto"] = len(m["answer_parts"])
                    # pre-count so a repeat loop already running before
                    # the adoption dedupes instead of re-flooding
                    _tl = self._tool_line(_cev)
                    if _tl:
                        _saw = m.setdefault("tool_relay_seen", {})
                        _saw[_tl] = _saw.get(_tl, 0) + 1
                        # CATCHUP-TOOL-DIGEST (2026-10-11): tool calls made
                        # before the mirror bound were relayed never (user request,
                        # translated: "all tool calls, not only write/read"). The last
                        # ones ride the adoption note below.
                        _ctl = m.setdefault("catchup_tool_lines", [])
                        if not _ctl or _ctl[-1] != _tl:
                            _ctl.append(_tl)
                elif _cev.get("type") == "ctx_meter":
                    # TG-AUDIT: STATE events are silently skipped in the
                    # replay (no spam), but the mirror must still land on
                    # the CURRENT state - milestones already passed are
                    # pre-marked and a live compression is announced once.
                    try:
                        _e = int(_cev.get("est_tokens") or 0)
                        _l = int(_cev.get("ctx_limit") or 0)
                    except (TypeError, ValueError):
                        _e = _l = 0
                    if _e > 0 and _l > 0:
                        _catchup_pct = max(_catchup_pct, _e * 100 // _l)
                        _catchup_lim = _l
                        _catchup_comp = bool(_cev.get("compressing"))
                elif _cev.get("type") == "duo_start":
                    _dl = str(_cev.get("label") or "").strip()
                    if _dl:
                        _duo_label = _dl
                elif _cev.get("type") == "planner_result":
                    # late adoption: the plan finished before the takeover -
                    # summarize it into the note instead of dropping it
                    _plan_catchup = self._plan_text(_cev)
            if _catchup_pct:
                m["ctx_marks"] = {t for t in (50, 75, 90)
                                  if _catchup_pct >= t}

            _note = (f"📢 Engine run taken over (mirror): {rid}\n"
                     "Your texts are queued (steering), approvals come "
                     "to you here. /stop aborts it.")
            if len(j.get("frames") or []) > 80:
                _note = ("📢 Re-attached to engine run "
                         f"{rid} (gateway restarted) - mid-run context "
                         "was rebuilt silently.\n"
                         "Steering queued, approvals come here. "
                         "/stop aborts it.")
            if _duo_label:
                _note += "\n🤖 " + _duo_label[:200]
            if _plan_catchup:
                _note += "\n🧠 Plan: " + _plan_catchup[:600]
            _catchup_tools = (m.get("catchup_tool_lines") or [])[-6:]
            if _catchup_tools:
                _nlc = "\n"
                _note += _nlc + "Last steps:" + _nlc + _nlc.join(_catchup_tools)
            await self.ms.send_message(_note)
            if _catchup_comp and _catchup_lim:
                await self.ms.send_message(
                    "🗜 Context is compressing "
                    f"(~{_catchup_pct}% of {_catchup_lim // 1024}k) - "
                    "started before the takeover.")
            m["after"] = int(j.get("n") or 0)
            return  # next tick streams the delta

        # SECOND-RUN VISIBILITY (2026-10-06, audit T2): while bound to one
        # run the mirror never looks at another one - a second engine run
        # used to run entirely unseen on the phone. Peek the unscoped
        # journal (most-recently-active) once per tick; when a DIFFERENT
        # active run surfaces, say so once per foreign run id.
        if m["run_id"]:
            try:
                # META-ONLY PEEK (audit A2, 2026-10-23): this peek reads only
                # run_id/active/done/aborted — a cursor past the window makes
                # the server return empty frames, so the second-run check
                # stops hauling the full journal every tick.
                from . import bridge as _b
                _j_all = await self.hive.journal(after=_b.JOURNAL_META_ONLY_AFTER)
                _other = str((_j_all or {}).get("run_id") or "")
                if (_other and _other != m["run_id"]
                        and _other != str(self._own_run_id() or "")
                        and (_j_all or {}).get("active")
                        and not (_j_all or {}).get("done")
                        and not (_j_all or {}).get("aborted")
                        and m.get("other_run_noted") != _other):
                    m["other_run_noted"] = _other
                    await self.ms.send_message(
                        f"ℹ️ Another engine run is active ({_other[:18]}…) - "
                        f"still mirroring {m['run_id'][:18]}… (only one run "
                        "mirrors at a time).")
            except (HiveUnreachable, OSError, ValueError, TypeError,
                    KeyError, TelegramApiError):
                pass  # the mirrored run's own relay continues regardless

        # delta frames since last tick (TG-AUDIT 2026-10-07): `n` is the
        # LOGICAL frame count and `base` the window offset once the
        # engine's 20k-frame cap sliced old frames away. The old
        # len(frames)-tracking went BLIND at the cap: the length stayed
        # pinned while logical frames kept flowing, so every delta - tool
        # lines, statuses, the fazit answer - was lost forever.
        frames = j.get("frames") or []
        _base = int(j.get("base") or 0)
        after = int(m["after"] or 0)
        _n_total = int(j.get("n") or (_base + len(frames)))
        # server.py /run/journal?after=N already returns the pre-sliced delta
        # frames[max(0, after - _base):] while reporting the window's _base.
        # Only slice client-side when the server returned the unsliced window
        # (e.g. legacy/unit-test stubs where _base + len(frames) == _n_total
        # and after > _base).
        if after > _base and (_base + len(frames)) == _n_total and len(frames) > max(0, _n_total - after):
            _start = after - _base
            new_frames = frames[max(0, _start):] if _start < len(frames) else []
        else:
            new_frames = list(frames)
        m["after"] = _n_total
        done_reason = self._parse_done(new_frames)
        last_status = await self._mirror_show(m, rid, new_frames)
        from . import bridge as _b
        if last_status and last_status != m["last_status"] \
                and (_b._now() - m["last_tick"]) >= self.cfg.status_min_interval_s:
            if m["status_msg_id"] is None:
                res = await self.ms.send_message(f"⏳ {last_status} …")
                m["status_msg_id"] = res.get("message_id")
            else:
                await self._edit_status(m["status_msg_id"],
                                        f"⏳ {last_status} …")
            m["last_status"] = last_status
            m["last_tick"] = _b._now()
        if done_reason:
            await self._mirror_end(m, rid, done_reason)
            return

        # approval relay (the point of the takeover)
        pend = await self.hive.pending_approval(rid)
        body = pend.json() if hasattr(pend, "json") else {}
        if getattr(pend, "status_code", 200) == 200 and body.get("active"):
            if (
                str(body.get("kind") or "approval") != "ask"
                and not body.get("decision_id")
                and not body.get("approval_key")
                and not body.get("args_hash")
                and str(body.get("preview") or "").strip().lower().startswith("(generating")
            ):
                return
            sig = f"{body.get('decision_id') or ''}|{body.get('preview') or ''}"
            if sig != m["approval_sig"]:
                m["approval_sig"] = sig
                # G2: remember which card is on the phone, so the phone
                # decision echoes decision_id + tool and the engine can
                # drop duplicates / tool mismatches.
                m["approval_decision_id"] = str(body.get("decision_id") or "")
                m["approval_card_did"] = ""
                m["approval_tool"] = str(body.get("tool") or "")
                m["approval_kind"] = str(body.get("kind") or "approval")
                # deep audit N2: the pending preview is truncated to 300
                # chars by the engine; the full command lives in the
                # journal's tool_call frames - dig it out so the owner
                # never approves blind.
                full = self._full_command_from_frames(
                    j.get("frames"), str(body.get("tool") or ""))
                _q_body = str(body.get("question") or "").strip()
                if m["approval_kind"] == "ask":
                    if full.startswith("ask_user: "):
                        full = full[len("ask_user: "):]
                    preview = _q_body or full or str(body.get("preview") or "")
                else:
                    preview = full or (str(body.get("preview") or "") + "\n"
                                       "(server preview truncated - full "
                                       "command in the UI)")
                if len(preview) > 2500:
                    preview = preview[:2500] + " …"
                did_tok = self._compute_card_did(
                    rid, m["approval_decision_id"], preview,
                    kind=m["approval_kind"], ui_mirror=True,
                )
                m["approval_card_did"] = did_tok
                try:
                    await self._send_approval_or_ask_card(
                        rid, m["approval_decision_id"], str(body.get("tool") or ""),
                        preview, kind=m["approval_kind"], ui_mirror=True, did_tok=did_tok,
                        question=_q_body,
                    )
                    _lsc = getattr(self, "_last_sent_card", None) or {}
                    if _lsc.get("rid") == rid:
                        m["approval_msg_id"] = _lsc.get("msg_id")
                        m["approval_msg_text"] = _lsc.get("text", "")
                except TelegramApiError:
                    m["approval_sig"] = None  # the next tick sends the card again
                    raise
        elif m["approval_sig"] and not body.get("active"):
            # R5 (owner): show WHAT happened, not just that the card
            # closed. Evidence in the journal tail: a fail-closed timeout
            # denies with a status line; an approved call leaves a
            # tool_result for the same tool.
            _appr_tool = str(body.get("tool") or m.get("approval_tool") or "")
            _tail = [f for f in (j.get("frames") or [])[-40:]
                     if isinstance(f, str)]
            _timed_out = any("DENIED (fail closed)" in f for f in _tail)
            _ran = any('"type": "tool_result"' in f and _appr_tool in f
                       for f in _tail)
            if _timed_out:
                _close_badge = "⏱ Timed out — auto-denied (fail-closed)"
                await self.ms.send_message(
                    "🛡 The call was auto-DENIED (no answer within the "
                    "timeout, fail-closed). The model picks another way.")
            elif _ran and _appr_tool:
                _close_badge = f"✅ Approved in browser UI ({_appr_tool})"
                await self.ms.send_message(
                    f"✅ Approved in the UI: {_appr_tool} ran on the PC.")
            else:
                _close_badge = "ℹ️ Closed (answered in browser UI or timed out)"
                await self.ms.send_message(
                    "ℹ️ Card closed (answered in the UI, or timed out).")
            await self._resolve_card_message(
                m.get("approval_msg_id"), str(m.get("approval_msg_text") or ""), _close_badge
            )
            m["approval_sig"] = None
            m["approval_decision_id"] = ""
            m["approval_card_did"] = ""
            m["approval_msg_id"] = None
            m["approval_msg_text"] = ""

    async def _mirror_show(self, m: dict, rid: str, frames: list) -> str:
        """Show the new frames of the mirrored run, returns the last status."""
        status = ""
        for raw in frames:
            if not isinstance(raw, str) or not raw.startswith("data: "):
                continue
            try:
                ev = json.loads(raw[6:])
            except ValueError:
                continue
            if ev.get("type") == "status":
                status = str(ev.get("content") or "")[:120]
            elif ev.get("type") == "steer":
                await self._mirror_note_read(rid, ev)
                if note := self._format_steer_note(ev):
                    try:
                        await self.ms.send_message(note)
                    except TelegramApiError as exc:
                        self._log_note(f"steer note not sent: {exc}")
            elif ev.get("type") == "send_file":
                # the engine validated the path, the gateway gates it again
                await self._deliver_send_file(ev)
            else:
                await self._show_event(m, ev)
        await self._update_block(m)
        return status

    async def _mirror_end(self, m: dict, rid: str, reason: str) -> None:
        try:
            await self._show_thinking(m)
            await self._end_block(m)
        except (TelegramApiError, OSError) as exc:
            self._log_note(f"last progress message not sent: {exc}")
        rest, full, last = self._final_text(m), "".join(m["answer_parts"]).strip(), m["last_text"]
        chat_id = str(m.get("chat_id") or "")
        self._mirror_reset(m)
        await self._mirror_fazit(rid, rest, reason, full=full, spoken=rest or last,
                                 chat_id=chat_id)

    async def _mirror_fazit(self, rid: str, answer: str, reason: str,
                            full: str = "", spoken: str = "", chat_id: str = "") -> None:
        """FAZIT RELAY (2026-10-06): deliver what the run PRODUCED, not
        just the fact that it ended. Chunked messages, .txt document past
        the chunk cap, transcript persistence for handed-over chats;
        marks the run relayed so the late-result path never re-sends.
        answer: what the phone has not seen yet, full: the whole answer for
        the transcript, spoken: what a voice note says."""
        from . import bridge as _b
        _ans = render.filter_secrets((answer or "").strip())  # R3: filter
        # BEFORE split - per-chunk filtering missed secrets straddling
        # hard-split boundaries (each half matched no pattern alone)
        text = _b.STOP_REASON_TEXT.get(
            reason, f"🏁 Mirror run finished ({reason}).")
        if reason == "completed":
            text = "🏁 Mirror run completed."
        text += self._follow_mirrored_chat(rid, chat_id)
        # PHONE-RUNS-IN-UI: persist the answer into the chat transcript
        # so the run exists in the UI, not only on the phone.
        _ho_chat = self._handed_over.pop(rid, None)
        _kept = render.filter_secrets(full.strip()) or _ans
        if _ho_chat and _kept:
            try:
                await self._write_turn(_ho_chat, {
                    "role": "assistant", "content": _kept})
            except (HiveUnreachable, OSError, HTTPError) as _tw:
                self._log_note(f"handover transcript write failed: {_tw}")
        # RESULT-MODE (1.4.2): the mirror path is what the phone gets when a run
        # was started in the browser. It used to relay text only, so "answers as
        # voice notes" never fired for a desktop run (owner report: paired, no
        # audio). Same contract as _finish: both = text + voice, text = text only,
        # voice = voice only (with a text fallback if the synthesis failed).
        _voice = render.filter_secrets((spoken or answer or "").strip())
        _mode = (await self._result_mode()) if _voice else "text"
        if _mode == "voice":
            await self._maybe_voice_answer(_voice)
            if not self._voice_sent:
                _mode = "both"          # no audio -> the text MUST still arrive
            elif reason not in ("completed", ""):
                # a non-completed mirror run keeps its status line even when the
                # answer itself went out as audio
                await self._send_result(text, None)
        if _mode != "voice":
            await self._send_result((_ans + "\n\n" + text) if _ans else text, None, note=text)
            if _mode == "both" and _voice:
                await self._maybe_voice_answer(_voice)
        self._late_relayed.add(rid)
        await self._mirror_notes_left(rid)

    @staticmethod
    def _accumulate_frames(frames: list) -> tuple[str, str]:
        """R6 late relay: accumulate (answer, last phase) from journal
        frames without any sends - used for runs that finished while the
        mirror was not attached."""
        parts: list[str] = []
        phase = ""
        for raw in frames or []:
            if not isinstance(raw, str):
                continue
            try:
                ev = json.loads(raw[6:] if raw.startswith("data: ") else raw)
            except ValueError:
                continue
            et = ev.get("type")
            if et == "token":
                if not ev.get("closing"):  # repeats what is there
                    parts.append(str(ev.get("content") or ""))
            elif et == "agent" and parts:
                parts = []  # phase switch: last phase wins
            elif et == "phase":
                phase = str(ev.get("content") or phase)
        return "".join(parts).strip(), phase

    @staticmethod
    def _full_command_from_frames(frames: list | None, tool: str) -> str:
        """Last tool_call event for `tool` in the journal frames, with
        the untruncated command from its extra (sse/events.py keeps
        extra['cmd'] whole). Empty string when not found."""
        for raw in reversed(frames or []):
            if not isinstance(raw, str) or '"type": "tool_call"' not in raw:
                continue
            try:
                ev = json.loads(raw[6:] if raw.startswith("data: ") else raw)
            except ValueError:
                continue
            if ev.get("type") != "tool_call":
                continue
            if tool and ev.get("name") != tool:
                continue
            extra = ev.get("extra") or {}
            for key in ("cmd", "path", "url", "query", "code", "package", "question"):
                v = extra.get(key) or ev.get("label")
                if isinstance(v, str) and v.strip():
                    return f"{ev.get('name', tool)}: {v}"
        return ""

    def mirror_intercept(self, text: str) -> bool:
        """True = this text belongs to the mirrored engine run (approval
        answer or steering); the caller must await mirror_send(text)
        instead of starting a run."""
        m = self._mirror()
        return bool(m.get("run_id")) and bool((text or "").strip())

    async def approval_callback(self, callback_id: str, data: str) -> str:
        """Tappable approval buttons (2026-10-05): callback_data is
        'appr:<rid>:<1|2|3>' from a card's inline keyboard - mirrored UI
        runs AND own phone runs (ask mode). The decision rides the SAME
        path as text answers (decision_id + tool echoed for the engine's
        duplicate/tool guards); '2' uses the engine's chat-scoped
        exact-call memory. Returns the toast text for
        answerCallbackQuery."""
        from . import bridge as _b
        m = self._mirror()
        card_did = ""
        try:
            _parts = data.split(":", 3)
            if len(_parts) == 4:
                _, rid, answer, card_did = _parts
            else:
                _, rid, answer = _parts
        except ValueError:
            return "malformed button"
        if data.startswith("ask:"):
            _ask_map = {
                "yes": ("yes", "✅ Confirmed (yes)"),
                "no": ("no", "⛔ Declined (no)"),
                "auto": ("Use your best judgment and proceed.", "➡️ Decide yourself"),
                "skip": ("Skip this step and continue.", "⏭ Skip this step"),
            }
            if answer not in ("yes", "no", "later", "auto", "skip") \
                    and not answer.startswith(("y", "n", "l")):
                return "unknown button"
            own_ask = self._open_own_approval or {}
            is_own_ask = (rid == own_ask.get("rid") and own_ask.get("kind") == "ask")
            if not is_own_ask and (rid != m.get("run_id") or not m.get("approval_sig")):
                return "card already gone"
            expected_did = str(
                (own_ask.get("card_did") or own_ask.get("decision_id") or "")
                if is_own_ask else
                (m.get("approval_card_did") or m.get("approval_decision_id") or "")
            )
            if not _b._card_did_matches(expected_did, card_did):
                return "ℹ️ card outdated - nothing changed"
            if answer == "later" or answer.startswith("l"):
                return "⏳ later - the run waits; answer with text anytime"
            if answer in _ask_map:
                ask_ans, ask_badge = _ask_map[answer]
            else:
                ask_ans, ask_badge = _ask_map["yes" if answer.startswith("y") else "no"]
            resp = await self.hive.decide_approval(
                rid, ask_ans,
                decision_id=(own_ask.get("decision_id") if is_own_ask else m.get("approval_decision_id")) or "",
                tool=(own_ask.get("tool") if is_own_ask else m.get("approval_tool")) or "")
            code = getattr(resp, "status_code", 500)
            if is_own_ask:
                _msg_id = own_ask.get("msg_id")
                _msg_txt = str(own_ask.get("msg_text") or "")
                if code < 300:
                    self._open_own_approval = None
                    self.state.data.setdefault("open_approvals", {}).pop(rid, None)
                    self.state.save()
            else:
                _msg_id = m.get("approval_msg_id")
                _msg_txt = str(m.get("approval_msg_text") or "")
                m["approval_sig"] = None
                m["approval_decision_id"] = ""
                m["approval_card_did"] = ""
                m["approval_msg_id"] = None
                m["approval_msg_text"] = ""
            if code >= 300:
                return f"not accepted (HTTP {code})"
            try:
                routed = str((resp.json() or {}).get("routed") or "")
            except (ValueError, TypeError, AttributeError):
                routed = ""
            if routed == "duplicate":
                return "already answered (UI) - nothing changed"
            if routed == "expired":
                return "⏱ card already timed out - denied (fail closed)"
            if routed == "stale":
                return "ℹ️ card outdated - nothing changed"
            await self._resolve_card_message(_msg_id, _msg_txt, f"{ask_badge} — delivered")
            if not is_own_ask and ask_ans in ("yes", "no"):
                try:
                    await self.ms.send_message(
                        "✅ Confirmed (yes) - answer delivered." if ask_ans == "yes"
                        else "⛔ Declined (no) - answer delivered.")
                except (TelegramApiError, OSError):
                    pass
            return f"{ask_ans[:32]} - delivered"
        if answer not in ("1", "2", "3"):
            return "unknown button"

        def _fmt_routed(resp, *, dup_msg: str) -> str:
            try:
                routed = str((resp.json() or {}).get("routed") or "")
            except (ValueError, TypeError, AttributeError):
                routed = ""
            if routed == "duplicate":
                return dup_msg
            if routed == "expired":
                return "⏱ card already timed out - the call was denied (fail closed)"
            if routed == "stale":
                return "ℹ️ That card is outdated (a newer one replaced it) - nothing changed."
            if answer == "2":
                return "always (this chat, this exact call) - delivered"
            return "allowed (once) - delivered" if answer == "1" else "denied - delivered"

        own = self._open_own_approval or {}
        if rid == own.get("rid"):
            expected_own_did = str(
                own.get("card_did") or own.get("decision_id") or "")
            if not _b._card_did_matches(expected_own_did, card_did):
                return "ℹ️ card outdated - nothing changed"
            resp = await self.hive.decide_approval(
                rid, answer,
                decision_id=own.get("decision_id") or "",
                tool=own.get("tool") or "")
            code = getattr(resp, "status_code", 500)
            if code >= 300:
                return f"not accepted (HTTP {code})"
            self._open_own_approval = None
            self.state.data.setdefault("open_approvals", {}).pop(rid, None)
            self.state.save()
            _own_badge = "✅ Approved (once)" if answer == "1" else ("📁 Approved (always)" if answer == "2" else "⛔ Denied")
            await self._resolve_card_message(own.get("msg_id"), str(own.get("msg_text") or ""), _own_badge)
            return _fmt_routed(resp, dup_msg="already answered - nothing changed")
        if rid != m.get("run_id") or not m.get("approval_sig"):
            return "card already gone"
        expected_did = str(
            m.get("approval_card_did") or m.get("approval_decision_id") or "")
        if not _b._card_did_matches(expected_did, card_did):
            return "ℹ️ card outdated - nothing changed"
        resp = await self.hive.decide_approval(
            rid, answer,
            decision_id=m.get("approval_decision_id") or "",
            tool=m.get("approval_tool") or "")
        code = getattr(resp, "status_code", 500)
        if code >= 300:
            if code == 404:
                m["approval_sig"] = None
                m["approval_decision_id"] = ""
                m["approval_card_did"] = ""
            return f"not accepted (HTTP {code})"
        _m_msg_id = m.get("approval_msg_id")
        _m_msg_txt = str(m.get("approval_msg_text") or "")
        m["approval_sig"] = None
        m["approval_decision_id"] = ""
        m["approval_card_did"] = ""
        m["approval_msg_id"] = None
        m["approval_msg_text"] = ""
        _m_badge = "✅ Approved (once)" if answer == "1" else ("📁 Approved (always)" if answer == "2" else "⛔ Denied")
        await self._resolve_card_message(_m_msg_id, _m_msg_txt, _m_badge)
        return _fmt_routed(resp, dup_msg="already answered (UI) - nothing changed")

    async def mirror_send(self, text: str) -> str:
        """Route a phone message into the mirrored run: while an APPROVAL
        card is open, 1/3 answers it ('2'/always does not exist from the
        phone); while an ASK-USER pause is open, ANY text is the answer
        (free text beats yes/no for open questions); otherwise steering."""
        m = self._mirror()
        rid = m.get("run_id")
        _pending_kind = ""
        _pending_did = ""
        if m.get("approval_sig"):
            try:
                _pk = await self.hive.pending_approval(rid)
                _pk_body = _pk.json() if hasattr(_pk, "json") else {}
                if _pk_body.get("active"):
                    _pending_kind = str(_pk_body.get("kind") or "approval")
                    _pending_did = str(_pk_body.get("decision_id") or "")
            except (HiveUnreachable, OSError, ValueError):
                _pending_kind = ""
        if m.get("approval_sig"):
            t = (text or "").strip()
            _kind_now = _pending_kind or (m.get("approval_kind") or "")
            if _kind_now == "ask" and t not in ("1", "3"):
                # ASK-USER FREE TEXT (2026-10-06, owner): the phone answer
                # IS the reply to the agent's question. F3 (audit r3): the
                # LIVE decision_id from the fetched pending body is used,
                # not the relay-time one; a stale card routes "stale" and
                # says so instead of claiming delivery.
                resp = await self.hive.decide_approval(
                    rid, t,
                    decision_id=_pending_did or m.get("approval_decision_id") or "",
                    tool=m.get("approval_tool") or "")
                code = getattr(resp, "status_code", 500)
                if code >= 300:
                    if code == 404:
                        m["approval_sig"] = None
                        m["approval_decision_id"] = ""
                        m["approval_card_did"] = ""
                    return (f"❌ Answer not accepted (HTTP {code}) - maybe "
                            "answered in the UI.")
                m["approval_sig"] = None
                m["approval_decision_id"] = ""
                m["approval_card_did"] = ""
                try:
                    _routed = str((resp.json() or {}).get("routed") or "")
                except (ValueError, TypeError, AttributeError):
                    _routed = ""
                if _routed == "stale":
                    return ("ℹ️ That card is outdated (a newer one "
                            "replaced it) - nothing changed.")
                return ("✅ Answer delivered to the agent: " + t[:200])
            if t == "2":
                return ("❌ '2' (always allow) deliberately does not "
                        "exist from the phone - 1 or 3.")
            if t in ("1", "3"):
                resp = await self.hive.decide_approval(
                    rid, t,
                    decision_id=m.get("approval_decision_id") or "",
                    tool=m.get("approval_tool") or "")
                code = getattr(resp, "status_code", 500)
                if code >= 300:
                    if code == 404:
                        m["approval_sig"] = None
                        m["approval_decision_id"] = ""
                        m["approval_card_did"] = ""
                    return (f"❌ Decision not accepted "
                            f"(HTTP {code}) - maybe answered in the UI.")
                m["approval_sig"] = None
                m["approval_decision_id"] = ""
                m["approval_card_did"] = ""
                try:
                    routed = str((resp.json() or {}).get("routed") or "")
                except (ValueError, TypeError, AttributeError):
                    routed = ""
                if routed == "duplicate":
                    # G2: the UI already answered this card - be honest
                    # instead of confirming a decision that was dropped.
                    return ("ℹ️ This card was already answered (UI) - "
                            "nothing changed.")
                if routed == "expired":
                    return ("⏱ card already timed out - the call was "
                            "denied (fail closed).")
                if routed == "stale":
                    return ("ℹ️ That card is outdated (a newer one "
                            "replaced it) - nothing changed.")
                return ("✅ allowed (once) - delivered."
                        if t == "1" else "🛡 denied - delivered.")
            return ("🛡 An approval is waiting - reply 1 or 3 "
                    "(or answer it in the UI).")
        # audit G8: steering bypassed the max_text_chars cap (the intercept
        # runs before the run-start length check) - cap at the same limit.
        text = (text or "").strip()[: self.cfg.max_text_chars]
        resp = await self.hive.steer(rid, text)
        if getattr(resp, "status_code", 500) < 300:
            self._mirror_note(str(rid), text)
        if getattr(resp, "status_code", 500) == 404:
            return (f"❌ Run {rid} is no longer active - the mirror "
                    "ends on the next tick.")
        return ("🧭 Queued - injected at the next boundary "
                "(mode dependent; pipeline accepts no steering).")

