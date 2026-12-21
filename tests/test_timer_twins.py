"""One job, one timer; his answer answers the open question (2026-12-21).

In one Telegram group the same job was stored twice, twice: a schedule proposal (the card he answers) and a follow-up
timer a run set for the same task at the same minute. Once because a short follow-on message was run as a request
whose run set a timer instead of changing the open proposal; once because his "yes @bot" under the card was not read
as the answer, became a new request, and its run set the timer ("approved") while the proposal stayed open. Made-up
people, groups and handles throughout.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import hosttools, outcomes, permhook, schedcmd, settings, timerguard, waitfor
from inkbox_claude.gate.router import RouterOutput, ScheduleProposal
from tests.test_schedule_flow import make_manager

OWNER_ID = "1"
OTHER_ID = "2"
HANDLE = "acme_helper_bot"
GROUP_CHAT = "-5275550107"
GROUP = f"tg:{GROUP_CHAT}"
TITLE = "Lantern Crew Chat"
TAG = (f"[telegram group: {TITLE} | from: Robin Vale | your reply goes to the whole group; "
       "answer only what was asked of you]\n")


def _meta(user_id=OWNER_ID):
    return {"telegram_chat_id": GROUP_CHAT, "sender": f"telegram:{user_id}", "telegram_user_id": user_id,
            "to": GROUP_CHAT, "conversation_kind": "group", "group_title": TITLE}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("GATE_APPROVER_TELEGRAM_ID", OWNER_ID)
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", HANDLE)
    monkeypatch.setenv("TELEGRAM_BOT_NAME", "Helper")
    monkeypatch.setenv("GATE_FOLLOWUPS", "1")
    settings.invalidate()
    yield
    settings.invalidate()


def _once_in(days=10, hour=9):
    when = time.localtime(time.time() + days * 86400)
    return f"{when.tm_year:04d}-{when.tm_mon:02d}-{when.tm_mday:02d}T{hour:02d}:00"


class _Router:
    """Answers the router's question with `out`; every call is kept so a test can see a message reached it."""

    def __init__(self, out):
        self.out, self.calls = out, []

    async def route(self, **kw):
        self.calls.append(kw)
        return self.out.model_copy(deep=True)

    async def plan_query(self, **kw):
        return None


async def _group_proposal(m, *, title="Remind Sam to send the newsletter", at=None):
    """His message in the group, routed to a one-time schedule: its question goes to the group with its card."""
    at = at or _once_in()
    proposal = ScheduleProposal(title=title, prompt=f"Post in the group: Sam, please send the newsletter.",
                                cadence_kind="once", cadence={"at": at}, scopes=["telegram_read"])
    m.router = _Router(RouterOutput(reply="", request=None, schedule=proposal))
    await m.get(GROUP).handle_inbound(TAG + f"@{HANDLE} remind Sam on the 15th to send the newsletter",
                                      mode="telegram", meta=_meta())
    return m.store.schedules(states=["proposed"])[0]


def _manager(tmp_path):
    m, sent = make_manager(tmp_path)
    m.approver_telegram_id = OWNER_ID
    return m, sent


# -- 1. his answer answers the open question ---------------------------------------------------------------

@pytest.mark.parametrize("said", ["yes", "Yes.", f"yes @{HANDLE}", f"@{HANDLE} yes", "yep", "do it",
                                  f"yes, @{HANDLE}!", "yes please", "yep thanks", "Helper yes", "yes \U0001F44D",
                                  "\U0001F44D", "set it up"])
def test_his_yes_in_every_form_he_types_is_a_yes(said):
    assert schedcmd.card_answer(said) == "yes"


@pytest.mark.parametrize("said", ["no", "No.", f"no @{HANDLE}", f"@{HANDLE} no", "skip", "Skip!", "nope",
                                  "no thanks", "skip it", "\U0001F44E"])
def test_his_no_in_every_form_he_types_is_a_no(said):
    assert schedcmd.card_answer(said) == "no"


@pytest.mark.parametrize("said", ["yes but make it 10am", f"@{HANDLE} remind Sam on Friday",
                                  "no, make it Friday instead", "yes?", "do it tomorrow at 10",
                                  "yes and also post the deck", "use the board group for it", "",
                                  f"@{HANDLE} can you do it"])
