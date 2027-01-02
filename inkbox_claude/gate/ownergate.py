"""THE gate every message to the owner passes: what each kind of message is, the rules every kind keeps, and the
rebuilding of one that breaks a rule.

The owner, 2027-01-01: his messages were still walls of text with no buttons, however often he had asked, because each
fix reached one kind of message and not the cause. The card rules (gate/cardspec.py) held the cards about suggested
tasks and emails only. A result, a session's prompt, a notice, a schedule's text and a goal's each laid itself out, and
nothing checked them, so a rule he gave landed on one of them and was missing on the rest. So:

* KINDS is every kind of message sent to him on its own, as data. Each is in cardspec.SPECS with the same rules. A
  message that is not a reply to what he just said, or that carries buttons, is one of these kinds or a card of the
  other table; one that names no kind is never sent as it is: it is laid out as a notice, and the log says so.
* UNIVERSAL is what every kind keeps. What lands in his chat is a screen and is held to the rules of one (the owner,
  2027-01-01): under a bold header that says something, a line is "Label: value", an item under a label, or somebody's
  own words, never a bare sentence; one name and one order for the same thing on every kind (NAMES, ORDER); a value takes
  two lines of a phone at most and a list five items, two under a value, with all of it behind More (`folded`); no wording on how to work the
  message, whose buttons are the controls; no steps, file paths, identifiers or links a mail filter rewrote; a question
  has its buttons, and a kind that needs his decision always has one.
* `checked` runs at the one function that sends to him (manager.send_to_approver) and `final` once more on the very
  words that go out (manager.send), so a path that goes round the first still meets the second. A message that breaks a
  rule is laid out again by code from its own words (`relaid`: blocks of a label and what stands under it) and checked
  again; one that still breaks a rule goes in the last-resort form. Every word is kept but a direction's, which becomes
  the button it describes, or stays in words on a channel with no buttons.
* A card about a suggested task or an email has its own sections (gate/cardspec.py); its lines keep the same rules
  (`card_problems`), and what every card shares is put one way by `card_finished`.
* Every kind has one whole example in tests/fixtures/message_goldens.json. The suite fails on a kind with none.
* A reply to what he just said keeps its own shape; it still loses a rewritten link, has a long paragraph broken at its
  sentences, and gets its buttons when it asks him a question with an answer code can name (`question_buttons`).
* COUNTS is what the gate did since the process started; it is in the health output and on each log line. `unchecked` is
  how many messages that were not replies went out breaking a rule. It should stay 0.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

WRITE_UP = "Write-up"       # the heading of a text he needs whole
PROSE_MAX = 350             # characters of one paragraph of free prose
LABEL_MAX = 60

UNIVERSAL = ("bold header", "nothing bare", "no numbered steps", "no long prose", "a question has its buttons",
             "no rewritten link", "short values", "no direction", "no path", "one name", "one order", "a decision has buttons")
FOLDS = ("is longer than two lines", "has more than")      # what More holds: no fault of a message, only of it at rest

# `head`: its header when its own words give none that says something. `bare`: the label the first line with none gets.
# `own_header`: its first line is fixed by the code that makes it, or is somebody's own words, so the header rule on the
# wording does not apply (it is still bold). `exempt`: the whole message is somebody's own words (a proof's caption), held
# only to the rules about links and identifiers. `reply`: it answers what he just said and keeps a reply's shape.
# `buttons`: it needs his decision, so it always has its buttons; a kind without it is declared as needing none.
# `reasons`: under a header that says it could not be done, its first words are what stopped it.
# `asks`: its first line is the question itself. Each has one example in tests/fixtures/message_goldens.json.
KINDS: Dict[str, Dict[str, Any]] = {
    "result": {"head": "Your result is ready now", "bare": "Found", "is": "what came of work done for him alone"},
    "update": {"head": "Here is where it stands now", "bare": "Found",
               "is": "a run's own words to him that answer nothing he just said"},
    "answer": {"bare": "", "is": "a reply to what he said that carries buttons", "reply": True, "own_header": True},
    "notice": {"head": "There is news for you", "bare": "Found", "reasons": True, "is": "something that happened, nothing to approve"},
    "status": {"head": "A request has ended", "bare": "Found", "is": "how a request someone made ended"},
    "message copy": {"head": "Somebody wrote to your assistant", "bare": "Message",
                     "is": "a copy of what somebody wrote"},
    "heads-up": {"head": "Work has started for somebody", "bare": "Asked",
                 "is": "work taken on for somebody in a group"},
    "told": {"head": "Somebody asked you for something", "bare": "Asked",
             "is": "something somebody asked him to do or to know"},
    "news": {"head": "Something new is worth knowing", "bare": "Found",
             "is": "arriving items worth knowing, nothing to do"},
    "not done": {"head": "Some work could not be done", "bare": "Blocked", "is": "work that could not be done, and why"},
    "write failed": {"head": "A write you approved did not go through", "bare": "Blocked",
                     "is": "a write he approved that did not go through"},
    "build": {"head": "A code change has news", "bare": "Blocked", "is": "what became of a code change"},
    "sent": {"head": "A message went out for you", "bare": "Message",
             "is": "a message that went out under a rule of his"},
    "change ask": {"head": "Somebody wants to change your work", "bare": "Change",
                   "is": "somebody wants to change his work: Apply or Skip", "buttons": True},
    "step limit": {"head": "A run has stopped early", "bare": "Blocked",
                   "is": "a run stopped early: keep going or stop", "buttons": True},
    "limit": {"head": "The usage limit holds your work", "bare": "Found", "is": "the usage limit holds work"},
    "held list": {"bare": "Held", "is": "the work the usage limit held, a Run and a Drop each", "buttons": True,
                  "own_header": True},
    "goal": {"head": "Your goals have changed", "bare": "Goals", "is": "goals added or changed"},
    "due": {"bare": "Due", "is": "coursework due soon", "own_header": True},
    "meeting": {"bare": "Link", "is": "a meeting about to start", "own_header": True},
    "schedule": {"head": "Your schedule has run", "bare": "Found", "reasons": True, "is": "what a schedule of his found"},
    "follow-up": {"head": "A check-back has an answer", "bare": "Found", "is": "what a check-back found"},
    "question": {"head": "Your answer is needed", "asks": True, "bare": "Context", "is": "a run's own question to him, its answers as buttons", "buttons": True,
                 "own_header": True},
    "access": {"bare": "Access", "is": "a run asks to use something it was not given", "buttons": True,
               "own_header": True},
    "start": {"bare": "Work", "is": "work that waits for his go-ahead", "buttons": True, "own_header": True},
    "session prompt": {"bare": "Command", "is": "a coding session waits for his yes", "own_header": True},
    "session question": {"bare": "Question", "is": "a coding session asks him a question", "own_header": True},
    "proof": {"bare": "", "is": "pictures of finished work and what they show", "exempt": True},
}
BY_OUTBOX = {"notice": "notice", "schedule": "schedule", "late_result": "answer"}    # an outbox kind that says it

SECTIONS = (
    {"name": "header", "required": True, "rule": "the first line, bold: what it is about and what happened"},
    {"name": "source", "required": False, "starts": "↩ ", "rule": "who, where and when: what set it off"},
    {"name": "original", "required": "when it rests on something that came in", "label_starts": "Original ",
     "rule": "the original under its own heading (cardspec.original_block), as it was written, whole"},
    {"name": "body", "required": False, "rule": "the bottom line first, then labelled lines, each list under its label"},
    {"name": "files", "required": False, "rule": "the files that go with it, by name"},
)
# The headings and labels whose words are somebody's own: kept exactly as written, however long.
OWN_LABELS = ("Message", "Description", "Instructions", "Command", "Draft", WRITE_UP, "Text", "Body", "Question", "Asked")

OUTCOME = "_card_gate"      # on a message's meta until it is counted: what the gate did to it, and the rules it had broken
COUNTS: Dict[str, int] = {"sent": 0, "as built": 0, "laid out again": 0, "last resort": 0, "unchecked": 0, "undeclared": 0,
                          "replies": 0}

RULES: Dict[str, str] = {
    "bold header": "its first line is not a bold header",
    "header says": "its header is {why}",
    "nothing bare": "a line that is no labelled line and no item under one: {line!r}",
    "no numbered steps": "a numbered list of steps",
    "no long prose": "a paragraph of {n} characters: {line!r}",
    "a question has its buttons": "it asks a question and has no button",
    "a decision has buttons": "it needs his decision and has no button",
    "no rewritten link": "a link a mail filter rewrote",
    "short values": "{label!r} is longer than two lines",
    "short list": "{label!r} has more than {n} items",
    "no direction": "a sentence that tells him how to work it: {line!r}",
    "no path": "a file's whole path: {line!r}",
    "one name": "{label!r} is called {known!r} on every message",
    "one order": "{label!r} stands after {after!r}",
}


def rule(name: str, **kw: Any) -> str:
    return RULES[name].format(**kw) if kw else RULES[name]


# -- reading a message -------------------------------------------------------------------------------------------

def _tg() -> Any:
    from .. import telegram
    return telegram


# The labels of ours that end an original's own lines (its "Due" or "When" is its own).
ENDS_ORIGINAL = ("Session", "Who", "Asked", "Question", "Context", "Answer", "Tried", "Found", "Needs you", "Next",
                 "Blocked", "Note", "Write-up", "File", "Record", "Records", "Goal", "Goals", "Why", "Result", "Also", "To do",
                 "Could not be drafted")


HEADER_LINES = ("From", "To", "Cc", "Date", "Subject", "Message", "Link")     # of an email's original, or the next one's
_SAID_AT = re.compile(r", .*\d:\d\d [AP]M$")        # "Dana Lee, Fri 1/2 5:40 PM": a line of a chat's original


class Row:
    """One line of a message: its words, and whether it is a heading, a labelled line or a bullet."""
    __slots__ = ("raw", "text", "heading", "label", "rest", "bullet", "number", "own", "source")

    def __init__(self, raw: str):
        t = _tg()
        self.raw = raw
        self.text = t.visible(raw).strip()
        bold, rest = _lead_bold(raw)
        self.label = self.rest = ""
        self.heading = False
        if bold and bold.endswith(":") and len(bold) <= LABEL_MAX * 2:
            self.label, self.rest = bold[:-1].strip(), rest.strip()
        elif bold and rest.lstrip().startswith(":") and len(bold) <= LABEL_MAX * 2:
            self.label, self.rest = bold, rest.lstrip()[1:].strip()
        elif bold and not rest.strip(" .:"):
            self.heading = True
        self.bullet = bool(re.match(r"^[•·‣∙]\s", self.text))
        self.number = bool(re.match(r"^\d{1,2}[.)]\s+\S", self.text)) and not self.heading
        self.source = self.text.startswith("↩")
        self.own = False


def _lead_bold(raw: str) -> Tuple[str, str]:
    """(the bold words a line opens with, the words after them), both as they read; ("", line) when it opens plain."""
    t = _tg()
    s = raw.lstrip()
    hidden = [c for c in t._HIDDEN if c not in t.BOLD]
    while s and s[0] in hidden:
        s = s[1:].lstrip()
    if not s.startswith(t.BOLD[0]):
        return "", t.visible(raw).strip()
    inner, _, after = s[len(t.BOLD[0]):].partition(t.BOLD[1])
    return t.visible(inner).strip(), t.visible(after)


def own_headings() -> Tuple[str, ...]:
    from . import cardspec
    return (cardspec.ORIGINAL_OPENING, WRITE_UP, cardspec.SENT, cardspec.SAVED) + cardspec.SENT_BLOCKS


def rows_of(text: str) -> List[Row]:
    """The message's lines, each knowing whether it is inside somebody's own words."""
    out = [Row(ln) for ln in str(text or "").split("\n")]
    theirs = own_headings()
    block = label = gap = words = False     # words: the block has come to what somebody wrote
    notes = 0                   # a meeting note's own words stand under "Note", which is also a label of ours
    for i, r in enumerate(out):
        if not i or not r.text:
            r.own = bool(i) and (block or label)
            gap = True
            continue
        if block and gap and words and r.label and r.label not in HEADER_LINES and not _SAID_AT.search(r.label):
            block = False               # their words carry no bold label of their own: this one is ours
        if block and gap and r.label in ENDS_ORIGINAL:
            if r.label == NOTE and notes:
                notes = 0
            else:
                block = False
        gap = False
        words = not r.heading and (words or r.label == "Message" or bool(_SAID_AT.search(r.label)))
        if r.heading:
            block, label = r.text.startswith(theirs), False
            notes = int(r.text == "Original meeting note")
            r.own = block
        elif block:
            r.own = True
        elif r.label:
            label = r.label in OWN_LABELS
            r.own = label
        else:
            r.own = label
    return out


_URL_RE = re.compile(r"https?://\S+")
_QUESTION_END = re.compile(r"\?[\"'”’)]*$")


def asks_question(text: str) -> bool:
    """It asks him something: a Question line, or its last line, outside somebody's own words, is a question."""
    rows = [r for r in rows_of(text) if r.text]
    if any(r.label == QUESTION and _QUESTION_END.search(r.text) for r in rows):
        return True
    while len(rows) > 1 and (rows[-1].source or rows[-1].label in ("File", NOTE, "Link") or rows[-1].text.startswith("File:")):
        rows.pop()
    if rows and re.match(r"^[“\"].*[”\"]$", rows[-1].text):
        return False                    # what somebody else said, in quotation marks: theirs, not a question to him
    return bool(rows) and not rows[-1].own and bool(_QUESTION_END.search(rows[-1].text))


