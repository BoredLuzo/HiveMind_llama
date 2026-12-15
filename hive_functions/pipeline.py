from __future__ import annotations
import asyncio
import json
import re
import time
import uuid
import logging
from dataclasses import dataclass
from typing import Any

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    _rich_available = True
except ImportError:
    _rich_available = False
    Console = Panel = Table = None  # type: ignore

import sys
import os

_this_dir = os.path.dirname(os.path.abspath(__file__))
_root_dir = os.path.dirname(_this_dir)

if _root_dir not in sys.path:
    sys.path.insert(0, _root_dir)
# Lazy import: make_client is only needed when Pipeline is instantiated.
# Top-level import triggers backend connection setup at module load time,
# which is unnecessary when server.py only uses Pipeline as a config container.
from hive_functions.prompts import PROMPTS, AGENT_ROLES
from hive_functions.memory import Memory
from infra.config import (
    MAX_ITERATIONS, SESSIONS_DIR,
    MODEL_ANALYST, MODEL_REFINER, MODEL_CRITIC,
    MODEL_SYNTHESIZER, MODEL_DIRECT, MODEL_JUDGE,
)

_log = logging.getLogger("hivemind.pipeline")

console = Console() if (_rich_available and Console is not None) else None

SELF_TRIGGERS = [
    "what are you", "how do you work", "describe yourself",
    "what can you do", "what is hivemind", "what are you built from",
    "who are you", "introduce yourself",
    "was bist du", "wer bist du", "wie funktionierst du", "erkläre dich",
    "was kannst du", "wie bist du aufgebaut", "was ist hivemind",
    "wie arbeitest du", "stell dich vor", "welche modelle", "welches modell",
]


def _has_keyword(text: str, keywords) -> bool:


    _t = (text or "").lower()
    for _kw in keywords or []:
        _k = str(_kw).strip().lower()
        if not _k:
            continue
        if re.search(rf"\b{re.escape(_k)}\b", _t):
            return True
    return False

AGENT_PREFIX_PATTERN = re.compile(
    r'^@?(analyst|refiner|critic|kritiker)\s*[:\-]?\s*(.+)',
    re.IGNORECASE
)
AGENT_NAME_MAP = {
    "analyst": "analyst", "refiner": "refiner",
    "critic": "critic", "kritiker": "critic",
}


try:
    from hive_functions.num_ctx_config import get_num_ctx as _get_num_ctx
except ImportError:
    _log.warning(
        "num_ctx_config.py not found - num_ctx limits disabled in pipeline.py! "
        "KV-Cache overflow possible."
    )
    def _get_num_ctx(model: str, agent_role: str | None = None) -> int | None:  # type: ignore
        return None


@dataclass
class AgentConfig:
    key:         str
    name:        str
    model:       str
    temperature: float | None
    max_tokens:  int
    thinking:        bool | None = False
    thinking_budget: int = 0

    def display(self) -> str:
        return f"[cyan]{self.name}[/] → [yellow]{self.model}[/]"


@dataclass
class StepResult:
    agent:   str
    model:   str
    content: str
    elapsed: float


