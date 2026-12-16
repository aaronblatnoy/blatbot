"""The card contract: what every message with buttons that Blatbot sends looks like, enforced.

A card is data: a kind plus its slot values (Card). One renderer (render) turns that data into the
Telegram text and keyboard, for the card at rest and for the card opened by More. No other module
assembles card text, uses the card marks or builds an inline keyboard (tests/test_card_contract.py
fails the build when one does), and the only way out to Telegram (telegram.py: every send and every
edit, through the Outbox or not) passes gate(), which checks what is about to go against this
contract and never lets a card out in a shape that breaks it.

The owner's layouts, which are the contract (his decisions, kept here as limits):

  A  send / ask (2026-12-10), kind SEND:
         <b>💬 <destination or target></b>        one line: a channel or kind icon, then where it goes
         <the draft or the one-line task>         plain, cut to about BODY_REST characters at rest
         📎 <file>                                 only when something is attached
         <i>↩ <the asking words> · <time></i>     exactly one italic trigger line
     No blockquote, no "Why:", no labels, no "from your ...", no raw ids or #N, nothing twice; More
     swaps in the same layout whole, Hide swaps back. The trigger never quotes a replied-to message.
  B  approval / permission (2026-12-15), kind APPROVAL: <title> / I would: / one line per thing /
     the message that asked / Run, Skip, More.
  C  proof (PRs #61 #62 #64 #66), kind PROOF: the pictures (sent apart, as one album), then the words,
     then "On Approve: <action>" (nothing when live), one row: Approve, Disapprove, Comment.

Kinds the owner did not lay out follow the same rules in the direction of fewer lines and fewer buttons:
QUESTION (a question to him, its answers as buttons), OFFER (what Blatbot offers to do on its own),
START (the start card), HELD (requests held during the usage limit), SETTING (a setting card), PICK
(which of several requests he means) and NOTICE (a message whose words are a run's own, with buttons
under it). At rest a card shows at most BUTTONS_REST buttons; the rest go behind More.
"""
from __future__ import annotations

import inspect
import json
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------------------------
# kinds and their limits
# ---------------------------------------------------------------------------------------------

SEND = "send"
APPROVAL = "approval"
PROOF = "proof"
QUESTION = "question"
OFFER = "offer"
START = "start"
HELD = "held"
SETTING = "setting"
PICK = "pick"
NOTICE = "notice"
KINDS = (SEND, APPROVAL, PROOF, QUESTION, OFFER, START, HELD, SETTING, PICK, NOTICE)

HEADER_MAX = 90              # characters of a header (A's destination line, B's title)
QUESTION_MAX = 240           # a question is its own header; a long one goes on behind More
BODY_REST = 200              # A: the draft or task at rest, about two hundred characters
BODY_LINES_REST = 4          # ... on at most this many lines
LINE_MAX = 160               # one "thing" line (B, an offer, a held request) at rest
LINES_REST = 3               # things shown at rest; the rest behind More
TRIGGER_REST = 120           # the asking words on the trigger line at rest (about two phone lines)
BUTTONS_REST = 3             # buttons at rest (a status label is not a button he acts on)
LABEL_MAX = 40               # a button's label
DATA_MAX = 64                # Telegram's limit on a button's callback data, in bytes
CARD_ROOM = 4096 - 260       # one Telegram message, leaving room for an outcome line under it

MORE = "More"
HIDE = "Hide"
# What an Outbox row's meta carries for a card (put()); only Telegram reads it.
META_KEYS = ("telegram_buttons", "card", "card_opened")
WOULD = "I would:"
# The icons a header may lead with. A (2026-12-10): 💬 chat, 📧 email, 📅 calendar, 🔀 merge, 🎓 school,
# 🤖 an agent or repo. Added here, in the same spirit: 📝 a post, 📞 a call, 👍 a reaction.
ICONS = ("💬", "📧", "📅", "🔀", "🎓", "🤖", "📝", "📞", "👍")
# What a trigger line may start with: ↩ for a message that asked, or the mark of what else started it.
TRIGGER_MARKS = ("↩", "🔧", "📅", "🎯", "⏰", "📧")
ATTACH = "📎"


@dataclass(frozen=True)
class Spec:
    kind: str
    marks: bool              # laid out by the renderer (bold header, italic trigger); False: a message's own words
    icon: bool = False       # the header leads with one of ICONS
    trigger: str = "none"    # "one": exactly one trigger line; "optional"; "per item"; "none"
    body_rest: int = 0       # characters of the body at rest (0: no limit of its own)
    header_max: int = HEADER_MAX
    lines_rest: int = LINES_REST
    labels: Tuple[str, ...] = ()   # the only labels its buttons may carry (empty: any)


SPECS: Dict[str, Spec] = {s.kind: s for s in (
    Spec(SEND, True, icon=True, trigger="one", body_rest=BODY_REST),
    Spec(APPROVAL, True, trigger="one", body_rest=BODY_REST),
    Spec(PROOF, False, labels=("Approve", "Disapprove", "Comment", "Try again")),
    Spec(QUESTION, True, trigger="optional", body_rest=BODY_REST, header_max=QUESTION_MAX),
    Spec(OFFER, True, trigger="optional", body_rest=BODY_REST),
    Spec(START, True, body_rest=BODY_REST),
    Spec(HELD, True, trigger="per item", body_rest=BODY_REST, lines_rest=LINES_REST),
    Spec(SETTING, True, body_rest=BODY_REST),
    Spec(PICK, True, body_rest=BODY_REST),
    Spec(NOTICE, False),
)}


# ---------------------------------------------------------------------------------------------
# the data
# ---------------------------------------------------------------------------------------------

@dataclass
class Button:
    label: str
    data: str = ""           # callback data
    url: str = ""            # a link button instead
    more: bool = False       # secondary: behind More when the card has more buttons than fit at rest
    status: bool = False     # a label that shows a state (a proof's "Approved"); not a button he acts on

    def keyboard_button(self) -> Dict[str, str]:
        if self.url:
            return {"text": self.label, "url": self.url}
        return {"text": self.label, "callback_data": self.data}


@dataclass
class Item:
    """One thing on a HELD card: what was asked, and its own trigger line."""
    line: str
    trigger: str = ""


