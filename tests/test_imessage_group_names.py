"""iMessage group names read from the Mac's Messages (gate/groupnames.py): the Mac's "groups" operation, matching a
Mac chat to an Inkbox conversation by its members, the stored title, the backfill and the arriving message.
Throwaway databases and made-up 555 numbers only; nothing reaches a Mac, Inkbox or anyone."""

from __future__ import annotations

import asyncio
import types

import pytest

from inkbox_claude import gateway
from inkbox_claude.gate import groupnames, macmessages
from inkbox_claude.gate.store import Store
from tests.test_macmessages import mac, run  # noqa: F401

OWN = "+13475550100"          # the assistant's own iMessage line
OWNER = "+12125550101"        # the Mac's owner
ANN, BEN, CAL = "+16465550102", "+16465550103", "+16465550104"


def g(name, handles, me="", last=0.0, bodies=()):
    return {"name": name, "handles": handles, "me": me, "last": last, "bodies": list(bodies)}


# ---------------------------------------------------------------------------
# the Mac side
# ---------------------------------------------------------------------------

def test_mac_lists_the_groups_a_handle_is_in_with_their_names(mac):  # noqa: F811
    out = run("groups", member="(212) 555-0142")
    assert out["ok"]
    assert [x["name"] for x in out["groups"]] == ["Weekend Crew"]
    assert set(out["groups"][0]["handles"]) == {"+12125550142", "riley@example.org"}
    assert out["groups"][0]["me"] == ""                       # the fixture has no last_addressed_handle column
    assert run("groups", member="+19995550199")["groups"] == []
    assert not run("groups")["ok"]                            # a member is required


def test_groups_is_not_a_tool_operation(mac, monkeypatch):  # noqa: F811
    seen = {}
    monkeypatch.setattr(macmessages, "request", lambda op, args, **k: seen.setdefault("op", op) and {"ok": True, "text": ""})
    macmessages.report({"action": "groups", "member": OWN})
    assert seen["op"] == "chats"


# ---------------------------------------------------------------------------
# matching
# ---------------------------------------------------------------------------

def test_match_by_members_with_the_owners_handle_from_the_chat():
    groups = [g("Book Club", [ANN, BEN, OWN], me=OWNER), g("Other", [ANN, CAL, OWN], me=OWNER)]
    assert groupnames.match([ANN, BEN, OWNER], OWN, groups)["name"] == "Book Club"
    assert groupnames.match(["+1 (646) 555-0104", "6465550102", OWNER], OWN, groups)["name"] == "Other"


def test_match_when_the_owner_uses_an_email_in_that_chat():
    groups = [g("Book Club", [ANN, BEN, OWN], me="owner@example.com")]
    assert groupnames.match([ANN, BEN, OWNER], OWN, groups)["name"] == "Book Club"
    assert groupnames.match([ANN, OWNER], OWN, groups) is None


def test_no_match_without_the_assistant_in_the_chat_or_with_other_people():
    assert groupnames.match([ANN, BEN, OWNER], OWN, [g("Mine Only", [ANN, BEN], me=OWNER)]) is None
    assert groupnames.match([ANN, BEN, OWNER], OWN, [g("Bigger", [ANN, BEN, CAL, OWN], me=OWNER)]) is None
    assert groupnames.match([ANN, BEN, OWNER], "", [g("Book Club", [ANN, BEN, OWN], me=OWNER)]) is None


def test_the_most_recent_of_equal_chats_wins():
    groups = [g("Old Name", [ANN, OWN], me=OWNER, last=1.0), g("New Name", [ANN, OWN], me=OWNER, last=2.0)]
    assert groupnames.match([ANN, OWNER], OWN, groups)["name"] == "New Name"


def test_name_for_unnamed_and_unknown():
    names = groupnames.GroupNames(own_line=lambda: OWN, fetch=lambda m, w: [g("", [ANN, OWN], me=OWNER)])
    assert names.name_for([ANN, OWNER]) is None                # nothing fetched yet
    assert asyncio.run(names.refresh())
    assert names.name_for([ANN, OWNER]) == ""                  # the Mac knows it, unnamed
    assert names.name_for([BEN, OWNER]) is None


# ---------------------------------------------------------------------------
# the store
# ---------------------------------------------------------------------------

def make_store(tmp_path):
    return Store(str(tmp_path / "gate.db"))


def test_set_group_title_keeps_the_other_fields_and_the_mode(tmp_path):
    store = make_store(tmp_path)
    store.set_thread("imessage:c1", "idle", "imessage", {"conversation_kind": "group", "conversation_id": "c1", "x": 1})
    store.set_response_mode("imessage:c1", "silent")
    assert store.set_group_title("imessage:c1", "  Book   Club ")
    assert not store.set_group_title("imessage:c1", "Book Club")          # unchanged
    route = store.thread_route("imessage:c1")
    assert route["mode"] == "imessage" and route["meta"]["x"] == 1 and route["meta"]["group_title"] == "Book Club"
    assert store.get_response_mode("imessage:c1") == "silent"
    assert store.group_title("imessage:c1") == "Book Club"
    row = next(r for r in store.known_group_chats() if r["chat_id"] == "imessage:c1")
    assert row["title"] == "Book Club"
    assert store.find_group_chat_by_name("book club")["chat_id"] == "imessage:c1"
    assert store.set_group_title("imessage:c1", "")                       # renamed to nothing
    assert "group_title" not in store.thread_route("imessage:c1")["meta"]
    assert not store.set_group_title("imessage:missing", "X")             # never creates a thread
    assert store.thread_route("imessage:missing") is None


