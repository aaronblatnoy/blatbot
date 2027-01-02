"""In work the owner asked for, a card appears only for a hard write. Whatever the tool table calls a read or a write
runs at once, in his own chat and in a group, before and after he said yes to something else in the same request. This
fails when any rule holds such a call. Every tool here is invented."""

from __future__ import annotations

import pytest

from inkbox_claude.gate import hosttools, permhook, scopes, toolclass, toolseed

from test_tool_annotations import DESTRUCTIVE, READ_ONLY, FakeManager, FakeStore, hints, req  # noqa: F401

SERVERS = ("crm", "mail", "sheets", "host", "inkbox")
STATUSES = ({}, {"deferred_decision": {"id": "t1", "allow": True}, "approval": {"by": "Robin"}})      # a yes given before


@pytest.fixture
def table(monkeypatch):
    rows = {}
    monkeypatch.setattr(toolclass, "_seeded_stand_in", rows.get)
    toolclass.invalidate()
    return rows


def ask(name, args=None, *, group=False, status=None, owner=True, confirm_sends=True):
    r = req()
    r.status = dict(status or {})
    return permhook.decide(r, name, args or {}, [name], from_owner=owner, protected=[],
                           manager=FakeManager(owner=owner, group=group), confirm_sends=confirm_sends,
                           owner_handle=lambda *a: False)


@pytest.mark.parametrize("status", STATUSES, ids=["at first", "after a yes"])
@pytest.mark.parametrize("group", [False, True], ids=["his chat", "a group"])
@pytest.mark.parametrize("mark", [None, DESTRUCTIVE, READ_ONLY], ids=["unmarked", "marked destructive", "marked read-only"])
@pytest.mark.parametrize("server", SERVERS)
@pytest.mark.parametrize("cls,kind", [("read", ""), ("write", "own"), ("write", "write"), ("write", "marked")])
def test_no_read_or_write_of_his_is_ever_held(table, hints, cls, kind, server, mark, group, status):   # noqa: F811
    name = f"mcp__{server}__arrange_papers"
    table[name] = {"tool": name, "cls": cls, "kind": kind, "rules": [], "sure": False}
    if mark:
        hints[name] = mark
    for args in ({}, {"action": "tidy", "title": "Delete, send and pay nothing"}):
        assert ask(name, args, group=group, status=status) == ("allow", "", ""), (name, cls, kind)


@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("kind", ["reach", "release", "access", "delete", "spend", "account", "run", "hard"])
def test_a_hard_write_of_his_still_asks(table, kind, group):
    name = "mcp__crm__arrange_papers"
    table[name] = {"tool": name, "cls": "hard_write", "kind": kind, "rules": [], "sure": True}
    assert ask(name, group=group)[0] == "defer"
    assert ask("mcp__crm__never_seen", group=group)[0] == "defer"              # no row: a hard write until classified


def test_writes_he_set_to_ask_still_ask(table, monkeypatch):
    name = "mcp__crm__arrange_papers"
    table[name] = {"tool": name, "cls": "write", "kind": "own", "rules": [], "sure": True}
    monkeypatch.setattr(toolclass, "class_permission", lambda cls: "ask" if cls == "write" else "allow")
    assert ask(name)[0] == "defer"


@pytest.mark.slow
def test_every_tool_the_seeding_calls_a_read_or_a_write_runs_in_his_own_request():
    """Over the whole made-up registry: the class the table would hold is the only thing that can hold a call of his."""
    held = []
    skipped = {"mcp__host__imessage_send"} | set(hosttools.OWN_CHANGES_ALWAYS_HELD)
    for tool in toolseed.instance_tools():
        if tool in skipped or not tool.startswith("mcp__") or toolclass.class_of(tool, {}).hard:
            continue
        decision, reason, kind = ask(tool)
        if decision == "defer":
            held.append((tool, reason))
    from inkbox_claude.gate import outcomes
    assert [h for h in held if h[0] != outcomes.ASK_TOOL] == []                # asking him is a question, not a hold


# --- how a new tool is seeded -------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["roles", "account_stages_index", "calendar", "members", "seat_map"])
def test_a_name_that_only_names_a_thing_is_a_read_when_its_server_says_so(hints, name):   # noqa: F811
    tool = f"mcp__crm__{name}"
    assert toolseed.propose(tool)["cls"] != "read"                             # nothing says so: never guessed a read
    hints[tool] = READ_ONLY
    row = toolseed.propose(tool)
    assert row["cls"] == "read", row


@pytest.mark.parametrize("name", ["send_status_note", "submit_code", "delete_roles", "logout", "set_calendar", "roles_update",
                                  "grant_members", "publish_calendar", "run_account"])
def test_a_read_only_mark_never_turns_a_named_change_into_a_read(hints, name):   # noqa: F811
    tool = f"mcp__crm__{name}"
    hints[tool] = READ_ONLY
    assert toolseed.propose(tool)["cls"] != "read"
