"""session_review_send: a review of a proof, sent as a message into the Claude Code session that sent the proof.

The owner (2026-12-19): "i would like for there to be a tool to send comments / approvals / disapprovals to an open
session. the way this works is that when the message reaches me on telegram it has the metadata of how to reach that
session encoded. then when i click approve/disapprove/comment, it basically comes in as an event saying pass the
message to so and so session (information attached) and then the runner sends the message." And: "and in the send
through blatbot tool the session need to attach its info".

The miss that asked for it: a comment reached the machine, was written into its session's inbox folder, and nothing
handed it over, because the session was resting on a background command and only an "idle" session was woken.
Delivery waited on what the session was doing. Now it does not.

The path, as built:

* The send. Every way a session sends a proof attaches how to reach it (its reach): the session's id, the machine
  it runs on, its name, the agent inside it when a subagent sent it, and the folder it runs in (proofmcp.proof_send;
  the older send script path through localproof, with what the machine's hook claims right after it). A proof with
  no session id and machine is refused (sessionloop.check_origin). The reach is kept on the proof's record and on
  the proof's own Outbox row (meta `proof_review.reach`), keyed by the Telegram message. A Telegram button's payload
  holds 64 bytes, so the button carries the proof's id and the reach lives in the record that id names. The session's
  messaging socket is never stored: it changes when the session restarts, so it is looked up from the session id on
  the session's machine at delivery time (gate/ccsend.py).
* The tap. His Approve, Disapprove or Comment goes onto the follow-up queue and into the event inbox as before
  (gate/proofreview.py). For a session's proof, the event says in its payload `pass_to_session`: "pass this review
  to this session", the reach in full, the review in full, and the one call that does it (this tool and its
  arguments), built by `instruction`.
* The run. The Decide step for proof reviews (proofreview.run_review) queues the review as an Outbox item on the
  session surface (gate/sessionloop.py), then performs the event's call exactly as written, by code, the way a
  pressed card's held call and the on-approve merge are performed: no model words it. `start` takes the item for the
  relay and sends it in the background, so his chat is never held up by a delivery.
* The delivery. One send through Claude Code's own cross-session messaging (gate/ccsend.py), written by code with
  no model in the hand-off and confirmed from the session's own transcript: straight into a session on the server,
  over the machine's link for a session on the machine. An idle session starts on it at once;
  one resting on background work ("waiting", "shell", or any name but "busy") does too; a busy one reads it at its
  next tool round. The words are the ones the machine's hooks would give (proofinbox.render of the payload, with the
  whole payload under them), so a review reads the same whichever way it arrives.

Given once. The item stays an Outbox item with the states every outgoing message has (queued, sent, delivered,
failed with its reason, retried), listed in the console's Outbox. While the relay holds it (`relay.until`), the
machine's sync does not hand it to the machine's job (sessionloop.work_for). The relay takes only an item that is
still queued and that no machine's job was ever handed; an item a machine's job was handed is left to it, since
it may hold a copy there. A relay that confirmed delivery closes the item (delivered); the machine's job then withdraws any copy it had
written for it, which is no longer listed.

When the machine is not connected right now (its link's heartbeat is stale, or the hand-down was never picked up),
that is waiting, not failing: the item stays queued, no try is counted, and it goes the moment the machine is back
(retry_due sends it once the link is connected again; the machine's own job may carry it at its next sync first,
whichever takes it, once). He is told once "Saved. Not delivered yet: your Mac is not connected. It will be passed on
when it is.", then one line when it arrives, however long it takes. When the relay ran on a connected machine and
was refused or failed, the item stays queued with its reason, is retried with a back-off, and the machine's job may carry it meanwhile
(the inbox folder, hooks and watcher are only that fallback now). After RELAY_TRIES failed tries with no one having
carried it, it fails for good and he is told once, short, under the proof (sessionloop.report -> _decide_failed). A
session that has ended is failed at once with that reason, as before, and taken again if it runs again. A send whose
outcome is not known (it went through with its words altered, or its answer never came) may be in the session
already: it is failed at once, told once ("it may have arrived, but the hand-off could not confirm it"), and never
sent again by anyone; so is one the session holds for its user's approval (sent in a permission mode it has since
left), and one written to its socket that it never recorded. His own ask to send a failed review again queues it
once more. Every try that fails puts its reason in the gateway log line.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import socket
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

NAME = "session_review_send"
TOOL = f"mcp__host__{NAME}"
DO = "pass this review to this session"
REACH_KEYS = ("session_id", "host", "session", "agent", "cwd")
HOLD_S = 300                  # how long the relay holds an item it is sending (longer than the machine's wait)
RETRY_BASE_S = 60             # the back-off between failed tries: 1, 2, 4, 8, 16 minutes
RELAY_TRIES = 6
WORDS_MAX = 4000
_TOKEN = re.compile(r"[0-9a-f]{8}")
_tasks: set = set()

DESCRIPTION = (
    "PASS HIS WORDS ON A PROOF TO THE CLAUDE CODE SESSION THAT SENT THE PROOF, as that session's next message. Use it "
    "when he says, about a proof whose record is in your context, to tell or pass something to the session (or the "
    "work) that sent it. proof = the proof id from its record; words = his words as given, nothing added; verdict = "
    "comment (the default) or disapprove. An approval is only his tap on the proof's own button. It says whether the session got it "
    "and, if not, why. The owner only.")
SCHEMA = {"type": "object", "required": ["proof"], "properties": {
    "proof": {"type": "string", "description": "the proof id from the proof's record in your context"},
    "words": {"type": "string", "description": "his words as given, nothing added"},
    "verdict": {"type": "string", "enum": ["comment", "disapprove"], "description": "comment (default) or disapprove"},
    "review": {"type": "integer", "description": "an existing review's number, to send that one again"},
    "on_approve": {"type": "string", "description": "with an existing Approve: what the proof said Approve ships"}}}
PURPOSE = ("PASS HIS WORDS ON A PROOF INTO THE CLAUDE CODE SESSION THAT SENT IT, as its next message: 'tell the session "
           "that sent this ...', 'pass this to whoever made that'. proof = the proof id from its record; words = his "
           "words as given. Says whether it was delivered and why not. The owner only.")
REFUSAL = "Only the owner, in his own request, can pass words into a Claude Code session. Nothing was sent."


class Refused(ValueError):
    """A call this tool will not make (the reason is safe to show him)."""


# --- the reach and the instruction an event carries ------------------------------------------------------

def reach_of(source: Any) -> Dict[str, str]:
    """How to reach the session a proof came from: its id, machine, name, the agent inside it and its folder.
    {} when it names no session with its machine."""
    source = source if isinstance(source, dict) else {}
    if source.get("request_id") or source.get("task_id") or not source.get("session_id") or not source.get("host"):
        return {}
    return {k: str(source[k]) for k in REACH_KEYS if source.get(k) not in (None, "")}


def call_args(token: str, item: Dict[str, Any], review: Dict[str, Any]) -> Dict[str, Any]:
    """The arguments of the one call that passes review n to its session, from the record exactly."""
    from . import proofreview
    args: Dict[str, Any] = {"proof": token, "review": int(review.get("n") or 0),
                            "verdict": str(review.get("verdict") or ""), "words": str(review.get("words") or "")}
    act = proofreview.on_approve(item)
    if review.get("verdict") == "approve" and act.get("kind") == "run":
        args["on_approve"] = str(act.get("action") or "")
    return args


def instruction(token: str, item: Dict[str, Any], review: Dict[str, Any]) -> Dict[str, Any]:
    """What a review's event says it is for: pass this review to this session, with the reach and the review in full
    and the one call the runner makes. {} for a proof that names no session."""
    from . import proofreview
    reach = reach_of(item.get("from"))
    if not reach:
        return {}
    act = proofreview.on_approve(item)
    return {"do": DO, "to": reach,
            "review": {"proof": token, "n": int(review.get("n") or 0), "verdict": review.get("verdict") or "",
                       "words": review.get("words") or "", "at": review.get("at"),
                       **proofreview._reviewer_fields(review),
                       **({"on_approve": act.get("action") or "", "ships": True}
                          if review.get("verdict") == "approve" and act.get("kind") == "run" else {}),
                       **({"tick": act.get("box")} if act.get("kind") == "tick" else {})},
            "call": {"tool": TOOL, "args": call_args(token, item, review)}}


# --- which machine, and the one send -------------------------------------------------------------------

def _names(*raw: Any) -> set:
    return {" ".join(str(r or "").split()).casefold() for r in raw if str(r or "").strip()}


def machine_of(host: str) -> str:
    """"here" for a session on this server, "machine" for one on the machine the link reaches, "" for neither."""
    from .. import instance
    h = " ".join(str(host or "").split()).casefold()
    if not h:
        return ""
    if h in _names(instance.SERVER_NAME, socket.gethostname().split(".")[0],
                   *(os.getenv("REVIEWSEND_LOCAL_HOSTS") or "").split(",")):
        return "here"
    if h in _names(*(os.getenv("REVIEWSEND_LINK_HOSTS") or "Mac").split(",")):
        return "machine"
    return ""


def send_once(host: str, session_id: str, text: str) -> Dict[str, Any]:
    """One checked send into the session (blocking). {ok, reason, ended?, skip?}."""
    from . import ccsend
    where = machine_of(host)
    if where == "here":
        out = ccsend.deliver_local(session_id, text)
    elif where == "machine":
        out = ccsend.deliver_mac(session_id, text)
    else:
        return {"ok": False, "skip": True, "reason": "the machine it runs on is not one the relay reaches"}
    out = dict(out or {})
    why = str(out.get("reason") or "")
    if not out.get("ok") and why.startswith("That session is not open right now"):
        out["ended"] = True
    elif not out.get("ok") and any(w in why for w in _UNCERTAIN):
        out["uncertain"] = True            # it may be in the session already: never sent a second time
    return out


# Answers after which the message may already be in the session (the send went through altered, or its answer never
# came): such an item is not sent again by anyone, so it is never given twice.
_UNCERTAIN = ("changed the wording", "more than the one call", "addressed a different session", "timed out",
              "did not confirm delivery in time", "may or may not have arrived", "holds the message for its user")
# Answers that mean the machine is not connected right now (its link's heartbeat is stale, or the hand-down was never
# picked up): nothing was sent, and this is waiting, not failing.
_OFFLINE = ("is not connected right now", "did not pick the message up in time")
LINK_WORD = os.getenv("REVIEWSEND_LINK_WORD") or "Mac"     # what he calls the machine the link reaches


def waiting_line() -> str:
    """What he reads while his machine is not connected: once, then one line when it arrives."""
    return f"Saved. Not delivered yet: your {LINK_WORD} is not connected. It will be passed on when it is."


def connected(host: str) -> bool:
    """Whether a send to this machine can go through right now (the server always; the machine while its link's
    heartbeat is fresh)."""
    where = machine_of(host)
    if where == "here":
        return True
    if where != "machine":
        return False
    from . import ccsend
    return ccsend.mac_connected()


deliver = send_once           # what the relay calls; tests put a stand-in here, so no test reaches a real session


def short_reason(raw: str) -> str:
    """The reason in a few plain words for the record he may be told (its first sentence, no period)."""
    text = " ".join(str(raw or "").split())
    plain = (("is not connected right now", "the machine it runs on is not connected right now"),
             ("cannot take messages", "that session cannot take messages"),
             ("holds the message for its user", "that session holds it for its user's approval (its permission mode "
                                                "changed)"),
             ("dropped the message at its inbox", "that session dropped it at its inbox"),
             ("refuses cross-session messages", "that session refuses cross-session messages"),
             ("message socket is gone", "that session's message socket is gone"),
             ("message socket did not answer", "that session's message socket did not answer"),
             ("belongs to another process", "that session's address belongs to another process"),
             ("timed out", "the hand-off did not confirm in time"),
             ("did not pick the message up in time", "the machine did not pick it up in time"),
             ("did not confirm delivery in time", "the machine did not confirm it in time"),
             ("refused the delivery", "Claude Code refused it"),
             ("is not installed", "Claude Code is not installed where that session runs"))
    for key, words in plain:
        if key in text:
            return words
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0].rstrip(".")
    return (first[:1].lower() + first[1:])[:160] if first else "the relay did not confirm it"


# --- the item: held by the relay, or handed to a machine's job -------------------------------------------

def _relay_of(item: Dict[str, Any]) -> Dict[str, Any]:
    got = item.get("relay")
    return got if isinstance(got, dict) else {}


def holds(item: Dict[str, Any], now: Optional[float] = None) -> bool:
    """Whether the relay is sending this item right now (sync hands it to no machine meanwhile)."""
    return float(_relay_of(item).get("until") or 0) > (now if now is not None else time.time())


def _set_relay(store: Any, rid: int, **fields: Any) -> Dict[str, Any]:
    from . import sessionloop
    row = sessionloop._row(store, rid)
    meta = sessionloop._meta(row)
    item = meta.setdefault("session_item", {})
    relay = dict(_relay_of(item))
    relay.update(fields)
    item["relay"] = {k: v for k, v in relay.items() if v is not None}
    store.set_outbox_meta(int(rid), meta)
    return item


def note_handed(store: Any, row: Dict[str, Any], host: str, now: float) -> None:
    """A machine's sync was handed this queued item: from now on that job carries it, and the relay leaves it."""
    from . import sessionloop
    meta = sessionloop._meta(row)
    item = meta.setdefault("session_item", {})
    first = (item.get("handed") or {}).get("at") if isinstance(item.get("handed"), dict) else None
    item["handed"] = {"at": first or now, "last": now, "host": host}
    store.set_outbox_meta(int(row["id"]), meta)


