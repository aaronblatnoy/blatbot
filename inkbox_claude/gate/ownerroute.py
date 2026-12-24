"""Which of the owner's own chats a message to him goes to.

The owner, 2026-12-09: what reaches him on its own goes to Telegram first, because it is more controllable.

The owner has up to two private chats with the assistant: Telegram (the bot) and iMessage. The rule
for anything sent to him, decided here by code and nowhere else:

* A request he started with a message in one of his own private chats keeps to that chat for
  everything sent to him about it, for the life of the request (the owner, 2026-12-12: what
  starts on iMessage continues on iMessage): a run's question to him, progress and status lines,
  the result, a failure or restart notice, the offers that follow it. No time window and no turn:
  the chat is read from the request's own inbound message (request_channel), so it holds 45 minutes
  later and after a restart. When he then writes about it on his other chat (answers there, adds to
  it there), the conversation has moved: what follows goes to the chat of his latest message on it
  (OWNER_CHAT on the request's status, written by note_wrote). A button tap is not writing.
* An approval card (an ask for his yes on a held write) still goes to ASKS_CHANNEL (2026-12-09: he
  wants them on Telegram for the buttons); when that is "same" it follows UPDATES_CHANNEL, and when
  it is "start" a card about a request he started in one of his chats goes to that chat.
* A reply to something he just said goes back on the channel he said it on, whatever the setting
  (he texts on iMessage, the answer comes on iMessage). "Just said" is the turn his message started
  and anything that turn set going, for up to REPLY_WINDOW_S (OWNER_TURN, a context variable).
  Only a message in one of his own private chats starts such a turn: what he says in a group is
  answered in the group, so anything sent to his own chat about it is an update, not a reply
  (2026-12-09: goal notices about group requests landed on iMessage).
* A message the sender marks unprompted (goal notices, a code-change outcome for a request that
  did not come from his own chat) goes to UPDATES_CHANNEL even inside a turn of his.
* Everything else the assistant sends him on its own (feed notices, outcomes of work it started,
  schedule and follow-up reports, failure and restart notices, people notices) goes to
  UPDATES_CHANNEL: Telegram by default, iMessage as the other value.
* Telegram is used only when the bot has a chat with him and Telegram is on; an instance with no
  iMessage line (the team instance) always uses Telegram; one with no Telegram owner always uses iMessage.
* A voice call's follow-up keeps going to iMessage (the caller passes channel="imessage").

The two chats are one conversation: whatever goes out on either is written to the owner's single
record (manager.OWNER_THREAD), and "the last thing said to him" (the ask a bare "yes" answers, the
card "that email" means) is read across both (last_sent, recent_sent).
"""
from __future__ import annotations

import contextvars
import functools
import json
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

CHANNELS = ("telegram", "imessage")
START = "start"             # ASKS_CHANNEL: an approval card goes where the task started
OWNER_CHAT = "owner_chat"   # request status: the chat of his latest message about it, once it moved
# Topics of things it says on its own (gate/notify.py): never about the request a run is working on,
# even when one is sent from inside that run.
ON_ITS_OWN_TOPICS = frozenset({"goals", "people", "feeds", "suggestions"})
REPLY_WINDOW_S = 30 * 60
# Kinds of message that are low importance: delivered on Telegram without a sound.
QUIET_KINDS = frozenset({"notice"})

# The channel the owner wrote on in the turn being handled now ({"mode", "at"}, plus "wrote" when the
# turn is a message he wrote rather than a button he tapped), or None.
OWNER_TURN: "contextvars.ContextVar[Optional[Dict[str, Any]]]" = contextvars.ContextVar(
    "owner_turn", default=None)
# The request a message being sent now is about, for code that is not its run (a held call performed
# after his yes, a restart notice). A run itself is known by runguard.current().
ABOUT: "contextvars.ContextVar[Optional[int]]" = contextvars.ContextVar("owner_about", default=None)


