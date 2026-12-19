"""Everything Blatbot sends on Telegram, formatted: Markdown (and the <b>/<i>/<blockquote> tags the reply rule
uses) turned into Telegram message entities, so nothing like #, **, __, backticks or stray list markers ever
reaches the owner as literal characters.

Rule (2026-12-10): headers, emphasis and lists render as formatting, never as the raw symbols.

Why entities and not parse_mode=HTML/MarkdownV2: entities carry offsets, not markup, so no character in the text
ever has to be escaped and a stray "<", "_" or "." can never make Telegram reject the message. If Telegram still
refuses the entities, telegram.send_message resends the same plain text without them: clean words, never symbols.

What becomes what:
- **bold**, __bold__, <b>  -> bold          *italic*, _italic_, <i> -> italic       ~~strike~~ -> strikethrough
- `code` -> code          ```lang fenced``` -> pre (with its language)            [text](url) -> a text link
- > quote lines, <blockquote> -> the same words as plain lines (no quoted block is ever sent, 2026-12-18)
- # / ## / ### headers -> a bold line with a blank line after it
- - / * / + bullets -> "•" lines (nested ones indented with "◦")      1. numbered lists keep their numbers
- | tables | -> aligned monospace when narrow enough for a phone, else one line per row
- --- / *** rules -> a blank line
Other channels (iMessage, SMS, email) are untouched: this runs only in the Telegram send.
"""

from __future__ import annotations

import html
import re
from typing import Any, Dict, List, Optional, Tuple

PHONE_COLUMNS = 44            # a table wider than this goes one line per row
QUOTE_EXPAND_LINES = 3
QUOTE_EXPAND_CHARS = 200
SPLIT_AT = 3800               # a long message is split on paragraph boundaries below Telegram's 4096

_FENCE_RE = re.compile(r"^\s*(```|~~~)\s*([\w+#.-]*)\s*$")
_HEADER_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_BULLET_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_NUMBER_RE = re.compile(r"^(\s*)(\d{1,3})[.)]\s+(.*)$")
_QUOTE_LINE_RE = re.compile(r"^\s{0,3}>\s?(.*)$")
_RULE_RE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")

