"""The scheduler core: propose/decide/edit/action, firing, finishing a run, and
notice text -- against the real SQLite store, with the schedprop seam faked
(schedprop.py is another package's file and does not exist in this tree)."""

from __future__ import annotations

import asyncio
import time
import types

import pytest

import inkbox_claude.gate as gate_pkg
from inkbox_claude.gate import schedules as sched_mod
from inkbox_claude.gate.scopes import tools_for
from inkbox_claude.gate.store import Store


class FakeSchedprop:
    """A stand-in for schedprop.py. Labels are deterministic words so tests can
    assert on exact notice text without caring about scopes.yaml content."""

    LABELS = {"web": "read public web pages", "contacts": "look up and edit contacts",
             "calendar": "look at the calendar"}

    def format_proposal(self, schedule):
        return f"[proposal] {schedule.title}"

    def labels(self, scopes):
        return " and ".join(self.LABELS.get(s, s) for s in scopes)

    def missing_capabilities(self, prompt, scopes):
        # "contacts" is treated as required whenever the prompt says "contact"
        # and the schedule was not granted it -- enough to drive the refusal tests.
        if "contact" in prompt.lower() and "contacts" not in scopes:
            return ["contacts"]
        return []

    def default_report_every_time(self, prompt, cadence_kind):
        # Deterministic stand-in for the real word-matching default: a prompt
        # that says "digest" hears every time, anything else falls back to
        # the once-vs-repeating rule the real function also uses.
        if "digest" in prompt.lower():
            return True
        return cadence_kind == "once"

    def capability_match(self, text):
        for name, label in self.LABELS.items():
            if label in (text or "").lower() or name in (text or "").lower():
                return name
        return None


@pytest.fixture(autouse=True)
def fake_schedprop(monkeypatch):
    fake = FakeSchedprop()
    monkeypatch.setattr(gate_pkg, "schedprop", fake, raising=False)
    return fake


class FakeManager:
    def __init__(self, store):
        self.store = store
        self.notices = []     # (schedule, text)
        self.approver_texts = []
        self.executed = []

    async def send_schedule_notice(self, schedule, text):
        self.notices.append((schedule, text))
        return self.store.add_message(schedule.origin_chat_id or "owner", "outbound", text,
                                      schedule.origin_mode or "imessage", role="notice",
                                      schedule_id=schedule.id)

    async def send_to_approver(self, text):
        self.approver_texts.append(text)

    async def execute(self, req):
        # The real manager marks a request 'running' before the executor runs and
        # 'done'/'failed' once it returns; a fake that never does leaves the row
        # 'approved' forever, which looks like an overlapping run to the next tick.
        self.store.set_state(req.id, "running")
        self.executed.append(req)


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "gate.db"))
    manager = FakeManager(store)
    service = sched_mod.ScheduleService(manager)
    task = store.create_task("schedule test")
    return store, manager, service, task["id"]


async def _propose(service, task_id, **over):
    kw = dict(owner=True, chat_id="owner", task_id=task_id, title="Team total watch",
             prompt="check the team page", cadence_kind="every", cadence={"minutes": 240},
             scopes=["web"], origin_mode="imessage", origin_chat_id="owner")
    kw.update(over)
    return await service.propose(**kw)


def test_self_serve_is_reading_and_messaging_only():
    assert sched_mod.self_serve(["imessage_send"]) and sched_mod.self_serve(["web", "email_send"])
    assert not sched_mod.self_serve(["lakeside_drive_write"]) and not sched_mod.self_serve(["web", "coolify_control"])
    assert not sched_mod.self_serve([])
    assert sched_mod.starts_unasked("once", ["imessage_send"])
    assert not sched_mod.starts_unasked("every", ["imessage_send"]), "recurring work is still proposed"
    assert not sched_mod.starts_unasked("once", ["lakeside_drive_write"])


