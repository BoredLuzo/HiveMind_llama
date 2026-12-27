"""How a run looks on the phone: one set of rules for phone and browser runs.

- 💬 what the agent tells the owner while it works, sent before the next tool
- 💭 the model's private thinking, folded up and only with /verbose on
- one block per group of tool calls that grows while the agent works

A view is a plain dict (see new_view), the mirror keeps it across its ticks.
"""
from __future__ import annotations

import re
import time
from html import escape
from pathlib import Path
from typing import Any, TYPE_CHECKING

from httpx import HTTPError

from . import render
from .hive_client import HiveUnreachable
from .telegram_api import TelegramApiError

_READ, _FIND, _EDIT, _WEB = "📖", "🔎", "✏️", "🌍"
TOOL_NAMES = {
    "read_file": (_READ, "Read"), "get_signatures": (_READ, "Outline"),
    "list_dir": ("📁", "List"), "find_files": (_FIND, "Find files"),
    "search_code": (_FIND, "Search"), "find_references": (_FIND, "Find uses of"),
    "view_image": ("🖼", "Look at"),
    "write_file": ("📝", "Write"), "write_file_append": ("📝", "Append to"),
    "edit_file": (_EDIT, "Edit"), "patch_file": (_EDIT, "Edit"),
    "replace_lines": (_EDIT, "Edit"), "edit_ast": (_EDIT, "Edit"),
    "apply_patch": (_EDIT, "Patch"), "lsp_format": (_EDIT, "Format"),
    "lsp_rename": (_EDIT, "Rename"), "undo_last": ("↩️", "Undo"),
    "run_bash": ("⚡", "Run"), "run_python": ("🐍", "Run Python"),
    "run_tests": ("🧪", "Run tests"), "start_background": ("▶️", "Start"),
    "get_background_output": ("📄", "Output of"), "stop_background": ("⏹", "Stop"),
    "install_package": ("📦", "Install"), "browser": ("🌐", "Browser"),
    "web_search": (_WEB, "Search the web"), "web_fetch": (_WEB, "Open"),
    "git_status": ("🌿", "Git"), "git_commit": ("💾", "Commit"),
    "git_branch": ("🌿", "Branch"), "git_push": ("🚀", "Push to remote"),
    "git_repo": ("📦", "Git repository"),
    "remember": ("📌", "Remember"),
}
WRITE_TOOLS = {name for name, (icon, _) in TOOL_NAMES.items() if icon in ("📝", _EDIT)} - {"lsp_rename"}
# The owner sees these as a card, a file or the end of the run.
_SILENT_TOOLS = {"ask_user", "task_complete", "send_file"}
_BLOCK_LINES = 12
_BLOCK_CHARS = 3500  # Telegram takes 4096 per message, the HTML tags count too
_TEXT_CAP = 3500
_THINK_RE = re.compile(r"<think>.*?(</think>|$)", re.S)


def new_view() -> dict:
    return {"answer_parts": [], "answer_sent_upto": 0, "last_text": "",
            "tick_think": "", "planner_think": "", "last_phase": "",
            "tool_block": None,
            "ctx_marks": set(), "ctx_compression_noted": False}


def drop_lost(view: dict, ev: dict) -> None:
    """The connection to the model broke in the middle of an answer and it is
    asked again: take the half that is there out of the answer."""
    parts, lost = view["answer_parts"], str(ev.get("text") or "")
    while lost and parts and lost.endswith(parts[-1]):
        lost = lost.removesuffix(parts.pop())
    view["answer_sent_upto"] = min(view["answer_sent_upto"], len(parts))


def tool_title(name: str) -> str:
    icon, verb = TOOL_NAMES.get(name, ("🔧", name or "tool"))
    return f"{icon} {verb}"