def test_a_new_request_is_not_an_answer(said):
    assert schedcmd.card_answer(said) == ""


def test_the_narrow_bare_answer_words_now_ignore_the_mention_and_the_stop():
    assert schedcmd.is_yes(TAG + f"Yes. @{HANDLE}") and schedcmd.is_no(f"@{HANDLE} no")
    assert not schedcmd.is_yes("yes but later")


def test_another_bots_handle_is_never_taken_off_when_ours_is_known():
    assert schedcmd.card_answer("yes @someone_else_bot") == ""


@pytest.mark.asyncio
async def test_yes_with_the_mention_in_the_group_answers_the_proposal_and_runs_nothing_new(tmp_path):
    m, _sent = _manager(tmp_path)
    schedule = await _group_proposal(m)
    m.router = _Router(RouterOutput(reply="ok", request=None))
    await m.get(GROUP).handle_inbound(TAG + f"yes @{HANDLE}", mode="telegram", meta=_meta())
    assert m.store.get_schedule(schedule.id).state == "active"
    assert m.router.calls == [], "his answer never becomes a new request"
    assert m.store.pending_followups() == []


@pytest.mark.asyncio
async def test_no_with_the_mention_in_the_group_skips_the_proposal(tmp_path):
    m, _sent = _manager(tmp_path)
    schedule = await _group_proposal(m)
    m.router = _Router(RouterOutput(reply="ok", request=None))
    await m.get(GROUP).handle_inbound(TAG + f"no @{HANDLE}", mode="telegram", meta=_meta())
    assert m.store.get_schedule(schedule.id).state not in ("proposed", "active")
    assert m.router.calls == []


@pytest.mark.asyncio
async def test_a_new_request_in_the_group_stays_a_new_request_and_the_question_stays_open(tmp_path):
    m, _sent = _manager(tmp_path)
    schedule = await _group_proposal(m)
    m.router = _Router(RouterOutput(reply="ok", request=None))
    await m.get(GROUP).handle_inbound(TAG + f"@{HANDLE} what is on the calendar friday", mode="telegram",
                                      meta=_meta())
    assert len(m.router.calls) == 1
    assert m.store.get_schedule(schedule.id).state == "proposed"


@pytest.mark.asyncio
async def test_someone_elses_yes_in_the_group_never_answers_his_question(tmp_path):
    m, _sent = _manager(tmp_path)
    schedule = await _group_proposal(m)
    m.router = _Router(RouterOutput(reply="", request=None))
    await m.get(GROUP).handle_inbound(TAG.replace("Robin Vale", "Dana Reyes") + f"yes @{HANDLE}", mode="telegram",
                                      meta=_meta(OTHER_ID))
    assert m.store.get_schedule(schedule.id).state == "proposed"


@pytest.mark.asyncio
async def test_his_bare_yes_in_his_own_chat_still_answers(tmp_path):
    from tests.test_schedule_flow import APPROVER_CONV, _propose_via_manager
    m, _sent = _manager(tmp_path)
    await _propose_via_manager(m, scopes=["web"])
    schedule = m.store.schedules(states=["proposed"])[0]
    m.router = _Router(RouterOutput(reply="ok", request=None))
    await m.get(APPROVER_CONV).handle_inbound("Yes.", mode="imessage", meta={
        "sender": "+15550100001", "to": "+15550100001", "conversation_id": APPROVER_CONV})
    assert m.store.get_schedule(schedule.id).state == "active"


# -- 1b. the gateway: his unaddressed "yes" under the card is not dropped as chatter ----------------------------

def _gateway(m, monkeypatch):
    from inkbox_claude import gateway as gw
    g = gw.InkboxGateway.__new__(gw.InkboxGateway)
    g._tg_recent, g._tg_answered, g.sessions = {}, {}, m
    g.dispatched, g.judged, g.overheard = [], [], []

    async def dispatch(u):
        g.dispatched.append(u)

    async def judge(u):
        g.judged.append(u)

    async def no_mode(*a, **kw):
        return False
    g._telegram_dispatch, g._telegram_group_maybe = dispatch, judge
    g._telegram_overhear = lambda u: g.overheard.append(u)
    g._index_telegram_people = lambda u, is_commander=False: None
    g._telegram_stale_age = lambda u: None
    g._inbox_enabled = lambda: True
    g._maybe_handle_mode_command = no_mode
    return g


