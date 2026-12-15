"""Wind a copy of the store back to the moment a message arrived.

The copy is a later snapshot. Rows made at or after the moment are removed; rows made before it and
changed after it are put back as well as the record allows, and every such guess is returned as a note
(the "fidelity" of the replay), so a result never silently rests on a state the store did not have.

What is put back, and from what:

* requests changed after the moment: their state is read from their own task events around it (a done,
  failed, expired or rejected event before it: that state; a question to him before it: pending, with the
  question restored when the row has lost it; next an expiry or his decision: pending; next anything the
  run did itself: running). Their scopes are put back
  to the last list the record wrote down when access was granted after the moment.
* proof reviews (settings PROOF_TICK:<id>): taps, reviews and comments from the moment on are dropped and
  the status follows what is left; a proof sent later is removed.
* follow-ups fired later are waiting again; an outbox row created before but sent after is removed (it
  had not gone out); a thread caught mid-turn is idle; a "not wanted" cleared later is not cleared.

Works on Postgres (the replay) and SQLite (the unit tests) through one small adapter, so it runs before
any gate code is imported and does not depend on the version of the code being replayed.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

# Tables whose rows carry their creation time in a column not called created_at.
TIME_COLUMNS = {
    "feed_items": "first_seen", "dreams": "started_at", "goal_passes": "started_at",
    "suggestion_passes": "started_at", "schedule_runs": "started_at", "meeting_notes": "first_seen",
    "person_links": "linked_at", "suggestion_items": "considered_at", "feed_snapshots": "taken_at",
}
# Tables never cut by time: their rows are rebuilt or are not events.
NOT_BY_TIME = {"task_fts", "settings", "threads", "sessions", "roles", "trust", "contact_kinds", "people",
               "synced_people", "mail_ids", "thread_links", "feed_state", "inkbox_sync_state",
               "meeting_notes_state", "school_items", "workstreams"}
TERMINAL = {"done": "done", "failed": "failed", "expired": "expired", "rejected": "rejected",
            "declined_or_cancelled": "cancelled"}
WAITING_PREFIXES = ("Asked ", "Waiting on ")
GRANT_PREFIXES = ("Granted access",)
_SCOPES_RE = re.compile(r"\[scopes: ([^\]]*)\]\s*$")
PROOF_KEY = "PROOF_TICK:"


class Db:
    """One connection, '?' placeholders, rows as dicts. kind is "pg" or "sqlite"."""

    def __init__(self, conn: Any, kind: str):
        self.conn, self.kind = conn, kind

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.kind == "pg" else sql

    def q(self, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        cur = self.conn.execute(self._sql(sql), tuple(args))
        cols = [d[0] for d in cur.description or []]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def x(self, sql: str, args: Sequence[Any] = ()) -> int:
        cur = self.conn.execute(self._sql(sql), tuple(args))
        return int(getattr(cur, "rowcount", 0) or 0)

    def tables(self) -> List[str]:
        if self.kind == "pg":
            rows = self.q("SELECT table_name AS t FROM information_schema.tables "
                          "WHERE table_schema = current_schema() AND table_type='BASE TABLE'")
        else:
            rows = self.q("SELECT name AS t FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                          "AND sql NOT LIKE 'CREATE VIRTUAL%'")
        return sorted(r["t"] for r in rows)

    def columns(self, table: str) -> List[str]:
        if self.kind == "pg":
            return [r["c"] for r in self.q("SELECT column_name AS c FROM information_schema.columns "
                                           "WHERE table_schema = current_schema() AND table_name=?", (table,))]
        return [r["name"] for r in self.q(f"PRAGMA table_info({table})")]

    def types(self, table: str) -> Dict[str, str]:
        """Column name -> its declared type, lower case."""
        if self.kind == "pg":
            return {r["c"]: str(r["t"]).lower() for r in self.q(
                "SELECT column_name AS c, data_type AS t FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name=?", (table,))}
        return {r["name"]: str(r["type"] or "").lower() for r in self.q(f"PRAGMA table_info({table})")}

    def at_or_after(self, table: str, col: str) -> Optional[str]:
        """A condition "this column is at or after ?" for an epoch-seconds parameter, or None when the
        column holds no time this can compare (text)."""
        kind = self.types(table).get(col, "")
        if kind.startswith("timestamp") or kind == "date":
            return f"{col} >= to_timestamp(?)" if self.kind == "pg" else f"{col} >= ?"
        if self.kind == "pg" and kind and not any(k in kind for k in ("double", "real", "numeric", "int")):
            return None
        return f"{col} >= ?"

    def commit(self) -> None:
        self.conn.commit()


def _scopes_from(text: str) -> Optional[List[str]]:
    m = _SCOPES_RE.search(str(text or ""))
    if not m:
        return None
    return [s.strip() for s in m.group(1).split(",") if s.strip()]


def _when(ts: Any) -> str:
    import time as _t
    try:
        return _t.strftime("%m-%d %H:%M:%S", _t.localtime(float(ts)))
    except (TypeError, ValueError):
        return "?"


_ASK_NAME: Dict[int, str] = {}


def _ask_tool_name(db: Db) -> str:
    """The name the run's ask tool goes by, from any held ask on record (the default when there is none)."""
    key = id(db)
    if key not in _ASK_NAME:
        name = "mcp__host__ask"
        for row in db.q("SELECT status_json FROM requests WHERE status_json LIKE ? ORDER BY id DESC LIMIT 200",
                        ('%"deferred"%',)):
            try:
                d = (json.loads(row["status_json"] or "{}") or {}).get("deferred") or {}
            except ValueError:
                continue
            if d.get("kind") == "ask" and str(d.get("name") or "").startswith("mcp__"):
                name = str(d["name"])
                break
        _ASK_NAME[key] = name
    return _ASK_NAME[key]


