"""The Event inbox gives each event a short subject and what became of it, and tells the console's stream when an
event arrives or moves (console/inboxfacts.py, console/timerstate.py).

The owner (2026-12-21) likes an inbox whose rows read: who, a short subject in a few words, a muted preview; an
opened row shows the outcome and links to what was made. The subject is the name of what the event belongs to or
starts, from the stored records, never the message cut short; the outcome is the request it became. And the page
used to re-read every 20 seconds because nothing announced a new event.

Every person, chat, schedule, goal and text here is made up."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude.console import api, events, timerstate
from inkbox_claude.gate import goals
from inkbox_claude.gate.store import Store

PR = "https://github.com/example-org/example-repo/pull/12"


@pytest.fixture
def store(tmp_path, monkeypatch):
    # The stream's hint state is the process's: each test starts with none armed and no loop from another test.
    monkeypatch.setattr(timerstate, "_inbox_armed", False)
    monkeypatch.setattr(timerstate, "_inbox_ids", set())
    monkeypatch.setattr(events, "_LOOP", None)
    return Store(str(tmp_path / "gate.db"))


def test_a_hint_armed_on_a_loop_that_stopped_is_armed_again(store, monkeypatch):
    told = []
    monkeypatch.setattr(events, "publish", lambda kind, payload: told.append((kind, payload)))
    monkeypatch.setattr(timerstate, "INBOX_COALESCE_S", 0.02)
    monkeypatch.setattr(timerstate, "_inbox_armed", True)
    monkeypatch.setattr(timerstate, "_inbox_armed_at", 0.0)
    timerstate.listen()

    async def go():
        _message(store, "m1", "after a stopped loop")
        await asyncio.sleep(0.1)

    asyncio.run(go())
    assert [k for k, _ in told] == ["inbox.changed"]


def _request(store, summary, *, state="done", task_id=None, inbound_id=None, status=None, chat="chat-a"):
    tid = task_id or store.create_task(summary)["id"]
    req = store.create_request(chat_id=chat, sender="person-1", sender_name="Mira Quell", mode="telegram",
                               subject="", original_message=summary, summary=summary, scopes=[], prompt=summary,
                               state="pending", task_id=tid, inbound_id=inbound_id)
    if state != "pending":
        store.set_state(req.id, state, status=status or {})
    return store.get_request(req.id)


def _events(view):
    return {e["id"]: e for lane in view["lanes"] for e in lane["events"]}


def _message(store, key, body, *, chat="chat-a", meta=None, mode="telegram"):
    eid = store.insert_inbox_event(chat, "telegram", key, mode, body, {"sender": "person-1", **(meta or {})})
    return eid


def _turn(store, event_ids, body, chat="chat-a"):
    """What the gate does with one turn: take the events, keep the inbound message at the newest's arrival time."""
    for eid in event_ids:
        assert store.claim_inbox_event(eid)
    newest = store.inbox_event(event_ids[-1])
    mid = store.add_message(chat, "inbound", body, "telegram")
    store.record_inbound_arrival(mid, arrived_at=float(newest["created_at"]), sender="person-1", chat_id=chat)
    return mid


def _finish(store, event_ids):
    for eid in event_ids:
        store.finish_inbox_event(eid, "done")


# -- subject --------------------------------------------------------------------------------------------------

def test_a_message_that_started_a_request_is_named_by_the_request_and_shows_what_it_made(store):
    eid = _message(store, "m1", "hey can you fix the leaderboard counting two runs as one long run before sunday?")
    mid = _turn(store, [eid], "hey can you fix the leaderboard")
    req = _request(store, "Fix the leaderboard double count", inbound_id=mid,
                   status={"summary": "Merged the fix for the double count.", "code": {"pr": PR, "state": "done"},
                           "finished_at": time.time()})
    _finish(store, [eid])
    ev = _events(api.inbox_view(store))[eid]
    assert ev["subject"] == "Fix the leaderboard double count"
    out = ev["outcome"]
    assert out["state"] == "done"
    assert out["result"] == "Merged the fix for the double count."
    assert out["made"] and out["made"][0]["link"] == PR and out["made"][0]["name"]
    assert out["task_id"] and "#" not in json.dumps({k: v for k, v in out.items() if k != "task_id"})
    assert str(req.id) not in out["result"]


def test_every_message_of_one_turn_shows_the_request_that_turn_started(store):
    first = _message(store, "m1", "one more thing")
    second = _message(store, "m2", "the share card shows the wrong date too")
    mid = _turn(store, [first, second], "one more thing\n\nthe share card shows the wrong date too")
    _request(store, "Correct the share card date", inbound_id=mid, state="running")
    _finish(store, [first, second])
    shown = _events(api.inbox_view(store))
    assert shown[first]["subject"] == shown[second]["subject"] == "Correct the share card date"
    assert shown[first]["outcome"]["state"] == shown[second]["outcome"]["state"] == "running"


def test_a_message_folded_into_a_running_request_shows_that_request(store):
    running = _request(store, "Draft the race day note", state="running")
    eid = _message(store, "m1", "also mention the new start time")
    store.mark_steered_message(store.add_message("chat-a", "inbound", "also", "telegram"), running, inbox_ids=[eid])
    ev = _events(api.inbox_view(store))[eid]
    assert ev["subject"] == "Draft the race day note"
    assert ev["outcome"]["state"] == "running"


