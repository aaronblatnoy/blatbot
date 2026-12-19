"""Delete messages this assistant itself sent on Telegram, through its own bot.

The owner (2026-12-19) asked the assistant to delete its last three messages in a group. It answered that none of
its tools could delete Telegram messages, and offered Try again. The Bot API does it: deleteMessage removes a
message the bot itself sent, in a private chat, a group or a supergroup, within 48 hours of sending. Every message
the bot sends is already kept in the outbox with the id Telegram gave it ("tg:<chat>:<message>"), so the tool only
ever picks from that record.

What it can touch: only rows of the outbox that the bot sent into that very chat and Telegram confirmed (store.
own_telegram_sent). No input takes a message id from the model: a call names the chat and either the last N of its
own messages there or numbers from the listing this tool returns (each line: when it was sent and its opening
words). Counting is fixed to the messages sent before the request arrived, so "the last three" is the same three
when the call is held for the owner's yes and when it runs. A deleted message's row stays, marked 'deleted'.

When it runs (permhook and the Jev engine call decide() below): the owner's own request in his own direct chat runs
at once; anyone else's request, a request asked in a group, and proactive or background work wait for his yes on
the card, whose button is Delete. A listing touches nothing and always runs.
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

import logging
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

TOOL = "mcp__host__telegram_delete_own_messages"
LIMIT_S = 48 * 3600          # Telegram: a bot deletes its own message within 48 hours of sending it
MAX_LAST = 20
MAX_LIST = 30
HERE_WORDS = {"here", "this chat", "this group", "the chat this request came from"}

DESCRIPTION = (
    "DELETE MESSAGES THIS ASSISTANT ITSELF SENT ON TELEGRAM (its own bot's messages, never anyone else's), in a "
    "group or a direct chat. Give the chat (a group's title as the assistant knows it, or \"here\" for the chat "
    "this request came from) and either last (its last N messages there, counted before this request arrived) or "
    "numbers from the listing. Call it with list true first to see its own recent messages there, numbered, each "
    "with when it was sent and its opening words. Telegram deletes a bot's message only within 48 hours of "
    "sending; each message's result is said plainly (deleted, too old, already gone, refused with Telegram's "
    "reason). It waits for the owner's yes unless the owner asked in his own direct chat.")
SCHEMA = {"type": "object", "required": ["chat"], "properties": {
    "chat": {"type": "string", "description": "the group's title as the assistant knows it, or \"here\" for the chat "
                                              "this request came from"},
    "last": {"type": "integer", "minimum": 1, "maximum": MAX_LAST,
             "description": "delete its last N messages in that chat (sent before this request arrived)"},
    "numbers": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": MAX_LIST}, "maxItems": MAX_LAST,
                "description": "delete these messages by their number in this tool's own listing (1 is the newest)"},
    "list": {"type": "boolean", "description": "true: only list its own recent messages there, numbered; deletes "
                                               "nothing"}},
    "additionalProperties": False}
PURPOSE = ("DELETE THE ASSISTANT'S OWN TELEGRAM MESSAGES in a group or chat (its last N, or ones picked from its "
           "listing), within Telegram's 48 hours. Use it instead of saying no tool can delete them.")
REFUSAL = f"Only {_OWNER_FIRST}, or his yes on its card, can delete this assistant's messages. Nothing was deleted."


# ---------------------------------------------------------------------------------------------
# When it may run without a card
# ---------------------------------------------------------------------------------------------

def is_listing(args: Dict[str, Any]) -> bool:
    return bool((args or {}).get("list"))


def _in_group(req: Any, manager: Any) -> bool:
    """The request was asked in a group chat. Unknown counts as a group (held)."""
    from . import permhook
    try:
        return permhook._asked_in_group(req, manager)
    except Exception:  # noqa: BLE001
        return True


def owner_direct(req: Any, manager: Any, *, from_owner: bool) -> bool:
    """The owner's own request, asked just now in his own direct chat (not a group, a schedule, a timer, a goal, a
    suggestion or prepared work)."""
    from . import permhook
    if req is None or manager is None:
        return False
    return permhook.owner_own(req, manager, from_owner) and not _in_group(req, manager)


def hold_reason(args: Dict[str, Any]) -> str:
    return f"Ask {_OWNER_FIRST} before deleting {_what(args)} in {_where(args)}."


def decide(req: Any, args: Dict[str, Any], *, manager: Any, from_owner: bool) -> Tuple[str, str, str]:
    """permhook's decision once the tool is in the run's scope: a listing runs; a delete runs at once only for the
    owner's own request in his direct chat; otherwise it waits for his yes on its card."""
    if is_listing(args):
        return "allow", "", ""
    if owner_direct(req, manager, from_owner=from_owner):
        return "allow", "", ""
    return "defer", hold_reason(args), "destructive"


