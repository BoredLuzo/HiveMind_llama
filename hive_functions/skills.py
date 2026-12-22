


from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
from pathlib import Path

from utils.file import (
    OTHER_SKILL_FOLDERS, _is_junction, is_link, is_secret_path, project_key, safe_skills_dir,
)

logger = logging.getLogger("hivemind.skills")

_FRONTMATTER_RE = re.compile(r"^\ufeff?---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n(.*)|$)", re.DOTALL)
_WIN_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


def _as_str_list(val) -> list[str]:
    if isinstance(val, str):
        s = val.strip()
        return [s] if s else []
    if isinstance(val, (list, tuple)):
        return [str(x).strip() for x in val if str(x).strip()]
    return []


def _clean_scalar(val) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\r]", "", str(val or ""))


def _default_skill() -> dict:
    return {
        "name": "", "description": "", "trigger_keywords": [],
        "trigger_paths": [], "priority": 5, "enabled": True, "auto": True,
        "source": "user", "version": "1.0.0", "body": "", "scope": "project", "_path": "",
        "model_pick": True, "foreign": False,
    }


def _load_frontmatter(raw: str):
    """YAML, or the same with the values quoted: other agents accept
    `description: Use this when: ...`, which is no valid YAML."""
    import yaml as _yaml
    try:
        return _yaml.safe_load(raw)
    except _yaml.YAMLError:
        quoted = re.sub(r"(?m)^([\w-]+):[ \t]+(?![\"'\[{|>])(.*\S)[ \t]*\r?$",
                        lambda m: f"{m[1]}: {json.dumps(m[2], ensure_ascii=False)}", raw)
        return _yaml.safe_load(quoted)


def parse_skill(text: str, path: str = "") -> dict | None:
    """Parse a skill .md file (YAML frontmatter + body)."""
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return None
    raw_fm, body = m.group(1), (m.group(2) or "")
    try:
        fm = _load_frontmatter(raw_fm) or {}
    except Exception as _e:
        logger.warning("[SKILLS] Malformed YAML frontmatter in %s: %s", path, _e)
        return None
    if not isinstance(fm, dict):
        return None
    _name = str(fm.get("name", "") or "").strip()
    if not _name and Path(path).name == "SKILL.md":
        _name = Path(path).parent.name  # folder skill (Claude format)
    if not _name:
        return None
    skill = _default_skill()
    skill["name"] = _name
    skill["description"] = str(fm.get("description", "")).strip()
    skill["trigger_keywords"] = [k.lower() for k in _as_str_list(fm.get("trigger_keywords"))]
    skill["trigger_paths"] = _as_str_list(fm.get("trigger_paths"))
    try:
        skill["priority"] = int(fm.get("priority", 5))
    except (AttributeError, TypeError, ValueError, KeyError):
        skill["priority"] = 5
    skill["enabled"] = bool(fm.get("enabled", True))
    skill["auto"] = bool(fm.get("auto", True))  # off: never by trigger, only when the model picks it
    # Claude Code's switch for "only when the user names it"
    skill["model_pick"] = fm.get("disable-model-invocation") is not True
    skill["source"] = str(fm.get("source", "user")).strip() or "user"
    skill["version"] = str(fm.get("version", "1.0.0")).strip() or "1.0.0"
    skill["body"] = body.strip()
    skill["_path"] = path
    # A skill from another tool has no HiveMind triggers: its name in the
    # prompt picks it ("pdf", "frontend design").
    skill["derived_triggers"] = not skill["trigger_keywords"] and not skill["trigger_paths"]
    if skill["derived_triggers"]:
        _spoken = re.sub(r"[-_]+", " ", _name.lower()).strip()
        skill["trigger_keywords"] = sorted({_spoken, _name.lower()})
    return skill


def _skill_dirs(workspace_root: str | Path) -> list[tuple[str, Path]]:
    """(scope, folder) of the skills a run may use, the project's first."""
    dirs = [("project", safe_skills_dir(workspace_root) if str(workspace_root or "").strip() else None),
            ("global", safe_skills_dir(None))]
    return [(scope, d) for scope, d in dirs if d is not None]


