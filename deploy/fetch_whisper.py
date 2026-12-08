#!/usr/bin/env python3
"""
fetch_whisper.py
================
Downloads the whisper.cpp release binaries and the speech-to-text models into
``<HiveMind>/stt/`` (binaries in ``stt/bin/``, models in ``stt/models/``).

The same release carries every CLI the voice feature uses:

* ``whisper-cli`` / ``whisper-server`` - Whisper models (ggml-base/tiny/small)
* ``parakeet-cli`` - Parakeet TDT 0.6B v3 (default, best English accuracy)

No Python dependencies: stdlib urllib/zipfile/tarfile, exactly like
``fetch_llamacpp.py``. CPU/BLAS builds only - there is no Vulkan or CUDA asset
that matches an AMD card today (upstream issue #3673), and the measured cost is
1.4-1.9 s per voice note anyway.

Usage:
  python deploy/fetch_whisper.py --list             # show the models
  python deploy/fetch_whisper.py                    # binaries + default model
  python deploy/fetch_whisper.py --model base,tiny  # extra tiers
  python deploy/fetch_whisper.py --backend blas     # ~15 % faster, +12 MB (win)
  python deploy/fetch_whisper.py --check            # what is installed?
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    _reconf = getattr(_s, "reconfigure", None)
    if callable(_reconf):
        try:
            _reconf(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.stt_engine import (  # noqa: E402
    MODELS, binary_path, model_path, resolve_model, stt_root,
)

RELEASE_API = "https://api.github.com/repos/ggml-org/whisper.cpp/releases?per_page=20"
HF_BASE = "https://huggingface.co/{repo}/resolve/main/{name}"
UA = {"User-Agent": "HiveMind-FetchWhisper"}

_IS_WIN = platform.system() == "Windows"
os_tag = "win" if _IS_WIN else "linux"
ASSETS = {
    # (platform, backend) -> regex over the release asset names
    ("win", "cpu"): re.compile(r"^whisper-bin-x64\.zip$", re.IGNORECASE),
    ("win", "blas"): re.compile(r"^whisper-blas-bin-x64\.zip$", re.IGNORECASE),
    # ggml-org/whisper.cpp Linux releases ship a single x64 tarball (`whisper-bin-ubuntu-x64.tar.gz`)
    # without a separate `blas` tarball — map both cpu and blas to it on Linux.
    ("linux", "cpu"): re.compile(r"^whisper-bin-ubuntu-x64\.tar\.gz$", re.IGNORECASE),
    ("linux", "blas"): re.compile(r"^whisper-bin-ubuntu-x64\.tar\.gz$", re.IGNORECASE),
    ("ubuntu", "cpu"): re.compile(r"^whisper-bin-ubuntu-x64\.tar\.gz$", re.IGNORECASE),
    ("ubuntu", "blas"): re.compile(r"^whisper-bin-ubuntu-x64\.tar\.gz$", re.IGNORECASE),
}
MIN_BINARY_BYTES = 1 * 1024 * 1024      # a whisper.cpp zip is 8-21 MB
MIN_MODEL_BYTES = 50 * 1024 * 1024      # the smallest model is 74 MB
_STATE_WRITE_INTERVAL_S = 2.0
_STATE_WRITE_BYTES = 8 * 1024 * 1024


def _build_number(tag: str) -> int:
    """Build number from a release tag like ``b5454`` (0 when it has none)."""
    m = re.match(r"^b(\d+)$", (tag or "").strip(), re.IGNORECASE)
    return int(m.group(1)) if m else 0


def pick_release(releases: list[dict], rx) -> tuple[dict, dict] | None:
    """Release + asset for this platform, newest BUILD first.

    ``/releases/latest`` is not enough: the newest tag (v1.9.x) carries no
    binaries - the Windows/Linux assets hang off the ``b####`` build tags. So
    scan the release list and take the highest build number that actually has a
    matching asset.
    """
    best: tuple[int, dict, dict] | None = None
    for rel in releases or []:
        asset = next((a for a in (rel.get("assets") or [])
                      if rx.match(a.get("name") or "")), None)
        if not asset:
            continue
        build = _build_number(rel.get("tag_name") or "")
        if best is None or build > best[0]:
            best = (build, rel, asset)
    if best is None:
        return None
    return best[1], best[2]


def _progress(state: str, percent: float = 0.0, model: str = "",
              message: str = "") -> None:
    """Write the progress file the Voice card polls (best effort)."""
    try:
        path = stt_root() / ".fetch_state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.part")
        tmp.write_text(json.dumps({"state": state, "percent": round(percent, 1),
                                   "model": model, "message": message}),
                       encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _http_json(url: str) -> dict:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _safe_extract(arc: Path, dest: Path) -> None:
    """Extract a release archive without path traversal (audit r4).

    A tar member like ``../../x`` or an absolute path would write outside
    ``stt/``. Python 3.12+ delegates to tarfile's filter="data" (rejects
    traversal, device nodes and links leaving the destination); older
    interpreters get an explicit per-member check instead of an unsafe
    fallback. ZIP members are sanitized by the stdlib itself.
    """
    if arc.suffix.lower() == ".zip":
        with zipfile.ZipFile(arc) as zf:
            zf.extractall(dest)
        return
    with tarfile.open(arc) as tf:  # noqa: S202 - members validated below
        try:
            tf.extractall(dest, filter="data")
            return
        except TypeError:
            pass  # Python without filter= support: validate members ourselves
        dest_r = os.path.realpath(dest)
        for m in tf.getmembers():
            name = m.name.replace("\\", "/")
            if name.startswith("/") or name.startswith("../"):
                raise tarfile.ExtractError(f"unsafe archive member: {m.name!r}")
            final = os.path.normpath(os.path.join(dest_r, name))
            if final != dest_r and not final.startswith(dest_r + os.sep):
                raise tarfile.ExtractError(f"unsafe archive member: {m.name!r}")
            if not (m.isreg() or m.isdir() or m.issym() or m.islnk()):
                raise tarfile.ExtractError(f"unsafe member type: {m.name!r}")
            tf.extract(m, dest, set_attrs=False)


def _download(url: str, dest: Path, min_bytes: int = 0, max_attempts: int = 3) -> bool:
    """Stream a URL to ``dest`` with retries. Returns True when the file arrived complete."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, max_attempts + 1):
        have = tmp.stat().st_size if tmp.exists() else 0
        got = have
        total = 0
        try:
            headers = dict(UA)
            if have:
                headers["Range"] = f"bytes={have}-"
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as resp:
                cr = resp.headers.get("Content-Range") or ""
                cr_start = None
                if resp.getcode() == 206 and cr:
                    cm = re.match(r"^bytes\s+(\d+)-", cr)
                    if cm:
                        cr_start = int(cm.group(1))
                append = bool(have and resp.getcode() == 206 and (cr_start is None or cr_start == have))
                if not append:
                    have = 0
                    got = 0
                total = have + int(resp.headers.get("Content-Length") or 0)
                last_state_t = time.monotonic()
                last_state_bytes = got
                with open(tmp, "ab" if append else "wb") as out:
                    while True:
                        chunk = resp.read(1024 * 256)
                        if not chunk:
                            break
                        out.write(chunk)
                        got += len(chunk)
                        if total:
                            pct = min(100.0, 100.0 * got / total)
                            now = time.monotonic()
                            if (
                                (now - last_state_t) >= _STATE_WRITE_INTERVAL_S
                                or (got - last_state_bytes) >= _STATE_WRITE_BYTES
                            ):
                                last_state_t = now
                                last_state_bytes = got
                                _progress("running", pct, dest.name)
                            print(f"\r  {dest.name}: {got / 1048576:6.1f} / "
                                  f"{total / 1048576:6.1f} MB ({pct:5.1f} %)", end="")
                        elif got % (10 * 1048576) < 262144:
                            print(f"\r  {dest.name}: {got / 1048576:6.1f} MB", end="")
            print()
            if total and got != total:
                raise IOError(f"truncated download ({got} / {total} bytes)")
            if got < min_bytes:
                print(f"  [ERROR] {dest.name} is only {got} bytes - wrong asset?")
                tmp.unlink(missing_ok=True)
                return False
            tmp.replace(dest)
            return True
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and have:
                tmp.unlink(missing_ok=True)
                continue
            print(f"\n  [WARNING] download HTTP {exc.code}: {exc}")
        except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as exc:
            print(f"\n  [WARNING] download failed (attempt {attempt}/{max_attempts}): {exc}")
        if attempt < max_attempts:
            time.sleep(min(10, 2 ** attempt))
    tmp.unlink(missing_ok=True)
    return False


