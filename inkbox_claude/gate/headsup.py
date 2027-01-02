"""The owner hears at once when someone else asks Blatbot for something in a group.

The owner's rule (2026-12-10), after a teammate's request in a team group chat reached him only as a
terse ask card a minute later: a request a person makes to Blatbot, by its @name or by replying to it, in a group is not a feed
item. When Blatbot takes one on, the owner gets one plain message in his own Blatbot chat right then:
who asked, in which chat, what they asked in one short line, and that it is being worked on. It is
not one of the topics in gate/notify.py, so NOTIFY_FEEDS (and every other switch) leaves it alone.

One message, not two:
* A request Blatbot may not run without his yes gets its approval card at once, and the card
  already names the person, the chat and their words; no heads-up goes with it.
* A request someone trusted for those scopes may run gets the heads-up. If a card follows later
  (the run ended on a held write), it is sent as a reply under the heads-up (store.headsup_row,
  manager.send_to_approver), so the two read as one thread.
* The watched-chat feed that sees the same room does not tell him again: covers_feed() says the
  feed's heads-up about a message addressed to Blatbot is already covered.

It tells him what SOMEBODY ELSE asked. When he is the one who asked, on any surface, it is never sent (the owner,
2026-12-24: "if I asked, regardless of the surface this kind of text is not needed"): decided here and held again at the
send path (destination.ruling).

Nothing is posted in the group by any of this.
"""
from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME  # noqa: F401
import asyncio
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

KIND = "proactive"
RECENT_S = 6 * 3600
_BACKGROUND: set = set()

_BOT_WORD = re.compile(r"(?<![\w@])@?\w*blatbot\w*\b[,:]?", re.I)
_ADDRESSEE = re.compile(rf"^\s*(?:{_OWNER_FIRST.lower()}|blatbot|blat|hey|hi|hello)\b[\s,:]+", re.I)
# "do the above texts", "do this", "do that", "do it": the ask is in the messages just above.
_BACKREF = re.compile(
    r"\b(above|previous|earlier|prior|preceding|that|this|these|those|it|them|the (?:texts?|messages?|list|spec))\b",
    re.I)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
MAX_ASK = 140


def _handle() -> str:
    return (os.getenv("TELEGRAM_BOT_USERNAME") or "").lstrip("@").lower()


def addressed(body: str, meta: Optional[Dict[str, Any]]) -> bool:
    """The message was made to Blatbot: its @name, its name at the start, or a reply to one of
    its own messages. Anything else in a room is not a request to it."""
    meta = meta or {}
    if meta.get("addressed") or meta.get("reply_to_message_id"):
        return True
    from . import roommode
    from .. import telegram
    from . import ownertext
    text = ownertext.strip_group_tag(body or "")
    if telegram.names_blatbot(text) or roommode.addressed_by_name(text):
        return True
    handle = _handle()
    return bool(handle and f"@{handle}" in text.lower()) or bool(re.search(r"@\w*blatbot\b", text, re.I))


def _clean(text: str) -> str:
    text = _BOT_WORD.sub(" ", text or "")
    text = _ADDRESSEE.sub("", " ".join(text.split()))
    return text.strip(" ,:;-")


def _first_sentence(text: str) -> str:
    parts = [p.strip() for p in _SENTENCE_END.split(text.strip()) if p.strip()]
    first = parts[0] if parts else ""
    first = re.sub(r"[.!?:;,\s]+$", "", first)
    if len(first) > MAX_ASK:
        first = first[:MAX_ASK].rsplit(" ", 1)[0].rstrip(",;:-") + "..."
    return first


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:] if text[:1].isupper() and not text[:2].isupper() else text


