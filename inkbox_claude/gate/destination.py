"""Where a message goes: the chat it was asked in, unless the owner named another place.

The owner, 2026-12-24: "you have to enforce where the outbox is. blatbot should answer wherever questioned. the exception
to that is if i tell blatbot to send something to someone or a different group or something of this nature."

THE RULE, decided here and applied at the one place every message is written out (GateSessionManager.send):

1. Every request keeps its ORIGIN, written with the request itself as it is made (store.create_request_once): the
   exact chat it was asked in and how that chat is answered (for an email, its thread). Work born of a request (a held
   message, an agent, a retry) keeps that request's origin.
2. Everything said because of a request goes to its origin: typing, "on it", progress, a question back, the answer, its
   files, "stopped", "done".
3. The one exception is a place the owner named. It is kept on the request as a field (NAMED), read from his own words
   when the message is understood (`name_places`) and resolved then to a real chat or person; his yes on a card that
   shows where something goes, or to a run's question that names it, names that place too (`on_decision`). A run never
   adds one. Only the thing itself goes there, under the approval it always needed; everything ABOUT the work still goes to the origin.
4. `ruling` compares each message with that. Talk addressed elsewhere is re-addressed to the origin. A thing addressed
   to a place nobody named is refused. A place named only in words that did not resolve to a chat, or named by somebody
   other than the owner, is never sent to without his yes on its exact card ("hold"). Each is logged:
   "[outbox] #<request> destination corrected / refused / held: ...".
5. The answer to the owner's own request, in the chat he asked in, is never held for his yes (`origin_reply`), on any
   surface; one acknowledgement of a request is said there, once (`second_ack`); and his private chat hears nothing about
   work he asked for in another chat (`quiet_for_him`) unless it is a card for him to press, or that chat cannot be told.
6. What has no request behind it goes to the owner's own chat, by name: SOURCES lists every place in the code that sends
   and which origin it has. tests/test_origin_routing.py fails on a sender that is not in it.

His two private chats (Telegram and iMessage) are one place here; gate/ownerroute.py picks between them.
"""
from __future__ import annotations

import contextvars
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

# Marks on a message's meta, set by the two functions that talk for a request (manager.send_to_approver,
# GateSession.send_to_sender) and by the tools that deliver a request's own answer. Never by a run's words.
TALK = "_talk"              # said about the work, to whoever asked: belongs at the origin
TO_HIM = "_to_him"          # on purpose in the owner's own chat: why (OWN, CARD, or a card's reason)
ABOUT = "_about"            # the request it is about, when it is not the one running
FOR = "_for_request"        # kept on the Outbox row: the request a message was said for
OWN = "said on its own"     # a goal, a feed, a People record: no request asked for it

OWNERS_CHAT = "the owner's own chat"
ASKED_IN = "the chat it was asked in"
NAMED_PLACE = "the place the owner named"
PROOFS_CHAT = "the chat the proof was posted in"

# Every function that hands a message to the Outbox (manager.send), and the origin of what it sends. Everything else
# goes through send_to_approver / send_to_sender. A new sender is added here with its origin, or the test fails.
SOURCES: Dict[str, str] = {
    "gateway.py:_outbox_tool_send": NAMED_PLACE,                 # the assistant's own send tools, called by a run
    "gate/outcomes.py:send_message": ASKED_IN + "; " + NAMED_PLACE,
    "gate/manager.py:send_to_sender": ASKED_IN,
    "gate/manager.py:send_to_approver": ASKED_IN + "; " + OWNERS_CHAT,
    "gate/manager.py:card_follow": ASKED_IN + "; " + OWNERS_CHAT,
    "gate/manager.py:_decide_held_message": NAMED_PLACE,         # the message whose card he said yes to
    "gate/manager.py:send_schedule_notice": "the chat the schedule was set up in",
    "gate/manager.py:_deliver_followup_text": ASKED_IN,
    "gate/manager.py:_run_for_call": ASKED_IN,                   # a call's result, by text to the caller
    "gate/manager.py:_fold_into_failed_ask": ASKED_IN,           # the same
    "gate/manager.py:finish": ASKED_IN,                          # dev work's result
    "gate/manager.py:_resend_cards_on_telegram": OWNERS_CHAT,
    "gate/groupask.py:post": ASKED_IN,
    "gate/groupask.py:post_card": ASKED_IN,
    "gate/proof.py:send": ASKED_IN,
    "gate/ledgerfiles.py:_post_from_store": ASKED_IN,
    "gate/workround.py:_send": ASKED_IN,
    "gate/connections.py:report_back": ASKED_IN,
    "gate/settingcard.py:from_run": OWNERS_CHAT,                 # a setting changes only on his tap there
    "gate/dmfloor.py:_say": ASKED_IN,
    # A proof from one of his other sessions: his own chat, and the groups he told that session to post it in.
    "gate/localproof.py:send": OWNERS_CHAT,
    "gate/localproof.py:send_many": OWNERS_CHAT,
    "gate/localproof.py:_show_email": OWNERS_CHAT,
    "gate/localproof.py:_send_pictures": OWNERS_CHAT + "; " + NAMED_PLACE,
    "gate/localproof.py:_post_to_groups": NAMED_PLACE,
    "gate/sessionloop.py:tell": OWNERS_CHAT,
    "gate/proofreview.py:_ask": OWNERS_CHAT,
    "gate/proofreview.py:_ask_in": PROOFS_CHAT,
    "gate/proofreview.py:_edit_posting": PROOFS_CHAT,
    "gate/proofreview.py:posting_comment": PROOFS_CHAT,
}

