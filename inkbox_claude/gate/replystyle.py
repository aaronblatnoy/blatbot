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

import asyncio
import html
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

MAX_BULLETS = 5           # bullets kept at rest
MAX_LINES = 8             # non-empty lines at rest: answer, quote, bullets, one spare
MAX_CHARS = 700           # visible characters at rest
FOLD_WHOLE_CHARS = 1000   # a reply is folded only when it is egregiously long: past this many visible characters ...
FOLD_WHOLE_LINES = 14     # ... or this many non-blank lines. Anything shorter goes out whole.
SUMMARY_CHARS = 320       # folded, it is the header and a summary of the whole reply, about this long
SUMMARY_TIMEOUT_S = 20.0  # the one fast model turn that writes that summary; past it the opening sentences go out
LINE_CHARS = 180          # about two lines on a phone; a longer paragraph is cut at a sentence
MORE_DATA = "reply:more"
LESS_DATA = "reply:less"

RULE = (
    "Answer the question asked in the first answer line: Yes or No for a yes/no question, or the requested value. "
    "Never narrate bookkeeping: no Told Aaron, Sent Aaron, follow-up scheduling, or ledger notes. "
    "WRITING TO AARON. Write short answers for his phone. Multi-part answers start with a short bold "
    "header (<b>Buyers tab</b>), then the answer line, then at most five short bullets (•), one fact each. "
    "Put a blank line between EVERY header, paragraph, section and bullet. Bold names and key values "
    "with <b>; never expose internal IDs or PR numbers unless he explicitly asks. Use only <b>, <i>, "
    "<blockquote>, no Markdown. Keep paragraphs under two phone lines and quotes under twelve words. "
    "No wrap-up, filler, or list of what you checked. If an answer has to be long, its first paragraph must be the whole answer in one or two sentences, complete on its own: that is all he sees until he opens the rest. Never end with directions like 'say X and I will Y', "
    "'Say the word', or 'Start it now?'. If proposing ANY next action, call ask_aaron with short options "
    "instead of writing an offer: labels at most 22 characters, e.g. MVP slice / Full spec / Not now. "
    "Never write choices into text (a numbered list of answers, 'A, B, or C?'): choices and approvals are buttons, "
    "so they go through ask_aaron options. "
    "Do not repeat the question or a delivery report (Done for / Asked / Where / Sent to). "
    "When asked to see texts/iMessages use texts_brief. 'My messages' after another app means that app. "
    "Example:\n<b>Buyers tab</b>\n\nThe first version is ready.\n\n"
    "• <b>Dana Ruiz</b> owns review.\n\n• Due <b>Dec 14, 9pm</b>.\n"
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


_DIRECTION_RE = re.compile(r"^(?:say\b.*\b(?:I['’]ll|I will)|start it now\?|shall I\b|would you like me to\b)", re.I)
_OFFER_RE = re.compile(r"(?:say the word(?:\s+and)?\s+(?:I['’]ll|I will)|want me to|would you like me to|shall I)\s+(.+?)[?.!]*$", re.I)


_VAGUE_OFFER_RE = re.compile(r"\b(?:anything|something)\b", re.I)


def spaced(text: str) -> str:
    """Every visible line is a separate phone-readable block."""
    return "\n\n".join(line.strip() for line in _blocks(text) if line.strip())


def short_label(text: str) -> str:
    """Keep whole meaningful words; the full action stays in the payload."""
    label = re.split(r"[(:]|\.\.\.|…", plain(str(text)), 1)[0].strip(" ?.! ,")
    label = re.sub(r"^(?:please |I['’]ll |I will |start the |build the |create the |the )", "", label, flags=re.I)
    words = label.split()
    while len(" ".join(words)) > 22 and len(words) > 1:
        words.pop()
    label = " ".join(words)
    return label if label and len(label) <= 22 else "Continue"


def offer(text: str) -> Tuple[str, str]:
    """Extract only a trailing opt-in offer; never execute it without a tap. The offer is the end
    of the last line. A line that is nothing but the offer goes whole, its bullet mark with it (a
    lone "•" used to be left behind), and tags inside the sentence do not hide it."""
    lines = str(text or "").rstrip().split("\n")
    idx = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip()), None)
    if idx is None:
        return text, ""
    last = lines[idx]
    bare = plain(last)
    mark = _BULLET_RE.match(bare)
    body = bare[mark.end():] if mark else bare
    match = _OFFER_RE.search(body)
    if not match:
        return text, ""
    action = match.group(1).strip(" ?.! ")
    if not action or _VAGUE_OFFER_RE.search(action):
        # "Want me to check anything?" names nothing to do: it stays as written. Turned into a
        # button it left "Hey!" over [Check anything].
        return text, ""
    before = body[:match.start()].rstrip()
    if before:
        raw = _OFFER_RE.search(last)
        # An untagged line is cut where the offer starts; a tagged one keeps its earlier words, plain.
        lines[idx] = (last[:raw.start()].rstrip() if raw and "<" not in last
                      else (mark.group(0) if mark else "") + html.escape(before, quote=False))
        kept = lines[:idx + 1]
    else:
        kept = lines[:idx]
    return "\n".join(kept).rstrip(), action[0].upper() + action[1:]


