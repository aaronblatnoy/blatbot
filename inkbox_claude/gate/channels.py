"""The one table of channels: what a card and a draft look like on each channel the system knows.

The owner, 2026-12-24, of a card about a Telegram message headed "Original email", with a Subject and a sign-off: "this
is telegram. so original email is wrong. you want the 'email' to be abstracted to whatever the channel actually is",
and "certain header items should be discretionary because having a subject on a telegram message makes no sense, so
there should be code determining what should be happening for these. like if it's an email it needs a subject otherwise
it doesn't".

One entry says everything that depends on the channel. Nothing about a channel is written in a card builder, a template
or a prompt; they all read this table:

* the card builders (gate/cardspec.py, askcard.py, approvalcard.py, readycard.py): the word of the original, the header
  lines it has, how a run of messages is shown, the word on the source line, the header lines of a draft;
* the check of every card (cardspec.validate): a field the channel needs and the card lacks, and a field it does not
  have and the card shows, are each refused;
* the check of every drafted response (gate/replydraft.py problems);
* the system prompt of whatever writes a response (gate/arrive.py system_for, gate/replydraft.py direct_system): form().

Which channel a thing is on is read from its record, never guessed from its words: the request's mode, the item's or
the facts' own `channel` field, else the registry's entry for the feed source (feedspecs.Meta.channel). A new channel is
one new entry; tests/test_channels.py fails when a channel the system knows has none.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST


@dataclass(frozen=True)
class Channel:
    key: str
    word: str                              # what it is called: "Telegram", "email"
    thing: str = "message"                 # the word of an original from it: "Original <thing>"
    # The original: its header lines and the ones it must have. A channel whose original is a `talk` has none: each
    # message is one line, who wrote it and when, then their words.
    original: Tuple[str, ...] = ()
    original_must: Tuple[str, ...] = ()
    talk: bool = True
    # The draft: its header lines, the ones it must have and the ones it never has.
    draft: Tuple[str, ...] = ("To", "On")
    draft_must: Tuple[str, ...] = ("To",)
    draft_never: Tuple[str, ...] = ("Subject", "Cc", "Bcc", "Date")
    answer: str = "message"                # the phrase over an answer (writekinds.WOULD): "I would send"
    on: Optional[str] = None               # its name on a draft's On line, when that is not `word` ("": no line)
    greeting: bool = False
    signoff: str = ""
    kind: str = ""                         # what a held message on it is called (askcard.describe), when not `word`
    reply: str = ""                        # "this is a <reply>" in the form of the response
    title: str = "Message {who}"           # what sending on it is, as an approval's header says it
    send: str = "Send message"             # the button that sends on it, where the card must say the channel

    @property
    def shown_on(self) -> str:
        return self.word if self.on is None else self.on

    @property
    def has_subject(self) -> bool:
        return "Subject" in self.draft


_MAIL = dict(original_must=("From", "To"), talk=False, draft=("From", "To", "Cc", "Bcc", "Subject"),
             draft_must=("To", "Subject"), draft_never=("On",), answer="reply", greeting=True, signoff="Best,")

CHANNELS: Dict[str, Channel] = {c.key: c for c in (
    Channel("email", "email", "email", original=("From", "To", "Cc", "Date", "Subject"),
            reply="an email", title="Email {who}", send="Send email", **_MAIL),
    # A message through a website's contact form: read as a message, answered by email.
    Channel("form", "contact form", "message", original=("From", "To", "Date"),
            reply="an email answering a contact-form message",
            title="Email {who}", send="Send email", **_MAIL),
    Channel("telegram", "Telegram", reply="a Telegram chat reply", title="Send a Telegram message to {who}",
            send="Send on Telegram"),
    Channel("whatsapp", "WhatsApp", reply="a WhatsApp chat reply", title="Send a WhatsApp message to {who}",
            send="Send on WhatsApp"),
    Channel("imessage", "iMessage", reply="an iMessage chat reply", kind="text", title="Send an iMessage to {who}",
            send="Send on iMessage"),
    Channel("sms", "text", "text", on="text message", reply="a text message", title="Text {who}", send="Send text"),
    Channel("voice", "phone call", reply="something said on a phone call", kind="call", title="Call {who}", send="Call"),
    Channel("console", "the console", reply="a message in the console chat"),
    # A chat inside an application (a comment, a question on a deal): no name of its own beyond where it is.
    Channel("chat", "message", on="", reply="a chat reply"),
)}
EMAIL, FORM, CHAT = CHANNELS["email"], CHANNELS["form"], CHANNELS["chat"]
# Every header line a draft or an original can have on any channel, in the order a card shows them.
FIELDS = ("From", "To", "Cc", "Bcc", "In", "On", "Date", "Subject")


def get(key: Any) -> Optional[Channel]:
    return CHANNELS.get(str(key or "").strip().lower())


def words() -> Dict[str, str]:
    """Each surface's word (ownertext.SURFACE): the channels a request or a message can be on."""
    return {k: CHANNELS[k].word for k in ("imessage", "sms", "email", "voice", "telegram", "whatsapp", "console")}


