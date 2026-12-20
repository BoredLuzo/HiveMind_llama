"""User-facing descriptions of the settings, read from the comments in the defaults.

Shipped with the release: the settings panel (routers/config.py) shows these
descriptions, and deploy/gen_settings_docs.py writes them into docs/settings.md.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# DEFAULT_SETTINGS lives in settings_defaults.py; settings.py re-exports it.
# Comments are collected from both files.
SRC_FILES = (ROOT / "settings.py", ROOT / "settings_defaults.py")


def _defaults_lines(path: Path) -> list[str]:
    """Return lines for DEFAULT_SETTINGS (skipping metadata/internal blocks)."""
    raw = path.read_text(encoding="utf-8").splitlines()
    if path.name != "settings_defaults.py":
        return raw
    block: list[str] = []
    in_defaults = False
    for line in raw:
        if line.startswith("DEFAULT_SETTINGS = {"):
            in_defaults = True
            continue
        if in_defaults and line.startswith("}"):
            break
        if in_defaults:
            block.append(line)
    return block


def _comments() -> dict[str, str]:
    """Note for a key: its trailing comment, else the comment block above.

    BLOCK-COMMENTS (2026-10-31, audit): only trailing notes reached the doc,
    so 237 of 248 keys had an empty Note column even where settings.py
    explains them in a block right above. Section banners (box-drawing only)
    are skipped.
    """
    lines: list[str] = []
    for _src in SRC_FILES:
        lines.extend(_defaults_lines(_src))
    out: dict[str, str] = {}
    for i, line in enumerate(lines):
        m = re.match(r'\s*"([a-z0-9_]+)":\s*[^#]*[,{]\s*(?:#\s*(.*))?$', line)
        if not m:
            continue
        note = (m.group(2) or "").strip()
        if not note:
            block = []
            j = i - 1
            while j >= 0 and lines[j].strip().startswith("#"):
                text = lines[j].strip().lstrip("#").strip()
                if (text and set(text) - {"\u2550", " "}
                        and not re.match(r"^[A-Z][0-9]?\)", text)
                        and not re.match(r"^-{3,}", text)):
                    block.append(text)
                j -= 1
            if block:
                note = " ".join(reversed(block)).strip()
        if note:
            if len(note) > 280:
                note = note[:280].rsplit(" ", 1)[0] + "\u2026"
            out[m.group(1)] = note
    return out


# "(2026-01-31)", "(audit W2-3, 2026-01-31)": the whole bracket is bookkeeping.
_DATE_PAREN = re.compile(r"\([^()]*\b20\d\d-\d\d-\d\d[^()]*\)")
# "MASK-FIRST:" / "DEEP RETRIEVAL:" - the marker that names a comment block.
_LEAD_TAG = re.compile(r"^[A-Z][A-Z0-9/ -]{2,}(?<! ):\s+")
_TAG_PAREN = re.compile(r"\(\s*(?:audit|owner|user request|live)[^)]*\)", re.I)


def _clean_note(note: str) -> str:
    """Strip engineering bookkeeping from a user-facing description.

    This doc ships with the release; dated decision markers, "audit" tags and
    "owner" attributions belong in the source comments, not in the manual.
    """
    note = _DATE_PAREN.sub("", note)
    note = _TAG_PAREN.sub("", note)
    # "the owner" must not become "the the operator": consume the article.
    note = re.sub(r"\bthe\s+owner\b", "the operator", note, flags=re.I)
    note = re.sub(r"\bOWNER\b", "operator", note)
    note = re.sub(r"\bowner\b", "operator", note)
    note = re.sub(r"\baudit\b", "review", note, flags=re.I)
    note = re.sub(r"\(?\s*[a-z-]*tested\s*20\d\d-\d\d-\d\d\s*\)?", "", note, flags=re.I)
    note = re.sub(r"\b20\d\d-\d\d-\d\d\b", "", note)
    note = re.sub(r"\s*\(\s*\)", "", note)
    note = re.sub(r"\s{2,}", " ", note)
    note = re.sub(r"\s+([:,;.])(?=\s|$)", r"\1", note)
    note = re.sub(r"^[\s:,-]+", "", note).strip()
    note = re.sub(r"\s*─+\s*", ": ", note).strip(" —:-")
    body = _LEAD_TAG.sub("", note)
    if body != note and body.split(" ")[0].isalpha():
        body = body[0].upper() + body[1:]
    return body


def descriptions() -> dict[str, str]:
    """Cleaned description for every key that has a comment."""
    return {k: note for k, v in _comments().items() if (note := _clean_note(v))}