def _earlier_ask(history: List[Dict[str, Any]], body: str, sender: str) -> str:
    """The newest earlier message of the same person that says something (six words or more)."""
    from . import ownertext
    me = (sender or "").casefold()
    for row in reversed(history or []):
        if row.get("kind") != "inbound":
            continue
        group, who, msg = ownertext.split_group_tag(row.get("text") or "")
        msg = str(msg or "").strip()
        if not msg or msg == ownertext.strip_group_tag(body or "").strip():
            continue
        if not who and ":" in msg.split("\n", 1)[0][:40]:
            who, _, msg = msg.partition(":")
            msg = msg.strip()
        if who and me and who.strip().casefold() != me:
            continue
        cleaned = _clean(msg)
        if len(cleaned.split()) >= 6:
            return cleaned
    return ""


def ask_line(body: str, history: Optional[List[Dict[str, Any]]], sender: str = "") -> str:
    """What they asked, in one short line of plain words, by code. A bare "do the above" is
    read from the same person's last real message just above it."""
    from . import ownertext
    said = _clean(ownertext.strip_group_tag(body or ""))
    if len(said.split()) <= 8 and (not said or _BACKREF.search(said)):
        earlier = _earlier_ask(history or [], body, sender)
        if earlier:
            said = earlier
    line = _first_sentence(said)
    return _lower_first(line) if line else "something for you"


def compose(person: str, chat: str, ask: str) -> str:
    where = (chat or "").strip() or "A group chat"
    who = (person or "").strip() or "Someone"
    from . import ownergate
    first = who.split()[0]
    return ownergate.message(f"{first} asked for something in {where}",
                             [("Who", who), ("Asked", ask), ("Now", "Working on it")])


async def tell(manager: Any, session: Any, req: Any, body: str) -> None:
    """The heads-up for a request Blatbot just took on for someone who is not the owner, in a group."""
    try:
        if session.is_approver() or not session.in_group() or getattr(req, "schedule_id", None):
            return
        from . import destination
        if destination.his_ask(manager, req):
            return      # he asked it himself, on whatever surface: he is never told what he asked (2026-12-24)
        if not addressed(body, session.reply_meta):
            return
        history = [m for m in manager.store.history(session.record_id, limit=30)
                   if m.get("kind") in ("inbound", "outbound")]
        chat = " ".join(str((session.reply_meta or {}).get("group_title") or "").split())
        text = compose(session._sender_name() or "", chat, ask_line(body, history, session._sender_name() or ""))
        await manager.send_to_approver(
            text, kind=KIND, unprompted=True, card_kind="heads-up", exact=True,
            extra_meta={"headsup_for": int(req.id), "headsup_chat": str(session.chat_id)})
        logger.info("[headsup] told the owner about request #%s in %s", req.id, session.chat_id)
    except Exception:  # noqa: BLE001  (a missing heads-up never stops the work)
        logger.exception("[headsup] could not tell the owner about request #%s", getattr(req, "id", "?"))


def start(manager: Any, session: Any, req: Any, body: str) -> None:
    task = asyncio.create_task(tell(manager, session, req, body), name=f"headsup-{getattr(req, 'id', '')}")
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)


def reply_target(store: Any, request_id: int) -> str:
    """The Telegram message id of the heads-up sent for this request, "" when there is none."""
    try:
        row = store.headsup_row(int(request_id))
    except Exception:  # noqa: BLE001
        return ""
    provider = str((row or {}).get("provider_message_id") or "")
    tail = provider.rsplit(":", 1)[-1]
    return tail if tail.isdigit() else ""


def covers_feed(manager: Any, request: Any) -> bool:
    """A watched-chat feed run is about to tell the owner about a room where Blatbot was addressed and
    took the request on: the direct heads-up already did."""
    try:
        prompt = str(getattr(request, "prompt", "") or "")
        low = prompt.lower()
        handle = _handle()
        if not (re.search(r"@\w*blatbot\b", low) or (handle and f"@{handle}" in low)):
            return False
        for row in manager.store.recent_headsups(time.time() - RECENT_S):
            chat = str(row.get("headsup_chat") or "").removeprefix("tg:")
            if chat and f'"key": "{chat}:' in prompt:
                return True
    except Exception:  # noqa: BLE001
        logger.debug("[headsup] covers_feed failed", exc_info=True)
    return False