def for_source(source: Any) -> Optional[Channel]:
    """The channel of a feed source, from the registry; None for a source whose items are not messages."""
    from . import feedspecs, prepare
    source = str(source or "")
    if source in prepare.MAIL_SOURCES:
        return EMAIL
    for meta in feedspecs.LEGACY + feedspecs.CUSTOM:
        if meta.name == source and meta.channel:
            return CHANNELS[meta.channel]
    if source in prepare.CHAT_SOURCES:
        return CHAT
    spec = feedspecs.by_name().get(source)
    if spec is None:
        return None
    if spec.name_f:
        return FORM
    return CHAT if spec.icon == "chat" else None


def of(source: Any = "", item: Any = None, facts: Any = None, mode: Any = "") -> Optional[Channel]:
    """The channel of a record: its own `channel` field (the facts', then the item's), the request's mode, else its
    feed source's."""
    from . import originals
    for rec in (facts, item):
        if isinstance(rec, dict) and get(rec.get("channel")):
            return get(rec["channel"])
    if get(mode):
        return get(mode)
    source = str(source or (facts or {}).get("source") or "") if isinstance(facts, dict) or source else ""
    if source and originals.about_email(source, item if isinstance(item, dict) else {}):
        return EMAIL
    return for_source(source)


def of_offer(offer: Any) -> Optional[Channel]:
    """The channel of what an offer rests on first: its facts, else the item it came from."""
    offer = offer if isinstance(offer, dict) else {}
    fact = next((f for f in offer.get("sources") or [] if isinstance(f, dict)), {})
    came = next((f for f in offer.get("from_items") or [] if isinstance(f, dict)), {})
    return of(came.get("source") or fact.get("source") or "", came.get("item"), fact)


def is_chat(ch: Optional[Channel]) -> bool:
    """A channel answered by a chat message, never an email."""
    return ch is not None and not ch.has_subject


def by_on(value: Any) -> Optional[Channel]:
    """The channel a draft's On line names ("Telegram", "text message")."""
    said = " ".join(str(value or "").split()).casefold()
    return next((c for c in CHANNELS.values() if c.talk and said and said in (
        c.shown_on.casefold(), c.word.casefold())), None)


def of_call(tool: Any, args: Any = None, kind: Any = "") -> Optional[Channel]:
    """The channel a held call sends on: its own `surface`, else what the message is called (askcard.describe: the Mac's
    Messages app sends a "text"), else the channel its tool is named for ("inkbox_send_imessage")."""
    from . import outcomes
    surface = str((args or {}).get("surface") or "").strip().lower() if isinstance(args, dict) else ""
    got = get(outcomes._SURFACE_ALIASES.get(surface, surface))
    named = re.split(r"[^a-z]+", str(tool or "").rsplit("__", 1)[-1].lower())
    every = list(CHANNELS.values())
    return got or next((c for c in every if kind and c.word == str(kind)), None) or next(
        (c for c in every if c.key in named and c.key != "form"), None) or next(
        (c for c in every if kind and c.kind == str(kind)), None)


# -- the original as a run of messages ---------------------------------------------------------------------------

def talk(messages: Any, now: Any = None) -> List[Tuple[str, str, str]]:
    """(who, when, words) of each message, its time as a card shows one: "7:15 PM" today, "Tue 12/8 3:08 PM" else."""
    from . import askcard
    out = []
    for m in messages or []:
        text = str((m or {}).get("text") or "").strip()
        if text:
            when = (m or {}).get("when") or (m or {}).get("at")
            out.append((" ".join(str(m.get("sender") or "someone").split()),
                        askcard.short_when(when, now) or " ".join(str(when or "").split()), text))
    return out


_KEPT_RE = re.compile(r"^([^\n:(]{1,120}) \((\d{4}-\d{2}-\d{2}T[^)\n]+)\): ", re.M)


