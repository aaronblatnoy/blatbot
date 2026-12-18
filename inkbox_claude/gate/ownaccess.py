"""A person's own access: what the owner said to always allow for one person, from a card that asked him
about someone else's access.

The owner (2026-12-17), of two cards asking him about a request from someone he had given roles: "should
always allow. if i gave him access that's it, i gave access", "or at least give me the option to hit always
allow if it's not saved as such."

Two cards ask him about someone else's access, and both carry Always allow beside the action for this one time
and Skip:
  * the card for a request nothing of which is inside the asker's access (status "outside_roles"), and
  * the card for a running request's access ask (status "access_request").
Always allow does what the first button does and saves the scopes the card asks about for that one person, so
the same ask never comes to him again.

Where it is kept: a person's permissions are their roles and nothing else (store.py: no person holds a scope
directly). The saved access is a role that stands for that one person (the same shape the direct grants were
moved into, store.migrate_direct_scopes), named for them and marked in its note, which only they hold. Never a
change to a shared role's scopes: a role may have many members. So resolve_handles, permhook.role_covers, the
console's People page and its roles list all see it with nothing beside them, and it is taken away where his
other grants are (the role off the person, the role deleted, or "stop letting <person> ...").

Never saved: an owner-only scope (scopes.OWNER_ONLY_SCOPES), the assistant's own admin scope, anything that is
not a registry scope. When every scope the card asks about is one of those, the card has no Always allow; when
some are, the button saves only the others and the card says which were not saved.

A scope that permits writes may be saved (his explicit choice); it changes nothing about which single calls are
held: a send to other people, a delete and every other held call still asks per call (permhook decides that).

Every save is recorded in the grants audit the console's grant changes use (brainoverrides.record_grants): who
was given what, when, and from which request.
"""
from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST  # noqa: F401

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

STATUS_KEY = "own_access_for"         # on a request: {"handles": [...], "name": "..."} of the person it asks about
NOTE_MARK = "own:"                    # in the own role's note: "own:<person id>"
WORDS = ("always", "always allow")    # his typed answer on the card's thread that does what the button does


# ---- which scopes may be saved ---------------------------------------------------------------------------------

def savable(scopes: Iterable[str]) -> Tuple[List[str], List[str]]:
    """(the scopes that may be saved for someone, the ones that may not): never an owner-only scope, the admin
    scope, or a name the registry does not know."""
    from .scopes import BLATBOT_ADMIN_SCOPE, OWNER_ONLY_SCOPES, SCOPES
    keep: List[str] = []
    kept_back: List[str] = []
    for s in dict.fromkeys(str(x) for x in (scopes or []) if str(x or "").strip()):
        if s in SCOPES and s not in OWNER_ONLY_SCOPES and s != BLATBOT_ADMIN_SCOPE:
            keep.append(s)
        else:
            kept_back.append(s)
    return keep, kept_back


def asked_scopes(req: Any) -> List[str]:
    """The scopes a card asks him about for someone else: a running request's access ask (what its asker's roles
    did not cover), else what a new request needs beyond the asker's access."""
    status = getattr(req, "status", None) or {}
    ask = status.get("access_request") or {}
    if ask:
        return [str(s) for s in (ask.get("uncovered") or ask.get("scopes") or []) if s]
    return [str(s) for s in (status.get("outside_roles") or []) if s]


def _stamped(handles: Iterable[str]) -> List[str]:
    """The handles a person can be known by (store.resolve_handles matches only these kinds)."""
    from .store import Store
    return [str(h) for h in handles or [] if Store.guess_contact_kind(str(h or "")) in ("telegram", "email", "phone")]


def for_card(handles: Iterable[str], name: str) -> Dict[str, Any]:
    """What a card that asks him about someone's access keeps, so its Always allow knows whom it is for."""
    return {"handles": _stamped(handles), "name": " ".join(str(name or "").split())}


def offer(req: Any) -> Optional[Dict[str, Any]]:
    """{"save": [...], "kept": [...], "handles": [...], "name": ...} when this waiting card asks him about
    someone else's access and something of it may be saved for them; None otherwise (no Always allow)."""
    status = getattr(req, "status", None) or {}
    who = status.get(STATUS_KEY) or {}
    if not isinstance(who, dict) or not who.get("handles"):
        return None
    if status.get("owner_deferral") or status.get("suggestion_id") or status.get("confirm_start"):
        return None
    if (status.get("confirm") or {}).get("tool"):
        return None
    save, kept = savable(asked_scopes(req))
    if not save:
        return None
    return {"save": save, "kept": kept, "handles": list(who["handles"]), "name": str(who.get("name") or "")}


# ---- the person and their own role -----------------------------------------------------------------------------

def _person(store: Any, handles: List[str], name: str) -> Optional[Dict[str, Any]]:
    """The one person these handles are, made now (with those handles) when nobody holds them yet. None on a
    conflict (two people) or for the owner himself."""
    found = store.resolve_handles(handles)
    if found.get("conflict"):
        return None
    pid = str(found.get("person_id") or "")
    if not pid:
        if not handles:
            return None
        person = store.create_person(display=name or handles[0])
        for h in handles:
            try:
                store.add_contact(person["id"], store.guess_contact_kind(h), h, source="always allow")
            except PermissionError:
                logger.warning("[access] a handle of the asker could not be attached; nothing saved")
                return None
        pid = person["id"]
    if pid == store.commander_person_id():
        return None
    return store.get_person(pid)


