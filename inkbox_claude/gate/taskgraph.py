"""Tasks live beside the graph memory, never inside it: the task is the record, the graph learns where it stood.

The owner, 2026-12-29: "i agree that tasks shouldn't be in graphiti, but they should be next to graphiti."

A task's state has to be exact and at once (buttons, deadlines, "closed stays closed"), so the database row is the
record (gate/task.py). What the graph is for is linking and time: which person, company or thread a task is about,
and how it stood on which day. So:

* When a task ends (a run on it finished or failed, or he closed it), its card is written to the graph as one item
  (`card`, `payload`): its name, how it ended and when, its deadline, the people in it, what is done and what is
  left (its progress note, gate/taskprogress.py). The graph turns that into dated facts joined to the people and
  things it already knows. Kind "taskcard" (gate/mempointer.py), kept whole: a card is as short as a pointer to it.
* The task keeps where its card is (its metadata, task.GRAPH: the item's name, when, and the state it was written
  for), so one end is written once and the two sides name each other.
* Reading a task whole (task_read) also asks the graph what it holds about it (`related`).

Only his own tasks are written, each read as his alone (the item's access label is the owner's). A task ended by the
clock (gate/task.py settle) writes nothing: nothing happened on it. A shared system task writes nothing.

Everything here fails open: with the graph off, slow or down, the task is changed exactly as before.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

KIND = "taskcard"
MAX_CARD = 1800
MAX_PEOPLE = 6
RELATED_MAX = 5
RELATED_TIMEOUT = 3.0
_HOW = {"done": "was finished", "failed": "did not go through", "closed": "was closed without being done"}
_BY_THE_CLOCK = "code"          # task.moved's `by` for a change no run and no person made

_owner_check: Optional[Callable[[Any], bool]] = None


def _day(at: Any) -> str:
    from . import outside
    try:
        return outside._clock(float(at)) if at else ""
    except Exception:  # noqa: BLE001
        return ""


def people_of(store: Any, task_id: int) -> List[str]:
    """The people his own words on this task were understood to be about, by name, first named first."""
    out: List[str] = []
    for r in store.requests_for_task(int(task_id)):
        understood = (r.status or {}).get("understood") if isinstance(r.status, dict) else None
        for p in (understood or {}).get("people") or []:
            name = " ".join(str((p or {}).get("name") or "").split()) if isinstance(p, dict) else ""
            if name and name not in out:
                out.append(name[:80])
    return out[:MAX_PEOPLE]


def _his(store: Any, task: Any) -> bool:
    """Whether this task is the owner's own: its first ask was his, or it has none and he ended it himself."""
    first = store.first_request_for_task(int(task["id"]))
    if first is None:
        return (task.meta or {}).get("state_by") == "owner"
    try:
        return bool(_owner_check and _owner_check(first))
    except Exception:  # noqa: BLE001
        return False


def signature(task: Any) -> str:
    """What one end of a task is known by: its state and the moment it took it."""
    meta = task.meta or {}
    return f"{task['state']}@{int(float(meta.get('state_at') or meta.get('closed_at') or 0) * 1000)}"


def card(store: Any, task: Any) -> str:
    """The task as plain sentences the graph learns from. It names the task by its title, never by a number."""
    from . import ownertext, taskprogress
    meta = task.meta or {}
    title = ownertext.one_line(task.get("title") or "", 160)
    out = [f"The task \"{title}\" {_HOW.get(str(task['state']), 'is ' + str(task['state']))} on "
           f"{_day(meta.get('closed_at') or meta.get('state_at'))}"
           + (f" ({meta['state_why']})" if meta.get("state_why") else "")
           + (f". It was opened on {_day(task.get('created_at'))}" if task.get("created_at") else "") + "."]
    if meta.get("due_at"):
        out.append(f"It is due {_day(meta['due_at'])}.")
    if meta.get("priority"):
        out.append(f"Its priority is {meta['priority']}.")
    people = people_of(store, int(task["id"]))
    if people:
        out.append("People in it: " + ", ".join(people) + ".")
    note = taskprogress.of(task)
    done = [x for x in note.get("done") or [] if isinstance(x, str)]
    left = [x for x in note.get("left") or [] if isinstance(x, str)]
    if done:
        out.append("Done on it: " + " | ".join(done))
    if left:
        out.append("Still left on it: " + " | ".join(left))
    elif note.get("by") in (taskprogress.BY_RUN, taskprogress.BY_OWNER):
        out.append("Nothing is left on it.")
    return "\n".join(out)[:MAX_CARD]


def name_of(task: Any) -> str:
    return f"{KIND}-{int(task['id'])}-{signature(task).rpartition('@')[2]}"


def payload(store: Any, task: Any) -> Dict[str, Any]:
    """One task's card as the item the graph is sent, at the moment the task ended."""
    from . import brainaccess, graphmem, mempointer
    from .. import instance
    meta = task.meta or {}
    at = float(meta.get("closed_at") or meta.get("state_at") or time.time())
    return {"group_id": graphmem.SHARED_GROUP, "messages": [mempointer.attach({
        "name": name_of(task), "content": card(store, task),
        "timestamp": datetime.fromtimestamp(at, tz=timezone.utc).isoformat(),
        "role_type": "system", "role": "system record",
        "source_description": f"{os.getenv('ASSISTANT_NAME') or instance.ASSISTANT} task list, task T{int(task['id'])}; "
                              + brainaccess.label_text("owner"),
    }, KIND)]}


def consider(store: Any, task_id: Any) -> bool:
    """Write the task's card when it has just ended and that end is not written yet. True when one was handed over."""
    from . import graphmem, outside
    from . import task as taskmod
    try:
        task = store.get_task(int(task_id))
        if task is None or task["state"] not in taskmod.ENDED_STATES:
            return False
        meta = task.meta or {}
        sig = signature(task)
        if (meta.get(taskmod.GRAPH) or {}).get("sig") == sig or meta.get("state_by") == _BY_THE_CLOCK:
            return False
        if outside._shared_task(store, int(task_id)) or not _his(store, task):
            return False
        body = payload(store, task)
        if not graphmem.queue_payload(body):
            return False
        store.set_task_graph(int(task_id), {"sig": sig, "item": body["messages"][0]["name"], "at": time.time()})
        logger.info("[taskgraph] T%s: its card went to the graph (%s)", task_id, sig.partition("@")[0])
        return True
    except Exception:  # noqa: BLE001 - the graph never stands in the way of a task
        logger.debug("[taskgraph] T%s: its card could not be written", task_id, exc_info=True)
        return False


def _on_change(store: Any, kind: str, key: Any) -> None:
    if kind in ("task", "task_state"):
        consider(store, key)


def begin(manager: Any) -> None:
    """Wire the cards to the tasks as they change (Store.notify_change)."""
    global _owner_check
    _owner_check = getattr(manager, "_is_owner_request", None)
    from .store import Store
    if _on_change not in Store.CHANGE_LISTENERS:
        Store.CHANGE_LISTENERS.append(_on_change)


def related(store: Any, task: Any) -> List[str]:
    """What the graph holds about this task's matter and people, as dated lines. [] when it is off or silent."""
    from . import graphmem, ownertext
    try:
        if not graphmem.enabled():
            return []
        words = " ".join([ownertext.one_line(task.get("title") or "", 160)] + people_of(store, int(task["id"])))
        facts = graphmem.search(words, "owner", True, max_facts=RELATED_MAX, timeout=RELATED_TIMEOUT)
        return [x for x in graphmem.render(facts).splitlines() if x.strip()][:RELATED_MAX]
    except Exception:  # noqa: BLE001
        return []
