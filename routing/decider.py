"""Routing decider (optional, CPU) — switch plan for route and planner.

Why: the LLM judge costs a model load in VRAM (60 s + eviction) and is
fragile as a text parser. An encoder classifier (GLiNER2.5) answers the
same question in ~0.5-1.2 s on CPU, without VRAM. Both stay individually
switchable - this module encapsulates ONLY the decision logic and the
optional encoder hookup; the judge stays where it is.

Switches (settings):
    routing_decider   off | shadow | on     the encoder decides the route
    routing_judge     off | shadow | on     the LLM judge decides the route
    routing_planner   auto | heuristic | decider | judge | always | never
                      (auto = heuristic - the encoder cannot plan)
    routing_decider_threshold   float >= 0.5   escalate below this confidence
    routing_decider_model       HF checkpoint (default: English GLiNER2.5-Decide)

Precedence in the resolver:
    explicit mode / force_complexity  >  Decider  >  Judge  >  rules
"""
from __future__ import annotations

import hashlib
import importlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("hivemind.routing")

# ── Label taxonomy (one source for the encoder, the heuristic and the tests) ────────
# Concrete action labels instead of abstract categories: a zero-shot classifier
# understands "create or write a new file" much better than "agentic".
# Measured: 12/12 hits versus 9-10/14 with abstract labels.
ACTION_LABELS: dict[str, str] = {
    "asks_a_question": "the user asks how something works, wants an explanation, a definition, "
                       "a comparison or a summary of a topic",
    "small_talk": "greeting, thanks, chit chat - no task at all",
    "write_new_file": "create or write a new file, script, program, game or document",
    "edit_existing_code": "change, rename, refactor, fix a typo or adjust code that already exists",
    "debug_a_problem": "something is broken, crashes, stutters or behaves wrong and has to be "
                       "diagnosed before it can be fixed",
    "run_commands": "install packages, build the project, run tests or execute a command",
}
# Which actions mean "the project is being touched"?
AGENTIC_ACTIONS = frozenset({"write_new_file", "edit_existing_code", "debug_a_problem", "run_commands"})
DIRECT_ACTIONS = frozenset({"asks_a_question", "small_talk"})

# Planner labels (only for routing_planner="decider" any more); the default
# is decided by the planner heuristic below because the encoder does that worse.
PLANNER_LABELS: dict[str, str] = {
    "one_small_edit": "a single obvious change in one place: rename a symbol, change a colour or "
                      "a value, fix a typo, adjust one line",
    "several_files": "the change touches several files, several screens or the whole project",
    "unclear_cause": "the cause is unknown and has to be investigated before anything can be edited",
    "from_scratch": "something new is built from nothing: a project, a game, a tool",
}

# Encoder labels that warrant planning ("yes" kept for legacy/mock encoders;
# "one_small_edit" and "no" resolve to False).
PLANNER_POSITIVE_LABELS: frozenset[str] = frozenset({
    "several_files", "unclear_cause", "from_scratch", "yes",
})


def _encoder_planner_flag(details: dict | None, route: str | None = None) -> bool:
    """Resolve encoder planner dict to a boolean, gating off non-agentic routes."""
    if route is not None and route != "agentic":
        return False
    label = str(((details or {}).get("planner") or {}).get("label") or "").strip().lower()
    return label in PLANNER_POSITIVE_LABELS

_DEFAULT_MODEL = "fastino/GLiNER2.5-Decide"
_LOCAL_MODEL_DIR = Path(__file__).resolve().parent.parent / "models" / "decider" / "gliner25-decide"
_MODES = ("off", "shadow", "on")
_PLANNER_SOURCES = ("auto", "heuristic", "decider", "judge", "always", "never")


def _default(key: str, fallback):
    """Default from settings.DEFAULT_SETTINGS (existing settings lack the keys)."""
    try:
        from settings import DEFAULT_SETTINGS
    except (ImportError, OSError):
        return fallback
    return DEFAULT_SETTINGS.get(key, fallback)


def _mode_from(settings: dict, key: str) -> str:
    raw = (settings or {}).get(key)
    if raw is None or str(raw).strip() == "":
        raw = _default(key, "off")
    return normalise_mode(raw)


def _planner_from(settings: dict) -> str:
    raw = (settings or {}).get("routing_planner")
    if raw is None or str(raw).strip() == "":
        raw = _default("routing_planner", "auto")
    return normalise_planner_source(raw)


