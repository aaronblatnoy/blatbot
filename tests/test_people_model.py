"""Tests for the person-centric trust model: persons, contacts, resolution,
explicit linking, migration from the legacy trust/people/synced_people tables,
and the new console/api endpoints. No network."""

from __future__ import annotations

import json
import tempfile
import time
import os

import pytest

from inkbox_claude.gate.store import Store, role_names
from inkbox_claude.console import api as console_api


@pytest.fixture
def store():
    path = tempfile.mktemp(suffix=".db")
    s = Store(path)
    yield s
    try:
        os.remove(path)
    except OSError:
        pass


def test_one_person_several_contacts_any_resolves_to_same_role(store):
    store.set_role("partner", ["calendar", "lakeside_drive_read"], "")
    p = store.create_person(display="Sam Parker", role="partner")
    store.add_contact(p["id"], "telegram", "telegram:5550100001")
    store.add_contact(p["id"], "email", "bruno@example.com")
    store.add_contact(p["id"], "phone", "+1 (555) 010-0001")

    for handle in ("telegram:5550100001", "bruno@example.com", "5550100001", "+15550100001"):
        result = store.trust_for([handle])
        assert result["role"] == "partner"
        assert result["person"] == "Sam Parker"
        assert set(result["scopes"]) == {"calendar", "lakeside_drive_read"}


def test_two_different_people_on_one_message_grants_neither(store):
    store.set_role("ra", ["calendar"], "")
    store.set_role("rb", ["lkba_site_read"], "")
    p1 = store.create_person(display="A", role="ra")
    p2 = store.create_person(display="B", role="rb")
    store.add_contact(p1["id"], "email", "a@example.com")
    store.add_contact(p2["id"], "phone", "+15555550000")

    result = store.resolve_handles(["a@example.com", "+15555550000"])
    assert result["conflict"] is True
    assert result["role"] == ""
    assert result["scopes"] == []
    assert result["person"] == ""

    # trust_for (what the gate actually calls) must also grant nothing.
    legacy = store.trust_for(["a@example.com", "+15555550000"])
    assert legacy["scopes"] == []
    assert legacy["role"] == ""


def test_unknown_handle_grants_nothing(store):
    result = store.trust_for(["nobody@example.com"])
    assert result == {"role": "", "scopes": [], "person": ""}


def test_linking_does_not_union_permissions(store):
    store.set_role("partner", ["calendar"], "")
    store.set_role("other", ["lkba_site_write", "lakeside_social"], "")
    keep = store.create_person(display="Keep", role="partner")
    other = store.create_person(display="Other", role="other")
    store.add_contact(keep["id"], "email", "keep@example.com")
    store.add_contact(other["id"], "email", "other@example.com")

    result = store.link_people(keep["id"], other["id"])
    assert result["ok"] is True
    # The surviving person's role/scopes are untouched.
    kept = store.get_person(keep["id"])
    assert kept["role"] == "partner"
    assert store.role_scopes_for_person(keep["id"]) == ["calendar"]
    # The other person's original role is preserved in the response for review,
    # not applied to anyone.
    assert result["merged_person_was"]["role"] == "other"

    # Both handles now resolve to the keeper's permissions only.
    for handle in ("keep@example.com", "other@example.com"):
        got = store.trust_for([handle])
        assert got["role"] == "partner"
        assert got["scopes"] == ["calendar"]


def test_add_contact_already_owned_reports_conflict_without_moving(store):
    p1 = store.create_person(display="A")
    p2 = store.create_person(display="B")
    store.add_contact(p1["id"], "email", "shared@example.com")
    result = store.upsert_contact("email", "shared@example.com", person_id=p2["id"], source="manual")
    assert result["ok"] is False
    assert result["conflict"] is True
    assert result["existing_person_id"] == p1["id"]
    # Still attached to p1, not moved.
    assert store.get_contact(result["contact"]["id"])["person_id"] == p1["id"]


