"""A request waits for the owner's yes only when he was asked for it, and nothing says it does unless that is so.

2026-12-23: a run held an agent start, ended with "waiting for his yes on its own card", and no card had been sent. The
request sat waiting, no surface could answer it, and ten minutes later another run repeated to him that it was waiting for
his yes. Two rules, both kept by code:

* at_run_end: every way a run ends goes through here. A request left waiting on a held call whose card never reached the
  outbox gets its card now; an agent start that needs no yes (workactions.own_launch) starts; a request with nothing left
  to wait for is done; one whose card cannot be sent stops waiting and he is told that, once.
* no_false_wait / refusal: a sentence saying something waits for his yes goes out only while a card or question that
  sentence can be about is open. A run's own message is sent back to it; anything else loses the sentence at the one place
  every message passes (manager._send).
"""
from __future__ import annotations

import functools
import logging
import re
import time
from typing import Any, Dict, List, Optional

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST

logger = logging.getLogger(__name__)


# ---- was he asked ------------------------------------------------------------------------------------------------

def asked(manager: Any, rid: int, since: float = 0.0) -> Optional[bool]:
    """Whether a message asking him about this request was handed to a channel since `since`: its row in the outbox, which
    is written before the send and names the request it asks about. None when nothing records that (no outbox)."""
    find = getattr(getattr(manager, "store", None), "asked_about", None)
    try:
        if not callable(find) or not manager._outbox_enabled():
            return None
        return bool(find(int(rid), float(since)))
    except Exception:  # noqa: BLE001 - unreadable: never a second card on a guess
        logger.warning("[yes] #%s could not read whether its card went out", rid, exc_info=True)
        return None


def _notes(manager: Any) -> Dict[int, bool]:
    """What this process saw of each request's last ask: True, handed to a channel; False, nothing was."""
    notes = getattr(manager, "_asks_sent", None)
    if notes is None:
        notes = manager._asks_sent = {}
    return notes


def note_sent(manager: Any, rid: int, since: float) -> None:
    """After a message asking him about a request was sent (manager.send_to_approver): whether it left a row. A send
    can end without one and without an error (a card refused by its own check, a message suppressed as a repeat)."""
    notes = _notes(manager)
    if len(notes) > 2000:
        notes.clear()
    notes[int(rid)] = asked(manager, rid, since) is not False


def notes_the_ask(send: Any) -> Any:
    """On manager.send_to_approver: a message that asks him about a request (`ask`) is noted as it ends (note_sent)."""
    @functools.wraps(send)
    async def noted(self: Any, text: str, **kwargs: Any) -> Any:
        since = time.time() - 1
        out = await send(self, text, **kwargs)
        if kwargs.get("ask"):
            note_sent(self, int(kwargs["ask"]), since)
        return out
    return noted


def checked_at_its_end(finish: Any) -> Any:
    """On manager.deliver_late_result: a run that outran its live timeout ends with the same check as any other."""
    @functools.wraps(finish)
    async def checked(self: Any, req: Any, status: Dict[str, Any]) -> Any:
        out = await finish(self, req, status)
        await at_run_end(self, req.id)
        return out
    return checked


def forget(manager: Any, rid: int) -> None:
    _notes(manager).pop(int(rid), None)


def _held_call(status: Dict[str, Any]) -> Dict[str, Any]:
    confirm = (status or {}).get("confirm")
    return confirm if isinstance(confirm, dict) and confirm.get("tool") else {}


def _open_messages(manager: Any, rid: int) -> List[Any]:
    """The messages this request's run held for his yes that he has not answered yet."""
    return [p for p in manager.store.pending()
            if int(((p.status or {}).get("held_message") or {}).get("for_request") or 0) == int(rid)]


async def at_run_end(manager: Any, rid: int) -> None:
    """The check every run ends with (manager.execute, manager.deliver_late_result). Never raises."""
    try:
        await _at_run_end(manager, int(rid))
    except Exception:  # noqa: BLE001 - the run's own end stands
        logger.exception("[yes] #%s could not check what it waits on", rid)


async def _at_run_end(manager: Any, rid: int) -> None:
    from . import steplimit
    req = manager.store.get_request(rid)
    if req is None or req.state not in ("waiting", "pending") or steplimit.waiting(req):
        return
    status = dict(req.status or {})
    call = _held_call(status)
    if req.state == "waiting":
        if _open_messages(manager, rid):
            return                      # each held message is a request of its own, asked with its own card
        if not call:
            # Its messages were all answered while it still ran: nothing is left to wait for.
            manager.store.set_state(rid, "done", status={**status, "ok": True})
            return
    elif not call or _notes(manager).get(rid) or _told_instead(req) or asked(manager, rid) is not False:
        return                          # a card sent at any time counts: one may since have been updated in place
    logger.warning("[yes] #%s was left waiting on %s with no card; asking now", rid, call.get("tool"))
    await manager.ask_confirmation(req, status)


