"""The goal check is a timer the scheduler owns: the scheduler's tick is its only clock, a due "goals"
timer runs one full beat in code, a wake is looked at on the next tick, and none of it is ever a model
run, a proposal or a notice of its own. Fakes only; no external calls. Every goal here is invented."""
import asyncio
import json
import time

import pytest

from inkbox_claude.console import api as console_api
from inkbox_claude.gate import feeds, goalbeat, goals, goalwork, settings
from inkbox_claude.gate.goalbeat import GoalCheck
from inkbox_claude.gate.manager import GateSessionManager
from inkbox_claude.gate.schedules import ScheduleService
from inkbox_claude.gate.store import GOAL_TIMER, WATCH_TIMER
from tests.test_goalbeat import goal, manager  # noqa: F401 - the fixture
from tests.test_watch_timers import gate  # noqa: F401 - the fixture

NOW = 1_800_000_000.0
INTERVAL = 30 * 60
# The real beat and look, kept before a fixture swaps in its counted fakes.
REAL_BEAT, REAL_LOOK = goalbeat.beat, goalbeat.beat_due


@pytest.fixture
def check(manager, monkeypatch):  # noqa: F811
    """The goal check registered on a scheduler, a clock the test moves, and counted fakes for the beat
    and the look (a test that wants the real ones puts them back)."""
    monkeypatch.setenv('GOAL_HEARTBEAT_MIN', '30')
    settings.invalidate()
    goalbeat._WOKEN.clear()
    clock = [NOW]
    monkeypatch.setattr(time, 'time', lambda: clock[0])
    m = manager
    m.schedules = ScheduleService(m)
    m.goal_check = GoalCheck(m)
    m.schedules.add_code_timer(GOAL_TIMER, m.goal_check)
    calls = {'beat': 0, 'look': 0}
    hold = {}

    async def fake_beat(mgr, **kw):
        calls['beat'] += 1
        goalbeat._save_state(mgr.store, last_at=time.time(), counts={})
        if hold.get('beat') is not None:
            await hold['beat'].wait()
        return {}

    async def fake_look(mgr):
        calls['look'] += 1
        return {}

    monkeypatch.setattr(goalbeat, 'beat', fake_beat)
    monkeypatch.setattr(goalbeat, 'beat_due', fake_look)
    m.clock, m.calls, m.hold = clock, calls, hold
    yield m
    goalbeat._WOKEN.clear()


async def tick(m, at):
    m.clock[0] = at
    await m.schedules.tick(now=at)
    if m.goal_check.tasks:
        await asyncio.gather(*list(m.goal_check.tasks))


def the_timer(store):
    rows = store.system_timers(GOAL_TIMER)
    assert len(rows) == 1
    return rows[0]


def test_start_up_creates_the_goal_check_once_seeded_from_the_saved_state(check):
    m = check
    goalbeat._save_state(m.store, last_at=NOW - 600)
    m.goal_check.keep(NOW, startup=True)
    first = the_timer(m.store)
    m.goal_check.keep(NOW, startup=True)
    # A restart: a new handler, the same row, the same next run. Nothing runs early, nothing is skipped.
    again_check = GoalCheck(m)
    again_check.keep(NOW + 5, startup=True)
    again = the_timer(m.store)
    assert (again.id, again.state, again.next_run) == (first.id, 'active', NOW - 600 + INTERVAL)
    assert first.title == 'Goal check' and first.cadence == {'seconds': INTERVAL, 'minutes': 30}
    assert first.kind == GOAL_TIMER and first.prompt == '' and first.scopes == []
    # The owner's schedules never list it.
    assert m.store.schedules() == [] and m.store.schedules(['active']) == []
    # A beat overdue across the restart is due at once, not an interval later.
    goalbeat._save_state(m.store, last_at=NOW - 5 * INTERVAL)
    GoalCheck(m).keep(NOW, startup=True)
    assert the_timer(m.store).next_run == NOW


def test_start_up_through_the_scheduler_twice_changes_nothing(check):
    m = check
    goalbeat._save_state(m.store, last_at=NOW - 60)
    asyncio.run(tick(m, NOW))
    first = the_timer(m.store)
    m.schedules._code_started.clear()          # the scheduler's start-up again
    asyncio.run(tick(m, NOW + 30))
    again = the_timer(m.store)
    assert (again.id, again.next_run, again.run_count) == (first.id, NOW - 60 + INTERVAL, 0)
    assert m.calls['beat'] == 0


