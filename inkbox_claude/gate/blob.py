"""No blobs of text in anything Aaron reads (Aaron, 2026-12-10: "blobs of text as a general rule
should never be occurring in me facing outputs and in the ui").

A blob is a paragraph of more than two sentences, a paragraph of more than about 280
characters, a line of more than that, or one sentence that lists four or more items. A message
with a blob is restructured before it goes out, keeping every fact: one lead line, then short
bullets (at most five), the question last on its own line. Where the structure is mechanical
(inline bullets, comma lists, one sentence per point) code does it; otherwise one model rewrite
does, and nothing is ever cut mid-sentence.
"""
from __future__ import annotations

import logging
import re
from typing import Any, List, Optional, Tuple

logger = logging.getLogger(__name__)

MAX_CHARS = 280
BULLET_CHARS = 200     # a bullet is one short line, two at most
MAX_SENTENCES = 2
LIST_ITEMS = 4
MAX_BULLETS = 5
BULLET = "• "

_BULLET_RE = re.compile(r"^\s*(?:[•\-*·]|\d+[.)])\s+")
_SENT_RE = re.compile(r"(?<=[.!?])\s+(?=[\"“(<A-Z0-9])")
_LEAD_RE = re.compile(r"^(.{0,80}?\b(?:can now|would|will|can|could|needs to|need to|also needs to)\s+)", re.I)
_QUOTED = ("“", '"', "<blockquote", ">")


def sentences(text: str) -> List[str]:
    flat = " ".join(str(text or "").split())
    return [s.strip() for s in _SENT_RE.split(flat) if s.strip()]


def _inline_items(sentence: str) -> List[str]:
    """The items of a sentence that lists things: inline bullets, else comma / semicolon parts."""
    s = sentence.strip()
    if s.count("•") >= 2 or s.count(" · ") >= 3:
        parts = re.split(r"\s*[•·]\s*", s)
        return [p.strip(" ,;") for p in parts if p.strip(" ,;")]
    parts = [p.strip() for p in re.split(r";\s+|,(?!\d)\s+(?:and\s+|or\s+)?", s) if p.strip()]
    tail = re.split(r"\s+(?:and|or)\s+", parts[-1], maxsplit=1) if parts else []
    if len(tail) == 2 and len(parts) >= 3 and len(tail[0].split()) <= 6 and len(tail[1].split()) <= 6:
        parts[-1:] = [tail[0], tail[1]]
    return parts


def lists_items(sentence: str) -> bool:
    """One sentence that lists four or more items: inline bullets, or comma / semicolon parts of which
    at least three after the first are short (a clause such as "so no summary could be produced" is not an item)."""
    items = _inline_items(sentence)
    if len(items) < LIST_ITEMS:
        return False
    if sentence.count("\u2022") >= 2:
        return True
    short = [i for i in items[1:] if len(re.sub(r"^(?:and|or)\s+", "", i).split()) <= 5]
    return len(short) >= LIST_ITEMS - 1 and (sentence.count(",") >= LIST_ITEMS - 1 or sentence.count(";") >= 2)


def _paragraphs(text: str) -> List[List[str]]:
    """Paragraphs as lists of lines, split at blank lines."""
    out: List[List[str]] = [[]]
    for raw in str(text or "").replace("\r\n", "\n").split("\n"):
        if raw.strip():
            out[-1].append(raw.rstrip())
        elif out[-1]:
            out.append([])
    return [p for p in out if p]


def _quoted(line: str) -> bool:
    s = line.strip()
    return s.startswith(_QUOTED[:3]) or s.startswith("<blockquote") or s.startswith("<i>“")


def _para_blob(lines: List[str]) -> bool:
    prose = [ln for ln in lines if not _BULLET_RE.match(ln) and not _quoted(ln)]
    for ln in lines:
        if _quoted(ln):
            continue
        if len(re.sub(r"<[^>]+>", "", ln)) > MAX_CHARS:
            return True
    bullets = [ln for ln in lines if _BULLET_RE.match(ln)]
    if len(bullets) > 2 * MAX_BULLETS or any(len(re.sub(r"<[^>]+>", "", b)) > BULLET_CHARS for b in bullets):
        return True       # a wall of long bullets is still a wall
    joined = " ".join(prose)
    if not joined:
        return False
    sents = sentences(joined)
    if len(sents) > MAX_SENTENCES or len(re.sub(r"<[^>]+>", "", joined)) > MAX_CHARS:
        return True
    return any(lists_items(s) for s in sents)


def is_blob(text: str) -> bool:
    return any(_para_blob(p) for p in _paragraphs(text))


def _bullets(items: List[str]) -> List[str]:
    """At most MAX_BULLETS bullet lines; extra items join the last one, none are dropped."""
    items = [i.strip().rstrip(";,") for i in items if i.strip()]
    if len(items) > MAX_BULLETS:
        items = items[:MAX_BULLETS - 1] + ["; ".join(items[MAX_BULLETS - 1:])]
    return [BULLET + (i[0].upper() + i[1:] if i else i) for i in items]


