"""The console's read-only picture of the long-term memory graph: entities as nodes, the dated
facts between them as links, and one node's facts with where each was learned.

The graph is Graphiti's Neo4j. This module only ever sends the fixed MATCH ... RETURN queries
below, with the values passed as parameters, so nothing a browser sends can become a write.
Nothing here touches the live memory path (gate/graphmem.py): it neither writes nor recalls.

Where the graph lives is per bot (each bot's memory is its own graph):
  MEMORY_GRAPH_URL / MEMORY_GRAPH_USER / MEMORY_GRAPH_PASSWORD   Neo4j's HTTP address and login, or
  MEMORY_GRAPH_CONTAINER   the Neo4j docker container on this host: its address and login (the
                           container's own NEO4J_AUTH) are read from docker, so no password is copied;
  MEMORY_GRAPH_GROUP       the Graphiti group to show (default: this bot's GRAPHITI_GROUP).

What a run would be refused never reaches the browser: facts that look like patient data are
withheld, and anything shaped like a credential is masked.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from ..gate import ccsessions, macfiles

DEFAULT_NODES = 250
MAX_NODES = 600
NEIGHBOUR_LIMIT = 40
MAX_FACTS = 150
CACHE_SECONDS = 30.0
QUERY_TIMEOUT = 20.0

TYPES = ("person", "org", "agent", "chat", "contact", "topic")

# ---- the fixed queries (read-only; values only ever go in as parameters) ----------------------------------------
Q_TOTALS = ("MATCH (n:Entity {group_id: $g}) WITH count(n) AS nodes "
            "OPTIONAL MATCH ()-[r:RELATES_TO {group_id: $g}]->() RETURN nodes, count(r) AS facts")
Q_TOP = ("MATCH (n:Entity {group_id: $g})-[r:RELATES_TO]-() "
         "WITH n, count(r) AS d, max(coalesce(r.valid_at, r.created_at)) AS seen "
         "ORDER BY d DESC LIMIT $limit RETURN n.uuid AS id, n.name AS name, d, seen")
Q_NODES = ("MATCH (n:Entity {group_id: $g})-[r:RELATES_TO]-() WHERE n.uuid IN $ids "
           "RETURN n.uuid AS id, n.name AS name, count(r) AS d, max(coalesce(r.valid_at, r.created_at)) AS seen")
Q_LINKS = ("MATCH (a:Entity {group_id: $g})-[r:RELATES_TO]->(b:Entity {group_id: $g}) "
           "WHERE a.uuid IN $ids AND b.uuid IN $ids AND r.dream_retired IS NULL "
           "RETURN a.uuid AS s, b.uuid AS t, count(r) AS c, collect(r.name)[0..3] AS rels, "
           "sum(CASE WHEN r.invalid_at IS NULL THEN 1 ELSE 0 END) AS live, "
           "max(coalesce(r.valid_at, r.created_at)) AS seen")
Q_HINTS = ("MATCH (n:Entity {group_id: $g})-[r:RELATES_TO]-() WHERE n.uuid IN $ids AND r.name IN $rels "
           "RETURN n.uuid AS id, r.name AS rel, startNode(r) = n AS out, count(r) AS c")
Q_SEARCH = ("MATCH (n:Entity {group_id: $g}) WHERE toLower(n.name) CONTAINS $q WITH n LIMIT 400 "
            "OPTIONAL MATCH (n)-[r:RELATES_TO]-() WITH n, count(r) AS d ORDER BY d DESC LIMIT $limit "
            "RETURN n.uuid AS id, n.name AS name, d")
Q_NEIGHBOURS = ("MATCH (c:Entity {uuid: $id, group_id: $g})-[r:RELATES_TO]-(m:Entity {group_id: $g}) "
                "WHERE m.uuid <> $id WITH m, count(r) AS c ORDER BY c DESC LIMIT $limit RETURN m.uuid AS id")
Q_FACTS = ("MATCH (n:Entity {uuid: $id, group_id: $g})-[r:RELATES_TO]-(m:Entity) WHERE r.dream_retired IS NULL "
           "RETURN r.uuid AS id, r.name AS rel, r.fact AS fact, r.valid_at AS valid, r.invalid_at AS invalid, "
           "r.created_at AS created, r.episodes AS eps, startNode(r) = n AS out, m.uuid AS other_id, "
           "m.name AS other ORDER BY coalesce(r.valid_at, r.created_at) DESC LIMIT $limit")
Q_EPISODES = ("MATCH (e:Episodic) WHERE e.uuid IN $ids "
              "RETURN e.uuid AS id, e.name AS name, e.source_description AS descr, e.valid_at AS at")
Q_ONE = "MATCH (n:Entity {uuid: $id, group_id: $g}) RETURN n.uuid AS id, n.name AS name"
# Episodes whole (gate/episodes.py): the ledgers' transcripts and emails live only here, and a fact's
# episodes and an episode's facts are found through the graph's own links.
_EP_FIELDS = ("RETURN e.uuid AS id, e.name AS name, e.content AS content, e.source_description AS descr, "
              "toString(e.valid_at) AS at")
_LEDGER = "(e.name STARTS WITH 'tgacct-' OR e.name STARTS WITH 'gmail-')"
Q_EP_BY_IDS = "MATCH (e:Episodic {group_id: $g}) WHERE e.uuid IN $ids " + _EP_FIELDS
Q_EP_BY_NAMES = "MATCH (e:Episodic {group_id: $g}) WHERE e.name IN $names " + _EP_FIELDS
Q_EP_LEDGER = ("MATCH (e:Episodic {group_id: $g}) WHERE " + _LEDGER + " "
               "AND ($prefix = '' OR e.name STARTS WITH $prefix) "
               "AND ($before = '' OR toString(e.valid_at) < $before) AND ($since = '' OR toString(e.valid_at) >= $since) "
               "AND ($until = '' OR toString(e.valid_at) < $until) "
               "AND all(w IN $words WHERE toLower(e.content) CONTAINS w) "
               "WITH e ORDER BY toString(e.valid_at) DESC LIMIT $limit " + _EP_FIELDS)
Q_EP_AFTER = ("MATCH (e:Episodic {group_id: $g}) WHERE e.name STARTS WITH $prefix AND toString(e.valid_at) > $after "
              "WITH e ORDER BY toString(e.valid_at) ASC LIMIT $limit " + _EP_FIELDS)
Q_EP_FACTS = ("MATCH (e:Episodic {uuid: $id, group_id: $g})-[:MENTIONS]->(a:Entity)-[r:RELATES_TO]->(b:Entity) "
              "WHERE e.uuid IN r.episodes AND r.dream_retired IS NULL "
              "WITH DISTINCT r, a, b ORDER BY coalesce(r.valid_at, r.created_at) DESC LIMIT $limit "
              "RETURN r.uuid AS id, r.name AS rel, r.fact AS fact, toString(r.valid_at) AS valid, "
              "toString(r.invalid_at) AS invalid, a.uuid AS a_id, a.name AS a, b.uuid AS b_id, b.name AS b")
Q_FACT_EPS = ("MATCH ()-[r:RELATES_TO {uuid: $id, group_id: $g}]->() WITH r LIMIT 1 "
              "MATCH (e:Episodic) WHERE e.uuid IN r.episodes RETURN e.name AS name, toString(e.valid_at) AS at")
Q_FACT_TEXTS = "MATCH ()-[r:RELATES_TO {group_id: $g}]->() WHERE r.uuid IN $ids RETURN r.uuid AS id, r.fact AS fact"
# The mail episodes in name order after a name (gate/mailpeople.py fills who was on each from its stored words).
Q_MAIL_EPS = ("MATCH (e:Episodic {group_id: $g}) WHERE e.name STARTS WITH 'gmail-' AND e.name > $after "
              "WITH e ORDER BY e.name ASC LIMIT $limit RETURN e.name AS name, e.content AS content")
Q_EP_NAMES = "MATCH (e:Episodic {group_id: $g}) WHERE e.name STARTS WITH $prefix RETURN e.name AS name"
# Every episode in name order after a name, whole (gate/memconvert.py: the dry run of keeping pointers).
# In (name, id) order after one episode: many episodes share a name (the store's row numbers were used twice), so the
# cursor is the name and the id, and a page boundary inside a run of one name skips none of them.
Q_EP_PAGE = ("MATCH (e:Episodic {group_id: $g}) WHERE e.name > $after OR (e.name = $after AND e.uuid > $after_id) "
             "WITH e ORDER BY e.name ASC, e.uuid ASC LIMIT $limit " + _EP_FIELDS)
# One reader's view (console/brainperm.py): facts with the names of the episodes they were learned from, which is what
# the gate's read rule (graphmem.readable_by) needs. Read-only like the rest.
_WITH_EPS = ("OPTIONAL MATCH (e:Episodic) WHERE e.uuid IN r.episodes "
             "WITH r, s, t, collect(e.name) AS eps "
             "RETURN r.uuid AS id, r.name AS rel, r.fact AS fact, toString(r.valid_at) AS valid, "
             "toString(r.invalid_at) AS invalid, toString(r.created_at) AS created, "
             "toString(coalesce(r.valid_at, r.created_at)) AS seen, s.uuid AS s, t.uuid AS t, eps")
Q_EDGES_AMONG = ("MATCH (s:Entity {group_id: $g})-[r:RELATES_TO]->(t:Entity {group_id: $g}) "
                 "WHERE s.uuid IN $ids AND t.uuid IN $ids AND r.dream_retired IS NULL " + _WITH_EPS)
Q_NODE_EDGES = ("MATCH (n:Entity {uuid: $id, group_id: $g})-[r:RELATES_TO]-(:Entity) WHERE r.dream_retired IS NULL "
                "WITH DISTINCT r ORDER BY coalesce(r.valid_at, r.created_at) DESC LIMIT $limit "
                "MATCH (s:Entity)-[r]->(t:Entity) " + _WITH_EPS)
Q_NEWEST = ("MATCH (s:Entity {group_id: $g})-[r:RELATES_TO {group_id: $g}]->(t:Entity) WHERE r.dream_retired IS NULL "
            "WITH r, s, t ORDER BY r.created_at DESC SKIP $skip LIMIT $limit " + _WITH_EPS)
Q_FACTS_BY_IDS = ("MATCH (s:Entity)-[r:RELATES_TO {group_id: $g}]->(t:Entity) WHERE r.uuid IN $ids " + _WITH_EPS)
# The chat-message items each fact was learned from, by the items' own ids (gate/memorigin.py: where an item came from
# is worked out from the item itself, never from the row that has its number). An item already known ($known) comes
# back without its words.
Q_FACT_ITEMS = ("MATCH ()-[r:RELATES_TO {group_id: $g}]->() WHERE r.uuid IN $ids "
                "MATCH (e:Episodic {group_id: $g}) WHERE e.uuid IN r.episodes AND e.name STARTS WITH 'msg-' "
                "RETURN r.uuid AS fact, e.uuid AS id, e.name AS name, "
                "CASE WHEN e.uuid IN $known THEN null ELSE e.content END AS content, "
                "CASE WHEN e.uuid IN $known THEN null ELSE e.source_description END AS descr, "
                "toString(e.valid_at) AS at")
ALL_QUERIES = (Q_FACT_ITEMS, Q_EP_PAGE, Q_EP_NAMES, Q_FACT_TEXTS, Q_TOTALS, Q_TOP, Q_NODES, Q_LINKS, Q_HINTS, Q_SEARCH, Q_NEIGHBOURS, Q_FACTS, Q_EPISODES, Q_ONE,
               Q_EP_BY_IDS, Q_EP_BY_NAMES, Q_EP_LEDGER, Q_EP_AFTER, Q_EP_FACTS, Q_FACT_EPS, Q_MAIL_EPS,
               Q_EDGES_AMONG, Q_NODE_EDGES, Q_NEWEST, Q_FACTS_BY_IDS)

# ---- who a node is: the relations that say so, then the shape of its name --------------------------------
_PERSON_OUT = ("WORKS_AT", "WORKS_FOR", "HAS_ROLE", "HAS_POSITION", "INTERVIEWED_BY", "SENT_EMAIL",
               "SENT_EMAIL_TO", "SENT_MESSAGE_TO", "WORKS_WITH", "WORKS_ON", "SAID", "SAYS", "ASKED_ABOUT",
               "ASKS_ABOUT", "MANAGES", "ATTENDS", "ATTENDED", "LIVES_IN", "STUDIES_AT")
_ORG_IN = ("WORKS_AT", "WORKS_FOR", "STUDIES_AT", "MEMBER_OF", "INVESTED_IN", "FOUNDED_BY")
HINT_RELATIONS = sorted(set(_PERSON_OUT) | set(_ORG_IN))
_PHONE = re.compile(r"^\+?[\d][\d\s().-]{6,}$")
_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_AGENT = re.compile(r"(^@)|\bbot\b|bot$|\b(claude|gpt|codex|gemini|assistant|agent)\b", re.I)
_CHAT = re.compile(r"group chat|\bchat\b|\bthread\b|\bchannel\b|telegram|imessage|whatsapp|\bsms\b|\binbox\b", re.I)
_ORG = re.compile(r"\b(inc|llc|ltd|corp|co|company|capital|group|university|college|school|bank|labs?|ventures?|"
                  r"partners|fund|foundation|institute|society|club|association|team|office|center|centre)\b\.?", re.I)
_NAME_WORD = re.compile(r"^[A-Z][a-z]+(?:['’-][A-Za-z]+)?\.?$|^[A-Z]\.?$")


def classify(name: str, hints: Optional[Dict[str, int]] = None) -> str:
    """person, org, agent, chat, contact or topic: a plain guess from the name and the relations it
    appears in. Graphiti stores every entity with the one label, so the type is read from these."""
    hints = hints or {}
    n = " ".join(str(name or "").split())
    if _EMAIL.match(n) or _PHONE.match(n):
        return "contact"
    if _AGENT.search(n):
        return "agent"
    if _CHAT.search(n):
        return "chat"
    if hints.get("org_in", 0) > hints.get("person_out", 0) and hints.get("org_in", 0) > 0:
        return "org"
    if _ORG.search(n):
        return "org"
    words = n.split()
    if 2 <= len(words) <= 4 and all(_NAME_WORD.match(w) for w in words):
        return "person"
    if hints.get("person_out", 0) > 0 and 1 <= len(words) <= 3 and all(w[:1].isupper() and w.isalpha() for w in words):
        return "person"
    return "topic"


# ---- what never reaches the browser -------------------------------------------------------------------------
WITHHELD = "[withheld]"


def clean_fact(text: Any) -> Tuple[str, bool]:
    """(text, withheld). Anything that may hold patient data is withheld; credentials are masked."""
    t = " ".join(str(text or "").split())
    if not t:
        return "", False
    if macfiles._PHI.search(t):
        return WITHHELD, True
    return ccsessions._SECRETS.sub("[masked]", t)[:600], False


def name_blocked(name: str) -> bool:
    return bool(macfiles._PHI.search(name or ""))


# ---- where the graph is ---------------------------------------------------------------------------------------
class GraphError(RuntimeError):
    pass


_conn_lock = threading.Lock()
_conn: Dict[str, Any] = {"at": 0.0, "value": None}


def _docker(*args: str) -> str:
    try:
        out = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GraphError(f"docker is not reachable ({exc.__class__.__name__})") from None
    if out.returncode:
        raise GraphError("the graph container is not reachable")
    return out.stdout.strip()


def _from_container(name: str) -> Tuple[str, str, str]:
    ip = _docker("inspect", name, "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}").split()
    if not ip:
        raise GraphError("the graph container has no address")
    auth = _docker("exec", name, "printenv", "NEO4J_AUTH")
    user, _, password = auth.partition("/")
    if not password:
        raise GraphError("the graph container has no login")
    return f"http://{ip[0]}:7474", user or "neo4j", password


def connection(refresh: bool = False) -> Tuple[str, str, str]:
    """(base url, user, password) of this bot's graph, or GraphError when none is configured."""
    url = (os.getenv("MEMORY_GRAPH_URL") or "").strip().rstrip("/")
    if url:
        return url, (os.getenv("MEMORY_GRAPH_USER") or "neo4j").strip(), os.getenv("MEMORY_GRAPH_PASSWORD") or ""
    container = (os.getenv("MEMORY_GRAPH_CONTAINER") or "").strip()
    if not container:
        raise GraphError("no graph is set up for this bot")
    with _conn_lock:
        if refresh or not _conn["value"] or time.time() - _conn["at"] > 600:
            _conn["value"], _conn["at"] = _from_container(container), time.time()
        return _conn["value"]


