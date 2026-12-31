
from __future__ import annotations
import ast
import copy
import os
import re
import textwrap
from pathlib import Path

from utils.file import is_secret_path, _is_junction


_JS_TS_EXTS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
_REFERENCE_EXTS = {
    ".py", ".pyi",
    ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".java", ".kt", ".kts", ".cs",
    ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp",
    ".go", ".rs", ".rb", ".php", ".swift", ".scala",
}
_TEXT_FALLBACK_EXTS = {
    "", ".txt", ".md", ".markdown", ".rst",
    ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg",
    ".vue", ".svelte", ".astro", ".html", ".htm",
    ".css", ".scss", ".less", ".xml", ".svg",
    ".sql", ".sh", ".bash", ".bat", ".cmd", ".ps1", ".lua", ".pl",
}
_REFERENCE_SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv",
    "dist", "build", ".idea", ".vscode",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", "coverage", ".tox", ".next", ".nuxt",
}


def _detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _line_indent(line: str) -> str:
    m = re.match(r"[ \t]*", line)
    return m.group(0) if m else ""


def _python_header(lines: list[str], node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef, max_chars: int = 600) -> str:
    """The whole head of a function or class on one line, however many lines it has in the file."""
    line = lines[node.lineno - 1].strip()
    if line.endswith(":") and len(line) <= max_chars:
        try:
            ast.parse(line + "\n pass")
            return line  # as it is written there, for edit_file
        except SyntaxError:
            pass
    bare = copy.copy(node)
    bare.body, bare.decorator_list = [ast.Pass()], []
    head = ast.unparse(bare).split("\n", 1)[0]
    return head if len(head) <= max_chars else head[:max_chars] + " \u2026"


def _python_assign_header(lines: list[str], lineno: int) -> str:
    i = max(0, lineno - 1)
    if i >= len(lines):
        return ""
    raw = lines[i].rstrip("\r\n").strip()
    return re.sub(r"\s+", " ", raw)[:160]


def _iter_py_assign_names(node: ast.AST) -> list[str]:
    names: list[str] = []
    if isinstance(node, ast.Assign):
        for t in node.targets:
            if isinstance(t, ast.Name):
                names.append(t.id)
    elif isinstance(node, ast.AnnAssign):
        if isinstance(node.target, ast.Name):
            names.append(node.target.id)
    return names


def _iter_reference_files(base: Path, max_files: int, exclude_fn=None) -> list[Path]:
    if base.is_file():
        if (
            base.is_symlink()
            or _is_junction(base)
            or is_secret_path(base, base.parent)
            or (exclude_fn and exclude_fn(base))
        ):
            return []
        return [base]

    try:
        _abs_base = base.resolve()
    except (OSError, ValueError):
        return []

    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in _REFERENCE_SKIP_DIRS
            and not (Path(dirpath) / d).is_symlink()
            and not _is_junction(Path(dirpath) / d)
        )
        for fn in sorted(filenames):
            if len(files) >= max_files:
                return files
            p = Path(dirpath) / fn
            if p.is_symlink() or _is_junction(p):
                continue
            try:
                p.resolve().relative_to(_abs_base)
            except (OSError, ValueError):
                continue
            if is_secret_path(p, _abs_base) or (exclude_fn and exclude_fn(p)):
                continue
            ext = p.suffix.lower()
            if ext in _REFERENCE_EXTS or ext in _TEXT_FALLBACK_EXTS:
                files.append(p)
    return files


def _looks_like_definition_line(line: str, symbol: str, ext: str) -> bool:
    s = line.strip()
    if not s:
        return False

    esc = re.escape(symbol)
    if ext == ".py":
        return bool(re.search(rf"^(class|def|async\s+def)\s+{esc}\b", s))
    if ext in _JS_TS_EXTS:
        return bool(re.search(
            rf"^(?:export\s+)?(?:default\s+)?(?:class|function|const|let|var|interface|type)\s+{esc}\b",
            s,
        ))
    if ext in {".java", ".kt", ".kts", ".cs", ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".go", ".rs", ".swift", ".scala"}:
        return bool(re.search(rf"\b(class|struct|interface|enum|fn|func|def)\b.*\b{esc}\b", s))
    return False