_ROUTING = frozenset({
    "telegram_chat_id", "telegram_user_id", "conversation_id", "conversation_kind", "group_title", "to", "sender",
    "imessage_to", "whatsapp_to", "subject", "thread_id", "message_id", "in_reply_to", "references", "sender_name",
    "contact", "addressed", "_fallback", "_console_owner", "_delivery_token", "_delivery_target"})
_THREAD_KEYS = ("subject", "thread_id", "message_id", "in_reply_to", "references")
# A request nobody asked for in a message, by what is on it (ownerroute.is_automatic).
_AUTOMATIC = ("prepare", "feed_source", "goal_ask", "goal_event", "suggestion_id", "followup_id")


class Refused(ValueError):
    """A message to a place nobody named: not sent. The words are for the run that tried."""


# ---- addresses ----------------------------------------------------------------------------------------------------

def _phone(value: Any) -> str:
    text = str(value or "").strip()
    digits = re.sub(r"\D", "", text)
    return digits[-10:] if len(digits) >= 7 and re.fullmatch(r"[+\d\s().-]+", text) else ""


def _conv(value: Any) -> str:
    return f"p:{_phone(value)}" if _phone(value) else f"c:{str(value).strip().lower()}"


def _emails(value: Any) -> str:
    parts = value if isinstance(value, (list, tuple)) else re.split(r"[,;]", str(value or ""))
    return "|".join(sorted(f"e:{str(x).strip().lower()}" for x in parts if str(x).strip()))


def address(target: Any, mode: str, meta: Optional[Dict[str, Any]]) -> str:
    """Who a message really reaches, read the way the channel reads it (gateway.send_to_contact): the routing details
    win over the target's name, so two that disagree are told apart here."""
    meta, t = meta or {}, str(target or "").strip()
    if mode == "telegram":
        return f"t:{meta.get('telegram_chat_id') or t.removeprefix('tg:')}"
    if mode == "email":
        return _emails(meta.get("to") or t.removeprefix("email:"))
    if mode in ("imessage", "sms", "whatsapp"):
        conv = str(meta.get("conversation_id") or "").strip()
        if conv:
            return _conv(conv)
        to = meta.get({"imessage": "imessage_to", "sms": "to", "whatsapp": "whatsapp_to"}[mode])
        if isinstance(to, (list, tuple)):
            return "|".join(sorted(_conv(x) for x in to))
        if to:
            return _conv(to)
        if t.startswith(f"{mode}:"):
            return _conv(t.split(":", 1)[1])
    return f"r:{t.lower()}"


# ---- the origin ---------------------------------------------------------------------------------------------------

def snapshot(chat_id: str, mode: str, route: Optional[Dict[str, Any]], *, asked: bool) -> Dict[str, Any]:
    """The origin as it is written with a new request: the chat, its surface, and the details a reply there needs. The
    route is the one the message itself just set (GateSession._handle_inbound), so an email's is that email's thread."""
    meta = dict((route or {}).get("meta") or {}) if not route or not route.get("mode") or route["mode"] == mode else {}
    if mode == "telegram" and str(chat_id).startswith("tg:"):
        meta["telegram_chat_id"] = str(chat_id)[3:]
    return {"chat": str(chat_id), "mode": str(mode or ""), "meta": meta, "asked": bool(asked)}


@dataclass
class Home:
    """One request's origin, ready to compare with and to send to."""
    kind: str                       # "his" (his own chat), "group", "person", "console", "call", "none" (nobody asked)
    target: str = ""
    mode: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)
    keys: Set[str] = field(default_factory=set)
    his: bool = False               # the owner asked it

    @property
    def group(self) -> bool:
        return self.kind == "group"


def _his_keys(manager: Any) -> Set[str]:
    from . import ownerroute
    try:
        return {address(t, mode, meta) for mode, (t, meta) in ownerroute.targets(manager).items()}
    except Exception:  # noqa: BLE001
        return set()


def his_place(manager: Any, target: Any, mode: str, meta: Optional[Dict[str, Any]]) -> bool:
    """One of the owner's own chats, whatever surface it is on (never a group)."""
    where = address(target, mode, meta)
    if where in _his_keys(manager):
        return True
    kind, _, value = where.partition(":")
    try:        # by where it is really delivered, never by the target's name alone
        return bool(manager._is_owner_target(str(target or "") if kind == "r" else value, meta or {}))
    except Exception:  # noqa: BLE001
        return False


def stored(req: Any) -> Dict[str, Any]:
    got = getattr(req, "origin", None)
    return got if isinstance(got, dict) else {}


def asked(req: Any) -> bool:
    """Whether somebody asked for this in a message (or it is work born of such a request)."""
    from . import ownerroute
    status = getattr(req, "status", None) or {}
    if req is None or getattr(req, "schedule_id", None) or any(status.get(k) for k in _AUTOMATIC):
        return False
    return bool(stored(req).get("asked")) or not ownerroute.is_automatic(req)


def _his_email(manager: Any, value: Any) -> bool:
    """An email address of the owner's own: one the gate holds as his, or on his own person record."""
    addr = str(value or "").split(":", 1)[-1].strip().lower()
    if "@" not in addr:
        return False
    try:
        from .executor import _is_owner_handle
        if _is_owner_handle(addr, list(getattr(manager.executor, "protected", []) or [])):
            return True
        pid = manager.store.commander_person_id()
        contacts = (manager.store.get_person(pid) or {}).get("contacts") if pid else None
        return any(c.get("kind") == "email" and addr in (str(c.get("raw_value") or "").strip().lower(), str(
            c.get("value") or "").strip().lower()) for c in contacts or [])
    except Exception:  # noqa: BLE001 - unknown: not his
        return False