def _update(text, from_id=OWNER_ID):
    return {"chat_id": GROUP_CHAT, "from_id": from_id, "name": "Robin Vale", "text": text, "is_group": True,
            "addressed": False, "group_title": TITLE, "message_id": 77}


@pytest.mark.asyncio
async def test_his_bare_yes_under_the_card_reaches_the_answer_path_not_the_judge(tmp_path, monkeypatch):
    m, _sent = _manager(tmp_path)
    await _group_proposal(m)
    g = _gateway(m, monkeypatch)
    u = _update("yes")
    await g._telegram_route(u)
    assert g.dispatched == [u] and u["addressed"] is True and g.judged == [] and g.overheard == []


@pytest.mark.asyncio
async def test_someone_elses_bare_yes_is_judged_as_any_message(tmp_path, monkeypatch):
    m, _sent = _manager(tmp_path)
    await _group_proposal(m)
    g = _gateway(m, monkeypatch)
    await g._telegram_route(_update("yes", from_id=OTHER_ID))
    await asyncio.sleep(0)
    assert g.dispatched == [] and len(g.judged) + len(g.overheard) == 1, "heard as any unnamed message"


@pytest.mark.asyncio
async def test_his_unaddressed_chatter_is_judged_as_before(tmp_path, monkeypatch):
    m, _sent = _manager(tmp_path)
    await _group_proposal(m)
    g = _gateway(m, monkeypatch)
    await g._telegram_route(_update("yes it was a good meeting today"))
    await asyncio.sleep(0)
    assert g.dispatched == [] and len(g.judged) + len(g.overheard) == 1, "heard as any unnamed message"


@pytest.mark.asyncio
async def test_with_no_open_question_his_bare_yes_is_judged_as_before(tmp_path, monkeypatch):
    m, _sent = _manager(tmp_path)
    schedule = await _group_proposal(m)
    await m.schedules.decide(schedule.id, True)
    g = _gateway(m, monkeypatch)
    await g._telegram_route(_update("yes"))
    await asyncio.sleep(0)
    assert g.dispatched == [] and len(g.judged) + len(g.overheard) == 1, "heard as any unnamed message"


# -- 2. one job, one timer -----------------------------------------------------------------------------------

def _run_request(m, *, task_id, chat_id=GROUP, sender=f"telegram:{OWNER_ID}", mode="telegram"):
    return m.store.create_request(chat_id=chat_id, sender=sender, sender_name="Robin Vale", mode=mode, subject="",
                                  original_message="m", summary="s", scopes=["telegram_read"], prompt="p",
                                  state="running", task_id=task_id)


@pytest.mark.asyncio
async def test_a_follow_on_run_cannot_set_a_timer_beside_the_open_proposal(tmp_path):
    m, _sent = _manager(tmp_path)
    at = _once_in()
    schedule = await _group_proposal(m, at=at)
    req = _run_request(m, task_id=schedule.task_id)
    out = hosttools.set_followup({"when": at, "note": "post the newsletter reminder (approved)"}, m, req)
    assert out.startswith("Not set:") and "change_schedule" in out and schedule.title in out
    assert m.store.pending_followups() == []


@pytest.mark.asyncio
async def test_the_open_proposal_is_changed_from_a_follow_on_message_in_the_same_task(tmp_path):
    m, sent = _manager(tmp_path)
    schedule = await _group_proposal(m)
    req = _run_request(m, task_id=schedule.task_id)
    n = len(sent)
    later = _once_in(days=11, hour=10)
    out = await timerguard.change_tool({"when": later, "add": "Post it with the board group's own account."}, m, req)
    assert out.startswith("Changed:"), out
    fresh = m.store.get_schedule(schedule.id)
    assert fresh.state == "proposed" and fresh.cadence["at"] == later
    assert "board group's own account" in fresh.prompt
    assert len(m.store.schedules(states=["proposed", "active"])) == 1
    asked = sent[n:]
    assert asked and asked[-1][0] == GROUP, "the question is asked again where it was asked"
    assert m.store.pending_followups() == []


