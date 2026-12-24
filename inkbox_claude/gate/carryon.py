"""Work survives a restart: every request that was under way when the service stopped carries on as itself.

The miss (2026-12-23). A deploy restarted the service. Two steps of a goal that had been made ready and never started
were set to failed, "interrupted by a restart", and nothing tried them again; a run cut off mid-way was failed the same
way and its owner was handed a Try again button. A restart is not a failure of the work, so it never ends any.

What happens to each request at start-up is decided in one place (`after_restart`), from its stored record alone, so the check
run before a deploy (scripts/restart_check.py, `disturbed`) gives the same answer the start-up will:

* waiting on a card or a question: nothing is touched. Its state, its held call and its saved session are on disk, and
  its buttons work as before.
* RUN, a run cut off mid-way: it goes on in its own saved session, from where it stopped (the session is noted on the
  request the moment it opens: LIVE_SESSION). With no session left it starts over when it had changed nothing, else it
  waits on his Keep going or Stop here (STUCK).
* CALL, a held call he approved whose carrying out had not begun: it is carried out now, once.
* REPEAT, an approved call cut off while it was being carried out that is safe to do again: a merge (one already merged
  is found merged), an agent run (its own session is picked up), a read.
* CARD, an approved write cut off while it was being carried out, where nobody can tell whether it happened: never
  done twice. Its card is open again for a fresh press, and he is told so in one line.
* STEP, a goal's step made ready and never started: its goal's Decide step takes it now.
* others are carried by their own part of the system: the inbox (an event still queued), a prepared item
  (prepare.recover), a coding session (codework.resume), the usage limit (limithold).

Late (2026-12-14: requests held for hours were answered in a group hours later). Work goes on by itself, but nothing it
writes reaches another person or a group when the ask is older than limithold.ALONE_SECONDS: `late` is read where every
message leaves (manager._send) and where a rule would send without a card (manager._send_rule), and the message comes
back to the owner as a card instead.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

logger = logging.getLogger(__name__)

KEY = "carried_on"              # on the request's status: when it was carried on, and when it was asked
LIVE_SESSION = "live_session"   # on the request's status: the session its run is in, noted when it opens (executor)
CARRYING = "carrying_out"       # on the request's status while its approved call is being carried out (manager)
QUIET = "caller_delivers"       # on the request's status: whoever started the run delivers its result, not the run

INBOX, PREPARED, LIMIT, CODE = "inbox", "prepared", "limit", "code"
RUN, OVER, CALL, REPEAT, CARD, STEP = "run", "over", "call", "repeat", "card", "step"
SCHEDULE, SCHEDULE_ENDS, FOLLOWUP, REPLIED, STUCK = "schedule", "schedule ends", "followup", "replied", "stuck"
SENT = "sent"

# A run that takes the service down with it is not started straight away for ever: after this many starts in an hour
# the next one waits.
SOON_MAX, SOON_WAIT_S = 3, 600.0

# A run that died without a result (a crash, an API error, a time limit on work the system started) is tried again by
# itself, this many runs in all, with a longer wait each time. Nobody hears of it before the last one.
TRIES = 3
WAITS = (20.0, 90.0)
TRIED = "tries"                 # on the request's status: how many runs it has had
_pause = asyncio.sleep          # (tests swap it)
DIED = ("The last run of this stopped on an error before it finished. Go on from where it stopped and finish it. Do not "
        "do a finished step again. Before you make a change again, check whether it already took effect, and never send "
        "again a message that already went out.")

GO_ON = ("The service restarted while you were working on this. Go on from where you stopped and finish it. Do not do a "
         "finished step again. Before you make a change again, check whether it already took effect, and never send "
         "again a message that already went out.")
CUT_OFF = ("A restart cut me off while I was doing this, and I can't tell whether it went through. Nothing more was "
           "done, and its card is open again.")


# -- what is known about one request -----------------------------------------------------------------------------

def _status(req: Any) -> Dict[str, Any]:
    st = getattr(req, "status", None)
    return st if isinstance(st, dict) else {}


def session_file(session_id: str) -> str:
    """The saved session's file, or ""."""
    if not session_id or "/" in str(session_id):
        return ""
    base = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "projects")
    try:
        return next((path for path in (os.path.join(base, d, f"{session_id}.jsonl") for d in os.listdir(base))
                     if os.path.isfile(path)), "")
    except OSError:
        return ""


