"""A run that reaches its step limit, or keeps making the same call, stops and asks the owner once.

A run has at most MAX_TURNS turns (executor). When it reaches them the SDK ends it; before this,
nothing told the owner and the run's half-done state reached him as an ordinary failure.

Repeats are watched in the run's own tool hook (RepeatWatch): the same tool with the same arguments
NUDGE_AT times in a row is refused once, with a nudge back into the run that names the call; the next
time a run repeats a call that many times in a row after its nudge, the call is refused and the run
ends there.

Either way the run's session is kept and the owner gets one card (cardtemplates "step limit"): a
headline and two buttons, Keep going and Stop here, no sentence. Keep going resumes that exact
session (a fresh run when the session is too old to resume); Stop here ends the request where it is.
The buttons ride on the "follow:<request>:keep|stop" callback (followbuttons.tap).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

MAX_TURNS = 30
NUDGE_AT = 5            # the 5th identical call in a row is refused once with a nudge
TURNS, LOOP = "turns", "loop"
CUT = "cut"             # a restart stopped it after it had changed something, and its session is gone (gate/carryon.py)
KEEP, STOP = "keep", "stop"
KEEP_LABEL, STOP_LABEL = "Keep going", "Stop here"

NUDGE = ("Not run: this is the same {tool} call with the same arguments {n} times in a row, and it will give "
         "the same result. Do something different, or finish with what you have and say what is missing. "
         "Making it again ends the run.")
STOP_REASON = "Stopped: the same {tool} call with the same arguments again after a nudge."
CONTINUE = {TURNS: "continue",
            CUT: "continue",
            LOOP: ("Keep going. Do not make the call you were repeating again; take another route, or finish "
                   "with what you have and say what is missing.")}


def _key(name: str, args: Any) -> str:
    try:
        return name + "\0" + json.dumps(args, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001
        return name + "\0" + repr(args)


def short(tool: str) -> str:
    return str(tool or "").split("__")[-1] or "tool"


class RepeatWatch:
    """The calls of one run, in order. see() says what to do with the next one: "" (no opinion),
    "nudge" (refuse it once, with NUDGE) or "stop" (refuse it and end the run)."""

    def __init__(self, nudge_at: int = NUDGE_AT) -> None:
        self.nudge_at = max(2, int(nudge_at))
        self.last = ""
        self.count = 0
        self.nudged = False
        self.stopped = ""          # the tool the run was stopped on

    def see(self, name: str, args: Any) -> str:
        key = _key(name, args)
        if key == self.last:
            self.count += 1
        else:
            self.last, self.count = key, 1
        if self.count < self.nudge_at:
            return ""
        if not self.nudged:
            self.nudged = True
            return "nudge"
        self.stopped = name
        return "stop"

    def hook_output(self, name: str, args: Any) -> Dict[str, Any]:
        """The PreToolUse hook's answer for this call ({} when it has none)."""
        seen = self.see(name, args)
        if not seen:
            return {}
        reason = (NUDGE if seen == "nudge" else STOP_REASON).format(tool=short(name), n=self.count)
        out: Dict[str, Any] = {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                      "permissionDecision": "deny",
                                                      "permissionDecisionReason": reason}}
        if seen == "stop":
            out.update({"continue_": False, "stopReason": reason})
        return out


def reason_of(result: Any, watch: Optional[RepeatWatch]) -> str:
    """Why the run ended early: LOOP when the watch stopped it, TURNS when the SDK says it ran out of
    turns, "" otherwise."""
    if watch is not None and watch.stopped:
        return LOOP
    if str(getattr(result, "subtype", "") or "") == "error_max_turns":
        return TURNS
    return ""


# ---------------------------------------------------------------------------------------------
# the card and the owner's answer
# ---------------------------------------------------------------------------------------------

def applies(req: Any, status: Dict[str, Any]) -> bool:
    """A request the owner can be asked about: an ordinary one, not a schedule's run, a follow-up's
    check, a goal's step, a feed or a prepared action (each of those reports through its own path)."""
    st = getattr(req, "status", None) or {}
    return bool(status.get("step_limit")) and not getattr(req, "schedule_id", None) and not any(
        st.get(k) for k in ("followup_id", "goal_event", "feed_source", "prepare"))


def headline(req: Any, reason: str) -> str:
    from . import cardtemplates, wording
    work = wording.work_name(getattr(req, "summary", "") or getattr(req, "original_message", "") or "")
    why = {LOOP: "same step repeated", CUT: "stopped after a change was made"}.get(reason, f"{MAX_TURNS} steps used")
    return cardtemplates.fill("step limit", {"work": work, "why": why}) or f"{KEEP_LABEL} on {work}"


def buttons(rid: int) -> list:
    return [[{"text": KEEP_LABEL, "callback_data": f"follow:{int(rid)}:{KEEP}"},
             {"text": STOP_LABEL, "callback_data": f"follow:{int(rid)}:{STOP}"}]]


def waiting(req: Any) -> bool:
    return getattr(req, "state", "") == "waiting" and bool((getattr(req, "status", None) or {}).get("step_limit"))


async def hold(manager: Any, req: Any, status: Dict[str, Any], session: Any = None) -> None:
    """The run stopped early: keep its session, leave the request waiting, and send the one card."""
    reason = str(status.get("step_limit") or TURNS)
    saved = dict(status)
    saved["ok"] = False
    saved["step_limit_at"] = time.time()
    manager.store.set_state(req.id, "waiting", status=saved, raw_output=status.get("raw"))
    manager.store.set_thread(req.chat_id, "idle")
    try:
        from .store import TASK_WAITING_OWNER
        manager.task_note(req, "request", "Stopped early; waiting on Keep going or Stop here.", state=TASK_WAITING_OWNER)
    except Exception:  # noqa: BLE001
        logger.debug("[steplimit] #%s task note failed", req.id, exc_info=True)
    if session is not None:
        try:
            session.typing_stop()
        except Exception:  # noqa: BLE001
            pass
    logger.info("[steplimit] #%s stopped early (%s); asking Keep going / Stop here", req.id, reason)
    await manager.send_to_approver(headline(req, reason), kind="approval", buttons=buttons(req.id), about=req,
                                   card_kind="step limit")


async def decide(manager: Any, req: Any, action: str) -> bool:
    """Keep going resumes the saved session; Stop here ends the request where it is."""
    fresh = manager.store.get_request(req.id) or req
    if not waiting(fresh):
        return False
    status = dict(fresh.status or {})
    reason = str(status.pop("step_limit", "") or TURNS)
    status.pop("step_limit_at", None)
    if action == STOP:
        status["stopped_at_step_limit"] = reason
        manager.store.set_state(fresh.id, "done", status=status)
        manager.task_note(fresh, "done", f"Stopped here at the owner's word: {fresh.summary}", state="open")
        logger.info("[steplimit] #%s stopped here", fresh.id)
        return True
    if action != KEEP:
        return False
    session_id = str(status.get("session_id") or "")
    saved_at = float(status.get("session_saved_at") or 0)
    from . import settings as _settings
    if saved_at and time.time() - saved_at > float(_settings.get("SESSION_MAX_AGE_HOURS")) * 3600:
        session_id = ""
    status["kept_going"] = int(status.get("kept_going") or 0) + 1
    manager.store.set_state(fresh.id, "approved", status=status)
    fresh = manager.store.get_request(fresh.id) or fresh
    logger.info("[steplimit] #%s keeps going (%s)", fresh.id, "same session" if session_id else "fresh run")
    asyncio.create_task(manager.execute(fresh, continuation=CONTINUE[reason] if session_id else "",
                                        resume_session=session_id))
    return True
