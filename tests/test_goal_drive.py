"""The owner starts work on a goal, or one of its steps, from the console (gate/goaldrive.py).

The owner, 2026-12-21, of the console's Goals page: "when i said manipulate i meant something much more meaningful
then editing the words", "like actually being able to interface witih them", "and perhaps being able to fire some
off". A press is one event into the event inbox as the goal's own; the inbox's goal handler carries it out once, by
the paths the heartbeat already uses; the page reads each step's newest run. Every goal, person and number here is
invented."""
import asyncio
import json

import pytest

from inkbox_claude.gate import goalbeat, goaldrive, goals, goalwork, settings
from inkbox_claude.gate.manager import GateSessionManager, OWNER_THREAD
from tests.test_goal_events import events_of, finish  # noqa: F401
from tests.test_goal_projects import AUDIT, audit_goal, report, with_done  # noqa: F401
from tests.test_goalbeat import beat, goal, manager, request  # noqa: F401

WEEK = 7 * 86400
STEPS = [{'text': 'List the club rooms', 'done': True}, {'text': 'Book the spring hall', 'done': False},
         {'text': 'Send Dana the booking', 'done': False}]


@pytest.fixture
def inbox(manager, monkeypatch):    # noqa: F811
    """Goal events go to a list instead of a live inbox; a repeated key is one event, as in the real inbox."""
    queued, keys = [], set()

    def queue(self, chat, sid, meta, body=''):
        if sid not in keys:
            keys.add(sid)
            queued.append((chat, sid, meta, body))
        return True
    monkeypatch.setattr(GateSessionManager, 'queue_goal_event', queue)
    return queued


def run(coro):
    async def go():
        out = await coro
        await asyncio.sleep(0)
        return out
    return asyncio.run(go())


def flat(m, **kw):
    return goal(m, cadence_s=WEEK, checklist=STEPS, **kw)


def press(m, g, step='', text='', key='press-0001'):
    return run(goaldrive.take(m, {'goal_id': g['id'], 'step': step, 'text': text, 'press': key}))


def carry(m, queued, n=-1):
    """The inbox reached the press: its goal handler (manager.handle_goal_event -> goalwork.on_event)."""
    return run(goalwork.on_event(m, json.loads(json.dumps(queued[n][2])), raise_errors=True))


def fired_lines(m, g):
    return [(e['text'], e['value']) for e in goals.events(m.store, g['id'], 50) if e['kind'] == goaldrive.FIRE_KIND]


def runs_of(m, g):
    return [m.store.get_request(l['request_id']) for l in goals.links(m.store, g['id'])
            if l['role'] in goaldrive.WORK]


# -- the press is transport ---------------------------------------------------------------------------

def test_a_press_is_one_goal_event_in_the_inbox_and_starts_nothing(manager, inbox):
    g = flat(manager)
    out = press(manager, g)
    assert out == {'ok': True, 'press': 'press-0001', 'queued': True}
    assert len(inbox) == 1
    chat, sid, meta, body = inbox[0]
    assert chat == OWNER_THREAD and sid == f"goal:{g['id']}:fire:press-0001"
    assert meta['origin'] == 'goal' and meta['goal_id'] == g['id']
    assert meta['fire']['step'] == '' and meta['fire']['surface'] == 'console'
    assert 'you started work on it' in body
    assert runs_of(manager, g) == [] and not fired_lines(manager, g)
    manager.execute.assert_not_called()


def test_the_same_press_twice_is_one_event(manager, inbox):
    g = flat(manager)
    press(manager, g)
    press(manager, g)
    assert len(inbox) == 1


@pytest.mark.parametrize('change,body,why', [
    (None, {'goal_id': 'x'}, 'give the goal'),
    (None, {'goal_id': 9999}, 'does not exist'),
    ({'status': 'paused'}, {}, 'not being worked on'),
    (None, {'step': 's2', 'text': 'Book the winter hall'}, 'that step changed'),
    (None, {'step': 's9'}, 'that step changed'),
])
def test_a_press_naming_nothing_it_can_act_on_is_refused(manager, inbox, change, body, why):
    g = flat(manager)
    if change:
        goals._set(manager.store, g['id'], **change)
    with pytest.raises(goaldrive.PressError, match=why):
        goaldrive.press(manager, {'goal_id': g['id'], **body})
    assert inbox == []


# -- carried out once, by the heartbeat's own paths -------------------------------------------------------

