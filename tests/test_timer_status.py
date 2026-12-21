"""A timer's status as the console shows it (console/timerstate.py), and the live updates that keep it true.

The owner, 2026-12-21, of the Timers page: "what does waiting on you mean??? ... if i approve a task, it has to
read as approved." A follow-up's stored status "pending" means "set, not fired yet"; it is never "waiting on
you". Each shown state is derived from the record when it is read, by one function, and a schedule or follow-up
that changes (wherever it was answered) is announced on the console's event stream. Made-up titles and notes."""

from __future__ import annotations

import asyncio
import time

import pytest

from inkbox_claude.console import api, events, timerstate
from inkbox_claude.gate.store import Store

from tests.test_console_schedules import FakeManager, _make_schedule

NOW = 1_800_000_000.0


def _row(**kw):
    base = {"id": 7, "task_id": 1, "status": "pending", "due_at": NOW + 3600, "fired_at": None, "result": "",
            "kind": ""}
    base.update(kw)
    return base


# -- one test per state ----------------------------------------------------------------------------

def test_not_fired_yet_is_scheduled_with_its_time():
    s = timerstate.followup_status(_row(), None, NOW)
    assert (s["state"], s["label"], s["at"]) == ("scheduled", "Scheduled", NOW + 3600)
    assert s["request_id"] is None


def test_past_its_time_not_fired_is_due_now():
    s = timerstate.followup_status(_row(due_at=NOW - 5), None, NOW)
    assert (s["state"], s["label"]) == ("due", "Due now")


@pytest.mark.parametrize("run_state", ["approved", "queued", "running"])
def test_fired_with_its_run_going_is_running(run_state):
    s = timerstate.followup_status(_row(status="fired", fired_at=NOW - 10), {"id": 55, "state": run_state}, NOW)
    assert (s["state"], s["label"], s["at"]) == ("running", "Running", NOW - 10)


@pytest.mark.parametrize("run_state", ["pending", "waiting_owner"])
def test_fired_with_its_run_held_for_his_yes_waits_on_him_and_names_the_request(run_state):
    s = timerstate.followup_status(_row(status="fired", fired_at=NOW - 10), {"id": 55, "state": run_state}, NOW)
    assert (s["state"], s["label"], s["request_id"]) == ("waiting", "Waiting on you", 55)


def test_fired_and_finished_is_done():
    assert timerstate.followup_status(_row(status="fired", fired_at=NOW - 10), {"id": 55, "state": "done"},
                                      NOW)["label"] == "Done"
    # A timer the gate runs itself (a proof review, a goal's timer) has no run request: its firing is the end.
    assert timerstate.followup_status(_row(status="fired", fired_at=NOW - 10, kind="proof"), None,
                                      NOW)["label"] == "Done"


def test_fired_and_declined_is_declined():
    s = timerstate.followup_status(_row(status="fired", fired_at=NOW - 10), {"id": 55, "state": "rejected"}, NOW)
    assert s["label"] == "Declined"


def test_failed_carries_what_failed():
    s = timerstate.followup_status(_row(status="failed", fired_at=NOW - 10, result="original request is missing"),
                                   None, NOW)
    assert (s["state"], s["label"], s["reason"]) == ("failed", "Failed", "original request is missing")


def test_cancelled_is_cancelled():
    assert timerstate.followup_status(_row(status="cancelled"), None, NOW)["label"] == "Cancelled"


def test_no_stored_status_ever_reads_waiting_on_you_by_itself():
    for status in ("pending", "fired", "failed", "cancelled", ""):
        assert timerstate.followup_status(_row(status=status, fired_at=NOW - 1), None, NOW)["label"] != "Waiting on you"


# -- the read route ----------------------------------------------------------------------------------

def _store(tmp_path):
    return Store(str(tmp_path / "gate.db"))


def _request(store, task_id, *, state="done", summary="Ask for the weekly note"):
    return store.create_request(chat_id="c1", sender="u1", sender_name="Robin Vale", mode="dm", subject="",
                                original_message="x", summary=summary, scopes=["web"], prompt="x",
                                state=state, task_id=task_id)