def begin_turn(mode: Optional[str]) -> contextvars.Token:
    """Mark the current turn as the owner's own (mode = the channel he wrote on), or as nobody's
    (None). Returns the token to end it with (end_turn)."""
    value = {"mode": str(mode), "at": time.time()} if mode else None
    return OWNER_TURN.set(value)


def end_turn(token: contextvars.Token) -> None:
    try:
        OWNER_TURN.reset(token)
    except (ValueError, RuntimeError):
        OWNER_TURN.set(None)


def mark_wrote() -> None:
    """The turn being handled is a message he wrote (not a tap on a button)."""
    turn = OWNER_TURN.get()
    if turn:
        turn["wrote"] = True


def wrote_on() -> str:
    """The private chat of the message of his being handled now; "" in a tap, outside his turns, or
    past the reply window."""
    turn = OWNER_TURN.get()
    if not turn or not turn.get("wrote") or str(turn.get("mode") or "") not in CHANNELS:
        return ""
    if time.time() - float(turn.get("at") or 0) > REPLY_WINDOW_S:
        return ""
    return str(turn["mode"])


def begin_about(request_id: Optional[int]) -> contextvars.Token:
    """Mark what is sent from here on as being about this request (end_about to stop)."""
    return ABOUT.set(int(request_id) if request_id else None)


def end_about(token: contextvars.Token) -> None:
    try:
        ABOUT.reset(token)
    except (ValueError, RuntimeError):
        ABOUT.set(None)


def about_request(fn):
    """A manager method taking a request first: what it sends to him is about that request."""
    @functools.wraps(fn)
    async def wrapper(self, req, *args, **kwargs):
        token = begin_about(getattr(req, "id", None))
        try:
            return await fn(self, req, *args, **kwargs)
        finally:
            end_about(token)
    return wrapper


def _channel_of_mode(mode: str) -> str:
    """The owner's chat a reply on `mode` belongs to: Telegram for Telegram, iMessage for the rest
    (iMessage itself, and the surfaces whose owner replies always went to iMessage)."""
    return "telegram" if str(mode or "") == "telegram" else "imessage"


def reply_channel() -> str:
    """The channel the owner just wrote on, while a reply to it is still a reply; "" otherwise."""
    turn = OWNER_TURN.get()
    if not turn or not turn.get("mode"):
        return ""
    if time.time() - float(turn.get("at") or 0) > REPLY_WINDOW_S:
        return ""
    return _channel_of_mode(turn["mode"])


# --- the owner's two chats -------------------------------------------------------------------

def _tid(manager: Any) -> str:
    return str(getattr(manager, "approver_telegram_id", "") or "").strip()


def _conv(manager: Any) -> str:
    return str(getattr(manager, "approver_conv", "") or "").strip()


def targets(manager: Any) -> Dict[str, Tuple[str, Dict[str, Any]]]:
    """{channel: (outbox target, routing meta)} for each private chat the owner has with it."""
    out: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    tid, conv = _tid(manager), _conv(manager)
    if tid:
        out["telegram"] = (f"tg:{tid}", {"telegram_chat_id": tid, "telegram_user_id": tid,
                                         "sender": f"telegram:{tid}"})
    if conv:
        out["imessage"] = (f"imessage:{conv}", {"conversation_id": conv})
    return out


def address(manager: Any, target: str, mode: str, meta: Dict[str, Any]) -> Tuple[str, str, Dict[str, Any]]:
    """Where a message meant for his one record goes: his own chat (pick), or unchanged when he has none here."""
    chats, where = targets(manager), pick(manager)
    return (chats[where][0], where, {**meta, **chats[where][1]}) if where in chats else (target, mode, meta)


def is_owner_dm(manager: Any, target: str) -> bool:
    """Whether an outbox target is one of the owner's own private chats (never a group)."""
    t = str(target or "")
    conv = _conv(manager)
    if conv and t == conv:
        return True         # his iMessage chat as a session names it (the bare conversation id)
    return any(t == tgt for tgt, _ in targets(manager).values())


