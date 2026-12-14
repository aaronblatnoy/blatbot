"""When Blatbot's Claude account hits its usage limit, a request is held, not failed and not dropped.

A request whose run fails on the usage limit goes back to ``pending`` with ``status.hold_reason = "usage limit"``
(and ``held_at``, ``held_reset``). Nothing is sent to the person who asked, group or not. They get their answer
when the request runs, as any answer does.

It runs again, automatically and oldest first, as soon as the limit lifts: the executor's persisted quota state
(``executor.quota_state``) says ok again because a run succeeded or the reset time passed (``tick``, every 30 s from
the schedule loop, and a successful run kicks it at once). A request held for 24 hours expires the normal way
(``manager._expire_pending``).

The owner is told once per limit window (the executor's ``window``), in one plain line: the usage limit is reached,
his requests are held and run when it lifts, and the reset time, with two buttons, run the held requests now or
drop them. A further request in the same window is held without another line; the console marks its message
"held". The notice is a plain message with two inline buttons (``limit:run`` and ``limit:drop``, decided in ``tap``,
only for the owner in his own chat); it is deliberately not an ask, so his next message is never read as an answer to it.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

REASON = "usage limit"
RUN_NOW = "Run now"
DROP = "Drop"
RUN_DATA = "limit:run"
DROP_DATA = "limit:drop"
TOLD_KEY = "USAGE_LIMIT_TOLD_WINDOW"


def eligible(req: Any, status: Dict[str, Any]) -> bool:
    """Only an ordinary request is held. A schedule's own run keeps its retry, a prepared draft keeps its
    card, a follow-up belongs to its timer, and a run that was already answered by the fallback caller is done."""
    st = req.status or {}
    return not (req.schedule_id or "prepare" in st or st.get("followup_id") or status.get("quota_fallback") or status.get("timed_out"))


def is_held(req: Any) -> bool:
    return req.state == "pending" and str((req.status or {}).get("hold_reason") or "").lower() == REASON


def held_requests(store: Any) -> List[Any]:
    """Every request held for the usage limit, oldest first."""
    return sorted((r for r in store.pending() if is_held(r)), key=lambda r: (r.created_at, r.id))


def notice_line(reset: Optional[str]) -> str:
    from .executor import quota_reset_epoch
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import re
    weekday = re.fullmatch(r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm))(?:\s*\([^)]*\))?", str(reset or ""), re.I)
    if weekday:
        return f"Held till {weekday[1].title()} {weekday[2].replace(' ', '').lower()} — usage limit."
    local_reset = reset if not reset or "(" in reset else reset + " (America/New_York)"
    epoch = quota_reset_epoch(local_reset, time.time()) if reset else None
    when = ""
    if epoch:
        dt = datetime.fromtimestamp(epoch, ZoneInfo("America/New_York"))
        hour = dt.strftime("%I").lstrip("0")
        minute = dt.strftime(":%M") if dt.minute else ""
        when = f" till {dt.strftime('%a')} {hour}{minute}{dt.strftime('%p').lower()}"
    return f"Held{when} — usage limit."


def buttons() -> list:
    return [[{"text": "Apply credits", "url": "https://claude.ai/settings/usage"},
             {"text": RUN_NOW, "callback_data": RUN_DATA}, {"text": DROP, "callback_data": DROP_DATA}]]


async def hold(manager: Any, req: Any, status: Dict[str, Any], session: Any = None) -> Optional[str]:
    """Put the request back as pending with the reason, and tell the owner once per limit window. None when this
    kind of request is not held (the caller carries on with the failure as before); otherwise the line he was
    just told ("" when he had already been told in this window), for a live call that reads it aloud."""
    if not eligible(req, status):
        return None
    store = manager.store
    st = dict(req.status or {})
    reset = status.get("reset_time") or _reset_of(status)
    st.update(hold_reason=REASON, held_at=st.get("held_at") or time.time(), held_reset=reset or "")
    for key in ("error", "final_status", "summary", "ok", "raw"):
        st.pop(key, None)
    store.set_state(req.id, "pending", status=st)
    store.set_thread(req.chat_id, "idle")
    manager.task_note(req, "request", "Held until the usage limit lifts.", state="open")
    logger.info("[gate] #%s held for the usage limit", req.id)
    try:
        if session is not None:
            session.typing_stop()
    except Exception:  # noqa: BLE001
        pass
    return await _tell_once(manager, status, reset)


def _window(manager: Any, status: Dict[str, Any]) -> str:
    q = {}
    try:
        q = manager.executor.quota_state() or {}
    except Exception:  # noqa: BLE001
        pass
    return str(q.get("window") or status.get("reset_time") or "limit")


def _reset_of(status: Dict[str, Any]) -> Optional[str]:
    """The reset time the limit's error gave, as the provider worded it, or None."""
    try:
        from . import wording
        return wording.usage_limit_reset_text(status)
    except Exception:  # noqa: BLE001
        return None


