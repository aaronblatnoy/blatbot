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
* the markup of every message that goes out (`markup`, render): how bold, italic, links and lists are written there. The
  owner, 2026-12-24, of a group that read "<b>" on iMessage: "for imessage it's * that bolds not <b>". iMessage shows
  an asterisk as an asterisk, though, so every answer there carried them; 2026-12-29, of one such answer: "you still
  haven't fixed the embellishments. i want those gone." A message on iMessage is plain words: no mark of any kind;
* the system prompt of whatever writes a response (gate/arrive.py system_for, gate/replydraft.py direct_system): form().

Which channel a thing is on is read from its record, never guessed from its words: the request's mode, the item's or
the facts' own `channel` field, else the registry's entry for the feed source (feedspecs.Meta.channel). A new channel is
one new entry; tests/test_channels.py fails when a channel the system knows has none.
"""
from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST


@dataclass(frozen=True)
class Markup:
    """How formatting is written on one channel. A message is written inside the system in one form (the tags <b>, <i>,
    <a>, or Markdown); render() turns it into this one, at the send path, for every message. bold and italic are what
    goes before and after the words ("" is none: the words stay, plain). `link` is a pattern of {words} and {url}."""
    bold: str = ""
    italic: str = ""
    strike: str = ""
    link: str = "{words} ({url})"
    bullet: Optional[str] = "• "           # what a list's line starts with; None: as its writer wrote it
    line: str = "\n"                       # a line break
    native: bool = False                   # the channel's sender reads the internal form itself (Telegram, tgformat.py)
    said: str = "plain text only: no tags, no asterisks, no Markdown"      # what a writer is told

    @property
    def plain(self) -> bool:
        return not (self.native or self.bold or self.italic)


PLAIN = Markup()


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
    has_drafts: bool = False               # this channel has a place to keep an unsent message
    greeting: bool = False
    signoff: str = ""
    kind: str = ""                         # what a held message on it is called (askcard.describe), when not `word`
    reply: str = ""                        # "this is a <reply>" in the form of the response
    title: str = "Message {who}"           # what sending on it is, as an approval's header says it
    send: str = "Send message"             # the button that sends on it, where the card must say the channel
    markup: Optional[Markup] = None        # how formatting is written there; every entry says (tests/test_channel_markup.py)

    @property
    def shown_on(self) -> str:
        return self.word if self.on is None else self.on

    @property
    def has_subject(self) -> bool:
        return "Subject" in self.draft


_MAIL = dict(original_must=("From", "To"), talk=False, draft=("From", "To", "Cc", "Bcc", "Subject"),
             draft_must=("To", "Subject"), draft_never=("On",), answer="reply", has_drafts=True, greeting=True, signoff="Best,",
             # Sent as body_text alone (gateway.send_to_contact, tools.inkbox_send_email): a mail program shows it as typed.
             markup=Markup(bullet=None))

CHANNELS: Dict[str, Channel] = {c.key: c for c in (
    Channel("email", "email", "email", original=("From", "To", "Cc", "Date", "Subject"),
            reply="an email", title="Email {who}", send="Send email", **_MAIL),
    # A message through a website's contact form: read as a message, answered by email.
    Channel("form", "contact form", "message", original=("From", "To", "Date"),
            reply="an email answering a contact-form message",
            title="Email {who}", send="Send email", **_MAIL),
    Channel("telegram", "Telegram", reply="a Telegram chat reply", title="Send a Telegram message to {who}",
            send="Send on Telegram", markup=Markup(
                "<b>", "<i>", link='<a href="{url}">{words}</a>', native=True,
                said="<b>bold</b> and <i>italic</i> tags, and \"• \" at the start of a list's lines")),
    Channel("whatsapp", "WhatsApp", reply="a WhatsApp chat reply", title="Send a WhatsApp message to {who}",
            send="Send on WhatsApp", markup=Markup(
                "*", "_", "~", said="*bold* with one asterisk on each side, _italic_, \"• \" for a list; no tags")),
    Channel("imessage", "iMessage", reply="an iMessage chat reply", kind="text", title="Send an iMessage to {who}",
            send="Send on iMessage", markup=Markup(
                said="plain words only: no asterisks, no tags, no Markdown, nothing marked as bold; \"• \" for a list")),
    Channel("sms", "text", "text", on="text message", reply="a text message", title="Text {who}", send="Send text",
            markup=PLAIN),
    Channel("voice", "phone call", reply="something said on a phone call", kind="call", title="Call {who}", send="Call",
            markup=Markup(link="{words}", bullet="", said="plain spoken words: no tags, marks or links")),
    Channel("console", "the console", reply="a message in the console chat", markup=PLAIN),
    # A chat inside an application (a comment, a question on a deal): no name of its own beyond where it is.
    Channel("chat", "message", on="", reply="a chat reply", markup=PLAIN),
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
    if get(offer.get("channel")):
        return get(offer["channel"])
    fact = next((f for f in offer.get("sources") or [] if isinstance(f, dict)), {})
    came = next((f for f in offer.get("from_items") or [] if isinstance(f, dict)), {})
    found = of(came.get("source") or fact.get("source") or "", came.get("item"), fact)
    if found is not None:
        return found
    # A proposed email may come from another kind of item, with its draft kept as an attachment.
    if any(isinstance(a, dict) and isinstance(a.get("email"), dict) for a in offer.get("attachments") or []):
        return EMAIL
    if isinstance(offer.get("response"), dict) and offer["response"].get("subject"):
        return EMAIL
    return None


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


# -- markup --------------------------------------------------------------------------------------------------------

_FORMAT_TAGS = "b|strong|i|em|u|s|strike|del|code|pre|tt|blockquote|a|p|br|hr|ul|ol|li|div|span|h[1-6]"
_TAG = re.compile(rf"</?(?:{_FORMAT_TAGS})(?:\s[^<>]*)?/?\s*>", re.I)
_ESCAPED_TAG = re.compile(rf"&lt;(/?(?:{_FORMAT_TAGS})(?:\s(?:(?!&gt;).)*)?/?\s*)&gt;", re.I)
_A = re.compile(r"<a\s[^<>]*?href\s*=\s*[\"']?([^\"'\s<>]+)[\"']?[^<>]*>(.*?)</a\s*>", re.I | re.S)
_MD_LINK = re.compile(r"\[([^\]\n]+)\]\(((?:https?://|mailto:|tg://)[^)\s]+)\)")
_WHOLE_LINK = re.compile(r"(?:https?://|mailto:)\S+")


def _wrap(mark: str, words: str) -> str:
    """The words between a mark, line by line, the mark against the words; none round nothing, or round itself."""
    if not mark:
        return words
    out = []
    for line in words.split("\n"):
        inner = line.strip()
        if not inner or (inner.startswith(mark) and inner.endswith(mark) and len(inner) > 1):
            out.append(line)
            continue
        at = line.index(inner)
        out.append(line[:at] + mark + inner + mark + line[at + len(inner):])
    return "\n".join(out)


def has_tags(text: Any) -> bool:
    """A formatting tag, or one written escaped, that somebody would read as such."""
    return bool(_TAG.search(str(text or "")) or _ESCAPED_TAG.search(str(text or "")))


def render(ch: Any, text: Any, *, exact: bool = False) -> str:
    """THE conversion of a message into the markup of the channel it goes out on, called at the send path for every
    message (manager._send, and once more where the channel itself is handed it, gateway.send_to_contact). Running it
    twice changes nothing. A channel that reads the internal form itself (Telegram) gets the text as it is. Elsewhere:
    tags and Markdown become the channel's own marks or go, their words staying; entities become the characters they
    stand for; no formatting tag is ever left. Asterisks that mark nothing are left alone. `exact`: words he approved
    as they are, where only what nobody should ever read (a tag, an entity) is turned."""
    text = str(text or "")
    ch = ch if isinstance(ch, Channel) else get(ch)
    m = (ch.markup if ch is not None else None) or PLAIN
    if m.native or not text:
        return text

    def link(url: str, words: str) -> str:
        words = " ".join(_TAG.sub("", words).split())
        url = _html.unescape(url)
        bare = re.sub(r"^(?:https?://|mailto:)|/$", "", url)
        if not words or words == url or re.sub(r"^https?://|/$", "", words) == bare:
            return url
        return m.link.format(words=words, url=url)
    links: List[str] = []

    def keep(made: str) -> str:
        links.append(made)
        return f"\x02{len(links) - 1}\x03"      # an address is never read for marks
    out = _ESCAPED_TAG.sub(lambda t: f"<{t.group(1)}>", text)
    out = _A.sub(lambda t: keep(link(t.group(1), t.group(2))), out)
    if not exact:
        out = _MD_LINK.sub(lambda t: keep(link(t.group(2), t.group(1))), out)
    out = _WHOLE_LINK.sub(lambda t: keep(t.group(0)) if not has_tags(t.group(0)) else t.group(0), out)
    out = re.sub(r"<\s*br\s*/?\s*>\n?|</\s*(?:p|div|h[1-6])\s*>\n?", m.line, out, flags=re.I)
    out = re.sub(r"\s*<\s*li(?:\s[^<>]*)?>\s*", m.line + ("- " if m.bullet is None else m.bullet), out,
                 flags=re.I)
    for tags, mark in (("b|strong", m.bold), ("i|em", m.italic), ("s|strike|del", m.strike)):
        out = re.sub(rf"<\s*({tags})(?:\s[^<>]*)?>(.*?)<\s*/\s*\1\s*>", lambda t, k=mark: _wrap(k, t.group(2)), out,
                     flags=re.I | re.S)
    out = _TAG.sub("", out)
    if not exact:
        out = re.sub(r"^[ \t]*(?:```|~~~)[\w+#.-]*[ \t]*\n?", "", out, flags=re.M)
        out = re.sub(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$", lambda t: _wrap(m.bold, re.sub(r"\*\*|__", "", t.group(1))), out,
                     flags=re.M)
        out = re.sub(r"\*\*(?=\S)([^\n]+?)(?<=\S)\*\*|(?<!\w)__(?=\S)([^\n]+?)(?<=\S)__(?!\w)",
                     lambda t: _wrap(m.bold, t.group(1) or t.group(2)), out)
        out = re.sub(r"~~(?=\S)([^\n]+?)(?<=\S)~~", lambda t: _wrap(m.strike, t.group(1)), out)
        out = re.sub(r"`([^`\n]+)`", r"\1", out)
        if not m.bold:
            out = re.sub(r"(?<![\w*])\*(?=[^\s*])([^\n*]+?)(?<=[^\s*])\*(?![\w*])", r"\1", out)
        if not m.italic:
            out = re.sub(r"(?<!\w)_(?=[^\s_])([^\n_]+?)(?<=[^\s_])_(?!\w)", r"\1", out)
        out = re.sub(r"^([ \t]*)[-*+•][ \t]+(?=\S)", lambda t: t.group(1) + m.bullet, out,
                     flags=re.M) if m.bullet is not None else out
    out = _html.unescape(out)
    while has_tags(out):            # written escaped twice: still never shown
        out = _TAG.sub("", _ESCAPED_TAG.sub(lambda t: f"<{t.group(1)}>", out))
    out = re.sub(r"\x02(\d+)\x03", lambda t: links[int(t.group(1))], out)
    out = re.sub(r"\x02(\d+)\x03", lambda t: links[int(t.group(1))], out)
    # A tag that broke a line at either end adds none there; the message's own ends stay as written.
    out = out if text.startswith("\n") else out.lstrip("\n")
    return out if text.endswith("\n") else out.rstrip("\n")


# -- the form of a response --------------------------------------------------------------------------------------

def form(ch: Optional[Channel]) -> str:
    """What the writer of a response on this channel is told of its form, for its system prompt."""
    ch = ch or EMAIL
    marks = f" Formatting on it is {(ch.markup or PLAIN).said}."
    if ch.has_subject:
        return (f"FORM OF THE RESPONSE: this is {ch.reply}. It has a subject (Re: and the original's subject), a "
                f"greeting, the reply, and the sign-off \"{ch.signoff}\" with {_OWNER_FIRST} on the line under it.{marks}")
    return (f"FORM OF THE RESPONSE: this is {ch.reply}. It is short, the way a chat message is written: no subject "
            "(subject is \"\"), no cc (cc is []), no greeting, no sign-off and no name at the end." + marks)


def markup_line(mode: Any) -> str:
    """What a run is told of the formatting of the chat its request was asked in. The send path converts either way."""
    ch = get(mode)
    if ch is None or ch.markup is None:
        return ""
    return f"Formatting on {ch.word}: {ch.markup.said}."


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