def _request_at(db: Db, row: Dict[str, Any], at: float, notes: List[str]) -> Optional[str]:
    """Put one request changed after `at` back as it was at `at`. Returns the state it was given."""
    rid = int(row["id"])
    events = db.q("SELECT kind, text, created_at FROM task_events WHERE request_id=? ORDER BY created_at, id", (rid,))
    before = [e for e in events if float(e["created_at"]) < at]
    after = [e for e in events if float(e["created_at"]) >= at]
    try:
        status = json.loads(row.get("status_json") or "{}") or {}
    except ValueError:
        status = {}
    state = str(row["state"])
    question = ""
    last = before[-1] if before else None
    nxt = after[0] if after else None
    waiting_before = (last is not None and str(last["kind"]) == "request"
                      and str(last["text"]).startswith(WAITING_PREFIXES))
    if last is not None and str(last["kind"]) in TERMINAL:
        new_state = TERMINAL[str(last["kind"])]
    elif waiting_before:
        new_state = "pending"
        text = str(last["text"])
        if text.startswith("Asked ") and ":" in text:
            question = text.split(":", 1)[1].strip()
    elif nxt is not None and str(nxt["kind"]) in ("expired", "approved", "confirmed", "rejected"):
        # What came next was its expiry or his decision: it was waiting on him.
        new_state = "pending"
    elif nxt is not None or (last is not None and str(last["kind"]) != "request"):
        # What came next was the run's own (a question it asked, a result, a failure): it was running.
        new_state = "running"
    elif last is None:
        # Made before the moment, with nothing recorded yet: it was waiting on him or about to run.
        new_state = "pending" if state == "pending" else "approved"
    else:
        new_state = "running"
    changed = []
    if new_state != state:
        changed.append(f"{state} -> {new_state}")
    if new_state == "pending" and question:
        deferred = status.get("deferred") or {}
        ask = status.get("ask") or {}
        if deferred.get("kind") != "ask" or not (ask.get("question") or (deferred.get("input") or {}).get("question")):
            # The held question as a run leaves it (the ask tool's call, its id and the session to resume),
            # rebuilt from the question the record wrote down; the tool's name is read from any other held ask.
            status["deferred"] = {"name": _ask_tool_name(db), "id": f"replay-ask-{rid}",
                                  "session_id": str(status.get("session_id") or ""), **deferred, "kind": "ask",
                                  "input": {"kind": "input", **(deferred.get("input") or {}), "question": question}}
            status["ask"] = {"kind": "input", **ask, "question": question}
            changed.append("its question put back")
    if new_state in ("running", "approved", "pending"):
        for key in ("final_status", "result_line", "finished_at", "outcome", "work_result"):
            if key in status:
                status.pop(key, None)
    scopes = None
    if any(str(e["kind"]) == "approved" and str(e["text"]).startswith(GRANT_PREFIXES) for e in after):
        recorded = [s for s in (_scopes_from(e["text"]) for e in before if str(e["kind"]) == "request") if s]
        if recorded:
            scopes = recorded[-1]
            changed.append("scopes put back to the list recorded before the moment")
    if not changed:
        return new_state
    touched_at = float(before[-1]["created_at"]) if before else float(row["created_at"])
    if scopes is not None:
        db.x("UPDATE requests SET state=?, status_json=?, scopes_json=?, updated_at=? WHERE id=?",
             (new_state, json.dumps(status), json.dumps(scopes), touched_at, rid))
    else:
        db.x("UPDATE requests SET state=?, status_json=?, updated_at=? WHERE id=?",
             (new_state, json.dumps(status), touched_at, rid))
    notes.append(f"request #{rid} changed after the message ({_when(row['updated_at'])}): " + "; ".join(changed)
                 + (f"; its question: {question[:120]!r}" if question else ""))
    return new_state


