"""A run in parts that is stopped, or whose first part has red tests: what is
committed, what is left for the next run and what the coder is asked then."""
import asyncio
import copy
import dataclasses
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._duo_engine import MODEL, PORT, _build, _post_bodies, _script, _sse, scripted_engine  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check


async def _stopped_in_a_part(when, agentic=True):
    """Two parts with automatic commits; the user presses Stop in the first one, while the coder
    writes, a tool works, the reviewer reads or the tests of the part run, or in the second one."""
    import core.duo.preflight as PRE
    import core.duo_runner as DR
    from context import resume
    from hive_functions.planner import PlannerResult
    r = NS(commits=[], blocks=[], stopped=False, end=None, second=False)
    resume.init_resume_deps(build_resume_block_fn=lambda *_a, **_k: "", clear_abort_event_fn=mock.AsyncMock(), is_aborted_fn=lambda *_a: False,
                            load_resume_data_fn=lambda *_a: r.blocks[-1] if r.blocks else None)  # as the end of the run asks
    ctx = _build([])
    ctx.chat_id, ctx.workspace_commit_allowed = "stop-e2e", True
    ctx.aborted = lambda: r.stopped
    ctx.duo_config = dataclasses.replace(ctx.duo_config, agentic_mode=agentic, planner=True, chunking=True,
                                         git_autocommit=True, test_feedback_chunk=when == "tests")
    parts = ["file: a.py | touch: a", "file: b.py | touch: b"]

    async def _planner(**_kw):
        return PlannerResult(subtasks=list(parts), plan_content="", thinking="")

    async def _commit(_task, part, *_a, **_kw):
        r.commits.append(part)
        return ""

    async def _slow():
        yield _sse({"choices": [{"delta": {"content": "Now I write"}}]}).replace(b"data: [DONE]", b"")
        r.stopped = True
        await asyncio.sleep(8)

    async def _emit(ev):
        if when in ("tool", "second") and ev.get("type") == "tool_call" and "run_bash" in str(ev):
            r.stopped = when == "tool" or "b.py" in str(ev)
        if when == "second" and "Chunk 2/2" in str(ev.get("content")) and not r.second:
            r.second = True
            _script[:] = [("", ("write_file", {"path": "b.py", "content": "print('b')\n"})), ("", ("run_bash", {"cmd": "python b.py"}))]
        if ev.get("type") == "done":
            r.end = ev.get("stop_reason")
        return ""

    async def _tests(*_a, **_kw):
        r.stopped = True
        return NS(events=[], action=None, is_clean=False)

    def _keep(**kw):
        r.blocks.append(copy.deepcopy(kw))

    async def _review(*_a, **_kw):
        r.stopped = when == "review"
        return NS(message={"content": '{"approved": true, "issues": [], "verdict": "ok"}'}, usage=None, status_code=200, raw={})

    ctx.emit = _emit
    lines = 1 if agentic else 80  # a short part needs no reviewer
    write = ("", ("write_file", {"path": "a.py", "content": "print('a')\n" * lines}))
    check_it = ("", ("run_bash", {"cmd": "python a.py"}))
    _script[:] = ([write, _slow] if when == "writing" else [write, check_it]) + [("", True)] * 6
    with mock.patch.object(DR, "run_planner", _planner), mock.patch.object(DR, "_auto_commit_chunk", _commit), \
            mock.patch.object(PRE, "_auto_commit_chunk", _commit), mock.patch.object(DR, "_run_auto_test_gate", _tests), \
            mock.patch("core.llm_transport.post_chat_json", _review), \
            mock.patch.object(resume, "_write_resume_block", _keep), mock.patch.object(PRE, "_write_resume_block", _keep):
        async for _ in DR.run_code_duo(ctx):
            pass
    _script.clear()
    last = r.blocks[-1] if r.blocks else {"chunks_remaining": [], "chunks_done": [], "written_files": []}
    r.left, r.done = [p["title"] for p in last["chunks_remaining"]], last["chunks_done"]
    r.files = [Path(f).name for f in last["written_files"]]
    done = parts[:1] if when == "second" else []
    r.right = (r.stopped and r.end == "aborted" and r.commits == done and r.left == parts[len(done):] and r.done == done
               and r.files == ["a.py", "b.py"][:1 + len(done)])
    return r


async def _pushed(stop):
    """A run whose work is committed with its part, so that the commit at the end finds nothing left."""
    import core.duo.preflight as PRE
    import core.duo_runner as DR
    ctx, pushes, left = _build([]), [], ["\u2705 Committed: [abc]"]
    ctx.workspace_commit_allowed = True
    ctx.duo_config = dataclasses.replace(ctx.duo_config, git_autocommit=True)
    ctx.aborted = lambda: stop and not left

    async def _commit(*_a, **_kw):
        return left.pop() if left else ""

    async def _push(ws):
        pushes.append(ws)
        return ""

    _script[:] = [("", ("write_file", {"path": "a.py", "content": "print('a')\n"})), ("", ("run_bash", {"cmd": "python a.py"}))] + [("", True)] * 6
    with mock.patch.object(DR, "_auto_commit_chunk", _commit), mock.patch.object(PRE, "_auto_commit_chunk", _commit), \
            mock.patch.object(PRE, "_auto_push_after_commit", _push):
        async for _ in DR.run_code_duo(ctx):
            pass
    _script.clear()
    return NS(pushes=len(pushes), committed=not left, end=ctx.duo_stop_reason)


