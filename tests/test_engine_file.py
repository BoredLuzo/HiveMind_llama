# -*- coding: utf-8 -*-
"""One file in model_configs/user adds an engine, deleting it removes the engine.

Run: python tests/test_engine_file.py
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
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
    lm.invalidate_caches()
    models_registry.refresh()
    return h.finish("engine_file")


if __name__ == "__main__":
    sys.exit(main())
