"""R7 cron: pure helpers + the /cron command flow (gateway-side)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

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


sys.path.insert(0, str(Path(__file__).parent.parent / "hivemind_gateway"))
from hivemind_gateway.cron import parse_spec


def test_parse_every():
    j = parse_spec("every 10m check the mail")
    if j and j["kind"] == "every" and j["interval_s"] == 600 and "check the mail" in j["prompt"]:
        ok("parse: 'every 10m <prompt>' -> recurring 600 s")
    else:
        fail("parse_every", str(j))


def test_parse_in():
    j = parse_spec("in 30m continue the build")
    if j and j["kind"] == "in" and j["interval_s"] == 1800:
        ok("parse: 'in 30m <prompt>' -> one-shot 1800 s")
    else:
        fail("parse_in", str(j))


def test_parse_at():
    j = parse_spec("at 09:00 morning report")
    if j and j["kind"] == "at" and j["at_hm"] == "09:00":
        ok("parse: 'at 09:00 <prompt>' -> daily at")
    else:
        fail("parse_at", str(j))


def test_parse_rejects():
    bad = [parse_spec(""), parse_spec("every 10m"), parse_spec("at 25:99 x"),
           parse_spec("just do stuff")]
    if all(b is None for b in bad):
        ok("parse: empty/prompt-only/bad-time all rejected")
    else:
        fail("parse_reject", str(bad))


def test_unit_conversions():
    j1 = parse_spec("every 2h x")
    j2 = parse_spec("every 1d x")
    if j1["interval_s"] == 7200 and j2["interval_s"] == 86400:
        ok("unit conversions: 2h=7200 s, 1d=86400 s")
    else:
        fail("units", f"{j1.get('interval_s')}, {j2.get('interval_s')}")


def test_min_interval():
    j = parse_spec("every 5s x")
    if j["interval_s"] >= 60:
        ok("interval floor: >= 60 s (no rapid-fire)")
    else:
        fail("floor", str(j["interval_s"]))


if __name__ == "__main__":
    test_parse_every()
    test_parse_in()
    test_parse_at()
    test_parse_rejects()
    test_unit_conversions()
    test_min_interval()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
