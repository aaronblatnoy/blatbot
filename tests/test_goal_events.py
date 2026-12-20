"""A planned goal's work is ordinary work (gate/goalwork.py): each ready step becomes one event on the
assistant's normal path, waiting on a person or a set time is a timer, a late reply gets a follow-up, and
a goal's event can do nothing the goal could not. Every goal, person and number here is invented."""
import asyncio
import inspect
import json
import time

import pytest

from inkbox_claude.gate import alwaysrules, goalbeat, goalplan, goals, goalwork, outcomes, permhook, settings
from inkbox_claude.gate.manager import GateSessionManager, OWNER_THREAD
from tests.test_goal_projects import AUDIT, audit_goal, report, with_done  # noqa: F401
from tests.test_goalbeat import ARGS, WRITE, beat, manager, request  # noqa: F401

WEEK = 7 * 86400


@pytest.fixture
def ev(manager, monkeypatch):      # noqa: F811
    monkeypatch.setenv('GOAL_EVENTS', '1')
    monkeypatch.setenv('GOAL_RUNS_PER_HOUR', '50')
    settings.invalidate()
    return manager


def tid(m, req):
    return m.store.task_id_for_request(req.id)


def planning(m, rid):
    """A goal's planning run: a prepared goal run for no one activity."""
    st = m.store.get_request(rid).status or {}
    item = (st.get('prepare') or {}).get('item') or {}
    return st.get('feed_source') == 'goal' and not item.get('activity')


def events_of(m, g):
    out = {}
    for link in goals.links(m.store, g['id']):
        if link['role'] == 'event':
            req = m.store.get_request(link['request_id'])
            out.setdefault(req.status['goal_event']['activity']['id'], []).append(req)
    return out


def acts_of(m, g):
    return {a['id']: a for a in goals.plan_of(m.store, goals.get(m.store, g['id']))}


def looks(m, g):
    return [e['text'] for e in goals.events(m.store, g['id'], 200) if e['kind'] == 'look']


def finish(m, req, *, ok=True, done=True, state=None, status=None, report_=None):
    """The event's run ended on the normal path (manager._execute calls goalwork.finished)."""
    body = report_ if report_ is not None else {'done': done, 'progress': 'did the step'}
    st = {**(m.store.get_request(req.id).status or {}), 'ok': ok, 'raw': json.dumps(body), **(status or {})}
    m.store.set_state(req.id, state or ('done' if ok else 'failed'), status=st)
    asyncio.run(goalwork.finished(m, m.store.get_request(req.id), st))


def timers_of(m):
    with m.store._lock:
        return [dict(r) for r in m.store._db.execute("SELECT * FROM followups WHERE kind='goal' ORDER BY id")]


def started(m, g):
    """A after a look: B and D (both ready after A) are events."""
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': with_done(AUDIT, 'A')})
    out = beat(m)['goals'][0]
    return g, out


# -- an activity becomes one event on the normal path ------------------------------------------

def test_a_ready_activity_becomes_one_event_with_its_own_task(ev):
    m = ev
    g, out = started(m, None)
    evs = events_of(m, g)
    assert set(evs) == {'B', 'D'} and all(len(v) == 1 for v in evs.values())
    b = evs['B'][0]
    assert 'prepare' not in b.status and 'feed_source' not in b.status       # not the prepared path
    assert b.status['goal_event']['goal_id'] == g['id']
    assert b.scopes == goalbeat.scopes() and 'blatbot_admin' not in b.scopes   # never wider than the goal
    assert tid(m, b) != tid(m, evs['D'][0])                                  # each its own task
    assert 'Ask the vendor for the test report' in m.store.get_task(tid(m, b))['title']
    assert b.chat_id == OWNER_THREAD and b.state == 'approved'
    assert m.execute.await_count == 2
    assert all(c.kwargs.get('notify') is False for c in m.execute.await_args_list)
    acts = acts_of(m, g)
    assert acts['B']['state'] == acts['D']['state'] == 'running'
    assert out['decision'] == 'act' and 'started Ask the vendor for the test report; Turn on two-step sign-in' in looks(m, g)[0]


