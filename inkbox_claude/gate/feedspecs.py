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

A source that needs more than one read (the deal-team application's meeting notes: the calendar days, then the notes
of each meeting) names a function in MULTI_FETCH instead; it is still one row here and the same read-only limits hold
(`extra_tools` are checked and listed like the main tool). A source may also say who the owner is in its connection
(`identity_tool`) so that his own actions are left out (`own`, `mine`), and may carry facts on its items (`from_f`,
`deal_f`, `says_f`, `due_f`, `direct`).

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
_DEAL_SERVER = private("feedspecs", "deal_app_server", "deal-app")      # the deal-team application's connection
_DEAL_SYSTEM = private("feedspecs", "deal_app_system", "deal_app")      # its account (a scope system)
_WORK_VERCEL = private("feedspecs", "work_vercel", ["vercel-work", "work_vercel"])          # server, system
_COOLIFY = [tuple(x) for x in private("feedspecs", "coolify_instances", [["coolify", "Coolify", "coolify", "coolify"]])]
# key, server, tool, and optionally the form's own name (where its messages are sent: their To line)
_CLUB_FORMS = [tuple(x) for x in private("feedspecs", "club_contact_forms", [])]
# A tool whose name carries one of these words may change something; specs may not use it.
WRITE_WORD = re.compile(
    r"(?:^|[_-])(?:create|update|delete|remove|write|send|reply|forward|post|publish|submit|accept|decline|"
    r"cancel|manage|execute|exec|run|rerun|retry|set|add|save|upload|mark|modify|sync|install|deploy|"
    r"redeploy|stop|start|restart|approve|stage|import|ingest|log|take|revert|attach|detach|purge|invite|"
    r"grant|revoke|rotate|connect|disconnect|login|logout|navigate|click|fill|type|press|share|copy|move|"
    r"trash|archive|mute|generate|dismiss|pin|control|hold|resume|pause|terminate|assign|finish|pick|reopen|decide|apply)(?:[_-]|$)", re.I)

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
    nest: str = ""               # the rows are the lists under this key inside each element of `lists` (grouped answers)
    # What an item carries for its facts (suggestions.item_facts): who it is from, its subject (title with the
    # mandate or company it belongs to), what it says, its due date, and whether it is his by construction.
    from_f: tuple = ()           # field paths of the person (or automation) it comes from
    # A person whose name is kept in parts (a form's first and last name): the parts, joined in this order, are the
    # name the item carries as its sender (`from`). Never "An update" for an item a person wrote.
    name_f: tuple = ()
    address_f: tuple = ()        # field paths of the sender's own address (a form's email field): `from_address`
    deal_f: tuple = ()           # field paths of the mandate or company the item belongs to
    says_f: tuple = ()           # field paths of what it says (the opening of the description or comment)
    due_f: tuple = ()            # field paths of its due date
    direct: bool = False         # every row of this source is assigned to him, addressed to him or waiting on him
    # The owner's own actions are not arriving items. The caller is told by `identity_tool` (a read tool of the
    # same connection); a row is left out when any `own` path (who wrote, assigned or submitted it) is his own id,
    # and kept only when a `mine` path (who it is assigned to or waits on) is his own id.
    identity_tool: str = ""
    # When the identity read names the caller but carries no id, `people_tool` (a read of the same connection that
    # lists the people on it) gives the id of the one person with exactly that name.
    people_tool: str = ""
    own: tuple = ()
    mine: tuple = ()
    # A source that is more than one read: `fetch_with` names its function in MULTI_FETCH (it takes the spec and the
    # time and returns the items); `extra_tools` are the other read tools of the connection it calls.
    fetch_with: str = ""
    extra_tools: tuple = ()
    meeting_notes: bool = False  # the items are meeting notes (meetingnotes.is_note_source: routed on as suggested)
    # Row fields an item carries as they are, for the code that reads the item later: (item field, row path).
    carry: tuple = ()
    # Rows of these kinds (an email to answer) carry no sender at all: their sender is the email's, read by code
    # (gate/originals.py), never the row's worker, vendor, company or subject. Rows of any other kind are named by
    # their subject when no person is found (an automation run is its own name).
    no_sender_kinds: Optional[tuple] = None
    # The items are messages people sent through this source (a contact form): each carries where it was sent
    # (SENT_TO), the source's own plain name (place_name): `to_name` when the instance gives it one, else the name its
    # connection goes by. Never invented: a source with neither carries none.
    to_place: bool = False
    to_name: str = ""


