"""A slow browser gets the whole answer, and broken requests get a clear no.

1. /stream: a client that stops reading for a while still receives every frame
   in order; only what the journal has lost too is reported as a gap.
2. Every route answers broken JSON and non-object bodies with 400, not 500.
3. A settings value of the wrong type is refused, and one that is already in
   settings.json falls back to the default.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
_TMP = tempfile.TemporaryDirectory(prefix="hm_slow_client_", ignore_cleanup_errors=True)
os.environ["HIVEMIND_SESSIONS_DIR"] = _TMP.name
os.environ["HIVEMIND_NO_NOTIFY"] = "1"

import settings as st  # noqa: E402

st.SETTINGS_FILE = Path(_TMP.name) / "settings.json"
st.PRESETS_FILE = Path(_TMP.name) / "presets.json"

import server as srv  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

passed = failed = 0


def check(name: str, cond, detail="") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name} {str(detail)[:300]}")


# ── 1. the slow client ───────────────────────────────────────────────────────
def _frame(**ev) -> str:
    return f"data: {json.dumps(ev)}\n\n"


class _Req:
    async def json(self):
        return {"q": "hi", "mode": "simple", "chat_id": ""}


async def _slow_read(n: int, run_id: str, end: str = "done") -> list[dict]:
    """The run sends n tokens while the client reads nothing after frame one."""
    async def _run(*_a, **_k):
        yield _frame(type="run_id", run_id=run_id)
        for i in range(n):
            yield _frame(type="token", content=i)
            if i % 500 == 0:
                await asyncio.sleep(0)
        if end == "done":
            yield _frame(type="done", stop_reason="completed")

    old, srv.run_stream = srv.run_stream, _run
    try:
        it = (await srv.stream(_Req())).body_iterator
        out = [await anext(it)]
        for _ in range(n // 500 + 20):
            await asyncio.sleep(0)
        out += [c async for c in it]
    finally:
        srv.run_stream = old
    return [json.loads(c[5:]) for c in out if c.startswith("data:")]


got = asyncio.run(_slow_read(9000, "slow-1"))
tokens = [e["content"] for e in got if e["type"] == "token"]
check("1a the client was behind and still gets every token once, in order",
      tokens == list(range(9000)), f"{len(tokens)} tokens")
check("1b no gap is reported and the run ends normally",
      [e["type"] for e in got if e["type"] != "token"] == ["run_id", "done"])

got = asyncio.run(_slow_read(35000, "slow-long"))
check("1b2 a tab that stood still for 35,000 parts (a long run in the background) gets them all back",
      [e["content"] for e in got if e["type"] == "token"] == list(range(35000))
      and not any(e["type"] == "stream_gap" for e in got))

_jr = srv._run_journal_touch("slow-long")
_n = int(_jr["n_total"])
_full = asyncio.run(srv.run_journal("slow-long", 0))
_tail = asyncio.run(srv.run_journal("slow-long", _n - 5))
_peek = asyncio.run(srv.run_journal("slow-long", 10**9))
check("1b3 a reloaded tab gets at most 20,000 frames, the newest, and where they start",
      len(_full["frames"]) == 20000 and _full["base"] == _n - 20000 and _full["n"] == _n
      and _full["frames"][-1] == list(_jr["frames"])[-1], (len(_full["frames"]), _full["base"], _n))
check("1b4 a tail poll gets just what it misses, a meta peek nothing",
      len(_tail["frames"]) == 5 and _tail["base"] == _n - 5 and _peek["frames"] == [] and _peek["n"] == _n)

got = asyncio.run(_slow_read(6000, "slow-2", end="none"))
check("1c a run that ends without a done event flushes the rest too",
      len([e for e in got if e["type"] == "token"]) == 6000)

_cap = srv._RUN_JOURNAL_MAX_FRAMES
srv._RUN_JOURNAL_MAX_FRAMES = 1000
got = asyncio.run(_slow_read(9000, "slow-3"))
srv._RUN_JOURNAL_MAX_FRAMES = _cap
tokens = [e["content"] for e in got if e["type"] == "token"]
gaps = [e["dropped"] for e in got if e["type"] == "stream_gap"]
check("1d what the journal lost is reported once, with the right count",
      len(gaps) == 1 and len(tokens) + gaps[0] == 9000 and tokens == sorted(set(tokens)),
      (gaps, len(tokens)))

_node = r"""
const vm = require('vm');
const { readAllUiJs } = require('./tests/ui_sources.cjs');
const src = readAllUiJs({ normalizeNewlines: true });
const cut = (a, b) => { const s = src.indexOf(a); return src.slice(s, src.indexOf(b, s)); };
const notes = [];
const ctx = { S: { _sseFrameSeq: 0, _sseBuf: '' }, console };
vm.createContext(ctx);
vm.runInContext(cut('function _sseFeedLines(text)', '\nfunction _journalNote(')
  + cut('function _journalGapNote(', '\nfunction _journalClearReattachBanner(')
  + 'var H = {' + cut("'stream_gap': function(d)", "\n  'done': function") + '};', ctx);