def his_ask(manager: Any, req: Any) -> bool:
    """The owner wrote the message this request came from, on any surface: his own chat, or a group on Telegram,
    iMessage, SMS or WhatsApp (manager._asked_by_owner). For where things are said only: it gives a run no access and no
    approval, which stay with is_approver and _owner_message. By email both the sender and the address an answer goes back
    to must be his own, since a sender can be forged."""
    if str(getattr(req, "mode", "") or "") == "email" and str(getattr(req, "chat_id", "") or "") != "owner":
        kept = stored(req)
        back = address(kept.get("chat") or req.chat_id, "email", kept.get("meta") or {})
        return _his_email(manager, getattr(req, "sender", "")) and all(
            _his_email(manager, a.removeprefix("e:")) for a in back.split("|"))
    for name in ("_owner_message", "_asked_by_owner"):
        try:
            if getattr(manager, name)(req):
                return True
        except Exception:  # noqa: BLE001 - unknown: not his
            continue
    return False


def home(manager: Any, req: Any) -> Home:
    """The origin of a request. A request from before origins were kept is read from its own chat, as it was."""
    from . import knowledge, ownerroute
    from .manager import CONSOLE_CHAT, OWNER_THREAD
    kept = stored(req)
    chat = str(kept.get("chat") or getattr(req, "chat_id", "") or "")
    mode = str(kept.get("mode") or getattr(req, "mode", "") or "")
    meta = dict(kept.get("meta") or {})
    if not kept:
        try:
            meta = snapshot(chat, mode, manager.store.thread_route(chat), asked=True)["meta"]
        except Exception:  # noqa: BLE001 - no route on record: the chat's own name is enough
            meta = {}
    his = his_ask(manager, req)
    group = knowledge.meta_is_group(meta) or bool(meta.get("group_title")) or chat.startswith("tg:-")
    if not group:
        try:
            group = bool(knowledge.chat_is_group(manager.store, chat))
        except Exception:  # noqa: BLE001
            pass
    keys = {address(chat, mode, meta), f"r:{chat.lower()}"}
    if not group and mode in ("sms", "imessage", "whatsapp", "voice"):
        # One person on one line: their conversation and their number are the same place.
        keys |= {_conv(v) for v in (meta.get("sender"), meta.get("to"), getattr(req, "sender", "")) if _phone(v)}
    if not asked(req):
        if getattr(req, "schedule_id", None):
            # A schedule reports to the chat it was set up in, whatever chat its work is kept under.
            from . import outcomes
            place = outcomes._schedule_origin(manager, req)
            if place is not None:
                keys.add(address(place["target"], place["mode"], place["meta"]))
        return Home("none", chat, mode, meta, keys, his)
    if mode == "console" or chat == CONSOLE_CHAT:
        return Home("console", chat, "console", meta, keys, his)
    if mode == "voice":
        return Home("call", chat, mode, meta, keys, his)
    if group:
        meta.setdefault("conversation_kind", "group")
        return Home("group", chat, mode, meta, keys, his)
    if his and (chat == OWNER_THREAD or ownerroute.is_owner_dm(manager, chat) or mode in ownerroute.CHANNELS):
        chats = ownerroute.targets(manager)
        where = ownerroute.pick(manager, req=req)
        target, base = chats.get(where, (chat, meta))
        return Home("his", target, where or mode, dict(base), keys | _his_keys(manager), True)
    return Home("person", chat, mode, meta, keys, his)


def answered_elsewhere(manager: Any, req: Any) -> Optional[Tuple[str, str, Dict[str, Any]]]:
    """(target, mode, meta) of the origin of a request the owner asked for somewhere that is not one of his two private
    chats (a group, the console, WhatsApp, an email); None when it is, when he did not ask it, or on a call. A group
    set to silent hears nothing, so he is told in his own chat."""
    try:
        if req is None or not asked(req):
            return None
        h = home(manager, req)
        if not h.his or h.kind in ("his", "call", "none") or not h.mode or not h.target:
            return None
        if h.group and _silent(manager, h.target):
            return None
        return h.target, h.mode, dict(h.meta)
    except Exception:  # noqa: BLE001 - unreadable: his own chat, which only he reads
        logger.warning("[outbox] #%s its origin could not be read", getattr(req, "id", "?"), exc_info=True)
        return None


def _silent(manager: Any, chat: str) -> bool:
    from . import roommode
    try:
        return roommode.effective_mode(manager.store.get_response_mode(chat)) == "silent"
    except Exception:  # noqa: BLE001
        return False


# The group the owner wrote in, during that turn: what is said back to it with no request behind it goes there.
_GROUP_TURN: "contextvars.ContextVar[Optional[Tuple[str, str, Dict[str, Any]]]]" = contextvars.ContextVar(
    "owner_group_turn", default=None)


def begin_group_turn(place: Optional[Tuple[str, str, Dict[str, Any]]]) -> "contextvars.Token":
    return _GROUP_TURN.set(place)


def end_group_turn(token: "contextvars.Token") -> None:
    try:
        _GROUP_TURN.reset(token)
    except (ValueError, RuntimeError):
        _GROUP_TURN.set(None)


def group_turn() -> Optional[Tuple[str, str, Dict[str, Any]]]:
    return _GROUP_TURN.get()


# ---- the places the owner named -----------------------------------------------------------------------------------

# Words that tell the assistant to put something in front of somebody.
_SEND = re.compile(
    r"\b(?:send|forward|email|e-mail|text|message|dm|tell|post|share|invite|reply|respond|answer|ping|ask|remind|notify|"
    r"write|introduce|cc|let|reach out|follow up|follow-up|drop|pass|circulate|give|get back|say)\b", re.I)
