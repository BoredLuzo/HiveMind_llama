"""Custom-engine deny-list (Linux audit 2026-12-09).

Stale-port cleanup terminates processes by the executable stems that
``allowed_engine_bin_stems()`` returns. A user profile whose ``server_bin``
points at an interpreter or shell must never add that stem - including
versioned names (``python3.12``, ``node18``) and shells the old fixed set
missed (``dash``, ``fish``, ``ksh``).

Run: python tests/test_custom_engine_denylist.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from backend import custom_engine as CE  # noqa: E402

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {name} {extra}")
    else:
        failed += 1
        print(f"  FAIL {name} {extra}")


DENIED = [
    "python", "python3", "python3.12", "/usr/bin/python3.12", "python3.13t",
    "pythonw", "pythonw.exe", r"C:\Python314\python.exe", "python3.12.exe",
    "pypy3", "node", "node18", "/usr/local/bin/node20", "nodejs", "deno", "bun",
    "bash", "/bin/bash", "sh", "dash", "/usr/bin/fish", "ksh", "ksh93", "zsh",
    "tcsh", "busybox", "cmd.exe", "powershell.exe", "pwsh", "perl5.36", "ruby3.2",
    "php8.3", "env", "sudo", "systemd", "explorer.exe", "lsass.exe",
]
ALLOWED = [
    "llama-server", "/opt/engines/ik_llama-server", r"D:\engines\llama-server.exe",
    "koboldcpp", "vllm-server", "mistralrs-server", "ollama", "pythonista-engine",
    "nodeserver", "bashful-llm",
]

for b in DENIED:
    check(f"denied: {b}", CE._is_denied_bin_stem(b))
for b in ALLOWED:
    check(f"allowed: {b}", not CE._is_denied_bin_stem(b))

with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    user = root / "model_configs" / "user"
    user.mkdir(parents=True)
    profiles = {
        "a.json": "/usr/bin/python3.12",
        "b.json": "/usr/bin/dash",
        "c.json": "node18",
        "d.json": "/opt/engines/ik_llama-server",
        "e.json": "koboldcpp",
    }
    for fname, server_bin in profiles.items():
        (user / fname).write_text(json.dumps({"server_bin": server_bin}), encoding="utf-8")
    stems = CE.allowed_engine_bin_stems(root)
    check("default llama stems kept", {"llama-server", "llama_server"} <= stems)
    check("custom engine stems allowed", {"ik_llama-server", "koboldcpp"} <= stems, str(sorted(stems)))
    check("versioned interpreters/shells never allowed",
          not ({"python3", "python3.12", "dash", "node18"} & stems), str(sorted(stems)))

print()
print(f"SUMMARY custom_engine_denylist: {passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
