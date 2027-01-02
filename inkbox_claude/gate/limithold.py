"""When Blatbot's Claude account hits its usage limit, a request is held, not failed and not dropped.

A request whose run fails on the usage limit goes back to ``pending`` with ``status.hold_reason = "usage limit"``
(and ``held_at``, ``held_since``, ``held_reset``). Nothing is sent to the person who asked, group or not.

When the limit lifts (the executor's persisted quota state, ``executor.quota_state``, says ok again because a run
succeeded or the reset time passed: ``tick`` every 30 s from the schedule loop, ``kick`` after a successful run),
a held request runs again on its own only when ``runs_alone`` says so: it is the owner's own request from his own
direct chat (never a group, never anyone else's, never a feed's), and it has been held less than ``ALONE_SECONDS``
(30 minutes, counted from when it was first held, across re-holds). Its sends to anyone else never go under an
always rule: they ask him on a card as any held message does (manager._covering_send_rule).

Everything else is never run on its own (2026-12-14: two requests from someone else in a group, held for hours,
were answered in that group hours late when the account was switched). When the limit lifts the owner gets ONE
card (``send_card``, laid out by the "held" template in gate/cardtemplates.py) listing those requests: what was
asked, then who · where · when asked, each with Run and Drop (``limit:one:run:<id>`` / ``limit:one:drop:<id>``).
Run on the card runs that one request, Drop drops it; a request on a card is never run by the release again. The
probe that tests whether the limit lifted (``probe_oldest``) runs only a request that may run on its own; when
there is none it runs no one's request: a minimal model call (``manager.limit_probe``), or, with none, it waits
for the reset time. A request held for 24 hours expires the normal way (``manager._expire_pending``).

The owner is told once per limit window (the executor's ``window``), in one plain line, with Run now and Drop.
Run now clears the cooldown and does what the lift does (the requests that may run alone run, the rest go on the
card); Drop drops every held request. Both are decided in ``tap``, only for the owner in his own chat; the notice
is deliberately not an ask, so his next message is never read as an answer to it.
"""
from __future__ import annotations

import logging
import time
import weakref
from typing import Any, AsyncIterator, Dict, List, Optional

logger = logging.getLogger(__name__)

REASON = "usage limit"
RUN_NOW = "Run now"
DROP = "Drop"
RUN_DATA = "limit:run"
DROP_DATA = "limit:drop"
TOLD_KEY = "USAGE_LIMIT_TOLD_WINDOW"
ALONE_SECONDS = 30 * 60          # held longer than this, even his own request waits for his tap
CARD_RUN = "limit:one:run:"      # + request id: Run on the held-requests card
CARD_DROP = "limit:one:drop:"    # + request id: Drop on the held-requests card
CARD_KEY = "limit_card"          # in a request's status: it is on a card, waiting for his tap
CARD_IDS = "limit_card_ids"      # in the card's outbox meta: the requests it lists, in order
_CLEARED = ("hold_reason", "held_at", "held_reset", "session_id", "session_saved_at", "raw", "summary",
            "final_status", "error", "quota_probe", "quota_error", "reset_time", "blocked", "ok", CARD_KEY)
FALLBACK_REFUSED = "fallback_refused"   # in a request's status: the fallback caller's answer did not hold; it waits for Claude
HELD_FROM = "held_from"          # in a request's status: the arriving item it is an offer about (who, where, when, title)
# What a finished run leaves on its request: taken off when the request goes back to waiting (hold).
_RESULT_KEYS = ("tool_calls", "tool_results", "wrote", "partial", "steps", "engine", "jev_calls", "prose_calls", "seconds",
                "probs", "stop", "result_line", "note", "denied", "held", "started_at", "finished_at", "cost_usd",
                "quota_fallback", "quota_error", "reset_time")


# -- the one place a Claude call that meets the usage limit is recognised --------------------------------------