def group() -> str:
    from .. import instance
    return (os.getenv("MEMORY_GRAPH_GROUP") or "").strip() or instance.GRAPHITI_GROUP


def available() -> bool:
    return bool((os.getenv("MEMORY_GRAPH_URL") or os.getenv("MEMORY_GRAPH_CONTAINER") or "").strip())


def _run(statement: str, params: Dict[str, Any], *, retry: bool = True,
         timeout: float = QUERY_TIMEOUT) -> List[Dict[str, Any]]:
    if statement not in ALL_QUERIES:
        raise GraphError("not a graph query")
    base, user, password = connection()
    body = json.dumps({"statements": [{"statement": statement, "parameters": params}]}).encode()
    req = urllib.request.Request(
        base + "/db/neo4j/tx/commit", data=body, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        if retry and (os.getenv("MEMORY_GRAPH_CONTAINER") or "").strip() and not (os.getenv("MEMORY_GRAPH_URL") or "").strip():
            connection(refresh=True)        # the container may have moved to a new address
            return _run(statement, params, retry=False, timeout=timeout)
        raise GraphError(f"the graph did not answer ({exc.__class__.__name__})") from None
    if data.get("errors"):
        raise GraphError("the graph refused the query")
    res = (data.get("results") or [{}])[0]
    cols = res.get("columns") or []
    return [dict(zip(cols, row.get("row") or [])) for row in res.get("data") or []]


# ---- the views ------------------------------------------------------------------------------------------------------
_cache: Dict[Tuple[Any, ...], Tuple[float, Any]] = {}
_cache_lock = threading.Lock()


def _cached(key: Tuple[Any, ...], make):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    value = make()
    with _cache_lock:
        _cache[key] = (now, value)
        if len(_cache) > 64:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:16]:
                _cache.pop(k, None)
    return value


