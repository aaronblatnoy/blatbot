"""How a run ends, and where its messages go.

A run ends one of three ways: it sends a message (send_message), it decides nothing
needs to be sent (nothing_to_send), or it stops to ask the owner (ASK_TOOL_NAME, or any other
call the permission hook defers). This module holds the tools for the first two and
the answer side of the third, plus the one place that decides which surface a message
goes out on: iMessage, text message and email through Inkbox, or Telegram through the
bot. Every send still goes through the permission hook and the outbox.
"""

from __future__ import annotations

from inkbox_claude.instance import ASSISTANT as _ASSISTANT, ASSISTANT_UPPER as _ASSISTANT_UPPER, ASSISTANT_EMAIL as _ASSISTANT_EMAIL, SERVER_NAME as _SERVER_NAME, OWNER_FIRST as _OWNER_FIRST, OWNER_NAME as _OWNER_NAME, private as _private  # noqa: F401
import json
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

SEND_TOOL = "mcp__host__send_message"
QUIET_TOOL = "mcp__host__nothing_to_send"
REACH_TOOL = "mcp__host__where_to_reach"
# The host tool a run calls to ask the owner a question. The model sees this name and saved rules may name it,
# so an instance keeps the name it has always used (its private file); a new instance gets the default.
ASK_TOOL_NAME = str(_private("outcomes", "ask_tool", "ask_owner"))
ASK_TOOL = "mcp__host__" + ASK_TOOL_NAME
OUTCOME_TOOLS = (SEND_TOOL, QUIET_TOOL, REACH_TOOL)
ALL_TOOLS = OUTCOME_TOOLS + (ASK_TOOL,)

# The order a surface is picked in when nothing says which one a person uses.
# WhatsApp is last: its line cannot open a conversation with a new contact, so it is
# used when asked for, or to answer a WhatsApp conversation that already exists.
SURFACE_ORDER = ("imessage", "telegram", "sms", "email", "whatsapp")
SURFACE_WORDS = {"imessage": "iMessage", "telegram": "Telegram", "sms": "text message", "email": "email",
                 "whatsapp": "WhatsApp"}
_SURFACE_ALIASES = {
    "imessage": "imessage", "i message": "imessage", "apple": "imessage", "blue": "imessage",
    "telegram": "telegram", "tg": "telegram",
    "sms": "sms", "text": "sms", "text message": "sms", "texts": "sms", "mms": "sms", "phone": "sms",
    "email": "email", "e-mail": "email", "mail": "email",
    "whatsapp": "whatsapp", "whats app": "whatsapp", "wa": "whatsapp",
}
_OWNER_WORDS = {_OWNER_FIRST.lower(), _OWNER_NAME.lower(), "me", "owner", "the owner",
                f"{_OWNER_FIRST.lower()} {_OWNER_NAME.split()[-1][:1].lower()}"}   # first name and last initial
_REQUESTER_WORDS = {"", "requester", "the requester", "sender", "the sender", "them",
                    "the person who asked", "whoever asked", "reply", "this chat", "here"}

ASK_LIMIT = 2


def enabled() -> bool:
    from .settings import get
    try:
        return bool(get("GATE_RUN_OUTCOMES"))
    except Exception:
        return False


def ask_enabled() -> bool:
    from .settings import get
    try:
        from .settings import ASK_SETTING
        return bool(get(ASK_SETTING))
    except Exception:
        return False


from . import channels  # noqa: E402 - the markup of what is kept
from . import cardspec as _cardspec  # noqa: E402 - the email in an answer is laid out by the card code

SEND_MESSAGE_DESCRIPTION = (
    f"SEND A MESSAGE. This is how a run delivers anything to anyone, on any surface {_ASSISTANT} has: "
    "iMessage, text message, email, Telegram or WhatsApp. to is \"requester\" (the person who asked, answered on "
    f"the surface they wrote from: this is how you give them your answer), \"{_OWNER_FIRST.lower()}\", a person's name, or a "
    "group chat's name. surface is optional (imessage, telegram, sms, email, whatsapp): without it the surface they "
    f"last used with {_ASSISTANT} is picked. subject is for email only. The answer says where it went. "
    f"Posting in a Telegram group {_ASSISTANT} is in is done here too: to is the group's name. It needs no extra "
    f"access. What should come from {_OWNER_FIRST} himself on Telegram (his words or a file, to a person or a chat on "
    "his own account) is never sent here: mcp__host__telegram_send sends it from his own account, files included; "
    f"this tool always speaks as {_ASSISTANT}. "
    "SEVERAL FILES FOR ONE PLACE ARE ONE CALL: list every one of them in files; they go together, as one album where the "
    "surface has albums, on one yes. Never one call per file."
)
SEND_MESSAGE_SCHEMA = {"type": "object", "required": ["to", "text"], "properties": {
    "to": {"type": "string", "description": f"\"requester\", \"{_OWNER_FIRST.lower()}\", a person's name, or a group chat's name. "
                                                "Anyone but the requester only when the request's own words name them"},
    "text": {"type": "string", "description": "the whole message, plain text"},
    "surface": {"type": "string", "description": "optional: imessage, telegram, sms, email or whatsapp"},
    "subject": {"type": "string", "description": "email subject, only for email"},
    "images": {"type": "array", "items": {"type": "string"},
               "description": "PNG paths returned by render_image to attach (up to 4), on any surface"},
    "files": {"type": "array", "items": {"type": "string"},
              "description": "every file to attach, in one call: the stored paths of files you already hold (sent or "
                             "received here), or the paths change_mac_work fetched, exactly as given"},
    "emails": _cardspec.ANSWER_EMAIL_SCHEMA}}
NOTHING_TO_SEND_DESCRIPTION = (
    "END WITHOUT SENDING ANYTHING. Call this when this run has nothing worth telling anyone (for example a "
    "check found nothing new). It is recorded on the task with your reason and nothing is sent. Then stop."
)
NOTHING_TO_SEND_SCHEMA = {"type": "object", "required": ["reason"], "properties": {
    "reason": {"type": "string", "description": "one plain sentence: why nothing needs to be sent"},
    "no_reply": {"type": "boolean", "description": (
        f"true only when {_OWNER_FIRST}'s own change for this work says no reply is to be written (gate/editanswer.py)")}}}