class UsageLimited(RuntimeError):
    """A Claude call was refused because the account is out of usage. `reset`: when it lifts, as the error said."""

    def __init__(self, text: str):
        from .executor import quota_reset_time
        super().__init__(text)
        self.reset = quota_reset_time(text)


_manager: Any = None            # a weak reference to the gate manager whose account these calls use
_telling: set = set()


def bind(manager: Any) -> None:
    """The manager the direct model calls (which hold none) report the limit to."""
    global _manager
    _manager = weakref.ref(manager)


def limited(manager: Any) -> bool:
    """Whether the usage limit is in force now."""
    try:
        return (manager.executor.quota_state() or {}).get("state") == "exhausted"
    except Exception:  # noqa: BLE001 - no state to read: nothing says it is
        return False


def limit_of(exc: BaseException) -> Optional[UsageLimited]:
    """The usage limit behind a failed call, recorded (met), or None when it failed for any other reason."""
    from .executor import is_usage_limit_error
    if isinstance(exc, UsageLimited):
        return exc              # recorded where it was raised (watched)
    if not is_usage_limit_error(str(exc)):
        return None
    met(str(exc))
    return UsageLimited(str(exc))


def met(text: str) -> None:
    """A direct call met the limit: the executor's quota state holds it, and the owner gets the window's one line."""
    import asyncio
    from .executor import quota_reset_time
    manager = _manager() if _manager is not None else None
    if manager is None:
        return
    reset = quota_reset_time(text)
    try:
        manager.executor.note_quota_hit(time.time(), reset)
        task = asyncio.get_running_loop().create_task(tell(manager, {"reset_time": reset}))
    except Exception as exc:  # noqa: BLE001 - the call's own failure still reaches its caller
        logger.warning("[limit] the usage limit could not be recorded (%s)", type(exc).__name__)
        return
    _telling.add(task)
    task.add_done_callback(_telling.discard)


async def watched(messages: AsyncIterator[Any]) -> AsyncIterator[Any]:
    """The messages of one direct Claude call, unchanged. When the call meets the usage limit it is recorded and
    raised as UsageLimited; every other failure passes through as it was."""
    try:
        async for msg in messages:
            yield msg
    except Exception as exc:
        hit = limit_of(exc)
        if hit is None or hit is exc:
            raise
        logger.info("[limit] a Claude call met the usage limit (resets %s)", hit.reset or "at a time it did not say")
        raise hit from exc


async def tell(manager: Any, status: Dict[str, Any]) -> str:
    """The window's one line to the owner (_tell_once), for a call that holds no request. Never raises."""
    try:
        return await _tell_once(manager, status, status.get("reset_time") or _reset_of(status))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[limit] the owner could not be told of the usage limit (%s)", type(exc).__name__)
        return ""


def wrote(status: Dict[str, Any]) -> bool:
    """Whether a run made, or tried to make, any write: such a request is never held and never run again."""
    if status.get("wrote"):
        return True
    from . import toolclass
    from .jevagent import is_write_tool
    steps = [s for s in status.get("steps") or [] if isinstance(s, dict) and s.get("tool")]
    calls = [(str(s["tool"]), s.get("args") if isinstance(s.get("args"), dict) else {}) for s in steps] or \
        [(str(t), {}) for t in status.get("tool_calls") or []]
    return any(is_write_tool(tool) or not toolclass.class_of(tool, args).read for tool, args in calls)


def eligible(req: Any, status: Dict[str, Any]) -> bool:
    """Only an ordinary request is held. A schedule's own run keeps its retry, a prepared draft keeps its
    card, a follow-up belongs to its timer, and a run the fallback caller answered is done, unless that answer was
    refused (FALLBACK_REFUSED) and the caller wrote nothing."""
    st = req.status or {}
    if status.get("quota_fallback") and (not status.get(FALLBACK_REFUSED) or wrote(status)):
        return False
    return not (req.schedule_id or "prepare" in st or st.get("followup_id") or status.get("timed_out"))


