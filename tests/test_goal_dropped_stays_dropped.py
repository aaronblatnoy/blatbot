"""A goal the owner drops stays dropped and goes quiet (gate/goals.py drop, _set).

2026-12-24, the owner: "how many times do i have to drop that one goal for blatbot to stop pinging me about it." His
drop wrote the status once; a run of the goal that ended eight seconds later wrote it back to blocked, and the goal
went on starting steps, asking and offering. Every goal, person and number here is invented."""
import ast
import asyncio
import json
import pathlib
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.console import routes
from inkbox_claude.gate import ownergate
from inkbox_claude.gate import (askcard, deps, goalbeat, goaldrive, goalmemory, goalplan, goals, goalwork, runguard,
                                suggestions)
from inkbox_claude.gate.manager import GateSessionManager, OWNER_THREAD
from tests.test_goal_events import WEEK, events_of, finish, started
from tests.test_goal_inbox import ev, inbox, run  # noqa: F401
from tests.test_goalbeat import beat, goal, manager, request  # noqa: F401

NAME = 'Dana signs in'


@pytest.fixture
def m(ev, monkeypatch):      # noqa: F811
    """The manager with its real stop, and the cards it settles kept in a list."""
    ev.settled = []

    async def settle(manager, rid, line):
        ev.settled.append((int(rid), line))
        return True
    monkeypatch.setattr(askcard, 'settle', settle)
    ev._run_tasks = {}
    yield ev
    runguard.reset()


def drop(m, g, **kw):
    return asyncio.run(goals.drop(m, g['id'], why='Robin dropped it', **kw))


def now_of(m, g):
    return goals.get(m.store, g['id'])


def ask(m, g, question='Should the welcome note go to the whole club or only to Dana?'):
    goalbeat._save_state(m.store, last_question_at=0)
    rid = asyncio.run(goalbeat.ask_once(m, now_of(m, g), question, ['The whole club', 'Only Dana']))
    m.send_to_approver.reset_mock()
    return m.store.get_request(rid)


def snapshot(m, g):
    return now_of(m, g), len(goals.events(m.store, g['id'], 500)), len(goals.links(m.store, g['id']))


# -- the setter ------------------------------------------------------------------------------------------

def test_the_setter_refuses_a_change_away_from_dropped_unless_he_revives_it(m):
    g = goal(m)
    drop(m, g)
    before = now_of(m, g)
    for status in ('active', 'waiting', 'blocked', 'met', 'paused'):
        assert goals._set(m.store, g['id'], status=status, blocker='x') is False
    assert goals._set(m.store, g['id'], next_check_at=1.0, checklist=['more']) is False      # nor anything else on it
    assert now_of(m, g) == before and before['status'] == 'dropped'
    assert goals._set(m.store, g['id'], revive=True, status='active') is True
    assert now_of(m, g)['status'] == 'active'


def test_only_the_drop_writes_dropped_and_only_the_setter_writes_a_goals_status():
    root = pathlib.Path(goals.__file__).parent.parent
    writers, raw = [], []
    for path in root.rglob('*.py'):
        text = path.read_text()
        if 'UPDATE goals SET' in text:
            raw += [path.name for line in text.splitlines() if 'UPDATE goals SET' in line and 'workstream_id' not in line]
        if not path.name.startswith('goal'):
            continue
        for fn in ast.walk(ast.parse(text)):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for call in ast.walk(fn):
                if isinstance(call, ast.Call) and getattr(call.func, 'attr', getattr(call.func, 'id', '')) == '_set':
                    for k in call.keywords:
                        if k.arg == 'status' and getattr(k.value, 'value', None) == 'dropped':
                            writers.append(fn.name)
    assert writers == ['drop'] and raw == ['goals.py']


# -- a drop ends what is going -----------------------------------------------------------------------------

def test_a_drop_stops_its_running_steps_and_a_run_that_ends_later_changes_and_says_nothing(m):
    g, _ = started(m, None)
    reqs = [r for v in events_of(m, g).values() for r in v]
    assert len(reqs) == 2

    async def go():
        async def work():
            await asyncio.sleep(60)
        tasks = [asyncio.create_task(work()) for _ in reqs]
        for r, t in zip(reqs, tasks):
            m.store.set_state(r.id, 'running', status=r.status)
            m._run_tasks[r.id] = t
        await asyncio.sleep(0)
        await goals.drop(m, g['id'], why='Robin dropped it')
        await asyncio.gather(*tasks, return_exceptions=True)
        assert all(t.cancelled() for t in tasks)
    asyncio.run(go())
    assert all(m.store.request_cancelled(r.id) and runguard.is_cancelled(r.id) for r in reqs)
    assert all(m.store.get_task(m.store.task_id_for_request(r.id))['state'] == 'closed' for r in reqs)
    before = snapshot(m, g)
    m.send_to_approver.reset_mock()
    # One could not be stopped in time and reports: a question only he can answer, news, a blocker.
    goalbeat._save_state(m.store, last_question_at=0)
    finish(m, reqs[0], report_={'done': False, 'found': 'something new', 'blocker': 'needs a form', 'needs_owner': True,
                                goals.NEEDS_OWNER_KEY: True, 'question': 'Should the form go to the north office?'})
    assert snapshot(m, g) == before and before[0]['status'] == 'dropped'
    m.send_to_approver.assert_not_called()


