"""The console's view of who can read the brain (gate/brainreaders.py does the work with the gate's own rules).

  GET /console/api/memory/readers     everyone the console can show as a reader: people, roles, teams and
                                      group chats, ids with their names
  GET /console/api/memory/viewas      kind (owner, person, role, team, chat), id and q: what that reader's
                                      recall returns for q, each fact with its access mark and readers

The entity facts view (/memory/graph/facts) and one episode (/memory/episode) carry the same marks:
  access   {"mark": "owner" | "team" | "chat", "teams": [...], "chats": [{"id", "name"}]}
  readers  {"people": [ids], "roles": [...], "teams": [...], "chats": [...]}  (the owner reads everything)

A chat is always its opaque handle (episodes.chat_ref): chat keys carry numbers and addresses, which stay
on the server.

What the console withholds everywhere is withheld here too (memgraph.clean_fact).
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List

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
    rules need are taken off before the view goes out."""
    facts = view.get("facts") if isinstance(view, dict) else None
    if not isinstance(facts, list):
        return view
    as_gate = [{"uuid": f.get("id"), "group_id": f.get("_group"), "episodes": list(f.get("_episodes") or [])}
               for f in facts]
    label = _labeler(store)
    try:
        who = brainreaders.who_reads_facts(store, as_gate)
    except Exception:  # noqa: BLE001 - nobody shown as a reader rather than a guess
        who = {}
    out = []
    for f, g in zip(facts, as_gate):
        f = {k: v for k, v in f.items() if not k.startswith("_")}
        f["access"] = _access(graphmem.fact_label(g), label)
        f["readers"] = _refs(who.get(str(g["uuid"])) or {v: [] for v in brainreaders.PLURAL.values()})
        out.append(f)
    return dict(view, facts=out)


def episode_access(store: Any, ep: Dict[str, Any]) -> Dict[str, Any]:
    """One episode's own mark and readers (episodes.allowed, the rule an episode read uses)."""
    try:
        readers = brainreaders.who_reads_episode(store, ep)
    except Exception:  # noqa: BLE001
        readers = {v: [] for v in brainreaders.PLURAL.values()}
    return {"access": _access(brainreaders.episode_label(ep), _labeler(store)), "readers": _refs(readers)}


def view_as(store: Any, query: Dict[str, str]) -> Dict[str, Any]:
    """What one reader's recall returns for q, through the live read path, each fact marked."""
    from . import memgraph
    kind = str(query.get("kind") or "").strip()
    ref = str(query.get("id") or "").strip()[:200]
    q = " ".join(str(query.get("q") or "").split())[:300]
    if kind not in brainreaders.KINDS or not q:
        return {"facts": [], "reads": "nothing"}
    if kind == "chat":
        # The browser names a group chat by its handle; only a group chat the store knows is read.
        ref = next((c for c in store.memory_group_chats() if chat_ref(c) == ref), "")
    got = brainreaders.view_as(store, kind, ref, q)
    facts = got["facts"]
    try:
        who = brainreaders.who_reads_facts(store, facts)
    except Exception:  # noqa: BLE001
        who = {}
    label = _labeler(store)
    out: List[Dict[str, Any]] = []
    for f in facts:
        text, hidden = memgraph.clean_fact(f.get("fact"))
        if hidden or not text:
            continue
        out.append({"id": f.get("uuid"), "fact": text, "valid": str(f.get("valid_at") or ""),
                    "invalid": str(f.get("invalid_at") or ""), "learned": str(f.get("created_at") or ""),
                    "access": _access(graphmem.fact_label(f), label),
                    "readers": _refs(who.get(str(f.get("uuid"))) or {v: [] for v in brainreaders.PLURAL.values()})})
    return {"facts": out, "reads": got["reads"]}