def _threshold_from(settings: dict) -> float:
    raw = (settings or {}).get("routing_decider_threshold")
    if raw is None or str(raw).strip() == "":
        raw = _default("routing_decider_threshold", 0.55)
    try:
        return float(raw)
    except (TypeError, ValueError):
        # THRESHOLD-ALIGN (2026-10-16): the fallback must match the shipped
        # default in settings.py (0.55). The old 0.85 literal predated the
        # score recalibration and, on a settings import failure, silently
        # flipped the router back to escalate-almost-everything.
        return 0.55


def _model_from(settings: dict) -> str:
    raw = (settings or {}).get("routing_decider_model")
    if raw is None or str(raw).strip() == "":
        raw = _default("routing_decider_model", _DEFAULT_MODEL)
    # fetch_decider.py stores the default model in the install folder, the
    # installer in the Hugging Face cache. Both count as installed.
    if str(raw) == _DEFAULT_MODEL and any(_LOCAL_MODEL_DIR.glob("*.safetensors")):
        return str(_LOCAL_MODEL_DIR)
    return str(raw)



@dataclass
class Decision:
    """Result of a routing decision."""
    route: str = "direct"                 # direct | agentic
    planner: bool = False
    source: str = "rule"                  # rule | decider | judge
    confidence: float = 0.0
    reason: str = ""
    escalated: bool = False
    latency_ms: float = 0.0
    details: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "route": self.route, "planner": bool(self.planner), "source": self.source,
            "confidence": round(self.confidence, 3), "reason": self.reason,
            "escalated": bool(self.escalated), "latency_ms": round(self.latency_ms, 1),
            "details": self.details,
        }


def normalise_mode(value) -> str:
    """off | shadow | on - everything else counts as 'off' (fail closed).
    'auto' (the decider default) = on when the optional decider is installed."""
    text = str(value or "").strip().lower()
    if text == "auto":
        return "on" if decider_installed() else "off"
    return text if text in _MODES else "off"


_INSTALLED: dict = {}


def _configured_model() -> str:
    """The decider model of the settings: a custom one, else the default."""
    try:
        from settings import load_settings
        return _model_from(load_settings())
    except (ImportError, OSError, ValueError, TypeError):
        return _model_from({})


def decider_installed(model: str = "") -> bool:
    """Cheap check, no torch import: the gliner2 package and the model files
    are there (local folder, or the Hugging Face cache for a hub id)."""
    import importlib.util
    import os
    model = _model_from({"routing_decider_model": model}) if model else _configured_model()
    if model in _INSTALLED:
        return _INSTALLED[model]
    ok = False
    try:
        if importlib.util.find_spec("gliner2") is not None:
            local = Path(model)
            if not local.is_absolute():
                local = Path(__file__).resolve().parent.parent / model
            if local.is_dir():
                ok = any(local.iterdir())
            elif "/" in model:
                hub = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface") / "hub"
                # an aborted download leaves the folder without a file in it
                ok = any((hub / ("models--" + model.replace("/", "--")) / "snapshots").glob("*/*"))
    except (ImportError, ValueError, OSError, RuntimeError) as exc:
        logger.debug("[DECIDER] install check failed: %s", exc)
    _INSTALLED[model] = ok
    return ok


def normalise_planner_source(value) -> str:
    text = str(value or "").strip().lower()
    return text if text in _PLANNER_SOURCES else "auto"


_EXT = (r"rs|py|js|ts|tsx|jsx|css|scss|html|htm|md|txt|csv|xml|ini|cfg|toml|json|yml|yaml|"
        r"sh|bat|ps1|go|c|cpp|h|java|kt|swift|php|rb|cs|lua|sql|vue|svelte|dart")

_PATH_PREFIXES = (
    r"src|lib|app|apps|tests?|docs?|core|routers?|backend|static|scripts?|"
    r"deploy|tools?|utils?|configs?|pkg|cmd|internal|components?|pages?|"
    r"api|bin|etc|var|tmp|opt|usr|home|packages?|modules?|services?|models?"
)
_HAS_PATH_RE = re.compile(
    rf"(?:[a-z]:[\\/]"
    rf"|\.{1,2}[\\/][\w.-]+"
    rf"|(?<![\w/])/(?:[\w.-]+/)+[\w.-]+"
    rf"|[\w.-]+/[\w.-]+/[\w.-]+"
    rf"|\b(?:{_PATH_PREFIXES})/[\w.-]+"
    rf"|[\w-]+/[\w.-]+\.(?:{_EXT})\b)"
)


