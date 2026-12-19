"""Granola meeting notes, kept whole in the brain.

The owner (2026-12-13): every meeting note from the notes connection is ingested.

Before this, a new note was only a line in the `meetings` feed: a run read it once for action items
and the note itself was kept nowhere. Here every note the Granola connection can read becomes one
row of `meeting_notes`, and that row is one brain episode of kind `meeting` (gate/episodes.py):
its title, when it was held, who attended, Granola's summary and his own notes as readable text,
and the note's link. Nothing is cut.

- One note, one episode. The row's key is Granola's note id. A note that changes later (its summary
  is written a little after the meeting ends) updates the same row; there is never a second one.
- Read only. Three Granola tools are called, all reads: search_meetings (the list of notes changed
  since the last look), get_meetings (each note whole) and get_meeting_transcript.
- Transcripts are extra. Granola's free plan refuses them; a refusal, an error or an answer this
  code does not recognise leaves the note stored without one and is never a failure. After a
  refusal the transcript is not asked for again for a day. A transcript is stored only complete.
- Quiet. Storing a note sends nothing to anyone and opens no card, so the first run (every note
  the account already has, the last 30 days on the free plan) is silent. A new note still becomes
  a feed inbox event through feeds.submit, exactly as before; the feed item then names the stored
  episode so the run that looks for his action items reads the stored note.
- The graph learns from a note once, when its summary exists (or six hours after it was first seen
  when no summary came): the summary and his notes, labelled owner only. The graph cannot change
  an episode it was given, so later edits change the stored note, which is what is read back.
- Patient data never enters: a note matching the patient-data pattern is not stored at all.

No token is read, printed or logged here; the connection's sign-in is gate/mcphttp.py's.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SERVER = "granola"
SOURCE = "meetings"                      # the feed source whose poll runs the sync
LIST_TOOL = f"mcp__{SERVER}__search_meetings"
READ_TOOL = f"mcp__{SERVER}__get_meetings"
TRANSCRIPT_TOOL = f"mcp__{SERVER}__get_meeting_transcript"
TOOLS = (LIST_TOOL, READ_TOOL, TRANSCRIPT_TOOL)
LOGO = "granola.ai"                      # the organisation whose logo marks a meeting episode on the console

CALL_TIMEOUT = 90.0
SYNC_TIMEOUT = 300.0
LIST_PAGE = 100
MAX_PAGES = 20
READ_BATCH = 4                           # notes per get_meetings call (the answer has a size budget)
OVERLAP_S = 86400.0                      # each look re-lists the last day's changes; unchanged notes cost nothing
EPOCH_ISO = "2000-01-01T00:00:00Z"       # the first look: everything the account can read
SETTLE_S = 6 * 3600.0                    # a note with no summary is given to the graph after this long
TRANSCRIPT_RETRY_S = 86400.0             # after a refusal, transcripts are not asked for again for a day
TRANSCRIPT_PAGE = 40000
TRANSCRIPT_MAX_PAGES = 200

SCHEMA = """
CREATE TABLE IF NOT EXISTS meeting_notes (
  note_id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  held_at REAL NOT NULL,
  ends_at REAL,
  attendees TEXT NOT NULL,
  summary TEXT NOT NULL,
  private_notes TEXT NOT NULL,
  context TEXT NOT NULL,
  transcript TEXT,
  url TEXT NOT NULL,
  search TEXT NOT NULL,
  digest TEXT NOT NULL,
  remote_updated TEXT NOT NULL,
  first_seen REAL NOT NULL,
  updated_at REAL NOT NULL,
  graph_at REAL
);
CREATE INDEX IF NOT EXISTS idx_meeting_notes_held ON meeting_notes(held_at);
CREATE TABLE IF NOT EXISTS meeting_notes_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""
SCHEMA_PG = SCHEMA.replace(" REAL", " DOUBLE PRECISION")
_COLS = ("note_id, title, held_at, ends_at, attendees, summary, private_notes, context, transcript, url, "
         "digest, remote_updated, first_seen, updated_at, graph_at")
_ID = re.compile(r"[A-Za-z0-9_-]{4,80}")

Caller = Callable[[str, dict], Awaitable[str]]


