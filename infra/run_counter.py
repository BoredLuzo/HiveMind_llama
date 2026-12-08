"""Persisted run counter (extracted from server.py)."""
from __future__ import annotations

import json, logging, threading
from pathlib import Path
from utils.file import write_json_atomic as _write_json_atomic

logger = logging.getLogger("hivemind.run_counter")
_run_counter_cache: int | None = None
_run_counter_lock: threading.RLock = threading.RLock()
_pipeline_run_counter_file: Path | None = None

def init_run_counter(counter_file=None, lock=None):
    global _pipeline_run_counter_file, _run_counter_lock
    if counter_file is not None:
        _pipeline_run_counter_file = Path(counter_file)
    if lock is not None:
        _run_counter_lock = lock

def _load_run_counter() -> int:
    """PHASE D: load the run counter from run_counter.json with logging & validation."""
    global _run_counter_cache
    with _run_counter_lock:
        if _run_counter_cache is not None:
            return _run_counter_cache
        if _pipeline_run_counter_file is not None and _pipeline_run_counter_file.exists():
            try:
                _data = json.loads(_pipeline_run_counter_file.read_text())
                _run_counter_cache = int(_data.get("count", 0))
                logger.debug(f"[RUN-COUNTER] loaded from disk: count={_run_counter_cache}")
                return _run_counter_cache
            except (OSError, ValueError, TypeError, AttributeError, KeyError) as e:
                logger.warning(f"[RUN-COUNTER] corrupt or unreadable: {e} | reset to 0")
                _run_counter_cache = 0
                return 0
        logger.info("[RUN-COUNTER] first run | initializing counter")
        _run_counter_cache = 0
        return 0

def _increment_run_counter() -> int:
    """PHASE D: increment the run counter with an atomic disk write & logging."""
    global _run_counter_cache
    with _run_counter_lock:
        count = _load_run_counter() + 1
        _run_counter_cache = count
        # P2 (edge audit 2026-11-03): persisting from a daemon thread outside
        # the lock let two increments land out of order or vanish at exit.
        try:
            if _pipeline_run_counter_file is not None:
                _write_json_atomic(_pipeline_run_counter_file, {"count": int(count)})
            logger.debug(f"[RUN-COUNTER] persisted to disk: count={count}")
        except (OSError, TypeError, ValueError) as e:
            logger.error(f"[RUN-COUNTER] persist failed: {e}")
        logger.info(f"[RUN-COUNTER] incremented: new_count={count}")
    return count