# What stands right before the name of who gets it.
_LEAD = re.compile(
    r"(?:\b(?:to|in|into|with|cc|email|e-mail|text|message|dm|tell|ping|ask|remind|notify|invite|let|give|send|share with|"
    r"reply to|respond to|answer)|,|&|\band|\bplus)\s*(?:both\s+|also\s+)?(?:the\s+|my\s+|our\s+|@)?[\"'“‘]?$", re.I)
# Somebody is named but by no name the assistant knows ("email the venue"): his card settles who.
_UNRESOLVED = re.compile(
    r"\b(?:e-?mail|text|message|dm|tell|ping|remind|notify|invite|reply to|respond to|write to|reach out to|"
    r"follow up with|cc|let)\s+(?!me\b|myself\b|us\b|you\b|it\b|this\b|that\b|these\b|here\b|is\b|was\b|says?\b|said\b)"
    r"(?:the\s+|my\s+|our\s+|every|all\s+)?[a-z@+]|"
    r"\b(?:send|forward|post|share|pass|drop|circulate|give)\b[^.?!\n]{0,80}?\b(?:to|in|into|with)\s+"
    r"(?!me\b|myself\b|us\b|you\b|it\b|this\b|here\b)[a-z@+\"“]", re.I)
# "Send it": to whoever the thing in front of him is for. His card shows who that is.
_SEND_IT = re.compile(r"^(?:(?:ok(?:ay)?|yes|yep|yeah|sure|great|perfect|good|please|and|then|now|just|go ahead(?: and)?|"
                      r"looks good|you can|can you)\b[\s,.!]*)*(?:send|forward|post|reply|respond)(?:\s+(?:it|this|that|them|"
                      r"these|both|all|back|now|please|out|off|over|as is))*\W*$", re.I)
_TO_HIMSELF = re.compile(r"\b(?:dm|text|message|e-?mail|ping)\s+(?:it\s+|this\s+|that\s+|them\s+)?(?:to\s+)?me\b|"
                         r"\b(?:privately|in private|in my dms?|to my (?:dms?|inbox|e-?mail|phone))\b", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"\+?\d[\d\s().-]{8,}\d")

BY_OWNER, BY_ASKER, BY_YES, BY_RULE = "owner", "asker", "his yes", "his standing rule"
HIMSELF = "himself"


def named(req: Any) -> List[Dict[str, Any]]:
    got = getattr(req, "named", None)
    return [e for e in got if isinstance(e, dict)] if isinstance(got, list) else []


def _entry(who: str, addresses: Iterable[str], by: str) -> Dict[str, Any]:
    return {"who": str(who or ""), "addresses": sorted(a for a in set(addresses) if a), "by": by}


def _person_addresses(manager: Any, person: Dict[str, Any]) -> Set[str]:
    from . import outcomes
    out = {address(d["target"], d["mode"], d["meta"]) for d in outcomes._person_options(manager, person).values()}
    return out | {address(r["chat_id"], r["mode"], r["meta"]) for r in outcomes._person_recent(manager, person)}


def _resolve(manager: Any, name: str) -> Optional[Dict[str, Any]]:
    """{"who", "addresses"} of a group chat or person by a name he used; None when it is nobody on record."""
    from . import outcomes, understand
    for cand in understand._name_forms(name):
        try:
            group = manager.store.find_group_chat_by_name(cand)
            if group is not None:
                route = manager.store.thread_route(group["chat_id"]) or {}
                mode = str(group.get("channel") or route.get("mode") or "")
                return {"who": str(group.get("title") or cand),
                        "addresses": {address(group["chat_id"], mode, route.get("meta") or {})}}
            person = outcomes._find_person(manager, cand)
        except Exception:  # noqa: BLE001 - two people by that name, or nobody: not this form
            continue
        if person is not None:
            return {"who": str(person.get("display") or cand), "addresses": _person_addresses(manager, person)}
        kind = manager.store.guess_contact_kind(cand)
        if kind == "email" and "@" in cand:
            return {"who": cand, "addresses": {f"e:{cand.lower()}"}}
        if kind == "phone" and _phone(cand):
            return {"who": cand, "addresses": {f"p:{_phone(cand)}"}}
    return None


def _known_names(manager: Any) -> List[str]:
    names: List[str] = []
    try:
        names += [str(g.get("title") or "") for g in manager.store.known_group_chats()]
        people = [" ".join(str(p.get("display") or "").split()) for p in manager.store.list_people()]
        names += people + [p.split()[0] for p in people if len(p.split()) > 1]
    except Exception:  # noqa: BLE001
        logger.debug("[outbox] the known names could not be read", exc_info=True)
    return sorted({n for n in names if len(n) >= 2}, key=len, reverse=True)


def places_in(manager: Any, words: str, by: str) -> List[Dict[str, Any]]:
    """The places these words tell the assistant to send something to, resolved to real chats and people by the names
    it knows them by. Somebody named by no known name is kept with no address: only his yes on a card can settle it."""
    text = " ".join(str(words or "").split())
    out: List[Dict[str, Any]] = []
    if _TO_HIMSELF.search(text):
        out.append(_entry(HIMSELF, (), by))
    if not _SEND.search(text):
        return out
    spans: List[Tuple[int, int]] = []
    for name in _known_names(manager):
        for m in re.finditer(rf"(?<![\w@]){re.escape(name)}(?!\w)", text, re.I):
            if any(a < m.end() and m.start() < b for a, b in spans) or not _LEAD.search(text[:m.start()]):
                continue
            found = _resolve(manager, name)
            if found is not None:
                spans.append(m.span())
                out.append(_entry(found["who"], found["addresses"], by))
    for pattern, key in ((_EMAIL, lambda v: f"e:{v.lower()}"), (_PHONE, lambda v: f"p:{_phone(v)}")):
        for m in pattern.finditer(text):
            spans.append(m.span())
            out.append(_entry(m.group(0), {key(m.group(0))}, by))
    if not any(e["addresses"] for e in out) and (_UNRESOLVED.search(text) or _SEND_IT.match(text)):
        out.append(_entry("", (), by))
    return out