def install_binaries(backend: str, force: bool = False) -> bool:
    """Fetch the release asset for this platform and unpack it into stt/bin/."""
    dest = stt_root() / "bin"
    if binary_path("whisper-cli") and binary_path("parakeet-cli") and not force:
        print(f"[OK] binaries already present: {dest}")
        return True
    if not _IS_WIN and backend == "blas":
        print("[INFO] Linux whisper.cpp ships unified whisper-bin-ubuntu-x64; using Ubuntu x64 build.")
    rx = ASSETS.get((os_tag, backend)) or ASSETS.get((os_tag, "cpu"))
    try:
        releases = _http_json(RELEASE_API)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"[ERROR] could not read the whisper.cpp releases: {exc}")
        return False
    if isinstance(releases, dict):
        releases = [releases]
    picked = pick_release(releases, rx)
    if not picked:
        have = ", ".join(a.get("name", "?") for r in releases
                         for a in (r.get("assets") or [])[:4])[:400]
        print(f"[ERROR] no asset for {os_tag}/{backend}. Seen assets: {have}")
        return False
    rel, asset = picked
    print(f"[..] {rel.get('tag_name')} -> {asset['name']}")
    with tempfile.TemporaryDirectory() as tmp:
        arc = Path(tmp) / asset["name"]
        if not _download(asset["browser_download_url"], arc, MIN_BINARY_BYTES):
            return False
        dest.mkdir(parents=True, exist_ok=True)
        try:
            _safe_extract(arc, Path(tmp))
        except (zipfile.BadZipFile, tarfile.TarError, OSError, EOFError) as exc:
            print(f"[ERROR] the downloaded archive is corrupt or unsafe ({exc})")
            return False
        # Windows nests binaries under Release/, Ubuntu tarballs under
        # whisper-bin-ubuntu-x64/ (or build/bin/) - locate the dir carrying whisper-cli.
        src = None
        for cand in sorted(Path(tmp).rglob("whisper-cli*")):
            if cand.is_file() or cand.is_symlink():
                src = cand.parent
                break
        if src is None:
            print("[ERROR] unpacked archive has no whisper-cli")
            return False
        for item in src.iterdir():
            dst_item = dest / item.name
            if item.is_symlink():
                # Preserve relative .so symlinks on POSIX instead of triplicating shared libraries
                target_link = os.readlink(item)
                if dst_item.exists() or dst_item.is_symlink():
                    dst_item.unlink()
                try:
                    os.symlink(target_link, dst_item)
                except OSError:
                    if item.exists() and item.is_file():
                        shutil.copy2(item, dst_item)
            elif item.is_file():
                shutil.copy2(item, dst_item)
                if not _IS_WIN and dst_item.name in ("whisper-cli", "whisper-server", "parakeet-cli"):
                    dst_item.chmod(dst_item.stat().st_mode | 0o755)
        if not _IS_WIN:
            for lib_dir in (src / "lib", src.parent / "lib"):
                if not lib_dir.is_dir():
                    continue
                for so in lib_dir.iterdir():
                    if ".so" not in so.name:
                        continue
                    dst_so = dest / so.name
                    if dst_so.exists() or dst_so.is_symlink():
                        continue
                    try:
                        if so.is_symlink():
                            os.symlink(os.readlink(so), dst_so)
                        elif so.is_file():
                            shutil.copy2(so, dst_so)
                    except OSError:
                        pass
    ok = bool(binary_path("whisper-cli"))
    if ok and not binary_path("parakeet-cli"):
        print("[WARN] parakeet-cli missing from unpacked archive (whisper-cli installed)")
    print(f"[{'OK' if ok else 'ERROR'}] binaries in {dest}")
    return ok


