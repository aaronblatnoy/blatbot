"""Who can read what in long-term memory, as the console shows it (gate/brainreaders.py): every answer
comes from the gate's own rules, so "view as" for a person is exactly what that person's recall returns,
and a fact's readers are exactly the readers graphmem.readable_by keeps it for. Every name, id and
address here is invented."""

from __future__ import annotations

import json

import pytest

from inkbox_claude import mailledger
from inkbox_claude.gate import brainaccess, brainreaders, graphmem
from inkbox_claude.gate.store import Store

TESS, MILO, OLIVE, DINA = "501", "502", "601", "602"
TEAM_MAIL = "me@cobalt.test"

FACTS = [
    ("team group transcript", ["tgacct--900-1-2"]),
    ("team mailbox", None),
    ("personal mailbox", None),
    ("tess's own chat with the bot", ["msg-1"]),
    ("olive's own chat", ["msg-2"]),
    ("owner's chat", ["msg-3"]),
    ("blended team and olive", ["msg-2", "tgacct--900-1-2"]),
    ("said in the team room with the bot", ["msg-4"]),
    ("said in the book club", ["msg-5"]),
    ("dream note", ["dream-1"]),
    ("no episodes", []),
]


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setenv("GATE_COBALT_GOOGLE_ACCOUNT", TEAM_MAIL)
    monkeypatch.delenv("MAIL_LEDGER_ACCOUNTS", raising=False)
    monkeypatch.delenv("MEMORY_BACKEND", raising=False)
    store = Store(str(tmp_path / "gate.db"))
    owner = store.create_person(display="Robin")
    store.add_contact(owner["id"], "telegram", "1")
    store._ensure_settings()
    with store._lock:
        store._db.execute("INSERT INTO settings(name,value,updated_at) VALUES('commander_person_id',?,0)", (owner["id"],))
        store._db.commit()
    store.set_role("cobalt", ["memory:team:cobalt"])
    store.set_role("friend", ["memory:all"])
    store.set_role("clubber", ["memory:groups"])
    people = {"Robin": owner["id"]}
    for name, tg, role in (("Tess", TESS, "cobalt"), ("Milo", MILO, "cobalt"),
                           ("Olive", OLIVE, "friend"), ("Dina", DINA, "clubber")):
        people[name] = store.create_person(display=name, role=role)["id"]
        store.add_contact(people[name], "telegram", tg)
    for chat, meta in ((f"tg:{TESS}", {"sender": f"telegram:{TESS}", "conversation_kind": "direct"}),
                       (f"tg:{OLIVE}", {"sender": f"telegram:{OLIVE}", "conversation_kind": "direct"}),
                       (f"tg:{DINA}", {"sender": f"telegram:{DINA}", "conversation_kind": "direct"}),
                       ("tg:-900", {"sender": f"telegram:{TESS}", "conversation_kind": "group", "group_title": "Team room"}),
                       ("tg:-950", {"sender": f"telegram:{DINA}", "conversation_kind": "group", "group_title": "Book club"}),
                       ("owner", {"sender": "telegram:1", "owner": 1})):
        store.set_thread(chat, "idle", "telegram", meta)
    (tmp_path / "account-ledger.json").write_text(json.dumps({"access": {
        "-900": {"team": "cobalt", "members": [int(TESS)]}}}))
    team_key = mailledger.account_key("cobalt-google", TEAM_MAIL)
    home_key = mailledger.account_key("personal-google", "me@home.test")
    eps = {"team mailbox": [f"gmail-{team_key}-a1"], "personal mailbox": [f"gmail-{home_key}-a1"]}
    facts = [{"uuid": f"f{i}", "fact": f, "group_id": graphmem.SHARED_GROUP, "episodes": e if e is not None else eps[f]}
             for i, (f, e) in enumerate(FACTS)]
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: {"facts": [dict(f) for f in facts]})
    graphmem.set_chat_lookup(lambda ids: {1: f"tg:{TESS}", 2: f"tg:{OLIVE}", 3: "owner", 4: "tg:-900", 5: "tg:-950"})
    brainaccess.clear_cache()
    brainreaders.clear_cache()
    yield store, people, facts
    graphmem.set_chat_lookup(None)
    brainaccess.set_team_chats_lookup(None)
    brainreaders.clear_cache()
    store._db.close()