def test_the_event_goes_through_the_inbox_like_a_fired_schedule(ev, monkeypatch):
    # Since 2026-12-14 a goal's event is an inbox event of its own kind ("goal"), decided there as the
    # goal's work (tests/test_goal_inbox.py), where it used to be a timer event: still through the inbox.
    m = ev
    queued = []
    monkeypatch.setattr(GateSessionManager, 'queue_goal_event',
                        lambda self, chat, sid, meta, body='': queued.append((chat, sid, meta)) or True, raising=True)
    g, _ = started(m, None)
    assert {q[2]['request_id'] for q in queued} >= {r.id for v in events_of(m, g).values() for r in v}
    assert all(q[0] == OWNER_THREAD and q[2]['goal_id'] == g['id'] for q in queued)
    m.execute.assert_not_awaited()                                           # the inbox runs it

    async def reached():
        await m.handle_goal_event({'meta_json': json.dumps(queued[0][2])})
        await asyncio.sleep(0)
    asyncio.run(reached())
    m.execute.assert_awaited_once()


def test_never_a_second_event_for_an_activity_while_the_first_is_open(ev):
    m = ev
    g, _ = started(m, None)
    for _ in range(3):
        goals._set(m.store, g['id'], next_check_at=0)
        beat(m)
    assert {k: len(v) for k, v in events_of(m, g).items()} == {'B': 1, 'D': 1}
    a = acts_of(m, g)['B']
    assert asyncio.run(goalwork.start_event(m, goals.get(m.store, g['id']), {**a, 'state': 'todo'}, time.time())) is None


def test_the_finished_hook_is_where_every_request_finishes():
    src = inspect.getsource(inspect.unwrap(GateSessionManager._execute))
    seg = src[src.index('if (req.status or {}).get("goal_event")'):][:300]
    assert 'goalwork.finished(self, req, status)' in seg and 'return ""' in seg
    # perform_confirmed's body is _perform_confirmed (its wrapper only adds the floor's end, gate/dmfloor.py).
    for fn in (GateSessionManager._perform_confirmed, GateSessionManager.deliver_late_result):
        assert 'goalwork.finished(self, req, status)' in inspect.getsource(inspect.unwrap(fn))
    assert 'goalwork.run_event' in inspect.getsource(GateSessionManager.handle_timer_event)
    assert 'goalwork.timer_fired' in inspect.getsource(GateSessionManager._run_followup)


# -- its finish, failure and decline ---------------------------------------------------------------

def test_finish_failure_and_decline_each_update_the_activity_and_wake_the_goal(ev):
    m = ev
    g, _ = started(m, None)
    evs = events_of(m, g)
    goals._set(m.store, g['id'], next_check_at=time.time() + WEEK)
    finish(m, evs['B'][0], ok=True, done=True)
    assert acts_of(m, g)['B']['state'] == 'done'
    assert goals.get(m.store, g['id'])['next_check_at'] <= time.time()      # woken
    finish(m, evs['D'][0], ok=False)
    assert acts_of(m, g)['D']['state'] == 'failed'
    # A decline: his no on the step's card, then the run ended.
    g2 = report(m, audit_goal(m, title='Second audit', cadence_s=WEEK), {'activities': with_done(AUDIT, 'A')})
    beat(m, only=g2['id'])
    d = events_of(m, g2)['D'][0]
    finish(m, d, ok=True, done=False, status={'refused_tools': [WRITE], 'deferred_decision': {'id': 'x', 'allow': False}})
    assert acts_of(m, g2)['D']['state'] == 'declined'
    # Not done and no no: back to not started, so the next look may try again.
    b = events_of(m, g2)['B'][0]
    finish(m, b, ok=True, done=False)
    assert acts_of(m, g2)['B']['state'] == 'todo'


def test_a_held_card_shows_as_waiting_on_his_yes(ev):
    m = ev
    g, _ = started(m, None)
    b = events_of(m, g)['B'][0]
    m.store.set_state(b.id, 'pending', status={**b.status, 'confirm': {'tool': WRITE, 'kind': 'send', 'args': ARGS}})
    assert acts_of(m, g)['B']['state'] == 'yes'
    assert goalbeat._work_moved(m.store, goals.get(m.store, g['id']))          # the poll wakes it
    out = asyncio.run(goalbeat.beat_due(m))['goals'][0]
    assert out['decision'] == 'wait' and goals.get(m.store, g['id'])['ask_request_id'] == b.id


