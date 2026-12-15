"""Whether a message the assistant thinks of on its own reaches the owner.

The owner, 2026-12-09: unprompted texts reached him too often. Counted over the 72 hours before
that, the unprompted texts that needed nothing from him were goal adoptions and "goal met" lines,
People notices, feed "heads up" lines, expired-ask notices, suggestions and proposed goals, a
follow-up that kept re-arming itself and posted the same deploy status to a group four times, and
"still working" notes.

The rule, decided here: an unprompted message goes out only when it needs his decision (an ask
card), is the result of something he asked for, or is a real failure of something he asked for.
Everything else is a topic below. A topic is off unless its switch (or NOTIFY_ALL) is on (suggestions
and proposed goals are asks for his yes, so their switch is on unless he turns it off: the owner,
2026-12-14, wants them on Telegram); a message
whose topic is off is not sent but kept as an outbox row with status "quiet" (target
"quiet:<topic>"), so the console's Outbox page still shows it, and one log line says it was kept.

Callers name the topic: manager.send_to_approver(..., topic=...) for anything to the owner's own
chats, and outcomes.send_message for a feed run's one text. Asks, replies to what he just said,
results of his requests and their failures carry no topic and are never touched here.
"""
from __future__ import annotations

import logging
import re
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


# ---------------------------------------------------------------------------------------------
# check-backs that found nothing (follow-ups, schedules, the heartbeat)
# ---------------------------------------------------------------------------------------------
# The owner, 2026-12-09: a check-back that finds nothing new says nothing. In a group, only something new the
# group asked for is posted. If he explicitly asked to be told either way, one short line is
# allowed, in a private chat only.

_NO_CHANGE = re.compile(
    r"\b(nothing (new|changed|has changed|to report|to tell|else to report)|no (change|changes|news|"
    r"update|updates|new (results?|information|activity))\b|not changed|unchanged|same as (before|last time)|"
    r"(has ?n[o']t|have ?n[o']t|has not|have not) (reported|changed|come back|finished|moved|landed)( back)?|"
    r"still (no|nothing|waiting|pending|not (done|finished|ready|back))|not (back|done|ready) yet)\b", re.I)
_EITHER_WAY = re.compile(
    r"\b(either way|even if (nothing|there'?s nothing|it hasn'?t|it has not|no)|whether or not|"
    r"regardless|tell me (even )?if nothing|(let me know|tell me) (if|when) (nothing|it hasn'?t))\b", re.I)


def no_change(status: Dict[str, Any], text: str = "") -> bool:
    """The check-back's result is "no change": its own CHANGED: no, or (when it said neither) a
    result that only says nothing is new yet. CHANGED: yes always counts as news."""
    said = (status or {}).get("changed")
    if said is True:
        return False
    if said is False:
        return True
    return bool(_NO_CHANGE.search(text or ""))


def told_either_way(*texts: Any) -> bool:
    """The person explicitly asked to hear the result even when nothing changed."""
    return bool(_EITHER_WAY.search(" ".join(str(t or "") for t in texts)))


def checkback_may_post(status: Dict[str, Any], text: str, *, in_group: bool, either_way: bool) -> str:
    """What a finished check-back sends: "send" (its news), "line" (one short no-change line,
    private chat, asked for either way), or "" (nothing)."""
    if not no_change(status, text) and not (in_group and (status or {}).get("changed") is not True):
        return "send"
    if in_group:
        return ""
    return "line" if either_way and no_change(status, text) else ""
