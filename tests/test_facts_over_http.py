"""The console's fact views and the write-confirmation pass read memory items from the memory service over HTTP.

Facts the console reads from the graph store carry their episodes' names only. Their sources come from the memory
service (POST /entity-edges/by-uuid, one call for a page), and who reads each fact is the read rule's own answer
(graphmem.readable_by), worked out once for the page whatever the number of readers. The service not answering leaves
a fact as it shows without its sources: the owner's alone. The confirming pass finds a posted episode by its name
(POST /episodes/by-name) and its own time; absent, it confirms nothing and asks again next time. Neither starts a
process. The made-up world is tests/test_fact_origin.py's: three items share one name; every person, chat and word is
invented; nothing reaches a live service."""

from __future__ import annotations

import subprocess
import time
import urllib.error
from datetime import datetime, timezone

import pytest

from inkbox_claude.console import brainperm, memgraph
from inkbox_claude.gate import brainreaders, graphmem, memorigin
from tests.test_fact_origin import DAY, _move_the_old_row, world  # noqa: F401  (the shared made-up world)


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


@pytest.fixture
def http(world, monkeypatch):
    """The world's memory service with the two routes these reads use, each call counted."""
    w = world
    w.edges = []              # every POST /entity-edges/by-uuid, its ids
    w.names = []              # every POST /episodes/by-name, its names
    w.edges_mode = "ok"       # ok | 404 | slow | error
    w.names_mode = "ok"
    w.posted = {}             # name -> [(at, group)] the service holds besides the world's items
    inner = graphmem._post

    def post(path, payload, timeout):
        if path == "/entity-edges/by-uuid":
            assert len(payload["uuids"]) <= memorigin.FACTS_BY_UUID
            w.edges.append(sorted(payload["uuids"]))
            if w.edges_mode == "404":
                raise urllib.error.HTTPError("http://graph.test/entity-edges/by-uuid", 404, "Not Found", None, None)
            if w.edges_mode == "slow":
                time.sleep(0.5)
            if w.edges_mode == "error":
                raise OSError("the memory service did not answer")
            return {"facts": [w.fact(fid) for fid in payload["uuids"] if fid in w.facts]}
        if path == "/episodes/by-name":
            assert payload["group_id"] == graphmem.SHARED_GROUP and len(payload["names"]) <= memorigin.BY_NAME
            w.names.append(sorted(payload["names"]))
            if w.names_mode == "404":
                raise urllib.error.HTTPError("http://graph.test/episodes/by-name", 404, "Not Found", None, None)
            if w.names_mode == "error":
                raise OSError("the memory service did not answer")
            got = [{"uuid": f"held-{n}-{i}", "name": n, "group_id": g, "source_description": "", "valid_at": at,
                    "created_at": at, "content": ""}
                   for n in payload["names"] for i, (at, g) in enumerate(w.posted.get(n, []))]
            return {"episodes": got}
        if path == "/messages":
            w.messages = getattr(w, "messages", []) + [payload]
            return {"accepted": True}
        return inner(path, payload, timeout)

    monkeypatch.setattr(graphmem, "_post", post)
    monkeypatch.setattr(memorigin, "_no_facts_route_until", 0.0)
    brainreaders.clear_cache()
    yield w
    brainreaders.clear_cache()


def _entity_view(w, fids=("f-old", "f-new", "f-lost", "f-mixed")):
    """An entity's facts as memgraph.facts reads them from the graph store: names only, no sources."""
    name = f"msg-{w.n}"
    return {"id": "N1", "name": "Plans", "type": "topic", "withheld": 0, "facts": [
        {"id": fid, "rel": "REL", "fact": w.facts[fid][0], "out": True, "other": {"id": "", "name": ""},
         "valid": "", "invalid": "", "learned": "", "source": None, "_episodes": [name], "_group": graphmem.SHARED_GROUP}
        for fid in fids]}


def _readers(view):
    return {f["id"]: (f["access"]["mark"], tuple(sorted(f["readers"]["people"]))) for f in view["facts"]}


def _store_facts(w):
    """The same facts as the graph store's own reads give them to the rule (memgraph._as_gate): names only."""
    return [{"uuid": fid, "group_id": graphmem.SHARED_GROUP, "name": "REL", "fact": words, "episodes": [f"msg-{w.n}"],
             "valid_at": "", "invalid_at": "", "created_at": f"2026-01-0{i + 1}T00:00:00Z", "_s": "N1", "_t": "N2",
             "_seen": ""} for i, (fid, (words, _items)) in enumerate(w.facts.items())]


