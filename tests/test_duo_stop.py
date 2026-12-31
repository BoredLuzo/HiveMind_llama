"""A run in parts that is stopped, or whose first part has red tests: what is
committed, what is left for the next run and what the coder is asked then."""
import asyncio
import copy
import dataclasses
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._duo_engine import MODEL, PORT, _TASK_COMPLETE, _build, _post_bodies, _script, _sse, scripted_engine  # noqa: E402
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


async def _stopped_twice(edited):
    """Four parts, saved and loaded as in a real chat: stopped in the second part, stopped
    again in the third, then finished. With edited, a finished file is changed by hand in between."""
    import re
    import core.duo_runner as DR
    from context import chat, project_state, resume
    from context.chat_util import _make_messages
    from hive_functions import chunking
    from hive_functions.planner import PlannerResult
    tmp = Path(tempfile.mkdtemp(prefix="hm_parts_"))
    r = NS(plans=0, worked=[], asked=[], told=[], end=None)
    chat.init_chat_context(tmp / "sessions")
    resume.init_resume_deps(build_resume_block_fn=chunking.build_resume_block, load_resume_data_fn=chunking.load_resume_data,
                            clear_abort_event_fn=mock.AsyncMock(), is_aborted_fn=lambda *_a: False)

    async def _planner(**_kw):
        r.plans += 1
        return PlannerResult(subtasks=[f"file: {n}.py | touch: {n}" for n in "abcd"], plan_content="", thinking="")

    async def _run(stop_in):
        ctx, now = _build([]), NS(stop=False, wrote=None)
        ctx.chat_id, ctx.workspace, ctx.make_messages, ctx.aborted = "parts", str(tmp), _make_messages, lambda: now.stop
        ctx.duo_config = dataclasses.replace(ctx.duo_config, agentic_mode=True, planner=True, chunking=True)
        r.worked.append([])

        async def _emit(ev):
            r.told.append(str(ev.get("msg") or ""))
            return ""

        def _step():
            """Writes the file of the part it is asked for, then ends the part."""
            text = "\n".join(str(m.get("content")) for m in _post_bodies[-1]["messages"])
            part = re.findall(r"YOUR SUBTASK \(\d+/\d+\):\nfile: (\w)", text)[-1]
            if part == now.wrote:
                now.stop = part == stop_in
                call = _TASK_COMPLETE
            else:
                now.wrote = part
                r.worked[-1].append(part)
                r.asked.append(text)
                call = {"id": f"w{len(_post_bodies)}", "type": "function", "index": 0, "function": {
                    "name": "write_file", "arguments": json.dumps({"path": f"{part}.py", "content": f"print({len(_post_bodies)})\n"})}}
            return _sse({"choices": [{"delta": {"tool_calls": [call]}}]}, {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})

        ctx.emit, _script[:] = _emit, [_step] * 40
        with mock.patch.object(DR, "run_planner", _planner), \
                mock.patch.object(project_state.ProjectStateManager.__init__, "__defaults__", (tmp / "projects",)):
            async for _ in DR.run_code_duo(ctx):
                pass
        _script.clear()
        r.end = ctx.duo_stop_reason

    await _run("b")
    if edited:
        (tmp / "a.py").write_text("print('changed by hand')\n", encoding="utf-8")
    await _run("c")
    await _run(None)
    return r


async def _finalize_push(stop_reason):
    """Call _duo_run_finalize with an already-committed part and inspect commit/push counts."""
    import core.duo.preflight as PRE
    import core.duo_finalize as DF
    from hive_functions.loop_machine import AgentState
    commits, pushes = [], []
    ctx = _build([])
    ctx.chat_id = ""
    ctx.committed = True
    ctx.workspace_commit_allowed = True
    ctx.unverified = "red tests" if stop_reason == "verification_required_after_write" else ""
    ctx.duo_config = dataclasses.replace(ctx.duo_config, git_autocommit=True)
    ctx.exec_ctrl = NS(state=AgentState.CODING, stop_reason=None)
    ctx.aborted = lambda: False
    ctx.vision_cfg = {}
    ctx.t_total = 0.0
    ctx.done_event = lambda *_a, **_kw: {"type": "done"}
    ctx.collect_done_metrics = lambda: {}
    ctx.unregister_abort = lambda *_a: None
    ctx.unregister_step_skip = lambda *_a: None
    ctx.clear_resume_block = lambda *_a: None
    ctx.phase_timer = NS(end=lambda *_a, **_kw: None, ui_summary=lambda: "")
    ps = DF._DuoRunFinalizeState(
        _cs=NS(written_files=["a.py"]),
        _written_files=["a.py"],
        _ws_str=ctx.workspace,
        _graceful_stopped=(stop_reason == "graceful_stop"),
        _loop_detected=(stop_reason == "loop_detected"),
        _tool_round_error=(stop_reason == "tool_round_error"),
    )

    async def _commit(*_a, **_kw):
        commits.append(1)
        return "✅ Committed: [abc]"

    async def _push(ws):
        pushes.append(ws)
        return ""

    with mock.patch.object(PRE, "_auto_commit_chunk", _commit), \
            mock.patch.object(PRE, "_auto_push_after_commit", _push), \
            mock.patch("utils.bg_tasks.spawn", lambda coro: (coro.close() if hasattr(coro, "close") else None)), \
            mock.patch("vram.loader._refresh_judge_keepalive", lambda: None):
        async for _ in DF._duo_run_finalize(ctx, ps):
            pass
    return NS(end=ctx.duo_stop_reason, commits=len(commits), pushes=len(pushes))