def _iso(value: Any) -> str:
    return str(value or "")


def _hints(g: str, ids: List[str]) -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    if not ids:
        return out
    for row in _run(Q_HINTS, {"g": g, "ids": ids, "rels": HINT_RELATIONS}):
        h = out.setdefault(row["id"], {"person_out": 0, "org_in": 0})
        if row["out"] and row["rel"] in _PERSON_OUT:
            h["person_out"] += int(row["c"])
        if not row["out"] and row["rel"] in _ORG_IN:
            h["org_in"] += int(row["c"])
    return out


def _assemble(g: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Nodes (with their type) and the links among them, from rows of id, name, d, seen."""
    rows = [r for r in rows if r.get("name") and not name_blocked(str(r["name"]))]
    ids = [r["id"] for r in rows]
    hints = _hints(g, ids)
    nodes = [{"id": r["id"], "name": " ".join(str(r["name"]).split()), "facts": int(r.get("d") or 0),
              "seen": _iso(r.get("seen")), "type": classify(str(r["name"]), hints.get(r["id"]))} for r in rows]
    links = []
    if len(ids) > 1:
        for r in _run(Q_LINKS, {"g": g, "ids": ids}):
            links.append({"s": r["s"], "t": r["t"], "n": int(r["c"]), "live": int(r["live"]),
                          "rel": [str(x) for x in (r.get("rels") or [])], "seen": _iso(r.get("seen"))})
    return {"nodes": nodes, "links": links}


def overview(limit: int = DEFAULT_NODES) -> Dict[str, Any]:
    """The most connected entities and every link among them."""
    limit = max(10, min(MAX_NODES, int(limit)))
    g = group()

    def make() -> Dict[str, Any]:
        top = _run(Q_TOP, {"g": g, "limit": limit})
        view = _assemble(g, top)
        totals = (_run(Q_TOTALS, {"g": g}) or [{}])[0]
        view["total"] = {"nodes": int(totals.get("nodes") or 0), "facts": int(totals.get("facts") or 0)}
        return view
    return _cached(("overview", g, limit), make)


def search(q: str, limit: int = 8) -> Dict[str, Any]:
    q = " ".join(str(q or "").lower().split())[:80]
    if len(q) < 2:
        return {"results": []}
    g = group()
    rows = _run(Q_SEARCH, {"g": g, "q": q, "limit": max(1, min(20, int(limit)))})
    rows = [r for r in rows if r.get("name") and not name_blocked(str(r["name"]))]
    hints = _hints(g, [r["id"] for r in rows])
    return {"results": [{"id": r["id"], "name": " ".join(str(r["name"]).split()), "facts": int(r.get("d") or 0),
                         "type": classify(str(r["name"]), hints.get(r["id"]))} for r in rows]}


def neighbours(node_id: str, limit: int = NEIGHBOUR_LIMIT) -> Dict[str, Any]:
    """One entity, the ones it shares the most facts with, and the links among them all."""
    g = group()
    node_id = str(node_id or "")[:80]
    if not _run(Q_ONE, {"g": g, "id": node_id}):
        raise KeyError("no such entity")
    near = _run(Q_NEIGHBOURS, {"g": g, "id": node_id, "limit": max(1, min(100, int(limit)))})
    ids = [node_id] + [r["id"] for r in near]
    rows = _run(Q_NODES, {"g": g, "ids": ids})
    view = _assemble(g, rows)
    view["center"] = node_id
    return view


def _channel(name: str, descr: str) -> str:
    if name.startswith("gmail-"):
        return "mail"
    if name.startswith("tgacct-"):
        return "telegram"
    m = re.search(r"\b(telegram|imessage|whatsapp|sms|email|e-mail|mail|voice|call|slack|drive|github)\b", descr or "", re.I)
    if m:
        word = m.group(1).lower()
        return "mail" if word in ("email", "e-mail") else word
    return "note"


def facts(node_id: str, limit: int = MAX_FACTS) -> Dict[str, Any]:
    """One entity's facts, newest first: the words, who it is with, when it held, and where it was learned."""
    g = group()
    node_id = str(node_id or "")[:80]
    one = _run(Q_ONE, {"g": g, "id": node_id})
    if not one:
        raise KeyError("no such entity")
    rows = _run(Q_FACTS, {"g": g, "id": node_id, "limit": max(1, min(400, int(limit)))})
    ep_ids = sorted({e for r in rows for e in (r.get("eps") or [])})
    episodes: Dict[str, Dict[str, str]] = {}
    for i in range(0, len(ep_ids), 200):
        for e in _run(Q_EPISODES, {"ids": ep_ids[i:i + 200]}):
            episodes[e["id"]] = {"channel": _channel(str(e.get("name") or ""), str(e.get("descr") or "")),
                                 "at": _iso(e.get("at")), "name": str(e.get("name") or "")}
    out, withheld = [], 0
    for r in rows:
        text, hidden = clean_fact(r.get("fact"))
        if hidden:
            withheld += 1
            continue
        if not text or name_blocked(str(r.get("other") or "")):
            continue
        found = [episodes[e] for e in (r.get("eps") or []) if e in episodes]
        src = {k: found[0][k] for k in ("channel", "at")} if found else None
        out.append({"id": r["id"], "rel": str(r.get("rel") or "")[:60], "fact": text, "out": bool(r.get("out")),
                    "other": {"id": r.get("other_id"), "name": " ".join(str(r.get("other") or "").split())},
                    "valid": _iso(r.get("valid")), "invalid": _iso(r.get("invalid")), "learned": _iso(r.get("created")),
                    "source": src,
                    # Where it was learned, as the read rule needs it (the console's access marks, brainreaders.py);
                    # taken off before the view leaves the gateway.
                    "_episodes": [e["name"] for e in found if e["name"]], "_group": g})
    hints = _hints(g, [node_id])
    name = " ".join(str(one[0]["name"]).split())
    return {"id": node_id, "name": name, "type": classify(name, hints.get(node_id)), "facts": out, "withheld": withheld}


# ---- episodes (gate/episodes.py reads these; nothing here decides who may see them) -------------------------------
def episodes_by_ids(ids: List[str]) -> List[Dict[str, Any]]:
    ids = [str(i)[:80] for i in ids if i][:200]
    return _run(Q_EP_BY_IDS, {"g": group(), "ids": ids}) if ids else []


def episodes_by_names(names: List[str]) -> List[Dict[str, Any]]:
    names = [str(n)[:240] for n in names if n][:200]
    return _run(Q_EP_BY_NAMES, {"g": group(), "names": names}) if names else []


def fact_items(fact_ids: List[str], known: Any = (), timeout: float = QUERY_TIMEOUT) -> List[Dict[str, Any]]:
    """The chat-message items each fact was learned from: {fact, id, name, content, descr, at}, content and descr
    None for an item in `known` (its origin is already worked out). Read-only."""
    ids = [str(i)[:80] for i in fact_ids if i][:200]
    if not ids:
        return []
    return _run(Q_FACT_ITEMS, {"g": group(), "ids": ids, "known": [str(k)[:80] for k in known or [] if k][:5000]},
                timeout=timeout)


def ledger_episodes(*, words: List[str], since: str = "", until: str = "", before: str = "", prefix: str = "",
                    limit: int = 30) -> List[Dict[str, Any]]:
    """The ledger episodes (Telegram transcripts, emails), newest first, every word in their text."""
    return _run(Q_EP_LEDGER, {"g": group(), "words": [str(w).lower()[:80] for w in words][:9], "since": since,
                              "until": until, "before": before, "prefix": str(prefix or "")[:80],
                              "limit": max(1, min(200, int(limit)))})


def episode_names(prefix: str) -> List[str]:
    """The names of every episode whose name starts with this (for the back-fill: which stored messages the graph holds)."""
    return [str(r["name"]) for r in _run(Q_EP_NAMES, {"g": group(), "prefix": str(prefix)[:40]})]


def episode_page(after: str = "", limit: int = 200, after_id: str = "") -> List[Dict[str, Any]]:
    """Episodes whole (id, name, content, descr, at) in (name, id) order after the episode (after, after_id).
    Read-only."""
    return _run(Q_EP_PAGE, {"g": group(), "after": str(after or "")[:240], "after_id": str(after_id or "")[:80],
                            "limit": max(1, min(500, int(limit)))})


def ledger_after(*, prefix: str, after: str, limit: int = 3) -> List[Dict[str, Any]]:
    if not prefix or not after:
        return []
    return _run(Q_EP_AFTER, {"g": group(), "prefix": str(prefix)[:80], "after": after, "limit": max(1, min(50, int(limit)))})


def mail_episodes(after: str = "", limit: int = 200) -> List[Dict[str, Any]]:
    """Mail episodes (name and stored words) in name order after `after`. Read-only."""
    return _run(Q_MAIL_EPS, {"g": group(), "after": str(after or "")[:240], "limit": max(1, min(500, int(limit)))})


def episode_facts(uuid: str, limit: int = 40) -> List[Dict[str, Any]]:
    """What the graph learned from one episode: each fact, cleaned as facts() cleans it, with the two
    entities it links (their graph ids lead to their place in the graph)."""
    out = []
    for r in _run(Q_EP_FACTS, {"g": group(), "id": str(uuid)[:80], "limit": max(1, min(200, int(limit)))}):
        text, hidden = clean_fact(r.get("fact"))
        if hidden or not text or name_blocked(str(r.get("a") or "")) or name_blocked(str(r.get("b") or "")):
            continue
        out.append({"id": r["id"], "rel": str(r.get("rel") or "")[:60], "fact": text,
                    "valid": _iso(r.get("valid")), "invalid": _iso(r.get("invalid")),
                    "nodes": [{"id": r.get("a_id"), "name": " ".join(str(r.get("a") or "").split())},
                              {"id": r.get("b_id"), "name": " ".join(str(r.get("b") or "").split())}]})
    return out


def fact_episode_names(fact_id: str) -> List[str]:
    """The names of the episodes one fact was learned from, newest first."""
    if not fact_id:
        return []
    rows = _run(Q_FACT_EPS, {"g": group(), "id": str(fact_id)[:80]})
    return [str(r["name"]) for r in sorted(rows, key=lambda r: str(r.get("at") or ""), reverse=True) if r.get("name")]


# ---- one reader's view: facts as the gate's read rule takes them (console/brainperm.py decides nothing here) ----------
def _as_gate(rows: List[Dict[str, Any]], g: str) -> List[Dict[str, Any]]:
    """Rows of the _WITH_EPS queries as graphmem.readable_by takes facts: uuid, group_id, episodes (their names), and
    the words (the subject rule reads them), with the two ends and dates the views draw from."""
    out = []
    for r in rows:
        if not r.get("id"):
            continue
        out.append({"uuid": str(r["id"]), "group_id": g, "name": str(r.get("rel") or ""), "fact": str(r.get("fact") or ""),
                    "episodes": [str(e) for e in r.get("eps") or [] if e], "valid_at": r.get("valid") or "",
                    "invalid_at": r.get("invalid") or "", "created_at": r.get("created") or "",
                    "_s": r.get("s"), "_t": r.get("t"), "_seen": _iso(r.get("seen"))})
    return out


def edges_among(ids: List[str]) -> List[Dict[str, Any]]:
    """Every fact between two of these entities, with its episodes' names (cached as the overview is)."""
    g = group()
    ids = sorted({str(i)[:80] for i in ids if i})[:MAX_NODES]
    if len(ids) < 2:
        return []
    return _cached(("edges", g, tuple(ids)), lambda: _as_gate(_run(Q_EDGES_AMONG, {"g": g, "ids": ids}), g))


def node_edges(node_id: str, limit: int = 400) -> List[Dict[str, Any]]:
    """One entity's newest facts, with their episodes' names."""
    g = group()
    return _as_gate(_run(Q_NODE_EDGES, {"g": g, "id": str(node_id or "")[:80], "limit": max(1, min(1000, int(limit)))}), g)


def newest_facts(skip: int = 0, limit: int = 200) -> List[Dict[str, Any]]:
    """The newest facts learned, with their episodes' names."""
    g = group()
    return _as_gate(_run(Q_NEWEST, {"g": g, "skip": max(0, int(skip)), "limit": max(1, min(1000, int(limit)))}), g)


def facts_by_ids(ids: List[str]) -> List[Dict[str, Any]]:
    """Some facts by id, with their episodes' names."""
    g = group()
    ids = [str(i)[:80] for i in ids if i][:200]
    return _as_gate(_run(Q_FACTS_BY_IDS, {"g": g, "ids": ids}), g) if ids else []


def view_from_facts(rows: List[Dict[str, Any]], kept: List[Dict[str, Any]], *, center: str = "") -> Dict[str, Any]:
    """A graph view (as overview and neighbours draw it) made from the kept facts alone: the entities of `rows`
    that hold at least one of them, in their order, each sized by how many it holds, and the links among them."""
    count: Dict[str, int] = {}
    seen: Dict[str, str] = {}
    pairs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for f in kept:
        s, t = str(f.get("_s") or ""), str(f.get("_t") or "")
        if not s or not t:
            continue
        for n in (s, t):
            count[n] = count.get(n, 0) + 1
            seen[n] = max(seen.get(n, ""), f.get("_seen") or "")
        p = pairs.setdefault((s, t), {"s": s, "t": t, "n": 0, "live": 0, "rel": [], "seen": ""})
        p["n"] += 1
        p["live"] += 0 if f.get("invalid_at") else 1
        if f.get("name") and len(p["rel"]) < 3:
            p["rel"].append(str(f["name"]))
        p["seen"] = max(p["seen"], f.get("_seen") or "")
    nodes = [dict(n, facts=count[n["id"]], seen=seen.get(n["id"], n.get("seen") or ""))
             for n in rows if n.get("id") in count]
    keep = {n["id"] for n in nodes}
    links = [p for p in pairs.values() if p["s"] in keep and p["t"] in keep]
    view: Dict[str, Any] = {"nodes": nodes, "links": links}
    if center:
        view["center"] = center
    return view


def fact_texts(ids: List[str]) -> Dict[str, str]:
    """Some facts' words by id, cleaned as facts() cleans them (the console's list of access changes)."""
    ids = [str(i)[:80] for i in ids if i][:200]
    out: Dict[str, str] = {}
    for r in _run(Q_FACT_TEXTS, {"g": group(), "ids": ids}) if ids else []:
        text, hidden = clean_fact(r.get("fact"))
        out[str(r["id"])] = text if not hidden else WITHHELD
    return out