# ---- the "who reads" columns --------------------------------------------------------------------------------------------
def test_a_page_of_chat_message_facts_shows_the_readers_the_rule_gives_with_one_batch_read(http):
    w = http
    moved = _move_the_old_row(w)
    memorigin.clear_cache()
    view = brainperm.annotate_facts(w.store, _entity_view(w))
    got = _readers(view)
    ann, bob = w.ann_person["id"], w.bob_person["id"]
    # Each fact's readers are its own items' confirmed chats; the item no stored row keeps stays the owner's.
    assert got["f-new"] == ("chat", (ann,)) and got["f-old"] == ("chat", (bob,))
    assert got["f-lost"] == ("owner", ()) and got["f-mixed"][1] == (ann,)
    # One read of the page's sources, one read of its items, whatever the number of readers.
    assert w.edges == [["f-lost", "f-mixed", "f-new", "f-old"]]
    assert w.by_uuid == [["item-lost-0003", "item-new-0002", "item-old-0001"]]
    # The same answers the read rule gives each reader on the facts with their sources (the rule, unchanged).
    for person, phone, chat in ((ann, "+12015550111", "im-ann"), (bob, "+13475550122", "im-bob")):
        groups = graphmem.readable_groups(w.store, chat, is_approver=False, is_group=False, handles=[phone])
        want = {f["uuid"] for f in graphmem.readable_by([w.fact(fid) for fid in w.facts], groups)}
        assert want == {fid for fid, (_m, people) in got.items() if person in people}
    assert memorigin._origins["item-old-0001"].row == moved
    # Nothing a rule needs leaves the gateway.
    assert all(not k.startswith("_") for f in view["facts"] for k in f)


def test_without_the_sources_route_a_page_shows_owner_only_and_reads_nothing_else(http, monkeypatch):
    w = http
    _move_the_old_row(w)
    monkeypatch.setattr(memorigin, "SOURCES_TIMEOUT", 0.2)
    for mode in ("404", "slow", "error"):
        memorigin.clear_cache()
        monkeypatch.setattr(memorigin, "_no_facts_route_until", 0.0)
        w.edges_mode, w.edges[:], w.by_uuid[:] = mode, [], []
        view = brainperm.annotate_facts(w.store, _entity_view(w))
        assert set(_readers(view).values()) == {("owner", ())}, mode
        assert len(w.edges) == 1 and w.by_uuid == [], mode            # one try, then no other read
    # A route the service lacks is not asked again for a while; the page still shows owner only.
    w.edges_mode, w.edges[:] = "404", []
    brainperm.annotate_facts(w.store, _entity_view(w))
    brainperm.annotate_facts(w.store, _entity_view(w))
    assert len(w.edges) == 1 and w.by_uuid == []
    time.sleep(0.4)                                                    # the slow call ends; it changed nothing


def test_a_fact_with_no_chat_message_item_asks_for_no_sources(http):
    w = http
    view = _entity_view(w, ("f-new",))
    view["facts"][0]["_episodes"] = ["gmail-0123456789abcdef-m1"]
    brainperm.annotate_facts(w.store, view)
    assert w.edges == [] and w.by_uuid == []


def test_a_source_the_fact_does_not_name_is_never_added(http):
    w = http
    rows = [{"uuid": "f-new", "group_id": graphmem.SHARED_GROUP, "episodes": ["msg-424242"]}]
    got, how = memorigin.with_sources(rows)
    assert how == "answered" and got[0]["sources"] == [] and "sources" not in rows[0]


