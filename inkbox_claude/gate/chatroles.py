"""A role bound to a group chat: everyone in the chat holds the role for as long as they are in it.

The owner's rule (2026-12-15): if someone is in a group chat bound to a role, they hold that role and read that chat's
stored contents. A binding is the owner's own setting (the console's Roles page, or the chat-settings confirm card),
stored with the roles (Store.role_chat_bindings), never in code. The locked owner role can never be bound, and no chat
gives a role unless the owner bound it: being in a team's chat gives nothing by itself.

Who is in a bound chat:

  the owner's own account   the account ledger's sweep (accountledger.py) reads each bound chat's member list through
                            the owner's own Telegram account (read-only) every sweep and keeps it in
                            account-ledger.json under "bound": {chat: {"ids", "names", "at", "title"}}. "at" moves only
                            when a read succeeds.
  the bot's own view        a sender the bot hears in a bound chat (Store.note_chat_seen) is added when they spoke after
                            the last good read, so someone who joined since is not left out until the next sweep. It
                            never removes anyone, and the next good read settles them: someone who left by then is gone.

Fails closed: a list older than STALE_S (one hour, twelve five-minute sweeps) counts as no list, so a refresh that
keeps failing gives nobody the hold (the bot's view only adds to a list that is still good). A person the lists
cannot place gets nothing, and the owner and the bot never hold a role this way.

The hold is worked out from membership, never written into the person's role text, so leaving takes it away with no
cleanup, and a role given by hand is separate and stays. Everything that asks which roles a person holds sees it
(Store.held_role_names, Store.resolve_handles, Store.list_people / get_person "chat_roles").

Dry run on the live store, read-only (nothing is bound or written):
  python -m inkbox_claude.gate.chatroles --chat <telegram chat id> --role <role name>
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

STALE_S = 3600.0        # a member list kept this long after its last good read, then nobody
SECTION = "bound"       # account-ledger.json's section for bound chats' member lists

_lock = threading.Lock()
_cache: Dict[str, Any] = {"key": None, "lists": {}}


def norm_chat(chat: Any) -> str:
    """A bound chat as stored: its Telegram chat id as text ("-100123", "-5551234"). A gateway chat key
    ("tg:-5551234") is taken too. "" for anything that is not a Telegram group id."""
    s = str(chat or "").strip()
    if s.lower().startswith("tg:"):
        s = s[3:]
    if not s.startswith("-") or not s[1:].isdigit():
        return ""
    return str(int(s))


def chat_key(chat: str) -> str:
    """The gateway's chat key for a bound chat (what its stored messages carry)."""
    return f"tg:{norm_chat(chat)}"


def ledger_path() -> Path:
    from ..config import state_dir
    return state_dir() / "account-ledger.json"


def _stamp(p: Path) -> Tuple[int, int]:
    try:
        st = p.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return 0, -1


