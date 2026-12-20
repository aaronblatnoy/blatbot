"""A Claude Code session is a surface of the loop, like the bot's chat surfaces (2026-12-15).

The owner: "everything needs to go through that lra loop that we've been building", and on a proof a session sent:
"an event hits the inbox, in the event it asks the runner to send a message to the session where it got sent frm
(we need to track origin of where the event got sent from) and then it sends the message to the session and then
does the thig." And: "all the meta data and shit have to come along with it exactly."

The loop, for this surface:

* In. A proof a session sends enters the durable inbox as an inbound event from the session surface (source and
  kind "session"), carrying its origin: the session's id, the machine it runs on, its name and the agent inside it
  that sent it. The origin is required: a proof with no origin (no Blatbot request or task, and no session id with
  its machine) is refused at the gateway's socket (localproof.accept). His tap or words on a proof enter the inbox
  as before (the follow-up queue releases them as timer events, gate/proofreview.py) and carry the proof's origin.
* Decide. For a session's proof, Decide's outcome is an action: send this review to the origin session. That send
  is an Outbox item on this surface (mode "session", target "session:<machine>:<session id>") with the states every
  outgoing message has: queued, sent (the machine's transport took it), delivered (the session has it), failed with
  its reason, and retried. The console's Outbox lists it with the rest. Nothing waits addressed to a session outside
  the Outbox.
* Transport. The gateway sends the item itself, at once, as a message into the session through Claude Code's own
  cross-session messaging (gate/reviewsend.py, the tool session_review_send, performed with the arguments the
  event carries): idle, resting on background work and busy sessions all get it by the same send. Only when that
  cannot deliver right now does the machine's job and hooks (gate/proofinbox.py) carry it, as before, and bring back
  what sessions say (`sync`): busy, at its next tool round; at rest, woken; ended, failed with that reason. While the
  relay holds an item, sync hands it to no machine, so an item is given once. They read no reviews and decide
  nothing.
* Back. What the session does next is an inbound event from that session: "acted" (acted.sh / --acted), a proof that
  fixes it (--fixes), or a delivery that failed. Decide sees it, the review closes, and the owner is told once, short,
  through the normal Outbox to his chat (a reply under the proof).
* Follow-up. An approved proof with no "acted" after OWED_AFTER_S raises a follow-up event in the inbox (the
  follow-up queue, kind "proof"); Decide reminds the session once more, and the next time tells him it is stuck.

One payload, carried exactly. The review travels as one structured payload (proofreview.payload_of): the origin, the
proof's own record (id, caption, about, each picture's caption and message id, the deliverable, what Approve does,
the box, what it fixes), his verdict and his words as stored, the message he replied to, the time of each step and
the ids that tie it to its follow-up, inbox event and Outbox rows. Each stage passes it on untouched and may only add
to it (a step, an id it learned); `extends` is that rule as code. The text a session reads is rendered from it at the
last step (proofinbox.render), and the payload itself, whole, comes along with that text. The return trip carries the
payload of the item it answers and its ids, so the event that closes a review points at the exact Approve it
completes.

One place answers "where is my Approve" (`where`): the event and its Outbox item, with the origin and the sent,
delivered and acted times. The proof's record that the bot reads (gate/sentcontext.py) is drawn from it.

Change-over (`carry_over`): reviews of a session's proof that were open or undelivered when this code started are
carried into an Outbox item once (the review records the item's id; a review that has one is never carried again).
A proof with no origin on record names no session and is left as it was.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

MODE = "session"                  # the Outbox mode of an item on this surface
SOURCE = "session"                # the inbox source and kind of an event from a session
KIND = "session"
ITEM_KIND = "review"              # the Outbox kind of a review on its way to a session
STATES = ("queued", "sent", "delivered", "failed")
KEEP_DAYS = 7                     # items older than this are no longer carried
REPORT_STATES = ("sent", "delivered", "retry", "failed", "requeue")
EVENTS = ("proof", "acted", "failed")
_TOKEN = re.compile(r"[0-9a-f]{8}")


def owed_after() -> float:
    try:
        return max(60.0, float(os.getenv("PROOF_OWED_AFTER_S", "3600")))
    except ValueError:
        return 3600.0


class Refused(ValueError):
    """Something this surface will not take (the reason is safe to show the caller)."""


# --- origin -----------------------------------------------------------------------------------------

def origin_of(source: Any) -> Dict[str, str]:
    """The session origin a proof's sender names ({} when it names no session with its machine)."""
    source = source if isinstance(source, dict) else {}
    if source.get("request_id") or source.get("task_id"):
        return {}
    if not source.get("session_id") or not source.get("host"):
        return {}
    out = {"surface": "session", "session_id": str(source["session_id"]), "host": str(source["host"])}
    for key in ("session", "agent", "cwd"):
        if source.get(key):
            out[key] = str(source[key])
    return out


