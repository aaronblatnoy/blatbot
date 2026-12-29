"""A task as one object: its fields, its metadata, and the one way its state changes.

The owner (2026-12-28), told that a task was a bare database row anything could write any state on: "there should be
[a Task object]. with a bunch of metadata."

``Task`` is what ``Store.get_task`` and every list built on it return. It is a dict, so code that reads ``t["title"]``
goes on as before, with its fields as attributes and its metadata parsed (``meta``).

Four kinds of metadata, told apart by who keeps them:

* set on it (FIELDS): priority, due_at, tags, parent_id, links. Checked in code by ``clean``; written only by
  ``Store.set_task_meta``.
* kept by code when its state changes (STATE_FIELDS): state_from, state_at, state_by, state_event, state_why,
  started_at, closed_at, reopened. Written only by ``moved``. None of them holds a message's words: ``state_event``
  names the ledger line that has them, so a task read in one chat never carries what was said in another.
  His own message sets the first two when it states them (``stated``): "by Friday", "urgent", "no rush".
* kept by its runs (PROGRESS): its progress note, what is done and what is left (gate/taskprogress.py). Written only
  by ``Store.set_task_progress``.
* read back when asked for (``facts``): its kind, where it was asked and by whom, whose it is, its runs, its goal, its
  subtasks, what fires next. Never stored, so it cannot disagree with the record it comes from.

State. ``moved`` is the only function that decides what a state change writes, and every writer in the store goes
through it: a state that is not one of ``states()`` is refused, and a run's late report never reopens a task that was
closed (only the owner, or a new request on it, does).

``settle`` ends what nothing will carry on. A no, a lapsed ask and a failed run each leave their task open on purpose,
so that "try again" joins it; nothing ever came back to end it. A task whose last run ended that way, with nothing live,
timed, scheduled, linked to an open goal or waiting on it, takes the state its last run says once it has been quiet for
long enough. It keeps its place in time (``updated_at``), sends nothing and starts nothing. A task something still
carries stays open, but is no longer called running once no run of it is alive.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

PRIORITIES = ("low", "normal", "high", "urgent")
FIELDS = ("priority", "due_at", "tags", "parent_id", "links")
PROGRESS = "progress"           # the key of a task's progress note in its metadata (gate/taskprogress.py)
GRAPH = "graph"                 # where its card is in the graph memory, and the end it was written for (gate/taskgraph.py)
STATE_FIELDS = ("state_from", "state_at", "state_by", "state_event", "state_why", "started_at", "closed_at", "reopened")
ENDED_STATES = ("done", "failed", "closed")

# How a request reads once nothing more happens on it. Any other state counts as live.
_DECLINED = ("rejected", "cancelled", "declined", "declined_or_cancelled", "dismissed")
_REQUEST_ENDED = ("done", "failed", "expired") + _DECLINED

RUNNING_GRACE_S = 3600.0            # "running" with no run alive: long enough for a run that is being picked up again
DECLINED_QUIET_S = 86400.0          # after his no
UNFINISHED_QUIET_S = 7 * 86400.0    # after a failure or a lapsed ask: as long as the to-do log keeps it (todos.LAPSE_S)

_MAX_TAGS = 12
_MAX_LINKS = 20
_URL = re.compile(r"https?://[^\s<>\"'`\])}]+")


def states() -> Tuple[str, ...]:
    from .store import OPEN_STATES
    return tuple(OPEN_STATES) + ENDED_STATES


def check_state(state: str) -> str:
    if state not in states():
        raise ValueError(f"{state!r} is not a task state ({', '.join(states())})")
    return state


def parse_meta(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        got = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


class Task(dict):
    """One task: its row, its people and its metadata."""

    @classmethod
    def from_row(cls, row: Any, participants: Optional[List[Dict[str, Any]]] = None) -> "Task":
        d = dict(row)
        meta = parse_meta(d.pop("meta_json", None))
        got = cls(d)
        got["meta"] = meta
        got["participants"] = list(participants or [])
        return got

    @property
    def id(self) -> int:
        return int(self["id"])

    @property
    def title(self) -> str:
        return str(self.get("display_title") or self.get("title") or "")

    @property
    def summary(self) -> str:
        return str(self.get("summary") or "")

    @property
    def state(self) -> str:
        return str(self.get("state") or "open")

    @property
    def meta(self) -> Dict[str, Any]:
        return self.setdefault("meta", {})

    @property
    def participants(self) -> List[Dict[str, Any]]:
        return self.get("participants") or []

    @property
    def is_open(self) -> bool:
        return self.state not in ENDED_STATES

    @property
    def priority(self) -> str:
        return str(self.meta.get("priority") or "normal")

    @property
    def due_at(self) -> Optional[float]:
        return self.meta.get("due_at")

    @property
    def tags(self) -> List[str]:
        return list(self.meta.get("tags") or [])

    @property
    def links(self) -> List[str]:
        return list(self.meta.get("links") or [])

    @property
    def parent_id(self) -> Optional[int]:
        return self.meta.get("parent_id")

    @property
    def overdue(self) -> bool:
        return bool(self.is_open and self.due_at and float(self.due_at) < time.time())


# -- metadata set on a task -------------------------------------------------------------------------------

def _when(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("due_at must be a time")
    if isinstance(value, (int, float)):
        at = float(value)
    else:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from . import chatreply
        text = str(value).strip()
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("due_at must be an ISO date or time") from None
        if dt.tzinfo is None:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                dt = dt.replace(hour=23, minute=59)     # a bare day is due by the end of it
            dt = dt.replace(tzinfo=ZoneInfo(chatreply._default_tz()))
        at = dt.timestamp()
    if not 946684800 <= at <= 4102444800:               # 2000 to 2100: seconds, never milliseconds
        raise ValueError("due_at is not a plausible time")
    return at


def _words(values: Any, name: str) -> List[str]:
    if isinstance(values, str):
        values = values.split(",")
    if not isinstance(values, (list, tuple, set)):
        raise ValueError(f"{name} must be a list")
    out: List[str] = []
    for v in values:
        word = " ".join(str(v or "").split())
        if word and word not in out:
            out.append(word)
    return out


def clean(changes: Dict[str, Any], task_id: int = 0) -> Dict[str, Any]:
    """The changes as they are stored; None takes a field off. ValueError names the first thing wrong."""
    out: Dict[str, Any] = {}
    for key, value in changes.items():
        if key not in FIELDS:
            raise ValueError(f"{key} is not a field of a task ({', '.join(FIELDS)})")
        if value is None or value == "" or value == []:
            out[key] = None
        elif key == "priority":
            word = str(value).strip().lower()
            if word not in PRIORITIES:
                raise ValueError(f"priority must be one of {', '.join(PRIORITIES)}")
            out[key] = word
        elif key == "due_at":
            out[key] = _when(value)
        elif key == "tags":
            tags = list(dict.fromkeys(t.lower()[:40] for t in _words(value, "tags")))
            if len(tags) > _MAX_TAGS:
                raise ValueError(f"at most {_MAX_TAGS} tags")
            out[key] = tags
        elif key == "links":
            links = _words(value, "links")
            if len(links) > _MAX_LINKS or any(not _URL.fullmatch(u) for u in links):
                raise ValueError(f"links must be at most {_MAX_LINKS} web addresses")
            out[key] = links
        elif key == "parent_id":
            try:
                parent = int(value)
            except (TypeError, ValueError):
                raise ValueError("parent_id must be a task's number") from None
            if parent <= 0 or parent == int(task_id):
                raise ValueError("a task cannot be its own parent")
            out[key] = parent
    return out


def merged(meta: Dict[str, Any], changes: Dict[str, Any]) -> Dict[str, Any]:
    out = {**meta, **changes}
    return {k: v for k, v in out.items() if v is not None}


# -- a deadline and a priority he stated ---------------------------------------------------------------------

_SAID_PRIORITY = {
    "urgent": re.compile(r"\b(?:urgent(?:ly)?|asap|right away|right now|immediately|top priority|emergency|"
                         r"drop everything)\b", re.I),
    "high": re.compile(r"\b(?:important|high priority|priority|first thing|as soon as you can)\b", re.I),
    "low": re.compile(r"\b(?:no rush|no hurry|whenever|low priority|not urgent|eventually|back ?burner|"
                      r"when you (?:get|have) (?:a chance|time|a minute))\b", re.I),
}


def stated(message: Any, due: Any = None, priority: Any = None, now: Optional[float] = None) -> Dict[str, Any]:
    """The deadline and priority a reading of his message named (gate/understand.py), kept only when his own words
    carry them: the day must stand in his message word for word and be exactly one day (todos.when_day), and the
    priority must be one his message has the words for. Anything else is dropped: a task's metadata is never a
    guess."""
    out: Dict[str, Any] = {}
    said = " ".join(str(message or "").lower().split())
    day = " ".join(str(due or "").lower().split()) if isinstance(due, str) else ""
    if day and re.search(r"(?<![a-z0-9])" + re.escape(day) + r"(?![a-z0-9])", said):
        from . import todos
        at = todos.when_day(day, now)
        if at is not None:
            out["due_at"] = at
    level = str(priority or "").strip().lower() if isinstance(priority, str) else ""
    if level in _SAID_PRIORITY and _SAID_PRIORITY[level].search(said):
        out["priority"] = level
    return out


# -- the one way a state changes ---------------------------------------------------------------------------

def moved(row: Any, state: str, *, now: float, by: str = "", request_id: Optional[int] = None,
          event_id: Optional[int] = None, why: str = "") -> Optional[Dict[str, Any]]:
    """The columns this change writes on the task's row, or None when it changes nothing. ``by``: "owner", "run" or
    "code". ``why``: a fixed phrase of the code's own, never a message's words."""
    check_state(state)
    current = str(row["state"] or "open")
    if state == current:
        return None
    if current == "closed" and request_id and by != "owner" and state in ("open", "done", "failed"):
        logger.info("[task] T%s is closed; a run's late %r does not reopen it", row["id"], state)
        return None
    meta = parse_meta(row["meta_json"])
    meta.update(state_from=current, state_at=now, state_by=by or ("run" if request_id else "code"))
    for key, value in (("state_event", event_id), ("state_why", why)):
        if value:
            meta[key] = value
        else:
            meta.pop(key, None)
    if state == "running":
        meta.setdefault("started_at", now)
    if state in ENDED_STATES:
        meta["closed_at"] = now
    elif current in ENDED_STATES:
        meta.pop("closed_at", None)
        meta["reopened"] = int(meta.get("reopened") or 0) + 1
    return {"state": state, "meta_json": json.dumps(meta, sort_keys=True)}


# -- what is read back, never stored ------------------------------------------------------------------------

def _rows(store: Any, sql: str, params: Iterable[Any] = ()) -> List[Dict[str, Any]]:
    """Rows, or none when the table is not there (goals, to-dos and waits are each made only where they are on)."""
    with store._lock:
        try:
            return [dict(r) for r in store._db.execute(sql, tuple(params)).fetchall()]
        except Exception as exc:  # noqa: BLE001
            logger.debug("[task] read failed: %s", type(exc).__name__)
            try:
                store._db.rollback()
            except Exception:  # noqa: BLE001
                pass
            return []


def _kind(first: Any, title: str) -> str:
    if first is None:
        return "conversation"
    status = first.status or {}
    if first.schedule_id:
        return "scheduled"
    if status.get("goal_event"):
        return "goal step"
    if status.get("suggestion_id"):
        return "suggested"
    if "prepare" in status:
        return "prepared"
    if title.startswith("Code change in "):
        return "code"
    return "asked"


def facts(store: Any, task_id: int) -> Dict[str, Any]:
    """Everything known about one task from the records it is linked to. For the owner's own console only: it reads
    across chats."""
    task = store.get_task(int(task_id))
    if not task:
        return {}
    tid = int(task_id)
    reqs = sorted(store.console_task_requests([tid]).get(tid, []), key=lambda r: r.id)
    first, last = (reqs[0], reqs[-1]) if reqs else (None, None)
    by_state: Dict[str, int] = {}
    for r in reqs:
        by_state[str(r.state)] = by_state.get(str(r.state), 0) + 1
    events = _rows(store, "SELECT text, created_at FROM task_events WHERE task_id=? ORDER BY id", (tid,))
    origin = _rows(store, "SELECT mode FROM task_origins WHERE task_id=?", (tid,))
    todo = _rows(store, "SELECT path, state, due_at FROM todos WHERE task_id=? ORDER BY id DESC LIMIT 1", (tid,))
    timers = _rows(store, "SELECT due_at AS at FROM followups WHERE task_id=? AND status='pending' UNION ALL "
                          "SELECT next_run AS at FROM schedules WHERE task_id=? AND state='active' AND next_run IS NOT NULL",
                   (tid, tid))
    goal = _rows(store, "SELECT DISTINCT g.id, g.title, g.status FROM goals g JOIN goal_links l ON l.goal_id=g.id "
                        "WHERE l.request_id IN (SELECT id FROM requests WHERE task_id=?) ORDER BY g.id DESC", (tid,))
    links = list(task.links)
    for e in events:
        for url in _URL.findall(str(e["text"] or "")):
            url = url.rstrip(".,;:!?")
            if url not in links:
                links.append(url)
    return {
        "kind": _kind(first, str(task.get("title") or "")),
        "origin": {"surface": (origin[0]["mode"] if origin else "") or (first.mode if first else ""),
                   "chat_id": first.chat_id if first else "",
                   "asked_by": (first.sender_name or first.sender) if first else "",
                   "request_id": first.id if first else None},
        "held_by": ({"owner": "owner", "bot": "assistant"}.get(str(todo[0]["path"]), "") if todo else ""),
        "priority": task.priority,
        "due_at": task.due_at or (todo[0]["due_at"] if todo else None),
        "overdue": task.overdue,
        "tags": task.tags,
        "links": links,
        "parent_id": task.parent_id,
        "children": [int(r["id"]) for r in _children(store, tid)],
        "runs": {"total": len(reqs), "by_state": by_state,
                 "live": sum(1 for r in reqs if str(r.state) not in _REQUEST_ENDED),
                 "last": {"id": last.id, "state": last.state, "at": last.updated_at} if last else None},
        "scopes": sorted({s for r in reqs for s in r.scopes}),
        "next_at": min((float(t["at"]) for t in timers), default=None),
        "goals": goal,
        "events": len(events),
        "last_event_at": events[-1]["created_at"] if events else None,
        "state": {k: task.meta[k] for k in STATE_FIELDS if k in task.meta},
    }


def _children(store: Any, tid: int) -> List[Dict[str, Any]]:
    rows = _rows(store, "SELECT id, meta_json FROM tasks WHERE meta_json LIKE ? ORDER BY id", ('%"parent_id": ' + str(tid) + "%",))
    return [r for r in rows if parse_meta(r["meta_json"]).get("parent_id") == tid]


def parent_loops(store: Any, task_id: int, parent_id: int) -> bool:
    """Whether making ``parent_id`` this task's parent would make a loop."""
    seen, at = {int(task_id)}, int(parent_id)
    while at:
        if at in seen:
            return True
        seen.add(at)
        t = store.get_task(at)
        at = int((t.parent_id if t else 0) or 0)
    return False


