"""What waits on what: one shared record of "X is waiting on Y" for goals, goal steps, tasks and to-do entries,
and the rule, in code, that raises exactly one follow-up the moment the last thing a waiter waits on is done.

The owner (2026-12-16): goals and tasks need to be cognizant of their dependencies so that it can better fire
off events of things that need to be done.

Before this, only a goal's own steps knew what they waited on (gate/goalplan.py, the `after` of each activity),
and only a step of the same goal learned when its predecessor finished. A task or a to-do entry could not say
"this waits for that task, that goal, that step, a reply, or that date"; a goal could not wait on another goal.

Things are named by a short reference:

* ``goal:<id>``, ``step:<goal id>:<activity id>``, ``task:<id>``, ``todo:<id>``: a waiter, and what it may wait on;
* ``reply:<task id>``: a reply that lands on that task after the wait was recorded (an inbound task event);
* ``time:<epoch seconds>``: a set time (an ISO time is accepted and kept as seconds).

The record (table ``waits``): one row per waiter and thing waited on, with who recorded it (the owner on the
console, a run, code), its state (open, cleared, failed, removed), and once it cleared the follow-up it raised.
A goal's plan stays the only source of truth for its own steps: its ``after`` links and the to-do log's
``depends`` are read through the same API (``waits_on`` / ``waited_by``, origin "plan" or "todo") without being
copied, and goalplan.py's scheduling is unchanged.

The firing rule (``settle``), code only, never a model: when something finishes (a request or task reaches
done, a to-do entry closes, a goal is met, a goal step is done, a waited-on reply lands, a waited-on time
arrives) every open link to it is cleared. A waiter whose LAST open link just cleared gets exactly one
follow-up, due now, in the follow-up queue (kind "ready"), raised in the same transaction that cleared the
link, so a restart between the clearing and the firing still fires it once and never twice. The follow-up
loop puts it into the event inbox with its origin (what finished, the link, the follow-up id); its handler
(``on_ready``) sends the waiter down the path it already has: a goal or a goal step wakes its goal (its next
look starts what is ready, as before); a to-do entry or task on the assistant's path starts as the work it is;
one on the owner's path gets its one card through the to-do log's existing dispatch (todos.forward).

The holding rule: anything that still waits on something open is not started and not offered (todos.start
and todos.forward, a goal step's event, a goal's look skip it) until its last link clears. A link to something
that failed or was declined does not clear: the waiter is held up by it and offered to the owner once, through
the suggestion card path, so nothing waits forever in silence. Should that thing still finish later, the link
clears then like any other.

Nothing here loosens an approval: every write, send or merge inside any run still asks exactly as before. The
firing only decides WHEN something becomes ready.

``raise_followup`` is the one way to raise such a follow-up for a goal, step, task or to-do with a reason and an
origin; anything else that finds a waiter has something to do (comparing goals with what is new in memory, say)
calls it with a key of its own, and gets the same once-only follow-up through the same queue and handler.
"""
from __future__ import annotations

import json
import logging
import time
import weakref
from typing import Any, Dict, List, Optional, Tuple

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

logger = logging.getLogger(__name__)