def _recall(store, tg, chat=None, group=False):
    """What a live turn reads: readable_groups from the sender, then the search."""
    groups = graphmem.readable_groups(store, chat or f"tg:{tg}", is_approver=False, is_group=group,
                                      handles=[f"telegram:{tg}"])
    return {f["fact"] for f in graphmem.search("anything", "", False, max_facts=50, groups=groups)}


def _view(store, kind, ref):
    return {f["fact"] for f in brainreaders.view_as(store, kind, ref, "anything", limit=40)["facts"]}


def test_view_as_a_person_is_their_own_recall(world):
    store, people, _ = world
    for name, tg in (("Tess", TESS), ("Olive", OLIVE), ("Dina", DINA)):
        assert _view(store, "person", people[name]) == _recall(store, tg), name
    assert "tess's own chat with the bot" in _view(store, "person", people["Tess"])
    assert "olive's own chat" not in _view(store, "person", people["Tess"])


def test_view_as_a_group_chat_is_the_group_turn(world):
    store, _, _ = world
    assert _view(store, "chat", "tg:-950") == _recall(store, DINA, chat="tg:-950", group=True) == {"said in the book club"}


def test_view_as_owner_reads_everything_and_unknown_readers_nothing(world):
    store, people, facts = world
    assert len(_view(store, "owner", "")) == len(facts)
    assert _view(store, "person", people["Robin"]) == _view(store, "owner", "")
    assert _view(store, "person", "p_nobody") == set()
    assert _view(store, "role", "no-such-role") == set()
    assert _view(store, "team", "no-such-team") == set()
    assert _view(store, "chat", "") == set()
    assert brainreaders.view_as(store, "mystery", "x", "anything")["facts"] == []


def test_role_and_team_readers_hold_only_that_grant(world):
    store, _, _ = world
    team = _view(store, "team", "cobalt")
    assert team == _view(store, "role", "cobalt")
    # The team's mailbox, but not a team Telegram transcript: that needs a member of the chat.
    assert "team mailbox" in team and "team group transcript" not in team and "olive's own chat" not in team
    # A role holder with no chats of their own: memory:all reads every chat but never a team's or a ledger.
    friend = _view(store, "role", "friend")
    assert "olive's own chat" in friend and "owner's chat" in friend
    assert "team group transcript" not in friend and "personal mailbox" not in friend
    # memory:groups opens every group chat's own conversation but a team's: a team's chats are read only by
    # the team's own people and the owner (2026-12-14, gate/brainaccess.py).
    assert _view(store, "role", "clubber") == {"said in the book club"}


def test_a_facts_readers_are_the_readers_readable_by_keeps_it_for(world):
    store, people, facts = world
    who = brainreaders.who_reads_facts(store, facts)
    by = {f["fact"]: who[f["uuid"]] for f in facts}
    assert set(by["olive's own chat"]["people"]) == {people["Olive"]}
    assert "friend" in by["olive's own chat"]["roles"] and "cobalt" not in by["olive's own chat"]["roles"]
    assert by["team group transcript"]["people"] == [people["Tess"]] and by["team group transcript"]["teams"] == []
    assert by["team mailbox"]["teams"] == ["cobalt"] and set(by["team mailbox"]["people"]) == {people["Tess"], people["Milo"]}
    assert by["said in the book club"]["chats"] == ["tg:-950"]
    assert set(by["said in the book club"]["people"]) == {people["Dina"], people["Olive"]}
    for f in ("personal mailbox", "dream note", "no episodes", "blended team and olive"):
        assert by[f] == {"people": [], "roles": [], "teams": [], "chats": []}, f
    # Every listed person sees the fact in their own view, and nobody unlisted does.
    for f in facts:
        for name, pid in people.items():
            if name == "Robin":
                continue
            seen = f["fact"] in _view(store, "person", pid)
            assert seen == (pid in who[f["uuid"]]["people"]), (f["fact"], name)