SENT_TO = "sent_to"     # item field: where a person's message on a source that is not a mailbox was sent (its To)


def place_name(spec: Spec) -> str:
    """The plain name of the place a source's messages are sent to, as the instance configures it: the name it gives
    the source (`to_name`), else the name its connection goes by (cardtemplates.connection_title, the name the card's
    source line uses for the system), else the source's title. "" for a source whose items are not sent to it."""
    if not spec.to_place:
        return ""
    named = " ".join(str(spec.to_name or "").split())
    if named:
        return named[:120]
    try:
        from . import cardtemplates
        named = " ".join(str(cardtemplates.connection_title(f"mcp__{spec.server}__{spec.tool}") or "").split())
    except Exception:  # noqa: BLE001 - the source's own title stands in
        named = ""
    return (named or " ".join(str(spec.title or "").split()))[:120]


def contact_spec(key: str, server: str, tool: str, name: str = "") -> Spec:
    """A website's contact form as a source: each message a person sent through it, carrying who wrote it by name
    (first and last name joined: never "An update"), their own address, when, and their words whole, so it is answered
    like an email (replydraft.person_message), and where it was sent (SENT_TO: `name`, the form's own name as the
    instance gives it, else the name its connection goes by)."""
    return Spec(f"{key}_contacts", f"Site contacts ({server})", "Clubs", "people", server, tool,
                lists=("data",), empty_ok=True, id=("id",), title_f=("message",), when_f=("createdAt",),
                detail_f=("firstName", "lastName", "email", "company"), name_f=("firstName", "lastName"),
                address_f=("email",), says_f=("message",), carry=(("message", "message"),),
                interval=1800, systems=("club_websites",), to_place=True, to_name=str(name or ""))


@dataclass(frozen=True)
class Meta:
    """How one source is shown, for sources that are not specs (the original six, chats)."""
    name: str
    title: str
    group: str
    icon: str
    connection: str
    interval: float = 300
    channel: str = ""       # the channel its messages are on (gate/channels.py), when its items are messages


LEGACY = (
    Meta("mail", "Mail", "Mail", "mail", ", ".join(a["server"] for a in MAIL_ACCOUNTS) or "google", channel="email"),
    Meta("calendar", "Calendar", "Calendar", "calendar", ", ".join(a["server"] for a in MAIL_ACCOUNTS) or "google"),
    Meta("coursework", "Brightspace", "School", "school", "brightspace"),
    Meta("code", "Work repos", "Code", "code", WORK_GITHUB_SERVER),
    Meta(WORK_MAIL, "Work mail", "Mail", "mail", WORK_GOOGLE_SERVER, channel="email"),
    Meta(WORK_CHAT, "Work chats", "Chats", "chat", "telegram", channel="telegram"),
)

# Sources that are code, not a single tool call, but are still new: shown like the rest.
CUSTOM = (
    Meta("telegram", "Telegram", "Chats", "chat", "telegram", interval=300, channel="telegram"),
    Meta("mac_messages", "Messages on the Mac", "Chats", "chat", "Mac link", interval=600, channel="imessage"),
)

# What the owner himself sends from each watched mailbox (gate/outside.py): not something to do, but what settles it.
# One source per group of mailboxes, like the inboxes', so a mailbox that cannot be read never holds back the others.
SENT_MAIL, SENT_WORK_MAIL = "sent_mail", "sent_" + WORK_MAIL
DONE_ELSEWHERE = "done_elsewhere"       # the other connections: only what an open item names is looked at (gate/ownacts.py)
OWN_ACTS = (
    Meta(DONE_ELSEWHERE, "Done elsewhere", "Work", "tasks", "telegram, calendar, github, brightspace", interval=900),
    Meta(SENT_MAIL, "Sent mail", "Mail", "mail", LEGACY[0].connection),
    Meta(SENT_WORK_MAIL, "Sent work mail", "Mail", "mail", WORK_GOOGLE_SERVER),
)


