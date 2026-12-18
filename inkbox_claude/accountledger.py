"""Account ledger: the owner's own Telegram conversations with a team, written into Blatbot's
long-term memory graph (gate/graphmem.py, the self-hosted Graphiti group).

Rule (2026-12-07): every conversation with anyone on the owner's team goes into the bot's memory.

The bot only sees the chats it was added to. Most team conversations happen on the owner's own
account, so this reads them through the same read-only reader as the `telegram_read` scope
(gate/tgread.py: a fresh subprocess per call into ~/blatbot/telegram-user, which never sends,
edits, deletes or marks anything read) and writes them to the graph as dated transcripts.

  ACCOUNT_LEDGER=1          switch; off by default. Blatbot only: it refuses to run when long-term
                            memory is another team's brain (the team brain backend, a ledger
                            instance), so team content can never reach that brain from here.
  ACCOUNT_LEDGER_ROLES      comma-separated role names whose people are the team
                            (default: the private folder's, else "teammate"); their Telegram contacts are the anchors.
  ACCOUNT_LEDGER_EVERY      seconds between sweeps (default 300).
  ACCOUNT_LEDGER_EXCLUDE    regex of chat titles never read (default: patient-data words, the product
                            names here plus the owner's own from the private folder).

Two lists come out of one sweep:

  the inbox feed (FEED)         the people holding one of ACCOUNT_LEDGER_ROLES, plus every member of
                                a group in which at least two of them sit; a direct chat with any of
                                them and every group with any of them in it (select()).
  the brain                     Rule (2026-12-10): only the chats adjacent to the team, chosen by a
                                role. The people holding the team's memory grant (role TEAM,
                                `memory:team:<TEAM>`, gate/brainaccess.py): a direct chat with one of
                                them, and a group in which at least two of them sit (team_select()).
                                Adding a person to the role is the only step to include their chats.
                                Nothing else on the account is written to memory.

  a bound chat                  Rule (2026-12-15): a group chat the owner bound to a role (gate/chatroles.py). Its
                                member list is read every sweep (never the six-hour cache) and kept under
                                state["bound"] with the time of the last good read; the chat is written to the brain
                                like a team's chat, its access entry marked "bound" (read by who is in it now). A member
                                with no person record gets one (their Telegram name and id, Store.index_person: never a
                                role). Binding a chat is the owner's own step; a team's chat is never bound by this.

Channels and bots are never read.

Who reads it: each episode is named tgacct-<chat>-<first id>-<last id> and labelled "access
team:<TEAM>" (members of that chat only). Every sweep rewrites state["access"], the team's chat list
with each chat's member ids, which gate/brainaccess.py reads: the owner reads every episode, a
person holding the team's role reads the episodes of the team chats they are a member of, and
nobody else reads any of them. A chat that drops off the list (someone left the role) is owner-only
again at once, also for what was already written.

State (cursor per chat, group membership cache) is in $INKBOX_CLAUDE_HOME/account-ledger.json.
A chat's cursor moves only after Graphiti accepted its episodes, so an outage delays, never drops.
The first sweeps backfill each chat's whole history, a capped number of episodes per sweep so the
graph's own queue keeps up with live messages.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set
from zoneinfo import ZoneInfo

from .config import env_flag, state_dir
from .gate import graphmem
from .instance import OWNER_FIRST, private

logger = logging.getLogger(__name__)

# The owner's team: its role names, the brain's team name (gate/brainaccess.py; its role holds
# memory:team:<TEAM>) and the inbox feed its chats go to, from the private folder.
DEFAULT_ROLES = str(private("accountledger", "roles", "teammate"))
TEAM = str(private("accountledger", "team", "team"))
FEED = str(private("accountledger", "feed", "team_chat"))
DEFAULT_EVERY = 300.0
FIRST_DELAY = 60.0
# Chat titles never read (patient data): the owner's own names for his (private, "exclude_extra") and the
# products and words anyone's would carry. Both always apply.
_EXCLUDE_GENERIC = r"advancedmd|availity|patient|clinic|medical|\bphi\b"
_EXCLUDE_EXTRA = str(private("accountledger", "exclude_extra", "") or "")
DEFAULT_EXCLUDE = (_EXCLUDE_EXTRA + "|" if _EXCLUDE_EXTRA else "") + _EXCLUDE_GENERIC
MEMBERS_TTL = 6 * 3600          # a group's member list is re-read at most every six hours
DIALOG_LIMIT = 300
READ_LIMIT = 400                # messages read from one chat in one sweep
EPISODE_CHARS = 4000            # one episode = one chat, one local day, at most this much text
MAX_EPISODES_PER_CHAT = 10      # per sweep
MAX_EPISODES_PER_SWEEP = 30
TZ = "America/New_York"
SUBPROCESS_TIMEOUT = 180.0
SEARCH_TIMEOUT = 30.0           # a word search is someone waiting on a page or a run: never the sweep's long budget


def enabled() -> bool:
    """On only when switched on and memory is this instance's own graph (never the team brain)."""
    return env_flag("ACCOUNT_LEDGER") and graphmem.backend() != graphmem.TEAM_BRAIN and graphmem.enabled()


