"""The memory graph as the dream (gate/dream.py) reads and changes it.

The graph is Graphiti's Neo4j, reached the way the console's read-only view reaches it
(console/memgraph.connection). Only the fixed statements below are ever sent, with every value
passed as a parameter. Every change is soft and reversible:

  retire    sets the fact's invalid_at / expired_at (only where they were empty), keeps the
            values it found on the edge itself (dream_prev_*) and marks it dream_retired;
  restore   puts those values back exactly and removes the marks;
  merge     moves one entity's facts and mentions onto another, each moved edge carrying where
            it came from (dream_moved_from / dream_moved_end), and marks the emptied entity
            dream_merged_into; unmerge moves exactly those edges back.

Nothing is ever deleted outright: a moved edge is re-created with every one of its properties
before the old one is removed.
"""
from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

QUERY_TIMEOUT = 60.0
CLIP = 400

_FACT_FIELDS = ("r.uuid AS id, r.name AS rel, r.fact AS fact, toString(r.valid_at) AS valid, "
                "toString(r.invalid_at) AS invalid, toString(r.expired_at) AS expired, "
                "toString(r.created_at) AS created, r.episodes AS eps, r.dream_retired AS retired, "
                "a.uuid AS src_id, a.name AS src, b.uuid AS dst_id, b.name AS dst")

Q_EPISODES_SINCE = (
    "MATCH (e:Episodic {group_id: $g}) WHERE e.created_at >= datetime($since) AND e.created_at < datetime($until) "
    "RETURN e.uuid AS id, e.name AS name, e.source_description AS descr, toString(e.created_at) AS at, "
    "substring(e.content, 0, $clip) AS content ORDER BY e.created_at LIMIT $limit")
Q_EPISODES_BY_ID = (
    "MATCH (e:Episodic) WHERE e.uuid IN $ids "
    "RETURN e.uuid AS id, e.name AS name, e.source_description AS descr, toString(e.created_at) AS at, "
    "substring(e.content, 0, $clip) AS content")
Q_OWN_EPISODES = (
    "MATCH (e:Episodic {group_id: $g}) WHERE e.name STARTS WITH 'msg-' AND e.source_description STARTS WITH $prefix "
    "RETURN e.uuid AS id, e.name AS name, e.source_description AS descr, toString(e.created_at) AS at, "
    "substring(e.content, 0, $clip) AS content")
Q_FACTS_OF_EPISODES = (
    "MATCH (a:Entity)-[r:RELATES_TO {group_id: $g}]->(b:Entity) WHERE any(x IN r.episodes WHERE x IN $eps) "
    "RETURN " + _FACT_FIELDS + " LIMIT $limit")
Q_FACTS_CREATED = (
    "MATCH (a:Entity)-[r:RELATES_TO {group_id: $g}]->(b:Entity) "
    "WHERE r.created_at >= datetime($since) AND r.created_at < datetime($until) "
    "RETURN " + _FACT_FIELDS + " LIMIT $limit")
Q_FACTS_PAIRS = (
    "UNWIND $pairs AS p MATCH (a:Entity {uuid: p[0]})-[r:RELATES_TO {group_id: $g}]->(b:Entity {uuid: p[1]}) "
    "RETURN " + _FACT_FIELDS + " LIMIT $limit")
Q_FACTS_ONLY_FROM = (
    "MATCH (a:Entity)-[r:RELATES_TO {group_id: $g}]->(b:Entity) "
    "WHERE r.dream_retired IS NULL AND size(r.episodes) > 0 AND all(x IN r.episodes WHERE x IN $eps) "
    "RETURN " + _FACT_FIELDS + " ORDER BY r.created_at LIMIT $limit")
Q_FACT = "MATCH (a:Entity)-[r:RELATES_TO {uuid: $id, group_id: $g}]->(b:Entity) RETURN " + _FACT_FIELDS
Q_ENTITIES = ("MATCH (n:Entity {group_id: $g}) WHERE n.uuid IN $ids "
              "OPTIONAL MATCH (n)-[r:RELATES_TO]-() RETURN n.uuid AS id, n.name AS name, count(r) AS facts, "
              "n.dream_merged_into AS merged_into")
