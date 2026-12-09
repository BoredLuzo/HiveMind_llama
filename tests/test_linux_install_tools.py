#!/usr/bin/env python3
"""Linux install move + systemd-aware update (2026-12-09).

Covers deploy/linux_install_tools.py and its wiring:
  1. path-prefix rewriting never touches sibling paths (/opt/hm vs /opt/hm2)
  2. systemd unit parsing (install_linux.sh quoting, %% escapes) + base match
  3. a full move: rename, venv launchers/pyvenv.cfg/.pth/direct_url, JSON
     state, absolute symlinks (POSIX), desktop entry, systemd unit
  4. refusals: not an install, nested, non-empty target, busy, system roots,
     systemd install without root
  5. cross-filesystem move copies and keeps the old folder
  6. unit-info CLI output for update.sh
  7. source guards: install.sh --move-to, update.sh service flow, updater
     Linux texts and desktop refresh
"""
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from deploy import linux_install_tools as LIT  # noqa: E402
from deploy import updater as UPD  # noqa: E402
from tests._harness import Harness  # noqa: E402

h = Harness(pad=True, style="summary")
check = h.check
POSIX = os.name == "posix"

# ── 1. path-prefix rewriting ────────────────────────────────────────────────
check("rewrites the root itself and paths below it",
      LIT.replace_root("/opt/hm /opt/hm/x \"/opt/hm\"", "/opt/hm", "/srv/new")
      == "/srv/new /srv/new/x \"/srv/new\"")
check("never touches a sibling path that only shares the prefix",
      LIT.replace_root("/opt/hm2/x:/opt/hmx", "/opt/hm", "/srv/new") == "/opt/hm2/x:/opt/hmx")
check("PATH-style lists are rewritten element-wise",
      LIT.replace_root("/opt/hm/.venv/bin:/opt/hm/.local/bin:/usr/bin", "/opt/hm", "/a b")
      == "/a b/.venv/bin:/a b/.local/bin:/usr/bin")

# ── 2. unit parsing ─────────────────────────────────────────────────────────
_UNIT_TXT = """[Service]
User=hm
Group=hmgrp
WorkingDirectory=/opt/hive 100%%
ExecStart="/opt/hive 100%%/.venv/bin/python" run.py
Environment=PYTHONUNBUFFERED=1
Environment="PATH=/opt/hive 100%%/.venv/bin:/usr/bin"
Environment="HOME=/opt/hive 100%%"
#Environment=HF_TOKEN=x
"""
_u = LIT.parse_unit(_UNIT_TXT)
check("unit: User/Group/WorkingDirectory parsed, %% unescaped",
      _u["User"] == "hm" and _u["Group"] == "hmgrp"
      and _u["WorkingDirectory"] == "/opt/hive 100%", f"({_u})")
check("unit: quoted Environment= values with spaces parsed",
      _u["env"].get("PATH") == "/opt/hive 100%/.venv/bin:/usr/bin"
      and _u["env"].get("HOME") == "/opt/hive 100%"
      and _u["env"].get("PYTHONUNBUFFERED") == "1"
      and "HF_TOKEN" not in _u["env"], f"({_u['env']})")


def _make_install(base: Path) -> None:
    (base / "core").mkdir(parents=True)
    (base / "server.py").write_text("# server\n", encoding="utf-8")
    (base / "core" / "version.py").write_text('HIVEMIND_VERSION = "1.7.7"\n', encoding="utf-8")
    (base / "models").mkdir()
    (base / "models" / "m.gguf").write_bytes(b"GGUF" + b"\x00" * 16)
    sib = str(base) + "2"
    (base / "settings.json").write_text(json.dumps({
        "models_dir": f"{base}/models",
        "workspace": f"{sib}/ws",
        "server_port": 8001,
        "nested": {"list": [f"{base}/sessions/a", "plain text"]},
    }, indent=2), encoding="utf-8")
    (base / "model_configs" / "user").mkdir(parents=True)
    (base / "model_configs" / "user" / "c.json").write_text(
        json.dumps({"server_bin": f"{base}/llama/b1/llama-server"}), encoding="utf-8")
    (base / "gateway.toml").write_text(f'state_dir = "{base}/gw"\n', encoding="utf-8")
    venv = base / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(f"home = {base}/.cache/uv/python/bin\n", encoding="utf-8")
    (venv / "bin" / "hm-tool").write_text(f"#!{base}/.venv/bin/python\nprint(1)\n", encoding="utf-8")
    (venv / "bin" / "activate").write_text(f'VIRTUAL_ENV="{base}/.venv"\n', encoding="utf-8")
    site = venv / "lib" / "python3.14" / "site-packages"
    (site / "hivemind-1.7.7.dist-info").mkdir(parents=True)
    (site / "_hivemind.pth").write_text(f"{base}\n", encoding="utf-8")
    (site / "hivemind-1.7.7.dist-info" / "direct_url.json").write_text(
        json.dumps({"url": f"file://{base}", "dir_info": {"editable": True}}), encoding="utf-8")
    (base / "static").mkdir()
    (base / "static" / "favicon-32x32.png").write_bytes(b"\x89PNG")