def check_origin(source: Any) -> None:
    """A proof enters only with its origin: the Blatbot request or task it belongs to, or the session that sent it
    (its id and its machine)."""
    source = source if isinstance(source, dict) else {}
    if source.get("request_id") or source.get("task_id") or origin_of(source):
        return
    if source.get("session_id"):
        raise Refused("this proof names its session but not the machine it runs on: add --session-host <machine>")
    raise Refused("a proof must carry its origin, so his review goes back to whoever sent it: the Blatbot request or "
                  "task it belongs to (--request N or --task N), or the Claude Code session that sends it "
                  "(--session-id <id> --session-host <machine> --session \"<name>\")")


def target(origin: Dict[str, Any]) -> str:
    return f"session:{origin.get('host')}:{origin.get('session_id')}"


# --- the payload: one structure, passed on untouched, only added to ------------------------------------

def frozen(payload: Dict[str, Any]) -> Dict[str, Any]:
    """A stored copy: exactly what JSON keeps (so the copy that arrives compares equal to the one that left)."""
    return json.loads(json.dumps(payload, default=str))


def add_step(payload: Dict[str, Any], step: str, at: Optional[float] = None, **extra: Any) -> Dict[str, Any]:
    payload.setdefault("steps", []).append({"step": step, "at": float(at if at is not None else time.time()),
                                            **{k: v for k, v in extra.items() if v not in (None, "")}})
    return payload


def add_ids(payload: Dict[str, Any], **ids: Any) -> Dict[str, Any]:
    """Ids a stage learned, added; an id already there is never replaced."""
    held = payload.setdefault("ids", {})
    for key, val in ids.items():
        if val not in (None, "") and key not in held:
            held[key] = val
    return payload


def has_step(payload: Dict[str, Any], step: str, **match: Any) -> bool:
    return any(s.get("step") == step and all(s.get(k) == v for k, v in match.items())
               for s in payload.get("steps") or [] if isinstance(s, dict))


def extends(base: Any, later: Any) -> bool:
    """Whether `later` keeps every field of `base` exactly and only adds: a dict keeps each key (its value extended),
    a list keeps each item in order (more may follow), anything else is equal."""
    if isinstance(base, dict):
        return isinstance(later, dict) and all(k in later and extends(v, later[k]) for k, v in base.items())
    if isinstance(base, list):
        return (isinstance(later, list) and len(later) >= len(base)
                and all(extends(b, l) for b, l in zip(base, later)))
    return base == later and type(base) is type(later)


# --- the Outbox item ---------------------------------------------------------------------------------