_NUMBERED_RE = re.compile(r"^\s*(\d{1,2})[.)]\s+(\S.*?)\s*$")
_QUESTION_WORDS = ("is", "are", "was", "were", "do", "does", "did", "can", "could", "would", "will", "should",
                   "have", "has", "what", "which", "who", "when", "where", "why", "how", "if", "whether")
_OR_SPLIT_RE = re.compile(r",\s*(?:or\s+)?|\s+or\s+", re.I)


def options_in(text: str) -> Tuple[str, List[str], bool]:
    """Choices a reply to Aaron spells out in its own words, as (the text, the choices, whether the
    choices were a numbered list that the buttons replace). He asked 2026-12-12 ("if it asks for approval
    i want the damn button") after "... open it, check its status, or the Buyers tab build?" and a numbered
    "1. Probe it now 2. Not now" arrived as plain text. Two shapes only, both ending the reply on a question:
    a trailing numbered list of two to four short items, and a closing question that lists short
    alternatives after a colon or as three or more ("open it, check its status, or the Buyers tab build?").
    A longer list or anything else is the reply's own content and stays as it is."""
    raw = str(text or "").rstrip()
    lines = raw.split("\n")
    found: List[Tuple[int, str]] = []
    i = len(lines)
    while i > 0:
        m = _NUMBERED_RE.match(plain(lines[i - 1]))
        if m:
            found.append((int(m.group(1)), m.group(2)))
            i -= 1
        elif not lines[i - 1].strip() and found and i > 1 and _NUMBERED_RE.match(plain(lines[i - 2])):
            i -= 1
        else:
            break
    found.reverse()
    head = "\n".join(lines[:i]).rstrip()
    if (2 <= len(found) <= 4 and [n for n, _ in found] == list(range(1, len(found) + 1)) and head
            and all(len(item) <= 80 for _, item in found) and "?" in plain(head)[-200:]):
        return head, [item for _, item in found], True
    last = plain(next((ln for ln in reversed(lines) if ln.strip()), ""))
    if not last.endswith("?") or _NUMBERED_RE.match(last) or _BULLET_RE.match(last):
        return raw, [], False
    sentence = _SENTENCE_END_RE.split(last)[-1].rstrip("?").strip()
    lead, colon, tail = sentence.rpartition(":")
    tail = tail if colon else sentence
    items = [p.strip(" .") for p in _OR_SPLIT_RE.split(tail) if p.strip(" .")]
    if (2 <= len(items) <= 4 and (colon or len(items) >= 3) and all(len(p.split()) <= 6 for p in items)
            and items[0].split()[0].lower() not in _QUESTION_WORDS and len(set(items)) == len(items)):
        return raw, [it[0].upper() + it[1:] for it in items], False
    return raw, [], False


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


_HEADER_ONLY_RE = re.compile(r"\s*<(?:b|strong)>[^<]{1,80}</(?:b|strong)>:?\s*", re.I)


