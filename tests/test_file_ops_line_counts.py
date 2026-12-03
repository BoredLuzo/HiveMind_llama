"""Regression suite for consistent line counting across file tool handlers.

Verifies:
1. `_count_text_lines` matches `len(text.splitlines())` (0 for empty, no +1
   phantom line on trailing newline, LF and CRLF consistent).
2. `write_file` reports exact created line count (no +1 on trailing `\n`),
   exact rewritten total-vs-total counts (including blank lines and 0-byte
   existing files), and matches `read_file`'s `total lines: N`.
3. `write_file` shrink guard still uses non-blank line count (`_old_n >= 30`).
4. `write_file_append` reports exact appended line count whether or not the
   appended chunk ends with `\n` or a newline boundary is inserted.
5. `edit_file` (single and multi-edit) reports exact line deltas without
   phantom +/-1 drift when adding or removing a trailing newline.
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402
from tools.handlers.file_ops import (  # noqa: E402
    _count_text_lines,
    _inline_tool_edit_file,
    _inline_tool_read_file,
    _inline_tool_write_file,
    _inline_tool_write_file_append,
)

h = Harness(style="summary", pad=True)
check = h.check


async def _run_async_checks() -> None:
    check("_count_text_lines empty -> 0", _count_text_lines("") == 0)
    check("_count_text_lines single without newline -> 1", _count_text_lines("abc") == 1)
    check("_count_text_lines single with trailing LF -> 1", _count_text_lines("abc\n") == 1)
    check("_count_text_lines multi LF with trailing LF -> 3", _count_text_lines("a\nb\nc\n") == 3)
    check("_count_text_lines multi CRLF with trailing CRLF -> 3", _count_text_lines("a\r\nb\r\nc\r\n") == 3)
    check("_count_text_lines blank lines preserved -> 4", _count_text_lines("a\n\nb\n\n") == 4)

    with tempfile.TemporaryDirectory(prefix="hm_line_counts_") as td:
        ws = Path(td)
        lock = str(ws)

        # 1. write_file create with trailing newline matches read_file total lines
        body_10 = "".join(f"line {i}\n" for i in range(1, 11))
        res_create = await _inline_tool_write_file({"path": "ten.txt", "content": body_10}, ws, lock)
        res_read = await _inline_tool_read_file({"path": "ten.txt"}, ws, lock)
        check("write_file create reports exact +10 lines (no +1 trailing newline)",
              "(+10 lines)" in res_create, res_create)
        check("read_file reports matching total lines: 10",
              "total lines: 10]" in res_read, res_read)

        # 2. write_file rewrite pre-existing 0-byte file reports (+2/-0 lines)
        (ws / "empty.txt").write_text("", encoding="utf-8")
        res_rew_empty = await _inline_tool_write_file({"path": "empty.txt", "content": "x\ny\n"}, ws, lock)
        check("write_file rewrite 0-byte file reports (+2/-0 lines)",
              "(+2/-0 lines)" in res_rew_empty, res_rew_empty)

        # 4. write_file rewrite with blank lines compares total vs total lines
        with_blanks = "a = 1\n\nb = 2\n\nc = 3\n\n"  # 6 total lines, 3 non-blank
        await _inline_tool_write_file({"path": "blanks.txt", "content": with_blanks}, ws, lock)
        updated_blanks = "a = 10\n\nb = 20\n\nc = 30\n\n"  # 6 total lines, 3 non-blank
        res_rew = await _inline_tool_write_file({"path": "blanks.txt", "content": updated_blanks}, ws, lock)
        check("write_file rewrite with blank lines reports (+6/-6 lines), not (+7/-3 lines)",
              "(+6/-6 lines)" in res_rew, res_rew)

        # 5. shrink guard still fires using non-blank count (_old_n >= 30)
        big_txt = "".join(f"val_{i} = {i}\n" for i in range(35))
        await _inline_tool_write_file({"path": "big.txt", "content": big_txt}, ws, lock)
        res_shrink = await _inline_tool_write_file({"path": "big.txt", "content": "tiny = 1\n"}, ws, lock)
        check("write_file shrink guard still blocks 35 -> 1 content-line collapse",
              "WRITE_FILE_SUSPICIOUS_SHRINK" in res_shrink, res_shrink)

        # 6. write_file_append: no trailing newline & newline-boundary insertion
        await _inline_tool_write_file({"path": "app.txt", "content": "first"}, ws, lock)
        res_app1 = await _inline_tool_write_file_append({"path": "app.txt", "content": "second"}, ws, lock)
        check("write_file_append single line without trailing LF reports +1 lines with boundary",
              "(+1 lines," in res_app1 and "newline boundary inserted" in res_app1, res_app1)
        res_app2 = await _inline_tool_write_file_append({"path": "app.txt", "content": "third\nfourth\n"}, ws, lock)
        check("write_file_append two lines with trailing LF reports +2 lines (not +3)",
              "(+2 lines," in res_app2, res_app2)

        # 7. edit_file single-edit: adding trailing newline alongside content edit does not skew line delta
        await _inline_tool_write_file({"path": "ed.txt", "content": "alpha\nbeta"}, ws, lock)
        res_ed_nl = await _inline_tool_edit_file(
            {"path": "ed.txt", "old_text": "beta", "new_text": "beta_v2\n"}, ws, lock
        )
        check("edit_file adding trailing newline reports +0 lines (not +1)",
              "(+0 lines)" in res_ed_nl, res_ed_nl)

        res_ed_add = await _inline_tool_edit_file(
            {"path": "ed.txt", "old_text": "beta_v2\n", "new_text": "beta_v2\ngamma\n"}, ws, lock
        )
        check("edit_file adding one line reports +1 lines",
              "(+1 lines)" in res_ed_add, res_ed_add)

        # 8. edit_file multi-edit path
        res_multi = await _inline_tool_edit_file(
            {
                "path": "ed.txt",
                "edits": [
                    {"old_text": "alpha", "new_text": "alpha1\nalpha2"},
                    {"old_text": "gamma\n", "new_text": "gamma"},
                ],
            },
            ws,
            lock,
        )
        check("edit_file multi-edit reports exact +1 lines even when trailing newline changes",
              "applied 2 edits (+1 lines)" in res_multi, res_multi)


def main() -> int:
    asyncio.run(_run_async_checks())
    return h.finish("file_ops_line_counts")


if __name__ == "__main__":
    sys.exit(main())
