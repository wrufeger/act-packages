"""Markdown of the exchange page: front matter, answer-label cut and a small, safe Markdown to HTML renderer.

Standard library only, own code. Every text goes through `html.escape` before it is put into the output, so raw HTML in
the Markdown is shown as text, never as markup; a link is shown as its text followed by the URL in parentheses, never as
`<a>`. Nothing here recurses deeper than a small fixed limit and no pattern can backtrack badly: a 50 000 character
input made of one special character is rendered in linear time.
"""
from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

FRONT_MATTER_LINES = 30
MAX_QUOTE_DEPTH = 5
MAX_LIST_DEPTH = 8
MAX_EMPHASIS_DEPTH = 4
MAX_LINK_NEST = 2

_KEY_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]*)[ \t]*:[ \t]*(.*)$")
# The line that opens the answer area, in two shapes. Bold: `**Answer:**` or `**Antwort:**`, a bracketed note may sit
# before the colon (`**Antwort (A/B):**`), and a list marker may precede it (`- `, `1. `). Plain: `Answer:` or
# `Antwort:` (same optional note) only at the very start of the line, since after a list marker such a line is just
# an item that happens to begin with the word. Up to three spaces of indent in both shapes.
_ANSWER_LABEL = re.compile(
    r"^ {0,3}(?:(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)?\*\*(?:Answer|Antwort)\b[^*\n]*:\*\*"
    r"|(?:Answer|Antwort)\b(?:[ \t]*\([^)\n]*\))?:)(.*)$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*))?$")
_HR = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_QUOTE = re.compile(r"^ {0,3}>[ ]?(.*)$")
_ITEM = re.compile(r"^( *)([-*+]|\d{1,9}\.)(?:[ ]+(.*))?$")
_TABLE = re.compile(r"^ {0,3}\|")
_SPECIAL = re.compile(r"[`\[*_]")
_BACKTICKS = re.compile(r"`+")


def esc(value: str) -> str:
    return html.escape(value, quote=True)