def test_the_check_run_that_ended_after_the_drop_no_longer_brings_the_goal_back(m):
    # The write of 2026-12-24: goalbeat._after_check set status "blocked" from the run's report.
    g = goal(m, cadence_s=WEEK)
    rid = beat(m)['goals'][0]['request']
    req = m.store.get_request(rid)
    drop(m, g)
    before = snapshot(m, g)
    body = {'progress': 'halfway', 'blocker': 'The site timed out.', 'next_check_minutes': 15,
            'activities': [{'id': 'A', 'text': 'Read the list', 'kind': 'read', 'hours': 1, 'after': []}]}
    asyncio.run(goalbeat.after_run(m, req, {'ok': True, 'raw': json.dumps(body)}))
    assert snapshot(m, g) == before and before[0]['status'] == 'dropped'


def test_its_waiting_requests_are_cancelled_and_their_cards_say_dropped(m):
    g, _ = started(m, None)
    held, other = [r for v in events_of(m, g).values() for r in v]
    m.store.set_state(held.id, 'pending', status={**held.status, 'confirm': {'tool': 'x', 'args': {}}})
    question = ask(m, g)
    offer = request(m, 'Compare the two halls', state='suggested', status={'suggestion_id': 1})
    goals.link(m.store, g['id'], offer.id, 'suggestion')
    drafted = request(m, 'A note one of its steps wrote', status={'held_message': {'for_request': other.id}})
    mine = request(m, 'His own request about the same thing')
    goals.link(m.store, g['id'], mine.id, 'linked')
    m.settled.clear()
    drop(m, g)
    line = f"Dropped {g['title']}."
    for r in (held, question, offer, drafted):
        assert m.store.get_request(r.id).state == 'rejected'
        assert (r.id, line) in m.settled
    assert m.store.get_request(mine.id).state == 'pending'             # his own work is not the goal's
    assert now_of(m, g)['ask_request_id'] is None
    m.send_to_approver.assert_not_called()


def test_the_settled_card_keeps_no_buttons(ev, monkeypatch):      # noqa: F811
    from inkbox_claude import telegram
    edits = []
    monkeypatch.setattr(telegram, 'edit_message', AsyncMock(side_effect=lambda *a, **k: edits.append((a, k))))
    monkeypatch.setattr(askcard, '_card_row', lambda manager, rid: {'provider_message_id': 'tg:5:77', 'text': 'Send it?'})
    ev._run_tasks = {}
    g = goal(ev)
    ask(ev, g)
    asyncio.run(goals.drop(ev, g['id'], why='x'))
    assert len(edits) == 1 and f'Dropped {NAME}.' in edits[0][0][2] and not edits[0][1].get('buttons')
    runguard.reset()


def test_its_reminders_follow_ups_and_timers_are_cancelled(m):
    g, _ = started(m, None)
    step = [r for v in events_of(m, g).values() for r in v][0]
    s = m.store
    tid = s.task_id_for_request(step.id)
    remind, _ = s.arm_auto_followup(kind='remind', request_id=step.id, task_id=tid, chat_id=OWNER_THREAD,
                                    requester='Robin', due_at=time.time() + 9999, note='Remind')
    later = s.arm_auto_followup(kind='', request_id=step.id, task_id=tid, chat_id=OWNER_THREAD, requester='Robin',
                                due_at=time.time() + 9999, note='Look again')[0]
    acts = goalplan.normalize(now_of(m, g)['checklist'])
    goalwork.arm_set_time(m, now_of(m, g), acts, {**acts[-1], 'at': time.time() + 9999}, time.time())
    a = acts[-1]
    a['at'] = time.time() + 9999
    goalwork.arm_set_time(m, now_of(m, g), acts, a, time.time())
    goals._set(s, g['id'], checklist=acts)
    timer = a['timer_id']
    elsewhere = request(m, 'Something else')
    kept, _ = s.arm_auto_followup(kind='remind', request_id=elsewhere.id, task_id=s.task_id_for_request(elsewhere.id),
                                  chat_id=OWNER_THREAD, requester='Robin', due_at=time.time() + 9999, note='Remind')
    drop(m, g)
    assert [s.get_followup(i)['status'] for i in (remind, later, timer)] == ['cancelled'] * 3
    assert s.get_followup(kept)['status'] == 'pending'
    assert not any(x.get('timer_id') for x in now_of(m, g)['checklist'])


