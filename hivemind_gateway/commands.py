"""Command whitelist parsing (pure).

Commands are parsed ONLY from the owner's own user messages - the auth
layer guarantees that; this module only knows the whitelist and the
syntax. Forwarded messages never yield a command (brief: replay /
backlog).

2026-10-21: COMMAND_SPEC is now the single source of truth. The whitelist,
the /help text and the /help keyboard are all generated from it, so a new
command cannot ship without appearing in the help (test_gateway_command_flow
asserts that). Commands marked `requires_arg` ask back instead of running
with an empty value.
"""
from __future__ import annotations

import re

# group -> title shown in /help
GROUPS = (
    ("run", "RUN MODES"),
    ("steer", "STEERING"),
    ("model", "MODEL & CONTEXT"),
    ("env", "WORKSPACE, TOOLS & APPROVALS"),
    ("sched", "SCHEDULE"),
    ("power", "POWER"),
)

# name -> {usage, desc, group, requires_arg}
COMMAND_SPEC: dict[str, dict] = {
    "start":    {"usage": "/start", "group": "run",
                 "desc": "welcome + state"},
    "help":     {"usage": "/help", "group": "run",
                 "desc": "this list (tap a command to use it)"},
    "mode":     {"usage": "/mode <auto|agentic|chat|pipeline|browser>", "group": "run",
                 "desc": "run mode for phone runs (bare = buttons)",
                 "extra": ("/mode auto - duo agent, CAN create/edit files",
                           "/mode agentic - duo + agentic loop (thorough, slower)",
                           "/mode chat - quick talk + web only, NO file tools",
                           "/mode browser - no own mode, use the one set in the browser")},
    "setup":    {"usage": "/setup", "group": "model",
                 "desc": "mode, model, planner, context, web search: see and change it on one card"},
    "new":      {"usage": "/new", "group": "steer",
                 "desc": "start a fresh HiveMind chat (clears default_workspace)"},
    "chat":     {"usage": "/chat [number|id|auto]", "group": "steer",
                 "desc": "show/pin active chat (bare = pick a recent chat)",
                 "extra": ("/chat <number> - use that chat (stays there until /new or /chat auto)",
                           "/chat auto - use the chat the browser used last")},
    "follow":   {"usage": "/follow <on|off>", "group": "steer",
                 "desc": "offer the chat the browser used last (default on)",
                 "extra": ("on = a button appears when the PC used another chat",
                           "off = no button; the phone never changes chats by itself")},
    "stop":     {"usage": "/stop", "group": "steer",
                 "desc": "abort the active run (ALWAYS works)"},
    "status":   {"usage": "/status", "group": "steer",
                 "desc": "chat, workspace, mode, model, engine"},
    "decider":  {"usage": "/decider <on|off|shadow>", "group": "steer",
                 "desc": "routing decider (bare = status); off frees RAM",
                 "extra": ("on = the CPU encoder routes every note/run",
                           "off = keyword rules decide, encoder RAM freed",
                           "shadow = encoder runs and logs, does not decide")},
    "verbose":  {"usage": "/verbose", "group": "steer",
                 "desc": "show or hide the model's private thinking"},
    "models":   {"usage": "/models", "group": "model",
                 "desc": "pick the model for phone runs: tap it or send its number"},
    "setmodel": {"usage": "/setModel <number>", "group": "model",
                 "desc": "the same with the number right away"},
    "cancel":   {"usage": "/cancel", "group": "model",
                 "desc": "everything on /setup as in the browser again"},
    "ctx":      {"usage": "/ctx [coder|planner] <number|off>", "group": "model",
                 "desc": "context size for phone runs (bare = buttons)",
                 "extra": ("/ctx 32k - chat, coder and planner",
                           "/ctx planner 32k - only the planner (coder = chat and coder)",
                           "/ctx off - as in the browser")},
    "planner":  {"usage": "/planner <on|off|browser|number>", "group": "model",
                 "desc": "planner on or off for phone runs, and its model (bare = buttons)",
                 "extra": ("/planner <number> - use this model and switch the planner on",
                           "/planner browser - as in the browser")},
    "web":      {"usage": "/web <on|off|browser>", "group": "model",
                 "desc": "web search for phone runs"},
    "effort":   {"usage": "/effort [auto|off|low|medium|high|max|0.85]", "group": "model",
                 "desc": "thinking effort for phone runs (bare = buttons)",
                 "extra": ("/effort <level> - Direct/Coder thinking effort, also a number like 0.85",
                           "/effort planner <level> - Planner thinking effort",
                           "/effort auto - follow engine/UI defaults")},
    "preset":   {"usage": "/preset <number>", "group": "model",
                 "desc": "load a preset globally (bare = pick from the list)"},
    "workspace": {"usage": "/workspace <path|default>", "group": "env",
                  "desc": "working folder for phone runs (or 'default' for placeholder)",
                  "requires_arg": True},
    "send":     {"usage": "/send <path>", "group": "env",
                 "desc": "send a workspace file to this chat",
                 "requires_arg": True},
    "tools":    {"usage": "/tools <off|websearch|research|mcp|python|full|browser>", "group": "env",
                 "desc": "direct-chat tools and file access for phone runs",
                 "extra": ("off = plain chat; websearch = web only;",
                           "python = read + python; full = read/write/shell")},
    "restrict": {"usage": "/restrict <on|off>", "group": "env",
                 "desc": "phone runs restricted to web+reading+chat"},
    "gate":     {"usage": "/gate <on|off|ask|deny>", "group": "env",
                 "desc": "approvals (bare = show the current policy)",
                 "extra": ("/gate off - never ask, also in the run that is working now",
                           "/gate on - ask in phone and browser runs",
                           "/gate ask|deny - only phone runs: ask, or refuse at once")},
    "git":      {"usage": "/git [ask|auto|off]", "group": "env",
                 "desc": "show workspace git remote & model push policy, or set it"},
    "cron":     {"usage": "/cron <list|add …|del …|run …> ...", "group": "sched",
                 "desc": "scheduled agent runs"},
    "purge":    {"usage": "/purge", "group": "power",
                 "desc": "evict ALL models from VRAM (free the GPU)"},
    "shutdown": {"usage": "/shutdown [seconds]", "group": "power",
                 "desc": "PC shutdown, two-step confirm"},
    "lock":     {"usage": "/lock", "group": "power",
                 "desc": "lock the gateway until the PC unlocks it"},
    "pair":     {"usage": "/pair <code>", "group": "env",
                 "desc": "bind the owner (one-time code from the console)",
                 "requires_arg": True},
}

