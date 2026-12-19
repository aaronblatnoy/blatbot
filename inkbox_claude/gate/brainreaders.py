"""Who can read what in long-term memory, for the console: each fact's access mark and its readers,
and what one reader's recall returns for a query ("view as").

Nothing here decides access. A reader's memory groups come from graphmem.groups_for_grants (the core of
graphmem.readable_groups, the rule every live turn uses), a fact's readers from graphmem.readable_by
(the filter every live recall uses), an episode's readers from episodes.allowed (the rule every episode
read uses), and "view as" runs graphmem.search itself. So what the console shows is what the bot does.

Readers:
  owner              every chat (readable_groups gives the approver None);
  person:<id>        a person on record, as when they talk to the bot directly: their direct chats plus
                     their roles' `memory:` entries, and their own correspondence by their contacts
                     (gate/brainaccess.correspondent; the owner's own record reads as the owner);
  role:<name>        someone holding only that role, with no chats of their own (and the kept texts shared with it);
  team:<team>        someone holding only the team's role (`memory:team:<team>`);
  chat:<chat id>     a group chat: that group's own conversation (readable_groups with is_group), and the kept texts
                     shared with a role it is bound to.

Any error resolving a reader gives that reader nothing (fails closed). Read-only.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from . import brainaccess, graphmem

KINDS = ("owner", "person", "role", "team", "chat")
LOCKED_ROLES = ("commander",)
CACHE_S = 60.0

_lock = threading.Lock()
_cache: Dict[str, Any] = {"at": -1e9, "key": None, "table": []}


def groups_of(store: Any, kind: str, ref: str = "") -> Optional[List[str]]:
    """One reader's memory groups (None = every chat). [] for anything unknown or on any error."""
    kind, ref = str(kind or ""), str(ref or "").strip()
    try:
        if kind == "owner":
            return None
        if kind == "person":
            person = store.get_person(ref) if ref else None
            if not person or not person.get("id"):
                return []
            pid = str(person["id"])
            if pid == (store.commander_person_id() or ""):
                return None
            return graphmem.groups_for_grants(store, store.memory_grants_for_person(pid), person_id=pid)
        if kind == "role":
            role = next((r for r in store.roles() if r["name"] == ref.lower()), None)
            if role is None:
                return []
            if role["name"] in LOCKED_ROLES:
                return None
            grants = [s for s in role.get("scopes") or [] if graphmem.is_memory_scope(s)]
            return graphmem.groups_for_grants(store, grants, roles=_with_texts(store, role["name"]))
        if kind == "team":
            if not brainaccess.known(ref):
                return []
            return graphmem.groups_for_grants(store, [brainaccess.grant(ref)], roles=_with_texts(store, ref))
        if kind == "chat":
            return [graphmem.group_for(ref)] + graphmem.chat_role_keys(store, ref) if ref else []
    except Exception as exc:  # noqa: BLE001 - an unresolved reader reads nothing
        graphmem._log_error("reader view", exc)
        return []
    return []


def _with_texts(store: Any, role: str) -> List[str]:
    """[role] when a kept text is shared with it now (its holders read that text: brainaccess.text_readable), else []:
    a role that opens nothing still reads nothing. Raises on a store error (groups_of fails closed)."""
    if not hasattr(store, "texts_shared_with") or not getattr(store, "saved_texts_available", True):
        return []
    return [role] if store.texts_shared_with([role]) else []


def readers(store: Any) -> Dict[str, List[Dict[str, str]]]:
    """Everyone the console can show as a reader: people on record (the owner's own record left out:
    he reads everything), roles, teams and group chats. Ids and names only."""
    commander = ""
    try:
        commander = store.commander_person_id() or ""
    except Exception:  # noqa: BLE001
        commander = ""
    people = [{"id": p["id"], "name": str(p.get("display") or "")} for p in store.list_people()
              if p.get("id") and p["id"] != commander]
    roles = [{"id": r["name"], "name": r["name"]} for r in store.roles() if r["name"] not in LOCKED_ROLES]
    teams = [{"id": t, "name": t} for t in brainaccess.TEAMS]
    chats = [{"id": c, "name": ""} for c in store.memory_group_chats()]
    return {"people": people, "roles": roles, "teams": teams, "chats": chats}


