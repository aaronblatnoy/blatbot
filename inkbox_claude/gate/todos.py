"""The to-do log: everything that needs doing gets one entry, each in exactly one of the owner's workstreams.

The owner (2026-12-15): log to-dos the way a task list does, some done by the assistant on its own and some
forwarded to him, siloed by his workstreams.

Why a table of its own that links to its sources (and not a view over tasks): a to-do often has no task
(an assignment on the coursework feed, a goal's step not started yet, a proof he commented on, a line he
adds himself), a closed entry stays in the log after its source is pruned, and an entry carries what no
source holds (its to-do workstream, its path, his check-off). The table never copies a source: each entry
LINKS to the one thing it stands for (a task, a request, a goal's step, a coursework item, a proof), and
its state is read back from that thing on every sync. An entry already represented by a task, a suggestion,
a prepared ask or a goal step is that one entry: a suggestion he says yes to, or a goal step that starts,
turns into a task, and the task's entry is the same row (found by the request that links them).

Where entries come from (`plan`, code only, no model):

* his own asks and asks from others (requests, grouped by their task): a task that is still being worked,
  waits on him or on a follow-up, or did not get done. A plain question that was simply answered is not a
  to-do; a feed run or a scheduled run is not one either.
* asks on the shared threads (a prepared reply, a suggestion, a goal proposal or question), one entry each;
* a goal's unfinished steps, each depending on the steps before it (gate/goalplan.py);
* coursework items not yet submitted (gate/schoolwork.py's school_items);
* proofs he commented on or disapproved (gate/proofreview.py) until a new proof answers them;
* items a watched source brings that the one decision on arriving items (gate/arrive.py) says are something to
  do (`log_arrival`): the record of that decision, pointing at the one card it made; no judgment here;
* what he said he will do in the mail he sent (gate/promises.py), until he does it or checks it off;
* lines he adds himself, in his own chat or on the console.

Which workstream: the instance's private file (private/todos.yaml) names the owner's to-do workstreams and,
for each, the task workstreams (gate/workstreams.py) and watched sources that belong to it. An entry takes
its task's or goal's workstream, else its source's, else the words of its title (the workstream rules'
words); one the code cannot place is UNSORTED, a short holding list he sees and sorts by hand. Never a
guess into a wrong workstream. Work in a task workstream the file lists as not logged is not logged.

Paths: an entry is the assistant's ("bot": it does it itself: reads, preparation, drafts, checks, and the
work his own asks started) or forwarded to him ("owner": it needs his decision, his words, or something only
he can do: another person's ask waiting on his yes, a prepared reply, a suggestion, a goal's action or build
step, an assignment, an item that asks him directly). Nothing here loosens an approval: a write, a send or a
merge inside any run still asks exactly as before.

Forwarding (`dispatch`): an owner entry that already has its own card (a pending ask, a suggestion, a
prepared reply, a goal question, a quiz card) gets no second card. An owner entry with none gets ONE card
through the suggestion card path (gate/suggestions.py offer: his private Telegram chat, Yes / No, the same
screens: no group post, no kind he waved off, no repeat; and never an item of a family he marked not
wanted, gate/notwanted.py). Only when it appears; never on a schedule, never for the backfill. A line he
adds that the assistant may do itself starts at once as his own message (gate/consolechat.py), with no
card; its writes ask as always.

Siloed: a list, a context and a chat answer hold one workstream's entries only. A workstream the private
file marks stealth is never named in a group; the to-do commands answer only in his own chats.

States: todo, doing, waiting (on him), done. A closed entry leaves the list and stays in the log.

Order and what an entry shows (the owner, 2026-12-28: with a task as an object with metadata "we can keep a good
to do list"). An entry reads its task's metadata (gate/task.py): its deadline, its priority and its tags; an entry
with no task keeps the same two on itself (`set_meta`). The list is ordered by what cannot wait, in code (`urgency`):
overdue first, then urgent, then due within two days, then high priority, then the rest as before (waiting on him,
to do, doing; newest first), low priority last. Each entry also says how many days it has been open. With no
deadline and no priority set anywhere the order is exactly the old one. An item a watched source brings takes its
deadline from its own words when they name a day ("by Friday": `stated_deadline`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import weakref
from typing import Any, Dict, List, Optional, Tuple

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, OWNER_NAME as _OWNER_NAME, private as _private

logger = logging.getLogger(__name__)

STATES = ("todo", "doing", "waiting", "done")
PATHS = ("bot", "owner")
UNSORTED = ""                      # the holding list: an entry the code could not place
UNSORTED_NAME = "Unsorted"
LOOKBACK_S = 14 * 86400            # requests and tasks looked at by a sync
LAPSE_S = 7 * 86400                # a to-do that did not get done closes as lapsed after this (it stays in the log)
SYNC_EVERY_S = 300.0                # the safety net; entries change as their sources do (touch)
SOURCES = ("task", "request", "goal", "school", "proof", "feed", "owner", "promise")

SCHEMA = """
CREATE TABLE IF NOT EXISTS todos (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  source_key TEXT NOT NULL UNIQUE,
  task_id INTEGER,
  request_id INTEGER,
  goal_id INTEGER,
  title TEXT NOT NULL,
  workstream TEXT NOT NULL DEFAULT '',
  placed_by TEXT NOT NULL DEFAULT '',
  path TEXT NOT NULL DEFAULT 'bot',
  state TEXT NOT NULL DEFAULT 'todo',
  origin_json TEXT NOT NULL DEFAULT '{}',
  depends_json TEXT NOT NULL DEFAULT '[]',
  item_json TEXT NOT NULL DEFAULT '{}',
  due_at REAL,
  card_request_id INTEGER,
  forwarded TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  closed_at REAL,
  closed_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS todos_open ON todos(closed_at, workstream);
CREATE INDEX IF NOT EXISTS todos_task ON todos(task_id);
CREATE INDEX IF NOT EXISTS todos_request ON todos(request_id);
"""
SCHEMA_PG = (SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
             .replace(" INTEGER,", " BIGINT,").replace(" REAL", " DOUBLE PRECISION"))

# Request states, as the store writes them.
_WAITING = ("pending", "waiting", "suggested", "goal_asked", "goal_proposed")
_RUNNING = ("running", "approved", "executing", "starting", "queued")
_DECLINED = ("rejected", "cancelled", "declined", "declined_or_cancelled", "dismissed")
_NOT_DONE = ("failed", "expired")
_QUESTION = re.compile(r"^\s*(?:what|who|whom|whose|when|where|why|how|which|is|are|was|were|do|does|did|can|could|"
                       r"should|would|will|have|has|any)\b", re.I)


def enabled() -> bool:
    """TODO_LOG (environment, on by default): keep the to-do log."""
    return str(os.getenv("TODO_LOG", "1")).strip().lower() not in ("0", "false", "no", "off")


def forwarding() -> bool:
    """TODO_FORWARD (environment, on by default): forward an owner to-do with no card of its own as one card."""
    return enabled() and str(os.getenv("TODO_FORWARD", "1")).strip().lower() not in ("0", "false", "no", "off")


# -- the owner's workstreams (private/todos.yaml) ---------------------------------------------------------

def _low(x: Any) -> str:
    return " ".join(str(x or "").lower().split())


def config() -> Dict[str, Any]:
    """The owner's to-do workstreams, from the private folder; nothing in code names them.

    private/todos.yaml:
      workstreams:              in the order the lists are shown
        - name: <list name>
          from: [<task workstream>, ...]     task and goal workstreams (gate/workstreams.py) that belong here
          words: [<word>, ...]               extra words that place an entry here (optional)
          aliases: [<name>, ...]             other names he uses for it in chat (optional)
          stealth: true                      never named in a group or anything outward (optional)
      sources: {<watched source>: <list name>}   e.g. a coursework or work-mail feed
      not_logged: [<task workstream>, ...]       work in these lines is not logged at all
    """
    from .workstreams import clean_name
    streams: List[Dict[str, Any]] = []
    for s in _private("todos", "workstreams", []) or []:
        if not isinstance(s, dict):
            continue
        name = clean_name(s.get("name"))
        if not name or _low(name) in {_low(x["name"]) for x in streams} or _low(name) == _low(UNSORTED_NAME):
            continue
        words = [_low(w) for w in (s.get("words") or []) if _low(w)]
        streams.append({
            "name": name,
            "from": {_low(x) for x in (s.get("from") or [name]) if _low(x)} | {_low(name)},
            "words": [re.compile(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])") for w in words],
            "aliases": {_low(x) for x in (s.get("aliases") or []) if _low(x)},
            "stealth": bool(s.get("stealth")),
        })
    names = {_low(s["name"]): s["name"] for s in streams}
    sources = {str(k): names[_low(v)] for k, v in (_private("todos", "sources", {}) or {}).items()
               if isinstance(v, str) and _low(v) in names}
    not_logged = {_low(x) for x in (_private("todos", "not_logged", []) or []) if _low(x)}
    return {"streams": streams, "sources": sources, "not_logged": not_logged}


def names(conf: Optional[Dict[str, Any]] = None) -> List[str]:
    return [s["name"] for s in (conf or config())["streams"]]


def stealth_names(conf: Optional[Dict[str, Any]] = None) -> List[str]:
    return [s["name"] for s in (conf or config())["streams"] if s["stealth"]]


def resolve(text: Any, conf: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """The to-do workstream a name he types means ("school", an alias, a task workstream it gathers), or
    UNSORTED for "unsorted"; None when it names none."""
    conf = conf or config()
    t = _low(text).strip(" .!?:'\"").removeprefix("my ").removesuffix(" list").strip()
    if not t:
        return None
    if t == _low(UNSORTED_NAME):
        return UNSORTED
    for s in conf["streams"]:
        if t == _low(s["name"]) or t in s["aliases"] or t in s["from"]:
            return s["name"]
    return None


def _from_task_ws(ws_name: str, conf: Dict[str, Any]) -> Tuple[Optional[str], bool]:
    """(to-do workstream or None, not logged) for a task or goal workstream name."""
    low = _low(ws_name)
    if not low:
        return None, False
    if low in conf["not_logged"]:
        return None, True
    for s in conf["streams"]:
        if low in s["from"]:
            return s["name"], False
    return None, False


def _by_words(text: str, conf: Dict[str, Any]) -> Optional[str]:
    words = _low(text)
    if not words:
        return None
    for s in conf["streams"]:
        if any(p.search(words) for p in s["words"]):
            return s["name"]
    try:
        from . import workstreams
        hit = workstreams.by_words(text, workstreams.load_rules())
    except Exception:  # noqa: BLE001 - the rules file is optional
        hit = ""
    if hit:
        name, _ = _from_task_ws(hit, conf)
        return name
    return None


def place(conf: Dict[str, Any], *, task_ws: str = "", goal_ws: str = "", source: str = "",
          title: str = "") -> Tuple[Optional[str], str]:
    """(workstream, how it was placed) for one entry; (UNSORTED, "") when the code cannot place it;
    (None, "not logged") when its line of work is one the private file leaves out."""
    for ws_name, how in ((task_ws, "task"), (goal_ws, "goal")):
        name, skip = _from_task_ws(ws_name, conf)
        if skip:
            return None, "not logged"
        if name:
            return name, how
    if source and source in conf["sources"]:
        return conf["sources"][source], "source"
    name = _by_words(title, conf)
    if name:
        return name, "words"
    return UNSORTED, ""


# -- storage ---------------------------------------------------------------------------------------------

def _exists(store: Any) -> bool:
    try:
        if store._is_pg:
            row = store._db.execute("SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() "
                                    "AND table_name = 'todos'").fetchone()
        else:
            row = store._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='todos'").fetchone()
        return row is not None
    except Exception:  # noqa: BLE001
        return False


def ensure(store: Any) -> bool:
    if getattr(store, "_todos_ready", False):
        return True
    try:
        with store._lock:
            store._db.executescript(SCHEMA_PG if store._is_pg else SCHEMA)
            store._db.commit()
        store._todos_ready = True
        return True
    except Exception as exc:
        try:
            store._db.rollback()
        except Exception:
            pass
        logger.warning("[todos] storage unavailable: %s", exc)
        return False


def _rows(store: Any, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
    with store._lock:
        return [dict(r) for r in store._db.execute(sql, params).fetchall()]


def _write(store: Any, sql: str, params: Tuple[Any, ...] = ()) -> int:
    with store._lock:
        cur = store._db.execute(sql, params)
        store._db.commit()
        return int(getattr(cur, "rowcount", 0) or 0)


def _insert(store: Any, row: Dict[str, Any]) -> int:
    cols = list(row)
    sql = f"INSERT INTO todos({', '.join(cols)}) VALUES({', '.join('?' for _ in cols)})"
    with store._lock:
        if store._is_pg:
            new = store._db.execute(sql + " RETURNING id", tuple(row[c] for c in cols)).fetchone()
            store._db.commit()
            return int(new["id"])
        cur = store._db.execute(sql, tuple(row[c] for c in cols))
        store._db.commit()
        return int(cur.lastrowid)


def _decode(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    for col, key, empty in (("origin_json", "origin", {}), ("depends_json", "depends", []), ("item_json", "item", {})):
        try:
            out[key] = json.loads(out.pop(col, None) or json.dumps(empty))
        except (TypeError, ValueError):
            out[key] = empty
    return out


def get(store: Any, todo_id: int) -> Optional[Dict[str, Any]]:
    if not ensure(store):
        return None
    rows = _rows(store, "SELECT * FROM todos WHERE id = ?", (int(todo_id),))
    return _decode(rows[0]) if rows else None


def by_key(store: Any, key: str) -> Optional[Dict[str, Any]]:
    if not ensure(store):
        return None
    rows = _rows(store, "SELECT * FROM todos WHERE source_key = ?", (key,))
    return _decode(rows[0]) if rows else None


def entries(store: Any, workstream: Optional[str] = None, *, closed: bool = False,
            limit: int = 200) -> List[Dict[str, Any]]:
    """One workstream's entries (UNSORTED for the holding list), open ones by default; every open entry when
    `workstream` is None. Never another workstream's."""
    if not ensure(store):
        return []
    sql = "SELECT * FROM todos WHERE " + ("closed_at IS NOT NULL" if closed else "closed_at IS NULL")
    params: Tuple[Any, ...] = ()
    if workstream is not None:
        sql += " AND workstream = ?"
        params = (workstream,)
    sql += (" ORDER BY closed_at DESC, id DESC" if closed else " ORDER BY id DESC") + f" LIMIT {int(limit)}"
    return [_decode(r) for r in _rows(store, sql, params)]


# -- reading the sources -----------------------------------------------------------------------------------

def _from_owner(r: Dict[str, Any]) -> bool:
    from .manager import CONSOLE_CHAT, OWNER_THREAD
    if str(r.get("chat_id") or "") in (OWNER_THREAD, CONSOLE_CHAT):
        return True
    who = _low(r.get("sender_name"))
    return bool(who) and who in {_low(_OWNER_NAME), _low(_OWNER_FIRST)}


def _status(r: Dict[str, Any]) -> Dict[str, Any]:
    try:
        st = json.loads(r.get("status_json") or "{}")
    except (TypeError, ValueError):
        st = {}
    return st if isinstance(st, dict) else {}


def _system_titles() -> set:
    from . import suggestions, workstreams
    return {t.lower() for t in workstreams._SYSTEM_TITLES} | {suggestions.SHARED_TASK_TITLE.lower()}


def _is_run_of_feed_or_schedule(r: Dict[str, Any]) -> bool:
    return str(r.get("summary") or "").startswith("Feed:") or r.get("schedule_id") is not None


def is_question(text: str) -> bool:
    """A plain question (asked and answered), never a to-do by itself."""
    t = " ".join(str(text or "").split())
    t = re.sub(r"^\[[^\]]*\]\s*", "", t)
    t = re.sub(r"^@\w+\s*", "", t)
    return bool(t) and (t.rstrip().endswith("?") or bool(_QUESTION.match(t))) and len(t) < 300


def _surface(r: Dict[str, Any]) -> str:
    mode = str(r.get("mode") or "")
    return {"telegram": "Telegram", "imessage": "iMessage", "whatsapp": "WhatsApp", "console": "Console",
            "email": "Mail", "voice": "Voice"}.get(mode, mode.title() if mode else "")


def _origin_of_request(r: Dict[str, Any]) -> Dict[str, Any]:
    st = _status(r)
    if st.get("prepare"):
        return {"kind": "source", "source": str(st.get("feed_source") or ""), "surface": ""}
    if st.get("suggestion_id"):
        return {"kind": "suggestion", "surface": ""}
    if str(r.get("state")) in ("goal_asked", "goal_proposed"):
        return {"kind": "goal", "surface": ""}
    who = "" if _from_owner(r) else str(r.get("sender_name") or "")
    return {"kind": "ask", "surface": _surface(r), "who": who}


def _clean_title(text: Any, limit: int = 140) -> str:
    from . import cleantext, ownertext
    t = re.sub(r"^\[[^\]]*\]\s*", "", " ".join(str(text or "").split()))
    for prefix in ("Suggestion: ", "Goal proposal: ", "Goal: "):
        if t.startswith(prefix):
            t = t[len(prefix):]
    t = cleantext.clean_text(t)
    return ownertext.one_line(t, limit) if t else ""


def _own_work(prep: Any) -> str:
    """The work a request's own card stands for (gate/readycard.py work_card), as the decision on the email named it.
    One email can ask for several jobs: each is its own request under the summary of the whole, so each entry is named
    by its job and no two of them read the same."""
    from . import readycard
    if not isinstance(prep, dict) or not prep.get(readycard.WORK_CARD):
        return ""
    return str(prep.get(readycard.ASKED) or "").strip()


def _when(item: Any) -> Optional[float]:
    """When a watched item happens or is due (its "when" or due date), or None."""
    if not isinstance(item, dict):
        return None
    try:
        from .feeds import due_epoch
        at = due_epoch(item.get("due_date") or item.get("when") or item.get("start"))
        return float(at) if at else None
    except Exception:  # noqa: BLE001
        return None


def _task_ws_names(store: Any) -> Dict[int, str]:
    try:                                # read only: a store without workstreams simply has none
        return {int(w["id"]): str(w["name"]) for w in _rows(store, "SELECT id, name FROM workstreams")}
    except Exception:  # noqa: BLE001
        try:
            store._db.rollback()
        except Exception:
            pass
        return {}


def _task_unit(task: Dict[str, Any], reqs: List[Dict[str, Any]], followups: List[Dict[str, Any]],
               now: float, *, arrival: bool = False) -> Optional[Dict[str, Any]]:
    """A task as a to-do: (state, path, origin, ...) or None when it is not one."""
    relevant = [r for r in reqs if not _is_run_of_feed_or_schedule(r) or str(r.get("state")) in _WAITING]
    if not relevant and not followups:
        return None
    first = relevant[0] if relevant else None
    latest = relevant[-1] if relevant else None
    waiting = [r for r in relevant if str(r.get("state")) in _WAITING]
    asked = str((first or {}).get("original_message") or task.get("title") or "")
    if (not arrival and not waiting and not followups
            and (is_question(asked) or is_question(task.get("title") or ""))):
        return None
    task_state = str(task.get("state") or "")
    path = "bot"
    due = None
    if waiting:
        state = "waiting"
        if not _from_owner(waiting[-1]):
            path = "owner"                  # another person's ask: the decision is his
    elif latest is not None and str(latest.get("state")) in _RUNNING:
        state = "doing"
    elif followups:
        state = "todo"
        due = min(float(f["due_at"]) for f in followups)
    elif latest is not None and str(latest.get("state")) in _DECLINED:
        state = "done"
    elif task_state in ("done", "closed") or (latest is not None and str(latest.get("state")) == "done"):
        state = "done"
    elif latest is not None and str(latest.get("state")) in _NOT_DONE:
        state = "todo"
    else:
        state = "todo"
    closed_by = ""
    if state == "done":
        # A task ended because its last run never got done (gate/task.py settle) lapsed; no work finished it.
        closed_by = ("owner" if latest is not None and str(latest.get("state")) in _DECLINED else
                     "lapsed" if latest is not None and str(latest.get("state")) in _NOT_DONE else "work")
    elif state == "todo" and not followups and now - float(task.get("updated_at") or now) > LAPSE_S:
        state, closed_by = "done", "lapsed"
    origin = _origin_of_request(first) if first else {"kind": "followup", "surface": ""}
    anchor = (waiting[-1] if waiting else (first or {}))
    return {"state": state, "path": path, "origin": origin, "due_at": due, "closed_by": closed_by,
            "request_id": anchor.get("id"), "request_ids": [int(r["id"]) for r in reqs],
            "asked": asked, "created_at": float((first or task).get("created_at") or now)}


def _marks(values: List[Any]) -> str:
    return ",".join("?" for _ in values) or "NULL"


def plan(store: Any, now: Optional[float] = None, conf: Optional[Dict[str, Any]] = None, *,
         scope: Optional[Dict[str, List[Any]]] = None, arrival: bool = False) -> List[Dict[str, Any]]:
    """What the log should hold right now, read from the sources, without writing anything: one dict per
    unit (an entry to create or to bring up to date). Code only.

    `scope` limits it to the things that just changed ({"requests", "tasks", "goals", "school", "proofs"}: ids
    or keys), which is how an entry appears the moment its source changes (`touch`); None reads everything
    (the backfill and the safety-net sync). `arrival`: the unit comes from the decision just made on an
    event (a request exists because the Decide step judged there is work), so it is not second-guessed;
    the backfill alone leaves out old asks that were plain questions."""
    now = time.time() if now is None else now
    sc = scope or {}
    conf = conf or config()
    out: List[Dict[str, Any]] = []
    ws_names = _task_ws_names(store)
    system = _system_titles()
    since = now - LOOKBACK_S

    def q(sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
        try:
            return _rows(store, sql, params)
        except Exception as exc:  # noqa: BLE001 - one missing source never stops the rest
            try:
                store._db.rollback()
            except Exception:
                pass
            logger.debug("[todos] a source could not be read: %s", exc)
            return []

    # Asks, grouped by task; asks on the shared threads one by one.
    waiting_list = ",".join(f"'{s}'" for s in _WAITING)
    cols = ("SELECT id, chat_id, sender, sender_name, mode, original_message, summary, state, status_json, created_at, "
            "updated_at, task_id, schedule_id FROM requests ")
    if scope is None:
        reqs = q(cols + f"WHERE updated_at > ? OR state IN ({waiting_list}) ORDER BY id", (since,))
        followups = q("SELECT id, task_id, request_id, due_at, note FROM followups WHERE status = 'pending'")
    else:
        rids = [int(x) for x in sc.get("requests") or []]
        tids = [int(x) for x in sc.get("tasks") or []]
        tids += [int(r["task_id"]) for r in (q(f"SELECT task_id FROM requests WHERE id IN ({_marks(rids)})", tuple(rids))
                                             if rids else []) if r.get("task_id") is not None]
        tids = sorted(set(tids))
        if tids:                            # a shared thread's other asks are not this change's business
            shared = {t["id"] for t in q(f"SELECT id, title FROM tasks WHERE id IN ({_marks(tids)})", tuple(tids))
                      if str(t.get("title") or "").strip().lower() in system}
            tids = [t for t in tids if t not in shared]
        reqs = q(cols + f"WHERE id IN ({_marks(rids)}) OR task_id IN ({_marks(tids)}) ORDER BY id",
                 tuple(rids) + tuple(tids)) if (rids or tids) else []
        followups = q(f"SELECT id, task_id, request_id, due_at, note FROM followups WHERE status = 'pending' "
                      f"AND task_id IN ({_marks(tids)})", tuple(tids)) if tids else []
    task_ids = sorted({int(r["task_id"]) for r in reqs if r.get("task_id") is not None})
    task_ids = sorted(set(task_ids) | {int(f["task_id"]) for f in followups})
    tasks: Dict[int, Dict[str, Any]] = {}
    for chunk in range(0, len(task_ids), 400):
        ids = task_ids[chunk:chunk + 400]
        if not ids:
            continue
        for t in q("SELECT id, title, display_title, state, updated_at, created_at, workstream_id FROM tasks WHERE id IN ("
                   + ",".join("?" for _ in ids) + ")", tuple(ids)):
            tasks[int(t["id"])] = t
    by_task: Dict[int, List[Dict[str, Any]]] = {}
    for r in reqs:
        tid = r.get("task_id")
        task = tasks.get(int(tid)) if tid is not None else None
        shared = task is None or str(task.get("title") or "").strip().lower() in system
        if shared:
            if str(r.get("state")) not in _WAITING:
                continue
            st = _status(r)
            source = str(st.get("feed_source") or "")
            prep = st.get("prepare") or {}
            title = _clean_title(_own_work(prep) or r.get("summary") or r.get("original_message"))
            if not title:
                continue
            ws, how = place(conf, source=source, title=f"{title} {r.get('original_message') or ''}")
            if ws is None:
                continue
            out.append({"key": f"request:{r['id']}", "source": "request", "task_id": None, "request_id": int(r["id"]),
                        "goal_id": None, "title": title, "workstream": ws, "placed_by": how, "path": "owner",
                        "state": "waiting", "origin": _origin_of_request(r), "depends": [],
                        "due_at": _when(prep.get("item")), "closed_by": "", "card_request_id": int(r["id"]),
                        "created_at": float(r["created_at"] or now),
                        "item": {"kind": str(prep.get("kind") or "")} if prep else {}})
            continue
        by_task.setdefault(int(tid), []).append(r)
    fu_by_task: Dict[int, List[Dict[str, Any]]] = {}
    for f in followups:
        fu_by_task.setdefault(int(f["task_id"]), []).append(f)
    for tid in sorted(set(by_task) | set(fu_by_task)):
        task = tasks.get(tid)
        if task is None or str(task.get("title") or "").strip().lower() in system:
            continue
        unit = _task_unit(task, by_task.get(tid, []), fu_by_task.get(tid, []), now, arrival=arrival)
        if unit is None:
            continue
        title = _clean_title(task.get("display_title") or task.get("title"))
        ws_name = ws_names.get(int(task["workstream_id"])) if task.get("workstream_id") is not None else ""
        ws, how = place(conf, task_ws=ws_name or "", title=f"{title} {unit['asked']}")
        if ws is None:
            continue
        out.append({"key": f"task:{tid}", "source": "task", "task_id": tid, "request_id": unit["request_id"],
                    "request_ids": unit["request_ids"], "goal_id": None, "title": title or "Untitled",
                    "workstream": ws, "placed_by": how, "path": unit["path"], "state": unit["state"],
                    "origin": unit["origin"], "depends": [], "due_at": unit["due_at"], "closed_by": unit["closed_by"],
                    "card_request_id": unit["request_id"] if unit["state"] == "waiting" else None,
                    "created_at": unit["created_at"], "asked": unit["asked"], "item": {}})

    # A goal's unfinished steps, each depending on its predecessors.
    from . import goalplan
    gids = [int(x) for x in sc.get("goals") or []]
    goal_rows = (q("SELECT id, title, status, workstream_id, checklist_json, updated_at FROM goals "
                   "WHERE status IN ('active', 'waiting', 'blocked', 'paused', 'met', 'dropped') AND updated_at > ?",
                   (now - 60 * 86400,)) if scope is None else
                 q(f"SELECT id, title, status, workstream_id, checklist_json, updated_at FROM goals WHERE id IN ({_marks(gids)})",
                   tuple(gids)) if gids else [])
    for g in goal_rows:
        try:
            acts = goalplan.activities(json.loads(g.get("checklist_json") or "[]"))
        except (TypeError, ValueError):
            acts = []
        ws_name = ws_names.get(int(g["workstream_id"])) if g.get("workstream_id") is not None else ""
        ws, how = place(conf, goal_ws=ws_name or "", title=str(g.get("title") or ""))
        if ws is None:
            continue
        over = str(g.get("status")) in ("met", "dropped")
        done_ids = {a["id"] for a in acts if a.get("state") == "done" or a.get("done")}
        for a in acts:
            st = str(a.get("state") or ("done" if a.get("done") else "todo"))
            state = {"done": "done", "running": "doing", "yes": "waiting", "waiting": "doing",
                     "declined": "done", "failed": "todo"}.get(st, "todo")
            if state == "todo" and g.get("status") == "blocked" and all(d in done_ids for d in a.get("after") or []):
                state = "waiting"           # the goal is blocked on him: its ready step waits for his answer
            closed_by = "work" if st == "done" else ("owner" if st == "declined" else "")
            if over and state != "done":
                state, closed_by = "done", ("work" if g.get("status") == "met" else "owner")
            out.append({"key": f"goal:{g['id']}:{a['id']}", "source": "goal", "task_id": None,
                        "request_id": a.get("request_id"), "goal_id": int(g["id"]),
                        "title": _clean_title(a.get("text"), 120), "workstream": ws, "placed_by": how,
                        "path": "owner" if a.get("kind") in goalplan.NEEDS_YES else "bot", "state": state,
                        "origin": {"kind": "goal", "goal": _clean_title(g.get("title"), 80), "surface": ""},
                        "depends": [f"goal:{g['id']}:{d}" for d in a.get("after") or []], "due_at": a.get("at"),
                        "closed_by": closed_by, "card_request_id": a.get("request_id") if st == "yes" else None,
                        "created_at": float(g.get("updated_at") or now), "item": {}})

    # Coursework not yet submitted.
    keys = [str(x) for x in sc.get("school") or []]
    school_rows = (q("SELECT item_key, state, request_id, due_at, updated_at, detail_json FROM school_items")
                   if scope is None else
                   q(f"SELECT item_key, state, request_id, due_at, updated_at, detail_json FROM school_items "
                     f"WHERE item_key IN ({_marks(keys)})", tuple(keys)) if keys else [])
    for s in school_rows:
        try:
            d = json.loads(s.get("detail_json") or "{}")
        except (TypeError, ValueError):
            d = {}
        st = str(s.get("state") or "")
        due = float(s.get("due_at") or 0) or None
        if st in ("submitted", "done"):
            state, closed_by = "done", "work"
        elif st in ("preparing", "checking"):
            state, closed_by = "doing", ""
        elif st == "carded":
            state, closed_by = "waiting", ""
        else:
            state, closed_by = "todo", ""
            if due and now - due > LAPSE_S:
                state, closed_by = "done", "lapsed"
        title = _clean_title(d.get("title") or d.get("name") or s.get("item_key"), 120)
        ws, how = place(conf, source="coursework", title=f"{title} {d.get('course') or ''}")
        if ws is None:
            continue
        out.append({"key": f"school:{s['item_key']}", "source": "school", "task_id": None,
                    "request_id": s.get("request_id"), "goal_id": None, "title": title, "workstream": ws,
                    "placed_by": how, "path": "bot" if state == "doing" else "owner", "state": state,
                    "origin": {"kind": "source", "source": "coursework", "surface": ""}, "depends": [],
                    "due_at": due, "closed_by": closed_by,
                    "card_request_id": s.get("request_id") if st == "carded" else None,
                    "created_at": float(s.get("updated_at") or now), "item": {}})

    # Proofs he commented on or disapproved, until they are settled or a newer proof answers them.
    try:
        from . import proofreview
        proofs = proofreview.items(store) if scope is None or sc.get("proofs") else []
    except Exception:  # noqa: BLE001
        proofs = []
    answered = {str(p.get("fixes")) for p in proofs if p.get("fixes")}
    wanted = {str(x) for x in sc.get("proofs") or []}
    for p in proofs:
        if scope is not None and str(p.get("id")) not in wanted:
            continue
        if now - float(p.get("at") or 0) > LOOKBACK_S:
            continue
        said = [c.get("text") if isinstance(c, dict) else c for c in p.get("comments") or []]
        said += [r.get("comment") for r in p.get("reviews") or [] if isinstance(r, dict)
                 and r.get("verdict") in ("disapprove", "comment")]
        said = [str(x) for x in said if x]
        if not said:
            continue
        open_ = str(p.get("status")) == "open" and str(p.get("id")) not in answered
        title = _clean_title(p.get("caption") or p.get("about") or "Proof", 100)
        ws, how = place(conf, title=" ".join(str(p.get(k) or "") for k in ("caption", "about", "deliverable")))
        if ws is None:
            continue
        out.append({"key": f"proof:{p['id']}", "source": "proof", "task_id": None, "request_id": None, "goal_id": None,
                    "title": title, "workstream": ws, "placed_by": how, "path": "bot",
                    "state": "todo" if open_ else "done", "origin": {"kind": "proof", "surface": "Telegram"},
                    "depends": [], "due_at": None, "closed_by": "" if open_ else "work", "card_request_id": None,
                    "created_at": float(p.get("at") or now), "item": {"comment": _clean_title(said[-1], 200)}})
    return out


# -- bringing the log up to date ------------------------------------------------------------------------

def _owner_added_for(store: Any, unit: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A line he added that the assistant started as his own message: the task that message made is that
    same entry."""
    asked = _low(unit.get("asked"))
    if not asked:
        return None
    for e in _rows(store, "SELECT * FROM todos WHERE source = 'owner' AND task_id IS NULL AND closed_at IS NULL "
                          "AND forwarded = 'started' AND created_at <= ?", (float(unit["created_at"]) + 5,)):
        item = _decode(e).get("item") or {}
        if _low(item.get("run")) == asked and float(unit["created_at"]) - float(e["created_at"]) < 3600:
            return _decode(e)
    return None


def _existing_for(store: Any, unit: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The entry this unit already is: by its key, else (for a task) the entry of a request on it (a
    suggestion he said yes to, a prepared ask, a goal step, a forwarded item), else a line he added."""
    found = by_key(store, unit["key"])
    if found:
        return found
    if unit["source"] == "task":
        ids = [int(x) for x in unit.get("request_ids") or [] if x is not None]
        rows = _rows(store, "SELECT * FROM todos WHERE task_id = ?", (int(unit["task_id"]),))
        if not rows and ids:
            rows = _rows(store, "SELECT * FROM todos WHERE request_id IN (" + ",".join("?" for _ in ids) + ") "
                                "OR card_request_id IN (" + ",".join("?" for _ in ids) + ") ORDER BY id",
                         tuple(ids) + tuple(ids))
        if rows:
            return _decode(rows[0])
        return _owner_added_for(store, unit)
    if unit["source"] == "request" and _CARDING.get(id(store)) is not None:
        # The card this log is sending right now for one of its entries: that entry, never a second one.
        found = get(store, int(_CARDING[id(store)]))
        if found:
            return found
    if unit.get("request_id") is not None:
        # The entry that request already is: a goal step's or coursework item's run (a task entry), or a card
        # the log forwarded (the suggestion it went out as).
        rid = int(unit["request_id"])
        rows = _rows(store, "SELECT * FROM todos WHERE request_id = ? OR card_request_id = ? ORDER BY id", (rid, rid))
        if rows:
            return _decode(rows[0])
    return None


def _close(store: Any, todo_id: int, by: str, now: float, state: str = "done") -> None:
    n = _write(store, "UPDATE todos SET state = ?, closed_at = ?, closed_by = ?, updated_at = ? WHERE id = ? "
                      "AND closed_at IS NULL", (state, now, by, now, int(todo_id)))
    notify = getattr(store, "notify_change", None)
    if n and callable(notify):
        notify("todo", int(todo_id))        # what waits on this entry hears it closed (gate/deps.py)


def apply(store: Any, units: List[Dict[str, Any]], now: Optional[float] = None, *,
          backfill: bool = False) -> Dict[str, Any]:
    """Make the log match the plan: create what is new and open, bring the rest up to date, close what is
    done. One entry per unit, never two. Returns {"created": [ids], "closed": n, "updated": n}."""
    now = time.time() if now is None else now
    created: List[int] = []
    touched: set = set()
    changed: List[int] = []
    closed_ids: List[int] = []
    closed = updated = 0
    for u in units:
        e = _existing_for(store, u)
        if e is not None:
            touched.add(int(e["id"]))
        if e is None:
            if u["state"] == "done":
                continue                    # already finished when first seen: nothing to do, nothing logged
            row = {"source": u["source"], "source_key": u["key"], "task_id": u.get("task_id"),
                   "request_id": u.get("request_id"), "goal_id": u.get("goal_id"), "title": u["title"][:300],
                   "workstream": u["workstream"], "placed_by": u["placed_by"], "path": u["path"],
                   "state": u["state"], "origin_json": json.dumps(u.get("origin") or {}),
                   "depends_json": json.dumps(u.get("depends") or []), "item_json": json.dumps(u.get("item") or {}),
                   "due_at": u.get("due_at"), "card_request_id": u.get("card_request_id"),
                   "forwarded": "backfill" if backfill else ("own card" if u.get("card_request_id") else ""),
                   "created_at": now, "updated_at": now, "closed_at": None, "closed_by": ""}
            try:
                created.append(_insert(store, row))
                touched.add(created[-1])
            except Exception as exc:  # noqa: BLE001 - a racing sync made it first: the one entry stands
                try:
                    store._db.rollback()
                except Exception:
                    pass
                logger.debug("[todos] %s already logged: %s", u["key"], exc)
            continue
        if e.get("closed_at") is not None:
            continue                        # closed stays closed (in the log); a reopened task makes no second entry
        if u["state"] == "done" and u.get("closed_by") == "lapsed" and (e.get("item") or {}).get("made_task"):
            u = {**u, "state": "todo", "closed_by": ""}     # a task he made never lapses
        changes: Dict[str, Any] = {}
        if e["source"] == "owner" and u["source"] == "task":
            changes["task_id"] = u["task_id"]
        if e["source"] in ("owner", "feed", "request") and u["source"] == "task" and not e.get("task_id"):
            changes["task_id"] = u["task_id"]
        for col in ("state", "due_at"):
            if u.get(col) != e.get(col) and not (col == "due_at" and u.get(col) is None):
                changes[col] = u.get(col)
        if (e.get("placed_by") != "owner" and e["source"] not in ("feed", "owner") and u["workstream"] != e.get("workstream")
                and u["placed_by"]):
            changes["workstream"], changes["placed_by"] = u["workstream"], u["placed_by"]
        if u.get("depends") and u["depends"] != e.get("depends"):
            changes["depends_json"] = json.dumps(u["depends"])
        if u.get("card_request_id") and not e.get("card_request_id"):
            changes["card_request_id"] = u["card_request_id"]
        if e["source"] == "request" and u["source"] == "request" and u["title"][:300] != (e.get("title") or ""):
            changes["title"] = u["title"][:300]     # an ask's entry is named as the plan names it, one logged before too
        if e["source"] in ("owner", "feed") and u["source"] == "task" and u["state"] == "todo" and e["state"] != "todo":
            changes.pop("state", None)      # his own line or a forwarded item stays as it was until its task moves
        if changes:
            changes["updated_at"] = now
            sets = ", ".join(f"{k} = ?" for k in changes)
            _write(store, f"UPDATE todos SET {sets} WHERE id = ?", tuple(changes.values()) + (int(e["id"]),))
            updated += 1
            if u["state"] != "done":
                changed.append(int(e["id"]))
        if u["state"] == "done":
            _close(store, int(e["id"]), u.get("closed_by") or "work", now)
            closed += 1
            closed_ids.append(int(e["id"]))
    return {"created": created, "closed": closed, "updated": updated, "touched": touched,
            "changed": changed, "closed_ids": closed_ids}


def _settle_untouched(store: Any, touched: set, now: float, only: Optional[List[int]] = None) -> List[int]:
    """Open entries no source named this time: their source moved on. A shared-thread ask was answered (it
    closes by how), a task left the window (done closes it, else it lapses after LAPSE_S), a goal's step left
    its plan, a coursework item or a proof is gone. Lines he added and forwarded items stay until their task
    ends or he checks them off, and a promise until it is delivered or checked off."""
    done: List[int] = []
    rows = entries(store, None, limit=5000)
    if only is not None:
        rows = [e for e in rows if int(e["id"]) in set(only)]
    for e in rows:
        if int(e["id"]) in touched:
            continue
        card = e.get("card_request_id") if e["source"] in ("owner", "feed") else e.get("request_id")
        if e["source"] in ("owner", "feed") and not e.get("task_id") and not card:
            continue                        # his own line, or a forwarded item with no card: until he checks it off
        by = ""
        if e["source"] in ("request", "owner", "feed") and card is not None and not e.get("task_id"):
            req = _rows(store, "SELECT state FROM requests WHERE id = ?", (int(card),))
            st = str(req[0]["state"]) if req else ""
            if st in _WAITING or (e["source"] == "feed" and st in _NOT_DONE):
                continue                    # a card that lapsed unanswered leaves the item his
            by = "owner" if st in _DECLINED else ("lapsed" if st in _NOT_DONE or not st else "work")
        elif e.get("task_id"):
            t = _rows(store, "SELECT state, updated_at, meta_json FROM tasks WHERE id = ?", (int(e["task_id"]),))
            if t and str(t[0]["state"]) in ("done", "closed"):
                from . import task as taskmod
                by = "owner" if taskmod.parse_meta(t[0].get("meta_json")).get("state_by") == "owner" else "work"
            elif (e.get("item") or {}).get("made_task") and t:
                pass                        # a task he made never lapses: he or its work ends it
            elif not t or now - float(t[0]["updated_at"] or 0) > LAPSE_S:
                by = "lapsed"
        elif e["source"] in ("goal", "school", "proof"):
            by = "work"
        if by:
            _close(store, int(e["id"]), by, now)
            done.append(int(e["id"]))
    return done


def _close_passed(store: Any, now: float) -> List[int]:
    """A to-do about a meeting or an event closes once its time has passed (nothing else announces it)."""
    out: List[int] = []
    for e in entries(store, None, limit=5000):
        o = e.get("origin") or {}
        timed = "calendar" in str(o.get("source") or "") or str((e.get("item") or {}).get("kind") or "") == "rsvp"
        if timed and e.get("due_at") and float(e["due_at"]) < now - 3600:
            _close(store, int(e["id"]), "passed", now)
            out.append(int(e["id"]))
    return out


def sync(store: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """Bring the log up to date from the sources. The first sync on an empty log is the backfill: what is
    open today is logged, and nothing about it is forwarded (it had its moment already)."""
    if not enabled() or not ensure(store):
        return {"created": [], "closed": 0, "updated": 0}
    now = time.time() if now is None else now
    from . import workstreams
    workstreams.ensure(store)
    first = not _rows(store, "SELECT id FROM todos LIMIT 1")
    out = apply(store, plan(store, now), now, backfill=first)
    settled = _settle_untouched(store, out.pop("touched"), now) + _close_passed(store, now)
    out["closed"] += len(settled)
    _publish(store, out["created"], out.pop("changed"), out.pop("closed_ids") + settled)
    if out["created"] or out["closed"]:
        logger.info("[todos] %d new, %d closed%s", len(out["created"]), out["closed"], " (backfill)" if first else "")
    return out


# -- as it happens -----------------------------------------------------------------------------------------

_CARDING: Dict[int, int] = {}       # store -> the entry whose card is being sent this moment
_LIVE_STORES: "weakref.WeakSet[Any]" = weakref.WeakSet()   # stores whose changes update the log as they happen
_LOOP: Optional[asyncio.AbstractEventLoop] = None


def _linked(store: Any, kind: str, key: Any) -> List[int]:
    """The open entries that stand for this thing, so one that no unit names any more is settled now."""
    col = {"request": "request_id = ? OR card_request_id = ?", "task": "task_id = ?", "goal": "goal_id = ?"}.get(kind)
    if col:
        params = (int(key), int(key)) if kind == "request" else (int(key),)
        return [int(r["id"]) for r in _rows(store, f"SELECT id FROM todos WHERE closed_at IS NULL AND ({col})", params)]
    prefix = {"school": "school:", "proof": "proof:"}.get(kind)
    if prefix:
        return [int(r["id"]) for r in _rows(store, "SELECT id FROM todos WHERE closed_at IS NULL AND source_key = ?",
                                            (f"{prefix}{key}",))]
    return []


def touch(store: Any, kind: str, key: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """One thing just changed (a request was made or moved, a task or its follow-up, a goal's plan, a
    coursework item, a proof): its entry is made, moved or closed now, and the console is told. The entry
    is the outcome of the decision already made on the event (a request exists only when the Decide step,
    the feed triage or the suggestion pass judged there is work), with the workstream that work already
    has; a thing judged as nothing to do never reaches here and makes no entry."""
    scope = {"request": {"requests": [key]}, "task": {"tasks": [key]}, "goal": {"goals": [key]},
             "school": {"school": [key]}, "proof": {"proofs": [key]}}.get(kind)
    if scope is None or not enabled() or not ensure(store):
        return {}
    now = time.time() if now is None else now
    out = apply(store, plan(store, now, scope=scope, arrival=True), now)
    settled = _settle_untouched(store, out["touched"], now, only=_linked(store, kind, key))
    _publish(store, out["created"], out["changed"], out["closed_ids"] + settled)
    return {"created": out["created"], "changed": out["changed"], "closed": out["closed_ids"] + settled}


def _on_change(store: Any, kind: str, key: Any) -> None:
    if store not in _LIVE_STORES:
        return
    if kind == "task_meta":                 # its deadline, priority or tags: the entry's row is the same, its line is not
        _publish(store, [], _linked(store, "task", key), [])
        return
    touch(store, kind, key)


def _publish(store: Any, created: List[int], changed: List[int], closed: List[int]) -> None:
    """Tell the console's live updates (console/events.py, kind "todo.changed"): which entry, of which
    workstream, was added, changed or closed. No words: the page reads the entry itself."""
    events = []
    for action, ids in (("added", created), ("changed", changed), ("closed", closed)):
        for i in dict.fromkeys(ids):
            row = _rows(store, "SELECT workstream, state FROM todos WHERE id = ?", (int(i),))
            if row:
                events.append({"id": int(i), "action": action, "workstream": row[0]["workstream"] or UNSORTED_NAME,
                               "state": "done" if action == "closed" else row[0]["state"]})
    if not events:
        return
    try:
        from ..console import events as console_events
    except Exception:  # noqa: BLE001 - no console in this process
        return
    for ev in events:
        try:
            asyncio.get_running_loop()
            console_events.publish("todo.changed", ev)
        except RuntimeError:            # a worker thread (the safety-net sync): hand it to the loop
            if _LOOP is not None and not _LOOP.is_closed() and _LOOP.is_running():
                _LOOP.call_soon_threadsafe(console_events.publish, "todo.changed", ev)
            else:
                console_events.publish("todo.changed", ev)


def begin(manager: Any) -> "asyncio.Task[None]":
    """Wire the log to its sources as they change (Store.notify_change) and start the safety-net sync."""
    global _LOOP
    _LOOP = asyncio.get_running_loop()
    _LIVE_STORES.add(manager.store)
    from .store import Store
    if _on_change not in Store.CHANGE_LISTENERS:
        Store.CHANGE_LISTENERS.append(_on_change)
    return _LOOP.create_task(loop(manager))


async def loop(manager: Any) -> None:
    """The safety net: everything that changed without a notice (a task that ran stale, a meeting whose time
    passed) is brought up to date every few minutes; the first run on an empty log is the backfill. Never
    raises."""
    await asyncio.sleep(20)
    while True:
        try:
            await asyncio.to_thread(sync, manager.store)
            from . import promises
            await asyncio.to_thread(promises.remember, manager.store)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[todos] sync failed: %s", exc)
        await asyncio.sleep(SYNC_EVERY_S)


# -- checking off, moving, adding --------------------------------------------------------------------------

def check_off(store: Any, todo_id: int, by: str = "owner", now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """He checked it off: it leaves the list and stays in the log."""
    e = get(store, todo_id)
    if e is None or e.get("closed_at") is not None:
        return None
    _close(store, int(e["id"]), by, time.time() if now is None else now)
    if (e.get("item") or {}).get("made_task") and e.get("task_id") is not None:
        # The entry of a task he made: checking it off is closing that task (gate/taskcmd.py), by him.
        task = store.get_task(int(e["task_id"]))
        if task is not None and task.is_open:
            store.task_event(int(e["task_id"]), "done", "Closed by the owner: done.", state="done", by="owner")
    return get(store, int(e["id"]))


def reopen(store: Any, todo_id: int, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Put back an entry that was closed by mistake (gate/tasktools.py): on the list again, his or the assistant's as
    it was. The ask it stood on has ended, so the entry stands by itself from here: until it is done or checked off."""
    e = get(store, todo_id)
    if e is None or e.get("closed_at") is None:
        return None
    state = "waiting" if e["path"] == "owner" and e["source"] in ("feed", "request") else "todo"
    _write(store, "UPDATE todos SET state = ?, closed_at = NULL, closed_by = '', request_id = NULL, "
                  "card_request_id = NULL, updated_at = ? WHERE id = ?",
           (state, time.time() if now is None else now, int(e["id"])))
    _publish(store, [], [int(e["id"])], [])
    return get(store, int(e["id"]))


def note_outside(store: Any, todo_id: int, key: str, entry: Dict[str, Any], limit: int = 10) -> None:
    """What he did himself about an entry (gate/outside.py), kept on it once; its state is not changed here."""
    e = get(store, todo_id)
    if e is None:
        return
    item = dict(e.get("item") or {})
    kept = [n for n in item.get(key) or [] if isinstance(n, dict) and n.get("id") != entry.get("id")]
    item[key] = (kept + [entry])[-limit:]
    _write(store, "UPDATE todos SET item_json = ?, updated_at = ? WHERE id = ?",
           (json.dumps(item), time.time(), int(todo_id)))


def close_outside(store: Any, todo_id: int, by: str, now: Optional[float] = None) -> None:
    """An entry he finished himself: off the list at once, in the log with who closed it, and the console told."""
    _close(store, int(todo_id), by, time.time() if now is None else now)
    _publish(store, [], [], [int(todo_id)])


def move(store: Any, todo_id: int, workstream: str) -> Dict[str, Any]:
    """He put an entry in a workstream by hand (or back in the holding list); the sync never changes it again."""
    name = resolve(workstream)
    if name is None:
        raise ValueError("no such workstream")
    e = get(store, todo_id)
    if e is None:
        raise ValueError("no such to-do")
    _write(store, "UPDATE todos SET workstream = ?, placed_by = 'owner', updated_at = ? WHERE id = ?",
           (name, time.time(), int(e["id"])))
    return get(store, int(e["id"]))  # type: ignore[return-value]


def add(store: Any, text: str, workstream: str, *, by: str = "Console", path: str = "owner",
        now: Optional[float] = None) -> Dict[str, Any]:
    """A line he adds himself, in the workstream he names (UNSORTED for the holding list)."""
    if not ensure(store):
        raise ValueError("the to-do log is unavailable")
    words = " ".join(str(text or "").split()).strip(" .")
    if not words:
        raise ValueError("say what to add")
    name = resolve(workstream)
    if name is None:
        raise ValueError("no such workstream")
    now = time.time() if now is None else now
    import secrets
    title = _clean_title(words, 200) or words[:200]
    row = {"source": "owner", "source_key": f"owner:{int(now * 1000)}:{secrets.token_hex(3)}", "task_id": None,
           "request_id": None, "goal_id": None, "title": title[:1].upper() + title[1:], "workstream": name,
           "placed_by": "owner", "path": path if path in PATHS else "owner", "state": "todo",
           "origin_json": json.dumps({"kind": "owner", "surface": by}), "depends_json": "[]",
           "item_json": json.dumps({"run": words}), "due_at": None, "card_request_id": None, "forwarded": "",
           "created_at": now, "updated_at": now, "closed_at": None, "closed_by": ""}
    return get(store, _insert(store, row))  # type: ignore[return-value]


def add_for_task(store: Any, task_id: int, *, by: str = "Chat", now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """A task he made himself (gate/taskcmd.py) is on his list at once: his, in the workstream its task has or its
    words name. It is the task's one entry (a run started on it later is this same entry), it is never forwarded,
    and it never lapses: he made it, so only he or its work ends it (`made_task`)."""
    if not enabled() or not ensure(store):
        return None
    found = _rows(store, "SELECT * FROM todos WHERE task_id = ? ORDER BY id", (int(task_id),))
    if found:
        return _decode(found[0])
    task = store.get_task(int(task_id))
    if task is None:
        return None
    ws_name = _task_ws_names(store).get(int(task["workstream_id"])) if task.get("workstream_id") is not None else ""
    title = _clean_title(task.get("title"), 200) or "Task"
    ws, how = place(config(), task_ws=ws_name or "", title=title)
    if ws is None:
        return None
    now = time.time() if now is None else now
    row = {"source": "owner", "source_key": f"owner:task:{int(task_id)}", "task_id": int(task_id), "request_id": None,
           "goal_id": None, "title": title, "workstream": ws, "placed_by": how, "path": "owner", "state": "todo",
           "origin_json": json.dumps({"kind": "owner", "surface": by}), "depends_json": "[]",
           "item_json": json.dumps({"made_task": True}), "due_at": None, "card_request_id": None,
           "forwarded": "his own", "created_at": now, "updated_at": now, "closed_at": None, "closed_by": ""}
    tid = _insert(store, row)
    _publish(store, [tid], [], [])
    return get(store, tid)


# -- done by the assistant itself, or forwarded to him ------------------------------------------------------

def _claim(store: Any, todo_id: int, mark: str) -> bool:
    """Take the one dispatch of an entry (a card or a start), so a racing call never makes a second."""
    return _write(store, "UPDATE todos SET forwarded = ?, updated_at = ? WHERE id = ? AND forwarded = ''",
                  (mark, time.time(), int(todo_id))) > 0


def _set(store: Any, todo_id: int, **cols: Any) -> None:
    cols["updated_at"] = time.time()
    _write(store, "UPDATE todos SET " + ", ".join(f"{k} = ?" for k in cols) + " WHERE id = ?",
           tuple(cols.values()) + (int(todo_id),))


_NEEDS = {"reply": "it needs your reply", "email": "it needs your reply", "rsvp": "it needs your answer",
          "submit": "it needs you to hand it in"}


def _who(item: Dict[str, Any]) -> str:
    raw = " ".join(str(item.get(k) or "") for k in ("detail", "from", "sender", "who")).strip()
    name = re.sub(r"<[^>]*>", "", raw).strip().strip('"')
    return _clean_title(name, 60) if name and "@" not in name else ""


_DUE_LEAD = re.compile(r"^(?P<lead>by|before|until|due(?:\s+(?:on|by))?)\s+", re.I)


def stated_deadline(item: Dict[str, Any], at: Optional[float] = None) -> Optional[float]:
    """The day an arriving item's own words say it is due ("by Friday", "due Jan 4"), or None. The words are the ones
    the decision on it already reads as its deadline (suggestions._DUE_RE, over its subject and opening); the day is
    counted from when the item arrived, and "before" a day is the day before it. Words that name no single day (a
    clock time, "end of the week") give none: an entry's deadline is never a guess."""
    from . import suggestions
    words = " ".join(str(item.get(k) or "") for k in ("subject", "title", "detail", "gist"))
    found = suggestions._DUE_RE.search(words)
    if not found:
        return None
    lead = _DUE_LEAD.match(found.group(0))
    day = when_day(found.group(0)[lead.end():] if lead else found.group(0), at)
    if day is not None and lead and lead.group("lead").lower() == "before":
        day -= 86400
    return day


def log_arrival(store: Any, source: str, item: Dict[str, Any], *, kind: str = "", direct: bool = False,
                path: str = "owner", card_request_id: Optional[int] = None, now: Optional[float] = None,
                ref: str = "") -> Optional[Dict[str, Any]]:
    """An arriving item the one decision on arriving items (gate/arrive.py) said is something to do: logged at
    once, once, in the workstream its source or words place it in, on the path the decision named, pointing at
    the card that same decision made (`card_request_id`; None when it made none). This makes no judgment of its
    own and never sends a card: an entry made here is never forwarded (its card, if any, is the decision's)."""
    if not enabled() or not isinstance(item, dict) or not ensure(store):
        return None
    from . import prepare, suggestions
    ref = ref or suggestions.item_key(source, item)
    key = f"feed:{ref}"[:500]
    found = by_key(store, key)
    if found:
        return found
    title = _clean_title(item.get("subject") or item.get("title") or prepare.item_words(item, source), 120)
    if not title:
        return None
    ws, how = place(config(), source=source, title=f"{title} {item.get('gist') or ''}")
    if ws is None:
        return None
    own = int(card_request_id) if card_request_id else None
    if own is not None:
        same = _rows(store, "SELECT * FROM todos WHERE request_id = ? OR card_request_id = ? ORDER BY id", (own, own))
        if same:
            return _decode(same[0])         # the card it became is already this one entry
    now = time.time() if now is None else now
    keep = {k: item[k] for k in ("key", "title", "subject", "detail", "from", "gist", "thread", "thread_id", "when", "due")
            if k in item and isinstance(item[k], (str, int, float))}
    path = path if path in PATHS else "owner"
    stated = stated_deadline(item, _when(item) or now)      # its own words' deadline, read by `carried`
    row = {"source": "feed", "source_key": key, "task_id": None, "request_id": own, "goal_id": None,
           "title": title, "workstream": ws, "placed_by": how, "path": path,
           "state": "waiting" if path == "owner" else "todo",
           "origin_json": json.dumps({"kind": "source", "source": source, "surface": "", "who": _who(item)}),
           "depends_json": "[]",
           "item_json": json.dumps({"source": source, "item": keep, "kind": kind, "needs": _NEEDS.get(kind, "it needs you"),
                                    "direct": bool(direct), **({"due_at": stated} if stated else {})}),
           "due_at": _when(item), "card_request_id": own,
           # Never forwarded: its one card is the decision's (or the decision made none).
           "forwarded": "own card" if own else "decided: no card",
           "created_at": now, "updated_at": now, "closed_at": None, "closed_by": ""}
    try:
        tid = _insert(store, row)
    except Exception:  # noqa: BLE001 - logged by a racing look a moment ago: that one entry stands
        try:
            store._db.rollback()
        except Exception:
            pass
        return by_key(store, key)
    _publish(store, [tid], [], [])
    return get(store, tid)


def _not_wanted(store: Any, source: str, item: Dict[str, Any]) -> bool:
    """A family he marked not wanted (gate/notwanted.py): any open mark on this item's conversation. Unlike the
    prepared and suggested paths, an item that asks him directly gets no card either; it stays on his list."""
    from . import notwanted
    try:
        conv = notwanted.family_of(source, item)["conversation"]
        return bool(conv) and any(r["conversation"] == conv for r in notwanted.active(store))
    except Exception:  # noqa: BLE001
        return False


async def forward(manager: Any, todo_id: int, *, now: Optional[float] = None) -> str:
    """Forward one of his to-dos as ONE card, only when nothing else carded it: through the suggestion card
    path (his private Telegram chat, Yes / No, its screens), never for a family he marked not wanted. Returns
    "card", "own card", "not wanted", "screened", "off", "held" (it still waits on something) or "already"."""
    store = manager.store
    e = get(store, todo_id)
    if e is None or e.get("closed_at") is not None or e["path"] != "owner":
        return "already"
    from . import deps
    if deps.held(store, f"todo:{int(e['id'])}"):
        return "held"                       # it still waits on something: offered when that clears (deps.on_ready)
    if e.get("card_request_id"):
        if not e.get("forwarded"):
            _set(store, int(e["id"]), forwarded="own card")
        return "own card"
    if e.get("forwarded"):
        return "already"
    if not forwarding():
        _claim(store, int(e["id"]), "off")
        return "off"
    data = e.get("item") or {}
    src, item = str(data.get("source") or ""), data.get("item")
    from . import cardrules, suggestions
    direct = bool(data.get("direct"))
    if src and isinstance(item, dict) and not direct and _not_wanted(store, src, item):
        _claim(store, int(e["id"]), "not wanted")
        return "not wanted"
    if not _claim(store, int(e["id"]), "sending"):
        return "already"
    needs = str(data.get("needs") or "it needs you")
    who = (e.get("origin") or {}).get("who") or ""
    offer = {"kind": "reply" if str(data.get("kind") or "") in ("reply", "email", "rsvp") else
             "work" if str(data.get("kind") or "") == "agent" else "deadline", "title": e["title"][:90],
             "thing": "request" if direct else "", "from": who, "asked": e["title"][:200],
             "text": f"{needs[:1].upper()}{needs[1:]}. I can prepare what it needs; nothing goes out without your yes.",
             "task": (f"Prepare what this needs from {_OWNER_FIRST} and show it to him; send nothing and change "
                      f"nothing: {e['title']}" + (f" (from {who} on {src})" if who else f" (from {src})" if src else "")),
             "why": (f"{who} on {src}" if who and src else src or "a to-do of yours"), "refs": [f"todo:{e['id']}"],
             # The card's plan from what the to-do holds (no model call): the item read, what is made, how it ends.
             "plan": [cardrules.step(f"Read the to-do \"{e['title']}\"" + (f" from {who}" if who else "") +
                                     (f" on {src}" if src else "")),
                      cardrules.step(f"Prepare what it needs from you: {needs}"),
                      "Show it to you here; nothing is sent or changed without your yes"],
             "from_items": [{"source": src, "item": item}] if src and isinstance(item, dict) else []}
    _CARDING[id(store)] = int(e["id"])
    try:
        # A direct ask passes no muted-kind or repeat screen: it reaches him (suggestions.screen).
        sent = await suggestions.offer(manager, offer, origin="todo", now=now, direct=direct)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[todos] #%s could not be forwarded: %s", e["id"], exc)
        sent = []
    finally:
        _CARDING.pop(id(store), None)
    if sent:
        _set(store, int(e["id"]), forwarded="card", card_request_id=int(sent[0]),
             request_id=e.get("request_id") or int(sent[0]))
        return "card"
    _set(store, int(e["id"]), forwarded="screened")
    return "screened"


# A line he adds: the assistant's or his, judged by the instance's fast model (tests swap CLASSIFY).
CLASSIFY_SYSTEM = (
    "You read one to-do line the owner added to his own list and say whose it is. \"assistant\": his assistant "
    "can do all of it by itself by reading, looking things up, preparing, drafting, summarizing or checking, "
    "sending nothing to anyone and changing nothing outside. \"owner\": it needs his own hand, voice, presence "
    "or decision, or a message or change that only he may make; and anything that is his own studying, "
    "reading or attending. When unsure, \"owner\". Answer only JSON: {\"path\": \"assistant\" | \"owner\"}."
)
CLASSIFY: Any = None


async def classify(text: str) -> str:
    """bot or owner for a line he added; owner on any doubt or failure. Text that looks like patient data never
    reaches the model."""
    try:
        from . import macfiles
        if macfiles._PHI.search(str(text or "")):
            return "owner"
        if CLASSIFY is not None:
            raw = await CLASSIFY(CLASSIFY_SYSTEM, str(text))
        else:
            from .prepare import ask_model
            raw = await asyncio.wait_for(ask_model(CLASSIFY_SYSTEM, json.dumps({"line": str(text)[:400]})), timeout=45)
        m = re.search(r"\{.*\}", str(raw or ""), re.S)
        path = str((json.loads(m.group()) if m else {}).get("path") or "")
        return "bot" if path == "assistant" else "owner"
    except Exception as exc:  # noqa: BLE001
        logger.info("[todos] an added line was taken as his own: %s", type(exc).__name__)
        return "owner"


async def add_line(manager: Any, text: str, workstream: str, *, by: str = "Console") -> Dict[str, Any]:
    """He adds a line. Its path is judged; one the assistant may do itself starts at once with no card, the
    rest stays on his list (he added it, so nothing is forwarded)."""
    path = await classify(text)
    e = add(manager.store, text, workstream, by=by, path=path)
    if e["path"] == "bot":
        await start(manager, int(e["id"]))
    return get(manager.store, int(e["id"])) or e


def _task_workstream_for(store: Any, name: str) -> str:
    """The task workstream a run for this to-do workstream is opened in (its first that exists)."""
    from . import workstreams
    for s in config()["streams"]:
        if s["name"] == name:
            for cand in [s["name"]] + sorted(s["from"]):
                ws = workstreams.by_name(store, cand)
                if ws and not ws.get("archived"):
                    return str(ws["name"])
    return ""


async def start(manager: Any, todo_id: int) -> bool:
    """A to-do the assistant may do itself starts at once, as the owner's own message through his inbox
    (gate/consolechat.py): the same router, run, roles and holds as anything he types, so a write, a send or
    a merge inside it still asks him exactly as before. No card. The task it opens is this same entry."""
    store = manager.store
    e = get(store, todo_id)
    from . import deps
    if e is not None and deps.held(store, f"todo:{int(e['id'])}"):
        return False                        # it still waits on something: started when that clears (deps.on_ready)
    if e is None or e["path"] != "bot" or e.get("closed_at") is not None or not _claim(store, int(e["id"]), "started"):
        return False
    from . import consolechat
    body: Dict[str, Any] = {"text": str((e.get("item") or {}).get("run") or e["title"]), "client_id": f"todo-{e['id']}"}
    ws_name = _task_workstream_for(store, e["workstream"]) if e["workstream"] else ""
    if ws_name:
        body["workstream"] = ws_name
    try:
        await consolechat.submit(getattr(manager, "gateway", None), manager, body)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[todos] #%s could not be started: %s", e["id"], exc)
        _set(store, int(e["id"]), forwarded="")
        return False
    _set(store, int(e["id"]), state="doing")
    return True


# -- one workstream at a time ----------------------------------------------------------------------------

STATE_WORDS = {"todo": "to do", "doing": "doing", "waiting": "waiting on you", "done": "done"}
PRIORITY_RANK = {"urgent": 0, "high": 1, "normal": 2, "low": 3}
SOON_S = 2 * 86400.0                # "due soon": a deadline within two days
META_FIELDS = ("priority", "due_at")   # what he may set on an entry


def _task_meta(store: Any, task_ids: Any) -> Dict[int, Dict[str, Any]]:
    """Each named task's metadata (gate/task.py), in one read per 400."""
    from . import task as taskmod
    ids = sorted({int(t) for t in task_ids if t is not None})
    out: Dict[int, Dict[str, Any]] = {}
    for at in range(0, len(ids), 400):
        part = ids[at:at + 400]
        for r in _rows(store, f"SELECT id, meta_json FROM tasks WHERE id IN ({_marks(part)})", tuple(part)):
            out[int(r["id"])] = taskmod.parse_meta(r.get("meta_json"))
    return out


DEADLINE_SOURCES = ("school", "promise", "goal")


def _own_deadline(e: Dict[str, Any]) -> Optional[float]:
    """The deadline an entry's own row holds, or None. Its `due_at` column is one only for an assignment, a promise
    of his and a goal's step. For an ask it is when its follow-up next looks, and for an item a watched source
    brought it is when that item arrived or happens (a message's time, a meeting's start): neither is a deadline.
    A watched item with a due date of its own keeps that."""
    if e.get("source") in DEADLINE_SOURCES:
        return float(e["due_at"]) if e.get("due_at") else None
    raw = (e.get("item") or {}).get("item")
    if isinstance(raw, dict) and raw.get("due_date"):
        from .feeds import due_epoch
        return due_epoch(raw["due_date"]) or None
    return None


def carried(e: Dict[str, Any], meta: Optional[Dict[str, Any]], now: float) -> Dict[str, Any]:
    """What an entry carries beyond its row: its deadline, whether that has passed, its priority, its tags and how
    long it has been open. The deadline is its task's, else the one set on the entry, else the entry's own when
    that is a real one (`_own_deadline`)."""
    meta, item = meta or {}, e.get("item") or {}
    deadline = meta.get("due_at") or item.get("due_at") or _own_deadline(e)
    priority = str(meta.get("priority") or item.get("priority") or "normal")
    open_ = e.get("closed_at") is None
    return {"deadline": float(deadline) if deadline else None,
            "overdue": bool(open_ and deadline and float(deadline) < now),
            "priority": priority if priority in PRIORITY_RANK else "normal",
            "tags": list(meta.get("tags") or []),
            "open_days": int(max(0.0, (e.get("closed_at") or now) - float(e.get("created_at") or now)) // 86400)}


def urgency(e: Dict[str, Any], now: float) -> int:
    """Where an entry stands in the list, by rule: 0 overdue, 1 urgent, 2 due within two days, 3 high priority,
    4 everything else, 5 low priority."""
    deadline, rank = e.get("deadline"), PRIORITY_RANK.get(str(e.get("priority")), 2)
    if deadline and deadline < now:
        return 0
    if rank == 0:
        return 1
    if deadline and deadline - now <= SOON_S:
        return 2
    return {1: 3, 3: 5}.get(rank, 4)


def _order(e: Dict[str, Any], now: Optional[float] = None) -> Tuple[int, float, int, float]:
    now = time.time() if now is None else now
    rank = {"waiting": 0, "todo": 1, "doing": 2}.get(str(e.get("state")), 3)
    level = urgency(e, now)
    by_deadline = float(e.get("deadline") or 0) if level in (0, 2) else 0.0   # soonest first, where a deadline ranks it
    return level, by_deadline, rank, -float(e.get("created_at") or 0)


def view(store: Any, workstream: Optional[str], *, closed: bool = False) -> List[Dict[str, Any]]:
    """One workstream's entries as the console and the chat show them: each with its state, its path, where
    it came from and the titles of what it depends on (from the same workstream only)."""
    from . import deps as _waits
    now = time.time()
    rows = entries(store, workstream, closed=closed)
    metas = _task_meta(store, [e.get("task_id") for e in rows])
    rows = [{**e, **carried(e, metas.get(int(e["task_id"])) if e.get("task_id") is not None else None, now)}
            for e in rows]
    if not closed:
        rows.sort(key=lambda e: _order(e, now))
    keys = {k for e in rows for k in e.get("depends") or []}
    dep: Dict[str, Dict[str, Any]] = {}
    if keys:
        for d in _rows(store, "SELECT id, source_key, title, state, closed_at, workstream FROM todos WHERE source_key IN ("
                       + ",".join("?" for _ in keys) + ")", tuple(keys)):
            dep[str(d["source_key"])] = d
    out = []
    for e in rows:
        deps = [dep[k] for k in e.get("depends") or [] if k in dep and dep[k]["workstream"] == e["workstream"]]
        out.append({"id": int(e["id"]), "title": e["title"], "state": e["state"], "path": e["path"],
                    "source": e["source"], "origin": e.get("origin") or {}, "workstream": e["workstream"],
                    "due_at": e.get("due_at"), "created_at": e["created_at"], "updated_at": e["updated_at"],
                    "closed_at": e.get("closed_at"), "closed_by": e.get("closed_by") or "",
                    "task_id": e.get("task_id"), "goal_id": e.get("goal_id"),
                    "deadline": e["deadline"], "overdue": e["overdue"], "priority": e["priority"], "tags": e["tags"],
                    "open_days": e["open_days"],
                    "comment": (e.get("item") or {}).get("comment") or "",
                    "depends_on": [{"id": int(d["id"]), "title": d["title"],
                                    "state": "done" if d["closed_at"] is not None else d["state"]} for d in deps],
                    **_waits.fields(store, f"todo:{int(e['id'])}")})
    return out


def context_for(store: Any, workstream: str) -> str:
    """What a run working on one of this workstream's to-dos may read of the list: this workstream's open
    entries only, never another's."""
    lines = [f"- {e['title']} ({STATE_WORDS.get(e['state'], e['state'])})" for e in view(store, workstream)[:20]]
    return "\n".join(lines)


def listing(store: Any) -> Dict[str, Any]:
    """The console's list of to-do workstreams: his, in the order he set, then the holding list."""
    conf = config()
    return {"available": ensure(store) and enabled(),
            "workstreams": [{"name": s["name"], "stealth": s["stealth"]} for s in conf["streams"]]
            + [{"name": UNSORTED_NAME, "unsorted": True}]}



# -- a deadline and a priority on an entry ---------------------------------------------------------------------

def set_meta(store: Any, todo_id: int, **changes: Any) -> Dict[str, Any]:
    """He sets an entry's priority or deadline (None takes it off). On its task when it has one, so everything that
    reads the task sees it; on the entry itself when it has none. ValueError when a value is not one."""
    from . import task as taskmod
    e = get(store, todo_id)
    if e is None or e.get("closed_at") is not None:
        raise ValueError("that to-do is not open")
    if not changes or any(k not in META_FIELDS for k in changes):
        raise ValueError(f"an entry takes {' and '.join(META_FIELDS)}")
    got = taskmod.clean(changes)
    if e.get("task_id") is not None:
        store.set_task_meta(int(e["task_id"]), **got)       # its listener draws the entry again
    else:
        item = {k: v for k, v in {**(e.get("item") or {}), **got}.items() if v is not None}
        _write(store, "UPDATE todos SET item_json = ?, updated_at = ? WHERE id = ?",
               (json.dumps(item), time.time(), int(e["id"])))
        _publish(store, [], [int(e["id"])], [])
    return next((x for x in view(store, e["workstream"]) if x["id"] == int(e["id"])), {})


def stats(store: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """The list in numbers, one row per workstream and one for all of it: what is open, overdue, due within two
    days and waiting on him, whose the open entries are, the oldest open one in days, and what was opened and closed
    in the last seven days (closed by work, by him, or lapsed). Counted from the log; nothing is stored."""
    now = time.time() if now is None else now
    week = now - 7 * 86400
    open_rows = entries(store, None, limit=5000)
    metas = _task_meta(store, [e.get("task_id") for e in open_rows])
    blank = lambda: {"open": 0, "overdue": 0, "due_soon": 0, "waiting": 0, "yours": 0, "mine": 0, "oldest_days": 0,  # noqa: E731
                     "opened_7d": 0, "closed_7d": 0, "closed_by": {}}
    out: Dict[str, Dict[str, Any]] = {n or UNSORTED_NAME: blank() for n in names() + [UNSORTED]}
    total = blank()
    for e in open_rows:
        c = carried(e, metas.get(int(e["task_id"])) if e.get("task_id") is not None else None, now)
        for row in (out.setdefault(e["workstream"] or UNSORTED_NAME, blank()), total):
            row["open"] += 1
            row["overdue"] += int(c["overdue"])
            row["due_soon"] += int(bool(c["deadline"]) and not c["overdue"] and c["deadline"] - now <= SOON_S)
            row["waiting"] += int(e["state"] == "waiting")
            row["yours" if e["path"] == "owner" else "mine"] += 1
            row["oldest_days"] = max(row["oldest_days"], c["open_days"])
    for r in _rows(store, "SELECT workstream, created_at, closed_at, closed_by FROM todos WHERE created_at > ? OR closed_at > ?",
                   (week, week)):
        for row in (out.setdefault(r["workstream"] or UNSORTED_NAME, blank()), total):
            row["opened_7d"] += int(float(r["created_at"] or 0) > week)
            if r["closed_at"] is not None and float(r["closed_at"]) > week:
                row["closed_7d"] += 1
                by = str(r["closed_by"] or "work")
                row["closed_by"][by] = row["closed_by"].get(by, 0) + 1
    return {"all": total, "workstreams": out}


# -- his list in chat --------------------------------------------------------------------------------------

def _day(ts: float, now: float) -> str:
    """A deadline's day in words: today, tomorrow, the weekday inside a week, else the date."""
    from . import chatreply
    day, today = chatreply._local(ts, "").date(), chatreply._local(now, "").date()
    gap = (day - today).days
    if gap in (0, 1):
        return ("today", "tomorrow")[gap]
    if 1 < gap < 7:
        return day.strftime("%a")
    return f"{day.strftime('%b')} {day.day}" + (f", {day.year}" if day.year != today.year else "")


def marks(e: Dict[str, Any], now: Optional[float] = None) -> str:
    """What an entry's line says of its deadline and priority, or "": " · overdue 2d", " · due Fri", " · urgent"."""
    now = time.time() if now is None else now
    out = ""
    if e.get("overdue"):
        days = int((now - float(e["deadline"])) // 86400)
        out += " · overdue" + (f" {days}d" if days else "")
    elif e.get("deadline"):
        out += f" · due {_day(float(e['deadline']), now)}"
    if e.get("priority") in ("urgent", "high", "low"):
        out += f" · {e['priority']}"
    return out


def chat_list(store: Any, workstream: str, limit: int = 8) -> str:
    """The short answer to "what's on my list for <workstream>": that list itself, nothing of another's."""
    shown = workstream or UNSORTED_NAME
    rows = view(store, workstream)
    if not rows:
        return f"{shown}: nothing open."
    lines = [shown]
    now = time.time()
    for e in rows[:limit]:
        whose = "" if e["state"] == "waiting" else (" · yours" if e["path"] == "owner" else " · mine")
        lines.append(f"• {e['title']} · {STATE_WORDS.get(e['state'], e['state'])}{whose}{marks(e, now)}")
    if len(rows) > limit:
        lines.append(f"+{len(rows) - limit} on the console")
    return "\n".join(lines)


def _words(text: str) -> set:
    stop = {"the", "a", "an", "to", "for", "of", "and", "or", "on", "in", "my", "with", "about", "is", "it", "that",
            "i", "im", "i'm", "with", "this"}
    return {w for w in re.findall(r"[a-z0-9]+", str(text or "").lower()) if w not in stop and len(w) > 1}


def find_open(store: Any, said: str) -> Optional[Dict[str, Any]]:
    """The open entry his words name best (most of his words in its title), or None when none clearly does."""
    want = _words(said)
    if not want:
        return None
    scored = []
    for e in entries(store, None):
        have = _words(e["title"]) | _words((e.get("item") or {}).get("run"))
        shared = len(want & have)
        if shared:
            scored.append((shared / len(want), shared, e))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    if not scored or scored[0][0] < 0.6:
        return None
    top = scored[0]
    if top[1] < 2 and (len(want) > 1 or sum(1 for x in scored if x[1] >= 1) > 1):
        return None                         # one shared word names nothing clearly
    if len(scored) > 1 and scored[1][0] == top[0] and scored[1][1] == top[1]:
        return None                         # two match as well: not clear which
    return top[2]


_LIST = re.compile(r"^(?:what(?:'|’)?s|what is|whats|show(?: me)?|list)\s+(?:on\s+)?(?:my\s+)?(?:to-?do\s+)?list"
                   r"(?:\s+(?:for|in|on)\s+(?P<ws>.+?))?\s*[?.!]*$", re.I)
_LIST2 = re.compile(r"^(?:my\s+)?(?P<ws>.+?)\s+(?:to-?dos?|to-?do list|list)\s*[?.!]*$", re.I)
_ADD = re.compile(r"^add\s+(?P<what>.+?)\s+to\s+(?:my\s+|the\s+)?(?P<ws>.+?)(?:\s+(?:to-?do\s+)?list)?\s*[.!]*$", re.I)
_DONE = re.compile(r"^(?:done with|finished|i(?:'|’)?ve done|i did|check off|tick off|mark done:?|cross off)\s+"
                   r"(?P<what>.+?)\s*[.!]*$|^(?:mark\s+)?(?P<what2>.+?)\s+(?:as\s+)?(?:is\s+)?done\s*[.!]*$", re.I)


_DUE = re.compile(r"^(?P<what>.+?)\s+(?:is\s+|are\s+)?due\s+(?:on\s+|by\s+)?(?P<when>[\w/,\- ]{2,40}?)\s*[.!]*$", re.I)
_NO_DUE = re.compile(r"^(?P<what>.+?)\s+(?:has\s+|have\s+)no\s+(?:due date|deadline)\s*[.!]*$", re.I)
_PRIORITY = re.compile(r"^(?P<what>.+?)\s+(?:is\s+|are\s+)?(?P<p>urgent|not urgent|(?:top|high|normal|low)\s+priority)"
                       r"\s*[.!]*$", re.I)
_PRIORITY_WORDS = {"urgent": "urgent", "top priority": "urgent", "high priority": "high", "normal priority": None,
                   "not urgent": None, "low priority": "low"}
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE = re.compile(rf"^(?:20\d{{2}}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?|"
                   rf"{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+20\d{{2}})?)$", re.I)


def when_day(text: str, now: Optional[float] = None) -> Optional[float]:
    """The end of the day his words name, or None when they are not exactly one day: today, tonight, tomorrow, a
    weekday (the next one, today included), or a date (2027-01-04, 1/4, Jan 4). A date with no year that has already
    passed means next year's."""
    from datetime import datetime, timedelta
    from . import chatreply
    from .store import extract_dates
    now = time.time() if now is None else now
    said = " ".join(str(text or "").lower().split())
    today = chatreply._local(now, "")
    day = None
    if said in ("today", "tonight", "end of day", "eod"):
        day = today.date()
    elif said == "tomorrow":
        day = today.date() + timedelta(days=1)
    else:
        names_ = [w for w in _WEEKDAYS if said in (w, w[:3], w[:4])]
        if names_:
            day = today.date() + timedelta(days=(_WEEKDAYS.index(names_[0]) - today.weekday()) % 7)
        elif _DATE.match(said):
            found = extract_dates(said, now)
            if len(found) == 1:
                day = datetime.strptime(found[0], "%Y-%m-%d").date()
                if day < today.date() and not re.search(r"20\d{2}|/\d{1,2}/", said):
                    day = day.replace(year=day.year + 1)
    if day is None:
        return None
    return today.replace(year=day.year, month=day.month, day=day.day, hour=23, minute=59, second=0,
                         microsecond=0).timestamp()


def parse_chat(text: str) -> Optional[Dict[str, Any]]:
    """His to-do commands, in code: {"do": "list", "ws"} / {"do": "add", "what", "ws"} / {"do": "done", "what"} /
    {"do": "meta", "what", "set"}, or None. A workstream must be one of his (resolve) for list and add; "done" and
    "meta" ("<x> is due Friday", "<x> is urgent", "<x> has no deadline") need an open entry to match, and a due
    day must be exactly one day in his words."""
    t = " ".join(str(text or "").split()).strip()
    if not t or t.startswith("#") or len(t) > 300:
        return None
    m = _LIST.match(t)
    if m:
        name = m.group("ws")
        ws = resolve(name) if name else None
        if name and ws is None:
            return None
        return {"do": "list", "ws": ws}
    m = _LIST2.match(t)
    if m and resolve(m.group("ws")) is not None:
        return {"do": "list", "ws": resolve(m.group("ws"))}
    m = _ADD.match(t)
    if m and resolve(m.group("ws")) is not None:
        return {"do": "add", "what": m.group("what").strip(" \"'“”"), "ws": resolve(m.group("ws"))}
    if not t.endswith("?") and not _QUESTION.match(t):
        m = _NO_DUE.match(t)
        if m:
            return {"do": "meta", "what": m.group("what").strip(" \"'“”"), "set": {"due_at": None}}
        m = _DUE.match(t)
        at = when_day(m.group("when")) if m else None
        if at is not None:
            return {"do": "meta", "what": m.group("what").strip(" \"'“”"), "set": {"due_at": at}}
        m = _PRIORITY.match(t)
        if m:
            word = " ".join(m.group("p").lower().split())
            return {"do": "meta", "what": m.group("what").strip(" \"'“”"), "set": {"priority": _PRIORITY_WORDS[word]}}
    m = _DONE.match(t)
    if m and not t.endswith("?") and not _QUESTION.match(t):
        return {"do": "done", "what": (m.group("what") or m.group("what2") or "").strip(" \"'“”")}
    return None


async def handle_chat(manager: Any, session: Any, text: str) -> bool:
    """His own chat: "what's on my list for <workstream>", "add <x> to <workstream>", "done with <x>". The answer
    is the list, short. In a group the commands answer nothing of the list and never name a workstream (one may be
    stealth): the group refusal, the same as for his setup. True when consumed."""
    if not enabled():
        return False
    cmd = parse_chat(text)
    if cmd is None:
        return False
    store = manager.store
    if cmd["do"] in ("done", "meta") and find_open(store, cmd["what"]) is None:
        return False                        # not one of his to-dos: an ordinary message
    try:
        in_group = bool(session.in_group())
    except Exception:  # noqa: BLE001
        in_group = True
    if in_group:
        from .chatreply import GROUP_REFUSAL
        await session.send_to_sender(GROUP_REFUSAL, role="answer", extra_meta={"_prepared_exact": True})
        return True
    if cmd["do"] == "list":
        from . import outside
        await outside.fresh(manager)        # what he did himself since: his mailboxes, asked now
        try:                                # the list as it stands this moment, not as it stood at the last look
            await asyncio.to_thread(sync, store)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[todos] fresh look before the list failed: %s", exc)
        if cmd["ws"] is None:
            text_out = "\n\n".join(chat_list(store, n, limit=3) for n in names() + [UNSORTED])
        else:
            text_out = chat_list(store, cmd["ws"])
    elif cmd["do"] == "add":
        surface = str(getattr(session, "mode", "") or "chat").title()
        e = await add_line(manager, cmd["what"], cmd["ws"] or UNSORTED_NAME, by=surface)
        where = e["workstream"] or UNSORTED_NAME
        text_out = f"Added to {where}: {e['title']}" + (" · on it" if e["state"] == "doing" else " · yours")
    elif cmd["do"] == "meta":
        e = find_open(store, cmd["what"])
        shown = set_meta(store, int(e["id"]), **cmd["set"])
        said = marks(shown).replace(" · ", "", 1) or ("no deadline" if "due_at" in cmd["set"] else "normal priority")
        text_out = f"{e['title']} · {said}"
    else:
        e = find_open(store, cmd["what"])
        check_off(store, int(e["id"]))
        rest = view(store, e["workstream"])
        text_out = f"Checked off: {e['title']}" + (f"\n\n{chat_list(store, e['workstream'], limit=5)}" if rest else "")
    await session.send_to_sender(text_out, role="answer", extra_meta={"_prepared_exact": True})
    return True


# -- the read-only dry run -----------------------------------------------------------------------------------

def dry_run(store: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """What the log would hold from the live sources right now, without writing anything (not even the table):
    per workstream, the open entries and how many are the assistant's, forwarded to him, and waiting on him."""
    units = [u for u in plan(store, now) if u["state"] != "done"]
    out: Dict[str, Dict[str, int]] = {}
    for name in names() + [UNSORTED_NAME]:
        out[name] = {"open": 0, "by the assistant": 0, "forwarded": 0, "waiting on him": 0}
    for u in units:
        c = out.setdefault(u["workstream"] or UNSORTED_NAME,
                           {"open": 0, "by the assistant": 0, "forwarded": 0, "waiting on him": 0})
        c["open"] += 1
        c["by the assistant" if u["path"] == "bot" else "forwarded"] += 1
        if u["state"] == "waiting":
            c["waiting on him"] += 1
    return {"workstreams": out, "sources": {s: sum(1 for u in units if u["source"] == s) for s in SOURCES}}


def main(argv: Optional[List[str]] = None) -> int:
    """python -m inkbox_claude.gate.todos dry   (read only: prints counts, never writes)"""
    import argparse
    p = argparse.ArgumentParser(prog="todos")
    p.add_argument("command", choices=["dry"])
    p.parse_args(argv)
    from .store import Store
    path = os.getenv("GATE_DB_PATH")
    if not path:
        from ..config import read_config
        path = read_config().gate_db_path
    print(json.dumps(dry_run(Store(path)), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
