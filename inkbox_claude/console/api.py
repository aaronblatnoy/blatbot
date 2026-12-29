"""Framework-free console read models and command wrappers."""

from __future__ import annotations

from inkbox_claude.instance import OWNER_NAME as _OWNER_NAME, OWNER_FIRST as _OWNER_FIRST, private  # noqa: F401

from inkbox_claude.instance import ASSISTANT as _ASSISTANT, ASSISTANT_UPPER as _ASSISTANT_UPPER, ASSISTANT_EMAIL as _ASSISTANT_EMAIL, SERVER_NAME as _SERVER_NAME  # noqa: F401
import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..gate.scopes import SCOPES, SCOPE_SYSTEM
from ..gate.store import (GOAL_TIMER, SYSTEM_TIMER_KINDS, THREAD_AWAITING_OWNER, Request, Store, TaskRequired,
                          held_role_names, role_names)
from ..gate import cadence as cadence_mod, cleantext, graphmem, schedprop, wording
from ..gate import schedules as sched_mod
from ..gate.schedules import DEFAULT_TIMEZONE
from ..gate.overview import (
    _schedule_time_text, _cadence_text, _last_non_skipped_run,
    overview, stuck_rows, running_rows, done_today_rows, next_scheduled_row,
)
from . import events
from ..gate import wording

REQUEST_STATES = frozenset(
    {"pending", "approved", "running", "done", "rejected", "expired", "failed"}
)


def settings_list(_store: Any) -> List[Dict[str, Any]]:
    """Every knob the owner may turn, with its value and where that value came from."""
    from ..gate import settings as gate_settings
    return gate_settings.describe()


def settings_set(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Set one knob, or hand it back by sending a null value. The registry decides what is
    allowed: a name it does not know, or a value out of range, is refused."""
    from ..gate import settings as gate_settings
    name = _required_text(payload.get("name"), "name")
    if not gate_settings.known(name):
        raise ValidationError(f"{name} is not a setting the console may change")
    if payload.get("value", None) is None:
        store.clear_setting(name)
    else:
        try:
            store.set_setting(name, gate_settings.coerce(name, payload.get("value")))
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
    gate_settings.invalidate()
    events.publish("settings.changed", {"name": name})
    return {"ok": True, "settings": gate_settings.describe()}


def groups_list(store: Any) -> List[Dict[str, Any]]:
    """Every known group chat, across every channel, with its current response mode --
    the console's per-chat speaking-rules list. Each carries its members (named from
    People where matched) and, when the chat has no title of its own, a title made of
    the members' first names (console/groups.py)."""
    from . import groups as _groups
    return _groups.groups_with_members(store)


