# -*- coding: utf-8 -*-
"""Going back in a chat: the messages from one prompt on are gone, the files
its runs changed are as they were, and nothing of the user's own is lost."""
import asyncio
import os
import re
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sessions = Path(tempfile.mkdtemp(prefix="hm_rewind_"))
os.environ["HIVEMIND_SESSIONS_DIR"] = str(sessions)
os.environ["HIVEMIND_NO_NOTIFY"] = "1"

import settings as st  # noqa: E402

st.SETTINGS_FILE = sessions.with_name(sessions.name + "_settings.json")

import server as srv  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from context.chat import (  # noqa: E402
    _load_chat_context, _mutate_chat_context, history_seed, init_chat_context, load_chat_images, save_chat_images)
from core import chat_rewind, chat_run  # noqa: E402
from hive_functions.hivemind_feature.ast_tools import edit_ast_file  # noqa: E402
from hivemind_gateway.bridge import RunBridge  # noqa: E402
from infra import run_control as RC  # noqa: E402
from routers import chats as C  # noqa: E402
from tests import test_ui_playwright_smoke as smoke  # noqa: E402
from tests._harness import Harness  # noqa: E402
from tools.handlers import _shared, code_intel  # noqa: E402
from tools.workspace import get_transaction, new_transaction  # noqa: E402

init_chat_context(sessions, C._chats_cache, C._cache_lock)  # as the server does when it starts
h = Harness(style="plain")
check = h.check
api = TestClient(srv.app, base_url="http://127.0.0.1")
ws = Path(tempfile.mkdtemp(prefix="hm_rewind_ws_"))


class EngineGone(Exception):
    pass


def write(name, text):
    """As a tool writes: copy first, then change."""
    p = ws / name
    get_transaction().capture_before(p)
    p.unlink() if text is None else p.write_bytes(text.encode())


def run(cid, *writes, chunks=1, fail=False):
    """One run through the real frame of every run, with a stand-in for the model."""
    async def _model(*_a, **_k):
        yield 'data: {"type": "run_id", "run_id": "r1"}\n\n'
        for n in range(chunks):
            new_transaction(same_run=True).begin()
            for name, text in writes[n::chunks]:
                write(name, text)
        if fail:
            raise EngineGone

    async def _drive():
        async for _ in chat_run.run_stream("q", [], "chat", 1, None, chat_id=cid):
            pass

    keep, chat_run._run_stream_locked = chat_run._run_stream_locked, _model
    try:
        asyncio.run(_drive())
    except EngineGone:
        pass
    finally:
        chat_run._run_stream_locked = keep


def ask(cid, ts, text):
    msgs = api.get(f"/chats/{cid}").json()["messages"] if cid else []
    msgs += [{"role": "user", "content": text, "ts": ts}]
    if cid:
        api.put(f"/chats/{cid}", json={"messages": msgs})
        return cid
    return api.post("/chats", json={"title": "t", "messages": msgs, "workspace": str(ws)}).json()["id"]


def answer(cid, text):
    msgs = api.get(f"/chats/{cid}").json()["messages"]
    api.put(f"/chats/{cid}", json={"messages": [*msgs, {"role": "assistant", "agent": "Coder", "content": text, "ts": 5}]})


def texts(cid):
    return [m["content"] for m in api.get(f"/chats/{cid}").json()["messages"]]


def files():
    return {p.name: p.read_bytes().decode() for p in sorted(ws.iterdir())}


def three_turns():
    """hello.py changed twice, new.py made in turn 2, old.py deleted in turn 3."""
    for p in ws.iterdir():
        p.unlink()
    (ws / "hello.py").write_bytes(b"one\r\n")
    (ws / "old.py").write_bytes(b"old\n")
    (ws / "mine.txt").write_bytes(b"mine\n")
    cid = ask("", 1000, "first")
    run(cid, ("hello.py", "two\n"))
    answer(cid, "a1")
    ask(cid, 2000, "second")
    run(cid, ("hello.py", "three\n"), ("new.py", "new\n"), chunks=2)
    answer(cid, "a2")
    ask(cid, 3000, "third")
    run(cid, ("hello.py", "four\n"), ("old.py", None))
    answer(cid, "a3")
    return cid


