"""Names from Apple Contacts: matching, precedence, linking, refresh. No network, no real Mac."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import tempfile
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import contactnames, macmessages
from inkbox_claude.gate.store import Store


@pytest.fixture(autouse=True)
def no_mail_of_this_machine(monkeypatch):
    # The correspondents this machine's own mail ledger holds are never part of a test.
    from inkbox_claude.gate import personkeys
    monkeypatch.setattr(personkeys, "mail_rows", lambda: [])


@pytest.fixture
def store():
    path = tempfile.mktemp(suffix=".db")
    s = Store(path)
    yield s
    try:
        os.remove(path)
    except OSError:
        pass


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def make_address_book(tmp_path, cards):
    """cards: [(first, last, [phones], [emails], extras)] -> a Contacts database file."""
    d = tmp_path / "Sources" / "A"
    d.mkdir(parents=True)
    db = sqlite3.connect(d / "AddressBook-v22.abcddb")
    db.executescript(
        "CREATE TABLE ZABCDRECORD (Z_PK INTEGER PRIMARY KEY, ZFIRSTNAME TEXT, ZLASTNAME TEXT, ZORGANIZATION TEXT,"
        " ZNICKNAME TEXT, ZNOTE TEXT);"
        "CREATE TABLE ZABCDPHONENUMBER (ZOWNER INTEGER, ZFULLNUMBER TEXT);"
        "CREATE TABLE ZABCDEMAILADDRESS (ZOWNER INTEGER, ZADDRESS TEXT);")
    for i, (first, last, phones, emails) in enumerate(cards, 1):
        db.execute("INSERT INTO ZABCDRECORD VALUES (?,?,?,?,?,?)", (i, first, last, None, None, "a private note"))
        for p in phones:
            db.execute("INSERT INTO ZABCDPHONENUMBER VALUES (?,?)", (i, p))
        for e in emails:
            db.execute("INSERT INTO ZABCDEMAILADDRESS VALUES (?,?)", (i, e))
    db.commit()
    db.close()
    return str(tmp_path / "Sources" / "*" / "AddressBook-v22.abcddb")


# -- matching ---------------------------------------------------------------------------------

def test_e164_tolerates_a_missing_country_code_as_us():
    assert macmessages.e164("(917) 555-0186") == "+19175550186"
    assert macmessages.e164("9175550186") == "+19175550186"
    assert macmessages.e164("1-917-555-0186") == "+19175550186"
    assert macmessages.e164("+1 917 555 0186") == "+19175550186"
    assert macmessages.e164("+44 20 7946 0958") == "+442079460958"
    assert macmessages.e164("a@b.example") == ""
    assert macmessages.e164("12345") == ""


def test_names_match_on_normalised_phone_and_on_email_case_insensitively(tmp_path, monkeypatch):
    monkeypatch.setenv("BLATBOT_CONTACTS_GLOB", make_address_book(tmp_path, [
        ("Mia", "Rossi", ["(917) 555-0186"], ["Mia.Rossi@Example.com"]),
        ("Other", "Person", ["+1 212 555 0100"], [])]))
    res = macmessages.op_names({"handles": ["+19175550186", "mia.rossi@example.COM", "9175550000"]})
    assert res["ok"]
    assert res["matches"] == [{"name": "Mia Rossi", "handles": ["+19175550186", "mia.rossi@example.COM"]}]


def test_only_what_was_asked_about_leaves_the_address_book(tmp_path, monkeypatch):
    monkeypatch.setenv("BLATBOT_CONTACTS_GLOB", make_address_book(tmp_path, [
        ("Mia", "Rossi", ["(917) 555-0186", "(646) 555-0101"], ["mia@example.com"])]))
    res = macmessages.op_names({"handles": ["9175550186"]})
    text = json.dumps(res)
    assert "646" not in text and "mia@example.com" not in text and "private note" not in text
    assert res["matches"][0]["handles"] == ["9175550186"]


def test_a_handle_two_differently_named_contacts_own_is_not_answered(tmp_path, monkeypatch):
    monkeypatch.setenv("BLATBOT_CONTACTS_GLOB", make_address_book(tmp_path, [
        ("Ann", "One", ["917 555 0186"], []), ("Bob", "Two", ["(917) 555-0186"], [])]))
    assert macmessages.op_names({"handles": ["9175550186"]})["matches"] == []


def test_a_similar_name_alone_never_matches(tmp_path, monkeypatch):
    monkeypatch.setenv("BLATBOT_CONTACTS_GLOB", make_address_book(tmp_path, [
        ("Desmond", "Pruitt", ["212 555 0100"], [])]))
    assert macmessages.op_names({"handles": ["desmond.pruitt@elsewhere.example", "9175550199"]})["matches"] == []


def test_a_contact_that_may_concern_patient_data_is_left_out(tmp_path, monkeypatch):
    monkeypatch.setenv("BLATBOT_CONTACTS_GLOB", make_address_book(tmp_path, [
        ("Patient", "Smith", ["917 555 0186"], [])]))
    assert macmessages.op_names({"handles": ["9175550186"]})["matches"] == []


# -- the person's name -------------------------------------------------------------------------

def indexed(store, name, *handles, place="Telegram DM"):
    res = store.index_person(display=name, handles=list(handles), met_in=place)
    return res["person"]["id"]


def test_the_contacts_name_replaces_the_platform_name_and_keeps_it_as_an_alternate(store):
    pid = indexed(store, "SP", ("phone", "9175550186"))
    out = store.apply_contact_name(pid, "Bruno Fairley", ["+19175550186"], at=100.0)
    p = store.get_person(pid)
    assert out["changed"] and p["display"] == "Bruno Fairley" and p["display_source"] == "apple"
    assert p["alt_names"] == ["SP"] and p["contact_name"] == "Bruno Fairley"
    assert p["contact_handles"] == ["+19175550186"] and p["contact_matched_at"] == 100.0
    assert p["role"] == "general"          # being in Contacts never raises a role


def test_a_name_set_by_hand_wins_and_the_contacts_name_is_an_alternate(store):
    pid = indexed(store, "SP", ("phone", "9175550186"))
    store.update_person(pid, display="Bruno P")
    store.apply_contact_name(pid, "Bruno Fairley", ["+19175550186"])
    p = store.get_person(pid)
    assert p["display"] == "Bruno P" and p["display_source"] == "hand"
    assert "Bruno Fairley" in p["alt_names"] and p["contact_name"] == "Bruno Fairley"


def test_a_hand_rename_after_a_contacts_name_wins_from_then_on(store):
    pid = indexed(store, "SP", ("phone", "9175550186"))
    store.apply_contact_name(pid, "Bruno Fairley", ["+19175550186"])
    store.update_person(pid, display="Bruno")
    store.apply_contact_name(pid, "Bruno Fairley", ["+19175550186"])
    p = store.get_person(pid)
    assert p["display"] == "Bruno" and set(p["alt_names"]) >= {"SP", "Bruno Fairley"}


def test_a_contacts_rename_is_not_news_to_the_owner(store):
    pid = indexed(store, "SP", ("phone", "9175550186"))
    from inkbox_claude.gate.peopleindex import told_json
    store.mark_person_told(pid, store.get_person(pid))
    store.apply_contact_name(pid, "Bruno Fairley", ["+19175550186"])
    assert store.people_to_announce() == []


def test_a_name_made_by_hand_before_indexing_is_not_replaced(store):
    p = store.create_person(display="Mom")
    store.add_contact(p["id"], "phone", "9175550186")
    store.apply_contact_name(p["id"], "Maria Rossi", ["+19175550186"])
    assert store.get_person(p["id"])["display"] == "Mom"


# -- lookups -----------------------------------------------------------------------------------

def test_lookup_names_people_from_the_handles_blatbot_has_seen(store):
    a = indexed(store, "SP", ("phone", "9175550186"))
    b = indexed(store, "lee", ("email", "lee@example.com"))
    asked = []

    def ask(handles):
        asked.append(handles)
        return [{"name": "Bruno Fairley", "handles": ["+19175550186"]},
                {"name": "Lee Park", "handles": ["lee@example.com"]}]

    res = run(contactnames.lookup(store, ask=ask))
    assert res["ok"] and res["named"] == 2
    assert asked == [["+19175550186", "lee@example.com"]]
    assert store.get_person(a)["display"] == "Bruno Fairley" and store.get_person(b)["display"] == "Lee Park"


def test_a_person_met_only_in_a_patient_chat_is_never_looked_up(store):
    indexed(store, "Pat", ("phone", "9175550186"), place="Patients (billing)")
    keep = indexed(store, "Kim", ("phone", "6465550101"))
    asked = []
    run(contactnames.lookup(store, ask=lambda h: asked.append(h) or []))
    assert asked == [["+16465550101"]]
    assert keep


def test_the_owner_is_not_looked_up(store):
    store.set_approver_handles(phone="9175550001")
    me = store.create_person(display="Robin")
    store.add_contact(me["id"], "phone", "9175550001")
    assert store.commander_person_id() == me["id"]
    asked = []
    run(contactnames.lookup(store, ask=lambda h: asked.append(h) or []))
    assert asked == []


def test_telegram_phone_is_asked_of_robins_telegram_and_matched(store):
    pid = indexed(store, "stan", ("telegram", "telegram:5550100001"))

    async def phones(ids):
        assert ids == ["5550100001"]
        return {"5550100001": "19175550186"}

    run(contactnames.lookup(store, ask=lambda h: [{"name": "Desmond Pruitt", "handles": ["+19175550186"]}],
                            telegram_phones=phones))
    p = store.get_person(pid)
    assert p["display"] == "Desmond Pruitt" and "telegram:5550100001" in p["contact_handles"] or \
        "5550100001" in json.dumps(p["contact_handles"])
    # the phone itself was not stored as a new contact
    assert all(c["kind"] != "phone" for c in p["contacts"])


def test_a_telegram_user_without_a_shown_phone_is_left_alone(store):
    pid = indexed(store, "stan", ("telegram", "telegram:5550100001"))

    async def phones(ids):
        return {}

    res = run(contactnames.lookup(store, ask=lambda h: [], telegram_phones=phones))
    assert res["asked"] == 0 and store.get_person(pid)["display"] == "stan"


def test_the_mac_being_away_changes_nothing_and_says_nothing(store):
    pid = indexed(store, "SP", ("phone", "9175550186"))
    store.apply_contact_name(pid, "Bruno Fairley", ["+19175550186"])
    res = run(contactnames.lookup(store, ask=lambda h: None))
    assert res == {"ok": False, "asked": 1, "named": 0, "linked": 0}
    assert store.get_person(pid)["display"] == "Bruno Fairley"


def test_run_once_asks_for_a_new_handle_then_waits_for_the_schedule(store):
    indexed(store, "SP", ("phone", "9175550186"))
    calls = []
    orig = contactnames._ask_mac
    contactnames._ask_mac = lambda h: calls.append(h) or []
    try:
        mgr = SimpleNamespace(store=store)
        assert run(contactnames.run_once(mgr))["ok"]
        assert run(contactnames.run_once(mgr)) is None            # nothing new, schedule not due
        indexed(store, "Lee", ("email", "lee@example.com"))
        assert run(contactnames.run_once(mgr))["ok"]               # a new handle: asked at once
        assert len(calls) == 2
    finally:
        contactnames._ask_mac = orig


def test_a_failed_pass_backs_off_fifteen_minutes(store):
    indexed(store, "SP", ("phone", "9175550186"))
    orig = contactnames._ask_mac
    contactnames._ask_mac = lambda h: None
    try:
        mgr = SimpleNamespace(store=store)
        assert run(contactnames.run_once(mgr))["ok"] is False
        assert run(contactnames.run_once(mgr)) is None
        assert contactnames.load_state(store)["retry_at"] > time.time() + 800
    finally:
        contactnames._ask_mac = orig


# -- linking -----------------------------------------------------------------------------------

def test_one_contact_owning_two_known_handles_links_them_and_it_can_be_undone(store):
    a = indexed(store, "Bruno", ("phone", "9175550186"), place="iMessage")
    b = indexed(store, "bruno.fairley", ("email", "bruno@example.com"), place="email")
    res = run(contactnames.lookup(store, ask=lambda h: [
        {"name": "Bruno Fairley", "handles": ["+19175550186", "bruno@example.com"]}]))
    assert res["linked"] == 1
    live = [p for p in store.list_people() if p["id"] in (a, b)]
    assert len(live) == 1
    kept = live[0]
    assert {c["kind"] for c in kept["contacts"]} == {"phone", "email"}
    other = b if kept["id"] == a else a
    assert store._db.execute("SELECT merged_into FROM persons WHERE id=?", (other,)).fetchone()[0] == kept["id"]
    store.unlink_person(other)
    assert len([p for p in store.list_people() if p["id"] in (a, b)]) == 2
    assert {c["kind"] for c in store.get_person(other)["contacts"]} in ({"phone"}, {"email"})


def test_two_people_with_the_same_name_are_never_linked_on_the_name(store):
    a = indexed(store, "Bruno Fairley", ("phone", "9175550186"))
    b = indexed(store, "Bruno Fairley", ("email", "bruno@example.com"), place="email")
    run(contactnames.lookup(store, ask=lambda h: [
        {"name": "Bruno Fairley", "handles": ["+19175550186"]},
        {"name": "Bruno Fairley", "handles": ["bruno@example.com"]}]))
    assert len([p for p in store.list_people() if p["id"] in (a, b)]) == 2


def test_linking_never_raises_anyones_access(store):
    store.set_role("cobalt teammate", ["cobalt_read"])
    a = indexed(store, "Bruno", ("phone", "9175550186"))
    b = indexed(store, "Bruno", ("email", "bruno@example.com"), place="email")
    store.update_person(a, role="cobalt teammate")
    res = store.link_by_contact([a, b], ["+19175550186", "bruno@example.com"])
    assert res["action"] == "skipped"
    assert store.resolve_handles(["bruno@example.com"])["scopes"] == []
    assert store.resolve_handles(["9175550186"])["scopes"] == ["cobalt_read"]
    # same roles on both: linking is fine
    store.update_person(b, role="cobalt teammate")
    assert store.link_by_contact([a, b], ["+19175550186", "bruno@example.com"])["action"] == "linked"


def test_the_owner_is_never_linked(store):
    store.set_approver_handles(phone="9175550001")
    me = store.create_person(display="Robin")
    store.add_contact(me["id"], "phone", "9175550001")
    assert store.commander_person_id() == me["id"]
    other = indexed(store, "A", ("email", "a@example.com"), place="email")
    assert store.link_by_contact([me["id"], other], ["x"])["action"] == "skipped"