def test_what_a_step_found_is_news_and_its_question_goes_through_ask_once(ev):
    m = ev
    g, _ = started(m, None)
    b = events_of(m, g)['B'][0]
    finish(m, b, ok=True, done=False, report_={'done': False, 'found': 'the vendor moved to a new portal',
                                              'needs_owner': True, 'question': 'Which address should the request go to?',
                                              'choices': ['the old one', 'the new portal']})
    assert any(e['kind'] == 'found' for e in goals.events(m.store, g['id']))
    assert m.send_to_approver.call_count == 1 and 'ask' in m.send_to_approver.call_args.kwargs


# -- timers ------------------------------------------------------------------------------------

def reply_waiting(m):
    g, _ = started(m, None)
    evs = events_of(m, g)
    finish(m, evs['B'][0], ok=True, done=True)
    beat(m, only=g['id'])                                                     # B done: C's wait starts
    return g, evs


def test_a_reply_wait_is_a_goal_timer_at_its_expected_time(ev):
    m = ev
    g, evs = reply_waiting(m)
    c = acts_of(m, g)['C']
    assert c['state'] == 'waiting' and c['timer_id']
    t = next(t for t in timers_of(m) if t['id'] == c['timer_id'])
    assert t['status'] == 'pending' and abs(t['due_at'] - (c['started_at'] + 48 * 3600)) < 2
    assert t['task_id'] == tid(m, evs['B'][0])                              # on the task that asked
    assert 'a reply expected for' in t['note']
    snap = goals.project_view(m.store, goals.get(m.store, g['id']))['snapshot']
    assert any(x['activity'] == 'C' and x.get('timer_id') == t['id'] for x in snap['timers'])


def test_a_reply_before_its_timer_completes_the_activity_and_cancels_the_timer(ev):
    m = ev
    g, evs = reply_waiting(m)
    c = acts_of(m, g)['C']
    m.store.task_event(tid(m, evs['B'][0]), 'inbound', 'Here is the test report, attached.', chat_id='email:vendor')
    assert goalwork.reply_arrived(m.store, goals.get(m.store, g['id']))
    out = asyncio.run(goalbeat.beat_due(m))['goals'][0]
    assert acts_of(m, g)['C']['state'] == 'done'
    assert next(t for t in timers_of(m) if t['id'] == c['timer_id'])['status'] == 'cancelled'
    assert any(e['kind'] == 'reply' and 'test report' in e['text'] for e in goals.events(m.store, g['id']))
    assert out['decision'] == 'act' and any(planning(m, r) for r in out['requests'])
    assert 'a reply came' in looks(m, g)[0]
    assert 'E' in {k for k in events_of(m, g)}                                # the fix starts as its own event


def test_the_timer_first_marks_the_reply_late_and_adds_the_follow_up(ev):
    m = ev
    g, evs = reply_waiting(m)
    c = acts_of(m, g)['C']
    plan = goals.get(m.store, g['id'])['checklist']
    for a in plan:
        if a['id'] == 'C':
            a['started_at'] = time.time() - 49 * 3600
    goals._set(m.store, g['id'], checklist=plan, next_check_at=time.time() + WEEK)
    row = next(t for t in timers_of(m) if t['id'] == c['timer_id'])
    m.store.mark_followup_fired(row['id'])
    asyncio.run(goalwork.timer_fired(m, row))
    assert goals.get(m.store, g['id'])['next_check_at'] <= time.time()      # the timer woke it
    out = asyncio.run(goalbeat.beat_due(m))['goals'][0]
    acts = acts_of(m, g)
    assert acts['Cf1']['text'] == "Follow up: Wait for the vendor's report" and acts['Cf1']['after'] == ['B']
    assert acts['C']['state'] == 'waiting' and acts['C']['late_seen'] is True
    assert 'Cf1' in events_of(m, g)                                           # the follow-up is a step, on a card
    assert 'a follow-up for the late reply' in looks(m, g)[0]
    # Once the follow-up went out, the reply's wait starts again with a new timer.
    finish(m, events_of(m, g)['Cf1'][0], ok=True, done=True)
    c2 = acts_of(m, g)['C']
    assert c2['started_at'] > time.time() - 5 and c2['timer_id'] != c['timer_id'] and not c2.get('late_seen')


