"""One message that asks for several things gives one result card.

The owner, 2027-01-01, about two cards seven seconds apart for one message a teammate had sent him, with the same
original on both and nearly the same words under it. Each thing a message asks for is its own task and its own run
(gate/asks.py), which is right: they are different work. But each run told him its ending on a card of its own, so a
message with three asks came back as three.

So the runs made from one message know each other (the mark's `parts`: every task's key). An ending that is only told to
him (a result, or that it could not be done) is kept on its request until the others have ended too, and then all of
them go on one card: the message once, then one labelled line for each thing it asked, and under it what came of it
(readycard.joined_text). An ending that is an approval keeps its own card, with its own buttons: one task a card.

Nothing waits for good: a run that never started, or is still going WAIT_S after the first ending, is not waited for
(`sweep`, every few minutes and after a restart); what it finds then comes on its own.

Nothing is lost or said twice: an ending is marked as going before its card is sent and as sent only after. A card that
reached the outbox is the outbox's to deliver, whatever the sender was told, so it is never made again; one that did not
(a failure, a restart in between) is made again by the sweep.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

WAITS = "ending_kept"           # prepare status: {"at", "as": RESULT or NOT_DONE, "why", "going", "sent"}
RESULT, NOT_DONE = "result", "not done"
WAIT_S = 20 * 60.0
GOING_S = 5 * 60.0              # a card marked as going for this long was cut off
LOOK_BACK_S = 2 * 86400.0
GOING = ("approved", "running")


def _prepared(req: Any) -> Dict[str, Any]:
    return dict((getattr(req, "status", None) or {}).get("prepare") or {})


def parts_of(req: Any) -> List[str]:
    """The keys of every task made from this request's message, its own among them ([] when it is the only one)."""
    mark = _prepared(req).get("arrive") or {}
    parts = [str(x) for x in mark.get("parts") or []]
    return parts if len(parts) > 1 and str(mark.get("ref") or "") in parts else []


def _rows(store: Any, needle: str, now: float) -> List[Any]:
    from . import suggestions
    found = suggestions._rows(store, "SELECT id FROM requests WHERE updated_at>? AND status_json LIKE ? ORDER BY id",
                              (now - LOOK_BACK_S, f"%{needle}%"))
    return [r for r in (store.get_request(int(row["id"])) for row in found) if r is not None]


def members(store: Any, parts: List[str], now: Optional[float] = None) -> Dict[str, List[Any]]:
    """Every request of each task, by the task's key, oldest first (work asked for again has a newer one)."""
    import json
    out: Dict[str, List[Any]] = {}
    for req in _rows(store, json.dumps(parts[0])[1:-1], time.time() if now is None else now):
        ref = str((_prepared(req).get("arrive") or {}).get("ref") or "")
        if ref in parts and parts_of(req) == parts:
            out.setdefault(ref, []).append(req)
    return out


def _in_outbox(store: Any, req: Any, since: float) -> bool:
    """A card for this ending is in the outbox and was not given up on: it is delivered from there."""
    from . import suggestions
    for key in ("ready_result", "not_done"):
        for tail in (",", "}"):
            if suggestions._rows(store, "SELECT id FROM outbox WHERE created_at>=? AND status NOT IN ('failed', 'abandoned') "
                                        "AND meta_json LIKE ? LIMIT 1", (since - 1, f'%"{key}": {int(req.id)}{tail}%')):
                return True
    return False


def _ended(store: Any, ref: str, req: Any) -> bool:
    """This task has nothing more to say: its run ended, or it was recorded without one."""
    if req is not None:
        return str(req.state) not in GOING
    from . import suggestions
    suggestions._ensure(store)
    row = suggestions._rows(store, "SELECT outcome FROM suggestion_items WHERE key=?", (ref[:500],))
    return bool(row and str(row[0].get("outcome") or ""))


