"""A fact's source is known by the item's own identity, never by a row number (gate/memorigin.py).

The store's row numbers began again from 1 when it moved to a new database, so an old memory item can share its name
(msg-<n>) with a newer, unrelated row. Here three items share one name: an old one from Bob's chat (its row now lives
under another number), a new one from Ann's chat (the row that has the number today), and an old one no stored row
holds any more. Every person, chat, message and number is invented; nothing reaches a live service."""

from __future__ import annotations

import subprocess
import time
import urllib.error
from datetime import datetime, timezone

import pytest

from inkbox_claude.gate import brainaccess, episodes as E, graphmem, hosttools, memorigin, mempointer, taskresult
from tests.test_graphmem import _people_store

MORE = " The rest of the plan follows: who brings what, where we meet, and when the doors open." * 4
DAY = 86400
ANN, BOB = "+12015550111", "+13475550122"


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _date(store, mid, ts):
    with store._lock:
        store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (ts, mid))
        store._db.commit()


def _descr(chat):
    return f"Helper conversation, chat {chat}, over imessage; " + brainaccess.label_text(f"chat:{chat}")


class World:
    pass


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setattr(brainaccess, "_team_chats_lookup", lambda team: set())
    brainaccess.clear_cache()
    w = World()
    w.store, w.ann_person, w.bob_person = _people_store(tmp_path)
    memorigin.set_resolver(None)        # the rule itself, never a stand-in
    memorigin.set_fetch(None)
    memorigin.set_store(w.store)
    memorigin.clear_cache()
    w.today = "Today: the van is parked on the north side of the depot." + MORE
    w.n = w.store.add_message("im-ann", "inbound", w.today, "imessage")
    w.now = w.store.message_row(w.n)["created_at"]
    w.old = w.now - 90 * DAY
    w.old_words = "Months ago: the boat leaves from the east pier at seven." + MORE
    name = f"msg-{w.n}"
    pointer = mempointer.render(graphmem.message_pointer(w.n, created_at=w.now, who="Ann", chat_id="im-ann",
                                                         text=w.today, row_text=w.today))
    w.items = {
        "item-old-0001": {"id": "item-old-0001", "name": name, "content": "Bob: " + w.old_words, "descr": _descr("im-bob"),
                   "at": _iso(w.old)},
        "item-new-0002": {"id": "item-new-0002", "name": name, "content": pointer, "descr": _descr("im-ann"), "at": _iso(w.now)},
        "item-lost-0003": {"id": "item-lost-0003", "name": name, "content": "Bob: a message no stored row keeps any more." + MORE,
                    "descr": _descr("im-bob"), "at": _iso(w.old + 3600)},
    }
    w.facts = {
        "f-old": ("The boat leaves from the east pier at seven.", ["item-old-0001"]),
        "f-new": ("The van is parked on the north side of the depot.", ["item-new-0002"]),
        "f-lost": ("Bob keeps the spare keys in the blue tin.", ["item-lost-0003"]),
        "f-mixed": ("Ann and Bob share the green car.", ["item-new-0002", "item-lost-0003"]),
    }
    w.by_uuid = []            # every POST /episodes/by-uuid, its ids
    w.slow = 0.0
    w.fail = False
    w.old_service = False     # sources without item ids, and no episodes route
    w.route404 = False        # item ids in sources, but no episodes route
    gid = graphmem.SHARED_GROUP

    def source(iid):
        it = w.items[iid]
        if w.old_service:
            return {"episode": it["name"], "pointer": ""}
        return {"episode": it["name"], "pointer": "", "uuid": iid, "source_description": it["descr"],
                "valid_at": it["at"], "created_at": it["at"], "group_id": gid}

    def fact(fid):
        words, items = w.facts[fid]
        return {"uuid": fid, "fact": words, "group_id": gid, "episodes": [name], "sources": [source(i) for i in items]}

    def post(path, payload, timeout):
        if path == "/search":
            return {"facts": [fact(fid) for fid in w.facts]}
        assert path == "/episodes/by-uuid" and len(payload["uuids"]) <= memorigin.BY_UUID
        w.by_uuid.append(sorted(payload["uuids"]))
        if w.slow:
            time.sleep(w.slow)
        if w.fail:
            raise OSError("the memory service did not answer")
        if w.old_service or w.route404:
            raise urllib.error.HTTPError("http://graph.test/episodes/by-uuid", 404, "Not Found", None, None)
        return {"episodes": [{"uuid": i, "name": w.items[i]["name"], "group_id": gid,
                              "source_description": w.items[i]["descr"], "valid_at": w.items[i]["at"],
                              "created_at": w.items[i]["at"], "content": w.items[i]["content"]}
                             for i in payload["uuids"] if i in w.items]}

    def get(path, timeout):
        fid = path.rsplit("/", 1)[1]
        return fact(fid) if path.startswith("/entity-edge/") and fid in w.facts else {}

    w.fact = fact
    monkeypatch.setattr(graphmem, "_post", post)
    monkeypatch.setattr(graphmem, "_get", get)
    graphmem.set_retired_lookup(None)
    yield w
    memorigin.set_fetch(None)
    memorigin.clear_cache()


