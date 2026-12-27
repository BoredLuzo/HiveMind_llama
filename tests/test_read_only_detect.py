"""Behavioral Test: Read-only request classification (2026-09-03).

Live-Befund: Der Pac-Man-Prompt enthaelt die Zeile
  "## CRITICAL – MAZE DATA (GROUND TRUTH – DO NOT MODIFY)"
waehrend die eigentliche Aufgabe "Create a fully playable Pac-Man game …" ist.
`_READ_ONLY_KEYWORDS` matcht "do not modify" → der Tool-Round wurde deaktiviert
und das Modell (hermes v12) free-stylte Text-Tool-Calls
("[TOOL_CALL] read_file …", "edit_file<argkey>…"), die niemand ausfuehrt.

Regel (is_read_only_request): read-only nur, wenn eine Read-only-Phrase UND
keine (nicht-negierte) Implementierungs-Absicht im Request steckt.

Run: python tests/test_read_only_detect.py
Exit 0 = all pass, Exit 1 = failures.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from core.duo_helpers import (  # noqa: E402
    is_read_only_request,
)

passed = 0
failed = 0


def ok(name):
    global passed
    passed += 1
    print(f"  PASS  {name}")


def fail(name, msg=""):
    global failed
    failed += 1
    print(f"  FAIL  {name}  {msg}")


def _check(name, text, expected):
    got = is_read_only_request(text)
    if got is expected:
        ok(f"{name}: read_only={got}")
    else:
        fail(f"{name}: expected read_only={expected}, got {got}", text[:100])


def main():
    print("\n=== Read-only detection (2026-09-03) ===\n")
    _check("A1 PacMan (EN, DO NOT MODIFY as content constraint)",
           ("Create a fully playable Pac-Man game as a single HTML file. "
            "## CRITICAL – MAZE DATA (GROUND TRUTH – DO NOT MODIFY) "
            "Copy it 1:1 into your code."),
           False)
    _check("A2 PacMan (constraint)",
           ("Create a Pac-Man game. Note - MAZE data (DO NOT MODIFY) "
            "must be copied 1:1."),
           False)
    _check("A3 fix + do not modify tests",
           "Please fix the build, but do not modify the test files.",
           False)
    _check("B1 pure read-only (EN)",
           "Read-only session: summarize the most important files briefly.",
           True)
    _check("B2 pure read-only (EN)",
           "Do not modify anything, just explain how the app works.",
           True)
    _check("B3 don't write, only read",
           "Don't write any file, only read index.html and summarize it.",
           True)
    _check("B4 do not write, only read",
           "Only read, do not write anything, briefly explain what logic.js does.",
           True)
    _check("C1 no RO phrase at all",
           "Implement a sorting function in sorting.js",
           False)
    for _i, _text in enumerate((
            "Add a dark mode toggle to settings.html. Do not modify the existing API.",
            "Add a read-only mode to the editor",
            "Füge der Tabelle eine readonly Spalte hinzu",
            "Rename the button to Save, don't modify the tests",
            "Change the port to 8080. Do not write new comments.",
            "Mach den Header blau, do not modify the footer",
            "Update the readme, but do not modify anything else"), 1):
        _check(f"D{_i} a change with a limit is a change", _text, False)
    for _i, _text in enumerate((
            "Review the code. Do not modify any files.",
            "This is a read-only request: where is the port set?",
            "Explain the login flow, read-only please.",
            "Work in read-only mode and tell me what app.py does",
            "Do not change the code, tell me why it is slow",
            "Review app.py and make a list of what is wrong. Do not modify anything."), 1):
        _check(f"E{_i} a question without a change", _text, True)

    for _i, _text in enumerate((
            "Make the config field read-only.",
            "Set this file to read-only.",
            "Turn the input box read-only",
            "Keep the database read-only, migrate the UI",
            "Please mark the volume read-only.",
            "Make sure the endpoint is read-only",
            "Configure the mount as read-only.",
            "Don't touch the code in utils.py, speed up the tests",
            "Migrate the settings page, no changes to the API"), 1):
        _check(f"F{_i} making something read-only is a change", _text, False)
    for _i, _text in enumerate((
            "Analyze the bug, no edits",
            "Look at the diff, don't make changes",
            "Explain what is wrong, do not touch the repo",
            "Read-only: what does app.py do?"), 1):
        _check(f"G{_i} other words for only looking", _text, True)

    print(f"\n=== Results: {passed} passed, {failed} failed ===")
    return failed


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
