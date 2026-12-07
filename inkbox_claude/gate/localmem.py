"""Long-term memory kept on the instance's own disk: MEMORY_BACKEND=local.

A bot that should remember past conversations without a graph service gets this instead: one
SQLite file of its own (MEMORY_LOCAL_PATH, default <INKBOX_CLAUDE_HOME>/memory.db, mode 600)
with every stored message in a full-text index. A search by the new message's own words brings
back the closest past lines, newest first among equals, in the same fact shape graphmem renders,
so the turn's recall block and the memory_search tool work unchanged.

Nothing here ever leaves the machine or reaches another bot: the file sits in the instance's own
folder and is deleted with it. Who may read which line is the same rule as the graph: a line is
shown only when the chat it was said in is one the reader may read (graphmem.readable_groups).
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

MAX_TEXT = 4000         # one stored line is cut to this; the head carries the meaning
SNIPPET = 400           # what a recalled line shows
_lock = threading.Lock()
_conn: Optional[sqlite3.Connection] = None
_conn_path = ""


def path() -> Path:
    got = (os.getenv("MEMORY_LOCAL_PATH") or "").strip()
    if got:
        return Path(os.path.expanduser(got))
    home = (os.getenv("INKBOX_CLAUDE_HOME") or "").strip() or os.path.expanduser("~/.inkbox-claude")
    return Path(home) / "memory.db"


def _db() -> sqlite3.Connection:
    global _conn, _conn_path
    p = str(path())
    if _conn is not None and _conn_path == p:
        return _conn
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    new = not Path(p).exists()
    conn = sqlite3.connect(p, check_same_thread=False, timeout=5)
    if new:
        os.chmod(p, 0o600)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS lines(id INTEGER PRIMARY KEY, chat_id TEXT NOT NULL, kind TEXT, "
                 "role TEXT, message_id INTEGER, created_at REAL, text TEXT)")
    conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS lines_fts USING fts5(text, content='lines', content_rowid='id')")
    conn.execute("CREATE TRIGGER IF NOT EXISTS lines_ai AFTER INSERT ON lines BEGIN "
                 "INSERT INTO lines_fts(rowid, text) VALUES (new.id, new.text); END")
    conn.commit()
    _conn, _conn_path = conn, p
    return conn


def reset() -> None:
    """Forget the open connection (tests point MEMORY_LOCAL_PATH elsewhere)."""
    global _conn, _conn_path
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:  # noqa: BLE001
                pass
        _conn, _conn_path = None, ""


def add(chat_id: str, kind: str, role: str, text: str, created_at: Optional[float] = None,
        message_id: Optional[int] = None) -> None:
    body = " ".join(str(text or "").split())[:MAX_TEXT]
    if not body:
        return
    with _lock:
        db = _db()
        db.execute("INSERT INTO lines(chat_id, kind, role, message_id, created_at, text) VALUES(?,?,?,?,?,?)",
                   (str(chat_id or ""), kind, role, message_id, time.time() if created_at is None else created_at, body))
        db.commit()


_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'._-]{1,}")
_STOP = {"the", "and", "for", "you", "that", "this", "with", "what", "was", "are", "did", "can", "have", "about",
         "from", "your", "our", "his", "her", "their", "who", "when", "how", "why", "where", "does", "just", "please"}


def _match(query: str) -> str:
    words: List[str] = []
    for w in _WORD.findall(query or ""):
        w = w.strip("'._-").lower()
        if len(w) >= 2 and w not in _STOP and w not in words:
            words.append(w)
    return " OR ".join('"' + w.replace('"', "") + '"' for w in words[:24])


def search(query: str, chats_allowed: Any, max_facts: int) -> List[Dict[str, Any]]:
    """Lines matching the query, as graphmem fact dicts. `chats_allowed` is a function from a
    chat id to whether this reader may see it (None: every chat)."""
    q = _match(query)
    if not q:
        return []
    with _lock:
        rows = _db().execute(
            "SELECT l.chat_id, l.role, l.text, l.created_at, l.message_id FROM lines_fts f JOIN lines l ON l.id = f.rowid "
            "WHERE lines_fts MATCH ? ORDER BY bm25(lines_fts), l.created_at DESC LIMIT ?",
            (q, max(max_facts * 8, 40))).fetchall()
    out: List[Dict[str, Any]] = []
    for chat_id, role, text, created_at, message_id in rows:
        if chats_allowed is not None and not chats_allowed(chat_id):
            continue
        snippet = text if len(text) <= SNIPPET else text[:SNIPPET].rsplit(" ", 1)[0] + " ..."
        when = datetime.fromtimestamp(float(created_at or 0), tz=timezone.utc).isoformat()
        out.append({"fact": f"{role or 'someone'} said: {snippet}", "created_at": when, "valid_at": when,
                    "episodes": [f"msg-{message_id}"] if message_id else []})
        if len(out) >= max_facts:
            break
    return out


def count() -> int:
    with _lock:
        return int(_db().execute("SELECT count(*) FROM lines").fetchone()[0])
