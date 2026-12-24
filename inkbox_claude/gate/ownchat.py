"""What reaches only the owner is never asked of him, and a reaction is never proposed.

Why (2026-12-24). A card asked for the owner's yes to put a thumbs up on his own message. A message, a file or a reaction whose only recipient is he himself, in his own private chat on a
channel of his, just goes: nothing is held, no card, no question. `only_him` is that check, read from the call itself (the
chat it goes to, or every recipient of it), and it decides wherever a call could be held (gate/permhook.py), where a card
is raised (manager.ask_confirmation) and in the card check (cardspec.validate). An email is not a chat message: it keeps
its own rule (gate/sendpress.py).

A reaction to anyone else's message is made only when he asked for one in his own words (`asked_for_reaction`), and then
it is held like any other send. Otherwise it is refused, so no run can put one in front of him as something to approve."""
from __future__ import annotations

import logging
import re
from typing import Any, Dict

logger = logging.getLogger(__name__)

REACT = "react_message"
SELF_WORDS = frozenset(("me", "myself", "self", "saved messages"))
NO_REACTION = ("No reaction is made here: nobody asked for one, and a reaction is never proposed. Say it in one short line "
               "with send_message if it needs saying, or end with nothing_to_send.")
_ASKED = re.compile(r"\breact(?:s|ed|ing|ions?)?\b|\bthumbs?[- ]?(?:up|down)\b|\btapback\b|"
                    r"\b(?:heart|like|emoji)\s+(?:it|this|that|his|her|their|the|on)\b|\bwith (?:a|an|the)\b[^.\n]{0,24}\bemoji\b", re.I)


def is_reaction(tool: Any) -> bool:
    return str(tool or "").rsplit("__", 1)[-1] == REACT


def asked_for_reaction(req: Any) -> bool:
    """Whether the words this request came from ask for a reaction."""
    from . import ownertext
    said = str(getattr(req, "original_message", "") or "")
    try:
        said = ownertext.strip_group_tag(said)
    except Exception:  # noqa: BLE001 - the words as they are
        pass
    return bool(_ASKED.search(said))


def _his_chat(manager: Any, chat: str) -> bool:
    route = manager.store.thread_route(chat) or {}
    meta = dict(route.get("meta") or {})
    return bool(manager._is_owner_target(chat, meta))


def only_him(manager: Any, req: Any, tool: Any, args: Any, *, owner_handle: Any = None, protected: Any = ()) -> bool:
    """Whether this call puts something in front of the owner and nobody else, in a chat of his. False for a call that
    sends nothing, for an email, and whenever it cannot be told."""
    from . import callclass, outcomes, toolclass
    tool, args = str(tool or ""), dict(args or {})
    try:
        if is_reaction(tool):
            return manager is not None and _his_chat(manager, str(getattr(req, "chat_id", "") or ""))
        if tool == outcomes.SEND_TOOL:
            if manager is None:
                return False
            dest = outcomes.resolve(manager, req, args.get("to"), args.get("surface"))
            return bool(dest.get("owner")) and dest.get("mode") != "email"
        if not toolclass.is_send(tool, args) or callclass.email_send_tool(tool):
            return False
        return _handles_only(manager, args, owner_handle, protected)
    except Exception:  # noqa: BLE001 - who it reaches is not known: decided as before
        logger.debug("[ownchat] who %s reaches could not be read", tool, exc_info=True)
        return False


def _handles_only(manager: Any, args: Dict[str, Any], owner_handle: Any, protected: Any) -> bool:
    from .jevagent import recipients_of
    recips = recipients_of(args)

    def himself(value: str) -> bool:
        if "@" in value and "." in value.rsplit("@", 1)[-1]:
            return False
        return (value.casefold() in SELF_WORDS
                or bool(owner_handle is not None and owner_handle(value, list(protected or [])))
                or bool(manager is not None and manager._is_owner_handle(value)))
    return bool(recips) and all(himself(r) for r in recips)


def held_message_to_him(manager: Any, req: Any) -> bool:
    """A message parked on its way out (manager.hold_message) whose only recipient is he himself."""
    held = ((getattr(req, "status", None) or {}).get("held_message") or {}) if req is not None else {}
    if not held or manager is None or held.get("mode") == "email":
        return False
    try:
        return bool(manager._is_owner_target(str(held.get("target") or ""), held.get("meta") or {}))
    except Exception:  # noqa: BLE001
        return False