def _foreign_skill_dirs(workspace_root: str | Path) -> list[tuple[str, Path]]:
    """(scope, folder) of the skills other agents installed, the project's first."""
    ws = str(workspace_root or "").strip()
    dirs = [("project", safe_skills_dir(ws, f)) for f in OTHER_SKILL_FOLDERS if ws]
    dirs += [("global", safe_skills_dir(None, f)) for f in OTHER_SKILL_FOLDERS]
    return [(scope, d) for scope, d in dirs if d is not None]


def foreign_skill_key(path: str | Path) -> str:
    """How `skills_foreign_on` names a skill of another agent."""
    return os.path.normcase(os.path.abspath(path))


def load_skills(workspace_root: str | Path, include_disabled: bool = False) -> list[dict]:
    """HiveMind's own skills, then those of other agents. A skill of another
    agent is off until the user turns it on; that is kept in the settings, its
    files are never changed. Of two skills with one name the first one counts."""
    from core.state import settings
    foreign_on = set(settings.get("skills_foreign_on") or [])
    skills: dict[str, dict] = {}
    dirs = [(s, d, False) for s, d in _skill_dirs(workspace_root)]
    dirs += [(s, d, True) for s, d in _foreign_skill_dirs(workspace_root)]
    for _scope, _d, _foreign in dirs:
        if not _d.exists():
            continue
        try:
            _d_resolved = _d.resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        # flat HiveMind skills and folder skills (<name>/SKILL.md, Claude format)
        for _f in ([] if _foreign else sorted(_d.glob("*.md"))) + sorted(_d.glob("*/SKILL.md")):
            if is_link(_f) or is_link(_f.parent):
                continue
            try:
                _f.resolve().relative_to(_d_resolved)
                _text = _f.read_text(encoding="utf-8")
            except (OSError, ValueError):
                continue
            _skill = parse_skill(_text, str(_f))
            if _skill is None:
                continue
            _skill["scope"] = _scope
            if _foreign:
                _skill.update(foreign=True, source=_d.parent.name, auto=True,
                              enabled=foreign_skill_key(_f) in foreign_on)
            if _skill["name"] not in skills:
                skills[_skill["name"]] = _skill
    if include_disabled:
        return list(skills.values())
    return [s for s in skills.values() if s.get("enabled")]


def _glob_match(pattern: str, path: str) -> bool:
    norm = path.replace("\\", "/").lower()
    pat = pattern.replace("\\", "/").lower().strip()
    # "**/x" also means x in the project root
    if fnmatch.fnmatch(norm, pat) or fnmatch.fnmatch(norm, pat.removeprefix("**/")):
        return True
    return fnmatch.fnmatch(norm, "**/" + pat.lstrip("/"))


_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build", ".next", ".nuxt"}


def workspace_file_paths(workspace_root: str | Path, max_files: int = 200) -> list[str]:
    try:
        _root = Path(workspace_root)
        _abs_root = _root.resolve()
    except (OSError, ValueError, TypeError):
        return []
    _skip_lower = {d.lower() for d in _SKIP_DIRS}
    _out: list[str] = []
    try:
        for dirpath, dirnames, filenames in os.walk(_root, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames
                if d.lower() not in _skip_lower
                and not (Path(dirpath) / d).is_symlink()
                and not _is_junction(Path(dirpath) / d)
            )
            for fn in sorted(filenames):
                if len(_out) >= max_files:
                    return _out
                _p = Path(dirpath) / fn
                if _p.is_symlink() or _is_junction(_p):
                    continue
                try:
                    _rel = _p.resolve().relative_to(_abs_root).as_posix()
                except (OSError, ValueError):
                    continue
                _out.append(_rel)
    except OSError:
        pass
    return _out


def _files_named_in(user_input: str, workspace_root: str | Path) -> list[str]:
    """The project's files whose name is in the prompt."""
    words = {w.rstrip(".-") for w in re.findall(r"[\w.-]+", (user_input or "").lower())}
    return [f for f in workspace_file_paths(workspace_root, max_files=2000)
            if f.rsplit("/", 1)[-1].lower() in words]


