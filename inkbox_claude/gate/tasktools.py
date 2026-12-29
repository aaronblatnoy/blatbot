"""The run's own access to the task list: read one item whole, and change it.

The owner, 2026-12-29, after an answer about his open tasks listed work that was another person's, work that had
moved on and work already done: "the runner should actually have access to tasks", and "tasks should be updating
their statuses as stuff comes in".

The list a run reads is the to-do log's (gate/outside.py `open_work`). Each of its lines carries a reference
([E12]: an entry of the list, which every open thing has; its task, when it has one, stands behind it). With that
reference a run can:

* task_read: the item whole: where it came from and when, whose it is, its deadline and priority, what was already
  noted on it, the card that waits on it, and its task's facts and latest ledger lines (gate/task.py).
* task_update: change it. Close it as done (something read in this run shows it is), drop it (it is not his, or it
  was overtaken), set its deadline, priority or tags, leave a note, or put back an entry closed by mistake. A close
  or a drop needs `why`: one line naming what shows it. That line is kept on the item and on its task's ledger.

Closing goes through the one path that closes an item everywhere at once (outside.settle): the entry, a card still
waiting on it (edited where it stands; nothing new is sent to him), the timers set for it, and its task.

It is the assistant's own bookkeeping: never held for a yes (as a follow-up timer is not), on the owner's own
request only, and it removes nothing. A closed entry stays in the log with how it was closed and why, and reads
back in the list for three days, so a wrong close is seen and put back.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

logger = logging.getLogger(__name__)

READ = "mcp__host__task_read"
UPDATE = "mcp__host__task_update"
TOOLS = (READ, UPDATE)

DONE_BY = "evidence"            # todos.closed_by: a run closed it on what it read
DROPPED_BY = "dropped"          # todos.closed_by: not his, or overtaken
CLOSED_BY = (DONE_BY, DROPPED_BY)
NOTES = "notes"                 # an entry's item: what runs noted on it, newest last
WHY_MIN = 12

READ_DESCRIPTION = (
    f"ONE ITEM OF {_OWNER_FIRST.upper()}'S TASK LIST, WHOLE, by the reference open_work printed for it ([E12]): where it "
    "came from and when, whose it is, its deadline and priority, what was already noted on it, the card waiting on it, "
    "and its task's runs and latest ledger lines. Read-only. Read an item before saying what it is about or closing it.")
READ_SCHEMA = {"type": "object", "required": ["ref"], "properties": {
    "ref": {"type": "string", "description": "the item's reference from open_work: E12 (an entry) or T34 (a task)"}}}

UPDATE_DESCRIPTION = (
    f"CHANGE ONE ITEM OF {_OWNER_FIRST.upper()}'S TASK LIST, by its reference from open_work. Use it whenever what you "
    "read in a run shows an item on his list is finished, another person's, or overtaken. state done: something you "
    "read in this run shows it is finished (the sent email, the merged change, his own words). state dropped: it is not "
    "his to do (another person's), or it was overtaken by something newer. Both need `why`: one line naming what shows "
    "it, with the date or the person. state open: put back an entry that was closed by mistake. Also sets its deadline "
    "(due), priority and tags, or leaves a note about where it stands. This is the list's own bookkeeping: it sends "
    "nothing and asks nobody. Never close an item on a guess: when you could not confirm it, leave it open and note "
    "what you found. IT ALSO KEEPS THE PROGRESS NOTE of the task this run is working on: before you finish, every "
    "time, call it with `done` (what this run finished) and `left` (everything still left on that task, [] when "
    "nothing is), leaving ref out. The next run on the task starts from that note.")
UPDATE_SCHEMA = {"type": "object", "required": [], "properties": {
    "ref": {"type": "string", "description": "the item's reference from open_work: E12 (an entry) or T34 (a task); "
                                             "leave out for the task this run is working on"},
    "done": {"type": "array", "items": {"type": "string"},
             "description": "progress note: what this run finished on the task, one short line each; added to the note"},
    "left": {"type": "array", "items": {"type": "string"},
             "description": "progress note: everything still left on the task now, one short line each; replaces the "
                            "list, [] when nothing is left"},
    "state": {"type": "string", "enum": ["done", "dropped", "open"]},
    "why": {"type": "string", "description": "for done or dropped: one line naming what shows it, with its date or person"},
    "due": {"type": "string", "description": "the day it is due: 'Friday', 'tomorrow', '2027-01-04'; 'none' takes it off"},
    "priority": {"type": "string", "enum": ["urgent", "high", "normal", "low"]},
    "tags": {"type": "array", "items": {"type": "string"}},
    "note": {"type": "string", "description": "one line on where it stands, kept on the item"}}}

_REF = re.compile(r"^\W*([ETet])\s*#?\s*(\d+)\W*$")


def _owner(manager: Any, request: Any) -> bool:
    return bool(manager is not None and request is not None
                and getattr(manager, "_is_owner_request", lambda _: False)(request))


def find(store: Any, ref: Any) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    """(the entry, its task's id) a reference stands for; (None, None) when it names nothing."""
    from . import todos
    m = _REF.match(str(ref or ""))
    if not m:
        return None, None
    kind, num = m.group(1).upper(), int(m.group(2))
    if not (todos.enabled() and todos.ensure(store)):
        # No to-do log here: a task is still read and kept by its own number, an entry names nothing.
        return (None, num) if kind == "T" and store.get_task(num) is not None else (None, None)
    if kind == "E":
        e = todos.get(store, num)
        return (e, int(e["task_id"]) if e and e.get("task_id") is not None else None) if e else (None, None)
    if store.get_task(num) is None:
        return None, None
    rows = todos._rows(store, "SELECT id FROM todos WHERE task_id = ? ORDER BY (closed_at IS NULL) DESC, id DESC LIMIT 1", (num,))
    return (todos.get(store, int(rows[0]["id"])) if rows else None), num


def request_of(store: Any, e: Dict[str, Any]) -> Any:
    """The ask an entry stands on: the one waiting on him, else its task's newest (as outside.units reads it)."""
    from . import outside
    rid = e.get("card_request_id") or e.get("request_id")
    req = store.get_request(int(rid)) if rid else None
    if e.get("source") == "task" and e.get("task_id") is not None:
        rows = store.requests_for_task(int(e["task_id"]))
        waits = [r for r in rows if r.state in outside.WAITING]
        req = waits[-1] if waits else rows[-1] if rows else None
    return req


def _day(at: Any) -> str:
    from . import outside
    return outside._clock(float(at)) if at else ""


def noted(e: Dict[str, Any]) -> List[str]:
    """What runs noted on an entry and how it was closed, oldest first."""
    item = e.get("item") or {}
    out = [f"{_day(n.get('at'))}: {n.get('line')}" for n in item.get(NOTES) or [] if isinstance(n, dict) and n.get("line")]
    return out


def closed_line(e: Dict[str, Any]) -> str:
    """How an entry closed from here reads back in the list."""
    why = str(((e.get("item") or {}).get("closed") or {}).get("why") or "")
    word = "dropped" if e.get("closed_by") == DROPPED_BY else "closed as done"
    return f"{word} by the assistant, {_day(e.get('closed_at'))}" + (f": {why}" if why else "")


# -- reading one item ------------------------------------------------------------------------------------------

def run_read(args: Dict[str, Any], manager: Any, request: Any) -> str:
    from . import outside, todos
    from . import task as taskmod
    if not _owner(manager, request):
        return f"Only {_OWNER_FIRST}, in his own chat, can read his task list."
    store = manager.store
    e, task_id = find(store, (args or {}).get("ref"))
    if e is None and task_id is None:
        return "No item has that reference. Call open_work for the list and its references."
    now = time.time()
    out: List[str] = []
    if e is not None:
        meta = todos._task_meta(store, [task_id]).get(task_id) if task_id is not None else None
        c = todos.carried(e, meta, now)
        item, origin = e.get("item") or {}, e.get("origin") or {}
        whose = "waiting on him" if e["state"] == "waiting" else ("his" if e["path"] == "owner" else "the assistant's")
        state = closed_line(e) if e.get("closed_by") in CLOSED_BY else (
            f"closed ({e.get('closed_by') or 'done'}), {_day(e.get('closed_at'))}" if e.get("closed_at") is not None
            else todos.STATE_WORDS.get(e["state"], e["state"]))
        out += [f"[E{int(e['id'])}] {e['title']}",
                f"state: {state} | whose: {whose} | list: {e['workstream'] or todos.UNSORTED_NAME}",
                "came from: " + " ".join(x for x in (str(origin.get("source") or origin.get("kind") or e["source"]),
                                                     f"({origin.get('who')})" if origin.get("who") else "",
                                                     f"on {origin.get('surface')}" if origin.get("surface") else "") if x)
                + f" | logged {_day(e['created_at'])} ({c['open_days']} days ago)",
                "deadline: " + (_day(c["deadline"]) + (" (passed)" if c["overdue"] else "") if c["deadline"] else "none")
                + f" | priority: {c['priority']}" + (f" | tags: {', '.join(c['tags'])}" if c["tags"] else "")]
        raw = item.get("item") if isinstance(item.get("item"), dict) else {}
        words = " ".join(str(raw.get(k) or "") for k in ("from", "subject", "title", "detail", "gist") if raw.get(k))
        if words:
            out.append("the item itself: " + words[:1500])
        if item.get("comment"):
            out.append("his comment: " + str(item["comment"])[:800])
        himself = outside.said(item.get(outside.NOTE))
        if himself:
            out.append(himself)
        out += ["noted: " + n for n in noted(e)]
        req = request_of(store, e)
        if req is not None:
            out.append(f"its ask: {req.summary} ({req.state}), asked {_day(req.created_at)}"
                       + (f" by {req.sender_name}" if req.sender_name else ""))
    if task_id is not None:
        t = store.task_with_events(int(task_id), limit=6)
        f = taskmod.facts(store, int(task_id))
        if t:
            runs = f.get("runs") or {}
            out.append(f"task T{int(task_id)}: {t.title} | state: {t.state} | kind: {f.get('kind')} | runs: "
                       + (", ".join(f"{n} {s}" for s, n in (runs.get("by_state") or {}).items()) or "none")
                       + (f" | next timer {_day(f['next_at'])}" if f.get("next_at") else ""))
            why = (f.get("state") or {}).get("state_why")
            if why:
                out.append(f"  its state was set by {(f.get('state') or {}).get('state_by')}: {why}")
            from . import taskgraph, taskprogress
            whole = store.get_task(int(task_id))
            out += ["  " + x for x in taskprogress.lines_of(whole)]
            mark = (whole.meta or {}).get(taskmod.GRAPH) or {}
            if mark.get("at"):
                out.append(f"  in memory: its card, as it stood {_day(mark['at'])}")
            held = taskgraph.related(store, whole)
            if held:
                out += ["  what memory holds about it:"] + ["    " + x for x in held]
            out += [f"  - {_day(ev['created_at'])} {ev['kind']}: {str(ev['text'])[:400]}" for ev in t.get("events") or []]
            if f.get("links"):
                out.append("  links: " + ", ".join(f["links"][:6]))
    return "\n".join(out)


# -- changing one item -----------------------------------------------------------------------------------------

def _note(store: Any, e: Dict[str, Any], line: str, request: Any, now: float) -> None:
    from . import todos
    todos.note_outside(store, int(e["id"]), NOTES, {"id": f"run:{getattr(request, 'id', 0)}:{int(now * 1000)}",
                                                     "at": now, "line": line}, 10)


def _keep_closed_why(store: Any, todo_id: int, why: str, now: float) -> None:
    import json
    from . import todos
    e = todos.get(store, todo_id) or {}
    item = {**(e.get("item") or {}), "closed": {"why": why, "at": now}}
    todos._write(store, "UPDATE todos SET item_json = ? WHERE id = ?", (json.dumps(item), int(todo_id)))


async def run_update(args: Dict[str, Any], manager: Any, request: Any, *, by: str = "") -> str:
    """The host tool. Never raises; every refusal says what to do instead. `by`: "owner" when the change is the owner's
    own (console/api.py), kept as who moved the task, who closed the entry and who kept the note; else it is the run's."""
    from . import outside, todos
    closed_by = by if by else DONE_BY if str((args or {}).get("state") or "").strip().lower() == "done" else DROPPED_BY
    if not _owner(manager, request):
        return f"Only {_OWNER_FIRST}'s own request can change his task list."
    args = args or {}
    store = manager.store
    ref = args.get("ref")
    if str(ref or "").strip().lower() in ("", "this", "this task"):
        own = store.task_id_for_request(int(getattr(request, "id", 0) or 0))    # the task this run is working on
        ref = f"T{int(own)}" if own else ""
    e, task_id = find(store, ref)
    if e is None and task_id is None:
        return "No item has that reference. Call open_work for the list and its references."
    state = str(args.get("state") or "").strip().lower()
    why = " ".join(str(args.get("why") or "").split())
    if state and state not in ("done", "dropped", "open"):
        return "state is done, dropped or open."
    if state in ("done", "dropped") and len(why) < WHY_MIN:
        return ("Not changed: closing an item needs `why`, one line naming what shows it (the sent email and its date, "
                "the person whose it is, what overtook it).")
    now = time.time()
    did: List[str] = []
    name = e["title"] if e is not None else store.get_task(int(task_id)).title

    # Its deadline, priority and tags.
    meta: Dict[str, Any] = {}
    if args.get("priority") is not None:
        word = str(args["priority"]).strip().lower()
        meta["priority"] = None if word in ("normal", "none", "") else word
    if args.get("due") is not None:
        day = str(args["due"]).strip()
        meta["due_at"] = None if day.lower() in ("none", "") else (todos.when_day(day, now) or day)
    try:
        if meta and e is not None and e.get("closed_at") is None:
            todos.set_meta(store, int(e["id"]), **meta)
        elif meta and task_id is not None:
            store.set_task_meta(int(task_id), **meta)
        elif meta:
            return "Not changed: that entry is closed. Put it back first (state open)."
        if args.get("tags") is not None:
            if task_id is None:
                return "Not changed: only an item with a task behind it carries tags."
            store.set_task_meta(int(task_id), tags=args["tags"])
            meta["tags"] = args["tags"]
    except ValueError as exc:
        return f"Not changed: {exc}."
    if meta:
        did.append("set " + ", ".join(k.replace("due_at", "its deadline").replace("priority", "its priority") for k in meta))

    note = " ".join(str(args.get("note") or "").split())
    if note:
        if e is not None:
            _note(store, e, note, request, now)
        if task_id is not None and not outside._shared_task(store, task_id):
            store.task_event(int(task_id), "note", note, request_id=getattr(request, "id", None))
        did.append("noted")

    if args.get("done") is not None or args.get("left") is not None:
        from . import taskprogress
        if task_id is None or outside._shared_task(store, task_id):
            return "Not changed: only an item with a task of its own behind it keeps a progress note."
        taskprogress.write(store, int(task_id), done=args.get("done"), left=args.get("left"),
                           request=getattr(request, "id", None), by=by or taskprogress.BY_RUN, now=now)
        did.append("kept its progress note")

    if state in ("done", "dropped"):
        line = ("Closed as done: " if state == "done" else "Dropped: ") + why
        if e is not None and e.get("closed_at") is not None:
            return f"{name} is already closed."
        if e is not None and e.get("source") == "goal":
            return "Not changed: a goal's step is changed through the goal's own tools."
        if e is not None:
            req = request_of(store, e)
            if req is not None and req.state in todos._RUNNING:
                return "Not changed: it is being worked right now. Stop that work first, or wait for it."
            unit = outside._unit(store, todo=e, req=req, refs=[])
            entry = {"id": f"run:{getattr(request, 'id', 0)}:{int(now * 1000)}", "act": "run", "at": now,
                     "outcome": "settled", "line": line}
            ok = await outside.settle(manager, unit, entry, closed_by=closed_by,
                                      task_state="done" if state == "done" else "closed", by=by)
            if not ok:
                return "Not changed: it moved on while this ran (its card was answered, or its work started). Read it again."
            _keep_closed_why(store, int(e["id"]), why, now)
        if task_id is not None and not outside._shared_task(store, task_id):
            t = store.get_task(int(task_id))
            others = [r for r in store.requests_for_task(int(task_id)) if r.state in outside.WAITING + todos._WAITING + todos._RUNNING]
            if t is not None and t.is_open and (e is None or not others):
                store.task_event(int(task_id), "done" if state == "done" else "note", line,
                                 request_id=getattr(request, "id", None), state="done" if state == "done" else "closed",
                                 by=by)
        did.append("closed it as done" if state == "done" else "dropped it")
        logger.info("[tasktools] %s %s by a run of #%s", args.get("ref"), state, getattr(request, "id", "?"))

    if state == "open":
        if e is None or e.get("closed_at") is None:
            return f"{name} is open already."
        if task_id is not None:
            return ("Not put back: its task has ended, and the list follows its task. Ask for the work again and it is "
                    "open again.")
        todos.reopen(store, int(e["id"]))
        _note(store, e, "Put back on the list" + (f": {why}" if why else "."), request, now)
        did.append("put it back on the list")

    if not did:
        return "Nothing to change was named: give done and left, state, due, priority, tags or note."
    return f"{name}: " + ", ".join(did) + "."
