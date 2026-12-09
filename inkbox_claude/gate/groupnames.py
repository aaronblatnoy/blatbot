"""iMessage group names, for the console's Group chats page, the "blatbot mode <chat name> ..." command and the
room note a run sees.

Aaron, 2026-12-09: "it should be able to read imessage group names and then populate accordingly on the dashboard".

Inkbox's iMessage conversations carry no name (a conversation row has only its id, `is_group` and the
participants' numbers, and the iMessage webhook has no group name either), so a named group showed under a title
made up from its members. The name lives in the Messages database of a Mac signed in to the owner's Apple ID
(`chat.display_name`), which the gateway already reaches over the Mac link (macmessages.py). This module asks the
Mac once for every group chat the assistant's own iMessage line is in, matches each to an Inkbox conversation by
its members, and keeps the answer:

- in memory, refreshed at most every REFRESH_S (a rename shows up on the next refresh or the next message after it);
- on the thread's meta as `group_title` (Store.set_group_title), so the console, find_group_chat_by_name and the
  room note read it like a Telegram or WhatsApp group's title, and it survives a restart.

Matching. The Mac's chat lists every member except the Mac's owner; Inkbox's conversation lists every member except
the assistant's own line. So the Mac's handles plus the owner's handle in that chat (`last_addressed_handle`), less
the assistant's own line, must equal Inkbox's participants. When the owner's handle there is an email (his Apple ID)
rather than his number, a chat whose members are Inkbox's participants less exactly one is accepted. The Mac chat
must have the assistant's own line in it; of several equal chats the most recent wins. A group with no name in
Messages keeps no title, so the member-based fallback stays.

Blatbot only: it needs the Mac link and MAC_MESSAGES_ENABLED (hosttools.mac_messages_enabled), which Gondroid has
off; there it does nothing. Read only: nothing is written on the Mac and nothing is sent to anyone.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Dict, Iterable, List, Optional

from . import macmessages

logger = logging.getLogger(__name__)

REFRESH_S = 15 * 60          # how old the Mac's list may get before it is asked again
WAIT_S = 20                  # how long one Mac request may take
FIRST_WAIT_S = 6             # how long an arriving message waits for a list never fetched yet


def enabled() -> bool:
    try:
        from . import hosttools
        return hosttools.mac_messages_enabled()
    except Exception:
        return False


def _keys(handles: Iterable[str]) -> set:
    return {k for k in (macmessages.handle_key(h) for h in handles or []) if k}


def match(participants: Iterable[str], own: str, groups: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The Mac group chat that is this Inkbox conversation, or None. `groups` most recent first."""
    own_key = macmessages.handle_key(own)
    want = _keys(participants) - {own_key}
    if not own_key or not want:
        return None
    exact: List[Dict[str, Any]] = []
    near: List[Dict[str, Any]] = []
    for g in groups or []:
        handles = _keys(g.get("handles") or [])
        if own_key not in handles:
            continue
        others = handles - {own_key}
        me = macmessages.handle_key(str(g.get("me") or ""))
        if (others | ({me} if me else set())) - {own_key} == want:
            exact.append(g)
        elif others <= want and len(want - others) == 1 and (not me or "@" in me):
            near.append(g)
    found = exact or near
    if not found:
        return None
    if len(found) > 1 and len({str(g.get("name") or "") for g in found}) > 1:
        found = sorted(found, key=lambda g: float(g.get("last") or 0), reverse=True)
    return found[0]


class GroupNames:
    """The Mac's group list and the names found from it, for one gateway."""

    def __init__(self, *, own_line: Callable[[], str],
                 fetch: Optional[Callable[[str, float], Optional[List[Dict[str, Any]]]]] = None) -> None:
        self._own_line = own_line
        self._fetch = fetch or self._fetch_from_mac
        self._groups: Optional[List[Dict[str, Any]]] = None
        self._fetched_at = 0.0
        self._lock = asyncio.Lock()
        self._refreshing: Optional[asyncio.Task] = None

    @staticmethod
    def _fetch_from_mac(member: str, wait_s: float) -> Optional[List[Dict[str, Any]]]:
        res = macmessages.request("groups", {"member": member}, wait_s=wait_s)
        if not res.get("ok") or not isinstance(res.get("groups"), list):
            logger.info("[groupnames] Mac group list unavailable: %s", str(res.get("reason") or "")[:160])
            return None
        return [g for g in res["groups"] if isinstance(g, dict)]

    def stale(self, now: Optional[float] = None) -> bool:
        return self._groups is None or (now or time.time()) - self._fetched_at >= REFRESH_S

    async def refresh(self, wait_s: float = WAIT_S) -> bool:
        """Ask the Mac again. False when it could not answer (the last list, if any, is kept)."""
        own = self._own_line()
        if not own:
            return False
        async with self._lock:
            groups = await asyncio.to_thread(self._fetch, own, wait_s)
            if groups is None:
                self._fetched_at = time.time() - REFRESH_S + 60   # try again in a minute, not on every message
                return False
            self._groups, self._fetched_at = groups, time.time()
            return True

    def refresh_soon(self) -> None:
        if self._refreshing is None or self._refreshing.done():
            self._refreshing = asyncio.create_task(self.refresh(), name="imessage-group-names")

    def name_for(self, participants: Iterable[str]) -> Optional[str]:
        """The group's name in Messages; "" when the Mac knows the group and it has no name; None when unknown."""
        if self._groups is None:
            return None
        g = match(list(participants or []), self._own_line(), self._groups)
        if g is None:
            return None
        return " ".join(str(g.get("name") or "").split())

    async def for_message(self, participants: List[str]) -> Optional[str]:
        """The name for an arriving group message: never holds it up for long. A list never fetched is waited for
        briefly; a stale one is used as it is and refreshed behind it."""
        if self._groups is None:
            try:
                await asyncio.wait_for(asyncio.shield(self._first()), timeout=FIRST_WAIT_S)
            except (asyncio.TimeoutError, Exception):
                pass
        elif self.stale():
            self.refresh_soon()
        return self.name_for(participants)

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
        if not members:
            continue
        name = names.name_for(members)
        if name is None:
            continue
        if store.set_group_title(chat_id, name):
            changed += 1
    return changed