def _buttons(rows: Any) -> List[str]:
    """The names of a message's controls, without More and Less, which open it and decide nothing."""
    return [str(b.get("text") or "") for row in rows or [] for b in row if isinstance(b, dict) and
            str(b.get("text") or "") not in ("More", "Less")]


def problems(kind: str, text: str, buttons: Any = None) -> List[str]:
    """Every universal rule the message breaks. Pure code. `buttons` None: a channel with none."""
    from . import cardrules, mailquote
    spec = KINDS.get(kind) or {}
    out: List[str] = []
    if mailquote.unwrap_links(text) != str(text or ""):
        out.append(rule("no rewritten link"))
    if spec.get("exempt"):
        return out
    rows = rows_of(text)
    if not rows or not rows[0].text:
        return out + [rule("bold header")]
    labels = _buttons(buttons)
    if spec.get("reply"):
        out += _reply_problems(rows)
    else:
        head, rest = _lead_bold(rows[0].raw)
        if not head or (rest.strip(" .:") and not spec.get("own_header")):
            out.append(rule("bold header"))
        elif not spec.get("own_header") and kind in KINDS:
            why = cardrules.header_problem(head, short_ok=True)
            if why:
                out.append(rule("header says", why=why))
        if is_direction(head):
            out.append(rule("no direction", line=head[:60]))
        out += _screen_problems(rows[1:], numbers=any(re.search(r"\b1\b", x) for x in labels), keep=labels + _reasons(spec))
        if buttons is not None and spec.get("buttons") and not labels:
            out.append(rule("a decision has buttons"))
    if buttons is not None and not labels and asks_question(text):
        out.append(rule("a question has its buttons"))
    return out


def _reply_problems(rows: Sequence[Row]) -> List[str]:
    """A reply over its buttons keeps its own shape: its first line bold when it is short and more follows, no long
    paragraph."""
    short = len(rows[0].text.split()) <= HEADER_SENTENCE and any(r.text for r in rows[1:])
    out = [rule("bold header")] if short and not _lead_bold(rows[0].raw)[0] else []
    for r in rows[1:]:
        if len(_URL_RE.sub("", r.text)) > PROSE_MAX:
            out.append(rule("no long prose", n=len(r.text), line=r.text[:40]))
    return out


def _screen_problems(rows: Sequence[Row], *, numbers: bool = False, keep: Sequence[str] = ()) -> List[str]:
    """What is on the screen under the header that a screen may not have: a line that is neither "Label: value" nor an
    item under a label, a value over two lines, a long list, a direction, a path, another name or order for the same thing."""
    out: List[str] = []
    at, after, label, items, most, numbered = -1, "", "", 0, ITEMS_MAX, 0
    block = False
    for r in rows:
        if not r.text or r.source:
            continue
        if r.own and r.heading:
            block, label, items = True, r.text, 0
        elif r.own and block:
            continue
        elif r.label:
            block, label, items, most = False, r.label, 0, UNDER_MAX if r.rest else ITEMS_MAX
        if (r.own and r.heading) or (r.label and r.label not in keep):
            name, rank = name_of(label), _rank(label)
            if name != label:
                out.append(rule("one name", label=label, known=name))
            if 0 <= rank < at:
                out.append(rule("one order", label=label, after=after))
            elif rank >= 0:
                at, after = rank, label
        if r.own and r.label != QUESTION:
            continue
        words = r.rest if r.label else re.sub(r"^[•·‣∙]\s+", "", r.text)
        if r.heading or not (r.label or r.bullet and label):
            out.append(rule("nothing bare", line=r.text[:60]))
            numbered += r.number
            continue
        if r.bullet:
            items += 1
            numbered += bool(re.match(r"^\d{1,2}[.)]\s", words))
            if items == most + 1:
                out.append(rule("short list", label=label, n=most))
        if _seen(words) > VALUE_MAX:
            out.append(rule("short values", label=label))
        if is_direction(words):
            out.append(rule("no direction", line=words[:60]))
        if _PATH.search(words):
            out.append(rule("no path", line=words[:60]))
    if numbered > 1 and not numbers:
        out.append(rule("no numbered steps"))
    return out


