"""Edit on a card keeps the card; his words after it are his own instruction about its matter; he is told truly.

The owner, 2026-12-19, of a card whose whole text an Edit tap replaced with one word: "I don't want the message to
disappear." Then, of what followed his "don't reply to this email, delete it" (a holding line, the card put back with
"Revised. The new card follows." and no card after it, and a notice with nothing under its header): "this here is a
bad response."

The tap. The card stays exactly as it is, its text and its buttons. The question QUESTION goes out as its own short
message, a Telegram reply on the card (so it hangs off the card), marked QUESTION_META with the request (a reply on it
is a reply on the card: manager.ask_pointed_at). The card he tapped is kept on the request (CARD_KEY). His next
message is tied to that card as before (gate/cardedit.py); the question never counts as something said after the tap.

His words. They are an answer to the card, an inbox event like a tap (manager.take_card_edit, gate/cardanswer.py),
whose Decide step revises the request with them (decide_request "edit"); the answer is marked on the request (KEY)
until its outcome is told. Work done first is run again with them as his own instruction (prepare.EDIT_LINE): a
changed reply; no reply at all; a change to the email itself (writekinds.MAILBOX_KINDS: Trash, archive, a label, read;
a forward is a send), requested on a card with its exact call (gate/blockedwrites.py item_change); or both. A run that
writes no reply at his word says so in its ending (outcomes.nothing_to_send, `no_reply`), kept on the request
(NO_REPLY), so no reply is added by code and no reply card is made for it.

What became of the card he tapped is said on it only once it is known, and only what is true:

* a new card went out (a changed reply, or the change to the email): the older card says so as the new one goes
  (manager.send_to_approver, replaced_line): REPLACED, or NO_REPLY_HELD when the new card holds no reply;
* no reply at his word and nothing else to do: closed as a Skip tap closes it (skip), the card says SKIPPED, and one
  line answers his message (the run's own words when it gave them);
* nothing could be done: the card says NOT_DONE, and the one notice (gate/notdone.py) carries the reason and, when a
  write is what is missing, the button that asks for it in his own words.

His message is answered by that outcome. The floor under it (gate/dmfloor.py) waits for the outcome instead of
saying "I'll come back to you" (dmfloor.answer_carried, the same rule as a typed yes that starts a held call), and
speaks only when the work ended with nothing said to him (after_run, at the end of every run of the request).
"""
from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

import logging
import time
from typing import Any, Dict, Optional

from . import ownertext

logger = logging.getLogger(__name__)

QUESTION = "Changes?"
QUESTION_META = "card_edit_question"     # outbox meta of the question: the request whose card it hangs off
CARD_KEY = "card_edit_card"              # request status: the card he tapped Edit on ("tg:<chat>:<message>")
ASKED_KEY = "card_edit_asked"             # request status: when the question was asked (once a request)
KEY = "edit_answer"                      # request status: his answer, until its outcome is told
NO_REPLY = "no_reply_at_his_word"        # prepare status: the run wrote no reply because his words said not to

REPLACED = "Replaced by the newer card below."
NO_REPLY_HELD = "No reply was written, at your word. Waiting on your tap below: {what}."
SKIPPED = "Skipped at your word. No reply was written."
SKIPPED_TOLD = "Skipped at your word: no reply was written to {who}."
NOT_DONE = "Not done: {why}."

_WORKING = ("approved", "running", "queued")


# -- the tap -------------------------------------------------------------------------------------------------------

def card_ref(chat_id: Any, message_id: Any) -> str:
    return f"tg:{chat_id}:{message_id}"


def asked_before(req: Any) -> bool:
    """The question was already asked about this request's card: a second tap needs no second question."""
    return bool((getattr(req, "status", None) or {}).get(ASKED_KEY))


def words_on_the_way(manager: Any, t: Dict[str, Any]) -> bool:
    """A message of his in this chat is being read right now: he said what to change before he tapped."""
    session = (getattr(manager, "sessions", None) or {}).get(f"tg:{t.get('chat_id')}")
    return getattr(session, "_fold_meta", None) is not None


