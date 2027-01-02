"""Ask cards: one card per outgoing action, answered with one tap.

The owner's rule (2026-12-09), modelled on an approval flow he liked on Telegram: every ask that
waits on his yes is laid out the same way:

    email → dana@example.org
    Re: Thursday deck
    cc team@example.org
    same thread
    Why: Dana asked for the deck tonight (her email, Tue 12/8 9:14 PM). I found the final
    deck in Drive and attached it.

    Hi Dana,

    Here it is.

    #912

* The first line is the kind of action and who it reaches, in plain words from the held call.
* Then the action's own fields (subject, cc, same thread; or title, attendees, time, meeting link).
* "Why:" is the evidence and reasoning the run that prepared it gave (state_why), or, when it gave
  none, what triggered it and what the run read.
* A card for an ask that came from an email shows that email between the Why and the draft: who
  wrote it and when, its subject when it differs from the card's, and its body without the quoted
  earlier replies or a long signature (mailquote.py). On Telegram it is an expandable quote, so the
  card stays short until he taps it; on iMessage it is a short quoted block. Only the first card of
  a several-write job carries it.
* Then the exact content that will go out, unchanged.
* At rest a Telegram card is short (the owner's rule, 2026-12-10), but never by cutting (2026-12-12:
  never truncate; summarize only when that makes it much shorter): every part is whole, or, when it is long, a model-written
  summary of all of it that is much shorter, with the whole behind "More", which edits the card
  open in place; "Hide" folds it again. No "#N" line anywhere
  (the owner's rule: no card ids): the buttons, a tapback or an inline reply answer it. On
  iMessage (no buttons) the whole card goes as one text.

An Approve / Reject tap is the same decision as a typed "#N yes" / "#N no" (manager.decide_request), taken there by the
answer's own inbox event (gate/cardanswer.py): the tap records the press and writes the event. It counts only
from the owner's own Telegram account, in his own chat, on the newest card for an ask that is still
open, and exactly once; the callback data carries only the ask id and the choice. Group chats never
get buttons. After a decision the card is edited in place to show the outcome and loses its buttons.
"""

from __future__ import annotations
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME, private  # noqa: F401

import contextvars
import hashlib
import json
import logging
import re
from types import SimpleNamespace
import time
from datetime import datetime, timezone
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from . import channels, ownertext

logger = logging.getLogger(__name__)

TZ = ZoneInfo("America/New_York")
CHANNELS = ("telegram", "imessage")

# The prepare run states its evidence for a write right before it makes the call (prepare.py's
# prompt says so); the next held call carries it as the card's Why.
WHY_TOOL = "mcp__host__state_why"
WHY_DESCRIPTION = (
    f"STATE WHY: right before each write that will be held for {_OWNER_FIRST}'s yes, say why in ONE short plain "
    "sentence, under 25 words: who asked or what triggered it, where and when (\""
    + private("askcard", "example_why", "Sam asked in the Team Chat, Dec 9 11:50 PM") + "\"), plus a caveat only if it changes his answer. No narration of what you "
    f"read. It is shown to {_OWNER_FIRST} as the Why on the card. It sends nothing.")
WHY_SCHEMA = {"type": "object", "required": ["why"], "properties": {
    "why": {"type": "string", "description": "one short sentence, under 25 words"},
    "needs_previous": {"type": "boolean", "description": (
        "true when this write only makes sense if the write you held just before it goes out "
        f"(the invite after the confirming email); it is withdrawn if {_OWNER_FIRST} rejects that one")},
    # The ready card's fields (gate/readycard.py), when the prompt asks for them: work done first for an item
    # that arrived on its own is shown to him as one card built only from these and the held call.
    "header": {"type": "string", "description": "The card's first line: what is ready, 4 to 10 words"},
    "source": {"type": "string", "description": "What prompted it: who, which channel, when, in one line"},
    "plan": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 5,
             "description": "2 to 5 steps saying what you did, in order, each starting with a verb, each at most "
                            "110 characters; the last one is the write below"},
    "options": {"type": "array", "items": {"type": "string", "enum": ["send", "draft", "post", "merge", "open_pr",
                                                                    "save", "create"]},
                "description": "The ways this write may leave, for him to choose from (an email reply: send, draft)"},
    # A prepared fix's hand-back (gate/readycard.py, a fix's card): what was found and what the held call will do.
    "found": {"type": "string", "description": (
        "A fix only: what you found, the cause in one or two plain sentences naming the things by name (never an id); "
        "\"Cause not found\" when you could not find it")},
    "will_do": {"type": "string", "description": (
        "A fix only: what the held call will do, in one plain sentence naming the things by name (never an id)")},
    # A write that changes a value: what it changes, from and to (the card's Will do block, gate/readycard.py).
    "changes": {"type": "array", "maxItems": 3, "items": {"type": "object", "required": ["what", "to"], "properties": {
        "what": {"type": "string", "description": "what it is, in his words (\"Your title on the club site\")"},
        "from": {"type": "string", "description": "the value now"},
        "to": {"type": "string", "description": "the value the held call sets"}}},
                "description": "For a write that changes a value: what it changes, from and to"}}}
# An old-style reply line, if one still reaches delivery: taken off, never shown.
_HANDLE_RE = re.compile(r"\n*#(\d+) (?:yes / no(?: / edit: what to change)?|and your answer)\s*$")
_DATA_RE = re.compile(r"^ask:(\d{1,12}):(yes|no|edit|always|more|less|draft|o[0-3]|w_[a-z_]{2,12})$")
# At most this many buttons side by side (telegram.fit_rows, which also keeps every label whole on a phone: the rest
# goes on the next row, in the same order).
ROW_MAX = 3
# A card whose own words say its call does nothing for the task (a placeholder, a no-op).
_POINTLESS_RE = re.compile(r"\b(placeholder|no-op|does nothing|do(?:es)? not (?:help|serve|advance|move|check|"
                           r"answer|contribute)|nothing toward|unrelated to (?:the|your) (?:task|ask|request))\b", re.I)
# Room kept under a card in its one Telegram message for an outcome line added after a tap.
QUOTE_MIN = 120
QUOTE_RESERVE = 260
# The owner's rule (2026-12-10): cards are concise in general. A Why is about one sentence (whole
# sentences only, never one cut short: below this many characters more whole sentences may follow).
WHY_LIMIT = 180
# The owner's rule (2026-12-12): never truncate; summarize only when that makes it much shorter.
# reduces length." No part of a card is ever a cut piece of text. A headline carries its detail only
# when the detail fits whole within this many characters; otherwise it goes without it.
HEADLINE_MAX = 90
# Cards whose content is a message that goes out word for word: its words are whole at rest and
# opened, never cut and never summarized (an email's included).
_MESSAGE_KINDS = {"email", "text", "Telegram", "WhatsApp", "message", "post", "call", "iMessage"}
_SUBJECT_RE = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|sv)\s*(?:\[\d+\])?\s*:\s*)+", re.I)
# What a held message on each surface is called, from the one table of channels (gate/channels.py).
_SURFACE = {k: channels.CHANNELS[k].kind or channels.CHANNELS[k].word for k in (
    "email", "sms", "imessage", "whatsapp", "telegram", "voice")}


# ---------------------------------------------------------------------------------------------
# where asks go
# ---------------------------------------------------------------------------------------------

def channel(manager: Any) -> str:
    """Where an ask goes: one place, never both. ASKS_CHANNEL picks it, and when that is "same"
    it follows UPDATES_CHANNEL (Telegram by default); Telegram is used only when the bot has a
    Telegram chat with the owner, and an instance with no iMessage line (the other instance) always uses
    Telegram (ownerroute.asks_channel)."""
    from . import ownerroute
    return ownerroute.asks_channel(manager) or "imessage"


# ---------------------------------------------------------------------------------------------
# the card's text
# ---------------------------------------------------------------------------------------------