def is_own_act(source: str) -> bool:
    """A source of what he did himself: its items settle open work and are never decided on as something arriving."""
    return source in {m.name for m in OWN_ACTS}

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
    # The deal-team application (read only; its connection and account come from the instance's private values).
    # Four reads, each covering what the others do not, so nothing arrives twice: what waits in the task manager
    # (without the review rows, which are the reviews source, and without the call rows, the application's own chore of
    # filing a recorded call's note under a company: the assistant never surfaces, works on or asks him about it),
    # comments assigned to him, asks waiting on him, and
    # reviews waiting on him. His own actions (what he wrote, assigned or submitted himself) are left out.
    Spec("deal_tasks", "Deal-team tasks", "Work", "tasks", _DEAL_SERVER, "list_my_tasks",
         lists=("rows",), id=("key",), version=("state", "worker", "verb", "preparing"),
         title_f=("subject", "ask"), when_f=("when",), detail_f=("verb", "ask", "worker", "deal.name"),
         # A reply row's sender is its email's (read by code, gate/originals.py), never its subject; its proposal is the
         # application's own proposed reply (a JSON string), carried as it is and parsed where it is shown.
         from_f=("worker", "vendor", "company"), deal_f=("deal.name", "company"), says_f=("proposal", "ask"),
         no_sender_kinds=("reply",),
         where=(("kind", "not_in", ("review", "call")), ("state", "in", ("open", "running"))),
         carry=(("task_kind", "kind"), ("verb", "verb"), ("deal_slug", "deal.slug"), ("mail_vendor", "source"),
                ("mail_link", "route"), ("proposal", "proposal"), ("mail_subject", "subject")),
         extra_tools=("deal_emails", "source_messages"),
         direct=True, interval=300, systems=(_DEAL_SYSTEM,)),
    Spec("deal_comments", "Deal-team comments", "Work", "chat", _DEAL_SERVER, "my_comments",
         args={"view": "assigned"}, lists=("groups",), nest="comments", id=("id",),
         version=("status", "updated_at", "owner_user_id"), title_f=("quote",), when_f=("updated_at", "created_at"),
         detail_f=("author_person.name", "author", "status_label", "deal.name"),
         from_f=("author_person.name", "author"), deal_f=("deal.name",), says_f=("quote",),
         where=(("status", "in", ("open",)),), direct=True, identity_tool="get_identity", people_tool="list_users",
         own=("author_user_id",), mine=("owner_user_id",), interval=300, systems=(_DEAL_SYSTEM,)),
    Spec("deal_asks", "Deal-team asks", "Work", "chat", _DEAL_SERVER, "my_work",
         args={"kind": "ask", "limit": 50}, lists=("items",), id=("id",), version=("status", "due"),
         title_f=("title",), when_f=("submission.submitted_at", "due"), detail_f=("author.name", "status", "deal.name"),
         from_f=("author.name",), deal_f=("deal.name",), says_f=("detail", "title"), due_f=("due",),
         where=(("kind", "in", ("ask",)),), direct=True, identity_tool="get_identity", people_tool="list_users", own=("author.id",),
         interval=300, systems=(_DEAL_SYSTEM,)),
    Spec("deal_reviews", "Deal-team reviews", "Work", "tasks", _DEAL_SERVER, "list_reviews",
         lists=("work", "preferences"), id=("id",), version=("status", "decided_at"),
         title_f=("item.text", "rule", "file.name"), when_f=("submitted_at", "created_at"),
         detail_f=("submitted_by.name", "creator.name", "file.name", "deal.name", "status"),
         from_f=("submitted_by.name", "creator.name"), deal_f=("deal.name",), says_f=("note", "item.text", "rule"),
         where=(("status", "in", ("in_review", "proposed")),), direct=True, identity_tool="get_identity", people_tool="list_users",
         own=("submitted_by.id", "creator.id"), mine=("reviewer.id",), interval=300, systems=(_DEAL_SYSTEM,)),
    # Meeting notes filed in the application (his own and any attending colleague's Granola notes are filed there
    # automatically): the calendar days of the last three, then the notes saved for each meeting that has any. A note
    # is new when it is first filed and again when its text changes (a summary is often written after the meeting).
    Spec("deal_meetings", "Deal-team meeting notes", "Meetings", "notes", _DEAL_SERVER, "calendar_day",
         extra_tools=("meeting_notes",), fetch_with="deal_meetings", meeting_notes=True, direct=False,
         interval=600, timeout=180, systems=(_DEAL_SYSTEM,)),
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
    *(contact_spec(*form[:4]) for form in _CLUB_FORMS),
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
    return ({f"mcp__{s.server}__{s.tool}" for s in SPECS}
            | {f"mcp__{s.server}__{s.identity_tool}" for s in SPECS if s.identity_tool}
            | {f"mcp__{s.server}__{s.people_tool}" for s in SPECS if s.people_tool}
            | {f"mcp__{s.server}__{t}" for s in SPECS for t in s.extra_tools})


