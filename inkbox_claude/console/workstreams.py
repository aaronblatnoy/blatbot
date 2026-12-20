"""The console's read of workstreams (gate/workstreams.py): the list for the chat sidebar and one
workstream's thread, plus rename, move a session, archive.

The same read rules as the message endpoints: text that may hold patient data is withheld,
credentials are masked, and nothing meant for the screen carries an internal id. A thread is built
from each session's own ledger (task_events): what came in, what went out, and the asks and their
answers, in time order, each marked with the chat it came through. Blatbot's own instructions to a
run (the ledger's request and note lines) are never part of it.
"""
from __future__ import annotations

from inkbox_claude.instance import OWNER_NAME as _OWNER_NAME, OWNER_FIRST as _OWNER_FIRST  # noqa: F401

import re
from typing import Any, Dict, List, Optional

from ..gate import cleantext, workstreams as ws_store
from ..gate.store import TASK_STARTED_FROM_SQL as STARTED_FROM_SQL, TASK_WAITING_OWNER

THREAD_CAP = 600
_OPEN_TASK = ("open", TASK_WAITING_OWNER, "running")
# Ledger kinds that are a decision on an ask, shown as one short line each.
_ASK_KINDS = {"approved": "Approved", "rejected": "Declined", "expired": "Expired",
              "declined_or_cancelled": "Cancelled", "failed": "Failed"}
_IDS = re.compile(r"(?:\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b|\b[0-9a-f]{24,}\b|"
                  r"\bconversation_id[=:]\s*\S+|\bchat id\s*\S+|#\d{3,}\b|\bT\d{2,}\b)", re.I)


def _clean(text: Any, code: bool = False) -> str:
    from ..gate import cleantext, macfiles
    t = str(text or "")
    if macfiles._PHI.search(t):
        return "[withheld]"
    from ..gate import episodes
    return _IDS.sub("", cleantext.clean_text(episodes.unmark(t), code=code)).strip()


