"""Emails and Telegram ids on the right person (gate/personkeys.py). Invented people and keys only;
no network, no Mac, no Telegram."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile

import pytest

from inkbox_claude import mailledger
from inkbox_claude.console import api
from inkbox_claude.gate import contactnames, personkeys, tgread
from inkbox_claude.gate.store import Store


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    path = tempfile.mktemp(suffix=".db")
    s = Store(path)
    yield s
    try:
        os.remove(path)
    except OSError:
        pass


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def indexed(store, name, *handles, place="Telegram DM"):
    res = store.index_person(display=name, handles=list(handles), met_in=place)
    return res["person"]["id"]


def keys_of(store, pid):
    return {(c["kind"], c["value"]) for c in store.get_person(pid)["contacts"]}


def live_ids(store):
    return {p["id"] for p in store.list_people()}


# -- one test per source -----------------------------------------------------------------------

def test_telegram_account_user_whose_phone_is_on_a_person_gives_them_the_id_and_username(store):
    pid = indexed(store, "Stan", ("phone", "9175550186"), place="iMessage")
    store.note_telegram_identity("5550100001", username="stanp", name="Stan P", phone="19175550186",
                                 source="account")
    res = personkeys.sync(store, personkeys.source_claims(store, mail=[]))
    assert res["gained"]["telegram"]["telegram"] == 1
    got = keys_of(store, pid)
    assert ("telegram", "5550100001") in got and ("telegram_username", "@stanp") in got
    assert ("phone", "19175550186") not in got and len([k for k in got if k[0] == "phone"]) == 1


def test_bot_inbound_id_goes_on_the_person_holding_its_username(store):
    pid = store.create_person(display="Lee Park")["id"]
    store.add_contact(pid, "telegram_username", "@leepark")
    store.note_telegram_identity("5550100002", username="LeePark", name="Lee", source="inbound")
    res = personkeys.sync(store, personkeys.source_claims(store, mail=[]))
    assert res["gained"]["inbound"]["telegram"] == 1
    assert ("telegram", "5550100002") in keys_of(store, pid)


def test_apple_contacts_card_with_an_email_and_a_known_phone_puts_the_email_on_that_person(store):
    pid = indexed(store, "Bruno", ("phone", "9175550186"), place="iMessage")
    asked = []

    def ask(handles):
        asked.append(handles)
        return [{"name": "Bruno Fairley", "handles": ["+19175550186", "bruno@example.com"]}]

    res = run(contactnames.lookup(store, ask=ask, mail=[{"address": "bruno@example.com", "name": ""}]))
    assert res["ok"] and res["keys_added"] == 1
    assert "bruno@example.com" in asked[0]
    assert ("email", "bruno@example.com") in keys_of(store, pid)


def test_apple_contacts_card_gives_a_telegram_user_the_person_with_the_cards_email(store):
    pid = indexed(store, "Dana", ("email", "dana@example.com"), place="email")
    store.note_telegram_identity("5550100003", username="", name="D", phone="16465550101", source="account")
    run(contactnames.lookup(store, mail=[], ask=lambda h: [
        {"name": "Dana Rowe", "handles": ["+16465550101", "dana@example.com"]}]))
    assert ("telegram", "5550100003") in keys_of(store, pid)


def test_mail_correspondents_are_kept_and_an_address_alone_never_lands_on_a_person(store):
    state = {}
    n = mailledger.note_correspondents(state, {
        "from": '"Dana Rowe" <Dana@Example.com>', "to": "owner@cobalt.example, noreply@service.example",
        "cc": "Rowan Lake <rowan@example.org>", "subject": "Plan"}, own="owner@cobalt.example", at=10.0)
    assert n == 2
    rows = {r["address"]: r["name"] for r in mailledger.correspondents(state)}
    assert rows == {"dana@example.com": "Dana Rowe", "rowan@example.org": "Rowan Lake"}
    assert mailledger.note_correspondents(state, {"from": "x@example.org", "subject": "patient chart"}) == 0
    pid = indexed(store, "Dana Rowe", ("phone", "9175550186"), place="iMessage")
    res = personkeys.sync(store, personkeys.claims_from_mail(mailledger.correspondents(state)))
    assert res["attached"] == 0 and ("email", "dana@example.com") not in keys_of(store, pid)
    items = store.review_items()
    assert len(items) == 1 and items[0]["kind"] == "name" and items[0]["keys"] == ["email:dana@example.com"]


def test_telegram_account_users_are_read_through_the_transport(store):
    class Fake(tgread.Transport):
        async def users(self, limit):
            return [{"id": 5550100004, "username": "kim", "phone": "", "name": " Kim  Lo "}, {"id": "bot?"}]
    tgread.set_transport(Fake())
    try:
        assert run(tgread.account_users()) == [{"id": "5550100004", "username": "kim", "phone": "", "name": "Kim Lo"}]
    finally:
        tgread.set_transport(None)


# -- the rules ---------------------------------------------------------------------------------

def test_a_name_alone_never_links_and_goes_to_review(store):
    a = indexed(store, "Sam", ("phone", "9175550186"), place="iMessage")
    b = indexed(store, "Sam Lee", ("email", "sam@example.com"), place="email")
    store.note_telegram_identity("5550100005", username="samlee", name="Sam Lee", source="account")
    personkeys.sync(store, personkeys.source_claims(store, mail=[]))
    assert {a, b} <= live_ids(store)
    assert all(k[0] not in ("telegram", "telegram_username") for p in (a, b) for k in keys_of(store, p))
    kinds = sorted((i["kind"], len(i["people"]), bool(i["keys"])) for i in store.review_items())
    assert ("name", 2, False) in kinds and ("name", 1, True) in kinds


def test_a_key_on_someone_with_more_access_is_never_moved_and_goes_to_review(store):
    store.set_role("cobalt board", ["cobalt_read"])
    a = indexed(store, "Ann", ("phone", "9175550186"), place="iMessage")
    b = indexed(store, "Ann B", ("telegram", "5550100006"))
    store.update_person(b, role="cobalt board")
    store.note_telegram_identity("5550100006", username="annb", phone="19175550186", source="account")
    res = personkeys.sync(store, personkeys.source_claims(store, mail=[]))
    assert res["linked"] == 0 and res["conflicts"] == 1
    assert ("telegram", "5550100006") in keys_of(store, b) and ("telegram", "5550100006") not in keys_of(store, a)
    assert store.resolve_handles(["9175550186"])["scopes"] == []
    conflict = [i for i in store.review_items() if i["kind"] == "conflict"]
    assert len(conflict) == 1 and {p["id"] for p in conflict[0]["people"]} == {a, b}


def test_two_records_proven_one_person_are_linked_recorded_and_undoable(store):
    a = indexed(store, "Ann", ("phone", "9175550186"), place="iMessage")
    b = indexed(store, "annb", ("telegram", "5550100007"))
    store.note_telegram_identity("5550100007", username="annb", phone="19175550186", source="account")
    res = personkeys.sync(store, personkeys.source_claims(store, mail=[]))
    assert res["linked"] == 1
    kept = a if a in live_ids(store) else b
    assert {("telegram", "5550100007"), ("telegram_username", "@annb")} <= keys_of(store, kept)
    link = store._db.execute("SELECT reason FROM person_links").fetchone()
    assert link["reason"] == "identity:telegram"
    store.unlink_person(b if kept == a else a)
    assert {a, b} <= live_ids(store)


def test_the_owner_is_never_touched(store):
    store.set_approver_handles(phone="9175550001")
    me = store.create_person(display="Robin")
    store.add_contact(me["id"], "phone", "9175550001")
    store.note_telegram_identity("5550100008", username="robin", phone="19175550001", source="account")
    res = personkeys.sync(store, personkeys.source_claims(store, mail=[]))
    assert res["attached"] == 0 and ("telegram", "5550100008") not in keys_of(store, me["id"])


def test_filling_in_keys_is_not_a_people_text(store):
    pid = indexed(store, "Stan", ("phone", "9175550186"), place="iMessage")
    for person, _ in store.people_to_announce():
        store.mark_person_told(person["id"], person)
    store.note_telegram_identity("5550100009", username="stanp", phone="19175550186", source="account")
    personkeys.sync(store, personkeys.source_claims(store, mail=[]))
    assert ("telegram", "5550100009") in keys_of(store, pid)
    assert store.people_to_announce() == []


def test_running_again_changes_nothing(store):
    pid = indexed(store, "Stan", ("phone", "9175550186"), place="iMessage")
    indexed(store, "Stan Park", ("email", "stan@example.com"), place="email")
    store.note_telegram_identity("5550100010", username="stanp", phone="19175550186", source="account")
    mail = [{"address": "stan.p@example.org", "name": "Stan Park"}]
    first = personkeys.sync(store, personkeys.source_claims(store, mail=mail))
    snapshot = (sorted(keys_of(store, pid)), [i["id"] for i in store.review_items()])
    second = personkeys.sync(store, personkeys.source_claims(store, mail=mail))
    assert first["attached"] == 2 and first["review"] >= 1
    assert second["attached"] == 0 and second["linked"] == 0 and second["review"] == 0
    assert (sorted(keys_of(store, pid)), [i["id"] for i in store.review_items()]) == snapshot


# -- the review list on the console ------------------------------------------------------------

def test_link_on_a_name_pair_links_them_keeping_the_one_with_access(store):
    store.set_role("cobalt board", ["cobalt_read"])
    a = indexed(store, "Sam", ("phone", "9175550186"), place="iMessage")
    b = indexed(store, "Sam Lee", ("email", "sam@example.com"), place="email")
    store.update_person(b, role="cobalt board")
    personkeys.sync(store, [])
    item = next(i for i in api.people_review(store)["items"] if len(i["people"]) == 2)
    out = api.people_review_link(store, {"id": item["id"]})
    assert out["kept"] == b and a not in live_ids(store)
    assert store.resolve_handles(["9175550186"])["scopes"] == ["cobalt_read"]
    assert store._db.execute("SELECT reason FROM person_links").fetchone()["reason"] == "review"
    assert api.people_review(store)["count"] == 0


def test_link_on_a_key_item_adds_the_key_and_dismiss_keeps_it_away(store):
    pid = indexed(store, "Dana Rowe", ("phone", "9175550186"), place="iMessage")
    mail = [{"address": "dana@example.com", "name": "Dana Rowe"}, {"address": "d.r@example.org", "name": "Dana Rowe"}]
    personkeys.sync(store, personkeys.claims_from_mail(mail))
    items = api.people_review(store)["items"]
    assert len(items) == 2
    first, second = sorted(items, key=lambda i: i["keys"][0])
    assert api.people_review_link(store, {"id": first["id"]})["ok"]
    assert ("email", "d.r@example.org") in keys_of(store, pid)
    assert api.people_review_dismiss(store, {"id": second["id"]})["ok"]
    personkeys.sync(store, personkeys.claims_from_mail(mail))
    assert api.people_review(store)["count"] == 0