def _summary(lines: List[str]) -> str:
    """The folded view of an egregiously long reply, read as a very short executive summary: its
    bold header when it has one, then the answer (the first paragraph, or the leading bullets) in
    whole sentences up to about SUMMARY_CHARS. Nothing is cut mid-sentence and nothing ends in an
    ellipsis; a first sentence longer than that stays whole."""
    blocks = [re.sub(r"\s*\n\s*", " ", ln).strip() for ln in lines if ln.strip()]
    out: List[str] = []
    if len(blocks) > 1 and _HEADER_ONLY_RE.fullmatch(blocks[0]):
        out.append(blocks.pop(0))
    if not blocks:
        return "\n".join(out)
    if _BULLET_RE.match(blocks[0]):
        # No answer line: the leading bullets that fit, whole, at least one.
        size = 0
        for block in blocks:
            if not _BULLET_RE.match(block) or (size and size + _visible_len(block) > SUMMARY_CHARS):
                break
            out.append(block)
            size += _visible_len(block)
        return "\n".join(out)
    first = blocks[0]
    if _visible_len(first) > SUMMARY_CHARS:
        kept = ""
        for sentence in _SENTENCE_END_RE.split(first):
            candidate = (kept + " " + sentence).strip()
            if kept and _visible_len(candidate) > SUMMARY_CHARS:
                break
            kept = candidate
        first = kept
        # A sentence boundary can fall inside a tag pair: close what it left open.
        for tag in ("blockquote", "i", "b"):
            opened = len(re.findall(rf"<\s*{tag}\s*>", first, re.I)) - len(re.findall(rf"</\s*{tag}\s*>", first, re.I))
            first += f"</{tag}>" * max(0, opened)
    out.append(first)
    return "\n".join(out)


def shape(text: str, *, buttons: bool = False) -> Tuple[str, str]:
    """(the reply at rest, the whole reply or "" when nothing was left out).

    A reply goes out whole unless it is egregiously long (past FOLD_WHOLE_CHARS visible characters
    or FOLD_WHOLE_LINES non-blank lines). Only then is it folded behind More, and what shows at
    rest is a very short executive summary (_summary), never a cut-off: no ellipsis, no half a
    paragraph, no first five of eight bullets. Aaron, 2026-12-12: "more / less was not necessary
    for like two words"; "if you're cutting off like one line it doesn't make sense"; "there
    shouldn't be any 'cutoffs' when it's 'less'. just like a very executive summary. but if it's
    not egregiously long it's not that deep"; "don't be too aggressive with it." A closing wrap-up
    paragraph ("So ...") is still dropped from both."""
    full_lines = _blocks(str(text or "").strip())
    # A closing wrap-up paragraph ("So ...") is dropped from both: it is never worth sending.
    while full_lines and (not full_lines[-1].strip() or
                          ((_WRAPUP_RE.match(full_lines[-1]) or (buttons and _DIRECTION_RE.match(plain(full_lines[-1])))) and len([ln for ln in full_lines if ln.strip()]) > 1)):
        full_lines.pop()
    full = spaced("\n".join(full_lines))
    lines = len([ln for ln in full.splitlines() if ln.strip()])
    if _visible_len(full) <= FOLD_WHOLE_CHARS and lines <= FOLD_WHOLE_LINES:
        return full, ""
    rest = spaced(_summary(full_lines))
    if not rest or _visible_len(rest) * 2 > _visible_len(full):
        # No summary that is clearly shorter (one very long sentence, a long quote): it goes whole
        # rather than cut.
        return full, ""
    return rest, full


_BOOKKEEPING = re.compile(
    r"^(?:(?:I(?:'ve| have)?|We)\s+)?(?:"
    r"(?:told|sent|notified|informed|replied to)\s+(?:Aaron|the owner)\b|"
    r"(?:follow[- ]?up|reminder|check[- ]?back)\s+(?:set|scheduled|armed|created)\b|"
    r"(?:set|scheduled|armed|created)\s+(?:a |the )?(?:follow[- ]?up|reminder|check[- ]?back)\b|"
    r"(?:noted|recorded|logged|saved|updated)\s+(?:it |this |that )?(?:in |to )?(?:the )?(?:ledger|task ledger|audit log)\b)", re.I)


def clean_notes(text: str) -> str:
    """Working notes never survive in the answer or its expanded More text."""
    return "\n".join(line for line in str(text or "").splitlines()
                     if not _BOOKKEEPING.search(_BULLET_RE.sub("", plain(line)).strip()))


