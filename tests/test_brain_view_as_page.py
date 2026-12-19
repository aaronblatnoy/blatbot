"""The console's Memory page as one reader sees it (console/brain.py, console/brainperm.py, console/routes.py): the
episodes, the files, the graph and View as with no search, each cut by the gate's own read rules (episodes.allowed,
episodes.file_allowed through the episode a file came with, graphmem.readable_by through brainreaders.readable).
No reader named: exactly the owner's view as before. A look from the console is nobody's read. Every name, number,
chat and file here is invented; the graph is a fake answered in memory."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inkbox_claude.console import access, brain, brainperm, memgraph, routes
from inkbox_claude.gate import brainreaders, brainreads, episodes as E, graphmem
from tests.test_brain_episodes import owner_name, ref, world  # noqa: F401  (the shared made-up world)


def _as(kind, rid=""):
    return {"as_kind": kind, "as_id": rid}


def _ids(page):
    return [e["id"] for e in page["episodes"]]


def _chat_of(store, eid):
    return str(E.get(store, eid)["_chat"])


@pytest.fixture
def readers(world):
    """Ann reads her own chats, Bob his, the group chat its own conversation, a role with no memory grant nothing."""
    s = world.store
    s.set_role("empty", [])
    brainreaders.clear_cache()
    yield {"ann": ("person", world.ann["id"]), "bob": ("person", world.bob["id"]), "club": ("chat", E.chat_ref("tg:-77")),
           "nobody": ("role", "empty"), "owner": ("owner", "")}
    brainreaders.clear_cache()


# ---- episodes ---------------------------------------------------------------------------------------------------------
def test_episodes_as_a_reader_are_exactly_the_ones_the_gate_allows(world, readers):
    s = world.store
    owner_page = brain.episodes(s, {"limit": "60"})
    for name in ("ann", "bob", "club"):
        kind, rid = readers[name]
        groups = brainperm.reader_groups(s, _as(kind, rid))
        got = _ids(brain.episodes(s, dict(_as(kind, rid), limit="60")))
        want = [eid for eid in _ids(owner_page) if E.get(s, eid, groups=groups) is not None]
        assert got == want and got, name
    assert {_chat_of(s, e) for e in _ids(brain.episodes(s, dict(_as(*readers["ann"]), limit="60")))} == {"im-ann"}
    assert ref(world, "bob1") not in _ids(brain.episodes(s, dict(_as(*readers["ann"]), limit="60")))
    assert {_chat_of(s, e) for e in _ids(brain.episodes(s, dict(_as(*readers["club"]), limit="60")))} == {"tg:-77"}
    # By words and by person, the cut still holds.
    assert _ids(brain.episodes(s, dict(_as(*readers["ann"]), q="gate code"))) == []
    assert _ids(brain.episodes(s, dict(_as(*readers["bob"]), q="gate code"))) == [ref(world, "bob1")]


def test_a_reader_who_reads_nothing_sees_no_episode_and_an_unknown_reader_neither(world, readers):
    s = world.store
    assert brain.episodes(s, dict(_as(*readers["nobody"]), limit="60")) == {"episodes": [], "next": ""}
    assert brain.episodes(s, dict(_as("mystery", "x"), limit="60")) == {"episodes": [], "next": ""}
    assert brain.episodes(s, dict(_as("chat", "c-000000000000"), limit="60")) == {"episodes": [], "next": ""}
    assert brain.episodes(s, dict(_as("person", "p_nobody"), limit="60")) == {"episodes": [], "next": ""}


def test_no_reader_and_the_owner_are_the_owners_view_unchanged(world, readers):
    s = world.store
    before = {"episodes": [brain._row(e, E._index()) for e in E.find(s, limit=60)["episodes"]],
              "next": E.find(s, limit=60)["next"]}
    assert brain.episodes(s, {"limit": "60"}) == before
    assert brain.episodes(s, dict(_as(*readers["owner"]), limit="60")) == before
    assert brain.episodes(s, {"limit": "60", "as_kind": ""}) == before


def test_one_episode_opens_only_for_a_reader_who_may_read_it(world, readers):
    s = world.store
    ann = _as(*readers["ann"])
    assert brain.episode(s, ref(world, "bob1"), ann) is None
    assert brain.episode(s, ref(world, "own"), ann) is None
    one = brain.episode(s, ref(world, "ann2"), ann)
    assert one["episode"]["files"][0]["name"] == "room.jpg"
    assert all(_chat_of(s, e["id"]) == "im-ann" for e in one["before"] + one["after"])
    assert brain.episode(s, ref(world, "ann2"), _as(*readers["nobody"])) is None
    # The owner's view of it is what it was.
    assert brain.episode(s, ref(world, "bob1"), {}) == brain.episode(s, ref(world, "bob1"))
    assert brain.episode(s, ref(world, "bob1"), _as(*readers["owner"])) is not None


# ---- files -----------------------------------------------------------------------------------------------------------
def _names(page):
    return [f["name"] for f in page["files"]]


def test_files_as_a_reader_are_those_of_episodes_that_reader_may_read(world, readers):
    s = world.store
    assert _names(brain.files(s, _as(*readers["ann"]))) == ["room.jpg"]
    assert _names(brain.files(s, _as(*readers["club"]))) == ["page.html"]
    assert _names(brain.files(s, _as(*readers["bob"]))) == ["patient claims.pdf"]
    assert brain.files(s, _as(*readers["bob"]))["files"][0]["withheld"] is True
    assert _names(brain.files(s, _as(*readers["nobody"]))) == []
    assert _names(brain.files(s, _as("mystery", "x"))) == []
    # Every file a reader is shown is one of the files of an episode that reader may open.
    for name in ("ann", "bob", "club"):
        kind, rid = readers[name]
        groups = brainperm.reader_groups(s, _as(kind, rid))
        for f in brain.files(s, _as(kind, rid))["files"]:
            ep = E.get(s, f["episode"], groups=groups)
            assert ep is not None and f["name"] in {x["name"] for x in E.files_of(ep)}, (name, f["name"])
    # An episode's files, asked for by a reader who may not read it: none.
    assert _names(brain.files(s, dict(_as(*readers["bob"]), episode=ref(world, "ann2")))) == []
    assert _names(brain.files(s, dict(_as(*readers["ann"]), episode=ref(world, "ann2")))) == ["room.jpg"]


def test_files_with_no_reader_and_as_the_owner_are_unchanged(world, readers):
    s = world.store
    before = {"files": [E.public_file(f) for f in E.find_files(s)["files"]], "next": ""}
    assert brain.files(s, {}) == before
    assert brain.files(s, _as(*readers["owner"])) == before
    assert set(_names(before)) == {"room.jpg", "page.html", "patient claims.pdf"}


def test_a_file_check_that_fails_gives_nothing(world, readers, monkeypatch):
    s = world.store
    monkeypatch.setattr(E, "episode_of_file", lambda *a: (_ for _ in ()).throw(RuntimeError("db down")))
    assert _names(brain.files(s, _as(*readers["ann"]))) == []


# ---- the graph -------------------------------------------------------------------------------------------------------
@pytest.fixture
def graph(world, monkeypatch):
    """Four entities and four facts, each learned from one stored message: Ann's, Bob's, the group's and the owner's."""
    s, ids = world.store, world.ids
    g = graphmem.SHARED_GROUP
    nodes = [{"id": n, "name": name, "facts": 9, "seen": "", "type": "topic"}
             for n, name in (("N1", "Venue"), ("N2", "Garden room"), ("N3", "Hall"), ("N4", "Gate"))]
    facts = [{"uuid": fid, "group_id": g, "name": "REL", "fact": words, "episodes": [f"msg-{ids[key]}"],
              "valid_at": "", "invalid_at": "", "created_at": f"2026-01-0{i + 1}T00:00:00Z", "_s": a, "_t": b, "_seen": ""}
             for i, (fid, words, key, a, b) in enumerate((
                 ("fa", "the garden room holds forty", "ann1", "N1", "N2"),
                 ("fb", "the gate code is private", "bob1", "N4", "N1"),
                 ("fg", "the club votes for the hall", "grp", "N1", "N3"),
                 ("fo", "the owner asked about the venue", "own", "N3", "N2")))]
    by_id = {f["uuid"]: f for f in facts}
    monkeypatch.setenv("MEMORY_GRAPH_URL", "http://graph.test")
    monkeypatch.setattr(memgraph, "group", lambda: g)
    monkeypatch.setattr(memgraph, "overview", lambda limit=250: {"nodes": [dict(n) for n in nodes], "links": [
        {"s": f["_s"], "t": f["_t"], "n": 1, "live": 1, "rel": ["REL"], "seen": ""} for f in facts],
        "total": {"nodes": 4, "facts": 4}})
    monkeypatch.setattr(memgraph, "neighbours", lambda c, limit=40: {"nodes": [dict(n) for n in nodes], "links": [], "center": c})
    monkeypatch.setattr(memgraph, "edges_among", lambda ids_: [dict(f) for f in facts if f["_s"] in ids_ and f["_t"] in ids_])
    monkeypatch.setattr(memgraph, "node_edges", lambda nid, limit=400: [dict(f) for f in facts if nid in (f["_s"], f["_t"])])
    monkeypatch.setattr(memgraph, "search", lambda q, limit=8: {"results": [
        {"id": n["id"], "name": n["name"], "facts": 9, "type": "topic"} for n in nodes]})
    monkeypatch.setattr(memgraph, "newest_facts", lambda skip=0, limit=200: [dict(f) for f in reversed(facts)][skip:skip + limit])
    monkeypatch.setattr(memgraph, "facts_by_ids", lambda fids: [dict(by_id[i]) for i in fids if i in by_id])

    def entity_facts(node_id, limit=150):
        mine = [f for f in facts if node_id in (f["_s"], f["_t"])]
        return {"id": node_id, "name": node_id, "type": "topic", "withheld": 1, "facts": [
            {"id": f["uuid"], "rel": "REL", "fact": f["fact"], "out": f["_s"] == node_id, "other": {"id": "", "name": ""},
             "valid": "", "invalid": "", "learned": f["created_at"], "source": None, "_episodes": f["episodes"], "_group": g}
            for f in mine]}
    monkeypatch.setattr(memgraph, "facts", entity_facts)
    return SimpleNamespace(nodes=nodes, facts=facts)


def _client(world, monkeypatch):
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: True)
    app = web.Application()
    routes.register(app, SimpleNamespace(sessions=SimpleNamespace(store=world.store), cfg=SimpleNamespace()))
    return TestClient(TestServer(app))


def _q(kind, rid):
    return f"as_kind={kind}&as_id={rid}"


def test_the_graph_as_a_reader_holds_only_what_that_reader_may_read(world, readers, graph, monkeypatch):
    async def go():
        async with _client(world, monkeypatch) as c:
            full = await (await c.get("/console/api/memory/graph")).json()
            assert full == memgraph.overview()                     # no reader: the overview as it was
            assert await (await c.get("/console/api/memory/graph?as_kind=owner&as_id=")).json() == full
            ann = await (await c.get(f"/console/api/memory/graph?{_q(*readers['ann'])}")).json()
            assert {n["id"] for n in ann["nodes"]} == {"N1", "N2"} and [n["facts"] for n in ann["nodes"]] == [1, 1]
            assert [(l["s"], l["t"]) for l in ann["links"]] == [("N1", "N2")] and ann["total"]["facts"] == 1
            bob = await (await c.get(f"/console/api/memory/graph?{_q(*readers['bob'])}")).json()
            assert {n["id"] for n in bob["nodes"]} == {"N4", "N1"}
            club = await (await c.get(f"/console/api/memory/graph?{_q(*readers['club'])}")).json()
            assert [(l["s"], l["t"]) for l in club["links"]] == [("N1", "N3")]
            for who in ("nobody",):
                none = await (await c.get(f"/console/api/memory/graph?{_q(*readers[who])}")).json()
                assert none["nodes"] == [] and none["links"] == []
            near = await (await c.get(f"/console/api/memory/graph?center=N1&{_q(*readers['ann'])}")).json()
            assert near["center"] == "N1" and {n["id"] for n in near["nodes"]} == {"N1", "N2"}
            found = await (await c.get(f"/console/api/memory/graph/search?q=ga&{_q(*readers['ann'])}")).json()
            assert {r["id"]: r["facts"] for r in found["results"]} == {"N1": 1, "N2": 1}
            assert len((await (await c.get("/console/api/memory/graph/search?q=ga")).json())["results"]) == 4
            side = await (await c.get(f"/console/api/memory/graph/facts?id=N1&{_q(*readers['ann'])}")).json()
            assert [f["id"] for f in side["facts"]] == ["fa"] and side["withheld"] == 0
            assert all(not k.startswith("_") for f in side["facts"] for k in f)
            whole = await (await c.get("/console/api/memory/graph/facts?id=N1")).json()
            assert [f["id"] for f in whole["facts"]] == ["fa", "fb", "fg"] and whole["withheld"] == 1
            # Every fact in a reader's graph is one graphmem.readable_by keeps for that reader.
            groups = brainperm.reader_groups(world.store, _as(*readers["bob"]))
            assert {f["uuid"] for f in graphmem.readable_by(graph.facts, groups)} == {"fb"}
    asyncio.run(go())


def test_view_as_with_no_search_lists_what_the_reader_may_read_newest_first(world, readers, graph, monkeypatch):
    async def go():
        async with _client(world, monkeypatch) as c:
            async def look(kind, rid):
                return await (await c.get(f"/console/api/memory/viewas?kind={kind}&id={rid}&q=")).json()
            ann = await look(*readers["ann"])
            assert [f["id"] for f in ann["facts"]] == ["fa"] and ann["reads"] == "some"
            assert ann["facts"][0]["access"]["mark"] == "chat" and world.ann["id"] in ann["facts"][0]["readers"]["people"]
            club = await look(*readers["club"])
            assert [f["id"] for f in club["facts"]] == ["fg"]
            owner = await look(*readers["owner"])
            assert [f["id"] for f in owner["facts"]] == ["fo", "fg", "fb", "fa"] and owner["reads"] == "everything"
            assert (await look(*readers["nobody"])) == {"facts": [], "reads": "nothing"}
            assert (await look("mystery", "x")) == {"facts": [], "reads": "nothing"}
            raw = json.dumps(ann) + json.dumps(club)
            for key in ("im-ann", "tg:-77", "msg-"):
                assert key not in raw, key
    asyncio.run(go())


def test_the_episode_panel_shows_only_what_the_reader_may_read_of_what_was_learned(world, readers, graph, monkeypatch):
    learned = [{"id": "fa", "rel": "REL", "fact": "x", "valid": "", "invalid": "", "nodes": []},
               {"id": "fb", "rel": "REL", "fact": "y", "valid": "", "invalid": "", "nodes": []}]
    monkeypatch.setattr(E, "facts_of", lambda ep, limit=40: [dict(f) for f in learned])
    # The learned facts are cut by the rule as the memory service keeps them (POST /entity-edges/by-uuid,
    # tests/fake_memory_service.py), no longer as the graph store's memgraph.facts_by_ids gave them.
    from tests.fake_memory_service import serve
    serve(monkeypatch, {}, {f["uuid"]: {k: v for k, v in f.items() if not k.startswith("_")} for f in graph.facts})
    s = world.store
    assert [f["id"] for f in brain.episode(s, ref(world, "ann1"), _as(*readers["ann"]))["episode"]["facts"]] == ["fa"]
    assert [f["id"] for f in brain.episode(s, ref(world, "ann1"))["episode"]["facts"]] == ["fa", "fb"]
    monkeypatch.setattr(graphmem, "_post", lambda *a: 1 / 0)          # the service failing: none of them
    assert brain.episode(s, ref(world, "ann1"), _as(*readers["ann"]))["episode"]["facts"] == []


def test_a_failing_rule_gives_a_reader_an_empty_graph(world, readers, graph, monkeypatch):
    graphmem.set_chat_lookup(lambda ids: 1 / 0)
    graphmem._chat_cache.clear()
    groups = brainperm.reader_groups(world.store, _as(*readers["ann"]))
    view = brainperm.graph_as(groups, memgraph.overview())
    assert view["nodes"] == [] and view["links"] == []
    assert brainreaders.readable(groups, graph.facts) == []
    assert brainreaders.readable(None, graph.facts) == graph.facts


# ---- a look from the console is nobody's read --------------------------------------------------------------------------
def test_nothing_the_reader_view_shows_is_recorded_as_read(world, readers, graph, monkeypatch, tmp_path):
    monkeypatch.setenv("BRAIN_READS_DB", str(tmp_path / "reads.db"))
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.delenv("MEMORY_BACKEND", raising=False)
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: {"facts": [
        {k: v for k, v in f.items() if not k.startswith("_")} for f in graph.facts]})
    ids = [f["uuid"] for f in graph.facts]

    async def go():
        async with _client(world, monkeypatch) as c:
            for kind, rid in readers.values():
                for q in ("", "venue"):
                    assert (await c.get(f"/console/api/memory/viewas?kind={kind}&id={rid}&q={q}")).status == 200
                for path in ("graph", "graph/search?q=ga&", "graph/facts?id=N1&", "episodes?meaning=1&q=venue&",
                             "episodes?", "files?"):
                    sep = "" if path.endswith(("&", "?")) else "?"
                    assert (await c.get(f"/console/api/memory/{path}{sep}{_q(kind, rid)}")).status == 200
    asyncio.run(go())
    assert brainreads.shown(ids) == {}
    # The audit itself is on: a live recall for a chat is recorded.
    graphmem.search("venue", "im-ann", False, max_facts=10, groups=[graphmem.group_for("im-ann")])
    assert brainreads.shown(ids) == {"fa": 1}