@dataclass
class Card:
    kind: str
    header: str = ""                 # the destination or target (SEND), the title (APPROVAL ...), the question
    icon: str = ""                   # SEND: one of ICONS
    body: str = ""                   # the draft or task (SEND), the words of the other kinds
    body_full: str = ""              # the body whole for the card opened, when it differs ("" = body)
    would: bool = False              # APPROVAL: "I would:" leads the lines
    lines: List[str] = field(default_factory=list)          # one line per thing
    lines_full: List[str] = field(default_factory=list)     # ... opened, when they differ ("" = lines)
    attachment: str = ""             # what is attached, by name ("📎" is the renderer's)
    extra: List[str] = field(default_factory=list)          # lines only the opened card shows (recipients, a link)
    trigger: str = ""                # the trigger line at rest, its mark first ("↩ their words · 5:04 PM")
    trigger_full: str = ""           # ... opened, whole ("" = trigger)
    items: List[Item] = field(default_factory=list)         # HELD
    footer: str = ""                 # PROOF: "On Approve: ..."
    text: str = ""                   # NOTICE / PROOF: the message's own words (the sender's, never laid out here)
    outcome: str = ""                # a settled card: what happened, under it; no buttons
    buttons: List[Button] = field(default_factory=list)
    toggle: Tuple[str, str] = ("", "")   # callback data of More and of Hide (defaults to the generic card toggle)
    verb: str = ""                   # the label of the button that says yes, as the card's template fixes it
    path: str = ""                   # which code built it (for the log when it breaks the contract)

    # -- serialising (the Outbox row carries the card as data) --------------------------------
    def to_dict(self) -> Dict[str, Any]:
        out = asdict(self)
        out["toggle"] = list(self.toggle)
        return {k: v for k, v in out.items() if v not in ("", [], False, None) or k == "kind"}

    @classmethod
    def from_dict(cls, d: Any) -> "Card":
        if isinstance(d, Card):
            return d
        d = dict(d or {})
        buttons = [b if isinstance(b, Button) else Button(**{k: v for k, v in dict(b).items()
                                                           if k in Button.__dataclass_fields__})
                   for b in d.pop("buttons", []) or []]
        items = [i if isinstance(i, Item) else Item(**{k: v for k, v in dict(i).items() if k in Item.__dataclass_fields__})
                 for i in d.pop("items", []) or []]
        toggle = tuple(d.pop("toggle", None) or ("", ""))
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        card = cls(**known)
        card.buttons, card.items = buttons, items
        card.toggle = (str(toggle[0]) if toggle else "", str(toggle[1]) if len(toggle) > 1 else "")
        return card

    def copy(self, **changes: Any) -> "Card":
        c = Card.from_dict(json.loads(json.dumps(self.to_dict())))
        for k, v in changes.items():
            setattr(c, k, v)
        return c


@dataclass
class Rendered:
    text: str
    keyboard: List[List[Dict[str, str]]]
    card: Card
    opened: bool = False
    more: bool = False               # the card at rest has a More button
    follow: List[str] = field(default_factory=list)   # what the opened card cannot hold, sent right under it

    def meta(self) -> Dict[str, Any]:
        """What an Outbox row carries for this card: the card as data, and its keyboard as sent."""
        return {"card": self.card.to_dict(), "card_opened": self.opened, "telegram_buttons": self.keyboard}


# ---------------------------------------------------------------------------------------------
# the marks (Telegram HTML once telegram.to_html reads them)
# ---------------------------------------------------------------------------------------------

def _tg() -> Any:
    from .. import telegram
    return telegram


def _bold(text: str) -> str:
    t = _tg()
    return t.BOLD[0] + text + t.BOLD[1]


def _italic(text: str) -> str:
    t = _tg()
    return t.ITALIC[0] + text + t.ITALIC[1]


def _trigger_mark() -> str:
    from . import ownertext
    return ownertext.TRIGGER


def visible(text: Any) -> str:
    """Text as it reads: no marks, no hidden characters, no HTML tags of a rendered card."""
    from . import ownertext
    t = _tg().visible(str(text or "")).replace(ownertext.TRIGGER, "").replace(ownertext.DETAIL, "")
    return t.replace(ownertext.CARD_FULL, "")


def one_line(text: Any) -> str:
    return " ".join(visible(text).split())


def cut(text: Any, limit: int) -> str:
    """At most `limit` characters, at a word, ending with an ellipsis when cut."""
    text = str(text or "").strip()
    if limit <= 0 or len(text) <= limit:
        return text
    room = text[:max(1, limit - 1)]
    head = re.split(r"\s+(?=\S*$)", room.rstrip(), maxsplit=1)[0]
    if len(head) >= len(room) // 2:
        room = head
    return room.rstrip(" \n,;:-—") + "…"


def _cut_lines(text: str, chars: int, lines: int) -> str:
    """The body at rest: blank lines closed up, at most `lines` lines and `chars` characters."""
    rows = [ln.rstrip() for ln in str(text or "").replace("\r\n", "\n").split("\n") if ln.strip()]
    out: List[str] = []
    used = 0
    for ln in rows:
        if len(out) == lines:
            break
        room = chars - used
        if room <= 1:
            break
        if len(ln) > room:
            out.append(cut(ln, room))
            used = chars
            break
        out.append(ln)
        used += len(ln) + 1
    shown = "\n".join(out)
    whole = "\n".join(rows)
    if shown != whole and not shown.endswith("…"):
        shown = shown.rstrip(" ,;:") + "…"
    return shown


# ---------------------------------------------------------------------------------------------
# the renderer: the only place a card's text and keyboard are put together
# ---------------------------------------------------------------------------------------------

GENERIC_MORE = "card:more"
GENERIC_LESS = "card:less"


def _toggle(card: Card) -> Tuple[str, str]:
    more, less = card.toggle if card.toggle and card.toggle[0] else (GENERIC_MORE, GENERIC_LESS)
    return more, less or GENERIC_LESS


def _trigger_line(text: str, limit: int) -> str:
    line = one_line(text)
    if not line:
        return ""
    if not line.startswith(TRIGGER_MARKS):
        line = "↩ " + line
    if limit and len(line) > limit:
        # The words are cut, never the time after the last " · ".
        words, sep, when = line.rpartition(" · ")
        if sep and re.search(r"\d:\d\d|\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b", when) and len(when) < 30:
            line = cut(words, max(20, limit - len(when) - 3)) + " · " + when
        else:
            line = cut(line, limit)
    return line


def _header(card: Card, spec: Spec, opened: bool) -> str:
    words = one_line(card.header)
    limit = spec.header_max
    if spec.kind == QUESTION and not opened and len(words) > limit:
        words = cut(words, limit)
    elif len(words) > limit and spec.kind != QUESTION:
        words = cut(words, limit)
    icon = (card.icon or "").strip()
    return f"{icon} {words}".strip() if icon else words


def _body(card: Card, spec: Spec, opened: bool) -> str:
    full = (card.body_full or card.body or "").strip("\n")
    if opened:
        return re.sub(r"\n{3,}", "\n\n", visible(full)).strip()
    body = visible(card.body or "").strip("\n")
    if spec.body_rest:
        body = _cut_lines(body, spec.body_rest, BODY_LINES_REST)
    return body


