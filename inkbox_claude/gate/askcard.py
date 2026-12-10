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
_DATA_RE = re.compile(r"^ask:(\d{1,12}):(yes|no|always|more|less)$")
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
        return {"kind": "text", "who": str(args.get("chat") or "them"), "fields": fields,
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
            parts.append(f"{who} wrote “{ownertext.one_line(words, 90)}” ({where}).")
        else:
            parts.append(ownertext.one_line(p.get("task") or "", 200))
    else:
        said = str(getattr(req, "original_message", "") or "")
        if "prepare" in status or said.startswith("Nobody asked for this."):
            said = str(getattr(req, "summary", "") or "")      # a prepared run's prompt is not anyone's words
        words = ownertext.one_line(ownertext.scrub(said), 90)
        stamp = when_text(getattr(req, "created_at", 0) or 0)
        own, asker, group = True, "", ""
        if manager is not None:
            try:
                own = bool(manager._asked_by_owner(req))
                if not own:
                    asker = manager._ask_who(req)
                    group = manager._ask_group(req)
                    words = ownertext.one_line(manager._ask_words(req), 90) or words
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
    a short block, each line starting with "> "."""
    from .. import telegram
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


async def held_card(manager: Any, req: Any, confirm: Dict[str, Any], *, extra_why: str = "",
                    lead_why: str = "") -> str:
    """One held write as a card, without its reply line (deliverable() adds that per channel)."""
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
        d = {"kind": _system(tool), "who": short.replace("_", " "), "fields": [], "content": phrase}
    head = f"{d['kind']} → {ownertext.one_line(ownertext.scrub(d['who']), HEAD_LIMIT)}"
    if p.get("revised"):
        head += ", revised"
    fields = [ownertext.one_line(ownertext.scrub(f, ids=False), 200) for f in d["fields"] if f]
    # lead_why comes first and stands on its own (a hand-off's "the coding run found ..."); the run's
    # own Why follows it, and the generic fallback is not added under it.
    why = why_for(req, confirm, manager) if (not lead_why or confirm.get("why")) else ""
    if lead_why:
        # Whole here: the card at rest keeps its first sentence, the rest shows behind the tap.
        why = (ownertext.scrub(lead_why) + " " + why).strip()
    # The line under the header is the actual thing that will happen (Aaron, 2026-12-10, looking at
    # the cards: "what is the actual task here?"): for a message, its exact words (cut to fit, whole
    # behind the tap); for an agent, its one-line task; otherwise the call's first field.
    task = _task_line(d, content=_unmark(d.get("content") or ""), fields=fields)
    rest = [head]
    if task:
        task_room = min(TASK_REST_LIMIT, REST_LIMIT - len(head) - 1 - WHY_MIN - len("\nWhy: "))
        task = ownertext.one_line(task, max(20, task_room))
        rest.append(task)
    whole_why = ""
    if why:
        # One sentence, and the card at rest never passes REST_LIMIT; a longer Why is shown whole
        # behind the tap.
        room = REST_LIMIT - len("\n".join(rest)) - len("\nWhy: ")
        short = ownertext.fit_sentences(why, min(WHY_LIMIT, room))
        if len(short) > room:
            short = ownertext.one_line(short, room - 1)
        full_line, short_line = ownertext.one_line(why), ownertext.one_line(short)
        if short_line != full_line:
            # Behind the tap: only what the card at rest left out (the whole Why when it was cut
            # inside a sentence), so nothing is said twice.
            whole_why = (full_line[len(short_line):].strip() if full_line.startswith(short_line)
                         else "Why: " + full_line)
        rest.append("Why: " + short)
    # The exact content that goes out: never cleaned, scrubbed, shortened or rephrased (only the
    # two private-use characters that mark a quoted block are kept out of it).
    content = _unmark(d.get("content") or "")
    more: List[str] = []
    if whole_why:
        more.append(_unmark(whole_why))
    if fields:
        more.append(_unmark("\n".join(fields)))
    if extra_why:
        # The sibling cards of a several-write job: behind the tap, never on the card at rest.
        more.append(_unmark(ownertext.one_line(ownertext.scrub(extra_why), 400)))
    email = card_email(req) if not d.get("fold") else None
    tail: List[str] = []
    if content.strip():
        tail.append(content.strip("\n"))
    attachments = prepare.attachment_names(args)
    if attachments and not any(re.match(r"files?:", f) or "files:" in f or f.startswith("with ") for f in d["fields"]):
        tail.append(_unmark("Attachments: " + ", ".join(attachments)))
    if email:
        # The email that triggered it, before the draft; the draft is never cut for it.
        used = len("\n\n".join(rest + more + tail)) + QUOTE_RESERVE
        quote = email_quote(email, text_of_subject(args), min(QUOTE_BUDGET, 4096 - used))
        if quote:
            more.append(quote)
    more += tail
    text = _unmark("\n".join(rest))
    if more:
        text += "\n\n" + ownertext.DETAIL + "\n\n".join(more)
    return text


def _task_line(d: Dict[str, Any], *, content: str, fields: List[str]) -> str:
    """What the card's call will actually do, in one line (before cutting to fit)."""
    if d.get("kind") == "agent":
        # With a repo the one-line task is the first field; without, it is already the header.
        return fields[0] if fields else ""
    if d.get("kind") in _MESSAGE_KINDS and content.strip():
        return ownertext.one_line(content)       # the exact words that go out
    if fields:
        return fields[0]                         # a merge's summary, an event's title, a quiz's name
    return ownertext.one_line(content) if content.strip() and not d.get("fold") else ""


def text_of_subject(args: Dict[str, Any]) -> str:
    value = (args or {}).get("subject")
    return value if isinstance(value, str) else ""


# ---------------------------------------------------------------------------------------------
# delivery: the reply line per channel, and the buttons
# ---------------------------------------------------------------------------------------------

def buttons(rid: int, always: bool = False, *, more: str = "", decide: bool = True) -> list:
    """The card's buttons. `more` is the label of the button that opens the rest of the card
    ("Details", or "Brief" on an agent card); "Hide" folds it again. An ask that needs his words
    (decide=False) has no Approve / Reject."""
    row = []
    if decide:
        row = [{"text": "Approve", "callback_data": f"ask:{int(rid)}:yes"},
               {"text": "Reject", "callback_data": f"ask:{int(rid)}:no"}]
        if always:
            # Remembers this tool and kind of call (alwaysrules.py); never offered for the held class.
            row.append({"text": "Always", "callback_data": f"ask:{int(rid)}:always"})
    rows = [row] if row else []
    if more:
        rows.append([{"text": more, "callback_data": f"ask:{int(rid)}:{'less' if more == 'Hide' else 'more'}"}])
    return rows


def toggled(markup: Any, *, opened: bool, label: str) -> list:
    """The same buttons with the Details / Brief button swapped for Hide (opened) or back."""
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
    """(the card at rest, the whole card or "" when nothing is folded) for Telegram. The part
    before DETAIL is the card at rest; when even that passes REST_LIMIT it is cut at a word and
    the whole of it moves behind the tap too."""
    from .. import telegram
    body = _HANDLE_RE.sub("", str(text or "").rstrip()).rstrip()
    rest, detail = ownertext.split_detail(body)
    full = ownertext.unfold(body).strip()
    shown = telegram.visible(rest)
    if len(shown) > REST_LIMIT:
        return telegram.cut_words(shown, REST_LIMIT), full
    return rest, (full if detail else "")


def more_label(rest: str) -> str:
    return "Brief" if str(rest or "").startswith("agent → ") else "Details"


def pointless(card: str) -> str:
    """The card's own line saying its call does not serve the task, or ""."""
    for line in str(card or "").splitlines():
        if line.startswith("Why:"):
            continue
        if _POINTLESS_RE.search(line):
            return ownertext.one_line(line.strip(), 300)
    return ""


def parse_data(data: str) -> Tuple[Optional[int], str]:
    m = _DATA_RE.match(str(data or ""))
    return (int(m.group(1)), m.group(2)) if m else (None, "")


def deliverable(text: str, rid: int, where: str, *, edit: bool = True,
                always: bool = False, answer: bool = False) -> Tuple[str, Optional[list]]:
    """The ask as it goes out on `where`. On Telegram: only the card at rest (fold()) with Approve
    and Reject, plus a Details / Brief button when more of it is folded; an ask that needs his words
    (answer=True) gets no Approve / Reject. On iMessage: the whole of it as one text, no reply line
    (a tapback or an inline reply answers it)."""
    if where != "telegram":
        body = _HANDLE_RE.sub("", ownertext.unfold(str(text or "").rstrip())).rstrip()
        return plain_quote(body), None
    rest, full = fold(text)
    markup = buttons(rid, always, more=more_label(rest) if full else "", decide=not answer)
    return rest, (markup or None)


def full_text(text: str) -> str:
    """The whole card for the Details tap ("" when nothing is folded), kept on the outbox row."""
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
        if not full:
            await say("")
            return {"result": "unknown"}
        rest = str(t.get("text") or "")
        label = more_label(rest)
        markup = toggled(meta.get("telegram_buttons"), opened=choice == "more", label=label)
        if req.state != "pending":
            markup = [r for r in markup if not any(_DATA_RE.match(str(b.get("callback_data") or ""))
                                                   and _DATA_RE.match(b["callback_data"]).group(2) in ("yes", "no", "always")
                                                   for b in r)]
        from .. import telegram as tg
        try:
            await tg.edit_message(t["chat_id"], t["message_id"], full if choice == "more" else rest, buttons=markup)
        except Exception as exc:
            logger.warning("[cards] #%s could not %s the card: %s", rid, choice, type(exc).__name__)
        await say("")
        return {"result": "opened" if choice == "more" else "folded"}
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
        line = "Approved" if choice == "yes" else "Rejected"
        if remembered is not None:
            line = "Approved, and always from now on: " + remembered["label"]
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
    rest, markup = deliverable(text, int(rid), "telegram", always=always)
    full = full_text(text)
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
    tg, markup = deliverable(text, req.id, "telegram")
    shown, entities = telegram.render(telegram.fit(tg))
    opened, _ = telegram.render(telegram.fit(full_text(text)))
    im, _ = deliverable(text, req.id, "imessage")
    return {"telegram": shown, "entities": entities, "buttons": markup, "telegram_opened": opened,
            "imessage": im}