WAITERS = ("goal", "step", "task", "todo")
TARGETS = WAITERS + ("reply", "time")
OPEN = ("open", "failed")          # a link that still holds its waiter
READY_KIND = "ready"               # the follow-up raised when a waiter's last link clears (or it is held up)
WAIT_KIND = "wait"                 # the timer of a link to a set time
ORIGINS = ("owner", "run", "code", "plan", "todo")
MAX_LINKS = 20                     # one waiter waits on at most this many things at once
_TIME_MIN, _TIME_MAX = 946684800.0, 4102444800.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS waits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  waiter TEXT NOT NULL,
  target TEXT NOT NULL,
  origin TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'open',
  why TEXT NOT NULL DEFAULT '',
  origin_json TEXT NOT NULL DEFAULT '{}',
  followup_id INTEGER,
  offered INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  cleared_at REAL,
  UNIQUE(waiter, target)
);
CREATE INDEX IF NOT EXISTS waits_target ON waits(target, state);
CREATE INDEX IF NOT EXISTS waits_waiter ON waits(waiter, state);
CREATE INDEX IF NOT EXISTS waits_followup ON waits(followup_id);
"""
SCHEMA_PG = (SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
             .replace("followup_id INTEGER", "followup_id BIGINT").replace(" REAL", " DOUBLE PRECISION"))


def available(store: Any) -> bool:
    return bool(getattr(store, "waits_available", False))


# -- references ----------------------------------------------------------------------------------------

def ref(kind: str, *parts: Any) -> str:
    return ":".join([kind] + [str(p) for p in parts])


def parse(value: Any) -> Tuple[str, List[str]]:
    """("task", ["12"]) for "task:12"; raises ValueError for anything that is not a reference."""
    text = str(value or "").strip()
    kind, _, rest = text.partition(":")
    parts = rest.split(":") if rest else []
    if kind == "step" and len(parts) == 2 and parts[0].isdigit() and parts[1]:
        return kind, parts
    if kind in ("goal", "task", "todo", "reply") and len(parts) == 1 and parts[0].isdigit():
        return kind, parts
    if kind == "time" and len(parts) >= 1:
        return kind, [rest]
    if kind == "event" and parts:
        return kind, [rest]
    raise ValueError(f"{text or 'nothing'} is not something that can be waited on")


def normalize(value: Any) -> str:
    """The one spelling of a reference (a time as whole epoch seconds)."""
    kind, parts = parse(value)
    if kind == "time":
        from .goalplan import set_time
        at = set_time(parts[0] if not parts[0].replace(".", "", 1).isdigit() else float(parts[0]))
        if at is None or not (_TIME_MIN <= at <= _TIME_MAX):
            raise ValueError("that time cannot be read")
        return ref("time", int(at))
    return ref(kind, *parts)


# -- storage -------------------------------------------------------------------------------------------

def _rows(store: Any, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
    with store._lock:
        return [dict(r) for r in store._db.execute(sql, params).fetchall()]


def _one(store: Any, sql: str, params: Tuple[Any, ...] = ()) -> Optional[Dict[str, Any]]:
    rows = _rows(store, sql, params)
    return rows[0] if rows else None


def _decode(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    try:
        out["origin_info"] = json.loads(out.pop("origin_json", None) or "{}")
    except (TypeError, ValueError):
        out["origin_info"] = {}
    return out


def link(store: Any, link_id: int) -> Optional[Dict[str, Any]]:
    row = _one(store, "SELECT * FROM waits WHERE id=?", (int(link_id),))
    return _decode(row) if row else None


def _insert_ready(store: Any, waiter: str, note: str, now: float, kind: str = READY_KIND,
                  due: Optional[float] = None) -> int:
    """One follow-up in the queue, inside the caller's lock and transaction (not committed here)."""
    from .manager import OWNER_THREAD
    sql = ("INSERT INTO followups(task_id,request_id,chat_id,requester,scopes_json,due_at,note,status,created_at,kind) "
           "VALUES(?,?,?,?,?,?,?,?,?,?)")
    params = (0, 0, OWNER_THREAD, waiter, "[]", float(now if due is None else due), note[:400], "pending", now, kind)
    if store._is_pg:
        return int(store._db.execute(sql + " RETURNING id", params).fetchone()["id"])
    return int(store._db.execute(sql, params).lastrowid)


# -- what a reference stands for ----------------------------------------------------------------------

def _task_state(store: Any, tid: int) -> Optional[str]:
    t = _one(store, "SELECT state FROM tasks WHERE id=?", (int(tid),))
    if t is None:
        return None
    st = str(t.get("state") or "")
    if st in ("done", "closed"):
        return "done"
    if st == "failed":
        return "failed"
    reqs = _rows(store, "SELECT state FROM requests WHERE task_id=? ORDER BY id DESC LIMIT 20", (int(tid),))
    from . import todos
    if reqs and not any(str(r["state"]) in todos._WAITING + todos._RUNNING for r in reqs):
        latest = str(reqs[0]["state"])
        if latest == "done":
            return "done"
        if latest in todos._DECLINED:
            return "failed"
    return "open"


def _goal_and_step(store: Any, gid: int, aid: Optional[str]) -> Optional[str]:
    from . import goalplan, goals
    g = goals.get(store, int(gid))
    if g is None:
        return None
    if aid is None:
        return {"met": "done", "dropped": "failed"}.get(str(g.get("status")), "open")
    a = next((x for x in goalplan.activities(g.get("checklist") or []) if x["id"] == aid), None)
    if a is None:
        return "failed" if goalplan.is_plan(g.get("checklist")) else None
    if a["state"] == "done":
        return "done"
    if a["state"] in goalplan.STOPPED or g.get("status") == "dropped":
        return "failed"
    return "done" if g.get("status") == "met" else "open"


