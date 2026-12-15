"""Team isolation in long-term memory (gate/brainaccess.py): the owner reads everything, a person
holding the team's role reads only the team's episodes they may read, and nobody else reads any of
them. Every name, id and address here is invented."""

from __future__ import annotations

import json

import pytest

from inkbox_claude import mailledger
from inkbox_claude.gate import brainaccess, graphmem
from inkbox_claude.gate.store import Store

TESS, MILO, OUT, SUBJ, STRANGER = "501", "502", "601", "602", "777"
TEAM_MAIL = "me@cobalt.test"


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setenv("GATE_COBALT_GOOGLE_ACCOUNT", TEAM_MAIL)
    monkeypatch.delenv("MAIL_LEDGER_ACCOUNTS", raising=False)
    monkeypatch.delenv("MEMORY_BACKEND", raising=False)
    store = Store(str(tmp_path / "gate.db"))
    store.set_role("cobalt", ["memory:team:cobalt"])
    store.set_role("friend", ["memory:all"])
    store.set_role("derm", ["memory:topic:riverton_derm"])
    people = {}
    for name, tg, role in (("Tess", TESS, "cobalt"), ("Milo", MILO, "cobalt"),
                           ("Olive", OUT, "friend"), ("Dina", SUBJ, "derm")):
        people[name] = store.create_person(display=name, role=role)["id"]
        store.add_contact(people[name], "telegram", tg)
    for chat, meta in ((f"tg:{TESS}", {"sender": f"telegram:{TESS}", "conversation_kind": "direct"}),
                       (f"tg:{OUT}", {"sender": f"telegram:{OUT}", "conversation_kind": "direct"}),
                       (f"tg:{SUBJ}", {"sender": f"telegram:{SUBJ}", "conversation_kind": "direct"}),
                       ("tg:-900", {"sender": f"telegram:{TESS}", "conversation_kind": "group",
                                    "group_title": "Team room"}),
                       ("owner", {"sender": "telegram:1", "owner": 1})):
        store.set_thread(chat, "idle", "telegram", meta)
    # What the account ledger wrote at its last sweep: the team's Telegram chats and who is in them.
    (tmp_path / "account-ledger.json").write_text(json.dumps({"access": {
        "-900": {"team": "cobalt", "members": [int(TESS), int(STRANGER)]},
        MILO: {"team": "cobalt", "members": [int(MILO)]}}}))
    team_key = mailledger.account_key("cobalt-google", TEAM_MAIL)
    home_key = mailledger.account_key("personal-google", "me@home.test")
    facts = [
        ("team group transcript", ["tgacct--900-1-2"]),
        ("milo dm transcript", [f"tgacct-{MILO}-1-2"]),
        ("team mailbox", [f"gmail-{team_key}-a1"]),
        ("personal mailbox", [f"gmail-{home_key}-a1"]),
        ("unlisted telegram chat", ["tgacct-12345-1-2"]),
        ("tess's own chat with the bot", ["msg-1"]),
        ("olive's own chat", ["msg-2"]),
        ("owner's chat", ["msg-3"]),
        ("blended team and olive", ["msg-2", "tgacct--900-1-2"]),
        ("Riverton Derm gateway moved, from the team mailbox", [f"gmail-{team_key}-b2"]),
        ("Riverton Derm gateway moved, said by the owner", ["msg-3"]),
        ("Riverton Derm gateway moved, said by tess", ["msg-1"]),
        ("said in the team room with the bot", ["msg-4"]),
        ("dream note", ["dream-1"]),
        ("no episodes", []),
    ]
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: {"facts": [
        {"fact": f, "group_id": graphmem.SHARED_GROUP, "episodes": e} for f, e in facts]})
    graphmem.set_chat_lookup(lambda ids: {1: f"tg:{TESS}", 2: f"tg:{OUT}", 3: "owner", 4: "tg:-900"})
    brainaccess.clear_cache()
    yield store, people
    graphmem.set_chat_lookup(None)
    brainaccess.set_team_chats_lookup(None)
    store._db.close()


