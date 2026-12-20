"""The question a card asks after its Edit button is tapped, and whose words answer it.

Tapping Edit on a card leaves the card exactly as it is and asks "Changes?" in a message of its own, a reply on the
card (gate/editanswer.py), and marks the request (status["card_edit_at"] = the moment of the tap). That question is
the tap's own words: it never counts as something said after the tap. His next message there is what to change in
that card; a reply on the question is a reply on the card. It used to
be judged: a separate yes-or-no judgment scored the message against "what should I change in this", and a clear no
(2026-12-16: "draft, don't send." scored 0.17, six seconds after the tap) made the message an ordinary new one, which
the older chain then dropped without a word.

The rule now, the same as for a proof's Comment question (gate/proofreview.py): while that question is still the last
thing said in his chat (nothing sent to the chat and nothing said by him since the tap), his next message there is
his edit of that card, with no judgment and no time limit, unless he sent it as a Telegram reply to some other
message. A reply on the card's own message is the edit too, whenever it is sent. When other things were said in
between, the message is not taken for granted: the understanding step (gate/understand.py) reads it with the open
question in its conversation record (gate/convrecord.py) and decides whether it answers; with that step off, the
older judgment decides, within JUDGED_WINDOW_S of the tap.

Nothing here writes: the caller keeps the edit (GateSessionManager.take_card_edit).
"""

from __future__ import annotations

import logging
import time
from typing import Any, List, Optional

logger = logging.getLogger(__name__)

JUDGED_WINDOW_S = 900.0     # how long after the tap the older, judged rule still reads a message as the edit


def asked_at(req: Any) -> float:
    """When Edit was tapped on this request's card (0 when it was not)."""
    try:
        return float(((getattr(req, "status", None) or {}).get("card_edit_at")) or 0)
    except (TypeError, ValueError):
        return 0.0


def waiting(store: Any) -> List[Any]:
    """The cards still waiting on his change, the newest tap first, whatever the age of the tap."""
    try:
        rows = [r for r in store.pending() if asked_at(r) > 0]
        # A suggestion's card (state "suggested") asks the same "Changes?" after Edit (suggestions.edit).
        rows += [r for r in store.requests_in_state("suggested") if asked_at(r) > 0]
    except Exception:  # noqa: BLE001
        logger.debug("[cardedit] pending cards unreadable", exc_info=True)
        return []
    return sorted(rows, key=asked_at, reverse=True)


def his_own_chat(session: Any) -> bool:
    """His own private Telegram chat: the only place an Edit tap asks for his words."""
    try:
        return (str(getattr(session, "mode", "") or "") == "telegram" and not session.in_group()
                and bool(session.is_approver()))
    except Exception:  # noqa: BLE001
        return False


def newest(store: Any, session: Any) -> Optional[Any]:
    """The card whose Edit question this chat's newest message may answer, or None."""
    if not his_own_chat(session):
        return None
    cards = waiting(store)
    return cards[0] if cards else None


def last_said(store: Any, session: Any, req: Any) -> bool:
    """Whether the question is still the last thing said in the chat his message arrived in: nothing was sent to the
    chat since the tap, and he said nothing there since (the message being read is not counted)."""
    at = asked_at(req)
    if not at:
        return False
    try:
        from . import convrecord
        targets = convrecord._here_targets(session)
        from . import editanswer
        for row in store.sent_outbox_since(at, limit=60):
            if str(row.get("target") or "") in targets and not editanswer.is_question(_meta(row), req.id):
                return False
        mine = getattr(session, "inbound_id", None)
        mode = str(getattr(session, "mode", "") or "")
        for row in store.history_rows(str(session.record_id), limit=30):
            if (row.get("kind") == "inbound" and float(row.get("created_at") or 0) > at
                    and (not mine or int(row.get("id") or 0) != int(mine)) and str(row.get("mode") or "") == mode):
                return False
    except Exception:  # noqa: BLE001 - not known to be last: the message is read, not taken for granted
        logger.debug("[cardedit] could not tell whether the question is the last thing said", exc_info=True)
        return False
    return True


def _meta(row: Any) -> Any:
    import json
    try:
        return json.loads((row or {}).get("meta_json") or "{}")
    except (TypeError, ValueError):
        return {}


def takes_next(manager: Any, session: Any) -> Optional[Any]:
    """The card whose Edit question his message being handled answers directly, with no judgment; None otherwise.

    A reply on the card's own message answers it. A reply on any other message does not (it is about that message).
    Otherwise it is the newest card waiting on its change, when its question is still the last thing said here."""
    req = newest(manager.store, session)
    if req is None:
        return None
    meta = getattr(session, "reply_meta", None) or {}
    if meta.get("reaction"):
        return None
    try:
        pointed = manager._pointed_here(session, meta)
    except Exception:  # noqa: BLE001
        pointed = {}
    if pointed:
        return req if pointed.get("request") == req.id else None
    if str(meta.get("reply_to_message_id") or "").strip():
        return None
    return req if last_said(manager.store, session, req) else None


def recent(req: Any, now: Optional[float] = None) -> bool:
    """Whether the tap is recent enough for the older, judged rule to read a message as the edit."""
    return (time.time() if now is None else now) - asked_at(req) < JUDGED_WINDOW_S
