"""What an answer to an approval card decided, said in the answer's own fields, and how a no always ends.

The owner's rule (2026-12-18) for a write held for his yes: whatever he answers is an event in the inbox. A yes says
on the event that he approved it, and the call goes through the normal carry-out path. A no is written to memory and
the task ledger and the task is closed; the event's directions say that he asked to ignore it.

So every answer event (gate/cardanswer.py) carries, beside its choice:

* approved: True when he said yes to the write (yes, always, an offer, Run on held work);
* ignored: True when he said no or skip;
* directions: fixed text chosen here by code for the answer, never written by a model (DIRECTIONS).

An event without both fields is malformed and is refused (`malformed`).

A no that refuses a suggested or held task ends in one function, `record`, whichever branch of
manager.decide_request (or suggestions.decide) took it, so the branches cannot drift apart:

* nothing is carried out and the request closes (the caller has already done that);
* the task ledger gets one note, LEDGER_NOTE, the same words on every branch, and the task's state becomes
  CLOSED (the ledger's own state for a task nobody will carry on), unless another request on the same task is
  still live, when the note is written and the state is left to that request;
* memory gets one item through the one path a task's result takes (Store.add_result_note, gate/taskresult.py):
  kind "task" (gate/mempointer.py KINDS), a pointer to the request's own record, which keeps where the task came
  from; its words say what was suggested (the request's header), where it came from (labels only, never a copy of
  the arriving item), that he said no, and when. It is written in his own chat, never in the chat of the person the
  task was about.

No model is called and nothing is sent. A second call for the same request changes nothing (MARK on the request).
Approval (the other half): `approval_of` is what a yes leaves on the request's record (manager.perform_confirmed):
the event that approved it, who pressed, where and when, next to what was carried out.
"""
from __future__ import annotations

import contextvars
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

logger = logging.getLogger(__name__)

MARK = "ignored"                 # on the request's status once a no was recorded (who, where, when)
APPROVAL = "approval"            # on the request's status: the event that approved its call, and what was carried out
CLOSED = "closed"                # the task ledger's state for a task he asked to ignore
LEDGER_KIND = "ignored"          # the ledger event's kind
LIVE = ("pending", "approved", "running", "suggested", "drafting")

LEDGER_NOTE = f"{_OWNER_FIRST} asked to ignore this task. Nothing was carried out."

DIRECTIONS = {
    "approved": (f"{_OWNER_FIRST} approved exactly the named write. Carry it out as written, once, through the "
                 "normal carry-out path."),
    "ignored": (f"{_OWNER_FIRST} asked to ignore this task. Carry nothing out. Update the task ledger and memory to "
                f"say that {_OWNER_FIRST} asked to ignore it, and close the task."),
    "edit": f"{_OWNER_FIRST} asked for a change. Revise the request with his words and ask again. Carry nothing out.",
    "answer": f"{_OWNER_FIRST} answered the question. Continue with his answer. Carry out no write he has not approved.",
    "draft": f"{_OWNER_FIRST} asked for the held email to be saved to his drafts. Send nothing.",
    "code_proof": (f"{_OWNER_FIRST} asked for the build's missing proof first. Capture it and show it to him. "
                   "Merge nothing."),
}

# Choices that approve the write, and those that ignore it (gate/cardanswer.py's choice words and held-work buttons).
APPROVING = ("yes", "always", "limit_run", "limit_release", "agent_model", "code_retry", "code_update")
IGNORING = ("no", "limit_drop", "limit_drop_all", "code_skip")

# The approving answer being carried out right now (set by the answer's Decide step for the request it answers), so
# the claim of a held call can name the event that approved it. Read only for that same request.
CURRENT: "contextvars.ContextVar[Optional[Dict[str, Any]]]" = contextvars.ContextVar("approving_answer", default=None)


def fields_for(choice: Any) -> Dict[str, Any]:
    """approved, ignored and directions for an answer's choice, by code."""
    c = str(choice or "")
    if c in APPROVING or (c.startswith("o") and c[1:].isdigit()):
        return {"approved": True, "ignored": False, "directions": DIRECTIONS["approved"]}
    if c in IGNORING:
        return {"approved": False, "ignored": True, "directions": DIRECTIONS["ignored"]}
    return {"approved": False, "ignored": False, "directions": DIRECTIONS.get(c, DIRECTIONS["answer"])}


