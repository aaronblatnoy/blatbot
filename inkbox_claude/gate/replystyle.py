"""How a reply to the owner reads: the run's own words, short, on a phone.

The owner, 2026-12-10: a fifteen-line answer is unusable; blobs of text are unacceptable; write well
and concisely, in the run's own words with no other model rewriting them.

So a reply to him is written by the run itself (no other model rewrites it) to one
rule, RULE below, which every run is given. Code then holds the line the rule draws:

* Nothing he reads is ever cut (the owner, 2026-12-12: never truncate; summarize
  only when it significantly reduces length). shape() sends the whole reply and drops only a
  closing "So ..." wrap-up. On Telegram an egregiously long reply is collapsed behind a "More" button
  on the same message, under a model-written summary of ALL of it (prepare_summarized), and only when
  that summary is much shorter than the reply; tap() opens and folds it. With no usable summary the
  reply goes out whole.
* Three tags carry the formatting: <b>, <i> and <blockquote>. On Telegram they become
  message entities (entities()), so nothing else in the text is ever parsed as markup;
  on iMessage, SMS and email they are removed (plain()).
"""

from __future__ import annotations
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, private as _private  # noqa: F401

import asyncio
import html
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from .outcomes import ASK_TOOL_NAME as _ASK_TOOL_NAME

logger = logging.getLogger(__name__)

FOLD_WHOLE_CHARS = 1000   # a reply is collapsed only when it is egregiously long: past this many visible characters ...
FOLD_WHOLE_LINES = 14     # ... or this many non-blank lines. Anything shorter goes out whole.
SUMMARY_MAX_SHARE = 0.4   # ... and only when its summary is at most this share of its length; else it goes out whole
SUMMARY_TIMEOUT_S = 20.0  # the fast model turns that write that summary; past it the whole reply goes out
MORE_DATA = "reply:more"
LESS_DATA = "reply:less"

# The header the reply rule shows as its example (private, per instance).
_EXAMPLE_HEADER = _private("replystyle", "example_header", "The launch plan is ready for review")
if __import__("inkbox_claude.gate.cardrules", fromlist=["x"]).header_problem(_EXAMPLE_HEADER):
    _EXAMPLE_HEADER = "The launch plan is ready for review"     # the example itself obeys the header rule
RULE = (
    "Answer the question asked in the first answer line: Yes or No for a yes/no question, or the requested value. "
    f"Never narrate bookkeeping: no Told {_OWNER_FIRST}, Sent {_OWNER_FIRST}, follow-up scheduling, or ledger notes. "
    f"WRITING TO {_OWNER_FIRST.upper()}. Write short answers for his phone, in complete, natural sentences a person would say "
    "(a bullet may be one short fact); never a clipped note to yourself. Multi-part answers start with a short bold "
    f"header (<b>{_EXAMPLE_HEADER}</b>) of 4 to 10 words that says what it is about AND what happened or what is "
    "being done (never one word, only a name, only a system, repository or file name, a bare noun like 'Vendor "
    "call', or a label like 'Feed: mail'; good: 'No time set yet for the vendor call'), then the answer line, then at most five short bullets (•), one fact each. "
    "Put a blank line between EVERY header, paragraph, section and bullet. Bold names and key values "
    "with <b>; never expose internal IDs or PR numbers unless he explicitly asks. Use only <b>, <i>, "
    "<blockquote>, no Markdown. Keep paragraphs under two phone lines and quotes under twelve words. "
    "No wrap-up, filler, or list of what you checked. If an answer has to be long, its first paragraph must be the whole answer in one or two sentences, complete on its own: that is all he sees until he opens the rest. Never end with directions like 'say X and I will Y', "
    f"'Say the word', or 'Start it now?'. If proposing ANY next action, call {_ASK_TOOL_NAME} with short options "
    "instead of writing an offer: labels at most 22 characters, e.g. MVP slice / Full spec / Not now. "
    "Never write choices into text (a numbered list of answers, 'A, B, or C?'): choices and approvals are buttons, "
    f"so they go through {_ASK_TOOL_NAME} options. "
    "Do not repeat the question or a delivery report (Done for / Asked / Where / Sent to). "
    "When asked to see texts/iMessages use texts_brief. 'My messages' after another app means that app. "
    f"Example:\n<b>{_EXAMPLE_HEADER}</b>\n\nThe first version is ready.\n\n"
    "• <b>Dana Ruiz</b> owns review.\n\n• Due <b>Dec 14, 9pm</b>.\n"
)
# No directions instead of the work (2026-12-14): asked to set a group's photo with no tool for it, a run wrote the
# steps to do it in the app ("open the group, tap the title, Edit ..."). Nothing that stops a run is ever handed
# back as instructions for the person to carry out; what was not done is said in one line, and the blocker goes in
# the run's status, where it is kept open until a tool for it exists.
NO_DIRECTIONS = (
    "When something cannot be done with the tools you have, never tell the person how to do it themselves: no "
    "steps, no menus, no where to tap or click, no 'you will need to'. Say in one plain line what was not done and "
    "what stopped it. ")
