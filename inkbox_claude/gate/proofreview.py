"""Approve or Disapprove on a proof, and Approve ticks the box the proof is for.

Every photo or clip proof sent through the local route carries the two buttons (2026-12-14), a tick
target or not. With no target Approve only marks the proof approved (the buttons become "Approved") and
Disapprove behaves as below; everything about a tick target is as follows.

Some work is tracked as a checklist in another bot (gate/tickbox.py): a deliverable's message with one
button per open box, and ticking a box is something the people following that checklist see. A proof
sent to the owner through the local route (gate/localproof.py) may name the box it proves: the start of
the deliverable's title and the start of the box's text, the same two things the owner's own shell tool
takes. The photo (or clip) then goes with two buttons under it, Approve and Disapprove.

* Approve (his tap only): the box is ticked as his own Telegram account (gate/tickbox.py, run in the
  owner-account reader's virtualenv, one at a time with every other use of that session). The tap is
  answered "Ticked: <box>" or with the reason it could not be, and the buttons on the photo become the
  outcome: "Ticked: <box>", or what went wrong with Try again and Disapprove. Zero or several matching
  boxes tick nothing. Approve on an item already ticked does nothing and says so.
* Disapprove (his tap only): nothing is ticked, the buttons become "Disapproved", and one short question
  goes to him as a reply to the photo: what should change. His answer is kept with the item: a reply on
  the photo or on the question always is; his next message otherwise only when the question is the last
  thing said in the chat and it answers it (the same answer judgment a run's question uses). An
  unrelated message is handled as a new message and the question stays open.
* Anyone else's tap is refused and changes nothing (Telegram's own record of who tapped).

Storage. Telegram callback data holds 64 bytes, so a button carries only `tick:<id>:<action>`; the item
(deliverable, box, checklist bot, the photo's message, its state, the outcome and his comments) is kept
in the gateway's database (the settings table, PROOF_TICK:<id>), never pruned, and readable beside the
proof with `localproof.py --reviews`. The outcome and comments are also written into the photo's own
Outbox row (meta `proof_review`).

These buttons are not stalebuttons.ACTION buttons: this module settles them itself, on the photo (an
edit of its buttons only; its caption is never touched) and in the stored copy.

The checklist bot comes from the request (`tick.bot`) or the instance's private setup
(private/prooftick.yaml, key `bot`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .. import instance

logger = logging.getLogger(__name__)

PREFIX = "tick:"
STATE_KEY = "PROOF_TICK:"
_DATA_RE = re.compile(r"^tick:([0-9a-f]{8}):([ads])$")
TEXT_MAX = 200
ANSWER_WINDOW_S = 24 * 3600        # how long a Disapprove question waits for his words
TAP_WAIT_S = 10.0                  # how long a tap waits for the tick before it is answered
TICK_TIMEOUT_S = 60.0

# The tick itself. Tests replace it; the default runs gate/tickbox.py through the reader's transport.
Runner = Callable[[Dict[str, Any]], Any]
_runner: Optional[Runner] = None
_locks: Dict[str, asyncio.Lock] = {}
_tasks: set = set()

REASONS = {
    "no_deliverable": ("no such checklist", "no checklist starts with “{d}”"),
    "no_box": ("no such box", "no open box starts with “{b}”"),
    "several_boxes": ("several boxes match", "more than one box starts with “{b}”"),
    "unconfirmed": ("not confirmed", "the tap went in but the checklist does not show it ticked yet"),
    "error": ("could not reach it", "the Telegram account could not be reached"),
}


class Refused(ValueError):
    """A tick target that cannot go with this proof (the reason is safe to show the caller)."""


def set_runner(fn: Optional[Runner]) -> None:
    global _runner
    _runner = fn


async def _run_tick(args: Dict[str, Any]) -> Dict[str, Any]:
    if _runner is not None:
        out = _runner(args)
        return await out if asyncio.iscoroutine(out) else out
    from . import tgread
    transport = tgread._get_transport()
    if not hasattr(transport, "_run"):
        return {"result": "error", "detail": "the owner-account reader is not set up"}
    script = ("import runpy, sys; sys.argv = ['tickbox', sys.argv[1]]; "
              f"runpy.run_path({str(Path(__file__).with_name('tickbox.py'))!r}, run_name='__main__')")
    try:
        return await transport._run(script, args, timeout=TICK_TIMEOUT_S)
    except tgread.ReaderError as exc:
        return {"result": "error", "detail": str(exc)[:200]}


# --- the item -------------------------------------------------------------------------------------

def _load(store: Any, token: str) -> Optional[Dict[str, Any]]:
    try:
        raw = store.settings().get(STATE_KEY + token)
        item = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        return None
    return item if isinstance(item, dict) else None


def _save(store: Any, token: str, item: Dict[str, Any]) -> None:
    store.set_setting(STATE_KEY + token, json.dumps(item, default=str))


def items(store: Any) -> List[Dict[str, Any]]:
    """Every proof that carries the buttons, newest first, each with its id."""
    out = []
    for name, raw in store.settings().items():
        if not name.startswith(STATE_KEY):
            continue
        try:
            item = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(item, dict):
            out.append(dict(item, id=name[len(STATE_KEY):]))
    return sorted(out, key=lambda i: float(i.get("at") or 0), reverse=True)


def target_of(payload: Any) -> Optional[Dict[str, str]]:
    """The tick target a proof request carries, checked, or None when it carries none."""
    raw = payload.get("tick") if isinstance(payload, dict) else None
    if raw in (None, "", {}):
        return None
    if not isinstance(raw, dict):
        raise Refused("tick must be an object with a deliverable and a box")
    deliverable = " ".join(str(raw.get("deliverable") or "").split())
    box = " ".join(str(raw.get("box") or "").split())
    if not deliverable or not box:
        raise Refused("tick needs both the deliverable's title start and the box's text start")
    if len(deliverable) > TEXT_MAX or len(box) > TEXT_MAX:
        raise Refused(f"the deliverable and the box are at most {TEXT_MAX} characters each")
    bot = str(raw.get("bot") or "").strip().lstrip("@") or str(instance.private("prooftick", "bot", "") or "").strip().lstrip("@")
    if not bot:
        raise Refused("no checklist bot is set up for ticking")
    if not re.fullmatch(r"[A-Za-z0-9_]{3,64}", bot):
        raise Refused("the checklist bot must be a Telegram username")
    return {"deliverable": deliverable, "box": box, "bot": bot}


def new_item(store: Any, target: Dict[str, str], *, caption: str, about: str, kind: str, chat: str) -> str:
    token = secrets.token_hex(4)
    while _load(store, token) is not None:
        token = secrets.token_hex(4)
    _save(store, token, {**target, "caption": caption, "about": about, "kind": kind, "chat": str(chat),
                         "message_id": "", "outbox_id": None, "status": "sending", "at": time.time(),
                         "comments": [], "history": []})
    return token


def sent(store: Any, token: str, message_id: str, outbox_id: Any) -> None:
    """The photo went out: the item now waits for his tap."""
    item = _load(store, token)
    if item is None:
        return
    item.update(message_id=str(message_id or ""), outbox_id=outbox_id, status="open")
    _save(store, token, item)
    _to_outbox(store, item)


def failed_to_send(store: Any, token: str) -> None:
    item = _load(store, token)
    if item is not None:
        _save(store, token, dict(item, status="unsent"))


# --- the buttons ----------------------------------------------------------------------------------

def _b(label: str, token: str, action: str) -> Dict[str, str]:
    return {"text": label, "callback_data": f"{PREFIX}{token}:{action}"}


def _short(text: str, limit: int = 40) -> str:
    """A label that fits a button: whole words, never a cut mark."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    words, out = text.split(), ""
    for w in words:
        if len(out) + len(w) + 1 > limit:
            break
        out = f"{out} {w}".strip()
    return out or text[:limit]


