"""The console's view of who can read the brain (gate/brainreaders.py does the work with the gate's own rules).

  GET /console/api/memory/readers     everyone the console can show as a reader: people, roles, teams and
                                      group chats, ids with their names
  GET /console/api/memory/viewas      kind (owner, person, role, team, chat), id and q: what that reader's
                                      recall returns for q, each fact with its access mark and readers

The entity facts view (/memory/graph/facts) and one episode (/memory/episode) carry the same marks:
  access   {"mark": "owner" | "team" | "chat", "teams": [...], "chats": [{"id", "name"}]}  (the default rule)
  readers  {"people": [ids], "roles": [...], "teams": [...], "chats": [...]}  (the owner reads everything; with
           the owner's overrides applied, so this is who reads it now)
  override the owner's own override on it, or null: {"mode": owner|team|readers|forgotten, "team", "people", "chats"}
  rule     the readers of the default rule alone, as readers: the most an override may keep. Overrides only narrow
           (the owner, 2026-12-14: "Only narrow"), so the controls offer these and access/set refuses anyone else.

A chat is always its opaque handle (episodes.chat_ref): chat keys carry numbers and addresses, which stay
on the server.

What the console withholds everywhere is withheld here too (memgraph.clean_fact).
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Optional

from ..gate import brainreaders, graphmem
from ..gate.episodes import chat_ref


def _labeler(store: Any) -> Callable[[str], str]:
    from .api import _chat_labeler
    try:
        return _chat_labeler(store)
    except Exception:  # noqa: BLE001 - names are optional; ids still mark the readers
        return lambda key: ""


def readers_view(store: Any) -> Dict[str, Any]:
    from .api import _phone_name
    found = brainreaders.readers(store)
    label = _labeler(store)
    found["people"] = [dict(p, name=_phone_name(store, p["name"])) for p in found["people"]]
    found["chats"] = [{"id": chat_ref(c["id"]), "name": label(c["id"]) or ""} for c in found["chats"]]
    return found


def _refs(readers: Dict[str, List[str]]) -> Dict[str, List[str]]:
    return dict(readers, chats=[chat_ref(c) for c in readers.get("chats") or []])


def _access(label_of: Dict[str, Any], label: Callable[[str], str]) -> Dict[str, Any]:
    return {"mark": label_of["mark"], "teams": list(label_of.get("teams") or []),
            "chats": [{"id": chat_ref(c), "name": label(c) or ""} for c in label_of.get("chats") or []]}


def annotate_facts(store: Any, view: Dict[str, Any]) -> Dict[str, Any]:
    """An entity's facts (memgraph.facts) with each fact's access mark and readers. The episode names the
    rules need are taken off before the view goes out. The page is made ready once for every reader
    (brainreaders.prepare: its facts' sources from the memory service in one call, their origins once)."""
    facts = view.get("facts") if isinstance(view, dict) else None
    if not isinstance(facts, list):
        return view
    as_gate = [_gate_fact(f) for f in facts]
    as_gate, origins = brainreaders.prepare(as_gate)
    label = _labeler(store)
    try:
        who = brainreaders.who_reads_facts(store, as_gate, origins=origins)
    except Exception:  # noqa: BLE001 - nobody shown as a reader rather than a guess
        who = {}
    rule = _rule_readers(store, as_gate, who, origins)
    out = []
    for f, g in zip(facts, as_gate):
        f = {k: v for k, v in f.items() if not k.startswith("_")}
        f["access"] = _access(brainreaders.label_of(g, origins), label)
        f["readers"] = _refs(who.get(str(g["uuid"])) or _nobody())
        f["rule"] = _refs(rule.get(str(g["uuid"])) or _nobody())
        f["override"] = override_of("fact", str(g["uuid"]))
        out.append(f)
    _shown(out)
    return dict(view, facts=out)


def _gate_fact(f: Dict[str, Any], words: bool = False) -> Dict[str, Any]:
    """One entity fact (memgraph.facts) as the read rule takes it (with its words when `words`, as facts_as has always
    given them); with the sources facts_as already read for it."""
    g = {"uuid": f.get("id"), "group_id": f.get("_group"), "episodes": list(f.get("_episodes") or [])}
    if words:
        g.update(fact=f.get("fact"), name=f.get("rel"))
    if isinstance(f.get("_sources"), list):
        g["sources"] = list(f["_sources"])
    return g


def _nobody() -> Dict[str, List[str]]:
    return {v: [] for v in brainreaders.PLURAL.values()}


def _rule_readers(store: Any, facts: List[Dict[str, Any]], who: Dict[str, Any],
                  origins: Optional[Dict[str, List[Any]]] = None) -> Dict[str, Any]:
    """fact uuid -> the readers of the default rule alone. Only a fact with an override on it, or on one of its
    episodes, can differ from its readers now, so only those are worked out again. Nobody on any error."""
    from ..gate import brainoverrides
    try:
        rows = brainoverrides.all_overrides()
    except Exception:  # noqa: BLE001 - no choices offered rather than a guess
        return {}
    out = {str(f["uuid"]): who.get(str(f["uuid"])) for f in facts if f.get("uuid")}
    touched = [f for f in facts if f.get("uuid") and (
        brainoverrides.target("fact", str(f["uuid"])) in rows
        or any(brainoverrides.target("episode", str(n)) in rows for n in f.get("episodes") or []))]
    if touched:
        try:
            out.update(brainreaders.who_reads_facts(store, touched, overrides=False, origins=origins))
        except Exception:  # noqa: BLE001
            for f in touched:
                out[str(f["uuid"])] = None
    return out


def _shown(facts: List[Dict[str, Any]]) -> None:
    """How many recorded reads returned each fact (gate/brainreads.py), as `shown`."""
    from ..gate import brainreads
    try:
        counts = brainreads.shown([f.get("id") for f in facts])
    except Exception:  # noqa: BLE001 - the marks still show without it
        counts = {}
    for f in facts:
        f["shown"] = counts.get(str(f.get("id")), 0)


def reads_view(store: Any, query: Dict[str, str]) -> Dict[str, Any]:
    """Who one fact was shown to and when: each read that returned it, newest first, by the name of the chat it
    was for (the owner by his name), with the kind of read and the request. Never the chat's key."""
    from ..gate import brainreads
    from ..gate.episodes import Names
    fid = str(query.get("fact") or "").strip()
    if not _FACT_ID.fullmatch(fid):
        raise _validation("unknown fact")
    try:
        limit = max(1, min(200, int(query.get("limit") or 50)))
    except ValueError:
        limit = 50
    rows = brainreads.reads_of(fid, limit)
    label = _labeler(store)
    names = Names(store)
    out = []
    for r in rows:
        chat = r["chat"]
        group = bool(chat) and names.is_group(chat)
        out.append({"at": r["at"], "who": label(chat) or "", "owner": r["owner"], "group": group,
                    "chat": chat_ref(chat) if chat else "", "source": r["source"], "request": r["request"]})
    return {"reads": out}


def episode_access(store: Any, ep: Dict[str, Any]) -> Dict[str, Any]:
    """One episode's own mark and readers (episodes.allowed, the rule an episode read uses)."""
    try:
        readers = brainreaders.who_reads_episode(store, ep)
    except Exception:  # noqa: BLE001
        readers = _nobody()
    try:
        rule = brainreaders.who_reads_episode(store, ep, overrides=False)
    except Exception:  # noqa: BLE001
        rule = _nobody()
    return {"access": _access(brainreaders.episode_label(ep), _labeler(store)), "readers": _refs(readers),
            "rule": _refs(rule), "override": override_of("episode", str(ep.get("graph") or ""))}


def _chat_key(store: Any, handle: str) -> str:
    """The browser names a group chat by its handle; only a group chat the store knows is read ("" otherwise)."""
    try:
        return next((c for c in store.memory_group_chats() if chat_ref(c) == handle), "")
    except Exception:  # noqa: BLE001 - an unknown chat reads nothing
        return ""


def reader_groups(store: Any, query: Dict[str, str]) -> Optional[List[str]]:
    """The memory groups of the reader a request names with as_kind and as_id (the pair /memory/viewas takes as
    kind and id), from the gate's own rule (brainreaders.groups_of). None: no reader named, or the owner (the full
    view, exactly as without a reader). []: a reader who reads nothing, an unknown kind, or any error."""
    kind = str(query.get("as_kind") or "").strip()
    if not kind:
        return None
    if kind not in brainreaders.KINDS:
        return []
    ref = str(query.get("as_id") or "").strip()[:200]
    if kind == "chat":
        ref = _chat_key(store, ref)
    return brainreaders.groups_of(store, kind, ref)


def view_as(store: Any, query: Dict[str, str]) -> Dict[str, Any]:
    """What one reader's recall returns for q, through the live read path, each fact marked. With no q, the newest
    facts that reader may read."""
    from . import memgraph
    kind = str(query.get("kind") or "").strip()
    ref = str(query.get("id") or "").strip()[:200]
    q = " ".join(str(query.get("q") or "").split())[:300]
    if kind not in brainreaders.KINDS:
        return {"facts": [], "reads": "nothing"}
    if kind == "chat":
        ref = _chat_key(store, ref)
    got = brainreaders.view_as(store, kind, ref, q, limit=40 if not q else graphmem.MAX_FACTS)
    facts, origins = brainreaders.prepare(got["facts"])
    try:
        who = brainreaders.who_reads_facts(store, facts, origins=origins)
    except Exception:  # noqa: BLE001
        who = {}
    rule = _rule_readers(store, facts, who, origins)
    label = _labeler(store)
    out: List[Dict[str, Any]] = []
    for f in facts:
        text, hidden = memgraph.clean_fact(f.get("fact"))
        if hidden or not text:
            continue
        out.append({"id": f.get("uuid"), "fact": text, "valid": str(f.get("valid_at") or ""),
                    "invalid": str(f.get("invalid_at") or ""), "learned": str(f.get("created_at") or ""),
                    "access": _access(brainreaders.label_of(f, origins), label),
                    "readers": _refs(who.get(str(f.get("uuid"))) or _nobody()),
                    "rule": _refs(rule.get(str(f.get("uuid"))) or _nobody()),
                    "override": override_of("fact", str(f.get("uuid") or ""))})
    _shown(out)
    return {"facts": out, "reads": got["reads"]}


# ---- one reader's graph: the same views cut to what that reader may read (brainreaders.readable) ------------------
#   /memory/graph, /memory/graph/search and /memory/graph/facts take as_kind and as_id too. Every cut goes through
#   brainreaders.readable (graphmem.readable_by, the filter every live recall uses); a reader that reads nothing,
#   and any error, sees an empty graph.
def graph_as(groups: Optional[List[str]], view: Dict[str, Any], center: str = "") -> Dict[str, Any]:
    """An overview or an entity's neighbourhood (memgraph) with only the facts this reader may read between its
    entities, and only the entities holding one of them, each sized by how many."""
    from . import memgraph
    if groups is None:
        return view
    rows = list(view.get("nodes") or [])
    kept = _readable_page(groups, memgraph.edges_among([n.get("id") for n in rows])) if groups else []
    out = memgraph.view_from_facts(rows, kept, center=center)
    if "total" in view:
        out["total"] = {"nodes": len(out["nodes"]), "facts": len(kept)}
    return out


SEARCH_EDGES = 400


def graph_search_as(groups: Optional[List[str]], found: Dict[str, Any]) -> Dict[str, Any]:
    """Entities a name search found, only those holding a fact this reader may read (among their newest
    SEARCH_EDGES), each with how many of those. Their facts are read together and made ready once (one page)."""
    from . import memgraph
    if groups is None:
        return found
    results = list((found.get("results") or []) if groups else [])
    edges = {str(r.get("id") or ""): memgraph.node_edges(str(r.get("id") or ""), SEARCH_EDGES) for r in results}
    page = list({str(f.get("uuid")): f for fs in edges.values() for f in fs}.values())
    kept = {str(f.get("uuid")) for f in _readable_page(groups, page)} if page else set()
    out = []
    for r in results:
        n = len({str(f.get("uuid")) for f in edges[str(r.get("id") or "")]} & kept)
        if n:
            out.append(dict(r, facts=n))
    return {"results": out}


def _readable_page(groups: Optional[List[str]], facts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """brainreaders.readable on one page of facts read from the graph store, made ready first (brainreaders.prepare)."""
    if groups is None or not groups or not facts:
        return brainreaders.readable(groups, facts)
    ready, origins = brainreaders.prepare(facts)
    return brainreaders.readable(groups, ready, origins)


def facts_as(groups: Optional[List[str]], view: Dict[str, Any]) -> Dict[str, Any]:
    """One entity's facts (memgraph.facts) cut to those this reader may read; the episode names stay on them for
    annotate_facts, which takes them off."""
    facts = view.get("facts") if isinstance(view, dict) else None
    if groups is None or not isinstance(facts, list):
        return view
    as_gate = [_gate_fact(f, words=True) for f in facts]
    kept = {str(f.get("uuid")): f for f in _readable_page(groups, as_gate)} if groups else {}
    # The sources read for a kept fact go on with it (taken off with the rest by annotate_facts), so they are not
    # asked for again.
    return dict(view, facts=[dict(f, _sources=kept[str(f.get("id"))]["sources"])
                             if isinstance(kept[str(f.get("id"))].get("sources"), list) else f
                             for f in facts if str(f.get("id")) in kept], withheld=0)


# ---- control: overrides, forget, grants, the change list and undo (gate/brainoverrides.py) -------------------------
#
#   POST /console/api/memory/access/set      {target: fact|episode, id, mode: owner|team|readers|default, team,
#                                             people: [person ids], chats: [chat handles]}; only narrows: a team,
#                                             person or chat the default rule does not let read it is refused
#   POST /console/api/memory/access/forget   {target, id, confirm: "forget"}   the owner's own click, restorable
#   GET  /console/api/memory/access/changes  every change, newest first, with what it was about
#   POST /console/api/memory/access/undo     {id}   put back what one change replaced
#   GET  /console/api/memory/grants          kind=role|person, id: the memory grants held and the ones on offer
#   POST /console/api/memory/grants/preview  {kind, id, grants}: what would change and for whom, and a token
#   POST /console/api/memory/grants/apply    {kind, id, grants, token}: the change, only with a fresh preview's token
#
# Grants go to and from the browser as tokens (all, groups, chat:<chat handle>, topic:<subject>, team:<team>), so a
# chat key never leaves the server.
import hashlib  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402

from ..gate import brainoverrides  # noqa: E402

_FACT_ID = re.compile(r"[0-9A-Za-z-]{1,64}")


class AccessError(ValueError):
    pass


def _validation(message: str) -> Exception:
    from .api import ValidationError
    return ValidationError(message)


def _chat_ids(store: Any) -> List[str]:
    from ..gate import episodes as E
    return list(dict.fromkeys(list(store.memory_group_chats()) + E._rows_chats(store)))


def _chat_of(store: Any, handle: str, also: Iterable[str] = ()) -> str:
    found = next((c for c in list(also) + _chat_ids(store) if chat_ref(c) == handle), "")
    if not found:
        raise _validation("unknown chat")
    return found


def _target(store: Any, payload: Dict[str, Any]) -> tuple:
    """(kind, ref) where ref is the fact's uuid or the episode's graph name."""
    from ..gate import episodes as E
    kind = str(payload.get("target") or "").strip()
    ref = str(payload.get("id") or "").strip()[:300]
    if kind == "fact":
        if not _FACT_ID.fullmatch(ref):
            raise _validation("unknown fact")
        return kind, ref
    if kind == "episode":
        ep = E.get(store, ref, open_original=False)
        name = str((ep or {}).get("graph") or "")
        if not name:
            raise _validation("unknown episode")
        return kind, name
    raise _validation("unknown target")


def override_of(kind: str, ref: str) -> Any:
    """The override on one fact or episode as the browser sees it, or None."""
    try:
        o = brainoverrides.get(kind, ref)
    except Exception:  # noqa: BLE001
        return {"mode": "unknown"}
    if not o:
        return None
    try:
        last = brainoverrides.latest(brainoverrides.target(kind, ref))
    except Exception:  # noqa: BLE001
        last = None
    return {"mode": o["mode"], "team": o["team"], "people": o["people"], "chats": [chat_ref(c) for c in o["chats"]],
            "audit": last}


def _fact_episodes(fact_id: str) -> List[str]:
    """The names of one fact's episodes from the memory service (GET /entity-edge/<id>); raises when it does not
    answer (then nobody may be named in an override)."""
    return graphmem.fact_episodes(fact_id)


def _rule_of(store: Any, kind: str, payload: Dict[str, Any], ref: str) -> tuple:
    """(readers of the default rule alone, the teams the default rule labels it with) for one fact or episode.
    Raises on any lookup failure."""
    from ..gate import episodes as E
    if kind == "fact":
        names = _fact_episodes(ref)
        if not names:
            raise RuntimeError("no episodes")
        ready, origins = brainreaders.prepare([{"uuid": ref, "group_id": graphmem.SHARED_GROUP, "episodes": names}])
        fact = ready[0]
        return (brainreaders.who_reads_facts(store, [fact], overrides=False, origins=origins).get(ref) or _nobody(),
                brainreaders.label_of(fact, origins).get("teams") or [])
    ep = E.get(store, str(payload.get("id") or "").strip()[:300], open_original=False)
    if not ep:
        raise RuntimeError("unknown episode")
    return brainreaders.who_reads_episode(store, ep, overrides=False), brainreaders.episode_label(ep).get("teams") or []


def _only_narrows(store: Any, kind: str, ref: str, payload: Dict[str, Any], mode: str, team: str,
                  people: List[str], chats: List[str]) -> None:
    """Refuse an override that names anyone the default rule does not let read it (overrides only narrow).
    Owner only and back to the rule always narrow; any failure to work out the readers refuses."""
    if mode not in ("team", "readers"):
        return
    try:
        rule, teams = _rule_of(store, kind, payload, ref)
    except Exception:  # noqa: BLE001 - unknown readers: nothing may be named
        raise _validation("readers unknown") from None
    if mode == "team" and team not in set(rule.get("teams") or []) | set(teams):
        raise _validation("only narrows: that team does not read it")
    if any(p not in (rule.get("people") or []) for p in people) or any(c not in (rule.get("chats") or []) for c in chats):
        raise _validation("only narrows: not a reader of it")


def set_access(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    kind, ref = _target(store, payload)
    mode = str(payload.get("mode") or "").strip()
    if mode not in brainoverrides.MODES + ("default",):
        raise _validation("unknown access")
    people = [str(p) for p in payload.get("people") or [] if str(p).strip()][:50]
    for pid in people:
        if store.get_person(pid) is None:
            raise _validation("unknown person")
    chats = [_chat_of(store, str(c)) for c in payload.get("chats") or [] if str(c).strip()][:50]
    from ..gate import brainaccess
    _only_narrows(store, kind, ref, payload, mode, brainaccess.norm(payload.get("team")), people, chats)
    try:
        done = brainoverrides.set_override(kind, ref, None if mode == "default" else mode,
                                           team=str(payload.get("team") or ""), people=people, chats=chats)
    except ValueError as exc:
        raise _validation(str(exc)) from None
    return {"ok": True, "audit": done["audit"], "override": override_of(kind, ref)}


def forget(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    if str(payload.get("confirm") or "") != "forget":
        raise _validation("forget needs its confirm")
    kind, ref = _target(store, payload)
    done = brainoverrides.set_override(kind, ref, brainoverrides.FORGOTTEN)
    return {"ok": True, "audit": done["audit"], "override": override_of(kind, ref)}


def _fact_texts(ids: List[str]) -> Dict[str, str]:
    """Some facts' words by id, from the memory service (POST /entity-edges/by-uuid), cleaned as the graph views
    clean them; {} when it does not answer (a change still lists without its words)."""
    from ..gate import memorigin
    from . import memgraph
    if not ids:
        return {}
    try:
        got, _how = memorigin.read_facts([str(i) for i in ids][:200])
    except Exception:  # noqa: BLE001
        return {}
    out: Dict[str, str] = {}
    for fid, f in got.items():
        text, hidden = memgraph.clean_fact(f.get("fact"))
        out[fid] = text if not hidden else memgraph.WITHHELD
    return out


def changes(store: Any, query: Dict[str, str]) -> Dict[str, Any]:
    """Every change, newest first: what it was about (a fact's words, an episode's first line, a role's or a
    person's name), what it did, when, and whether it can still be undone."""
    from ..gate import episodes as E
    from .api import _phone_name
    try:
        limit = max(1, min(200, int(query.get("limit") or 60)))
    except ValueError:
        limit = 60
    rows = brainoverrides.history(limit)
    facts = _fact_texts([r["target"].split(":", 1)[1] for r in rows if r["target"].startswith("fact:")])
    latest: Dict[str, Any] = {}
    for r in rows:
        tgt = r["target"]
        if tgt in latest or r["action"].startswith("binding:"):
            continue                # a chat binding is changed back on the Roles page, not undone here
        if tgt.startswith(("fact:", "episode:")):
            try:
                latest[tgt] = brainoverrides.latest(tgt)
            except Exception:  # noqa: BLE001
                latest[tgt] = None
        elif r["action"].startswith("grants:") and not r.get("undone_by"):
            latest[tgt] = r["id"] if _grants_now(store, tgt) == r["after"] else None
        else:
            latest[tgt] = None
    out = []
    for r in rows:
        kind, ref = r["target"].split(":", 1)
        about = ""
        if kind == "fact":
            about = facts.get(ref, "")
        elif kind == "episode":
            ep = E.get(store, ref, open_original=False)
            about = (ep or {}).get("line") or ""
        elif kind == "person":
            about = _phone_name(store, (store.get_person(ref) or {}).get("display") or "")
        elif kind == "role":
            about = ref
        state = r["after"] if isinstance(r["after"], dict) else {}
        out.append({"id": r["id"], "at": r["at"], "action": r["action"], "kind": kind,
                    "about": about, "mode": state.get("mode") or ("default" if r["action"] in ("clear", "undo") and not state else ""),
                    "undo": bool(r["id"] == latest.get(r["target"])) and not r["action"].startswith("binding:")})
    return {"changes": out}


# ---- memory grants on a role or a person ----------------------------------------------------------------------
def _to_token(grant: str) -> str:
    low = grant.lower()
    if low.startswith("memory:chat:"):
        return "chat:" + chat_ref(grant[len("memory:chat:"):])
    return low[len("memory:"):]


def _from_token(store: Any, token: str, held: Iterable[str] = ()) -> str:
    t = str(token or "").strip()
    if t.startswith("chat:"):
        # A chat already granted stays nameable even when it is no longer among the known chats.
        also = [g[len("memory:chat:"):] for g in held if str(g).lower().startswith("memory:chat:")]
        return "memory:chat:" + _chat_of(store, t[5:], also)
    grant = "memory:" + t.lower()
    if not graphmem.valid_memory_grant(grant) or grant.startswith("memory:chat:"):
        raise _validation("unknown grant")
    return grant


def _holder(store: Any, kind: str, ref: str) -> Dict[str, Any]:
    from ..gate.accesscmd import COMMANDER_ROLE
    from ..gate.store import role_names
    if kind == "role":
        role = next((r for r in store.roles() if r["name"] == str(ref).lower()), None)
        if role is None or role["name"] == COMMANDER_ROLE:
            raise _validation("unknown role")
        scopes = list(role.get("scopes") or [])
        return {"kind": "role", "id": role["name"], "scopes": scopes, "note": role.get("note") or "",
                "grants": sorted(s for s in scopes if graphmem.is_memory_scope(s))}
    if kind == "person":
        person = store.get_person(str(ref))
        if person is None or person.get("id") == store.commander_person_id() or COMMANDER_ROLE in role_names(person.get("role")):
            raise _validation("unknown person")
        return {"kind": "person", "id": person["id"], "person": person, "roles": role_names(person.get("role")),
                "grants": sorted(store.memory_grants_for_person(person["id"]))}
    raise _validation("unknown kind")


def grants_view(store: Any, query: Dict[str, str]) -> Dict[str, Any]:
    from ..gate import brainaccess, memtopics
    h = _holder(store, str(query.get("kind") or ""), str(query.get("id") or ""))
    label = _labeler(store)
    offer = [{"token": "all"}, {"token": "groups"}]
    offer += [{"token": "team:" + t} for t in brainaccess.TEAMS]
    offer += [{"token": "topic:" + s, "name": memtopics.label(s)} for s in getattr(memtopics, "SUBJECTS", {}) or {}]
    held_chats = [g[len("memory:chat:"):] for g in h["grants"] if g.lower().startswith("memory:chat:")]
    for c in list(dict.fromkeys(list(store.memory_group_chats()) + held_chats)):
        offer.append({"token": "chat:" + chat_ref(c), "name": label(c) or ""})
    return {"kind": h["kind"], "id": h["id"], "held": [_to_token(g) for g in h["grants"]], "offer": offer}


def _plan(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Everything a grants change will do, worked out once: the preview shows it, its token covers all of it,
    and apply refuses unless a fresh plan has the same token."""
    from ..gate import accesscmd
    from ..gate.store import held_role_names, role_names
    h = _holder(store, str(payload.get("kind") or ""), str(payload.get("id") or ""))
    wanted = sorted({_from_token(store, t, h["grants"]) for t in payload.get("grants") or []})
    current = sorted(h["grants"])
    add = sorted(set(wanted) - set(current))
    remove = sorted(set(current) - set(wanted))
    plan: Dict[str, Any] = {"holder": h, "wanted": wanted, "current": current, "add": add, "remove": remove, "lost": []}
    if h["kind"] == "role":
        plan["before"] = {"scopes": sorted(h["scopes"])}
        plan["after"] = {"scopes": sorted([s for s in h["scopes"] if not graphmem.is_memory_scope(s)] + wanted)}
        plan["people"] = sorted(p["id"] for p in store.list_people() if h["id"] in held_role_names(p))
        involved = {h["id"]: plan["before"]["scopes"]}
    else:
        by_name = {r["name"]: set(r.get("scopes") or []) for r in store.roles()}
        kept = [r for r in h["roles"] if not (by_name.get(r, set()) & set(remove))]
        provided = {s for r in kept for s in by_name.get(r, set()) if graphmem.is_memory_scope(s)}
        needed = sorted(set(wanted) - provided)
        roles = list(kept)
        new_role = ""
        if needed:
            # Through a role that grants exactly what is still missing (the way access changes from a message
            # are made, gate/accesscmd.py); the baseline role gives way to it there too.
            roles = [r for r in roles if r != accesscmd.BASELINE_ROLE]
            new_role = next((n for n, sc in by_name.items() if n != accesscmd.COMMANDER_ROLE and sorted(sc) == needed), "")
            roles.append(new_role or "+")
        if not roles:
            roles = [accesscmd.BASELINE_ROLE]
        final = {s for r in roles if r != "+" for s in by_name.get(r, set())} | set(needed)
        if sorted(s for s in final if graphmem.is_memory_scope(s)) != wanted:
            raise _validation("that cannot be set on this person without changing their roles by hand")
        before_all = {s for r in h["roles"] for s in by_name.get(r, set())}
        plan["lost"] = sorted(before_all - final - set(remove))
        plan["before"] = {"roles": list(h["roles"])}
        plan["after_roles"] = roles
        plan["needed"] = needed
        plan["new_role"] = new_role
        plan["people"] = [h["id"]]
        involved = {r: sorted(by_name.get(r, set())) for r in set(h["roles"]) | set(roles) if r != "+"}
    shape = {k: plan.get(k) for k in ("wanted", "current", "before", "after", "after_roles", "needed", "lost", "people")}
    plan["token"] = hashlib.sha256(json.dumps([h["kind"], h["id"], shape, involved], sort_keys=True, default=list)
                                   .encode()).hexdigest()[:24]
    return plan


def grants_preview(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    from .api import _phone_name
    plan = _plan(store, payload)
    names = [_phone_name(store, (store.get_person(p) or {}).get("display") or "") for p in plan["people"]]
    return {"add": [_to_token(g) for g in plan["add"]], "remove": [_to_token(g) for g in plan["remove"]],
            "lost": [s if not graphmem.is_memory_scope(s) else _to_token(s) for s in plan.get("lost") or []],
            "roles_after": [r if r != "+" else "" for r in plan.get("after_roles") or []] or None,
            "people": [n for n in names if n], "token": plan["token"]}


def grants_apply(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    from ..gate import accesscmd
    plan = _plan(store, payload)
    if str(payload.get("token") or "") != plan["token"]:
        raise _validation("the grants changed since the preview; look again")
    h = plan["holder"]
    if not plan["add"] and not plan["remove"]:
        return {"ok": True, "audit": None}
    if h["kind"] == "role":
        store.set_role(h["id"], plan["after"]["scopes"], h["note"])
        after = plan["after"]
    else:
        roles = [r for r in plan["after_roles"] if r != "+"]
        if "+" in plan["after_roles"]:
            roles.append(accesscmd.role_for_scopes(store, plan["needed"]))
        roles = list(dict.fromkeys(roles))
        accesscmd._write_person(store, h["person"], roles=roles)
        after = {"roles": roles}
    aid = brainoverrides.record_grants(h["kind"], h["id"], plan["before"], after)
    brainreaders.clear_cache()
    return {"ok": True, "audit": aid}


def _grants_now(store: Any, tgt: str) -> Any:
    """A role's scopes or a person's roles as a grants change records them, or None."""
    from ..gate.store import role_names
    kind, ref = tgt.split(":", 1)
    if kind == "role":
        role = next((r for r in store.roles() if r["name"] == ref), None)
        return None if role is None else {"scopes": sorted(role.get("scopes") or [])}
    person = store.get_person(ref) if kind == "person" else None
    return None if person is None else {"roles": role_names(person.get("role"))}


def undo(store: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    from ..gate import accesscmd
    from ..gate.store import role_names
    try:
        aid = int(payload.get("id"))
    except (TypeError, ValueError):
        raise _validation("unknown change") from None
    row = brainoverrides.entry(aid)
    if row is None:
        raise _validation("unknown change")
    if not row["action"].startswith("grants:"):
        try:
            done = brainoverrides.undo_override(aid)
        except ValueError as exc:
            raise _validation(str(exc)) from None
        return {"ok": True, "audit": done["audit"]}
    if row["undone_by"]:
        raise _validation("already undone")
    if _grants_now(store, row["target"]) != row["after"]:
        raise _validation("changed again since")
    kind, ref = row["target"].split(":", 1)
    if kind == "role":
        role = next((r for r in store.roles() if r["name"] == ref), None)
        if role is None or sorted(role.get("scopes") or []) != sorted(row["after"]["scopes"]):
            raise _validation("changed again since")
        store.set_role(ref, list(row["before"]["scopes"]), role.get("note") or "")
        now = {"scopes": sorted(role.get("scopes") or [])}
    else:
        person = store.get_person(ref)
        if person is None or role_names(person.get("role")) != list(row["after"]["roles"]):
            raise _validation("changed again since")
        accesscmd._write_person(store, person, roles=list(row["before"]["roles"]))
        now = {"roles": role_names(person.get("role"))}
    done = brainoverrides.mark_undone(aid, "console", now, row["before"], row["target"])
    brainreaders.clear_cache()
    return {"ok": True, "audit": done}


# ---- the graph's depth: a fact's history and an entity's page (gate/graphmem.fact_history, .entity) -------------
#   GET /console/api/memory/fact/history   id: every fact between the same two entities, oldest first, each with
#                                          when it became true, stopped being true and stopped being believed
#   GET /console/api/memory/entity         id: one entity's summary and labels as the graph keeps them
def fact_history_view(store: Any, query: Dict[str, str]) -> Dict[str, Any]:
    from . import memgraph
    fid = str(query.get("id") or "").strip()
    if not _FACT_ID.fullmatch(fid):
        raise _validation("unknown fact")
    try:
        rows = graphmem.fact_history(fid)
    except Exception:  # noqa: BLE001 - a service without the route, or one that does not answer
        return {"history": [], "available": False}
    out = []
    for f in rows:
        text, hidden = memgraph.clean_fact(f.get("fact"))
        out.append({"id": f.get("uuid"), "rel": str(f.get("name") or "")[:60], "fact": text if not hidden else memgraph.WITHHELD,
                    "valid": str(f.get("valid_at") or ""), "invalid": str(f.get("invalid_at") or ""),
                    "expired": str(f.get("expired_at") or ""), "learned": str(f.get("created_at") or ""),
                    "current": not f.get("invalid_at") and not f.get("expired_at"), "this": f.get("uuid") == fid})
    return {"history": out, "available": True}


def entity_view(store: Any, query: Dict[str, str]) -> Dict[str, Any]:
    from . import memgraph
    from .api import graph_names
    eid = str(query.get("id") or "").strip()
    if not _FACT_ID.fullmatch(eid):
        raise _validation("unknown entity")
    try:
        node = graphmem.entity(eid)
    except Exception:  # noqa: BLE001
        return {"available": False}
    if not node:
        return {"available": True, "found": False}
    summary, hidden = memgraph.clean_fact(node.get("summary"))
    name = graph_names(store, {"nodes": [{"name": node.get("name") or ""}]})["nodes"][0]["name"]
    return {"available": True, "found": True, "name": name, "summary": memgraph.WITHHELD if hidden else summary,
            "labels": [str(x) for x in node.get("labels") or [] if str(x) != "Entity"][:12]}
