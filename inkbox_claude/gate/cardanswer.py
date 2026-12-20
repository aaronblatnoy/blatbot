"""An answer to a request's card is an inbox event: the press is transport, the inbox's Decide step carries it out.

The owner, 2026-12-16 and 2026-12-18, on how his approval of a held write is to be carried out: Approve is "a whole
other event" into the inbox "with the approved flag", and the decider "passes it straight into the run to act"; a
comment is "a new event that comes in with the comment and goes through the circuit again"; and "everything needs
to go through that lra loop": event with origin -> inbox -> Decide -> run -> Outbox -> follow-ups, with "all the meta
data" coming along exactly, and "no model is required" where the answer is known. Jobs, hooks and button handlers
are transport only.

The loop, step by step, and the primitive each step sits on:

* Transport (the press handlers: askcard._tap and the console's card buttons, the Edit text after Edit, the choice and
  code buttons on a held request (followbuttons), and the usage-limit card and notice (limithold)). They
  check the press (his account, his own chat, the newest card, still showing what it showed), record it where it is
  recorded (the press of Send in send_presses, the tapped option on the request), and call `press`, which writes one
  inbox event of kind KIND and waits for its outcome to show on the card. They never carry anything out.
* Inbox (gate/inbox.py). `press` writes the event to the durable inbox and wakes its worker at once (the inbox is
  woken, never polled). Every answer to one request has a lane of its own (`lane`, also the event's chat: the chat
  he pressed in is in its origin), so it never waits behind a run of his conversation, and two answers to one
  request are taken one at a time. An event a restart cut off is taken again (see Exactly once for what that
  carries out). Answer lanes are not taken until the restart recovery has run (gateway: open_answers after
  recover_interrupted), so an early press cannot race it.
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
* text: for an edit or an answer, his words;
* approved, ignored, directions: what he decided, in fields, chosen by code for the choice (gate/ignoretask.py):
  approved for a yes to the write, ignored for a no or a skip, and the fixed directions that follow from them (for a
  no: carry nothing out, update the task ledger and memory to say he asked to ignore the task). An event without
  both fields, or whose fields do not match its choice, is refused as malformed and nothing is carried out. A yes
  leaves the event that approved it on the request's record, next to what was carried out (ignoretask.APPROVAL).

Exactly once. The event's key is the press itself (Telegram's id for the tap; a fresh key for each console click and
each Edit text). One press id is always one event: the same press delivered again records nothing (no second press
of Send) and is answered from what became of the request; it is never carried out again, whatever its first event
ended in. Before an answer is handed on, the event notes it (HANDED, kept on the event); the executors claim the
request (pending -> approved -> running) before touching the outside world. Processing an event again (a retry, a
restart between the event and the end of the call) finds the note:

* the request is still pending: it was never decided, and is decided now;
* an approved held call whose run never started (the restart fell between the claim and the run), with no schedule:
  started now, once. A call whose carrying out claims the request itself (manager.call_claims_itself: a merge) is
  handed over unclaimed; any other is claimed here first. A prepared write and an agent run are left to the
  restart recovery, which carries them on itself (manager.recover_interrupted);
* anything else: nothing more is done. In particular an answer to a paused run's question, the approval of a
  paused send, a plain approve of a request with no held call, a request with a schedule, and the run of a request
  held for the usage limit, each cut off after the request was claimed but before its run started, stay as they
  were left ("approved", or for a schedule its own recovery), exactly as before this change.

A second press makes a second event, which finds the request answered and says so, as before. An event whose call
does not match the request's held call any more is refused, and he is told. An error inside the Decide step leaves
the event failed (never taken again, so nothing is carried out twice); he is told, and the lane goes on with the next
answer. A press whose outcome is not in within WAIT_S is answered "in progress"; the Decide step then settles the
card and publishes the request's state itself.

Late. An answer found unprocessed after a restart follows the rule for held work that waited: limithold.ALONE_SECONDS
(held longer than this, even his own request waits for his tap). Older than that, nothing is carried out on its
own: he is told, the card is laid out again for a fresh press, and every unused press of Send for the held call is
used up with it, so nothing recorded for that press can count later. A Skip or a Drop is still taken (nothing goes
out). The age is counted from when the event was written, not from the press: the chat service does not date a
press, and none is made up. So a press the chat service itself delivers late is carried out on delivery, as before
this change.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from types import SimpleNamespace
from typing import Any, Dict, Optional

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

logger = logging.getLogger(__name__)

KIND = "answer"                 # the inbox kind of an answer to a request's card
SOURCE = "card answer"          # the inbox source column of every answer event (its key is the press)
FIELD = "answer"                # where the event's fields sit in its payload
HANDED = "answer_handed"        # kept on the event once its answer was handed on (gate/store.note_inbox_decision)
LANE_PREFIX = "answer:"
WAIT_S = 25.0                   # how long a press handler waits to show the outcome on the card
SURFACES = ("telegram card", "telegram choice", "console")
# Buttons beyond a card's own options that carry out a held request's work, each its own answer: the usage-limit card's
# Run and Drop on one request (gate/limithold.py), the notice's Run now and Drop (no one request: NOTICE), an agent's
# run again on the main model (gate/agentmodel.py), a code change tried again (gate/codework.py), and Update and merge
# or Skip under an approved merge refused for a conflict (gate/failedwrite.py, codework.update_and_merge).
LIMIT_RUN, LIMIT_DROP = "limit_run", "limit_drop"
LIMIT_RELEASE, LIMIT_DROP_ALL = "limit_release", "limit_drop_all"
AGENT_MODEL, CODE_RETRY = "agent_model", "code_retry"
CODE_UPDATE, CODE_SKIP = "code_update", "code_skip"
CODE_PROOF = "code_proof"       # Capture proof on a merge card whose proof is missing (codework.capture_proof)
HELD_WORK = (LIMIT_RUN, LIMIT_DROP, AGENT_MODEL, CODE_RETRY, CODE_UPDATE, CODE_SKIP, CODE_PROOF)
NOTICE = 0                      # the request id of an answer that is about every held request, not one
NOTHING_GOES_OUT = ("no", LIMIT_DROP, LIMIT_DROP_ALL, CODE_SKIP)   # taken even when late: nothing goes out

CHANGED = "That changed after your press. Nothing was done."
LATE = "Your answer came back after a restart, too late to carry out on its own. Nothing was done."
FAILED = "That could not be done just now. Nothing more will be done for that press."
NOT_REMEMBERED = "This one is asked every time. Nothing was remembered."
MALFORMED = "That answer could not be read. Nothing was done."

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
    from . import ignoretask
    out = {"request_id": int(req.id), "choice": str(choice), "option": str(option or choice),
           "origin": origin, "call": call_of(req), **ignoretask.fields_for(choice)}
    if text:
        out["text"] = str(text)
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


def notice_fields(choice: str, *, origin: Dict[str, Any]) -> Dict[str, Any]:
    """The fields of an answer about every held request (the usage-limit notice's Run now / Drop)."""
    return fields(SimpleNamespace(id=NOTICE, status={}), choice=choice, option=choice, origin=origin)


def _key(ev: Dict[str, Any]) -> str:
    """The event's dedup key: the surface, the press's own id, and the request it answers (a press delivered again
    carries all three unchanged)."""
    origin = ev.get("origin") or {}
    press = str(origin.get("press_id") or "").strip() or f"{time.time_ns()}"
    return key_of(str(origin.get("surface") or ""), press, ev.get("request_id"))


def tap_press_id(t: Dict[str, Any]) -> str:
    """A chat tap's press id: the chat service's own id for the press with the button it was on (a press delivered
    again carries both unchanged)."""
    return f"{str(t.get('id') or '').strip()}/{str(t.get('data') or '').strip()}" if str(t.get("id") or "").strip() \
        else ""


def key_of(surface: str, press_id: Any, rid: Any) -> str:
    return f"{surface}:{str(press_id).strip()}:{int(rid or 0)}"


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
    One press id is always one event: the same press delivered again is answered from that event and never carried
    out again. {"queued": True} when the outcome is not in within WAIT_S (the Decide step then settles the card
    itself). Carries nothing out itself."""
    origin = dict(ev.get("origin") or {})
    origin["press_id"] = str(origin.get("press_id") or "").strip() or f"{time.time_ns()}"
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
            try:
                got = inbox.submit(lane(ev["request_id"]), SOURCE, key, KIND, body, meta, kind=KIND)
            except Exception as exc:  # noqa: BLE001 - the inbox could not take it: taken here, once, or not at all
                logger.warning("[answer] #%s the inbox could not take the answer (%s); taking it here",
                               ev["request_id"], type(exc).__name__)
                return await _after_failed_start(manager, chat, key, body, meta)
            if got == "duplicate":
                return _again_pressed(manager, ev)
            try:
                return await asyncio.wait_for(asyncio.shield(waiter), WAIT_S)
            except asyncio.TimeoutError:
                logger.warning("[answer] #%s the answer is still being carried out; its Decide step settles the card",
                               ev["request_id"])
                return {"queued": True, "ok": True, "in_progress": True, "state": "in progress", "error": ""}
        return await _here(manager, chat, key, body, meta)
    finally:
        _WAITERS.pop(key, None)
        _SESSIONS.pop(key, None)


def written(manager: Any, surface: str, press_id: Any, rid: Any) -> bool:
    """Whether this press already has its event (the chat service delivered the same press again): the handler
    then records nothing for it, not even a press of Send."""
    finder = getattr(getattr(manager, "store", None), "inbox_event_by_key", None)
    if not callable(finder) or not str(press_id or "").strip():
        return False
    try:
        return finder(SOURCE, key_of(surface, press_id, rid)) is not None
    except Exception:  # noqa: BLE001
        return False


async def _after_failed_start(manager: Any, chat: str, key: str, body: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    """The inbox's worker could not start. The event it wrote and marked failed is put back and taken here, once
    (its claim decides); an event never written is written and taken here; one still pending stays the inbox's."""
    store = manager.store
    ev = meta[FIELD]
    prior = store.inbox_event_by_key(SOURCE, key) if hasattr(store, "inbox_event_by_key") else None
    if prior is None:
        return await _here(manager, chat, key, body, meta)
    if prior.get("status") == "failed" and store.requeue_failed_inbox_event(SOURCE, key) is not None:
        return await _take_written(manager, int(prior["id"]), ev)
    return _again_pressed(manager, ev) if prior.get("status") in ("done", "running") else {
        "queued": True, "ok": True, "in_progress": True, "state": "in progress", "error": ""}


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
    if event_id is None:
        return _again_pressed(manager, ev)
    return await _take_written(manager, event_id, ev)


async def _take_written(manager: Any, event_id: int, ev: Dict[str, Any]) -> Dict[str, Any]:
    """Claim one written event and take it here, as the inbox's worker does: the claim makes it once."""
    store = manager.store
    if not store.claim_inbox_event(event_id):
        return _again_pressed(manager, ev)
    try:
        out = await take(manager, store.inbox_event(event_id))
    except Exception as exc:  # noqa: BLE001 - recorded failed, never taken again; he is answered
        store.finish_inbox_event(event_id, "failed", str(exc))
        return {"ok": False, "state": "", "line": "", "error": FAILED}
    store.finish_inbox_event(event_id, "done")
    return out


# -- Decide: code only --------------------------------------------------------------------------------------------

async def on_event(manager: Any, event: Dict[str, Any]) -> None:
    """The inbox reached an answer event (kind KIND): its Decide step; its outcome goes to the press waiting for it."""
    await take(manager, event)


async def take(manager: Any, event: Dict[str, Any]) -> Dict[str, Any]:
    """The Decide step of one answer event; its outcome to the press waiting for it. With nobody waiting (a restart,
    or a press that stopped waiting after WAIT_S), the Decide step shows the outcome itself: the card's settled line,
    what he has to be told, and the console's state."""
    key = str(event.get("source_event_id") or "")
    try:
        out = await _step(manager, event)
    except Exception:
        waiter = _WAITERS.get(key)
        if waiter is not None and not waiter.done():
            waiter.set_result({"ok": False, "state": "", "line": "", "error": FAILED})
        else:
            await _tell(manager, FAILED)
        raise
    waiter = _WAITERS.get(key)
    if waiter is not None and not waiter.done():
        waiter.set_result(out)
    else:
        await _unwaited(manager, event, out)
    ev = _meta(event).get(FIELD) or {}
    if str(ev.get("choice") or "") == "edit" and ev.get("request_id"):
        # His words after Edit: what they settled at once (a suggestion's new card, a draft) is their outcome now;
        # work they started tells its end when its run ends (gate/editanswer.py after_run).
        from . import editanswer
        await editanswer.after_run(manager, int(ev["request_id"]))
    return out


async def _tell(manager: Any, line: str) -> None:
    try:
        await manager.send_to_approver(str(line))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[answer] what an answer found could not be sent (%s)", type(exc).__name__)


async def _unwaited(manager: Any, event: Dict[str, Any], out: Dict[str, Any]) -> None:
    """Nobody waits for this outcome: the card shows it (unless what was carried out already settled it), he is told
    what he has to know, and the console hears the request's state."""
    ev = _meta(event).get(FIELD) or {}
    rid = int(ev.get("request_id") or 0)
    if out.get("tell"):
        await _tell(manager, out["tell"])
    req = manager.store.get_request(rid) if rid else None
    if req is None:
        return
    since = float(event.get("created_at") or 0)
    settled = float((getattr(manager, "_cards_settled", None) or {}).get(rid, 0))
    line = _outcome_line(req, ev, out) if out.get("ok") and settled < since else ""
    if line:
        try:
            from . import askcard
            await askcard.settle(manager, rid, line)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[answer] #%s the card could not show its outcome: %s", rid, type(exc).__name__)
    elif not out.get("ok") and out.get("error") and not (out.get("tell") or out.get("replayed")):
        await _tell(manager, out["error"])
    try:
        from ..console import events
        events.publish("request.state_changed", {"id": rid, "state": req.state, "decision": ev.get("choice")})
    except Exception:  # noqa: BLE001
        logger.debug("[answer] no console hint", exc_info=True)


def _outcome_line(req: Any, ev: Dict[str, Any], out: Dict[str, Any]) -> str:
    """What the card says after this answer, as the press handler would have said it."""
    choice = str(ev.get("choice") or "")
    if choice in HELD_WORK:
        return ""                                   # not an ask card: its own card is laid out by its work
    if choice == "draft":
        from . import referent
        return referent.DRAFTED_LINE if req.state == "drafted" else ""
    if choice == "answer":
        return str(ev.get("text") or "")
    if choice == "edit":
        return ""                                   # the revised card follows
    if choice == "always":
        remembered = out.get("remembered") or {}
        return str(out.get("line") or ("Always allowed: " + str(remembered.get("label") or "") if remembered else ""))
    if choice == "no":
        from . import draftcopy
        return draftcopy.skip_line(req) or "Skipped. Nothing was done."
    if ev.get("card") == "ready":
        from . import readycard
        return readycard.done_line(req)
    return "Started."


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
    from . import ignoretask
    bad = ignoretask.malformed(ev)
    if bad:
        # Neither approved nor ignored (or fields that do not match the choice): nothing is carried out.
        logger.warning("[answer] #%s refused as malformed: %s", rid, bad)
        return {"ok": False, "state": "", "line": "", "error": MALFORMED, "tell": MALFORMED, "malformed": bad}
    req = manager.store.get_request(rid) if rid else None
    if rid == NOTICE and ev.get("choice") in (LIMIT_RELEASE, LIMIT_DROP_ALL):
        return await _notice(manager, ev, event, meta)
    if req is None:
        return {"ok": False, "state": "", "line": "", "error": "This ask no longer exists."}
    turn = ev.get("turn") or None
    token = ownerroute.begin_turn(turn.get("mode") if turn else None)
    # The answer being carried out, for the request it answers: a yes names it on the request's record.
    approving = ignoretask.CURRENT.set(ignoretask.answering_event(ev, str(event.get("source_event_id") or ""),
                                                                  event.get("id")))
    try:
        if turn and turn.get("wrote"):
            ownerroute.mark_wrote()
        if meta.get(HANDED):
            again = await _again(manager, req, ev, event)
            if again is not None:
                return again
        return await _first(manager, req, ev, event)
    finally:
        ignoretask.CURRENT.reset(approving)
        ownerroute.end_turn(token)


def _late_for(event: Dict[str, Any]) -> bool:
    from . import limithold
    return time.time() - float(event.get("created_at") or time.time()) > limithold.ALONE_SECONDS


async def _first(manager: Any, req: Any, ev: Dict[str, Any], event: Dict[str, Any]) -> Dict[str, Any]:
    """An answer not handed on yet: checked against the request, noted on the event, handed to its executor."""
    rid = int(req.id)
    if _late_for(event) and ev.get("choice") not in NOTHING_GOES_OUT:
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
    from .manager import call_claims_itself
    rid = int(req.id)
    live = rid in _live(manager)
    if req.state == "pending" and not live and ev.get("choice") not in HELD_WORK:
        return None
    confirm = (req.status or {}).get("confirm") or {}
    if (req.state == "approved" and confirm.get("tool") and not live and ev.get("choice") in ("yes", "always")
            and not req.schedule_id and not _owns_recovery(confirm)):
        # Claimed (pending -> approved), then cut off before its run began: started now. A call whose carrying out
        # claims the request itself (a merge) is handed over unclaimed; any other is claimed here first.
        if _late_for(event):
            manager.store.set_state(rid, "pending")
            return await _late(manager, manager.store.get_request(rid) or req)
        if not call_claims_itself(confirm) and not manager.store.begin_prepared_call(rid):
            return {"ok": False, "state": req.state, "line": "", "error": manager.already_text(req), "replayed": True}
        _live(manager).add(rid)
        logger.info("[answer] #%s its approved call never started (a restart); starting it once", rid)
        _spawn(manager, manager.perform_confirmed(manager.store.get_request(rid) or req), rid)
        return {"ok": True, "state": "running", "line": "", "error": "", "resumed": True}
    return {"ok": False, "state": req.state, "line": "", "error": manager.already_text(req), "replayed": True}


async def _notice(manager: Any, ev: Dict[str, Any], event: Dict[str, Any], meta: Dict[str, Any]) -> Dict[str, Any]:
    """Run now / Drop on the usage-limit notice: the held requests released as the lift does (limithold.release,
    which runs alone only those that may and puts the rest on a card), or dropped. Once per event; not when late."""
    from . import limithold
    if meta.get(HANDED):
        return {"ok": False, "state": "", "line": "", "error": "", "replayed": True}
    if ev.get("choice") == LIMIT_RELEASE and _late_for(event):
        return {"ok": False, "state": "", "line": "", "error": LATE, "tell": LATE, "late": True}
    if event.get("id"):
        manager.store.note_inbox_decision([int(event["id"])], HANDED, {"at": time.time()})
    if ev.get("choice") == LIMIT_RELEASE:
        _spawn(manager, limithold.release(manager, force=True), NOTICE)
        return {"ok": True, "state": "", "line": "", "error": ""}
    return {"ok": True, "state": "", "line": "", "error": "", "dropped": int(limithold.drop(manager) or 0)}


def _owns_recovery(confirm: Dict[str, Any]) -> bool:
    """Held calls whose approved-but-not-started state the restart recovery itself carries on
    (manager.recover_interrupted: a prepared write, an agent run)."""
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
    _use_up_presses(manager, req)
    return {"ok": False, "state": req.state, "line": "", "error": LATE, "tell": LATE, "late": True}


def _use_up_presses(manager: Any, req: Any) -> None:
    """A late answer is used up: every unused press of Send for the request's held call goes with it, so nothing
    recorded for that press can count later."""
    from . import sendpress
    held = sendpress.held_call(req)
    use = getattr(manager.store, "use_send_press", None)
    if not held or not callable(use):
        return
    fingerprint = sendpress.fingerprint(held[0], held[1])
    for _ in range(50):
        try:
            if use(int(req.id), fingerprint, by="late answer", max_age_s=sendpress.MAX_AGE_S) is None:
                return
        except Exception:  # noqa: BLE001
            return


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
    if choice in HELD_WORK:
        return await _held_work(manager, req, choice)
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


async def _held_work(manager: Any, req: Any, choice: str) -> Dict[str, Any]:
    """Run or Drop on a request held for the usage limit (limithold: marked, then its run started; or dropped); an
    agent's work again on the main model (agentmodel.rerun_on_default); a code change tried again (codework.retry);
    a merge refused for a conflict brought up to date and merged (codework.update_and_merge), or skipped."""
    rid = int(req.id)
    done = False
    if choice == LIMIT_RUN:
        from . import limithold
        if limithold.is_held(req):
            # Marked before it starts, so the card shows it at once; the run itself goes on in the background.
            st = dict(req.status or {})
            st["limit_run_by_owner"] = True
            st.pop(limithold.CARD_KEY, None)
            manager.store.set_state(rid, "pending", status=st)
            _spawn(manager, limithold.run_one(manager, rid), rid)
            done = True
    elif choice == LIMIT_DROP:
        from . import limithold
        done = bool(limithold.drop_one(manager, rid))
    elif choice == AGENT_MODEL:
        from . import agentmodel
        done = bool(await agentmodel.rerun_on_default(manager, req))
    elif choice == CODE_UPDATE:
        from . import codework
        done = bool(await codework.update_and_merge(manager, req))
    elif choice == CODE_SKIP:
        from . import codework
        done = bool(codework.skip_update(manager, req))
    elif choice == CODE_PROOF:
        from . import codework
        done = bool(codework.capture_proof(manager, req))
    else:
        from . import codework
        done = bool(codework.retry(manager, req))
    fresh = manager.store.get_request(rid) or req
    return {"ok": done, "state": fresh.state, "line": "", "error": "" if done else "This action is no longer available."}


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