def test_marks_come_from_the_episode_labels(world):
    store, _, facts = world
    mark = {f["fact"]: graphmem.fact_label(f) for f in facts}
    assert mark["olive's own chat"] == {"mark": "chat", "teams": [], "chats": [f"tg:{OLIVE}"]}
    assert mark["team group transcript"]["mark"] == "team" and mark["team group transcript"]["teams"] == ["cobalt"]
    assert mark["team mailbox"]["mark"] == "team"
    assert mark["blended team and olive"]["mark"] == "team"
    for f in ("personal mailbox", "dream note", "no episodes"):
        assert mark[f]["mark"] == "owner", f


def test_errors_fail_closed(world):
    store, people, facts = world
    graphmem.set_chat_lookup(lambda ids: 1 / 0)
    graphmem._chat_cache.clear()
    assert all(r == {"people": [], "roles": [], "teams": [], "chats": []}
               for r in brainreaders.who_reads_facts(store, facts).values())
    assert graphmem.fact_label({"episodes": ["msg-77"]})["mark"] == "owner"
    assert _view(store, "person", people["Olive"]) == set()

    class Broken:
        def get_person(self, pid):
            raise RuntimeError("db down")

        def roles(self):
            raise RuntimeError("db down")
    assert brainreaders.groups_of(Broken(), "person", "p1") == []
    assert brainreaders.groups_of(Broken(), "role", "friend") == []


def test_console_routes_show_readers_and_view_as_without_chat_keys(world, monkeypatch):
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
            readers = await (await c.get("/console/api/memory/readers")).json()
            assert {p["name"] for p in readers["people"]} == {"Tess", "Milo", "Olive", "Dina"}
            assert {"cobalt", "friend", "clubber"} <= {r["id"] for r in readers["roles"]}
            assert "commander" not in {r["id"] for r in readers["roles"]}
            assert chat_ref("tg:-950") in {c["id"] for c in readers["chats"]}
            club = await (await c.get(f"/console/api/memory/viewas?kind=chat&id={chat_ref('tg:-950')}&q=club")).json()
            assert [f["fact"] for f in club["facts"]] == ["said in the book club"]
            assert club["facts"][0]["access"]["mark"] == "chat"
            assert set(club["facts"][0]["readers"]["people"]) == {people["Dina"], people["Olive"]}
            assert club["facts"][0]["readers"]["chats"] == [chat_ref("tg:-950")]
            raw = await (await c.get(f"/console/api/memory/viewas?kind=person&id={people['Olive']}&q=chat")).text()
            assert "olive's own chat" in raw
            for key in ("tg:-950", "tg:-900", f"tg:{OLIVE}", "msg-"):
                assert key not in raw and key not in json.dumps(readers) and key not in json.dumps(club), key
            # A chat handle the store does not know reads nothing.
            none = await (await c.get("/console/api/memory/viewas?kind=chat&id=c-000000000000&q=club")).json()
            assert none["facts"] == []
    asyncio.run(go())


def test_a_teams_chats_are_the_teams_alone_whatever_else_is_granted(world):
    store, people, facts = world
    room = "said in the team room with the bot"
    # memory:groups (Dina's role) and even a grant naming the team's room open nothing of it.
    assert room not in _view(store, "person", people["Dina"]) and room not in _recall(store, DINA)
    store.set_role("roomer", ["memory:chat:tg:-900", "memory:chat:tg:501", "memory:chat:tg:-950"])
    brainreaders.clear_cache()
    assert _view(store, "role", "roomer") == {"said in the book club"}
    # A team member still reads it, and so does the room's own turn; the owner reads everything.
    assert room in _view(store, "person", people["Tess"])
    assert _view(store, "chat", "tg:-900") == {room} == _recall(store, DINA, chat="tg:-900", group=True)
    assert room in _view(store, "owner", "")
    who = brainreaders.who_reads_facts(store, facts)[next(f["uuid"] for f in facts if f["fact"] == room)]
    assert who == {"people": [people["Tess"]], "roles": [], "teams": [], "chats": ["tg:-900"]}
    # Any error finding the team's chats gives a reader nothing rather than everything.
    brainaccess.set_team_chats_lookup(lambda team: 1 / 0)
    brainreaders.clear_cache()
    assert _view(store, "person", people["Dina"]) == set() and _recall(store, DINA) == set()