def roles() -> Set[str]:
    raw = os.getenv("ACCOUNT_LEDGER_ROLES") or DEFAULT_ROLES
    return {r.strip().lower() for r in raw.split(",") if r.strip()}


def exclude_pattern() -> str:
    """The chat-title pattern never read; the default when the configured one is not valid."""
    pat = os.getenv("ACCOUNT_LEDGER_EXCLUDE") or DEFAULT_EXCLUDE
    try:
        re.compile(pat)
        return pat
    except re.error:
        return DEFAULT_EXCLUDE


def excluded(title: str) -> bool:
    pat = os.getenv("ACCOUNT_LEDGER_EXCLUDE") or DEFAULT_EXCLUDE
    try:
        return bool(re.search(pat, str(title or ""), re.IGNORECASE))
    except re.error:
        return bool(re.search(DEFAULT_EXCLUDE, str(title or ""), re.IGNORECASE))


def state_path() -> Path:
    return state_dir() / "account-ledger.json"


def load_state(path: Optional[Path] = None) -> Dict[str, Any]:
    p = path or state_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("cursors", {})
            data.setdefault("members", {})
            data.setdefault("chats", {})
            return data
    except (OSError, ValueError):
        pass
    return {"cursors": {}, "members": {}, "chats": {}}


def save_state(state: Dict[str, Any], path: Optional[Path] = None) -> None:
    p = path or state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


# --- who is on the team, which chats are theirs ------------------------------------------------

def _held(p: Dict[str, Any]) -> Set[str]:
    """The roles a person holds: by hand (the role field may list several, comma-separated) and through a bound chat."""
    held = {r.strip().lower() for r in str(p.get("role") or "").split(",") if r.strip()}
    return held | {str(r).strip().lower() for r in p.get("chat_roles") or [] if str(r).strip()}


def role_telegram_ids(people: Iterable[Dict[str, Any]], wanted: Set[str]) -> Set[int]:
    """Telegram user ids of the people holding one of the wanted roles."""
    out: Set[int] = set()
    for p in people or []:
        held = _held(p)
        if not held & wanted:
            continue
        for c in p.get("contacts") or []:
            v = str(c.get("value") or "").strip()
            if str(c.get("kind") or "") == "telegram" and v.lstrip("-").isdigit():
                out.add(int(v))
    return out


def select(dialogs: List[Dict[str, Any]], members: Dict[str, List[int]], anchors: Set[int]):
    """(team ids, chosen dialogs). The team is the anchors plus every member of a group holding
    two or more anchors; chosen are direct chats with a team member and groups with one in them."""
    team: Set[int] = set(anchors)
    for d in dialogs:
        if d.get("kind") == "group":
            ids = set(members.get(str(d["id"])) or [])
            if len(ids & anchors) >= 2:
                team |= ids
    chosen = []
    for d in dialogs:
        if excluded(d.get("title") or ""):
            continue
        kind = d.get("kind")
        if kind == "dm" and int(d["id"]) in team:
            chosen.append(d)
        elif kind == "group" and set(members.get(str(d["id"])) or []) & team:
            chosen.append(d)
    return team, chosen


def telegram_ids(people: Iterable[Dict[str, Any]]) -> Set[int]:
    """Every Telegram id on these people's records (a group's own id can be one too)."""
    out: Set[int] = set()
    for p in people or []:
        for c in p.get("contacts") or []:
            v = str(c.get("value") or "").strip()
            if str(c.get("kind") or "") == "telegram" and v.lstrip("-").isdigit():
                out.add(int(v))
    return out