def _fix_paragraph(lines: List[str]) -> List[str]:
    """One blob paragraph as a lead line, then bullets, a closing question last."""
    existing = [ln.rstrip() for ln in lines if _BULLET_RE.match(ln)]
    prose = " ".join(ln.strip() for ln in lines if not _BULLET_RE.match(ln))
    sents = sentences(prose)
    question = ""
    if sents and sents[-1].endswith("?") and len(sents) > 1:
        question = sents.pop()
    lead = ""
    items: List[str] = []
    if len(sents) == 1:
        one = sents[0]
        parts = _inline_items(one) if lists_items(one) else []
        if parts:
            m = _LEAD_RE.match(parts[0])
            if m:
                lead = m.group(1).strip().rstrip(",") + ":"
                items = [parts[0][m.end():]] + parts[1:]
            else:
                lead = one
        else:
            clauses = [c.strip() for c in re.split(r";\s+|\s+—\s+|\s+-\s+", one) if c.strip()]
            if len(clauses) > 1:
                lead, items = clauses[0], clauses[1:]
            else:
                lead = one
    elif sents:
        if len(sents) > 1 and len(sents[0].split()) <= 2:
            sents = [sents[0] + " " + sents[1]] + sents[2:]      # "Okay." stays with what follows
            if len(sents) == 1:
                return _fix_paragraph([sents[0]] + existing)
        lead, items = sents[0], sents[1:]
        # A listing sentence inside the rest becomes its own items rather than one long bullet.
        spread: List[str] = []
        for s in items:
            spread.extend(_inline_items(s) if lists_items(s) else [s])
        items = spread
    out = ([lead] if lead else []) + _bullets(items + [re.sub(r"^\s*(?:[•\-*·]|\d+[.)])\s+", "", e)
                                                         for e in existing])
    if question:
        out.append(question)
    return out


def _split_long(line: str) -> List[str]:
    """A line over MAX_CHARS as pieces, each ending where a clause ends (never mid-word, nothing dropped)."""
    mark = BULLET if line.lstrip().startswith(BULLET.strip()) else ""
    body = line.strip()[len(mark.strip()):].strip() if mark else line.strip()
    limit = BULLET_CHARS if mark else MAX_CHARS
    if len(body) <= limit:
        return [line]
    pieces: List[str] = []
    rest = body
    while len(rest) > limit:
        window = rest[:limit]
        cut = max(window.rfind("; "), window.rfind(", "), window.rfind(" \u2014 "), window.rfind(". "), window.rfind(" ("))
        if cut < 60:
            cut = window.rfind(" ")
        if cut <= 0:
            break
        pieces.append(rest[:cut + 1].strip().rstrip(" ;,") if rest[cut] in ";, " else rest[:cut + 1].strip())
        rest = rest[cut + 1:].strip()
    pieces.append(rest)
    return [(mark + p) if mark else p for p in pieces if p]


def restructure(text: str) -> str:
    """Every blob paragraph of `text` as a lead line plus bullets; other paragraphs unchanged. A bullet
    that is itself too long is left whole for the model rewrite (ensure); code never cuts it."""
    out: List[str] = []
    for para in _paragraphs(text):
        if not _para_blob(para):
            out.extend(para)
            continue
        if len(para) > 1:
            # Keep the paragraph's own lines (a header, a lead, bullets); fix only the lines that are blobs.
            for ln in para:
                if _BULLET_RE.match(ln):
                    out.append(BULLET + _BULLET_RE.sub("", ln, count=1))
                elif _para_blob([ln]):
                    out.extend(_fix_paragraph([ln]))
                else:
                    out.append(ln)
            continue
        out.extend(_fix_paragraph(para))
    return "\n".join(out).strip()


REWRITE_SYSTEM = (
    "You restructure a message so it is not a blob of text, and change nothing else. Keep every fact, name, "
    "number and date. Output: one short lead line, then at most five short bullets (each starting with • and "
    "each one line where possible), then, if the message asks something, the question last on its own line. "
    "No paragraph of more than two sentences, no sentence that lists four or more things. Never cut a "
    "sentence short and never add anything. Reply with the message only."
)


async def ensure(text: str, *, model: Any = None) -> str:
    """The message as it may go out: unchanged when it has no blob, else restructured by code,
    else (when the structure is not mechanical) by one model rewrite."""
    if not text or not is_blob(text):
        return text
    fixed = restructure(text)
    if not is_blob(fixed):
        return fixed
    ask = model
    if ask is None:
        from .prepare import ask_model as ask
    try:
        out = str(await ask(REWRITE_SYSTEM, text) or "").strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[blob] rewrite failed (%s); the code restructure goes out", type(exc).__name__)
        return fixed
    if out and not is_blob(out):
        return out
    logger.warning("[blob] the rewrite is still a blob; the code restructure goes out")
    return fixed