# ---- the reader views: the entity panel, the graph, a name search, the episode panel, View as with no search -----------
def test_the_reader_views_read_sources_once_per_page_and_cut_by_the_rule(http, monkeypatch):
    w = http
    _move_the_old_row(w)
    memorigin.clear_cache()
    ann = brainreaders.groups_of(w.store, "person", w.ann_person["id"])
    bob = brainreaders.groups_of(w.store, "person", w.bob_person["id"])
    facts = _store_facts(w)
    monkeypatch.setenv("MEMORY_GRAPH_URL", "http://graph.test")
    monkeypatch.setattr(memgraph, "edges_among", lambda ids: [dict(f) for f in facts])
    monkeypatch.setattr(memgraph, "node_edges", lambda nid, limit=400: [dict(f) for f in facts if nid in (f["_s"], f["_t"])])
    monkeypatch.setattr(memgraph, "newest_facts", lambda skip=0, limit=200: [dict(f) for f in facts][skip:skip + limit])
    monkeypatch.setattr(memgraph, "facts_by_ids", lambda fids: [dict(f) for f in facts if f["uuid"] in fids])
    nodes = [{"id": "N1", "name": "Plans"}, {"id": "N2", "name": "Depot"}]
    # The entity panel as Ann: her facts, then marked, from one read of the page's sources.
    side = brainperm.annotate_facts(w.store, brainperm.facts_as(ann, _entity_view(w)))
    assert [f["id"] for f in side["facts"]] == ["f-new", "f-mixed"] and len(w.edges) == 1
    # The graph and a name search, one read each.
    w.edges[:] = []
    assert brainperm.graph_as(bob, {"nodes": nodes, "links": []})["links"][0]["n"] == 1
    found = brainperm.graph_search_as(ann, {"results": [dict(n, facts=9) for n in nodes]})
    assert {r["id"]: r["facts"] for r in found["results"]} == {"N1": 2, "N2": 2} and len(w.edges) == 2
    # The episode panel: what was learned, as the reader may read it.
    from inkbox_claude.console import brain
    learned = [{"id": fid} for fid in w.facts]
    assert [f["id"] for f in brain._readable_learned(bob, learned)] == ["f-old"]
    # View as with no search: the newest facts Bob may read, each with its readers.
    w.edges[:] = []
    seen = brainperm.view_as(w.store, {"kind": "person", "id": w.bob_person["id"], "q": ""})
    assert [f["id"] for f in seen["facts"]] == ["f-old"] and w.bob_person["id"] in seen["facts"][0]["readers"]["people"]
    assert seen["facts"][0]["access"]["mark"] == "chat" and len(w.edges) == 1
    # The same views with the route failing: nothing for a reader, and no other read.
    memorigin.clear_cache()
    w.edges_mode, w.edges[:], w.by_uuid[:] = "error", [], []
    assert brainperm.facts_as(ann, _entity_view(w))["facts"] == []
    assert brainperm.graph_as(bob, {"nodes": nodes, "links": []})["nodes"] == []
    assert brainperm.view_as(w.store, {"kind": "person", "id": w.bob_person["id"], "q": ""})["facts"] == []
    assert w.by_uuid == []


# ---- the write-confirmation pass ------------------------------------------------------------------------------------------
@pytest.fixture
def confirming(http, monkeypatch):
    """The confirming pass as the gateway runs it: the memory service's own route (no test lookup), no thread."""
    monkeypatch.setattr(graphmem, "_under_tests", lambda: False)
    monkeypatch.setattr(graphmem, "_ensure_confirmer", lambda: None)
    monkeypatch.setattr(graphmem, "_learned_lookup", None)
    marks = []
    monkeypatch.setattr(graphmem, "_mark_handler", marks.append)
    http.marks = marks
    return http


def _payload(w, mid, at):
    return graphmem.episode("im-ann", "inbound", "We meet at the depot at nine.", "imessage", created_at=at,
                            message_id=mid)


def test_the_pass_confirms_through_the_route_and_only_against_the_items_own_time(confirming):
    w = confirming
    at = time.time() - 3600
    payload = _payload(w, 7, at)
    assert graphmem._lookup() is graphmem.by_name_lookup
    assert graphmem.write_now(payload, {"kind": "text", "id": 7})
    assert graphmem.is_pending("msg-7") and w.marks == []
    # The service holds another item with this name (said months ago): it is not this one.
    w.posted["msg-7"] = [(_iso(at - 90 * DAY), graphmem.SHARED_GROUP)]
    assert graphmem.confirm_pending(now=at + 30)["waiting"] == 1 and w.marks == []
    assert graphmem.learned("msg-7", payload["messages"][0]["timestamp"]) is False
    # Another graph's item with its time is not it either.
    w.posted["msg-7"].append((_iso(at), "another-graph"))
    assert graphmem.confirm_pending(now=at + 30)["waiting"] == 1 and w.marks == []
    # Its own: learned, marked, dropped.
    w.posted["msg-7"].append((_iso(at), graphmem.SHARED_GROUP))
    assert graphmem.confirm_pending(now=at + 30)["learned"] == 1
    assert w.marks == [{"kind": "text", "id": 7}] and not graphmem.is_pending("msg-7")
    assert all(names == ["msg-7"] for names in w.names) and len(w.names) == 4


