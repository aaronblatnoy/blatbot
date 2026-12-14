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
- A connection a bot does not have is "not set up" and is never polled (the other instance has far fewer).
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

from inkbox_claude.instance import private

# Servers whose names look like a medical practice's systems. None of Blatbot's connections is
# one; a spec naming one is refused here as well as by the registry. The generic words stay here;
# the names of a practice the owner deals with come from the instance's private file and are added.
PATIENT = re.compile("|".join(["advancedmd", "availity", *private("feedspecs", "patient_words", []),
                               "derm", "patient", "clinic", "medical", r"\bphi\b", "google-workspace"]), re.I)

# The owner's own connections, by role, from the instance's private file (neutral names otherwise).
# Mail and calendar accounts: {system, calendar_system (optional), server, account: owner | org | address}.
MAIL_ACCOUNTS: list = list(private("feedspecs", "mail_accounts", []))
WORK_MAIL = private("feedspecs", "work_mail_source", "work_mail")      # feed source keys: never change once live
WORK_CHAT = private("feedspecs", "work_chat_source", "work_chat")
WORK_GOOGLE_SERVER = private("feedspecs", "work_google_server", "work-google")
WORK_GOOGLE_SYSTEM = private("feedspecs", "work_google_system", "work_google")
WORK_GITHUB_SERVER = private("feedspecs", "work_github_server", "github-work")
WORK_GITHUB_SYSTEM = private("feedspecs", "work_github_system", "work_github")
COURSEWORK_SYSTEM = private("feedspecs", "coursework_system", "brightspace")
# The owner's own Google account among MAIL_ACCOUNTS (account "owner"): its system and its server.
_OWNER_MAIL = next((dict(a) for a in MAIL_ACCOUNTS if isinstance(a, dict) and a.get("account") == "owner"), {})
OWNER_GOOGLE_SYSTEM = str(_OWNER_MAIL.get("system") or "owner_google")
OWNER_GOOGLE_SERVER = str(_OWNER_MAIL.get("server") or "owner-google")
_CRM_SERVER = private("feedspecs", "crm_server", "crm")
_CRM_SYSTEM = private("feedspecs", "crm_system", "crm")
_WORK_VERCEL = private("feedspecs", "work_vercel", ["vercel-work", "work_vercel"])          # server, system
_COOLIFY = [tuple(x) for x in private("feedspecs", "coolify_instances", [["coolify", "Coolify", "coolify", "coolify"]])]
_CLUB_FORMS = [tuple(x) for x in private("feedspecs", "club_contact_forms", [])]           # key, server, tool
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
    empty_ok: bool = False       # a dict answer with none of `lists` means no rows (search APIs omit an empty list)
    xml_tag: str = ""            # the answer is XML-ish text: each <xml_tag ...> element's attributes are a row
    errors_key: str = ""         # a non-empty list under this key, with no rows, means the source could not look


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
    Meta("mail", "Mail", "Mail", "mail", ", ".join(a["server"] for a in MAIL_ACCOUNTS) or "google"),
    Meta("calendar", "Calendar", "Calendar", "calendar", ", ".join(a["server"] for a in MAIL_ACCOUNTS) or "google"),
    Meta("coursework", "Brightspace", "School", "school", "brightspace"),
    Meta("code", "Work repos", "Code", "code", WORK_GITHUB_SERVER),
    Meta(WORK_MAIL, "Work mail", "Mail", "mail", WORK_GOOGLE_SERVER),
    Meta(WORK_CHAT, "Work chats", "Chats", "chat", "telegram"),
)

# Sources that are code, not a single tool call, but are still new: shown like the rest.
CUSTOM = (
    Meta("telegram", "Telegram", "Chats", "chat", "telegram", interval=300),
    Meta("mac_messages", "Messages on the Mac", "Chats", "chat", "Mac link", interval=600),
)

