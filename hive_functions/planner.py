


from __future__ import annotations


import asyncio
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Awaitable, Any

from settings import load_settings as _load_settings
settings = _load_settings()  # Runtime settings dict

import httpx

from core.duo_helpers import RE_THINK_CLEANUP as _RE_THINK_CLEANUP
from core.duo_helpers import count_image_parts as _count_image_parts
from core.duo_helpers import _apply_thinking_fields
from hive_functions.ctx_utils import compute_char_caps, extract_known_files

logger = logging.getLogger("hivemind.planner")


# PLAN-SANITIZE (2026-09-10): thinking models sometimes emit tool-call
# markup as TEXT inside the plan (live: <tool_calls><invoke ...> run_bash
# ...). That markup must never reach the coder context — it teaches the
# coder broken tool syntax and pollutes the injected plan.
_RE_PLAN_TOOLCALL = re.compile(
    r"<tool_calls>.*?</tool_calls>|<\|tool_call_(?:start|end)\|>[^<]*",
    re.DOTALL | re.IGNORECASE,
)


def _strip_toolcall_markup(text: str) -> str:
    if not text:
        return text
    cleaned = _RE_PLAN_TOOLCALL.sub(" ", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()
# ── PLANNER-OVERRUN-GUARD (2026-09-02) ─────────────────────────────────────────
# Some models (observed live: LFM2.5 in duo-agentic) keep generating past the
# actual plan — they append an "Implementation …" heading + a code block at the
# end of the plan (no EOS at plan end). Cut the streamed plan there so that code
# does not spill into the plan bubble. Requires a blank line before the runaway
# section so a plan that merely *mentions* implementation as a numbered step is
# never truncated.
_PLAN_OVERRUN_LINE = re.compile(
    r'\s*(?:#{1,4}\s+)?(?:implementation|implementing)\b'
    r'|^\s*```\s*[a-zA-Z0-9_+#-]*\s*$',
    re.IGNORECASE,
)
_PLAN_HOLD_CHARS = 96  # withhold window so the marker is seen before streaming


_TAG_START_RE = re.compile(r"(?:</?(?:t(?:h(?:i(?:n(?:k(?:i(?:n(?:g)?)?)?)?)?)?)?)?)?\Z", re.IGNORECASE)


def _plan_overrun_index(full: str, committed_len: int) -> int | None:
    """Index in `full` where the plan switches into an implementation block,
    or None. `full` = already-emitted plan text + withheld tail."""
    if len(full) < 8:
        return None
    base = max(0, committed_len - 4)
    seg = full[base:]
    for m in re.finditer(r'(?m)^', seg):
        p = base + m.start()
        if p == 0:
            continue
        # line must follow a blank line (previous line empty)
        if p < 2 or full[p - 2:p] != '\n\n':
            continue
        line = full[p:full.find('\n', p) if full.find('\n', p) != -1 else len(full)]
        if _PLAN_OVERRUN_LINE.match(line):
            return p
    return None


# ═══════════════════════════════════════════════════════════════════════════════
#  MODEL SIZE ESTIMATION
# ═══════════════════════════════════════════════════════════════════════════════

def estimate_model_size(model_name: str) -> str:
    """Estimates the model size from its name — returns '4b', '9b', '14b+' etc."""
    model_name = str(model_name or "").lower()
    for tag in ["2b", "4b", "9b", "14b", "70b"]:
        if tag in model_name:
            return tag
    return "9b"


# ═══════════════════════════════════════════════════════════════════════════════
#  SYSTEM PROMPT GENERATORS
# ═══════════════════════════════════════════════════════════════════════════════

_STRUCT_OUTPUT = """

=== OUTPUT FORMAT ===

You are the planner; the codebase context you need is already provided
(CONTRACT OVERVIEW / repo-map), so answer with the plan itself rather than
tool-call markup or "I should read X first" notes.

A shape that works well for the coder and the UI:

## Plan: [Short summary, max 1 sentence]

### Open Tasks
1. [Concrete, actionable task]
2. [Next task]
...

### Completed Tasks
- [x] [Already completed work, or leave empty if none]

### Summary
[Max 3 sentences: what the coder should do, order, key constraints]

Please keep these four sections - they are what the parser and the UI expect.
"""


def make_thinking_planner_sys(max_steps: int, model_name: str = "") -> str:
    """Size-adaptive planner prompt for thinking models.

    4-9B: slim thinking directive (focused on top-2 risks)
    10-14B+: full analysis (top-3 risks + edge cases)
    """
    model_size = estimate_model_size(model_name)
    is_small_model = model_size in ("2b", "4b")

    if is_small_model:
        return (
        f"Produce a concrete, ordered codebase-aware implementation plan.\n"
        f"Codebase analysis is provided if available (CONTRACT OVERVIEW with complexity scores).\n\n"
        f"THINKING PHASE (brief and strategic):\n"
        f"- What is the minimal change set? What should stay untouched to keep the system stable?\n"
        f"- What is the main architectural decision that determines everything else?\n"
        f"Then produce your implementation plan.\n\n"
        f"Guidelines:\n"
        f"- Use as many steps as the task genuinely needs - usually one per file/component change.\n"
        f"- There is no fixed step count. A simple fix may need 2 steps, a complex feature may need 10+. Judge by scope.\n"
        f"- Avoid generic boilerplate steps.\n"
        f"- Prefer one file per step; if a step genuinely spans files, name the main one.\n"
        f"- Base the plan on the CONTRACT OVERVIEW files/classes.\n"
        f"- Order by dependency (interfaces first).\n"
        f"- Every listed task: file | touch | decision | risk\n\n"
        f"Place your numbered steps under ### Open Tasks.\n"
        f"List already-completed work under ### Completed Tasks.\n"
        + _STRUCT_OUTPUT
        )
    else:
        return (
        f"Produce a concrete, ordered codebase-aware implementation plan.\n"
        f"Codebase analysis is provided if available (CONTRACT OVERVIEW with complexity scores).\n\n"
        f"THINKING PHASE (strategic reasoning, not a risk checklist):\n"
        f"- MINIMAL CHANGE SET: What should stay untouched? Which boundaries should not move?\n"
        f"- DEPENDENCY ORDER: What is the expected A->B->C chain? What blocks everything else?\n"
        f"- SHARED CONTRACTS: Which interfaces/schemas should be stable before implementation starts?\n"
        f"- BLOCKING DECISION: Name the architectural decision with the largest downstream impact.\n"
        f"- VARIABLE/IMPORT MAP: Identify shared variables, types, imports that cross file boundaries. Map which\n"
        f"  symbols are defined where and consumed where - this prevents redundant creation across steps.\n"
        f"Keep risks specific to this task instead of listing generic ones.\n"
        f"Then produce your implementation plan.\n\n"
        f"Guidelines:\n"
        f"- Use as many steps as the task genuinely needs - usually one per file/component change.\n"
        f"- There is no fixed step count. A simple fix may need 2 steps, a complex feature may need 10+. Judge by scope.\n"
        f"- Avoid generic boilerplate (e.g. 'Setup project overview', 'Initialize dependencies', 'Test the implementation').\n"
        f"- Prefer one file or interface boundary per step; avoid bundling unrelated files.\n"
        f"- Base the plan on existing files/classes shown in CONTRACT OVERVIEW.\n"
        f"- Order by dependency (interfaces before implementations, shared modules first).\n"
        f"- Each step should include the concrete file, touchpoint, one decision, and one risk.\n"
        f"- When steps share types/imports: note the shared symbol and its origin file to prevent duplication.\n\n"
        f"Place your numbered steps under ### Open Tasks.\n"
        f"List already-completed work under ### Completed Tasks.\n"
        + _STRUCT_OUTPUT
        )


def make_planner_analysis_sys(model_name: str = "") -> str:


    model_size = estimate_model_size(model_name)
    is_small_model = model_size in ("2b", "4b")

    if is_small_model:
        return (
            "Produce a concise implementation briefing for the coding agent.\n"
            "Cover: concrete code changes, key edge cases / exact error messages, "
            "and specific verification checks to run.\n"
            "Put every concrete change, edge-case constraint, and verification "
            "check into the numbered items under ### Open Tasks (referencing the "
            "target file in each item) so the coder executes all of them.\n"
            + _STRUCT_OUTPUT
        )
    else:
        return (
            "You are an architecture and specification analyst. Produce a "
            "concrete IMPLEMENTATION BRIEFING for the coding agent.\n\n"
            "Cover:\n"
            "- COMPONENTS & ORDER: What to change/build and in what order\n"
            "- CONTRACTS: Exact public APIs, signatures, types, and exception "
            "types/messages required by the task\n"
            "- EDGE CASES & INVARIANTS: Boundary inputs (empty/0/1, duplicates, "
            "order dependence, state resets/collisions) that could silently fail\n"
            "- VERIFICATION: Concrete assertions/checks the coder should run "
            "(covering both happy paths and every listed edge case)\n\n"
            "Put every concrete change, edge-case constraint, and verification "
            "check into the numbered items under ### Open Tasks (referencing the "
            "target file in each item) so the coder executes all of them.\n"
            + _STRUCT_OUTPUT
        )


def make_planner_sys(max_steps: int) -> str:
    """System prompt for Non-Thinking planner."""
    return (
        f"Split this coding task into specific implementation steps.\n"
        f"Use as many steps as the task genuinely requires - there is NO fixed step count.\n"
        f"A simple fix may need 2 steps, a complex feature may need 10+.\n\n"
        f"Rules:\n"
        f"- Base STRICTLY on the provided codebase context. No generic boilerplate.\n"
        f"- One step per file/component - never bundle multiple files into one step.\n"
        f"- Order by dependency: interfaces/shared modules before consumers.\n"
        f"- Do NOT output separate prose reasoning; encode reasoning in decision/risk fields.\n"
        f"- Every step must include concrete file, exact touchpoint, one decision, and one risk.\n"
        f"- When steps share types/imports: note the shared symbol and its origin file to prevent duplication.\n\n"
        f"Place your numbered steps under ### Open Tasks.\n"
        f"List already-completed work under ### Completed Tasks.\n"
        + _STRUCT_OUTPUT
    )


# ═══════════════════════════════════════════════════════════════════════════════
#  OUTPUT PARSING
# ═══════════════════════════════════════════════════════════════════════════════

def parse_arch_chunks(raw: str) -> list[dict]:


    chunks = []
    parts = re.split(r"(?im)^CHUNK\s+\d+\s*:\s*", raw)
    for part in parts[1:]:
        lines = part.strip().splitlines()
        if not lines:
            continue
        title = lines[0].strip()
        chunk: dict = {"title": title, "why": "", "goal": "", "files": [], "depends": "none", "risk": ""}
        current_key = None
        for line in lines[1:]:
            stripped = line.strip()
            if not stripped:
                continue
            upper = stripped.upper()
            if upper.startswith("WHY:"):
                chunk["why"] = stripped[4:].strip()
                current_key = "why"
            elif upper.startswith("GOAL:"):
                chunk["goal"] = stripped[5:].strip()
                current_key = "goal"
            elif upper.startswith("FILES:"):
                current_key = "files"
            elif upper.startswith("DEPENDS:"):
                chunk["depends"] = stripped[8:].strip()
                current_key = "depends"
            elif upper.startswith("RISK:"):
                chunk["risk"] = stripped[5:].strip()
                current_key = "risk"
            elif current_key == "files" and stripped.startswith("-"):
                file_line = stripped[1:].strip()
                m = re.match(r"^([^\s\u2014:]+(?:\.[\w]+)?)\s*(?:\u2014|-|:)\s*(.*)", file_line)
                if m:
                    chunk["files"].append({"path": m.group(1).strip(), "note": m.group(2).strip()})
                else:
                    chunk["files"].append({"path": file_line, "note": ""})
        if chunk["title"] and chunk["files"]:
            chunks.append(chunk)
    return chunks


def arch_chunks_to_subtasks(chunks: list[dict]) -> list[str]:
    """Converts arch chunks into subtask strings for the existing coder pipeline."""
    subtasks = []
    for i, c in enumerate(chunks, 1):
        files_str = ", ".join(f["path"] for f in c["files"])
        goal = c.get("goal") or c.get("title", "")
        why = c.get("why", "")
        risk = c.get("risk", "")
        task = f"[CHUNK {i}: {c['title']}]"
        if why:
            task += f" - {why}"
        task += f"\nGoal: {goal}"
        task += f"\nFiles: {files_str}"
        if risk:
            task += f"\nRisk: {risk}"
        subtasks.append(task)
    return subtasks


# ═══════════════════════════════════════════════════════════════════════════════
#  CONTEXT COMPACTION
# ═══════════════════════════════════════════════════════════════════════════════

_PLANNER_NOISE_LINE_RE = re.compile(
    r'^\s*(?:'
    r'time="[^"]+"\s+level=\w+'
    r'|#\d+\s+(?:\[[^\]]+\]|\d+\.\d+)'
    r'|npm\s+error\b'
    r'|Dockerfile:\d+'
    r'|------'
    r'|\[\+\]\s+up\s+\d+/\d+'
    r'|Starting\s+.*services'
    r'|Waiting\s+for\s+services\s+to\s+start'
    r')',
    re.IGNORECASE,
)


def compact_planner_text(raw: str, *, max_chars: int, max_lines: int) -> str:
    """Compress text for planner prompts: filter noise, limit length."""
    txt = str(raw or "").replace("\r\n", "\n").replace("\r", "\n")
    if not txt.strip():
        return ""

    kept: list[str] = []
    dropped = 0
    for line in txt.split("\n"):
        if _PLANNER_NOISE_LINE_RE.search(line or ""):
            dropped += 1
            continue
        kept.append(line.rstrip())

    if max_lines > 0 and len(kept) > max_lines:
        head = max_lines // 2
        tail = max_lines - head
        kept = kept[:head] + ["... [planner context trimmed] ..."] + kept[-tail:]

    txt = "\n".join(kept)
    txt = re.sub(r"\n{3,}", "\n\n", txt).strip()

    if len(txt) > max_chars:
        head = int(max_chars * 0.7)
        tail = max(120, max_chars - head - 40)
        txt = txt[:head].rstrip() + "\n... [planner context truncated] ...\n" + txt[-tail:].lstrip()

    if dropped:
        txt += f"\n\n[planner omitted {dropped} runtime log lines]"
    return txt


def slice_toml_ctx_inline(explore_ctx: str, max_chars: int) -> str:
    """
    TOML prioritization before planner context.
    - touched_by_task=true/likely -> preferred (full)
    - touched_by_task=false/unlikely -> stub
    - unknown -> keep
    """
    if not explore_ctx or len(explore_ctx) <= max_chars:
        return explore_ctx

    _block_re   = re.compile(r"```toml([\s\S]*?)```", re.IGNORECASE)
    _touched_re = re.compile(r'touched_by_task\s*=\s*(?:"?(?:true|likely|yes)"?)', re.IGNORECASE)
    _unlikely_re = re.compile(r'touched_by_task\s*=\s*(?:"?(?:false|unlikely|no)"?)', re.IGNORECASE)
    _file_re    = re.compile(r'file\s*=\s*"?([^"\n]+)"?')

    likely_blocks:   list[str] = []
    unlikely_stubs:  list[str] = []
    non_toml_parts:  list[str] = []
    last_end = 0

    for m in _block_re.finditer(explore_ctx):
        pre = explore_ctx[last_end:m.start()].strip()
        if pre:
            non_toml_parts.append(pre)
        last_end = m.end()
        content = (m.group(1) or "").strip()
        if _touched_re.search(content):
            likely_blocks.append(m.group(0))
        elif _unlikely_re.search(content):
            fm = _file_re.search(content)
            if fm:
                unlikely_stubs.append(f"# unlikely: {fm.group(1).strip()}")
        else:
            likely_blocks.append(m.group(0))  # keep unknown

    tail = explore_ctx[last_end:].strip()
    if tail:
        non_toml_parts.append(tail)

    assembled = "\n\n".join(non_toml_parts[:1] + likely_blocks)
    if len(assembled) < max_chars - 60 and unlikely_stubs:
        stubs = "\n".join(unlikely_stubs)[: max_chars - len(assembled) - 60]
        assembled += f"\n\n[Unlikely partitions - not touched by task]:\n{stubs}"
    return assembled[:max_chars]


# ═══════════════════════════════════════════════════════════════════════════════
#  PLANNER USER PROMPT BUILDER
# ═══════════════════════════════════════════════════════════════════════════════

def build_planner_user_prompt(
    task: str,
    explore_ctx: str = "",
    *,
    max_task_chars: int = 2600,
    max_ctx_chars: int = 80000,
    websearch_available: bool = False,
    caps: Any | None = None,
) -> str:


    if caps is not None:
        max_task_chars = caps.task
    task_part = compact_planner_text(task, max_chars=max_task_chars, max_lines=150)
    explore_ctx_prioritized = slice_toml_ctx_inline(explore_ctx, max_chars=max_ctx_chars)
    ctx_part = compact_planner_text(explore_ctx_prioritized, max_chars=max_ctx_chars, max_lines=400)
    msg = f"Task:\n{task_part or '-'}"
    if ctx_part:
        msg += (
            f"\n\n[Codebase analysis summary]\n"
            f"Use the following insights from the Pre-Explore phase to formulate your plan. "
            f"DO NOT invent generic boilerplate steps. Map your plan DIRECTLY to these existing files and structures:\n"
            f"{ctx_part}"
        )
    if caps is not None and explore_ctx:
        _known = extract_known_files(explore_ctx, cap_chars=caps.known_files)
        if _known:
            _trunc = "" if len(_known) < 80 else f"\n(... more files - full list see repo-map)"
            msg += (
                f"\n\n[Known files - reference only these paths in your steps]\n"
                + "\n".join(f"  - {f}" for f in _known)
                + _trunc
            )
    if websearch_available:
        msg += (
            "\n\n[Web Search Available]\n"
            "You have access to web search via searchXng. PREFER LOOKUP OVER GUESSING: if a step "
            "involves an external API, library, framework, or anything you are not 100% certain about, "
            "mark it for web search. A wrong API assumption breaks the build; a search takes 2 seconds.\n"
            "Mark steps with: | websearch: [what to search for]\n"
            "Example: 3. file: src/api/client.py | touch: APIClient.connect | decision: use OAuth2 flow | websearch: latest OAuth2 RFC for device authorization | risk: API change breaking auth\n"
            "MANDATORY for NEW apps: if the task creates a new game, GUI, or web app "
            "(any framework/library not already verified in this workspace — pygame, "
            "pygame-ce, tkinter game loops, React, etc.), the plan MUST contain at least "
            "one 'websearch:' step for the CURRENT recommended setup + core API basics of "
            "that framework. Install commands and APIs change; never plan them from memory.\n"
            "FORMAT: '| websearch: ...' is an extra FIELD on a normal step — attach it to "
            "the file-step that needs the research (e.g. '2. file: src/main.js | touch: "
            "scene setup | websearch: current three.js CDN + r160 API changes'). NEVER "
            "create standalone websearch-only steps: every plan step needs a file: field.\n"
            "When in doubt: search."
        )
    return msg


# ═══════════════════════════════════════════════════════════════════════════════
#  OUTPUT NORMALIZATION & VALIDATION
# ═══════════════════════════════════════════════════════════════════════════════

def trim_query(raw: str, max_chars: int) -> str:
    """Trim a query string to max_chars on the last word boundary."""
    if len(raw) <= max_chars:
        return raw.strip()
    cut = raw[:max_chars]
    last_space = cut.rfind(" ")
    if last_space > max_chars // 2:
        cut = cut[:last_space]
    return cut.strip()



def fallback_planner_steps(goal: str, *, max_steps: int = 4) -> str:
    """Generates a generic 4-step fallback plan when the LLM planner fails."""
    short_goal = trim_query(re.sub(r"\s+", " ", str(goal or "").strip()), 180) or "the requested task"
    base = [
        f"Clarify scope and acceptance criteria for: {short_goal}",
        "Identify exact files/components to create or modify and in which order",
        "Implement smallest runnable increment first, then integrate remaining changes",
        "Run verification/build/tests and fix any reported errors before final response",
    ]
    steps = base[: max(2, min(max_steps, len(base)))]
    return "\n".join(f"{i+1}. {s}" for i, s in enumerate(steps))


def planner_field(step: str, key: str) -> str:
    m = re.search(rf"\b{re.escape(key)}\s*:\s*([^|\n]+)", str(step or ""), re.IGNORECASE)
    return m.group(1).strip() if m else ""


def dedupe_chunk_plan_steps(steps: list[str]) -> tuple[list[str], int]:
    """Deduplicates planner step strings, drops entries shorter than 8 characters."""
    cleaned: list[str] = []
    seen_text: set[str] = set()
    dropped_short = 0
    for raw in steps or []:
        s = re.sub(r"\s+", " ", str(raw or "").strip())
        if len(s) < 8:
            dropped_short += 1
            continue
        key = s.lower()
        if key in seen_text:
            continue
        seen_text.add(key)
        cleaned.append(s)
    return cleaned, dropped_short


def structured_chunk_plan_count(steps: list[str]) -> int:
    return sum(1 for s in steps if planner_field(s, "file") and planner_field(s, "touch"))


def chunk_step_target(step: str) -> tuple[str, str, str, str]:
    """Extracts (file, touch, decision, risk) from a step."""
    return (
        planner_field(step, "file"),
        planner_field(step, "touch"),
        planner_field(step, "decision").lower(),
        planner_field(step, "risk").lower(),
    )


def chunk_step_has_forward_dependency(step: str, next_idx: int) -> bool:
    """Detects circular forward/self dependencies."""
    _deps = re.findall(r"depends\s+on\s+step\s+(\d+)", step, re.IGNORECASE)
    return any(int(d) >= next_idx for d in _deps)


def chunk_plan_is_repetitive(steps: list[str]) -> bool:
    """Detects whether >50% of the steps share the same prefix."""
    if len(steps) < 3:
        return False
    heads = [re.sub(r"\s+", " ", x.lower())[:42] for x in steps]
    return len(set(heads)) <= max(1, len(steps) // 2)


def validate_chunk_plan(steps: list[str], *, max_steps: int) -> tuple[list[str], dict]:
    """Sanitize planner chunk lists and reject repetitive/contradictory plans."""
    cleaned, dropped_short = dedupe_chunk_plan_steps(steps)
    _structured_count = structured_chunk_plan_count(cleaned)
    enforce_structure = (
        len(cleaned) > 0
        and _structured_count / len(cleaned) >= 0.8
    )

    out: list[str] = []
    seen_targets: dict[str, tuple[str, str]] = {}
    dropped_invalid = 0
    dropped_conflict = 0

    for s in cleaned:
        if enforce_structure:
            _file, _touch, _decision, _risk = chunk_step_target(s)
            if not _file or not _touch:
                dropped_invalid += 1
                continue
            target = f"{_file.lower()}|{_touch.lower()}"

            if target in seen_targets:
                if seen_targets[target] != (_decision, _risk):
                    dropped_conflict += 1
                    continue
                dropped_invalid += 1
                continue
            seen_targets[target] = (_decision, _risk)

            _next_idx = len(out) + 1
            if chunk_step_has_forward_dependency(s, _next_idx):
                dropped_conflict += 1
                continue

        out.append(s)
        if max_steps and max_steps > 0 and len(out) >= max_steps:
            break

    repetitive_reject = chunk_plan_is_repetitive(out)
    if repetitive_reject:
        out = []

    meta = {
        "enforce_structure": enforce_structure,
        "dropped_short": dropped_short,
        "dropped_invalid": dropped_invalid,
        "dropped_conflict": dropped_conflict,
        "repetitive_reject": repetitive_reject,
    }
    if not out:
        meta["rejected"] = True
        meta["reason"] = "repetitive_or_invalid_plan"
    else:
        meta["rejected"] = False
        meta["reason"] = ""
    return out, meta


# ═══════════════════════════════════════════════════════════════════════════════
#  FULL OUTPUT PARSING PIPELINE
# ═══════════════════════════════════════════════════════════════════════════════

# ── SCAFFOLD-GUARD (2026-10-26, live) ─────────────────────────────────
# A small model turns "create two files" into "initialize a python project":
# README, requirements.txt, .gitignore, src/. That is unrequested work and, in
# chunking mode, seven chunks of it. Deterministic post-parse filter instead of
# another prompt rule the model ignores.
_SCAFFOLD_WORDS = (
    "readme", "requirements.txt", "pyproject.toml", "setup.py", "setup.cfg",
    "package.json", "tsconfig", "dockerfile", "docker-compose", "makefile",
    ".gitignore", ".env.example", "license", "src/", "src directory",
    "changelog", "manifest", "project structure", "directory structure",
)
_SCAFFOLD_ALLOW_WORDS = ("project", "scaffold", "setup", "set up", "struktur",
                         "structure", "init", "initialize", "boilerplate",
                         "geruest", "gerüst")


def goal_allows_scaffold(goal: str) -> bool:
    """True when the user actually asked for a project shell."""
    g = str(goal or "").lower()
    return any(w in g for w in _SCAFFOLD_ALLOW_WORDS)


def _split_scaffold(steps: list[str], goal: str) -> tuple[list[str], list[str]]:
    """(kept, dropped) for unrequested scaffolding. No planning decisions."""
    if not steps or not str(goal or "").strip() or goal_allows_scaffold(goal):
        return list(steps), []
    g = str(goal or "").lower()
    kept, dropped = [], []
    for step in steps:
        s = str(step or "").lower()
        if any(w in s and w not in g for w in _SCAFFOLD_WORDS):
            dropped.append(step)
            continue
        kept.append(step)
    return kept, dropped


def _names_a_file(step: str) -> bool:
    """True when the step says which file it touches (field or a file token)."""
    s = str(step or "")
    if planner_field(s, "file").strip():
        return True
    return bool(requested_files(s, limit=1))


def apply_scaffold_guard(steps: list[str], goal: str) -> tuple[list[str], dict]:
    """The final plan: what the coder will actually be asked to do.

    Three deterministic rules, in this order:
      1. Scaffolding the request never mentioned is dropped.
      2. Steps with no file target are dropped when the request names files -
         a chunk needs something to change, "clarify the scope" is not work.
      3. If nothing survives and the request names files, plan exactly those.

    Returns (steps, meta). meta carries scaffold_dropped / meta_dropped /
    scaffold_replaced so the caller can log and pin it.
    """
    meta: dict = {}
    if not steps:
        return [], meta
    if not str(goal or "").strip():
        return list(steps), meta          # without the request, no guessing

    named = requested_files(goal)
    kept, dropped = _split_scaffold(steps, goal)
    if dropped:
        meta["scaffold_dropped"] = len(dropped)

    if named:
        work, meta_only = [], []
        for step in kept:
            (work if _names_a_file(step) else meta_only).append(step)
        if meta_only:
            # Not one step says which file it changes: the plan is prose about
            # planning, not work. Derive from the request below.
            kept = work
            meta["meta_dropped"] = len(meta_only)
            dropped.extend(meta_only)

    if not kept:
        derived = subtasks_for_requested_files(goal)
        if derived:
            meta["scaffold_replaced"] = len(dropped)
            return derived, meta
        return list(steps), {}            # cannot tell: leave the plan alone
    return kept, meta


_FILE_TOKEN = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_./\\-]*\.[A-Za-z0-9]{1,6}\b")
_FILE_EXTS = {"py", "js", "mjs", "ts", "jsx", "tsx", "html", "htm", "css", "scss",
              "json", "yaml", "yml", "toml", "md", "txt", "sh", "bat", "ps1",
              "sql", "go", "rs", "java", "kt", "c", "h", "cpp", "cs", "rb", "php"}


def requested_files(goal: str, *, limit: int = 8) -> list[str]:
    """File names the user request explicitly names, in order, deduped."""
    out: list[str] = []
    seen: set[str] = set()
    for m in _FILE_TOKEN.findall(str(goal or "")):
        tok = str(m).strip().strip(".,;:()[]\"")
        base = tok.replace("\\", "/").rsplit("/", 1)[-1]
        ext = base.rsplit(".", 1)[-1].lower() if "." in base else ""
        if ext not in _FILE_EXTS:
            continue
        key = tok.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(tok)
        if len(out) >= limit:
            break
    return out


def subtasks_for_requested_files(goal: str, *, limit: int = 8) -> list[str]:
    """A minimal, honest plan: one step per file the user named.

    Used when the planner's own plan is nothing but project scaffolding that the
    request never asked for. The chunk context still carries the full request,
    so each step only has to say WHICH file it is about.
    """
    return [
        f"file: {f} | touch: implement the change the request asks for in {f} "
        f"| decision: follow the request | risk: none"
        for f in requested_files(goal, limit=limit)
    ]


def parse_planner_output(raw: str, *, step_cap: int = 20,
                          goal: str = "") -> tuple[list[str], str, dict]:
    """
    Parse raw planner output into a subtask list.

    Tries in order:
      1. Arch-chunk parser (CHUNK N: header)
      2. Numbered-List-Parser
      3. STEP N Block-Parser
      4. JSON Array-Parser

    Returns: (subtasks, parse_mode, quality_meta)
    """
    _pr = _RE_THINK_CLEANUP.sub("", str(raw or "")).strip()
    if not _pr:
        return [], "empty", {"rejected": True, "reason": "empty_input"}

    # COMPLETED-TASKS-STRIP (2026-10-26, live): the planner lists finished work
    # under "### Completed Tasks" with [x] markers. The numbered parser turned
    # those into extra chunks ("Chunk 3/4: [x] greet.py created"), so the coder
    # re-ran work that was already done. Everything from that heading on is
    # finished work, not a plan step.
    _completed = re.search(r"(?im)^[#\s]*completed tasks?[\s:]*$", _pr)
    if _completed:
        _pr = _pr[:_completed.start()].rstrip()
    if not _pr:
        return [], "empty", {"rejected": True, "reason": "completed_only"}

    _cap = step_cap if (step_cap and step_cap > 0) else None

    subtasks: list[str] = []
    parse_mode = "none"
    parsed: list[str] = []

    # 1. Arch-Chunk-Parser
    _arch_chunks = parse_arch_chunks(_pr)
    if _arch_chunks:
        subtasks = arch_chunks_to_subtasks(_arch_chunks)
        if _cap and len(subtasks) > _cap:
            subtasks = subtasks[:_cap]
        parse_mode = "arch_chunks"
        parsed = subtasks
    else:
        # 2. Numbered-List-Parser
        _num_items = re.findall(r"^\s*(?:\d+[.)]\s*|\*\*\d+[.)]\*\*\s*|[-*]\s+)(.+)", _pr, re.MULTILINE)
        _num_items = [s.strip() for s in _num_items if len(s.strip()) >= 8]
        # CHECKED-STEPS (2026-10-26): "[x] ..." and a leading check mark are
        # finished items, not open tasks, whatever section they appear in.
        _num_items = [s for s in _num_items
                      if not re.match(r"(?i)^(?:\[x\]|\[\u2713\]|\u2713|done\b)", s)]
        if _num_items:
            parsed = _num_items
            parse_mode = "numbered"
        else:
            parsed = []
            _step_blocks = re.split(r"(?im)^\s*STEP\s+\d+\s*$", _pr)
            if len(_step_blocks) > 1:
                for _blk in _step_blocks[1:]:
                    _file = _touch = _decision = _risk = ""
                    for _ln in str(_blk or "").splitlines():
                        _ls = _ln.strip()
                        if not _ls:
                            continue
                        _ll = _ls.lower()
                        if _ll.startswith("file:") and not _file:
                            _file = _ls.split(":", 1)[1].strip()
                        elif _ll.startswith("touch:") and not _touch:
                            _touch = _ls.split(":", 1)[1].strip()
                        elif _ll.startswith("decision:") and not _decision:
                            _decision = _ls.split(":", 1)[1].strip()
                        elif _ll.startswith("risk:") and not _risk:
                            _risk = _ls.split(":", 1)[1].strip()
                    _parts = []
                    if _file:   _parts.append(f"file: {_file}")
                    if _touch:  _parts.append(f"touch: {_touch}")
                    if _decision: _parts.append(f"decision: {_decision}")
                    if _risk:   _parts.append(f"risk: {_risk}")
                    if _parts:
                        parsed.append(" | ".join(_parts))
                if parsed:
                    parse_mode = "step_blocks"
            if not parsed:
                # 4. JSON Array-Parser
                _pm = re.search(r"\[[\s\S]*?\]", _pr)
                if _pm:
                    try:
                        parsed = json.loads(_pm.group(0))
                        if parsed:
                            parse_mode = "json"
                    except json.JSONDecodeError:
                        _raw_items = re.findall(r'"([^"]+)"|([^\[\],\n]+)', _pm.group(0))
                        parsed = [a or b for a, b in _raw_items if (a or b).strip()]
                        if parsed:
                            parse_mode = "json_loose"

    # Filter empty/too-short subtasks
    subtasks = [str(s).strip() for s in parsed if len(str(s).strip()) >= 8]
    if _cap and len(subtasks) > _cap:
        subtasks = subtasks[:_cap]

    # Validate
    quality_meta: dict = {}
    if subtasks:
        subtasks, quality_meta = validate_chunk_plan(subtasks, max_steps=step_cap)
    subtasks, _guard_meta = apply_scaffold_guard(subtasks, goal)
    if _guard_meta:
        quality_meta = dict(quality_meta or {}) | _guard_meta
        logger.warning("[PLANNER-GUARD] %s (plan -> %d step(s): %s)",
                       ", ".join(f"{k}={v}" for k, v in _guard_meta.items()),
                       len(subtasks), "; ".join(str(s)[:50] for s in subtasks[:3]))

    return subtasks, parse_mode, quality_meta


# ═══════════════════════════════════════════════════════════════════════════════
#  RESULT DATACLASS
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class PlannerResult:
    """Structured result of the planner run."""
    subtasks:          list[str]     = field(default_factory=list)
    thinking:          str           = ""
    planner_model:     str           = ""
    used_thinking:     bool          = False
    used_fallback:     bool          = False
    fallback_reason:   str           = ""
    parse_mode:        str           = "none"
    context_trimmed:   bool          = False
    step_limit:        int           = 20
    plan_guard:        dict          = field(default_factory=dict)
    planner_id:        str           = ""
    plan_content:      str           = ""


# ═══════════════════════════════════════════════════════════════════════════════
#  LLM CALL HELPER (Streaming)
# ═══════════════════════════════════════════════════════════════════════════════

# THINKING-BUDGET-GUARD (2026-08-31): llama.cpp does not reliably enforce
# thinking_budget on hermes3.6/MTP (observed live: 600s thinking loop without
# plan content, then wall timeout). Here the streamed thinking is bounded
# itself (chars/3 estimate, consistent with frontend/server) and aborted early,
# so run_planner falls back to the NT planner.
_THINK_EST_HEADROOM = 1.4    # tolerance against chars/3 estimation error
_NT_THINK_CAP_EST   = 2500   # NT mode: no thinking expected — abort early on loop

async def _llm_stream(
    model: str,
    port: int,
    messages: list[dict],
    *,
    temp: float = 0.2,
    max_tokens: int = 2048,
    read_timeout: float = 600.0,
    emit_fn=None,
    aborted_fn=None,
    wall_timeout: float = 600.0,
    heartbeat_fn=None,
    thinking_budget: int = 0,
    use_thinking: bool = False,
    ctx_limit: int = 0,
    sampler: dict | None = None,
) -> tuple[str, str, bool]:


    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
        "temperature": temp,
        "max_tokens": max_tokens,
    }
    _apply_sampler_to_payload(payload, sampler)
    payload["cache_prompt"] = False
    _apply_thinking_fields(
        payload, use_thinking, thinking_budget,
        reasoning_effort=str((sampler or {}).get("reasoning_effort") or ""),
    )

    # DEBUG-THINKING: Log actual payload sent to llama.cpp
    # IMAGES-IN-REQUEST (2026-10-04): count parts actually on the
    # wire - "did the model get the image" becomes measurable per call.
    logger.info("[PLANNER-LLM] POST port=%d model=%s images_in_request=%d thinking_budget=%d payload.thinking=%s payload.thinking_budget=%s max_tokens=%d",
                port, model, _count_image_parts(messages), thinking_budget,
                payload.get("thinking"), payload.get("thinking_budget"), payload.get("max_tokens"))

    thinking_chunks: list[str] = []
    content_chunks: list[str] = []
    _plan_hold = ""  # withheld plan tail for the overrun guard
    _plan_overrun = False  # plan cut early because the model ran into implementation
    in_think = False
    _tag_start = ""  # "<", "</th": may become a think tag, waits for the next piece
    hit_timeout = False

    # message chars (~chars/3), completion chunks accumulated live, emit
    _pm_chars = sum(len(str(m.get("content") or "")) for m in messages if isinstance(m, dict))
    _gen_chars = 0
    _think_chars = 0
    _last_ctx_emit = 0.0
    _ctx_limit_eff = int(ctx_limit or 0)

    # Thinking budget guard: static threshold per call.
    if use_thinking and thinking_budget > 0:
        _think_cap_est = max(64, int(thinking_budget * _THINK_EST_HEADROOM))
    elif use_thinking and max_tokens > 0:
        # Without a fixed thinking_budget, cap thinking at 70% of max_tokens
        # (Planner Max Tokens) so at least 30% remains for the actual plan.
        _think_cap_est = max(256, int(max_tokens * 0.70))
    elif not use_thinking:
        _think_cap_est = _NT_THINK_CAP_EST
    else:
        _think_cap_est = 0

    async def _emit_ctx_meter_if_due() -> None:
        nonlocal _last_ctx_emit
        if not emit_fn or _ctx_limit_eff <= 0:
            return
        now = time.monotonic()
        if now - _last_ctx_emit < 1.0:
            return
        _last_ctx_emit = now
        est = int(_pm_chars / 3 + _gen_chars / 3)
        try:
            await emit_fn({"type": "ctx_meter", "est_tokens": est,
                           "ctx_limit": _ctx_limit_eff, "compressing": False})
        except Exception as _e:
            logger.debug("[PLANNER] ctx_meter emit skipped: %s", _e)

    async with httpx.AsyncClient(
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
        timeout=httpx.Timeout(connect=10.0, read=read_timeout, write=10.0, pool=5.0),
    ) as client:
        line_q: asyncio.Queue = asyncio.Queue()

        async def _feed_lines(resp):
            try:
                async for line in resp.aiter_lines():
                    await line_q.put(line)
            finally:
                await line_q.put(None)  # EOF sentinel

        _p_gen_t0 = time.monotonic()
        _p_first_tok_t: float | None = None
        _p_tim_last: dict = {}
        _p_usage_final = None
        from core.llm_transport import LiveDecodeTracker as _PlannerLiveDecodeTracker
        _p_live_tracker = _PlannerLiveDecodeTracker()
        async with client.stream(
            "POST",
            f"http://127.0.0.1:{port}/v1/chat/completions",
            json=payload,
        ) as resp:
            if resp.status_code != 200:
                logger.warning("Planner LLM HTTP %d port=%d", resp.status_code, port)
                return "", "", False

            feed_task = asyncio.create_task(_feed_lines(resp))
            wall_start = time.time()
            try:
                while True:
                    try:
                        line = await asyncio.wait_for(line_q.get(), timeout=0.1)
                    except asyncio.TimeoutError:
                        # No line yet — drain heartbeat
                        if heartbeat_fn:
                            try:
                                await heartbeat_fn()
                            except Exception as _e:
                                logger.debug("[PLANNER] heartbeat skipped: %s", _e)
                        if aborted_fn and aborted_fn():
                            break
                        if time.time() - wall_start > wall_timeout:
                            logger.warning("Planner LLM wall-timeout (%.0fs)", wall_timeout)
                            hit_timeout = True
                            break
                        continue

                    # Drain heartbeat after each line
                    if heartbeat_fn:
                        try:
                            await heartbeat_fn()
                        except Exception as _e:
                            logger.debug("[PLANNER] heartbeat skipped: %s", _e)

                    if line is None:
                        break
                    if aborted_fn and aborted_fn():
                        break
                    if time.time() - wall_start > wall_timeout:
                        logger.warning("Planner LLM wall-timeout (%.0fs)", wall_timeout)
                        hit_timeout = True
                        break
                    if not line.startswith("data:"):
                        continue
                    raw_data = line[5:].strip()
                    if raw_data == "[DONE]":
                        break
                    try:
                        chunk_data = json.loads(raw_data)
                    except (ValueError, TypeError):
                        continue
                    if isinstance(chunk_data.get("timings"), dict) and chunk_data["timings"]:
                        _p_tim_last = chunk_data["timings"]
                    _p_usage = chunk_data.get("usage")
                    if _p_usage and _p_usage.get("completion_tokens"):
                        _p_tim = chunk_data.get("timings") or _p_usage.get("timings") or _p_tim_last or {}
                        try:
                            _p_det_ca = ((_p_usage.get("prompt_tokens_details") or {}).get("cached_tokens"))
                            _p_cached = int(_p_det_ca or _p_usage.get("cached_tokens") or (_p_tim.get("cache_n") if isinstance(_p_tim, dict) else 0) or 0)
                        except (AttributeError, TypeError, ValueError, KeyError):
                            _p_cached = 0
                        # TOKEN-DISPLAY-FIX (2026-08-31): llama.cpp reports the pure
                        # thinking tokens under completion_tokens_details.reasoning_tokens.
                        # Passed to the frontend via usage_meta so the thinking block
                        # shows the REAL number instead of the chars/4 estimate.
                        try:
                            _p_reasoning = int(((_p_usage.get("completion_tokens_details") or {}).get("reasoning_tokens")) or 0)
                        except (AttributeError, TypeError, ValueError, KeyError):
                            _p_reasoning = 0
                        _p_ct = int(_p_usage["completion_tokens"])
                        try:
                            _p_tim_ms = float(_p_tim.get("predicted_ms") or 0.0) if isinstance(_p_tim, dict) else 0.0
                        except (TypeError, ValueError):
                            _p_tim_ms = 0.0
                        _p_gen_ms = int(round(_p_tim_ms)) if _p_tim_ms > 0 else int((time.monotonic() - (_p_first_tok_t or _p_gen_t0)) * 1000)
                        try:
                            _p_dtps = float(_p_tim.get("predicted_per_second") or 0.0) if isinstance(_p_tim, dict) else 0.0
                        except (TypeError, ValueError):
                            _p_dtps = 0.0
                        if _p_dtps <= 0 and _p_gen_ms > 0 and _p_ct > 0:
                            _p_dtps = _p_ct / (_p_gen_ms / 1000.0)
                        _p_usage_final = {
                            "completion_tokens": _p_ct,
                            "prompt_tokens": int(_p_usage.get("prompt_tokens") or 0),
                            "cached_tokens": _p_cached,
                            "reasoning_tokens": _p_reasoning,
                            "gen_ms": _p_gen_ms,
                            "decode_tps": round(_p_dtps, 2),
                        }
                        if isinstance(_p_tim, dict):
                            try:
                                _p_ptps = float(_p_tim.get("prompt_per_second") or 0.0)
                                if _p_ptps > 0:
                                    _p_usage_final["prompt_tps"] = round(_p_ptps, 2)
                            except (TypeError, ValueError) as _ptps_err:
                                logger.debug("[Planner] prompt_per_second parse error: %s", _ptps_err)
                    delta = (chunk_data.get("choices") or [{}])[0].get("delta", {})

                    # Field normalization (llama.cpp vs Ollama vs vLLM)
                    think_tok = (
                        delta.get("thinking")
                        or delta.get("reasoning_content")
                        or delta.get("reasoning")
                        or ""
                    )
                    cont_tok = delta.get("content") or ""

                    if not think_tok and not cont_tok:
                        continue
                    if _p_first_tok_t is None:
                        _p_first_tok_t = time.monotonic()

                    # PERF-LIVE-FIX: accumulate chunk chars + throttled ctx_meter
                    _gen_chars += len(think_tok) + len(cont_tok)
                    await _emit_ctx_meter_if_due()
                    if emit_fn:
                        _p_srv_ct = int(_p_usage.get("completion_tokens") or 0) if isinstance(_p_usage, dict) else 0
                        _p_dl = _p_live_tracker.observe(
                            now=time.monotonic(),
                            delta_text=(think_tok or cont_tok),
                            activity=("thinking" if (think_tok or in_think) and not cont_tok else "planning"),
                            server_total_tokens=(_p_srv_ct if _p_srv_ct > 0 else None),
                        )
                        if _p_dl is not None:
                            try:
                                await emit_fn(_p_dl)
                            except (RuntimeError, ValueError, TypeError, OSError) as _e:
                                logger.debug("[PLANNER] decode_live emit skipped: %s", _e)

                    if think_tok:
                        thinking_chunks.append(think_tok)
                        _think_chars += len(think_tok)
                        if emit_fn:
                            try:
                                await emit_fn({"type": "planner_thinking_token", "content": think_tok})
                            except Exception as _e:
                                logger.debug("[PLANNER] thinking token emit skipped: %s", _e)

                    if cont_tok:
                        # Fallback: <think/>-tag detection
                        cont_tok = _tag_start + cont_tok
                        _tag_start = next(_TAG_START_RE.finditer(cont_tok))[0]
                        cont_tok = cont_tok[:len(cont_tok) - len(_tag_start)]
                        if not cont_tok:
                            continue
                        if not in_think:
                            _open_m = re.search(r"<think", cont_tok, re.IGNORECASE)
                            if _open_m:
                                _open_idx = _open_m.start()
                                _pre_plan = cont_tok[:_open_idx]
                                cont_tok = cont_tok[_open_idx:]
                                in_think = True
                                if _pre_plan:
                                    _plan_hold += _pre_plan
                        if in_think:
                            _end_m = re.search(r"</think(?:ing)?>", cont_tok, re.IGNORECASE)
                            _tk_part = cont_tok[:_end_m.end()] if _end_m else cont_tok
                            thinking_chunks.append(_tk_part)
                            _think_chars += len(_tk_part)
                            if emit_fn:
                                try:
                                    await emit_fn({"type": "planner_thinking_token", "content": _tk_part})
                                except Exception as _e:
                                    logger.debug("[PLANNER] thinking token emit skipped: %s", _e)
                            if not _end_m:
                                cont_tok = ""
                            else:
                                in_think = False
                                cont_tok = cont_tok[_end_m.end():]
                        if cont_tok:
                            # PLANNER-OVERRUN-GUARD: withhold a short tail, cut the
                            # plan if the model starts an "Implementation" section.
                            _plan_hold += cont_tok
                            _full_plan = "".join(content_chunks) + _plan_hold
                            _cut = _plan_overrun_index(_full_plan, len("".join(content_chunks)))
                            if _cut is not None:
                                _plan_overrun = True
                                logger.info(
                                    "[Planner] plan overrun cut at %d chars — dropped implementation spill",
                                    _cut,
                                )
                                break
                            if len(_plan_hold) > _PLAN_HOLD_CHARS:
                                _nl = _plan_hold.rfind("\n")
                                if _nl >= 0 and len(_plan_hold) - (_nl + 1) <= _PLAN_HOLD_CHARS:
                                    _seg = _plan_hold[:_nl + 1]
                                    _plan_hold = _plan_hold[_nl + 1:]
                                else:
                                    _seg = _plan_hold[:len(_plan_hold) - _PLAN_HOLD_CHARS]
                                    _plan_hold = _plan_hold[len(_plan_hold) - _PLAN_HOLD_CHARS:]
                                content_chunks.append(_seg)
                                if emit_fn:
                                    try:
                                        await emit_fn({"type": "planner_plan_token", "content": _seg})
                                    except Exception as _e:
                                        logger.debug("[PLANNER] plan token emit skipped: %s", _e)

                    # THINKING-BUDGET-GUARD (2026-08-31): while NO plan content has
                    # started yet and the streamed thinking clearly exceeds the budget,
                    # abort → run_planner falls back to the NT planner. Prevents the
                    # observed "600s thinking loop without plan".
                    if (
                        _think_cap_est > 0
                        and not content_chunks
                        and not _plan_hold.strip()
                        and (_think_chars // 3) > _think_cap_est
                    ):
                        logger.warning(
                            "[Planner] Thinking-Budget-Guard: est=%d tokens (chars=%d) > cap=%d, no content — fallback to NT planner",
                            _think_chars // 3, _think_chars, _think_cap_est,
                        )
                        hit_timeout = True
                        break
            finally:
                try:
                    feed_task.cancel()
                    await feed_task
                except asyncio.CancelledError:
                    pass

            if _p_usage_final and emit_fn:
                if _p_tim_last:
                    try:
                        _p_dtps_l = float(_p_tim_last.get("predicted_per_second") or 0.0)
                        if _p_dtps_l > 0:
                            _p_usage_final["decode_tps"] = round(_p_dtps_l, 2)
                        _p_gms_l = float(_p_tim_last.get("predicted_ms") or 0.0)
                        if _p_gms_l > 0:
                            _p_usage_final["gen_ms"] = int(round(_p_gms_l))
                        if not _p_usage_final.get("cached_tokens") and _p_tim_last.get("cache_n"):
                            _p_usage_final["cached_tokens"] = int(_p_tim_last["cache_n"])
                        _p_ptps_l = float(_p_tim_last.get("prompt_per_second") or 0.0)
                        if _p_ptps_l > 0:
                            _p_usage_final["prompt_tps"] = round(_p_ptps_l, 2)
                        _p_pms_l = float(_p_tim_last.get("prompt_ms") or 0.0)
                        if _p_pms_l > 0:
                            _p_usage_final["prompt_ms"] = round(_p_pms_l, 1)
                    except (TypeError, ValueError) as _tim_err:
                        logger.debug("[Planner] final timings merge failed: %s", _tim_err)
                _p_e2e_ms = int(round(max(0.0, (time.monotonic() - _p_gen_t0) * 1000.0)))
                if _p_e2e_ms > 0:
                    _p_usage_final["e2e_ms"] = _p_e2e_ms
                try:
                    await emit_fn({"type": "usage_meta", "phase": "planner", **_p_usage_final})
                except Exception as _e:
                    logger.debug("[PLANNER] usage_meta emit skipped: %s", _e)

            if not in_think:
                _plan_hold += _tag_start
            # Flush the withheld tail (kept back for the overrun guard) — unless
            # the plan was cut at an implementation overrun.
            if _plan_hold:
                if not _plan_overrun:
                    content_chunks.append(_plan_hold)
                    if emit_fn:
                        try:
                            await emit_fn({"type": "planner_plan_token", "content": _plan_hold})
                        except Exception as _e:
                            logger.debug("[PLANNER] held plan token emit skipped: %s", _e)
                _plan_hold = ""

    thinking_text = "".join(thinking_chunks).strip()
    thinking_text = re.sub(r"</?think(?:ing)?>", "", thinking_text, flags=re.IGNORECASE).strip()
    content_text = re.sub(r"<think(?:ing)?>[\s\S]*?(?:</think(?:ing)?>|$)", "", "".join(content_chunks), flags=re.DOTALL | re.IGNORECASE).strip()

    return thinking_text, content_text, hit_timeout


# ═══════════════════════════════════════════════════════════════════════════════
#  CONNECT-RECOVERY (2026-08-31): heal phantom/stale ports yourself
# ═══════════════════════════════════════════════════════════════════════════════
# Observed live: planner POST to planner_port raised httpx.ConnectError even
# though the slot manager reported the model as "loaded" (port was dead). The
# agentic tool loop had evict+ensure_loaded+retry for this; the planner had
# NOTHING — a single dead port killed the whole planner phase. Here we add the
# same resilience: ConnectError -> evict + reload (fresh port) -> retry.

async def _planner_refresh_port(
    model: str, port: int, num_ctx: int, *, use_thinking: bool = False, vision: bool = False,
) -> int:
    """Evict + reload the planner model after a dead port. Returns a fresh port."""
    try:
        from backend.llama_server_manager import manager as _lsm_p
        try:
            await _lsm_p.evict(model)
        except (ImportError, OSError, RuntimeError) as _e:
            logger.debug("[PLANNER] evict after planner failed: %s", _e)
        if use_thinking:
            from backend.manager_load import set_reasoning_override as _set_pr_ro
            _set_pr_ro(_lsm_p, model, True)
        _new_port = await _lsm_p.ensure_loaded(
            model, num_ctx=num_ctx or 0, n_parallel=1,
        )
        return int(_new_port or port)
    except Exception:
        return port


async def _llm_stream_retry(
    model: str,
    port: int,
    messages: list[dict],
    *,
    max_retries: int = 2,
    num_ctx: int = 0,
    aborted_fn=None,
    **kwargs,
) -> tuple[str, str, bool]:
    """_llm_stream with ConnectError recovery.

    Only ConnectError is retried (server unreachable) — no mid-stream retry
    (ReadError/ReadTimeout), to avoid token duplicates. On each retry the port
    is refreshed via evict+ensure_loaded.
    """
    for _attempt in range(max_retries + 1):
        if aborted_fn and aborted_fn():
            return "", "", False
        try:
            return await _llm_stream(
                model, port, messages, aborted_fn=aborted_fn, **kwargs
            )
        except httpx.ConnectError:
            if _attempt >= max_retries:
                logger.warning(
                    "[Planner] ConnectError after %d retries (%s) — port %d stays dead.",
                    _attempt, model, port,
                )
                raise
            logger.warning(
                "[Planner] ConnectError on port %d — evict+reload (%s), retry %d/%d",
                port, model, _attempt + 1, max_retries,
            )
            port = await _planner_refresh_port(model, port, num_ctx)
    return "", "", False


# ═══════════════════════════════════════════════════════════════════════════════
# ═══════════════════════════════════════════════════════════════════════════════

def _should_inject_prompt_think_tags(model_name: str) -> bool:
    """Return True only when the model relies on /think /no_think prompt tags.

    Models with a Jinja chat template (`jinja: true` in profile or GGUF metadata
    containing `enable_thinking`) consume `chat_template_kwargs.enable_thinking`
    natively without needing system-prompt tag injection.
    """
    try:
        from model_configs.models_registry import is_jinja
        if is_jinja(model_name) is True:
            return False
    except (ImportError, AttributeError, TypeError, ValueError) as _exc:
        logger.debug("planner jinja lookup skipped for %s: %s", model_name, _exc)
    try:
        from backend.gguf_meta import read_gguf_metadata
        _meta = read_gguf_metadata(model_name)
        if _meta.get("has_chat_template") and "enable_thinking" in str(_meta.get("chat_template") or ""):
            return False
    except (ImportError, OSError, AttributeError, TypeError, ValueError) as _exc:
        logger.debug("planner gguf_meta lookup skipped for %s: %s", model_name, _exc)
    return True


def _apply_sampler_to_payload(payload: dict, sampler: dict | None) -> None:
    """Copy resolved sampling params (excluding temperature, set by caller) into payload."""
    if not sampler or not isinstance(sampler, dict):
        return
    for _k in (
        "top_p", "top_k", "min_p", "presence_penalty",
        "repeat_penalty", "repetition_penalty", "cache_prompt", "reasoning_effort",
    ):
        if _k in sampler and sampler[_k] is not None:
            payload[_k] = sampler[_k]
    if sampler.get("seed") is not None:
        payload["seed"] = int(sampler["seed"])


def _resolve_planner_sampling(
    model_name: str,
    use_thinking: bool,
    settings: dict | None,
    *,
    fallback_temp: float,
) -> tuple[float, dict]:
    """Resolve (temp, sampler) for planner calls; honors model JSON / UI overrides."""
    from core.model_sampling import (
        get_sampling_profile,
        resolve_planner_effort_settings,
        resolve_presence_penalty,
        resolve_reasoning_effort,
        _registry_sampling,
        _settings_sampling_override,
        _select_override_mode_dict,
    )
    settings = resolve_planner_effort_settings(settings)
    _mode = "sampling_thinking_code" if use_thinking else "sampling_text"
    smp = get_sampling_profile(model_name, thinking=use_thinking, settings=settings, mode=_mode)
    smp["presence_penalty"] = resolve_presence_penalty(
        smp, model_name, thinking=use_thinking, settings=settings, mode=_mode,
    )
    _resolved_eff = resolve_reasoning_effort(
        settings, smp, thinking=use_thinking, model_name=model_name,
    )
    if _resolved_eff:
        smp["reasoning_effort"] = _resolved_eff
    else:
        smp.pop("reasoning_effort", None)
    has_explicit_temp = False
    for layer in (_settings_sampling_override(model_name, settings), _registry_sampling(model_name)):
        sub = _select_override_mode_dict(layer, _mode, use_thinking)
        if (sub and "temperature" in sub) or ("temperature" in layer and not isinstance(layer["temperature"], dict)):
            has_explicit_temp = True
            break
    temp = float(smp["temperature"]) if (has_explicit_temp and smp.get("temperature") is not None) else fallback_temp
    return temp, smp


def _resolve_planner_max_tokens(settings: dict | None, planner_ctx: int) -> int:
    _s = settings or {}
    try:
        _cfg = int(_s.get("duo_planner_max_tokens", 0) or 0)
    except (TypeError, ValueError):
        _cfg = 0
    _ctx = max(1, int(planner_ctx or 0))
    if _cfg > 0:
        from core.model_sampling import (
            normalize_reasoning_effort as _norm_pm_re,
            resolve_effort_max_tokens as _res_pm_tok,
        )
        _scaled = _res_pm_tok(
            _cfg,
            _norm_pm_re(_s.get("reasoning_effort")),
            thinking=True,
            ctx_tokens=_ctx,
        )
        return min(_scaled, _ctx)
    return _ctx


# ═══════════════════════════════════════════════════════════════════════════════
#  MAIN ENTRY: run_planner()
# ═══════════════════════════════════════════════════════════════════════════════

async def run_planner(
    *,
    task:                 str,
    user_goal:            str = "",
    explore_ctx:          str,
    planner_model:        str,
    planner_port:         int,
    step_cap:             int = 20,
    use_thinking:         bool = True,
    chunking:             bool = True,
    thinking_budget:      int = 0,
    max_output_tokens:    int = 2048,
    planner_ctx:          int = 8192,
    websearch_available:  bool = False,
    settings:             dict | None = None,
    aborted_fn:           Callable[[], bool] | None = None,
    emit_fn:              Callable[[dict], Awaitable[None]] | None = None,
    heartbeat_fn:         Callable[[], Awaitable[None]] | None = None,
    images:               list | None = None,
    sees_images:          bool = False,
    coder_sees_images:    bool = False,
) -> PlannerResult:


    settings = settings or {}
    from core.model_sampling import (
        is_positive_effort as _plan_is_pos_re,
        model_supports_thinking as _plan_mst,
        normalize_reasoning_effort as _norm_plan_re,
        resolve_planner_effort_settings as _res_plan_cfg,
    )
    settings = _res_plan_cfg(settings)
    _p_user_eff = _norm_plan_re(settings.get("reasoning_effort"))
    _p_supports = _plan_mst(planner_model)
    if not _p_supports or _p_user_eff == "none":
        use_thinking = False
    elif _plan_is_pos_re(_p_user_eff):
        use_thinking = True
    result = PlannerResult(
        planner_model=planner_model,
        used_thinking=use_thinking,
        step_limit=step_cap,
        planner_id=str(uuid.uuid4()),
    )

    _planner_max_tokens = _resolve_planner_max_tokens(settings, planner_ctx)

    if aborted_fn and aborted_fn():
        return result

    # ── 1. Prompt generation ────────────────────────────────────────────────
    if not chunking:
        _planner_sys = make_planner_analysis_sys(model_name=planner_model)
    elif use_thinking:
        _planner_sys = make_thinking_planner_sys(step_cap, model_name=planner_model)
    else:
        _planner_sys = make_planner_sys(step_cap)
    if sees_images:
        # VISION NOTE (2026-10-04, review fix): the text depends on what the
        # CODER gets - the old version always claimed "the coder CANNOT see
        # them", wrong when the plan routes raw images to the coder too.
        if coder_sees_images:
            _planner_sys += (
                "\n\n[VISION] The user attached image(s) to this task and they are "
                "visible to you. Base the plan on what the images actually show.")
        else:
            _planner_sys += (
                "\n\n[VISION] The user attached image(s) to this task and they are "
                "visible to you - but the coder CANNOT see them, so the plan must "
                "describe every visual detail the implementation needs.")

    _planner_user = build_planner_user_prompt(
        task,
        explore_ctx,
        max_task_chars=2600,
        max_ctx_chars=80000,
        websearch_available=websearch_available,
        caps=compute_char_caps(planner_ctx, overrides=(settings or {}).get("duo_caps")),
    )
    result.context_trimmed = (
        "[planner context truncated]" in _planner_user
        or "[planner context trimmed]" in _planner_user
        or "[planner omitted" in _planner_user
    )

    # ── 3. LLM call ────────────────────────────────────────────────────────
    _plan_thinking = ""
    _plan_content = ""
    _used_fallback = False
    _fallback_reason = ""

    # chat_template_kwargs.enable_thinking in the payload (_apply_thinking_fields below).
    _inject_think_tags = _should_inject_prompt_think_tags(planner_model)
    _sys_prompt = _planner_sys
    if _inject_think_tags:
        if use_thinking:
            if "/think" not in _sys_prompt:
                _sys_prompt = "/think\n" + _sys_prompt
        else:
            if "/no_think" not in _sys_prompt:
                _sys_prompt = _sys_prompt.rstrip() + "\n/no_think"

    _messages = [
        {"role": "system", "content": _sys_prompt},
        {"role": "user",   "content": _planner_user},
    ]
    if images:
        # PLANNER RAW IMAGES (2026-10-01): a vision-capable planner gets the
        # attached images as OpenAI content parts on its user message
        from core.duo_helpers import attach_images_to_last_user
        _messages = attach_images_to_last_user(_messages, images)

    _wall_timeout = float(settings.get("duo_planner_thinking_timeout_s", 600.0))
    if use_thinking:
        from core.model_sampling import effort_ratio as _plan_eff_ratio
        _p_eff_r = _plan_eff_ratio(_p_user_eff) or 0.0  # a custom number counts like its level
        if _p_eff_r >= 0.9:
            _wall_timeout = max(_wall_timeout, 2400.0)
        elif _p_eff_r >= 0.7:
            _wall_timeout = max(_wall_timeout, 1200.0)

    if use_thinking:
        # ── Thinking Planner (Streaming) ──────────────────────────────────────
        try:
            try:
                _budget_setting = int(settings.get("duo_planner_thinking_budget", 0) or 0)
            except (TypeError, ValueError):
                _budget_setting = 0
            if thinking_budget > 0:
                _eff_think_budget = thinking_budget
            else:
                _eff_think_budget = max(0, _budget_setting)
            _p_temp, _p_smp = _resolve_planner_sampling(
                planner_model, True, settings, fallback_temp=0.2,
            )
            from core.model_sampling import resolve_effort_max_tokens as _res_plan_eff_tok
            from utils.token import estimate_ctx_tokens as _plan_est_ctx
            _plan_in_est = int(_plan_est_ctx(_messages) * 1.1)
            _plan_round_max_tok = _res_plan_eff_tok(
                max_output_tokens + _eff_think_budget,
                _p_user_eff,
                thinking=True,
                ctx_tokens=planner_ctx,
                input_tokens=_plan_in_est,
                explicit_thinking_budget=_eff_think_budget,
            )
            _plan_thinking, _plan_content, _hit_timeout = await _llm_stream_retry(
                planner_model,
                planner_port,
                _messages,
                temp=_p_temp,
                # OUTPUT-LIMIT-POLICY (0.99.2): max_tokens = min(output+budget,
                # min(setting, planner_ctx). The wall timeout protects time-wise.
                max_tokens=min(_plan_round_max_tok, _planner_max_tokens),
                read_timeout=_wall_timeout,
                emit_fn=emit_fn,
                aborted_fn=aborted_fn,
                wall_timeout=_wall_timeout,
                heartbeat_fn=heartbeat_fn,
                thinking_budget=_eff_think_budget,
                use_thinking=True,
                ctx_limit=planner_ctx,
                num_ctx=planner_ctx,
                sampler=_p_smp,
            )
            if _hit_timeout:
                _used_fallback = True
                _fallback_reason = "thinking_planner_wall_timeout"
                if emit_fn:
                    try:
                        await emit_fn({"type": "status",
                            "content": "Thinking planner aborted (timeout/budget limit) - falling back to NT planner"})
                    except Exception as _e:
                        logger.debug("[PLANNER] abort status emit skipped: %s", _e)
        except Exception as e:
            logger.error("[Planner] Thinking LLM error: %s", e, exc_info=True)
            _used_fallback = True
            _fallback_reason = f"thinking_llm_error: {type(e).__name__}"

        # Empty output -> retry with Non-Thinking prompt.
        if not _plan_content:
            if emit_fn:
                try:
                    await emit_fn({"type": "status",
                        "content": "Thinking planner: empty output - retry with non-thinking prompt"})
                except Exception as _e:
                    logger.debug("[PLANNER] empty-output status emit skipped: %s", _e)
            _nt_sys = make_planner_sys(step_cap)
            if _inject_think_tags and "/no_think" not in _nt_sys:
                _nt_sys = _nt_sys.rstrip() + "\n/no_think"
            _nt_messages = [
                {"role": "system", "content": _nt_sys},
                {"role": "user",   "content": _planner_user},
            ]
            if images:
                from core.duo_helpers import attach_images_to_last_user
                _nt_messages = attach_images_to_last_user(_nt_messages, images)
            _nt_timeout = float(settings.get("duo_soft_planner_wall_timeout_s", 180))
            _nt_retry_settings = dict(settings, reasoning_effort="none", planner_reasoning_effort="none")
            _nt_temp, _nt_smp = _resolve_planner_sampling(
                planner_model, False, _nt_retry_settings, fallback_temp=0.1,
            )
            try:
                _plan_thinking2, _plan_content2, _ = await _llm_stream_retry(
                    planner_model,
                    planner_port,
                    _nt_messages,
                    temp=_nt_temp,
                    # OUTPUT-LIMIT-POLICY (0.99.2): max_tokens = _planner_max_tokens
                    # (includes min(setting, planner_ctx)).
                    max_tokens=_planner_max_tokens,
                    read_timeout=_nt_timeout,
                    emit_fn=emit_fn,
                    aborted_fn=aborted_fn,
                    wall_timeout=_nt_timeout,
                    heartbeat_fn=heartbeat_fn,
                    ctx_limit=planner_ctx,
                    num_ctx=planner_ctx,
                    sampler=_nt_smp,
                )
                if _plan_content2:
                    _plan_content = _plan_content2
                else:
                    _used_fallback = True
                    _fallback_reason = "nt_retry_empty"
            except Exception as e:
                logger.warning("[Planner] NT Retry error: %s (%s)", e or "(no message)", type(e).__name__, exc_info=True)
                _used_fallback = True
                _fallback_reason = f"nt_retry_error: {type(e).__name__}"

        # Last resort: extract structured steps from thinking (never copy raw
        # thinking prose into _plan_content where it could reach the coder).
        if not _plan_content and _plan_thinking:
            _goal_for_fb = str(user_goal or task or "")
            _fb_steps, _fb_mode, _ = parse_planner_output(
                _plan_thinking[:6000], step_cap=step_cap, goal=_goal_for_fb,
            )
            if _fb_steps:
                _plan_content = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(_fb_steps))
                logger.warning(
                    "[Planner] Empty content - distilled %d step(s) from think block (mode=%s, fallback=%s)",
                    len(_fb_steps), _fb_mode, _fallback_reason or "none",
                )
            else:
                logger.warning(
                    "[Planner] Empty content and no structured steps in think block (%d chars, fallback=%s)",
                    len(_plan_thinking), _fallback_reason or "none",
                )

    else:
        # ── Non-Thinking Planner (Streaming) ──────────────────────────────────
        _nt_timeout = float(settings.get("duo_soft_planner_wall_timeout_s", 300))
        _nt_temp, _nt_smp = _resolve_planner_sampling(
            planner_model, False, settings, fallback_temp=0.1,
        )
        try:
            _plan_thinking, _plan_content, _ = await _llm_stream_retry(
                planner_model,
                planner_port,
                _messages,
                temp=_nt_temp,
                # OUTPUT-LIMIT-POLICY (0.99.2): max_tokens = _planner_max_tokens
                # (includes min(setting, planner_ctx)).
                max_tokens=_planner_max_tokens,
                read_timeout=_nt_timeout,
                emit_fn=emit_fn,
                aborted_fn=aborted_fn,
                wall_timeout=_nt_timeout,
                heartbeat_fn=heartbeat_fn,
                ctx_limit=planner_ctx,
                num_ctx=planner_ctx,
                sampler=_nt_smp,
            )
        except Exception as e:
            logger.error("[Planner] NT LLM error: %s", e, exc_info=True)
            _used_fallback = True
            _fallback_reason = f"nt_llm_error: {type(e).__name__}"

    # ── 4. Output-Parsing & Validation ───────────────────────────────────────
    _raw_output = _plan_content or ""
    if not _raw_output:
        _used_fallback = True
        _fallback_reason = _fallback_reason or "empty_plan_output"

    if _raw_output:
        # THE FILTER NEEDS THE USER REQUEST, not the enriched planner task:
        # the caller adds project/follow-up context that mentions "project",
        # which would switch the scaffold allow-list on (live 2026-10-26).
        _goal_for_guard = str(user_goal or task or "")
        subtasks, parse_mode, quality_meta = parse_planner_output(
            _raw_output, step_cap=step_cap, goal=_goal_for_guard)
        if (subtasks and not (quality_meta or {}).get("scaffold_dropped")
                and not (quality_meta or {}).get("scaffold_replaced")
                and any(w in " ".join(map(str, subtasks)).lower()
                        for w in _SCAFFOLD_WORDS)):
            logger.warning(
                "[PLANNER-SCAFFOLD] steps look like scaffolding but nothing was "
                "dropped: allow=%s goal=%r", goal_allows_scaffold(_goal_for_guard),
                _goal_for_guard[:140])
        result.subtasks = subtasks
        result.parse_mode = parse_mode
        result.plan_guard = quality_meta
        # PARSE DIAGNOSIS (2026-10-07, live test1 run: planner answered with
        # 2109 thinking chars and ZERO parsed subtasks - no log showed the
        # raw text, so the format mismatch was invisible):
        _red = lambda _t: re.sub(
            r"(ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}"
            r"|\d{8,10}:AA[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{16,}"
            r"|hf_[A-Za-z0-9]{20,}|xox[bap]-[A-Za-z0-9-]{10,})",
            "***", str(_t or ""))
        logger.info(
            "[PLANNER-PARSE] mode=%s subtasks=%d content_chars=%d thinking_chars=%d "
            "content_head=%r thinking_head=%r",
            parse_mode, len(subtasks), len(_raw_output),
            len(_plan_thinking or ""),
            _red(str(_raw_output)[:300]), _red(str(_plan_thinking or "")[:200]))

        if quality_meta.get("repetitive_reject"):
            if emit_fn:
                try:
                    await emit_fn({"type": "status",
                        "content": "Planner plan rejected (repetitive chunks). Use a normal coder run."})
                except Exception as _e:
                    logger.debug("[PLANNER] reject status emit skipped: %s", _e)
        elif (quality_meta.get("dropped_invalid", 0) + quality_meta.get("dropped_conflict", 0)) > 0:
            if emit_fn:
                try:
                    await emit_fn({"type": "status",
                        "content": "Planner plan cleaned: conflicting/invalid chunks removed."})
                except Exception as _e:
                    logger.debug("[PLANNER] clean status emit skipped: %s", _e)

        if not subtasks and not _used_fallback:
            _used_fallback = True
            _fallback_reason = str(quality_meta.get("reason") or "empty_or_unstructured_plan")

    result.thinking = _strip_toolcall_markup(_plan_thinking)
    result.used_fallback = _used_fallback
    result.fallback_reason = _fallback_reason
    result.plan_content = _strip_toolcall_markup(_raw_output)

    return result