@pytest.mark.asyncio
async def test_only_his_own_request_changes_a_question(tmp_path):
    m, _sent = _manager(tmp_path)
    schedule = await _group_proposal(m)
    req = _run_request(m, task_id=schedule.task_id, sender=f"telegram:{OTHER_ID}")
    out = await timerguard.change_tool({"add": "Post it elsewhere."}, m, req)
    assert "Only" in out and m.store.get_schedule(schedule.id).prompt == schedule.prompt


@pytest.mark.asyncio
async def test_with_no_open_question_nothing_is_changed(tmp_path):
    m, _sent = _manager(tmp_path)
    task = m.store.create_task("x")
    req = _run_request(m, task_id=task["id"])
    out = await timerguard.change_tool({"add": "Post it elsewhere."}, m, req)
    assert out.startswith("No schedule question")


@pytest.mark.asyncio
async def test_a_set_up_schedule_and_a_follow_up_in_the_same_chat_at_the_same_minute_are_twins(tmp_path):
    m, _sent = _manager(tmp_path)
    at = _once_in()
    schedule = await _group_proposal(m, at=at)
    await m.schedules.decide(schedule.id, True)
    other = m.store.create_task("another job")
    req = _run_request(m, task_id=other["id"], chat_id="imessage:owner-thread", mode="imessage")
    m.store.set_thread("imessage:owner-thread", "idle", mode="imessage", meta={})
    # The same chat as the schedule: refused. (His own chat here, so only the twin rule is in play.)
    twin = timerguard.twin_for_run_timer(m.store, task_id=other["id"], chat_id=GROUP,
                                         due_at=timerguard.schedule_due(m.store.get_schedule(schedule.id)) + 120)
    assert twin is not None and twin["kind"] == "schedule"
    far = timerguard.twin_for_run_timer(m.store, task_id=other["id"], chat_id=GROUP,
                                        due_at=timerguard.schedule_due(m.store.get_schedule(schedule.id)) + 3600)
    assert far is None
    assert req is not None


def test_a_second_follow_up_for_the_same_job_and_time_is_refused(tmp_path):
    m, _sent = _manager(tmp_path)
    task = m.store.create_task("Check for Sam's reply")
    m.store.set_thread("imessage:owner-thread", "idle", mode="imessage", meta={})
    req = _run_request(m, task_id=task["id"], chat_id="imessage:person", sender="person", mode="imessage")
    first = hosttools.set_followup({"in_minutes": 60, "note": "check Sam replied"}, m, req)
    assert first.startswith("Follow-up #"), first
    again = hosttools.set_followup({"in_minutes": 62, "note": "check Sam replied again"}, m, req)
    assert again.startswith("Not set:") and "cancel_followup" in again
    later = hosttools.set_followup({"in_minutes": 180, "note": "check again later"}, m, req)
    assert later.startswith("Follow-up #"), "a check at another time is another check"


@pytest.mark.asyncio
async def test_the_router_cannot_propose_the_same_job_twice(tmp_path):
    m, _sent = _manager(tmp_path)
    at = _once_in()
    schedule = await _group_proposal(m, at=at)
    with pytest.raises(timerguard.TwinTimer):
        await m.schedules.propose(owner=True, chat_id=GROUP, task_id=schedule.task_id, title=schedule.title,
                                  prompt=schedule.prompt, cadence_kind="once", cadence={"at": at},
                                  scopes=["telegram_read"], origin_mode="telegram", origin_chat_id=GROUP)
    # Another job of the same task at the same time, or another task's job in the chat: its own card.
    other = await m.schedules.propose(owner=True, chat_id=GROUP, task_id=schedule.task_id, title="Book the room",
                                      prompt="Post in the group: the room is booked.", cadence_kind="once",
                                      cadence={"at": at}, scopes=["telegram_read"], origin_mode="telegram",
                                      origin_chat_id=GROUP)
    assert other.state == "proposed"