def find_references_report(path_or_root: str | Path, symbol: str, max_items: int = 160,
                           max_files: int = 1200, exclude_fn=None) -> str:
    """
    Lightweight LSP-like reference finder.

    Scans source files and returns compact hits with line numbers, tagged as
    definition/use via language heuristics.
    """
    base = Path(path_or_root)
    target = (symbol or "").strip()
    if not target:
        return "[find_references error: symbol is empty]"
    if not re.match(r"^[A-Za-z_$][A-Za-z0-9_$\.]*$", target):
        return f"[find_references error: invalid symbol '{target}']"
    if not base.exists():
        return f"[find_references error: path not found: {base}]"

    short = target.split(".")[-1]
    exact_pat = re.compile(re.escape(target))
    short_pat = re.compile(rf"\b{re.escape(short)}\b")

    files = _iter_reference_files(base, max_files=max(1, int(max_files)),
                                  exclude_fn=exclude_fn)
    if not files:
        return f"[references] symbol={target}\n(no source files found under {base})"

    max_items = max(20, min(2000, int(max_items or 160)))
    out: list[str] = [f"[references] symbol={target} root={base}"]
    hits = 0
    scanned = 0

    for fp in files:
        if hits >= max_items:
            break
        scanned += 1
        try:
            text = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        ext = fp.suffix.lower()
        lines = text.splitlines()
        for lineno, raw in enumerate(lines, 1):
            if hits >= max_items:
                break

            line = raw.strip()
            if not line:
                continue

            has_exact = bool(exact_pat.search(line))
            has_short = bool(short_pat.search(line))
            if not has_exact and not has_short:
                continue

            if target != short and not has_exact and _looks_like_definition_line(line, short, ext) is False:
                # Qualified symbols should prefer exact hits; allow short-form only for definitions.
                continue

            kind = "def" if _looks_like_definition_line(line, short, ext) else "use"
            try:
                rel = fp.relative_to(base)
            except (ValueError, TypeError, AttributeError):
                rel = fp
            snippet = re.sub(r"\s+", " ", line).strip()[:220]
            out.append(f"{kind} {rel}:{lineno}: {snippet}")
            hits += 1

    if hits == 0:
        out.append("(no references found)")
    if len(files) >= max_files:
        out.append(f"(NOT searched: everything after the first {max_files} files - pass a narrower path)")
    out.append(f"[summary] files_scanned={scanned} hits={hits}")
    return "\n".join(out)


def _python_signatures(path: Path, text: str, max_items: int) -> str:
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        return f"[get_signatures error: Python parse failed in {path} at line {e.lineno}: {e.msg}]"

    lines = text.splitlines(keepends=True)
    out: list[str] = [f"[signatures] {path}", "language=python"]
    count = 0

    for node in tree.body:
        if count >= max_items:
            break

        if isinstance(node, ast.ClassDef):
            header = _python_header(lines, node)
            out.append(f"class {node.name} @L{node.lineno}: {header}")
            count += 1
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if count >= max_items:
                        break
                    c_header = _python_header(lines, child)
                    out.append(f"  method {node.name}.{child.name} @L{child.lineno}: {c_header}")
                    count += 1
                elif isinstance(child, (ast.Assign, ast.AnnAssign)):
                    for var_name in _iter_py_assign_names(child):
                        if count >= max_items:
                            break
                        v_header = _python_assign_header(lines, child.lineno)
                        out.append(f"  variable {node.name}.{var_name} @L{child.lineno}: {v_header}")
                        count += 1

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            header = _python_header(lines, node)
            out.append(f"function {node.name} @L{node.lineno}: {header}")
            count += 1

        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for var_name in _iter_py_assign_names(node):
                if count >= max_items:
                    break
                v_header = _python_assign_header(lines, node.lineno)
                out.append(f"variable {var_name} @L{node.lineno}: {v_header}")
                count += 1

    if count == 0:
        out.append("(no classes/functions/variables found)")
    return "\n".join(out)