async def _new_file_on_finalize(kind):
    """Part 1 checkpoint exists (a.py unchanged), part 2 writes new file b.py, then timeout or loop."""
    import core.duo_finalize as DF
    from context import chat, resume
    from hive_functions import chunking
    from hive_functions.loop_machine import AgentState
    with tempfile.TemporaryDirectory(prefix="hm_newfile_", ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        a_file = tmp / "a.py"
        b_file = tmp / "b.py"
        a_file.write_text("print('a')\n", encoding="utf-8")
        chat.init_chat_context(tmp / "sessions")
        resume.init_resume_deps(
            build_resume_block_fn=chunking.build_resume_block,
            load_resume_data_fn=chunking.load_resume_data,
            clear_abort_event_fn=mock.AsyncMock(),
            is_aborted_fn=lambda *_a: False,
        )
        resume._write_resume_block(
            chat_id="newfile",
            workspace=str(tmp),
            chunks_total=2,
            chunks_done=["file: a.py"],
            chunks_remaining=[{"title": "file: b.py"}],
            written_files=[str(a_file)],
            last_summary="file: a.py",
            plan_msgs=[],
            explore_ctx="a.py explored",
            halt_reason="chunk_checkpoint",
        )
        b_file.write_text("print('b')\n", encoding="utf-8")
        ctx = _build([])
        ctx.chat_id = "newfile"
        ctx.workspace = str(tmp)
        ctx.duo_config = dataclasses.replace(ctx.duo_config, git_autocommit=False)
        ctx.exec_ctrl = NS(state=AgentState.CODING, stop_reason=None)
        ctx.aborted = lambda: False
        ctx.vision_cfg = {}
        ctx.t_total = 0.0
        ctx.done_event = lambda *_a, **_kw: {"type": "done"}
        ctx.collect_done_metrics = lambda: {}
        ctx.unregister_abort = lambda *_a: None
        ctx.unregister_step_skip = lambda *_a: None
        ctx.clear_resume_block = lambda *_a: None
        ctx.phase_timer = NS(end=lambda *_a, **_kw: None, ui_summary=lambda: "")
        ps = DF._DuoRunFinalizeState(
            _cs=NS(written_files=[str(a_file), str(b_file)]),
            _written_files=[str(a_file), str(b_file)],
            _ws_str=str(tmp),
            _explore_ctx="a.py explored",
            _done_tasks=["file: a.py"],
            _di=1,
            _n_items=2,
            _loop_items=[{"title": "file: a.py"}, {"title": "file: b.py"}],
            _duo_timed_out=(kind == "timeout"),
            _loop_detected=(kind == "loop"),
        )
        with mock.patch("utils.bg_tasks.spawn", lambda coro: (coro.close() if hasattr(coro, "close") else None)), \
                mock.patch("vram.loader._refresh_judge_keepalive", lambda: None):
            async for _ in DF._duo_run_finalize(ctx, ps):
                pass
        saved = resume._load_resume_block("newfile")
        files = [Path(f).name for f in saved["resume"]["written_files"]] if saved else []
        return NS(end=ctx.duo_stop_reason, files=files, changed=saved["resume"].get("changed_files") if saved else None)


with scripted_engine():
    _stops = {(when, mode): asyncio.run(_stopped_in_a_part(when, mode == "agentic"))
              for when, mode in (("writing", "agentic"), ("tool", "agentic"), ("tests", "agentic"), ("second", "agentic"),
                                 ("writing", "critic"), ("tool", "critic"), ("review", "critic"), ("tests", "critic"), ("second", "critic"))}
    _repair = asyncio.run(_first_part_repaired())
    _push_runs = [asyncio.run(_pushed(stop)) for stop in (False, True)]
    _fin_pushes = {reason: asyncio.run(_finalize_push(reason)) for reason in (
        "completed", "graceful_stop", "verification_required_after_write", "loop_detected", "tool_round_error")}
    _new_files = {kind: asyncio.run(_new_file_on_finalize(kind)) for kind in ("timeout", "loop")}
    _stopped = asyncio.run(_stop_during_helper())
    _twice = {edited: asyncio.run(_stopped_twice(edited)) for edited in (False, True)}

for (_when, _mode), _r in _stops.items():
    check(f"{_mode}: a part that was stopped ({_when}) is left for the next run, with its files and without a commit",
          _r.right, str({k: v for k, v in vars(_r).items() if k != "blocks"})[:400])
check("a run that committed on the way pushes once at its end, a stopped one does not",
      [(r.pushes, r.committed) for r in _push_runs] == [(1, True), (0, True)], str(_push_runs))
for _reason, _r in _fin_pushes.items():
    _want_push = 1 if _reason == "completed" else 0
    check(f"finalize auto-push on {_reason}: commit stays, push={_want_push}",
          _r.end == _reason and _r.commits == 1 and _r.pushes == _want_push, repr(_r))
for _kind, _r in _new_files.items():
    check(f"finalize keeps new file b.py in resume block on {_kind}",
          _r.files == ["a.py", "b.py"], repr(_r))
check("the repair of the first part sees the file as it is now, not as it was before the run",
      "Tests FAILED" in _repair and "SIZE = 2" in _repair and "SIZE = 1" not in _repair, _repair[-900:])
check("Stop ends the helper too", _stopped.out and _stopped.ended == ["helper"] and _stopped.seconds < 3, repr(_stopped))

for _edited, _r in _twice.items():
    _name = "with a finished file changed by hand" if _edited else "stopped twice"
    check(f"a run in parts, {_name}: one plan, and no finished part is done again",
          (_r.plans, _r.worked, _r.end) == (1, [["a", "b"], ["b", "c"], ["c", "d"]], "completed"), f"{_r.plans} {_r.worked} {_r.end}")
    check(f"... {_name}: the last parts know every finished one",
          all(f"\u2713 file: {n}.py" in _r.asked[-1].partition("Already completed:")[2] for n in "abc")
          and any("Resuming: 2/4" in t for t in _r.told), _r.asked[-1][-700:] + str([t for t in _r.told if t]))
check("the user and the coder hear which file changed in the meantime",
      any("Changed since then: a.py" in t for t in _twice[True].told) and "changed on disk since this run stopped: a.py" in _twice[True].asked[2]
      and not any("hanged since then: a.py" in t for t in _twice[False].told), str([t for t in _twice[True].told if t]))

async def _plan_approval_timeout_denies():
    import core.duo_plan_approval as dpa

    @dataclasses.dataclass
    class _FakePS:
        duo_timed_out: bool = False
        planner_fallback_reason: str = ""
        plan_thinking: str = ""
        plan_result: object = None
        plan_content_txt: str = ""
        denied: bool = False

    ctx = NS(settings={"duo_plan_approval": True}, duo_config=NS(chunking=False),
             run_id="r-to", aborted=lambda: False, clear_step_skip=lambda: None)
    ps = _FakePS()

    async def _timed_out_planner(_ctx, _ps, **_kw):
        _ps.duo_timed_out = True
        if False:
            yield {}

    async for _ in dpa.plan_until_approved(ctx, ps, _timed_out_planner):
        pass
    return ps.duo_timed_out, ps.denied


_to_flag, _to_denied = asyncio.run(_plan_approval_timeout_denies())
_duo_src = (ROOT / "core" / "duo_runner.py").read_text(encoding="utf-8")
check("plan approval stops with timeout (not denied) and does not save resume when planner times out",
      _to_flag is True and _to_denied is False
      and 'if _duo_timed_out and ctx.settings.get("duo_plan_approval")' in _duo_src
      and 'ctx, "timeout"' in _duo_src
      and "resume=False" in _duo_src.split('if _duo_timed_out and ctx.settings.get("duo_plan_approval")')[1][:320])

sys.exit(h.finish("duo_stop"))