def _answered_in_session(session_id: str, tool_use_id: str) -> bool:
    """Whether the saved session holds the result of this held call: it was carried out before the cut."""
    path = session_file(session_id)
    if not path or not tool_use_id:
        return False
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return any('"tool_result"' in line and tool_use_id in line for line in fh)
    except OSError:
        return False


def _session_of(req: Any) -> str:
    """The session a cut-off run can go on in: the one it was in, when its file is there and is not parked on a call
    nobody answered."""
    from .executor import session_parked_on_deferred
    sid = str(_status(req).get(LIVE_SESSION) or "")
    return sid if sid and session_file(sid) and not session_parked_on_deferred(sid) else ""


def _inside(confirm: Dict[str, Any]) -> bool:
    """The held call is the owner's own work: a merge, an agent run or a read. Nothing it does reaches a person."""
    from . import codework, toolclass, workactions
    tool = str((confirm or {}).get("tool") or "")
    if tool in (codework.MERGE_TOOL, workactions.START_AGENT):
        return True
    try:
        return bool(tool) and bool(toolclass.class_of(tool, (confirm or {}).get("args") or {}).read)
    except Exception:  # noqa: BLE001 - unknown: treated as a write
        return False


def _went_out(store: Any, req: Any) -> bool:
    """A held message he approved whose send the outbox has: it left, or it leaves as soon as its channel answers."""
    held = _status(req).get("held_message") or {}
    text = str(held.get("text") or "").strip()
    try:
        for row in store.outbox_to_since([str(held.get("target") or "")], float(req.updated_at or 0) - 1):
            full = store.get_outbox(int(row["id"])) or {}
            if text and str(full.get("text") or "").strip() == text and full.get("status") in ("sent", "delivered", "queued"):
                return True
    except Exception as exc:  # noqa: BLE001 - unknown: he is asked again, it is never sent twice
        logger.warning("[carry on] #%s the outbox could not be read: %s", req.id, type(exc).__name__)
    return False


def note_quiet(store: Any, req: Any, notify: bool) -> None:
    """Who delivers this run's result, kept on the request: a run whose caller does it (QUIET) is carried on the same
    way, never with a message of its own."""
    st = _status(req)
    if bool(st.get(QUIET)) == (not notify) or getattr(req, "mode", "") == "voice":
        return
    try:
        store.put_status(req.id, QUIET, True if not notify else None)
    except Exception:  # noqa: BLE001 - never keeps a run from starting
        logger.debug("[carry on] #%s how it answers could not be noted", getattr(req, "id", "?"), exc_info=True)


def asked_at(req: Any) -> float:
    """When he last asked for this work: the message, his later yes, or his later answer."""
    st = _status(req)
    times = [float(getattr(req, "created_at", 0) or 0), float((st.get("approval") or {}).get("at") or 0),
             float((st.get(KEY) or {}).get("asked_at") or 0)]
    if st.get("deferred_decision"):
        times.append(float(st.get("started_at") or 0) if req.state == "running" else float(req.updated_at or 0))
    return max(times)


def old(req: Any, now: Optional[float] = None) -> bool:
    from . import limithold
    return (time.time() if now is None else now) - asked_at(req) > limithold.ALONE_SECONDS


def late(req: Any, now: Optional[float] = None) -> bool:
    """A request that was carried on and whose ask is older than the time held work may still go out by itself:
    nothing it writes reaches anyone but the owner without his yes."""
    return bool(_status(req).get(KEY)) and old(req, now)


# -- what a restart does to it -----------------------------------------------------------------------------------

def refs(store: Any) -> Dict[str, set]:
    """What the event inbox still holds, or already answered, read once for `after_restart`."""
    replied_requests, replied_followups = store.replied_timer_refs()
    return {"requests": store.active_timer_request_ids(), "followups": store.active_timer_followup_ids(),
            "replied": replied_requests, "replied_followups": replied_followups}