# ---- the table ------------------------------------------------------------------------------------------------------
def ensure(store: Any) -> bool:
    if store is None:
        return False
    if getattr(store, "_meeting_notes_ready", False):
        return True
    try:
        with store._lock:
            store._db.executescript(SCHEMA_PG if getattr(store, "_is_pg", False) else SCHEMA)
            store._db.commit()
        store._meeting_notes_ready = True
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[meetings] the notes table could not be made (%s)", type(exc).__name__)
        return False


def _all(store: Any, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    with store._lock:
        return [dict(r) for r in store._db.execute(sql, tuple(params)).fetchall()]


def state_get(store: Any, key: str) -> str:
    rows = _all(store, "SELECT value FROM meeting_notes_state WHERE key=?", (key,))
    return str(rows[0]["value"]) if rows else ""


def state_set(store: Any, key: str, value: Any) -> None:
    with store._lock:
        store._db.execute("INSERT INTO meeting_notes_state(key,value) VALUES(?,?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
        store._db.commit()


def get(store: Any, note_id: str) -> Optional[Dict[str, Any]]:
    if not ensure(store) or not _ID.fullmatch(str(note_id or "")):
        return None
    rows = _all(store, f"SELECT {_COLS} FROM meeting_notes WHERE note_id=?", (str(note_id),))
    return rows[0] if rows else None


def find(store: Any, *, words: List[str] = (), person: str = "", since: Optional[float] = None,
         until: Optional[float] = None, before: Optional[float] = None, limit: int = 30,
         shared: bool = False) -> List[Dict[str, Any]]:
    """Stored notes, newest meeting first: every word appears somewhere in the note; `person` is among
    the people who attended. shared: only notes shared as a link in a chat (sharednotes.py)."""
    if not ensure(store):
        return []
    where, params = ["1=1"], []
    if shared:
        from . import sharednotes
        if not sharednotes.ensure(store):
            return []
        where.append("note_id IN (SELECT note_id FROM shared_note_links WHERE note_id IS NOT NULL)")
    for w in list(words or [])[:8]:
        where.append("search LIKE ?")
        params.append(f"%{str(w).lower()}%")
    if person:
        where.append("LOWER(attendees) LIKE ?")
        params.append(f"%{person.lower()}%")
    for clause, value in (("held_at >= ?", since), ("held_at < ?", until), ("held_at < ?", before)):
        if value is not None:
            where.append(clause)
            params.append(float(value))
    params.append(int(limit))
    return _all(store, f"SELECT {_COLS} FROM meeting_notes WHERE {' AND '.join(where)} "
                       "ORDER BY held_at DESC, note_id DESC LIMIT ?", tuple(params))


def count(store: Any) -> int:
    return int(_all(store, "SELECT COUNT(*) AS n FROM meeting_notes")[0]["n"]) if ensure(store) else 0


# ---- reading Granola's answers ----------------------------------------------------------------------------------------
_ATTR = re.compile(r'([A-Za-z_][\w-]*)="([^"]*)"')
_MEETING = re.compile(r"<meeting\s([^>]*?)(?:/>|>(.*?)</meeting>)", re.S)
_NEXT = re.compile(r'<pagination\b[^>]*\bnext_cursor="([^"]+)"')


def _attrs(raw: str) -> Dict[str, str]:
    return {k: html.unescape(v) for k, v in _ATTR.findall(raw or "")}


def _section(body: str, tag: str) -> str:
    m = re.search(rf"<{tag}(?:\s[^>]*)?>(.*?)</{tag}>", body or "", re.S)
    return html.unescape(m.group(1)).strip("\n").rstrip() if m else ""


def _epoch(value: Any) -> float:
    try:
        d = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        return d.replace(tzinfo=d.tzinfo or timezone.utc).timestamp()
    except (ValueError, TypeError, OverflowError):
        return 0.0


def people(text: str) -> List[str]:
    """Granola's participant line as one entry per person, as Granola names them."""
    flat = " ".join(str(text or "").split())
    out = []
    for part in re.split(r",\s+(?![^()]*\))", flat):
        part = re.sub(r"\s*\(note creator\)", "", part).strip(" ,")
        if part:
            out.append(part)
    return list(dict.fromkeys(out))


def listed(raw: str) -> List[Dict[str, str]]:
    """search_meetings' answer as rows (id, title, meeting_at, updated_at). An answer that is not
    Granola's listing raises, so a broken read is a failed poll and never an empty account."""
    if "<meetings_data" not in str(raw or ""):
        raise ValueError("unrecognized meetings listing")
    data = str(raw).split("<meetings_data", 1)[1]
    return [a for a in (_attrs(m.group(1)) for m in _MEETING.finditer(data)) if a.get("id")]


def next_cursor(raw: str) -> str:
    m = _NEXT.search(str(raw or ""))
    return html.unescape(m.group(1)) if m else ""


def parsed(raw: str) -> List[Dict[str, Any]]:
    """get_meetings' answer as notes, each whole."""
    if "<meetings_data" not in str(raw or ""):
        raise ValueError("unrecognized meetings answer")
    out = []
    for m in _MEETING.finditer(str(raw).split("<meetings_data", 1)[1]):
        a, body = _attrs(m.group(1)), m.group(2) or ""
        if not a.get("id"):
            continue
        held = _epoch(a.get("meeting_at")) or _epoch(a.get("created_at"))
        out.append({
            "note_id": a["id"], "title": " ".join(str(a.get("title") or "").split()) or "Untitled meeting",
            "held_at": held, "ends_at": _epoch(a.get("ends_at")) or None,
            "attendees": people(_section(body, "known_participants")),
            "summary": _section(body, "summary"), "private_notes": _section(body, "private_notes"),
            "context": _section(body, "context_for_agents"),
            "url": re.sub(r"[?&]utm_source=[^&#]*", "", str(a.get("url") or "")),
            "remote_updated": str(a.get("updated_at") or ""), "transcript": None,
        })
    return out


def transcript_page(raw: str) -> Optional[Dict[str, Any]]:
    """One page of a transcript answer ({"text", "next"}), or None when it is refused, missing or in a
    shape this code does not know. None always means: store the note without a transcript."""
    text = str(raw or "").strip()
    if not text.startswith(("{", "[")):
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if isinstance(data, dict) and isinstance(data.get("meetings"), list) and data["meetings"]:
        data = data["meetings"][0]
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict) or not isinstance(data.get("transcript"), str) or not data["transcript"]:
        return None
    more = data.get("next_offset") if data.get("truncated") else None
    if data.get("truncated") and not isinstance(more, int):
        return None
    return {"text": data["transcript"], "next": more}


# ---- the note as text ---------------------------------------------------------------------------------------------------
def _when(ts: float) -> str:
    from . import episodes
    return episodes.when_text(ts)


def body(note: Dict[str, Any]) -> str:
    """The note as a person reads it, whole: title, when, who, the link, then each part under its name."""
    attendees = note.get("attendees") or []
    if isinstance(attendees, str):
        attendees = json.loads(attendees or "[]")
    lines = [str(note.get("title") or ""), "Held " + _when(float(note.get("held_at") or 0))]
    if attendees:
        lines.append("Attendees: " + "; ".join(attendees))
    if note.get("url"):
        lines.append("Note: " + str(note["url"]))
    parts = ["\n".join(lines)]
    if not any(str(note.get(k) or "").strip() for k in ("summary", "private_notes", "transcript")):
        parts.append("Granola has not written a summary for this meeting yet, and there are no notes.")
    for name, key in (("Summary", "summary"), ("My notes", "private_notes"), ("Transcript", "transcript"),
                      ("Background from Granola (who the people and projects are, not what was said)", "context")):
        value = str(note.get(key) or "").strip("\n")
        if value.strip():
            parts.append(f"{name}\n{value}")
    return "\n\n".join(parts)


def _digest(note: Dict[str, Any]) -> str:
    keep = [note.get(k) for k in ("title", "held_at", "ends_at", "attendees", "summary", "private_notes",
                                  "context", "transcript", "url")]
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()


def excluded(note: Dict[str, Any]) -> bool:
    """A note that may concern patient data is never stored."""
    from .. import accountledger
    try:
        return bool(accountledger.excluded(body(note)))
    except Exception:  # noqa: BLE001 - when the rule cannot be read, the note stays out
        return True


def upsert(store: Any, note: Dict[str, Any], now: float) -> str:
    """Store one note under its id: "new", "changed" (the same row, updated) or "same"."""
    old = get(store, note["note_id"])
    if note.get("transcript") is None and old and old.get("transcript"):
        note = dict(note, transcript=old["transcript"])      # a transcript once read is kept
    digest = _digest(note)
    if old and old["digest"] == digest:
        if old["remote_updated"] != note["remote_updated"]:
            with store._lock:
                store._db.execute("UPDATE meeting_notes SET remote_updated=? WHERE note_id=?",
                                  (note["remote_updated"], note["note_id"]))
                store._db.commit()
        return "same"
    text = body(note)
    values = (note["title"], float(note["held_at"] or now), note.get("ends_at"),
              json.dumps(note.get("attendees") or [], ensure_ascii=False), note.get("summary") or "",
              note.get("private_notes") or "", note.get("context") or "", note.get("transcript"),
              note.get("url") or "", text.lower(), digest, note.get("remote_updated") or "", now)
    with store._lock:
        if old:
            store._db.execute(
                "UPDATE meeting_notes SET title=?, held_at=?, ends_at=?, attendees=?, summary=?, private_notes=?, "
                "context=?, transcript=?, url=?, search=?, digest=?, remote_updated=?, updated_at=? WHERE note_id=?",
                values + (note["note_id"],))
        else:
            store._db.execute(
                "INSERT INTO meeting_notes(title, held_at, ends_at, attendees, summary, private_notes, context, "
                "transcript, url, search, digest, remote_updated, updated_at, note_id, first_seen) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(note_id) DO NOTHING",
                values + (note["note_id"], now))
        store._db.commit()
    return "changed" if old else "new"


# ---- the graph learns from a note once ------------------------------------------------------------------------------------
def graph_payload(row: Dict[str, Any], shared: bool = False) -> Dict[str, Any]:
    """shared: the note was shared as a link in a chat (sharednotes.py), so its readers are also the readers of
    those chats (brainaccess.note_readable); the label says so."""
    from . import brainaccess, graphmem, mempointer
    note = dict(row, transcript=None, context="")
    at = datetime.fromtimestamp(float(row.get("held_at") or time.time()), tz=timezone.utc).isoformat()
    # The graph learns from the whole note; the episode keeps a pointer to it (the meeting_notes row, the service).
    return {"group_id": graphmem.SHARED_GROUP, "messages": [mempointer.attach({
        "name": f"granola-{row['note_id']}", "content": body(note), "timestamp": at, "role_type": "user",
        "role": "Meeting notes", "source_description": "Granola meeting notes; " + brainaccess.label_text(
            "owner and the readers of the chats it was shared in" if shared else "owner"),
    }, "granola", pointer_of(row))]}


def pointer_of(row: Dict[str, Any]) -> Any:
    """Where one stored note lives (gate/mempointer.py): its id, link, when it was held, who attended, its title and
    the first sentences of its summary."""
    from . import mempointer
    attendees = row.get("attendees") or []
    if isinstance(attendees, str):
        try:
            attendees = json.loads(attendees or "[]")
        except ValueError:
            attendees = []
    title = " ".join(str(row.get("title") or "").split())
    return mempointer.build(
        "meetings", ids={"note": row["note_id"]}, link=str(row.get("url") or ""), at=float(row.get("held_at") or 0) or None,
        who=list(attendees), title=title,
        gist=mempointer.gist_of(row.get("summary") or row.get("private_notes") or "", title=title))


def _graph_on() -> bool:
    from . import graphmem
    try:
        return graphmem.enabled() and graphmem.backend() != graphmem.TEAM_BRAIN and not graphmem._local()
    except Exception:  # noqa: BLE001
        return False


async def to_graph(store: Any, now: float, post: Optional[Callable[[dict], bool]] = None) -> int:
    if post is None:
        if not _graph_on():
            return 0
        from . import graphmem
        post = graphmem.write_now
    sent = 0
    for row in _all(store, f"SELECT {_COLS} FROM meeting_notes WHERE graph_at IS NULL ORDER BY held_at ASC LIMIT 20"):
        settled = bool(str(row["summary"]).strip()) or (
            now - float(row["first_seen"]) >= SETTLE_S and bool(str(row["private_notes"]).strip()))
        if not settled:
            continue
        from . import graphmem, sharednotes
        if graphmem.is_pending(f"granola-{row['note_id']}"):
            continue                    # accepted, waiting to be confirmed as learned (graphmem.confirm_pending)
        shared = bool(sharednotes.shares_of(store, row["note_id"]))
        payload = graph_payload(row, shared)
        # Marked as in the graph once it is learned (at once where the graph cannot be asked, as before).
        mark = {"kind": "note", "id": row["note_id"]}
        ok = await asyncio.to_thread(post, payload)
        if ok:
            graphmem.accepted(payload, mark, store=store)
        if not ok:
            break                       # the graph is not taking writes now; the next look tries again
        sent += 1
    return sent


# ---- the look ---------------------------------------------------------------------------------------------------------------
async def _call(tool: str, args: dict) -> str:
    """One read of the Granola connection, through the gateway's own warm connection."""
    if tool not in TOOLS:
        raise ValueError("not a meeting notes read tool")
    import os
    if os.getenv("PYTEST_CURRENT_TEST") and (os.getenv("MEETING_NOTES_TESTS_MAY_CONNECT") or "") != "1":
        raise RuntimeError("no live Granola during tests")      # a test answers Granola itself
    from . import jevagent
    from .executor import _USER_MCP_SERVERS
    async with jevagent.ToolBox(None, _USER_MCP_SERVERS) as box:
        return str(await asyncio.wait_for(box.call(tool, args), CALL_TIMEOUT))


async def transcript(store: Any, note_id: str, now: float, call: Caller) -> Optional[str]:
    """The note's transcript whole, or None. Never raises: a plan that refuses transcripts, an error
    or an unknown answer all mean the note is stored without one."""
    try:
        refused = float(state_get(store, "transcript_refused_at") or 0)
    except ValueError:
        refused = 0.0
    if refused and now - refused < TRANSCRIPT_RETRY_S:
        return None
    parts, offset = [], 0
    try:
        for _ in range(TRANSCRIPT_MAX_PAGES):
            page = transcript_page(await call(TRANSCRIPT_TOOL, {"meeting_id": note_id, "offset": offset,
                                                                "max_chars": TRANSCRIPT_PAGE}))
            if page is None:
                raise LookupError("no transcript")
            parts.append(page["text"])
            if page["next"] is None:
                return "".join(parts)
            if page["next"] <= offset:
                raise LookupError("transcript did not advance")
            offset = page["next"]
        raise LookupError("transcript too long to read whole")
    except Exception as exc:  # noqa: BLE001 - a transcript is extra; the note is stored either way
        state_set(store, "transcript_refused_at", now)
        logger.info("[meetings] no transcript (%s); notes are stored without one", type(exc).__name__)
        return None


async def sync(store: Any, now: Optional[float] = None, call: Optional[Caller] = None, *,
               also: List[str] = (), post: Optional[Callable[[dict], bool]] = None) -> Dict[str, int]:
    """Bring the stored notes up to date with Granola: every note changed since the last look (the
    first look: every note the account can read) is read whole and stored under its id. `also` names
    notes that must be stored whatever the listing says (the feed's own items). Sends nothing.
    A failed read raises, so the feed poll that called it fails and is tried again."""
    now = time.time() if now is None else now
    call = call or _call
    counts = {"listed": 0, "new": 0, "changed": 0, "same": 0, "excluded": 0, "missing": 0, "graph": 0}
    if not ensure(store):
        raise RuntimeError("meeting notes table unavailable")
    try:
        cursor = float(state_get(store, "cursor") or 0)
    except ValueError:
        cursor = 0.0
    since = datetime.fromtimestamp(cursor - OVERLAP_S, timezone.utc).isoformat() if cursor else EPOCH_ISO
    rows: Dict[str, Dict[str, str]] = {}
    args: Dict[str, Any] = {"updated_after": since, "attended_only": True, "limit": LIST_PAGE, "max_participants": 0}
    for _ in range(MAX_PAGES):
        raw = await call(LIST_TOOL, args)
        for r in listed(raw):
            rows[r["id"]] = r
        nxt = next_cursor(raw)
        if not nxt:
            break
        args = {"cursor": nxt}
    counts["listed"] = len(rows)
    known = {r["note_id"]: r["remote_updated"] for r in _all(store, "SELECT note_id, remote_updated FROM meeting_notes")}
    skipped = set(json.loads(state_get(store, "excluded") or "[]"))
    want = [i for i, r in rows.items() if known.get(i) != str(r.get("updated_at") or "") and i not in skipped]
    want += [i for i in also if _ID.fullmatch(str(i)) and i not in known and i not in rows and i not in skipped]
    want = list(dict.fromkeys(want))
    queue, alone = [want[i:i + READ_BATCH] for i in range(0, len(want), READ_BATCH)], set()
    while queue:
        batch = queue.pop(0)
        notes = {n["note_id"]: n for n in parsed(await call(READ_TOOL, {"meeting_ids": batch}))}
        for nid in batch:
            note = notes.get(nid)
            if note is None:
                # The answer has a size budget: a note left out of a batch is asked for alone, once.
                if len(batch) > 1 and nid not in alone:
                    alone.add(nid)
                    queue.append([nid])
                else:
                    counts["missing"] += 1
                continue
            if excluded(note):
                skipped.add(nid)
                counts["excluded"] += 1
                continue
            note["transcript"] = await transcript(store, nid, now, call)
            counts[upsert(store, note, now)] += 1
    state_set(store, "excluded", json.dumps(sorted(skipped)))
    if not counts["missing"]:
        state_set(store, "cursor", now)
    try:
        counts["graph"] = await to_graph(store, now, post)
    except Exception as exc:  # noqa: BLE001 - the graph is extra; the notes are stored
        logger.info("[meetings] graph write skipped (%s)", type(exc).__name__)
    if counts["new"] or counts["changed"] or counts["missing"] or counts["excluded"]:
        logger.info("[meetings] notes: %d listed, %d new, %d changed, %d not returned, %d left out",
                    counts["listed"], counts["new"], counts["changed"], counts["missing"], counts["excluded"])
    return counts


# ---- next steps, found by code ----------------------------------------------------------------------------------------
NEXT_HEADINGS = frozenset({"next steps", "action items", "actions", "follow ups", "to dos", "todos"})
NEXT_MAX_LINES = 12
NEXT_MAX_CHARS = 200
_MD_HEAD = re.compile(r"^\s{0,3}#{1,6}\s+(?P<t>.+?)\s*#*\s*$")
_BOLD_LINE = re.compile(r"^\s*(?:\*\*|__)(?P<t>.+?)(?:\*\*|__)\s*:?\s*$")
_BULLET = re.compile(r"^\s*(?:[-*\u2022\u25cf\u25e6+]|\d{1,2}[.)])\s+(?:\[[ xX]?\]\s*)?")


def _heading_text(line: str) -> str:
    """The words of a heading line (a # heading or a line that is all bold), "" for any other line."""
    m = _MD_HEAD.match(line) or _BOLD_LINE.match(line)
    return m.group("t") if m else ""


def _plain(words: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(words or "").lower()).split())


