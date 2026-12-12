"""Ask cards: one card per outgoing action, answered with one tap.

Aaron, 2026-12-09, on a colleague's assistant asking for approval on Telegram: "the way [he] has
it is awesome". Every ask that waits on his yes is laid out the same way:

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
* At rest a Telegram card is only its first line and the one-sentence Why, at most REST_LIMIT
  characters (Aaron, 2026-12-10: "it's still wayyy too long"). Everything else (the fields, the
  email, the exact content, an agent's brief) appears only after a tap on "Details" ("Brief" on an
  agent card), which edits the card open in place; "Hide" folds it again. No "#N" line anywhere
  ("we don't need #N with this cadence"): the buttons, a tapback or an inline reply answer it. On
  iMessage (no buttons) the whole card goes as one text.

An Approve / Reject tap is the same decision as a typed "#N yes" / "#N no" (manager.decide_request). It counts only
from the owner's own Telegram account, in his own chat, on the newest card for an ask that is still
open, and exactly once; the callback data carries only the ask id and the choice. Group chats never
get buttons. After a decision the card is edited in place to show the outcome and loses its buttons.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import datetime, timezone
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from . import ownertext

logger = logging.getLogger(__name__)

TZ = ZoneInfo("America/New_York")
CHANNELS = ("telegram", "imessage")

# The prepare run states its evidence for a write right before it makes the call (prepare.py's
# prompt says so); the next held call carries it as the card's Why.
WHY_TOOL = "mcp__host__state_why"
WHY_DESCRIPTION = (
    "STATE WHY: right before each write that will be held for Aaron's yes, say why in ONE short plain "
    "sentence, under 25 words: who asked or what triggered it, where and when (\"Mark asked in Corgi NYC "
    "Team Chat, Dec 9 11:50 PM\"), plus a caveat only if it changes his answer. No narration of what you "
    "read. It is shown to Aaron as the Why on the card. It sends nothing.")
WHY_SCHEMA = {"type": "object", "required": ["why"], "properties": {
    "why": {"type": "string", "description": "one short sentence, under 25 words"},
    "needs_previous": {"type": "boolean", "description": (
        "true when this write only makes sense if the write you held just before it goes out "
        "(the invite after the confirming email); it is withdrawn if Aaron rejects that one")}}}
# An old-style reply line, if one still reaches delivery: taken off, never shown.
_HANDLE_RE = re.compile(r"\n*#(\d+) (?:yes / no(?: / edit: what to change)?|and your answer)\s*$")
_DATA_RE = re.compile(r"^ask:(\d{1,12}):(yes|no|edit|always|more|less|o[0-3])$")
# A card whose own words say its call does nothing for the task (a placeholder, a no-op).
_POINTLESS_RE = re.compile(r"\b(placeholder|no-op|does nothing|do(?:es)? not (?:help|serve|advance|move|check|"
                           r"answer|contribute)|nothing toward|unrelated to (?:the|your) (?:task|ask|request))\b", re.I)
# The email on a card: at most this much of it, less when the draft is long, so the card, its "#N"
# line and an outcome line added after a tap always fit in one Telegram message (4096).
QUOTE_BUDGET = 1500
QUOTE_MIN = 120
QUOTE_RESERVE = 260
QUOTE_PLAIN = 500    # the short quoted block on iMessage
# Aaron, 2026-12-10, on an agent card whose Why ran a paragraph and whose brief filled the screen:
# "this needs to be much more concise. like generally speaking." A Why is about one sentence; an
# agent's brief sits in an expandable quote (tap to read it), under a one-line task.
WHY_LIMIT = 180
TASK_LIMIT = 80
# The whole card at rest on Telegram: first line plus Why. Anything longer folds behind a tap.
REST_LIMIT = 280
HEAD_LIMIT = 80
# Cards whose content is a message that goes out word for word: its words are the task line.
_MESSAGE_KINDS = {"email", "text", "Telegram", "WhatsApp", "message", "post", "call", "iMessage"}
TASK_REST_LIMIT = 120   # the "what it will do" line at rest
WHY_MIN = 60            # room always left for the Why
_SUBJECT_RE = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|sv)\s*(?:\[\d+\])?\s*:\s*)+", re.I)
_SURFACE = {"email": "email", "sms": "text", "imessage": "text", "whatsapp": "WhatsApp",
            "telegram": "Telegram", "voice": "call"}


# ---------------------------------------------------------------------------------------------
# where asks go
# ---------------------------------------------------------------------------------------------

def channel(manager: Any) -> str:
    """Where an ask goes: one place, never both. ASKS_CHANNEL picks it, and when that is "same"
    it follows UPDATES_CHANNEL (Telegram by default); Telegram is used only when the bot has a
    Telegram chat with the owner, and an instance with no iMessage line (Gondroid) always uses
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
    """A moment as Aaron reads it: "Tue 12/8 9:14 PM" in New York time."""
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
    """The system a tool belongs to, in words: "mcp__corgi-google__x" -> "Corgi Google"."""
    parts = str(tool or "").split("__")
    server = parts[1] if len(parts) >= 3 else ""
    return " ".join(w.capitalize() for w in re.split(r"[-_]", server) if w) or "a connected system"


def _is_chat_id(value: str) -> bool:
    return bool(re.fullmatch(r"-?\d+", str(value or "").strip()))


def _chat_title(item: Dict[str, Any], source: str) -> str:
    from . import prepare
    group = ownertext.one_line(str(item.get("detail") or "").split("\n", 1)[0], 60)
    return group or prepare.item_who(item, source)


def _item_person(item: Dict[str, Any], source: str) -> str:
    """Who an item is from, by name; an invite's organizer is in its detail like a mail sender."""
    from . import prepare
    who = prepare.item_who(item, source)
    if who == "An update" and source not in prepare.MAIL_SOURCES:
        detail = str(item.get("detail") or "")
        # A calendar item's detail is the event's description, not a sender. On 2026-12-09 an
        # invite's card read "calendar → <br>──────────<br><br>Jonas Guenther is inviting you…".
        inviter = _INVITER_RE.search(re.sub(r"<[^>]+>", " ", detail))
        if inviter:
            return inviter.group(1)
        if source == "calendar" and not _SENDER_RE.match(detail.strip()):
            return "the organizer"
        return prepare.item_who(item, "mail")
    return who


# "Name <addr>", or a bare address: what a sender field looks like.
_SENDER_RE = re.compile(r"^(?:[^<>\n]{0,80}<[^<>@\s]+@[^<>\s]+>|[^<>@\s]+@[^<>@\s]+)$")
# "Jonas Guenther is inviting you to a scheduled Zoom meeting."
_INVITER_RE = re.compile(r"\b([A-Z][\w.'-]+(?: [A-Z][\w.'-]+){0,3}) (?:is inviting you|has invited you|invited you)\b")


