"""An action button dies with the action it offered.

Every inline button the gate sends on Telegram is either an ACTION (an offer, a failure follow-up, a
"which one" choice, the usage-limit notice, a Stop control, Try again on a code change that did not reach
a PR, a setting card, a permission prompt: ``offer:``, ``follow:``, ``which:``, ``whichs:``, ``limit:``, ``control:``, ``code:``,
``set:``, ``perm:``) or not (More /
Less, a link, an ask card's own buttons, which gate/askcard.py settles itself). When an action is taken,
by tapping its button or any other way, the message must stop offering it, in two places at once:

* on Telegram, where the message is edited to keep its words and its non-action buttons;
* in the outbox row's ``meta_json["telegram_buttons"]``, the stored copy that More / Less
  (gate/replystyle.py) and every later tap read. A copy left behind brought dead buttons back the next
  time someone toggled More (the owner's rule, 2026-12-12: a button that no longer applies is not
  shown).

``settle`` does that for one message; ``settle_matching`` finds the messages that still carry a button for
one request (the typed equivalent of a tap) and settles each. A Telegram edit that fails is logged at
WARNING and never stops the action that triggered it. The More / Less button is not an action button: it
stays for as long as the message has something folded.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import weakref
from typing import Any, Callable, Dict, List, Optional

from . import replystyle

logger = logging.getLogger(__name__)

ACTION = re.compile(r"^(?:offer|follow|which|whichs|limit|control|code|set|perm):")
_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()
_tasks: set = set()


def is_action(button: Any) -> bool:
    return isinstance(button, dict) and bool(ACTION.match(str(button.get("callback_data") or "")))


def lock(chat_id: Any, message_id: Any) -> asyncio.Lock:
    """One lock per Telegram message: a More tap and a settle never edit it from different readings of its row."""
    key = f"{chat_id}:{message_id}"
    held = _locks.get(key)
    if held is None:
        held = _locks[key] = asyncio.Lock()
    return held


def meta_of(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        meta = json.loads((row or {}).get("meta_json") or "{}")
    except (ValueError, TypeError):
        return {}
    return meta if isinstance(meta, dict) else {}


def ids_of(row: Optional[Dict[str, Any]]) -> tuple:
    m = re.match(r"^tg:(-?\d+):(\d+)$", str((row or {}).get("provider_message_id") or ""))
    return (m.group(1), m.group(2)) if m else ("", "")


def strip(rows: Any, drop: Callable[[Dict[str, Any]], bool]) -> list:
    """The button rows without the buttons `drop` names; a row left empty goes too."""
    out = []
    for row in rows or []:
        kept = [b for b in row if not drop(b)]
        if kept:
            out.append(kept)
    return out


def _fresh(manager: Any, row: Dict[str, Any]) -> tuple:
    """(the stored meta, the stored text) of a message, read now: the copy a tap handler read at its start may
    be older than another handler's change."""
    stored: Dict[str, Any] = {}
    try:
        if row.get("id"):
            stored = manager.store.get_outbox(int(row["id"])) or {}
    except Exception as exc:  # noqa: BLE001
        logger.debug("[buttons] no fresh row: %s", exc)
    source = stored if stored.get("meta_json") else row
    text = str(stored.get("text") or row.get("text") or "")
    return meta_of(source), text


def _persist(manager: Any, row: Dict[str, Any], meta: Dict[str, Any], text: Optional[str] = None) -> None:
    if not row.get("id"):
        return
    try:
        manager.store.set_outbox_meta(int(row["id"]), meta)
        if text is not None:
            manager.store.set_outbox_text(int(row["id"]), text)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[buttons] could not update the stored buttons of a message: %s", type(exc).__name__)


