"""Who is in a group chat, for the console's Group chats page.

There is no membership roster in the gate store, so members are read from what the chat
already recorded: the participant list Inkbox stamps on every iMessage / SMS / WhatsApp
group line (`participants=...`, `from=...`), and the sender names Telegram group lines
carry. Each handle is matched to a person by phone or email; a Telegram name is matched
to a person by display name. Anyone unmatched shows as their phone number or name.
Inkbox's iMessage conversation rows carry no group name, so an unnamed group is titled
with its members' first names.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

_PARTICIPANTS_RE = re.compile(r"\bparticipants=([^\s]+)")
_FROM_RE = re.compile(r"\bfrom=([^\s|]+)")
_LOCAL_RE = re.compile(r"\blocal=([^\s]+)")
_TITLE_NAMES = 4


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def format_handle(handle: str) -> str:
    """A phone number the way a person reads it; anything else as it is."""
    h = str(handle or "").strip()
    d = _digits(h)
    if h.startswith("+1") and len(d) == 11:
        return f"+1 ({d[1:4]}) {d[4:7]}-{d[7:]}"
    return h


def _first_name(name: str) -> str:
    return (name or "").split()[0] if (name or "").strip() else ""


def _handles_from_history(store: Any, chat_id: str) -> List[str]:
    rows = [r for r in store.history(chat_id, 300) if r.get("kind") == "inbound"]
    ordered: List[str] = []
    local = ""
    for row in reversed(rows):  # newest first: the latest participant list wins the order
        text = str(row.get("text") or "")
        if not local:
            m = _LOCAL_RE.search(text)
            local = m.group(1) if m else ""
        m = _PARTICIPANTS_RE.search(text)
        if m:
            for h in m.group(1).split(","):
                if h and h not in ordered:
                    ordered.append(h)
    for row in reversed(rows):
        m = _FROM_RE.search(str(row.get("text") or ""))
        if m:
            h = m.group(1)
            if (_digits(h) or "@" in h) and h not in ordered:
                ordered.append(h)
    if local:
        ordered = [h for h in ordered if _digits(h) != _digits(local)]
    return ordered


def group_members(store: Any, chat_id: str, channel: str = "") -> List[Dict[str, Any]]:
    """The people in one group chat: matched person name, phone/handle fallback, the
    person id (for the People link), and Blatbot itself flagged."""
    members: List[Dict[str, Any]] = []
    by_person: Dict[str, Dict[str, Any]] = {}
    seen_handles = set()

    def add(name: str, handle: str, person_id: str) -> None:
        if person_id and person_id in by_person:
            return
        key = person_id or _digits(handle) or name.lower()
        if key in seen_handles:
            return
        seen_handles.add(key)
        row = {"name": name, "handle": handle, "person_id": person_id, "is_blatbot": False}
        members.append(row)
        if person_id:
            by_person[person_id] = row

    for handle in _handles_from_history(store, chat_id):
        match = store.resolve_handles([handle])
        if match.get("conflict"):
            match = {}
        pid = match.get("person_id") or ""
        add(match.get("person") or format_handle(handle), handle, pid)

    names = list(store._group_member_names(chat_id)) if not members else []
    if names:
        people = {" ".join(str(p.get("display") or "").split()).lower(): p for p in store.list_people()}
        for name in names:
            person = people.get(" ".join(name.split()).lower())
            add(person["display"] if person else name, "", person["id"] if person else "")

    members.sort(key=lambda m: (not m["person_id"], m["name"].lower()))
    members.append({"name": "Blatbot", "handle": "", "person_id": "", "is_blatbot": True})
    return members


def member_title(members: List[Dict[str, Any]]) -> str:
    """"Aaron, Mimi": the members' first names (a number for someone unmatched), Blatbot left out."""
    shown = []
    for m in members:
        if m.get("is_blatbot"):
            continue
        shown.append(_first_name(m["name"]) if m.get("person_id") else m["name"])
    if not shown:
        return "Group chat"
    head = shown[:_TITLE_NAMES]
    extra = len(shown) - len(head)
    return ", ".join(head) + (f" +{extra}" if extra > 0 else "")


def groups_with_members(store: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for g in store.known_group_chats():
        row = dict(g)
        members = group_members(store, g["chat_id"], g.get("channel", ""))
        raw_title = f"{g.get('channel') or 'unknown'} group {g['chat_id']}"
        if not g.get("title") or g["title"] == raw_title:
            row["title"] = member_title(members)
        row["members"] = members
        row["member_count"] = len(members)
        out.append(row)
    return out