def why_not(store: Any, rid: int, now: Optional[float] = None) -> str:
    """Why the relay may not take this item now ("" when it may)."""
    from . import sessionloop
    now = now if now is not None else time.time()
    row = sessionloop._row(store, rid)
    if row is None:
        return "there is no such item"
    status = str(row.get("status") or "")
    if status == "delivered":
        return "the session already has it"
    if status == "sent":
        return "the machine's own job already carries it"
    if status != "queued":
        return "it was not delivered earlier: " + (row.get("last_error") or "no reason recorded")
    item = sessionloop.item_of(row)
    relay = _relay_of(item)
    if relay.get("skip"):
        return relay.get("reason") or "the relay does not reach it"
    if holds(item, now):
        return "it is being sent right now"
    if item.get("handed"):
        # Once a machine's job was handed it, it may have a copy there: that job carries it, and nobody else does.
        return "the machine's own job already carries it"
    return ""


def take(store: Any, rid: int, *, by: str, now: Optional[float] = None) -> bool:
    """The relay takes the item (no await between the check and the hold, so sync never hands it out as well)."""
    from . import sessionloop
    now = now if now is not None else time.time()
    if why_not(store, rid, now):
        return False
    origin = (sessionloop.item_of(sessionloop._row(store, rid)).get("payload") or {}).get("origin") or {}
    if not machine_of(str(origin.get("host") or "")):
        # A machine the relay does not reach: never held, so the machine's own job carries it at once, as before.
        _set_relay(store, rid, skip=True, reason="the machine it runs on is not one the relay reaches")
        return False
    _set_relay(store, rid, until=now + HOLD_S, by=by, taken=now)
    return True


