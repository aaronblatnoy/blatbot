"""The owner works his tasks by name, from any surface: make one, close it, drop it, reopen it, ask where it stands.

The owner (2026-12-29): "i'd like to be able to manipulate tasks like open close create check status of tasks. this
should be doable from all surfaces whether it be the console or any chat app."

Before this a task could be closed or reopened only by its number, in a chat ("T12 done"), and could not be made at
all. Now there is one set of operations (`create`, `set_state`, `status`), and every surface calls the same ones:

* any chat app (`handle`, from the owner's own messages wherever he writes: the surface is whatever his session is):
  "new task: send Sam the figures by Friday", "close the figures task", "drop the figures task", "reopen the figures
  task", "status of the figures task". A task is named by its words, never by a number. An order to
  close, drop or reopen says task, so that "close the lakeside form" stays what it is: work he is asking for.
* the console (console/api.py): POST /console/api/tasks/create and /console/api/tasks/state; its chat box is a chat
  like any other.

Rules, in code:

* Only a task his words name clearly is touched (`find`): most of his words in its title, and no second task that
  fits as well. Two that fit get one line naming both and nothing is changed. Words that name no task are not a
  command: the message goes on as an ordinary one.
* A task he makes is his (state open, made by him, where he made it kept as its origin), takes the deadline and the
  priority his words state (gate/task.py, gate/todos.py), and is on his to-do list at once, in the workstream its
  words place it in. It never lapses by itself: he made it, so only he or its work ends it.
* Closing ends everything of it: its runs and waiting cards are stopped (the manager's own stop), its timers are
  cancelled, then it is done (or closed, when he drops it), by him. Nothing is sent to anyone else.
* Reopening makes it open again, by him.
* In a group nothing of his tasks is said or changed: the same refusal as for his setup.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from . import chatreply, todos
from . import task as taskmod

logger = logging.getLogger(__name__)

ACTIONS = {"close": "done", "drop": "closed", "reopen": "open"}
STATE_WORDS = {"open": "open", "running": "running", "done": "done", "failed": "failed", "closed": "closed"}
RECENT_S = 60 * 86400.0             # how far back an ended task can still be named
_Q = " \"'“”"

_CREATE = re.compile(r"^(?:(?:new|create|add|make|start)\s+(?:a\s+|an\s+)?(?:new\s+)?task\s*[:,\-]?\s+|open\s+a\s+new\s+task\s*[:,\-]?\s+"
                     r"|task\s*[:\-]\s*)(?:(?:to|for|called|named)\s+)?(?P<what>.+?)\s*[.!]*$", re.I | re.S)
# An order to close, drop or reopen acts on a task only when it says task: "close the lakeside form" asks for that
# form to be closed, which is work, and "finish the deck" asks for the deck. Saying that something IS done closes it.
_THING = r"(?:the\s+|my\s+)?(?:task\s+(?P<a%d>.+?)|(?P<b%d>.+?)\s+task)"
_REOPEN = re.compile(r"^(?:re-?open|un-?close)\s+" + _THING % (1, 1) + r"(?:\s+again)?\s*[.!]*$"
                     r"|^open\s+" + _THING % (2, 2) + r"\s+again\s*[.!]*$", re.I)
_DROP = re.compile(r"^(?:drop|cancel|scrap|kill|delete|remove)\s+" + _THING % (1, 1) + r"\s*[.!]*$", re.I)
_CLOSE = re.compile(r"^(?:close(?:\s+out)?|finish|complete|end)\s+" + _THING % (1, 1) + r"\s*[.!]*$"
                    r"|^(?:mark\s+)?(?:the\s+|my\s+)?(?:task\s+)?(?P<what2>.+?)(?:\s+task)?\s+(?:is\s+|are\s+|as\s+)?(?:done|closed|finished|complete)\s*[.!]*$"
                    r"|^(?:done with|finished(?: with)?)\s+(?:the\s+|my\s+)?(?:task\s+)?(?P<what3>.+?)(?:\s+task)?\s*[.!]*$", re.I)
_STATUS = re.compile(r"^(?:(?:what(?:'|’)?s|what is|whats)\s+the\s+)?(?:status|state)\s+(?:of|on|for|with)\s+(?:the\s+|my\s+)?(?:task\s+)?"
                     r"(?P<what>.+?)(?:\s+task)?\s*[?.!]*$"
                     r"|^where\s+(?:are we|is|do we stand|does it stand|do things stand)\s+(?:on|with)\s+(?:the\s+|my\s+)?(?:task\s+)?"
                     r"(?P<what2>.+?)(?:\s+task)?\s*[?.!]*$"
                     r"|^(?:the\s+|my\s+)?(?P<what3>.+?)\s+task\s+status\s*[?.!]*$", re.I)


def parse(text: Any) -> Optional[Dict[str, str]]:
    """His task commands, in code: {"do": create | close | drop | reopen | status, "what": <its words>}, or None."""
    t = " ".join(str(text or "").split()).strip()
    if not t or t.startswith("#") or len(t) > 300:
        return None
    m = _STATUS.match(t)
    if m:
        return {"do": "status", "what": (m.group("what") or m.group("what2") or m.group("what3")).strip(_Q)}
    if t.endswith("?"):
        return None
    m = _CREATE.match(t)
    if m and len(m.group("what").strip(_Q)) > 2:
        return {"do": "create", "what": m.group("what").strip(_Q)}
    m = _REOPEN.match(t)
    if m:
        return {"do": "reopen", "what": next(g for g in m.groups() if g).strip(_Q)}
    m = _DROP.match(t)
    if m:
        return {"do": "drop", "what": next(g for g in m.groups() if g).strip(_Q)}
    m = _CLOSE.match(t)
    if m:
        return {"do": "close", "what": next(g for g in m.groups() if g).strip(_Q)}
    return None


# -- which task his words name ------------------------------------------------------------------------------

def _candidates(store: Any, *, ended: bool) -> List[Dict[str, Any]]:
    from .store import OPEN_STATES_SQL
    system = todos._system_titles()
    if ended:
        sql, params = ("SELECT id, title, display_title, summary, state, updated_at FROM tasks WHERE state IN "
                       "('done','failed','closed') AND updated_at > ? ORDER BY updated_at DESC LIMIT 400",
                       (time.time() - RECENT_S,))
    else:
        sql, params = (f"SELECT id, title, display_title, summary, state, updated_at FROM tasks WHERE state IN {OPEN_STATES_SQL} "
                       "ORDER BY updated_at DESC LIMIT 400", ())
    return [r for r in taskmod._rows(store, sql, params) if str(r["title"] or "").strip().lower() not in system]


def name_of(row: Any) -> str:
    return todos._clean_title(row.get("display_title") or row.get("title"), 90) or "Task"


def find(store: Any, said: str, *, ended: bool = False) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """(the one task his words name, []) or (None, the tasks that fit equally well) or (None, []) when none does."""
    want = todos._words(said)
    if not want:
        return None, []
    scored = []
    for r in _candidates(store, ended=ended):
        have = todos._words(r.get("display_title")) | todos._words(r.get("title"))
        shared = len(want & have)
        if shared:
            scored.append((shared / len(want), shared, r))
    scored.sort(key=lambda x: (-x[0], -x[1], -float(x[2]["updated_at"] or 0)))
    if not scored or scored[0][0] < 0.6:
        return None, []
    top = scored[0]
    same = [x[2] for x in scored if x[0] == top[0] and x[1] == top[1]]
    if len(same) > 1:
        return None, same[:4]
    if top[1] < 2 and len(want) > 1:
        return None, []                     # one shared word of several names nothing clearly
    return top[2], []


def named(store: Any, what: str, do: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """What his words name for one command: (the task, the tasks that fit equally well, a line on his list with no
    task of its own). All empty when they name nothing."""
    if do == "reopen":
        found, several = find(store, what, ended=True)
    else:
        found, several = find(store, what)
        if found is None and not several and do == "status":
            found, several = find(store, what, ended=True)
    entry = None
    if found is None and not several and do in ("close", "drop") and todos.enabled():
        entry = todos.find_open(store, what)
    return found, several, entry


# -- the operations: every surface calls these ----------------------------------------------------------------

def _said_priority(text: str) -> Optional[str]:
    for level in ("urgent", "low", "high"):     # "low priority" also holds the word the high reading looks for
        if taskmod.stated(text, None, level).get("priority"):
            return level
    return None


def create(manager: Any, text: str, *, surface: str = "", chat_id: str = "", priority: Any = None,
           due_at: Any = None) -> taskmod.Task:
    """He makes a task. ValueError when there are no words for it or a given value is not one."""
    store = manager.store
    words = " ".join(str(text or "").split()).strip(" .")
    if len(words) < 3:
        raise ValueError("say what the task is")
    given = taskmod.clean({k: v for k, v in (("priority", priority), ("due_at", due_at)) if v not in (None, "")})
    title = todos._clean_title(words, 160) or words[:160]
    task = store.create_task(title[:1].upper() + title[1:])
    tid = int(task["id"])
    store.task_event(tid, "inbound", words, chat_id=chat_id, mode=str(surface or "").lower(), by="owner")
    meta: Dict[str, Any] = {}
    due = todos.stated_deadline({"title": words})
    if due:
        meta["due_at"] = due
    level = _said_priority(words)
    if level:
        meta["priority"] = level
    meta.update(given)
    if meta:
        store.set_task_meta(tid, **meta)
    try:
        from . import workstreams
        workstreams.on_new_task(store, tid, title, chat_id)
    except Exception:  # noqa: BLE001 - it is made whatever became of its workstream
        logger.debug("[taskcmd] T%s: no workstream", tid, exc_info=True)
    try:
        todos.add_for_task(store, tid, by=str(surface or "Chat").title())
    except Exception:  # noqa: BLE001
        logger.warning("[taskcmd] T%s is made but not on the to-do list", tid, exc_info=True)
    logger.info("[taskcmd] the owner made task T%s on %s", tid, surface or "?")
    return store.get_task(tid)  # type: ignore[return-value]


async def set_state(manager: Any, task_id: int, action: str, *, chat_id: str = "") -> taskmod.Task:
    """He closes (done), drops (closed) or reopens a task. ValueError when there is none or the action is not one."""
    if action not in ACTIONS:
        raise ValueError(f"the action is one of {', '.join(ACTIONS)}")
    store = manager.store
    task = store.get_task(int(task_id))
    if task is None:
        raise ValueError("no such task")
    tid, state = int(task_id), ACTIONS[action]
    if action == "reopen":
        if task.is_open:
            return task
        store.task_event(tid, "note", "Reopened by the owner.", chat_id=chat_id, state=state, by="owner")
        return store.get_task(tid)  # type: ignore[return-value]
    # Everything of it ends before it does: its runs and waiting cards (the manager's own stop), then its timers.
    live = {int(r.id): r for r in store.requests_for_task(tid) if str(r.state) not in taskmod._REQUEST_ENDED}
    if live:
        try:
            await manager.stop_parts(live, line="Closed." if action == "close" else "Dropped.")
        except Exception:  # noqa: BLE001 - it is still closed; what could not be stopped is logged
            logger.exception("[taskcmd] T%s: stopping its runs failed", tid)
    for row in store.pending_followups(tid):
        try:
            store.cancel_followup(int(row["id"]), tid)
        except Exception:  # noqa: BLE001
            logger.debug("[taskcmd] T%s: a timer was not cancelled", tid, exc_info=True)
    words = "Closed by the owner: done." if action == "close" else "Dropped by the owner."
    store.task_event(tid, "done" if action == "close" else "note", words, chat_id=chat_id, state=state, by="owner")
    return store.get_task(tid)  # type: ignore[return-value]


def status(store: Any, task_id: int) -> str:
    """Where one task stands, in a few short lines read from its records. No number of anything."""
    task = store.get_task(int(task_id))
    if task is None:
        return ""
    f = taskmod.facts(store, int(task_id))
    now = time.time()
    state = "waiting on you" if task.is_open and task.state not in ("open", "running") else STATE_WORDS.get(task.state, task.state)
    line = state[:1].upper() + state[1:]
    why = str((f.get("state") or {}).get("state_why") or "")
    if why and not task.is_open:
        line += f": {why}"
    marks = todos.marks({"deadline": f.get("due_at"), "overdue": bool(f.get("due_at") and task.is_open and f["due_at"] < now),
                         "priority": f.get("priority")}, now)
    lines = [name_of(task), line + marks]
    origin = f.get("origin") or {}
    made = chatreply.when(task.get("created_at"), now=now)
    where = str(origin.get("surface") or "").title()
    lines.append(" · ".join(x for x in (f"Asked on {where}" if where else "", made) if x))
    runs = f.get("runs") or {}
    if runs.get("total"):
        last = runs.get("last") or {}
        lines.append(f"{chatreply.count(int(runs['total']), 'run')}, last {str(last.get('state') or '').replace('_', ' ')} "
                     f"{chatreply.when(last.get('at'), now=now)}".strip())
    if task.summary:
        lines.append(todos._clean_title(task.summary, 200))
    if f.get("next_at") and task.is_open:
        lines.append(f"Next look: {chatreply.when(f['next_at'], now=now)}")
    return "\n".join(x for x in lines if x)


# -- his own chats, on any app ---------------------------------------------------------------------------------

def _which(rows: List[Dict[str, Any]]) -> str:
    return "Which one?\n" + "\n".join(f"• {name_of(r)}" for r in rows)


async def handle(manager: Any, session: Any, text: str) -> bool:
    """One of his messages, in any of his chats. True when it was a task command and it was answered."""
    cmd = parse(text)
    if cmd is None:
        return False
    store, do, what = manager.store, cmd["do"], cmd["what"]
    found: Optional[Dict[str, Any]] = None
    several: List[Dict[str, Any]] = []
    entry = None
    if do != "create":
        found, several, entry = named(store, what, do)
        if found is None and not several and entry is None:
            return False                                # his words name no task: an ordinary message
    try:
        in_group = bool(session.in_group())
    except Exception:  # noqa: BLE001
        in_group = True
    if in_group:
        await session.send_to_sender(chatreply.GROUP_REFUSAL, role="answer", extra_meta={"_prepared_exact": True})
        return True
    surface = str(getattr(session, "mode", "") or "chat")
    chat_id = str(getattr(session, "record_id", "") or getattr(session, "chat_id", "") or "")
    if do == "create":
        task = create(manager, what, surface=surface, chat_id=chat_id)
        marks = todos.marks({"deadline": task.due_at, "overdue": False, "priority": task.priority})
        out = f"Added: {name_of(task)}{marks}"
    elif several:
        out = _which(several)
    elif entry is not None:
        todos.check_off(store, int(entry["id"]))
        out = f"Closed: {entry['title']}"
    elif do == "status":
        out = status(store, int(found["id"]))
    else:
        task = await set_state(manager, int(found["id"]), do, chat_id=chat_id)
        out = f"{ {'close': 'Closed', 'drop': 'Dropped', 'reopen': 'Reopened'}[do] }: {name_of(task)}"
    await session.send_to_sender(out, role="answer", extra_meta={"_prepared_exact": True})
    return True