def extract_features(text: str) -> dict:
    """Local, deterministic signals - free and explainable.

    They serve (a) the rule fallback when neither decider nor judge run, and
    (b) as a diagnostic in the log when a decision surprises.
    """
    body = str(text or "")
    lower = body.lower()
    words = len(body.split())
    return {
        "words": words,
        "has_file_ext": bool(re.search(rf"\.({_EXT})\b", lower)),
        "has_path": bool(_HAS_PATH_RE.search(lower)),
        "has_line_ref": bool(re.search(r"\b(line|zeile|ln)\s*\d+|\bline\s+\d+", lower)),
        "code_fence": "```" in body,
        # LANG-MATCH (2026-10-16, deliberate exception to the English-only
        # matcher rule in live/AGENTS.md): this install is driven with German
        # input and dropping the German stems regressed classification.
        # Word stems, not exact words: "stutters", "crashes", "renames" ...
        "bug_words": bool(re.search(r"\b(bug|crash|error|exception|stack ?trace|fail|broken|stutter|glitch|traceback|keyerror|np\.?exception|fehler)\w*", lower)),
        "build_words": bool(re.search(
            r"\b(create|build|make|add|implement|write|refactor|rename|fix|change|patch|generate|"
            r"remove|delete|update|extend|improve|convert|"
            r"erstell|bau|implementier|schreib|änder|aender|reparier|programmier|"
            r"füg|fueg|hinzufüg|hinzufueg|ergänz|ergaenz|lösch|loesch|entfern|beheb|"
            r"entwickl|entwickel|generier|verbesser|benenn|umbenenn|refaktor)\w*|\b(program|mach|mache|machen)\b", lower)),
        # the crash/error half of "bug word + build word" without a code
        # target: "broken" and "fail" also describe heating and exams
        "crash_words": bool(re.search(r"\b(crash|error|exception|stack ?trace|traceback|glitch|stutter|keyerror|fehler|absturz|stürzt|stuerzt)\w*", lower)),
        # a question, not a request: answered in chat unless a file is named
        "question": bool(re.match(
            r"\s*(how|what|what's|why|which|when|where|who|explain|is|are|does|should|"
            r"wie|was|warum|wieso|weshalb|welche\w*|wann|wo|wer|erklär\w*|erklaer\w*|ist|sind|gibt|"
            r"(can|could|would) you (please )?(explain|tell)|"
            r"(kannst|könntest|koenntest) du (mir |uns |bitte |mal |kurz )*(erklär|erklaer|sag)\w*)\b",
            lower)),
        # several tasks in one sentence ("add X and fix Y")
        "multi_action": len(set(re.findall(
            r"\b(add|create|build|make|implement|write|refactor|rename|fix|change|patch|remove|delete|extend)\w*",
            lower))) >= 2,
        "big_words": bool(re.search(r"\b(complete|full|whole|from scratch|multi[- ]?file|(multiple|several|all) files|architecture|rewrite|komplett\w*|vollständig\w*|(alle|mehrere)n? dateien|von grund auf)\b", lower)),
        "file_mentions": len(set(re.findall(rf"[\w./\\-]+\.(?:{_EXT})\b", lower))),
        "ui_words": bool(re.search(r"\b(menu|button|screen|layout|dialog|window|ui|design|theme|css|style|farbe|color)\b", lower)),
        "small_edit_words": bool(re.search(r"\b(rename|umbenennen|typo|value|wert|port|farbe|color|colour|comment|kommentar|one line|eine zeile|variable)\b", lower)),
        "code_target": bool(re.search(
            r"\b(function|class|method|module|endpoint|api|script|program|cli|"
            r"component|parser|server|client|router|handler|database|schema|"
            r"test|tests|unittest|pytest|funktion|klasse|methode|modul|skript|"
            r"programm|code|file|files|datei|dateien|readme|repo|repository|"
            r"app|webapp|website|webseite|homepage|landing ?page|game|spiel|bot|buttons?|"
            r"calculator|taschenrechner|html|css|javascript|typescript|python)\b"
            r"|\b(my|meine[mnrs]?) (web ?)?(page|site|seite)\b",
            lower,
        )),
        "prose_request": bool(re.search(
            r"\b(?:write|compose|draft|schreib\w*|verfass\w*)\s+"
            r"(?:me\s+|mir\s+)?(?:a|an|some|short|brief|funny|quick|ein|eine|einen|kurze[ns]?)\s+"
            r"(?:poem|story|essay|haiku|joke|song|lyrics|email|e-mail|letter|article|blog(?:\s+post)?|"
            r"speech|summary|review|gedicht|geschichte|aufsatz|brief|lied|witz|artikel|rede|zusammenfassung)\b",
            lower,
        )),
        "opinion_idiom": bool(re.search(
            r"\b(?:change my mind|convince me|persuade me|"
            r"ändere meine meinung|aendere meine meinung|überzeuge mich|ueberzeuge mich)\b",
            lower,
        )),
    }