# --- the send itself ----------------------------------------------------------------------------------

async def _relay(manager: Any, rid: int, by: str) -> Dict[str, Any]:
    """Send one held item and record what happened (delivered, retry, failed). Never raises."""
    from . import proofinbox, sessionloop
    store = manager.store
    item = sessionloop.item_of(sessionloop._row(store, rid))
    payload = item.get("payload") or {}
    origin = payload.get("origin") or {}
    sid, host = str(origin.get("session_id") or ""), str(origin.get("host") or "")
    try:
        out = await asyncio.to_thread(deliver, host, sid, proofinbox.render(payload))
    except Exception as exc:  # noqa: BLE001 -- a failure is recorded, never swallowed
        out = {"ok": False, "reason": f"the hand-off failed ({type(exc).__name__})"}
    now = time.time()
    tries = int(_relay_of(item).get("tries") or 0) + 1
    to = {"session_id": sid}
    if out.get("ok"):
        _set_relay(store, rid, until=0, tries=tries, done=now, by=by)
        await sessionloop.report(manager, {"outbox_id": rid, "state": "delivered", "how": "message", "at": now,
                                           "to": to})
        logger.info("[reviewsend] a review was delivered into its session")
        return {"ok": True, "delivered": True, "reason": "", "outbox_id": rid}
    detail = " ".join(str(out.get("reason") or "").split())[:300]
    if out.get("skip"):
        # Nothing the relay can reach: the machine's own job carries it, as before; nothing is told.
        _set_relay(store, rid, until=0, skip=True, reason=short_reason(detail), detail=detail)
        logger.info("[reviewsend] a review is left to the machine's own job: %s", detail)
        return {"ok": False, "delivered": False, "reason": short_reason(detail), "outbox_id": rid, "fallback": True}
    if out.get("offline") or (not out.get("uncertain") and any(w in detail for w in _OFFLINE)):
        # Not connected: waiting, not failing. No try is counted; it goes when the machine is back (retry_due, or
        # the machine's own job at its next sync, whichever takes it first, once).
        first = not _relay_of(item).get("waiting")
        _set_relay(store, rid, until=0, waiting=_relay_of(item).get("waiting") or now, last="offline", detail=detail)
        if first:
            sessionloop._state(store, rid, "queued", {"state": "waiting", "at": now,
                                                     "reason": "the machine is not connected"},
                               error="the machine it runs on is not connected right now")
            await _tell_waiting(manager, item.get("payload"))
        logger.info("[reviewsend] a review waits for its machine: %s", detail)
        return {"ok": False, "delivered": False, "reason": f"your {LINK_WORD} is not connected", "outbox_id": rid,
                "waiting": True}
    if out.get("uncertain") or any(w in detail for w in _UNCERTAIN):
        reason = "it may have arrived, but the hand-off could not confirm it"
        _set_relay(store, rid, until=0, tries=tries, last=reason, detail=detail, done=now)
        await sessionloop.report(manager, {"outbox_id": rid, "state": "failed", "reason": reason, "at": now, "to": to})
        logger.info("[reviewsend] a review's hand-off could not be confirmed, so it is not sent again: %s", detail)
        return {"ok": False, "delivered": False, "reason": reason, "outbox_id": rid, "final": True}
    if out.get("ended") or detail.startswith("That session is not open right now"):
        reason = f"the session has ended (no running Claude Code process for it on {host or 'its machine'})"
        _set_relay(store, rid, until=0, tries=tries, last=reason, detail=detail)
        await sessionloop.report(manager, {"outbox_id": rid, "state": "failed", "reason": reason, "at": now, "to": to})
        logger.info("[reviewsend] a review was not delivered, its session has ended: %s", detail)
        return {"ok": False, "delivered": False, "reason": reason, "outbox_id": rid}
    reason = short_reason(detail)
    status = str((sessionloop._row(store, rid) or {}).get("status") or "")
    if tries >= RELAY_TRIES and status == "queued":
        _set_relay(store, rid, until=0, tries=tries, last=reason, detail=detail, done=now)
        await sessionloop.report(manager, {"outbox_id": rid, "state": "failed", "reason": reason, "at": now, "to": to})
        logger.info("[reviewsend] a review could not be delivered after %d tries: %s", tries, detail)
        return {"ok": False, "delivered": False, "reason": reason, "outbox_id": rid, "final": True}
    nxt = now + RETRY_BASE_S * (2 ** (tries - 1))
    _set_relay(store, rid, until=0, tries=tries, next=nxt, last=reason, detail=detail)
    await sessionloop.report(manager, {"outbox_id": rid, "state": "retry", "reason": reason, "at": now, "to": to})
    logger.info("[reviewsend] a review was not delivered yet (try %d of %d): %s", tries, RELAY_TRIES, detail)
    return {"ok": False, "delivered": False, "reason": reason, "outbox_id": rid, "queued": True}


