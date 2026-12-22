


from __future__ import annotations

from contextlib import suppress
import json
import sqlite3
import time
import re
import math
import threading
import hashlib
import logging
from pathlib import Path

from utils.file import norm_rel_path, paths_match, project_key, write_json_atomic

logger = logging.getLogger("hivemind.memory")

# PERF-4 FIX: Pre-compile regex — re.findall() recompiles the pattern on every
# call which is expensive when called hundreds of times per distillation cycle.
_TOKENIZE_RE = re.compile(r"[a-zA-Z0-9_./:-]+")


def _now_iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S')


def _norm_path(p: str) -> str:
    return norm_rel_path(p)


def _path_matches(stored: str, query: str) -> bool:
    return paths_match(stored, query)


def _tokenize(text: str) -> list[str]:
    if not text:
        return []
    return _TOKENIZE_RE.findall(text.lower())


_EMBED_VERSION = 2


def _hash_embedding(text: str, dims: int = 96) -> list[float]:
    """
    Lightweight fallback embedding without external dependencies.
    Uses hashed token bins + L2 normalization for cosine similarity.

    PERF-2 FIX: Uses Python's built-in hash() instead of MD5 for non-crypto
    purposes. hash() is ~5-10× faster than hashlib.md5 and sufficient for
    bin assignment. The result is still deterministic within a process.
    """
    vec = [0.0] * dims
    toks = _tokenize(text)
    if not toks:
        return vec
    for tok in toks:
        h = int(hashlib.md5(tok.encode("utf-8", errors="ignore")).hexdigest(), 16)
        idx = h % dims
        sign = -1.0 if (h & 1) else 1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


_FTS_STATE: bool | None = None


def _fts_available() -> bool:
    """SQLite FTS5 is compiled into Python's bundled sqlite on Windows and most
    Linux builds. Probed once."""
    global _FTS_STATE
    if _FTS_STATE is None:
        try:
            import sqlite3
            _c = sqlite3.connect(":memory:")
            _c.execute("CREATE VIRTUAL TABLE _probe USING fts5(x)")
            _c.close()
            _FTS_STATE = True
        except Exception:            # sqlite3 missing FTS5: use the fallback
            _FTS_STATE = False
    return bool(_FTS_STATE)


_FTS_WORD = re.compile(r"[\w]+", re.UNICODE)


def _fts_query(text: str) -> str:
    """Turn free text into a safe FTS5 MATCH expression (OR of quoted terms)."""
    terms = [t for t in _FTS_WORD.findall((text or "").lower()) if len(t) >= 2]
    if not terms:
        return ""
    # prefix match for longer words catches "authentication" for "auth"
    parts = [f'"{t}"*' if len(t) >= 3 else f'"{t}"' for t in terms[:12]]
    return " OR ".join(parts)


def _fts_query_conn(conn, match: str, limit: int) -> list[tuple[int, float]]:
    rows = conn.execute(
        "SELECT rowid, bm25(docs) AS rank FROM docs WHERE docs MATCH ? "
        "ORDER BY rank LIMIT ?",
        (match, max(1, int(limit))),
    ).fetchall()
    strengths = [(int(rowid) - 1, max(0.0, -float(rank))) for rowid, rank in rows]
    best = max((st for _i, st in strengths), default=0.0)
    if best <= 0.0:
        return [(idx, 0.5) for idx, _st in strengths]
    return [(idx, round(st / best, 4)) for idx, st in strengths]


def _fts_build_conn(docs_iter):
    import sqlite3
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.execute("CREATE VIRTUAL TABLE docs USING fts5(body, tokenize='porter unicode61')")
    conn.executemany("INSERT INTO docs(rowid, body) VALUES (?, ?)", docs_iter)
    return conn


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return float(sum(x * y for x, y in zip(a, b)))


def _recall_marker(path: str = '') -> str:
    """Recall marker used when a tool output is evicted from context."""
    _p = _norm_path(path) or 'tool output'
    return (
        f"[System: Content of {_p} evicted to save context. "
        "Use read_file or rerun the tool if needed again.]"
    )