def team_select(dialogs: List[Dict[str, Any]], members: Dict[str, List[int]], anchors: Set[int]):
    """The chats written to the brain for a team: a direct chat with a person holding the team's
    role, and a group in which at least two of them sit (or whose own id is on a record holding the
    role). Members are not added to the team, so a group with one of them and strangers stays out."""
    chosen = []
    for d in dialogs:
        if excluded(d.get("title") or ""):
            continue
        kind = d.get("kind")
        if kind == "dm" and int(d["id"]) in anchors:
            chosen.append(d)
        elif kind == "group" and (int(d["id"]) in anchors
                                  or len(set(members.get(str(d["id"])) or []) & anchors) >= 2):
            chosen.append(d)
    return chosen


def access_list(chosen: List[Dict[str, Any]], members: Dict[str, List[int]], team: str = TEAM,
                bound: Iterable[Dict[str, Any]] = ()) -> Dict[str, Any]:
    """state["access"]: each team chat with who was in it (a direct chat: the other person), and each bound chat that
    is not a team chat, marked "bound" (gate/brainaccess.py reads who is in it now, not these members)."""
    out = {}
    for d in chosen:
        ids = [int(d["id"])] if d.get("kind") == "dm" else [int(i) for i in members.get(str(d["id"])) or []]
        out[str(d["id"])] = {"team": team, "members": sorted(set(ids)), "title": d.get("title") or ""}
    for d in bound:
        if str(d["id"]) in out:
            out[str(d["id"])]["bound"] = True
            continue
        out[str(d["id"])] = {"team": "", "members": [], "title": d.get("title") or "", "bound": True}
    return out


def bound_dialogs(dialogs: List[Dict[str, Any]], bound: Dict[str, str]) -> List[Dict[str, Any]]:
    """The bound chats among the dialogs (a bound chat the listing did not show is left out: nothing to read)."""
    from .gate import chatroles
    want = {chatroles.norm_chat(c) for c in bound}
    return [d for d in dialogs if d.get("kind") == "group" and chatroles.norm_chat(d.get("id")) in want
            and not excluded(d.get("title") or "")]


def keep_bound_lists(state: Dict[str, Any], listing: Dict[str, Any], bound: Dict[str, str], now: float) -> None:
    """state["bound"]: each bound chat's member list, names and the time of its last good read. A failed read keeps
    the last list and its old time, so it ages out (gate/chatroles.py STALE_S); an unbound chat is dropped."""
    from .gate import chatroles
    kept = state.setdefault("bound", {})
    want = {chatroles.norm_chat(c): t for c, t in bound.items()}
    for key in list(kept):
        if key not in want:
            del kept[key]
    titles = {chatroles.norm_chat(d.get("id")): d.get("title") or "" for d in listing.get("dialogs") or []}
    for key, title in want.items():
        ids = (listing.get("members") or {}).get(key)
        if ids is None:
            continue
        names = ((listing.get("names") or {}).get(key) or {})
        kept[key] = {"ids": sorted({int(i) for i in ids}), "at": now, "title": titles.get(key) or title,
                     "names": {str(k): (v.get("name") if isinstance(v, dict) else str(v or "")) for k, v in names.items()},
                     "usernames": {str(k): v.get("username") or "" for k, v in names.items() if isinstance(v, dict)}}


# --- transcripts -----------------------------------------------------------------------------

def _local(ts: float) -> datetime:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(ZoneInfo(TZ))


def _line(m: Dict[str, Any]) -> str:
    text = " ".join(str(m.get("text") or "").split())
    media = str(m.get("media") or "").strip()
    if media:
        text = (text + " " if text else "") + f"[{media}]"
    who = str(m.get("sender_name") or "someone").strip() or "someone"
    return f"[{_local(m['at']).strftime('%H:%M')}] {who}: {text}" if text else ""


