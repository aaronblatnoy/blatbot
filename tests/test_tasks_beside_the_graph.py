"""Tasks live beside the graph memory, never inside it (gate/taskgraph.py): the database row is the record, and a
task that ends leaves its card in the graph once. Nothing is posted anywhere: the hand-over is caught. Made-up names."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import graphmem, mempointer, settings, taskgraph, taskprogress, tasktools
from inkbox_claude.gate import task as taskmod
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.store import Store


@pytest.fixture
def m(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "gate.db"))
    sent = []
    monkeypatch.setattr(graphmem, "queue_payload", lambda payload: sent.append(payload) or True)
    man = SimpleNamespace(store=store, sent=sent, _is_owner_request=lambda r: r.chat_id == OWNER_THREAD)
    taskgraph.begin(man)
    yield man
    if taskgraph._on_change in Store.CHANGE_LISTENERS:
        Store.CHANGE_LISTENERS.remove(taskgraph._on_change)
    taskgraph._owner_check = None
    settings.bind(None)
    settings.invalidate()


def ask(m, text="Send Dana the figures", *, owner=True, task=None, people=()):
    tid = task if task is not None else int(m.store.create_task(text, [])["id"])
    req = m.store.create_request(chat_id=OWNER_THREAD if owner else "tg:555", sender="Robin", sender_name="Robin Vale",
                                 mode="telegram", subject="", original_message=text, summary=text, scopes=[],
                                 prompt=text, state="running", task_id=tid)
    if people:
        m.store.set_state(req.id, "running", status={"understood": {"people": [{"name": n} for n in people]}})
    m.store.task_event(tid, "request", text, request_id=req.id, state="running")
    return m.store.get_request(req.id), tid


def end(m, req, tid, state="done", line="Send Dana the figures -> Sent at 10:02."):
    m.store.task_event(tid, state, line, request_id=req.id, state=state)


def test_a_task_that_ends_leaves_its_card_in_the_graph_once(m):
    req, tid = ask(m, people=("Dana Lee", "Sam Ortiz"))
    m.store.set_task_meta(tid, priority="high")
    taskprogress.write(m.store, tid, done=["Found the figures in the board folder"], left=["Send the invite"],
                       request=req.id)
    assert m.sent == []                                          # nothing while it is under way
    end(m, req, tid)
    assert len(m.sent) == 1
    item = m.sent[0]["messages"][0]
    assert m.sent[0]["group_id"] == graphmem.SHARED_GROUP and item["kind"] == "taskcard" and "pointer" not in item
    assert item["name"].startswith(f"taskcard-{tid}-") and mempointer.kind_of(item["name"]) == "taskcard"
    assert mempointer.check(m.sent[0]) == (True, "")
    text = item["content"]
    for words in ('The task "Send Dana the figures" was finished', "Its priority is high.", "People in it: Dana Lee, Sam Ortiz.",
                  "Done on it: Found the figures in the board folder", "Still left on it: Send the invite"):
        assert words in text, words
    assert f"T{tid}" not in text                                 # named by its title, never by a number
    assert item["source_description"].endswith("access owner") and f"task T{tid}" in item["source_description"]
    mark = m.store.get_task(tid).meta[taskmod.GRAPH]
    assert mark["item"] == item["name"] and mark["sig"].startswith("done@")
    m.store.set_task_meta(tid, priority="low")                   # a later change of the same end writes nothing more
    taskprogress.write(m.store, tid, done=["Something else"], request=req.id)
    assert len(m.sent) == 1


def test_work_picked_up_again_writes_the_next_end_as_its_own_card(m):
    req, tid = ask(m)
    end(m, req, tid, "failed", "Send Dana the figures -> timed out")
    again, _ = ask(m, "try again", task=tid)
    time.sleep(0.01)
    end(m, again, tid)
    assert len(m.sent) == 2
    first, second = (p["messages"][0] for p in m.sent)
    assert first["name"] != second["name"] and "did not go through" in first["content"] and "was finished" in second["content"]


def test_only_his_own_tasks_and_never_one_ended_by_the_clock(m):
    theirs, other = ask(m, "Book a table", owner=False)
    end(m, theirs, other)
    lapsed, quiet = ask(m, "Look into the lease")
    m.store.set_task_state(quiet, "closed", why="its ask lapsed", touch=False)          # gate/task.py settle
    assert m.sent == []
    alone = int(m.store.create_task("Call the bank", [])["id"])                         # a task he made, no run on it
    m.store.set_task_state(alone, "done", by="owner")
    assert len(m.sent) == 1 and 'The task "Call the bank" was finished' in m.sent[0]["messages"][0]["content"]


def test_a_graph_that_takes_nothing_leaves_the_task_as_it_was(m, monkeypatch):
    monkeypatch.setattr(graphmem, "queue_payload", lambda payload: False)
    req, tid = ask(m)
    end(m, req, tid)
    task = m.store.get_task(tid)
    assert task["state"] == "done" and taskmod.GRAPH not in task.meta
    monkeypatch.setattr(graphmem, "queue_payload", lambda payload: m.sent.append(payload) or True)
    assert taskgraph.consider(m.store, tid) is True and len(m.sent) == 1                 # written when it can be


def test_reading_a_task_whole_asks_the_graph_what_it_holds_about_it(m, monkeypatch):
    req, tid = ask(m, people=("Dana Lee",))
    end(m, req, tid)
    asked = []

    def search(query, chat_id, is_approver, **kw):
        asked.append((query, chat_id, is_approver))
        return [{"uuid": "f-1", "fact": "Dana Lee asked for the figures by Friday", "valid_at": "2027-03-01T10:00:00Z"}]
    monkeypatch.setattr(graphmem, "enabled", lambda: True)
    monkeypatch.setattr(graphmem, "search", search)
    text = tasktools.run_read({"ref": f"T{tid}"}, m, req)
    assert "in memory: its card" in text and "what memory holds about it:" in text
    assert "Dana Lee asked for the figures by Friday" in text
    assert asked and "Send Dana the figures" in asked[0][0] and "Dana Lee" in asked[0][0] and asked[0][2] is True
    monkeypatch.setattr(graphmem, "enabled", lambda: False)
    assert "what memory holds about it:" not in tasktools.run_read({"ref": f"T{tid}"}, m, req)


def test_the_card_is_a_kind_of_its_own_kept_whole_as_task_progress():
    k = mempointer.KINDS["taskcard"]
    assert k.keep == "whole" and k.type == "task_progress" and k.writer == "gate/taskgraph.py"
    assert mempointer.kind_of("taskcard-12-1700000000000") == "taskcard"


def test_handing_an_item_over_never_waits_and_never_raises(monkeypatch):
    queued = []
    monkeypatch.setattr(graphmem, "enabled", lambda: True)
    monkeypatch.setattr(graphmem, "_team_brain", lambda: False)
    monkeypatch.setattr(graphmem, "_local", lambda: False)
    monkeypatch.setattr(graphmem, "_ensure_worker", lambda: None)
    monkeypatch.setattr(graphmem._queue, "put_nowait", queued.append)
    good = {"group_id": graphmem.SHARED_GROUP, "messages": [mempointer.attach(
        {"name": "taskcard-1-5", "content": "The task was finished.", "timestamp": "2027-03-01T10:00:00+00:00",
         "role_type": "system", "role": "system record", "source_description": "task list; access owner"}, "taskcard")]}
    assert graphmem.queue_payload(good) is True and queued == [good]
    assert graphmem.queue_payload({**good, "group_id": "another"}) is False
    monkeypatch.setattr(graphmem, "enabled", lambda: False)
    assert graphmem.queue_payload(good) is False and len(queued) == 1
