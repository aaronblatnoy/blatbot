"""A task is one object: checked metadata, one way to change state, and nothing dead left open (gate/task.py)."""
import re
import time
from pathlib import Path

import pytest

from inkbox_claude.console import api
from inkbox_claude.gate import task as taskmod
from inkbox_claude.gate.store import TASK_WAITING_OWNER, Store
from inkbox_claude.gate.task import Task

DAY = 86400.0


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "gate.db"))


def _run(store, tid, state, **kw):
    req = store.create_request(chat_id="c1", sender="lee@example.com", sender_name="Lee", mode="email", subject="",
                               original_message="book the room", summary="Book the room", scopes=["calendar_read"],
                               prompt="book the room", state="running", task_id=tid, **kw)
    if state != "running":
        store.set_state(req.id, state)
    return req


def _age(store, tid, days):
    store._db.execute("UPDATE tasks SET updated_at=? WHERE id=?", (time.time() - days * DAY, tid))
    store._db.commit()


def test_a_task_is_an_object_and_still_reads_as_a_row(store):
    t = store.create_task("Book the room", ["lee@example.com"])
    assert isinstance(t, Task)
    assert (t.title, t.state, t.is_open, t.priority, t.meta) == ("Book the room", "open", True, "normal", {})
    assert t["title"] == "Book the room" and t["participants"][0]["key"] == "lee@example.com"
    assert "meta_json" not in t
    assert all(isinstance(x, Task) for x in store.open_tasks() + store.recent_tasks())


def test_metadata_is_checked_kept_and_taken_off(store):
    tid = store.create_task("Book the room")["id"]
    up = store.create_task("Plan the offsite")["id"]
    t = store.set_task_meta(tid, priority="High", tags=["Travel", "travel", "q1"], due_at="2027-01-04", parent_id=up,
                            links=["https://example.com/room"])
    assert (t.priority, t.tags, t.parent_id, t.links) == ("high", ["travel", "q1"], up, ["https://example.com/room"])
    assert time.strftime("%Y-%m-%d", time.gmtime(t.due_at - 5 * 3600)) == "2027-01-04"
    t = store.set_task_meta(tid, tags=None)
    assert t.tags == [] and t.priority == "high"
    assert taskmod.facts(store, up)["children"] == [tid]


@pytest.mark.parametrize("bad", [{"priority": "asap"}, {"due_at": "soon"}, {"due_at": 1_800_000_000_000}, {"state": "done"},
                                 {"links": ["not a link"]}, {"parent_id": 999}, {"tags": 5}])
def test_a_wrong_value_changes_nothing(store, bad):
    tid = store.create_task("Book the room")["id"]
    with pytest.raises(ValueError):
        store.set_task_meta(tid, priority="low", **bad) if "priority" not in bad else store.set_task_meta(tid, **bad)
    assert store.get_task(tid).meta == {}


def test_subtasks_never_loop(store):
    a, b = store.create_task("A")["id"], store.create_task("B")["id"]
    store.set_task_meta(b, parent_id=a)
    for tid, parent in ((a, b), (a, a)):
        with pytest.raises(ValueError):
            store.set_task_meta(tid, parent_id=parent)


def test_a_state_change_says_when_by_whom_and_where_its_words_are(store):
    tid = store.create_task("Book the room")["id"]
    req = _run(store, tid, "running")
    ev = store.task_event(tid, "request", "Book the room", request_id=req.id, state="running")
    m = store.get_task(tid).meta
    assert (m["state_from"], m["state_by"], m["state_event"]) == ("open", "run", ev) and m["started_at"] == m["state_at"]
    store.task_event(tid, "done", "The room is booked for Lee", request_id=req.id, state="done")
    m = store.get_task(tid).meta
    assert m["closed_at"] and "Lee" not in str(m)
    store.task_event(tid, "note", "again", state="open")
    m = store.get_task(tid).meta
    assert m["reopened"] == 1 and "closed_at" not in m


def test_an_unknown_state_writes_nothing(store):
    tid = store.create_task("Book the room")["id"]
    before = len(store.task_with_events(tid)["events"])
    with pytest.raises(ValueError):
        store.task_event(tid, "note", "x", state="finished")
    with pytest.raises(ValueError):
        store.set_task_state(tid, "finished")
    assert store.get_task(tid).state == "open" and len(store.task_with_events(tid)["events"]) == before


def test_a_late_run_never_reopens_a_closed_task_and_a_new_ask_does(store):
    tid = store.create_task("Book the room")["id"]
    req = _run(store, tid, "running")
    store.set_task_state(tid, "closed", by="owner")
    for late in ("open", "failed", "done"):
        store.task_event(tid, "note", "late", request_id=req.id, state=late)
        assert store.get_task(tid).state == "closed"
    store.task_event(tid, "note", "reopened by hand", request_id=req.id, state="open", by="owner")
    assert store.get_task(tid).state == "open" and store.get_task(tid).meta["state_by"] == "owner"
    store.set_task_state(tid, "closed")
    store.task_event(tid, "request", "a new ask", request_id=_run(store, tid, "running").id, state="running")
    assert store.get_task(tid).state == "running"


