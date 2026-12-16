"""What waits on what (gate/deps.py): one shared record for goals, goal steps, tasks and to-do entries; exactly one
follow-up when a waiter's last wait clears; nothing held is started or offered; a wait on something that failed
holds its waiter and offers it once. A throwaway store, the made-up workstreams of
tests/fixtures/instance/private/todos.yaml, and made-up names only."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.console import api as console_api
from inkbox_claude.gate import deps, goalplan, goals, todos
from inkbox_claude.gate import workstreams as ws
from inkbox_claude.gate.manager import OWNER_THREAD, GateSessionManager
from inkbox_claude.gate.store import Store


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSTREAMS", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    monkeypatch.setenv("TODO_LOG", "1")
    ws._RULES_CACHE.clear()
    return str(tmp_path / "gate.db")


@pytest.fixture
def store(path):
    s = Store(path)
    deps.watch(s)                   # live: a finish settles its waiters at once, as in the running gate
    return s


def _task(store, title):
    return int(store.create_task(title, [])["id"])


def _ask(store, tid, text, state="running"):
    req = store.create_request(chat_id=OWNER_THREAD, sender="Robin", sender_name="Robin Vale", mode="telegram",
                               subject="", original_message=text, summary=text, scopes=["mail_read"], prompt=text,
                               state=state, task_id=tid)
    return req.id


def _ready(store):
    return [f for f in store.pending_followups() if f.get("kind") == deps.READY_KIND]


def _todo(store, text, path="owner"):
    return todos.add(store, text, "Work", path=path)


def test_a_todo_waiting_on_a_task_fires_once_when_the_task_is_done_and_not_before(store):
    tid = _task(store, "Collect the quarterly figures")
    rid = _ask(store, tid, "collect the quarterly figures")
    e = _todo(store, "Send the quarterly summary")
    link = deps.add(store, f"todo:{e['id']}", f"task:{tid}")
    assert link["state"] == "open" and deps.held(store, f"todo:{e['id']}")
    store.set_state(rid, "running")
    store.task_event(tid, "note", "still working on it")
    assert _ready(store) == []
    store.set_state(rid, "done")
    (f,) = _ready(store)
    assert f["due_at"] <= time.time() and "Send the quarterly summary" in f["note"]
    # Every later notice, and the safety net, finds nothing more to raise.
    store.set_task_state(tid, "done")
    deps.sweep(store)
    deps.settle(store, f"task:{tid}")
    assert len(_ready(store)) == 1 and not deps.held(store, f"todo:{e['id']}")


def test_a_waiter_on_two_things_fires_only_when_the_second_clears(store):
    a, b = _task(store, "Book the room"), _task(store, "Order the catering")
    e = _todo(store, "Send the invitations")
    deps.add(store, f"todo:{e['id']}", f"task:{a}")
    deps.add(store, f"todo:{e['id']}", f"task:{b}")
    store.set_task_state(a, "done")
    assert _ready(store) == [] and deps.held(store, f"todo:{e['id']}")
    store.set_task_state(b, "done")
    assert len(_ready(store)) == 1


def test_a_goal_waiting_on_another_goal_fires_when_that_goal_is_met(store):
    first = goals.create(store, title="Find a venue", outcome="A venue is booked")
    second = goals.create(store, title="Run the workshop", outcome="The workshop ran")
    deps.add(store, f"goal:{second['id']}", f"goal:{first['id']}")
    goals._set(store, second["id"], status="active")
    assert _ready(store) == []
    goals._set(store, first["id"], status="met")
    (f,) = _ready(store)
    assert store.mark_followup_fired(f["id"])          # claimed by the follow-up loop, as in the running gate
    out = asyncio.run(deps.on_ready(SimpleNamespace(store=store), f))
    assert out == "woke its goal"
    wakes = goals.get(store, second["id"])["look"]["wakes"]
    assert wakes[-1]["kind"] == "dependency" and "Find a venue" in wakes[-1]["why"]
    assert store.get_followup(f["id"])["result"] == "woke its goal"


def test_a_link_that_would_loop_or_names_nothing_is_refused(store):
    a, b, c = _task(store, "Draft"), _task(store, "Review"), _task(store, "Publish")
    deps.add(store, f"task:{b}", f"task:{a}")
    deps.add(store, f"task:{c}", f"task:{b}")
    with pytest.raises(ValueError, match="loop"):
        deps.add(store, f"task:{a}", f"task:{c}")
    with pytest.raises(ValueError, match="itself"):
        deps.add(store, f"task:{a}", f"task:{a}")
    with pytest.raises(ValueError, match="does not exist"):
        deps.add(store, f"task:{a}", "task:99999")
    with pytest.raises(ValueError):
        deps.add(store, f"task:{a}", "nonsense")
    # A plan's own order counts too: a step cannot wait on what waits, in its plan, on it.
    g = goals.create(store, title="Plan the trip", outcome="The trip is planned",
                     checklist=[{"id": "a", "text": "Pick dates", "kind": "read"},
                                {"id": "b", "text": "Book flights", "kind": "action", "after": ["a"]}])
    with pytest.raises(ValueError, match="loop"):
        deps.add(store, f"step:{g['id']}:a", f"step:{g['id']}:b")


def test_a_waiter_whose_dependency_failed_is_held_and_offered_once(store, monkeypatch):
    tid = _task(store, "Get the signed form")
    rid = _ask(store, tid, "get the signed form back")
    e = _todo(store, "File the signed form")
    deps.add(store, f"todo:{e['id']}", f"task:{tid}")
    store.set_state(rid, "rejected")
    (f,) = _ready(store)
    assert "Held up" in f["note"] and deps.held(store, f"todo:{e['id']}")
    deps.sweep(store)
    deps.settle(store, f"task:{tid}")
    assert len(_ready(store)) == 1
    offers = []

    async def offer(manager, item, *, origin, now=None):
        offers.append((origin, item))
        return [123]
    from inkbox_claude.gate import suggestions
    monkeypatch.setattr(suggestions, "offer", offer)
    assert asyncio.run(deps.on_ready(SimpleNamespace(store=store), f)) == "offered"
    assert len(offers) == 1 and offers[0][1]["title"].startswith("Held up")
    # Still held: its own card path does not offer it again.
    assert asyncio.run(todos.forward(SimpleNamespace(store=store), int(e["id"]))) == "held"
    assert len(offers) == 1


def test_a_held_entry_is_neither_dispatched_nor_started(store):
    tid = _task(store, "Wait for the quote")
    mine = _todo(store, "Summarize the quote", path="bot")
    his = _todo(store, "Approve the quote", path="owner")
    deps.add(store, f"todo:{mine['id']}", f"task:{tid}")
    deps.add(store, f"todo:{his['id']}", f"task:{tid}")
    m = SimpleNamespace(store=store)
    assert asyncio.run(todos.start(m, int(mine["id"]))) is False
    assert asyncio.run(todos.forward(m, int(his["id"]))) == "held"
    assert todos.get(store, int(mine["id"]))["forwarded"] == "" and todos.get(store, int(his["id"]))["forwarded"] == ""


def test_when_it_clears_each_entry_goes_down_its_own_path(store, monkeypatch):
    tid = _task(store, "Wait for the quote")
    mine = _todo(store, "Summarize the quote", path="bot")
    his = _todo(store, "Approve the quote", path="owner")
    deps.add(store, f"todo:{mine['id']}", f"task:{tid}")
    deps.add(store, f"todo:{his['id']}", f"task:{tid}")
    seen = []

    async def start(manager, todo_id):
        seen.append(("start", todo_id))
        return True

    async def forward(manager, todo_id, *, now=None):
        seen.append(("forward", todo_id))
        return "card"
    monkeypatch.setattr(todos, "start", start)
    monkeypatch.setattr(todos, "forward", forward)
    store.set_task_state(tid, "done")
    rows = _ready(store)
    assert len(rows) == 2
    for f in rows:
        asyncio.run(deps.on_ready(SimpleNamespace(store=store), f))
    assert sorted(seen) == sorted([("start", int(mine["id"])), ("forward", int(his["id"]))])


def test_the_followups_inbox_event_carries_its_origin(store):
    tid = _task(store, "Collect the figures")
    e = _todo(store, "Send the summary")
    link = deps.add(store, f"todo:{e['id']}", f"task:{tid}")
    store.set_task_state(tid, "done")
    (f,) = _ready(store)
    queued = []
    fake = SimpleNamespace(store=store, queue_timer=lambda chat, source, meta, body="": queued.append(
        (chat, source, meta, body)) or True)
    assert GateSessionManager.release_followup(fake, f) is True
    chat, source, meta, body = queued[0]
    assert (chat, source, meta["followup_id"]) == (OWNER_THREAD, f"followup:{f['id']}", f["id"])
    origin = meta["origin"]
    assert origin["finished"] == f"task:{tid}" and origin["waiter"] == f"todo:{e['id']}"
    assert origin["followup_id"] == f["id"] and origin["link_id"] == link["id"] and origin["kind"] == "finished"
    assert "Send the summary" in body


def test_a_restart_between_the_clearing_and_the_firing_still_fires_exactly_once(path):
    first = Store(path)             # not listening: the finish is never announced (a restart cut it off)
    tid = _task(first, "Collect the figures")
    e = todos.add(first, "Send the summary", "Work")
    deps.add(first, f"todo:{e['id']}", f"task:{tid}")
    first.set_task_state(tid, "done")
    assert _ready(first) == []
    second = Store(path)            # after the restart: the follow-up loop's safety net finds it once
    assert len(deps.sweep(second)) == 1
    assert deps.sweep(second) == []
    third = Store(path)             # another restart before the follow-up ran: still one, still pending
    assert deps.sweep(third) == [] and len(_ready(third)) == 1
    (f,) = third.due_followups()
    assert third.mark_followup_fired(f["id"]) is True and Store(path).mark_followup_fired(f["id"]) is False


def test_a_set_time_is_a_timer_and_clears_its_waiters_when_it_comes(store):
    e = _todo(store, "Call back about the lease")
    at = int(time.time()) + 1
    deps.add(store, f"todo:{e['id']}", f"time:{at}")
    (timer,) = [f for f in store.pending_followups() if f["kind"] == deps.WAIT_KIND]
    assert timer["due_at"] == at and _ready(store) == []
    time.sleep(1.2)
    deps.sweep(store)               # a set time is left to its own timer
    assert _ready(store) == []
    asyncio.run(deps.time_fired(SimpleNamespace(store=store), timer))
    assert len(_ready(store)) == 1


def test_a_reply_on_a_task_clears_a_wait_on_it(store):
    tid = _task(store, "Ask the landlord")
    e = _todo(store, "Sign the lease")
    deps.add(store, f"todo:{e['id']}", f"reply:{tid}")
    store.task_event(tid, "note", "asked")
    assert _ready(store) == []
    time.sleep(0.01)
    store.task_event(tid, "inbound", "Yes, that works.")
    assert len(_ready(store)) == 1


def test_raise_followup_raises_once_per_key(store):
    g = goals.create(store, title="Keep the garden tidy", outcome="The garden is tidy")
    one = deps.raise_followup(store, f"goal:{g['id']}", "a new note about the garden", {"kind": "code"}, key="note:1")
    again = deps.raise_followup(store, f"goal:{g['id']}", "a new note about the garden", {"kind": "code"}, key="note:1")
    assert one and again is None and len(_ready(store)) == 1
    assert deps.event_meta(store, store.get_followup(one))["origin"]["kind"] == "code"


def test_the_owner_sets_and_clears_a_wait_from_the_console(store):
    tid = _task(store, "Get the quote")
    e = _todo(store, "Approve the quote")
    out = console_api.set_wait(store, {"waiter": f"todo:{e['id']}", "on": f"task:{tid}"})
    assert out["ok"] and [w["ref"] for w in out["waits_on"]] == [f"task:{tid}"]
    assert out["waits_on"][0]["name"] == "Get the quote" and out["waits_on"][0]["state"] == "open"
    task_row = console_api.task(store, tid)
    assert [w["ref"] for w in task_row["waited_by"]] == [f"todo:{e['id']}"]
    (row,) = [r for r in todos.view(store, "Work") if r["id"] == int(e["id"])]
    assert [w["ref"] for w in row["waits_on"]] == [f"task:{tid}"]
    with pytest.raises(console_api.ValidationError):
        console_api.set_wait(store, {"waiter": f"todo:{e['id']}", "on": "task:424242"})
    cleared = console_api.clear_wait(store, {"id": out["id"]})
    assert cleared["waits_on"] == [] and len(_ready(store)) == 1      # it was the last: it goes on now


def test_goal_plans_schedule_exactly_as_before(store):
    plan = [{"id": "a", "text": "Pick dates", "kind": "read", "hours": 1},
            {"id": "b", "text": "Book flights", "kind": "action", "after": ["a"], "hours": 2},
            {"id": "c", "text": "Book a hotel", "kind": "action", "after": ["a"], "hours": 1}]
    g = goals.create(store, title="Plan the trip", outcome="The trip is planned", checklist=plan)
    now = time.time()
    before = goalplan.view(goals.get(store, g["id"])["checklist"], now)
    tid = _task(store, "Get the travel budget approved")
    deps.add(store, f"step:{g['id']}:c", f"task:{tid}")
    after = goalplan.view(goals.get(store, g["id"])["checklist"], now)
    assert before == after
    # The plan's own order reads through the same API, never copied into the record.
    assert [(w["ref"], w["origin"]) for w in deps.waits_on(store, f"step:{g['id']}:b")] == [(f"step:{g['id']}:a", "plan")]
    assert {w["ref"] for w in deps.waited_by(store, f"step:{g['id']}:a")} == {f"step:{g['id']}:b", f"step:{g['id']}:c"}
    assert deps.held(store, f"step:{g['id']}:c") and not deps.held(store, f"step:{g['id']}:b")
    assert deps._rows(store, "SELECT COUNT(*) AS n FROM waits")[0]["n"] == 1
