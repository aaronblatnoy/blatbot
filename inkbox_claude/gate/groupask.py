"""A run's question about the owner's own request in a group goes to that group.

The owner's rule (2026-12-14): when he asks for something in a group chat and the run needs to ask him
something, the question is posted in that group, as a reply to his message, with its answers as buttons;
it does not move to his private chat. Three things keep that safe:

* Only his answer resolves it. A tap counts only from his own account (askcard._tap, through
  `tap_allowed`); anyone else's tap is refused with one short line shown to that person alone ("Only the
  owner can answer this."), nothing in the chat (2026-12-21; it was an empty acknowledgement before).
  A message answers it only when it is his (handle_approver_command runs for the verified owner alone)
  and it is matched the way his answers in his own chat are: a reply on the question, a typed answer
  button, or the answer judgment (manager._waiting_question_answered). Anyone else's message, a reply
  on the question included, is their own message.
* A question that would show the group something it may not read goes to his private chat as before.
  The group may read its own conversation (gate/brainaccess.py: chat:<group>; a group run's memory
  reads are already that conversation only, graphmem.groups_for_request). Everything else the run read
  is his alone: mail, calendars, his notes, his other chats, files, any connection. While the run
  works, the distinctive terms of what it read from those (names, dates, numbers, addresses: `terms`)
  are kept on the request (PRIVATE_KEY, across every resume). A question that carries a term found in
  those reads and not in the group's own words reveals it. Fails closed: a run whose earlier reads are
  unknown, more reads than are kept, or any error sends the question privately.
* Requests from anyone else in a group are unchanged: their questions go to him privately.

An approval card for his own request in a group goes there the same way (2026-12-24, card_destination, post_card), with
the same two limits; an email's card and a card with files stay in his own chat.

Telegram groups only (buttons, replies and verified taps exist there); a group on another surface keeps
the private route. A group set to "silent" never gets the question either.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Set

logger = logging.getLogger(__name__)

# On the request's status: {"terms": [...], "overflow": bool, "unknown": bool, "segments": n}
PRIVATE_KEY = "private_reads"
# On the request's status once the question went to a group: {"chat": "tg:<id>", "message": "tg:<id>:<n>"}
POSTED_KEY = "group_ask"
MAX_TERMS = 4000
MAX_READ_CHARS = 400_000

# What a run reads that the group may also read: its own conversation through long-term memory (a group
# run reads that group only), and the public web. The ask and send tools return no data. Anything not
# named here is the owner's alone.
_GROUP_SAFE_TOOLS = frozenset({
    "memory_search", "memory_episodes", "WebSearch", "WebFetch",
    "send_message", "react_message", "nothing_to_send", "state_why", "set_followup", "cancel_followup",
    "change_schedule",
})

_MONTHS = {"jan": "jan", "january": "jan", "feb": "feb", "february": "feb", "mar": "mar", "march": "mar",
           "apr": "apr", "april": "apr", "may": "may", "jun": "jun", "june": "jun", "jul": "jul", "july": "jul",
           "aug": "aug", "august": "aug", "sep": "sep", "sept": "sep", "september": "sep", "oct": "oct",
           "october": "oct", "nov": "nov", "november": "nov", "dec": "dec", "december": "dec"}
_DAYS = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
         "mon", "tue", "tues", "wed", "thu", "thur", "thurs", "fri", "sat", "sun"}
# Capitalised words that name nothing (sentence openers, pronouns, the usual verbs of a question).
_PLAIN = {"i", "i'm", "i'll", "i've", "i'd", "a", "an", "the", "and", "or", "but", "if", "so", "to", "of", "in",
          "on", "at", "by", "for", "with", "from", "as", "is", "are", "was", "were", "be", "do", "does", "did",
          "should", "shall", "would", "could", "can", "will", "may", "might", "must", "what", "which", "when",
          "where", "who", "whom", "why", "how", "this", "that", "these", "those", "it", "its", "you", "your",
          "we", "our", "they", "their", "he", "she", "his", "her", "him", "my", "me", "yes", "no", "ok", "okay",
          "please", "let", "lock", "set", "send", "schedule", "book", "find", "create", "reply", "share", "invite",
          "cancel", "remind", "draft", "write", "start", "stop", "hold", "wait", "tell", "post", "want", "keep", "use", "make", "add", "pick",
          "choose", "confirm", "go", "move", "put", "check", "ask", "tell", "email", "emails", "text", "call",
          "meeting", "today", "tomorrow", "tonight", "morning", "evening", "afternoon", "night", "week", "am",
          "pm", "both", "either", "neither", "all", "any", "one", "two", "some", "none", "not", "also", "then",
          "there", "here", "now", "later", "before", "after", "about", "around", "just", "only"}
_DATE_A = re.compile(r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b",
                     re.I)
_DATE_B = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(" + "|".join(sorted(_MONTHS, key=len, reverse=True))
                     + r")\b", re.I)
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9'&$:.@_-]*[A-Za-z0-9]|[A-Za-z0-9]")
_SENTENCE_END = re.compile(r"[.!?:;]\s*$")


def _norm(tok: str) -> str:
    return tok.lower().strip(".'-_:")


def _dates(text: str) -> Set[str]:
    out = {f"{_MONTHS[m.group(1).lower()]} {int(m.group(2))}" for m in _DATE_A.finditer(text)}
    out |= {f"{_MONTHS[m.group(2).lower()]} {int(m.group(1))}" for m in _DATE_B.finditer(text)}
    return out


def _distinctive(tok: str, *, capital_ok: bool) -> bool:
    low = _norm(tok)
    if not low or low in _PLAIN or low in _DAYS or low in _MONTHS:
        return False
    if any(c in tok for c in "@") or re.search(r"\.[a-z]{2,}$", low):
        return True                                     # an address, a handle, a domain
    if any(c.isdigit() for c in tok):
        digits = re.sub(r"\D", "", low)
        if low.isdigit() and (len(digits) <= 2 or (len(digits) == 4 and 1900 <= int(digits) <= 2100)):
            return False                                # a bare day number or a year says little alone
        return True                                     # a time, an amount, a number
    if len(low) < 2:
        return False
    if tok.isupper() and len(tok) >= 2:
        return True                                     # an acronym
    return capital_ok and tok[0].isupper()              # a name


def terms(text: Any) -> Set[str]:
    """The distinctive terms of a question: names, acronyms, addresses, numbers and times, and dates
    (as "jan 20"). The first word of a sentence counts only when it is not an ordinary word."""
    text = str(text or "")
    out = _dates(text)
    prev_end = True
    for m in _TOKEN.finditer(text):
        tok = m.group(0)
        if _distinctive(tok, capital_ok=not prev_end or _norm(tok) not in _PLAIN):
            out.add(_norm(tok))
        prev_end = bool(_SENTENCE_END.search(text[m.end():m.end() + 2]))
    return out


def read_terms(text: Any) -> Set[str]:
    """The terms a read could hand to a question: every capitalised word, acronym, address and number in
    it (anywhere in a sentence), its dates, and the pieces of its addresses."""
    text = str(text or "")
    out = _dates(text)
    for m in _TOKEN.finditer(text):
        tok = m.group(0)
        if _distinctive(tok, capital_ok=True):
            low = _norm(tok)
            out.add(low)
            if "@" in low or "." in low:
                out |= {p for p in re.split(r"[@._-]+", low) if len(p) >= 2}
    return out


def words(text: Any) -> Set[str]:
    """Everything the group's own text says, as lower-case words, its dates and its address pieces, to
    check a term against."""
    text = str(text or "")
    out = _dates(text)
    for m in _TOKEN.finditer(text):
        low = _norm(m.group(0))
        if low:
            out.add(low)
            out |= {p for p in re.split(r"[@._-]+", low) if p}
    return out


def private_tool(name: Any, *, answered_in_group: bool = False) -> bool:
    """Whether what this tool returned is the owner's alone (anything not known to be the group's own
    conversation or the public web). The ask tool's result is his answer: the group's only when he gave
    it to a question posted in that group (`answered_in_group`)."""
    from .outcomes import ASK_TOOL_NAME
    short = str(name or "").split("__")[-1]
    if short == ASK_TOOL_NAME:
        return not answered_in_group
    return short not in _GROUP_SAFE_TOOLS


def tool_text(content: Any) -> str:
    """The text of a tool result block's content (a string or a list of text parts)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, dict):
                parts.append(str(c.get("text") or ""))
            else:
                parts.append(str(getattr(c, "text", "") or c))
        return "\n".join(parts)
    return str(content or "")


