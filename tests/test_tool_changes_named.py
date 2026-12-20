"""The Tool changes list (console GET /console/api/tools/changes): only changes someone made, each named by its own
tool and connection, never by a shared label, never empty, never a raw id. Made-up tools and connections only."""

from __future__ import annotations

import re

import pytest

from inkbox_claude.console import tools as tooltable
from inkbox_claude.gate import settings, toolchat, toolclass, toolseed
from inkbox_claude.gate.store import Store
from inkbox_claude.gate.toolclass import HARD, READ, WRITE

FIRST = "mcp__acme-tasks__add_comment_to_pending_review"
SECOND = "mcp__acme-tasks__acme_tasks_list_pending_reviews"
DISPLAY = ("target", "connection")


@pytest.fixture
def store(tmp_path, real_tool_table, monkeypatch):
    s = Store(str(tmp_path / "gate.db"))
    toolclass.bind(s)
    monkeypatch.setattr(settings, "_store", s)
    settings.invalidate()
    yield s
    settings.invalidate()


def _no_raw(row):
    for key in DISPLAY:
        value = str(row.get(key) or "")
        assert value, (key, row)
        assert "mcp__" not in value and "__" not in value and not re.search(r"\b\w+_\w+\b", value), (key, value)


def test_two_tools_of_one_connection_are_two_rows_with_two_names_and_that_connection(store):
    tooltable.set_class(store, {"tool": FIRST, "class": HARD, "kind": "reach"})
    tooltable.set_override(store, {"tool": SECOND, "permission": "never"})
    rows = tooltable.changes(store)["changes"]
    assert [r["tool"] for r in rows] == [SECOND, FIRST]
    assert [r["target"] for r in rows] == ["List pending reviews", "Add comment to pending review"]
    assert {r["connection"] for r in rows} == {"Acme tasks"} and {r["server"] for r in rows} == {"acme-tasks"}
    listed = {r["tool"]: r for r in toolclass.listing([FIRST, SECOND], store=store)}
    for r in rows:
        assert r["target"] == listed[r["tool"]]["name"] and r["connection"] == listed[r["tool"]]["connection"]
        _no_raw(r)


def test_a_class_permission_change_is_named_by_the_class(store):
    tooltable.set_permission(store, {"class": "hard_write", "permission": "always_allow"})
    tooltable.set_permission(store, {"class": "write", "permission": "ask"})
    rows = tooltable.changes(store)["changes"]
    assert [(r["target"], r["tool"]) for r in rows] == [("Write", ""), ("Hard write", "")]
    assert rows[0]["before"] == "allow" and rows[0]["after"] == "ask"


def test_a_seed_and_a_first_start_fill_write_no_change_rows(store, monkeypatch):
    toolseed.seed(store, tools=[FIRST, SECOND, "mcp__acme-tasks__get_task"])
    assert tooltable.changes(store)["changes"] == []
    assert all(r["set_by"] == toolclass.SEEDED for r in store.tool_classes())
    # A later seed that changes rows writes none either.
    store.upsert_tool_class({**toolseed.propose(FIRST), "cls": READ})
    toolseed.seed(store, tools=[FIRST])
    assert tooltable.changes(store)["changes"] == []
    for row in store.tool_classes():
        store.delete_tool_class(row["tool"])
    monkeypatch.setattr(toolseed, "_registry_tools", lambda: [FIRST, SECOND])
    assert toolseed.seed_if_empty(store)["written"] == 2
    assert tooltable.changes(store)["changes"] == []


def test_a_folded_always_rule_writes_no_change_row_but_his_tap_does(store):
    from inkbox_claude.gate import alwaysrules
    store.upsert_tool_class({"tool": FIRST, "cls": WRITE, "kind": "own", "rules": [], "set_by": "seeded"})
    toolclass.invalidate()
    store.set_setting(alwaysrules.KEY, '[{"id": 1, "tool": "%s", "kind": "own"}]' % FIRST)
    toolseed.migrate_always_rules(store)
    assert toolclass.permission_of(FIRST).source == "override"
    assert tooltable.changes(store)["changes"] == []
    alwaysrules.add(store, SECOND, {})                     # his tap on a card: listed
    rows = tooltable.changes(store)["changes"]
    assert all(r["tool"] != FIRST for r in rows)


def test_every_kind_of_change_is_named_and_none_is_empty_or_a_raw_id(store):
    tooltable.set_class(store, {"tool": FIRST, "class": WRITE})
    tooltable.set_override(store, {"tool": FIRST, "permission": "ask"})
    tooltable.set_override(store, {"tool": FIRST, "permission": None})
    tooltable.remove_class(store, {"tool": FIRST})
    tooltable.set_permission(store, {"class": "write", "permission": "never"})
    rows = tooltable.changes(store)["changes"]
    assert [r["what"] for r in rows] == ["permission", "class", "override", "override", "class"]
    for r in rows:
        assert r["target"] and "mcp__" not in r["target"]
        if r["what"] != "permission":
            _no_raw(r)


def test_the_chat_answers_name_each_tool_by_its_own_name_and_connection(store):
    toolclass.set_class(FIRST, HARD, kind="reach", by="test", store=store)
    toolclass.set_class(SECOND, READ, by="test", store=store)
    text = toolchat.lookup({"tool": "pending review"}, allowed=True)
    assert "Acme tasks: Add comment to pending review" in text
    assert "Acme tasks: List pending reviews" in text and "mcp__" not in text
    words = toolchat.change_words({"what": "class", "tool": FIRST, "cls": WRITE})
    assert words == "Acme tasks: Add comment to pending review from hard write to write"