def test_work_on_the_whole_goal_is_one_look_now_and_its_run_enters_the_inbox(manager, inbox):
    g = flat(manager)
    press(manager, g)
    verdict = carry(manager, inbox)
    assert verdict['run'] is True
    reqs = runs_of(manager, g)
    assert len(reqs) == 1 and reqs[0].sender == f"goal:{g['id']}" and reqs[0].status['origin'] == 'goal'
    assert [q[2]['request_id'] for q in inbox[1:]] == [reqs[0].id]      # its run: the goal's own event, behind
    manager.execute.assert_not_called()                                 # nothing ran before the inbox
    assert fired_lines(manager, g) == [('You started work: a run started', 1.0)]


def test_a_press_is_carried_out_once_even_when_the_inbox_takes_it_again(manager, inbox):
    g = flat(manager)
    press(manager, g)
    carry(manager, inbox, 0)
    again = carry(manager, inbox, 0)            # a restart cut the event off and the inbox took it again
    assert again['run'] is False and again['why'] == 'already carried out'
    assert len(runs_of(manager, g)) == 1 and len(fired_lines(manager, g)) == 1


def test_a_goal_waiting_on_his_answer_starts_nothing_and_says_so(manager, inbox):
    g = flat(manager)
    run(goalbeat.ask_once(manager, g, 'Which hall should I book for the spring social?', ['North', 'South']))
    press(manager, goals.get(manager.store, g['id']))
    carry(manager, inbox)
    assert [r for r in runs_of(manager, g) if r.state != goals.ASKED_STATE] == []
    assert fired_lines(manager, g) == [('You started work: it waits on your answer; nothing new started', 0.0)]


def test_the_hourly_limit_holds_a_press_too(manager, inbox, monkeypatch):
    monkeypatch.setenv('GOAL_RUNS_PER_HOUR', '0')
    settings.invalidate()
    g = flat(manager)
    press(manager, g, 's2', 'Book the spring hall')
    carry(manager, inbox)
    assert runs_of(manager, g) == []
    assert fired_lines(manager, g)[0] == ('You started Book the spring hall: the hourly limit on goal runs is reached; '
                                          'nothing started', 0.0)


def test_with_the_inbox_off_the_press_is_carried_out_at_once(manager):
    g = flat(manager)
    out = press(manager, g)
    assert out['queued'] is False
    assert len(runs_of(manager, g)) == 1
    assert fired_lines(manager, g)[0][1] == 1.0


# -- one step of an old flat checklist ---------------------------------------------------------------------

def test_one_step_gets_its_own_run_and_the_page_sees_it_running_then_done(manager, inbox):
    g = flat(manager)
    press(manager, g, 's2', 'Book the spring hall')
    carry(manager, inbox)
    req = runs_of(manager, g)[0]
    item = req.status['prepare']['item']
    assert item['activity'] == {'id': 's2', 'text': 'Book the spring hall', 'kind': 'step', 'hours': 1.0}
    assert 'Do one step of this goal' in req.status['prepare']['task']
    rows = goals.console_view(manager.store)['goals'][0]
    by = {a['id']: a for a in rows['project']['plan']['activities']}
    assert by['s2']['run'] == {'state': 'running', 'at': by['s2']['run']['at']} and 'run' not in by['s3']
    assert rows['drive']['running'] is True
    assert rows['drive']['press']['started'] is True
    # Pressed again while it runs: nothing more starts.
    press(manager, g, 's2', 'Book the spring hall', key='press-0002')
    carry(manager, inbox, -1)
    assert len(runs_of(manager, g)) == 1
    assert fired_lines(manager, g)[0] == ('You started Book the spring hall: it is already under way', 0.0)
    # Its run ends reporting the step done: the step is ticked, and the page reads the outcome and its line.
    body = {'done': True, 'progress': 'Booked the spring hall for May 3 (#4411).'}
    manager.store.set_state(req.id, 'done', status={**req.status, 'ok': True, 'raw': json.dumps(body)})
    run(goalbeat.after_run(manager, manager.store.get_request(req.id), {'raw': json.dumps(body)}))
    after = goals.get(manager.store, g['id'])
    assert [i['done'] for i in after['checklist']] == [True, True, False]
    view = goals.console_view(manager.store)['goals'][0]
    s2 = {a['id']: a for a in view['project']['plan']['activities']}['s2']
    assert s2['run']['state'] == 'done' and s2['run']['line'] == 'Booked the spring hall for May 3.'
    assert view['drive']['running'] is False and view['drive']['last']['state'] == 'done'
    assert view['drive']['last']['step'] == 'Book the spring hall'