def digest(previous: Any, reads: Iterable[str], *, resumed: bool) -> Dict[str, Any]:
    """This run's private reads so far: the earlier segments' (`previous`, kept on the request) and this
    segment's. A resumed segment with nothing kept from before is marked unknown (fails closed)."""
    prev = previous if isinstance(previous, dict) else None
    out = {"terms": set(prev.get("terms") or []) if prev else set(),
           "overflow": bool(prev and prev.get("overflow")),
           "unknown": bool((prev and prev.get("unknown")) or (resumed and prev is None)),
           "segments": int((prev or {}).get("segments") or 0) + 1}
    for text in reads:
        out["terms"] |= read_terms(text)
    if len(out["terms"]) > MAX_TERMS:
        out["overflow"] = True
        out["terms"] = set(sorted(out["terms"])[:MAX_TERMS])
    out["terms"] = sorted(out["terms"])
    return out


def leaked(question: str, options: Any, private: Any, readable: str) -> Set[str]:
    """The terms of the question (and its answers) that come from the owner's private reads and that the
    group's own words do not hold. With the reads unknown or too many to keep, every term the group's
    words do not hold counts."""
    asked = terms(question) | set().union(*[terms(o) for o in (options or []) if str(o).strip()] or [set()])
    if not asked:
        return set()
    seen = words(readable)
    outside = {t for t in asked if t not in seen}
    if not outside:
        return set()
    p = private if isinstance(private, dict) else {"unknown": True}
    if p.get("unknown") or p.get("overflow"):
        return outside
    found = set(p.get("terms") or [])
    return {t for t in outside if t in found}