# -- ending what nothing will carry on -----------------------------------------------------------------------

def ending(task_state: str, updated_at: float, request_states: List[str], now: float) -> Optional[Tuple[str, str]]:
    """(state, why) for an open task from its runs, oldest first, or None to leave it. Rules only."""
    if not request_states or any(s not in _REQUEST_ENDED for s in request_states):
        return None
    last, quiet = request_states[-1], now - float(updated_at)
    if last in _DECLINED:
        state, why, wait = "closed", "the last ask was declined", DECLINED_QUIET_S
    elif last == "expired":
        state, why, wait = "closed", "the last ask lapsed unanswered", UNFINISHED_QUIET_S
    elif last == "failed":
        state, why, wait = "failed", "the last run failed", UNFINISHED_QUIET_S
    else:
        # A finished run that left its task open did so on purpose (a reply is awaited); only a false "running" ends.
        state, why, wait = "done", "the last run finished", float("inf")
    if task_state == "running":
        wait = RUNNING_GRACE_S
    return (state, why) if quiet > wait else None


def settle(store: Any, now: Optional[float] = None, *, dry_run: bool = False) -> List[Dict[str, Any]]:
    """End every open task that nothing will carry on. Returns what it ended (or would end)."""
    from . import todos
    from .store import OPEN_STATES_SQL
    now = time.time() if now is None else now
    out: List[Dict[str, Any]] = []
    system = todos._system_titles()
    held = {int(r["task_id"]) for r in
            _rows(store, "SELECT task_id FROM followups WHERE status='pending'")
            + _rows(store, "SELECT task_id FROM schedules WHERE state IN ('active','paused','proposed')")
            # A task he made himself (gate/taskcmd.py), while its line is on his list: he ends it, never the clock.
            + _rows(store, "SELECT task_id FROM todos WHERE source='owner' AND closed_at IS NULL AND task_id IS NOT NULL")
            + _rows(store, "SELECT r.task_id AS task_id FROM goal_links l JOIN goals g ON g.id=l.goal_id "
                           "JOIN requests r ON r.id=l.request_id WHERE g.status NOT IN ('met','dropped')")
            if r["task_id"] is not None}
    for w in _rows(store, "SELECT waiter, target FROM waits WHERE state='open'"):
        for thing in (str(w["waiter"]), str(w["target"])):
            kind, _, key = thing.partition(":")
            if kind in ("task", "reply") and key.isdigit():
                held.add(int(key))
    runs: Dict[int, List[str]] = {}
    for r in _rows(store, "SELECT task_id, state FROM requests WHERE task_id IN "
                          f"(SELECT id FROM tasks WHERE state IN {OPEN_STATES_SQL}) ORDER BY id"):
        runs.setdefault(int(r["task_id"]), []).append(str(r["state"]))
    for t in _rows(store, f"SELECT id, title, state, updated_at FROM tasks WHERE state IN {OPEN_STATES_SQL} ORDER BY id"):
        tid = int(t["id"])
        if str(t["title"] or "").strip().lower() in system:
            continue
        if tid in held:
            # Something still carries it, so it stays open. It is not "running", though, when no run of it is alive.
            mine = runs.get(tid, [])
            end = (("open", "no run of it is alive") if str(t["state"]) == "running" and mine
                   and all(s in _REQUEST_ENDED for s in mine) and now - float(t["updated_at"]) > RUNNING_GRACE_S else None)
        else:
            end = ending(str(t["state"]), float(t["updated_at"]), runs.get(tid, []), now)
        if end is None:
            continue
        if dry_run or store.set_task_state(tid, end[0], why=end[1], touch=False):
            out.append({"id": tid, "title": t["title"], "was": t["state"], "state": end[0], "why": end[1]})
    if out and not dry_run:
        logger.info("[task] settled %d task(s) nothing will carry on: %s", len(out), ", ".join(f"T{o['id']}" for o in out))
    return out
