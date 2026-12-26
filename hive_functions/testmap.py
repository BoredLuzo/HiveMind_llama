"""Map edited source files to the test files that cover them.

Pure stdlib, no engine imports — the auto-test loop calls this before every
verify run so the harness can execute the affected test files instead of
always paying for the full suite. Callers that get an empty list back fall
back to the full suite. One edited file without a test of its own is enough
for that: a green partial run would say nothing about it.

Conventions understood:
- python:   ``test_<stem>.py``, ``<stem>_test.py`` (pytest layout)
- node:     ``<stem>.test.js/.jsx/.ts/.tsx/.mjs``, ``<stem>.spec.*``
- placement: files under ``tests/``, ``test/``, ``__tests__/`` or ``src/``
  sibling test dirs count as test files even when the name pattern differs
- fallback: a test file that IMPORTS the edited module counts as covering it
  (bounded content probe)
"""
from __future__ import annotations

import os
import re

__all__ = ["is_test_file", "map_edits_to_tests"]

# Directories that never contain first-party test files.
_SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules",
    "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache",
    "dist", "build", "out", "target", ".next", ".nuxt", "coverage",
    "site-packages", ".tox", ".idea", ".vscode",
}

_TEST_DIR_PARTS = {"tests", "test", "__tests__", "spec"}

# <stem>.test.<ext> / <stem>.spec.<ext> (node families)
_NODE_TEST_RE = re.compile(
    r"^.+\.(test|spec)\.(js|jsx|ts|tsx|mjs|cjs)$", re.IGNORECASE)
# test_<stem>.py / <stem>_test.py / <stem>_test.<anything the runner knows>
_PY_TEST_RE = re.compile(r"^(?:test_.+|.+_test)\.py$", re.IGNORECASE)

_MAX_SCAN_FILES = 4000     # walk budget — workspace maps stay O(milliseconds)
_MAX_CONTENT_PROBES = 60   # test files opened for the python import probe
_PROBE_BYTES = 4096
_MAX_RESULTS = 8
_DOC_EXTS = (".md", ".rst")

_PY_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+(.+)$", re.MULTILINE)
_JS_IMPORT_RE = re.compile(r"""(?:\bfrom|\brequire\(|\bimport\(?)\s*['"]([^'"]+)['"]""")


def is_test_file(rel_path: str) -> bool:
    """True when *rel_path* (workspace-relative, any separators) is a test file."""
    norm = rel_path.replace("\\", "/").lstrip("./")
    parts = norm.split("/")
    if not parts or not parts[-1]:
        return False
    if any(p in _TEST_DIR_PARTS for p in parts[:-1]):
        return True
    name = parts[-1]
    return bool(_PY_TEST_RE.match(name) or _NODE_TEST_RE.match(name))


def _rel(workspace: str, path: str) -> str:
    rel = os.path.relpath(path, workspace).replace("\\", "/")
    return rel.lstrip("./")


def _stem(rel_path: str) -> str:
    name = rel_path.replace("\\", "/").rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0].lower()


def _walk_test_files(workspace: str) -> list[str]:
    found: list[str] = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for f in files:
            rel = _rel(workspace, os.path.join(root, f))
            if is_test_file(rel):
                found.append(rel)
            if len(found) >= _MAX_SCAN_FILES:
                return found
    return found


def _imported_stems(test_rel: str, workspace: str) -> set[str]:
    """Every module name the head of a test file mentions in its imports."""
    try:
        with open(os.path.join(workspace, test_rel), "rb") as fh:
            head = fh.read(_PROBE_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return set()
    if test_rel.lower().endswith(".py"):
        return {w.lower() for line in _PY_IMPORT_RE.findall(head) for w in re.findall(r"\w+", line)}
    names = (p.rsplit("/", 1)[-1] for p in _JS_IMPORT_RE.findall(head))
    return {re.sub(r"\.(?:js|jsx|ts|tsx|mjs|cjs)$", "", n.lower()) for n in names}


def _tested_stem(test_rel: str) -> str:
    """The module a test file is named after ('test_price.py' -> 'price')."""
    stem = _stem(test_rel)
    if stem.endswith((".test", ".spec")):
        return stem[:stem.rfind(".")]
    return stem.removeprefix("test_").removesuffix("_test")


def map_edits_to_tests(workspace: str, edited: list[str]) -> list[str]:
    """Return the workspace-relative test files covering *edited* paths.

    - edited test files map to themselves (the model edited a test — run it)
    - source files map by name convention first, then by import probe
    - ``[]`` = not everything is covered — caller runs the full suite
    """
    if not edited or not workspace:
        return []

    ws_prefix = workspace.replace("\\", "/").rstrip("/") + "/"
    matches: list[str] = []
    open_stems: set[str] = set()
    for e in edited:
        rel = str(e).replace("\\", "/").strip()
        if rel.lower().startswith(ws_prefix.lower()):
            rel = rel[len(ws_prefix):]
        rel = rel.removeprefix("./")
        if rel.lower().endswith(_DOC_EXTS):
            continue
        # conftest.py and other helpers sit in a test folder but run no test
        runs = _PY_TEST_RE.match(rel.rsplit("/", 1)[-1]) if rel.lower().endswith(".py") else is_test_file(rel)
        if runs and os.path.isfile(os.path.join(workspace, rel)):
            if rel not in matches:
                matches.append(rel)
        else:
            open_stems.add(_stem(rel))

    if open_stems:
        uncovered = set(open_stems)
        probe_candidates: list[str] = []
        for t in _walk_test_files(workspace):
            hit = open_stems & {_stem(t), _tested_stem(t)}
            uncovered -= hit
            if not hit:
                probe_candidates.append(t)
            elif t not in matches:
                matches.append(t)
        for t in probe_candidates[:_MAX_CONTENT_PROBES]:
            hit = open_stems & _imported_stems(t, workspace)
            uncovered -= hit
            if hit and t not in matches:
                matches.append(t)
        if uncovered:
            return []
    return sorted(matches) if len(matches) <= _MAX_RESULTS else []