def _make_unit(path: Path, base: Path) -> None:
    path.write_text(
        "[Service]\nUser=hm\nGroup=hm\n"
        f"WorkingDirectory={base}\n"
        f'ExecStart="{base}/.venv/bin/python" run.py\n'
        f'Environment="PATH={base}/.venv/bin:/usr/bin"\n'
        f'Environment="HOME={base}"\n', encoding="utf-8")


_tmp = Path(tempfile.mkdtemp(prefix="hm_move_")).resolve()

# unit_for_base: only the install the unit actually runs
_ub = _tmp / "unitbase"
_ub.mkdir()
_unit_probe = _tmp / "probe.service"
_make_unit(_unit_probe, _ub)
check("unit_for_base matches the WorkingDirectory install",
      LIT.unit_for_base(_ub, _unit_probe) is not None)
check("unit_for_base ignores another install / a missing unit",
      LIT.unit_for_base(_tmp, _unit_probe) is None
      and LIT.unit_for_base(_ub, _tmp / "missing.service") is None)

# ── 3. full move ────────────────────────────────────────────────────────────
src = _tmp / "hm"
_make_install(src)
dst = _tmp / "new place" / "hivemind"
unit = _tmp / "hivemind.service"
_make_unit(unit, src)
de_own = _tmp / "apps" / "hivemind.desktop"
de_other = _tmp / "desk" / "HiveMind.desktop"
de_own.parent.mkdir()
de_other.parent.mkdir()
de_own.write_text(f"[Desktop Entry]\nPath={src}\nExec=\"{src}/start_hivemind.sh\"\n", encoding="utf-8")
de_other.write_text("[Desktop Entry]\nPath=/somewhere/else\n", encoding="utf-8")
_link_ok = False
if POSIX:
    (src / ".venv" / "bin" / "python").symlink_to(f"{src}/.cache/uv/python/bin/python3.14")
    (src / "rel_link").symlink_to("models")
    _link_ok = True

with mock.patch.object(LIT.os, "geteuid", return_value=0, create=True):
    summary = LIT.move_install(src, dst, unit=unit, check_busy=False,
                               desktop_paths=[de_own, de_other], home=_tmp / "home")
check("move: same filesystem -> one rename, source gone, data moved",
      summary["mode"] == "renamed" and not src.exists()
      and (dst / "models" / "m.gguf").is_file(), f"({summary})")
_s = json.loads((dst / "settings.json").read_text(encoding="utf-8"))
check("move: settings.json paths rewritten, sibling + non-path values kept",
      _s["models_dir"] == f"{dst}/models"
      and _s["workspace"] == f"{src}2/ws"
      and _s["server_port"] == 8001
      and _s["nested"]["list"] == [f"{dst}/sessions/a", "plain text"], f"({_s})")
check("move: model_configs/user + gateway.toml rewritten",
      json.loads((dst / "model_configs" / "user" / "c.json").read_text(encoding="utf-8"))["server_bin"]
      == f"{dst}/llama/b1/llama-server"
      and f'"{dst}/gw"' in (dst / "gateway.toml").read_text(encoding="utf-8"))
_v = dst / ".venv"
_site = _v / "lib" / "python3.14" / "site-packages"
check("move: venv launcher shebang + activate + pyvenv.cfg rewritten",
      (_v / "bin" / "hm-tool").read_text(encoding="utf-8").startswith(f"#!{dst}/.venv/bin/python")
      and f'VIRTUAL_ENV="{dst}/.venv"' in (_v / "bin" / "activate").read_text(encoding="utf-8")
      and f"home = {dst}/.cache" in (_v / "pyvenv.cfg").read_text(encoding="utf-8"))