def chunks(messages: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Messages (oldest first) cut into one-day, size-capped runs."""
    out: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = []
    size, day = 0, None
    for m in messages:
        line = _line(m)
        d = _local(m["at"]).date()
        if cur and (d != day or size + len(line) > EPISODE_CHARS):
            out.append(cur)
            cur, size = [], 0
        cur.append(m)
        size += len(line) + 1
        day = d
    if cur:
        out.append(cur)
    return out


def episode(chat: Dict[str, Any], run: List[Dict[str, Any]], label: str = "") -> Optional[Dict[str, Any]]:
    """One run of messages as the body Graphiti's POST /messages takes; None when it has no text. `label` is the
    access text (default: the team's chat, members only)."""
    lines = [ln for ln in (_line(m) for m in run) if ln]
    if not lines:
        return None
    title = " ".join(str(chat.get("title") or chat.get("id")).split())
    where = f"direct chat with {title}" if chat.get("kind") == "dm" else f"group chat {title}"
    day = _local(run[0]["at"]).strftime("%Y-%m-%d")
    body = f"Telegram {where}, {day} (times US Eastern):\n" + "\n".join(lines)
    return {"group_id": graphmem.SHARED_GROUP, "messages": [{
        "content": body, "role_type": "user", "role": f"Telegram {where}",
        "timestamp": datetime.fromtimestamp(float(run[0]["at"]), tz=timezone.utc).isoformat(),
        "name": f"tgacct-{chat['id']}-{run[0]['id']}-{run[-1]['id']}",
        "source_description": f"{OWNER_FIRST}'s own Telegram account, {where}, {day}; "
                              + graphmem.brainaccess.label_text(label or f"team:{TEAM}, members of this chat"),
    }]}


# --- the reader (the owner's account, read-only) -----------------------------------------------

_DIALOGS_SCRIPT = r"""
import sys, json, asyncio, time
import server

def _name(p):
    return " ".join(x for x in [getattr(p, "first_name", None), getattr(p, "last_name", None)] if x) \
        or getattr(p, "username", None) or ""

async def main():
    args = json.loads(sys.argv[1])
    fresh = set(str(x) for x in args.get("fresh") or [])
    bound = set(str(x) for x in args.get("bound") or [])
    c = await server.client()
    me = await c.get_me()
    out, members, names = [], {}, {}

    async def read_members(key, entity):
        try:
            ps = await c.get_participants(entity, limit=500)
            people = [p for p in ps if not getattr(p, "bot", False) and p.id != me.id]
            members[key] = [p.id for p in people]
            if key in bound:
                names[key] = {str(p.id): {"name": _name(p), "username": getattr(p, "username", None) or ""}
                              for p in people}
        except Exception as exc:
            members[key] = None

    async for d in c.iter_dialogs(limit=int(args.get("limit") or 300)):
        kind = server._kind(d)
        top = getattr(d.message, "id", 0) or 0
        out.append({"id": d.id, "title": d.name or "", "kind": kind, "top_id": top,
                    "last_at": d.date.timestamp() if d.date else None})
        if kind == "group" and (str(d.id) not in fresh or str(d.id) in bound):
            await read_members(str(d.id), d.entity)
    for key in sorted(bound - {str(d["id"]) for d in out}):
        # A bound chat beyond the newest dialogs is still read.
        try:
            ent = await c.get_entity(int(key))
            out.append({"id": int(key), "title": getattr(ent, "title", "") or "", "kind": "group", "top_id": None,
                        "last_at": None})
            await read_members(key, ent)
        except Exception as exc:
            members[key] = None
    print(json.dumps({"dialogs": out, "members": members, "names": names}))

asyncio.run(main())
"""

_READ_SCRIPT = r"""
import sys, json, asyncio
import server

def _media(m):
    if not m.media:
        return ""
    if m.photo:
        return "photo"
    f = m.file
    name = (getattr(f, "name", None) or "") if f else ""
    if m.voice:
        return "voice note"
    if m.video:
        return "video" + (": " + name if name else "")
    if m.document:
        return "file" + (": " + name if name else "")
    return "attachment"

async def main():
    args = json.loads(sys.argv[1])
    c = await server.client()
    ent = await server._entity(c, args["chat"])
    after = int(args.get("after") or 0)
    msgs = []
    past = 0
    async for m in c.iter_messages(ent, min_id=after, reverse=not args.get("live", False),
                                   limit=None if args.get("live") else int(args.get("limit") or 400)):
        if args.get('live') and m.date.timestamp() <= float(args.get('since') or 0):
            past += 1
            if past > 5:
                break
        if getattr(m, "action", None) is not None:
            continue
        s = m.sender
        if s is None:
            try:
                s = await m.get_sender()
            except Exception:
                s = None
        name = " ".join(x for x in [getattr(s, "first_name", None), getattr(s, "last_name", None)] if x) \
            or getattr(s, "title", None) or getattr(s, "username", None) or "someone"
        msgs.append({"id": m.id, "at": m.date.timestamp(), "sender_id": m.sender_id,
                     "sender_name": name, "text": m.message or "", "media": _media(m), "out": bool(m.out)})
    print(json.dumps({"messages": msgs}))

asyncio.run(main())
"""


# Every direct chat and group active since a time, with its newest messages, in one session
# (the "telegram" feed, gate/feedspecs.py). Read-only: lists dialogs and reads messages; never
# marks anything read. Bots, channels, Saved Messages, archived chats, the chats in "skip",
# titles matching "exclude", and groups the assistant's own bot is a member of (it already hears
# those itself) are never read; a message a bot sent is marked so the caller can leave it out.
_RECENT_SCRIPT = r"""
import sys, json, asyncio, re
import server

def _media(m):
    if not m.media:
        return ""
    if m.photo:
        return "photo"
    f = m.file
    name = (getattr(f, "name", None) or "") if f else ""
    if m.voice:
        return "voice note"
    if m.video:
        return "video" + (": " + name if name else "")
    if m.document:
        return "file" + (": " + name if name else "")
    return "attachment"

async def has_member(c, d, uid):
    try:
        if getattr(d.entity, "megagroup", False):
            from telethon.tl.functions.channels import GetParticipantRequest
            await c(GetParticipantRequest(d.entity, await c.get_input_entity(uid)))
            return True
        return any(p.id == uid for p in await c.get_participants(d.entity, limit=300))
    except Exception:
        return False

async def main():
    args = json.loads(sys.argv[1])
    since = float(args.get("since") or 0)
    skip = set(str(x) for x in args.get("skip") or [])
    bots = [int(x) for x in args.get("bots") or []]
    pat = args.get("exclude") or ""
    per = int(args.get("per_chat") or 12)
    c = await server.client()
    me = await c.get_me()
    out = []
    async for d in c.iter_dialogs(limit=int(args.get("limit") or 150), archived=False):
        kind = server._kind(d)
        if kind not in ("dm", "group") or str(d.id) in skip or d.id == me.id:
            continue
        if not d.date or d.date.timestamp() < since:
            continue
        title = d.name or ""
        if pat and re.search(pat, title, re.I):
            continue
        member = False
        for b in bots if kind == "group" else []:
            if await has_member(c, d, b):
                member = True
                break
        if member:
            continue
        msgs = []
        async for m in c.iter_messages(d.entity, limit=per):
            if getattr(m, "action", None) is not None:
                continue
            s = m.sender
            if s is None:
                try:
                    s = await m.get_sender()
                except Exception:
                    s = None
            name = " ".join(x for x in [getattr(s, "first_name", None), getattr(s, "last_name", None)] if x) \
                or getattr(s, "title", None) or getattr(s, "username", None) or "someone"
            msgs.append({"id": m.id, "at": m.date.timestamp(), "sender_name": name,
                         "text": m.message or "", "media": _media(m), "out": bool(m.out),
                         "bot": bool(getattr(s, "bot", False)) or (m.sender_id in bots)})
        out.append({"id": d.id, "title": title, "kind": kind, "messages": msgs})
    print(json.dumps({"chats": out}))

asyncio.run(main())
"""


class Reader:
    """What a sweep needs from the owner's account. Read-only by construction: listing dialogs and
    their members, and reading messages after an id. Tests substitute a fake."""

    async def dialogs(self, fresh: List[str], limit: int, bound: Iterable[str] = ()) -> Dict[str, Any]:
        raise NotImplementedError

    async def read(self, chat: Any, after: int, limit: int) -> List[Dict[str, Any]]:
        raise NotImplementedError

    async def search(self, chats: List[Any], query: str, limit: int = 20) -> Dict[str, Any]:
        """{chat: [message ids]} of the messages Telegram's own search finds for these words in each chat (None for a
        chat it could not search)."""
        data = await self._transport()._run(_SEARCH_SCRIPT, {"chats": list(chats), "query": query, "limit": limit},
                                            timeout=SEARCH_TIMEOUT)
        return dict(data.get("found") or {})

    async def live(self, chat: Any, after: int, limit: int, since: float = 0) -> List[Dict[str, Any]]:
        # Fakes and alternative readers can page using the ordinary ascending reader.
        messages = []
        while True:
            page = await self.read(chat, after, limit)
            page = [m for m in page if int(m['id']) > after]
            messages.extend(page)
            if len(page) < limit:
                return messages
            after = max(int(m['id']) for m in page)


# A word search in the owner's own chats (Telegram's own message search, per chat), for a word search over the brain's
# Telegram episodes whose words live in Telegram (gate/pointers.py). Read-only like the rest: it lists message ids.
_SEARCH_SCRIPT = r"""
import sys, json, asyncio
import server

async def main():
    args = json.loads(sys.argv[1])
    c = await server.client()
    out = {}
    for chat in args.get("chats") or []:
        try:
            ent = await server._entity(c, chat)
            out[str(chat)] = [m.id async for m in c.iter_messages(ent, search=args["query"], limit=int(args.get("limit") or 20))]
        except Exception:
            out[str(chat)] = None
    print(json.dumps({"found": out}))

asyncio.run(main())
"""


class SubprocessReader(Reader):
    """The same subprocess transport (and lock) the telegram_read scope uses, so a sweep and a
    person's read never open the owner's session at the same time inside this process."""

    def _transport(self):
        from .gate import tgread
        t = tgread._get_transport()
        if not isinstance(t, tgread.SubprocessTransport):
            raise RuntimeError("the Telegram reader is not the subprocess transport")
        return t

    async def dialogs(self, fresh: List[str], limit: int, bound: Iterable[str] = ()) -> Dict[str, Any]:
        return await self._transport()._run(_DIALOGS_SCRIPT, {"fresh": fresh, "limit": limit, "bound": list(bound)},
                                            timeout=SUBPROCESS_TIMEOUT)

    async def read(self, chat: Any, after: int, limit: int) -> List[Dict[str, Any]]:
        data = await self._transport()._run(_READ_SCRIPT, {"chat": chat, "after": after, "limit": limit},
                                            timeout=SUBPROCESS_TIMEOUT)
        return list(data.get("messages") or [])

    async def recent_chats(self, since: float, skip: List[str], exclude: str, bots: Iterable[int] = (),
                           limit: int = 150, per_chat: int = 12) -> Dict[str, Any]:
        return await self._transport()._run(_RECENT_SCRIPT, {
            "since": since, "skip": list(skip), "exclude": exclude, "bots": [int(b) for b in bots],
            "limit": limit, "per_chat": per_chat}, timeout=SUBPROCESS_TIMEOUT)

    async def search(self, chats: List[Any], query: str, limit: int = 20) -> Dict[str, Any]:
        """{chat: [message ids]} of the messages Telegram's own search finds for these words in each chat (None for a
        chat it could not search)."""
        data = await self._transport()._run(_SEARCH_SCRIPT, {"chats": list(chats), "query": query, "limit": limit},
                                            timeout=SEARCH_TIMEOUT)
        return dict(data.get("found") or {})

    async def live(self, chat: Any, after: int, limit: int, since: float = 0) -> List[Dict[str, Any]]:
        data = await self._transport()._run(_READ_SCRIPT,
            {"chat": chat, "after": after, "limit": limit, "live": True, "since": since}, timeout=SUBPROCESS_TIMEOUT)
        return list(data.get("messages") or [])


async def _events(manager: Any, reader: Reader, state: Dict[str, Any],
                  chosen: List[Dict[str, Any]], now: float) -> None:
    from .gate import feeds
    if not feeds.settings.get('GATE_FEEDS') or FEED in feeds.disabled():
        return
    cursors = state.setdefault('event_cursors', {})
    contexts = state.setdefault('event_context', {})
    last_out = state.setdefault('event_last_out', {})
    pending = []
    updates = {}
    for chat in chosen:
        key = str(chat['id'])
        after = int(cursors.get(key) or 0)
        try:
            msgs = sorted((m for m in await reader.live(chat['id'], after, READ_LIMIT,
                                                       max(state['events_started_at'], now - 7200))
                           if int(m['id']) > after), key=lambda m: int(m['id']))
            context = list(contexts.get(key) or [])
            for m in msgs:
                at = float(m['at'])
                if m.get('out') is True:
                    last_out[key] = max(float(last_out.get(key) or 0), at)
                if (state['events_started_at'] < at <= now and now - at <= 7200
                        and m.get('out') is False):
                    it = feeds.item(f"{key}:{m['id']}",
                                    f"{m.get('sender_name') or 'someone'}: {m.get('text') or m.get('media') or ''}",
                                    datetime.fromtimestamp(at, timezone.utc).isoformat())
                    it['detail'] = str(chat.get('title') or '') + ('\n' + '\n'.join(context[-5:]) if context else '')
                    if last_out.get(key):
                        it['owner_last_at'] = float(last_out[key])
                    pending.append(it)
                line = _line(m)
                if line:
                    context = (context + [line[:1000]])[-5:]
            updates[key] = (max([after] + [int(m['id']) for m in msgs]), context)
        except Exception as exc:
            state['last']['errors'] += 1
            logger.warning('[account-ledger] event read failed (%s)', type(exc).__name__)
    # Graph cursors never govern delivery. A failed inbox leaves only event cursors unchanged.
    await feeds.submit(manager, FEED, pending, now=now)
    for key, (cursor, context) in updates.items():
        cursors[key] = cursor
        contexts[key] = context


# --- one sweep --------------------------------------------------------------------------------

def _post(payload: Dict[str, Any]) -> bool:
    return graphmem.write_now(payload)


async def sweep(people: List[Dict[str, Any]], reader: Reader, state: Dict[str, Any],
                post: Callable[[Dict[str, Any]], bool] = _post, now: Optional[float] = None,
                manager: Any = None, team_people: Optional[List[Dict[str, Any]]] = None,
                bound: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Read what is new in every team chat and every bound chat and write it. Mutates and returns `state`; the
    returned dict also carries this sweep's counts under "last". team_people are the people
    holding the brain team's grant (Store.team_people); left out, the people whose role is
    named TEAM. bound is the bound group chats (Store.bound_chats: chat id -> title)."""
    now = time.time() if now is None else now
    if graphmem.backend() == graphmem.TEAM_BRAIN:
        return state
    if manager is not None:
        state.setdefault('events_started_at', now)
    anchors = role_telegram_ids(people, roles())
    if team_people is None:
        team_people = [p for p in people or [] if TEAM in _held(p)]
    team_anchors = telegram_ids(team_people)
    bound = dict(bound or {})
    counts = {"chats": 0, "episodes": 0, "messages": 0, "errors": 0, "at": now}
    state["last"] = counts
    if not bound:
        state.pop("bound", None)
    if not anchors and not team_anchors and not bound:
        state["access"] = {}
        return state
    fresh = [k for k, v in (state.get("members") or {}).items()
             if isinstance(v, dict) and v.get("ids") is not None and now - float(v.get("at") or 0) < MEMBERS_TTL]
    # A reader that knows no bound chats (an older fake) is asked the old way.
    listing = (await reader.dialogs(fresh, DIALOG_LIMIT, bound=sorted(bound)) if bound
               else await reader.dialogs(fresh, DIALOG_LIMIT))
    for k, ids in (listing.get("members") or {}).items():
        if ids is not None:
            state["members"][str(k)] = {"ids": [int(i) for i in ids], "at": now}
    if bound:
        keep_bound_lists(state, listing, bound, now)
    members = {k: v.get("ids") or [] for k, v in state["members"].items() if isinstance(v, dict)}
    dialogs = list(listing.get("dialogs") or [])
    _team, chosen = select(dialogs, members, anchors)
    brain = team_select(dialogs, members, team_anchors)
    bound_chats = bound_dialogs(dialogs, bound)
    # Written before anything else, so reads follow the role at once (gate/brainaccess.py).
    state["access"] = access_list(brain, members, bound=bound_chats)
    graphmem.brainaccess.clear_cache()
    team_ids = {str(d["id"]) for d in brain}
    brain = brain + [d for d in bound_chats if str(d["id"]) not in team_ids]
    if manager is not None:
        try:
            await _events(manager, reader, state, chosen, now)
        except Exception as exc:
            counts['errors'] += 1
            logger.warning('[account-ledger] inbox failed (%s)', type(exc).__name__)
    budget = MAX_EPISODES_PER_SWEEP
    for d in brain:
        if budget <= 0:
            break
        key = str(d["id"])
        state["chats"][key] = {"title": d.get("title") or "", "kind": d.get("kind")}
        after = int(state["cursors"].get(key) or 0)
        if d.get("top_id") and int(d["top_id"]) <= after:
            continue
        counts["chats"] += 1
        try:
            msgs = await reader.read(d["id"], after, READ_LIMIT)
        except Exception as exc:  # noqa: BLE001 - one chat failing never stops the others
            counts["errors"] += 1
            logger.warning("[account-ledger] could not read chat %s: %s", key, exc)
            continue
        msgs = sorted((m for m in msgs if int(m.get("id") or 0) > after), key=lambda m: int(m["id"]))
        if not msgs and d.get("top_id"):
            # Only service messages (or nothing readable) since the cursor: do not re-read it.
            state["cursors"][key] = max(after, int(d["top_id"]))
            continue
        written = 0
        label = "" if key in team_ids else "bound chat, members of this chat"
        for run in chunks(msgs):
            if budget <= 0 or written >= MAX_EPISODES_PER_CHAT:
                break
            ep = episode(d, run, label)
            if ep is not None:
                try:
                    ok = await asyncio.to_thread(post, ep)
                except Exception:
                    ok = False
                if not ok:
                    counts["errors"] += 1
                    break       # the cursor stays before this run; the next sweep retries it
                written += 1
                budget -= 1
                counts["episodes"] += 1
            counts["messages"] += len(run)
            state["cursors"][key] = int(run[-1]["id"])
    return state


def people_for_members(store: Any, state: Dict[str, Any], now: Optional[float] = None) -> int:
    """A member of a bound chat with no person record gets one: their Telegram name and id (Store.index_person, which
    never gives a role or a scope and never touches the owner). Only from a list still good (chatroles.fresh). The
    number of records made."""
    from .gate import chatroles
    made = 0
    for chat, v in (state.get("bound") or {}).items():
        if not isinstance(v, dict) or not chatroles.fresh(v, now):
            continue
        names = v.get("names") or {}
        users = v.get("usernames") or {}
        for tg in v.get("ids") or []:
            tg = str(tg)
            try:
                held, pid = store.owner_of_key("telegram", tg)
                if held and pid:
                    continue
                handles = [("telegram", tg)]
                if users.get(tg):
                    handles.append(("telegram_username", "@" + str(users[tg]).lstrip("@")))
                res = store.index_person(display=str(names.get(tg) or ""), handles=handles,
                                         met_in=str(v.get("title") or "a Telegram group"))
                made += res.get("action") == "added"
            except Exception as exc:  # noqa: BLE001 - one member never stops the others
                logger.warning("[account-ledger] could not record a bound chat member (%s)", type(exc).__name__)
    return made


async def run(store_fn: Callable[[], Any], reader: Optional[Reader] = None, manager: Any = None) -> None:
    """The background loop the gateway starts; never raises."""
    reader = reader or SubprocessReader()
    every = DEFAULT_EVERY
    try:
        every = max(60.0, float(os.getenv("ACCOUNT_LEDGER_EVERY") or DEFAULT_EVERY))
    except ValueError:
        pass
    await asyncio.sleep(FIRST_DELAY)
    while True:
        try:
            store = store_fn()
            if store is not None and enabled():
                people = await asyncio.to_thread(store.list_people)
                team_people = await asyncio.to_thread(store.team_people, TEAM)
                bound = await asyncio.to_thread(store.bound_chats)
                state = load_state()
                if manager is not None and 'events_started_at' not in state:
                    state['events_started_at'] = time.time()
                    save_state(state)
                await sweep(people, reader, state, manager=manager, team_people=team_people, bound=bound)
                save_state(state)
                graphmem.brainaccess.clear_cache()
                if bound:
                    made = await asyncio.to_thread(people_for_members, store, state)
                    if made:
                        logger.info("[account-ledger] %d person record(s) made for bound chat members", made)
                c = state.get("last") or {}
                logger.info("[account-ledger] sweep: %d chat(s) with news, %d episode(s), %d message(s), %d error(s)",
                            c.get("chats", 0), c.get("episodes", 0), c.get("messages", 0), c.get("errors", 0))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the ledger must never take the gateway down
            logger.warning("[account-ledger] sweep failed: %s", exc)
        await asyncio.sleep(every)