def on_claude(req: Any) -> bool:
    """Whether a finished request was answered by Claude: only that shows that the account answers again."""
    st = req.status or {}
    return not st.get("quota_fallback") and st.get("engine") != "jev"


def is_held(req: Any) -> bool:
    return req.state == "pending" and str((req.status or {}).get("hold_reason") or "").lower() == REASON


def held_requests(store: Any) -> List[Any]:
    """Every request held for the usage limit, oldest first (those on a card too)."""
    return sorted((r for r in store.pending() if is_held(r)), key=lambda r: (r.created_at, r.id))


def on_card(req: Any) -> bool:
    return is_held(req) and bool((req.status or {}).get(CARD_KEY))


def waiting(store: Any) -> List[Any]:
    """The held requests the lift still has to decide: not on a card and not already run from one, oldest first."""
    return [r for r in held_requests(store) if not on_card(r) and not (r.status or {}).get("limit_run_by_owner")]


def held_since(req: Any) -> float:
    """When the request was first held (a re-hold after a failed release keeps the first time)."""
    st = req.status or {}
    for key in ("held_since", "held_at"):
        try:
            if st.get(key):
                return float(st[key])
        except (TypeError, ValueError):
            pass
    return float(getattr(req, "created_at", 0) or 0)


def _route_meta(manager: Any, req: Any) -> Dict[str, Any]:
    try:
        return dict((manager.store.thread_route(req.chat_id) or {}).get("meta") or {})
    except Exception:  # noqa: BLE001
        return {}


def _group(manager: Any, req: Any) -> str:
    """The group the request was asked in ("" for a direct chat), by name when one is known."""
    fn = getattr(manager, "_ask_group", None)
    if callable(fn):
        try:
            got = str(fn(req) or "")
            if got:
                return got
        except Exception:  # noqa: BLE001
            pass
    from . import ownertext
    group, _, _ = ownertext.split_group_tag(getattr(req, "original_message", "") or "")
    if group:
        return group
    meta = _route_meta(manager, req)
    title = " ".join(str(meta.get("group_title") or "").split())
    if title:
        return title
    if meta.get("conversation_kind") == "group":
        return "group chat"
    return ""


def _own_chat(manager: Any, req: Any) -> bool:
    """The request came from the owner's own direct chat (manager._is_owner_request: his thread, his console,
    his own call); a stand-in without that machinery counts only his one thread and his console."""
    fn = getattr(manager, "_is_owner_request", None)
    if callable(fn):
        try:
            return bool(fn(req))
        except Exception:  # noqa: BLE001
            return False
    from .manager import CONSOLE_CHAT, OWNER_THREAD
    return str(getattr(req, "chat_id", "") or "") in (OWNER_THREAD, CONSOLE_CHAT)


def _answer_goes_elsewhere(manager: Any, req: Any) -> bool:
    """Whether what the request was about, or what it already sent, reaches someone other than the owner."""
    st = req.status or {}
    if any(st.get(k) for k in ("feed_source", "access_request", "owner_deferral", "suggestion_id", "deferred",
                               "held_message", "goal_event")):
        return True
    if st.get("held_sends"):
        return True         # a message it held for his yes goes to someone
    return any(isinstance(send, dict) and not send.get("requester") for send in st.get("sends") or [])


