#!/usr/bin/env python3
"""Collect every Chinese string the React front end can show and write them to backend/seed/ui_strings.json.

JSX text between tags, string literals and template literals are taken; `${expr}` inside a template literal
becomes {0}, {1} … so the run-time translator can match "本月在审 3 条" against "本月在审 {0} 条".
Run after adding pages: python scripts/extract_ui_strings.py (idempotent, sorted output)."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "src"
OUT = ROOT / "backend" / "seed" / "ui_strings.json"
CJK = re.compile(r"[一-鿿]")
JSX_TEXT = re.compile(r">([^<>{}]*[一-鿿][^<>{}]*)<")
LITERAL = re.compile(r"""(['"])((?:\\.|(?!\1).)*?[一-鿿](?:\\.|(?!\1).)*?)\1""")
TEMPLATE = re.compile(r"`((?:\\.|[^`])*?[一-鿿](?:\\.|[^`])*?)`", re.S)
EXPR = re.compile(r"\$\{(?:[^{}]|\{[^{}]*\})*\}")
MAX_LEN = 160


def normalize(text: str) -> str:
    text = text.replace("\\n", " ").replace("\\'", "'").replace('\\"', '"')
    text = re.sub(r"\s+", " ", text).strip()
    return text


def templated(text: str) -> str:
    n = 0
    def sub(_):
        nonlocal n
        s = "{%d}" % n
        n += 1
        return s
    return EXPR.sub(sub, text)


def collect() -> list[str]:
    out: set[str] = set()
    for f in list(SRC.rglob("*.jsx")) + list(SRC.rglob("*.js")):
        if "i18n" in f.parts:
            continue
        s = f.read_text(encoding="utf-8", errors="ignore")
        for m in JSX_TEXT.finditer(s):
            out.add(normalize(m.group(1)))
        for m in LITERAL.finditer(s):
            out.add(normalize(m.group(2)))
        for m in TEMPLATE.finditer(s):
            # a template literal may hold JSX of its own; split at tags
            for piece in re.split(r"<[^>]+>", templated(m.group(1))):
                piece = normalize(piece)
                if CJK.search(piece):
                    out.add(piece)
    cleaned = set()
    code = re.compile(r"[<>]|=>|\}\}|\{\{|className|onClick|\?\.|\|\||&&|\(\)|\bconst\b|\breturn\b|\$\{")
    for t in out:
        t = t.strip(" ：:·-—|")
        if not CJK.search(t) or len(t) > MAX_LEN or code.search(t):
            continue
        if re.search(r"\{(?!\d+\})", t):      # a JSX expression that is not one of our {n} placeholders
            continue
        if re.fullmatch(r"\{\d+\}", t):
            continue
        cleaned.add(t)
    return sorted(cleaned)


if __name__ == "__main__":
    strings = collect()
    OUT.write_text(json.dumps(strings, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"{len(strings)} strings → {OUT.relative_to(ROOT)}", file=sys.stderr)