def _mail_account(item: Dict[str, Any]) -> str:
    server = str(item.get("key") or "").split(":", 1)[0]
    if not server or server.isdigit():
        return ""
    account = server.removesuffix("-drive").removesuffix("-google").replace("-", " ").title()
    return "TAMID" if account == "Tamid" else account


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
        summary = ownertext.one_line(args.get("summary"), 160)
        if summary:
            fields.append(summary)
        if args.get("deploy"):
            fields.append("then deploy")
        return {"kind": "merge", "who": who, "fields": fields, "content": url}
    if tool == "mcp__host__start_agent":
        brief = str(args.get("brief") or "").strip()
        first = ownertext.one_line(re.split(r"(?<=[.!?])\s", brief, maxsplit=1)[0], TASK_LIMIT) or "a task"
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
        return {"kind": "Telegram", "who": who, "fields": fields, "content": str(args.get("text") or "")}
    if tool == "mcp__host__imessage_send":
        fields.append("from your Messages")
        return {"kind": "text", "who": str(args.get("name") or args.get("chat") or "them"), "fields": fields,
                "content": str(args.get("text") or "")}
    if tool == outcomes.SEND_TOOL:
        to = str(args.get("to") or "")
        if to.lower() == "requester":
            to = str(getattr(req, "sender_name", "") or "") or "the person who asked"
        elif to.lower() in ("owner", "aaron"):
            to = "you"
        elif not to and item:
            to = prepare.item_who(item, source)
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
    if ("gmail" in short and ("send" in short or "reply" in short)) or short in (
            "inkbox_send_email", "send_email", "crm_send_email", "reply_email", "send_mail", "reply_to_email"):
        who = _names(args.get("to") or args.get("recipients") or args.get("to_email"))
        if not who and item:
            who = prepare.item_who(item, source)
        subject = ownertext.one_line(text_of("subject"), 140)
        if subject:
            fields.append(subject)
        for label in ("cc", "bcc"):
            names = _names(args.get(label))
            if names:
                fields.append(f"{label} {names}")
        if any(args.get(k) for k in ("thread_id", "in_reply_to", "reply_to_message_id", "references", "message_id")) \
                or "reply" in short:
            fields.append("same thread")
        account = (_mail_account(item) if source in prepare.MAIL_SOURCES else
                   _mail_account({"key": str(tool).split("__")[1] + ":"}) if "gmail" in short and str(tool).count("__") >= 2
                   else "")
        if account:
            fields.append(f"from your {account} email")
        return {"kind": "email", "who": who or "someone", "fields": fields,
                "content": text_of("body", "message", "text", "content", "html_body")}

    # --- calendar --------------------------------------------------------------------------
    if "event" in short or "rsvp" in short:
        action = str(args.get("action") or ("respond" if "respond" in short else "create")).lower()
        known = re.sub(r"\s*\bID:\s*\S+", "", str((about or [""])[0] or "")).strip()
        quoted = re.match(r'^"([^"]+)"\s*(.*)$', known)
        known_when = ""
        if quoted:
            known, known_when = quoted.group(1), quoted.group(2)
        title = ownertext.one_line(text_of("summary", "title") or (item.get("title") if item else "") or known, 120)
        if action in ("respond", "rsvp", "accept", "decline", "tentative") or args.get("response"):
            answer = str(args.get("response") or args.get("status") or
                         (action if action in ("accept", "decline", "tentative") else "accepted")).lower()
            word = {"accepted": "accept", "declined": "decline", "tentative": "maybe"}.get(answer, answer)
            who = _item_person(item, source) if item else "the organizer"
            if title:
                fields.append(title)
            fields.append(f"answer: {word}")
            return {"kind": "calendar", "who": who, "fields": fields, "content": ""}
        if action in ("delete", "cancel"):
            if known_when:
                fields.append(ownertext.one_line(known_when, 80))
            return {"kind": "calendar", "who": "cancel " + (title or "the event"), "fields": fields, "content": ""}
        who = _names(args.get("attendees") or args.get("attendee_emails"), limit=5) or "your calendar"
        if title:
            fields.append(title)
        span = _span(args.get("start_time") or args.get("start"), args.get("end_time") or args.get("end"))
        if span:
            fields.append(span)
        if args.get("location"):
            fields.append(ownertext.one_line(args["location"], 100))
        meet = args.get("add_google_meet") or args.get("conference") or args.get("meet") or args.get("add_meet")
        if meet is not None:
            fields.append("Meet: " + ("yes" if meet else "no"))
        if action == "update":
            fields.append("changes the existing event")
        return {"kind": "calendar", "who": who, "fields": fields, "content": text_of("description")}

    # --- coursework ------------------------------------------------------------------------
    from . import schoolwork
    if tool == schoolwork.SUBMIT_TOOL:
        # "school → <course>", the quiz and when it is due, then each question with its answer and why.
        return schoolwork.describe(args)
    if short == "bs_submit_assignment" and source == "coursework" and item:
        # "school → <course>", the assignment, when it is due, the file; the run's two lines are the Why.
        return schoolwork.describe_assignment(item, args)
    if short == "bs_submit_assignment":
        course = item.get("course_name") or args.get("course_name") or "the course"
        name = item.get("title") or args.get("assignment_name") or "the assignment"
        files = prepare.attachment_names(args)
        if files:
            fields.append("files: " + ", ".join(files))
        return {"kind": "submit", "who": ownertext.one_line(f"{course}, {name}", 140), "fields": fields,
                "content": text_of("comment", "text")}
    if short == "bs_post_discussion" or short == "bs_reply_discussion":
        course = item.get("course_name") or "the course"
        topic = ownertext.one_line(item.get("title") or "", 100)
        if topic:
            fields.append(topic)
        return {"kind": "post", "who": f"{course} discussion", "fields": fields,
                "content": text_of("body", "message", "text", "content")}
    if short == "react_message":
        return {"kind": "reaction", "who": _names(args.get("to")) or "their message", "fields": fields,
                "content": str(args.get("emoji") or "")}
    return None


def head_line(req: Any) -> str:
    """One line per open card: "#913 email → dana@example.org" (the "prepared" list)."""
    confirm = (getattr(req, "status", None) or {}).get("confirm") or {}
    d = describe(req, confirm.get("tool") or "", confirm.get("args") or {}) if confirm.get("tool") else None
    if d is None:
        return f"#{req.id} " + ownertext.one_line(getattr(req, "summary", "") or "an ask", 80)
    return f"#{req.id} {d['kind']} → " + ownertext.one_line(ownertext.scrub(d["who"]), 80)


def _reads_line(tool_calls: Any) -> str:
    """What the run read, by system: "I read Corgi Google and your memory first." """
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
        words = (ownertext.one_line(item.get("title") or "", 160) if source == "calendar"
                 else prepare.item_words(item, source))
        where = {"mail": "their email", "corgi_mail": "their email", "corgi_chat": "Telegram", "telegram": "Telegram",
                 "calendar": "the invite", "coursework": "Brightspace", "code": "GitHub", "handoff": "a coding run",
                 "goal": "a goal check"}.get(source, source.replace("_", " "))
        stamp = when_text(item.get("when")) if item.get("when") else ""
        where = ", ".join(x for x in (where, stamp) if x)
        if source == prepare.GOAL_SOURCE:
            parts.append(ownertext.one_line(f"Goal: {item.get('title') or p.get('task') or ''}", 200) + ".")
        elif words and source == "calendar":
            parts.append(f"{who} invited you to “{words}” ({where}).")
        elif words:
            parts.append(f"{who} wrote “{ownertext.fit_sentences(words, 90)}” ({where}).")
        else:
            parts.append(ownertext.one_line(p.get("task") or "", 200))
    else:
        said = str(getattr(req, "original_message", "") or "")
        if "prepare" in status or ownertext.is_internal(said):
            said = str(getattr(req, "summary", "") or "")      # a prepared run's prompt is not anyone's words
        words = ownertext.fit_sentences(ownertext.scrub(said), 90)
        stamp = when_text(getattr(req, "created_at", 0) or 0)
        own, asker, group = True, "", ""
        if manager is not None:
            try:
                own = bool(manager._asked_by_owner(req))
                if not own:
                    asker = manager._ask_who(req)
                    group = manager._ask_group(req)
                    words = ownertext.fit_sentences(manager._ask_words(req), 90) or words
            except Exception:
                own = True
        if not own and not asker:
            asker = ownertext.person(getattr(req, "sender_name", ""), getattr(req, "sender", ""))
        where = ", ".join(x for x in (ownertext.one_line(group, 60), stamp) if x)
        if words:
            parts.append(f"{'You' if own else asker} asked: “{words}”" + (f" ({where})." if where else "."))
    reads = _reads_line(tool_calls if tool_calls is not None else status.get("tool_calls"))
    if reads:
        parts.append(reads)
    return ownertext.fit_sentences(" ".join(x for x in parts if x).strip(), WHY_LIMIT)


