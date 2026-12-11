"""How a reply to Aaron reads: the run's own words, short, on a phone.

Aaron, 2026-12-10, about a fifteen-line answer to "what about from emails?": "this is
basically unusable. blobs of text are unacceptable. write well and concisely. maybe cut
deepseek out of the equation and let runs type in the words."

So a reply to him is written by the run itself (no other model rewrites it) to one
rule, RULE below, which every run is given. Code then holds the line the rule draws:

* shape() keeps the answer line, a short quote and at most MAX_BULLETS bullets, cuts a
  paragraph that runs past two phone lines at its first sentence, and drops a closing
  "So ..." wrap-up. Whatever it leaves out is not lost: on Telegram the whole reply sits
  behind a "More" button on the same message (tap() opens and folds it); elsewhere it is
  on the task.
* Three tags carry the formatting: <b>, <i> and <blockquote>. On Telegram they become
  message entities (entities()), so nothing else in the text is ever parsed as markup;
  on iMessage, SMS and email they are removed (plain()).
"""

from __future__ import annotations

import html
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

MAX_BULLETS = 5           # bullets kept at rest
MAX_LINES = 8             # non-empty lines at rest: answer, quote, bullets, one spare
MAX_CHARS = 700           # visible characters at rest
LINE_CHARS = 180          # about two lines on a phone; a longer paragraph is cut at a sentence
MORE_DATA = "reply:more"
LESS_DATA = "reply:less"

RULE = (
    "WRITING TO AARON. A message to Aaron (send_message to \"requester\" when he asked, or to \"aaron\") is "
    "read on his phone. Write it like this:\n"
    "- First line: the answer itself, in one short line. Never restate the question.\n"
    "- Then at most five short bullets, each starting with \"• \", one fact each. No paragraph runs past two "
    "lines.\n"
    "- Bold with <b>...</b> only a person's name and at most one key value per line, never whole phrases.\n"
    "- Quote a person only briefly, a dozen words at most, inside <blockquote>...</blockquote>, trimmed with "
    "\"…\".\n"
    "- No wrap-up (\"So ...\", \"In short ...\", \"Overall ...\"), no filler, no offers to do more, no list of "
    "what you checked.\n"
    "- Only these tags: <b>, <i>, <blockquote>. No markdown, no headers, no emojis, no em dashes.\n"
    "- No blank lines.\n"
    "- When he asks to see his texts or iMessages, answer with texts_brief (a laid-out card), never a written list. "
    "Right after he asked about another app (LinkedIn, email, Telegram), 'my messages' means that app's messages.\n"
    "- Missing something only he can give? The message is the question, never \"I can't ... without ...\"; see "
    "WHEN YOU NEED SOMETHING FROM HIM below.\n"
    "Leave the rest out; it stays on the task, and a longer reply is cut to these lines anyway. Example:\n"
    "<b>Dana Ruiz</b> · Granola // Gmail · 12:24 PM · unanswered\n"
    "<blockquote>why are we using google hangout? … can we get an Acme directed gmail</blockquote>\n"
    "• Same ask as #2: Teams + an Acme email\n"
    "• Unread: <b>Lee Park</b> (Dec 7): a pension plan wants a note\n"
    "• Stale: Sam's vendor prep (call done)\n"
)
# The ask rule (askwords.py) travels with the reply rule into every run prompt.
from . import askwords as _askwords  # noqa: E402
RULE = RULE + _askwords.RULE

_TAGS = {"b": "bold", "strong": "bold", "i": "italic", "em": "italic", "blockquote": "blockquote"}
_TAG_RE = re.compile(r"</?\s*(b|strong|i|em|blockquote)\s*>", re.I)
_BULLET_RE = re.compile(r"^\s*(?:[•·‣∙\-*]|\d{1,2}[.)])\s+")
_WRAPUP_RE = re.compile(r"^\s*(?:<[^>]+>\s*)*(so[,\s]|so$|in short\b|overall\b|bottom line\b|net:|tl;?dr\b|"
                        r"in summary\b|to sum up\b|let me know\b|happy to\b|want me to\b)", re.I)
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z<\"'(])")


