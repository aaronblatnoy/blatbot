"""An arriving item's own words give its to-do entry a deadline (gate/todos.py `stated_deadline`): "by Friday" in a
message that asks him for something is when it is due, counted from when the message came. Made-up names only."""
from __future__ import annotations

import time
from datetime import datetime

import pytest

from inkbox_claude.gate import chatreply, settings, todos
from inkbox_claude.gate import workstreams as ws
from inkbox_claude.gate.store import Store

WED = datetime(2027, 3, 3, 10, 0, tzinfo=chatreply._local(0, "").tzinfo)          # a Wednesday morning


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSTREAMS", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    monkeypatch.setenv("TODO_LOG", "1")
    ws._RULES_CACHE.clear()
    yield Store(str(tmp_path / "gate.db"))
    settings.bind(None)
    settings.invalidate()


def _day(at):
    return at and chatreply._local(at, "").strftime("%Y-%m-%d %H:%M")


@pytest.mark.parametrize("words,want", [
    ("Can you send the figures by Friday?", "2027-03-05 23:59"),
    ("The outline is due on Mar 12, thanks", "2027-03-12 23:59"),
    ("I need the draft before Friday", "2027-03-04 23:59"),
    ("please confirm by tomorrow", "2027-03-04 23:59"),
    ("please confirm by 5pm", None),                      # a clock time names no day
    ("by end of the week if you can", None),
    ("Here are the figures you asked for", None),
])
def test_the_day_its_words_name(words, want):
    item = {"subject": "Figures for the board", "detail": words}
    assert _day(todos.stated_deadline(item, WED.timestamp())) == want


def test_its_entry_carries_that_deadline_from_when_it_came(store):
    came = WED.isoformat()
    asked = todos.log_arrival(store, "work_mail", {"key": "m1", "subject": "Figures for the board", "when": came,
                                                   "detail": "Can you send the figures by Friday?"}, path="owner")
    plain = todos.log_arrival(store, "work_mail", {"key": "m2", "subject": "Figures received", "when": came,
                                                   "detail": "Thanks, all good."}, path="owner")
    shown = {e["id"]: e for e in todos.view(store, "Work")}
    assert _day(shown[asked["id"]]["deadline"]) == "2027-03-05 23:59"
    assert shown[plain["id"]]["deadline"] is None and not shown[plain["id"]]["overdue"]
    # The time it came is still not a deadline: only its words are.
    assert (shown[asked["id"]]["deadline"] < time.time()) == shown[asked["id"]]["overdue"]
    assert [e["id"] for e in todos.view(store, "Work")][0] == asked["id"] or not shown[asked["id"]]["overdue"]
