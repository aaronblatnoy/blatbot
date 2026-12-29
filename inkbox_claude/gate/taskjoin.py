"""A message of his goes on the task it is part of. A new task is made only for a different matter.

The owner, 2026-12-29: "not start a new task automatically. the one task per message thing seems to be a problem."
Measured over the 30 days before: 110 of his messages sent in a row (gaps under 30 minutes) became 104 separate
tasks, 86% of all tasks had a single run, 38 of 53 follow-ups started with fewer systems than the message before
them had, and those follow-ups were refused a tool more than twice as often as his other asks.

What decides, in order (`choose`):

* the understanding step names the task his message is part of (its "task": T78). Code uses it only when that task
  is one of this conversation's and is not closed (`named`);
* it says "new": a new task, and only then;
* it says neither: the message continues the task of his last ask in this chat (`sitting_task`), when that ask has
  ended (done or failed; work still running or waiting for him is joined or left alone by the step's own reading,
  never by this default), it ended no longer than SITTING_S ago, and he has not ended the task himself.

A run on a continued task keeps what its task's earlier runs could read (`carried_reads`): the read scopes of his
own asks on it that finished in the last CARRY_S, never a write, at most CARRY_MAX. A follow-up such as "now drop
them in the chat" then reads the folder the first ask read, instead of being refused it. Only an ask that finished
hands its reads on: a try that failed chose them on a guess, and the message that corrects it ("he sent it to my
other address") starts with what its own reading chooses. What is carried stays inside one
workstream, exactly as the reading's own reads do (gate/workscope.py): with workstreams siloed, only what this
message's workstream keeps is carried (the earlier ask's own workstream when this message names none), and nothing
when neither is known. A first ask that guessed at the wrong mailboxes never hands them on. A scope that needs his
words to name it (scopes.NO_AUTOMATIC_SCOPES) is never carried.

Nothing here sends or asks anything, and a task of another chat is never joined (Manager.resolve_task checks that).
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SITTING_S = 30 * 60.0           # his asks less than this apart are one sitting
CARRY_S = 2 * 3600.0            # how far back a continued task's reads are carried from
CARRY_MAX = 12
NEW = "new"
_ENDED = ("done", "failed")     # how his last ask must have ended for the default to continue its task
_NOT_HIS_MESSAGE = ("prepare", "goal_event", "followup_id")     # a request's status keys: made by code, not by him
_T = re.compile(r"t\s*#?\s*(\d+)")


def _status(row: Dict[str, Any]) -> Dict[str, Any]:
    try:
        got = json.loads(row.get("status_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _own_asks(store: Any, where: str, value: Any, limit: int) -> List[Dict[str, Any]]:
    """His own messages that became requests, newest first: never a prepared item, a goal's step or a timer."""
    from . import todos
    rows = todos._rows(store, "SELECT id, task_id, state, status_json, scopes_json, created_at, updated_at FROM requests "
                              f"WHERE {where} = ? AND inbound_id IS NOT NULL AND schedule_id IS NULL "
                              f"ORDER BY id DESC LIMIT {int(limit)}", (value,))
    return [r for r in rows if not any(k in _status(r) for k in _NOT_HIS_MESSAGE)]


def sitting_task(store: Any, chat_id: Any, now: Optional[float] = None) -> Optional[int]:
    """The task his next message in this chat continues when nothing says otherwise, or None."""
    from . import outside
    from . import task as taskmod
    now = time.time() if now is None else now
    try:
        asks = _own_asks(store, "chat_id", str(chat_id), 4)
        if not asks:
            return None
        last = asks[0]
        if last.get("task_id") is None or str(last.get("state") or "") not in _ENDED:
            return None
        if now - max(float(last.get("created_at") or 0), float(last.get("updated_at") or 0)) > SITTING_S:
            return None
        t = store.get_task(int(last["task_id"]))
        if t is None or t["state"] == "closed" or outside._shared_task(store, int(t["id"])):
            return None
        if t["state"] in taskmod.ENDED_STATES and (t.meta or {}).get("state_by") == "owner":
            return None             # he ended it himself: only his words open it again
        return int(t["id"])
    except Exception:  # noqa: BLE001 - a default that cannot be read is no default: a new task, as before
        logger.debug("[taskjoin] the sitting's task could not be read", exc_info=True)
        return None


def named(d: Any, record: Any) -> Tuple[Optional[int], bool]:
    """(the task the reading named, whether it said new). A task that is not this conversation's names nothing."""
    word = " ".join(str((d or {}).get("task") or "").split()).lower()
    if word == NEW:
        return None, True
    m = _T.fullmatch(word)
    if m is None:
        return None, False
    tid = int(m.group(1))
    for t in getattr(record, "tasks", None) or []:
        if int(t.get("id") or 0) == tid and str(t.get("state") or "") != "closed":
            return tid, False
    return None, False


def choose(session: Any, record: Any, d: Any, now: Optional[float] = None) -> Tuple[Optional[int], str]:
    """(the task his message goes on, how it was chosen): "named", "sitting", "new" or ""."""
    tid, new = named(d, record)
    if tid is not None:
        return tid, "named"
    if new:
        return None, NEW
    try:
        if not session.is_approver() or session.in_group():
            return None, ""
    except Exception:  # noqa: BLE001
        return None, ""
    tid = sitting_task(session.m.store, session.chat_id, now)
    return (tid, "sitting") if tid is not None else (None, "")


def _keeper(stream: str) -> Optional[Any]:
    """What says whether a scope may be carried into work of this workstream: every scope where workstreams are not
    siloed, the workstream's own plan where they are, None (nothing is carried) for a workstream that is not known."""
    from . import workscope
    if not workscope.active():
        return lambda scope: True
    stream = " ".join(str(stream or "").split()).lower()
    match = next((n for n in workscope.silos() if n.lower() == stream), None) if stream else None
    if match is None:
        return None
    return workscope.plan_for([match], "understand", False).keeps


def carried_reads(store: Any, task_id: Any, now: Optional[float] = None, *, stream: str = "") -> List[str]:
    """The read scopes of his own asks on this task in the last CARRY_S, newest first, that the workstream of this
    message (`stream`; else the earlier ask's own) keeps. Never a write."""
    from . import scopes as scopesmod
    now = time.time() if now is None else now
    out: List[str] = []
    try:
        for r in _own_asks(store, "task_id", int(task_id), 6):
            if now - float(r.get("created_at") or 0) > CARRY_S:
                break
            if str(r.get("state") or "") != "done":
                continue                # a failed try's guesses, or work not ended yet: nothing to hand on
            understood = _status(r).get("understood")
            keeps = _keeper(stream or str((understood if isinstance(understood, dict) else {}).get("workstream") or ""))
            if keeps is None:
                continue
            try:
                had = json.loads(r.get("scopes_json") or "[]")
            except (TypeError, ValueError):
                continue
            for s in had if isinstance(had, list) else []:
                s = str(s)
                if ((scopesmod.SCOPES.get(s) or {}).get("read") is True and s not in scopesmod.NO_AUTOMATIC_SCOPES
                        and keeps(s) and s not in out):
                    out.append(s)
    except Exception:  # noqa: BLE001 - nothing carried: the run starts with what the reading chose, as before
        logger.debug("[taskjoin] the task's reads could not be read", exc_info=True)
        return []
    return out[:CARRY_MAX]