def _move_the_old_row(w):
    """The old message, carried into the new database under another number; it keeps its own time."""
    moved = w.store.add_message("im-bob", "inbound", w.old_words, "imessage")
    _date(w.store, moved, w.old)
    return moved


def _reader(w, chat, phone):
    return graphmem.readable_groups(w.store, chat, is_approver=False, is_group=False, handles=[phone])


def _read(w, groups, timeout=graphmem.RECALL_TIMEOUT):
    if groups is None:
        return {f["uuid"] for f in graphmem.search("plans", "owner", True, max_facts=20, timeout=timeout)}
    return {f["uuid"] for f in graphmem.search("plans", "x", False, max_facts=20, timeout=timeout, groups=groups)}


# ---- two items, one name, two chats ------------------------------------------------------------------------------------
def test_a_name_shared_by_an_old_and_a_new_item_is_told_apart_by_each_items_own_identity(world):
    w = world
    ann, bob = _reader(w, "im-ann", ANN), _reader(w, "im-bob", BOB)
    # The row with the number today is Ann's: her reading gets the new chat's fact and never the old chat's.
    assert _read(w, ann) == {"f-new", "f-mixed"}
    # Bob's old item is not confirmed yet (no stored row holds its words): his chat's fact is not his yet.
    assert _read(w, bob) == set()
    # Once a stored row of his chat confirms it by its words and its time, it is.
    moved = _move_the_old_row(w)
    memorigin.clear_cache()
    assert _read(w, bob) == {"f-old"}
    assert _read(w, ann) == {"f-new", "f-mixed"}
    assert memorigin._origins["item-old-0001"].chat == "im-bob" and memorigin._origins["item-old-0001"].row == moved
    assert memorigin._origins["item-new-0002"].chat == "im-ann" and memorigin._origins["item-new-0002"].row == w.n
    assert memorigin._origins["item-old-0001"].how == "words" and memorigin._origins["item-new-0002"].how == "pointer"


def test_an_item_whose_own_record_names_another_chat_than_its_row_is_not_confirmed(world):
    w = world
    _move_the_old_row(w)
    w.items["item-old-0001"]["descr"] = _descr("im-ann")
    assert _read(w, _reader(w, "im-ann", ANN)) == {"f-new", "f-mixed"}
    assert _read(w, _reader(w, "im-bob", BOB)) == set()


