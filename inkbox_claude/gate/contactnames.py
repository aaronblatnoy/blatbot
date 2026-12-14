"""Names from Apple Contacts: who Blatbot is talking to, as the owner's phone calls them.

The owner's rule (2026-12-10): a person is named as his phone's contacts name them.

His iPhone contacts are the same Apple Contacts as the Mac's (iCloud), so the Mac is the source: the Mac link
(macmessages.op_names) is asked which contact owns the handles Blatbot has actually seen, and answers with the
contact's display name and which of those handles it owns. Nothing else leaves the address book.

What it looks up. Only handles already on a person Blatbot knows (someone who wrote to it, or who appears in a chat
it reads): an email, a phone number, a Telegram id. For a Telegram id the phone number is asked of the owner's own
Telegram account (tgread.phones_for), and only when it shows one for that user. Never the whole address book, and
never a match on a similar-looking name. A person met only in a patient-data chat is not looked up at all.

What it keeps, on the person: the Contacts name, the handles it matched and when (persons.contact_*). No notes,
addresses, birthdays or photos.

Which name shows (store.apply_contact_name): a name the owner set by hand, else the Contacts name, else the name the
platform or the person gave. The other names stay as alternates so search finds them.

One contact owning several handles Blatbot knows (an iMessage number and an email, a Telegram account) links those
people into one (store.link_by_contact): rows are marked, never deleted, every link is recorded and can be undone, and
it is done only when it raises nobody's access (everyone involved holds the same roles, or only roles that grant
nothing). Being in Contacts never changes a role.

When. A handle Blatbot has not asked about yet is looked up as soon as it appears (nudge), and everyone known is asked
again a few times a day (loop). If the Mac is asleep or its link is down the last names stay and it tries again in
fifteen minutes; nothing is said to anyone.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import heardnames, macmessages
from .macfiles import _PHI

logger = logging.getLogger(__name__)

STATE_KEY = "contact_names_state"


def every_s() -> float:
    """How often everyone known is asked about again (default 6 hours: four times a day)."""
    return max(600.0, float(os.environ.get("CONTACT_NAMES_EVERY_H") or 6) * 3600)


RETRY_S = 900.0
CHECK_S = 60.0


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def phi_flagged(row: Dict[str, Any]) -> bool:
    """A handle on a person met in a patient-data chat (or one whose record names one) is never looked up."""
    parts = [row.get("display") or "", row.get("source") or "", *[str(p) for p in row.get("met_in") or []]]
    return any(_PHI.search(_clean(p).lower()) for p in parts if p)


def query_handle(kind: str, value: str) -> str:
    """The string the Mac is asked about, or "" when this kind cannot be (a Telegram id is not a phone)."""
    if kind == "email":
        v = str(value or "").strip().lower()
        return v if "@" in v else ""
    if kind == "phone":
        return macmessages.e164(value)
    return ""


def gather(store: Any) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    """({query handle: {"persons": {ids}, "keys": {"kind:value"}}}, {telegram id: person id}).
    Only handles on a person Blatbot knows; patient-data people and the owner are left out."""
    queries: Dict[str, Dict[str, Any]] = {}
    telegram: Dict[str, str] = {}
    for row in store.contact_name_handles():
        if phi_flagged(row):
            continue
        key = f"{row['kind']}:{row['value']}"
        if row["kind"] == "telegram":
            telegram[row["value"]] = row["person_id"]
            continue
        q = query_handle(row["kind"], row["value"])
        if q:
            ent = queries.setdefault(q, {"persons": set(), "keys": set()})
            ent["persons"].add(row["person_id"])
            ent["keys"].add(key)
    return queries, telegram


def load_state(store: Any) -> Dict[str, Any]:
    try:
        return json.loads(store.settings().get(STATE_KEY) or "{}")
    except ValueError:
        return {}


def save_state(store: Any, state: Dict[str, Any]) -> None:
    try:
        store.set_setting(STATE_KEY, json.dumps(state))
    except Exception:
        logger.debug("[contactnames] could not save state", exc_info=True)


def _ask_mac(handles: List[str]) -> Optional[List[Dict[str, Any]]]:
    res = macmessages.request("names", {"handles": handles})
    if not res.get("ok") or not isinstance(res.get("matches"), list):
        logger.info("[contactnames] Mac contacts unavailable: %s", str(res.get("reason") or "")[:160])
        return None
    return [m for m in res["matches"] if isinstance(m, dict)]


async def lookup(store: Any, *, ask: Optional[Callable[[List[str]], Optional[List[Dict[str, Any]]]]] = None,
                 telegram_phones: Optional[Callable[[List[str]], Any]] = None,
                 now: Optional[float] = None, link: bool = True) -> Dict[str, Any]:
    """One pass: ask the Mac about every handle on a known person, name the people it answers for and
    link the ones one contact owns several of. Returns what happened ({"ok": False} when the Mac could not
    answer, with nothing changed)."""
    from . import tgread
    now = float(now) if now is not None else time.time()
    queries, telegram = gather(store)
    phone_of: Dict[str, str] = {}
    if telegram:
        getter = telegram_phones or tgread.phones_for
        try:
            phone_of = dict(await getter(sorted(telegram)) or {})
        except Exception:
            logger.debug("[contactnames] telegram phones failed", exc_info=True)
    for tg_id, phone in phone_of.items():
        q = macmessages.e164(f"+{re.sub(r'[^0-9]', '', str(phone))}")
        if q and tg_id in telegram:
            ent = queries.setdefault(q, {"persons": set(), "keys": set()})
            ent["persons"].add(telegram[tg_id])
            ent["keys"].add(f"telegram:{tg_id}")
    # Group senders who are nobody Blatbot has a record for (heardnames.py): asked about with the rest.
    heard = [h for h in heardnames.numbers(store) if macmessages.match_key(h)]
    for h in heard:
        queries.setdefault(macmessages.match_key(h), {"persons": set(), "keys": set()})
    if not queries:
        return {"ok": True, "asked": 0, "named": 0, "linked": 0}
    handles = sorted(queries)
    answer = await asyncio.to_thread(ask or _ask_mac, handles)
    if answer is None:
        return {"ok": False, "asked": len(handles), "named": 0, "linked": 0}
    named, linked = 0, 0
    seen_persons: set = set()
    heard_names: Dict[str, str] = {}
    for match in answer:
        name = _clean(match.get("name"))
        got = [macmessages.match_key(h) for h in match.get("handles") or []]
        for k in got:
            if name and k in heard:
                heard_names[k] = name
        persons: set = set()
        keys: List[str] = []
        for k in got:
            ent = queries.get(k)
            if ent:
                persons |= ent["persons"]
                keys += sorted(ent["keys"])
        if not name or not persons:
            continue
        for pid in persons:
            res = store.apply_contact_name(pid, name, sorted(set(keys)), at=now)
            if pid not in seen_persons:
                named += 1
                seen_persons.add(pid)
            if res.get("changed"):
                logger.info("[contactnames] a person is now named from Contacts")
        if link and len(persons) > 1:
            try:
                res = store.link_by_contact(sorted(persons), sorted(set(keys)))
                linked += len(res.get("linked") or [])
            except Exception:
                logger.exception("[contactnames] linking failed")
    if heard:
        try:
            heardnames.apply(store, heard, heard_names)
        except Exception:
            logger.exception("[contactnames] could not keep the names of group senders")
    return {"ok": True, "asked": len(handles), "named": named, "linked": linked,
            "handles": handles, "heard_named": len(heard_names)}


async def run_once(manager: Any, *, force: bool = False) -> Optional[Dict[str, Any]]:
    """Look up if a handle is new, or the slow schedule is due, or `force`. Never raises."""
    store = manager.store
    state = load_state(store)
    now = time.time()
    try:
        queries, telegram = gather(store)
    except Exception:
        logger.exception("[contactnames] could not read the people")
        return None
    try:
        heardnames.seed(store)
        heard = heardnames.numbers(store)
    except Exception:
        logger.exception("[contactnames] could not read the group senders")
        heard = []
    current = sorted(set(queries) | {f"telegram:{t}" for t in telegram} | {f"heard:{h}" for h in heard})
    looked = set(state.get("looked") or [])
    fresh = [h for h in current if h not in looked]
    due = now - float(state.get("last_ok") or 0) >= every_s()
    if not (force or fresh or due):
        return None
    if now < float(state.get("retry_at") or 0) and not force:
        return None
    try:
        res = await lookup(store, now=now)
    except Exception:
        logger.exception("[contactnames] lookup failed")
        res = {"ok": False}
    if res.get("ok"):
        save_state(store, {**state, "last_ok": now, "retry_at": 0,
                           "looked": sorted(looked | set(current)), "named": res.get("named", 0)})
        if res.get("named") or res.get("linked"):
            logger.info("[contactnames] %s person(s) named from Contacts, %s linked", res["named"], res["linked"])
    else:
        save_state(store, {**state, "retry_at": now + RETRY_S})
    return res


_nudge_task: Optional[asyncio.Task] = None


def nudge(manager: Any) -> None:
    """A new handle just appeared: look it up soon, not on the next schedule. Never raises."""
    global _nudge_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _nudge_task is not None and not _nudge_task.done():
        return

    async def _later() -> None:
        await asyncio.sleep(5)
        await run_once(manager)

    _nudge_task = loop.create_task(_later())


async def loop(manager: Any) -> None:
    await asyncio.sleep(90)
    while True:
        try:
            await run_once(manager)
        except Exception:
            logger.exception("[contactnames] pass failed")
        await asyncio.sleep(CHECK_S)
