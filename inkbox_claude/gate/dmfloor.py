"""The floor under every direct message: a message a person sends the assistant one to one always ends with words
back to that person (the owner, 2026-12-18: "any dm to the assistant on any channel needs a response").

Why. A direct message can end in many ways with nothing said: a step that decides nothing needs saying, a run that
ends quiet, a message folded into a request that was already running or deduped onto one, an answer to an open
question, a step held for the owner's yes where only he gets a card, a run that fails, times out or is stopped, a
model call that errors and hands the message on. Each was a rule of its own somewhere. This is one check at the two
places where every one of them ends, so a new path cannot slip past:

* the end of an inbound direct message's handling (GateSession.handle_inbound, after_inbound()): if nothing was
  sent to that sender since it arrived, and no request of theirs is running that will answer it, the floor says
  one plain line: it was taken in and what happens next (a request is waiting), or that the message was read;
* the end of a request that came from a direct message (GateSessionManager.execute's end, and any other move of a
  request to an ended state, seen through Store.CHANGE_LISTENERS; after_request()): if nothing but an
  acknowledgement went to its sender for it, the floor says how it ended (done with nothing more to report, could
  not be done and why, stopped, declined, ran out of time), or that it was taken in when its answer is held for the
  owner's yes.

* the end of a held call the owner's typed answer approved (GateSessionManager.perform_confirmed's end;
  after_held_call): his turn ends while the call is still being carried out, so the floor says nothing then and the
  call's outcome is the answer. When the call ends with nothing said to him about it since his message (a merge
  whose outcome was only written into its card, which is an edit and sends nothing), its outcome is said then. A
  failed approved write is said by gate/failedwrite.py; the floor then has nothing to add.
* the end of the work his typed answer to an open card started (his words after Edit: gate/editanswer.py;
  answer_carried, after_answer): the same rule. His turn ends while that work runs, so the floor says nothing then;
  the work's outcome (a new card, his skip, the notice of what could not be done) is the answer. When it ends with
  nothing said to him since his message, its outcome is said then.

The floor speaks only when nothing was said, once, and logs `[dm] <chat>: nothing was said; the floor answered`.

What it leaves as it is: group chats (the group rules decide when to speak); a reaction or tapback (not a
message); automated senders (a no-reply or notification mailbox, mail from another agent) and anything the gateway
already drops to prevent loops (its own messages, a sender it does not allow); a live phone call (spoken turn by
turn); timers, feeds, goals, schedules and other events that are not a person's message. Its lines are the
instance's own (wording.dm_floor_line).
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import time
import weakref
from typing import Any, Dict, Iterable, List, Optional, Set

logger = logging.getLogger(__name__)

# The one-to-one channels the gateway serves: the chat apps, text messages, email to the assistant's own address,
# and the console's chat with the owner.
CHANNELS = ("telegram", "imessage", "sms", "whatsapp", "email", "console")
ENDED = ("done", "failed", "rejected", "expired", "cancelled")
LIVE = ("approved", "running", "queued", "waiting", "pending", "suggested", "drafted")
# A request that ends outside a run (an owner's no, an expiry) is checked this long after, so the line the step
# that ended it sends goes first and the floor sees it.
LATER_S = 4.0
# Keys of a send's meta that tie it to a request.
_REQUEST_KEYS = ("_request_id", "ask_request_id", "action_request_id", "failure_request_id")

_since: Dict[int, float] = {}        # when he last answered a request's question (answered_question)
_answered: Set[int] = set()          # requests the floor already spoke for (in this process)
# Held calls his message approved that were still being carried out when his turn ended: the turn's answer is their
# outcome (after_held_call), so the floor waits for it instead of saying "I'll come back to you". By request id: the
# chat, channel and record to answer in, and when his message arrived.
_owed: Dict[Any, Dict[str, Any]] = {}   # request id, or "proof:<id>" for a line that follows on its own
_carrying: Set[int] = set()          # held calls being carried out right now (manager.perform_confirmed)


# ---- who it is for -----------------------------------------------------------------------------------------

def _automated(mode: str, sender: str, meta: Dict[str, Any]) -> bool:
    if mode != "email":
        return False
    from . import peopleindex
    return bool(peopleindex.is_automated_email(sender) or (meta or {}).get("agent_identity"))


def session_exempt(session: Any, body: str = "") -> str:
    """Why the floor does not apply to this inbound turn ("" when it does)."""
    try:
        mode = str(getattr(session, "mode", "") or "")
        meta = dict(getattr(session, "reply_meta", None) or {})
        if mode not in CHANNELS:
            return f"not a one-to-one channel ({mode or 'none'})"
        if session.in_group() or meta.get("conversation_kind") == "group" or str(body or "").lstrip().startswith(
                ("[inkbox:group_sms ", "[inkbox:group_imessage ")):
            return "a group chat"
        if meta.get("reaction"):
            return "a reaction"
        if not str(body or "").strip():
            return "no words"
        if _automated(mode, str(meta.get("sender") or ""), meta):
            return "an automated sender"
    except Exception:  # noqa: BLE001 - unreadable: say nothing more than today
        return "unreadable"
    return ""


def request_exempt(manager: Any, req: Any) -> str:
    """Why the floor does not apply to this request ("" when it came from a person's direct message)."""
    status = getattr(req, "status", None) or {}
    if not getattr(req, "inbound_id", None):
        return "not from a message"
    if getattr(req, "schedule_id", None) or status.get("feed_source") or status.get("held_message"):
        return "not a person's message"
    sender = str(getattr(req, "sender", "") or "")
    if sender.startswith(("goal:", "feed:", "timer:", "schedule:")):
        return "not a person's message"
    mode = str(getattr(req, "mode", "") or "")
    if mode not in CHANNELS:
        return f"not a one-to-one channel ({mode or 'none'})"
    try:
        from . import knowledge
        if knowledge.chat_is_group(manager.store, str(req.chat_id)):
            return "a group chat"
    except Exception:  # noqa: BLE001
        pass
    route = _route(manager, str(req.chat_id)) or {}
    meta = route.get("meta") or {}
    if meta.get("conversation_kind") == "group":
        return "a group chat"
    if _automated(mode, sender.split(":", 1)[-1], meta):
        return "an automated sender"
    return ""


# ---- what was said -----------------------------------------------------------------------------------------

def _targets(manager: Any, chat_id: str, owner: bool) -> Set[str]:
    out = {str(chat_id)}
    if owner:
        try:
            from . import ownerroute
            for target, meta in ownerroute.targets(manager).values():
                out.add(str(target))
                if (meta or {}).get("conversation_id"):
                    out.add(str(meta["conversation_id"]))
        except Exception:  # noqa: BLE001
            pass
    return {t for t in out if t}


def _rows(manager: Any, targets: Iterable[str], since: float) -> List[Dict[str, Any]]:
    try:
        return manager.store.outbox_to_since(sorted(set(targets)), since)
    except Exception:  # noqa: BLE001 - unreadable: count nothing, the floor may speak
        logger.debug("[dm] the outbox could not be read", exc_info=True)
        return []


def _written(manager: Any, chats: Iterable[str], since: float) -> List[Dict[str, Any]]:
    """Outbound messages written down in these records since `since` (a send that skipped the outbox too)."""
    try:
        return manager.store.outbound_since(sorted(set(chats)), since)
    except Exception:  # noqa: BLE001
        logger.debug("[dm] the message log could not be read", exc_info=True)
        return []


def _meta(row: Dict[str, Any]) -> Dict[str, Any]:
    try:
        out = json.loads(row.get("meta_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def said_since_arrival(manager: Any, session: Any, arrived: float) -> bool:
    """Something went to this sender (any send, an acknowledgement included) since the message arrived."""
    store = manager.store
    if getattr(session, "inbound_id", None) and store.responses_to(int(session.inbound_id)):
        return True
    targets = _targets(manager, str(session.chat_id), bool(session.is_approver()))
    if _rows(manager, targets, arrived):
        return True
    records = targets | {str(getattr(session, "record_id", "") or "")}
    return bool(_written(manager, records, arrived))


def said_for_request(manager: Any, req: Any) -> bool:
    """Something other than an acknowledgement went to its sender for this request since it was made: its answer
    (a reply to the message it came from), a send tied to it, or (someone else's chat, where everything said is
    about their own messages) any send to them in that time."""
    store = manager.store
    answered = _since.get(int(req.id), 0.0)
    if req.inbound_id and not answered and any(r != "ack" for r in store.responses_to(int(req.inbound_id))):
        return True
    owner = bool(manager._is_owner_request(req)) if hasattr(manager, "_is_owner_request") else False
    if answered and owner:
        return any(_meta(row).get("_role") != "ack" and not _meta(row).get("_dm_floor") for row in _rows(
            manager, _targets(manager, str(req.chat_id), True), answered))
    if not owner and any(r.get("role") not in ("ack", "floor") for r in _written(
            manager, _targets(manager, str(req.chat_id), False) | {_record_of(manager, req)},
            float(req.created_at or 0) - 1)):
        return True
    for row in _rows(manager, _targets(manager, str(req.chat_id), owner), float(req.created_at or 0) - 1):
        meta = _meta(row)
        if meta.get("_role") == "ack" or meta.get("_dm_floor"):
            continue                    # an acknowledgement, or the floor's own "taken in": the end is not told
        if not owner:
            return True
        if any(str(meta.get(k) or "") == str(req.id) for k in _REQUEST_KEYS) or str(
                meta.get("update_key") or "").endswith(f":{req.id}"):
            return True
    return False


def _record_of(manager: Any, req: Any) -> str:
    """The record a request's sender's messages are written in."""
    try:
        return str(manager.get(str(req.chat_id)).record_id)
    except Exception:  # noqa: BLE001
        return str(req.chat_id)


def _held_for_owner(store: Any, req: Any) -> bool:
    """Its answer to the sender is held for the owner's yes (manager.hold_message) and still waits."""
    try:
        for r in store.recent_requests(limit=60):
            held = (r.status or {}).get("held_message") or {}
            if r.state == "pending" and int(held.get("for_request") or 0) == int(req.id):
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _carried(store: Any, session: Any) -> Optional[Any]:
    """A request still running that answers this message: made from it, or one it was handed to as an addition
    (a steer, a burst fragment, a message merged before the run began). Its end is told (after_request)."""
    inbound = int(getattr(session, "inbound_id", 0) or 0)
    if not inbound:
        return None
    try:
        ids = set(store.runs_of_message(inbound))
        for r in store.recent_requests(limit=40):
            if r.state in ("approved", "running", "queued") and (int(r.inbound_id or 0) == inbound or r.id in ids):
                return r
    except Exception:  # noqa: BLE001
        pass
    return None


def _live_for(store: Any, session: Any, arrived: float = 0.0) -> Optional[Any]:
    """A request still open that this message is now behind: made from it, open in this chat (a message deduped
    onto it, or one that arrived while it waits or runs), or one this message moved on (the owner's yes on a card,
    typed in his chat: the work it starts tells its own end)."""
    inbound = int(getattr(session, "inbound_id", 0) or 0)
    chats = {str(session.chat_id), str(getattr(session, "record_id", "") or "")}
    try:
        owner = bool(session.is_approver())
        for r in store.recent_requests(limit=40):
            if owner and arrived and float(r.updated_at or 0) >= arrived:
                return r
            if r.state not in LIVE or (r.status or {}).get("held_message"):
                continue
            if (inbound and int(r.inbound_id or 0) == inbound) or r.chat_id in chats:
                return r
    except Exception:  # noqa: BLE001
        pass
    return None


# ---- saying it ---------------------------------------------------------------------------------------------

def _route(manager: Any, chat_id: str) -> Optional[Dict[str, Any]]:
    try:
        return manager.store.thread_route(chat_id)
    except Exception:  # noqa: BLE001
        return None


async def _say(manager: Any, chat_id: str, mode: str, meta: Dict[str, Any], text: str, *, record_id: str,
               inbound_id: Optional[int]) -> None:
    meta = {**(meta or {}), "_prepared_exact": True, "_dm_floor": True}
    meta.pop("telegram_buttons", None)
    await manager.send(chat_id, text, mode, meta, record=False, kind="reply", hold_exempt=True)
    manager.store.add_message(record_id or chat_id, "outbound", text, mode, reply_to=inbound_id, role="floor")


def fresh_task(coro: Any) -> "asyncio.Task":
    """A task outside any run's context: the floor's line is code's own, never a run's send held for a yes."""
    return asyncio.get_running_loop().create_task(coro, context=contextvars.Context())


async def after_inbound(manager: Any, session: Any, body: str, arrived: float) -> str:
    """The end of an inbound turn. Returns what the floor did ("" when it said nothing). Never raises."""
    try:
        why = session_exempt(session, body)
        if why:
            return ""
        if said_since_arrival(manager, session, arrived):
            return ""
        if _carried(manager.store, session) is not None:
            return ""                   # a run under way answers it, and that run's end is told (after_request)
        if _answer_owed(session):
            return "owed"               # his answer to a card: the work it started answers it (after_answer)
        held = _held_call_approved(manager.store, session, arrived)
        if held is not None:
            if int(held.id) in _carrying or held.state not in ENDED:
                # His message approved a held call that is still being carried out: its outcome is the answer, said
                # when it ends (after_held_call). No "I'll come back to you" with nothing behind it.
                _owed[int(held.id)] = {"chat": str(session.chat_id), "mode": str(session.mode),
                                       "meta": dict(session.reply_meta or {}), "record": str(session.record_id),
                                       "inbound": getattr(session, "inbound_id", None), "since": float(arrived)}
                logger.info("[dm] %s: the held call #%s his message approved answers it when it ends",
                            session.chat_id, held.id)
                return "owed"
            text = _held_outcome_line(held)
            logger.warning("[dm] %s: nothing was said; the floor answered (#%s %s)", session.chat_id, held.id,
                           held.state)
            await _say(manager, str(session.chat_id), str(session.mode), dict(session.reply_meta or {}), text,
                       record_id=str(session.record_id), inbound_id=getattr(session, "inbound_id", None))
            return "outcome"
        live = _live_for(manager.store, session, arrived)
        from . import wording
        kind = "taken" if live is not None else "nothing"
        text = wording.dm_floor_line(kind)
        if kind == "nothing" and session.is_approver():
            text = getattr(session, "NO_OUTCOME_LINE", "") or text
        logger.warning("[dm] %s: nothing was said; the floor answered (%s)", session.chat_id, kind)
        await _say(manager, str(session.chat_id), str(session.mode), dict(session.reply_meta or {}), text,
                   record_id=str(session.record_id), inbound_id=getattr(session, "inbound_id", None))
        return kind
    except Exception:  # noqa: BLE001 - the floor never breaks a turn
        logger.exception("[dm] the floor under an inbound message failed")
        return ""


def _held_call_approved(store: Any, session: Any, arrived: float) -> Optional[Any]:
    """The held call this turn of the owner's approved (his typed yes on its card: its approval is on the request's
    record from this turn on, ignoretask.note_approval), or None."""
    try:
        if not session.is_approver():
            return None
        from . import ignoretask
        for r in store.recent_requests(limit=40):
            status = r.status or {}
            approval = status.get(ignoretask.APPROVAL) or {}
            held = (status.get("confirm") or {}).get("tool") or (approval.get("carried_out") or {}).get("tool")
            # A typed yes has no answer event of its own (a press does: it is answered on its card).
            if held and not approval.get("event") and float(approval.get("at") or 0) >= float(arrived) - 1:
                return r
    except Exception:  # noqa: BLE001
        pass
    return None


def _held_outcome_line(req: Any) -> str:
    """The outcome of a held call, in one line: what its result says (its tool's own words), else the floor's line."""
    from . import ownertext, wording
    status = req.status or {}
    if req.state == "done":
        said = ownertext.one_line(str(status.get("summary") or ""), 300).strip()
        return said if said else wording.dm_floor_line("done")
    text = wording.dm_floor_line(_ended_kind(req))
    if req.state == "failed":
        try:
            from . import failedwrite, ignoretask
            why = failedwrite.reason(status.get(failedwrite.CALL) or status.get("confirm") or
                                     {"tool": (status.get(ignoretask.APPROVAL) or {}).get("carried_out", {}).get("tool")},
                                     status)
        except Exception:  # noqa: BLE001
            why = ""
        if why:
            text = f"{text.rstrip('.')}: {why}."
    return text


def _said_to_owner_since(manager: Any, chat_id: str, record_id: str, since: float) -> bool:
    """Something other than an acknowledgement or the floor's own line went to him since `since`."""
    for row in _rows(manager, _targets(manager, chat_id, True), since):
        meta = _meta(row)
        if meta.get("_role") == "ack" or meta.get("_dm_floor"):
            continue
        return True
    return any(r.get("role") not in ("ack", "floor") for r in _written(
        manager, _targets(manager, chat_id, True) | {record_id}, since))


def carrying(rid: int) -> None:
    """A held call is being carried out from now (manager.perform_confirmed's start)."""
    _carrying.add(int(rid))


def answer_carried(session: Any, rid: int) -> None:
    """His message in this turn answers request `rid`'s open card and starts its work (his words after Edit,
    gate/editanswer.py): the turn's answer is that work's outcome, said when it ends (after_answer), never a holding
    line now."""
    try:
        _carrying.add(int(rid))
        _owed[int(rid)] = {"chat": str(session.chat_id), "mode": str(getattr(session, "mode", "") or ""),
                           "meta": dict(getattr(session, "reply_meta", None) or {}),
                           "record": str(getattr(session, "record_id", "") or ""),
                           "inbound": getattr(session, "inbound_id", None), "since": time.time() - 1.0}
        logger.info("[dm] %s: the work his answer to #%s started answers it when it ends", session.chat_id, rid)
    except Exception:  # noqa: BLE001 - the floor then speaks as before
        logger.debug("[dm] an answer's outcome could not be owed", exc_info=True)


def owe_later(session: Any, key: str) -> None:
    """His message in this turn is answered by a line that follows on its own (his words on a session's proof: the
    one line when they reach the session, or after a short wait that they have not yet; gate/reviewsend.py), so the
    floor says nothing now. `settle_later(key)` forgets it once that line is decided."""
    try:
        _owed[str(key)] = {"chat": str(session.chat_id), "mode": str(getattr(session, "mode", "") or ""),
                           "meta": dict(getattr(session, "reply_meta", None) or {}),
                           "record": str(getattr(session, "record_id", "") or ""),
                           "inbound": getattr(session, "inbound_id", None), "since": time.time() - 1.0}
    except Exception:  # noqa: BLE001 - the floor then speaks as before
        logger.debug("[dm] a later line could not be owed", exc_info=True)


def settle_later(key: str) -> None:
    _owed.pop(str(key), None)


def _answer_owed(session: Any) -> bool:
    """This turn's message is owed the outcome of the work it started (answer_carried)."""
    inbound = getattr(session, "inbound_id", None)
    return bool(inbound) and any(e.get("inbound") == inbound for e in list(_owed.values()))


async def after_answer(manager: Any, rid: int) -> str:
    """The work his answer to a card started is over (gate/editanswer.py after_run). When nothing was said to him
    since his message, its outcome is said now, once, where he wrote. Returns what the floor did ("" when it said
    nothing). Never raises."""
    _carrying.discard(int(rid))
    try:
        entry = _owed.pop(int(rid), None)
        if entry is None:
            return ""
        req = manager.store.get_request(int(rid))
        if req is None or _said_to_owner_since(manager, entry["chat"], entry["record"], entry["since"]):
            return ""
        _answered.add(int(rid))
        from . import wording
        text = _held_outcome_line(req) if req.state in ENDED else wording.dm_floor_line("taken")
        logger.warning("[dm] %s: nothing was said; the floor answered (#%s %s)", entry["chat"], rid, req.state)
        await _say(manager, entry["chat"], entry["mode"], entry["meta"], text, record_id=entry["record"],
                   inbound_id=entry["inbound"])
        return req.state
    except Exception:  # noqa: BLE001
        logger.exception("[dm] the floor under the answer to #%s failed", rid)
        return ""


async def after_held_call(manager: Any, rid: int) -> str:
    """A held call his message approved was carried out (manager.perform_confirmed's end). When nothing was said to him
    since that message (an outcome shown only by editing a card he may not be looking at), its outcome is said now,
    once, where he wrote. Returns what the floor did ("" when it said nothing). Never raises."""
    _carrying.discard(int(rid))
    try:
        entry = _owed.pop(int(rid), None)
        if entry is None:
            return ""
        req = manager.store.get_request(int(rid))
        if req is None:
            return ""
        if req.state not in ENDED:
            # Approved and waiting on another card of the same job (manager.family_moved): carried out later, and
            # its end is still owed.
            _owed[int(rid)] = entry
            return ""
        if _said_to_owner_since(manager, entry["chat"], entry["record"], entry["since"]):
            return ""
        _answered.add(int(rid))
        text = _held_outcome_line(req)
        logger.warning("[dm] %s: nothing was said; the floor answered (#%s %s)", entry["chat"], rid, req.state)
        await _say(manager, entry["chat"], entry["mode"], entry["meta"], text, record_id=entry["record"],
                   inbound_id=entry["inbound"])
        return req.state
    except Exception:  # noqa: BLE001
        logger.exception("[dm] the floor under held call #%s failed", rid)
        return ""


def answered_question(rid: int) -> None:
    """He answered this request's question and its run goes on: what was said to him before that (the question itself)
    is not its end, so a run that then ends with nothing to say is still told."""
    _since[int(rid)] = time.time()


def told(rid: int) -> None:
    """A request whose end is being told right now by another line (a stop's own): the floor adds nothing."""
    _answered.add(int(rid))


def _ended_kind(req: Any) -> str:
    status = req.status or {}
    if req.state == "rejected":
        return "stopped" if status.get("cancelled") else "declined"
    if req.state == "cancelled":
        return "stopped"
    if req.state == "expired":
        return "expired"
    if req.state == "failed":
        return "failed"
    return "done"


async def after_request(manager: Any, rid: int, *, session: Any = None) -> str:
    """A request ended. Returns what the floor did ("" when it said nothing). Never raises."""
    try:
        req = manager.store.get_request(int(rid))
        if req is None or req.state not in ENDED or int(rid) in _answered:
            return ""
        if request_exempt(manager, req):
            return ""
        if said_for_request(manager, req):
            return ""
        from . import wording
        kind = "taken" if _held_for_owner(manager.store, req) else _ended_kind(req)
        text = wording.dm_floor_line(kind)
        if kind == "failed":
            try:
                why = wording.failure_in_words(req.status or {})
                if why:
                    text = f"{text.rstrip('.')} ({why})."
            except Exception:  # noqa: BLE001
                pass
        _answered.add(int(rid))
        route = _route(manager, str(req.chat_id)) or {}
        meta = dict(getattr(session, "reply_meta", None) or route.get("meta") or {})
        mode = str(req.mode or route.get("mode") or "")
        logger.warning("[dm] %s: nothing was said; the floor answered (#%s %s)", req.chat_id, req.id, kind)
        record_id = str(getattr(session, "record_id", "") or "") or (
            "owner" if manager._is_owner_request(req) else str(req.chat_id))
        await _say(manager, str(req.chat_id), mode, meta, text, record_id=record_id, inbound_id=req.inbound_id)
        return kind
    except Exception:  # noqa: BLE001
        logger.exception("[dm] the floor under request #%s failed", rid)
        return ""


# ---- every other end of a request ----------------------------------------------------------------------------

def attach(manager: Any) -> None:
    """Hear every request that moves to an ended state outside a run of this manager (an owner's no, a stop
    while it waited, an expiry), and check it a moment later."""
    manager.store._dm_floor_manager = weakref.ref(manager)
    from .store import Store
    if _on_change not in Store.CHANGE_LISTENERS:
        Store.CHANGE_LISTENERS.append(_on_change)


def _on_change(store: Any, kind: str, key: Any) -> None:
    if kind != "request":
        return
    ref = getattr(store, "_dm_floor_manager", None)
    manager = ref() if ref is not None else None
    if manager is None:
        return
    try:
        rid = int(key)
        if rid in _owed:
            return                      # a held call his message approved: its end is checked by after_held_call
        req = store.get_request(rid)
        if req is None or req.state not in ENDED or rid in _answered or manager.run_in_flight(rid):
            return                      # a run's own end is checked when the run is over (execute)
        loop = asyncio.get_running_loop()
    except Exception:  # noqa: BLE001 - not in a loop, or unreadable: nothing to do here
        return
    fresh_task(_later(manager, rid))


async def _later(manager: Any, rid: int) -> None:
    await asyncio.sleep(LATER_S)
    await after_request(manager, rid)


def reset() -> None:
    """Forget which requests were answered and which held calls are owed an answer (tests)."""
    _answered.clear()
    _since.clear()
    _owed.clear()
    _carrying.clear()