def why_for(req: Any, held: Dict[str, Any], manager: Any = None) -> str:
    """The Why on a card: the run's own words when it gave them, otherwise built from the item."""
    own = ownertext.fit_sentences(ownertext.scrub(held.get("why") or ""), WHY_LIMIT)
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
    """The email as a quoted block (between telegram.QUOTE_START and QUOTE_END), at most `budget`
    characters, cut at a word boundary with "…"; empty when there is not room for a useful part."""
    from .. import telegram
    if budget < QUOTE_MIN:
        return ""
    name, addr = parseaddr(_unmark(email.get("from")))
    who = ownertext.one_line(name or addr or _unmark(email.get("from")), 80)
    when = _mail_when(email.get("when"))
    head = [", ".join(x for x in (who, when) if x)]
    subject = ownertext.one_line(_unmark(email.get("subject")), 140)
    if subject and not _same_subject(subject, card_subject):
        head.append(subject)
    head = [h for h in head if h]
    body = _unmark(email.get("body")).strip()
    inner = "\n".join(head) + ("\n\n" + body if body else "")
    if not inner.strip():
        return ""
    inner = telegram.cut_words(inner, budget)
    return telegram.QUOTE_START + inner + telegram.QUOTE_END


def plain_quote(text: str) -> str:
    """A card's quoted block as text for a channel with no expandable quote (iMessage, the console):
    a short block, each line starting with "> ". A card in the action-then-trigger layout comes
    out opened, as plain_card() lays it out."""
    from .. import telegram
    if ownertext.CARD_FULL in str(text or "") or telegram.is_card(text):
        return plain_card(ownertext.unfold(text))
    m = telegram._QUOTE_RE.search(text or "")
    if not m:
        return telegram.visible(text or "")
    inner = telegram.cut_words(m.group(1).strip(), QUOTE_PLAIN)
    lines = [ln.rstrip() for ln in inner.split("\n")]
    out, blank = [], False
    for ln in lines:
        if not ln.strip():
            if not blank and out:
                out.append(">")
            blank = True
            continue
        blank = False
        out.append("> " + ln)
    while out and out[-1] == ">":
        out.pop()
    return telegram.visible(text[:m.start()]) + "\n".join(out) + telegram.visible(text[m.end():])


# ---------------------------------------------------------------------------------------------
# the card: what Blatbot will do, then what triggered it
# ---------------------------------------------------------------------------------------------
# Aaron, 2026-12-10, of the "kind → who / Why: ..." cards: "I want to see what blatbot wants to do,
# then like the trigger for this (presented in VISUALLY NICE format)". A card is, in Telegram HTML:
#
#     <b>💬 Corgi NYC Team Chat</b>                  where it goes (an agent card: <b>🤖 corgi-crm</b>)
#     <blockquote>the exact message</blockquote>      what it will do (an agent: its one-line task)
#     <i>Peter Pilone · Corgi NYC Team Chat · 3:08 PM</i>
#     <blockquote>their own words, verbatim</blockquote>
#     [Approve] [Reject] [More]
#
# No "Why:", no labels, no "#N", nothing said twice. "More" swaps the card for the same layout with
# the cut parts whole (an agent's whole brief in an expandable quote); "Hide" swaps it back.

ICONS = {"Telegram": "💬", "text": "💬", "iMessage": "💬", "WhatsApp": "💬", "message": "💬",
         "email": "📧", "agent": "🤖", "merge": "🔀", "calendar": "📅", "submit": "🎓", "school": "🎓",
         "post": "📝", "call": "📞", "reaction": "👍", "access": "🔑"}
# Card fields that say nothing he decides on ("from your Telegram", "same thread").
_NOISE_RE = re.compile(r"^(?:from your\b.*|same thread|reply to their message|changes the existing event)$", re.I)
ACTION_REST = 200       # the action's words at rest
TRIGGER_REST = 200      # the trigger's words at rest
SOURCE_LIMIT = 100      # the trigger's who · where · when line
# A card at rest in this layout: header, action, source line and trigger, never more than this.
CARD_REST_LIMIT = 400
TRIGGER_ONE_LINE = 100   # the trigger's words on its one line at rest
TRIGGER_FULL = 1500     # the trigger's words opened
CARD_ROOM = 4096 - QUOTE_RESERVE   # an opened card, leaving room for an outcome line under it


def _b(text: str) -> str:
    from .. import telegram
    return telegram.BOLD[0] + text + telegram.BOLD[1]


def _i(text: str) -> str:
    from .. import telegram
    return telegram.ITALIC[0] + text + telegram.ITALIC[1]


def _q(text: str, *, expandable: bool = False) -> str:
    from .. import telegram
    if expandable:
        return telegram.QUOTE_START + text + telegram.QUOTE_END
    return telegram.BLOCK[0] + text + telegram.BLOCK[1]


def _verbatim(text: Any, limit: int = 0, *, keep_end: bool = False) -> str:
    """Someone's words as they wrote them: markup characters out, line breaks kept (at most one blank
    line), cut at a word with "…" past `limit` (from the front when keep_end: the newest words stay)."""
    from .. import telegram
    out = telegram.visible(str(text or "")).replace(ownertext.DETAIL, "").replace("\r\n", "\n")
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    if limit and len(out) > limit:
        if keep_end:
            tail = out[-(limit - 1):]
            cut = re.search(r"\s", tail)
            tail = tail[cut.end():] if cut and cut.start() < len(tail) // 2 else tail
            return "…" + tail.lstrip()
        return telegram.cut_words(out, limit)
    return out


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
    line = " · ".join(ownertext.one_line(p, 60) for p in parts if p and ownertext.one_line(p))
    return ownertext.one_line((icon + " " + line).strip(), SOURCE_LIMIT) if line else ""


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


def _fit_messages(lines: List[str], limit: int) -> str:
    """Whole messages, newest kept: older ones drop to fit; one still too long is cut at its end."""
    kept = list(lines)
    while len(kept) > 1 and len("\n".join(kept)) > limit:
        kept.pop(0)
    return _verbatim("\n".join(kept), limit)


def trigger(req: Any, manager: Any = None) -> Dict[str, Any]:
    """What started this ask, as {"line": who · where · when, "words": their words verbatim,
    "rest_words": the same cut for the card at rest}; {} when nothing did that can be shown."""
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

    def out(line: str, words: str, *, keep_end: bool = False, lines: Optional[List[str]] = None) -> Dict[str, Any]:
        if lines:
            return {"line": line, "words": _fit_messages(lines, TRIGGER_FULL),
                    "rest_words": _fit_messages(lines, TRIGGER_REST)}
        words = _verbatim(words)
        return {"line": line, "words": _verbatim(words, TRIGGER_FULL, keep_end=keep_end),
                "rest_words": _verbatim(words, TRIGGER_REST, keep_end=keep_end)}

    if source == prepare.HANDOFF_SOURCE:
        from .handoff import lead_why
        return out(_source_line("Coding run", short_when(item.get("when") or getattr(req, "created_at", 0)),
                                icon="🔧"), ownertext.scrub(lead_why(p)))
    if item and source in prepare.CHAT_SOURCES:
        chat = _chat_title(item, source)
        msgs = [m for m in (item.get("messages") or []) if isinstance(m, dict) and str(m.get("text") or "").strip()]
        lines: List[str] = []
        if msgs:
            asked = asking_messages(msgs)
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
        res = out(_source_line(who, where, short_when(when)), words, keep_end=True, lines=lines)
        res["chat"] = where
        if len(senders) > 1 if msgs else False:
            res["senders"] = senders      # their lines already name who said each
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
    if not words:
        words = ownertext.scrub(ownertext.split_group_tag(said)[2] if said.lstrip().startswith("[") else said)
    if ownertext.is_internal(said):
        return {}
    who = "You" if own else (asker or ownertext.person(getattr(req, "sender_name", ""), getattr(req, "sender", "")))
    res = out(_source_line(who, group, short_when(getattr(req, "created_at", 0) or 0)), words)
    res["chat"] = group
    return res