def match_skills(skills: list[dict], user_input: str, accessed_paths: list[str] | None = None) -> list[dict]:
    """Deterministic matching: keywords against the prompt, paths against accessed files."""
    accessed = [str(p) for p in (accessed_paths or [])]
    user_low = (user_input or "").lower()
    matched: list[dict] = []
    for s in skills:
        if not s.get("auto", True):
            continue
        if s.get("derived_triggers"):  # a bare name: whole words only ("ui" not in "build")
            _kw_hit = any(re.search(r"\b" + re.escape(k) + r"\b", user_low) for k in s.get("trigger_keywords", []))
        else:
            _kw_hit = any(k in user_low for k in s.get("trigger_keywords", []))
        _path_hit = any(
            _glob_match(p, a)
            for p in s.get("trigger_paths", [])
            for a in accessed
        )
        if _kw_hit or _path_hit:
            matched.append(s)
    matched.sort(key=lambda s: s.get("priority", 5), reverse=True)
    return matched


SKILL_BODY_MAX_CHARS = 6000
SKILLS_BY_TRIGGER_MAX = 3


def skill_folder_note(path: str | Path) -> str:
    """Where a folder skill lives and what is next to its SKILL.md; '' for a
    skill without other files."""
    entry = Path(path)
    if entry.name != "SKILL.md":
        return ""
    files = [f for f in workspace_file_paths(entry.parent, max_files=41) if f != "SKILL.md"]
    if not files:
        return ""
    more = ", ..." if len(files) > 40 else ""
    return (f"[Skill folder: {entry.parent.as_posix()} - relative paths and ${{CLAUDE_SKILL_DIR}} "
            f"in this skill mean this folder. Files: {', '.join(files[:40])}{more}]\n")


def _skill_location(skill: dict, workspace_root: str | Path) -> str:
    """The skill's file as read_file takes it: relative, ~/ or absolute."""
    p = Path(skill.get("_path", ""))
    try:
        return p.resolve().relative_to(Path(workspace_root).resolve()).as_posix()
    except (OSError, ValueError):
        try:
            return "~/" + p.resolve().relative_to(Path.home().resolve()).as_posix()
        except (OSError, ValueError, RuntimeError):
            return p.as_posix()


def format_skill_coder(skill: dict, workspace_root: str | Path = "", can_read: bool = True) -> str:
    """A skill in full. One that is too long is read by the model itself, or
    cut in the modes without read_file."""
    head = f"### Skill: {skill['name']}\n"
    body = skill.get("body", "")
    if len(body) > SKILL_BODY_MAX_CHARS:
        if can_read:
            return (f"{head}It fits this task but is too long to show here. Before you start: "
                    f"read_file {_skill_location(skill, workspace_root)}")
        body = body[:SKILL_BODY_MAX_CHARS] + f"\n[... cut; full skill: {skill.get('_path', '')}]"
    else:
        head += "[Shown in full, no need to read its file.]\n"
    return head + skill_folder_note(skill.get("_path", "")) + body


def normalise_skill_choice(raw) -> "str | list[str]":
    """A run's skill choice: 'auto' (triggers, default), 'off', or a list of skill names."""
    if isinstance(raw, (list, tuple)):
        return [str(n).strip()[:80] for n in raw if str(n).strip()][:20]
    s = str(raw or "auto").strip().lower()
    return s if s in ("auto", "off") else "auto"


def skills_for_run(workspace_root: str | Path, choice, user_input: str) -> tuple[list[dict], list[dict]]:
    """(skills to add in full, all switched-on skills). A named list is the
    run's own choice (an automation): those skills, whatever their switches."""
    choice = normalise_skill_choice(choice)
    if choice == "off":
        return [], []
    if isinstance(choice, list):
        if not choice:
            return [], []
        every = load_skills(workspace_root, include_disabled=True)
        return [s for s in every if s["name"] in choice], []
    on = load_skills(workspace_root)
    files = (_files_named_in(user_input, workspace_root)
             if any(s["trigger_paths"] for s in on) and str(workspace_root or "").strip() else [])
    return match_skills(on, user_input, files)[:SKILLS_BY_TRIGGER_MAX], on


def chosen_skills_block(workspace_root: str | Path, choice, can_read: bool = False) -> str:
    """The skills an automation names, in full, for the modes without triggers
    (Direct, Pipeline); '' for every other choice."""
    if not isinstance(choice, list):
        return ""
    chosen, _ = skills_for_run(workspace_root, choice, "")
    if not chosen:
        return ""
    return "[Skills]\n" + "\n\n".join(
        format_skill_coder(s, workspace_root, can_read) for s in chosen) + "\n[End skills]"


SKILL_MENU_MAX_CHARS = 12000  # all descriptions together, about 3,000 tokens
SKILL_MENU_HEAD = ("[Skills: instructions for certain kinds of task. If one fits this task, your first call is "
                   "read_file on its file, before you look at the project. Then follow it.]")
