# -*- coding: utf-8 -*-
"""Earlier chat turns a run sees again (2026-12-13).

A long chat used to lose its beginning without a trace: the seed kept the
newest 40 messages, a token window then dropped older turns whole, and only
what was left could be summarized. A run that restarts a long task (after a
crash or a shutdown) no longer saw the first prompt that set its rules.

Both modes now pick from the whole chat under a budget that is a share of
the running model's context:
  - the chat's first prompt stays as an anchor (an option, on by default),
    cut in the middle if it alone is larger than the budget;
  - then the newest turns, word for word, until the budget is full;
  - what falls out is counted (and in direct mode summarized), never lost
    silently.

Direct mode keeps the turns as chat messages. The agentic coder gets the
earlier prompts as one dated block, marked as earlier instructions, that
rides in its goal pin and so survives every compression.
"""
from __future__ import annotations

import dataclasses
from datetime import datetime

from utils.token import estimate_ctx_tokens

MODES = ("direct", "agentic")
# auto = this share of the running model's context
AUTO_PCT = {"direct": 35, "agentic": 10}
# the settings page warns from this share on, nothing stops a larger one
WARN_PCT = {"direct": 70, "agentic": 30}
# room every request needs besides the history (system prompt, answer)
_RESERVE_TOKENS = 4096
USER_CAP = 8000
ASSISTANT_CAP = 8000
REPLY_CAP = 1200
_SEP_MARK = "\n[... middle cut to fit the history budget ...]\n"


def history_pct(settings, mode: str) -> int:
    """Share of the context for earlier turns: 0 = off, else 1..100."""
    raw = (settings or {}).get(f"history_reinject_pct_{mode}", "auto")
    if str(raw).strip().lower() == "off":
        return 0
    try:
        val = float(raw)
    except (TypeError, ValueError):
        val = 0.0
    if val <= 0:
        return AUTO_PCT[mode]
    return int(min(100.0, val))


def history_anchor(settings, mode: str) -> bool:
    return bool((settings or {}).get(f"history_anchor_{mode}", True))


def history_budget(settings, mode: str, n_ctx: int) -> int:
    """Token budget for earlier turns; 0 when the history is off."""
    pct = history_pct(settings, mode)
    if pct <= 0:
        return 0
    n_ctx = int(n_ctx or 0) or 16384
    room = max(1024, n_ctx - _RESERVE_TOKENS)
    return max(256, min(room, int(n_ctx * pct / 100)))


def _tok(text: str) -> int:
    return int(estimate_ctx_tokens([{"role": "user", "content": text}]))