def _lines(card: Card, spec: Spec, opened: bool) -> List[str]:
    rows = [one_line(x) for x in (card.lines_full or card.lines if opened else card.lines) if one_line(x)]
    if opened:
        return rows
    shown = [cut(x, LINE_MAX) for x in rows[:spec.lines_rest]]
    return shown


def _lay_out(card: Card, opened: bool) -> str:
    spec = SPECS[card.kind]
    if not spec.marks:
        words = str((card.body_full or card.text) if opened else card.text or "").strip()
        if card.kind == PROOF and card.footer.strip():
            words = (words + "\n\n" + one_line(card.footer)).strip()
        if card.outcome:
            words = (words + "\n\n" + one_line(card.outcome)).strip()
        return words
    parts: List[str] = [_bold(_header(card, spec, opened))]
    body = _body(card, spec, opened)
    if spec.kind == QUESTION and not opened and len(one_line(card.header)) > spec.header_max:
        body = ""            # the whole question opens behind More
    if body:
        parts.append(body)
    lines = _lines(card, spec, opened)
    if lines:
        if card.would:
            parts.append(WOULD)
        parts.extend(lines)
    for n, item in enumerate(card.items if opened else card.items[:spec.lines_rest], 1):
        line = one_line(item.line) if opened else cut(one_line(item.line), LINE_MAX)
        parts.append(f"{n}. {line}")
        if item.trigger:
            parts.append(_trigger_mark() + _italic(_trigger_line(item.trigger, 0 if opened else TRIGGER_REST + 40)))
    if card.attachment.strip():
        parts.append(f"{ATTACH} {one_line(card.attachment)}")
    if opened:
        parts.extend(one_line(x) for x in card.extra if one_line(x))
    trig = (card.trigger_full or card.trigger) if opened else card.trigger
    line = _trigger_line(trig, 0 if opened else TRIGGER_REST + 40)
    if line and spec.trigger in ("one", "optional"):
        parts.append(_trigger_mark() + _italic(line))
    if card.outcome:
        parts.append(one_line(card.outcome))
    return "\n".join(p for p in parts if p)


def _rows(buttons: Sequence[Button]) -> List[List[Dict[str, str]]]:
    """Buttons in rows: up to three to a row while their labels are short, else one to a row."""
    out: List[List[Dict[str, str]]] = []
    row: List[Button] = []
    for b in buttons:
        trial = row + [b]
        # Several to a row only while each label is short (a long one gets a row of its own, 2026-12-15).
        if len(trial) > 3 or sum(len(x.label) for x in trial) > 34 or (len(trial) > 1 and max(
                len(x.label) for x in trial) > 22):
            if row:
                out.append([x.keyboard_button() for x in row])
            row = [b]
        else:
            row = trial
    if row:
        out.append([x.keyboard_button() for x in row])
    return out


def _clean_buttons(card: Card) -> List[Button]:
    out = []
    toggles = {d for d in (card.toggle or ("", "")) if d} | {GENERIC_MORE, GENERIC_LESS}
    for b in card.buttons:
        label = " ".join(str(b.label or "").split())
        if not label or (not b.data and not b.url):
            continue
        if b.data in toggles:
            continue                     # More and Hide are the renderer's own, never a card's button
        if len(label) > LABEL_MAX:
            label = cut(label, LABEL_MAX)
        out.append(Button(label, b.data, b.url, b.more, b.status))
    return out


_PRIVATE_RE = re.compile("[\ue000-\ue0ff]")


def _unmarked(card: Card) -> Card:
    """The card with no layout mark inside any of its words: someone else's text (an email that carries the
    private characters the cards use) can never open a quote or a bold run. Only the renderer adds marks.
    A NOTICE's or a PROOF's own text keeps its marks: it is laid out as given."""
    def clean(v: Any) -> Any:
        if isinstance(v, str):
            return _PRIVATE_RE.sub("", v)
        if isinstance(v, list):
            return [clean(x) for x in v]
        return v
    keep = ("text",) if not SPECS.get(card.kind, SPECS[NOTICE]).marks else ()
    changes = {}
    for name in ("header", "icon", "body", "body_full", "lines", "lines_full", "attachment", "extra", "trigger",
                 "trigger_full", "footer", "outcome") + (() if keep else ("text",)):
        v = getattr(card, name, None)
        if v is not None and clean(v) != v:
            changes[name] = clean(v)
    items = [Item(_PRIVATE_RE.sub("", i.line), _PRIVATE_RE.sub("", i.trigger)) for i in card.items]
    if any(a.line != b.line or a.trigger != b.trigger for a, b in zip(items, card.items)):
        changes["items"] = items
    return card.copy(**changes) if changes else card


def render(card: Any, *, opened: bool = False, fit: bool = True) -> Rendered:
    """The card's Telegram text (marked; telegram.to_html makes it HTML) and keyboard, at rest or opened.
    More is there only when the opened card shows more (words or buttons) than the card at rest."""
    card = _unmarked(Card.from_dict(card))
    if card.kind not in SPECS:
        card = card.copy(kind=NOTICE, text=card.text or visible(card.header + "\n" + card.body))
    rest_text = _lay_out(card, False)
    open_text = _lay_out(card, True)
    buttons = _clean_buttons(card)
    status = [b for b in buttons if b.status]
    acts = [b for b in buttons if not b.status]
    primary = [b for b in acts if not b.more]
    secondary = [b for b in acts if b.more]
    words_hidden = visible(rest_text) != visible(open_text)
    fits = len(primary) + len(secondary) <= BUTTONS_REST
    more_needed = bool(acts or words_hidden) and (words_hidden or not fits) and not card.outcome
    more_data, less_data = _toggle(card)
    if not more_needed:
        rest_keys = primary + secondary if fits else primary[:BUTTONS_REST]
        keyboard = [[b.keyboard_button()] for b in status] + _rows(rest_keys)
        text = open_text if opened and words_hidden else rest_text
        r = Rendered(text, keyboard, card, opened=False, more=False)
        return _fit(r, open_text if opened else text) if fit else r
    if opened:
        first = primary[:BUTTONS_REST - 1] + [Button(HIDE, less_data)]
        others = primary[BUTTONS_REST - 1:] + secondary
        keyboard = [[b.keyboard_button()] for b in status] + _rows(first) + _rows(others)
        r = Rendered(open_text, keyboard, card, opened=True, more=True)
        return _fit(r, open_text) if fit else r
    first = primary[:BUTTONS_REST - 1] + [Button(MORE, more_data)]
    keyboard = [[b.keyboard_button()] for b in status] + _rows(first)
    return Rendered(rest_text, keyboard, card, opened=False, more=True)