def buttons(token: str, item: Dict[str, Any]) -> list:
    status = item.get("status")
    if status == "ticked":
        return [[_b(f"Ticked: {_short(item.get('box'))}", token, "s")]]
    if status == "approved":
        return [[_b("Approved", token, "s")]]
    if status == "ticking":
        return [[_b("Ticking", token, "s")]]
    if status == "disapproved":
        return [[_b("Disapproved", token, "s")]]
    if status == "failed":
        short = REASONS.get(str(item.get("result") or ""), REASONS["error"])[0]
        return [[_b(f"Not ticked: {short}", token, "s")],
                [_b("Try again", token, "a"), _b("Disapprove", token, "d")]]
    return [[_b("Approve", token, "a"), _b("Disapprove", token, "d")]]


def reason(item: Dict[str, Any]) -> str:
    long = REASONS.get(str(item.get("result") or ""), REASONS["error"])[1]
    return "Not ticked: " + long.format(d=item.get("deliverable") or "", b=item.get("box") or "") + "."


def has_target(item: Dict[str, Any]) -> bool:
    """Whether the proof names a checklist box (otherwise Approve only marks it approved)."""
    return bool(item.get("deliverable") and item.get("box"))


def _what(item: Dict[str, Any]) -> str:
    return str(item.get("box") or "") if has_target(item) else "this"


