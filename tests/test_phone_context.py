"""The context /setup shows on the phone is the one a Code run uses.

The whole way without a model: the typed message, the request the gateway
sends, the server and the run, up to the context the coder asks for.
"""
from __future__ import annotations

import asyncio
import copy
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
_TMP = tempfile.TemporaryDirectory(prefix="hm_phone_ctx_", ignore_cleanup_errors=True)
os.environ["HIVEMIND_SESSIONS_DIR"] = _TMP.name
os.environ["HIVEMIND_NO_NOTIFY"] = "1"

import settings as st  # noqa: E402

st.SETTINGS_FILE = Path(_TMP.name) / "settings.json"
st.PRESETS_FILE = Path(_TMP.name) / "presets.json"

import server as srv  # noqa: E402
from hive_functions.num_ctx_config import resolve_ctx  # noqa: E402
from hivemind_gateway.bridge_commands import _ctx_label  # noqa: E402
from tests._gateway_phone import Engine, Phone  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness()
check = h.check


async def contexts(body: dict, saved: dict) -> list[int]:
    """What coder, planner and critic get in a run started with this request."""
    used: list[int] = []

    async def _runner(ctx):
        used.extend(resolve_ctx(ctx.settings.get("duo_coder_ctx_agentic"), "m-a", role)
                    for role in ("agentic", "planner", "critic"))
        yield await ctx.emit(ctx.done_event(0.1, "completed"))

    class _Req:
        async def json(self):
            return {"q": "go", "chat_id": "", "workspace": _TMP.name, **body}

    with mock.patch.dict(srv.settings, saved), \
            mock.patch("core.chat_run.run_stream_orchestrated", new=_runner), \
            mock.patch("utils.workspace_resolve.save_last_workspace"):
        async for _ in (await srv.stream(_Req())).body_iterator:
            pass
    return used


async def main():
    for where, own, kept in (("nowhere", {}, 70000),
                             ("on the agent card", {"roles": {"duo_coder": 32768}}, 32768),
                             ("for the model", {"models": {"m-a": 32768}}, 32768)):
        own["roles"] = {**own.get("roles", {}), "duo_critic": 8192}
        saved = {"duo_coder_ctx_agentic": 70000, "ctx_overrides": own}
        before = copy.deepcopy(saved)
        for typed, expected in (("", kept), ("/ctx 60000", 60000)):
            eng = Engine()
            eng.conf = {**saved, "agents": {"duo_coder": {"model": "m-a"}}}
            phone = Phone(eng, mode="agentic")
            if typed:
                await phone.text(typed)
            await phone.text("/setup")
            card = next(row for row in phone.tg.sent[-1]["text"].splitlines() if row.startswith("Coder"))
            await phone.text("go")
            await phone.idle()
            sent = eng.runs[-1]
            used = await contexts({"mode": sent["mode"], **sent["overrides"]}, saved)
            check(f"own context {where}, {typed or 'no /ctx'}: card and run agree, the critic keeps its own",
                  f"· {_ctx_label(expected)} context" in card and used == [expected, expected, 8192]
                  and saved == before, f" ({card} / {used})")

    used = await contexts({"mode": "code_duo", "duo_agentic_mode": True, "duo_coder_ctx_agentic": 60000},
                          {"ctx_overrides": {"roles": {"duo_coder": 32768}}})
    check("the page sends its field with every run, there the agent card counts", used[0] == 32768, f" ({used})")


asyncio.run(main())
_TMP.cleanup()
sys.exit(h.finish("phone_context"))
