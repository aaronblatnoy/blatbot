"""THE gate every message to the owner passes: what each kind of message is, the rules every kind keeps, and the
rebuilding of one that breaks a rule.

The owner, 2027-01-01: his messages were still walls of text with no buttons, however often he had asked, because each
fix reached one kind of message and not the cause. The card rules (gate/cardspec.py) held the cards about suggested
tasks and emails only. A result, a session's prompt, a notice, a schedule's text and a goal's each laid itself out, and
nothing checked them, so a rule he gave landed on one of them and was missing on the rest. So:

* KINDS is every kind of message sent to him on its own, as data. Each is in cardspec.SPECS with the same rules. A
  message that is not a reply to what he just said, or that carries buttons, is one of these kinds or a card of the
  other table; one that names no kind is never sent as it is: it is laid out as a notice, and the log says so.
* UNIVERSAL is what every kind keeps, whatever it is about: a bold header that says something; nothing bare (each line
  stands under a heading or carries a label); no numbered list of steps; no paragraph over PROSE_MAX characters outside
  someone's own words; a question has its buttons; no link a mail filter rewrote; no identifier (cardspec.validate).
* `checked` runs at the one function that sends to him (manager.send_to_approver) and `final` once more on the very
  words that go out (manager.send), so a path that goes round the first still meets the second. A message that breaks a
  rule is laid out again by code from its own words (`relay`, every word kept) and checked again; one that still breaks
  a rule goes in the last-resort form. Nothing is ever dropped here.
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
             "no rewritten link")

# `head`: its header when its own words give none that says something. `bare`: the label the first line with none gets.
# `own_header`: its first line is fixed by the code that makes it, or is somebody's own words, so the header rule on the
# wording does not apply (it is still bold). `verbatim`: its lines are what a machine would run, shown exactly. `exempt`:
# the whole message is somebody's own words (a proof's caption), held only to the rules about links and identifiers.
# `reply`: it answers what he just said; its first paragraph needs no label under its header. `buttons`: it always has one.
KINDS: Dict[str, Dict[str, Any]] = {
    "result": {"head": "Your result is ready now", "bare": "Result", "is": "what came of work done for him alone"},
    "update": {"head": "Here is where it stands now", "bare": "Now",
               "is": "a run's own words to him that answer nothing he just said"},
    "answer": {"bare": "", "is": "a reply to what he said that carries buttons", "reply": True, "own_header": True},
    "notice": {"head": "There is news for you", "bare": "Details", "is": "something that happened, nothing to approve"},
    "status": {"head": "A request has ended", "bare": "Result", "is": "how a request someone made ended"},
    "message copy": {"head": "Somebody wrote to your assistant", "bare": "Message",
                     "is": "a copy of what somebody wrote"},
    "heads-up": {"head": "Work has started for somebody", "bare": "Asked",
                 "is": "work taken on for somebody in a group"},
    "told": {"head": "Somebody asked you for something", "bare": "Asked",
             "is": "something somebody asked him to do or to know"},
    "news": {"head": "Something new is worth knowing", "bare": "News",
             "is": "arriving items worth knowing, nothing to do"},
    "not done": {"head": "Some work could not be done", "bare": "Why", "is": "work that could not be done, and why"},
    "write failed": {"head": "A write you approved did not go through", "bare": "Why",
                     "is": "a write he approved that did not go through"},
    "build": {"head": "A code change has news", "bare": "Why", "is": "what became of a code change"},
    "sent": {"head": "A message went out for you", "bare": "Message",
             "is": "a message that went out under a rule of his"},
    "change ask": {"head": "Somebody wants to change your work", "bare": "Change",
                   "is": "somebody wants to change his work: Apply or Skip", "buttons": True},
    "step limit": {"head": "A run has stopped early", "bare": "Why",
                   "is": "a run stopped early: keep going or stop", "buttons": True},
    "limit": {"head": "The usage limit holds your work", "bare": "Limit", "is": "the usage limit holds work"},
    "held list": {"bare": "Held", "is": "the work the usage limit held, a Run and a Drop each", "buttons": True,
                  "own_header": True},
    "goal": {"head": "Your goals have changed", "bare": "Goals", "is": "goals added or changed"},
    "due": {"bare": "Due", "is": "coursework due soon", "own_header": True},
    "meeting": {"bare": "Link", "is": "a meeting about to start", "own_header": True},
    "schedule": {"head": "Your schedule has run", "bare": "Result", "is": "what a schedule of his found"},
    "follow-up": {"head": "A check-back has an answer", "bare": "Found", "is": "what a check-back found"},
    "question": {"bare": "Why", "is": "a run's own question to him, its answers as buttons", "buttons": True,
                 "own_header": True},
    "access": {"bare": "Access", "is": "a run asks to use something it was not given", "buttons": True,
               "own_header": True},
    "start": {"bare": "Work", "is": "work that waits for his go-ahead", "buttons": True, "own_header": True},
    "session prompt": {"bare": "Command", "verbatim": True,
                       "is": "a coding session waits for his yes", "own_header": True},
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
    "nothing bare": "a line with no heading or label: {line!r}",
    "no numbered steps": "a numbered list of steps",
    "no long prose": "a paragraph of {n} characters: {line!r}",
    "a question has its buttons": "it asks a question and has no button",
    "no rewritten link": "a link a mail filter rewrote",
}


def rule(name: str, **kw: Any) -> str:
    return RULES[name].format(**kw) if kw else RULES[name]


# -- reading a message -------------------------------------------------------------------------------------------

def _tg() -> Any:
    from .. import telegram
    return telegram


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
    block = label = False
    for i, r in enumerate(out):
        if not i or not r.text:
            r.own = bool(i) and (block or label)
            continue
        if r.heading:
            block, label = r.text.startswith(theirs), False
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
    """Its last line, outside somebody's own words, is a question to him."""
    rows = [r for r in rows_of(text) if r.text]
    while len(rows) > 1 and (rows[-1].source or rows[-1].label in ("File", "Note", "Link", "Other") or rows[-1].text.startswith("File:")):
        rows.pop()
    if not rows or (rows[-1].own and rows[-1].label != "Question"):
        return False
    return bool(_QUESTION_END.search(rows[-1].text))