def _meta(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        meta = json.loads((row or {}).get("meta_json") or "{}")
    except (TypeError, ValueError):
        meta = {}
    return meta if isinstance(meta, dict) else {}


def item_of(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    got = _meta(row).get("session_item")
    return got if isinstance(got, dict) else {}


def _row(store: Any, rid: Any) -> Optional[Dict[str, Any]]:
    try:
        row = store.get_outbox(int(rid))
    except (TypeError, ValueError):
        return None
    return row if row and row.get("mode") == MODE else None


def queue(store: Any, payload: Dict[str, Any], *, why: str = "review", status: str = "queued",
          states: Optional[List[Dict[str, Any]]] = None) -> int:
    """One Outbox item on the session surface carrying this payload. Returns its id."""
    from . import proofinbox
    origin = payload.get("origin") or {}
    payload = frozen(payload)
    now = time.time()
    item = {"payload": payload, "why": why,
            "states": states or [{"state": status, "at": now}]}
    rid = store.add_outbox(f"session:{origin.get('session_id')}", target(origin), MODE, proofinbox.render(payload),
                           {"session_item": item}, ITEM_KIND, status=status)
    # The item's own id is part of what ties the review to its rows: added, never replacing anything.
    add_ids(item["payload"], outbox=rid)
    store.set_outbox_meta(rid, {"session_item": item})
    store.set_outbox_text(rid, proofinbox.render(item["payload"]))
    return int(rid)


def _state(store: Any, rid: int, status: str, record: Dict[str, Any], *, error: str = "",
           attempt: bool = False, **extra: Any) -> Dict[str, Any]:
    row = _row(store, rid)
    meta = _meta(row)
    item = meta.setdefault("session_item", {})
    item.setdefault("states", []).append(record)
    item.update(extra)
    sent_at = record.get("at") if status in ("sent", "delivered") else None
    store.set_session_outbox(rid, status, meta, error=error, sent_at=sent_at, attempt=attempt)
    return item


# --- the machine's transport: what it carries, and what it reports ------------------------------------

def work_for(store: Any, host: str) -> Dict[str, Any]:
    """What a machine's transport carries this round: its sessions' items not yet delivered, the failed ones whose
    session had ended (taken again if it runs again), and the Approves its sessions still owe."""
    from . import proofreview
    host = " ".join(str(host or "").split())
    since = time.time() - KEEP_DAYS * 86400
    prefix = f"session:{host}:" if host else "session:"
    from . import reviewsend
    now = time.time()
    items = []
    for row in store.session_outbox(statuses=("queued", "sent"), since=since, target_prefix=prefix):
        got = item_of(row)
        if reviewsend.holds(got, now):
            continue                 # the relay is sending it right now: no machine is handed it as well
        if row.get("status") == "queued":
            reviewsend.note_handed(store, row, host, now)
        payload = got.get("payload") or {}
        origin = payload.get("origin") or {}
        items.append({"outbox_id": int(row["id"]), "status": row.get("status"), "session_id": origin.get("session_id"),
                      "host": origin.get("host"), "payload": payload, "owed": bool(got.get("owed"))})
    ended = []
    for row in store.session_outbox(statuses=("failed",), since=since, target_prefix=prefix):
        got = item_of(row)
        if got.get("ended"):
            ended.append({"outbox_id": int(row["id"]),
                          "session_id": ((got.get("payload") or {}).get("origin") or {}).get("session_id")})
    return {"items": items, "ended": ended, "owed": proofreview.owed_list(store, host),
            "given": proofreview.given_list(store, host)}


async def report(manager: Any, rep: Any) -> Dict[str, Any]:
    """One report from a machine's transport about one item: sent, delivered, retry (an attempt failed and it tries
    again), failed (with why; the session is told nothing and the owner is told once), or requeue (a session that had
    ended runs again). The same report twice changes nothing; a delivered item stays delivered."""
    store = manager.store
    rep = rep if isinstance(rep, dict) else {}
    rid, state = rep.get("outbox_id"), str(rep.get("state") or "")
    row = _row(store, rid)
    if row is None:
        return {"outbox_id": rid, "ok": False, "error": "no such session item"}
    rid = int(row["id"])
    if state not in REPORT_STATES:
        return {"outbox_id": rid, "ok": False, "error": "the state is sent, delivered, retry, failed or requeue"}
    got = item_of(row)
    origin = (got.get("payload") or {}).get("origin") or {}
    to = rep.get("to") if isinstance(rep.get("to"), dict) else {}
    if to.get("session_id") and to["session_id"] != origin.get("session_id"):
        return {"outbox_id": rid, "ok": False, "error": "that item belongs to another session"}
    status = str(row.get("status") or "")
    try:
        at = min(float(rep.get("at")), time.time()) if rep.get("at") not in (None, "") else time.time()
    except (TypeError, ValueError):
        at = time.time()
    how = " ".join(str(rep.get("how") or "").split())[:20]
    reason = " ".join(str(rep.get("reason") or "").split())[:200]
    record = {"state": state, "at": at, **({"how": how} if how else {}), **({"reason": reason} if reason else {})}
    unchanged = {"outbox_id": rid, "ok": True, "changed": False, "status": status}
    if status == "delivered":
        return unchanged
    if state == "sent":
        if status != "queued":
            return unchanged
        _state(store, rid, "sent", record)
    elif state == "delivered":
        _state(store, rid, "delivered", record, delivered={"at": at, "how": how})
        _mirror(store, got, "delivered", at=at, how=how)
        from . import reviewsend
        await reviewsend.reached(manager, got.get("payload"))      # the one line he was promised, if he was
    elif state == "retry":
        if status not in ("queued", "sent"):
            return unchanged
        _state(store, rid, status, dict(record, state="retried"), error=reason, attempt=True)
    elif state == "requeue":
        if status != "failed":
            return unchanged
        _state(store, rid, "queued", dict(record, state="retried"), error="", attempt=True, ended=False)
        _mirror(store, got, "pending")
    else:  # failed
        if status == "failed" and (got.get("failed") or {}).get("reason") == reason:
            return unchanged
        ended = "ended" in reason
        _state(store, rid, "failed", record, error=reason or "not delivered", ended=ended,
               failed={"at": at, "reason": reason})
        _mirror(store, got, "undelivered", at=at, reason=reason)
        attempts = int((_row(store, rid) or {}).get("attempts") or 0)
        await submit(manager, "failed", origin, key=f"{rid}:{attempts}:{len(item_of(_row(store, rid)).get('states') or [])}",
                     payload=got.get("payload"), answers=_answers(got.get("payload"), rid),
                     ret={"reason": reason, "at": at}, body=f"Not delivered to the session: {reason}")
    logger.info("[sessionloop] a session item is now %s", state)
    return {"outbox_id": rid, "ok": True, "changed": True, "status": (_row(store, rid) or {}).get("status")}


def _mirror(store: Any, got: Dict[str, Any], state: str, **extra: Any) -> None:
    """The proof's own record shows where its review went (gate/sentcontext.py reads it); the Outbox item stays
    the source of it."""
    from . import proofreview
    ids = (got.get("payload") or {}).get("ids") or {}
    token, n = str(ids.get("proof") or ""), ids.get("review")
    if _TOKEN.fullmatch(token) and n:
        proofreview.show_delivery(store, token, int(n), state, **extra)


def _answers(payload: Any, rid: Any) -> Dict[str, Any]:
    ids = (payload or {}).get("ids") or {}
    out = {k: ids[k] for k in ("proof", "review", "followup", "inbox_event", "proof_outbox") if ids.get(k) is not None}
    if rid is not None:
        out["outbox"] = int(rid)
    return out


async def sync(manager: Any, payload: Any) -> Dict[str, Any]:
    """One round with a machine's transport: its claims and reports in, its work out."""
    from . import proofreview
    payload = payload if isinstance(payload, dict) else {}
    store = manager.store
    await proofreview.lapse(manager)
    carry_over(store)
    claims = [proofreview.claim(store, c.get("message_id"), c.get("from")) for c in (payload.get("claims") or [])[:200]
              if isinstance(c, dict)]
    reports = [r for r in (payload.get("reports") or [])[:200] if isinstance(r, dict)]
    reports += _legacy_reports(store, payload.get("deliveries"))
    recorded = [await report(manager, r) for r in reports]
    host = " ".join(str(payload.get("host") or "").split())[:proofreview.HOST_MAX]
    work = work_for(store, host)
    from . import reviewsend
    await reviewsend.retry_due(manager)          # after the work list: an item handed to this machine stays its job's
    return {"ok": True, "claimed": claims, "recorded": recorded, **work}


def _legacy_reports(store: Any, deliveries: Any) -> List[Dict[str, Any]]:
    """A delivery the machine made under the older answer (by review id and number) during the change-over: reported
    on the review's Outbox item, so the item is not given a second time."""
    from . import proofreview
    out = []
    for d in (deliveries or [])[:200] if isinstance(deliveries, list) else []:
        if not isinstance(d, dict) or not _TOKEN.fullmatch(str(d.get("id") or "")):
            continue
        try:
            rids = proofreview.review_outbox_ids(store, str(d["id"]), int(d.get("n") or 0))
        except (TypeError, ValueError):
            continue
        if not rids:
            continue
        state = {"undelivered": "failed"}.get(str(d.get("state") or ""), str(d.get("state") or ""))
        out.append({"outbox_id": rids[0], "state": state, "how": d.get("how") or "", "reason": d.get("reason") or "",
                    "at": d.get("at"), "to": d.get("to") if isinstance(d.get("to"), dict) else {}})
    return out


# --- events from a session -----------------------------------------------------------------------------

def _inbox(manager: Any) -> Any:
    try:
        from . import settings
        if not settings.get("GATE_INBOX"):
            return None
    except Exception:  # noqa: BLE001
        return None
    gateway = getattr(manager, "gateway", None)
    ensure = getattr(gateway, "_ensure_inbox", None)
    try:
        return ensure() if callable(ensure) else getattr(gateway, "inbox", None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[sessionloop] inbox unavailable (%s); deciding at once", type(exc).__name__)
        return None


async def submit(manager: Any, what: str, origin: Dict[str, Any], *, key: str, payload: Any = None,
                 answers: Optional[Dict[str, Any]] = None, ret: Optional[Dict[str, Any]] = None,
                 body: str = "") -> Optional[str]:
    """An inbound event from a session into the durable inbox (kind "session"), once per key. With the inbox off it is
    still recorded as an inbox event, and decided at once."""
    sid = str(origin.get("session_id") or "")
    chat = f"session:{sid}"
    meta = {"session_event": {"what": what, "origin": dict(origin),
                              **({"payload": copy.deepcopy(payload)} if payload is not None else {}),
                              **({"answers": dict(answers)} if answers else {}),
                              **({"return": dict(ret)} if ret else {})}}
    source_event_id = f"{what}:{key}"
    body = " ".join(str(body or what).split())[:500]
    inbox = _inbox(manager)
    if inbox is not None:
        try:
            return inbox.submit(chat, SOURCE, source_event_id, MODE, body, meta, kind=KIND)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[sessionloop] the inbox did not take a session event (%s); deciding at once",
                           type(exc).__name__)
    store = manager.store
    eid = store.insert_inbox_event(chat, SOURCE, source_event_id, MODE, body, meta, kind=KIND)
    if eid is None:
        return "duplicate"
    store.claim_inbox_event(eid)
    event = {"id": eid, "chat_id": chat, "source": SOURCE, "source_event_id": source_event_id, "kind": KIND,
             "mode": MODE, "body": body, "meta_json": json.dumps(meta, default=str)}
    try:
        outcome = await on_event(manager, event)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[sessionloop] a session event could not be decided: %s", type(exc).__name__)
        store.finish_inbox_event(eid, "failed", type(exc).__name__)
        return "failed"
    store.finish_inbox_event(eid, "open" if outcome == "open" else "done")
    return "decided"


async def proof_sent(manager: Any, token: str, *, fixes: str = "") -> Optional[str]:
    """A proof a session sent: an inbound event from that session, carrying its origin and the proof's record as it
    went out (its Outbox row). With `fixes`, Decide closes what it answers."""
    from . import proofreview
    rec = proofreview.record_of(manager.store, token)
    origin = origin_of((rec or {}).get("from"))
    if rec is None or not origin:
        return None
    payload = {"v": 1, "kind": "proof", "origin": origin,
               "proof": {k: rec.get(k) for k in ("kind", "caption", "about", "deliverable", "box", "on_approve",
                                                 "on_approve_call", "live", "message_id", "outbox_id", "at")
                         if rec.get(k) not in (None, "")},
               "ids": {"proof": token, **({"proof_outbox": rec["outbox_id"]} if rec.get("outbox_id") else {})},
               "steps": [{"step": "sent to his chat", "at": float(rec.get("at") or time.time())}]}
    if rec.get("pictures"):
        payload["proof"]["pictures"] = [{k: p.get(k) for k in ("n", "caption", "message_id", "outbox_id", "kind",
                                                               "file", "failed")} for p in rec["pictures"]]
    caption = " ".join(str(rec.get("caption") or "").split())          # whole: never cut in the middle of a word
    return await submit(manager, "proof", origin, key=token, payload=frozen(payload),
                        ret={"fixes": fixes} if fixes else None,
                        body=f"A proof from a session: {caption}")


async def report_acted(manager: Any, token: str, note: str = "", facts: Any = None) -> Dict[str, Any]:
    """The session says what his Approve asked is done (acted.sh / --acted): one inbound event per Approve it
    completes, each carrying that Approve's payload and ids. Decide closes it and tells him it is live, once."""
    from . import proofreview
    store = manager.store
    token = str(token or "").strip().lower()
    rec = proofreview.record_of(store, token)
    if rec is None:
        return {"id": token, "ok": False, "error": "no such proof"}
    carry_over(store)
    owed_ns = proofreview.owed_reviews(store, token)
    if not owed_ns:
        already = [int(r.get("n") or 0) for r in rec.get("reviews") or [] if r.get("acted")]
        return {"id": token, "ok": True, "changed": False, "acted": already,
                **({} if already else {"note": "no Approve on that proof is waiting to be acted on"})}
    origin = origin_of(rec.get("from"))
    note = " ".join(str(note or "").split())[:300]
    try:
        facts = proofreview.acted_facts(facts)
    except proofreview.Refused as exc:
        return {"id": token, "ok": False, "error": str(exc)}
    for n in owed_ns:
        rids = proofreview.review_outbox_ids(store, token, n)
        payload = item_of(_row(store, rids[0])).get("payload") if rids else None
        answers = dict(_answers(payload, rids[0] if rids else None), proof=token, review=n)
        await submit(manager, "acted", origin, key=f"{token}:{n}", payload=payload, answers=answers,
                     ret={"note": note, "at": time.time(), "how": "mark", **({"facts": facts} if facts else {})},
                     body=f"Acted on: {note}" if note else "Acted on")
    return {"id": token, "ok": True, "changed": True, "acted": owed_ns}


async def on_event(manager: Any, event: Dict[str, Any]) -> Optional[str]:
    """The Decide step for an event from a session (the inbox's handler for kind "session")."""
    meta = json.loads(event.get("meta_json") or "{}")
    ev = meta.get("session_event") if isinstance(meta.get("session_event"), dict) else {}
    what = ev.get("what")
    if what == "proof":
        return await _decide_proof(manager, ev, event)
    if what == "acted":
        return await _decide_acted(manager, ev, event)
    if what == "failed":
        return await _decide_failed(manager, ev, event)
    raise ValueError("session event type is missing")


async def _decide_proof(manager: Any, ev: Dict[str, Any], event: Dict[str, Any]) -> str:
    """A proof from a session: it went to his chat at the send (its Outbox row is in the payload). A proof that
    fixes an earlier one closes that one's open reviews; an Approve it completes is told to him as live, once."""
    from . import proofreview
    store = manager.store
    ret = ev.get("return") or {}
    old = str(ret.get("fixes") or "")
    new = str(((ev.get("payload") or {}).get("ids") or {}).get("proof") or "")
    if not old:
        return "done"
    owed_before = proofreview.owed_reviews(store, old)
    if not proofreview.answered_by(store, old, new):
        return "done"
    for n in owed_before:
        await _closed(manager, old, n, how="fixes", event_id=event.get("id"), note="")
    return "done"


async def _decide_acted(manager: Any, ev: Dict[str, Any], event: Dict[str, Any]) -> str:
    """The session reports that what his Approve asked is done: the review closes and he is told it is live, once."""
    from . import proofreview
    answers = ev.get("answers") or {}
    token, n = str(answers.get("proof") or ""), answers.get("review")
    ret = ev.get("return") or {}
    note = str(ret.get("note") or "")
    facts = ret.get("facts") if isinstance(ret.get("facts"), dict) else {}
    got = proofreview.mark_acted(manager.store, token, how="mark", note=note, only=int(n) if n else None, facts=facts)
    if got.get("changed"):
        proofreview.close_review(manager.store, token, int(n or 0), by=f"acted:{event.get('id')}")
        await _closed(manager, token, int(n or 0), how="mark", event_id=event.get("id"), note=note, facts=facts)
    return "done"


async def _closed(manager: Any, token: str, n: int, *, how: str, event_id: Any, note: str,
                  facts: Optional[Dict[str, Any]] = None) -> None:
    """An Approve completed: its Outbox items record it, and he is told it is live under the proof, once."""
    from . import proofreview
    store = manager.store
    now = time.time()
    for rid in proofreview.review_outbox_ids(store, token, n):
        row = _row(store, rid)
        if row is None:
            continue
        meta = _meta(row)
        item = meta.setdefault("session_item", {})
        if not item.get("acted"):
            item["acted"] = {"at": now, "how": how, "event": event_id, **({"note": note} if note else {}),
                             **({"facts": dict(facts)} if facts else {})}
            item["owed"] = False
            store.set_outbox_meta(int(rid), meta)
    words = " ".join(note.split())
    head = _done_word(store, token)
    await tell(manager, token, f"live:{n}", f"{head}: {words}" if words else f"{head}.")


def _done_word(store: Any, token: str) -> str:
    """The one word he is told when an Approve is done: Live for code, Sent or Saved as a draft for an email."""
    from . import proofreview
    action = (proofreview.record_of(store, token) or {}).get("action") or {}
    if action.get("kind") == "email":
        return "Saved as a draft" if action.get("does") == "draft" else "Sent"
    return "Live"


async def _decide_failed(manager: Any, ev: Dict[str, Any], event: Dict[str, Any]) -> str:
    """A review that could not reach its session: he is told once, with why."""
    answers = ev.get("answers") or {}
    token = str(answers.get("proof") or "")
    reason = " ".join(str((ev.get("return") or {}).get("reason") or "").split())
    origin = ev.get("origin") or {}
    from . import proofreview
    name = proofreview._sender_of(proofreview.record_of(manager.store, token) or {})    # by its work, never its name
    await tell(manager, token, f"failed:{answers.get('outbox')}",
               f"Not delivered to {name}: {reason or 'the session could not be reached'}.")
    return "done"


_BRACKETED = re.compile(r"\s*\([^()]*\)")
_RAW_ID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b|(?<![\w.])/(?:[\w.-]+/)+[\w.-]*", re.I)


def plain(text: str, *, reason: bool = False) -> str:
    """A line he reads, with none of the backend's details: no session id and no folder path, and in a failure's
    reason no bracketed detail (where it names the machine or the process). Those stay in the record the message points to (2026-12-19, the
    owner: "in the message itself i don't want to actually 'see' the ids and metadata and stuff. but it should be
    there on the backend.")."""
    text = str(text or "")
    text = _RAW_ID.sub("", _BRACKETED.sub("", text) if reason else text)
    return " ".join(text.replace(" .", ".").replace(" :", ":").split())


async def tell(manager: Any, token: str, key: str, text: str) -> Optional[int]:
    """One short line to him through the normal Outbox, as a reply under the proof; never twice for one key. Never
    an id, a machine or a path in it (`plain`)."""
    from . import localproof, proofreview
    from .manager import OWNER_THREAD
    store = manager.store
    text = plain(text, reason=key.startswith("failed:"))
    if not proofreview.first_tell(store, token, key):
        return None
    item = proofreview.record_of(store, token) or {}
    try:
        target_, mode, meta = localproof._owner_chat(manager)
    except Exception:  # noqa: BLE001
        return None
    meta.update({"_prepared_exact": True, "proof_told": token,
                 **({"telegram_reply_to": item["message_id"]} if item.get("message_id") else {})})
    try:
        result = await manager.send(target_, text, mode, meta, chat_id=OWNER_THREAD, kind="reply", hold_exempt=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[sessionloop] the line to him did not go: %s", type(exc).__name__)
        return None
    mid = str((result or {}).get("id") or "") if isinstance(result, dict) else ""
    row = None
    try:
        row = store.sent_outbox_by_provider_id(mid) if mid else None
    except Exception:  # noqa: BLE001
        row = None
    told = (row or {}).get("id")
    proofreview.told(store, token, key, told)
    return told


# --- the follow-up when an Approve is not acted on -----------------------------------------------------

def arm_owed(store: Any, token: str, n: int, after: Optional[float] = None) -> Optional[int]:
    """A follow-up due when an approved proof is still not reported acted on (kind "proof", released into the inbox)."""
    from . import goals, proofreview
    from .manager import OWNER_THREAD
    from .. import instance
    if not getattr(store, "followups_available", False):
        return None
    due = time.time() + (owed_after() if after is None else after)
    try:
        fid = goals._insert(store, "INSERT INTO followups(task_id,request_id,chat_id,requester,scopes_json,due_at,"
                                   "note,status,created_at,kind) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (0, 0, OWNER_THREAD, instance.OWNER_FIRST, "[]", due, "Approved, not reported live yet",
                             "pending", time.time(), proofreview.FOLLOWUP_KIND))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[sessionloop] the follow-up for an Approve could not be armed: %s", type(exc).__name__)
        return None
    proofreview.note_owed_followup(store, token, n, int(fid))
    return int(fid)


async def run_owed(manager: Any, row: Dict[str, Any], token: str, n: int) -> str:
    """The Decide step when the follow-up for an Approve comes due: nothing when it was acted on; otherwise remind the
    session once more, and the time after that tell him it is stuck."""
    from . import proofreview
    store = manager.store
    rec = proofreview.record_of(store, token) or {}
    review = next((r for r in rec.get("reviews") or [] if int(r.get("n") or 0) == int(n)), None)
    if review is None or not proofreview.owed(rec, review):
        store.finish_followup(int(row["id"]), "Acted on; nothing to do.")
        return "done"
    first = review.get("outbox_id")
    failed = (_row(store, first) or {}).get("status") == "failed" if first else True
    if not review.get("reminded") and not failed:
        payload = copy.deepcopy(item_of(_row(store, first)).get("payload") or {})
        add_step(payload, "reminder", followup=int(row["id"]))
        rid = queue(store, payload, why="reminder")
        _set_owed(store, rid, True)
        proofreview.note_reminder(store, token, n, rid)
        arm_owed(store, token, n)
        from . import reviewsend
        # The reminder goes in the same way the review did: sent into the session at once.
        reviewsend.start(manager, reviewsend.call_args(token, rec, review), by="reminder")
        store.finish_followup(int(row["id"]), "Reminded the session once more.")
        return "done"
    word = {"Sent": "sent", "Saved as a draft": "saved"}.get(_done_word(store, token), "live")
    said = proofreview.chosen(rec, "approve")      # "Chosen: Send" when the buttons are named by the write
    await tell(manager, token, f"stuck:{n}", f"{said}. Not {word} yet: the session has not reported it done." if said
               else f"Approved, not {word} yet: the session has not reported it done.")
    store.finish_followup(int(row["id"]), "Told him it is stuck.")
    return "done"


def _set_owed(store: Any, rid: int, owed: bool) -> None:
    row = _row(store, rid)
    if row is None:
        return
    meta = _meta(row)
    meta.setdefault("session_item", {})["owed"] = owed
    store.set_outbox_meta(int(rid), meta)


# --- Decide's outcome for a session's review: send it to the origin session -----------------------------

def queue_review(store: Any, token: str, n: int, payload: Dict[str, Any], *, owed: bool) -> int:
    rid = queue(store, payload, why="review")
    if owed:
        _set_owed(store, rid, True)
    return rid


# --- one place answers "where is my Approve" ------------------------------------------------------------

def _when(at: Any) -> Optional[float]:
    try:
        return float(at) if at not in (None, "") else None
    except (TypeError, ValueError):
        return None


def where(store: Any, token: str) -> List[Dict[str, Any]]:
    """Every review of one proof as the loop holds it: its inbox event, its Outbox item(s) on the session surface,
    the origin, and the reviewed, entered, decided, queued, sent, delivered, acted and told times."""
    from . import proofreview
    rec = proofreview.record_of(store, token) or {}
    out = []
    for review in rec.get("reviews") or []:
        n = int(review.get("n") or 0)
        fid = review.get("followup_id")
        event = store.inbox_event_by_source("timer", f"followup:{int(fid)}") if fid else None
        items = []
        for rid in proofreview.review_outbox_ids(store, token, n):
            row = _row(store, rid)
            if row is None:
                continue
            got = item_of(row)
            states = got.get("states") or []
            first = lambda s: next((_when(x.get("at")) for x in states if x.get("state") == s), None)  # noqa: E731
            items.append({"outbox_id": int(rid), "status": row.get("status"), "why": got.get("why") or "review",
                          "attempts": int(row.get("attempts") or 0), "error": row.get("last_error") or "",
                          "queued": _when(row.get("created_at")), "sent": first("sent"),
                          "delivered": _when((got.get("delivered") or {}).get("at")) or first("delivered"),
                          "failed": got.get("failed") or None, "acted": got.get("acted") or None,
                          "how": (got.get("delivered") or {}).get("how") or ""})
        steps = ((items and item_of(_row(store, items[0]["outbox_id"])).get("payload")) or review.get("payload")
                 or {}).get("steps") or []
        step_at = lambda s: next((_when(x.get("at")) for x in steps if x.get("step") == s), None)  # noqa: E731
        out.append({"proof": token, "review": n, "verdict": review.get("verdict"), "words": review.get("words") or "",
                    "origin": origin_of(rec.get("from")), "state": review.get("state"),
                    "event": ({"id": event["id"], "status": event["status"]} if event else None),
                    "reviewed": _when(review.get("at")), "entered": step_at("inbox"), "decided": step_at("decided"),
                    "items": items, "acted": review.get("acted") or None, "owed": proofreview.owed(rec, review),
                    "told": review.get("told") or rec.get("told") or None})
    return out


# --- the change-over ------------------------------------------------------------------------------------

def carry_over(store: Any) -> int:
    """Reviews of a session's proof that were decided before this code ran and have no Outbox item yet: each carried
    into one, once. Undelivered ones are queued; delivered ones are recorded as delivered (nothing is sent again); one
    whose session had ended is recorded failed with that reason, and taken again if the session runs again. An
    Approve still owed gets its follow-up. Returns how many were carried."""
    from . import proofreview
    carried = 0
    now = time.time()
    for rec in proofreview.items(store):
        token = rec.get("id")
        if not origin_of(rec.get("from")) or now - float(rec.get("at") or 0) > KEEP_DAYS * 86400:
            continue
        for review in rec.get("reviews") or []:
            if review.get("outbox_id") or review.get("state") not in ("open", "done"):
                continue
            n = int(review.get("n") or 0)
            payload = review.get("payload") or proofreview.payload_of(token, rec, review)
            payload = copy.deepcopy(payload)
            add_step(payload, "carried over")
            old = review.get("delivery") if isinstance(review.get("delivery"), dict) else {}
            owed = proofreview.owed(rec, review)
            if old.get("state") == "delivered":
                at = _when(old.get("at")) or now
                states = [{"state": "queued", "at": at}, {"state": "delivered", "at": at, "how": old.get("how") or "",
                                                         "carried": True}]
                rid = queue(store, payload, why="carried over", status="delivered", states=states)
                meta = _meta(_row(store, rid))
                meta["session_item"]["delivered"] = {"at": at, "how": old.get("how") or ""}
                if review.get("acted"):
                    meta["session_item"]["acted"] = dict(review["acted"])
                store.set_session_outbox(rid, "delivered", meta, sent_at=at)
            elif old.get("state") == "undelivered":
                reason = str(old.get("reason") or "not delivered")
                states = [{"state": "failed", "at": _when(old.get("at")) or now, "reason": reason, "carried": True}]
                rid = queue(store, payload, why="carried over", status="failed", states=states)
                meta = _meta(_row(store, rid))
                meta["session_item"].update(ended="ended" in reason, failed={"at": states[0]["at"], "reason": reason})
                store.set_session_outbox(rid, "failed", meta, error=reason)
            else:
                rid = queue(store, payload, why="carried over")
            if owed:
                _set_owed(store, rid, True)
            proofreview.note_carried(store, token, n, rid, payload)
            if owed and not review.get("owed_followups"):
                arm_owed(store, token, n)
            carried += 1
    if carried:
        logger.info("[sessionloop] carried %d review(s) into the Outbox", carried)
    return carried