def back(cid, at, with_files=True, **more):
    chat = api.get(f"/chats/{cid}")
    asked = [m.get("ts") for m in chat.json()["messages"] if m["role"] == "user"] if chat.is_success and cid != ".." else []
    return api.post(f"/chats/{cid}/rewind", json={
        "at": at, "nth": asked.index(at) if at in asked else 0, "files": with_files, **more})


def names(paths):
    return sorted(Path(p).name for p in paths)


cid = three_turns()
_mutate_chat_context(cid, lambda c: c.update({"last_run": {"task": "third"}, "resume": {"x": 1}, "workspace": str(ws)}))
shown = api.get(f"/chats/{cid}/rewind", params={"at": 2000}).json()["files"]
check("1a. the preview names the files, and changes nothing",
      names(f["path"] for f in shown) == ["hello.py", "new.py", "old.py"] and not any(f["keep"] for f in shown)
      and files()["hello.py"] == "four\n", repr(shown))
r = back(cid, 2000)
check("1b. the chat ends before the message, its text comes back for the input",
      r.status_code == 200 and texts(cid) == ["first", "a1"] and r.json()["prompt"] == "second", r.text)
check("1c. files are as the second run found them: changed back, made ones gone, deleted ones back",
      files() == {"hello.py": "two\n", "mine.txt": "mine\n", "old.py": "old\n"}, repr(files()))
ctx = _load_chat_context(cid)
check("1d. the chat forgets the removed runs, not its workspace",
      "last_run" not in ctx and "resume" not in ctx and ctx.get("workspace") == str(ws), repr(sorted(ctx)))
check("1e. the model gets only what is left",
      [m["content"] for m in history_seed(cid)] == ["first", "a1"], repr(history_seed(cid)))
back(cid, 1000)
check("1f. going back once more, to the very first message: every byte as it was, chat empty",
      (ws / "hello.py").read_bytes() == b"one\r\n" and texts(cid) == [], repr(files()))

cid = three_turns()
(ws / "hello.py").write_bytes(b"my own work\n")
r = back(cid, 2000).json()
check("2a. a file you changed since stays yours and is named",
      files()["hello.py"] == "my own work\n" and names(f["path"] for f in r["left"]) == ["hello.py"]
      and "changed since" in r["left"][0]["keep"] and names(r["restored"]) == ["new.py", "old.py"], repr(r))



def my_work_between():
    """Run 1 writes two files, the user goes on in them, run 2 writes them again."""
    (ws / "hello.py").write_bytes(b"one\n")
    (ws / "made.py").unlink(missing_ok=True)
    cid = ask("", 1000, "make it")
    run(cid, ("hello.py", "run 1\n"), ("made.py", "run 1\n"))
    for name in ("hello.py", "made.py"):
        (ws / name).write_bytes(b"my own work\n")
    answer(cid, "a1")
    ask(cid, 2000, "go on")
    run(cid, ("hello.py", "run 2\n"), ("made.py", "run 2\n"))
    return cid


r = back(my_work_between(), 1000).json()
check("2b. nor is your work between two runs lost: such a file stays and is named",
      files().get("hello.py") == files().get("made.py") == "run 2\n" and names(f["path"] for f in r["left"]) == ["hello.py", "made.py"]
      and all("between" in f["keep"] for f in r["left"]), repr((r, files())))
back(my_work_between(), 2000)
check("2c. back to before the second run it is there again", files().get("hello.py") == files().get("made.py") == "my own work\n", repr(files()))
(ws / "made.py").unlink(missing_ok=True)

cid = three_turns()
back(cid, 3000, with_files=False)
check("3a. chat only: the files stay", files().get("hello.py") == "four\n" and texts(cid)[-1] == "a2", repr(files()))
ask(cid, 4000, "third, other words")
run(cid, ("hello.py", "five\n"))
back(cid, 4000)
check("3b. a later message puts back only its own run", files()["hello.py"] == "four\n", repr(files()))
back(cid, 1000)
check("3c. and an earlier one also what was left before", files() == {"hello.py": "one\r\n", "mine.txt": "mine\n", "old.py": "old\n"}, repr(files()))

