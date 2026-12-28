"""Behavioural tests for the routing resolver (no model, no GPU).

The resolver is the only place that turns the three switches into a route, so it
is tested exhaustively instead of trusting the wiring:

    routing_decider  off | shadow | on
    routing_judge    off | shadow | on
    routing_planner  decider | judge | always | never
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from routing import decider as D  # noqa: E402


from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")

check = h.check


class FakeEncoder:
    """Returns a given route + confidence, without a model."""
    model_name = "fake"

    def __init__(self, route="agentic", conf=0.95, planner="no"):
        self.route, self.conf, self.planner = route, conf, planner
        self.calls = 0

    def decide(self, text, want_planner=True):
        self.calls += 1
        return self.route, self.conf, {"planner": {"label": self.planner}}


def settings(**kw):
    # product default: planner="auto" (decider when on, otherwise judge)
    base = {"routing_decider": "off", "routing_judge": "off",
            "routing_planner": "auto", "routing_decider_threshold": 0.85}
    base.update(kw)
    return base


CODE = "fix the KeyError in main.py line 42"
QUESTION = "what does the volatile keyword mean in C#?"
# no keyword the rules know: only a model can tell (the judge's own cases)
UNCLEAR = "something like flappy bird but with a cat would be cool"

# ── both switches off -> rules ──────────────────────────────────────────────
d = D.resolve(settings(), CODE, encoder=None, judge_call=None)
check("both off: code text routes to agentic via rules", d.route == "agentic", f"({d.route} {d.source})")
d = D.resolve(settings(), QUESTION, encoder=None, judge_call=None)
check("both off: question routes to direct via rules", d.route == "direct", f"({d.route})")

# ── decider on, judge off ───────────────────────────────────────────────────
enc = FakeEncoder("agentic", 0.97)
d = D.resolve(settings(routing_decider="on"), QUESTION, encoder=enc)
check("decider on: encoder decides", d.route == "agentic" and d.source == "decider",
      f"({d.route} {d.source})")
check("judge off: no judge call happened", enc.calls == 1, f"(encoder calls {enc.calls})")

# ── decider unsure -> escalate to the judge ─────────────────────────────
seen = {}
def judge(text):
    seen["text"] = text
    return "complex", 0.0

enc = FakeEncoder("direct", 0.55)
d = D.resolve(settings(routing_decider="on", routing_judge="on"), UNCLEAR, encoder=enc, judge_call=judge)
check("low confidence escalates to the judge", d.source == "judge" and d.route == "agentic",
      f"({d.source} {d.route})")
check("escalation flag set", d.escalated is True)

# ── Decider on + judge on, high confidence -> the judge is NOT asked ──────
called = {"n": 0}
def judge2(text):
    called["n"] += 1
    return "simple", 0.0
enc = FakeEncoder("agentic", 0.99)
d = D.resolve(settings(routing_decider="on", routing_judge="on"), CODE, encoder=enc, judge_call=judge2)
check("confident decider skips the judge (no GPU hit)", called["n"] == 0 and d.source == "decider",
      f"(judge calls {called['n']})")

# ── Rules on beginner requests ─────────────────────────────────
for _txt, _route in (
    ("Write me a small snake game in HTML", "agentic"),
    ("Make a file notes.txt with three lines of text", "agentic"),
    ("Add a dark mode to my website", "agentic"),
    ("Fix the crash when saving", "agentic"),
    ("Can you write a program that sorts my files?", "agentic"),
    ("How do I write a function in JavaScript?", "direct"),
    ("Write an email to my landlord about the broken heating", "direct"),
    ("Make a shopping list for a pasta dinner", "direct"),
    ("Write me a poem about autumn", "direct"),
    ("Can you explain why my code throws a KeyError?", "direct"),
    ("Kannst du mir bitte erklären, warum mein Code einen KeyError wirft?", "direct"),
    ("Kannst du mir eine Webseite bauen?", "agentic"),
    ("Benenne die Funktion foo in core/state.py um", "agentic"),
    ("Refaktoriere die Anmeldung über alle Dateien hinweg", "agentic"),
    ("Ändere die Farbe des Buttons", "agentic"),
    ("Meine Webseite lädt nicht, da ist ein Fehler", "agentic"),
    ("Das war mein Fehler, sorry", "direct"),
):
    _got = D.rule_decision(_txt).route
    check(f"rules: {_txt[:40]} -> {_route}", _got == _route, f"(got {_got})")

for _txt, _want in (("Build me a snake game", False), ("Create a website", False),
                    ("Hi, how are you?", True), ("Good morning!", True)):
    check(f"small talk: {_txt}", D.is_small_talk(_txt) is _want)

# ── routing_decider="auto": on only when the optional decider is installed ──
D._INSTALLED[D._model_from({})] = True
check("auto + installed decider = on", D.normalise_mode("auto") == "on")
D._INSTALLED[D._model_from({})] = False
check("auto + decider not installed = off", D.normalise_mode("auto") == "off")
D._INSTALLED.clear()
import tempfile as _tf  # noqa: E402
_empty = _tf.mkdtemp()
check("auto + no model files = off", D.decider_installed(_empty) is False)
check("auto + an unknown hub id = off", D.decider_installed("nobody/not-downloaded-model") is False)
import os  # noqa: E402
import tempfile  # noqa: E402
from unittest import mock as _mock  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_hf_") as _hf:
    _snap = Path(_hf) / "hub" / "models--some--decider" / "snapshots" / "abc"
    _snap.mkdir(parents=True)
    with _mock.patch.dict(os.environ, {"HF_HOME": _hf}), \
            _mock.patch("importlib.util.find_spec", return_value=object()):
        _aborted = D.decider_installed("some/decider")
        (_snap / "model.safetensors").write_bytes(b"x")
        D._INSTALLED.clear()
        _done = D.decider_installed("some/decider")
    D._INSTALLED.clear()
    check("auto + an aborted download = off, a finished one = on", (_aborted, _done) == (False, True))
D._INSTALLED.clear()
# check_optionals stores the default model in the install folder, not in the HF cache.
from unittest import mock as _mock  # noqa: E402
_local = Path(_empty) / "gliner25-decide"
_local.mkdir()
with _mock.patch.object(D, "_LOCAL_MODEL_DIR", _local), \
     _mock.patch("importlib.util.find_spec", return_value=object()):
    check("default model without a local copy stays the hub id", D._model_from({}) == D._DEFAULT_MODEL)
    (_local / "model.safetensors").write_bytes(b"x")
    check("a local copy of the default model is used", D._model_from({}) == str(_local))
    check("auto + local copy = on", D.decider_installed(D._DEFAULT_MODEL) is True)
    check("another model is left alone", D._model_from({"routing_decider_model": "a/b"}) == "a/b")
D._INSTALLED.clear()

# ── shadow: computes, but does not decide ────────────────────────────────
enc = FakeEncoder("agentic", 0.99)
d = D.resolve(settings(routing_decider="shadow", routing_judge="off"), QUESTION, encoder=enc)
check("shadow logs but does not decide", d.route == "direct" and d.source == "rule",
      f"({d.route} {d.source})")
check("shadow still ran the encoder", enc.calls == 1)

# ── judge shadow acts like judge on for the caller (log only) ────
d = D.resolve(settings(routing_decider="off", routing_judge="shadow"), UNCLEAR, judge_call=judge)
check("judge shadow still produces a decision", d.route == "agentic" and d.source == "judge")

# ── Clear cases: the rules decide, the judge is not even loaded ───────────
# Measured 2026-12-11: small judges called "build me a snake game" simple
# and a poem complex; the rules are right on these and cost nothing.
_clear_calls = {"n": 0}
def judge_wrong(text):
    _clear_calls["n"] += 1
    return "simple", 0.0
for _txt, _route in (("Build me a snake game", "agentic"),
                     ("Create a website for my shop", "agentic"),
                     ("How do I install Python on Windows?", "direct")):
    d = D.resolve(settings(routing_judge="on"), _txt, judge_call=judge_wrong)
    check(f"clear case decided by the rules, judge not asked: {_txt[:30]}",
          d.route == _route and d.source == "rule" and _clear_calls["n"] == 0,
          f"({d.route} {d.source}, judge calls {_clear_calls['n']})")
d = D.resolve(settings(routing_judge="on"), "Write a short poem about autumn", judge_call=judge_wrong)
check("an unclear request goes to the judge", d.source == "judge" and _clear_calls["n"] == 1,
      f"({d.source}, judge calls {_clear_calls['n']})")

# ── hard overrides beat everything ─────────────────────────────────────────
enc = FakeEncoder("agentic", 0.99)
d = D.resolve(settings(routing_decider="on"), QUESTION, forced_complexity="simple", encoder=enc)
check("explicit mode wins over the decider", d.route == "direct" and d.source == "force")
check("explicit mode does not even load the encoder", enc.calls == 0)

# ── planner sources ────────────────────────────────────────────────────────
enc = FakeEncoder("agentic", 0.99, planner="yes")
d = D.resolve(settings(routing_decider="on", routing_planner="decider"), CODE, encoder=enc)
check("planner=decider takes the encoder's planner label", d.planner is True)
d = D.resolve(settings(routing_decider="on", routing_planner="never"), CODE, encoder=enc)
check("planner=never forces no planner", d.planner is False)
d = D.resolve(settings(routing_decider="on", routing_planner="always"), CODE, encoder=enc)
check("planner=always sets a planner for agentic runs", d.planner is True)
d = D.resolve(settings(routing_decider="off", routing_planner="always"), QUESTION)
check("planner=always leaves direct runs alone", d.planner is False)

# ── complexity mapping: pipeline is not reachable ──────────────────────
check("agentic maps to code_duo", D.complexity_for(D.Decision(route="agentic")) == "code_duo")
check("direct maps to simple", D.complexity_for(D.Decision(route="direct")) == "simple")
for route in ("direct", "agentic"):
    for mode in ("off", "shadow", "on"):
        got = D.complexity_for(D.resolve(settings(routing_decider=mode, routing_judge=mode), CODE))
        if got not in ("simple", "code_duo"):
            check(f"no pipeline for decider={mode} judge={mode}", False, f"({got})")
check("resolver never returns pipeline", True)

# ── cache: same prompt -> no second inference ───────────────────────
cache = D.DecisionCache(size=4)
enc = FakeEncoder("agentic", 0.97)
D.resolve(settings(routing_decider="on"), CODE, encoder=enc, cache=cache)
D.resolve(settings(routing_decider="on"), CODE, encoder=enc, cache=cache)
check("cache avoids a second encoder call", enc.calls == 1, f"(calls {enc.calls})")

# ── feature extraction ────────────────────────────────────────────────────
f = D.extract_features("rename foo to bar in main.rs")
check("file extension detected", f["has_file_ext"] is True)
f = D.extract_features("thank you")
check("no code signal in small talk", f["has_file_ext"] is False and f["bug_words"] is False)


# ── planner=judge costs one judge call on purpose ─────────────────────────
cost = {"n": 0}
def judge3(text):
    cost["n"] += 1
    return "complex", 0.0
enc = FakeEncoder("agentic", 0.99, planner="no")
d = D.resolve(settings(routing_decider="on", routing_judge="on", routing_planner="judge"),
              CODE, encoder=enc, judge_call=judge3)
check("planner=judge asks the judge on purpose (documented cost)",
      cost["n"] == 1 and d.planner is True, f"(judge calls {cost['n']})")
# auto does not
enc = FakeEncoder("agentic", 0.99, planner="yes")
cost["n"] = 0
d = D.resolve(settings(routing_decider="on", routing_judge="on"), CODE, encoder=enc, judge_call=judge3)
check("planner=auto keeps the GPU quiet when the decider runs",
      cost["n"] == 0, f"(judge calls {cost['n']})")
check("planner=auto uses the local heuristic (single-file fix -> no plan)",
      d.planner is False, f"(planner={d.planner})")

# the heuristic gives the right answers for the typical cases
for _text, _want in (
    ("compile a complete path tracer in Rust, multi-file", True),
    ("rename the variable foo to bar in main.rs", False),
    ("fix the typo recieve in README.md", False),
    ("the game stutters when spawning enemies and collisions jump around", True),
    ("change the default port from 8000 to 8080 in config.py", False),
    ("Bau mir ein komplettes Snake-Spiel", True),
    ("rename the login function across multiple files", True),
):
    check(f"heuristic planner: {_text[:40]}", D.heuristic_planner(_text) is _want,
          f"(got {D.heuristic_planner(_text)}, want {_want})")


# ── shadow must not silence the judge ────────────────────────────────────
# Found live (2026-10-20): in shadow mode the judge question was "already answered",
# because the encoder gave a confident route - the judge did not run and the
# decision fell back to the rules (source=rule).
seen_shadow = {"n": 0}
def judge_shadow(text):
    seen_shadow["n"] += 1
    return "complex", 0.0
enc = FakeEncoder("agentic", 0.99)
d = D.resolve(settings(routing_decider="shadow", routing_judge="on"), UNCLEAR,
              encoder=enc, judge_call=judge_shadow)
check("shadow: judge still decides (not the rules)",
      d.source == "judge" and seen_shadow["n"] == 1,
      f"({d.source}, judge calls {seen_shadow['n']})")

# ── Forced complexity is a hard override: no encoder, no judge ─────────────
import asyncio  # noqa: E402

_forced_calls = {"n": 0}


async def _forced_judge(_text):
    _forced_calls["n"] += 1
    return "complex", 0.9


for _forced, _route in (("trivial", "direct"), ("simple", "direct"),
                        ("complex", "agentic"), ("code_duo", "agentic")):
    _d = asyncio.run(D.decide_async(
        settings(routing_decider="on", routing_judge="on"), QUESTION,
        forced_complexity=_forced, judge_call_async=_forced_judge))
    check(f"forced {_forced} skips judge and encoder",
          _d.source == "force" and _d.route == _route
          and _forced_calls["n"] == 0,
          f"({_d.route}/{_d.source}, judge={_forced_calls['n']})")

for _forced, _route in (("trivial", "direct"), ("complex", "agentic")):
    _enc = FakeEncoder("direct", 0.99)
    _d = D.resolve(settings(routing_decider="on"), CODE,
                   forced_complexity=_forced, encoder=_enc)
    check(f"resolve forced {_forced} ignores the encoder",
          _d.source == "force" and _d.route == _route and _enc.calls == 0)

# ── _decide_route_impl crash fallback must respect routing_judge=off ────
from core.chat_run import _decide_route_impl  # noqa: E402

_orig_decide_async = D.decide_async


async def _boom_decide_async(*_args, **_kwargs):
    raise RuntimeError("boom")


_fb_judge_calls = {"n": 0}


async def _fb_judge(_text: str, _bias: float = 0.0):
    _fb_judge_calls["n"] += 1
    return "complex"


D.decide_async = _boom_decide_async
try:
    _d_off = asyncio.run(_decide_route_impl(
        QUESTION, settings(routing_decider="on", routing_judge="off"),
        judge_call_async=_fb_judge,
    ))
    check("crash fallback with routing_judge=off never invokes LLM judge",
          _fb_judge_calls["n"] == 0 and _d_off.source == "rule-fallback",
          f"(calls={_fb_judge_calls['n']}, source={_d_off.source})")

    _d_on = asyncio.run(_decide_route_impl(
        CODE, settings(routing_decider="on", routing_judge="on"),
        judge_call_async=_fb_judge,
    ))
    check("crash fallback with routing_judge=on invokes judge fallback",
          _fb_judge_calls["n"] == 1 and _d_on.source == "judge-fallback"
          and _d_on.route == "agentic",
          f"(calls={_fb_judge_calls['n']}, source={_d_on.source}, route={_d_on.route})")
finally:
    D.decide_async = _orig_decide_async

# ── The judge call: thinking as configured, no readable verdict = rules ────
from hive_functions.pipeline import AgentConfig, Pipeline  # noqa: E402
from backend.llama_server_manager import manager as _mgr  # noqa: E402


class _JudgeHost:
    def __init__(self, answer):
        self.agents = {"judge": AgentConfig("judge", "Judge", "tiny:1b", 0.1, 120, thinking=False)}
        self.answer, self.kwargs = answer, {}

    async def _call_raw(self, *a, **kw):
        self.kwargs = kw
        return self.answer


_orig_port = _mgr.get_port_for
_mgr.get_port_for = lambda _m: 8999
try:
    _host = _JudgeHost("level=complex route=duo type=code tool=large reason=build_game")
    _lvl = asyncio.run(Pipeline._check_complexity(_host, UNCLEAR))
    check("judge call: thinking off as configured, verdict read",
          _host.kwargs.get("think") is False and _lvl == "complex", f"({_host.kwargs} {_lvl})")
    from core import state as _cstate  # noqa: E402
    _orig_pl = getattr(_cstate, "pipeline", None)
    for _ans in ("", "complex route=duo"):
        _host = _JudgeHost(_ans)
        _cstate.pipeline = _host

        async def _judge_via_host(_t, _b, _h=_host):
            return await Pipeline._check_complexity(_h, _t)
        _d = asyncio.run(_decide_route_impl(
            UNCLEAR, settings(routing_judge="on"), judge_call_async=_judge_via_host))
        check(f"judge answer {_ans!r} is no verdict: the rules decide, not a silent 'simple'",
              _d.source == "rule", f"({_d.source} {_host._last_judge_verdict})")
    _cstate.pipeline = _orig_pl
finally:
    _mgr.get_port_for = _orig_port

sys.exit(h.finish("routing_decider"))