def _pieces(text: str, size: int = 4000) -> List[str]:
    """`text` in messages of at most `size` characters, each ending at a break (never inside a word)."""
    out, text = [], str(text or "").strip()
    while text:
        if len(text) <= size:
            out.append(text)
            break
        cut = max(text.rfind("\n", 0, size), text.rfind(" ", 0, size))
        cut = cut if cut > size // 2 else size
        out.append(text[:cut].rstrip())
        text = text[cut:].strip()
    return out


def _fit(r: Rendered, text: str) -> Rendered:
    """An opened card longer than one Telegram message: its longest part (the body, else the trigger's words) is
    cut at a break and the rest of it goes, word for word, in messages right under the card (follow); nothing is
    dropped."""
    if len(text) <= CARD_ROOM or not SPECS[r.card.kind].marks:
        r.text = text
        return r
    card = r.card.copy()
    rests: Dict[str, str] = {}
    # The words that asked give way first, then the words that go out (a draft is cut only when their words
    # alone cannot make room). What is cut continues, word for word and in the card's order, right under it.
    for attr in ("trigger_full", "body_full"):
        whole = visible(getattr(card, attr) or (card.trigger if attr == "trigger_full" else card.body))
        over = len(_lay_out(card, True)) - CARD_ROOM
        if over <= 0 or len(whole) < 400:
            continue
        keep = max(40 if attr == "trigger_full" else 200, len(whole) - over - 40)
        head = whole[:keep]
        brk = max(head.rfind("\n\n"), head.rfind("\n"), head.rfind(" "))
        if brk > keep // 2:
            head = head[:brk]
        if attr == "trigger_full" and " · " in whole[len(head):]:
            head = head.rstrip()          # the time goes with the words that follow
        rests[attr] = whole[len(head):].strip()
        setattr(card, attr, head.rstrip())
    follow: List[str] = []
    for attr in ("body_full", "trigger_full"):
        rest = rests.get(attr, "")
        follow += _pieces(rest)
    r.text = _lay_out(card, True)
    r.follow = follow
    return r


def plain(card: Any) -> str:
    """The card for a channel without buttons or marks (iMessage, the console's plain copy): the opened card's
    words, in the same order, as plain text."""
    c = Card.from_dict(card)
    return visible(_lay_out(c, True)).strip()


def put(meta: Dict[str, Any], rendered: Rendered) -> Dict[str, Any]:
    """Attach a rendered card to an Outbox row's meta (the only place telegram_buttons is written)."""
    meta.update(rendered.meta())
    return meta


def as_buttons(buttons: Any) -> List[Button]:
    """Buttons as data, from Buttons or from rows of keyboard buttons."""
    out: List[Button] = []
    for b in buttons or []:
        if isinstance(b, Button):
            out.append(b)
        elif isinstance(b, dict):
            out.append(Button(str(b.get("text") or ""), str(b.get("callback_data") or ""), str(b.get("url") or "")))
        elif isinstance(b, (list, tuple)):
            out.extend(as_buttons(b))
    return out


def notice(buttons: Iterable[Any], *, path: str = "", toggle: Tuple[str, str] = ("", "")) -> Card:
    """The buttons that go under a message whose words are a run's own (a reply, a notice): a NOTICE card."""
    return Card(NOTICE, buttons=as_buttons(buttons), path=path or _caller(), toggle=toggle)


def attach(meta: Dict[str, Any], buttons: Iterable[Button], *, path: str = "",
           toggle: Tuple[str, str] = ("", "")) -> Dict[str, Any]:
    """Buttons under a message: a NOTICE card rendered onto the row's meta. Buttons it already carries stay, first."""
    old = card_or_keyboard(meta)
    keep = list(old.buttons) if old is not None and old.kind == NOTICE else []
    card = notice(keep + list(buttons), path=path or _caller(), toggle=toggle if toggle[0] else
                  (old.toggle if old is not None else ("", "")))
    return put(meta, render(card))


# ---------------------------------------------------------------------------------------------
# reading a stored card (taps, stale buttons)
# ---------------------------------------------------------------------------------------------

def data_of(button: Any) -> str:
    """A keyboard button's callback data."""
    if isinstance(button, Button):
        return button.data
    return str((button or {}).get("callback_data") or "") if isinstance(button, dict) else ""


def label_of(button: Any) -> str:
    if isinstance(button, Button):
        return button.label
    return str((button or {}).get("text") or "") if isinstance(button, dict) else ""


def keyboard_of(meta: Optional[Dict[str, Any]]) -> List[List[Dict[str, str]]]:
    """The keyboard an Outbox row's message carries."""
    rows = (meta or {}).get("telegram_buttons") or []
    return [list(r) for r in rows if isinstance(r, list)]


def offered(meta: Optional[Dict[str, Any]], data: str) -> bool:
    """Whether the message still carries a button with this callback data."""
    return any(data_of(b) == data for r in keyboard_of(meta) for b in r)


def offered_label(meta: Optional[Dict[str, Any]], data: str) -> str:
    return next((label_of(b) for r in keyboard_of(meta) for b in r if data_of(b) == data), "")


def needle(prefix: str) -> str:
    """The text a stored row's meta holds when one of its buttons' data starts with `prefix` (a coarse search)."""
    return f'"callback_data": "{prefix}'


def card_of(meta: Optional[Dict[str, Any]]) -> Optional[Card]:
    raw = (meta or {}).get("card")
    if not raw:
        return None
    try:
        return Card.from_dict(raw)
    except (TypeError, ValueError):
        return None


def card_or_keyboard(meta: Optional[Dict[str, Any]]) -> Optional[Card]:
    """The card a row carries, or (a row written before cards were data) a NOTICE card of its keyboard."""
    card = card_of(meta)
    if card is not None:
        return card
    rows = keyboard_of(meta)
    return from_keyboard(rows) if rows else None


def drop_buttons(meta: Dict[str, Any], drop: Callable[[Dict[str, str]], bool]) -> bool:
    """Take the buttons `drop` names off a stored card (data and keyboard alike). True when one went."""
    card = card_of(meta)
    old = keyboard_of(meta)
    gone = any(drop(b) for r in old for b in r)
    if card is None:
        card = from_keyboard(old)
    kept = [b for b in card.buttons if not drop(b.keyboard_button())]
    card.buttons = kept
    put(meta, render(card, opened=bool(meta.get("card_opened"))))
    return gone


def from_keyboard(rows: Any, *, text: str = "", path: str = "") -> Card:
    """A NOTICE card holding the buttons of a message sent before cards were data (an older Outbox row)."""
    buttons = []
    for r in rows or []:
        for b in r or []:
            if isinstance(b, dict) and (b.get("callback_data") or b.get("url")):
                data = str(b.get("callback_data") or "")
                if data in (GENERIC_MORE, GENERIC_LESS):
                    continue
                buttons.append(Button(str(b.get("text") or ""), data, str(b.get("url") or "")))
    return Card(NOTICE, text=text, buttons=buttons, path=path or "stored message")


