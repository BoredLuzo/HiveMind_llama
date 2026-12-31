"""Go back in a chat: cut it before one message and put back the files that
its later runs changed.

The tools copy a file before they change it (tools/workspace.py). At the end
of a run those copies are kept next to the chat, together with what the file
looked like when the run was over. A file that looks different by now, or did
when the next run came to it, was changed by someone else, so it is named and
left alone. What a shell
command changes is not known here.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_MAX_FILE = 5 * 1024 * 1024       # a larger file is named, not copied
_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}


def _lock_for(chat_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(chat_id, threading.Lock())


def _folder(chat_id: str) -> Path:
    from routers.chats import _blob_dir
    return _blob_dir(chat_id) / "rewind"      # goes away with the chat


def _load(chat_id: str) -> list[dict]:
    try:
        return json.loads((_folder(chat_id) / "runs.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as err:
        logger.warning("[REWIND] the list of runs is not readable: %s", err)
        return []


def _save(chat_id: str, runs: list[dict]) -> None:
    folder = _folder(chat_id)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"runs.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(runs), encoding="utf-8")
    target = folder / "runs.json"
    for attempt in range(3):
        try:
            tmp.replace(target)
            break
        except PermissionError:
            if attempt == 2:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.02)
    used = {f["before"] for run in runs for f in run["files"].values()}
    for copy in folder.glob("*.bin"):
        if copy.stem not in used:
            copy.unlink(missing_ok=True)
    from routers.chats import _blob_size_cache
    _blob_size_cache.pop(str(folder.parent), None)


def _digest(data: bytes | None) -> str:
    """'' stands for: there is no such file."""
    return "" if data is None else hashlib.sha256(data).hexdigest()


def _read(path: str) -> bytes | None:
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return None


def prompt_time(chat_id: str) -> int:
    """The mark of a run: the time of the message it answers, which is the last
    one in the saved chat. If the last one is another (the prompt is not saved
    yet, a run goes on without one), the run belongs to this moment."""
    from context.chat import _read_chat_json
    msgs = (_read_chat_json(chat_id) or {}).get("messages") or []
    last = msgs[-1] if msgs else None
    if isinstance(last, dict) and last.get("role") == "user" and last.get("ts") is not None:
        try:
            return int(last["ts"])
        except (TypeError, ValueError):
            pass
    return int(time.time() * 1000)


def keep_run(chat_id: str, at: int, found: dict[str, bytes | None]) -> None:
    """Keep what a run found in the files it changed ({path: old content})."""
    if not found:
        return
    from context import chat as _chat_mod
    from routers.chats import _get_chat_save_lock
    with _get_chat_save_lock(chat_id), _lock_for(chat_id):
        sdir = _chat_mod._SESSIONS_DIR
        if not sdir or not any(Path(sdir).glob(f"*_{chat_id}.json")):
            return
        files = {}
        folder = _folder(chat_id)
        for path, old in found.items():
            try:
                now = _digest(_read(path))
                before = _digest(old)
                if now == before:
                    continue
                if old is not None and len(old) <= _MAX_FILE and not (folder / f"{before}.bin").exists():
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / f"{before}.bin").write_bytes(old)
                files[path] = {"before": before, "after": now}
            except OSError as err:
                logger.warning("[REWIND] no copy of a changed file: %s", err)
        if files:
            _save(chat_id, [*_load(chat_id), {"at": at, "files": files}])


def changed_files(chat_id: str, at: int) -> list[dict]:
    """The files that the runs from message *at* on changed, each with the
    copy that belongs to it and, if it has to stay as it is, the reason."""
    first: dict[str, str] = {}
    last: dict[str, str] = {}
    between: set[str] = set()
    for run in _load(chat_id):
        if run["at"] >= at:
            for path, f in run["files"].items():
                first.setdefault(path, f["before"])
                if last.get(path, f["before"]) != f["before"]:
                    between.add(path)
                last[path] = f["after"]
    out = []
    for path, before in first.items():
        try:
            if Path(path).resolve() != Path(path):  # it was resolved when it was copied
                out.append({"path": path, "before": before, "keep": "a link to another place by now"})
                continue
            now = _digest(_read(path))
        except OSError as err:
            out.append({"path": path, "before": before, "keep": f"not readable ({err.strerror})"})
            continue
        if now == before:
            continue
        keep = ""
        if before != "" and not (_folder(chat_id) / f"{before}.bin").exists():
            keep = "too large, there is no copy"
        elif now != last[path]:
            keep = "changed since the run"
        elif path in between:
            keep = "changed by someone else between two runs"
        out.append({"path": path, "before": before, "keep": keep})
    return out


def restore_files(chat_id: str, at: int) -> dict:
    """Put back what can be put back; {"restored": [path], "left": [{path, keep}]}."""
    with _lock_for(chat_id):
        restored, left = [], []
        for f in changed_files(chat_id, at):
            target = Path(f["path"])
            try:
                if f["keep"]:
                    left.append({"path": f["path"], "keep": f["keep"]})
                    continue
                if f["before"]:
                    data = (_folder(chat_id) / f"{f['before']}.bin").read_bytes()
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                else:
                    target.unlink(missing_ok=True)
                restored.append(f["path"])
            except OSError as err:
                left.append({"path": f["path"], "keep": f"could not be written ({err.strerror})"})
        stay = {f["path"] for f in left}
        runs = []
        for run in _load(chat_id):
            if run["at"] >= at:
                run["files"] = {p: f for p, f in run["files"].items() if p in stay}
            if run["files"]:
                runs.append(run)
        _save(chat_id, runs)
        return {"restored": restored, "left": left}


def forget_after_cut(chat_id: str, at: int) -> None:
    """What the chat remembers besides its messages came from the removed part
    too: last run, resume point, explored files, pictures since *at*."""
    from context.chat import _mutate_chat_context, clear_chat_images
    from context.pause_state import clear_pause_state

    def _only_lasting(ctx: dict) -> None:
        for key in [k for k in ctx if k not in ("workspace", "sent")]:
            del ctx[key]

    _mutate_chat_context(chat_id, _only_lasting)
    clear_pause_state(chat_id)
    clear_chat_images(chat_id, since=at / 1000)