def _table(store: Any) -> List[Tuple[str, str, Optional[List[str]]]]:
    """(kind, id, groups) for every reader, cached a minute (people and roles change rarely)."""
    now = time.monotonic()
    with _lock:
        if _cache["key"] is store and now - float(_cache["at"]) < CACHE_S:
            return _cache["table"]
    found = readers(store)
    table = [(kind, r["id"], groups_of(store, kind, r["id"]))
             for kind, rows in (("person", found["people"]), ("role", found["roles"]),
                                ("team", found["teams"]), ("chat", found["chats"]))
             for r in rows]
    with _lock:
        _cache.update(at=now, key=store, table=table)
    return table


def clear_cache() -> None:
    with _lock:
        _cache["at"] = -1e9


PLURAL = {"person": "people", "role": "roles", "team": "teams", "chat": "chats"}


def prepare(facts: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, List[Any]]]]:
    """One page of facts made ready for the read rule, once for every reader it is checked for: the facts read from the
    graph store given the memory service's own sources (memorigin.with_sources: one POST /entity-edges/by-uuid per 200
    facts that name a chat-message item, none when no fact does), then their items' origins worked out once
    (memorigin.of_facts: at most one POST /episodes/by-uuid per 200 items not already known). (facts, fact uuid ->
    origins), the origins None when they could not be worked out (then each reader's check works them out itself and
    fails closed as always). The route absent, slow or failing leaves a fact as it was: no item ids, owner only.
    Never raises; never starts a process."""
    from . import memorigin
    try:
        facts, _how = memorigin.with_sources(facts)
    except Exception as exc:  # noqa: BLE001 - the facts as they were: their items stay unconfirmed
        graphmem._log_error("fact sources", exc)
        facts = [dict(f) for f in facts]
    shared = [f for f in facts if f.get("uuid") and f.get("group_id") == graphmem.SHARED_GROUP]
    try:
        got = memorigin.of_facts(shared, graphmem.ORIGIN_TIMEOUT)
    except Exception:  # noqa: BLE001 - not worked out: each check fails closed on its own
        return facts, None
    return facts, {str(f["uuid"]): o for f, o in zip(shared, got)}


def label_of(fact: Dict[str, Any], origins: Optional[Dict[str, List[Any]]] = None) -> Dict[str, Any]:
    """graphmem.fact_label with the origins prepare() worked out for it, when it has them."""
    mine = (origins or {}).get(str(fact.get("uuid") or "")) if origins is not None else None
    return graphmem.fact_label(fact, origins=mine) if mine is not None else graphmem.fact_label(fact)


def who_reads_facts(store: Any, facts: List[Dict[str, Any]], overrides: bool = True,
                    origins: Optional[Dict[str, List[Any]]] = None) -> Dict[str, Dict[str, List[str]]]:
    """fact uuid -> {"people": [...], "roles": [...], "teams": [...], "chats": [...]} (ids): every reader
    graphmem.readable_by keeps the fact for. The owner is not listed (he reads everything). overrides=False:
    the readers of the default rule alone, the most an override on the fact may keep (overrides only narrow).
    `origins`: prepare()'s, so the facts' origins are asked for once and not once per reader."""
    facts = [f for f in facts if f.get("uuid")]
    out: Dict[str, Dict[str, List[str]]] = {str(f["uuid"]): {v: [] for v in PLURAL.values()} for f in facts}
    if not facts:
        return out
    for kind, ref, groups in _table(store):
        if groups is not None and not groups:
            continue
        try:
            kept = facts if groups is None else graphmem.readable_by(facts, groups, overrides=overrides,
                                                                     origins=origins)
        except Exception as exc:  # noqa: BLE001 - this reader reads nothing
            graphmem._log_error("reader view", exc)
            continue
        for f in kept:
            out.setdefault(str(f.get("uuid")), {v: [] for v in PLURAL.values()})[PLURAL[kind]].append(ref)
    return out


def who_reads_episode(store: Any, ep: Dict[str, Any], overrides: bool = True) -> Dict[str, List[str]]:
    """The readers episodes.allowed admits for one whole episode, by kind (ids); overrides=False as above."""
    from . import episodes
    out: Dict[str, List[str]] = {v: [] for v in PLURAL.values()}
    for kind, ref, groups in _table(store):
        if groups is not None and not groups:
            continue
        if episodes.allowed(ep, groups, overrides=overrides):
            out[PLURAL[kind]].append(ref)
    return out