class Pipeline:
    # With uvicorn reload=True: the old pipeline instance and the new one share _bg_tasks → GC leak.

    def __init__(self, memory: Memory | None = None, agent_overrides: dict | None = None):


        self._bg_tasks: set = set()
        self._last_judge_verdict: dict = {}
        self.memory = memory or Memory()
        from backend import make_client as _make_client
        self.ollama = _make_client()
        self.steps: list[StepResult] = []

        overrides = agent_overrides or {}
        from settings_defaults import DEFAULT_AGENT_CFG

        def _tok(key: str, fallback: int) -> int:
            # one source for the answer budgets: the settings defaults
            return int((DEFAULT_AGENT_CFG.get(key) or {}).get("max_tokens") or fallback)

        self.agents: dict[str, AgentConfig] = {
            "analyst": AgentConfig(
                key="analyst", name="Analyst",
                model=overrides.get("analyst", MODEL_ANALYST),
                temperature=0.2, max_tokens=_tok("analyst", 900),
            ),
            "refiner": AgentConfig(
                key="refiner", name="Refiner",
                model=overrides.get("refiner", MODEL_REFINER),
                temperature=0.3, max_tokens=_tok("refiner", 900),  # The refiner processes the full analyst output
            ),
            "critic": AgentConfig(
                key="critic", name="Critic",
                model=overrides.get("critic", MODEL_CRITIC),
                temperature=0.2, max_tokens=_tok("critic", 2048),
            ),
            "synthesizer": AgentConfig(
                key="synthesizer", name="Synthesizer",
                model=overrides.get("synthesizer", MODEL_SYNTHESIZER),
                temperature=0.2, max_tokens=_tok("synthesizer", 800),
            ),
            "direct": AgentConfig(
                key="direct", name="Answer",
                model=overrides.get("direct", MODEL_DIRECT),
                temperature=0.4, max_tokens=_tok("direct", 600),
            ),
            "judge": AgentConfig(
                key="judge", name="Judge",
                model=overrides.get("judge", MODEL_JUDGE),
                temperature=0.1, max_tokens=_tok("judge", 120),
            ),
            # ── Duo Mode Agent-Slots ───────────────────────────────────────────
            "vision": AgentConfig(
                key="vision", name="Vision-Agent",
                model=overrides.get("vision", ""),
                temperature=0.2, max_tokens=2048,
            ),
            "duo_coder": AgentConfig(
                key="duo_coder", name="Duo-Coder",
                model=overrides.get("duo_coder", ""),
                temperature=None, max_tokens=12000,
            ),
            "duo_critic": AgentConfig(
                key="duo_critic", name="Duo-Critic",
                model=overrides.get("duo_critic", ""),
                temperature=0.1, max_tokens=_tok("duo_critic", 400),
            ),
        }

    def set_agent_model(self, agent_key: str, model: str):
        if agent_key in self.agents:
            self.agents[agent_key].model = model
            return True
        return False

    # ── Message-Builder ────────────────────────────────────────

    def _build_messages(self, system: str, user: str,
                        use_session: bool = True,
                        use_memory: bool = True) -> list[dict]:
        mem_ctx  = self.memory.as_context_string() if use_memory else ""
        sess_ctx = self.memory.get_session_context() if use_session else ""
        full_system = system + (f"\n\n{mem_ctx}" if mem_ctx else "")
        full_user   = (f"{sess_ctx}\n\nCurrent question: {user}" if sess_ctx else user)
        return [{"role": "system", "content": full_system},
                {"role": "user",   "content": full_user}]

    # ── Agent-Calls ────────────────────────────────────────────

    async def _call_raw(self, model: str, system: str, user: str,
                        temperature: float = 0.1, max_tokens: int = 100,
                        agent_role: str | None = None,
                        max_ctx: int | None = None,
                        think: bool | None = None,
                        thinking_budget: int | None = None) -> str:
        messages = [{"role": "system", "content": system},
                    {"role": "user",   "content": user}]
        num_ctx = _get_num_ctx(model, agent_role)
        if max_ctx is not None:
            num_ctx = min(int(num_ctx), int(max_ctx)) if num_ctx is not None else int(max_ctx)
        kwargs: dict = {"ctx": num_ctx} if num_ctx is not None else {}
        if think is not None:
            kwargs["think"] = think
        if thinking_budget is not None:
            kwargs["thinking_budget"] = thinking_budget
        return await self.ollama.chat(model, messages, temperature, max_tokens, **kwargs)

    async def _call_stream(self, agent_key: str, user: str,
                           label: str = "",
                           use_session: bool = True,
                           use_memory: bool = True,
                           custom_system: str | None = None,
                           custom_model: str | None = None,
                           custom_max_tokens: int | None = None) -> str:
        agent    = self.agents[agent_key]
        model    = custom_model or agent.model
        max_tok  = custom_max_tokens or agent.max_tokens
        temp     = agent.temperature
        system   = custom_system or PROMPTS.get(agent_key, "")  # KeyError-safe
        messages = self._build_messages(system, user, use_session, use_memory)
        num_ctx  = _get_num_ctx(model, agent_role=agent_key)

        t = time.time()
        parts = []
        display_label = label or agent.name
        if console:
            console.print(f"\n[bold cyan]▶ {display_label}[/] [dim]({model})[/]")

        kwargs: dict[str, Any] = {"ctx": num_ctx} if num_ctx is not None else {}
        try:
            async for token in self.ollama.chat_stream(
                    model, messages, temp, max_tok, **kwargs):
                parts.append(token)
                if console:
                    console.print(token, end="", highlight=False)
        except Exception as e:
            err = f"[{display_label}-error: {str(e)[:120]}]"
            if console:
                console.print(f"\n[bold red]{err}[/]")
            parts.append(err)

        if console:
            console.print()
        content = "".join(parts)
        elapsed = time.time() - t
        if console:
            console.print(f"[dim]  ({elapsed:.1f}s)[/]")
        self.steps.append(StepResult(display_label, model, content, elapsed))
        return content

    # ── Classification ────────────────────────────────────────

    async def _check_complexity(self, user_input: str) -> str:
        self._last_judge_verdict = {}
        try:
            #
            try:
                from backend.llama_server_manager import manager as _mgr
                judge_model = self.agents["judge"].model
                if _mgr.get_port_for(judge_model) is None:
                    from routing.decider import rule_decision as _rule_dec
                    _r = _rule_dec(user_input)
                    _lvl = "complex" if _r.route == "agentic" else "simple"
                    _rt = "duo" if _r.route == "agentic" else "direct"
                    self._last_judge_verdict = {
                        "level": _lvl,
                        "route": _rt,
                        "task_type": "code" if _r.route == "agentic" else "general",
                        "tool_model": "large" if _r.route == "agentic" else "small",
                        "reason": "judge_cold",
                    }
                    return _lvl
            except (ImportError, AttributeError, KeyError, IndexError, TypeError, ValueError, RuntimeError, OSError) as exc:
                _log.debug("cold-judge rule fallback skipped: %s", exc)

            # Thinking as configured (off by default): with thinking on,
            # small judges spent the 120 tokens in the think block and the
            # empty answer routed every request to chat (live 2026-12-11).
            _jthink = self.agents["judge"].thinking
            result = await self._call_raw(
                self.agents["judge"].model,
                PROMPTS["complexity_judge"],
                user_input, 0.1, self.agents["judge"].max_tokens,
                think=_jthink, thinking_budget=0 if _jthink is False else None,
            )
            # TUNE-PARSER: "level=complex route=duo type=code tool=small reason=..."
            # Fallback: legacy JSON format
            def _parse_judge(text: str) -> dict:
                d = {}
                for m in re.finditer(r'(\w+)=([^\s,.:;<>]+)', text):
                    d[m.group(1)] = m.group(2).strip("<>")
                reason_match = re.search(r'reason=(.+)', text, re.IGNORECASE)
                if reason_match:
                    d["reason"] = reason_match.group(1).strip().rstrip('.,;>')
                return d
            data = _parse_judge(result)
            if "level" not in data:
                jm = re.search(r'\{[^{}]+\}', result, re.DOTALL)
                if jm:
                    try:
                        jd = json.loads(jm.group())
                        data = {"level": jd.get("level",""), "route": jd.get("route","direct"),
                                "type": jd.get("task_type","general"), "tool": jd.get("tool_model","small"),
                                "reason": jd.get("reason","")}
                    except (json.JSONDecodeError, Exception):
                        pass
            level = data.get("level", "")   # no level = no verdict, the rules decide
            if level in ("trivial", "simple", "complex"):
                self._last_judge_verdict = {
                    "level":      level,
                    "route":      data.get("route", "direct"),
                    "task_type":  data.get("type", "general"),
                    "tool_model": data.get("tool", "small"),
                    "reason":     data.get("reason", ""),
                }
                return level
        except Exception as e:
            # "simple" classified → Coder route never activated.
            _log.warning("Judge error, falling back to 'simple': %s", e)

        if not self._last_judge_verdict:
            self._last_judge_verdict = {
                "level": "simple", "route": "direct",
                "task_type": "general", "tool_model": "small", "reason": "fallback",
            }
        return "simple"

    def _parse_agent_call(self, text: str) -> tuple[str, str] | None:
        match = AGENT_PREFIX_PATTERN.match(text.strip())
        if match:
            raw_name  = match.group(1).lower()
            question  = match.group(2).strip()
            agent_key = AGENT_NAME_MAP.get(raw_name)
            if agent_key:
                return agent_key, question
        return None

    def _is_self_question(self, t: str) -> bool:
        return _has_keyword(t, SELF_TRIGGERS)

    # Memory/forget keyword routing is a deterministic pre-check that bypasses
    # the model, so it must be conservative: only short, command-like messages
    # ("remember that ...", "delete my name") qualify. A task spec that merely
    # CONTAINS such a word ("Allow the player to store one piece ...") must
    # never hijack the run. Longer memory intents are still picked up by the
    # session memory extractor, so nothing is lost.
    _MEMORY_CMD_MAX_CHARS = 120
    _CODE_OR_TASK_CUE_RE = re.compile(
        r"(?:\b(?:imports?|unused|file|files|line|lines|branch|commit|test|tests|cache|"
        r"folder|dir|function|class|variable|refactor|build|deploy|push|bug|error)\b|"
        r"[\w\-]+\.(?:py|js|ts|json|md|txt|html|css|sh|bat|yml|yaml|toml)\b)",
        re.IGNORECASE,
    )
    _REMEMBER_TASK_RE = re.compile(
        r"^\s*(?:please\s+)?remember\s+to\s+"
        r"(?:run|check|test|commit|push|fix|update|add|build|deploy|write|delete|remove|refactor|keep|use)\b",
        re.IGNORECASE,
    )
    _FORGET_CMD_RE = re.compile(
        r"^\s*(?:please\s+)?(?:(?:forget|vergiss)\b|"
        r"(?:delete|remove|lösche?)\s+(?:my|mein\w*|that|das|this|dies\w*|"
        r"name|herkunft|wohnort|beruf|alter|projekt|sprache|origin|city|job|age|project|language|editor|"
        r"from\s+memory|aus\s+dem\s+memory|memory\b))"
        r"|\b(?:from\s+memory|aus\s+dem\s+memory|my\s+memory|mein\s+memory)\b",
        re.IGNORECASE,
    )
    _LIST_MEM_Q_RE = re.compile(
        r"(?:\b(?:show|list|zeig|liste)\s+(?:my\s+|mein\w*\s+)?memory\b|"
        r"\b(?:what\s+have\s+you\s+stored|was\s+hast\s+du\s+gespeichert)\b|"
        r"\b(?:what\s+do\s+you\s+know|was\s+weißt\s+du)(?:\s+(?:about\s+me|über\s+mich))?\s*[?.!]?\s*$)",
        re.IGNORECASE,
    )

    def _is_memory_request(self, t: str) -> bool:
        if self._is_forget_request(t):
            return False
        if len(t or "") > self._MEMORY_CMD_MAX_CHARS:
            return False
        if Pipeline._REMEMBER_TASK_RE.search(t or ""):
            return False
        # "note: ..." is a command form; "note.txt" is not (live 2026-11-03).
        if re.search(r"\bnote\s*[:\-]\s*\S", (t or "").lower()):
            return True
        return _has_keyword(t,
            ["remember", "remember that", "store this", "store that",
             "save this", "keep in mind", "note that", "note down",
             "note this down", "take a note", "merke dir", "merk dir",
             "speichere das", "denke daran", "behalte", "notiere"])

    def _is_forget_request(self, t: str) -> bool:
        if len(t or "") > self._MEMORY_CMD_MAX_CHARS:
            return False
        low = (t or "").strip().lower()
        if Pipeline._CODE_OR_TASK_CUE_RE.search(low) and "memory" not in low:
            return False
        return bool(Pipeline._FORGET_CMD_RE.search(low))

    def _is_list_memory_request(self, t: str) -> bool:
        if len(t or "") > self._MEMORY_CMD_MAX_CHARS:
            return False
        return bool(Pipeline._LIST_MEM_Q_RE.search(t or ""))

    def _memory_extractor_target(self) -> tuple[str, str, int]:
        """Pick `(model, agent_role, max_ctx)` for memory extraction.

        Reuse a warm running slot first so memory shortcuts never spawn an
        unrelated judge model next to an active chat/coder slot; when cold,
        prefer `direct` over `judge` and cap context at 4096 tokens.
        """
        _direct = str(self.agents["direct"].model or "").strip() if "direct" in self.agents else ""
        _judge = str(self.agents["judge"].model or "").strip() if "judge" in self.agents else ""
        try:
            from backend.llama_server_manager import manager as _lsm
            _slots = [
                _s for _s in (getattr(_lsm, "_slots", None) or [])
                if str(getattr(_s, "model", "") or "").strip()
                and getattr(_s, "is_running", True)
                and not getattr(_s, "_loading", False)
            ]
            for _s in _slots:
                if _direct and str(_s.model).strip().lower() == _direct.lower():
                    _c = int(getattr(_s, "_num_ctx", 0) or 4096)
                    return str(_s.model), "direct", min(_c, 4096) if _c > 0 else 4096
            if _slots:
                _s0 = _slots[0]
                _c = int(getattr(_s0, "_num_ctx", 0) or 4096)
                return str(_s0.model), "direct", min(_c, 4096) if _c > 0 else 4096
        except (ImportError, AttributeError, RuntimeError, TypeError, ValueError) as _slot_err:
            _log.debug("[MEMORY] warm slot probe skipped: %s", _slot_err)
        if _direct:
            return _direct, "direct", 4096
        return _judge, "judge", 4096

    async def _handle_memory_request(self, text: str) -> str:
        _mem_model, _mem_role, _mem_ctx = self._memory_extractor_target()
        # Suppress thinking on extraction side-calls (plus headroom if a GGUF ignores enable_thinking=false)
        result = await self._call_raw(
            _mem_model,
            PROMPTS["memory_extractor"], text, 0.1, 400,
            agent_role=_mem_role, max_ctx=_mem_ctx,
            think=False, thinking_budget=0,
        )
        try:
            match = re.search(r'\{[^{}]+\}', result or "", re.DOTALL)
            if match:
                data  = json.loads(match.group())
                key   = str(data.get("key", "")).strip()
                value = str(data.get("value", "")).strip()
                if key and value:
                    self.memory.remember(key, value)
                    return f"✅ Saved: {value}"
        except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
            pass
        from context.chat_util import extract_memory_note_fallback
        fb_key, fb_val = extract_memory_note_fallback(text)
        if fb_key and fb_val:
            self.memory.remember(fb_key, fb_val)
            return f"✅ Saved: {fb_val}"
        return "⚠️ Could not extract a fact."

    # ── Direct agent call ──────────────────────────────────────

    async def _run_single_agent(self, agent_key: str, question: str) -> str:
        agent = self.agents[agent_key]
        role  = AGENT_ROLES.get(agent_key, "")
        custom_system = (
            PROMPTS.get("agent_direct", "")
            .replace("{agent_name}", agent.name)
            .replace("{agent_role}", role)
        )
        if console and Panel is not None:
            console.print(Panel(
                f"[bold]{agent.name}[/] [dim]({agent.model})[/]\n{question}",
                border_style="cyan"
            ))
        return await self._call_stream(
            agent_key, question,
            label=agent.name,
            use_session=True, use_memory=True,
            custom_system=custom_system,
        )


    async def run(self, user_input: str) -> str:


        self.steps = []
        t_total = time.time()

        if self._is_list_memory_request(user_input):
            memories = self.memory.list_memories()
            if not memories:
                if console:
                    console.print("[dim]Nothing saved.[/]")
            else:
                for k, v, d in memories:
                    if console:
                        console.print(f"  [cyan]{k}[/]: {v} [dim]({d})[/]")
            return ""

        if self._is_forget_request(user_input):
            q_lower = user_input.lower()
            deleted = [k for k in list(self.memory.get_all()) if k.lower() in q_lower]
            for k in deleted:
                self.memory.forget(k)
            msg = (f"✅ Deleted: {', '.join(deleted)}" if deleted else
                   f"⚠️ Nothing found. Keys: {', '.join(self.memory.get_all())}")
            console.print(msg) if console else None
            return msg

        if self._is_memory_request(user_input):
            result = await self._handle_memory_request(user_input)
            self.memory.add_to_session("user", user_input)
            self.memory.add_to_session("assistant", result)
            if console:
                console.print(result)
            return result

        if self._is_self_question(user_input):
            model_info = "\n".join(
                f"- {a.name}: {a.model}"
                for a in self.agents.values()
                if a.key not in ("judge", "direct")
            )
            custom_self = PROMPTS["self"] + f"\n\nCurrent model configuration:\n{model_info}"
            answer = await self._call_stream(
                "direct", user_input,
                label="Hivemind — Self-Info",
                use_session=False, use_memory=False,
                custom_system=custom_self,
                custom_model=self.agents["direct"].model,
            )
            self.memory.add_to_session("user", user_input)
            self.memory.add_to_session("assistant", answer)
            return answer

        agent_call = self._parse_agent_call(user_input)
        if agent_call:
            agent_key, question = agent_call
            answer = await self._run_single_agent(agent_key, question)
            self.memory.add_to_session("user", user_input)
            self.memory.add_to_session("assistant", answer)
            if console:
                console.print(f"[dim]Total: {time.time() - t_total:.1f}s[/]")
            return answer

        if console:
            console.print("[dim]Assessing complexity...[/]", end="\r")
        complexity = await self._check_complexity(user_input)
        if console:
            console.print(f"[dim]Complexity: {complexity}          [/]")

        if complexity in ("trivial", "simple"):
            answer = await self._call_stream(
                "direct", user_input, use_session=True, use_memory=True)
            self.memory.add_to_session("user", user_input)
            self.memory.add_to_session("assistant", answer)
            if console:
                console.print(f"[dim]Total: {time.time() - t_total:.1f}s[/]")
            return answer

        if console and Panel is not None:
            console.print(Panel(
                f"[bold yellow]{user_input}[/]",
                title="🧠 Analysis Pipeline", border_style="yellow"
            ))
        previous      = ""
        full_previous = ""

        _mem_ctx = self.memory.as_context_string()
        def _agent_system(key: str) -> str:
            base = PROMPTS.get(key, "")
            return base + (f"\n\n{_mem_ctx}" if _mem_ctx else "")

        for i in range(MAX_ITERATIONS):
            if console:
                console.rule(f"[bold]Round {i + 1} / {MAX_ITERATIONS}[/]")

            analyst_input = user_input
            if previous:
                analyst_input += f"\n\nPrevious analysis:\n{previous}\n\nImprove it."

            analyst_out = await self._call_stream(
                "analyst", analyst_input,
                use_session=False, use_memory=False,
                custom_system=_agent_system("analyst"))
            refiner_out = await self._call_stream(
                "refiner",
                f"Original question: {user_input}\n\nAnalysis:\n{analyst_out}\n\nImprove ONLY the analysis above.",
                use_session=False, use_memory=False,
                custom_system=_agent_system("refiner"),
            )
            critic_out = await self._call_stream(
                "critic",
                f"Problem: {user_input}\n\nAnalysis:\n{refiner_out}\n\nWhat is being overlooked? What gaps does this analysis have?",
                use_session=False, use_memory=False,
                custom_system=_agent_system("critic"),
            )
            _sp = []
            if analyst_out: _sp.append(f"[Analysis]\n{analyst_out}")
            if refiner_out: _sp.append(f"[Refinement]\n{refiner_out}")
            if critic_out:  _sp.append(f"[Critique]\n{critic_out}")
            full_previous = "\n\n".join(_sp)
            # Carry over enough refined context for the next analyst pass.
            # Limit scales with analyst context size but remains bounded.
            _analyst_ctx = _get_num_ctx(self.agents["analyst"].model, "analyst") or 4096
            _ctx_limit = max(2400, min(12000, int(_analyst_ctx * 2)))
            previous = refiner_out if len(refiner_out) <= _ctx_limit else refiner_out[:_ctx_limit]

        if console:
            console.rule("[bold green]Synthesis[/]")

        if not full_previous:
            final = await self._call_stream(
                "direct", user_input, use_session=True, use_memory=True)
        else:
            final = await self._call_stream(
                "synthesizer",
                (
                    f"[INTERNAL INTERMEDIATE ANALYSES]\n{full_previous}\n[END]\n\n"
                    f"User question: {user_input}\n\n"
                    f"Write the final answer directly for the user."
                ),
                use_session=True, use_memory=True,
            )

        self.memory.add_to_session("user", user_input)
        self.memory.add_to_session("assistant", final)
        if console and Panel is not None:
            console.print(Panel(final, title="🏆 Result", border_style="green"))
            console.print(f"[dim]Total: {time.time() - t_total:.1f}s[/]")
        _t = asyncio.create_task(self._save_session_async(user_input, final))
        self._bg_tasks.add(_t)
        _t.add_done_callback(self._bg_tasks.discard)
        return final

    def _save_session(self, problem: str, result: str):
        _ts = time.strftime("%Y%m%dT%H%M%S")
        path = SESSIONS_DIR / f"session_{_ts}_{time.time_ns()}_{uuid.uuid4().hex[:6]}.json"
        data = {
            "problem": problem, "result": result,
            "steps": [{"agent": s.agent, "model": s.model,
                       "content": s.content, "elapsed": s.elapsed}
                      for s in self.steps],
        }
        try:
            SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except (OSError, TypeError, ValueError) as e:
            if console:
                console.print(f"[dim yellow]? Session save failed: {e}[/]")

    async def _save_session_async(self, problem: str, result: str):
        await asyncio.to_thread(self._save_session, problem, result)

    async def close(self):
        await self.ollama.close()