def test_what_it_waits_on_is_let_go_with_no_follow_up_left(m):
    first, second = goal(m), goal(m, title='Run the fair', outcome='The fair ran')
    if not deps.available(m.store):
        pytest.skip('no waits here')
    deps.add(m.store, f"goal:{second['id']}", f"goal:{first['id']}")
    drop(m, second)
    assert deps.waits_on(m.store, f"goal:{second['id']}") == []
    assert m.store.pending_followups() == []


# -- the heartbeat and the inbox ---------------------------------------------------------------------------

def test_the_heartbeat_does_nothing_for_a_dropped_goal(m, monkeypatch):
    g = goal(m)
    stale = now_of(m, g)
    drop(m, g)
    before = snapshot(m, g)
    look = AsyncMock()
    monkeypatch.setattr(goalbeat, 'observe', look)
    assert beat(m)['goals'] == [] and asyncio.run(goalbeat.beat_due(m))['goals'] == []
    # A beat that had read its list before the drop reaches the goal after it.
    assert asyncio.run(goalbeat.check_goal(m, stale, time.time(), force=True))['result'] == 'dropped'
    look.assert_not_called()
    assert asyncio.run(goalbeat.start_run(m, stale, {}, time.time())) is None
    assert snapshot(m, g) == before


def test_events_still_queued_for_it_are_discarded(m, inbox):      # noqa: F811
    g, _ = started(m, None)
    m.store.set_state(events_of(m, g)['B'][0].id, 'approved', status=events_of(m, g)['B'][0].status)
    goaldrive.press(m, {'goal_id': g['id'], 'press': 'press-one'})
    goalwork.answered(m, g, 7, 'Only Dana')
    queued = list(inbox)
    assert len(queued) >= 4
    drop(m, g)
    before = snapshot(m, g)
    for _chat, _sid, meta, _body in queued:
        assert run(goalwork.on_event(m, meta))['run'] is False
    m.execute.assert_not_awaited()
    assert snapshot(m, g) == before


# -- every path that could have brought it back ------------------------------------------------------------

def _wake(m, g):
    goalbeat.wake(m.store, g['id'], 'something came')


def _signal(m, g):
    goalbeat.signal(m.store, g['id'], 'mail: news')


def _memory(m, g):
    goalmemory.arrived(m.store, g['id'], 'a new rule', {'facts': ['a fact']})


def _met(m, g):
    asyncio.run(goalbeat.met(m, g, 'read true'))


def _ask_once(m, g):
    goalbeat._save_state(m.store, last_question_at=0)
    assert asyncio.run(goalbeat.ask_once(m, g, 'Should the note go to the whole club?', ['Yes', 'No'])) is None


def _blocker_question(m, g):
    goals.add_note(m.store, g['id'], 'a late note')


def _plan(m, g):
    goals.set_checklist(m.store, g['id'], ['another step'])


@pytest.mark.parametrize('path', [_wake, _signal, _memory, _met, _ask_once, _blocker_question, _plan])
def test_a_path_holding_the_goal_from_before_the_drop_leaves_it_dropped_and_quiet(m, path):
    g = goal(m)
    drop(m, g)
    before = snapshot(m, g)
    path(m, g)              # g is the row as read before the drop: active
    assert snapshot(m, g) == before
    m.send_to_approver.assert_not_called()