def after_restart(store: Any, req: Any, held: Dict[str, set], *, mine: Optional[Callable[[str], bool]] = None,
         coding: Optional[Callable[[int], bool]] = None) -> str:
    """What the start-up does with a request found approved or running. Reads only."""
    from . import limithold
    st = _status(req)
    confirm = st.get("confirm") or {}
    if req.id in held["requests"]:
        return INBOX
    if st.get("held_message"):
        return SENT if _went_out(store, req) else CARD
    if "prepare" in st:
        from . import schoolwork
        cut = st.get(CARRYING) and req.state == "running" and confirm.get("tool") != schoolwork.SUBMIT_TOOL
        return CARD if cut and not _inside(confirm) else PREPARED
    if st.get("quota_probe"):
        return LIMIT
    if st.get("followup_id"):
        done = req.id in held["replied"] or st["followup_id"] in held["replied_followups"]
        return REPLIED if done else FOLLOWUP
    if st.get(CARRYING) and req.state == "running":
        return REPEAT if _inside(confirm) else CARD
    decision, deferred = st.get("deferred_decision") or {}, st.get("deferred") or {}
    if decision:
        if (req.state == "running" and decision.get("allow") and deferred.get("kind") in ("send", "destructive")
                and not _answered_in_session(deferred.get("session_id") or "", deferred.get("id") or "")):
            return CARD         # the write he approved may or may not have been made
        if req.state == "approved" and decision.get("allow") and deferred.get("kind") == "send" and old(req):
            return CARD
        return RUN
    if req.state == "approved" and confirm.get("tool"):
        return CALL if _inside(confirm) or not old(req) else CARD
    if req.schedule_id:
        if req.id in held["replied"]:
            return REPLIED
        sched = store.get_schedule(req.schedule_id)
        his = sched is None or (mine or (lambda chat: chat == "owner"))(str(getattr(sched, "chat_id", "") or ""))
        return SCHEDULE_ENDS if limithold.wrote(st) or (old(req) and not his) else SCHEDULE
    if req.id in held["replied"]:
        return REPLIED
    if st.get("goal_event") and req.state == "approved" and not st.get("started_at"):
        return STEP
    code = st.get("code") or {}
    if req.state == "approved" and (coding(req.id) if coding else code.get("state") in ("running", "revising")):
        return CODE
    if limithold.wrote(st) and not _session_of(req) and not st.get("goal_event"):
        return STUCK            # it changed something and its session is gone: never started over by itself
    return RUN if _session_of(req) or not st.get("tool_calls") else OVER


WHY = {CARD: "an approved write is being carried out right now",
       SCHEDULE_ENDS: "a timer's run has already made a change, or would answer others late",
       STUCK: "it has changed something and its session cannot be picked up"}


def under_way(store: Any) -> List[Any]:
    return store.requests_in_state("running") + store.requests_in_state("approved")


def disturbed(store: Any) -> List[Tuple[Any, str]]:
    """The requests a restart at this moment would not simply carry on, each with why."""
    held = refs(store)
    out = []
    for req in under_way(store):
        what = after_restart(store, req, held)
        if what not in WHY and _status(req).get(CARRYING) and req.state == "running" and not _inside(
                _status(req).get("confirm") or {}):
            what = CARD
        if what in WHY:
            out.append((req, WHY[what]))
    return out


# -- carrying on ------------------------------------------------------------------------------------------------

def _spawn(manager: Any, coro: Any, rid: int) -> None:
    tasks = manager.__dict__.setdefault("_carry_tasks", set())
    task = asyncio.create_task(coro, name=f"carry-on-{rid}")
    tasks.add(task)
    task.add_done_callback(tasks.discard)


def _mark(req: Any, st: Dict[str, Any]) -> float:
    """Note on the status that this request was carried on. Returns how long to wait before it starts again."""
    now = time.time()
    rec = st.get(KEY) or {}
    at = [t for t in rec.get("at") or [] if now - float(t) < 3600.0]
    st[KEY] = {"at": [*at, now], "asked_at": asked_at(req)}
    return SOON_WAIT_S if len(at) >= SOON_MAX else 0.0