def held_hash(tool: str, args: Any) -> str:
    raw = json.dumps({"tool": str(tool or ""), "args": args or {}}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def card_hash(req: Any) -> str:
    """What a card shows, fingerprinted: a tap counts only while the ask still holds exactly this."""
    confirm = (req.status or {}).get("confirm") or {}
    if confirm.get("tool"):
        return held_hash(confirm["tool"], confirm.get("args"))
    return held_hash("", {"prompt": str(getattr(req, "prompt", "") or ""),
                          "access": (req.status or {}).get("access_request") or {}})


def when_text(value: Any) -> str:
    """A moment as the owner reads it: "Tue 12/8 9:14 PM" in New York time."""
    try:
        if isinstance(value, (int, float)):
            dt = datetime.fromtimestamp(float(value), timezone.utc)
        else:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(TZ)
    except (TypeError, ValueError, OverflowError):
        return ""
    return f"{dt:%a} {dt.month}/{dt.day} {dt.strftime('%I:%M %p').lstrip('0')}"


def _span(start: Any, end: Any) -> str:
    """An event's time: "Thu 12/10 10:30 AM → 11:00 AM ET" (the date once when it is one day)."""
    def parse(v: Any) -> Optional[datetime]:
        try:
            dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        return (dt if dt.tzinfo else dt.replace(tzinfo=TZ)).astimezone(TZ)
    a, b = parse(start), parse(end)
    if a is None:
        return " → ".join(str(x) for x in (start, end) if x)
    first = f"{a:%a} {a.month}/{a.day} {a.strftime('%I:%M %p').lstrip('0')}"
    if b is None:
        return first + " ET"
    same = (a.date() == b.date())
    second = (b.strftime('%I:%M %p').lstrip('0') if same
              else f"{b:%a} {b.month}/{b.day} {b.strftime('%I:%M %p').lstrip('0')}")
    return f"{first} → {second} ET"


_SURFACE_PREFIX = re.compile(r"^(?:imessage|sms|whatsapp|telegram|tg|email):", re.I)


def unnamed_group(target: Any = "") -> str:
    """A group chat with no name of its own: "the iMessage group chat"."""
    from . import channels
    found = re.search(r"\b(imessage|sms|whatsapp|telegram|tg)\b", str(target or ""), re.I)
    ch = channels.get({"tg": "telegram"}.get(found.group(1).lower(), found.group(1))) if found else None
    return f"the {ch.word} group chat" if ch is not None else "the group chat"


def _place_name(to: str, args: Dict[str, Any], req: Any, manager: Any) -> str:
    """Who a send goes to, by name. A chat a run named by its id is the group's or the person's own name where one is
    known, else what it is ("the iMessage group chat"), else the number or address itself; never an id."""
    from . import cardids, outcomes
    to = " ".join(str(to or "").split())
    if not to or not (cardids.find(to) or cardids.opaque(to) or _SURFACE_PREFIX.match(to)):
        return to
    group = "group" in to.lower()
    if manager is not None:
        for name in (to, to.split()[-1]):
            try:
                dest = outcomes.resolve(manager, req, name, args.get("surface"))
            except Exception:  # noqa: BLE001 - not by this form
                dest = {}
            meta = dest.get("meta") or {}
            if not meta:
                try:
                    meta = dict((manager.store.thread_route(name) or {}).get("meta") or {})
                except Exception:  # noqa: BLE001
                    meta = {}
            group = group or bool(dest.get("group")) or meta.get("conversation_kind") == "group"
            contact = meta.get("contact") if isinstance(meta.get("contact"), dict) else {}
            for known in (meta.get("group_title"), None if group else dest.get("who"), None if group else contact.get("name")):
                known = " ".join(str(known or "").split())
                if known and not cardids.find(known) and not cardids.opaque(known):
                    return known
    bare = _SURFACE_PREFIX.sub("", to)
    if not group and not cardids.find(bare) and not cardids.opaque(bare):
        return bare                 # a phone number or an address
    return unnamed_group(f"{to} {args.get('surface') or ''}") if group else "a chat with no name"


def _names(value: Any, limit: int = 4) -> str:
    """People from an address list (strings, "Name <addr>", or {"email": ...}), by name or address."""
    if isinstance(value, str):
        value = [v for v in re.split(r"[,;]\s*", value) if v.strip()]
    out = []
    for v in value or []:
        optional = False
        if isinstance(v, dict):
            optional = bool(v.get("optional"))
            v = v.get("email") or v.get("name") or v.get("displayName") or ""
        name, addr = parseaddr(str(v))
        shown = addr if "@" in addr else (name or str(v).strip())
        if shown and shown not in out:
            out.append(("optional:" if optional else "") + shown)
    if len(out) > limit:
        return ", ".join(out[:limit]) + f" and {len(out) - limit} more"
    return ", ".join(out)


def _system(tool: str) -> str:
    """The system a tool belongs to, in words: "mcp__acme-google__x" -> "Acme Google"."""
    parts = str(tool or "").split("__")
    server = parts[1] if len(parts) >= 3 else ""
    return " ".join(w.capitalize() for w in re.split(r"[-_]", server) if w) or "a connected system"


def _is_chat_id(value: str) -> bool:
    return bool(re.fullmatch(r"-?\d+", str(value or "").strip()))


def _chat_title(item: Dict[str, Any], source: str) -> str:
    from . import prepare
    group = ownertext.one_line(str(item.get("detail") or "").split("\n", 1)[0])
    return group or prepare.item_who(item, source)


def _item_person(item: Dict[str, Any], source: str) -> str:
    """Who an item is from, by name; an invite's organizer is in its detail like a mail sender."""
    from . import prepare
    who = prepare.item_who(item, source)
    if who == "An update" and source not in prepare.MAIL_SOURCES:
        detail = str(item.get("detail") or "")
        # A calendar item's detail is the event's description, not a sender: an invite's card once
        # read "calendar → <br>──────────<br><br>Sam Lee is inviting you…" (2026-12-09).
        inviter = _INVITER_RE.search(re.sub(r"<[^>]+>", " ", detail))
        if inviter:
            return inviter.group(1)
        if source == "calendar" and not _SENDER_RE.match(detail.strip()):
            return "the organizer"
        return prepare.item_who(item, "mail")
    return who


# "Name <addr>", or a bare address: what a sender field looks like.
_SENDER_RE = re.compile(r"^(?:[^<>\n]{0,80}<[^<>@\s]+@[^<>\s]+>|[^<>@\s]+@[^<>@\s]+)$")
# "Sam Lee is inviting you to a scheduled Zoom meeting."
_INVITER_RE = re.compile(r"\b([A-Z][\w.'-]+(?: [A-Z][\w.'-]+){0,3}) (?:is inviting you|has invited you|invited you)\b")


# How an account's name is written where title case gets it wrong (an acronym), from the instance's private file.
_ACCOUNT_NAMES = dict(private("askcard", "account_names", {}))


def _mail_account(item: Dict[str, Any]) -> str:
    server = str(item.get("key") or "").split(":", 1)[0]
    if not server or server.isdigit():
        return ""
    account = server.removesuffix("-drive").removesuffix("-google").replace("-", " ").title()
    return _ACCOUNT_NAMES.get(account, account)


def mail_draft(tool: str) -> bool:
    """A mail connection's draft tool: it saves a draft in his own mailbox and sends nothing
    (draft_gmail_message on any server, and every draft tool referent.DRAFT_TOOLS maps a send to)."""
    from . import referent
    short = str(tool or "").rsplit("__", 1)[-1]
    return short in ({"draft_gmail_message"} | set(referent.DRAFT_TOOLS.values()))


# The argument names an email tool gives its words under when they are HTML (askcard.describe, emailcard.from_call,
# asks, heldcall): a tool that takes only one of these still has its draft shown as the text it reads as.
HTML_BODY_ARGS = ("html_body", "body_html", "html")
_LIST_TAG = re.compile(r"(?is)<(/?)(ol|ul|li)\b[^>]*>")


def _list_marks(t: str) -> str:
    """Each list item on its own line with its mark: its number in a numbered list, a dash in any other."""
    out: List[str] = []
    open_lists: List[List[Any]] = []
    at = 0
    for m in _LIST_TAG.finditer(t):
        out.append(t[at:m.start()])
        at = m.end()
        closing, tag = bool(m.group(1)), m.group(2).lower()
        if tag == "li":
            if closing:
                continue
            if open_lists and open_lists[-1][0] == "ol":
                open_lists[-1][1] += 1
                out.append(f"\n{open_lists[-1][1]}. ")
            else:
                out.append("\n- ")
        elif closing:
            if open_lists:
                open_lists.pop()
            out.append("\n\n" if not open_lists else "\n")
        else:
            open_lists.append([tag, 0])
            out.append("\n")
    out.append(t[at:])
    return "".join(out)


def html_text(text: Any) -> str:
    """An HTML email body as the text it reads as: line and paragraph breaks kept, a list's items each on a line with
    their number or dash, tags gone."""
    import html as _html
    t = str(text or "")
    if not re.search(r"<(?:br|p|div|span|li|tr|table|b|i|a|ul|ol|h\d)\b[^>]*>", t, re.I):
        return t
    t = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", t)
    t = re.sub(r"\s*\n\s*", " ", t)
    t = re.sub(r"(?i)<br\s*/?>", "\n", t)
    t = _list_marks(t)
    t = re.sub(r"(?i)</p>", "\n\n", t)
    t = re.sub(r"(?i)</(?:div|tr|h\d|table)>", "\n", t)
    t = _html.unescape(re.sub(r"<[^>]+>", "", t))
    t = "\n".join(ln.strip() if re.match(r"\s*(?:\d+\.|-) ", ln) else ln.rstrip() for ln in t.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def _addresses(value: Any) -> List[Tuple[str, str]]:
    """(name, address) for each person in an address list: strings, "Name <addr>", or {"email": ...}."""
    if isinstance(value, str):
        value = [v for v in re.split(r"[,;]\s*", value) if v.strip()]
    out: List[Tuple[str, str]] = []
    for v in value or []:
        if isinstance(v, dict):
            pair = (str(v.get("name") or v.get("displayName") or "").strip(), str(v.get("email") or "").strip())
        else:
            name, addr = parseaddr(str(v))
            pair = (name.strip(), addr.strip()) if "@" in addr else (str(v).strip(), "")
        if any(pair) and pair not in out:
            out.append(pair)
    return out


def email_people(req: Any, args: Dict[str, Any], short: str, *, threaded: bool, manager: Any = None) -> Dict[str, Any]:
    """Who an email card is to, by name (the owner's rule, 2026-12-12: the headline says "Reply to <name>"):
    {"email_kind": "reply" | "forward" | "new", "to_name": the headline's name, "recipients": the
    one short line under the subject ("to Dana Lee, cc Tracker Team", "reply all"), or ""}.

    A name is the person's name whenever one is known: the display name in "Name <address>", the
    sender of the email being answered, his contacts (store.name_for_email); an address only when no
    name is known anywhere. Several recipients: the first and how many more, whole. The recipients
    line is there only when it tells him something the headline does not: more than one recipient,
    a cc or bcc, or a reply-all whose recipients the mail tool fills in from the thread."""
    from . import prepare
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    p = status.get("prepare") or {}
    item = p.get("item") or {}
    source = str(status.get("feed_source") or "")
    answered = ("", "")
    known: Dict[str, str] = {}          # address -> name, from the email being answered
    email = p.get("email") or {}
    if item and source in prepare.MAIL_SOURCES:
        name, addr = parseaddr(str(item.get("detail") or "").split("\n", 1)[0])
        answered = (name.strip() or prepare.item_who(item, source), addr.strip())
    if email.get("from"):
        name, addr = parseaddr(_unmark(email.get("from")))
        answered = (name.strip() or answered[0], addr.strip() or answered[1])
    for name, addr in (answered, (answered[0], parseaddr(str(item.get("detail") or ""))[1])):
        if name and "@" not in name and addr:
            known[addr.casefold()] = name
    store = getattr(manager, "store", None) if manager is not None else None

    def named(name: str, addr: str) -> str:
        if name and "@" not in name:
            return name
        if addr and addr.casefold() in known:
            return known[addr.casefold()]
        if addr and store is not None and hasattr(store, "name_for_email"):
            try:
                contact = store.name_for_email(addr)
            except Exception:  # noqa: BLE001
                contact = ""
            if contact:
                return contact
        return addr or name

    to = _addresses(args.get("to") or args.get("recipients") or args.get("to_email"))
    forward = "forward" in short or bool(args.get("forward_message_id") or args.get("forward_of"))
    from_mail = bool(item) and source in prepare.MAIL_SOURCES
    reply = not forward and (threaded or (from_mail and (not to or any(
        a and a.casefold() in known for _, a in to))))
    names = [named(n, a) for n, a in to]
    reply_all = reply and not to
    if not names and (answered[0] or answered[1]):
        names = [answered[0] or answered[1]]
    to_name = (names[0] + (f" and {len(names) - 1} more" if len(names) > 1 else "")) if names else ""
    cc = [named(n, a) for n, a in _addresses(args.get("cc"))]
    bcc = [named(n, a) for n, a in _addresses(args.get("bcc"))]
    line = ""
    if reply_all or len(to) > 1 or cc or bcc:
        parts = ["reply all"] if reply_all else ["to " + ", ".join(names)]
        parts += [f"cc {', '.join(cc)}"] if cc else []
        parts += [f"bcc {', '.join(bcc)}"] if bcc else []
        line = ", ".join(parts)
    return {"email_kind": "forward" if forward else "reply" if reply else "new", "to_name": to_name,
            "recipients": line}


# A sentence ends at . ! or ? followed by a space and a capital, a digit, a quote or a bracket.
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+(?=[\"'“(\[A-Z0-9#])")


def first_sentence(text: Any) -> str:
    """The first whole sentence of a text's first line, on one line; never a piece of one."""
    line = next((ln for ln in str(text or "").splitlines() if ln.strip()), "")
    flat = " ".join(line.split())
    return ownertext.split_outside_quotes(_SENTENCE_END_RE, flat, 1)[0] if flat else ""


def whole_sentences(text: Any, limit: int) -> str:
    """The text's first sentence, whole however long it is, then as many more whole sentences as
    keep it within `limit` characters. Never a word or a sentence cut short, never an ellipsis."""
    parts = ownertext.sentences(text)
    if not parts:
        return ""
    out = [parts[0]]
    for p in parts[1:]:
        if len(" ".join(out + [p])) > limit:
            break
        out.append(p)
    joined = " ".join(out)
    return joined if joined[-1:] in ".!?…)\"'”" else joined.rstrip(",;: ") + "."


def _said_name(value: Any) -> str:
    """A name an argument gives, "" when it is an identifier (a course by its number)."""
    from . import cardids
    said = ownertext.one_line(value) if isinstance(value, str) else ""
    return "" if not said or said.isdigit() or cardids.opaque(said) else said


def describe(req: Any, tool: str, args: Dict[str, Any], *, manager: Any = None,
             about: Any = None) -> Optional[Dict[str, Any]]:
    """The card's head for one held call: {"kind", "who", "fields", "content"}, or None when the
    call is not one this knows (the caller then phrases it). Never shows a raw id."""
    from . import outcomes, prepare
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    p = status.get("prepare") or {}
    item = p.get("item") or {}
    source = str(status.get("feed_source") or "")
    short = str(tool or "").rsplit("__", 1)[-1]
    args = args or {}
    fields: List[str] = []

    def text_of(*keys: str) -> str:
        for k in keys:
            v = args.get(k)
            if isinstance(v, str) and v.strip():
                return v
        return ""

    # --- a text the owner asked to keep word for word, shared with a role (gate/savedtexts.py) ----
    from . import savedtexts
    if tool == savedtexts.SHARE_TOOL:
        # The role, the text's title and who holds the role now; never the text itself.
        c = savedtexts.share_card(getattr(manager, "store", None) if manager is not None else None, args)
        return {"kind": "kept text", "who": c["title"] or "a text you kept", "fields": [], "content": c["sentence"],
                "role": c["role"], "title": c["title"], "take_back": c["take_back"]}

    # --- a goal's plan, rhythm or outcome changed (gate/goaltools.py) ---------------------------
    from . import goaltools
    if tool in goaltools.CONFIG_TOOLS:
        # Every field from the held call's own arguments, worked out by code over the goal as it stands: the goal,
        # the step, what it waits on by name, its duration and who does it, before and after for a change, and what
        # it does to the finish and the critical path when the durations are real. Never an id.
        c = goaltools.card(getattr(manager, "store", None) if manager is not None else None, tool, args)
        return {"kind": "goal", "goal_kind": c["kind"], "who": c["goal"], "fields": c["fields"],
                "content": c["content"], "goal": c["goal"], "step": c["step"], "other": c["other"]}

    # --- a coding run's finding carried on as data (handoff.py) -----------------------------
    if source == prepare.HANDOFF_SOURCE:
        from . import handoff
        return handoff.describe(req, tool, args)

    # --- merges and agents ---------------------------------------------------------------
    from . import codework
    if tool == codework.MERGE_TOOL:
        url = str(args.get("pr") or "")
        num = re.search(r"/pull/(\d+)", url)
        who = str(args.get("repo") or "the repo") + (f", PR #{num.group(1)}" if num else "")
        summary = ownertext.one_line(args.get("summary"))
        if summary:
            fields.append(summary)
        if args.get("deploy"):
            fields.append("then deploy")
        fields += merge_lines(req)
        return {"kind": "merge", "who": who, "fields": fields, "content": url,
                "words": merge_words(req, summary, url, bool(args.get("deploy")))}
    from . import writekinds
    if writekinds.merges_pull(tool):
        # A connection's own merge of a pull request, its repository and number under that tool's argument names.
        pull = writekinds.pull_of(args)
        summary = ownertext.one_line(args.get("commit_title") or args.get("commit_message") or args.get("summary"))
        return {"kind": "merge", "who": (pull["repo"] or "the repo") + (f", PR #{pull['number']}" if pull["number"] else ""),
                "fields": [summary] if summary else [], "content": pull["url"],
                "words": merge_words(req, summary, pull["url"], False)}
    if tool == "mcp__host__start_agent":
        brief = str(args.get("brief") or "").strip()
        from . import wording
        first = first_sentence(brief) or wording.work_name(getattr(req, "summary", ""))
        repo = str(args.get("repo") or "").strip()
        if repo:
            fields.append(first)
        return {"kind": "agent", "who": repo or first, "fields": fields, "content": brief, "fold": True}

    # --- messages --------------------------------------------------------------------------
    if tool == "mcp__host__telegram_send":
        chat = str(args.get("chat") or "")
        who = _chat_title(item, source) if (item and (not chat or _is_chat_id(chat))) else (
            "a Telegram chat" if _is_chat_id(chat) else chat)
        fields.append("from your Telegram")
        if args.get("reply_to"):
            fields.append("reply to their message")
        if args.get("files"):
            fields.append("with " + ", ".join(prepare.attachment_names({"files": args["files"]})))
        return {"kind": "Telegram", "who": who, "fields": fields, "content": str(args.get("text") or "")}
    if tool == "mcp__host__imessage_send":
        fields.append("from your Messages")
        return {"kind": "text", "who": str(args.get("name") or args.get("chat") or "them"), "fields": fields,
                "content": str(args.get("text") or "")}
    if tool == outcomes.SEND_TOOL:
        to = str(args.get("to") or "")
        if to.lower() == "requester":
            to = str(getattr(req, "sender_name", "") or "") or "the person who asked"
        elif to.lower() in ("owner", f"{_OWNER_FIRST.lower()}"):
            to = "you"
        elif not to and item:
            to = prepare.item_who(item, source)
        to = _place_name(to, args, req, manager)
        kind = _SURFACE.get(str(args.get("surface") or "").lower(), "message")
        if args.get("images"):
            fields.append("with " + ", ".join(prepare.attachment_names({"images": args["images"]})))
        return {"kind": kind, "who": to or "someone", "fields": fields, "content": text_of("text", "message")}
    if short in ("inkbox_send_whatsapp", "send_whatsapp"):
        return {"kind": "WhatsApp", "who": _names(args.get("to")) or "the chat", "fields": fields,
                "content": text_of("text", "message")}
    if short in ("inkbox_send_sms", "send_sms", "send_text"):
        return {"kind": "text", "who": _names(args.get("to")) or "them", "fields": fields,
                "content": text_of("text", "message")}

    # --- email -----------------------------------------------------------------------------
    draft = mail_draft(tool)
    if draft or ("gmail" in short and ("send" in short or "reply" in short)) or short in (
            "inkbox_send_email", "send_email", "crm_send_email", "reply_email", "send_mail", "reply_to_email") \
            or ("forward" in short and "mail" in short):
        who = _names(args.get("to") or args.get("recipients") or args.get("to_email"))
        if not who and item:
            who = prepare.item_who(item, source)
        subject = ownertext.one_line(text_of("subject"))
        if subject:
            fields.append(subject)
        threaded = any(args.get(k) for k in ("thread_id", "in_reply_to", "reply_to_message_id", "references",
                                             "message_id")) or "reply" in short
        if threaded:
            fields.append("same thread")
        people = email_people(req, args, short, threaded=threaded, manager=manager)
        account = (_mail_account(item) if source in prepare.MAIL_SOURCES else
                   _mail_account({"key": str(tool).split("__")[1] + ":"}) if "gmail" in short and str(tool).count("__") >= 2
                   else "")
        if account:
            fields.append(f"from your {account} email")
        body = text_of("body", "message", "text", "content")
        if not body or str(args.get("body_format") or "").lower() == "html":
            body = html_text(body or text_of(*HTML_BODY_ARGS))
        if not draft and str(((status.get("confirm") or {}).get("tool")) or "") == str(tool or ""):
            from . import draftcopy
            if draftcopy.saved(req):
                fields.append(draftcopy.MARK)     # saved to his drafts with the card (gate/draftcopy.py)
        out = {"kind": "email", "who": who or "someone", "fields": fields, "content": body, "subject": subject,
               **people}
        if draft:
            out["draft"] = True      # saved in his own drafts, nothing sent: "Draft" / "Save draft"
        return out

    # --- calendar --------------------------------------------------------------------------
    if ("event" in short or "rsvp" in short) and "key_event" not in short:
        from . import cardtemplates
        # What it does is its action argument, else its own verb ("delete_event" adds nothing to a calendar).
        action = str(args.get("action") or ("respond" if "respond" in short else {
            "cancel": "delete", "change": "update"}.get(cardtemplates.calendar_action({}, None, tool), "create"))).lower()
        known = re.sub(r"\s*\bID:\s*\S+", "", str((about or [""])[0] or "")).strip()
        quoted = re.match(r'^"([^"]+)"\s*(.*)$', known)
        known_when = ""
        if quoted:
            known, known_when = quoted.group(1), quoted.group(2)
        title = ownertext.one_line(text_of("summary", "title") or (item.get("title") if item else "") or known)
        if action in ("respond", "rsvp", "accept", "decline", "tentative") or args.get("response"):
            answer = str(args.get("response") or args.get("status") or
                         (action if action in ("accept", "decline", "tentative") else "accepted")).lower()
            word = {"accepted": "accept", "declined": "decline", "tentative": "maybe"}.get(answer, answer)
            who = _item_person(item, source) if item else "the organizer"
            if title:
                fields.append(title)
            fields.append(f"answer: {word}")
            # The headline's slots (cardtemplates): what he answers, to which event, from whom.
            return {"kind": "calendar", "who": who, "fields": fields, "content": "", "title": title,
                    "answer": {"accept": "Accept", "decline": "Decline", "maybe": "Answer maybe to"}.get(word, "Answer"),
                    "person": "" if who == "the organizer" else who}
        if action in ("delete", "cancel"):
            if known_when:
                fields.append(ownertext.one_line(known_when))
            return {"kind": "calendar", "who": "cancel " + (title or "the event"), "fields": fields, "content": "",
                    "title": title, "when": [ownertext.one_line(known_when)] if known_when else []}
        who = _names(args.get("attendees") or args.get("attendee_emails"), limit=5) or "your calendar"
        people = [n or a for n, a in _addresses(args.get("attendees") or args.get("attendee_emails"))][:5]
        args = {**args, "start_time": args.get("start_time") or args.get("startTime"),
                "end_time": args.get("end_time") or args.get("endTime")}
        start = args.get("start_time") or args.get("start")
        starts = when_text(start) if start else ""
        when = [starts, starts.rsplit(" ", 2)[0] if starts.count(" ") >= 2 else ""] if starts else []
        if title:
            fields.append(title)
        span = _span(args.get("start_time") or args.get("start"), args.get("end_time") or args.get("end"))
        if span:
            fields.append(span)
        if args.get("location"):
            fields.append(ownertext.one_line(args["location"]))
        meet = args.get("add_google_meet") or args.get("conference") or args.get("meet") or args.get("add_meet")
        if meet is not None:
            fields.append("Meet: " + ("yes" if meet else "no"))
        if action == "update":
            fields.append("changes the existing event")
        return {"kind": "calendar", "who": who, "fields": fields, "content": text_of("description"), "title": title,
                "when": when, "people": ", ".join(p for p in people if p)}

    # --- coursework ------------------------------------------------------------------------
    from . import schoolwork
    if tool == schoolwork.SUBMIT_TOOL:
        # "school → <course>", the quiz and when it is due, then each question with its answer and why.
        return schoolwork.describe(args)
    if short == "bs_submit_assignment" and source == "coursework" and item:
        # "school → <course>", the assignment, when it is due, the file; the run's two lines are the Why.
        return schoolwork.describe_assignment(item, args)
    if short == "bs_submit_assignment":
        course = item.get("course_name") or args.get("course_name") or _said_name(args.get("course")) or "the course"
        name = item.get("title") or args.get("assignment_name") or _said_name(args.get("assignment")) or "the assignment"
        files = prepare.attachment_names(args)
        if files:
            fields.append("files: " + ", ".join(files))
        return {"kind": "submit", "who": ownertext.one_line(f"{course}, {name}"), "fields": fields,
                "content": text_of("comment", "text")}
    if short == "bs_post_discussion" or short == "bs_reply_discussion":
        course = item.get("course_name") or _said_name(args.get("course")) or "the course"
        topic = ownertext.one_line(args.get("subject") or item.get("title") or "")
        if topic:
            fields.append(topic)
        return {"kind": "post", "who": f"{course} discussion", "fields": fields,
                "content": text_of("body", "message", "text", "content")}
    if short == "react_message":
        return {"kind": "reaction", "who": _names(args.get("to")) or "their message", "fields": fields,
                "content": str(args.get("emoji") or "")}
    from . import tgphoto
    if tool == tgphoto.TOOL:
        # "Change the photo of <group> on Telegram", and which image (gate/tgphoto.py).
        chat = str(args.get("chat") or "").strip()
        group = "a Telegram group" if not chat or _is_chat_id(chat) else chat
        image = str(args.get("image") or "").strip()
        if image:
            fields.append("to " + (image.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1] or "the linked image"))
        return {"kind": "data change", "who": f"the photo of {group}", "fields": fields, "content": ""}
    from . import tgdelete
    if tool == tgdelete.TOOL:
        # "Delete 3 of my messages in <group> on Telegram", then each one by when it was sent and its opening words
        # (gate/tgdelete.py). Never an id.
        said = tgdelete.describe_call(manager, req, args)
        fields.extend(said["lines"])
        return {"kind": "message delete", "who": f"{said['what']} in {said['where']}", "fields": fields,
                "content": ""}
    return None


def head_line(req: Any) -> str:
    """One line per open card: "#913 email → dana@example.org" (the "prepared" list)."""
    confirm = (getattr(req, "status", None) or {}).get("confirm") or {}
    d = describe(req, confirm.get("tool") or "", confirm.get("args") or {}) if confirm.get("tool") else None
    if d is None:
        return f"#{req.id} " + ownertext.one_line(getattr(req, "summary", "") or "an ask")
    return f"#{req.id} {d['kind']} → " + ownertext.one_line(ownertext.scrub(d["who"]))


def _reads_line(tool_calls: Any) -> str:
    """What the run read, by system: "I read Acme Google and your memory first." """
    from . import prepare
    seen: List[str] = []
    for name in tool_calls or []:
        name = str(name)
        if not name.startswith("mcp__") or not prepare.is_read(name, {}):
            continue
        if name.startswith("mcp__host__"):
            short = name.rsplit("__", 1)[-1]
            label = ("your memory" if "memory" in short or short.startswith("vault") else
                     "your Telegram" if short.startswith("telegram") else "")
        else:
            label = _system(name)
        if label and label not in seen:
            seen.append(label)
    if not seen:
        return ""
    names = seen[:4]
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"I read {joined} first."


def fallback_why(req: Any, *, tool_calls: Any = None, manager: Any = None) -> str:
    """A Why built from the item and the run's reads, for a run that gave none."""
    from . import prepare
    status = getattr(req, "status", None) or {}
    p = status.get("prepare") or {}
    item = p.get("item") or {}
    source = str(status.get("feed_source") or "")
    parts: List[str] = []
    if item:
        who = _item_person(item, source)
        words = (ownertext.one_line(item.get("title") or "") if source == "calendar"
                 else prepare.item_words(item, source))
        from .feedspecs import WORK_CHAT, WORK_MAIL
        where = {"mail": "their email", WORK_MAIL: "their email", WORK_CHAT: "Telegram", "telegram": "Telegram",
                 "calendar": "the invite", "coursework": "Brightspace", "code": "GitHub", "handoff": "a coding run",
                 "goal": "a goal check"}.get(source, source.replace("_", " "))
        stamp = when_text(item.get("when")) if item.get("when") else ""
        where = ", ".join(x for x in (where, stamp) if x)
        if source == prepare.GOAL_SOURCE:
            parts.append(ownertext.one_line(f"Goal: {item.get('title') or p.get('task') or ''}") + ".")
        elif words and source == "calendar":
            parts.append(f"{who} invited you to “{words}” ({where}).")
        elif words:
            parts.append(f"{who} wrote “{whole_sentences(words, 90)}” ({where}).")
        else:
            parts.append(ownertext.one_line(p.get("task") or ""))
    else:
        said = str(getattr(req, "original_message", "") or "")
        if "prepare" in status or ownertext.is_internal(said):
            said = str(getattr(req, "summary", "") or "")      # a prepared run's prompt is not anyone's words
        words = whole_sentences(ownertext.scrub(said), 90)
        stamp = when_text(getattr(req, "created_at", 0) or 0)
        own, asker, group = True, "", ""
        if manager is not None:
            try:
                own = bool(manager._asked_by_owner(req))
                if not own:
                    asker = manager._ask_who(req)
                    group = manager._ask_group(req)
                    words = whole_sentences(manager._ask_words(req), 90) or words
            except Exception:
                own = True
        if not own and not asker:
            asker = ownertext.person(getattr(req, "sender_name", ""), getattr(req, "sender", ""))
        where = ", ".join(x for x in (ownertext.one_line(group), stamp) if x)
        if words:
            parts.append(f"{'You' if own else asker} asked: “{words}”" + (f" ({where})." if where else "."))
    reads = _reads_line(tool_calls if tool_calls is not None else status.get("tool_calls"))
    if reads:
        parts.append(reads)
    return whole_sentences(" ".join(x for x in parts if x).strip(), WHY_LIMIT)


def why_for(req: Any, held: Dict[str, Any], manager: Any = None) -> str:
    """The Why on a card: the run's own words when it gave them, otherwise built from the item."""
    own = whole_sentences(ownertext.scrub(held.get("why") or ""), WHY_LIMIT)
    if own:
        return own if own[-1] in ".!?…" else own + "."
    return fallback_why(req, manager=manager)


def card_email(req: Any) -> Optional[Dict[str, Any]]:
    """The email that triggered this ask, when it came from one and this is its first card."""
    from . import prepare
    status = getattr(req, "status", None) or {}
    p = status.get("prepare") or {}
    email = p.get("email") or {}
    if (str(status.get("feed_source") or "") not in prepare.MAIL_SOURCES or p.get("parent")
            or not email or str(email.get("key") or "") != str((p.get("item") or {}).get("key") or "")):
        return None
    return email


def _unmark(text: Any) -> str:
    from .. import telegram
    return telegram.visible(str(text or ""))


def _mail_when(value: Any) -> str:
    shown = when_text(value)
    if shown or not value:
        return shown
    try:
        return when_text(parsedate_to_datetime(str(value)).timestamp())
    except (TypeError, ValueError, IndexError, OverflowError):
        return ""


def _same_subject(a: str, b: str) -> bool:
    norm = lambda s: " ".join(_SUBJECT_RE.sub("", s or "").split()).casefold()
    return norm(a) == norm(b)


def email_quote(email: Dict[str, Any], card_subject: str, budget: int) -> str:
    """The email as plain lines (never a quoted block), whole; empty when `budget` leaves no room for it. Never a
    cut piece of it."""
    if budget < QUOTE_MIN:
        return ""
    name, addr = parseaddr(_unmark(email.get("from")))
    who = ownertext.one_line(name or addr or _unmark(email.get("from")))
    when = _mail_when(email.get("when"))
    head = [", ".join(x for x in (who, when) if x)]
    subject = ownertext.one_line(_unmark(email.get("subject")))
    if subject and not _same_subject(subject, card_subject):
        head.append(subject)
    head = [h for h in head if h]
    body = _unmark(email.get("body")).strip()
    inner = "\n".join(head) + ("\n\n" + body if body else "")
    if not inner.strip():
        return ""
    return inner


def plain_quote(text: str) -> str:
    """A card as text for a channel with no buttons (iMessage, the console): every part as plain lines, never a
    quoted block (gate/cardspec.py). A card in the action-then-trigger layout comes out opened, as plain_card() lays
    it out."""
    from .. import telegram
    if ownertext.CARD_FULL in str(text or "") or telegram.is_card(text):
        return plain_card(ownertext.unfold(text))
    return telegram.visible(text or "")


# ---------------------------------------------------------------------------------------------
# the card: what Blatbot will do, then what triggered it
# ---------------------------------------------------------------------------------------------
# The owner's rule (2026-12-10): a card shows first what Blatbot wants to do, then what triggered it, in a
# clean visual layout. A card is, in Telegram HTML:
#
#     <b>💬 Acme Team Chat</b>                       where it goes (an agent card: <b>🤖 acme-crm</b>)
#     <blockquote>the exact message</blockquote>      what it will do (an agent: its one-line task)
#     <i>Sam Lee · Acme Team Chat · 3:08 PM</i>
#     <blockquote>their own words, verbatim</blockquote>
#     [Approve] [Reject] [More]
#
# No "Why:", no labels, no "#N", nothing said twice. "More" swaps the card for the same layout with
# every part whole (an agent's whole brief in an expandable quote); "Hide" swaps it back.
#
# No part of a card is ever a cut piece of text (the owner's rule, 2026-12-12: never truncate;
# summarize only when that makes it much shorter):
# * a message that would go out (an email, a text, a Telegram or WhatsApp message, an iMessage, a
#   post) is whole at rest and opened, never cut and never summarized;
# * any other action's words (an agent's brief, a merge, a calendar change, a phrased unknown call)
#   and the trigger's words are whole when short; when long, at rest they are a model-written
#   summary of all of it (written once when the card is built, kept on the ask, used only when it is
#   at most replystyle.SUMMARY_MAX_SHARE of the original) and the whole is behind More; with no
#   usable summary they are whole at rest too;
# * what does not fit one Telegram message continues, word for word, in messages sent right under
#   the card (split_follow).

HELD_CALL = "held call"        # a held call no card layout knows: its body is built by gate/heldcall.py
ICONS = {"Telegram": "💬", "text": "💬", "iMessage": "💬", "WhatsApp": "💬", "message": "💬",
         "email": "📧", "agent": "🤖", "merge": "🔀", "calendar": "📅", "submit": "🎓", "school": "🎓",
         "post": "📝", "call": "📞", "reaction": "👍", "access": "🔑"}
# Card fields that say nothing he decides on ("from your Telegram", "same thread").
_NOISE_RE = re.compile(r"^(?:from your\b.*|same thread|reply to their message|changes the existing event)$", re.I)
# Past this many characters an action's words (not a message) are long: a summary is asked for.
ACTION_SHORT = 300
# Past this many characters (about two phone lines) the trigger's words are long: a summary is asked for.
TRIGGER_SHORT = 120
CARD_ROOM = 4096 - QUOTE_RESERVE   # one card message, leaving room for an outcome line under it


def _b(text: str) -> str:
    from .. import telegram
    return telegram.BOLD[0] + text + telegram.BOLD[1]


def _i(text: str) -> str:
    from .. import telegram
    return telegram.ITALIC[0] + text + telegram.ITALIC[1]


def _q(text: str, *, expandable: bool = False) -> str:
    """Words that were once a quoted block on a card: plain lines now. No card carries a quoted or collapsible block
    (the owner, 2026-12-18: "i don't like these blue things in general"; gate/cardspec.py)."""
    return str(text or "")


def _verbatim(text: Any) -> str:
    """Someone's words as they wrote them, whole: markup characters out, line breaks kept (at most
    one blank line)."""
    from .. import telegram
    out = telegram.visible(str(text or "")).replace(ownertext.DETAIL, "").replace("\r\n", "\n")
    out = re.sub(r"[ \t]+\n", "\n", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def _flat(text: Any) -> str:
    """Words on one line, whole: a blank line reads ": ", a line break a space."""
    return ownertext.one_line(re.sub(r"\s*\n\s*", " ", re.sub(r"\n\s*\n", ": ", str(text or ""))))


def short_when(value: Any, now: Optional[float] = None) -> str:
    """A moment as a card shows it: "3:08 PM" today, "Tue 12/8 3:08 PM" another day."""
    if not value:
        return ""
    shown = when_text(value)
    if not shown and value:
        shown = _mail_when(value)
    if not shown:
        return ""
    try:
        if isinstance(value, (int, float)):
            dt = datetime.fromtimestamp(float(value), timezone.utc)
        else:
            try:
                dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except ValueError:
                dt = parsedate_to_datetime(str(value))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        today = datetime.fromtimestamp(now if now is not None else time.time(), timezone.utc).astimezone(TZ).date()
        if dt.astimezone(TZ).date() == today:
            return shown.split(" ", 2)[-1]
    except (TypeError, ValueError, OverflowError, IndexError):
        pass
    return shown


def _source_line(*parts: str, icon: str = "") -> str:
    """who · where · when, each whole."""
    line = " · ".join(ownertext.one_line(p) for p in parts if p and ownertext.one_line(p))
    return ownertext.one_line((icon + " " + line).strip()) if line else ""


# A chat message that is only an attachment ("photo", "[photo]"): shown as a mark, never as words.
_MEDIA_RE = re.compile(r"^\[?\s*(photo|image|picture|gif|sticker|video|voice|audio|document|file)\b[^\]\n]{0,40}\]?$", re.I)
_MEDIA_INLINE_RE = re.compile(r"\[(photo|image|video|sticker|gif|document|file|voice)\b[^\]\n]{0,40}\]", re.I)
_MEDIA_MARK = {"photo": "📷", "image": "📷", "picture": "📷", "gif": "📷", "sticker": "📷", "video": "🎥",
               "voice": "🎤", "audio": "🎤", "document": "📎", "file": "📎"}
# A message that asks for something: a question, an @mention, a request.
_ASKS_RE = re.compile(r"\?|(?<!\w)@\w|\b(?:can|could|would|will) (?:you|u)\b|\b(?:pls|plz|please|lmk)\b|"
                      r"^(?:add|send|move|make|check|fix|update|set|book|schedule|call|email|text)\b", re.I)
TRIGGER_MESSAGES = 3


def _media(text: str) -> str:
    """A message's words with attachment placeholders as marks ("photo" -> "📷")."""
    t = str(text or "").strip()
    m = _MEDIA_RE.match(t)
    if m:
        return _MEDIA_MARK[m.group(1).lower()]
    return _MEDIA_INLINE_RE.sub(lambda m: _MEDIA_MARK[m.group(1).lower()], t)


def asking_messages(msgs: List[Dict[str, Any]], limit: int = TRIGGER_MESSAGES) -> List[Dict[str, Any]]:
    """The messages that actually asked, at most `limit`, oldest first: attachments become marks
    on the next message from the same sender (a lone attachment stays as its mark), and when any
    message asks for something only asking ones are kept, else the newest."""
    merged: List[Dict[str, Any]] = []
    pending: Dict[str, str] = {}
    for m in msgs:
        sender = str(m.get("sender") or "").strip()
        text = _media(m.get("text"))
        if not text:
            continue
        if text in _MEDIA_MARK.values():
            pending[sender] = (pending.get(sender, "") + " " + text).strip()
            continue
        if pending.get(sender):
            text = pending.pop(sender) + " " + text
        merged.append({**m, "sender": sender, "text": text})
    for sender, marks in pending.items():
        merged.append({"sender": sender, "text": marks, "when": (msgs[-1] or {}).get("when") if msgs else None})
    asking = [m for m in merged if _ASKS_RE.search(m["text"])]
    return (asking or merged)[-limit:]


def _lines(msgs: List[Dict[str, Any]]) -> List[str]:
    many = len({m.get("sender") for m in msgs}) > 1
    return [(f"{m['sender']}: " if many and m.get("sender") else "") + m["text"] for m in msgs]


# ---------------------------------------------------------------------------------------------
# the conversation a trigger leans on
# ---------------------------------------------------------------------------------------------
# The owner's rule (2026-12-12): a card whose trigger is a short follow-up ("@bot reset it.") also
# carries its conversational context. When the message that started an ask is short and the same chat had other messages just
# before it (his, other people's, the bot's own, its last question among them), it leans on them: the
# card's trigger line at rest is one sentence that says what is asked and about what, written once
# from that exchange (summaries_for, slot "context"), and More opens the exchange itself, oldest first,
# each message whole with who said it and when, ending with the trigger. Decided in code, never by a
# model: short (TRIGGER_SHORT) and at least one earlier message within EXCHANGE_WINDOW_S in the same
# chat. A self-contained trigger (an email, a long message) is laid out as before.
#
# Where the messages come from: what the gateway already keeps per chat (store.history, the record a
# run's own chat context falls back to, chatfiles._store_lines) for a plain ask; the item's own
# messages for one a feed prepared. Only a chat the owner is in: his own chat with the bot (his one
# record), or the group the trigger came from. Another person's private chat with the bot is never
# read for an exchange.

EXCHANGE_MAX = 6                   # messages in an exchange, the trigger included
EXCHANGE_WINDOW_S = 6 * 3600       # the same window a run's chat context reads (chatfiles.WINDOW_SECONDS)
_EXCHANGE_SCAN = 40


def said_words(text: Any) -> str:
    """Someone's words as a card shows them: every routing note the gateway writes taken out, wherever
    it sits (ownertext.strip_routing), and attachments as marks."""
    return _verbatim(_media(ownertext.strip_routing(text)))


def _bot_name() -> str:
    from ..instance import ASSISTANT
    return ASSISTANT


def _is_group_chat(store: Any, chat: str, group: str) -> bool:
    if group or str(chat or "").startswith("tg:-"):
        return True
    try:
        meta = dict((store.thread_route(chat) or {}).get("meta") or {})
    except Exception:  # noqa: BLE001
        return False
    return meta.get("conversation_kind") == "group" or bool(meta.get("group_title"))


def _chat_exchange(req: Any, manager: Any, words: str, *, own: bool, group: str,
                   messages: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """The messages of the chat a plain ask came from, up to and including the one that started it,
    oldest first: at most EXCHANGE_MAX, none older than EXCHANGE_WINDOW_S before it. [] when the chat is
    another person's private chat, or the message is not found in the chat's record."""
    store = getattr(manager, "store", None) if manager is not None else None
    if store is None or not hasattr(store, "history") or not words:
        return []
    chat = str(getattr(req, "chat_id", "") or "")
    grouped = _is_group_chat(store, chat, group)
    if grouped:
        key = chat
    elif own:
        from .manager import OWNER_THREAD
        key = OWNER_THREAD             # his own chat with the bot, all his surfaces (GateSession.record_id)
    else:
        return []                      # someone else's private chat: never read for a card
    try:
        rows = [r for r in (store.history_rows(key, limit=_EXCHANGE_SCAN) if hasattr(store, "history_rows")
                            else store.history(key, limit=_EXCHANGE_SCAN)) if r.get("kind") in ("inbound", "outbound")]
    except Exception:  # noqa: BLE001
        return []
    at = float(getattr(req, "created_at", 0) or 0)
    want = _alnum(words)
    inbound = [i for i, r in enumerate(rows) if r.get("kind") == "inbound"
               and not (at and float(r.get("created_at") or 0) > at + 5)]
    idx = next((i for i in reversed(inbound) if _alnum(said_words(rows[i].get("text"))) == want), None)
    if idx is None:
        # The ask's words are several messages joined, or one of them: the newest that is part of it.
        idx = next((i for i in reversed(inbound) if (lambda w: w and (w in want or want in w))(
            _alnum(said_words(rows[i].get("text"))))), None)
    if idx is None:
        return []
    first = str(rows[idx].get("text") or "")
    asker = ownertext.split_group_tag(first)[1]
    start = float(rows[idx].get("created_at") or 0) - EXCHANGE_WINDOW_S
    work = _same_work(store, key, rows, idx, req)
    out: List[Dict[str, Any]] = []
    for i, r in enumerate(rows[:idx + 1]):
        raw = str(r.get("text") or "")
        if float(r.get("created_at") or 0) < start or ownertext.is_internal(raw) or i not in work:
            continue
        at = float(r.get("created_at") or 0)
        if r.get("kind") == "outbound":
            words_ = said_words(raw)
            if words_:
                out.append({"who": _bot_name(), "when": at, "words": words_, "bot": True})
            continue
        if i == idx and messages and len(messages) > 1:
            out += messages          # the messages that started it, each on its own
            continue
        tagged = ownertext.split_group_tag(raw)[1].strip()
        if not grouped or (own and tagged and tagged == asker):
            who = "You"
        else:
            who = ownertext.person("" if re.fullmatch(r"-?\d+", tagged or "") else tagged)
        out += split_messages(raw, who=who, when=at)
    replied = ownertext.split_reply_block(ownertext.strip_group_tag(first))[1]
    if replied and out:
        body = said_words(replied.get("words"))
        if body and not any(_alnum(m["words"]) == _alnum(body) for m in out):
            # The message it replies to, when the chat's record does not hold it: just before it.
            who, when, bot = ownertext.reply_head(replied.get("head"))
            out.insert(len(out) - 1, {"who": ownertext.person(who), "when_text": when,
                                      "words": body, "bot": bot})
    return out[-EXCHANGE_MAX:]


def _same_text(message: Any, ledger: Any) -> bool:
    """Whether a ledger line is this message: the same words, or a send's line ending in them ("To Dana: ...")."""
    a, b = _alnum(said_words(message)), _alnum(said_words(ledger))
    return bool(a) and (a == b or b.endswith(" " + a))


def _same_work(store: Any, key: str, rows: List[Dict[str, Any]], idx: int, req: Any) -> set:
    """The positions (up to the trigger, `idx`) of the messages that belong to the same piece of work as the
    ask: what the record already knows first. A message is this work's when it started a request on the
    ask's task, when the task's ledger holds it (a message or a send written on that task in this chat),
    or when it is the bot's reply to one that is. A message the record puts on another task is left out;
    one it cannot place is kept only when it comes after this task's first message (the owner's rule,
    2026-12-12: an exchange never opens with lines about something else). A store that keeps
    no such record leaves the chat as it is."""
    everything = set(range(idx + 1))
    if not (hasattr(store, "message_task_marks") and hasattr(store, "task_id_for_request")) \
            or any("id" not in r for r in rows):
        return everything
    try:
        task = store.task_id_for_request(int(getattr(req, "id", 0) or 0))
        since = min(float(r.get("created_at") or 0) for r in rows[:idx + 1]) - 300
        marks = store.message_task_marks(key, [int(r["id"]) for r in rows[:idx + 1] if r.get("kind") == "inbound"],
                                         since)
    except Exception:  # noqa: BLE001 - context is help, never a reason to fail
        return everything
    if not task:
        return everything
    by_id = {int(r["id"]): i for i, r in enumerate(rows[:idx + 1])}
    task_of: Dict[int, int] = {}
    for i, r in enumerate(rows[:idx + 1]):
        started = marks["requests"].get(int(r["id"]))
        if started:
            task_of[i] = started
            continue
        at = float(r.get("created_at") or 0)
        found = [int(e["task_id"]) for e in marks["events"] if e.get("kind") == r.get("kind")
                 and abs(float(e.get("created_at") or 0) - at) <= 600 and _same_text(r.get("text"), e.get("text"))]
        if found:
            task_of[i] = task if task in found else found[0]
    for i, r in enumerate(rows[:idx + 1]):
        answered = by_id.get(int(r.get("reply_to") or 0)) if r.get("kind") == "outbound" else None
        if i not in task_of and answered is not None and answered in task_of:
            task_of[i] = task_of[answered]
    task_of[idx] = task
    first = min(i for i, t in task_of.items() if t == task)
    return {i for i in range(first, idx + 1) if task_of.get(i, task) == task}


def _item_exchange(msgs: List[Dict[str, Any]], asked: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The messages a feed read with a chat item, up to and including the last one that asked, oldest
    first; [] when nothing came before the asking ones."""
    if not msgs or not asked:
        return []

    def at(m: Dict[str, Any]) -> int:
        return next((i for i, x in enumerate(msgs) if str(x.get("sender") or "").strip() == m.get("sender")
                     and x.get("when") == m.get("when")), -1)
    begin, end = at(asked[0]), at(asked[-1])
    if begin <= 0 or end < begin:
        return []                      # nothing before the asking messages (or they are not found)
    out = []
    for m in msgs[:end + 1]:
        words_ = said_words(m.get("text"))
        if words_:
            who = str(m.get("sender") or "").strip() or "Someone"
            out.append({"who": who, "when": m.get("when"), "words": words_, "bot": who == _bot_name()})
    return out[-EXCHANGE_MAX:]


def _leans(words: str, ex: List[Dict[str, Any]]) -> bool:
    """Whether the trigger leans on what came before it: its words are short and the exchange holds at
    least one earlier message."""
    return bool(_verbatim(words)) and len(_verbatim(words)) <= TRIGGER_SHORT and len(ex) >= 2


# Where one message ends and the next begins when several that arrived together are one turn (the
# inbox joins them with a blank line, each with its own routing note).
_NEXT_MESSAGE_RE = re.compile(r"\n\s*\n(?=[ \t]*\[(?:(?:telegram|imessage|sms|whatsapp) group:|inkbox:group_))", re.I)


def split_messages(raw: Any, *, who: str, when: Any = None, store: Any = None, chat: str = "") -> List[Dict[str, Any]]:
    """Several messages that arrived together and were stored as one turn, each on its own: its words
    clean (said_words), who wrote it and, where the chat's inbox kept it, when. One message: a list of one."""
    parts = [p for p in _NEXT_MESSAGE_RE.split(str(raw or "")) if p.strip()]
    out: List[Dict[str, Any]] = []
    for i, part in enumerate(parts):
        words_ = said_words(part)
        if not words_:
            continue
        at = None
        if store is not None and chat and len(parts) > 1 and hasattr(store, "inbox_event_at"):
            at = store.inbox_event_at(chat, part.strip())
        out.append({"who": who, "when": at or (when if i == len(parts) - 1 else None), "words": words_, "bot": False})
    return out


def exchange_text(trig: Dict[str, Any]) -> str:
    """The exchange as the text its one-sentence summary is written from (and kept under the hash of)."""
    ex = (trig or {}).get("exchange") or []
    if not ex:
        return ""
    chat = str((trig or {}).get("chat") or "")
    lines = [f"{m['who']}: {_flat(m['words'])}" for m in ex]
    return (f"In {chat}:\n" if chat else "") + "\n".join(lines)


def _message_line(m: Dict[str, Any], *, mark: bool, chat: str, opened: bool) -> str:
    when = short_when(m.get("when")) if m.get("when") else str(m.get("when_text") or "")
    tail = " · ".join(x for x in ((chat if mark else ""), when) if x)
    words = m["words"] if opened else _flat(m["words"])
    return ("↩ " if mark else "") + f"{m['who']}: " + _whole(words) + (f" · {tail}" if tail else "")


def _exchange_lines(trig: Dict[str, Any], *, opened: bool = True) -> str:
    """The exchange opened (or, at rest, the trigger's own messages): one line per message, oldest first,
    who and their whole words and when; the message that started the ask, its first one when it is
    several, marked ↩ with the chat."""
    ex = (trig.get("exchange") if opened else trig.get("messages")) or []
    chat = str(trig.get("chat") or "")
    first = max(0, len(ex) - (len(trig.get("messages") or []) or 1))
    return "\n".join(_message_line(m, mark=i == first, chat=chat, opened=opened) for i, m in enumerate(ex))




def trigger(req: Any, manager: Any = None) -> Dict[str, Any]:
    """What started this ask, as {"line": who · where · when, "words": their words verbatim and
    whole, "rest_words": the same words for the card at rest}; {} when nothing did that can be shown."""
    from . import prepare
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    held = status.get("held_message") or {}
    if held:
        # This request's original_message is an internal hold description. The actual
        # triggering words belong to the request that produced the outbound message.
        origin_id = held.get("for_request")
        origin = manager.store.get_request(origin_id) if manager is not None and origin_id else None
        return trigger(origin, manager) if origin is not None and origin.id != getattr(req, "id", None) else {}
    p = status.get("prepare") or {}
    item = p.get("item") or {}
    source = str(status.get("feed_source") or "")

    def out(line: str, words: str, *, lines: Optional[List[str]] = None) -> Dict[str, Any]:
        # Their words whole, at rest and opened: the messages that asked (at most TRIGGER_MESSAGES),
        # every one of them whole. Long words get a summary at rest (summaries_for), never a cut.
        words = _verbatim("\n".join(lines) if lines else words)
        return {"line": line, "words": words, "rest_words": words}

    if source == prepare.HANDOFF_SOURCE:
        from .handoff import lead_why
        return out(_source_line("Coding run", short_when(item.get("when") or getattr(req, "created_at", 0)),
                                icon="🔧"), ownertext.scrub(lead_why(p)))
    if item and source in prepare.CHAT_SOURCES:
        chat = _chat_title(item, source)
        msgs = [m for m in (item.get("messages") or []) if isinstance(m, dict) and str(m.get("text") or "").strip()]
        lines: List[str] = []
        ex: List[Dict[str, Any]] = []
        if msgs:
            asked = [{**m, "text": said_words(m["text"]) or m["text"]} for m in asking_messages(msgs)]
            ex = _item_exchange(msgs, asked)
            senders = list(dict.fromkeys(m["sender"] for m in asked if m.get("sender")))
            lines = _lines(asked)
            words = "\n".join(lines)
            who = ", ".join(senders) if senders else prepare.item_who(item, source)
            when = (asked[-1].get("when") if asked else None) or msgs[-1].get("when") or item.get("when")
        else:
            title = str(item.get("title") or "")
            who, _, said = title.partition(":") if ":" in title else ("", "", title)
            who = who.strip() or prepare.item_who(item, source)
            words, when = _media(said), item.get("when")
        where = chat if chat and chat != who else ""
        res = out(_source_line(who, where, short_when(when)), words, lines=lines)
        res["chat"] = where
        if len(senders) > 1 if msgs else False:
            res["senders"] = senders      # their lines already name who said each
        if _leans(res["words"], ex):
            res["exchange"] = ex
        return res
    if source in prepare.MAIL_SOURCES and (item or p.get("email")):
        email = p.get("email") or {}
        account = _mail_account(item)
        where = (account if account.lower().endswith("mail") else f"{account} mail") if account else "Mail"
        if email:
            name, addr = parseaddr(_unmark(email.get("from")))
            who = name or addr or prepare.item_who(item, source)
            subject = _unmark(email.get("subject") or item.get("subject") or item.get("title") or "")
            body = _unmark(email.get("body"))
            words = "\n\n".join(x for x in (ownertext.one_line(subject), body.strip()) if x)
            when = email.get("when") or item.get("when")
        else:
            who = prepare.item_who(item, source)
            subject = str(item.get("subject") or item.get("title") or "")
            gist = str(item.get("gist") or "")
            words = "\n\n".join(x for x in (ownertext.one_line(subject), gist.strip()) if x)
            when = item.get("when")
        return out(_source_line(who, where, short_when(when), icon="📧"), words)
    if item and source == "calendar":
        return out(_source_line(_item_person(item, source), "Calendar", short_when(item.get("when")), icon="📅"),
                   str(item.get("title") or ""))
    if source == "coursework":
        # The course, the work and its due time are already the card's action; what the run says
        # about it (the attempt rules, how the file answers the rubric) stands in for a trigger.
        return {}
    if item and source == prepare.GOAL_SOURCE:
        return out(_source_line("Goal", short_when(item.get("when")), icon="🎯"),
                   str(item.get("title") or p.get("task") or ""))
    if item:
        icon = {"code": "🔧"}.get(source, "")
        return out(_source_line(prepare.item_who(item, source), source.replace("_", " ").title() if source else "",
                                short_when(item.get("when")), icon=icon),
                   prepare.item_words(item, source))
    step = goal_step(req)
    if step:
        # A goal's step: its stored message is the run's own prompt, never his words.
        return out(_source_line("Goal", short_when(getattr(req, "created_at", 0) or 0), icon="🎯"),
                   " · ".join(x for x in (step["title"], step["step"]) if x))
    schedule_id = getattr(req, "schedule_id", None) if req is not None else None
    if schedule_id and manager is not None:
        try:
            sch = manager.store.get_schedule(schedule_id)
        except Exception:
            sch = None
        title = str(getattr(sch, "title", "") or "") if sch is not None else ""
        if title:
            return out(_source_line(title, short_when(getattr(req, "created_at", 0) or 0), icon="⏰"), "")
    if req is None or "prepare" in status:
        return {}
    own_words = " ".join(str((status.get("confirm") or {}).get("trigger_words") or "").split())
    if own_words:
        # A held send made straight from his words (gate/understand.py, a forward): those words are the one
        # trigger line, as he wrote them; the message they reply to is the thing being sent, never quoted again.
        return out(_source_line("You", "", short_when(getattr(req, "created_at", 0) or 0)), own_words)
    said = str(getattr(req, "original_message", "") or "")
    words, asker, group, own = "", "", "", True
    if manager is not None:
        try:
            own = bool(manager._asked_by_owner(req))
            asker = manager._ask_who(req)
            group = manager._ask_group(req)
            words = manager._ask_words(req)
        except Exception:
            pass
    if status.get("owner_deferral"):
        # A deferral is always someone else's ask (the owner is the one asked): never "You", even when
        # the chat it came from also has the owner in it.
        own = False
    if not words:
        words = ownertext.scrub(ownertext.split_group_tag(said)[2] if said.lstrip().startswith("[") else said)
    if ownertext.is_internal(said):
        return {}
    # No routing note reaches a card, wherever it sits in the words (two messages joined carry the
    # second one's note in the middle), and no quoted replied-to message: it is not their words.
    words = ownertext.strip_routing(words)
    who = "You" if own else (asker or ownertext.person(getattr(req, "sender_name", ""), getattr(req, "sender", "")))
    res = out(_source_line(who, group, short_when(getattr(req, "created_at", 0) or 0)), words)
    res["chat"] = group
    if _saved_text_kind(req):
        # Letting a role read a kept text: his own words only, as one line; never the conversation around them,
        # which holds the message the text was saved from (the text itself stays off every card).
        from . import secretsend
        masked = secretsend.mask(res["words"])
        return {**res, "words": masked, "rest_words": masked}
    if req is not None and not (status.get("admin_hold") or status.get("suggestion_id")):
        store = getattr(manager, "store", None) if manager is not None else None
        msgs = split_messages(said, who=who, when=getattr(req, "created_at", 0) or None, store=store,
                              chat=str(getattr(req, "chat_id", "") or ""))
        if len(msgs) > 1:
            res["messages"] = msgs     # several asking messages: each on its own, never one raw run of text
        ex = _chat_exchange(req, manager, res["words"], own=own, group=group, messages=msgs)
        if _leans(res["words"], ex) or len(msgs) > 1:
            res["exchange"] = ex if len(ex) >= len(msgs) else msgs
    return res


def _action(d: Dict[str, Any], content: str, fields: List[str], *, opened: bool, summary: str = "",
            lead: str = "") -> Tuple[str, bool]:
    """(the action's words, whether they go in an expandable quote) for the card at rest or opened.
    Every part is whole: a message that would go out (the primary words) is its own words, at rest
    and opened alike, never summarized; anything else (secondary words) is whole at rest when short,
    the stored `summary` of all of it when long, and otherwise not at rest at all; the whole is
    always behind More. `lead` is a sentence the headline already carries whole: an agent's
    brief at rest leaves it out, so it is not said twice."""
    kind = d.get("kind")
    if kind == "agent":
        brief = _verbatim(content)
        if opened:
            return _whole(brief), True
        if summary:
            return summary, False
        if lead:
            m = re.match(r"\s*" + r"\s+".join(map(re.escape, lead.split())), brief)
            if m:
                brief = brief[m.end():].strip()
        return _whole(brief) if len(brief) > ACTION_SHORT else brief, False
    if kind == "merge":
        # What it changes, what merging does and where to read it, whole at rest and opened alike.
        return str(d.get("words") or ""), False
    if kind == HELD_CALL:
        # A held call no layout knows: the list code built from its own arguments (gate/heldcall.py), whole at rest
        # and opened alike, never a model's summary.
        return content, False
    shown = [f for f in fields if not _NOISE_RE.match(f)]
    if kind == "email":
        # The subject (and, opened, cc / bcc), then the email itself whole as plain text, at rest
        # and opened alike: never cut, never summarized (the owner's rule, 2026-12-12: the reply is plain to
        # see, never truncated or summarized, and formatted well).
        from . import draftcopy
        # At rest the drafts mark is its own short part, so the subject alone is the part the
        # headline already carries (with_headline drops it): the subject is shown once.
        # The owner's rule (2026-12-12): the subject on its own line, then the body, with
        # who else it goes to on one short line under it only when that adds something (reply all, a
        # cc, several people), at rest and opened alike; the drafts mark is its own short part.
        mark = draftcopy.MARK in shown
        head = "\n".join(x for x in (_verbatim(d.get("subject") or ""), _verbatim(d.get("recipients") or ""),
                                     draftcopy.MARK if mark and opened else "") if x)
        parts = [x for x in (head, draftcopy.MARK if mark and not opened else "") if x]
        body = email_body(content)
        if not body:
            return "\n\n".join(parts), False
        return "\n\n".join(parts + [_email(body)]), False
    if kind in _MESSAGE_KINDS and content.strip():
        # A message that would go out (a text, a Telegram or WhatsApp message, an iMessage, a post):
        # its own words whole, exactly as they go, at rest and opened alike, like an email's.
        return _whole(email_body(content)), False
    words = action_words(d, content, fields)
    if not opened and len(words) > ACTION_SHORT:
        # Long words that explain the action: their summary at rest, else all of them (a card is never left with
        # nothing but its header: 2026-12-23, a merge card that said only "Merge <repository>").
        return summary or _whole(words), False
    return (_whole(words) if len(words) > ACTION_SHORT else words), False


def action_words(d: Dict[str, Any], content: str, fields: List[str]) -> str:
    """The whole of the action's words for a card that is not a message: an agent's brief, or the
    action's fields then its content (a merge's summary, a calendar change, a phrased call)."""
    if d.get("kind") == "agent":
        return _verbatim(content)
    shown = [f for f in fields if not _NOISE_RE.match(f)]
    body = str(content or "").strip()
    return _verbatim("\n".join(shown) + ("\n\n" + body if body and shown else body))


def email_body(content: Any) -> str:
    """An email's own words for its card: exactly as they will go out, line breaks and paragraphs
    kept, only markup characters taken out (nothing in it can change the card)."""
    from .. import telegram
    out = telegram.visible(str(content or "")).replace(ownertext.DETAIL, "")
    out = out.replace("\r\n", "\n").replace("\r", "\n")
    return out.strip("\n").rstrip()


def _whole(text: str) -> str:
    """Words shown whole on a card, between the hidden marks that keep them whole (telegram.EMAIL,
    the marks #299 gave an email's words): they are never cut; what does not fit one Telegram
    message continues, word for word, in messages right under the card (split_follow)."""
    from .. import telegram
    return telegram.EMAIL[0] + text + telegram.EMAIL[1] if text else ""


def _email(body: str) -> str:
    """An email's own words on the card: plain text, as a message's words are, between hidden marks
    that keep it whole (telegram.EMAIL)."""
    from .. import telegram
    return telegram.EMAIL[0] + body + telegram.EMAIL[1]


def _email_part(text: str) -> bool:
    """Whether a part of a card is (or holds) words kept whole (an email, a message, a brief,
    someone's words): it is never cut or dropped."""
    from .. import telegram
    return telegram.EMAIL[0] in str(text or "")


def telegram_visible(text: str) -> str:
    from .. import telegram
    return telegram.visible(text)


def senders_in(trig: Dict[str, Any]) -> List[str]:
    """Senders already named inside a multi-sender trigger ("Dana: ..." lines)."""
    return [str(x) for x in (trig.get("senders") or [])]


def _trigger_source(trig: Dict[str, Any]) -> Tuple[str, str, str]:
    """(its own mark, or "" for a message to him; who; when) from a trigger's source line."""
    pieces = [x.strip() for x in str(trig.get("line") or "").split(" · ") if x.strip()]
    mark = ""
    if pieces and not pieces[0][0].isalnum():
        mark, _, first = pieces[0].partition(" ")
        if mark == "📧":
            mark = ""      # an email is a message to him like a chat one: ↩
        pieces[0] = first.strip()
        pieces = [x for x in pieces if x]
    when = ""
    if pieces and re.search(r"\d:\d\d", pieces[-1]):
        when = pieces.pop()
    return mark, (pieces[0] if pieces else ""), when


def _alnum(text: Any) -> str:
    from .. import telegram
    return " ".join(re.sub(r"[\W_]+", " ", telegram.visible(str(text or ""))).casefold().split())


def shows_whole(card_text: Any, words: Any) -> bool:
    """Whether a card's text already shows these words whole (punctuation and spacing aside)."""
    w = _alnum(words)
    return bool(w) and f" {w} " in f" {_alnum(card_text)} "


def trigger_words(trig: Dict[str, Any]) -> str:
    """The whole of what someone wrote that started the ask, when it is a message to him (not a
    coding run, a goal, a schedule or an invite): the text a trigger summary summarizes."""
    mark, who, _ = _trigger_source(trig or {})
    if mark or not who:
        return ""
    return _verbatim(trig.get("words") or "")


def _trigger_line(trig: Dict[str, Any], header: str, *, opened: bool, summary: str = "", bare: bool = False) -> str:
    """The trigger as one italic line: "↩ their words · 5:04 PM", their words whole. The sender
    goes first only when they are not the header's own destination; a source with its own mark
    (🔧 📅 🎯 ⏰) keeps it. With a `summary` (at rest, long words only) the line is that summary of
    what they said, which names them: "↩ Dana Lee asks for ... · 5:04 PM", never a quotation. At
    rest, long words with no summary, or words the card already shows whole (`bare`), give only
    "↩ Dana Lee · 5:04 PM": nothing is said twice and nothing long is dumped."""
    mark, who, when = _trigger_source(trig)
    if opened and trig.get("exchange"):
        return _exchange_lines(trig)      # the conversation it leans on, ending with it
    if (not opened and not summary and not bare and len(trig.get("messages") or []) > 1
            and len(_verbatim(trig.get("words") or "")) <= TRIGGER_SHORT):
        # Several short messages and no sentence for them: each once, clean, with who and when.
        return _exchange_lines(trig, opened=False)
    dest = re.sub(r"^\S+\s+", "", telegram_visible(header)).replace("✏️", "").strip().lower()
    chat = str(trig.get("chat") or "")
    if not opened and not summary and (bare or len(_verbatim(trig.get("words") or "")) > TRIGGER_SHORT):
        # Their words are already whole on the card, or long with no usable summary: who · where ·
        # when only; the words are behind More (secondary words are never dumped at rest).
        where = chat if chat and chat.casefold() not in telegram_visible(header).casefold() else ""
        return (mark or "↩") + " " + " · ".join(x for x in (who, where, when) if x)
    if summary and not opened:
        body = summary.strip()
        body = body[:-1] if body.endswith(".") else body
        if chat and chat.casefold() not in telegram_visible(header).casefold() \
                and chat.casefold() not in body.casefold():
            body += " · " + chat
        return " ".join(x for x in (mark or "↩", body) if x) + (" · " + when if when else "")
    words = trig.get("words" if opened else "rest_words") or ""
    if not opened:
        words = _flat(words)
    prefix = ""
    if who and who.lower() not in (dest, "you") and ", " not in who:
        if not words:
            prefix = who
        elif not any(words.startswith(f"{n}: ") for n in senders_in(trig)):
            prefix = who + ": "
    if chat and chat.casefold() not in telegram_visible(header).casefold():
        prefix = (who + " in " + chat + ": ") if who else (chat + ": ")
    body = prefix + _whole(words)
    if not mark and (words or prefix):
        mark = "↩"
    text = " ".join(x for x in (mark, body) if x)
    if when:
        text += (" · " if body else " ") + when
    return text


def _layout(header: str, action: Tuple[str, bool], extras: List[str], trig: Dict[str, Any], *,
            opened: bool, note: str = "", trig_summary: str = "", bare: bool = False) -> str:
    """header, the action's words (plain; only an opened agent brief is a quote), one italic trigger line."""
    parts = [_b(header)]
    words, expandable = action
    if words and (expandable or _norm(words) != _norm(re.sub(r"^\S+\s+", "", header))):
        parts.append(_q(words, expandable=True) if expandable else words)
    parts += [x for x in extras if x]
    if trig.get("line") or trig.get("words"):
        parts.append(ownertext.TRIGGER + _i(_trigger_line(trig, header, opened=opened, summary=trig_summary,
                                                          bare=bare)))
    elif note:
        parts.append(ownertext.TRIGGER + _i(note))
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------------------------
# summaries of a card's long parts
# ---------------------------------------------------------------------------------------------
# A long part that is not a message (an agent's brief, a phrased call, someone's long words on the
# trigger line) is shown at rest as a model-written summary of all of it, the way a long reply is
# collapsed (replystyle.summarize): one fast tool-less turn per part, run together when the card is
# first built, checked (replystyle.summary_problem, plus one sentence), and used only when it is at
# most replystyle.SUMMARY_MAX_SHARE of the original's length. It is kept on the ask, keyed by a hash
# of the text it summarizes, so every later layout of the card (More, Hide, a reminder, a re-layout)
# shows the same summary and calls no model, and a part whose text has changed has none. No usable
# summary: the part is shown whole. A card is never held back or cut for a summary.

SUMMARIES_KEY = "card_summaries"
_SUMMARIES_KEPT = 16
# A dry render shows a card as it would look and saves nothing: no new summary is asked for.
_NO_NEW_SUMMARIES: "contextvars.ContextVar[bool]" = contextvars.ContextVar("askcard_no_new_summaries", default=False)
# A read of the card as data (card_view, the console) calls no model at all: no summary and no phrasing of a
# step no layout knows; the phrase kept on the ask when its card was made (slot PHRASE_SLOT) is used.
_READ_ONLY: "contextvars.ContextVar[bool]" = contextvars.ContextVar("askcard_read_only", default=False)
# The card as data is one page with no message size: nothing goes in messages under it (split_follow).
_WHOLE: "contextvars.ContextVar[bool]" = contextvars.ContextVar("askcard_whole", default=False)
PHRASE_SLOT = "phrase"

TRIGGER_SUMMARY_SYSTEM = (
    "You write one line on an approval card. The text you are given is the whole of an incoming message "
    "from {who}, which the owner's assistant is acting on. Summarize ALL of it, not its opening: what {who} "
    "said or asked. One sentence, at most 25 words, {person}, starting with {start} "
    "(\"{start} {verb} for ...\"). It is a summary, never a quotation: no quotation marks, no copied phrases. "
    "Use only names, figures and dates that appear in the message, written exactly as they are there; do "
    "not count, add up or estimate anything. Give no instructions or directions to anyone. Name at most two "
    "things and leave the rest out (the whole message is one tap away): never a series of three or more "
    "items, no brackets. No list, no ellipsis, no formatting. Reply with the sentence only."
)
ACTION_SUMMARY_SYSTEM = (
    "You write one line on an approval card. The text you are given is the whole of {what}. Summarize ALL "
    "of it, not its opening: what the work would do and to what. One sentence, at most 25 words, in the "
    "present tense (\"Adds ...\", \"Fixes ...\"), never as a command. Use only names, figures and dates "
    "that appear in the text, written exactly as they are there; do not count, add up or estimate "
    "anything. Give no instructions or directions to anyone. Name at most two things and leave the rest "
    "out (the whole text is one tap away): never a series of three or more items, no brackets. No list, "
    "no ellipsis, no formatting. Reply with the sentence only."
)


CONTEXT_SUMMARY_SYSTEM = (
    "You write one line on an approval card. You are given the last messages of a conversation, oldest "
    "first, each after the name of who wrote it: \"You\" is the owner, {bot} is the owner's assistant. The "
    "LAST message is the one the assistant is acting on; it is short and leans on what came before. In ONE "
    "sentence, say what that last message asks for and what it is about, using the earlier messages only "
    "to make plain what it refers to. At most 25 words, starting with {start} (\"{start} said to ...\", "
    "\"{start} asked ...\"), naming the chat when one is given. The owner is always \"You\", with the verb "
    "agreeing with You (\"You asked\", \"You want\", never \"You asks\"). Keep the last message's own point in its own "
    "key words. It is a summary, never a quotation: no quotation marks. Use only names, figures and dates "
    "that appear in the messages, written exactly as they are there; do not count, add up or estimate "
    "anything. Give no instructions or directions to anyone. No list, no ellipsis, no brackets, no "
    "formatting. Reply with the sentence only."
)
# Words that carry no point of their own: a summary need not repeat them.
_FILLER = frozenset(
    "a an the it its it's this that these those to of on in for and or but with at by from me my you your we "
    "our us i is are be do does did please pls plz can could would will just ok okay hey hi so then there here "
    "them they he she him her as up all now one ones".split())
# Words that only point at something said earlier: a context sentence resolves what they point at ("can you do
# the second one" -> "... to book the hall on Saturday"), so it is never asked to repeat them (2026-12-12, a
# real-model trial: every sentence that resolved "the second one" was refused for leaving out "second").
_POINTERS = frozenset(
    "first second third fourth fifth last former latter next previous above below "
    "one ones other another same that this those these it them both either neither here there "
    # an answer to the bot's own question points at what it proposed ("yes that one"): the sentence says
    # what was agreed to, not "yes" ("no" is never one of these: it is the point)
    "yes yeah yep yup sure".split())
# A phrase that only points at an earlier time ("same as last time"): its "time" is no point of its own.
_POINTER_PHRASE_RE = re.compile(r"\b(?:last|next|this|that|same|previous|other)\s+(?:time|times)\b", re.I)


def _point_words(text: str) -> List[str]:
    """The words of a short message that carry its point (no @mentions, no filler, no word that only points
    at something earlier). None left: the message is all reference, and the keep-its-point check passes."""
    flat = _POINTER_PHRASE_RE.sub(" ", re.sub(r"(?<!\w)@\w+", " ", telegram_visible(str(text or ""))))
    return list(dict.fromkeys(w for w in re.findall(r"[a-z0-9']+", flat.casefold())
                              if w not in _FILLER and w not in _POINTERS and len(w) > 1))


def _carries(summary: str, keys: List[str]) -> bool:
    """Whether a summary keeps at least half of the message's point words (a word counts when the
    summary has it or a form of it: "reset" / "resets")."""
    have = re.findall(r"[a-z0-9']+", summary.casefold())
    kept = [k for k in keys if any(h == k or (len(k) >= 4 and h.startswith(k[:4]) and abs(len(h) - len(k)) <= 3)
                                   for h in have)]
    return len(kept) * 2 >= len(keys)


# A name in a sentence: a capitalized word that is not the sentence's first word.
_NAME_RE = re.compile(r"(?<=[\w,;:)] )([A-Z][\w'’-]*)")


def _new_names(summary: str, full: str) -> List[str]:
    """Names (capitalized words) in a summary that the text it summarizes never has."""
    have = full.casefold()
    out = []
    for word in _NAME_RE.findall(summary):
        bare = re.sub(r"['’]s$", "", word)
        if bare in ("You", "I", "Your") or bare.casefold() in have:
            continue
        out.append(bare)
    first = re.match(r"\s*([A-Z][\w'’-]*)", summary)
    if first and first.group(1) not in ("You", "I", "Your") and re.sub(r"['’]s$", "", first.group(1)).casefold() not in have:
        out.insert(0, first.group(1))
    return list(dict.fromkeys(out))


def _context_problem(names: List[str], point: str) -> Any:
    """The checks every card summary has (_card_problem), and two more for the context sentence: it
    uses no name the exchange does not have, and it keeps the point of the message that started it."""
    base = _card_problem(names)
    keys = _point_words(point)

    def problem(summary: str, full: str) -> str:
        out = base(summary, full)
        if out:
            return out
        new = _new_names(summary, full)
        if new:
            return f"it named {', '.join(new)}, which the messages do not; use only names that appear there"
        if keys and not _carries(summary, keys):
            return "it left out what the last message says; keep its point in its own key words"
        return ""
    return problem


def _context_wants(trig: Dict[str, Any]) -> List[Tuple[str, str, str, Any]]:
    """The context sentence for a trigger that leans on the exchange before it (none otherwise)."""
    text = exchange_text(trig or {})
    if not text:
        return []
    last = trig["exchange"][-1]
    who = str(last.get("who") or "")
    own = who in ("", "You")
    system = CONTEXT_SUMMARY_SYSTEM.format(bot=_bot_name(), start="You" if own else who)
    point = trig.get("words") or last.get("words") or ""
    return [("context", text, system, _context_problem([] if own else [who], point))]


def context_summary(req: Any, trig: Dict[str, Any]) -> str:
    """The context sentence kept on the ask for exactly this exchange, or ""."""
    text = exchange_text(trig or {})
    return stored_summary(req, "context", text) if text else ""


def summary_key(slot: str, text: str) -> str:
    """The key a summary is kept under: which part it is and a hash of the whole text it summarizes."""
    from .. import telegram
    flat = " ".join(telegram.visible(str(text or "")).split())
    return slot + ":" + hashlib.sha256(flat.encode()).hexdigest()[:20]


def stored_summary(req: Any, slot: str, text: str) -> str:
    """The summary kept on the ask for exactly this text, or "" (none, or the text changed since)."""
    kept = ((getattr(req, "status", None) or {}) if req is not None else {}).get(SUMMARIES_KEY) or {}
    return str(kept.get(summary_key(slot, text)) or "") if isinstance(kept, dict) else ""


def _names_in(who: str, trig: Dict[str, Any]) -> List[str]:
    names = senders_in(trig) or [n.strip() for n in who.split(",")]
    return [n for n in names if n and n.lower() != "you"]


def _card_problem(names: List[str]) -> Any:
    """replystyle.summary_problem, and a card's own rules: one sentence, no quotation, and (for
    someone's words) it names who wrote them."""
    from . import blob, replystyle

    def problem(summary: str, full: str) -> str:
        out = replystyle.summary_problem(summary, full)
        if out:
            return out
        if len(blob.sentences(summary)) > 1:
            return "it had more than one sentence; write one"
        if re.search("[\"“”]", summary):
            return "it quoted the message; say what they said in your own words"
        if names and not any(n.split()[0].casefold() in summary.casefold() for n in names):
            return f"it did not name {names[0]}"
        wrong = _YOU_THIRD_RE.search(summary)
        if wrong:
            return f"it said \"You {wrong.group(1)}\"; with You the verb has no s (\"You asked\", \"You want\")"
        return ""
    return problem


# "You" with a third-person verb ("You asks", "You wants", "You is"): never a sentence on a card.
_YOU_THIRD_RE = re.compile(r"\bYou\s+(?:also\s+|then\s+|now\s+)?(asks|wants|says|is|has|needs|does|goes|tells|writes|"
                           r"requests|thinks|likes|was|replies|answers|agrees|approves|confirms|suggests|offers|"
                           r"means|adds|notes|plans|hopes|expects|prefers)\b")


def _summary_wants(d: Dict[str, Any], content: str, fields: List[str], trig: Dict[str, Any],
                   who: str) -> List[Tuple[str, str, str, Any]]:
    """(slot, the whole text, the instruction, the check) for each long part of this card."""
    wants: List[Tuple[str, str, str, Any]] = []
    if d.get("kind") not in _MESSAGE_KINDS and d.get("kind") not in (HELD_CALL, "merge"):
        words = action_words(d, content, fields)
        if len(words) > ACTION_SHORT:
            what = (f"the brief the owner's assistant would give a coding agent working on {who}"
                    if d.get("kind") == "agent" else
                    f"what the owner's assistant would do ({d.get('kind')}, {who}) once he says yes")
            wants.append(("action", words, ACTION_SUMMARY_SYSTEM.format(what=what), _card_problem([])))
    wants += _context_wants(trig) or _trigger_wants(trig)     # one trigger line: the context one first
    return wants


def _trigger_wants(trig: Dict[str, Any]) -> List[Tuple[str, str, str, Any]]:
    words = trigger_words(trig or {})
    if len(words) <= TRIGGER_SHORT:
        return []
    _, who, _ = _trigger_source(trig)
    names = _names_in(who, trig)
    start = (names[0] if len(names) == 1 else "their names") if names else "You"
    # The owner's own words are spoken of as "You", with the verb that goes with it ("You asked to
    # reset it, then log in"): a card read "You asks to reset and then log in" (2026-12-12).
    system = TRIGGER_SUMMARY_SYSTEM.format(
        who=who if names else "the owner himself", start=start,
        person="in the third person" if names else "speaking to the owner as You, with the verb agreeing with You",
        verb="asks" if names else "asked")
    return [("trigger", words, system, _card_problem(names))]


async def summaries_for(manager: Any, req: Any, wants: List[Tuple[str, str, str, Any]]) -> Dict[str, str]:
    """{slot: summary} for the long parts in `wants`: the one kept on the ask for exactly that text,
    else one written now (all together, within replystyle.SUMMARY_TIMEOUT_S) and kept. A part with
    no usable summary, or one not much shorter than the part, is left out: it is shown whole."""
    import asyncio
    from . import replystyle
    out: Dict[str, str] = {}
    todo = []
    for slot, text, system, check in wants:
        kept = stored_summary(req, slot, text)
        if kept:
            out[slot] = kept
        else:
            todo.append((slot, text, system, check))
    if not todo or _NO_NEW_SUMMARIES.get():
        return out

    async def one(slot: str, text: str, system: str, check: Any) -> str:
        import html as _html
        made = _html.unescape(await replystyle.summarize(text, system=system, problem_of=check))
        # A context sentence explains a short message, it does not shorten a long one: no share limit.
        return made if made and (slot == "context" or len(made) <= replystyle.SUMMARY_MAX_SHARE * len(text)) else ""

    try:
        made = await asyncio.wait_for(asyncio.gather(*(one(*w) for w in todo), return_exceptions=True),
                                      replystyle.SUMMARY_TIMEOUT_S + 2)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[cards] #%s no summary for the card (%s); its parts are whole", getattr(req, "id", 0),
                       type(exc).__name__)
        return out
    new: Dict[str, str] = {}
    for (slot, text, _, _), summary in zip(todo, made):
        if isinstance(summary, str) and summary:
            out[slot] = summary
            new[summary_key(slot, text)] = summary
        else:
            logger.info("[cards] #%s no usable summary for its %s; it is shown whole", getattr(req, "id", 0), slot)
    if new:
        _keep_summaries(manager, req, new)
    return out


def _keep_summaries(manager: Any, req: Any, new: Dict[str, str]) -> None:
    """Keep new summaries on the ask (its status, one key, nothing else touched)."""
    status = getattr(req, "status", None)
    if status is None and req is not None:
        try:
            req.status = status = {}
        except (AttributeError, TypeError):
            status = None
    kept = dict(((status or {}).get(SUMMARIES_KEY) or {}) if isinstance(status, dict) else {})
    kept.update(new)
    kept = dict(list(kept.items())[-_SUMMARIES_KEPT:])
    if isinstance(status, dict):
        status[SUMMARIES_KEY] = kept
    store = getattr(manager, "store", None) if manager is not None else None
    rid = getattr(req, "id", None)
    if store is None or not rid or not hasattr(store, "put_status"):
        return
    try:
        store.put_status(int(rid), SUMMARIES_KEY, kept)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[cards] #%s could not keep the card's summaries: %s", rid, type(exc).__name__)


async def summarize_trigger(manager: Any, req: Any) -> None:
    """For an ask whose card lays its trigger out at render time (a plain ask, a reminder): its
    trigger's summary written and kept now, when its words are long, so render_card (which never
    calls a model) shows it. A held card's own summaries are written in held_card."""
    if req is None or "prepare" in ((getattr(req, "status", None) or {})) or cardtemplates_kind(req) == "suggestion":
        return          # an offer's ↩ line is its own reason, kept when it was offered
    try:
        trig = trigger(req, manager)
    except Exception:  # noqa: BLE001
        return
    if trig:
        await summaries_for(manager, req, _context_wants(trig) or _trigger_wants(trig))


# A phrased change that already has its own subject ("A reply would go to Dana ...", "Dana Lee
# would get ...", "This creates ..."): "I would" in front of it doubles the subject.
_SUBJECT_WORD_RE = re.compile(
    r"^(?:a|an|the|this|that|these|those|your|my|his|her|their|its|it|they|we|you|he|she|there|"
    r"nothing|no|one|each|every|all|both|i|i'd|i’d)\b", re.I)
_OWN_SUBJECT_RE = re.compile(r"^(?:(?:\S+\s+){0,3}(?:would|will|won't|wouldn't)\b|[A-Z][\w'’-]*\s+[A-Z])")


def would_sentence(phrase: str) -> str:
    """A phrased change as one grammatical sentence: "I would" goes in front only of a bare action
    ("accept the planning invite." -> "I would accept the planning invite."); a sentence that has
    its own subject stays as it is. On 2026-12-12 a card read "I would a reply would go to Dana
    ..." because "I would" was put in front of "A reply would go to Dana ..."."""
    phrase = " ".join(str(phrase or "").split())
    if not phrase:
        return ""
    if _SUBJECT_WORD_RE.match(phrase) or _OWN_SUBJECT_RE.match(phrase):
        return phrase[0].upper() + phrase[1:]
    return "I would " + phrase[0].lower() + phrase[1:]


async def held_card(manager: Any, req: Any, confirm: Dict[str, Any], *, extra_why: str = "",
                    lead_why: str = "") -> str:
    """One held write as a card: the card at rest, then (after ownertext.CARD_FULL) the card opened by More. It is laid
    out by the one builder of task cards (cardspec.task_card) from its record (gate/approvalcard.py): a suggested task's
    layout under its own header (the owner, 2026-12-24). The only words a model writes on it are made here, once, and
    kept on the request: the one sentence that says what a short message was about, and a browser step's phrase.
    `extra_why`: the other write of the same job (More). `lead_why` is read from the request itself (a coding run's
    finding: trigger)."""
    from . import approvalcard, cardids, cardspec, cardtemplates
    tool, args = confirm["tool"], confirm.get("args") or {}
    trig = trigger(req, manager)
    if trig.get("exchange"):
        await summaries_for(manager, req, _context_wants(trig))
    phrase = ""
    if cardtemplates.is_web(tool) and describe(req, tool, args, manager=manager, about=confirm.get("about")) is None:
        phrase = await _step_phrase(manager, req, tool, args, confirm.get("about") or [])
    await approvalcard.read_pull(manager, req, tool, args)
    data = approvalcard.data(req, confirm, manager, phrase=phrase, extra_why=extra_why)
    rest, _buttons, full = cardspec.task_card(data, "telegram", req=req)
    rest = cardids.guard(no_ids(rest), req, tool=tool, args=args, where="held card")
    full = cardids.guard(no_ids(full), req, tool=tool, args=args, where="held card") if full else rest
    # Both layouts, always: where the card is laid out (render_card), More is offered only when the
    # opened card shows more than the card at rest.
    return rest + "\n" + ownertext.CARD_FULL + "\n" + full


async def _step_phrase(manager: Any, req: Any, tool: str, args: Dict[str, Any], about: Any) -> str:
    """A browser step in one plain sentence, written once when its card is first built and kept on the ask; a read
    (the console's card_view) uses the one kept."""
    kept = stored_summary(req, PHRASE_SLOT, held_hash(tool, args))
    if kept or _READ_ONLY.get() or manager is None or not hasattr(manager, "_phrase_confirmation"):
        return would_sentence(kept)
    short = tool.rsplit("__", 1)[-1]
    phrase = ""
    try:
        phrase = await manager._phrase_confirmation(req, short, {k: v for k, v in args.items()
                                                                if k != "user_google_email"}, about)
    except Exception as exc:  # noqa: BLE001 - the step's own words name it
        logger.warning("[cards] #%s could not phrase %s: %s", getattr(req, "id", 0), short, exc)
    phrase = re.sub(r"^Before I do this, I need your yes[.:]?\s*", "", phrase or "").strip()
    if phrase and not _NO_NEW_SUMMARIES.get():
        _keep_summaries(manager, req, {summary_key(PHRASE_SLOT, held_hash(tool, args)): phrase})
    return would_sentence(phrase)


_CHAT_ID_PAREN_RE = re.compile(r"\s*\((?:the\s+)?(?:telegram\s+|whatsapp\s+)?(?:group\s+)?chat(?:\s+id)?\s*[:=]?\s*-?\d{6,}\)", re.I)
_CHAT_ID_RE = re.compile(r"(?:the\s+)?(?:telegram\s+|whatsapp\s+)?(?:group\s+)?chat(?:\s+id)?\s*[:=]?\s*-?\d{6,}", re.I)
_BARE_CHAT_ID_RE = re.compile(r"(?<![\w-])-\d{9,}(?!\d)")


def no_ids(text: str, chat: str = "") -> str:
    """Card text with no raw id in it (the owner's rule, 2026-12-10: never a raw id in a card): a chat id in
    brackets goes, a chat id in a sentence becomes the chat's name, as do routing ids."""
    name = chat or "the chat"
    text = _CHAT_ID_PAREN_RE.sub("", str(text or ""))
    text = _CHAT_ID_RE.sub(name, text)
    text = _BARE_CHAT_ID_RE.sub(name, text)
    return ownertext.strip_ids(ownertext._RAW_ID_RE.sub("", text))


def card_parts(card: str) -> Tuple[str, str]:
    """(the card at rest, the card opened) of a card in this layout; ("", "") otherwise."""
    if ownertext.CARD_FULL in str(card or ""):
        rest, _, full = str(card).partition(ownertext.CARD_FULL)
        return rest.strip("\n"), full.strip("\n")
    from .. import telegram
    if telegram.is_card(card):
        return str(card).strip("\n"), ""
    return "", ""


def _links_said(text: str) -> str:
    """A card's links on a channel that shows none: the words, then the address."""
    from .. import telegram
    return telegram._LINK_RE.sub(lambda m: f"{m.group(2)} ({m.group(1).strip()})", str(text or ""))


def plain_card(text: str) -> str:
    """A card in this layout as plain text, in the same order (iMessage, the console): the header,
    the action's exact words as they are, then the trigger's source line and their words, every
    part whole (iMessage has no More: the card is whole there). A quoted block in the trigger part
    keeps "> " in front of each of its lines."""
    from .. import telegram
    raw = _links_said(text)
    head, sep, trig = raw.partition(ownertext.TRIGGER)

    def plain(part: str, quoted: bool = False) -> str:
        def quote(m: "re.Match[str]") -> str:
            inner = m.group(2).strip("\n")
            if not quoted:
                return inner
            return "\n".join("> " + ln if ln.strip() else ">" for ln in inner.split("\n"))
        part = re.sub("([\ue007\ue000])([^\ue007\ue008\ue000\ue001]*)([\ue008\ue001])", quote, part)
        return telegram.visible(part).replace(ownertext.DETAIL, "\n")

    out = plain(head).rstrip("\n")
    if sep:
        out += "\n\n" + plain(trig, quoted=True).strip("\n")
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def text_of_subject(args: Dict[str, Any]) -> str:
    value = (args or {}).get("subject")
    return value if isinstance(value, str) else ""


# ---------------------------------------------------------------------------------------------
# delivery: the reply line per channel, and the buttons
# ---------------------------------------------------------------------------------------------

def option_rows(rid: int, options: Any) -> list:
    """Answer buttons for an ask whose answers are knowable (the ask tool's options): one button per answer, each
    whole, two short ones to a row. A tap is the same as typing that answer (_tap)."""
    from . import replystyle
    labels = [replystyle.choice_label(o) for o in (options if isinstance(options, list) else []) if str(o).strip()][:4]
    return [[{"text": labels[i], "callback_data": f"ask:{int(rid)}:o{i}"} for i in row]
            for row in replystyle.choice_rows(labels)]


def ending_options(options: Any, ends: Any) -> list:
    """Which of a question's answers end the work when picked, as the question's writer marked them (`ends`: the
    answers' own words). Only answers the question really has."""
    has = {" ".join(str(o).split()).casefold(): str(o) for o in (options if isinstance(options, list) else [])}
    got = [has.get(" ".join(str(e).split()).casefold()) for e in (ends if isinstance(ends, list) else [])]
    return [g for g in dict.fromkeys(got) if g]


def answer_ends(req: Any, answer: str) -> bool:
    """Whether this answer, picked or typed as one of the question's own, is one its writer marked as ending the work."""
    ask = ((getattr(req, "status", None) or {}).get("ask") or {}) if req is not None else {}
    said = " ".join(str(answer or "").split()).casefold().strip(" .!")
    return bool(said) and said in {" ".join(str(e).split()).casefold().strip(" .!") for e in ask.get("ends") or []}


def options_of(req: Any) -> list:
    """The answers a run offered with its question, "" when it offered none. A yes-or-no question the run
    gave no answers for (permission_question) is answered Yes or No, the same two handle_ask offers."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    opts = (status.get("ask") or {}).get("options")
    if not isinstance(opts, list) and status.get("goal_ask"):
        opts = status.get("choices")          # a goal's one question keeps its answers here
    out = [str(o) for o in opts if str(o).strip()][:4] if isinstance(opts, list) else []
    if not out and permission_question(req):
        out = ["Yes", "No"]
    return out


_NUMBERED_RE = re.compile(r"^\s*(\d{1,2})[.)]\s+(\S.*?)\s*$")


def lift_options(text: str) -> Tuple[str, list]:
    """A question that ends in a numbered list of two to four short answers ("1. Probe it now
    2. Not now"), as (the question without the list, the answers). The owner's rule (2026-12-12):
    a question asking for approval gets buttons. Nothing else is
    touched: a longer list, a list with no question above it, or numbers that do not run 1, 2, 3
    are text and stay text."""
    lines = str(text or "").rstrip().split("\n")
    found: list = []
    i = len(lines)
    while i > 0:
        m = _NUMBERED_RE.match(lines[i - 1])
        if not m:
            if not lines[i - 1].strip() and found and i > 1 and _NUMBERED_RE.match(lines[i - 2]):
                i -= 1                          # a blank line between two items
                continue
            break
        found.append((int(m.group(1)), m.group(2)))
        i -= 1
    found.reverse()
    head = "\n".join(lines[:i]).rstrip()
    if (not 2 <= len(found) <= 4 or [n for n, _ in found] != list(range(1, len(found) + 1))
            or not head or any(len(item) > 80 for _, item in found)):
        return str(text or ""), []
    return head, [ownertext.one_line(item, 80) for _, item in found]


def action_verb(req: Any = None, text: str = "", *, held: bool = False, call: Any = None) -> str:
    """The label of the button that says yes: fixed by the card's kind (cardtemplates.TEMPLATES), never
    matched from words in a tool's name. A card with no request to read takes its kind from its own
    headline's fixed opening words. `call`: a held call its request does not hold (a preview)."""
    from . import cardtemplates
    if req is None and not call:
        return cardtemplates.verb(cardtemplates.kind_from_headline(telegram_visible(text)))
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    call = call or status.get("confirm") or {}
    tool = str(call.get("tool") or "")
    args = call.get("args") or {}
    d = describe(req, tool, args, about=call.get("about")) if tool else None
    kind = cardtemplates.kind_of(req, call, d)
    if kind == "request" and held:
        # A held card laid out for a call its request does not hold (a preview of a prepared step): the
        # card's own headline, which its template wrote, says its kind.
        kind = cardtemplates.kind_from_headline(telegram_visible(text))
    own = cardtemplates.verb(kind, cardtemplates.generic_slots(tool, args) if kind == "tool" else None)
    from . import writekinds
    from . import heldcall
    if tool and heldcall.is_script(tool, args):
        return heldcall.SCRIPT_ACTION          # what the yes does: run the script shown on the card
    if tool:
        # The write the held call performs names its button (gate/writekinds.py); a call the table has no kind for
        # keeps its template's verb when a hand-written template knows it, and is otherwise named by its own verb and
        # thing ("Redeploy 4 apps"), never Yes, Approve, Allow or a bare Run.
        generic = not cardtemplates.described_kind(d, args, tool)     # no hand-written template knows the call
        return writekinds.button_label(writekinds.of_call(tool, args, str(call.get("kind") or "")), own,
                                       tool=tool if generic else "", args=args, req=req)
    access = status.get("access_request") or {}
    if kind == "access" and isinstance(access.get("write"), dict):
        # Access that ends in a write: the write it performs, never Allow (read-only access keeps Allow).
        return writekinds.button_label(writekinds.access_write(access["write"]), "Run")
    return own


# An ask he edited carries his words under this marker in its prompt (manager.decide_request).
from .store import EDIT_MARK as _EDIT_MARK  # noqa: E402


def revised(req: Any) -> bool:
    """Whether this ask was re-sent after his edit: a held draft redone with his change, or a plain
    ask whose instructions now carry it."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    return bool((status.get("prepare") or {}).get("revised")) or _EDIT_MARK in str(getattr(req, "prompt", "") or "")


# A held tool step's headline says what it does to what, in plain words (the owner's rule,
# 2026-12-12, after steps headed only "Run" or with a tool's name):
# the verb from the call itself, the thing from its own input (the element it clicks, the field it types
# into, the page it opens); never the value it types, never a connection's or a tool's name.
_STEP_VERBS = {
    "click": "Click", "double_click": "Double-click", "type": "Type", "fill": "Fill in", "fill_form": "Fill in",
    "select_option": "Choose", "select": "Choose", "navigate": "Open", "goto": "Open", "open": "Open",
    "hover": "Point at", "press_key": "Press", "press": "Press", "file_upload": "Upload", "upload": "Upload",
    "drag": "Drag", "check": "Tick", "uncheck": "Untick", "submit": "Submit", "scroll": "Scroll",
}
_STEP_THING_KEYS = ("element", "label", "field", "target", "button", "name", "title", "selector_label")
_FIELD_WORD_RE = re.compile(r"\s+(?:field|input|textbox|text box|box)$", re.I)
_BUTTON_WORD_RE = re.compile(r"\s+(?:button|link)$", re.I)


def step_headline(tool: Any, args: Any, phrase: Any = "") -> str:
    """No card uses this any more: a browser step's headline is cardtemplates.web_headline and any other
    call's is the generic pattern (cardtemplates.generic_headline). Kept for its pinned test until the
    owner decides on it.

    The headline of a held step no card layout knows, in a few plain words: "Click Send Reset Link",
    "Type the email address", "Open example.org". Built from the call's own input where it gives the
    thing acted on, else from the verb phrase of the step's own sentence ("I would click ... to ..."),
    else from the tool's action in words ("List deployments"). Never a value it types, never "Run"."""
    from urllib.parse import urlparse
    args = args if isinstance(args, dict) else {}
    short = str(tool or "").rsplit("__", 1)[-1]
    action = re.sub(r"^(?:browser|page|playwright|web)_", "", short)
    verb = _STEP_VERBS.get(action)
    thing = next((" ".join(str(args[k]).split()) for k in _STEP_THING_KEYS
                  if isinstance(args.get(k), str) and args[k].strip()), "")
    if verb and thing:
        if verb in ("Type", "Fill in"):
            thing = _FIELD_WORD_RE.sub("", thing)
            out = f"{verb} the {thing.lower()}" if not thing.lower().startswith("the ") else f"{verb} {thing.lower()}"
        else:
            out = f"{verb} {_BUTTON_WORD_RE.sub('', thing)}"
        if len(out) <= HEADLINE_MAX:
            return out
    if verb == "Open" and isinstance(args.get("url"), str) and urlparse(args["url"]).netloc:
        return f"Open {urlparse(args['url']).netloc}"
    if verb == "Press" and isinstance(args.get("key"), str) and args["key"].strip():
        return f"Press {args['key'].strip()}"
    said = " ".join(str(phrase or "").split())
    said = re.sub(r"^(?:Before I do this, I need your yes[.:]?\s*)?(?:I would|I'd|I’d)\s+", "", said, flags=re.I)
    if said and not _SUBJECT_WORD_RE.match(said) and not _OWN_SUBJECT_RE.match(said):
        clause = re.split(r"\s+(?:to|so|in order to|and then|then|which|because)\s+|[,;:.!?](?:\s|$)", said, maxsplit=1)[0]
        clause = clause.strip(" .,;:")
        if clause and len(clause.split()) <= 9 and len(clause) <= HEADLINE_MAX:
            clause = _BUTTON_WORD_RE.sub("", clause)
            return clause[0].upper() + clause[1:]
    if verb:
        return verb
    words = " ".join(w for w in re.split(r"[_\-]+", action) if w)
    return (words[:1].upper() + words[1:]) if words else ""


def _one_line_only(text: str) -> str:
    """The text when it is one line (its whole self, a whole phrase), else ""."""
    lines = [ln for ln in str(text or "").splitlines() if ln.strip()]
    return " ".join(lines[0].split()) if len(lines) == 1 else ""


def headline(req: Any, text: str, confirm: Any = None, *, manager: Any = None) -> str:
    """The card's first line, from its kind's template (cardtemplates.TEMPLATES): the kind's own verb,
    then what it acts on and who it reaches, then " — " and what it is only when that is a whole phrase
    that fits (an email's subject is its own line, never up here). Every slot is filled from the held
    call, the request or the card's own words, never cut; a template no slot can fill comes back with
    its empty slot showing, and the check where the card is laid out (render_card) rebuilds it from the
    generic pattern. A card re-sent after his edit says so: ✏️ on a held draft, "revised" on a plain ask."""
    kind, slots = template_slots(req, text, confirm, manager=manager)
    if not kind:
        return cleantext_line(text)
    from . import cardtemplates
    out = cardtemplates.fill(kind, slots)
    if not out:
        out = cardtemplates.TEMPLATES[kind].headline[0].replace("{edited}", "").replace("{revised}", "")
    return " ".join(out.split())


def cleantext_line(text: str) -> str:
    """A card with no request to read: its own first line (a preview, an older caller)."""
    from . import cleantext
    return cleantext.clean_text(telegram_visible(text)).splitlines()[0] if str(text or "").strip() else "Request"


def template_slots(req: Any, text: str, confirm: Any = None, *, manager: Any = None) -> Tuple[str, Dict[str, Any]]:
    """(the card's template kind, the values of its headline's slots), from the held call (describe), the
    request's status and the card's own words. ("", {}) for a card with no request to read."""
    from . import cardtemplates, cleantext, wording
    if req is None:
        return "", {}
    status = getattr(req, "status", None) or {}
    call = confirm or status.get("confirm") or {}
    tool = str(call.get("tool") or "")
    args = call.get("args") or {}
    d = describe(req, tool, args, manager=manager, about=call.get("about")) if tool else None
    kind = cardtemplates.kind_of(req, call, d)
    edited = revised(req)
    mark = " ✏️" if edited else ""
    revised_mark = ", revised" if edited else ""
    name = wording.work_name(getattr(req, "summary", "")) if getattr(req, "summary", "") else ""
    if d and kind != "held message":
        who = cleantext.clean_text(d.get("who") or "")
        content = cleantext.clean_text(_unmark(d.get("content") or ""))
        content = re.sub(r"<[^>]+>", "", content)
        concrete = next((line.strip() for line in content.splitlines() if line.strip() and
                         not re.match(r"^(?:hi|dear|hey|hello)\b", line.strip(), re.I)), "")
        fields = [cleantext.clean_text(f) for f in d.get("fields") or [] if f]
        joined = [", ".join(fields[:n]) for n in range(len(fields), 0, -1)]
        if kind.startswith("email"):
            # The owner's rule (2026-12-12): "Reply to <name>"; the subject is its own line under it.
            return kind, {"person": cleantext.clean_text(d.get("to_name") or "") or who, "edited": mark}
        if kind == "message":
            return kind, {"channel": cardtemplates.MESSAGE_CHANNELS.get(str(d["kind"]), "Message"), "person": who,
                          "line": _one_line_only(content), "edited": mark}
        if kind == "post":
            return kind, {"place": who, "line": _one_line_only(content), "edited": mark}
        if kind == "reaction":
            return kind, {"emoji": content.strip(), "person": who, "edited": mark}
        if kind.startswith("calendar"):
            return kind, {"title": cleantext.clean_text(d.get("title") or ""), "when": d.get("when") or [],
                          "people": cleantext.clean_text(d.get("people") or ""), "answer": d.get("answer") or "Answer",
                          "person": cleantext.clean_text(d.get("person") or ""), "edited": mark}
        if kind == "merge":
            # What it changes is the card's own first line (merge_words): never said twice.
            return kind, {"repo": who, "change": [], "edited": mark}
        if kind == "agent":
            target = cleantext.clean_text(str(args.get("repo") or args.get("target") or "").strip())
            from . import agentmodel
            return kind, {"target": target, "work": first_sentence(str(args.get("brief") or "").strip()),
                          "model": agentmodel.mark(args.get("model")), "edited": mark}
        if kind == "school":
            return kind, {"work": fields[0] if fields else "", "course": who,
                          "due": [", ".join(fields[1:n]) for n in range(len(fields), 1, -1)], "edited": mark}
        if kind == "submit":
            details = [concrete, first_sentence(concrete)]
            if not any(details):
                details = [", ".join(fields), name]
            return kind, {"work": who, "detail": details, "edited": mark}
        if kind in ("data change", "message delete"):
            return kind, {"what": who, "connection": cardtemplates.connection_title(tool), "edited": mark}
        if kind in cardtemplates.SAVED_TEXT_KINDS:
            return kind, {"role": cleantext.clean_text(d.get("role") or ""),
                          "title": cleantext.clean_text(d.get("title") or "")}
        if kind in cardtemplates.GOAL_KINDS:
            return kind, {"goal": cleantext.clean_text(d.get("goal") or ""),
                          "step": cleantext.clean_text(d.get("step") or ""),
                          "other": cleantext.clean_text(d.get("other") or ""), "edited": mark}
    if kind == "access":
        from . import schedprop
        access = status.get("access_request") or {}
        return kind, {"person": cleantext.clean_text(getattr(req, "sender_name", "") or ""),
                      "scopes": schedprop.short_labels(access.get("uncovered") or access.get("scopes") or []),
                      "why": cleantext.clean_text(access.get("why") or "")}
    if kind == "held message":
        held = status.get("held_message") or {}
        words = cleantext.clean_text(held.get("text") or held.get("body") or "")
        return kind, {"person": cleantext.clean_text(held.get("label") or ""), "line": _one_line_only(words),
                      "edited": mark}
    if kind in ("web", "page read"):
        slots = cardtemplates.web_slots(tool, args)
        slots["edited"] = mark
        return kind, slots
    if kind == "tool":
        slots = cardtemplates.generic_slots(tool, args)
        slots["edited"] = mark
        return kind, slots
    if kind in ("deferral", "roles"):
        return kind, {**deferral_slots(req, manager), "revised": revised_mark}
    if kind == "start":
        return kind, {"request": name}
    if kind == "suggestion":
        return kind, {"task": offer_title(req)}
    # A plain ask (his own request, or someone else's): what was asked, and who asked when it is not him.
    person = ""
    if manager is not None and not manager._asked_by_owner(req):
        person = manager._ask_who(req)
    return kind, {"person": person, "request": name, "revised": revised_mark}


OFFER_TITLE = "offer_title"     # request status: the offer's task in a few words, its card's headline
OFFER_WHY = "why"               # request status: what prompted the offer, its card's ↩ line


def offer_title(req: Any) -> str:
    """The headline of an offer's card (a suggested task, a proposed standing goal): the task it names,
    kept on the request when it was offered, else the first words of what it would do."""
    from . import cleantext, wording
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    title = cleantext.clean_text(str(status.get(OFFER_TITLE) or "")).strip()
    if title:
        return " ".join(title.split())
    summary = re.sub(r"^(?:Suggestion|Goal proposal):\s*", "", str(getattr(req, "summary", "") or ""))
    return wording.work_name(summary, 8) if summary.strip() else ""


def _offer_card(text: str, rid: int, where: str, *, req: Any = None) -> Tuple[str, Optional[list], str, List[str]]:
    """An offer as it goes out: a suggested task, laid out by the one builder of those (gate/cardspec.py task_card)
    from its record: an offer's validated fields (suggestion_card), several offers that came up together
    (offers_card), or an offer kept with no fields (a proposed standing goal, an older offer: plain_offer_data). On a
    channel with no buttons, the same parts as one text (a tapback or an inline reply answers it)."""
    from . import cardspec
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    together = [b for b in (status.get("suggestion_bundle") or []) if isinstance(b, dict)]
    if len(together) > 1:
        return offers_card(together, rid, where, req=req)
    if isinstance(status.get("offer"), dict) and status.get("suggestion_id"):
        return suggestion_card(status["offer"], rid, where, req=req)
    words = ownertext.one_line(telegram_visible(_HANDLE_RE.sub("", str(text or ""))), 1200)
    shown, markup, full = cardspec.task_card(plain_offer_data(req, rid, words), where, req=req)
    return shown, (markup if where == "telegram" else None), full, []


def plain_offer_data(req: Any, rid: int, words: str = "") -> Dict[str, Any]:
    """The record of an offer kept with no fields (a proposed standing goal, an offer from before offers had fields),
    for the one builder (cardspec.task_card): its title as the action, what prompted it as the source line, its one
    sentence as what it would do, and its one write (Take on for a standing goal) then Skip. It rests on nothing that
    came in: no original."""
    from . import cardrules, cardtemplates
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    title = offer_title(req)
    words = ownertext.one_line(cardrules.plain_value(words or ""), 600)
    if not words and req is not None:
        words = ownertext.one_line(str(getattr(req, "original_message", "") or ""), 600)
    if _norm(words) == _norm(title):
        words = ""
    why = ownertext.one_line(str(status.get(OFFER_WHY) or ""), 300)
    goal = bool(status.get("goal_proposal"))
    from . import writekinds
    record = status.get("offer") or {}
    actions = ([{"text": cardtemplates.TAKE_ON, "callback_data": f"ask:{int(rid)}:yes"}] if goal
               else writekinds.record_buttons(record, rid))
    steps = [f"Take on the standing goal: {words}" if goal and words else (words or title)]
    return {"kind": "suggestion", "rid": int(rid), "actions": [title, cardtemplates.checked(
                title, req=req, kind="suggestion", log=False, body=words)],
            "source": why or ("A standing goal I would keep for you" if goal else "Something I noticed for you"),
            "rests_on": False, "original": None, "done": False, "steps": [s for s in steps if s],
            "writes": [{"label": b["text"], "data": b["callback_data"], "own": True} for b in actions],
            "edit": not goal, **({"action_record": record} if not goal else {}),
            "more": words or title}


_SURFACE_WORD = {"calendar": "invite", "coursework": "coursework"}      # what is not a message from someone


def _surface_of(source: str) -> str:
    """The word of where an item came from: its channel's own (gate/channels.py), else what kind of thing it is."""
    ch = channels.for_source(source)
    if ch is not None and (ch is not channels.CHAT or source in _chat_sources()):
        return ch.word
    return _SURFACE_WORD.get(source, "")


def _chat_sources() -> tuple:
    from . import prepare
    return prepare.CHAT_SOURCES


def offer_trigger(sources: List[Dict[str, Any]], why: str = "", place: str = "") -> str:
    """The ↩ line of a suggestion: what prompted it, with who and when (from the facts it rests on), else why now.
    `place`: the group it was said in, named instead of the channel."""
    from . import cardtemplates
    lines: List[str] = []
    for f in sources:
        surface = place or _surface_of(str(f.get("source") or ""))
        if f.get("mailbox") and f.get("to_owner") is None:
            # A deal-team thread whose recipients are not known: whose mailbox it is in, on the source line.
            surface = f"{surface or 'email'} in {ownertext.one_line(str(f['mailbox']), 60)}'s mailbox"
        line = _source_line(str(f.get("from") or ""), surface, short_when(f.get("when")))
        if line and line not in lines:
            lines.append(line)
    said = "; ".join(lines) or ownertext.one_line(why, 200)
    return f"{cardtemplates.TRIGGER_MARK} {said}" if said else ""


def offer_sources(sources: List[Dict[str, Any]], more: str = "") -> List[str]:
    """What More unfolds: each source as the step was given it: who (and who they are to him), where and when,
    its subject, and its own words."""
    from . import cardtemplates
    out: List[str] = []
    for f in sources:
        who = ownertext.one_line(str(f.get("from") or ""))
        if f.get("who_they_are"):
            who = f"{who} ({ownertext.one_line(str(f['who_they_are']), 120)})"
        head = _source_line(who, _surface_of(str(f.get("source") or "")), short_when(f.get("when")))
        part = [_i(f"{cardtemplates.TRIGGER_MARK} {head}")] if head else []
        if f.get("subject"):
            part.append(_b(ownertext.one_line(str(f["subject"]))))
        from . import cardrules
        words = ownertext.one_line(cardrules.plain_value(more or str(f.get("says") or "")))
        if words and _norm(words) != _norm(str(f.get("subject") or "")):
            part.append(_q(words))
        if f.get("deadline"):
            part.append(f"⏰ {ownertext.one_line(str(f['deadline']))}")
        if part:
            out.append("\n".join(part))
    return out


SUGGESTION_ROW = ("yes", "edit", "no", "more")


def offer_actions(offer: Dict[str, Any]) -> List[str]:
    """Compatibility view of the actions derived from the offer's own end write and channel."""
    from . import writekinds
    return [next(k for k in writekinds.KINDS if writekinds.label(k) == b["text"])
            for b in writekinds.record_buttons(offer, 0)]


def suggestion_buttons(rid: int, *, can_run: bool, more: bool = True, actions: Optional[List[str]] = None) -> list:
    """A suggestion's one button row, always in this order: its actions (the outgoing writes derived by gate/writekinds.py), Edit, Skip, More. No action when it needs his words."""
    from .. import telegram
    from . import cardtemplates, writekinds
    kinds = list(actions) if actions is not None else []
    row = writekinds.record_buttons({"task": "run", "writes": kinds}, rid) if can_run else []
    row.append({"text": cardtemplates.EDIT, "callback_data": f"ask:{int(rid)}:edit"})
    row.append({"text": cardtemplates.SKIP, "callback_data": f"ask:{int(rid)}:no"})
    if more:
        row.append({"text": cardtemplates.MORE, "callback_data": f"ask:{int(rid)}:more"})
    return telegram.fit_rows([row])


def card_problems(shown: str, markup: Any = None) -> List[str]:
    """What breaks the card contract in a laid-out card: no headline or a headline that names nothing, a raw id, a
    tool name or "on the server", a part said twice, buttons out of their fixed order, a button that says Yes, No,
    Approve, Reject or Allow on a write, and raw data (a JSON object, a literal \\n, an unbalanced quote block)."""
    from .. import telegram
    from . import cardrules, cardtemplates, writekinds
    text = telegram.visible(str(shown or ""))
    parts = [p.strip() for p in text.split("\n\n") if p.strip()]
    out: List[str] = []
    if not parts or cardtemplates.problem(parts[0]):
        out.append("headline")
    if re.search(r"(?<![\w&])#\d+\b", text):
        out.append("raw id")
    if re.search(r"mcp__|\bon the server\b", text, re.I):
        out.append("tool words")
    if len({_norm(p) for p in parts}) != len(parts):
        out.append("said twice")
    if cardrules.raw_data_problems(text) or cardrules.raw_data_problems(str(shown or "")):
        out.append("raw data")
    buttons_ = [b for row in (markup or []) for b in row]
    order = [(_DATA_RE.match(str(b.get("callback_data") or "")) or [None, None, ""])[2] for b in buttons_]
    plain = [c for c in order if c in SUGGESTION_ROW]
    if plain and plain != [c for c in SUGGESTION_ROW if c in plain]:
        out.append("button order")
    if any(str(b.get("text") or "") in writekinds.BANNED and c in ("yes", "no", "draft") or c.startswith("w_")
           and str(b.get("text") or "") in writekinds.BANNED for b, c in zip(buttons_, order)):
        out.append("yes or no on a write")
    return out


def _derawed(text: str) -> str:
    """A card part rebuilt from its structure when it shows raw data: a JSON value as its text, escapes made real."""
    from . import cardrules
    out = []
    for line in str(text or "").split("\n"):
        if cardrules.raw_data_problems(line):
            line = cardrules.plain_value(line)
        out.append(line)
    return cardrules.unescape("\n".join(out))


def original_part(att: Optional[Dict[str, Any]], where: str, *, limit: int = 0) -> str:
    """The original on a card that is not about an email: its opening as plain lines under its source line (who and
    when on its first line). A card about an email lays its original out through the one builder (gate/cardspec.py)."""
    from . import originals
    if not att or att.get("missing"):
        return ""
    head, opening_ = (str(att.get("head") or ""), str(att.get("opening") or "")) if att.get("opening") else \
        originals.opening(att)
    if not opening_.strip():
        return ""
    if att.get("labelled"):
        # Lines code made from an item's fields: under the original's heading, each label bold.
        from . import cardspec
        heading = cardspec.original_heading({"kind": att.get("thing")})
        rows = [ln.partition(": ") for ln in _verbatim(opening_).split("\n") if ln.strip()]
        rows = [f"{label}: {value}" if where != "telegram" else f"{_b(label + ':')} {value}"
                for label, _sep, value in rows]
        return "\n".join([_b(heading) if where == "telegram" else heading] + rows)
    return "\n".join(x for x in (no_ids(head), _verbatim(opening_)) if x)


def email_room(*others: str, shares: int = 1) -> int:
    """How many characters each email on a card may take so the card fits one message with the rest of it."""
    from .. import telegram
    used = sum(telegram._u16(telegram.visible(o)) for o in others if o) + 120
    return max(400, (CARD_ROOM - used) // max(1, shares))


def draft_part(text: str, where: str, *, whole: bool = False) -> str:
    """The draft on a card as normal text, shortened at a sentence or word end with an ellipsis (whole behind More
    and in its attachment)."""
    from . import cardrules
    words = cardrules.plain_value(text).replace("\r\n", "\n").strip()
    if not words:
        return ""
    if not whole:
        words, _ = cardrules.shorten(words, WRITE_SHORT)
    return words


def _att_text(att: Optional[Dict[str, Any]]) -> str:
    from . import originals
    return originals.text_of(att)


def _suggestion_card(offer: Dict[str, Any], rid: int, where: str, *, req: Any = None
                    ) -> Tuple[str, Optional[list], str, List[str]]:
    """A suggestion's card: a suggested task, laid out by the one builder of those (gate/cardspec.py task_card) from
    its record (offer_data: its validated fields, suggestions.OFFER_FIELDS, and the attachments code built for it,
    gate/originals.py). An offer about an email is a card about an email, built by the one builder of those
    (cardspec.email_card). More unfolds its steps and what the action runs. On iMessage the same parts as one text."""
    from . import cardspec
    if offer_is_email(offer):
        # An offer about an email is a card about an email: built by the one builder (gate/cardspec.py) from its
        # data (offer_email_data), which refuses one with no response (replydraft.MissingResponse).
        shown, markup = cardspec.email_card(offer_email_data(offer, rid, where, req=req), where, req=req)
        return shown, (markup if where == "telegram" else None), "", []
    shown, markup, full = cardspec.task_card(offer_data(offer, rid, where, req=req), where, req=req)
    return shown, (markup if where == "telegram" else None), full, []


def offer_task_data(req: Any, where: str = "telegram") -> Optional[Dict[str, Any]]:
    """The record a suggestion's card is laid out from (offer_data, or plain_offer_data for an offer kept with no
    fields), None for an offer about an email (its card is a card about an email)."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    offer = status.get("offer")
    if isinstance(offer, dict) and status.get("suggestion_id"):
        return None if offer_is_email(offer) else offer_data(offer, int(req.id), where, req=req)
    return plain_offer_data(req, int(getattr(req, "id", 0) or 0))


def _product_of_draft(att: Optional[Dict[str, Any]], fact: Dict[str, Any], surface: str) -> Optional[Dict[str, Any]]:
    """An offer's draft that is not an email, as its card's work product: the message it would send to who it
    answers (writekinds.WOULD "message"), or the text it would save."""
    from . import originals, writekinds
    if not att or att.get("missing"):
        return None
    words = originals.text_of(att).strip()
    if not words:
        return None
    who = ownertext.one_line(str(fact.get("from") or ""))
    if who:
        lines = [("To", who)] + ([("On", surface)] if surface else [])
        return {"heading": writekinds.WOULD["message"], "lines": lines, "body": words}
    return {"heading": writekinds.WOULD["save"], "lines": [("On", surface)] if surface else [],
            "items": [f"Draft: {ownertext.one_line(words)}"]}


def _message_product(ch: Any, resp: Dict[str, Any], fact: Dict[str, Any]) -> Dict[str, Any]:
    """The message a chat offer would send, under its channel's own header lines (gate/channels.py)."""
    from . import writekinds
    resp = channels.fit(ch, resp)
    values = {"To": ", ".join(resp.get("to") or []) or ownertext.one_line(str(fact.get("from") or "")),
              "On": ch.shown_on}
    return {"heading": writekinds.WOULD[ch.answer], "channel": ch.key, "body": resp["body"],
            "lines": [(f, values[f]) for f in ch.draft if values.get(f)]}


def your_change(offer: Dict[str, Any]) -> List[str]:
    """His last change to an offer (Edit), as its card's note: the steps it changed are behind More or in the record,
    so what he changed is said on the card at rest."""
    from . import cardspec
    edits = [ownertext.one_line(str(e), 200) for e in (offer.get("edits") or []) if str(e or "").strip()]
    return [cardspec.YOUR_CHANGE.format(words=edits[-1])] if edits else []


def offer_data(offer: Dict[str, Any], rid: int, where: str = "telegram", *, req: Any = None) -> Dict[str, Any]:
    """The record of a suggestion that is not about an email, for the one builder of suggested tasks
    (cardspec.task_card): its title as the action, what prompted it (who, where, when; else why now), the original it
    rests on with its own header lines (cardspec.original_of), its draft as the work product when it carries one, its
    plan (behind More), its own outgoing writes, and what the action runs (More)."""
    from . import cardrules, cardspec, cardtemplates, readycard
    title = ownertext.one_line(str(offer.get("title") or ""))
    plan = [no_ids(ownertext.one_line(cardrules.plain_value(x))) for x in (offer.get("plan") or []) if str(x).strip()]
    would = no_ids(ownertext.one_line(cardrules.plain_value(offer.get("would_do") or "")))
    if not plan and would:
        plan = [would]
    sources = [f for f in (offer.get("sources") or []) if isinstance(f, dict)]
    atts = [a for a in (offer.get("attachments") or []) if isinstance(a, dict)]
    orig = next((a for a in atts if a.get("kind") == "original"), None)
    draft_att = next((a for a in atts if a.get("kind") == "draft"), None)
    trig = no_ids(offer_trigger(sources, str(offer.get("why_now") or ""), str((orig or {}).get("place") or "")))
    source = trig[len(cardtemplates.TRIGGER_MARK):].strip() if trig.startswith(cardtemplates.TRIGGER_MARK) else trig
    fact = sources[0] if sources else {}
    first = next((f for f in offer.get("from_items") or [] if isinstance(f, dict)), {})
    item = first.get("item") if isinstance(first.get("item"), dict) else {}
    src = str(first.get("source") or fact.get("source") or "")
    rests = orig is not None or bool(first)
    original = cardspec.original_of(src, item, orig, fact, thing=str(offer.get("thing") or ""),
                                    link_=readycard.email_link_of(item)) if (rests or fact.get("says")) else None
    missing = str((orig or {}).get("missing") or "") if original is None else ""
    from . import writekinds
    writes = [{"label": b["text"], "data": b["callback_data"], "own": True}
              for b in writekinds.record_buttons(offer, rid)]
    from . import replydraft
    ch = channels.of_offer(offer)
    resp = offer.get(replydraft.FIELD)
    message_ = channels.is_chat(ch) and replydraft.suggests_reply(offer) and not replydraft.problems(resp, channel=ch)
    blank = replydraft.notes_for(replydraft.clean(resp)) if message_ else []
    notes = (blank or ([] if writes else [NEEDS_WORDS])) + your_change(offer)
    return {"kind": "suggestion", "rid": int(rid), "action_record": dict(offer),
            "actions": [title, cardtemplates.checked(title, req=req, kind="suggestion", log=not _READ_ONLY.get(),
                                                     body=would), offer_title(req) if req is not None else ""],
            "source": source or ("Something I noticed for you" if not rests else ""), "rests_on": rests,
            "original": original, "missing": missing or ("it was not read" if rests and original is None else ""),
            "done": False, "steps": plan,
            "product": _message_product(ch, replydraft.clean(resp), fact) if message_ else
            _product_of_draft(draft_att, fact, _surface_of(src) if src else ""),
            "will_do": [], "notes": notes, "writes": writes, "edit": True,
            "more": no_ids(ownertext.one_line(str(offer.get("task") or ""))), "quiet": _READ_ONLY.get()}


OPENING_ROOM = 800       # what the original's quote and the draft may take on a card at rest

NEEDS_WORDS = "Nothing to send yet: it needs your words"


def offer_is_email(offer: Dict[str, Any]) -> bool:
    """An offer whose card is a card about an email: it rests on an email (or a person's message), its draft is an
    email (a deal-team application's reply task), or it suggests a reply and carries it (replydraft.suggests_reply):
    every card that suggests a reply is laid out with its original and its draft reply (gate/cardspec.py)."""
    from . import replydraft
    if channels.is_chat(channels.of_offer(offer)):
        return False                 # answered by a chat message: a suggested task, its message under its own lines
    if replydraft.offer_rests_on_email(offer):
        return True
    if replydraft.suggests_reply(offer) and replydraft.valid(offer.get(replydraft.FIELD)):
        return True
    return any(isinstance(a, dict) and a.get("kind") == "draft" and isinstance(a.get("email"), dict)
               for a in offer.get("attachments") or [])


def offer_email_data(offer: Dict[str, Any], rid: int, where: str = "telegram", *, req: Any = None) -> Dict[str, Any]:
    """The structured data of an offer about an email, for the one builder of such cards (gate/cardspec.py): its
    title as the header, who and when it rests on, the original email, the response (refused when there is none that
    holds: replydraft.MissingResponse), its plan, its notes and its own outgoing writes."""
    from . import cardrules, cardtemplates, emailcard, originals, readycard, replydraft, writekinds
    head = cardtemplates.fill("suggestion", {"task": ownertext.one_line(str(offer.get("title") or ""))}) or ""
    head = cardtemplates.checked(head, req=req, kind="suggestion", log=not _READ_ONLY.get(),
                                 body=str(offer.get("would_do") or ""))
    plan = [ownertext.one_line(cardrules.plain_value(x)) for x in (offer.get("plan") or []) if str(x).strip()]
    if not plan and str(offer.get("would_do") or "").strip():
        plan = [ownertext.one_line(cardrules.plain_value(offer["would_do"]))]
    sources = [f for f in (offer.get("sources") or []) if isinstance(f, dict)]
    trig = offer_trigger(sources, str(offer.get("why_now") or ""))
    source = trig[len(cardtemplates.TRIGGER_MARK):].strip() if trig.startswith(cardtemplates.TRIGGER_MARK) else trig
    atts = [a for a in (offer.get("attachments") or []) if isinstance(a, dict)]
    orig = next((a for a in atts if a.get("kind") == "original"), None)
    draft_att = next((a for a in atts if a.get("kind") == "draft"), None)
    original, missing = None, ""
    if orig is not None and isinstance(orig.get("email"), dict):
        original = dict(orig["email"])
        if not original.get("date") and sources and sources[0].get("when"):
            original["date"] = str(sources[0]["when"])     # when it was sent, from what it rests on
    elif orig is not None and not orig.get("missing") and originals.text_of(orig).strip():
        first = sources[0] if sources else {}
        sender = str(first.get("from") or "")
        if sender and first.get("from_address") and "@" not in sender:
            sender = f"{sender} <{first['from_address']}>"
        original = emailcard.message(frm=sender, subject=first.get("subject") or "",
                                     date=first.get("when") or "", body=originals.text_of(orig))
    elif orig is not None and orig.get("missing"):
        missing = str(orig.get("reason") or "it could not be read")
    else:
        missing = "it was not read"
    partial = ""
    if original is None and sources and str(sources[0].get("says") or "").strip():
        # The original could not be read whole: its opening, as the decision read it, under its heading, and one line
        # saying the rest could not be shown (a card that suggests a reply always shows what it answers).
        first = sources[0]
        sender = str(first.get("from") or "")
        if sender and first.get("from_address") and "@" not in sender:
            sender = f"{sender} <{first['from_address']}>"
        original = emailcard.message(frm=sender, subject=first.get("subject") or "", date=first.get("when") or "",
                                     body=str(first.get("says") or ""))
        partial = f"the rest of it ({ownertext.one_line(missing, 80)})"
        missing = ""
    mail = draft_att.get("email") if draft_att and isinstance(draft_att.get("email"), dict) else None
    if mail is None and replydraft.valid(offer.get(replydraft.FIELD)):
        frm = (original or {}).get("to")
        mail = replydraft.as_message(replydraft.clean(offer[replydraft.FIELD]),
                                     frm=frm if isinstance(frm, list) and len(frm) == 1 else None)
    resp = replydraft.from_message(mail) if mail else None
    replydraft.require(resp, "offer card", ",".join(str(r) for r in offer.get("rests_on") or [])[:200])
    # The original's To: its own, else where it was sent (originals.with_recipient). Named after the response is laid
    # out, so the reply's From is never the place a message was sent through.
    original = originals.with_recipient(original, *offer_place(offer))
    writes = [{"label": b["text"], "data": b["callback_data"]} for b in writekinds.record_buttons(offer, rid)]
    notes = replydraft.notes_for(resp)
    if not writes and not any(n.startswith(("Left blank:",)) for n in notes):
        notes = [NEEDS_WORDS] + notes
    notes = notes + your_change(offer)
    item = next((f.get("item") for f in offer.get("from_items") or [] if isinstance(f, dict) and
                 isinstance(f.get("item"), dict)), None) or {}
    from . import cardspec
    label = cardspec.ORIGINAL if replydraft.offer_on_mail(offer) or not replydraft.suggests_reply(offer) else \
        cardspec.ORIGINAL_MESSAGE
    return {"kind": "email offer", "rid": int(rid), "header": head, "source": source, "original": original,
            "missing": missing, "link": readycard.email_link_of(item), "response": mail, "steps": plan,
            "notes": notes, "writes": writes, "original_label": label, "partial": partial}


def offer_place(offer: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """(the source, the item) an offer about a message rests on first: where its original was sent is read from them
    (originals.sent_to)."""
    first = next((f for f in offer.get("sources") or [] if isinstance(f, dict)), {})
    froms = [f for f in offer.get("from_items") or [] if isinstance(f, dict) and isinstance(f.get("item"), dict)]
    source = str((froms[0].get("source") if froms else "") or first.get("source") or "")
    if not source and ":" in str(first.get("key") or ""):
        source = str(first["key"]).split(":", 1)[0]
    return source, (dict(froms[0]["item"]) if froms else {})


# Words a request's name cannot end on and still name something: it is the start of a longer message.
_DANGLING_RE = re.compile(r"\b(?:a|an|the|to|for|of|with|about|from|in|on|at|by|and|or|but|if|that|this|"
                          r"my|your|our|their|is|was|were|be|so|as)\W*$", re.I)


def thin_name(name: Any) -> bool:
    """Whether a request's name is too thin to name an action: under three words, or a fragment that
    ends on a word that leads into something else ("That was for")."""
    words = re.findall(r"[\w'’]+", str(name or ""))
    return len(words) < 3 or bool(_DANGLING_RE.search(str(name or "").strip()))


def deferral_slots(req: Any, manager: Any = None) -> Dict[str, str]:
    """A deferral's headline slots: who asks, the group they asked in, and what they asked, only when
    their words name something (thin_name: a fragment like "That was for" names nothing)."""
    from . import cleantext, wording
    d = (getattr(req, "status", None) or {}).get("owner_deferral") or {}
    who = group = ""
    if manager is not None:
        try:
            who, group = manager._ask_who(req), manager._ask_group(req)
        except Exception:  # noqa: BLE001 - the recorded names stand in
            who = group = ""
    who = cleantext.clean_text(who or d.get("who") or ownertext.person(getattr(req, "sender_name", ""),
                                                                       getattr(req, "sender", "")))
    group = cleantext.clean_text(group or (d.get("chat") if d.get("chat") not in (None, "", d.get("who"), "Direct chat")
                                           else ""))
    name = wording.work_name(getattr(req, "summary", "")) if getattr(req, "summary", "") else ""
    return {"person": who, "place": group, "request": "" if not name or thin_name(name) else name}


def deferral_headline(req: Any, manager: Any = None) -> str:
    """A deferral's headline (cardtemplates "deferral" / "roles"): "Answer Sam Rivera — <what they
    asked>", or, when their words are too thin to name anything, "Answer Sam Rivera in Weekend Hikers";
    a permissions question: "Share roles with Sam Rivera in Weekend Hikers"."""
    from . import cardtemplates
    kind = "roles" if ((getattr(req, "status", None) or {}).get("owner_deferral") or {}).get("permissions") else "deferral"
    return cardtemplates.fill(kind, deferral_slots(req, manager))


def _blocks(card: str) -> Tuple[str, List[Tuple[str, bool]]]:
    """(the card's first line, the parts under it), each part with whether it sits right under the
    first line (the rest of the first paragraph) rather than after a blank line."""
    from .. import telegram
    blocks: List[str] = []
    for b in str(card or "").strip().split("\n\n"):
        if blocks and blocks[-1].count(telegram.EMAIL[0]) > blocks[-1].count(telegram.EMAIL[1]):
            blocks[-1] += "\n\n" + b       # an email's paragraphs are one part with it
        else:
            blocks.append(b)
    first, _, tail = blocks[0].partition("\n")
    parts = [(tail, True)] if tail.strip() else []
    return first, parts + [(b, False) for b in blocks[1:] if b.strip()]


def _join(head: str, parts: List[Tuple[str, bool]]) -> str:
    out = _b(head)
    for i, (text, glued) in enumerate(parts):
        out += ("\n" if glued and i == 0 else "\n\n") + text
    return out


def with_headline(head: str, card: str) -> str:
    """The card at rest with its first line (the header) swapped for the headline; everything under
    it is kept, whole: the action's words and the trigger line (who asked, where, their words).
    Replacing the whole card with the headline left a bare question title over Run / Skip
    (the owner's rule, 2026-12-11: that helps nothing). A part that only says again what the headline already says
    goes (never words kept whole, never the trigger); nothing is cut to make the card shorter (the
    owner's rule, 2026-12-12: never truncate, only summarize)."""
    head = (head or "").strip()
    card = str(card or "").strip()
    if not head:
        return card
    _, parts = _blocks(card)
    seen = _norm(head)

    def said(text: str) -> bool:
        shown = _norm(text)
        return bool(shown) and (shown in seen or re.sub(r"^i would ", "", shown) in seen)

    parts = [(x, glued) for x, glued in parts if ownertext.TRIGGER in x or _email_part(x) or not said(x)]
    return _join(head, parts)


def _norm(text: str) -> str:
    return " ".join(telegram_visible(text).split()).rstrip(".…").casefold()


def _keep_first_words(head: str, card: str, shown: str) -> str:
    """A plain ask (no held call) laid out with nothing under its headline but the trigger line: when the
    card's own first line said something the headline does not, that line stays as its words. No ask
    reaches him as a bare headline over its buttons (2026-12-15: a question went out as only the request's
    name, the question itself swapped out for that headline)."""
    _, parts = _blocks(shown)
    if any(ownertext.TRIGGER not in text for text, _ in parts):
        return shown
    first = _blocks(card)[0]
    words = _norm(first)
    if not words or words in _norm(head):
        return shown
    return _join(head, [(first, False)] + parts)


def opened(head: str, card: str, *, dedupe: bool = True) -> str:
    """The card opened (iMessage, and More on a plain ask): the headline in place of the first line,
    then everything under it whole, the exact words and the trigger in full. A part that only
    repeats the headline's detail goes (only on a held card, where that part is a field or the
    action's words; dedupe=False keeps every part, as for a held message whose exact words follow
    "Nothing has been sent yet:"), and an agent's brief that starts with the sentence the headline
    already shows loses that sentence, so nothing is said twice."""
    from .. import telegram
    head = (head or "").strip()
    card = str(card or "").strip()
    if not head:
        return card
    detail = head.partition(" — ")[2]
    want = _norm(detail)
    m = telegram._QUOTE_RE.search(card) if want else None
    if m:
        # An agent's brief (the one expandable quote in the action) already led by the headline.
        inner = m.group(1).strip()
        mark = telegram.EMAIL[0] if inner.startswith(telegram.EMAIL[0]) else ""
        first = re.split(r"(?<=[.!?])\s", inner[len(mark):], maxsplit=1)
        if len(first) == 2 and first[0] and want.startswith(_norm(first[0])):
            card = card[:m.start(1)] + mark + first[1].lstrip() + card[m.end(1):]
    _, parts = _blocks(card)
    if want and not m:
        # An agent's brief as plain lines (no card carries a quoted block, gate/cardspec.py): the part that starts
        # with the sentence the headline already shows loses that sentence.
        trimmed = []
        done = False
        for text, glued in parts:
            if not done and ownertext.TRIGGER not in text:
                mark = telegram.EMAIL[0] if text.startswith(telegram.EMAIL[0]) else ""
                lead = re.split(r"(?<=[.!?])\s", text[len(mark):], maxsplit=1)
                if len(lead) == 2 and lead[0] and _norm(lead[0]) == want:
                    text = mark + lead[1].lstrip()
                    done = True
            trimmed.append((text, glued))
        parts = trimmed
    out = [(text, glued) for text, glued in parts
           if not (dedupe and want and ownertext.TRIGGER not in text and not _email_part(text)
                   and _norm(text) == want)]
    return _join(head, out)


def buttons(rid: int, always: bool = False, *, more: str = "", decide: bool = True, verb: str = "Run", edit: bool = False,
            draft: bool = False, no: str = "", person: bool = False) -> list:
    """The card's buttons, one row: the write the action performs (gate/writekinds.py), Edit, Skip (Always allow
    when offered), then More when part of the card is folded ("Hide" folds it again). An ask that needs his words
    (decide=False) has no action or Skip. An email card that can be put in his drafts as held (draft=True,
    offers_draft) has Draft right after the write (Send / Draft / Edit / Skip), and its buttons go ROW_MAX to a row,
    the rest on the next row in the same order. A card that asks him about someone else's access (person=True,
    gate/ownaccess.py) is the action for this one time, Always allow, then Skip."""
    from .cardtemplates import ALWAYS, DRAFT, EDIT, HIDE, SKIP
    row = []
    if decide and person:
        row = [{"text": verb, "callback_data": f"ask:{int(rid)}:yes"},
               {"text": ALWAYS, "callback_data": f"ask:{int(rid)}:always"},
               {"text": SKIP, "callback_data": f"ask:{int(rid)}:no"}]
    elif decide:
        row = [{"text": verb, "callback_data": f"ask:{int(rid)}:yes"}]
        if draft and verb != DRAFT:
            # The owner's rule (2026-12-12): Draft is an option for emails.
            row.append({"text": DRAFT, "callback_data": f"ask:{int(rid)}:draft"})
        if edit:
            row.append({"text": EDIT, "callback_data": f"ask:{int(rid)}:edit"})
        # Skip, never No (gate/writekinds.py): the write's own name, Edit, then Skip.
        row.append({"text": SKIP if no in ("", "No") else no, "callback_data": f"ask:{int(rid)}:no"})
        if always:
            # Remembers this tool and kind of call, or this kind of message to exactly these people
            # (alwaysrules.py); never offered for merges, deploys, deletes, access, spending or settings.
            row.append({"text": ALWAYS, "callback_data": f"ask:{int(rid)}:always"})
    if more:
        row.append({"text": more, "callback_data": f"ask:{int(rid)}:{'less' if more == HIDE else 'more'}"})
    from .. import telegram
    return telegram.fit_rows([row]) if row else []


def offers_draft(req: Any) -> bool:
    """Whether the card for this ask carries a Draft button: an open ask holding an email send that
    referent.draft_call can turn into an exact draft on the same connection. Not a held call that
    is itself a draft (its verb already reads "Save draft"), not anything that is not an email, not
    an email no draft can hold exactly (draft_call gives a reason)."""
    if req is None:
        return False
    status = getattr(req, "status", None) or {}
    c = status.get("confirm") or {}
    if not c.get("tool") or getattr(req, "state", "") == "drafted":
        return False
    try:
        from . import draftcopy
        return not draftcopy.why_not(req, c)
    except Exception:
        logger.debug("[cards] #%s draft button check failed", getattr(req, "id", 0), exc_info=True)
        return False


def compact_buttons(markup: Any) -> list:
    """The same buttons at rest without Always allow: it goes behind More."""
    from .. import telegram
    kept = [b for row in markup or [] for b in row
            if (_DATA_RE.match(str(b.get("callback_data") or "")) or [None, None, ""])[2] != "always"]
    return telegram.fit_rows([kept]) if kept else []


def at_rest(markup: Any, text: str, full: str, rid: int) -> Tuple[list, str, list]:
    """(a held write's buttons at rest, the card More opens, the buttons it opens with or []): the write, Edit, Skip and
    More; Always allow, when it is offered, sits behind More (which then opens the same card when there is nothing more
    to read)."""
    if compact_buttons(markup) == markup or not any(str(b.get("callback_data") or "").endswith(":always")
                                                    for row in markup or [] for b in row):
        return markup, full, []
    row = [b for r in markup for b in r]
    if not any(str(b.get("callback_data") or "").endswith((":more", ":less")) for b in row):
        full = full or text
        row.append({"text": more_label(text), "callback_data": f"ask:{int(rid)}:more"})
    from .. import telegram
    return compact_buttons([row]), full, toggled(telegram.fit_rows([row]), opened=True, label=more_label(text))


def toggled(markup: Any, *, opened: bool, label: str) -> list:
    """The same buttons with the More button swapped for Hide (opened) or back."""
    from . import cardtemplates
    out = []
    for row in markup or []:
        new_row = []
        for b in row:
            m = _DATA_RE.match(str(b.get("callback_data") or ""))
            if m and m.group(2) in ("more", "less"):
                b = {"text": cardtemplates.HIDE if opened else label,
                     "callback_data": f"ask:{m.group(1)}:{'less' if opened else 'more'}"}
            new_row.append(b)
        out.append(new_row)
    return out


def fold(text: str) -> Tuple[str, str]:
    """(the card at rest, the card opened or "" when nothing is folded) for Telegram. A card in the
    action-then-trigger layout carries both (held_card); for any other ask the part before DETAIL
    is the card at rest, whole, and what follows DETAIL is behind the tap."""
    body = _HANDLE_RE.sub("", str(text or "").rstrip()).rstrip()
    rest, full = card_parts(body)
    if rest:
        return rest, full
    rest, detail = ownertext.split_detail(body)
    return rest, (ownertext.unfold(body).strip() if detail else "")


def more_label(rest: str = "") -> str:
    from .cardtemplates import MORE
    return MORE


def access_used(req: Any) -> str:
    """What someone else's request may read and use, for its opened card: never said as the work itself (cardspec
    "permissions"). "" for an ask that has none, or whose question is the access."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    scopes = list(getattr(req, "scopes", None) or [])
    if not scopes or getattr(req, "state", "") != "pending" or status.get("confirm") or status.get("deferred") or \
            status.get("access_request") or status.get("ask") or status.get("outside_roles") or status.get("owner_deferral"):
        return ""
    from . import schedprop
    return f"It would use: {schedprop.short_labels(scopes)}."


def pointless(card: str) -> str:
    """The card's own line saying its call does not serve the task, or "". Only what the call will
    do is read: never the trigger (someone else's words) or a Why."""
    from .. import telegram
    from . import cardspec
    rest, _full = card_parts(card)
    text = rest or str(card or "")
    blocks = cardspec.blocks_of(text)       # a held write's card: its header and its own block, never the original
    lines = [telegram.visible(text).split("\n", 1)[0]] + [ln for _h, block, _r in blocks for ln in block] if blocks else \
        telegram.visible(text.partition(ownertext.TRIGGER)[0]).splitlines()
    for line in lines:
        if line.startswith("Why:"):
            continue
        if _POINTLESS_RE.search(line):
            return ownertext.one_line(line.strip(), 300)
    return ""


def parse_data(data: str) -> Tuple[Optional[int], str]:
    m = _DATA_RE.match(str(data or ""))
    return (int(m.group(1)), m.group(2)) if m else (None, "")


def deliverable(text: str, rid: int, where: str, *, edit: bool = True,
                always: bool = False, answer: bool = False, options: Any = None, req: Any = None,
                manager: Any = None) -> Tuple[str, Optional[list]]:
    """The ask as it goes out on `where`, and its buttons (render())."""
    shown, markup, _ = render(text, rid, where, edit=edit, always=always, answer=answer, options=options,
                              req=req, manager=manager)
    return shown, markup


def render(text: str, rid: int, where: str, *, edit: bool = True, always: bool = False,
           answer: bool = False, options: Any = None, req: Any = None,
           manager: Any = None) -> Tuple[str, Optional[list], str]:
    """(the ask as it goes out on `where`, its buttons, the card opened for More or "")."""
    shown, markup, more, _ = render_card(text, rid, where, edit=edit, always=always, answer=answer,
                                         options=options, req=req, manager=manager)
    return shown, markup, more


def start_card_text(req: Any) -> str:
    """The start card: the request's name, then what would start in words (cardtemplates.start_words)."""
    from . import cardtemplates, wording
    name = cardtemplates.fill("start", {"request": wording.work_name(getattr(req, "summary", "") or "")})
    what = cardtemplates.start_words(req)
    return f"{name}\n\n{what}" if what else name


def render_card(text: str, rid: int, where: str, *, edit: bool = True, always: bool = False,
                answer: bool = False, options: Any = None, req: Any = None,
                manager: Any = None, more_follow: Optional[List[str]] = None) -> Tuple[str, Optional[list], str, List[str]]:
    """Every ask laid out for delivery (_render_card), then the one last guard of every card: no identifier on its
    text, its opened card, the messages under it or its buttons (gate/cardids.py)."""
    out = guarded(_render_card(text, rid, where, edit=edit, always=always, answer=answer, options=options, req=req,
                               manager=manager, more_follow=more_follow), req, "card")
    if where == "telegram":
        from . import cardspec, ownergate
        kind = cardspec.kind_of(req) if req is not None else ""
        out = (ownergate.card_finished(out[0], kind), out[1], ownergate.card_finished(out[2], kind, opened=True),
               *out[3:])
    if more_follow:
        from . import cardids
        more_follow[:] = [cardids.guard(x, req, where="card") if isinstance(x, str) else x for x in more_follow]
    return out


def _render_card(text: str, rid: int, where: str, *, edit: bool = True, always: bool = False,
                 answer: bool = False, options: Any = None, req: Any = None,
                 manager: Any = None, more_follow: Optional[List[str]] = None) -> Tuple[str, Optional[list], str, List[str]]:
    """(the ask as it goes out on `where`, its buttons, the card opened for More or "", the
    messages that go right under it: the rest of an email or message too long for one Telegram
    card). `more_follow` (a list) gets the messages that go only when he taps More: the rest of
    what only the opened card cannot hold (someone's long words, a long brief). Every caller that
    sends or stores a card passes it (send_to_approver, rerender, dry_render).

    On Telegram: the card at rest (a bold headline, the action's words when they add something, one
    italic trigger line, every part whole or a kept summary of all of it, never cut) with the
    action's verb, Skip and Edit, plus More when part of it is folded; More opens the whole card,
    the action's exact words and the trigger (who asked, where, their whole words) each once. This
    never calls a model: a summary shown here is the one kept on the ask for exactly that text. An ask that needs his words
    (answer=True) is who asked and where, the question, and their words behind More, with no
    verb or Skip. On iMessage, and any channel without buttons: the whole of it as one text, the
    card opened under the headline, no reply line (a tapback or an inline reply answers it)."""
    from .. import telegram
    body = _HANDLE_RE.sub("", str(text or "").rstrip()).rstrip()
    if always and req is not None:
        from . import sendpress
        if sendpress.held_email(manager, req):
            always = False      # an email is never always allowed: each one is his press of Send on its card
    if answer:
        # A question to him: the question is the card's words, its answers are its buttons. When what
        # started the ask leans on the conversation before it, the kept context sentence is its trigger
        # line at rest and More opens that conversation (nothing changes when it does not).
        trig = {}
        if req is not None and "prepare" not in (getattr(req, "status", None) or {}):
            try:
                trig = trigger(req, manager)
            except Exception:  # noqa: BLE001 - a card is never held back for its context
                trig = {}
        talk = ownertext.TRIGGER + _i(_trigger_line(trig, "", opened=True)) if trig.get("exchange") else ""
        if where != "telegram":
            return plain_quote(ownertext.unfold(body)) + ("\n\n" + plain_card(talk) if talk else ""), None, "", []
        rest, full = fold(body)
        if talk:
            context = context_summary(req, trig)
            full = (full or rest) + "\n\n" + talk
            if context:
                rest += "\n\n" + ownertext.TRIGGER + _i(_trigger_line(trig, "", opened=False, summary=context))
        follow: List[str] = []
        if talk:
            rest, full, follow = split_follow(rest, full, on_more=more_follow)
        opens = bool(full) or bool(more_follow)
        markup = option_rows(rid, options) + buttons(rid, always, more=more_label(rest) if opens else "",
                                                     decide=False, edit=edit)
        return rest, (markup or None), full, follow
    if req is not None and cardtemplates_kind(req) == "suggestion":
        # Something it offers to do on its own: its task, what it would do, why, and Yes / No.
        return offer_card(text, rid, where, req=req)
    if req is not None and (getattr(req, "status", None) or {}).get("confirm_start"):
        # The "start" template: your request's name, then what would start in words, then one Go
        # button, on every surface. Never a bare title (2026-12-15: "Is this done" alone over its
        # buttons said nothing of the work it would start).
        from . import cardtemplates
        go = [[{"text": cardtemplates.verb("start"), "callback_data": f"ask:{int(rid)}:yes"}]]
        return start_card_text(req), (go if where == "telegram" else None), "", []
    from . import readycard as _ready
    if req is not None and (((getattr(req, "status", None) or {}).get("confirm") or {}).get("tool")
                            or _ready.draft_only(req)):
        from . import readycard
        if readycard.marked(req):
            # Work done first for an arriving item: the finished write, built only from its fields and the held
            # call, with the ways it can leave as its buttons, then Edit and Skip (gate/readycard.py).
            shown, markup, full, under = readycard.render(req, rid, where, manager=manager)
            if where != "telegram":
                return shown, None, "", []
            if under:
                # A card about an email always fits one message; the rest of a long reply goes right under it.
                return shown, markup, full, under
            shown, full, follow = split_follow(shown, full, on_more=more_follow)
            return shown, markup, full, follow
    access = (getattr(req, "status", None) or {}).get("access_request") or {} if req is not None else {}
    if access.get("header") and access.get("plan"):
        # An access ask the run filled in (hosttools.request_access): built only from its fields.
        rest, full = access_card(access, req=req, where=where)
        if where != "telegram":
            return rest, None, "", []
        opens = bool(full) and _norm(full) != _norm(rest)
        markup = option_rows(rid, options) + buttons(rid, always, more=more_label(rest) if opens else "",
                                                     decide=True, verb=action_verb(req, rest, held=False), edit=edit,
                                                     person=_person_access(req))
        return rest, (markup or None), (full if opens else ""), []
    from . import approvalcard
    if req is not None and (ownertext.CARD_FULL in body or approvalcard.call_of(req)):
        return _render_held(body, rid, where, req, manager, edit=edit, always=always)
    rest, full = fold(body)
    held = ownertext.CARD_FULL in body or telegram.is_card(body)
    open_ = full or rest
    # A held card's first line is the headline held_card already gave it.
    built = telegram.visible(rest.split("\n", 1)[0]).strip() if ownertext.CARD_FULL in body else ""
    head = built or headline(req, rest, manager=manager)
    if req is not None:
        # The one check every ask passes where it is laid out for delivery, on every surface: a headline
        # that is only a verb, only a filler or has an empty slot is rebuilt from the generic pattern
        # (cardtemplates.checked) and logged with the request; the card still goes out.
        from . import cardtemplates
        fixed = cardtemplates.checked(head, req=req, call=(getattr(req, "status", None) or {}).get("confirm"),
                                      log=not _READ_ONLY.get())
        if fixed != head:
            head = fixed
            if built and full:
                full = _join(head, _blocks(full)[1])
            open_ = full or rest
    if req is not None and "prepare" not in (getattr(req, "status", None) or {}) and ownertext.TRIGGER not in rest:
        trig = trigger(req, manager)
        if trig:
            # Their words, quoted after DETAIL on a plain ask, are the trigger's words: shown once, there.
            base = open_ if held else ownertext.split_detail(body)[0]
            bare = shows_whole(rest, trig.get("words"))      # the card already shows their words whole
            summary = context_summary(req, trig) or (
                stored_summary(req, "trigger", trigger_words(trig)) if trigger_words(trig) and not bare else "")
            rest += "\n\n" + ownertext.TRIGGER + _i(_trigger_line(trig, head, opened=False, summary=summary,
                                                                   bare=bare))
            used = access_used(req)
            open_ = base + ("\n\n" + used if used else "") + "\n\n" + ownertext.TRIGGER + _i(
                _trigger_line(trig, head, opened=True))
            full = open_
    if where != "telegram":
        return plain_quote(opened(head, open_, dedupe=held)), None, "", []
    shown = with_headline(head, rest)
    if not held and req is not None and not ((getattr(req, "status", None) or {}).get("confirm") or {}).get("tool"):
        shown = _keep_first_words(head, rest, shown)
    if held:
        more = full
    else:
        more = opened(head, open_, dedupe=False) if full else ""
        if more and _norm(more) == _norm(shown):
            more = ""                     # nothing is hidden: no button that opens the same card
    # More is offered only when it opens something: a held card that reads the same opened as at
    # rest (a short email whose incoming message is whole at rest) has no More button (the owner's rule,
    # 2026-12-12: no More when it opens nothing new). The opened card is still returned for callers.
    opens = bool(more) and _norm(more) != _norm(shown)
    shown, more, follow = split_follow(shown, more, on_more=more_follow)
    opens = opens or bool(more_follow)
    no = ""
    if req is not None and _saved_text_kind(req):
        # Letting a role read a kept text: Approve / No, nothing to edit and never "always".
        from . import cardtemplates
        always, edit, no = False, False, cardtemplates.NO
    markup = option_rows(rid, options) + buttons(rid, always, more=more_label(shown) if opens else "",
                                                 decide=True, verb=action_verb(req, shown, held=held), edit=edit,
                                                 no=no, person=_person_access(req))
    return shown, (markup or None), more, follow


# The yes button of a card laid out from its text alone, by the kind of write its phrase names (writekinds.WOULD).
_KIND_VERB = {"reply": "Send", "message": "Send", "submit": "Submit", "merge": "Merge", "save": "Save", "share": "Share",
              "create": "Create", "post": "Post", "delete": "Delete", "start": "Start"}


def _render_held(body: str, rid: int, where: str, req: Any, manager: Any, *, edit: bool, always: bool
                 ) -> Tuple[str, Optional[list], str, List[str]]:
    """A held write's card as it goes out (render_card): the two layouts held_card made (rest, then opened), else, for a
    text that carries none (a reminder), both laid out now from the request. Its buttons are its record's own
    (gate/approvalcard.py), with Always allow after Skip when it is offered. On a channel with no buttons the opened
    card, as one text."""
    from . import approvalcard, cardrules, cardspec
    from .referent import DRAFTED_LINE
    from .cardtemplates import ALWAYS, MORE
    from .. import telegram
    if not approvalcard.call_of(req):
        # A preview of a call its request does not hold: the button is named by the phrase its block stands under.
        rest, full = card_parts(body)
        from .writekinds import WOULD
        phrase = next(iter(cardspec.blocks_of(rest)), ("",))[0]
        verb = next((v for kind, v in _KIND_VERB.items() if WOULD[kind] == phrase), "Run")
        full = full if _norm(full) != _norm(rest) else ""
        if where != "telegram":
            return plain_card(full or rest), None, "", []
        return rest, buttons(rid, always, more=more_label(rest) if full else "", verb=verb, edit=edit), full, []
    data = approvalcard.data(req, None, manager, where)
    laid, markup, laid_full = cardspec.task_card(data, "telegram", req=req)
    # The two layouts held_card made; any other text (a reminder, a card older code laid out) is laid out now.
    made = ownertext.CARD_FULL in body and (data["settled"] or telegram.visible(body).startswith(cardrules.APPROVAL_NEEDED))
    rest, full = card_parts(body) if made else (no_ids(laid), no_ids(laid_full))
    full = full if full and _norm(full) != _norm(rest) else ""
    if data["settled"]:
        # Made the moment it was held (his own task's draft): the card goes out settled, with no button to tap.
        if where != "telegram":
            return plain_card(full or rest) + "\n\n" + DRAFTED_LINE, None, "", []
        return rest + "\n\n" + DRAFTED_LINE, None, "", []
    if where != "telegram":
        return plain_card(full or rest), None, "", []
    row = [b for r in markup or [] for b in r if b.get("text") != MORE]
    if not edit:
        row = [b for b in row if not str(b.get("callback_data") or "").endswith(":edit")]
    if always and not _saved_text_kind(req):
        row.append({"text": ALWAYS, "callback_data": f"ask:{int(rid)}:always"})
    if full:
        row.append({"text": more_label(rest), "callback_data": f"ask:{int(rid)}:more"})
    return rest, telegram.fit_rows([row]), full, []


def merge_words(req: Any, summary: str, url: str, deploys: bool) -> str:
    """The words of a merge card: what the pull request changes, what merging does, then its link, each under its
    label. With no summary from the coding session, what it changes is the change that was asked for."""
    from . import cardspec
    code = (getattr(req, "status", None) or {}).get("code") or {} if req is not None else {}
    said = " ".join(str(summary or "").split()) or first_sentence(code.get("change")) or \
        " ".join(str(getattr(req, "summary", "") or "").split())
    said = said[:1].upper() + said[1:]
    if said and said[-1] not in ".!?":
        said += "."
    m = re.match(r"^https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)", str(url or ""))
    does = "Puts this on the main branch" + (", then deploys it." if deploys else ". Nothing is deployed by it.")
    rows = [("What it changes", said), ("What merging does", does)]
    if m:
        rows.append(("Pull request", cardspec.link(str(url), f"Number {m.group(2)} on {m.group(1)}")))
    return "\n\n".join([_b(f"{k}:") + " " + v for k, v in rows if v] + merge_lines(req))


def goal_step(req: Any) -> Dict[str, Any]:
    """The goal step a request carries out: {"goal": its id, "title", "step"}; {} for any other request. Its stored
    message is the run's own prompt, so what started it is said from the goal, never from that text."""
    from . import goalwork
    if req is None or not goalwork.from_goal(req):
        return {}
    status = getattr(req, "status", None) or {}
    event = status.get("goal_event") or {}
    if not event and not ownertext.is_internal(getattr(req, "original_message", "")):
        return {}
    title = re.sub(r"^Goal:\s*", "", " ".join(str(getattr(req, "sender_name", "") or "").split()))
    step = " ".join(str((event.get("activity") or {}).get("text") or getattr(req, "summary", "") or "").split())
    return {"goal": goalwork.goal_of(req), "title": title, "step": "" if step.startswith("Goal:") else step}


def goal_parts(req: Any, manager: Any = None) -> List[Tuple[str, str]]:
    """Behind More on a card a goal led to: why (his goal and what it is for), then what the step's run did, in its
    own sentences, with the time it said so; never its prompt or its closing JSON. [(label, words)], [] for any other
    card."""
    step = goal_step(req)
    if not step:
        return []
    from . import cleantext, goals, plainout
    status = getattr(req, "status", None) or {}
    outcome = ""
    try:
        outcome = str((goals.get(manager.store, int(step["goal"])) or {}).get("outcome") or "")
    except Exception:  # noqa: BLE001 - the goal's name alone says why
        logger.debug("[cards] no goal read for #%s", getattr(req, "id", 0), exc_info=True)
    raw = str(status.get("final_status") or getattr(req, "raw_output", "") or "")
    did = cleantext.clean_text(plainout.clean(raw), code=True) or plainout.said(raw)
    did = re.sub(r"(?m)^\s*[-*]\s+", "• ", re.sub(r"\*\*([^*\n]+)\*\*", r"\1", did)).strip()
    why = " ".join(x for x in (f"It is a step of your goal “{step['title']}”." if step["title"] else "",
                               outcome.rstrip(".") + "." if outcome.strip() else "") if x)
    at = short_when(status.get("finished_at")) if status.get("finished_at") else ""
    parts = [("Why", _verbatim(why)), ("What was done" + (f", as of {at}" if at else ""), _verbatim(did))]
    return [(name, words) for name, words in parts if words.strip()]


def merge_lines(req: Any) -> List[str]:
    """The plain lines a merge card carries about what stands in its way: that its branch conflicts with the default
    branch, and what proof is missing and why (proof.card_line). Each leads to its button (merge_buttons)."""
    if req is None:
        return []
    from . import failedwrite, proof
    status = getattr(req, "status", None) or {}
    out = []
    if status.get(failedwrite.CONFLICT):
        out.append("Conflicts with the default branch: it cannot merge until the branch is brought up to date.")
    try:
        line = proof.card_line(req)
    except Exception:  # noqa: BLE001 - a card is never held back for its proof line
        line = ""
    if line:
        out.append(line)
    return out


def merge_buttons(req: Any, rid: int, markup: list) -> list:
    """A merge card's buttons by what its request says: Update and merge in place of Merge when its branch
    conflicts (codework.update_and_merge), and Capture proof right after it when its proof is missing
    (codework.capture_proof). Everything else on the card as it was."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    from . import codework, failedwrite, proof
    if (status.get("confirm") or {}).get("tool") != codework.MERGE_TOOL or getattr(req, "state", "") != "pending":
        return markup
    yes = f"ask:{int(rid)}:yes"
    out = [list(r) for r in markup or []]
    if status.get(failedwrite.CONFLICT):
        for row in out:
            for i, b in enumerate(row):
                if b.get("callback_data") == yes:
                    row[i] = {"text": failedwrite.UPDATE_LABEL, "callback_data": codework.UPDATE_DATA.format(int(rid))}
        yes = codework.UPDATE_DATA.format(int(rid))
    try:
        wanted = bool(proof.missing(req)) and not status.get(codework.CAPTURING_KEY)
    except Exception:  # noqa: BLE001
        wanted = False
    if wanted:
        button = {"text": codework.PROOF_LABEL, "callback_data": codework.PROOF_DATA.format(int(rid))}
        for row in out:
            at = next((i for i, b in enumerate(row) if b.get("callback_data") == yes), None)
            if at is not None:
                row.insert(at + 1, button)
                break
        else:
            out.insert(0, [button])
    from .. import telegram
    # Laid out again over all of them, with the button added: every label whole on a phone.
    return telegram.fit_rows([[b for row in out for b in row]])


def _person_access(req: Any) -> bool:
    """Whether this card asks him about someone else's access and so carries Always allow (gate/ownaccess.py)."""
    if req is None:
        return False
    from . import ownaccess
    try:
        return ownaccess.offer(req) is not None
    except Exception:  # noqa: BLE001 - a card is never held back for its Always allow
        logger.debug("[cards] #%s Always allow not worked out", getattr(req, "id", "?"), exc_info=True)
        return False


WRITE_SHORT = 600      # past this many characters a write's exact words fold behind More (whole there, never cut)


def _access_card(ask: Dict[str, Any], *, req: Any = None, where: str = "telegram") -> Tuple[str, str]:
    """(the card at rest, the card opened for More or "") of an access ask the run filled in, built only from its
    fields in a fixed order: the header, the source line, the numbered plan, the write exactly as it will go out
    (who or where it goes, the subject, the exact words, the attachments), then what access is asked for by its
    label. No other sentence. Long words of a write are whole behind More."""
    from . import cardrules, cardtemplates
    from .scopes import ASK, LABELS
    head = no_ids(cardtemplates.checked(ownertext.one_line(str(ask.get("header") or "")), req=req, kind="access",
                                        log=not _READ_ONLY.get(), body=" ".join(ask.get("plan") or [])))
    source = no_ids(ownertext.one_line(str(ask.get("source") or "")))
    steps = cardrules.numbered([no_ids(ownertext.one_line(str(x))) for x in (ask.get("plan") or [])],
                               room=CARD_ROOM // 2)
    names = list(ask.get("uncovered") or ask.get("scopes") or [])
    labels = ", ".join(ASK.get(n) or LABELS.get(n, n) for n in names).replace("\u2014", ":")
    access = f"{ICONS['access']} {labels}" if labels else ""
    w = ask.get("write") if isinstance(ask.get("write"), dict) else None
    lines: List[str] = []
    content = ""
    if w and str(w.get("action") or "").lower() == "send" and str(w.get("content") or "").strip():
        # An email or message the access ends in: laid out like an email (gate/emailcard.py), as it will go out.
        from . import emailcard
        files = [ownertext.one_line(str(a)) for a in (w.get("attachments") or []) if str(a).strip()]
        clip = ("📎 " + ", ".join(files)) if files else ""
        msg = emailcard.message(to=str(w.get("target") or ""), subject=w.get("subject") or "", body=w.get("content"))
        from . import cardspec
        mail = cardspec.email_lines(msg, where, draft=True, limit=email_room(head, source, steps, access))
        trig = (ownertext.TRIGGER + _i(f"{cardtemplates.TRIGGER_MARK} {source}")) if source and where == "telegram" else \
            (f"{cardtemplates.TRIGGER_MARK} {source}" if source else "")
        first = _b(head) if where == "telegram" else head
        rest = "\n\n".join(p for p in (first, trig, steps, mail, clip, access) if p)
        return rest, ""
    if w:
        to = ownertext.one_line(str(w.get("target") or ""))
        lines.append(f"To: {to}" if to else "")
        if str(w.get("subject") or "").strip():
            lines.append(f"Subject: {ownertext.one_line(str(w['subject']))}")
        content = str(w.get("content") or "").strip()
        lines = [x for x in lines if x]
    files = [ownertext.one_line(str(a)) for a in ((w or {}).get("attachments") or []) if str(a).strip()]
    clip = ("📎 " + ", ".join(files)) if files else ""
    if where != "telegram":
        write = "\n".join(lines + ([plain_quote(content)] if content else []) + ([clip] if clip else []))
        return "\n\n".join(p for p in (head, f"{cardtemplates.TRIGGER_MARK} {source}" if source else "", steps,
                                         write, access) if p), ""
    trig = (ownertext.TRIGGER + _i(f"{cardtemplates.TRIGGER_MARK} {source}")) if source else ""

    def write_part(whole: bool) -> str:
        if not w:
            return ""
        shown = lines + ([_q(content, expandable=len(content) > WRITE_SHORT)] if content and
                         (whole or len(content) <= WRITE_SHORT) else [])
        return "\n".join(shown + ([clip] if clip else []))
    rest = "\n\n".join(p for p in (_b(head), trig, steps, write_part(False), access) if p)
    full = "\n\n".join(p for p in (_b(head), trig, steps, write_part(True), access) if p)
    return rest, (full if full != rest else "")


def _saved_text_kind(req: Any) -> bool:
    """Whether this ask holds a call that lets a role read a kept text (or takes that back)."""
    from . import savedtexts
    return str(((getattr(req, "status", None) or {}).get("confirm") or {}).get("tool") or "") == savedtexts.SHARE_TOOL


def _offers_card(offers: List[Dict[str, Any]], rid: int, where: str, *, req: Any = None,
                open_ids: Optional[set] = None) -> Tuple[str, Optional[list], str, List[str]]:
    """Several offers that came up together, as one card: each a suggested task laid out by the one builder
    (cardspec.offers_card: its own header, source line and original), then a button per offer (named by its write
    and its task) and one Skip for all of them, and More for each one's steps. `open_ids`: only those offers keep a
    button (after a tap on one of them). An offer about an email is never on it: its response is in its own card's
    body (suggestions._deliver sends it alone)."""
    from . import cardspec, cardtemplates, replydraft, replystyle, writekinds
    if any(replydraft.offer_rests_on_email(o) for o in offers):
        replydraft.require(None, "offers card", ",".join(str(o.get("id") or "") for o in offers))
    datas = []
    for o in offers:
        rec = {**o, "would_do": o.get("would_do") or o.get("text") or "", "why_now": o.get("why_now") or o.get("why")}
        d = offer_data(rec, rid, where, req=None)
        d["actions"] = [a for a in d["actions"] if a] + [offer_title(SimpleNamespace(
            status={}, summary=f"Suggestion: {o.get('text') or ''}"))]
        # More unfolds each one's steps and what it would do (an offer on such a card keeps no task of its own).
        d["more"] = d.get("more") or ownertext.one_line(str(o.get("text") or ""), 600)
        datas.append(d)
    titles = [cardspec.task_header(d, req).split(": ", 1)[-1] for d in datas]

    def action_of(o: Dict[str, Any]) -> str:
        actions = writekinds.record_buttons(o, rid)
        return actions[0]["text"] if actions else ""
    rows = [[{"text": f"{action_of(o)}: {replystyle.short_label(t)}", "callback_data": f"ask:{int(rid)}:o{i}"}]
            for i, (o, t) in enumerate(zip(offers, titles))
            if (open_ids is None or int(o.get("id") or 0) in open_ids) and action_of(o)]
    shown, markup, full = cardspec.offers_card(datas, rid, where, req=req, rows=rows)
    if where != "telegram":
        return shown, None, "", []
    if not rows and open_ids is not None:
        markup = None
    return shown, markup, full, []


# -- the guard: no identifier on any card (gate/cardids.py) --------------------------------------------------------

def guarded(out: Any, req: Any = None, where: str = "card") -> Any:
    """A renderer's result with no identifier left in its text or its buttons: (text, ...) tuples, plain text."""
    from . import cardids
    if isinstance(out, str):
        return cardids.guard(out, req, where=where)
    if not isinstance(out, tuple):
        return out
    fixed = []
    for i, part in enumerate(out):
        if isinstance(part, str):
            fixed.append(cardids.guard(part, req, where=where))
        elif isinstance(part, list) and part and all(isinstance(r, list) for r in part):
            fixed.append(cardids.guard_markup(part, req))
        elif isinstance(part, list) and i == len(out) - 1:
            fixed.append([cardids.guard(x, req, where=where) if isinstance(x, str) else x for x in part])
        else:
            fixed.append(part)
    return tuple(fixed)


def offer_card(text: str, rid: int, where: str, *, req: Any = None) -> Tuple[str, Optional[list], str, List[str]]:
    """An offer as it goes out (_offer_card), with no identifier on it."""
    return guarded(_offer_card(text, rid, where, req=req), req, "offer card")


def suggestion_card(offer: Dict[str, Any], rid: int, where: str, *, req: Any = None
                    ) -> Tuple[str, Optional[list], str, List[str]]:
    """A suggestion's card (_suggestion_card), with no identifier on it."""
    return guarded(_suggestion_card(offer, rid, where, req=req), req, "offer card")


def offers_card(offers: List[Dict[str, Any]], rid: int, where: str, *, req: Any = None,
                open_ids: Optional[set] = None) -> Tuple[str, Optional[list], str, List[str]]:
    """Several offers as one card (_offers_card), with no identifier on it."""
    return guarded(_offers_card(offers, rid, where, req=req, open_ids=open_ids), req, "offer card")


def access_card(ask: Dict[str, Any], *, req: Any = None, where: str = "telegram") -> Tuple[str, str]:
    """An access ask's card (_access_card), with no identifier on it."""
    return guarded(_access_card(ask, req=req, where=where), req, "access card")


def cardtemplates_kind(req: Any) -> str:
    """The template kind of an ask with no held call to read (cardtemplates.kind_of)."""
    from . import cardtemplates
    try:
        return cardtemplates.kind_of(req, {})
    except Exception:  # noqa: BLE001 - an ask is never held back for its kind
        return ""


RULE_MARK = "Sent · always allowed: "


def rule_notice(card: str, rid: int, where: str, rule_label: str, *, req: Any = None,
                manager: Any = None) -> Tuple[str, List[str]]:
    """A held message that went out under a send rule (alwaysrules.py), as he is told it: the card it
    would have been, laid out by the same renderer (its words whole, never cut or summarized), marked
    as sent under the rule. (the first message, the messages right under it). The caller adds the
    one button that removes the rule; no verb, Skip or Edit, since nothing waits for him."""
    from . import cardrules
    shown, _markup, _more, follow = render_card(card, rid, where, edit=False, req=req, manager=manager)
    shown = shown.replace(cardrules.APPROVAL_NEEDED, "", 1)       # nothing is asked: it went out
    mark = RULE_MARK + ownertext.one_line(rule_label)
    return shown + "\n\n" + (_i(mark) if where == "telegram" else mark), follow


def _cut_at(text: str, units: int) -> int:
    """Where to break `text` so the part before it is at most `units` UTF-16 units: at a blank line,
    else a line break, else a space, in the second half of the room; a hard break only when the
    words leave no other place. Nothing is dropped and no "…" is added."""
    from .. import telegram
    room = text[:max(0, units)]
    while room and telegram._u16(room) > units:
        room = room[:-1]
    if len(room) >= len(text):
        return len(text)
    for sep in ("\n\n", "\n", " "):
        at = room.rfind(sep)
        if at > len(room) // 2:
            return at
    return len(room)


def _pieces(text: str, units: int) -> List[str]:
    """`text` as whole consecutive pieces of at most `units`, broken as _cut_at does."""
    out: List[str] = []
    rest = text
    while rest:
        at = _cut_at(rest, units) or len(rest)
        piece, rest = rest[:at].rstrip(), rest[at:].lstrip(" \n")
        if piece:
            out.append(piece)
    return out


def split_follow(shown: str, more: str = "", *, on_more: Optional[List[str]] = None) -> Tuple[str, str, List[str]]:
    """A card too long for one Telegram message (with room for an outcome line), split so every part
    stays whole: the card keeps its layout and, of each part kept whole (an email, a message, an
    agent's brief, someone's words) that does not fit, its first part; the rest of it goes, word for
    word, in messages right under the card. The longest such part gives way first; nothing on the
    card is cut and nothing is said twice (a part shown at rest as a view of the opened one is split
    at the same place).

    Two kinds of rest: what the card AT REST cannot hold (a long email or message he approves) is
    returned and goes with the card, at the same place at rest and opened; what only the OPENED card
    cannot hold (someone's long words, a long brief, which are not at rest) is put in `on_more`
    and goes only when he taps More (askcard._tap); every caller that sends a card passes that list.
    Cards that fit come back as they are. A card laid out as data (card_view: one page, no message
    size) is never split: it comes back whole."""
    from .. import telegram
    if _WHOLE.get():
        return shown or "", more, []
    b0, b1 = telegram.EMAIL
    pattern = re.compile(re.escape(b0) + "([^" + re.escape(b1) + "]*)" + re.escape(b1))
    size = lambda t: telegram._u16(telegram.visible(t))
    over = lambda face: (size(face) - CARD_ROOM) if face else 0
    wrap = lambda x: b0 + x + b1
    faces = [shown or "", more or ""]
    follow: List[str] = []
    later: List[str] = []
    done: set = set()

    def keep(card: str, whole: str, kept: str) -> str:
        if wrap(whole) not in card:
            return card
        if kept:
            return card.replace(wrap(whole), wrap(kept), 1)
        before, _, after = card.partition(wrap(whole))     # no room on the card: all of it below
        return (before.rstrip("\n") + ("\n\n" + after.lstrip("\n") if after.strip() else "")).rstrip()

    def split(sizing: List[int], *, at_rest: bool) -> bool:
        parts = [m.group(1) for i in sizing if over(faces[i]) > 0 for m in pattern.finditer(faces[i])
                 if m.group(1) and m.group(1) not in done]
        if not at_rest:
            only = [x for x in parts if wrap(x) not in faces[0]]
            parts = only or parts
        if not parts:
            return False
        part = max(parts, key=lambda x: (len(x), "\n" in x))
        if len(part) <= ACTION_SHORT:
            return False            # nothing long to give way: the card goes on, in order (cardspec.continued)
        views = {m.group(1) for f in faces for m in pattern.finditer(f)
                 if m.group(1) and m.group(1) != part and (m.group(1) == _flat(part) or part.endswith(m.group(1)))}
        need = max(over(faces[i]) for i in sizing if any(wrap(x) in faces[i] for x in {part} | views))
        if at_rest and faces[1] and wrap(part) in faces[1]:
            # The same words opened: there they must fit too, once the opened card's own long words
            # (not at rest) have moved to More.
            moving = sum(telegram._u16(m.group(1)) for m in pattern.finditer(faces[1])
                         if wrap(m.group(1)) not in faces[0])
            need = max(need, over(faces[1]) - moving)
        if views:
            need += 64           # a view's own length differs a little from the part's
        at = _cut_at(part, telegram._u16(part) - need - 2)
        head, tail = part[:at].rstrip(), part[at:].lstrip(" \n")
        for view in views:
            kept = (_flat(head) if head else "") if view == _flat(part) else \
                view[:max(0, len(view) - (len(part) - at))].rstrip()
            faces[:] = [keep(f, view, kept) for f in faces]
            done.add(kept)
        faces[:] = [keep(f, part, head) for f in faces]
        done.add(head)
        shown_too = at_rest or wrap(head) in faces[0] or (not head and any(wrap(v) in (shown or "") for v in views))
        (follow if shown_too else later).extend(_pieces(tail, telegram.MAX_LENGTH - 16))
        return True

    for _ in range(12):                  # what the card at rest cannot hold: with the card
        if over(faces[0]) <= 0 or not split([0], at_rest=True):
            break
    for _ in range(12):                  # what only the opened card cannot hold: on More
        if not more or over(faces[1]) <= 0 or not split([1], at_rest=False):
            break
    if max(over(f) for f in faces) > 0:
        logger.warning("[cards] a card is past one Telegram message with nothing left to continue below it")
    if on_more is not None:
        on_more.extend(later)
    return faces[0], faces[1] if more else more, follow


def full_text(text: str) -> str:
    """The whole card for the More tap ("" when nothing is folded), kept on the outbox row: the
    action's exact words and the trigger, each once."""
    return fold(text)[1]


def question_text(manager: Any, req: Any) -> str:
    """The card text for a run's open question: the manager's own wording of it (ask_question_text),
    else the question alone."""
    q = asked_question(req)
    if manager is not None and hasattr(manager, "ask_question_text"):
        try:
            return manager.ask_question_text(req, q)
        except Exception:  # noqa: BLE001
            logger.debug("[cards] #%s question wording failed", getattr(req, "id", 0), exc_info=True)
    return q


def waits_on_answer(req: Any) -> bool:
    """Whether a run is paused on a question to him (the stored deferred ask, not a permission ask):
    the same test the manager uses for "a run's open question" (_question_just_asked)."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    return ((status.get("deferred") or {}).get("kind") == "ask"
            and (status.get("ask") or {}).get("kind") != "permission")


def open_question(req: Any) -> str:
    """The question a run is waiting on him to answer, whole; "" when it waits on none."""
    if not waits_on_answer(req):
        return ""
    status = getattr(req, "status", None) or {}
    q = (status.get("ask") or {}).get("question") or ((status.get("deferred") or {}).get("input") or {}).get("question")
    return " ".join(str(q or "").split())


def permission_question(req: Any) -> bool:
    """A run's own yes-or-no question to him (the ask tool, kind "permission"), with no held call it is about.
    Its card is that question with its own answers as buttons, like any question (laid_out_as_question): on
    2026-12-15 one went out as only the request's name over Allow / Skip, its question and its own two
    answers nowhere on the card."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    ask = status.get("ask") or {}
    return (ask.get("kind") == "permission" and bool(" ".join(str(ask.get("question") or "").split()))
            and not (status.get("confirm") or {}).get("tool"))


def laid_out_as_question(req: Any) -> bool:
    """Whether the card for this ask is a question: its words are the question, its buttons the question's own
    answers (render_card with answer=True). Every question a run asks him, yes-or-no ones included."""
    return wants_words(req) or permission_question(req)


def asked_question(req: Any) -> str:
    """The question the card for this ask puts to him, whole; "" when it is not a question."""
    q = open_question(req)
    if q or not permission_question(req):
        return q
    return " ".join(str(((getattr(req, "status", None) or {}).get("ask") or {}).get("question") or "").split())


def wants_words(req: Any) -> bool:
    """An ask answered with his words, not a yes (a run's question, a goal's choice). A run paused on a
    question is asked that question even when a step of it is also held: on 2026-12-12 a card read only
    a short "Run — ..." line over Run / Skip / Edit, built from a held step that only lists
    things, while the run was waiting on him to choose between options; the question was not on
    the card at all."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    if waits_on_answer(req):
        return True
    if (status.get("confirm") or {}).get("tool"):
        return False
    if status.get("goal_ask"):
        return True
    ask = status.get("ask") or {}
    return bool(ask or (status.get("deferred") or {}).get("kind") == "ask") and ask.get("kind") != "permission"


# ---------------------------------------------------------------------------------------------
# outcome on the card, and the tap
# ---------------------------------------------------------------------------------------------

def _card_row(manager: Any, rid: int) -> Optional[Dict[str, Any]]:
    try:
        return manager.store.newest_card(int(rid))
    except Exception as exc:
        logger.debug("[cards] no card lookup for #%s: %s", rid, exc)
        return None


def _base_text(row: Dict[str, Any]) -> str:
    from .. import telegram
    parts = telegram.chunks(str(row.get("text") or ""))
    return parts[-1] if parts else ""


async def settle(manager: Any, rid: int, line: str) -> bool:
    """Show an ask's outcome on its newest Telegram card and drop the buttons. True when the card
    was there and now shows it (the caller then sends no separate text)."""
    row = _card_row(manager, rid)
    if not row or not row.get("provider_message_id"):
        return False
    m = re.match(r"^tg:(-?\d+):(\d+)$", str(row["provider_message_id"]))
    if not m:
        return False
    from .. import telegram
    from . import cardspec
    try:
        await telegram.edit_message(m.group(1), m.group(2), cardspec.settled(_base_text(row), cardspec.outcome_of(line))
                                    + "\n\n" + ownertext.one_line(line))
    except Exception as exc:
        logger.warning("[cards] #%s card could not be updated: %s", rid, type(exc).__name__)
        return False
    settled = getattr(manager, "_cards_settled", None)
    if settled is None:
        settled = manager._cards_settled = {}
    settled[int(rid)] = time.time()
    return True


# What the owner's tap may answer on an ask posted in a group: an answer, the write, Draft or Skip, opening and folding.
# Edit (his next message there is the change) and Always allow are his own chat's.
GROUP_CHOICES = re.compile(r"^(?:o[0-3]|yes|no|draft|more|less|w_[a-z_]{2,12})$")


def schedule_card(manager: Any, rid: int, text: str, *, group: bool
                  ) -> Tuple[str, Dict[str, Any], List[str], List[str]]:
    """A scheduled run's held call, asked on its schedule's own Telegram chat (manager.send_schedule_notice): the
    card laid out as every other ask card is (render_card), with its buttons, so a tap answers it (the owner's rule,
    2026-12-12 and 2026-12-21: every ask comes with its buttons). In a group (`group`) the card carries no Edit and
    no Always allow, and is marked as posted there, so only his own tap on it counts (groupask.tap_allowed).
    Returns (the card's words, the meta it goes with, the messages that go right under it, the ones that go before it:
    a card too long for one message, whose buttons are on its last)."""
    from . import cardspec
    req = manager.store.get_request(int(rid))
    if req is None:
        return text, {}, [], []
    held = bool(((getattr(req, "status", None) or {}).get("confirm") or {}).get("tool"))
    answer = laid_out_as_question(req)
    options = options_of(req) if answer else None
    shown, markup, full, follow = render_card(text, int(rid), "telegram", edit=held and not group, always=False,
                                              answer=answer, options=options, req=req, manager=manager)
    if not markup:
        return text, {}, [], []
    if held and not group and not answer:
        # The same check as every card (gate/cardspec.py). In a group it carries no Edit, so it is not held to that rule.
        shown, markup, _files = cardspec.checked(manager, req, shown, markup, None)
    *before, shown = cardspec.continued(shown)
    meta: Dict[str, Any] = {"telegram_buttons": markup, "card_for": f"#{int(rid)}", "card_hash": card_hash(req)}
    if options:
        meta["ask_options"] = [str(o) for o in options][:4]
    if full:
        meta["card_more"] = full
    if group:
        meta["group_ask"] = True
    return shown, meta, list(follow or []), before


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """One button tap. Counts only from the verified owner, in his own one-to-one chat with the bot,
    on the newest card of an ask that is still open and still holds exactly what the card shows;
    then it is the same decision as "#N yes" / "#N no", once. What the decision says back to him
    is a reply to the tap, so it comes on Telegram (ownerroute)."""
    from . import ownerroute
    owner_tap = (str(t.get("from_id") or "") == str(getattr(manager, "approver_telegram_id", "") or "").strip()
                 and t.get("chat_type") == "private")
    token = ownerroute.begin_turn("telegram" if owner_tap else None)
    try:
        out = await _tap(manager, t)
    finally:
        ownerroute.end_turn(token)
    if out.get("result") in ("approved", "rejected", "answered", "drafted", "editing"):
        # Answered on Telegram: the console's card for it closes (its pages refresh on this hint).
        try:
            from ..console import events
            events.publish("request.state_changed", {"id": parse_data(t.get("data") or "")[0],
                                                     "decision": out.get("result")})
        except Exception:  # noqa: BLE001 - the tap is done; the console also re-reads on its own
            logger.debug("[cards] no console hint for a tap", exc_info=True)
    return out


async def _tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    from .. import telegram

    async def say(text: str) -> None:
        try:
            await telegram.answer_tap(t["id"], text)
        except Exception as exc:
            logger.warning("[cards] could not acknowledge a tap: %s", type(exc).__name__)

    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    in_group = str(t.get("chat_type") or "") in ("group", "supergroup")
    if in_group:
        # An ask posted in a group (a question about his own request, gate/groupask.py; a scheduled run's held
        # call, schedule_card): only his own tap counts, on a button that message offers. Anyone else's tap is
        # refused with one short line, shown to that person alone; nothing changes and nothing shows in the chat.
        from . import groupask
        posted = manager.store.outbox_by_provider_id(f"tg:{t.get('chat_id')}:{t.get('message_id')}")
        _, picked = parse_data(t.get("data") or "")
        offered = groupask.card_meta(posted)
        shown = [b for rows in (offered.get("telegram_buttons") or [], offered.get("card_more_buttons") or [])
                 for row in rows for b in row]
        if not groupask.tap_allowed(owner, t, posted):
            logger.info("[cards] a tap on a group ask from another account was refused (message %s)",
                        t.get("message_id"))
            await say("Only the owner can answer this." if str(t.get("from_id") or "") != owner else "")
            return {"result": "refused"}
        fold = lambda d: re.sub(r":less$", ":more", str(d or ""))  # noqa: E731 - More and its Hide are one button
        if not GROUP_CHOICES.match(picked) or not any(fold(b.get("callback_data")) == fold(t.get("data"))
                                                      for b in shown):
            await say("")
            return {"result": "refused"}
    elif not owner or str(t.get("from_id") or "") != owner or t.get("is_bot"):
        logger.warning("[cards] refused a tap from a non-owner account on message %s", t.get("message_id"))
        await say("Only the owner can answer this.")
        return {"result": "refused"}
    elif t.get("chat_type") != "private" or str(t.get("chat_id") or "") != owner:
        await say("Asks are answered only in your own chat.")
        return {"result": "refused"}
    rid, choice = parse_data(t.get("data") or "")
    if rid is None:
        await say("That button is not an ask.")
        return {"result": "unknown"}
    row = manager.store.outbox_by_provider_id(f"tg:{t['chat_id']}:{t['message_id']}")
    try:
        meta = json.loads((row or {}).get("meta_json") or "{}")
    except ValueError:
        meta = {}
    carried = [int(x) for x in (meta.get("card_asks") or []) if str(x).isdigit() or isinstance(x, int)]
    if not row or (int(meta.get("ask_request_id") or 0) != rid and rid not in carried):
        await say("This is not an open ask.")
        return {"result": "unknown"}
    if meta.get("card_asks"):
        # A card that carries more than one ask (the work's write beside its reply, gate/readycard.py): a tap settles
        # its own ask; the buttons of the others still open stay on the card.
        t = {**t, "_keep_from": (manager, list(meta.get("telegram_buttons") or []), rid, int(row.get("id") or 0), meta)}
    req = manager.store.get_request(rid)
    if req is None:
        await say("This ask no longer exists.")
        return {"result": "unknown"}
    newest = _card_row(manager, rid)
    stale = (newest is not None and int(newest.get("id") or 0) != int(row.get("id") or 0)) or (
        req.state == "pending" and meta.get("card_hash") and meta["card_hash"] != card_hash(req))
    # The card as it was sent, not Telegram's plain copy of it.
    # (outbox_by_provider_id does not carry the text; the newest card row does, and is this one.)
    if newest is None and rid in carried:
        newest = manager.store.newest_card(int(meta.get("ask_request_id") or 0))
        stale = newest is not None and int(newest.get("id") or 0) != int(row.get("id") or 0)
    t = {**t, "text": str((newest or {}).get("text") or row.get("text") or "") or t.get("text") or ""}
    if stale:
        await say("A newer card replaced this one. Nothing was done.")
        await _edit_tapped(t, "Replaced by a newer card. Nothing was done.")
        return {"result": "stale"}
    if choice in ("more", "less") and (req.status or {}).get("suggestion_id"):
        from . import suggestions as _sg
        if _sg.needs_response(req):
            # An offer about an email from before every email offer carried its response: the response is written
            # first and the card comes again with it in its body and its draft attached; else the notice says so.
            await say("")
            if await _sg.ensure_response(manager, rid):
                await _sg.reissue(manager, rid)
                return {"result": "reissued"}
            return {"result": "not drafted"}
    if choice in ("more", "less"):
        full = str(meta.get("card_more") or "")
        # Opened: the whole card, the trigger in full included. An older card whose trigger was an
        # internal prompt (a reply wrapper) keeps its callback but never shows that trigger.
        if full:
            from . import cleantext, plainout
            plain = plainout.for_owner(full, req)
            if plain != full:
                # A card kept from before its builder left machine text out: what went on under it was that text.
                full, meta = plain, {**meta, "card_more_follow": []}
            head_part, sep, trig_part = full.partition(ownertext.TRIGGER)
            if sep and ("THE MESSAGE THIS REPLIES TO" in trig_part or ownertext.is_internal(telegram.visible(trig_part))):
                full = head_part.rstrip()
            if "THE MESSAGE THIS REPLIES TO" in full:
                full = cleantext.clean_text(full, code=True)
        if not full:
            await say("")
            return {"result": "unknown"}
        rest = str(t.get("text") or "")
        label = more_label(rest)
        markup = toggled(meta.get("telegram_buttons"), opened=choice == "more", label=label)
        if choice == "more" and meta.get("card_more_buttons"):
            markup = list(meta["card_more_buttons"])      # a compact card's other buttons sit behind More
        from . import goals as _goals
        if req.state not in ("pending", _goals.ASKED_STATE, "suggested"):
            markup = [r for r in markup if not any(_DATA_RE.match(str(b.get("callback_data") or ""))
                                                   and (_DATA_RE.match(b["callback_data"]).group(2) in ("yes", "no", "always", "draft")
                                                        or _DATA_RE.match(b["callback_data"]).group(2).startswith("o"))
                                                   for b in r)]
        from .. import telegram as tg
        if choice == "more":
            # An opened card longer than one message (a long brief) goes on right under it, every word (once).
            from . import cardspec
            full, *under = cardspec.continued(full)
            meta = {**meta, "card_more_follow": under + list(meta.get("card_more_follow") or [])}
        try:
            await tg.edit_message(t["chat_id"], t["message_id"], full if choice == "more" else rest, buttons=markup)
        except Exception as exc:
            logger.warning("[cards] #%s could not %s the card: %s", rid, choice, type(exc).__name__)
        if choice == "more":
            await _send_more_follow(manager, req, meta, t)
        await say("")
        return {"result": "opened" if choice == "more" else "folded"}
    from . import cardanswer
    if cardanswer.written(manager, "telegram card", tap_press_id(t), rid):
        # The chat service delivered this very press again: its one event already holds it, so nothing is recorded
        # for it (not even a press of Send) and nothing is carried out again (gate/cardanswer.py).
        fresh = manager.store.get_request(rid) or req
        if fresh.state == "pending":
            await say("")
            return {"result": "duplicate"}
        await say(ownertext.one_line(_no_id(manager.already_text(fresh), rid), 180))
        return {"result": "already"}             # the card is left as its first answer left it
    # Every tap is recorded with the write kind it chose (gate/writekinds.py). A second action button names its write
    # in its data (w_<kind>); it reaches the run the way the first one does.
    named = choice[2:] if choice.startswith("w_") else ""
    if named:
        from . import readycard as _rc
        choice = "draft" if named == "draft" and _rc.marked(req) else "yes"
    if (choice == "yes" and named in ("", "send") and req.state == "pending"
            and meta.get("card_hash") == card_hash(req)):
        # His press of Send on this, the newest card of the ask, showing exactly its held call (checked above: his
        # account, his own chat, this message, not stale): kept with that call. Only this press lets that email go
        # out (gate/sendpress.py); nothing else writes one.
        from . import sendpress
        if sendpress.held_email(manager, req):
            sendpress.record(manager.store, req, surface=sendpress.TELEGRAM_CARD)
    from . import writekinds
    writekinds.record_tap(manager.store, rid, tap_write(req, choice, named), choice=choice)
    if choice == "edit" and (req.status or {}).get("suggestion_id"):
        # A suggestion's task changed before it runs: his next message here is the change (cardedit, suggestions.edit).
        if req.state != "suggested":
            await say("Already resolved.")
            return {"result": "already"}
        manager.store.put_status(req.id, "card_edit_at", time.time())
        await say("Editing")
        # The card stays exactly as it is; the question goes as its own reply on it (gate/editanswer.py).
        from . import editanswer
        await editanswer.ask(manager, req, t)
        return {"result": "editing"}
    from . import readycard
    ready = readycard.marked(req)
    if choice == "edit":
        if req.state != "pending":
            await say("Already resolved.")
            return {"result": "already"}
        if ready:
            readycard.record_tap(manager.store, rid, "edit")
            req = manager.store.get_request(rid) or req
        manager.store.set_state(req.id, "pending", status={**(req.status or {}), "card_edit_at": time.time()})
        await say("Editing")
        # The card stays exactly as it is, text and buttons; the question goes as its own reply on it, so his answer
        # is read with the card still in front of him (gate/editanswer.py).
        from . import editanswer
        await editanswer.ask(manager, req, t)
        return {"result": "editing"}
    if choice == "draft":
        if ready and req.state == "pending":
            readycard.record_tap(manager.store, rid, "draft")
            req = manager.store.get_request(rid) or req
        return await _tap_draft(manager, t, req, say)
    if ready and choice in ("yes", "no"):
        return await _tap_ready(manager, t, req, choice, say, newest or row)
    if choice.startswith("o") and choice[1:].isdigit() and (req.status or {}).get("suggestion_bundle"):
        return await _tap_offer(manager, t, req, int(choice[1:]), say)
    if choice.startswith("o") and choice[1:].isdigit():
        from . import goals
        # The answers the card showed (kept on its row), else the ask's own.
        opts = [str(o) for o in (meta.get("ask_options") or []) if str(o).strip()] or options_of(req)
        idx = int(choice[1:])
        goal_ask = req.state == goals.ASKED_STATE
        if idx >= len(opts) or (req.state != "pending" and not goal_ask):
            await say("This ask is no longer open.")
            return {"result": "unknown"}
        answer = opts[idx]
        started = time.time()
        # His answer, as an inbox event (gate/cardanswer.py): a goal's one question is answered where his typed answer
        # is (goals.decide), a run's question as his words to it (decide_request "answer").
        out = await _answered(manager, req, t, "answer", "answer", text=answer)
        if _transport_only(out):
            await say("")
            return {"result": _transport_only(out)}
        if out.get("ok"):
            await say(ownertext.one_line(answer, 180))
            if float((getattr(manager, "_cards_settled", None) or {}).get(rid, 0)) < started:
                await _edit_tapped(t, answer)
                _mark_settled(manager, rid)
            return {"result": "answered", "answer": answer}
        fresh = manager.store.get_request(rid) or req
        said = str(out.get("error") or out.get("reply") or manager.already_text(fresh))
        await say(ownertext.one_line(said, 180))
        await _edit_tapped(t, said)
        return {"result": "already"}
    started = time.time()
    remembered = None
    if choice == "always" and _person_access(req):
        # Someone else's access: the card's action once, and that access saved for them (gate/ownaccess.py), carried
        # out by the answer's Decide step (gate/cardanswer.py).
        out = await _answered(manager, req, t, "always", tap_write(req, choice, named))
        if _transport_only(out):
            await say("")
            return {"result": _transport_only(out)}
        line = str(out.get("line") or out.get("error") or "")
        await say(ownertext.one_line(line, 180))
        if not out.get("ok") or float((getattr(manager, "_cards_settled", None) or {}).get(rid, 0)) < started:
            await _edit_tapped(t, line)
            if out.get("ok"):
                _mark_settled(manager, rid)
        return {"result": "approved" if out.get("ok") else "already", "line": line}
    # His answer, as one inbox event (gate/cardanswer.py): its Decide step hands it to the run that carries out exactly
    # this. Always remembers the held call's rule there (alwaysrules.add, with its refusals), then approves.
    out = await _answered(manager, req, t, choice, tap_write(req, choice, named))
    if _transport_only(out):
        await say("")
        return {"result": _transport_only(out)}
    if choice == "always":
        if out.get("refused"):
            await say(str(out.get("error") or ""))
            return {"result": "refused"}
        remembered = out.get("remembered")
        choice = "yes"
    if out.get("ok"):
        offer = cardtemplates_kind(req) == "suggestion"
        line = "Started" if choice == "yes" else ("Dismissed" if offer else "Skipped")
        if offer and choice == "yes" and (req.status or {}).get("goal_proposal"):
            line = "Taken on"
        if remembered is not None:
            line = "Always allowed: " + remembered["label"]
        await say(ownertext.one_line(line, 180))
        if float((getattr(manager, "_cards_settled", None) or {}).get(rid, 0)) < started:
            from . import draftcopy
            kept = draftcopy.skip_line(req) if choice != "yes" else ""
            await _edit_tapped(t, kept or (line + ("." if choice == "yes" else ". Nothing was done.")))
            _mark_settled(manager, rid)
        return {"result": "approved" if choice == "yes" else "rejected"}
    fresh = manager.store.get_request(rid) or req
    said = str(out.get("error") or out.get("reply") or manager.already_text(fresh))
    await say(ownertext.one_line(said, 180))
    await _edit_tapped(t, said)
    return {"result": "already"}


# The rest of an opened card's long secondary words, sent under the card on its first More tap: kept
# on the ask (hashes of what was sent) so Hide then More again, a re-layout, a reminder's card or a
# restart never sends the same words twice. Hide does not take them back.
MORE_SENT_KEY = "card_more_sent"


async def _send_more_follow(manager: Any, req: Any, meta: Dict[str, Any], t: Dict[str, Any]) -> None:
    pieces = [str(p) for p in (meta.get("card_more_follow") or []) if str(p).strip()]
    if not pieces or not hasattr(manager, "send_to_approver"):
        return
    key = hashlib.sha256("\n".join(pieces).encode()).hexdigest()[:20]
    fresh = manager.store.get_request(int(req.id)) or req
    sent = [str(x) for x in ((fresh.status or {}).get(MORE_SENT_KEY) or [])]
    if key in sent:
        return
    manager.store.put_status(int(req.id), MORE_SENT_KEY, (sent + [key])[-16:])   # before sending: once
    try:
        await manager.send_to_approver("", kind="approval", ask=int(req.id), follow_on=pieces,
                                       follow_reply_to=str(t.get("message_id") or ""))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[cards] #%s the rest of the opened card was not sent: %s", req.id, type(exc).__name__)


async def _tap_draft(manager: Any, t: Dict[str, Any], req: Any, say: Any) -> Dict[str, Any]:
    """Draft on an email card: exactly what "put this in my drafts" does for that card
    (referent.make_draft: the held email in his drafts as held, read back, the ask settled as
    drafted, the card showing referent.DRAFTED_LINE with its buttons gone). Once: a second tap, or a
    tap on a card already settled, is answered and does nothing. A draft that is not made leaves the
    card and its buttons as they were, and the one line make_draft returns is the answer to the tap.
    Nothing new is sent to him either way."""
    from . import referent
    rid = int(req.id)
    if req.state != "pending":
        await say(_no_id(manager.already_text(req), rid))
        return {"result": "already"}
    started = time.time()
    # Carried out by the answer's Decide step (gate/cardanswer.py): make_draft, and the card given back when it broke.
    out = await _answered(manager, req, t, "draft", "draft")
    if _transport_only(out):
        await say("")
        return {"result": _transport_only(out)}
    line = str(out.get("line") or out.get("error") or "")
    fresh = manager.store.get_request(rid) or req
    await say(ownertext.one_line(_no_id(line, rid), 180))
    if fresh.state != "drafted":
        return {"result": "not drafted"}
    if float((getattr(manager, "_cards_settled", None) or {}).get(rid, 0)) < started:
        await _edit_tapped(t, referent.DRAFTED_LINE)         # make_draft found no card row to settle
    return {"result": "drafted"}


async def _tap_ready(manager: Any, t: Dict[str, Any], req: Any, choice: str, say: Any,
                     card_row: Dict[str, Any]) -> Dict[str, Any]:
    """An option or Skip on a ready card (gate/readycard.py): the option's write is carried out by code from the
    stored call (the same decision as "#N yes"), Skip sends nothing; the tap is recorded with the option chosen.
    An email card older than an hour is checked against its thread first: when a newer message arrived or he
    already replied, nothing is sent and the card comes again saying what changed."""
    from . import draftcopy, readycard
    rid = int(req.id)
    if req.state != "pending":
        await say(_no_id(manager.already_text(req), rid))
        return {"result": "already"}
    if choice == "yes":
        changed = await readycard.check_before_send(manager, req, float(card_row.get("sent_at") or 0))
        if changed:
            readycard.record_tap(manager.store, rid, f"{readycard.tapped_option(req, choice)} (held: thread changed)")
            await say(ownertext.one_line(changed, 180))
            try:
                await rerender(manager, rid)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[cards] #%s the card could not be laid out again: %s", rid, type(exc).__name__)
            return {"result": "changed", "line": changed}
    option = readycard.tapped_option(req, choice)
    readycard.record_tap(manager.store, rid, option)
    started = time.time()
    out = await _answered(manager, req, t, choice, tap_write(req, choice), card="ready")
    if _transport_only(out):
        await say("")
        return {"result": _transport_only(out)}
    if out.get("ok"):
        fresh = manager.store.get_request(rid) or req
        line = readycard.done_line(fresh) if choice == "yes" else readycard.SKIPPED
        await say(ownertext.one_line(line, 180))
        if float((getattr(manager, "_cards_settled", None) or {}).get(rid, 0)) < started:
            kept = draftcopy.skip_line(req) if choice != "yes" else ""
            await _edit_tapped(t, kept or line)
            _mark_settled(manager, rid)
        return {"result": "approved" if choice == "yes" else "rejected", "option": option}
    fresh = manager.store.get_request(rid) or req
    said = str(out.get("error") or out.get("reply") or manager.already_text(fresh))
    await say(ownertext.one_line(said, 180))
    await _edit_tapped(t, said)
    return {"result": "already"}


def tap_write(req: Any, choice: str, named: str = "") -> str:
    """The write kind a tap chose: the write its button named; Skip, Edit, an answer or Always allow otherwise."""
    from . import writekinds
    if named:
        return named
    if choice == "no":
        return "skip"
    if choice in ("edit", "draft"):
        return choice
    if choice.startswith("o") and choice[1:].isdigit():
        bundle = [b for b in ((getattr(req, "status", None) or {}).get("suggestion_bundle") or []) if isinstance(b, dict)]
        idx = int(choice[1:])
        if bundle and idx < len(bundle):
            kinds = offer_actions({"task": "run", **bundle[idx]})
            return kinds[0] if kinds else "start"
        return "answer"
    status = getattr(req, "status", None) or {}
    if isinstance(status.get("offer"), dict) and status.get("suggestion_id"):
        kinds = offer_actions(status["offer"])
        return kinds[0] if kinds else "start"
    call = status.get("confirm") or {}
    if call.get("tool"):
        kind = writekinds.of_call(str(call.get("tool") or ""), call.get("args") or {}, str(call.get("kind") or ""))
        return kind or "run"
    access = status.get("access_request") or {}
    if access:
        return writekinds.access_write(access.get("write")) or "allow"
    return "start" if choice in ("yes", "always") else choice


def _no_id(line: str, rid: int) -> str:
    """A line for him with the ask's number taken out ("#12" reads "it"): no id is shown to him."""
    out = re.sub(rf"#{int(rid)}\b", "it", str(line or ""))
    return out[:1].upper() + out[1:]


async def _tap_offer(manager: Any, t: Dict[str, Any], req: Any, idx: int, say: Any) -> Dict[str, Any]:
    """Yes on one offer of a card that carries several: that offer runs as his own request (suggestions.decide,
    as "#id yes" does); the card keeps a button for each offer still open, and No for them."""
    from . import suggestions
    offers = [b for b in ((req.status or {}).get("suggestion_bundle") or []) if isinstance(b, dict)]
    if idx >= len(offers):
        await say("This ask is no longer open.")
        return {"result": "unknown"}
    kinds = offer_actions({"task": "run", **offers[idx]})
    # That offer runs as his own request (suggestions.decide), from the answer's Decide step (gate/cardanswer.py).
    out = await _answered(manager, req, t, f"o{idx}", kinds[0] if kinds else "start")
    if _transport_only(out):
        await say("")
        return {"result": _transport_only(out)}
    if not out.get("ok"):
        said = str(out.get("error") or out.get("reply") or "Already answered.")
        await say(ownertext.one_line(said, 180))
        return {"result": "already"}
    await say("Started")
    still = {int(r["id"]) for r in suggestions.pending(manager.store)}
    shown, markup, _, _ = offers_card(offers, int(req.id), "telegram", req=req, open_ids=still)
    title = ownertext.one_line(offers[idx].get("title") or offers[idx].get("text") or "", 120)
    started = [ownertext.one_line(o.get("title") or o.get("text") or "", 120) for o in offers
               if int(o.get("id") or 0) not in still and suggestions.get(manager.store, int(o.get("id") or 0)) and
               suggestions.get(manager.store, int(o.get("id") or 0))["status"] == "accepted"]
    from .. import telegram
    try:
        await telegram.edit_message(t["chat_id"], t["message_id"],
                                    shown + "\n\n" + "\n".join(f"Started: {s}." for s in (started or [title])),
                                    buttons=markup or [])
    except Exception as exc:
        logger.warning("[cards] could not update the card of offers: %s", type(exc).__name__)
    return {"result": "approved"}


def tap_press_id(t: Dict[str, Any]) -> str:
    from . import cardanswer
    return cardanswer.tap_press_id(t)


def _origin(t: Dict[str, Any]) -> Dict[str, Any]:
    """Where a tap came from, as the answer event carries it: the surface, his chat, the card's message, who pressed,
    and Telegram's own id for this press (the same press delivered twice is one event)."""
    return {"surface": "telegram card", "chat": f"tg:{t.get('chat_id')}", "message": str(t.get("message_id") or ""),
            "by": f"{_OWNER_FIRST}", "account": str(t.get("from_id") or ""), "press_id": tap_press_id(t)}


async def _answered(manager: Any, req: Any, t: Dict[str, Any], choice: str, option: str, **extra: Any
                    ) -> Dict[str, Any]:
    """His tap, written to the inbox as one answer event, and what its Decide step made of it (gate/cardanswer.py).
    The tap itself carries nothing out."""
    from . import cardanswer
    return await cardanswer.press(manager, cardanswer.fields(req, choice=choice, option=option, origin=_origin(t),
                                                             **extra))


def _transport_only(out: Dict[str, Any]) -> str:
    """The press was the same one again (Telegram delivered it twice) while its first event is still being decided,
    or its answer is still being carried out: nothing to show on the card now. A press delivered again once its event
    was decided is answered as a second press is (gate/cardanswer.py)."""
    if out.get("duplicate") and not out.get("error"):
        return "duplicate"
    return "queued" if out.get("queued") else ""


def _mark_settled(manager: Any, rid: int) -> None:
    """A card his tap answered now shows that answer: a later card for the same request (the run paused again on
    another call) never rewrites it as "Replaced by the newer card below" (manager.send_to_approver). That rewrite
    hid that his own tap had run the first one (2026-12-16)."""
    try:
        settled = getattr(manager, "_cards_settled", None)
        if settled is None:
            settled = manager._cards_settled = {}
        settled[int(rid)] = time.time()
    except Exception:  # noqa: BLE001 - a frozen manager in a test: nothing to keep
        pass


async def _edit_tapped(t: Dict[str, Any], line: str) -> None:
    """The tapped card shows what his tap did. A card about an email whose reply went out says so in its response's
    label ("Reply sent", "Draft saved": gate/cardspec.py). A card that carries more than one ask keeps the buttons of
    the others still open, and keeps what it now shows for the next tap."""
    from .. import telegram
    from . import cardspec
    base = cardspec.settled(_strip_outcome(t.get("text") or ""), cardspec.outcome_of(line))
    text = base + "\n\n" + ownertext.one_line(line)
    keep: list = []
    held = t.get("_keep_from")
    if held:
        manager, rows, tapped, row_id, meta = held
        keep = _open_buttons(manager, rows, tapped)
    try:
        await telegram.edit_message(t["chat_id"], t["message_id"], text, buttons=keep or None)
    except Exception as exc:
        logger.warning("[cards] could not update the tapped card: %s", type(exc).__name__)
        return
    if held and row_id:
        try:
            manager.store.set_outbox_text(int(row_id), text)
            manager.store.set_outbox_meta(int(row_id), {**meta, "telegram_buttons": keep})
        except Exception:  # noqa: BLE001 - the card shows it; the next tap reads Telegram's copy
            logger.debug("[cards] the card's new text was not kept", exc_info=True)


def _open_buttons(manager: Any, rows: list, tapped: int) -> list:
    """The buttons of a card that carries several asks, for the asks other than `tapped` that are still open."""
    out = []
    for row in rows or []:
        kept = []
        for b in row if isinstance(row, list) else []:
            rid, _choice = parse_data(str((b or {}).get("callback_data") or ""))
            if rid is None or rid == int(tapped):
                continue
            other = manager.store.get_request(int(rid))
            if other is not None and other.state == "pending":
                kept.append(b)
        if kept:
            out.append(kept)
    # A card whose reply is settled keeps no Edit or Skip of it.
    return out


def _strip_outcome(text: str) -> str:
    """A card's text as sent. An older card ended with an "#N" line: up to and including it."""
    m = list(re.finditer(r"(?m)^#\d+$", text or ""))
    return (text or "")[:m[-1].end()] if m else (text or "").rstrip()


async def rerender(manager: Any, rid: int) -> Dict[str, Any]:
    """Lay an open ask's newest Telegram card out again in place, as it is built now (a card sent
    before a change to how cards look). Edits only that one message in the owner's own chat and
    its outbox row; sends nothing new. Returns the text at rest and the buttons."""
    from .. import telegram
    row = _card_row(manager, rid)
    req = manager.store.get_request(int(rid))
    if not row or req is None or req.state != "pending":
        return {"error": "no open card"}
    m = re.match(r"^tg:(-?\d+):(\d+)$", str(row.get("provider_message_id") or ""))
    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if not m or not owner or m.group(1) != owner:
        return {"error": "not a card in the owner's chat"}
    from . import approvalcard
    confirm = approvalcard.call_of(req)
    question = waits_on_answer(req) or permission_question(req)
    # Someone else's ask waiting on him (or his own work waiting to start) whose words grew since it was sent:
    # laid out again from the request as it is now (manager.join_waiting_request).
    asked = not confirm.get("tool") and not question and bool(
        (req.status or {}).get("follow_ups") and hasattr(manager, "format_request"))
    if not confirm.get("tool") and not question and not asked:
        return {"error": "not a held write"}
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except ValueError:
        meta = {}
    later: List[str] = []
    if question:
        # A run waiting on his answer: laid out as its question, with the answers as buttons, whatever
        # step of it is also held.
        text = question_text(manager, req)
        options = options_of(req)
        await summarize_trigger(manager, req)
        rest, markup, full, follow = render_card(text, int(rid), "telegram", edit=False, answer=True,
                                                 options=options, req=req, manager=manager, more_follow=later)
        if options:
            meta["ask_options"] = options
    elif asked:
        text = manager.format_request(req)
        await summarize_trigger(manager, req)
        rest, markup, full, follow = render_card(text, int(rid), "telegram", edit=False, req=req, manager=manager,
                                                 more_follow=later)
    else:
        if confirm.get("prepared"):
            from . import prepare
            text = await prepare.ask_text(manager, req, confirm)
        else:
            text = await held_card(manager, req, confirm)
        always = any(b.get("callback_data", "").endswith(":always") for r in (meta.get("telegram_buttons") or []) +
                     (meta.get("card_more_buttons") or []) for b in r)
        rest, markup, full, follow = render_card(text, int(rid), "telegram", always=always, req=req, manager=manager,
                                                 more_follow=later)
    if follow:
        # This edits one message in place and sends nothing new: the rest of a long email is
        # reported back here, never dropped silently.
        logger.warning("[cards] #%s re-laid out; the rest of its email (%d message(s)) is not re-sent", rid, len(follow))
    # The same check as every card that is sent (gate/cardspec.py): a card laid out again in place is one sent.
    from . import cardspec
    try:
        rest, markup, _files = cardspec.checked(manager, req, rest, markup, None)
    except cardspec.ReplyRefused as exc:
        # A card that suggests a reply without its draft or its original is never laid out (gate/cardspec.py).
        return {"error": "reply suggestion refused", "rules": exc.problems}
    except cardspec.CardRefused as exc:
        return {"error": "card refused", "rules": exc.problems}
    carried = cardspec.asks_of(markup, int(rid))
    if carried:
        meta["card_asks"] = carried
    behind: list = []
    if confirm.get("tool") and not question:
        markup, full, behind = at_rest(markup, rest, full, int(rid))
    # A card that goes on over several messages has its buttons on the last one, the message edited here.
    rest = (cardspec.continued(rest) + follow)[-1]
    await telegram.edit_message(m.group(1), m.group(2), rest, buttons=markup)
    meta = {k: v for k, v in meta.items() if k not in ("card_more", "card_more_follow", "card_more_buttons")}
    meta["telegram_buttons"] = markup
    if behind:
        meta["card_more_buttons"] = behind
    if full:
        meta["card_more"] = full
    if later:
        meta["card_more_follow"] = later      # sent on More, once per ask (MORE_SENT_KEY)
    meta["card_hash"] = card_hash(req)
    manager.store.set_outbox_text(int(row["id"]), rest)
    manager.store.set_outbox_meta(int(row["id"]), meta)
    return {"text": telegram.visible(rest), "buttons": markup, "opened": telegram.visible(full),
            "follow": [telegram.visible(f) for f in follow]}


async def dry_render(manager: Any, rid: int, *, reader: Any = None) -> Dict[str, Any]:
    """How an open ask looks as a card on each channel, without sending or saving anything. An ask
    from an email made before its email was kept on it reads the email for this render only. A
    summary already kept on the ask is shown; no new one is written (no model is called)."""
    token = _NO_NEW_SUMMARIES.set(True)
    try:
        return await _dry_render(manager, rid, reader=reader)
    finally:
        _NO_NEW_SUMMARIES.reset(token)


async def _dry_render(manager: Any, rid: int, *, reader: Any = None) -> Dict[str, Any]:
    import copy
    from .. import telegram
    req = manager.store.get_request(int(rid))
    if req is None:
        return {"error": "no such ask"}
    confirm = (req.status or {}).get("confirm") or {}
    if laid_out_as_question(req) and asked_question(req):
        # A run's question (yes-or-no ones included): the question, its own answers as buttons.
        text = question_text(manager, req)
        options = options_of(req)
        later: List[str] = []
        tg, markup, opened_text, follow = render_card(text, req.id, "telegram", edit=False, answer=True,
                                                      options=options or None, req=req, manager=manager,
                                                      more_follow=later)
        im, _ = deliverable(text, req.id, "imessage", edit=False, answer=True, req=req, manager=manager)
        from . import cardspec
        tg = cardspec.as_sent(req, tg, markup)
        return {"telegram": telegram.visible(tg), "telegram_html": telegram.to_html(tg), "buttons": markup,
                "telegram_opened": telegram.visible(opened_text), "imessage": im, "options": options,
                "telegram_follow": [telegram.visible(f) for f in follow],
                "telegram_more_follow": [telegram.visible(f) for f in later]}
    if not confirm.get("tool"):
        return {"error": "not a held write"}
    if confirm.get("prepared"):
        from . import mailquote, prepare
        req = copy.copy(req)
        req.status = copy.deepcopy(req.status)
        await mailquote.attach(req.status.get("prepare") or {}, str(req.status.get("feed_source") or ""),
                               reader=reader)
        text = await prepare.ask_text(manager, req, confirm)
    else:
        text = await held_card(manager, req, confirm)
    later: List[str] = []
    tg, markup, opened_text, follow = render_card(text, req.id, "telegram", req=req, manager=manager, more_follow=later)
    im, _ = deliverable(text, req.id, "imessage", req=req, manager=manager)
    from . import cardspec
    tg = cardspec.as_sent(req, tg, markup)
    if telegram.is_card(tg):
        return {"telegram": telegram.visible(tg), "telegram_html": telegram.to_html(tg), "buttons": markup,
                "telegram_opened": telegram.visible(opened_text),
                "telegram_opened_html": telegram.to_html(opened_text) if opened_text else "", "imessage": im,
                "telegram_follow": [telegram.visible(f) for f in follow],
                "telegram_more_follow": [telegram.visible(f) for f in later]}
    shown, entities = telegram.render(telegram.fit(tg))
    opened, _ = telegram.render(telegram.fit(opened_text))
    return {"telegram": shown, "entities": entities, "buttons": markup, "telegram_opened": opened,
            "imessage": im}


# ---------------------------------------------------------------------------------------------
# the card as data (the console)
# ---------------------------------------------------------------------------------------------
# The owner's rule (2026-12-12): approvals look the same on the console as on Telegram, with the
# console free to lay them out better. The console draws each waiting ask
# from card_view(): the card he has on Telegram (the newest card sent for it; with none sent, the card
# as it would be sent now, built by the same held_card / question_text / render_card), split into its
# parts by the same _blocks the card is laid out with, plus the facts those parts were made from
# (describe, trigger, the buttons). Nothing is cut and nothing is reworded here: every string is the
# card's own. A read never calls a model: a summary or a phrased step shown is the one kept on the ask.

CARD_KINDS = ("email", "message", "calendar", "web", "code", "access", "question", "other")
_DOES = {"yes": "yes", "no": "skip", "edit": "edit", "always": "always", "draft": "draft", "more": "more",
         "less": "more"}
_WEB_TOOL_RE = re.compile(r"playwright|browser|puppeteer|(?:^|_)(?:click|navigate|goto|fill|type|press_key|"
                          r"select_option|file_upload|hover)(?:_|$)", re.I)


def card_kind(req: Any, d: Optional[Dict[str, Any]], tool: str) -> str:
    """What kind of ask a card is, in the console's words (CARD_KINDS)."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    if laid_out_as_question(req):
        return "question"
    if status.get("access_request") or (status.get("ask") or {}).get("kind") == "permission" or \
            ((status.get("deferred") or {}).get("kind") == "access"):
        return "access"
    kind = str((d or {}).get("kind") or "")
    from . import prepare
    if kind == "email":
        return "email"
    if kind in _MESSAGE_KINDS or kind == "reaction":
        return "message"
    if kind == "calendar":
        return "calendar"
    if kind in ("agent", "merge") or str(status.get("feed_source") or "") == prepare.HANDOFF_SOURCE:
        return "code"
    if status.get("held_message"):
        return "message"
    short = str(tool or "").rsplit("__", 1)[-1]
    if tool and (_WEB_TOOL_RE.search(short) or "playwright" in str(tool).lower() or "browser" in str(tool).lower()):
        return "web"
    if re.search(r"(?:^|_)(?:build|code_change|merge_pr|start_agent)(?:_|$)", short):
        return "code"
    return "other"


def whole_options(req: Any, options: Any) -> List[str]:
    """A question's answers whole. The stored answers can be cut at a length (executor keeps the first 40
    characters of each); the run's own call (status.deferred.input.options) keeps them whole, so each
    answer is the whole one it begins. An answer kept nowhere whole stays as it is kept."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    full = ((status.get("deferred") or {}).get("input") or {}).get("options")
    full = [str(o).strip() for o in full if str(o).strip()] if isinstance(full, list) else []
    out = []
    for opt in [str(o) for o in (options or []) if str(o).strip()]:
        out.append(next((f for f in full if f.startswith(opt.strip())), opt))
    return out


def _button_data(markup: Any) -> List[Dict[str, Any]]:
    """The card's buttons as data: each with its Telegram label, what it does (yes / skip / edit /
    draft / always / answer / more), the row it sits on, and for an answer which one."""
    out: List[Dict[str, Any]] = []
    for r, row in enumerate(markup or []):
        for b in row or []:
            _, choice = parse_data(str((b or {}).get("callback_data") or ""))
            if not choice:
                continue
            item: Dict[str, Any] = {"label": str(b.get("text") or ""), "row": r}
            if choice.startswith("o") and choice[1:].isdigit():
                item.update(does="answer", answer=int(choice[1:]))
            elif choice.startswith("w_"):
                item.update(does="yes", write=choice[2:])      # a second action button: its write named
            else:
                item["does"] = _DOES.get(choice, choice)
            out.append(item)
    return out


def _face_parts(face: str) -> Dict[str, Any]:
    """One face of a card (at rest or opened) split as the renderer lays it out (_blocks): its first line,
    the parts under it that are the action (its words, attachments), and its trigger part."""
    from .. import telegram
    face = str(face or "")
    if not face.strip():
        return {"head": "", "action": [], "trigger": ""}
    head, parts = _blocks(face)
    action = [telegram.visible(x).strip("\n") for x, _ in parts if ownertext.TRIGGER not in x]
    trig = next((telegram.visible(x).replace(ownertext.TRIGGER, "").strip("\n") for x, _ in parts
                 if ownertext.TRIGGER in x), "")
    return {"head": telegram.visible(head).strip(), "action": [x for x in action if x.strip()], "trigger": trig}


def _when_at(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)) and value:
        return float(value)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (TypeError, ValueError):
        return None


def _conversation(trig: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The conversation behind More, oldest first, as the opened card lays it out (_exchange_lines): who,
    when, their whole words, whether it is the bot's own line, and which one started the ask."""
    ex = (trig or {}).get("exchange") or []
    first = max(0, len(ex) - (len(trig.get("messages") or []) or 1))
    out = []
    for i, m in enumerate(ex):
        when = short_when(m.get("when")) if m.get("when") else str(m.get("when_text") or "")
        out.append({"who": str(m.get("who") or ""), "when": when, "at": _when_at(m.get("when")),
                    "words": _verbatim(m.get("words") or ""), "bot": bool(m.get("bot")), "started": i == first})
    return out


def _email_data(req: Any, d: Dict[str, Any], args: Dict[str, Any], tool: str, manager: Any) -> Dict[str, Any]:
    """An email card's parts as data: who it goes to (names, as the headline names them), cc, bcc, the
    one line under the subject, the subject, the body exactly as it goes out, attachments."""
    from . import prepare

    def names(value: Any) -> List[str]:
        out = []
        for name, addr in _addresses(value):
            shown = name if name and "@" not in name else ""
            if not shown and addr and manager is not None and hasattr(getattr(manager, "store", None), "name_for_email"):
                try:
                    shown = manager.store.name_for_email(addr) or ""
                except Exception:  # noqa: BLE001
                    shown = ""
            out.append({"name": shown or addr or name, "address": addr})
        return out
    return {"to_name": str(d.get("to_name") or d.get("who") or ""), "to": names(args.get("to") or args.get("recipients")
                                                                            or args.get("to_email")),
            "cc": names(args.get("cc")), "bcc": names(args.get("bcc")), "recipients": str(d.get("recipients") or ""),
            "subject": str(d.get("subject") or ""), "body": email_body(_unmark(d.get("content") or "")),
            "email_kind": str(d.get("email_kind") or "new"), "draft": bool(d.get("draft")),
            "attachments": prepare.attachment_names(args)}


async def _card_source(manager: Any, req: Any) -> Dict[str, Any]:
    """The card for this ask as send_to_approver would lay it out now: (text, answer, options, held,
    always), from the same functions it uses (question_text, held_card / prepare.ask_text, format_request)."""
    from . import alwaysrules
    status = req.status or {}
    held_call = status.get("confirm") or {}
    held = bool(held_call.get("tool"))
    answer = laid_out_as_question(req)
    always = False
    if held and not answer and not status.get("suggestion_id"):
        try:
            always = bool(alwaysrules.offer(held_call["tool"], held_call.get("args") or {}, req=req, manager=manager))
        except Exception:  # noqa: BLE001
            always = False
    options: List[str] = []
    if answer:
        text = question_text(manager, req) if asked_question(req) else str(getattr(req, "prompt", "") or "")
        options = options_of(req)
        text, lifted = lift_options(text)
        options = options or lifted
        held = always = False
    elif held:
        if held_call.get("prepared"):
            from . import prepare
            text = await prepare.ask_text(manager, req, held_call)
        else:
            text = await held_card(manager, req, held_call)
    elif status.get("held_message"):
        from .manager import held_message_card
        text, held = held_message_card(status["held_message"]), True
    elif status.get("access_request") and hasattr(manager, "access_card_text"):
        text = manager.access_card_text(req)
    elif hasattr(manager, "format_request"):
        text = manager.format_request(req)
    else:
        text = str(getattr(req, "summary", "") or "")
    return {"text": text, "answer": answer, "options": options, "held": held, "always": always}


async def card_view(manager: Any, req: Any) -> Dict[str, Any]:
    """One waiting ask as the card he gets on Telegram, as data (the console's Approvals page and the
    Overview's waiting block draw it). Every string is the card's own, whole; no model is called (but once for an
    older email offer stored without its response: its one direct draft)."""
    if (getattr(req, "status", None) or {}).get("suggestion_id"):
        from . import suggestions as _sg
        if _sg.needs_response(req):
            # An older email offer: its response is written once before it is shown (or the notice says it could not).
            if not await _sg.ensure_response(manager, int(req.id)):
                return {"error": "the reply could not be drafted"}
            req = manager.store.get_request(int(req.id)) or req
    t1, t2 = _NO_NEW_SUMMARIES.set(True), _READ_ONLY.set(True)
    try:
        return await _card_view(manager, req)
    finally:
        _NO_NEW_SUMMARIES.reset(t1)
        _READ_ONLY.reset(t2)


async def _card_view(manager: Any, req: Any) -> Dict[str, Any]:
    from .. import telegram
    rid = int(req.id)
    status = req.status or {}
    call = status.get("confirm") or {}
    tool, args = str(call.get("tool") or ""), (call.get("args") or {})
    row = _card_row(manager, rid) if hasattr(getattr(manager, "store", None), "newest_card") else None
    meta: Dict[str, Any] = {}
    if row:
        try:
            meta = json.loads(row.get("meta_json") or "{}") or {}
        except ValueError:
            meta = {}
    built: Dict[str, Any] = {}
    try:
        src = await _card_source(manager, req)

        def lay(whole: bool) -> Tuple[str, list, str, List[str]]:
            later: List[str] = []
            token = _WHOLE.set(whole)
            try:
                b_rest, b_markup, b_full, _ = render_card(src["text"], rid, "telegram", edit=src["held"],
                                                          always=src["always"], answer=src["answer"],
                                                          options=src["options"] or None, req=req, manager=manager,
                                                          more_follow=later)
            finally:
                _WHOLE.reset(token)
            from . import cardspec
            return cardspec.as_sent(req, b_rest, b_markup or []), b_markup or [], b_full, later
        sent_rest = lay(False)[0]                    # as Telegram got it: the first message of a long one
        rest_, markup_, full_, later_ = lay(True)    # whole: what went right under it is part of it here
        built = {"sent": sent_rest, "rest": rest_, "markup": markup_, "full": full_, "later": later_,
                 "options": src["options"], "answer": src["answer"]}
    except Exception:  # noqa: BLE001 - the card he has on Telegram is still shown
        logger.warning("[cards] #%s card not built for the console", rid, exc_info=True)
    unmark = lambda text: re.sub(r"^Waiting — ", "", str(text or ""))       # a reminder's mark is not the card's
    if built:
        # The card as today's renderer lays it out, whenever it can be built: a card sent by older code (an old
        # headline, a quote cut at a length) never survives here. Nothing on Telegram is touched.
        source = "telegram" if row and _norm(unmark(row.get("text"))) == _norm(built["sent"]) else "built"
        rest, markup, full = built["rest"], built["markup"], built["full"]
        options, answer, more_follow = built["options"], built["answer"], built["later"]
    elif row:
        # Only when it cannot be built now: exactly the card he has.
        source = "telegram"
        rest = str(row.get("text") or "")
        full = str(meta.get("card_more") or "")
        markup = meta.get("telegram_buttons") or []
        options = [str(o) for o in (meta.get("ask_options") or []) if str(o).strip()] or options_of(req)
        answer = laid_out_as_question(req)
        more_follow = [str(x) for x in (meta.get("card_more_follow") or [])]
    else:
        raise RuntimeError(f"no card for #{rid}")
    rest = unmark(rest)
    at_rest, opened = _face_parts(rest), _face_parts(full)
    d = describe(req, tool, args, manager=manager, about=call.get("about")) if tool else None
    trig: Dict[str, Any] = {}
    try:
        trig = trigger(req, manager) or {}
    except Exception:  # noqa: BLE001 - a card is never held back for its trigger
        trig = {}
    mark, who, when = _trigger_source(trig) if trig else ("", "", "")
    context = context_summary(req, trig) if trig.get("exchange") else ""
    buttons_ = _button_data(markup)
    kind = card_kind(req, d, tool)
    out: Dict[str, Any] = {
        "id": rid,
        "kind": kind,
        "state": "waiting" if req.state == "pending" else "done",
        "source": source,
        "headline": at_rest["head"],
        "words": at_rest["action"],                       # the action's words at rest, part by part, whole
        "words_opened": opened["action"],                 # the same opened (More), whole
        "trigger_line": at_rest["trigger"],               # the one line under them at rest
        "trigger_opened": opened["trigger"],
        "trigger": ({"mark": mark or "↩", "who": who, "where": str(trig.get("chat") or ""), "when": when,
                     "words": _verbatim(trig.get("words") or ""), "context": context} if trig else None),
        "conversation": _conversation(trig),
        "question": asked_question(req) if answer else "",
        "answers": whole_options(req, options) if answer else [],
        "takes_words": bool(answer),
        "buttons": buttons_,
        "always_allow": any(b["does"] == "always" for b in buttons_),
        "more": bool(full.strip()) and _norm(full) != _norm(rest),
        "more_follow": [telegram.visible(x) for x in more_follow],
        "telegram": {"rest": telegram.visible(rest), "opened": telegram.visible(full)},
        "created_at": req.created_at, "updated_at": req.updated_at,
        "sent_at": float(row.get("sent_at") or 0) if row else None,
        "revised": revised(req),
    }
    if d and d.get("kind") == "email":
        out["email"] = _email_data(req, d, args, tool, manager)
    if d and d.get("kind") == "agent":
        out["brief"] = action_words(d, _unmark(d.get("content") or ""), [])
    if d and kind in ("message",) and str(d.get("content") or "").strip():
        out["message"] = {"to": str(d.get("who") or ""), "words": email_body(_unmark(d.get("content") or ""))}
    held_msg = status.get("held_message") or {}
    if held_msg and "message" not in out:
        out["message"] = {"to": str(held_msg.get("label") or ""), "words": str(held_msg.get("text") or "")}
    return out


async def console_decide(manager: Any, rid: int, choice: str, note: str = "", *, answer: Optional[int] = None
                         ) -> Dict[str, Any]:
    """A console button on a card: exactly what the same Telegram button does (_tap), as the same answer event
    (gate/cardanswer.py), carried out by its Decide step through the same functions: Draft is referent.make_draft for
    that card, Always allow is alwaysrules.add with the same refusals then the same yes, an answer is the run's answer
    (a choice by its number, or his words). The Telegram card then shows the outcome and loses its buttons, as after
    a tap. Returns {"ok", "state", "line", "error"}; an answer still being carried out returns IN_PROGRESS."""
    try:
        return await _console_decide(manager, rid, choice, note, answer=answer)
    except _InProgress:
        return dict(IN_PROGRESS)


async def _console_decide(manager: Any, rid: int, choice: str, note: str = "", *, answer: Optional[int] = None
                          ) -> Dict[str, Any]:
    from . import goals, referent
    req = manager.store.get_request(int(rid))
    if req is None:
        return {"ok": False, "state": "", "line": "", "error": "This ask no longer exists."}
    started = time.time()

    async def settled(line: str) -> None:
        if float((getattr(manager, "_cards_settled", None) or {}).get(int(rid), 0)) < started and line:
            try:
                await settle(manager, int(rid), line)
            except Exception:  # noqa: BLE001
                logger.debug("[cards] #%s console outcome not shown on Telegram", rid, exc_info=True)

    if choice == "draft":
        if req.state != "pending":
            return {"ok": False, "state": req.state, "line": "", "error": _no_id(manager.already_text(req), int(rid))}
        from . import readycard
        if readycard.marked(req):
            readycard.record_tap(manager.store, int(rid), "draft", by="console")
            req = manager.store.get_request(int(rid)) or req
        out = await console_answer(manager, req, "draft", "draft")
        line = str(out.get("line") or out.get("error") or "")
        fresh = manager.store.get_request(int(rid)) or req
        ok = fresh.state == "drafted"
        if ok:
            await settled(referent.DRAFTED_LINE)
        return {"ok": ok, "state": fresh.state, "line": _no_id(line, int(rid)), "error": "" if ok else _no_id(line, int(rid))}
    if choice == "answer":
        opts = options_of(req)
        row = _card_row(manager, int(rid))
        if row:
            try:
                kept = json.loads(row.get("meta_json") or "{}").get("ask_options") or []
            except ValueError:
                kept = []
            opts = [str(o) for o in kept if str(o).strip()] or opts
        opts = whole_options(req, opts)
        if answer is not None:
            if not 0 <= int(answer) < len(opts):
                return {"ok": False, "state": req.state, "line": "", "error": "That answer is not on the card."}
            words = opts[int(answer)]
        else:
            words = " ".join(str(note or "").split())
        if not words:
            return {"ok": False, "state": req.state, "line": "", "error": "an answer needs words"}
        goal_ask = req.state == goals.ASKED_STATE
        if req.state != "pending" and not goal_ask:
            return {"ok": False, "state": req.state, "line": "", "error": "This ask is no longer open."}
        out = await console_answer(manager, req, "answer", "answer", text=words)
        if out.get("ok"):
            await settled(words)
            return {"ok": True, "state": str(out.get("state") or ""), "line": words, "error": ""}
        fresh = manager.store.get_request(int(rid)) or req
        return {"ok": False, "state": fresh.state, "line": "",
                "error": str(out.get("error") or out.get("reply") or manager.already_text(fresh))}
    if choice == "always" and _person_access(req):
        # Someone else's access: the card's action once, and that access saved for them (gate/ownaccess.py).
        out = await console_answer(manager, req, "always", tap_write(req, "always"))
        if out.get("ok"):
            await settled(out["line"])
        return {k: out.get(k, "") for k in ("ok", "state", "line", "error")}
    if choice == "always":
        if req.state != "pending":
            return {"ok": False, "state": req.state, "line": "", "error": manager.already_text(req)}
        out = await console_answer(manager, req, "always", tap_write(req, "always"))
        remembered = out.get("remembered")
        if out.get("refused") or remembered is None:
            return {"ok": False, "state": req.state, "line": "", "error": str(out.get("error") or "")}
        if out.get("ok"):
            line = "Always allowed: " + str(remembered.get("label") or "")
            await settled(line)
            return {"ok": True, "state": str(out.get("state") or ""), "line": line, "error": ""}
        fresh = manager.store.get_request(int(rid)) or req
        return {"ok": False, "state": fresh.state, "line": "",
                "error": str(out.get("error") or out.get("reply") or manager.already_text(fresh))}
    return {"ok": False, "state": req.state, "line": "", "error": f"unknown choice: {choice}"}


async def console_answer(manager: Any, req: Any, choice: str, option: str, *, text: str = "",
                         actor: str = f"{_OWNER_FIRST}") -> Dict[str, Any]:
    """A console button on a request's card, written to the inbox as one answer event (gate/cardanswer.py), and what
    its Decide step made of it. The button itself carries nothing out."""
    from . import cardanswer
    origin = {"surface": "console", "chat": "console", "message": "", "by": actor}
    out = await cardanswer.press(manager, cardanswer.fields(req, choice=choice, option=option, origin=origin,
                                                            text=text))
    if out.get("in_progress"):
        raise _InProgress()
    return out


class _InProgress(Exception):
    """The console's answer is still being carried out (gate/cardanswer.py WAIT_S): its Decide step settles it."""


IN_PROGRESS = {"ok": True, "state": "in progress", "line": "", "error": "", "in_progress": True}


async def console_settle(manager: Any, rid: int, decision: str, note: str, started: float) -> None:
    """After a yes / skip / edit from the console: the Telegram card shows it and loses its buttons, as
    after a tap, when the decision itself did not already settle it."""
    from . import readycard
    req = manager.store.get_request(int(rid))
    ready = readycard.marked(req)
    if ready and decision in ("yes", "no", "edit"):
        readycard.record_tap(manager.store, int(rid), readycard.tapped_option(req, decision), by="console")
    if float((getattr(manager, "_cards_settled", None) or {}).get(int(rid), 0)) >= started:
        return
    from . import approvalcard
    if decision == "edit" and req.state == "pending" and approvalcard.call_of(req):
        return          # its card was laid out again with the changed call, and still waits (gate/heldedit.py)
    line = {"yes": "Started.", "no": "Skipped. Nothing was done.",
            "edit": ("Changed: " + ownertext.one_line(note, 160)) if note else "Changed."}.get(decision, "")
    if ready and decision in ("yes", "no"):
        line = readycard.done_line(req) if decision == "yes" else readycard.SKIPPED
    if line:
        try:
            await settle(manager, int(rid), line)
        except Exception:  # noqa: BLE001
            logger.debug("[cards] #%s console outcome not shown on Telegram", rid, exc_info=True)
