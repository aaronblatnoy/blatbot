"""Watched sources defined as data.

A source used to be one hand-written poller in feeds.py. A source here is a row of data: which
connection and which read tool to call with which arguments, where the rows are in the answer,
which fields name a row (its key), which fields make a known row new again when they change
(its version), how often to look, and which systems a prepared run for one of its items needs.
`fetch(spec)` turns that into the same feed items the hand-written pollers return, so a new
source is one more entry in SPECS, not a new function.

Firm limits, enforced here and in tests:
- Read only. Every tool in a spec must be a read: its name may not carry a write word, and it is
  added to feeds.READ_TOOLS, which is the only list feeds.call will run.
- Patient data never enters. No spec may name a medical practice's connection; the connection
  registry refuses those servers anyway (registry.refused), and PATIENT below is checked again.
- A connection a bot does not have is "not set up" and is never polled (Gondroid has far fewer).
- The first successful poll of any source seeds it silently (feeds.Feeds.poll), whatever it is.

The six original sources keep their own pollers and keys in feeds.py (changing a key would make
every old item look new); they are described in LEGACY only so the console can show them with
the rest. NOT_SOURCES records, for every other connection, why it is not a source, so the count
on the console page can be explained.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional

# Servers whose names look like a medical practice's systems. None of Blatbot's connections is
# one; a spec naming one is refused here as well as by the registry.
PATIENT = re.compile(r"advancedmd|availity|orlando|derm|patient|clinic|medical|\bphi\b|google-workspace", re.I)
# A tool whose name carries one of these words may change something; specs may not use it.
WRITE_WORD = re.compile(
    r"(?:^|[_-])(?:create|update|delete|remove|write|send|reply|forward|post|publish|submit|accept|decline|"
    r"cancel|manage|execute|exec|run|rerun|retry|set|add|save|upload|mark|modify|sync|install|deploy|"
    r"redeploy|stop|start|restart|approve|stage|import|ingest|log|take|revert|attach|detach|purge|invite|"
    r"grant|revoke|rotate|connect|disconnect|login|logout|navigate|click|fill|type|press|share|copy|move|"
    r"trash|archive|mute|generate|dismiss|pin|control|hold|resume|pause|terminate)(?:[_-]|$)", re.I)

# Groups the console uses to keep a long list readable, in display order.
GROUPS = ("Mail", "Calendar", "Chats", "Work", "Meetings", "School", "Code", "Deploys", "Clubs", "Compute")


@dataclass(frozen=True)
class Spec:
    name: str                    # the feed source key (feed_items.source); never change it once live
    title: str                   # name on screen
    group: str                   # one of GROUPS
    icon: str                    # the console's own line icon (mail, calendar, chat, code, ...)
    server: str                  # the connection (registry server name)
    tool: str                    # a read tool of that server
    args: dict = field(default_factory=dict)   # fixed arguments; "{since_iso}", "{now_iso}", "{today}" filled at poll time
    lists: tuple = ()            # keys of a dict answer whose lists are the rows ("" = rows() default)
    id: tuple = ("id",)          # field paths naming a row; the first present wins
    version: tuple = ()          # field paths whose change makes a known row new again
    title_f: tuple = ("title", "name")
    when_f: tuple = ()
    detail_f: tuple = ()
    where: tuple = ()            # (path, op, values): op in in | not_in | truthy | falsy
    max_age_days: float = 0      # rows whose when is older are not news
    lookback_days: float = 3     # what {since_iso} means
    interval: float = 900        # seconds between polls (a floor; FEED_POLL_SECONDS cannot make it faster)
    timeout: float = 90
    systems: tuple = ()          # scope systems: the source is set up only when one is reachable, and a
                                 # prepared run for its item gets exactly these accounts
    chat: bool = False           # chat semantics in prepare (banter is skipped, replies as the owner)


@dataclass(frozen=True)
class Meta:
    """How one source is shown, for sources that are not specs (the original six, chats)."""
    name: str
    title: str
    group: str
    icon: str
    connection: str
    interval: float = 300


LEGACY = (
    Meta("mail", "Mail", "Mail", "mail", "stern-drive, tamid-drive, migreat-google"),
    Meta("calendar", "Calendar", "Calendar", "calendar", "stern-drive, tamid-drive, migreat-google"),
    Meta("coursework", "Brightspace", "School", "school", "brightspace"),
    Meta("code", "Work repos", "Code", "code", "github-corgi"),
    Meta("corgi_mail", "Work mail", "Mail", "mail", "corgi-google"),
    Meta("corgi_chat", "Work chats", "Chats", "chat", "telegram"),
)

# Sources that are code, not a single tool call, but are still new: shown like the rest.
CUSTOM = (
    Meta("telegram", "Telegram", "Chats", "chat", "telegram", interval=300),
)

SPECS: tuple = (
    Spec("crm_tasks", "CRM tasks", "Work", "tasks", "corgi-crm", "crm_tasks_mine",
         args={"limit": 50}, lists=("recommended", "held", "others_wait"), id=("id",),
         version=("state.code", "held_by", "blocked", "overdue", "due_date", "waiting_on", "priority.code"),
         title_f=("title",), when_f=("due_date", "posted_at"),
         detail_f=("_list", "status", "workstream.name", "priority.label", "posted_by.name"),
         where=(("removed", "falsy", None), ("done_at", "falsy", None)),
         interval=900, systems=("corgi_crm",)),
)

# Connections that are not sources, with the reason, so the page's count is explainable.
# Filled for every connection that has no source; tests check none is both.
NOT_SOURCES: dict = {}


def by_name() -> dict:
    return {s.name: s for s in SPECS}


def read_tools() -> set:
    return {f"mcp__{s.server}__{s.tool}" for s in SPECS}


def catalog() -> list:
    """Every source this code knows, in display order: (name, title, group, icon, connection)."""
    out = [(m.name, m.title, m.group, m.icon, m.connection) for m in LEGACY + CUSTOM]
    out += [(s.name, s.title, s.group, s.icon, s.server) for s in SPECS]
    order = {g: i for i, g in enumerate(GROUPS)}
    return sorted(out, key=lambda r: order.get(r[2], len(order)))


# --- turning one spec into feed items ---------------------------------------------------------------

def pick(row: Any, paths: tuple) -> Any:
    """The first non-empty value among dotted field paths."""
    for path in paths:
        v = row
        for part in str(path).split("."):
            v = v.get(part) if isinstance(v, dict) else None
        if v not in (None, "", [], {}):
            return v
    return None


def text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, dict):
        for k in ("label", "name", "title", "login", "full_name", "id"):
            if v.get(k) not in (None, ""):
                return str(v[k])
        return json.dumps(v, sort_keys=True, default=str)
    if isinstance(v, list):
        return ", ".join(t for t in (text(x) for x in v) if t)
    return str(v)


def _value(row: dict, path: str) -> Any:
    v = row
    for part in str(path).split("."):
        v = v.get(part) if isinstance(v, dict) else None
    return v


def keep(spec: Spec, row: dict) -> bool:
    for path, op, values in spec.where:
        v = _value(row, path)
        if op == "in" and v not in values:
            return False
        if op == "not_in" and v in values:
            return False
        if op == "truthy" and not v:
            return False
        if op == "falsy" and v:
            return False
    return True


def epoch(at: Any) -> float:
    if isinstance(at, (int, float)):
        return float(at) / (1000.0 if at > 1e11 else 1.0)
    try:
        d = datetime.fromisoformat(str(at or "").replace("Z", "+00:00"))
        return d.replace(tzinfo=d.tzinfo or timezone.utc).timestamp()
    except (ValueError, TypeError, OverflowError):
        return 0.0


def render(args: Any, spec: Spec, now: float) -> Any:
    start = datetime.fromtimestamp(now, timezone.utc)
    fills = {"{now_iso}": start.isoformat(),
             "{since_iso}": (start - timedelta(days=spec.lookback_days)).isoformat(),
             "{today}": start.date().isoformat()}
    if isinstance(args, dict):
        return {k: render(v, spec, now) for k, v in args.items()}
    if isinstance(args, list):
        return [render(v, spec, now) for v in args]
    if isinstance(args, str):
        for k, v in fills.items():
            args = args.replace(k, v)
    return args


def rows_of(spec: Spec, raw: str) -> list:
    from . import feeds
    if not spec.lists:
        return feeds.rows(raw)
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("unrecognized source response")
    if data.get("error") or data.get("ok") is False:
        raise ValueError("source reported an error")
    out = []
    found = False
    for key in spec.lists:
        part = data.get(key)
        if isinstance(part, list):
            found = True
            out += [{**r, "_list": key.replace("_", " ")} for r in part if isinstance(r, dict)]
    if not found:
        raise ValueError("unrecognized source response")
    return out


def items_from(spec: Spec, raw: str, now: float) -> list:
    from . import feeds
    out, seen = [], set()
    for row in rows_of(spec, raw):
        if not keep(spec, row):
            continue
        ident = pick(row, spec.id)
        if ident is None:
            raise ValueError("source row has no identifier")
        when = pick(row, spec.when_f) if spec.when_f else None
        if spec.max_age_days and when is not None and epoch(when) and now - epoch(when) > spec.max_age_days * 86400:
            continue
        key = f"{spec.name}:{text(ident)}"
        if spec.version:
            key += ":" + feeds.digest([_value(row, p) for p in spec.version])[:16]
        if key in seen:
            continue      # one row may sit in two of a spec's lists
        seen.add(key)
        detail = "; ".join(t for t in (text(pick(row, (p,))) for p in spec.detail_f) if t)
        out.append(feeds.item(key, text(pick(row, spec.title_f)) or spec.title, text(when), detail))
    return out


def fetcher(spec: Spec) -> Callable[[float], Awaitable[list]]:
    async def fetch(now: float) -> list:
        from . import feeds
        raw = await feeds.call(f"mcp__{spec.server}__{spec.tool}", render(spec.args, spec, now))
        return items_from(spec, raw, now)
    fetch.__name__ = f"fetch_{spec.name}"
    return fetch


# --- custom sources -----------------------------------------------------------------------------------

CHAT_WINDOW = 7200       # a chat message is news for two hours, like the work chats


async def telegram(now: float) -> list:
    """Every direct chat and group on the owner's own Telegram account that the work-chat feed
    does not already cover: one subprocess lists the chats active in the last two hours and
    reads their newest messages (read-only; nothing is marked read). Bots, channels, Saved
    Messages, archived chats and titles matching the patient-data pattern are never read."""
    from .. import accountledger
    from . import feeds
    state = accountledger.load_state()
    covered = set(state.get("chats") or {}) | set(state.get("event_cursors") or {})
    data = await accountledger.SubprocessReader().recent_chats(
        since=now - CHAT_WINDOW, skip=sorted(covered), exclude=accountledger.exclude_pattern())
    out = []
    for chat in data.get("chats") or []:
        cid = str(chat.get("id"))
        if cid in covered or accountledger.excluded(chat.get("title") or ""):
            continue
        msgs = sorted((m for m in chat.get("messages") or [] if m.get("id") is not None),
                      key=lambda m: int(m["id"]))
        outs = [float(m["at"]) for m in msgs if m.get("out") is True]
        context: list = []
        for m in msgs:
            at = float(m.get("at") or 0)
            if m.get("out") is False and now - CHAT_WINDOW < at <= now:
                it = feeds.item(f"{cid}:{m['id']}",
                                f"{m.get('sender_name') or 'someone'}: {m.get('text') or m.get('media') or ''}",
                                datetime.fromtimestamp(at, timezone.utc).isoformat())
                it["detail"] = str(chat.get("title") or "") + ("\n" + "\n".join(context[-5:]) if context else "")
                if outs:
                    it["owner_last_at"] = max(outs)
                out.append(it)
            line = accountledger._line(m)
            if line:
                context.append(line[:1000])
    return out


CUSTOM_FETCH = {"telegram": telegram}


def custom_available(name: str) -> bool:
    if name == "telegram":
        # The owner's own account: only where the work-team ledger runs (Blatbot, never the team brain).
        from .. import accountledger
        return accountledger.enabled()
    return False


def spec_available(spec: Spec, systems: set, servers: Optional[dict]) -> bool:
    if PATIENT.search(spec.server) or WRITE_WORD.search(spec.tool):
        return False
    if servers is not None and spec.server not in servers:
        return False
    if spec.systems and not (set(spec.systems) & systems):
        return False
    return True


def systems_for(source: str) -> list:
    spec = by_name().get(source)
    return list(spec.systems) if spec else []


def is_chat(source: str) -> bool:
    spec = by_name().get(source)
    return source == "telegram" or bool(spec and spec.chat)