def runs_alone(manager: Any, req: Any, now: Optional[float] = None) -> bool:
    """A held request runs again without the owner's tap only when it is his own request from his own direct
    chat (no group, nobody else's, nothing it is answering for someone else) and was held less than
    ALONE_SECONDS ago. Anything else goes on the held-requests card."""
    now = time.time() if now is None else now
    if now - held_since(req) >= ALONE_SECONDS:
        return False
    if not _own_chat(manager, req) or _group(manager, req):
        return False
    return not _answer_goes_elsewhere(manager, req)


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
    now = time.time()
    st.update(hold_reason=REASON, held_at=st.get("held_at") or now, held_since=st.get("held_since") or now,
              held_reset=reset or "")
    for key in ("error", "final_status", "summary", "ok", "raw", CARD_KEY, "released_alone", "limit_run_by_owner"):
        st.pop(key, None)
    if status.get("quota_fallback"):
        # The fallback caller had its try: the request waits for Claude, and its next run does not ask the caller again.
        for key in _RESULT_KEYS:
            st.pop(key, None)
        st[FALLBACK_REFUSED] = True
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
    manager._limit_told_at = time.time()
    try:
        reset = reset or (manager.executor.quota_state() or {}).get("reset_time")
    except Exception:  # noqa: BLE001
        pass
    text = notice_line(reset)
    from . import stalebuttons
    await stalebuttons.settle_limit_notices(manager)      # only the newest notice offers Run now / Drop
    # About everything the limit holds, not the one request that met it first: said on its own, in his own chat.
    await manager.send_to_approver(text, kind="notice", buttons=buttons(), unprompted=True, card_kind="limit")
    return text


def _released_status(req: Any, **flags: Any) -> Dict[str, Any]:
    st = dict(req.status or {})
    for key in _CLEARED:
        st.pop(key, None)
    st["released_from_limit"] = True
    st.update(flags)
    return st


async def release(manager: Any, *, force: bool = False) -> int:
    """The limit has lifted: run the held requests that may run on their own (runs_alone), oldest first, one
    after another; stop as soon as the limit shows up again (the request that met it is held again by `hold`).
    Every other held request goes on ONE card to the owner (send_card), never run here. `force` clears the
    cooldown first (the owner's Run now). Returns how many ran."""
    if getattr(manager, "_limit_releasing", False):
        return 0
    manager._limit_releasing = True
    ran = 0
    limited = False
    try:
        if force:
            clear = getattr(manager.executor, "clear_quota", None)
            if callable(clear):
                clear()
        for held in waiting(manager.store):
            if manager.executor.quota_state().get("state") != "ok":
                limited = True
                break
            fresh = manager.store.get_request(held.id)
            if fresh is None or not is_held(fresh) or on_card(fresh) or not runs_alone(manager, fresh):
                continue
            manager.store.set_state(fresh.id, "approved", status=_released_status(fresh, released_alone=True))
            manager.task_note(fresh, "approved", "The usage limit lifted; running the held request.", state="running")
            ran += 1
            try:
                await manager.execute(manager.store.get_request(fresh.id) or fresh, notify=True)
                after = manager.store.get_request(fresh.id) or fresh
                if after.state == "done" and on_claude(after):
                    manager.executor.clear_quota()
            except Exception:  # noqa: BLE001
                logger.exception("[gate] held request #%s failed to run", fresh.id)
        if not limited and manager.executor.quota_state().get("state") == "ok":
            from . import arrive
            arrive.release_held(manager)            # the items that waited, back into the inbox to be decided
            rest = [r for r in waiting(manager.store) if not runs_alone(manager, r)]
            # One card for everything: it waits for the items still being decided, which may add to it.
            if rest and not arrive.held_open(manager.store):
                await send_card(manager, rest)
    finally:
        manager._limit_releasing = False
    if not waiting(manager.store) and (ran or force or held_requests(manager.store)):
        # Nothing is left for the notice's Run now: what was held has run or waits on the card.
        from . import stalebuttons
        await stalebuttons.settle_limit_notices(manager)
    return ran


def anything_waiting(store: Any) -> bool:
    """A held request, or an arriving item, that the lift still has to decide."""
    from . import arrive
    return bool(waiting(store)) or bool(arrive.held_rows(store))