def name_places(manager: Any, req: Any, words: str, *, by_owner: bool, chosen: Iterable[str] = ()) -> None:
    """The understanding step's write of NAMED: the places in the words of the message, and (`chosen`) the ones the
    step itself read there, by name. Called as a message becomes a request, and when more of his words join it."""
    by = BY_OWNER if by_owner else BY_ASKER
    try:
        entries = places_in(manager, _own_words(words), by)
        for name in chosen:
            name = " ".join(str(name or "").split())
            if not name:
                continue
            found = _resolve(manager, name)
            entries.append({**(_entry(found["who"], found["addresses"], by) if found else _entry(name, (), by)),
                            "read": True})
        add(manager, req, entries)
    except Exception:  # noqa: BLE001 - nothing named: nothing leaves the chat it was asked in
        logger.warning("[outbox] #%s the places its words name could not be read", getattr(req, "id", "?"), exc_info=True)


def _own_words(body: Any) -> str:
    """The words themselves: no chat tag, and nothing of the message they reply to."""
    from . import convrecord, ownertext
    try:
        return ownertext.strip_routing(ownertext.strip_group_tag(convrecord.his_words(str(body or ""))[0]))
    except Exception:  # noqa: BLE001
        return str(body or "")


def add(manager: Any, req: Any, entries: Iterable[Dict[str, Any]]) -> None:
    entries = [e for e in entries if e]
    if not entries or req is None:
        return
    rid = int(req.id)
    kept = manager.store.add_named_places(rid, entries)
    logger.info("[outbox] #%s may also send to: %s", rid,
                "; ".join(f"{e['by']}: {len(e['addresses'])} address(es)" for e in entries))
    try:
        req.named = kept
    except Exception:  # noqa: BLE001 - a stand-in object: the record has it
        pass


