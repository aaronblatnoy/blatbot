"""The console's read of the to-do log (gate/todos.py): the owner's to-do workstreams, one workstream's open
entries (or its log of closed ones), and his check-off and move.

The same read rules as the workstream thread: text that may hold patient data is withheld, credentials are
masked, and nothing meant for the screen carries an internal id (an entry's id is only the handle its
controls send back). One workstream's answer holds that workstream's entries only.
"""
from __future__ import annotations

from typing import Any, Dict

from ..gate import todos as todo_log


def _clean(text: Any) -> str:
    from .workstreams import _clean as clean
    return clean(text)


def _shown(e: Dict[str, Any]) -> Dict[str, Any]:
    origin = dict(e.get("origin") or {})
    for k in ("who", "goal"):
        if origin.get(k):
            origin[k] = _clean(origin[k])
    return {**e, "title": _clean(e["title"]) or "To do", "comment": _clean(e.get("comment")), "origin": origin,
            "depends_on": [{**d, "title": _clean(d["title"])} for d in e.get("depends_on") or []],
            "waits_on": [{**w, "name": _clean(w["name"])} for w in e.get("waits_on") or []],
            "waited_by": [{**w, "name": _clean(w["name"])} for w in e.get("waited_by") or []]}


def listing(store: Any) -> Dict[str, Any]:
    return todo_log.listing(store)


def workstream(store: Any, name: str, *, closed: bool = False) -> Dict[str, Any]:
    from .api import ValidationError
    ws = todo_log.resolve(name)
    if ws is None:
        raise ValidationError("no such workstream")
    rows = todo_log.view(store, ws, closed=closed)
    return {"name": ws or todo_log.UNSORTED_NAME, "unsorted": ws == todo_log.UNSORTED, "closed": closed,
            "entries": [_shown(e) for e in rows], "workstreams": [w["name"] for w in listing(store)["workstreams"]]}


def _id(payload: Dict[str, Any]) -> int:
    from .api import ValidationError
    try:
        return int(payload.get("id"))
    except (TypeError, ValueError):
        raise ValidationError("id must be a number") from None


def done(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    from .api import ValidationError
    row = todo_log.check_off(store, _id(payload))
    if row is None:
        raise ValidationError("that to-do is not open")
    return {"ok": True, "state": row["state"]}


def move(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    from .api import ValidationError
    try:
        row = todo_log.move(store, _id(payload), str(payload.get("to") or ""))
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    return {"ok": True, "workstream": row["workstream"] or todo_log.UNSORTED_NAME}


def meta(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """He sets an entry's priority or deadline: {"id": 7, "priority": "high", "due_at": "2027-01-04"}; null takes
    one off. It lands on the entry's task when it has one (gate/todos.py set_meta)."""
    from .api import ValidationError
    changes = {k: v for k, v in payload.items() if k != "id"}
    try:
        row = todo_log.set_meta(store, _id(payload), **changes)
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    return {"ok": True, "entry": _shown(row) if row else {}}


def stats(store: Any) -> Dict[str, Any]:
    return todo_log.stats(store)


async def add(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """A line he adds on the console: one the assistant may do itself starts at once, the rest stays his."""
    from .api import ValidationError
    try:
        row = await todo_log.add_line(manager, str(payload.get("text") or ""), str(payload.get("workstream") or ""),
                                      by="Console")
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    return {"ok": True, "path": row["path"], "state": row["state"], "workstream": row["workstream"] or todo_log.UNSORTED_NAME}
