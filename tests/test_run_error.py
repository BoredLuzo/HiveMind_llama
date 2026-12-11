"""A failed run ends with a reason and a next step, never as "completed"."""
import asyncio
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.run_error import explain_error  # noqa: E402
import core.stream as stream  # noqa: E402
from routers.gateway import _start_failure  # noqa: E402

FAILED = 0


def check(name, ok):
    global FAILED
    FAILED += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")


RAW = (
    'HTTP 400 from llama-server: {"error":{"message":"request (20313 tokens) exceeds the available context size"}}',
    'HTTP 500 from llama-server: {"error":{"message":"vk::Queue::submit: ErrorOutOfDeviceMemory"}}',
    'HTTP 500 from llama-server: {"error":{"message":"something new"}}',
    "llama-server for 'x' unreachable (port 1)",
    "",
)
texts = [explain_error(RuntimeError(r)) for r in RAW]
check("every error has a reason and a next step", all(len(t.splitlines()) == 2 for t in texts))
check("no raw server body reaches the chat", not any("{" in t for t in texts))
check("an unknown server error keeps the server's own words", "something new" in texts[2])
check("context and memory errors get different advice", texts[0] != texts[1])


async def run_failing():
    events = []

    async def emit(ev):
        events.append(ev)
        return ev

    async def runner(_ctx):
        raise RuntimeError(RAW[1])
        yield

    ctx = SimpleNamespace(
        complexity="pipeline", complexity_source="t", auto_memory_from_input=None, t_total=0,
        emit=emit, collect_done_metrics=dict,
        done_event=lambda el, reason, **kw: {"type": "done", "stop_reason": reason, **kw})
    old, stream.run_pipeline = stream.run_pipeline, runner
    try:
        async for _ in stream.run_stream_orchestrated(ctx):
            pass
    finally:
        stream.run_pipeline = old
    return [e for e in events if e["type"] == "done"]


done = asyncio.run(run_failing())
check("a failed run ends once, as an error with a reason",
      len(done) == 1 and done[0]["stop_reason"] == "error" and bool(done[0]["detail"]))

# The Telegram process writes why it gave up; the UI gets that sentence.
with tempfile.TemporaryDirectory() as td:
    log = Path(td) / "gateway.log"
    log.write_text("startup error: from an older start\n", encoding="utf-8")
    start = log.stat().st_size
    check("a silent exit still gets a sentence", bool(_start_failure(log, start)))
    with open(log, "a", encoding="utf-8") as f:
        f.write("INFO booting\nstartup error: no bot token is stored yet.\nRun the setup.\n")
    check("the reason of THIS start is named, on one line",
          _start_failure(log, start) == "no bot token is stored yet. Run the setup.")
    with open(log, "a", encoding="utf-8") as f:
        f.write("Traceback (most recent call last):\nModuleNotFoundError: No module named 'x'\n")
    check("a crash is named by its last line",
          _start_failure(log, log.stat().st_size - 80).startswith("ModuleNotFoundError"))
sys.exit(1 if FAILED else 0)
