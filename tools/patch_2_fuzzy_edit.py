


from __future__ import annotations

from collections import Counter
import difflib
import time


def _split_raw_lines(s: str) -> list[str]:
    """Split raw block lines matching _norm_lines count."""
    n = str(s or "").replace("\r\n", "\n")
    if n.endswith("\n"):
        n = n[:-1]
    return n.split("\n") if n else []


def _norm_lines(s: str) -> list[str]:
    """Normalize line endings + trailing whitespace while preserving blank lines."""
    return [l.rstrip() for l in _split_raw_lines(s)]


def _sliding_line_overlaps(c_lines: list[str], old_lines: list[str]):
    """Yield ``(start, quick_ratio)`` in O(1) per window slide via multiset overlap.

    Because every candidate slice ``c_lines[start:start + len(old_lines)]`` has
    the exact same length ``o_len`` as ``old_lines``, ``overlap / o_len`` equals
    ``difflib.SequenceMatcher(None, old_lines, slice).quick_ratio()`` without
    allocating a SequenceMatcher per position.
    """
    o_len = len(old_lines)
    limit = len(c_lines) - o_len
    if limit < 0 or o_len <= 0:
        return
    old_counts = Counter(old_lines)
    win_counts: dict[str, int] = {}
    overlap = 0
    for elem in c_lines[:o_len]:
        prev = win_counts.get(elem, 0)
        if prev < old_counts.get(elem, 0):
            overlap += 1
        win_counts[elem] = prev + 1

    for start in range(limit + 1):
        yield start, overlap / o_len
        if start < limit:
            out_elem = c_lines[start]
            in_elem = c_lines[start + o_len]
            if out_elem != in_elem:
                prev_out = win_counts[out_elem]
                if prev_out <= old_counts.get(out_elem, 0):
                    overlap -= 1
                if prev_out <= 1:
                    win_counts.pop(out_elem, None)
                else:
                    win_counts[out_elem] = prev_out - 1
                prev_in = win_counts.get(in_elem, 0)
                if prev_in < old_counts.get(in_elem, 0):
                    overlap += 1
                win_counts[in_elem] = prev_in + 1


def best_match_location(
    content: str,
    old_str: str,
    *,
    max_seconds: float = 2.0,
) -> tuple[int, float] | None:
    """Approximate location of the closest old_str window in content.

    Audit phase 5 (2026-10-14): the edit_file failure anchor used to attach a
    fixed 60-line file head (up to 4000 chars per FAILED attempt); with this
    the anchor shows +/-5 REAL lines around where old_text almost matched.
    Only names the closest place in an error message, it never edits:
    it must return a location even when no window is good enough to edit.
    Returns (0-based line index, best ratio) or None when nothing scores.
    """
    if not old_str or not content:
        return None
    old_lines = _norm_lines(old_str)
    o_norm = "\n".join(old_lines)
    c_lines = _norm_lines(content)
    o_len = len(old_lines)
    c_len = len(c_lines)
    if o_len == 0 or o_len > c_len:
        return None
    first_search = old_lines[0].strip()
    large_block = o_len >= 20
    best_start = -1
    best_ratio = 0.0
    deadline = time.monotonic() + max_seconds
    if large_block:
        for start, qr in _sliding_line_overlaps(c_lines, old_lines):
            if (start & 255) == 0 and (max_seconds <= 0.0 or time.monotonic() > deadline):
                break
            # AUTOJUNK-OFF (2026-10-15): autojunk purges every element that
            # occurs in >1% of b once len(b) >= 200.
            if qr < 0.5 or qr <= best_ratio:
                continue
            ratio = difflib.SequenceMatcher(
                None, old_lines, c_lines[start:start + o_len], autojunk=False
            ).ratio()
            if ratio > best_ratio:
                best_start = start
                best_ratio = ratio
    else:
        for start in range(max(0, c_len - o_len + 1)):
            if (start & 255) == 0 and (max_seconds <= 0.0 or time.monotonic() > deadline):
                break
            if first_search and c_lines[start].strip() != first_search:
                continue
            sm = difflib.SequenceMatcher(
                None, o_norm, "\n".join(c_lines[start:start + o_len]), autojunk=False
            )
            if sm.quick_ratio() <= best_ratio:
                continue
            ratio = sm.ratio()
            if ratio > best_ratio:
                best_start = start
                best_ratio = ratio
    return (best_start, best_ratio) if best_start >= 0 else None
