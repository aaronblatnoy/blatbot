"""Whether a message the assistant thinks of on its own reaches the owner.

Aaron, 2026-12-09: "blatbot keeps texting me about random stuff". Counted over the 72 hours before
that, the unprompted texts that needed nothing from him were goal adoptions and "goal met" lines,
People notices, feed "heads up" lines, expired-ask notices, suggestions and proposed goals, a
follow-up that kept re-arming itself and posted the same deploy status to a group four times, and
"still working" notes.

The rule, decided here: an unprompted message goes out only when it needs his decision (an ask
card), is the result of something he asked for, or is a real failure of something he asked for.
Everything else is a topic below. A topic is off unless its switch (or NOTIFY_ALL) is on; a message
whose topic is off is not sent but kept as an outbox row with status "quiet" (target
"quiet:<topic>"), so the console's Outbox page still shows it, and one log line says it was kept.

Callers name the topic: manager.send_to_approver(..., topic=...) for anything to the owner's own
chats, and outcomes.send_message for a feed run's one text. Asks, replies to what he just said,
results of his requests and their failures carry no topic and are never touched here.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# topic -> (switch, what it covers)
TOPICS: Dict[str, tuple] = {
    "goals": ("NOTIFY_GOALS", "a goal it adopted from what someone said, a goal it calls met, a goal change"),
    "people": ("NOTIFY_PEOPLE", "a People record it added or changed"),
    "feeds": ("NOTIFY_FEEDS", "a watched-source item that needs nothing from him (a heads-up)"),
    "expired": ("NOTIFY_EXPIRED", "an ask that lapsed after 24 hours unanswered"),
    "suggestions": ("NOTIFY_SUGGESTIONS", "a suggestion or a proposed standing goal"),
    "progress": ("NOTIFY_PROGRESS", "work still running ('still working, all good')"),
    "others": ("NOTIFY_OTHERS", "how someone else's request went, when he is not in that chat"),
}
ALL = "NOTIFY_ALL"
QUIET_STATUS = "quiet"


def switch(topic: str) -> str:
    return TOPICS[topic][0]


def allowed(topic: Optional[str]) -> bool:
    """True when a message of this topic may be sent. No topic: always (asks, replies, results)."""
    if not topic:
        return True
    if topic not in TOPICS:
        logger.warning("[notify] unknown topic %r; sending", topic)
        return True
    from . import settings
    try:
        return bool(settings.get(switch(topic))) or bool(settings.get(ALL))
    except Exception:
        return False


def keep(manager: Any, topic: str, text: str, *, kind: str = "notice",
         meta: Optional[Dict[str, Any]] = None) -> None:
    """Record a message that is not sent: an outbox row the dispatcher never picks up (status
    "quiet", its own target), and a log line naming the switch that would send it."""
    preview = " ".join(str(text or "").split())[:90]
    logger.info("[notify] not sent to the owner: %s (%s is off): %s", topic, switch(topic), preview)
    store = getattr(manager, "store", None)
    if store is None:
        return
    try:
        from .manager import OWNER_THREAD
        store.add_outbox(OWNER_THREAD, f"quiet:{topic}", "quiet", str(text or ""),
                         {"topic": topic, **(meta or {})}, kind, status=QUIET_STATUS)
    except Exception as exc:
        logger.warning("[notify] could not keep a quiet %s message: %s", topic, exc)