def test_a_step_at_a_set_time_waits_on_a_timer_then_starts(ev):
    m = ev
    soon = time.time() + 3 * 3600
    plan = [{'id': 'R', 'text': 'Book the re-test', 'kind': 'action', 'hours': 1, 'after': [],
             'at': time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(soon))}]
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': plan})
    beat(m)
    r = acts_of(m, g)['R']
    assert r['state'] == 'waiting' and abs(r['at'] - int(soon)) < 2 and events_of(m, g) == {}
    row = next(t for t in timers_of(m) if t['id'] == r['timer_id'])
    assert abs(row['due_at'] - int(soon)) < 2
    assert abs(goals.get(m.store, g['id'])['next_check_at'] - int(soon)) < 2
    m.store.mark_followup_fired(row['id'])
    asyncio.run(goalwork.timer_fired(m, row))
    asyncio.run(goalbeat.beat_due(m))
    assert 'R' in events_of(m, g)


# -- guards ------------------------------------------------------------------------------------

def test_at_most_three_open_events_and_the_hourly_cap_counts_events(ev, monkeypatch):
    m = ev
    acts = [{'id': f'p{n}', 'text': f'Send form {n}', 'kind': 'action', 'hours': 1, 'after': []} for n in range(5)]
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': acts})
    beat(m)
    assert len(events_of(m, g)) == goalplan.MAX_OPEN_ASKS
    goals._set(m.store, g['id'], next_check_at=0)
    out = beat(m)['goals'][0]
    assert out['decision'] == 'wait' and len(events_of(m, g)) == 3
    monkeypatch.setenv('GOAL_RUNS_PER_HOUR', '4')
    settings.invalidate()
    g2 = report(m, audit_goal(m, title='Other', cadence_s=WEEK), {'activities': with_done(AUDIT, 'A')})
    out = beat(m, only=g2['id'])['goals'][0]
    assert len(events_of(m, g2)) == 1                                         # 3 + 1 = the cap of 4


def event_req(m, scopes=None):
    req = request(m, 'a step', state='running', status={'goal_event': {'goal_id': 1, 'activity': {'id': 'B'}}})
    if scopes is not None:
        m.store.set_scopes(req.id, scopes)
    return m.store.get_request(req.id)


def decide(m, req, name, args, allowed=None):
    return permhook.decide(req, name, args, set(allowed or [name]), from_owner=True, protected=[], manager=m,
                           confirm_sends=True, owner_handle=lambda *a: False)


def test_a_goals_event_cannot_do_what_the_goal_could_not(ev):
    m = ev
    req = event_req(m)
    assert decide(m, req, outcomes.SEND_TOOL, {'to': 'owner', 'text': 'done'})[0] == 'deny'
    assert decide(m, req, outcomes.ASK_TOOL, {'question': 'Which one should I use?', 'kind': 'input'})[0] == 'deny'
    assert decide(m, req, 'mcp__host__request_access', {'access': ['x'], 'why': 'y'})[0] == 'deny'
    assert decide(m, req, 'mcp__host__admin_set_setting', {})[0] == 'deny'
    assert decide(m, req, 'mcp__host__set_followup', {})[0] == 'deny'
    assert decide(m, req, 'mcp__host__change_code', {})[0] == 'deny'
    assert decide(m, req, 'mcp__example-mail__get_thread', {'q': 'patient chart'})[0] == 'deny'
    assert decide(m, req, 'mcp__example-docs__update_doc', {'id': 'x'}, allowed=['other'])[0] == 'deny'   # out of scope
    # Every change waits for his yes on its own card.
    assert decide(m, req, WRITE, ARGS)[0] == 'defer'
    assert decide(m, req, 'mcp__example-docs__update_doc', {'id': 'x', 'text': 'new'})[:1] == ('defer',)
    # A read runs; an always-allow rule he made lets its kind of step run.
    assert decide(m, req, 'mcp__example-docs__get_doc', {'id': 'x'})[0] == 'allow'
    alwaysrules.add(m.store, 'mcp__example-docs__update_doc', {'id': 'x', 'text': 'new'})
    assert decide(m, req, 'mcp__example-docs__update_doc', {'id': 'x', 'text': 'new'})[0] == 'allow'


def test_the_planning_run_only_plans(ev):
    m = ev
    g, out = started(m, None)
    goals._set(m.store, g['id'], next_check_at=0)
    out = beat(m, only=g['id'], force=True)['goals'][0]
    main = next(r for r in out['requests'] if planning(m, r))
    req = m.store.get_request(main)
    assert req.status['prepare']['item']['planning'] is True and 'only plans' in req.prompt
    m.store.set_state(main, 'running')
    req = m.store.get_request(main)
    assert decide(m, req, WRITE, ARGS)[0] == 'deny'


