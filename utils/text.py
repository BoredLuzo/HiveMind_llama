# -*- coding: utf-8 -*-
"""Text utilities extracted from server.py."""


def build_fix_sentence(failed_cmd: str, failed_excerpt: str, changed_files: list[str]) -> str:
    """One line about a command that failed, and works after these files changed."""
    _cmd = (failed_cmd or "run_bash command").strip()[:120]
    _files = ", ".join(changed_files[:3]) or "unknown files"
    _excerpt = (failed_excerpt or "").strip()[:200]
    return (
        f"'{_cmd}' failed ({_excerpt}), it works since {_files} changed"
    )