def test_console_shows_the_real_name(tmp_path):
    from inkbox_claude.console import api as console_api
    store = make_store(tmp_path)
    store.set_thread("imessage:c2", "idle", "imessage", {"conversation_kind": "group", "conversation_id": "c2"})
    store.set_group_title("imessage:c2", "Book Club")
    row = next(r for r in console_api.groups_list(store) if r["chat_id"] == "imessage:c2")
    assert row["title"] == "Book Club"


# ---------------------------------------------------------------------------
# backfill and the arriving message
# ---------------------------------------------------------------------------

def test_backfill_names_every_known_imessage_group(tmp_path):
    store = make_store(tmp_path)
    for cid in ("c1", "c2", "c3"):
        store.set_thread(f"imessage:{cid}", "idle", "imessage", {"conversation_kind": "group", "conversation_id": cid})
    store.set_thread("tg:-100", "idle", "telegram", {"conversation_kind": "group", "group_title": "TG Group"})
    members = {"c1": [ANN, BEN, OWNER], "c2": [ANN, OWNER], "c3": [CAL, OWNER]}
    mac_groups = [g("Book Club", [ANN, BEN, OWN], me=OWNER), g("", [ANN, OWN], me=OWNER)]
    names = groupnames.GroupNames(own_line=lambda: OWN, fetch=lambda m, w: mac_groups)

    async def participants_of(cid):
        return members[cid]

    assert asyncio.run(groupnames.backfill(names, store, participants_of)) == 1
    assert store.group_title("imessage:c1") == "Book Club"
    assert store.group_title("imessage:c2") == ""                          # unnamed: fallback stays
    assert store.group_title("imessage:c3") == ""                          # not on the Mac
    assert store.group_title("tg:-100") == "TG Group"
    mac_groups[0] = g("Reading Group", [ANN, BEN, OWN], me=OWNER)           # renamed
    assert asyncio.run(groupnames.backfill(names, store, participants_of)) == 1
    assert store.group_title("imessage:c1") == "Reading Group"


def test_backfill_does_nothing_when_the_mac_cannot_answer(tmp_path):
    store = make_store(tmp_path)
    store.set_thread("imessage:c1", "idle", "imessage", {"conversation_kind": "group", "group_title": "Kept"})
    names = groupnames.GroupNames(own_line=lambda: OWN, fetch=lambda m, w: None)

    async def participants_of(cid):
        raise AssertionError("Inkbox is not asked when the Mac has no list")

    assert asyncio.run(groupnames.backfill(names, store, participants_of)) == 0
    assert store.group_title("imessage:c1") == "Kept"


def _gateway(store, names):
    gw = gateway.InkboxGateway.__new__(gateway.InkboxGateway)
    gw.sessions = types.SimpleNamespace(store=store)
    gw._group_names = names
    return gw


def test_arriving_message_gets_the_name_and_stores_it(tmp_path):
    store = make_store(tmp_path)
    store.set_thread("imessage:c1", "idle", "imessage", {"conversation_kind": "group"})
    names = groupnames.GroupNames(own_line=lambda: OWN, fetch=lambda m, w: [g("Book Club", [ANN, BEN, OWN], me=OWNER)])
    gw = _gateway(store, names)
    title = asyncio.run(gw._imessage_group_title("imessage:c1", "c1", [ANN, BEN, OWNER], {}, None))
    assert title == "Book Club" and store.group_title("imessage:c1") == "Book Club"


def test_arriving_message_keeps_the_stored_name_when_the_mac_is_away(tmp_path):
    store = make_store(tmp_path)
    store.set_thread("imessage:c1", "idle", "imessage", {"conversation_kind": "group", "group_title": "Book Club"})
    gw = _gateway(store, groupnames.GroupNames(own_line=lambda: OWN, fetch=lambda m, w: None))
    assert asyncio.run(gw._imessage_group_title("imessage:c1", "c1", [ANN, BEN, OWNER], {})) == "Book Club"


def test_off_where_the_mac_link_is_off(tmp_path, monkeypatch):
    monkeypatch.delenv("MAC_MESSAGES_ENABLED", raising=False)
    store = make_store(tmp_path)
    store.set_thread("imessage:c1", "idle", "imessage", {"conversation_kind": "group"})
    gw = _gateway(store, None)
    assert gw._imessage_group_names() is None
    assert asyncio.run(gw._imessage_group_title("imessage:c1", "c1", [ANN, OWNER], {})) == ""
    assert asyncio.run(gw._imessage_group_title("imessage:c1", "c1", [ANN, OWNER], {"group_name": "From Inkbox"})) == "From Inkbox"