def confirmed_in(req: Any, manager: Any, args: Dict[str, Any]) -> bool:
    """His yes on this exact call's card, read fresh from the request (a resumed run makes the call again)."""
    try:
        fresh = manager.store.get_request(int(req.id)) if manager is not None and req is not None else req
    except Exception:  # noqa: BLE001
        fresh = req
    st = (getattr(fresh, "status", None) or {}) if fresh is not None else {}
    held = st.get("deferred") or {}
    return ((st.get("deferred_decision") or {}).get("allow") is True and held.get("name") == TOOL
            and (held.get("input") or {}) == (args or {}))


# ---------------------------------------------------------------------------------------------
# Words: the chat by its name, each message by when it was sent and its opening words
# ---------------------------------------------------------------------------------------------

def _is_here(chat: Any) -> bool:
    return " ".join(str(chat or "").lower().split()) in HERE_WORDS


def _where(args: Dict[str, Any]) -> str:
    chat = " ".join(str((args or {}).get("chat") or "").split())
    if not chat or re.fullmatch(r"(?:tg:)?-?\d{5,}", chat):
        return "a Telegram chat"
    return "this chat" if _is_here(chat) else chat


def _what(args: Dict[str, Any]) -> str:
    args = args or {}
    numbers = [n for n in (args.get("numbers") or []) if isinstance(n, int)]
    n = len(numbers) if numbers else int(args.get("last") or 0)
    if numbers:
        return f"{n} of its messages" if n != 1 else "one of its messages"
    if n == 1:
        return "its last message"
    return f"its last {n} messages" if n else "its messages"


def when_sent(epoch: Any) -> str:
    """Dec 19, 2:02 PM, in the owner's time."""
    from .hosttools import _EASTERN
    try:
        return datetime.fromtimestamp(float(epoch), _EASTERN).strftime("%b %-d, %-I:%M %p")
    except (TypeError, ValueError, OverflowError):
        return "an unknown time"


_TAG_RE = re.compile(r"<[^>]+>")


def opening_words(text: Any, words: int = 8, chars: int = 60) -> str:
    """The first words of a message as it reads, in quotes, never an id."""
    from .. import telegram
    from . import ownertext
    plain = _TAG_RE.sub(" ", telegram.visible(str(text or "")))
    plain = re.sub(r"[*_`#>]+", "", plain)
    plain = ownertext.strip_ids(" ".join(plain.split()))
    plain = " ".join(plain.split())
    if not plain:
        return "(no words: a file or a card)"
    cut = " ".join(plain.split()[:words])
    if len(cut) > chars:
        cut = cut[:chars].rsplit(" ", 1)[0] or cut[:chars]
    return f"“{cut}{'…' if cut != plain else ''}”"


def line_of(row: Dict[str, Any]) -> str:
    return f"{when_sent(row.get('sent_at'))}, {opening_words(row.get('text'))}"


# ---------------------------------------------------------------------------------------------
# Which chat, and which of its own messages there
# ---------------------------------------------------------------------------------------------