def test_a_done_step_starts_nothing(manager, inbox):
    g = flat(manager)
    press(manager, g, 's1', 'List the club rooms')
    carry(manager, inbox)
    assert runs_of(manager, g) == []
    assert fired_lines(manager, g)[0] == ('You started List the club rooms: it is done; nothing started', 0.0)


def test_a_step_whose_run_failed_shows_failed_and_is_not_ticked(manager, inbox):
    g = flat(manager)
    press(manager, g, 's2', 'Book the spring hall')
    carry(manager, inbox)
    req = runs_of(manager, g)[0]
    manager.store.set_state(req.id, 'done', status={**req.status, 'ok': False, 'error': 'The usage limit is reached.'})
    run(goalbeat.after_run(manager, manager.store.get_request(req.id), {}))
    assert [i['done'] for i in goals.get(manager.store, g['id'])['checklist']] == [True, False, False]
    s2_ = {a['id']: a for a in goals.console_view(manager.store)['goals'][0]['project']['plan']['activities']}['s2']
    assert s2_['run'] == {'state': 'failed', 'at': s2_['run']['at'], 'line': 'The usage limit is reached.'}


def test_a_step_held_for_his_yes_shows_waiting_on_him(manager, inbox):
    g = flat(manager)
    press(manager, g, 's2', 'Book the spring hall')
    carry(manager, inbox)
    req = runs_of(manager, g)[0]
    manager.store.set_state(req.id, 'pending', status=req.status)
    run(goalbeat.after_run(manager, manager.store.get_request(req.id), {}))
    after = goals.get(manager.store, g['id'])
    assert after['status'] == 'waiting' and after['ask_request_id'] == req.id
    s2_ = {a['id']: a for a in goals.console_view(manager.store)['goals'][0]['project']['plan']['activities']}['s2']
    assert s2_['run']['state'] == 'yes'


# -- one step of a planned goal ------------------------------------------------------------------------------

@pytest.fixture
def ev(manager, monkeypatch):       # noqa: F811
    monkeypatch.setenv('GOAL_EVENTS', '1')
    monkeypatch.setenv('GOAL_RUNS_PER_HOUR', '50')
    settings.invalidate()
    return manager


def test_a_planned_step_that_needs_his_yes_is_a_goal_event_and_runs_now(ev, inbox):
    m = ev
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': with_done(AUDIT, 'A')})
    press(m, g, 'D', 'Turn on two-step sign-in')
    carry(m, inbox, 0)
    evs = events_of(m, g)
    assert set(evs) == {'D'} and len(evs['D']) == 1
    acts = {a['id']: a for a in goals.plan_of(m.store, goals.get(m.store, g['id']))}
    assert acts['D']['state'] == 'running' and acts['D']['request_id'] == evs['D'][0].id
    assert acts['B']['state'] == 'todo'                     # only the step he pressed
    view = goals.console_view(m.store)['goals'][0]
    rows = {a['id']: a for a in view['project']['plan']['activities']}
    assert rows['D']['run']['state'] == 'running' and 'run' not in rows['B']
    finish(m, evs['D'][0], report_={'done': True, 'progress': 'Two-step sign-in is on for every admin.'})
    rows = {a['id']: a for a in goals.console_view(m.store)['goals'][0]['project']['plan']['activities']}
    assert rows['D']['state'] == 'done' and rows['D']['run']['state'] == 'done'
    assert rows['D']['run']['line'] == 'Two-step sign-in is on for every admin.'


def test_a_planned_step_waiting_on_someone_elses_reply_starts_nothing(ev, inbox):
    m = ev
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': with_done(AUDIT, 'A', 'B')})
    press(m, g, 'C', "Wait for the vendor's report")
    carry(m, inbox, 0)
    assert events_of(m, g) == {}
    assert fired_lines(m, g)[0][0].endswith("it waits on someone else's reply; nothing started")


def test_the_goal_handler_still_takes_every_other_goal_event_as_before(ev, inbox):
    m = ev
    g = goal(m, cadence_s=WEEK)
    beat(m)
    meta = inbox[0][2]
    assert 'fire' not in meta
    run(m.handle_goal_event({'meta_json': json.dumps(meta)}))
    m.execute.assert_awaited_once()


def test_the_console_route_takes_a_press(manager, inbox):
    from inkbox_claude.console import routes
    import inspect
    src = inspect.getsource(routes.post_goals_fire)
    assert 'goaldrive.take' in src and 'execute' not in src and 'start_run' not in src