Q_ENTITY_NAMES = ("MATCH (n:Entity {group_id: $g}) WHERE toLower(n.name) IN $names "
                  "OPTIONAL MATCH (n)-[r:RELATES_TO]-() RETURN n.uuid AS id, n.name AS name, count(r) AS facts, "
                  "n.dream_merged_into AS merged_into")
Q_EPISODES_NAMED = ("MATCH (e:Episodic {group_id: $g}) WHERE e.name IN $names "
                    "RETURN e.uuid AS id, e.name AS name")

W_RETIRE = (
    "MATCH (a:Entity)-[r:RELATES_TO {uuid: $id, group_id: $g}]->(b:Entity) WHERE r.dream_retired IS NULL "
    "SET r.dream_prev_invalid_at = r.invalid_at, r.dream_prev_expired_at = r.expired_at, "
    "r.invalid_at = coalesce(r.invalid_at, datetime($now)), r.expired_at = coalesce(r.expired_at, datetime($now)), "
    "r.dream_retired = $mark, r.dream_reason = $reason RETURN r.uuid AS id")
W_RESTORE = (
    "MATCH (a:Entity)-[r:RELATES_TO {uuid: $id, group_id: $g}]->(b:Entity) WHERE r.dream_retired IS NOT NULL "
    "SET r.invalid_at = r.dream_prev_invalid_at, r.expired_at = r.dream_prev_expired_at "
    "REMOVE r.dream_retired, r.dream_reason, r.dream_prev_invalid_at, r.dream_prev_expired_at RETURN r.uuid AS id")
W_MOVE_OUT = (
    "MATCH (from:Entity {uuid: $from, group_id: $g}), (to:Entity {uuid: $to, group_id: $g}) "
    "MATCH (from)-[r:RELATES_TO]->(x:Entity) WHERE x.uuid <> $to "
    "CREATE (to)-[n:RELATES_TO]->(x) SET n = properties(r), n.source_node_uuid = $to, "
    "n.dream_moved_from = $from, n.dream_moved_end = 'source' DELETE r RETURN n.uuid AS id")
W_MOVE_IN = (
    "MATCH (from:Entity {uuid: $from, group_id: $g}), (to:Entity {uuid: $to, group_id: $g}) "
    "MATCH (x:Entity)-[r:RELATES_TO]->(from) WHERE x.uuid <> $to "
    "CREATE (x)-[n:RELATES_TO]->(to) SET n = properties(r), n.target_node_uuid = $to, "
    "n.dream_moved_from = $from, n.dream_moved_end = 'target' DELETE r RETURN n.uuid AS id")
W_MOVE_MENTIONS = (
    "MATCH (from:Entity {uuid: $from, group_id: $g}), (to:Entity {uuid: $to, group_id: $g}) "
    "MATCH (e:Episodic)-[m:MENTIONS]->(from) "
    "CREATE (e)-[n:MENTIONS]->(to) SET n = properties(m), n.dream_moved_from = $from DELETE m RETURN count(n) AS n")
W_MARK_MERGED = ("MATCH (from:Entity {uuid: $from, group_id: $g}) SET from.dream_merged_into = $to "
                 "RETURN from.uuid AS id")
W_BACK_OUT = (
    "MATCH (from:Entity {uuid: $from, group_id: $g}), (to:Entity {uuid: $to, group_id: $g}) "
    "MATCH (to)-[r:RELATES_TO {dream_moved_from: $from, dream_moved_end: 'source'}]->(x:Entity) "
    "CREATE (from)-[n:RELATES_TO]->(x) SET n = properties(r), n.source_node_uuid = $from "
    "REMOVE n.dream_moved_from, n.dream_moved_end DELETE r RETURN n.uuid AS id")