def test_move_contact_explicit_reassignment(store):
    p1 = store.create_person(display="A")
    store.set_role("partner", [], "")
    p2 = store.create_person(display="B", role="partner")
    added = store.add_contact(p1["id"], "email", "x@example.com")
    contact_id = added["contact"]["id"]
    store.move_contact(contact_id, p2["id"])
    assert store.get_contact(contact_id)["person_id"] == p2["id"]
    result = store.trust_for(["x@example.com"])
    assert result["person"] == "B"


def test_sync_never_moves_a_human_assigned_contact(store):
    p = store.create_person(display="Human Assigned")
    store.add_contact(p["id"], "email", "fixed@example.com", source="manual")
    # A sync pass sees the same handle again with no person_id -- must not detach it.
    store.upsert_contact("email", "fixed@example.com", person_id=None, source="sync")
    assert store.get_contact(store.find_contact("email", "fixed@example.com")["id"])["person_id"] == p["id"]


def test_sync_creates_unlinked_contact_for_new_handle(store):
    before = len(store.unlinked_contacts())
    store.upsert_contact("phone", "+15551230000", person_id=None, source="sync")
    after = store.unlinked_contacts()
    assert len(after) == before + 1
    assert any(c["value"].endswith("1230000") or "1230000" in c["value"] for c in after)


def test_sync_run_twice_is_idempotent_in_row_counts(store):
    rows = [{"key": "person@example.com", "person": "Person", "channels": ["email"], "last_seen": 1.0}]

    class FakeClient:
        def contacts(self):
            return rows

    from inkbox_claude.console import sync as console_sync
    console_sync.sync_people(store, FakeClient())
    n1 = len(store.unlinked_contacts())
    console_sync.sync_people(store, FakeClient())
    n2 = len(store.unlinked_contacts())
    assert n1 == n2 == 1


