"""Meeting links: the join link of each of the owner's meetings, sent to him a few minutes before it
starts. Deterministic code, no model anywhere.

How it works
- Every REFRESH_S the owner's calendars are read (the same accounts and read tools as the calendar
  feed: list_calendars, then get_events per calendar, detailed). Each timed, not cancelled event he
  has not declined (accepted, tentative, not answered, or his own) with a way to join online is a
  candidate, fired at start - MEETING_LINK_LEAD_MIN.
- The link: the event's own video link first (the calendar's conference entry point or Meet link,
  printed as "Meeting Link"), then a join link found in the location, then in the description.
  Only known join shapes count (Zoom, Teams, Meet, Webex, Whereby, GoTo, Jitsi, Chime, BlueJeans,
  Around, Skype), so a help, dial-in or "join instructions" page is never picked. No link, no
  reminder.
- One meeting on two calendars is one candidate: copies share the event id, and copies with
  different ids still share the start and the link.
- A tick every TICK_S looks at due candidates only. Before sending it reads that calendar again
  for that event: a cancelled or declined meeting is dropped, a moved one is rescheduled to its new
  time (and sent at once when the new time is already inside the lead). A meeting created or moved
  to start within the lead is sent on the refresh that first sees it.
- After a restart the first refresh runs at once; anything whose mark passed while the gateway was
  down and that started at most GRACE_S ago is sent then.
- Exactly once: a row in meeting_reminders (key = event id + start) is claimed before sending and
  never claimed twice; a copy on another calendar with the same start and link finds the row and is
  skipped. A crash between the claim and the send loses that one reminder rather than repeating it.

The message goes to the owner only, where his updates go (ownerroute.updates_channel, UPDATES_CHANNEL:
his Telegram chat with the bot, with one button that opens the link, or iMessage). Two lines: the title and the start time in
his timezone, then the raw link. MEETING_LINKS turns it off; an instance with no calendars of its
own (the team instance) never reads anything.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

from . import settings as _settings

logger = logging.getLogger(__name__)

TZ = ZoneInfo("America/New_York")
REFRESH_S = 120          # how often the calendars are read
TICK_S = 15              # how often due reminders are looked at (no reads unless one is due)
GRACE_S = 180            # a meeting that started at most this long ago still gets its link
HORIZON_S = 12 * 3600    # how far ahead each refresh looks
CALENDARS_TTL = 3600     # calendar lists are read at most this often
RETENTION = 30 * 86400
STALE_S = 2 * REFRESH_S + 60  # a re-read that fails falls back to a refresh no older than this

SCHEMA = """
CREATE TABLE IF NOT EXISTS meeting_reminders (
  key TEXT PRIMARY KEY,
  event_id TEXT NOT NULL,
  start_at REAL NOT NULL,
  link_digest TEXT NOT NULL,
  claim TEXT NOT NULL,
  state TEXT NOT NULL,
  created_at REAL NOT NULL,
  sent_at REAL
);
"""
SCHEMA_PG = SCHEMA.replace(" REAL", " DOUBLE PRECISION")


# ---------------------------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------------------------

def enabled() -> bool:
    return bool(_settings.get("MEETING_LINKS"))


def lead_s() -> float:
    try:
        minutes = float(_settings.get("MEETING_LINK_LEAD_MIN") or 5)
    except (TypeError, ValueError):
        minutes = 5.0
    return max(1.0, min(minutes, 60.0)) * 60


# ---------------------------------------------------------------------------------------------
# the join link
# ---------------------------------------------------------------------------------------------

# Join links by provider, in the order they are preferred when one text holds several. Each pattern
# is the joinable shape only (a meeting id or room), never a help, launch, dial-in or settings page.
PROVIDERS: Tuple[Tuple[str, re.Pattern], ...] = tuple((name, re.compile(rx, re.I)) for name, rx in (
    ("Meet", r"^https://meet\.google\.com/[a-z]{3,}-[a-z]{3,}-[a-z]{3,}(?:[/?#].*)?$"
             r"|^https://meet\.google\.com/lookup/[\w-]+"),
    ("Zoom", r"^https://(?:[\w-]+\.)*zoom(?:gov)?\.(?:us|com)/(?:j|w|wc/join|my|s)/[\w.-]+"),
    ("Teams", r"^https://teams\.(?:microsoft|live)\.com/(?:l/meetup-join/|meet/|join/)"
              r"|^https://teams\.cloud\.microsoft/(?:l/meetup-join/|meet/)"),
    ("Webex", r"^https://(?:[\w-]+\.)*webex\.com/(?:meet/|join/|[\w.-]+/j\.php|[\w.-]+/join|wbxmjs/joinservice/)"),
    ("Whereby", r"^https://(?:[\w-]+\.)?whereby\.com/[\w-]+"),
    ("GoTo", r"^https://(?:global\.gotomeeting\.com/join/\d+|meet\.goto\.com/\d+|app\.goto\.com/meeting/\d+)"),
    ("Jitsi", r"^https://meet\.jit\.si/[\w-]+"),
    ("Chime", r"^https://(?:app\.)?chime\.aws/\d+"),
    ("BlueJeans", r"^https://bluejeans\.com/\d+"),
    ("Around", r"^https://(?:meet\.)?around\.co/r/[\w-]+"),
    ("Skype", r"^https://join\.skype\.com/[\w-]+"),
))
# Pages that sit next to a join link in an invite and must never be picked even under a provider.
NOT_JOIN = re.compile(r"/(?:launch|meetings/\d+/invitations|u/|dialin|meetingOptions|signin|download)"
                      r"|support\.|help\.|aka\.ms|dialin\.", re.I)
_URL = re.compile(r"https?://[^\s<>\"'\]\)]+", re.I)
_TRAIL = ".,;:!?*"


def _clean_text(text: str) -> str:
    """An invite's HTML as text: hrefs kept as plain URLs, tags gone, entities decoded."""
    text = re.sub(r"""<a\s[^>]*href=["']([^"']+)["'][^>]*>""", r" \1 ", str(text or ""), flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return html.unescape(text)


def urls(text: str) -> List[str]:
    out = []
    for m in _URL.finditer(_clean_text(text)):
        u = m.group(0).rstrip(_TRAIL)
        if u not in out:
            out.append(u)
    return out


def provider(url: str) -> str:
    """The provider of a join link ("Zoom", "Meet", ...), or "" when the URL is not one."""
    u = str(url or "").strip()
    if not u.lower().startswith("https://") or NOT_JOIN.search(u):
        return ""
    for name, rx in PROVIDERS:
        if rx.search(u):
            return name
    return ""


def join_in(text: str) -> str:
    """The first join link in a piece of text, the most common providers first."""
    found = [(u, provider(u)) for u in urls(text)]
    found = [(u, p) for u, p in found if p]
    if not found:
        return ""
    rank = {name: i for i, (name, _rx) in enumerate(PROVIDERS)}
    found.sort(key=lambda up: rank[up[1]])
    return found[0][0]


def join_link(ev: Dict[str, Any]) -> str:
    """The event's own video link first, then a join link in its location, then its description."""
    own = str(ev.get("meeting_link") or "").strip()
    if own.lower().startswith("https://") and not NOT_JOIN.search(own):
        return own
    return join_in(ev.get("location") or "") or join_in(ev.get("description") or "")


# ---------------------------------------------------------------------------------------------
# reading the calendar server's answer
# ---------------------------------------------------------------------------------------------

_HEAD = re.compile(r'^- "(?P<title>.*)" \(Starts: (?P<start>[^ ,\[]+)(?: \[[^\]]*\])?, Ends: (?P<end>[^ ,\[)]+)')
_FIELD = re.compile(r"^ {2}(?P<key>[A-Z][A-Za-z ]+): ?(?P<val>.*)$")
_EMAIL = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


def _when(value: str) -> Tuple[Optional[datetime], bool]:
    """A boundary as an aware datetime, and whether it was a bare date (an all-day event)."""
    value = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return datetime.fromisoformat(value).replace(tzinfo=TZ), True
        except ValueError:
            return None, True
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None, False
    return (dt if dt.tzinfo else dt.replace(tzinfo=TZ)), False


def parse(text: str) -> List[Dict[str, Any]]:
    """The events of one detailed get_events answer, each with what the reminder needs."""
    events: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    key = ""
    for line in str(text or "").splitlines():
        m = _HEAD.match(line)
        if m:
            start, all_day = _when(m.group("start"))
            end, _ = _when(m.group("end"))
            cur = {"title": m.group("title"), "start": start, "end": end, "all_day": all_day,
                   "fields": {}}
            events.append(cur)
            key = ""
            continue
        if cur is None:
            continue
        f = _FIELD.match(line)
        if f:
            key = f.group("key").strip().lower()
            cur["fields"][key] = f.group("val")
            continue
        if key:
            cur["fields"][key] = cur["fields"].get(key, "") + "\n" + line
    out = []
    for ev in events:
        fields = ev.pop("fields")
        ident = str(fields.get("id") or "").split("|", 1)[0].strip()
        responses = {}
        for row in str(fields.get("attendee details") or "").splitlines():
            m = re.match(r"\s*([^\s:]+@[^\s:]+):\s*(\w+)", row)
            if m:
                responses[m.group(1).lower()] = m.group(2).lower()
        location = str(fields.get("location") or "")
        description = str(fields.get("description") or "")
        out.append({**ev, "id": ident,
                    "status": str(fields.get("status") or "confirmed").strip().lower(),
                    "event_type": str(fields.get("event type") or "default").strip(),
                    "meeting_link": str(fields.get("meeting link") or "").strip(),
                    "location": "" if location.strip() == "No Location" else location,
                    "description": "" if description.strip() == "No Description" else description,
                    "organizer": [e.lower() for e in _EMAIL.findall(str(fields.get("organizer") or ""))],
                    "creator": [e.lower() for e in _EMAIL.findall(str(fields.get("creator") or ""))],
                    "responses": responses})
    return out


def counts(ev: Dict[str, Any], mine: Iterable[str]) -> bool:
    """Whether an event is a meeting he would join: timed, not cancelled, an ordinary event, and
    one he accepted, tentatively accepted, has not answered, or organised; never one he declined."""
    if ev.get("start") is None or ev.get("all_day") or ev.get("status") == "cancelled":
        return False
    if str(ev.get("event_type") or "default") not in ("default", ""):
        return False         # out of office, focus time, working location
    mine = {m.lower() for m in mine if m}
    answers = [ev["responses"][m] for m in mine if m in (ev.get("responses") or {})]
    if "declined" in answers:
        return False
    if answers:
        return True
    return bool(mine & set(ev.get("organizer") or [])) or bool(mine & set(ev.get("creator") or []))


# ---------------------------------------------------------------------------------------------
# candidates
# ---------------------------------------------------------------------------------------------

@dataclass
class Meeting:
    event_id: str
    title: str
    start: float
    link: str
    server: str
    account: str
    calendar_id: str
    seen_at: float = 0.0
    copies: List[Tuple[str, str, str]] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.event_id}@{int(self.start)}"

    @property
    def link_digest(self) -> str:
        return digest_link(self.link)


