"""What Blatbot uses of Graphiti beyond add and search (gate/graphmem.py): "what was true then" in a search, a
fact's history and an entity's page for the console. Every name, id and address here is invented; the service
is stubbed."""

from __future__ import annotations

import json

from inkbox_claude.gate import graphmem
from test_brain_readers import world  # noqa: F401  (the shared made-up world)

HISTORY = {"fact": "e2", "history": [
    {"uuid": "e1", "name": "LIVES_IN", "fact": "Olive lives in Porto.", "group_id": graphmem.SHARED_GROUP,
     "valid_at": "2025-01-01T00:00:00+00:00", "invalid_at": "2026-03-01T00:00:00+00:00", "expired_at": "2026-03-02T00:00:00+00:00",
     "created_at": "2025-01-02T00:00:00+00:00", "episodes": ["msg-2"]},
    {"uuid": "e2", "name": "LIVES_IN", "fact": "Olive lives in Lisbon.", "group_id": graphmem.SHARED_GROUP,
     "valid_at": "2026-03-01T00:00:00+00:00", "invalid_at": None, "expired_at": None,
     "created_at": "2026-03-02T00:00:00+00:00", "episodes": ["msg-2"]},
    {"uuid": "x9", "name": "LIVES_IN", "fact": "from another group", "group_id": "elsewhere"},
]}


def test_as_of_asks_the_graph_for_what_was_true_then(monkeypatch):
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    sent = []
    monkeypatch.setattr(graphmem, "_post", lambda path, body, timeout: sent.append(body) or {"facts": []})
    graphmem.search("where does olive live", "owner", True, groups=None, as_of="2025-06-01")
    assert sent[-1]["as_of"] == "2025-06-01T23:59:59+00:00"
    graphmem.search("where does olive live", "owner", True, groups=None)
    assert "as_of" not in sent[-1]
    graphmem.search("where does olive live", "owner", True, groups=None, as_of="last spring")
    assert "as_of" not in sent[-1]


def test_a_runs_memory_search_passes_as_of_and_stays_under_the_read_rule(world, monkeypatch):
    from inkbox_claude.gate import hosttools
    store, people, facts = world
    sent = []
    real = graphmem._post
    monkeypatch.setattr(graphmem, "_post", lambda path, body, timeout: sent.append(body) or real(path, body, timeout))
    groups = graphmem.groups_for_grants(store, [], person_id=people["Olive"])
    text = hosttools.memory_search({"query": "chat", "as_of": "2026-01-31"}, groups)
    assert sent[-1]["as_of"].startswith("2026-01-31") and "olive's own chat" in text and "owner's chat" not in text


def test_fact_history_and_entity_read_the_services_routes_and_keep_to_this_graph(monkeypatch):
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    asked = []

    def fake_get(path, timeout):
        asked.append(path)
        if path.startswith("/entity-edge/"):
            return HISTORY
        return {"entity": {"uuid": "n1", "name": "Olive", "summary": "Olive moved to Lisbon.", "labels": ["Entity", "Person"],
                           "group_id": graphmem.SHARED_GROUP}}
    monkeypatch.setattr(graphmem, "_get", fake_get)
    got = graphmem.fact_history("e2")
    assert asked[-1] == "/entity-edge/e2/history" and [f["uuid"] for f in got] == ["e1", "e2"]
    assert graphmem.fact_history("e2/../../x")[0]["uuid"] == "e1" and asked[-1] == "/entity-edge/e2x/history"
    assert graphmem.entity("n1")["summary"] == "Olive moved to Lisbon." and asked[-1] == "/entity/n1?limit=1"
    monkeypatch.setattr(graphmem, "_get", lambda path, timeout: {"entity": {"uuid": "n1", "group_id": "elsewhere"}})
    assert graphmem.entity("n1") == {}


def test_the_console_shows_a_facts_history_and_an_entitys_summary(world, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from inkbox_claude.console import access, routes
    store, _, _ = world
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: True)
    monkeypatch.setattr(graphmem, "_get", lambda path, timeout: HISTORY if path.startswith("/entity-edge/") else
                        {"entity": {"uuid": "n1", "name": "Olive", "summary": "Olive moved to Lisbon.", "labels": ["Entity", "Person"],
                                    "group_id": graphmem.SHARED_GROUP}})

    async def go():
        app = web.Application()
        routes.register(app, SimpleNamespace(sessions=SimpleNamespace(store=store), cfg=SimpleNamespace()))
        async with TestClient(TestServer(app)) as c:
            h = await (await c.get("/console/api/memory/fact/history?id=e2")).json()
            assert [(x["fact"], x["current"], x["this"]) for x in h["history"]] == [
                ("Olive lives in Porto.", False, False), ("Olive lives in Lisbon.", True, True)]
            assert "msg-2" not in json.dumps(h)
            e = await (await c.get("/console/api/memory/entity?id=n1")).json()
            assert e["summary"] == "Olive moved to Lisbon." and e["labels"] == ["Person"]
            monkeypatch.setattr(graphmem, "_get", lambda path, timeout: 1 / 0)
            assert (await (await c.get("/console/api/memory/fact/history?id=e2")).json()) == {"history": [], "available": False}
    asyncio.run(go())