# Next to the task: the list stands far above it, and a task that starts with
# "first read these files" made the model forget the list.
SKILL_REMINDER = "[Does a skill from your list fit this task? Then read its file before you write anything.]"


def format_skill_menu(skills: list[dict], workspace_root: str | Path) -> str:
    """Claude-style choice: name, description and where to read each skill.
    The model reads the one it needs with read_file (skill folders included)."""
    skills = [s for s in skills if s.get("model_pick", True)]
    if not skills:
        return ""
    # A description says when to use the skill, so it stays whole; with very
    # many skills each one gets its share.
    share = SKILL_MENU_MAX_CHARS // len(skills)
    lines = []
    for s in skills:
        desc = " ".join(str(s.get("description", "")).split())[:share]
        lines.append(f"- {s['name']}: {desc} (read_file {_skill_location(s, workspace_root)})")
    return SKILL_MENU_HEAD + "\n" + "\n".join(lines) + "\n[End skills]"


def skills_for_chat(workspace_root: str | Path, tool_folder: str | Path, choice, user_input: str,
                    model_picks: bool) -> tuple[str, str]:
    """(list for the system prompt, note before the message) in Direct. A skill
    that its trigger picks is only named: in full it would be sent again with
    every message that fits."""
    matched, on = skills_for_run(workspace_root, choice, user_input)
    menu = format_skill_menu(on, tool_folder) if model_picks else ""
    note = "".join(f"[The skill {s['name']} fits this message. Before you start: "
                   f"read_file {_skill_location(s, tool_folder)}]\n" for s in matched)
    return menu, note


def loaded_skill_files(paths) -> list[str]:
    """The skill files among the files a run has read."""
    return sorted(p for p in map(str, paths or ())
                  if re.search(r"(^|[\\/])skill\.md$|[\\/]\.hivemind[\\/]skills[\\/][^\\/]+\.md$", p, re.I))


def format_skill_planner(skill: dict) -> str:
    _desc = skill.get("description", "").replace("\n", " ").strip()
    return f"- {skill['name']}: {_desc[:200]}"


def set_skill_flag(skill_path: str, key: str, value: bool) -> bool:
    """Set a true/false field (`enabled` or `auto`) in the skill's frontmatter (UI switch)."""
    try:
        if key not in ("enabled", "auto"):
            return False
        p = Path(skill_path)
        if not p.exists() or is_link(p) or is_link(p.parent):
            return False
        text = p.read_text(encoding="utf-8")
        m = _FRONTMATTER_RE.match(text)
        if not m:
            return False
        fm_raw = m.group(1)
        body = m.group(2) or ""
        _line = f"{key}: {'true' if value else 'false'}"
        # Replace inside frontmatter only (handles yes/no/1/0/quoted/duplicate keys).
        fm_clean = re.sub(
            rf"(?mi)^{key}\s*:.*(?:\r?\n|$)",
            "",
            fm_raw,
        ).rstrip("\r\n")
        new_fm = (fm_clean + "\n" + _line) if fm_clean else _line
        new_text = "---\n" + new_fm + "\n---\n" + body
        if new_text == text:
            return True
        p.write_text(new_text, encoding="utf-8")
        return True
    except Exception as e:
        logger.warning("[SKILLS] Toggle failed for %s: %s", skill_path, e)
        return False


def skills_root(scope: str, workspace_root: str | Path) -> Path | None:
    """The skills folder of a scope: 'global' (all projects) or the project;
    None when nothing may be written there (see safe_skills_dir)."""
    return safe_skills_dir(None if scope == "global" else workspace_root)


SKILLS_ROOT_ERROR = ("the skills folder cannot be used: .hivemind or .hivemind/skills is a link, "
                     "or there is no home folder")


def delete_skill(name: str, path: str, workspace_root: str | Path) -> str:
    """Delete a listed skill: its .md file, or its whole folder when it is a
    folder with SKILL.md. Returns an error text, "" when it is gone."""
    import shutil
    # name AND path: a second click must not hit a same-named skill of the
    # other scope that only shows up now
    if not any(s["name"] == name and s.get("_path") == path
               for s in load_skills(workspace_root, include_disabled=True)):
        return f"skill '{name}' not found"
    entry = Path(path)
    roots = [d for _, d in _skill_dirs(workspace_root)]
    try:
        if entry.parent in roots:
            entry.unlink()
        elif entry.name == "SKILL.md" and entry.parent.parent in roots and not is_link(entry.parent):
            shutil.rmtree(entry.parent)
        else:
            return f"skill '{name}' not found"
    except OSError as e:
        logger.warning("[SKILLS] Delete failed for %s: %s", path, e)
        return f"could not delete it: {e.strerror or e}"
    return ""


