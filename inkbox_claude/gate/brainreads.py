"""The read audit of long-term memory: which facts each recall returned, to which chat, for which request.

The owner (2026-12-14) asked for visibility over who reads the brain. Every search through graphmem.search
(a turn's recall, a run's memory_search, a run's memory_episodes by meaning, the owner's own background
reads) writes one row: when, the chat it was for, whether that reader was the owner, the request when a
run asked, what kind of read it was, and the ids of the facts it returned. Ids only: never a fact's words,
never the query.

Stored in brain-reads.db in the state folder (SQLite, its own file). Writing never blocks or fails a
recall: any error is logged once a minute and the read goes on. Rows older than KEEP_DAYS are dropped as
new ones come in. The console's View as is not a read and is not recorded.

  reading(source, request_id=None)   a context for the reads made inside it (a contextvar, so it follows
                                     asyncio.to_thread): source is recall, tool, episodes or background
  record(chat_id, owner, fact_ids)    one read (graphmem.search calls it)
  shown(fact_ids)                     fact id -> how many reads returned it
  reads_of(fact_id, limit)            the reads that returned one fact, newest first
"""
from __future__ import annotations

import contextlib
import contextvars
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

logger = logging.getLogger(__name__)

FILE_NAME = "brain-reads.db"
KEEP_DAYS = 180
PRUNE_EVERY = 500
SOURCES = ("recall", "tool", "episodes", "background")

_context: contextvars.ContextVar = contextvars.ContextVar("brain_read", default=None)
_lock = threading.Lock()
_writes = 0
_last_error = 0.0


def path() -> Path:
    from ..config import state_dir
    return Path(os.getenv("BRAIN_READS_DB") or (state_dir() / FILE_NAME))


def _connect() -> sqlite3.Connection:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(p), timeout=5)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS reads (
          id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, chat TEXT NOT NULL DEFAULT '',
          owner INTEGER NOT NULL DEFAULT 0, request INTEGER, source TEXT NOT NULL DEFAULT 'recall',
          facts INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS read_facts (read_id INTEGER NOT NULL, fact TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS read_facts_fact ON read_facts(fact);
        CREATE INDEX IF NOT EXISTS read_facts_read ON read_facts(read_id);
        CREATE INDEX IF NOT EXISTS reads_at ON reads(at);
    """)
    return db


@contextlib.contextmanager
def reading(source: str, request_id: Optional[int] = None, skip: bool = False) -> Iterator[None]:
    """The reads made inside this block are of this kind (and for this request). skip=True records none."""
    token = _context.set({"source": source if source in SOURCES else "recall",
                          "request": int(request_id) if request_id else None, "skip": bool(skip)})
    try:
        yield
    finally:
        _context.reset(token)


def _log_error(exc: BaseException) -> None:
    global _last_error
    now = time.monotonic()
    if now - _last_error > 60:
        _last_error = now
        logger.warning("[brainreads] read not recorded (continuing): %s", type(exc).__name__)


def record(chat_id: str, owner: bool, fact_ids: Iterable[Any]) -> None:
    """One read: the chat it was for and the facts it returned. Never raises."""
    global _writes
    ctx = _context.get() or {}
    if ctx.get("skip") or str(chat_id or "").startswith("viewas:"):
        return
    if os.getenv("PYTEST_CURRENT_TEST") and not os.getenv("BRAIN_READS_DB"):
        return      # a test's searches are nobody's reads, unless the test points the audit at its own file
    ids = list(dict.fromkeys(str(i) for i in fact_ids if i))
    try:
        with _lock:
            db = _connect()
            try:
                with db:
                    cur = db.execute("INSERT INTO reads(at, chat, owner, request, source, facts) VALUES(?,?,?,?,?,?)",
                                     (time.time(), str(chat_id or ""), 1 if owner else 0, ctx.get("request"),
                                      ctx.get("source") or "recall", len(ids)))
                    rid = int(cur.lastrowid)
                    if ids:
                        db.executemany("INSERT INTO read_facts(read_id, fact) VALUES(?,?)", [(rid, i) for i in ids])
                    _writes += 1
                    if _writes % PRUNE_EVERY == 1:
                        cutoff = time.time() - KEEP_DAYS * 86400
                        db.execute("DELETE FROM read_facts WHERE read_id IN (SELECT id FROM reads WHERE at < ?)", (cutoff,))
                        db.execute("DELETE FROM reads WHERE at < ?", (cutoff,))
            finally:
                db.close()
    except Exception as exc:  # noqa: BLE001 - the audit never takes a recall down
        _log_error(exc)


def _exists() -> bool:
    try:
        return path().stat().st_size > 0
    except FileNotFoundError:
        return False


def shown(fact_ids: Iterable[Any]) -> Dict[str, int]:
    """fact id -> how many recorded reads returned it (facts never returned are left out)."""
    ids = list(dict.fromkeys(str(i) for i in fact_ids if i))[:2000]
    if not ids or not _exists():
        return {}
    db = _connect()
    try:
        out: Dict[str, int] = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            marks = ",".join("?" for _ in part)
            for r in db.execute(f"SELECT fact, count(*) AS n FROM read_facts WHERE fact IN ({marks}) GROUP BY fact", part):
                out[str(r["fact"])] = int(r["n"])
        return out
    finally:
        db.close()


def reads_of(fact_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    """The reads that returned one fact, newest first: when, the chat, owner or not, the request, the kind."""
    if not fact_id or not _exists():
        return []
    db = _connect()
    try:
        rows = db.execute("SELECT r.* FROM read_facts f JOIN reads r ON r.id = f.read_id WHERE f.fact=? "
                          "ORDER BY r.at DESC LIMIT ?", (str(fact_id), max(1, min(500, int(limit)))))
        return [{"at": r["at"], "chat": r["chat"], "owner": bool(r["owner"]), "request": r["request"],
                 "source": r["source"]} for r in rows]
    finally:
        db.close()