async def recover(manager: Any) -> None:
    """At start-up, before anything new is taken: every request the last process left under way. Never raises."""
    from . import codework
    store = manager.store
    held = refs(store)

    def mine(chat: str) -> bool:
        from .manager import OWNER_THREAD
        return chat == OWNER_THREAD or bool(manager._is_owner_target(chat, {}))

    for found in under_way(store):
        req = store.get_request(found.id) or found
        if req.state not in ("running", "approved"):
            continue
        try:
            what = after_restart(store, req, held, mine=mine, coding=codework.busy)
            await _carry(manager, req, what)
            logger.info("[carry on] #%s (%s) after a restart: %s", req.id, req.state, what)
        except Exception:  # noqa: BLE001 - one request never keeps the others from going on
            logger.exception("[carry on] #%s could not be carried on", req.id)
    await _cards_cut_off(manager)


async def _cards_cut_off(manager: Any) -> None:
    """A call that was held just before the restart and whose card had not gone out yet: the check every run ends with
    (gate/yescheck.py) puts it to him. An older one is left alone, it was not this restart."""
    from . import limithold, yescheck
    store, since = manager.store, time.time() - limithold.ALONE_SECONDS
    for req in store.requests_in_state("waiting") + store.requests_in_state("pending"):
        if (float(req.updated_at or 0) >= since and (_status(req).get("confirm") or {}).get("tool")
                and yescheck.asked(manager, req.id) is False):
            logger.info("[carry on] #%s was held and its card had not gone out", req.id)
            await yescheck.at_run_end(manager, req.id)


async def _carry(manager: Any, req: Any, what: str) -> None:
    store = manager.store
    if what in (INBOX, CODE):
        return
    if what == PREPARED:
        from . import prepare
        await prepare.recover(manager, req)
    elif what == LIMIT:
        status = dict(req.status)
        status.pop("quota_probe", None)
        status.update(hold_reason="usage limit", held_at=req.created_at,
                      held_reset=manager.executor.quota_state().get("reset_time") or "")
        store.set_state(req.id, "pending", status=status)
    elif what == FOLLOWUP:
        # The timer runs its follow-up again: from the inbox, or, when no event holds it, as a due timer. This partial
        # request gives way to that one; it did not fail.
        store.set_state(req.id, "cancelled", status={**_status(req), "superseded": True})
        store.reopen_followup(int(_status(req)["followup_id"]))
    elif what == REPLIED:
        store.set_state(req.id, "done", status={**_status(req), "ok": True, "summary": "Replied before a restart."})
        if req.schedule_id:
            await manager.schedules.interrupted(req, already_replied=True)
        elif _status(req).get("followup_id"):
            store.finish_followup(int(_status(req)["followup_id"]), "Replied before a restart.")
    elif what == SENT:
        held_message = _status(req).get("held_message") or {}
        store.set_state(req.id, "done", status={**_status(req), "sent_by": "carried on after a restart"})
        manager._finish_waiting_origin(held_message)
    elif what == STEP:
        from . import goalwork
        await goalwork.on_event(manager, {"origin": goalwork.ORIGIN, "goal_id": goalwork.goal_of(req),
                                          "request_id": int(req.id), "what": req.summary})
    elif what in (CALL, REPEAT):
        await _do_call(manager, req, again=what == REPEAT)
    elif what == CARD:
        await back_on_card(manager, req)
    elif what == SCHEDULE_ENDS:
        store.set_state(req.id, "cancelled", status={**_status(req), "superseded": True})
        await manager.schedules.interrupted(req, refire=False)
    elif what == STUCK:
        await _stuck(manager, req)
    else:
        await _go_on(manager, req, what)


async def _do_call(manager: Any, req: Any, *, again: bool) -> None:
    """Carry out the call he approved. Claimed here, before the answers in the inbox are taken, so a press that is
    replayed after the restart finds it already under way."""
    from .manager import call_claims_itself
    store = manager.store
    st = dict(_status(req))
    wait = _mark(req, st)
    st.pop(CARRYING, None)
    own = call_claims_itself(st.get("confirm") or {})
    store.set_state(req.id, "approved" if own else "running", status=st)
    if again and own:
        logger.info("[carry on] #%s its approved call was cut off and is safe to do again", req.id)

    async def go() -> None:
        await _pause(wait)
        await manager.perform_confirmed(store.get_request(req.id) or req)
    _spawn(manager, go(), req.id)


