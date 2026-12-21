"""Waits that get recorded by themselves: a run says what its own task waits on, and the owner's "do X after Y".

The record of what waits on what (gate/deps.py) only filled from goal plans and the console. Two places now add
to it, both through ``deps.add`` and nothing else:

* A run (the host tool ``wait_for``): the task this run works waits on a task, a to-do entry, a goal, a goal step,
  a reply on a task or a set time. Only the run's own task is ever the waiter. It starts, stops, sends and grants
  nothing; when what it waits on is done, the existing firing (one ``ready`` follow-up, through the follow-up queue
  and the event inbox, ``deps.on_ready``) carries the task on.
* The owner's message (gate/understand.py, the optional ``after`` of its decision): work he asks for after
  something else finishes is not started now. It is kept as a line on his to-do log that the assistant does itself
  (todos.add, path "bot"), waiting on that thing; he gets one short line; when it is done, deps.on_ready starts it
  (todos.start) as his own message through the inbox. A reference that does not resolve, or names something
  already done, starts the work now exactly as before.

Nothing here loosens an approval: every write, send or merge inside any run still asks exactly as before. A wait
only decides WHEN something starts.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Dict, Optional

from . import deps

logger = logging.getLogger(__name__)

TOOL = "mcp__host__wait_for"

DESCRIPTION = (
    "RECORD WHAT THIS TASK WAITS ON. When the work cannot go on until something else is done (another task, a "
    "to-do, a goal or one of its steps, a reply on a task, or a set time), record that here and end the run "
    "instead of setting a timer to check back: this task starts again by itself the moment that is done. It only "
    "records the wait for this run's own task; it starts, stops, sends and changes nothing else."
)
SCHEMA = {"type": "object", "required": ["on"], "properties": {
    "on": {"type": "string", "description": "what this task waits on: task:<id>, todo:<id>, goal:<id>, "
                                            "step:<goal id>:<step id>, reply:<task id> (the next reply on that task), "
                                            "or time:<ISO-8601 local time>"},
    "why": {"type": "string", "description": "one short line: why the work needs it first"}}}

# What the owner's work may be held on: something that finishes (never a bare time: that is a timer of its own).
_OWNER_KINDS = ("task", "todo", "goal", "step", "reply")
_LOOSE = re.compile(r"^\s*(?:(task|todo|goal|request|ask)\s*#?\s*|([TRQ])\s*#?\s*|#\s*)(\d+)\s*$", re.I)
_REPLY = re.compile(r"^\s*(?:a\s+)?reply\s*(?:on|to|:)?\s*(.+?)\s*$", re.I)


def resolve(store: Any, text: Any) -> Optional[str]:
    """The deps reference a name of something stands for, or None. Takes deps' own spelling (task:12, todo:3,
    goal:4, step:4:a2, reply:12, time:<ISO>), the conversation record's (T12 a task, R12 or Q12 the task of that
    request), "#12" or "task 12", and "reply T12" for a reply on that task. Whether the thing exists is not checked
    here (deps.add and deps.state_of do)."""
    raw = " ".join(str(text or "").split())
    if not raw:
        return None
    m = _REPLY.match(raw)
    if m and not raw.lower().startswith("reply:"):
        inner = resolve(store, m.group(1))
        return deps.ref("reply", inner.split(":", 1)[1]) if inner and inner.startswith("task:") else None
    try:
        out = deps.normalize(raw)
        return None if out.startswith("event:") else out
    except (TypeError, ValueError):
        pass
    m = _LOOSE.match(raw)
    if not m:
        return None
    word, letter, num = (m.group(1) or "").lower(), (m.group(2) or "").upper(), int(m.group(3))
    if word in ("todo", "goal"):
        return deps.ref(word, num)
    if word in ("request", "ask") or letter in ("R", "Q"):
        try:
            req = store.get_request(num)
        except Exception:  # noqa: BLE001
            req = None
        tid = getattr(req, "task_id", None) if req is not None else None
        if not tid:
            try:
                tid = store.task_id_for_request(num)
            except Exception:  # noqa: BLE001
                tid = None
        return deps.ref("task", int(tid)) if tid else None
    return deps.ref("task", num)


# -- a run records what its own task waits on (the host tool) ------------------------------------------------

def run_tool(args: Dict[str, Any], manager: Any, request: Any) -> str:
    """The host tool: the task this run works waits on one thing. Its own task only; never raises."""
    try:
        store = getattr(manager, "store", None)
        if store is None or request is None or not deps.available(store):
            return "Waits cannot be recorded in this run."
        status = getattr(request, "status", None) or {}
        if getattr(request, "schedule_id", None) or status.get("goal_event"):
            return "This run cannot record a wait. Put what the work waits on in your answer."
        task_id = store.task_id_for_request(int(request.id))
        if not task_id:
            return ("Not recorded: this run has no task to hold. Finish with what you have and say what the work "
                    "waits on.")
        raw = str((args or {}).get("on") or "").strip()
        target = resolve(store, raw)
        if target is None:
            return (f"Not recorded: {raw or 'nothing'} is not something a task can wait on. Name it as task:<id>, "
                    "todo:<id>, goal:<id>, step:<goal id>:<step id>, reply:<task id> or time:<ISO time>.")
        if target.startswith("time:"):
            # A wait on a set time is a timer: one job has one, and a timer in a group is a schedule's card
            # (gate/timerguard.py), exactly as for set_followup.
            from . import timerguard
            try:
                at = float(deps.parse(deps.normalize(target))[1][0])
            except (ValueError, TypeError):
                at = None
            refused = timerguard.run_timer_refusal(manager, request, at) if at is not None else ""
            if refused:
                return refused
        waiter = deps.ref("task", int(task_id))
        try:
            link = deps.add(store, waiter, target, origin="run")
        except ValueError as exc:
            why = str(exc)
            if "does not exist" in why:
                why = f"there is no {target}"
            return f"Not recorded: {why}. Nothing was changed; carry on without it or say what is missing."
        from .hosttools import owner_asked_request
        # Someone else's run is told the reference only: never the title of a task or goal that is not theirs.
        what = deps.name_of(store, target) if owner_asked_request(manager, request) else "it"
        if link.get("state") == "cleared":
            return f"Not recorded: {what} ({target}) is already done, so nothing holds this task. Carry on now."
        why = " ".join(str((args or {}).get("why") or "").split())[:200]
        try:
            store.task_event(int(task_id), "note", f"Waiting on {what} ({target})" + (f": {why}" if why else "."),
                             chat_id=getattr(request, "chat_id", "") or "", request_id=int(request.id))
        except Exception:  # noqa: BLE001 - the wait itself is recorded
            logger.debug("[waitfor] the task note was not written", exc_info=True)
        if link.get("state") == "failed":
            return (f"Recorded, but {what} ({target}) did not go through: this task is held up by it and is shown "
                    "to the owner once. End this run now.")
        return (f"Recorded (wait #{link.get('id')}): this task waits on {what} ({target}) and starts again by itself "
                "when that is done. End this run now; set no timer to check back.")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[waitfor] the wait was not recorded: %s", exc)
        return "The wait could not be recorded. Carry on normally."


# -- the owner's "do X after Y" (gate/understand.py) -----------------------------------------------------------

def owner_after(decision: Dict[str, Any]) -> tuple:
    """(the reference text, his words for it) of a decision's optional "after"; ("", "") when it has none."""
    after = decision.get("after")
    if isinstance(after, dict):
        return " ".join(str(after.get("ref") or "").split()), " ".join(str(after.get("what") or "").split())
    if isinstance(after, str):
        return " ".join(after.split()), ""
    return "", ""