def _js_ts_signatures(path: Path, text: str, max_items: int) -> str:
    lines = text.splitlines()
    out: list[str] = [f"[signatures] {path}", "language=js-ts-heuristic"]
    count = 0

    class_re = re.compile(r"^(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)")
    fn_re = re.compile(r"^(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)")
    arrow_re = re.compile(r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(([^)]*)\)\s*=>")
    fnexpr_re = re.compile(r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?function\s*\(([^)]*)\)")
    proto_re = re.compile(
        r"^([A-Za-z_$][\w$]*)\.prototype\.([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\s*\(([^)]*)\)|\(([^)]*)\)\s*=>)"
    )
    export_assign_re = re.compile(
        r"^((?:window|globalThis|self)\.[A-Za-z_$][\w$.]*|module\.exports(?:\.[A-Za-z_$][\w$.]*)?|exports\.[A-Za-z_$][\w$.]*)\s*="
    )
    iife_re = re.compile(r"^\(?\s*(?:async\s+)?(?:function\s*\([^)]*\)|\([^)]*\)\s*=>)\s*\{")
    var_re = re.compile(r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\b")
    method_re = re.compile(
        r"^(?:(?:public|private|protected|static|readonly|async|get|set)\s+)*"
        r"([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*(?::[^\{]+)?\{?"
    )

    keywords = {"if", "for", "while", "switch", "catch", "with", "return"}
    brace_level = 0
    top_level = 0
    active_class: str | None = None
    class_base_level: int = -1

    for idx, raw in enumerate(lines, 1):
        if count >= max_items:
            break
        stripped = raw.strip()
        if not stripped or stripped.startswith("//"):
            brace_level += raw.count("{") - raw.count("}")
            if brace_level == 0:
                top_level = 0
            continue

        if brace_level == 0 and iife_re.match(stripped):
            top_level = 1

        m_class = class_re.match(stripped)
        if m_class:
            cls = m_class.group(1)
            out.append(f"class {cls} @L{idx}: {stripped[:220]}")
            count += 1
            active_class = cls
            class_base_level = brace_level

        inside_class = active_class is not None and brace_level > class_base_level
        if inside_class and count < max_items:
            m_method = method_re.match(stripped)
            if m_method:
                m_name = m_method.group(1)
                if m_name not in keywords:
                    out.append(f"  method {active_class}.{m_name} @L{idx}: {stripped[:220]}")
                    count += 1

        if brace_level <= top_level and count < max_items:
            m_fn = fn_re.match(stripped)
            if m_fn:
                out.append(f"function {m_fn.group(1)} @L{idx}: {stripped[:220]}")
                count += 1
            else:
                m_proto = proto_re.match(stripped)
                if m_proto:
                    out.append(f"method {m_proto.group(1)}.{m_proto.group(2)} @L{idx}: {stripped[:220]}")
                    count += 1
                else:
                    m_arrow = arrow_re.match(stripped)
                    if m_arrow:
                        out.append(f"function {m_arrow.group(1)} @L{idx}: {stripped[:220]}")
                        count += 1
                    else:
                        m_fnexpr = fnexpr_re.match(stripped)
                        if m_fnexpr:
                            out.append(f"function {m_fnexpr.group(1)} @L{idx}: {stripped[:220]}")
                            count += 1
                        else:
                            m_exp = export_assign_re.match(stripped)
                            if m_exp:
                                out.append(f"variable {m_exp.group(1)} @L{idx}: {stripped[:220]}")
                                count += 1
                            else:
                                m_var = var_re.match(stripped)
                                if m_var:
                                    out.append(f"variable {m_var.group(1)} @L{idx}: {stripped[:220]}")
                                    count += 1

        brace_level += raw.count("{") - raw.count("}")
        if brace_level <= 0:
            brace_level = 0
            top_level = 0
        if active_class is not None and brace_level <= class_base_level:
            active_class = None
            class_base_level = -1

    if count == 0:
        out.append("(no classes/functions/variables found)")
    return "\n".join(out)


def _compact_file_outline(root: Path, fp: Path, max_per_file: int = 10) -> str | None:
    try:
        st = fp.stat()
    except OSError:
        return None
    rel = fp.relative_to(root).as_posix() if fp.is_relative_to(root) else fp.as_posix()
    if st.st_size > 512 * 1024:
        return f"### {rel} (~{st.st_size // 1024} KB — skipped large file; use read_file with start_line/end_line)"
    try:
        text = fp.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    sample = text[:512]
    if sample and (sum(1 for c in sample if ord(c) == 0 or (ord(c) < 32 and c not in "\n\r\t")) / len(sample)) > 0.10:
        return None
    n_lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    ext = fp.suffix.lower()
    if ext == ".py":
        rep = _python_signatures(fp, text, max_items=max(20, max_per_file * 2))
    elif ext in _JS_TS_EXTS:
        rep = _js_ts_signatures(fp, text, max_items=max(20, max_per_file * 2))
    elif ext in _REFERENCE_EXTS:
        rep_lines = []
        generic_re = re.compile(
            r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:export\s+|async\s+|static\s+|final\s+|abstract\s+)*"
            r"(?:class|def|function|fn|func|struct|enum|trait|interface|type)\s+[A-Za-z_]"
        )
        for idx, line in enumerate(text.splitlines(), 1):
            if generic_re.search(line):
                rep_lines.append(f"L{idx}: {line.strip()[:120]}")
                if len(rep_lines) >= max_per_file:
                    break
        rep = "\n".join(rep_lines)
    else:
        return f"### {rel} ({n_lines}L)"

    items: list[str] = []
    for ln in rep.splitlines():
        s = ln.strip()
        if not s or s.startswith("[signatures]") or s.startswith("language=") or s.startswith("(no "):
            continue
        if ": " in s:
            head, tail = s.split(": ", 1)
            m_par = re.search(r"(\([^)]*\))", tail)
            if m_par and not head.lstrip().startswith("variable "):
                par = re.sub(r"\s+", " ", m_par.group(1)).strip()
                if len(par) > 48:
                    par = par[:45].rstrip(", ") + "…)"
                if " @L" in head:
                    pfx, loc = head.rsplit(" @L", 1)
                    s = f"{pfx}{par} @L{loc}"
                else:
                    s = f"{head}{par}"
            else:
                s = head
        items.append(s[:100])
        if len(items) >= max_per_file:
            break
    if not items:
        return f"### {rel} ({n_lines}L)"
    return f"### {rel} ({n_lines}L)\n  " + "\n  ".join(items)