def test_met_only_by_the_fixed_check_even_when_every_step_says_done(ev, tmp_path):
    m = ev
    g, _ = started(m, None)
    for reqs in events_of(m, g).values():
        finish(m, reqs[0], ok=True, done=True, report_={'done': True, 'progress': 'the audit is passed'})
    assert goals.get(m.store, g['id'])['status'] != 'met'
    (tmp_path / '.env').write_text('EXAMPLE_AUDIT_PASSED=1\n')
    assert beat(m)['goals'][0]['result'] == 'met'


def test_a_reply_timer_that_fires_at_its_exact_time_counts_as_late(ev):
    m = ev
    g, evs = reply_waiting(m)
    c = acts_of(m, g)['C']
    row = next(t for t in timers_of(m) if t['id'] == c['timer_id'])
    m.store.mark_followup_fired(row['id'])
    asyncio.run(goalwork.timer_fired(m, row))           # the clock has not passed 48 hours by even a second
    asyncio.run(goalbeat.beat_due(m))
    assert 'Cf1' in acts_of(m, g)


def test_a_planning_run_cannot_reopen_finished_work(ev):
    m = ev
    g, evs = reply_waiting(m)                              # A and B are done (B's email went out)
    report(m, g, {'activities': AUDIT})                    # a plan that says nothing is done
    acts = acts_of(m, g)
    assert acts['A']['state'] == acts['B']['state'] == 'done'
    assert 'B' not in {a['id'] for a in goalplan.ready(list(acts.values()))}


def test_one_yes_covers_the_rest_of_a_goal_steps_browser_work(ev):
    m = ev
    req = event_req(m)
    click = 'mcp__playwright__browser_click'
    args = {'element': 'Next', 'ref': 'e12'}
    assert decide(m, req, click, args)[0] == 'defer'                     # the first browser step asks
    st = dict(m.store.get_request(req.id).status)
    st['carry'] = {'yes': {'tool': click, 'input': args, 'host': 'club.example.org', 'seq': 1, 'at': time.time(),
                           'by': 'robin'}, 'count': 0, 'page': {'playwright': {'host': 'club.example.org', 'seq': 1}}}
    m.store.set_state(req.id, 'running', status=st)                       # his yes on it, as the card records it
    req = m.store.get_request(req.id)
    assert decide(m, req, click, {'element': 'Settings', 'ref': 'e20'}) == ('allow', '', 'carry')   # judged, then runs
    # Going to another site is a read (the tool table): it runs; the yes does not follow it there.
    assert decide(m, req, 'mcp__playwright__browser_navigate', {'url': 'https://elsewhere.example.com/'})[0] == 'allow'
    assert decide(m, req, click, {'element': 'Settings', 'ref': 'e20'})[0] == 'defer'
    assert decide(m, req, WRITE, ARGS)[0] == 'defer'                     # an email still asks


def test_a_ready_read_stays_in_the_planning_run_and_one_budget_counts_tasks_and_runs(ev, monkeypatch):
    m = ev
    monkeypatch.setenv('GOAL_RUNS_PER_HOUR', '3')
    settings.invalidate()
    plan = [{'id': 'R', 'text': 'Read the auditor checklist', 'kind': 'read', 'hours': 1, 'after': []},
            {'id': 'X', 'text': 'Send the access form', 'kind': 'action', 'hours': 1, 'after': []},
            {'id': 'Y', 'text': 'Start the scan agent', 'kind': 'build', 'hours': 1, 'after': []}]
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': plan})
    out = beat(m)['goals'][0]
    assert set(events_of(m, g)) == {'X', 'Y'}                                # only what needs his yes
    plans = [r for r in out['requests'] if planning(m, r)]
    assert len(plans) == 1 and len(out['requests']) == 3                    # the read went in one planning run
    assert 'ready to read: Read the auditor checklist' in looks(m, g)[0]
    assert acts_of(m, g)['R']['state'] == 'todo'                             # done when the planning run says so
    assert goalwork.events_last_hour(m.store) + goalwork.prepared_last_hour(m.store) == 3
    # The hour's three are spent: another goal's ready action waits for the cap.
    g2 = report(m, audit_goal(m, title='Other', cadence_s=WEEK),
                {'activities': [{'id': 'Z', 'text': 'Send the second form', 'kind': 'action', 'hours': 1}]})
    out = beat(m, only=g2['id'])['goals'][0]
    assert events_of(m, g2) == {} and out['result'] == 'over_budget'
