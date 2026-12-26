# -*- coding: utf-8 -*-
"""The write tools do not destroy what they did not see.

A file in another encoding came out with replacement characters, and a full
rewrite dropped what somebody else had changed since the model read the file,
or the lines the model had never looked at. A missing file was answered with
the content of a similarly named one.
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from context.compression import _drop_read_signatures  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tools.runner import _run_inline_tool, init_run_file_tracking  # noqa: E402

h = Harness(style="plain")
check = h.check
ws = Path(tempfile.mkdtemp(prefix="hm_write_"))
LATIN = "Grüße aus Köln\n".encode("cp1252")


async def tool(name, **args):
    return await _run_inline_tool(name, args, workspace_lock=str(ws), tool_mode="duo_full")


async def main():
    init_run_file_tracking("write-test")
    old = ws / "old.txt"
    old.write_bytes(LATIN)
    out = await tool("read_file", path=str(old))
    check("read_file says that a file is not UTF-8", "not UTF-8" in out, out[:200])
    for name in ("write_file", "write_file_append"):
        out = await tool(name, path=str(old), content="Gr\ufffd\ufffde aus K\ufffdln\nneu\n", allow_overwrite=True)
        check(f"{name} refuses it and leaves every byte", "EDIT_FILE_NOT_UTF8" in out and old.read_bytes() == LATIN, out[:200])
    good = ws / "good.txt"
    good.write_text("Grüße \ufffd\n", encoding="utf-8")
    out = await tool("read_file", path=str(good))
    check("a UTF-8 file that contains the character itself gets no note", "not UTF-8" not in out, out[:200])

    app = ws / "app.txt"
    app.write_text("one\n", encoding="utf-8")
    await tool("read_file", path=str(app))
    out = await tool("write_file", path=str(app), content="two\n")
    check("read, then rewrite works", app.read_text(encoding="utf-8") == "two\n", out[:200])
    out = await tool("write_file", path=str(app), content="three\n")
    check("the run's own write does not count as a foreign change", app.read_text(encoding="utf-8") == "three\n", out[:200])
    app.write_text("by the user\n", encoding="utf-8")
    os.utime(app, ns=(1, 1))
    out = await tool("write_file", path=str(app), content="four\n", allow_overwrite=True)
    check("changed by someone else since: blocked",
          "READ_REQUIRED" in out and app.read_text(encoding="utf-8") == "by the user\n", out[:200])
    await tool("read_file", path=str(app))
    out = await tool("write_file", path=str(app), content="four\n")
    check("after reading it again the rewrite works", app.read_text(encoding="utf-8") == "four\n", out[:200])
    _drop_read_signatures([str(app)])  # what a compression does
    app.write_text("by the user again\n", encoding="utf-8")
    out = await tool("write_file", path=str(app), content="five\n")
    check("a foreign change is noticed after a compression, too",
          "READ_REQUIRED" in out and app.read_text(encoding="utf-8") == "by the user again\n", out[:200])

    long = ws / "long.txt"
    text = "".join(f"line {n}\n" for n in range(1, 401))
    new = "".join(f"new {n}\n" for n in range(1, 151))
    long.write_text(text, encoding="utf-8")
    await tool("read_file", path=str(long), start_line=1, end_line=5)
    out = await tool("write_file", path=str(long), content=new)
    check("five lines read, whole file rewritten: blocked, with the missing lines",
          "READ_REQUIRED" in out and "start_line=6, end_line=400" in out and long.read_text(encoding="utf-8") == text, out[:300])
    out = await tool("edit_file", path=str(long), old_text="line 3\n", new_text="line three\n")
    check("an edit in the part it read works", "line three\n" in long.read_text(encoding="utf-8"), out[:200])
    out = await tool("write_file", path=str(long), content=new)
    check("the edit does not count as having seen the rest", "READ_REQUIRED" in out, out[:200])
    await tool("read_file", paths=[str(long), str(app)], start_line=300, end_line=400)
    out = await tool("write_file", path=str(long), content=new)
    check("a gap in the middle is named", "start_line=6, end_line=299" in out, out[:300])
    await tool("read_file", path=str(long), start_line=6, end_line=299)
    out = await tool("write_file", path=str(long), content=new)
    check("read completely in pieces: the rewrite works", long.read_text(encoding="utf-8") == new, out[:200])
    out = await tool("write_file", path=str(long), content=text)
    check("the run knows what it wrote itself", long.read_text(encoding="utf-8") == text, out[:200])
    await tool("read_file", path=str(long), start_line=10, end_line=20)
    out = await tool("write_file", path=str(long), content=new)
    check("looking at a part again does not forget the rest", long.read_text(encoding="utf-8") == new, out[:200])

    (ws / "config_dev.py").write_text("SECRET_OF_DEV = 1\n", encoding="utf-8")
    for name, more in (("read_file", {}), ("get_signatures", {}), ("search_code", {"pattern": "SECRET"})):
        out = await tool(name, path="config_prod.py", **more)
        check(f"{name}: a missing file is reported, the similar one only suggested",
              out.startswith("[TOOL_ERROR") and "config_dev.py" in out and "SECRET_OF_DEV" not in out, out[:200])


asyncio.run(main())
sys.exit(h.finish("write_keeps_foreign_content"))