def twins(manager: Any, target: str) -> List[str]:
    """For one of the owner's private chats, both of them (this one first); otherwise [target]."""
    t = str(target or "")
    own = [tgt for tgt, _ in targets(manager).values()]
    if t not in own:
        return [t]
    return [t] + [o for o in own if o != t]


def telegram_ready(manager: Any) -> bool:
    """Telegram can reach him: the bot is on and has a private chat with him."""
    tid = _tid(manager)
    if not tid:
        return False
    try:
        from .. import telegram
        if not telegram.enabled():
            return False
    except Exception:
        return False
    try:
        return manager.store.thread_route(f"tg:{tid}") is not None
    except Exception:
        return False


def _usable(manager: Any, channel: str) -> str:
    """`channel` when it can be used, else the other one (or "" when he has neither)."""
    tid, conv = _tid(manager), _conv(manager)
    if not tid and not conv:
        return ""
    if not conv:
        return "telegram"           # no iMessage line (the team instance): Telegram only
    if not tid:
        return "imessage"
    if channel == "telegram":
        return "telegram" if telegram_ready(manager) else "imessage"
    return "imessage"


def _setting(name: str, default: str) -> str:
    try:
        from . import settings
        return str(settings.get(name) or default).strip().lower()
    except Exception:
        return default


def updates_channel(manager: Any) -> str:
    """Where what it sends on its own goes: UPDATES_CHANNEL (Telegram by default)."""
    want = _setting("UPDATES_CHANNEL", "telegram")
    return _usable(manager, want if want in CHANNELS else "telegram")


def asks_channel(manager: Any) -> str:
    """Where an ask for his yes goes: ASKS_CHANNEL, or UPDATES_CHANNEL when that is "same" (and when
    it is "start" but the ask is about nothing he started in one of his chats)."""
    want = _setting("ASKS_CHANNEL", "same")
    if want not in CHANNELS:
        return updates_channel(manager)
    return _usable(manager, want)


def pick(manager: Any, *, ask: bool = False, channel: str = "", unprompted: bool = False,
         req: Any = None, card: bool = False) -> str:
    """The one channel a message to him goes to (see the module notes for the order). Every
    message to the owner is routed here (manager.send_to_approver); tests/test_goal_channel.py
    fails on any new code that addresses his chats some other way. `req` is the request the
    message is about (concerning()); `card` marks an ask for his yes on a held write, as opposed
    to a question answered with his words."""
    if channel in CHANNELS:
        return _usable(manager, channel)
    own = request_channel(manager, req)
    if ask:
        if own and (not card or _setting("ASKS_CHANNEL", "same") == START):
            return _usable(manager, own)
        return asks_channel(manager)
    if unprompted:
        return updates_channel(manager)
    if own:
        return _usable(manager, own)
    reply = reply_channel()
    if reply:
        return _usable(manager, reply)
    return updates_channel(manager)


# --- the chat a request of his keeps to ------------------------------------------------------

def _request(manager: Any, req: Any) -> Any:
    """A request, from itself or its id (None when there is none)."""
    if req is None or req is False:
        return None
    if isinstance(req, int) or (isinstance(req, str) and str(req).isdigit()):
        try:
            return manager.store.get_request(int(req))
        except Exception:
            return None
    return req


def started_in(manager: Any, req: Any) -> str:
    """Which of his own private chats he started this request in, read from what is stored: the
    request's inbound message is written to his one record (manager.OWNER_THREAD) only when it came
    from one of his private chats (what he says in a group is written to the group), with the surface
    it came in on. "" for a request born of anything else (a group, someone else, a feed, a goal, a
    schedule, a follow-up, a call, the console)."""
    req = _request(manager, req)
    if req is None or is_automatic(req):
        return ""
    if str(getattr(req, "mode", "") or "") not in CHANNELS:
        return ""
    try:
        row = manager.store.message_row(getattr(req, "inbound_id", None))
    except Exception:
        return ""
    if not row or row.get("kind") != "inbound":
        return ""
    from .manager import OWNER_THREAD
    if str(row.get("chat_id") or "") != OWNER_THREAD:
        return ""
    mode = str(row.get("mode") or "")
    return mode if mode in CHANNELS else ""