def get_directory_signatures_report(
    dirpath: str | Path,
    max_items: int = 400,
    *,
    offset: int = 0,
    char_cap: int = 16000,
    exclude_fn=None,
) -> str:
    p = Path(dirpath)
    if not p.exists():
        return f"[get_signatures error: path not found: {p}]"
    if not p.is_dir():
        return get_signatures_report(p, max_items=max_items)
    all_files = _iter_reference_files(p, max_files=3000, exclude_fn=exclude_fn)
    total = len(all_files)
    if total == 0:
        return f"[directory signatures] {p} — (no source/text files found)"
    off = max(0, int(offset or 0))
    if off >= total:
        return (
            f"[directory signatures] {p} — offset {off} is at/past total files ({total}). "
            "All files in this directory have been listed."
        )
    page_max_files = max(10, min(200, int(max_items or 120)))
    budget = max(800, int(char_cap or 16000))
    footer_reserve = 260
    body_cap = max(240, budget - footer_reserve - 80)
    blocks: list[str] = []
    used_chars = 0
    idx = off
    while idx < total and len(blocks) < page_max_files:
        fp = all_files[idx]
        entry = _compact_file_outline(p, fp)
        idx += 1
        if entry is None:
            continue
        if len(entry) > body_cap:
            entry = entry[: max(120, body_cap - 24)].rstrip() + "\n  …"
        add_len = len(entry) + (1 if blocks else 0)
        if blocks and (used_chars + add_len > body_cap):
            idx -= 1
            break
        blocks.append(entry)
        used_chars += add_len

    header = f"[directory signatures] {p} (files {off + 1}-{idx} of {total})"
    body = "\n".join(blocks) if blocks else "(no readable text files in this slice)"
    if idx < total:
        rem = total - idx
        footer = (
            f"\n[more files: {rem} remaining — call get_signatures(path='{p.as_posix()}', offset={idx}) "
            "for the next batch, or read_file(path=..., paths=[...]) on target files]"
        )
    else:
        footer = f"\n[end of directory signatures: all {total} files covered]"
    return f"{header}\n{body}{footer}"


