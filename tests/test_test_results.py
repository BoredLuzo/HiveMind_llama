# -*- coding: utf-8 -*-
"""What a test run says is what the run reports: exit codes through a pipe, green
runs whose text speaks of failures, a tool call with a repaired path, profile
fields that are set back to automatic."""
import asyncio
import contextlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import httpx  # noqa: E402

import _harness  # noqa: E402

h = _harness.Harness()
check = h.check
TMP = pathlib.Path(tempfile.mkdtemp(prefix="hm_results_"))

# -- run_bash: the result of the tests, not of the command behind the pipe
from tools.runner import _run_inline_tool  # noqa: E402
from utils.tool import run_bash_failed  # noqa: E402

(TMP / "test_red.py").write_text("print('1 failed in 0.30s')\nraise SystemExit(1)\n", "utf-8")
(TMP / "test_green.py").write_text("print('1 passed in 0.30s')\n", "utf-8")


def bash(command):
    try:
        out = asyncio.run(asyncio.wait_for(_run_inline_tool("run_bash", {"cmd": command}, str(TMP)), 25))
    except TimeoutError:
        out = "[exit code: still running]"
    return run_bash_failed(str(out)), str(out)[-200:]


if os.name != "nt" or __import__("tools.handlers.exec_tools", fromlist=["x"])._windows_bash_path():
    red, out = bash("python test_red.py 2>&1 | tail -3")
    check("red tests behind a pipe are red", red and "1 failed" in out, out)
    red, out = bash("python test_green.py 2>&1 | tail -3")
    check("green tests behind a pipe are green", not red and "1 passed" in out, out)
    red, out = bash("python test_green.py 2>&1 | grep FAILED | tail -3")
    check("green tests whose failures are searched for stay green", not red, out)
    for name, code in (("green", False), ("red", True)):
        red, out = bash(f"cd . || exit; yes | python test_{name}.py")
        check(f"{name} tests behind something that types for them are {name}", red is code, out)
        red, out = bash(f"cd . || exit; python test_{name}.py | tail -1")
        check(f"{name} tests in the last pipe of a line are {name}", red is code, out)
    for behind in ("grep head", "tee head.log", "sed 's/a;b/c/'", "\\\n tail -1", "head -1", "& head -1", "grep -q failed", 'grep "a\\" ; b"',
                   "\n tail -1", "tail -1\n# done"):
        red, out = bash(f"python test_red.py 2>&1 | {behind}")
        check(f"red tests are red before: {behind}", red, out)
    for command in ("python.exe test_red.py | tail -1", "# don't stop\npython test_red.py | sed 's/1/2/'", "yes | python test_red.py | tail -1",
                    "python -u test_red.py | tail -1", "python -m unittest test_red | tail -1",
                    "python -W ignore test_red.py | tail -1", "python -X utf8 test_red.py | tail -1",
                    "python test_red.py <<'EOF' | tail -1\nhi | there\nEOF",
                    "python test_red.py <<'END-1' | tail -1\nhi\nEND-1"):
        check(f"red tests are red: {command}", bash(command)[0], bash(command)[1])
    (TMP / "test_long.py").write_text("for n in range(40000): print(n, 'passed')\n", "utf-8")
    for behind in ("head -1", "grep -q passed", "grep --quiet passed", "sed 1q", "& head -1"):
        red, out = bash(f"python test_long.py |{behind}")
        check(f"green tests with a long output are green before: {behind}", not red, out)
    red, out = bash("grep pytest test_red.py | wc -l")
    check("looking for the word pytest runs no tests", not red and out.strip().endswith("0"), out)
    (TMP / "pytest.ini").write_text("[pytest]\n", "utf-8")
    for command in ("cat pytest.ini | grep -q nothing", "echo pytest | grep -q nothing", "sed 1q pytest.ini | grep -q nothing"):
        check(f"nothing found is not reported as found: {command}", "exit 1" in bash(command)[1], bash(command)[1])
    red, out = bash("yes | head -1; printf 'one\\ntwo\\n' | { head -1 test_red.py > /dev/null; cat; }; python test_green.py | tail -1")
    check("the commands before the tests work as always", not red and "y\none\ntwo\n1 passed" in out, out)
    red, out = bash("python test_green.py 2>&1 | grep FAILED")
    check("green tests without a FAILED line are green", not red, out)
    red, out = bash("python test_green.py | cat | head -1")
    check("a pipe that ends early is no failure", not red, out)
    red, out = bash("python -c \"print('a' * 9)\" | grep -c a | head -1")
    check("other commands with a pipe are left alone", not red, out)