async def back_on_card(manager: Any, req: Any) -> None:
    """An approved write that was cut off: open again on its card, never carried out by itself."""
    from . import askcard, prepare
    store = manager.store
    st = dict(_status(req))
    for key in (CARRYING, "deferred_decision", "approval"):
        st.pop(key, None)
    store.set_state(req.id, "pending", status=st)
    if "prepare" in st:
        prepare.record(store, req.id, "pending")
    manager.task_note(req, "request", f"A restart cut off the approved call; waiting on {_OWNER_FIRST} again.",
                      state="open")
    fresh = store.get_request(req.id) or req
    if st.get("held_message"):
        from .manager import held_message_card
        await manager.send_to_approver(CUT_OFF, about=fresh)
        await manager.send_to_approver(held_message_card(st["held_message"]), kind="approval", ask=req.id)
        return
    try:
        shown = await askcard.rerender(manager, int(req.id))
    except Exception as exc:  # noqa: BLE001 - he is told either way
        logger.warning("[carry on] #%s its card could not be laid out again: %s", req.id, type(exc).__name__)
        shown = {"error": "not laid out"}
    await manager.send_to_approver(CUT_OFF, about=fresh)
    if shown.get("error"):
        # No card of it stands in his chat to press: a new one.
        await manager.ask_confirmation(fresh, dict(fresh.status or {}))


async def _stuck(manager: Any, req: Any) -> None:
    """It had changed something and its session is gone: starting it over could do that twice, so it waits on his Keep
    going or Stop here (gate/steplimit.py). It did not fail."""
    from . import steplimit
    await steplimit.hold(manager, req, {**_status(req), "step_limit": steplimit.CUT, "session_id": ""})


async def prepared(manager: Any, req: Any) -> None:
    """A prepared item's run that was cut off: it only reads and holds, so it goes on, or starts over."""
    await _go_on(manager, req, RUN)


async def _go_on(manager: Any, req: Any, what: str, *, wait: float = 0.0) -> None:
    """The run itself, again: in its own session when there is one."""
    store = manager.store
    st = dict(_status(req))
    wait = max(wait, _mark(req, st))
    decision, deferred = st.get("deferred_decision") or {}, st.get("deferred") or {}
    words, session = "", None
    if decision:
        session = str(deferred.get("session_id") or "")
        if req.state == "running" and _answered_in_session(session, str(deferred.get("id") or "")):
            # What he decided reached the run before the cut: it only goes on.
            session = _session_of(req) or session
            for key in ("deferred", "deferred_decision", "confirm"):
                st.pop(key, None)
            words = GO_ON
        else:
            words = "continue"
    elif what != SCHEDULE and not st.get("feed_source"):
        # (A timer's run and work the system started itself are never opened in a saved session: from their own prompt.)
        session = _session_of(req) or None
        words = GO_ON if session else ""
    for key in ("running", "timed_out", "final_status", "summary", "raw", "error", "ok"):
        st.pop(key, None)
    store.set_state(req.id, "approved", status=st)
    quiet = bool(st.get(QUIET) or st.get("goal_event") or "prepare" in st)

    async def go() -> None:
        await _pause(wait)
        fresh = store.get_request(req.id) or req
        if fresh.state != "approved":
            return
        if fresh.schedule_id:
            await manager.schedules._run_fired(fresh)
        elif words:
            await manager.execute(fresh, notify=not quiet, continuation=words, resume_session=session)
        else:
            await manager.execute(fresh, notify=not quiet)
    _spawn(manager, go(), req.id)


