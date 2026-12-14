# -*- coding: utf-8 -*-
"""Chat code blocks and the streaming hot path (2026-12-14).

  - a fenced code block gets a head with its language and a copy button; a
    known language is highlighted with the code panel's highlighter, anything
    else stays plain and escaped; inline code is unchanged
  - live markdown paints finished blocks once and only rebuilds the active
    tail; the split never changes the rendered result
  - one animation frame takes the whole token queue
  - the code panel parses a streaming write only while it is open, and
    catches up once when it opens
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

JS = ROOT / "static" / "js"
_node = shutil.which("node")


def _slice(src: str, start: str, end: str) -> str:
    a = src.index(start)
    return src[a:src.index(end, a)]


def _run(script: str) -> dict:
    r = subprocess.run([_node, "-"], input=script, capture_output=True, text=True,
                       encoding="utf-8", timeout=30)
    if r.returncode != 0:
        print(r.stderr[:800])
        return {}
    return json.loads(r.stdout.strip().splitlines()[-1])


if not _node:
    check("node not available - skipped", True)
    sys.exit(h.finish("chat_code_and_stream"))

md_src = (JS / "markdown.js").read_text(encoding="utf-8")
cp_src = (JS / "code_panel.js").read_text(encoding="utf-8")
st_src = (JS / "stream_transport.js").read_text(encoding="utf-8")
highlighter = _slice(cp_src, "function _cpSyntaxHighlight(code)", "// Finds the _cpFiles key")

# ── 1. code blocks ───────────────────────────────────────────────────────────
cases = {
    "py": "Here:\n```python\ndef f(x):\n    return \"<b>\" + x  # done\n```\nafter `**kw`",
    "open": "Streaming:\n```js\nconst a = 1;\nlet b",
    "plain": "```\n<img src=x onerror=alert(1)>\n```",
    "unknown": "```text\nif else return 1\n```",
    "inline": "call `f(**kw)` now",
    "xss": "```python\nx = \"</code></pre><script>alert(1)</script>\"\n```",
}
md = _run(md_src + "\n" + highlighter + "\nconst cases = " + json.dumps(cases) + """;
const out = {};
for (const k in cases) out[k] = _mdRender(cases[k]);
const strip = (h) => h.replace(/<[^>]+>/g, '').replace(/&lt;/g, '<').replace(/&gt;/g, '>')
  .replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
