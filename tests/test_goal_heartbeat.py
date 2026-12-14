"""The goal heartbeat's look (goallook.py): gather where everything stands in code, then FINISH, WAIT or
ACT. A waiting look costs no model run; an arrival wakes the goal at once; something new makes it act; a
goal that acts without moving stops and asks once. Every goal, person and number here is invented."""
import asyncio
import json
import time

import pytest

from inkbox_claude.gate import goalbeat, goallook, goalplan, goals, settings
from tests.test_goal_projects import AUDIT, audit_goal, hold, report, run_for, with_done, yes  # noqa: F401
from tests.test_goalbeat import beat, manager, request  # noqa: F401

WEEK = 7 * 86400


@pytest.fixture
def roomy(manager, monkeypatch):     # noqa: F811
    monkeypatch.setenv('GOAL_RUNS_PER_HOUR', '50')
    settings.invalidate()
    return manager


def looks(m, g):
    return [e['text'] for e in goals.events(m.store, g['id'], 200) if e['kind'] == 'look']


def prepared_runs(m):
    with m.store._lock:
        return m.store._db.execute("SELECT COUNT(*) FROM prepared_actions WHERE source='goal'").fetchone()[0]


def waiting_goal(m, *, reply_left_h=2.0):
    """A, B done; C (the vendor's reply) waiting with `reply_left_h` hours of its 48 left; D held for his
    yes. Its cadence is a week, so the reply's expected time is the earliest wake."""
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': with_done(AUDIT, 'A')})
    out = beat(m)['goals'][0]
    runs = {run_for(m, rid): rid for rid in out['requests'] if run_for(m, rid)}
    hold(m, runs['D'])
    hold(m, runs['B'])
    yes(m, runs['B'])
    beat(m, only=g['id'])                                    # the yes woke it: C's wait starts
    plan = goals.get(m.store, g['id'])['checklist']
    for a in plan:
        if a['id'] == 'C':
            a['started_at'] = time.time() - (48 - reply_left_h) * 3600
    goals._set(m.store, g['id'], checklist=plan)
    beat(m, only=g['id'], force=True)                       # settle a look on that state
    return goals.get(m.store, g['id']), runs


# -- WAIT --------------------------------------------------------------------------------------

def test_a_due_look_that_only_waits_starts_no_run_and_logs_what_it_waits_on(roomy):
    m = roomy
    g, runs = waiting_goal(m)
    m.execute.reset_mock()
    m.send_to_approver.reset_mock()
    n = prepared_runs(m)
    goals._set(m.store, g['id'], next_check_at=0)           # due
    out = beat(m)['goals'][0]
    assert out['decision'] == 'wait'
    assert prepared_runs(m) == n                             # no run of any kind
    m.execute.assert_not_called()
    m.send_to_approver.assert_not_called()                   # and nothing to him
    line = looks(m, g)[0]
    assert line.startswith("Waited on a reply for Wait for the vendor's report until ")
    assert '; your yes on Turn on two-step sign-in. Next look ' in line


def test_the_next_look_is_the_earliest_wake_capped_by_the_cadence(roomy):
    m = roomy
    g, _ = waiting_goal(m, reply_left_h=2.0)
    goals._set(m.store, g['id'], next_check_at=0)
    beat(m)
    g = goals.get(m.store, g['id'])
    expected = next(a['started_at'] for a in g['checklist'] if a['id'] == 'C') + 48 * 3600
    assert abs(g['next_check_at'] - expected) < 5
    assert g['look']['next']['why'] == "a reply for Wait for the vendor's report"
    # With a shorter cadence than the reply's time, the cadence wins.
    goals._set(m.store, g['id'], cadence_s=3600, next_check_at=0)
    beat(m)
    g = goals.get(m.store, g['id'])
    assert abs(g['next_check_at'] - (time.time() + 3600)) < 30 and g['look']['next']['why'] == 'its regular look'


def test_a_look_that_is_not_due_and_has_nothing_new_is_silent(roomy):
    m = roomy
    g, _ = waiting_goal(m)
    n = len(looks(m, g))
    out = beat(m)['goals'][0]
    assert out['decision'] == 'none' and len(looks(m, g)) == n


# -- waking on arrival -------------------------------------------------------------------------

def due_now(m, g):
    return asyncio.run(goalbeat.beat_due(m))['goals']