# ═══════════════════════════════════════════════════════════════════════════════
#  IN-LOOP PLANNER: run_inloop_planner()
# ═══════════════════════════════════════════════════════════════════════════════

async def run_inloop_planner(
    *,
    task:                 str,
    explore_ctx:          str,
    planner_model:        str,
    planner_port:         int,
    step_cap:             int = 20,
    use_thinking:         bool = True,
    thinking_budget:      int = 0,
    max_output_tokens:    int = 2048,
    planner_ctx:          int = 8192,
    websearch_available:  bool = False,
    settings:             dict | None = None,
    aborted_fn:           Callable[[], bool] | None = None,
    emit_fn:              Callable[[dict], Awaitable[None]] | None = None,
) -> tuple[str, str, bool]:
    """
    In-loop planner for the agentic tool-call cycle.

    Non-streaming LLM call with polling heartbeats.

    Returns: (plan_text, plan_thinking, used_fallback)
    """
    settings = settings or {}
    from core.model_sampling import (
        is_positive_effort as _inloop_is_pos_re,
        model_supports_thinking as _inloop_mst,
        normalize_reasoning_effort as _norm_inloop_re,
        resolve_planner_effort_settings as _res_inloop_cfg,
    )
    settings = _res_inloop_cfg(settings)
    _inloop_max_tokens = _resolve_planner_max_tokens(settings, planner_ctx)
    _inloop_user_eff = _norm_inloop_re(settings.get("reasoning_effort"))
    _inloop_supports = _inloop_mst(planner_model)
    if not _inloop_supports or _inloop_user_eff == "none":
        use_thinking = False
    elif _inloop_is_pos_re(_inloop_user_eff):
        use_thinking = True

    _plan_user_msg = build_planner_user_prompt(
        task,
        explore_ctx,
        max_task_chars=2200,
        max_ctx_chars=80000,
        websearch_available=websearch_available,
        caps=compute_char_caps(planner_ctx, overrides=settings.get("duo_caps")),
    )

    _inloop_plan_sys = (
        make_thinking_planner_sys(step_cap, model_name=planner_model)
        if use_thinking
        else make_planner_sys(step_cap)
    )
    if _should_inject_prompt_think_tags(planner_model):
        if use_thinking:
            if "/think" not in _inloop_plan_sys:
                _inloop_plan_sys = "/think\n" + _inloop_plan_sys
        else:
            if "/no_think" not in _inloop_plan_sys:
                _inloop_plan_sys = _inloop_plan_sys.rstrip() + "\n/no_think"

    try:
        _inloop_budget_setting = int(settings.get("duo_planner_thinking_budget", 0) or 0)
    except (TypeError, ValueError):
        _inloop_budget_setting = 0
    if not use_thinking:
        _inloop_eff_budget = 0
    elif thinking_budget > 0:
        _inloop_eff_budget = thinking_budget
    else:
        _inloop_eff_budget = max(0, _inloop_budget_setting)
    _inloop_temp, _inloop_smp = _resolve_planner_sampling(
        planner_model, use_thinking, settings, fallback_temp=0.3,
    )
    from core.model_sampling import resolve_effort_max_tokens as _res_inloop_eff_tok
    from utils.token import estimate_ctx_tokens as _inloop_est_ctx
    _inloop_in_est = int(_inloop_est_ctx([
        {"role": "system", "content": _inloop_plan_sys},
        {"role": "user", "content": _plan_user_msg},
    ]) * 1.1)
    _inloop_round_max_tok = _res_inloop_eff_tok(
        max_output_tokens + _inloop_eff_budget,
        str(settings.get("reasoning_effort") or "auto"),
        thinking=bool(use_thinking),
        ctx_tokens=planner_ctx,
        input_tokens=_inloop_in_est,
        explicit_thinking_budget=_inloop_eff_budget,
    )
    _plan_payload = {
        "model":    planner_model,
        "messages": [
            {"role": "system", "content": _inloop_plan_sys},
            {"role": "user",   "content": _plan_user_msg},
        ],
        "stream":          False,
        "temperature":     _inloop_temp,
        "max_tokens":      min(_inloop_round_max_tok, _inloop_max_tokens),
    }
    _apply_sampler_to_payload(_plan_payload, _inloop_smp)
    _plan_payload["cache_prompt"] = False
    _apply_thinking_fields(
        _plan_payload, use_thinking, _inloop_eff_budget,
        reasoning_effort=str(_inloop_smp.get("reasoning_effort") or ""),
    )

    # DEBUG-DUMP (task: dump instrumentation): the in-loop planner request,
    # gated by Setting debug_dump_request (role "planner" in the filename).
    try:
        from core.telemetry import dump_request as _p_dump, should_dump as _p_should
        if _p_should(settings):
            _p_dump("planner", "inloop-planner", _plan_payload.get("messages"),
                    _plan_payload.get("tools"))
    except (ImportError, OSError, TypeError, ValueError) as _e:
        logger.debug("[PLANNER] prompt dump skipped: %s", _e)

    _inloop_read_timeout = 600.0
    if use_thinking:
        from core.model_sampling import effort_ratio as _inloop_eff_ratio
        _il_eff_r = _inloop_eff_ratio(_inloop_user_eff) or 0.0  # a custom number counts like its level
        if _il_eff_r >= 0.9:
            _inloop_read_timeout = max(_inloop_read_timeout, 2400.0)
        elif _il_eff_r >= 0.7:
            _inloop_read_timeout = max(_inloop_read_timeout, 1200.0)
    _plan_resp = None
    _plan_err_last = None

    if aborted_fn and aborted_fn():
        return "", "", True

    for _plan_attempt in range(2):
        if aborted_fn and aborted_fn():
            return "", "", True
        try:
            async with httpx.AsyncClient(
                limits=httpx.Limits(max_connections=2, max_keepalive_connections=1),
                timeout=httpx.Timeout(connect=10.0, read=_inloop_read_timeout, write=10.0, pool=5.0),
            ) as _plan_client:
                _inloop_post_task = asyncio.ensure_future(
                    _plan_client.post(
                        f"http://127.0.0.1:{planner_port}/v1/chat/completions",
                        json=_plan_payload,
                        timeout=httpx.Timeout(connect=10.0, read=_inloop_read_timeout, write=10.0, pool=5.0),
                    )
                )
                _inloop_hb_elapsed = 0
                while not _inloop_post_task.done():
                    if aborted_fn and aborted_fn():
                        _inloop_post_task.cancel()
                        await asyncio.gather(_inloop_post_task, return_exceptions=True)
                        return "", "", True
                    try:
                        await asyncio.wait_for(
                            asyncio.shield(_inloop_post_task), timeout=1.0
                        )
                    except asyncio.TimeoutError:
                        if aborted_fn and aborted_fn():
                            _inloop_post_task.cancel()
                            await asyncio.gather(_inloop_post_task, return_exceptions=True)
                            return "", "", True
                        _inloop_hb_elapsed += 1
                        if emit_fn:
                            try:
                                await emit_fn({
                                    "type": "status",
                                    "content": f"Planning in progress... {_inloop_hb_elapsed}s",
                                })
                            except Exception as _e:
                                logger.debug("[PLANNER] inloop heartbeat emit skipped: %s", _e)
                _plan_resp = _inloop_post_task.result()
            _plan_err_last = None
            break
        except Exception as _plan_post_err:
            _plan_err_last = _plan_post_err
            if aborted_fn and aborted_fn():
                return "", "", True
            if _plan_attempt == 0:
                if emit_fn:
                    try:
                        _pe_name = type(_plan_post_err).__name__
                        _pe_msg = (str(_plan_post_err).strip() or repr(_plan_post_err))[:120]
                        await emit_fn({
                            "type": "status",
                            "content": f"Thinking-plan retry after {_pe_name}" + (f": {_pe_msg}" if _pe_msg else ""),
                        })
                    except Exception as _e:
                        logger.debug("[PLANNER] retry status emit skipped: %s", _e)
                await asyncio.sleep(1.5)
                if aborted_fn and aborted_fn():
                    return "", "", True
                continue
            raise

    if _plan_resp is None:
        if _plan_err_last is not None:
            raise _plan_err_last
        _fb = fallback_planner_steps(task, max_steps=max(3, min(6, step_cap)))
        return _fb, "", True

    if _plan_resp.status_code == 200:
        _plan_data = _plan_resp.json()
        _plan_msg  = (_plan_data.get("choices") or [{}])[0].get("message", {})
        _plan_raw = _plan_msg.get("content") or ""
        _think_m = re.search(r"<think(?:ing)?>([\s\S]*?)</think(?:ing)?>", _plan_raw, re.IGNORECASE)
        _plan_thinking = _think_m.group(1).strip() if _think_m else ""
        if not _plan_thinking:
            _plan_thinking = str(
                _plan_msg.get("reasoning_content")
                or _plan_msg.get("thinking")
                or _plan_msg.get("reasoning")
                or ""
            ).strip()
        _plan_text = re.sub(r"<think(?:ing)?>[\s\S]*?</think(?:ing)?>", "", _plan_raw, flags=re.IGNORECASE).strip()

        # PLAN-TOOLMARK-GUARD (2026-09-02): tool-calling-trained models (e.g.
        # lfm2.5) sometimes emit <|tool_call_start|>[read(path=...)] markup in
        # the PLANNER, which has NO tools. Strip it so it can never become a
        # bogus "plan" (this caused empty/broken plan blocks + coder loops).
        _plan_text0 = _plan_text
        _plan_text = re.sub(r"<\|tool_call_start\|>[\s\S]*?(?:<\|tool_call_end\|>|$)", "", _plan_text, flags=re.IGNORECASE)
        _plan_text = re.sub(r"<\|tool_call_(?:start|end)\|?>", "", _plan_text, flags=re.IGNORECASE)
        _plan_text = re.sub(r"\[\s*[a-zA-Z_]+\s*\([^)]*\)\s*\]", "", _plan_text)
        _plan_text = _plan_text.strip()
        if _plan_text != _plan_text0:
            logger.warning(
                "[PLAN-TOOLMARK-GUARD] stripped tool-call markup (%d chars -> %d)",
                len(_plan_text0), len(_plan_text),
            )

        # Distilled <think/> Fallback — extract only structured steps from
        # thinking so raw thinking prose never leaks into _plan_text / coder.
        if not _plan_text and _plan_thinking:
            _fb_steps, _fb_mode, _ = parse_planner_output(
                _plan_thinking[:6000], step_cap=step_cap, goal=task,
            )
            if _fb_steps:
                _plan_text = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(_fb_steps))
                logger.info(
                    "Distilled <think/>-Fallback activated | %d step(s) from thinking block (%d chars, mode=%s)",
                    len(_fb_steps), len(_plan_thinking), _fb_mode,
                )

        if not _plan_text:
            _plan_text = fallback_planner_steps(task, max_steps=max(3, min(6, step_cap)))
            logger.warning("Planner exhausted - using LLM-generated fallback steps")
            return _plan_text, _plan_thinking, True

        return _plan_text, _plan_thinking, False
    else:
        logger.warning("Thinking-Planning-Step HTTP %d", _plan_resp.status_code)
        _fb = fallback_planner_steps(task, max_steps=max(3, min(6, step_cap)))
        return _fb, "", True