SPECS: tuple = (
    Spec("crm_tasks", "CRM tasks", "Work", "tasks", _CRM_SERVER, "crm_tasks_mine",
         args={"limit": 50}, lists=("recommended", "held", "others_wait"), id=("id",),
         version=("state.code", "held_by", "blocked", "overdue", "due_date", "waiting_on", "priority.code"),
         title_f=("title",), when_f=("due_date", "posted_at"),
         detail_f=("_list", "status", "workstream.name", "priority.label", "posted_by.name"),
         where=(("removed", "falsy", None), ("done_at", "falsy", None)),
         interval=900, systems=(_CRM_SYSTEM,)),
    # Issues assigned to him; a new one, or a changed due date or priority, is news. Done and
    # canceled issues are not.
    Spec("linear_issues", "Linear issues", "Work", "tasks", "linear", "list_issues",
         args={"assignee": "me", "limit": 100, "orderBy": "updatedAt"}, lists=("issues",), empty_ok=True,
         id=("id",), version=("dueDate", "priority.value"), title_f=("title",), when_f=("dueDate", "updatedAt"),
         detail_f=("id", "status", "priority.name", "project", "createdBy"),
         where=(("statusType", "not_in", ("completed", "canceled")), ("archivedAt", "falsy", None)),
         interval=1800, systems=("linear",)),
    # Meetings with notes in the last three days that he attended; the prepared run reads the
    # notes for action items that are his.
    Spec("meetings", "Meeting notes", "Meetings", "notes", "granola", "search_meetings",
         args={"from_date": "{since_date}", "attended_only": True, "limit": 30, "max_participants": 5},
         xml_tag="meeting", id=("id",), title_f=("title",), when_f=("meeting_at", "created_at"),
         detail_f=("meeting_at",), interval=1800, systems=("granola",)),
    # His personal GitHub: pull requests waiting on his review.
    Spec("github_reviews", "Review requests", "Code", "code", "github", "search_pull_requests",
         args={"query": "is:open is:pr review-requested:@me", "perPage": 50}, lists=("items",), empty_ok=True,
         id=("id",), version=("updated_at",), title_f=("title",), when_f=("updated_at", "created_at"),
         detail_f=("repository_url", "number", "user.login"), interval=1800, systems=("github_personal",)),
    # Work deployments that failed in the last three days.
    Spec("work_deploys", "Work deploys", "Deploys", "code", _WORK_VERCEL[0], "vercel_list_deployments",
         args={"state": "ERROR", "limit": 20}, lists=("deployments",), empty_ok=True,
         id=("uid", "id"), title_f=("name", "url"), when_f=("createdAt", "created"),
         detail_f=("state", "readyState", "target", "meta.githubCommitRef"), max_age_days=3,
         interval=1800, systems=(_WORK_VERCEL[1],)),
    # Anything Coolify itself reports unhealthy, on each Coolify instance.
    *(Spec(f"{key}_issues", title, "Deploys", "system", server, "find_issues", lists=("issues",), empty_ok=True,
           errors_key="errors", id=("uuid", "id", "name"), version=("status",),
           title_f=("name", "title", "resource"), detail_f=("type", "status", "reason", "message"),
           interval=1800, systems=(system,))
      for key, title, server, system in _COOLIFY),
    # Messages sent through club websites' contact forms.
    *(Spec(f"{key}_contacts", f"Site contacts ({server})", "Clubs", "people", server, tool,
           lists=("data",), empty_ok=True, id=("id",), title_f=("message",), when_f=("createdAt",),
           detail_f=("firstName", "lastName", "email", "company"), interval=1800, systems=("club_websites",))
      for key, server, tool in _CLUB_FORMS),
    # GPU pods left running (there is a small spend cap): a pod that is running is news once per start.
    Spec("runpod_pods", "Running pods", "Compute", "system", "runpod", "list-pods", args={"limit": 100},
         lists=("pods",), empty_ok=True, id=("id",), version=("lastStartedAt", "desiredStatus"),
         title_f=("name", "id"), when_f=("lastStartedAt", "createdAt"),
         detail_f=("desiredStatus", "gpu.displayName", "costPerHr"),
         where=(("desiredStatus", "in", ("RUNNING",)),), interval=1800, systems=("runpod",)),
    # Signature requests in his Dropbox Sign account that are not complete.
    Spec("signatures", "Signature requests", "Work", "files", "dropbox", "sign_list_signature_requests",
         args={"maxResults": 50}, lists=("signatureRequests",), empty_ok=True,
         id=("signature_request_id", "signatureRequestId", "id"), version=("is_complete", "isComplete"),
         title_f=("title", "subject"), when_f=("created_at", "createdAt"), detail_f=("requester_email_address",),
         where=(("is_complete", "falsy", None), ("isComplete", "falsy", None), ("is_declined", "falsy", None)),
         interval=1800, systems=("dropbox",)),
    # Coursework Brightspace records as overdue (the coursework source covers what is due soon,
    # notices, grades and announcements).
    Spec("overdue", "Overdue coursework", "School", "school", "brightspace", "bs_overdue_items",
         args={"limit": 50}, id=("item_id", "id"), title_f=("name",), when_f=("due_date",),
         detail_f=("course_name", "course_id"), interval=3600, systems=(COURSEWORK_SYSTEM,)),
)