# -- a card about a suggested task or an email ----------------------------------------------------------------------------
#
# Its sections and their order are cardspec's. What stands in them is held to the same rules as every other message: a
# line under its header is a heading, "Label: value", an item of a list, or somebody's own words.

_PLAIN_LABEL = re.compile(r"^[^\s:][^:.?!\n]{0,59}:(?:\s|$)")


def _card_rows(text: str) -> List[Tuple[Row, str]]:
    """(each line of a card that is its own, its fault: "bare", "long", "direction" or "")."""
    out: List[Tuple[Row, str]] = []
    under = False                       # a heading or a label an item can stand under
    alone = False                       # the line above is a label with its words on the next one
    for n, r in enumerate(rows_of(text)):
        if not n or not r.text or r.source or r.own:
            under, alone = under and (not r.text or r.own), False
            out.append((r, ""))
            continue
        plain = bool(_PLAIN_LABEL.match(r.text))
        words = r.rest if r.label else r.text.split(":", 1)[1].strip() if plain else re.sub(r"^[•·‣∙]\s+", "", r.text)
        fault = ""
        label = r.label or (r.text.split(":", 1)[0] if plain else "")
        if label in ("", NOTE, NEXT) and is_direction(words):
            fault = "direction"         # under any other label it is what the assistant would do ("What: Click Send")
        elif not (r.heading or r.label or plain or alone or (r.bullet or r.number) and under):
            fault = "bare"          # numbered lines under a heading are the steps an email card of his own has (cardspec)
        elif not r.heading and _seen(words) > VALUE_MAX and len(sentences(words)) > 1:
            fault = "long"
        under = bool(r.heading or r.label or plain or alone or (r.bullet or r.number) and under)
        alone = bool(r.label and not r.rest or plain and r.text.endswith(":"))
        out.append((r, fault))
    return out


def card_problems(text: str) -> List[str]:
    """What is on a card that a screen may not have."""
    said = {"bare": "nothing bare", "direction": "no direction"}
    return [rule("short values", label=r.label or r.text[:40]) if fault == "long" else rule(said[fault], line=r.text[:60])
            for r, fault in _card_rows(text) if fault]


def card_tidied(text: str) -> str:
    """The card with only those lines put right: a direction goes, a bare line gets a label, and a long value becomes its
    first sentence over a list of the others. Everything else on it is as its builder wrote it."""
    from . import outline
    t = _tg()
    out: List[str] = []
    rows = _card_rows(text)
    source = next((f" {r.text} ".casefold() for r, _f in rows if r.source), "")
    for r, fault in rows:
        if fault == "direction" or fault == "bare" and re.sub(r"[.:]$", "", r.text).casefold() in source:
            continue                    # a direction, or a name the source line already says
        if fault == "bare":
            out.append(f"{bold(NOTE + ':')} {r.raw.strip()}" if t.LINK[0] in r.raw else f"{bold(NOTE + ':')} {r.text}")
        elif fault == "long" and t.LINK[0] not in r.raw:
            plain = bool(not r.label and not r.bullet and _PLAIN_LABEL.match(r.text))
            words = r.rest if r.label else r.text.split(":", 1)[1].strip() if plain else re.sub(r"^[•·‣∙]\s+", "", r.text)
            first, *others = sentences(words)
            lead = f"{bold((r.label or r.text.split(':', 1)[0]) + ':')} " if r.label or plain else outline.BULLET
            out += [lead + first] + [outline.BULLET + x for x in others]
        else:
            out.append(r.raw)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


_QUOTED_ASK = re.compile(r"^↩ (?P<who>[^:\n]{1,80}): (?P<words>\S.*) · (?P<when>[^·\n]*\d{1,2}:\d\d [AP]M)$")
_UNBOLD = re.compile(r"(?m)^(Next|Needs|File): (?=\S)")


def card_finished(text: str, kind: str = "", *, opened: bool = False) -> str:
    """A card as its builder laid it out, with what every card shares put the same way: its labels bold, and what
    somebody asked under its own heading, right after who and when (never a quotation at the foot). A card that is not
    laid out with marks is left alone, and so are the lines of a text no request is behind (no `kind`). `opened`: what More opens, whose words (a brief, a summary) stay as written."""
    from . import cardspec, ownertext
    t = _tg()
    s = str(text or "")
    if not t.is_card(s):
        return s
    if kind and not opened and kind not in KINDS and card_problems(s):
        s = card_tidied(s)
    b0 = t.BOLD[0]
    s = _UNBOLD.sub(lambda m: f"{bold(m.group(1) + ':')} ", s)
    parts = s.split("\n\n")
    if any(p.startswith(b0 + cardspec.ORIGINAL_OPENING) for p in parts):
        return s
    at = next((i for i, p in enumerate(parts) if i and t.visible(p).strip().startswith("↩")), 0)
    m = _QUOTED_ASK.match(t.visible(parts[at]).strip()) if at else None
    if not m:
        return s
    who, _, place = m.group("who").partition(" in ")
    words = m.group("words").strip().strip("“”").strip()
    line = " · ".join(x for x in (who, place, m.group("when")) if x)
    parts.pop(at)
    if kind in KINDS and len(parts) > 1:        # labelled before the original stands over it: nothing bare is taken for theirs
        parts[1:] = [under(blocks_of("\n\n".join(parts[1:]), bare=KINDS[kind].get("bare") or FOUND)[0])]
    parts[1:1] = [ownertext.TRIGGER + t.ITALIC[0] + "↩ " + line + t.ITALIC[1],
                  f"{bold(cardspec.ORIGINAL_MESSAGE)}\n{bold(who + ', ' + m.group('when') + ':')} {words}"]
    s = "\n\n".join(parts)
    return relay(s, kind, exact=True) if kind in KINDS else s       # in the order the gate would put it in


# -- laying one out again, every word kept --------------------------------------------------------------------------