def _told_instead(req: Any) -> bool:
    """Its card was refused and he was told so in words (gate/replynotice.py): it is not asked again."""
    from .replynotice import NOTICE_KEY
    return bool((req.status or {}).get(NOTICE_KEY))


async def ensure_card(manager: Any, rid: int, *, failed: bool = False) -> None:
    """After a held call was put to him (manager.ask_confirmation): when sending its card failed or left nothing on any
    channel, its card once more, laid out plainly; failing that, the request stops waiting and he is told what did not
    happen."""
    notes = _notes(manager)
    if not failed and notes.get(rid) is not False:
        notes[rid] = True
        return
    req = manager.store.get_request(rid)
    if req is None or req.state != "pending" or not _held_call(req.status or {}) or _told_instead(req):
        return
    if failed and notes.get(rid):
        return                          # the card itself went out; something after it failed
    logger.warning("[yes] #%s its card never went out; sending it again", rid)
    from . import askcard
    notes.pop(rid, None)
    try:
        await manager.send_to_approver(await askcard.held_card(manager, req, _held_call(req.status)), kind="approval",
                                       ask=rid, exact=True)
        notes.setdefault(rid, True)
    except Exception:  # noqa: BLE001
        notes[rid] = False
        logger.warning("[yes] #%s its card could not be sent", rid, exc_info=True)
    req = manager.store.get_request(rid)
    if notes.get(rid) or req is None or req.state != "pending" or _told_instead(req):
        return
    error = "its card could not be sent, so nothing was done"
    manager.store.set_state(rid, "failed", status={**(req.status or {}), "ok": False, "error": error})
    manager.store.set_thread(req.chat_id, "idle")
    from . import wording
    await manager.send_to_approver(f"{wording.plain_title(manager.store, req)}: {error}.",
                                   failure=manager.store.get_request(rid))


# ---- what a message may say --------------------------------------------------------------------------------------

_HIS = rf"(?:your|his|{re.escape(_OWNER_FIRST)}(?:'|’)s)"
_YES = r"(?:yes|ok(?:ay)?|approval|go-ahead|sign-?off|tap)"
# Said of something now: it waits. Taken out wherever it is false.
_CLAIM = re.compile(
    rf"\b(?:waiting|waits?|held|holding|on\s+hold|parked|paused|pending|sitting)\b[^.!?\n]{{0,60}}?\b{_HIS}\s+{_YES}\b"
    rf"|\b(?:until|before)\s+(?:I\s+(?:have|get)\s+)?{_HIS}\s+{_YES}\b", re.I)
# Says a yes is needed: a rule as often as a claim, so it only sends a run's own message back to it.
_NEEDS = re.compile(rf"\b(?:needs?|without)\s+{_HIS}\s+{_YES}\b|\b{_HIS}\s+{_YES}\s+is\s+(?:still\s+)?(?:needed|required)\b",
                    re.I)
# How things work in general, or what would happen: never a claim that something waits now.
_GENERAL = re.compile(r"\b(?:anything|whatever|everything|whenever|always|if|when|would|any|each|every)\b", re.I)
_QUOTED = re.compile(r"<\s*blockquote\b.*?<\s*/\s*blockquote\s*>", re.I | re.S)
_SENTENCE = re.compile(r"[^.!?\n]*(?:[.!?](?![\s<]|$)[^.!?\n]*)*[.!?]?", re.S)
_WORD = re.compile(r"[^\W\d_]{4,}")
# Words that name no particular work. The claim's own words ("held for your approval") are taken out before.
_COMMON = frozenset("""waiting approval before until still anything nothing something everything starts start started agent
there which about their would needs need ready message request please that this what when then them they will with from have
been being just also only into over once here your his card cards sent send goes held hold open step steps work task done
make made more some several both others these those each every cards asks asked question questions two three other it's its the and for""".split())
NOTHING_WAITS = "Nothing here is waiting for your yes."


def claims(text: str, *, needs: bool = False) -> List[str]:
    """The sentences that say something waits for his yes (with `needs`, that his yes is needed too). Quoted words are
    someone else's and are not read; a question or a general statement claims nothing."""
    body = _QUOTED.sub("\n", str(text or ""))
    out = []
    for sentence in (s.strip() for s in _SENTENCE.findall(body)):
        found = _CLAIM.search(sentence) or (_NEEDS.search(sentence) if needs else None)
        if found and not sentence.endswith("?") and not _GENERAL.search(sentence[:found.start()]):
            out.append(sentence)
    return out