def test_followups_route_shows_a_set_timer_as_scheduled(tmp_path):
    store = _store(tmp_path)
    tid = store.create_task("Weekly note")["id"]
    req = _request(store, tid)
    due = time.time() + 7 * 3600
    store.add_followup(task_id=tid, request_id=req.id, chat_id="c1", requester="u1", scopes=["web"],
                       due_at=due, note="Post the weekly note in the club chat")
    row = api.followups_view(store)["rows"][0]
    assert (row["state"], row["state_label"], row["at"]) == ("scheduled", "Scheduled", due)


def test_followups_route_finds_the_run_a_fired_timer_started(tmp_path):
    store = _store(tmp_path)
    tid = store.create_task("Weekly note")["id"]
    req = _request(store, tid)
    fid, _ = store.add_followup(task_id=tid, request_id=req.id, chat_id="c1", requester="u1", scopes=["web"],
                                due_at=time.time() + 600, note="Check the note went out")
    assert store.mark_followup_fired(fid)
    run = _request(store, tid, state="pending", summary="Follow-up: Check the note went out")
    store.finish_followup(fid, "Waiting for confirmation.")
    row = api.followups_view(store)["rows"][0]
    assert (row["state_label"], row["answer_request_id"]) == ("Waiting on you", run.id)
    store.set_state(run.id, "done")
    row = api.followups_view(store)["rows"][0]
    assert (row["state_label"], row["answer_request_id"]) == ("Done", None)


# -- approving a proposed schedule changes what the Timers route returns ------------------------------

def test_approving_a_proposed_schedule_reads_as_scheduled_with_its_next_run(tmp_path):
    manager = FakeManager(_store(tmp_path))
    schedule = _make_schedule(manager.store, title="Remind the board", state="proposed",
                              cadence_kind="every", cadence={"minutes": 240})
    before = next(r for r in api.schedule_list(manager.store, manager.schedules)["schedules"] if r["id"] == schedule.id)
    assert before["needs_approval"] and before["state_label"] == "Needs your yes" and before["next_run"] is None
    asyncio.run(manager.schedules.decide(schedule.id, True, tapped=True))
    after = next(r for r in api.schedule_list(manager.store, manager.schedules)["schedules"] if r["id"] == schedule.id)
    assert not after["needs_approval"]
    assert after["state"] == "active" and after["state_label"] == "Scheduled"
    assert after["next_run"] and after["next_run_text"]


# -- the change is announced -------------------------------------------------------------------------

@pytest.fixture
def heard(monkeypatch):
    got = []
    monkeypatch.setattr(events, "publish_soon", lambda kind, payload: got.append((kind, payload)))
    added = timerstate.on_change not in Store.CHANGE_LISTENERS
    timerstate.listen()
    yield got
    if added:
        Store.CHANGE_LISTENERS.remove(timerstate.on_change)


def test_approving_a_schedule_anywhere_announces_it(tmp_path, heard):
    manager = FakeManager(_store(tmp_path))
    schedule = _make_schedule(manager.store, title="Remind the board", state="proposed")
    heard.clear()
    asyncio.run(manager.schedules.decide(schedule.id, True))
    assert ("schedules.changed", {"id": schedule.id}) in heard


def test_a_follow_up_set_fired_and_finished_is_announced(tmp_path, heard):
    store = _store(tmp_path)
    tid = store.create_task("Weekly note")["id"]
    req = _request(store, tid)
    fid, _ = store.add_followup(task_id=tid, request_id=req.id, chat_id="c1", requester="u1", scopes=["web"],
                                due_at=time.time() + 600, note="Check")
    assert ("followups.changed", {"id": fid}) in heard
    heard.clear()
    store.mark_followup_fired(fid)
    store.finish_followup(fid, "Sent.")
    assert heard.count(("followups.changed", {"id": fid})) == 2