def _apply(manager: Any, row: Dict[str, Any], drop: Callable[[Dict[str, Any]], bool],
           text: Optional[str]) -> tuple:
    """Take the buttons out of the stored copy now (no await inside, so no other handler sees it half done).
    Returns (meta, stored text, whether a button was removed)."""
    meta, stored_text = _fresh(manager, row)
    old = meta.get("telegram_buttons") or []
    changed = any(drop(b) for r in old for b in r)
    if changed or text is not None:
        meta["telegram_buttons"] = strip(old, drop)
        if text is not None:
            # The words were replaced: nothing of the old ones is folded behind More any more. What is too long in
            # the new ones is, as it was when the message went out (gate/ownergate.py).
            for key in ("reply_full", "reply_rest", "reply_open"):
                meta.pop(key, None)
            from . import ownergate
            shown = ownergate.folded(text) if ownergate.folds(str(meta.get("_card_kind") or "")) else text
            if shown != text:
                meta.update(reply_full=text, reply_rest=shown)
                text = shown
        _persist(manager, row, meta, text)
    return meta, (text if text is not None else stored_text), changed


async def _push(manager: Any, chat_id: Any, message_id: Any, meta: Dict[str, Any], stored_text: str,
                fallback: str, html: Optional[bool], shown: Optional[str]) -> None:
    """Edit the Telegram message to what is stored: its words (opened or folded as it stands), its
    non-action buttons, and More / Less when something is folded."""
    from .. import telegram
    opened = bool(meta.get("reply_open")) and bool(meta.get("reply_full"))
    if shown is None:
        shown = str((meta.get("reply_full") if opened else meta.get("reply_rest")) or stored_text or fallback)
    if not str(shown or "").strip():
        return          # nothing of the message is known: an empty edit would only be refused
    buttons = replystyle.reply_keyboard(meta, opened)
    try:
        await telegram.edit_message(chat_id, message_id, shown, buttons=buttons,
                                    html=bool(meta.get("_reply_shaped")) if html is None else html)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[buttons] could not take the dead buttons off a message: %s", type(exc).__name__)


async def settle(manager: Any, row: Optional[Dict[str, Any]], *, chat_id: Any = None, message_id: Any = None,
                 drop: Optional[Callable[[Dict[str, Any]], bool]] = None, text: Optional[str] = None,
                 fallback: str = "", html: Optional[bool] = None, force: bool = False) -> bool:
    """Take a message's action buttons (or the ones `drop` names) off, on Telegram and in its stored copy.
    The message keeps its words and every other button. `text` replaces the words (the usage-limit notice
    says what happened). Without `force` nothing is edited when the stored copy had nothing to remove; a tap on
    a button that is already dead passes `force` so the message on screen is made to match. Never raises."""
    row = dict(row or {})
    try:
        if not (chat_id and message_id):
            chat_id, message_id = ids_of(row)
        drop = drop or is_action
        async with lock(chat_id, message_id):
            meta, stored_text, changed = _apply(manager, row, drop, text)
            if not (changed or force or text is not None) or not message_id:
                return changed
            await _push(manager, chat_id, message_id, meta, stored_text, fallback, html,
                        stored_text if text is not None else None)
        return changed
    except Exception as exc:  # noqa: BLE001
        logger.warning("[buttons] could not settle a message's buttons: %s", type(exc).__name__)
        return False


