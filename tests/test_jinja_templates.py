"""Regression suite for all shipped LLM Jinja chat templates (`model_configs/*.jinja`).

Verifies:
1. Every `.jinja` file uses pure LF (`\n`) line endings (no raw `\r\n` injected into
   multiline `{% set ... %} ... {% endset %}` system prompt blocks).
2. Every `.jinja` file has balanced Jinja control blocks (`if`/`for`/`macro`/`set`).
3. Every `model_configs/models/*.json` profile's `chat_template` points to an existing
   `.jinja` file under `model_configs/`.
4. HiveMind's `inspect_template_reasoning` and `_TOOL_CALL_TEMPLATE_RE` detect the
   expected reasoning modes and tool-call support for every shipped template.
5. Regression guards for repaired template bugs:
   - `sharp_minicpm5_chat_template.jinja`: `bos_token` None guard, `tc.arguments is mapping`
     guard, content-block user turn handling in `last_query_index`, and XML CDATA wrapping
     for non-string JSON parameter values.
   - `chat_template_sharp_v22.5.0.jinja`, `chat_template22.5.jinja`,
     `qwen3.6_chat_template.jinja`: fence-guarded unprefixed `</think>` split,
     `[1:] | join(...)` preservation of literal `</think>` in answers, and trailing
     newline before `</function>` when `tc.arguments` is a string in XML mode.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from backend.gguf_meta import (  # noqa: E402
    _TOOL_CALL_TEMPLATE_RE,
    inspect_template_reasoning,
)
from tests._harness import Harness  # noqa: E402

h = Harness(style="summary", pad=True)
check = h.check

_TAG_RE = re.compile(r"\{%-?\s*([a-zA-Z_]+)\b(.*?)-?%\}", re.S)


def _check_block_balance(text: str) -> list[str]:
    clean = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
    stack: list[tuple[str, int]] = []
    errors: list[str] = []
    for m in _TAG_RE.finditer(clean):
        kw = m.group(1)
        rest = m.group(2).strip()
        ln = clean[: m.start()].count("\n") + 1
        if kw in ("if", "for", "macro"):
            stack.append((kw, ln))
        elif kw == "set" and "=" not in rest:
            stack.append(("set", ln))
        elif kw in ("endif", "endfor", "endmacro", "endset"):
            want = kw[3:]
            if not stack or stack[-1][0] != want:
                errors.append(f"L{ln}: unexpected {kw} (stack={stack[-2:]})")
            else:
                stack.pop()
    if stack:
        errors.append(f"unclosed blocks: {stack}")
    if clean.count("{%") != clean.count("%}"):
        errors.append("unbalanced {% / %} tags")
    return errors


def main() -> int:
    mc = ROOT / "model_configs"
    tpl_paths = sorted(mc.glob("*.jinja"))
    check("shipped model_configs/*.jinja templates exist", len(tpl_paths) >= 4, repr([p.name for p in tpl_paths]))

    for p in tpl_paths:
        raw = p.read_bytes()
        txt = raw.decode("utf-8")
        check(f"{p.name}: pure LF line endings (no CRLF)", b"\r\n" not in raw, f"crlf={raw.count(b'\\r\\n')}")
        errs = _check_block_balance(txt)
        check(f"{p.name}: balanced Jinja control blocks", not errs, repr(errs))
        check(f"{p.name}: tool-call support detected by _TOOL_CALL_TEMPLATE_RE",
              bool(_TOOL_CALL_TEMPLATE_RE.search(txt)))
        info = inspect_template_reasoning(txt)
        expected_mode = "binary" if "minicpm5" in p.name else "effort"
        check(f"{p.name}: inspect_template_reasoning reports mode={expected_mode}",
              info.get("mode") == expected_mode and info.get("supports_enable_thinking") is True,
              repr(info))

    # All model profile chat_template references resolve to existing files
    missing_refs: list[tuple[str, str]] = []
    for prof_path in sorted((mc / "models").glob("*.json")):
        ct = json.loads(prof_path.read_text(encoding="utf-8")).get("chat_template")
        if ct and not (mc / ct).is_file():
            missing_refs.append((prof_path.name, str(ct)))
    check("all model profile chat_template references exist on disk", not missing_refs, repr(missing_refs))

    # Specific bug-fix invariants: sharp_minicpm5_chat_template.jinja
    mini = (mc / "sharp_minicpm5_chat_template.jinja").read_text(encoding="utf-8")
    check("sharp_minicpm5 guards bos_token against None",
          "{%- if bos_token is defined and bos_token %}{{- bos_token }}{%- endif %}" in mini)
    check("sharp_minicpm5 guards tc.arguments with `is mapping` before .items()",
          "tc.arguments is defined and tc.arguments is mapping" in mini
          and "tc.arguments is defined and tc.arguments is string" in mini)
    check("sharp_minicpm5 handles content-block user turns in last_query_index",
          "part is mapping and part.type == 'text'" in mini and "_u_txt.startswith('<tool_response>')" in mini)
    check("sharp_minicpm5 CDATA-wraps XML-unsafe non-string JSON param values",
          "_pv_json = pv | tojson(ensure_ascii=False)" in mini
          and "'<' in _pv_json or '&' in _pv_json or '\\n' in _pv_json" in mini)
    check("sharp_minicpm5 guards unprefixed </think> split against code fences",
          "'```' not in content.split('\\n</think>')[0]" in mini)
    check("sharp_minicpm5 preserves literal </think> after first think block via [1:] | join",
          "(content.split('</think>')[1:] | join('</think>')).lstrip('\\n')" in mini)
    check("sharp_minicpm5 guards part is mapping in both last_query_index and message loop",
          mini.count("part is mapping and part.type == 'text'") >= 2)

    # Specific bug-fix invariants: Qwen/Sharp v22.5 family
    for name in ("chat_template_sharp_v22.5.0.jinja", "chat_template22.5.jinja", "qwen3.6_chat_template.jinja"):
        src = (mc / name).read_text(encoding="utf-8")
        check(f"{name}: guards unprefixed </think> split against code fences",
              "'```' not in content.split('\\n</think>')[0]" in src)
        check(f"{name}: preserves literal </think> after first think block via [1:] | join",
              "(content.split(_think_end)[1:] | join(_think_end)).lstrip('\\n')" in src
              and "(content.split(_lead_end)[1:] | join(_lead_end)).lstrip('\\n')" in src)
        check(f"{name}: ensures trailing newline before </function> for string tc.arguments",
              "_raw_args.endswith('\\n')" in src and "_raw_args ~ '\\n'" in src)

    return h.finish("jinja_templates")


if __name__ == "__main__":
    sys.exit(main())
