# -*- coding: utf-8 -*-
"""Speed and rendering fixes from the project audit (2026-12-13).

  - a client for HiveMind's own servers skips the certificate store (it
    blocked the event loop ~0.3 s per new client on Windows); https keeps it
  - a failing command shows its output to the model once, not twice
  - inline code stays code (no bold or italic inside), and a fence that is
    still open while the answer streams is shown as code, not markdown
"""
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check

# ── 1. clients for the own servers ───────────────────────────────────────────
import httpx  # noqa: E402

from utils.httpx_utils import LOCAL_HTTP, local_http_opts  # noqa: E402


def _opts(url: str) -> tuple:
    c = httpx.AsyncClient(**local_http_opts(url))
    ctx = c._transport._pool._ssl_context
    return ctx.verify_mode != 0, c.trust_env


check("an engine port (no url) skips certificates and proxies", _opts("") == (False, False))
check("the app on 127.0.0.1 skips certificates and proxies", _opts("http://127.0.0.1:8001") == (False, False))
check("a remote https server keeps certificates and proxies", _opts("https://example.org") == (True, True))
check("a plain http server in the LAN keeps its proxy settings", _opts("http://192.168.1.5:8001") == (False, True))
httpx.AsyncClient(**LOCAL_HTTP)  # the first client of a process loads modules once
t0 = time.perf_counter()
for _ in range(5):
    httpx.AsyncClient(**LOCAL_HTTP)
took_ms = (time.perf_counter() - t0) * 1000 / 5
check("a new local client takes no noticeable time", took_ms < 50, f"{took_ms:.1f} ms")

# ── 2. a failing command, its output once ────────────────────────────────────
import tools.handlers.exec_tools as et  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_err_once_") as td:
    res = asyncio.run(et._inline_tool_run_python(
        {"code": "print('MARK-OUT-7')\nimport sys\nsys.stderr.write('MARK-ERR-7\\n')\nraise SystemExit(3)"},
        Path(td), None))
check("a failed run_python names its error", "RUN_PYTHON_EXEC_ERROR" in res, res[:200])
check("its output reaches the model once",
      res.count("MARK-OUT-7") == 1 and res.count("MARK-ERR-7") == 1, res[:400])

# ── 3. markdown ──────────────────────────────────────────────────────────────
_node = shutil.which("node")
if _node:
    _cases = {
        "kw": "call it with `**kwargs` and `**/*.py`",
        "stars": "use `a*b*c` here",
        "url": "see `https://in.code/x` and https://x.org/a",
        "open": "Here:\n```python\n# comment\nx = 1",
        "closed": "text\n```js\nlet a = 1;\n```\nafter **b** and *c*",
    }
    _plan = {"plan_kw": "pass `**kwargs` and **all** `a*b*c`"}
    _js = ("const fs=require('fs');const src=fs.readFileSync(process.argv[1],'utf8');"
           "eval(src.slice(0,src.indexOf('// PLAN-STEP-DISPLAY')));"
           "const cases=JSON.parse(process.argv[2]);const out={};"
           "for (const k in cases) out[k]=_mdRender(cases[k]);"
           "const plan=JSON.parse(process.argv[3]);"
           "for (const k in plan) out[k]=_mdInlinePlan(plan[k]);console.log(JSON.stringify(out));")
    r = subprocess.run([_node, "-e", _js, str(ROOT / "static" / "js" / "markdown.js"), json.dumps(_cases), json.dumps(_plan)],
                       capture_output=True, text=True, encoding="utf-8", timeout=30)
    md = json.loads(r.stdout or "{}")
    check("inline code keeps ** and * as text",
          '<code class="coder-inline-code">**kwargs</code>' in md.get("kw", "")
          and '<code class="coder-inline-code">**/*.py</code>' in md.get("kw", "")
          and '<code class="coder-inline-code">a*b*c</code>' in md.get("stars", "")
          and "<strong>" not in md.get("kw", "") and "<em>" not in md.get("stars", ""), str(md)[:300])
    check("planner steps keep code as written too",
          '<code class="coder-inline-code">**kwargs</code>' in md.get("plan_kw", "")
          and '<code class="coder-inline-code">a*b*c</code>' in md.get("plan_kw", "")
          and "<strong>all</strong>" in md.get("plan_kw", "")
          and md.get("plan_kw", "").count("<strong>") == 1 and "<em>" not in md.get("plan_kw", ""),
          md.get("plan_kw", ""))
    check("a link inside code stays text, one outside becomes a link",
          '<code class="coder-inline-code">https://in.code/x</code>' in md.get("url", "")
          and 'href="https://x.org/a"' in md.get("url", ""), md.get("url", ""))
    check("a fence still open while streaming is shown as code",
          "lang-python" in md.get("open", "") and "# comment" in md.get("open", "")
          and "coder-h1" not in md.get("open", ""), md.get("open", ""))
    check("closed fences and text around them render as before",
          "lang-js" in md.get("closed", "") and "<strong>b</strong>" in md.get("closed", "")
          and "<em>c</em>" in md.get("closed", ""), md.get("closed", ""))
else:
    check("markdown (node not available - skipped)", True)

sys.exit(h.finish("speed_render_fixes"))