# name -> description (kept for backwards compatibility with callers/tests)
COMMAND_WHITELIST: dict[str, str] = {k: v["desc"] for k, v in COMMAND_SPEC.items()}


_PLACEHOLDER_WORDS = frozenset({"number", "id", "path", "seconds", "code"})


def _ready_command_re() -> re.Pattern[str]:
    """Commands that can be sent as they stand ("/mode chat"), from the choices
    in the usage strings. No placeholders ("/ctx <number>") and no choice lists
    ("/gate on|off"): copied, those would do nothing."""
    parts = []
    for name, spec in COMMAND_SPEC.items():
        groups = re.findall(r"[<\[]([^>\]]+)[>\]]", spec["usage"])
        if not groups:
            continue
        vals = [v for v in groups[-1].split("|")
                if v and v not in _PLACEHOLDER_WORDS and "…" not in v]
        if vals:
            parts.append(f"{name} +(?:{'|'.join(map(re.escape, vals))})")
    return re.compile(rf"(?<![\w/])/(?:{'|'.join(parts)})(?![\w|])", re.IGNORECASE)


READY_COMMAND_RE = _ready_command_re()

# Words that cancel a pending command prompt.
CANCEL_WORDS = frozenset({"stop", "cancel", "abort", "abbrechen", "abbruch"})

_EXTRA = (
    "\n"
    "- APPROVALS & QUESTIONS -\n"
    "🛡 Approval card: the full command is shown.\n"
    "Reply 1 (allow once) / 3 (deny) - on phone runs\n"
    "also 2 (always this file or call) - or tap a button.\n"
    "\n"
    "❓ Agent question: reply with free text -\n"
    "your answer goes straight back into the agent.\n"
    "\n"
    "- SAFETY -\n"
    "• Phone runs are restricted by default (web +\n"
    "reading + chat; no shell/writes/git).\n"
    "• Mirrored PC runs send approval cards here.\n"
    "• Only your Telegram account, private chat only.\n"
)


def _build_help() -> str:
    out = [
        "📖 HiveMind - quick guide",
        "",
        "Send any text = start a run.",
        "Text during a run goes into that run. What it does not",
        "read in time starts as the next run in the same chat.",
        "Tap a command below to run it. If it needs a value you get",
        "buttons; where the choices are numbered, the number alone",
        "is enough as the next message.",
        "",
    ]
    for key, title in GROUPS:
        rows = [(name, spec) for name, spec in COMMAND_SPEC.items()
                if spec.get("group") == key]
        if not rows:
            continue
        out.append(f"- {title} -")
        for _, spec in rows:
            out.append(f"{spec['usage']} - {spec['desc']}")
            for extra in spec.get("extra", ()):
                out.append(f"  {extra}")
        out.append("")
    return "\n".join(out) + _EXTRA


HELP_TEXT = _build_help()


def help_keyboard() -> dict:
    """Inline keyboard: one button per command (2 per row) + a cancel row.

    callback_data stays well under Telegram's 64-byte limit.
    """
    buttons = [{"text": spec["usage"].split(" ")[0],
                "callback_data": f"cmd:{name}"}
               for name, spec in COMMAND_SPEC.items()]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    return {"inline_keyboard": rows}


BACK_TO_SETUP = {"text": "‹ All settings", "callback_data": "run:setup:"}

EFFORT_LEVELS = ("auto", "off", "low", "medium", "high", "max")


