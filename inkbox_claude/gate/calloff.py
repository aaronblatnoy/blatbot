"""His words that call work off end it: one short line, and nothing of it runs or asks again.

Why (2026-12-24). Two short messages in a row called the same work off. The first stopped it. The second was read just as
rightly as a stop, but the work it named was no longer running, so the reading was refused ("names no running request"),
the older chain took the message as something new, said "On it" about the same work and raised a card. Two rules here,
for every path:

* A message that is nothing but calling something off (`phrase`) is settled by code, before any model reads it and before
  anything can take it as an addition to the work or as the change to a card: the work it is about (`target`) is stopped,
  with every run and waiting card of its task (manager.stop_work), its timers are retired and the task is closed.
* Calling off work that has already ended is done: it says so once, or nothing when the line that ended it came after his
  message (`already`). It is never a new request.

A message whose target is not plain (two pieces of work, neither of them the last thing said) is left to the step that
reads the conversation (gate/understand.py), whose stop comes back here."""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, List, Optional

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

logger = logging.getLogger(__name__)

ALREADY = "Already stopped."
RECENT_S = 2 * 3600.0          # work he can mean without naming it: begun, asked or changed within this
ENDED_S = 15 * 60.0            # work that ended this recently is what a late "drop it" is about

_IT = r"(?:it|this|that|these|those|them|the (?:task|request|whole thing|rest)|everything|all(?: of (?:it|this|that|them))?)"
_DONE = r"(?:did|done|sent|handled|finished|fixed|answered|posted|took care of|taken care of)"
_ONE = re.compile(
    r"(?:(?:ok|okay|no|nah|nope|actually|please|hey|wait|just|you can)[, ]+)*(?:"
    rf"(?:drop|cancel|stop|ignore|scrap|kill|forget|abort|quit|end)(?: (?:about )?{_IT})?|"
    r"never ?mind(?: (?:it|this|that))?|nvm|forget about it|call it off|leave it(?: alone)?|"
    r"(?:that'?s |that is )?enough(?: already)?|"
    rf"(?:i(?:'ve| have)? )?already {_DONE}(?: (?:{_IT}|enough|one|some))?|"
    rf"i(?:'ve| have)? {_DONE}(?: (?:{_IT}|enough))? already|"
    r"i (?:did|sent) (?:enough|it myself|this myself|that myself)|"
    r"no need(?: anymore)?|not needed(?: anymore)?|don'?t bother"
    r")(?: (?:now|please|thanks|thank you|anymore))*", re.I)


def phrase(body: Any) -> bool:
    """The whole message calls something off and says nothing else ("drop it.", "never mind, I already did it")."""
    from . import ownertext
    text = ownertext.strip_routing(str(body or "")).replace("’", "'")
    text = re.sub(r"^\s*(?:hey |ok )?@?\w*blatbot\b[,:]?\s+|[,\s]+@?blatbot\s*[.!]*$", "", text, flags=re.I)
    parts = [" ".join(p.split()) for p in re.split(r"[.,;!\n]+", text)]
    parts = [p for p in parts if p]
    # A filler set apart by a comma ("no, drop it") says nothing of its own.
    said = [p for p in parts if not re.fullmatch(r"(?:ok|okay|no|nah|nope|actually|please|hey|wait|thanks|thank you)", p, re.I)]
    return bool(said) and len(said) <= 3 and all(_ONE.fullmatch(p) for p in said)


# -- which work ------------------------------------------------------------------------------------------------------