def test_a_due_goal_check_runs_one_beat_and_reschedules_by_the_interval(check):
    m = check

    async def run():
        await tick(m, NOW)                       # never beat before: due at once
        assert m.calls['beat'] == 1
        t = the_timer(m.store)
        assert (t.last_run, t.run_count, t.next_run, t.last_outcome) == (NOW, 1, NOW + INTERVAL, 'complete')
        assert t.consecutive_failures == 0
        await tick(m, NOW + 30)
        await tick(m, NOW + INTERVAL - 1)
        assert m.calls['beat'] == 1
        await tick(m, NOW + INTERVAL)
        assert m.calls['beat'] == 2
        t = the_timer(m.store)
        assert (t.run_count, t.next_run) == (2, NOW + 2 * INTERVAL)
    asyncio.run(run())
    assert goals.heartbeat_state(m.store)['last_at'] == NOW + INTERVAL


def test_a_new_interval_moves_the_next_beat(check, monkeypatch):
    m = check
    asyncio.run(tick(m, NOW))
    monkeypatch.setenv('GOAL_HEARTBEAT_MIN', '60')
    settings.invalidate()
    asyncio.run(tick(m, NOW + 30))
    t = the_timer(m.store)
    assert t.cadence == {'seconds': 3600, 'minutes': 60} and t.next_run == NOW + 3600


def test_a_beat_that_raises_is_tried_again_within_a_minute(check, monkeypatch):
    m = check

    async def broken(mgr, **kw):
        m.calls['beat'] += 1
        raise RuntimeError('down')
    monkeypatch.setattr(goalbeat, 'beat', broken)

    async def run():
        await tick(m, NOW)
        t = the_timer(m.store)
        assert (t.last_outcome, t.consecutive_failures, t.next_run) == ('failed', 1, NOW + goalbeat.RETRY_S)
        await tick(m, NOW + 30)
        assert m.calls['beat'] == 1
        await tick(m, NOW + 60)
        assert m.calls['beat'] == 2 and the_timer(m.store).consecutive_failures == 2
    asyncio.run(run())


def test_a_beat_still_running_skips_the_next_firing(check):
    m = check

    async def run():
        m.hold['beat'] = asyncio.Event()
        m.clock[0] = NOW
        await m.schedules.tick(now=NOW)
        await asyncio.sleep(0)
        assert m.calls['beat'] == 1 and m.goal_check.running == 'beat'
        t = the_timer(m.store)
        m.store.update_schedule(t.id, next_run=NOW + 10)       # due again while the beat still runs
        m.clock[0] = NOW + INTERVAL + 100
        await m.schedules.tick(now=NOW + INTERVAL + 100)
        await asyncio.sleep(0)
        assert m.calls == {'beat': 1, 'look': 0}                 # no second beat, no look beside it
        assert the_timer(m.store).run_count == 1
        m.hold['beat'].set()
        await asyncio.gather(*list(m.goal_check.tasks))
        assert m.goal_check.running is None
        # The beat saved its start: it is due again an interval after that, which has passed.
        assert the_timer(m.store).next_run == NOW + INTERVAL + 100
        m.hold['beat'] = None
        await tick(m, NOW + INTERVAL + 130)
        assert m.calls['beat'] == 2
    asyncio.run(run())


def test_goals_off_means_the_timer_is_paused_and_no_beat(check, monkeypatch):
    m = check
    monkeypatch.setenv('GATE_GOALS', '0')
    settings.invalidate()

    async def run():
        await tick(m, NOW)
        await tick(m, NOW + 10 * INTERVAL)
        t = the_timer(m.store)
        assert (t.state, t.next_run) == ('paused', None)
        assert m.calls == {'beat': 0, 'look': 0}
        goalbeat._poke()                                    # a wake while goals are off starts nothing
        await tick(m, NOW + 10 * INTERVAL + 30)
        assert m.calls == {'beat': 0, 'look': 0}
        # Resuming the timer is turning goals on; pausing it is turning them off.
        assert m.schedules.valid_actions(t) == ['resume']
        out = await console_api.schedule_action(m, {'id': t.id, 'action': 'resume'})
        assert out['schedule']['state'] == 'active' and out['schedule']['actions'] == ['pause']
        assert m.store.settings()['GATE_GOALS'] == '1' and goals.enabled()
        await tick(m, NOW + 10 * INTERVAL + 60)
        assert m.calls['beat'] == 1
        out = await console_api.schedule_action(m, {'id': t.id, 'action': 'pause'})
        assert out['schedule']['state'] == 'paused' and m.store.settings()['GATE_GOALS'] == '0'
        await tick(m, NOW + 30 * INTERVAL)
        assert m.calls['beat'] == 1
    asyncio.run(run())