def catalog() -> list:
    """Every source this code knows, in display order: (name, title, group, icon, connection)."""
    out = [(m.name, m.title, m.group, m.icon, m.connection) for m in LEGACY + CUSTOM + OWN_ACTS]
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
            for r in part:
                if not isinstance(r, dict):
                    continue
                if spec.nest:
                    # A grouped answer (comments by deal): the rows are inside each group; a row without its own
                    # mandate takes its group's.
                    out += [{**({"deal": r["deal"]} if r.get("deal") else {}), **c, "_list": key.replace("_", " ")}
                            for c in (r.get(spec.nest) or []) if isinstance(c, dict)]
                else:
                    out.append({**r, "_list": key.replace("_", " ")})
    if not found and not spec.empty_ok:
        raise ValueError("unrecognized source response")
    if spec.errors_key and not out and data.get(spec.errors_key):
        raise ValueError("source could not look")
    return out


_CLIP_SAYS = 400       # the same limit as suggestions.FACT_SAYS_MAX (not imported: suggestions imports this module's callers)


def theirs(spec: Spec, row: dict, me: frozenset) -> bool:
    """Whether a row reaches him: kept unless an `own` path is his own id (his own action), and, when the spec
    names `mine` paths, only when one of them is his own id (assigned to him or waiting on him)."""
    for path in spec.own:
        v = _value(row, path)
        if v not in (None, "") and str(v) in me:
            return False
    if spec.mine:
        values = [_value(row, p) for p in spec.mine]
        return any(v not in (None, "") and str(v) in me for v in values)
    return True


def items_from(spec: Spec, raw: str, now: float, me: frozenset = frozenset()) -> list:
    from . import feeds
    if (spec.own or spec.mine) and not me:
        raise ValueError("the caller is not known")      # never let his own actions through unrecognized
    out, seen = [], set()
    for row in rows_of(spec, raw):
        if not keep(spec, row) or not theirs(spec, row, me):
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
        it = feeds.item(key, text(pick(row, spec.title_f)) or spec.title, text(when), detail)
        it.update(_facts_of(spec, row, it["title"]))
        out.append(it)
    return out


