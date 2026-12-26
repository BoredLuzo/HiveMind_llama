# -*- coding: utf-8 -*-
"""A damaged or locked state file is never replaced by an empty one.

Presets, memories, project notes, the soul and the model registry were read as
"empty" after any error, and the next save wiped the real content.
"""
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import settings as ST  # noqa: E402
from backend import llama_models as LM  # noqa: E402
from hive_functions import soul_engine as SOUL  # noqa: E402
from hive_functions.memory import Memory  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(style="plain")
check = h.check
tmp = Path(tempfile.mkdtemp(prefix="hm_state_"))


def _presets(p):
    with mock.patch.object(ST, "PRESETS_FILE", p):
        data = ST.load_presets()
        data["new"] = {}
        ST.save_presets(data)


def _memory(p):
    Memory(p).remember("new", "x")


def _notes(p):
    m = Memory(p.parent.parent / "memory.json")
    m._insights.append({"text": "new"})
    m._persist_insights()


def _soul(p):
    with mock.patch.object(SOUL, "_soul_path", lambda _b: p):
        SOUL.save_soul(tmp, SOUL.load_soul(tmp))


def _models(p):
    with mock.patch.object(LM, "_MODELS_JSON", p):
        LM.invalidate_caches()
        LM.save_model_mapping("new:1b", "C:/m/new.gguf")
    LM.invalidate_caches()


CASES = {
    "presets": ("presets.json", _presets, {"old": {"a": 1}}),
    "memories": ("memory.json", _memory, {"memories": {"old": {"value": "v", "saved_at": ""}}}),
    "project notes": ("learning_logs/memories_db.json", _notes, [{"text": "old", "workspace": "w"}]),
    "soul": ("soul.json", _soul, {"evolution_count": 7, "old": 1}),
    "models": ("models.json", _models, {"old:1b": "C:/m/old.gguf"}),
}
for name, (rel, save, good) in CASES.items():
    p = tmp / name.replace(" ", "_") / rel
    p.parent.mkdir(parents=True, exist_ok=True)

    p.write_bytes(b"\xef\xbb\xbf" + json.dumps(good).encode())
    save(p)
    check(f"{name}: a file saved by a Windows editor (BOM) keeps its content", "old" in p.read_text(encoding="utf-8"))

    broken = json.dumps(good)[:-1].encode()
    p.write_bytes(broken)
    save(p)
    copies = list(p.parent.glob(p.name + ".corrupt-*"))
    check(f"{name}: a damaged file survives as a copy", [c.read_bytes() for c in copies] == [broken], str(copies))

    p.write_text(json.dumps(good), encoding="utf-8")

    def _in_use(real, _p=p):
        def read(self, *a, **kw):
            if self == _p:
                raise PermissionError("in use")
            return real(self, *a, **kw)
        return read

    with mock.patch.object(Path, "read_bytes", _in_use(Path.read_bytes)), \
            mock.patch.object(Path, "read_text", _in_use(Path.read_text)), mock.patch("time.sleep"):
        try:
            save(p)
        except OSError:
            pass
    check(f"{name}: a locked file is not overwritten", "old" in p.read_text(encoding="utf-8"), p.read_text(encoding="utf-8")[:120])

# the settings the server starts with
f = tmp / "settings.json"
f.write_text(json.dumps({"git_username": "someone"}), encoding="utf-8")
real_text, left = Path.read_text, [0]


def _locked(self, *a, **kw):
    if self == f and left[0] > 0:
        left[0] -= 1
        raise PermissionError("in use")
    return real_text(self, *a, **kw)


with mock.patch.object(ST, "SETTINGS_FILE", f), mock.patch.object(Path, "read_text", _locked), \
        mock.patch.object(ST, "_load_cache_data", None), mock.patch.object(ST, "_load_cache_key", None):
    left[0] = 9
    check("start: a short lock is waited out", ST.load_settings_at_start(wait_s=30)["git_username"] == "someone")
    left[0] = 10**9
    try:
        ST.load_settings_at_start(wait_s=0.1)
        out = "started with the defaults"
    except SystemExit as e:
        out = str(e)
    check("start: a lasting lock stops with a clear message", "locked by another program" in out, out)
    left[0] = 0
    f.write_text("{broken", encoding="utf-8")
    check("start: a damaged file still starts", isinstance(ST.load_settings_at_start(), dict))

sys.exit(h.finish("damaged_state_files"))