def tool_detail(ev: dict) -> tuple[str, str]:
    """(what the call is about, small addition) of a tool_call event."""
    raw = ev.get("extra")
    extra = raw if isinstance(raw, dict) else {}
    name = str(ev.get("name") or "")
    label = str(ev.get("label") or "").strip()
    note = ""
    if name == "browser":
        main = " ".join(x for x in (label, str(extra.get("url") or extra.get("selector") or "")) if x)
    elif name == "edit_ast":
        main, note = str(extra.get("path") or label), label
    else:
        main = next((str(extra[k]) for k in ("cmd", "path", "url", "query", "code", "package")
                     if str(extra.get(k) or "").strip()), "") or label or str(ev.get("detail") or "")
        if name == "replace_lines":
            note = str(ev.get("detail") or "")
        elif name in ("search_code", "find_files") and extra.get("search_root"):
            note = f"in {extra['search_root']}"
        else:
            note = str(extra.get("range") or extra.get("net") or "")
    main = (main.strip().splitlines() or [""])[0]
    return main[:160] + ("…" if len(main) > 160 else ""), ("" if note == main else note)[:80]


def _short_path(path: str) -> str:
    """Telegram chats are not end-to-end encrypted: the user name in the home
    folder stays at home. C:/Users/name/x -> ~/x"""
    home = str(Path.home())
    if not path or len(home) <= 3:
        return path
    return path.replace(home, "~").replace(home.replace("\\", "/"), "~")


