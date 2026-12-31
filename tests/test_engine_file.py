# -*- coding: utf-8 -*-
"""One file in model_configs/user adds an engine, deleting it removes the engine.

Run: python tests/test_engine_file.py
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import llama_models as lm
from backend.custom_engine import allowed_engine_bin_stems
from backend.model_ready import model_problem
from core.talk import add_running_engine, engines, status
from model_configs import models_registry
from routers import models as models_router
from tests._harness import Harness

h = Harness()
check = h.check


ENGINE = """
import json, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
port, name = int(sys.argv[sys.argv.index("--listen") + 1]), sys.argv[1]
ready = time.time() + 1


class Engine(BaseHTTPRequestHandler):
    def answer(self, code, body):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

    def do_GET(self):
        self.answer(200, {"loaded": time.time() > ready} if self.path == "/health" else {"data": [{"id": name}]})

    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if asked.get("model") != name or time.time() < ready:
            return self.answer(404, {"error": "no such model"})
        text = " ".join(sys.argv[1:])
        self.answer(200, b"data: " + json.dumps({"choices": [{"delta": {"content": text}}]}).encode() + b"\\n\\ndata: [DONE]\\n\\n"
                    if asked.get("stream") else {"choices": [{"message": {"content": text}}]})


HTTPServer(("127.0.0.1", port), Engine).serve_forever()
"""


async def with_its_own_command(tmp: Path) -> None:
    """A program that knows none of the arguments HiveMind usually gives, and insists on its model name."""
    from backend.custom_engine import start_custom_engine_process
    from backend.llama_client import LlamaClient, manager
    from backend.llama_slots import ModelSlot
    (tmp / "engine.py").write_text(ENGINE, encoding="utf-8")
    pack = tmp / "my model.pack"
    pack.write_bytes(b"PACK")
    slot, client = ModelSlot(0), LlamaClient()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        slot.port = free.getsockname()[1]
    profile = {"server_bin": sys.executable, "num_ctx": 8192, "server_args": [
        str(tmp / "engine.py"), "org/Model-1", "--pack={model}", "--listen", "{port}", "--window", "{ctx}", "{other}"]}
    try:
        await asyncio.wait_for(start_custom_engine_process(manager, slot, "org/Model-1", pack, 8192, 1, profile), 30)
        with mock.patch.object(manager, "ensure_loaded", mock.AsyncMock(return_value=slot.port)):
            question = [{"role": "user", "content": "hi"}]
            answers = [await asyncio.wait_for(client.chat("org/Model-1", question), 10),
                       "".join([str(t) async for t in client.chat_stream("org/Model-1", question)])]
        expected = f"org/Model-1 --pack={pack} --listen {slot.port} --window 8192 {{other}}"
        check("a program starts with its own command and gets the name it knows", answers == [expected] * 2, str(answers))
    except (RuntimeError, OSError, ValueError) as exc:
        check("a program starts with its own command and gets the name it knows", False, f"{type(exc).__name__} {str(exc)[:300]}")
    finally:
        slot.kill()
        await client.close()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="hm_engine_file_"))
    user, gguf, engine = tmp / "user", tmp / "somewhere" / "voice.gguf", tmp / "engine.exe"
    for folder in (user, gguf.parent, tmp / "models"):
        folder.mkdir()
    gguf.write_bytes(b"GGUF" + b"\0" * (2 * 1024 * 1024))
    engine.write_bytes(b"MZ")
    models_json = tmp / "models.json"
    app = FastAPI()
    app.include_router(models_router.router)
    page = TestClient(app)

    def rescan() -> set[str]:
        return set(page.post("/models/rescan").json()["models"])

    def problems() -> list[str]:
        return page.post("/models/rescan").json()["problems"]

    with mock.patch.object(models_registry, "USER_DIR", user), mock.patch.object(lm, "_MODELS_JSON", models_json), \
            mock.patch.object(lm, "MODELS_DIR", tmp / "models"):
        before = rescan()
        (user / "voice.json").write_text(json.dumps({
            "model": "my-voice:custom", "server_bin": str(engine), "gguf": str(gguf),
            "capabilities": {"realtime": True}}), encoding="utf-8")
        (user / "running.json").write_text(json.dumps({
            "model": "my-server:custom", "external_port": 8099}), encoding="utf-8")
        check("a file adds its engine, with a program or a port",
              rescan() - before == {"my-voice:custom", "my-server:custom"} and problems() == [])
        _compat = tmp / "compat.json"
        _compat.write_text(json.dumps({"model": "compat:custom", "capabilities": []}), encoding="utf-8")
        check("read_file allows empty capabilities=[]",
              models_registry.read_file(_compat)["model"] == "compat:custom")
        check("its model file is found", lm.resolve_model_path("my-voice:custom") == gguf)
        with mock.patch.object(os, "access", lambda path, mode: mode != os.X_OK):
            check("on Linux a program without the right to run is named with the command that helps",
                  "chmod" in str(problems()) and "chmod" in asyncio.run(status({"duplex_model": "my-voice:custom"}))["problem"], str(problems()))
        check("both are ready to load", model_problem("my-voice:custom") is None and model_problem("my-server:custom") is None)
        check("the one that can talk is offered for Duplex", engines() == [{"name": "my-voice:custom", "file": "voice.json"}])

        other = tmp / "other.gguf"
        other.write_bytes(gguf.read_bytes())
        lm.save_model_mapping("another:1b", str(other))
        check("models.json gets only what belongs there",
              json.loads(models_json.read_text("utf-8")) == {"another:1b": str(other)})
        lm.save_model_mapping("my-voice:custom", str(other))
        check("an entry in models.json still wins", lm.resolve_model_path("my-voice:custom") == other)
        models_json.unlink()

        gguf.unlink()
        check("a model file that is gone takes it off the list", "my-voice:custom" not in rescan())
        (user / "typo.json").write_text('{"model": "x:1b", "server_bin": "C:\\engines\\x.exe"}', encoding="utf-8")
        told = problems()
        check("the page is told what is wrong with a file", len(told) == 2 and told[0].startswith("typo.json is not valid JSON")
              and "/" in told[0] and told[1] == f"voice.json: the model file does not exist: {gguf}", str(told))
        for f in user.iterdir():
            f.unlink()
        check("deleting the files removes the engines", rescan() == before)

        def write(name: str, **profile) -> None:
            (user / name).write_text(json.dumps({"external_port": 8099, **profile}), encoding="utf-8")

        can_talk = {"realtime": True}
        write("good.json", model="good:custom", capabilities=can_talk)
        write("org_model.json", model="org/model")
        check("delete_user_profile refuses to delete another model on slug collision",
              models_registry.delete_user_profile("org:model") is False and (user / "org_model.json").is_file())
        (user / "org_model.json").unlink()
        (user / "null_args.json").write_text(json.dumps({"model": "nullargs:1b", "server_args": None}), encoding="utf-8")
        check("read_file accepts server_args: null", models_registry.read_file(user / "null_args.json")["model"] == "nullargs:1b")
        (user / "null_args.json").unlink()
        (user / "zero_port.json").write_text(json.dumps({"model": "zero:1b", "external_port": 0}), encoding="utf-8")
        try:
            models_registry.read_file(user / "zero_port.json")
            _zp_rejected = False
        except ValueError:
            _zp_rejected = True
        check("read_file rejects external_port: 0", _zp_rejected)
        (user / "zero_port.json").unlink()
        (tmp / "install" / "model_configs").mkdir(parents=True)
        shutil.copytree(user, tmp / "install" / "model_configs" / "user")
        user = tmp / "install" / "model_configs" / "user"
        models_registry.USER_DIR = user
        program = tmp / "my_server.exe"
        program.write_bytes(b"MZ")
        (user / "program.json").write_text(json.dumps(
            {"model": "program:custom", "server_bin": str(program), "gguf": str(other)}), encoding="utf-8-sig")
        wrong = {"a list": "[]", "a text": '"x"', "nothing": "null",
                 "capabilities": '{"model": "bad:custom", "external_port": 8098, "capabilities": ["realtime"]}',
                 "command": '{"model": "bad:custom", "external_port": 8098, "server_args": "--port {port}"}',
                 "an empty command": '{"model": "bad:custom", "external_port": 8098, "server_args": []}',
                 "command without the port": '{"model": "bad:custom", "external_port": 8098, "server_args": ["--port", "8080"]}',
                 **{f"port {p}": '{"model": "bad:custom", "external_port": %s}' % p
                    for p in ('"abc"', "[8099]", "true", "80.5", "70000", "-1", '"0"')}}
        for what, content in wrong.items():
            (user / "bad.json").write_text(content, encoding="utf-8")
            answer = page.post("/models/rescan").json()
            told = answer.get("problems") or [""]
            check(f"a file with a wrong value is named and left out: {what}",
                  answer["ok"] and len(told) == 1 and told[0].startswith("bad.json: ") and "bad:custom" not in answer["models"]
                  and engines() == [{"name": "good:custom", "file": "good.json"}], str(answer))
            check("and the engines of the other files are still known by their program",
                  "my_server" in allowed_engine_bin_stems(tmp / "install"))
        (user / "bad.json").write_text(wrong["capabilities"], encoding="utf-8")
        refused = page.put("/models/profile/bad:custom", json={"num_ctx": 4096})
        check("saving over it is refused, its content stays", refused.status_code == 400 and "capabilities" in refused.json()["error"]
              and (user / "bad.json").read_text("utf-8") == wrong["capabilities"], refused.text)
        (user / "bad.json").unlink()
        for content in ('{"server_bin": "C:\\engines\\x.exe"}', "[]", '{"model": "other:custom", "external_port": 1}'):
            (user / "mine_custom.json").write_text(content, encoding="utf-8")
            answers = [page.put("/models/profile/mine:custom", json={"num_ctx": 4096}).status_code]
            try:
                answers.append(add_running_engine("mine", 8099))
            except ValueError as exc:
                answers.append("mine_custom.json" in str(exc))
            check(f"a file that is something else is never written over: {content[:12]}",
                  answers == [400, True] and (user / "mine_custom.json").read_text("utf-8") == content, str(answers))
        (user / "mine_custom.json").unlink()

        (user / "good.json").write_text(json.dumps(
            {"model": "good:custom", "external_port": 8099, "capabilities": can_talk}), encoding="utf-8-sig")
        check("a file with a byte order mark works", problems() == [] and len(engines()) == 1)
        saved = page.put("/models/profile/good:custom", json={"num_ctx": 4096})
        check("and can be saved", saved.json().get("profile", {}).get("external_port") == 8099, saved.text)
        write("twin.json", model="Good:custom")
        check("two files for one model are named", problems() == [
            "twin.json: good.json is for Good:custom too. Keep one of the two files."], str(problems()))
        for key, value in (("server_args", ["{port}"]), ("server_bin", "C:/x.exe")):
            answer = page.put("/models/profile/good:custom", json={key: value})
            check(f"the page cannot set what is started: {key}", answer.status_code == 400, answer.text)
        (user / "running2.json").write_text(json.dumps({"model": "org/Model-1", "external_port": 8097}), encoding="utf-8")
        check("the name may be any name the engine knows", "org/Model-1" in rescan())
        route = "/models/profile/org/Model-1"
        saved = page.put(route, json={"num_ctx": 4096}).json()
        check("and Model Profiles can open, save and delete it", saved.get("file") == "running2.json"
              and page.get(route).json().get("profile", {}).get("num_ctx") == 4096
              and page.delete(route).json().get("deleted") and not (user / "running2.json").exists(), str(saved))
        check("a name is no path", [page.put(f"/models/profile/{name}", json={"num_ctx": 4096}).status_code
                                    for name in ("%2Fetc%2Fx", "a%2F..%2Fb", "a%5Cb")] == [400] * 3)
        # Deleting a broken user file succeeds; deleting under a slug held by another valid model does not.
        (user / "broken_custom.json").write_text("{bad json", encoding="utf-8")
        check("broken user profile file can be deleted to reset",
              models_registry.delete_user_profile("broken:custom") is True
              and not (user / "broken_custom.json").exists())
        (user / "clash_custom.json").write_text(json.dumps({"model": "other:custom", "external_port": 8098}), encoding="utf-8")
        check("valid profile of another model sharing slug is not deleted",
              models_registry.delete_user_profile("clash:custom") is False
              and (user / "clash_custom.json").exists())
        (user / "clash_custom.json").unlink()
        (user / "twin.json").unlink(missing_ok=True)
        (user / "inkling-2-mini-mix12g_custom.json").write_text(
            json.dumps({"model": "inkling-2-mini-mix12g:custom", "server_bin": str(program)}),
            encoding="utf-8",
        )
        check("dormant server_bin override without gguf or installed GGUF does not raise rescan error",
              "inkling-2-mini-mix12g:custom" not in rescan() and problems() == [],
              str(problems()))
        (user / "inkling-2-mini-mix12g_custom.json").unlink()
    asyncio.run(with_its_own_command(tmp))
    lm.invalidate_caches()
    models_registry.refresh()
    return h.finish("engine_file")


if __name__ == "__main__":
    sys.exit(main())