# -- where it goes ---------------------------------------------------------------------------------

def _readable_text(manager: Any, req: Any, chat: str) -> str:
    """What the group may read about this request: the words that asked it and the group's own stored
    conversation."""
    parts = [str(getattr(req, "original_message", "") or ""), str(getattr(req, "summary", "") or "")]
    rows = manager.store.history(chat, limit=200)
    parts += [str(r.get("text") or "") for r in rows]
    return "\n".join(parts)


def destination(manager: Any, req: Any, question: str, options: Any) -> Optional[Dict[str, Any]]:
    """The group a run's question goes to, or None when it goes to the owner privately (today's route).
    Only his own request, asked in a Telegram group that is not silent, with a question that reveals
    nothing the group may not read. Any error gives None."""
    try:
        if req is None or getattr(req, "schedule_id", None) or str(getattr(req, "mode", "")) != "telegram":
            return None
        if not manager._asked_by_owner(req):
            return None
        from . import outcomes
        dest = outcomes._to_requester(manager, req, None)
        if not dest.get("group") or dest.get("mode") != "telegram":
            return None
        from . import roommode
        if roommode.effective_mode(manager.store.get_response_mode(dest["target"])) == "silent":
            return None
        status = getattr(req, "status", None) or {}
        fresh = manager.store.get_request(req.id)
        if fresh is not None:
            status = {**(fresh.status or {}), **status}
        # None (a run whose reads were never kept) is unknown: leaked() fails closed on it.
        private = status.get(PRIVATE_KEY)
        hit = leaked(question, options, private, _readable_text(manager, req, str(req.chat_id)))
        if hit:
            logger.info("[groupask] #%s question carries %d term(s) the group has not seen from private reads; "
                        "asked privately", req.id, len(hit))
            return None
        return dest
    except Exception as exc:  # noqa: BLE001 - fails closed: the private route
        logger.warning("[groupask] #%s could not decide where the question goes (%s); asked privately",
                       getattr(req, "id", "?"), type(exc).__name__)
        return None


