


from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from utils.file import norm_rel_path, paths_match, project_key, read_json_state, write_json_atomic

logger = logging.getLogger("hivemind.memory")

# Notes a project keeps, and the coder sees: few enough to be read every time.
MAX_PROJECT_NOTES = 12


def _now_iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S')


def _norm_path(p: str) -> str:
    return norm_rel_path(p)


def _path_matches(stored: str, query: str) -> bool:
    return paths_match(stored, query)


def _clean_note(note: dict) -> dict:
    """A stored note without the fields of the old word search."""
    return {k: v for k, v in note.items()
            if k not in ('embedding', 'embedding_v', 'relevance_score', 'trigger_paths')}


def _note_rank(note: dict) -> tuple:
    return note.get('merge_count', 1), str(note.get('saved_at', ''))


def _note_applies(note: dict, workspace: str) -> bool:
    """False while the file the note is about is missing."""
    return not note.get('trigger_path') or (Path(workspace) / note['trigger_path']).exists()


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
        if persist_path:
            self._path = persist_path if hasattr(persist_path, 'read_text') else Path(persist_path)
            if self._path.exists():
                try:
                    data = read_json_state(self._path, {})
                    raw  = data.get('memories', {})
                    for k, v in raw.items():
                        if isinstance(v, dict):
                            self._store[k] = v
                        else:
                            self._store[k] = {'value': str(v), 'saved_at': ''}
                except OSError as exc:
                    logger.error("%s is locked: nothing is stored there until the next start (%s)", self._path, exc)
                    self._path = None
                except (ValueError, TypeError, AttributeError) as exc:
                    logger.warning("memory store not loaded from %s: %s", self._path, exc)
            try:
                _db = Path(persist_path).parent / 'learning_logs' / 'memories_db.json'
                self._insights = [_clean_note(x) for x in read_json_state(_db, []) if isinstance(x, dict)
                                  and x.get('source') != 'critic_fail_fix_loop']
                self._insight_path = _db
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                logger.error("project notes not loaded, none are stored until the next start: %s", exc)

    def project_notes(self, workspace: str) -> list[dict]:
        """What earlier runs noted about this project, the most often confirmed
        and then the newest first. A note about a missing file is left out."""
        key = project_key(workspace)
        with self._insight_lock:
            notes = [dict(n) for n in self._insights if key and project_key(n.get('workspace')) == key]
        notes = [n for n in notes if _note_applies(n, workspace)]
        notes.sort(key=_note_rank, reverse=True)
        return notes[:MAX_PROJECT_NOTES]

    def update_project_notes(self, workspace: str, new: list[dict], repeated: set[str], outdated: set[str]) -> None:
        """Store what one run said about the project's notes: `new` ones
        (insight, trigger_path), and the texts of those that came up again or
        are wrong now. A full list loses its least confirmed, oldest notes, and
        first those about a missing file (it may be on another branch)."""
        key = project_key(workspace)
        with self._insight_lock:
            notes = [dict(n) for n in self._insights
                     if project_key(n.get('workspace')) == key and n['insight'] not in outdated]
            for note in notes:
                if note['insight'] in repeated:
                    note.update(merge_count=note.get('merge_count', 1) + 1, saved_at=_now_iso())
            notes.sort(key=lambda n: (_note_applies(n, workspace), _note_rank(n)), reverse=True)
            added = new[:MAX_PROJECT_NOTES]
            notes = notes[:max(0, MAX_PROJECT_NOTES - len(added))] + [
                {'insight': n['insight'], 'trigger_path': str(n.get('trigger_path') or '').replace('\\', '/'),
                 'workspace': str(Path(workspace).resolve()), 'source': 'run',
                 'saved_at': _now_iso(), 'merge_count': 1} for n in added]
            self._insights = [n for n in self._insights if project_key(n.get('workspace')) != key] + notes
            self._persist_insights()

    def forget_note(self, workspace: str, insight: str) -> bool:
        """Delete one note of a project (the button in the UI)."""
        key = project_key(workspace)
        with self._insight_lock:
            kept = [n for n in self._insights
                    if n.get('insight') != insight or project_key(n.get('workspace')) != key]
            found = len(kept) < len(self._insights)
            self._insights = kept
            if found:
                self._persist_insights()
        return found

    def _persist_insights(self):
        if not self._insight_path:
            return
        with self._insight_lock:
            try:
                self._insight_path.parent.mkdir(parents=True, exist_ok=True)
                write_json_atomic(self._insight_path, self._insights)
            except OSError as _e:
                logger.warning("[Memory] Failed to persist insights to %s: %s", self._insight_path, _e)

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