@pytest.mark.parametrize('path', ['check_held', 'check_run', 'activity', 'after_yes', 'resume', 'settle'])
def test_each_status_write_of_the_heartbeat_loses_to_a_drop_made_while_it_was_reading(m, monkeypatch, path):
    """The drop lands between a caller's read of the goal and its write."""
    g = goal(m, checklist=[{'id': 'A', 'text': 'Read the list', 'kind': 'action', 'hours': 1, 'after': []}])
    req = request(m, 'one of its runs')
    if path != 'after_yes':
        m.store.set_state(req.id, 'pending' if path in ('check_held', 'activity') else 'done')
    goals.link(m.store, g['id'], req.id, 'check')
    stale = now_of(m, g)
    drop(m, g)
    monkeypatch.setattr(goals, 'goals_for_request', lambda store, rid: [stale])
    fresh = SimpleNamespace(id=req.id, state='pending' if path in ('check_held', 'activity') else 'done', status={})
    acts = goalplan.normalize(stale['checklist'])
    acts[0]['request_id'] = req.id
    if path in ('check_held', 'check_run'):
        asyncio.run(goalbeat._after_check(m, stale, req, fresh, {'raw': json.dumps({'blocker': 'The site timed out.'})}))
    elif path == 'activity':
        asyncio.run(goalbeat._after_activity(m, {**stale, 'checklist': acts}, req, fresh, acts[0]['id'], {}))
    elif path == 'after_yes':
        assert asyncio.run(goalbeat.after_yes(m, req, {'ok': True}, True, 'Done.')) == 'Done.'
    elif path == 'resume':
        from inkbox_claude.gate import codework
        monkeypatch.setattr(codework, 'redeploy', AsyncMock(return_value=(False, 'no token')))
        asyncio.run(goalbeat.resume(m, stale, {'kind': 'redeploy', 'request_id': req.id}))
    else:
        acts[0].update(state='yes', request_id=req.id)
        goalbeat._settle(m.store, stale, acts, {}, None, time.time())
    assert now_of(m, g)['status'] == 'dropped' and now_of(m, g)['ask_request_id'] is None
    m.send_to_approver.assert_not_called()


def test_a_late_answer_to_its_question_does_not_bring_it_back(m):
    g = goal(m)
    q = ask(m, g)
    drop(m, g)
    out = asyncio.run(goals.decide(m, q, 'Only Dana'))
    assert out['ok'] is False and now_of(m, g)['status'] == 'dropped'


def test_a_drop_while_a_blocker_is_being_looked_at_sends_no_question_and_no_offer(m, monkeypatch):
    for data in ({'who': 'owner', 'question': 'Should the note go to the whole club?', 'choices': ['Yes', 'No']},
                 {'who': 'assistant', 'task': 'Compare the halls', 'text': 'I will compare the halls.', 'title': 'Compare'}):
        g = goal(m)
        goals._set(m.store, g['id'], status='blocked', blocker='A form is missing.')
        goalbeat._save_state(m.store, last_question_at=0)
        offer = AsyncMock(return_value=[])
        monkeypatch.setattr(suggestions, 'offer', offer)

        async def phrase(manager, _g, data=data, g=g):
            await goals.drop(manager, g['id'], why='x')
            return data
        monkeypatch.setattr(goalbeat, 'phrase', phrase)
        asyncio.run(goalbeat.ask_blocked(m))
        offer.assert_not_called()
        m.send_to_approver.assert_not_called()
        assert now_of(m, g)['status'] == 'dropped'


def test_a_notice_about_it_still_waiting_to_go_out_is_never_sent(m, monkeypatch):
    g, other = goal(m), goal(m, title='Run the fair', outcome='The fair ran')
    m._goal_notices = [{'line': 'Dana signs in is off track.', 'goal': g['id']},
                       {'line': 'The fair is off track.', 'goal': other['id']}]
    drop(m, g)
    asyncio.run(goals.flush_notices(m))
    assert m.send_to_approver.await_count == 1
    assert m.send_to_approver.await_args.args[0] == ownergate.message('The fair is off track')


# -- a stopped run that ends late, in the manager -------------------------------------------------------------

def test_a_stopped_run_that_outran_its_live_wait_asks_and_says_nothing(m):
    g, _ = started(m, None)
    req = events_of(m, g)['B'][0]
    drop(m, g)
    m._ask_confirmation = AsyncMock()
    held = {'ok': True, 'confirm': {'tool': 'x', 'args': {}}}
    asyncio.run(GateSessionManager.deliver_late_result.__wrapped__.__wrapped__(m, req, dict(held)))
    asyncio.run(m.ask_confirmation(req, dict(held)))
    m.handle_ask = AsyncMock()
    asked = {'ok': True, 'deferred': {'kind': 'ask', 'id': 'q'}, 'ask': {'question': 'Which hall?'}}
    asyncio.run(GateSessionManager.deliver_late_result.__wrapped__.__wrapped__(m, req, asked))
    m.handle_ask.assert_not_called()
    m._ask_confirmation.assert_not_called()
    m.send_to_approver.assert_not_called()
    assert m.store.get_request(req.id).state == 'rejected'