# ---------------------------------------------------------------------------------------------
# a card handed on as text (a held card is built before it is laid out for a channel)
# ---------------------------------------------------------------------------------------------
# held_card builds the card as data and hands it on as one string, as the code around it always passed card
# text along: PACK, the card's data as JSON (ASCII only, so no word in it can be read as a mark), PACK_END,
# then the card laid out at rest and opened, so code that only looks at the words still sees them. Words a
# caller adds after it (a schedule's name, files past the attachment cap) become lines of the opened card.
PACK = "\ue0f1"
PACK_END = "\ue0f2"


def pack(card: Card) -> str:
    from . import ownertext
    rest, full = render(card), render(card, opened=True)
    return (PACK + json.dumps(card.to_dict(), ensure_ascii=True) + PACK_END + rest.text + "\n" + ownertext.CARD_FULL
            + "\n" + full.text)


def is_packed(text: Any) -> bool:
    return str(text or "").startswith(PACK) and PACK_END in str(text or "")


def unpack(text: Any) -> Optional[Card]:
    """The card a packed text holds (with any words added after it as opened lines), or None."""
    raw = str(text or "")
    if not is_packed(raw):
        return None
    data, _, shown = raw[len(PACK):].partition(PACK_END)
    try:
        card = Card.from_dict(json.loads(data))
    except (TypeError, ValueError):
        return None
    from . import ownertext
    rest, full = render(card), render(card, opened=True)
    known = rest.text + "\n" + ownertext.CARD_FULL + "\n" + full.text
    added = shown[len(known):] if shown.startswith(known) else ""
    lines = [one_line(x) for x in visible(added).split("\n") if one_line(x)]
    if lines:
        card.extra = list(card.extra) + lines
    return card


def shown_of(text: Any) -> str:
    """The words of a packed card (its layouts), or the text itself."""
    raw = str(text or "")
    if is_packed(raw):
        return raw[len(PACK):].partition(PACK_END)[2]
    return raw


def from_text(text: Any, buttons: Any = None, *, path: str = "") -> Card:
    """A card sent before cards were data (an older Outbox row), read back from its words so an edit of it (More,
    an outcome, its buttons taken off) still goes through the renderer: its first line the header, its italic
    trigger line the trigger, every other line a line of what it says."""
    from . import ownertext
    raw = shown_of(text)
    if ownertext.CARD_FULL in raw:
        raw = raw.partition(ownertext.CARD_FULL)[0]
    p = parse(raw)
    head = p.header
    icon = next((i for i in ICONS if head.startswith(i)), "")
    rows = from_keyboard(buttons).buttons
    if not p.marks and not icon:
        return Card(NOTICE, text=visible(raw), buttons=rows, path=path or "stored message")
    kind = SEND if icon else APPROVAL
    card = Card(kind, header=head[len(icon):].strip() if icon else head, icon=icon,
                trigger=p.triggers[-1] if p.triggers else "", buttons=rows, path=path or "stored card")
    if kind == SEND:
        card.body = "\n".join(p.lines)
    else:
        card.lines = list(p.lines)
    return card


# ---------------------------------------------------------------------------------------------
# the validator
# ---------------------------------------------------------------------------------------------

_LABEL_RE = re.compile(r"^\s*(?:why|to|on|from|cc|bcc|subject|trigger|reason|action|task|request|status|note|"
                       r"details|asked|draft|context|channel|via|kind)\s*:", re.I)
_FROM_YOUR_RE = re.compile(r"\bfrom your\b", re.I)
_CHANNEL_WORD_RE = re.compile(r"^(?:telegram|whatsapp|imessage|text|sms|email|e-mail|agent|message|chat)\b", re.I)
_HELD_BOILER_RE = re.compile(r"\bnothing has been sent yet\b|\bI would send this to\b", re.I)
_RAW_ID_RES = (
    re.compile(r"(?<![\w/&])#\d+\b"),                                         # #12
    re.compile(r"(?<![\w-])-100\d{6,}(?!\d)"),                                # a Telegram group id
    re.compile(r"(?<![\w./:-])\d{9,}(?![\w-])"),                              # a long bare number (a chat id)
    re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I),
    re.compile(r"(?<![\w/=.-])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{16,}(?![\w/])", re.I),
    re.compile(r"\b(?:conversation_id|contact_id|chat_id|message_id|thread_id|request_id|task_id)\b", re.I),
    re.compile(r"\btg:-?\d+"),
)
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+|\n+")
_BLOCKQUOTE_RE = re.compile(r"<blockquote", re.I)


def _norm(text: Any) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", visible(text)).casefold().split())


def _sentences(text: Any) -> List[str]:
    out = []
    for s in _SENT_SPLIT_RE.split(visible(text)):
        n = _norm(s)
        if len(n.split()) >= 4 or (len(n) >= 24 and " " in n):
            out.append(n)
    return out


@dataclass
class Parsed:
    """A rendered card read back into its parts (from the marked text, or from Telegram HTML)."""
    header: str = ""
    header_bold: bool = False
    triggers: List[str] = field(default_factory=list)
    lines: List[str] = field(default_factory=list)       # every other line, in order
    blockquote: bool = False
    marks: bool = False


def from_legacy(meta: Dict[str, Any], text: str, *, opened: bool) -> Card:
    """A card sent before cards were data: its opened words were kept in meta["card_more"]. Read back into a
    card (its at-rest text, or the opened words for More), never with a wrapper or an internal prompt kept
    as its trigger."""
    from . import ownertext as _ot
    full = str((meta or {}).get("card_more") or "")
    head_part, sep, trig_part = full.partition(_ot.TRIGGER)
    if sep and ("THE MESSAGE THIS REPLIES TO" in trig_part or _ot.is_internal(visible(trig_part))):
        full = head_part.rstrip()
    return from_text(full if opened and full else str(text or ""), keyboard_of(meta))


def parse(text: Any) -> Parsed:
    t = _tg()
    from . import ownertext
    raw = str(text or "")
    p = Parsed()
    if _BLOCKQUOTE_RE.search(raw) or t.BLOCK[0] in raw or t.QUOTE_START in raw:
        p.blockquote = True
    html = bool(re.search(r"</?(?:b|i)>", raw))
    p.marks = t.is_card(raw) or html
    if html:
        import html as _html
        raw = (raw.replace("<b>", t.BOLD[0]).replace("</b>", t.BOLD[1]).replace("<i>", t.ITALIC[0])
               .replace("</i>", t.ITALIC[1]))
        raw = re.sub(r"</?blockquote[^>]*>", "", raw)
        raw = _html.unescape(raw)
    raw = raw.replace(ownertext.TRIGGER, "")
    for n, line in enumerate(raw.split("\n")):
        shown = visible(line).strip()
        if n == 0:
            p.header = shown
            p.header_bold = line.startswith(t.BOLD[0])
            continue
        if line.strip().startswith(t.ITALIC[0]) and shown.startswith(TRIGGER_MARKS):
            p.triggers.append(shown)
        elif shown:
            p.lines.append(shown)
    return p