def malformed(ev: Any) -> str:
    """Why an answer event cannot be taken ("" when it can): both fields must be there, as true or false, never both
    true, and the directions must be the ones code chose for its choice."""
    if not isinstance(ev, dict):
        return "not an answer"
    if not isinstance(ev.get("approved"), bool) or not isinstance(ev.get("ignored"), bool):
        return "it says neither approved nor ignored"
    if ev["approved"] and ev["ignored"]:
        return "it says both approved and ignored"
    want = fields_for(ev.get("choice"))
    if (ev["approved"], ev["ignored"], ev.get("directions")) != (want["approved"], want["ignored"], want["directions"]):
        return "its fields do not match its choice"
    return ""


# -- a yes: the approving event on the request's record -------------------------------------------------------------

def answering_event(ev: Dict[str, Any], key: str, event_id: Any = None) -> Dict[str, Any]:
    """The answer event being carried out, as the request's record names it: its key, its inbox row, who pressed,
    where and when, and what it decided."""
    origin = ev.get("origin") or {}
    return {"request_id": int(ev.get("request_id") or 0), "event": str(key or ""),
            **({"inbox_event": int(event_id)} if event_id else {}),
            "by": str(origin.get("by") or ""), "surface": str(origin.get("surface") or ""),
            "pressed_at": origin.get("pressed_at"), "choice": str(ev.get("choice") or ""),
            "approved": bool(ev.get("approved")), "ignored": bool(ev.get("ignored"))}


def _current(req: Any) -> Optional[Dict[str, Any]]:
    got = CURRENT.get()
    return got if got and int(got.get("request_id") or 0) == int(req.id) else None


def approval_of(req: Any, actor: str, source: str) -> Dict[str, Any]:
    """What a yes on this request leaves on its record at the claim: the answer event that approved it when one is
    being carried out for this request, else who said yes and where (a typed yes has no event)."""
    got = _current(req)
    if got and got.get("approved"):
        return {**got, "at": time.time()}
    return {"request_id": int(req.id), "event": "", "by": str(actor or ""), "surface": str(source or ""),
            "at": time.time()}


def note_approval(store: Any, req: Any, actor: str, source: str) -> None:
    """At the claim of a held call (pending -> approved): the approval on the request's record. Never raises."""
    try:
        fresh = store.get_request(int(req.id)) or req
        status = dict(fresh.status or {})
        status[APPROVAL] = approval_of(req, actor, source)
        store.set_state(int(req.id), fresh.state, status=status)
    except Exception as exc:  # noqa: BLE001 - the yes still goes through
        logger.warning("[answer] #%s its approval could not be noted: %s", getattr(req, "id", "?"), type(exc).__name__)


def carried_out(store: Any, req: Any, call: Dict[str, Any], status: Dict[str, Any]) -> Dict[str, Any]:
    """The request's approval with what was carried out beside it (manager.perform_confirmed's final status)."""
    from . import sendpress
    try:
        fresh = store.get_request(int(req.id)) or req
        approval = dict((fresh.status or {}).get(APPROVAL) or (getattr(req, "status", None) or {}).get(APPROVAL) or {})
    except Exception:  # noqa: BLE001
        approval = {}
    if not approval or not call or not call.get("tool"):
        return status
    approval["carried_out"] = {"tool": str(call.get("tool") or ""),
                               "fingerprint": sendpress.fingerprint(str(call.get("tool")), call.get("args") or {}),
                               "ok": bool(status.get("ok")), "at": time.time()}
    return {**status, APPROVAL: approval}


# -- a no: one ending ------------------------------------------------------------------------------------------------

def _iso(at: float) -> str:
    return datetime.fromtimestamp(float(at), tz=timezone.utc).isoformat(timespec="seconds")