def _rows(store: Any, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    with store._lock:
        return [dict(r) for r in store._db.execute(sql, params).fetchall()]


def _in(ids: List[int]) -> str:
    return ",".join("?" for _ in ids) or "NULL"


def _waiting_by_task(store: Any, task_ids: List[int]) -> Dict[int, int]:
    if not task_ids:
        return {}
    rows = _rows(store, f"SELECT task_id, COUNT(*) AS n FROM requests WHERE state IN ('pending','waiting') AND task_id IN ({_in(task_ids)}) "
                        "GROUP BY task_id", tuple(task_ids))
    return {int(r["task_id"]): int(r["n"]) for r in rows}


def _running_tasks(store: Any, task_ids: List[int]) -> set:
    if not task_ids:
        return set()
    rows = _rows(store, f"SELECT DISTINCT task_id FROM requests WHERE state = 'running' AND task_id IN ({_in(task_ids)})", tuple(task_ids))
    return {int(r["task_id"]) for r in rows}


def _task_state(t: Dict[str, Any], waiting: int, running: bool) -> str:
    if waiting or t.get("state") == TASK_WAITING_OWNER:
        return "waiting"
    if running or t.get("state") == "running":
        return "running"
    return "quiet"


def listing(store: Any, manual_only: bool = False) -> Dict[str, Any]:
    """Every live workstream, most recently active first: its name, its state mark (waiting on
    The owner, running, quiet), its last activity and what in it waits on the owner. manual_only: only the
    conversations the owner made by hand in the console."""
    if not ws_store.ensure(store):
        return {"available": False, "workstreams": []}
    streams = ws_store.all_workstreams(store)
    if manual_only:
        streams = [w for w in streams if int(w.get("manual") or 0)]
    if not streams:
        return {"available": True, "workstreams": []}
    tasks = _rows(store, "SELECT id, title, summary, display_title, state, updated_at, workstream_id FROM tasks WHERE workstream_id IS NOT NULL")
    store.fill_display_titles(tasks)
    ids = [int(t["id"]) for t in tasks]
    waiting = _waiting_by_task(store, ids)
    running = _running_tasks(store, ids)
    out = []
    for ws in streams:
        mine = [t for t in tasks if int(t["workstream_id"]) == int(ws["id"])]
        states = [_task_state(t, waiting.get(int(t["id"]), 0), int(t["id"]) in running) for t in mine]
        state = "waiting" if "waiting" in states else ("running" if "running" in states else "quiet")
        last = max([float(t["updated_at"] or 0) for t in mine] + [0.0])
        waits = [_clean(t["title"]) for t, s in zip(mine, states) if s == "waiting"]
        out.append({"name": ws["name"], "state": state, "last_at": last or float(ws["updated_at"] or 0),
                    "waiting": [w for w in waits if w][:5], "sessions": len(mine),
                    "open": sum(1 for t in mine if t.get("state") in _OPEN_TASK)})
    out.sort(key=lambda w: -w["last_at"])
    return {"available": True, "workstreams": out}


def _out_text(text: str) -> tuple:
    m = re.match(r"^To (.+?) on ([A-Za-z]+): ([\s\S]*)$", text)
    return (m.group(1), m.group(2), m.group(3)) if m else ("", "", text)


def waiting_text(request: Dict[str, Any], task_waiting_on: str = "") -> str:
    """What a pending request waits on, in a few plain words: the held action ("Your yes to send to Sam"), a
    question for the owner, a usage limit that has to lift, then the task's own waiting-on, then the request's
    own summary. Empty when nothing plain can be said."""
    import json
    try:
        status = json.loads(request.get("status_json") or "{}")
    except (TypeError, ValueError):
        status = {}
    if not isinstance(status, dict):
        status = {}
    confirm = status.get("confirm") or {}
    ask = status.get("ask") or {}
    access = status.get("access_request") or {}
    hold = str(status.get("hold_reason") or "")
    if hold.lower() == "usage limit":
        return "The usage limit to lift"
    if ask.get("question"):
        return "Your answer to a question"
    if confirm:
        names = []
        for a in (confirm.get("about") or []):
            name = " ".join(str(a or "").split(":")[0].split("/")[0].split())      # the person, never the words after them
            if name and len(name) <= 40 and name not in names:
                names.append(name)
        about = ", ".join(names[:2])
        if confirm.get("kind") == "destructive":
            return "Your yes to change something"
        return f"Your yes to send to {about}" if about else "Your yes to send"
    if access.get("scopes") or (status.get("deferred") or {}).get("kind") == "access":
        return "Your yes for access"
    who = " ".join(str(task_waiting_on or "").split())
    if who and who.lower() not in ("nobody", "none"):
        return "Your reply" if who.lower() == _OWNER_FIRST.lower() else f"{who}'s reply"
    summary = cleantext.whole_sentences(_clean(request.get("summary")), 120)
    return "" if summary == "[withheld]" else summary




def thread(store: Any, name: str, started_from: str = "") -> Optional[Dict[str, Any]]:
    """One workstream's thread: its sessions, and every message in and out, ask and answer of
    those sessions in time order, each with the name of the chat it came through. With started_from
    (e.g. "console"), only the sessions whose first request came in there."""
    ws = ws_store.by_name(store, name)
    if not ws:
        return None
    from . import api
    label = api._chat_labeler(store)
    only = f" AND {STARTED_FROM_SQL}" if started_from else ""
    tasks = _rows(store, "SELECT id, title, summary, display_title, state, updated_at, created_at FROM tasks WHERE workstream_id = ?"
                         f"{only} ORDER BY updated_at DESC", (int(ws["id"]),) + ((started_from,) if started_from else ()))
    store.fill_display_titles(tasks)
    ids = [int(t["id"]) for t in tasks]
    waiting = _waiting_by_task(store, ids)
    running = _running_tasks(store, ids)
    sessions = [{"id": int(t["id"]), "title": _clean(t["title"]) or "Session", "state": t["state"],
                 "mark": _task_state(t, waiting.get(int(t["id"]), 0), int(t["id"]) in running),
                 "updated_at": t["updated_at"]} for t in tasks]
    title_of = {s["id"]: s["title"] for s in sessions}
    items: List[Dict[str, Any]] = []
    if ids:
        events = _rows(store, f"SELECT id, task_id, kind, chat_id, text, created_at FROM task_events WHERE task_id IN ({_in(ids)}) "
                              "AND kind IN ('inbound','outbound','done','approved','rejected','expired','declined_or_cancelled','failed') "
                              f"ORDER BY created_at DESC, id DESC LIMIT {THREAD_CAP}", tuple(ids))
        events.reverse()
        said_after: Dict[int, float] = {}
        for e in events:
            if e["kind"] == "outbound":
                said_after[int(e["task_id"])] = float(e["created_at"] or 0)
        last_in: Dict[int, float] = {}
        for e in events:
            tid, kind, at = int(e["task_id"]), str(e["kind"]), float(e["created_at"] or 0)
            chat = label(str(e.get("chat_id") or "")) if e.get("chat_id") and e.get("chat_id") != "owner" else ""
            text = str(e["text"] or "")
            row: Dict[str, Any] = {"session": tid, "session_title": title_of.get(tid, ""), "at": at, "chat": chat}
            if kind == "inbound":
                last_in[tid] = at
                row.update(dir="in", text=_clean(text, code=True))
            elif kind == "outbound":
                to, surface, body = _out_text(text)
                row.update(dir="out", text=_clean(body, code=True), surface=surface, chat=chat or (label(to) or to if to and to != _OWNER_FIRST else chat))
            elif kind == "done":
                # The answer of a run that sent nothing through the outbox itself: its "-> " part.
                if said_after.get(tid, 0) >= last_in.get(tid, 0) and said_after.get(tid, 0):
                    continue
                body = text.split(" -> ", 1)[1] if " -> " in text else ""
                if not body.strip():
                    continue
                row.update(dir="out", text=_clean(body, code=True))
            else:
                asked = text.split(": ", 1)[-1]
                row.update(dir="ask", kind=_ASK_KINDS.get(kind, kind),
                           text=cleantext.failure_event_line(_clean(text)) if kind == "failed" else cleantext.whole_sentences(_clean(asked), 240))
            if row.get("text"):
                items.append(row)
        pend = _rows(store, f"SELECT task_id, state, summary, status_json, created_at FROM requests WHERE state IN ('pending','waiting') "
                            f"AND task_id IN ({_in(ids)}) ORDER BY created_at", tuple(ids))
        waiting_on = {int(t["id"]): str(t.get("waiting_on") or "") for t in _rows(
            store, f"SELECT id, waiting_on FROM tasks WHERE id IN ({_in(ids)})", tuple(ids))}
        for r in pend:
            said = waiting_text(r, waiting_on.get(int(r["task_id"]), ""))
            if not said:
                continue   # a waiting line always says what it waits on, or it is not drawn
            items.append({"session": int(r["task_id"]), "session_title": title_of.get(int(r["task_id"]), ""),
                          "at": float(r["created_at"] or 0), "chat": "", "dir": "ask", "kind": "Waiting",
                          "waiting": True, "text": said})
    items.sort(key=lambda i: i["at"])
    states = [s["mark"] for s in sessions]
    state = "waiting" if "waiting" in states else ("running" if "running" in states else "quiet")
    return {"name": ws["name"], "state": state, "archived": bool(ws.get("archived")),
            "sessions": sessions, "items": items[-THREAD_CAP:],
            "workstreams": [w["name"] for w in ws_store.all_workstreams(store)]}


def rename(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    from .api import ValidationError
    try:
        ws = ws_store.rename(store, str(payload.get("name") or ""), str(payload.get("to") or ""))
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    return {"ok": True, "name": ws["name"]}


def move(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    from .api import ValidationError
    try:
        task_id = int(payload.get("session"))
    except (TypeError, ValueError):
        raise ValidationError("session must be a number") from None
    try:
        ws = ws_store.move_task(store, task_id, str(payload.get("to") or ""))
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    return {"ok": True, "name": ws["name"]}


def create(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The owner makes a conversation by hand: its name, one to three plain words."""
    from .api import ValidationError
    try:
        ws = ws_store.create_manual(store, str(payload.get("name") or ""))
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    return {"ok": True, "name": ws["name"]}


def archive(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    from .api import ValidationError
    try:
        ws = ws_store.archive(store, str(payload.get("name") or ""), payload.get("archived", True) is not False)
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    return {"ok": True, "name": ws["name"], "archived": bool(ws["archived"])}


def task_workstreams(store: Any, task_ids: List[int]) -> Dict[int, str]:
    """Each task's workstream name, for the task list the sidebar's Sessions read."""
    if not task_ids or not ws_store.ensure(store):
        return {}
    rows = _rows(store, f"SELECT t.id, w.name FROM tasks t JOIN workstreams w ON w.id = t.workstream_id WHERE t.id IN ({_in(task_ids)})",
                 tuple(int(t) for t in task_ids))
    return {int(r["id"]): str(r["name"]) for r in rows}

