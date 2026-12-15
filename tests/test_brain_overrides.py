"""The owner's own access overrides on long-term memory (gate/brainoverrides.py): set, honoured by every read,
audited and undone, failing closed for anyone but the owner. Every name, id and address here is invented;
nothing here touches a graph (the search is stubbed)."""

from __future__ import annotations

import json

import pytest

from inkbox_claude.gate import brainoverrides, brainreaders, episodes, graphmem
from test_brain_readers import DINA, OLIVE, TESS, world  # noqa: F401  (the shared made-up world)


def _view(store, kind, ref, q="anything"):
    return {f["fact"] for f in brainreaders.view_as(store, kind, ref, q, limit=40)["facts"]}


def _uuid(facts, text):
    return next(f["uuid"] for f in facts if f["fact"] == text)


@pytest.fixture(autouse=True)
def _fresh():
    brainoverrides.clear_cache()
    yield
    brainoverrides.clear_cache()


def test_no_overrides_changes_nothing(world):
    store, people, _ = world
    assert brainoverrides.all_overrides() == {}
    assert "olive's own chat" in _view(store, "person", people["Olive"])


def test_owner_only_hides_a_fact_from_everyone_but_the_owner(world):
    store, people, facts = world
    fid = _uuid(facts, "olive's own chat")
    brainoverrides.set_override("fact", fid, "owner")
    assert "olive's own chat" not in _view(store, "person", people["Olive"])
    assert "olive's own chat" not in _view(store, "role", "friend")
    assert "olive's own chat" in _view(store, "owner", "")
    assert brainreaders.who_reads_facts(store, facts)[fid] == {"people": [], "roles": [], "teams": [], "chats": []}


def test_a_team_override_only_narrows_to_the_team(world):
    store, people, facts = world
    fid = _uuid(facts, "olive's own chat")
    brainoverrides.set_override("fact", fid, "team", team="cobalt")
    # Overrides only narrow (the owner, 2026-12-14): the team never read it, so it gains nothing,
    # and the default reader outside the team loses it.
    assert "olive's own chat" not in _view(store, "team", "cobalt")
    assert "olive's own chat" not in _view(store, "person", people["Tess"])
    assert "olive's own chat" not in _view(store, "person", people["Olive"])
    mail = _uuid(facts, "team mailbox")
    brainoverrides.set_override("fact", mail, "team", team="cobalt")
    assert "team mailbox" in _view(store, "team", "cobalt") and "team mailbox" in _view(store, "person", people["Tess"])


def test_named_people_and_chats_keep_it_and_nobody_else(world):
    store, people, facts = world
    fid = _uuid(facts, "said in the book club")
    before = brainreaders.who_reads_facts(store, facts)[fid]
    assert set(before["people"]) == {people["Dina"], people["Olive"]} and before["chats"] == ["tg:-950"]
    brainoverrides.set_override("fact", fid, "readers", people=[people["Dina"]])
    assert "said in the book club" in _view(store, "person", people["Dina"])
    assert "said in the book club" not in _view(store, "person", people["Olive"])
    assert "said in the book club" not in _view(store, "chat", "tg:-950")
    assert brainreaders.who_reads_facts(store, facts)[fid]["people"] == [people["Dina"]]
    # The default rule's readers are still known: they are what an override may keep.
    assert brainreaders.who_reads_facts(store, facts, overrides=False)[fid] == before


def test_an_override_naming_someone_outside_the_default_reads_as_the_intersection(world):
    store, people, facts = world
    fid = _uuid(facts, "owner's chat")
    # Written before overrides only narrowed: it names Dina and the book club, neither of whom read it.
    brainoverrides.set_override("fact", fid, "readers", people=[people["Dina"]], chats=["tg:-950"])
    assert "owner's chat" not in _view(store, "person", people["Dina"])
    assert "owner's chat" not in _view(store, "chat", "tg:-950")
    assert "owner's chat" not in _view(store, "role", "friend")
    assert "owner's chat" in _view(store, "owner", "")
    assert brainreaders.who_reads_facts(store, facts)[fid] == {"people": [], "roles": [], "teams": [], "chats": []}
    # The same on an episode, and on a team: nobody the default rule refuses is let in.
    brainoverrides.set_override("episode", "msg-2", "team", team="cobalt")
    assert "olive's own chat" not in _view(store, "person", people["Tess"])