WHERE_TO_REACH_DESCRIPTION = (
    "WHERE CAN SOMEONE BE REACHED: lists the surfaces on record for a person or group chat (iMessage, text "
    "message, email, Telegram, WhatsApp) and which one send_message would use. Read-only."
)
WHERE_TO_REACH_SCHEMA = {"type": "object", "required": ["person"], "properties": {
    "person": {"type": "string", "description": f"\"requester\", \"{_OWNER_FIRST.lower()}\", a person's name or a group chat's name"}}}
# His own message asking for work is his yes to that work (2026-12-15: a run he asked to add filters stopped
# to ask "Shall I make the filters?"). Handed to every run, in the ask tool's description and the run's endings.
OWN_REQUEST_IS_HIS_YES = (
    f"When {_OWNER_FIRST}'s own message asks for work, that message is his yes to it: do the work, never ask "
    "whether to do it (\"Shall I make ...?\", \"Want me to start?\"). For code, that means change_code, which "
    "opens a PR; only the merge waits for his yes, and he gets that ask on his own. Ask only when something is "
    "truly undecided (which of two things he means, a choice only he can make: kind \"input\", with the "
    "choices as options), or before a step his message did not ask for that goes out to others or cannot be "
    "undone (a send, a merge, a delete, a payment), when a tool's answer says the step needs his yes, or when "
    "his message itself asks you to check with him first."
)
ASK_DESCRIPTION = (
    f"ASK {_OWNER_FIRST.upper()}. When an essential detail is missing, or a decision only {_OWNER_FIRST} can make is needed, ask him "
    "here instead of stopping with \"missing X\". kind \"input\" asks for a detail or a choice; kind "
    "\"permission\" asks a yes or no. The run pauses and continues with his answer as this tool's result. "
    f"{OWN_REQUEST_IS_HIS_YES} "
    "For access to a system you were not given, use request_access instead. The question is one complete, "
    "natural sentence a capable assistant would say aloud (two only when it truly asks two things): a verb, "
    "what is needed and what for, people and things by name, to him as \"you\" (the chat or subject is added "
    "in bold for you). Short is good; clipped is not: never a list of nouns with a question mark, a label, a "
    "command to him, or how to do something. Not \"Dana Lee's email and the time on the 19th, for the "
    "invite?\" but \"What is Dana Lee's email, and what time on the 19th should the invite be?\" A question "
    "that is not a sentence is sent back once to reword. Pass options when the answers are knowable, so he "
    "can tap one; a short choice whose answers are its buttons is fine (\"Morning or afternoon?\"). If his "
    "answer does not settle it, ask again in fewer words or with options; never tell him his answer did not "
    "help or that you asked before."
)
ASK_SCHEMA = {"type": "object", "required": ["question", "kind"], "properties": {
    "question": {"type": "string", "description": "the question as one complete, natural sentence addressed "
                                                  "to him as you, e.g. \"Who should the budget summary go to?\""},
    "kind": {"type": "string", "enum": ["permission", "input"]},
    "options": {"type": "array", "maxItems": 4, "items": {"type": "string"},
                "description": "kind input only: the possible answers when they are knowable (names, short "
                               "choices); each becomes a button he can tap, shown whole: at most 30 characters"},
    "ends": {"type": "array", "maxItems": 4, "items": {"type": "string"},
             "description": "which of the options call the work off (\"Drop it\", \"Never mind\"), copied exactly: "
                            "picking one ends this request, and nothing more is done"}}}


def misnamed_question(args: Dict[str, Any]) -> str:
    """When the ask tool got its question under another parameter name (text, message, prompt), what to do
    instead, naming the parameter; "" when no other parameter carries words. 2026-12-13: four calls put
    the question under text and were each told "Give the question in one short line.", which was not
    what was wrong."""
    known = set(ASK_SCHEMA["properties"])
    other = [k for k, v in (args or {}).items()
             if k not in known and isinstance(v, str) and len(v.split()) >= 2]
    if not other:
        return ""
    names = ", ".join(sorted(other))
    kind = args.get("kind") if args.get("kind") in ("permission", "input") else '"input" or "permission"'
    return (f"{ASK_TOOL_NAME} takes the question in the parameter named question, not {names}. Call it again with "
            f"question set to the same sentence and kind {kind}"
            + (' (options too, when the answers are knowable).' if 'options' not in (args or {}) else '.'))


def surface_of(word: Any) -> Optional[str]:
    """A surface name from whatever words a run used, or None for none given."""
    w = " ".join(str(word or "").lower().replace("_", " ").split())
    if not w:
        return None
    if w in _SURFACE_ALIASES:
        return _SURFACE_ALIASES[w]
    raise ValueError(f'"{word}" is not a surface. Use imessage, telegram, sms, email or whatsapp.')