def problems(kind: str, text: str, buttons: Any = None) -> List[str]:
    """Every universal rule the message breaks. Pure code. `buttons` None: a channel with none."""
    from . import cardrules, mailquote
    spec = KINDS.get(kind) or {}
    out: List[str] = []
    if mailquote.unwrap_links(text) != str(text or ""):
        out.append(rule("no rewritten link"))
    if spec.get("exempt"):
        return out
    reply = bool(spec.get("reply"))
    rows = rows_of(text)
    if not rows or not rows[0].text:
        return out + [rule("bold header")]
    bold, rest = _lead_bold(rows[0].raw)
    if reply and not any(r.text for r in rows[1:]):
        pass                # one line said back to him, over its buttons: it is its own header
    elif not bold or (rest.strip(" .:") and not spec.get("own_header")):
        out.append(rule("bold header"))
    elif not spec.get("own_header") and kind in KINDS:
        why = cardrules.header_problem(bold, short_ok=True)
        if why:
            out.append(rule("header says", why=why))
    under = reply           # a reply's own first words stand under its header
    numbered = 0
    for r in rows[1:]:
        if not r.text or r.source:
            continue
        if r.heading or r.label:
            under = True
        elif not under and not r.own:
            out.append(rule("nothing bare", line=r.text[:60]))
            under = True    # said once
        if r.own:
            continue
        if spec.get("verbatim"):
            continue            # what a machine would run, exactly as it is
        numbered += r.number
        size = len(_URL_RE.sub("", r.rest if r.label else re.sub(r"^[•·‣∙]\s+", "", r.text)))
        if size > PROSE_MAX:
            out.append(rule("no long prose", n=size, line=r.text[:40]))
    labels = [str(b.get("text") or "") for row in buttons or [] for b in row if isinstance(b, dict)]
    if numbered > 1 and not any(re.search(r"\b1\b", x) for x in labels):
        out.append(rule("no numbered steps"))
    if buttons is not None and not labels and asks_question(text):
        out.append(rule("a question has its buttons"))
    return out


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
    from . import blob, outline
    out: List[str] = []
    for piece in pieces(words):
        made = blob.restructure(piece).split("\n") if blob.is_blob(piece) else [piece]
        out.extend(re.sub(r"^[•·-]\s+", "", x.strip()) for x in made if x.strip())
    return [outline.BULLET + x for x in out]


