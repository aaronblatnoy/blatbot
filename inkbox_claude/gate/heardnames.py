"""Names for people heard in a group chat who are nobody Blatbot has a record for.

A WhatsApp (or iMessage or SMS) group message names its sender only by phone number. When the room's
mode keeps Blatbot quiet, the message is kept as "<number>: <words>" (gateway._overhear_group_text) and
the sender never becomes a person, so the Apple Contacts lookup (contactnames.py), which asks only about
handles on a person, never asked who owns that number: the brain's list showed "Someone".

Here every group sender's number is kept (nothing else: no words, no chat key), with two names when
they are known:
  apple     the Apple Contacts name the Mac link answered for that number (contactnames.lookup asks
            about these numbers with the rest, a few times a day and as soon as a new one is heard);
  platform  the name the messaging service's own contact book holds for that number (Inkbox's contact
            for it, when the event resolved one). A WhatsApp event carries no name the sender set on
            WhatsApp; only the number.
A number is shown by `name()`: the Apple Contacts name first, then the platform name, else "" (never
the number). A sender heard only in a group whose name may concern patient data is never kept, so it is
never looked up.

Senders already stored before this existed are gathered once from the stored messages themselves
(`seed`), inside the next Contacts pass; old rows are then named when they are read.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

KEY = "contact_names_heard"
MAX_SENDERS = 5000
_NATIVE_FROM = re.compile(r"\[inkbox:group_[a-z]+\b[^\]\n]*?\bfrom=(\+?[0-9][0-9 ()+.-]{5,20}[0-9])")
_OVERHEARD = re.compile(r"^(\+?[0-9][0-9 ()+.-]{5,20}[0-9]):\s")


def phone(value: Any) -> str:
    """A sender as +<digits>, or "" when it is not a phone number (a name, an address, an id)."""
    from .macmessages import e164
    s = " ".join(str(value or "").split())
    if not s or re.search(r"[^\W\d_]", s) or "@" in s:
        return ""
    return e164(s)


def _key(value: Any) -> str:
    """The number as two writings of it compare (the last ten digits, as the people store does)."""
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[-10:] if len(digits) >= 10 else digits


def _phi(*texts: Any) -> bool:
    from .macfiles import _PHI
    return any(_PHI.search(" ".join(str(t or "").split()).lower()) for t in texts if t)


_cache: Dict[int, Any] = {}
CACHE_S = 5.0


def load(store: Any, *, fresh: bool = True) -> Dict[str, Any]:
    """The kept senders. fresh=False may answer from a copy read in the last few seconds (a list naming
    many rows reads the setting once)."""
    if store is None:
        return {}
    if not fresh:
        hit = _cache.get(id(store))
        if hit and hit[0] is store and time.monotonic() - hit[1] < CACHE_S:
            return hit[2]
        state = load(store)
        _cache[id(store)] = (store, time.monotonic(), state)
        return state
    try:
        with store._lock:
            row = store._db.execute("SELECT value FROM settings WHERE name=?", (KEY,)).fetchone()
        return json.loads(row["value"]) if row and row["value"] else {}
    except Exception:  # noqa: BLE001 - a missing table or a bad value is "nothing known yet"
        return {}


def save(store: Any, state: Dict[str, Any]) -> None:
    _cache.pop(id(store), None)
    try:
        store.set_setting(KEY, json.dumps(state, sort_keys=True))
    except Exception:  # noqa: BLE001
        logger.debug("[heardnames] could not save", exc_info=True)


def note(store: Any, sender: Any, *, title: str = "", chat_id: str = "", platform_name: str = "") -> bool:
    """Keep a group sender's number (and the platform's name for it). True when the number is new, so the
    caller can ask Contacts about it soon. Never raises."""
    try:
        num = phone(sender)
        if not num or store is None or _phi(title, chat_id):
            return False
        state = load(store)
        senders = state.setdefault("senders", {})
        ent = senders.get(num)
        plat = " ".join(str(platform_name or "").split())
        plat = plat if re.search(r"[^\W\d_]", plat) and not _phi(plat) else ""
        fresh = ent is None
        if not fresh and (not plat or ent.get("platform") == plat):
            return False
        if ent is None and len(senders) >= MAX_SENDERS:
            return False
        ent = dict(ent or {"apple": ""})
        if plat:
            ent["platform"] = plat
        senders[num] = ent
        save(store, state)
        return fresh
    except Exception:  # noqa: BLE001 - naming is a nicety; the message is handled the same
        logger.debug("[heardnames] note failed", exc_info=True)
        return False


def sender_of(text: Any, role: Any = "") -> str:
    """The phone number a stored group message names as its sender, or ""."""
    raw = str(text or "")
    m = _NATIVE_FROM.search(raw[:2000])
    if m:
        return phone(m.group(1))
    if str(role or "") == "overheard":
        m = _OVERHEARD.match(raw)
        if m:
            return phone(m.group(1))
    return ""


def seed(store: Any, titles: Optional[Dict[str, str]] = None) -> int:
    """Once: keep the numbers of every group sender already in the stored messages. Returns how many."""
    state = load(store)
    if state.get("seeded"):
        return 0
    with store._lock:
        rows = store._db.execute(
            "SELECT chat_id, text, role FROM messages WHERE kind='inbound' AND "
            "(role='overheard' OR text LIKE '[inkbox:group_%')").fetchall()
    if titles is None:
        try:
            titles = {g["chat_id"]: g.get("title") or "" for g in store.known_group_chats()}
        except Exception:  # noqa: BLE001
            titles = {}
    senders = state.setdefault("senders", {})
    added = 0
    for r in rows:
        chat = str(r["chat_id"] or "")
        num = sender_of(r["text"], r["role"])
        if not num or num in senders or _phi(titles.get(chat, ""), chat) or len(senders) >= MAX_SENDERS:
            continue
        senders[num] = {"apple": ""}
        added += 1
    state["seeded"] = True
    save(store, state)
    return added


def numbers(store: Any) -> List[str]:
    return sorted((load(store).get("senders") or {}).keys())


def apply(store: Any, asked: Iterable[str], answered: Dict[str, str]) -> int:
    """After a Contacts pass that answered: each asked number gets the name it was answered with, or none
    (a contact renamed or removed stops showing). Returns how many numbers now have an Apple name."""
    state = load(store)
    senders = state.setdefault("senders", {})
    asked = [a for a in asked if a in senders]
    for num in asked:
        senders[num]["apple"] = " ".join(str(answered.get(num) or "").split())
    state["asked"] = sorted(set(state.get("asked") or []) | set(asked))
    save(store, state)
    return sum(1 for v in senders.values() if v.get("apple"))


def name(store: Any, value: Any) -> str:
    """The name a group sender's number is known by: Apple Contacts, then the platform's contact book;
    "" when neither knows it. Never the number."""
    num = phone(value)
    if not num:
        return ""
    senders = load(store, fresh=False).get("senders") or {}
    ent = senders.get(num)
    if ent is None:
        want = _key(num)
        ent = next((v for k, v in senders.items() if _key(k) == want), None)
    if not ent:
        return ""
    for n in (ent.get("apple"), ent.get("platform")):
        n = " ".join(str(n or "").split())
        if n and re.search(r"[^\W\d_]", n):
            return n
    return ""
