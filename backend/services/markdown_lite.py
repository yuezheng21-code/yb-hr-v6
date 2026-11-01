"""A small, dependency-free Markdown → HTML converter for the knowledge base (docs/*.md).

Supports what the operating manuals use: # … #### headings (with ids for a table of contents), paragraphs,
**bold**, *italic*, `code`, [links](url), bullet and numbered lists (one level of nesting), pipe tables,
> quotes, --- rules, ``` fenced code. Everything is HTML-escaped first, so a document can never inject markup.
"""
from __future__ import annotations

import html
import re

_INLINE = [
    (re.compile(r"`([^`]+)`"), r"<code>\1</code>"),
    (re.compile(r"\*\*(.+?)\*\*"), r"<b>\1</b>"),
    (re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])"), r"<i>\1</i>"),
    (re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+|/[^\s)]*|#[^\s)]+)\)"), r'<a href="\2" target="_blank" rel="noopener">\1</a>'),
]
_HEADING = re.compile(r"^(#{1,4})\s+(.*)$")
_BULLET = re.compile(r"^(\s*)[-*•]\s+(.*)$")
_NUMBER = re.compile(r"^(\s*)\d+[.)]\s+(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _inline(text: str) -> str:
    out = html.escape(text, quote=False)
    for rx, repl in _INLINE:
        out = rx.sub(repl, out)
    return out


def slug(text: str, used: set[str]) -> str:
    base = re.sub(r"[^\w一-鿿-]+", "-", text.strip()).strip("-").lower() or "s"
    s, n = base, 2
    while s in used:
        s, n = f"{base}-{n}", n + 1
    used.add(s)
    return s


def render(md: str) -> tuple[str, list[dict]]:
    """Return (html, toc) where toc = [{level, text, id}] for h2 / h3."""
    lines = md.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    toc: list[dict] = []
    used: set[str] = set()
    i, n = 0, len(lines)
    para: list[str] = []

    def flush_para() -> None:
        if para:
            out.append(f"<p>{_inline(' '.join(x.strip() for x in para))}</p>")
            para.clear()

    while i < n:
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_para()
            code: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            out.append(f"<pre><code>{html.escape(chr(10).join(code))}</code></pre>")
            i += 1
            continue
        m = _HEADING.match(stripped)
        if m:
            flush_para()
            level, text = len(m.group(1)), m.group(2).strip()
            hid = slug(text, used)
            out.append(f'<h{level} id="{hid}">{_inline(text)}</h{level}>')
            if level in (2, 3):
                toc.append({"level": level, "text": text, "id": hid})
            i += 1
            continue
        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", stripped):
            flush_para()
            out.append("<hr>")
            i += 1
            continue
        if stripped.startswith("|") and i + 1 < n and _TABLE_SEP.match(lines[i + 1]):
            flush_para()
            cells = lambda row: [c.strip() for c in row.strip().strip("|").split("|")]  # noqa: E731
            head = cells(stripped)
            i += 2
            body: list[list[str]] = []
            while i < n and lines[i].strip().startswith("|"):
                body.append(cells(lines[i]))
                i += 1
            out.append("<table><thead><tr>" + "".join(f"<th>{_inline(c)}</th>" for c in head) + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>" for r in body) + "</tbody></table>")
            continue
        if stripped.startswith(">"):
            flush_para()
            quote: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip()[1:].strip())
                i += 1
            out.append(f"<blockquote>{_inline(' '.join(quote))}</blockquote>")
            continue
        if _BULLET.match(line) or _NUMBER.match(line):
            flush_para()
            i = _list(lines, i, out)
            continue
        if not stripped:
            flush_para()
            i += 1
            continue
        para.append(line)
        i += 1
    flush_para()
    return "\n".join(out), toc


def _list(lines: list[str], i: int, out: list[str]) -> int:
    """Render a (possibly two-level) list starting at line i; return the next line index."""
    first = _BULLET.match(lines[i]) or _NUMBER.match(lines[i])
    ordered = bool(_NUMBER.match(lines[i])) and not _BULLET.match(lines[i])
    base = len(first.group(1).expandtabs(4))
    tag = "ol" if ordered else "ul"
    items: list[str] = []
    while i < len(lines):
        m = _BULLET.match(lines[i]) or _NUMBER.match(lines[i])
        if m and len(m.group(1).expandtabs(4)) == base and (bool(_NUMBER.match(lines[i])) and not _BULLET.match(lines[i])) != ordered:
            break  # a numbered list right after a bullet list (or the reverse) is a new list
        if not m:
            if lines[i].strip() and lines[i].startswith(" " * (base + 2)) and items:  # continuation line
                items[-1] += " " + _inline(lines[i].strip())
                i += 1
                continue
            break
        indent = len(m.group(1).expandtabs(4))
        if indent > base and items:
            sub: list[str] = []
            i = _list(lines, i, sub)
            items[-1] += "".join(sub)
            continue
        if indent < base:
            break
        items.append(_inline(m.group(2)))
        i += 1
    out.append(f"<{tag}>" + "".join(f"<li>{x}</li>" for x in items) + f"</{tag}>")
    return i
