"""Granola calls shared as links in Telegram chats, kept in the brain like his own meeting notes.

The owner (2026-12-15): if Granola calls get sent in any Telegram chat, they are ingested to the brain.

People share their calls as Granola links. Those notes are usually not in the owner's own Granola account,
so the meetings feed (meetingnotes.py) never sees them. Here:

1. Noticed. A link is noticed wherever a Telegram message carrying it is seen:
   - the bot, in the chats it is in, as the message is stored (Store.add_message calls notice_stored);
   - the owner's own account, across his chats, by a read-only search of his Telegram for the links
     (accountledger's reader; only when the account ledger is on). Bots, channels and every chat whose
     title the account ledger excludes (accountledger.excluded) stay out, on both sides.
   The link shapes are the ones people actually send: notes.granola.ai/t/<id> (a share link; it
   redirects to the note's own address) and notes.granola.ai/d/<id> (a note's own address).
2. Read. The note behind a link is read by the most reliable read-only route: the Granola connection
   first (get_meetings opens a note the owner's account can read, his own notes shared back to him
   included, so such a note is kept once under its own id); when the connection answers that it cannot
   read it, the shared page itself (a plain GET of the public page; nothing is signed in, nothing is
   written). Everything the page exposes is kept: title, when, who made it and who attended, and the
   summary. A link that cannot be read is recorded with the reason and tried again later, at most
   MAX_TRIES times; it never becomes a question to him or a message to anyone.
3. Kept. One brain episode per call, the same kind and naming as his own notes: a row of
   `meeting_notes` (meetingnotes.upsert), episode granola-<note id>, ref n-<note id>. The same note
   shared twice is one row; a note shared that is also in his own account is that one row. A note read
   again later (every REFRESH_S while it is under 30 days old) is refreshed when it changed.
4. Who reads it. The owner always. Also whoever may read the message it was shared in, by the existing
   chat rules (gate/brainaccess.note_readable): a share the bot saw is read like that stored message
   (msg-<id>), a share the owner's account saw like that chat's own transcripts (tgacct-<chat>-...).
   A note shared in several chats is readable by the readers of each. A note from his own account that
   nobody shared has no share and stays his alone, as before.
5. Where it came from. Each share keeps its chat, who shared it and when (shared_note_shares). A note
   first kept from a live share raises the meetings feed's own inbox event (feeds.submit, source
   "meetings", key "meetings:<note id>", naming the stored episode and the chat it was shared in), so
   the to-do log opens entries for its action items the same way as for his own notes.
6. Quiet backfill. The first look covers the last BACKFILL_S (the stored messages, and his account's
   search): it stores, it sends nothing and makes no cards.

Patient data never enters: a note matching the patient-data pattern is not stored (meetingnotes.excluded).
No token is read, printed or logged here, and the shared page's own session data is never kept.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple

from . import meetingnotes

logger = logging.getLogger(__name__)

HOST = "notes.granola.ai"
LINK = re.compile(r"https?://notes\.granola\.ai/(t|d)/([A-Za-z0-9_-]{6,120})", re.I)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_DOC = re.compile(r"/d/([A-Za-z0-9_-]{6,120})")
SEARCH = "notes.granola.ai"             # what the owner's account search asks Telegram for
BACKFILL_S = 30 * 86400.0               # the first look: the last 30 days (the free plan's own window)
ACCOUNT_OVERLAP_S = 3600.0              # each account look re-reads the last hour; a known share costs nothing
ACCOUNT_EVERY_S = 300.0
TICK_S = 120.0
FIRST_DELAY_S = 90.0
MAX_TRIES = 6
RETRY_BASE_S = 600.0                    # 10 min, 20, 40, ... at most a day
RETRY_MAX_S = 86400.0
REFRESH_S = 6 * 3600.0                  # a kept note is read again this often while under 30 days old
PER_TICK = 12
FETCH_TIMEOUT = 30.0
PAGE_MAX_BYTES = 4_000_000
AGENT = "Mozilla/5.0 (compatible; notes-reader)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS shared_note_links (
  link TEXT PRIMARY KEY,
  doc_id TEXT,
  note_id TEXT,
  route TEXT,
  status TEXT NOT NULL,
  reason TEXT NOT NULL,
  tries INTEGER NOT NULL,
  next_try REAL NOT NULL,
  quiet INTEGER NOT NULL,
  first_seen REAL NOT NULL,
  checked_at REAL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shared_note_links_note ON shared_note_links(note_id);
CREATE TABLE IF NOT EXISTS shared_note_shares (
  link TEXT NOT NULL,
  via TEXT NOT NULL,
  chat TEXT NOT NULL,
  message_id TEXT NOT NULL,
  chat_title TEXT NOT NULL,
  sender TEXT NOT NULL,
  shared_at REAL NOT NULL,
  PRIMARY KEY (link, via, chat, message_id)
);
"""
SCHEMA_PG = SCHEMA.replace(" REAL", " DOUBLE PRECISION")
_LINK_COLS = "link, doc_id, note_id, route, status, reason, tries, next_try, quiet, first_seen, checked_at, updated_at"