def episode_label(ep: Dict[str, Any]) -> Dict[str, Any]:
    """One episode's access mark, as graphmem.fact_label reads a fact learned from it alone."""
    name = str(ep.get("graph") or "")
    if ep.get("kind") in ("meeting", "item") or not name:
        return {"mark": "owner", "teams": [], "chats": []}
    if ep.get("kind") == "message":
        # A stored row read as itself: its own chat (an item whose chat is not confirmed is kind "item" above).
        from . import memorigin
        chat = str(ep.get("_chat") or "")
        return graphmem.fact_label({"episodes": [name]}, origins=[memorigin.Origin(name=name, chat=chat or None)])
    return graphmem.fact_label({"episodes": [name]})


def readable(groups: Optional[List[str]], facts: List[Dict[str, Any]],
             origins: Optional[Dict[str, List[Any]]] = None) -> List[Dict[str, Any]]:
    """The facts one reader may read, through the filter every live recall uses (graphmem.readable_by), each
    kept whole. None (the owner): all of them. [] and any error: none. A look from the console is nobody's read.
    `origins`: prepare()'s for these facts (facts read from the graph store go through prepare() first, which gives
    them their sources)."""
    if groups is None:
        return list(facts)
    if not groups:
        return []
    from . import brainreads
    try:
        with brainreads.reading("recall", skip=True):
            kept = {str(f.get("uuid")) for f in graphmem.readable_by(facts, groups, origins=origins)}
    except Exception as exc:  # noqa: BLE001 - this reader reads nothing
        graphmem._log_error("reader view", exc)
        return []
    return [f for f in facts if str(f.get("uuid")) in kept]


NEWEST_SCAN = 300          # facts read per pass while filling a reader's newest page
NEWEST_PASSES = 6


def _newest(groups: Optional[List[str]], limit: int) -> List[Dict[str, Any]]:
    """The newest facts this reader may read, newest first: pages of the graph's newest facts through readable()."""
    from ..console import memgraph
    if not memgraph.available():
        return []
    retired = graphmem.retired_ids()
    out: List[Dict[str, Any]] = []
    for i in range(NEWEST_PASSES):
        raw = memgraph.newest_facts(i * NEWEST_SCAN, NEWEST_SCAN)
        rows, origins = prepare(raw) if groups is not None else (raw, None)
        if groups is None:
            # What the owner told it to forget is left out of his view too, as from his recall.
            from . import brainoverrides
            try:
                overrides = brainoverrides.all_overrides()
                rows = [f for f in rows if not (overrides and brainoverrides.is_forgotten(f, overrides))]
            except Exception as exc:  # noqa: BLE001
                graphmem._log_error("overrides", exc)
        out += [f for f in readable(groups, rows, origins) if str(f.get("uuid")) not in retired]
        if len(out) >= limit or len(rows) < NEWEST_SCAN:
            break
    return out[:limit]


def view_as(store: Any, kind: str, ref: str, query: str, limit: int = graphmem.MAX_FACTS) -> Dict[str, Any]:
    """What one reader's recall returns for a query: graphmem.search with that reader's groups. With no query,
    the newest facts that reader may read (graphmem.readable_by, the same filter)."""
    if kind not in KINDS:
        return {"facts": [], "reads": "nothing"}
    groups = groups_of(store, kind, ref)
    if groups is not None and not groups:
        return {"facts": [], "reads": "nothing"}
    from . import brainreads
    limit = max(1, min(40, int(limit)))
    with brainreads.reading("recall", skip=True):     # a look from the console is nobody's read
        if " ".join(str(query or "").split()):
            facts = graphmem.search(query, f"viewas:{kind}", groups is None, max_facts=limit, timeout=8.0, groups=groups)
        else:
            try:
                facts = _newest(groups, limit)
            except Exception as exc:  # noqa: BLE001 - nothing shown rather than a guess
                graphmem._log_error("reader view", exc)
                facts = []
    return {"facts": facts, "reads": "everything" if groups is None else "some"}