def digest_link(link: str) -> str:
    return hashlib.sha256(re.sub(r"[?#].*$", "", str(link or "").strip().lower()).encode()).hexdigest()[:20]


def meetings(events: Iterable[Tuple[str, str, str, Dict[str, Any]]], mine: Iterable[str], now: float) -> List[Meeting]:
    """Qualifying meetings with a join link, one per meeting across calendars. `events` are
    (server, account, calendar id, parsed event)."""
    mine = list(mine)
    declined_ids = set()
    by_id: Dict[str, Meeting] = {}
    for server, account, calendar_id, ev in events:
        if not ev.get("id"):
            continue
        answers = [(ev.get("responses") or {}).get(m.lower()) for m in mine]
        if "declined" in answers:
            declined_ids.add(ev["id"])
            continue
        if not counts(ev, mine):
            continue
        link = join_link(ev)
        if not link:
            continue
        start = ev["start"].timestamp()
        known = by_id.get(ev["id"])
        if known is not None:
            known.copies.append((server, account, calendar_id))
            continue
        by_id[ev["id"]] = Meeting(ev["id"], str(ev.get("title") or ""), start, link, server, account,
                                  calendar_id, now, [(server, account, calendar_id)])
    out: List[Meeting] = []
    seen: Dict[Tuple[int, str], Meeting] = {}
    for mid, m in by_id.items():
        if mid in declined_ids:
            continue
        twin = seen.get((int(m.start), m.link_digest))
        if twin is not None:
            twin.copies.extend(m.copies)
            continue
        seen[(int(m.start), m.link_digest)] = m
        out.append(m)
    return sorted(out, key=lambda m: m.start)


