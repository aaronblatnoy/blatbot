"""Every email held for his yes is also in his drafts, when the switch ENABLED_KEY is on.

The owner, 2026-12-12, after a card offered to send a reply and, when he asked for it in his
drafts, no draft existed: emails should always have a draft. He works
from his own mail drafts. Sending still needs his yes; a draft in his own mailbox does not.

The same day, once email cards got a Draft button, the owner wanted Draft to be an option for
emails, and, asked whether held emails should still be saved by themselves, wanted that only
when he taps Draft. So the save at hold time is behind the setting GATE_DRAFT_ON_HOLD, off by
default: with it off, save() touches no mailbox and the card carries no "In your drafts". An ask
that already carries a saved copy from before (status["draft_copy"]) is handled as below whatever
the switch says: Send trashes it, Skip says it is still in his drafts, an edit retires it.

* Saved with the card. When the gateway holds an email send for his yes (ask_confirmation) and
  referent.draft_call can make an exact draft of it on that connection, the email is saved to his
  Drafts exactly as held (referent.draft_call, the connection's make, referent.verify) before the
  card goes out. The request keeps the record as status["draft_copy"]: the draft's id and message
  id, the held call's hash (askcard.held_hash) it was made from, when, and whether it read back as
  matching. The card then carries the short field MARK ("In your drafts"), only while that is true
  of the call the card holds.
* It never blocks or loses the card. No mail connection (manager.mail_drafts, wired by the gateway;
  tests that set none get today's card), a draft tool error, or a draft that cannot be read back or
  does not match: the card goes out exactly as before, the reason is logged, and nothing more is
  said to him. A save still going after TIMEOUT_S is never cancelled (the draft may already be in
  his mailbox): the card goes out unmarked on time, the same save finishes in the background and is
  recorded exactly as if it had been in time, and the card he already has is laid out again in place
  with the mark (askcard.rerender; no new message). Anything that needs the record meanwhile ("put
  this in my drafts", his yes) waits for that save first (wait_pending).
* Once per held call. The record (with the hash) is written before the mailbox is touched, so a
  reminder, a re-layout, a restart or a second surface that sends the card again never makes a
  second draft of the same call.
* Afterwards. His yes (a tap, his words, a standing allow) performs the held send exactly as
  before; then the saved draft is moved to Trash with the same server's label tool, so no unsent
  copy stays in the thread (after_send, after_run). A label call that fails is logged and changes
  nothing about the send. Skip leaves it in his drafts and the card says so (SKIPPED). An edit's
  revised call gets its own draft and the earlier one goes to Trash (retire), so a card has one
  draft at a time. Expiry leaves it. "Put this in my drafts" on a card whose email is already
  saved settles the card with that draft (referent.make_draft), never a second one.
* Not for a held call no draft can hold exactly (draft_call gives a reason), not for anything but
  an email, not for a held call that already is a draft tool (that one is made at once for his own
  task: manager._hold_mail), and only on his own connections (the connection's owns()).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Dict

from . import ownertext

logger = logging.getLogger(__name__)

KEY = "draft_copy"
ENABLED_KEY = "GATE_DRAFT_ON_HOLD"      # gate/settings.py; off by default
TIMEOUT_S = 20.0
MARK = "In your drafts"
SKIPPED = "Skipped. Still in your drafts."
LABEL_TOOL = "modify_gmail_message_labels"
RELAYOUT_TRIES = 5          # a late save marks the card in place once the card is delivered
RELAYOUT_WAIT_S = 2.0


def enabled() -> bool:
    """Whether a held email is saved to his drafts by itself when it is held (GATE_DRAFT_ON_HOLD)."""
    from . import settings
    try:
        return bool(settings.get(ENABLED_KEY))
    except Exception:
        return False


def connection(manager: Any) -> Any:
    """The mail connection drafts are saved with at hold time, or None (then nothing is saved)."""
    return getattr(manager, "mail_drafts", None)


def _confirm(status: Any) -> Dict[str, Any]:
    c = (status or {}).get("confirm") or {}
    return c if c.get("tool") else {}


def _hash(c: Dict[str, Any]) -> str:
    from .askcard import held_hash
    return held_hash(c["tool"], c.get("args"))


def saved(req: Any) -> Dict[str, Any]:
    """The draft saved of exactly the call this ask holds now, read back as matching; {} otherwise."""
    status = getattr(req, "status", None) or {}
    rec = status.get(KEY) or {}
    c = _confirm(status)
    if not c or not isinstance(rec, dict) or not rec.get("verified") or not rec.get("message_id") \
            or rec.get("trashed_at"):
        return {}
    return rec if rec.get("hash") == _hash(c) else {}


def skip_line(req: Any) -> str:
    """The Skip outcome for a card whose email is in his drafts, or "" (the usual line then)."""
    return SKIPPED if saved(req) else ""


def why_not(req: Any, c: Dict[str, Any]) -> str:
    """Why no exact draft of this held call is saved ("" when one can be)."""
    from . import askcard, referent
    tool = str(c.get("tool") or "")
    if askcard.mail_draft(tool):
        return "the held call is itself a draft"
    d = askcard.describe(req, tool, c.get("args") or {})
    if not d or d.get("kind") != "email":
        return "not an email"
    return referent.draft_call(tool, c.get("args") or {})[2]


def _lock(manager: Any, rid: int) -> asyncio.Lock:
    locks = getattr(manager, "_draft_copy_locks", None)
    if locks is None:
        locks = manager._draft_copy_locks = {}
    return locks.setdefault(int(rid), asyncio.Lock())


def _remember(req: Any, status: Dict[str, Any], rec: Any) -> None:
    """The record on the status the card is about to be built from, and on the request in hand."""
    for st in (status, getattr(req, "status", None)):
        if isinstance(st, dict):
            if rec is None:
                st.pop(KEY, None)
            else:
                st[KEY] = rec


async def _make(conn: Any, draft_tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    from . import referent
    ok, said = await conn.make(draft_tool, args)
    m = re.search(r"Draft ID:\s*([\w-]+)", said or "")
    if not ok or not m:
        return {"verified": False, "why": "the draft tool said: " + ownertext.one_line(said, 160)}
    check = await referent.verify(conn, draft_tool, args)
    out = {"draft_id": m.group(1), "message_id": check.get("message_id") or "",
           "verified": bool(check.get("ok")), "checked": bool(check.get("checked"))}
    if not check.get("checked"):
        out["why"] = "it could not be read back"
    elif not check.get("ok"):
        out["why"] = "it does not match the held call: " + "; ".join(check.get("diffs") or [])
    return out


async def save(manager: Any, req: Any, status: Dict[str, Any]) -> Dict[str, Any]:
    """Save the email this ask holds to his drafts, once per held call, before its card goes out.
    Returns the record ({} when nothing was tried). Never raises. With the switch off (enabled(),
    the default) nothing is tried and no mailbox is touched."""
    if not enabled():
        return {}
    try:
        return await _save(manager, req, status)
    except Exception as exc:     # the card always goes out
        logger.warning("[draftcopy] #%s held email not saved to drafts: %s", getattr(req, "id", 0),
                       type(exc).__name__)
        return {}


async def _save(manager: Any, req: Any, status: Dict[str, Any]) -> Dict[str, Any]:
    from . import referent
    conn = connection(manager)
    c = _confirm(status)
    if conn is None or not c:
        return {}
    if why_not(req, c):
        return {}
    h = _hash(c)
    async with _lock(manager, req.id):
        fresh = manager.store.get_request(req.id)
        rec = ((fresh.status if fresh is not None else None) or {}).get(KEY) or status.get(KEY) or {}
        if rec.get("hash") == h:
            _remember(req, status, rec)
            return rec                      # once per held call, whatever sends the card again
        draft_tool, args, _ = referent.draft_call(c["tool"], c.get("args") or {})
        server = draft_tool.split("__")[1]
        owns = getattr(conn, "owns", None)
        if callable(owns) and not owns(server):
            logger.warning("[draftcopy] #%s held email not saved to drafts: %s is not one of his connections",
                           req.id, server)
            return {}
        lost = await referent.unkept(conn, draft_tool, args)
        if lost:
            # The connection's own draft tool does not take a field this email carries: no draft that is
            # not the email on the card.
            logger.warning("[draftcopy] #%s held email not saved to drafts: %s does not take %s",
                           req.id, draft_tool, ", ".join(lost))
            return {}
        rec = {"hash": h, "state": "making", "at": time.time(), "server": server, "draft_tool": draft_tool,
               "account": str(args.get("user_google_email") or "")}
        # Claimed before the mailbox is touched: a restart or a second send never makes another.
        manager.store.put_status(req.id, KEY, rec)
        late = {"late": False}
        task = asyncio.ensure_future(_finish(manager, req.id, rec, conn, draft_tool, args, late))
        tasks = _tasks(manager)
        tasks[req.id] = task
        task.add_done_callback(lambda t, rid=req.id: tasks.pop(rid, None) if tasks.get(rid) is t else None)
        done, _ = await asyncio.wait({task}, timeout=TIMEOUT_S)
        if task in done:
            rec = task.result()
        else:
            # Never cancelled: the draft may already be in his mailbox. The card goes out now without
            # the mark; the save finishes on its own, is recorded, and marks the card in place.
            late["late"] = True
            logger.warning("[draftcopy] #%s held email still being saved to drafts after %g s; the card goes "
                           "out unmarked and is marked when the save finishes", req.id, TIMEOUT_S)
        _remember(req, status, rec)
        return rec


def _tasks(manager: Any) -> Dict[int, Any]:
    """Saves still running past TIMEOUT_S, by request id: kept here so none is garbage-collected."""
    tasks = getattr(manager, "_draft_copy_tasks", None)
    if tasks is None:
        tasks = manager._draft_copy_tasks = {}
    return tasks


async def wait_pending(manager: Any, rid: int) -> None:
    """Wait (up to TIMEOUT_S) for a save of this ask's email still running in the background, so its
    record is there before anything reads it. Never raises."""
    task = _tasks(manager).get(int(rid))
    if task is None or task.done():
        return
    try:
        await asyncio.wait({task}, timeout=TIMEOUT_S)
    except Exception:
        pass


async def _finish(manager: Any, rid: int, rec: Dict[str, Any], conn: Any, draft_tool: str,
                  args: Dict[str, Any], late: Dict[str, bool]) -> Dict[str, Any]:
    try:
        done = await _make(conn, draft_tool, args)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        done = {"verified": False, "why": type(exc).__name__}
    rec = {**rec, **done, "state": "saved" if done.get("verified") else "failed"}
    when = " (after the card went out)" if late["late"] else ""
    if rec["state"] == "saved":
        logger.info("[draftcopy] #%s held email saved to drafts%s (draft %s)", rid, when, rec.get("draft_id"))
    else:
        logger.warning("[draftcopy] #%s held email not saved to drafts%s: %s; the card stays as it is",
                       rid, when, ownertext.one_line(rec.get("why"), 300))
    try:
        manager.store.put_status(rid, KEY, rec)
        if late["late"] and rec["state"] == "saved":
            await _late(manager, rid, rec)
    except Exception as exc:
        logger.warning("[draftcopy] #%s late save not followed through: %s", rid, type(exc).__name__)
    return rec


def _called(status: Any) -> set:
    return {str(t.get("name") or t.get("tool") or "") if isinstance(t, dict) else str(t)
            for t in ((status or {}).get("tool_calls") or [])}


def _sent(status: Any, c: Dict[str, Any], rec: Dict[str, Any]) -> bool:
    """Whether the finished ask performed the held send (its own tool among the calls it made)."""
    called = _called(status)
    if c:
        return c["tool"] in called
    return any(n.startswith(f"mcp__{rec.get('server')}__") and "send" in n.rsplit("__", 1)[-1] for n in called)


async def _late(manager: Any, rid: int, rec: Dict[str, Any]) -> None:
    """A save that finished after the card went out: the card he has is marked in place, or, when his
    yes already sent the email meanwhile, the draft goes to Trash as after any send."""
    from . import askcard
    for attempt in range(max(1, RELAYOUT_TRIES)):
        fresh = manager.store.get_request(rid)
        if fresh is None:
            return
        c = _confirm(fresh.status)
        if c and _hash(c) != rec.get("hash"):
            return                              # edited meanwhile: retire handles that draft
        if fresh.state == "done" and _sent(fresh.status, c, rec):
            if await _trash(manager, rid, rec, "sent while it was being saved"):
                manager.store.put_status(rid, KEY, {**rec, "trashed_at": time.time()})
            return
        if fresh.state != "pending":
            return                              # skipped, drafted or expired: nothing to mark
        out = await askcard.rerender(manager, rid)
        if not out.get("error"):
            logger.info("[draftcopy] #%s card marked in place: in your drafts", rid)
            return
        if attempt + 1 < RELAYOUT_TRIES:
            await asyncio.sleep(RELAYOUT_WAIT_S)
    logger.warning("[draftcopy] #%s saved to drafts, but its card could not be marked in place", rid)


async def _trash(manager: Any, rid: int, rec: Dict[str, Any], why: str) -> bool:
    conn = connection(manager)
    server, mid = str(rec.get("server") or ""), str(rec.get("message_id") or "")
    if conn is None or not server or not mid:
        logger.warning("[draftcopy] #%s saved draft left in drafts (%s): no mail connection", rid, why)
        return False
    args: Dict[str, Any] = {"message_id": mid, "add_label_ids": ["TRASH"]}
    if rec.get("account"):
        args["user_google_email"] = rec["account"]
    try:
        ok, said = await asyncio.wait_for(conn.make(f"mcp__{server}__{LABEL_TOOL}", args), TIMEOUT_S)
    except Exception as exc:
        ok, said = False, type(exc).__name__ or "no answer"
    if not ok:
        logger.warning("[draftcopy] #%s saved draft not moved to Trash (%s): %s", rid, why,
                       ownertext.one_line(said, 200))
        return False
    logger.info("[draftcopy] #%s saved draft moved to Trash (%s)", rid, why)
    return True


async def retire(manager: Any, req: Any, status: Dict[str, Any]) -> None:
    """A draft saved of an earlier call on this ask (the one before his edit) goes to Trash, so a
    card has one draft at a time. Never raises."""
    try:
        rec = status.get(KEY) or {}
        c = _confirm(status)
        if not rec or not c or rec.get("hash") == _hash(c):
            return
        manager.store.put_status(req.id, KEY, None)
        _remember(req, status, None)
        if rec.get("message_id") and not rec.get("trashed_at"):
            await _trash(manager, req.id, rec, "replaced by the revised email")
    except Exception as exc:
        logger.warning("[draftcopy] #%s earlier draft not retired: %s", getattr(req, "id", 0), type(exc).__name__)


async def after_send(manager: Any, req: Any, c: Dict[str, Any], status: Dict[str, Any]) -> None:
    """His yes sent the held email: the draft saved of it goes to Trash. Never changes the send's
    outcome and never raises."""
    try:
        if not c or not c.get("tool"):
            return
        await wait_pending(manager, req.id)
        fresh = manager.store.get_request(req.id)
        rec = ((fresh.status if fresh is not None else None) or {}).get(KEY) or \
            (getattr(req, "status", None) or {}).get(KEY) or {}
        if not rec.get("message_id") or rec.get("trashed_at") or rec.get("hash") != _hash(c):
            return
        if await _trash(manager, req.id, rec, "sent"):
            rec = {**rec, "trashed_at": time.time()}
            status[KEY] = rec
            manager.store.put_status(req.id, KEY, rec)
    except Exception as exc:
        logger.warning("[draftcopy] #%s saved draft not moved to Trash: %s", getattr(req, "id", 0),
                       type(exc).__name__)


async def after_run(manager: Any, req: Any, status: Dict[str, Any]) -> None:
    """A paused run that his yes let go on (a deferred send) finished and made the held call: the
    draft saved of it goes to Trash."""
    try:
        st = getattr(req, "status", None) or {}
        if not st.get(KEY) or not (st.get("deferred_decision") or {}).get("allow"):
            return
        c = _confirm(st)
        if not c or c["tool"] not in _called(status):
            return
    except Exception:
        return
    await after_send(manager, req, c, status)