def _proof_at(item: Dict[str, Any], at: float) -> Optional[Dict[str, Any]]:
    """A proof review item as it was at `at`, or None when it was sent later."""
    if float(item.get("at") or 0) >= at:
        return None
    out = dict(item)
    for key in ("history", "reviews", "comments"):
        if isinstance(out.get(key), list):
            out[key] = [x for x in out[key] if not isinstance(x, dict) or float(x.get("at") or 0) < at]
    for key in list(out):
        if key.endswith("_at") and key != "at" and isinstance(out[key], (int, float)) and float(out[key]) >= at:
            out.pop(key)
    decisive = [h.get("what") for h in out.get("history") or [] if isinstance(h, dict)
                and h.get("what") in ("approve", "disapprove", "tick", "ticked")]
    out["status"] = {"approve": "approved", "disapprove": "disapproved", "tick": "ticked",
                     "ticked": "ticked"}.get(decisive[-1], "open") if decisive else "open"
    return out


def rewind(db: Db, at: float, keep_events: Iterable[int] = ()) -> Dict[str, Any]:
    """Wind the store back to `at` (epoch seconds). The case's own inbox events stay, as just arrived.
    Returns {"deleted": {table: n}, "notes": [...], "reindex": [task ids], "running": [request ids]}."""
    keep = [int(e) for e in keep_events]
    notes: List[str] = []
    deleted: Dict[str, int] = {}
    tables = set(db.tables())
    cols = {t: set(db.columns(t)) for t in tables}
    reindex: set = set()

    # Requests made before the moment and changed after it: read before the later events go.
    if "requests" in tables:
        for row in db.q("SELECT * FROM requests WHERE created_at < ? AND updated_at >= ? ORDER BY id", (at, at)):
            _request_at(db, row, at, notes)
    # Tasks whose ledger moved after the moment get their search row rebuilt from what is left.
    if "task_events" in tables:
        reindex |= {int(r["task_id"]) for r in db.q("SELECT DISTINCT task_id FROM task_events WHERE created_at >= ?", (at,))}
    if "tasks" in tables:
        later = db.q("SELECT id FROM tasks WHERE created_at < ? AND updated_at >= ?", (at, at))
        reindex |= {int(r["id"]) for r in later}
        if later:
            notes.append(f"{len(later)} task(s) changed after the message keep their current title and summary")
    if "outbox" in tables:
        n = db.x("DELETE FROM outbox WHERE created_at < ? AND sent_at IS NOT NULL AND sent_at >= ?", (at, at))
        if n:
            notes.append(f"{n} outbox row(s) queued before the message but sent after it were removed")

    # Everything made from the moment on goes.
    for t in sorted(tables - NOT_BY_TIME):
        col = TIME_COLUMNS.get(t) or ("created_at" if "created_at" in cols[t] else None)
        if not col or col not in cols[t]:
            continue
        cond = db.at_or_after(t, col)
        if cond is None:
            continue
        if t == "inbox_events" and keep:
            marks = ",".join("?" * len(keep))
            n = db.x(f"DELETE FROM inbox_events WHERE {cond} AND id NOT IN ({marks})", (at, *keep))
        else:
            n = db.x(f"DELETE FROM {t} WHERE {cond}", (at,))
        if n:
            deleted[t] = n
    if keep and "inbox_events" in tables:
        marks = ",".join("?" * len(keep))
        db.x(f"UPDATE inbox_events SET status='started', started_at=?, finished_at=NULL, error=NULL "
             f"WHERE id IN ({marks})", (at, *keep))

    # Rows left pointing at rows that are gone.
    orphan = [("task_events", "task_id", "tasks", "id"), ("task_participants", "task_id", "tasks", "id"),
              ("task_fts", "task_id", "tasks", "id"), ("run_messages", "request_id", "requests", "id"),
              ("run_messages", "message_id", "messages", "id"), ("prepared_actions", "request_id", "requests", "id")]
    for child, ccol, parent, pcol in orphan:
        if child in tables and parent in tables and ccol in cols[child]:
            n = db.x(f"DELETE FROM {child} WHERE {ccol} IS NOT NULL AND {ccol} NOT IN (SELECT {pcol} FROM {parent})")
            if n:
                deleted[child] = deleted.get(child, 0) + n

    # Later changes to rows that stay.
    if "followups" in tables and "fired_at" in cols["followups"]:
        n = db.x("UPDATE followups SET status='pending', fired_at=NULL WHERE fired_at IS NOT NULL AND fired_at >= ?", (at,))
        if n:
            notes.append(f"{n} follow-up(s) fired after the message are waiting again")
    if "threads" in tables:
        db.x("UPDATE threads SET state='idle' WHERE state='routing'")
    if "not_wanted" in tables and "cleared_at" in cols["not_wanted"]:
        db.x("UPDATE not_wanted SET cleared_at=NULL, cleared_by='' WHERE cleared_at IS NOT NULL AND cleared_at >= ?", (at,))
    if "settings" in tables:
        other = []
        for row in db.q("SELECT name, value FROM settings WHERE updated_at >= ?", (at,)):
            name = str(row["name"])
            if not name.startswith(PROOF_KEY):
                other.append(name)
                continue
            try:
                item = json.loads(row["value"] or "{}")
            except ValueError:
                continue
            was = _proof_at(item, at)
            if was is None:
                db.x("DELETE FROM settings WHERE name=?", (name,))
            elif was != item:
                db.x("UPDATE settings SET value=? WHERE name=?", (json.dumps(was), name))
                notes.append(f"proof {name[len(PROOF_KEY):]} ({str(item.get('caption') or '')[:60]!r}): "
                             f"taps and reviews after the message removed; status {item.get('status')} -> {was['status']}")
        if other:
            notes.append(f"settings changed after the message keep their current value: {', '.join(sorted(other))}")
    if "suggestions" in tables and "decided_at" in cols["suggestions"]:
        n = len(db.q("SELECT id FROM suggestions WHERE created_at < ? AND decided_at >= ?", (at, at)))
        if n:
            notes.append(f"{n} suggestion(s) decided after the message keep their decision")

    running = [int(r["id"]) for r in db.q("SELECT id FROM requests WHERE state IN ('approved','running')")] \
        if "requests" in tables else []
    if "tasks" in tables:
        reindex = {t for t in reindex if db.q("SELECT id FROM tasks WHERE id=?", (t,))}
    db.commit()
    return {"deleted": deleted, "notes": notes, "reindex": sorted(reindex), "running": running}
