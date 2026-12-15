"""Any number of team mailboxes (mailledger.mailboxes, gate/brainaccess.py): each ledger mailbox names its team,
a team may be its role's whole name with a space in it, and a team mailbox's episodes are read by the owner and
the holders of that team's role, nobody else. Every name, id and address here is invented."""

from __future__ import annotations

import asyncio
import json

import pytest

from inkbox_claude import mailledger
from inkbox_claude.console import api as console_api
from inkbox_claude.gate import brainaccess, brainreaders, graphmem
from inkbox_claude.gate.store import Store

COBALT_MAIL = "me@cobalt.test"
GARNET_MAIL = "desk@garnet.test"
GIA, TESS, OLIVE, BO = "701", "702", "703", "704"
BOXES = [{"server": "garnet-drive", "account_env": "GATE_GARNET_TEST_ACCOUNT", "team": "Garnet  Exec", "ledger": "off"}]


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setenv("GATE_COBALT_GOOGLE_ACCOUNT", COBALT_MAIL)
    monkeypatch.setenv("GATE_GARNET_TEST_ACCOUNT", GARNET_MAIL)
    monkeypatch.delenv("MAIL_LEDGER_ACCOUNTS", raising=False)
    monkeypatch.delenv("MEMORY_BACKEND", raising=False)
    monkeypatch.setattr(mailledger, "MAILBOXES", [dict(b) for b in BOXES])
    monkeypatch.setattr(brainaccess, "TEAMS", brainaccess.configured_teams(["cobalt"], BOXES))
    store = Store(str(tmp_path / "gate.db"))
    store.set_role("garnet exec", ["memory:team:garnet exec"])
    store.set_role("cobalt", ["memory:team:cobalt"])
    store.set_role("friend", ["memory:all"])
    store.set_role("garnet board", ["memory:groups"])
    people = {}
    for name, tg, role in (("Gia", GIA, "garnet exec"), ("Tess", TESS, "cobalt"),
                           ("Olive", OLIVE, "friend"), ("Bo", BO, "garnet board")):
        people[name] = store.create_person(display=name, role=role)["id"]
        store.add_contact(people[name], "telegram", tg)
        store.set_thread(f"tg:{tg}", "idle", "telegram", {"sender": f"telegram:{tg}", "conversation_kind": "direct"})
    store.set_thread("owner", "idle", "telegram", {"sender": "telegram:1", "owner": 1})
    garnet = mailledger.account_key("garnet-drive", GARNET_MAIL)
    cobalt = mailledger.account_key("cobalt-google", COBALT_MAIL)
    facts = [("from the garnet mailbox", [f"gmail-{garnet}-g1"]),
             ("from the cobalt mailbox", [f"gmail-{cobalt}-c1"]),
             ("from both mailboxes", [f"gmail-{garnet}-g2", f"gmail-{cobalt}-c2"])]
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: {"facts": [
        {"uuid": f"u{i}", "fact": f, "group_id": graphmem.SHARED_GROUP, "episodes": e} for i, (f, e) in enumerate(facts)]})
    graphmem.set_chat_lookup(lambda ids: {})
    brainaccess.clear_cache()
    brainreaders.clear_cache()
    yield store, people
    graphmem.set_chat_lookup(None)
    brainaccess.set_team_chats_lookup(None)
    brainaccess.clear_cache()
    brainreaders.clear_cache()
    store._db.close()


def _as(store, tg):
    groups = graphmem.readable_groups(store, f"tg:{tg}", is_approver=False, is_group=False, handles=[f"telegram:{tg}"])
    return {f["fact"] for f in graphmem.search("anything", "", False, max_facts=50, groups=groups)}


def test_the_teams_are_the_listed_ones_and_every_mailbox_team():
    assert brainaccess.configured_teams(["Cobalt"], BOXES) == ("cobalt", "garnet exec")
    assert brainaccess.configured_teams([], [{"team": ""}, "junk", {"team": "Rose Hall"}]) == ("rose hall",)


def test_a_team_mailbox_is_read_by_its_role_holders_only(world):
    store, _ = world
    owner = {f["fact"] for f in graphmem.search("anything", "owner", True, max_facts=50, groups=None)}
    assert owner == {"from the garnet mailbox", "from the cobalt mailbox", "from both mailboxes"}
    assert _as(store, GIA) == {"from the garnet mailbox"}
    # The other team's role, memory:all, and a role on the same club without the team grant read none of it.
    assert _as(store, TESS) == {"from the cobalt mailbox"}
    assert _as(store, OLIVE) == set()
    assert _as(store, BO) == set()