def skill_name_taken(root: Path, slug: str) -> bool:
    """A file or folder skill of that name is there. A dangling link counts
    too: writing to it would create its target."""
    return any(os.path.lexists(p) for p in (root / f"{slug}.md", root / slug))


SKILL_IMPORT_MAX_BYTES = 20 * 1024 * 1024


def import_skill(source: str | Path, scope: str, workspace_root: str | Path) -> tuple[str, str]:
    """Copy a skill (a .md file, or a folder with SKILL.md and its files) into
    the scope's skills folder, switched off. Returns (name, error)."""
    import shutil
    raw_src = str(source or "").strip().strip('"')
    if not raw_src:
        return "", "path is required"
    try:
        src = Path(raw_src).expanduser()
    except RuntimeError as e:
        return "", f"cannot read {raw_src}: {e}"
    if is_link(src):
        return "", "the source path is a link; copy it without links"
    is_dir = src.is_dir()
    entry = src / "SKILL.md" if is_dir else src
    if is_link(entry):
        return "", "the skill file is a link; copy it without links"
    if not entry.is_file() or entry.suffix.lower() != ".md":
        return "", f"no skill found at {src} (a .md file or a folder with SKILL.md)"
    try:
        if entry.stat().st_size > SKILL_IMPORT_MAX_BYTES:
            return "", "the skill file is larger than 20 MB"
        skill = parse_skill(entry.read_text(encoding="utf-8"), str(entry))
    except (OSError, UnicodeDecodeError) as e:
        return "", f"cannot read {entry}: {e}"
    if skill is None:
        return "", f"{entry.name} has no frontmatter with a name"
    slug = _safe_skill_slug(skill["name"])
    if not slug:
        return "", "the skill name is not usable as a file name"
    root = skills_root(scope, workspace_root)
    if root is None:
        return "", SKILLS_ROOT_ERROR
    target = root / slug if is_dir else root / f"{slug}.md"
    if skill_name_taken(root, slug):
        return "", f"a skill called {slug} already exists in {root}"
    if is_dir:
        try:
            src_resolved = src.resolve()
            target_resolved = target.resolve()
            if target_resolved == src_resolved or src_resolved in target_resolved.parents:
                return "", "cannot import a folder into itself"
            total_bytes = 0
            for item in src.rglob("*"):
                if is_link(item):
                    return "", "the folder contains links; copy it without them"
                if item.name == ".git" or ".git" in item.relative_to(src).parts:
                    return "", "the folder contains a .git directory; copy it without .git"
                if item.is_file():
                    if is_secret_path(item, src):
                        return "", f"the folder contains a secret/credential file ({item.name})"
                    total_bytes += item.stat().st_size
                    if total_bytes > SKILL_IMPORT_MAX_BYTES:
                        return "", "the folder is larger than 20 MB"
                elif not item.is_dir():
                    return "", f"the folder contains an unsupported special file ({item.name})"
            shutil.copytree(src, target, symlinks=False)
        except OSError as e:
            shutil.rmtree(target, ignore_errors=True)
            return "", f"could not copy folder: {e}"
        new_entry = target / "SKILL.md"
    else:
        try:
            root.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(entry, target)
        except OSError as e:
            target.unlink(missing_ok=True)
            return "", f"could not copy file: {e}"
        new_entry = target
    if not set_skill_flag(str(new_entry), "enabled", False):
        if is_dir:
            shutil.rmtree(target, ignore_errors=True)
        else:
            target.unlink(missing_ok=True)
        return "", "could not disable the imported skill; import cancelled"
    return slug, ""


# ── Phase 2: Distillation from success patterns ────────────────────────────────