def _action(d: Dict[str, Any], content: str, fields: List[str], *, opened: bool) -> Tuple[str, bool]:
    """(the action's words, whether they go in an expandable quote) for the card at rest or opened."""
    kind = d.get("kind")
    if kind == "agent":
        brief = content.strip()
        if opened:
            return _verbatim(brief, CARD_ROOM - 900), True
        first = re.split(r"(?<=[.!?])\s", brief, maxsplit=1)[0] if brief else ""
        return ownertext.one_line(first, 200) or (fields[0] if fields else ""), False
    shown = [f for f in fields if not _NOISE_RE.match(f)]
    if kind == "email":
        head = shown[:1] if opened else shown[:1]
        extra = shown[1:] if opened else []
        body = content.strip()
        lines = head + extra
        words = "\n".join(lines) + ("\n\n" + body if body and lines else body)
    elif kind in _MESSAGE_KINDS and content.strip():
        words = content.strip("\n")
    else:
        words = "\n".join(shown) + ("\n\n" + content.strip() if content.strip() and shown else content.strip())
    if opened:
        return _verbatim(words), False
    return _verbatim(words, ACTION_REST), False


def telegram_visible(text: str) -> str:
    from .. import telegram
    return telegram.visible(text)


def senders_in(trig: Dict[str, Any]) -> List[str]:
    """Senders already named inside a multi-sender trigger ("Dana: ..." lines)."""
    return [str(x) for x in (trig.get("senders") or [])]


def _trigger_line(trig: Dict[str, Any], header: str, *, opened: bool) -> str:
    """The trigger as one italic line: "↩ their words · 5:04 PM". The sender goes first only when
    they are not the header's own destination; a source with its own mark (🔧 📧 📅 🎯 ⏰) keeps it."""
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
    dest = re.sub(r"^\S+\s+", "", telegram_visible(header)).replace("✏️", "").strip().lower()
    who = pieces[0] if pieces else ""
    words = trig.get("words" if opened else "rest_words") or ""
    if not opened:
        words = ownertext.one_line(re.sub(r"\s*\n\s*", " ", re.sub(r"\n\s*\n", ": ", words)), TRIGGER_ONE_LINE)
    prefix = ""
    if who and who.lower() not in (dest, "you") and ", " not in who:
        if not words:
            prefix = who
        elif not any(words.startswith(f"{n}: ") for n in senders_in(trig)):
            prefix = who + ": "
    chat = str(trig.get("chat") or "")
    if chat and chat.casefold() not in telegram_visible(header).casefold():
        prefix = (who + " in " + chat + ": ") if who else (chat + ": ")
    body = prefix + words
    if not mark and words:
        mark = "↩"
    text = " ".join(x for x in (mark, body) if x)
    if when:
        text += (" · " if body else " ") + when
    return text


def _layout(header: str, action: Tuple[str, bool], extras: List[str], trig: Dict[str, Any], *,
            opened: bool, note: str = "") -> str:
    """header, the action's words (plain; only an opened agent brief is a quote), one italic trigger line."""
    parts = [_b(header)]
    words, expandable = action
    if words and (expandable or words.rstrip(".…") != re.sub(r"^\S+\s+", "", header).rstrip(".…")):
        parts.append(_q(words, expandable=True) if expandable else words)
    parts += [x for x in extras if x]
    if trig.get("line") or trig.get("words"):
        parts.append(ownertext.TRIGGER + _i(_trigger_line(trig, header, opened=opened)))
    elif note:
        parts.append(ownertext.TRIGGER + _i(note))
    return "\n\n".join(parts)


async def held_card(manager: Any, req: Any, confirm: Dict[str, Any], *, extra_why: str = "",
                    lead_why: str = "") -> str:
    """One held write as a card: the card at rest, then (after ownertext.CARD_FULL) the card opened.
    deliverable() shows the first on Telegram with Approve / Reject / More, and the second on More."""
    from . import prepare
    tool, args = confirm["tool"], confirm.get("args") or {}
    p = (getattr(req, "status", None) or {}).get("prepare") or {}
    d = describe(req, tool, args, manager=manager, about=confirm.get("about"))
    if d is None:
        short = tool.rsplit("__", 1)[-1]
        phrase = ""
        if manager is not None and hasattr(manager, "_phrase_confirmation"):
            try:
                phrase = await manager._phrase_confirmation(req, short, {k: v for k, v in args.items()
                                                                        if k != "user_google_email"},
                                                            confirm.get("about") or [])
            except Exception as exc:
                logger.warning("[cards] #%s could not phrase %s: %s", getattr(req, "id", 0), short, exc)
        phrase = re.sub(r"^Before I do this, I need your yes[.:]?\s*", "", phrase or "").strip()
        if phrase and not phrase.lower().startswith("i would"):
            phrase = "I would " + phrase[0].lower() + phrase[1:]
        if phrase:
            from . import blob
            phrase = blob.restructure(phrase)    # a long list of things is a lead line and bullets
        d = {"kind": _system(tool), "who": _system(tool) + " · " + short.replace("_", " "), "fields": [],
             "content": phrase}
    icon = ICONS.get(str(d["kind"]), "⚙️")
    who = ownertext.one_line(ownertext.scrub(_unmark(d["who"])), HEAD_LIMIT)
    if d["kind"] == "agent":
        # The repo or target, never the generic word "Agent" (2026-12-10).
        target = str(args.get("repo") or args.get("target") or args.get("cwd") or "").strip()
        who = ownertext.one_line(target, HEAD_LIMIT) if target else (
            "" if who.strip().lower() == "agent" else who) or ownertext.one_line(str(args.get("brief") or "a task"), 40)
    header = f"{icon} {who}" + (" ✏️" if p.get("revised") else "")
    fields = [_unmark(ownertext.one_line(ownertext.scrub(f, ids=False), 200)) for f in d["fields"] if f]
    content = _unmark(d.get("content") or "")
    extras: List[str] = []
    attachments = prepare.attachment_names(args)
    if attachments and not any(re.match(r"files?:", f) or "files:" in f or f.startswith("with ") for f in d["fields"]):
        extras.append("📎 " + _unmark(", ".join(attachments)))
    trig = trigger(req, manager)
    if lead_why and not trig:
        trig = {"line": "🔧 Coding run", "words": _verbatim(ownertext.scrub(lead_why), TRIGGER_FULL),
                "rest_words": _verbatim(ownertext.scrub(lead_why), TRIGGER_REST)}
    # With nothing to show as the trigger, the run's own words stand in (never as "Why:"): cut to
    # one line at rest, whole when opened.
    note_full = "" if trig else _unmark(ownertext.scrub(confirm.get("why") or "")) or (
        "" if trig else ownertext.one_line(_unmark(why_for(req, confirm, manager))))
    note_full = ownertext.one_line(note_full, 600)
    note = ownertext.one_line(note_full, WHY_LIMIT)
    rest = _layout(header, _action(d, content, fields, opened=False), extras, trig, opened=False, note=note)
    action_full = _action(d, content, fields, opened=True)
    full_extras = list(extras)
    tail = []
    if extra_why:
        # The sibling cards of a several-write job: opened only, under the trigger.
        tail.append(_unmark(ownertext.one_line(ownertext.scrub(extra_why), 400)))
    full = _layout(header, action_full, full_extras, trig, opened=True, note=note_full)
    if tail:
        full += "\n\n" + "\n".join(tail)
    p_item = p.get("item") or {}
    chat = _chat_title(p_item, str((getattr(req, "status", None) or {}).get("feed_source") or "")) \
        if p_item and str((getattr(req, "status", None) or {}).get("feed_source") or "") in prepare.CHAT_SOURCES else ""
    rest, full = no_ids(rest, chat), no_ids(full, chat)
    full = _fit_card(full)
    rest = with_headline(headline(req, rest, confirm), rest)
    if full == rest:
        return rest
    return rest + "\n" + ownertext.CARD_FULL + "\n" + full


