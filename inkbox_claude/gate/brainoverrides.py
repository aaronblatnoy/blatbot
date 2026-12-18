"""The owner's own access overrides on long-term memory, kept by the gateway, every change audited and undoable.

The owner (2026-12-14): "i'd like to have a lot of visibility / control over permissions for the brain." The
graph itself is never touched: an override is a row here, read by the memory rule on every recall, and taking
it away (or undoing the change that made it) puts the default rule back.

  Every override only narrows (the owner, 2026-12-14: "Only narrow"): it can hide a fact or an episode from
  people who could already read it, never add a reader the default rule (its sources) does not allow. A reader
  must pass the default rule AND the override's audience:
    owner      nobody but the owner;
    team       people holding that team's role (`memory:team:<team>`);
    readers    the named people (their direct chats, and themselves by their person on record: their own
               correspondence reaches them wherever they read) and the named chats (a group's own turn).

  On a fact (a graph edge, by uuid) the audience applies to that fact; on an episode (a graph episode, by name:
  msg-<id>, tgacct-..., gmail-..., wa-...) to every fact learned from it, and to the episode itself. An override
  written before this rule that named someone outside the default readers reads as the intersection: that
  person reads nothing more. The console refuses to name such a reader (console/brainperm.py).

  forgotten (fact or episode): the owner's own "forget". The fact, or every fact learned from the episode, is
  left out of every recall, the owner's included, and the episode out of every non-owner read. Nothing in the
  graph changes, so it is restored by undoing it.

Every change (an override set or cleared, a forget, a role's or a person's memory grants) is an audit row with
what was there before and what is there after; undo writes "before" back and records that too.

Storage: a SQLite file of its own in the state folder (brain-access.db), whatever database the gate uses.
The read side caches the overrides and reloads them when the file changes. Any error reading them is raised
to the memory rule, which gives a non-owner nothing (fails closed); the owner's recall goes on without them.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

MODES = ("owner", "team", "readers")
FORGOTTEN = "forgotten"
KINDS = ("fact", "episode")
FILE_NAME = "brain-access.db"

_lock = threading.RLock()
_cache: Dict[str, Any] = {"key": None, "rows": {}, "gen": 0}
_person_chats: Optional[Callable[[str], Iterable[str]]] = None


def path() -> Path:
    from ..config import state_dir
    return Path(os.getenv("BRAIN_ACCESS_DB") or (state_dir() / FILE_NAME))


def set_person_chats_lookup(fn: Optional[Callable[[str], Iterable[str]]]) -> None:
    """How a named person's direct chats are found (the store registers memory_chats_for_person)."""
    global _person_chats
    _person_chats = fn