W_BACK_IN = (
    "MATCH (from:Entity {uuid: $from, group_id: $g}), (to:Entity {uuid: $to, group_id: $g}) "
    "MATCH (x:Entity)-[r:RELATES_TO {dream_moved_from: $from, dream_moved_end: 'target'}]->(to) "
    "CREATE (x)-[n:RELATES_TO]->(from) SET n = properties(r), n.target_node_uuid = $from "
    "REMOVE n.dream_moved_from, n.dream_moved_end DELETE r RETURN n.uuid AS id")
W_BACK_MENTIONS = (
    "MATCH (from:Entity {uuid: $from, group_id: $g}), (to:Entity {uuid: $to, group_id: $g}) "
    "MATCH (e:Episodic)-[m:MENTIONS {dream_moved_from: $from}]->(to) "
    "CREATE (e)-[n:MENTIONS]->(from) SET n = properties(m) REMOVE n.dream_moved_from DELETE m RETURN count(n) AS n")
W_UNMARK_MERGED = ("MATCH (from:Entity {uuid: $from, group_id: $g}) REMOVE from.dream_merged_into "
                   "RETURN from.uuid AS id")

READS = (Q_EPISODES_SINCE, Q_EPISODES_BY_ID, Q_OWN_EPISODES, Q_FACTS_OF_EPISODES, Q_FACTS_CREATED,
         Q_FACTS_PAIRS, Q_FACTS_ONLY_FROM, Q_FACT, Q_ENTITIES, Q_ENTITY_NAMES, Q_EPISODES_NAMED)
WRITES = (W_RETIRE, W_RESTORE, W_MOVE_OUT, W_MOVE_IN, W_MOVE_MENTIONS, W_MARK_MERGED,
          W_BACK_OUT, W_BACK_IN, W_BACK_MENTIONS, W_UNMARK_MERGED)


class GraphError(RuntimeError):
    pass


def available() -> bool:
    from ..console import memgraph
    return memgraph.available()


def group() -> str:
    from ..console import memgraph
    return memgraph.group()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _run(statement: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
    if statement not in READS and statement not in WRITES:
        raise GraphError("not a dream statement")
    from ..console import memgraph
    try:
        base, user, password = memgraph.connection()
    except memgraph.GraphError as exc:
        raise GraphError(str(exc)) from None
    body = json.dumps({"statements": [{"statement": statement, "parameters": params}]}).encode()
    req = urllib.request.Request(
        base + "/db/neo4j/tx/commit", data=body, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()})
    try:
        with urllib.request.urlopen(req, timeout=QUERY_TIMEOUT) as resp:
            data = json.loads(resp.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise GraphError(f"the graph did not answer ({exc.__class__.__name__})") from None
    if data.get("errors"):
        raise GraphError("the graph refused the statement: " + str(data["errors"][0].get("code") or ""))
    res = (data.get("results") or [{}])[0]
    cols = res.get("columns") or []
    return [dict(zip(cols, row.get("row") or [])) for row in res.get("data") or []]


# ---- reads ----------------------------------------------------------------------------------------------

def episodes_since(since: float, until: float, limit: int = 3000) -> List[Dict[str, Any]]:
    return _run(Q_EPISODES_SINCE, {"g": group(), "since": iso(since), "until": iso(until),
                                   "clip": CLIP, "limit": int(limit)})


def episodes_by_id(ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    ids = sorted({str(i) for i in ids if i})
    out: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(ids), 300):
        for row in _run(Q_EPISODES_BY_ID, {"ids": ids[i:i + 300], "clip": CLIP}):
            out[row["id"]] = row
    return out


def own_episodes(prefix: str) -> List[Dict[str, Any]]:
    """Every episode this assistant's own conversation wrote (named msg-<message id>)."""
    return _run(Q_OWN_EPISODES, {"g": group(), "prefix": prefix, "clip": 240})


def facts_of_episodes(eps: Iterable[str], limit: int = 1500) -> List[Dict[str, Any]]:
    eps = sorted({str(e) for e in eps if e})
    out: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(eps), 400):
        for row in _run(Q_FACTS_OF_EPISODES, {"g": group(), "eps": eps[i:i + 400], "limit": int(limit)}):
            out[row["id"]] = row
    return list(out.values())