def test_widening_never_hands_out_patient_details_or_credentials(world, monkeypatch):
    store, people, facts = world
    secret = {"uuid": "fx", "fact": "The admin password is hunter2", "group_id": graphmem.SHARED_GROUP, "episodes": ["msg-3"]}
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: {"facts": [dict(f) for f in facts] + [dict(secret)]})
    brainoverrides.set_override("fact", "fx", "readers", people=[people["Dina"]])
    assert "The admin password is hunter2" not in _view(store, "person", people["Dina"])


def test_an_episode_override_only_narrows(world):
    store, people, facts = world
    brainoverrides.set_override("episode", "msg-5", "owner")
    assert "said in the book club" not in _view(store, "chat", "tg:-950")
    assert "said in the book club" not in _view(store, "person", people["Dina"])
    brainoverrides.set_override("episode", "msg-5", "readers", people=[people["Dina"]])
    assert "said in the book club" in _view(store, "person", people["Dina"])
    assert "said in the book club" not in _view(store, "person", people["Olive"])
    # Naming someone the default rule never let in opens nothing.
    brainoverrides.set_override("episode", "msg-3", "readers", people=[people["Dina"]])
    assert "owner's chat" not in _view(store, "person", people["Dina"])


def test_an_episode_override_gates_reading_the_episode_itself(world):
    store, people, _ = world
    ep = {"kind": "message", "graph": "msg-5", "_chat": "tg:-950"}
    groups = brainreaders.groups_of(store, "chat", "tg:-950")
    assert episodes.allowed(ep, groups)
    brainoverrides.set_override("episode", "msg-5", "owner")
    assert not episodes.allowed(ep, groups) and episodes.allowed(ep, None)


def test_forget_leaves_every_recall_including_the_owners_and_undo_brings_it_back(world):
    store, people, facts = world
    fid = _uuid(facts, "olive's own chat")
    done = brainoverrides.set_override("fact", fid, brainoverrides.FORGOTTEN)
    assert "olive's own chat" not in _view(store, "owner", "")
    assert "olive's own chat" not in _view(store, "person", people["Olive"])
    brainoverrides.undo_override(done["audit"])
    assert "olive's own chat" in _view(store, "owner", "")
    assert "olive's own chat" in _view(store, "person", people["Olive"])
    # Forgetting an episode forgets what was learned from it.
    brainoverrides.set_override("episode", "msg-2", brainoverrides.FORGOTTEN)
    assert not {"olive's own chat", "blended team and olive"} & _view(store, "owner", "")


def test_every_change_is_audited_and_undone_in_order(world):
    store, people, facts = world
    fid = _uuid(facts, "olive's own chat")
    a = brainoverrides.set_override("fact", fid, "owner")
    b = brainoverrides.set_override("fact", fid, "team", team="cobalt")
    with pytest.raises(ValueError):
        brainoverrides.undo_override(a["audit"])          # changed again since
    brainoverrides.undo_override(b["audit"])
    assert brainoverrides.get("fact", fid)["mode"] == "owner"
    brainoverrides.undo_override(a["audit"])
    assert brainoverrides.get("fact", fid) is None
    with pytest.raises(ValueError):
        brainoverrides.undo_override(a["audit"])          # already undone
    rows = brainoverrides.history()
    assert [r["action"] for r in rows][:4] == ["undo", "undo", "override", "override"]
    assert rows[-1]["before"] is None and rows[-1]["after"]["mode"] == "owner"


