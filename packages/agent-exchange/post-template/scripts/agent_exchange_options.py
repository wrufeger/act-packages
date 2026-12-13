"""Answer options of a question: lettered choices written into the question text become radio buttons or checkboxes.

Standard library only, pure functions. `detect` reads the Markdown of a question and returns its parts in source order:
text parts (what stays plain text) and group parts (one sub-question with its lettered options). `compose` turns a
selection plus a free text into the answer text; `read_back` takes such an answer apart again.

A line that fits none of the forms is shown unchanged, and the page offers the free-text field in every case. The
patterns are written so that no input can make them slow: a text of 50 000 characters is read in time proportional to
its length.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Dict, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple, Union

import agent_exchange_markdown as md

# ---------------------------------------------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Option:
    letter: str  # as written in the question: `b`, `C`, `a2`
    label: str  # Markdown source of the option text
    recommended: bool


@dataclass(frozen=True)
class Group:
    """One sub-question. `key` is how an answer line addresses it: a number, a short code, a position or its letter.

    `parent` is the number of the list item a sub-question with sub-options (`a1`, `a2`) sits under; it tells apart
    the same sub-question letter under several parents.
    """
    key: Optional[str]
    label: str
    options: Tuple[Option, ...]
    multiple: bool
    parent: Optional[str] = None


@dataclass(frozen=True)
class TextPart:
    markdown: str


@dataclass(frozen=True)
class GroupPart:
    group: Group


Part = Union[TextPart, GroupPart]


@dataclass(frozen=True)
class Detection:
    parts: Tuple[Part, ...]

    @property
    def groups(self) -> Tuple[Group, ...]:
        return tuple(p.group for p in self.parts if isinstance(p, GroupPart))

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.groups)


@dataclass(frozen=True)
class ReadBack:
    picks: Dict[int, Tuple[str, ...]]  # group index -> the letters chosen
    free_text: str


def fingerprint(groups: Sequence[Group]) -> str:
    """A short digest of what a form may send back: per group its key, parent, letters and multiple flag."""
    data = [[g.key, g.parent, [o.letter for o in g.options], g.multiple] for g in groups]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------------------------------------------
# Markers
# ---------------------------------------------------------------------------------------------------------------

_ID = r"([A-Za-z]\d{0,2})"
# The alternatives, in order (named groups bc, bp, ba, pl, dc): a bold letter with a colon inside (`**a:**`, possibly
# with a bracketed note `**b (x):**`); a bold letter with a closing bracket (`**a)**`, or `**a) ` opening a bold text);
# a bold letter alone, followed by a dash, a colon or a blank; a bare `a)` or `(a)` at the line start, after a blank or
# after one of `·` `;` `|` `:`; and an unbolded `A:` straight after a list dash.
_MARKER = re.compile(
    r"\*\*" + _ID.replace("(", "(?P<bc>", 1) + r"(?:[ \t]*\((?P<note>[^()\n*]{0,80})\))?:\*\*"
    r"|\*\*" + _ID.replace("(", "(?P<bp>", 1) + r"\)(?:\*\*|(?=[ \t]))"
    r"|\*\*" + _ID.replace("(", "(?P<ba>", 1) + r"\*\*(?=[ \t:\-\u2013\u2014])"
    r"|(?<![^\s\u00b7;|:])\(?" + _ID.replace("(", "(?P<pl>", 1) + r"\)(?=\s|$)"
    r"|(?:(?<=^[-*+] )|(?<=\s[-*+] ))" + _ID.replace("(", "(?P<dc>", 1) + r":(?=\s)")
_CODE_SPAN = re.compile(r"`[^`\n]*`")
_BULLET = re.compile(r"^[-*+][ \t]+")
_TRIM = " \t-\u2013\u2014\u00b7;|:,"
_CONJUNCTIONS = {"und", "oder", "bzw", "sowie", "and", "or"}
_OPTIONS_LINE = re.compile(r"(?:[-*+][ \t]+)?\*\*[ \t]*(?:Optionen|Options)[ \t]*:?[ \t]*\*\*[ \t]*:?", re.IGNORECASE)
_PAREN_ITEM = re.compile(r"^ *\d{1,9}\)(?: .*)?$")  # `1) text`: a numbered list item here, as `1. text` is
_TITLE = re.compile(r"^ {0,3}#(?:[ \t]|$)")
_HEADING_MARK = re.compile(r"^#{1,6}[ \t]+")
_MULTIPLE = re.compile(r"mehrere[ \t]+(?:m\u00f6glich|w\u00e4hlbar)|mehrfach(?:auswahl|nennung)|multiple[ \t-]choice"
                       r"|select[ \t]+all[ \t]+that[ \t]+apply", re.IGNORECASE)
_NEGATED = re.compile(r"keine[ \t]+empfehlung|nicht[ \t]+empfohlen\w*|not[ \t]+recommended", re.IGNORECASE)
_RECOMMENDED = re.compile(r"\([ \t]*empfehlung\b|empfohlen\w*|\brecommended\b", re.IGNORECASE)
# a recommendation that names an option by its letter: `(Empfehlung: a)`, `recommended: a`
_RECOMMENDS_ID = re.compile(r"(?:empfehlung|empfohlen\w*|recommended)\b[ \t]*:[ \t]*\(?([A-Za-z]\d{0,2})(?=[ \t]*(?:[)*.,;]|$))",
                            re.IGNORECASE)
_KEY_NUMBER = re.compile(r"(\d{1,4})[ \t]*[.)](?=\s|\*|$)[ \t]*(.*)$", re.DOTALL)
_KEY_WORD = re.compile(r"(?:Frage|Question)[ \t]+(\d{1,4})[ \t]*[:.)]?[ \t]*(.*)$", re.DOTALL | re.IGNORECASE)
_KEY_CODE = re.compile(r"([A-Z]{1,2}\d{1,3})(?=[\s:.)*]|$)[ \t]*[:.)]?[ \t]*(.*)$", re.DOTALL)
MAX_HEADING_LABEL = 300


class _Marker(NamedTuple):
    start: int
    end: int
    id: str  # letter, plus digits for a sub-option (`a2`)
    note: str  # what stands in the brackets of a marker like `**b (Empfehlung):**`


def _find_markers(text: str) -> List[_Marker]:
    masked = _CODE_SPAN.sub(lambda found: " " * len(found.group()), text)
    out = []
    for found in _MARKER.finditer(masked):
        ident = found.group("bc") or found.group("bp") or found.group("ba") or found.group("pl") or found.group("dc")
        out.append(_Marker(found.start(), found.end(), ident, found.group("note") or ""))
    return out


def _sequence(markers: Sequence[_Marker]) -> List[_Marker]:
    """The markers that run a, b, c ... (or A, B, C ...) without a gap from the first letter on; the rest is label text."""
    seq: List[_Marker] = []
    for marker in markers:
        if len(marker.id) != 1:
            continue
        if not seq:
            if marker.id in ("a", "A"):
                seq.append(marker)
        elif marker.id == chr(ord(seq[-1].id) + 1):
            seq.append(marker)
    return seq


def _clean(text: str) -> str:
    """Strip separators and loose asterisks from both ends of a label; a bold pair that is complete is kept."""
    out = text.strip(_TRIM)
    if out.count("**") % 2:
        if out.startswith("**"):
            out = out[2:]
        elif out.endswith("**"):
            out = out[:-2]
        else:
            out = out.replace("**", "", 1)
        out = out.strip(_TRIM)
    if out.count("*") % 2:
        out = out.strip("*").strip(_TRIM)
    return out


def _recommended_flags(entries: Sequence[Tuple[str, str, str]]) -> List[bool]:
    """Per option (letter, label, marker note) whether it is recommended.

    A recommendation that names the letter of an option of the same group marks that option, not the one whose text
    carries the remark; any other recommendation marks the option it stands in.
    """
    position = {letter.lower(): index for index, (letter, _, _) in enumerate(entries)}
    flags = [False] * len(entries)
    for index, (_, label, note) in enumerate(entries):
        for text in (f"({note})" if note else "", label):
            stripped = _NEGATED.sub(" ", text)
            named = _RECOMMENDS_ID.search(stripped)
            target = position.get(named.group(1).lower()) if named else None
            if target is not None:
                flags[target] = True
            elif _RECOMMENDED.search(stripped) or "(E)" in stripped:
                flags[index] = True
    return flags


def _labels_ok(labels: Sequence[str]) -> bool:
    """Whether every option has content; an empty one or a lone conjunction shows the letters were only named in prose."""
    return all(label and label.lower().strip(" .,;:") not in _CONJUNCTIONS for label in labels)


def _split_key(text: str) -> Tuple[Optional[str], str]:
    """Split off the key a line starts with (`1.`, `1)`, `**4. …**`, `Frage 3:` or a code like `L1`); the rest is the label."""
    rest = _BULLET.sub("", _HEADING_MARK.sub("", text.strip()), count=1).strip()
    bold = rest.startswith("**")
    body = rest[2:] if bold else rest
    for pattern in (_KEY_NUMBER, _KEY_WORD, _KEY_CODE):
        found = pattern.match(body)
        if found:
            tail = found.group(2)
            if bold:
                tail = tail[2:] if tail.startswith("**") else "**" + tail
            return found.group(1), _clean(tail)
    return None, _clean(rest)


class _Found(NamedTuple):
    anchor: int  # the first physical line the group took over: where it sits among the text parts
    key: Optional[str]
    label: str
    options: Tuple[Option, ...]
    parent: Optional[str] = None


def _make_options(text: str, seq: Sequence[_Marker], stop: int) -> Tuple[Option, ...]:
    entries = []
    for index, marker in enumerate(seq):
        end = seq[index + 1].start if index + 1 < len(seq) else stop
        entries.append((marker.id, _clean(text[marker.end:end]), marker.note))
    return tuple(Option(letter, label, flag) for (letter, label, _), flag in zip(entries, _recommended_flags(entries)))


def _one_line(text: str) -> Optional[Tuple[Optional[str], str, Tuple[Option, ...]]]:
    """A sub-question whose options all stand in one logical line: (key, label, options), or None."""
    markers = _find_markers(text)
    seq = _sequence(markers)
    if len(seq) < 2:
        return None
    options = _make_options(text, seq, len(text))
    if not _labels_ok([o.label for o in options]):
        return None
    key, label = _split_key(text[:seq[0].start])
    if key is None:
        letters = {m.id.lower() for m in seq}
        seen: Dict[str, int] = {}
        for marker in markers:
            if len(marker.id) == 1 and marker.id.lower() in letters:
                seen[marker.id.lower()] = seen.get(marker.id.lower(), 0) + 1
        if any(count >= 2 for count in seen.values()):
            return None  # one letter used twice in an unnumbered sentence: prose that names options, not a list of them
    return key, label, options


def _sub_questions(text: str) -> List[Tuple[int, str, str, Tuple[Option, ...]]]:
    """Sub-questions that carry a letter themselves and have sub-options a1, a2 ...: (position, key, label, options)."""
    markers = _find_markers(text)
    out = []
    for index, marker in enumerate(markers):
        if len(marker.id) != 1:
            continue
        stop = len(text)
        subs: List[_Marker] = []
        for position in range(index + 1, len(markers)):
            other = markers[position]
            if len(other.id) == 1:
                stop = other.start
                break
            if other.id[0] == marker.id and other.id[1:] == str(len(subs) + 1):
                subs.append(other)
        if len(subs) < 2:
            continue
        options = _make_options(text, subs, stop)
        if not _labels_ok([o.label for o in options]):
            continue
        out.append((marker.start, marker.id, _clean(text[marker.end:subs[0].start]), options))
    return out


# ---------------------------------------------------------------------------------------------------------------
# Logical lines
# ---------------------------------------------------------------------------------------------------------------

class _Logical:
    """A unit of reading: a list item with the lines indented under it, a paragraph, or a block detection skips."""
    __slots__ = ("kind", "indent", "idx", "parts", "marker_start")

    def __init__(self, kind: str, indent: int, index: int, text: str, marker_start: bool = False) -> None:
        self.kind, self.indent, self.marker_start = kind, indent, marker_start
        self.idx = [index]
        self.parts = [text]

    def add(self, index: int, text: str) -> None:
        self.idx.append(index)
        self.parts.append(text)

    def absorbs_indented(self) -> bool:
        return self.kind in ("item", "pseudo") or (self.kind == "text" and self.marker_start)

    def joined(self) -> Tuple[str, List[int]]:
        """The physical lines joined with single blanks, and for each line the offset at which it begins in that text."""
        offsets, total = [], 0
        for part in self.parts:
            offsets.append(total)
            total += len(part) + 1
        return " ".join(self.parts), offsets


def _line_kind(line: str) -> str:
    """`md.line_kind`, except that a line starting `1)` counts as a list item."""
    kind = md.line_kind(line)
    return "item" if kind == "text" and _PAREN_ITEM.match(line) else kind


def _starts_with_marker(text: str) -> bool:
    markers = _find_markers(text)
    bullet = _BULLET.match(text)
    return bool(markers) and markers[0].start == (bullet.end() if bullet else 0)


def _split(lines: Sequence[str], fenced: Sequence[bool], start: int, end: int) -> List[_Logical]:
    """Cut the searched range into units; code, quotes, tables and rules become blocks that interrupt a run of options."""
    out: List[_Logical] = []
    cur: Optional[_Logical] = None
    blank = False
    for i in range(start, end):
        line = md.untab(lines[i])
        if fenced[i]:
            out.append(_Logical("block", 0, i, ""))
            cur, blank = None, False
            continue
        if not line.strip():
            blank = True
            continue
        indent = len(line) - len(line.lstrip(" "))
        text = line.strip()
        kind = _line_kind(line) if indent < 4 or cur is None or blank else "text"
        if kind in ("heading", "quote", "table", "rule"):
            out.append(_Logical("heading" if kind == "heading" else "block", indent, i, text))
            cur, blank = None, False
            continue
        if cur is not None and cur.absorbs_indented() and indent > cur.indent:
            cur.add(i, text)
            blank = False
            continue
        if indent >= 4 and (blank or cur is None):  # four spaces of indent outside a list: code
            out.append(_Logical("block", indent, i, ""))
            cur, blank = None, False
            continue
        marker_start = _starts_with_marker(text)
        if marker_start and indent > 0:  # indented option lines under no list item: they are read as one unit
            cur = _Logical("pseudo", 0, i, text)
            out.append(cur)
        elif _line_kind(line) == "item":
            cur = _Logical("item", indent, i, text, marker_start)
            out.append(cur)
        elif cur is not None and cur.kind == "text" and not blank and not cur.marker_start and not marker_start:
            cur.add(i, text)
        else:
            cur = _Logical("text", indent, i, text, marker_start)
            out.append(cur)
        blank = False
    return out


# ---------------------------------------------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------------------------------------------

def _heading_like(text: str) -> bool:
    plain = _BULLET.sub("", _HEADING_MARK.sub("", text.strip()), count=1).strip()
    if not plain or len(plain) > MAX_HEADING_LABEL:
        return False
    wholly_bold = plain.startswith("**") and plain.endswith("**") and plain.count("**") == 2
    return wholly_bold or plain.rstrip("* ").endswith(("?", ":"))


def _line_before(logicals: Sequence[_Logical], pos: int, taken: Set[int]) -> Tuple[Optional[str], str, List[int]]:
    """The key and label of a group with one option per line, and which earlier physical lines it takes over."""
    lines: List[int] = []
    base = pos - 1

    def free(logical: _Logical) -> bool:
        return logical.kind in ("text", "item", "heading") and not taken.intersection(logical.idx)

    if base >= 0 and logicals[base].kind in ("text", "item") and not taken.intersection(logicals[base].idx) \
            and _OPTIONS_LINE.fullmatch(logicals[base].joined()[0]):
        lines += logicals[base].idx
        base -= 1
    if base < 0 or not free(logicals[base]):
        return None, "", lines
    nearest = logicals[base]
    text = nearest.joined()[0]
    key, label = _split_key(text)
    if key is not None:
        return key, label, lines + nearest.idx
    if base >= 1 and nearest.kind == "text" and free(logicals[base - 1]):
        before = logicals[base - 1]
        before_key, before_label = _split_key(before.joined()[0])
        if before_key is not None:  # a numbered line, a few explaining words, then the options: one question
            return before_key, _clean(f"{before_label} {text}"), lines + nearest.idx + before.idx
    if _heading_like(text):
        return None, label, lines + nearest.idx
    return None, "", lines


def _option_line(text: str) -> Optional[Tuple[str, str, str]]:
    """(letter, label, marker note) when a line begins with a single-letter marker, otherwise None."""
    markers = _find_markers(text)
    bullet = _BULLET.match(text)
    if not markers or markers[0].start != (bullet.end() if bullet else 0) or len(markers[0].id) != 1:
        return None
    return markers[0].id, _clean(text[markers[0].end:]), markers[0].note


def detect(markdown: str) -> Detection:
    """Split a question into text parts and option groups, in the order they stand in the source."""
    _, body = md.split_front_matter(markdown)
    lines = md.text_lines(body)
    fenced, label_at = md.scan_fences_and_label(lines)
    end = len(lines) if label_at is None else label_at
    start = 0
    for i in range(end):
        if not fenced[i] and _TITLE.match(lines[i]):
            start = i + 1  # everything up to and including the title is left alone
            break
    logicals = _split(lines, fenced, start, end)
    taken: Set[int] = set()
    found: List[_Found] = []
    run: List[Tuple[int, _Logical, Tuple[str, str, str]]] = []

    def close_run() -> None:
        nonlocal run
        members, run = run, []
        if len(members) < 2 or not _labels_ok([m[2][1] for m in members]):
            return
        key, label, extra = _line_before(logicals, members[0][0], taken)
        used = list(extra)
        for _, logical, _ in members:
            used += logical.idx
        taken.update(used)
        entries = [member[2] for member in members]
        options = tuple(Option(letter, text, flag)
                        for (letter, text, _), flag in zip(entries, _recommended_flags(entries)))
        found.append(_Found(min(used), key, label, options))

    for pos, logical in enumerate(logicals):
        if logical.kind in ("block", "heading"):
            close_run()
            continue
        text, offsets = logical.joined()
        subs = _sub_questions(text)
        if subs:
            close_run()
            first = bisect.bisect_right(offsets, subs[0][0]) - 1
            taken.update(logical.idx[first:])
            parent = _split_key(text[:subs[0][0]])[0]  # the number of the list item the sub-questions sit under
            for position, key, label, options in subs:
                found.append(_Found(logical.idx[bisect.bisect_right(offsets, position) - 1], key, label, options, parent))
            continue
        one = _one_line(text)
        if one is not None:
            close_run()
            taken.update(logical.idx)
            found.append(_Found(logical.idx[0], one[0], one[1], one[2]))
            continue
        opt = _option_line(text) if logical.marker_start and logical.indent == 0 else None
        if opt is None:
            close_run()
        elif run and opt[0] == chr(ord(run[-1][2][0]) + 1):
            run.append((pos, logical, opt))
        elif opt[0] in ("a", "A"):
            close_run()
            run = [(pos, logical, opt)]
        else:
            close_run()  # this letter does not continue the run: the line stays text
    close_run()

    found.sort(key=lambda f: f.anchor)  # stable, so several groups from one line keep their order
    keys = _assign_keys([f.key for f in found])
    groups = [Group(key, f.label, f.options, bool(_MULTIPLE.search(f.label)), f.parent) for key, f in zip(keys, found)]
    parts: List[Part] = []
    buffer: List[str] = []
    index = 0

    def flush() -> None:
        if buffer:
            parts.append(TextPart("\n".join(buffer)))
            buffer.clear()

    for i in range(end):
        while index < len(found) and found[index].anchor == i:
            flush()
            parts.append(GroupPart(groups[index]))
            index += 1
        if i not in taken:
            buffer.append(lines[i])
    flush()
    return Detection(tuple(parts))


def _assign_keys(keys: Sequence[Optional[str]]) -> List[Optional[str]]:
    """Keys for the groups: none for a lone unnumbered one, 1, 2 ... when none has a number, else `#<position>` for the gaps."""
    if len(keys) <= 1:
        return list(keys)
    if all(key is None for key in keys):
        return [str(i + 1) for i in range(len(keys))]
    return [key if key is not None else f"#{i + 1}" for i, key in enumerate(keys)]


# ---------------------------------------------------------------------------------------------------------------
# Answer text
# ---------------------------------------------------------------------------------------------------------------

def _carries_key(group: Group) -> bool:
    """Whether the option letters already begin with the key, so that the letter alone names the group (`a` with `a1`)."""
    key = group.key
    return key is not None and all(o.letter.lower().startswith(key.lower()) and len(o.letter) > len(key)
                                   for o in group.options)


def _heads(groups: Sequence[Group]) -> List[Tuple[Optional[str], bool]]:
    """Per group what its answer line starts with (None: the letters alone) and whether `compose` glues a single
    letter to it (`1b`).

    A group that already carries its key in the letters (`a2`) is addressed by the letters alone, unless another group
    has the same key: then its parent's number, or failing that its position (`#3`), goes in front.
    """
    seen: Dict[str, int] = {}
    for group in groups:
        if group.key is not None:
            seen[group.key.lower()] = seen.get(group.key.lower(), 0) + 1
    heads: List[Tuple[Optional[str], bool]] = []
    for index, group in enumerate(groups):
        key = group.key
        if key is None:
            heads.append((None, False))
        elif _carries_key(group):
            heads.append(((group.parent or f"#{index + 1}") if seen[key.lower()] > 1 else None, False))
        else:
            heads.append((key, key.isdigit()))
    return heads


def compose(groups: Sequence[Group], picks: Mapping[int, Sequence[str]], free_text: str) -> str:
    """Build the answer: a line for each group that has a pick, then a blank line and the free text."""
    lines: List[str] = []
    heads = _heads(groups)
    for index, group in enumerate(groups):
        chosen = [o.letter for o in group.options if o.letter in set(picks.get(index, ()))]
        if not chosen:
            continue
        joined = ", ".join(chosen)
        prefix, glue = heads[index]
        if prefix is None:
            lines.append(joined)
        elif glue and len(chosen) == 1:
            lines.append(f"{prefix}{joined}")
        else:
            lines.append(f"{prefix} {joined}")
    free = free_text.strip()
    if lines and free:
        return "\n".join(lines) + "\n\n" + free
    return "\n".join(lines) or free


def _parse_line(group: Group, head: Tuple[Optional[str], bool], line: str) -> Optional[Tuple[str, ...]]:
    """The letters an answer line selects in one group, or None if the line is not addressed to that group."""
    rest = line.strip()
    prefix = head[0]
    if prefix is not None:
        if not rest.lower().startswith(prefix.lower()):
            return None
        after = rest[len(prefix):]
        if not (prefix.isdigit() or after[:1].isspace()):
            return None
        rest = after.strip()
    written = {o.letter.lower(): o.letter for o in group.options}
    chosen: List[str] = []
    for piece in rest.split(","):
        letter = written.get(piece.strip().lower())
        if letter is None or letter in chosen:
            return None
        chosen.append(letter)
    if len(chosen) > 1 and not group.multiple:
        return None
    return tuple(o.letter for o in group.options if o.letter in chosen)


def read_back(groups: Sequence[Group], answer: str) -> ReadBack:
    """Recover the selection from an answer whose first block was composed by `compose`; otherwise it is all free text."""
    text = answer.replace("\r\n", "\n").replace("\r", "\n").strip()
    block, rest = (re.split(r"\n[ \t]*\n", text, maxsplit=1) + [""])[:2]
    picks: Dict[int, Tuple[str, ...]] = {}
    heads = _heads(groups)
    for line in block.split("\n"):
        for index, group in enumerate(groups):
            letters = None if index in picks else _parse_line(group, heads[index], line)
            if letters is not None:
                picks[index] = letters
                break
        else:
            return ReadBack({}, text)
    return ReadBack(picks, rest.strip())