async def _first_part_repaired():
    """The tests of the first part are red. The request the repair starts with."""
    import core.duo_runner as DR
    from context.chat_util import _make_messages
    from hive_functions.chunking import ChunkAction
    from hive_functions.planner import PlannerResult
    r = NS(stopped=False, posts=0)
    ctx = _build([])
    ws = Path(ctx.workspace)
    (ws / "a.py").write_text("SIZE = 1\n", "utf-8")
    ctx.make_messages, ctx.aborted = _make_messages, lambda: r.stopped
    ctx.duo_config = dataclasses.replace(ctx.duo_config, agentic_mode=True, planner=True, chunking=True, test_feedback_chunk=True)
    setup = DR._duo_dtool_setup

    async def _explored(ctx, ps):  # as after a pre-explore that read a.py
        ps._explore_ctx = "a.py holds the size"
        ps._pre_explore_msgs = [
            {"role": "system", "content": "s"}, {"role": "user", "content": "u"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.py"}'}}]},
            {"role": "tool", "tool_call_id": "1", "name": "read_file", "content": "1: SIZE = 1"}]
        async for ev in setup(ctx, ps):
            yield ev

    async def _planner(**_kw):
        return PlannerResult(subtasks=["file: a.py | touch: a", "file: b.py | touch: b"], plan_content="", thinking="")

    async def _red(cs, *, subtask, **_kw):
        r.stopped, r.posts = bool(r.posts), r.posts or len(_post_bodies)
        cs.done_tasks[:] = []
        cs.fix_override = "Tests FAILED: the size is wrong"
        return NS(events=[], action=ChunkAction.CONTINUE, is_clean=False)

    _script[:] = [("", ("write_file", {"path": "a.py", "content": "SIZE = 2\n"}))] + [("", True)] * 12
    with mock.patch.object(DR, "run_planner", _planner), mock.patch.object(DR, "_run_auto_test_gate", _red), \
            mock.patch.object(DR, "_duo_dtool_setup", _explored):
        async for _ in DR.run_code_duo(ctx):
            pass
    _script.clear()
    return "\n".join(str(m.get("content")) for m in _post_bodies[r.posts]["messages"] if m["role"] != "system")


async def _stop_during_helper():
    """The coder hands a stuck edit to the helper; the user presses Stop meanwhile."""
    import time
    import core.duo_runner as DR
    ctx, ended = _build([]), []
    (Path(ctx.workspace) / "hello.py").write_text("x = 1\n", encoding="utf-8")

    async def _helper(**_kw):
        try:
            await asyncio.sleep(30)
        finally:
            ended.append("helper")

    t0 = time.monotonic()
    ctx.aborted = lambda: time.monotonic() - t0 > 0.3
    ps = DR._DuoWedgeHandoffState()
    with mock.patch.object(DR, "_wedge_run_fix_agent", _helper):
        async def _go():
            async for _ in DR._duo_wedge_handoff(
                    ctx, {}, ps, _exec_result=NS(wedge_file="hello.py"), exec_mdl=MODEL, _ws_str=ctx.workspace, _di=0, _n_items=1,
                    _subtask="", _dtool_ctx=8192, _dtool_msgs=[], _wedge_state=DR._wedge_new_state(4), _wedge_handoffs_used=[0],
                    _cached_coder_port=PORT):
                pass
        try:
            await asyncio.wait_for(_go(), timeout=6)
        except TimeoutError:
            return NS(seconds=99, ended=ended, out=False)
    return NS(seconds=time.monotonic() - t0, ended=ended, out=ps.break_out)


with scripted_engine():
    _stops = {(when, mode): asyncio.run(_stopped_in_a_part(when, mode == "agentic"))
              for when, mode in (("writing", "agentic"), ("tool", "agentic"), ("tests", "agentic"), ("second", "agentic"),
                                 ("writing", "critic"), ("tool", "critic"), ("review", "critic"), ("tests", "critic"), ("second", "critic"))}
    _repair = asyncio.run(_first_part_repaired())
    _push_runs = [asyncio.run(_pushed(stop)) for stop in (False, True)]
    _stopped = asyncio.run(_stop_during_helper())

for (_when, _mode), _r in _stops.items():
    check(f"{_mode}: a part that was stopped ({_when}) is left for the next run, with its files and without a commit",
          _r.right, str({k: v for k, v in vars(_r).items() if k != "blocks"})[:400])
check("a run that committed on the way pushes once at its end, a stopped one does not",
      [(r.pushes, r.committed) for r in _push_runs] == [(1, True), (0, True)], str(_push_runs))
check("the repair of the first part sees the file as it is now, not as it was before the run",
      "Tests FAILED" in _repair and "SIZE = 2" in _repair and "SIZE = 1" not in _repair, _repair[-900:])
check("Stop ends the helper too", _stopped.out and _stopped.ended == ["helper"] and _stopped.seconds < 3, repr(_stopped))

sys.exit(h.finish("duo_stop"))