def install_models(keys: list[str], force: bool = False) -> bool:
    ok = True
    for key in keys:
        m = MODELS.get(key)
        if not m:
            print(f"[ERROR] unknown model {key!r} (see --list)")
            ok = False
            continue
        dest = stt_root() / "models" / m.filename
        min_expected = max(MIN_MODEL_BYTES, int(m.size_mb * 1024 * 1024 * 0.85))
        if dest.is_file() and not force:
            # Verify against model's documented size (~85% floor) rather than a flat
            # 50 MB threshold so truncated 396 MB / 465 MB models are re-fetched.
            if dest.stat().st_size >= min_expected:
                print(f"[OK] {key}: {m.filename} already present")
                continue
            print(f"[..] {key}: {m.filename} exists but only "
                  f"{dest.stat().st_size} bytes - re-downloading the partial file")
        url = HF_BASE.format(repo=m.repo, name=m.filename)
        print(f"[..] {key}: {m.filename} ({m.size_mb} MB)")
        if not _download(url, dest, min_expected):
            ok = False
    return ok


def check() -> int:
    root = stt_root()
    print(f"STT root: {root}")
    print(f"config default model: {resolve_model({})}")
    print()
    print(f"{'engine':<14} {'installed':<10} path")
    for engine in ("whisper-cli", "parakeet-cli", "whisper-server"):
        p = binary_path(engine)
        print(f"{engine:<14} {'yes' if p else 'NO':<10} {p or '-'}")
    print()
    print(f"{'model':<14} {'disk':<8} {'installed':<10} {'WER':<7} file")
    for key, m in MODELS.items():
        p = model_path(key)
        print(f"{key:<14} {m.size_mb:>5} MB {'yes' if p else 'NO':<10} "
              f"{m.wer * 100:4.1f} %  {m.filename}")
    missing = [k for k in MODELS if not model_path(k)]
    print()
    if binary_path("whisper-cli") and model_path(resolve_model({})):
        print("[OK] speech-to-text can run")
        return 0
    print(f"[INFO] run: python deploy/fetch_whisper.py"
          f"{' --model ' + missing[0] if missing else ''}")
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Fetch whisper.cpp binaries + STT models")
    ap.add_argument("--backend", choices=("cpu", "blas"), default="blas",
                    help="CPU build (default blas: ~15 %% faster on Windows)")
    ap.add_argument("--model", default="", help="comma list, or 'all' (default: the RAM default)")
    ap.add_argument("--list", action="store_true", help="show the model tiers")
    ap.add_argument("--check", action="store_true", help="report what is installed")
    ap.add_argument("--force", action="store_true", help="re-download")
    args = ap.parse_args(argv)

    if args.list:
        print(f"{'key':<14} {'disk':>6} {'RAM':>6} {'WER':>6} {'RTFx':>6}  label")
        for key, m in MODELS.items():
            print(f"{key:<14} {m.size_mb:>4} MB {m.ram_mb:>4} MB "
                  f"{m.wer * 100:5.1f} % {m.rtfx:6.1f}  {m.label} - {m.notes}")
        return 0
    if args.check:
        return check()

    _progress("running", 0.0, args.model or "")
    keys = [k.strip() for k in args.model.split(",") if k.strip()]
    if not keys or keys == ["all"]:
        keys = list(MODELS) if args.model == "all" else [resolve_model({})]
    good = install_binaries(args.backend, force=args.force)
    good = install_models(keys, force=args.force) and good
    print()
    check()
    _progress("done" if good else "error", 100.0, args.model or "",
              "" if good else "download failed")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