async def tick(manager: Any) -> int:
    """Every 30 s: when the limit has lifted and requests are held, run the ones that may run on their own and
    put the rest on the owner's card. While it stands, probe it at most every ten minutes."""
    if not anything_waiting(manager.store):
        return 0
    if manager.executor.quota_state().get("state") != "ok":
        probe = getattr(manager.executor, "begin_quota_probe", None)
        if getattr(manager, "_limit_releasing", False) or not callable(probe) or not probe():
            return 0
        return await probe_oldest(manager)
    return await release(manager)


async def probe_oldest(manager: Any) -> int:
    """Probe the limit while all other launches still see an exhausted account: with the oldest held request
    that may run on its own, else with no one's request at all (probe_account). Never with someone else's
    request, a group's, or one held too long."""
    if getattr(manager, "_limit_releasing", False):
        return 0
    alone = [r for r in waiting(manager.store) if runs_alone(manager, r)]
    if not alone:
        lifted = await probe_account(manager)
        if lifted:
            manager.executor.clear_quota()
            return await release(manager)
        return 0
    manager._limit_releasing = True
    req = alone[0]
    manager.store.set_state(req.id, "approved", status=_released_status(req, released_alone=True, quota_probe=True))
    try:
        await manager.execute(manager.store.get_request(req.id), notify=True)
        fresh = manager.store.get_request(req.id)
        if fresh.state == "done" and on_claude(fresh):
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


async def probe_account(manager: Any) -> Optional[bool]:
    """Whether the account answers again, asked without running anyone's request: the manager's minimal model
    call (GateManager.limit_probe -> model_probe). True: lifted. False: still limited (its reset noted).
    None: not known (no probe here, or it failed some other way); the hold then waits for the reset time."""
    fn = getattr(manager, "limit_probe", None)
    if not callable(fn):
        return None
    try:
        out = await fn()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[gate] usage-limit probe failed: %s", type(exc).__name__)
        return None
    if out is False:
        # Still limited: the cooldown goes on from now with the reset time it already had.
        try:
            reset = (manager.executor.quota_state() or {}).get("reset_time")
            manager.executor.note_quota_hit(time.time(), reset)
        except Exception:  # noqa: BLE001
            pass
    return out if out in (True, False) else None


async def model_probe(model: str = "", timeout: float = 90.0) -> Optional[bool]:
    """The minimal model call: one tool-less turn on the account the runs use, asking for one word. True when
    it answers, False when it meets the usage limit, None when it fails any other way."""
    try:
        from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, TextBlock, query
    except ImportError:
        return None
    from .executor import is_quota_error
    kw: Dict[str, Any] = {"system_prompt": "Reply with the single word: ok", "allowed_tools": [], "tools": [],
                          "max_turns": 1, "setting_sources": [], "strict_mcp_config": True}
    if model:
        kw["model"] = model
    said: List[str] = []

    async def go() -> None:
        async for msg in query(prompt="ok?", options=ClaudeAgentOptions(**kw)):
            if isinstance(msg, AssistantMessage):
                said.extend(b.text for b in msg.content if isinstance(b, TextBlock))
            elif getattr(msg, "is_error", False):
                said.append(str(getattr(msg, "result", "") or "error"))
                raise RuntimeError(str(getattr(msg, "result", "") or "error"))
    import asyncio
    try:
        await asyncio.wait_for(go(), timeout)
    except Exception as exc:  # noqa: BLE001
        text = " ".join([str(exc)] + said)
        if is_quota_error(text):
            return False
        logger.warning("[gate] usage-limit probe could not tell: %s", type(exc).__name__)
        return None
    text = " ".join(said)
    if is_quota_error(text):
        return False
    return True if text.strip() else None


async def kick(manager: Any) -> None:
    """A run just succeeded: the limit is over, so the held requests are decided now."""
    try:
        await tick(manager)
    except Exception:  # noqa: BLE001
        logger.exception("[gate] releasing held requests failed")


# -- the held-requests card ---------------------------------------------------------------------------------

