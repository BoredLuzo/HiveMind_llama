#!/usr/bin/env python3
"""Linux install helpers shared by install.sh, update.sh and deploy/updater.py.

Stdlib only: install.sh may run it with the system python3 before .venv
exists.

Subcommands
-----------
move --src DIR --dst DIR [--unit FILE]
    Move an existing installation INCLUDING its user data (settings, models,
    sessions, .venv, llama builds, caches). Same filesystem: one atomic
    rename. Different filesystem: a full copy, and the old folder is kept for
    the user to delete after checking the new one. Afterwards every absolute
    path that pointed into the old folder is rewritten: venv launchers,
    pyvenv.cfg, .pth / direct_url.json, absolute symlinks, JSON state files,
    the desktop entry and (when it runs this install) the systemd unit.
    The caller (install.sh --move-to) stops/starts the service and chowns.

unit-info --base DIR [--unit FILE]
    Exit 0 and print the service user, group and the unit's Environment=
    pairs (one per line) when the systemd unit runs this install; exit 3
    otherwise. update.sh uses it to run the updater as the service user.

desktop --base DIR [--refresh-only] [--owner-base DIR]
    Write (or only refresh existing) hivemind.desktop entries.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_UNIT = Path("/etc/systemd/system/hivemind.service")

# Never a valid install/move target: rsync/rename/chown on these would hit
# the whole system (same list as deploy/install_linux.sh _guard_target_dir).
SYSTEM_ROOTS = frozenset({
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64", "/opt",
    "/proc", "/root", "/run", "/sbin", "/srv", "/sys", "/tmp", "/usr", "/var",
    "/var/log", "/var/lib",
})

# JSON/TOML state files that may hold absolute paths into the install.
STATE_FILES = (
    "settings.json", "presets.json", "models.json", "runtime_models.json",
    "vision_model.json", "gateway_state.json", "gateway.toml",
)
STATE_GLOBS = ("model_configs/user/*.json",)

# A venv text file larger than this is never a launcher/config file.
_MAX_TEXT_BYTES = 2 * 1024 * 1024


class MoveError(Exception):
    """A move precondition failed; nothing was changed."""


# ── path rewriting ───────────────────────────────────────────────────────────

def _root_re(old: str) -> re.Pattern[str]:
    """Matches `old` only as a whole path prefix (not /opt/hivemind2)."""
    return re.compile(re.escape(old.rstrip("/")) + r"(?=$|[/\\\"':;\s=,\]\}])")


def replace_root(text: str, old: str, new: str) -> str:
    new_root = new.rstrip("/")
    return _root_re(old).sub(lambda _m: new_root, text)


def _rewrite_text_file(path: Path, old: str, new: str) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
        if path.stat().st_size > _MAX_TEXT_BYTES:
            return False
        raw = path.read_bytes()
    except OSError:
        return False
    if b"\x00" in raw:
        return False
    text = raw.decode("utf-8", errors="surrogateescape")
    out = replace_root(text, old, new)
    if out == text:
        return False
    mode = path.stat().st_mode
    path.write_bytes(out.encode("utf-8", errors="surrogateescape"))
    os.chmod(path, mode & 0o7777)
    return True


def fix_symlinks(root: Path, old: str, new: str) -> int:
    """Retarget absolute symlinks that point into the old install root."""
    old_r = old.rstrip("/")
    new_r = new.rstrip("/")
    fixed = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in list(dirnames) + filenames:
            p = os.path.join(dirpath, name)
            if not os.path.islink(p):
                continue
            target = os.readlink(p)
            if not os.path.isabs(target):
                continue
            if target == old_r or target.startswith(old_r + "/"):
                os.unlink(p)
                os.symlink(new_r + target[len(old_r):], p)
                fixed += 1
    return fixed


def find_venvs(root: Path) -> list[Path]:
    found: list[Path] = []
    for pattern in ("pyvenv.cfg", "*/pyvenv.cfg", "*/*/pyvenv.cfg"):
        for cfg in root.glob(pattern):
            if cfg.is_file() and cfg.parent not in found:
                found.append(cfg.parent)
    return found


def fix_venv(venv: Path, old: str, new: str) -> int:
    """Rewrite the absolute paths a venv bakes in (launcher shebangs,
    activate scripts, pyvenv.cfg, editable-install .pth / direct_url.json)."""
    changed = 0
    if _rewrite_text_file(venv / "pyvenv.cfg", old, new):
        changed += 1
    bindir = venv / "bin"
    if bindir.is_dir():
        for f in bindir.iterdir():
            try:
                if f.is_symlink() or not f.is_file():
                    continue
                with f.open("rb") as fh:
                    head = fh.read(2)
            except OSError:
                continue
            if (head == b"#!" or f.name.startswith("activate")) and _rewrite_text_file(f, old, new):
                changed += 1
    for site in venv.glob("lib*/python*/site-packages"):
        for f in list(site.glob("*.pth")) + list(site.glob("*.egg-link")):
            if _rewrite_text_file(f, old, new):
                changed += 1
        for f in site.glob("*.dist-info/direct_url.json"):
            if _rewrite_json_file(f, old, new):
                changed += 1
    return changed


def _rewrite_json_file(path: Path, old: str, new: str) -> bool:
    """JSON-aware rewrite (escaped characters in paths stay correct)."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _rewrite_text_file(path, old, new)
    new_data = _replace_in_json(data, old, new)
    if new_data == data:
        return False
    mode = path.stat().st_mode
    path.write_text(json.dumps(new_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(path, mode & 0o7777)
    return True


def _replace_in_json(obj, old: str, new: str):
    if isinstance(obj, str):
        return replace_root(obj, old, new)
    if isinstance(obj, list):
        return [_replace_in_json(v, old, new) for v in obj]
    if isinstance(obj, dict):
        return {k: _replace_in_json(v, old, new) for k, v in obj.items()}
    return obj


def fix_state_files(root: Path, old: str, new: str) -> list[str]:
    """Rewrite absolute paths in the user's JSON/TOML state files."""
    files = [root / n for n in STATE_FILES]
    for pattern in STATE_GLOBS:
        files.extend(sorted(root.glob(pattern)))
    changed: list[str] = []
    for f in files:
        if not f.is_file() or f.is_symlink():
            continue
        rewrite = _rewrite_json_file if f.suffix == ".json" else _rewrite_text_file
        if rewrite(f, old, new):
            changed.append(str(f.relative_to(root)))
    return changed


# ── systemd unit ─────────────────────────────────────────────────────────────

def parse_unit(text: str) -> dict:
    """WorkingDirectory/User/Group and Environment= pairs of a unit file.

    Environment values follow systemd quoting as written by
    install_linux.sh (double quotes, backslash escapes, %% for %)."""
    info: dict = {"WorkingDirectory": "", "User": "", "Group": "", "env": {}}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        key, sep, val = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        val = val.strip()
        if key == "Environment":
            try:
                tokens = shlex.split(val)
            except ValueError:
                continue
            for tok in tokens:
                k, s, v = tok.partition("=")
                if s and k:
                    info["env"][k] = v.replace("%%", "%")
        elif key in ("WorkingDirectory", "User", "Group"):
            info[key] = val.strip('"').replace("%%", "%")
    return info


def unit_for_base(base: Path, unit: Path = DEFAULT_UNIT) -> dict | None:
    """The parsed unit when it runs the install at `base`, else None."""
    try:
        if not unit.is_file():
            return None
        info = parse_unit(unit.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    wd = info.get("WorkingDirectory") or ""
    if not wd:
        return None
    try:
        same = Path(wd).resolve() == Path(base).resolve()
    except OSError:
        same = False
    return info if same else None


def rewrite_unit(unit: Path, old: str, new: str) -> bool:
    """Point the unit at the moved install. Escaping matches install_linux.sh
    (a path with % is written as %%), so the %%-escaped form is rewritten too."""
    text = unit.read_text(encoding="utf-8")
    out = replace_root(text, old, new)
    old_esc, new_esc = old.replace("%", "%%"), new.replace("%", "%%")
    if old_esc != old:
        out = replace_root(out, old_esc, new_esc)
    if out == text:
        return False
    unit.write_text(out, encoding="utf-8")
    return True


# ── desktop entry ────────────────────────────────────────────────────────────

_ICON_CANDIDATES = (
    # PNG first: many desktops do not render .ico launcher icons.
    "static/favicon-32x32.png", "static/icon.png", "static/favicon.svg",
    "static/favicon.ico",
)


def _desktop_exec_escape(path: str) -> str:
    """Quote a path for the Exec= key (Desktop Entry spec)."""
    out = path
    for ch in ("\\", '"', "`", "$"):
        out = out.replace(ch, "\\" + ch)
    return out.replace("%", "%%")


def desktop_entry_text(base: Path) -> str:
    base_s = str(base)
    icon = next((base / rel for rel in _ICON_CANDIDATES if (base / rel).is_file()), None)
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=HiveMind",
        "Comment=Local-first AI Coding Assistant",
        f'Exec="{_desktop_exec_escape(base_s)}/start_hivemind.sh"',
        f"Path={base_s}",
        "Terminal=true",
        "Categories=Development;Utility;",
    ]
    if icon is not None:
        lines.append(f"Icon={icon}")
    return "\n".join(lines) + "\n"


def desktop_entry_paths(home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    data_home = Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
    desktop_dir: Path | None = None
    if shutil.which("xdg-user-dir"):
        try:
            out = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True,
                                 text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            out = ""
        if out and Path(out) != home:
            desktop_dir = Path(out)
    if desktop_dir is None:
        desktop_dir = home / "Desktop"
    return [data_home / "applications" / "hivemind.desktop",
            desktop_dir / "HiveMind.desktop"]


def _entry_base(entry: Path) -> str:
    try:
        for line in entry.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("Path="):
                return line[len("Path="):].strip()
    except OSError:
        return ""  # unreadable entry: treat as foreign, never rewrite it
    return ""


def write_desktop_entries(base: Path, *, refresh_only: bool = False,
                          owner_base: Path | None = None,
                          paths: list[Path] | None = None) -> list[Path]:
    """Write the launcher entries for `base`.

    refresh_only: only rewrite entries that already exist AND belong to
    `owner_base` (default `base`) - an update/move must never create a
    launcher the user declined, nor hijack another install's entry. The
    Desktop copy is only written when the folder exists."""
    install_root = str(owner_base or base).rstrip("/")
    text = desktop_entry_text(base)
    written: list[Path] = []
    for i, p in enumerate(paths or desktop_entry_paths()):
        if refresh_only:
            if not p.is_file() or _entry_base(p).rstrip("/") != install_root:
                continue
        elif i > 0 and not p.parent.is_dir():
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        os.chmod(p, 0o755)
        written.append(p)
    return written


# ── move ─────────────────────────────────────────────────────────────────────

def _is_install(path: Path) -> bool:
    return (path / "server.py").is_file() and (path / "core" / "version.py").is_file()


def check_move_target(src: Path, dst: Path, home: Path | None = None) -> None:
    if not _is_install(src):
        raise MoveError(f"{src} is not a HiveMind install (no server.py + core/version.py).")
    dst_s = str(dst).rstrip("/") or "/"
    if dst_s in SYSTEM_ROOTS:
        raise MoveError(f"refusing to move into the system directory {dst_s}; "
                        f"pick a dedicated subdirectory (e.g. {dst_s.rstrip('/')}/hivemind).")
    home = home or Path.home()
    if dst == home:
        raise MoveError(f"refusing to move into the home directory {dst} itself; "
                        f"pick a subdirectory (e.g. {dst}/hivemind).")
    if dst == src:
        raise MoveError("the target is the current install folder.")
    if src in dst.parents or dst in src.parents:
        raise MoveError(f"source ({src}) and target ({dst}) must not be nested.")
    if dst.exists():
        if not dst.is_dir() or dst.is_symlink():
            raise MoveError(f"{dst} exists and is not a directory.")
        if any(dst.iterdir()):
            raise MoveError(f"{dst} is not empty - pick a new or empty folder.")


def busy_reasons(src: Path) -> list[str]:
    """Running engine/companion processes of the install (the updater's checks)."""
    try:
        from deploy import updater as _upd
    except ImportError:
        import updater as _upd  # type: ignore[no-redef]
    reasons: list[str] = []
    port = _upd.resolve_port(src)
    if _upd.port_listener(port):
        reasons.append(f"a HiveMind instance is listening on port {port}")
    reasons.extend(_upd.running_install_processes(src))
    return reasons


def _same_filesystem(src: Path, dst_parent: Path) -> bool:
    try:
        return os.stat(src).st_dev == os.stat(dst_parent).st_dev
    except OSError:
        return False


def relocate_tree(src: Path, dst: Path) -> str:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.rmdir()   # empty: check_move_target verified it
    if _same_filesystem(src, dst.parent):
        os.rename(src, dst)
        return "renamed"
    shutil.copytree(src, dst, symlinks=True, copy_function=shutil.copy2)
    return "copied"


def fix_moved_install(dst: Path, old: str, new: str) -> dict:
    links = fix_symlinks(dst, old, new)
    venv_files = sum(fix_venv(v, old, new) for v in find_venvs(dst))
    states = fix_state_files(dst, old, new)
    return {"symlinks": links, "venv_files": venv_files, "state_files": states}


def move_install(src: Path, dst: Path, *, unit: Path | None = DEFAULT_UNIT,
                 check_busy: bool = True, desktop_paths: list[Path] | None = None,
                 home: Path | None = None) -> dict:
    src = Path(os.path.abspath(src)).resolve()
    dst = Path(os.path.abspath(dst))
    if dst.parent.exists():
        dst = dst.parent.resolve() / dst.name
    check_move_target(src, dst, home=home)
    unit_info = unit_for_base(src, unit) if unit is not None else None
    _geteuid = getattr(os, "geteuid", None)  # POSIX only
    if unit_info is not None and callable(_geteuid) and _geteuid() != 0:
        raise MoveError("this install runs as the systemd service - run the move with sudo.")
    if check_busy:
        busy = busy_reasons(src)
        if busy:
            raise MoveError("stop HiveMind first: " + "; ".join(busy))
    mode = relocate_tree(src, dst)
    old, new = str(src), str(dst)
    summary = fix_moved_install(dst, old, new)
    summary["mode"] = mode
    summary["desktop"] = [str(p) for p in write_desktop_entries(
        dst, refresh_only=True, owner_base=src, paths=desktop_paths)]
    summary["unit"] = bool(unit_info is not None and unit is not None
                           and rewrite_unit(unit, old, new))
    return summary


# ── CLI ──────────────────────────────────────────────────────────────────────

def _cmd_move(a: argparse.Namespace) -> int:
    src, dst = Path(a.src), Path(a.dst)
    try:
        s = move_install(src, dst, unit=Path(a.unit))
    except MoveError as exc:
        print(f"  [ERROR] {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"  [ERROR] move failed: {exc}", file=sys.stderr)
        return 1
    new_base = Path(os.path.abspath(dst))
    print(f"  [OK] Installation moved to {new_base} ({s['mode']}).")
    print(f"  [OK] Paths rewritten: {s['venv_files']} venv file(s), "
          f"{s['symlinks']} symlink(s), {len(s['state_files'])} state file(s).")
    for d in s["desktop"]:
        print(f"  [OK] Desktop entry updated: {d}")
    if s["unit"]:
        print(f"  [OK] systemd unit updated: {a.unit}")
    if s["mode"] == "copied":
        print(f"  [NOTE] Different filesystem: the old folder {Path(a.src).resolve()} was")
        print("         kept. Start HiveMind from the new folder, check it, then delete")
        print("         the old one yourself.")
    return 0


def _cmd_unit_info(a: argparse.Namespace) -> int:
    info = unit_for_base(Path(a.base), Path(a.unit))
    if info is None:
        return 3
    user = info.get("User") or "root"
    print(user)
    print(info.get("Group") or user)
    for k, v in info["env"].items():
        if "\n" not in v:
            print(f"{k}={v}")
    return 0


def _cmd_desktop(a: argparse.Namespace) -> int:
    base = Path(a.base).resolve()
    install_root = Path(a.owner_base).resolve() if a.owner_base else None
    written = write_desktop_entries(base, refresh_only=a.refresh_only, owner_base=install_root)
    for p in written:
        print(f"  [OK] {'Refreshed' if a.refresh_only else 'Created'}: {p}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="linux_install_tools.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("move")
    m.add_argument("--src", required=True)
    m.add_argument("--dst", required=True)
    m.add_argument("--unit", default=str(DEFAULT_UNIT))
    u = sub.add_parser("unit-info")
    u.add_argument("--base", required=True)
    u.add_argument("--unit", default=str(DEFAULT_UNIT))
    d = sub.add_parser("desktop")
    d.add_argument("--base", required=True)
    d.add_argument("--refresh-only", action="store_true")
    d.add_argument("--owner-base", default="")
    a = ap.parse_args(argv)
    if a.cmd == "move":
        return _cmd_move(a)
    if a.cmd == "unit-info":
        return _cmd_unit_info(a)
    return _cmd_desktop(a)


if __name__ == "__main__":
    _here = Path(__file__).resolve().parent.parent
    if str(_here) not in sys.path:
        sys.path.insert(0, str(_here))
    sys.exit(main())