# -- run_tests: exit code 0 is green, whatever a test is called
from hive_functions.test_runner import run_tests  # noqa: E402

(TMP / "js").mkdir()
(TMP / "js" / "package.json").write_text(json.dumps({"scripts": {"test": "node -e 1"}}), "utf-8")


def npm(text, code):
    class Proc:
        returncode = code
        pid = 0

        async def communicate(self, *_a):
            return text.encode(), b""

        async def wait(self):
            return code
    with mock.patch("asyncio.create_subprocess_exec", mock.AsyncMock(return_value=Proc())), \
            mock.patch("asyncio.create_subprocess_shell", mock.AsyncMock(return_value=Proc())):
        return asyncio.run(run_tests(workspace=str(TMP / "js")))


result = npm("PASS login.test.js\n  locks the account after 3 failed logins\nTests: 1 passed, 1 total\n", 0)
check("a test called '3 failed logins' does not make a green run red", result.is_clean(), result.summary())
result = npm("FAIL login.test.js\nTests: 2 failed, 1 passed, 3 total\n", 1)
check("a red run is red and counts its failures", not result.success and result.failure_count == 2, result.summary())

# HiveMind in a console window: its keyboard must not reach the tests, or a runner such as Vitest starts to watch
(TMP / "keys").mkdir()
(TMP / "keys" / "test_keys.py").write_text("import os\ndef test_keys():\n    assert os.read(0, 1) == b''\n", "utf-8")
(TMP / "keys" / "pytest.ini").write_text("[pytest]\naddopts = -s\n", "utf-8")
code = ("import asyncio, sys; from hive_functions.test_runner import run_tests; "
        "print('clean', asyncio.run(run_tests(workspace=sys.argv[1], timeout=15)).is_clean())")
server = subprocess.Popen([sys.executable, "-c", code, str(TMP / "keys")], cwd=ROOT, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
said = server.stdout.read()  # its keyboard stays open and silent all the time
server.stdin.close()
check("tests that read the keyboard end, they do not wait for the time limit", "clean True" in said, said[-200:])

# -- the tool loop: a call that ran after a repair stays in the history
from core.tool_loop import ToolLoop, ToolLoopConfig  # noqa: E402

asked = []


def model(request):
    asked.append(json.loads(request.content))
    call = {"id": "c1", "type": "function", "function": {"name": "run_bash", "arguments": '{"command": "type C:\\work\\a.txt"}'}}
    message = {"role": "assistant", "content": "", "tool_calls": [call]} if len(asked) == 1 else {"role": "assistant", "content": "done"}
    return httpx.Response(200, json={"choices": [{"message": message}], "usage": {}})


async def loop():
    async def tool(name, args, *_a, **_k):
        ran.append(args)
        return "[run_bash: exit 0]\nhello from a.txt"
    async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
        tl = ToolLoop(ToolLoopConfig(stream=False, max_rounds=3, tools=[
            {"type": "function", "function": {"name": "run_bash", "parameters": {"type": "object", "properties": {"command": {"type": "string"}}}}}]),
            client, 1, workspace=str(TMP))
        with mock.patch("tools.runner._run_inline_tool", tool), mock.patch("core.tool_loop._run_inline_tool", tool, create=True):
            async for _ in tl.run([{"role": "user", "content": "show a.txt"}]):
                pass

ran = []
asyncio.run(loop())
sent = json.dumps(asked[-1]["messages"])
check("a tool call with a crooked path runs once and the model sees its result",
      len(ran) == 1 and "hello from a.txt" in sent and "never executed" not in sent, f"{ran} {sent[-300:]}")

asked.clear()


async def chat():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: (asked.append(1), httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "It is noon."}}], "usage": {}}))[1])) as client:
        tl = ToolLoop(ToolLoopConfig(stream=False, max_rounds=8, tools=[]), client, 1, workspace=str(TMP))
        return [e["content"] async for e in tl.run([{"role": "user", "content": "What time is it?"}]) if e["type"] == "token"]