def _split_bold(raw: str) -> str:
    """A line without bold marks (its bold is the label's alone)."""
    t = _tg()
    return raw.replace(t.BOLD[0], "").replace(t.BOLD[1], "")


def body_rows(text: str, *, bare: str = "Details", again: str = "Note", under: bool = False,
              numbers: bool = False) -> List[str]:
    """The lines of a message under its header, laid out: a labelled line keeps its label, in bold; a list stands under
    a heading or a label; a paragraph with neither gets one (`bare`, then `again`); a long paragraph is a list of its
    sentences under its label. Somebody's own words stay as they are. `under`: a heading already stands above it.
    `numbers`: a numbered list's numbers are what its buttons name, so they stay."""
    from . import outline
    out: List[str] = []
    named = under
    first = not under
    fresh = True                # the next line opens a new paragraph
    said: List[Optional[int]] = [None]      # where the last paragraph under `again` stands
    theirs = False              # under a label of somebody's own words, written without marks
    rows = rows_of("\n" + str(text or ""))[1:]
    link = _tg().LINK[0]

    def blank() -> None:
        if out and out[-1]:
            out.append("")

    def more(words: str) -> bool:
        # Another paragraph with no label of its own, right after one: both are a list under the one label.
        if said[0] is None:
            return False
        at = said[0]
        if out[at] != bold(again + ":"):
            first_words = out[at][len(bold(again + ":")) + 1:]
            out[at:at + 1] = [bold(again + ":"), outline.BULLET + first_words]
        while out and not out[-1]:
            out.pop()
        out.extend([outline.BULLET + words] if not dense(words) else listed(words))
        return True

    def long_or(label: str, words: str) -> None:
        if not dense(words):
            out.append(bold(label + ":") + " " + words)
            return
        out.append(bold(label + ":"))
        out.extend(listed(words))

    code = False                # between the marks of a block of code
    for i, r in enumerate(rows):
        if _FENCE.match(r.raw):
            code = not code
            if code and not named:
                out.append(bold((bare if first and bare else again) + ":"))
                named, first = True, False
            continue
        if code or re.match(r"^\s*\|.*\|\s*$", r.raw):
            out.append(r.raw.rstrip())          # code and a table's rows, exactly as they are
            said[0], fresh = None, False
            continue
        if not r.text:
            fresh = True
            blank()
            continue
        raw = r.raw.strip()
        plain = label_of(r.text) if not r.label and not r.bullet else None
        theirs = theirs and not (r.heading or r.label or plain)
        if r.heading or r.label or plain or r.bullet or r.number or r.own:
            said[0] = None
        if r.own or r.source or theirs:
            out.append(r.raw.rstrip())
            named, fresh = True, False
            continue
        if r.heading:
            blank()
            out.append(bold(r.text.rstrip(":")))
            named, fresh = True, False
            continue
        if link in raw:
            # A link is its address behind its words: the line stays as it is, under a label of its own when it has none.
            words = re.sub(r"^(?:[•·‣∙*-]|\d{1,2}[.)])\s+", "", raw)
            out.append(raw if r.label else outline.BULLET + words if words != raw and named else
                       f"{bold((bare if first and bare else again) + ':')} {_split_bold(words)}" if fresh or not named else words)
            named, first, fresh = True, False, False
            continue
        if r.label or plain:
            label = r.label or plain[0]
            words = r.rest if r.label else plain[1]
            if label in OWN_LABELS:
                # Somebody's own words, as they are, up to the next label or heading.
                out.append(bold(label + ":") + (" " + words if words else ""))
                theirs = True
            elif words:
                long_or(label, words)
            else:
                out.append(bold(label + ":"))
            named, fresh = True, False
            continue
        item = r.bullet or re.match(r"^(?:[-*]|\d{1,2}[.)])\s+\S", r.text)
        if item:
            words = re.sub(r"^(?:[•·‣∙*-]|\d{1,2}[.)])\s+", "", r.text)
            if not named:
                out.append(bold((bare if first and bare else again) + ":"))
                named, first = True, False
            got = label_of(words)
            lead, rest = _lead_bold(re.sub(r"^\s*(?:[•·‣∙*-]|\d{1,2}[.)])\s+", "", r.raw))
            mark = re.match(r"^\d{1,2}[.)]\s+", r.text).group(0) if numbers and r.number else outline.BULLET
            if lead and rest.strip():
                got = None
                body = [bold(lead) + rest.rstrip()]
            elif got and got[1]:
                body = [bold(got[0] + ":") + " " + got[1]]
            else:
                body = [words]
            if len(_URL_RE.sub("", words)) > PROSE_MAX:
                body = pieces(words)
            out.extend((mark if n == 0 else outline.BULLET) + x for n, x in enumerate(body))
            fresh = False
            continue
        follows = next((x for x in rows[i + 1:i + 2] if x.text), None)
        if fresh and follows is not None and len(r.text) <= LABEL_MAX and not re.search(r"[.!?,;:]$", r.text) and \
                not follows.label:
            # A short line of its own right over its paragraph: a heading.
            blank()
            out.append(bold(r.text))
            named, fresh = True, False
            continue
        words = _split_bold(raw)
        if _QUESTION_END.search(r.text) and not any(x.text and not x.source for x in rows[i + 1:]):
            out.append(bold("Question:") + " " + words)
        elif fresh or not named:
            if re.match(r"^[“\"].*[”\"]$", r.text, re.S):
                out.append(bold("Message:") + " " + words)
            elif under and first is False and not any(x.strip() for x in out):
                out.extend([words] if not dense(words) else listed(words))
            elif first and bare:
                long_or(bare, words)
                first = False
            elif not more(words):
                said[0] = len(out)
                long_or(again, words)
        else:
            out.extend([words] if not dense(words) else listed(words))
        named, fresh = True, False
    while out and not out[-1]:
        out.pop()
    return out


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