async def ask(manager: Any, req: Any, t: Dict[str, Any]) -> bool:
    """Edit was tapped on this card: the card is left exactly as it is, the card is kept on the request, and the
    question goes out as a reply on it: once for a request, and not when his words are already here. True when the
    question went. Never raises."""
    rid = int(req.id)
    first = not asked_before(req) and not words_on_the_way(manager, t)
    try:
        manager.store.put_status(rid, CARD_KEY, card_ref(t["chat_id"], t["message_id"]))
    except Exception:  # noqa: BLE001 - the tap's mark is what ties his words to the card
        logger.debug("[edit] #%s the card he tapped was not kept", rid, exc_info=True)
    if not first:
        logger.info("[edit] #%s Edit tapped: his words are already here or were asked for once; not asked again", rid)
        return False
    try:
        manager.store.put_status(rid, ASKED_KEY, time.time())
        # Through the one routing function to his chats (ownerroute.pick): the card's own chat, as a reply on it.
        await manager.send_to_approver(QUESTION, kind="reply", channel="telegram", exact=True, about=req,
                                       extra_meta={"telegram_reply_to": str(t.get("message_id") or ""),
                                                   QUESTION_META: rid})
        return True
    except Exception as exc:  # noqa: BLE001 - the card is still there; his words still answer it
        logger.warning("[edit] #%s the question after Edit did not go (%s)", rid, type(exc).__name__)
        return False


def is_question(meta: Any, rid: Optional[int] = None) -> bool:
    """This outbox meta is the question after an Edit tap (on request `rid`'s card when given)."""
    if not isinstance(meta, dict) or not meta.get(QUESTION_META):
        return False
    try:
        return rid is None or int(meta[QUESTION_META]) == int(rid)
    except (TypeError, ValueError):
        return False


# -- his words -----------------------------------------------------------------------------------------------------

def marked(req: Any) -> Dict[str, Any]:
    got = ((getattr(req, "status", None) or {}).get(KEY)) if req is not None else None
    return got if isinstance(got, dict) else {}


def entry_for(store: Any, req: Any, words: str) -> Dict[str, Any]:
    """The mark of his answer: the card he answered (the one he tapped, else the newest card), his words, when."""
    card = str((getattr(req, "status", None) or {}).get(CARD_KEY) or "")
    if not card:
        try:
            card = str((store.newest_card(int(req.id)) or {}).get("provider_message_id") or "")
        except Exception:  # noqa: BLE001
            card = ""
    return {"card": card, "words": " ".join(str(words or "").split()), "at": time.time()}


def begin(manager: Any, session: Any, req: Any, words: str) -> Dict[str, Any]:
    """His words answer this card: marked on the request, and the floor under his message waits for the outcome."""
    entry = entry_for(manager.store, req, words)
    try:
        manager.store.put_status(int(req.id), KEY, entry)
    except Exception:  # noqa: BLE001
        logger.debug("[edit] #%s his answer was not marked", req.id, exc_info=True)
    if session is not None:
        from . import dmfloor
        dmfloor.answer_carried(session, int(req.id))
    return entry


def no_reply(p: Any) -> bool:
    """The run wrote no reply because his own words said not to (only ever with his words on the request)."""
    return isinstance(p, dict) and bool(p.get(NO_REPLY)) and bool(str(p.get("change") or "").strip())


def no_reply_of(req: Any) -> bool:
    return no_reply(((getattr(req, "status", None) or {}).get("prepare")) if req is not None else None)


def keep_no_reply(manager: Any, request: Any) -> bool:
    """The run ended saying no reply is written at his word (nothing_to_send `no_reply`): kept on the request when his
    words are on it. True when kept."""
    if manager is None or request is None:
        return False

    def keep(p: Dict[str, Any]) -> bool:
        if not str(p.get("change") or "").strip():
            return False
        p[NO_REPLY] = True
        return True
    try:
        kept = bool(manager.store.edit_prepared(int(request.id), keep))
    except Exception:  # noqa: BLE001
        kept = False
    if kept:
        logger.info("[edit] #%s no reply is written, at his word", request.id)
    return kept


# -- what became of the card he answered ---------------------------------------------------------------------------

def replaced_line(req: Any) -> str:
    """What the older card says as a newer card for the same request goes out (manager.send_to_approver)."""
    try:
        status = (getattr(req, "status", None) or {}) if req is not None else {}
        c = status.get("confirm") or {}
        if marked(req) and no_reply_of(req) and c.get("tool"):
            from . import blockedwrites, readycard
            if readycard.held_response(c) is None:
                what = blockedwrites.describe(req, str(c["tool"]), dict(c.get("args") or {}))
                what = what[:1].lower() + what[1:] if what else "the change"
                return NO_REPLY_HELD.format(what=ownertext.one_line(what, 140).rstrip("."))
    except Exception:  # noqa: BLE001 - the plain line is still true
        logger.debug("[edit] the older card's line could not be made", exc_info=True)
    return REPLACED