def get_signatures_report(filepath: str | Path, max_items: int = 400, *, char_cap: int = 0) -> str:
    p = Path(filepath)
    if not p.exists():
        return f"[get_signatures error: file not found: {p}]"
    if p.is_dir():
        return get_directory_signatures_report(p, max_items=max_items, char_cap=char_cap or 16000)
    if not p.is_file():
        return f"[get_signatures error: not a file: {p}]"

    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return f"[get_signatures error: {e}]"

    ext = p.suffix.lower()
    if ext == ".py":
        raw_rep = _python_signatures(p, text, max_items=max(20, int(max_items)))
    elif ext in _JS_TS_EXTS:
        raw_rep = _js_ts_signatures(p, text, max_items=max(20, int(max_items)))
    else:
        lines = text.splitlines()
        out = [f"[signatures] {p}", f"language=generic({ext or 'unknown'})"]
        count = 0
        generic_re = re.compile(r"^\s*(class|def|async\s+def|function)\b")
        for idx, line in enumerate(lines, 1):
            if generic_re.search(line):
                out.append(f"L{idx}: {line.strip()[:220]}")
                count += 1
                if count >= max(20, int(max_items)):
                    break
        if count == 0:
            out.append("(no signatures found for this extension)")
        raw_rep = "\n".join(out)

    budget = int(char_cap or 0)
    if budget <= 0 or len(raw_rep) <= budget:
        return raw_rep
    rep_lines = raw_rep.splitlines()
    total_syms = max(0, len(rep_lines) - 2)
    footer_probe = (
        f"\n[signatures truncated at {total_syms}/{total_syms} items ({budget} char budget) — "
        "use read_file(start_line=..., end_line=...) or search_code for remaining symbols]"
    )
    body_budget = max(200, budget - len(footer_probe) - 16)
    kept: list[str] = []
    used = 0
    for ln in rep_lines:
        add_n = len(ln) + (1 if kept else 0)
        if len(kept) >= 2 and (used + add_n > body_budget):
            break
        kept.append(ln[: max(80, body_budget)] if not kept else ln)
        used += len(kept[-1]) + (1 if len(kept) > 1 else 0)
    shown_syms = max(0, len(kept) - 2)
    footer = (
        f"\n[signatures truncated at {shown_syms}/{total_syms} items ({budget} char budget) — "
        "use read_file(start_line=..., end_line=...) or search_code for remaining symbols]"
    )
    res = "\n".join(kept) + footer
    return res[:budget] if len(res) > budget else res