def test_migration_from_legacy_fixture_tables():
    path = tempfile.mktemp(suffix=".db")
    import sqlite3
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE trust (key TEXT PRIMARY KEY, person TEXT, role TEXT, scopes TEXT, note TEXT, updated_at REAL);
        CREATE TABLE people (person_id TEXT, key TEXT, display TEXT, updated_at REAL, PRIMARY KEY(person_id,key));
        CREATE TABLE synced_people (key TEXT PRIMARY KEY, person TEXT, channels TEXT, last_seen REAL);
    """)
    conn.execute("INSERT INTO trust VALUES ('telegram:111','Sam Parker','partner','[\"calendar\"]','',0)")
    conn.execute("INSERT INTO people VALUES ('ib1','telegram:111','Sam Parker',0)")
    conn.execute("INSERT INTO people VALUES ('ib1','bruno@example.com','Sam Parker',0)")
    conn.execute("INSERT INTO people VALUES ('ib2','someone@else.example','Someone Else',0)")
    conn.execute("INSERT INTO synced_people VALUES ('bruno@example.com','Sam Parker','[\"email\"]',5)")
    conn.execute("INSERT INTO synced_people VALUES ('neverlinked@example.com','Stranger','[\"email\"]',9)")
    conn.commit()
    conn.close()

    s = Store(path)  # migration runs in __init__
    people_rows = s.list_people()
    unlinked = s.unlinked_contacts()

    bruno = next(p for p in people_rows if p["display"] == "Sam Parker")
    assert {c["value"] for c in bruno["contacts"]} == {"111", "bruno@example.com"}
    assert bruno["role"] == "partner"

    someone = next(p for p in people_rows if p["display"] == "Someone Else")
    assert {c["value"] for c in someone["contacts"]} == {"someone@else.example"}

    assert any(c["value"] == "neverlinked@example.com" for c in unlinked)
    os.remove(path)


def test_migration_is_idempotent_rerun():
    path = tempfile.mktemp(suffix=".db")
    s1 = Store(path)
    s1.set_trust("a@example.com", person="A", role="", scopes=[], note="")
    before = len(s1.list_people())
    # Re-open the same file: migration must be a no-op the second time.
    s2 = Store(path)
    after = len(s2.list_people())
    assert before == after
    os.remove(path)


# -- console/api endpoints ---------------------------------------------------

def test_api_create_update_remove_person(store):
    created = console_api.create_person_endpoint(store, {"display": "New", "role": "", "note": ""})
    assert created["display"] == "New"
    updated = console_api.update_person_endpoint(store, {"id": created["id"], "role": "partner"})
    assert updated["role"] == "partner"
    removed = console_api.remove_person_endpoint(store, {"id": created["id"]})
    assert removed["ok"] is True
    assert store.get_person(created["id"]) is None


def test_api_add_move_remove_contact(store):
    p1 = console_api.create_person_endpoint(store, {"display": "A"})
    p2 = console_api.create_person_endpoint(store, {"display": "B"})
    added = console_api.add_contact_endpoint(store, {"person_id": p1["id"], "kind": "email", "value": "x@example.com"})
    assert added["ok"] is True
    contact_id = added["contact"]["id"]
    moved = console_api.move_contact_endpoint(store, {"contact_id": contact_id, "person_id": p2["id"]})
    assert moved["contact"]["person_id"] == p2["id"]
    removed = console_api.remove_contact_endpoint(store, {"contact_id": contact_id})
    assert removed["ok"] is True
    assert store.get_contact(contact_id) is None


def test_api_add_contact_conflict_reported(store):
    p1 = console_api.create_person_endpoint(store, {"display": "A"})
    p2 = console_api.create_person_endpoint(store, {"display": "B"})
    console_api.add_contact_endpoint(store, {"person_id": p1["id"], "kind": "email", "value": "shared@example.com"})
    result = console_api.add_contact_endpoint(store, {"person_id": p2["id"], "kind": "email", "value": "shared@example.com"})
    assert result["ok"] is False
    assert result["conflict"] is True
    assert result["existing_person_id"] == p1["id"]


def test_api_link_people(store):
    p1 = console_api.create_person_endpoint(store, {"display": "Keep", "role": "partner", "scopes": []})
    p2 = console_api.create_person_endpoint(store, {"display": "Merge", "scopes": []})
    result = console_api.link_people_endpoint(store, {"keep_id": p1["id"], "merge_id": p2["id"]})
    assert result["ok"] is True
    directory = console_api.people_directory(store)
    ids = {p["id"] for p in directory["people"]}
    assert p1["id"] in ids
    assert p2["id"] not in ids


def test_api_people_directory_shape(store):
    p = console_api.create_person_endpoint(store, {"display": "A"})
    console_api.add_contact_endpoint(store, {"person_id": p["id"], "kind": "email", "value": "a@example.com"})
    store.upsert_contact("phone", "+15550000000", person_id=None, source="sync")
    directory = console_api.people_directory(store)
    assert any(person["id"] == p["id"] for person in directory["people"])
    assert any(c["value"].endswith("0000000") for c in directory["unlinked"])


def test_api_validation_errors(store):
    with pytest.raises(console_api.ValidationError):
        console_api.add_contact_endpoint(store, {"person_id": "nope", "kind": "bogus", "value": "x"})
    with pytest.raises(console_api.ValidationError):
        console_api.update_person_endpoint(store, {"id": "nope", "display": "x"})
    with pytest.raises(console_api.ValidationError):
        console_api.link_people_endpoint(store, {"keep_id": "nope", "merge_id": "alsonope"})


def test_permissions_never_resolve_from_a_name_or_across_kinds(tmp_path):
    from inkbox_claude.gate.store import Store
    store = Store(str(tmp_path / "gate.db"))
    store.set_role("board", ["calendar"])
    person = store.create_person(display="Pat Example", role="board")
    pid = person["id"]
    store.add_contact(pid, "telegram", "5550100001")
    store.add_contact(pid, "name", "Pat Example")
    store.add_contact(pid, "email", "pat@example.com")
    # the stamped Telegram id resolves; the same digits arriving as a phone number do not
    assert store.trust_for(["telegram:5550100001"])["role"] == "board"
    assert store.trust_for(["+1 (651) 555-0197"])["role"] == ""
    assert store.trust_for(["5550100001"])["role"] == ""
    # a display name is typed by the sender and proves nothing
    assert store.trust_for(["Pat Example"])["role"] == ""
    assert store.trust_for(["pat@example.com", "Pat Example"])["role"] == "board"


def test_migration_groups_two_trust_rows_sharing_a_display_name_into_one_person():
    """The exact live shape this was built for: Sam Parker had two OLD one-row-per-
    handle trust rows (phone, telegram), same display name, same comma-joined roles.
    The migration must fold them into ONE person with both contacts and both roles,
    not two persons who happen to share a name."""
    path = tempfile.mktemp(suffix=".db")
    import sqlite3
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE trust (key TEXT PRIMARY KEY, person TEXT, role TEXT, scopes TEXT, note TEXT, updated_at REAL);
        CREATE TABLE people (person_id TEXT, key TEXT, display TEXT, updated_at REAL, PRIMARY KEY(person_id,key));
        CREATE TABLE synced_people (key TEXT PRIMARY KEY, person TEXT, channels TEXT, last_seen REAL);
        CREATE TABLE roles (name TEXT PRIMARY KEY, scopes TEXT, note TEXT, updated_at REAL);
    """)
    conn.execute(
        "INSERT INTO trust VALUES ('5550100001','Sam Parker','partner, lakeside board member','[]','',0)"
    )
    conn.execute(
        "INSERT INTO trust VALUES ('telegram:7005550001','Sam Parker','partner, lakeside board member','[]','',0)"
    )
    conn.execute("INSERT INTO roles VALUES ('partner','[\"pension_filings_read\"]','',0)")
    conn.execute("INSERT INTO roles VALUES ('lakeside board member','[]','',0)")
    conn.commit()
    conn.close()

    s = Store(path)
    people_rows = s.list_people()
    seans = [p for p in people_rows if p["display"] == "Sam Parker"]
    assert len(seans) == 1
    bruno = seans[0]
    assert {c["value"] for c in bruno["contacts"]} == {"5550100001", "7005550001"}
    assert {c["kind"] for c in bruno["contacts"]} == {"phone", "telegram"}
    assert set(bruno["role"].split(", ")) == {"partner", "lakeside board member"}

    assert s.trust_for(["5550100001"])["scopes"] == ["pension_filings_read"]
    assert s.trust_for(["telegram:7005550001"])["scopes"] == ["pension_filings_read"]

    # Idempotent re-open does not re-split or duplicate the person.
    s2 = Store(path)
    assert len([p for p in s2.list_people() if p["display"] == "Sam Parker"]) == 1
    os.remove(path)