check("move: editable-install .pth + direct_url.json rewritten",
      (_site / "_hivemind.pth").read_text(encoding="utf-8").strip() == str(dst)
      and json.loads((_site / "hivemind-1.7.7.dist-info" / "direct_url.json")
                     .read_text(encoding="utf-8"))["url"] == f"file://{dst}")
if _link_ok:
    check("move: absolute symlink into the old root retargeted, relative kept",
          os.readlink(_v / "bin" / "python") == f"{dst}/.cache/uv/python/bin/python3.14"
          and os.readlink(dst / "rel_link") == "models")
else:
    h.skip("move: absolute symlink into the old root retargeted, relative kept",
           "symlinks need POSIX")
_u2 = LIT.parse_unit(unit.read_text(encoding="utf-8"))
check("move: systemd unit points at the new folder",
      summary["unit"] is True and Path(_u2["WorkingDirectory"]) == dst
      and _u2["env"]["HOME"] == str(dst)
      and _u2["env"]["PATH"] == f"{dst}/.venv/bin:/usr/bin"
      and f'ExecStart="{dst}/.venv/bin/python"' in unit.read_text(encoding="utf-8"), f"({_u2})")
_de = de_own.read_text(encoding="utf-8")
check("move: own desktop entry rewritten (Path/Exec/Icon), foreign one untouched",
      f"Path={dst}" in _de and "start_hivemind.sh" in _de and "favicon-32x32.png" in _de
      and de_other.read_text(encoding="utf-8") == "[Desktop Entry]\nPath=/somewhere/else\n")

# ── 4. refusals ─────────────────────────────────────────────────────────────


def _refused(fn) -> str:
    try:
        fn()
    except LIT.MoveError as exc:
        return str(exc)
    return ""


_src2 = _tmp / "hm_b"
_make_install(_src2)
_notinst = _tmp / "plain"
_notinst.mkdir()
check("refuses a folder that is not a HiveMind install",
      "not a HiveMind install" in _refused(lambda: LIT.move_install(
          _notinst, _tmp / "x1", unit=None, check_busy=False, desktop_paths=[])))
check("refuses a nested target",
      "nested" in _refused(lambda: LIT.move_install(
          _src2, _src2 / "inner", unit=None, check_busy=False, desktop_paths=[])))
_full = _tmp / "full"
_full.mkdir()
(_full / "keep.txt").write_text("x", encoding="utf-8")
check("refuses a non-empty target (nothing is overwritten)",
      "not empty" in _refused(lambda: LIT.move_install(
          _src2, _full, unit=None, check_busy=False, desktop_paths=[]))
      and (_full / "keep.txt").is_file() and _src2.is_dir())
with mock.patch.object(LIT, "busy_reasons", return_value=["llama-server (pid 7)"]):
    check("refuses while HiveMind is running",
          "stop HiveMind first" in _refused(lambda: LIT.move_install(
              _src2, _tmp / "x2", unit=None, desktop_paths=[])) and _src2.is_dir())
_unit_b = _tmp / "b.service"
_make_unit(_unit_b, _src2)
with mock.patch.object(LIT.os, "geteuid", return_value=1000, create=True):
    check("refuses a systemd-run install without root",
          "sudo" in _refused(lambda: LIT.move_install(
              _src2, _tmp / "x3", unit=_unit_b, check_busy=False, desktop_paths=[]))
          or not hasattr(os, "geteuid") and not POSIX)
if POSIX:
    for _bad in ("/", "/opt", "/usr", "/var/log"):
        check(f"refuses the system directory {_bad}",
              "system directory" in _refused(lambda b=_bad: LIT.check_move_target(_src2, Path(b))))
    check("refuses the home directory itself",
          "home directory" in _refused(lambda: LIT.check_move_target(
              _src2, _tmp / "home", home=_tmp / "home")))
else:
    h.skip("refuses system directories", "POSIX paths")

# ── 5. cross-filesystem move keeps the old folder ───────────────────────────
_dst_c = _tmp / "copied"
with mock.patch.object(LIT, "_same_filesystem", return_value=False):
    _sc = LIT.move_install(_src2, _dst_c, unit=None, check_busy=False, desktop_paths=[])