cid = ask("", 1000, "breaks")
run(cid, ("hello.py", "half\n"), fail=True)
check("4a. a run that broke off can be taken back too",
      names(f["path"] for f in api.get(f"/chats/{cid}/rewind", params={"at": 1000}).json()["files"]) == ["hello.py"])
ask(cid, 2000, "only talk")
run(cid)
check("4b. a run without changes does not get those of the one before",
      api.get(f"/chats/{cid}/rewind", params={"at": 2000}).json()["files"] == [])



async def _page_closed(cid):
    """The page goes away in the middle: the run is closed from outside."""
    async def _model(*_a, **_k):
        new_transaction(same_run=True).begin()
        write("hello.py", "cut off\n")
        yield 'data: {"type": "status"}\n\n'
        await asyncio.sleep(60)

    keep, chat_run._run_stream_locked = chat_run._run_stream_locked, _model
    try:
        gen = chat_run.run_stream("q", [], "chat", 1, None, chat_id=cid)
        await asyncio.create_task(gen.__anext__())
        await asyncio.create_task(gen.aclose())
    finally:
        chat_run._run_stream_locked = keep


cid = ask("", 1000, "closed")
asyncio.run(_page_closed(cid))
check("4c. nor is a run lost that ended because the page was closed",
      names(f["path"] for f in api.get(f"/chats/{cid}/rewind", params={"at": 1000}).json()["files"]) == ["hello.py"])

cid = three_turns()
before = files()
RC._chat_active_run[cid] = "r9"
r = back(cid, 1000)
RC._chat_active_run.pop(cid)
check("5a. not while a run works in the chat", r.status_code == 409 and len(texts(cid)) == 6 and files() == before, r.text)
RC.set_active_top_run_id("r9")  # another chat, maybe in the same folder
r = back(cid, 1000)
RC.set_active_top_run_id("")
check("5a2. nor with files while another chat works", r.status_code == 409 and len(texts(cid)) == 6 and files() == before, r.text)
r = back(cid, 1000, base_rev=1)
check("5b. not when the chat changed elsewhere", r.status_code == 409 and len(texts(cid)) == 6 and files() == before, r.text)
check("5c. an unknown message or a wrong value changes nothing",
      [back(cid, 1234).status_code, back(cid, "x").status_code, back("..", 1000).status_code >= 400] == [404, 400, True]
      and files() == before)

cid = ask(ask("", 1000, "old chat"), 1000, "same time")
r = back(cid, 1000, nth=1)
check("5d. of two messages with the same time the asked one is meant", texts(cid) == ["old chat"], r.text)



class _Hive:
    """What the phone gateway talks to: the real chat routes."""
    async def get_chat(self, cid):
        return api.get(f"/chats/{cid}")

    async def put_chat_messages(self, cid, messages, rev):
        return api.put(f"/chats/{cid}", json={"messages": messages, "base_rev": rev})


def a_link_somewhere_else():
    """The folder of a changed file is a link to another place by now."""
    outside = Path(tempfile.mkdtemp(prefix="hm_rewind_out_"))
    (ws / "sub").mkdir()
    (ws / "sub" / "l.txt").write_bytes(b"old")
    cid = ask("", 1000, "one")
    run(cid, ("sub/l.txt", "new"))
    (ws / "sub" / "l.txt").replace(outside / "l.txt")
    (ws / "sub").rmdir()
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(outside), str(ws / "sub"))
    else:
        (ws / "sub").symlink_to(outside)
    try:
        out = chat_rewind.restore_files(cid, 1000)
        check("a file behind a link that was made later is named and left alone",
              (outside / "l.txt").read_bytes() == b"new" and "link" in str(out["left"]), str(out))
    finally:
        (ws / "sub").rmdir() if sys.platform == "win32" else (ws / "sub").unlink()


a_link_somewhere_else()


def now():
    time.sleep(0.02)
    return int(time.time() * 1000)


def asked(cid):
    return [m.get("ts") for m in api.get(f"/chats/{cid}").json()["messages"] if m["role"] == "user"]