def prepare(text: str, mode: str, meta: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """A reply to Aaron made ready for its surface: shaped, then on Telegram with its
    formatting and a More button when something was left out; elsewhere plain."""
    meta = dict(meta or {})
    text, action = offer(clean_notes(text))
    if action and not meta.get("telegram_buttons"):
        meta["reply_action"] = action
        if meta.get("_request_id"):
            meta["action_request_id"] = meta["_request_id"]
        meta["telegram_buttons"] = [[{"text": short_label(action), "callback_data": "offer:go"},
                                     {"text": "Not now", "callback_data": "offer:no"}]]
    if not meta.get("telegram_buttons") and meta.get("conversation_kind", "direct") == "direct":
        shown, choices, _ = options_in(text)
        if choices and mode == "telegram":
            text = shown            # the buttons carry the list; iMessage and SMS keep it as written
            meta["reply_options"] = choices
            meta["telegram_buttons"] = [
                [{"text": short_label(c), "callback_data": f"offer:o{i}"} for i, c in enumerate(choices) if i // 2 == row]
                for row in range((len(choices) + 1) // 2)]
    rest, full = shape(text or "Choose the next step.", buttons=bool(meta.get("telegram_buttons")))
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
    # No More button here (iMessage, SMS, email): a folded view would be all he ever gets, so the whole
    # reply goes out.
    return plain(full or rest), meta


def reply_keyboard(meta: Dict[str, Any], opened: bool) -> list:
    """The buttons a reply shows now: the action buttons its stored copy still holds (an offer that was
    taken is gone from it, gate/stalebuttons.py) and, while something is folded, More (Less once opened)."""
    rows = [r for r in ([b for b in row if b.get("callback_data") not in (MORE_DATA, LESS_DATA)]
                        for row in meta.get("telegram_buttons") or []) if r]
    if meta.get("reply_full") and meta.get("reply_rest"):
        rows.append([{"text": "Less" if opened else "More", "callback_data": LESS_DATA if opened else MORE_DATA}])
    return rows


SUMMARY_SYSTEM = (
    "You write the collapsed view of a long message from an assistant to its owner: a very short executive summary "
    "of the WHOLE message, not its opening. One sentence with the answer; a second short sentence only if one more "
    "fact truly matters. At most 35 words in all. Leave the rest out: the full message is one tap away. Use only "
    "names, figures and dates that appear in the message, written exactly as they are there; do not count, add up, "
    "average or estimate anything. No list of items, no brackets full of figures, no chain of clauses joined by "
    "semicolons, no ellipsis, no 'see below' or 'details follow', no directions to the reader. Plain text, no "
    "formatting. Reply with the summary only."
)
SUMMARY_WORDS = 45        # the prompt asks for 35; a summary past this is sent back once
SUMMARY_ATTEMPTS = 2      # the second is told what was wrong with the first
_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _figures(text: str) -> List[str]:
    return [n.replace(",", "") for n in _NUM_RE.findall(text)]


def _clean_summary(text: Any) -> str:
    out = " ".join(str(text or "").split()).strip().strip('"\u201c\u201d').strip()
    return _TAG_RE.sub("", out).strip()


def summary_problem(summary: str, full: str) -> str:
    """Why the model's summary cannot stand as the folded view, in words the model can act on; "" when it can.
    It must be finished prose with no list mark or ellipsis, short (SUMMARY_WORDS) and no blob by the rule every
    message to the owner keeps (blob: at most two sentences, 280 characters, no sentence listing four things), and every
    figure in it must appear in the reply itself: a total the model added up is a new fact, and a wrong one
    would be the first thing he reads."""
    if not summary:
        return "it was empty"
    if "\u2022" in summary or "\u2026" in summary or summary.endswith("..."):
        return "it had a list mark or an ellipsis"
    if not re.search(r"[.!?)\]\u201d\"']$", summary):
        return "its last sentence was not finished"
    from . import blob
    words, sents = len(summary.split()), blob.sentences(summary)
    if words > SUMMARY_WORDS or len(summary) > blob.MAX_CHARS:
        return f"it was {words} words long; the limit is 35, so keep the answer and at most one more fact"
    if len(sents) > blob.MAX_SENTENCES:
        return f"it had {len(sents)} sentences; the limit is two"
    if any(blob.lists_items(x) for x in sents):
        return "one sentence listed four or more things; name at most two"
    if blob.is_blob(summary):
        return "it was a block of text; write one or two short sentences"
    have = set(_figures(full))
    foreign = [n for n in _figures(summary) if n not in have]
    if foreign:
        return ("it used figures that are not written in the message (%s): use only figures that appear there, "
                "and do not count or add" % ", ".join(dict.fromkeys(foreign)))
    return ""


async def summarize(full: str, *, model: Any = None) -> str:
    """A summary of the whole of an egregiously long reply, for its folded view, by a fast tool-less model
    turn (prepare.ask_model: Claude, GATE_FAST_MODEL); a summary that is not usable (summary_problem) gets one
    more turn that is told why. "" when it fails, runs past SUMMARY_TIMEOUT_S in all, or is still not usable;
    nothing is ever sent late or lost for it."""
    ask = model
    if ask is None:
        from .prepare import ask_model as ask
    text = plain(full)

    async def attempts() -> str:
        problem = ""
        for n in range(SUMMARY_ATTEMPTS):
            system = SUMMARY_SYSTEM if not problem else f"{SUMMARY_SYSTEM} Your last summary was not usable: {problem}."
            out = _clean_summary(await ask(system, text))
            problem = summary_problem(out, text)
            if not problem:
                return html.escape(out, quote=False)
            logger.warning("[reply] summary %d for the folded view not usable (%s): %r", n + 1, problem, out[:200])
        return ""

    try:
        summary = await asyncio.wait_for(attempts(), SUMMARY_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[reply] no summary for the folded view (%s); its opening sentences go out", type(exc).__name__)
        return ""
    if not summary:
        logger.warning("[reply] no usable summary for the folded view; its opening sentences go out")
    return summary


async def prepare_summarized(text: str, mode: str, meta: Dict[str, Any], *, model: Any = None) -> Tuple[str, Dict[str, Any]]:
    """prepare(), and when the reply is folded behind More its resting view is a SUMMARY of the whole reply
    (its bold header kept above it), not the reply's opening sentences (Aaron 2026-12-12: "the collapsed should
    be more of a summary rather than a truncation"). The whole reply behind More is unchanged. A reply that is
    not folded costs no model turn; a summary that cannot be had leaves prepare()'s own resting view."""
    out, meta = prepare(text, mode, meta)
    full = meta.get("reply_full")
    if mode != "telegram" or not full:
        return out, meta
    summary = await summarize(str(full), model=model)
    if not summary:
        return out, meta
    blocks = [ln for ln in _blocks(str(full)) if ln.strip()]
    head = blocks[0].strip() if blocks and _HEADER_ONLY_RE.fullmatch(blocks[0]) else ""
    rest = spaced("\n".join(x for x in (head, summary) if x))
    meta["reply_rest"] = rest
    fb = meta.get("_fallback")
    if isinstance(fb, dict):
        meta["_fallback"] = {**fb, "text": plain(rest)}
    return rest, meta


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """The More / Less button on a reply: opens the whole reply in place, or folds it back.
    Only the owner, in his own chat, on a reply that has something folded."""
    from .. import telegram
    from . import stalebuttons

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
    opening = t.get("data") == MORE_DATA
    # One message is edited from one reading at a time: an offer taken a moment ago (its buttons
    # taken out of the stored copy) can never come back with this edit.
    async with stalebuttons.lock(t["chat_id"], t["message_id"]):
        row = manager.store.outbox_by_provider_id(f"tg:{t['chat_id']}:{t['message_id']}")
        meta = stalebuttons.meta_of(row)
        full, rest = str(meta.get("reply_full") or ""), str(meta.get("reply_rest") or "")
        if not full or not rest:
            await say()
            return {"result": "unknown"}
        meta["reply_open"] = opening
        stalebuttons._persist(manager, row or {}, meta)
        try:
            await telegram.edit_message(t["chat_id"], t["message_id"], full if opening else rest,
                                        buttons=reply_keyboard(meta, opening), html=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[reply] could not %s a reply: %s", "open" if opening else "fold", type(exc).__name__)
    await say()
    return {"result": "opened" if opening else "folded"}