def cut_middle(text: str, max_tokens: int) -> str:
    """Keep the start and the end of *text* within *max_tokens*."""
    text = str(text or "")
    if _tok(text) <= max_tokens:
        return text
    # chars per token of this text, then shrink until it fits
    ratio = max(1.0, len(text) / max(1, _tok(text)))
    keep = max(40, int(max_tokens * ratio) - len(_SEP_MARK))
    while keep > 40:
        head = text[: keep * 2 // 3]
        tail = text[-(keep - len(head)):]
        out = head + _SEP_MARK + tail
        if _tok(out) <= max_tokens:
            return out
        keep = int(keep * 0.85)
    return text[:40] + _SEP_MARK + text[-20:]


def _cut_chars(text: str, cap: int) -> str:
    """Start and end of *text* within *cap* characters."""
    text = str(text or "")
    if len(text) <= cap:
        return text
    keep = max(40, cap - len(_SEP_MARK))
    head = keep * 2 // 3
    return text[:head] + _SEP_MARK + text[-(keep - head):]


def _capped(m: dict) -> dict:
    content = m.get("content")
    if not isinstance(content, str):
        return m  # image parts and the like stay as they are
    cap = ASSISTANT_CAP if m.get("role") == "assistant" else USER_CAP
    return {**m, "content": _cut_chars(content, cap)}


@dataclasses.dataclass
class TurnPick:
    anchor: list
    recent: list
    dropped: list


def pick_turns(history: list, budget_tokens: int, *, anchor: bool = True,
               anchor_max_tokens: int | None = None) -> TurnPick:
    """Direct mode: chat turns under the budget, first prompt kept as anchor.

    *history* is the normalized seed (alternating user/assistant, oldest
    first, without the new prompt). The recent part starts with a user
    turn so the turns keep alternating after the anchor pair.
    """
    # role and content only: the chat request carries nothing else (no ts)
    msgs = [{"role": c["role"], "content": c["content"]}
            for c in (_capped(m) for m in (history or [])
                      if m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip())]
    if budget_tokens <= 0 or not msgs:
        return TurnPick([], [], list(msgs))
    head: list = []
    start = 0
    used = 0
    if anchor:
        _a_cap = budget_tokens if anchor_max_tokens is None else max(64, min(budget_tokens, int(anchor_max_tokens)))
        first = next((i for i, m in enumerate(msgs) if m["role"] == "user"), None)
        if first is not None:
            a = msgs[first]
            cost = _tok(a["content"])
            if cost > _a_cap:
                a = {**a, "content": cut_middle(a["content"], _a_cap)}
                cost = _tok(a["content"])
            head = [a]
            used = cost
            start = first + 1
            reply = msgs[start] if start < len(msgs) and msgs[start]["role"] == "assistant" else None
            if reply is not None:
                room = _a_cap - used
                if room > 64:
                    start += 1
                    r_cost = _tok(reply["content"])
                    if r_cost > room:
                        reply = {**reply, "content": cut_middle(reply["content"], room)}
                        r_cost = _tok(reply["content"])
                    head.append(reply)
                    used += r_cost
    rest = msgs[start:]
    costs = [_tok(m["content"]) for m in rest]
    room, left = budget_tokens - used, sum(costs)
    # Leave out in steps of a third: one turn less per message would change
    # the start of the prompt every time, and the engine reads it all again.
    step = max(1, room // 3)
    cut = -(-(left - room) // step) * step
    newest = max((i for i, m in enumerate(rest) if m["role"] == "user"), default=0)
    out = gone = 0
    while out < len(rest) and (left > room or (gone < cut and out < newest)):
        gone += costs[out]
        left -= costs[out]
        out += 1
    kept = rest[out:]
    if rest and not kept and not head:
        kept = [{**rest[-1], "content": cut_middle(rest[-1]["content"], budget_tokens)}]
    while kept and kept[0]["role"] != "user":
        kept.pop(0)
    dropped = rest[: len(rest) - len(kept)]
    if rest and not kept and room > 64:
        u_idx = next((i for i in range(len(rest) - 1, -1, -1) if rest[i]["role"] == "user"), None)
        if u_idx is not None:
            u_msg = rest[u_idx]
            a_msg = rest[u_idx + 1] if (u_idx + 1 < len(rest) and rest[u_idx + 1]["role"] == "assistant") else None
            u_cap = max(32, room // 2) if a_msg is not None else room
            if _tok(u_msg["content"]) > u_cap:
                u_msg = {**u_msg, "content": cut_middle(u_msg["content"], u_cap)}
            kept = [u_msg]
            if a_msg is not None:
                rem = max(16, room - _tok(u_msg["content"]))
                if _tok(a_msg["content"]) > rem:
                    a_msg = {**a_msg, "content": cut_middle(a_msg["content"], rem)}
                kept.append(a_msg)
            dropped = rest[:u_idx] + rest[u_idx + len(kept):]
    return TurnPick(head, kept, dropped)


_BLOCK_HEAD = ("[EARLIER INSTRUCTIONS IN THIS CHAT - context only. They were given before "
               "this run; do not start them over unless the current task says so.]")
# "(12) earlier prompt, 2026-12-13 16:21:" and the line breaks around it
_LABEL_TOK = 16


def _when(ts) -> str:
    try:
        sec = float(ts) / (1000.0 if float(ts) > 1e11 else 1.0)
        return datetime.fromtimestamp(sec).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def prompt_block(history: list, budget_tokens: int, *, anchor: bool = True) -> str:
    """Agentic mode: the earlier prompts of this chat as one marked block.

    The first prompt (anchor) and the newest prompts word for word; the
    agent's final replies only with room to spare, shortened. "" when
    there is no earlier prompt or the history is off.
    """
    msgs = [_capped(m) for m in (history or []) if str(m.get("content") or "").strip()]
    users = [i for i, m in enumerate(msgs) if m.get("role") == "user"]
    if budget_tokens <= 0 or not users:
        return ""
    picked: dict[int, str] = {}
    # header, footer and omission notes; each entry adds a dated label
    used = _tok(_BLOCK_HEAD + "\n[END EARLIER INSTRUCTIONS]\n[99 earlier prompts omitted]")
    budget_tokens = max(64, budget_tokens)
    order = list(reversed(users))
    if anchor:
        first = users[0]
        text = str(msgs[first]["content"])
        if used + _LABEL_TOK + _tok(text) > budget_tokens:
            text = cut_middle(text, max(32, budget_tokens - used - _LABEL_TOK))
        picked[first] = text
        used += _LABEL_TOK + _tok(text)
        order = [i for i in order if i != first]
    for i in order:
        text = str(msgs[i]["content"])
        cost = _LABEL_TOK + _tok(text)
        if picked and used + cost > budget_tokens:
            break
        if not picked and used + cost > budget_tokens:
            text = cut_middle(text, max(32, budget_tokens - used - _LABEL_TOK))
            cost = _LABEL_TOK + _tok(text)
        picked[i] = text
        used += cost
    replies: dict[int, str] = {}
    for i in sorted(picked, reverse=True):
        j = i + 1
        if j >= len(msgs) or msgs[j].get("role") != "assistant":
            continue
        room = min(budget_tokens - used - _LABEL_TOK, _tok("x" * REPLY_CAP))
        if room < 48:
            break
        text = cut_middle(str(msgs[j]["content"]), room)
        replies[i] = text
        used += _LABEL_TOK + _tok(text)
    lines = [_BLOCK_HEAD]
    prev = None
    for n, i in enumerate(sorted(picked), 1):
        skipped = sum(1 for u in users if (prev is None or u > prev) and u < i)
        if skipped:
            lines.append(f"[{skipped} earlier prompt{'s' if skipped > 1 else ''} omitted]")
        when = _when(msgs[i].get("ts"))
        label = "first prompt of this chat" if (anchor and i == users[0]) else "earlier prompt"
        lines.append(f"({n}) {label}{', ' + when if when else ''}:")
        lines.append(picked[i])
        if i in replies:
            lines.append(f"  -> your reply then (shortened): {replies[i]}")
        prev = i
    tail = sum(1 for u in users if prev is not None and u > prev)
    if tail:
        lines.append(f"[{tail} later prompt{'s' if tail > 1 else ''} omitted]")
    lines.append("[END EARLIER INSTRUCTIONS]")
    return "\n".join(lines)


def fit_to_context(messages: list, ctx_tokens: int, reserve_tokens: int) -> tuple[list, str]:
    """Make a plain chat request fit: drop earlier turns, then cut the new input.

    *messages* = [system, *history, (system reminder), user]. Returns the
    messages and a short note for the UI ("" when nothing changed).
    """
    limit = max(512, int(ctx_tokens or 0) - max(0, int(reserve_tokens or 0)))
    if not messages or estimate_ctx_tokens(messages) <= limit:
        return messages, ""
    out = list(messages)
    dropped = 0
    # earlier turns sit between the system prompt and the trailing reminder/user
    while len(out) > 2 and estimate_ctx_tokens(out) > limit:
        idx = next((k for k in range(1, len(out) - 1)
                    if out[k].get("role") in ("user", "assistant")), None)
        if idx is None:
            break
        out.pop(idx)
        dropped += 1
        # keep the turns alternating: history never starts with a reply
        while len(out) > 2 and out[idx].get("role") == "assistant" and idx < len(out) - 1:
            out.pop(idx)
            dropped += 1
    note = f"{dropped} earlier message(s) left out to fit the context" if dropped else ""
    over = int(estimate_ctx_tokens(out)) - limit
    last = out[-1]
    if over > 0 and isinstance(last.get("content"), str):
        own = _tok(last["content"])
        last = {**last, "content": cut_middle(last["content"], max(256, own - over - 64))}
        out[-1] = last
        note = (note + "; " if note else "") + "your message was shortened in the middle to fit the context"
    return out, note