const codeOf = (h) => strip((h.match(/<pre[^>]*><code>([\\s\\S]*?)<\\/code><\\/pre>/) || ['', ''])[1]);
out.pyCode = codeOf(out.py);
out.xssCode = codeOf(out.xss);
console.log(JSON.stringify(out));
""")
py = md.get("py", "")
check("a code block has a head with its language and a copy button",
      '<div class="coder-code-wrap"><div class="coder-code-head"><span class="coder-code-lang">python</span>' in py
      and '<button type="button" class="coder-code-copy"' in py and ">Copy</button>" in py, py[:300])
check("a known language is highlighted, the code reads the same as written",
      '<span style="color:#7ab">def</span>' in py and '<span style="color:#7ab">return</span>' in py
      and md.get("pyCode") == 'def f(x):\n    return "<b>" + x  # done', repr(md.get("pyCode")))
check("a fence still open while streaming gets the head and highlighting too",
      "coder-code-copy" in md.get("open", "") and "lang-js" in md.get("open", "")
      and '<span style="color:#7ab">const</span>' in md.get("open", ""), md.get("open", ""))
check("code without a known language stays plain and escaped",
      "<span style" not in md.get("plain", "") and "&lt;img src=x onerror=alert(1)&gt;" in md.get("plain", "")
      and "<img" not in md.get("plain", "")
      and "<span style" not in md.get("unknown", "") and "coder-code-lang\">text<" in md.get("unknown", ""),
      md.get("plain", "") + " | " + md.get("unknown", ""))
check("markup inside highlighted code cannot escape the block",
      "<script>" not in md.get("xss", "") and md.get("xssCode") == 'x = "</code></pre><script>alert(1)</script>"',
      md.get("xss", ""))
check("inline code is unchanged",
      md.get("inline") == '<p>call <code class="coder-inline-code">f(**kw)</code> now</p>', md.get("inline", ""))

# ── 2. live markdown: finished blocks once, the active tail each paint ───────
texts = [
    "Intro line\n\n- a\n- b\n\n1. one\n2. two\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nTail **bold**",
    "Text\n\n```python\ndef f():\n\n    return 1\n```\n\nAfter the code\n\n```js\nlet a\n\nlet b",
    "# Head\n\n> quote\n\n---\n\npara `x` and *y*\n\n\n\nend",
]
live = _run(md_src + "\n" + highlighter + "\nconst texts = " + json.dumps(texts) + """;
let same = true, cuts = 0, bad = '';
for (const t of texts) {
  for (let n = 1; n <= t.length; n++) {
    const raw = t.slice(0, n);
    let done = 0, html = '';
    // walk the cuts the way the stream does: grow, cut, grow
    for (let m = 1; m <= n; m++) {
      const c = _liveMdCut(raw.slice(0, m), done);
      if (c > done) { html += _mdRender(raw.slice(done, c)); done = c; cuts++; }
    }
    html += _mdRender(raw.slice(done));
    if (html !== _mdRender(raw)) { same = false; bad = raw; break; }
  }
}
console.log(JSON.stringify({same, cuts, bad}));
""")
check("painting finished blocks apart gives the same result as one full render",
      live.get("same") is True and live.get("cuts", 0) > 10, repr(live))

# ── 3. one frame takes the whole queue ───────────────────────────────────────
flush = _slice(st_src, "function _tokenFlushLoop()", "function appendToken(t)")
q = _run(md_src + "\n" + flush + """
let rafs = 0, renders = 0;
global.requestAnimationFrame = () => { rafs++; return 1; };
global.scrollBtmIfNearBottom = () => {};
const body = {};
global.document = { getElementById: (id) => (id === 'ab-t1' ? body : null) };
global.S = { curAgent: { tid: 't1' } };
_liveMdRender = () => { renders++; };
const toks = [];
for (let i = 0; i < 600; i++) toks.push('w' + i + ' ');
_tokenQueue = toks.slice();
_tokenFlushLoop();
console.log(JSON.stringify({left: _tokenQueue.length, all: body._liveRaw === toks.join(''), rafs, renders}));
""")
check("one frame takes all queued tokens and paints once",
      q == {"left": 0, "all": True, "rafs": 0, "renders": 1}, repr(q))

# ── 4. the code panel parses a streaming write only while it is open ─────────
tg = _slice(cp_src, "var _tgCards = {};", "// END_TOOLGEN_STREAM")
toggle = _slice(cp_src, "function toggleCodePanel(forceOpen)", "function toggleSidebar()")
panel = _run("function _escHtml(s){return String(s);}\nvar esc=_escHtml;\n" + tg + "\n" + toggle + """
let rafs = [];
global.requestAnimationFrame = (fn) => { rafs.push(fn); return rafs.length; };
global.cancelAnimationFrame = () => {};
global.S = { curAgent: { tid: 't1' } };
global._TOOL_ICONS = {};
global.scrollBtmIfNearBottom = () => {};
global._cpEnsureFollowListener = () => {};
global._cpFiles = {};
global._cpActive = null;
global._cpLastShowAt = 0;
global._cpShowFile = () => {};
global._cpFollowStream = false;
let adds = [];
global._cpAddOrUpdateFile = (path, txt) => { adds.push(path + '=' + txt); _cpFiles[path] = { tab: { remove() {} } }; };
const classes = new Set();
const el = () => ({ dataset: {}, style: {}, isConnected: true, appendChild() {}, addEventListener() {},
                    classList: { toggle() {} }, querySelector: () => ({ textContent: '' }) });
global.document = {
  createElement: el,
  getElementById: (id) => (id === 'ab-t1' ? el() : null),
  body: { classList: { contains: (c) => classes.has(c),
                       toggle: (c, on) => { if (on) classes.add(c); else classes.delete(c); } } },
};
['{"path":"a.py","content":"', 'x', 'y'].forEach((c) => _toolGenStream({ name: 'write_file', index: 0, content: c }));
rafs.shift()();
const closedAdds = adds.length;
toggleCodePanel(true);
const openAdds = adds.slice();
console.log(JSON.stringify({closedAdds, openAdds, live: _tgLivePath}));
""")
check("a closed panel leaves the write buffer alone; opening it shows the stream once",
      panel == {"closedAdds": 0, "openAdds": ["a.py=xy"], "live": "a.py"}, repr(panel))

sys.exit(h.finish("chat_code_and_stream"))