class ToolContextLRU:
    """
    Tracks tool-output relevance for semantic context eviction.

    Design:
    - conversational turns remain untouched
    - only tool-output entries are TTL-decayed and evicted first
    """

    def __init__(self, default_ttl: int = 3, pathless_ttl: int | None = None):
        self.default_ttl = max(1, int(default_ttl or 3))
        # Path-less outputs (run_bash/run_python/web) live twice as long as
        # file-read outputs before they are decay-eligible - they cannot be
        # refreshed via a focus path, but stale large payloads still age out.
        self.pathless_ttl = max(1, int(pathless_ttl or (self.default_ttl * 2)))
        self._entries: list[dict] = []
        self._turn = 0

    def register(
        self,
        message_index: int,
        path: str = '',
        size_chars: int = 0,
        kind: str = 'tool_output',
        ttl_override: int | None = None,
        paths: list[str] | None = None,
    ):
        _p = _norm_path(path)
        _ps: list[str] = []
        for _raw_p in (paths or ()):
            _np = _norm_path(_raw_p)
            if _np and _np not in _ps:
                _ps.append(_np)
        if _p and _p not in _ps:
            _ps.insert(0, _p)
        elif not _p and _ps:
            _p = _ps[0]
        if ttl_override is not None:
            _ttl = max(1, int(ttl_override or 1))
        elif _p:
            _ttl = self.default_ttl
        else:
            _ttl = self.pathless_ttl
        self._entries.append({
            'idx': int(message_index),
            'path': _p,
            'paths': _ps,
            'ttl': _ttl,
            'size_chars': max(0, int(size_chars or 0)),
            'kind': str(kind or 'tool_output'),
            'evicted': False,
            'turn': self._turn,
        })

    def decay(self, focus_path: str = ''):
        self._turn += 1
        f = _norm_path(focus_path)
        # The most recent path-less output stays fresh (like a focus refresh);
        # older path-less outputs age at half rate so they eventually become
        # evictable instead of blocking budget forever.
        newest_pathless: dict | None = None
        for e in self._entries:
            if e.get('evicted'):
                continue
            ep = e.get('path', '')
            eps = e.get('paths') or ()
            if f and (_path_matches(ep, f) or any(_path_matches(xp, f) for xp in eps)):
                e['ttl'] = self.default_ttl
                e['turn'] = self._turn
            elif not ep:
                # newest = highest turn, then highest message index (later
                # messages are appended later even within the same turn)
                if newest_pathless is None:
                    newest_pathless = e
                else:
                    _newer_turn = int(e.get('turn', 0)) > int(newest_pathless.get('turn', 0))
                    _same_turn_newer_idx = (
                        int(e.get('turn', 0)) == int(newest_pathless.get('turn', 0))
                        and int(e.get('idx', 0)) > int(newest_pathless.get('idx', 0))
                    )
                    if _newer_turn or _same_turn_newer_idx:
                        newest_pathless = e
        if newest_pathless is not None:
            newest_pathless['ttl'] = self.pathless_ttl
            newest_pathless['turn'] = self._turn
        for e in self._entries:
            if e.get('evicted'):
                continue
            ep = e.get('path', '')
            eps = e.get('paths') or ()
            if ep:
                if f and (_path_matches(ep, f) or any(_path_matches(xp, f) for xp in eps)):
                    continue  # already refreshed above
                e['ttl'] = max(0, int(e.get('ttl', self.default_ttl)) - 1)
            else:
                if e is newest_pathless:
                    continue  # fresh path-less output kept
                # half-rate ageing for older path-less outputs
                if (self._turn - int(e.get('turn', 0))) % 2 == 0:
                    e['ttl'] = max(0, int(e.get('ttl', self.pathless_ttl)) - 1)

    def mark_evicted(self, message_index: int, evicted: bool = True):
        for e in self._entries:
            if e.get('idx') == int(message_index):
                e['evicted'] = evicted

    def alive_by_path(self, path: str, kind: str | None = None) -> list[dict]:
        """Alive (not yet evicted) entries for one normalized path.

        Returned oldest-registered first - so callers evict the earliest
        duplicate / stale read first.
        """
        _p = _norm_path(path)
        hits = [
            e for e in self._entries
            if not e.get('evicted')
            and (_path_matches(e.get('path', ''), _p) or any(_path_matches(xp, _p) for xp in (e.get('paths') or ())))
            and (kind is None or e.get('kind') == kind)
        ]
        hits.sort(key=lambda e: (int(e.get('turn', 0)), int(e.get('idx', 0))))
        return hits

    def candidates(self) -> list[dict]:
        """Lowest TTL first, then oldest, then largest payload."""
        alive = [e for e in self._entries if not e.get('evicted')]
        alive.sort(key=lambda e: (int(e.get('ttl', 0)), int(e.get('turn', 0)), -int(e.get('size_chars', 0))))
        return alive

    def reset(self):
        self._entries = []
        self._turn = 0