def test_a_message_with_no_record_has_an_empty_subject_never_its_own_words_cut(store):
    eid = _message(store, "m1", "Are you around later? I have a long question about the route privacy settings.")
    ev = _events(api.inbox_view(store))[eid]
    assert ev["subject"] == ""
    assert "outcome" not in ev
    assert ev["preview"].startswith("Are you around later?")     # the preview is as it was


def test_a_mail_is_named_by_its_own_subject_line(store):
    eid = store.insert_inbox_event("mail-a", "email", "e1", "email", "Hi, attached is the invoice for November.",
                                   {"sender": "billing@example.com", "subject": "Invoice for the timing deposit"})
    assert _events(api.inbox_view(store))[eid]["subject"] == "Invoice for the timing deposit"


def test_a_schedule_run_is_named_by_its_schedule(store):
    tid = store.create_task("Weekly digest")["id"]
    sched = store.create_schedule(chat_id="owner", task_id=tid, title="Friday running club digest",
                                  prompt="Summarise the week", kind="every", scopes=[], timezone="America/New_York",
                                  report_mode="changed", cadence_kind="every", cadence={"minutes": 60},
                                  report_every_time=False, origin_mode="console", origin_chat_id="owner")
    req = _request(store, "Summarise the week", task_id=tid, status={"summary": "Nothing new this week."})
    eid = store.insert_inbox_event("owner", "schedule", "s1", "schedule", "Summarise the week",
                                   {"schedule_id": sched.id, "request_id": req.id}, kind="timer")
    ev = _events(api.inbox_view(store))[eid]
    assert ev["subject"] == "Friday running club digest"
    assert ev["outcome"]["state"] == "done" and ev["outcome"]["result"] == "Nothing new this week."


def test_a_goal_event_is_named_by_its_goal(store):
    goals._ensure(store)
    g = goals.create(store, title="Ten new club members", outcome="Ten new members by spring")
    eid = store.insert_inbox_event("owner", "goal", "g1", "goal", "Ten new club members: look", {"goal_id": g["id"]},
                                   kind="goal")
    assert _events(api.inbox_view(store))[eid]["subject"] == "Ten new club members"


def test_a_proof_review_is_named_by_its_caption(store):
    meta = {"followup_id": 0, "proof": {"caption": "New share card layout", "about": "the share card"}}
    eid = store.insert_inbox_event("owner", "proof", "p1", "proof", "Approved", meta, kind="timer")
    ev = _events(api.inbox_view(store))[eid]
    assert ev["kind"] == "proof" and ev["subject"] == "New share card layout"


def test_a_follow_up_is_named_by_its_task_and_shows_the_run_it_started(store):
    tid = store.create_task("Chase the venue booking")["id"]
    fid, _ = store.add_followup(task_id=tid, request_id=0, chat_id="owner", requester="Mira Quell", scopes=[],
                             due_at=time.time() - 5, note="Check whether the venue replied")
    store.mark_followup_fired(fid)
    _request(store, "Follow-up: Check whether the venue replied", task_id=tid, state="running")
    eid = store.insert_inbox_event("owner", "followup", "f1", "followup", "Check whether the venue replied",
                                   {"followup_id": fid}, kind="timer")
    ev = _events(api.inbox_view(store))[eid]
    assert ev["subject"] == "Chase the venue booking"
    assert ev["outcome"]["state"] == "running"


def test_existing_fields_are_unchanged(store):
    eid = _message(store, "m1", "hello there")
    ev = _events(api.inbox_view(store))[eid]
    for key in ("id", "status", "kind", "kind_label", "surface", "where", "from", "own", "quote", "preview",
                "attempts", "error", "created_at", "chars", "started_at", "finished_at"):
        assert key in ev
    assert ev["preview"] == "hello there" and ev["status"] == "pending" and ev["kind"] == "message"


# -- the stream ------------------------------------------------------------------------------------------------

def test_an_event_arriving_and_moving_is_told_to_the_stream_as_one_hint(store, monkeypatch):
    told = []
    monkeypatch.setattr(events, "publish", lambda kind, payload: told.append((kind, payload)))
    monkeypatch.setattr(timerstate, "INBOX_COALESCE_S", 0.05)
    timerstate.listen()

    async def go():
        eid = _message(store, "m1", "new message")
        store.claim_inbox_event(eid)
        store.finish_inbox_event(eid, "done")
        await asyncio.sleep(0.15)
        return eid

    eid = asyncio.run(go())
    inbox = [p for k, p in told if k == "inbox.changed"]
    assert inbox == [{"ids": [eid]}]


def test_an_inbox_change_from_a_worker_thread_reaches_the_loop(store, monkeypatch):
    told = []
    monkeypatch.setattr(events, "publish", lambda kind, payload: told.append((kind, payload)))
    monkeypatch.setattr(timerstate, "INBOX_COALESCE_S", 0.05)
    timerstate.listen()

    async def go():
        monkeypatch.setattr(events, "_LOOP", asyncio.get_running_loop())
        eid = await asyncio.to_thread(_message, store, "m1", "from a thread")
        await asyncio.sleep(0.15)
        return eid

    eid = asyncio.run(go())
    assert ("inbox.changed", {"ids": [eid]}) in told


def test_no_stream_open_means_nothing_is_held(store, monkeypatch):
    monkeypatch.setattr(events, "_LOOP", None)
    timerstate.listen()
    _message(store, "m1", "nobody listening")      # no loop: told to no one, and nothing raises
    assert not timerstate._inbox_armed