def question_for(item: Dict[str, Any]) -> str:
    if has_target(item):
        return f"What should change in {item.get('box')} before it is ticked?"
    return "What should change in this?"


def status_line(item: Dict[str, Any]) -> str:
    status = item.get("status")
    if status == "approved":
        return "Approved."
    if status == "ticked":
        return f"Already ticked: {item.get('box')}."
    if status == "ticking":
        return f"Ticking {item.get('box')}."
    if status == "disapproved":
        return "Disapproved. Nothing was ticked."
    if status == "failed":
        return reason(item)
    return "Waiting for Approve or Disapprove."


def _to_outbox(store: Any, item: Dict[str, Any], keyboard: Optional[list] = None) -> None:
    """The photo's stored copy: its buttons as shown, and the review beside the proof."""
    rid = item.get("outbox_id")
    if not rid or not hasattr(store, "get_outbox"):
        return
    try:
        row = store.get_outbox(int(rid))
        if not row:
            return
        meta = json.loads(row.get("meta_json") or "{}")
        if keyboard is not None:
            meta["telegram_buttons"] = keyboard
        meta["proof_review"] = {"deliverable": item.get("deliverable"), "box": item.get("box"),
                                "status": item.get("status"), "result": item.get("result") or "",
                                "comments": [c.get("text") for c in item.get("comments") or []]}
        store.set_outbox_meta(int(rid), meta)
    except Exception as exc:  # noqa: BLE001 -- the review itself is kept in its own row
        logger.warning("[proofreview] stored copy not updated: %s", type(exc).__name__)


async def _show(manager: Any, token: str, item: Dict[str, Any]) -> None:
    """The photo's buttons become the item's state (on Telegram and in the stored copy)."""
    from .. import telegram
    keyboard = buttons(token, item)
    _to_outbox(manager.store, item, keyboard)
    try:
        await telegram.edit_buttons(item.get("chat"), item.get("message_id"), keyboard)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[proofreview] could not change the buttons on a proof: %s", type(exc).__name__)


def _record(item: Dict[str, Any], what: str, **extra: Any) -> None:
    item.setdefault("history", []).append({"at": time.time(), "what": what, **extra})


# --- a tap ----------------------------------------------------------------------------------------

def _lock(token: str) -> asyncio.Lock:
    held = _locks.get(token)
    if held is None:
        held = _locks[token] = asyncio.Lock()
    return held


async def _approve(manager: Any, token: str) -> Dict[str, Any]:
    """Tick the box once (or find that it cannot be), then show the outcome. Returns the item as it ends."""
    store = manager.store
    async with _lock(token):
        item = _load(store, token) or {}
        if item.get("status") in ("ticked", "disapproved", "approved"):
            return item
        if not has_target(item):
            item.update(status="approved", approved_at=time.time())
            _record(item, "approve")
            _save(store, token, item)
            logger.info("[proofreview] approve on a proof with no tick target")
            await _show(manager, token, item)
            return item
        item["status"] = "ticking"
        _save(store, token, item)
        await _show(manager, token, item)
        try:
            out = await _run_tick({"bot": item.get("bot"), "deliverable": item.get("deliverable"),
                                   "box": item.get("box"), "mode": "tap"})
        except Exception as exc:  # noqa: BLE001 -- shown as a failure with Try again, never lost
            logger.warning("[proofreview] tick failed: %s", type(exc).__name__)
            out = {"result": "error", "detail": type(exc).__name__}
        out = out if isinstance(out, dict) else {"result": "error"}
        result = str(out.get("result") or "error")
        item = _load(store, token) or item
        if result == "no_box" and item.get("result") == "unconfirmed":
            # The earlier tap went in and the box has since left the open boxes: it is ticked.
            result = "ticked"
            out = dict(out, detail="the box left the open boxes after the earlier tap")
        if result in ("ticked", "already_ticked"):
            item.update(status="ticked", result=result, ticked_at=time.time(), tapped=str(out.get("box") or ""))
        else:
            item.update(status="failed", result=result if result in REASONS else "error")
        _record(item, "approve", result=result, detail=str(out.get("detail") or "")[:200],
                boxes=[str(b) for b in (out.get("boxes") or [])][:20])
        _save(store, token, item)
        logger.info("[proofreview] approve on a proof: %s", result)
        await _show(manager, token, item)
        return item