def _as(store, tg, chat=None, group=False):
    groups = graphmem.readable_groups(store, chat or f"tg:{tg}", is_approver=False, is_group=group,
                                      handles=[f"telegram:{tg}"])
    return {f["fact"] for f in graphmem.search("anything", "", False, max_facts=50, groups=groups)}


def test_owner_reads_every_episode(world):
    store, _ = world
    got = {f["fact"] for f in graphmem.search("anything", "owner", True, max_facts=50, groups=None)}
    assert len(got) == 15


def test_team_member_reads_only_team_episodes_they_may_read(world):
    store, _ = world
    assert _as(store, TESS) == {"team group transcript", "team mailbox", "tess's own chat with the bot",
                                "Riverton Derm gateway moved, from the team mailbox",
                                "Riverton Derm gateway moved, said by tess", "said in the team room with the bot"}
    # Milo is in neither the team room nor Tess's chats, but has his own transcript.
    assert _as(store, MILO) == {"milo dm transcript", "team mailbox",
                                "Riverton Derm gateway moved, from the team mailbox"}


def test_non_team_people_read_no_team_episode(world):
    store, _ = world
    # memory:all on someone else is every chat's own messages, never the team's or the ledgers.
    assert _as(store, OUT) == {"olive's own chat", "owner's chat", "Riverton Derm gateway moved, said by the owner"}
    # A subject grant reaches the subject in chats, not in the team's mailbox or the team's chats.
    assert _as(store, SUBJ) == {"Riverton Derm gateway moved, said by the owner"}
    # A stranger with no record: their own (empty) chat only.
    assert _as(store, STRANGER) == set()


def test_team_role_overrides_wider_grants(world):
    store, people = world
    store.set_role("cobalt", ["memory:team:cobalt", "memory:all", "memory:topic:riverton_derm"])
    brainaccess.clear_cache()
    groups = graphmem.readable_groups(store, f"tg:{MILO}", is_approver=False, is_group=False,
                                      handles=[f"telegram:{MILO}"])
    assert groups is not None and graphmem.ALL_CHATS not in groups
    assert "team:cobalt" in groups and brainaccess.member_key(MILO) in groups
    assert _as(store, MILO) == {"milo dm transcript", "team mailbox",
                                "Riverton Derm gateway moved, from the team mailbox"}


def test_inside_a_team_group_only_that_groups_own_conversation(world):
    store, _ = world
    assert _as(store, OUT, chat="tg:-900", group=True) == {"said in the team room with the bot"}


def test_leaving_the_role_takes_access_away_at_once(world):
    store, people = world
    store.update_person(people["Tess"], role="friend")
    brainaccess.clear_cache()
    got = _as(store, TESS)
    assert not got & {"team mailbox", "said in the team room with the bot"}
    # The owner, 2026-12-15: everybody reads their own correspondence with him. The team group's transcript is a
    # chat she is a member of, so it stays hers without the role; its messages to the bot in that room do not.
    assert "team group transcript" in got


def test_fails_closed(world, monkeypatch, tmp_path):
    store, _ = world
    graphmem.set_chat_lookup(lambda ids: 1 / 0)
    assert _as(store, TESS) == set() and _as(store, OUT) == set()
    graphmem.set_chat_lookup(lambda ids: {1: f"tg:{TESS}", 2: f"tg:{OUT}", 3: "owner", 4: "tg:-900"})
    # No access list on disk: no Telegram transcript reaches anyone but the owner.
    (tmp_path / "account-ledger.json").write_text("{not json")
    brainaccess.clear_cache()
    assert not _as(store, TESS) & {"team group transcript"}
    assert not _as(store, MILO) & {"milo dm transcript"}


def test_grants_and_labels():
    assert graphmem.valid_memory_grant("memory:team:cobalt")
    assert not graphmem.valid_memory_grant("memory:team:nobody")
    assert graphmem.groups_from_grants(["memory:team:cobalt"], []) == ["team:cobalt"]
    ep = graphmem.episode("tg:5", "inbound", "hi", message_id=9)["messages"][0]
    assert ep["source_description"].endswith("access chat:tg:5")
    assert mailledger.team_for("cobalt-google", "x@y") == "cobalt"
    assert mailledger.team_for("personal-google", "x@home.test") == ""