def _item_for(store: Any, token: str, n: int) -> Optional[int]:
    """The review's newest Outbox item still to be delivered (its reminder before the review itself), else its
    newest item."""
    from . import proofreview, sessionloop
    rids = proofreview.review_outbox_ids(store, token, n)
    for rid in reversed(rids):
        if (sessionloop._row(store, rid) or {}).get("status") in ("queued", "sent"):
            return rid
    return rids[-1] if rids else None


def checked(store: Any, args: Any) -> Dict[str, Any]:
    """The call's arguments checked against the proof's record: the proof, its session, the review, his verdict and
    words and what Approve ships, each exactly as stored. Returns {token, n, rid}. Raises Refused."""
    from . import proofreview
    args = args if isinstance(args, dict) else {}
    token = str(args.get("proof") or "").strip().lower()
    rec = proofreview.record_of(store, token) if _TOKEN.fullmatch(token) else None
    if rec is None:
        raise Refused("there is no proof with that id")
    if not reach_of(rec.get("from")):
        raise Refused("that proof names no session to pass it to")
    try:
        n = int(args.get("review") or 0)
    except (TypeError, ValueError):
        raise Refused("review is a review's number")
    review = proofreview._review_of(rec, n)
    if review is None:
        raise Refused("that proof has no such review")
    expected = call_args(token, rec, review)
    for key in ("verdict", "words", "on_approve"):
        if key in args and str(args.get(key) or "") != str(expected.get(key) or ""):
            raise Refused(f"the {key.replace('_', ' ')} given is not the one on record, so nothing was sent")
    rid = _item_for(store, token, n)
    if rid is None:
        raise Refused("that review is not on its way to the session (it was not decided for it)")
    return {"token": token, "n": n, "rid": rid}