async def _tell_once(manager: Any, status: Dict[str, Any], reset: Optional[str] = None) -> str:
    """The one line to the owner for this limit window, with its two buttons. Nothing is said to anyone else.
    Returns the line, or "" when this window already had it."""
    store = manager.store
    window = _window(manager, status)
    told = store.settings().get(TOLD_KEY, "")
    if told == window:
        return ""
    store.set_setting(TOLD_KEY, window)
    try:
        reset = reset or (manager.executor.quota_state() or {}).get("reset_time")
    except Exception:  # noqa: BLE001
        pass
    text = notice_line(reset)
    from . import stalebuttons
    await stalebuttons.settle_limit_notices(manager)      # only the newest notice offers Run now / Drop
    await manager.send_to_approver(text, kind="notice", buttons=buttons())
    return text


async def release(manager: Any, *, force: bool = False) -> int:
    """Run the held requests, oldest first, one after another; stop as soon as the limit shows up again (the
    request that met it is held again by `hold`). `force` clears the cooldown first (the owner's "run them now")."""
    if getattr(manager, "_limit_releasing", False):
        return 0
    manager._limit_releasing = True
    ran = 0
    try:
        if force:
            clear = getattr(manager.executor, "clear_quota", None)
            if callable(clear):
                clear()
        for held in held_requests(manager.store):
            if manager.executor.quota_state().get("state") != "ok":
                break
            fresh = manager.store.get_request(held.id)
            if fresh is None or not is_held(fresh):
                continue
            st = dict(fresh.status or {})
            for key in ("hold_reason", "held_at", "held_reset", "session_id", "session_saved_at", "raw", "summary", "final_status", "error", "quota_probe", "quota_error", "reset_time", "blocked", "ok"):
                st.pop(key, None)
            st["released_from_limit"] = True
            manager.store.set_state(fresh.id, "approved", status=st)
            manager.task_note(fresh, "approved", "The usage limit lifted; running the held request.", state="running")
            ran += 1
            try:
                await manager.execute(manager.store.get_request(fresh.id) or fresh, notify=True)
                if (manager.store.get_request(fresh.id) or fresh).state == "done":
                    manager.executor.clear_quota()
            except Exception:  # noqa: BLE001
                logger.exception("[gate] held request #%s failed to run", fresh.id)
    finally:
        manager._limit_releasing = False
    if ran and not held_requests(manager.store):
        # Every held request has run: the notice's Run now / Drop have nothing left to do.
        from . import stalebuttons
        await stalebuttons.settle_limit_notices(manager)
    return ran


async def tick(manager: Any) -> int:
    """Every 30 s: when the limit has lifted and requests are held, run them."""
    if not held_requests(manager.store):
        return 0
    if manager.executor.quota_state().get("state") != "ok":
        probe = getattr(manager.executor, "begin_quota_probe", None)
        if getattr(manager, "_limit_releasing", False) or not callable(probe) or not probe():
            return 0
        return await probe_oldest(manager)
    return await release(manager)