# PLAN-STEP-TITLE (2026-09-17): display-side parser for a raw planner step
# line: file: is mandatory, ALL other fields are free-form pipe segments (the
# contract wants touch:/decision:, small models emit read:/fix:/... — all
# accepted as intent text).
_STEP_DISPLAY_RE = re.compile(
    r"^\s*(?:\d+[\.\)]\s*)?file:\s*(?P<file>[^|]+?)\s*(?:\|\s*(?P<rest>.*?))?\s*$"
)
_STEP_INTENT_KEYS = ("touch", "decision", "read", "fix", "change", "action", "implement")


def derive_step_title(raw: str, max_len: int = 110) -> str:
    """Concise, human-readable display title for one planner step line.

    The raw step is a pipe-field contract ("1. file: src/x.py | touch: Foo.bar
    | decision: add hook | risk: signature break") — fine as the coder
    contract, unreadable as a UI task title. Returns "<file>: <intent text>"
    (intent = first touch/decision/read-style field), with sensible fallbacks.
    DISPLAY ONLY: callers must keep shipping the raw line to the coder.
    """
    s = str(raw or "").strip()
    m = _STEP_DISPLAY_RE.match(s)
    if not m:
        return (s[:max_len] + "…") if len(s) > max_len else s
    file_part = m.group("file").strip().rstrip(".,;")
    intent = ""
    fallback_intent = ""
    # INTENT-PRIORITY (2026-09-21): known keys first; then the FIRST unknown
    # non-risk segment. Planners invent their own verbs ("modify:", "update:")
    # — the fixed whitelist stamped five identical "Implement changes to
    # index.html" titles over five distinct steps (live: FPS-optimization
    # plan with "| modify: canvas resolution …" lines). risk is last resort.
    for part in (m.group("rest") or "").split("|"):
        k, _, v = part.partition(":")
        v = v.strip()
        if not v:
            continue
        if k.strip().lower() in _STEP_INTENT_KEYS:
            intent = v
            break
        if not fallback_intent and k.strip().lower() != "risk":
            fallback_intent = v
    if not intent:
        intent = fallback_intent
    if not intent:
        for part in (m.group("rest") or "").split("|"):
            k, _, v = part.partition(":")
            if k.strip().lower() == "risk" and v.strip():
                intent = v.strip()
                break
    if file_part and intent:
        title = f"{file_part}: {intent}"
    elif file_part:
        # FALLBACK-TITLE (2026-09-20): small planners emit free-form rest
        # text without a recognized intent key ("1. file: index.html — make
        # the canvas responsive to full HD screens"). Use that text as the
        # intent instead of stamping every step with the same generic
        # "Implement changes to <file>" (live: six identical task titles).
        _loose = re.sub(
            r"^(?:implement\s+changes?\s*(?:to|for|in)?\s*(?:to|for|in)?\s*[:\-]?\s*|implement\s+[:\-]?\s*)",
            "", (m.group("rest") or "").strip(), flags=re.IGNORECASE)
        _loose = _loose.strip(" |:–-")
        if _loose:
            title = f"{file_part}: {_loose[:64]}"
        else:
            title = f"Implement changes to {file_part}"
    else:
        title = s
    return (title[:max_len] + "…") if len(title) > max_len else title