def _of_call(manager: Any, req: Any, tool: str, args: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Who a held send reaches: [{"who", "addresses"}] for the assistant's own send tools, [] for anything else."""
    from . import outcomes
    short = str(tool or "").rsplit("__", 1)[-1]
    args = args or {}
    if tool == outcomes.SEND_TOOL:
        dest = outcomes.resolve(manager, req, args.get("to"), args.get("surface"))
        out = [{"who": dest["who"], "addresses": {address(dest["target"], dest["mode"], dest["meta"])},
                "place": dest}]
        return out
    mode = {"inkbox_send_email": "email", "inkbox_send_sms": "sms", "inkbox_send_imessage": "imessage",
            "inkbox_send_whatsapp": "whatsapp"}.get(short)
    if mode is None:
        return []
    to = args.get("to")
    to = to if isinstance(to, (list, tuple)) else [to] if to else []
    if args.get("conversation_id"):
        keys = {_conv(args["conversation_id"])}
    elif mode == "email":
        keys = {_emails(args.get("to"))}
    else:
        keys = {"|".join(sorted(_conv(x) for x in to))} if to else set()
    return [{"who": ", ".join(str(x) for x in to), "addresses": keys}] if keys else []


def _asked_places(manager: Any, req: Any, decision: str, note: str) -> List[Dict[str, Any]]:
    """The place in a run's own question ("Should I also post it in the hikers group?") that he answered with a plain
    yes. One place: his yes names it. Several: which one he meant is not certain, so each waits for its exact card."""
    from . import askcard
    from .manager import _YES
    status = req.status or {}
    if (status.get("deferred") or {}).get("kind") != "ask":
        return []
    word = str(decision or "").strip().lower()
    said = str(note or "") if word in ("answer", "edit") else word
    if " ".join(said.lower().split()).rstrip(".!") not in _YES:
        return []
    found = [e for e in places_in(manager, askcard.asked_question(req), BY_YES) if e["addresses"]]
    return found if len(found) == 1 else [{**e, "by": BY_ASKER} for e in found]


def on_decision(manager: Any, req: Any, decision: str, note: str = "", actor: str = "") -> None:
    """His answer on a card. A yes names the exact place the card showed (a held send, a held message), or, for what
    somebody else asked, the places their words named. Words he adds are read as his own."""
    try:
        from .manager import _YES
        word = str(decision or "").strip().lower()
        if word in _YES or word in ("approve", "run", "go", "send", "always"):
            held = (req.status or {}).get("held_message") or {}
            if held:
                add(manager, req, [_entry(held.get("label") or "", {address(held.get("target"), held.get("mode") or "",
                                                                            held.get("meta") or {})}, BY_YES)])
            else:
                from . import sendpress
                call = sendpress.held_call(req)
                if call is not None:
                    add(manager, req, [_entry(p["who"], p["addresses"], BY_YES) for p in _of_call(manager, req, *call)])
                else:
                    add(manager, req, [{**e, "by": BY_YES} for e in named(req) if e["by"] == BY_ASKER])
        from inkbox_claude.instance import OWNER_FIRST
        his = str(actor).strip().lower() == OWNER_FIRST.lower()
        if his:
            add(manager, req, _asked_places(manager, req, decision, note))
        if str(note or "").strip():
            name_places(manager, req, note, by_owner=his)
    except ValueError:
        pass            # its address does not resolve: the send itself says so
    except Exception:  # noqa: BLE001
        logger.warning("[outbox] #%s the place on its card could not be kept", getattr(req, "id", "?"), exc_info=True)


def by_yes(manager: Any, req: Any, dest: Dict[str, Any], by: str = BY_YES) -> None:
    """He said yes to a send to exactly this place (outcomes.send_message carrying out a held call)."""
    add(manager, req, [_entry(dest.get("who") or "", {address(dest["target"], dest["mode"], dest["meta"])}, by)])


def standing(manager: Any, req: Any, where: str) -> str:
    """Whether this place was named for this request: "yes" (by the owner), "ask" (only his yes on the exact card can
    let it go), "" (nobody named it)."""
    entries = named(req)
    his = {a for e in entries if e["by"] != BY_ASKER for a in e["addresses"]}
    parts = where.split("|")        # a message to several people: each of them was named, or the whole list was
    if where in his or all(p in his for p in parts):
        return "yes"
    # Somebody named by no name on record. What the understanding step read of a message replaces what code could not.
    read = any(e.get("read") for e in entries)
    unsettled = any(not e["addresses"] and (e.get("read") or not read)
                    and (e["who"] != HIMSELF or e["by"] == BY_ASKER) for e in entries)
    if unsettled or any(p in e["addresses"] for e in entries for p in parts):
        return "ask"
    return "" if asked(req) else "ask"


def is_named(manager: Any, req: Any, target: str, mode: str, meta: Dict[str, Any]) -> bool:
    return any(address(target, mode, meta) in e["addresses"] for e in named(req))


# ---- the check ----------------------------------------------------------------------------------------------------

@dataclass
class Ruling:
    act: str                        # "pass", "corrected", "hold" (his yes first), "quiet" (said to nobody)
    target: str
    mode: str
    meta: Dict[str, Any]
    rid: Optional[int] = None


def _request_of(manager: Any, meta: Dict[str, Any]) -> Any:
    from . import runguard
    for value in (meta.get("ask_request_id"), meta.get(ABOUT), meta.get("_request_id"), runguard.current()):
        try:
            if value:
                return manager.store.get_request(int(value))
        except (TypeError, ValueError):
            continue
    return None


def _count(rid: Any, what: str, mode: str, why: str) -> None:
    logger.warning("[outbox] #%s destination %s: %s", rid, what, f"{mode}, {why}")


def ruling(manager: Any, target: str, mode: str, meta: Optional[Dict[str, Any]]) -> Ruling:
    """THE check, on every message, just before it is written to the Outbox. Raises Refused for a thing addressed to a
    place nobody named."""
    meta = dict(meta or {})
    talk, to_him = bool(meta.pop(TALK, False)), str(meta.pop(TO_HIM, "") or "")
    about = meta.get(ABOUT)
    if quiet_for_him(manager, target, mode, meta, talk=talk, to_him=to_him):
        return Ruling("quiet", target, mode, meta, int(about) if about else None)
    req = _request_of(manager, meta)
    meta.pop(ABOUT, None)
    if req is None or to_him == OWN or mode in ("voice", "session", "quiet"):
        return Ruling("pass", target, mode, meta, int(about) if about else None)
    h, rid = home(manager, req), int(req.id)
    where = address(target, mode, meta)
    if where in h.keys or (h.mode == mode and str(target) == h.target and f"r:{str(target).lower()}" == where):
        if mode == "email" and not meta.get("_inkbox_tool"):
            # The thread it was asked in, not whichever email of theirs came last.
            meta.update({k: h.meta[k] for k in _THREAD_KEYS if h.meta.get(k)})
        return Ruling("pass", target, mode, meta, rid)
    if his_place(manager, target, mode, meta):
        if not h.his or not asked(req) or to_him:
            return Ruling("pass", target, mode, meta, rid)      # somebody else's request, nobody's, or a card of his
        if any(e["who"] == HIMSELF or where in e["addresses"] for e in named(req)):
            return Ruling("pass", target, mode, meta, rid)      # "dm me", or his yes on a send to himself
        if h.kind == "call" or (h.group and _silent(manager, h.target)):
            return Ruling("pass", target, mode, meta, rid)      # nothing can be said there: his own chat
        talk = True                                             # what reaches only him is said to the one who asked
    if talk and h.kind == "none":
        return Ruling("pass", target, mode, meta, rid)
    if talk:
        if h.kind == "call":
            return Ruling("pass", target, mode, meta, rid)      # a call that ended is followed up by text
        _count(rid, "corrected", mode, f"said about work asked for in {ASKED_IN if not h.group else 'a group'}")
        return Ruling("corrected", h.target, h.mode, _readdressed(meta, h, mode), rid)
    said = standing(manager, req, where)
    if said == "yes":
        return Ruling("pass", target, mode, meta, rid)
    if said == "ask":
        _count(rid, "held", mode, "named in words only, or not by the owner: his yes first")
        return Ruling("hold", target, mode, meta, rid)
    _count(rid, "refused", mode, "a place nobody named")
    raise Refused(NOT_NAMED)


# ---- the owner's own request: its answer, its one acknowledgement, and silence in his private chat -----------------------

def _is_origin(manager: Any, h: Home, where: Set[str]) -> bool:
    """These addresses are the request's own chat. An email's sender can be forged, so by email each must also be one of
    the owner's own addresses."""
    if h.kind in ("none", "call") or not where or not where <= h.keys:
        return False
    if h.mode != "email":
        return True
    return all(a.startswith("e:") and _his_email(manager, a[2:]) for w in where for a in w.split("|"))


def origin_reply(manager: Any, req: Any, target: Any, mode: str, meta: Optional[Dict[str, Any]]) -> bool:
    """THE test of an answer to the owner's own request, which is never held. "The answer" is not judged from its words;
    it is what is sent, by the run of that request (the request is the caller's, never one the call names), to that
    request's own stored origin and nowhere else:
    - he asked for it himself in a message (his_ask, asked: no schedule, feed, goal, timer or prepared work);
    - where it is really delivered (address, read as the channel reads it) is the origin kept with this request, so
      another request's chat, a second recipient or details that disagree with the target are not it;
    - by email, it reaches only his own addresses (_is_origin);
    - work a restart carried on long after he asked is not (carryon.late).
    A key or password in it is still held masked (secretsend), whatever this says."""
    from . import carryon
    try:
        if req is None or not asked(req) or not his_ask(manager, req):
            return False
        fresh = manager.store.get_request(int(req.id)) or req
        if carryon.late(fresh):
            return False
        return _is_origin(manager, home(manager, fresh), {address(target, mode, meta)})
    except Exception:  # noqa: BLE001 - unreadable: asked, as any send
        logger.warning("[outbox] #%s its origin could not be checked", getattr(req, "id", "?"), exc_info=True)
        return False


def _call_origin_reply(manager: Any, req: Any, name: str, args: Dict[str, Any]) -> bool:
    """The same test for a run's own call of one of the assistant's send tools."""
    if (args or {}).get("cc") or (args or {}).get("bcc"):
        return False
    try:
        places = _of_call(manager, req, name, args)
        if not places or not asked(req) or not his_ask(manager, req):
            return False
        for p in places:
            dest = p.get("place")
            if dest is not None:
                if not origin_reply(manager, req, dest["target"], dest["mode"], dest["meta"]):
                    return False
                continue
            from . import carryon
            h = home(manager, req)
            if carryon.late(req) or not _is_origin(manager, h, set(p["addresses"])):
                return False
        return True
    except Exception:  # noqa: BLE001
        return False


ACK = "ack"
_TAKEN = (r"(?:got it|on it|will do|sure(?: thing)?|okay|ok|understood|noted|roger|copy that|absolutely|yes|yep|adding that|"
          r"acknowledged)")
_DOING = (r"(?:(?:i'?m|i am|we'?re)\s+)?(?:(?:just|now|already|currently)\s+)?(?:on it|working on|looking|checking|searching|"
          r"finding|pulling|gathering|starting|getting|adding|acknowledging)\b"
          r"|(?:(?:i'?ll|i will|let me)\s+(?:now\s+)?(?:look|check|search|find|pull|gather|start|get|post|send|work|share|"
          r"come back|let you know|report)\b)")
_ACK_PART = re.compile(rf"^(?:{_TAKEN}[\s,;:]*)*(?:(?:{_DOING}).*)?$", re.I)
# What an acknowledgement never holds: a question, a list, a link, a time or price, or a finding.
_NOT_ACK = re.compile(r"[?\n]|https?://|[•$]|\b\d{1,2}:\d\d\b|\b(?:found|here (?:is|are)|could(?:n't| not)|can(?:'t|not)|shows?|says?|said|"
                      r"turns? out|it's|it is|you're|you are|there (?:is|are)|looking good|because|but)\b", re.I)


def is_ack(text: Any) -> bool:
    """A line that only says the work is taken on ("Got it, looking for that now."): short, every sentence of it "got it"
    or what is being done, and nothing found in it. Strict: a line that may be an answer is never one."""
    t = str(text or "").strip().replace("’", "'")
    if not t or len(t.split()) > 40 or _NOT_ACK.search(t):
        return False
    parts = [p.strip(" .!") for p in re.split(r"(?<=[.!])\s+", t)]
    return all(_ACK_PART.match(p) for p in parts if p)


def second_ack(manager: Any, req: Any, target: Any, mode: str, meta: Dict[str, Any], text: Any) -> bool:
    """Whether this is a second acknowledgement of one request in its origin chat: one had gone there since it was
    asked, for it or (his own requests, 2026-12-24: he asked in his private chat for his group message to be
    acknowledged) for another request of his. An answer never is one."""
    if req is None or not asked(req) or not (meta.get("_role") == ACK or is_ack(text)):
        return False
    try:
        h = home(manager, req)
        if address(target, mode, meta) not in h.keys:
            return False
        mine = his_ask(manager, req)
        for row in manager.store.outbox_to_since([str(target), h.target], float(req.created_at or 0) - 1.0):
            kept = json.loads(row.get("meta_json") or "{}")
            if kept.get("_role") != ACK:
                continue
            about = kept.get(FOR)
            if str(about or "") == str(req.id):
                return True
            other = manager.store.get_request(int(about)) if about and mine else None
            if other is not None and his_ask(manager, other) and address(target, mode, meta) not in home(manager, other).keys:
                return True         # sent here by work he asked for in another chat of his
    except Exception:  # noqa: BLE001 - unreadable: said
        logger.debug("[outbox] #%s its acknowledgements could not be read", getattr(req, "id", "?"), exc_info=True)
    return False


_THE_GROUP = re.compile(r"\b(?:gc|group ?chat|the group|group (?:text|thread|message)|(?:that|this|my|our) group)\b", re.I)
GROUP_WORK_S = 3600.0


def _group_he_means(manager: Any, req: Any) -> Optional[Home]:
    """For something he asked in his private chat ABOUT a request of his in a group (acknowledge it, answer it there):
    that group. Read from the request his words were understood to be about, or his words and his newest request in a
    group within the hour. Only ever used to say less in his private chat, never to let a send go."""
    status = getattr(req, "status", None) or {}
    ref = re.fullmatch(r"R(\d+)", str(((status.get("understood") or {}).get("refers_to") or {}).get("ref") or ""))
    first = [manager.store.get_request(int(ref.group(1)))] if ref else []
    said = _own_words(getattr(req, "original_message", "") or "")
    rows = first + (manager.store.recent_requests(limit=40) if _THE_GROUP.search(said) else [])
    for other in rows:
        if other is None or other.id == req.id or not asked(other) or not his_ask(manager, other):
            continue
        if float(req.created_at or 0) - float(other.created_at or 0) > GROUP_WORK_S or other.id > req.id:
            continue
        h = home(manager, other)
        if h.group:
            return h
    return None


def quiet_for_him(manager: Any, target: Any, mode: str, meta: Dict[str, Any], *, talk: bool, to_him: str) -> bool:
    """Whether this message to the owner's private chat only tells him about work he asked for himself in a group, which
    he reads there (2026-12-24: "this message was also unnecessary", "if I asked, regardless of the surface this kind of
    text is not needed"). Never a card or a question of his to answer, never a failure, and never the only word said."""
    if meta.get("ask_request_id") or meta.get("card_for") or meta.get("failure_request_id") or \
            meta.get("telegram_buttons") or to_him not in ("", OWN):
        return False
    try:
        if not his_place(manager, target, mode, meta):
            return False
        notice = meta.get("headsup_for")
        if notice:      # what somebody asked in a group (gate/headsup.py): never when it was him
            return his_ask(manager, manager.store.get_request(int(notice)))
        req = _request_of(manager, meta) or _asked_now(manager, meta)
        if to_him or not talk or req is None or not asked(req) or not his_ask(manager, req):
            return False
        if home(manager, req).kind != "his":
            return False            # asked elsewhere: `ruling` sends it there
        there = _group_he_means(manager, req)
        if there is None:
            return False
        if meta.get("_role") == ACK:
            return True
        # Said in the group since he asked: he read it there, and "I told the group" adds nothing.
        return not (meta.get("generated_files") or meta.get("generated_images")) and bool(
            manager.store.outbox_to_since([there.target], float(req.created_at or 0)))
    except Exception:  # noqa: BLE001 - unsure: he is told
        logger.debug("[outbox] could not tell whether he needs to hear this", exc_info=True)
        return False


def _asked_now(manager: Any, meta: Dict[str, Any]) -> Any:
    """The request made from the message an acknowledgement answers (session sends name no request)."""
    rid = meta.get(FOR)
    return manager.store.get_request(int(rid)) if rid else None


NOT_NAMED = ("Not sent: nobody asked for this to go there. Answer in the chat this was asked in (send_message to "
             "\"requester\"). If it should go to someone else, ask which chat or person with the ask tool.")


def _readdressed(meta: Dict[str, Any], h: Home, mode: str) -> Dict[str, Any]:
    from .manager import _TELEGRAM_ONLY_META
    kept = {k: v for k, v in meta.items() if k not in _ROUTING and k not in _TELEGRAM_ONLY_META}
    return {**h.meta, **kept}


def at_permission(req: Any, name: str, args: Dict[str, Any], manager: Any, decision: Tuple[str, str, str]
                  ) -> Tuple[str, str, str]:
    """The same rule where a run's tool call is decided (permhook.decide), so no card is raised for a place nobody
    named: refused there, with what to do instead. A place only his yes can settle waits for it. What the permission
    step lets work nobody asked for do unasked (his standing rule) is named by that rule."""
    if decision[0] == "deny" or manager is None or getattr(manager, "store", None) is None:
        return decision
    try:
        fresh = manager.store.get_request(int(req.id)) or req
        if decision[0] == "defer" and decision[2] == "send" and _call_origin_reply(manager, fresh, name, args):
            from . import secretsend
            if not secretsend.found(args):
                return "allow", "", ""      # his own request, answered where he asked it: never his to approve
        places = _of_call(manager, fresh, name, args)
        if not places:
            return decision
        h = home(manager, fresh)
        for p in places:
            where = next(iter(p["addresses"]))
            dest = p.get("place") or {}
            if where in h.keys or dest.get("owner") or dest.get("requester") or where in _his_keys(manager):
                continue
            said = standing(manager, fresh, where)
            if said == "yes":
                continue
            if not asked(fresh):
                if decision[0] == "allow":
                    add(manager, req, [_entry(p["who"], p["addresses"], BY_RULE)])
                continue
            if said == "ask":
                if decision[0] == "allow":
                    decision = ("defer", "Ask before sending this: it is not certain who was meant.", "send")
                continue
            _count(fresh.id, "refused", str(dest.get("mode") or name.rsplit("_", 1)[-1]), "a place nobody named")
            return "deny", NOT_NAMED, "destination"
    except ValueError:
        return decision                 # the address does not resolve: the tool says what is wrong with it
    except Exception:  # noqa: BLE001 - the Outbox still checks it
        logger.warning("[outbox] #%s a send's place could not be checked at its call", getattr(req, "id", "?"),
                       exc_info=True)
    return decision


def typing(fn: Any) -> Any:
    """The typing indicator shows in the chat the session answers and nowhere else, whatever chat the routing details
    at hand came from (GateSession.typing_start gives the session's own chat)."""
    if fn is None:
        return None

    async def show(chat_id: str, mode: str, meta: Dict[str, Any]) -> None:
        if mode == "telegram" and str(chat_id).startswith("tg:"):
            own = str(chat_id)[3:]
            given = str((meta or {}).get("telegram_chat_id") or own)
            if given != own:
                logger.warning("[outbox] typing destination corrected: it was addressed to another chat")
            meta = {**(meta or {}), "telegram_chat_id": own}
        await fn(chat_id, mode, meta)
    return show


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)