def test_a_press_still_in_the_inbox_shows_as_starting_after_a_reload(manager):
    g = flat(manager)
    meta = goaldrive.press(manager, {'goal_id': g['id'], 'step': 's2', 'text': 'Book the spring hall',
                                     'press': 'press-0003'})['meta']
    eid = manager.store.insert_inbox_event(OWNER_THREAD, 'goal', "goal:%d:fire:press-0003" % g['id'], 'goal',
                                           'Dana signs in: you started Book the spring hall', meta, kind='goal')
    drive = goals.console_view(manager.store)['goals'][0]['drive']
    assert [(q['step'], q['press']) for q in drive['queued']] == [('s2', 'press-0003')]
    manager.store.finish_inbox_event(eid, 'done')
    assert goals.console_view(manager.store)['goals'][0]['drive']['queued'] == []


# -- stop, skip, retry, and what a run made (2026-12-21: "ready = Run; running = Stop; failed = Retry; any open
# step = Skip"; a done or failed step opens to what the run produced) ----------------------------------------------

from unittest.mock import AsyncMock  # noqa: E402


def stop_with(m):
    m.stop_request = AsyncMock(return_value='Stopped.')
    return m.stop_request


def test_stop_and_skip_are_presses_too_and_skip_names_a_step(manager, inbox):
    g = flat(manager)
    out = press(manager, g, 's2', 'Book the spring hall', key='press-0100')
    assert inbox[-1][2]['fire']['action'] == 'run'
    run(goaldrive.take(manager, {'goal_id': g['id'], 'step': 's2', 'text': 'Book the spring hall', 'press': 'press-0101',
                                 'action': 'stop'}))
    assert inbox[-1][2]['fire']['action'] == 'stop' and 'you stopped Book the spring hall' in inbox[-1][3]
    with pytest.raises(goaldrive.PressError):
        goaldrive.press(manager, {'goal_id': g['id'], 'action': 'skip'})
    with pytest.raises(goaldrive.PressError):
        goaldrive.press(manager, {'goal_id': g['id'], 'step': 's2', 'action': 'delete'})
    assert out['ok']


def test_stop_ends_the_steps_open_run_through_the_owners_stop(manager, inbox):
    stopped = stop_with(manager)
    g = flat(manager)
    press(manager, g, 's2', 'Book the spring hall')
    carry(manager, inbox)
    req = runs_of(manager, g)[0]
    run(goaldrive.take(manager, {'goal_id': g['id'], 'step': 's2', 'text': 'Book the spring hall', 'press': 'press-0102',
                                 'action': 'stop'}))
    carry(manager, inbox)
    stopped.assert_awaited_once()
    assert stopped.await_args.args[0].id == req.id
    assert fired_lines(manager, g)[0] == ('You stopped Book the spring hall: stopped', 1.0)
    # Nothing running: nothing to stop, and it says so.
    manager.store.set_state(req.id, 'rejected', status=req.status)
    run(goaldrive.take(manager, {'goal_id': g['id'], 'press': 'press-0103', 'action': 'stop'}))
    carry(manager, inbox)
    assert stopped.await_count == 1
    assert fired_lines(manager, g)[0] == ('You stopped its work: nothing was running', 0.0)


def test_skip_stops_its_run_and_counts_the_step_done_on_a_flat_checklist(manager, inbox):
    stopped = stop_with(manager)
    g = flat(manager)
    press(manager, g, 's2', 'Book the spring hall')
    carry(manager, inbox)
    run(goaldrive.take(manager, {'goal_id': g['id'], 'step': 's2', 'text': 'Book the spring hall', 'press': 'press-0104',
                                 'action': 'skip'}))
    carry(manager, inbox)
    stopped.assert_awaited_once()
    assert [i['done'] for i in goals.get(manager.store, g['id'])['checklist']] == [True, True, False]
    assert fired_lines(manager, g)[0] == ('You skipped Book the spring hall: it counts as done', 1.0)


def test_skip_on_a_planned_goal_marks_the_activity_done_and_skipped_and_its_successors_get_ready(ev, inbox):
    m = ev
    stop_with(m)
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': with_done(AUDIT, 'A')})
    run(goaldrive.take(m, {'goal_id': g['id'], 'step': 'D', 'text': 'Turn on two-step sign-in', 'press': 'press-0105',
                           'action': 'skip'}))
    carry(m, inbox, -1)
    acts = {a['id']: a for a in goals.plan_of(m.store, goals.get(m.store, g['id']))}
    assert acts['D']['state'] == 'done' and acts['D'].get('skipped') is True
    assert events_of(m, g) == {}                      # nothing ran for it