def effort_keyboard(target: str, current: str) -> dict:
    """Buttons for /effort. target: "coder" or "planner", current is marked."""
    current = {"none": "off", "": "auto"}.get(current, current)
    buttons = [{"text": ("✓ " if lvl == current else "") + lvl,
                "callback_data": f"effort:{target}:{lvl}"} for lvl in EFFORT_LEVELS]
    other = ("planner", "Planner effort …") if target == "coder" else ("coder", "Coder effort …")
    return {"inline_keyboard": [buttons[:3], buttons[3:], [
        {"text": other[1], "callback_data": f"effort:{other[0]}:"}], [BACK_TO_SETUP]]}


def mode_keyboard(current: str) -> dict:
    """Buttons for /mode. current: the phone's own mode, "browser" for none."""
    def button(mode: str, label: str) -> dict:
        return {"text": ("✓ " if mode == current else "") + label, "callback_data": f"mode:{mode}"}

    return {"inline_keyboard": [
        [button(m, f"/mode {m}") for m in ("auto", "agentic", "chat")],
        [button("pipeline", "/mode pipeline"), button("browser", "Same as in the browser")],
        [BACK_TO_SETUP]]}


# Commands that list something to pick from when sent without a value. The
# next message may be just the number.
PICKERS = ("setup", "web", "setmodel", "planner", "preset", "ctx", "chat")
# Commands whose value is part of the /setup card: the answer is that card.
SETUP_COMMANDS = ("setup", "web", "setmodel", "planner", "preset", "ctx", "cancel")
# Commands with a few fixed values: shown as buttons below the current state.
_FIXED_CHOICES = {"follow": ("on", "off"), "decider": ("on", "off", "shadow"),
                  "tools": ("off", "websearch", "research", "mcp", "python", "full", "browser"),
                  "restrict": ("on", "off"), "gate": ("on", "off", "ask", "deny"),
                  "git": ("ask", "auto", "off")}


def value_keyboard(name: str, options: list[tuple[str, str]], per_row: int = 1) -> dict:
    """One button per (label, value); a tap runs "/name value"."""
    buttons = [{"text": label, "callback_data": f"run:{name}:{value}"} for label, value in options]
    return {"inline_keyboard": [buttons[i:i + per_row] for i in range(0, len(buttons), per_row)]}


def item_value(name: str, item: str, number: int) -> str:
    """What the button of a listed item sends: the item itself, so an old card
    still means the same after the list changed. Telegram takes 64 bytes, a
    longer name falls back to its number."""
    return item if len(f"run:{name}:{item}".encode()) <= 64 else str(number)


def fixed_keyboard(name: str, arg: str) -> dict | None:
    """Buttons for a command with fixed values; none once a value was given."""
    if arg or name not in _FIXED_CHOICES:
        return None
    return value_keyboard(name, [(f"/{name} {v}", v) for v in _FIXED_CHOICES[name]], per_row=2)


def param_hint(name: str) -> str:
    """Ask-back text for a command that needs a value."""
    spec = COMMAND_SPEC.get(name) or {}
    usage = spec.get("usage") or f"/{name}"
    return (
        f"⚙️ {usage}\n\n"
        "Send the value as the next message (e.g. 5), or reply "
        "'stop' to cancel."
    )


def parse_command(text: str) -> tuple[str, str] | None:
    """('/status@HiveMindBot foo' -> ('status', 'foo')) or None.
    Only whitelisted names; casing and bot-username suffix tolerated."""
    if not text or not text.startswith("/"):
        return None
    head, _, rest = text.partition(" ")
    name = head[1:].split("@", 1)[0].strip().lower()
    if not name or name not in COMMAND_WHITELIST:
        return None
    return (name, rest.strip())


def command_from_message(p) -> tuple[str, str] | None:
    """Command from a ParsedUpdate - None for forwarded messages or
    non-text updates. Take auth out of the equation: this assumes the
    update was already classified as 'owner'."""
    if p is None or p.is_forwarded:
        return None
    return parse_command(p.text)


def wants_arg_first(name: str) -> bool:
    """True when /name without a value should ask instead of executing."""
    spec = COMMAND_SPEC.get(name) or {}
    return bool(spec.get("requires_arg"))


def is_cancel(text: str) -> bool:
    return str(text or "").strip().lower() in CANCEL_WORDS


def bot_commands_payload() -> list[dict[str, str]]:
    """Build the Telegram setMyCommands payload from COMMAND_SPEC."""
    out: list[dict[str, str]] = []
    for name, spec in COMMAND_SPEC.items():
        if name == "pair":
            continue
        cmd = str(name).strip().lower()
        desc = str(spec.get("desc") or cmd).strip()[:256]
        if cmd and desc:
            out.append({"command": cmd, "description": desc})
    return out


def suggest_command(raw_text: str) -> str | None:
    """Suggest the closest known command for a mistyped '/...' or '\\...' input."""
    import difflib
    t = str(raw_text or "").strip()
    if not t:
        return None
    if t[0] in ("/", "\\"):
        t = t[1:]
    head = t.split(None, 1)[0].split("@", 1)[0].strip().lower()
    if not head:
        return None
    matches = difflib.get_close_matches(head, list(COMMAND_WHITELIST.keys()), n=1, cutoff=0.6)
    return matches[0] if matches else None