_CHAT_ID_PAREN_RE = re.compile(r"\s*\((?:the\s+)?(?:telegram\s+|whatsapp\s+)?(?:group\s+)?chat(?:\s+id)?\s*[:=]?\s*-?\d{6,}\)", re.I)
_CHAT_ID_RE = re.compile(r"(?:the\s+)?(?:telegram\s+|whatsapp\s+)?(?:group\s+)?chat(?:\s+id)?\s*[:=]?\s*-?\d{6,}", re.I)
_BARE_CHAT_ID_RE = re.compile(r"(?<![\w-])-\d{9,}(?!\d)")


def no_ids(text: str, chat: str = "") -> str:
    """Card text with no raw id in it (2026-12-10: "never show raw ids in a card"): a chat id in
    brackets goes, a chat id in a sentence becomes the chat's name, as do routing ids."""
    name = chat or "the chat"
    text = _CHAT_ID_PAREN_RE.sub("", str(text or ""))
    text = _CHAT_ID_RE.sub(name, text)
    text = _BARE_CHAT_ID_RE.sub(name, text)
    return ownertext.strip_ids(ownertext._RAW_ID_RE.sub("", text))


def _fit_card(text: str) -> str:
    """An opened card kept within one Telegram message with room for an outcome line: the trigger's
    quote is cut first (never below a useful size), and the exact content only when that is not
    enough."""
    from .. import telegram
    pattern = "([\ue007\ue000])([^\ue007\ue008\ue000\ue001]*)([\ue008\ue001])"
    over = telegram._u16(telegram.visible(text)) - CARD_ROOM
    if over > 0 and ownertext.TRIGGER in text:
        # The trigger's one italic line is cut first (its time stays), never below a useful size.
        head, _, trig = text.partition(ownertext.TRIGGER)
        m = re.search("(\ue005)([^\ue005\ue006]*)(\ue006)", trig)
        if m:
            inner = m.group(2)
            tail = re.search(r" · [^·\n]*$", inner)
            tail = tail.group() if tail else ""
            body = inner[:len(inner) - len(tail)]
            keep = max(QUOTE_MIN, telegram._u16(body) - over - 2)
            trig = trig[:m.start(2)] + telegram.cut_words(body, keep) + tail + trig[m.end(2):]
            text = head + ownertext.TRIGGER + trig
    for trigger_first in (True, None, False):
        if trigger_first is None:
            # Still too long with the trigger's quote at its least: the quote goes, its source
            # line stays, and the exact content is still whole.
            if telegram._u16(telegram.visible(text)) > CARD_ROOM and ownertext.TRIGGER in text:
                head, _, trig = text.partition(ownertext.TRIGGER)
                text = head + ownertext.TRIGGER + re.sub("\n?" + pattern, "", trig)
            continue
        while telegram._u16(telegram.visible(text)) > CARD_ROOM:
            over = telegram._u16(telegram.visible(text)) - CARD_ROOM
            start = text.find(ownertext.TRIGGER) if trigger_first else 0
            if start < 0:
                break
            blocks = [m for m in re.finditer(pattern, text) if m.start() >= start
                      and telegram._u16(m.group(2)) > QUOTE_MIN]
            if not blocks:
                break
            big = max(blocks, key=lambda m: len(m.group(2)))
            inner = big.group(2)
            keep = max(QUOTE_MIN, telegram._u16(inner) - over - 2)
            text = text[:big.start(2)] + telegram.cut_words(inner, keep) + text[big.end(2):]
    if telegram._u16(telegram.visible(text)) > CARD_ROOM:
        return telegram.cut_words(telegram.visible(text), CARD_ROOM)
    return text


def card_parts(card: str) -> Tuple[str, str]:
    """(the card at rest, the card opened) of a card in this layout; ("", "") otherwise."""
    if ownertext.CARD_FULL in str(card or ""):
        rest, _, full = str(card).partition(ownertext.CARD_FULL)
        return rest.strip("\n"), full.strip("\n")
    from .. import telegram
    if telegram.is_card(card):
        return str(card).strip("\n"), ""
    return "", ""


def plain_card(text: str) -> str:
    """A card in this layout as plain text, in the same order (iMessage, the console): the header,
    the action's exact words as they are, then the trigger's source line and their words, each line
    starting with "> " and kept to QUOTE_PLAIN characters."""
    from .. import telegram
    raw = str(text or "")
    head, sep, trig = raw.partition(ownertext.TRIGGER)

    def plain(part: str, cap: int = 0) -> str:
        def quote(m: "re.Match[str]") -> str:
            inner = m.group(2).strip("\n")
            if not cap:
                return inner
            inner = telegram.cut_words(inner, cap)
            return "\n".join("> " + ln if ln.strip() else ">" for ln in inner.split("\n"))
        part = re.sub("([])([^]*)([])", quote, part)
        return telegram.visible(part).replace(ownertext.DETAIL, "\n")

    out = plain(head).rstrip("\n")
    if sep:
        line = plain(trig, QUOTE_PLAIN).strip("\n")
        if len(line) > QUOTE_PLAIN:
            tail = re.search(r" · [^·\n]*$", line)
            tail = tail.group() if tail else ""
            line = telegram.cut_words(line[:len(line) - len(tail)], QUOTE_PLAIN) + tail
        out += "\n\n" + line
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def text_of_subject(args: Dict[str, Any]) -> str:
    value = (args or {}).get("subject")
    return value if isinstance(value, str) else ""


# ---------------------------------------------------------------------------------------------
# delivery: the reply line per channel, and the buttons
# ---------------------------------------------------------------------------------------------

def option_rows(rid: int, options: Any) -> list:
    """Answer buttons for an ask whose answers are knowable (ask_aaron options): one button per answer,
    two to a row. A tap is the same as typing that answer (_tap)."""
    from . import replystyle
    labels = [replystyle.short_label(o) for o in (options if isinstance(options, list) else []) if str(o).strip()][:4]
    buttons_ = [{"text": label, "callback_data": f"ask:{int(rid)}:o{i}"} for i, label in enumerate(labels)]
    return [buttons_[i:i + 2] for i in range(0, len(buttons_), 2)]