def next_step_lines(text: str) -> List[Tuple[str, bool]]:
    """The lines of a note's next-steps section, each with whether it is a detail line: under a heading (or a line
    that is all bold) reading, ignoring case and punctuation, next steps, action items, actions, follow ups,
    follow-ups, to dos or todos; its list items or lines up to the next heading or a blank-line gap (blank lines
    straight under the heading are skipped); at most 12 lines of at most 200 characters. When the section has
    bulleted lines, a line without a bullet that follows another line is the detail of the step above it (a step is
    often a bullet line and a plain line of detail under it); a section with no bullets has one step per line.
    No such section: []."""
    lines = str(text or "").splitlines()
    for i, line in enumerate(lines):
        head = _heading_text(line) or (line.strip().rstrip(":") if line.strip().endswith(":") else "")
        if _plain(head) not in NEXT_HEADINGS:
            continue
        out: List[Tuple[str, bool]] = []
        for nxt in lines[i + 1:]:
            if not nxt.strip():
                if out:
                    break
                continue
            if _heading_text(nxt):
                break
            item = _BULLET.sub("", nxt).strip()
            item = re.sub(r"\s+", " ", item.replace("**", "").replace("__", ""))
            if item:
                out.append((item[:NEXT_MAX_CHARS], bool(_BULLET.match(nxt))))
            if len(out) >= NEXT_MAX_LINES:
                break
        bulleted = any(b for _, b in out)
        return [(t, bulleted and not b and n > 0) for n, (t, b) in enumerate(out)]
    return []