async def start_over(manager: Any, req: Any, context: str, status: Dict[str, Any]) -> Dict[str, Any]:
    """The session a carried-on run was to go on in could not be opened: the run starts over from its request, unless
    it had already changed something (then it waits on his Keep going or Stop here; a goal's step holds every write for
    his yes, so it simply starts over)."""
    from . import limithold
    fresh = manager.store.get_request(req.id) or req
    if limithold.wrote(_status(fresh)) and not _status(fresh).get("goal_event"):
        from . import steplimit
        return {**_status(fresh), "resume_failed": False, "ok": False, "step_limit": steplimit.CUT, "session_id": ""}
    logger.warning("[carry on] #%s its session could not be opened again; it starts over", req.id)
    try:
        key = manager.executor._session_key(req)
        if key is not None:
            manager.executor._sessions.pop(key, None)
            manager.store.drop_session(key)
    except Exception:  # noqa: BLE001 - a start with no saved session
        logger.debug("[carry on] #%s no saved session to drop", req.id, exc_info=True)
    return await manager.executor.run(fresh, context=context, model=await manager._pick_model(fresh),
                                      from_owner=_from_owner(manager, fresh), resume_session="")


def _from_owner(manager: Any, req: Any) -> bool:
    from .manager import _owner_request
    return _owner_request(manager, req)


# -- a run that died --------------------------------------------------------------------------------------------

def died(req: Any, status: Dict[str, Any]) -> bool:
    """The run ended with no result of its own, and nothing else decides what becomes of it (a held call, a question,
    the usage limit). A live call is not kept waiting for another run."""
    from . import wording
    return (bool(status.get("died")) and not status.get("ok") and getattr(req, "mode", "") != "voice"
            and not any(status.get(k) for k in ("running", "confirm", "deferred", "access_request", "quota_error",
                                                "quota_fallback", "step_limit", "resume_failed"))
            and not wording.is_usage_limit_failure(status))