Caller = Callable[[str, dict], Awaitable[str]]
Fetcher = Callable[[str], Awaitable[Tuple[int, str, str]]]      # url -> (status, location, body)


# ---- the tables ---------------------------------------------------------------------------------------------------------
def ensure(store: Any) -> bool:
    if store is None:
        return False
    if getattr(store, "_shared_notes_ready", False):
        return True
    if not meetingnotes.ensure(store):
        return False
    try:
        with store._lock:
            store._db.executescript(SCHEMA_PG if getattr(store, "_is_pg", False) else SCHEMA)
            store._db.commit()
        store._shared_notes_ready = True
        _reset_misread(store)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[shared-notes] tables could not be made (%s)", type(exc).__name__)
        return False


def _reset_misread(store: Any) -> None:
    """Once: links whose read failed only because the notes connection's rate-limit answer was taken for a broken
    read (the first release asked the connection first for every link) are read again on the next pass, with their
    tries back to none."""
    try:
        if meetingnotes.state_get(store, "shared_misread_reset"):
            return
        with store._lock:
            store._db.execute("UPDATE shared_note_links SET status='pending', tries=0, next_try=0, reason='' "
                              "WHERE status IN ('unread','gave_up') AND reason=?", ("the read failed (RuntimeError)",))
            store._db.commit()
        meetingnotes.state_set(store, "shared_misread_reset", time.time())
    except Exception as exc:  # noqa: BLE001 - the links are then read at their own retry times
        logger.warning("[shared-notes] could not reset misread links (%s)", type(exc).__name__)


