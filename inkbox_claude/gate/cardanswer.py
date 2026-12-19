"""An answer to a request's card is an inbox event: the press is transport, the inbox's Decide step carries it out.

The owner, 2026-12-16 and 2026-12-18, on how his approval of a held write is to be carried out: Approve is "a whole
other event" into the inbox "with the approved flag", and the decider "passes it straight into the run to act"; a
comment is "a new event that comes in with the comment and goes through the circuit again"; and "everything needs
to go through that lra loop": event with origin -> inbox -> Decide -> run -> Outbox -> follow-ups, with "all the meta
data" coming along exactly, and "no model is required" where the answer is known. Jobs, hooks and button handlers
are transport only.

The loop, step by step, and the primitive each step sits on:

* Transport (the press handlers: askcard._tap and the console's card buttons, and the Edit text after Edit). They
  check the press (his account, his own chat, the newest card, still showing what it showed), record it where it is
  recorded (the press of Send in send_presses, the tapped option on the request), and call `press`, which writes one
  inbox event of kind KIND and waits for its outcome to show on the card. They never carry anything out.
* Inbox (gate/inbox.py). `press` writes the event to the durable inbox and wakes its worker at once (the inbox is
  woken, never polled). Every answer to one request has a lane of its own (`lane`, also the event's chat: the chat
  he pressed in is in its origin), so it never waits behind a run of his conversation, two answers to one request
  are taken one at a time, and an answer cut off by a restart is always taken again (its Decide step carries it out
  once).
* Decide (`on_event`, this file). Code only: no model is asked anything. The answer is known, so the Decide step
  checks the event against the request (the call is still the one he pressed for, the answer is not late, it was
  not already carried out) and hands it to exactly one executor.
* Runs and Permissions (manager.decide_request, manager.perform_confirmed, and the deciders they hand to). Approve
  runs exactly the held call (perform_confirmed; an email only on his unused press of Send for that exact call,
  sendpress.guard); Skip closes the request and carries nothing out; Always remembers the rule (alwaysrules.add)
  and then approves; Draft saves the held email to his drafts (referent.make_draft); an Edit text or an answer
  goes through the circuit again (decide_request "edit" / "answer"), which revises the request and lays out a new
  card.
* Outbox. What follows is said and shown as it was: the card's settled line (manager.card_outcome, askcard.settle),
  the result of the work, the notices.
* Follow-ups. Whatever the carried-out work arms (reminders, the family of a several-write job, a goal's next step)
  comes back into the inbox as events of their own.

The event (meta[FIELD]), as fields, never as rebuilt prose:

* origin: surface ("telegram card", "console", ...), chat, the card's message, who pressed, the press id and when;
  required, written with the event and never attached later;
* request_id, option (the write's name as writekinds names it, "skip", "draft", "always", "edit", "answer"),
  choice (the card's decision word: yes, no, always, draft, edit, answer, or "o<n>" for an offer or an answer);
* call: for a request that holds a call, its tool and fingerprint (sendpress.fingerprint: tool plus canonical
  arguments), taken when he pressed;
* text: for an edit or an answer, his words.

Exactly once. The event's key is the press itself (Telegram's id for the tap; a fresh key for each console click and
each Edit text), so the same press delivered twice is one event. Before an answer is handed on, the event notes it
(HANDED, kept on the event); the executors claim the request (pending -> approved -> running) before touching the
outside world. Processing an event again (a retry, a restart between the event and the end of the call) finds the
note: a request still pending was never decided and is decided now; an approved held call whose run never started
(the restart fell between the claim and the run) is started now, under the same claim; anything else was carried
out already and nothing more is done. A second press makes a second event, which finds the request answered and
says so, as before. An event whose call does not match the request's held call any more is refused, and he is told.

Late. An answer found unprocessed after a restart follows the rule for held work that waited: limithold.ALONE_SECONDS
(held longer than this, even his own request waits for his tap). Older than that, nothing is carried out on its
own: he is told, and the card is laid out again for a fresh press. A Skip is still taken (nothing goes out).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Dict, Optional

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

logger = logging.getLogger(__name__)

KIND = "answer"                 # the inbox kind of an answer to a request's card
SOURCE = "card answer"          # the inbox source column of every answer event (its key is the press)
FIELD = "answer"                # where the event's fields sit in its payload
HANDED = "answer_handed"        # kept on the event once its answer was handed on (gate/store.note_inbox_decision)
LANE_PREFIX = "answer:"
WAIT_S = 25.0                   # how long a press handler waits to show the outcome on the card
SURFACES = ("telegram card", "console")

CHANGED = "That changed after your press. Nothing was done."
LATE = "Your answer came back after a restart, too late to carry out on its own. Nothing was done."
NOT_REMEMBERED = "This one is asked every time. Nothing was remembered."

# Outcomes waited for by the press that wrote them, by the event's key. In-process only: after a restart nobody
# waits, and the outcome is shown by what the executors themselves say (the card's settled line, a notice).
_WAITERS: Dict[str, "asyncio.Future"] = {}
# The conversation an Edit text was written in, by the event's key, while its press waits (in-process only, like the
# waiters): his reply about it goes there. After a restart it is found again from the chat in the event's origin.
_SESSIONS: Dict[str, Any] = {}


# -- the event ---------------------------------------------------------------------------------------------------

def lane(rid: Any) -> str:
    """The inbox lane of every answer to one request."""
    return f"{LANE_PREFIX}{int(rid)}"


def lane_of(meta: Dict[str, Any]) -> str:
    return lane(((meta or {}).get(FIELD) or {}).get("request_id") or 0)


def call_of(req: Any) -> Dict[str, str]:
    """The call the card shows (its held call, else the run's paused call), fingerprinted the way sendpress does."""
    from . import sendpress
    held = sendpress.held_call(req)
    if not held:
        return {}
    return {"tool": held[0], "fingerprint": sendpress.fingerprint(held[0], held[1])}


def fields(req: Any, *, choice: str, option: str, origin: Dict[str, Any], text: str = "",
           **extra: Any) -> Dict[str, Any]:
    """The event's fields. The origin is required: its surface and who pressed."""
    origin = dict(origin or {})
    if not str(origin.get("surface") or "").strip() or not str(origin.get("by") or "").strip():
        raise ValueError("an answer event needs its origin: the surface and who pressed")
    origin.setdefault("pressed_at", time.time())
    out = {"request_id": int(req.id), "choice": str(choice), "option": str(option or choice),
           "origin": origin, "call": call_of(req)}
    if text:
        out["text"] = str(text)
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


def _key(ev: Dict[str, Any]) -> str:
    origin = ev.get("origin") or {}
    press = str(origin.get("press_id") or "").strip() or f"{time.time_ns()}"
    return f"{origin.get('surface')}:{press}"


def _turn() -> Optional[Dict[str, Any]]:
    """Whose turn the press came in (ownerroute): carried on the event so the Decide step answers where he is."""
    try:
        from . import ownerroute
        turn = ownerroute.OWNER_TURN.get()
        return {"mode": str(turn.get("mode") or ""), "wrote": bool(turn.get("wrote"))} if turn else None
    except Exception:  # noqa: BLE001
        return None


def _inbox(manager: Any) -> Any:
    """The running inbox, when the loop has one that takes answers (as manager.queue_goal_event finds it)."""
    try:
        from . import settings
        if not settings.get("GATE_INBOX"):
            return None
    except Exception:  # noqa: BLE001
        return None
    gateway = getattr(manager, "gateway", None)
    if gateway is None:
        return None
    try:
        ensure = getattr(gateway, "_ensure_inbox", None)
        inbox = ensure() if callable(ensure) else getattr(gateway, "inbox", None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[answer] the inbox is unavailable (%s); the answer is taken where it was written", exc)
        return None
    return inbox if inbox is not None and getattr(inbox, "answer_handler", None) is not None else None


# -- transport: the press -----------------------------------------------------------------------------------------

async def press(manager: Any, ev: Dict[str, Any], *, session: Any = None) -> Dict[str, Any]:
    """Write one answer event to the durable inbox, wake it, and wait for its outcome (what the card then shows).
    {"duplicate": True} when this very press was already written. Carries nothing out itself."""
    origin = dict(ev.get("origin") or {})
    origin["press_id"] = _press_id(manager, str(origin.get("surface") or ""),
                                   str(origin.get("press_id") or "").strip() or f"{time.time_ns()}", ev["request_id"])
    ev = {**ev, "origin": origin, "turn": _turn()}
    key = _key(ev)
    if session is not None:
        _SESSIONS[key] = session
    chat = str(origin.get("chat") or "")
    meta = {FIELD: ev, "origin": {"kind": KIND, **origin}}
    body = str(ev.get("text") or "")
    waiter = asyncio.get_running_loop().create_future()
    _WAITERS[key] = waiter
    try:
        inbox = _inbox(manager)
        if inbox is not None:
            if inbox.submit(lane(ev["request_id"]), SOURCE, key, KIND, body, meta, kind=KIND) == "duplicate":
                return _again_pressed(manager, ev)
            try:
                return await asyncio.wait_for(asyncio.shield(waiter), WAIT_S)
            except asyncio.TimeoutError:
                logger.warning("[answer] #%s the answer is still being carried out; the card shows it when it is done",
                               ev["request_id"])
                return {"queued": True}
        return await _here(manager, chat, key, body, meta)
    finally:
        _WAITERS.pop(key, None)
        _SESSIONS.pop(key, None)


def _press_id(manager: Any, surface: str, press_id: str, rid: Any) -> str:
    """The press's own id, made distinct when an event with it was already taken and left the request open (the
    same button pressed again after it carried nothing out, as a Draft that failed): that is a new answer. The same
    press while its event is still waiting, or once it settled the request, stays one event."""
    finder = getattr(getattr(manager, "store", None), "inbox_event_by_key", None)
    if not callable(finder):
        return press_id
    candidate, n = press_id, 1
    while True:
        try:
            prior = finder(SOURCE, f"{surface}:{candidate}")
        except Exception:  # noqa: BLE001
            return candidate
        if not prior or prior.get("status") not in ("done", "failed"):
            return candidate
        req = manager.store.get_request(int(rid))
        if req is None or req.state != "pending":
            return candidate
        n += 1
        candidate = f"{press_id}#{n}"


def _again_pressed(manager: Any, ev: Dict[str, Any]) -> Dict[str, Any]:
    """The same press delivered again: one event already holds it, so nothing more is carried out. Once that one is
    decided, the press is answered with what became of the request, as a second press is."""
    req = manager.store.get_request(int(ev["request_id"]))
    if req is not None and req.state != "pending":
        return {"ok": False, "state": req.state, "line": "", "error": manager.already_text(req), "duplicate": True}
    return {"duplicate": True}


async def _here(manager: Any, chat: str, key: str, body: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    """No inbox worker to hand it to (the inbox is off, or a store with no inbox): the same event is written and
    the same Decide step takes it now, as the inbox's worker would."""
    store = manager.store
    ev = meta[FIELD]
    if not hasattr(store, "insert_inbox_event"):
        logger.warning("[answer] #%s no inbox in this store; the answer is decided as written", ev["request_id"])
        return await take(manager, {"id": 0, "kind": KIND, "source": SOURCE, "source_event_id": key,
                                      "chat_id": chat, "created_at": time.time(), "meta_json": json.dumps(meta)})
    event_id = store.insert_inbox_event(lane(ev["request_id"]), SOURCE, key, KIND, body, meta, kind=KIND,
                                        lane=lane(ev["request_id"]))
    if event_id is None or not store.claim_inbox_event(event_id):
        return _again_pressed(manager, ev)
    event = store.inbox_event(event_id) or {"id": event_id, "kind": KIND, "source": SOURCE, "source_event_id": key,
                                            "chat_id": chat, "created_at": time.time(), "meta_json": json.dumps(meta)}
    try:
        out = await take(manager, event)
    except Exception as exc:
        store.finish_inbox_event(event_id, "failed", str(exc))
        raise
    store.finish_inbox_event(event_id, "done")
    return out


# -- Decide: code only --------------------------------------------------------------------------------------------

async def on_event(manager: Any, event: Dict[str, Any]) -> None:
    """The inbox reached an answer event (kind KIND): its Decide step; its outcome goes to the press waiting for it."""
    await take(manager, event)


async def take(manager: Any, event: Dict[str, Any]) -> Dict[str, Any]:
    """The Decide step of one answer event; its outcome to the press waiting for it, or, with none, to him."""
    key = str(event.get("source_event_id") or "")
    try:
        out = await _step(manager, event)
    except Exception as exc:
        waiter = _WAITERS.get(key)
        if waiter is not None and not waiter.done():
            waiter.set_result({"ok": False, "state": "", "error": "That could not be done just now."})
        raise
    waiter = _WAITERS.get(key)
    if waiter is not None and not waiter.done():
        waiter.set_result(out)
    elif out.get("tell"):
        # Nobody waits for it (a restart came between the press and now): what it says goes to him.
        try:
            await manager.send_to_approver(str(out["tell"]))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[answer] what an answer found could not be sent (%s)", type(exc).__name__)
    return out


def _meta(event: Dict[str, Any]) -> Dict[str, Any]:
    try:
        meta = json.loads(event.get("meta_json") or "{}")
    except (TypeError, ValueError):
        meta = {}
    return meta if isinstance(meta, dict) else {}


def _live(manager: Any) -> set:
    live = getattr(manager, "_answers_live", None)
    if live is None:
        live = set()
        try:
            manager._answers_live = live
        except Exception:  # noqa: BLE001
            pass
    return live


async def _step(manager: Any, event: Dict[str, Any]) -> Dict[str, Any]:
    from . import ownerroute
    meta = _meta(event)
    ev = meta.get(FIELD) or {}
    rid = int(ev.get("request_id") or 0)
    req = manager.store.get_request(rid) if rid else None
    if req is None:
        return {"ok": False, "state": "", "line": "", "error": "This ask no longer exists."}
    turn = ev.get("turn") or None
    token = ownerroute.begin_turn(turn.get("mode") if turn else None)
    try:
        if turn and turn.get("wrote"):
            ownerroute.mark_wrote()
        if meta.get(HANDED):
            again = await _again(manager, req, ev, event)
            if again is not None:
                return again
        return await _first(manager, req, ev, event)
    finally:
        ownerroute.end_turn(token)


def _late_for(event: Dict[str, Any]) -> bool:
    from . import limithold
    return time.time() - float(event.get("created_at") or time.time()) > limithold.ALONE_SECONDS


async def _first(manager: Any, req: Any, ev: Dict[str, Any], event: Dict[str, Any]) -> Dict[str, Any]:
    """An answer not handed on yet: checked against the request, noted on the event, handed to its executor."""
    rid = int(req.id)
    if _late_for(event) and ev.get("choice") != "no":
        return await _late(manager, req)
    shown = ev.get("call") or {}
    if shown.get("fingerprint") and call_of(req).get("fingerprint") != shown["fingerprint"]:
        logger.warning("[answer] #%s refused: the call changed after the press", rid)
        return {"ok": False, "state": req.state, "line": "", "error": CHANGED, "tell": CHANGED, "changed": True}
    if event.get("id"):
        manager.store.note_inbox_decision([int(event["id"])], HANDED, {"at": time.time(), "state": req.state})
    _live(manager).add(rid)
    return await _carry(manager, req, ev, str(event.get("source_event_id") or ""))


async def _again(manager: Any, req: Any, ev: Dict[str, Any], event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """This event's answer was handed on before (a restart, a retry). Carried out once: only what never started is
    started now. None: the request was never decided (cut off before its claim), so it is decided now."""
    rid = int(req.id)
    live = rid in _live(manager)
    if req.state == "pending" and not live:
        return None
    confirm = (req.status or {}).get("confirm") or {}
    if (req.state == "approved" and confirm.get("tool") and not live and ev.get("choice") in ("yes", "always")
            and not _owns_recovery(confirm)):
        # Claimed (pending -> approved), then cut off before its run began: started now, under the same claim.
        if _late_for(event):
            manager.store.set_state(rid, "pending")
            return await _late(manager, manager.store.get_request(rid) or req)
        if not manager.store.begin_prepared_call(rid):
            return {"ok": False, "state": req.state, "line": "", "error": manager.already_text(req)}
        _live(manager).add(rid)
        logger.info("[answer] #%s its approved call never started (a restart); starting it once", rid)
        _spawn(manager, manager.perform_confirmed(manager.store.get_request(rid) or req), rid)
        return {"ok": True, "state": "running", "line": "", "error": "", "resumed": True}
    return {"ok": False, "state": req.state, "line": "", "error": manager.already_text(req), "replayed": True}


def _owns_recovery(confirm: Dict[str, Any]) -> bool:
    """Held calls whose approved-but-not-started state the restart recovery itself carries on
    (manager.recover_interrupted: a prepared write, an agent)."""
    return bool(confirm.get("prepared")) or confirm.get("tool") == "mcp__host__start_agent"


async def _late(manager: Any, req: Any) -> Dict[str, Any]:
    """The rule for held work that waited (limithold.ALONE_SECONDS): nothing is carried out on its own; the card is
    laid out again for a fresh press, and he is told."""
    from . import limithold
    logger.warning("[answer] #%s an answer older than %ss is not carried out on its own", req.id,
                   limithold.ALONE_SECONDS)
    if req.state == "pending":
        try:
            from . import askcard
            await askcard.rerender(manager, int(req.id))
        except Exception as exc:  # noqa: BLE001 - he is told either way
            logger.warning("[answer] #%s the card could not be laid out again: %s", req.id, type(exc).__name__)
    return {"ok": False, "state": req.state, "line": "", "error": LATE, "tell": LATE, "late": True}


def _spawn(manager: Any, coro: Any, rid: int) -> None:
    tasks = getattr(manager, "_answer_tasks", None)
    if tasks is None:
        tasks = set()
        try:
            manager._answer_tasks = tasks
        except Exception:  # noqa: BLE001
            pass
    task = asyncio.create_task(coro, name=f"answer-run-{rid}")
    tasks.add(task)
    task.add_done_callback(tasks.discard)


# -- the executors, one per answer --------------------------------------------------------------------------------

async def _carry(manager: Any, req: Any, ev: Dict[str, Any], key: str = "") -> Dict[str, Any]:
    """Hand the answer to exactly one executor, by what it is. No model is asked."""
    choice = str(ev.get("choice") or "")
    origin = ev.get("origin") or {}
    surface = str(origin.get("surface") or "")
    by = str(origin.get("by") or _OWNER_FIRST)
    text = str(ev.get("text") or "")
    rid = int(req.id)
    if choice == "draft":
        return await _draft(manager, req)
    if choice == "edit":
        if surface == "telegram card" and ev.get("typed"):
            return await _edit_text(manager, req, text, _SESSIONS.get(key), str(origin.get("chat") or ""))
        return await manager.decide_request(rid, "edit", actor=by, source=surface, note=text)
    if choice == "answer":
        from . import goals
        if req.state == goals.ASKED_STATE:
            return await goals.decide(manager, req, text)
        return await manager.decide_request(rid, "answer", actor=by, source=surface, note=text)
    if choice.startswith("o") and choice[1:].isdigit():
        return await _offer(manager, req, int(choice[1:]))
    if choice == "always":
        return await _always(manager, req, ev, surface, by)
    if surface == "telegram card" and ev.get("card") != "ready" and (req.status or {}).get("suggestion_id"):
        from . import suggestions, writekinds
        write = str(ev.get("option") or "") if choice == "yes" else ""
        return await suggestions.decide(manager, rid, choice, **({"write": write} if write in writekinds.SOFT +
                                                                 ("open_pr",) else {}))
    return await manager.decide_request(rid, choice, actor=by, source=surface, note=text)


async def _draft(manager: Any, req: Any) -> Dict[str, Any]:
    """Draft: the held email in his drafts as held, read back, the request settled as drafted (referent.make_draft).
    A draft that is not made gives the card back."""
    from . import referent
    rid = int(req.id)
    if req.state != "pending":
        return {"ok": False, "state": req.state, "line": "", "error": manager.already_text(req)}
    try:
        line = await referent.make_draft(manager, None, req)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[answer] #%s the draft failed: %s", rid, type(exc).__name__)
        line = "I couldn't make the draft."
        stuck = manager.store.get_request(rid)
        if stuck is not None and stuck.state == "drafting":
            # make_draft claimed the ask and then broke: the card is given back, never left unanswerable.
            manager.store.set_state(rid, "pending")
    fresh = manager.store.get_request(rid) or req
    ok = fresh.state == "drafted"
    return {"ok": ok, "state": fresh.state, "line": line, "error": "" if ok else line}


async def _edit_text(manager: Any, req: Any, text: str, session: Any, chat: str) -> Dict[str, Any]:
    """His words after Edit on a card: the card is revised with them (decide_request "edit") and the new card
    follows; a suggestion's task changes by them (suggestions.edit); asking for the email's draft makes the draft
    (referent), never an edit note that re-runs it."""
    from . import referent, schedprop
    if (req.status or {}).get("suggestion_id") and req.state == "suggested":
        from . import suggestions
        await suggestions.edit(manager, req.id, schedprop.strip_group_tag(text))
        return {"ok": True, "state": "suggested", "line": "", "error": ""}
    words = schedprop.strip_group_tag(text)
    if referent.intent(words) == "draft" and referent.is_email(req):
        if session is None:
            try:
                session = manager.get(chat) if chat else None
            except Exception:  # noqa: BLE001
                session = None
        await referent._act(manager, session, manager.store.get_request(req.id) or req, "draft", words)
        fresh = manager.store.get_request(req.id) or req
        return {"ok": fresh.state == "drafted", "state": fresh.state, "line": "", "error": ""}
    return await manager.decide_request(req.id, "edit", actor=_OWNER_FIRST, source="telegram card", note=text)


async def _offer(manager: Any, req: Any, idx: int) -> Dict[str, Any]:
    """Yes on one offer of a card that carries several: that offer runs as his own request (suggestions.decide)."""
    from . import askcard, suggestions
    offers = [b for b in ((req.status or {}).get("suggestion_bundle") or []) if isinstance(b, dict)]
    if idx >= len(offers):
        return {"ok": False, "state": req.state, "error": "This ask is no longer open."}
    sid = int(offers[idx].get("id") or 0)
    kinds = askcard.offer_actions({"task": "run", **offers[idx]})
    return await suggestions.decide(manager, sid, "yes", **({"write": kinds[0]} if kinds else {}))


async def _always(manager: Any, req: Any, ev: Dict[str, Any], surface: str, by: str) -> Dict[str, Any]:
    """Always allow: someone's access saved for them (ownaccess.always), or the held call's rule remembered
    (alwaysrules.add, with its own refusals), then the same yes."""
    from . import alwaysrules, askcard
    rid = int(req.id)
    if askcard._person_access(req):
        from . import ownaccess
        return await ownaccess.always(manager, rid, source=surface)
    held = (req.status or {}).get("confirm") or {}
    if surface == "console":
        if req.state != "pending":
            return {"ok": False, "state": req.state, "line": "", "error": manager.already_text(req)}
        offered = bool(held.get("tool")) and not (req.status or {}).get("suggestion_id") and alwaysrules.offer(
            str(held.get("tool")), held.get("args") or {}, req=req, manager=manager)
    else:
        offered = bool(held.get("tool"))
    remembered = alwaysrules.add(manager.store, str(held.get("tool") or ""), held.get("args") or {},
                                 by=f"card #{rid}", req=req, manager=manager) if offered else None
    if remembered is None:
        return {"ok": False, "state": req.state, "line": "", "error": NOT_REMEMBERED, "refused": True}
    if surface == "telegram card" and (req.status or {}).get("suggestion_id"):
        from . import suggestions, writekinds
        write = str(ev.get("option") or "")
        out = await suggestions.decide(manager, rid, "yes", **({"write": write} if write in writekinds.SOFT +
                                                               ("open_pr",) else {}))
    else:
        out = await manager.decide_request(rid, "yes", actor=by, source=surface)
    return {**out, "remembered": remembered}