def test_person_can_hold_several_roles_and_either_contact_resolves_them(store):
    store.set_role("partner", ["pension_filings_read"], "")
    store.set_role("lakeside board member", [], "")
    store.set_trust("5550100001", person="Sam Parker", role="partner, lakeside board member")
    pid = store.find_contact("phone", "5550100001")["person_id"]
    store.add_contact(pid, "telegram", "7005550001")

    assert store.trust_for(["5550100001"])["scopes"] == ["pension_filings_read"]
    assert store.trust_for(["telegram:7005550001"])["scopes"] == ["pension_filings_read"]
    person = store.get_person(pid)
    assert set(person["role"].split(", ")) == {"partner", "lakeside board member"}


def test_remove_one_role_leaves_the_others_and_other_contacts_alone(store):
    store.set_role("partner", ["pension_filings_read"], "")
    store.set_role("lakeside board member", [], "")
    store.set_trust("5550100001", person="Sam Parker", role="partner, lakeside board member")
    pid = store.find_contact("phone", "5550100001")["person_id"]
    store.add_contact(pid, "telegram", "7005550001")

    console_api.remove_role_member(store, {"name": "partner", "key": "telegram:7005550001"})

    person = store.get_person(pid)
    assert person["role"] == "lakeside board member"
    assert {c["value"] for c in person["contacts"]} == {"5550100001", "7005550001"}