RULE = RULE + NO_DIRECTIONS
# The ask rule (askwords.py) travels with the reply rule into every run prompt.
from . import askwords as _askwords  # noqa: E402
RULE = RULE + _askwords.RULE

_TAGS = {"b": "bold", "strong": "bold", "i": "italic", "em": "italic", "blockquote": "blockquote"}
_TAG_RE = re.compile(r"</?\s*(b|strong|i|em|blockquote)\s*>", re.I)
_BULLET_RE = re.compile(r"^\s*(?:[•·‣∙\-*]|\d{1,2}[.)])\s+")
_WRAPUP_RE = re.compile(r"^\s*(?:<[^>]+>\s*)*(so[,\s]|so$|in short\b|overall\b|bottom line\b|net:|tl;?dr\b|"
                        r"in summary\b|to sum up\b)", re.I)
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z<\"'(])")


# Offers and directions: dropped only when another card's buttons already carry them. A sentence is never removed
# without a button taking its place (2026-12-15), so with none an offer line stays, whole.
_DIRECTION_RE = re.compile(r"^(?:say\b.*\b(?:I['’]ll|I will)|start it now\?|shall I\b|would you like me to\b|want me to\b|"
                           r"let me know\b|happy to\b)", re.I)
_OFFER_RE = re.compile(r"(?:say the word(?:\s+and)?\s+(?:I['’]ll|I will)|want me to|would you like me to|shall I)\s+(.+?)[?.!]*$", re.I)


_VAGUE_OFFER_RE = re.compile(r"\b(?:anything|something|whatever|anywhere|else)\b", re.I)
_VAGUE_VERBS = frozenset({"help", "assist", "handle", "do", "manage"})
_LEAD_IN_RE = re.compile(r"(?:(?:do|would|did) you|and|so|also|then|okay|ok|if so|if you like|btw|next(?: step)?)\s*[,:]?", re.I)
_ALTERNATIVES_RE = re.compile(r",|;|\bor\b", re.I)
# A label never ends on one of these: that is a phrase cut short, not an action.
_DANGLING = frozenset("to the a an of for with and or in on at by from into your my its their this that".split())
# Words that name no thing: what is left of an action once these (and its verb) go is what it acts on.
_FILLER = _DANGLING | frozenset("it them these those you me i us we he she they there here then also just now".split())
OFFER_LABEL_MAX = 40      # a whole action in his words; a longer one is not a button, it stays a sentence
ROW_LABEL_CHARS = 22      # two labels share a row only while both are this short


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


_CLAUSE_RE = re.compile(r"\s*(?:[,;]|\s[-–—]\s|\s(?:and|or|so|because|then|but|while)\s)")