# ---------------------------------------------------------------------------------------------
# the message
# ---------------------------------------------------------------------------------------------

def time_text(start: float, now: Optional[float] = None) -> str:
    dt = datetime.fromtimestamp(start, timezone.utc).astimezone(TZ)
    clock = dt.strftime("%I:%M %p").lstrip("0")
    today = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc).astimezone(TZ).date()
    if dt.date() == today:
        return clock
    return f"{dt:%a} {dt.month}/{dt.day} {clock}"


def render(m: Meeting, where: str, now: Optional[float] = None) -> Tuple[str, Optional[list]]:
    """The reminder as it goes out: title and time, then the raw link; on Telegram one button
    that opens the link."""
    title = re.sub(r"\s+", " ", m.title).strip() or "Meeting"
    if len(title) > 120:
        title = title[:119].rstrip() + "…"
    if where != "telegram":
        return f"{title} at {time_text(m.start, now)}\n{m.link}", None
    from . import ownergate
    text = ownergate.message(f"{title} at {time_text(m.start, now)}", [("Link", m.link)])
    name = provider(m.link)
    return text, [[{"text": f"Join {name}" if name else "Join", "url": m.link}]]


# ---------------------------------------------------------------------------------------------
# the once-only record
# ---------------------------------------------------------------------------------------------