def card_destination(manager: Any, req: Any, text: str, files: bool) -> Optional[Dict[str, Any]]:
    """The group an approval card about his own request goes to: the Telegram group he asked in, where only his own tap
    counts (tap_allowed); None when it goes to his own chat. His own chat it is for an email (its Send is pressed only
    there, gate/sendpress.py), for a card with files, and for one that would show the group something it may not read,
    by the same check as a question. Any error gives None."""
    try:
        from . import sendpress
        if files or sendpress.held_email(manager, req):
            return None
        status = dict(getattr(req, "status", None) or {})
        held = status.get("held_message") or {}
        run = manager.store.get_request(int(held.get("for_request") or 0)) if held else req     # whose reads it was
        kept = ((run.status or {}) if run is not None else {}).get(PRIVATE_KEY) or status.get(PRIVATE_KEY)
        import dataclasses
        return destination(manager, dataclasses.replace(req, status={**status, PRIVATE_KEY: kept}), text, [])
    except Exception as exc:  # noqa: BLE001 - fails closed: his own chat
        logger.warning("[groupask] #%s could not decide where its card goes (%s); his own chat",
                       getattr(req, "id", "?"), type(exc).__name__)
        return None


async def post_card(manager: Any, req: Any, dest: Dict[str, Any], text: str, *, kind: str,
                    extra: Dict[str, Any]) -> bool:
    """Post an approval card in the group he asked in, laid out as a scheduled run's is there (askcard.schedule_card: its
    buttons, no Edit, no Always allow, marked so only his own tap counts), under his message. False when it could not
    be laid out with its buttons: it then goes to his own chat."""
    from . import askcard, cardtemplates, destination as places
    if (req.status or {}).get("confirm_start"):
        shown, under, before = askcard.start_card_text(req), [], []
        card = {"telegram_buttons": [[{"text": cardtemplates.verb("start"), "callback_data": f"ask:{int(req.id)}:yes"}]],
                "card_for": f"#{int(req.id)}", "card_hash": askcard.card_hash(req), "group_ask": True}
    else:
        shown, card, under, before = askcard.schedule_card(manager, int(req.id), text, group=True)
    if not card.get("telegram_buttons"):
        return False
    older = manager.store.newest_card(int(req.id))
    if older:
        from . import editanswer
        await askcard.settle(manager, int(req.id), editanswer.replaced_line(req))
    base = {**(dest.get("meta") or {}), "conversation_kind": "group", "ask_request_id": int(req.id),
            places.TALK: True}
    piece = {**base, "card_piece": True, "_prepared_exact": True}
    media = {k: extra[k] for k in ("generated_images", "generated_videos") if extra.get(k)}
    reply_to = _source_message(manager, req)
    last = {**base, **card, **media, "_prepared_exact": True, **({"telegram_reply_to": reply_to} if reply_to else {})}
    for words_, meta in [*((w, piece) for w in before), (shown, last), *((w, piece) for w in under)]:
        await manager.send(dest["target"], words_, "telegram", dict(meta), chat_id=dest.get("record") or req.chat_id,
                           record=False, kind=kind, hold_exempt=True)
    try:
        from .. import telegram
        manager.store.add_message(dest.get("record") or req.chat_id, "outbound", telegram.visible(shown), "telegram",
                                  reply_to=getattr(req, "inbound_id", None), role="notice")
    except Exception:  # noqa: BLE001 - the card is out; only its record is missing
        logger.debug("[groupask] #%s card not recorded in the group's history", req.id, exc_info=True)
    logger.info("[groupask] #%s card posted in the group it was asked in", req.id)
    return True


