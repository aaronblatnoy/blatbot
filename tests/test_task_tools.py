"""The run's own access to the task list (gate/tasktools.py): each line of the list carries a reference, a run reads
one item whole and changes it, and a close always says what showed it. A real store; made-up names only."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import hosttools, outside, settings, tasktools, todos, toolseed
from inkbox_claude.gate import workstreams as ws
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.store import Store
from inkbox_claude.gate.toolclass import READ, WRITE

MAIL = {"key": "m1", "subject": "Figures for the board", "from": "Dana Lee", "when": "2026-03-04T15:00:00Z",
        "detail": "Can you send the figures by Friday? Thanks, Dana"}


@pytest.fixture
def m(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSTREAMS", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    monkeypatch.setenv("TODO_LOG", "1")
    ws._RULES_CACHE.clear()
    store = Store(str(tmp_path / "gate.db"))
    cards = []

    async def card_outcome(rid, line, **kw):
        cards.append((rid, line))
        return True

    async def fresh(manager, wait=0):
        return {}
    monkeypatch.setattr(outside, "fresh", fresh)
    yield SimpleNamespace(store=store, cards=cards, card_outcome=card_outcome,
                          _is_owner_request=lambda r: r.chat_id == OWNER_THREAD)
    settings.bind(None)
    settings.invalidate()


def ask(m, text="what is open?", *, owner=True, state="running", task=None):
    tid = task if task is not None else int(m.store.create_task(text, [])["id"])
    return m.store.create_request(chat_id=OWNER_THREAD if owner else "tg:555", sender="Robin", sender_name="Robin Vale",
                                  mode="telegram", subject="", original_message=text, summary=text, scopes=[],
                                  prompt=text, state=state, task_id=tid)


def update(m, req, **args):
    return asyncio.run(tasktools.run_update(args, m, req))


def listing(m, req):
    return asyncio.run(outside.open_work({}, m, req))


def test_every_line_of_the_list_carries_its_reference_and_what_cannot_wait_is_first(m):
    late = todos.log_arrival(m.store, "work_mail", MAIL, path="owner")
    plain = todos.log_arrival(m.store, "work_mail", {**MAIL, "key": "m2", "subject": "Parking", "detail": "FYI"}, path="owner")
    text = listing(m, ask(m))
    first, second = [line for line in text.split("\n") if line.startswith("- [E")]
    assert first.startswith(f"- [E{late['id']}] Figures for the board (waiting on you)") and "overdue" in first
    assert second.startswith(f"- [E{plain['id']}] Parking (waiting on you)")
    assert "task_update" in outside.OPEN_WORK_DESCRIPTION and "never join two" in outside.OPEN_WORK_DESCRIPTION


def test_an_item_is_read_whole(m):
    e = todos.log_arrival(m.store, "work_mail", MAIL, path="owner")
    text = tasktools.run_read({"ref": f"[E{e['id']}]"}, m, ask(m))
    assert text.startswith(f"[E{e['id']}] Figures for the board")
    assert "whose: waiting on him" in text and "came from: work_mail" in text and "(passed)" in text
    assert "Can you send the figures by Friday? Thanks, Dana" in text
    assert tasktools.run_read({"ref": "E999"}, m, ask(m)).startswith("No item has that reference")
    assert "figures" not in tasktools.run_read({"ref": f"E{e['id']}"}, m, ask(m, owner=False))


def test_closing_needs_what_shows_it_and_is_kept_with_the_item(m):
    e = todos.log_arrival(m.store, "work_mail", MAIL, path="owner")
    req = ask(m)
    for why in ("", "done", None):
        assert update(m, req, ref=f"E{e['id']}", state="done", why=why).startswith("Not changed: closing an item needs")
    assert todos.get(m.store, e["id"])["closed_at"] is None
    said = update(m, req, ref=f"E{e['id']}", state="done", why="He sent Dana the figures on Thu Mar 4 from his own mail.")
    assert said == "Figures for the board: closed it as done."
    got = todos.get(m.store, e["id"])
    assert got["closed_by"] == tasktools.DONE_BY and got["item"]["closed"]["why"].startswith("He sent Dana")
    text = listing(m, req)
    assert "- [E" not in text.split("Closed by the assistant")[0]           # never listed as open
    assert f"[E{e['id']}] Figures for the board: closed as done by the assistant" in text and "He sent Dana the figures" in text
    assert update(m, req, ref=f"E{e['id']}", state="done", why="the same thing once more").endswith("is already closed.")


def test_an_item_that_is_not_his_is_dropped_and_its_card_says_so(m):
    task = int(m.store.create_task("Answer the engagement letter questions", [])["id"])
    card = ask(m, "Answer the engagement letter questions", state="pending", task=task)
    e = todos.log_arrival(m.store, "work_mail", {**MAIL, "key": "m3", "subject": "Engagement letter"}, path="owner",
                          card_request_id=card.id)
    said = update(m, ask(m), ref=f"E{e['id']}", state="dropped", why="The draft is signed by Sam Ortiz: it is his reply, not Robin's.")
    assert said == "Engagement letter: dropped it."
    assert todos.get(m.store, e["id"])["closed_by"] == tasktools.DROPPED_BY
    assert m.store.get_request(card.id).state == "done"                       # its card no longer waits
    assert m.cards == [(card.id, "Dropped: The draft is signed by Sam Ortiz: it is his reply, not Robin's.")]
    t = m.store.get_task(task)
    assert t.state == "closed" and t.meta["state_by"] == "run"


def test_closed_by_mistake_it_is_put_back(m):
    e = todos.log_arrival(m.store, "work_mail", MAIL, path="owner")
    req = ask(m)
    update(m, req, ref=f"E{e['id']}", state="dropped", why="Thought to be another person's item.")
    assert update(m, req, ref=f"E{e['id']}", state="open", why="it is his after all") == "Figures for the board: put it back on the list."
    got = todos.get(m.store, e["id"])
    assert got["closed_at"] is None and got["state"] == "waiting"
    todos.sync(m.store)
    assert todos.get(m.store, e["id"])["closed_at"] is None                  # and it stays
    assert f"- [E{e['id']}] Figures for the board (waiting on you)" in listing(m, req)


def test_a_deadline_a_priority_and_a_note(m):
    e = todos.log_arrival(m.store, "work_mail", {**MAIL, "detail": "No date in this one."}, path="owner")
    req = ask(m)
    said = update(m, req, ref=f"E{e['id']}", due="tomorrow", priority="high", note="Dana moved the meeting to next week.")
    assert said == "Figures for the board: set its priority, its deadline, noted."
    line = next(x for x in listing(m, req).split("\n") if x.startswith("- [E"))
    assert "due tomorrow" in line and "high" in line
    assert "noted" in listing(m, req) and "Dana moved the meeting to next week." in tasktools.run_read({"ref": f"E{e['id']}"}, m, req)
    assert update(m, req, ref=f"E{e['id']}", due="none") == "Figures for the board: set its deadline."
    assert "due" not in next(x for x in listing(m, req).split("\n") if x.startswith("- [E"))
    for bad, word in (({"priority": "asap"}, "priority must be"), ({"due": "soonish"}, "due_at must be"),
                      ({"tags": ["x"]}, "only an item with a task"), ({}, "Nothing to change")):
        assert word in update(m, req, ref=f"E{e['id']}", **bad)


def test_work_under_way_a_goals_step_and_another_persons_request_are_left_alone(m):
    task = int(m.store.create_task("Draft the quarterly report outline", [])["id"])
    ws.set_task(m.store, task, "Work", "rule", force=True)
    ask(m, "Draft the quarterly report outline", state="running", task=task)
    todos.sync(m.store)
    (e,) = todos.entries(m.store, "Work")
    req = ask(m)
    assert "being worked right now" in update(m, req, ref=f"T{task}", state="done", why="It looked finished in the chat.")
    assert todos.get(m.store, e["id"])["closed_at"] is None
    step = todos.add(m.store, "Engage the auditor", "work")
    with m.store._lock:
        m.store._db.execute("UPDATE todos SET source = 'goal' WHERE id = ?", (step["id"],))
        m.store._db.commit()
    assert "goal's own tools" in update(m, req, ref=f"E{step['id']}", state="dropped", why="No longer part of the plan.")
    other = todos.log_arrival(m.store, "work_mail", MAIL, path="owner")
    assert update(m, ask(m, owner=False), ref=f"E{other['id']}", state="done", why="Somebody else says it is done.").startswith("Only ")
    assert todos.get(m.store, other["id"])["closed_at"] is None


def test_it_is_the_lists_own_bookkeeping_never_a_held_write():
    assert tasktools.READ in hosttools.OWN_READ_ONLY_TOOLS and tasktools.UPDATE in hosttools.OWN_BOOKKEEPING_TOOLS
    assert tasktools.UPDATE not in hosttools.OWN_FOLLOWUP_TOOLS
    assert toolseed._own_today(tasktools.READ, {}, None)[0] == READ
    assert toolseed._own_today(tasktools.UPDATE, {"state": "done"}, None)[:2] == (WRITE, "own")
    for name in tasktools.TOOLS:
        assert name in toolseed.own_tools()