# ---- fail closed: an unconfirmed item's fact is the owner's alone ----------------------------------------------------------
def test_an_unconfirmed_items_fact_reaches_only_the_owner_in_his_own_chat(world):
    w = world
    _move_the_old_row(w)
    memorigin.clear_cache()
    assert "f-lost" in _read(w, None)                                     # the owner, in his own chat
    bob = _reader(w, "im-bob", BOB)
    assert "f-lost" not in _read(w, bob)                                  # the chat its record names
    group = graphmem.readable_groups(w.store, "tg:-77", is_approver=True, is_group=True, handles=[])
    assert "f-lost" not in _read(w, group)                                # a group chat the owner is in
    w.store.set_role("friend", ["memory:all", "memory:groups", "memory:chat:im-bob"])
    wide = _reader(w, "im-ann", ANN)
    assert graphmem.ALL_CHATS in wide
    got = _read(w, wide)
    assert "f-lost" not in got and "f-old" in got                         # a broad grant opens every confirmed chat
    assert graphmem.fact_label(w.fact("f-lost"))["mark"] == "owner"
    assert graphmem.fact_label(w.fact("f-old")) == {"mark": "chat", "teams": [], "chats": ["im-bob"]}
    assert graphmem.fact_label({"uuid": "f-old", "episodes": [f"msg-{w.n}"]})["mark"] == "owner"   # no item ids


def test_a_fact_with_one_confirmed_readable_source_and_one_unconfirmed_is_shown(world):
    w = world
    ann = _reader(w, "im-ann", ANN)
    got = graphmem.search("plans", "im-ann", False, max_facts=20, groups=ann)
    mixed = next(f for f in got if f["uuid"] == "f-mixed")
    # The fact is hers, with the confirmed item's source only.
    assert [x["item"] for x in mixed["sources"]] == ["g-item-new-0002"]       # the unconfirmed item's source is not
    assert all("source_description" not in x for x in mixed["sources"])
    new = next(f for f in got if f["uuid"] == "f-new")
    assert new["sources"][0]["item"] == "g-item-new-0002"
    assert "memory_episodes episode=g-item-new-0002" in graphmem.render([new], sources=True)


def test_an_unconfirmed_item_naming_a_teams_chat_keeps_a_blended_fact_from_outsiders(world, monkeypatch):
    w = world
    monkeypatch.setattr(brainaccess, "TEAMS", ("crew",))
    monkeypatch.setattr(brainaccess, "_team_chats_lookup", lambda team: {"im-bob"} if team == "crew" else set())
    brainaccess.clear_cache()
    assert "f-mixed" not in _read(w, _reader(w, "im-ann", ANN))


# ---- the memory service slow or failing: unconfirmed, never open -----------------------------------------------------------------
def test_a_slow_or_failing_service_or_store_leaves_the_items_unconfirmed(world):
    w = world
    ann = _reader(w, "im-ann", ANN)
    w.slow = 0.6
    assert _read(w, ann, timeout=0.2) == set()
    assert _read(w, None, timeout=0.2) == set(w.facts)                    # the owner's recall does not wait on it
    time.sleep(0.7)                                                       # the slow read ends (it fills the cache)
    w.slow, w.fail = 0.0, True
    memorigin.clear_cache()
    assert _read(w, ann) == set()
    assert graphmem.readable_by([{"uuid": "f-new", "group_id": graphmem.SHARED_GROUP, "episodes": [f"msg-{w.n}"],
                                  "fact": "x"}], ann) == []
    w.fail = False
    memorigin.set_store(None)                                             # the store cannot be asked
    memorigin.clear_cache()
    assert _read(w, ann) == set()
    memorigin.set_store(w.store)
    memorigin.clear_cache()
    assert _read(w, ann) == {"f-new", "f-mixed"}