def facts_created(since: float, until: float, limit: int = 1500) -> List[Dict[str, Any]]:
    return _run(Q_FACTS_CREATED, {"g": group(), "since": iso(since), "until": iso(until), "limit": int(limit)})


def facts_for_pairs(pairs: Iterable[Any], limit: int = 2000) -> List[Dict[str, Any]]:
    """Every fact between each pair of entities, in both directions."""
    both = sorted({(str(a), str(b)) for a, b in pairs if a and b} | {(str(b), str(a)) for a, b in pairs if a and b})
    out: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(both), 300):
        for row in _run(Q_FACTS_PAIRS, {"g": group(), "pairs": [list(p) for p in both[i:i + 300]], "limit": int(limit)}):
            out[row["id"]] = row
    return list(out.values())


def facts_only_from(eps: Iterable[str], limit: int) -> List[Dict[str, Any]]:
    eps = sorted({str(e) for e in eps if e})
    if not eps or limit <= 0:
        return []
    return _run(Q_FACTS_ONLY_FROM, {"g": group(), "eps": eps, "limit": int(limit)})


def fact(fact_id: str) -> Optional[Dict[str, Any]]:
    rows = _run(Q_FACT, {"g": group(), "id": str(fact_id)})
    return rows[0] if rows else None


def entities(ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    ids = sorted({str(i) for i in ids if i})
    if not ids:
        return {}
    return {r["id"]: r for r in _run(Q_ENTITIES, {"g": group(), "ids": ids})}


def entities_named(names: Iterable[str]) -> List[Dict[str, Any]]:
    names = sorted({" ".join(str(n).lower().split()) for n in names if str(n).strip()})
    if not names:
        return []
    out: List[Dict[str, Any]] = []
    for i in range(0, len(names), 300):
        out += _run(Q_ENTITY_NAMES, {"g": group(), "names": names[i:i + 300]})
    return out


def episodes_named(names: Iterable[str]) -> Dict[str, str]:
    names = sorted({str(n) for n in names if n})
    if not names:
        return {}
    return {r["name"]: r["id"] for r in _run(Q_EPISODES_NAMED, {"g": group(), "names": names})}


# ---- changes ------------------------------------------------------------------------------------------

def retire(fact_id: str, mark: str, reason: str, now: float) -> bool:
    return bool(_run(W_RETIRE, {"g": group(), "id": str(fact_id), "mark": str(mark), "reason": str(reason),
                                "now": iso(now)}))


def restore(fact_id: str) -> bool:
    return bool(_run(W_RESTORE, {"g": group(), "id": str(fact_id)}))


def merge_entities(keep: str, gone: str) -> Dict[str, Any]:
    p = {"g": group(), "from": str(gone), "to": str(keep)}
    moved = [r["id"] for r in _run(W_MOVE_OUT, p)] + [r["id"] for r in _run(W_MOVE_IN, p)]
    mentions = sum(int(r.get("n") or 0) for r in _run(W_MOVE_MENTIONS, p))
    _run(W_MARK_MERGED, p)
    return {"moved": moved, "mentions": mentions}


def unmerge_entities(keep: str, gone: str) -> Dict[str, Any]:
    p = {"g": group(), "from": str(gone), "to": str(keep)}
    back = [r["id"] for r in _run(W_BACK_OUT, p)] + [r["id"] for r in _run(W_BACK_IN, p)]
    mentions = sum(int(r.get("n") or 0) for r in _run(W_BACK_MENTIONS, p))
    _run(W_UNMARK_MERGED, p)
    return {"moved_back": back, "mentions": mentions}


def episode_body(content: Any) -> str:
    """An episode's words without the speaker label Graphiti put in front ("Role: words")."""
    text = str(content or "")
    return text.split(": ", 1)[1] if ": " in text[:200] else text


def norm(text: Any) -> str:
    return re.sub(r"\W+", " ", str(text or "").lower()).strip()
