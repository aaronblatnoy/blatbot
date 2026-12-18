"""An email goes out only when the owner pressed Send on the card that shows that exact email.

The owner, 2026-12-18, giving the assistant send permission on one of his mailboxes: "but dont send without my
approval ever", "like i have to hit the button", "and this needs to be like enforced in code".

Which calls are email sends is callclass.is_email_send. The rule is enforced twice:

* the permission step (permhook.decide): an email send is always held ("defer", kind "send") before any other rule
  can allow it; the other engine holds it the same way (jevagent, jevgraph);
* the carrying out (executor's permission hook, jevagent.ToolBox.call, manager.perform_confirmed for send_message):
  an email send runs only while the request's record holds an unused press of Send for exactly this call, and the
  press is used up in the same database transaction that lets the call run (use).

A press is written only by the two button handlers: the Telegram card tap (askcard._tap, which has already checked it
is the owner, in his own private chat, on the newest card of this ask, showing exactly this call) and the console's
own Send button behind his sign-in (console/api.py). The store method that writes one takes the surface as a required
argument and accepts only BUTTON_SURFACES, so a typed answer, an "Always allow" rule, a carried yes, a schedule, a
follow-up, a goal or a prepared run cannot write one. A press records the button, when, the surface, and a fingerprint
of the exact call the card shows (tool name and canonical JSON of its arguments). If the call changed after the card
was shown, nothing matches and the changed email gets a card of its own. A press older than MAX_AGE_S never counts.
Records are kept and never deleted.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

from . import callclass

logger = logging.getLogger(__name__)

TELEGRAM_CARD = "telegram card"
CONSOLE = "console"
BUTTON_SURFACES = frozenset({TELEGRAM_CARD, CONSOLE})
SEND_BUTTON = "send"
MAX_AGE_S = 24 * 3600
PASS_WINDOW_S = 15 * 60          # a used press lets that one message past the gateway's own hold, once
RESHOWN_KEY = "send_card_reshown"

HOLD_REASON = (f"Ask {_OWNER_FIRST} before sending this email. It goes out only when he presses Send on its card.")
REFUSED = (f"Refused: this email goes out only when {_OWNER_FIRST} presses Send on its card, and no press of Send is "
           "on record for exactly this email. Do not retry it or try another route to send it. Put the whole email in "
           "your final status, exactly as you would send it, then stop.")
BUTTON_ONLY = f"An email goes out only when {_OWNER_FIRST} presses Send on its card."
SEND_ON_TELEGRAM = "The Send button is on the Telegram card."

SCHEMA = """
CREATE TABLE IF NOT EXISTS send_presses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id INTEGER NOT NULL,
  button TEXT NOT NULL,
  surface TEXT NOT NULL,
  pressed_at REAL NOT NULL,
  tool TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  call_json TEXT NOT NULL,
  used_at REAL,
  used_by TEXT NOT NULL DEFAULT '',
  passed_at REAL
);
CREATE INDEX IF NOT EXISTS send_presses_request ON send_presses(request_id, fingerprint);
"""
SCHEMA_PG = (SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
             .replace("request_id INTEGER", "request_id BIGINT").replace(" REAL", " DOUBLE PRECISION"))


# -- the call ---------------------------------------------------------------------------------------------------

def canonical(tool: str, args: Optional[Dict[str, Any]]) -> str:
    """The call as canonical JSON, with the mail signature and reply headers every carried-out mail call gets
    (signature.apply, which leaves a call it already shaped unchanged): the card's call and the call about to run
    then read the same, and any other change does not."""
    from . import signature
    shaped = signature.apply(str(tool or ""), dict(args or {}))
    return json.dumps({"tool": str(tool or ""), "args": shaped or {}}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)


def fingerprint(tool: str, args: Optional[Dict[str, Any]]) -> str:
    """The exact call: its tool name and the canonical JSON of its arguments."""
    return hashlib.sha256(canonical(tool, args).encode("utf-8")).hexdigest()


def owner_only_for(manager: Any) -> Callable[[List[str]], bool]:
    """Whether every recipient is the owner himself, by the gateway's own owner handles."""
    protected = list(getattr(getattr(manager, "executor", None), "protected", None) or [])

    def owner_only(recips: List[str]) -> bool:
        try:
            from .executor import _is_owner_handle
            return bool(recips) and all(_is_owner_handle(r, protected) for r in recips)
        except Exception:  # noqa: BLE001 - unsure: someone else
            return False
    return owner_only


def is_email_call(tool: str, args: Optional[Dict[str, Any]], manager: Any = None, req: Any = None) -> bool:
    return callclass.is_email_send(tool, args or {}, owner_only=owner_only_for(manager), manager=manager, req=req)


def held_call(req: Any) -> Optional[Tuple[str, Dict[str, Any]]]:
    """The call a request's card shows: its held call, else the paused call of its run."""
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    confirm = status.get("confirm") or {}
    if confirm.get("tool"):
        return str(confirm["tool"]), dict(confirm.get("args") or {})
    deferred = status.get("deferred") or {}
    if deferred.get("name") and deferred.get("kind") in ("send", "destructive"):
        return str(deferred["name"]), dict(deferred.get("input") or {})
    return None


def held_email(manager: Any, req: Any) -> bool:
    """Whether the card of this request shows an email send."""
    call = held_call(req)
    return bool(call) and is_email_call(call[0], call[1], manager, req)


# -- the press --------------------------------------------------------------------------------------------------