@pytest.mark.parametrize("last,task_state,days,want", [
    ("rejected", "open", 2, "closed"), ("rejected", "open", 0.5, None),
    ("rejected", TASK_WAITING_OWNER, 2, "closed"),
    ("expired", "open", 8, "closed"), ("expired", "open", 6, None),
    ("failed", "open", 8, "failed"), ("failed", "open", 6, None),
    ("failed", "running", 0.1, "failed"), ("failed", "running", 0.01, None),
    ("done", "running", 0.1, "done"), ("done", "open", 300, None),
    ("running", "running", 300, None), ("pending", "open", 300, None), ("waiting", TASK_WAITING_OWNER, 300, None),
])
def test_a_dead_task_takes_its_last_runs_word(store, last, task_state, days, want):
    tid = store.create_task("Book the room")["id"]
    _run(store, tid, last)
    if task_state != "open":
        store.set_task_state(tid, task_state)
    _age(store, tid, days)
    was = store.get_task(tid)["updated_at"]
    taskmod.settle(store)
    t = store.get_task(tid)
    assert t.state == (want or task_state)
    assert t["updated_at"] == was                       # an old task never jumps to the top of his lists
    if want:
        assert t.meta["state_by"] == "code" and t.meta["state_why"]


def test_a_task_something_still_carries_is_left(store):
    def dead():
        tid = store.create_task("Book the room")["id"]
        rid = _run(store, tid, "failed").id
        _age(store, tid, 30)
        return tid, rid
    timed, rid = dead()
    store.add_followup(task_id=timed, request_id=rid, chat_id="c1", requester="Lee", scopes=[], due_at=time.time() + DAY,
                       note="look again")
    _age(store, timed, 30)
    scheduled, _ = dead()
    store.create_schedule(chat_id="c1", task_id=scheduled, title="Daily", prompt="look", kind="daily", scopes=[],
                          timezone="UTC", report_mode="always")
    _age(store, scheduled, 30)
    talk = store.create_task("Only talked about")["id"]
    _age(store, talk, 30)
    shared = store.create_task("Prepared actions")["id"]
    _run(store, shared, "failed")
    _age(store, shared, 30)
    loose, _ = dead()
    assert [x["id"] for x in taskmod.settle(store, dry_run=True)] == [loose]
    assert store.get_task(loose).state == "open"
    assert [x["id"] for x in taskmod.settle(store)] == [loose]
    assert taskmod.settle(store) == []


def test_a_carried_task_with_no_run_alive_is_open_not_running(store):
    tid = store.create_task("Book the room")["id"]
    rid = _run(store, tid, "failed").id
    store.add_followup(task_id=tid, request_id=rid, chat_id="c1", requester="Lee", scopes=[], due_at=time.time() + DAY,
                       note="look again")
    store.set_task_state(tid, "running")
    _age(store, tid, 0.01)
    assert taskmod.settle(store) == []                  # a run being picked up again is given an hour
    _age(store, tid, 3)
    (got,) = taskmod.settle(store)
    t = store.get_task(tid)
    assert (got["was"], got["state"], t.state, t.is_open) == ("running", "open", "open", True)
    assert t.meta["state_why"] == "no run of it is alive" and taskmod.settle(store) == []
    live = store.create_task("Still at work")["id"]
    store.add_followup(task_id=live, request_id=_run(store, live, "running").id, chat_id="c1", requester="Lee", scopes=[],
                       due_at=time.time() + DAY, note="look again")
    store.set_task_state(live, "running")
    _age(store, live, 3)
    assert taskmod.settle(store) == [] and store.get_task(live).state == "running"


def test_facts_are_read_from_the_records(store):
    tid = store.create_task("Book the room")["id"]
    store.task_event(tid, "inbound", "can you book it?", chat_id="c1", mode="email")
    _run(store, tid, "failed")
    last = _run(store, tid, "done")
    store.task_event(tid, "done", "Booked: https://example.com/r/1.", request_id=last.id)
    f = taskmod.facts(store, tid)
    assert f["kind"] == "asked" and f["origin"]["surface"] == "email" and f["origin"]["asked_by"] == "Lee"
    assert f["runs"]["total"] == 2 and f["runs"]["by_state"] == {"failed": 1, "done": 1} and f["runs"]["live"] == 0
    assert f["runs"]["last"]["id"] == last.id and f["scopes"] == ["calendar_read"]
    assert f["links"] == ["https://example.com/r/1"]
    assert taskmod.facts(store, 9999) == {}


def test_the_console_reads_and_sets_it(store):
    tid = store.create_task("Book the room")["id"]
    assert api.set_task_meta(store, {"id": tid, "priority": "urgent"})["meta"] == {"priority": "urgent"}
    got = api.task(store, tid)
    assert got["meta"] == {"priority": "urgent"} and got["facts"]["priority"] == "urgent"
    for bad in ({"id": tid}, {"id": "x", "priority": "low"}, {"id": tid, "priority": "asap"}, {"id": 999, "priority": "low"}):
        with pytest.raises(api.ValidationError):
            api.set_task_meta(store, bad)


def test_only_the_store_writes_a_tasks_state():
    root = Path(taskmod.__file__).resolve().parents[1]
    writes = [(p.name, m.group(0)) for p in root.rglob("*.py")
              for m in re.finditer(r"UPDATE tasks SET[^\"]*\bstate\s*=[^\"]*", p.read_text())]
    assert sorted(writes) == sorted([("store.py", "UPDATE tasks SET state=?, meta_json=? WHERE id=?"),
                                     ("store.py", "UPDATE tasks SET state='closed' WHERE title LIKE 'Thread with %' ")])
