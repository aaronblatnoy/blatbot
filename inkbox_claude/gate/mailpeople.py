"""Who was on each ledger email: the addresses on its From, To, Cc and Bcc, kept beside the graph.

The owner (2026-12-15): everybody reads their own correspondence with him or with a team mailbox. A mail
episode (gmail-<account key>-<message id>, mailledger.py) is one message, so a person on that message's
From/To/Cc/Bcc reads it (gate/brainaccess.py), and only that message: a later one in the same thread that
went to someone else stays hidden from them.

The addresses are recorded when the message is written (mailledger.sweep, source "ingest"), lower case,
one row per episode. Episodes written before this existed are filled from their own stored words
(backfill(): the From/To/Cc lines every mail episode starts with, source "stored"; Bcc was never stored,
so those rows have none). The graph is only read here, never written.

An episode with no row has unknown participants and gives nobody anything (fails closed); so does any
error reading this file. Reads are cached and reloaded when the file changes, because every recall asks.

Storage: a SQLite file of its own in the state folder (mail-participants.db).
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from email.utils import getaddresses
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

FILE_NAME = "mail-participants.db"
BACKFILL_PAGE = 200
_NAME = re.compile(r"gmail-[0-9a-f]{16}-.+")
_ADDRESS = re.compile(r"[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[^@\s<>\"',;]+")
_ANGLED = re.compile(r"<\s*([^<>\s@]+@[^<>\s@]+)\s*>")
_PARTS = re.compile(r",(?![^<>]*>)")
_HEAD_FIELD = re.compile(r"^(From|To|Cc):[ \t]*(.*)$", re.I)     # Bcc is never in an episode's words

_lock = threading.RLock()
_cache: Dict[str, Any] = {"key": None, "rows": {}}


def path() -> Path:
    from ..config import state_dir
    return Path(os.getenv("MAIL_PARTICIPANTS_DB") or (state_dir() / FILE_NAME))


def addresses(*values: Any) -> List[str]:
    """The email addresses in header values ("Dana <Dana@Example.org>, x@y.test"), lower case, each once.

    The standard parser refuses a whole value when any part of it is malformed (an unbalanced quote, an "@" in a
    display name). Then each comma-separated part is read on its own: parsed, else its address in angle brackets,
    else its bare address."""
    out: List[str] = []
    for value in values:
        v = str(value or "")
        got = _valid(addr for _, addr in getaddresses([v]))
        if not got and "@" in v:
            for part in _PARTS.split(v):
                got += (_valid(addr for _, addr in getaddresses([part])) or _valid(_ANGLED.findall(part))
                        or _valid(_ADDRESS.findall(part)))
        for a in got:
            if a not in out:
                out.append(a)
    return out


def _valid(found: Iterable[str]) -> List[str]:
    return [a for a in (str(x).strip().strip("<>").strip().lower() for x in found) if _ADDRESS.fullmatch(a)]


def from_content(content: Any) -> Optional[List[str]]:
    """The addresses on a stored mail episode's From/To/Cc lines (the head before the first blank line), or
    None when the head names no sender (not a mail episode as the ledger writes them)."""
    head = str(content or "").split("\n\n", 1)[0]
    fields: Dict[str, str] = {}
    for line in head.split("\n"):
        m = _HEAD_FIELD.match(line.strip())
        if m:
            fields.setdefault(m.group(1).lower(), m.group(2))
    if not addresses(fields.get("from", "")):
        return None
    return addresses(*(fields.get(k, "") for k in ("from", "to", "cc")))


def _connect() -> sqlite3.Connection:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(p), timeout=5)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS participants (
          name TEXT PRIMARY KEY, addrs TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS progress (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    return db


def record(name: str, addrs: Iterable[str], source: str = "ingest") -> None:
    """Keep one episode's addresses (replacing what was kept). Raises on a write failure."""
    name = str(name or "")
    if not _NAME.fullmatch(name):
        raise ValueError("not a mail episode name")
    clean = sorted({str(a).strip().lower() for a in addrs if _ADDRESS.fullmatch(str(a).strip().lower())})
    with _lock:
        db = _connect()
        try:
            with db:
                db.execute("INSERT OR REPLACE INTO participants(name, addrs, source, at) VALUES(?,?,?,?)",
                           (name, json.dumps(clean), source, time.time()))
        finally:
            db.close()
        _cache["key"] = None


def _stamp() -> Tuple[str, int, int]:
    try:
        st = path().stat()
        return str(path()), st.st_mtime_ns, st.st_size
    except FileNotFoundError:
        return str(path()), 0, -1


def _rows() -> Dict[str, FrozenSet[str]]:
    key = _stamp()
    with _lock:
        if _cache["key"] == key:
            return _cache["rows"]
    rows: Dict[str, FrozenSet[str]] = {}
    if key[2] >= 0:
        db = _connect()
        try:
            rows = {r["name"]: frozenset(json.loads(r["addrs"] or "[]")) for r in db.execute("SELECT name, addrs FROM participants")}
        finally:
            db.close()
    with _lock:
        _cache.update(key=key, rows=rows)
    return rows


def of(name: Any) -> Optional[FrozenSet[str]]:
    """The addresses on one mail episode, or None when they are not known (or cannot be read: fails closed)."""
    try:
        return _rows().get(str(name or ""))
    except Exception as exc:  # noqa: BLE001 - unknown participants admit nobody
        logger.warning("[mailpeople] participants unreadable (%s); nobody reads by correspondence", type(exc).__name__)
        return None


def known() -> FrozenSet[str]:
    return frozenset(_rows())


def clear_cache() -> None:
    with _lock:
        _cache["key"] = None


# ---- the backfill: episodes written before addresses were kept ------------------------------------------------------
def _progress(db: sqlite3.Connection, key: str) -> str:
    r = db.execute("SELECT value FROM progress WHERE key=?", (key,)).fetchone()
    return str(r["value"]) if r else ""


def backfill(pages: int = 5, read: Any = None) -> Dict[str, int]:
    """Fill the addresses of stored mail episodes that have none, from their own stored words, a few pages per
    call, in name order (the cursor is kept here). The graph is only read. Returns counts. `read(after, limit)`
    lists (name, content) rows after a name (console/memgraph.mail_episodes by default)."""
    if read is None:
        from ..console import memgraph
        if not memgraph.available():
            return {"read": 0, "added": 0, "unreadable": 0, "done": 0}
        read = memgraph.mail_episodes
    counts = {"read": 0, "added": 0, "unreadable": 0, "done": 0}
    with _lock:
        db = _connect()
        try:
            if _progress(db, "done"):
                counts["done"] = 1
                return counts
            after = _progress(db, "after")
        finally:
            db.close()
    have = known()
    for _ in range(max(1, pages)):
        rows = list(read(after, BACKFILL_PAGE) or [])
        for row in rows:
            name = str(row.get("name") or "")
            counts["read"] += 1
            after = max(after, name)
            if not _NAME.fullmatch(name) or name in have:
                continue
            addrs = from_content(row.get("content"))
            if addrs is None:
                counts["unreadable"] += 1
                continue
            record(name, addrs, "stored")
            counts["added"] += 1
        with _lock:
            db = _connect()
            try:
                with db:
                    db.execute("INSERT OR REPLACE INTO progress(key, value) VALUES('after', ?)", (after,))
                    if len(rows) < BACKFILL_PAGE:
                        db.execute("INSERT OR REPLACE INTO progress(key, value) VALUES('done', ?)", (str(time.time()),))
                        counts["done"] = 1
            finally:
                db.close()
        if counts["done"]:
            break
    return counts