def options_of(req: Any) -> list:
    """The answers a run offered with its question, "" when it offered none."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    opts = (status.get("ask") or {}).get("options")
    if not isinstance(opts, list) and status.get("goal_ask"):
        opts = status.get("choices")          # a goal's one question keeps its answers here
    return [str(o) for o in opts if str(o).strip()][:4] if isinstance(opts, list) else []


_NUMBERED_RE = re.compile(r"^\s*(\d{1,2})[.)]\s+(\S.*?)\s*$")


def lift_options(text: str) -> Tuple[str, list]:
    """A question that ends in a numbered list of two to four short answers ("1. Probe it now
    2. Not now"), as (the question without the list, the answers). Aaron 2026-12-12, of exactly
    that text on Telegram: "if it asks for approval i want the damn button". Nothing else is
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


def action_verb(req: Any = None, text: str = "") -> str:
    text = telegram_visible(text)
    status = getattr(req, "status", None) or {}
    if status.get("confirm_start"):
        return "Go"
    if status.get("access_request") or (status.get("ask") or {}).get("kind") == "permission":
        return "Allow"
    call = status.get("confirm") or {}
    tool = str(call.get("tool") or "").lower()
    action = str((call.get("args") or {}).get("action") or "").lower()
    if any(w in tool for w in ("delete", "remove")) or action in ("delete", "cancel"):
        return "Delete" if action != "cancel" else "Cancel"
    if "post" in tool:
        return "Post"
    if "share" in tool:
        return "Share"
    if "update" in tool or "edit" in tool or action in ("update", "edit"):
        return "Update"
    if status.get("held_message") or any(w in tool for w in ("send", "reply", "email", "message")):
        return "Send"
    if "event" in tool or "book" in tool:
        return "Book"
    if "merge" in tool:
        return "Merge"
    if "submit" in tool:
        return "Submit"
    if "build" in tool or "code_change" in tool:
        return "Build"
    if not tool and re.match(r"^(?:Email|Telegram|Text|WhatsApp)\b", text, re.I):
        return "Send"
    if not tool and re.search(r"\b(?:build|create|implement)\b", str(getattr(req, "summary", "") or text), re.I):
        return "Build"
    return "Run"


# An ask he edited carries his words under this marker in its prompt (manager.decide_request).
_EDIT_MARK = "--- AARON'S INSTRUCTIONS ---"


def revised(req: Any) -> bool:
    """Whether this ask was re-sent after his edit: a held draft redone with his change, or a plain
    ask whose instructions now carry it."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    return bool((status.get("prepare") or {}).get("revised")) or _EDIT_MARK in str(getattr(req, "prompt", "") or "")


def headline(req: Any, text: str, confirm: Any = None, *, manager: Any = None) -> str:
    """The card's first line: the verb or kind, who it reaches, then " — " and what it is. A card
    re-sent after his edit says so: ✏️ on a held draft, "revised" on a plain ask."""
    from . import cleantext, wording
    call = confirm or (getattr(req, "status", None) or {}).get("confirm") or {}
    args = call.get("args") or {}
    d = describe(req, call.get("tool") or "", args, about=call.get("about")) if call.get("tool") else None
    edited = revised(req)
    if d:
        kind = {"email": "Email", "text": "Text", "message": "Message", "agent": "Build"}.get(d["kind"], str(d["kind"]).title())
        who = cleantext.clean_text(d.get("who") or "")
        subject = cleantext.clean_text(args.get("subject") or "")
        content = cleantext.clean_text(_unmark(d.get("content") or ""))
        content = re.sub(r"<[^>]+>", "", content)
        concrete = next((line.strip() for line in content.splitlines() if line.strip() and
                         not re.match(r"^(?:hi|dear|hey|hello)\b", line.strip(), re.I)), "")
        detail = ": ".join(x for x in (subject, concrete) if x)
        if d["kind"] in ("school", "calendar", "merge"):
            detail = ", ".join(d.get("fields") or []) or concrete
        if d["kind"] == "agent" and who.rstrip(".") == concrete.rstrip("."):
            detail = ""
        if not detail and d["kind"] != "agent":
            detail = ", ".join(d.get("fields") or []) or wording.work_name(getattr(req, "summary", ""))
        raw = f"{kind} {who}" + (" ✏️" if edited else "") + (f" — {detail}" if detail else "")
    elif req is not None:
        access = (getattr(req, "status", None) or {}).get("access_request") or {}
        if access:
            from . import schedprop
            who = cleantext.clean_text(getattr(req, "sender_name", "") or "")
            raw = "Access" + (" for " + who if who else "") + " — " + schedprop.short_labels(access.get("uncovered") or access.get("scopes") or [])
            why = cleantext.clean_text(access.get("why") or "")
            raw += (": " + why) if why else ""
            raw = " ".join(raw.split())
            return raw if len(raw) <= 90 else raw[:91].rsplit(" ", 1)[0]
        held = (getattr(req, "status", None) or {}).get("held_message") or {}
        if held:
            raw = "Message " + cleantext.clean_text(held.get("label") or "") + " — " + cleantext.clean_text(held.get("text") or held.get("body") or "")
        elif call:
            recipient = cleantext.clean_text(args.get("to") or args.get("name") or args.get("title") or "")
            detail = cleantext.clean_text(args.get("subject") or args.get("text") or args.get("body") or args.get("brief") or "")
            if not detail:
                lines = cleantext.clean_text(telegram_visible(text)).splitlines()
                detail = next((ln for ln in lines[1:] if ln.strip()), "")
                detail = re.sub(r"^I would\s+", "", detail, flags=re.I)
            detail = detail or wording.work_name(getattr(req, "summary", ""))
            raw = f"{action_verb(req)} {recipient}".strip() + (" ✏️" if edited else "") + " — " + detail
        else:
            raw = wording.work_name(getattr(req, "summary", ""))
            mark = ", revised" if edited else ""
            if manager is not None and not manager._asked_by_owner(req):
                who = manager._ask_who(req)
                raw = f"Answer {who}{mark} — {raw}"
            else:
                raw += mark
    else:
        raw = cleantext.clean_text(telegram_visible(text)).splitlines()[0] if text else "Request"
    raw = " ".join(raw.split())
    return raw if len(raw) <= 90 else raw[:91].rsplit(" ", 1)[0].rstrip(" ,:;")


# The lines on a stranger's ask that say what he would allow ("I would read your Drive ...") and,
# after his edit, his change: never dropped to fit a card at rest (the action's words and the
# trigger's words are shortened first).
from inkbox_claude.instance import ASSISTANT as _ASSISTANT  # noqa: E402
_KEEP_RE = re.compile(r"^(?:(?:I|%s) (?:would|also needs to)\b|With your change:)" % re.escape(_ASSISTANT))
TRIGGER_REST_MIN = 60    # the trigger line at rest is never cut shorter than this to make room


def _blocks(card: str) -> Tuple[str, List[Tuple[str, bool]]]:
    """(the card's first line, the parts under it), each part with whether it sits right under the
    first line (the rest of the first paragraph) rather than after a blank line."""
    blocks = str(card or "").strip().split("\n\n")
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
    it is kept: the action's words and the trigger line (who asked, where, their words). Replacing the
    whole card with the headline left a bare "Who has moved the needle" over Run / Skip (Aaron
    2026-12-11: "this helps ZERO"). Past CARD_REST_LIMIT the action's words go first (they are behind
    More), then the trigger's words are cut; what he would allow and his change stay."""
    head = (head or "").strip()
    card = str(card or "").strip()
    if not head:
        return card
    from .. import telegram
    _, parts = _blocks(card)
    seen = telegram_visible(head).lower()
    parts = [(x, glued) for x, glued in parts if ownertext.TRIGGER in x
             or telegram_visible(x).strip().rstrip(".…").lower() not in seen]
    out = _join(head, parts)
    if len(telegram_visible(out)) <= CARD_REST_LIMIT:
        return out
    triggers = [p for p in parts if ownertext.TRIGGER in p[0]]
    keep = [p for p in parts if ownertext.TRIGGER not in p[0] and _KEEP_RE.match(telegram_visible(p[0]).strip())]
    room = CARD_REST_LIMIT - len(telegram_visible(head))
    trig_text = telegram_visible(triggers[0][0]).strip() if triggers else ""
    trig_need = min(len(trig_text), TRIGGER_REST_MIN) + 2 if triggers else 0
    kept: List[Tuple[str, bool]] = []
    for text, glued in keep:
        shown = telegram_visible(text).strip()
        left = room - trig_need - sum(len(telegram_visible(k)) + 2 for k, _ in kept) - 2
        if len(shown) > left:
            # Only when they alone would leave no room for who asked: cut, never dropped.
            text = telegram.cut_words(shown, max(1, left))
        kept.append((text, glued))
    chosen: List[Tuple[str, bool]] = list(kept)
    if triggers:
        left = room - sum(len(telegram_visible(k)) + 2 for k, _ in kept) - 2
        tail = trig_text
        if len(tail) > left:
            when = re.search(r" · [^·\n]*$", tail)
            suffix = when.group() if when else ""
            tail = telegram.cut_words(tail[:-len(suffix)] if suffix else tail, max(1, left - len(suffix))) + suffix
        chosen.append((ownertext.TRIGGER + _i(tail), False))
    elif not kept and parts:
        # No trigger and nothing to keep: the last part, cut to fit.
        chosen = [(telegram.cut_words(telegram_visible(parts[-1][0]), max(1, room - 2)), False)]
    return _join(head, [(t, False) for t, _ in chosen])


def _norm(text: str) -> str:
    return " ".join(telegram_visible(text).split()).rstrip(".…").casefold()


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
        first = re.split(r"(?<=[.!?])\s", m.group(1).strip(), maxsplit=1)
        if len(first) == 2 and first[0] and want.startswith(_norm(first[0])):
            card = card[:m.start(1)] + first[1].lstrip() + card[m.end(1):]
    _, parts = _blocks(card)
    out = [(text, glued) for text, glued in parts
           if not (dedupe and want and ownertext.TRIGGER not in text and _norm(text) == want)]
    return _join(head, out)


def buttons(rid: int, always: bool = False, *, more: str = "", decide: bool = True, verb: str = "Run", edit: bool = False) -> list:
    """The card's buttons, one row: the action's verb, Skip, Edit (Always allow when offered), then
    More when part of the card is folded ("Hide" folds it again). An ask that needs his words
    (decide=False) has no verb or Skip."""
    row = []
    if decide:
        row = [{"text": verb, "callback_data": f"ask:{int(rid)}:yes"},
               {"text": "Skip", "callback_data": f"ask:{int(rid)}:no"}]
        if edit:
            row.append({"text": "Edit", "callback_data": f"ask:{int(rid)}:edit"})
        if always:
            # Remembers this tool and kind of call (alwaysrules.py); never offered for the held class.
            row.append({"text": "Always allow", "callback_data": f"ask:{int(rid)}:always"})
    if more:
        row.append({"text": more, "callback_data": f"ask:{int(rid)}:{'less' if more == 'Hide' else 'more'}"})
    return [row] if row else []


def toggled(markup: Any, *, opened: bool, label: str) -> list:
    """The same buttons with the More button swapped for Hide (opened) or back."""
    out = []
    for row in markup or []:
        new_row = []
        for b in row:
            m = _DATA_RE.match(str(b.get("callback_data") or ""))
            if m and m.group(2) in ("more", "less"):
                b = {"text": "Hide" if opened else label,
                     "callback_data": f"ask:{m.group(1)}:{'less' if opened else 'more'}"}
            new_row.append(b)
        out.append(new_row)
    return out


def fold(text: str) -> Tuple[str, str]:
    """(the card at rest, the card opened or "" when nothing is folded) for Telegram. A card in the
    action-then-trigger layout carries both (held_card); for any other ask the part before DETAIL
    is the card at rest, and when even that passes REST_LIMIT it is cut at a word and the whole of
    it moves behind the tap too."""
    from .. import telegram
    body = _HANDLE_RE.sub("", str(text or "").rstrip()).rstrip()
    rest, full = card_parts(body)
    if rest:
        return rest, full
    rest, detail = ownertext.split_detail(body)
    full = ownertext.unfold(body).strip()
    shown = telegram.visible(rest)
    if len(shown) > REST_LIMIT:
        return telegram.cut_words(shown, REST_LIMIT), full
    return rest, (full if detail else "")


def more_label(rest: str = "") -> str:
    return "More"


def pointless(card: str) -> str:
    """The card's own line saying its call does not serve the task, or "". Only what the call will
    do is read: never the trigger (someone else's words) or a Why."""
    from .. import telegram
    rest, full = card_parts(card)
    text = full or rest or str(card or "")
    text = telegram.visible(text.partition(ownertext.TRIGGER)[0])
    for line in text.splitlines():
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
    """(the ask as it goes out on `where`, its buttons, the card opened for More or "").

    On Telegram: the card at rest (a bold headline, the action's words when they add something, one
    italic trigger line, at most CARD_REST_LIMIT characters) with the action's verb, Skip and Edit,
    plus More when part of it is folded; More opens the whole card, the action's exact words and
    the trigger (who asked, where, their whole words) each once. An ask that needs his words
    (answer=True) is who asked and where, the question, and their words behind More, with no
    verb or Skip. On iMessage, and any channel without buttons: the whole of it as one text, the
    card opened under the headline, no reply line (a tapback or an inline reply answers it)."""
    from .. import telegram
    body = _HANDLE_RE.sub("", str(text or "").rstrip()).rstrip()
    if answer:
        if where != "telegram":
            return plain_quote(ownertext.unfold(body)), None, ""
        rest, full = fold(body)
        markup = option_rows(rid, options) + buttons(rid, always, more=more_label(rest) if full else "",
                                                     decide=False, edit=edit)
        return rest, (markup or None), full
    rest, full = fold(body)
    held = ownertext.CARD_FULL in body or telegram.is_card(body)      # held_card's own two layouts
    open_ = full or rest
    head = headline(req, rest, manager=manager)
    if req is not None and "prepare" not in (getattr(req, "status", None) or {}) and ownertext.TRIGGER not in rest:
        trig = trigger(req, manager)
        if trig:
            # Their words, quoted after DETAIL on a plain ask, are the trigger's words: shown once, there.
            base = open_ if held else ownertext.split_detail(body)[0]
            rest += "\n\n" + ownertext.TRIGGER + _i(_trigger_line(trig, head, opened=False))
            open_ = base + "\n\n" + ownertext.TRIGGER + _i(_trigger_line(trig, head, opened=True))
            full = open_
    if where != "telegram":
        return plain_quote(opened(head, open_, dedupe=held)), None, ""
    shown = with_headline(head, rest)
    if held:
        more = full
    else:
        more = opened(head, open_, dedupe=False) if full else ""
        if more and _norm(more) == _norm(shown):
            more = ""                     # nothing is hidden: no button that opens the same card
    markup = option_rows(rid, options) + buttons(rid, always, more=more_label(shown) if more else "",
                                                 decide=True, verb=action_verb(req, shown), edit=edit)
    return shown, (markup or None), more


def full_text(text: str) -> str:
    """The whole card for the More tap ("" when nothing is folded), kept on the outbox row: the
    action's exact words and the trigger, each once."""
    return fold(text)[1]


def wants_words(req: Any) -> bool:
    """An ask answered with his words, not a yes (a run's question, a goal's choice)."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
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
    try:
        await telegram.edit_message(m.group(1), m.group(2), _base_text(row) + "\n\n" + ownertext.one_line(line, 600))
    except Exception as exc:
        logger.warning("[cards] #%s card could not be updated: %s", rid, type(exc).__name__)
        return False
    settled = getattr(manager, "_cards_settled", None)
    if settled is None:
        settled = manager._cards_settled = {}
    settled[int(rid)] = time.time()
    return True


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
        return await _tap(manager, t)
    finally:
        ownerroute.end_turn(token)


async def _tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    from .. import telegram

    async def say(text: str) -> None:
        try:
            await telegram.answer_tap(t["id"], text)
        except Exception as exc:
            logger.warning("[cards] could not acknowledge a tap: %s", type(exc).__name__)

    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if not owner or str(t.get("from_id") or "") != owner or t.get("is_bot"):
        logger.warning("[cards] refused a tap from a non-owner account on message %s", t.get("message_id"))
        await say("Only the owner can answer this.")
        return {"result": "refused"}
    if t.get("chat_type") != "private" or str(t.get("chat_id") or "") != owner:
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
    if not row or int(meta.get("ask_request_id") or 0) != rid:
        await say("This is not an open ask.")
        return {"result": "unknown"}
    req = manager.store.get_request(rid)
    if req is None:
        await say("This ask no longer exists.")
        return {"result": "unknown"}
    newest = _card_row(manager, rid)
    stale = (newest is not None and int(newest.get("id") or 0) != int(row.get("id") or 0)) or (
        req.state == "pending" and meta.get("card_hash") and meta["card_hash"] != card_hash(req))
    # The card as it was sent (its quoted email included), not Telegram's plain copy of it.
    # (outbox_by_provider_id does not carry the text; the newest card row does, and is this one.)
    t = {**t, "text": str((newest or {}).get("text") or row.get("text") or "") or t.get("text") or ""}
    if stale:
        await say("A newer card replaced this one. Nothing was done.")
        await _edit_tapped(t, "Replaced by a newer card. Nothing was done.")
        return {"result": "stale"}
    if choice in ("more", "less"):
        full = str(meta.get("card_more") or "")
        # Opened: the whole card, the trigger in full included. An older card whose trigger was an
        # internal prompt (a reply wrapper) keeps its callback but never shows that trigger.
        if full:
            from . import cleantext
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
        from . import goals as _goals
        if req.state not in ("pending", _goals.ASKED_STATE):
            markup = [r for r in markup if not any(_DATA_RE.match(str(b.get("callback_data") or ""))
                                                   and (_DATA_RE.match(b["callback_data"]).group(2) in ("yes", "no", "always")
                                                        or _DATA_RE.match(b["callback_data"]).group(2).startswith("o"))
                                                   for b in r)]
        from .. import telegram as tg
        try:
            await tg.edit_message(t["chat_id"], t["message_id"], full if choice == "more" else rest, buttons=markup)
        except Exception as exc:
            logger.warning("[cards] #%s could not %s the card: %s", rid, choice, type(exc).__name__)
        await say("")
        return {"result": "opened" if choice == "more" else "folded"}
    if choice == "edit":
        if req.state != "pending":
            await say("Already resolved.")
            return {"result": "already"}
        manager.store.set_state(req.id, "pending", status={**(req.status or {}), "card_edit_at": time.time()})
        await say("Editing")
        await telegram.edit_message(t["chat_id"], t["message_id"], "Changes?", buttons=[])
        return {"result": "editing"}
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
        if goal_ask:
            # A goal's one question is answered where his typed answer is (goals.decide).
            out = await goals.decide(manager, req, answer)
        else:
            out = await manager.decide_request(rid, "answer", actor="Aaron", source="telegram card", note=answer)
        if out.get("ok"):
            await say(ownertext.one_line(answer, 180))
            if float((getattr(manager, "_cards_settled", None) or {}).get(rid, 0)) < started:
                await _edit_tapped(t, answer)
            return {"result": "answered", "answer": answer}
        fresh = manager.store.get_request(rid) or req
        said = str(out.get("error") or out.get("reply") or manager.already_text(fresh))
        await say(ownertext.one_line(said, 180))
        await _edit_tapped(t, said)
        return {"result": "already"}
    started = time.time()
    remembered = None
    if choice == "always":
        from . import alwaysrules
        held = (req.status or {}).get("confirm") or {}
        remembered = alwaysrules.add(manager.store, str(held.get("tool") or ""), held.get("args") or {},
                                     by=f"card #{rid}") if held.get("tool") else None
        if remembered is None:
            await say("This one is asked every time. Nothing was remembered.")
            return {"result": "refused"}
        choice = "yes"
    if (req.status or {}).get("suggestion_id"):
        from . import suggestions
        out = await suggestions.decide(manager, rid, choice)
    else:
        out = await manager.decide_request(rid, choice, actor="Aaron", source="telegram card")
    if out.get("ok"):
        line = "Started" if choice == "yes" else "Skipped"
        if remembered is not None:
            line = "Always allowed: " + remembered["label"]
        await say(ownertext.one_line(line, 180))
        if float((getattr(manager, "_cards_settled", None) or {}).get(rid, 0)) < started:
            await _edit_tapped(t, line + ("." if choice == "yes" else ". Nothing was done."))
        return {"result": "approved" if choice == "yes" else "rejected"}
    fresh = manager.store.get_request(rid) or req
    said = str(out.get("error") or out.get("reply") or manager.already_text(fresh))
    await say(ownertext.one_line(said, 180))
    await _edit_tapped(t, said)
    return {"result": "already"}


async def _edit_tapped(t: Dict[str, Any], line: str) -> None:
    from .. import telegram
    base = _strip_outcome(t.get("text") or "")
    try:
        await telegram.edit_message(t["chat_id"], t["message_id"], base + "\n\n" + ownertext.one_line(line, 600))
    except Exception as exc:
        logger.warning("[cards] could not update the tapped card: %s", type(exc).__name__)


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
    confirm = (req.status or {}).get("confirm") or {}
    if not confirm.get("tool"):
        return {"error": "not a held write"}
    if confirm.get("prepared"):
        from . import prepare
        text = await prepare.ask_text(manager, req, confirm)
    else:
        text = await held_card(manager, req, confirm)
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except ValueError:
        meta = {}
    always = any(b.get("callback_data", "").endswith(":always") for r in meta.get("telegram_buttons") or [] for b in r)
    rest, markup, full = render(text, int(rid), "telegram", always=always, req=req, manager=manager)
    await telegram.edit_message(m.group(1), m.group(2), rest, buttons=markup)
    meta = {k: v for k, v in meta.items() if k != "card_more"}
    meta["telegram_buttons"] = markup
    if full:
        meta["card_more"] = full
    meta["card_hash"] = card_hash(req)
    manager.store.set_outbox_text(int(row["id"]), rest)
    manager.store.set_outbox_meta(int(row["id"]), meta)
    return {"text": telegram.visible(rest), "buttons": markup, "opened": telegram.visible(full)}


async def dry_render(manager: Any, rid: int, *, reader: Any = None) -> Dict[str, Any]:
    """How an open ask looks as a card on each channel, without sending or saving anything. An ask
    from an email made before its email was kept on it reads the email for this render only."""
    import copy
    from .. import telegram
    req = manager.store.get_request(int(rid))
    if req is None:
        return {"error": "no such ask"}
    confirm = (req.status or {}).get("confirm") or {}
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
    tg, markup, opened_text = render(text, req.id, "telegram", req=req, manager=manager)
    im, _ = deliverable(text, req.id, "imessage", req=req, manager=manager)
    if telegram.is_card(tg):
        return {"telegram": telegram.visible(tg), "telegram_html": telegram.to_html(tg), "buttons": markup,
                "telegram_opened": telegram.visible(opened_text),
                "telegram_opened_html": telegram.to_html(opened_text) if opened_text else "", "imessage": im}
    shown, entities = telegram.render(telegram.fit(tg))
    opened, _ = telegram.render(telegram.fit(opened_text))
    return {"telegram": shown, "entities": entities, "buttons": markup, "telegram_opened": opened,
            "imessage": im}