def _all(store: Any, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    with store._lock:
        return [dict(r) for r in store._db.execute(sql, tuple(params)).fetchall()]


def _write(store: Any, sql: str, params: tuple = ()) -> None:
    with store._lock:
        store._db.execute(sql, tuple(params))
        store._db.commit()


def links_in(text: Any) -> List[str]:
    """The Granola links in a message, each as its canonical address (no query, no trailing text), once each."""
    out = []
    for kind, ident in LINK.findall(str(text or "")):
        out.append(f"https://{HOST}/{kind.lower()}/{ident}")
    return list(dict.fromkeys(out))


def link_row(store: Any, link: str) -> Optional[Dict[str, Any]]:
    if not ensure(store):
        return None
    rows = _all(store, f"SELECT {_LINK_COLS} FROM shared_note_links WHERE link=?", (link,))
    return rows[0] if rows else None


def shares_of(store: Any, note_id: str) -> List[Dict[str, Any]]:
    """Every share of one kept note (any of its links): via, chat, message_id, chat_title, sender, shared_at."""
    if not ensure(store) or not note_id:
        return []
    return _all(store, "SELECT s.via, s.chat, s.message_id, s.chat_title, s.sender, s.shared_at FROM shared_note_shares s "
                       "JOIN shared_note_links l ON l.link = s.link WHERE l.note_id=? ORDER BY s.shared_at ASC",
                (str(note_id),))


# ---- noticing a link ----------------------------------------------------------------------------------------------------
def notice(store: Any, text: Any, *, via: str, chat: Any, message_id: Any, sender: Any = "", chat_title: Any = "",
           at: Optional[float] = None, quiet: bool = False, now: Optional[float] = None) -> List[str]:
    """Record every Granola link in one message: the link (to be read) and this share of it. A link already
    known keeps its state; a new share of it adds this chat's readers. Never raises; returns the links."""
    links = links_in(text)
    if not links or not ensure(store):
        return []
    now = time.time() if now is None else now
    at = now if at is None else float(at)
    try:
        for link in links:
            _write(store, "INSERT INTO shared_note_links(link, doc_id, note_id, route, status, reason, tries, next_try, "
                          "quiet, first_seen, checked_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                          "ON CONFLICT(link) DO NOTHING",
                   (link, None, None, None, "pending", "", 0, now, 1 if quiet else 0, now, None, now))
            _write(store, "INSERT INTO shared_note_shares(link, via, chat, message_id, chat_title, sender, shared_at) "
                          "VALUES(?,?,?,?,?,?,?) ON CONFLICT(link, via, chat, message_id) DO NOTHING",
                   (link, str(via), str(chat), str(message_id), " ".join(str(chat_title or "").split())[:200],
                    " ".join(str(sender or "").split())[:200], at))
    except Exception as exc:  # noqa: BLE001 - noticing a link never costs a message its storing
        logger.warning("[shared-notes] could not record a shared link (%s)", type(exc).__name__)
        return []
    return links


def _chat_excluded(title: str) -> bool:
    from .. import accountledger
    try:
        return bool(accountledger.excluded(title))
    except Exception:  # noqa: BLE001 - when the rule cannot be read, the chat stays out
        return True


def notice_stored(store: Any, message_id: int, chat_id: str, kind: str, mode: str, text: str,
                  context: Optional[Dict[str, Any]] = None, now: Optional[float] = None, quiet: bool = False) -> List[str]:
    """Store.add_message's hook: an inbound Telegram message the bot stored, with a Granola link in it. A chat whose
    title the account ledger excludes stays out. Never raises."""
    try:
        if kind != "inbound" or str(mode or "") != "telegram" or HOST not in str(text or "").lower():
            return []
        context = context or {}
        title = str(context.get("chat") or "")
        if _chat_excluded(title):
            return []
        sender = str(context.get("speaker") or "")
        group = str(chat_id).startswith("tg:-")
        if group and ": " in str(text):
            sender = str(text).split(": ", 1)[0]          # a group message is stored as "Name: words"
        return notice(store, text, via="bot", chat=chat_id, message_id=int(message_id), sender=sender,
                      chat_title=title if group else (title or sender), now=now, quiet=quiet)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[shared-notes] could not notice a stored message (%s)", type(exc).__name__)
        return []


def backfill_stored(store: Any, now: Optional[float] = None) -> int:
    """The bot's side of the first look: the stored inbound Telegram messages of the last BACKFILL_S with a link
    in them, noticed quietly. Returns how many messages carried one."""
    now = time.time() if now is None else now
    if not ensure(store):
        return 0
    rows = _all(store, "SELECT id, chat_id, kind, mode, text, created_at, context_json FROM messages "
                       "WHERE kind='inbound' AND mode='telegram' AND created_at>=? AND LOWER(text) LIKE ? ORDER BY id ASC",
                (now - BACKFILL_S, f"%{HOST}%"))
    n = 0
    for r in rows:
        try:
            context = json.loads(r.get("context_json") or "{}")
        except (TypeError, ValueError):
            context = {}
        got = notice_stored(store, int(r["id"]), str(r["chat_id"]), "inbound", "telegram", str(r["text"] or ""),
                            context, now=now, quiet=True)
        if got:
            _write(store, "UPDATE shared_note_shares SET shared_at=? WHERE via='bot' AND chat=? AND message_id=?",
                   (float(r["created_at"]), str(r["chat_id"]), str(r["id"])))
            n += 1
    return n


# ---- the owner's account: a read-only search for the links --------------------------------------------------------------
# Telegram's own search across every chat on the owner's account, newest first, back to a time. Read-only: it only
# searches and reads; nothing is sent, edited or marked read.
_SEARCH_SCRIPT = r"""
import sys, json, asyncio
import server

async def main():
    args = json.loads(sys.argv[1])
    since = float(args.get("since") or 0)
    c = await server.client()
    out = []
    async for m in c.iter_messages(None, search=args["query"], limit=int(args.get("limit") or 500)):
        if m.date.timestamp() < since:
            break
        try:
            ch = await m.get_chat()
        except Exception:
            ch = None
        if m.is_private:
            kind = "bot" if getattr(ch, "bot", False) else "dm"
            title = " ".join(x for x in [getattr(ch, "first_name", None), getattr(ch, "last_name", None)] if x) \
                or getattr(ch, "username", None) or ""
        else:
            kind = "channel" if getattr(ch, "broadcast", False) else "group"
            title = getattr(ch, "title", None) or ""
        s = m.sender
        if s is None:
            try:
                s = await m.get_sender()
            except Exception:
                s = None
        name = " ".join(x for x in [getattr(s, "first_name", None), getattr(s, "last_name", None)] if x) \
            or getattr(s, "title", None) or getattr(s, "username", None) or ""
        out.append({"chat": m.chat_id, "kind": kind, "title": title, "id": m.id, "at": m.date.timestamp(),
                    "sender_name": name, "out": bool(m.out), "text": m.message or ""})
    print(json.dumps({"messages": out}))

asyncio.run(main())
"""


async def account_search(reader: Any, since: float, limit: int = 500) -> List[Dict[str, Any]]:
    """The owner's account's messages since a time that carry a Granola link (reader: accountledger's)."""
    if hasattr(reader, "search"):
        return list(await reader.search(SEARCH, since, limit))
    data = await reader._transport()._run(_SEARCH_SCRIPT, {"query": SEARCH, "since": since, "limit": limit},
                                          timeout=180.0)
    return list(data.get("messages") or [])


def account_keep(m: Dict[str, Any]) -> bool:
    """A searched message whose chat the account ledger would read: a direct chat or a group, not a bot or a
    channel, and not a title it excludes."""
    return m.get("kind") in ("dm", "group") and not _chat_excluded(str(m.get("title") or ""))


async def account_look(store: Any, reader: Any, now: Optional[float] = None) -> int:
    """One look at the owner's account: every new share since the last look (the first look: the last
    BACKFILL_S, quietly). Returns the shares noticed. A failed search raises; the cursor stays."""
    now = time.time() if now is None else now
    if not ensure(store):
        return 0
    try:
        cursor = float(meetingnotes.state_get(store, "shared_account_cursor") or 0)
    except ValueError:
        cursor = 0.0
    quiet = not cursor
    since = (cursor - ACCOUNT_OVERLAP_S) if cursor else now - BACKFILL_S
    n = 0
    for m in await account_search(reader, since):
        if not account_keep(m) or not links_in(m.get("text")):
            continue
        sender = "" if m.get("out") else str(m.get("sender_name") or "")
        n += bool(notice(store, m.get("text"), via="account", chat=str(m["chat"]), message_id=int(m["id"]),
                         sender=sender or "the owner", chat_title=m.get("title") or "", at=float(m["at"]),
                         quiet=quiet, now=now))
    meetingnotes.state_set(store, "shared_account_cursor", now)
    return n


# ---- reading the note behind a link -------------------------------------------------------------------------------------
class Unread(Exception):
    """A link that cannot be read now; its message is the reason kept on the link."""


async def _fetch(url: str) -> Tuple[int, str, str]:
    """One plain GET of a Granola page, redirects not followed: (status, Location, body)."""
    if os.getenv("PYTEST_CURRENT_TEST"):
        raise RuntimeError("no live Granola pages during tests")
    if not url.startswith(f"https://{HOST}/"):
        raise ValueError("not a Granola page")
    import aiohttp
    timeout = aiohttp.ClientTimeout(total=FETCH_TIMEOUT)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": AGENT}) as s:
        async with s.get(url, allow_redirects=False) as r:
            raw = bytearray()
            async for chunk in r.content.iter_chunked(65536):     # the whole page (one read returns one chunk)
                raw += chunk
                if len(raw) >= PAGE_MAX_BYTES:
                    break
            return r.status, str(r.headers.get("Location") or ""), bytes(raw).decode("utf-8", "replace")


async def doc_of(link: str, fetch: Fetcher) -> str:
    """The note's own id behind a link: a /d/ address names it; a /t/ share link redirects to it."""
    m = re.match(rf"https://{re.escape(HOST)}/(t|d)/(.+)$", link)
    if not m:
        raise Unread("not a Granola note link")
    if m.group(1) == "d":
        return m.group(2)
    status, location, _ = await fetch(link)
    d = _DOC.search(location or "")
    if status in (301, 302, 303, 307, 308) and d:
        return d.group(1)
    if status == 404:
        raise Unread("the share link no longer exists")
    raise Unread(f"the share link did not lead to a note (HTTP {status})")


_PUSH = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', re.S)


def _payload(page: str) -> str:
    out = []
    for chunk in _PUSH.findall(page or ""):
        try:
            out.append(json.loads('"' + chunk + '"'))
        except ValueError:
            continue
    return "".join(out)


def _object_with(text: str, key: str) -> Optional[Dict[str, Any]]:
    """The smallest JSON object in the page's data that holds `key`."""
    dec = json.JSONDecoder()
    for m in re.finditer(re.escape(f'"{key}"'), text):
        i = m.start()
        starts = [x.start() for x in re.finditer(r"\{", text[max(0, i - 200000):i])]
        base = max(0, i - 200000)
        for st in reversed(starts[-800:]):
            try:
                obj, end = dec.raw_decode(text, base + st)
            except ValueError:
                continue
            if base + st + 0 <= i < end and isinstance(obj, dict) and key in obj:
                return obj
    return None


def pm_text(node: Any, depth: int = 0) -> str:
    """A Granola (ProseMirror) document as plain text: headings, paragraphs and lists, nothing dropped."""
    if isinstance(node, list):
        return "".join(pm_text(n, depth) for n in node)
    if not isinstance(node, dict):
        return ""
    kind, kids = node.get("type"), node.get("content") or []
    if kind == "text":
        return str(node.get("text") or "")
    if kind == "heading":
        level = int((node.get("attrs") or {}).get("level") or 1)
        return "#" * max(1, min(level, 6)) + " " + pm_text(kids, depth).strip() + "\n\n"
    if kind == "paragraph":
        return pm_text(kids, depth).strip() + "\n\n"
    if kind in ("bulletList", "orderedList"):
        lines = []
        for i, item in enumerate(kids):
            mark = f"{i + 1}." if kind == "orderedList" else "-"
            inner = pm_text((item or {}).get("content") or [], depth + 1).strip("\n")
            first, *rest = inner.split("\n") if inner else [""]
            lines.append("  " * depth + f"{mark} {first.strip()}")
            lines += [ln for ln in rest if ln.strip()]
        return "\n".join(lines) + "\n" + ("\n" if depth == 0 else "")
    if kind == "hardBreak":
        return "\n"
    return pm_text(kids, depth)


def _names(people: Any) -> List[str]:
    out = []
    for p in people if isinstance(people, list) else []:
        if isinstance(p, dict):
            name = p.get("name") or ((p.get("details") or {}).get("person") or {}).get("name") or ""
            if isinstance(name, dict):
                name = name.get("fullName") or ""
            name = " ".join(str(name or "").split())
            if name:
                out.append(name)
        elif isinstance(p, str) and p.strip():
            out.append(" ".join(p.split()))
    return out


def page_note(page: str, doc_id: str) -> Dict[str, Any]:
    """The note a shared page shows, in meetingnotes' shape. Unread when the page shows no note (a note
    shared only with its own workspace shows a sign-in page)."""
    data = _payload(page)
    panel_obj = _object_with(data, "documentPanel") or {}
    dp = panel_obj.get("documentPanel") or {}
    doc, panel = dp.get("document") or {}, dp.get("panel") or {}
    if not doc or str(doc.get("id") or doc_id) != doc_id:
        raise Unread("the shared page does not show the note without signing in")
    meta = (_object_with(data, "documentMetadata") or {}).get("documentMetadata") or {}
    creator = _names([meta.get("creator")]) or _names([doc.get("owner")])
    attendees = list(dict.fromkeys(creator + _names(meta.get("attendees"))))
    summary = pm_text(panel.get("content")).strip()
    created = meetingnotes._epoch(doc.get("created_at"))
    return {"note_id": doc_id, "title": " ".join(str(doc.get("title") or "").split()) or "Untitled meeting",
            "held_at": created, "ends_at": None, "attendees": attendees, "summary": summary, "private_notes": "",
            "context": "", "url": f"https://{HOST}/d/{doc_id}", "transcript": None,
            "remote_updated": f"{panel.get('created_at') or ''}|{doc.get('ydoc_version') or ''}"}


class RateLimited(Unread):
    """The notes connection refused the call for now (the account's rate limit)."""

    def __init__(self, reason: str, wait: float):
        super().__init__(reason)
        self.wait = wait


_RATE = re.compile(r'"code"\s*:\s*"rate_limit"|^\s*Rate limit reached', re.I | re.M)
_RETRY_AFTER = re.compile(r'"retry_after_seconds"\s*:\s*(\d+)|Wait at least (\d+) seconds', re.I)
OWN_MATCH_S = 3 * 3600.0                 # a page note and his own note of the same title this close are one meeting


def rate_limited(text: str) -> Optional[float]:
    """Seconds to wait when the notes connection's answer is its rate-limit refusal, else None."""
    if not _RATE.search(text or ""):
        return None
    m = _RETRY_AFTER.search(text or "")
    return float(next(g for g in m.groups() if g)) if m else 360.0


def own_match(store: Any, note: Dict[str, Any]) -> Optional[str]:
    """His own note (from his account) that a shared page shows: the same title, held within OWN_MATCH_S."""
    title = " ".join(str(note.get("title") or "").split()).lower()
    at = float(note.get("held_at") or 0)
    if not title or not at:
        return None
    for r in _all(store, "SELECT note_id, title, held_at FROM meeting_notes WHERE held_at BETWEEN ? AND ?",
                  (at - OWN_MATCH_S, at + OWN_MATCH_S)):
        if str(r["note_id"]).startswith("not_") and " ".join(str(r["title"] or "").split()).lower() == title:
            return str(r["note_id"])
    return None


async def read(store: Any, link: str, now: float, call: Caller, fetch: Fetcher,
               tried: Optional[List[str]] = None) -> Tuple[Dict[str, Any], str]:
    """(note, route) for one link. The shared page first: it needs no connection and has no rate limit. A page
    that shows his own note maps to that note (route "own", note holds only its id). The Granola connection only
    for a note id of his account's own shape, or when the page shows no note (it may be his own private note);
    the connection is a free plan shared with the meetings feed (one call per six minutes), so a rate-limit answer
    waits its time and is never mistaken for a broken read. Raises Unread with a reason, or any error (both retried
    later). `tried` collects the routes tried, for the log."""
    tried = tried if tried is not None else []
    doc_id = await doc_of(link, fetch)
    if not meetingnotes._ID.fullmatch(doc_id):
        raise Unread("the link does not name a note")
    _write(store, "UPDATE shared_note_links SET doc_id=? WHERE link=?", (doc_id, link))
    page_reason = ""
    if not doc_id.startswith("not_"):
        tried.append("page")
        status, location, page = await fetch(f"https://{HOST}/d/{doc_id}")
        if status == 404:
            raise Unread("the note no longer exists")
        if status == 200:
            try:
                note = page_note(page, doc_id)
            except Unread as exc:
                page_reason = str(exc)
            else:
                own = own_match(store, note)
                return ({"note_id": own}, "own") if own else (note, "page")
        elif status in (301, 302, 303, 307, 308) and "/login" in (location or ""):
            page_reason = "the note opens only for people signed in to Granola"
        else:
            page_reason = f"the shared page did not open (HTTP {status})"
    try:
        until = float(meetingnotes.state_get(store, "connection_wait_until") or 0)
    except ValueError:
        until = 0.0
    if until > now:
        raise RateLimited("; ".join(x for x in [page_reason, "the notes connection is rate limited"] if x), until - now)
    tried.append("granola")
    text = str(await call(meetingnotes.READ_TOOL, {"meeting_ids": [doc_id]}) or "")
    wait = rate_limited(text)
    if wait is not None:
        meetingnotes.state_set(store, "connection_wait_until", now + wait)
        raise RateLimited("; ".join(x for x in [page_reason, "the notes connection is rate limited"] if x), wait)
    if "<meetings_data" in text:
        notes = meetingnotes.parsed(text)
        if notes:
            note = notes[0]
            note["transcript"] = await meetingnotes.transcript(store, note["note_id"], now, call)
            return note, "granola"
        raise Unread(page_reason or "the notes connection cannot read this note")
    if text.lstrip().startswith("{") and "not_found" in text:
        raise Unread(page_reason or "the notes connection cannot read this note")
    raise RuntimeError("unrecognized answer from the notes connection")


async def _event(manager: Any, store: Any, note_id: str, now: float) -> None:
    """The meetings feed's own inbox event for a note first kept from a live share."""
    from . import feeds
    row = meetingnotes.get(store, note_id) or {}
    share = (shares_of(store, note_id) or [{}])[-1]
    where = " ".join(x for x in [f"shared in {share.get('chat_title')}" if share.get("chat_title") else "shared in a chat",
                                 f"by {share.get('sender')}" if share.get("sender") else ""] if x)
    it = feeds.item(f"{meetingnotes.SOURCE}:{note_id}", row.get("title") or "Meeting",
                    datetime.fromtimestamp(float(row.get("held_at") or now), timezone.utc).isoformat(), where)
    it["episode"] = f"n-{note_id}"
    it["shared"] = {"chat": share.get("chat") or "", "via": share.get("via") or "", "sender": share.get("sender") or "",
                    "at": share.get("shared_at") or now, "chat_title": share.get("chat_title") or ""}
    await feeds.submit(manager, meetingnotes.SOURCE, [it], now=now)


async def process(store: Any, now: Optional[float] = None, *, call: Optional[Caller] = None,
                  fetch: Optional[Fetcher] = None, manager: Any = None, limit: int = PER_TICK) -> Dict[str, int]:
    """Read every link that is due: new ones, ones waiting for a retry, and kept ones due a refresh. Stores what
    it read; raises the inbox event for a note first kept from a live share (manager given). Sends nothing else."""
    now = time.time() if now is None else now
    call, fetch = call or meetingnotes._call, fetch or _fetch
    counts = {"new": 0, "changed": 0, "same": 0, "unread": 0, "gave_up": 0, "excluded": 0, "events": 0}
    if not ensure(store):
        return counts
    due = _all(store, f"SELECT {_LINK_COLS} FROM shared_note_links WHERE "
                      "(status IN ('pending','unread') AND next_try<=?) OR "
                      "(status='stored' AND first_seen>=? AND (checked_at IS NULL OR checked_at<=?)) "
                      "ORDER BY next_try ASC LIMIT ?", (now, now - BACKFILL_S, now - REFRESH_S, int(limit)))
    for row in due:
        link = row["link"]
        tried: List[str] = []
        try:
            note, route = await read(store, link, now, call, fetch, tried)
        except Exception as exc:  # noqa: BLE001 - recorded on the link and tried again; never anyone's question
            route = "+".join(tried) or "link"
            reason = str(exc) if isinstance(exc, Unread) else f"the read failed ({type(exc).__name__} via {route})"
            logger.info("[shared-notes] a link was not read (%s via %s): %s", type(exc).__name__, route, reason)
            if isinstance(exc, RateLimited):
                # Not a failed read: the link waits for the connection without spending a try.
                _write(store, "UPDATE shared_note_links SET status='unread', reason=?, next_try=?, checked_at=?, "
                              "updated_at=? WHERE link=? AND status<>'stored'", (reason, now + exc.wait, now, now, link))
                continue
            tries = int(row["tries"] or 0) + 1
            if row["status"] == "stored":
                _write(store, "UPDATE shared_note_links SET checked_at=?, reason=?, updated_at=? WHERE link=?",
                       (now, reason, now, link))
                continue
            status = "gave_up" if tries >= MAX_TRIES else "unread"
            wait = min(RETRY_MAX_S, RETRY_BASE_S * (2 ** (tries - 1)))
            _write(store, "UPDATE shared_note_links SET status=?, reason=?, tries=?, next_try=?, checked_at=?, "
                          "updated_at=? WHERE link=?", (status, reason, tries, now + wait, now, now, link))
            counts[status] += 1
            continue
        if route == "own":
            # His own note, already kept from his account: this link is that note (one episode), its chat adds readers.
            _write(store, "UPDATE shared_note_links SET status='stored', reason='', note_id=?, route=?, checked_at=?, "
                          "updated_at=? WHERE link=?", (note["note_id"], route, now, now, link))
            counts["same"] += 1
            continue
        if meetingnotes.excluded(note):
            _write(store, "UPDATE shared_note_links SET status='excluded', reason=?, note_id=NULL, checked_at=?, "
                          "updated_at=? WHERE link=?", ("may concern patient data; not kept", now, now, link))
            counts["excluded"] += 1
            continue
        result = meetingnotes.upsert(store, note, now)
        counts[result] += 1
        _write(store, "UPDATE shared_note_links SET status='stored', reason='', note_id=?, route=?, checked_at=?, "
                      "updated_at=? WHERE link=?", (note["note_id"], route, now, now, link))
        if result == "new" and not int(row["quiet"] or 0) and manager is not None:
            try:
                await _event(manager, store, note["note_id"], now)
                counts["events"] += 1
            except Exception as exc:  # noqa: BLE001 - the note is kept; the event is tried by nobody else
                logger.warning("[shared-notes] inbox event failed (%s)", type(exc).__name__)
    if counts["new"] or counts["changed"]:
        try:
            await meetingnotes.to_graph(store, now)        # the graph learns from a kept note once, as for his own
        except Exception as exc:  # noqa: BLE001 - the graph is extra; the notes are stored
            logger.info("[shared-notes] graph write skipped (%s)", type(exc).__name__)
    if any(counts[k] for k in ("new", "changed", "unread", "gave_up", "excluded")):
        logger.info("[shared-notes] %d new, %d changed, %d unread, %d given up, %d left out",
                    counts["new"], counts["changed"], counts["unread"], counts["gave_up"], counts["excluded"])
    return counts


def enabled() -> bool:
    return (os.getenv("SHARED_NOTES") or "1").strip().lower() not in ("0", "false", "off", "no")


async def run(store_fn: Callable[[], Any], manager: Any = None, reader: Any = None) -> None:
    """The background loop the gateway starts; never raises. The bot's stored messages are backfilled once,
    the owner's account is searched every ACCOUNT_EVERY_S (when the account ledger is on), and due links are
    read every TICK_S."""
    from .. import accountledger
    await asyncio.sleep(FIRST_DELAY_S)
    last_account = 0.0
    while True:
        try:
            store = store_fn()
            if store is not None and enabled() and ensure(store):
                now = time.time()
                if not meetingnotes.state_get(store, "shared_bot_backfill"):
                    n = await asyncio.to_thread(backfill_stored, store, now)
                    meetingnotes.state_set(store, "shared_bot_backfill", now)
                    logger.info("[shared-notes] backfill: %d stored message(s) with a Granola link", n)
                if accountledger.enabled() and now - last_account >= ACCOUNT_EVERY_S:
                    last_account = now
                    try:
                        await account_look(store, reader or accountledger.SubprocessReader(), now)
                    except Exception as exc:  # noqa: BLE001 - the next look tries again
                        logger.warning("[shared-notes] account search failed (%s)", type(exc).__name__)
                await process(store, now, manager=manager)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never takes the gateway down
            logger.warning("[shared-notes] tick failed (%s)", type(exc).__name__)
        await asyncio.sleep(TICK_S)
