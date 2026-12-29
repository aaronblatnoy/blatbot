"""The owner works his tasks by name from any surface (gate/taskcmd.py): make, close, drop, reopen, status; the chat
apps and the console call the same operations. A real manager on a throwaway store; made-up names only."""
from __future__ import annotations

import asyncio
import re
import time

import pytest

from inkbox_claude.console import api
from inkbox_claude.gate import chatreply, settings, taskcmd, todos, understand
from inkbox_claude.gate import task as taskmod
from inkbox_claude.gate import workstreams as ws
from tests.test_owner_channel import build

DAY = 86400.0


@pytest.fixture(autouse=True)
def _world(monkeypatch, tmp_path):
    monkeypatch.setenv("TODO_LOG", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    ws._RULES_CACHE.clear()
    yield
    settings.bind(None)
    settings.invalidate()


class Session:
    def __init__(self, group=False, mode="telegram"):
        self.group, self.mode, self.said, self.chat_id = group, mode, [], "c1"

    def in_group(self):
        return self.group

    async def send_to_sender(self, text, role="", extra_meta=None):
        self.said.append(text)
        return True


def _say(m, text, **kw):
    s = Session(**kw)
    took = asyncio.run(taskcmd.handle(m, s, text))
    return took, (s.said[-1] if s.said else "")


_N = iter(range(1, 10_000))


def _run(store, tid, state="running"):
    words = f"piece of work {next(_N)}"
    req = store.create_request(chat_id="c1", sender="Robin", sender_name="Robin Vale", mode="telegram", subject="",
                               original_message=words, summary=words, scopes=[], prompt=words, state="running",
                               task_id=tid)
    if state != "running":
        store.set_state(req.id, state)
    return req


@pytest.mark.parametrize("text,want", [
    ("new task: send Sam the figures by Friday", ("create", "send Sam the figures by Friday")),
    ("create a task to book the hall", ("create", "book the hall")),
    ("Add task order the shirts.", ("create", "order the shirts")),
    ("task: renew the booking", ("create", "renew the booking")),
    ("close the figures task", ("close", "figures")),
    ("close out the hall booking task", ("close", "hall booking")),
    ("close task hall booking", ("close", "hall booking")),
    ("finish the figures task", ("close", "figures")),
    ("the hall booking is done", ("close", "hall booking")),
    ("done with the shirts", ("close", "shirts")),
    ("drop the figures task", ("drop", "figures")),
    ("cancel task hall booking", ("drop", "hall booking")),
    ("reopen the figures task", ("reopen", "figures")),
    ("open the hall booking task again", ("reopen", "hall booking")),
    ("status of the figures task?", ("status", "figures")),
    ("what's the status on the hall booking", ("status", "hall booking")),
    ("where are we with the shirts?", ("status", "shirts")),
])
def test_his_words_for_each_command(text, want):
    got = taskcmd.parse(text)
    assert got and (got["do"], got["what"]) == want


@pytest.mark.parametrize("text", ["finish the deck", "complete the form for me", "task force meeting notes", "drop this",
                                  "cancel my 3pm", "close the lakeside form pls", "close out the hall booking", "reopen the support ticket",
                                  "drop the figures", "can you close the figures task?", "open the figures file", "status?", ""])
def test_what_is_not_a_task_command(text):
    assert taskcmd.parse(text) is None


def test_only_a_task_his_words_name_clearly_is_found(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    a = m.store.create_task("Send Sam the board figures")["id"]
    b = m.store.create_task("Book the hall for the dinner")["id"]
    c = m.store.create_task("Book the hall for the seminar")["id"]
    m.store.create_task("Prepared actions")
    assert taskcmd.find(m.store, "the board figures")[0]["id"] == a
    assert taskcmd.find(m.store, "figures")[0]["id"] == a
    none, several = taskcmd.find(m.store, "book the hall")
    assert none is None and {r["id"] for r in several} == {b, c}
    assert taskcmd.find(m.store, "hall dinner")[0]["id"] == b
    assert taskcmd.find(m.store, "the quarterly review") == (None, [])
    assert taskcmd.find(m.store, "prepared actions") == (None, [])
    assert taskcmd.find(m.store, "figures", ended=True) == (None, [])


def test_a_task_he_makes_is_his_dated_and_on_his_list(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    took, said = _say(m, "new task: send Sam the homework figures by tomorrow, urgent", mode="whatsapp")
    assert took and said == "Added: Send Sam the homework figures by tomorrow, urgent · due tomorrow · urgent"
    (t,) = m.store.open_tasks()
    assert (t.state, t.priority) == ("open", "urgent") and t.due_at > time.time()
    f = taskmod.facts(m.store, t.id)
    assert f["origin"]["surface"] == "whatsapp" and f["held_by"] == "owner"
    (e,) = todos.view(m.store, "School")                # its words place it ("homework")
    assert e["task_id"] == t.id and e["path"] == "owner" and e["priority"] == "urgent" and e["deadline"] == t.due_at
    # A run started on it later is the same entry, and it never lapses by the clock.
    _run(m.store, t.id, "failed")
    with m.store._lock:
        m.store._db.execute("UPDATE tasks SET updated_at=?", (time.time() - 30 * DAY,))
        m.store._db.commit()
    todos.sync(m.store)
    assert taskmod.settle(m.store) == [] and m.store.get_task(t.id).is_open
    assert [x["id"] for x in todos.entries(m.store, None)] == [e["id"]]


def test_closing_ends_its_runs_and_timers_and_reopening_brings_it_back(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    tid = m.store.create_task("Send Sam the board figures")["id"]
    live, old = _run(m.store, tid), _run(m.store, tid, "done")
    m.store.add_followup(task_id=tid, request_id=live.id, chat_id="c1", requester="Robin", scopes=[],
                         due_at=time.time() + DAY, note="look again")
    stopped = []

    async def stop_parts(parts, **kw):
        stopped.append((sorted(parts), kw.get("line")))
        return []
    monkeypatch.setattr(m, "stop_parts", stop_parts)
    assert _say(m, "close the board figures task") == (True, "Closed: Send Sam the board figures")
    t = m.store.get_task(tid)
    assert (t.state, t.meta["state_by"]) == ("done", "owner") and stopped == [([live.id], "Closed.")]
    assert m.store.pending_followups(tid) == []
    assert _say(m, "close the board figures task")[0] is False          # it is no longer open: an ordinary message
    assert _say(m, "reopen the board figures task") == (True, "Reopened: Send Sam the board figures")
    t = m.store.get_task(tid)
    assert (t.state, t.meta["state_by"], t.meta["reopened"]) == ("open", "owner", 1)
    assert _say(m, "drop the board figures task") == (True, "Dropped: Send Sam the board figures")
    assert m.store.get_task(tid).state == "closed"


def test_status_says_where_it_stands_with_no_number_of_anything(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    took, _ = _say(m, "new task: send Sam the board figures by tomorrow")
    tid = m.store.open_tasks()[0].id
    _run(m.store, tid, "failed")
    took, said = _say(m, "status of the board figures?", mode="imessage")
    lines = said.split("\n")
    assert took and lines[0] == "Send Sam the board figures by tomorrow" and lines[1] == "Open · due tomorrow"
    assert lines[2].startswith("Asked on Telegram") and lines[3].startswith("1 run, last failed")
    assert not re.search(r"#\d|\bT\d+\b|\b\d{3,}\b", said)
    asyncio.run(taskcmd.set_state(m, tid, "drop"))
    assert _say(m, "where are we with the board figures")[1].split("\n")[1].startswith("Closed")


def test_two_that_fit_are_named_and_nothing_changes(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    m.store.create_task("Book the hall for the dinner")
    m.store.create_task("Book the hall for the seminar")
    took, said = _say(m, "close the book the hall task")
    assert took and said.split("\n")[0] == "Which one?" and said.count("•") == 2
    assert len(m.store.open_tasks()) == 2


def test_words_that_name_no_task_go_on_and_a_group_hears_nothing(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    tid = m.store.create_task("Send Sam the board figures")["id"]
    for text in ("close the tab", "the laundry is done", "status of the weather", "reopen the gym membership task", "hello"):
        assert _say(m, text) == (False, ""), text
    took, said = _say(m, "close the board figures task", group=True)
    assert took and said == chatreply.GROUP_REFUSAL and m.store.get_task(tid).is_open
    took, said = _say(m, "new task: order the shirts", group=True)
    assert took and said == chatreply.GROUP_REFUSAL and len(m.store.open_tasks()) == 1


def test_a_line_on_his_list_with_no_task_closes_too(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    e = todos.add(m.store, "Outline the club newsletter", "club")
    assert _say(m, "the club newsletter outline is done") == (True, "Closed: Outline the club newsletter")
    assert todos.get(m.store, int(e["id"]))["closed_by"] == "owner"


def test_checking_his_own_task_off_the_list_closes_the_task(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    t = taskcmd.create(m, "order the club shirts", surface="telegram")
    (e,) = todos.entries(m.store, None)
    todos.check_off(m.store, int(e["id"]))
    got = m.store.get_task(t.id)
    assert (got.state, got.meta["state_by"]) == ("done", "owner")


def test_the_console_makes_closes_and_reopens_with_the_same_operations(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    made = api.create_task(m, {"title": "Order the club shirts", "priority": "high", "due_at": "2031-01-04"})
    tid = made["id"]
    assert made["ok"] and made["meta"]["priority"] == "high" and api.task(m.store, tid)["facts"]["origin"]["surface"] == "console"
    assert asyncio.run(api.set_task_state(m, {"id": tid, "action": "close"}))["state"] == "done"
    assert asyncio.run(api.set_task_state(m, {"id": tid, "action": "reopen"}))["state"] == "open"
    assert asyncio.run(api.set_task_state(m, {"id": tid, "action": "drop"}))["state"] == "closed"
    for call, bad in ((api.create_task, {"title": ""}), (api.create_task, {"title": "Order", "priority": "asap"})):
        with pytest.raises(api.ValidationError):
            call(m, bad)
    for bad in ({"id": tid, "action": "explode"}, {"id": 999, "action": "close"}, {"id": "x", "action": "close"}):
        with pytest.raises(api.ValidationError):
            asyncio.run(api.set_task_state(m, bad))


def test_the_understanding_step_leaves_a_task_command_to_code_and_takes_it_back_when_code_declines():
    class S:
        reply_meta = {}
        m = type("M", (), {"store": None})()
    assert "a task command" in understand.HANDED_BACK
    src = __import__("inspect").getsource(understand.protocol)
    assert "taskcmd.parse(text)" in src and '"a task command"' in src


def test_asking_for_the_work_a_task_is_named_for_never_closes_it(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    tid = m.store.create_task("Close the Lakeside application form")["id"]
    for text in ("close the lakeside form pls", "close the lakeside application form", "finish the lakeside form"):
        assert _say(m, text) == (False, ""), text
    assert m.store.get_task(tid).is_open
    assert _say(m, "close the lakeside application form task")[1] == "Closed: Close the Lakeside application form"
