"""The plain notice he gets when a reply to someone could not be written: never a suggestion, never a plan.

The owner, 2026-12-19: the assistant must be "INCAPABLE of serving me a suggestion to respond to an email without
actually drafting the response". When neither the run nor the direct draft (gate/replydraft.py drafted: one structured
model call with no tools, asked twice) gives a reply that holds, no card that suggests a reply exists for the item.
He is told once, by this notice alone:

    <bold> Reply to <who> about <what> could not be drafted </bold>
    ↩ <who> · <where> · <when>

    <bold> Original email | Original message </bold>
    From: / Date: / Subject:
    <their message, whole>

    Could not be drafted: <why>
    [ Draft the reply to <who> again ] [ Not now ]

The button is his own words when tapped (ownerdelivery.tap: a choice a message lists becomes his message on the same
chat), so trying again is an ordinary inbox event that his Decide step answers, like anything he says. The notice
carries no request (no ask, no suggestion, no held call): the card rules that make a reply suggestion
(gate/cardspec.py reply_of) never apply to it, and nothing here can make one (tests/test_reply_needs_draft.py).
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from . import channels, ownertext

logger = logging.getLogger(__name__)

HEAD = "Reply to {who} about {what} could not be drafted"    # readycard.NOT_DRAFTED
WHY_LINE = "Blocked: {why}"
SHORT_HEAD = "Reply to {who} could not be drafted"
AGAIN = "Draft the reply to {who} again"


def text(*, who: str, what: str, source: str, original: Optional[Dict[str, Any]], label: str, why: str,
         where: str = "telegram") -> str:
    """The notice's words, laid out like a card's top and its original (the same email layout as every card)."""
    from . import askcard, cardspec, cardtemplates
    who = ownertext.one_line(who or "the sender", 80)
    head = HEAD.format(who=who, what=ownertext.one_line(what or "the message", 80))
    from . import cardrules
    if cardrules.header_problem(head, short_ok=True) or len(head.split()) > cardrules.HEADER_MAX_WORDS:
        head = SHORT_HEAD.format(who=who)           # what it is about is in the original under it
    bold = askcard._b if where == "telegram" else (lambda x: x)
    ital = askcard._i if where == "telegram" else (lambda x: x)
    parts = [bold(head)]
    if source:
        line = f"{cardtemplates.TRIGGER_MARK} {ownertext.one_line(source, 200)}"
        parts.append((ownertext.TRIGGER + ital(line)) if where == "telegram" else line)
    if isinstance(original, dict) and original.get("talk"):
        # Said in a chat: who, when and their words, a line each (gate/channels.py), never an email's header lines.
        parts.append(bold(label) + "\n" + "\n".join(channels.talk_line(*said) for said in original["talk"]))
    elif isinstance(original, dict) and str(original.get("body") or "").strip():
        parts.append(bold(label or cardspec.ORIGINAL) + "\n" + cardspec.email_lines(original, where, whole=True))
    label, _, said = WHY_LINE.format(why=ownertext.one_line(why or "no reply that holds was written", 160)
                                     .rstrip(".")).partition(": ")
    parts.append(f"{bold(label + ':')} {said}")
    return "\n\n".join(p for p in parts if p)


def again_action(who: str) -> str:
    return AGAIN.format(who=ownertext.one_line(who or "the sender", 60))


async def send(manager: Any, *, who: str, what: str, source: str, original: Optional[Dict[str, Any]], label: str,
               why: str, origin: Optional[Dict[str, Any]] = None) -> bool:
    """Send the notice once (no ask: it is not a card for a request). False when it could not be sent."""
    from . import replystyle
    action = again_action(who)
    meta: Dict[str, Any] = {"origin": dict(origin or {}), "reply_action": action, "reply_options": [action],
                            "reply_not_drafted": True}
    try:
        await manager.send_to_approver(text(who=who, what=what, source=source, original=original, label=label,
                                            why=why), kind="proactive", channel="telegram", exact=True, card_kind="not done",
                                       buttons=replystyle.offer_rows(action, "offer:o0"), extra_meta=meta)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[reply] the notice that the reply to %s could not be drafted was not sent (%s)",
                       ownertext.one_line(who, 60), type(exc).__name__)
        return False


NOTICE_KEY = "reply_notice_at"     # request status: the notice for its refused card went out (once per request)


async def refused(manager: Any, req: Any, problems: Any) -> None:
    """A card that suggests a reply was refused (gate/cardspec.py refuse): its suggestion is closed, and he gets this
    notice once instead, never silence. Never raises."""
    import time
    try:
        fresh = manager.store.get_request(int(req.id)) or req
        status = dict(getattr(fresh, "status", None) or {})
        if status.get(NOTICE_KEY):
            return
        manager.store.put_status(int(fresh.id), NOTICE_KEY, time.time())
        why = "its card broke a rule: " + ownertext.one_line(str((list(problems or []) or ["unknown"])[0]), 120)
        if status.get("suggestion_id") and isinstance(status.get("offer"), dict):
            from . import suggestions
            if suggestions._ensure(manager.store):
                suggestions._set_status(manager.store, int(fresh.id), "failed")
            manager.store.set_state(int(fresh.id), "failed", status={"suggestion_id": int(fresh.id),
                                                                     "error": "reply suggestion refused"})
            await suggestions.not_drafted(manager, {**status["offer"], "from_items": status.get("from_items") or []},
                                          why=why)
            return
        from . import readycard
        item = readycard.prepared(fresh).get("item") or {}
        msg, _missing = readycard.original_email(fresh)
        await send(manager, who=readycard._who(fresh),
                   what=ownertext.one_line(str(item.get("title") or item.get("subject") or "the message"), 80),
                   source=readycard.code_source(fresh), original=msg, label=readycard.original_label(fresh), why=why,
                   origin=(readycard.prepared(fresh).get(readycard.MARK) or {}).get("origin"))
    except Exception as exc:  # noqa: BLE001 - the refusal stands; logged
        logger.warning("[reply] #%s the notice for its refused card was not sent (%s)", getattr(req, "id", 0),
                       type(exc).__name__)