def _connect() -> sqlite3.Connection:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(p), timeout=5)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS overrides (
          target TEXT PRIMARY KEY, kind TEXT NOT NULL, ref TEXT NOT NULL, mode TEXT NOT NULL,
          team TEXT NOT NULL DEFAULT '', people TEXT NOT NULL DEFAULT '[]', chats TEXT NOT NULL DEFAULT '[]',
          at REAL NOT NULL, by TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS audit (
          id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, by TEXT NOT NULL DEFAULT '',
          action TEXT NOT NULL, target TEXT NOT NULL, before TEXT NOT NULL DEFAULT 'null',
          after TEXT NOT NULL DEFAULT 'null', undoes INTEGER, undone_by INTEGER);
    """)
    return db


def target(kind: str, ref: str) -> str:
    """An override's key. A message's episode is keyed by its row (msg-<id>) whichever form its name has, so an
    override set on the episode also covers the facts learned from it (gate/brainaccess.episode_key)."""
    if kind == "episode":
        from .brainaccess import episode_key
        ref = episode_key(ref)
    return f"{kind}:{ref}"


def _row(r: sqlite3.Row) -> Dict[str, Any]:
    return {"kind": r["kind"], "ref": r["ref"], "mode": r["mode"], "team": r["team"] or "",
            "people": json.loads(r["people"] or "[]"), "chats": json.loads(r["chats"] or "[]"), "at": r["at"]}


# ---- the read side ------------------------------------------------------------------------------------------------
def _stamp() -> Tuple[int, int, int]:
    """(modified ns, size, inode) of the file; size -1 when there is none."""
    try:
        st = path().stat()
        return st.st_mtime_ns, st.st_size, st.st_ino
    except FileNotFoundError:
        return 0, -1, 0


def all_overrides() -> Dict[str, Dict[str, Any]]:
    """target -> override. Raises when the file is there but cannot be read. A read that overlapped a write
    in this process is used once but not kept (the generation moved), so a stale copy is never cached."""
    with _lock:
        gen = _cache["gen"]
    key = (str(path()), _stamp())
    with _lock:
        if _cache["key"] == key:
            return _cache["rows"]
    if key[1][1] < 0:
        rows: Dict[str, Dict[str, Any]] = {}
    else:
        db = _connect()
        try:
            rows = {r["target"]: _row(r) for r in db.execute("SELECT * FROM overrides")}
        finally:
            db.close()
    with _lock:
        if _cache["gen"] == gen:
            _cache.update(key=key, rows=rows)
    return rows


def clear_cache() -> None:
    with _lock:
        _cache["key"] = None
        _cache["gen"] += 1


def get(kind: str, ref: str) -> Optional[Dict[str, Any]]:
    return all_overrides().get(target(kind, ref))


def audience(o: Dict[str, Any]) -> set:
    """The memory keys (graphmem.group_for, brainaccess.key) an override admits. Raises when a named person's
    chats cannot be looked up."""
    from . import brainaccess, graphmem
    if o["mode"] == "team":
        return {brainaccess.key(o["team"])} if brainaccess.known(o["team"]) else set()
    if o["mode"] != "readers":
        return set()
    keys = {graphmem.group_for(c) for c in o.get("chats") or [] if c}
    if o.get("people"):
        if _person_chats is None:
            raise RuntimeError("no person-to-chats lookup registered")
        for pid in o["people"]:
            keys |= {graphmem.group_for(c) for c in _person_chats(str(pid)) or []}
            keys.add(brainaccess.person_key(pid))     # the person themself, wherever they read from
    return keys


def admits(o: Dict[str, Any], allowed: set) -> bool:
    """Whether an override's audience takes in a reader with these memory groups (never for owner/forgotten)."""
    return o["mode"] in ("team", "readers") and bool(audience(o) & set(allowed))


def is_forgotten(fact: Dict[str, Any], rows: Optional[Dict[str, Dict[str, Any]]] = None) -> bool:
    rows = all_overrides() if rows is None else rows
    if (rows.get(target("fact", str(fact.get("uuid") or ""))) or {}).get("mode") == FORGOTTEN:
        return True
    return any((rows.get(target("episode", str(n))) or {}).get("mode") == FORGOTTEN for n in fact.get("episodes") or [])


def decide(fact: Dict[str, Any], allowed: set, default: bool, rows: Optional[Dict[str, Dict[str, Any]]] = None) -> bool:
    """A non-owner reader's answer for one fact, given the default rule's (readable_by): the default AND every
    override on the fact and on its episodes. Raises on a lookup error (the caller fails closed)."""
    rows = all_overrides() if rows is None else rows
    if not rows:
        return default
    if is_forgotten(fact, rows):
        return False
    if not default:
        return False                # an override only narrows: nobody the default rule refuses is let in
    own = rows.get(target("fact", str(fact.get("uuid") or "")))
    if own is not None and not admits(own, allowed):
        return False
    for n in fact.get("episodes") or []:
        o = rows.get(target("episode", str(n)))
        if o is not None and not admits(o, allowed):
            return False
    return True


def episode_decide(name: str, allowed: set, default: bool) -> bool:
    """A non-owner reader's answer for one whole episode: the default rule and the episode's own override."""
    if not default:
        return False
    o = all_overrides().get(target("episode", str(name)))
    return o is None or admits(o, allowed)


# ---- the write side (the owner's console only) -------------------------------------------------------------------
def _audit(db: sqlite3.Connection, action: str, tgt: str, before: Any, after: Any, by: str,
           undoes: Optional[int] = None) -> int:
    cur = db.execute("INSERT INTO audit(at, by, action, target, before, after, undoes) VALUES(?,?,?,?,?,?,?)",
                     (time.time(), by, action, tgt, json.dumps(before), json.dumps(after), undoes))
    return int(cur.lastrowid)


def _current(db: sqlite3.Connection, tgt: str) -> Optional[Dict[str, Any]]:
    r = db.execute("SELECT * FROM overrides WHERE target=?", (tgt,)).fetchone()
    return _row(r) if r else None


def _put(db: sqlite3.Connection, tgt: str, value: Optional[Dict[str, Any]], by: str) -> None:
    if value is None:
        db.execute("DELETE FROM overrides WHERE target=?", (tgt,))
        return
    db.execute("INSERT OR REPLACE INTO overrides(target, kind, ref, mode, team, people, chats, at, by) "
               "VALUES(?,?,?,?,?,?,?,?,?)",
               (tgt, value["kind"], value["ref"], value["mode"], value.get("team") or "",
                json.dumps(list(value.get("people") or [])), json.dumps(list(value.get("chats") or [])), time.time(), by))


def _check(kind: str, ref: str, mode: Optional[str], team: str, people: List[str], chats: List[str]) -> None:
    from . import brainaccess
    if kind not in KINDS or not ref or len(ref) > 300:
        raise ValueError("unknown fact or episode")
    if mode is None:
        return
    if mode not in MODES + (FORGOTTEN,):
        raise ValueError("unknown access")
    if mode == "team" and not brainaccess.known(team):
        raise ValueError("unknown team")
    if mode == "readers" and not (people or chats):
        raise ValueError("name at least one person or chat")


def set_override(kind: str, ref: str, mode: Optional[str], *, team: str = "", people: Iterable[str] = (),
                 chats: Iterable[str] = (), by: str = "console") -> Dict[str, Any]:
    """Set (mode given) or clear (mode None) one override. Returns {"audit": id, "before", "after"}."""
    people = [str(p) for p in people if str(p).strip()]
    chats = [str(c) for c in chats if str(c).strip()]
    from . import brainaccess
    team = brainaccess.norm(team)
    _check(kind, ref, mode, team, people, chats)
    tgt = target(kind, ref)
    after = None if mode is None else {"kind": kind, "ref": ref, "mode": mode, "team": team if mode == "team" else "",
                                       "people": people if mode == "readers" else [],
                                       "chats": chats if mode == "readers" else []}
    with _lock:
        db = _connect()
        try:
            with db:
                before = _current(db, tgt)
                if before is not None:
                    before = {k: before[k] for k in ("kind", "ref", "mode", "team", "people", "chats")}
                _put(db, tgt, after, by)
                action = "forget" if mode == FORGOTTEN else "clear" if mode is None else "override"
                aid = _audit(db, action, tgt, before, after, by)
        finally:
            db.close()
        clear_cache()
    return {"audit": aid, "before": before, "after": after}


def record_grants(kind: str, ref: str, before: Any, after: Any, by: str = "console") -> int:
    """Audit a change to a role's or a person's memory grants (made by the caller through the store)."""
    with _lock:
        db = _connect()
        try:
            with db:
                return _audit(db, f"grants:{kind}", target(kind, ref), before, after, by)
        finally:
            db.close()


def record_binding(role: str, before: Any, after: Any, by: str = "console") -> int:
    """Audit a change to the group chats bound to a role (gate/chatroles.py; made by the caller through the store):
    before/after are {"chats": [Telegram chat ids]}."""
    with _lock:
        db = _connect()
        try:
            with db:
                return _audit(db, "binding:role", target("role", role), before, after, by)
        finally:
            db.close()


def history(limit: int = 100, target_filter: str = "") -> List[Dict[str, Any]]:
    """The newest audit rows first."""
    if _stamp()[1] < 0:
        return []
    db = _connect()
    try:
        if target_filter:
            rows = db.execute("SELECT * FROM audit WHERE target=? ORDER BY id DESC LIMIT ?", (target_filter, int(limit)))
        else:
            rows = db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (int(limit),))
        return [{"id": r["id"], "at": r["at"], "by": r["by"], "action": r["action"], "target": r["target"],
                 "before": json.loads(r["before"]), "after": json.loads(r["after"]),
                 "undoes": r["undoes"], "undone_by": r["undone_by"]} for r in rows]
    finally:
        db.close()