cid = ask("", 1000, "at the desk")
run(cid, ("mine.txt", "desk\n"))
answer(cid, "a1")
asyncio.run(RunBridge._write_turn(SimpleNamespace(hive=_Hive()), cid, {"role": "user", "content": "from the phone"}))
run(cid, ("mine.txt", "phone\n"))
r = back(cid, asked(cid)[-1])
check("5e. a message from the phone has its own run", r.status_code == 200 and files()["mine.txt"] == "desk\n", f"{r.text} {files()}")

cid = ask("", 1000, "saved")
run(cid, ("mine.txt", "saved\n"))
answer(cid, "a1")
sent = now()
run(cid, ("mine.txt", "not saved\n"))      # auto-save is off: the message comes into the saved chat later
later = now()
ask(cid, sent, "saved only now")
check("5f. so has a message that was not saved before its run",
      len(api.get(f"/chats/{cid}/rewind", params={"at": later}).json()["files"]) == 0
      and back(cid, sent).status_code == 200 and files()["mine.txt"] == "saved\n", repr(files()))

cid, png = ask("", now(), "look at this"), "data:image/png;base64,iVBORw0KGgo="
save_chat_images(cid, [png])
second = now()
ask(cid, second, "and now")
back(cid, second)
kept = len(load_chat_images(cid))
back(cid, asked(cid)[0])
check("5g. a picture from before the message stays, one from after it goes", (kept, len(load_chat_images(cid))) == (1, 0), repr(kept))

(ws / "tree.py").write_bytes(b"def f():\n    return 1\n")
_shared.edit_ast_file, tx = edit_ast_file, new_transaction()
tx.begin()
said = asyncio.run(code_intel._inline_tool_edit_ast(
    {"path": "tree.py", "target_type": "function", "target_name": "f", "new_code": "def f():\n    return 2\n"}, ws, str(ws)))
check("5h. edit_ast copies the file first, like the other tools",
      "return 2" in files()["tree.py"] and names(tx.run_start) == ["tree.py"], f"{said[:80]} {tx.run_start}")

chat_rewind._MAX_FILE = 3
cid = ask("", 1000, "big")
run(cid, ("mine.txt", "changed\n"))
r = back(cid, 1000).json()
check("6a. a file that is too large to copy is named", [f["keep"] for f in r["left"]] == ["too large, there is no copy"]
      and files()["mine.txt"] == "changed\n", repr(r))

cid = ask("", 1000, "grows")
(ws / "mine.txt").write_bytes(b"ab")
run(cid, ("mine.txt", "much larger"))
answer(cid, "a1")
ask(cid, 2000, "shrinks")
run(cid, ("mine.txt", "cd"))
r = back(cid, 1000).json()
check("6b. a file that was too large only in between comes back", files()["mine.txt"] == "ab" and not r["left"], repr(r))
cid = ask("", 1000, "older list")
run(cid, ("mine.txt", "cd"))
runs = sessions / f"{cid}.blobs" / "rewind" / "runs.json"
runs.write_text(re.sub(r'"before": "\w+"', '"before": null', runs.read_text("utf-8")), "utf-8")
back(cid, 1000)
check("6c. an entry without a copy never deletes a file", files().get("mine.txt") == "cd", repr(files()))

cid = ask("", 1000, "always on")
run(cid, ("mine.txt", "x\n"))
check("7a. copies are saved automatically without a setting", (sessions / f"{cid}.blobs" / "rewind").exists())
check("7b. chat_rewind_enabled is removed from defaults", "chat_rewind_enabled" not in st.DEFAULT_SETTINGS)
cid = three_turns()
there = (sessions / f"{cid}.blobs" / "rewind").exists()
api.delete(f"/chats/{cid}")
check("7c. the copies go away with the chat", there and not (sessions / f"{cid}.blobs").exists())

cid = ask("", 1000, "bad ts")
_bad_data = C._load_chat_full(cid)
_bad_data["messages"][-1]["ts"] = "2026-12-28T10:00:00"
C._save_chat(cid, _bad_data)
check("7d. prompt_time handles non-integer ts without crashing", isinstance(chat_rewind.prompt_time(cid), int))