def next_steps(text: str) -> List[str]:
    """The lines of a note's next-steps section (next_step_lines, without the detail marks)."""
    return [t for t, _ in next_step_lines(text)]


# -- whose a next step is ----------------------------------------------------------------------------------------
# A step names who does it in one of three ways: it starts with a name ("Priya: ...", "Priya to ...", "Priya will
# ..."), it ends with a parenthetical of names ("... (Sam)", "(Sam, Priya)", "(Priya & Sam)"), or it holds
# "(owner: <name>)" or "@<name>". A bare name anywhere else ("Send the files to Sam") is the receiver, not the doer.
_NOT_NAMES = frozenset("""
monday tuesday wednesday thursday friday saturday sunday january february march april may june july august
september october november december today tomorrow tbd asap eod eow optional urgent draft done high low medium
note notes next action actions todo todos owner owners deadline due blocked pending open context update updates
question questions decision decisions risk risks follow followup someone somebody anyone everyone everybody team
all both we i he she they it who this that these those the a an and or but if when then also still
send share add check review confirm schedule set book get make prepare draft call email ping move put sync
submit follow reach ask find look talk meet discuss circulate update create build write finalize finalise
approve sign collect gather arrange organize organise plan provide request resend revise fix test list log
""".split())
_PAREN_END = re.compile(r"\(([^()]*)\)[\s.]*$")
_PAREN_SPLIT = re.compile(r"\s*(?:,|&|\+|/|\band\b)\s*", re.I)
_NAME_TOKEN = re.compile(r"^[A-Z][A-Za-z'\u2019.\-]*(?: [A-Z][A-Za-z'\u2019.\-]*){0,2}$")
_LEAD_NAME = re.compile(r"^(?P<n>[A-Z][A-Za-z'\u2019\-]*(?: [A-Z][A-Za-z'\u2019\-]*){0,2})"
                        r"(?:\s*:|\s+[-\u2013\u2014]\s|\s+to\s|\s+will\s)")


