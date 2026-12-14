"""A person holds no permissions of their own: only their roles do, read at every tool call."""

from __future__ import annotations

import json
import os
import tempfile
from types import SimpleNamespace

import pytest

from inkbox_claude.console import api as console_api
from inkbox_claude.gate import accesscmd, permhook
from inkbox_claude.gate.store import Store


@pytest.fixture
def store():
    path = tempfile.mktemp(suffix=".db")
    s = Store(path)
    yield s
    try:
        os.remove(path)
    except OSError:
        pass


def raw_direct(store, pid, scopes):
    """The old per-person column, written the way an old database holds it."""
    store._db.execute("UPDATE persons SET scopes=? WHERE id=?", (json.dumps(scopes), pid))
    store._db.commit()


def test_no_path_gives_a_person_scopes_directly(store):
    p = store.create_person(display="A")
    with pytest.raises(ValueError):
        store.update_person(p["id"], scopes=["calendar"])
    with pytest.raises(ValueError):
        store.create_person(display="B", scopes=["calendar"])
    with pytest.raises(ValueError):
        store.set_trust("a@example.com", person="A", scopes=["calendar"])
    with pytest.raises(console_api.ValidationError):
        console_api.update_person_endpoint(store, {"id": p["id"], "scopes": ["calendar"]})
    with pytest.raises(console_api.ValidationError):
        console_api.create_person_endpoint(store, {"display": "C", "scopes": ["calendar"]})
    with pytest.raises(console_api.ValidationError):
        console_api.upsert_person(store, {"key": "x@example.com", "scopes": ["calendar"]})


def test_the_old_direct_column_is_never_read(store):
    store.set_role("partner", ["lakeside_drive_read"])
    p = store.create_person(display="A", role="partner")
    store.add_contact(p["id"], "email", "a@example.com")
    raw_direct(store, p["id"], ["calendar", "memory:topic:riverton_derm"])
    got = store.resolve_handles(["a@example.com"])
    assert got["scopes"] == ["lakeside_drive_read"] and got["memory"] == []
    assert store.get_person(p["id"])["scopes"] == []
    assert store.trusted()[0]["scopes"] == []


def test_everyone_has_at_least_one_role_and_a_new_person_gets_the_lowest(store):
    assert store.DEFAULT_ROLE == "general"
    assert [r for r in store.roles() if r["name"] == "general"][0]["scopes"] == []
    assert store.create_person(display="A")["role"] == "general"
    assert store.index_person(display="Lee", handles=[("email", "lee@example.com")],
                              met_in="email")["person"]["role"] == "general"
    store.set_trust("b@example.com", person="B")
    assert store.find_contact("email", "b@example.com")
    pid = store.find_contact("email", "b@example.com")["person_id"]
    assert store.get_person(pid)["role"] == "general"


def test_taking_a_persons_last_role_leaves_the_lowest_one(store):
    store.set_role("partner", ["calendar"])
    p = store.create_person(display="A", role="partner")
    out = store.update_person(p["id"], role="")
    assert out["role"] == "general"
    p2 = store.create_person(display="B", role="partner")
    store.drop_role("partner")
    assert store.get_person(p2["id"])["role"] == "general"


def test_chat_grants_make_a_role_not_a_direct_grant(store):
    p = store.create_person(display="Teo")
    store.add_contact(p["id"], "email", "teo@example.com")
    line = accesscmd.change_abilities(store, "Teo", "", True, scopes=["calendar"])
    person = store.get_person(p["id"])
    assert person["scopes"] == []
    assert any("calendar" in r["scopes"] for r in store.roles() if r["name"] in person["role"])
    assert store.resolve_handles(["teo@example.com"])["scopes"] == ["calendar"]
    # the same grant for someone else reuses the role that already says exactly that
    q = store.create_person(display="Ana")
    accesscmd.change_abilities(store, "Ana", "", True, scopes=["calendar"])
    assert store.get_person(q["id"])["role"] == person["role"]
    accesscmd.change_abilities(store, "Teo", "", False, scopes=["calendar"])
    assert store.resolve_handles(["teo@example.com"])["scopes"] == []


# -- the migration -----------------------------------------------------------------------------