# Connections that are not sources, with the reason, so the page's count is explainable. Every
# connection the bots can have is either a source's connection or listed here (tests check it).
NOT_SOURCES: dict = {
    "analytics-admin": "Website analytics settings; nothing in it waits on him.",
    "analytics-mcp": "Website traffic reports: numbers to look up, not things that need him.",
    "apollo": "A prospecting database; it holds no tasks or messages for him.",
    "auth0": "Sign-in configuration and routine sign-in logs; nothing waits on him.",
    "aws-mcp": "AWS documentation and skills; reference only.",
    "browser-use": "Drives a browser: a tool, not a place where things arrive.",
    "comfy-cloud": "Image generation: a tool, not a place where things arrive.",
    "docusign": "Its connection does not start on the server (it needs signing in again), so its tools could not be read.",
    "dol": "Public pension filing data; reference only.",
    "imessage": "The assistant's own iMessage line; its messages already arrive in the inbox as they happen.",
    "open-design": "A design workspace: a tool.",
    "pension-filings": "Pension filing data; reference only.",
    "playwright": "Drives a browser: a tool.",
    "quickbooks": "Bookkeeping reports read through a browser: numbers to look up, nothing waits on him.",
    "supabase": "Database administration, and its connection does not start (it needs signing in again).",
    "treg": "Paid external data and generation tools: every call costs money.",
    "vercel": "Its connection does not start on the server (it needs signing in again), so its tools could not be read.",
    "whatsapp": "WhatsApp messages and groups already arrive in the inbox as messages.",
    "webhooks": "External events already arrive in the inbox by webhook as they happen.",
    **private("feedspecs", "not_sources", {}),   # the owner's own connections, with their reasons
}


class NotSetUp(Exception):
    """The connection exists but cannot read yet (for example an operating-system permission is
    missing). The source is shown as not set up instead of failing, and is tried again later."""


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
             "{since_date}": (start - timedelta(days=spec.lookback_days)).date().isoformat(),
             "{today}": start.date().isoformat()}
    if isinstance(args, dict):
        return {k: render(v, spec, now) for k, v in args.items()}
    if isinstance(args, list):
        return [render(v, spec, now) for v in args]
    if isinstance(args, str):
        for k, v in fills.items():
            args = args.replace(k, v)
    return args


_ATTR = re.compile(r'([A-Za-z_][\w-]*)="([^"]*)"')


def loads(raw: str) -> Any:
    """JSON, tolerating the trailing commas some servers print."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", raw))


def xml_rows(tag: str, raw: str) -> list:
    """Each <tag a="..." b="..."> element's attributes, as one row."""
    import html
    if not re.search(r"<\w", raw):
        raise ValueError("unrecognized source response")
    return [{k: html.unescape(v) for k, v in _ATTR.findall(m.group(1))}
            for m in re.finditer(rf"<{re.escape(tag)}\s([^>]*)>", raw)]


def rows_of(spec: Spec, raw: str) -> list:
    from . import feeds
    if spec.xml_tag:
        return xml_rows(spec.xml_tag, raw)
    if not spec.lists:
        return feeds.rows(raw)
    try:
        data = loads(raw)
    except json.JSONDecodeError:
        # A server that answers with one row after another (one JSON object per row, no object around
        # them) is read row by row. Such an answer with no rows at all is only fine for a source that
        # may be empty; otherwise it is not an answer this spec recognizes.
        found = feeds.rows(raw, *spec.lists)
        if not found and not spec.empty_ok:
            raise ValueError("unrecognized source response") from None
        # Rows that came without their list around them belong to the spec's first (usually only) list.
        return [{**r, "_list": spec.lists[0].replace("_", " ")} for r in found]
    if not isinstance(data, dict):
        raise ValueError("unrecognized source response")
    if data.get("error") or data.get("ok") is False or data.get("success") is False:
        said = f"{data.get('error')} {data.get('message')}"
        if re.search(r"\b(?:401|403)\b|forbidden|unauthori[sz]ed|not authorized", said, re.I):
            raise NotSetUp()      # the connection's sign-in does not allow this read
        raise ValueError("source reported an error")
    out = []
    found = False
    for key in spec.lists:
        part = data.get(key)
        if isinstance(part, list):
            found = True
            out += [{**r, "_list": key.replace("_", " ")} for r in part if isinstance(r, dict)]
    if not found and not spec.empty_ok:
        raise ValueError("unrecognized source response")
    if spec.errors_key and not out and data.get(spec.errors_key):
        raise ValueError("source could not look")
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