class Memory:


    
    def __init__(self, persist_path=None):


        self._store: dict = {}
        self._session: list = []
        self._path = None
        self._insight_path: Path | None = None
        self._insights: list[dict] = []
        self._insight_lock = threading.RLock()
        self._fts_lock = threading.Lock()
        self._fts_conn = None
        self._fts_key: tuple | None = None
        # PERF-3 FIX: Debounced persistence — avoid writing the full JSON file on
        # every single insight add. Multiple insights per loop (up to 8) would
        # trigger 8× ~100KB writes under the lock. Instead, mark dirty and let
        # the next distillation cycle (run_soul_cycle) or explicit flush write it.
        self._insights_dirty: bool = False
        self._insight_persist_interval: float = 5.0  # seconds
        self._insight_last_persist: float = 0.0
        if persist_path:
            self._path = persist_path if hasattr(persist_path, 'read_text') else Path(persist_path)
            if self._path.exists():
                try:
                    data = json.loads(self._path.read_text(encoding='utf-8'))
                    raw  = data.get('memories', {})
                    for k, v in raw.items():
                        if isinstance(v, dict):
                            self._store[k] = v
                        else:
                            self._store[k] = {'value': str(v), 'saved_at': ''}
                except (OSError, ValueError, TypeError, AttributeError) as exc:
                    logger.debug("memory store not loaded from %s: %s", self._path, exc)
            try:
                self._insight_path = self._path.parent / 'learning_logs' / 'memories_db.json'
                if self._insight_path.exists():
                    raw_db = json.loads(self._insight_path.read_text(encoding='utf-8'))
                    if isinstance(raw_db, list):
                        self._insights = [x for x in raw_db if isinstance(x, dict)]
            except Exception:
                self._insights = []
        if self._insights:
            self._refresh_insight_embeddings()

    def _refresh_insight_embeddings(self):
        changed = False
        for rec in self._insights:
            if not isinstance(rec, dict):
                continue
            if rec.get("embedding_v") != _EMBED_VERSION:
                txt = str(rec.get("insight", "")).strip()
                if not txt:
                    continue
                rec["embedding"] = _hash_embedding(txt)
                rec["embedding_v"] = _EMBED_VERSION
                changed = True
        if changed:
            self._insights_dirty = True
            self._do_persist_insights()

    def remember_repo_insight(self, insight: str, trigger_path: str = '', source: str = 'critic',
                              relevance_score: float = 1.0, workspace: str = '') -> bool:
        """
        Saves a compact repository insight in a lightweight vector store.
        relevance_score: Initial score (0.0-1.0). Insight Extractor seeds this
        with its confidence; other callers default to 1.0.
        workspace: the project the insight belongs to; it is only shown again
        in runs on that project.
        Thread-safe: protected by _insight_lock.
        """
        txt = (insight or '').strip()
        if not txt:
            return False
        _ws_str = ''
        if workspace:
            try:
                _ws_str = str(Path(workspace).expanduser().resolve())
            except (OSError, RuntimeError, ValueError):
                _ws_str = str(workspace)
        rec = {
            'insight': txt[:400],
            'trigger_path': _norm_path(trigger_path),
            # readable path for the Insights view; compared via project_key
            'workspace': _ws_str,
            'source': str(source or 'critic')[:40],
            'saved_at': _now_iso(),
            'embedding': _hash_embedding(txt),
            'embedding_v': _EMBED_VERSION,
            'relevance_score': max(0.0, min(1.0, float(relevance_score))),
            'merge_count': 1,
        }
        with self._insight_lock:
            self._insights.append(rec)
            # NOTE: No blind FIFO trim here — SkillDistiller._evict() handles
            # compaction by relevance_score. After distillation the list is sorted
            # by relevance (highest first), so a FIFO [-N:] would kill the BEST
            # entries. Instead, keep the top-500 by relevance_score.
            if len(self._insights) > 500:
                self._insights.sort(key=lambda x: float(x.get('relevance_score', 0)), reverse=True)
                self._insights = self._insights[:500]
            # PERF-3 FIX: Debounced persist — mark dirty instead of writing every time.
            # Actual write happens in flush_insights_if_dirty() or _persist_insights()
            # when the interval has elapsed.
            self._insights_dirty = True
            self._maybe_persist_insights()
        return True

    def query_repo_insights(self, query: str, trigger_path: str = '', top_k: int = 2,
                            min_score: float = 0.12, workspace: str = '') -> list[dict]:
        """
        Returns top-k relevant insights by cosine similarity.
        Only insights of the same project (workspace); same-path hints first.
        Thread-safe: reads _insights under lock.
        """
        _project = project_key(workspace)
        with self._insight_lock:
            insights_snapshot = [r for r in self._insights if project_key(r.get('workspace')) == _project]
        if not insights_snapshot:
            return []
        q = (query or '').strip()
        if not q:
            return []
        tp = _norm_path(trigger_path)
        limit = max(1, int(top_k or 2))
        scored: list[dict] = []

        # FTS5 first: real term overlap with stemming + prefix match.
        use_fts = _fts_available()
        ranked: list[tuple[int, float]] = []
        if use_fts:
            ranked = self._fts_rank_cached(q, insights_snapshot, limit * 8)

        def _path_match(rec: dict) -> int:
            rp = _norm_path(rec.get('trigger_path', ''))
            return 1 if (tp and rp and (tp.startswith(rp) or rp.startswith(tp))) else 0

        if ranked or use_fts:
            for idx, score in ranked:
                rec = insights_snapshot[idx]
                if score >= float(min_score):
                    scored.append({'score': round(score, 4),
                                   '_pm': _path_match(rec), **rec})
        else:
            # fallback: the old hash-bin cosine (no FTS5 in this sqlite build)
            q_emb = _hash_embedding(q)
            for rec in insights_snapshot:
                emb = rec.get('embedding') or []
                if not isinstance(emb, list):
                    continue
                score = _cosine(q_emb, emb)
                if score >= float(min_score):
                    scored.append({'score': round(score, 4),
                                   '_pm': _path_match(rec), **rec})
        # PATH FIRST (the caller asks for hints about a file): a same-path
        # insight outranks a better-scoring one from elsewhere. An additive
        # bonus could not do that once the scores are normalized to the best
        # hit (a 0.35 gap swallows any small bonus).
        scored.sort(key=lambda r: (r.get('_pm', 0), r.get('score', 0.0)), reverse=True)
        out = []
        for rec in scored[:limit]:
            rec = dict(rec)
            rec.pop('_pm', None)
            out.append(rec)
        return out

    def _fts_rank_cached(
        self, query: str, insights_snapshot: list[dict], limit: int
    ) -> list[tuple[int, float]]:
        match = _fts_query(query)
        if not match or not insights_snapshot:
            return []
        docs_key = tuple((id(rec), str(rec.get('insight') or '')) for rec in insights_snapshot)
        with self._fts_lock:
            if self._fts_conn is None or self._fts_key != docs_key:
                old = self._fts_conn
                self._fts_conn = None
                self._fts_key = None
                if old is not None:
                    with suppress(sqlite3.Error):
                        old.close()
                try:
                    self._fts_conn = _fts_build_conn(
                        (i + 1, text) for i, (_rid, text) in enumerate(docs_key)
                    )
                    self._fts_key = docs_key
                except sqlite3.Error as _e:
                    logger.debug("[Memory] FTS index build failed: %s", _e)
                    return []
            try:
                return _fts_query_conn(self._fts_conn, match, limit)
            except sqlite3.Error as _e:
                logger.debug("[Memory] FTS query failed: %s", _e)
                return []

    def _maybe_persist_insights(self):
        """PERF-3: Debounced persist — only writes if enough time has elapsed."""
        if not self._insight_path or not self._insights_dirty:
            return
        now = time.time()
        if now - self._insight_last_persist < self._insight_persist_interval:
            return
        self._do_persist_insights()

    def flush_insights_if_dirty(self):
        """Force-persist if dirty. Called by run_soul_cycle after distillation."""
        if not self._insights_dirty:
            return
        with self._insight_lock:
            self._do_persist_insights()

    def _do_persist_insights(self):
        """Actual write — must be called under _insight_lock."""
        if not self._insight_path:
            return
        try:
            self._insight_path.parent.mkdir(parents=True, exist_ok=True)
            write_json_atomic(self._insight_path, self._insights)
            self._insights_dirty = False
            self._insight_last_persist = time.time()
        except Exception as _e:
            logger.warning(
                "[Memory] Failed to persist insights to %s: %s",
                self._insight_path, _e
            )

    def _persist_insights(self):
        """Legacy entry point — now forces immediate write (used by distiller)."""
        if not self._insight_path:
            return
        with self._insight_lock:
            self._do_persist_insights()

    def remember(self, key: str, value: str):


        self._store[key] = {'value': str(value), 'saved_at': time.strftime('%Y-%m-%d %H:%M')}
        self._persist()

    def forget(self, key: str) -> bool:


        if key in self._store:
            del self._store[key]
            self._persist()
            return True
        return False

    def list_memories(self):


        for key, data in self._store.items():
            yield key, data.get('value', ''), data.get('saved_at', '')

    def get_all(self) -> dict:
        return {k: v.get('value', '') for k, v in self._store.items()}

    def as_context_string(self) -> str:
        if not self._store:
            return ''
        lines = ['[Stored information]']
        for key, data in self._store.items():
            lines.append('  ' + key + ': ' + data.get('value', ''))
        return '\n'.join(lines)[:2000]

    def add_to_session(self, role: str, content: str):
        if not content or not str(content).strip():
            return
        self._session.append({'role': role, 'content': content})
        if len(self._session) > 40:
            self._session = self._session[-40:]

    def get_session_context(self) -> str:
        if not self._session:
            return ''
        lines = ['[Conversation history]']
        for m in self._session[-10:]:
            prefix = 'User' if m['role'] == 'user' else 'Hivemind'
            lines.append(f'  {prefix}: {m["content"][:200]}')
        return '\n'.join(lines)

    def get_session_messages(self, limit: int = 10, user_cap: int = 600, assistant_cap: int = 1200) -> list:
        if not self._session:
            return []
        msgs = []
        for m in self._session[-limit:]:
            # Assistant messages (code, long outputs) need more room than user messages
            cap = assistant_cap if m['role'] == 'assistant' else user_cap
            msgs.append({
                'role':    m['role'] if m['role'] in ('user', 'assistant') else 'user',
                'content': m['content'][:cap],
            })
        return msgs

    def seed_session(self, msgs: list):


        if not self._session and msgs:
            self._session = [
                {"role": m.get("role") if m.get("role") in ("user", "assistant") else "user",
                 "content": str(m.get("content") or "")}
                for m in msgs[-40:]
            ]

    def clear_session(self):
        self._session = []

    def _persist(self):
        if not self._path:
            return
        try:
            write_json_atomic(self._path, {'memories': self._store})
        except Exception as _e:
            logger.warning(
                "[Memory] Failed to persist memories to %s: %s",
                self._path, _e
            )