def closing_words(p: Dict[str, Any]) -> str:
    """The run's own closing words (prepare.CLOSING), one line."""
    from . import prepare
    return ownertext.one_line(str((p or {}).get(prepare.CLOSING) or ""), 300)


async def skip(manager: Any, req: Any) -> None:
    """No reply at his word and nothing else to do: closed as his Skip tap closes it (the request rejected, the item
    declined, the ledger and memory told he said no), the card he answered says so, and one line answers him."""
    from . import ignoretask, prepare, readycard
    rid = int(req.id)
    fresh = manager.store.get_request(rid) or req
    manager.store.set_state(rid, "rejected")
    manager.store.set_thread(fresh.chat_id, "idle")
    prepare.record(manager.store, rid, "declined")
    try:
        ignoretask.record(manager, fresh, actor=_OWNER_FIRST.lower(), source="telegram card")
    except Exception:  # noqa: BLE001 - the skip stands
        logger.debug("[edit] #%s the skip was not recorded in the ledger", rid, exc_info=True)
    try:
        await manager.family_moved(fresh, False, "you rejected")
    except Exception:  # noqa: BLE001
        logger.debug("[edit] #%s its family was not told", rid, exc_info=True)
    readycard._record_item(manager.store, readycard.prepared(fresh), "skipped", "no reply, at his word", rid)
    await _settle(manager, manager.store.get_request(rid) or fresh, SKIPPED)
    said = closing_words(readycard.prepared(fresh)) or SKIPPED_TOLD.format(who=readycard._who(fresh) or "them")
    try:
        await manager.send_to_approver(said, kind="reply", about=fresh, exact=True)
    except Exception as exc:  # noqa: BLE001 - the card says it
        logger.warning("[edit] #%s the skip was not told (%s)", rid, type(exc).__name__)
    logger.info("[edit] #%s skipped at his word", rid)


def _newer_card(store: Any, req: Any, entry: Dict[str, Any]) -> bool:
    """A card for this request went out after his answer (the older card then says so: replaced_line)."""
    try:
        row = store.newest_card(int(req.id)) or {}
    except Exception:  # noqa: BLE001
        return False
    pid = str(row.get("provider_message_id") or "")
    return bool(pid) and pid != str(entry.get("card") or "") and float(row.get("sent_at") or 0) >= float(
        entry.get("at") or 0)


def _settled_since(manager: Any, rid: int, since: float) -> bool:
    return float((getattr(manager, "_cards_settled", None) or {}).get(int(rid), 0)) >= float(since or 0)


async def _settle(manager: Any, req: Any, line: str) -> bool:
    """The card he answered says `line`, unless a newer card replaced it or it was settled since his answer."""
    entry = marked(req) or {"at": 0.0}
    if _newer_card(manager.store, req, entry) or _settled_since(manager, int(req.id), float(entry.get("at") or 0)):
        return False
    return bool(await manager.card_outcome(int(req.id), line))


def outcome_line(req: Any) -> str:
    """What the card he answered says when no newer card replaced it, by how the work ended ("" while it waits)."""
    state = str(getattr(req, "state", "") or "")
    if state == "rejected":
        return SKIPPED
    if state in ("done", "failed", "expired", "cancelled"):
        why = notdone_why(req)
        return NOT_DONE.format(why=why) if why else "Not done."
    return ""


def notdone_why(req: Any) -> str:
    from . import notdone
    why = ownertext.one_line(notdone.reason_line(req), 160).rstrip(".")
    return why[:1].lower() + why[1:] if why[:2] != why[:2].upper() else why


async def after_run(manager: Any, rid: int) -> None:
    """A run of a request ended (manager.execute's end): when it carried his answer after Edit and the work is over,
    the card he answered says what became of it (when no newer card already did), the mark comes off, and the floor
    under his message hears the end. Never raises."""
    try:
        req = manager.store.get_request(int(rid))
        entry = marked(req)
        if req is None or not entry:
            return
        if req.state in _WORKING:
            return                              # prepared again (a check, new messages): its next end tells
        line = outcome_line(req)
        if line:
            await _settle(manager, req, line)
        manager.store.put_status(int(rid), KEY, None)
        manager.store.put_status(int(rid), CARD_KEY, None)
        from . import dmfloor
        await dmfloor.after_answer(manager, int(rid))
    except Exception:  # noqa: BLE001
        logger.exception("[edit] #%s the outcome of his answer could not be told", rid)