def test_a_call_he_had_approved_that_ends_after_the_drop_is_recorded_and_not_said(m):
    g, _ = started(m, None)
    req = events_of(m, g)['B'][0]
    m.store.set_state(req.id, 'pending', status={**req.status, 'confirm': {'tool': 'mcp__x__write', 'args': {}}})
    req = m.store.get_request(req.id)

    async def perform(tool, args):
        await goals.drop(m, g['id'], why='x')
        return {'ok': False, 'error': 'refused'}
    m.jev_agent, m.caller = None, SimpleNamespace(perform=perform)
    m.card_outcome = AsyncMock()
    asyncio.run(m._perform_confirmed(req))
    m.card_outcome.assert_not_called()
    m.send_to_approver.assert_not_called()
    assert m.store.get_request(req.id).status['ended_after_drop']['ok'] is False
    assert now_of(m, g)['status'] == 'dropped'


# -- every way of dropping ----------------------------------------------------------------------------------

@pytest.fixture
def dropped(monkeypatch):
    calls, real = [], goals.drop

    async def spy(manager, gid, **kw):
        calls.append(gid)
        return await real(manager, gid, **kw)
    monkeypatch.setattr(goals, 'drop', spy)
    return calls


@pytest.mark.parametrize('words', ['Drop this goal', '3', 'cancel that goal.'])
def test_the_answer_drop_this_goal(m, dropped, words):
    g = goal(m)
    q = ask(m, g)
    m.settled.clear()
    assert asyncio.run(goals.handle_owner_text(m, None, f'#{q.id} {words}')) is True
    assert dropped == [g['id']] and now_of(m, g)['status'] == 'dropped'
    assert [c.args[0] for c in m.send_to_approver.await_args_list] == [f'Dropped {NAME}.']       # one line, once
    assert m.settled == [(q.id, f'Dropped {NAME}.')]


def test_his_undo_right_after_a_goal_was_taken_on(m, dropped):
    g = goal(m, set_by='stated')
    assert asyncio.run(goals.handle_owner_text(m, None, 'drop that goal')) is True
    assert dropped == [g['id']] and now_of(m, g)['status'] == 'dropped'
    assert [c.args[0] for c in m.send_to_approver.await_args_list] == [f'Dropped {NAME}.']


def test_no_to_a_proposed_goal(m, dropped):
    g = goal(m, status='proposed', set_by='proposed')
    req = request(m, 'proposal', state=goals.PROPOSED_STATE, status={'goal_proposal': g['id']})
    goals.link(m.store, g['id'], req.id, 'proposal')
    assert asyncio.run(goals.decide(m, req, 'no'))['ok'] is True
    assert dropped == [g['id']] and now_of(m, g)['status'] == 'dropped'


def test_the_consoles_update_drops_and_only_the_console_brings_it_back(m, dropped, monkeypatch):
    g, _ = started(m, None)
    step = events_of(m, g)['B'][0]

    async def post(changes):
        monkeypatch.setattr(routes, '_manager', lambda r: m)
        monkeypatch.setattr(routes, '_payload', AsyncMock(return_value={'id': g['id'], 'changes': changes}))
        return json.loads((await routes.post_goals_update(None)).text)
    assert asyncio.run(post({'status': 'dropped'}))['status'] == 'dropped'
    assert dropped == [g['id']] and m.store.get_request(step.id).state == 'rejected'
    with pytest.raises(ValueError):
        goals.update(m.store, g['id'], {'status': 'active'})            # the shared function a run's tool uses
    with pytest.raises(ValueError):
        goals.update(m.store, goal(m)['id'], {'status': 'dropped'})     # and it cannot drop around the drop
    assert asyncio.run(post({'status': 'active'}))['status'] == 'active'


def test_a_dropped_goals_subgoals_are_dropped_with_it(m, dropped):
    g = goal(m)
    sub = goal(m, title='Book the hall', outcome='The hall is booked', parent_id=g['id'], set_by='subgoal')
    done = goal(m, title='Pick a day', outcome='A day is picked', parent_id=g['id'], status='met')
    q = ask(m, sub)
    asyncio.run(goals.change(m, g['id'], {'status': 'dropped'}))
    assert dropped == [g['id'], sub['id']]
    assert now_of(m, sub)['status'] == 'dropped' and now_of(m, done)['status'] == 'met'
    assert m.store.get_request(q.id).state == 'rejected'


def test_dropping_it_again_ends_whatever_was_left(m):
    g = goal(m)
    drop(m, g)
    left = request(m, 'left over', state=goals.ASKED_STATE, status={'goal_ask': g['id']})
    goals.link(m.store, g['id'], left.id, 'ask')
    drop(m, g)
    assert m.store.get_request(left.id).state == 'rejected'
    assert sum(e['text'] == 'Robin dropped it' for e in goals.events(m.store, g['id'])) == 1
