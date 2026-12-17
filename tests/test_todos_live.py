"""The to-do log fills and empties by itself, as things happen (gate/todos.py touch): an entry appears the moment
the decision on an event makes its work (a request, a prepared ask, a suggestion, a goal step, a coursework item,
a proof comment, an item triage judged as his work), never twice, never for an event judged as nothing; it
closes when its work is done in the world; and the console's live updates hear every add, change and close.
A throwaway store, the made-up workstreams of tests/fixtures/instance/private/todos.yaml, made-up names only."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude.console import events as console_events
from inkbox_claude.gate import goals, schoolwork, todos
from inkbox_claude.gate import workstreams as ws
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.store import Store


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSTREAMS", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    monkeypatch.setenv("TODO_LOG", "1")
    ws._RULES_CACHE.clear()
    heard = []
    monkeypatch.setattr(console_events, "publish", lambda kind, payload: heard.append((kind, payload)))
    store = Store(str(tmp_path / "gate.db"))
    todos._LIVE_STORES.add(store)
    if todos._on_change not in Store.CHANGE_LISTENERS:
        monkeypatch.setattr(Store, "CHANGE_LISTENERS", Store.CHANGE_LISTENERS + [todos._on_change])
    yield store, heard
    todos._LIVE_STORES.discard(store)


def _task(store, title, workstream):
    tid = int(store.create_task(title, [])["id"])
    ws.set_task(store, tid, workstream, "rule", force=True)
    return tid


def _ask(store, tid, text, state="running", *, owner=True):
    return store.create_request(
        chat_id=OWNER_THREAD if owner else "tg:555", sender="Robin" if owner else "555",
        sender_name="Robin Vale" if owner else "Sam Lee", mode="telegram", subject="", original_message=text,
        summary=text, scopes=[], prompt=text, state=state, task_id=tid).id


def test_an_arriving_ask_makes_its_entry_at_once_in_its_workstream(live):
    store, heard = live
    tid = _task(store, "Draft the quarterly report outline", "Work")
    _ask(store, tid, "draft the quarterly report outline")          # no sync: the request itself is the news
    (e,) = todos.entries(store, None)
    assert (e["workstream"], e["state"], e["path"]) == ("Work", "doing", "bot")
    assert ("todo.changed", {"id": e["id"], "action": "added", "workstream": "Work", "state": "doing"}) in heard


def test_the_same_event_seen_twice_makes_one_entry(live):
    store, _ = live
    tid = _task(store, "Collect the problem set answers", "School")
    rid = _ask(store, tid, "collect the problem set answers")
    store.notify_change("request", rid)
    store.notify_change("task", tid)
    todos.sync(store)
    assert len(todos.entries(store, None)) == 1


def test_a_question_the_decision_turned_into_work_is_logged_then_closes(live):
    # The Decide step judged it needs a run (a request exists): it is not second-guessed, and it closes as
    # soon as the run answers, so the open list is never padded.
    store, _ = live
    tid = _task(store, "What is on the club calendar", "Club")
    rid = _ask(store, tid, "what is on the club calendar this week?")
    assert len(todos.entries(store, "Club")) == 1
    store.set_state(rid, "done")
    assert todos.entries(store, "Club") == [] and len(todos.entries(store, "Club", closed=True)) == 1


def test_an_event_judged_as_nothing_makes_no_entry(live, tmp_path, monkeypatch):
    from tests.test_owner_channel import build
    m, _ = build(tmp_path, monkeypatch, path="other.db")
    todos._LIVE_STORES.add(m.store)
    items = [{"key": "example-mail:n-1", "subject": "Garden newsletter", "detail": "Lee Park <lee@example.org>"},
             {"key": "example-mail:n-2", "subject": "Receipt", "detail": "Shop <shop@example.org>"}]
    from inkbox_claude.gate import arrive
    from tests.arrive_shape import Model, answer, decision
    model = Model(answer([decision("example-mail:n-1", "info", why="a newsletter"),
                          decision("example-mail:n-2", "nothing", why="a receipt")]))
    asyncio.run(arrive.handle(m, "mail", items, model=model))
    assert todos.entries(m.store, None) == []


def test_work_the_decision_names_as_his_is_his_entry_at_once_and_only_once(tmp_path, monkeypatch, live):
    from inkbox_claude.gate import arrive
    from tests.arrive_shape import Model, answer, decision
    from tests.test_owner_channel import build
    m, channel = build(tmp_path, monkeypatch, path="feed.db")
    item = {"key": "example-mail:q-1", "subject": "Quarterly report figures", "detail": "Sam Rivera <sam@example.org>"}
    model = Model(answer([decision("example-mail:q-1", "info", todo="owner", why="the figures are due")]))
    asyncio.run(arrive.handle(m, "mail", [dict(item)], model=model))
    asyncio.run(arrive.handle(m, "mail", [dict(item)], model=model))       # a replay of the same batch
    (e,) = todos.entries(m.store, None)
    assert (e["workstream"], e["path"], e["state"], e["source"]) == ("Work", "owner", "waiting", "feed")
    assert len(model.calls) == 1


def test_finishing_the_work_closes_the_entry(live):
    store, heard = live
    tid = _task(store, "Book the club room", "Club")
    rid = _ask(store, tid, "book the club room for Thursday")
    (e,) = todos.entries(store, "Club")
    store.set_state(rid, "done")
    with store._lock:
        store._db.execute("UPDATE tasks SET state='done' WHERE id=?", (tid,))
        store._db.commit()
    store.set_task_state(tid, "done")
    assert todos.entries(store, "Club") == []
    assert todos.get(store, e["id"])["closed_by"] == "work"
    assert any(k == "todo.changed" and p["id"] == e["id"] and p["action"] == "closed" for k, p in heard)


def test_his_no_on_a_card_closes_it_and_a_yes_waits_for_the_work(live):
    store, _ = live
    tid = _task(store, "Share the club budget sheet", "Club")
    rid = _ask(store, tid, "please share the club budget sheet", "pending", owner=False)
    (e,) = todos.entries(store, "Club")
    assert e["state"] == "waiting"
    store.set_state(rid, "rejected")
    assert todos.get(store, e["id"])["closed_by"] == "owner"


def test_coursework_appears_and_closes_with_the_feed(live):
    store, _ = live
    now = time.time()
    schoolwork._seen(store, "assignment:7", now + 86400, now, {"title": "Problem set 7", "course_name": "Stats"})
    (e,) = todos.entries(store, "School")
    assert (e["title"], e["path"]) == ("Problem set 7", "owner")
    schoolwork.mark(store, "assignment:7", schoolwork.SUBMITTED)
    assert todos.entries(store, "School") == [] and todos.get(store, e["id"])["closed_by"] == "work"


def test_a_goal_step_that_opens_is_an_entry_at_once(live):
    store, _ = live
    goals._ensure(store)
    work = ws.get_or_create(store, "Work")
    now = time.time()
    with store._lock:
        store._db.execute("INSERT INTO goals(title, outcome, status, checklist_json, created_at, updated_at, workstream_id) "
                          "VALUES(?,?,?,?,?,?,?)", ("Quarter closed", "The quarter is closed", "active", "[]", now, now,
                                                    int(work["id"])))
        store._db.commit()
        gid = int(store._db.execute("SELECT MAX(id) AS id FROM goals").fetchone()["id"])
    plan = [{"id": "a", "text": "Collect the sales figures", "kind": "read", "after": [], "state": "todo"}]
    goals._set(store, gid, checklist=plan)
    (e,) = todos.entries(store, "Work")
    assert e["title"] == "Collect the sales figures"
    goals._set(store, gid, checklist=[{**plan[0], "state": "done", "done": True}])
    assert todos.entries(store, "Work") == []


def test_a_meeting_to_prepare_closes_once_it_has_passed(live):
    store, _ = live
    todos.ensure(store)
    e = todos._insert(store, {"source": "feed", "source_key": "feed:calendar:x", "task_id": None, "request_id": None,
                              "goal_id": None, "title": "Prep for the budget review", "workstream": "Work",
                              "placed_by": "source", "path": "owner", "state": "waiting",
                              "origin_json": json.dumps({"kind": "source", "source": "calendar"}), "depends_json": "[]",
                              "item_json": "{}", "due_at": time.time() - 2 * 3600, "card_request_id": None,
                              "forwarded": "", "created_at": time.time(), "updated_at": time.time(), "closed_at": None,
                              "closed_by": ""})
    todos.sync(store)
    assert todos.get(store, e)["closed_by"] == "passed"


def test_his_list_in_chat_is_the_current_state(live):
    store, _ = live
    tid = _task(store, "Outline the club newsletter", "Club")
    rid = _ask(store, tid, "outline the club newsletter")
    assert "Outline the club newsletter" in todos.chat_list(store, "Club")
    store.set_state(rid, "done")
    store.set_task_state(tid, "done")
    assert "nothing open" in todos.chat_list(store, "Club")


def test_a_store_not_wired_to_the_log_is_left_alone(tmp_path):
    store = Store(str(tmp_path / "quiet.db"))
    tid = int(store.create_task("Draft the report", [])["id"])
    store.create_request(chat_id=OWNER_THREAD, sender="Robin", sender_name="Robin Vale", mode="telegram", subject="",
                         original_message="draft the report", summary="draft the report", scopes=[],
                         prompt="draft the report", state="running", task_id=tid)
    assert not todos._exists(store)