def _u16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def entities(text: str) -> Tuple[str, List[Dict[str, Any]]]:
    """(plain text, Telegram entities) for a reply written with <b>, <i> and <blockquote>.
    Any other "<" stays as written. An unclosed tag closes at the end; a stray closing tag
    is dropped. HTML escapes (&amp; &lt; &gt;) are read as the characters they stand for."""
    out: List[str] = []
    ents: List[Dict[str, Any]] = []
    open_at: Dict[str, List[int]] = {}
    pos = 0
    units = 0

    def emit(chunk: str) -> None:
        nonlocal units
        chunk = html.unescape(chunk)
        out.append(chunk)
        units += _u16(chunk)

    for m in _TAG_RE.finditer(text or ""):
        emit(text[pos:m.start()])
        pos = m.end()
        kind = _TAGS[m.group(1).lower()]
        if m.group(0).lstrip("<").lstrip().startswith("/"):
            starts = open_at.get(kind) or []
            if starts:
                start = starts.pop()
                if units > start:
                    ents.append({"type": kind, "offset": start, "length": units - start})
        else:
            open_at.setdefault(kind, []).append(units)
    emit((text or "")[pos:])
    for kind, starts in open_at.items():
        for start in starts:
            if units > start:
                ents.append({"type": kind, "offset": start, "length": units - start})
    plain_text = "".join(out)
    # Trailing whitespace inside an entity is not allowed by Telegram; trim lengths to fit.
    cleaned = []
    for e in ents:
        seg = plain_text.encode("utf-16-le")[2 * e["offset"]: 2 * (e["offset"] + e["length"])].decode(
            "utf-16-le", "ignore")
        trimmed = seg.rstrip()
        length = _u16(trimmed)
        if length > 0:
            cleaned.append({**e, "length": length})
    return plain_text, sorted(cleaned, key=lambda e: (e["offset"], -e["length"]))


def plain(text: str) -> str:
    """The reply for a surface with no formatting: tags removed, a blockquote in quote marks."""
    text = re.sub(r"<\s*blockquote\s*>\s*", "“", text or "", flags=re.I)
    text = re.sub(r"\s*<\s*/\s*blockquote\s*>", "”", text, flags=re.I)
    return html.unescape(_TAG_RE.sub("", text)).strip()


def _visible_len(line: str) -> int:
    return len(plain(line))