def test_pausing_all_schedules_leaves_the_goal_check_running(check):
    m = check
    m.store.set_setting('GATE_SCHEDULES_PAUSED', '1')
    settings.invalidate()
    asyncio.run(tick(m, NOW))
    assert m.calls['beat'] == 1 and the_timer(m.store).state == 'active'


def test_without_prepared_actions_the_goal_check_cannot_be_resumed(check, monkeypatch):
    m = check
    monkeypatch.setenv('GATE_PREPARE', '0')
    settings.invalidate()
    asyncio.run(tick(m, NOW))
    t = the_timer(m.store)
    assert t.state == 'paused' and m.schedules.valid_actions(t) == [] and m.calls['beat'] == 0


def test_a_wake_leads_to_a_look_on_the_next_tick(check):
    m = check
    g = goal(m)

    async def run():
        await tick(m, NOW)                                  # the beat
        assert m.calls == {'beat': 1, 'look': 0}
        await tick(m, NOW + 30)                             # half a minute after the beat: no look yet
        assert m.calls['look'] == 0
        goalbeat.wake(m.store, g['id'], 'a reply arrived', kind='reply')
        await tick(m, NOW + 40)                             # the next tick after the wake looks
        assert m.calls['look'] == 1
        await tick(m, NOW + 70)                             # nothing woke it again within the minute
        assert m.calls['look'] == 1
        await tick(m, NOW + 100)                            # at least once a minute between beats
        assert m.calls['look'] == 2
        await tick(m, NOW + 130)
        assert m.calls['look'] == 2
    asyncio.run(run())
    assert goals.get(m.store, g['id'])['look']['wakes'][-1]['why'] == 'a reply arrived'
    assert m.calls['beat'] == 1


def test_a_wake_while_the_beat_is_due_is_taken_by_the_beat(check):
    m = check
    goalbeat._poke()
    asyncio.run(tick(m, NOW))
    assert m.calls == {'beat': 1, 'look': 0} and not goalbeat._WOKEN.is_set()


def test_a_goal_event_carries_the_timer_that_started_it(check, monkeypatch):
    m = check
    monkeypatch.setattr(goalbeat, 'beat', REAL_BEAT)
    queued = []
    monkeypatch.setattr(GateSessionManager, 'queue_goal_event',
                        lambda self, chat, sid, meta, body='': queued.append((sid, meta)) or True)
    g = goal(m, done_when={'kind': 'env', 'name': 'EXAMPLE_FLAG'})
    asyncio.run(tick(m, NOW))
    t = the_timer(m.store)
    assert len(queued) == 1
    sid, meta = queued[0]
    assert meta['timer_id'] == t.id and meta['timer'] == {'kind': GOAL_TIMER, 'timer_id': t.id}
    # Everything it carried before is still there.
    assert meta['origin'] == 'goal' and meta['goal_id'] == g['id'] and meta['request_id']
    assert sid == f"goal:{g['id']}:{meta['request_id']}" and meta['what']
    # Outside the timer's run (a beat run by hand from the console) a goal event names no timer.
    queued.clear()
    assert goalwork.submit(m, g, meta['request_id'], 'look at where it stands')
    assert 'timer_id' not in queued[0][1] and 'timer' not in queued[0][1]


def test_the_goal_check_never_makes_a_model_request_an_approval_or_a_notice(check, monkeypatch):
    m = check
    monkeypatch.setattr(goalbeat, 'beat', REAL_BEAT)
    monkeypatch.setattr(goalbeat, 'beat_due', REAL_LOOK)

    async def run():
        for at in (NOW, NOW + 30, NOW + 90, NOW + 200, NOW + INTERVAL, NOW + INTERVAL + 60):
            await tick(m, at)
        goalbeat._poke()
        await tick(m, NOW + INTERVAL + 90)
    asyncio.run(run())
    assert the_timer(m.store).run_count == 2
    with m.store._lock:
        assert m.store._db.execute('SELECT COUNT(*) AS n FROM requests').fetchone()['n'] == 0
        assert m.store._db.execute('SELECT COUNT(*) AS n FROM schedule_runs').fetchone()['n'] == 0
    m.send_to_approver.assert_not_called()
    m.send.assert_not_called()
    m.execute.assert_not_called()
    assert all(t.state != 'proposed' for t in m.store.system_timers(GOAL_TIMER))