# ---------------------------------------------------------------------------
# the two seats: owner handles, short Mac member lists, matching on messages
# ---------------------------------------------------------------------------

DAN = "+16465550105"


def test_mac_adds_writers_owner_handles_and_message_fingerprints(mac, tmp_path):  # noqa: F811
    import sqlite3
    db = sqlite3.connect(tmp_path / "chat.db")
    db.execute("ALTER TABLE chat ADD COLUMN last_addressed_handle TEXT")
    db.execute("ALTER TABLE chat ADD COLUMN account_login TEXT")
    db.execute("UPDATE chat SET last_addressed_handle = ?, account_login = 'E:owner@example.com' WHERE ROWID = 3", (OWNER,))
    # someone missing from the chat's member list who wrote in it
    db.execute("INSERT INTO message(ROWID, guid, text, handle_id, service, date, is_from_me, cache_has_attachments, "
               "associated_message_type) VALUES (99, 'm99', 'running late', 6, 'iMessage', 1, 0, 0, 0)")
    db.execute("INSERT INTO chat_message_join VALUES (3, 99, 1)")
    db.commit()
    db.close()
    out = run("groups", member="+12125550142")
    grp = out["groups"][0]
    assert "+19175550101" in grp["handles"]                              # the writer is counted as a member
    assert grp["me"] == OWNER
    assert set(out["owner"]) == {OWNER, "owner@example.com"}
    assert macmessages.body_hash("Who is bringing  snacks\nfor dinner?") in grp["bodies"]
    assert "Who is bringing" not in str(out["groups"])                      # fingerprints only, no words


def test_owner_handles_are_removed_from_both_sides():
    groups = [g("Book Club", [ANN, BEN, CAL, OWN])]                           # no handle recorded for the owner
    assert groupnames.match([ANN, BEN, CAL, OWNER], OWN, groups, owner=[OWNER, "owner@example.com"])["name"] == "Book Club"
    assert groupnames.match([ANN, BEN, OWNER], OWN, groups, owner=[OWNER]) is None


def test_a_short_mac_member_list_matches_on_the_newest_messages():
    h = [macmessages.body_hash(t) for t in ("see you at 7", "who has the slides", "running late")]
    groups = [g("Book Club", [ANN, BEN, OWN], bodies=h), g("Other", [ANN, CAL, OWN], bodies=["x"])]
    want = [ANN, BEN, CAL, DAN, OWNER]                                        # two members missing on the Mac
    assert groupnames.match(want, OWN, groups, owner=[OWNER]) is None
    assert groupnames.match(want, OWN, groups, owner=[OWNER], bodies=set(h[:2]))["name"] == "Book Club"
    assert groupnames.match(want, OWN, groups, owner=[OWNER], bodies={h[0]}) is None   # one message is not enough


def test_messages_settle_two_chats_one_member_short():
    h = [macmessages.body_hash(t) for t in ("a", "b")]
    groups = [g("Right", [ANN, BEN, OWN], bodies=h), g("Wrong", [ANN, CAL, OWN])]
    want = [ANN, BEN, CAL, OWNER]
    assert groupnames.match(want, OWN, groups, owner=[OWNER]) is None         # ambiguous on members
    assert groupnames.match(want, OWN, groups, owner=[OWNER], bodies=set(h))["name"] == "Right"


def test_stored_bodies_strip_the_group_prompt(tmp_path):
    store = make_store(tmp_path)
    store.set_thread("imessage:c1", "idle", "imessage", {"conversation_kind": "group"})
    store.add_message("imessage:c1", "inbound",
                      f"[inkbox:group_imessage conversation_id=c1 from={ANN} reply_mode=conversation_id]\n"
                      "Group iMessage response policy: ...\nIf no visible reply is warranted, return exactly [SILENT].\n"
                      "see you   at 7", "imessage")
    store.add_message("imessage:c1", "outbound", "not counted", "imessage")
    assert groupnames.stored_bodies(store, "imessage:c1") == {macmessages.body_hash("see you at 7")}


def test_arriving_message_matches_on_its_own_words(tmp_path):
    store = make_store(tmp_path)
    store.set_thread("imessage:c1", "idle", "imessage", {"conversation_kind": "group"})
    store.add_message("imessage:c1", "inbound", "[SILENT].\nwho has the slides", "imessage")
    h = [macmessages.body_hash(t) for t in ("who has the slides", "running late")]
    names = groupnames.GroupNames(own_line=lambda: OWN,
                                  fetch=lambda m, w: {"groups": [g("Book Club", [ANN, OWN], bodies=h)], "owner": [OWNER]})
    gw = _gateway(store, names)
    title = asyncio.run(gw._imessage_group_title("imessage:c1", "c1", [ANN, BEN, CAL, OWNER], {}, text="running late"))
    assert title == "Book Club" and store.group_title("imessage:c1") == "Book Club"