def choice_label(text: str) -> str:
    """An answer's button: the answer whole when it fits (OFFER_LABEL_MAX); a longer one is its first clause, never a
    phrase stopped in its middle (2026-12-23: "Show the last 2", "Nothing, sent by"). The whole answer stays in the
    payload."""
    label = re.split(r"[(:]|\.\.\.|…", plain(str(text)), 1)[0].strip(" ?.!,;")
    label = re.sub(r"^(?:please |I['’]ll |I will |start the |build the |create the )", "", label, flags=re.I)
    if len(label) > OFFER_LABEL_MAX:
        label = re.sub(r"^the ", "", label, flags=re.I)
    if len(label) > OFFER_LABEL_MAX:
        first = _CLAUSE_RE.split(label, 1)[0].strip()
        label = first if 0 < len(first) <= OFFER_LABEL_MAX else short_label(label)
    words = label.split()
    while len(words) > 1 and words[-1].lower().strip(".,") in _DANGLING:
        words.pop()
    label = " ".join(words)
    return label[:1].upper() + label[1:] if label else "Continue"


def choice_rows(labels: List[str]) -> List[List[int]]:
    """How answer buttons share rows, as their indexes: two short ones to a row; one that needs the width is alone."""
    rows: List[List[int]] = []
    for i, label in enumerate(labels):
        if rows and len(rows[-1]) == 1 and max(len(label), len(labels[rows[-1][0]])) <= ROW_LABEL_CHARS:
            rows[-1].append(i)
        else:
            rows.append([i])
    return rows


def offer_label(action: str, *, single: bool = True) -> str:
    """The button label for an action: the whole action in his words, or "" when it cannot be one.

    Never a cut phrase (the owner, 2026-12-15: a button read "Push, reschedule, or"). A label is the action as
    written, up to OFFER_LABEL_MAX characters; one that is longer, ends on a joining word, or (single) lists
    alternatives or names nothing in particular ("anything", "help") is not a label, and what it came from
    stays a sentence. `single` is False for choices he is given as a list, where each item is its own label."""
    label = re.split(r"[(:]|\.\.\.|…", plain(str(action or "")), 1)[0].strip(" ?.!,;")
    label = re.sub(r"^(?:please |I['’]ll |I will )", "", label, flags=re.I).strip()
    words = label.split()
    if not words or len(label) > OFFER_LABEL_MAX or words[-1].lower().strip(".,") in _DANGLING:
        return ""
    if single and (_ALTERNATIVES_RE.search(label) or _VAGUE_OFFER_RE.search(label)
                   or words[0].lower() in _VAGUE_VERBS):
        return ""
    return label[0].upper() + label[1:]


def offer_rows(action: str, go: str = "offer:go") -> list:
    """The buttons for an offer: its whole label, and Not now. A long label gets a row of its own."""
    label = offer_label(action)
    go_button, no_button = {"text": label, "callback_data": go}, {"text": "Not now", "callback_data": "offer:no"}
    return [[go_button, no_button]] if len(label) <= ROW_LABEL_CHARS else [[go_button], [no_button]]


def _object_words(action: str) -> List[str]:
    """What an action acts on: its words after the verb, without pronouns and joining words."""
    words = [w.lower().strip(".,'’\"") for w in re.findall(r"[\w'’-]+", plain(action))][1:]
    return [w for w in words if w not in _FILLER and len(w) > 2]


def _names_object(shown: str, action: str) -> bool:
    """Whether the lines above already name what the action acts on (a word of five letters is enough to match)."""
    wanted = _object_words(action)
    seen = plain(shown).lower()
    return bool(wanted) and 2 * sum(1 for w in wanted if w[:5] in seen) >= len(wanted)