# Inline marks, as (pattern, entity type). Order matters: code first (nothing inside code is formatted).
_INLINE = [
    (re.compile(r"`([^`\n]+)`"), "code"),
    (re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+|tg://[^)\s]+|mailto:[^)\s]+)\)"), "text_link"),
    (re.compile(r"\*\*(?=\S)([^\n]+?)(?<=\S)\*\*"), "bold"),
    (re.compile(r"(?<![\w])__(?=\S)([^\n]+?)(?<=\S)__(?![\w])"), "bold"),
    (re.compile(r"~~(?=\S)([^\n]+?)(?<=\S)~~"), "strikethrough"),
    (re.compile(r"(?<![\w*])\*(?=[^\s*])([^\n*]+?)(?<=[^\s*])\*(?![\w*])"), "italic"),
    (re.compile(r"(?<![\w])_(?=[^\s_])([^\n_]+?)(?<=[^\s_])_(?![\w])"), "italic"),
]
_TAGS = {"b": "bold", "strong": "bold", "i": "italic", "em": "italic", "u": "underline", "s": "strikethrough",
         "code": "code", "blockquote": "blockquote"}
_TAG_RE = re.compile(r"<(/?)\s*(b|strong|i|em|u|s|code|blockquote)\s*>", re.I)


def _u16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


class _Out:
    """Plain text being built, with entities in UTF-16 offsets."""

    def __init__(self) -> None:
        self.parts: List[str] = []
        self.units = 0
        self.ents: List[Dict[str, Any]] = []

    def add(self, text: str, kind: str = "", **extra: Any) -> None:
        if not text:
            return
        start = self.units
        self.parts.append(text)
        self.units += _u16(text)
        if kind:
            self.ents.append({"type": kind, "offset": start, "length": _u16(text), **extra})

    def mark(self, kind: str, start: int, **extra: Any) -> None:
        if kind in ("blockquote", "expandable_blockquote"):
            return          # no quoted block on anything sent (2026-12-18): a quote's words stay as plain lines
        if self.units > start:
            self.ents.append({"type": kind, "offset": start, "length": self.units - start, **extra})

    @property
    def text(self) -> str:
        return "".join(self.parts)


def _inline(out: _Out, text: str) -> None:
    """One line's inline marks (and the reply rule's tags) into entities; the marks themselves are dropped."""
    pos = 0
    while pos < len(text):
        best = None
        for rx, kind in _INLINE:
            m = rx.search(text, pos)
            if m and (best is None or m.start() < best[0].start()):
                best = (m, kind)
        tag = _TAG_RE.search(text, pos)
        if tag and (best is None or tag.start() < best[0].start()):
            out.add(html.unescape(text[pos:tag.start()]))
            pos = tag.end()
            kind = _TAGS[tag.group(2).lower()]
            if tag.group(1):          # a closing tag: close the newest open one of its kind
                for e in reversed(out.ents):
                    if e["type"] == kind and e.get("_open"):
                        e["length"] = out.units - e["offset"]
                        e.pop("_open")
                        break
            else:
                out.ents.append({"type": kind, "offset": out.units, "length": 0, "_open": True})
            continue
        if best is None:
            out.add(html.unescape(text[pos:]))
            return
        m, kind = best
        out.add(html.unescape(text[pos:m.start()]))
        if kind == "code":
            out.add(m.group(1), "code")
        elif kind == "text_link":
            start = out.units
            _inline(out, m.group(1))
            out.mark("text_link", start, url=m.group(2))
        else:
            start = out.units
            _inline(out, m.group(1))
            out.mark(kind, start)
        pos = m.end()


def _table(rows: List[List[str]]) -> Tuple[str, bool]:
    """(text, monospace?) for a table: aligned columns in a pre block when it fits a phone, else one line per row
    ("a: b, c" style with the header as labels)."""
    if not rows:
        return "", False
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    cols = [max(len(r[c]) for r in rows) for c in range(width)]
    if sum(cols) + 2 * (width - 1) <= PHONE_COLUMNS:
        return "\n".join("  ".join(cell.ljust(cols[c]) for c, cell in enumerate(r)).rstrip() for r in rows), True
    head, body = rows[0], rows[1:] or []
    lines = []
    for r in body:
        first = r[0]
        rest = ", ".join(f"{head[c]}: {r[c]}" if head[c] else r[c] for c in range(1, width) if r[c])
        lines.append(f"{first}: {rest}" if rest else first)
    return "\n".join(lines) if lines else "  ".join(head), False


def _cells(line: str) -> List[str]:
    inner = line.strip().strip("|")
    return [_strip_inline(c.strip()) for c in inner.split("|")]


def _strip_inline(text: str) -> str:
    out = _Out()
    _inline(out, text)
    return out.text


# The reply rule's tags sometimes arrive already escaped ("&lt;b&gt;Project completion&lt;/b&gt;"), and were then
# shown as literal "<b>" (2026-12-14/15, a setup page and an answer on Telegram). An escaped formatting tag is the
# same tag: it becomes the real one before the text is read, so it formats instead of showing.
_ESCAPED_TAG_RE = re.compile(r"&lt;(/?)\s*(b|strong|i|em|u|s|code|blockquote)\s*&gt;", re.I)


def _real_tags(text: str) -> str:
    return _ESCAPED_TAG_RE.sub(lambda m: "<" + m.group(1) + m.group(2) + ">", text)


def format_text(text: str) -> Tuple[str, List[Dict[str, Any]]]:
    """(plain text, Telegram entities) for a message written in Markdown and/or the reply rule's tags."""
    out = _Out()
    lines = _real_tags(str(text or "")).replace("\r\n", "\n").split("\n")
    i = 0
    blank_pending = False

    def newline() -> None:
        if out.parts and not out.text.endswith("\n"):
            out.add("\n")

    def blank() -> None:
        txt = out.text
        if txt and not txt.endswith("\n\n"):
            out.add("\n" if txt.endswith("\n") else "\n\n")

    first = True
    while i < len(lines):
        line = lines[i]
        after_blank = i > 0 and not lines[i - 1].strip()

        def open_block() -> None:
            if not first:
                (blank if after_blank else newline)()

        fence = _FENCE_RE.match(line)
        if fence:
            j = i + 1
            body: List[str] = []
            while j < len(lines) and not _FENCE_RE.match(lines[j]):
                body.append(lines[j])
                j += 1
            open_block()
            code = "\n".join(body).rstrip("\n") or " "
            extra = {"language": fence.group(2)} if fence.group(2) else {}
            out.add(code, "pre", **extra)
            i = j + 1
            first = False
            continue
        if _TABLE_LINE_RE.match(line) and i + 1 < len(lines) and _TABLE_SEP_RE.match(lines[i + 1]):
            rows = [_cells(line)]
            j = i + 2
            while j < len(lines) and _TABLE_LINE_RE.match(lines[j]):
                rows.append(_cells(lines[j]))
                j += 1
            table, mono = _table(rows)
            open_block()
            out.add(table, "pre" if mono else "")
            i = j
            first = False
            continue
        quote = _QUOTE_LINE_RE.match(line)
        if quote and not _TAG_RE.match(line.strip()):
            block = [quote.group(1)]
            j = i + 1
            while j < len(lines) and _QUOTE_LINE_RE.match(lines[j]):
                block.append(_QUOTE_LINE_RE.match(lines[j]).group(1))
                j += 1
            open_block()
            start = out.units
            for k, q in enumerate(block):
                if k:
                    out.add("\n")
                _inline(out, q)
            long = len(block) > QUOTE_EXPAND_LINES or (out.units - start) > QUOTE_EXPAND_CHARS
            out.mark("expandable_blockquote" if long else "blockquote", start)
            i = j
            first = False
            continue
        header = _HEADER_RE.match(line)
        if header:
            if not first:
                blank()
            start = out.units
            _inline(out, header.group(1))
            out.mark("bold", start)
            out.add("\n\n")
            i += 1
            first = False
            continue
        if _RULE_RE.match(line):
            blank()
            i += 1
            continue
        if not first:
            out.add("\n")
        bullet = _BULLET_RE.match(line)
        number = _NUMBER_RE.match(line)
        if bullet and not _RULE_RE.match(line):
            depth = len(bullet.group(1).replace("\t", "    ")) // 2
            out.add(("    " * min(depth, 3)) + ("◦ " if depth else "• "))
            _inline(out, bullet.group(2))
        elif number:
            depth = len(number.group(1).replace("\t", "    ")) // 2
            out.add(("    " * min(depth, 3)) + f"{number.group(2)}. ")
            _inline(out, number.group(3))
        else:
            _inline(out, line)
        i += 1
        first = False
    plain = out.text
    # Tidy: no more than one blank line in a row, none at the ends.
    plain, ents = _tidy(plain, out.ents)
    return plain, ents


def _tidy(plain: str, ents: List[Dict[str, Any]]) -> Tuple[str, List[Dict[str, Any]]]:
    """Collapse runs of blank lines and trim the ends, moving entity offsets with the text."""
    keep = [True] * len(plain)
    n = len(plain)
    k = 0
    while k < n and plain[k] in " \n":
        keep[k] = False
        k += 1
    k = n - 1
    while k >= 0 and plain[k] in " \n" and keep[k]:
        keep[k] = False
        k -= 1
    run = 0
    for idx, ch in enumerate(plain):
        if not keep[idx]:
            continue
        if ch == "\n":
            run += 1
            if run > 2:
                keep[idx] = False
        else:
            run = 0
    # map old UTF-16 offsets to new ones
    old_to_new: List[int] = []
    new_units = 0
    for idx, ch in enumerate(plain):
        old_to_new.append(new_units)
        if keep[idx]:
            new_units += _u16(ch)
    old_units: List[int] = []
    u = 0
    for ch in plain:
        old_units.append(u)
        u += _u16(ch)
    unit_to_idx = {v: idx for idx, v in enumerate(old_units)}

    def conv(unit: int) -> int:
        if unit in unit_to_idx:
            return old_to_new[unit_to_idx[unit]]
        return new_units

    out_text = "".join(ch for idx, ch in enumerate(plain) if keep[idx])
    out_ents = []
    for e in ents:
        e = {k2: v for k2, v in e.items() if not k2.startswith("_")}
        if e.get("type") in ("blockquote", "expandable_blockquote"):
            continue        # no quoted block on anything sent (2026-12-18): its words stay as plain lines
        start, end = conv(e["offset"]), conv(e["offset"] + e["length"])
        seg = out_text.encode("utf-16-le")[2 * start: 2 * end].decode("utf-16-le", "ignore")
        trimmed = seg.rstrip()
        length = _u16(trimmed)
        if length > 0:
            out_ents.append({**e, "offset": start, "length": length})
    return out_text, sorted(out_ents, key=lambda e: (e["offset"], -e["length"]))


def split(text: str, limit: int = SPLIT_AT) -> List[str]:
    """A long Markdown text cut into messages on paragraph boundaries, never inside a fenced code block."""
    text = str(text or "").strip()
    if len(text) <= limit:
        return [text] if text else []
    blocks: List[str] = []
    cur: List[str] = []
    in_fence = False
    for line in text.split("\n"):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
        cur.append(line)
        if not in_fence and not line.strip():
            blocks.append("\n".join(cur))
            cur = []
    if cur:
        blocks.append("\n".join(cur))
    out: List[str] = []
    buf = ""
    for b in blocks:
        if buf and len(buf) + len(b) + 1 > limit:
            out.append(buf.strip())
            buf = ""
        while len(b) > limit:            # one paragraph longer than a message: cut at a line break
            cut = b.rfind("\n", 0, limit)
            cut = cut if cut > limit // 2 else limit
            out.append(b[:cut].strip())
            b = b[cut:]
        buf += ("\n" if buf else "") + b
    if buf.strip():
        out.append(buf.strip())
    return [p for p in out if p]


def plain(text: str) -> str:
    """The same message with no formatting at all (the fallback when Telegram refuses the entities)."""
    return format_text(text)[0]