def test_a_code_timer_polling_is_not_announced(tmp_path, heard):
    manager = FakeManager(_store(tmp_path))
    schedule = _make_schedule(manager.store, title="Watch the feed")
    heard.clear()
    manager.store.update_schedule(schedule.id, last_run=time.time(), run_count=3, next_run=time.time() + 60)
    assert not [h for h in heard if h[0] == "schedules.changed"]


def test_a_request_that_changes_state_is_announced(tmp_path, heard):
    store = _store(tmp_path)
    tid = store.create_task("Weekly note")["id"]
    req = _request(store, tid, state="approved")
    heard.clear()
    store.set_state(req.id, "done")
    assert ("request.state_changed", {"id": req.id}) in heard


def test_other_change_kinds_are_not_announced_by_this_listener(heard):
    timerstate.on_change(None, "task", 3)
    timerstate.on_change(None, "proof", "k")
    assert heard == []


# -- what a row shows beside its status -------------------------------------------------------------

def test_a_follow_up_row_carries_its_short_name_asker_channel_and_message(tmp_path):
    store = _store(tmp_path)
    tid = store.create_task("@helper remind the club to post the weekly note")["id"]
    store.set_display_title(tid, "Remind the club about the note", "model")
    req = _request(store, tid)
    note = 'Post in the club chat a reminder. Plain text, e.g. "Reminder: the weekly note goes out today."'
    store.add_followup(task_id=tid, request_id=req.id, chat_id="c1", requester="u1", scopes=["web"],
                       due_at=time.time() + 3600, note=note)
    row = api.followups_view(store)["rows"][0]
    assert row["name"] == "Remind the club about the note"
    assert row["asked_by"] == "Robin Vale"
    assert row["message"] == "Reminder: the weekly note goes out today."
    assert row["note"] == note and row["kind"] == ""


def test_the_message_is_the_text_after_exactly_this_text():
    note = "Post the schedule in the board chat exactly this text:\n\nSpring dates\n\nJan 20: board meeting"
    assert timerstate.followup_message(note) == "Spring dates\n\nJan 20: board meeting"
    assert timerstate.followup_message("Check whether the form went out") == ""


def test_a_cancelled_follow_up_says_why_from_its_task_note(tmp_path):
    store = _store(tmp_path)
    tid = store.create_task("Weekly note")["id"]
    req = _request(store, tid)
    fid, _ = store.add_followup(task_id=tid, request_id=req.id, chat_id="c1", requester="u1", scopes=["web"],
                                due_at=time.time() + 3600, note="Post the note")
    store.cancel_followup(fid)
    store.task_event(tid, "note", "Follow-up timer cancelled: it duplicated the active schedule for the same job.")
    row = api.followups_view(store)["rows"][0]
    assert row["state_label"] == "Cancelled"
    assert row["reason"].startswith("Follow-up timer cancelled: it duplicated")


def test_a_schedule_row_says_where_it_goes(tmp_path):
    manager = FakeManager(_store(tmp_path))
    schedule = _make_schedule(manager.store, title="Remind the board")
    row = next(r for r in api.schedule_list(manager.store, manager.schedules)["schedules"] if r["id"] == schedule.id)
    assert row["surface"] == "Console" and "where" in row


# -- the schedule list is not slow --------------------------------------------------------------------

def test_the_capability_scan_is_kept_by_its_exact_inputs(monkeypatch):
    from inkbox_claude.gate import schedprop
    calls = []
    real = schedprop._missing_capabilities
    monkeypatch.setattr(schedprop, "_missing_capabilities", lambda p, g: calls.append(p) or real(p, g))
    schedprop._MISSING_MEMO.clear()
    first = schedprop.missing_capabilities("check the team page", ["web"])
    assert schedprop.missing_capabilities("check the team page", ["web"]) == first
    assert len(calls) == 1
    schedprop.missing_capabilities("check the team page and post it", ["web"])
    schedprop.missing_capabilities("check the team page", ["web", "memory_read"])
    assert len(calls) == 3