# -- scope breakdown and per-role scope add/remove ---------------------------

def test_add_and_remove_role_scope(store):
    store.set_role("ops", ["inbox_read"], note="n")
    role = console_api.add_role_scope(store, {"name": "ops", "scope": "calendar"})
    assert set(role["scopes"]) == {"inbox_read", "calendar"}
    assert role["note"] == "n"

    role = console_api.remove_role_scope(store, {"name": "ops", "scope": "inbox_read"})
    assert role["scopes"] == ["calendar"]


def test_add_role_scope_rejects_unknown_scope_or_role(store):
    store.set_role("ops", [])
    with pytest.raises(console_api.ValidationError):
        console_api.add_role_scope(store, {"name": "ops", "scope": "not_a_real_scope"})
    with pytest.raises(console_api.ValidationError):
        console_api.add_role_scope(store, {"name": "ghost", "scope": "inbox_read"})


def test_scopes_breakdown_groups_by_system_and_shows_roles_holding_each(store):
    store.set_role("ops", ["inbox_read"])

    flat = console_api.scopes(store)
    inbox = next(s for s in flat if s["name"] == "inbox_read")
    assert inbox["read"] is True
    assert "ops" in inbox["roles"]
    assert isinstance(inbox["tools"], list) and inbox["tools"]
    assert inbox["description"]

    breakdown = console_api.scopes_breakdown(store)
    assert isinstance(breakdown, list) and breakdown
    all_names = {s["name"] for group in breakdown for s in group["scopes"]}
    assert "inbox_read" in all_names
    for group in breakdown:
        for s in group["scopes"]:
            assert s["group"] == group["system"]


def test_scopes_without_a_store_still_works_but_has_no_roles():
    flat = console_api.scopes()
    assert flat and all(s["roles"] == [] for s in flat)


def test_roles_page_and_people_list_show_bruno_once_not_twice(store):
    """The Roles page member list, its people_count, and the flat people() list must
    all show one entry for a person with two contacts -- never one row per contact."""
    store.set_role("partner", ["pension_filings_read"], "")
    store.set_role("lakeside board member", [], "")
    store.set_trust("5550100001", person="Sam Parker", role="partner, lakeside board member")
    pid = store.find_contact("phone", "5550100001")["person_id"]
    store.add_contact(pid, "telegram", "7005550001")

    roles = console_api.roles(store)
    by_name = {r["name"]: r for r in roles}
    assert by_name["partner"]["people_count"] == 1
    assert by_name["lakeside board member"]["people_count"] == 1
    assert set(by_name["partner"]["members"][0]["keys"]) == {"5550100001", "7005550001"}

    people = console_api.people(store)
    seans = [p for p in people if p.get("person") == "Sam Parker"]
    assert len(seans) == 1
    assert set(seans[0]["keys"]) == {"5550100001", "7005550001"}


def test_scopes_breakdown_carries_the_decision_tree(store):
    from inkbox_claude.gate.scopes import SCOPES, SCOPE_TREE_ALWAYS, SCOPE_TREE_LEAVES
    breakdown = {g["system"]: g for g in console_api.scopes_breakdown(store)}
    for system, always in SCOPE_TREE_ALWAYS.items():
        assert breakdown[system]["always"] == always
        leaves = breakdown[system]["leaves"]
        assert [l["name"] for l in leaves] == list(SCOPE_TREE_LEAVES[system])
        for leaf in leaves:
            assert leaf["question"] and all(name in SCOPES for name in leaf["grants"])