def _kept(req: Any) -> Dict[str, Any]:
    got = _prepared(req).get(WAITS)
    return got if isinstance(got, dict) else {}


def _keep(store: Any, req: Any, value: Dict[str, Any]) -> None:
    fresh = store.get_request(int(req.id)) or req
    p = _prepared(fresh)
    p[WAITS] = value
    store.put_status(int(req.id), "prepare", p)


async def hold(manager: Any, req: Any, how: str, *, why: str = "") -> bool:
    """Keep this ending for the one card of its message. False when its message asked one thing only, or its card is
    being sent now: the caller then sends as it always did."""
    store = getattr(manager, "store", None)
    fresh = store.get_request(int(req.id)) or req if store is not None else req
    parts = parts_of(fresh)
    if not parts or _kept(fresh).get("sent") or _kept(fresh).get("going"):
        return False
    _keep(store, fresh, {"at": time.time(), "as": how, "why": str(why or "")})
    logger.info("[ready] #%s ended (%s); its message asked %d things, one card for all", req.id, how, len(parts))
    await settle(manager, parts, ending=int(req.id))
    return True


async def settle(manager: Any, parts: List[str], *, force: bool = False, ending: int = 0) -> bool:
    """Send the one card when every task of the message has ended (`force`: whatever has). True when it went.
    `ending`: the request that is ending now, whatever its state still says."""
    from . import readycard
    store = manager.store
    found = members(store, parts)
    now = time.time()

    def over(req: Any) -> bool:
        return int(req.id) == ending or str(req.state) not in GOING

    def open_(req: Any) -> bool:
        kept = _kept(req)
        return bool(kept) and not kept.get("sent") and over(req) and now - float(kept.get("going") or 0) > GOING_S
    waiting = []
    for ref in parts:
        mine = [r for r in found.get(ref, []) if open_(r)]
        for old in mine[:-1]:
            _keep(store, old, {**_kept(old), "sent": now})      # the same work was done again since: its newer ending goes
        waiting += mine[-1:]
    if not waiting:
        return False
    if not force and not all(over(found[ref][-1]) if found.get(ref) else _ended(store, ref, None) for ref in parts):
        return False
    first = waiting[0]
    was_going = float(_kept(first).get("going") or 0)
    if was_going and _in_outbox(store, first, was_going):
        # Cut off after its card was written down: it is the outbox's to deliver.
        for req in waiting:
            _keep(store, req, {**_kept(req), "sent": now})
        return False
    # No await between reading them and this: of two runs that end together, one sends.
    for req in waiting:
        _keep(store, req, {**_kept(req), "going": now})
    try:
        await readycard.send_joined(manager, [store.get_request(int(r.id)) or r for r in waiting])
        went = True
    except Exception as exc:  # noqa: BLE001 - kept, and tried again by the sweep
        went = _in_outbox(store, first, now)
        logger.warning("[ready] the one card of %d endings: %s (%s)", len(waiting),
                       "its delivery was not confirmed; the outbox has it" if went else "could not be sent",
                       type(exc).__name__)
    for req in waiting:
        kept = {k: v for k, v in _kept(store.get_request(int(req.id)) or req).items() if k != "going"}
        _keep(store, req, {**kept, "sent": time.time()} if went else kept)
    if went:
        logger.info("[ready] one card for %d of the %d things one message asked", len(waiting), len(parts))
    return went


async def sweep(manager: Any, now: Optional[float] = None) -> int:
    """Endings kept longer than WAIT_S go with whatever else has ended. Returns how many cards went."""
    now = time.time() if now is None else now
    sent, seen = 0, set()
    for req in _rows(manager.store, f'"{WAITS}"', now):
        kept, parts = _kept(req), tuple(parts_of(req))
        if not kept or kept.get("sent") or not parts or parts in seen:
            continue
        if now - float(kept.get("at") or 0) < WAIT_S:
            continue
        seen.add(parts)
        sent += await settle(manager, list(parts), force=True)
    return sent
