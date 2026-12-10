#!/usr/bin/env python3
"""Does the installed llama.cpp support every installed model? Offer an update if not.

Runs after a HiveMind update and after a model download, on Windows and Linux.
It only asks when there is something to fix and somebody to answer. Its exit
code is always 0: a failed check must never fail the update or the download.

    python deploy/check_engine.py            check, ask if an update is needed
    python deploy/check_engine.py --dry-run  check only, never ask
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def find_problems() -> tuple[str, list[str], int]:
    """(llama.cpp name or "", models it does not support, installed models)."""
    from backend.custom_engine import custom_engine_profile
    from backend.llama_models import list_available_models, resolve_model_path
    from backend.model_ready import engine_label, engine_missing_problem, engine_too_old
    if engine_missing_problem():
        return "", [], 0
    by_file: dict[str, str] = {}
    for name in list_available_models():
        engine = custom_engine_profile(name)
        path = resolve_model_path(name, quiet=True)
        if path and not engine.get("server_bin") and not engine.get("external_port"):
            by_file.setdefault(str(path), name)
    return engine_label(), [n for p, n in by_file.items() if engine_too_old(p)], len(by_file)


def can_ask(argv: list[str]) -> bool:
    return ("--dry-run" not in argv and sys.stdin is not None and sys.stdin.isatty()
            and not os.environ.get("HIVEMIND_LLAMA_BIN", "").strip())


def run_update() -> bool:
    cmd = (["cmd", "/d", "/c", str(ROOT / "update_llama.bat")] if os.name == "nt"
           else ["bash", str(ROOT / "update_llama.sh")])
    return subprocess.run(cmd, cwd=ROOT, check=False).returncode == 0


def main(argv: list[str]) -> int:
    script = "update_llama.bat" if os.name == "nt" else "./update_llama.sh"
    engine, unsupported, total = find_problems()
    if engine and not unsupported:
        print(f"  [ok] {engine} supports all {total} installed models." if total
              else f"  [ok] {engine} is installed.")
        return 0
    if engine:
        print(f"  [!] Your {engine} is too old for: {', '.join(unsupported)}")
    else:
        print("  [!] llama.cpp is not installed. Models cannot start without it.")
    if "--after-update" in argv:
        print("      The newest llama.cpp does not support this yet. Use another model for now"
              f" and run {script} again in a few days.")
        return 0
    if not can_ask(argv):
        own = os.environ.get("HIVEMIND_LLAMA_BIN", "").strip()
        print("      HIVEMIND_LLAMA_BIN points to your own llama.cpp, please update that one."
              if own else f"      Close HiveMind and run {script}")
        return 0
    if input("      Update llama.cpp now? [Y/N] ").strip().lower() not in ("y", "yes"):
        print(f"      Skipped. Run {script} when you are ready.")
        return 0
    if run_update():
        # A new process: this one has already chosen the old llama.cpp.
        subprocess.run([sys.executable, str(Path(__file__).resolve()), "--after-update"],
                       cwd=ROOT, check=False)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (Exception, KeyboardInterrupt) as exc:
        print(f"  [info] llama.cpp check skipped ({type(exc).__name__}: {exc})")
        sys.exit(0)