@pytest.mark.asyncio
async def test_a_self_serve_reminder_starts_without_a_proposal(env):
    """"Remind me in 12 hours": Robin's own one-shot, able to do nothing beyond messaging
    him. With auto_start it is active at once and he hears when, instead of a "reply yes"
    that sat unanswered until its time had passed."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    store, manager, service, task_id = env
    at = (datetime.now(ZoneInfo("America/New_York")) + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M")
    schedule = await _propose(service, task_id, title="Lunch with Anirudh reminder",
                              prompt="Send Robin an iMessage reminding him to have lunch with Anirudh.",
                              cadence_kind="once", cadence={"at": at}, scopes=["imessage_send"], auto_start=True)
    assert schedule.state == "active" and schedule.next_run is not None
    assert manager.notices[-1][1].startswith("Scheduled for"), manager.notices[-1][1]
    # Without auto_start the same ask is still a proposal, as before.
    plain = await _propose(service, task_id, title="Another reminder", cadence_kind="once",
                           cadence={"at": at}, scopes=["imessage_send"])
    assert plain.state == "proposed"


@pytest.mark.asyncio
async def test_a_once_proposal_whose_time_passed_ends_at_once(env):
    """Unanswered past its moment, a one-time proposal is over then, not after the
    24-hour rule has also run out."""
    import time as _time
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    store, manager, service, task_id = env
    at = (datetime.now(ZoneInfo("America/New_York")) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M")
    schedule = await _propose(service, task_id, cadence_kind="once", cadence={"at": at}, scopes=["imessage_send"])
    assert schedule.state == "proposed"
    await service.expire_stale_proposals(24 * 3600, now=_time.time() + 5 * 60)
    assert store.get_schedule(schedule.id).state == "proposed", "its moment has not come yet"
    await service.expire_stale_proposals(24 * 3600, now=_time.time() + 60 * 60)
    assert store.get_schedule(schedule.id).state == "ended"
    assert "time has passed" in manager.notices[-1][1]


@pytest.mark.asyncio
async def test_propose_refuses_prompt_naming_tool_outside_scopes(env):
    store, manager, service, task_id = env
    with pytest.raises(ValueError, match="contacts"):
        await _propose(service, task_id, prompt="check the team page, update the contact note",
                       scopes=["web"])


@pytest.mark.asyncio
async def test_propose_sends_proposal_through_notice_seam(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    assert schedule.state == "proposed"
    assert manager.notices[-1] == (schedule, f"[proposal] {schedule.title}")


@pytest.mark.asyncio
async def test_decide_approve_starts_at_cadence_time_not_now(env):
    store, manager, service, task_id = env
    now = time.time()
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    assert activated.state == "active"
    assert activated.next_run is not None
    assert activated.next_run > now  # the cadence's next time, not immediate


@pytest.mark.asyncio
async def test_decide_approve_start_now_runs_immediately(env):
    store, manager, service, task_id = env
    before = time.time()
    schedule = await _propose(service, task_id, start_now=True)
    activated = await service.decide(schedule.id, True)
    assert activated.next_run is not None
    assert activated.next_run <= time.time()
    assert activated.next_run >= before


@pytest.mark.asyncio
async def test_decide_reject_ends_schedule(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    ended = await service.decide(schedule.id, False)
    assert ended.state == "ended"


@pytest.mark.asyncio
async def test_first_run_notifies(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    status = {"ok": True, "result_line": "all clear", "final_status": "all clear",
             "started_at": time.time(), "finished_at": time.time(), "denied": [], "held": False}
    before = len(manager.notices)
    await service.finished(req, status)
    store.set_state(req.id, "done")
    assert len(manager.notices) == before + 1
    assert "All clear" in manager.notices[-1][1]


@pytest.mark.asyncio
async def test_fired_schedule_gets_full_owner_scope_and_keeps_vault_scope(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id, scopes=["web", "vault:areas/school"])
    activated = await service.decide(schedule.id, True)

    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)

    request = manager.executed[-1]
    tools = tools_for(request.scopes)
    assert "vault:areas/school" in request.scopes
    assert any("telegram" in tool for tool in tools)
    assert any(name in tool for tool in tools for name in ("vault_read", "vault_search", "vault_list"))


@pytest.mark.asyncio
async def test_complete_run_same_result_sends_nothing_but_still_logs_a_row(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req1 = manager.executed[-1]
    status = {"ok": True, "result_line": "no change", "final_status": "no change",
             "finished_at": time.time(), "denied": [], "held": False}
    await service.finished(req1, status)
    store.set_state(req1.id, "done")
    runs_before = len(store.schedule_runs(schedule.id))
    notices_before = len(manager.notices)

    updated = store.get_schedule(schedule.id)
    await service._fire(updated, updated.next_run)
    await asyncio.sleep(0)
    req2 = manager.executed[-1]
    await service.finished(req2, dict(status))
    store.set_state(req2.id, "done")

    assert len(store.schedule_runs(schedule.id)) == runs_before + 1
    assert len(manager.notices) == notices_before  # nothing sent: unchanged and not report_every_time


@pytest.mark.asyncio
async def test_complete_run_different_result_sends_short_notice_with_next_time(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req1 = manager.executed[-1]
    await service.finished(req1, {"ok": True, "result_line": "no change", "finished_at": time.time(),
                                  "denied": [], "held": False})
    store.set_state(req1.id, "done")

    updated = store.get_schedule(schedule.id)
    await service._fire(updated, updated.next_run)
    await asyncio.sleep(0)
    req2 = manager.executed[-1]
    await service.finished(req2, {"ok": True, "result_line": "total went up", "finished_at": time.time(),
                                  "denied": [], "held": False})
    store.set_state(req2.id, "done")
    text = manager.notices[-1][1]
    assert "Total went up" in text
    assert "Next check" in text


@pytest.mark.asyncio
async def test_failed_notice_falls_back_to_error_in_plain_words_when_no_result_line(env):
    # wording.failure_in_words classifies this as a network-shaped failure --
    # never the raw error string.
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    await service.finished(req, {"ok": False, "error": "connection refused", "result_line": "",
                                 "final_status": "", "finished_at": time.time(),
                                 "denied": [], "held": False})
    text = manager.notices[-1][1]
    assert "connection refused" not in text
    assert "Service connection failed" in text
    assert "it failed" not in text


@pytest.mark.asyncio
async def test_failed_notice_renders_a_timeout_as_it_took_too_long(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    await service.finished(req, {"ok": False, "error": "timed out after 600s", "result_line": "",
                                 "final_status": "", "finished_at": time.time(),
                                 "denied": [], "held": False})
    text = manager.notices[-1][1]
    assert "Request timed out" in text
    assert "timed out after 600s" not in text


@pytest.mark.asyncio
async def test_failed_notice_falls_back_to_first_sentence_of_final_status_when_no_error(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    await service.finished(req, {"ok": False, "error": "", "result_line": "",
                                 "final_status": "The page would not load. It kept spinning for a while.",
                                 "finished_at": time.time(), "denied": [], "held": False})
    text = manager.notices[-1][1]
    assert "The page would not load." in text
    assert "kept spinning" not in text   # only the first sentence, not the rest


@pytest.mark.asyncio
async def test_failed_notice_never_degenerates_to_bare_it_failed(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    await service.finished(req, {"ok": False, "error": "", "result_line": "", "final_status": "",
                                 "finished_at": time.time(), "denied": [], "held": False})
    text = manager.notices[-1][1]
    assert "it failed" not in text
    assert "could not finish\n\nIt could not finish." in text


@pytest.mark.asyncio
async def test_complete_notice_with_no_result_line_uses_first_sentence_of_final_status(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id, report_every_time=True)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    await service.finished(req, {"ok": True, "result_line": "",
                                 "final_status": "Checked the page. Nothing else to add.",
                                 "finished_at": time.time(), "denied": [], "held": False})
    text = manager.notices[-1][1]
    assert "Checked the page" in text      # the result is in the header (gate/cardrules.py), said once
    assert "Nothing else to add" not in text


@pytest.mark.asyncio
async def test_finished_still_notices_a_paused_mid_flight_run_with_no_next_run_line(env):
    # The owner paused the schedule while a run was in flight. The run's result is still
    # told to him (no silent drop), but with no "Next check" line and the schedule stays
    # paused -- the run finishing does not reactivate anything.
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]

    await service.action(schedule.id, "pause", owner=True)

    before = len(manager.notices)
    await service.finished(req, {"ok": True, "result_line": "found something before the pause landed",
                                 "finished_at": time.time(), "denied": [], "held": False, "changed": True})
    assert len(manager.notices) == before + 1
    text = manager.notices[-1][1]
    assert "Found something before the pause landed" in text
    assert "Next check" not in text
    assert store.get_schedule(schedule.id).state == "paused"


@pytest.mark.asyncio
async def test_finished_uses_reported_changed_true_even_if_text_is_unchanged(env):
    # The model said CHANGED: yes even though result_line/note text is identical to
    # the previous run's -- its judgment is the source of truth, not the text diff.
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req1 = manager.executed[-1]
    await service.finished(req1, {"ok": True, "result_line": "same text", "note": "same note",
                                  "finished_at": time.time(), "denied": [], "held": False, "changed": True})
    store.set_state(req1.id, "done")
    before = len(manager.notices)
    updated = store.get_schedule(schedule.id)
    await service._fire(updated, updated.next_run)
    await asyncio.sleep(0)
    req2 = manager.executed[-1]
    await service.finished(req2, {"ok": True, "result_line": "same text", "note": "same note",
                                  "finished_at": time.time(), "denied": [], "held": False, "changed": True})
    store.set_state(req2.id, "done")
    assert len(manager.notices) == before + 1


@pytest.mark.asyncio
async def test_finished_uses_reported_changed_false_even_if_text_differs(env):
    # The model said CHANGED: no even though the text differs from the previous run's --
    # again, its own judgment wins over the text-diff heuristic.
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req1 = manager.executed[-1]
    await service.finished(req1, {"ok": True, "result_line": "first text", "finished_at": time.time(),
                                  "denied": [], "held": False, "changed": True})
    store.set_state(req1.id, "done")
    before = len(manager.notices)
    updated = store.get_schedule(schedule.id)
    await service._fire(updated, updated.next_run)
    await asyncio.sleep(0)
    req2 = manager.executed[-1]
    await service.finished(req2, {"ok": True, "result_line": "totally different text",
                                  "finished_at": time.time(), "denied": [], "held": False, "changed": False})
    store.set_state(req2.id, "done")
    assert len(manager.notices) == before   # no notice sent despite differing text


@pytest.mark.asyncio
async def test_finished_falls_back_to_text_heuristic_when_changed_absent(env):
    # No "changed" key at all in status (the old contract, or a run whose closing text
    # never matched CHANGED:): falls back to comparing result_line/note text.
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req1 = manager.executed[-1]
    await service.finished(req1, {"ok": True, "result_line": "same text", "finished_at": time.time(),
                                  "denied": [], "held": False})
    store.set_state(req1.id, "done")
    before = len(manager.notices)
    updated = store.get_schedule(schedule.id)
    await service._fire(updated, updated.next_run)
    await asyncio.sleep(0)
    req2 = manager.executed[-1]
    await service.finished(req2, {"ok": True, "result_line": "same text", "finished_at": time.time(),
                                  "denied": [], "held": False})
    store.set_state(req2.id, "done")
    assert len(manager.notices) == before   # text identical, no "changed" key -> no notice


@pytest.mark.asyncio
async def test_report_every_time_always_notifies(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id, report_every_time=True)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    status = {"ok": True, "result_line": "same as before", "finished_at": time.time(),
             "denied": [], "held": False}
    await service.finished(req, status)
    store.set_state(req.id, "done")
    before = len(manager.notices)
    updated = store.get_schedule(schedule.id)
    await service._fire(updated, updated.next_run)
    await asyncio.sleep(0)
    req2 = manager.executed[-1]
    await service.finished(req2, dict(status))
    store.set_state(req2.id, "done")
    assert len(manager.notices) == before + 1


@pytest.mark.asyncio
async def test_denied_tool_records_incomplete_and_names_capability_even_when_ok(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    status = {"ok": True, "result_line": "total changed", "finished_at": time.time(),
             "denied": [{"tool": "mcp__lakeside-drive__list_calendars", "reason": "scope"}], "held": False}
    await service.finished(req, status)
    store.set_state(req.id, "done")
    run = store.last_schedule_run(schedule.id)
    assert run["outcome"] == "incomplete"
    assert not run["complete"]
    text = manager.notices[-1][1]
    assert "could not finish" in text
    assert "look at the calendar" in text
    assert 'let it' in text
    assert '"stop it"' in text


@pytest.mark.asyncio
async def test_first_failure_has_no_pause_warning(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    status = {"ok": False, "error": "timed out", "result_line": "", "final_status": "timed out",
             "finished_at": time.time(), "denied": [], "held": False}
    await service.finished(req, status)
    store.set_state(req.id, "done")
    text = manager.notices[-1][1]
    assert "\n\nNext try: " in text
    assert "pause it" not in text


@pytest.mark.asyncio
async def test_second_consecutive_failure_warns_one_more_miss(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    for _ in range(2):
        await service._fire(activated, activated.next_run)
        await asyncio.sleep(0)
        req = manager.executed[-1]
        status = {"ok": False, "error": "timed out", "result_line": "", "final_status": "timed out",
                 "finished_at": time.time(), "denied": [], "held": False}
        await service.finished(req, status)
        store.set_state(req.id, "done")
        activated = store.get_schedule(schedule.id)
    text = manager.notices[-1][1]
    assert "\n\nNext try: " in text
    assert "One more miss and I will pause it." in text


@pytest.mark.asyncio
async def test_three_consecutive_incomplete_runs_pause_and_then_nothing_fires(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    status = {"ok": False, "error": "boom", "finished_at": time.time(), "denied": [], "held": False}
    current = activated
    for _ in range(3):
        await service._fire(current, current.next_run)
        await asyncio.sleep(0)
        req = manager.executed[-1]
        await service.finished(req, dict(status))
        store.set_state(req.id, "done")
        current = store.get_schedule(schedule.id)
    assert current.state == "paused"
    assert len(manager.approver_texts) == 1
    assert "is paused\n\nThree runs in a row could not finish." in manager.approver_texts[0]
    await service.finished(req, dict(status))
    assert len(manager.approver_texts) == 1
    runs_before = len(manager.executed)
    await service.tick(now=current.next_run or time.time() + 10)
    assert len(manager.executed) == runs_before  # paused: nothing fires


@pytest.mark.asyncio
async def test_status_stop_ends_schedule(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    status = {"ok": True, "stop": True, "result_line": "all done", "finished_at": time.time(),
             "denied": [], "held": False}
    await service.finished(req, status)
    store.set_state(req.id, "done")
    updated = store.get_schedule(schedule.id)
    assert updated.state == "ended"


@pytest.mark.asyncio
async def test_until_ends_schedule_without_running(env):
    store, manager, service, task_id = env
    now = time.time()
    schedule = await _propose(service, task_id, until=now - 1)
    activated = await service.decide(schedule.id, True)
    before = len(manager.executed)
    await service.tick(now=activated.next_run + 5)
    after = store.get_schedule(schedule.id)
    assert after.state == "ended"
    assert len(manager.executed) == before


@pytest.mark.asyncio
async def test_overlap_skip_writes_skipped_row_and_no_notice(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)  # leaves a request in 'approved'
    await asyncio.sleep(0)
    before_notices = len(manager.notices)
    refetched = store.get_schedule(schedule.id)
    await service._fire(refetched, refetched.next_run or time.time())
    await asyncio.sleep(0)
    runs = store.schedule_runs(schedule.id)
    assert runs[0]["outcome"] == "skipped"
    assert len(manager.notices) == before_notices


@pytest.mark.asyncio
async def test_notices_tag_the_message_row_with_schedule_id(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    message_id = await manager.send_schedule_notice(schedule, "a notice")
    tagged = store.schedule_for_message(message_id)
    assert tagged is not None and tagged.id == schedule.id


@pytest.mark.asyncio
async def test_valid_actions_per_state(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    assert set(service.valid_actions(schedule)) == {"approve", "reject", "edit"}
    activated = await service.decide(schedule.id, True)
    assert set(service.valid_actions(activated)) == {"pause", "stop", "run_now", "edit"}
    paused = await service.action(schedule.id, "pause", owner=True)
    assert set(service.valid_actions(paused)) == {"resume", "stop", "run_now", "edit"}
    ended = await service.action(schedule.id, "stop", owner=True)
    assert set(service.valid_actions(ended)) == {"start_again", "edit"}


@pytest.mark.asyncio
async def test_run_now_on_a_paused_schedule_resumes_it_first(env):
    """The console's run_now action on a paused schedule behaves the same as
    chat's "run it now" after a fix: resume (same cadence it already has),
    then fire immediately -- never a run_now that silently does nothing
    because the schedule never left paused."""
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    paused = await service.action(schedule.id, "pause", owner=True)
    assert paused.state == "paused" and paused.next_run is None

    fired = await service.action(schedule.id, "run_now", owner=True)
    assert fired.state == "active"
    assert fired.next_run is not None and fired.next_run <= time.time() + 1


@pytest.mark.asyncio
async def test_action_refuses_invalid_for_state(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    with pytest.raises(ValueError):
        await service.action(schedule.id, "pause", owner=True)  # still proposed, not active


@pytest.mark.asyncio
async def test_pause_clears_next_run_and_resume_recomputes_it(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    assert activated.next_run is not None

    paused = await service.action(schedule.id, "pause", owner=True)
    assert paused.next_run is None

    resumed = await service.action(schedule.id, "resume", owner=True)
    assert resumed.next_run is not None


@pytest.mark.asyncio
async def test_edit_cadence_applies_immediately(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    result = await service.edit(schedule.id, owner=True,
                                changes={"cadence_kind": "daily", "cadence": {"time": "08:00"}})
    assert result["needs_approval"] is False
    assert result["schedule"].cadence_kind == "daily"
    assert result["schedule"].state == "active"


@pytest.mark.asyncio
async def test_edit_prompt_needs_approval(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    before_revision = activated.revision
    result = await service.edit(schedule.id, owner=True, changes={"prompt": "check the other page"})
    assert result["needs_approval"] is True
    assert result["schedule"].state == "proposed"
    assert result["schedule"].revision == before_revision + 1


@pytest.mark.asyncio
async def test_next_run_executor_call_gets_only_last_note_and_timezone(env):
    """schedules.py itself never builds the executor prompt; it just carries
    last_note forward on the schedule row for manager._run_executor to read."""
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    await service.finished(req, {"ok": True, "result_line": "ok", "note": "watch the second column",
                                 "finished_at": time.time(), "denied": [], "held": False})
    store.set_state(req.id, "done")
    updated = store.get_schedule(schedule.id)
    assert updated.last_note == "watch the second column"
    assert updated.timezone == schedule.timezone


@pytest.mark.asyncio
async def test_long_final_status_stored_whole_never_in_notice(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    huge = "x" * 9000
    await service.finished(req, {"ok": True, "result_line": "short result", "final_status": huge,
                                 "finished_at": time.time(), "denied": [], "held": False})
    store.set_state(req.id, "done")
    run = store.last_schedule_run(schedule.id)
    assert len(run["final_status"]) == 9000
    for schedule_obj, text in manager.notices:
        assert huge not in text


def test_no_jev_import_anywhere_in_schedule_files():
    import inspect
    from inkbox_claude.gate import schedules as s, cadence as c
    for mod in (s, c):
        source = inspect.getsource(mod)
        assert "jev" not in source.lower()


@pytest.mark.asyncio
async def test_rejecting_an_edit_of_a_never_approved_proposal_ends_it(env):
    """edit() stashes a revert snapshot even when the schedule being edited was
    itself still 'proposed' (he never said yes to it even once). Rejecting that
    edit must not leave a 'paused' schedule resume could restart unapproved."""
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    assert schedule.state == "proposed"
    await service.edit(schedule.id, owner=True, changes={"prompt": "check the other page"})
    edited = store.get_schedule(schedule.id)
    assert edited.state == "proposed"

    rejected = await service.decide(schedule.id, False)
    assert rejected.state == "ended"
    assert "resume" not in service.valid_actions(rejected)


@pytest.mark.asyncio
async def test_expiring_an_edit_of_a_never_approved_proposal_ends_it(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    await service.edit(schedule.id, owner=True, changes={"prompt": "check the other page"})

    await service.expire_stale_proposals(max_age=0, now=time.time() + 100000)
    ended = store.get_schedule(schedule.id)
    assert ended.state == "ended"
    assert "resume" not in service.valid_actions(ended)


@pytest.mark.asyncio
async def test_a_once_cadence_already_in_the_past_is_refused_on_propose(env):
    store, manager, service, task_id = env
    past = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - 3600))
    with pytest.raises(ValueError, match="already passed"):
        await _propose(service, task_id, cadence_kind="once", cadence={"at": past},
                      timezone="America/New_York")


@pytest.mark.asyncio
async def test_a_once_cadence_edited_into_the_past_is_refused(env):
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    activated = await service.decide(schedule.id, True)
    assert activated.state == "active"
    past = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - 3600))
    with pytest.raises(ValueError, match="already passed"):
        await service.edit(schedule.id, owner=True, changes={"cadence_kind": "once", "cadence": {"at": past}})


@pytest.mark.asyncio
async def test_failed_notice_title_ending_in_punctuation_does_not_double_up(env):
    """R5: a title that already ends in punctuation must not collide with the
    sentence's own colon ("Title.: reason" never happens)."""
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id, title="Nightly check!")
    activated = await service.decide(schedule.id, True)
    await service._fire(activated, activated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    await service.finished(req, {"ok": False, "error": "timed out after 600s", "result_line": "",
                                 "final_status": "", "finished_at": time.time(),
                                 "denied": [], "held": False})
    text = manager.notices[-1][1]
    assert "Nightly check!:" not in text
    assert text.startswith("Nightly check could not finish\n")


def test_run_outcome_ok_with_could_not_result_is_incomplete():
    for phrase in ("I could not reach the calendar.", "I couldn't find the chat.",
                   "Could not find the file.", "couldn't open the inbox.",
                   "I was unable to log in.", "unable to reach the server.",
                   "I can't access that.", "I cannot complete this."):
        status = {"ok": True, "result_line": phrase, "finished_at": time.time()}
        assert sched_mod.run_outcome(status) == "incomplete", phrase


def test_run_outcome_ok_with_genuine_nothing_new_stays_complete():
    for phrase in ("No change since last time.", "Nothing new to report.",
                   "Total unchanged at 12.", "All caught up, no updates."):
        status = {"ok": True, "result_line": phrase, "finished_at": time.time()}
        assert sched_mod.run_outcome(status) == "complete", phrase


def test_run_outcome_ok_with_all_tool_calls_failing_is_incomplete():
    status = {"ok": True, "result_line": "total changed", "finished_at": time.time(),
              "tool_results": [{"tool": "mcp__x__y", "ok": False},
                                {"tool": "mcp__x__z", "ok": False}]}
    assert sched_mod.run_outcome(status) == "incomplete"


def test_run_outcome_ok_with_at_least_one_successful_tool_call_stays_complete():
    status = {"ok": True, "result_line": "total changed", "finished_at": time.time(),
              "tool_results": [{"tool": "mcp__x__y", "ok": False},
                                {"tool": "mcp__x__z", "ok": True}]}
    assert sched_mod.run_outcome(status) == "complete"


def test_run_outcome_ok_with_no_tool_results_key_is_unaffected():
    status = {"ok": True, "result_line": "total changed", "finished_at": time.time()}
    assert sched_mod.run_outcome(status) == "complete"


def test_blocked_reason_fallback_is_it_did_not_give_a_reason():
    from inkbox_claude.gate.schedules import ScheduleService
    assert ScheduleService._blocked_reason({}) == "it did not give a reason"

@pytest.mark.parametrize('status, kind', [
    ({'error': "You've hit your weekly limit - resets Oct 16, 2pm (exit code: 1)"}, 'usage_limit'),
    ({'error': 'HTTP 429 rate limit'}, 'usage_limit'),
    ({'denied': [{'tool': 'mcp__unknown__read_messages'}]}, 'missing_permission'),
    ({'error': 'connection reset'}, 'tool_network_error'),
    ({'ok': True, 'result_line': 'I could not find the report'}, 'could_not_finish'),
])
def test_failure_classes(status, kind):
    assert sched_mod.classify_failure(status)['failure_class'] == kind


def test_weekly_reset_parses_incident_date():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    tz = ZoneInfo('America/New_York')
    now = datetime(2026, 10, 15, 12, tzinfo=tz).timestamp()
    result = sched_mod.classify_failure({'error': "You've hit your weekly limit - resets Oct 16, 2pm (exit code: 1)"}, now=now)
    assert result['reset_at'] == datetime(2026, 10, 16, 14, tzinfo=tz).timestamp()


@pytest.mark.asyncio
@pytest.mark.parametrize('reset_delay', [60, 86400, None])
async def test_usage_limit_retries_once_without_strikes(env, reset_delay):
    from datetime import datetime, timezone
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    schedule = await service.decide(schedule.id, True)
    store.update_schedule(schedule.id, consecutive_failures=2)
    now = time.time()
    schedule = store.update_schedule(schedule.id, next_run=now)
    await service._fire(schedule, now)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    reset = datetime.fromtimestamp(now + reset_delay, timezone.utc).isoformat() if reset_delay else ''
    status = {'error': 'usage limit', 'reset_time': reset, 'finished_at': now}
    next_regular = store.get_schedule(schedule.id).next_run
    await service.finished(req, status)
    updated = store.get_schedule(schedule.id)
    assert updated.state == 'active'
    assert updated.consecutive_failures == 2
    assert updated.retry_at == pytest.approx(min(now + reset_delay, next_regular) if reset_delay else next_regular)
    assert store.schedule_runs(schedule.id)[0]['failure_class'] == 'usage_limit'
    assert not manager.approver_texts
    store.set_state(req.id, 'done')
    await service._fire(updated, updated.next_run)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    await service.finished(req, status)
    assert store.get_schedule(schedule.id).retry_at is None
    assert store.get_schedule(schedule.id).consecutive_failures == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['resume', 'edit'])