def request_channel(manager: Any, req: Any) -> str:
    """The chat everything about this request goes to: where he started it, or, once he wrote about
    it on his other chat, the chat of his latest message on it. "" when he did not start it in one of
    his own private chats."""
    req = _request(manager, req)
    start = started_in(manager, req)
    if not start:
        return ""
    moved = str(((getattr(req, "status", None) or {}).get(OWNER_CHAT)) or "")
    return moved if moved in CHANNELS else start


def asked_on(manager: Any, req: Any) -> Optional[Tuple[str, str, Dict[str, Any]]]:
    """The owner, 2026-12-20: wherever the question is from, that is where the answer goes, unless told
    otherwise. For a request he asked for himself on a surface that is not one of his two private chats
    (the console, WhatsApp, any surface added later: no list is kept here), the (target, mode, meta) to
    answer it on: the chat it came in on and that chat's stored route. None when the request is not his
    own message, came from his private chats (request_channel keeps those), was a call (a call's
    follow-up has its own rule) or has no route to answer on."""
    req = _request(manager, req)
    if req is None or is_automatic(req):
        return None
    mode = str(getattr(req, "mode", "") or "")
    chat = str(getattr(req, "chat_id", "") or "")
    if not mode or not chat or mode in CHANNELS or mode == "voice":
        return None
    try:
        if not manager._owner_message(req):
            return None
        route = manager.store.thread_route(chat)
    except Exception:
        return None
    if not route or str(route.get("mode") or "") != mode:
        return None
    return chat, mode, dict(route.get("meta") or {})


def note_wrote(manager: Any, req: Any) -> None:
    """He wrote about this request in the message being handled now (an answer to its question, an
    addition to its run): when that was on his other chat, the conversation about it is there now."""
    channel = wrote_on()
    if not channel:
        return
    req = _request(manager, req)
    current = request_channel(manager, req)
    if not current or current == channel:
        return
    try:
        manager.store.put_status(int(req.id), OWNER_CHAT, channel)
        logger.info("[owner] #%s: he wrote about it on %s; what follows goes there", req.id, channel)
    except Exception as exc:
        logger.warning("[owner] #%s: could not note the chat he moved to: %s", getattr(req, "id", "?"), exc)


def concerning(manager: Any, *, ask: Any = None, failure: Any = None, about: Any = None,
               topic: str = "") -> Any:
    """The request a message to him is about: the one it names (its ask, its failure, `about`), else
    the one being worked on where it is sent from (ABOUT, or the run: runguard.current()). Nothing for
    a topic it brings up on its own (a goal, a People record, a feed heads-up, a suggestion)."""
    for named in (about, failure, ask):
        if named:
            return _request(manager, named)
    if topic in ON_ITS_OWN_TOPICS:
        return None
    rid = ABOUT.get()
    if not rid:
        try:
            from . import runguard
            rid = runguard.current()
        except Exception:
            rid = None
    return _request(manager, rid) if rid else None


def session_redirect(manager: Any, session: Any, extra_meta: Optional[Dict[str, Any]] = None
                     ) -> Optional[Tuple[str, str, Dict[str, Any]]]:
    """For a text a session of his own private chat is about to send about a request he has since
    taken to his other chat: (target, mode, meta) of that chat. None to send where the session is."""
    mode = str(getattr(session, "mode", "") or "")
    if mode not in CHANNELS:
        return None
    try:
        if not session.is_approver() or session.in_group():
            return None
    except Exception:
        return None
    rid = (extra_meta or {}).get("_request_id")
    req = _request(manager, rid) if rid else concerning(manager)
    want = request_channel(manager, req)
    if not want:
        return None
    want = _usable(manager, want)
    chats = targets(manager)
    if not want or want == mode or want not in chats:
        return None
    target, meta = chats[want]
    return target, want, dict(meta)