def test_no_path_that_answers_starts_a_process(world, monkeypatch):
    """Recall, the read rule, the console's mark, the item handles and opening an item reach the memory service over
    HTTP only: with the graph store reachable only through a container command, none of them starts one."""
    w = world
    moved = _move_the_old_row(w)
    monkeypatch.setenv("MEMORY_GRAPH_CONTAINER", "graph-store-test")
    started = []

    class NoProcess:
        def __init__(self, *a, **k):
            started.append(a[0] if a else k.get("args"))
            raise AssertionError("a process was started")
    monkeypatch.setattr(subprocess, "Popen", NoProcess)
    import asyncio
    ann = _reader(w, "im-ann", ANN)
    facts = asyncio.run(graphmem.recall_facts("plans", "im-ann", False, ann))
    assert {f["uuid"] for f in facts} == {"f-new", "f-mixed"}
    owner = asyncio.run(graphmem.recall_facts("plans", "owner", True))
    assert graphmem.readable_by(owner, _reader(w, "im-bob", BOB)) and graphmem.fact_label(owner[0])["mark"]
    handled = graphmem.with_item_handles(owner)
    assert any(x.get("item") == "g-item-old-0001" for f in handled for x in f["sources"])
    assert "memory_episodes episode=g-item-new-0002" in hosttools.memory_search({"query": "plans"}, None)
    assert E.get(w.store, "g-item-old-0001")["id"] == f"m-{moved}" and E.get(w.store, "g-item-lost-0003")["kind"] == "item"
    assert E.get(w.store, f"msg-{w.n}") is None
    assert [e["id"] for e in E.of_fact(w.store, "f-old")] == [f"m-{moved}"]
    assert E.by_meaning(w.store, "plans", groups=ann)
    assert "east pier" in hosttools.memory_episodes({"episode": "g-item-old-0001"}, None, w.store)
    assert "east pier" in hosttools.memory_episodes({"fact": "f-old"}, None, w.store)
    assert started == []
    # The service not answering: an item is not read any other way.
    w.fail = True
    memorigin.clear_cache()
    assert E.get(w.store, "g-item-old-0001") is None and started == []


# ---- the cost: one service read, one store read, origins kept by the item's own id ------------------------------------------
def test_origins_are_kept_by_the_items_own_id_and_read_in_one_call(world, monkeypatch):
    w = world
    _move_the_old_row(w)
    reads = []
    real = memorigin._candidate_rows
    monkeypatch.setattr(memorigin, "_candidate_rows", lambda *a: reads.append(1) or real(*a))
    ann = _reader(w, "im-ann", ANN)
    _read(w, ann)
    # Four facts, three items: one POST /episodes/by-uuid for all of them, one store read.
    assert w.by_uuid == [["item-lost-0003", "item-new-0002", "item-old-0001"]] and len(reads) == 1
    # Three items with one name, each kept under its own id.
    assert set(memorigin._origins) == {"item-old-0001", "item-new-0002"} and set(memorigin._misses) == {"item-lost-0003"}
    assert {o.name for o in memorigin._origins.values()} == {f"msg-{w.n}"}
    # Known items are not fetched again, and the store is not read again.
    _read(w, ann)
    _read(w, _reader(w, "im-bob", BOB))
    assert len(w.by_uuid) == 1 and len(reads) == 1
    # A miss is kept for MISS_S, then asked again on its own.
    monkeypatch.setattr(memorigin, "MISS_S", 0.0)
    _read(w, ann)
    assert w.by_uuid[1:] == [["item-lost-0003"]]


def test_the_new_fields_are_what_the_item_is_known_by(world):
    w = world
    _move_the_old_row(w)
    # The service holds the item under another name than the fact's source gave: not confirmed.
    w.items["item-old-0001"] = dict(w.items["item-old-0001"])
    real = w.items["item-old-0001"]["name"]
    got = memorigin.of_facts([{"uuid": "f-x", "episodes": [real], "sources": [
        {"episode": real, "uuid": "item-old-0001", "source_description": _descr("im-bob"),
         "valid_at": w.items["item-old-0001"]["at"], "group_id": "another-graph"}]}])[0]
    assert [o.how for o in got] == ["no item id came with it"] and w.by_uuid == []      # another graph's item: none
    got = memorigin.of_facts([{"uuid": "f-y", "episodes": [real], "sources": [
        {"episode": real, "uuid": "item-old-0001", "source_description": _descr("im-bob"),
         "valid_at": w.items["item-old-0001"]["at"], "group_id": graphmem.SHARED_GROUP}]}])[0]
    assert got[0].chat == "im-bob" and got[0].id == "item-old-0001" and w.by_uuid == [["item-old-0001"]]


