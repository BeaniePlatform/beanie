"""Safe, lightweight Markdown-to-HTML renderer for assistant replies.

Every text span is HTML-escaped before any markup tag is emitted, so raw HTML
and script tags in assistant output are never interpreted by the browser.
Supported syntax: fenced code blocks, pipe tables, unordered bullet lists,
paragraphs, inline `code`, and **bold** text.
"""

from __future__ import annotations

import html
import re

from markupsafe import Markup

_INLINE_TOKEN = re.compile(r"(`[^`\n]+`|\*\*(?=\S)(.+?)(?<=\S)\*\*)")
_BULLET = re.compile(r"^\s*[-*]\s+(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def _inline(text: str) -> str:
    """Render escaped inline Markdown (`code` and **bold**)."""
    parts: list[str] = []
    pos = 0
    for match in _INLINE_TOKEN.finditer(text):
        if match.start() > pos:
            parts.append(html.escape(text[pos : match.start()], quote=True))
        token = match.group(0)
        if token.startswith("`"):
            code_body = html.escape(token[1:-1], quote=True)
            parts.append(f"<code>{code_body}</code>")
        else:
            bold_body = html.escape(match.group(2), quote=True)
            parts.append(f"<strong>{bold_body}</strong>")
        pos = match.end()
    if pos < len(text):
        parts.append(html.escape(text[pos:], quote=True))
    return "".join(parts)


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_header(lines: list[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    header = lines[index].strip()
    separator = lines[index + 1].strip()
    return "|" in header and bool(_TABLE_SEP.match(separator))


def render_markdown(text: str) -> Markup:
    """Render assistant reply Markdown into safe, escaped HTML `Markup`."""
    if not text:
        return Markup("")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[str] = []
    i = 0
    total = len(lines)
    while i < total:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("```"):
            i += 1
            code_lines: list[str] = []
            while i < total and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < total and lines[i].strip().startswith("```"):
                i += 1
            escaped = html.escape("\n".join(code_lines), quote=True)
            blocks.append(
                f'<pre class="chat-code"><code>{escaped}</code></pre>'
            )
            continue
        if _is_table_header(lines, i):
            headers = _split_table_row(lines[i])
            i += 2
            body_rows: list[list[str]] = []
            while i < total and lines[i].strip() and "|" in lines[i]:
                body_rows.append(_split_table_row(lines[i]))
                i += 1
            head_cells = "".join(f"<th>{_inline(h)}</th>" for h in headers)
            rows_html = []
            for row in body_rows:
                padded = row[: len(headers)] + [""] * max(
                    0, len(headers) - len(row)
                )
                cells = "".join(f"<td>{_inline(c)}</td>" for c in padded)
                rows_html.append(f"<tr>{cells}</tr>")
            blocks.append(
                '<table class="chat-table">'
                f"<thead><tr>{head_cells}</tr></thead>"
                f"<tbody>{''.join(rows_html)}</tbody>"
                "</table>"
            )
            continue
        bullet_match = _BULLET.match(line)
        if bullet_match is not None:
            items: list[str] = []
            while i < total:
                matched = _BULLET.match(lines[i])
                if matched is None:
                    break
                items.append(f"<li>{_inline(matched.group(1))}</li>")
                i += 1
            blocks.append(f'<ul class="chat-md-list">{"".join(items)}</ul>')
            continue
        para_lines: list[str] = []
        while i < total:
            cur = lines[i]
            cur_stripped = cur.strip()
            if (
                not cur_stripped
                or cur_stripped.startswith("```")
                or _BULLET.match(cur) is not None
                or _is_table_header(lines, i)
            ):
                break
            para_lines.append(_inline(cur))
            i += 1
        blocks.append(f"<p>{'<br>'.join(para_lines)}</p>")
    return Markup("".join(blocks))