def _source_message(manager: Any, req: Any) -> str:
    """The Telegram message id the request came from (to reply to), or ""."""
    try:
        sid = manager.store.message_source_id(getattr(req, "inbound_id", None))
    except Exception:  # noqa: BLE001
        sid = ""
    m = re.match(r"^tg:(-?\d+):(\d+)$", str(sid or ""))
    return m.group(2) if m else ""


async def post(manager: Any, req: Any, dest: Dict[str, Any], question: str, options: Any) -> Dict[str, Any]:
    """Post the question in the group as a reply to his message, its answers as buttons (the group
    question template, cardtemplates.GROUP_QUESTION_BUTTONS). Returns the delivery."""
    from . import askcard, cardtemplates, ownertext
    q = ownertext.clean(" ".join(str(question or "").split()))
    opts = [str(o) for o in (options or []) if str(o).strip()][:4]
    # The group template's buttons are the question's own answers and nothing else (no Edit, no More).
    markup = (askcard.option_rows(int(req.id), opts)
              if opts and "{answers}" in cardtemplates.GROUP_QUESTION_BUTTONS else [])
    meta = dict(dest.get("meta") or {})
    meta.update({"conversation_kind": "group", "ask_request_id": int(req.id), "card_for": f"#{int(req.id)}",
                 "group_ask": True, "_prepared_exact": True, "card_hash": askcard.card_hash(req)})
    if opts:
        meta["ask_options"] = opts
    if markup:
        meta["telegram_buttons"] = markup
    reply_to = _source_message(manager, req)
    if reply_to:
        meta["telegram_reply_to"] = reply_to
    sent = await manager.send(dest["target"], q, "telegram", meta, chat_id=dest.get("record") or req.chat_id,
                              record=False, kind="approval", hold_exempt=True)
    try:
        manager.store.add_message(dest.get("record") or req.chat_id, "outbound", q, "telegram",
                                  reply_to=getattr(req, "inbound_id", None), role="notice")
    except Exception:  # noqa: BLE001 - the question is out; only its record is missing
        logger.debug("[groupask] #%s question not recorded in the group's history", req.id, exc_info=True)
    logger.info("[groupask] #%s question posted in the group it was asked in", req.id)
    return {"chat": dest["target"], "sent": sent}


# -- who may answer ---------------------------------------------------------------------------------

def card_meta(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        meta = json.loads((row or {}).get("meta_json") or "{}")
    except (ValueError, TypeError):
        return {}
    return meta if isinstance(meta, dict) else {}


def is_group_card(row: Optional[Dict[str, Any]]) -> bool:
    return bool(card_meta(row).get("group_ask"))


def tap_allowed(owner: str, t: Dict[str, Any], row: Optional[Dict[str, Any]]) -> bool:
    """A tap on an ask posted in a group (a run's question, or a scheduled run's held call: askcard.schedule_card)
    counts only from the owner's own account, on that ask's own message in that group."""
    return (bool(owner) and str(t.get("from_id") or "") == owner and not t.get("is_bot")
            and str(t.get("chat_type") or "") in ("group", "supergroup") and is_group_card(row))


def asked_here(manager: Any, chat: str, rid: int) -> bool:
    """Whether request `rid`'s question was posted in this chat (a group question)."""
    try:
        req = manager.store.get_request(int(rid))
    except Exception:  # noqa: BLE001
        return False
    posted = ((getattr(req, "status", None) or {}).get(POSTED_KEY) or {}) if req is not None else {}
    if posted:
        return str(posted.get("chat") or "") == str(chat or "")
    try:
        card = manager.store.newest_card(int(rid))
    except Exception:  # noqa: BLE001
        return False
    return is_group_card(card) and str((card or {}).get("provider_message_id") or "").startswith(f"{chat}:")