def state_of(store: Any, target: str, since: float = 0.0, now: Optional[float] = None) -> Optional[str]:
    """"open", "done" or "failed" for what a reference stands for right now; None when there is no such thing.
    A reply is done once one landed on its task after `since` (when the wait was recorded)."""
    kind, parts = parse(target)
    try:
        if kind == "goal":
            return _goal_and_step(store, int(parts[0]), None)
        if kind == "step":
            return _goal_and_step(store, int(parts[0]), parts[1])
        if kind == "task":
            return _task_state(store, int(parts[0]))
        if kind == "todo":
            from . import todos
            e = todos.get(store, int(parts[0]))
            if e is None:
                return None
            if e.get("closed_at") is None:
                return "open"
            return "failed" if e.get("closed_by") == "lapsed" else "done"
        if kind == "reply":
            if _one(store, "SELECT id FROM tasks WHERE id=?", (int(parts[0]),)) is None:
                return None
            hit = _one(store, "SELECT id FROM task_events WHERE task_id=? AND kind='inbound' AND created_at>? "
                              "ORDER BY id LIMIT 1", (int(parts[0]), float(since)))
            return "done" if hit else "open"
        if kind == "time":
            at = float(parts[0])
            return "done" if (time.time() if now is None else now) >= at else "open"
        if kind == "event":
            return "done"
    except (TypeError, ValueError):
        return None
    return None


def name_of(store: Any, target: str) -> str:
    """What a reference stands for, in a few words (its title)."""
    try:
        kind, parts = parse(target)
        if kind == "goal":
            from . import goals
            g = goals.get(store, int(parts[0]))
            return str(g["title"]) if g else "a goal"
        if kind == "step":
            from . import goalplan, goals
            g = goals.get(store, int(parts[0]))
            a = next((x for x in goalplan.activities((g or {}).get("checklist") or []) if x["id"] == parts[1]), None)
            return str(a["text"]) if a else "a goal step"
        if kind in ("task", "reply"):
            t = _one(store, "SELECT title, display_title FROM tasks WHERE id=?", (int(parts[0]),))
            title = str((t or {}).get("display_title") or (t or {}).get("title") or "a task")
            return title if kind == "task" else f"a reply on {title}"
        if kind == "todo":
            from . import todos
            e = todos.get(store, int(parts[0]))
            return str(e["title"]) if e else "a to-do"
        if kind == "time":
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(parts[0])))
        if kind == "event":
            return parts[0].split(":", 1)[0]
    except (TypeError, ValueError):
        pass
    return str(target)


# -- reading: what something waits on, what waits on it -----------------------------------------------

def _derived_on(store: Any, waiter: str) -> List[Dict[str, Any]]:
    """What a goal plan's `after` and the to-do log's `depends` already say this waits on (never copied)."""
    kind, parts = parse(waiter)
    out: List[Dict[str, Any]] = []
    if kind == "step":
        from . import goalplan, goals
        g = goals.get(store, int(parts[0]))
        acts = goalplan.activities((g or {}).get("checklist") or [])
        a = next((x for x in acts if x["id"] == parts[1]), None)
        for d in (a or {}).get("after") or []:
            out.append({"target": ref("step", parts[0], d), "origin": "plan"})
    elif kind == "todo":
        from . import todos
        e = todos.get(store, int(parts[0]))
        keys = [str(k) for k in (e or {}).get("depends") or []]
        if keys:
            marks = ",".join("?" for _ in keys)
            for r in _rows(store, f"SELECT id FROM todos WHERE source_key IN ({marks})", tuple(keys)):
                out.append({"target": ref("todo", r["id"]), "origin": "todo"})
    return out


def _derived_by(store: Any, target: str) -> List[Dict[str, Any]]:
    kind, parts = parse(target)
    out: List[Dict[str, Any]] = []
    if kind == "step":
        from . import goalplan, goals
        g = goals.get(store, int(parts[0]))
        for a in goalplan.activities((g or {}).get("checklist") or []):
            if parts[1] in (a.get("after") or []):
                out.append({"waiter": ref("step", parts[0], a["id"]), "origin": "plan"})
    elif kind == "todo":
        from . import todos
        e = todos.get(store, int(parts[0]))
        if e:
            pattern = "%" + json.dumps(e["source_key"]) + "%"
            for r in _rows(store, "SELECT id FROM todos WHERE depends_json LIKE ?", (pattern,)):
                out.append({"waiter": ref("todo", r["id"]), "origin": "todo"})
    return out


def _stored_on(store: Any, waiter: str, states: Tuple[str, ...] = OPEN) -> List[Dict[str, Any]]:
    marks = ",".join("?" for _ in states)
    return [_decode(r) for r in _rows(store, f"SELECT * FROM waits WHERE waiter=? AND state IN ({marks}) ORDER BY id",
                                      (waiter, *states))]