def _his_names(first: str, full: str) -> List[str]:
    return sorted({w.strip() for w in (first, full) if w and w.strip().lower() not in ("the owner", "")},
                  key=len, reverse=True)


def _paren_names(line: str) -> List[str]:
    """The tokens of a parenthetical that ends the line ("(Sam, Priya)", "(owner: Sam)"), else []."""
    m = _PAREN_END.search(str(line).strip())
    if not m:
        return []
    inner = re.sub(r"^\s*owner\s*:\s*", "", m.group(1), flags=re.I)
    return [t.strip() for t in _PAREN_SPLIT.split(inner) if t.strip()]


def _looks_like_name(token: str) -> bool:
    words = token.split()
    return (bool(_NAME_TOKEN.match(token)) and not (len(token) > 1 and token.isupper())
            and words[0].lower() not in _NOT_NAMES)


def _could_be_him(name: str, first: str, full: str) -> bool:
    low = name.lower().strip()
    mine = [n.lower() for n in _his_names(first, full)]
    return low in mine or (bool(first) and first.strip().lower() not in ("the owner", "")
                           and low.split()[0] == first.strip().lower())


def is_his(line: str, first: str = "", full: str = "") -> bool:
    """Whether a next-step line names him as the one to act, ignoring case: it starts with his first or full name
    followed by a colon, a dash, " to " or " will "; or it starts with "you " or "You:"; or it ends with a
    parenthetical that names him (his first or full name, alone or among names separated by commas, "and", "&", "+"
    or "/": "(Sam)", "(Sam, Priya)", "(Priya & Sam)"; a trailing period or spaces after the ")" are fine); or it
    holds "(owner: <his name>)" or "@<his first name>". A bare name at the end of a line is the receiver, not the
    doer, and a name elsewhere in a line does not make it his."""
    names = _his_names(first, full)
    pat = "|".join(re.escape(n) for n in names)
    rules = [r"^you(?:\s|:)"]
    if names:
        rules.append(rf"^(?:{pat})(?:\s*:|\s+[-\u2013\u2014]\s|\s*[\u2013\u2014]|\s+to\s|\s+will\s)")
        rules.append(rf"\(\s*owner\s*:\s*(?:{pat})\s*\)")
    if first and first.strip().lower() not in ("the owner", ""):
        rules.append(rf"(?<![A-Za-z0-9._%+-])@{re.escape(first.strip())}(?![A-Za-z0-9_]|\.[A-Za-z])")
    text = str(line).strip()
    if re.search("|".join(f"(?:{r})" for r in rules), text, re.I):
        return True
    mine = {n.lower() for n in names}
    return any(t.lower() in mine for t in _paren_names(text))


