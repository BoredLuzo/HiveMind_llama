


from __future__ import annotations

import fnmatch
import logging
import os
import re
from pathlib import Path

from utils.file import _is_junction, project_key

logger = logging.getLogger("hivemind.skills")

SKILLS_DIR_NAME = ".hivemind/skills"

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.DOTALL)


def _default_skill() -> dict:
    return {
        "name": "", "description": "", "trigger_keywords": [],
        "trigger_paths": [], "priority": 5, "enabled": True, "auto": True,
        "source": "user", "version": "1.0.0", "body": "", "_path": "",
    }


def parse_skill(text: str, path: str = "") -> dict | None:
    """Parse a skill .md file (YAML frontmatter + body)."""
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return None
    raw_fm, body = m.group(1), m.group(2)
    try:
        import yaml as _yaml
        fm = _yaml.safe_load(raw_fm) or {}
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
    skill["trigger_keywords"] = [str(k).strip().lower() for k in (fm.get("trigger_keywords") or []) if str(k).strip()]
    skill["trigger_paths"] = [str(p).strip() for p in (fm.get("trigger_paths") or []) if str(p).strip()]
    try:
        skill["priority"] = int(fm.get("priority", 5))
    except (AttributeError, TypeError, ValueError, KeyError):
        skill["priority"] = 5
    skill["enabled"] = bool(fm.get("enabled", True))
    skill["auto"] = bool(fm.get("auto", True))  # off: never by trigger, only when the model picks it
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


def _skill_dirs(workspace_root: str | Path) -> list[Path]:
    dirs: list[Path] = []
    try:
        dirs.append(Path(workspace_root) / SKILLS_DIR_NAME)
    except (TypeError, ValueError, RuntimeError, OSError):
        pass
    try:
        dirs.append(Path.home() / SKILLS_DIR_NAME)
    except (TypeError, ValueError, RuntimeError, OSError):
        pass
    return dirs


def load_skills(workspace_root: str | Path, include_disabled: bool = False) -> list[dict]:

    skills: dict[str, dict] = {}
    for _d in _skill_dirs(workspace_root):
        if not _d.exists():
            continue
        # flat HiveMind skills and folder skills (<name>/SKILL.md, Claude format)
        for _f in sorted(_d.glob("*.md")) + sorted(_d.glob("*/SKILL.md")):
            try:
                _text = _f.read_text(encoding="utf-8")
            except (OSError, ValueError):
                continue
            _skill = parse_skill(_text, str(_f))
            if _skill is None:
                continue
            if _skill["name"] not in skills:
                skills[_skill["name"]] = _skill
    if include_disabled:
        return list(skills.values())
    return [s for s in skills.values() if s.get("enabled")]


def _glob_match(pattern: str, path: str) -> bool:
    norm = path.replace("\\", "/").lower()
    pat = pattern.replace("\\", "/").lower().strip()
    if fnmatch.fnmatch(norm, pat):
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


def format_skill_coder(skill: dict) -> str:
    body = skill.get("body", "")
    if len(body) > SKILL_BODY_MAX_CHARS:
        body = body[:SKILL_BODY_MAX_CHARS] + f"\n[... cut; full skill: {skill.get('_path', '')}]"
    return f"### Skill: {skill['name']}\n{body}"


def normalise_skill_choice(raw) -> "str | list[str]":
    """A run's skill choice: 'auto' (triggers, default), 'off', or a list of skill names."""
    if isinstance(raw, (list, tuple)):
        return [str(n).strip()[:80] for n in raw if str(n).strip()][:20]
    s = str(raw or "auto").strip().lower()
    return s if s in ("auto", "off") else "auto"