async def perform(manager: Any, args: Any, *, by: str = "event") -> Dict[str, Any]:
    """The tool's one call, made by code with the arguments the event carries, or by an owner's run: send that
    review into its session now and say what happened. {ok, delivered, reason}."""
    try:
        got = checked(manager.store, args)
    except Refused as exc:
        return {"ok": False, "delivered": False, "reason": str(exc)}
    rid = got["rid"]
    if by == "owner":
        _again(manager.store, rid)
    if not take(manager.store, rid, by=by):
        why = why_not(manager.store, rid)
        return {"ok": why == "the session already has it", "delivered": why == "the session already has it",
                "reason": why, "outbox_id": rid, "fallback": why == "the machine's own job already carries it"}
    return await _relay(manager, rid, by)


def _again(store: Any, rid: int) -> None:
    """His own ask to send a review again: an item that failed (not one whose send may have arrived) is queued again,
    with a fresh count of tries."""
    from . import sessionloop
    row = sessionloop._row(store, rid)
    item = sessionloop.item_of(row)
    if (row or {}).get("status") != "failed" or _relay_of(item).get("last", "").startswith("it may have arrived"):
        return
    sessionloop._state(store, rid, "queued", {"state": "retried", "at": time.time(), "how": "asked again"},
                       error="", attempt=True, ended=False, handed=None)
    _set_relay(store, rid, until=0, tries=0, done=None, next=None, skip=None)


def start(manager: Any, args: Any, *, by: str = "event") -> Dict[str, Any]:
    """perform, with the hold taken now and the send itself in the background (his chat's events are never held up
    by a delivery). {started, reason}. Never raises."""
    try:
        return _start(manager, args, by)
    except Exception as exc:  # noqa: BLE001 -- the item stays queued for the retry and the machine's job
        logger.warning("[reviewsend] a send did not start: %s", type(exc).__name__)
        return {"started": False, "reason": "it did not start"}