def _held_from(req: Any) -> Dict[str, Any]:
    """The arriving item a request is an offer about: who, where, when, title ({} for a request someone asked)."""
    got = (getattr(req, "status", None) or {}).get(HELD_FROM)
    return got if isinstance(got, dict) else {}


def _who(manager: Any, req: Any) -> str:
    if _held_from(req).get("who"):
        return str(_held_from(req)["who"])
    fn = getattr(manager, "_ask_who", None)
    if callable(fn):
        try:
            got = str(fn(req) or "")
            if got:
                return got
        except Exception:  # noqa: BLE001
            pass
    if _own_chat(manager, req):
        return "You"
    from . import ownertext
    _, tagged, _ = ownertext.split_group_tag(getattr(req, "original_message", "") or "")
    return ownertext.one_line(getattr(req, "sender_name", "") or tagged) or "Someone"


def _where(manager: Any, req: Any) -> str:
    if _held_from(req):
        return str(_held_from(req).get("where") or "")
    group = _group(manager, req)
    if group:
        return group
    from . import ownertext
    return ownertext.SURFACE.get(str(getattr(req, "mode", "") or "").lower(), "")


def _mark(req: Any) -> str:
    """The mark an item carries once it was decided: ▶ ran, ✕ dropped or expired; "" while it waits."""
    if req is None:
        return "✕"
    if on_card(req):
        return ""
    if req.state in ("approved", "running", "done", "failed") or (req.status or {}).get("limit_run_by_owner"):
        return "▶"
    return "✕" if req.state != "pending" else ""


def card_text(manager: Any, reqs: List[Any]) -> str:
    """The card: the "held" template's headline, then each request as what was asked and one ↩ line of who ·
    where · when asked, numbered so each row of Run / Drop names its item."""
    from . import askcard, cardtemplates, ownertext
    people = list(dict.fromkeys(_who(manager, r) for r in reqs if r is not None and getattr(r, "created_at", 0)))
    headline = cardtemplates.fill("held", {"people": [", ".join(people)] if people else None})
    parts = [askcard._b(headline)]
    for n, req in enumerate(reqs, 1):
        fresh = manager.store.get_request(req.id) if req is not None else None
        frm = _held_from(fresh or req)
        what = frm.get("title") or cardtemplates.request_headline(fresh or req)
        mark = _mark(fresh)
        line = " · ".join(x for x in (_who(manager, req), _where(manager, req),
                                      askcard.short_when(frm.get("when") or getattr(req, "created_at", 0) or 0)) if x)
        head = f"{n}. {mark + ' ' if mark else ''}{what}"
        parts.append(head + "\n" + ownertext.TRIGGER + askcard._i(f"{cardtemplates.TRIGGER_MARK} {line}"))
    return "\n\n".join(parts)


def card_buttons(reqs: List[Any], store: Any = None) -> list:
    """One row per request still waiting on the card: Run n, Drop n."""
    from . import cardtemplates
    t = cardtemplates.TEMPLATES["held"]
    run_label, drop_label = cardtemplates.verb("held"), t.buttons[1]
    rows = []
    for n, req in enumerate(reqs, 1):
        fresh = store.get_request(req.id) if store is not None else req
        if fresh is None or (store is not None and not on_card(fresh)):
            continue
        rows.append([{"text": f"{run_label} {n}", "callback_data": f"{CARD_RUN}{int(req.id)}"},
                     {"text": f"{drop_label} {n}", "callback_data": f"{CARD_DROP}{int(req.id)}"}])
    return rows