def _words(*texts: Any) -> set:
    return {w.lower() for t in texts for w in _WORD.findall(str(t or ""))} - _COMMON


def _open_asks(manager: Any) -> List[Any]:
    """Everything that is in front of him for an answer now: a held call or message, a question, an offer, a run at its
    step limit. A request left waiting with nothing sent is not one."""
    from . import goals, steplimit, suggestions
    store = manager.store
    out = list(store.pending())
    for state in (suggestions.SUGGESTED, goals.PROPOSED_STATE, goals.ASKED_STATE):
        out += store.requests_in_state(state)
    return out + [r for r in store.requests_in_state("waiting") if steplimit.waiting(r) or _open_messages(manager, r.id)]


def _about(manager: Any, sentence: str, rid: int) -> bool:
    """Whether a card or question this sentence can be about is open, or is about to be sent by the run that says it."""
    store = manager.store
    own = store.get_request(int(rid)) if rid else None
    if own is not None:
        st = own.status or {}
        if own.state in ("running", "approved") and (_held_call(st) or st.get("deferred")):
            return True                 # the run's own held call: its card goes as the run ends (at_run_end)
        if (st.get("code") or {}).get("state") == "running":
            return True                 # a code change under way: its merge card follows
    task = store.task_id_for_request(int(rid)) if rid else None
    parent = int(((own.status or {}) if own is not None else {}).get("action_parent_id") or 0)
    said = _words(_NEEDS.sub(" ", _CLAIM.sub(" ", sentence)))
    for req in _open_asks(manager):
        st = req.status or {}
        held = st.get("held_message") or {}
        if rid and (req.id in (int(rid), parent) or int(held.get("for_request") or 0) in (int(rid), parent or int(rid))
                    or (task and store.task_id_for_request(req.id) == task)):
            return True
        args = (_held_call(st).get("args") or {})
        if not said or said & _words(req.summary, req.original_message, held.get("label"), args.get("brief"),
                                     args.get("summary"), args.get("subject"), args.get("title")):
            return True
    for schedule in store.schedules(["proposed"]):
        if "schedule" in sentence.lower() or said & _words(schedule.title):
            return True
    return False


def false_claims(manager: Any, text: str, rid: int = 0, *, needs: bool = False) -> List[str]:
    """The sentences that say something waits for his yes when no card or question for it is open. Anything unreadable
    counts as true: a sentence is taken out only on what the record shows."""
    found = claims(text, needs=needs)
    if not found:
        return []
    try:
        return [s for s in found if not _about(manager, s, int(rid or 0))]
    except Exception:  # noqa: BLE001
        logger.warning("[yes] could not check what waits for his yes", exc_info=True)
        return []


def no_false_wait(manager: Any, text: str, rid: int = 0) -> str:
    """The message without its false claims. One that said nothing else says that nothing is waiting, never silence."""
    false = false_claims(manager, text, rid)
    if not false:
        return text
    out = text
    for sentence in false:
        out = out.replace(sentence, "", 1)
    logger.warning("[yes] #%s a message said something waits for his yes and no card is open: %r", rid or "?", false)
    lines = [ln for ln in out.split("\n") if ln.strip() not in ("•", "*", "-")]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(re.sub(r"[ \t]{2,}", " ", ln).rstrip() for ln in lines)).strip()
    return out if re.search(r"\w", re.sub(r"<[^>]+>", "", out)) else NOTHING_WAITS


_SENT_BACK: Dict[int, int] = {}
MAX_SENT_BACK = 2


def refusal(manager: Any, text: str, rid: int) -> str:
    """What a run is told when its message says something waits for his yes and nothing does; "" when the message is true,
    or was sent back twice already (the false sentence is then taken out as it is sent)."""
    if not false_claims(manager, text, rid, needs=True) or _SENT_BACK.get(int(rid), 0) >= MAX_SENT_BACK:
        return ""
    if len(_SENT_BACK) > 500:
        _SENT_BACK.clear()
    _SENT_BACK[int(rid)] = _SENT_BACK.get(int(rid), 0) + 1
    return ("Not sent. This says something is waiting for his yes, and no card for it is open: he was never asked. Say what "
            "is true instead: it has started, it is done, or it has not started and why. If a step really needs his yes, "
            "make that call and its card goes to him.")