def own_role(store: Any, person: Dict[str, Any]) -> Optional[str]:
    """The role that stands for this one person's own access, when they hold one: marked with their id in its
    note, held by them and by nobody else."""
    from .store import role_names
    held = set(role_names(person.get("role")))
    mark = f"{NOTE_MARK}{person['id']}"
    for r in store.roles():
        if r["name"] in held and mark in str(r.get("note") or "") and not _others_hold(store, r["name"], person["id"]):
            return r["name"]
    return None


def _others_hold(store: Any, role: str, pid: str) -> bool:
    from .store import role_names
    return any(p.get("id") != pid and role in role_names(p.get("role")) for p in store.list_people())


def _new_role_name(store: Any, person: Dict[str, Any]) -> str:
    base = " ".join(f"{person.get('display') or 'someone'}'s own access".split()).lower()[:60]
    taken = {r["name"] for r in store.roles()}
    name, n = base, 2
    while name in taken:
        name, n = f"{base} {n}", n + 1
    return name


def save(store: Any, handles: List[str], name: str, scopes: Iterable[str], *, request_id: int = 0,
         by: str = "") -> Optional[Dict[str, Any]]:
    """Save `scopes` (only those savable) as this person's own access. Returns {"person_id", "name", "role",
    "saved", "kept"}, or None when there is nobody to save it for."""
    from . import accesscmd
    keep, kept = savable(scopes)
    if not keep:
        return None
    person = _person(store, _stamped(handles), name)
    if person is None:
        return None
    from .store import role_names
    before_roles = role_names(person.get("role"))
    role = own_role(store, person)
    old_scopes: List[str] = []
    if role:
        old_scopes = sorted(next((r.get("scopes") or [] for r in store.roles() if r["name"] == role), []))
    else:
        role = _new_role_name(store, person)
    new_scopes = sorted(set(old_scopes) | set(keep))
    note = (f"{person.get('display') or 'One person'}'s own access ({NOTE_MARK}{person['id']}): what "
            f"{_OWNER_FIRST} said to always allow for them. Only they hold it.")
    store.set_role(role, new_scopes, note)
    roles = [r for r in before_roles if r != accesscmd.BASELINE_ROLE]
    if role not in roles:
        roles.append(role)
    accesscmd._write_person(store, person, roles=roles)
    accesscmd._publish("permissions.changed", {"kind": "role", "name": role})
    source = f"Always allow on request #{int(request_id)}" if request_id else "Always allow"
    who = by or _OWNER_FIRST
    try:
        from . import brainoverrides
        brainoverrides.record_grants("role", role, {"scopes": old_scopes}, {"scopes": new_scopes},
                                     by=f"{who}: {source} for {person['id']}")
        if roles != before_roles:
            brainoverrides.record_grants("person", person["id"], {"roles": before_roles}, {"roles": roles},
                                         by=f"{who}: {source}")
    except Exception:  # noqa: BLE001 - the grant stands; a missing audit row is logged loudly
        logger.exception("[access] the grant to %s was saved but not recorded in the audit", person["id"])
    logger.info("[access] %s: saved %s as their own access (role %s) from request #%s",
                person["id"], keep, role, request_id)
    return {"person_id": person["id"], "name": person.get("display") or name, "role": role,
            "saved": keep, "kept": kept}


# ---- what he reads -----------------------------------------------------------------------------------------------

def approved_line(name: str, saved: Iterable[str], kept: Iterable[str] = ()) -> str:
    """The card's outcome after Always allow: "Approved. Dana Ruiz may now always read the club's files." and,
    when some of what it asked about cannot be saved, which."""
    from . import schedprop
    who = " ".join(str(name or "").split()) or "They"
    line = f"Approved. {who} may now always {schedprop.short_labels(list(saved))}."
    kept = list(kept or [])
    if kept:
        line += f" Not saved: {schedprop.short_labels(kept)}, which only you may use."
    return line


REFUSED = "This one is asked every time. Nothing was remembered."


async def always(manager: Any, rid: int, *, source: str) -> Dict[str, Any]:
    """Always allow on a card that asks him about someone's access: the card's action, once, as its first button
    does (decide_request "yes"), then the access saved for that person. {"ok", "state", "line", "error"}."""
    req = manager.store.get_request(int(rid))
    if req is None:
        return {"ok": False, "state": "", "line": "", "error": "This ask no longer exists."}
    if req.state != "pending":
        return {"ok": False, "state": req.state, "line": "", "error": manager.already_text(req)}
    found = offer(req)
    if found is None:
        return {"ok": False, "state": req.state, "line": "", "error": REFUSED}
    out = await manager.decide_request(int(rid), "yes", actor=f"{_OWNER_FIRST}", source=source)
    if not out.get("ok"):
        fresh = manager.store.get_request(int(rid)) or req
        return {"ok": False, "state": fresh.state, "line": "",
                "error": str(out.get("error") or manager.already_text(fresh))}
    saved = save(manager.store, found["handles"], found["name"], found["save"], request_id=int(rid),
                 by=f"{_OWNER_FIRST} ({source})")
    if saved is None:
        return {"ok": True, "state": str(out.get("state") or ""), "line": "Approved. Nothing was saved for later.",
                "error": ""}
    return {"ok": True, "state": str(out.get("state") or ""), "error": "",
            "line": approved_line(saved["name"] or found["name"], saved["saved"], found["kept"])}


def typed_always(text: str) -> bool:
    """His words on the card's thread that mean the Always allow button: "always" or "always allow"."""
    return " ".join(re.sub(r"[.!]+$", "", str(text or "")).lower().split()) in WORDS