def _shown(store: Any, row: Dict[str, Any], side: str) -> Dict[str, Any]:
    other = row["target"] if side == "target" else row["waiter"]
    since = float(row.get("created_at") or 0)
    return {"id": row.get("id"), "ref": other, "kind": other.split(":", 1)[0], "name": name_of(store, other),
            "state": state_of(store, other, since) or "gone", "link": row.get("state") or "open",
            "origin": row.get("origin") or ""}


def waits_on(store: Any, waiter: str) -> List[Dict[str, Any]]:
    """What `waiter` waits on now: its open and held-up links, and what its plan or to-do entry already says.
    Each: {"id" (the link, None for one read from a plan), "ref", "kind", "name", "state", "link", "origin"}."""
    waiter = normalize(waiter)
    rows = _stored_on(store, waiter) if available(store) else []
    out = [_shown(store, r, "target") for r in rows]
    for d in _derived_on(store, waiter):
        shown = _shown(store, {"target": d["target"], "origin": d["origin"], "state": "open"}, "target")
        if shown["state"] != "done":
            out.append(shown)
    return out


def waited_by(store: Any, target: str) -> List[Dict[str, Any]]:
    """What waits on `target` now (the other side of waits_on)."""
    target = normalize(target)
    rows = ([_decode(r) for r in _rows(store, "SELECT * FROM waits WHERE target=? AND state IN ('open','failed') "
                                              "ORDER BY id", (target,))] if available(store) else [])
    out = [_shown(store, r, "waiter") for r in rows]
    for d in _derived_by(store, target):
        shown = _shown(store, {"waiter": d["waiter"], "origin": d["origin"], "state": "open"}, "waiter")
        if shown["state"] != "done":
            out.append(shown)
    return out


def fields(store: Any, thing: str) -> Dict[str, Any]:
    """The two plain fields the console adds wherever a goal, task or to-do entry is returned. Never raises."""
    try:
        return {"waits_on": waits_on(store, thing), "waited_by": waited_by(store, thing)}
    except Exception as exc:  # noqa: BLE001 - a read never breaks the page
        logger.debug("[deps] %s could not be read: %s", thing, exc)
        return {"waits_on": [], "waited_by": []}


def _aliases(store: Any, waiter: str) -> List[str]:
    """A to-do entry and the task it stands for are one thing: a wait on either holds both."""
    kind, parts = parse(waiter)
    out = [waiter]
    try:
        if kind == "todo":
            row = _one(store, "SELECT task_id FROM todos WHERE id=?", (int(parts[0]),))
            if row and row.get("task_id"):
                out.append(ref("task", row["task_id"]))
        elif kind == "task":
            for r in _rows(store, "SELECT id FROM todos WHERE task_id=? AND closed_at IS NULL", (int(parts[0]),)):
                out.append(ref("todo", r["id"]))
    except Exception:  # noqa: BLE001 - no to-do log: the reference alone
        pass
    return out


def holding(store: Any, waiter: str) -> List[Dict[str, Any]]:
    """The recorded links still holding `waiter` (and the task or to-do entry it is the same thing as)."""
    if not available(store):
        return []
    out: List[Dict[str, Any]] = []
    for w in _aliases(store, normalize(waiter)):
        out += _stored_on(store, w)
    return out


def held(store: Any, waiter: str) -> bool:
    """The holding rule: True while anything recorded it waits on is open or failed. Never raises."""
    try:
        return bool(holding(store, waiter))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[deps] could not read what holds %s: %s", waiter, exc)
        return False


# -- recording a link ---------------------------------------------------------------------------------

def _reaches(store: Any, start: str, goal: str, limit: int = 500) -> bool:
    """True when `start` waits, directly or through others, on `goal` (recorded and plan links alike)."""
    seen = {start}
    queue = [start]
    while queue and len(seen) < limit:
        cur = queue.pop(0)
        nxt = [r["target"] for r in _stored_on(store, cur)] + [d["target"] for d in _derived_on(store, cur)]
        for t in nxt:
            if t == goal:
                return True
            if t not in seen:
                seen.add(t)
                queue.append(t)
    return False