def test_an_older_service_leaves_every_item_unconfirmed(world):
    w = world
    _move_the_old_row(w)
    ann, bob = _reader(w, "im-ann", ANN), _reader(w, "im-bob", BOB)
    # Sources without item ids: nothing to ask for, every item unconfirmed, owner only.
    w.old_service = True
    assert _read(w, ann) == set() and _read(w, bob) == set()
    assert _read(w, None) == set(w.facts)
    assert w.by_uuid == []
    # Item ids in its sources, but no episodes route (404): unconfirmed, and the route is not asked again for a while.
    w.old_service, w.route404 = False, True
    assert _read(w, ann) == set() and _read(w, bob) == set() and len(w.by_uuid) == 1
    assert _read(w, ann) == set() and len(w.by_uuid) == 1
    assert _read(w, None) == set(w.facts)
    # A service that has the route again (after ROUTE_S): confirmed as before.
    w.route404 = False
    memorigin.set_fetch(None)
    assert _read(w, ann) == {"f-new", "f-mixed"} and _read(w, bob) == {"f-old"}


# ---- opening an item: by its identity, never the row that has its number --------------------------------------------------
def test_opening_an_item_goes_by_its_identity_never_by_its_number(world):
    w = world
    moved = _move_the_old_row(w)
    ann, bob = _reader(w, "im-ann", ANN), _reader(w, "im-bob", BOB)
    # The old item opens as the row it is confirmed to, under that row's own number.
    old = E.get(w.store, "g-item-old-0001")
    assert old["id"] == f"m-{moved}" and "east pier" in old["text"] and "van" not in old["text"]
    assert E.get(w.store, "g-item-old-0001", groups=bob)["id"] == f"m-{moved}"
    assert E.get(w.store, "g-item-old-0001", groups=ann) is None
    # The unconfirmed item: what the graph holds for it, to the owner only; never the row with its number.
    lost = E.get(w.store, "g-item-lost-0003")
    assert lost["kind"] == "item" and "no stored row keeps" in lost["text"] and w.today[:20] not in lost["text"]
    assert "could not be confirmed" in E.source_line(lost)
    assert E.get(w.store, "g-item-lost-0003", groups=ann) is None and E.get(w.store, "g-item-lost-0003", groups=bob) is None
    # The name alone stands for three items: it opens none of them, and never row n.
    assert E.get(w.store, f"msg-{w.n}") is None and E.get(w.store, f"msg-{w.n}", groups=ann) is None
    # A fact's episodes, through its own items.
    assert [e["id"] for e in E.of_fact(w.store, "f-old")] == [f"m-{moved}"]
    assert [e["kind"] for e in E.of_fact(w.store, "f-lost")] == ["item"]
    assert E.of_fact(w.store, "f-lost", groups=ann) == [] and E.of_fact(w.store, "f-old", groups=ann) == []
    assert [e["id"] for e in E.of_fact(w.store, "f-new", groups=ann)] == [f"m-{w.n}"]
    # The run's tool and the console's item view say the same.
    assert "No episode" in hosttools.memory_episodes({"episode": "g-item-lost-0003"}, ann, w.store)
    mine = hosttools.memory_episodes({"episode": "g-item-lost-0003"}, None, w.store)
    assert "no stored row keeps" in mine and w.today[:20] not in mine
    assert "van" not in hosttools.memory_episodes({"fact": "f-lost"}, None, w.store)
    from inkbox_claude.console import brain
    view = brain.episode(w.store, "g-item-lost-0003")["episode"]
    assert view["kind"] == "item" and "could not be confirmed" in view["source"] and view["access"]["mark"] == "owner"
    assert brain.episode(w.store, "g-item-lost-0003", {"as_kind": "person", "as_id": w.bob_person["id"]}) is None
    assert brain.episode(w.store, "g-item-old-0001", {"as_kind": "person", "as_id": w.bob_person["id"]})["episode"]["id"] == f"m-{moved}"