ctx._journalNote = t => notes.push(t);
ctx.handleEvent = d => { if (ctx.H[d.type]) ctx.H[d.type](d); };
ctx._sseFeedLines('data: {"type":"token"}\n\ndata: {"type":"stream_gap","dropped":40}\n\ndata: {"type":"token"}\n\n');
console.log(JSON.stringify({ seq: ctx.S._sseFrameSeq, notes }));
"""
r = subprocess.run(["node", "-e", _node], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
j = json.loads(r.stdout or "{}")
check("1e the page counts a gap as all its frames, so a reattach repeats nothing",
      j.get("seq") == 42 and len(j.get("notes", [])) == 1 and "40" in j["notes"][0], r.stdout + r.stderr[-300:])


# ── 2. broken bodies ─────────────────────────────────────────────────────────
client = TestClient(srv.app, base_url="http://127.0.0.1", raise_server_exceptions=False)
J = {"Content-Type": "application/json"}
ROUTES = [("POST", "/settings"), ("POST", "/chats"), ("PUT", "/chats/abcd1234"), ("POST", "/chats/persist"),
          ("POST", "/memory/x"), ("POST", "/approval/decide/x"), ("POST", "/settings/agent"), ("POST", "/stream")]
for method, url in ROUTES:
    codes = {b: client.request(method, url, content=b, headers=J).status_code
             for b in ("[]", "5", "null", "{bad", b"\xff\xfe")}
    check(f"2a {method} {url} refuses a body that is no JSON object", set(codes.values()) == {400}, codes)
codes = [client.request(m, u, headers=J).status_code for m, u in ROUTES]
check("2b a missing body is no internal error", max(codes) < 500, codes)
check("2c a body sent as text or as a form is checked too",
      client.post("/settings", content="[]", headers={"Content-Type": "text/plain"}).status_code == 400
      and client.post("/settings", data="[]", headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 400)
r = client.post("/documents/extract", content=b"%PDF-1.4 x", headers={"Content-Type": "application/pdf"})
check("2d a raw upload is not taken for JSON", "JSON" not in r.text, r.text)
r = client.post("/chats", json={"title": "ok", "messages": []})
check("2e a normal request still works", r.status_code == 200, r.text)
_cid = r.json().get("id") or r.json().get("chat", {}).get("id")
codes = [client.request(m, u, json={"title": "t", "messages": b}).status_code
         for m, u in (("POST", "/chats"), ("PUT", f"/chats/{_cid}")) for b in ("x", [None], {"a": 1}, None)]
check("2f messages of the wrong shape are refused and the chat keeps its own", set(codes) == {400}
      and client.get(f"/chats/{_cid}").json().get("messages") == [], codes)


# ── 3. types of settings ─────────────────────────────────────────────────────
r = client.post("/settings", json={"searxng_host": 5})
check("3a a wrong type is refused and named", r.status_code == 400 and "searxng_host" in r.text, r.text)
check("3b the next save still works", client.post("/settings", json={"duo_chunking": False}).status_code == 200)
check("3c the web search route uses the same rule",
      client.post("/websearch/config", json={"searxng_host": [1]}).status_code == 400)
OK = {"history_reinject_pct_direct": 40, "git_tools_enabled": True, "server_port": "8001",
      "duo_planner_model": None, "duo_run_timeout_seconds": 1.5, "a_key_nobody_knows": [1]}
BAD = {"agents": "x", "mcp_servers": {}, "server_port": "abc", "duo_chunking": [1], "gpu_backend": 3}
check("3d values the page may send pass", not any(st.wrong_type(k, v) for k, v in OK.items()),
      [st.wrong_type(k, v) for k, v in OK.items()])
check("3e values that would break later do not", all(st.wrong_type(k, v) for k, v in BAD.items()),
      [st.wrong_type(k, v) for k, v in BAD.items()])
check("3f the shipped defaults pass their own rule",
      not [k for k, v in st.DEFAULT_SETTINGS.items() if st.wrong_type(k, v)])
st.SETTINGS_FILE.write_text(json.dumps({"searxng_host": 5, "agents": "x", "duo_chunking": True,
                                        "duo_planner_enabled": True}), encoding="utf-8")
s = st.load_settings()
check("3g a hand-edited file keeps its good values and gets defaults for the rest",
      s["searxng_host"] == st.DEFAULT_SETTINGS["searxng_host"] and isinstance(s["agents"], dict)
      and s["duo_chunking"] is True, (s["searxng_host"], s["duo_chunking"]))

# ── 4. v1.8.6 audit regressions: None, NaN/Inf, bool-str, raw bodies ─────────
BAD_EXTRA = [
    ("ctx_overrides", None), ("agents", None), ("git_token", None),
    ("duo_chunking", "false"), ("server_port", ""), ("server_port", "1.5"),
    ("server_port", "nan"), ("server_port", True),
    ("duo_run_timeout_seconds", float("inf")), ("duo_run_timeout_seconds", float("nan")),
]
check("4a wrong_type rejects None/bool-str/non-int/NaN/Inf",
      all(st.wrong_type(k, v) for k, v in BAD_EXTRA),
      [(k, v, st.wrong_type(k, v)) for k, v in BAD_EXTRA if not st.wrong_type(k, v)])
check("4b POST /settings rejects ctx_overrides: null",
      client.post("/settings", json={"ctx_overrides": None}).status_code == 400)
check("4c POST /settings rejects git_token: null and preserves saved token",
      client.post("/settings", json={"git_token": "tok_keep"}).status_code == 200
      and client.post("/settings", json={"git_token": None}).status_code == 400
      and st.load_settings().get("git_token") == "tok_keep")
st.SETTINGS_FILE.write_text(json.dumps({"agents": None, "duo_chunking": True,
                                        "duo_planner_enabled": True}), encoding="utf-8")
s_null_ag = st.load_settings()
check("4d agents: null in settings.json does not wipe other settings",
      isinstance(s_null_ag.get("agents"), dict) and s_null_ag.get("duo_chunking") is True)
r_no_ct = client.post("/settings", content=b"{bad", headers={})
check("4e POST /settings without Content-Type and invalid JSON returns 400",
      r_no_ct.status_code == 400, (r_no_ct.status_code, r_no_ct.text))
r_txt = client.post("/documents/extract", content=b"plain text note",
                    headers={"content-type": "text/plain"})
check("4f /documents/extract with text/plain is not rejected as invalid JSON",
      "not valid JSON" not in r_txt.text, (r_txt.status_code, r_txt.text))
r_big = client.post("/context/editor", content=b'{"x": "' + b"a" * (260 * 1024) + b'"}',
                    headers={"content-type": "application/json"})
check("4g /context/editor >256KB returns 413 instead of 400",
      r_big.status_code == 413, (r_big.status_code, r_big.text))

_TMP.cleanup()
print(f"\n=== Results: {passed} passed, {failed} failed ===")
sys.exit(1 if failed else 0)