def test_his_no_wakes_the_goal_at_once_and_the_look_replans(roomy):
    m = roomy
    g, runs = waiting_goal(m)
    assert due_now(m, g) == []                               # nothing due, nothing moved
    m.store.set_state(runs['D'], 'rejected')                 # his no on D's card: no hook, read by the poll
    out = due_now(m, g)
    assert len(out) == 1 and out[0]['decision'] == 'act'
    assert any(run_for(m, rid) is None for rid in out[0]['requests'])     # one planning run
    assert 'a no on Turn on two-step sign-in' in looks(m, g)[0]


def test_a_finished_run_and_his_yes_wake_the_goal(roomy):
    m = roomy
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': with_done(AUDIT, 'A')})
    out = beat(m)['goals'][0]
    runs = {run_for(m, rid): rid for rid in out['requests'] if run_for(m, rid)}
    goals._set(m.store, g['id'], next_check_at=time.time() + WEEK)
    hold(m, runs['B'])                                       # its run ended, held: a wake
    g2 = goals.get(m.store, g['id'])
    assert g2['next_check_at'] <= time.time() and g2['look']['wakes'][-1]['why'].endswith('ended')
    assert len(due_now(m, g)) == 1
    goals._set(m.store, g['id'], next_check_at=time.time() + WEEK)
    yes(m, runs['B'])                                        # his yes: a wake
    assert goals.get(m.store, g['id'])['next_check_at'] <= time.time()
    out = due_now(m, g)
    assert len(out) == 1
    assert goals.plan_of(m.store, goals.get(m.store, g['id']))[2]['state'] == 'waiting'   # C's wait started


def test_a_feed_item_tied_to_it_is_new_information_and_the_look_acts(roomy):
    m = roomy
    g, _ = waiting_goal(m)
    goalbeat.signal(m.store, g['id'], 'mail: the vendor says the report ships Friday')
    out = due_now(m, g)
    assert out[0]['decision'] == 'act' and any(run_for(m, rid) is None for rid in out[0]['requests'])
    assert 'new information' in looks(m, g)[0]


def test_a_subgoal_met_wakes_its_parent(roomy, tmp_path):
    from tests.test_goal_projects import PENTEST
    m = roomy
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': with_done([AUDIT[0], PENTEST, {**AUDIT[5], 'after': ['S']}], 'A')})
    sub = goals.get(m.store, goalplan.activities(goals.get(m.store, g['id'])['checklist'])[1]['goal_id'])
    goals._set(m.store, g['id'], next_check_at=time.time() + WEEK)
    (tmp_path / '.env').write_text('EXAMPLE_PENTEST_PASSED=1\n')
    beat(m, only=sub['id'])
    assert goals.get(m.store, sub['id'])['status'] == 'met'
    assert goals.get(m.store, g['id'])['next_check_at'] <= time.time()
    assert goals.get(m.store, g['id'])['look']['wakes'][-1]['why'] == 'the subgoal Pen test passes is met'


# -- ACT and its guards ------------------------------------------------------------------------

def test_a_goal_that_acts_without_moving_stops_and_asks_once(roomy):
    m = roomy
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': with_done(AUDIT, *'ABCDEF')})
    plans = 0
    for _ in range(goallook.STALL_ACTS):
        goals._set(m.store, g['id'], next_check_at=0)
        out = beat(m)['goals'][0]
        assert out['decision'] == 'act'                      # nothing left that is ready: a planning run
        plans += 1
    m.send_to_approver.reset_mock()
    goals._set(m.store, g['id'], next_check_at=0)
    out = beat(m)['goals'][0]
    assert out['decision'] == 'stalled'
    assert m.send_to_approver.call_count == 1
    text = m.send_to_approver.call_args.args[0]
    assert 'Should I keep trying' in text and 'ask' in m.send_to_approver.call_args.kwargs
    assert looks(m, g)[0].startswith('Stopped acting:')
    # While the question is open it neither acts nor asks again.
    n = prepared_runs(m)
    for _ in range(3):
        goals._set(m.store, g['id'], next_check_at=0)
        beat(m)
    assert prepared_runs(m) == n and m.send_to_approver.call_count == 1
    # His answer is news: the count starts again and the look acts on it.
    ask = goals.get(m.store, g['id'])['ask_request_id']
    asyncio.run(goals.decide(m, m.store.get_request(ask), 'keep trying, the auditor moved the date'))
    out = beat(m, only=g['id'])['goals'][0]
    assert out['decision'] == 'act' and 'your answer' in looks(m, g)[0]


