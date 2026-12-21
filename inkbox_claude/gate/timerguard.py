"""One job, one timer; and a timer that reaches people is asked about first, on a schedule's card.

On 2026-12-21, in one Telegram group, the same job was stored twice: a schedule proposal (the card he answers) and a
follow-up timer a run set for the same task at the same minute, which nothing asked him about. Once he approved the
proposals, each date would have posted the same thing to the group twice. The rules here are checked in code at the
moment a timer is created, never by wording in a prompt:

* A twin is refused. A run's timer (set_followup, or wait_for on a set time) is refused while its task has a schedule
  question still open (whatever its time), or when its task or its chat already has a schedule or a pending run timer
  due within TWIN_WINDOW_S of the new one. A new schedule proposal is refused when its task already has a schedule
  with the same title, or its task or chat a pending run timer, due within that window. Two schedules with
  different titles (on one task, or in one chat) are two jobs, each asked on its own card, and are not twins; the
  router's own re-proposal of one job is. The refusal names the one that exists and how to change
  it: an open question is changed with the change_schedule tool (it is asked again, with its card); a follow-up is
  cancelled with cancel_followup first.
* Timed work for the owner in a chat with other people in it (a group) is a schedule. A run on his own request there
  may not set a follow-up timer or a wait on a set time: what a timer posts there was never asked about. The schedule
  goes on a card he answers (the router proposes it from his message; a run changes the open one with
  change_schedule). Follow-up timers stay for checking back in his own chat, and for someone else's request (where
  the run answers the person who asked, as it always did).
* When any follow-up fires, a message to anyone other than him and the person who asked is held for his yes, as a
  scheduled run's is (permhook.timed_run).

`twins` lists the pending follow-ups that already have a twin, for `scripts/timer_twins.py` (read-only).
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

TWIN_WINDOW_S = 5 * 60
# The follow-up kinds a run sets itself (set_followup writes kind ""). The gate's own timers (remind, checkback,
# proof, goal, ready, wait) are not a run's timer for a job.
RUN_TIMER_KINDS = ("",)
SCHEDULE_STATES = ("proposed", "active", "paused")
CHANGE_TOOL = "mcp__host__change_schedule"
_EASTERN = ZoneInfo("America/New_York")


# -- when each thing is due -------------------------------------------------------------------------------------

def schedule_due(schedule: Any, now: Optional[float] = None) -> Optional[float]:
    """When a schedule next fires: its stored next run, or (a proposal, which has none yet) the first one its cadence
    gives. None when it has none left or its cadence cannot be read."""
    nxt = getattr(schedule, "next_run", None)
    if nxt:
        return float(nxt)
    try:
        from . import cadence as cadence_module
        return cadence_module.next_run(getattr(schedule, "cadence_kind", "") or "", getattr(schedule, "cadence", {}) or {},
                                       getattr(schedule, "timezone", "") or "America/New_York",
                                       time.time() if now is None else now)
    except Exception:  # noqa: BLE001 - an unreadable cadence has no time to compare
        return None


def _close(a: Optional[float], b: Optional[float]) -> bool:
    return a is not None and b is not None and abs(float(a) - float(b)) <= TWIN_WINDOW_S


def shown_time(epoch: Optional[float]) -> str:
    if not epoch:
        return "no set time"
    return datetime.fromtimestamp(float(epoch), _EASTERN).strftime("%A, %B %-d, %Y at %-I:%M %p")


# -- what already exists ----------------------------------------------------------------------------------------

def _schedules(store: Any) -> List[Any]:
    try:
        return list(store.schedules(states=list(SCHEDULE_STATES)))
    except Exception:  # noqa: BLE001
        return []


def _run_timers(store: Any) -> List[Dict[str, Any]]:
    try:
        rows = store.pending_followups()
    except Exception:  # noqa: BLE001
        return []
    return [r for r in rows if str(r.get("kind") or "") in RUN_TIMER_KINDS]


def _same_place(task_id: Any, chat_id: str, other_task: Any, other_chat: str) -> bool:
    return bool((task_id and other_task and int(task_id) == int(other_task)) or (chat_id and other_chat == chat_id))


def twin_for_run_timer(store: Any, *, task_id: Any, chat_id: str, due_at: float,
                       now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """What a run's new timer (due at `due_at`, for `task_id` in `chat_id`) would twin, or None."""
    now = time.time() if now is None else now
    schedules = _schedules(store)
    for s in schedules:
        if s.state == "proposed" and task_id and int(s.task_id or 0) == int(task_id):
            return {"kind": "proposal", "id": s.id, "title": s.title, "due": schedule_due(s, now), "schedule": s}
    for s in schedules:
        due = schedule_due(s, now)
        if _same_place(task_id, chat_id, s.task_id, s.chat_id) and _close(due, due_at):
            kind = "proposal" if s.state == "proposed" else "schedule"
            return {"kind": kind, "id": s.id, "title": s.title, "due": due, "schedule": s}
    for r in _run_timers(store):
        if _same_place(task_id, chat_id, r.get("task_id"), str(r.get("chat_id") or "")) and _close(r.get("due_at"), due_at):
            return {"kind": "follow-up", "id": int(r["id"]), "title": str(r.get("note") or ""), "due": float(r["due_at"])}
    return None


