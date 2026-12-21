"""What a follow-up timer is doing right now, derived from its record when it is read, and the console's live
updates for timers.

A follow-up (the followups table) stores a status that is bookkeeping for the timer loop: "pending" means set
and not fired yet, "fired" means its time came, then "failed" or "cancelled". None of those words is for a
person: "pending" is not "waiting on you" (the owner, 2026-12-21: three follow-ups he had approved read
"Waiting on you"). followup_status() is the one place a follow-up's shown state is worked out; the console
shows its label and nothing else.

The one state that waits on the owner is a fired follow-up whose run stopped for his yes: its row carries the
run's request id so the page can offer the answer there.

on_change() turns the store's change notices for schedules, follow-ups, requests and inbox events
(Store.notify_change, kinds "schedule", "followup", "request" and "inbox") into the console's event stream
("schedules.changed", "followups.changed", "request.state_changed", "inbox.changed"), so a schedule approved in
Telegram, a timer that fires, or a run that starts, stops for his yes or ends reads right on an open page with no
reload. Before this, "request.state_changed" was told only
when he answered in the console or on a card, so a run that finished left every page showing it running.
"""

from __future__ import annotations

import asyncio
import re
import threading
import time
from typing import Any, Dict, Optional, Set

from . import events

FOLLOWUP_LABELS = {
    "scheduled": "Scheduled",
    "due": "Due now",
    "running": "Running",
    "waiting": "Waiting on you",
    "done": "Done",
    "declined": "Declined",
    "failed": "Failed",
    "cancelled": "Cancelled",
}

# The state a follow-up's run request is in, as the follow-up's own state.
_RUN_STATES = {
    "pending": "waiting", "approved": "running", "queued": "running", "running": "running",
    "failed": "failed", "interrupted": "failed", "rejected": "declined", "cancelled": "declined",
}


def followup_status(row: Dict[str, Any], run: Optional[Dict[str, Any]] = None,
                    now: Optional[float] = None) -> Dict[str, Any]:
    """{"state", "label", "at", "request_id", "reason"} for one follow-up row. `run` is the request the
    follow-up started when it fired ({"id", "state"}), if any. `at` is the time the row shows at its right:
    when it fires for one not fired yet, else when it fired."""
    now = time.time() if now is None else float(now)
    status = str(row.get("status") or "")
    due = row.get("due_at")
    fired = row.get("fired_at")
    request_id = None
    reason = ""
    if status == "pending":
        state = "scheduled" if due is None or float(due) > now else "due"
    elif status == "cancelled":
        state = "cancelled"
    elif status == "failed":
        state, reason = "failed", str(row.get("result") or "")
    else:
        run_state = str((run or {}).get("state") or "")
        if run_state.startswith("waiting_"):
            run_state = "pending"
        state = _RUN_STATES.get(run_state, "done")
        if state == "waiting":
            request_id = (run or {}).get("id")
        if state == "failed":
            reason = str(row.get("result") or "")
    at = due if state in ("scheduled", "due") else (fired or due)
    return {"state": state, "label": FOLLOWUP_LABELS[state], "at": at, "request_id": request_id, "reason": reason}


# The words a follow-up will post, when its note spells them out: the text after "exactly this text:" (or
# "this text:"), else the last quoted sentence of three words or more. Nothing is made up: no such words in
# the note, no message, and the page shows the note itself.
_EXACT = re.compile(r"\b(?:exactly\s+)?this\s+text\s*:\s*", re.I)
_QUOTED = re.compile(r"[\"\u201c]([^\"\u201c\u201d]{12,}?)[\"\u201d]")


def followup_message(note: str) -> str:
    text = str(note or "").strip()
    hit = _EXACT.search(text)
    if hit:
        return text[hit.end():].strip()
    quoted = [q.strip() for q in _QUOTED.findall(text) if len(q.split()) >= 3]
    return quoted[-1] if quoted else ""


EVENTS = {"schedule": "schedules.changed", "followup": "followups.changed", "request": "request.state_changed"}

# An inbox event that arrived or changed state (Store.insert_inbox_event, claim, finish, requeue, recovery, a message
# joining a running request): "inbox.changed", so the Event inbox page re-reads with no timer. An event is told up to
# three times in a second (arrived, taken, finished) and a feed or a restart brings many at once, so the hints of a
# short burst are told as one, naming the events that moved ({"ids": [...]}; 0 for "several, re-read them all").
INBOX_EVENT = "inbox.changed"
INBOX_COALESCE_S = 0.3
_inbox_lock = threading.Lock()
_inbox_ids: Set[int] = set()
_inbox_armed = False
_inbox_armed_at = 0.0


def _inbox_flush() -> None:
    global _inbox_armed
    with _inbox_lock:
        ids = sorted(_inbox_ids)
        _inbox_ids.clear()
        _inbox_armed = False
    events.publish(INBOX_EVENT, {"ids": ids[-50:]})


def inbox_changed(event_id: int) -> None:
    """Tell the console an inbox event moved, folded with the others of the next INBOX_COALESCE_S seconds.
    From the loop's thread or a worker thread; with no stream ever opened there is no one to tell."""
    global _inbox_armed, _inbox_armed_at
    try:
        loop = asyncio.get_running_loop()
        here = True
    except RuntimeError:
        loop, here = events._LOOP, False
    if loop is None or loop.is_closed() or not loop.is_running():
        return
    with _inbox_lock:
        _inbox_ids.add(int(event_id))
        # Armed and not yet told: the hint already on its way carries this one too. One armed on a loop that has
        # since stopped never fires; after a few windows it is armed again.
        if _inbox_armed and time.monotonic() - _inbox_armed_at < INBOX_COALESCE_S * 10:
            return
        _inbox_armed, _inbox_armed_at = True, time.monotonic()
    if here:
        loop.call_later(INBOX_COALESCE_S, _inbox_flush)
    else:
        loop.call_soon_threadsafe(loop.call_later, INBOX_COALESCE_S, _inbox_flush)


def on_change(store: Any, kind: str, key: Any) -> None:
    """Store.CHANGE_LISTENERS: a schedule, a follow-up, a request or an inbox event changed (made, approved,
    edited, fired, arrived, finished, cancelled): the console hears which, and re-reads it."""
    if kind == "inbox":
        try:
            inbox_changed(int(key or 0))
        except (TypeError, ValueError):
            inbox_changed(0)
        return
    name = EVENTS.get(kind)
    if name is None:
        return
    try:
        ident = int(key)
    except (TypeError, ValueError):
        ident = 0
    events.publish_soon(name, {"id": ident})


def listen() -> None:
    from ..gate.store import Store
    if on_change not in Store.CHANGE_LISTENERS:
        Store.CHANGE_LISTENERS.append(on_change)