def rule_decision(text: str) -> Decision:
    """Fallback without a model: conservative, but not silently 'simple'.

    A request to make or fix something code-shaped (file, path, line, fence,
    code target such as an app, game or website) -> agentic. A question stays
    direct unless it names a file. Planner only on 'big' or several signals.
    """
    f = extract_features(text)
    named = f["has_file_ext"] or f["has_path"] or f["has_line_ref"] or f["code_fence"]
    code = (named or f.get("code_target", False)) and (f["build_words"] or f["bug_words"])
    if not named and (f["question"] or f.get("prose_request") or f.get("opinion_idiom")):
        code = False
    elif f["crash_words"] and f["build_words"]:
        code = True
    route = "agentic" if code else "direct"
    planner = route == "agentic" and (f["big_words"] or (f["has_file_ext"] and f["words"] > 60))
    return Decision(
        route=route, planner=bool(planner), source="rule", confidence=0.0,
        reason="local features", details=f,
    )


def clear_rule_decision(text: str) -> Decision | None:
    """The rules alone, when they are sure: a request to make or fix
    something code-shaped, or a question that names no file. Small judge
    models got exactly these wrong (measured 2026-12-11: rules 90/96, judge
    first 85/96, rules for clear cases and the judge for the rest 92/96).
    None = unclear, the judge decides."""
    d = rule_decision(text)
    f = d.details
    named = f["has_file_ext"] or f["has_path"] or f["has_line_ref"] or f["code_fence"]
    if d.route == "agentic":
        d.reason = "clear request"
        return d
    if f["question"] and not named:
        d.reason = "question"
        return d
    return None


def is_small_talk(text: str) -> bool:
    """Nothing request-like: no build or bug word, no code target, no file.
    Only these may skip routing as "trivial" ("Build me a snake game" has
    five words and went to chat that way)."""
    f = extract_features(text)
    return not (f["build_words"] or f["bug_words"] or f["code_target"] or f["has_file_ext"]
                or f["has_path"] or f["code_fence"] or f["has_line_ref"])


def heuristic_planner(text: str, route: str = "agentic", features: dict | None = None) -> bool:
    """Does this agentic task need a plan? Deterministic, free of cost.

    When in doubt NO: a wrong "yes" costs a model switch plus minutes,
    a wrong "no" only some structure in the approach. "Yes" only on clear
    evidence: project from scratch, several files, unknown cause, long task.
    """
    if route != "agentic":
        return False
    f = features or extract_features(text)
    if f.get("big_words"):
        return True
    if int(f.get("file_mentions") or 0) >= 2:
        return True
    if f.get("bug_words") and not f.get("has_line_ref"):
        # Error picture without a concrete location: diagnose first
        return True
    if f.get("multi_action") and int(f.get("words") or 0) > 10:
        # "add a highscore ... and fix the tunnel wrap" - several tasks
        return True
    if f.get("ui_words") and f.get("build_words") and int(f.get("words") or 0) > 12:
        # "add a menu with three buttons and a settings screen" - several places
        return True
    if f.get("small_edit_words") and int(f.get("file_mentions") or 0) <= 1:
        return False
    return int(f.get("words") or 0) > 60


