"""What is coming up for Aaron, read in code for the suggestion pass (gate/suggestions.py).

Aaron, 2026-12-04, on the suggestions: "the suggesting tasks algorithm doesn't seem great
candidly". They looked only backwards, at requests that had failed. This module gives the
pass something to look forward to: his Stern calendar for the next day and a half, unread
mail in his Stern inbox, coursework due on Brightspace in the next few days, and what his
own Claude Code sessions are doing (most of his work happens there, so something already
in hand there is not worth offering).

Read only, and only through READ_TOOLS: each source is one fixed read call made in code
with fixed arguments, never a model choosing tools. A source whose system Blatbot cannot
reach right now (scopes.available_systems) is skipped, and one that fails or is slow
gives nothing rather than holding the pass up.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

TZ = ZoneInfo("America/New_York")
CALENDAR_HOURS = 36
DUE_DAYS = 4
MAIL_QUERY = ("in:inbox is:unread newer_than:3d -from:me -category:promotions -category:social "
              "-category:updates -category:forums")
SOURCE_TIMEOUT_S = 45.0
MAX_EVENTS = 12
MAX_MAIL = 8
MAX_DUE = 10
MAX_SESSION_CHARS = 1800

# The only tools this module ever calls. All read.
READ_TOOLS = frozenset({
    "mcp__stern-drive__get_events",
    "mcp__stern-drive__search_gmail_messages",
    "mcp__brightspace__bs_whats_due",
})

BLOCK_CALENDAR = f"Aaron's Stern calendar, next {CALENDAR_HOURS} hours"
BLOCK_MAIL = "unread mail in Aaron's Stern inbox, last 3 days"
BLOCK_DUE = f"coursework due on Brightspace, next {DUE_DAYS} days"
BLOCK_SESSIONS = "what Aaron is doing himself in Claude Code (already in hand; do not offer these)"


async def call(tool: str, args: Dict[str, Any]) -> str:
    """One read call to an outside tool server from the shared warm pool."""
    if tool not in READ_TOOLS:
        raise ValueError(f"{tool} is not a read the suggestion pass may make")
    from . import jevagent
    from .executor import _USER_MCP_SERVERS
    async with jevagent.ToolBox(None, _USER_MCP_SERVERS) as box:
        return str(await box.call(tool, args))


def _local(ts: datetime) -> datetime:
    return ts.astimezone(TZ)


def _when(at: datetime, now: datetime) -> str:
    """'Fri 11:00am (in 10h)'."""
    at = _local(at)
    clock = at.strftime("%-I:%M%p").lower().replace(":00", "")
    secs = (at - now).total_seconds()
    if secs < 0:
        rel = "now" if secs > -3600 else "started"
    elif secs < 3600:
        rel = f"in {int(secs // 60)}m"
    elif secs < 86400 * 2:
        rel = f"in {int(secs // 3600)}h"
    else:
        rel = f"in {int(secs // 86400)}d"
    return f"{at.strftime('%a')} {clock} ({rel})"


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "..."


# -- calendar ----------------------------------------------------------------------

_EVENT_RE = re.compile(r'^- "(?P<title>.*)" \(Starts: (?P<start>[^ ,\[]+)(?: \[[^\]]*\])?, Ends: (?P<end>[^ ,\[)]+)')
_FIELD_RE = re.compile(r"^  (?P<key>[A-Z][A-Za-z ]+): ?(?P<val>.*)$")
_URL_RE = re.compile(r"https?://\S+")


def _parse_ts(value: str) -> Optional[datetime]:
    try:
        if len(value) == 10:     # an all-day event: a date
            return datetime.fromisoformat(value).replace(tzinfo=TZ)
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_events(text: str, owner: str = "") -> List[Dict[str, Any]]:
    """The events in a get_events answer: title, start, end, all_day, attendees, description,
    and whether Aaron has not answered the invite."""
    events: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    key = ""
    for line in (text or "").splitlines():
        m = _EVENT_RE.match(line)
        if m:
            start, end = _parse_ts(m.group("start")), _parse_ts(m.group("end"))
            cur = {"title": m.group("title"), "start": start, "end": end, "all_day": len(m.group("start")) == 10,
                   "attendees": [], "description": "", "unanswered": False}
            if start is not None:
                events.append(cur)
            key = ""
            continue
        if cur is None:
            continue
        f = _FIELD_RE.match(line)
        if f:
            key, val = f.group("key").strip().lower(), f.group("val").strip()
            if key == "attendees":
                cur["attendees"] = [a.strip() for a in val.split(",") if a.strip()]
            elif key == "description":
                cur["description"] = val
            elif key == "attendee details" and owner and val.lower().startswith(owner.lower()):
                cur["unanswered"] = "needsaction" in val.lower()
            continue
        if key == "description" and line.strip():
            cur["description"] = f"{cur['description']} {line.strip()}".strip()
        elif key == "attendee details" and owner and line.strip().lower().startswith(owner.lower()):
            cur["unanswered"] = "needsaction" in line.lower()
    return events


async def calendar(now: float) -> List[str]:
    from .scopes import OWNER_ACCOUNT
    start = datetime.fromtimestamp(now, timezone.utc)
    text = await call("mcp__stern-drive__get_events", {
        "user_google_email": OWNER_ACCOUNT, "time_min": start.isoformat(),
        "time_max": (start + timedelta(hours=CALENDAR_HOURS)).isoformat(), "max_results": MAX_EVENTS,
        "detailed": True})
    here = datetime.fromtimestamp(now, TZ)
    out: List[str] = []
    for ev in parse_events(text, OWNER_ACCOUNT)[:MAX_EVENTS]:
        others = [a for a in ev["attendees"] if a.lower() != OWNER_ACCOUNT.lower()]
        when = (f"{_local(ev['start']).strftime('%a')} all day" if ev["all_day"] else _when(ev["start"], here))
        if not ev["all_day"] and ev["end"] is not None:
            when += f" for {int((ev['end'] - ev['start']).total_seconds() // 60)}m"
        line = f"{when}: {ev['title']}"
        if others:
            line += f"; with {', '.join(others[:6])}" + (f" and {len(others) - 6} more" if len(others) > 6 else "")
        if ev["unanswered"]:
            line += "; Aaron has not answered the invite"
        about = _clip(re.sub(r"\s*[A-Za-z ]{2,20}:\s*$", "", _URL_RE.sub("", ev["description"]).strip()), 160)
        if about:
            line += f"; about: {about}"
        out.append(line)
    return out


# -- mail --------------------------------------------------------------------------

_MAIL_FIELD_RE = re.compile(r"^\s*(?:[-*]\s*)?(From|Subject|Date|Snippet)\s*:\s*(.*)$", re.I)


def parse_mail(text: str) -> List[Dict[str, str]]:
    """Messages in a search_gmail_messages answer (with headers): from, subject, date, snippet."""
    out: List[Dict[str, str]] = []
    cur: Dict[str, str] = {}
    for line in (text or "").splitlines():
        m = _MAIL_FIELD_RE.match(line)
        if not m:
            if re.match(r"^\s*(?:\d+\.|Message ID|ID)\b", line, re.I) and cur.get("subject"):
                out.append(cur)
                cur = {}
            continue
        field = m.group(1).lower()
        if field in cur and cur.get("subject"):
            out.append(cur)
            cur = {}
        cur[field] = m.group(2).strip()
    if cur.get("subject"):
        out.append(cur)
    return out


async def inbox(now: float) -> List[str]:
    from .scopes import OWNER_ACCOUNT
    text = await call("mcp__stern-drive__search_gmail_messages", {
        "user_google_email": OWNER_ACCOUNT, "query": MAIL_QUERY, "page_size": MAX_MAIL, "include_headers": True})
    if text.strip().lower().startswith("no messages"):
        return []
    lines = []
    for msg in parse_mail(text)[:MAX_MAIL]:
        line = f"from {_clip(msg.get('from', ''), 70)}: {_clip(msg.get('subject', ''), 120)}"
        if msg.get("date"):
            line += f" ({_clip(msg['date'], 40)})"
        if msg.get("snippet"):
            line += f": {_clip(msg['snippet'], 140)}"
        lines.append(line)
    return lines


# -- coursework --------------------------------------------------------------------

async def due(now: float) -> List[str]:
    text = await call("mcp__brightspace__bs_whats_due", {"days_ahead": DUE_DAYS, "limit": 30})
    try:
        data = json.loads(text)
    except ValueError:
        return []
    items = ((data or {}).get("data") or {}).get("items") or []
    here = datetime.fromtimestamp(now, TZ)
    # The same item comes back from course content and from assignments; keep one, the one
    # that names its course.
    picked: Dict[Any, Dict[str, Any]] = {}
    for it in items:
        if it.get("date_completed") or it.get("is_exempt"):
            continue
        at = _parse_ts(str(it.get("due_date") or it.get("end_date") or ""))
        name = str(it.get("name") or "").strip()
        if at is None or not name:
            continue
        key = (name.lower(), at.isoformat())
        if key not in picked or (it.get("course_name") and not picked[key]["item"].get("course_name")):
            picked[key] = {"item": it, "at": at, "name": name}
    out: List[str] = []
    for p in sorted(picked.values(), key=lambda p: p["at"]):
        it = p["item"]
        course = str(it.get("course_name") or "").strip()
        kind = {"quiz": "quiz", "assignment": "assignment"}.get(str(it.get("source") or ""), "item")
        out.append(f"{p['name']} ({kind}{', ' + course if course else ''}) due {_when(p['at'], here)}")
    return out[:MAX_DUE]


# -- his own Claude Code sessions --------------------------------------------------

_SESSION_LINE_RE = re.compile(r"^\d+\. \[")


async def sessions(now: float) -> List[str]:
    """One line per session: machine, state, folder, when, and its title. The excerpts of what
    was asked and said are left out: the title is enough to know what is in hand, and an
    excerpt can carry something typed into a session that should not travel further."""
    from . import ccsessions
    text = await asyncio.to_thread(ccsessions.report, {"hours": 12}, now)
    out, used = [], 0
    for ln in text.splitlines():
        if not _SESSION_LINE_RE.match(ln.strip()):
            continue
        ln = re.sub(r" \| id [0-9a-f]+", "", ln.strip())
        if used + len(ln) > MAX_SESSION_CHARS:
            break
        out.append(ln)
        used += len(ln)
    return out


# -- all of it ---------------------------------------------------------------------

async def _guarded(name: str, coro: Any) -> List[str]:
    t0 = time.time()
    try:
        lines = await asyncio.wait_for(coro, SOURCE_TIMEOUT_S)
        logger.info("[lookahead] %s: %d line(s) in %.1fs", name, len(lines), time.time() - t0)
        return lines
    except Exception as exc:
        logger.info("[lookahead] %s unavailable: %s", name, str(exc)[:200])
        return []


async def gather(now: Optional[float] = None) -> Dict[str, List[str]]:
    """{block title: lines} for every source Blatbot can reach now, read at once."""
    now = time.time() if now is None else now
    try:
        from .scopes import available_systems
        systems = set(available_systems())
    except Exception:
        systems = set()
    jobs: Dict[str, Any] = {}
    if "aaron_stern" in systems:
        jobs[BLOCK_CALENDAR] = calendar(now)
        jobs[BLOCK_MAIL] = inbox(now)
    if "nyu_brightspace" in systems:
        jobs[BLOCK_DUE] = due(now)
    try:
        from . import ccsessions
        if "claude_sessions" in systems and ccsessions.enabled():
            jobs[BLOCK_SESSIONS] = sessions(now)
    except Exception:
        pass
    results = await asyncio.gather(*(_guarded(k, v) for k, v in jobs.items()))
    return dict(zip(jobs.keys(), results))