def record(store: Any, req: Any, *, surface: str, button: str = SEND_BUTTON) -> Optional[int]:
    """The owner pressed Send on this request's card: kept with the exact call the card shows. Only the button
    handlers call this; the store refuses any surface that is not a button."""
    call = held_call(req)
    if store is None or call is None or not hasattr(store, "record_send_press"):
        return None
    tool, args = call
    pid = store.record_send_press(int(req.id), surface=surface, button=button, tool=tool,
                                  fingerprint=fingerprint(tool, args), call_json=canonical(tool, args))
    logger.info("[send] #%s Send pressed on the %s (press %s)", req.id, surface, pid)
    return pid


def pressed(store: Any, rid: Any, tool: str, args: Optional[Dict[str, Any]]) -> bool:
    """An unused press of Send, younger than MAX_AGE_S, for exactly this call on this request."""
    if store is None or rid is None or not hasattr(store, "open_send_press"):
        return False
    try:
        return store.open_send_press(int(rid), fingerprint(tool, args), max_age_s=MAX_AGE_S) is not None
    except Exception:  # noqa: BLE001 - unreadable: not pressed
        logger.warning("[send] #%s presses could not be read", rid, exc_info=True)
        return False


def use(store: Any, rid: Any, tool: str, args: Optional[Dict[str, Any]], *, by: str) -> bool:
    """Use up one press for exactly this call, in the same transaction that finds it. True only then: one press,
    one send."""
    if store is None or rid is None or not hasattr(store, "use_send_press"):
        logger.warning("[send] #%s an email send was refused: no press could be read", rid)
        return False
    try:
        got = store.use_send_press(int(rid), fingerprint(tool, args), by=by, max_age_s=MAX_AGE_S)
    except Exception:  # noqa: BLE001 - unreadable: refused
        logger.warning("[send] #%s an email send was refused: its press could not be used", rid, exc_info=True)
        return False
    if got is None:
        logger.warning("[send] #%s an email send by %s was refused: no unused press of Send for exactly this call",
                       rid, by)
        return False
    logger.info("[send] #%s press %s used by %s", rid, got.get("id"), by)
    return True


def guard(manager: Any, req: Any, tool: str, args: Optional[Dict[str, Any]], *, by: str) -> str:
    """At the carrying out of a call: "" when it may run; REFUSED for an email send with no unused press of Send
    for exactly this call (then nothing is used up)."""
    if not is_email_call(tool, args, manager, req):
        return ""
    if use(getattr(manager, "store", None), getattr(req, "id", None), tool, args, by=by):
        return ""
    return REFUSED


# The request whose held call manager.perform_confirmed is carrying out now: the other engine's confirm path
# (JevAgent.perform) runs its one call with no request of its own, and its press is on this one.
_CARRYING: contextvars.ContextVar = contextvars.ContextVar("send_press_request", default=None)


def carrying(req: Any) -> Any:
    return _CARRYING.set(req)


def carried_done(token: Any) -> None:
    try:
        _CARRYING.reset(token)
    except (ValueError, RuntimeError):
        _CARRYING.set(None)


def carried() -> Any:
    return _CARRYING.get()


def passes_hold(store: Any, rid: Any, mode: str) -> bool:
    """An email the request's run sent with a press just used lets that one message past the gateway's own hold on
    messages to others, once (it was already shown and pressed)."""
    if mode != "email" or store is None or rid is None or not hasattr(store, "pass_send_press"):
        return False
    try:
        return bool(store.pass_send_press(int(rid), within_s=PASS_WINDOW_S))
    except Exception:  # noqa: BLE001
        return False


# -- a go-ahead that is not the button --------------------------------------------------------------------------

def needs_press(manager: Any, req: Any, source: str) -> bool:
    """A yes for this request may approve its email only from a button that wrote an unused press for exactly the
    call the card shows. True when this yes may not."""
    if not held_email(manager, req):
        return False
    if source not in BUTTON_SURFACES:
        return True
    tool, args = held_call(req)  # type: ignore[misc]
    return not pressed(getattr(manager, "store", None), getattr(req, "id", None), tool, args)


async def reshow(manager: Any, req: Any) -> Dict[str, Any]:
    """A typed go-ahead (or any yes that is not a press of Send) for an email: nothing is sent, and the email's
    card, with its Send button, is put in front of him again, once for this go-ahead."""
    status = dict(getattr(req, "status", None) or {})
    confirm = status.get("confirm") or {}
    shown = int(status.get(RESHOWN_KEY) or 0) + 1
    try:
        manager.store.put_status(int(req.id), RESHOWN_KEY, shown)
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import askcard
        if confirm.get("prepared"):
            from . import prepare
            text = await prepare.ask_text(manager, req, confirm)
        else:
            call = held_call(req) or ("", {})
            text = await askcard.held_card(manager, req, {**confirm, "tool": call[0], "args": {
                k: v for k, v in call[1].items() if k != "user_google_email"}})
        await manager.send_to_approver(text, kind="approval", ask=int(req.id))
    except Exception as exc:  # noqa: BLE001 - nothing is sent either way
        logger.warning("[send] #%s the email's card could not be shown again: %s", req.id, type(exc).__name__)
    logger.info("[send] #%s a go-ahead that is not a press of Send: nothing sent, card shown again", req.id)
    return {"ok": False, "state": "pending", "error": BUTTON_ONLY, "reshown": True}


def presses(store: Any, rid: int) -> List[Dict[str, Any]]:
    """Every press on a request, oldest first (kept, never deleted)."""
    try:
        return list(store.send_presses(int(rid)))
    except Exception:  # noqa: BLE001
        return []


def now() -> float:
    return time.time()