def test_a_goal_row_with_nothing_to_run_it_never_beats(check):
    m = check
    m.goal_check.keep(NOW, startup=True)
    m.schedules.code_timers.clear()            # a gate built without its loops (the replay worker)
    asyncio.run(tick(m, NOW + 10 * INTERVAL))
    assert m.calls == {'beat': 0, 'look': 0}
    with m.store._lock:
        assert m.store._db.execute('SELECT COUNT(*) AS n FROM requests').fetchone()['n'] == 0


def test_console_lists_the_goal_check_as_a_timer(check):
    m = check
    asyncio.run(tick(m, NOW))
    rows = [r for r in console_api.schedule_list(m.store, m.schedules)['schedules'] if r.get('system')]
    assert len(rows) == 1
    row = rows[0]
    assert row['title'] == 'Goal check' and row['kind'] == GOAL_TIMER
    assert row['cadence_text'] == 'every 30 minutes' and row['state_label'] == 'Active'
    assert row['next_run'] == NOW + INTERVAL and row['next_run_text']
    assert row['last_run']['started_at'] == NOW and row['last_run']['outcome'] == 'complete'
    assert row['run_count'] == 1 and row['actions'] == ['pause'] and row['capabilities'] == []
    with pytest.raises(ValueError):
        asyncio.run(m.schedules.edit(row['id'], owner=True, changes={'prompt': 'do something else'}))
    with pytest.raises(ValueError):
        asyncio.run(m.schedules.action(row['id'], 'run_now', owner=True))
    assert console_api.schedule_runs_view(m.store, row['id'])['runs'][0]['started_at'] == NOW


def test_tick_with_model_schedules_and_watch_timers_is_unchanged_beside_the_goal_check(gate, monkeypatch):  # noqa: F811
    g = gate
    s = g.store.create_schedule(chat_id='owner', task_id=g.store.create_task('Check')['id'], title='Check',
                                prompt='check something', kind='every', scopes=[], timezone='America/New_York',
                                report_mode='changed', cadence_kind='every', cadence={'minutes': 30})
    g.store.update_schedule(s.id, state='active', next_run=NOW - 1)
    g.sources.append(g.source('mail'))
    beats = []

    async def fake_beat(mgr, **kw):
        beats.append(time.time())
        goalbeat._save_state(mgr.store, last_at=time.time())
        return {}

    async def fake_look(mgr):
        return {}
    monkeypatch.setattr(goalbeat, 'beat', fake_beat)
    monkeypatch.setattr(goalbeat, 'beat_due', fake_look)
    check = GoalCheck(g.manager)
    g.schedules.add_code_timer(GOAL_TIMER, check)

    async def run(at):
        g.clock[0] = at
        await g.schedules.tick(now=at)
        await asyncio.gather(*list(g.feeds.tasks), *list(check.tasks))
    asyncio.run(run(NOW))
    # The model schedule and the watch timer run exactly as before, the goal check beside them.
    fired = g.store.get_schedule(s.id)
    assert fired.run_count == 1 and fired.last_request_id
    assert g.calls == {'mail': 1} and len(g.store.system_timers(WATCH_TIMER)) == 1
    assert beats == [NOW] and len(g.store.system_timers(GOAL_TIMER)) == 1
    assert [x.id for x in g.store.schedules()] == [s.id]
    assert json.loads(g.store.settings()['GOAL_HEARTBEAT_STATE'])['last_at'] == NOW
    # Pausing schedules still stops model runs, and only them.
    g.store.set_setting('GATE_SCHEDULES_PAUSED', '1')
    g.store.update_schedule(s.id, next_run=NOW + 50)
    goalbeat._save_state(g.store, last_at=NOW - INTERVAL)
    check._seed = None
    asyncio.run(run(NOW + 100))
    assert g.store.get_schedule(s.id).run_count == 1
    assert g.calls == {'mail': 2} and beats == [NOW, NOW + 100]
    assert feeds.disabled() == set()