def _facts_of(spec: Spec, row: dict, title: str) -> dict:
    """What the item carries for suggestions.item_facts: from, subject, gist (what it says), due, direct. Only what
    the row has; a spec with none of these adds nothing."""
    out: dict = {}
    no_sender = spec.no_sender_kinds is not None and str(row.get("kind") or "") in spec.no_sender_kinds
    who = " ".join(text(pick(row, spec.from_f)).split()) if spec.from_f and not no_sender else ""
    if not who and spec.name_f:
        # A name kept in parts (first, last): joined, so the item names the person who wrote it.
        who = " ".join(" ".join(text(_value(row, p)).split()) for p in spec.name_f if text(_value(row, p)).strip())
    if not who and spec.no_sender_kinds is not None and not no_sender:
        who = " ".join(text(row.get("subject")).split())
    if who:
        from email.utils import parseaddr
        name, address = parseaddr(who)
        who = name or (address.split("@", 1)[0].replace(".", " ").title() if "@" in address else who)
        out["from"] = who[:80]
    if spec.address_f:
        from email.utils import parseaddr
        _name, addr = parseaddr(text(pick(row, spec.address_f)))
        if "@" in addr:
            out["from_address"] = addr.strip()[:200]
    place = place_name(spec)
    if place:
        out[SENT_TO] = place          # where the message was sent: the To line of its original
    deal = " ".join(text(pick(row, spec.deal_f)).split()) if spec.deal_f else ""
    if deal:
        out["subject"] = f"{title[:150]} ({deal[:60]})"
    says = pick(row, spec.says_f) if spec.says_f else ""
    if says:
        # A value that is JSON (a proposal) is its text, never raw data (cardrules.plain_value).
        from .cardrules import plain_value
        says = plain_value(says)
    says = " ".join(str(says or "").split())
    if says:
        out["gist"] = says[:_CLIP_SAYS]
    due = text(pick(row, spec.due_f)) if spec.due_f else ""
    if due:
        out["due"] = due
    if spec.direct:
        out["direct"] = True
    for field_name, path in spec.carry:
        v = _value(row, path)
        if v not in (None, "", [], {}):
            out[field_name] = v if isinstance(v, (str, int, float, bool)) else json.dumps(v, default=str)
    return out


# The caller's own id in a connection, asked once an hour (a read tool of the same connection).
_SELF: dict = {}
SELF_TTL = 3600


def _same_name(a: Any, b: Any) -> bool:
    a, b = " ".join(text(a).split()).lower(), " ".join(text(b).split()).lower()
    return bool(a) and a == b


async def owner_ids(spec: Spec, now: float) -> frozenset:
    """His own id(s) in the spec's connection, from its identity read. An identity read that names him without an
    id is settled by the connection's list of people (`people_tool`): the id of the one person with exactly that
    name; nobody or more than one leaves him unknown. Raises when it cannot be told, so a poll that cannot
    recognize his own actions fails and is tried again instead of passing them through."""
    from . import feeds
    known = _SELF.get(spec.server)
    if known and now - known[0] < SELF_TTL:
        return known[1]
    raw = await feeds.call(f"mcp__{spec.server}__{spec.identity_tool}", {})
    data = loads(raw)
    data = data if isinstance(data, dict) else {}
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    ident = data.get("id") or user.get("id")
    name = data.get("name") or user.get("name")
    if ident in (None, "") and name and spec.people_tool:
        listed = loads(await feeds.call(f"mcp__{spec.server}__{spec.people_tool}", {}))
        people = listed.get("users") if isinstance(listed, dict) else listed
        same = [p for p in (people if isinstance(people, list) else [])
                if isinstance(p, dict) and p.get("id") not in (None, "") and _same_name(p.get("name"), name)]
        if len(same) == 1:
            ident = same[0]["id"]
    if ident in (None, ""):
        raise ValueError("the caller is not known")
    ids = frozenset({str(ident)})
    _SELF[spec.server] = (now, ids)
    return ids


MEETING_LOOKBACK_DAYS = 3        # calendar days looked at for notes filed or changed
MEETING_MAX_EVENTS = 30          # meetings whose notes are read in one look


def _names(raw: Any) -> list:
    """People as names, up to 20 (the same field a stored meeting note carries): a list of names or of people."""
    out = []
    for p in raw if isinstance(raw, list) else []:
        name = text(p.get("name") if isinstance(p, dict) else p).strip()
        if name:
            out.append(" ".join(name.split()))
    return list(dict.fromkeys(out))[:20]