def _lines(text: str) -> List[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def text_lines(text: str) -> List[str]:
    """The lines of a text with CRLF and CR read as one line break."""
    return _lines(text)


def untab(line: str) -> str:
    """Leading tabs become four spaces each (the rest of the line is kept)."""
    return _untab(line)


def _untab(line: str) -> str:
    """Leading tabs become four spaces each (the rest of the line is kept)."""
    if "\t" not in line:
        return line
    rest = line.lstrip(" \t")
    return line[:len(line) - len(rest)].expandtabs(4) + rest


# ---------------------------------------------------------------------------------------------------------------
# Front matter and answer label
# ---------------------------------------------------------------------------------------------------------------

def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def split_front_matter(text: str) -> Tuple[Dict[str, str], str]:
    """The `key: value` pairs of a front matter block and the rest of the text.

    The block exists only when line 1 is exactly `---` and a closing `---` line follows within the first 30 lines;
    otherwise there is no front matter and the text is returned as it is. One leading BOM (U+FEFF) is dropped first,
    from the shown text too.
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = _lines(text)
    if lines[0] != "---":
        return {}, text
    for index in range(1, min(len(lines), FRONT_MATTER_LINES)):
        if lines[index] == "---":
            meta: Dict[str, str] = {}
            for line in lines[1:index]:
                found = _KEY_LINE.match(line)
                if found:
                    meta[found.group(1).lower()] = _unquote(found.group(2).strip())
            return meta, "\n".join(lines[index + 1:])
    return {}, text


def format_created(value: str) -> str:
    """`YYYY-MM-DD HH:MM` when the value is an ISO date or time stamp, else the value as given."""
    try:
        return datetime.fromisoformat(value.strip()).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return value


def _fence_open(line: str) -> Optional[Tuple[str, int]]:
    found = _FENCE.match(line)
    if not found:
        return None
    marker, info = found.groups()
    if marker[0] == "`" and "`" in info:
        return None
    return marker[0], len(marker)


def _fence_closes(line: str, char: str, size: int) -> bool:
    stripped = line.strip()
    return len(stripped) >= size and stripped.count(char) == len(stripped) \
        and len(line) - len(line.lstrip(" ")) <= 3


def scan_fences_and_label(lines: List[str]) -> Tuple[List[bool], Optional[int]]:
    """For each line whether it lies in or on a fenced code block, plus the index of the last answer label outside one.

    `cut_answer_label` (what is shown) and the option detection both call this, so they end the question at the same line.
    """
    fenced = [False] * len(lines)
    fence: Optional[Tuple[str, int]] = None
    cut: Optional[int] = None
    for index, line in enumerate(lines):
        if fence is not None:
            fenced[index] = True
            if _fence_closes(line, fence[0], fence[1]):
                fence = None
            continue
        fence = _fence_open(line)
        if fence is not None:
            fenced[index] = True
        elif _ANSWER_LABEL.match(line):
            cut = index
    return fenced, cut


def cut_answer_label(text: str) -> str:
    """Cut the text from the last answer label (`**Answer:**`, `**Antwort:**`) outside a fenced code block."""
    lines = _lines(text)
    cut = scan_fences_and_label(lines)[1]
    return text if cut is None else "\n".join(lines[:cut])


def line_kind(line: str) -> str:
    """What a non-blank line is on its own: 'heading', 'rule', 'table', 'quote', 'item' or 'text'."""
    if _HEADING.match(line):
        return "heading"
    if _HR.match(line):
        return "rule"
    if _TABLE.match(line):
        return "table"
    if _QUOTE.match(line):
        return "quote"
    return "item" if _ITEM.match(line) else "text"


def entry_parts(markdown: str, reported_id: str) -> Tuple[str, Optional[str], str]:
    """(id for the badge, created for the badge or None, rendered HTML) of a question or todo text."""
    meta, body = split_front_matter(markdown)
    created = meta.get("created")
    return (meta.get("id") or reported_id, format_created(created) if created else None,
            render_markdown(cut_answer_label(body)))


# ---------------------------------------------------------------------------------------------------------------
# Inline
# ---------------------------------------------------------------------------------------------------------------

class _Tok:
    """A piece of inline output: finished HTML, or a run of `*` / `_` that may still become emphasis."""
    __slots__ = ("html", "depth", "char", "count")

    def __init__(self, text: str, depth: int = 0, char: str = "", count: int = 0) -> None:
        self.html, self.depth, self.char, self.count = text, depth, char, count

    def literal(self) -> str:
        return self.char * self.count if self.char else self.html


def _delimiter(out: List[_Tok], openers: Dict[str, List[int]], char: str, size: int, can_open: bool,
               can_close: bool) -> None:
    """Match a run of `size` delimiters against the openers before it; what is left is pushed on `out`."""
    stack = openers[char]
    while can_close and size > 0 and stack:
        index = stack[-1]
        opener = out[index]
        inner = out[index + 1:]
        if not inner:
            break
        depth = 1 + max(t.depth for t in inner)
        if depth > MAX_EMPHASIS_DEPTH:
            stack.clear()  # the openers below contain the same text: none of them can match either
            break
        use = 2 if opener.count >= 2 and size >= 2 else 1
        tag = "strong" if use == 2 else "em"
        body = "".join(t.literal() for t in inner)
        del out[index + 1:]
        out.append(_Tok(f"<{tag}>{body}</{tag}>", depth))
        opener.count -= use
        size -= use
        for other in openers.values():
            while other and other[-1] > index:
                other.pop()
        if opener.count == 0:
            stack.pop()
            out.pop(index)
    if size > 0:
        out.append(_Tok("", 0, char, size))
        if can_open:
            stack.append(len(out) - 1)


def inline(text: str, nest: int = 0) -> str:
    """Inline Markdown of one paragraph: code, links (as text), bold and italic; everything else is text."""
    out: List[_Tok] = []
    openers: Dict[str, List[int]] = {"*": [], "_": []}
    runs = [(m.start(), m.end() - m.start()) for m in _BACKTICKS.finditer(text)]
    run_size = dict(runs)
    closing: Dict[int, int] = {}
    latest: Dict[int, int] = {}
    for start, size in reversed(runs):
        if size in latest:
            closing[start] = latest[size]
        latest[size] = start
    mid = paren = -2  # cached positions of the next "](" and ")" (-1: none; -2: not looked up yet)
    bad_until = 0
    i, n = 0, len(text)
    while i < n:
        found = _SPECIAL.search(text, i)
        if found is None:
            out.append(_Tok(esc(text[i:])))
            break
        p = found.start()
        if p > i:
            out.append(_Tok(esc(text[i:p])))
        char = text[p]
        if char == "`":
            size = run_size[p]
            end = closing.get(p)
            if end is None:
                out.append(_Tok("`" * size))
                i = p + size
            else:
                code = text[p + size:end]
                if len(code) > 2 and code[0] == " " and code[-1] == " " and code.strip():
                    code = code[1:-1]
                out.append(_Tok(f"<code>{esc(code)}</code>"))
                i = end + size
        elif char == "[":
            i = p + 1
            link: Optional[Tuple[str, int]] = None
            if nest < MAX_LINK_NEST and p >= bad_until:
                if mid == -2 or (mid != -1 and mid < p):
                    mid = text.find("](", p)
                if mid != -1 and (paren == -2 or (paren != -1 and paren < mid + 2)):
                    paren = text.find(")", mid + 2)
                if mid != -1 and paren != -1:
                    url = text[mid + 2:paren]
                    if url and not any(c.isspace() for c in url):
                        label = inline(text[p + 1:mid], nest + 1) if mid > p + 1 else ""
                        link = (f"{label} ({esc(url)})" if label else esc(url), paren + 1)
                    else:
                        bad_until = mid + 1
            if link is None:
                out.append(_Tok("["))
            else:
                out.append(_Tok(link[0]))
                i = link[1]
        else:
            q = p
            while q < n and text[q] == char:
                q += 1
            before = text[p - 1] if p else " "
            after = text[q] if q < n else " "
            can_open, can_close = not after.isspace(), not before.isspace()
            if char == "_":
                can_open = can_open and not before.isalnum()
                can_close = can_close and not after.isalnum()
            _delimiter(out, openers, char, q - p, can_open, can_close)
            i = q
    return "".join(t.literal() for t in out)


# ---------------------------------------------------------------------------------------------------------------
# Blocks
# ---------------------------------------------------------------------------------------------------------------

def _heading_text(value: str) -> str:
    value = value.strip()
    stripped = value.rstrip("#")
    if stripped != value and (not stripped or stripped.endswith(" ")):
        return stripped.rstrip()
    return value


def _interrupts_list(line: str, qdepth: int) -> bool:
    return bool(_HEADING.match(line) or _HR.match(line) or _TABLE.match(line) or _fence_open(line)
                or (qdepth < MAX_QUOTE_DEPTH and _QUOTE.match(line)))


def _list(lines: List[str], start: int, qdepth: int) -> Tuple[str, int]:
    """One list (with nested lists) beginning at `lines[start]`; returns the HTML and the index after it."""
    out: List[str] = []
    stack: List[list] = []  # [indent, tag, text lines of the open item]
    n = len(lines)

    def emit_text(frame: list) -> None:
        if frame[2]:
            out.append(inline(" ".join(frame[2])))
            frame[2] = []

    def close_top() -> None:
        frame = stack.pop()
        emit_text(frame)
        out.append(f"</li></{frame[1]}>")

    i = start
    while i < n:
        line = _untab(lines[i])
        if not line.strip():
            j = i + 1
            while j < n and not lines[j].strip():
                j += 1
            if j >= n:
                break
            following = _untab(lines[j])
            if (_ITEM.match(following) and not _HR.match(following)) or following.startswith("  "):
                i = j
                continue
            break
        item = None if _HR.match(line) else _ITEM.match(line)
        if item is None:
            if not stack or _interrupts_list(line, qdepth):
                break
            stack[-1][2].append(line.strip())
            i += 1
            continue
        indent, marker, text = len(item.group(1)), item.group(2), (item.group(3) or "").strip()
        tag = "ol" if marker[0].isdigit() else "ul"
        attr = f' start="{int(marker[:-1])}"' if tag == "ol" and int(marker[:-1]) != 1 else ""
        while stack and stack[-1][0] > indent:
            close_top()
        if stack and stack[-1][0] == indent and stack[-1][1] != tag:
            close_top()
        if stack and (stack[-1][0] == indent or len(stack) >= MAX_LIST_DEPTH):
            emit_text(stack[-1])
            out.append("</li><li>")
            stack[-1][2] = [text] if text else []
        else:
            if stack:
                emit_text(stack[-1])
            stack.append([indent, tag, [text] if text else []])
            out.append(f"<{tag}{attr}><li>")
        i += 1
    while stack:
        close_top()
    return "".join(out), i


def _blocks(lines: List[str], qdepth: int) -> List[str]:
    out: List[str] = []
    para: List[str] = []

    def flush() -> None:
        if para:
            out.append(f"<p>{inline(' '.join(part.strip() for part in para))}</p>")
            para.clear()

    i, n = 0, len(lines)
    while i < n:
        raw = lines[i]
        line = _untab(raw)
        if not line.strip():
            flush()
            i += 1
            continue
        fence = _fence_open(line)
        if fence is not None:
            flush()
            body: List[str] = []
            i += 1
            while i < n and not _fence_closes(lines[i], fence[0], fence[1]):
                body.append(lines[i])
                i += 1
            out.append(f"<pre><code>{esc(chr(10).join(body))}</code></pre>")
            i += 1
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            level = min(len(heading.group(1)) + 2, 6)
            out.append(f"<h{level}>{inline(_heading_text(heading.group(2) or ''))}</h{level}>")
            i += 1
        elif _HR.match(line):
            flush()
            out.append("<hr>")
            i += 1
        elif _TABLE.match(line):
            flush()
            rows: List[str] = []
            while i < n and _TABLE.match(_untab(lines[i])):
                rows.append(lines[i])
                i += 1
            out.append(f"<pre>{esc(chr(10).join(rows))}</pre>")
        elif qdepth < MAX_QUOTE_DEPTH and _QUOTE.match(line):
            flush()
            inner: List[str] = []
            while i < n:
                quoted = _QUOTE.match(_untab(lines[i]))
                if not quoted:
                    break
                inner.append(quoted.group(1))
                i += 1
            out.append(f"<blockquote>{''.join(_blocks(inner, qdepth + 1))}</blockquote>")
        elif _ITEM.match(line):
            flush()
            rendered, i = _list(lines, i, qdepth)
            out.append(rendered)
        else:
            para.append(line)
            i += 1
    flush()
    return out


def render_markdown(text: str) -> str:
    """Safe HTML of a Markdown text (see the module text for what is supported)."""
    return "".join(_blocks(_lines(text), 0))