def _same_words(a: Any, b: Any) -> bool:
    return bool(a) and " ".join(str(a).lower().split()) == " ".join(str(b or "").lower().split())


def twin_for_schedule(store: Any, *, task_id: Any, chat_id: str, due_at: Optional[float], title: str = "",
                      now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """What a new schedule proposal (first due at `due_at`) would twin, or None: a schedule of the same task with the
    same title, or a pending run timer of the same task or chat, due within the window. Two schedules with different
    titles are two jobs, each asked on its own card."""
    if due_at is None:
        return None
    now = time.time() if now is None else now
    for s in _schedules(store):
        due = schedule_due(s, now)
        if task_id and int(s.task_id or 0) == int(task_id) and _close(due, due_at) and _same_words(title, s.title):
            kind = "proposal" if s.state == "proposed" else "schedule"
            return {"kind": kind, "id": s.id, "title": s.title, "due": due, "schedule": s}
    for r in _run_timers(store):
        if _same_place(task_id, chat_id, r.get("task_id"), str(r.get("chat_id") or "")) and _close(r.get("due_at"), due_at):
            return {"kind": "follow-up", "id": int(r["id"]), "title": str(r.get("note") or ""), "due": float(r["due_at"])}
    return None


class TwinTimer(ValueError):
    """A new schedule would be a second timer for a job that has one (ScheduleService.propose)."""

    def __init__(self, twin: Dict[str, Any]):
        self.twin = twin
        super().__init__(said_to_owner(twin))


def said_to_owner(twin: Dict[str, Any]) -> str:
    """One line for him when the router's schedule is refused as a twin."""
    what = {"proposal": "waiting for your answer", "schedule": "already set up",
            "follow-up": "already has a timer"}.get(twin.get("kind"), "already set")
    title = " ".join(str(twin.get("title") or "").split())[:80]
    return f'"{title}" is {what} for {shown_time(twin.get("due"))}.' if title else \
        f"That is {what} for {shown_time(twin.get('due'))}."


def run_refusal(twin: Dict[str, Any]) -> str:
    """The tool result a run gets when its timer is a twin: which one exists, and how to change that one."""
    title = " ".join(str(twin.get("title") or "").split())[:120]
    when = shown_time(twin.get("due"))
    if twin.get("kind") == "proposal":
        return (f'Not set: this task already has a schedule question waiting for {_owner()}\'s answer ("{title}", '
                f"{when}). One job has one timer. To change its time, its words or where it posts, call "
                "change_schedule; the question is asked again with its card. Set no other timer.")
    if twin.get("kind") == "schedule":
        return (f'Not set: a schedule already does this ("{title}", {when}). One job has one timer; set no other. '
                f"Say what should change about it in your answer; a set-up schedule changes only on {_owner()}'s yes.")
    return (f'Not set: follow-up #{twin.get("id")} is already due {when} for this ("{title}"). One job has one timer. '
            "Cancel that one with cancel_followup first if it must move.")


def _owner() -> str:
    from inkbox_claude.instance import OWNER_FIRST
    return OWNER_FIRST


# -- who a timer would reach --------------------------------------------------------------------------------------

def others_in_chat(store: Any, chat_id: str) -> bool:
    """A chat with someone besides the owner in it: a group (its stored metadata, or a Telegram group's negative id)."""
    chat_id = str(chat_id or "")
    if chat_id.startswith("tg:-"):
        return True
    try:
        from .knowledge import chat_is_group
        return chat_is_group(store, chat_id)
    except Exception:  # noqa: BLE001
        return False


def group_refusal(manager: Any, request: Any) -> str:
    """Why a run on the owner's own request may not set a timer here, or "": a timer in a group would post to other
    people at a time nobody asked him about. That is a schedule's job, asked on its card."""
    try:
        from .permhook import owner_own
        if not owner_own(request, manager, False):
            return ""
        if not others_in_chat(manager.store, str(getattr(request, "chat_id", "") or "")):
            return ""
    except Exception:  # noqa: BLE001 - who it is for unknown: no extra refusal here
        return ""
    return (f"Not set: a timer in a group would post to other people with no yes from {_owner()}. Timed work in a "
            f"group is a schedule, asked on its card: if this task has a schedule question open, change it with "
            "change_schedule; otherwise set no timer and say in one line what would be set up and when.")


def run_timer_refusal(manager: Any, request: Any, due_at: float, *, now: Optional[float] = None) -> str:
    """The refusal for a run's new timer (set_followup, or wait_for on a set time), or "" when it may be set."""
    store = getattr(manager, "store", None)
    if store is None or request is None:
        return ""
    try:
        task_id = store.task_id_for_request(int(request.id))
    except Exception:  # noqa: BLE001
        task_id = None
    twin = twin_for_run_timer(store, task_id=task_id, chat_id=str(getattr(request, "chat_id", "") or ""),
                              due_at=float(due_at), now=now)
    if twin is not None:
        logger.info("[timerguard] #%s timer refused: twin of %s %s", getattr(request, "id", "?"), twin["kind"], twin["id"])
        return run_refusal(twin)
    refusal = group_refusal(manager, request)
    if refusal:
        logger.info("[timerguard] #%s timer refused: the owner's own request in a group", getattr(request, "id", "?"))
    return refusal


# -- changing the open schedule question from a run -------------------------------------------------------------

DESCRIPTION = (
    "CHANGE THE SCHEDULE QUESTION THAT IS WAITING FOR AN ANSWER on this task (or, failing that, the one waiting in "
    "this chat): a new time, words to add to what it does (a different place or service to post with, new "
    "wording), or a new title. Use it when a later message changes a schedule that was just proposed, instead of "
    "setting any timer. The question is asked again with its card; nothing runs until it is answered. Only on the "
    "owner's own request; never changes a schedule that is already set up."
)
SCHEMA = {"type": "object", "properties": {
    "when": {"type": "string", "description": "the new time for a one-time schedule: ISO-8601 date and local time, "
                                              "America/New_York unless an offset is given"},
    "add": {"type": "string", "description": "words to add to what it does (where to post, what service to use, "
                                             "what to say)"},
    "title": {"type": "string", "description": "a new short title"}}}


def open_proposal_for(store: Any, task_id: Any, chat_id: str) -> Optional[Any]:
    """The schedule question still waiting for him on this task, else the only one waiting in this chat."""
    proposed = [s for s in _schedules(store) if s.state == "proposed"]
    mine = [s for s in proposed if task_id and int(s.task_id or 0) == int(task_id)]
    if mine:
        return mine[0]
    here = [s for s in proposed if chat_id and s.chat_id == chat_id]
    return here[0] if len(here) == 1 else None


def _once_at(when: str, timezone_name: str) -> str:
    """`when` as the "at" of a once cadence, in the schedule's own zone; raises ValueError on anything else."""
    import re
    text = str(when or "").strip()
    if not re.search(r"[T ]\d{2}:\d{2}", text):
        raise ValueError("when needs a date and a time.")
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("when must be an ISO-8601 date and time.") from exc
    zone = ZoneInfo(timezone_name or "America/New_York")
    dt = dt.replace(tzinfo=zone) if dt.tzinfo is None else dt.astimezone(zone)
    if dt.timestamp() <= time.time() + 60:
        raise ValueError("That time has already passed.")
    return dt.replace(tzinfo=None).isoformat(timespec="minutes")


async def change_tool(args: Dict[str, Any], manager: Any, request: Any) -> str:
    """The change_schedule host tool. Never raises."""
    try:
        if manager is None or request is None or getattr(manager, "schedules", None) is None:
            return "Schedules cannot be changed from this run."
        from .permhook import owner_own
        if not owner_own(request, manager, False):
            return f"Only {_owner()}'s own request can change a schedule question. Leave it as it is."
        store = manager.store
        task_id = store.task_id_for_request(int(request.id))
        schedule = open_proposal_for(store, task_id, str(getattr(request, "chat_id", "") or ""))
        if schedule is None:
            return ("No schedule question is waiting on this task or in this chat. Nothing changed; set no timer, "
                    "and say in one line what would be set up and when.")
        changes: Dict[str, Any] = {}
        when = str((args or {}).get("when") or "").strip()
        if when:
            if schedule.cadence_kind != "once":
                return (f'"{schedule.title}" repeats; only a one-time schedule takes a new time here. Nothing changed.')
            changes["cadence_kind"] = "once"
            changes["cadence"] = {**{k: v for k, v in (schedule.cadence or {}).items() if k != "at"},
                                  "at": _once_at(when, schedule.timezone)}
        add = " ".join(str((args or {}).get("add") or "").split())
        if add:
            changes["prompt_addition"] = add
        title = " ".join(str((args or {}).get("title") or "").split())
        if title:
            changes["title"] = title[:120]
        if not changes:
            return "Give when, add or title. Nothing changed."
        from . import schedcmd
        reply = await schedcmd._handle_change(manager, schedule, changes)
        fresh = store.get_schedule(schedule.id)
        if fresh is None or fresh.state != "proposed" or reply:
            return f"Not changed: {reply or 'the question is no longer waiting'}"
        try:
            store.task_event(int(task_id or fresh.task_id), "note",
                             f'Schedule question changed: "{fresh.title}", {shown_time(schedule_due(fresh))}.',
                             chat_id=str(getattr(request, "chat_id", "") or ""), request_id=int(request.id))
        except Exception:  # noqa: BLE001 - the change itself stands
            logger.debug("[timerguard] the task note was not written", exc_info=True)
        return (f'Changed: "{fresh.title}", {shown_time(schedule_due(fresh))}. The question was asked again with its '
                f"card; nothing runs until {_owner()} answers it. Set no timer. Say in one short line that it was "
                "changed and stop.")
    except ValueError as exc:
        return f"Not changed: {exc}"
    except Exception as exc:  # noqa: BLE001
        logger.warning("[timerguard] change_schedule failed: %s", exc)
        return "The schedule question could not be changed. Say so in one line."


# -- the twins that already exist (read-only) ---------------------------------------------------------------------

def twins(schedules: Iterable[Any], followups: Iterable[Dict[str, Any]], *,
          now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Every pending run follow-up with a twin: a live schedule (proposed, active or paused) or another pending run
    follow-up for the same task, or in the same chat, due within TWIN_WINDOW_S of it. Pure: it reads the rows given
    and nothing else. Each item: {"followup": id, "due": epoch, "twin_kind": "schedule"|"follow-up", "twin": id,
    "twin_due": epoch}."""
    now = time.time() if now is None else now
    live = [s for s in schedules if getattr(s, "state", "") in SCHEDULE_STATES]
    pending = [r for r in followups if r.get("status") == "pending" and str(r.get("kind") or "") in RUN_TIMER_KINDS]
    out: List[Dict[str, Any]] = []
    for r in pending:
        due = float(r.get("due_at") or 0)
        for s in live:
            sdue = schedule_due(s, now)
            if _same_place(r.get("task_id"), str(r.get("chat_id") or ""), s.task_id, s.chat_id) and _close(sdue, due):
                out.append({"followup": int(r["id"]), "due": due, "twin_kind": "schedule", "twin": int(s.id),
                            "twin_due": sdue})
        for o in pending:
            if int(o["id"]) == int(r["id"]):
                continue
            if _same_place(r.get("task_id"), str(r.get("chat_id") or ""), o.get("task_id"), str(o.get("chat_id") or "")) \
                    and _close(o.get("due_at"), due):
                out.append({"followup": int(r["id"]), "due": due, "twin_kind": "follow-up", "twin": int(o["id"]),
                            "twin_due": float(o.get("due_at") or 0)})
    return out