def meeting_items(day_answers: list, notes_of: dict, now: float) -> list:
    """The feed items of the meetings read: `day_answers` are calendar_day answers (parsed), `notes_of` maps an event
    id to its meeting_notes answer (parsed). One item per saved note, keyed by the note's own id; its version is a
    digest of its text and its updated time. A note that matches the patient-data rule is left out."""
    from . import feeds, meetingnotes
    out, seen = [], set()
    for day in day_answers:
        cal = day.get("calendar") if isinstance(day, dict) else None
        for ev in (cal.get("events") if isinstance(cal, dict) else None) or []:
            if not isinstance(ev, dict) or ev.get("private") or ev.get("id") in seen:
                continue
            seen.add(ev.get("id"))
            answer = notes_of.get(str(ev.get("id")))
            for n, entry in enumerate((answer or {}).get("notes") or []):
                if not isinstance(entry, dict):
                    continue
                note = entry.get("note") if isinstance(entry.get("note"), dict) else entry
                body = "\n\n".join(t for t in (text(pick(note, ("summary", "content", "text", "body", "markdown"))),
                                                text(pick(note, ("private_notes", "my_notes")))) if t.strip())
                title = " ".join(text(pick(note, ("title", "name")) or ev.get("title")).split()) or "Meeting"
                attendees = _names(note.get("attendees") or entry.get("people") or ev.get("attendees"))
                held = epoch(ev.get("start"))
                if meetingnotes.excluded({"title": title, "held_at": held, "attendees": attendees,
                                          "summary": body, "private_notes": ""}):
                    continue
                nid = text(pick(note, ("id",)) or pick(entry, ("id", "note_id")) or f"{ev.get('id')}-{n}")
                updated = text(pick(note, ("updated_at", "modified_at", "created_at")))
                filed = " ".join(text(pick(entry, ("deal.name", "mandate.name", "company.name", "company"))
                                      or pick(ev, ("deal.name",))).split())
                marked = meetingnotes.next_step_lines(body)
                steps = [t for t, _ in marked]
                it = feeds.item(f"deal_meetings:{nid}:{feeds.digest([body, updated])[:16]}", title,
                                text(ev.get("start")), "; ".join(t for t in (filed, ", ".join(attendees[:5])) if t))
                it.update({"subject": f"{title} ({filed})" if filed else title, "gist": " ".join(body.split())[:_CLIP_SAYS],
                           "attendees": attendees, "next_steps": steps,
                           "next_steps_detail": [d for _, d in marked], "held_at": held})
                out.append(it)
    return out


async def deal_meetings(spec: Spec, now: float) -> list:
    from . import feeds
    start = datetime.fromtimestamp(now, timezone.utc).date()
    days = []
    for back in range(MEETING_LOOKBACK_DAYS):
        raw = await feeds.call(f"mcp__{spec.server}__{spec.tool}", {"date": (start - timedelta(days=back)).isoformat()})
        data = loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("calendar"), dict):
            raise ValueError("unrecognized source response")
        days.append(data)
    notes_of: dict = {}
    asked = 0
    for day in days:
        for ev in day["calendar"].get("events") or []:
            if (isinstance(ev, dict) and not ev.get("private") and (ev.get("notes_count") or 0) > 0
                    and epoch(ev.get("start")) <= now and asked < MEETING_MAX_EVENTS):
                asked += 1
                try:
                    notes_of[str(ev["id"])] = loads(await feeds.call(f"mcp__{spec.server}__{spec.extra_tools[0]}",
                                                                      {"event": ev["id"]}))
                except (ValueError, KeyError):
                    continue      # one meeting that cannot be read (private, refused) is not a failed look
    return meeting_items(days, notes_of, now)


MULTI_FETCH = {"deal_meetings": deal_meetings}


def fetcher(spec: Spec) -> Callable[[float], Awaitable[list]]:
    async def fetch(now: float) -> list:
        from . import feeds
        if spec.fetch_with:
            return await MULTI_FETCH[spec.fetch_with](spec, now)
        me = await owner_ids(spec, now) if spec.identity_tool else frozenset()
        raw = await feeds.call(f"mcp__{spec.server}__{spec.tool}", render(spec.args, spec, now))
        return items_from(spec, raw, now, me)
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
                                datetime.fromtimestamp(at, timezone.utc).isoformat(), said=m.get("text") or "")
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
    if PATIENT.search(spec.server) or any(WRITE_WORD.search(t) for t in (spec.tool, spec.identity_tool, spec.people_tool, *spec.extra_tools)):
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