def test_bad_overrides_are_refused(world):
    with pytest.raises(ValueError):
        brainoverrides.set_override("fact", "f1", "team", team="no-such-team")
    with pytest.raises(ValueError):
        brainoverrides.set_override("fact", "f1", "readers")
    with pytest.raises(ValueError):
        brainoverrides.set_override("node", "f1", "owner")
    with pytest.raises(ValueError):
        brainoverrides.set_override("fact", "f1", "everyone")


def test_unreadable_overrides_give_a_non_owner_nothing_and_the_owner_everything(world, tmp_path):
    store, people, facts = world
    brainoverrides.set_override("fact", _uuid(facts, "owner's chat"), "owner")
    brainoverrides.path().write_bytes(b"this is not a database")
    brainoverrides.clear_cache()
    assert _view(store, "person", people["Olive"]) == set()
    assert len(_view(store, "owner", "")) == len(facts)
    assert all(r == {"people": [], "roles": [], "teams": [], "chats": []}
               for r in brainreaders.who_reads_facts(store, facts).values())
    ep = {"kind": "message", "graph": "msg-5", "_chat": "tg:-950"}
    assert not episodes.allowed(ep, brainreaders.groups_of(store, "chat", "tg:-950"))


def test_a_named_person_with_no_lookup_fails_closed(world):
    store, people, facts = world
    # On a fact Dina reads by default, so the override is consulted for her (overrides only narrow).
    brainoverrides.set_override("fact", _uuid(facts, "said in the book club"), "readers", people=[people["Dina"]])
    brainoverrides.set_person_chats_lookup(None)
    try:
        assert _view(store, "person", people["Dina"]) == set()
    finally:
        brainoverrides.set_person_chats_lookup(store.memory_chats_for_person)


def test_console_controls_set_forget_list_and_undo(world, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from inkbox_claude.console import access, brainperm, routes
    from inkbox_claude.gate.episodes import chat_ref
    store, people, facts = world
    fid = _uuid(facts, "said in the book club")
    owners = _uuid(facts, "owner's chat")
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: True)
    monkeypatch.setattr(brainperm, "_fact_texts", lambda ids: {fid: "said in the book club"})
    monkeypatch.setattr(brainperm, "_fact_episodes", lambda i: {fid: ["msg-5"], owners: ["msg-3"]}.get(i, []))

    async def go():
        app = web.Application()
        routes.register(app, SimpleNamespace(sessions=SimpleNamespace(store=store), cfg=SimpleNamespace()))
        async with TestClient(TestServer(app)) as c:
            origin = {"Origin": str(c.make_url("")).rstrip("/")}

            async def post(path, body):
                r = await c.post(path, json=body, headers=origin)
                return r.status, await r.json()
            # A write from anywhere else is refused.
            r = await c.post("/console/api/memory/access/set", json={"target": "fact", "id": fid, "mode": "owner"})
            assert r.status == 403 and brainoverrides.get("fact", fid) is None
            st, got = await post("/console/api/memory/access/set",
                                 {"target": "fact", "id": fid, "mode": "readers", "people": [people["Dina"]],
                                  "chats": [chat_ref("tg:-950")]})
            assert st == 200 and got["override"] == {"mode": "readers", "team": "", "people": [people["Dina"]],
                                                    "chats": [chat_ref("tg:-950")], "audit": got["audit"]}
            assert brainoverrides.get("fact", fid)["chats"] == ["tg:-950"]
            assert "said in the book club" in _view(store, "person", people["Dina"])
            assert "said in the book club" not in _view(store, "person", people["Olive"])
            st, got = await post("/console/api/memory/access/set", {"target": "fact", "id": fid, "mode": "readers", "chats": ["c-000000000000"]})
            assert st == 400
            # Overrides only narrow: naming anyone the default rule does not let read it is refused.
            for body in ({"mode": "readers", "people": [people["Tess"]]}, {"mode": "team", "team": "cobalt"},
                         {"mode": "readers", "people": [people["Dina"]], "id": owners}):
                st, got = await post("/console/api/memory/access/set", {"target": "fact", "id": fid, **body})
                assert st == 400 and "narrows" in got["error"], body
            assert brainoverrides.get("fact", owners) is None and brainoverrides.get("fact", fid)["people"] == [people["Dina"]]
            st, got = await post("/console/api/memory/access/set", {"target": "fact", "id": owners, "mode": "owner"})
            assert st == 200
            st, _ = await post("/console/api/memory/access/undo", {"id": got["audit"]})
            assert st == 200 and brainoverrides.get("fact", owners) is None
            st, got = await post("/console/api/memory/access/forget", {"target": "fact", "id": fid})
            assert st == 400 and brainoverrides.get("fact", fid)["mode"] == "readers"
            st, got = await post("/console/api/memory/access/forget", {"target": "fact", "id": fid, "confirm": "forget"})
            assert st == 200 and "said in the book club" not in _view(store, "owner", "")
            listed = await (await c.get("/console/api/memory/access/changes")).json()
            assert [x["action"] for x in listed["changes"]] == ["forget", "undo", "override", "override"]
            assert listed["changes"][0]["undo"] and not listed["changes"][3]["undo"]
            assert listed["changes"][0]["about"] == "said in the book club" and "tg:-950" not in json.dumps(listed)
            st, _ = await post("/console/api/memory/access/undo", {"id": listed["changes"][0]["id"]})
            assert st == 200 and brainoverrides.get("fact", fid)["mode"] == "readers"
            st, _ = await post("/console/api/memory/access/set", {"target": "fact", "id": fid, "mode": "default"})
            assert st == 200 and brainoverrides.get("fact", fid) is None
    asyncio.run(go())