def test_directory_carries_the_contact_kinds_the_console_offers(store):
    kinds = console_api.people_directory(store)["contact_kinds"]
    assert [k["kind"] for k in kinds if k["addable"]] == ["email", "phone", "telegram", "telegram_username", "imessage", "other"]
    assert all(k["label"] for k in kinds)


# -- contact update -----------------------------------------------------------

def test_update_contact_changes_value_and_kind(store):
    p = store.create_person(display="Sam Parker")
    added = store.add_contact(p["id"], "email", "sam@example.com")
    contact_id = added["contact"]["id"]
    result = store.update_contact(contact_id, value="sam2@example.com")
    assert result["ok"] is True
    assert result["contact"]["id"] == contact_id
    assert result["contact"]["value"] == "sam2@example.com"
    # source and id are kept, only the fields given change.
    assert store.get_contact(contact_id)["source"] == "manual"


def test_update_contact_checks_collision_before_changing_anything(store):
    p1 = store.create_person(display="A")
    p2 = store.create_person(display="B")
    store.add_contact(p1["id"], "email", "shared@example.com")
    added2 = store.add_contact(p2["id"], "email", "other@example.com")
    contact_id = added2["contact"]["id"]
    result = store.update_contact(contact_id, value="shared@example.com")
    assert result["ok"] is False
    assert result["conflict"] is True
    assert result["existing_person_id"] == p1["id"]
    # Nothing changed: p2's contact is still "other@example.com".
    assert store.get_contact(contact_id)["value"] == "other@example.com"


def test_update_contact_endpoint_reports_existing_person_display(store):
    p1 = console_api.create_person_endpoint(store, {"display": "Taken Person"})
    p2 = console_api.create_person_endpoint(store, {"display": "B"})
    console_api.add_contact_endpoint(store, {"person_id": p1["id"], "kind": "email", "value": "shared@example.com"})
    added2 = console_api.add_contact_endpoint(
        store, {"person_id": p2["id"], "kind": "email", "value": "other@example.com"}
    )
    contact_id = added2["contact"]["id"]
    result = console_api.update_contact_endpoint(store, {"contact_id": contact_id, "value": "shared@example.com"})
    assert result["ok"] is False
    assert result["conflict"] is True
    assert result["existing_person_id"] == p1["id"]
    assert result["existing_person_display"] == "Taken Person"


def test_update_contact_endpoint_rejects_non_addable_kind(store):
    p = console_api.create_person_endpoint(store, {"display": "A"})
    added = console_api.add_contact_endpoint(store, {"person_id": p["id"], "kind": "email", "value": "a@example.com"})
    with pytest.raises(console_api.ValidationError):
        console_api.update_contact_endpoint(store, {"contact_id": added["contact"]["id"], "kind": "name"})


def test_update_contact_endpoint_rejects_empty_value(store):
    p = console_api.create_person_endpoint(store, {"display": "A"})
    added = console_api.add_contact_endpoint(store, {"person_id": p["id"], "kind": "email", "value": "a@example.com"})
    with pytest.raises(console_api.ValidationError):
        console_api.update_contact_endpoint(store, {"contact_id": added["contact"]["id"], "value": ""})


def test_add_contact_endpoint_reports_existing_person_display(store):
    p1 = console_api.create_person_endpoint(store, {"display": "Taken Person"})
    p2 = console_api.create_person_endpoint(store, {"display": "B"})
    console_api.add_contact_endpoint(store, {"person_id": p1["id"], "kind": "email", "value": "shared@example.com"})
    result = console_api.add_contact_endpoint(store, {"person_id": p2["id"], "kind": "email", "value": "shared@example.com"})
    assert result["existing_person_display"] == "Taken Person"


# -- role rename --------------------------------------------------------------