def _answer(item: Dict[str, Any]) -> str:
    if item.get("status") == "approved":
        return "Approved"
    if item.get("status") == "ticked":
        return f"Ticked: {item.get('box')}"
    if item.get("status") == "failed":
        return reason(item)
    return status_line(item)


async def _disapprove(manager: Any, token: str, item: Dict[str, Any]) -> None:
    store = manager.store
    item.update(status="disapproved", disapproved_at=time.time())
    _record(item, "disapprove")
    _save(store, token, item)
    await _show(manager, token, item)
    question = question_for(item)
    from . import localproof
    from .manager import OWNER_THREAD
    try:
        target, mode, meta = localproof._owner_chat(manager)
    except Exception:  # noqa: BLE001
        return
    meta.update({"_prepared_exact": True, "telegram_reply_to": item.get("message_id"),
                 "proof_tick_question": token})
    try:
        result = await manager.send(target, question, mode, meta, chat_id=OWNER_THREAD, kind="reply",
                                    hold_exempt=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[proofreview] the question after Disapprove did not go: %s", type(exc).__name__)
        return
    mid = str((result or {}).get("id") or "") if isinstance(result, dict) else ""
    item = _load(store, token) or item
    item.update(question_message_id=mid.rsplit(":", 1)[-1] if mid else "", question_at=time.time())
    _save(store, token, item)


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """A tap on Approve, Disapprove, Try again or the outcome. Only the owner, in his own chat, on that photo."""
    from .. import telegram

    async def say(text: str = "") -> None:
        try:
            await telegram.answer_tap(t["id"], text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[proofreview] could not answer a tap: %s", type(exc).__name__)

    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if (not owner or str(t.get("from_id") or "") != owner or t.get("is_bot")
            or t.get("chat_type") != "private" or str(t.get("chat_id") or "") != owner):
        logger.info("[proofreview] a tap from someone other than the owner was refused")
        await say("Only the owner can answer this.")
        return {"result": "refused"}
    m = _DATA_RE.match(str(t.get("data") or ""))
    token, action = m.groups() if m else ("", "")
    item = _load(manager.store, token) if m else None
    if item is None or str(item.get("message_id") or "") != str(t.get("message_id") or ""):
        await say("This is no longer available.")
        return {"result": "unknown"}
    status = item.get("status")
    if status == "ticking" and not _lock(token).locked():
        # A tick that was cut off (a restart while it ran): it may or may not have gone in.
        item.update(status="failed", result="unconfirmed")
        _record(item, "interrupted")
        _save(manager.store, token, item)
        status = "failed"
    if action == "s":
        await say(status_line(item))
        if status != "ticking":
            await _show(manager, token, item)          # the screen matches the item again
        return {"result": "status"}
    if status == "approved":
        await say("Already approved. Nothing changed." if action == "a" else "Already approved; it stays approved.")
        await _show(manager, token, item)
        return {"result": "already"}
    if status == "ticked":
        await say("Already ticked. Nothing changed." if action == "a" else "Already ticked; it stays ticked.")
        await _show(manager, token, item)
        return {"result": "already"}
    if status == "ticking" or _lock(token).locked():
        await say(f"Ticking {item.get('box')}.")
        return {"result": "busy"}
    if status == "disapproved":
        await say("Already disapproved. Nothing was ticked.")
        await _show(manager, token, item)
        return {"result": "already"}
    if action == "d":
        await say("Disapproved. Nothing was ticked.")
        await _disapprove(manager, token, item)
        return {"result": "disapproved"}
    work = asyncio.create_task(_approve(manager, token), name="proof-tick")
    _tasks.add(work)
    work.add_done_callback(_tasks.discard)
    done, _ = await asyncio.wait({work}, timeout=TAP_WAIT_S)
    if not done:
        # The answer cannot wait longer; the buttons show the outcome when the tick is done.
        await say(f"Ticking {item.get('box')}.")
        return {"result": "ticking"}
    end = work.result()
    await say(_answer(end))
    return {"result": end.get("status") if end.get("status") in ("ticked", "approved") else "failed"}


# --- his words after Disapprove -------------------------------------------------------------------

def _waiting(store: Any) -> List[Dict[str, Any]]:
    now = time.time()
    return [i for i in items(store) if i.get("status") == "disapproved"
            and now - float(i.get("disapproved_at") or i.get("at") or 0) <= ANSWER_WINDOW_S]


async def _answers(manager: Any, item: Dict[str, Any], words: str, question: str) -> bool:
    """Whether a message that is not a reply answers the question (the answer judgment, as for a run's
    question): clearly not is a new message; unclear or no judgment, it is taken, as it is the next thing
    he said after the question."""
    from . import taskpick
    picker = getattr(manager, "answer_judge", None)
    if picker is None or not hasattr(picker, "judge_answers"):
        return True
    asked = max(0.0, time.time() - float(item.get("question_at") or item.get("disapproved_at") or time.time()))
    try:
        scores = await asyncio.wait_for(picker.judge_answers(message=words, questions=[{
            "key": "Q1", "question": question, "about": f"{_what(item)} (proof: {item.get('caption') or ''})",
            "options": [], "asked_seconds_ago": asked}]), taskpick.ANSWER_TIMEOUT_S + 2)
        p = float((scores or {}).get("Q1"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[proofreview] answer judgment unavailable (%s); his message is taken as the comment",
                       type(exc).__name__)
        return True
    if p < taskpick.ANSWER_NOT_MAX:
        logger.info("[proofreview] a message is not the answer to a Disapprove question (p=%.2f)", p)
        return False
    return True


async def comment(manager: Any, session: Any, text: str) -> bool:
    """His words after Disapprove, kept with that item. True when this message was taken as one."""
    try:
        if session.in_group() or not session.is_approver() or getattr(session, "mode", "") != "telegram":
            return False
    except Exception:  # noqa: BLE001
        return False
    words = " ".join(str(text or "").split())
    store = manager.store
    waiting = _waiting(store) if words else []
    if not waiting:
        return False
    meta = getattr(session, "reply_meta", None) or {}
    if meta.get("reaction"):
        return False
    replied = str(meta.get("reply_to_message_id") or "").strip()
    chosen: Optional[Dict[str, Any]] = None
    if replied:
        mid = replied.rsplit(":", 1)[-1]
        chosen = next((i for i in waiting if mid and mid in (str(i.get("message_id") or ""),
                                                              str(i.get("question_message_id") or ""))), None)
        if chosen is None:
            return False                      # a reply on some other message is about that message
    else:
        fresh = [i for i in waiting if not i.get("comments") and i.get("question_message_id")]
        if not fresh:
            return False
        try:
            last = store.recent_sent_outbox(f"tg:{session.chat_id.removeprefix('tg:')}", 1)
        except Exception:  # noqa: BLE001
            last = []
        last_meta = json.loads((last[0].get("meta_json") or "{}")) if last else {}
        chosen = next((i for i in fresh if last_meta.get("proof_tick_question") == i["id"]), None)
        if chosen is None:
            return False                      # something else was said since the question
        question = question_for(chosen)
        if not await _answers(manager, chosen, words, question):
            return False
    token = chosen.pop("id")
    item = _load(store, token) or chosen
    item.setdefault("comments", []).append({"at": time.time(), "text": words})
    _record(item, "comment")
    _save(store, token, item)
    _to_outbox(store, item)
    logger.info("[proofreview] his comment on a disapproved proof was kept")
    noted = f"Noted. {item.get('box')} stays unticked." if has_target(item) else "Noted."
    await session.send_to_sender(noted, role="answer",
                                 extra_meta={"_prepared_exact": True})
    return True


# --- reading them back ----------------------------------------------------------------------------

def summary(store: Any, limit: int = 20) -> List[Dict[str, Any]]:
    """What `localproof.py --reviews` prints: each proof with its box (if any), its state and his comments."""
    out = []
    for item in items(store)[:limit]:
        out.append({"id": item["id"], "sent": time.strftime("%Y-%m-%d %H:%M", time.localtime(float(item.get("at") or 0))),
                    "caption": item.get("caption") or "", "deliverable": item.get("deliverable"),
                    "box": item.get("box"), "status": item.get("status"),
                    "outcome": _answer(item) if item.get("status") in ("ticked", "failed", "approved") else status_line(item),
                    "comments": [c.get("text") for c in item.get("comments") or []]})
    return out