@pytest.mark.asyncio
async def test_a_schedule_beside_a_runs_timer_for_the_same_task_is_refused(tmp_path):
    m, _sent = _manager(tmp_path)
    task = m.store.create_task("Check the deploy")
    due = time.time() + 3 * 86400
    m.store.add_followup(task_id=task["id"], request_id=0, chat_id="imessage:person", requester="person",
                         scopes=["web"], due_at=due, note="check the deploy")
    at = time.strftime("%Y-%m-%dT%H:%M", time.localtime(due + 60))
    with pytest.raises(timerguard.TwinTimer) as refused:
        await m.schedules.propose(owner=True, chat_id="owner", task_id=task["id"], title="Deploy check",
                                  prompt="check the deploy page", cadence_kind="once", cadence={"at": at},
                                  scopes=["web"], origin_mode="imessage", origin_chat_id="owner")
    assert "already has a timer" in str(refused.value)


# -- 3. a timer that would post to people goes through the card ------------------------------------------------

def test_his_own_request_in_a_group_cannot_set_a_timer(tmp_path):
    m, _sent = _manager(tmp_path)
    task = m.store.create_task("Remind the group")
    req = _run_request(m, task_id=task["id"])
    out = hosttools.set_followup({"in_minutes": 600, "note": "post the reminder in the group"}, m, req)
    assert out.startswith("Not set:") and "schedule" in out and "card" in out
    assert m.store.pending_followups() == []


def test_his_own_request_cannot_wait_on_a_time_in_a_group_either(tmp_path):
    m, _sent = _manager(tmp_path)
    task = m.store.create_task("Remind the group")
    req = _run_request(m, task_id=task["id"])
    at = time.strftime("%Y-%m-%dT%H:%M", time.localtime(time.time() + 86400))
    out = waitfor.run_tool({"on": f"time:{at}"}, m, req)
    assert out.startswith("Not set:"), out


def test_someone_elses_request_in_a_group_still_checks_back(tmp_path):
    m, _sent = _manager(tmp_path)
    task = m.store.create_task("Check the deploy for Dana")
    req = _run_request(m, task_id=task["id"], sender=f"telegram:{OTHER_ID}")
    out = hosttools.set_followup({"in_minutes": 30, "note": "check the deploy"}, m, req)
    assert out.startswith("Follow-up #"), out


def test_his_own_request_in_his_own_chat_still_checks_back(tmp_path):
    from tests.test_schedule_flow import APPROVER_CONV
    m, _sent = _manager(tmp_path)
    task = m.store.create_task("Check Sam replied")
    req = m.store.create_request(chat_id=APPROVER_CONV, sender="+15550100001", sender_name="Robin", mode="imessage",
                                 subject="", original_message="m", summary="s", scopes=["web"], prompt="p",
                                 state="running", task_id=task["id"])
    out = hosttools.set_followup({"in_minutes": 30, "note": "check Sam replied"}, m, req)
    assert out.startswith("Follow-up #"), out


def _dest(requester):
    def resolve(manager, req, to, surface):
        return {"target": "imessage:+15550109999", "mode": "imessage", "meta": {}, "record": "imessage:+15550109999",
                "who": "Bruno Fairley", "requester": requester, "owner": False}
    return resolve


@pytest.mark.parametrize("followup,requester,want", [
    (True, False, "defer"),       # a follow-up's message to someone else waits for his yes, as a schedule's does
    (True, True, "allow"),        # answering the person who asked, as always
    (False, False, "allow"),      # an ordinary run of his own: as before
])
def test_a_follow_up_runs_message_to_someone_else_waits_for_his_yes(tmp_path, monkeypatch, followup, requester, want):
    monkeypatch.setenv("GATE_RUN_OUTCOMES", "1")
    monkeypatch.delenv("GATE_HOLD_SENDS_TO_OTHERS", raising=False)
    settings.invalidate()
    m, _sent = _manager(tmp_path)
    monkeypatch.setattr(outcomes, "resolve", _dest(requester))
    task = m.store.create_task("Check Sam replied")
    req = m.store.create_request(chat_id="owner", sender="+15550100001", sender_name="Robin", mode="imessage",
                                 subject="", original_message="m", summary="s", scopes=["web"], prompt="p",
                                 state="approved", task_id=task["id"])
    if followup:
        m.store.set_state(req.id, "approved", status={"followup_id": 7})
    req = m.store.get_request(req.id)
    decision, _, _ = permhook.decide(req, outcomes.SEND_TOOL, {"to": "Bruno", "text": "hi"}, [outcomes.SEND_TOOL],
                                     from_owner=True, protected=[], manager=m, confirm_sends=False,
                                     owner_handle=lambda r, p: False)
    assert decision == want