def _cut_line(line: str) -> str:
    """A line past LINE_CHARS cut to its first sentence, or at a word with an ellipsis."""
    if _visible_len(line) <= LINE_CHARS:
        return line
    parts = _SENTENCE_END_RE.split(line, maxsplit=1)
    if len(parts) == 2 and 20 <= _visible_len(parts[0]) <= LINE_CHARS:
        return parts[0]
    # Cut by visible characters, keeping tags whole.
    out, seen = [], 0
    for piece in re.split(r"(<[^>]+>)", line):
        if _TAG_RE.fullmatch(piece or ""):
            out.append(piece)
            continue
        room = LINE_CHARS - 1 - seen
        if room <= 0:
            break
        if len(piece) > room:
            head = piece[:room]
            head = head.rsplit(" ", 1)[0] if " " in head[room // 2:] else head
            out.append(head.rstrip(" ,;:") + "…")
            seen = LINE_CHARS
            break
        out.append(piece)
        seen += len(piece)
    return "".join(out)


def _blocks(text: str) -> List[str]:
    """The reply as lines, a multi-line blockquote kept as one line-group."""
    lines: List[str] = []
    buf: Optional[List[str]] = None
    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if buf is not None:
            buf.append(line)
            if re.search(r"</\s*blockquote\s*>", line, re.I):
                lines.append("\n".join(buf))
                buf = None
            continue
        if re.search(r"<\s*blockquote\s*>", line, re.I) and not re.search(r"</\s*blockquote\s*>", line, re.I):
            buf = [line]
            continue
        lines.append(line)
    if buf is not None:
        lines.append("\n".join(buf))
    return lines


def shape(text: str) -> Tuple[str, str]:
    """(the reply at rest, the whole reply or "" when nothing was left out).
    At rest: the answer line, a quote, at most MAX_BULLETS bullets, no paragraph past two
    phone lines, no closing wrap-up, at most MAX_LINES lines and MAX_CHARS characters."""
    full_lines = _blocks(str(text or "").strip())
    # A closing wrap-up paragraph ("So ...") is dropped from both: it is never worth sending.
    while full_lines and (not full_lines[-1].strip() or
                          (_WRAPUP_RE.match(full_lines[-1]) and len([ln for ln in full_lines if ln.strip()]) > 1)):
        full_lines.pop()
    full = "\n".join(full_lines).strip()
    kept: List[str] = []
    bullets = lines = chars = 0
    dropped = False
    for line in full_lines:
        if not line.strip():
            continue           # no blank lines: the reply reads as one block on a phone
        is_bullet = bool(_BULLET_RE.match(line))
        if is_bullet and bullets >= MAX_BULLETS:
            dropped = True
            continue
        cut = line if "\n" in line else _cut_line(line)
        if "\n" in line and _visible_len(line) > LINE_CHARS:
            # A long quote keeps its opening words only.
            cut = "<blockquote>" + _cut_line(plain(line).strip("“”")) + "</blockquote>"
        size = _visible_len(cut)
        if lines >= MAX_LINES or (kept and chars + size > MAX_CHARS):
            dropped = True
            continue
        if cut != line:
            dropped = True
        kept.append(cut)
        lines += 1
        chars += size
        bullets += 1 if is_bullet else 0
    while kept and not kept[-1].strip():
        kept.pop()
    rest = "\n".join(kept).strip()
    if not rest:
        return full, ""
    return rest, (full if dropped and full != rest else "")


def prepare(text: str, mode: str, meta: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """A reply to Aaron made ready for its surface: shaped, then on Telegram with its
    formatting and a More button when something was left out; elsewhere plain."""
    rest, full = shape(text)
    meta = dict(meta or {})
    meta["_reply_shaped"] = True
    if mode == "telegram":
        if full:
            meta["reply_rest"], meta["reply_full"] = rest, full
            meta["telegram_buttons"] = (meta.get("telegram_buttons") or []) + [
                [{"text": "More", "callback_data": MORE_DATA}]]
        fb = meta.get("_fallback")
        if isinstance(fb, dict):
            meta["_fallback"] = {**fb, "text": plain(rest)}
        return rest, meta
    return plain(rest), meta


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """The More / Less button on a reply: opens the whole reply in place, or folds it back.
    Only the owner, in his own chat, on a reply that has something folded."""
    from .. import telegram

    async def say(text: str = "") -> None:
        try:
            await telegram.answer_tap(t["id"], text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[reply] could not acknowledge a tap: %s", type(exc).__name__)

    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if not owner or str(t.get("from_id") or "") != owner or t.get("is_bot") \
            or t.get("chat_type") != "private" or str(t.get("chat_id") or "") != owner:
        await say("Only the owner can open this.")
        return {"result": "refused"}
    row = manager.store.outbox_by_provider_id(f"tg:{t['chat_id']}:{t['message_id']}")
    try:
        meta = json.loads((row or {}).get("meta_json") or "{}")
    except ValueError:
        meta = {}
    full, rest = str(meta.get("reply_full") or ""), str(meta.get("reply_rest") or "")
    if not full or not rest:
        await say()
        return {"result": "unknown"}
    opening = t.get("data") == MORE_DATA
    button = [[{"text": "Less" if opening else "More", "callback_data": LESS_DATA if opening else MORE_DATA}]]
    try:
        await telegram.edit_message(t["chat_id"], t["message_id"], full if opening else rest,
                                    buttons=button, html=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[reply] could not %s a reply: %s", "open" if opening else "fold", type(exc).__name__)
    await say()
    return {"result": "opened" if opening else "folded"}