def is_someone_elses(line: str, first: str = "", full: str = "") -> bool:
    """Whether a next-step line is explicitly someone else's: it ends with a parenthetical of names none of which
    is, or could be, his, or it starts with another person's name (a capitalised name that is not a common verb or
    label) followed by a colon, a dash, " to " or " will ". A line that is his is never someone else's."""
    text = str(line).strip()
    if is_his(text, first, full):
        return False
    tokens = _paren_names(text)
    if tokens and all(_looks_like_name(t) and not _could_be_him(t, first, full) for t in tokens):
        return True
    m = _LEAD_NAME.match(text)
    return bool(m and _looks_like_name(m.group("n")) and not _could_be_him(m.group("n"), first, full))


def _roles(lines: List[str], details: Optional[List[bool]], first: str, full: str) -> List[str]:
    """Each line's role: "his", "other" or "none" (names nobody); a detail line has the role of the step above it."""
    out: List[str] = []
    for n, line in enumerate(lines or []):
        if details and n < len(details) and details[n] and out:
            out.append(out[-1])
        else:
            out.append("his" if is_his(line, first, full) else
                       "other" if is_someone_elses(line, first, full) else "none")
    return out


def own_steps(lines: List[str], first: str = "", full: str = "", details: Optional[List[bool]] = None) -> List[str]:
    """The next-step lines that are his to do, in their order (is_his); a detail line that follows a step of his
    (`details`: which lines are details) is carried with it."""
    return [str(l) for l, r in zip(lines or [], _roles(lines, details, first, full)) if r == "his"]