def test_a_finished_tasks_item_is_confirmed_by_the_row_it_is_named_after(world):
    w = world
    tid = w.store.create_task("Find a venue for the team dinner", [])["id"]
    req = w.store.create_request(chat_id="im-ann", sender="imessage:" + ANN, sender_name="Ann", mode="imessage",
                                 subject="", original_message="find a venue", summary="Find a venue for the team dinner",
                                 scopes=[], prompt="p", state="running", task_id=tid)
    result = "The garden room at the hall is free on Friday." + MORE
    w.store.set_state(req.id, "done", status={"ok": True, "summary": result}, raw_output=result)
    req = w.store.get_request(req.id)
    mid = w.store.add_result_note("im-ann", f"Task #{req.id} done: {req.summary}\nResult:\n{result}")
    pointer = mempointer.render(taskresult.pointer_of(req, result))
    rows = [{"id": "t-1", "name": f"msg-{mid}", "content": pointer, "descr": _descr("im-ann"), "at": _iso(w.now)},
            {"id": "t-2", "name": f"msg-{w.n}", "content": pointer, "descr": _descr("im-ann"), "at": _iso(w.now)}]
    got = memorigin.of_items(rows)
    assert got["t-1"].chat == "im-ann" and got["t-1"].row == mid and got["t-1"].how == "pointer"
    assert got["t-2"].chat is None and got["t-2"].how == "the row it is named after now holds another message"


# ---- the report ------------------------------------------------------------------------------------------------------------
class Pages:
    def __init__(self, rows):
        self.rows = sorted(rows, key=lambda r: (r["name"], r["id"]))

    def page(self, after, limit, after_id=""):
        return [dict(r) for r in self.rows if (r["name"], r["id"]) > (after, after_id)][:limit]


def test_the_report_counts_without_words_or_identifiers(world, monkeypatch):
    w = world
    _move_the_old_row(w)
    other = w.store.add_message("im-bob", "inbound", "A short one.", "imessage")
    rows = list(w.items.values()) + [
        {"id": "item-solo-0004", "name": f"msg-{other}", "content": "Bob: A short one.", "descr": _descr("im-bob"),
         "at": _iso(w.store.message_row(other)["created_at"])},
        {"id": "item-text-0005", "name": "text-3", "content": "Robin: kept whole", "descr": "", "at": _iso(w.now)}]
    rep = memorigin.report(Pages(rows), w.store, page=2)
    assert rep["items"] == 4 and rep["names"] == 2 and rep["sharing_a_name"] == 3 and rep["names_shared"] == 1
    msg = rep["kinds"]["msg"]
    assert msg["items"] == 4 and msg["sharing_a_name"] == 3
    assert msg["confirmed"] == {"words": 2, "pointer": 1} and msg["unconfirmed"] == {"its words differ": 1}
    assert memorigin._origins == {} and memorigin._misses == {}                       # read only: nothing kept
    text = memorigin.text_report(rep)
    for secret in ("im-ann", "im-bob", "boat", "van", "short one", "item-old-0001", "item-lost-0003", f"msg-{w.n}"):
        assert secret not in text
    assert "not confirmed: its words differ (1)" in text and "confirmed by its words (2)" in text
    import io
    from contextlib import redirect_stdout
    from types import SimpleNamespace
    monkeypatch.setattr(memorigin.memconvert, "Graph", lambda: Pages(rows))
    monkeypatch.setattr("inkbox_claude.gate.store.Store", lambda db: w.store)
    out = io.StringIO()
    with redirect_stdout(out):
        assert memorigin.cli(SimpleNamespace(db="x", json=False)) == 0
    assert out.getvalue().strip().endswith("read only: nothing was changed")
    print(out.getvalue())