def rows_matching(manager: Any, needle: str, match: Callable[[Dict[str, Any], Dict[str, Any]], bool],
                  limit: int = 20) -> List[Dict[str, Any]]:
    """Delivered Telegram messages that still carry a button `match(meta, button)` names."""
    find = getattr(getattr(manager, "store", None), "telegram_rows_like", None)
    if not callable(find):
        return []
    try:
        rows = find(needle, limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[buttons] could not look up messages with buttons: %s", type(exc).__name__)
        return []
    return [r for r in rows if any(match(meta_of(r), b) for row in meta_of(r).get("telegram_buttons") or []
                                   for b in row)]


async def settle_matching(manager: Any, needle: str, match: Callable[[Dict[str, Any], Dict[str, Any]], bool],
                          *, whole_message: bool = False, **kw: Any) -> int:
    """Settle every message with a button `match` names: only those buttons come off, or with `whole_message`
    every action button of the message (the question was answered; nothing on it can still be used)."""
    n = 0
    for row in rows_matching(manager, needle, match):
        meta = meta_of(row)
        drop = is_action if whole_message else (lambda b, m=meta: match(m, b))
        n += bool(await settle(manager, row, drop=drop, **kw))
    return n


def _data(prefix: str) -> Callable[[Dict[str, Any], Dict[str, Any]], bool]:
    return lambda meta, b: str(b.get("callback_data") or "").startswith(prefix)


async def settle_follow(manager: Any, rid: int, **kw: Any) -> int:
    """The failure message(s) of one request: its Try again / Send what you have / Let it ... buttons."""
    return await settle_matching(manager, f'"callback_data": "follow:{int(rid)}:', _data(f"follow:{int(rid)}:"), **kw)


async def settle_controls(manager: Any, rid: int, **kw: Any) -> int:
    """The Stop / Keep running controls of one request, on whatever card carries them."""
    return await settle_matching(manager, f'"callback_data": "control:{int(rid)}:', _data(f"control:{int(rid)}:"), **kw)


async def settle_offers(manager: Any, rid: int, **kw: Any) -> int:
    """The offer buttons of replies made for one request (its follow-on actions)."""
    def match(meta: Dict[str, Any], b: Dict[str, Any]) -> bool:
        return (str(b.get("callback_data") or "").startswith("offer:")
                and str(meta.get("action_request_id") or meta.get("_request_id") or "") == str(int(rid)))
    return await settle_matching(manager, f'"action_request_id": {int(rid)}', match, whole_message=True, **kw)


async def settle_which(manager: Any, ids: List[int], schedules: Optional[List[int]] = None) -> int:
    """The "Yes to which?" message: once it is answered, none of its buttons can still be used."""
    done: set = set()
    n = 0
    for kind, numbers in (("which", ids or []), ("whichs", schedules or [])):
        for number in numbers:
            prefix = f"{kind}:{int(number)}:"
            for row in rows_matching(manager, f'"callback_data": "{prefix}', _data(prefix)):
                if row["id"] in done:
                    continue
                done.add(row["id"])
                n += bool(await settle(manager, row, drop=is_action))
    return n


async def settle_schedule(manager: Any, schedule_id: int, headline: Optional[str] = None) -> int:
    """A schedule's question (schedules.ScheduleService._ask): once answered or replaced, its buttons go. With
    `headline`, its first line becomes what happened ("Set up. First run ...") and its facts stay. Only the question
    itself (its row is stamped with the schedule), never a "which one?" message that also names it."""
    prefix = f"whichs:{int(schedule_id)}:"

    def its_question(meta: Dict[str, Any], b: Dict[str, Any]) -> bool:
        return (str(b.get("callback_data") or "").startswith(prefix)
                and int(meta.get("ask_schedule_id") or 0) == int(schedule_id))
    n = 0
    for row in rows_matching(manager, f'"callback_data": "{prefix}', its_question):
        text = None
        if headline:
            _, stored = _fresh(manager, row)
            words = str(stored or row.get("text") or "")
            rest = words.split("\n\n", 1)[1] if "\n\n" in words else ""
            text = f"{headline}\n\n{rest}" if rest.strip() else headline
        n += bool(await settle(manager, row, drop=is_action, text=text, force=bool(text)))
    return n


async def settle_limit_notices(manager: Any, text: Optional[str] = None) -> int:
    """The usage-limit notices: Run now / Drop mean nothing once the held requests have run or been dropped,
    and only the newest notice should offer them."""
    # Only the notice's own buttons: the held-requests card (limit:one:...) is settled per request.
    notice = lambda meta, b: str(b.get("callback_data") or "") in ("limit:run", "limit:drop")  # noqa: E731
    n = 0
    for row in rows_matching(manager, '"callback_data": "limit:', notice):
        n += bool(await settle(manager, row, drop=lambda b: True, text=text))
    return n


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", str(text or "").lower()).strip()


async def typed_offer(manager: Any, text: str) -> int:
    """He typed what an offered choice says (a reply option, or the action itself): the same thing as tapping it,
    so that reply stops offering it. Anything else typed leaves the offers as they are."""
    typed = _norm(text)
    if not typed or len(typed) > 200:
        return 0
    n = 0
    for row in rows_matching(manager, '"callback_data": "offer:', _data("offer:"), limit=6):
        meta = meta_of(row)
        said = [meta.get("reply_action")] + list(meta.get("reply_options") or [])
        if any(s and _norm(s) == typed for s in said):
            n += bool(await settle(manager, row, drop=is_action))
    return n
