# -*- coding: utf-8 -*-
"""The coder may read a file whenever its content is not in front of it: in a
new part of the run, in a new run of the same chat, after a compression."""
import asyncio
import logging
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.setdefault("HIVEMIND_SESSIONS_DIR", tempfile.mkdtemp(prefix="hm_read_again_"))
logging.disable(logging.CRITICAL)

import backend.llama_server_manager as LSM  # noqa: E402
import core.duo_dtool_setup as DS  # noqa: E402
import tools.runner as R  # noqa: E402
from core.duo_compress_cycle import _duo_compress_cycle, _DuoCompressCycleState  # noqa: E402
from hive_functions.memory import ToolContextLRU  # noqa: E402
from tests._harness import Harness  # noqa: E402
from utils.token import estimate_ctx_tokens  # noqa: E402

h = Harness(style="plain")
check = h.check
ws = Path(tempfile.mkdtemp(prefix="hm_read_again_ws_"))
(ws / "beta.py").write_text("def beta():\n    return 'BETA_BODY'\n", encoding="utf-8")


def context(task):
    async def emit(ev):
        return ev
    return NS(emit=emit, user_input=task, run_id="r1", chat_id="c1", use_learned=False, owner_steers=[],
              duo_config=NS(until_finished=False, pass_explore_files="all", important_task=False, chunking=False),
              pipeline=NS(agents={"duo_coder": NS(max_tokens=2048)}), exec_ctrl=NS(sync_tool_rounds=lambda n: None),
              settings={"duo_pin_static_map": True, "duo_compress_tail_tool_max_chars": 8000, "duo_compress_mode": "auto"})


async def start(task, part=0, small_files=(), chat=None):
    """The messages a part of a run starts with."""
    ps = DS._DuoDtoolSetupState(
        _di=part, _coder_caps=NS(explore_inject=2000, goal_pin=800), _is_first_outer_round=True, _ws_str=str(ws),
        _coder_msgs=[{"role": "system", "content": "sys"}, {"role": "user", "content": task}],
        carry={"coder_mdl": "m", "_duo_coder_sys": "sys", "_duo_coder_tok": 2048, "_duo_runtime_profile": "default",
               "_coder_ctx_eff": 32768, "_coder_map_budget": 1000})
    given = "\n".join((ws / f).read_text("utf-8") for f in small_files)
    with mock.patch.object(DS, "_build_preseed_context", return_value=(given, list(small_files))), \
            mock.patch.object(DS, "_build_deep_retrieval_context", return_value=("", [])), \
            mock.patch("context.chat._load_chat_context", return_value=chat or {}), \
            mock.patch.object(DS, "_load_chat_context", return_value=chat or {}, create=True):
        async for _ in DS._duo_dtool_setup(context(task), ps):
            pass
    return ps._dtool_msgs


async def read(path="beta.py"):
    return await R._run_inline_tool("read_file", {"path": path}, str(ws), workspace_dir=str(ws), tool_mode="duo_core")


async def compress(msgs):
    tokens = int(estimate_ctx_tokens(msgs))
    ps = _DuoCompressCycleState(
        _call_sigs=[], _coder_est_at_real=[tokens], _coder_real_prompt_tokens=[tokens], _coder_real_at_msgs_len=[len(msgs)],
        _comp_llm_cfg="", _comp_llm_timeout_s=30, _compress_local_only=True, _compress_threshold=2000, _di=0, _done_tasks=[],
        _dport=8101, _dtc=None, _dtool_ctx=32768, _dtool_sys_eff="SYS", _explore_ctx="", _goal_pin_msg=None,
        _guard_decision=NS(reason="threshold"), _guard_tokens=float(tokens), _last_test_status="", _lifetime_tool_rounds=30,
        _max_tool_rounds=64, _n_items=1, _partial_compression=False, _plan_result=None, _plan_tracker=None,
        _seen_explore_paths=set(), _subtasks=[], _tool_ctx_lru=ToolContextLRU(), _written_files=[], _ws_str=str(ws),
        _MAX_COMPRESSIONS=80, _compress_fail_streak=0, _ctx_compressions=0, _ctx_critical_warned=False, _ctx_full_skips=0,
        _ctx_pressure_warned=False, _dtool_msgs=list(msgs), _est_tokens=tokens, _explore_only_rounds=0,
        _force_compress_next=False, _llm_compress_fails=0, _loop_detected=False, _partial_escalated=False,
        _rule_compress_fails=0, _rule_compress_used=False, _total_tool_rounds=30, carry={"exec_mdl": "m"})
    with mock.patch.object(LSM.manager, "get_slot_by_port", lambda _p: NS(n_parallel=1)):
        async for _ in _duo_compress_cycle(context("t"), ps):
            pass
    return ps._dtool_msgs


def told(msgs):
    return "\n".join(str(m.get("content")) for m in msgs)


def work(n):
    """n rounds in which other files were read."""
    out = []
    for i in range(n):
        out += [{"role": "assistant", "content": f"step {i}", "tool_calls": [{"id": f"t{i}", "type": "function", "function": {
                    "name": "read_file", "arguments": f'{{"path": "m{i}.py"}}'}}]},
                {"role": "tool", "name": "read_file", "tool_call_id": f"t{i}", "content": f"[m{i}.py]\n" + "x = compute(a, b)\n" * 330}]
    return out


async def parts():
    R.init_run_file_tracking("run-parts")
    await start("part one")
    first, again = await read(), await read()
    check("a file that stands in the conversation is not read twice",
          "BETA_BODY" in first and again.startswith("[SKIP"), again[:80])
    msgs = await start("part two: change beta.py", part=1)
    got = await read()
    check("the next part starts with a new conversation and may read it",
          "BETA_BODY" not in told(msgs) and "BETA_BODY" in got, got[:120])


async def next_run():
    import hashlib
    R.init_run_file_tracking("run-again")
    old = {"task_sig": hashlib.md5(b"go on").hexdigest()[:8], "files_read_in_run": ["beta.py"], "touched_paths": ["beta.py"]}
    await start("go on", chat=old)
    got = await read()
    check("the same prompt once more: a file of the last run can be read", "BETA_BODY" in got, got[:120])


async def after_compression():
    R.init_run_file_tracking("run-long")
    msgs = await start("long task", small_files=["beta.py"])
    held = await read()
    check("a small file that came with the start is not read again",
          "BETA_BODY" in told(msgs) and held.startswith("[SKIP"), held[:80])
    msgs = await compress(msgs + work(14))
    got = await read()
    check("after the compression took it out it can be read",
          "BETA_BODY" not in told(msgs) and "BETA_BODY" in got, f"{len(msgs)} messages, {got[:120]}")


async def kept_tail():
    R.init_run_file_tracking("run-tail")
    msgs = await start("long task")
    msgs += work(14)
    msgs += [{"role": "assistant", "content": "", "tool_calls": [{"id": "last", "type": "function", "function": {
                "name": "read_file", "arguments": '{"path": "beta.py"}'}}]},
             {"role": "tool", "name": "read_file", "tool_call_id": "last", "content": await read()}]
    msgs = await compress(msgs)
    again = await read()
    check("what was read last and is still there is not read twice",
          "BETA_BODY" in told(msgs) and again.startswith("[SKIP"), again[:80])


for part in (parts, next_run, after_compression, kept_tail):
    asyncio.run(part())
sys.exit(h.finish("read_again"))