def resolve_chat(manager: Any, req: Any, chat: Any) -> Tuple[str, str, str]:
    """(the chat's numeric Telegram id, its name for the owner, "" or a plain error). A group is found the way
    send_message finds one (store.find_group_chat_by_name); "here" is the chat the request came from."""
    chat = " ".join(str(chat or "").split())
    if not chat:
        return "", "", "name the chat: a group's title, or \"here\""
    store = getattr(manager, "store", None)
    if store is None:
        return "", "", "the assistant's record of what it sent is not available here"
    if _is_here(chat):
        from .ledgerfiles import _request_chat
        num = str(_request_chat(manager, req) or "")
        if not re.fullmatch(r"-?\d+", num):
            return "", "", "this request did not come from a Telegram chat; name the group instead"
        try:
            title = store.group_title(f"tg:{num}")
        except Exception:  # noqa: BLE001
            title = ""
        return num, title or "this chat", ""
    try:
        group = store.find_group_chat_by_name(chat)
    except Exception:  # noqa: BLE001
        group = None
    if group is None:
        try:
            titles = [g["title"] for g in store.known_group_chats() if g.get("channel") == "telegram"][:12]
        except Exception:  # noqa: BLE001
            titles = []
        known = (" Telegram groups it knows: " + "; ".join(titles) + ".") if titles else ""
        return "", "", f'no group called "{chat}" is on record.{known}'
    if str(group.get("channel") or "") != "telegram":
        return "", "", f'the "{group["title"]}" group is not on Telegram'
    num = str(group.get("chat_id") or "")
    num = num[3:] if num.startswith("tg:") else num
    if not re.fullmatch(r"-?\d+", num):
        return "", "", f'the "{group["title"]}" group has no Telegram chat on record'
    return num, str(group["title"]), ""


def _anchor(req: Any) -> float:
    """Count from the messages sent before the request arrived: the same ones when held and when carried out."""
    try:
        at = float(getattr(req, "created_at", 0) or 0)
    except (TypeError, ValueError):
        at = 0.0
    return at if at > 0 else time.time()


def own_messages(manager: Any, req: Any, num: str) -> List[Dict[str, Any]]:
    store = getattr(manager, "store", None)
    if store is None or not hasattr(store, "own_telegram_sent"):
        return []
    return list(store.own_telegram_sent(num, before=_anchor(req), limit=MAX_LIST))


def pick(rows: List[Dict[str, Any]], args: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], str]:
    """The rows a call names, newest first, or ([], a plain error)."""
    args = args or {}
    numbers = args.get("numbers")
    last = args.get("last")
    if numbers and last:
        return [], "give last or numbers, not both"
    if numbers:
        if not isinstance(numbers, list) or not all(isinstance(n, int) and n >= 1 for n in numbers):
            return [], "numbers are the numbers in this tool's own listing (1 is the newest)"
        wrong = [n for n in numbers if n > len(rows)]
        if wrong:
            return [], (f"the listing has {len(rows)} message{'s' if len(rows) != 1 else ''}; "
                        f"there is no number {wrong[0]}")
        return [rows[n - 1] for n in dict.fromkeys(numbers)], ""
    try:
        n = int(last or 0)
    except (TypeError, ValueError):
        n = 0
    if n < 1:
        return [], "say how many (last) or which ones (numbers); call with list true to see them"
    return rows[:min(n, MAX_LAST)], ""