check("an answer without a tool is the answer, asked once", asyncio.run(chat()) == ["It is noon."] and len(asked) == 1, str(asked))

# -- the shell: what is text stays as it is, what the shell has to read goes to the shell
if os.name == "nt" and __import__("tools.handlers.exec_tools", fromlist=["x"])._windows_bash_path():
    (TMP / "cfg.txt").write_text('dir = "/tmp/cache"\n', "utf-8")
    red, out = bash('grep -n "/tmp/cache" cfg.txt')
    check("a search for /tmp/... finds it", not red and "1:dir" in out, out)
    bash("cat > app.env <<'EOF'\nLOG=/tmp/app.log\nrun > /tmp/x\nEOF")
    bash("echo 'CACHE /tmp/c' >> app.env")
    check("a file written by the shell keeps /tmp/...",
          (TMP / "app.env").read_text("utf-8") == "LOG=/tmp/app.log\nrun > /tmp/x\nCACHE /tmp/c\n", (TMP / "app.env").read_text("utf-8"))
    red, out = bash("echo hi > /tmp/hm_probe.txt && python -c \"print(open('/tmp/hm_probe.txt').read())\" && rm /tmp/hm_probe.txt")
    check("a program still finds the file that the shell wrote there", not red and "hi" in out, out)
    bash("mkdir -p src/{components,hooks}")
    bash("mkdir out # the results")
    bash("touch src/a.{js,ts}")
    check("mkdir and touch with braces and comments",
          sorted(p.relative_to(TMP).as_posix() for p in TMP.rglob("*") if p.name in ("components", "hooks", "a.js", "a.ts", "out", "#"))
          == ["out", "src/a.js", "src/a.ts", "src/components", "src/hooks"], str(sorted(p.name for p in TMP.iterdir())))

    for command in ("mkdir -p ../hm_out/{a,b}", "touch ../hm_{a,b}.txt"):
        red, out = bash(command)
        check(f"{command} stays in the workspace", red and not list(TMP.parent.glob("hm_[oab]*")), out)
    (TMP / "src").mkdir(exist_ok=True)
    before = sorted(p.name for p in TMP.rglob("*"))
    for command in ("mkdir -p src/x/../{a,b}", "touch src/x/../e.txt # note"):
        red, out = bash(command)
        check(f"{command}: no file with a name nobody meant", red and sorted(p.name for p in TMP.rglob("*")) == before, out)
    red, out = bash("mkdir ch{1..3}")
    check("two dots in braces are a range", (TMP / "ch2").is_dir(), out)
    for command in ("mkdir -p ~/hm_escape_{a,b}", "touch $HOME/hm_escape.txt", "mkdir -p C:/hm_escape/{a,b}", "touch .env # note",
                    "touch {.env,a}", "touch .en{v,v2}", "touch .{.,.}/outside.txt", 'touch "/c/Users/{pwn,a}"'):
        red, out = bash(command)
        check(f"{command} is blocked by workspace/secret guards", red and not (TMP / ".env").exists(), out)
    red, out = bash('touch "notes #1.txt"')
    check('touch "notes #1.txt" preserves quoted #', not red and (TMP / "notes #1.txt").exists() and not (TMP / "notes").exists(), out)

# -- files that are locked, and source code that only sounds like it
from utils.file import is_secret_path  # noqa: E402

ws = TMP / "web"
opened = {name: not is_secret_path(ws / name, ws) for name in (
    "src/sessions/login.js", "src/chats/room.ts", "src/credentials.ts", "lib/secrets.py", ".env.example",
    "sessions/chat.json", "chats/a.md", "credentials.json", "secrets.yaml", ".env", ".env.local", "settings.json",
    "id_rsa.pem", "sessions/chat.json:x.py", "credentials.json. ")}
check("source code can be read whatever its folder is called, chats and keys stay locked",
      [n for n, ok in opened.items() if ok] == list(opened)[:5], str([n for n, ok in opened.items() if ok]))