def test_without_the_route_the_pass_confirms_nothing_and_asks_again_next_time(confirming):
    w = confirming
    at = time.time() - 3600
    payload = _payload(w, 8, at)
    assert graphmem.write_now(payload, {"kind": "text", "id": 8})
    w.posted["msg-8"] = [(_iso(at), graphmem.SHARED_GROUP)]
    for mode in ("404", "error"):
        w.names_mode = mode
        before = len(w.messages)
        out = graphmem.confirm_pending(now=time.time() + graphmem.CONFIRM_AFTER_S * 10)   # long overdue
        assert out["learned"] == 0 and out["retried"] == 0 and out["waiting"] == 1, mode
        assert len(w.messages) == before and w.marks == [] and w.by_uuid == [], mode   # nothing posted again
        assert graphmem.learned("msg-8", payload["messages"][0]["timestamp"]) is None
    calls = len(w.names)
    w.names_mode = "ok"
    assert graphmem.confirm_pending(now=at + 30)["learned"] == 1 and len(w.names) == calls + 1
    assert w.marks == [{"kind": "text", "id": 8}]


# ---- no process ---------------------------------------------------------------------------------------------------------------
def test_the_pass_the_writers_and_the_console_views_start_no_process(confirming, monkeypatch):
    w = confirming
    _move_the_old_row(w)
    memorigin.clear_cache()
    monkeypatch.setenv("MEMORY_GRAPH_CONTAINER", "graph-store-test")   # the graph store reachable only through one
    started = []

    def no_process(*a, **k):
        started.append(a[0] if a else k.get("args"))
        raise AssertionError("a process was started")
    monkeypatch.setattr(subprocess, "Popen", no_process)
    monkeypatch.setattr(subprocess, "run", no_process)
    # The writers' path and the confirming pass.
    at = time.time() - 3600
    from inkbox_claude.gate import savedtexts
    assert graphmem.write_now(_payload(w, 9, at), {"kind": "text", "id": 9})
    w.posted["msg-9"] = [(_iso(at), graphmem.SHARED_GROUP)]
    assert graphmem.confirm_pending(now=at + 30)["learned"] == 1
    row = w.store.save_text("Gate code note", "The side gate opens with the blue fob.")
    assert savedtexts.write_to_graph(w.store, row) and graphmem.is_pending(f"text-{row['id']}")
    assert graphmem.learned(f"text-{row['id']}", "2026-01-01T00:00:00+00:00") is False
    # The console's fact views.
    facts = _store_facts(w)
    monkeypatch.setattr(memgraph, "newest_facts", lambda skip=0, limit=200: [dict(f) for f in facts][skip:skip + limit])
    monkeypatch.setattr(memgraph, "available", lambda: True)
    view = brainperm.annotate_facts(w.store, _entity_view(w))
    assert _readers(view)["f-new"] == ("chat", (w.ann_person["id"],))
    seen = brainperm.view_as(w.store, {"kind": "person", "id": w.ann_person["id"], "q": ""})
    assert {f["id"] for f in seen["facts"]} == {"f-new", "f-mixed"}
    # Opening an episode by its name (a mail) and by its id, and listing what was learned from it: the episode and
    # its id come from the memory service. The facts learned from an episode are the graph store's MENTIONS links
    # (memgraph.episode_facts, stood in for here): the memory service has no route that lists them.
    from inkbox_claude.gate import episodes as E
    mail = "gmail-0123456789abcdef-m1"
    w.posted[mail] = [(_iso(at), graphmem.SHARED_GROUP)]
    asked = []
    monkeypatch.setattr(memgraph, "episode_facts", lambda uuid, limit=40: asked.append(uuid) or [])
    ep = E.get(w.store, mail)
    assert ep is not None and ep["id"] == f"g-held-{mail}-0"
    assert E.facts_of(ep) == [] and asked == [f"held-{mail}-0"]
    assert E.facts_of({"id": f"m-{w.n}", "graph": mail, "kind": "mail"}) == [] and asked[-1] == f"held-{mail}-0"
    assert E.get(w.store, "g-item-new-0002")["id"] == f"m-{w.n}"
    # The service not answering: the mail does not open, and nothing is read any other way.
    w.names_mode = "error"
    assert E.get(w.store, mail) is None and E.facts_of({"id": "m-1", "graph": mail, "kind": "mail"}) == []
    assert len(asked) == 2
    assert started == []