def _ensure(store: Any) -> bool:
    if getattr(store, "_meetlinks_ready", False):
        return True
    try:
        with store._lock:
            store._db.executescript(SCHEMA_PG if getattr(store, "_is_pg", False) else SCHEMA)
            store._db.commit()
        store._meetlinks_ready = True
        return True
    except Exception as exc:
        try:
            store._db.rollback()
        except Exception:
            pass
        logger.warning("[meetlinks] storage unavailable: %s", type(exc).__name__)
        return False


def already(store: Any, m: Meeting) -> bool:
    """Whether this meeting was reminded already: the same event at the same start, or a copy of it
    on another calendar (same start, same link)."""
    with store._lock:
        rows = store._db.execute(
            "SELECT key FROM meeting_reminders WHERE key=? OR (link_digest=? AND start_at>? AND start_at<?)",
            (m.key, m.link_digest, m.start - 60, m.start + 60)).fetchall()
    return bool(rows)


def claim(store: Any, m: Meeting, now: float) -> bool:
    """Reserve this reminder. True for exactly one caller, ever."""
    if already(store, m):
        return False
    token = uuid.uuid4().hex
    with store._lock:
        try:
            store._db.execute(
                "INSERT INTO meeting_reminders(key,event_id,start_at,link_digest,claim,state,created_at) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(key) DO NOTHING",
                (m.key, m.event_id, m.start, m.link_digest, token, "sending", now))
            store._db.commit()
            row = store._db.execute("SELECT claim FROM meeting_reminders WHERE key=?", (m.key,)).fetchone()
        except Exception:
            store._db.rollback()
            raise
    return bool(row) and str(dict(row).get("claim")) == token


def mark(store: Any, m: Meeting, state: str, now: float) -> None:
    with store._lock:
        store._db.execute("UPDATE meeting_reminders SET state=?, sent_at=? WHERE key=?", (state, now, m.key))
        store._db.execute("DELETE FROM meeting_reminders WHERE created_at<?", (now - RETENTION,))
        store._db.commit()


# ---------------------------------------------------------------------------------------------
# reading the calendars
# ---------------------------------------------------------------------------------------------