def _meta(row: Any) -> dict:
    try:
        out = json.loads((row or {}).get("meta_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def _his(session: Any, req: Any) -> bool:
    status = req.status or {}
    return (not req.schedule_id and not status.get("feed_source") and not status.get("suggestion_id")
            and str(req.chat_id) in {str(session.chat_id), str(getattr(session, "record_id", "") or "")}
            and bool(session.m._owner_message(req)))


def _live(session: Any, now: float) -> List[Any]:
    """His own work asked for in this chat that is running or waits on a card, lately touched, newest first."""
    states = ("approved", "running", "pending", "queued")
    return [r for r in session.m.store.recent_requests(limit=80) if r.state in states and _his(session, r)
            and (r.state != "pending" or now - max(float(r.updated_at or 0), float(r.created_at or 0)) < RECENT_S)]


def _last_said_about(session: Any) -> int:
    """The request the last thing said to him in this chat was about (0 when it named none)."""
    from . import convrecord
    try:
        targets = convrecord._here_targets(session)
        for row in session.m.store.sent_outbox_since(time.time() - RECENT_S, limit=40):
            if str(row.get("target") or "") not in targets:
                continue
            meta = _meta(row)
            for key in ("ask_request_id", "_request_id", "card_edit_question"):
                if str(meta.get(key) or "").isdigit():
                    return int(meta[key])
            return 0
    except Exception:  # noqa: BLE001 - not known
        logger.debug("[calloff] the last thing said could not be read", exc_info=True)
    return 0


def target(session: Any) -> Optional[Any]:
    """The work his bare words call off: what he replied to; the one piece of work under way or waiting; of several, the
    one the last thing said to him was about. None when that is not plain."""
    m, now = session.m, time.time()
    pointed = {}
    try:
        pointed = m._pointed_here(session, session.reply_meta or {})
    except Exception:  # noqa: BLE001
        logger.debug("[calloff] what he replied to could not be read", exc_info=True)
    if pointed or str((session.reply_meta or {}).get("reply_to_message_id") or "").strip():
        # A reply names its own thing: that work, or nothing decided here.
        req = m.store.get_request(int(pointed["request"])) if pointed.get("request") else None
        return req if req is not None and _his(session, req) else None
    live = _live(session, now)
    if not live:
        return None
    tasks = {m.store.task_id_for_request(r.id) or f"request {r.id}" for r in live}
    if len(tasks) == 1:
        return live[0]
    about = _last_said_about(session)
    return next((r for r in live if int(r.id) == about), None)


def ended(session: Any, rid: Optional[int] = None) -> Optional[Any]:
    """His work that was called off moments ago (the request named, else the newest one stopped in this chat)."""
    now = time.time()
    store = session.m.store
    rows = [store.get_request(int(rid))] if rid else store.recent_requests(limit=40)
    for r in rows:
        if r is None or r.state != "rejected" or not _his(session, r):
            continue
        status = r.status or {}
        at = float(status.get("cancelled_at") or 0) or (float(r.updated_at or 0) if status.get("called_off") else 0)
        if at and now - at < ENDED_S:
            return r
    return None


# -- ending it -------------------------------------------------------------------------------------------------------

async def end(session: Any, req: Any) -> None:
    """Stop this work and everything of its task, and say it in one line. A question of its own that waits is answered by
    his words as one that ends it."""
    from . import askcard, ignoretask
    m = session.m
    fresh = m.store.get_request(int(req.id)) or req
    if fresh.state == "pending" and askcard.open_question(fresh):
        out = await m.end_by_answer(fresh, "Stop", actor=_OWNER_FIRST, source=str(session.mode or ""))
        if out.get("ok"):
            await session.send_to_sender(out["reply"], role="answer")
            return
    line = await m.stop_work(fresh)
    try:
        ignoretask.record(m, m.store.get_request(int(req.id)) or fresh, actor=_OWNER_FIRST, source=str(session.mode or ""))
    except Exception:  # noqa: BLE001 - it is stopped either way
        logger.warning("[calloff] #%s the end was not kept on its task", req.id, exc_info=True)
    await session.send_to_sender(line, role="answer")


async def already(session: Any, req: Any) -> str:
    """He called off work that has ended: the line that ended it answers this message too when it came after it."""
    status = (req.status or {}) if req is not None else {}
    at = float(status.get("cancelled_at") or getattr(req, "updated_at", 0) or 0)
    arrived = float((getattr(session, "reply_meta", None) or {}).get("_inbox_arrived_at") or 0)
    if arrived and at >= arrived:
        return "said"
    await session.send_to_sender(ALREADY, role="answer")
    return "already stopped"


async def handle(session: Any, body: Any) -> bool:
    """A message of his, in his own private chat, that only calls work off: ended here. False when it is not one, or what
    it is about is not plain."""
    try:
        if not session.is_approver() or session.in_group() or str(session.mode or "") == "voice":
            return False
        if (session.reply_meta or {}).get("reaction") or not phrase(body):
            return False
        req = target(session)
        replied = str((session.reply_meta or {}).get("reply_to_message_id") or "").strip()
        gone = ended(session) if req is None and not replied and not _live(session, time.time()) else None
    except Exception:  # noqa: BLE001 - it goes the ordinary way
        logger.warning("[calloff] his message could not be settled here", exc_info=True)
        return False
    if req is not None and req.state in ("approved", "running", "pending", "queued"):
        logger.info("[calloff] #%s called off by his words", req.id)
        await end(session, req)
        return True
    if req is not None and req.state == "rejected" or gone is not None:
        logger.info("[calloff] #%s had already ended", (req or gone).id)
        await already(session, req or gone)
        return True
    return False