def groups_set_mode(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Set one chat's response mode from the console dropdown. The same store method
    the "blatbot mode ..." chat command uses, and the same event afterward."""
    from ..gate.roommode import MODES
    chat_id = _required_text(payload.get("chat_id"), "chat_id")
    mode = _required_text(payload.get("response_mode") or payload.get("mode"), "response_mode")
    mode = mode.strip().lower()
    if mode not in MODES:
        raise ValidationError(f"response_mode must be one of {sorted(MODES)}")
    try:
        store.set_response_mode(chat_id, mode)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    events.publish("groups.changed", {"chat_id": chat_id, "response_mode": mode})
    return {"ok": True, "groups": groups_list(store)}


class ValidationError(ValueError):
    """A command payload is invalid and should become an HTTP 400."""


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} is required")
    return value.strip()


def _text(value: Any, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    return value.strip()


def _scopes(value: Any) -> List[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValidationError("scopes must be an array of strings")
    scopes = list(dict.fromkeys(item.strip() for item in value if item.strip()))
    unknown = sorted(s for s in scopes if s not in SCOPES and not graphmem.valid_memory_grant(s))
    if unknown:
        raise ValidationError(f"unknown scope(s): {', '.join(unknown)}")
    return scopes


def _request_model(request: Request) -> Dict[str, Any]:
    status = request.status or {}
    result = status.get("summary") or status.get("error") or request.raw_output or ""
    return {
        "id": request.id,
        "sender": request.sender_name or request.sender,
        "sender_key": request.sender,
        "surface": request.mode,
        "summary": request.summary,
        "title": cleantext.clean_title(request.summary) or cleantext.clean_title(request.original_message) or "Run",
        "scopes": list(request.scopes),
        "original_message": request.original_message,
        "result": result,
        "state": request.state,
        "subject": request.subject,
        "created_at": request.created_at,
        "updated_at": request.updated_at,
        "revision": request.revision,
        "outcome": run_outcome(request),
        "tmux": _tmux_session(request),
        # Which approval let a call through on this run: his Approve on a proof (gate/approvedcall.py).
        "approved_by": _approved_by(request),
        # The one structured record of a suggestion about an arriving item (gate/suggestionrecord.py), as kept.
        "suggestion": _suggestion(request),
    }


def _suggestion(request: Request) -> Optional[Dict[str, Any]]:
    try:
        from inkbox_claude.gate import suggestionrecord
        return suggestionrecord.stored(request)
    except Exception:  # noqa: BLE001 - the Runs page never fails over this
        return None


def _approved_by(request: Request) -> Optional[Dict[str, Any]]:
    try:
        from inkbox_claude.gate import approvedcall
        return approvedcall.shown(request)
    except Exception:  # noqa: BLE001 - the Runs page never fails over this
        return None


def _tmux_session(request: Request) -> str:
    """The tmux session a coding agent for this run is in (or finished in, while it is kept)."""
    try:
        from inkbox_claude.gate import agentmux
        return agentmux.for_requests().get(int(request.id), "")
    except Exception:  # noqa: BLE001 - the Runs page never fails over this
        return ""


_SURFACE_WORDS = {"console": "Console", "telegram": "Telegram", "imessage": "iMessage", "sms": "text", "text": "text",
                  "email": "email", "voice": "phone", "session": "Claude Code session"}


def _surface_word(mode: Any) -> str:
    return _SURFACE_WORDS.get(str(mode or "").lower(), str(mode or ""))


def run_outcome(request: Request) -> Optional[Dict[str, Any]]:
    """How a run ended, in plain words: sent where, stayed quiet, or asked the owner (and
    what it asked). None until a run has recorded a status. Reads only status_json."""
    status = request.status or {}
    if not status:
        return None
    sends = [{"to": str(s.get("to") or ""), "surface": _surface_word(s.get("surface")),
              "requester": bool(s.get("requester"))} for s in (status.get("sends") or []) if isinstance(s, dict)]
    deferred = status.get("deferred") or {}
    ask = status.get("ask") or {}
    confirm = status.get("confirm") or {}
    access = status.get("access_request") or {}
    kind = str(status.get("outcome") or "")
    out: Dict[str, Any] = {"kind": kind or "none", "sends": sends, "text": ""}
    from inkbox_claude.gate import carry
    if carry.listing(status):
        out["carried"] = carry.listing(status)   # steps that ran under his earlier yes (gate/carry.py)
    if ask.get("question"):
        out["kind"] = "asked"
        out["ask"] = {"question": str(ask.get("question")),
                      "kind": "permission" if ask.get("kind") == "permission" else "input"}
        out["text"] = f"Asked you: {ask.get('question')}"
    elif confirm:
        about = ", ".join(str(a) for a in (confirm.get("about") or []) if a)
        out["kind"] = "asked"
        if confirm.get("kind") == "destructive":
            out["text"] = "Asked your yes before changing or deleting something"
        else:
            out["text"] = f"Asked your yes before sending to {about}" if about else "Asked your yes before sending"
        out["ask"] = {"question": out["text"], "kind": "permission"}
    elif access.get("scopes") or deferred.get("kind") == "access":
        scopes = access.get("scopes") or (deferred.get("input") or {}).get("access") or []
        out["kind"] = "asked"
        out["text"] = "Asked you for access" + (f": {', '.join(str(x) for x in scopes)}" if scopes else "")
        out["ask"] = {"question": out["text"], "kind": "permission"}
    elif sends:
        parts = []
        for s in sends:
            who = s["to"] or "someone"
            parts.append(f"{who} on {s['surface']}" if s["surface"] else who)
        out["kind"] = "sent"
        out["text"] = "Sent to " + ", ".join(parts)
    elif kind == "quiet":
        reason = str(status.get("quiet_reason") or "").strip()
        out["text"] = "Stayed quiet" + (f": {reason}" if reason else "")
    elif request.state == "failed":
        out["kind"] = "failed"
        out["text"] = "Did not finish"
    elif kind == "none" or not kind:
        out["kind"] = "none"
        out["text"] = "Replied with its closing text" if request.state == "done" else ""
    return out


def people(store: Store) -> List[Dict[str, Any]]:
    """One entry per person. `store.trusted()` is one row per CONTACT (a trusted
    person with two phones is two rows there); this groups those back into one row
    per person_id, with every contact they hold listed under `keys`. A directory
    contact nobody has linked to a person yet still stands alone, under its own key,
    until the owner attaches or promotes it."""
    roles_by_name = {row["name"]: row for row in store.roles()}
    by_key: Dict[str, Dict[str, Any]] = {
        row["key"]: {
            "key": row["key"],
            "person": row.get("person") or row["key"],
            "role": "",
            "scopes": [],
            "note": "",
            "channels": row.get("channels") or [],
            "last_seen": row.get("last_seen") or 0.0,
            "person_id": "",
        }
        for row in store.known_people()
    }
    if hasattr(store, "find_contact") and hasattr(store, "guess_contact_kind"):
        # Attach a person_id where the key matches an already-linked contact, so the
        # console can group several contacts of one person on this flat view too.
        for key, row in by_key.items():
            contact = store.find_contact(store.guess_contact_kind(key), key)
            if contact and contact.get("person_id"):
                row["person_id"] = contact["person_id"]
    for row in store.trusted():
        merged = dict(by_key.get(row["key"], {}))
        merged.update(row)
        by_key[row["key"]] = merged

    grouped: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for row in by_key.values():
        pid = row.get("person_id") or f"__key__{row['key']}"
        if pid not in grouped:
            g = dict(row)
            g["keys"] = [row["key"]]
            grouped[pid] = g
            order.append(pid)
        else:
            g = grouped[pid]
            g["keys"].append(row["key"])
            g["channels"] = sorted(set(g.get("channels") or []) | set(row.get("channels") or []))
            g["last_seen"] = max(g.get("last_seen") or 0.0, row.get("last_seen") or 0.0)

    out = []
    for pid in order:
        row = grouped[pid]
        role_scopes = [s for name in held_role_names(row)
                       for s in roles_by_name.get(name, {}).get("scopes", [])]
        effective = sorted(set(role_scopes) | set(row.get("scopes") or []))
        row["effective_scopes"] = effective
        read_count = sum(1 for name in effective if _scope_kind(name, SCOPES.get(name, {})) == "read")
        write_count = sum(1 for name in effective if _scope_kind(name, SCOPES.get(name, {})) in ("write", "send"))
        row["scope_counts"] = {"read": read_count, "write": write_count, "total": len(effective)}
        row["has_send"] = any(_scope_kind(name, SCOPES.get(name, {})) == "send" for name in effective)
        out.append(row)
    return sorted(out, key=lambda row: ((row.get("person") or "").lower(), row["key"]))


def people_count(store: Store) -> int:
    return len(people(store))


def people_sync(store: Store, client: Any) -> Dict[str, Any]:
    from . import sync as _sync
    result = _sync.sync_people(store, client)
    events.publish("people.synced", result)
    return result


def people_last_sync(store: Store) -> Dict[str, Any]:
    from . import sync as _sync
    return _sync.last_sync(store)


def upsert_person(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    key = _required_text(payload.get("key"), "key")
    if payload.get("scopes"):
        raise ValidationError("A person can't be given scopes directly; only a role grants permissions.")
    store.set_trust(
        key,
        person=_text(payload.get("person"), "person"),
        role=_text(payload.get("role"), "role"),
        note=_text(payload.get("note"), "note"),
    )
    row = next(item for item in people(store) if item["key"] == store.trusted_key(key))
    events.publish("permissions.changed", {"kind": "person", "key": row["key"]})
    return row


def delete_person(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    key = _required_text(payload.get("key"), "key")
    store.drop_trust(key)
    events.publish("permissions.changed", {"kind": "person", "key": key, "deleted": True})
    return {"ok": True, "key": key}


# -- person directory: full CRUD over persons + contacts --------------------
# This is the model the People page's management UI drives. The flat
# upsert_person/delete_person pair above stays for the legacy single-handle shape;
# everything here operates on person ids and contact ids directly.

def _person_display(store: Store, person_id: Optional[str]) -> str:
    if not person_id:
        return ""
    row = store.get_person(person_id)
    return (row or {}).get("display") or person_id


def _person_model(store: Store, row: Dict[str, Any]) -> Dict[str, Any]:
    roles_by_name = {r["name"]: r for r in store.roles()}
    held = held_role_names(row)
    role_scopes = [s for name in held
                   for s in roles_by_name.get(name, {}).get("scopes", [])]
    by_hand = role_names(row.get("role"))
    chat_of = row.get("chat_role_chats") or {}
    titles = store.bound_chats() if chat_of else {}
    effective = sorted(set(role_scopes) | set(row.get("scopes") or []))
    is_commander = bool(row.get("id")) and row["id"] == store.commander_person_id()
    return {
        "id": row["id"],
        "display": row.get("display") or "",
        "role": row.get("role") or "",
        "roles": held,
        # Held through a bound group chat while they are in it (gate/chatroles.py): role -> the chats' names.
        "chat_roles": {r: [titles.get(c) or "" for c in cs] for r, cs in chat_of.items()},
        "scopes": row.get("scopes") or [],
        "effective_scopes": effective,
        "note": row.get("note") or "",
        "contacts": row.get("contacts") or [],
        # Auto-indexing: where Blatbot met them and when (0 = a record made by hand).
        "met_in": row.get("met_in") or [],
        "first_seen": row.get("first_seen") or 0,
        # Names from Apple Contacts: where the shown name came from ('hand' | 'apple' |
        # 'platform'), the other names kept so search finds them, and the Contacts name.
        "display_source": row.get("display_source") or "",
        "alt_names": row.get("alt_names") or [],
        "contact_name": row.get("contact_name") or "",
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        # The front end acts only on this flag, never on a role name: it is this
        # one person, their "commander" role membership cannot be changed here,
        # and their delete/merge-away controls must not be offered.
        "commander": is_commander,
         # New roles-summary fields: plain-language can_text and a badge list for
        # the person panel, built from the same ask phrases as the Roles page --
        # never the role's stored scope names.
        "can_text": _person_can_text(role_scopes),
        # The same one line chat answers "what can X do?" with (gate/wording.py).
        "access_text": (wording.commander_line(row.get("display") or "") if is_commander else
                        wording.access_line(row.get("display") or "", held, effective)),
        "role_badges": [
            {"name": rn, "locked": rn in LOCKED_ROLES, "hand": rn in by_hand,
             "chats": [titles.get(c) or "" for c in chat_of.get(rn) or []]} for rn in held
        ],
    }


def people_directory(store: Store) -> Dict[str, Any]:
    """Every live person with their contacts, plus every contact seen in traffic or
    sync that has not been attached to anyone yet."""
    return {
        "people": [_person_model(store, p) for p in store.list_people()],
        "unlinked": store.unlinked_contacts(),
        # The ways a person can be reached, in the order the console offers
        # them, read from the contact_kinds table (store.py seeds it once at
        # startup) rather than a hard-coded list -- the console holds no list
        # of its own: labels and input hints come from here. "name" exists as
        # a stored kind for display names seen in traffic but is not
        # something a person is reached on, so it cannot be added by hand.
        "contact_kinds": store.contact_kinds(),
    }


def create_person_endpoint(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    display = _text(payload.get("display"), "display")
    role = _text(payload.get("role"), "role")
    if payload.get("scopes"):
        raise ValidationError("A person can't be given scopes directly; only a role grants permissions.")
    note = _text(payload.get("note"), "note")
    row = store.create_person(display=display, role=role, note=note)
    events.publish("people.changed", {"kind": "person", "id": row["id"], "action": "created"})
    return _person_model(store, row)


def update_person_endpoint(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Roles carry permissions, not people: this endpoint refuses a non-empty
    scopes for any person (there is no such thing as a per-person scope grant
    outside a role), and refuses any change here that would add or remove the
    locked commander role -- that membership is sacred enough that it is never
    changed through the generic person-editor endpoint at all."""
    person_id = _required_text(payload.get("id"), "id")
    if payload.get("scopes"):
        raise ValidationError("A person can't be given scopes directly; only a role grants permissions.")
    changes: Dict[str, Any] = {}
    if "display" in payload:
        changes["display"] = _text(payload.get("display"), "display")
    if "role" in payload:
        current = store.get_person(person_id)
        if current is None:
            raise ValidationError(f"no such person: {person_id}")
        before = set(role_names(current.get("role")))
        after = set(role_names(_text(payload.get("role"), "role")))
        if ("commander" in before) != ("commander" in after):
            raise ValidationError("The commander role can't be changed here.")
        changes["role"] = _text(payload.get("role"), "role")
    if "note" in payload:
        changes["note"] = _text(payload.get("note"), "note")
    try:
        row = store.update_person(person_id, **changes)
    except KeyError as exc:
        raise ValidationError(str(exc)) from exc
    events.publish("people.changed", {"kind": "person", "id": person_id, "action": "updated"})
    return _person_model(store, row)


def remove_person_endpoint(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    person_id = _required_text(payload.get("id"), "id")
    ok = store.delete_person(person_id)
    events.publish("people.changed", {"kind": "person", "id": person_id, "action": "deleted"})
    return {"ok": ok, "id": person_id}


def _validate_contact_kind(store: Store, kind: Any, *, require_addable: bool = False) -> str:
    kind = _required_text(kind, "kind").lower()
    known = store.known_contact_kind(kind)
    if known is None:
        raise ValidationError(f"unknown contact kind: {kind}")
    if require_addable and not known["addable"]:
        raise ValidationError(f"{kind} is not a kind that can be added by hand")
    return kind


def add_contact_endpoint(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    person_id = _required_text(payload.get("person_id"), "person_id")
    kind = _validate_contact_kind(store, payload.get("kind"), require_addable=True)
    value = _required_text(payload.get("value"), "value")
    result = store.upsert_contact(kind, value, person_id=person_id, source="manual")
    if result["conflict"]:
        events.publish("people.changed", {"kind": "contact", "action": "conflict",
                                           "contact_id": result["contact"]["id"]})
        return {"ok": False, "conflict": True, "existing_person_id": result["existing_person_id"],
                "existing_person_display": _person_display(store, result["existing_person_id"]),
                "contact": result["contact"]}
    events.publish("people.changed", {"kind": "contact", "person_id": person_id, "action": "added"})
    return {"ok": True, "conflict": False, "contact": result["contact"]}


def update_contact_endpoint(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    contact_id = _required_text(payload.get("contact_id"), "contact_id")
    kind = _validate_contact_kind(store, payload.get("kind"), require_addable=True) if payload.get("kind") else None
    value = _text(payload.get("value"), "value") if "value" in payload else None
    if value == "":
        raise ValidationError("value is required")
    try:
        result = store.update_contact(contact_id, kind=kind, value=value)
    except KeyError as exc:
        raise ValidationError(str(exc)) from exc
    if result["conflict"]:
        return {"ok": False, "conflict": True, "existing_person_id": result["existing_person_id"],
                "existing_person_display": _person_display(store, result["existing_person_id"]),
                "contact": result["contact"]}
    events.publish("people.changed", {"kind": "contact", "contact_id": contact_id, "action": "updated"})
    return {"ok": True, "conflict": False, "contact": result["contact"]}


def remove_contact_endpoint(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    contact_id = _required_text(payload.get("contact_id"), "contact_id")
    ok = store.remove_contact(contact_id)
    events.publish("people.changed", {"kind": "contact", "contact_id": contact_id, "action": "removed"})
    return {"ok": ok, "contact_id": contact_id}


def move_contact_endpoint(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    contact_id = _required_text(payload.get("contact_id"), "contact_id")
    person_id = payload.get("person_id") or None
    if person_id is not None and not isinstance(person_id, str):
        raise ValidationError("person_id must be a string or null")
    try:
        row = store.move_contact(contact_id, person_id)
    except KeyError as exc:
        raise ValidationError(str(exc)) from exc
    events.publish("people.changed", {"kind": "contact", "contact_id": contact_id, "action": "moved",
                                       "person_id": person_id})
    return {"ok": True, "contact": row}


def link_people_endpoint(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    keep_id = _required_text(payload.get("keep_id"), "keep_id")
    merge_id = _required_text(payload.get("merge_id"), "merge_id")
    try:
        result = store.link_people(keep_id, merge_id)
    except (KeyError, ValueError) as exc:
        raise ValidationError(str(exc)) from exc
    events.publish("people.changed", {"kind": "person", "action": "linked",
                                       "keep_id": keep_id, "merge_id": merge_id})
    return result


def people_review(store: Store) -> Dict[str, Any]:
    """The People review list (gate/personkeys.py): records whose names match, and keys a source tied
    to a person that could not be put there on an exact key. Nothing here was linked or moved."""
    items = store.review_items()
    return {"items": items, "count": len(items)}


def _review_keep(store: Store, ids: List[str]) -> str:
    """Of two records, the one kept is the one whose roles grant the most, then the one with more
    keys, then the older: Link never drops someone's access."""
    def rank(pid: str) -> Tuple[int, int, float]:
        p = store.get_person(pid) or {}
        grants = store.resolve_handles([f"{'telegram:' if c['kind'] == 'telegram' else ''}{c['value']}"
                                        for c in p.get("contacts") or [] if c["kind"] in ("email", "phone", "telegram")])
        return (-len(grants.get("scopes") or []), -len(p.get("contacts") or []), float(p.get("created_at") or 0))
    return sorted(ids, key=rank)[0]


def people_review_link(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The owner's Link on a review item: two records become one (link_people, recorded so it can be
    undone), or the item's keys go on its one person (never taken from someone else)."""
    item_id = _required_text(payload.get("id"), "id")
    item = store.review_item(item_id)
    if item is None or item.get("resolved_at"):
        raise ValidationError("no such open review item")
    ids = [p["id"] for p in item["people"] if p.get("id")]
    if len(set(ids)) > 1:
        keep = _text(payload.get("keep_id"), "keep_id") or _review_keep(store, ids)
        if keep not in ids:
            raise ValidationError("keep_id is not one of this item's people")
        for other in sorted(set(ids) - {keep}):
            try:
                store.link_people_recorded(keep, other, handles=item["keys"], reason="review")
            except (KeyError, ValueError, PermissionError) as exc:
                raise ValidationError(str(exc)) from exc
        store.review_resolve(item_id, "linked")
        events.publish("people.changed", {"kind": "person", "action": "linked", "keep_id": keep})
        return {"ok": True, "kept": keep}
    if not ids:
        raise ValidationError("this item has no person left")
    added, refused = [], []
    for key in item["keys"]:
        kind, _, value = str(key).partition(":")
        res = store.attach_identity_key(ids[0], kind, value, source="identity:review")
        (added if res.get("ok") else refused).append(key)
    if refused:
        return {"ok": False, "conflict": True, "added": added, "refused": refused}
    store.review_resolve(item_id, "linked")
    events.publish("people.changed", {"kind": "contact", "person_id": ids[0], "action": "added"})
    return {"ok": True, "kept": ids[0], "added": added}


def people_review_dismiss(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    item_id = _required_text(payload.get("id"), "id")
    return {"ok": store.review_resolve(item_id, "dismissed"), "id": item_id}


def _scope_kind(name: str, spec: Dict[str, Any]) -> str:
    """read | write | send. The registry's read flag alone is not enough: several
    scopes it marks read also carry a tool that creates, updates, deletes or manages
    something, so a role at Read there would silently also be able to change things.
    A scope counts as read here only when wording.truly_read_only agrees its tools
    cannot change anything; everything else is write (or send, when it can make
    Blatbot speak as itself)."""
    if spec.get("read") and wording.truly_read_only(name):
        return "read"
    tools = [str(t).lower() for t in (spec.get("tools") or [])]
    if "send" in name.lower() or any(t.endswith("_send") or "_send_" in t for t in tools):
        return "send"
    return "write"


_HOME_PATH_RE = re.compile(r"(?:/home|/Users|/root)(?:/[^/\s\]\)\"'<>,;]+)*/([^/\s\]\)\"'<>,;]+)")


def display_text(text: str) -> str:
    """Console display only: an absolute path under a home directory shows as its
    file name. Stored data and what runs see are never changed."""
    return _HOME_PATH_RE.sub(lambda m: m.group(1), text) if "/" in text else text


def display_data(value: Any) -> Any:
    """display_text applied to every string in a JSON-shaped read model."""
    if isinstance(value, str):
        return display_text(value)
    if isinstance(value, list):
        return [display_data(v) for v in value]
    if isinstance(value, dict):
        return {k: display_data(v) for k, v in value.items()}
    return value


_GENERATED_MARK = re.compile(r"<!--\s*claude:(?:begin|end)\s*-->")


def _scope_display_text(name: str, text: str) -> str:
    """A knowledge-folder scope's description is its hub note's opening, which can
    carry the generated notes index (headings, [[wiki links]]). The console shows only
    the short opening line, never the index."""
    if not name.startswith("vault:"):
        return text
    text = _GENERATED_MARK.sub(" ", text or "")
    keep = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#") or line.startswith("- ") or "[[" in line:
            break
        if line.lower().startswith("hub note for"):
            break
        if line:
            keep.append(line)
    short = re.sub(r"black[- ]?sky(?: server)?", "the server", " ".join(keep).strip(), flags=re.I)
    if not short:
        leaf = name.split(":", 1)[1].rsplit("/", 1)[-1]
        short = leaf.replace("-", " ").replace("_", " ").title()
    return short


def _scope_detail(name: str, *, roles_holding: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
    spec = SCOPES.get(name, {})
    shown = _scope_display_text(name, spec.get("description") or name)
    return {
        "name": name,
        "description": shown,
        "purpose": _scope_display_text(name, spec.get("purpose") or spec.get("description") or name),
        "tools": list(spec.get("tools") or []),
        "tools_count": len(spec.get("tools") or []),
        "group": SCOPE_SYSTEM.get(name, "other"),
        "kind": _scope_kind(name, spec),
        "read": _scope_kind(name, spec) == "read",
        "roles": sorted((roles_holding or {}).get(name, [])),
    }


_SEND_WARNING = (
    f"People in this role can have {_ASSISTANT} send messages without {_OWNER_FIRST} seeing them first."
)


def _dedupe_members_by_person(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """`store.trusted()` is one row per CONTACT; a role's member list must be one row
    per PERSON, with every contact they hold shown inside that one entry -- never a
    second entry for the same person because they have a second phone or Telegram id."""
    by_person: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for r in rows:
        person_id = r.get("person_id") or r["key"]  # legacy rows with no person_id stand alone
        if person_id not in by_person:
            by_person[person_id] = {"key": r["key"], "person": r.get("person") or r["key"], "keys": []}
            order.append(person_id)
        by_person[person_id]["keys"].append(r["key"])
    return [by_person[pid] for pid in order]


def _holds_role(row: Dict[str, Any], name: str) -> bool:
    """By hand or through a bound group chat (gate/chatroles.py)."""
    return name in role_names(row.get("role")) or name in (row.get("chat_roles") or [])


def _with_chat_marks(members: List[Dict[str, Any]], rows: List[Dict[str, Any]], name: str,
                     titles: Dict[str, str]) -> List[Dict[str, Any]]:
    """Each member with "hand" (given by hand) and "chats" (the bound chats they hold it through, by name)."""
    by_key = {r["key"]: r for r in rows}
    for m in members:
        row = by_key.get(m["key"]) or {}
        m["hand"] = name in role_names(row.get("role"))
        m["chats"] = [titles.get(c) or "" for c in (row.get("chat_role_chats") or {}).get(name) or []]
    return members


def _role_members(store: Store, name: str, people_rows: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    rows = [row for row in (people_rows if people_rows is not None else store.trusted()) if _holds_role(row, name)]
    titles = store.bound_chats() if any(row.get("chat_roles") for row in rows) else {}
    return _with_chat_marks(_dedupe_members_by_person(rows), rows, name, titles)


LOCKED_ROLES = frozenset({"commander"})
_LOCKED_ROLE_DESCRIPTION = {
    "commander": "Everything, on verified channels only.",
}


def _require_unlocked_role(name: str) -> None:
    """Member add/remove, delete, rename and scope changes are refused for a
    locked (system) role at the API layer -- a clear 400 message -- as well as
    inside the store itself, which is the layer that cannot be bypassed."""
    if name in LOCKED_ROLES:
        raise ValidationError(f"{name} is a built-in role and cannot be changed here")


def _role_model(store: Store, row: Dict[str, Any], people_rows: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    scope_names = row.get("scopes") or []
    details = [_scope_detail(name) for name in scope_names]
    read_scopes = [d for d in details if d["kind"] == "read"]
    write_scopes = [d for d in details if d["kind"] in ("write", "send")]
    has_send = any(d["kind"] == "send" for d in details)
    members = _role_members(store, row["name"], people_rows)
    locked = row["name"] in LOCKED_ROLES
    return {
        "name": row["name"],
        "note": row.get("note") or "",
        "scopes": scope_names,
        "read_scopes": read_scopes,
        "write_scopes": write_scopes,
        "members": members,
        "people_count": len(members),
        "warning": _SEND_WARNING if has_send else "",
        # The front end acts only on this flag (and the text below), never on
        # the role's name: locked means not editable, not deletable, and its
        # membership cannot be changed from here.
        "locked": locked,
        "description": _LOCKED_ROLE_DESCRIPTION.get(row["name"], "") if locked else "",
        "chats": _role_chats(store, row["name"]),
        "saved_texts": _role_saved_texts(store, row["name"]),
    }


def _role_saved_texts(store: Store, name: str) -> List[Dict[str, Any]]:
    """The texts the owner asked to keep word for word that this role may read (gate/savedtexts.py; each is the memory
    episode t-<id>): id and title, never the words."""
    if not getattr(store, "saved_texts_available", False):
        return []
    try:
        return [{"id": r["id"], "title": r["title"]} for r in store.texts_shared_with([name])]
    except Exception:  # noqa: BLE001 - the role is still listed
        return []


def roles(store: Store) -> List[Dict[str, Any]]:
    people_rows = store.trusted()
    return [_role_model(store, row, people_rows) for row in store.roles()]


def upsert_role(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = _required_text(payload.get("name"), "name").lower()
    _require_unlocked_role(name)
    store.set_role(name, _scopes(payload.get("scopes")), _text(payload.get("note"), "note"))
    row = next(item for item in roles(store) if item["name"] == name)
    events.publish("permissions.changed", {"kind": "role", "name": name})
    return row


def rename_role_endpoint(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    old_name = _required_text(payload.get("name"), "name").lower()
    new_name = _required_text(payload.get("new_name"), "new_name").lower()
    _require_unlocked_role(old_name)
    _require_unlocked_role(new_name)
    try:
        store.rename_role(old_name, new_name)
    except (KeyError, ValueError) as exc:
        raise ValidationError(str(exc)) from exc
    row = next(item for item in roles(store) if item["name"] == new_name)
    events.publish("permissions.changed", {"kind": "role", "name": new_name, "renamed_from": old_name})
    return row


def add_role_scope(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Add one scope to a role without touching the rest of its scopes."""
    name = _required_text(payload.get("name"), "name").lower()
    _require_unlocked_role(name)
    scope_name = _required_text(payload.get("scope"), "scope")
    role = next((r for r in store.roles() if r["name"] == name), None)
    if role is None:
        raise ValidationError(f"no such role: {name}")
    if scope_name not in SCOPES and not graphmem.valid_memory_grant(scope_name):
        raise ValidationError(f"unknown scope: {scope_name}")
    scopes = sorted(set(role.get("scopes") or []) | {scope_name})
    store.set_role(name, scopes, role.get("note") or "")
    row = next(item for item in roles(store) if item["name"] == name)
    events.publish("permissions.changed", {"kind": "role", "name": name, "scope_added": scope_name})
    return row


def remove_role_scope(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Remove one scope from a role without touching the rest of its scopes."""
    name = _required_text(payload.get("name"), "name").lower()
    _require_unlocked_role(name)
    scope_name = _required_text(payload.get("scope"), "scope")
    role = next((r for r in store.roles() if r["name"] == name), None)
    if role is None:
        raise ValidationError(f"no such role: {name}")
    scopes = [s for s in (role.get("scopes") or []) if s != scope_name]
    store.set_role(name, scopes, role.get("note") or "")
    row = next(item for item in roles(store) if item["name"] == name)
    events.publish("permissions.changed", {"kind": "role", "name": name, "scope_removed": scope_name})
    return row


def roles_delete_preview(store: Store, name: str) -> Dict[str, Any]:
    """A plain-English line for the frontend to show before an actual delete:
    who loses this role and what happens to the rest of what they can do.
    Read-only; does not touch the role or its members."""
    name = (name or "").strip().lower()
    if not name:
        raise ValidationError(_UNKNOWN_ROLE)
    if name in LOCKED_ROLES:
        raise ValidationError(_LOCKED_ROLE_MSG)
    _role_row(store, name)  # 400s on an unknown role name
    members = _role_members(store, name)
    n = len(members)
    names = [m.get("person") or "" for m in members]
    if n == 0:
        text = f"Deleting {name} removes it from nobody -- no one currently holds it."
    else:
        text = (
            f"Deleting {name} removes it from {_people_count_text(n)}: " + _join_phrases(names)
            + ". They keep their other roles."
        )
    return {"role": name, "member_count": n, "members": [
        {"person_id": m.get("key") or "", "name": m.get("person") or ""} for m in members
    ], "text": text}


def delete_role(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = _required_text(payload.get("name"), "name").lower()
    _require_unlocked_role(name)
    store.drop_role(name)
    events.publish("permissions.changed", {"kind": "role", "name": name, "deleted": True})
    return {"ok": True, "name": name}


# -- a role bound to a group chat (gate/chatroles.py) -------------------------
# Everyone in the chat holds the role while they are in it. The owner's own setting; the locked role is never bound;
# every change is audited with the other permission changes (gate/brainoverrides.py).

def _role_chats(store: Store, name: str) -> List[Dict[str, str]]:
    from ..gate.episodes import chat_ref
    return [{"id": chat_ref(f"tg:{b['chat']}"), "title": b["title"] or ""}
            for b in store.role_chat_bindings().get(name, [])]


def bindable_chats(store: Store) -> List[Dict[str, str]]:
    """The Telegram group chats a role can be bound to: the groups the assistant is in, by name and opaque handle."""
    from ..gate import chatroles
    from ..gate.episodes import chat_ref
    out = []
    for g in store.known_group_chats():
        if chatroles.norm_chat(g.get("chat_id")):
            out.append({"id": chat_ref(g["chat_id"]), "title": g.get("title") or ""})
    return sorted(out, key=lambda c: c["title"].lower())


def _chat_for_handle(store: Store, handle: str) -> Dict[str, str]:
    """A bound or bindable chat from its opaque handle (or a Telegram group id): {"chat", "title"}."""
    from ..gate import chatroles
    from ..gate.episodes import chat_ref
    handle = str(handle or "").strip()
    raw = chatroles.norm_chat(handle)
    groups = {g["chat_id"]: g.get("title") or "" for g in store.known_group_chats()}
    for chat, title in list(store.bound_chats().items()):
        groups.setdefault(f"tg:{chat}", title)
    for key, title in groups.items():
        c = chatroles.norm_chat(key)
        if c and (handle == chat_ref(key) or raw == c):
            return {"chat": c, "title": title}
    raise ValidationError("unknown chat")


def _record_binding(store: Store, name: str, before: List[str], by: str) -> Optional[int]:
    from ..gate import brainoverrides, brainreaders
    after = sorted(b["chat"] for b in store.role_chat_bindings().get(name, []))
    brainreaders.clear_cache()
    if sorted(before) == after:
        return None
    return brainoverrides.record_binding(name, {"chats": sorted(before)}, {"chats": after}, by=by)


def bind_role_chat(store: Store, payload: Dict[str, Any], by: str = "console") -> Dict[str, Any]:
    """POST /console/api/roles/chats/bind {name, chat}: everyone in the chat holds the role while they are in it."""
    name = _required_text(payload.get("name"), "name").lower()
    _require_unlocked_role(name)
    target = _chat_for_handle(store, _required_text(payload.get("chat"), "chat"))
    before = [b["chat"] for b in store.role_chat_bindings().get(name, [])]
    try:
        store.bind_role_chat(name, target["chat"], target["title"])
    except KeyError as exc:
        raise ValidationError(f"no such role: {name}") from exc
    except (PermissionError, ValueError) as exc:
        raise ValidationError(str(exc)) from exc
    aid = _record_binding(store, name, before, by)
    events.publish("permissions.changed", {"kind": "role", "name": name, "chat_bound": True})
    return dict(next(item for item in roles_summary(store)["roles"] if item["name"] == name), audit=aid)


def unbind_role_chat(store: Store, payload: Dict[str, Any], by: str = "console") -> Dict[str, Any]:
    """POST /console/api/roles/chats/unbind {name, chat}: the chat no longer gives the role (hand grants stay)."""
    name = _required_text(payload.get("name"), "name").lower()
    _require_unlocked_role(name)
    _role_row(store, name)
    target = _chat_for_handle(store, _required_text(payload.get("chat"), "chat"))
    before = [b["chat"] for b in store.role_chat_bindings().get(name, [])]
    store.unbind_role_chat(name, target["chat"])
    aid = _record_binding(store, name, before, by)
    events.publish("permissions.changed", {"kind": "role", "name": name, "chat_unbound": True})
    return dict(next(item for item in roles_summary(store)["roles"] if item["name"] == name), audit=aid)


def add_role_member(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = _required_text(payload.get("name"), "name").lower()
    _require_unlocked_role(name)
    key = _required_text(payload.get("key"), "key")
    if not any(row["name"] == name for row in store.roles()):
        raise ValidationError(f"no such role: {name}")
    existing = next((row for row in store.trusted() if row["key"] == store.trusted_key(key)), None)
    person = _text(payload.get("person"), "person") or (existing or {}).get("person", "") or key
    note = (existing or {}).get("note") or ""
    held = role_names((existing or {}).get("role"))
    store.set_trust(key, person=person, role=", ".join(held + [name]), note=note)
    events.publish("permissions.changed", {"kind": "role", "name": name, "member_added": key})
    return next(item for item in roles(store) if item["name"] == name)


def remove_role_member(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = _required_text(payload.get("name"), "name").lower()
    _require_unlocked_role(name)
    key = _required_text(payload.get("key"), "key")
    existing = next((row for row in store.trusted() if row["key"] == store.trusted_key(key)), None)
    if existing and name in role_names(existing.get("role")):
        kept = [r for r in role_names(existing.get("role")) if r != name]
        store.set_trust(key, person=existing.get("person") or "", role=", ".join(kept),
                         note=existing.get("note") or "")
    events.publish("permissions.changed", {"kind": "role", "name": name, "member_removed": key})
    return next(item for item in roles(store) if item["name"] == name)


def _roles_holding_scope(store: Store) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for role in store.roles():
        for scope_name in role.get("scopes") or []:
            out.setdefault(scope_name, []).append(role["name"])
    return out


def scopes(store: Optional[Store] = None) -> List[Dict[str, Any]]:
    """Every scope in the registry, flat. `store` is optional so this can still be
    called without one; pass it to get which roles currently hold each scope."""
    roles_holding = _roles_holding_scope(store) if store is not None else {}
    return [_scope_detail(name, roles_holding=roles_holding) for name in SCOPES]


def scopes_breakdown(store: Optional[Store] = None) -> List[Dict[str, Any]]:
    """Every scope grouped by the system it belongs to (`SCOPE_TREE_SYSTEMS` in
    scopes.py / `systems` in scopes.yaml), for the console's scopes page and for the
    per-role scope picker -- the same grouped list drives both."""
    from ..gate.scopes import SCOPE_TREE_ALWAYS, SCOPE_TREE_LEAVES, SCOPE_TREE_SYSTEMS
    flat = scopes(store)
    by_system: Dict[str, List[Dict[str, Any]]] = {}
    for detail in flat:
        by_system.setdefault(detail["group"], []).append(detail)
    out = []
    for system_name in sorted(set(SCOPE_TREE_SYSTEMS) | set(by_system)):
        out.append({
            "system": system_name,
            "description": SCOPE_TREE_SYSTEMS.get(system_name, ""),
            "scopes": sorted(by_system.get(system_name, []), key=lambda d: d["name"]),
            # the decision tree the gate walks: scopes granted whenever the system is
            # picked, then one branch per question with the scopes a yes grants
            "always": list(SCOPE_TREE_ALWAYS.get(system_name, [])),
            "leaves": [{"name": leaf, "question": question, "grants": list(grants)}
                       for leaf, (question, grants) in SCOPE_TREE_LEAVES.get(system_name, {}).items()],
        })
    return out


def requests(store: Store, state: str = "") -> List[Dict[str, Any]]:
    state = (state or "").strip().lower()
    if state and state not in REQUEST_STATES:
        raise ValidationError(f"unknown request state: {state}")
    return [_request_model(row) for row in store.recent_requests(state=state)]


async def requests_view(manager: Any, state: str = "") -> List[Dict[str, Any]]:
    """GET /console/api/requests: every field requests() gives, and for each waiting ask its card as
    data (askcard.card_view: the card he gets on Telegram, in parts, the same words and buttons)."""
    state = (state or "").strip().lower()
    if state and state not in REQUEST_STATES:
        raise ValidationError(f"unknown request state: {state}")
    rows = manager.store.recent_requests(state=state)
    out = [_request_model(row) for row in rows]
    for model, row in zip(out, rows):
        if row.state == "pending":
            model["card"] = await _card(manager, row)
            # The card was laid out from the request's suggestion record: the record as it stands now.
            fresh = manager.store.get_request(int(row.id))
            model["suggestion"] = _suggestion(fresh) if fresh is not None else model.get("suggestion")
    return out


CARD_KEPT_S = 600.0         # an unchanged card is laid out again after this, for what it takes from elsewhere
_CARDS_KEPT_MAX = 200
_cards_kept: Dict[Tuple[int, int], Tuple[str, float, Dict[str, Any]]] = {}


def _card_mark(store: Store, rid: int) -> str:
    """What a waiting card is laid out from: its request, the card he has on Telegram, the other writes on it, the day
    ("7:46 PM" is "Dec 24" tomorrow). Equal marks: the same card."""
    from ..gate import readycard
    req = store.get_request(rid)
    if req is None:
        return ""
    sent = store.newest_card(rid) or {}
    carried = [getattr(store.get_request(int(e["id"])), "state", "") for e in readycard.prepared(req).get(readycard.CARRIES)
               or [] if isinstance(e, dict) and e.get("id")]
    return json.dumps([req.state, req.revision, req.summary, req.prompt, req.original_message, req.status, sent, carried,
                       time.strftime("%Y-%m-%d")], default=str, sort_keys=True)


async def _card(manager: Any, row: Request) -> Optional[Dict[str, Any]]:
    """The card of one waiting ask, laid out once for each change of it: the console reads the list again on every
    event, and laying every waiting card out each time cost over a second a read (2026-12-24)."""
    from ..gate import askcard
    rid, key = int(row.id), (id(manager.store), int(row.id))
    try:
        kept = _cards_kept.get(key)
        if kept and time.time() - kept[1] < CARD_KEPT_S and kept[0] == _card_mark(manager.store, rid):
            return dict(kept[2])
        card = await askcard.card_view(manager, row)
        if len(_cards_kept) >= _CARDS_KEPT_MAX:
            _cards_kept.clear()
        # Marked as it stands after: laying a card out may first complete its own suggestion record.
        _cards_kept[key] = (_card_mark(manager.store, rid), time.time(), card)
        return dict(card)
    except Exception:  # noqa: BLE001 - the page shows the ask its older way rather than failing
        import logging
        logging.getLogger(__name__).warning("[console] #%s card not built", row.id, exc_info=True)
        return None


# The card's own buttons beyond yes / skip / edit (askcard.console_decide does each as the tap does).
_CARD_CHOICES = {"answer", "draft", "always"}


async def answer_request(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """POST /console/api/requests/decide: his answer on a request's card in the console. Transport only: the press of
    Send is recorded here, as before, and the answer is written to the inbox as one event (gate/cardanswer.py), whose
    Decide step carries it out; this returns what that made of it."""
    request_id = payload.get("id")
    if isinstance(request_id, bool):
        raise ValidationError("id must be an integer")
    try:
        request_id = int(request_id)
    except (TypeError, ValueError):
        raise ValidationError("id must be an integer") from None
    decision = _required_text(payload.get("decision"), "decision").lower()
    if decision not in {"yes", "no", "edit"} | _CARD_CHOICES:
        raise ValidationError("decision must be yes, no, edit, answer, draft, or always")
    note = _text(payload.get("note"), "note")
    if decision == "edit" and not note:
        raise ValidationError("an edit needs a note")
    if decision in _CARD_CHOICES:
        from ..gate import askcard
        answer = payload.get("answer")
        if answer is not None and (isinstance(answer, bool) or not isinstance(answer, int)):
            raise ValidationError("answer must be the number of an answer on the card")
        if decision == "answer" and answer is None and not note:
            raise ValidationError("an answer needs a note or the number of an answer on the card")
        result = await askcard.console_decide(manager, request_id, decision, note, answer=answer)
    else:
        from ..gate import askcard, sendpress
        started = time.time()
        req = manager.store.get_request(request_id) if decision == "yes" else None
        shown = str(payload.get("card_hash") or "")
        if (req is not None and req.state == "pending" and sendpress.held_email(manager, req)
                and (not shown or shown == askcard.card_hash(req))):
            # His press of the console's own Send button on this ask's card, behind his sign-in: kept with the
            # exact call the card shows (gate/sendpress.py). The console shows only the ask's current card.
            sendpress.record(manager.store, req, surface=sendpress.CONSOLE)
        req = req or manager.store.get_request(request_id)
        if req is None:
            result = {"ok": False, "error": f"no request #{request_id}", "state": ""}
        else:
            try:
                out = await askcard.console_answer(manager, req, decision, askcard.tap_write(req, decision),
                                                   text=note, actor=_OWNER_FIRST.lower())
            except askcard._InProgress:
                # Still being carried out: said truthfully; its Decide step settles the card and publishes the
                # request's final state (gate/cardanswer.py).
                out = dict(askcard.IN_PROGRESS)
            result = {k: v for k, v in out.items() if k != "tell"}
        if result.get("ok") and not result.get("in_progress"):
            await askcard.console_settle(manager, request_id, decision, note, started)
    if result.get("ok"):
        events.publish(
            "request.state_changed",
            {"id": request_id, "state": result.get("state"), "decision": decision},
        )
    return dict(result)


# The route's earlier name (tests and callers that still use it).
decide_request = answer_request


async def retry_request_endpoint(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """POST /console/api/requests/retry: re-ask a failed request exactly as it
    was, through the manager's own retry_request (never a shortcut around
    approval) -- the same path try again in chat already uses -- owner-console
    only, same gate as every other console write.

    The retry keeps the original request's own approval standing (item C5):
    a request that was the owner's own runs again at once; a request that came
    from someone else and had needed the owner's approval is recreated pending,
    and the normal approval text goes out to the owner, exactly as a brand new
    request from that sender would. Any held-send or destructive-call
    confirmation still applies exactly as on a first run -- that happens inside
    execute() itself and is untouched here."""
    try:
        request_id = int(payload.get("id"))
    except (TypeError, ValueError):
        raise ValidationError("id must be an integer") from None
    req = manager.store.get_request(request_id)
    if req is None:
        raise ValidationError(f"no such request: {request_id}")
    if req.state != "failed":
        raise ValidationError(f"that request is {req.state}, not failed -- nothing to retry")
    approved = manager.retry_approval_for_request(req)
    try:
        new_req = manager.retry_request(req, approved=approved)
    except TaskRequired as exc:
        raise ValidationError(str(exc)) from exc
    if new_req is None:
        raise ValidationError("that request is already approved or running")
    from ..gate import stalebuttons
    await stalebuttons.settle_follow(manager, req.id)       # retried from the console: its failure's buttons are done
    if approved:
        asyncio.create_task(manager.execute(new_req))
        message = "Retrying now."
    else:
        manager.store.set_thread(new_req.chat_id, THREAD_AWAITING_OWNER)
        await manager.send_approval_text(new_req)
        message = "That needs your approval again -- sent to you."
    events.publish("requests.changed", {"id": new_req.id, "action": "retry"})
    return {"ok": True, "id": new_req.id, "needs_approval": not approved, "message": message}


async def dismiss_request_endpoint(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """POST /console/api/requests/dismiss: clear one failed request from Stuck
    without retrying it (already handled another way). The request stays
    `failed` in Runs; only a `dismissed` flag is added to its status through
    the store's own set_state. Owner-console only, like every console write."""
    try:
        request_id = int(payload.get("id"))
    except (TypeError, ValueError):
        raise ValidationError("id must be an integer") from None
    req = manager.store.get_request(request_id)
    if req is None:
        raise ValidationError(f"no such request: {request_id}")
    if req.state != "failed":
        raise ValidationError(f"that request is {req.state}, not failed -- nothing to dismiss")
    manager.store.set_state(request_id, "failed", status={**(req.status or {}), "dismissed": True})
    events.publish("requests.changed", {"id": request_id, "action": "dismiss"})
    return {"ok": True, "id": request_id, "message": "Dismissed."}


def _task_runs(requests_: List[Request]) -> List[Dict[str, Any]]:
    return [{"id": r.id, "state": r.state, "summary": r.summary or "", "created_at": r.created_at,
             "outcome": run_outcome(r)} for r in requests_]


def tasks(store: Store, started_from: str = "") -> List[Dict[str, Any]]:
    """The console's sessions. With started_from (e.g. "console"), only tasks whose first request came in there."""
    from ..gate import deps as _deps
    source = store.tasks_started_from(started_from, limit=50) if started_from else store.recent_tasks(limit=50)
    rows = [dict(row) for row in source if row]
    store.fill_display_titles(rows)
    by_task = store.console_task_requests([row.get("id") for row in rows])
    for row in rows:
        runs = _task_runs(by_task.get(int(row["id"]), []))
        row["runs"] = runs[:10]
        row["outcome"] = next((r["outcome"] for r in runs if r["outcome"] and r["outcome"].get("text")), None)
        row.update(_deps.fields(store, f"task:{int(row['id'])}"))
    return rows


# ---------------------------------------------------------------------------
# Schedules: list/create/edit/action/approve + run history, shaped exactly to
# the "Console API contract" section of SPEC.md. Nothing here is encoded in a
# front end -- cadence kinds, capability options, report wording options and
# weekday names are all served from here so a console can render its forms
# with nothing hardcoded.
# ---------------------------------------------------------------------------

CADENCE_KIND_FIELDS: Dict[str, List[str]] = {
    "once": ["at"], "every": ["minutes"], "daily": ["time"],
    "weekdays": ["time"], "weekly": ["day", "time"], "cron": ["expr"],
}
CADENCE_KIND_LABELS: Dict[str, str] = {
    "once": "Once", "every": "Every N minutes or hours", "daily": "Every day",
    "weekdays": "Weekdays", "weekly": "Weekly", "cron": "Cron (advanced)",
}
WEEKDAY_OPTIONS: List[Dict[str, str]] = [
    {"value": "mon", "label": "Monday"}, {"value": "tue", "label": "Tuesday"},
    {"value": "wed", "label": "Wednesday"}, {"value": "thu", "label": "Thursday"},
    {"value": "fri", "label": "Friday"}, {"value": "sat", "label": "Saturday"},
    {"value": "sun", "label": "Sunday"},
]
OUTCOME_LABELS: Dict[str, str] = {
    "complete": "Finished", "incomplete": "Could not finish", "failed": "Failed", "blocked": "Could not run",
    "interrupted": "Interrupted", "skipped": "Skipped",
}
# Plain words for the handful of US zones the owner actually uses; anything
# else falls back to the last path segment of the IANA name ("Europe/London"
# -> "London") rather than guessing at a word that may be wrong.
_TIMEZONE_LABELS: Dict[str, str] = {
    "America/New_York": "Eastern", "America/Chicago": "Central",
    "America/Denver": "Mountain", "America/Los_Angeles": "Pacific",
    "America/Anchorage": "Alaska", "Pacific/Honolulu": "Hawaii", "UTC": "UTC",
}
# ended-state last_outcome values the owner caused directly, versus any other
# text that led a schedule to stop (reached its until date, the model's own
# STATUS: STOP, an unanswered proposal expiring). There is no separate "why"
# column in the data model, so this is an inference from that free-text field.
_OWNER_STOPPED_OUTCOMES = {"stopped", "rejected"}


def _timezone_label(timezone_name: str) -> str:
    if timezone_name in _TIMEZONE_LABELS:
        return _TIMEZONE_LABELS[timezone_name]
    return timezone_name.rsplit("/", 1)[-1].replace("_", " ")



def _public_cadence(cadence: Any) -> Dict[str, Any]:
    """The cadence dict as the owner (or the console) should see it: no `anchor` or
    `start_now`, which are bookkeeping for cadence.next_run, not anything he set."""
    out = dict(cadence or {})
    out.pop("anchor", None)
    out.pop("start_now", None)
    return out


def _attention(schedule: Any) -> Optional[str]:
    """The one case the console calls out by name: paused specifically because no
    cadence has ever been set (never a cadence_kind at all). Any other paused reason,
    or an active schedule, has nothing to say here."""
    if schedule.state == "paused" and not schedule.cadence_kind:
        return "Tell it how often to run, then resume it."
    return None


def _capability_list(scopes: Any) -> List[Dict[str, str]]:
    return [{"scope": s, "label": schedprop.label(s)} for s in scopes]


def _scope_for_tool(tool: str) -> Optional[str]:
    for name, info in SCOPES.items():
        if tool in (info.get("tools") or []):
            return name
    return None


def _denied_list(denied: Any) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for item in denied or []:
        tool = str(item.get("tool")) if isinstance(item, dict) else str(item)
        scope = _scope_for_tool(tool)
        out.append({"tool": tool, "label": schedprop.label(scope) if scope else tool})
    return out


def _run_view(run: Dict[str, Any], timezone_name: str) -> Dict[str, Any]:
    started = run.get("started_at")
    finished = run.get("finished_at")
    duration = (finished - started) if (started is not None and finished is not None) else None
    outcome = str(run.get("outcome") or "")
    classification = run if run.get("failure_class") or outcome in ("complete", "skipped", "interrupted", "") else sched_mod.classify_failure(run, timezone_name, finished)
    return {
        "id": run["id"], "started_at": started, "started_text": _schedule_time_text(started, timezone_name),
        "failure_class": classification.get("failure_class") or "",
        "failure_reason": classification.get("failure_reason") or "", "reset_at": classification.get("reset_at"),
        "duration_seconds": duration, "outcome": outcome,
        "outcome_label": OUTCOME_LABELS.get(outcome, outcome),
        "result_line": run.get("result_line") or "", "final_status": run.get("final_status") or "",
        "denied": _denied_list(run.get("denied")), "note": run.get("note") or "",
        "cost_usd": run.get("cost_usd"), "request_id": run.get("request_id"),
    }



def _state_label(schedule: Any, running: bool) -> str:
    """The schedule's state in plain words. An approved schedule waiting for its time is "Scheduled" (the
    owner, 2026-12-21: "if i approve a task, it has to read as approved") -- never "Waiting" -- and its next
    firing is a separate field (next_run_text), not part of the state label."""
    if schedule.state == "proposed":
        return "Needs your yes"
    if schedule.state == "active":
        return "Running" if running else "Scheduled"
    if schedule.state == "paused":
        return "Paused"
    if schedule.state == "ended":
        return "Stopped" if schedule.last_outcome in _OWNER_STOPPED_OUTCOMES else "Ended"
    return schedule.state


def _paused_all(store: Store) -> bool:
    return str(store.settings().get("GATE_SCHEDULES_PAUSED", "0")).lower() in {"1", "true", "yes", "on"}


def _ran_before_history(store: Store, schedule: Any) -> bool:
    """True when `schedule` has no rows in schedule_runs at all (so the
    console has nothing to show in a run-history list) but its own
    last_outcome shows it has in fact run before -- from a time before
    schedule_runs existed. The console shows "Last ran before history was
    kept." for this, never "No runs yet." (which means it has truly never
    run)."""
    if store.schedule_runs(schedule.id):
        return False
    return bool((schedule.last_outcome or "").strip())


def _every_text(seconds: Any) -> str:
    minutes = max(1, int(round(float(seconds or 60) / 60)))
    if minutes % 60 == 0:
        hours = minutes // 60
        return "every hour" if hours == 1 else f"every {hours} hours"
    return "every minute" if minutes == 1 else f"every {minutes} minutes"


_WATCH_STATE_LABELS = {"active": "Active", "paused": "Off", "ended": "Not set up"}
_WATCH_OUTCOMES = {"complete": "complete", "failed": "failed", "not set up": "blocked"}


def _watch_last_run(schedule: Any) -> Optional[Dict[str, Any]]:
    """A code timer keeps no run history (a watch timer polls thousands of times a day): its last
    run is read from the timer itself."""
    if schedule.last_run is None:
        return None
    outcome = _WATCH_OUTCOMES.get(schedule.last_outcome, "complete" if not schedule.last_outcome else "failed")
    return {"id": 0, "started_at": schedule.last_run,
            "started_text": _schedule_time_text(schedule.last_run, schedule.timezone),
            "failure_class": "", "failure_reason": "", "reset_at": None, "duration_seconds": None,
            "outcome": outcome, "outcome_label": OUTCOME_LABELS.get(outcome, outcome),
            "result_line": "", "final_status": "", "denied": [], "note": "", "cost_usd": None,
            "request_id": None}


def _watch_view(service: Any, schedule: Any) -> Dict[str, Any]:
    """A code timer (a watched source, the goal check) in the shape of a schedule row: name, how
    often, last run, next run and state. Its only actions are pause and resume (its switch)."""
    cadence = dict(schedule.cadence or {})
    next_run = schedule.next_run if schedule.state == "active" else None
    handler = getattr(service, "code_timers", {}).get(schedule.kind)
    running = bool(handler is not None and handler.is_running(schedule))
    failing = schedule.state == "active" and schedule.consecutive_failures > 0
    return {
        "id": schedule.id, "title": schedule.title, "prompt": "", "kind": schedule.kind,
        "source": cadence.get("source") or "", "system": True,
        "state": schedule.state,
        "state_label": ("Running" if running else "Failing" if failing
                        else _WATCH_STATE_LABELS.get(schedule.state, schedule.state)),
        "cadence_kind": "every", "cadence": {"minutes": cadence.get("minutes")},
        "cadence_text": _every_text(cadence.get("seconds")), "timezone": schedule.timezone,
        "timezone_label": _timezone_label(schedule.timezone),
        "retry_at": None, "retry_text": None,
        "next_run": next_run, "next_run_text": _schedule_time_text(next_run, schedule.timezone),
        "next_run_in_seconds": (next_run - time.time()) if next_run is not None else None,
        "report_every_time": False, "report_text": "", "until": None,
        "capabilities": [], "missing_capabilities": [],
        "last_run": _watch_last_run(schedule), "run_count": schedule.run_count,
        "consecutive_failures": schedule.consecutive_failures,
        "ran_before_history": False, "attention": None, "needs_approval": False,
        "approval_request_id": None, "actions": list(service.valid_actions(schedule)),
        "repair_plan": None,
    }


def _schedule_view(store: Store, service: Any, schedule: Any, label: Optional[Callable[[str], str]] = None) -> Dict[str, Any]:
    if schedule.kind in SYSTEM_TIMER_KINDS:
        return _watch_view(service, schedule)
    running = store.request_running_for_schedule(schedule.id) is not None
    missing = schedprop.missing_capabilities(schedule.prompt, schedule.scopes)
    last = _last_non_skipped_run(store, schedule.id)
    ran_before_history = _ran_before_history(store, schedule)
    # A schedule that is not active has no next run, whatever is still sitting in the
    # next_run column (paused/ended clear it on their own route in, but this is belt
    # and suspenders: the console never shows a time that will not actually fire).
    next_run = schedule.next_run if schedule.state == "active" else None
    repair_plan = service.repair_plan(schedule.id)
    actions = list(service.valid_actions(schedule))
    attention = _attention(schedule)
    if repair_plan["needed"]:
        attention = repair_plan["sentence"]
        if "repair" not in actions:
            actions = ["repair"] + actions
    return {
        "id": schedule.id, "title": schedule.title, "prompt": schedule.prompt,
        # Where its runs report: the chat it belongs to, by name, and that chat's channel.
        "where": label(str(schedule.chat_id or "")) if label else "", "surface": _surface_word(schedule.origin_mode),
        "state": schedule.state, "state_label": _state_label(schedule, running),
        "cadence_kind": schedule.cadence_kind, "cadence": _public_cadence(schedule.cadence),
        "cadence_text": _cadence_text(schedule), "timezone": schedule.timezone,
        "timezone_label": _timezone_label(schedule.timezone),
        "retry_at": schedule.retry_at,
        "retry_text": _schedule_time_text(schedule.retry_at, schedule.timezone) if schedule.retry_at else None,
        "next_run": next_run, "next_run_text": _schedule_time_text(next_run, schedule.timezone),
        "next_run_in_seconds": (next_run - time.time()) if next_run is not None else None,
        "report_every_time": schedule.report_every_time,
        "report_text": ("Only when it ends" if schedprop.is_follow_up(schedule)
                        else "Every time it runs" if schedule.report_every_time
                        else "Only when something changed or it could not finish"),
        "until": schedule.until,
        "capabilities": _capability_list(schedule.scopes),
        "missing_capabilities": _capability_list(missing),
        "last_run": _run_view(last, schedule.timezone) if last else None,
        "ran_before_history": ran_before_history,
        "attention": attention,
        "needs_approval": schedule.state == "proposed",
        "approval_request_id": None,
        "actions": actions,
        "repair_plan": repair_plan if repair_plan["needed"] else None,
    }


def schedule_list(store: Store, service: Any) -> Dict[str, Any]:
    label = _chat_labeler(store)
    rows = [_schedule_view(store, service, schedule, label) for schedule in store.schedules()]
    # The code timers (each watched source, the goal check), listed after the owner's own schedules.
    rows += [_watch_view(service, timer) for kind in SYSTEM_TIMER_KINDS for timer in store.system_timers(kind)
             if timer.state != "ended" or kind != GOAL_TIMER]
    capability_options = [
        {"scope": name, "label": schedprop.label(name), "tools": list(info.get("tools") or [])}
        for name, info in SCOPES.items()
    ]
    cadence_kinds = [
        {"kind": kind, "label": CADENCE_KIND_LABELS[kind], "fields": CADENCE_KIND_FIELDS[kind]}
        for kind in ("once", "every", "daily", "weekdays", "weekly", "cron")
    ]
    report_options = [
        {"value": False, "label": "Only when something changed or it could not finish"},
        {"value": True, "label": "Every time it runs"},
    ]
    return {
        "schedules": rows, "paused_all": _paused_all(store), "cadence_kinds": cadence_kinds,
        "capability_options": capability_options, "report_options": report_options,
        "weekdays": WEEKDAY_OPTIONS,
    }


def schedule_runs_view(store: Store, schedule_id: int) -> Optional[Dict[str, Any]]:
    schedule = store.get_schedule(schedule_id)
    if schedule is None:
        return None
    if schedule.kind in SYSTEM_TIMER_KINDS:
        last = _watch_last_run(schedule)
        return {"runs": [last] if last else []}
    rows = store.schedule_runs(schedule.id)
    return {"runs": [_run_view(r, schedule.timezone) for r in rows]}


def _valid_timezone(value: Any) -> Optional[str]:
    text = _text(value, "timezone")
    if not text:
        return None
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        ZoneInfo(text)
    except ZoneInfoNotFoundError as exc:
        raise ValidationError(f"unknown timezone: {text}") from exc
    return text


def _until(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValidationError("until must be a number (epoch seconds) or null") from None


def _cadence_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    cadence = payload.get("cadence")
    if not isinstance(cadence, dict):
        raise ValidationError("cadence must be an object")
    return cadence


class ScheduleActionConflict(ValueError):
    """An action/approve call that is not available for a schedule's current
    state. Kept distinct from ValidationError (malformed input) because the
    console contract requires HTTP 409 here, not 400."""


async def create_schedule(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    title = _required_text(payload.get("title"), "title")
    prompt = _required_text(payload.get("prompt"), "prompt")
    cadence_kind = _required_text(payload.get("cadence_kind"), "cadence_kind")
    cadence = _cadence_payload(payload)
    try:
        cadence_mod.validate(cadence_kind, cadence)
    except cadence_mod.CadenceError as exc:
        raise ValidationError(str(exc)) from exc
    timezone = _valid_timezone(payload.get("timezone"))
    report_every_time = bool(payload.get("report_every_time"))
    until = _until(payload.get("until"))
    scopes = _scopes(payload.get("scopes"))
    task_id = manager.store.create_task(title)["id"]
    try:
        schedule = await manager.schedules.propose(
            owner=True, chat_id="owner", task_id=task_id, title=title, prompt=prompt,
            cadence_kind=cadence_kind, cadence=cadence, timezone=timezone,
            report_every_time=report_every_time, until=until, scopes=scopes,
            origin_mode="console", origin_chat_id="owner",
        )
    except ValueError as exc:
        raise ValidationError(schedprop.friendly_error(exc)) from exc
    events.publish("schedules.changed", {"id": schedule.id, "state": schedule.state})
    message = schedprop.format_proposal(schedule)
    return {"schedule": _schedule_view(manager.store, manager.schedules, schedule),
            "applied": False, "needs_approval": True, "message": message}


async def edit_schedule(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    try:
        schedule_id = int(payload.get("id"))
    except (TypeError, ValueError):
        raise ValidationError("id must be an integer") from None
    changes: Dict[str, Any] = {}
    if "title" in payload:
        changes["title"] = _required_text(payload.get("title"), "title")
    if "cadence_kind" in payload or "cadence" in payload:
        old = manager.store.get_schedule(schedule_id)
        if old is None:
            raise ValidationError(f"no such schedule: {schedule_id}")
        kind = payload.get("cadence_kind", old.cadence_kind)
        cadence = payload.get("cadence", old.cadence)
        if not isinstance(cadence, dict):
            raise ValidationError("cadence must be an object")
        try:
            cadence_mod.validate(kind, cadence)
        except cadence_mod.CadenceError as exc:
            raise ValidationError(str(exc)) from exc
        changes["cadence_kind"] = kind
        changes["cadence"] = cadence
    if "report_every_time" in payload:
        changes["report_every_time"] = bool(payload.get("report_every_time"))
    if "until" in payload:
        changes["until"] = _until(payload.get("until"))
    if "prompt" in payload:
        changes["prompt"] = _required_text(payload.get("prompt"), "prompt")
    if "scopes" in payload:
        changes["scopes"] = _scopes(payload.get("scopes"))
    try:
        result = await manager.schedules.edit(schedule_id, owner=True, changes=changes)
    except ValueError as exc:
        raise ValidationError(schedprop.friendly_error(exc)) from exc
    events.publish("schedules.changed", {"id": result["schedule"].id, "state": result["schedule"].state})
    return {"schedule": _schedule_view(manager.store, manager.schedules, result["schedule"]),
            "applied": bool(result["applied"]), "needs_approval": bool(result["needs_approval"]),
            "message": result["message"]}


async def schedule_action(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    try:
        schedule_id = int(payload.get("id"))
    except (TypeError, ValueError):
        raise ValidationError("id must be an integer") from None
    action = _required_text(payload.get("action"), "action")
    try:
        schedule = await manager.schedules.action(schedule_id, action, owner=True)
    except ValueError as exc:
        # Never the raw "<action> is not valid for a schedule that is <state>
        # (valid actions: ...)" or "missing capability: ..." service text --
        # the same plain mapping chat uses (schedcmd), so the console reads
        # the same sentence a reply in chat would.
        raise ScheduleActionConflict(_console_action_error(manager, schedule_id, action, exc)) from exc
    events.publish("schedules.changed", {"id": schedule.id, "action": action})
    return {"schedule": _schedule_view(manager.store, manager.schedules, schedule),
            "message": f"{action.replace('_', ' ')} done."}


def _console_action_error(manager: Any, schedule_id: int, action: str, exc: ValueError) -> str:
    from ..gate import schedcmd
    schedule = manager.store.get_schedule(schedule_id)
    if schedule is not None and str(exc).startswith(f"{action} is not valid for a schedule that is "):
        return schedcmd._state_error_reply(schedule, action)
    return schedprop.friendly_error(exc)


def schedule_repair_plan(manager: Any, schedule_id: int) -> Optional[Dict[str, Any]]:
    schedule = manager.store.get_schedule(schedule_id)
    if schedule is None:
        return None
    return manager.schedules.repair_plan(schedule_id)


async def schedule_repair_apply(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    try:
        schedule_id = int(payload.get("id"))
    except (TypeError, ValueError):
        raise ValidationError("id must be an integer") from None
    timing = None
    if "timing" in payload and payload["timing"] is not None:
        raw = payload["timing"]
        if not isinstance(raw, dict) or "cadence_kind" not in raw or "cadence" not in raw:
            raise ValidationError("timing must be an object with cadence_kind and cadence")
        timing = {"cadence_kind": raw["cadence_kind"], "cadence": raw["cadence"]}
    try:
        result = await manager.schedules.repair_apply(schedule_id, owner=True, timing=timing)
    except ValueError as exc:
        raise ValidationError(schedprop.friendly_error(exc)) from exc
    events.publish("schedules.changed", {"id": result["schedule"].id, "state": result["schedule"].state})
    return {"schedule": _schedule_view(manager.store, manager.schedules, result["schedule"]),
            "applied": bool(result["applied"]), "needs_approval": bool(result["needs_approval"]),
            "message": result["message"]}


def schedules_global(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The one remaining global knob: pause/resume every schedule's firing at once.
    Not part of the Console API contract's enumerated endpoints, but paused_all in
    the schedules list reads this setting, and the console keeps a toggle for it."""
    paused = payload.get("paused")
    if not isinstance(paused, bool):
        raise ValidationError("paused must be true or false")
    manager.store.set_setting("GATE_SCHEDULES_PAUSED", "1" if paused else "0")
    events.publish("schedules.changed", {"global_paused": paused})
    return schedule_list(manager.store, manager.schedules)


async def approve_schedule(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    try:
        schedule_id = int(payload.get("id"))
    except (TypeError, ValueError):
        raise ValidationError("id must be an integer") from None
    approve = payload.get("approve")
    if not isinstance(approve, bool):
        raise ValidationError("approve must be true or false")
    try:
        schedule = await manager.schedules.decide(schedule_id, approve)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    events.publish("schedules.changed", {"id": schedule.id, "state": schedule.state})
    message = "Started." if approve else "Not started."
    return {"schedule": _schedule_view(manager.store, manager.schedules, schedule), "message": message}


def task(store: Store, task_id: int) -> Optional[Dict[str, Any]]:
    # The ledger is shown whole. The limit is only a guard against a runaway table.
    row = store.task_with_events(int(task_id), limit=100000)
    if not row:
        return None
    out = dict(row)
    store.fill_display_titles([out])
    out["runs"] = _task_runs(store.console_task_requests([int(task_id)]).get(int(task_id), []))
    from . import workstreams as _ws
    out["workstream"] = _ws.task_workstreams(store, [int(task_id)]).get(int(task_id), "")
    from ..gate import deps as _deps
    out.update(_deps.fields(store, f"task:{int(task_id)}"))     # what it waits on, what waits on it
    from ..gate import task as _task
    out["facts"] = _task.facts(store, int(task_id))             # its kind, origin, runs, goal, next timer (gate/task.py)
    return out


def create_task(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The owner makes a task on the console: {"title": "...", "priority": "high", "due_at": "2027-01-04"} (the last
    two optional). The same operation a chat uses (gate/taskcmd.py)."""
    from ..gate import taskcmd
    try:
        task = taskcmd.create(manager, str(payload.get("title") or ""), surface="console", chat_id="owner",
                              priority=payload.get("priority"), due_at=payload.get("due_at"))
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    from ..gate import todos as _todos
    marks = _todos.marks({"deadline": task.due_at, "overdue": False, "priority": task.priority})
    return {"ok": True, "id": task.id, "title": task.title, "state": task.state, "meta": task.meta,
            "said": f"Added T{task.id}: {taskcmd.name_of(task)}{marks}"}


# The owner at a coding harness (scripts/task_mcp.py), 2026-12-29: it "should have access to the tasks and be able to
# manipulate those as blatbot would". These reads and changes go through the run's own tools (gate/tasktools.py,
# gate/outside.py open_work) and the owner's own commands (gate/taskcmd.py); each answer is `said`, plain text.

_NO_TASK = "No task goes by that. Read the open list for what there is."


def _owner_ask() -> Any:
    """What the run's tools are handed for a change the owner makes himself: his own thread, and no run behind it."""
    from types import SimpleNamespace
    from ..gate.manager import OWNER_THREAD
    return SimpleNamespace(id=None, chat_id=OWNER_THREAD, mode="console", sender="")


def _task_named(store: Store, said: Any, *commands: str) -> Tuple[Optional[int], Optional[Dict[str, Any]], str]:
    """(the task's id, the list entry, why not) for a reference (T12, E12) or the words of a title, looked up as each
    command would in turn. An entry comes with its task's id when it has one."""
    from ..gate import taskcmd, tasktools
    words = " ".join(str(said or "").split())
    if not words:
        raise ValidationError("say which task: its T number or the words of its title")
    entry, task_id = tasktools.find(store, words)
    if entry is not None or task_id is not None:
        return task_id, entry, ""
    for do in commands:
        found, several, entry = taskcmd.named(store, words, do)
        if several:
            return None, None, "Which one?\n" + "\n".join(f"T{int(r['id'])}: {taskcmd.name_of(r)}" for r in several)
        if found is not None or entry is not None:
            return (int(found["id"]) if found is not None else None), entry, ""
    return None, None, _NO_TASK


def _task_ref(task_id: Optional[int], entry: Optional[Dict[str, Any]]) -> str:
    return f"T{int(task_id)}" if task_id is not None else f"E{int((entry or {})['id'])}"


async def read_task(manager: Any, said: Any = "", workstream: Any = "") -> Dict[str, Any]:
    """One task as a run reads it (tasktools.run_read), or his open list as a run reads it when none is named."""
    from ..gate import outside, tasktools, todos as _todos
    if not str(said or "").strip():
        if not _todos.enabled():            # no to-do log here: the index of ongoing tasks a run starts from
            from ..gate import taskprogress
            return {"ok": True, "said": "\n".join(taskprogress.index(manager.store)) or "Nothing is open."}
        return {"ok": True, "said": await outside.open_work({"workstream": workstream}, manager, _owner_ask())}
    task_id, entry, why = _task_named(manager.store, said, "close", "reopen")
    if why:
        return {"ok": False, "said": why}
    return {"ok": True, "said": await asyncio.to_thread(
        tasktools.run_read, {"ref": _task_ref(task_id, entry)}, manager, _owner_ask())}


_TASK_UPDATE = ("done", "left", "state", "why", "note", "due", "priority", "tags")


async def update_task(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Change one task as a run does (tasktools.run_update), by the owner: {"task": "T12" or its words, and any of
    done, left, state with why, note, due, priority, tags}."""
    from ..gate import tasktools
    task_id, entry, why = _task_named(manager.store, payload.get("task"), "close", "reopen")
    if why:
        return {"ok": False, "said": why}
    args = {k: payload[k] for k in _TASK_UPDATE if payload.get(k) is not None}
    said = await tasktools.run_update({**args, "ref": _task_ref(task_id, entry)}, manager, _owner_ask(), by="owner")
    return {"ok": True, "said": said}


async def _named_task_state(manager: Any, said: Any, action: str) -> Dict[str, Any]:
    """Close, drop or reopen what a reference or his words name, as his chat command does."""
    from ..gate import outside, taskcmd, tasktools, todos as _todos
    if action not in taskcmd.ACTIONS:
        raise ValidationError(f"the action is one of {', '.join(taskcmd.ACTIONS)}")
    store, ask = manager.store, _owner_ask()
    task_id, entry, why = _task_named(store, said, action)
    if why:
        return {"ok": False, "said": why}
    word = {"close": "Closed", "drop": "Dropped", "reopen": "Reopened"}[action]
    if task_id is None and entry is not None:       # a line on his list with no task of its own
        if action == "reopen":
            return {"ok": True, "said": await tasktools.run_update(
                {"ref": _task_ref(None, entry), "state": "open"}, manager, ask, by="owner")}
        done = _todos.check_off(store, int(entry["id"]))
        return {"ok": done is not None, "said": f"{word}: {entry['title']}" if done else f"{entry['title']} is already closed."}
    task = store.get_task(int(task_id or 0))
    if outside._shared_task(store, task_id):
        return {"ok": False, "said": "Not changed: that is a standing thread many asks share, not a task."}
    if task.is_open == (action == "reopen"):
        return {"ok": False, "said": f"{taskcmd.name_of(task)} is already {'open' if task.is_open else 'closed'}."}
    task = await taskcmd.set_state(manager, int(task.id), action, chat_id="owner")
    return {"ok": True, "id": task.id, "state": task.state, "said": f"{word}: {taskcmd.name_of(task)}"}


async def set_task_state(manager: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The owner closes, drops or reopens a task on the console: {"id": 7, "action": "close" | "drop" | "reopen"}, or
    by name: {"task": "T7" or its words, "action": ...}.
    Closing ends its runs, cards and timers first, exactly as in a chat (gate/taskcmd.py)."""
    from ..gate import taskcmd
    if "id" not in payload and "task" in payload:
        return await _named_task_state(manager, payload.get("task"), str(payload.get("action") or ""))
    try:
        task_id = int(payload.get("id"))
    except (TypeError, ValueError):
        raise ValidationError("id must be a number") from None
    try:
        task = await taskcmd.set_state(manager, task_id, str(payload.get("action") or ""), chat_id="owner")
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    return {"ok": True, "id": task.id, "state": task.state, "meta": task.meta}


def set_task_meta(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The owner sets a task's own metadata: {"id": 7, "priority": "high", "due_at": "2027-01-04", "tags": [...],
    "links": [...], "parent_id": 3}. Only the fields named change; null takes one off."""
    try:
        task_id = int(payload.get("id"))
    except (TypeError, ValueError):
        raise ValidationError("id must be a number") from None
    changes = {k: v for k, v in payload.items() if k != "id"}
    if not changes:
        raise ValidationError("nothing to set")
    try:
        got = store.set_task_meta(task_id, **changes)
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    return {"ok": True, "id": task_id, "meta": got.meta}


def waits(store: Store, thing: str) -> Dict[str, Any]:
    """What one goal, goal step, task or to-do waits on and what waits on it (gate/deps.py)."""
    from ..gate import deps as _deps
    try:
        ref = _deps.normalize(thing)
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    return {"ref": ref, "name": _deps.name_of(store, ref), **_deps.fields(store, ref)}


def set_wait(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The owner records that a to-do entry, task or goal waits on something: {"waiter": "todo:7", "on": "task:3"}.
    Refused when either does not exist or it would make a loop. Nothing runs from this; it only holds."""
    from ..gate import deps as _deps
    try:
        row = _deps.add(store, str(payload.get("waiter") or ""), str(payload.get("on") or ""), origin="owner")
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    return {"ok": True, "id": int(row["id"]), "link": row["state"], **waits(store, row["waiter"])}


def clear_wait(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The owner takes a wait off: {"id": <link>}. When it was the last thing holding its waiter, the waiter goes
    on through the follow-up queue (gate/deps.py), as on any clearing."""
    from ..gate import deps as _deps
    try:
        link_id = int(payload.get("id"))
    except (TypeError, ValueError):
        raise ValidationError("id must be a number") from None
    row = _deps.remove(store, link_id, by="owner")
    if row is None:
        raise ValidationError("that wait is not open")
    return {"ok": True, "link": row["state"], **waits(store, row["waiter"])}


# ---------------------------------------------------------------------------
# Inbox, outbox and follow-up timers: read only views of the always-on loop.
# ---------------------------------------------------------------------------

def _chat_labeler(store: Store) -> Callable[[str], str]:
    known = store.known_group_chats()
    groups = {g["chat_id"]: g["title"] for g in known}
    raw_group_titles = {g["chat_id"]: f"{g.get('channel') or 'unknown'} group {g['chat_id']}" for g in known}
    names = store.console_chat_names()
    people_cache: Dict[str, str] = {}

    def label(key: str) -> str:
        key = str(key or "")
        if key in ("owner", "console:owner"):
            return _OWNER_FIRST
        if key.startswith("person:"):
            pid = key.split(":", 1)[1]
            if pid not in people_cache:
                shown = _person_display(store, pid)
                people_cache[pid] = "" if shown == pid else _phone_name(store, shown)
            return people_cache[pid]
        if key in groups:
            if groups[key] == raw_group_titles.get(key):
                from . import groups as _groups
                return _groups.member_title(_groups.group_members(store, key))
            return groups[key]
        if key in names:
            return names[key]
        bare = key.split(":", 1)[1] if ":" in key else key
        if bare in names:
            return names[bare]
        return ""
    return label


_INBOX_KIND_WORDS = {"message": "Message", "timer": "Timer", "webhook": "Webhook",
                     "schedule": "Schedule", "approval": "Your answer", "goal": "Goal", "proof": "Proof"}


def _preview_lines(text: Any) -> str:
    """A list preview keeps its line breaks (a card is a header, a body and a reply line); only runs of
    spaces collapse, and any run of blank lines is one blank line."""
    lines = [" ".join(l.split()) for l in str(text or "").replace("\r", "").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _read(text: Any) -> str:
    """A stored text as the console reads it: the gateway's own markers (the Telegram renderer's bold, quote and
    card parts) are not words and draw as boxes on any other screen, so none is left in it. One function for
    every read that returns a stored message (gate/episodes.unmark); what is stored and what Telegram gets
    do not change."""
    from ..gate import episodes
    return episodes.unmark(text)


def inbox_view(store: Store, limit: int = 200) -> Dict[str, Any]:
    label = _chat_labeler(store)
    rows = store.console_inbox(limit)
    lanes: Dict[str, Dict[str, Any]] = {}
    shown: List[Dict[str, Any]] = []        # every event with its record, for its subject and outcome (inboxfacts)
    for r in rows:
        lane = str(r.get("lane") or r.get("chat_id") or "")
        entry = lanes.setdefault(lane, {"lane": lane, "label": label(lane) or label(str(r.get("chat_id") or "")) or "Someone",
                                        "counts": {k: 0 for k in ("pending", "running", "done", "failed")},
                                        "last_at": 0.0, "events": []})
        status = str(r.get("status") or "")
        entry["counts"][status] = entry["counts"].get(status, 0) + 1
        entry["last_at"] = max(entry["last_at"], float(r.get("created_at") or 0))
        kind = str(r.get("kind") or "message")
        said = {"from": "", "own": lane in ("owner", "console:owner"), "quote": "", "text": str(r.get("preview") or "")}
        if kind == "message":
            said = _who_said(r.get("preview"), owner_lane=said["own"], lane_label=entry["label"], store=store)
        meta = json.loads(r.get("meta_json") or "{}")
        added_to = str(meta.get("added_to") or "")
        if kind == "timer" and isinstance(meta.get("proof"), dict):
            kind = "proof"          # a review of a proof, released from the follow-up queue (gate/proofreview.py)
        entry["events"].append({
            "id": r["id"], "status": status, "kind": kind,
            "kind_label": f"Added to {added_to}" if added_to else _INBOX_KIND_WORDS.get(kind, kind.title()),
            "surface": _surface_word(r.get("mode")), "where": label(str(r.get("chat_id") or "")),
            "from": said["from"], "own": said["own"], "quote": said["quote"],
            "preview": _preview_lines(said["text"][:240]), "attempts": r.get("attempts") or 0,
            "error": r.get("error") or "", "created_at": r.get("created_at"), "chars": r.get("chars") or 0,
            "started_at": r.get("started_at"), "finished_at": r.get("finished_at"),
            # One deliverable of several pictures is one item: its pictures listed (gate/localproof.py send_many).
            **({"pictures": list(meta["proof"]["pictures"])} if kind == "proof"
               and isinstance(meta["proof"].get("pictures"), list) else {}),
        })
        shown.append({"row": r, "meta": meta, "kind": kind, "event": entry["events"][-1]})
    # A short subject naming what each event belongs to, and what became of it (console/inboxfacts.py).
    from . import inboxfacts
    inboxfacts.fill(store, shown)
    _mark_held(store, lanes)
    ordered = sorted(lanes.values(), key=lambda e: (-(e["counts"]["pending"] + e["counts"]["running"]), -e["last_at"]))
    return {"counts": store.inbox_counts(), "lanes": ordered}


def _mark_held(store: Store, lanes: Dict[str, Dict[str, Any]]) -> None:
    """The message each held request (usage limit) came from carries `held`, for the console's small mark."""
    from ..gate import limithold
    try:
        held = limithold.held_requests(store)
    except Exception:  # noqa: BLE001
        return
    for req in held:
        lane = lanes.get(str(req.chat_id))
        if lane is None:
            continue
        candidates = [e for e in lane["events"] if e.get("kind") == "message" and float(e.get("created_at") or 0) <= req.created_at + 5]
        if candidates:
            max(candidates, key=lambda e: float(e.get("created_at") or 0))["held"] = True


_REPLY_BLOCK = re.compile(r"-{2,}\s*THE MESSAGE THIS REPLIES TO:[^\n]*\n(?P<quoted>.*?)(?:-{2,}\s*END OF THE REPLIED-TO MESSAGE[^\n]*?-{2,}|$)", re.I | re.S)


def _owner_names() -> List[str]:
    from inkbox_claude.instance import OWNER_FIRST, OWNER_NAME
    return [n.strip().lower() for n in (OWNER_NAME, OWNER_FIRST) if n and n.strip()]


def _is_owner_name(name: str) -> bool:
    """Whether a sender name in a routing note is the owner: his full or first name, or the short form a chat
    app shows ("Sam L" for Sam Lee)."""
    n = " ".join(name.lower().replace(".", " ").split())
    digits = re.sub(r"\D", "", n)
    own_phone = re.sub(r"\D", "", os.getenv("INKBOX_APPROVER_PHONE") or "")
    if len(digits) >= 7 and own_phone and (digits == own_phone or digits[-10:] == own_phone[-10:]) and not re.search(r"[a-z]", n):
        return True   # a WhatsApp or iMessage group names a sender by number; the owner's own number is him
    names = _owner_names()
    if n in names:
        return True
    full = names[0].split() if names else []
    parts = n.split()
    return (len(full) >= 2 and len(parts) == 2 and parts[0] == full[0]
            and full[-1].startswith(parts[1]) and len(parts[1]) >= 1)


def _phone_name(store: Any, name: Any) -> str:
    """A name as the console shows it: a name with letters stays; a phone number is the Apple Contacts name of
    whoever owns it (the name lookup of gate/contactnames), else the name kept for a group sender who is nobody
    Blatbot has a record for (gate/heardnames: Apple Contacts, then the platform's contact book), and nothing when
    nobody knows it. Never a number."""
    text = " ".join(str(name or "").split())
    if not text or re.search(r"[^\W\d_]", text):
        return text
    if len(re.sub(r"\D", "", text)) < 7:
        return text
    if store is None:
        return ""
    try:
        known = store.name_for_phone(text)
    except Exception:  # noqa: BLE001
        known = ""
    if known:
        return known
    try:
        from ..gate import heardnames
        return heardnames.name(store, text)
    except Exception:  # noqa: BLE001
        return ""


def graph_names(store: Any, view: Dict[str, Any]) -> Dict[str, Any]:
    """A memory-graph read as the console draws it: a node, a hit or a fact's other end whose name is a phone
    number shows the name the store knows for that number (the same lookup an episode's sender uses), and
    shows no name when nobody knows it: the node keeps its place and its colour, unlabelled, and no number
    is ever put on the screen. Any other name is returned whole. The cached read is not changed."""
    seen: Dict[str, str] = {}

    def shown(name: Any) -> str:
        key = str(name or "")
        if key not in seen:
            seen[key] = _phone_name(store, key)
        return seen[key]

    out = dict(view)
    if isinstance(out.get("nodes"), list):
        out["nodes"] = [dict(n, name=shown(n.get("name"))) for n in out["nodes"]]
    if isinstance(out.get("results"), list):
        out["results"] = [dict(r, name=shown(r.get("name"))) for r in out["results"] if shown(r.get("name"))]
    if "name" in out and isinstance(out.get("facts"), list):
        out["name"] = shown(out["name"])
        out["facts"] = [dict(f, other=dict(f["other"], name=shown(f["other"].get("name"))))
                        if isinstance(f.get("other"), dict) else f for f in out["facts"]]
    return out


def _who_said(raw: Any, owner_lane: bool = False, lane_label: str = "", store: Any = None) -> Dict[str, Any]:
    """One stored inbound message as a thread draws it: who said it (the name in a group message's routing
    note, else the person the chat is with), whether that is the owner, the one line of the message it
    replies to, and the words alone (no routing note, no replied-to block). The note and the block are the
    bot's plumbing; dropping them without keeping the sender is what made every group message read as the
    owner's own."""
    from ..gate import ownertext
    text = str(raw or "")
    group, sender, rest = ownertext.split_group_tag(text)
    quote = ""
    m = _REPLY_BLOCK.search(rest)
    if m:
        quoted = [ln.strip() for ln in m.group("quoted").split("\n") if ln.strip() and not ln.strip().startswith("---")]
        quote = quoted[0] if quoted else ""
        rest = (rest[:m.start()] + rest[m.end():]).strip()
    sender = (sender or "").strip()
    if sender:
        own = _is_owner_name(sender)
    else:
        own = owner_lane
        sender = "" if owner_lane else lane_label
    sender = "" if own else _phone_name(store, sender)
    return {"from": sender, "own": own, "quote": quote[:200], "text": rest}


_OUTBOX_KIND_WORDS = {"reply": "Reply", "schedule": "Schedule", "proactive": "On its own",
                      "approval": "Approval ask", "notice": "Notice", "review": "Proof review"}


def _session_item(store: Store, row: Dict[str, Any]) -> Dict[str, Any]:
    """An Outbox item on the Claude Code session surface (gate/sessionloop.py): who it goes to, and its sent,
    delivered and acted times, read from the item itself."""
    from ..gate import sessionloop
    try:
        full = store.get_outbox(int(row["id"]))
    except Exception:  # noqa: BLE001
        full = None
    got = sessionloop.item_of(full)
    payload = got.get("payload") or {}
    origin = payload.get("origin") or {}
    states = got.get("states") or []
    first = lambda s: next((x.get("at") for x in states if x.get("state") == s), None)  # noqa: E731
    name = origin.get("session") or f"session {str(origin.get('session_id') or '')[:8]}"
    return {"to": f"{name} on {origin.get('host')}" if origin.get("host") else name,
            "session": {"session": origin.get("session") or "", "host": origin.get("host") or "",
                        "agent": origin.get("agent") or "", "why": got.get("why") or "review",
                        "verdict": (payload.get("review") or {}).get("verdict") or "",
                        "sent_at": first("sent"), "delivered_at": (got.get("delivered") or {}).get("at"),
                        "acted_at": (got.get("acted") or {}).get("at"),
                        "states": [{"state": x.get("state"), "at": x.get("at")} for x in states]}}


def outbox_view(store: Store, limit: int = 200) -> Dict[str, Any]:
    label = _chat_labeler(store)
    rows = []
    for r in store.console_outbox(limit):
        kind = str(r.get("kind") or "reply")
        # An approval ask's preview is its card as stored (the console draws it as a line that opens Approvals); every
        # other message is its words with no gateway marker in them.
        words = r.get("preview") if kind == "approval" else _read(r.get("preview"))
        rows.append({
            "id": r["id"], "status": str(r.get("status") or ""), "kind": kind,
            "kind_label": _OUTBOX_KIND_WORDS.get(kind, kind.title()),
            "to": label(str(r.get("chat_id") or "")) or str(r.get("target") or "Someone"), "surface": _surface_word(r.get("mode")),
            # How a thread draws the row: an ask waiting on the owner's yes is a line that opens Approvals, a note
            # the owner turned off (never delivered) is a quiet line, everything else is what was said.
            "shown_as": "ask" if kind == "approval" else "quiet" if str(r.get("mode") or "") == "quiet" or str(r.get("status") or "") == "quiet" else "message",
            "preview": _preview_lines(words), "attempts": r.get("attempts") or 0,
            "error": r.get("last_error") or "", "not_before": r.get("not_before") or 0, "chars": r.get("chars") or 0,
            # A message that is a run's raw failure comes with the one plain sentence a thread draws instead of it.
            "failed_line": cleantext.failure_line(_read(r.get("preview"))) if cleantext.is_raw_failure(r.get("preview")) else "",
            "created_at": r.get("created_at"), "sent_at": r.get("sent_at"),
        })
        if str(r.get("mode") or "") == "session":
            rows[-1].update(_session_item(store, r))
    return {"counts": store.outbox_counts(), "rows": rows}


MESSAGE_TEXT_CAP = 200


def message_texts(store: Store, inbox_ids: List[int], outbox_ids: List[int]) -> Dict[str, Dict[str, str]]:
    """Whole text of listed messages, for the thread views (the lists carry a short preview).
    Read only. Text that may hold patient data is withheld, credentials are masked: the same
    rules the memory graph read applies."""
    from ..gate import macfiles
    got = store.console_message_texts(inbox_ids[:MESSAGE_TEXT_CAP], outbox_ids[:MESSAGE_TEXT_CAP])

    def clean(text: str) -> str:
        if macfiles._PHI.search(text):
            return "[withheld]"
        return cleantext.clean_text(_read(text), code=True)
    return {k: {str(i): clean(t) for i, t in rows.items()} for k, rows in got.items()}


MEDIA_MAX_BYTES = 25 * 1024 * 1024


def _phi_around(store: Any, name: str) -> bool:
    """Whether the message a file arrived with sits in a chat, a session or a workstream whose name may concern
    patient data: the file is then withheld whatever its own chat says."""
    from ..gate import macfiles
    if store is None or not name:
        return False
    try:
        label = _chat_labeler(store)
        with store._lock:
            events = [dict(r) for r in store._db.execute(
                "SELECT task_id, chat_id FROM task_events WHERE text LIKE ? LIMIT 8", (f"%{name}%",)).fetchall()]
            for e in events:
                names = [label(str(e.get("chat_id") or "")) if e.get("chat_id") else ""]
                row = store._db.execute(
                    "SELECT t.title, t.display_title, w.name AS ws FROM tasks t LEFT JOIN workstreams w ON w.id = t.workstream_id "
                    "WHERE t.id=?", (int(e["task_id"]),)).fetchone() if e.get("task_id") else None
                if row:
                    names += [str(row["title"] or ""), str(row["display_title"] or ""), str(row["ws"] or "")]
                if any(macfiles._PHI.search(n or "") for n in names):
                    return True
    except Exception:  # noqa: BLE001
        return False
    return False


def media_lookup(ref: str, store: Any = None) -> Dict[str, Any]:
    """The stored photo a message's photo mark points at: {"path", "mime"} to serve it, {"phi": True} for a
    file whose chat, name or place may concern patient data (never served), or {} when it is not kept.
    The mark carries only a short hash of the file's name (cleantext.photo_ref); nothing else names a file."""
    from .. import filestore
    from ..gate import macfiles
    if not re.fullmatch(r"ph-[0-9a-f]{12}", str(ref or "")):
        return {}
    try:
        index = filestore.load_index()
    except Exception:  # noqa: BLE001
        return {}
    for stored, ent in index.items():
        paths = [str(ent.get("path") or "")] + [str(p) for p in ent.get("also_at") or []]
        paths.append(filestore.file_path(stored, ent))
        hit = next((p for p in paths if p and cleantext.photo_ref(p) == ref), "")
        if not hit:
            continue
        mime = str(ent.get("content_type") or "").split(";")[0].strip().lower()
        ext = os.path.splitext(hit)[1].lower()
        if not (mime.startswith("image/") or ext in filestore.IMAGE_EXT):
            return {}
        label = " ".join(str(v or "") for v in (ent.get("chat"), ent.get("original_name"), stored, hit, ent.get("sender")))
        if macfiles._PHI.search(label) or _phi_around(store, os.path.basename(hit)):
            return {"phi": True}
        real = next((p for p in paths if p and os.path.isfile(p) and cleantext.photo_ref(p) == ref), "")
        if not real or os.path.getsize(real) > MEDIA_MAX_BYTES:
            return {}
        import mimetypes
        return {"path": real, "mime": mime if mime.startswith("image/") else (mimetypes.guess_type(real)[0] or "image/jpeg")}
    return {}


def rename_task(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    """The owner renames a session by hand: stored as it was typed (secrets masked), and never overwritten
    by the generated name."""
    try:
        task_id = int(payload.get("id"))
    except (TypeError, ValueError):
        raise ValidationError("id must be a number") from None
    title = cleantext.whole_words(cleantext.clean_text(str(payload.get("title") or "")), 12)
    if not title:
        raise ValidationError("title is required")
    if not store.set_display_title(task_id, title, "owner"):
        raise ValidationError("no such session")
    return {"ok": True, "title": title}


def followups_view(store: Store, limit: int = 100) -> Dict[str, Any]:
    """Every follow-up timer, each with its state worked out now (timerstate.followup_status): the page shows
    "state_label", never the stored status word."""
    from . import timerstate
    label = _chat_labeler(store)
    records = store.console_followups(limit)
    runs = store.followup_runs(records) if hasattr(store, "followup_runs") else {}
    ctx = store.followup_context(records) if hasattr(store, "followup_context") else {}
    tasks, asks, notes = ctx.get("tasks", {}), ctx.get("requests", {}), ctx.get("cancel_notes", {})
    now = time.time()
    rows = []
    for r in records:
        shown = timerstate.followup_status(r, runs.get(int(r["id"])), now)
        ask = asks.get(int(r.get("request_id") or 0), {})
        tid = int(r.get("task_id") or 0)
        reason = shown["reason"] or (notes.get(tid, "") if shown["state"] == "cancelled" else "")
        rows.append({
            "id": r["id"], "task_id": r.get("task_id"), "request_id": r.get("request_id"),
            "kind": str(r.get("kind") or ""),
            "status": str(r.get("status") or ""), "note": r.get("note") or "",
            # Its short name: the name its task already has (the session's title), never the note cut short.
            "name": tasks.get(tid, ""),
            "for": label(str(r.get("chat_id") or "")) or str(r.get("requester") or "Someone"), "due_at": r.get("due_at"),
            "surface": _surface_word(ask.get("mode")), "asked_by": ask.get("sender_name") or "",
            "message": timerstate.followup_message(r.get("note") or ""),
            "created_at": r.get("created_at"), "fired_at": r.get("fired_at"), "result": r.get("result") or "",
            "state": shown["state"], "state_label": shown["label"], "at": shown["at"],
            "answer_request_id": shown["request_id"], "reason": reason,
        })
    pending = sum(1 for r in rows if r["status"] == "pending")
    return {"available": bool(getattr(store, "followups_available", True)), "pending": pending, "rows": rows}


def _standing_path(gateway: Any) -> Path:
    cfg = getattr(gateway, "cfg", None)
    configured = str(getattr(cfg, "gate_standing_path", "") or "").strip()
    if configured:
        return Path(configured)
    from ..config import state_dir
    return Path(os.getenv("GATE_STANDING_PATH") or (state_dir() / "standing.md"))


def _instructions_view(path: Path) -> Dict[str, Any]:
    try:
        text = path.read_text("utf-8")
        updated = path.stat().st_mtime
    except OSError:
        return {"available": False, "paragraphs": [], "words": 0, "updated_at": None}
    paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text) if p.strip()]
    return {"available": True, "paragraphs": [p[:600] for p in paragraphs[:40]],
            "paragraph_count": len(paragraphs), "words": len(text.split()), "updated_at": updated}


def _vault_notes_view(root: Optional[Path] = None, recent: int = 8) -> Dict[str, Any]:
    from ..gate import vaultscopes
    root = root or vaultscopes.vault_dir()
    if not root.is_dir():
        return {"available": False, "total": 0, "sections": [], "recent": []}
    sections: Dict[str, int] = {}
    files: List[tuple] = []
    for path in root.rglob("*.md"):
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        section = rel.parts[0] if len(rel.parts) > 1 else "Loose notes"
        sections[section] = sections.get(section, 0) + 1
        try:
            files.append((path.stat().st_mtime, path.stem, section))
        except OSError:
            continue
    files.sort(reverse=True)
    return {
        "available": True, "total": sum(sections.values()),
        "sections": [{"name": name, "count": n} for name, n in sorted(sections.items(), key=lambda kv: -kv[1])],
        "recent": [{"title": title, "section": section, "updated_at": mtime} for mtime, title, section in files[:recent]],
    }


def memory_view(gateway: Any, store: Store, *, notes_root: Optional[Path] = None) -> Dict[str, Any]:
    """What Blatbot holds between runs, read-only: the user's standing instructions, the
    vault notes it may read, stored messages, what it reported back, task progress, and the
    state of its long-term graph memory. Counts and titles only, except the instructions."""
    stats = store.console_memory_stats()
    pending_writes = 0
    try:
        pending_writes = graphmem._queue.qsize()
    except Exception:  # noqa: BLE001 - a count is optional
        pending_writes = 0
    return {
        "instructions": _instructions_view(_standing_path(gateway)),
        "notes": _vault_notes_view(notes_root),
        "messages": stats["messages"],
        "reported": {"by_kind": {_OUTBOX_KIND_WORDS.get(k, k.title()): n for k, n in stats["sent_by_kind"].items()},
                     "total": sum(stats["sent_by_kind"].values())},
        "tasks": {**stats["tasks"], "latest": [
            {**t, "title": " ".join(str(t.get("title") or "").split())[:200]} for t in stats["tasks"]["latest"]]},
        "graph": {"enabled": graphmem.enabled(), "pending_writes": pending_writes,
                  "recall_seconds": graphmem.RECALL_TIMEOUT, "max_facts": graphmem.MAX_FACTS},
        "access": memory_access(store),
    }


def memory_access(store: Store) -> List[Dict[str, Any]]:
    """Who can read each part of what Blatbot keeps, in plain words, from the live roles."""
    try:
        view = knowledge_access(store)
    except Exception:  # noqa: BLE001 - the page still shows its counts
        return []
    others = [p for p in view["people"] if not p["you"]]
    note_readers = [p for p in others if p["notes"]["level"] != "none"]
    mem_readers = [p for p in others if p["memory"]["level"] != "own"]

    def who(rows: List[Dict[str, Any]], what: Callable[[Dict[str, Any]], str]) -> List[Dict[str, str]]:
        groups: Dict[str, List[str]] = {}
        for r in rows:
            groups.setdefault(what(r), []).append(r["name"])
        return [{"reach": k, "people": ", ".join(v), "count": str(len(v))} for k, v in groups.items()]

    return [
        {"part": "Instructions", "readers": "You set them. Every run follows them.", "who": []},
        {"part": "User notes", "readers": ("You. " + (f"{len(note_readers)} other " + _plural(len(note_readers), "person", "people")
                                                         + " through a role." if note_readers else "Nobody else."))
                                           + " Never in a group chat.",
         "who": who(note_readers, lambda r: ", ".join(r["notes"]["folders"]) or r["notes"]["text"])},
        {"part": "Graph memory", "readers": "You, everywhere but group chats. Everyone else: their own conversations"
                                            + (f"; {len(mem_readers)} reach further." if mem_readers else ".")
                                            + " A group chat: its own conversation.",
         "who": who(mem_readers, lambda r: r["memory"]["text"])},
        {"part": "Past messages", "readers": "Each chat sees its own history. You see every chat.", "who": []},
        {"part": "Reported", "readers": "What went to each person stays in their chat.", "who": []},
        {"part": "Task progress", "readers": "You see every task in your own chats. Others see tasks they are on. "
                                             "A group sees tasks it worked on.", "who": []},
    ]


def pages_view(limit: int = 200) -> Dict[str, Any]:
    """The formatted web pages Blatbot has published for long answers, newest first, from
    the sidecar files next to each page. Read-only; expired pages are left out."""
    import json as _json
    from ..gate import pages as pages_mod
    now = time.time()
    rows: List[Dict[str, Any]] = []
    try:
        directory = pages_mod.pages_dir()
        metas = list(directory.glob("*.json"))
    except OSError:
        metas = []
    base = pages_mod.public_base()
    for meta in metas:
        try:
            info = _json.loads(meta.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        token = meta.stem
        if not pages_mod.TOKEN_RE.match(token) or float(info.get("expires") or 0) <= now:
            continue
        page = meta.with_suffix(".html")
        try:
            size = page.stat().st_size
        except OSError:
            continue
        path = f"{pages_mod.PAGE_PATH_PREFIX}{token}"
        rows.append({"token": token, "title": str(info.get("title") or "Untitled page"), "created_at": info.get("created"),
                     "expires_at": info.get("expires"), "bytes": size,
                     "url": f"{base}{path}" if base else path})
    rows.sort(key=lambda r: -(float(r["created_at"] or 0)))
    return {"audience": pages_mod.audience(), "days": pages_mod._ttl_days(), "pages": rows[:limit]}


def _tail_errors(path: Path, *, max_bytes: int = 64 * 1024, limit: int = 30) -> List[str]:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            text = handle.read(max_bytes).decode("utf-8", errors="replace")
    except OSError:
        return []
    lines = text.splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]
    interesting = [
        line for line in lines
        if " ERROR " in line or " CRITICAL " in line or "Traceback (most recent call last)" in line
    ]
    return interesting[-limit:]


def health(gateway: Any, store: Store) -> Dict[str, Any]:
    started_at = float(getattr(gateway, "_console_started_at", time.time()))
    state_dir = Path(os.getenv("INKBOX_CLAUDE_HOME") or (Path.home() / ".inkbox-claude"))
    public_url = str(getattr(gateway, "_public_url", "") or "")
    tunnel = getattr(gateway, "_tunnel", None)
    return {
        "tunnel": {
            "connected": bool(public_url or tunnel),
            "url": public_url,
            "mode": "configured" if public_url and tunnel is None else "managed",
        },
        "uptime_seconds": max(0, int(time.time() - started_at)),
        "last_restart": started_at,
        "interrupted_runs": store.interrupted_request_count(),
        "recent_errors": _tail_errors(state_dir / "gateway.log"),
        "inbox": _safe_counts(store, "inbox_counts"),
        "outbox": _safe_counts(store, "outbox_counts"),
    }


def _safe_counts(store: Store, name: str) -> Dict[str, int]:
    try:
        return dict(getattr(store, name)())
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# Overview: the Home page's single source of rows -- stuck / running / done
# today / coming up -- every sentence and label built here, never in the
# front end. See the "Builder P5" brief in SPEC.md for the full contract.
# ---------------------------------------------------------------------------



def _request_summary(request: Request) -> Dict[str, Any]:
    """A trimmed request shape for the home page: no original message, no raw tool
    output -- just what a calm overview needs to show and link to."""
    return {
        "id": request.id,
        "sender": request.sender_name or request.sender,
        "surface": request.mode,
        "summary": request.summary or "",
        "title": cleantext.clean_title(request.summary) or "Run",
        "state": request.state,
        "created_at": request.created_at,
        "updated_at": request.updated_at,
    }


def _part_words(key: str) -> str:
    """A graph node's code name as words: pick_task -> Pick task."""
    words = str(key).replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def architecture(_gateway: Any, store: Any) -> Dict[str, Any]:
    """The parts of the gateway the console's Overview draws that no other read lists, and
    whether each is active now: the decide step's graph nodes, the run engines, the memory
    layers and the topics that decide whether an unprompted message is sent. Read only.
    Every part is looked up from the code that runs it, so a new graph node, memory layer or
    notify topic is listed without a console change. One part that cannot be read is left
    out; the rest still answer."""
    parts: List[Dict[str, Any]] = []

    def add(group: str, key: str, name: str, active: Any, **extra: Any) -> None:
        parts.append({"group": group, "key": key, "name": name, "active": bool(active), **extra})

    def guarded(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - one unreadable part never hides the others
            import logging
            logging.getLogger(__name__).warning("[console] architecture: the %s parts could not be read (%s: %s)",
                                                fn.__name__, type(exc).__name__, exc)

    from ..gate import settings as gate_settings

    def decide() -> None:
        from ..gate import decidegraph
        on = bool(gate_settings.get("GATE_DECIDE_GRAPH"))
        # Each step also carries what it does and what does it (decidegraph.STEPS): the
        # console shows them when the step is opened.
        step = lambda key: dict(decidegraph.STEPS.get(key) or {})  # noqa: E731
        for key in decidegraph.graph().get_graph().nodes:
            if not str(key).startswith("__"):
                add("decide", str(key), _part_words(key), on, **step(str(key)))
        add("decide", "workstream_sort", "Workstream sort", True, **step("workstream_sort"))
        # A goal's work enters the event inbox as the goal's own event and is decided here (gate/goalwork.py).
        from ..gate import goals as gate_goals
        add("decide", "goal_events", "Goal events", gate_goals.enabled(), **step("goal_events"))
        # A review of a proof comes back from the follow-up queue and is decided here (gate/proofreview.py).
        add("decide", "proof_events", "Proof reviews", bool(gate_settings.get("GATE_FOLLOWUPS")),
            **step("proof_events"))

    def runs() -> None:
        import shutil
        from ..gate import workers
        engine = str(gate_settings.get("GATE_EXECUTOR") or "claude").lower()
        add("runs", "executor", "Jev" if engine == "jev" else "Claude Code", True)
        add("runs", "coding_agents", "Coding agents", shutil.which("tmux") is not None)
        add("runs", "dev_work", "Dev work", True)
        add("runs", "file_worker", "File worker", workers.available())
        add("runs", "build_proof", "Build proof", True)

    def memory() -> None:
        from ..gate import hosttools, learned
        add("memory", "task_ledger", "Task ledger", True)
        add("memory", "brain_graph", "Brain graph", graphmem.enabled())
        add("memory", "notes_vault", "Notes vault", hosttools.vault_dir().is_dir())
        add("memory", "learned_notes", "Learned notes", learned.enabled())
        add("memory", "owner_context", "Owner context", True)

    def speaking() -> None:
        from ..gate import notify
        for topic, (switch, _what) in notify.TOPICS.items():
            add("speaking", switch, _part_words(topic), notify.allowed(topic))

    for fn in (decide, runs, memory, speaking):
        guarded(fn)
    return {"parts": parts}


_SURFACE_NAMES = {"telegram": "Telegram", "imessage": "iMessage", "whatsapp": "WhatsApp", "sms": "SMS", "email": "Email",
                  "voice": "Voice", "phone": "Phone", "console": "Console"}
_TIMER_NAMES = {"schedule": "Schedule", "followup": "Follow-up"}


def results(_gateway: Any, store: Any) -> Dict[str, Any]:
    """What finished work produced, today and over the last 7 days: the kinds (gate/results.py
    KINDS) with their counts, and each result with its kind, the task's plain title, when, where it
    came from, whether it passed through an ask, and a pull request link when it has one. A thin
    read over gate/results.py, which decides every value; this adds only the name of where each
    came from. No message bodies, no addresses, no phone numbers: titles, kinds, names, times and
    pull request links only."""
    from ..gate import results as gate_results
    from . import prepared
    out = gate_results.summary(store)
    for row in out["results"]:
        src = row["source"]
        if src["kind"] == "source":
            name = prepared.SOURCES.get(src["key"], {}).get("title") or _part_words(src["key"])
        elif src["kind"] == "timer":
            name = _TIMER_NAMES.get(src["key"], _part_words(src["key"]))
        else:
            name = _SURFACE_NAMES.get(src["key"], _part_words(src["key"]))
        row["source"] = {**src, "name": name}
    return out


def home(gateway: Any, store: Store) -> Dict[str, Any]:
    """Everything the Home page shows, already shaped, counted, sorted and worded.
    No message bodies and no secrets: summaries, names, handles, channels, states,
    counts and timestamps only."""
    gateway_health = health(gateway, store)

    pending = store.pending()  # oldest first
    oldest = pending[0] if pending else None
    needs_you = {
        "count": len(pending),
        "oldest": _request_summary(oldest) if oldest else None,
    }

    running = store.recent_requests(state="running", limit=50)
    right_now = {
        "running_count": len(running),
        "running": [_request_summary(r) for r in running[:5]],
        "gateway_up": True,  # this response itself proves the gate answered
        "tunnel_connected": bool(gateway_health["tunnel"]["connected"]),
    }

    recent = store.recent_requests(limit=8)  # newest first
    recent_activity = [_request_summary(r) for r in recent]

    # schedule_list() builds the full console view (actions, capabilities, run
    # history) via ScheduleService; Home only needs the worded cadence and the
    # next few firings, so it reads the store directly rather than paying for
    # that whole shape.
    active_schedules = store.schedules(states=["active"])
    now = time.time()
    upcoming = sorted(
        (
            {
                "id": s.id,
                "title": s.title,
                "cadence": _cadence_text(s),
                "next_run": s.next_run,
                "state": s.state,
            }
            for s in active_schedules
            if s.next_run and s.next_run >= now
        ),
        key=lambda s: s["next_run"],
    )[:5]
    coming_up = {
        "schedules_paused": _paused_all(store),
        "next": upcoming,
    }

    people_rows = people(store)
    role_rows = roles(store)
    people_summary = {
        # store.list_people() is what the People page itself counts (linked
        # people only); people(store) above also yields one row per
        # not-yet-linked directory contact, which is why that count ran
        # ahead of what People showed -- this field always matches it.
        "total": len(store.list_people()),
        "with_role": sum(1 for row in people_rows if [r for r in held_role_names(row) if r != Store.DEFAULT_ROLE]),
        "roles": [{"name": r["name"], "members": r["people_count"]} for r in role_rows],
        "last_sync": people_last_sync(store),
    }

    contacts = sorted(
        (row for row in people_rows if (row.get("last_seen") or 0) and row["key"] not in {"", None}),
        key=lambda row: -(row.get("last_seen") or 0),
    )[:6]
    recent_contacts = [
        {
            "key": row["key"],
            "person": row.get("person") or row["key"],
            "channels": row.get("channels") or [],
            "last_seen": row.get("last_seen") or 0,
        }
        for row in contacts
    ]

    return {
        "needs_you": needs_you,
        "right_now": right_now,
        "recent_activity": recent_activity,
        "coming_up": coming_up,
        "people": people_summary,
        "recent_contacts": recent_contacts,
    }

# ---------------------------------------------------------------------------
# Roles summary: plain-English "who can do what" view of the roles/scopes
# registry, for the Roles page. Never emits a raw scope name to the owner --
# only ask phrases, labels and system labels built from them.
# ---------------------------------------------------------------------------

from ..gate.scopes import ASK as _SCOPE_ASK
from ..gate.scopes import SCOPE_TREE_SYSTEMS as _SYS_LABELS

NOTES_SYSTEM = "vault"


def _ask_for(scope_name: str) -> str:
    """The owner-facing phrase for one scope: the registry's `ask` field, or a
    generated one for a discovered vault:<folder> note-folder scope."""
    if scope_name in _SCOPE_ASK:
        return _SCOPE_ASK[scope_name]
    if scope_name.startswith("vault:"):
        from ..gate.knowledge import folder_title
        return f"read your notes in {folder_title(scope_name, SCOPES)}"
    return SCOPES.get(scope_name, {}).get("description") or scope_name


# Short labels for the systems of the scope tree: the generic ones here, the owner's own connections
# from the private folder ("system_labels").
_SYSTEM_SHORT_LABEL = {
    "second_brain": "Second brain",
    "blatbot_inkbox": f"{_ASSISTANT}'s inbox and contacts",
    "club_websites": "Club websites",
    "public_web": "Public web",
    "server": "The server",
    "coolify": "Coolify",
    "pension_filings": "Pension filings",
    **{str(k): str(v) for k, v in (private("api", "system_labels", {}) or {}).items()},
}


def _system_label(system_name: str) -> str:
    """A short plain label for a system, never the long registry description
    (SCOPE_TREE_SYSTEMS values are full sentences meant for the Jev prompt, not
    a UI label)."""
    if system_name in _SYSTEM_SHORT_LABEL:
        return _SYSTEM_SHORT_LABEL[system_name]
    return system_name.replace("_", " ").strip().capitalize()


def _join_phrases(phrases: List[str]) -> str:
    phrases = [p for p in phrases if p]
    if not phrases:
        return ""
    if len(phrases) == 1:
        return phrases[0]
    if len(phrases) == 2:
        return f"{phrases[0]} and {phrases[1]}"
    return ", ".join(phrases[:-1]) + f", and {phrases[-1]}"


def _system_scope_sets() -> Dict[str, Dict[str, set]]:
    """system -> {"read": {...}, "change": {...}, "send": {...}} of scope names,
    derived from each scope's registry `read` flag and `_scope_kind` (which also
    distinguishes "send" scopes -- those that let Blatbot speak as itself --
    from plain write scopes), grouped by SCOPE_SYSTEM (the system each scope was
    declared under in scopes.yaml). The vault system is excluded here: notes are
    modeled separately (see `_notes_view`), not as a tri-level system."""
    out: Dict[str, Dict[str, set]] = {}
    for name, spec in SCOPES.items():
        system = SCOPE_SYSTEM.get(name)
        if not system or system == NOTES_SYSTEM or system == "second_brain":
            continue
        kind = _scope_kind(name, spec)
        bucket = out.setdefault(system, {"read": set(), "change": set(), "send": set()})
        if kind == "send":
            bucket["send"].add(name)
        elif kind == "read":
            bucket["read"].add(name)
        else:
            bucket["change"].add(name)
    return out


def _system_level_labels(sets: Dict[str, set]) -> List[Dict[str, str]]:
    levels = [{"value": "none", "label": "Nothing"}, {"value": "read", "label": "Read"}]
    if sets["change"]:
        levels.append({"value": "change", "label": "Read and change"})
    return levels


def _role_system_view(held: set, system: str, sets: Dict[str, set]) -> Dict[str, Any]:
    read_set, change_set, send_set = sets["read"], sets["change"], sets["send"]
    non_send = read_set | change_set
    held_non_send = held & non_send
    if not held_non_send:
        level = "none"
    elif held_non_send == read_set and read_set:
        level = "read"
    elif held_non_send == non_send and non_send:
        level = "change"
    else:
        level = "custom"
    level_label = {"none": "Nothing", "read": "Read", "change": "Read and change", "custom": "Custom"}[level]
    phrases = [_ask_for(s) for s in sorted(held_non_send)] if level == "custom" else []
    send = bool(held & send_set)
    send_label = _ask_for(next(iter(send_set))) if send_set else None
    return {
        "system": system,
        "system_label": _system_label(system),
        "level": level,
        "level_label": level_label,
        "send": send,
        "send_label": send_label,
        "phrases": phrases,
    }


def _vault_scope_names() -> List[str]:
    """Every scope that is part of the notes model: the whole-vault scope
    (vault_read, declared under the second_brain system) plus every discovered
    per-folder scope (declared under the "vault" system at refresh time)."""
    folders = sorted(name for name, system in SCOPE_SYSTEM.items() if system == NOTES_SYSTEM)
    return ["vault_read"] + folders


def _notes_view(held: set) -> Dict[str, Any]:
    folder_scopes = [s for s in _vault_scope_names() if s != "vault_read"]
    held_whole = "vault_read" in held
    folders = [{"scope": s, "label": _ask_for(s), "on": s in held} for s in folder_scopes]
    held_any_folder = any(f["on"] for f in folders)
    if held_whole:
        level, text = "all", "All notes."
    elif held_any_folder:
        level = "some"
        names = [f["label"] for f in folders if f["on"]]
        text = "Some folders: " + _join_phrases(names) + "."
    else:
        level, text = "none", "No notes."
    return {"level": level, "folders": folders, "text": text}


MEMORY_LEVELS = (("own", "Own conversations"), ("groups", "Plus every group chat"), ("all", "Every conversation"))


def _memory_access_view(held: set, label: Optional[Callable[[str], str]] = None) -> Dict[str, Any]:
    """What one role or person reaches in Blatbot's long-term memory, in plain words. Their
    own conversations always; `memory:groups` adds every group chat, `memory:all` every
    conversation Blatbot has had (the owner's included), `memory:chat:<id>` one named chat."""
    grants = sorted(s for s in held if graphmem.is_memory_scope(s))
    low = {g.lower() for g in grants}
    chats = [g.split(":", 2)[2] for g in grants if g.lower().startswith("memory:chat:")]
    names = [(label(c) if label else "") or "one other chat" for c in chats]
    if "memory:all" in low:
        level, text = "all", "Every conversation, yours included."
    elif "memory:groups" in low:
        level, text = "groups", "Their own conversations and every group chat."
    else:
        level, text = "own", "Their own conversations only."
    if names and level != "all":
        text = text[:-1] + ", plus " + _join_phrases(names) + "."
    # Subject grants (`memory:topic:<subject>`, gate/memtopics.py): what Blatbot knows about one
    # subject area from any chat, read-only, never patient details or credentials.
    from ..gate import memtopics
    subjects = [graphmem.grant_subject(g) for g in grants if graphmem.grant_subject(g)]
    subject_labels = [memtopics.label(s) for s in subjects if memtopics.known(s)]
    if subject_labels and level != "all":
        text = text[:-1] + ", plus what Blatbot knows about " + _join_phrases(subject_labels) + "."
    return {"level": level, "text": text, "chats": names, "subjects": subject_labels,
            "grants": [g for g in grants if graphmem.grant_subject(g)]}


def _person_can_text(scope_names: List[str]) -> str:
    phrases = [_ask_for(s) for s in sorted(set(scope_names))]
    if not phrases:
        return "Asks you for everything."
    return "Can, without asking you: " + _join_phrases(phrases) + "."


def _role_can_text(role_name: str, phrases: List[str]) -> str:
    if role_name in LOCKED_ROLES:
        return "Full control (you)."
    if not phrases:
        return "Members cannot do anything without asking you."
    return "Members can, without asking you: " + _join_phrases(phrases) + "."


def _plural(n: int, singular: str, plural: str) -> str:
    return singular if n == 1 else plural


def _people_count_text(n: int) -> str:
    return f"{n} " + _plural(n, "person", "people")


def _roles_summary_sources(store: Store) -> List[Dict[str, Any]]:
    role_count = len(store.roles())
    member_total = len({m.get("key") for row in store.roles() for m in _role_members(store, row["name"])})
    scope_count = len(SCOPES)
    folder_count = len(_vault_scope_names()) - 1  # exclude the whole-vault scope itself
    folder_count = max(folder_count, 0)
    return [
        {
            "label": "Roles and their members",
            "detail": f"this console's database: {role_count} " + _plural(role_count, "role", "roles")
            + f", {_people_count_text(member_total)} with at least one role",
        },
        {
            "label": "Abilities",
            "detail": f"{_ASSISTANT}'s permission registry: {scope_count} " + _plural(scope_count, "ability", "abilities"),
        },
        {
            "label": "Note folders",
            "detail": f"your vault's folders: {folder_count} " + _plural(folder_count, "folder", "folders"),
        },
    ]


def _role_actions(name: str) -> List[str]:
    """Which of rename/delete/create apply to this role row. Creating a new
    role is always possible and is not blocked by any one role being locked,
    so every row carries it; the locked (owner) role is the only one that
    cannot be renamed or deleted."""
    if name in LOCKED_ROLES:
        return ["create"]
    return ["create", "rename", "delete"]


def roles_summary(store: Store) -> Dict[str, Any]:
    """The owner-facing "who can do what" view: every role described in plain
    English, with no raw scope name anywhere in the payload."""
    sets_by_system = _system_scope_sets()
    people_rows = store.trusted()
    label = _chat_labeler(store)
    out_roles: List[Dict[str, Any]] = []
    for row in store.roles():
        name = row["name"]
        held = set(row.get("scopes") or [])
        systems_view = [_role_system_view(held, system, sets) for system, sets in sorted(sets_by_system.items())]
        phrases: List[str] = []
        for sv in systems_view:
            if sv["level"] == "custom":
                phrases.extend(sv["phrases"])
            elif sv["level"] in ("read", "change"):
                sets = sets_by_system[sv["system"]]
                scope_pool = sets["read"] if sv["level"] == "read" else (sets["read"] | sets["change"])
                phrases.extend(_ask_for(s) for s in sorted(held & scope_pool))
            if sv["send"]:
                phrases.append(sv["send_label"])
        notes = _notes_view(held)
        memory = _memory_access_view(held, label)
        if name in LOCKED_ROLES:
            notes = {**notes, "level": "all", "text": "All notes."}
            memory = {"level": "all", "text": "Every conversation.", "chats": []}
        if notes["level"] == "all":
            phrases.append("read all of your notes")
        elif notes["level"] == "some":
            phrases.extend(_ask_for(s) for s in _vault_scope_names() if s in held and s != "vault_read")
        members = _role_members(store, name, people_rows)
        member_models = [{"person_id": m.get("key") or "", "name": m.get("person") or "",
                          "hand": bool(m.get("hand", True)), "chats": list(m.get("chats") or [])} for m in members]
        out_roles.append({
            "name": name,
            "locked": name in LOCKED_ROLES,
            "description_text": _LOCKED_ROLE_DESCRIPTION.get(name, row.get("note") or ""),
            "member_count": len(member_models),
            "members": member_models,
            "can_text": _role_can_text(name, phrases),
            "systems": systems_view,
            "notes": notes,
            "memory": memory,
            "actions": _role_actions(name),
            "chats": [] if name in LOCKED_ROLES else _role_chats(store, name),
            "saved_texts": [] if name in LOCKED_ROLES else _role_saved_texts(store, name),
        })

    systems_payload = []
    for system, sets in sorted(sets_by_system.items()):
        systems_payload.append({
            "system": system,
            "system_label": _system_label(system),
            "levels": _system_level_labels(sets),
            "has_send": bool(sets["send"]),
            "send_label": _ask_for(next(iter(sets["send"]))) if sets["send"] else None,
        })
    note_folders = [{"scope": s, "label": _ask_for(s)} for s in _vault_scope_names() if s != "vault_read"]

    return {
        "roles": out_roles,
        "systems": systems_payload,
        "note_folders": note_folders,
        "memory_levels": [{"value": v, "label": l} for v, l in MEMORY_LEVELS],
        "sources": _roles_summary_sources(store),
        "bindable_chats": bindable_chats(store),
    }


_UNKNOWN_ROLE = "there is no role by that name"
_UNKNOWN_SYSTEM = "that is not a system in the registry"
_UNKNOWN_LEVEL = "that is not a level this system offers"
_LOCKED_ROLE_MSG = "that role is built in and cannot be changed here"


def _role_row(store: Store, name: str) -> Dict[str, Any]:
    row = next((r for r in store.roles() if r["name"] == name), None)
    if row is None:
        raise ValidationError(_UNKNOWN_ROLE)
    return row


def _role_by_name(store: Store, name: str) -> Dict[str, Any]:
    for item in roles_summary(store)["roles"]:
        if item["name"] == name:
            return item
    raise ValidationError(_UNKNOWN_ROLE)


def _affects_text(role_row: Dict[str, Any], store: Store) -> str:
    members = _role_members(store, role_row["name"])
    n = len(members)
    names = [m.get("person") or "" for m in members]
    if n == 0:
        return "This changes what 0 people can do."
    return f"This changes what {_people_count_text(n)} can do: " + _join_phrases(names) + "."


def roles_set_level(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = _required_text(payload.get("role"), "role").lower()
    system = _required_text(payload.get("system"), "system")
    level = _required_text(payload.get("level"), "level")
    if name in LOCKED_ROLES:
        raise ValidationError(_LOCKED_ROLE_MSG)
    row = _role_row(store, name)
    sets_by_system = _system_scope_sets()
    if system not in sets_by_system:
        raise ValidationError(_UNKNOWN_SYSTEM)
    if level not in ("none", "read", "change"):
        raise ValidationError(_UNKNOWN_LEVEL)
    sets = sets_by_system[system]
    if level == "change" and not sets["change"]:
        raise ValidationError(_UNKNOWN_LEVEL)
    held = set(row.get("scopes") or [])
    non_send = sets["read"] | sets["change"]
    held = held - non_send
    if level == "read":
        held |= sets["read"]
    elif level == "change":
        held |= sets["read"] | sets["change"]
    store.set_role(name, sorted(held), row.get("note") or "")
    events.publish("permissions.changed", {"kind": "role", "name": name, "system": system, "level": level})
    result = _role_by_name(store, name)
    result["affects_text"] = _affects_text(_role_row(store, name), store)
    return result


def roles_set_send(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = _required_text(payload.get("role"), "role").lower()
    system = _required_text(payload.get("system"), "system")
    on = bool(payload.get("on"))
    if name in LOCKED_ROLES:
        raise ValidationError(_LOCKED_ROLE_MSG)
    row = _role_row(store, name)
    sets_by_system = _system_scope_sets()
    if system not in sets_by_system:
        raise ValidationError(_UNKNOWN_SYSTEM)
    send_set = sets_by_system[system]["send"]
    if not send_set:
        raise ValidationError("that system has nothing to send with")
    held = set(row.get("scopes") or [])
    if on:
        held |= send_set
    else:
        held -= send_set
    store.set_role(name, sorted(held), row.get("note") or "")
    events.publish("permissions.changed", {"kind": "role", "name": name, "system": system, "send": on})
    result = _role_by_name(store, name)
    result["affects_text"] = _affects_text(_role_row(store, name), store)
    return result


def roles_set_notes(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = _required_text(payload.get("role"), "role").lower()
    level = _required_text(payload.get("level"), "level")
    folders = payload.get("folders") or []
    if name in LOCKED_ROLES:
        raise ValidationError(_LOCKED_ROLE_MSG)
    row = _role_row(store, name)
    if level not in ("none", "some", "all"):
        raise ValidationError(_UNKNOWN_LEVEL)
    vault_names = set(_vault_scope_names())
    held = set(row.get("scopes") or []) - vault_names
    if level == "all":
        held.add("vault_read")
    elif level == "some":
        wanted = {f for f in folders if isinstance(f, str) and f in vault_names and f != "vault_read"}
        held |= wanted
    store.set_role(name, sorted(held), row.get("note") or "")
    events.publish("permissions.changed", {"kind": "role", "name": name, "notes": level})
    result = _role_by_name(store, name)
    result["affects_text"] = _affects_text(_role_row(store, name), store)
    return result


def roles_set_memory(store: Store, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Set how far a role's members reach in long-term memory: own conversations, plus
    every group chat, or every conversation. One-chat grants (memory:chat:<id>) stay."""
    name = _required_text(payload.get("role"), "role").lower()
    level = _required_text(payload.get("level"), "level")
    if name in LOCKED_ROLES:
        raise ValidationError(_LOCKED_ROLE_MSG)
    row = _role_row(store, name)
    if level not in {v for v, _ in MEMORY_LEVELS}:
        raise ValidationError(_UNKNOWN_LEVEL)
    held = {s for s in (row.get("scopes") or []) if s.lower() not in ("memory:all", "memory:groups")}
    if level in ("all", "groups"):
        held.add(f"memory:{level}")
    store.set_role(name, sorted(held), row.get("note") or "")
    events.publish("permissions.changed", {"kind": "role", "name": name, "memory": level})
    result = _role_by_name(store, name)
    result["affects_text"] = _affects_text(_role_row(store, name), store)
    return result


KNOWLEDGE_RULES = [
    {"title": "You", "text": "Every note and every conversation, in your own chats."},
    {"title": "Someone else", "text": "Their own conversations, plus the note folders and memory their roles grant."},
    {"title": "A group chat", "text": "That group's own conversation only, whoever is talking, you included. "
                                      "No notes, no other chat, no task from outside the group."},
    {"title": "Asking for more", "text": "A run can ask for one note folder by name. It waits for your yes, "
                                         "except in a direct chat with someone whose role already holds that folder."},
    {"title": "Approve everything", "text": "Never opens a note folder by itself."},
    {"title": "Writing", "text": "Each conversation is filed under its own chat. Nothing writes to your notes."},
]


def knowledge_access(store: Store) -> Dict[str, Any]:
    """Who reads the owner's notes and Blatbot's memory, per person: the union of their
    roles' grants and their own, in plain words (gate/knowledge.py holds the rule)."""
    roles_by_name = {r["name"]: set(r.get("scopes") or []) for r in store.roles()}
    label = _chat_labeler(store)
    people: Dict[str, Dict[str, Any]] = {}
    for row in store.trusted():
        pid = row.get("person_id") or ""
        if not pid or pid in people:
            continue
        people[pid] = {"person_id": pid, "name": row.get("person") or "",
                       "roles": held_role_names(row), "own": set(row.get("scopes") or [])}
    commander = store.commander_person_id()
    out: List[Dict[str, Any]] = []
    for pid, p in people.items():
        held = set(p["own"])
        for rn in p["roles"]:
            held |= roles_by_name.get(rn, set())
        is_you = pid == commander or "commander" in p["roles"]
        if is_you:
            notes = {"level": "all", "text": "All notes.", "folders": []}
            memory = {"level": "all", "text": "Every conversation.", "chats": []}
        else:
            notes = _notes_view(held)
            memory = _memory_access_view(held, label)
        from_roles = [rn for rn in p["roles"] if any(knowledge_scope(s) for s in roles_by_name.get(rn, set()))]
        out.append({"person_id": pid, "name": p["name"], "you": is_you,
                    "roles": [rn.capitalize() for rn in p["roles"]],
                    "notes": {"level": notes["level"], "text": notes["text"],
                              "folders": [f["label"] for f in notes.get("folders", []) if f.get("on")]},
                    "memory": memory,
                    "own_grant": bool([s for s in p["own"] if knowledge_scope(s)]),
                    "via": [rn.capitalize() for rn in from_roles]})
    rank = {"all": 0, "groups": 1, "some": 1, "own": 2, "none": 3}
    out.sort(key=lambda r: (not r["you"], rank.get(r["notes"]["level"], 3), rank.get(r["memory"]["level"], 3),
                            r["name"].lower()))
    reach = [r for r in out if not r["you"] and (r["notes"]["level"] != "none" or r["memory"]["level"] != "own")]
    return {"rules": KNOWLEDGE_RULES, "people": out,
            "counts": {"people": len(out), "reach_notes": sum(1 for r in out if not r["you"] and r["notes"]["level"] != "none"),
                       "reach_memory": sum(1 for r in out if not r["you"] and r["memory"]["level"] != "own"),
                       "beyond_own": len(reach)}}


def knowledge_scope(name: str) -> bool:
    return str(name).startswith("vault") or graphmem.is_memory_scope(name)


def roles_who_can(store: Store, q: str) -> Dict[str, Any]:
    words = [w.lower() for w in (q or "").split() if w.strip()]
    if not words:
        return {"matches": []}
    roles_holding = _roles_holding_scope(store)
    matches: List[Dict[str, Any]] = []
    for name, spec in SCOPES.items():
        phrase = _ask_for(name)
        system = SCOPE_SYSTEM.get(name, "")
        haystack = " ".join([phrase, spec.get("description") or "", _system_label(system)]).lower()
        if not all(w in haystack for w in words):
            continue
        role_names_holding = roles_holding.get(name, [])
        if not role_names_holding:
            continue
        role_entries = []
        for rn in role_names_holding:
            members = _role_members(store, rn)
            member_models = [{"person_id": m.get("key") or "", "name": m.get("person") or ""} for m in members]
            display = "You" if rn in LOCKED_ROLES else rn
            role_entries.append({"name": display, "members": member_models})
        matches.append({"phrase": phrase, "roles": role_entries})
    return {"matches": matches}