def test_grants_change_only_with_a_fresh_preview_and_undo_puts_them_back(world, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from inkbox_claude.console import access, routes
    from inkbox_claude.gate.episodes import chat_ref
    store, people, _ = world
    monkeypatch.setattr(access, "is_tailnet_peer", lambda r: True)

    async def go():
        app = web.Application()
        routes.register(app, SimpleNamespace(sessions=SimpleNamespace(store=store), cfg=SimpleNamespace()))
        async with TestClient(TestServer(app)) as c:
            origin = {"Origin": str(c.make_url("")).rstrip("/")}

            async def post(path, body):
                r = await c.post(path, json=body, headers=origin)
                return r.status, await r.json()
            held = await (await c.get("/console/api/memory/grants?kind=role&id=clubber")).json()
            assert held["held"] == ["groups"] and {"token": "all"} in held["offer"]
            assert "tg:-950" not in json.dumps(held)
            want = {"kind": "role", "id": "clubber", "grants": ["chat:" + chat_ref("tg:-950")]}
            st, pre = await post("/console/api/memory/grants/preview", want)
            assert st == 200 and pre["add"] == ["chat:" + chat_ref("tg:-950")] and pre["remove"] == ["groups"]
            assert pre["people"] == ["Dina"]
            st, _ = await post("/console/api/memory/grants/apply", dict(want, token="stale"))
            assert st == 400 and store.memory_grants_for_person(people["Dina"]) == ["memory:groups"]
            st, done = await post("/console/api/memory/grants/apply", dict(want, token=pre["token"]))
            assert st == 200 and store.memory_grants_for_person(people["Dina"]) == ["memory:chat:tg:-950"]
            assert "said in the team room with the bot" not in _view(store, "person", people["Dina"])
            st, _ = await post("/console/api/memory/access/undo", {"id": done["audit"]})
            assert st == 200 and store.memory_grants_for_person(people["Dina"]) == ["memory:groups"]
            # A person's grants: through a role that grants exactly them, and the commander's are not editable.
            pwant = {"kind": "person", "id": people["Olive"], "grants": ["all", "groups"]}
            st, pre = await post("/console/api/memory/grants/preview", pwant)
            assert st == 200 and pre["add"] == ["groups"] and pre["remove"] == []
            st, _ = await post("/console/api/memory/grants/apply", dict(pwant, token=pre["token"]))
            assert st == 200 and set(store.memory_grants_for_person(people["Olive"])) == {"memory:all", "memory:groups"}
            st, _ = await post("/console/api/memory/grants/preview", {"kind": "person", "id": people["Robin"], "grants": ["all"]})
            assert st == 400
            st, _ = await post("/console/api/memory/grants/preview", {"kind": "role", "id": "clubber", "grants": ["chat:c-000000000000"]})
            assert st == 400
    asyncio.run(go())


def test_undo_only_puts_back_what_is_still_there(world):
    store, people, facts = world
    fid = _uuid(facts, "olive's own chat")
    a = brainoverrides.set_override("fact", fid, "owner")
    b = brainoverrides.set_override("fact", fid, "team", team="cobalt")
    u = brainoverrides.undo_override(b["audit"])
    with pytest.raises(ValueError):
        brainoverrides.undo_override(u["audit"])            # an undo is not itself undone
    assert brainoverrides.latest(brainoverrides.target("fact", fid)) == a["audit"]
    brainoverrides.set_override("fact", fid, "readers", people=[people["Dina"]])
    with pytest.raises(ValueError):
        brainoverrides.undo_override(a["audit"])            # the override is no longer what that change left
    assert brainoverrides.get("fact", fid)["mode"] == "readers"


def test_a_persons_grants_keep_what_was_kept_and_the_token_covers_the_roles(world):
    from inkbox_claude.console import api, brainperm
    from inkbox_claude.gate.episodes import chat_ref
    store, people, _ = world
    store.set_role("both", ["memory:groups", "memory:chat:tg:-950"])
    store.update_person(people["Dina"], role="both")
    body = {"kind": "person", "id": people["Dina"], "grants": ["chat:" + chat_ref("tg:-950")]}
    pre = brainperm.grants_preview(store, body)
    # Taking memory:groups away drops the role that held both; a role for what is kept takes its place.
    assert pre["remove"] == ["groups"] and pre["lost"] == []
    # A role changed after the preview: the token no longer matches.
    store.set_role("both", ["memory:groups", "memory:chat:tg:-950", "memory:chat:tg:-900"])
    with pytest.raises(api.ValidationError):
        brainperm.grants_apply(store, dict(body, token=pre["token"]))
    store.set_role("both", ["memory:groups", "memory:chat:tg:-950"])
    done = brainperm.grants_apply(store, dict(body, token=brainperm.grants_preview(store, body)["token"]))
    assert store.memory_grants_for_person(people["Dina"]) == ["memory:chat:tg:-950"]
    brainperm.undo(store, {"id": done["audit"]})
    assert set(store.memory_grants_for_person(people["Dina"])) == {"memory:groups", "memory:chat:tg:-950"}


def test_the_console_marks_carry_the_default_readers_an_override_may_keep(world):
    from inkbox_claude.console import brainperm
    store, people, facts = world
    fid = _uuid(facts, "said in the book club")
    brainoverrides.set_override("fact", fid, "readers", people=[people["Dina"]])
    got = brainperm.view_as(store, {"kind": "owner", "id": "", "q": "anything"})
    row = next(f for f in got["facts"] if f["id"] == fid)
    assert row["readers"]["people"] == [people["Dina"]]
    assert set(row["rule"]["people"]) == {people["Dina"], people["Olive"]} and len(row["rule"]["chats"]) == 1
    other = next(f for f in got["facts"] if f["fact"] == "olive's own chat")
    assert other["rule"] == other["readers"]
    ep = brainperm.episode_access(store, {"kind": "message", "graph": "msg-5", "_chat": "tg:-950"})
    assert set(ep["rule"]["people"]) == {people["Dina"], people["Olive"]}