def test_change_schedule_is_offered_with_the_follow_up_tools_and_never_to_a_scheduled_run():
    from inkbox_claude.gate import scopes
    assert timerguard.CHANGE_TOOL in scopes.tools_for(["web"])
    assert timerguard.CHANGE_TOOL in hosttools.OWN_FOLLOWUP_TOOLS


# -- 4. the twins that already exist -------------------------------------------------------------------------

def _sched(id, task, chat, state, next_run):
    return SimpleNamespace(id=id, task_id=task, chat_id=chat, state=state, next_run=next_run, cadence_kind="once",
                           cadence={}, timezone="America/New_York")


def test_twins_lists_each_pending_follow_up_with_a_schedule_or_follow_up_beside_it():
    t0 = 2_000_000_000.0
    schedules = [_sched(43, 733, GROUP, "active", t0), _sched(45, 738, GROUP, "active", t0 + 86400),
                 _sched(50, 900, "owner", "ended", t0 + 500)]
    followups = [
        {"id": 179, "task_id": 733, "chat_id": GROUP, "status": "pending", "kind": "", "due_at": t0},
        {"id": 180, "task_id": 738, "chat_id": GROUP, "status": "pending", "kind": "", "due_at": t0 + 86400},
        {"id": 181, "task_id": 1, "chat_id": "owner", "status": "pending", "kind": "", "due_at": t0 + 7 * 86400},
        {"id": 182, "task_id": 2, "chat_id": "owner", "status": "pending", "kind": "", "due_at": t0 + 7 * 86400 + 60},
        {"id": 183, "task_id": 3, "chat_id": "owner", "status": "cancelled", "kind": "", "due_at": t0},
        {"id": 184, "task_id": 0, "chat_id": "owner", "status": "pending", "kind": "proof", "due_at": t0},
    ]
    found = {(t["followup"], t["twin_kind"], t["twin"]) for t in timerguard.twins(schedules, followups, now=t0 - 10)}
    assert found == {(179, "schedule", 43), (180, "schedule", 45), (181, "follow-up", 182), (182, "follow-up", 181)}


def test_the_twin_script_reads_a_database_and_writes_nothing(tmp_path):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "timer_twins", Path(__file__).resolve().parent.parent / "scripts" / "timer_twins.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    m, _sent = _manager(tmp_path)
    task = m.store.create_task("Remind Sam")
    due = time.time() + 5 * 86400
    at = time.strftime("%Y-%m-%dT%H:%M", time.localtime(due))
    s = asyncio.run(m.schedules.propose(owner=True, chat_id="owner", task_id=task["id"], title="Remind Sam",
                                        prompt="remind Sam to send the newsletter", cadence_kind="once",
                                        cadence={"at": at}, scopes=["web"], origin_mode="imessage",
                                        origin_chat_id="owner"))
    # A twin written straight into the table, as the incident's was before this rule.
    m.store._db.execute("INSERT INTO followups(task_id,request_id,chat_id,requester,scopes_json,due_at,note,status,"
                        "created_at,kind) VALUES(?,?,?,?,?,?,?,'pending',?,'')",
                        (task["id"], 0, "owner", "x", "[]", timerguard.schedule_due(s), "twin", time.time()))
    m.store._db.commit()
    db = str(tmp_path / "gate.db")
    before = sqlite3.connect(db).execute("SELECT COUNT(*) FROM followups").fetchone()[0]
    found = script.find(db, time.time())
    assert [(t["twin_kind"], t["twin"]) for t in found] == [("schedule", s.id)]
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM followups").fetchone()[0] == before
    assert json.dumps(found)  # ids and times only
