"""The one notice he gets when the work an email asked for (or his own words about it) could not be done.

The owner, 2026-12-19, of a notice whose whole content was a bold "What your email about <subject> asked for could
not be done" over a source line with its separators gone: "this here is a bad response." So a notice that says
something could not be done is never only that. It carries, laid out like a card's top:

    <bold> Email about <subject>: could not be done </bold>  (the header rule: cardrules.header_problem)
    ↩ <who> · <where> · <when>                               (readycard.code_source, sent exactly as written)

    <the reason: the run's own closing words, one sentence a line; else what was not prepared and why>

    [ <the missing write, in his own words> ] [ Not now ]    (when a write is what is missing)

The button is his own words when tapped (ownerdelivery.tap: a choice a message lists becomes his message in the same
chat), so asking for that write is an ordinary inbox event his Decide step answers, like anything he says. With no
write missing there is no button: nothing he could tap would do more.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from . import ownertext

logger = logging.getLogger(__name__)

HEAD = "Email about {what}: could not be done"
WHY = "Blocked"                     # the label over the reason
_HEAD_WORDS = 6                 # the words of HEAD around the subject
REASON_MAX = 3                  # sentences of the run's own words, one a line
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])")


def header(req: Any) -> str:
    """"Email about <subject>: could not be done", the subject cut to fit, held to the header rule (cardrules)."""
    from . import cardrules, readycard
    item = readycard.prepared(req).get("item") or {}
    subject = ownertext.one_line(str(item.get("title") or item.get("subject") or ""), 80) or "this"
    words = subject.split()
    room = cardrules.HEADER_MAX_WORDS - _HEAD_WORDS
    subject = " ".join(words[:room]) if len(words) > room else subject
    made = (HEAD if readycard.email_item(req) else "Work about {what}: could not be done").format(
        what=subject.rstrip(".:;,"))
    return cardrules.fixed_header(made, summary=subject, outcome="could not be done", kind="notice",
                                  where="not done notice")


def reason_lines(req: Any, why: str = "") -> List[str]:
    """Why it was not done: the run's own closing words (one sentence a line), else what was not prepared and why,
    else `why`."""
    from . import blockedwrites, editanswer, readycard
    said = editanswer.closing_words(readycard.prepared(req))
    if said:
        parts = [p.strip() for p in _SENTENCE_RE.split(said) if p.strip()]
        if len(parts) > 1 and parts[-1].endswith(("…", "...")):
            parts.pop()         # kept cut short: it ends at a whole sentence
        return parts[:REASON_MAX]
    lines = blockedwrites.not_prepared_lines(req)
    if lines:
        return lines[:REASON_MAX]
    why = ownertext.one_line(str(why or ""), 200).rstrip(".")
    return [why[:1].upper() + why[1:] + "."] if why else ["The run ended without a result."]


def reason_line(req: Any, why: str = "") -> str:
    return " ".join(reason_lines(req, why))


def next_step(req: Any) -> str:
    """The write that is missing, in his own words for the button ("" when no write is what is missing)."""
    from . import blockedwrites
    rows = blockedwrites.not_prepared(req)
    if not rows:
        return ""
    what = ownertext.one_line(str(rows[-1].get("what") or ""), 60).rstrip(".")
    return what[:1].upper() + what[1:] if what else ""


def original_part(req: Any, where: str = "telegram") -> str:
    """What was asked, in its own words under its own heading, when code read it ("" otherwise)."""
    from . import readycard
    try:
        return readycard.original_text(req, where)
    except Exception as exc:  # noqa: BLE001 - the reason still goes
        logger.warning("[ready] #%s its original could not be laid out (%s)", getattr(req, "id", 0), type(exc).__name__)
        return ""


def text(req: Any, why: str = "", *, where: str = "telegram") -> str:
    from . import askcard, cardtemplates, readycard
    bold = askcard._b if where == "telegram" else (lambda x: x)
    ital = askcard._i if where == "telegram" else (lambda x: x)
    parts = [bold(header(req))]
    source = readycard.code_source(req)
    if source:
        line = f"{cardtemplates.TRIGGER_MARK} {ownertext.one_line(source, 200)}"
        parts.append((ownertext.TRIGGER + ital(line)) if where == "telegram" else line)
    # Labelled, as every piece of a message is (gate/ownergate.py): why it was not done.
    original = original_part(req, where)
    if original:
        parts.append(original)
    from . import ownergate
    said = ownergate.under(ownergate.blocks_of(" ".join(reason_lines(req, why)), bare=WHY)[0])
    parts.append(said if where == "telegram" else ownergate.plain_form(said))
    return "\n\n".join(p for p in parts if p)


async def send(manager: Any, req: Any, why: str = "", *, origin: Optional[Dict[str, Any]] = None) -> bool:
    """Send the notice once, exactly as laid out (its separators and marks kept). False when it could not go."""
    from . import replystyle, resultjoin
    if await resultjoin.hold(manager, req, "not done", why=reason_line(req, why)):
        return True             # one of several things one message asked: said once, on that message's one card
    action = next_step(req)
    meta: Dict[str, Any] = {"origin": dict(origin or {}), "not_done": int(getattr(req, "id", 0) or 0)}
    buttons = None
    if action:
        meta.update({"reply_action": action, "reply_options": [action]})
        buttons = replystyle.offer_rows(action, "offer:o0")
    try:
        await manager.send_to_approver(text(req, why), kind="proactive", channel="telegram", exact=True,
                                       card_kind="not done", buttons=buttons, extra_meta=meta)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ready] #%s the not-done notice could not be sent (%s)", getattr(req, "id", 0),
                       type(exc).__name__)
        return False