# A fallback word where the card's destination belongs ("Draft to someone"): never a header (2026-12-16).
_FILLER_TARGET_RE = re.compile(r"(?i)^(?:.*\b(?:to|for|with|from)\s+)?(?:someone|somebody|them|unknown|"
                               r"a person|the recipient|recipient)\s*(?:✏️)?$")


def _model_text(text: str) -> bool:
    """Whether `text` carries any note written for the model (gate/wording.py MODEL_ONLY_PHRASES)."""
    from . import wording
    low = str(text or "").lower()
    return any(ph.lower() in low for ph in wording.MODEL_ONLY_PHRASES)


def validate(rendered: Rendered) -> List[str]:
    """What breaks the contract in a rendered card (empty when nothing does). Each problem is the rule's short
    name, then what it found where; nothing of the card's own words is in a problem's name."""
    card = rendered.card
    spec = SPECS.get(card.kind)
    if spec is None:
        return [f"unknown kind: {card.kind}"]
    problems: List[str] = []
    text = rendered.text
    p = parse(text)
    keys = [b for r in rendered.keyboard for b in r]
    # -- buttons ---------------------------------------------------------------------------------
    status_labels = {b.label for b in card.buttons if b.status}
    acting = [b for b in keys if label_of(b) not in status_labels]
    if not rendered.opened and len(acting) > BUTTONS_REST:
        problems.append(f"buttons at rest: {len(acting)} (at most {BUTTONS_REST})")
    for b in keys:
        label, data = label_of(b), data_of(b)
        if not label.strip():
            problems.append("a button without a label")
        if len(label) > LABEL_MAX:
            problems.append("a button label too long")
        if not data and not (isinstance(b, dict) and b.get("url")):
            problems.append("a button that does nothing")
        if len(data.encode("utf-8")) > DATA_MAX:
            problems.append("a button's data too long for Telegram")
    if spec.labels:
        for b in keys:
            if label_of(b) not in spec.labels + (MORE, HIDE) and label_of(b) not in status_labels:
                problems.append(f"a button this kind does not have: {label_of(b)[:20]}")
    labels = [label_of(b) for b in keys]
    if labels.count(MORE) > 1 or labels.count(HIDE) > 1 or (MORE in labels and HIDE in labels):
        problems.append("More and Hide together or twice")
    if rendered.opened and MORE in labels:
        problems.append("More on the opened card")
    if not spec.marks:
        if _model_text(visible(text)):
            problems.append("text written for the model, not for him")
        if p.marks and card.kind != PROOF:
            problems.append("card marks on a message laid out by its sender")
        if p.blockquote:
            problems.append("a blockquote")
        return _dedupe(problems)
    # -- the layout --------------------------------------------------------------------------------
    if p.blockquote:
        problems.append("a blockquote")
    if _model_text(visible(text)):
        problems.append("text written for the model, not for him")
    if not p.header or not p.header_bold:
        problems.append("no bold header on the first line")
    limit = spec.header_max + (3 if spec.icon else 0)
    if len(p.header) > limit + 2:
        problems.append(f"header longer than {limit} characters")
    if spec.icon:
        icon = next((i for i in ICONS if p.header.startswith(i)), "")
        if not icon:
            problems.append("header without its icon")
        dest = p.header[len(icon):].strip() if icon else p.header
        if _CHANNEL_WORD_RE.match(dest):
            problems.append("a channel word where the icon belongs")
        if not dest:
            problems.append("header without a destination")
        if _FILLER_TARGET_RE.search(dest):
            problems.append("a filler word in place of the destination")
    if card.kind == SEND and not one_line(_body(card, spec, True)):
        problems.append("no words: the card does not say what would go out or be done")
    if _FILLER_TARGET_RE.search(re.sub(r"^\S+\s+", "", p.header) if spec.icon else p.header):
        problems.append("a filler word in place of the destination")
    if spec.trigger == "one" and len(p.triggers) != 1:
        problems.append(f"trigger lines: {len(p.triggers)} (exactly 1)")
    if spec.trigger == "optional" and len(p.triggers) > 1:
        problems.append(f"trigger lines: {len(p.triggers)} (at most 1)")
    if spec.trigger == "none" and p.triggers:
        problems.append("a trigger line on a kind without one")
    if spec.trigger == "per item" and len(p.triggers) > len(card.items):
        problems.append("more trigger lines than items")
    if not rendered.opened:
        for line in p.triggers:
            if len(line) > TRIGGER_REST + 45:
                problems.append("trigger line too long at rest")
        body = _body(card, spec, False)
        if spec.body_rest and len(body) > spec.body_rest + 2:
            problems.append("body too long at rest")
        if body.count("\n") >= BODY_LINES_REST:
            problems.append("body on too many lines at rest")
        if len(card.lines) and len(_lines(card, spec, False)) > spec.lines_rest:
            problems.append("too many lines at rest")
    if len(visible(text)) > 4096:
        problems.append("longer than one Telegram message")
    # -- what the card itself says (not the draft: its words are the sender's, exactly) -------------
    body_text = _body(card, spec, rendered.opened)
    chrome = [p.header] + p.triggers + [ln for ln in p.lines if ln not in body_text.split("\n")]
    for line in chrome:
        if _LABEL_RE.match(line) and not line.startswith(WOULD):
            problems.append("a label line")
            break
    for line in chrome:
        if _FROM_YOUR_RE.search(line):
            problems.append('"from your ..."')
            break
    if any(_HELD_BOILER_RE.search(x) for x in chrome):
        problems.append("a held-message notice in place of the card")
    for line in chrome:
        if any(rx.search(line) for rx in _RAW_ID_RES):
            problems.append("a raw id")
            break
    # The trigger: one line, the asking words; never a replied-to message quoted, never the sender again when
    # the header already names them.
    dest_words = _norm(p.header.split(" ", 1)[1] if spec.icon and " " in p.header else p.header)
    for line in p.triggers:
        words = line.split(" ", 1)[1] if " " in line else ""
        who = words.split(":", 1)[0] if ":" in words[:60] else words.split(" · ", 1)[0] if " · " in words else ""
        if who and dest_words and _norm(who) == dest_words:
            problems.append("the trigger names the header's own destination")
    # Nothing twice: a sentence in two places, or the draft inside the trigger.
    slots: List[Tuple[str, List[str]]] = [("header", _sentences(p.header.replace(" — ", ". ")))]
    if body_text:
        slots.append(("body", _sentences(body_text)))
    for i, ln in enumerate(_lines(card, spec, rendered.opened)):
        slots.append((f"line {i + 1}", _sentences(ln)))
    for i, ln in enumerate(p.triggers):
        slots.append((f"trigger {i + 1}", _sentences(ln.split(" ", 1)[1] if " " in ln else ln)))
    if rendered.opened:
        for i, ln in enumerate(one_line(x) for x in card.extra):
            slots.append((f"extra {i + 1}", _sentences(ln.split(": ", 1)[1] if ": " in ln[:60] else ln)))
    seen: Dict[str, str] = {}
    for name, sents in slots:
        for s in sents:
            if s in seen and seen[s] != name:
                problems.append(f"said twice: {seen[s]} and {name}")
            seen.setdefault(s, name)
    body_n = _norm(body_text)
    for line in p.triggers:
        if body_n and len(body_n) >= 24 and body_n in _norm(line):
            problems.append("the trigger quotes the body")
    return _dedupe(problems)