check("cross-filesystem: full copy, old folder kept, paths in the copy rewritten",
      _sc["mode"] == "copied" and _src2.is_dir()
      and json.loads((_dst_c / "settings.json").read_text(encoding="utf-8"))["models_dir"]
      == f"{_dst_c}/models")

# ── 6. unit-info CLI ────────────────────────────────────────────────────────
_ui = _tmp / "ui"
_ui.mkdir()
_ui_unit = _tmp / "ui.service"
_make_unit(_ui_unit, _ui)
_buf = io.StringIO()
with contextlib.redirect_stdout(_buf):
    _rc = LIT.main(["unit-info", "--base", str(_ui), "--unit", str(_ui_unit)])
_lines = _buf.getvalue().splitlines()
check("unit-info: user, group, then KEY=VALUE env lines",
      _rc == 0 and _lines[:2] == ["hm", "hm"] and f"HOME={_ui}" in _lines
      and f"PATH={_ui}/.venv/bin:/usr/bin" in _lines, f"({_rc} {_lines})")
check("unit-info: exit 3 for an install the unit does not run",
      LIT.main(["unit-info", "--base", str(_tmp), "--unit", str(_ui_unit)]) == 3)

# ── 7. source guards ────────────────────────────────────────────────────────
_inst = (ROOT / "install.sh").read_text(encoding="utf-8")
_upd_sh = (ROOT / "update.sh").read_text(encoding="utf-8")
_upd_py = (ROOT / "deploy" / "updater.py").read_text(encoding="utf-8")
check("install.sh: --move-to calls the move helper and handles the service",
      "--move-to)" in _inst
      and '_mv_tool="$SCRIPT_DIR/deploy/linux_install_tools.py"' in _inst
      and '"$_mv_tool" move --src "$SCRIPT_DIR" --dst "$MOVE_TO"' in _inst
      and "systemctl stop hivemind.service" in _inst
      and "systemctl daemon-reload" in _inst)
_i_stop = _upd_sh.find("systemctl stop hivemind.service")
_i_run = _upd_sh.find("runuser -u \"$SVC_USER\"")
_i_start = _upd_sh.find("systemctl start hivemind.service")
check("update.sh: systemd flow stops, runs as the service user, restarts in order",
      0 < _i_stop < _i_run < _i_start and "HIVEMIND_UPDATE_AS_SERVICE=1" in _upd_sh
      and "unit-info --base" in _upd_sh)
check("update.sh: service restart only after a successful update",
      "hivemind.service was left STOPPED" in _upd_sh)
check("update.sh: the self-swap stays the LAST line",
      _upd_sh.rstrip("\n").splitlines()[-1].startswith('if [ -f "$SCRIPT_DIR/.update_new.sh" ]'))
check("updater: no hardcoded .bat names / backslash paths in shared messages",
      "{bk}\\\\" not in _upd_py and 'print("    update.bat ' not in _upd_py
      and "_UPD_CMD" in _upd_py and "_SEP" in _upd_py)
with mock.patch.object(UPD, "_IS_WIN", False), \
     mock.patch.object(UPD, "_systemd_unit_runs", return_value=True):
    _hint_sd = " ".join(UPD._stop_instance_hint(_tmp))
with mock.patch.object(UPD, "_IS_WIN", False), \
     mock.patch.object(UPD, "_systemd_unit_runs", return_value=False):
    _hint_local = " ".join(UPD._stop_instance_hint(_tmp))
check("updater: Linux stop hint names the service for systemd installs",
      "hivemind.service" in _hint_sd and "sudo" in _hint_sd)
check("updater: Linux stop hint names the terminal for local installs",
      "Ctrl+C" in _hint_local and "console window" not in _hint_local)
check("updater: Linux refreshes an existing desktop entry after an update",
      "refresh_desktop_entry(base)" in _upd_py
      and "write_desktop_entries(base, refresh_only=True)" in _upd_py)
_de_new = _tmp / "never.desktop"
LIT.write_desktop_entries(_tmp, refresh_only=True, paths=[_de_new])
check("desktop refresh never creates an entry the user declined", not _de_new.exists())

sys.exit(h.finish("linux_install_tools"))