def select_skill_candidates(insights: list[dict], max_candidates: int = 3,
                            workspace: str = "") -> list[dict]:
    """Recurring, confident insights of this project (workspace) not yet made into a skill."""
    _project = project_key(workspace)


    candidates: list[dict] = []
    for ins in insights:
        if not isinstance(ins, dict):
            continue
        if ins.get("distilled_skill") or project_key(ins.get("workspace")) != _project:
            continue
        src = str(ins.get("source", ""))
        if src == "critic_fail_fix_loop":
            continue
        try:
            score = float(ins.get("relevance_score", 0) or 0)
        except (AttributeError, TypeError, ValueError, KeyError):
            score = 0.0
        try:
            merge_count = int(ins.get("merge_count", 1) or 1)
        except (AttributeError, TypeError, ValueError, KeyError):
            merge_count = 1
        # one run's note is not a habit yet, whatever type the model gave it
        if merge_count >= 2 and score >= 0.7:
            candidates.append(ins)
    candidates.sort(
        key=lambda i: (int(i.get("merge_count", 1) or 1), float(i.get("relevance_score", 0) or 0)),
        reverse=True,
    )
    return candidates[:max_candidates]


def _safe_skill_slug(name: str) -> str:
    raw = str(name or "").strip().lower().replace(" ", "-")
    slug = re.sub(r"[^a-z0-9._-]+", "-", raw)[:80].strip(".-")
    if not slug or ".." in slug:
        return ""
    if slug.split(".", 1)[0] in _WIN_RESERVED_NAMES:
        return ""
    return slug


def skill_file_exists(workspace_root: str | Path, name: str) -> bool:
    slug = _safe_skill_slug(name)
    return bool(slug) and any(skill_name_taken(d, slug) for _, d in _skill_dirs(workspace_root))


def write_skill_md(workspace_root: str | Path, skill: dict) -> bool:
    try:
        skills_dir = safe_skills_dir(workspace_root)
        if skills_dir is None:
            logger.warning("[SKILLS] Skill not written: %s", SKILLS_ROOT_ERROR)
            return False
        skills_dir.mkdir(parents=True, exist_ok=True)

        _name = _safe_skill_slug(skill.get("name", ""))
        if not _name:
            return False

        _desc = _clean_scalar(skill.get("description", "")).strip()
        _kws = [_clean_scalar(k).strip() for k in _as_str_list(skill.get("trigger_keywords"))]
        _kws = [k for k in _kws if k]
        _paths = [_clean_scalar(p).strip() for p in _as_str_list(skill.get("trigger_paths"))]
        _paths = [p for p in _paths if p]
        try:
            _priority = int(skill.get("priority", 5) or 5)
        except (AttributeError, TypeError, ValueError, KeyError):
            _priority = 5

        import yaml as _yaml
        _fm_data = {
            "name": _name,
            "description": _desc,
            "trigger_keywords": _kws,
            "trigger_paths": _paths,
            "priority": _priority,
            "enabled": bool(skill.get("enabled")),
            "source": _clean_scalar(skill.get("source", "distilled")).strip() or "distilled",
            "version": _clean_scalar(skill.get("version", "1.0.0")).strip() or "1.0.0",
        }
        _fm_text = _yaml.safe_dump(_fm_data, sort_keys=False, allow_unicode=True).rstrip("\n")

        _instructions = [_clean_scalar(i).strip() for i in _as_str_list(skill.get("instructions"))]
        _instructions = [i for i in _instructions if i]
        _anti = [_clean_scalar(a).strip() for a in _as_str_list(skill.get("anti_patterns"))]
        _anti = [a for a in _anti if a]
        _example = _clean_scalar(skill.get("example", "")).strip()

        _body = ["## Instructions"]
        _body.extend(f"- {i}" for i in _instructions)
        if _anti:
            _body.append("")
            _body.append("## Anti-Patterns (Do NOT do this)")
            _body.extend(f"- {a}" for a in _anti)
        if _example:
            _body.append("")
            _body.append("## Examples")
            _body.append("```")
            _body.append(_example)
            _body.append("```")

        _fname = skills_dir / f"{_name}.md"
        try:
            _fname.resolve().relative_to(skills_dir.resolve())
        except (OSError, ValueError):
            logger.warning("[SKILLS] Rejected skill write outside skills dir: %s", _name)
            return False
        _fname.write_text(
            "---\n" + _fm_text + "\n---\n\n" + "\n".join(_body) + "\n",
            encoding="utf-8",
        )
        return True
    except Exception as e:
        logger.warning("[SKILLS] Skill write failed: %s", e)
        return False