def test_the_hourly_budget_still_holds(manager):           # noqa: F811
    m = manager
    m_setenv = pytest.MonkeyPatch()
    m_setenv.setenv('GOAL_RUNS_PER_HOUR', '1')
    settings.invalidate()
    try:
        g = report(m, audit_goal(m), {'activities': with_done(AUDIT, 'A')})
        out = beat(m)['goals'][0]
        assert len(out['requests']) == 1                     # B started; D refused by the budget
        g = goals.get(m.store, g['id'])
        assert {a['id']: a['state'] for a in g['checklist']}['D'] == 'todo'
        assert g['next_check_at'] <= time.time() + goals.MIN_CHECK_S + 5
    finally:
        m_setenv.undo()
        settings.invalidate()


def test_three_open_asks_and_more_ready_is_a_wait_not_a_fourth(roomy):
    m = roomy
    acts = [{'id': f'p{n}', 'text': f'Send form {n}', 'kind': 'action', 'hours': 1, 'after': []} for n in range(5)]
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': acts})
    out = beat(m)['goals'][0]
    started = [rid for rid in out['requests'] if run_for(m, rid)]
    assert len(started) == goalplan.MAX_OPEN_ASKS
    for rid in started:
        hold(m, rid)
    goals._set(m.store, g['id'], next_check_at=0)
    out = beat(m)['goals'][0]
    assert out['decision'] == 'wait' and not out.get('requests')


def test_met_is_decided_only_by_the_fixed_check_and_logged(roomy, tmp_path):
    m = roomy
    g, _ = waiting_goal(m)
    report(m, g, {'activities': with_done(AUDIT, *'ABCDEF'), 'progress': 'all done, it passed'})
    assert goals.get(m.store, g['id'])['status'] != 'met'
    (tmp_path / '.env').write_text('EXAMPLE_AUDIT_PASSED=1\n')
    out = beat(m)['goals'][0]
    assert out['result'] == 'met' and looks(m, g)[0] == 'Finished: EXAMPLE_AUDIT_PASSED is set on the server.'


# -- what he can read --------------------------------------------------------------------------

def test_the_console_data_carries_the_snapshot(roomy):
    m = roomy
    g, runs = waiting_goal(m)
    goals._set(m.store, g['id'], next_check_at=0)
    beat(m)
    row = next(r for r in goals.console_view(m.store)['goals'] if r['id'] == g['id'])
    snap = row['project']['snapshot']
    assert snap['decision'] == 'wait' and snap['line'].startswith('Waited on')
    by_req = {w['request_id']: w for w in snap['work']}
    assert by_req[runs['D']]['label'] == 'waiting on your yes' and by_req[runs['D']]['activity'] == 'D'
    timer = next(t for t in snap['timers'] if t['activity'] == 'C')
    assert timer['what'] == 'a reply expected' and timer['at'] > time.time()
    assert snap['next']['at'] == pytest.approx(timer['at'], abs=5) and snap['next']['why'].startswith('a reply for')
    finished = {w['request_id']: w for w in snap['recent']}
    assert finished[runs['B']]['label'] == 'finished' and finished[runs['B']]['result']['kind']
    assert '@' not in json.dumps(snap)                       # no message body or address


def test_an_old_flat_checklist_is_not_looked_at_this_way(manager):   # noqa: F811
    g = audit_goal(manager, checklist=['read the checklist', 'fix the findings'])
    out = beat(manager)['goals'][0]
    assert out['result'] == 'run' and 'decision' not in out
    assert looks(manager, g) == [] and goals.get(manager.store, g['id'])['look'] == {}


def test_a_run_cannot_set_what_code_keeps_on_an_activity(manager):   # noqa: F811
    g = report(manager, audit_goal(manager), {'activities': [{**AUDIT[0], 'request_id': 1, 'timer_id': 9,
                                                              'started_at': 5, 'late_seen': True}]})
    a = goals.get(manager.store, g['id'])['checklist'][0]
    assert not ({'request_id', 'timer_id', 'started_at', 'late_seen'} & set(a))
    assert goalplan.check_plan([{**AUDIT[0], 'at': 'not a time'}])[1] == 'A has a set time that cannot be read'
    plan, _ = goalplan.check_plan([{**AUDIT[0], 'at': '2031-03-01T15:00:00+00:00'}])
    assert plan[0]['at'] == 1930143600.0