cid = three_turns()
_r_only = api.post(f"/chats/{cid}/rewind", json={"at": 2000, "nth": 1, "files": False, "base_rev": C._load_chat_full(cid)["rev"]})
check("7e. Chat-only rewind keeps file copies for an earlier rewind",
      _r_only.status_code == 200 and names(f["path"] for f in api.get(f"/chats/{cid}/rewind", params={"at": 1000}).json()["files"]) == ["hello.py", "new.py", "old.py"], _r_only.text)


async def _keep_run_runtime_error_cleans_up(chat_id):
    keep_locked = chat_run._run_stream_locked
    keep_keep = chat_rewind.keep_run

    async def _stream(*_a, **_kw):
        RC.set_active_top_run_id("r-keep-err")
        yield 'data: {"type": "run_id", "run_id": "r-keep-err"}\n\n'

    def _boom(*_a, **_kw):
        raise RuntimeError("sessions dir gone")

    chat_run._run_stream_locked = _stream
    chat_rewind.keep_run = _boom
    try:
        async for _ in chat_run.run_stream("x", [], "simple", 1, None, chat_id=chat_id):
            pass
    finally:
        chat_run._run_stream_locked = keep_locked
        chat_rewind.keep_run = keep_keep


_cid_err = ask("", 1000, "keep err")
asyncio.run(_keep_run_runtime_error_cleans_up(_cid_err))
check("7f. active top run ID is cleared even when keep_run raises RuntimeError",
      RC.get_active_top_run_id() == "" and not RC.get_active_chat_run(_cid_err))


class Handler(smoke._make_handler(smoke._build_api_payloads(), [], [], threading.Lock())):
    """The mocked UI server of the smoke test, but with the real /chats routes."""

    def _any(self, mocked):
        if not re.match(r"/chats\b", self.path):
            return mocked()
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        r = api.request(self.command, self.path, content=body, headers={"content-type": "application/json"})
        self.send_response(r.status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(r.content)))
        self.end_headers()
        self.wfile.write(r.content)

    def do_GET(self):
        self._any(super().do_GET)

    def do_POST(self):
        self._any(super().do_POST)

    def do_PUT(self):
        self._any(super().do_PUT)


def browser_part():
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        check("playwright is available", os.environ.get("HIVEMIND_REQUIRE_PLAYWRIGHT") != "1", str(exc))
        return
    cid = three_turns()
    (ws / "old.py").write_bytes(b"mine again\n")
    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{http.server_address[1]}"
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except PlaywrightError as exc:
            check("chromium is available", os.environ.get("HIVEMIND_REQUIRE_PLAYWRIGHT") != "1", str(exc)[:200])
            return
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base) else r.abort())
        page.goto(base + "/", wait_until="domcontentloaded")
        page.wait_for_selector("#h-dot.on", timeout=10000)
        page.evaluate("id => loadChat(id)", cid)
        button = page.locator("#chat .msg-user .msg-rewind-btn").nth(1)
        button.wait_for(state="attached")
        check("8a. no sidebar toggle exists", page.locator("#chat-rewind-toggle").count() == 0)
        page.locator("#chat .msg-user").nth(1).hover()
        button.wait_for(state="visible")
        button.click()
        card = page.locator(".rewind-card")
        card.wait_for()
        text = card.inner_text()
        check("8b. the card warns and names the files and what stays",
              "Go back in this chat?" in text and "removed from the chat for good" in text
              and "hello.py" in text and "new.py" in text and "stays: changed since the run" in text
              and "Chat and 2 files" in text, text)
        if os.environ.get("REWIND_SHOT"):
            page.screenshot(path=os.environ["REWIND_SHOT"] + "/rewind.png")
        card.get_by_text("Cancel").click()
        check("8c. Cancel changes nothing", card.count() == 0 and len(texts(cid)) == 6 and files()["hello.py"] == "four\n")
        page.evaluate("S.streaming = true")
        button.click(force=True)
        check("8d. not while a run is working", card.count() == 0)
        page.evaluate("S.streaming = false")
        button.click(force=True)
        card.get_by_text("Chat and 2 files").click()
        page.wait_for_function("document.querySelectorAll('#chat .msg-user').length === 1")
        page.wait_for_function("document.getElementById('input').value === 'second'")
        check("8e. the chat ends before the message, its text is in the input, the files are back",
              texts(cid) == ["first", "a1"] and files() == {"hello.py": "two\n", "mine.txt": "mine\n", "old.py": "mine again\n"},
              repr((texts(cid), files())))
        said = page.locator("#status-el").inner_text()
        check("8f. the page says what was put back and what not", "Files put back: 2" in said and "old.py" in said, said)
        page.evaluate("persistCurrentChat(true)")
        page.wait_for_timeout(200)
        check("8g. the next save does not bring the removed part back", texts(cid) == ["first", "a1"], repr(texts(cid)))
        check("8h. no error in the page", not errors, repr(errors))
        browser.close()
    http.shutdown()