def test_rename_role_rewrites_name_on_every_person_who_holds_it(store):
    store.set_role("partner", ["calendar"], "note")
    p1 = store.create_person(display="A", role="partner")
    p2 = store.create_person(display="B", role="partner, other")
    store.set_role("other", [], "")
    row = console_api.rename_role_endpoint(store, {"name": "partner", "new_name": "ally"})
    assert row["name"] == "ally"
    assert row["scopes"] == ["calendar"]
    assert role_names(store.get_person(p1["id"])["role"]) == ["ally"]
    assert set(role_names(store.get_person(p2["id"])["role"])) == {"ally", "other"}
    assert not any(r["name"] == "partner" for r in store.roles())


def test_rename_role_refuses_existing_name(store):
    store.set_role("partner", [], "")
    store.set_role("ally", [], "")
    with pytest.raises(console_api.ValidationError):
        console_api.rename_role_endpoint(store, {"name": "partner", "new_name": "ally"})


def test_rename_role_refuses_empty_new_name(store):
    store.set_role("partner", [], "")
    with pytest.raises(console_api.ValidationError):
        console_api.rename_role_endpoint(store, {"name": "partner", "new_name": ""})


# -- role delete strips the name from holders, person delete cascades merges --

def test_delete_role_removes_name_from_every_holder(store):
    store.set_role("partner", ["calendar"], "")
    p = store.create_person(display="A", role="partner, other")
    store.set_role("other", [], "")
    console_api.delete_role(store, {"name": "partner"})
    assert role_names(store.get_person(p["id"])["role"]) == ["other"]


def test_delete_person_also_deletes_who_merged_into_them(store):
    keep = store.create_person(display="Keep", role="partner")
    store.set_role("partner", [], "")
    merged = store.create_person(display="Merged", role="other")
    store.set_role("other", [], "")
    store.link_people(keep["id"], merged["id"])
    assert store.get_person(merged["id"]) is not None  # still visible for review

    store.delete_person(keep["id"])
    assert store.get_person(keep["id"]) is None
    # The merged person does not come back to life with their old role.
    assert store.get_person(merged["id"]) is None


def test_update_person_endpoint_refuses_non_empty_scopes_for_any_person(store):
    created = console_api.create_person_endpoint(store, {"display": "New", "role": "partner", "note": ""})
    with pytest.raises(console_api.ValidationError):
        console_api.update_person_endpoint(store, {"id": created["id"], "scopes": ["web"]})
    # Refused before the store was ever touched: scopes stayed empty.
    assert store.get_person(created["id"])["scopes"] == []


def test_update_person_endpoint_refuses_granting_the_commander_role(store):
    """The store's own _guard_commander_write already refuses this (commander
    is assigned once, by the startup pin, never through an API write); this
    confirms the console endpoint surfaces that refusal as a plain
    ValidationError (not an uncaught PermissionError) rather than ever
    reaching the store with a role change that could grant it."""
    second = console_api.create_person_endpoint(store, {"display": "Someone else", "role": "", "note": ""})
    with pytest.raises(console_api.ValidationError):
        console_api.update_person_endpoint(store, {"id": second["id"], "role": "commander"})
    assert "commander" not in role_names(store.get_person(second["id"])["role"])


def test_store_itself_refuses_granting_commander_to_anyone_via_the_api(store):
    """Direct verification of the store's own guard, per the coordinator's
    request: the commander role is pinned once by the startup/verified-handle
    mechanism (ensure_commander_role/commander_person_id), never grantable
    through create_person or update_person -- even to the very first person,
    since neither call is how commander gets pinned."""
    with pytest.raises(PermissionError):
        store.create_person(display="First", role="commander")
    second = store.create_person(display="Second", role="")
    with pytest.raises(PermissionError):
        store.update_person(second["id"], role="commander")
    assert "commander" not in role_names(store.get_person(second["id"])["role"])
