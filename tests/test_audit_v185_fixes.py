# -*- coding: utf-8 -*-
"""Regression suite for the v1.8.4 audit P1/P2 fixes."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tests._harness import Harness  # noqa: E402

h = Harness(pad=True)
check = h.check


# ── 1. Push-guard bypass regressions ────────────────────────────────────────
from tools.handlers.exec_tools import _detect_bash_git_push  # noqa: E402

for _label, _cmd, _exp in (
    ('escaped --force in bash -c', 'bash -c "git push \\"--force\\""', (True, True)),
    ('escaped push in bash -c', 'bash -c "git \\"push\\" --force"', (True, True)),
    ('line continuation in push', 'git pu\\\nsh --force', (True, True)),
    ('combined flag bash -ec', 'bash -ec "git push --force"', (True, True)),
    ('leading redirection', '>/dev/null git push --force', (True, True)),
    ('-exec before -c', 'powershell -exec bypass -c "git push --force"', (True, True)),
    ('-exec before -command', 'pwsh -NoProfile -exec bypass -Command "git push"', (True, False)),
    ('shell named with .exe', 'bash.exe -c "git push -f"', (True, True)),
    ('cmd //c from Git Bash', 'cmd //c "git push"', (True, False)),
    ('closing backtick before the line end', 'x=`pwd`\ngit push --force', (True, True)),
    ('command after a backtick line', 'echo `date`\ngit push', (True, False)),
    ('command after a caret line', 'echo a^\ngit push', (True, False)),
    ('caret continuation', 'git push ^\n --force', (True, True)),
    ('backtick continuation', 'git push `\n --force', (True, True)),
    ('flag of another program', 'grep -c "git push" notes.txt', (False, False)),
    ('file called push', 'echo x > git push', (False, False)),
    ('force after a substitution', 'git push origin $(git branch --show-current) --force', (True, True)),
    ('substitution before push', 'git -C $(pwd) push --force', (True, True)),
    ('nested substitution', 'git push origin "$(git branch $(echo x))" -f', (True, True)),
    ('digit in a flag cluster', 'git push -4f', (True, True)),
    ('git.cmd', 'git.cmd push -f', (True, True)),
    ('bash -c --', 'bash -c -- "git push -f"', (True, True)),
    ('cmd /c without a space', 'cmd /c"git push -f"', (True, True)),
    ('backslash in the name', 'g\\it push -f', (True, True)),
    ('env -C', 'env -C . git push -f', (True, True)),
    ('env -S', 'env -S "git push -f"', (True, True)),
    ('iex', 'pwsh -c \'iex "git push -f"\'', (True, True)),
    ('powershell without -c', 'powershell "git push -f"', (True, True)),
    ('here-string for a shell', 'bash <<< "git push -f"', (True, True)),
    ('here-string for another program', 'cat <<< "git push -f"', (False, False)),
    ('shortened --mirror', 'git push --mirr origin', (True, True)),
    ('value of -o', 'git push -o +foo origin main', (True, False)),
    ('value attached to -o', 'git push -ofoo origin main', (True, False)),
    ('arguments of a script', 'bash script.sh -c "git push -f"', (False, False)),
):
    _got = _detect_bash_git_push(_cmd)
    check(f"push-guard: {_label}", _got == _exp, f"got={_got} exp={_exp} cmd={_cmd!r}")


# ── 2. Context calibration & shrink seam ────────────────────────────────────
from context.ctx_guard import rebase_shrink_calibration  # noqa: E402
import core.duo_ctx_meter as _dcm  # noqa: E402

_rpt = [13000]
_ear = [10000]
_new_real = rebase_shrink_calibration(_rpt, _ear, 5000)
check("rebase preserves measured real/est ratio (1.30x)",
      _new_real == 6500 and _rpt[0] == 6500 and _ear[0] == 5000,
      f"new={_new_real} rpt={_rpt} ear={_ear}")

_rpt0, _ear0 = [0], [0]
_new_real0 = rebase_shrink_calibration(_rpt0, _ear0, 5000)
check("rebase with no prior measurement uses 1.0x",
      _new_real0 == 5000 and _rpt0[0] == 5000 and _ear0[0] == 5000,
      f"new={_new_real0} rpt={_rpt0} ear={_ear0}")

_saved_dcm = (_dcm._decide_context_action, _dcm._evict_stale_tool_outputs, _dcm._estimate_ctx_tokens)
try:
    _dcm._decide_context_action = lambda **_kw: SimpleNamespace(action="compress", reason="threshold")
    _dcm._evict_stale_tool_outputs = lambda **_kw: 2
    _dcm._estimate_ctx_tokens = lambda _msgs: 4000
    _msgs = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "tool", "content": "c"}]
    _len_holder = [0]
    _dcm._ctx_shrink_round(
        dtool_ctx=10000, compress_threshold=6000,
        est_tokens=7000, guard_tokens=7000,
        can_compress=True, force_compress_next=False,
        total_tool_rounds=2, dtool_msgs=_msgs,
        tool_ctx_lru=SimpleNamespace(),
        coder_real_prompt_tokens=[7000], coder_est_at_real=[6500],
        recent_focus_paths=[], mask_enabled=True,
        coder_real_at_msgs_len=_len_holder,
    )
    check("ctx_shrink_round updates coder_real_at_msgs_len on mask",
          _len_holder[0] == len(_msgs), f"got={_len_holder[0]} exp={len(_msgs)}")
finally:
    (_dcm._decide_context_action, _dcm._evict_stale_tool_outputs, _dcm._estimate_ctx_tokens) = _saved_dcm


# ── 3. Direct/Duo tool alignment ────────────────────────────────────────────
from core.tool_guards import make_tool_context_compactor  # noqa: E402
from core.duo_helpers import _build_duo_coder_sys  # noqa: E402

_comp0 = make_tool_context_compactor(0, keep_recent_tools=2)
_comp_neg = make_tool_context_compactor(-100, keep_recent_tools=2)
_msgs_big = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "u"},
    {"role": "tool", "content": "x" * 10000},
    {"role": "assistant", "content": "a1"},
    {"role": "tool", "content": "t2"},
    {"role": "assistant", "content": "a2"},
    {"role": "tool", "content": "t3"},
    {"role": "assistant", "content": "a3"},
    {"role": "tool", "content": "t4"},
    {"role": "assistant", "content": "a4"},
    {"role": "tool", "content": "t5"},
]
_res0 = asyncio.run(_comp0([dict(m) for m in _msgs_big], 1))
_res_neg = asyncio.run(_comp_neg([dict(m) for m in _msgs_big], 1))
check("make_tool_compactor(0) clamps to 2048 instead of 8192",
      len(str(_res0[2]["content"])) < 10000, f"len={len(str(_res0[2]['content']))}")
check("make_tool_compactor(-100) clamps to 2048 instead of 8192",
      len(str(_res_neg[2]["content"])) < 10000, f"len={len(str(_res_neg[2]['content']))}")

_ro_ctx = SimpleNamespace(
    settings={"source": "telegram", "phone_restricted": False, "duo_coder_tool_mode": "full"},
    websearch_available=False,
    active_preset="default",
    use_learned=False,
    duo_config=SimpleNamespace(test_feedback_chunk=False, test_feedback_final=False, until_finished=False),
    get_effective_prompt_with_override=lambda *_a, **_k: "BASE",
)
_sys_ro = _build_duo_coder_sys(_ro_ctx, False, False, False, read_only=True)
_sys_rw = _build_duo_coder_sys(_ro_ctx, False, False, False, read_only=False)
check("_build_duo_coder_sys read_only=True suppresses FILE DELIVERY",
      "FILE DELIVERY:" not in _sys_ro and "FILE DELIVERY:" in _sys_rw)


# ── 4. GGUF ngram/PLE safety & glob escaping ────────────────────────────────
from backend import gguf_meta as _gm  # noqa: E402
from deploy import fetch_models as _fm  # noqa: E402
from deploy import add_model as _am  # noqa: E402
from deploy import recommend_models as _rm  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_v185_gguf_") as _td:
    _root = Path(_td)
    _sub = _root / "sub"
    _sub.mkdir()
    (_sub / "a.gguf").write_bytes(b"GGUF")
    _link = _sub / "loop"
    _symlink_ok = False
    try:
        _link.symlink_to(_root, target_is_directory=True)
        _symlink_ok = True
    except (OSError, NotImplementedError):
        pass
    if _symlink_ok:
        _gm.clear_cache()
        _cands = _gm._iter_ngram_candidates(_root)
        check("_iter_ngram_candidates handles symlink loop",
              len(_cands) == 1 and _cands[0].name == "a.gguf", f"cands={_cands}")
    else:
        check("_iter_ngram_candidates symlink test skipped (no privilege)", True)

    _gm.clear_cache()
    _aux = _root / "ple_aux.gguf"
    _aux.write_bytes(b"GGUF")
    _main = _root / "Qwen4-35B-Q4_K_M.gguf"
    _main.write_bytes(b"GGUF")
    with patch.object(_gm, "probe_auxiliary_ngram_shard",
                      side_effect=lambda p: {"split_no": 1} if p.name == "ple_aux.gguf" else None):
        _scanned = _am.scan_ggufs(_root)
        check("add_model.scan_ggufs skips auxiliary ngram/PLE shard",
              all(p.name != "ple_aux.gguf" for p in _scanned), f"scanned={_scanned}")
        _out_json = _root / "models.json"
        _fm.write_models_json(_root, out=_out_json)
        _written = json.loads(_out_json.read_text(encoding="utf-8"))
        check("fetch_models.write_models_json skips auxiliary ngram/PLE shard",
              all("ple_aux.gguf" not in str(v) for v in _written.values()), f"written={_written}")

    _glob_dir = _root / "glob"
    _glob_dir.mkdir()
    _g1 = _glob_dir / "model[q4]-00001-of-00002.gguf"
    _g2 = _glob_dir / "model[q4]-00002-of-00002.gguf"
    _g1.write_bytes(b"1" * 100)
    _g2.write_bytes(b"2" * 200)
    _total_b = _rm._gguf_total_bytes(_g1)
    check("recommend_models._gguf_total_bytes handles glob metacharacters",
          _total_b == 300, f"got={_total_b} exp=300")


# ── 5. Gateway lockfile hardening ───────────────────────────────────────────
from hivemind_gateway import main as _gwm  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_v185_lock_") as _td:
    _lp = Path(_td) / "gateway.lock"
    _lp.write_bytes(b"")
    os.utime(_lp, (time.time(), time.time()))
    with patch.object(_gwm.gw_state, "lock_path", return_value=_lp):
        _raised_init = False
        try:
            _gwm.acquire_instance_lock()
        except _gwm.StartupError:
            _raised_init = True
        check("acquire_instance_lock waits/refuses fresh 0-byte lockfile",
              _raised_init and _lp.exists(), f"raised={_raised_init} exists={_lp.exists()}")

    # stop_instance reports honestly when removal fails
    _lp2 = Path(_td) / "gateway2.lock"
    _lp2.write_text("not-json", encoding="utf-8")
    with patch.object(_gwm.gw_state, "lock_path", return_value=_lp2), \
         patch.object(_gwm, "_remove_lock_best_effort", return_value=False):
        _msg = _gwm.stop_instance()
        check("stop_instance reports honestly when lock cannot be removed",
              "could not remove" in _msg and "— removed" not in _msg, f"msg={_msg!r}")


# Two starts that both see the stale lock: exactly one may run.
import subprocess  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_v185_race_") as _td:
    _home = Path(_td)
    (_home / "gateway.lock").write_text('{"pid": 999999999, "birth": 1}', encoding="utf-8")
    _starter = (
        "import sys, time\n"
        "from hivemind_gateway import main as M, state as S\n"
        "S.lock_path = lambda: __import__('pathlib').Path(sys.argv[1]) / 'gateway.lock'\n"
        "retire = M._retire_stale_lock\n"
        "M._retire_stale_lock = lambda p: (time.sleep(float(sys.argv[2])), retire(p))\n"
        "print('ready', flush=True); sys.stdin.readline()\n"
        "try:\n    M.acquire_instance_lock(); print('got', flush=True); sys.stdin.readline()\n"
        "except M.StartupError: print('refused', flush=True)\n")
    _procs = [subprocess.Popen([sys.executable, "-c", _starter, str(_home), _delay], cwd=str(ROOT),
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
              for _delay in ("0.2", "0.7", "1.2")]  # the later ones would move a fresh lock away
    for _p in _procs:
        _p.stdout.readline()
    for _p in _procs:
        _p.stdin.write("go\n")
        _p.stdin.flush()
    _results = sorted(_p.stdout.readline().strip() for _p in _procs)
    for _p in _procs:
        _p.communicate("done\n", timeout=20)
    check("three starts on one stale lock: one runs, the others are refused",
          _results == ["got", "refused", "refused"], repr(_results))

    _lp3 = _home / "busy.lock"
    _lp3.write_text('{"pid": 1, "birth": 1}', encoding="utf-8")
    with patch.object(Path, "read_text", side_effect=PermissionError(13, "in use")):
        try:
            _rec = _gwm._read_lock_record_waiting(_lp3)
        except _gwm.StartupError as _exc:
            _rec = str(_exc)
    check("a lock that cannot be read is an error, not a stale lock", "cannot be read" in str(_rec), repr(_rec))


# ── 6. Deploy/Installer checks ──────────────────────────────────────────────
from deploy import fetch_llamacpp as _fl  # noqa: E402
from deploy import fetch_decider as _fd  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_v185_dep_") as _td:
    _d = Path(_td)
    # fetch_models: already-complete file short-circuits before disk-space check
    _done_file = _d / "model.gguf"
    _done_file.write_bytes(b"a" * 1024)
    with patch.object(_fm, "disk_space_free_gb", return_value=0.1), \
         patch.object(_fm, "_hf_lfs_sha256", return_value=""):
        _ok = _fm.download_file("owner/repo", {"path": "model.gguf", "size": 1024}, _d, auto_yes=True)
        check("fetch_models.download_file short-circuits complete file on low disk",
              _ok is True, f"ok={_ok}")

    # fetch_models: _opener.open retries transient URLError
    _attempts = {"n": 0}

    class _FakeResp:
        status = 200
        headers = {"Content-Length": "4"}
        def __enter__(self): return self
        def __exit__(self, *_a): return False
        def read(self, _n=-1):
            if self._sent:
                return b""
            self._sent = True
            return b"test"
        _sent = False

    class _FakeOpener:
        def open(self, *_a, **_k):
            _attempts["n"] += 1
            if _attempts["n"] == 1:
                raise urllib.error.URLError("transient")
            return _FakeResp()

    with patch.object(_fm.urllib.request, "build_opener", return_value=_FakeOpener()), \
         patch.object(_fm.time, "sleep", return_value=None), \
         patch.object(_fm, "disk_space_free_gb", return_value=100.0), \
         patch.object(_fm, "_hf_lfs_sha256", return_value=""):
        _ok2 = _fm.download_file("owner/repo", {"path": "retry.gguf", "size": 4}, _d, auto_yes=True)
        check("fetch_models.download_file retries transient URLError on open()",
              _ok2 is True and _attempts["n"] == 2, f"ok={_ok2} attempts={_attempts['n']}")

    # fetch_llamacpp: existing_build ignores parent path outside LLAMA_DIR
    _llama_fake = _d / "cuda-user-b99999" / "llama"
    _vul_dir = _llama_fake / "llama-b4321-bin-win-vulkan-x64"
    _vul_dir.mkdir(parents=True)
    (_vul_dir / _fl.SERVER_NAME).write_bytes(b"")
    with patch.object(_fl, "LLAMA_DIR", _llama_fake):
        _found_cuda = _fl.existing_build("cuda")
        _found_vul = _fl.existing_build("vulkan")
        check("fetch_llamacpp.existing_build ignores parent path backend/build",
              _found_cuda is None and _found_vul is not None and _found_vul[0] == 4321,
              f"cuda={_found_cuda} vul={_found_vul}")

    # fetch_decider: checks sys.executable sibling dir
    _bin_dir = _d / "venv_bin"
    _bin_dir.mkdir()
    _hf_name = "hf.exe" if os.name == "nt" else "hf"
    _hf_bin = _bin_dir / _hf_name
    _hf_bin.write_bytes(b"")
    _fake_py = _bin_dir / ("python.exe" if os.name == "nt" else "python")
    with patch.object(_fd.sys, "executable", str(_fake_py)):
        _cli = _fd._hf_cli()
        check("fetch_decider._hf_cli checks sys.executable sibling dir",
              _cli == [str(_hf_bin)], f"cli={_cli}")

    # add_model: --json skips interactive assign_agent
    _gguf_json = _d / "custom.gguf"
    _gguf_json.write_bytes(b"GGUF")
    _cfg_json = _d / "cfg.json"
    _cfg_json.write_text(json.dumps({"gguf": str(_gguf_json), "model": "custom:test"}), encoding="utf-8")
    with patch.object(_am, "assign_agent") as _mock_assign, \
         patch.object(_am, "write_models_json_entry"), \
         patch.object(_am, "save_profile", return_value=_d / "custom.json"), \
         patch.object(_am, "_persist_models_dir"), \
         patch.object(sys, "argv", ["add_model.py", str(_d), "--json", str(_cfg_json)]):
        _rc = _am.main()
        check("add_model --json skips interactive assign_agent",
              _rc == 0 and _mock_assign.call_count == 0, f"rc={_rc} calls={_mock_assign.call_count}")

# ── 6b. Removed settings disappear from an old settings.json ────────────────
import settings as _settings_mod  # noqa: E402

with tempfile.TemporaryDirectory(prefix="hm_v185_set_") as _td:
    _sf = Path(_td) / "settings.json"
    _sf.write_text(json.dumps({"max_concurrent_models": 2, "allow_cpu_offload": True,
                               "duo_websearch_timeout_fast_seconds": 9,
                               "vram_budget_gb": 11.5}), encoding="utf-8")
    with patch.object(_settings_mod, "SETTINGS_FILE", _sf):
        _loaded = _settings_mod.load_settings()
    check("settings without a reader are dropped on load, the others stay",
          _loaded.get("vram_budget_gb") == 11.5
          and not {"max_concurrent_models", "allow_cpu_offload",
                   "duo_websearch_timeout_fast_seconds"} & set(_loaded))


    # a BOM from a Windows editor is not a broken file
    _sf.write_text(json.dumps({"vram_budget_gb": 13.5}), encoding="utf-8-sig")
    with patch.object(_settings_mod, "SETTINGS_FILE", _sf):
        check("settings.json with a BOM is read", _settings_mod.load_settings().get("vram_budget_gb") == 13.5)
        # in use for a moment: the last good state, and the next call reads again
        _sf.write_text(json.dumps({"vram_budget_gb": 14.25}), encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=PermissionError(13, "in use")):
            _busy = _settings_mod.load_settings().get("vram_budget_gb")
        check("a busy settings.json never turns into cached defaults",
              _busy == 13.5 and _settings_mod.load_settings().get("vram_budget_gb") == 14.25, repr(_busy))
    _settings_mod._load_cache_key = _settings_mod._load_cache_data = None

# start_mcp.bat hands every argument over in one piece
if os.name == "nt":
    import shutil
    with tempfile.TemporaryDirectory(prefix="hm_v185_mcp_") as _td:
        _inst = Path(_td)
        (_inst / "infra").mkdir()
        (_inst / "infra" / "mcp_server.py").write_text(
            "import json, sys\nprint('ARGS', json.dumps(sys.argv[1:]))\n", encoding="utf-8")
        shutil.copy2(ROOT / "start_mcp.bat", _inst / "start_mcp.bat")
        _r = subprocess.run(f'cmd /d /s /c ""{_inst / "start_mcp.bat"}" -y --name "a & echo INJECTED" "c|d""',
                            capture_output=True, text=True, errors="replace", timeout=60,
                            env=dict(os.environ, HIVEMIND_NO_PAUSE="1"))
        _line = next((ln for ln in _r.stdout.splitlines() if ln.startswith("ARGS")), "")
        check("start_mcp.bat keeps & and | inside an argument",
              json.loads(_line[5:] or "[]")[-3:] == ["--name", "a & echo INJECTED", "c|d"], _r.stdout[-300:])


# ── 7. Shell scripts hygiene (#~/ and LF-only) ──────────────────────────────
for _sh_rel in (
    "setup_models.sh",
    "deploy/check_optionals.sh",
    "start_hivemind.sh",
    "install.sh",
    "deploy/install_linux.sh",
    "update.sh",
    "update_llama.sh",
):
    _sh_bytes = (ROOT / _sh_rel).read_bytes()
    check(f"{_sh_rel}: LF-only (no CRLF)", b"\r\n" not in _sh_bytes)
    check(f"{_sh_rel}: no broken #~/ expansion", b"#~/" not in _sh_bytes)


# ── 8. project_key idempotency (UNC & drive root) + git_push schema filter ──
from utils.file import project_key as _pk  # noqa: E402
from tools import definitions as _tdefs  # noqa: E402

if os.name == "nt":
    _unc_k = _pk(r"\\wsl$\Ubuntu\home\user\proj")
    check("project_key preserves UNC leading // and is idempotent",
          _unc_k.startswith("//wsl$/ubuntu/") and _pk(_unc_k) == _unc_k, repr(_unc_k))
    _root_k = _pk("C:\\")
    check("project_key preserves Windows drive root / and is idempotent",
          _root_k == "c:/" and _pk(_root_k) == _root_k, repr(_root_k))

with patch("settings.load_settings", return_value={
    "git_tools_enabled": "true",
    "git_username": "bot",
    "git_email": "bot@example.com",
    "git_model_push_policy": "off",
}):
    _filtered = _tdefs._filter_tools_for_mode(_tdefs._INLINE_CODING_TOOLS, mode="duo_full", settings=None)
    _fnames = {t.get("function", {}).get("name") for t in _filtered}
    check("git_push filtered out when settings=None and push policy is off in settings.json",
          "git_push" not in _fnames and "git_commit" in _fnames, repr(sorted(_fnames)))

sys.exit(h.finish("audit_v185_fixes"))