def long_chat_over_40_runs():
    """Audit #2: 45 runs in one chat must still rewind accurately to message 1."""
    (ws / "long.txt").write_bytes(b"v0")
    (ws / "once.txt").write_bytes(b"orig")
    cid = ask("", 1000, "msg 0")
    run(cid, ("long.txt", "v1"), ("once.txt", "touched in run 1"))
    for i in range(2, 46):
        ask(cid, 1000 + i * 1000, f"msg {i - 1}")
        run(cid, ("long.txt", f"v{i}"))
    r = back(cid, 1000)
    check("5e. 45-run chat rewinds back to v0 and reverts run-1-only file",
          r.status_code == 200
          and (ws / "long.txt").read_bytes() == b"v0"
          and (ws / "once.txt").read_bytes() == b"orig",
          repr((r.status_code, (ws / "long.txt").read_bytes(), (ws / "once.txt").read_bytes())))


def delete_chat_surfaces_oserror():
    """DELETE /chats/{id} returns 500 and keeps cache entry when main json unlink fails."""
    from unittest import mock
    import routers.chats as rc

    cid = ask("", 1000, "locked chat")
    chat_entry = rc._chats_cache.get(cid)
    real_unlink = Path.unlink

    def _fail_main(self, *args, **kwargs):
        if self.name.endswith(f"_{cid}.json"):
            raise PermissionError("file is locked")
        return real_unlink(self, *args, **kwargs)

    with mock.patch.object(Path, "unlink", _fail_main):
        resp = api.delete(f"/chats/{cid}")
    check("9a. delete_chat returns 500 and restores cache on OSError",
          resp.status_code == 500
          and resp.json().get("ok") is False
          and "locked" in resp.json().get("error", "")
          and cid in rc._chats_cache
          and rc._chats_cache[cid] is chat_entry,
          f"status={resp.status_code} body={resp.text}")


def put_chat_missing_workspace():
    """PUT /chats/{id} with messages still saves when workspace was deleted; workspace-only PUT returns 400."""
    cid = ask("", 1000, "initial message")
    missing = ws / "deleted_mid_chat_dir"
    chat_data = api.get(f"/chats/{cid}").json()
    new_msgs = [*chat_data["messages"], {"role": "user", "content": "saved after deletion", "ts": 2000}]
    r_msgs = api.put(f"/chats/{cid}", json={
        "messages": new_msgs,
        "workspace": str(missing),
        "base_rev": chat_data["rev"],
    })
    check("9b. PUT with messages and missing workspace succeeds and saves messages",
          r_msgs.status_code == 200
          and api.get(f"/chats/{cid}").json()["messages"][-1]["content"] == "saved after deletion",
          f"status={r_msgs.status_code} body={r_msgs.text}")
    r_ws_only = api.put(f"/chats/{cid}", json={"workspace": str(missing)})
    check("9c. PUT with missing workspace only still returns 400",
          r_ws_only.status_code == 400
          and "does not exist" in r_ws_only.text.lower(),
          f"status={r_ws_only.status_code} body={r_ws_only.text}")


chat_rewind._MAX_FILE = 5 * 1024 * 1024
long_chat_over_40_runs()
delete_chat_surfaces_oserror()
put_chat_missing_workspace()
browser_part()
sys.exit(h.finish("chat_rewind"))