def relay(text: str, kind: str = "notice", *, exact: bool = False, buttons: Any = None, summary: str = "") -> str:
    """The message laid out again by code from its own words: a bold header, its source line, then its labelled lines."""
    from . import cardids, cardrules, cardtemplates, mailquote
    spec = KINDS.get(kind) or KINDS["notice"]
    t = _tg()
    s = re.sub(r"\n{3,}", "\n\n", mailquote.unwrap_links(marked(text, exact=exact)).strip())
    for ch in (t.QUOTE_START, t.QUOTE_END, t.BLOCK[0], t.BLOCK[1]):
        s = s.replace(ch, "")
    first, _, rest = s.partition("\n")
    head, rest = (t.visible(first).strip(), rest) if spec.get("own_header") else header_of(first, rest, spec, summary)
    parts = [bold(" ".join(head.split()).rstrip(":"))]
    rest = rest.strip("\n") if re.search(r"\w", t.visible(rest)) else ""     # never a label over a lone full stop
    lines = rest.split("\n")
    if lines and t.visible(lines[0]).strip().startswith(cardtemplates.TRIGGER_MARK):
        parts += ["", lines[0].strip()]
        rest = "\n".join(lines[1:]).strip("\n")
    labels = [str(b.get("text") or "") for row in buttons or [] for b in row if isinstance(b, dict)]
    body = body_rows(rest, bare=spec.get("bare") or "", under=bool(spec.get("reply")),
                     numbers=any(re.search(r"\b1\b", x) for x in labels))
    made = "\n".join(parts + ([""] + body if body else []))
    lost = [(url, words) for url, words in t._LINK_RE.findall(s) if url not in made]
    if lost:
        # A header is words only: a link that stood in it keeps its address on a line of its own.
        made += ("\n" if body else "\n\n") + "\n".join(
            f"{bold('Link:')} {t.LINK[0]}{url}{t.LINK[1]}{words}{t.LINK[2]}" for url, words in lost)
    return cardids.guard(made, None, where=f"{kind} gate") if cardids.find(t.visible(made)) else made


def result_body(text: str, write_up: str = "") -> str:
    """A result's words on its card: the bottom line first under `Result`, then its labelled lines, then a text he needs
    whole under its own heading."""
    body = "\n".join(body_rows(text, bare="Result", again="Also"))
    whole = str(write_up or "").strip()
    return "\n\n".join(x for x in (body, bold(WRITE_UP) + "\n" + whole if whole else "") if x)