def offer(text: str, *, buttons: bool = True) -> Tuple[str, str]:
    """Extract only a trailing opt-in offer; never execute it without a tap. The offer is the last SENTENCE
    of the last line, taken whole (the owner, 2026-12-15: a reply was cut after "Anything you" and its button
    read "Push, reschedule, or"): earlier sentences stay as written, the offer sentence goes with its bullet
    mark, and tags inside the sentence do not hide it. A sentence the trigger sits in the middle of ("Anything
    you want me to ...") is not an offer, and neither is one that names no single thing to do ("anything",
    "push, reschedule, or cover"): it stays as written, with no button.

    With `buttons`, what is returned also says what tapping will do: a line "I can <action>." goes where the
    offer was, unless the lines above already name what it acts on; an action that is only a pronoun ("start
    it") needs words above it to stand on, else it is no offer. Without them (the buttons are another card's)
    the sentence is simply taken out."""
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
    raw_action = match.group(1).strip(" ?.! ")
    if not raw_action:
        return text, ""
    starts = [m.end() for m in _SENTENCE_END_RE.finditer(body) if m.end() <= match.start()]
    sentence_start = starts[-1] if starts else 0
    lead_in = body[sentence_start:match.start()].strip()
    if lead_in and not _LEAD_IN_RE.fullmatch(lead_in):
        return text, ""         # "Anything you want me to ...": the offer is a part of a sentence, never all of one
    if (_VAGUE_OFFER_RE.search(body[sentence_start:]) or _ALTERNATIVES_RE.search(raw_action)
            or raw_action.split()[0].lower() in _VAGUE_VERBS):
        # "Want me to check anything?" or "...push, reschedule, or cover?" names nothing to do. Turned into a
        # button it left "Hey!" over [Check anything], or a label cut to "Push, reschedule, or".
        return text, ""
    if buttons and not offer_label(raw_action):
        return text, ""
    before = body[:sentence_start].rstrip()
    kept = lines[:idx]
    if before:
        if "<" not in last and "&" not in last:
            cut = last.index(bare) + (mark.end() if mark else 0) + sentence_start
            kept.append(last[:cut].rstrip())
        else:
            kept.append((mark.group(0) if mark else "") + html.escape(before, quote=False))
    above = "\n".join(kept).rstrip()
    if buttons:
        pronoun_only = not _object_words(raw_action)
        if pronoun_only and not plain(above):
            return text, ""
        if pronoun_only or not _names_object(above, raw_action):
            first = raw_action.split()[0]
            said = raw_action[0].lower() + raw_action[1:] if first.istitle() and first != "I" else raw_action
            above = (above + "\n" if above else "") + (mark.group(0) if mark else "") + "I can " + html.escape(said, quote=False) + "."
    return above, raw_action[0].upper() + raw_action[1:]


_NUMBERED_RE = re.compile(r"^\s*(\d{1,2})[.)]\s+(\S.*?)\s*$")
_QUESTION_WORDS = ("is", "are", "was", "were", "do", "does", "did", "can", "could", "would", "will", "should",
                   "have", "has", "what", "which", "who", "when", "where", "why", "how", "if", "whether")
_OR_SPLIT_RE = re.compile(r",\s*(?:or\s+)?|\s+or\s+", re.I)
# The first "item" of a question that is only the start of its sentence ("want me to push", "should I open"):
# what follows is not a list of choices but the rest of one question.
_ASKING_RE = re.compile(r"\b(?:want|like|need|prefer|shall|should|can|could|you|me)\b|^i\b", re.I)