def _e164(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 10:
        return "+1" + digits
    return "+" + digits if digits else ""


def _owner_request(manager: Any, req: Any) -> bool:
    """The owner's own request (manager._owner_message: his own chat, or his own message in a group),
    never someone else's in a group he last spoke in."""
    try:
        fn = getattr(manager, "_owner_message", None) or manager._is_owner_request
        return bool(fn(req))
    except Exception:
        return False


def _is_group(meta: Dict[str, Any]) -> bool:
    return (meta or {}).get("conversation_kind") == "group" or bool((meta or {}).get("group_title"))


def _dest(target: str, mode: str, meta: Dict[str, Any], record: str, who: str, *,
          requester: bool = False, owner: bool = False, group: bool = False) -> Dict[str, Any]:
    return {"target": target, "mode": mode, "meta": dict(meta or {}), "record": record or target,
            "who": who, "requester": requester, "owner": owner, "group": group}


def _route_dest(chat_id: str, mode: str, meta: Dict[str, Any], who: str, record: str = "",
                **flags: Any) -> Dict[str, Any]:
    """A destination that replies into a conversation Blatbot already has."""
    meta = dict(meta or {})
    if mode == "telegram":
        tid = str(meta.get("telegram_chat_id") or meta.get("to") or chat_id.removeprefix("tg:"))
        meta = {"telegram_chat_id": tid}
        chat_id = chat_id if chat_id.startswith("tg:") else f"tg:{tid}"
    return _dest(chat_id, mode, meta, record or chat_id, who, **flags)


# -- who the owner is --------------------------------------------------------------

def _owner_surfaces(manager: Any) -> Dict[str, Dict[str, Any]]:
    from .manager import OWNER_THREAD
    out: Dict[str, Dict[str, Any]] = {}
    conv = str(getattr(manager, "approver_conv", "") or "")
    if conv:
        out["imessage"] = _dest(f"imessage:{conv}", "imessage", {"conversation_id": conv}, OWNER_THREAD,
                                _OWNER_FIRST, owner=True)
    tg = str(getattr(manager, "approver_telegram_id", "") or "")
    if tg:
        out["telegram"] = _dest(f"tg:{tg}", "telegram", {"telegram_chat_id": tg}, OWNER_THREAD,
                                _OWNER_FIRST, owner=True)
    phone = _e164(getattr(manager, "approver_phone", "") or "")
    if phone:
        out["sms"] = _dest(f"sms:{phone}", "sms", {"to": phone}, OWNER_THREAD, _OWNER_FIRST, owner=True)
        out["whatsapp"] = _dest(f"whatsapp:{phone}", "whatsapp", {"whatsapp_to": phone}, OWNER_THREAD,
                                _OWNER_FIRST, owner=True)
    try:
        pid = manager.store.commander_person_id()
        person = manager.store.get_person(pid) if pid else None
        emails = [c for c in (person or {}).get("contacts") or [] if c.get("kind") == "email"]
        if emails:
            addr = str(emails[0].get("raw_value") or emails[0].get("value"))
            out["email"] = _dest(f"email:{addr}", "email", {"to": addr, "_inkbox_tool": True},
                                 OWNER_THREAD, _OWNER_FIRST, owner=True)
    except Exception as exc:
        logger.debug(f"[outcomes] no email on record for {_OWNER_FIRST}: %s", exc)
    return out


def _owner_recent(manager: Any) -> Optional[str]:
    """The surface the owner last used with Blatbot."""
    try:
        for row in manager.store.thread_routes(manager.store.owner_threads()):
            if row["mode"] in SURFACE_ORDER and not _is_group(row["meta"]):
                return row["mode"]
    except Exception as exc:
        logger.debug(f"[outcomes] could not read {_OWNER_FIRST}'s recent surface: %s", exc)
    return None


def _to_owner(manager: Any, req: Any, surface: Optional[str]) -> Dict[str, Any]:
    options = _owner_surfaces(manager)
    if surface:
        if surface not in options:
            raise ValueError(f"{_OWNER_FIRST} has no {SURFACE_WORDS[surface]} on record. "
                             f"He can be reached on: {_words(options)}.")
        return options[surface]
    from . import ownerroute
    # Wherever the question is from, that is where the answer goes (the owner, 2026-12-20): a request he
    # asked for in the console, or on any surface of his that is not one of his two private chats, is
    # answered on that request's own chat (ownerroute.asked_on), and nowhere else.
    origin = ownerroute.asked_on(manager, req)
    if origin is not None:
        from .manager import OWNER_THREAD
        o_target, o_mode, o_meta = origin
        if _is_group(o_meta):
            # Asked in a group: he is answered in that group, by whatever name the run calls him.
            return _to_requester(manager, req, None)
        return _route_dest(o_target, o_mode, o_meta, _OWNER_FIRST, record=OWNER_THREAD, owner=True)
    # The conversation he is in right now, when this run is answering something he wrote: the chat he
    # started it in, or the one he last wrote about it on (ownerroute.request_channel).
    own = ownerroute.request_channel(manager, req) if req is not None else ""
    if own in options:
        return options[own]
    if (req is not None and _owner_request(manager, req) and req.mode in options and not req.schedule_id
            and not ownerroute.is_automatic(req)):
        return options[req.mode]
    # Anything it sends him on its own (a feed notice, a goal or schedule report, a run nobody
    # asked for in a message): his updates chat, or the chat he is talking in right now.
    picked = ownerroute.pick(manager)
    if picked in options:
        return options[picked]
    recent = _owner_recent(manager)
    if recent in options:
        return options[recent]
    for s in SURFACE_ORDER:
        if s in options:
            return options[s]
    raise ValueError(f"{_OWNER_FIRST} has no surface on record.")


def _words(options: Dict[str, Any]) -> str:
    names = [SURFACE_WORDS[s] for s in SURFACE_ORDER if s in options]
    return ", ".join(names) if names else "nothing"


# -- the person who asked --------------------------------------------------------

def _schedule_origin(manager: Any, req: Any) -> Optional[Dict[str, Any]]:
    try:
        sched = manager.store.get_schedule(req.schedule_id)
    except Exception:
        sched = None
    if sched is None:
        return None
    mode = str(getattr(sched, "origin_mode", "") or "")
    raw = str(getattr(sched, "origin_chat_id", "") or "")
    if not mode or mode == "console" or not raw or mode not in SURFACE_ORDER:
        return None
    target, meta = raw, {}
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
            target = str(parsed.get("chat_id") or "")
            meta = dict(parsed.get("meta") or {})
        except Exception:
            return None
    if not target:
        return None
    title = " ".join(str(meta.get("group_title") or "").split())
    group = _is_group(meta)
    who = f'the "{title}" group' if title else ("the group chat" if group else _OWNER_FIRST)
    from .manager import OWNER_THREAD
    return _route_dest(target, mode, meta, who, record=target if group else OWNER_THREAD,
                       requester=True, owner=not group, group=group)


def _to_requester(manager: Any, req: Any, surface: Optional[str]) -> Dict[str, Any]:
    if req is None:
        raise ValueError("This run has no one who asked; name who the message is for.")
    if req.schedule_id:
        origin = _schedule_origin(manager, req)
        from . import ownerroute
        if origin is not None and surface is None and ownerroute.is_owner_dm(manager, origin["target"]):
            # A schedule's report to him in his own chat is something it sends on its own: his
            # updates chat (ownerroute), not necessarily the one he set the schedule up in.
            dest = _to_owner(manager, req, None)
            dest["requester"] = True
            return dest
        if origin is not None and (surface is None or surface == origin["mode"]):
            return origin
        dest = _to_owner(manager, req, surface)
        dest["requester"] = True
        return dest
    owner = _owner_request(manager, req)
    route = None
    try:
        route = manager.store.thread_route(req.chat_id)
    except Exception:
        route = None
    meta = dict((route or {}).get("meta") or {})
    mode = req.mode or (route or {}).get("mode") or ""
    try:
        session = manager.get(req.chat_id)
        if session.mode == mode and session.reply_meta:
            meta.update(session.reply_meta)
    except Exception:
        pass
    group = _is_group(meta)
    from .manager import OWNER_THREAD
    from . import ownerroute
    moved = ownerroute.request_channel(manager, req)
    if owner and not group and (mode not in SURFACE_ORDER or (surface and surface != mode)
                                or req.chat_id == OWNER_THREAD or ownerroute.is_automatic(req)
                                or (moved and moved != mode and not surface)):
        # Also his request that he has since taken to his other chat: the answer goes there.
        # Also a run nobody asked for in a message (a follow-up firing): its report to him is
        # something it sends on its own, so it goes to his updates chat (ownerroute).
        # The owner asked on a call, or wants it somewhere else: his own surfaces.
        dest = _to_owner(manager, req, surface)
        dest["requester"] = True
        return dest
    if mode == "voice" or (surface and surface != mode):
        if group:
            raise ValueError("The person asked in a group chat; answer there without naming a surface.")
        person = _person_for_handles(manager, [req.sender])
        if person is not None:
            dest = _to_person(manager, req, person, surface or ("sms" if mode == "voice" else None))
            dest["requester"] = True
            return dest
        number = _e164(req.sender) if len(re.sub(r"\D", "", req.sender or "")) >= 7 else ""
        if (surface or "sms") == "sms" and number:
            return _dest(f"sms:{number}", "sms", {"to": number, "sender": number}, req.chat_id,
                         req.sender_name or "the person who asked", requester=True)
        raise ValueError("The person who asked can only be answered where they wrote from.")
    from .manager import OWNER_THREAD
    record = OWNER_THREAD if (owner and not group) else req.chat_id
    title = " ".join(str(meta.get("group_title") or "").split())
    # A group is named as the group, never as the person who wrote in it: an untitled group
    # read "sent to the owner" in the log and the notice when it went to the group
    # (2026-11-28, #655), which looked like a reply to his own chat.
    who = (f'the "{title}" group' if group and title else "the group chat" if group else
           _OWNER_FIRST if owner else (req.sender_name or "the person who asked"))
    return _route_dest(req.chat_id, mode, meta, who, record=record, requester=True,
                       owner=owner and not group, group=group)


# -- anyone else -----------------------------------------------------------------

def _person_for_handles(manager: Any, handles: List[str]) -> Optional[Dict[str, Any]]:
    try:
        found = manager.store.resolve_handles([h for h in handles if h])
        if found.get("person_id") and not found.get("conflict"):
            return manager.store.get_person(found["person_id"])
    except Exception:
        pass
    return None


def _find_person(manager: Any, name: str) -> Optional[Dict[str, Any]]:
    store = manager.store
    kind = store.guess_contact_kind(name)
    if kind in ("email", "phone", "telegram"):
        try:
            contact = store.find_contact(kind, name)
            if contact and contact.get("person_id"):
                return store.get_person(contact["person_id"])
        except Exception:
            pass
        return None
    needle = " ".join(name.lower().split())
    people = [p for p in store.list_people() if str(p.get("display") or "").strip()]
    exact = [p for p in people if " ".join(str(p["display"]).lower().split()) == needle]
    if len(exact) == 1:
        return exact[0]
    first = [p for p in people if str(p["display"]).lower().split()[:1] == needle.split()[:1]
             and (len(needle.split()) == 1 or needle in str(p["display"]).lower())]
    if len(first) == 1:
        return first[0]
    contains = [p for p in people if needle and needle in str(p["display"]).lower()]
    if len(contains) == 1:
        return contains[0]
    if len(exact) + len(first) + len(contains) > 1:
        names = sorted({str(p["display"]) for p in exact + first + contains})
        raise ValueError(f'"{name}" matches more than one person: {", ".join(names)}. Use the full name.')
    return None


def _person_options(manager: Any, person: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Every surface this person can be sent to, built from their contacts."""
    who = str(person.get("display") or "them")
    out: Dict[str, Dict[str, Any]] = {}
    for c in person.get("contacts") or []:
        kind, raw = c.get("kind"), str(c.get("raw_value") or c.get("value") or "")
        if kind == "phone" and _e164(raw):
            phone = _e164(raw)
            out.setdefault("imessage", _dest(f"imessage:{phone}", "imessage", {"imessage_to": phone},
                                             f"imessage:{phone}", who))
            out.setdefault("sms", _dest(f"sms:{phone}", "sms", {"to": phone}, f"sms:{phone}", who))
            out.setdefault("whatsapp", _dest(f"whatsapp:{phone}", "whatsapp", {"whatsapp_to": phone},
                                             f"whatsapp:{phone}", who))
        elif kind == "telegram" and raw:
            tid = raw.split(":", 1)[1] if raw.lower().startswith("telegram:") else raw
            out.setdefault("telegram", _dest(f"tg:{tid}", "telegram", {"telegram_chat_id": tid},
                                             f"tg:{tid}", who))
        elif kind == "email" and "@" in raw:
            out.setdefault("email", _dest(f"email:{raw}", "email", {"to": raw, "_inkbox_tool": True},
                                          f"email:{raw}", who))
    return out


def _person_recent(manager: Any, person: Dict[str, Any]) -> List[Dict[str, Any]]:
    """This person's own conversations with Blatbot, most recent first."""
    try:
        chats = manager.store.memory_chats_for_person(person["id"])
        return [r for r in manager.store.thread_routes(chats)
                if r["mode"] in SURFACE_ORDER and not _is_group(r["meta"])]
    except Exception as exc:
        logger.debug("[outcomes] could not read recent chats for %s: %s", person.get("id"), exc)
        return []


def _to_person(manager: Any, req: Any, person: Dict[str, Any], surface: Optional[str]) -> Dict[str, Any]:
    who = str(person.get("display") or "them")
    try:
        if person.get("id") and person["id"] == manager.store.commander_person_id():
            return _to_owner(manager, req, surface)
    except Exception:
        pass
    recent = _person_recent(manager, person)
    options = _person_options(manager, person)
    for row in recent:
        # A conversation they already have with Blatbot is replied into as it is.
        if surface is None or row["mode"] == surface:
            if row["mode"] == "imessage" and not row["meta"].get("conversation_id") and surface is None:
                continue
            return _route_dest(row["chat_id"], row["mode"], row["meta"], who)
    if surface:
        if surface not in options:
            raise ValueError(f"{who} has no {SURFACE_WORDS[surface]} on record. "
                             f"They can be reached on: {_words(options)}.")
        return options[surface]
    for s in SURFACE_ORDER:
        if s in options:
            return options[s]
    raise ValueError(f"There is no way to reach {who} on record.")


def _asked_in_group(manager: Any, req: Any) -> Optional[Dict[str, Any]]:
    """The group chat a one-off request was asked in, or None when it was not asked in one."""
    if req is None or getattr(req, "schedule_id", None):
        return None
    try:
        mine = _to_requester(manager, req, None)
    except Exception:
        return None
    return mine if mine.get("group") else None


def resolve(manager: Any, req: Any, to: Any, surface: Any = None) -> Dict[str, Any]:
    """Where one message goes. Raises ValueError with a plain sentence when it cannot."""
    if manager is None:
        raise ValueError("Sending is unavailable for this run.")
    want = surface_of(surface)
    name = " ".join(str(to or "").split())
    low = name.lower()
    if low in _REQUESTER_WORDS:
        dest = _to_requester(manager, req, want)
    elif low in _OWNER_WORDS:
        dest = _to_owner(manager, req, want)
    else:
        group = None
        try:
            group = manager.store.find_group_chat_by_name(name)
        except Exception:
            group = None
        if group is not None:
            mode = str(group.get("channel") or "")
            if want and want != mode:
                raise ValueError(f'The "{group["title"]}" group is on {SURFACE_WORDS.get(mode, mode)}; '
                                 "leave surface out to post there.")
            route = manager.store.thread_route(group["chat_id"]) or {}
            dest = _route_dest(group["chat_id"], mode, route.get("meta") or {},
                               f'the "{group["title"]}" group', group=True)
            # Asked in a group chat, the run answers in that group chat. Which group a
            # message lands in is never the model's pick: a different group named here is
            # replaced by the one the request came from (2026-11-18: an answer went to
            # another group). From the owner's own chat a named group is still honoured.
            # A group he named himself in that message is honoured there too (gate/destination.py).
            home = _asked_in_group(manager, req)
            from . import destination
            if home is not None and home["target"] != dest["target"] and not destination.is_named(
                    manager, req, dest["target"], dest["mode"], dest["meta"]):
                logger.info("[outcomes] #%s named %s; sent where it was asked, %s",
                            getattr(req, "id", "?"), dest["who"], home["who"])
                dest = home
        else:
            person = _find_person(manager, name)
            if person is None:
                kind = manager.store.guess_contact_kind(name)
                if kind == "email":
                    dest = _dest(f"email:{name}", "email", {"to": name, "_inkbox_tool": True},
                                 f"email:{name}", name)
                elif kind == "phone" and _e164(name):
                    phone = _e164(name)
                    dest = (_dest(f"sms:{phone}", "sms", {"to": phone}, f"sms:{phone}", name)
                            if want == "sms" else
                            _dest(f"whatsapp:{phone}", "whatsapp", {"whatsapp_to": phone},
                                  f"whatsapp:{phone}", name)
                            if want == "whatsapp" else
                            _dest(f"imessage:{phone}", "imessage", {"imessage_to": phone},
                                  f"imessage:{phone}", name))
                else:
                    try:
                        titles = [g["title"] for g in manager.store.known_group_chats()][:12]
                    except Exception:
                        titles = []
                    known = (f" Group chats {_ASSISTANT} can post in: " + "; ".join(titles) + "."
                             if titles else "")
                    raise ValueError(f'No person or group chat called "{name}" is on record.{known} '
                                     "Use one of those names exactly, or a person's name.")
                if want and dest["mode"] != want and not (want == "email" and kind == "email"):
                    raise ValueError(f"{name} can only be reached on {SURFACE_WORDS[dest['mode']]}.")
            else:
                dest = _to_person(manager, req, person, want)
    if dest["mode"] not in SURFACE_ORDER:
        raise ValueError(f"{dest['who']} cannot be sent a message on {dest['mode'] or 'that surface'}.")
    # The person who asked is answered however they are named.
    if req is not None and not dest["requester"]:
        try:
            mine = _to_requester(manager, req, None)
            if mine["target"] == dest["target"] or (mine.get("owner") and dest.get("owner")
                                                     and not mine.get("group")):
                dest["requester"] = True
        except Exception:
            pass
    return dest


def describe(dest: Dict[str, Any]) -> str:
    return f"{dest['who']} on {SURFACE_WORDS.get(dest['mode'], dest['mode'])}"


# -- the tools ---------------------------------------------------------------------

def _task_id(manager: Any, req: Any) -> Optional[int]:
    try:
        return manager.store.task_id_for_request(req.id) if req is not None else None
    except Exception:
        return None


async def send_message(args: Dict[str, Any], manager: Any, request: Any,
                       log: Optional[Dict[str, Any]] = None, *, confirmed: bool = False,
                       card_meta: Optional[Dict[str, Any]] = None) -> str:
    """card_meta: a card code laid out for the owner (imsgbrief.py): sent to him as laid out, with its buttons on
    Telegram and plain elsewhere, never cut by the reply rule."""
    feed_run = bool((getattr(request, "status", None) or {}).get("feed_source"))
    if (not enabled() and not feed_run and not confirmed) or manager is None or request is None:
        return "Sending is unavailable for this run. Put the message in your final status."
    text = str(args.get("text") or "").strip()
    emails, email_problems = _cardspec.answer_emails(args.get("emails"))
    if email_problems:
        return "Not sent; call send_message again with these fixed: " + "; ".join(email_problems) + "."
    if not text and not emails and not args.get("images") and not args.get("files"):
        return "Give the text of the message."
    try:
        dest = resolve(manager, request, args.get("to"), args.get("surface"))
    except ValueError as exc:
        return str(exc)
    from . import artifactguard
    refusal = artifactguard.refusal(request, manager, "mcp__host__send_message", args)
    if refusal:
        return refusal
    if feed_run and not confirmed:
        if not dest["owner"] or dest["mode"] == "email" or args.get("images") or args.get("files"):
            return f"Feed runs may send only one short text to {_OWNER_FIRST}."
        if log is not None and (log.get("sends") or log.get("quiet")):
            return "The feed outcome was already recorded. End the run."
        if len(text) > 1200:
            return "Keep the feed update to one short text, at most 1200 characters."
        from . import headsup, notify
        if "prepare" not in (request.status or {}) and headsup.covers_feed(manager, request):
            # He already has this as the heads-up for the request Blatbot took on (gate/headsup.py).
            if log is not None:
                log["quiet"] = "already told by the heads-up for the request in that chat"
            return "Already told directly. Nothing was sent. Stop now."
        if "prepare" not in (request.status or {}) and not notify.allowed("feeds"):
            # A heads-up that needs nothing from him is kept for the console, not texted
            # (gate/notify.py). Items that need him come as asks from prepared actions instead.
            notify.keep(manager, "feeds", text, kind="proactive",
                        meta={"feed_source": (request.status or {}).get("feed_source"), "request_id": request.id})
            if log is not None:
                log["quiet"] = "feed update kept for the console (NOTIFY_FEEDS off)"
            return f"Recorded for {_OWNER_FIRST}'s console; feed updates are not texted. Nothing was sent. Stop now."
    checkback = bool(request.schedule_id or (request.status or {}).get("followup_id"))
    if checkback and not confirmed:
        from . import notify
        if notify.no_change({}, text):
            # A check-back that found nothing new says nothing, to anyone (gate/notify.py).
            if log is not None:
                log["quiet"] = "nothing new: not sent"
            return "Nothing new is never sent. Send nothing, end with CHANGED: no, and stop."
        group = dest.get("meta", {}).get("conversation_kind") == "group" or bool(dest.get("meta", {}).get("group_title"))
        if group and (request.status or {}).get("followup_id") and log is not None and log.get("sends"):
            return "A follow-up posts at most one message to a group. End the run."
    from . import destination
    meta = {**dest["meta"], destination.ABOUT: request.id}
    if dest["requester"] or dest["owner"]:
        meta[destination.TALK] = True           # the answer: it belongs where it was asked (gate/destination.py)
    elif confirmed:
        destination.by_yes(manager, request, dest)      # he pressed the card that shows exactly this place
    if dest["owner"]:
        meta["_request_id"] = request.id
    if card_meta is not None:
        if not dest["owner"]:
            return f"A card goes only to {_OWNER_FIRST}."
        from . import replystyle
        if dest["mode"] == "telegram":
            meta.update({k: v for k, v in card_meta.items() if v is not None})
            meta["_reply_shaped"] = True
        else:
            text = replystyle.plain(text)
    if not confirmed and card_meta is None:
        # A document this request made is looked at before anyone is told about it, and is described
        # only as the look measured it (gate/madedocs.py).
        from . import madedocs
        made_refusal = madedocs.check_message(getattr(request, "id", None), text,
                                              str(getattr(request, "original_message", "") or ""))
        if made_refusal:
            logger.info("[outcomes] #%s message about a made document sent back", request.id)
            return made_refusal
    if not confirmed and dest["owner"] and card_meta is None:
        from . import yescheck
        false_wait = yescheck.refusal(manager, text, request.id)
        if false_wait:
            logger.info("[outcomes] #%s message to the owner sent back (says it waits for a yes nobody asked for)",
                        request.id)
            return false_wait
    if confirmed:
        meta["_prepared_exact"] = True
    elif dest["owner"] and card_meta is None:
        # Missing something only he can give: the message is the question (askwords.py). A message that
        # says what it cannot do, or speaks of him in the third person, goes back to the run to rewrite.
        from . import askwords
        kinds = askwords.found(text)
        if kinds and askwords.sent_back(getattr(request, "id", None)):
            logger.info("[outcomes] #%s message to the owner sent back (%s)", request.id, ", ".join(kinds))
            return askwords.refusal(kinds)
        # A reply to the owner in the run's own words, held to the house rule (replystyle.py):
        # cut to the essentials at send, formatted on Telegram, plain elsewhere.
        meta["_owner_reply"] = True
    # An answer that shows emails: each one laid out as an email is on a card, and checked, here (gate/cardspec.py);
    # an email written into the text by hand is laid out again. It then goes as laid out, never reshaped or folded.
    laid = _cardspec.answer_checked(text, emails, "telegram" if dest["mode"] == "telegram" else "plain",
                                    rid=int(getattr(request, "id", 0) or 0), req=request) if card_meta is None else None
    if laid is not None:
        text = laid[0]
        meta.pop("_owner_reply", None)
        meta["_prepared_exact"] = True
        meta["_reply_shaped"] = True
    if args.get("images"):
        from . import imagetool
        try:
            meta["generated_images"] = imagetool.allowed_image_paths(args.get("images"))
        except ValueError as exc:
            return str(exc)
    if args.get("files"):
        from . import replyfiles, workround
        entries = args.get("files") if isinstance(args.get("files"), list) else []
        paths = [str(f.get("path") or "") if isinstance(f, dict) else str(f) for f in entries]
        # A file the assistant itself holds (one it sent or was sent, gate/replyfiles.py) goes as what it is: a
        # photo as a photo, a clip as a clip. Any other file only as a file fetched from his Mac, as before.
        stored = [p for p in paths if replyfiles.is_stored(p)]
        rest = [p for p in paths if p not in stored]
        try:
            fetched = workround.allowed_files(rest) if rest else []
        except ValueError as exc:
            return str(exc)
        kinds = {p: replyfiles.kind_of_path(p) for p in stored}
        if any(k == "photo" for k in kinds.values()):
            meta["generated_images"] = list(meta.get("generated_images") or []) + [p for p in stored if kinds[p] == "photo"]
        if any(k == "clip" for k in kinds.values()):
            meta["generated_videos"] = [p for p in stored if kinds[p] == "clip"]
        if len(meta.get("generated_images") or []) + len(meta.get("generated_videos") or []) > 1:
            meta["as_album"] = True         # shown together, as one album where the channel has them (gateway)
        others = [p for p in stored if kinds[p] not in ("photo", "clip")] + fetched
        if others:
            meta["generated_files"] = others
    subject = str(args.get("subject") or "").strip()
    if dest["mode"] == "email":
        if subject:
            meta["subject"] = subject
            meta["_inkbox_tool"] = True
        elif meta.get("_inkbox_tool") and not meta.get("subject"):
            meta["subject"] = f"A message from {_ASSISTANT}"
    kind = ("schedule" if request.schedule_id else
            "proactive" if (feed_run or (request.status or {}).get("followup_id")) else "reply")
    if dest["owner"] and dest["mode"] == "telegram":
        # To him on Telegram: if Telegram refuses it for good, it goes once on his iMessage instead
        # (manager._outbox_fallback), never both.
        from . import ownerroute
        im = ownerroute.targets(manager).get("imessage")
        if im is not None:
            keep = {k: v for k, v in meta.items() if k in ("generated_images", "generated_files", "_prepared_exact")}
            if laid is not None:
                fallback_text = laid[1]
            elif card_meta is not None:
                from . import replystyle
                fallback_text = replystyle.plain(text)
            else:
                fallback_text = text
            meta["_fallback"] = {"target": im[0], "mode": "imessage", "text": fallback_text, "meta": {**im[1], **keep}}
    try:
        result = await manager.send(dest["target"], text, dest["mode"], meta, chat_id=dest["record"],
                                    record=False, kind=kind, **({"hold_exempt": True} if confirmed else {}))
    except destination.Refused as exc:
        return str(exc)
    except Exception as exc:
        logger.warning("[outcomes] #%s send to %s failed: %s", request.id, describe(dest), exc)
        return (f"Could not send to {describe(dest)}: {exc}. Try another surface, "
                "or say plainly in your final status that it could not be sent.")
    if isinstance(result, dict) and result.get("second_ack"):
        return "Not sent: this was already acknowledged there. Send only the answer, when you have it."
    if isinstance(result, dict) and result.get("suppressed") and destination.quiet_for_him(
            manager, dest["target"], dest["mode"], {**dest["meta"], "_request_id": request.id}, talk=True, to_him=""):
        if log is not None:
            log["quiet"] = f"{_OWNER_FIRST} reads it in the group"
        return f"Not sent: {_OWNER_FIRST} reads it in the group. Nothing more is needed here. Stop now."
    from .manager import HELD_FOR_OWNER
    if result is HELD_FOR_OWNER:
        # Not sent: shown to the owner word for word with its own "#id yes / no". Nothing is
        # recorded as said until he says yes.
        try:
            tid = _task_id(manager, request)
            if tid:
                manager.store.task_event(tid, "note", f"Held for {_OWNER_FIRST}'s yes: to {describe(dest)}: {text}",
                                         chat_id=dest["record"], request_id=request.id)
        except Exception as exc:
            logger.warning("[outcomes] #%s could not record a held send: %s", request.id, exc)
        if log is not None:
            log.setdefault("held_sends", []).append({"to": dest["who"], "surface": dest["mode"],
                                                     "target": dest["target"], "text": text[:600]})
        logger.info(f"[outcomes] #%s held a message to %s for {_OWNER_FIRST}'s yes", request.id, describe(dest))
        return (f"Held for {_OWNER_FIRST}'s yes. He has been shown this exact message and it goes out when he says "
                "yes. This is expected, not an error: do not retry it or try another route. If there is "
                "another message to send, send it the same way; otherwise stop now.")
    held = result is None and manager._outbox_enabled() and dest["mode"] != "voice"
    answered = bool(request.inbound_id) and "answer" in manager.store.responses_to(request.inbound_id)
    role = "answer" if (dest["requester"] and request.inbound_id and not answered
                        and not request.schedule_id) else "notice"
    if dest["requester"] and request.inbound_id and not request.schedule_id and destination.is_ack(text):
        role = "ack"            # it only says the work is taken on: the answer is still to come
    went = "imessage" if isinstance(result, dict) and result.get("_fell_back") else dest["mode"]
    try:
        if laid is not None:
            text = laid[1]
        elif meta.get("_owner_reply"):
            from . import replystyle
            text = replystyle.plain(replystyle.shape(text)[0])
        elif card_meta is not None:
            from . import replystyle
            text = replystyle.plain(text)
        elif went != "telegram":
            text = channels.render(went, text, exact=bool(meta.get("_prepared_exact")))     # kept as it was read
        manager.store.add_message(dest["record"], "outbound", text, went,
                                  reply_to=request.inbound_id if dest["requester"] else None, role=role)
        tid = _task_id(manager, request)
        if tid:
            manager.store.task_event(tid, "outbound", f"To {describe(dest)}: {text}",
                                     chat_id=dest["record"], request_id=request.id)
    except Exception as exc:
        logger.warning("[outcomes] #%s could not record a send: %s", request.id, exc)
    if log is not None:
        log.setdefault("sends", []).append({"to": dest["who"], "surface": dest["mode"],
                                            "requester": bool(dest["requester"]),
                                            "target": dest["target"], "text": text[:600]})
    logger.info("[outcomes] #%s sent to %s%s", request.id, describe(dest),
                " (the person who asked)" if dest["requester"] else "")
    artifactguard.note(request, manager, "mcp__host__send_message", args, {"ok": True})
    if held:
        return f"Queued for {describe(dest)}; it goes out shortly with the next messages."
    return f"Sent to {describe(dest)}."


def nothing_to_send(args: Dict[str, Any], manager: Any, request: Any,
                    log: Optional[Dict[str, Any]] = None) -> str:
    if not enabled() and not (getattr(request, "status", None) or {}).get("feed_source"):
        return "Put your result in your final status."
    reason = " ".join(str(args.get("reason") or "").split()) or "nothing new to report"
    if log is not None:
        log["quiet"] = reason
    if args.get("no_reply") is True and "prepare" in ((getattr(request, "status", None) or {})):
        # His words after Edit said not to reply: kept on the request, so no reply is added for it (gate/editanswer.py).
        from . import editanswer
        editanswer.keep_no_reply(manager, request)
    try:
        tid = _task_id(manager, request)
        if tid:
            manager.store.task_event(tid, "note", f"Decided nothing needed sending: {reason}",
                                     chat_id=getattr(request, "chat_id", ""), request_id=request.id)
    except Exception as exc:
        logger.warning("[outcomes] could not record a quiet run: %s", exc)
    logger.info("[outcomes] #%s ended quietly: %s", getattr(request, "id", "?"), reason)
    return "Noted. Nothing will be sent. Stop now."


def where_to_reach(args: Dict[str, Any], manager: Any, request: Any) -> str:
    name = " ".join(str(args.get("person") or "").split())
    try:
        chosen = resolve(manager, request, name, None)
    except ValueError as exc:
        return str(exc)
    low = name.lower()
    options: Dict[str, Any] = {}
    recent: List[str] = []
    try:
        if chosen.get("owner") or low in _OWNER_WORDS:
            options = _owner_surfaces(manager)
            r = _owner_recent(manager)
            recent = [r] if r else []
        elif chosen.get("group"):
            options = {chosen["mode"]: chosen}
        elif low not in _REQUESTER_WORDS:
            person = _find_person(manager, name)
            if person is not None:
                options = _person_options(manager, person)
                recent = [row["mode"] for row in _person_recent(manager, person)]
    except ValueError:
        pass
    if chosen["mode"] not in options:
        options[chosen["mode"]] = chosen
    listed = ", ".join(SURFACE_WORDS[s] + (" (used most recently)" if recent and s == recent[0] else "")
                       for s in SURFACE_ORDER if s in options)
    return (f"{chosen['who']} can be reached on: {listed}. "
            f"send_message without a surface would use {SURFACE_WORDS.get(chosen['mode'], chosen['mode'])}.")


def ask_answer(manager: Any, request: Any) -> str:
    """The result of the ask tool once he has answered (the hook only lets it run then)."""
    try:
        fresh = manager.store.get_request(request.id) if manager is not None and request is not None else None
        status = (fresh.status or {}) if fresh is not None else {}
        decided = status.get("deferred_decision") or {}
        deferred = status.get("deferred") or {}
        if deferred.get("kind") == "ask" and decided.get("id") == deferred.get("id") and decided.get("answer"):
            return f"{_OWNER_FIRST} said: {decided['answer']}"
    except Exception as exc:
        logger.warning(f"[outcomes] could not read {_OWNER_FIRST}'s answer: %s", exc)
    return f"Asking {_OWNER_FIRST} is unavailable for this run. Finish with what you have and say plainly what is missing."


def ask_text(req: Any, question: str, kind: str, owner: bool) -> str:
    """The text the owner gets for one ask, in the house format (ownertext.py)."""
    from . import ownertext
    q = " ".join(str(question or "").replace("\u2014", ", ").split())
    if q and q[-1] not in ".?!":
        q += "."
    group, tagged_from, _ = ownertext.split_group_tag(getattr(req, "original_message", "") or "")
    if owner:
        from . import imsgbrief
        from .. import telegram
        subject = imsgbrief.subject_of(getattr(req, "original_message", "") or "")
        return (f"{telegram.BOLD[0]}{subject}.{telegram.BOLD[1]} " if subject else "") + ownertext.clean(q)
    who = "You" if owner else ownertext.person(getattr(req, "sender_name", "") or tagged_from,
                                               getattr(req, "sender", ""))
    words = ownertext.strip_group_tag(getattr(req, "summary", "") or "")
    return ownertext.ask(who, words, group=group, note=q, limit=200,
                         handle=ownertext.reply_handle(getattr(req, "id", 0), answer=kind != "permission"))


REACT_DESCRIPTION = (
    "REACT TO A MESSAGE WITH ONE EMOJI. ONLY WHEN THE PERSON WHO ASKED FOR THIS WORK ASKED FOR A REACTION IN THEIR OWN "
    "WORDS (\"react to this with a fire\"). Never to acknowledge an instruction, a thank you or a stop: one short line "
    "does that, or nothing. It reacts to the message that started this run, in the same Telegram "
    "chat, unless you pass message_id of an earlier message in that chat. Telegram only: other surfaces cannot "
    "take reactions yet. It does not end the run; still send_message or nothing_to_send."
)
REACT_SCHEMA = {"type": "object", "required": ["emoji"], "properties": {
    "emoji": {"type": "string", "description": "one emoji from Telegram's reaction set, e.g. thumbs up, fire, heart, "
                                               "laughing, party popper, hundred points, eyes, folded hands"},
    "message_id": {"type": "string", "description": "optional: a Telegram message id in this same chat; default is "
                                                    "the message that started this run"}}}


async def react_message(args: Dict[str, Any], manager: Any, request: Any) -> str:
    """Emoji reaction on a Telegram message in the chat this run belongs to. Never another chat."""
    from .. import telegram
    chat = str(getattr(request, "chat_id", "") or "")
    if not chat.startswith("tg:"):
        return "Reactions only work in Telegram chats for now; answer in words instead."
    tg_chat = chat[3:]
    msg_id = str(args.get("message_id") or "").strip() or telegram.INBOUND.get(tg_chat, "")
    if not msg_id.isdigit():
        return "There is no message to react to here."
    try:
        await telegram.react(tg_chat, msg_id, str(args.get("emoji") or ""))
    except ValueError as exc:
        return str(exc)
    except Exception as exc:
        logger.warning("[outcomes] reaction failed: %s", exc)
        return f"The reaction did not go through: {exc}"
    logger.info("[outcomes] #%s reacted %s on telegram message %s", getattr(request, "id", "?"),
                args.get("emoji"), msg_id)
    return "Reacted."