def skills_for_run(workspace_root: str | Path, choice, user_input: str,
                   accessed_paths: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    """(skills to add in full, all switched-on skills). A named list is the
    run's own choice (an automation): those skills, whatever their switches."""
    choice = normalise_skill_choice(choice)
    if choice == "off":
        return [], []
    if isinstance(choice, list):
        every = load_skills(workspace_root, include_disabled=True)
        return [s for s in every if s["name"] in choice], []
    on = load_skills(workspace_root)
    return match_skills(on, user_input, accessed_paths), on


SKILL_MENU_MAX = 20


def format_skill_menu(skills: list[dict], workspace_root: str | Path) -> str:
    """Claude-style choice: name, description and where to read each skill.
    The model reads the one it needs with read_file (skill folders included)."""
    lines = []
    ws = Path(workspace_root)
    for s in skills[:SKILL_MENU_MAX]:
        p = Path(s.get("_path", ""))
        try:
            where = p.resolve().relative_to(ws.resolve()).as_posix()
        except (OSError, ValueError):
            try:
                where = "~/" + p.resolve().relative_to(Path.home().resolve()).as_posix()
            except (OSError, ValueError):
                where = p.as_posix()
        desc = str(s.get("description", "")).replace("\n", " ").strip()[:200]
        lines.append(f"- {s['name']}: {desc} (read_file {where})")
    if not lines:
        return ""
    return ("[Skills you can use: read a skill's file with read_file before a task it fits; "
            "files next to it (templates, scripts) are readable too]\n" + "\n".join(lines) + "\n[End skills]")


def format_skill_planner(skill: dict) -> str:
    _desc = skill.get("description", "").replace("\n", " ").strip()
    return f"- {skill['name']}: {_desc[:200]}"


def set_skill_flag(skill_path: str, key: str, value: bool) -> bool:
    """Set a true/false field (`enabled` or `auto`) in the skill's frontmatter (UI switch)."""
    try:
        p = Path(skill_path)
        if not p.exists():
            return False
        text = p.read_text(encoding="utf-8")
        if key not in ("enabled", "auto"):
            return False
        _line = f"{key}: {'true' if value else 'false'}"
        m = _FRONTMATTER_RE.match(text)
        if m and not re.search(rf"^{key}:", m.group(1), flags=re.MULTILINE | re.IGNORECASE):
            # the field is missing (skills from other tools): add it
            new_text = "---\n" + m.group(1).rstrip("\n") + "\n" + _line + "\n---\n" + m.group(2)
        else:
            new_text = re.sub(rf"^{key}:\s*(true|false)", _line,
                              text, count=1, flags=re.MULTILINE | re.IGNORECASE)
        if new_text == text:
            return text.find(_line) >= 0
        p.write_text(new_text, encoding="utf-8")
        return True
    except Exception as e:
        logger.warning("[SKILLS] Toggle failed for %s: %s", skill_path, e)
        return False


def skills_root(scope: str, workspace_root: str | Path) -> Path:
    """The skills folder of a scope: 'global' (all projects) or the project."""
    base = Path.home() if scope == "global" else Path(workspace_root)
    return base / SKILLS_DIR_NAME


SKILL_IMPORT_MAX_BYTES = 20 * 1024 * 1024


def import_skill(source: str | Path, scope: str, workspace_root: str | Path) -> tuple[str, str]:
    """Copy a skill (a .md file, or a folder with SKILL.md and its files) into
    the scope's skills folder, switched off. Returns (name, error)."""
    import shutil
    src = Path(str(source).strip().strip('"')).expanduser()
    entry = src / "SKILL.md" if src.is_dir() else src
    if not entry.is_file() or entry.suffix.lower() != ".md":
        return "", f"no skill found at {src} (a .md file or a folder with SKILL.md)"
    try:
        skill = parse_skill(entry.read_text(encoding="utf-8"), str(entry))
    except (OSError, UnicodeDecodeError) as e:
        return "", f"cannot read {entry}: {e}"
    if skill is None:
        return "", f"{entry.name} has no frontmatter with a name"
    slug = _safe_skill_slug(skill["name"])
    if not slug:
        return "", "the skill name is not usable as a file name"
    root = skills_root(scope, workspace_root)
    target = root / slug if src.is_dir() else root / f"{slug}.md"
    if target.exists() or (root / f"{slug}.md").exists() or (root / slug).exists():
        return "", f"a skill called {slug} already exists in {root}"
    if src.is_dir():
        files = [f for f in src.rglob("*") if f.is_file() and not f.is_symlink()]
        if any(_is_junction(d) or d.is_symlink() for d in src.rglob("*") if d.is_dir()):
            return "", "the folder contains links; copy it without them"
        if sum(f.stat().st_size for f in files) > SKILL_IMPORT_MAX_BYTES:
            return "", "the folder is larger than 20 MB"
        shutil.copytree(src, target, symlinks=True)
        new_entry = target / "SKILL.md"
    else:
        root.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(entry, target)
        new_entry = target
    set_skill_flag(str(new_entry), "enabled", False)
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
        is_pattern = (src == "insight_extractor:pattern") and score >= 0.7
        is_recurring = (merge_count >= 2) and score >= 0.7
        if is_pattern or is_recurring:
            candidates.append(ins)
    candidates.sort(
        key=lambda i: (int(i.get("merge_count", 1) or 1), float(i.get("relevance_score", 0) or 0)),
        reverse=True,
    )
    return candidates[:max_candidates]


def _safe_skill_slug(name: str) -> str:
    raw = str(name or "").strip().lower().replace(" ", "-")
    slug = re.sub(r"[^a-z0-9._-]+", "-", raw).strip(".-")
    if not slug or ".." in slug:
        return ""
    return slug[:80]


def skill_file_exists(workspace_root: str | Path, name: str) -> bool:
    try:
        _slug = _safe_skill_slug(name)
        if not _slug:
            return False
        for _d in _skill_dirs(workspace_root):
            _candidate = _d / f"{_slug}.md"
            try:
                _candidate.resolve().relative_to(_d.resolve())
            except (OSError, ValueError):
                continue
            if _candidate.exists():
                return True
        return False
    except Exception:
        return False


def write_skill_md(workspace_root: str | Path, skill: dict) -> bool:
    try:
        ws = Path(workspace_root)
        skills_dir = ws / SKILLS_DIR_NAME
        skills_dir.mkdir(parents=True, exist_ok=True)

        _name = _safe_skill_slug(skill.get("name", ""))
        if not _name:
            return False

        _desc = str(skill.get("description", "") or "").strip()
        _kws = [str(k) for k in (skill.get("trigger_keywords") or []) if str(k).strip()]
        _paths = [str(p) for p in (skill.get("trigger_paths") or []) if str(p).strip()]
        try:
            _priority = int(skill.get("priority", 5) or 5)
        except (AttributeError, TypeError, ValueError, KeyError):
            _priority = 5

        _fm = [
            f"name: {_name}",
            "description: |",
        ]
        for _dl in (_desc.split("\n") if _desc else [""]):
            _fm.append(f"  {_dl}".rstrip())
        _fm.append(f"trigger_keywords: [{', '.join(_kws)}]")
        _fm.append(f"trigger_paths: [{', '.join('\"' + p + '\"' for p in _paths)}]")
        _fm.append(f"priority: {_priority}")
        _fm.append(f"enabled: {'true' if skill.get('enabled') else 'false'}")
        _fm.append(f"source: {skill.get('source', 'distilled')}")
        _fm.append(f"version: {skill.get('version', '1.0.0')}")

        _instructions = [str(i) for i in (skill.get("instructions") or []) if str(i).strip()]
        _anti = [str(a) for a in (skill.get("anti_patterns") or []) if str(a).strip()]
        _example = str(skill.get("example", "") or "").strip()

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
            "---\n" + "\n".join(_fm) + "\n---\n\n" + "\n".join(_body) + "\n",
            encoding="utf-8",
        )
        return True
    except Exception as e:
        logger.warning("[SKILLS] Skill write failed: %s", e)
        return False