class Reader:
    """Reads through the calendar feed's own read tools (feeds.call); tests pass a fake."""

    async def accounts(self) -> List[Tuple[str, str]]:
        from . import feeds
        return feeds.accounts(calendar=True)

    async def calendars(self, server: str, account: str) -> List[str]:
        from . import feeds
        return feeds.calendar_ids(await feeds.call(f"mcp__{server}__list_calendars", {"user_google_email": account}))

    async def events(self, server: str, account: str, calendar_id: str, tmin: float, tmax: float) -> str:
        from . import feeds
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()  # noqa: E731
        return await feeds.call(f"mcp__{server}__get_events", {
            "user_google_email": account, "calendar_id": calendar_id, "time_min": iso(tmin),
            "time_max": iso(tmax), "max_results": 250, "detailed": True})


def _no_events(text: str) -> bool:
    t = str(text or "").strip().lower()
    return t.startswith("no events") or bool(re.search(r"retrieved 0 events", t))


class MeetLinks:
    def __init__(self, manager: Any, *, reader: Any = None, clock: Callable[[], float] = time.time):
        self.manager = manager
        self.reader = reader or Reader()
        self.clock = clock
        self.pending: Dict[str, Meeting] = {}
        self.last_refresh = 0.0
        self.last_ok = 0.0
        self.last_error = ""
        self._calendars: Dict[Tuple[str, str], Tuple[float, List[str]]] = {}
        self._mine: List[str] = []

    # -- reading ---------------------------------------------------------------------------
    async def _calendar_list(self, server: str, account: str, now: float) -> List[str]:
        cached = self._calendars.get((server, account))
        if cached and now - cached[0] < CALENDARS_TTL:
            return cached[1]
        ids = await self.reader.calendars(server, account)
        self._calendars[(server, account)] = (now, ids)
        return ids

    async def read(self, now: float, horizon: float = HORIZON_S) -> List[Meeting]:
        """Every qualifying meeting from now - GRACE_S to now + horizon, across his calendars."""
        accounts = list(await self.reader.accounts())
        self._mine = [a for _s, a in accounts]
        found: List[Tuple[str, str, str, Dict[str, Any]]] = []
        failures = 0
        for server, account in accounts:
            try:
                calendars = await self._calendar_list(server, account, now)
            except Exception as exc:
                failures += 1
                logger.warning("[meetlinks] %s calendars could not be listed (%s)", server, type(exc).__name__)
                continue
            for calendar_id in calendars:
                try:
                    text = await self.reader.events(server, account, calendar_id, now - GRACE_S, now + horizon)
                except Exception as exc:
                    failures += 1
                    logger.warning("[meetlinks] %s events could not be read (%s)", server, type(exc).__name__)
                    continue
                if _no_events(text):
                    continue
                found += [(server, account, calendar_id, ev) for ev in parse(text)]
        if failures and not found:
            raise RuntimeError("no calendar could be read")
        return [m for m in meetings(found, self._mine, now) if m.start >= now - GRACE_S]

    async def reread(self, m: Meeting, now: float) -> Optional[Meeting]:
        """The same meeting read again from its own calendar right before sending: None when it is
        gone (cancelled, declined, no longer has a link, moved beyond the window); otherwise the
        meeting as it now stands (its start may have moved)."""
        horizon = lead_s() + 30 * 60
        found = []
        for server, account, calendar_id in m.copies or [(m.server, m.account, m.calendar_id)]:
            text = await self.reader.events(server, account, calendar_id, now - GRACE_S, now + horizon)
            if _no_events(text):
                continue
            found += [(server, account, calendar_id, ev) for ev in parse(text) if ev.get("id") == m.event_id]
        if not found:
            return None
        fresh = meetings(found, self._mine or [m.account], now)
        if not fresh:
            return None
        return replace(fresh[0], copies=m.copies or fresh[0].copies)

    # -- the schedule ----------------------------------------------------------------------
    async def refresh(self, now: Optional[float] = None) -> int:
        now = self.clock() if now is None else now
        self.last_refresh = now
        try:
            found = await self.read(now)
        except Exception as exc:
            self.last_error = type(exc).__name__
            logger.warning("[meetlinks] refresh failed (%s)", self.last_error)
            return 0
        self.last_ok, self.last_error = now, ""
        store = self.manager.store
        _ensure(store)
        pending: Dict[str, Meeting] = {}
        for m in found:
            if already(store, m):
                continue
            pending[m.event_id] = m
        self.pending = pending
        return len(pending)

    def due(self, now: float) -> List[Meeting]:
        lead = lead_s()
        return [m for m in sorted(self.pending.values(), key=lambda m: m.start)
                if m.start - lead <= now and m.start >= now - GRACE_S]

    async def tick(self, now: Optional[float] = None) -> int:
        """Send every reminder whose time has come. Returns how many went out."""
        now = self.clock() if now is None else now
        if not enabled():
            return 0
        sent = 0
        for m in self.due(now):
            self.pending.pop(m.event_id, None)
            try:
                current = await self.reread(m, now)
            except Exception as exc:
                logger.warning("[meetlinks] re-read failed (%s)", type(exc).__name__)
                current = m if now - self.last_ok <= STALE_S else None
            if current is None:
                continue
            if current.start - lead_s() > now:
                self.pending[current.event_id] = current      # moved later: wait for its new time
                continue
            if current.start < now - GRACE_S:
                continue
            if await self.send(current, now):
                sent += 1
        return sent

    async def send(self, m: Meeting, now: float) -> bool:
        store = self.manager.store
        if not _ensure(store) or not claim(store, m, now):
            return False
        from . import ownerroute
        where = ownerroute.updates_channel(self.manager) or "imessage"
        text, buttons = render(m, where, now)
        try:
            await self.manager.send_to_approver(text, exact=True, buttons=buttons, channel=where,
                                                card_kind="meeting")
        except Exception as exc:
            mark(store, m, "failed", now)
            logger.warning("[meetlinks] reminder could not be sent (%s)", type(exc).__name__)
            return False
        mark(store, m, "sent", now)
        logger.info("[meetlinks] reminder sent for an event starting %s", time_text(m.start, now))
        return True

    async def step(self, now: Optional[float] = None) -> int:
        now = self.clock() if now is None else now
        if not enabled():
            return 0
        if now - self.last_refresh >= REFRESH_S:
            await self.refresh(now)
        return await self.tick(now)

    async def loop(self) -> None:
        await asyncio.sleep(20)
        while True:
            try:
                await self.step()
            except Exception as exc:
                logger.warning("[meetlinks] loop failed (%s)", type(exc).__name__)
            await asyncio.sleep(TICK_S)

    # -- read-only views -------------------------------------------------------------------
    async def upcoming(self, days: float = 7, now: Optional[float] = None) -> List[Meeting]:
        """The meetings that will get a reminder in the next `days`, read now. Sends nothing."""
        now = self.clock() if now is None else now
        found = await self.read(now, horizon=days * 86400)
        _ensure(self.manager.store)
        return [m for m in found if m.start > now and not already(self.manager.store, m)]

    def report(self) -> Dict[str, Any]:
        now = self.clock()
        lead = lead_s()
        return {"on": enabled(), "lead_min": lead / 60, "last_refresh": self.last_refresh or None,
                "last_ok": self.last_ok or None, "last_error": self.last_error,
                "scheduled": [{"fire_at": m.start - lead, "start": m.start, "provider": provider(m.link)}
                              for m in sorted(self.pending.values(), key=lambda m: m.start) if m.start > now]}


async def dry_run(manager: Any, days: float = 7, reader: Any = None) -> Dict[str, Any]:
    """Read only: how many upcoming meetings will get a reminder, and the exact message for the next
    one as it would go out now (where, text, buttons). Records and sends nothing."""
    from . import ownerroute
    ml = MeetLinks(manager, reader=reader)
    now = time.time()
    found = await ml.upcoming(days, now)
    where = ownerroute.updates_channel(manager) or "imessage"
    nxt = found[0] if found else None
    text, buttons = render(nxt, where, nxt.start - lead_s()) if nxt else ("", None)
    return {"count": len(found), "where": where, "lead_min": lead_s() / 60,
            "starts": [m.start for m in found],
            "next": ({"start": nxt.start, "fire_at": nxt.start - lead_s(), "provider": provider(nxt.link),
                      "text": text, "buttons": buttons} if nxt else None)}