def latest(tgt: str) -> Optional[int]:
    """The change to one override that undo would put back now: the newest one not undone, when the override is
    still what it left. None otherwise (and for grants changes)."""
    if _stamp()[1] < 0:
        return None
    db = _connect()
    try:
        now = _current(db, tgt)
        now = None if now is None else {k: now[k] for k in ("kind", "ref", "mode", "team", "people", "chats")}
        for r in db.execute("SELECT id, after FROM audit WHERE target=? AND action NOT IN ('undo') "
                            "AND action NOT LIKE 'grants:%' AND undone_by IS NULL ORDER BY id DESC", (tgt,)):
            return int(r["id"]) if json.loads(r["after"]) == now else None
        return None
    finally:
        db.close()


def entry(audit_id: int) -> Optional[Dict[str, Any]]:
    db = _connect()
    try:
        r = db.execute("SELECT * FROM audit WHERE id=?", (int(audit_id),)).fetchone()
        if not r:
            return None
        return {"id": r["id"], "action": r["action"], "target": r["target"], "before": json.loads(r["before"]),
                "after": json.loads(r["after"]), "undone_by": r["undone_by"]}
    finally:
        db.close()


def undo_override(audit_id: int, by: str = "console") -> Dict[str, Any]:
    """Put back what an override, clear or forget replaced. Refused when the target changed again since, or the
    change was already undone (undo the later change first)."""
    with _lock:
        db = _connect()
        try:
            with db:
                r = db.execute("SELECT * FROM audit WHERE id=?", (int(audit_id),)).fetchone()
                if (not r or r["action"] in ("undo",) or r["action"].startswith("grants:")
                        or not str(r["target"]).startswith(("fact:", "episode:"))):
                    raise ValueError("no such change")
                if r["undone_by"]:
                    raise ValueError("already undone")
                before = json.loads(r["before"])
                now = _current(db, r["target"])
                now = None if now is None else {k: now[k] for k in ("kind", "ref", "mode", "team", "people", "chats")}
                # Only what this change left may be put back: anything set since (by a later change, or by
                # undoing one) must be undone first.
                if now != json.loads(r["after"]):
                    raise ValueError("changed again since; undo the later change first")
                _put(db, r["target"], before, by)
                aid = _audit(db, "undo", r["target"], now, before, by, undoes=int(audit_id))
                db.execute("UPDATE audit SET undone_by=? WHERE id=?", (aid, int(audit_id)))
        finally:
            db.close()
        clear_cache()
    return {"audit": aid, "before": now, "after": before}


def mark_undone(audit_id: int, by: str, before: Any, after: Any, tgt: str) -> int:
    """Record the undo of a grants change (the caller wrote the grants back through the store)."""
    with _lock:
        db = _connect()
        try:
            with db:
                aid = _audit(db, "undo", tgt, before, after, by, undoes=int(audit_id))
                db.execute("UPDATE audit SET undone_by=? WHERE id=?", (aid, int(audit_id)))
                return aid
        finally:
            db.close()