def own_bot_ids() -> list:
    """The assistant's own Telegram bot (the number before the colon in its token): groups it is
    in already reach it directly, so the owner-account feed leaves them out."""
    import os
    head = str(os.environ.get("TELEGRAM_BOT_TOKEN") or "").split(":", 1)[0]
    return [int(head)] if head.isdigit() else []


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
        since=now - CHAT_WINDOW, skip=sorted(covered), exclude=accountledger.exclude_pattern(),
        bots=own_bot_ids())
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
            if m.get("out") is False and not m.get("bot") and now - CHAT_WINDOW < at <= now:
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


_MAC_CHAT = re.compile(r"^- (?P<title>.+?)  \[(?P<service>[^\]]*)\]  id=(?P<id>\S+)  (?P<when>\S*)\s*$")
_MAC_LAST = re.compile(r"^  last: (?P<last>.*)$")
MAC_BLOCKED = re.compile(r"full disk access|switched off|not on this mac|did not let", re.I)


def mac_chats(text: str) -> list:
    """The Mac link's recent-chats listing as rows: title, id, when, the last message."""
    rows, cur = [], None
    for line in str(text or "").splitlines():
        m = _MAC_CHAT.match(line)
        if m:
            cur = dict(m.groupdict(), last="")
            rows.append(cur)
            continue
        m = _MAC_LAST.match(line)
        if m and cur is not None:
            cur["last"] = m.group("last")
    return rows


async def mac_messages(now: float) -> list:
    """His Messages on the Mac (iMessage and SMS), through the Mac link's read-only recent-chats
    listing: a chat whose newest message is someone else's, in the last two hours, is an item.
    The Mac side already leaves out every chat that may concern patient data; titles matching the
    patient-data pattern are dropped here again. A Mac that cannot read Messages yet (no Full Disk
    Access, or Messages switched off on the link) is "not set up", not failing."""
    import asyncio
    from .. import accountledger
    from . import feeds, macmessages
    res = await asyncio.to_thread(macmessages.request, "chats", {"limit": 30})
    if not res.get("ok"):
        if MAC_BLOCKED.search(str(res.get("reason") or "")):
            raise NotSetUp()
        raise ValueError("the Mac link did not answer")
    mine = macmessages.owner_name() + ":"
    out = []
    for row in mac_chats(res.get("text") or ""):
        at = epoch(row["when"])
        last = row["last"].strip()
        if (not last or last.startswith(mine) or accountledger.excluded(row["title"])
                or not at or now - at > CHAT_WINDOW):
            continue
        it = feeds.item(f"mac:{row['id']}:{feeds.digest([row['when'], last])[:16]}",
                        f"{row['title']}: {last}", row["when"], row["service"])
        out.append(it)
    return out


CUSTOM_FETCH = {"telegram": telegram, "mac_messages": mac_messages}


def custom_available(name: str) -> bool:
    if name == "telegram":
        # The owner's own account: only where the work-team ledger runs (Blatbot, never the team brain).
        from .. import accountledger
        return accountledger.enabled()
    if name == "mac_messages":
        # Blatbot only, and only with MAC_MESSAGES_ENABLED: whether the Mac can actually read is
        # learned by polling (NotSetUp), so granting the permission later needs no change here.
        from .hosttools import mac_messages_enabled
        return mac_messages_enabled()
    return False


def custom_systems(name: str) -> list:
    return {"telegram": ["telegram_account"], "mac_messages": [OWNER_GOOGLE_SYSTEM]}.get(name, [])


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
    return list(spec.systems) if spec else custom_systems(source)


def is_chat(source: str) -> bool:
    spec = by_name().get(source)
    return source == "telegram" or bool(spec and spec.chat)