def is_automatic(req: Any) -> bool:
    """A request nobody just asked for in a message: born of a feed, a goal, a suggestion, a
    schedule or a follow-up rather than of an inbound message of his."""
    if req is None:
        return True
    status = getattr(req, "status", None) or {}
    if getattr(req, "schedule_id", None):
        return True
    if any(status.get(k) for k in ("prepare", "feed_source", "goal_ask", "suggestion_id", "followup_id")):
        return True
    return not getattr(req, "inbound_id", None)


def unprompted(manager: Any, req: Any) -> bool:
    """Whether a message about this request is something sent on its own rather than a reply to
    what he wrote in his own chat: an automatic request, or one that came from a group or from
    someone else (its answer went there; what he hears about it is an update)."""
    if req is None or is_automatic(req):
        return True
    from .manager import OWNER_THREAD
    chat = str(getattr(req, "chat_id", "") or "")
    return not (chat == OWNER_THREAD or is_owner_dm(manager, chat) or started_in(manager, req))


# --- one conversation across both ------------------------------------------------------------

def _meta(row: Dict[str, Any]) -> Dict[str, Any]:
    try:
        return json.loads(row.get("meta_json") or "{}") or {}
    except (TypeError, ValueError):
        return {}


def last_sent(manager: Any) -> Optional[Dict[str, Any]]:
    """The newest message that went out to him on either of his chats."""
    best: Optional[Dict[str, Any]] = None
    for target, _ in targets(manager).values():
        try:
            row = manager.store.last_sent_outbox(target)
        except Exception:
            row = None
        if row and (best is None or (float(row.get("sent_at") or 0), int(row.get("id") or 0)) >
                    (float(best.get("sent_at") or 0), int(best.get("id") or 0))):
            best = row
    return best


def recent_sent(manager: Any, target: str, limit: int) -> List[Dict[str, Any]]:
    """The newest messages sent to this chat, newest first; for one of his own chats, the newest
    sent to either of them, merged by time."""
    rows: List[Dict[str, Any]] = []
    for t in twins(manager, target):
        try:
            rows.extend(manager.store.recent_sent_outbox(t, limit))
        except Exception as exc:
            logger.debug("[owner] could not read the outbox of %s: %s", t, exc)
    rows.sort(key=lambda r: (float(r.get("sent_at") or 0), int(r.get("id") or 0)), reverse=True)
    return rows[:limit]


def recent_texts(manager: Any, target: str, mode: str, since: float) -> List[Dict[str, Any]]:
    """What went out recently to this chat, for the duplicate check: this chat on this mode, plus,
    for one of his own chats, whatever went to his other one (a notice delivered on one is never
    repeated on the other, restarts included: the outbox is on disk)."""
    out = list(manager.store.recent_outbox_sends(target, since, mode))
    for t in twins(manager, target)[1:]:
        out.extend(manager.store.recent_outbox_sends(t, since))
    return out


def edit_row(manager: Any, target: str, key: str, within_s: float = 24 * 3600) -> Optional[Dict[str, Any]]:
    """The message on this Telegram chat that a later update with the same key replaces in place:
    the newest sent row carrying `update_key` == key, if it is still the newest thing said there."""
    if not key:
        return None
    try:
        rows = manager.store.recent_sent_outbox(target, 1)
    except Exception:
        return None
    row = rows[0] if rows else None
    if (row is None or time.time() - float(row.get("sent_at") or 0) > within_s
            or _meta(row).get("update_key") != key or not row.get("provider_message_id")):
        return None     # something else was said since (or nothing to edit): a new message instead
    return row