def _dedupe(xs: List[str]) -> List[str]:
    return list(dict.fromkeys(xs))


# ---------------------------------------------------------------------------------------------
# repairing a card from its data
# ---------------------------------------------------------------------------------------------

def repair(card: Card) -> Card:
    """The same card with what breaks the contract taken out of its own data: ids, labels and "from your"
    words out of the lines it lays out, a sentence said twice kept only where it is first, a missing icon or
    trigger mark put in. The draft is never changed (it is what goes out, exactly)."""
    from . import ownertext
    c = card.copy()
    spec = SPECS.get(c.kind) or SPECS[NOTICE]

    def scrub(line: str) -> str:
        line = ownertext.strip_ids(line)
        line = _FROM_YOUR_RE.sub("", line)
        for rx in _RAW_ID_RES:
            line = rx.sub("", line)
        return " ".join(line.split())

    from . import wording
    # Notes written for the model come out of every slot (his words around them stay).
    for name in ("header", "body", "body_full", "trigger", "trigger_full", "footer", "text"):
        v = getattr(c, name, "")
        if v and _model_text(v):
            setattr(c, name, " ".join(wording.strip_model_notes(v).split()) if name.startswith("trigger")
                    else wording.strip_model_notes(v))
    c.lines = [wording.strip_model_notes(x) for x in c.lines if not _model_text(x) or wording.strip_model_notes(x)]
    c.extra = [x for x in c.extra if not _model_text(x)]
    c.header = scrub(c.header)
    if spec.icon:
        if c.icon not in ICONS:
            c.icon = ICONS[0]
        c.header = _CHANNEL_WORD_RE.sub("", c.header).strip(" —-:") or c.header
    if _FILLER_TARGET_RE.search(c.header):
        # The plain truth instead of a filler: the call does not say who it reaches.
        c.header = "No recipient given" if c.kind == SEND else re.sub(
            r"(?i)\s*\b(?:to|for|with|from)\s+(?:someone|somebody|them|unknown)\b", "", c.header) or "Request"
    if c.kind == SEND and not one_line(c.body or c.body_full):
        c.body = "The held call carries no words to show."
    c.lines = [scrub(x) for x in c.lines if scrub(x) and not _LABEL_RE.match(x) and not _HELD_BOILER_RE.search(x)]
    c.extra = [scrub(x) for x in c.extra if scrub(x) and not _LABEL_RE.match(x) and not _HELD_BOILER_RE.search(x)]
    c.trigger, c.trigger_full = scrub(c.trigger), scrub(c.trigger_full)
    body = _norm(c.body)
    for attr in ("trigger", "trigger_full"):
        if body and len(body) >= 24 and body in _norm(getattr(c, attr)):
            setattr(c, attr, "")
    if spec.trigger == "one" and not one_line(c.trigger):
        c.trigger = "↩ " + time.strftime("%-I:%M %p")
    lead, sep, tail = c.header.partition(" — ")
    if sep and _sentences(tail) and any(set(_sentences(tail)) <= set(_sentences(x)) for x in c.lines + [c.body]):
        c.header = lead                 # the header's task is said under it already: the header keeps its name
    seen = set(_sentences(c.header)) | set(_sentences(c.body))
    kept = []
    for line in c.lines:
        sents = _sentences(line)
        if sents and all(s in seen for s in sents):
            continue
        seen.update(sents)
        kept.append(line)
    c.lines = kept
    return c


def minimal(card: Card) -> Card:
    """The least card of its kind that still asks what it asks: its header, one line of its body, its trigger, and
    its first buttons. What a card that cannot be repaired is sent as."""
    spec = SPECS.get(card.kind) or SPECS[NOTICE]
    if not spec.marks:
        return Card(card.kind, text=visible(card.text), footer=card.footer, outcome=card.outcome,
                    buttons=[b for b in card.buttons if not b.more][:BUTTONS_REST] or card.buttons[:BUTTONS_REST],
                    path=card.path)
    c = repair(card)
    out = Card(c.kind, header=cut(one_line(c.header), spec.header_max) or "Blatbot",
               icon=c.icon if c.icon in ICONS else (ICONS[0] if spec.icon else ""),
               body=cut(one_line(c.body), 120), trigger=cut(one_line(c.trigger), TRIGGER_REST) if spec.trigger in (
                   "one", "optional") else "", outcome=c.outcome, path=c.path, toggle=c.toggle)
    if spec.trigger == "one" and not out.trigger:
        out.trigger = "↩ " + time.strftime("%-I:%M %p")
    acts = [b for b in c.buttons if not b.status]
    out.buttons = [b for b in c.buttons if b.status] + [Button(b.label, b.data, b.url) for b in acts][:BUTTONS_REST]
    return out


# ---------------------------------------------------------------------------------------------
# the gate: the only way out (telegram.py calls it for every send and every edit)
# ---------------------------------------------------------------------------------------------

_HEALTH_LOCK = threading.Lock()
_HEALTH: Dict[str, Any] = {"checked": 0, "rebuilt": 0, "repaired": 0, "minimal": 0, "bypassed": 0, "last": []}


def health() -> Dict[str, Any]:
    """What the gate has seen since the gateway started: cards checked, and the ones it had to rebuild, repair,
    send minimal, or that bypassed the renderer (each an error in the log, with the path that made it)."""
    with _HEALTH_LOCK:
        return {k: (list(v) if isinstance(v, list) else v) for k, v in _HEALTH.items()}


def _count(what: str, *, kind: str, path: str, problems: List[str]) -> None:
    with _HEALTH_LOCK:
        _HEALTH[what] = int(_HEALTH.get(what, 0)) + 1
        _HEALTH["last"] = (_HEALTH["last"] + [{"at": time.time(), "what": what, "kind": kind, "path": path,
                                               "problems": problems[:6]}])[-10:]