def kept_talk(text: Any, who: str, when: Any) -> List[Dict[str, Any]]:
    """The messages of an original kept as one text, before each was kept on its own (2026-12-24): a card already
    waiting is laid out again from it ("Dana Reyes (2026-...): their words", one after the other)."""
    text = str(text or "")
    at = list(_KEPT_RE.finditer(text))
    if not at or at[0].start():
        return [{"sender": who, "when": when, "text": text}]
    ends = [m.start() for m in at[1:]] + [len(text)]
    return [{"sender": m.group(1), "when": m.group(2), "text": text[m.end():end].strip()} for m, end in zip(at, ends)]


def talk_line(who: str, when: str, text: str) -> str:
    return ", ".join(x for x in (who, when) if x) + f": {text}"


# -- the form of a response --------------------------------------------------------------------------------------

def form(ch: Optional[Channel]) -> str:
    """What the writer of a response on this channel is told of its form, for its system prompt."""
    ch = ch or EMAIL
    if ch.has_subject:
        return (f"FORM OF THE RESPONSE: this is {ch.reply}. It has a subject (Re: and the original's subject), a "
                f"greeting, the reply, and the sign-off \"{ch.signoff}\" with {_OWNER_FIRST} on the line under it.")
    return (f"FORM OF THE RESPONSE: this is {ch.reply}. It is short, the way a chat message is written: no subject "
            "(subject is \"\"), no cc (cc is []), no greeting, no sign-off and no name at the end.")


_NAME = r"[A-Z][\w.'’-]*"
_GREETING = re.compile(rf"^\s*(?i:hi|hey|hello|dear|good (?:morning|afternoon|evening))(?:[ ,]+{_NAME}){{0,3}}\s*[,!:.]?\s*(?:\n|$)|"
                       rf"^\s*(?i:hi|hey|hello|dear)\s+{_NAME}(?:\s+{_NAME})?\s*[,:!]")
_SIGNOFF = re.compile(r"\n\s*(?:(?:best|best regards|kind regards|warm regards|regards|sincerely|cheers)\s*,?\s*(?:\n[^\n]{1,40})?|"
                      r"(?:many thanks|thanks|thank you)\s*(?:,\s*(?:\n[^\n]{1,40})?|\n[^\n]{1,40}))\s*$", re.I)


def has_greeting(body: Any) -> bool:
    return bool(_GREETING.match(str(body or "")))


def has_signoff(body: Any) -> bool:
    return bool(_SIGNOFF.search("\n" + str(body or "").strip()))


def form_problems(ch: Optional[Channel], resp: Any, name: str = "response") -> List[str]:
    """What in a drafted response is not its channel's form: a field the channel needs and it lacks, one the channel
    does not have, and on a chat a greeting or a sign-off."""
    if ch is None or not isinstance(resp, dict):
        return []
    has = {"To": resp.get("to"), "Cc": resp.get("cc"), "Subject": str(resp.get("subject") or "").strip()}
    out = [f"{name}.{f.lower()} is missing: {ch.reply} has one" for f in ch.draft_must if f in has and not has[f]]
    out += [f"{name}.{f.lower()} must be empty: {ch.reply} has none" for f in ch.draft_never if has.get(f)]
    if not ch.greeting and has_greeting(resp.get("body")):
        out.append(f"{name}.body opens with a greeting: {ch.reply} has none")
    if not ch.signoff and has_signoff(resp.get("body")):
        out.append(f"{name}.body ends with a sign-off: {ch.reply} has none")
    return out


def fit(ch: Optional[Channel], resp: Any) -> Any:
    """A drafted response with what its channel does not have taken off: the net under the prompt, so a chat message
    never goes on a card as an email. The same response for a channel answered by email, and for none."""
    if not is_chat(ch) or not isinstance(resp, dict):
        return resp
    body = str(resp.get("body") or "").strip()
    kept = _GREETING.sub("", body, count=1).strip()
    kept = _SIGNOFF.sub("", "\n" + kept).strip()
    return {**resp, "cc": [], "subject": "", "body": kept or body}


def guide() -> str:
    """The form of a response on every channel items arrive on, by the feed sources of each, for the system prompt of
    a step that reads items of any of them."""
    from . import feedspecs
    named: Dict[str, List[str]] = {}
    for meta in feedspecs.LEGACY + feedspecs.CUSTOM:
        if meta.channel:
            named.setdefault(meta.channel, []).append(meta.name)
    for spec in feedspecs.SPECS:
        if spec.name_f or spec.icon == "chat":
            named.setdefault("form" if spec.name_f else "chat", []).append(spec.name)
    return "".join(f"- items from {', '.join(names)}: {form(CHANNELS[key])}\n" for key, names in named.items())
