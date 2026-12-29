"""A Claude Code session on the owner's own machine is stopped at a permission prompt: the text that says so carries
Yes and No, and his tap answers that one prompt.

The owner, 2026-12-24: he gets a text every time a session waits for his yes, and wants to answer it from there.

Three parties, and what each of them holds:

* the machine's own hook (outside this repository) knows the prompt. It makes the prompt's one-time id, asks for the
  text, then keeps polling for the answer for as long as the prompt is open, and says when it is not open any more.
* this module keeps one small record per prompt and sends the text through the one way everything reaches the owner
  (manager.send_to_approver). It never runs anything and never decides anything.
* Claude Code applies the answer, to the one prompt that hook run belongs to.

How the machine reaches it: POST /permission on the gateway's local socket (gate/localproof.py: mode 600, never TCP,
never the tunnel).

    {"op": "ask", "id": "<32 hex>", "session": "<name>", "agent": true, "tool": "Bash", "what": "<its description>",
     "command": "<the command, or the main argument>"}      sends the text, once per id
                                   "held": true when the prompt is not on screen there while it waits (a subagent's,
                                   which the machine holds back for his tap): the text then does not say it is
    {"op": "poll", "id": ...}      {"ok": true, "state": "open|yes|no|terminal|gone"}; polling is also how this
                                   module knows that someone is there to act on a tap
    {"op": "close", "id": ..., "how": "terminal|gone"}      the prompt was answered there, or went away

A tap (``perm:<id>:y`` / ``perm:<id>:n``) counts only from the owner's own account, in his private chat, once, while
the record is open and its hook is still polling. Everything else changes nothing. Nothing is ever answered by time
passing: with no tap there is no answer.
"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ROUTE = "/permission"
PREFIX = "perm:"
KEY = "PERMISSION_PROMPTS"
KEEP_S = 3 * 24 * 3600           # a record older than this is forgotten (its buttons then say so)
ALIVE_S = 20.0                   # a hook that has not polled for this long is not there to act on a tap
WHAT_MAX, COMMAND_MAX = 200, 400
YES, NO = "Yes", "No"
OPEN = "open"
STATES = (OPEN, "yes", "no", "terminal", "gone")
WHOLE = "The whole command is in the terminal."

_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_DATA_RE = re.compile(r"^perm:([0-9a-f]{32}):([yn])$")
HELD = "{session} is waiting for your yes{agent}."     # not on screen in the terminal: this text is the prompt
_HEADS = {OPEN: "{session} is waiting for your yes in the terminal{agent}.",
          "yes": "Answered Yes: {session}{agent}.",
          "no": "Answered No: {session}{agent}.",
          "terminal": "Answered in the terminal: {session}{agent}.",
          "gone": "No longer waiting: {session}{agent}."}

_seen: Dict[str, float] = {}     # id -> when its hook last polled (this process only: it polls again after a restart)


class Refused(ValueError):
    """A request this route will not carry out (the reason is safe to show the caller)."""


# -- the words ----------------------------------------------------------------------------------------

def _clean(value: Any) -> str:
    """One line of visible characters: no control, invisible, direction-changing or private-use character can make
    a command read as another one."""
    text = " ".join(str(value or "").split())
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs", "Cn"))


def _shown(value: Any, limit: int) -> tuple:
    """(what is shown, whether that is all of it): credentials masked, ids out, cut at `limit`."""
    from .. import logredact
    from . import ownertext
    whole = " ".join(str(value or "").split())
    text = " ".join(ownertext.strip_ids(logredact.redact(_clean(whole))).split())
    if len(text) > limit:
        text = text[:limit - 3].rstrip() + "..."
    return text, text == whole


def words(fields: Dict[str, Any]) -> Dict[str, Any]:
    """The parts of the text, from what the machine sent."""
    session, _ = _shown(fields.get("session"), 80)
    tool, _ = _shown(fields.get("tool"), 80)
    what, _ = _shown(fields.get("what"), WHAT_MAX)
    command, whole = _shown(fields.get("command"), COMMAND_MAX)
    if not (what or command):
        raise Refused("a permission prompt names what it would do")
    return {"session": session or "A session", "agent": bool(fields.get("agent")), "tool": tool or "Tool",
            "what": what, "command": command, "whole": whole, "held": fields.get("held") is True}


def text_of(rec: Dict[str, Any]) -> str:
    """The message as it stands now."""
    w = rec["words"]
    held = bool(w.get("held"))          # a record made before this field is one that was on screen
    head = (HELD if held and rec["state"] == OPEN else _HEADS[rec["state"]]).format(
        session=w["session"], agent=" (asked by one of its agents)" if w["agent"] else "")
    lines = [head, f"{w['tool']}: {w['what'] or w['command']}"]
    if w["what"] and w["command"]:
        lines.append(f"Command: {w['command']}")
    if rec["state"] == OPEN and not w["whole"] and not held:
        lines.append(WHOLE)
    return "\n".join(lines)


def as_edit(rec: Dict[str, Any]) -> str:
    """The same words for an edit of the message: its first line bold, which also makes Telegram show every other
    character as it is written (a * or a _ in a command is not formatting)."""
    from ..telegram import BOLD
    head, _, rest = text_of(rec).partition("\n")
    return f"{BOLD[0]}{head}{BOLD[1]}\n{rest}"


def buttons(pid: str) -> List[List[Dict[str, str]]]:
    return [[{"text": YES, "callback_data": f"{PREFIX}{pid}:y"}, {"text": NO, "callback_data": f"{PREFIX}{pid}:n"}]]


# -- the records --------------------------------------------------------------------------------------

def _load(store: Any) -> Dict[str, Dict[str, Any]]:
    try:
        rows = json.loads((store.settings() or {}).get(KEY) or "{}")
    except (ValueError, TypeError):
        return {}
    if not isinstance(rows, dict):
        return {}
    return {k: v for k, v in rows.items() if isinstance(v, dict) and v.get("state") in STATES}


def _save(store: Any, rows: Dict[str, Dict[str, Any]]) -> None:
    old = time.time() - KEEP_S
    store.set_setting(KEY, json.dumps({k: v for k, v in rows.items() if float(v.get("at") or 0) >= old}))


def get(store: Any, pid: str) -> Optional[Dict[str, Any]]:
    return _load(store).get(pid)


def _move(store: Any, pid: str, state: str, *, over: tuple = (OPEN,), **more: Any) -> Optional[Dict[str, Any]]:
    """The record in its new state, or None when it is not in one of `over`. No await: of two answers one wins."""
    rows = _load(store)
    rec = rows.get(pid)
    if rec is None or rec["state"] not in over:
        return None
    rec.update(more, state=state, answered_at=time.time())
    _save(store, rows)
    return rec


# -- the machine's side -------------------------------------------------------------------------------

async def handle(manager: Any, payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise Refused("the request must be a JSON object")
    pid = str(payload.get("id") or "")
    if not _ID_RE.match(pid):
        raise Refused("a permission prompt has a one-time id")
    op = payload.get("op")
    if op == "ask":
        return await _ask(manager, pid, payload)
    rec = get(manager.store, pid)
    if rec is None:
        return {"ok": False, "error": "no such prompt"}
    if op == "poll":
        _seen[pid] = time.monotonic()
        return {"ok": True, "state": rec["state"]}
    if op == "close":
        how = payload.get("how")
        if how not in ("terminal", "gone"):
            raise Refused("a prompt closes as terminal or gone")
        # Also over his tap: the machine knows whether that tap was still in time, and the message says what happened.
        moved = _move(manager.store, pid, how, over=(OPEN, "yes", "no"))
        _seen.pop(pid, None)
        if moved is not None:
            await _settle(manager, pid, moved)
        return {"ok": True, "state": how if moved else rec["state"]}
    raise Refused("op is ask, poll or close")


async def _ask(manager: Any, pid: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    from . import ownerroute
    rows = _load(manager.store)
    if pid in rows:
        return {"ok": True, "state": rows[pid]["state"]}         # asked again after a lost answer: never a second text
    if ownerroute.pick(manager, channel="telegram") != "telegram":
        raise Refused("the owner has no Telegram chat with the bot, so there are no buttons")
    rec = {"at": time.time(), "state": OPEN, "words": words(payload)}
    rows[pid] = rec
    _save(manager.store, rows)
    _seen[pid] = time.monotonic()
    await manager.send_to_approver(text_of(rec), kind="approval", exact=True, channel="telegram", unprompted=True,
                                   buttons=buttons(pid))
    from . import stalebuttons
    rows_sent = stalebuttons.rows_matching(manager, f'"callback_data": "{PREFIX}{pid}:', _ours(pid))
    if not rows_sent:
        _move(manager.store, pid, "gone")
        return {"ok": False, "error": "the text did not reach the owner's chat"}
    now = get(manager.store, pid) or rec
    if now["state"] != OPEN:
        await _settle(manager, pid, now)                         # answered there while the text was on its way
    elif rows_sent[0].get("text") != text_of(rec):
        # Some rule for what the assistant writes changed a word. This is not its writing: he says yes to exactly
        # what the machine would run, so the message is put back to that, buttons and all.
        logger.warning("[permission] the text was changed on its way out; put back as it was")
        await stalebuttons.settle(manager, rows_sent[0], drop=lambda b: False, text=as_edit(rec), html=False, force=True)
    logger.info("[permission] a session's prompt was sent to the owner with its buttons")
    return {"ok": True, "state": now["state"]}


def _ours(pid: str) -> Any:
    return lambda meta, b: str(b.get("callback_data") or "").startswith(f"{PREFIX}{pid}:")


def is_open_card(store: Any, meta: Any) -> bool:
    """Whether a message is itself the text of a prompt that is open: what it says is waiting for his yes really is, on
    its own buttons (gate/yescheck.py asks before it takes such a sentence out)."""
    for row in (meta or {}).get("telegram_buttons") or []:
        for b in row:
            m = _DATA_RE.match(str((b or {}).get("callback_data") or ""))
            if m and (get(store, m.group(1)) or {}).get("state") == OPEN:
                return True
    return False


async def _settle(manager: Any, pid: str, rec: Dict[str, Any], t: Optional[Dict[str, Any]] = None) -> None:
    """The message says what happened and loses its buttons, on Telegram and in its stored copy."""
    from . import stalebuttons
    if t is not None:
        row = manager.store.outbox_by_provider_id(f"tg:{t['chat_id']}:{t['message_id']}")
        await stalebuttons.settle(manager, row, chat_id=t["chat_id"], message_id=t["message_id"],
                                  drop=lambda b: True, text=as_edit(rec), html=False, force=True)
        return
    if rec.get("message"):                                       # a tap has already taken its buttons off
        chat, message = rec["message"]
        row = manager.store.outbox_by_provider_id(f"tg:{chat}:{message}")
        await stalebuttons.settle(manager, row, chat_id=chat, message_id=message,
                                  drop=lambda b: True, text=as_edit(rec), html=False, force=True)
        return
    for row in stalebuttons.rows_matching(manager, f'"callback_data": "{PREFIX}{pid}:', _ours(pid)):
        await stalebuttons.settle(manager, row, drop=lambda b: True, text=as_edit(rec), html=False, force=True)


# -- his side -----------------------------------------------------------------------------------------

async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """Yes or No under a prompt's text: only the owner, in his own private chat, once, while it is open."""
    from .. import telegram

    async def say(text: str = "") -> None:
        try:
            await telegram.answer_tap(t["id"], text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[permission] could not acknowledge a tap: %s", type(exc).__name__)

    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if not owner or str(t.get("from_id") or "") != owner or t.get("is_bot") \
            or t.get("chat_type") != "private" or str(t.get("chat_id") or "") != owner:
        await say("Only the owner can answer this.")
        return {"result": "refused"}
    m = _DATA_RE.match(str(t.get("data") or ""))
    rec = get(manager.store, m.group(1)) if m else None
    if m is None or rec is None:
        await say("That prompt is gone.")
        return {"result": "unknown"}
    pid = m.group(1)
    if rec["state"] != OPEN:
        await _settle(manager, pid, rec, t)
        await say("Already answered.")
        return {"result": "already", "state": rec["state"]}
    if time.monotonic() - _seen.get(pid, float("-inf")) > ALIVE_S:
        # Nobody is there to act on it. Not kept for later: a yes given now is never applied at some other time.
        await say("The session can't be reached right now, so nothing was answered.")
        return {"result": "unreachable"}
    state = "yes" if m.group(2) == "y" else "no"
    # No await since the state was read: one tap counts.
    moved = _move(manager.store, pid, state, message=[str(t["chat_id"]), str(t["message_id"])])
    if moved is None:
        await say("Already answered.")
        return {"result": "already"}
    logger.info("[permission] the owner answered %s", state)
    await _settle(manager, pid, moved, t)
    await say()
    return {"result": state}