def unassigned_steps(lines: List[str], first: str = "", full: str = "", details: Optional[List[bool]] = None) -> List[str]:
    """The steps that name nobody as the doer (neither his nor explicitly someone else's), with their detail lines."""
    return [str(l) for l, r in zip(lines or [], _roles(lines, details, first, full)) if r == "none"]


def is_note_source(source: str) -> bool:
    """Whether a feed source is meeting notes: his Granola notes (`meetings`) or any watched source whose spec
    says it carries meeting notes (feedspecs.Spec.meeting_notes). The one place that says so."""
    if source == SOURCE:
        return True
    from . import feedspecs
    spec = feedspecs.by_name().get(str(source))
    return bool(spec and spec.meeting_notes)


def note_id_of(item: Dict[str, Any]) -> str:
    """The Granola note a `meetings` feed item is about (its key is "meetings:<note id>")."""
    key = str(item.get("key") or "")
    nid = key.split(":", 1)[1] if key.startswith(SOURCE + ":") else ""
    return nid if _ID.fullmatch(nid) else ""


async def on_poll(store: Any, items: List[Dict[str, Any]], now: float, call: Optional[Caller] = None) -> Dict[str, int]:
    """Run by the `meetings` feed poll after it listed the recent notes and before anything is
    submitted: store what changed, then name the stored episode on each feed item, so the run that
    reads a new note for his action items reads the stored note."""
    ids = [i for i in (note_id_of(it) for it in items) if i]
    counts = await asyncio.wait_for(sync(store, now, call, also=ids), SYNC_TIMEOUT)
    for it in items:
        nid = note_id_of(it)
        if nid and get(store, nid):
            it["episode"] = f"n-{nid}"
    return counts