def options_in(text: str) -> Tuple[str, List[str], bool]:
    """Choices a reply to the owner spells out in its own words, as (the text, the choices, whether the
    choices were a numbered list that the buttons replace). The owner, 2026-12-12: an approval ask always has
    its buttons, never a numbered list in plain text. Two shapes only, both ending the reply on a question:
    a trailing numbered list of two to four short items, and a closing question that lists short
    alternatives after a colon or as three or more ("open it, check its status, or the report build?").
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
    if _VAGUE_OFFER_RE.search(sentence):
        return raw, [], False      # "anything you want me to push, reschedule, or cover?" lists no choices
    lead, colon, tail = sentence.rpartition(":")
    tail = tail if colon else sentence
    items = [p.strip(" .") for p in _OR_SPLIT_RE.split(tail) if p.strip(" .")]
    if (2 <= len(items) <= 4 and (colon or len(items) >= 3) and all(len(p.split()) <= 6 for p in items)
            and items[0].split()[0].lower() not in _QUESTION_WORDS and len(set(items)) == len(items)
            and not _ASKING_RE.search(items[0])):
        return raw, [it[0].upper() + it[1:] for it in items], False
    return raw, [], False


def _u16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def entities(text: str) -> Tuple[str, List[Dict[str, Any]]]:
    """(plain text, Telegram entities) for a reply written with <b>, <i> and <blockquote>.
    Any other "<" stays as written. An unclosed tag closes at the end; a stray closing tag
    is dropped. HTML escapes (&amp; &lt; &gt;) are read as the characters they stand for. A message laid out with a
    card's marks (a photo's caption) is read the same way; a link there is its words and its address."""
    from .. import telegram
    if telegram.is_card(text):
        text = telegram.to_html(telegram._LINK_RE.sub(lambda m: f"{m.group(2)} ({m.group(1)})", str(text)))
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
        if kind == "blockquote":
            continue        # no quoted block on anything sent (2026-12-18): its words stay plain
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


def shape(text: str, *, buttons: bool = False) -> Tuple[str, str]:
    """(the reply as it goes out, ""): always the whole reply. Nothing is ever cut from it: no ellipsis, no
    opening sentences standing in for the rest, no first five of eight bullets (the owner, 2026-12-12:
    never truncate; summarize only when it significantly reduces length). Whether an
    egregiously long reply is collapsed behind More, under a summary of all of it, is decided where a model
    can write that summary (prepare_summarized). A closing wrap-up paragraph ("So ...") is still dropped:
    it restates the reply and is never worth sending. The second value is kept for callers that unpack two."""
    full_lines = _blocks(str(text or "").strip())
    while full_lines and (not full_lines[-1].strip() or
                          ((_WRAPUP_RE.match(full_lines[-1]) or (buttons and _DIRECTION_RE.match(plain(full_lines[-1])))) and len([ln for ln in full_lines if ln.strip()]) > 1)):
        full_lines.pop()
    return spaced("\n".join(full_lines)), ""


def foldable(full: str) -> bool:
    """Egregiously long: past FOLD_WHOLE_CHARS visible characters or FOLD_WHOLE_LINES non-blank lines. Only
    such a reply may be collapsed under a summary (the owner, 2026-12-12: no
    More / Less on a short reply; only an egregiously long one, and not aggressively)."""
    lines = len([ln for ln in str(full or "").splitlines() if ln.strip()])
    return _visible_len(full) > FOLD_WHOLE_CHARS or lines > FOLD_WHOLE_LINES


_BOOKKEEPING = re.compile(
    r"^(?:(?:I(?:'ve| have)?|We)\s+)?(?:"
    r"(?:told|sent|notified|informed|replied to)\s+(?:" + re.escape(_OWNER_FIRST) + r"|the owner)\b|"
    r"(?:follow[- ]?up|reminder|check[- ]?back)\s+(?:set|scheduled|armed|created)\b|"
    r"(?:set|scheduled|armed|created)\s+(?:a |the )?(?:follow[- ]?up|reminder|check[- ]?back)\b|"
    r"(?:noted|recorded|logged|saved|updated)\s+(?:it |this |that )?(?:in |to )?(?:the )?(?:ledger|task ledger|audit log)\b)", re.I)


def clean_notes(text: str) -> str:
    """Working notes never survive in the answer or its expanded More text."""
    return "\n".join(line for line in str(text or "").splitlines()
                     if not _BOOKKEEPING.search(_BULLET_RE.sub("", plain(line)).strip()))


def prepare(text: str, mode: str, meta: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """A reply to the owner made ready for its surface, always whole: on Telegram with its formatting,
    elsewhere plain. Collapsing an egregiously long one under a summary is prepare_summarized's."""
    meta = dict(meta or {})
    # The header rule (gate/cardrules.py): a bold header that breaks it is rebuilt from the reply's own words.
    from . import cardrules
    text = cardrules.fix_text_header(text, kind="reply", where="reply")
    own = not meta.get("telegram_buttons")      # buttons already on the reply are another card's; mine are made here
    text, action = offer(clean_notes(text), buttons=own)
    if action and own:
        meta["reply_action"] = action
        if meta.get("_request_id"):
            meta["action_request_id"] = meta["_request_id"]
        meta["telegram_buttons"] = offer_rows(action)
    if not meta.get("telegram_buttons") and meta.get("conversation_kind", "direct") == "direct":
        shown, choices, _ = options_in(text)
        labels = [offer_label(c, single=False) for c in choices]
        if choices and mode == "telegram" and all(labels):
            text = shown            # the buttons carry the list; iMessage and SMS keep it as written
            meta["reply_options"] = choices
            per = 2 if all(len(x) <= ROW_LABEL_CHARS for x in labels) else 1
            meta["telegram_buttons"] = [
                [{"text": labels[i], "callback_data": f"offer:o{i}"} for i in range(row * per, min(len(labels), (row + 1) * per))]
                for row in range((len(labels) + per - 1) // per)]
    full, _ = shape(text or "Choose the next step.", buttons=not own)
    meta["_reply_shaped"] = True
    if mode == "telegram":
        fb = meta.get("_fallback")
        if isinstance(fb, dict):
            meta["_fallback"] = {**fb, "text": plain(full)}
        return full, meta
    return plain(full), meta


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


async def summarize(full: str, *, model: Any = None, system: str = "", problem_of: Any = None) -> str:
    """A summary of the whole of an egregiously long reply, for its folded view, by a fast tool-less model
    turn (prepare.ask_model: Claude, GATE_FAST_MODEL); a summary that is not usable (summary_problem) gets one
    more turn that is told why. "" when it fails, runs past SUMMARY_TIMEOUT_S in all, or is still not usable;
    nothing is ever sent late or lost for it. An ask card (gate/askcard.py) gives its own instruction
    (`system`) and its own stricter check (`problem_of`, which still applies summary_problem); a reply
    passes neither and is summarized exactly as before."""
    ask = model
    if ask is None:
        from .prepare import ask_model as ask
    text = plain(full)
    base = system or SUMMARY_SYSTEM
    check = problem_of or summary_problem

    async def attempts() -> str:
        problem = ""
        for n in range(SUMMARY_ATTEMPTS):
            system = base if not problem else f"{base} Your last summary was not usable: {problem}."
            out = _clean_summary(await ask(system, text))
            problem = check(out, text)
            if not problem:
                return html.escape(out, quote=False)
            logger.warning("[reply] summary %d for the folded view not usable (%s): %r", n + 1, problem, out[:200])
        return ""

    try:
        summary = await asyncio.wait_for(attempts(), SUMMARY_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[reply] no summary for the folded view (%s); the whole reply goes out", type(exc).__name__)
        return ""
    if not summary:
        logger.warning("[reply] no usable summary for the folded view; the whole reply goes out")
    return summary


async def prepare_summarized(text: str, mode: str, meta: Dict[str, Any], *, model: Any = None) -> Tuple[str, Dict[str, Any]]:
    """prepare(), and on Telegram an egregiously long reply (foldable) is collapsed behind More under a
    SUMMARY of the whole reply (its bold header kept above it). The owner, 2026-12-12: never truncate;
    summarize only when it significantly reduces length.

    * Never a cut: with no usable summary (the model failed, ran long, or broke summary_problem's rules twice)
      the whole reply goes out, with no More button.
    * Only when it pays: the collapsed view must be at most SUMMARY_MAX_SHARE of the reply's length, else
      the whole reply goes out.
    * The whole reply behind More is unchanged, and it is what a failed Telegram send falls back to on
      iMessage, where there is no More. A reply that is not foldable costs no model turn."""
    out, meta = prepare(text, mode, meta)
    if mode != "telegram" or not foldable(out):
        return out, meta
    summary = await summarize(out, model=model)
    if not summary:
        return out, meta
    blocks = [ln for ln in _blocks(out) if ln.strip()]
    head = blocks[0].strip() if blocks and _HEADER_ONLY_RE.fullmatch(blocks[0]) else ""
    rest = spaced("\n".join(x for x in (head, summary) if x))
    if _visible_len(rest) > SUMMARY_MAX_SHARE * _visible_len(out):
        logger.info("[reply] the summary would not shorten the reply much (%d of %d characters); it goes out whole",
                    _visible_len(rest), _visible_len(out))
        return out, meta
    meta["reply_rest"], meta["reply_full"] = rest, out
    meta["telegram_buttons"] = (meta.get("telegram_buttons") or []) + [[{"text": "More", "callback_data": MORE_DATA}]]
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