def raw_lists(path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """chat -> {"ids": set of Telegram ids (text), "names": {id: name}, "at", "title"}, as the last sweeps wrote them,
    stale or not. A missing or unreadable file gives {} (nobody)."""
    p = path or ledger_path()
    key = (str(p), _stamp(p))
    with _lock:
        if _cache["key"] == key:
            return _cache["lists"]
    out: Dict[str, Dict[str, Any]] = {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    section = data.get(SECTION) if isinstance(data, dict) else None
    for chat, v in (section if isinstance(section, dict) else {}).items():
        c = norm_chat(chat)
        if not c or not isinstance(v, dict):
            continue
        try:
            at = float(v.get("at") or 0)
        except (TypeError, ValueError):
            continue
        ids = {str(i).strip() for i in v.get("ids") or [] if str(i).strip().isdigit()}
        names = {str(k): str(n) for k, n in (v.get("names") or {}).items()} if isinstance(v.get("names"), dict) else {}
        out[c] = {"ids": ids, "names": names, "at": at, "title": str(v.get("title") or "")}
    with _lock:
        _cache.update(key=key, lists=out)
    return out


def fresh(entry: Optional[Dict[str, Any]], now: Optional[float] = None) -> bool:
    """A list is good for STALE_S after its last good read (a clock that went backwards counts as stale)."""
    if not entry:
        return False
    now = time.time() if now is None else now
    age = now - float(entry.get("at") or 0)
    return 0 <= age <= STALE_S


def members(chat: str, lists: Dict[str, Dict[str, Any]], seen: Dict[str, Dict[str, float]],
            now: Optional[float] = None, exclude: Iterable[str] = ()) -> Set[str]:
    """Who is in one bound chat now: the last good list, plus anyone the bot heard there after it was read. A stale
    or missing list is nobody, whatever the bot heard (fails closed)."""
    c = norm_chat(chat)
    entry = lists.get(c)
    if not fresh(entry, now):
        return set()
    out = set(entry["ids"])
    for tg, at in (seen.get(c) or {}).items():
        try:
            if float(at) > float(entry["at"]):
                out.add(str(tg))
        except (TypeError, ValueError):
            continue
    return out - {str(x) for x in exclude if str(x)}


def holds(bindings: Dict[str, List[str]], lists: Dict[str, Dict[str, Any]], seen: Dict[str, Dict[str, float]],
          now: Optional[float] = None, exclude: Iterable[str] = ()) -> Dict[str, Dict[str, List[str]]]:
    """Telegram id -> {role: [bound chats]}: every role held through a bound chat right now."""
    out: Dict[str, Dict[str, List[str]]] = {}
    excl = list(exclude)
    for role, chats in bindings.items():
        for chat in chats:
            for tg in members(chat, lists, seen, now, excl):
                out.setdefault(tg, {}).setdefault(role, [])
                if chat not in out[tg][role]:
                    out[tg][role].append(chat)
    return out


def chat_members(bindings: Dict[str, List[str]], lists: Dict[str, Dict[str, Any]], seen: Dict[str, Dict[str, float]],
                 now: Optional[float] = None, exclude: Iterable[str] = ()) -> Dict[str, Set[str]]:
    """Bound chat -> who is in it now (the readers of its stored contents)."""
    excl = list(exclude)
    chats = {c for cs in bindings.values() for c in cs}
    return {c: members(c, lists, seen, now, excl) for c in chats}


# --- dry run ----------------------------------------------------------------------------------------------------------

def _day(ts: float) -> str:
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")


def _stored_days(store: Any, chat: str) -> Set[str]:
    """Days of this chat the store keeps (the bot's own record of it, each message also a memory episode)."""
    days: Set[str] = set()
    with store._lock:
        rows = store._db.execute("SELECT created_at FROM messages WHERE chat_id=?", (chat_key(chat),)).fetchall()
    for r in rows:
        try:
            days.add(_day(float(r["created_at"])))
        except (TypeError, ValueError):
            continue
    return days


def dry_run(store: Any, chat: str, role: str, *, lists: Optional[Dict[str, Dict[str, Any]]] = None,
            history_days: Optional[Set[str]] = None, now: Optional[float] = None) -> Dict[str, Any]:
    """Who would hold `role` through `chat` if it were bound now, and how many stored days of the chat each would
    read. Reads only: the binding is simulated in memory. The member list is the last one the sweep kept (its age is
    reported; a dry run uses it even when older than STALE_S, and says so)."""
    c = norm_chat(chat)
    now = time.time() if now is None else now
    lists = raw_lists() if lists is None else lists
    entry = lists.get(c)
    if entry is None:
        # Before the first sweep with this binding the ledger keeps the chat's members in its general cache.
        try:
            data = json.loads(ledger_path().read_text(encoding="utf-8"))
            m = (data.get("members") or {}).get(c) or {}
            entry = {"ids": {str(i) for i in m.get("ids") or []}, "names": {}, "at": float(m.get("at") or 0), "title": ""}
        except (OSError, ValueError, AttributeError):
            entry = None
    owner = str(getattr(store, "_approver_telegram_id", "") or "")
    ids = sorted((entry or {}).get("ids") or set())
    people = []
    days = _stored_days(store, c) | set(history_days or set())
    cmdr = store.commander_person_id()
    for tg in ids:
        if tg == owner:
            continue
        found = store.resolve_handles([f"telegram:{tg}"])
        pid = found.get("person_id") or ""
        if pid and pid == cmdr:
            continue
        name = found.get("person") or (entry or {}).get("names", {}).get(tg) or ""
        if not name:
            ident = next((u for u in store.telegram_identities() if u["id"] == tg), None)
            name = (ident or {}).get("name") or ""
        people.append({"name": name or "(no name known)", "on_record": bool(pid),
                       "holds_by_hand": role in [r.strip() for r in str(found.get("role") or "").split(",")],
                       "days": len(days)})
    age = (now - float(entry["at"])) if entry else None
    return {"role": role, "list_age_minutes": None if age is None else round(age / 60, 1),
            "list_fresh": fresh(entry, now), "people": people, "stored_days": len(days)}


async def _history_days(chat: str) -> Set[str]:
    """Days the chat has messages on, read through the owner's own account (read-only), so the dry run counts what
    the ledger's backfill would store."""
    from ..accountledger import SubprocessReader
    days: Set[str] = set()
    after = 0
    reader = SubprocessReader()
    while True:
        page = await reader.read(int(chat), after, 400)
        page = [m for m in page if int(m.get("id") or 0) > after]
        for m in page:
            if (m.get("text") or m.get("media")):
                days.add(_day(float(m["at"])))
        if len(page) < 400:
            return days
        after = max(int(m["id"]) for m in page)


if __name__ == "__main__":
    import argparse
    import asyncio
    ap = argparse.ArgumentParser(description="Dry run: who would hold a role through a group chat, read-only.")
    ap.add_argument("--chat", required=True)
    ap.add_argument("--role", required=True)
    ap.add_argument("--history", action="store_true",
                    help="also count the days the owner's account shows in the chat (read-only)")
    args = ap.parse_args()
    from .store import Store
    st = Store(os.getenv("GATE_DB_PATH"))
    from ..telegram import approver_id
    st._approver_telegram_id = approver_id()
    extra = asyncio.run(_history_days(args.chat)) if args.history else None
    print(json.dumps(dry_run(st, args.chat, " ".join(args.role.lower().split()), history_days=extra), indent=1))