def _labels_of(value) -> list[str]:
    """gliner2 returns str, list[str] or list[dict] depending on the task."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        lab = value.get("label")
        return [str(lab)] if lab else []
    out: list[str] = []
    for item in value:
        if isinstance(item, dict) and item.get("label"):
            out.append(str(item["label"]))
        elif isinstance(item, str):
            out.append(item)
    return out


def _scores_of(value) -> dict[str, float]:
    """Label -> confidence, as far as the backend sends it along."""
    if isinstance(value, dict):
        lab = value.get("label")
        if lab:
            try:
                return {str(lab): float(value.get("confidence") or 0.0)}
            except (TypeError, ValueError):
                return {str(lab): 0.0}
        return {}
    out: dict[str, float] = {}
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict) and item.get("label"):
                try:
                    out[str(item["label"])] = float(item.get("confidence") or 0.0)
                except (TypeError, ValueError):
                    out[str(item["label"])] = 0.0
    return out


class DeciderUnavailable(RuntimeError):
    """Encoder backend is not installed or could not be loaded."""


class EncoderBackend:
    """GLiNER2.5 as the route/planner classifier (CPU, optional).

    The model delivers its own confidence; we take the best label value
    as confidence and escalate to the judge below the threshold.
    """

    def __init__(self, model_name: str = "fastino/GLiNER2.5-Decide") -> None:
        self.model_name = model_name
        self._model = None
        self._lock = threading.Lock()

    def unload(self) -> None:
        """Release the model (RAM) - DECIDER-UNLOAD (2026-10-22).

        Only the loaded model object is discarded (the ~1.8 GB
        safetensors - the biggest chunk); torch/transformers stay
        imported. The next decide() reloads it if needed (~18 s)."""
        with self._lock:
            self._model = None

    def available(self) -> bool:
        try:
            importlib.import_module("gliner2")  # optional extra, not in the type check env
        except (ImportError, OSError) as exc:
            logger.debug("[DECIDER] gliner2 not importable: %s", exc)
            return False
        return True

    def _ensure(self):
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is not None:
                return self._model
            try:
                AutoExtractor = importlib.import_module("gliner2").AutoExtractor
            except (ImportError, OSError, AttributeError) as exc:  # missing package or missing libs
                raise DeciderUnavailable(f"gliner2 not installed: {exc}") from exc
            logger.info("[DECIDER] loading %s (CPU, once per process)", self.model_name)
            t0 = time.perf_counter()
            self._model = AutoExtractor.from_pretrained(self.model_name)
            logger.info("[DECIDER] %s ready in %.1fs", self.model_name, time.perf_counter() - t0)
            return self._model

    def decide(self, text: str, want_planner: bool = True) -> tuple[str, float, dict]:
        """Classify the action(s) and map them to a route.

        A multi-label call for the actions (plus optionally the planner head).
        Measured: 12/12 route hits, ~630 ms on the CPU of an 8-core Ryzen.
        """
        model = self._ensure()
        _t_inf = time.perf_counter()
        tasks: dict = {"action": {"labels": dict(ACTION_LABELS), "multi_label": True}}
        if want_planner:
            tasks["plan"] = {"labels": dict(PLANNER_LABELS)}
        out = model.classify_text(text, tasks, include_confidence=True)

        fired = _labels_of(out.get("action"))
        scores = _scores_of(out.get("action"))
        agentic = [l for l in fired if l in AGENTIC_ACTIONS]
        direct = [l for l in fired if l in DIRECT_ACTIONS]
        if agentic:
            route = "agentic"
            conf = max((scores.get(l, 0.0) for l in agentic), default=0.0)
        elif direct:
            route = "direct"
            conf = max((scores.get(l, 0.0) for l in direct), default=0.0)
        else:
            # nothing fired: no opinion -> confidence 0, the caller escalates
            route = "direct"
            conf = 0.0

        details: dict = {"actions": fired, "scores": scores,
                         "inference_ms": round((time.perf_counter() - _t_inf) * 1000.0, 1)}
        plan = out.get("plan")
        if isinstance(plan, dict) and plan.get("label"):
            details["planner"] = plan
        elif isinstance(plan, list) and plan:
            details["planner"] = plan[0] if isinstance(plan[0], dict) else {"label": str(plan[0])}
        return route, conf, details


class DecisionCache:
    """Small LRU: identical prompts cost no inference (test runs!).

    PERSISTENT (2026-10-22): with `path` the cache survives engine restarts -
    without it the first run after a restart routes unbuffered. Reads and
    writes are best-effort: any IO disturbance degrades to in-memory,
    never a routing error. Entries age via TTL (default 7 days -
    changes to matchers/calibration make old decisions
    unfavorable; the key only covers settings changes).
    """

    def __init__(self, size: int = 512, path: "Path | str | None" = None,
                 ttl_s: int = 7 * 86400) -> None:
        self.size = size
        self.path = Path(path) if path else None
        self.ttl_s = int(ttl_s)
        self._data: dict = {}
        self._ts: dict = {}
        self._order: list = []
        self._lock = threading.Lock()
        self._loaded = False

    @staticmethod
    def key(text: str, model: str, settings: dict | None = None) -> str:
        """Key from prompt + model + decision parameters.

        Threshold and planner source belong to it: otherwise the cache keeps
        delivering the old decision after a settings change.
        """
        _st = settings or {}
        _extra = f"{_threshold_from(_st)}|{_planner_from(_st)}"
        _norm = re.sub(r"\s+", " ", str(text or "")).strip().lower()
        raw = f"{model}\x00{_extra}\x00{_norm}"
        return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()

    def _load_locked(self) -> None:
        """Disk -> memory (once per process). Best-effort."""
        self._loaded = True
        if self.path is None:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            entries = raw.get("entries") or {}
            now = time.time()
            for key, rec in entries.items():
                if int(rec.get("ts") or 0) + self.ttl_s < now:
                    continue
                self._data[key] = Decision(**(rec.get("decision") or {}))
                self._ts[key] = float(rec.get("ts") or 0)
                self._order.append(key)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError) as exc:
            logger.debug("[DECIDER] cache load failed: %s", exc)
            self._data, self._ts, self._order = {}, {}, []

    def _save_locked(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            entries = {}
            for key in self._order:
                d = self._data.get(key)
                if d is None:
                    continue
                dec = d.to_dict()
                try:
                    json.dumps(dec)
                except (TypeError, ValueError):
                    dec.pop("details", None)
                entries[key] = {"decision": dec, "ts": self._ts.get(key, time.time())}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": 1, "entries": entries},
                                      ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except (OSError, TypeError, ValueError) as exc:
            logger.debug("[DECIDER] cache save failed: %s", exc)

    def get(self, key: str) -> Decision | None:
        with self._lock:
            if not self._loaded:
                self._load_locked()
            hit = self._data.get(key)
            if hit is None:
                return None
            if self._ts.get(key, 0) + self.ttl_s < time.time():
                self._data.pop(key, None)
                self._ts.pop(key, None)
                self._order.remove(key)
                return None
            self._order.remove(key)
            self._order.append(key)
            return hit

    def put(self, key: str, value: Decision) -> None:
        with self._lock:
            if not self._loaded:
                self._load_locked()
            if key not in self._data:
                self._order.append(key)
            self._data[key] = value
            self._ts[key] = time.time()
            while len(self._order) > self.size:
                _old = self._order.pop(0)
                self._data.pop(_old, None)
                self._ts.pop(_old, None)
            self._save_locked()


# ── Resolver: the only place that turns switches into a route ──────
def decide_from_signals(settings: dict, text: str, *,
                        forced_complexity: str | None = None,
                        encoder_decision: "Decision | None" = None,
                        judge_level: str = "",
                        judge_confidence: float = 0.0) -> Decision:
    """Pure decision logic - no I/O, no threads, no model.

    Precedence:  force  >  decider (when confident)  >  judge  >  rules
    `encoder_decision` and `judge_level` are signals already determined; callers
    without them leave them empty. Sync and async use exactly this function.
    """
    decider_mode = _mode_from(settings, "routing_decider")
    judge_mode = _mode_from(settings, "routing_judge")
    planner_src = _planner_from(settings)
    threshold = _threshold_from(settings)
    if planner_src == "auto":
        # free and without GPU: the heuristic (the encoder cannot do the planner)
        planner_src = "heuristic"

    # 1. hard overrides
    _forced = str(forced_complexity or "")
    if _forced == "trivial":
        return Decision(route="direct", planner=False, source="force",
                        reason="forced trivial")
    if _forced == "complex":
        return Decision(route="agentic", planner=(planner_src != "never"),
                        source="force", reason="forced complex")
    if _forced == "simple":
        return Decision(route="direct", planner=False, source="force", reason="forced simple")
    if str(forced_complexity or "") == "code_duo":
        return Decision(route="agentic", planner=(planner_src != "never"), source="force",
                        reason="forced code_duo")

    escalated = False
    decision: Decision | None = None

    # 2. Decider
    if encoder_decision is not None and decider_mode != "off":
        if decider_mode == "shadow":
            logger.info("[DECIDER][SHADOW] would route=%s planner=%s conf=%.2f",
                        encoder_decision.route, encoder_decision.planner, encoder_decision.confidence)
        elif encoder_decision.confidence >= threshold:
            decision = Decision(**encoder_decision.to_dict())
            decision.source = "decider"
        else:
            escalated = True
            logger.info("[DECIDER] low confidence %.2f < %.2f -> escalate",
                        encoder_decision.confidence, threshold)

    # 3. Clear cases by rule, the judge only for the rest
    if decision is None and judge_mode != "off":
        decision = clear_rule_decision(text)
        if decision is not None:
            decision.escalated = escalated
    if decision is None and judge_mode != "off" and str(judge_level or ""):
        lvl = str(judge_level).strip().lower()
        if lvl in ("trivial", "simple"):
            decision = Decision(route="direct", planner=False, source="judge",
                                confidence=float(judge_confidence or 0.0),
                                escalated=escalated, reason=f"judge level={lvl}")
        elif lvl in ("complex", "code_duo", "duo"):
            decision = Decision(route="agentic", planner=True, source="judge",
                                confidence=float(judge_confidence or 0.0),
                                escalated=escalated, reason=f"judge level={lvl}")

    # 4. Rules
    if decision is None:
        decision = rule_decision(text)
        decision.escalated = escalated
        if escalated and encoder_decision is not None:
            # The decider was unsure and there is no judge: its route is the better
            # signal than pure keyword rules - but marked as "unsure".
            decision = Decision(**encoder_decision.to_dict())
            decision.source = "decider-partial"
            decision.escalated = True

    # 5. Apply the planner source
    if planner_src == "heuristic":
        decision.planner = heuristic_planner(text, decision.route)
    if planner_src == "judge" and str(judge_level or ""):
        # The route may have come from the decider; the judge answers the planner question
        decision.planner = str(judge_level).strip().lower() in ("complex", "code_duo", "duo")
    if planner_src == "never":
        decision.planner = False
    elif planner_src == "always":
        decision.planner = decision.route == "agentic"
    elif planner_src == "decider":
        # The decider decision wins; without an encoder signal no planner
        decision.planner = bool(encoder_decision.planner) if encoder_decision is not None else False
    # planner_src == "judge": the judge has already set planner above
    return decision


def _encoder_decision_sync(encoder, text: str, want_planner: bool) -> "Decision | None":
    """Ask the encoder synchronously (tests/CLI); None when it cannot."""
    if encoder is None:
        return None
    t0 = time.perf_counter()
    try:
        route, conf, details = encoder.decide(text, want_planner=want_planner)
    except DeciderUnavailable as exc:
        logger.warning("[DECIDER] unavailable, falling back: %s", exc)
        return None
    return Decision(
        route=route,
        planner=_encoder_planner_flag(details, route),
        source="decider", confidence=conf,
        latency_ms=float(details.get("inference_ms") or (time.perf_counter() - t0) * 1000.0),
        details=details,
    )


def resolve(settings: dict, text: str, *, forced_complexity: str | None = None,
            encoder: EncoderBackend | None = None,
            judge_call=None, cache: DecisionCache | None = None) -> Decision:
    """Sync variant (tests, CLI, scripts). The judge is only asked when it is
    needed and `judge_call` is set."""
    if str(forced_complexity or "").strip():
        # any forced value is a hard override: neither encoder nor judge
        return decide_from_signals(settings, text, forced_complexity=forced_complexity)

    decider_mode = _mode_from(settings, "routing_decider")
    _planner_src_eff = _planner_from(settings)
    if _planner_src_eff == "auto":
        _planner_src_eff = "heuristic"
    planner_goal = _planner_src_eff in ("decider", "auto")
    enc_dec: Decision | None = None
    if decider_mode != "off" and encoder is not None:
        key = DecisionCache.key(text, encoder.model_name, settings) if cache is not None else ""
        cached = cache.get(key) if (cache is not None and key) else None
        if cached is not None:
            enc_dec = Decision(**cached.to_dict())
            logger.info("[DECIDER] cache hit route=%s planner=%s", enc_dec.route, enc_dec.planner)
        else:
            enc_dec = _encoder_decision_sync(encoder, text, planner_goal)
            if enc_dec is not None and cache is not None and key:
                cache.put(key, Decision(**enc_dec.to_dict()))

    judge_level, judge_conf = "", 0.0
    _need_judge = (decider_mode == "shadow" or enc_dec is None
                   or enc_dec.confidence < _threshold_from(settings)
                   or _planner_src_eff == "judge")
    if _need_judge and _planner_src_eff != "judge" and clear_rule_decision(text) is not None:
        _need_judge = False   # the rules are sure: no judge load
    if judge_call is not None and _mode_from(settings, "routing_judge") != "off" and _need_judge:
            try:
                judge_level, judge_conf = judge_call(text)
            except (RuntimeError, ValueError, TypeError, KeyError, LookupError,
                    TimeoutError, OSError) as exc:
                logger.warning("[JUDGE] failed, using rules: %s", exc)
    return decide_from_signals(settings, text, forced_complexity=forced_complexity,
                               encoder_decision=enc_dec, judge_level=judge_level,
                               judge_confidence=judge_conf)


async def decide_async(settings: dict, text: str, *, forced_complexity: str | None = None,
                       judge_call_async=None) -> Decision:
    """Runtime variant: encoder in a worker thread, judge in the event loop."""
    import asyncio

    _forced = str(forced_complexity or "").strip()
    if _forced:
        # A forced complexity is a hard override: no encoder load, no judge
        # (live 2026-10-31: forced "trivial" still loaded the judge model).
        return decide_from_signals(settings, text, forced_complexity=_forced)

    decider_mode = _mode_from(settings, "routing_decider")
    planner_goal = _planner_from(settings) == "decider"
    enc_dec: Decision | None = None

    if decider_mode != "off":
        enc = backend(_model_from(settings))
        key = DecisionCache.key(text, enc.model_name, settings)
        cached = cache().get(key)
        if cached is not None:
            enc_dec = Decision(**cached.to_dict())
            logger.info("[DECIDER] cache hit route=%s planner=%s", enc_dec.route, enc_dec.planner)
        else:
            def _run_encoder():
                return enc.decide(text, want_planner=planner_goal)

            t0 = time.perf_counter()
            # A cold start loads ~1.8 GB safetensors (measured 18 s) - 60 s headroom
            try:
                route, conf, details = await asyncio.wait_for(
                    asyncio.to_thread(_run_encoder), timeout=60.0)
                enc_dec = Decision(
                    route=route,
                    planner=_encoder_planner_flag(details, route),
                    source="decider", confidence=conf,
                    # honest latency: the pure inference, not the cold start
                    latency_ms=float(details.get("inference_ms")
                                     or (time.perf_counter() - t0) * 1000.0),
                    details=details,
                )
                cache().put(key, Decision(**enc_dec.to_dict()))
            except (DeciderUnavailable, TimeoutError, RuntimeError, OSError, ValueError) as exc:
                logger.warning("[DECIDER] unavailable/failed (%s: %s) - falling back",
                               type(exc).__name__, exc)
                enc_dec = None

    _planner_src_eff = _planner_from(settings)
    if _planner_src_eff == "auto":
        _planner_src_eff = "heuristic"
    _need_judge = (decider_mode == "shadow" or enc_dec is None
                   or enc_dec.confidence < _threshold_from(settings)
                   or _planner_src_eff == "judge")
    if _need_judge and _planner_src_eff != "judge" and clear_rule_decision(text) is not None:
        _need_judge = False   # the rules are sure: no judge load
    judge_level, judge_conf = "", 0.0
    if judge_call_async is not None and _mode_from(settings, "routing_judge") != "off" and _need_judge:
        try:
            judge_level, judge_conf = await judge_call_async(text)
        except (RuntimeError, ValueError, TypeError, KeyError, LookupError,
                TimeoutError, OSError) as exc:
            logger.warning("[JUDGE] failed, using rules: %s", exc)

    return decide_from_signals(settings, text, forced_complexity=forced_complexity,
                               encoder_decision=enc_dec, judge_level=judge_level,
                               judge_confidence=judge_conf)


def complexity_for(decision: Decision) -> str:
    """Resolver result -> engine-internal `complexity` value (without pipeline)."""
    return "code_duo" if decision.route == "agentic" else "simple"


_CACHE = DecisionCache(
    path=Path(__file__).resolve().parent.parent / "context" / "decider_cache.json")
_BACKEND: EncoderBackend | None = None
_BACKEND_LOCK = threading.Lock()


def backend(model_name: str = "fastino/GLiNER2.5-Decide") -> EncoderBackend:
    """One backend process-wide (load the model only once)."""
    global _BACKEND
    with _BACKEND_LOCK:
        if _BACKEND is None or _BACKEND.model_name != model_name:
            _BACKEND = EncoderBackend(model_name)
        return _BACKEND


def cache() -> DecisionCache:
    return _CACHE


def unload_encoder() -> None:
    """DECIDER-UNLOAD (2026-10-22, user request): routing_decider off shall
    release the RAM - the loaded encoder model (~1.8 GB) is
    discarded. The next enable reloads it (~18 s cold start)."""
    global _BACKEND
    with _BACKEND_LOCK:
        if _BACKEND is not None:
            _BACKEND.unload()
        _BACKEND = None


def react_to_routing_settings(settings: dict | None) -> None:
    """To be called from applying the settings (POST /settings): releases the
    encoder model when the decider is off. Best-effort -
    routing must never break here."""
    try:
        if _mode_from(settings or {}, "routing_decider") == "off":
            unload_encoder()
    except (TypeError, ValueError, KeyError, OSError) as exc:
        logger.debug("[DECIDER] react failed: %s", exc)