def _start(manager: Any, args: Any, by: str) -> Dict[str, Any]:
    try:
        got = checked(manager.store, args)
    except Refused as exc:
        return {"started": False, "reason": str(exc)}
    rid = got["rid"]
    if not take(manager.store, rid, by=by):
        return {"started": False, "reason": why_not(manager.store, rid), "outbox_id": rid}
    work = asyncio.get_running_loop().create_task(_relay(manager, rid, by), name="review-send")
    _tasks.add(work)
    work.add_done_callback(_tasks.discard)
    return {"started": True, "outbox_id": rid}


def after_decide(manager: Any, token: str, n: int, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The runner's step after Decide queued a review for its session: the event's call, exactly as it carries it
    (built from the record the same way when the review was decided without an event). Never raises: the review is
    decided and its item queued already, so a failure here leaves it to the retry and the machine's job."""
    try:
        return _after_decide(manager, token, n, event)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[reviewsend] the send after Decide did not start: %s", type(exc).__name__)
        return {"started": False, "reason": "it did not start"}


def _after_decide(manager: Any, token: str, n: int, event: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    from . import proofreview
    rec = proofreview.record_of(manager.store, token) or {}
    review = proofreview._review_of(rec, n) or {}
    if not review.get("outbox_id"):
        return {"started": False, "reason": "not for a session"}
    given = (event or {}).get("pass_to_session") if isinstance(event, dict) else None
    plan = given if isinstance(given, dict) and given.get("call") else instruction(token, rec, review)
    call = plan.get("call") or {}
    if call.get("tool") != TOOL:
        return {"started": False, "reason": "the event names another call"}
    return start(manager, call.get("args") or {}, by="event")


async def retry_due(manager: Any, now: Optional[float] = None) -> int:
    """Items the relay failed to send whose next try is due, and that no machine's job carries: tried again.
    Returns how many were started. Never raises."""
    from . import sessionloop
    now = now if now is not None else time.time()
    started = 0
    try:
        since = now - sessionloop.KEEP_DAYS * 86400
        for row in manager.store.session_outbox(statuses=("queued",), since=since):
            got = sessionloop.item_of(row)
            ids = (got.get("payload") or {}).get("ids") or {}
            if ids.get("proof"):
                await kept_due(manager, str(ids["proof"]), int(ids.get("review") or 0), now)
            relay = _relay_of(got)
            if relay.get("waiting"):
                # Waiting for the machine: tried the moment it is connected again, never counted as a try.
                host = str(((got.get("payload") or {}).get("origin") or {}).get("host") or "")
                if not connected(host):
                    continue
            else:
                # A failed try whose back-off is over, or a send cut off before it finished (a restart).
                cut_off = relay.get("taken") and not relay.get("done") and float(relay.get("until") or 0) <= now
                if not (relay.get("tries") or cut_off) or relay.get("skip") or float(relay.get("next") or 0) > now:
                    continue
            rid = int(row["id"])
            if take(manager.store, rid, by="retry", now=now):
                work = asyncio.get_running_loop().create_task(_relay(manager, rid, "retry"), name="review-send")
                _tasks.add(work)
                work.add_done_callback(_tasks.discard)
                started += 1
    except Exception as exc:  # noqa: BLE001
        logger.warning("[reviewsend] the retry round failed: %s", type(exc).__name__)
    return started


async def settle() -> None:
    """Tests: wait for the sends started in the background."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


# --- what he is told about his words: only what happened ------------------------------------------------

def where_now(store: Any, token: str, n: int) -> Dict[str, str]:
    """Where review n stands on its way to its session: {"state": "delivered" | "failed" | "pending", "reason"}."""
    from . import proofreview, sessionloop
    rows = [sessionloop._row(store, r) for r in proofreview.review_outbox_ids(store, token, n)]
    rows = [r for r in rows if r]
    if any(r.get("status") == "delivered" for r in rows):
        return {"state": "delivered", "reason": ""}
    if rows and all(r.get("status") == "failed" for r in rows):
        return {"state": "failed", "reason": sessionloop.plain(rows[-1].get("last_error") or "", reason=True)}
    relay = _relay_of(sessionloop.item_of(rows[-1])) if rows else {}
    host = str(((proofreview.record_of(store, token) or {}).get("from") or {}).get("host") or "")
    if relay.get("waiting") or (host and machine_of(host) == "machine" and not connected(host)):
        return {"state": "pending", "reason": "", "offline": "yes"}
    last = relay.get("last") or ""
    return {"state": "pending", "reason": sessionloop.plain(str(last), reason=True)}


def _note_pending(store: Any, token: str, n: int) -> None:
    """He was told it has not arrived yet: one short line follows when it does (`reached`)."""
    _mark(store, token, n, "told_pending")


def _mark(store: Any, token: str, n: int, key: str, value: Any = None) -> None:
    from . import proofreview
    item = proofreview._load(store, token)
    review = proofreview._review_of(item or {}, n)
    if item is not None and review is not None and not review.get(key):
        review[key] = time.time() if value is None else value
        proofreview._save(store, token, item)


# After his words (or his tap) on a session's proof nothing is said until the send's outcome is known or this wait
# has passed (the owner, 2026-12-20: "we don't need the it hasn't reached if it's gna reach in five seconds"). It
# arrives within the wait: one line, "Saved, and it reached ..." (nothing for a bare tap). It fails for good within
# the wait: only the failure line. Still on its way after the wait: the "not yet" line with its plain reason (or the
# line that his machine is not connected), and later the one line when it arrives or fails. Never two lines when one
# will do. The wait runs in the background (a timer, and the retry round as its backstop), never in his chat.
KEPT_WAIT_S = 20
_timers: Dict[Any, Any] = {}


def await_outcome(store: Any, token: str, n: int, words: bool) -> None:
    """Review n of this proof waits for its outcome before anything is said to him."""
    _mark(store, token, n, "kept_wait", {"at": time.time(), "words": bool(words)})


def kept_words(store: Any, token: str, n: int, who: str) -> str:
    """The line after his words on a session's proof are kept, when the outcome is already known: that it reached
    the session, or that it could not be delivered. "" while it is on its way: then one line follows, when it arrives
    or once KEPT_WAIT_S has passed (`arm`). Never that it is on its way because it was queued."""
    now = where_now(store, token, n)
    if now["state"] == "delivered":
        return f"Saved, and it reached {who}."
    if now["state"] == "failed":
        return f"Saved, but not delivered to {who}: {now['reason'] or 'it could not be reached'}."
    await_outcome(store, token, n, True)
    return ""


def arm(manager: Any, token: str) -> None:
    """Start the wait (in the background) for every review of this proof that awaits its outcome. Never raises."""
    from . import proofreview
    try:
        loop = asyncio.get_running_loop()
        for review in (proofreview._load(manager.store, token) or {}).get("reviews") or []:
            n, wait = int(review.get("n") or 0), review.get("kept_wait")
            if not isinstance(wait, dict) or review.get("kept_told") or (token, n) in _timers:
                continue
            delay = max(0.0, float(wait.get("at") or 0) + KEPT_WAIT_S - time.time())
            task = loop.create_task(_after_wait(manager, token, n, delay), name="review-kept-wait")
            _timers[(token, n)] = task
            task.add_done_callback(lambda _t, key=(token, n): _timers.pop(key, None))
    except Exception as exc:  # noqa: BLE001 -- the retry round is the backstop
        logger.warning("[reviewsend] the wait after his words did not start: %s", type(exc).__name__)


async def _after_wait(manager: Any, token: str, n: int, delay: float) -> None:
    await asyncio.sleep(delay)
    await kept_due(manager, token, n)


def _settle_floor(token: str) -> None:
    from . import dmfloor
    dmfloor.settle_later(f"proof:{token}")


def _stop_wait(token: str, n: int) -> None:
    task = _timers.pop((token, n), None)
    if task is not None and task is not asyncio.current_task():
        task.cancel()


async def kept_due(manager: Any, token: str, n: int, now: Optional[float] = None) -> None:
    """The wait after his words or tap is over: if it has neither arrived nor failed, the one "not yet" line (for a
    bare tap only when his machine is not connected). Once per review. Never raises."""
    from . import proofreview, sessionloop
    now = now if now is not None else time.time()
    try:
        rec = proofreview.record_of(manager.store, token) if _TOKEN.fullmatch(token or "") else None
        review = proofreview._review_of(rec or {}, n) or {}
        wait = review.get("kept_wait")
        if rec is None or not isinstance(wait, dict) or review.get("kept_told") or \
                now - float(wait.get("at") or 0) < KEPT_WAIT_S:
            return
        state = where_now(manager.store, token, n)
        _mark(manager.store, token, n, "kept_told", now)
        _settle_floor(token)
        if state["state"] != "pending":
            return                     # its one line is the arrival or the failure, told by that outcome
        if state.get("offline"):
            line, key = waiting_line(), f"waiting:{n}"
        elif wait.get("words"):
            who = proofreview._sender_of(rec)
            line, key = f"Saved. Not delivered to {who} yet" + (f": {state['reason']}." if state["reason"] else "."), \
                f"pending:{n}"
        else:
            return
        _note_pending(manager.store, token, n)
        await sessionloop.tell(manager, token, key, line)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[reviewsend] the line after the wait did not go: %s", type(exc).__name__)


async def _tell_waiting(manager: Any, payload: Any) -> None:
    """His machine is not connected: after the wait he is told once that it is saved and goes when it is back
    (`kept_due`), unless he was already told it has not arrived (then only the line when it arrives follows)."""
    from . import proofreview
    ids = (payload or {}).get("ids") or {}
    token, n = str(ids.get("proof") or ""), int(ids.get("review") or 0)
    rec = proofreview.record_of(manager.store, token) if _TOKEN.fullmatch(token) else None
    review = proofreview._review_of(rec or {}, n) or {}
    if rec is None or review.get("told_pending"):
        return
    await_outcome(manager.store, token, n, bool(review.get("words")))
    arm(manager, token)


async def reached(manager: Any, payload: Any) -> None:
    """A review reached its session. Within the wait after his words: the one line "Saved, and it reached ...".
    After he was told it had not arrived yet: one short line under the proof."""
    from . import proofreview, sessionloop
    ids = (payload or {}).get("ids") or {}
    token, n = str(ids.get("proof") or ""), int(ids.get("review") or 0)
    rec = proofreview.record_of(manager.store, token) if _TOKEN.fullmatch(token) else None
    review = proofreview._review_of(rec or {}, n) or {}
    if rec is None:
        return
    wait = review.get("kept_wait")
    if isinstance(wait, dict) and not review.get("kept_told"):
        _mark(manager.store, token, n, "kept_told")
        _stop_wait(token, n)
        _settle_floor(token)
        if wait.get("words"):
            await sessionloop.tell(manager, token, f"reached:{n}", f"Saved, and it reached {proofreview._sender_of(rec)}.")
        return
    if not review.get("told_pending"):
        return
    await sessionloop.tell(manager, token, f"reached:{n}", f"It reached {proofreview._sender_of(rec)}.")


# --- the host tool, for a run of his own --------------------------------------------------------------------

def _line(store: Any, token: str, out: Dict[str, Any], n: int) -> str:
    from . import proofreview
    who = proofreview._sender_of(proofreview.record_of(store, token) or {})
    if out.get("delivered"):
        return f"Delivered to {who}: it takes his words as its next message."
    reason = str(out.get("reason") or "it could not be reached")
    if out.get("waiting"):
        _note_pending(store, token, n)
        return waiting_line()
    if out.get("queued"):
        _note_pending(store, token, n)       # a short line follows when it arrives
        return f"Not delivered to {who} yet: {reason}. It stays queued and is tried again."
    if out.get("fallback"):
        _note_pending(store, token, n)
        return f"Not delivered to {who} yet: {reason}."
    return f"Not delivered to {who}: {reason}."


async def run_tool(args: Dict[str, Any], manager: Any, request: Any, owner_asked: bool) -> str:
    """The host tool. With `review`: that review sent again. Otherwise his words, as a new Comment (or Disapprove)
    on the proof, decided for its session and sent now."""
    from . import ccsessions, proofreview
    if not ccsessions.enabled():
        return "Passing reviews into Claude sessions is not switched on for this assistant. Nothing was sent."
    if not owner_asked or manager is None:
        return REFUSAL
    args = args if isinstance(args, dict) else {}
    token = str(args.get("proof") or "").strip().lower()
    rec = proofreview.record_of(manager.store, token) if _TOKEN.fullmatch(token) else None
    if rec is None:
        return "ERROR: there is no proof with that id. Nothing was sent."
    if not reach_of(rec.get("from")):
        return "ERROR: that proof names no session to pass it to. Nothing was sent."
    if args.get("review") not in (None, "", 0):
        out = await perform(manager, args, by="owner")
        return _line(manager.store, token, out, int(args.get("review") or 0))
    verdict = str(args.get("verdict") or "comment")
    if verdict not in ("comment", "disapprove"):
        return "ERROR: an approval is given only with the button under the proof. Nothing was sent."
    words = " ".join(str(args.get("words") or "").split())
    if not words:
        return "ERROR: there are no words to pass on. Nothing was sent."
    if len(words) > WORDS_MAX:
        return f"ERROR: the words are longer than {WORDS_MAX} characters. Nothing was sent."
    n = await proofreview.review_in_words(manager, token, verdict, words)
    if not n:
        return "ERROR: the proof could not take the review. Nothing was sent."
    review = proofreview._review_of(proofreview.record_of(manager.store, token) or {}, n) or {}
    out = await perform(manager, call_args(token, proofreview.record_of(manager.store, token) or {}, review),
                        by="owner")
    return _line(manager.store, token, out, n)


__all__: List[str] = ["TOOL", "NAME", "DESCRIPTION", "SCHEMA", "PURPOSE", "reach_of", "instruction", "call_args",
                      "perform", "start", "after_decide", "retry_due", "run_tool", "machine_of", "deliver"]