out = str(asyncio.run(_run_inline_tool("write_file", {"path": "src/sessions/login.js", "content": "function signIn() {}\n"}, str(ws))))
free = [n for n in list(opened)[:5] if is_secret_path(ws / n)] + [n for n in list(opened)[5:] if not is_secret_path(ws / n)]
check("the same without a workspace", not free, str(free))
found = str(asyncio.run(_run_inline_tool("search_code", {"pattern": "signIn"}, str(ws))))
check("it can be written and is found", "login.js" in found and "ERROR" not in out, out[:200] + found[:200])
(ws / "sessions").mkdir()
(ws / "sessions" / "c1.json").write_text("{}", "utf-8")
(ws / "src/sessions/data.json").write_text("{}", "utf-8")
listed = [str(asyncio.run(_run_inline_tool("list_dir", {"path": path}, str(ws)))) for path in ("src/sessions", "sessions")]
check("its folder can be listed, a folder of chats stays locked",
      "login.js" in listed[0] and "data.json" not in listed[0] and "c1.json" not in listed[1] and "DENIED" in listed[1], str(listed))

for name, text in (("src/sessions/handlers/form.js", "function signIn2() {}\n"), ("deep/sessions/v1/auth.js", "function signIn3() {}\n"),
                   ("mix/sessions/c2.json", '{"content": "signIn secret"}'), ("mix/sessions/view.js", "function signIn4() {}\n")):
    (ws / name).parent.mkdir(parents=True, exist_ok=True)
    (ws / name).write_text(text, "utf-8")


def tool(name, **args):
    return str(asyncio.run(_run_inline_tool(name, args, str(ws))))


check("the folders in it are listed too", "handlers" in tool("list_dir", path="src/sessions") and "v1" in tool("list_dir", path="deep/sessions"),
      tool("list_dir", path="src/sessions") + tool("list_dir", path="deep/sessions"))
for rg in ("with", "without"):
    with contextlib.nullcontext() if rg == "with" else mock.patch("tools.handlers.code_intel.shutil.which", return_value=None):
        for name, args in (("find_files", {"pattern": "**/*"}), ("find_files", {"pattern": "*"}), ("search_code", {"pattern": "signIn"}), ("get_signatures", {})):
            found = tool(name, path="src/sessions", **args) + tool(name, path="mix/sessions", **args)
            check(f"{name} {args} works in such a folder ({rg} rg) and leaves the chats out",
                  "login.js" in found and "view.js" in found and "c2.json" not in found and "secret" not in found, found[:400])
            check(f"{name}: a folder of chats stays locked", "DENIED" in tool(name, path="sessions", **args), tool(name, path="sessions", **args)[:200])

# -- model defaults: back to automatic means the field is gone
from model_configs import models_registry as R  # noqa: E402

with mock.patch.object(R, "_MODELS_DIR", TMP), mock.patch.object(R, "USER_DIR", TMP / "user"):
    R.upsert_profile("demo:x", {"num_ctx": 65536, "kv_cache_type": "q8_0", "sampling": {"thinking": {"top_k": 5, "top_p": 0.9}}})
    path = R.upsert_profile("demo:x", {"num_ctx": None, "sampling": {"thinking": {"top_k": None}}})
    saved = json.loads(pathlib.Path(path).read_text("utf-8"))
    R.save_user_profile("demo:x", {"model": "demo:x", "num_ctx": 8192, "gguf": "x.gguf"})
    R.upsert_profile("demo:x", {"num_ctx": 32768})
    now, own = R.get_profile("demo:x"), json.loads(R.find_profile_file("demo:x").read_text("utf-8"))
R.refresh()
check("model defaults are saved where they count: in the own file of the model, when it has one",
      now["num_ctx"] == 32768 and now["kv_cache_type"] == "q8_0" and own == {"model": "demo:x", "num_ctx": 32768, "gguf": "x.gguf"}, str(own))
check("a field set back to automatic is removed, the others stay",
      "num_ctx" not in saved and saved.get("kv_cache_type") == "q8_0" and saved["sampling"]["thinking"] == {"top_p": 0.9}, str(saved))

sys.exit(h.finish("test_results"))