_MD_BOLD = re.compile(r"\*\*(?=\S)([^*\n]+?)(?<=\S)\*\*")
_TAG_B = re.compile(r"<\s*(b|strong)\s*>(.*?)<\s*/\s*\1\s*>", re.I | re.S)
_TAG_A = re.compile(r"<a\s[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_PAIR = re.compile(r"<(b|strong|i|em|u|s|code|pre|p|span|div|ul|ol|li|blockquote|h[1-6])(?:\s[^<>]*)?>(.*?)</\1\s*>", re.I | re.S)
_MD_LINK = re.compile(r"\[([^\[\]\n]+)\]\((https?://[^\s()]+)\)")
_MD_CODE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
_FENCE = re.compile(r"^\s*```\w*\s*$")
_LABELLED = re.compile(r"^(?!https?:)([A-Z][\w'’&/ -]{0,%d}?):(?:\s+(\S.*))?$" % (LABEL_MAX - 1))


def label_of(line: str) -> Optional[Tuple[str, str]]:
    """(the label, the words after it) of a plain line that carries one: "Due: Friday", or a longer one alone on its
    line. A sentence with a colon in it ("Dana is in the list: by phone") has none."""
    m = _LABELLED.match(str(line or "").strip())
    if not m or (m.group(2) and len(m.group(1).split()) > 4):
        return None
    return m.group(1), m.group(2) or ""


def marked(text: str, *, exact: bool = False) -> str:
    """The text in a card's own marks. `exact`: words sent as written, where a * or a < is itself."""
    t = _tg()
    s = str(text or "")
    if t.is_card(s) or exact:
        return s
    import html

    def unpaired(x: str) -> str:
        # Only a tag that is opened and closed is formatting; one that is only mentioned is a word.
        was = None
        while was != x:
            was, x = x, _PAIR.sub(lambda m: m.group(2), x)
        return x
    tagged = bool(_PAIR.search(s) or _TAG_A.search(s))
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = _TAG_A.sub(lambda m: t.LINK[0] + m.group(1) + t.LINK[1] + unpaired(m.group(2)) + t.LINK[2], s)
    s = _MD_LINK.sub(lambda m: t.LINK[0] + m.group(2) + t.LINK[1] + m.group(1) + t.LINK[2], s)
    s = _TAG_B.sub(lambda m: t.BOLD[0] + m.group(2).strip() + t.BOLD[1], s)
    s = unpaired(s)
    s = _MD_CODE.sub(lambda m: m.group(1), s)
    s = _MD_BOLD.sub(lambda m: t.BOLD[0] + m.group(1) + t.BOLD[1], s)
    return html.unescape(s) if tagged else s


def plain_form(text: str) -> str:
    """The message with no marks, for a channel that has none: a link is its words and its address."""
    t = _tg()
    return t.visible(t._LINK_RE.sub(lambda m: m.group(1) if m.group(2).strip() in ("", m.group(1)) else
                                    f"{m.group(2)} ({m.group(1)})", str(text or "")))


def _capital(words: str) -> str:
    """Words that now open a line: a capital on a plain word, never on a name written its own way ("iPhone")."""
    first = words.split(None, 1)[0] if words.split() else ""
    return words[:1].upper() + words[1:] if first.islower() else words


def bold(text: str) -> str:
    t = _tg()
    return t.BOLD[0] + str(text) + t.BOLD[1]


def sentences(text: str) -> List[str]:
    """The sentences of a text, each exactly as written (ownertext.sentences also tidies its marks)."""
    from . import ownertext
    return [x.strip() for x in ownertext.split_outside_quotes(ownertext._SENTENCE_END_RE, str(text or "")) if x.strip()]


def pieces(text: str, limit: int = PROSE_MAX) -> List[str]:
    """A long paragraph as its sentences; one longer than `limit` is broken at a clause. Every word kept."""
    out: List[str] = []
    for s in sentences(text) or [str(text)]:
        while len(_URL_RE.sub("", s)) > limit:
            at = max(s.rfind(x, 40, limit) for x in ("; ", ", ", " "))
            if at <= 0:
                break
            out.append(s[:at + 1].strip())
            s = s[at + 1:].strip()
        out.append(s)
    return [x for x in out if x.strip()]


def dense(words: str) -> bool:
    """Too much for one line: longer than PROSE_MAX, or what gate/blob.py calls a blob."""
    from . import blob
    return len(_URL_RE.sub("", words)) > PROSE_MAX or blob.is_blob(words)


def listed(words: str) -> List[str]:
    """A dense paragraph as a list: its sentences, and a sentence that is itself a list as its items. Every word kept."""
    from . import blob
    out: List[str] = []
    for piece in pieces(words):
        made = blob.restructure(piece).split("\n") if blob.is_blob(piece) else [piece]
        out.extend(re.sub(r"^[•·-]\s+", "", x.strip()) for x in made if x.strip())
    return out


def _split_bold(raw: str) -> str:
    """A line without bold marks (its bold is the label's alone)."""
    t = _tg()
    return raw.replace(t.BOLD[0], "").replace(t.BOLD[1], "")


# -- a message as its blocks -------------------------------------------------------------------------------------------
#
# The owner, 2027-01-01: what lands in his chat is a screen and is held to the rules of one. So a message is its header,
# what set it off, and blocks: one label, then a value or a short list, or somebody's own words. Nothing else is in one.
# One set of label names in one order for every kind; a value takes two lines of a phone at most, and what is longer is
# behind More (`folded`), where all of it is.

VALUE_MAX = 160             # characters of one value or one item of a list: about two lines on a phone
ITEMS_MAX = 5               # items of one list at rest
UNDER_MAX = 2               # the same under a value that already says the thing: the rest of it is for More
FOUND, NEEDS, NEXT, BLOCKED, NOTE, QUESTION = "Found", "Needs you", "Next", "Blocked", "Note", "Question"
# One name for one thing, whichever code or run wrote it.
NAMES = {"Result": FOUND, "Results": FOUND, "What I found": FOUND, "Findings": FOUND, "Now": FOUND, "Details": FOUND,
         "News": FOUND, "What happened": FOUND, "Bottom line": FOUND, "Why": BLOCKED, "Reason": BLOCKED, "To do": NEEDS,
         "Could not be drafted": BLOCKED, "What you need to do": NEEDS, "Next step": NEXT, "Next steps": NEXT,
         "Also": NOTE, "Notes": NOTE, "Ask": QUESTION}
# The order they stand in. A label that is not here keeps its place after the one before it.
ORDER = ("Session", "Who", "Asked", QUESTION, "Answer", "Context", "Original", "Tool", "Does", "Command", "Whole command",
         "Asked by", "Tried", "Goal", "Goals", "Record", "Records", "Course", FOUND, NEEDS, "Due", "When", NEXT, BLOCKED,
         NOTE, "Link", "File", WRITE_UP)
# A sentence that tells him how to work the message: the buttons are the controls.
# Only that: "Reply to Dana by Friday" or "Press release is out" is something for him to know, and stays.
_DIRECTION = re.compile(
    r"^(?:or |then |please |you can |just )*(?:"
    r"(?:tap|press|click)(?: on)? (?:the|a|below|here|one|either|yes|no|it|this|[“\"]|(?-i:[A-Z])\w* (?:to|for|below|and|if|when)\b)|"
    r"reply (?:to this\b|here\b|below\b|yes\b|no\b|in your own words|with (?:yes|no|a|one|your|the)\b|[“\"])|"
    r"(?:say|type|write|send) [“\"]|(?:choose|pick|select) (?:one|from|between|below|an option|which of)\b|"
    r"(?:answer|respond) (?:yes|no|here|below|with (?:yes|no|a|one)|in your own words)\b)|"
    r"\b(?:tap|press|click) (?:the|a|one of the) (?:\w+ )?buttons?\b|\byou can (?:reply|answer|tap|say)\b", re.I)
_QUOTED_WORDS = re.compile(r"[“\"]([^“”\"\n]{2,40})[”\"]")
# A file's whole path: its own name is what he knows it by.
_PATH = re.compile(r"(?<![\w:/.~-])(?:~|/[\w.-]+)(?:/[\w.@+-]+){2,}/?")


class Block:
    """One label and what stands under it. `own`: somebody's own words (`raw`, as written), under a heading when
    `heading`. `code`: lines of code or a table, which are only ever behind More."""
    __slots__ = ("label", "value", "items", "raw", "own", "heading", "code")

    def __init__(self, label: str, value: str = "", *, own: bool = False, heading: bool = False):
        self.label, self.value, self.own, self.heading = label, value, own, heading
        self.items: List[str] = []
        self.raw: List[str] = []
        self.code: List[str] = []

    def lines(self) -> List[str]:
        from . import outline
        if self.heading:
            return [bold(self.label)] + self.raw
        out = [bold(self.label + ":") + (" " + self.value if self.value else "")] + self.raw
        return out + [outline.BULLET + x for x in self.items] + self.code

    def tall(self) -> bool:
        return bool(self.heading or self.raw or self.items or self.code)


def name_of(label: str) -> str:
    return NAMES.get(label, label)


_STOPPED = re.compile(r"\b(?:could not|couldn['’]t|failed|is paused)\b", re.I)


def _reasons(spec: Dict[str, Any]) -> List[str]:
    """The labels that say why, where they give a reason for something and not what stopped it."""
    return [] if spec.get("bare") == BLOCKED else ["Why", "Reason"]


def _seen(text: str) -> int:
    return len(_URL_RE.sub("", _tg().visible(text)))


def is_direction(text: str) -> bool:
    return bool(_DIRECTION.search(_tg().visible(text).strip()))


def blocks_of(text: str, *, bare: str = FOUND, numbers: bool = False, keep: Sequence[str] = (),
              said: bool = False) -> Tuple[List[Block], List[str], str]:
    """(the blocks of a message's words under its header, the phrases its directions offered him, its source line).
    Every word is kept but a direction's. `bare`: the label of the first words that have none. `keep`: labels that are the
    names of its buttons (a choice and what it means), which stay as they are. `said`: a channel with no buttons, where
    what he can say stays in words."""
    directs = (lambda x: False) if said else is_direction
    t = _tg()
    out: List[Block] = []
    links: List[Block] = []
    offered: List[str] = []
    source = ""
    fresh, code, used = True, False, False
    link = t.LINK[0]
    rows = rows_of("\n" + str(text or ""))[1:]
    last = max((i for i, r in enumerate(rows) if r.text and not r.source), default=-1)

    def open_(label: str, value: str = "", **kw: Any) -> Block:
        out.append(Block(label, value, **kw))
        return out[-1]

    def put(words: str) -> None:
        """Words with no label: the first ones under `bare`, later ones under Note, as a list when there are several."""
        nonlocal used
        cur = out[-1] if out else None
        address = re.search(r"(?:^|(?<=[.!?:])\s+)(https?://\S+)$", words) if link not in words else None
        if address:
            words = words[:address.start()].strip()     # an address at the end of the words has a line of its own
            links.append(Block("Link", address.group(1)))
            if not words:
                return
        parts = [x for x in sentences(words) if x] if link not in words else [words]
        kept = []
        for x in parts:
            if directs(x):
                offered.extend(_QUOTED_WORDS.findall(t.visible(x)))
            else:
                kept.append(x)
        if not kept:
            return
        whole = " ".join(kept)
        joins = cur is not None and not cur.own and not fresh
        if joins and not cur.value and not cur.items:
            cur.value = whole
        elif joins:
            cur.items.append(whole)
        elif cur is not None and cur.label and not cur.own and not cur.value and not cur.items and not cur.raw:
            cur.value = whole                       # a label alone on its line, then its words
        elif bare and not used:
            open_(bare, whole)
        elif cur is not None and cur.label == NOTE and not cur.own:
            cur.items.append(whole)
        else:
            open_(NOTE, whole)
        used = True

    for i, r in enumerate(rows):
        if _FENCE.match(r.raw):
            code = not code
            continue
        if code or re.match(r"^\s*\|.*\|\s*$", r.raw):
            if not out or out[-1].own:
                open_(NOTE)
            out[-1].code.append(r.raw.rstrip())
            continue
        if not r.text:
            fresh = True
            if out and out[-1].own and out[-1].raw:
                out[-1].raw.append("")
            continue
        if r.source:
            if source and not (out and out[-1].own):        # one source a message; a later one belongs to what it is under
                (out[-1] if out else open_(NOTE)).items.append(re.sub(r"^↩\s*", "", r.text))
            source = source or r.raw.strip()
            continue
        raw = r.raw.strip()
        plain = label_of(r.text) if not r.label and not r.bullet and link not in raw else None
        cur = out[-1] if out else None
        if r.own and r.heading:
            open_(r.text, own=True, heading=True)
        elif r.own and cur is not None and cur.own and not (r.label and not cur.heading):
            cur.raw.append(r.raw.rstrip())
        elif r.own and r.label:
            open_(name_of(r.label), r.rest, own=True)
        elif r.heading:
            open_(name_of(r.text.rstrip(":").capitalize() if r.text.isupper() else r.text.rstrip(":")))
        elif r.label or plain:
            label, words = (r.label, r.rest) if r.label else plain
            if r.label and link in raw:
                words = raw.split(t.BOLD[1], 1)[1].lstrip(": ").strip()
            if label in OWN_LABELS:
                open_(label if label in keep else name_of(label), words, own=True)
            elif words and directs(words):
                offered.extend(_QUOTED_WORDS.findall(words))
            else:
                open_(label if label in keep else name_of(label), words)
            used = used or name_of(label) == bare
        elif cur is not None and cur.own and not cur.heading and not fresh:
            cur.raw.append(r.raw.rstrip())
        elif r.bullet or re.match(r"^(?:[-*]|\d{1,2}[.)])\s+\S", r.text):
            lead, rest = _lead_bold(re.sub(r"^\s*(?:[•·‣∙*-]|\d{1,2}[.)])\s+", "", r.raw))
            words = re.sub(r"^(?:[•·‣∙*-]|\d{1,2}[.)])\s+", "", raw if link in raw else r.text)
            got = label_of(words) if link not in raw else None
            if lead and rest.strip() and link not in raw:
                words = bold(lead) + rest.rstrip()
            elif got and got[1]:
                words = bold(got[0] + ":") + " " + got[1]
            if numbers and r.number:
                words = re.match(r"^\d{1,2}[.)]\s+", r.text).group(0) + words
            if cur is None or cur.own:
                open_(bare if bare and not used else NOTE)
                used = True
            if directs(words):
                offered.extend(_QUOTED_WORDS.findall(t.visible(words)))
            else:
                out[-1].items.append(words)
        elif re.match(r"^[“\"].*[”\"]$", r.text, re.S) and fresh:
            open_("Message", raw, own=True)
        elif _QUESTION_END.search(r.text) and i == last and (fresh or cur is None):
            said = sentences(_split_bold(raw)) or [_split_bold(raw)]
            if len(said) > 1:
                put(" ".join(said[:-1]))
            open_(QUESTION, said[-1], own=True)
        else:
            follows = rows[i + 1] if i + 1 < len(rows) else None
            if fresh and follows is not None and follows.text and len(r.text) <= LABEL_MAX and not follows.label and \
                    not re.search(r"[.!?,;:]$", r.text):
                open_(name_of(r.text.capitalize() if r.text.isupper() else r.text))     # a short line over its paragraph
            else:
                put(_split_bold(raw))
        fresh = False
    for b in out:
        while b.raw and not b.raw[-1].strip():
            b.raw.pop()
        if b.label in (FOUND, NEEDS, NEXT, BLOCKED, NOTE) and re.match(r"^[a-z][a-z']*(?:\s|$)", b.value):
            b.value = _capital(b.value)
        if b.own:
            continue
        if b.value and link not in b.value and len(sentences(b.value)) > 1 and _seen(b.value) > VALUE_MAX:
            # Too much for one value: its first sentence is the value, the rest a list under it.
            first, *rest_ = sentences(b.value)
            b.value, b.items = first, rest_ + b.items
        elif b.value and not b.items and link not in b.value and dense(b.value) and len(listed(b.value)) > 1:
            first, *rest_ = listed(b.value)
            b.value, b.items = (first, rest_) if first.endswith(":") else ("", [first] + rest_)
        b.items = [y for x in b.items for y in (sentences(x) if link not in x and _seen(x) > VALUE_MAX else [x])]
    # A label with nothing under it is kept when it says something itself ("Places that have power:", over their own labels).
    return _ordered([b for b in out + links if b.value or b.tall() or b.label not in ORDER]), offered, source


def _rank(label: str) -> int:
    return ORDER.index(label) if label in ORDER else ORDER.index("Original") if label.startswith("Original") else -1


def _ordered(blocks: List[Block]) -> List[Block]:
    """The blocks in the one order, two of one name made one."""
    merged: List[Block] = []
    for b in blocks:
        same = next((m for m in merged if m.label == b.label and not m.own and not b.own), None)
        if same is None:
            merged.append(b)
            continue
        if b.value:
            same.items += [b.value] if same.value or same.items else []
            same.value = same.value or ("" if same.items else b.value)
        same.items += b.items
        same.code += b.code
    at, keyed = -1, []
    for n, b in enumerate(merged):
        rank = _rank(b.label)
        at = rank if rank >= 0 else at
        keyed.append((at, n, b))
    return [b for _a, _n, b in sorted(keyed, key=lambda x: (x[0], x[1]))]


def laid(head: str, blocks: Sequence[Block], source: str = "") -> str:
    """The message of these blocks: short ones stand together, a list or somebody's words stand apart."""
    parts = [bold(" ".join(head.split()).rstrip(":"))]
    if source:
        parts += ["", source]
    was_tall = True
    for b in blocks:
        if was_tall or b.tall():
            parts.append("")
        parts += b.lines()
        was_tall = b.tall()
    return "\n".join(parts)


def _cut(words: str, limit: int = VALUE_MAX) -> str:
    """Within `limit` characters as it reads, cut at the end of a word and showing it."""
    t = _tg()
    if _seen(words) <= limit or t.LINK[0] in words:
        return words
    lead, rest = _lead_bold(words)
    if lead:
        return bold(lead) + " " + _cut(rest.strip(), max(40, limit - len(lead) - 1))
    room = t.visible(words)[:limit - 1]
    return (room.rsplit(None, 1)[0] if " " in room else room).rstrip(" ,;:.") + " …"


def folded(text: str) -> str:
    """The message at rest: each value and item two lines at most, a list's first items, a long text and any code only
    named. The same text when nothing in it is longer than that; what it leaves out is behind More."""
    first, _, rest = str(text or "").partition("\n")
    blocks, _offered, source = blocks_of(rest, bare="")
    short = False
    for b in blocks:
        if b.heading and b.label == WRITE_UP:
            n = len([x for x in b.raw if x.strip()])
            b.heading, b.raw, b.own, b.value, short = False, [], False, f"{n} line{'s' if n != 1 else ''}", True
            continue
        if b.own and b.label != QUESTION:
            continue
        values = [_cut(b.value)] + [_cut(x) for x in b.items[:UNDER_MAX if b.value else ITEMS_MAX]]
        if values != [b.value] + b.items or b.code:
            short = True
        b.value, b.items, b.code = values[0], values[1:], []
    if not short:
        return text
    return laid(_tg().visible(first).strip(), [b for b in blocks if b.value or b.tall() or b.label not in ORDER], source)


def folds(kind: str) -> bool:
    """Whether a kind's long parts go behind More."""
    spec = KINDS.get(kind)
    return bool(spec) and not (spec.get("reply") or spec.get("exempt"))


HEADER_SENTENCE = 16            # words: a first sentence up to this long is its own header, said as news


def header_of(first: str, rest: str, spec: Dict[str, Any], summary: str = "") -> Tuple[str, str]:
    """(the header, what stands under it) of a message whose first line is `first`: that line, or its first sentence,
    when it says something in a header's length; else the kind's own header over all of it. Every word is still said."""
    from . import cardrules
    said = _tg().visible(first).strip()
    lead, after = _lead_bold(first)
    lead, after = lead.rstrip(".:"), after.strip(" .:") and after.strip()

    def fits(x: str) -> bool:
        return bool(x) and len(x.split()) <= HEADER_SENTENCE and not cardrules.header_problem(x, short_ok=True)
    if lead and not after and fits(lead):
        return lead, rest
    if lead and after and fits(lead):
        return lead, after + "\n" + rest
    whole = said + "\n" + rest
    labelled = label_of(said)
    if labelled and labelled[1] and fits(labelled[0]):
        return labelled[0], _capital(labelled[1]) + "\n" + rest     # "Done for Sam: the list is in."
    if not (labelled and labelled[1]) and not re.match(r"^(?:[•·‣∙*-]|\d{1,2}[.)])\s", said):
        sentence = (sentences(said) or [said])[0]
        under = said[len(sentence):].strip() + "\n" + rest
        plain = sentence.rstrip(".:").strip()
        why = re.match(r"(.+?) [—–] (\S.*)$", sentence) if spec.get("bare") == BLOCKED else None
        if why and fits(why.group(1)):
            return why.group(1), _capital(why.group(2)) + "\n" + under         # "It did not go through — this is why"
        if fits(plain):
            return plain, under
        clause = re.match(r"([^:;]+?)(?::|;| [—–])\s+(\S.*)$", sentence)
        if clause and fits(clause.group(1)):
            return clause.group(1), _capital(clause.group(2)) + " " + under
        if 1 < len(plain.split()) <= HEADER_SENTENCE and cardrules.has_verb(plain) and fits(f"News: {plain}"):
            return f"News: {plain}", under
    if fits(summary):
        return summary, whole
    return str(spec.get("head") or KINDS["notice"]["head"]), whole


def relaid(text: str, kind: str = "notice", *, exact: bool = False, buttons: Any = None, summary: str = "",
           said: bool = False) -> Tuple[str, List[str]]:
    """(the message laid out again by code from its own words, the phrases its directions offered him, which become
    buttons): a bold header, its source line, then its blocks in the one order. Every other word is kept."""
    from . import cardids, mailquote
    spec = KINDS.get(kind) or KINDS["notice"]
    t = _tg()
    s = re.sub(r"\n{3,}", "\n\n", mailquote.unwrap_links(marked(text, exact=exact)).strip())
    for ch in (t.QUOTE_START, t.QUOTE_END, t.BLOCK[0], t.BLOCK[1]):
        s = s.replace(ch, "")
    first, _, rest = s.partition("\n")
    if spec.get("asks") and _QUESTION_END.search(t.visible(first).strip()):
        # The question is its own header when it is a short one, else it stands under one that says it waits for him.
        said = t.visible(first).strip()
        head, rest = (said, rest) if len(said.split()) <= HEADER_SENTENCE else (spec["head"], f"Question: {said}\n{rest}")
    else:
        head, rest = (t.visible(first).strip(), rest) if spec.get("own_header") else header_of(first, rest, spec, summary)
    labels = [str(b.get("text") or "") for row in buttons or [] for b in row if isinstance(b, dict)]
    bare = str(spec.get("bare") or FOUND)
    if bare == FOUND and spec.get("reasons") and _STOPPED.search(head):
        bare = BLOCKED              # a header that says it did not happen: the words under it say what stopped it
    blocks, offered, source = blocks_of(rest, bare=bare, numbers=any(re.search(r"\b1\b", x) for x in labels),
                                        keep=labels + _reasons(spec), said=said)
    for b in blocks:
        if not b.own:
            b.value = _PATH.sub(_basename, b.value)
            b.items = [_PATH.sub(_basename, x) for x in b.items]
    if is_direction(head):
        offered += _QUOTED_WORDS.findall(head)
        head = str(spec.get("head") or KINDS["notice"]["head"])
    made = laid(head, blocks, source)
    for url, words in t._LINK_RE.findall(s):
        if url not in made:
            # A header is words only: a link that stood in it keeps its address on a line of its own.
            made = laid(head, _ordered(blocks + [Block("Link", f"{t.LINK[0]}{url}{t.LINK[1]}{words}{t.LINK[2]}")]), source)
    return (cardids.guard(made, None, where=f"{kind} gate") if cardids.find(t.visible(made)) else made), offered


def reply_laid(text: str, *, exact: bool = False) -> str:
    """A reply over its buttons with the little that is asked of one: its first line bold when it is short and more
    follows, a long paragraph broken at its sentences. Every other line stays as it was written."""
    from . import mailquote
    out: List[str] = []
    for n, line in enumerate(mailquote.unwrap_links(marked(text, exact=exact)).split("\n")):
        said = _tg().visible(line).strip()
        if not n and len(said.split()) <= HEADER_SENTENCE and not _lead_bold(line)[0]:
            out.append(bold(said))
        elif len(_URL_RE.sub("", said)) > PROSE_MAX and _tg().LINK[0] not in line:
            out.append("\n\n".join(pieces(_split_bold(line))))
        else:
            out.append(line)
    return "\n".join(out)


def relay(text: str, kind: str = "notice", **kw: Any) -> str:
    """The message of relaid."""
    return relaid(text, kind, **kw)[0]


def _basename(m: "re.Match[str]") -> str:
    return m.group(0).rstrip("/").rsplit("/", 1)[-1]


def under(blocks: Sequence[Block]) -> str:
    """Blocks as they stand under a card's header and original."""
    return laid("", blocks).partition("\n")[2].strip("\n")


def _whole(write_up: str) -> List[Block]:
    made = Block(WRITE_UP, own=True, heading=True)
    made.raw = str(write_up or "").strip().split("\n")
    return [made] if str(write_up or "").strip() else []


def result_body(text: str, write_up: str = "") -> str:
    """A result's words on its card: the bottom line first, then its labelled lines in the one order, then a text he
    needs whole under its own heading."""
    return under(blocks_of(text, bare=FOUND)[0] + _whole(write_up))


def result_list(text: str) -> str:
    """A result's words under a heading that already names them: an item each, then its labelled lines."""
    from . import outline
    blocks = blocks_of(text, bare=FOUND)[0]
    first = blocks.pop(0) if blocks and blocks[0].label == FOUND and not blocks[0].raw else None
    items = (sentences(first.value) if first and _tg().LINK[0] not in first.value else [first.value] if first else [])
    items += first.items if first else []
    return "\n\n".join(x for x in ("\n".join(outline.BULLET + x for x in items), under(blocks) if blocks else "") if x)


def asked_part(label: str, text: str, write_up: str = "") -> str:
    """One thing a message asked, on the card that answers all of them: its name as the label, what came of it, and the
    rest of what was found as a list under it."""
    blocks = blocks_of(text, bare=FOUND)[0]
    made = Block(label)
    for b in blocks:
        if b.label == FOUND and not made.value:
            made.value, made.items = b.value, b.items + made.items
            continue
        said = [b.value] if b.value else []
        made.items += [f"{bold(b.label + ':')} {x}" for x in said + b.items[:0 if said else 1]] + b.items[0 if said else 1:]
    return under([made] + _whole(write_up))


def labelled_line(text: str) -> str:
    """One plain "Label: words" line with its label bold."""
    label, sep, words = str(text or "").partition(": ")
    return f"{bold(label + ':')} {words}" if sep else str(text or "")


def message(header: str, rows: Sequence[Tuple[str, Any]] = (), *, source: str = "", original: str = "") -> str:
    """A message built from its parts: the header, what set it off, the original, then its labelled lines. A row's value
    is its words, or a list of them (an item each); a row with no value is left out."""
    from . import cardtemplates, ownertext
    t = _tg()
    blocks: List[Block] = []
    for label, value in rows:
        made = Block(name_of(label), own=label in OWN_LABELS)
        if isinstance(value, (list, tuple)):
            made.items = [str(v).strip() for v in value if str(v or "").strip()]
        else:
            made.value = str(value or "").strip() if made.own else ownertext.one_line(value)
        if made.value or made.items:
            blocks.append(made)
    line = f"{cardtemplates.TRIGGER_MARK} {ownertext.one_line(source, 200)}" if source else ""
    source = ownertext.TRIGGER + t.ITALIC[0] + line + t.ITALIC[1] if line else ""
    top = laid(ownertext.one_line(header).rstrip(".:"), [], source)
    return "\n\n".join(x for x in (top, original, under(_ordered(blocks))) if x)


# -- a question's buttons --------------------------------------------------------------------------------------------

_YES_NO = re.compile(r"^(?:(?:so|and|also|then|ok|okay|or|but|hey)\b[, ]*)?(?:is|are|was|were|am|do|does|did|can|could|"
                     r"would|will|should|shall|may|have|has|had|want|ok|okay|ready|still|right)\b", re.I)
_CLAUSE_YES_NO = re.compile(r"(?:^|[,:;]\s+|\s[–—-]\s+)((?:is|are|do|does|did|can|could|would|will|should|shall|may|have|has|want)"
                            r"\s+(?:i|you|we|it|this|that|the|they|he|she|your|my)\b[^?]*)$", re.I)
ANY_ANSWER = "Not now"


# A question somebody else was asked, or one that only words answer: no button says either.
_REPORTED = re.compile(r"\b(?:asked|asks|asking|said|says|wrote|writes|wonders|wants to know)(?: \w+)?\s*[:,]\s*[“\"]?[^:]*$", re.I)
_WANTS_WORDS = re.compile(r"\b(?:can|could|will|would) you (?:please )?(?:tell|give|send|share|name|list|describe|explain|paste|"
                          r"forward|show|write|pick|choose)\b|\b(?:know|remember|decide|decided|say|sure)\s+(?:which|what|who|when|where|"
                          r"how|why)\b", re.I)
_CHOOSES = re.compile(r"(?:^|[,.;:]\s+)(?:so |and |then )?(?:should|shall|do you (?:want|prefer)|would you (?:like|prefer|rather)|which)\b",
                      re.I)


def _two(question: str) -> List[str]:
    """The two things an "A or B?" question names, [] when code cannot tell where the first begins."""
    from . import replystyle
    words = question.rstrip("?").strip()
    left, sep, right = words.rpartition(" or ")
    if not sep or "," in right or "," in left.rpartition(":")[2] or len(right.split()) > 5 or \
            not _CHOOSES.search(question):
        return []
    r, lw = right.split(), left.split()
    at = next((i for i in range(len(lw) - 1, max(-1, len(lw) - 7), -1) if lw[i].casefold() == r[0].casefold()), None)
    if at is None:
        # With no word to line the two up by, only one word against one word of the same kind ("Friday or Monday").
        if len(r) != 1 or not lw or r[0][:1].isupper() != lw[-1][:1].isupper():
            return []
        at = len(lw) - 1
    first = " ".join(lw[at:])
    labels = [replystyle.offer_label(x, single=False) for x in (first, right)]
    return labels if all(labels) and labels[0].casefold() != labels[1].casefold() else []


def choices_for(text: str) -> List[str]:
    """What he can answer a message's closing question with: the choices it names, or Yes and No; [] when it has no
    closing question, or one only his own words answer."""
    from . import replystyle
    if not asks_question(text):
        return []
    plain = replystyle.plain(_tg().visible(text))
    _shown, listed, _n = replystyle.options_in(plain)
    labels = [replystyle.offer_label(c, single=False) for c in listed]
    if labels and all(labels):
        return labels
    asked = [ln for ln in plain.split("\n") if _QUESTION_END.search(ln.strip())]
    last = next((ln for ln in asked if ln.startswith("Question:")), asked[-1])
    last = re.sub(r"^\s*(?:[•*-]\s*)?(?:Question:\s*)?", "", last).strip()
    question = (sentences(last) or [last])[-1].strip()
    if _REPORTED.search(last) or _WANTS_WORDS.search(question):
        return []
    if re.search(r"\bor\b", question, re.I):
        if re.search(r"\bor not\?*$", question, re.I):
            return ["Yes", "No"]
        return _two(question)
    if _YES_NO.match(question) or _CLAUSE_YES_NO.search(question.rstrip("?\"'”’)")):
        return ["Yes", "No"]
    return []


def phrase_buttons(phrases: Sequence[str]) -> Tuple[List[List[Dict[str, str]]], Dict[str, Any]]:
    """The phrases a message offered him to say, as buttons: a tap says one for him (ownerdelivery.tap)."""
    from . import replystyle
    found = [p for p in dict.fromkeys(str(x).strip(" .,") for x in phrases) if p][:3]
    flat = [{"text": p[:1].upper() + p[1:], "callback_data": f"offer:o{i}"} for i, p in enumerate(found)]
    per = 2 if all(len(b["text"]) <= replystyle.ROW_LABEL_CHARS for b in flat) else 1
    return [flat[i:i + per] for i in range(0, len(flat), per)], {
        "reply_options": found, "reply_action": found[0], "reply_question": True} if found else {}


def question_buttons(text: str, *, always: bool = False) -> Tuple[List[List[Dict[str, str]]], Dict[str, Any]]:
    """(the buttons for a message's closing question, the meta their taps are read from). A tap is his own answer, typed
    for him in the same chat (ownerdelivery.tap). `always`: a question only his words answer still gets one button,
    which puts it away."""
    from . import replystyle
    found = choices_for(text)
    if found:
        per = 2 if all(len(x) <= replystyle.ROW_LABEL_CHARS for x in found) else 1
        flat = [{"text": x, "callback_data": f"offer:o{i}"} for i, x in enumerate(found)]
        return [flat[i:i + per] for i in range(0, len(flat), per)], {"reply_options": found, "reply_action": found[0],
                                                                 "reply_question": True}
    if always and asks_question(text):
        return [[{"text": ANY_ANSWER, "callback_data": "offer:no"}]], {"reply_action": ANY_ANSWER}
    return [], {}


# -- the gate ----------------------------------------------------------------------------------------------------------

def gated(outbox: str, *, buttons: Any = None, unprompted: bool = False, topic: str = "", card: str = "") -> bool:
    """Whether a message to him must be a declared kind: anything but a plain reply to what he just said."""
    return bool(card or buttons or topic or unprompted or str(outbox or "reply") != "reply")


def kind_for(outbox: str, card: str = "", meta: Optional[Dict[str, Any]] = None, *, buttons: Any = None) -> str:
    """The declared kind a message is, "" when it names none."""
    from . import cardspec
    meta = meta or {}
    if card:
        return card if card in cardspec.SPECS else ""
    if meta.get("_build_proof") or meta.get("proof_review"):
        return "proof"
    if outbox in BY_OUTBOX:
        return BY_OUTBOX[outbox]
    if meta.get("_owner_reply") or meta.get("_reply_shaped") or meta.get("reply_full"):
        return "answer" if str(outbox or "reply") == "reply" else "update"
    if str(outbox or "reply") == "reply" and buttons:
        return "answer"
    return ""


def _log(kind: str, what: str, broken: Sequence[str] = ()) -> None:
    COUNTS["sent"] += 1
    COUNTS[what] = COUNTS.get(what, 0) + 1
    say = logger.warning if what in ("last resort", "unchecked") else logger.info
    say("[cards] gate: %s, %s%s; %d message(s) that are not replies since the start, %d unchecked", kind or "undeclared",
        what, f" ({'; '.join(broken)})" if broken else "", COUNTS["sent"], COUNTS["unchecked"])


def checked(manager: Any, req: Any, text: str, buttons: Any = None, files: Optional[List[str]] = None, *,
            kind: str = "", outbox: str = "reply", where: str = "telegram", exact: bool = False,
            said: bool = False) -> Tuple[str, Any, Dict[str, Any]]:
    """(the message to send, its buttons, what to add to its meta). One that keeps every rule of its kind goes as it is;
    one that breaks a rule is laid out again and checked again; one that still does goes in its last-resort form. Never
    raises and never drops a message."""
    from . import cardspec, mailquote
    more: Dict[str, Any] = {}
    named = kind if kind in cardspec.SPECS else ""
    if where != "telegram":
        # The same message in plain words: laid out as it would be with marks, then without them.
        made, _rows, more = checked(manager, req, text, buttons or [], files, kind=kind, outbox=outbox, exact=exact, said=True)
        made = more.get("reply_full") or made          # no More there: all of it
        return plain_form(made) if more.get(OUTCOME, ("",))[0] != "as built" or _tg().is_card(made) else \
            mailquote.unwrap_links(made), buttons, {"_card_kind": named or "notice"}
    try:
        use = named or "notice"
        if not named:
            COUNTS["undeclared"] += 1
            logger.warning("[cards] gate: a %s names no declared kind; laid out as a notice: %r", outbox,
                           _tg().visible(str(text))[:80])
        more["_card_kind"] = use
        # What nobody should read (an identifier, a run's raw closing record) goes before it is laid out.
        from . import ownertext, plainout
        text = str(text or "")
        if _tg().ANSWER in text:
            more[OUTCOME] = ("as built", [])        # emails shown in an answer: laid out and checked as that (cardspec.ANSWER)
            return text, buttons, more
        clean = plainout.for_owner(ownertext.strip_ids(text), None)
        text = clean if clean.strip() else text
        spec = KINDS.get(use, {})
        kept = marked(text, exact=exact)

        def broken(t: str, *, rest: bool = False) -> List[str]:
            found_ = [p for p in cardspec.validate(use, t, buttons or [], files) if p != cardspec.TOO_LONG]
            directed = rule("no direction", line="").split("'")[0]
            return [p for p in found_ if (rest or not any(x in p for x in FOLDS)) and not (said and p.startswith(directed))]
        if not _buttons(buttons) and not spec.get("exempt"):
            rows, add = question_buttons(kept, always=True)
            if rows:
                buttons = rows + list(buttons or [])
                more.update(add)
        found = broken(kept) if named else [f"no declared kind for a {outbox}"]
        whole, what = kept, "as built"
        if found:
            whole, offered = (reply_laid(text, exact=exact), []) if spec.get("reply") else relaid(
                text, use, exact=exact, buttons=buttons, summary=str(getattr(req, "summary", "") or ""), said=said)
            what = "laid out again"
            if not _buttons(buttons):
                rows, add = phrase_buttons(offered)
                if not rows:
                    rows, add = question_buttons(whole, always=True)
                if not rows and spec.get("buttons"):
                    rows, add = [[{"text": ANY_ANSWER, "callback_data": "offer:no"}]], {"reply_action": ANY_ANSWER}
                buttons = rows + list(buttons or [])
                more.update(add)
        left = broken(whole)
        if left:
            last, _b = cardspec.last_resort(manager, req, "notice", where, left, text=whole, buttons=buttons)
            whole = relay(last, use, exact=True, buttons=buttons)
            found, what = left, "last resort"
        shown = folded(whole) if folds(use) else whole
        left = broken(shown, rest=True)
        if left:
            found, what = left, "unchecked"
        if what == "as built" and shown == kept:
            more[OUTCOME] = ("as built", [])
            if _tg().is_card(text):
                more["_prepared_exact"] = True      # laid out: nothing reshapes it on its way
            return text, buttons, more
        more[OUTCOME] = (what, found)
        if shown != whole:
            # What does not fit at rest is behind More, all of it (replystyle.tap).
            from . import replystyle
            more.update(reply_full=whole, reply_rest=shown)
            buttons = list(buttons or []) + [[{"text": "More", "callback_data": replystyle.MORE_DATA}]]
        return shown, buttons, more
    except Exception as exc:  # noqa: BLE001 - a message to him is never lost to its own check
        logger.exception("[cards] gate: the check itself failed (%s); the message goes as it was", type(exc).__name__)
        more[OUTCOME] = ("unchecked", ["the check failed"])
        return str(text or ""), buttons, more


def counted(meta: Dict[str, Any]) -> None:
    """A message is going: what the gate did to it is counted and logged, once."""
    what, broken = meta.pop(OUTCOME, None) or ("as built", [])
    _log(str(meta.get("_card_kind") or ""), str(what), list(broken))


_DRAFT_LEAD = re.compile(r"(?:^|\n)[^\n]{0,120}:\s*\n|(?:^|\n)(?:hi|hey|hello|dear)\b[^\n]{0,60},?\s*\n", re.I)


def reply_shaped(text: str) -> str:
    """A reply's words with a rewritten link put back and a long paragraph broken at its sentences. Words he may copy as
    they are (a draft under its own line) are left alone."""
    from . import mailquote, replystyle
    s = mailquote.unwrap_links(str(text or ""))
    t = _tg()
    if t.is_card(s) or t.ANSWER in s or _DRAFT_LEAD.search(s):
        return s
    out: List[str] = []
    for line in s.split("\n"):
        plain = _URL_RE.sub("", replystyle.plain(line))
        if len(plain) <= PROSE_MAX or "<a " in line:
            out.append(line)
            continue
        mark = re.match(r"^\s*[•*-]\s+", line)
        got: List[str] = []
        for sentence in sentences(line):
            if got and len(got[-1]) + len(sentence) < PROSE_MAX - 50 and got[-1].count("<b>") == got[-1].count("</b>"):
                got[-1] += " " + sentence
            elif got and got[-1].count("<b>") != got[-1].count("</b>"):
                got[-1] += " " + sentence
            else:
                got.append(sentence)
        lead = mark.group(0) if mark else ""
        out.append("\n\n".join([got[0]] + [lead + x for x in got[1:]]) if got else line)
    return "\n".join(out)


def final(manager: Any, text: str, mode: str, meta: Dict[str, Any], outbox: str) -> Tuple[str, Dict[str, Any]]:
    """Once more on the very words that go out, whichever function sent them (manager.send). A message send_to_approver
    checked is checked again as it now reads; one that came another way meets the gate here."""
    meta = dict(meta or {})
    if mode != "telegram":
        from . import mailquote
        return mailquote.unwrap_links(str(text or "")), meta
    if meta.get("card_piece"):
        return text, meta               # the rest of a card, under it
    buttons = meta.get("telegram_buttons")
    kind = str(meta.get("_card_kind") or "")
    if meta.get("ask_request_id") and (kind or meta.get("card_for")):
        meta["_card_kind"] = kind = kind or "card"
        _log(kind, "as built")          # a card: cardspec.checked and the reply rules ran on it
        return text, meta
    if meta.get("_card_text"):
        counted(meta)                   # the last of several messages of one that was checked whole
        return text, meta
    if not kind and not gated(outbox, buttons=buttons):
        COUNTS["replies"] += 1
        text = reply_shaped(text)
        if meta.get("reply_rest"):
            meta["reply_rest"] = text
        if not meta.get("generated_images") and not meta.get("generated_videos"):
            rows, add = question_buttons(marked(text, exact=bool(meta.get("_prepared_exact")))) if not \
                _DRAFT_LEAD.search(text) else ([], {})
            if rows and not meta.get("_status_answer") and not meta.get("ask_request_id"):
                meta.update(add, telegram_buttons=rows)
        return text, meta
    kind = kind or kind_for(outbox, "", meta, buttons=buttons)
    made, rows, add = checked(manager, None, text, buttons, None, kind=kind, outbox=outbox,
                              exact=bool(meta.get("_prepared_exact")))
    before = meta.pop(OUTCOME, None)
    meta.update(add)
    if before and meta[OUTCOME][0] == "as built":
        meta[OUTCOME] = before          # what the first check did, when this one found nothing more
    counted(meta)
    if rows:
        meta["telegram_buttons"] = rows
    if made != text:
        meta["_prepared_exact"] = True
        fb = meta.get("_fallback")
        if isinstance(fb, dict) and fb.get("text"):
            meta["_fallback"] = {**fb, "text": plain_form(str(meta.get("reply_full") or made))}
        if meta.get("reply_rest"):
            meta["reply_rest"] = made
    return made, meta


def report() -> Dict[str, int]:
    """What the gate did since the process started (the health output)."""
    return dict(COUNTS)