def asked_part(label: str, text: str, write_up: str = "") -> str:
    """One thing a message asked, on the card that answers all of them: its name as the label, what came of it, and the
    rest of what was found as a list under it."""
    from . import outline
    rows = [r for r in body_rows(text, bare=label, again="Also") if r.strip()]
    opened = bool(rows) and _lead_bold(rows[0])[0] == label + ":"
    out = [] if opened else [bold(label + ":")]
    for n, row in enumerate(rows):
        r = Row(row)
        plain = (not n and opened) or r.bullet or (r.label and not r.rest)
        out.append(row if plain else outline.BULLET + row.strip())
    whole = str(write_up or "").strip()
    return "\n".join(out) + ("\n\n" + bold(WRITE_UP) + "\n" + whole if whole else "")




def labelled_line(text: str) -> str:
    """One plain "Label: words" line with its label bold."""
    label, sep, words = str(text or "").partition(": ")
    return f"{bold(label + ':')} {words}" if sep else str(text or "")


def message(header: str, rows: Sequence[Tuple[str, Any]] = (), *, source: str = "", original: str = "") -> str:
    """A message built from its parts: the header, what set it off, the original, then its labelled lines. A row's value
    is its words, or a list of them (a bullet each); a row with no value is left out."""
    from . import cardtemplates, outline, ownertext
    t = _tg()
    parts = [bold(ownertext.one_line(header).rstrip(".:"))]
    if source:
        line = f"{cardtemplates.TRIGGER_MARK} {ownertext.one_line(source, 200)}"
        parts.append(ownertext.TRIGGER + t.ITALIC[0] + line + t.ITALIC[1])
    if original:
        parts.append(original)
    lines: List[str] = []
    for label, value in rows:
        if isinstance(value, (list, tuple)):
            items = [str(v).strip() for v in value if str(v or "").strip()]
            if items:
                lines += [bold(label + ":")] + [outline.BULLET + x for x in items]
        elif str(value or "").strip():
            lines += [bold(label + ":") + " " + str(value).strip()] if label in OWN_LABELS else \
                body_rows(f"{label}: {ownertext.one_line(value)}")
    if lines:
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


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
    last = next(ln for ln in reversed(plain.split("\n")) if _QUESTION_END.search(ln.strip()))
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
            kind: str = "", outbox: str = "reply", where: str = "telegram", exact: bool = False) -> Tuple[str, Any, Dict[str, Any]]:
    """(the message to send, its buttons, what to add to its meta). One that keeps every rule of its kind goes as it is;
    one that breaks a rule is laid out again and checked again; one that still does goes in its last-resort form. Never
    raises and never drops a message."""
    from . import cardspec, mailquote
    more: Dict[str, Any] = {}
    named = kind if kind in cardspec.SPECS else ""
    if where != "telegram":
        # The same message in plain words: laid out as it would be with marks, then without them.
        made, _rows, more = checked(manager, req, text, buttons or [], files, kind=kind, outbox=outbox, exact=exact)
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
        said = plainout.for_owner(ownertext.strip_ids(text), None)
        text = said if said.strip() else text
        if not buttons and not KINDS.get(use, {}).get("exempt"):
            rows, add = question_buttons(marked(text, exact=exact), always=True)
            if rows:
                buttons = rows
                more.update(add)

        def broken(t: str) -> List[str]:
            return [p for p in cardspec.validate(use, t, buttons or [], files) if p != cardspec.TOO_LONG]
        found = broken(marked(text, exact=exact)) if named else [f"no declared kind for a {outbox}"]
        if not found:
            more[OUTCOME] = ("as built", [])
            if _tg().is_card(text):
                more["_prepared_exact"] = True      # laid out: nothing reshapes it on its way
            return text, buttons, more
        summary = str(getattr(req, "summary", "") or "")
        again = relay(text, use, exact=exact, buttons=buttons, summary=summary)
        still = broken(again)
        if not still:
            more[OUTCOME] = ("laid out again", found)
            return again, buttons, more
        last, _b = cardspec.last_resort(manager, req, "notice", where, still, text=again, buttons=buttons)
        last = last if _lead_bold(last)[0] else relay(last, use, exact=True, buttons=buttons, summary=summary)
        left = broken(last)
        more[OUTCOME] = ("unchecked" if left else "last resort", left or still)
        return last, buttons, more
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
            meta["_fallback"] = {**fb, "text": plain_form(made)}
        if meta.get("reply_rest"):
            meta["reply_rest"] = made
    return made, meta


def report() -> Dict[str, int]:
    """What the gate did since the process started (the health output)."""
    return dict(COUNTS)