def add(store: Any, waiter: str, target: str, *, origin: str = "owner", now: Optional[float] = None) -> Dict[str, Any]:
    """Record that `waiter` waits on `target`. Refused (ValueError) when either does not exist, when it would
    make a loop, or when the waiter already waits on too many things. A link to something already done is kept
    as cleared and holds nothing; one to something that already failed holds its waiter, who is offered to the
    owner once. Returns the link."""
    if not available(store):
        raise ValueError("waits are unavailable")
    waiter, target = normalize(waiter), normalize(target)
    wkind, _ = parse(waiter)
    tkind, _ = parse(target)
    if wkind not in WAITERS:
        raise ValueError("only a goal, a goal step, a task or a to-do can wait")
    if tkind not in TARGETS:
        raise ValueError("that cannot be waited on")
    if waiter == target:
        raise ValueError("a thing cannot wait on itself")
    if state_of(store, waiter) is None:
        raise ValueError(f"{waiter} does not exist")
    now = time.time() if now is None else now
    state = state_of(store, target, now, now)
    if state is None:
        raise ValueError(f"{target} does not exist")
    if tkind == "time" and state == "done":
        raise ValueError("that time has already passed")
    existing = _one(store, "SELECT * FROM waits WHERE waiter=? AND target=?", (waiter, target))
    if existing and existing["state"] in OPEN:
        return _decode(existing)
    if _reaches(store, target, waiter):
        raise ValueError("that would make a loop: it already waits, through others, on this")
    if len(_stored_on(store, waiter)) >= MAX_LINKS:
        raise ValueError(f"it already waits on {MAX_LINKS} things")
    origin = origin if origin in ORIGINS else "code"
    first = "cleared" if state == "done" else "open"
    why = "already done" if state == "done" else ""
    with store._lock:
        try:
            if existing:
                store._db.execute("UPDATE waits SET state=?, why=?, origin=?, origin_json='{}', followup_id=NULL, "
                                  "offered=0, created_at=?, updated_at=?, cleared_at=? WHERE id=?",
                                  (first, why, origin, now, now, now if first == "cleared" else None,
                                   int(existing["id"])))
            else:
                store._db.execute("INSERT INTO waits(waiter,target,origin,state,why,created_at,updated_at,cleared_at) "
                                  "VALUES(?,?,?,?,?,?,?,?)",
                                  (waiter, target, origin, first, why, now, now, now if first == "cleared" else None))
            if tkind == "time" and first == "open":
                _arm_time(store, target, now)
            store._db.commit()
        except Exception:
            store._db.rollback()
            raise
    row = _decode(_one(store, "SELECT * FROM waits WHERE waiter=? AND target=?", (waiter, target)) or {})
    if state == "failed":
        _fail_link(store, row, f"{name_of(store, target)} did not go through", now)
        row = link(store, int(row["id"])) or row
    logger.info("[deps] %s waits on %s (%s, %s)", waiter, target, origin, row.get("state"))
    return row


def _arm_time(store: Any, target: str, now: float) -> None:
    """A link to a set time: one timer in the follow-up queue at that time (shared by every link to it)."""
    at = float(parse(target)[1][0])
    hit = store._db.execute("SELECT id FROM followups WHERE kind=? AND status='pending' AND due_at=?",
                            (WAIT_KIND, at)).fetchone()
    if not hit:
        _insert_ready(store, target, "Waiting for " + time.strftime("%Y-%m-%d %H:%M", time.localtime(at)), now,
                      kind=WAIT_KIND, due=at)