async def send_card(manager: Any, reqs: List[Any]) -> int:
    """ONE card to the owner listing the held requests that do not run on their own; each is marked as on the
    card first, so no release or probe ever runs it. Returns how many it lists."""
    listed = []
    for req in reqs:
        fresh = manager.store.get_request(req.id)
        if fresh is None or not is_held(fresh) or on_card(fresh):
            continue
        st = dict(fresh.status or {})
        st[CARD_KEY] = time.time()
        manager.store.set_state(fresh.id, "pending", status=st)
        manager.task_note(fresh, "request", "Waiting on the owner's Run or Drop after the usage limit.", state="open")
        listed.append(manager.store.get_request(fresh.id) or fresh)
    if not listed:
        return 0
    text = card_text(manager, listed)
    await manager.send_to_approver(text, kind="approval", exact=True, buttons=card_buttons(listed), card_kind="held list",
                                   extra_meta={CARD_IDS: [int(r.id) for r in listed]})
    logger.info("[gate] %d held request(s) put on the owner's card", len(listed))
    return len(listed)


async def run_one(manager: Any, rid: int) -> bool:
    """Run on the card: that one request runs now (his choice, wherever its answer goes). False when it is no
    longer held."""
    fresh = manager.store.get_request(int(rid))
    if fresh is None or not is_held(fresh):
        return False
    clear = getattr(manager.executor, "clear_quota", None)
    if callable(clear) and manager.executor.quota_state().get("state") != "ok":
        clear()
    from . import suggestions
    offer = suggestions.get(manager.store, fresh.id) if (fresh.status or {}).get("suggestion_id") else None
    if offer is not None and offer.get("status") in ("pending", "expired"):
        # An offer about an item that waited: his Run is its yes, answered the one way an offer is (suggestions.decide).
        return bool((await suggestions.decide(manager, fresh.id, "yes")).get("ok"))
    manager.store.set_state(fresh.id, "approved", status=_released_status(fresh, limit_run_by_owner=True))
    manager.task_note(fresh, "approved", "Run after the usage limit, on the owner's tap.", state="running")
    try:
        await manager.execute(manager.store.get_request(fresh.id) or fresh, notify=True)
    except Exception:  # noqa: BLE001
        logger.exception("[gate] held request #%s failed to run", fresh.id)
    return True


def _dismiss_offer(manager: Any, req: Any) -> None:
    if (req.status or {}).get("suggestion_id"):
        from . import suggestions
        suggestions._set_status(manager.store, int(req.id), "dismissed", from_states=("pending", "expired"))


def drop_one(manager: Any, rid: int) -> bool:
    """Drop on the card: that one request ends as rejected; nothing is run or sent."""
    fresh = manager.store.get_request(int(rid))
    if fresh is None or not is_held(fresh):
        return False
    _dismiss_offer(manager, fresh)
    manager.store.set_state(fresh.id, "rejected")
    manager.task_note(fresh, "rejected", f"Dropped while the usage limit held it: {fresh.summary}", state="done")
    return True


async def refresh_cards(manager: Any) -> int:
    """Every held-requests card still offering Run / Drop: the buttons of requests already decided come off and
    their items get their mark."""
    from . import stalebuttons
    n = 0
    for row in stalebuttons.rows_matching(manager, f'"callback_data": "{CARD_RUN}', stalebuttons._data(CARD_RUN)):
        n += bool(await _refresh_card(manager, row))
    return n


async def _refresh_card(manager: Any, row: Optional[Dict[str, Any]], chat_id: Any = None, message_id: Any = None,
                        force: bool = False) -> bool:
    from . import stalebuttons
    meta = stalebuttons.meta_of(row)
    ids = [int(i) for i in meta.get(CARD_IDS) or []]
    if not ids:
        ids = sorted({int(str(b.get("callback_data") or "").rsplit(":", 1)[-1])
                      for r in meta.get("telegram_buttons") or [] for b in r
                      if str(b.get("callback_data") or "").startswith(("limit:one:"))})
    reqs = [manager.store.get_request(i) for i in ids]
    live = {str(r.id) for r in reqs if r is not None and on_card(r)}

    def gone(b: Dict[str, Any]) -> bool:
        data = str(b.get("callback_data") or "")
        return data.startswith("limit:one:") and data.rsplit(":", 1)[-1] not in live
    stand_in = [r or type("Gone", (), {"id": i, "created_at": 0, "status": {}, "state": "gone"})()
                for r, i in zip(reqs, ids)]
    text = card_text(manager, stand_in) if ids else None
    return await stalebuttons.settle(manager, row, chat_id=chat_id, message_id=message_id, drop=gone, text=text,
                                     force=force)


