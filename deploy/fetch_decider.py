#!/usr/bin/env python3
r"""Fetches the optional decider model (GLiNER2.5-Decide) into the models folder.

The encoder is **optional**: without it the LLM judge decides (as before).
The release ZIP contains no weights (it stays ~1.4 MB) - this script fetches
the checkpoint once, after that the decider runs offline.

Usage:
    python deploy/fetch_decider.py                # fetches fastino/GLiNER2.5-Decide
    python deploy/fetch_decider.py --dry-run      # only shows what would happen
    python deploy/fetch_decider.py --model fastino/GLiNER2.5-multi-Decide

Auto mode uses the default model by itself after the next start. Another
--model or --dir has to be named in the settings as routing_decider_model.

The Python dependency (gliner2 + torch, ~2.5 GB) is NOT part of the normal
installation and is installed via uv:
  uv pip install --python .venv\Scripts\python.exe -r requirements-decider.txt
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    _reconf = getattr(_s, "reconfigure", None)
    if callable(_reconf):
        try:
            _reconf(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass

ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "models" / "decider"
DEFAULT_MODEL = "fastino/GLiNER2.5-Decide"


def _hf_cli() -> list[str] | None:
    """Prefers the active venv's hf CLI, then PATH, uvx / uv tool run, huggingface-cli."""
    _exe_dir = Path(sys.executable).parent
    for _name in (("hf.exe", "huggingface-cli.exe") if os.name == "nt" else ("hf", "huggingface-cli")):
        _cand = _exe_dir / _name
        if _cand.is_file():
            return [str(_cand)]
    for candidate in (["hf"], ["uvx", "--from", "huggingface_hub", "hf"],
                      ["huggingface-cli"]):
        exe = shutil.which(candidate[0])
        if exe:
            return [exe] + candidate[1:]
    # Probe well-known user uv/uvx install locations when PATH was not reloaded.
    user_dirs: list[Path] = []
    try:
        user_dirs.append(Path.home() / ".local" / "bin")
    except RuntimeError:
        pass
    if os.name == "nt":
        if os.environ.get("USERPROFILE"):
            user_dirs.append(Path(os.environ["USERPROFILE"]) / ".local" / "bin")
        if os.environ.get("LOCALAPPDATA"):
            user_dirs.append(Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "WinGet" / "Links")
    else:
        try:
            user_dirs.append(Path.home() / ".cargo" / "bin")
        except RuntimeError:
            pass
        user_dirs.extend([Path("/usr/local/bin"), Path("/usr/bin")])
    seen: set[Path] = set()
    for d in user_dirs:
        if d in seen or not d.is_dir():
            continue
        seen.add(d)
        uvx = d / ("uvx.exe" if os.name == "nt" else "uvx")
        if uvx.is_file():
            return [str(uvx), "--from", "huggingface_hub", "hf"]
        uv = d / ("uv.exe" if os.name == "nt" else "uv")
        if uv.is_file():
            return [str(uv), "tool", "run", "--from", "huggingface_hub", "hf"]
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Download the decider checkpoint (optional)")
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"Hugging Face repo (default: {DEFAULT_MODEL})")
    ap.add_argument("--dir", default="", help="target folder (default: models/decider/gliner25-decide)")
    ap.add_argument("--dry-run", action="store_true", help="show only, download nothing")
    args = ap.parse_args(argv)

    target = Path(args.dir).expanduser() if args.dir else (MODELS_DIR / "gliner25-decide")
    print(f"Model  : {args.model}")
    print(f"Target : {target}")

    try:
        import importlib
        importlib.import_module("torch")
        _gliner = importlib.import_module("gliner2")
        if not hasattr(_gliner, "AutoExtractor"):
            raise ImportError("gliner2.AutoExtractor missing")
        print("gliner2: installed")
    except (ImportError, OSError):
        _venv_py = ".venv\\Scripts\\python.exe" if os.name == "nt" else ".venv/bin/python"
        _installer = "install.bat" if os.name == "nt" else "./install.sh"
        print("gliner2: MISSING - the model download alone is not enough.")
        print("         Install gliner2[local] + CPU PyTorch with uv:")
        print(f"           uv pip install --python {_venv_py} --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match -r requirements-decider.txt")
        print(f"         If uv is missing, run {_installer} once to provision it.")

    cli = _hf_cli()
    if cli is None:
        try:
            from huggingface_hub import snapshot_download
        except ImportError:
            print("No 'hf' / 'huggingface-cli' found on PATH. Alternatives:")
            print(f"  - uvx --from huggingface_hub hf download {args.model} --local-dir \"{target}\"")
            print(f"  - or keep the HF id as routing_decider_model in the UI: {args.model}")
            return 1
        print(f"Using huggingface_hub.snapshot_download({args.model!r}, local_dir={str(target)!r})")
        if args.dry_run:
            return 0
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            snapshot_download(repo_id=args.model, local_dir=str(target))
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            print(f"[ERROR] Download failed: {exc}")
            return 1
    else:
        cmd = cli + ["download", args.model, "--local-dir", str(target)]
        print("Command:", " ".join(cmd))
        if args.dry_run:
            return 0

        target.parent.mkdir(parents=True, exist_ok=True)
        rc = subprocess.call(cmd)
        if rc != 0:
            print(f"[ERROR] Download failed (exit {rc})")
            return rc

    print()
    if target.resolve() == (MODELS_DIR / "gliner25-decide").resolve():
        print("Done. Auto mode uses the decider after the next start of HiveMind.")
        return 0
    print("Done. Set this in the settings (Auto mode then uses it):")
    # CRASH-FIX (audit r4): target.relative_to(ROOT) raised ValueError for a
    # --dir outside the install root - AFTER the download had succeeded.
    # Fall back to the absolute path instead of crashing on the success path.
    try:
        _rel = target.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        _rel = str(target)
    print(f"  routing_decider_model = \"{_rel}\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