def test_the_console_shows_the_same_readers(world):
    store, people = world
    view = {f["fact"] for f in brainreaders.view_as(store, "team", "garnet exec", "anything")["facts"]}
    assert view == {"from the garnet mailbox"}
    assert {t["id"] for t in brainreaders.readers(store)["teams"]} == {"cobalt", "garnet exec"}
    who = brainreaders.who_reads_facts(store, [{"uuid": "u0", "group_id": graphmem.SHARED_GROUP,
                                                "episodes": [f"gmail-{mailledger.account_key('garnet-drive', GARNET_MAIL)}-g1"]}])
    assert who["u0"]["people"] == [people["Gia"]] and who["u0"]["teams"] == ["garnet exec"]
    assert who["u0"]["roles"] == ["garnet exec"]


def test_a_team_named_with_a_space_is_a_valid_grant(world):
    store, people = world
    for grant in ("memory:team:garnet exec", "memory:team:Garnet  Exec", " memory:team:garnet exec "):
        assert graphmem.valid_memory_grant(grant), grant
    assert not graphmem.valid_memory_grant("memory:team:garnet")
    assert console_api._scopes(["memory:team:garnet exec"]) == ["memory:team:garnet exec"]
    store.set_role("club helpers", [])
    console_api.add_role_scope(store, {"name": "club helpers", "scope": "memory:team:garnet exec"})
    assert "memory:team:garnet exec" in next(r for r in store.roles() if r["name"] == "club helpers")["scopes"]
    assert [p["id"] for p in store.team_people("Garnet Exec")] == [people["Gia"]]
    assert graphmem.groups_from_grants(["memory:team:Garnet Exec"], []) == ["team:garnet exec"]


def test_mailboxes_from_the_list_and_the_older_keys(world, monkeypatch):
    garnet = ("garnet-drive", GARNET_MAIL)
    cobalt = ("cobalt-google", COBALT_MAIL)
    # Off: labelled, not read.
    assert mailledger.accounts() == [cobalt]
    assert mailledger.team_for(*garnet) == "garnet exec" and mailledger.team_for(*cobalt) == "cobalt"
    assert mailledger.team_for("personal-google", "me@home.test") == ""
    monkeypatch.setattr(mailledger, "MAILBOXES", [dict(BOXES[0], ledger=True)])
    assert mailledger.accounts() == [garnet, cobalt]
    # The address decides before the connection does.
    assert mailledger.team_for("garnet-drive", COBALT_MAIL) == "cobalt"
    # MAIL_LEDGER_ACCOUNTS still names exactly which are read; the labels come from the list.
    monkeypatch.setenv("MAIL_LEDGER_ACCOUNTS", f"garnet-drive={GARNET_MAIL}")
    assert mailledger.accounts() == [garnet]
    # A listed mailbox with no address (its variable unset, no default) is left out.
    monkeypatch.delenv("GATE_GARNET_TEST_ACCOUNT")
    assert [m["server"] for m in mailledger.mailboxes()] == ["cobalt-google"]


class _Reader(mailledger.Reader):
    async def call(self, tool, args):
        acct = args["user_google_email"]
        if tool.endswith("search_gmail_messages"):
            return json.dumps({"messages": [{"id": "m1"}]})
        return json.dumps({"messages": [{"id": "m1", "date": "2026-12-01T10:00:00Z", "from": "x@example.org",
                                         "to": acct, "cc": "", "subject": "Hello", "body": "Hi", "attachments": []}]})


def test_a_sweep_labels_each_mailbox_with_its_team(world, monkeypatch):
    monkeypatch.setattr(mailledger, "MAILBOXES", [dict(BOXES[0], ledger="on")])
    written = []
    asyncio.run(mailledger.sweep({"accounts": {}}, _Reader(), lambda ep: written.append(ep) or True, now=10_000_000))
    labels = {m["messages"][0]["name"].split("-")[1]: m["messages"][0]["source_description"] for m in written}
    assert labels[mailledger.account_key("garnet-drive", GARNET_MAIL)].endswith("access team:garnet exec")
    assert labels[mailledger.account_key("cobalt-google", COBALT_MAIL)].endswith("access team:cobalt")


def test_an_unknown_team_label_admits_nobody(world, monkeypatch):
    store, _ = world
    monkeypatch.setattr(brainaccess, "TEAMS", ("cobalt",))
    brainaccess.clear_cache()
    assert _as(store, GIA) == set()
    assert not graphmem.valid_memory_grant("memory:team:garnet exec")