def drop(manager: Any) -> int:
    """The owner's "drop them": every held request ends as rejected; nothing is run or sent."""
    n = 0
    for held in held_requests(manager.store):
        _dismiss_offer(manager, held)
        manager.store.set_state(held.id, "rejected")
        manager.task_note(held, "rejected", f"Dropped while the usage limit held it: {held.summary}", state="done")
        n += 1
    return n


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """A tap on the notice's buttons (run the held requests now, or drop them) or on the held-requests card's
    (Run / Drop one request). Only the owner, in his own chat."""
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
    data = str(t.get("data") or "")
    from . import stalebuttons
    row = manager.store.outbox_by_provider_id(f"tg:{t['chat_id']}:{t['message_id']}") \
        if hasattr(manager.store, "outbox_by_provider_id") else None
    if data.startswith((CARD_RUN, CARD_DROP)):
        try:
            rid = int(data.rsplit(":", 1)[-1])
        except ValueError:
            await say()
            return {"result": "refused"}
        # His Run or Drop on one held request, as that request's answer event (gate/cardanswer.py): its Decide step
        # marks it and starts it, or drops it.
        fresh = manager.store.get_request(rid)
        result = "gone"
        if fresh is not None:
            from . import cardanswer
            choice = cardanswer.LIMIT_RUN if data.startswith(CARD_RUN) else cardanswer.LIMIT_DROP
            out = await cardanswer.press(manager, cardanswer.fields(fresh, choice=choice, option=choice,
                                                                    origin=_origin(t)))
            result = ("run" if choice == cardanswer.LIMIT_RUN else "dropped") if out.get("ok") else "gone"
        await _refresh_card(manager, row, chat_id=t["chat_id"], message_id=t["message_id"], force=True)
        await say("" if result != "gone" else "Already decided.")
        return {"result": result}
    running = data == RUN_DATA
    # Run now / Drop on the notice: an answer event of its own (gate/cardanswer.py), whose Decide step releases the
    # held requests as the lift does, or drops them.
    from . import cardanswer
    out = await cardanswer.press(manager, cardanswer.notice_fields(
        cardanswer.LIMIT_RELEASE if running else cardanswer.LIMIT_DROP_ALL, origin=_origin(t)))
    if running:
        line = "Running them."
    else:
        line = "Dropped." if int(out.get("dropped") or 0) else "Nothing was held."
        await refresh_cards(manager)
    # The notice says what happened and loses its buttons, here and in its stored copy; an older notice
    # of an earlier window goes the same way.
    await stalebuttons.settle(manager, row, chat_id=t["chat_id"], message_id=t["message_id"], drop=lambda b: True,
                              text=line, html=False, force=True)
    await stalebuttons.settle_limit_notices(manager)
    await say()
    return {"result": "run" if running else "dropped"}


def _origin(t: Dict[str, Any]) -> Dict[str, Any]:
    from inkbox_claude.instance import OWNER_FIRST
    from . import cardanswer
    return {"surface": "telegram card", "chat": f"tg:{t.get('chat_id')}", "message": str(t.get("message_id") or ""),
            "by": OWNER_FIRST, "account": str(t.get("from_id") or ""), "press_id": cardanswer.tap_press_id(t)}


def fresh_prompt(prompt: str, original: str = "") -> str:
    """Keep the actual request, omit quoted old quota state when starting the held run cold."""
    import re
    pattern = re.compile(r"usage limit|apply (?:the )?credits|stuck behind.{0,30}limit", re.I)
    return "\n".join(line for line in prompt.splitlines()
                     if not pattern.search(line) or line.strip() == original.strip())