def origin_label(req: Any) -> str:
    """Where the task came from, as a person reads it: its source, who and its header. Never its words, never an
    identifier."""
    from . import ownertext
    status = getattr(req, "status", None) or {}
    p = status.get("prepare") if isinstance(status.get("prepare"), dict) else {}
    item = p.get("item") if isinstance(p.get("item"), dict) else {}
    source = str(status.get("feed_source") or "")
    if item:
        try:
            from .prepare import item_who
            who = item_who(item, source)
        except Exception:  # noqa: BLE001
            who = ""
        head = ownertext.one_line(str(item.get("subject") or item.get("title") or item.get("name") or ""), 120)
        bits = [f"{source or 'an'} item".strip()]
        if who:
            bits.append(f"from {who}")
        if head:
            bits.append(f'"{head}"')
        return " ".join(bits)
    if status.get("suggestion_id"):
        return "a suggestion"
    if getattr(req, "schedule_id", None):
        return "a scheduled task"
    who = ownertext.one_line(str(getattr(req, "sender_name", "") or ""), 80)
    mode = str(getattr(req, "mode", "") or "")
    return " ".join(x for x in (f"a {mode} message" if mode else "a message", f"from {who}" if who else "") if x)


def result_text(req: Any, source: str, at: float) -> str:
    """The memory item's words: that he said no, what was suggested, where it came from, where he answered and when."""
    from . import ownertext
    head = ownertext.one_line(str(getattr(req, "summary", "") or ""), 160)
    lines = [LEDGER_NOTE, f"Suggested: {head}" if head else "", f"From: {origin_label(req)}",
             f"Answered: no, {('on ' + source + ', ') if source else ''}{_iso(at)}"]
    return "\n".join(x for x in lines if x)


def _task_live_elsewhere(store: Any, req: Any, tid: int) -> bool:
    if getattr(req, "schedule_id", None):
        return True              # a schedule's task goes on with its next run (as manager.perform_confirmed keeps it)
    finder = getattr(store, "console_task_requests", None)
    if not callable(finder):
        return True              # cannot tell: the state is left alone, the note is still written
    try:
        others = (finder([tid]) or {}).get(int(tid)) or []
    except Exception:  # noqa: BLE001
        return True
    return any(int(o.id) != int(req.id) and str(o.state) in LIVE for o in others)


def record(manager: Any, req: Any, *, actor: str = _OWNER_FIRST, source: str = "") -> bool:
    """He said no to a suggested or held task: the ledger note, the task closed, one memory item. Once per request;
    no model, nothing sent. True when this call recorded it."""
    store = manager.store
    fresh = store.get_request(int(req.id)) or req
    status = dict(fresh.status or {})
    if status.get(MARK):
        return False
    now = time.time()
    got = _current(req)
    status[MARK] = {"by": str(actor or ""), "surface": str(source or ""), "at": now,
                    "event": str(got.get("event") or "") if got and got.get("ignored") else ""}
    words = result_text(fresh, source, now)
    status["summary"] = words              # the request's own record keeps it: memory points here (taskresult)
    store.set_state(int(req.id), fresh.state, status=status)
    fresh = store.get_request(int(req.id)) or fresh
    try:
        tid = store.task_id_for_request(int(req.id))
        if tid:
            state = None if _task_live_elsewhere(store, fresh, int(tid)) else CLOSED
            store.task_event(int(tid), LEDGER_KIND, LEDGER_NOTE, chat_id=fresh.chat_id, request_id=int(req.id),
                             state=state)
    except Exception as exc:  # noqa: BLE001 - memory is still written
        logger.warning("[gate] #%s the ignored task's ledger note failed: %s", req.id, type(exc).__name__)
    try:
        from .manager import OWNER_THREAD, _store_result_note
        from . import ownertext
        head = ownertext.one_line(str(fresh.summary or ""), 160)
        _store_result_note(store, OWNER_THREAD, f"Task #{int(req.id)} ignored: {head}\nResult:\n{words}")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[gate] #%s the ignored task's memory item failed: %s", req.id, type(exc).__name__)
    logger.info("[gate] #%s %s asked to ignore it: ledger and memory updated", req.id, actor)
    return True