def _next_run(manager: Any, req: Any, status: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """How the next run starts: (words, session) to go on in its session, ("", "") to start over, or None when neither
    is safe (it had changed something and its session is gone, or nobody can tell whether an approved write was made)."""
    from . import limithold
    store = manager.store
    st = _status(req)
    decision, deferred = st.get("deferred_decision") or {}, st.get("deferred") or {}
    if decision:
        if not _answered_in_session(str(deferred.get("session_id") or ""), str(deferred.get("id") or "")):
            return None
        store.set_state(req.id, "running", status={k: v for k, v in st.items() if k not in (
            "deferred", "deferred_decision", "confirm")})
    if not req.schedule_id and not st.get("feed_source"):
        sid = str(status.get("session_id") or "")
        sid = sid if sid and session_file(sid) else _session_of(req)
        if sid:
            return DIED, sid
    wrote = limithold.wrote({**st, "tool_calls": [*(st.get("tool_calls") or []), *(status.get("tool_calls") or [])]})
    return None if wrote and not st.get("goal_event") else ("", "")


async def try_again(manager: Any, req: Any, context: str, status: Dict[str, Any]) -> Dict[str, Any]:
    """The status of the first run that does not die, or of the last one. The request stays running meanwhile, so a
    restart in between carries it on like any other."""
    from . import runguard
    store = manager.store
    while died(req, status):
        fresh = store.get_request(req.id) or req
        n = max(1, int(_status(fresh).get(TRIED) or 1))
        if n >= TRIES:
            return {**status, TRIED: n}
        how = _next_run(manager, fresh, status)
        if how is None:
            return {**status, TRIED: n}
        wait = WAITS[min(n - 1, len(WAITS) - 1)]
        logger.warning("[carry on] #%s died without a result (%s); run %d of %d in %.0f s", req.id,
                       str(status.get("error") or "time limit")[:160], n + 1, TRIES, wait)
        store.put_status(req.id, TRIED, n + 1)
        await _pause(wait)
        if runguard.is_cancelled(req.id):
            return status
        fresh = store.get_request(req.id) or fresh
        words, session = how
        status = await manager._run_executor(fresh, context, continuation=words, resume_session=session or None)
        if status.get("resume_failed") and words:
            status = await start_over(manager, fresh, context, status)
    return status


async def again_in_background(manager: Any, req: Any, status: Dict[str, Any]) -> bool:
    """The same for a run that died after its live wait had ended, when nobody waits on it any more."""
    fresh = manager.store.get_request(req.id) or req
    n = max(1, int(_status(fresh).get(TRIED) or 1))
    if not died(fresh, status):
        return False
    if n >= TRIES or _next_run(manager, fresh, status) is None:
        status[TRIED] = n
        return False
    manager.store.put_status(req.id, TRIED, n + 1)
    logger.warning("[carry on] #%s died after its live wait (%s); run %d of %d follows", req.id,
                   str(status.get("error") or "")[:160], n + 1, TRIES)
    await _go_on(manager, manager.store.get_request(req.id) or fresh, RUN, wait=WAITS[min(n - 1, len(WAITS) - 1)])
    return True


# -- a result that was never handed over -------------------------------------------------------------------------

OWED = "undelivered"            # on a finished request's status until its result was handed over
OWED_TRIES = 5
OWED_WAIT_S = 90.0              # its own run may still be handing it over
OWED_FOR_S = 24 * 3600.0


def owe(store: Any, req: Any, text: str, ok: bool) -> None:
    try:
        store.put_status(req.id, OWED, {"text": str(text or ""), "ok": bool(ok), "at": time.time(), "tries": 0})
    except Exception:  # noqa: BLE001 - never keeps the result itself from going out
        logger.debug("[carry on] #%s could not note its result", getattr(req, "id", "?"), exc_info=True)


def handed_over(store: Any, rid: int) -> None:
    try:
        store.put_status(rid, OWED, None)
    except Exception:  # noqa: BLE001
        logger.debug("[carry on] #%s could not clear its result", rid, exc_info=True)


def broken(req: Any) -> bool:
    """Its result still has not reached the person after every try."""
    return int((_status(req).get(OWED) or {}).get("tries") or 0) >= OWED_TRIES


def _reached(manager: Any, req: Any, at: float) -> bool:
    """Something of this request did go out since its result was due: an answer to its message, or a message tied to it
    that is sent or on its way."""
    import json
    store = manager.store
    if req.inbound_id and store.answered_since(req.inbound_id, at - 1):
        return True
    from . import ownerroute
    chats = [str(req.chat_id), *(t for t, _ in ownerroute.targets(manager).values())]
    for row in store.outbox_to_since(chats, at - 1):
        try:
            meta = json.loads(row.get("meta_json") or "{}")
        except (TypeError, ValueError):
            continue
        if any(str(meta.get(k) or "") == str(req.id) for k in ("_request_id", "failure_request_id")) and (
                store.get_outbox(int(row["id"])) or {}).get("status") in ("queued", "sending", "sent", "delivered"):
            return True
    return False


async def deliver_owed(manager: Any) -> int:
    """Every half minute, and first after a restart: a finished request whose result was never handed over has it handed
    over now, in the chat it was asked in, a few tries at most. Returns how many went out."""
    from . import runguard
    store = manager.store
    now, sent = time.time(), 0
    for req in store.requests_with_status(OWED, now - OWED_FOR_S):
        owed = _status(req).get(OWED) or {}
        at, tries = float(owed.get("at") or 0), int(owed.get("tries") or 0)
        if (req.state not in ("done", "failed") or manager.run_in_flight(req.id) or tries >= OWED_TRIES
                or now - at < OWED_WAIT_S * (tries + 1)):
            continue
        if _reached(manager, req, at):
            handed_over(store, req.id)
            continue
        st = dict(_status(req))
        st[OWED] = {**owed, "tries": tries + 1}
        if KEY not in st:
            _mark(req, st)          # late to anyone but him: held for his yes, like any work carried on
        store.set_state(req.id, req.state, status=st)
        token = runguard.bind(req.id)
        try:
            session = manager.get(req.chat_id)
            note = f"Task #{req.id} {req.state}: {req.summary}\nResult:\n{owed.get('text') or ''}"
            if not owed.get("ok"):
                done = await session.notify_failure(str(owed["text"]), note, inbound_id=req.inbound_id)
            else:
                done = await session.deliver_run_text(str(owed["text"]), note, inbound_id=req.inbound_id)
            if not done:
                await manager.send_to_approver(str(owed["text"]), about=req)
            handed_over(store, req.id)
            sent += 1
            logger.warning("[carry on] #%s its result had not been handed over; it is now", req.id)
        except Exception as exc:  # noqa: BLE001 - the next try, or the status answer says it is still broken
            logger.warning("[carry on] #%s its result could not be handed over (try %d of %d): %s", req.id, tries + 1,
                           OWED_TRIES, exc)
        finally:
            runguard.unbind(token)
    return sent
