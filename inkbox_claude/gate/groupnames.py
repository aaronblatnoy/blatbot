"""iMessage group names, for the console's Group chats page, the "blatbot mode <chat name> ..." command and the
room note a run sees.

Aaron, 2026-12-09: "it should be able to read imessage group names and then populate accordingly on the dashboard".

Inkbox's iMessage conversations carry no name (a conversation row has only its id, `is_group` and the
participants' numbers, and the iMessage webhook has no group name either), so a named group showed under a title
made up from its members. The name lives in the Messages database of a Mac signed in to the owner's Apple ID
(`chat.display_name`), which the gateway already reaches over the Mac link (macmessages.py). This module asks the
Mac once for every group chat the assistant's own iMessage line is in, matches each to an Inkbox conversation, and
keeps the answer:

- in memory, refreshed at most every REFRESH_S (a rename shows up on the next refresh or the next message after it);
- on the thread's meta as `group_title` (Store.set_group_title), so the console, find_group_chat_by_name and the
  room note read it like a Telegram or WhatsApp group's title, and it survives a restart.

Matching. The two sides see a group from different seats: Inkbox lists everyone but the assistant's line (the
owner included), the Mac lists everyone but its owner (the assistant's line included), and the Mac's member list
can be short (someone who joined later may be missing). So:

1. Members: the assistant's line and every handle the owner uses (the Mac reports them) are removed from both
   sides; equal sets match.
2. Messages: when members do not settle it, the chat holding the most of the thread's newest messages wins. Only
   one-way fingerprints of the words are compared (macmessages.body_hash); no words leave the Mac.
3. Members, one short: a Mac chat whose members are Inkbox's with exactly one missing, when it is the only one.

Of several equal chats the most recent wins. A group with no name in Messages keeps no title, so the member-based
fallback stays.

Blatbot only: it needs the Mac link and MAC_MESSAGES_ENABLED (hosttools.mac_messages_enabled), which Gondroid has
off; there it does nothing. Read only: nothing is written on the Mac and nothing is sent to anyone.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from . import macmessages

logger = logging.getLogger(__name__)

REFRESH_S = 15 * 60          # how old the Mac's list may get before it is asked again
WAIT_S = 20                  # how long one Mac request may take
FIRST_WAIT_S = 6             # how long an arriving message waits for a list never fetched yet
MIN_BODY_HITS = 2            # newest messages a chat must share with the thread to match on messages alone
HISTORY = 200                # stored messages read for fingerprints
POLICY_END = "[SILENT]."     # the last words of the group prompt the gateway stores ahead of each message


def enabled() -> bool:
    try:
        from . import hosttools
        return hosttools.mac_messages_enabled()
    except Exception:
        return False


def _keys(handles: Iterable[str]) -> Set[str]:
    return {k for k in (macmessages.handle_key(h) for h in handles or []) if k}


def _recent(groups: List[Dict[str, Any]]) -> Dict[str, Any]:
    return sorted(groups, key=lambda g: float(g.get("last") or 0), reverse=True)[0]


def match(participants: Iterable[str], own: str, groups: List[Dict[str, Any]], *,
          owner: Iterable[str] = (), bodies: Iterable[str] = ()) -> Optional[Dict[str, Any]]:
    """The Mac group chat that is this Inkbox conversation, or None."""
    own_key = macmessages.handle_key(own)
    if not own_key:
        return None
    # every handle the owner uses: the ones the Mac reports, and his handle in each chat
    owner_keys = _keys(owner) | _keys(str(g.get("me") or "") for g in groups or [])
    want = _keys(participants) - {own_key} - owner_keys
    seen = set(bodies or [])
    exact: List[Dict[str, Any]] = []
    near: List[Dict[str, Any]] = []
    scored: List[tuple] = []
    for g in groups or []:
        handles = _keys(g.get("handles") or [])
        if own_key not in handles:
            continue
        me = macmessages.handle_key(str(g.get("me") or ""))
        others = handles - {own_key} - owner_keys - ({me} if me else set())
        if want and others == want:
            exact.append(g)
        elif want and others < want and len(want - others) == 1:
            near.append(g)
        hits = len(seen & set(g.get("bodies") or []))
        if hits:
            scored.append((hits, g))
    if exact:
        if len(exact) > 1 and scored:
            best = max((h for h, g in scored if any(g is e for e in exact)), default=0)
            top = [g for h, g in scored if h == best and any(g is e for e in exact)]
            if top:
                return _recent(top)
        return _recent(exact)
    if scored:
        best = max(h for h, _ in scored)
        top = [g for h, g in scored if h == best]
        if best >= MIN_BODY_HITS and len(top) == 1:
            return top[0]
    if len(near) == 1:
        return near[0]
    return None


def body_of(stored: str) -> str:
    """The words of a stored group message, without the marker and response policy the gateway puts ahead of it."""
    text = str(stored or "")
    if POLICY_END in text:
        text = text.split(POLICY_END, 1)[1]
    return " ".join(text.split())


def stored_bodies(store: Any, chat_id: str) -> Set[str]:
    """Fingerprints of the newest messages people wrote in this thread, as stored."""
    out: Set[str] = set()
    try:
        rows = store.history(chat_id, HISTORY)
    except Exception:
        return out
    for row in rows or []:
        if row.get("kind") != "inbound":
            continue
        body = body_of(row.get("text") or "")
        if len(body) >= 2:
            out.add(macmessages.body_hash(body))
    return out


class GroupNames:
    """The Mac's group list and the names found from it, for one gateway."""

    def __init__(self, *, own_line: Callable[[], str],
                 fetch: Optional[Callable[[str, float], Optional[Dict[str, Any]]]] = None) -> None:
        self._own_line = own_line
        self._fetch = fetch or self._fetch_from_mac
        self._groups: Optional[List[Dict[str, Any]]] = None
        self._owner: List[str] = []
        self._fetched_at = 0.0
        self._lock = asyncio.Lock()
        self._refreshing: Optional[asyncio.Task] = None

    @staticmethod
    def _fetch_from_mac(member: str, wait_s: float) -> Optional[Dict[str, Any]]:
        res = macmessages.request("groups", {"member": member}, wait_s=wait_s)
        if not res.get("ok") or not isinstance(res.get("groups"), list):
            logger.info("[groupnames] Mac group list unavailable: %s", str(res.get("reason") or "")[:160])
            return None
        return {"groups": [g for g in res["groups"] if isinstance(g, dict)],
                "owner": [str(h) for h in res.get("owner") or []]}

    def stale(self, now: Optional[float] = None) -> bool:
        return self._groups is None or (now or time.time()) - self._fetched_at >= REFRESH_S

    async def refresh(self, wait_s: float = WAIT_S) -> bool:
        """Ask the Mac again. False when it could not answer (the last list, if any, is kept)."""
        own = self._own_line()
        if not own:
            return False
        async with self._lock:
            got = await asyncio.to_thread(self._fetch, own, wait_s)
            if got is None:
                self._fetched_at = time.time() - REFRESH_S + 60   # try again in a minute, not on every message
                return False
            if isinstance(got, list):          # a bare list of groups
                got = {"groups": got, "owner": []}
            self._groups, self._owner = list(got.get("groups") or []), list(got.get("owner") or [])
            self._fetched_at = time.time()
            return True

    def refresh_soon(self) -> None:
        if self._refreshing is None or self._refreshing.done():
            self._refreshing = asyncio.create_task(self.refresh(), name="imessage-group-names")

    def name_for(self, participants: Iterable[str], bodies: Iterable[str] = ()) -> Optional[str]:
        """The group's name in Messages; "" when the Mac knows the group and it has no name; None when unknown."""
        if self._groups is None:
            return None
        g = match(list(participants or []), self._own_line(), self._groups, owner=self._owner, bodies=bodies)
        if g is None:
            return None
        return " ".join(str(g.get("name") or "").split())

    async def for_message(self, participants: List[str], bodies: Iterable[str] = ()) -> Optional[str]:
        """The name for an arriving group message: never holds it up for long. A list never fetched is waited for
        briefly; a stale one is used as it is and refreshed behind it."""
        if self._groups is None:
            try:
                await asyncio.wait_for(asyncio.shield(self._first()), timeout=FIRST_WAIT_S)
            except (asyncio.TimeoutError, Exception):
                pass
        elif self.stale():
            self.refresh_soon()
        return self.name_for(participants, bodies)

    async def _first(self) -> None:
        self.refresh_soon()
        if self._refreshing is not None:
            await self._refreshing


async def backfill(names: GroupNames, store: Any,
                   participants_of: Callable[[str], Any]) -> int:
    """Give every iMessage group thread already in the store its name (or update it after a rename). Returns how
    many titles changed. `participants_of(conversation_id)` is awaited for the conversation's member numbers."""
    if not await names.refresh():
        return 0
    changed = 0
    for g in store.known_group_chats():
        chat_id = str(g.get("chat_id") or "")
        if not chat_id.startswith("imessage:"):
            continue
        conversation_id = chat_id.split(":", 1)[1]
        try:
            members = await participants_of(conversation_id)
        except Exception:
            logger.debug("[groupnames] participants lookup failed for %s", conversation_id[:8], exc_info=True)
            continue
        name = names.name_for(members or [], stored_bodies(store, chat_id))
        if name is None:
            continue
        if store.set_group_title(chat_id, name):
            changed += 1
    return changed