def reset_health() -> None:
    with _HEALTH_LOCK:
        _HEALTH.update({"checked": 0, "rebuilt": 0, "repaired": 0, "minimal": 0, "bypassed": 0, "last": []})


_SKIP_FRAMES = ("cardcontract.py", "telegram.py", "gateway.py", "asyncio", "contextlib", "functools")


def _caller() -> str:
    """The first frame outside the transport: module:function of the code that made the message."""
    try:
        for f in inspect.stack(context=0)[2:]:
            name = f.filename.replace("\\", "/")
            if any(s in name for s in _SKIP_FRAMES) or "/site-packages/" in name:
                continue
            mod = name.rsplit("/", 1)[-1].removesuffix(".py")
            return f"{mod}:{f.function}"
    except Exception:  # noqa: BLE001 - the path is for the log only
        pass
    return "unknown"


def _same(a_text: str, a_keys: Any, r: Rendered) -> bool:
    return visible(a_text).strip() == visible(r.text).strip() and _labels_data(a_keys) == _labels_data(r.keyboard)


def _labels_data(rows: Any) -> List[Tuple[str, str]]:
    return [(label_of(b), data_of(b) or str((b or {}).get("url") or "")) for r in rows or [] for b in r or []]


def gate(text: Any, buttons: Any, *, card: Any = None, opened: Optional[bool] = None,
         method: str = "", path: str = "", text_given: bool = True) -> Tuple[str, Optional[list]]:
    """The message as it may go: (text, keyboard). A message with no buttons and no card marks goes unchanged.
    One with a card: rendered from that data and checked; when what was handed in differs from the render, the
    render goes (counted as rebuilt); when the render breaks the contract, its repaired data goes, else the
    minimal card. One with buttons or marks but no card data bypassed the renderer: logged as an error with the
    path that made it, counted, and the minimal card of its words and first buttons goes instead."""
    text = str(text or "")
    tg = _tg()
    if card is None and is_packed(text):
        card, text = unpack(text), ""
        text_given = False
    if card is None and not buttons and not tg.is_card(text):
        return text, buttons
    with _HEALTH_LOCK:
        _HEALTH["checked"] = int(_HEALTH["checked"]) + 1
    if card is None:
        where = path or _caller()
        made = from_keyboard(buttons, text=visible(text), path=where)
        if tg.is_card(text):
            first, _, rest = visible(text).strip().partition("\n")
            made = made.copy(text=first + ("\n" + rest if rest else ""))
        problems = ["built outside the renderer"]
        logger.error("[cards] a %s with buttons or card marks from %s bypassed the card contract; sent as the "
                     "minimal card", method or "message", where)
        _count("bypassed", kind=NOTICE, path=where, problems=problems)
        r = render(minimal(made))
        return r.text, (r.keyboard or None)
    c = Card.from_dict(card)
    where = c.path or path or _caller()
    r = render(c, opened=bool(opened))
    problems = validate(r)
    if problems:
        fixed = repair(c)
        r2 = render(fixed, opened=bool(opened))
        p2 = validate(r2)
        if not p2:
            logger.error("[cards] a %s card from %s broke the contract (%s); its repaired data went",
                         c.kind, where, "; ".join(problems))
            _count("repaired", kind=c.kind, path=where, problems=problems)
            return r2.text, (r2.keyboard or None)
        r3 = render(minimal(c), opened=False)
        logger.error("[cards] a %s card from %s broke the contract (%s); the minimal card went", c.kind, where,
                     "; ".join(p2))
        _count("minimal", kind=c.kind, path=where, problems=p2)
        return r3.text, (r3.keyboard or None)
    if text_given and not _same(text, buttons, r) and SPECS[c.kind].marks:
        logger.error("[cards] a %s card from %s was changed after it was rendered; rebuilt from its data",
                     c.kind, where)
        _count("rebuilt", kind=c.kind, path=where, problems=["changed after rendering"])
    elif not _labels_data(buttons) == _labels_data(r.keyboard):
        logger.error("[cards] the buttons of a %s card from %s were changed after it was rendered; rebuilt",
                     c.kind, where)
        _count("rebuilt", kind=c.kind, path=where, problems=["buttons changed after rendering"])
    out_text = r.text if SPECS[c.kind].marks else (text if text_given and text.strip() else r.text)
    return out_text, (r.keyboard or None)


def check(text: Any, buttons: Any, card: Any = None, *, opened: bool = False) -> List[str]:
    """What the gate would find in one outgoing message (the replay harness checks every message with it):
    [] for a plain message or a card that meets the contract as handed in."""
    text = str(text or "")
    if card is None and not buttons and not _tg().is_card(text) and not re.search(r"</?(?:b|i|blockquote)", text):
        return []
    if card is None:
        if buttons or _tg().is_card(text):
            return ["built outside the renderer"]
        return []
    c = Card.from_dict(card)
    r = render(c, opened=opened)
    problems = validate(r)
    if SPECS.get(c.kind, SPECS[NOTICE]).marks and text.strip() and not _same(text, buttons, r):
        problems.append("changed after it was rendered")
    elif _labels_data(buttons) != _labels_data(r.keyboard):
        problems.append("buttons changed after it was rendered")
    return problems


# ---------------------------------------------------------------------------------------------
# the generic More / Hide (cards that have no handler of their own)
# ---------------------------------------------------------------------------------------------

async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """More / Hide on a card whose toggle is the generic one: the stored card, opened or folded, in place."""
    tg = _tg()
    opening = t.get("data") == GENERIC_MORE

    async def say(text: str = "") -> None:
        try:
            await tg.answer_tap(t["id"], text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[cards] could not acknowledge a tap: %s", type(exc).__name__)

    row = manager.store.outbox_by_provider_id(f"tg:{t.get('chat_id')}:{t.get('message_id')}")
    try:
        meta = json.loads((row or {}).get("meta_json") or "{}")
    except ValueError:
        meta = {}
    card = card_of(meta)
    if row is None or card is None:
        await say()
        return {"result": "unknown"}
    r = render(card, opened=opening)
    text = r.text if SPECS[card.kind].marks else str(row.get("text") or card.text)
    try:
        await tg.edit_message(t["chat_id"], t["message_id"], text, buttons=r.keyboard, card=card, opened=opening)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[cards] could not %s a card: %s", "open" if opening else "fold", type(exc).__name__)
    meta["card_opened"] = opening
    meta["telegram_buttons"] = r.keyboard
    try:
        manager.store.set_outbox_meta(int(row["id"]), meta)
    except Exception:  # noqa: BLE001
        logger.debug("[cards] could not keep the card's state", exc_info=True)
    await say()
    return {"result": "opened" if opening else "folded"}