async def probe_oldest(manager: Any) -> int:
    """Probe one held request while all other launches still see an exhausted account."""
    held = held_requests(manager.store)
    if not held or getattr(manager, "_limit_releasing", False):
        return 0
    manager._limit_releasing = True
    req = held[0]
    status = dict(req.status or {})
    for key in ("hold_reason", "held_at", "held_reset", "session_id", "session_saved_at", "raw", "summary", "final_status", "error", "quota_probe", "quota_error", "reset_time", "blocked", "ok"):
        status.pop(key, None)
    status["released_from_limit"] = True
    status["quota_probe"] = True
    manager.store.set_state(req.id, "approved", status=status)
    try:
        await manager.execute(manager.store.get_request(req.id), notify=True)
        fresh = manager.store.get_request(req.id)
        if fresh.state == "done":
            manager.executor.clear_quota()
    except Exception:
        logger.exception("[gate] quota probe failed")
        # Keep the request recoverable even if execution failed outside its normal handler.
        manager.store.set_state(req.id, "pending", status={**(req.status or {})})
    finally:
        fresh = manager.store.get_request(req.id)
        if (fresh.status or {}).get("quota_probe"):
            clean = dict(fresh.status)
            clean.pop("quota_probe", None)
            manager.store.set_state(req.id, fresh.state, status=clean)
        manager._limit_releasing = False
    if manager.executor.quota_state().get("state") == "ok":
        return 1 + await release(manager)
    return 1


async def kick(manager: Any) -> None:
    """A run just succeeded: the limit is over, so the held requests go now."""
    try:
        await tick(manager)
    except Exception:  # noqa: BLE001
        logger.exception("[gate] releasing held requests failed")


def drop(manager: Any) -> int:
    """The owner's "drop them": every held request ends as rejected; nothing is run or sent."""
    n = 0
    for held in held_requests(manager.store):
        manager.store.set_state(held.id, "rejected")
        manager.task_note(held, "rejected", f"Dropped while the usage limit held it: {held.summary}", state="done")
        n += 1
    return n


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """A tap on the notice's buttons: run the held requests now, or drop them. Only the owner, in his own
    chat. The buttons come off the message and it says what happened."""
    from .. import telegram

    async def say(text: str = "") -> None:
        try:
            await telegram.answer_tap(t["id"], text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[limit] could not acknowledge a tap: %s", type(exc).__name__)

    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if not owner or str(t.get("from_id") or "") != owner or t.get("is_bot") \
            or t.get("chat_type") != "private" or str(t.get("chat_id") or "") != owner:
        await say("Only the owner can answer this.")
        return {"result": "refused"}
    running = t.get("data") == RUN_DATA
    if running:
        import asyncio
        asyncio.create_task(release(manager, force=True), name="limit-release")
        line = "Running them."
    else:
        n = drop(manager)
        line = "Dropped." if n else "Nothing was held."
    # The notice says what happened and loses its buttons, here and in its stored copy; an older notice
    # of an earlier window goes the same way.
    from . import stalebuttons
    row = manager.store.outbox_by_provider_id(f"tg:{t['chat_id']}:{t['message_id']}") \
        if hasattr(manager.store, "outbox_by_provider_id") else None
    await stalebuttons.settle(manager, row, chat_id=t["chat_id"], message_id=t["message_id"], drop=lambda b: True,
                              text=line, html=False, force=True)
    await stalebuttons.settle_limit_notices(manager)
    await say()
    return {"result": "run" if running else "dropped"}


def fresh_prompt(prompt: str, original: str = "") -> str:
    """Keep the actual request, omit quoted old quota state when starting the held run cold."""
    import re
    pattern = re.compile(r"usage limit|apply (?:the )?credits|stuck behind.{0,30}limit", re.I)
    return "\n".join(line for line in prompt.splitlines()
                     if not pattern.search(line) or line.strip() == original.strip())