def _find_python_target(tree: ast.Module, target_type: str, target_name: str) -> tuple[ast.AST | None, str, str]:
    target_type = (target_type or "").strip().lower()
    target_name = (target_name or "").strip()

    if target_type not in {"function", "class", "variable"}:
        return None, "", "[edit_ast error: target_type must be one of function|class|variable]"
    if not target_name:
        return None, "", "[edit_ast error: target_name is empty]"

    want_qualified = "." in target_name
    candidates: list[tuple[ast.AST, str]] = []

    def _match_name(actual: str) -> bool:
        if want_qualified:
            return actual == target_name
        short = actual.split(".")[-1]
        return short == target_name

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            if target_type == "class" and _match_name(node.name):
                candidates.append((node, node.name))

            for child in node.body:
                if target_type == "function" and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qual = f"{node.name}.{child.name}"
                    if _match_name(qual):
                        candidates.append((child, qual))
                if target_type == "variable" and isinstance(child, (ast.Assign, ast.AnnAssign)):
                    for var_name in _iter_py_assign_names(child):
                        qual = f"{node.name}.{var_name}"
                        if _match_name(qual):
                            candidates.append((child, qual))

        elif target_type == "function" and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _match_name(node.name):
                candidates.append((node, node.name))

        elif target_type == "variable" and isinstance(node, (ast.Assign, ast.AnnAssign)):
            for var_name in _iter_py_assign_names(node):
                if _match_name(var_name):
                    candidates.append((node, var_name))

    if not candidates:
        return None, "", f"[edit_ast error: target not found: {target_type} '{target_name}']"

    if len(candidates) > 1 and not want_qualified:
        choices = ", ".join(sorted(q for _, q in candidates)[:8])
        return None, "", (
            f"[edit_ast error: target '{target_name}' is ambiguous. "
            f"Use a qualified name like ClassName.{target_name}. Matches: {choices}]"
        )

    chosen, qual_name = candidates[0]
    if not hasattr(chosen, "lineno") or not hasattr(chosen, "end_lineno"):
        return None, "", "[edit_ast error: AST node has no line boundaries]"
    return chosen, qual_name, ""


def edit_ast_file(filepath: str | Path, target_type: str, target_name: str, new_code: str) -> tuple[bool, str]:
    p = Path(filepath)
    if not p.exists():
        return False, f"[edit_ast error: file not found: {p}]"
    if not p.is_file():
        return False, f"[edit_ast error: not a file: {p}]"
    if p.suffix.lower() != ".py":
        return False, (
            f"[edit_ast error: currently only .py is supported (got '{p.suffix or '(none)'}'). "
            "Use edit_file for non-Python files.]"
        )
    if not isinstance(new_code, str) or not new_code.strip():
        return False, "[edit_ast error: new_code is empty]"

    try:
        raw_bytes = p.read_bytes()
    except OSError as e:
        return False, f"[edit_ast error: failed to read file: {e}]"
    try:
        original = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as _ude:
        return False, (
            f"[TOOL_ERROR: EDIT_FILE_NOT_UTF8] File is not valid UTF-8 ({_ude}) "
            "— refusing to corrupt non-UTF-8 bytes."
        )

    try:
        tree = ast.parse(original)
    except SyntaxError as e:
        return False, f"[edit_ast error: cannot parse python file at line {e.lineno}: {e.msg}]"

    node, qual_name, err = _find_python_target(tree, target_type, target_name)
    if err:
        return False, err
    assert node is not None

    start = int(getattr(node, "lineno"))
    end = int(getattr(node, "end_lineno"))
    lines = original.splitlines(keepends=True)
    if start < 1 or end < start or end > len(lines):
        return False, "[edit_ast error: invalid node line range]"

    old_line = lines[start - 1]
    indent = _line_indent(old_line)
    normalized = textwrap.dedent(new_code).strip("\n")
    replacement_lines = normalized.split("\n")
    if indent:
        replacement_lines = [
            (indent + ln if ln.strip() else "")
            for ln in replacement_lines
        ]
    newline = _detect_newline(original)
    replacement = newline.join(replacement_lines) + newline

    patched = "".join(lines[: start - 1]) + replacement + "".join(lines[end:])

    try:
        ast.parse(patched)
    except SyntaxError as e:
        return (
            False,
            f"[edit_ast error: replacement produced invalid Python at line {e.lineno}: {e.msg}]",
        )

    tmp = p.with_suffix(p.suffix + ".tmp")
    try:
        tmp.write_text(patched, encoding="utf-8", newline="")
        tmp.replace(p)
    except (OSError, ValueError, TypeError) as e:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return False, f"[edit_ast error: failed to write file: {e}]"

    return True, f"[edit_ast: {p} replaced {target_type} {qual_name} (lines {start}-{end})]"