def describe_call(manager: Any, req: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    """What a held call will delete, for its card: the chat's name and each message by when and its opening words.
    Never an id."""
    num, title, error = resolve_chat(manager, req, (args or {}).get("chat"))
    where = title or _where(args)
    rows, problem = ([], error) if error else pick(own_messages(manager, req, num), args)
    if rows:
        what = f"{len(rows)} of my messages" if len(rows) != 1 else "1 of my messages"
    else:
        what = _what(args).replace("its", "my")
    return {"where": where, "what": what, "lines": [line_of(r) for r in rows], "problem": problem}


# ---------------------------------------------------------------------------------------------
# Deleting: the bot's own client and its error handling (inkbox_claude/telegram.py)
# ---------------------------------------------------------------------------------------------

async def _delete_call(chat_id: str, message_id: int) -> Dict[str, Any]:
    """deleteMessage through the bot's own client (shadow mode and the send guard included). Raises as _call does:
    the error names the method, the status and Telegram's own description, never the token."""
    from .. import telegram
    return await telegram._call("deleteMessage", {"chat_id": chat_id, "message_id": int(message_id)})


def _reason(exc: BaseException) -> str:
    text = str(exc or "")
    m = re.search(r"failed \(\d+\):\s*(.*)$", text, re.S)
    said = " ".join((m.group(1) if m else text).split())
    said = re.sub(r"^Bad Request:\s*", "", said)
    return said[:160] or type(exc).__name__


def _parts(text: Any) -> int:
    try:
        from .. import telegram
        return len(telegram.chunks(str(text or ""))) or 1
    except Exception:  # noqa: BLE001
        return 1


async def delete_one(row: Dict[str, Any], *, now: float) -> Tuple[str, str]:
    """(outcome, Telegram's reason or ""): deleted, too_old, gone or refused."""
    m = re.fullmatch(r"tg:(-?\d+):(\d+)", str(row.get("provider_message_id") or ""))
    if not m:
        return "refused", "no Telegram message is on record for it"
    if now - float(row.get("sent_at") or 0) >= LIMIT_S:
        return "too_old", ""
    try:
        await _delete_call(m.group(1), int(m.group(2)))
    except Exception as exc:  # noqa: BLE001
        reason = _reason(exc)
        low = reason.lower()
        if "not found" in low:
            return "gone", ""
        if "can't be deleted" in low and now - float(row.get("sent_at") or 0) >= LIMIT_S - 300:
            return "too_old", ""
        return "refused", reason
    return "deleted", ""


_HEADS = {"deleted": "Deleted", "gone": "Already gone", "too_old": "Too old to delete (Telegram allows 48 hours)",
          "refused": "Refused by Telegram"}


async def run(args: Dict[str, Any], *, manager: Any, request: Any, allowed: bool) -> str:
    """List or delete. `allowed`: the owner's own request or his yes on its card; a listing needs neither."""
    args = args or {}
    num, title, error = resolve_chat(manager, request, args.get("chat"))
    if error:
        return f"ERROR: {error}. Nothing was deleted."
    rows = own_messages(manager, request, num)
    where = f"{title} on Telegram"
    if is_listing(args):
        if not rows:
            return f"{where}: no messages of its own there that it can still see in its record."
        lines = [f"{where}: its own messages, newest first (pass numbers to delete some):"]
        lines += [f"{i}. {line_of(r)}" for i, r in enumerate(rows, 1)]
        return "\n".join(lines)
    if not allowed:
        return REFUSAL
    chosen, problem = pick(rows, args)
    if problem:
        return f"ERROR: {problem}. Nothing was deleted."
    if not chosen:
        return f"ERROR: {where}: no messages of its own there are on its record. Nothing was deleted."
    from .. import telegram
    if not telegram.enabled():
        return "ERROR: the assistant's Telegram bot is not set up here. Nothing was deleted."
    now = time.time()
    results: List[Tuple[Dict[str, Any], str, str]] = []
    for row in chosen:
        outcome, reason = await delete_one(row, now=now)
        if outcome in ("deleted", "gone"):
            try:
                manager.store.mark_outbox_deleted(int(row["id"]), at=now)
            except Exception:  # noqa: BLE001 - the message is gone either way; the record catches up next time
                logger.warning("[tgdelete] could not mark a deleted message on its outbox row", exc_info=True)
        results.append((row, outcome, reason))
    done = sum(1 for _r, o, _x in results if o == "deleted")
    logger.info("[tgdelete] %s of %s own Telegram messages deleted", done, len(results))
    lines = [f"{where}: {done} of {len(results)} deleted."]
    for row, outcome, reason in results:
        head = _HEADS[outcome] + (f" ({reason})" if outcome == "refused" and reason else "")
        tail = ""
        if outcome == "deleted" and _parts(row.get("text")) > 1:
            tail = " (it went out in several parts; only the one on record was deleted)"
        lines.append(f"- {head}: {line_of(row)}{tail}")
    return "\n".join(lines)


__all__ = ["TOOL", "DESCRIPTION", "SCHEMA", "PURPOSE", "REFUSAL", "decide", "confirmed_in", "run", "describe_call",
           "resolve_chat", "pick", "opening_words", "when_sent", "hold_reason", "owner_direct"]
