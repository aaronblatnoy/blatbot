"""A made-up memory service answered in memory: the read routes the gateway uses over HTTP (graphmem._post, _get).

serve(monkeypatch, episodes, facts) answers POST /episodes/by-uuid, POST /episodes/by-name, POST /entity-edges/by-uuid
and GET /entity-edge/<id> from the given rows, in the service's own shape, and counts each call. `episodes` are rows
as the graph store gave them ({id, name, content, descr, at}); `facts` are fact id -> {"episodes": [...], ...}.
Nothing here reaches a network."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional


def serve(monkeypatch: Any, episodes: Dict[str, Dict[str, Any]], facts: Optional[Dict[str, Dict[str, Any]]] = None,
          group: Optional[str] = None) -> SimpleNamespace:
    from inkbox_claude.gate import graphmem, memorigin
    monkeypatch.setenv("GRAPHITI_URL", "http://memory.test")
    memorigin.set_fetch(None)
    memorigin.clear_cache()
    monkeypatch.setattr(memorigin, "_no_facts_route_until", 0.0)
    g = group or graphmem.SHARED_GROUP
    calls: List[tuple] = []
    facts = facts if facts is not None else {}

    def shape(r: Dict[str, Any]) -> Dict[str, Any]:
        return {"uuid": r["id"], "name": r["name"], "group_id": g, "source_description": r.get("descr") or "",
                "valid_at": r.get("at"), "created_at": r.get("at"), "content": r.get("content")}

    def fact(fid: str) -> Dict[str, Any]:
        return dict({"uuid": fid, "group_id": g, "fact": "", "sources": []}, **facts[fid])

    def post(path: str, payload: Dict[str, Any], timeout: float) -> Any:
        calls.append((path, tuple(payload.get("uuids") or payload.get("names") or ())))
        if path == "/episodes/by-uuid":
            return {"episodes": [shape(episodes[i]) for i in payload["uuids"] if i in episodes]}
        if path == "/episodes/by-name":
            return {"episodes": [shape(r) for r in episodes.values() if r["name"] in payload["names"]]}
        if path == "/entity-edges/by-uuid":
            return {"facts": [fact(i) for i in payload["uuids"] if i in facts]}
        raise AssertionError(f"not a route this fake answers: {path}")

    def get(path: str, timeout: float) -> Any:
        calls.append((path, ()))
        fid = path.rsplit("/", 1)[1]
        if path.startswith("/entity-edge/") and fid in facts:
            return fact(fid)
        return {}

    monkeypatch.setattr(graphmem, "_post", post)
    monkeypatch.setattr(graphmem, "_get", get)
    return SimpleNamespace(calls=calls, episodes=episodes, facts=facts)