def remove(store: Any, link_id: int, *, by: str = "owner", now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The owner (or a run) takes a wait off: the waiter no longer waits on it. When it was the last thing
    holding the waiter, that is a clearing like any other: one follow-up. None when there is no such open link."""
    row = link(store, int(link_id))
    if row is None or row["state"] not in OPEN:
        return None
    now = time.time() if now is None else now
    origin = {"kind": "removed", "by": by, "cleared": row["target"], "link_id": int(row["id"])}
    _clear_link(store, row, f"{by} took the wait on {name_of(store, row['target'])} off", origin, now, state="removed")
    return link(store, int(link_id))


# -- the firing rule ------------------------------------------------------------------------------------

def _clear_link(store: Any, row: Dict[str, Any], why: str, origin: Dict[str, Any], now: float, *,
                state: str = "cleared") -> Optional[int]:
    """Clear one link; when it was its waiter's last open one, raise the one follow-up in the same transaction.
    Returns the follow-up's id, or None (another clearing got there first, or the waiter still waits)."""
    note = f"Ready: {name_of(store, row['waiter'])}: {why}"
    with store._lock:
        try:
            cur = store._db.execute("UPDATE waits SET state=?, why=?, origin_json=?, cleared_at=?, updated_at=? "
                                    "WHERE id=? AND state IN ('open','failed')",
                                    (state, why[:400], json.dumps(origin, default=str), now, now, int(row["id"])))
            if (cur.rowcount or 0) != 1:
                store._db.commit()
                return None
            left = store._db.execute("SELECT COUNT(*) AS n FROM waits WHERE waiter=? AND state IN ('open','failed')",
                                     (row["waiter"],)).fetchone()
            fid = None
            if int(left["n"] if left else 0) == 0:
                fid = _insert_ready(store, row["waiter"], note, now)
                store._db.execute("UPDATE waits SET followup_id=? WHERE id=?", (fid, int(row["id"])))
            store._db.commit()
        except Exception:
            store._db.rollback()
            raise
    if fid:
        logger.info("[deps] %s is ready (%s): follow-up #%s", row["waiter"], why, fid)
    return fid


def _fail_link(store: Any, row: Dict[str, Any], why: str, now: float) -> Optional[int]:
    """What a link waits on failed or was declined: the link holds its waiter, and the waiter is offered to the
    owner once (one follow-up per waiter, however many of its links fail)."""
    origin = {"kind": "failed", "target": row["target"], "link_id": int(row["id"])}
    note = f"Held up: {name_of(store, row['waiter'])}: {why}"
    with store._lock:
        try:
            cur = store._db.execute("UPDATE waits SET state='failed', why=?, origin_json=?, updated_at=? "
                                    "WHERE id=? AND state='open'",
                                    (why[:400], json.dumps(origin), now, int(row["id"])))
            if (cur.rowcount or 0) != 1:
                store._db.commit()
                return None
            told = store._db.execute("SELECT id FROM waits WHERE waiter=? AND offered=1 AND state='failed'",
                                     (row["waiter"],)).fetchone()
            fid = None
            if not told:
                fid = _insert_ready(store, row["waiter"], note, now)
                store._db.execute("UPDATE waits SET offered=1, followup_id=? WHERE id=?", (fid, int(row["id"])))
            store._db.commit()
        except Exception:
            store._db.rollback()
            raise
    logger.info("[deps] %s is held up: %s", row["waiter"], why)
    return fid


def _settle_rows(store: Any, rows: List[Dict[str, Any]], now: float, finished: Optional[Dict[str, Any]] = None) -> List[int]:
    raised: List[int] = []
    for row in rows:
        st = state_of(store, row["target"], float(row.get("created_at") or 0), now)
        what = name_of(store, row["target"])
        fid = None
        if st == "done":
            origin = {"kind": "finished", "finished": row["target"], "link_id": int(row["id"]), **(finished or {})}
            fid = _clear_link(store, row, f"{what} is done", origin, now)
        elif st is None and row["state"] == "open":
            fid = _fail_link(store, row, f"{what} is gone", now)
        elif st == "failed" and row["state"] == "open":
            fid = _fail_link(store, row, f"{what} did not go through", now)
        if fid:
            raised.append(fid)
    return raised


def settle(store: Any, target: str, *, now: Optional[float] = None,
           finished: Optional[Dict[str, Any]] = None) -> List[int]:
    """Something changed: every open link to it (a goal's links include its steps') is looked at, in code, and
    cleared, held or left. Returns the follow-ups raised. Never raises."""
    if not available(store):
        return []
    try:
        target = normalize(target)
        now = time.time() if now is None else now
        kind, parts = parse(target)
        if kind == "goal":
            rows = _rows(store, "SELECT * FROM waits WHERE (target=? OR target LIKE ?) AND state IN ('open','failed')",
                         (target, f"step:{parts[0]}:%"))
        else:
            rows = _rows(store, "SELECT * FROM waits WHERE target=? AND state IN ('open','failed')", (target,))
        return _settle_rows(store, rows, now, finished)
    except Exception as exc:  # noqa: BLE001 - the change itself already happened
        logger.warning("[deps] could not settle %s: %s", target, exc)
        return []


def sweep(store: Any, now: Optional[float] = None) -> List[int]:
    """The safety net, run by the follow-up loop on each of its ticks: every open link is looked at once more, so a
    finish nobody announced (or one lost to a restart) still clears its waiters, once. A set time is left to its
    own timer. Never raises."""
    if not available(store):
        return []
    try:
        now = time.time() if now is None else now
        rows = _rows(store, "SELECT * FROM waits WHERE state IN ('open','failed') AND target NOT LIKE ? "
                            "ORDER BY id LIMIT 2000", ("time:%",))
        return _settle_rows(store, rows, now)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[deps] sweep failed: %s", exc)
        return []


def raise_followup(store: Any, waiter: str, reason: str, origin: Dict[str, Any], *, key: str,
                   now: Optional[float] = None) -> Optional[int]:
    """Raise ONE follow-up for a goal, goal step, task or to-do entry, with a reason and an origin, into the
    follow-up queue (due now); it reaches the event inbox and the same handler as a cleared wait (on_ready). The
    same waiter and key never raise twice, also across a restart. Returns the follow-up id, or None when this key
    already raised one (or the waiter does not exist)."""
    if not available(store):
        return None
    waiter = normalize(waiter)
    if parse(waiter)[0] not in WAITERS or state_of(store, waiter) is None:
        return None
    now = time.time() if now is None else now
    target = ref("event", str(key)[:200])
    kind = str((origin or {}).get("kind") or "code")
    note = f"{name_of(store, waiter)}: {reason}"
    with store._lock:
        try:
            cur = store._db.execute("INSERT INTO waits(waiter,target,origin,state,why,origin_json,created_at,updated_at,"
                                    "cleared_at) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(waiter, target) DO NOTHING",
                                    (waiter, target, kind if kind in ORIGINS else "code", "cleared", reason[:400],
                                     json.dumps(origin or {}, default=str), now, now, now))
            if (cur.rowcount or 0) != 1:
                store._db.commit()
                return None
            fid = _insert_ready(store, waiter, note, now)
            store._db.execute("UPDATE waits SET followup_id=? WHERE waiter=? AND target=?", (fid, waiter, target))
            store._db.commit()
        except Exception:
            store._db.rollback()
            raise
    return fid


# -- as things change -------------------------------------------------------------------------------------

_LIVE: "weakref.WeakSet[Any]" = weakref.WeakSet()


def watch(store: Any) -> None:
    """Listen to this store's changes (Store.notify_change): a finish settles its waiters at once."""
    _LIVE.add(store)
    from .store import Store
    if _on_change not in Store.CHANGE_LISTENERS:
        Store.CHANGE_LISTENERS.append(_on_change)


def begin(manager: Any) -> None:
    """Wired at start-up with the other loops (never in the replay harness, which builds the gate without them)."""
    watch(manager.store)


def _on_change(store: Any, kind: str, key: Any) -> None:
    if store not in _LIVE or not available(store):
        return
    try:
        if kind in ("task", "task_state"):
            settle(store, ref("task", int(key)))
        elif kind == "request":
            tid = store.task_id_for_request(int(key))
            if tid:
                settle(store, ref("task", int(tid)), finished={"request_id": int(key)})
        elif kind == "goal":
            settle(store, ref("goal", int(key)))
        elif kind == "todo":
            settle(store, ref("todo", int(key)))
        elif kind == "reply":
            settle(store, ref("reply", int(key)))
    except Exception as exc:  # noqa: BLE001 - a listener never fails the write
        logger.debug("[deps] change %s %s: %s", kind, key, exc)


# -- the follow-up's way back: the inbox event and its handler ---------------------------------------------

def _link_for(store: Any, followup_id: int) -> Optional[Dict[str, Any]]:
    row = _one(store, "SELECT * FROM waits WHERE followup_id=? ORDER BY id LIMIT 1", (int(followup_id),))
    return _decode(row) if row else None


def event_meta(store: Any, row: Dict[str, Any]) -> Dict[str, Any]:
    """What the follow-up's inbox event carries beside its id: its origin (what finished, which link, the
    follow-up), so the event says where it came from."""
    if row.get("kind") == WAIT_KIND:
        return {"origin": {"kind": "time", "time": str(row.get("requester") or ""), "followup_id": int(row["id"])}}
    lk = _link_for(store, int(row["id"])) or {}
    origin = dict(lk.get("origin_info") or {})
    origin.update({"followup_id": int(row["id"]), "waiter": lk.get("waiter") or str(row.get("requester") or ""),
                   "link_id": lk.get("id")})
    origin.setdefault("kind", "finished")
    return {"origin": origin}


async def time_fired(manager: Any, row: Dict[str, Any]) -> None:
    """A set time some link waits on came (the follow-up loop, kind "wait"): its links clear now."""
    store = manager.store
    try:
        target = str(row.get("requester") or "")
        raised = settle(store, target, finished={"timer_id": int(row["id"])})
        store.finish_followup(int(row["id"]), f"time came; {len(raised)} ready")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[deps] time #%s: %s", row.get("id"), exc)


async def on_ready(manager: Any, row: Dict[str, Any]) -> str:
    """The follow-up of a waiter whose last wait cleared (or that is held up) came back through the event inbox.
    Code sends it down the path it already has. Returns what was done, in a word or two. Never raises."""
    store = manager.store
    done = "nothing"
    try:
        lk = _link_for(store, int(row["id"]))
        if lk is None:
            done = "no link"
        elif lk["state"] == "failed":
            done = await _offer_held(manager, lk)
        elif held(store, lk["waiter"]):
            done = "still held"
        else:
            done = await _go(manager, lk["waiter"], lk)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[deps] follow-up #%s: %s", row.get("id"), exc)
        done = "failed"
    try:
        store.finish_followup(int(row["id"]), done)
    except Exception:  # noqa: BLE001
        pass
    return done


def _todo_entry(store: Any, waiter: str) -> Optional[Dict[str, Any]]:
    from . import todos
    kind, parts = parse(waiter)
    if kind == "todo":
        return todos.get(store, int(parts[0]))
    if kind == "task":
        rows = _rows(store, "SELECT id FROM todos WHERE task_id=? AND closed_at IS NULL ORDER BY id LIMIT 1",
                     (int(parts[0]),)) if todos.ensure(store) else []
        return todos.get(store, int(rows[0]["id"])) if rows else None
    return None


async def _go(manager: Any, waiter: str, lk: Dict[str, Any]) -> str:
    store = manager.store
    kind, parts = parse(waiter)
    why = str(lk.get("why") or "what it waited on is done")
    if kind in ("goal", "step"):
        from . import goalbeat, goalmemory
        if kind == "goal" and goalmemory.is_memory(lk.get("origin_info")):
            # Something new in memory bears on the goal (goalmemory.compare): its reason and facts go in the
            # goal's log and the goal looks at it as news.
            goalmemory.arrived(store, int(parts[0]), why, lk["origin_info"])
            return "woke its goal"
        what = f"{name_of(store, waiter)}: {why}" if kind == "step" else why
        goalbeat.wake(store, int(parts[0]), what, kind="dependency")
        return "woke its goal"
    from . import todos
    e = _todo_entry(store, waiter)
    if e is not None and e.get("closed_at") is None:
        if e["path"] == "owner":
            return f"to-do {await todos.forward(manager, int(e['id']))}"
        if not e.get("task_id"):
            return "started" if await todos.start(manager, int(e["id"])) else "not started"
    tid = int(parts[0]) if kind == "task" else int((e or {}).get("task_id") or 0)
    if tid:
        return await _continue_task(manager, tid, lk, why)
    return "nothing to start"


async def _continue_task(manager: Any, task_id: int, lk: Dict[str, Any], why: str) -> str:
    """A task on the assistant's path starts again as the work it is: the same follow-up run a timer set on it
    would start (manager._run_followup), with the scopes its last request had and never more."""
    store = manager.store
    rows = _rows(store, "SELECT id FROM requests WHERE task_id=? ORDER BY id DESC LIMIT 1", (int(task_id),))
    req = store.get_request(int(rows[0]["id"])) if rows else None
    if req is None or not req.scopes:
        store.task_event(int(task_id), "note", f"Ready again: {why}.")
        return "noted"
    title = name_of(store, ref("task", task_id))
    row = {"id": int(lk.get("followup_id") or 0), "task_id": int(task_id), "request_id": int(req.id),
           "chat_id": req.chat_id, "requester": req.sender, "scopes_json": json.dumps(list(req.scopes)),
           "created_at": float(lk.get("created_at") or time.time()), "kind": "",
           "note": f"{title} was waiting; {why}. Carry it on from where it stopped."}
    await manager._run_followup(row)
    return "continued"


async def _offer_held(manager: Any, lk: Dict[str, Any]) -> str:
    """A waiter held up by something that failed or was declined: one card through the suggestion card path."""
    store = manager.store
    waiter = lk["waiter"]
    what = name_of(store, waiter)
    held_by = name_of(store, lk["target"])
    from . import cardrules, suggestions
    offer = {"kind": "deadline", "title": f"Held up: {what}"[:90],
             "text": f"It waits on {held_by}, which did not go through. Nothing runs until that is settled.",
             "task": (f"{what} waits on {held_by}, which did not go through. Look at both and show {_OWNER_FIRST} "
                      "what it would take to go on; send nothing and change nothing."),
             "why": f"waiting on {held_by}", "refs": [f"wait:{lk['id']}"], "from_items": [],
             # The card's plan from what the wait holds (no model call).
             "plan": [cardrules.step(f"Look at {what} and at {held_by}, which did not go through"),
                      "Show you what it would take to go on; nothing is sent or changed"]}
    try:
        sent = await suggestions.offer(manager, offer, origin="wait")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[deps] %s: the held-up card was not sent: %s", waiter, exc)
        sent = []
    return "offered" if sent else "screened"