class _BridgeShowMixin:

    if TYPE_CHECKING:
        # Cross-mixin contract: bound on RunBridge or sibling mixins.
        ms: Any
        cfg: Any
        verbose: bool

        def _log_note(self, text: str) -> None: ...
        async def _progress_ok(self) -> bool: ...
        async def _send_chunk(self, plain: str, reply_markup: dict | None = None) -> None: ...

    async def _show_event(self, view: dict, ev: dict) -> None:
        """Show one engine event. A message that cannot be sent right now is
        only a missing line on the phone, it must never end the run."""
        try:
            await self._show_one(view, ev)
        except (TelegramApiError, OSError) as exc:
            self._quiet_until = time.monotonic() + 15  # do not wait for every single line
            self._log_note(f"progress message not sent: {exc}")

    _quiet_until: float = 0.0

    async def _show_one(self, view: dict, ev: dict) -> None:
        """Events the owner does not need are ignored."""
        kind = ev.get("type")
        content = str(ev.get("content") or "")
        if kind == "thinking_token":
            view["tick_think"] += content
        elif kind == "planner_thinking_token":
            view["planner_think"] += content
        elif kind == "token":
            await self._show_thinking(view)
            if not ev.get("closing"):  # repeats what is there
                view["answer_parts"].append(content)
        elif kind == "tool_gen_reset":
            drop_lost(view, ev)
        elif kind == "tool_call":
            await self._show_thinking(view)
            if ev.get("name") != "task_complete":  # text beside it is the answer
                await self._show_text(view)
            if view["answer_parts"] and not view["answer_parts"][-1].endswith("\n"):
                view["answer_parts"].append("\n\n")  # the next text is a new paragraph
            await self._show_tool(view, ev)
        elif kind == "tool_result":
            self._mark_failed(view, ev)
        elif kind == "agent":
            await self._show_thinking(view)
            await self._show_text(view)
            view["answer_sent_upto"] = len(view["answer_parts"])
            phase = content.strip()
            if phase and phase != view["last_phase"]:
                view["last_phase"] = phase
                await self._show_line(view, f"→ {phase}")
        elif kind == "planner_result":
            await self._show_thinking(view)
            plan = self._plan_text(ev)
            if plan:
                await self._show_line(view, "🧠 Plan: " + plan[:600] + ("…" if len(plan) > 600 else ""))
        elif kind == "duo_round":
            task = str(ev.get("subtask") or "").strip()[:110]
            if task or int(ev.get("total") or 0) > 1:
                await self._show_line(view, f"⚙️ Step {ev.get('n')}/{ev.get('total')}"
                                      + (f": {task}" if task else ""))
        elif kind == "duo_start":
            if str(ev.get("label") or "").strip():
                await self._show_line(view, "🤖 " + str(ev["label"]).strip()[:200])
        elif kind == "partition_done":
            if str(ev.get("label") or "").strip():
                await self._show_line(view, "🔍 Looked around: " + str(ev["label"]).strip()[:160])
        elif kind == "file_change":
            await self._show_file_change(view, ev)
        elif kind == "ctx_meter":
            await self._show_context(view, ev)
        if kind not in ("tool_call", "file_change"):
            await self._update_block(view)

    async def _may_show(self) -> bool:
        if time.monotonic() < self._quiet_until:
            return False
        try:
            return await self._progress_ok()
        except (HiveUnreachable, HTTPError, OSError):
            return True

    async def _show_line(self, view: dict, line: str) -> None:
        if await self._may_show():
            await self._end_block(view)
            await self.ms.send_message(line)

    @staticmethod
    def _plan_text(ev: dict) -> str:
        chunks = ev.get("chunks") if isinstance(ev.get("chunks"), list) else []
        titles = [str(c.get("title") or c.get("raw") or "").strip()
                  for c in chunks or [] if isinstance(c, dict)]
        titles = [t for t in titles if t]
        if titles:
            return f"{len(titles)} steps: " + " | ".join(titles)
        return " ".join(str(ev.get("content") or "".join(map(str, chunks or []))).split())

    async def _show_context(self, view: dict, ev: dict) -> None:
        try:
            used, limit = int(ev.get("est_tokens") or 0), int(ev.get("ctx_limit") or 0)
        except (TypeError, ValueError):
            return
        if used <= 0 or limit <= 0:
            return
        pct = used * 100 // limit
        new = [m for m in (50, 75, 90) if pct >= m and m not in view["ctx_marks"]]
        if new:
            view["ctx_marks"].update(new)
            await self._show_line(view, f"🧮 Context {pct}% ({used // 1024}k/{limit // 1024}k tokens)")
        if ev.get("compressing") and not view["ctx_compression_noted"]:
            view["ctx_compression_noted"] = True
            await self._show_line(view, "🗜 Context is nearly full, older parts are being summarized…")

    # -- text for the owner, and private thinking ---------------------------

    @staticmethod
    def _unsent_text(view: dict) -> str:
        parts = view["answer_parts"][view["answer_sent_upto"]:]
        return _THINK_RE.sub("", "".join(parts)).strip()

    async def _show_text(self, view: dict) -> None:
        """What the agent wrote before its next step. Muted, it stays part of
        the final answer."""
        if not self._unsent_text(view) or not await self._may_show():
            return
        text = self._unsent_text(view)
        if not text:
            return  # an approval card has just sent it
        sent_before, view["answer_sent_upto"] = view["answer_sent_upto"], len(view["answer_parts"])
        try:
            await self._end_block(view)
            await self._send_chunk("💬 " + render.filter_secrets(text)[:_TEXT_CAP]
                                   + ("…" if len(text) > _TEXT_CAP else ""))
        except (TelegramApiError, OSError):
            view["answer_sent_upto"] = sent_before  # goes out with the next text
            raise
        view["last_text"] = text

    def _final_text(self, view: dict) -> str:
        """The part of the answer the phone has not seen yet."""
        rest = self._unsent_text(view)
        return rest if rest or view["last_text"] else "".join(view["answer_parts"]).strip()

    async def _show_thinking(self, view: dict) -> None:
        for key, title in (("planner_think", "Thinking (plan)"), ("tick_think", "Thinking")):
            text, view[key] = " ".join(render.filter_secrets(view[key]).split()), ""
            if not text or not self.verbose or not await self._may_show():
                continue
            if len(text) > 1200:
                text = "…" + text[-1199:].split(" ", 1)[-1]  # not from the middle of a word
            await self._end_block(view)
            await self._send_html(f"💭 <b>{title}</b>\n<blockquote expandable>{escape(text, quote=False)}"
                                  "</blockquote>", f"💭 {title}\n{text}")

    async def _send_html(self, html: str, plain: str, **kw: Any) -> dict:
        """Formatting must never cost the message itself."""
        try:
            return await self.ms.send_message(html, parse_mode="HTML", **kw) or {}
        except TelegramApiError as exc:
            if exc.offline:
                raise
            self._log_note(f"HTML send rejected ({exc}) - resending plain")
            return await self.ms.send_message(plain, **kw) or {}

    # -- tool calls -----------------------------------------------------------

    async def _show_tool(self, view: dict, ev: dict) -> None:
        name = str(ev.get("name") or ev.get("tool") or "tool")
        line = self._tool_line(ev)
        if name in _SILENT_TOOLS or not line or not await self._may_show():
            return
        main, note = tool_detail(ev)
        html = (f"{escape(tool_title(name), quote=False)} <code>{escape(_short_path(main), quote=False)}</code>"
                + (f" {escape(note, quote=False)}" if note else ""))
        await self._block_line(view, {"name": name, "key": line, "html": html, "plain": line,
                                      "times": 1, "failed": ""})

    @staticmethod
    def _tool_line(ev: dict) -> str | None:
        """One plain line for a call, None when there is nothing to say."""
        main, note = tool_detail(ev)
        if not main:
            return None
        return (tool_title(str(ev.get("name") or ev.get("tool") or "tool")) + " "
                + _short_path(main) + (f" {note}" if note else ""))

    @staticmethod
    def _short_path(path: str) -> str:
        return _short_path(path)

    def _mark_failed(self, view: dict, ev: dict) -> None:
        if ev.get("ok") is not False or not view["tool_block"]:
            return
        why = re.sub(r"\[TOOL_ERROR_META\].*|\[TOOL_ERROR[^\]]*\]:?", "", str(ev.get("text") or ""), flags=re.S)
        for line in reversed(view["tool_block"]["lines"]):
            if line["name"] == str(ev.get("name") or ""):
                line["failed"] = " ".join(render.filter_secrets(why).split())[:120] or "failed"
                view["tool_block"]["changed"] = True
                return

    async def _show_file_change(self, view: dict, ev: dict) -> None:
        """Only changes that no visible call explains, e.g. made by a command."""
        path = str(ev.get("path") or "").replace("\\", "/")
        base = path.split("/")[-1]
        block = view["tool_block"] or {"lines": []}
        if not base or any(base in x["plain"] for x in block["lines"][-3:]):
            return
        lines = f" ({ev['lines']} lines)" if ev.get("lines") else ""
        if await self._may_show():
            await self._block_line(view, {
                "name": "", "key": path, "times": 1, "failed": "",
                "html": f"📝 Changed <code>{escape(base, quote=False)}</code>{lines}",
                "plain": f"📝 Changed {base}{lines}"})

    async def _block_line(self, view: dict, line: dict) -> None:
        block = view["tool_block"]
        same = next((x for x in (block or {}).get("lines", []) if x["key"] == line["key"]), None)
        if same:
            same.update(times=same["times"] + 1, failed="")
        elif block and len(block["lines"]) < _BLOCK_LINES \
                and len(self._block_text(block["lines"] + [line])[0]) <= _BLOCK_CHARS:
            block["lines"].append(line)
        else:
            await self._end_block(view)
            html, plain = self._block_text([line])
            sent = await self._send_html(html, plain)
            from . import bridge as _b
            view["tool_block"] = {"id": sent.get("message_id"), "lines": [line],
                                  "changed": False, "at": _b._now()}
            return
        block["changed"] = True
        await self._update_block(view)

    @staticmethod
    def _block_text(lines: list[dict]) -> tuple[str, str]:
        def tail(x: dict) -> str:
            return ((f" ×{x['times']}" if x["times"] > 1 else "")
                    + (f"\n    ✗ {x['failed']}" if x["failed"] else ""))
        return ("\n".join(x["html"] + escape(tail(x), quote=False) for x in lines),
                "\n".join(x["plain"] + tail(x) for x in lines))

    async def _update_block(self, view: dict, now: bool = False) -> None:
        """Edits are throttled, every later event catches up."""
        from . import bridge as _b
        block = view["tool_block"]
        if not block or not block["changed"] or block["id"] is None:
            return
        if not now and _b._now() - block["at"] < self.cfg.status_min_interval_s:
            return
        block["changed"], block["at"] = False, _b._now()
        html, _ = self._block_text(block["lines"])
        try:
            await self.ms.edit_message(block["id"], html, parse_mode="HTML")
        except (TelegramApiError, OSError) as exc:
            self._log_note(f"tool block edit failed: {exc}")

    async def _end_block(self, view: dict) -> None:
        """Something else is shown next: later calls start a new block."""
        await self._update_block(view, now=True)
        view["tool_block"] = None