async def test_resume_and_edit_clear_old_failure_and_ignore_inflight_run(env, action):
    from inkbox_claude.gate.overview import _last_non_skipped_run
    store, manager, service, task_id = env
    schedule = await _propose(service, task_id)
    schedule = await service.decide(schedule.id, True)
    await service._fire(schedule, time.time() - 10)
    await asyncio.sleep(0)
    req = manager.executed[-1]
    await service.finished(req, {'error': 'network down'})
    # A second in-flight request belongs to the old schedule revision.
    store.set_state(req.id, 'done')
    schedule = store.get_schedule(schedule.id)
    await service._fire(schedule, time.time() - 1)
    await asyncio.sleep(0)
    inflight = manager.executed[-1]
    if action == 'resume':
        await service.action(schedule.id, 'pause', owner=True)
        await service.action(schedule.id, 'resume', owner=True)
    else:
        await service.edit(schedule.id, owner=True, changes={'title': 'Changed'})
    assert _last_non_skipped_run(store, schedule.id) is None
    assert store.get_schedule(schedule.id).consecutive_failures == 0
    await service.finished(inflight, {'error': 'network down'})
    assert store.get_schedule(schedule.id).consecutive_failures == 0
    assert _last_non_skipped_run(store, schedule.id) is None


@pytest.mark.asyncio
async def test_once_usage_failure_has_exactly_one_retry_and_persists(env):
    from datetime import datetime, timezone
    store, manager, service, task_id = env
    now = time.time()
    schedule = await _propose(service, task_id, cadence_kind='once',
                              cadence={'at': datetime.fromtimestamp(now + 60, timezone.utc).isoformat()})
    schedule = await service.decide(schedule.id, True)
    for attempt in range(2):
        await service._fire(schedule, schedule.next_run)
        await asyncio.sleep(0)
        req = manager.executed[-1]
        await service.finished(req, {'error': 'rate limit', 'reset_time': datetime.fromtimestamp(now + 3600, timezone.utc).isoformat()})
        store.set_state(req.id, 'done')
        schedule = store.get_schedule(schedule.id)
        assert schedule.consecutive_failures == 0
        assert (schedule.retry_at is not None) == (attempt == 0)
    assert schedule.next_run is None
    assert len(store.schedule_runs(schedule.id)) == 2