def test_stop_on_a_planned_step_puts_it_back_ready(ev, inbox):
    m = ev
    stopped = stop_with(m)
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': with_done(AUDIT, 'A')})
    press(m, g, 'D', 'Turn on two-step sign-in')
    carry(m, inbox, 0)
    run(goaldrive.take(m, {'goal_id': g['id'], 'step': 'D', 'text': 'Turn on two-step sign-in', 'press': 'press-0106',
                           'action': 'stop'}))
    carry(m, inbox, -1)
    stopped.assert_awaited_once()
    acts = {a['id']: a for a in goals.plan_of(m.store, goals.get(m.store, g['id']))}
    assert acts['D']['state'] == 'todo' and 'request_id' not in acts['D']


def test_retry_is_run_on_a_failed_step(manager, inbox):
    g = flat(manager)
    press(manager, g, 's2', 'Book the spring hall')
    carry(manager, inbox)
    req = runs_of(manager, g)[0]
    manager.store.set_state(req.id, 'failed', status={**req.status, 'ok': False, 'error': 'It did not finish.'})
    press(manager, g, 's2', 'Book the spring hall', key='press-0107')
    carry(manager, inbox)
    assert len(runs_of(manager, g)) == 2 and fired_lines(manager, g)[0][1] == 1.0


def test_a_done_step_opens_to_what_its_run_made(manager, inbox):
    g = flat(manager)
    press(manager, g, 's2', 'Book the spring hall')
    carry(manager, inbox)
    req = runs_of(manager, g)[0]
    body = {'done': True, 'progress': 'Booked the hall and opened the PR for the booking page.'}
    manager.store.set_state(req.id, 'done', status={**req.status, 'ok': True, 'raw': json.dumps(body), 'work_result': {
        'kind': 'merged', 'link': 'https://github.com/example-org/club-site/pull/12', 'at': 1.0, 'approved': True}})
    s2 = {a['id']: a for a in goals.console_view(manager.store)['goals'][0]['project']['plan']['activities']}['s2']
    made = s2['run']['made']
    assert len(made) == 1 and made[0]['kind'] == 'merged' and made[0]['link'].endswith('/pull/12')
    assert '#' not in made[0]['name'] and '#' not in made[0]['title']


def test_the_card_reads_what_a_running_step_is_doing_and_the_write_it_holds(manager, inbox):
    g = flat(manager)
    press(manager, g, 's2', 'Book the spring hall')
    carry(manager, inbox)
    req = runs_of(manager, g)[0]
    manager.store.set_state(req.id, 'running', status={**req.status, 'tool_calls': ['mcp__example-calendar__list_events']})
    drive = goals.console_view(manager.store)['goals'][0]['drive']
    assert drive['running'] is True and drive['doing']['step'] == 'Book the spring hall' and drive['held'] is None
    assert '#' not in drive['doing']['now']
    manager.store.set_state(req.id, 'pending', status=req.status)
    drive = goals.console_view(manager.store)['goals'][0]['drive']
    assert drive['doing'] is None and drive['held'] == {'request_id': req.id, 'step': 'Book the spring hall'}


def test_the_panel_reads_the_run_history_and_what_the_goal_has_made(manager, inbox):
    g = flat(manager)
    press(manager, g)
    carry(manager, inbox)
    look = runs_of(manager, g)[0]
    manager.store.set_state(look.id, 'done', status={**look.status, 'ok': True,
                                                     'raw': json.dumps({'progress': 'Looked at the halls (#77).'})})
    press(manager, g, 's2', 'Book the spring hall', key='press-0201')
    carry(manager, inbox)
    step = [r for r in runs_of(manager, g) if r.id != look.id][0]
    manager.store.set_state(step.id, 'done', status={**step.status, 'ok': True, 'raw': json.dumps({'done': True, 'progress': 'Booked.'}),
                                                     'work_result': {'kind': 'draft', 'link': 'https://mail.example.org/d/1', 'at': 2.0, 'approved': False}})
    drive = goals.console_view(manager.store)['goals'][0]['drive']
    assert [(r['step'], r['state']) for r in drive['runs']] == [('Book the spring hall', 'done'), ('', 'done')]
    assert drive['runs'][1]['line'] == 'Looked at the halls.'
    assert [(m['kind'], m['link'], m['step']) for m in drive['made']] == [('draft', 'https://mail.example.org/d/1', 'Book the spring hall')]