async def hold_owner_work(session: Any, body: str, decision: Dict[str, Any], name: str) -> str:
    """Work he asked for after something else finishes: kept as his to-do the assistant does itself, waiting on
    that thing, with one short line to him. Returns what was done, or "" when it starts now as before (no "after",
    nothing it resolves to, something already done or that did not go through, no to-do log)."""
    raw, words = owner_after(decision)
    if not raw:
        return ""
    from . import todos
    store = session.m.store
    try:
        if not deps.available(store) or not todos.enabled() or not todos.ensure(store):
            return ""
        target = resolve(store, raw)
        if target is None or target.split(":", 1)[0] not in _OWNER_KINDS:
            logger.info("[understand] after %r names nothing a wait can be on; the work starts now", raw)
            return ""
        state = deps.state_of(store, target, time.time())
        if state != "open":
            logger.info("[understand] after %s is %s; the work starts now", target, state or "not there")
            return ""
        context = " ".join(str(decision.get("context") or "").split())
        run = f"{name}. {context}" if context else " ".join(str(body or "").split())
        stream = " ".join(str(decision.get("workstream") or "").split())
        where = todos.resolve(stream) if stream else None
        if where is None:
            placed, _ = todos.place(todos.config(), task_ws=stream, title=name)
            where = placed if placed is not None else todos.UNSORTED
        entry = todos.add(store, run, where, by=str(getattr(session, "mode", "") or "chat"), path="bot")
        eid = int(entry["id"])
        try:
            origin = {"kind": "owner", "surface": str(getattr(session, "mode", "") or ""), "after": target,
                      "inbound_id": getattr(session, "inbound_id", None)}
            todos._set(store, eid, title=name[:200], origin_json=json.dumps(origin, default=str))
            deps.add(store, deps.ref("todo", eid), target, origin="owner")
        except Exception:
            todos._write(store, "DELETE FROM todos WHERE id = ?", (eid,))
            raise
    except Exception as exc:  # noqa: BLE001 - never silently dropped: it starts now
        logger.warning("[understand] the wait on %r was not recorded (%s); the work starts now", raw, exc)
        return ""
    what = words or deps.name_of(store, target)
    verb = "comes in" if target.startswith("reply:") else "is done"
    session._understand_acted = True
    await session.send_to_sender(f"{name}: starts by itself once {what} {verb}.", role="answer")
    logger.info("[understand] %s waits on %s as to-do #%s", name, target, eid)
    return f"held until {target} (to-do #{eid})"