def test_model_could_not_notice_does_not_claim_missing_permission(env):
    store, manager, service, task_id = env
    run = {'outcome': 'incomplete', 'result_line': 'I could not find any matching events'}
    schedule = types.SimpleNamespace(title='Calendar check')
    text = service.notice_text(schedule, run, None)
    assert 'It could not find any matching events' in text
    assert 'not allowed' not in text
    assert text.endswith('Say "run now" to try again.')


def test_failure_metadata_survives_store_reopen(tmp_path):
    path = str(tmp_path / 'persistent.db')
    store = Store(path)
    task = store.create_task('Persistence')
    schedule = store.create_schedule(chat_id='owner', task_id=task['id'], title='Persistence',
                                     prompt='Check a public page', kind='every', scopes=['web'],
                                     timezone='America/New_York', report_mode='changed')
    store.update_schedule(schedule.id, retry_at=1234567890, failure_reset_at=1234000000)
    run_id = store.create_schedule_run(schedule.id, None, 1234000001)
    store.finish_schedule_run(run_id, finished_at=1234000010, complete=False, outcome='failed',
                              result_line='', final_status='usage limit', denied=[], note='',
                              changed=False, cost_usd=None, failure_class='usage_limit',
                              failure_reason='it hit a usage limit', reset_at=1234567890)
    reopened = Store(path)
    assert reopened.get_schedule(schedule.id).retry_at == 1234567890
    assert reopened.get_schedule(schedule.id).failure_reset_at == 1234000000
    assert reopened.last_schedule_run(schedule.id)['failure_class'] == 'usage_limit'
    assert reopened.last_schedule_run(schedule.id)['reset_at'] == 1234567890