def test_direct_grants_move_into_roles_without_changing_anyones_access(store, tmp_path):
    store.set_role("cobalt", ["memory:team:cobalt"])
    store.set_role("partner", ["calendar"])
    a = store.create_person(display="A", role="general")
    b = store.create_person(display="B", role="partner")
    c = store.create_person(display="C", role="partner")
    d = store.create_person(display="D")
    for pid, mail in ((a["id"], "a@x.example"), (b["id"], "b@x.example"), (c["id"], "c@x.example"), (d["id"], "d@x.example")):
        store.add_contact(pid, "email", mail)
    raw_direct(store, a["id"], ["memory:topic:riverton_derm"])
    raw_direct(store, b["id"], ["lakeside_drive_read", "calendar"])
    raw_direct(store, c["id"], ["memory:team:cobalt"])          # exactly what an existing role grants
    store._db.execute("UPDATE persons SET role='' WHERE id=?", (d["id"],))
    store._db.commit()

    def old_access(pid):
        row = store._db.execute("SELECT role, scopes FROM persons WHERE id=?", (pid,)).fetchone()
        roles = {r["name"]: r["scopes"] for r in store.roles()}
        out = set(json.loads(row["scopes"]))
        for n in [x.strip() for x in row["role"].split(",") if x.strip()]:
            out |= set(roles.get(n, []))
        return sorted(out)

    before = {pid: old_access(pid) for pid in (a["id"], b["id"], c["id"], d["id"])}
    res = store.migrate_direct_scopes(str(tmp_path / "backups"))
    after = store.access_snapshot()
    for pid, scopes in before.items():
        assert after[pid] == scopes, pid
    assert {m["person_id"] for m in res["moved"]} == {a["id"], b["id"], c["id"]}
    assert os.path.exists(res["backup"])
    dump = json.load(open(res["backup"]))
    assert {"persons", "contacts", "roles", "trust"} <= set(dump)
    assert all(store._db.execute("SELECT scopes FROM persons WHERE id=?", (x["id"],)).fetchone()[0] == "[]"
               for x in (a, b, c, d))
    names = {r["name"]: r["scopes"] for r in store.roles()}
    assert names["riverton derm memory"] == ["memory:topic:riverton_derm"]      # a clearly named new role
    assert "cobalt" in store.get_person(c["id"])["role"]                        # mapped to the exact existing one
    assert store.get_person(d["id"])["role"] == "general"
    assert store.migrate_direct_scopes(str(tmp_path / "backups"))["moved"] == []       # idempotent


# -- enforced when a tool is called ------------------------------------------------------------

def request(store, scopes, role_run, handles, sender="telegram:111", **status):
    return SimpleNamespace(id=1, sender=sender, scopes=scopes, schedule_id=None,
                           status={"role_run": role_run, "role_handles": handles, **status})


TOOL = "mcp__cobalt__crm_search_funds"


def tool_scope():
    from inkbox_claude.gate.scopes import SCOPES
    for name, spec in SCOPES.items():
        if spec.get("tools") and not name.startswith(("vault", "memory")):
            return name, spec["tools"][0]
    raise AssertionError("no scope with tools")


def test_a_role_changed_after_routing_stops_the_next_tool_call(store):
    scope, tool = tool_scope()
    store.set_role("helper", [scope])
    p = store.create_person(display="A", role="helper")
    store.add_contact(p["id"], "telegram", "telegram:111")
    mgr = SimpleNamespace(store=store)
    req = request(store, [scope], [scope], ["telegram:111"])
    assert permhook.role_refusal(req, tool, mgr, False) == ""
    store.update_person(p["id"], role="general")                      # Robin takes the role away mid-run
    assert "no longer allow" in permhook.role_refusal(req, tool, mgr, False)
    decision, reason, kind = permhook.decide(req, tool, {}, {tool}, from_owner=False, protected=[], manager=mgr,
                                             confirm_sends=False, owner_handle=lambda *a: False)
    assert (decision, kind) == ("deny", "role")


def test_what_robin_added_for_the_task_is_not_rejudged_and_the_owner_is_never_blocked(store):
    scope, tool = tool_scope()
    p = store.create_person(display="A")
    store.add_contact(p["id"], "telegram", "telegram:111")
    mgr = SimpleNamespace(store=store)
    req = request(store, [scope], [], ["telegram:111"])               # role_run empty: Robin approved it
    assert permhook.role_refusal(req, tool, mgr, False) == ""
    req = request(store, [scope], [scope], ["telegram:111"])
    assert permhook.role_refusal(req, tool, mgr, True) == ""          # the owner


def test_in_a_group_the_asker_is_judged_by_their_own_role_never_the_group(store):
    scope, tool = tool_scope()
    store.set_role("helper", [scope])
    allowed = store.create_person(display="A", role="helper")
    plain = store.create_person(display="B")
    store.add_contact(allowed["id"], "telegram", "telegram:111")
    store.add_contact(plain["id"], "telegram", "telegram:222")
    mgr = SimpleNamespace(store=store)
    # the same group, two different askers
    ok = request(store, [scope], [scope], ["telegram:111"], sender="telegram:111")
    no = request(store, [scope], [scope], ["telegram:222"], sender="telegram:222")
    assert permhook.role_refusal(ok, tool, mgr, False) == ""
    assert permhook.role_refusal(no, tool, mgr, False) != ""
    assert store.resolve_handles(["telegram:222"])["scopes"] == []
