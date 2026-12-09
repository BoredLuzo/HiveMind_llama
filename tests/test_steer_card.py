"""Steer card visibility (2026-10-06).

Symptom: steering a run was invisible — the drain sites emitted a 60-char
"🧭 steered:" STATUS line that drowned in the status stream, rendered as a
transient divider and was never persisted. Now every drained steer emits a
dedicated `{"type": "steer"}` event that:
  - the UI renders as a persistent card in the chat flow (and the DOM
    autosave persists it as an assistant part — same trick as the planner
    blocks),
  - the gateway relays to the phone as its own "Steer picked up" message
    (both the own-run stream loop and the takeover walker).

Run: python tests/test_steer_card.py
Exit 0 = all pass, Exit 1 = failures.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from tests.ui_sources import read_all_ui_js  # noqa: E402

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


def test_appjs_card_and_persistence():
    src = read_all_ui_js()
    handler = "'steer': function(d)" in src
    card = "steer-note" in src
    save = src.count("steer-note") >= 2
    if handler and card and save:
        ok("app.js: steer event renders a card and the autosave persists it")
    else:
        fail("appjs", f"handler={handler} card={card} autosave={save}")


if __name__ == "__main__":
    test_appjs_card_and_persistence()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
