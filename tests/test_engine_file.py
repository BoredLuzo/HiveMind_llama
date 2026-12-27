# -*- coding: utf-8 -*-
"""One file in model_configs/user adds an engine, deleting it removes the engine.

Run: python tests/test_engine_file.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import llama_models as lm
from backend.model_ready import model_problem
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
        check("both are ready to load", model_problem("my-voice:custom") is None and model_problem("my-server:custom") is None)
        profiles = {p["name"]: p for p in page.get("/models").json()["profiles"]}
        check("the page knows that it can talk", profiles["my-voice:custom"].get("realtime") is True)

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
    lm.invalidate_caches()
    models_registry.refresh()
    return h.finish("engine_file")


if __name__ == "__main__":
    sys.exit(main())
