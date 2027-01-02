"""A goal's work enters through the event inbox as the goal's own, never as the owner's (gate/goalwork.py).

2026-12-14, the owner looking at the console's architecture diagram: "wouldn't 'goals' send things to event
inbox?" A goal's look and its steps used to create their requests as if he had asked and run them straight
away. Now each is created as the goal's (sender goal:<id>, origin "goal"), enters the event inbox as an
event of kind "goal", and the Decide step for goal work checks it there before it runs; every rule for
proactive and background work applies to it. Every goal, person and number here is invented."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from inkbox_claude.console import api
from inkbox_claude.gate import callclass, decidegraph, goalbeat, goals, goalwork, permhook, scopes, settings
from inkbox_claude.gate.inbox import Inbox
from inkbox_claude.gate.manager import GateSessionManager, OWNER_THREAD
from inkbox_claude.gate.store import Store
from tests.test_goal_events import WEEK, acts_of, events_of, started  # noqa: F401
from tests.test_goal_projects import AUDIT, audit_goal, report, with_done  # noqa: F401
from tests.test_goalbeat import beat, goal, manager  # noqa: F401
from tests.quiet import until_quiet


@pytest.fixture
def ev(manager, monkeypatch):      # noqa: F811
    monkeypatch.setenv('GOAL_EVENTS', '1')
    monkeypatch.setenv('GOAL_RUNS_PER_HOUR', '50')
    settings.invalidate()
    return manager


@pytest.fixture
def inbox(ev, monkeypatch):
    """The manager's goal events go to a list instead of a live inbox."""
    queued = []
    monkeypatch.setattr(GateSessionManager, 'queue_goal_event',
                        lambda self, chat, sid, meta, body='': queued.append((chat, sid, meta, body)) or True)
    return queued


def run(coro):
    async def go():
        out = await coro
        await asyncio.sleep(0)          # a run the Decide step started in the background gets its turn
        return out
    return asyncio.run(go())


# -- created as the goal's, never as the owner's --------------------------------------------------------

def test_a_goal_step_is_the_goals_own_event_in_the_inbox(ev, inbox):
    m = ev
    g, _ = started(m, None)
    evs = events_of(m, g)
    reqs = [r for v in evs.values() for r in v]
    assert reqs and all(r.sender == f"goal:{g['id']}" and r.sender_name == f"Goal: {g['title']}" for r in reqs)
    assert all(r.status['origin'] == 'goal' and goalwork.from_goal(r) for r in reqs)
    steps = [q for q in inbox if q[2]['request_id'] in {r.id for r in reqs}]
    assert len(steps) == len(reqs)
    assert all(q[0] == OWNER_THREAD and q[2]['origin'] == 'goal' and q[2]['goal_id'] == g['id'] for q in steps)
    assert any('Ask the vendor for the test report' in q[3] for q in steps)       # what it is, on the inbox row
    m.execute.assert_not_awaited()                                               # nothing ran before the inbox


def test_a_goals_look_is_its_own_event_in_the_inbox_too(ev, inbox):
    m = ev
    g = goal(m, cadence_s=WEEK)
    out = beat(m)['goals'][0]
    rid = out['request']
    req = m.store.get_request(rid)
    assert req.sender == f"goal:{g['id']}" and req.status['origin'] == 'goal'
    assert req.status['feed_source'] == 'goal' and 'prepare' in req.status          # still the prepared path
    assert [q[2]['request_id'] for q in inbox] == [rid]
    m.execute.assert_not_awaited()


def test_the_inbox_reaching_it_decides_it_and_then_runs_it(ev, inbox):
    m = ev
    g = goal(m, cadence_s=WEEK)
    beat(m)
    meta = inbox[0][2]
    run(m.handle_goal_event({'meta_json': json.dumps(meta)}))
    m.execute.assert_awaited_once()
    assert m.execute.await_args.args[0].id == meta['request_id']
    assert m.execute.await_args.kwargs.get('notify') is False
    # A replay of the same event (after a restart) never runs it twice.
    m.store.set_state(meta['request_id'], 'running', status=m.store.get_request(meta['request_id']).status)
    run(m.handle_goal_event({'meta_json': json.dumps(meta)}))
    m.execute.assert_awaited_once()


def test_with_the_inbox_off_it_is_decided_and_run_at_once(ev):
    m = ev
    g, _ = started(m, None)
    assert m.execute.await_count == len([r for v in events_of(m, g).values() for r in v]) == 2
    assert all(c.args[0].sender == f"goal:{g['id']}" for c in m.execute.await_args_list)


# -- the Decide step for goal work -------------------------------------------------------------------

def test_a_goal_no_longer_open_is_never_run(ev, inbox):
    m = ev
    g, _ = started(m, None)
    meta = next(q[2] for q in inbox if q[2]['request_id'] == events_of(m, g)['B'][0].id)
    goals._set(m.store, g['id'], status='dropped')
    verdict = run(goalwork.on_event(m, meta))
    assert verdict['run'] is False and verdict['why'] == 'the goal is no longer open'
    m.execute.assert_not_awaited()
    req = m.store.get_request(meta['request_id'])
    assert req.state == 'cancelled' and 'no longer open' in req.status['error']
    assert acts_of(m, g)['B']['state'] == 'declined'                 # back to its goal like any ended step


def test_work_that_is_not_the_goals_own_is_never_run(ev, inbox):
    m = ev
    g, _ = started(m, None)
    meta = dict(inbox[0][2], goal_id=g['id'] + 99)
    assert run(goalwork.on_event(m, meta))['run'] is False
    m.execute.assert_not_awaited()


def test_it_never_holds_a_tool_beyond_the_goals_own(ev, inbox):
    m = ev
    g, _ = started(m, None)
    rid = inbox[0][2]['request_id']
    m.store.set_scopes(rid, list(m.store.get_request(rid).scopes) + ['blatbot_admin'])
    verdict = goalwork.decide_event(m, inbox[0][2])
    assert verdict['run'] is True
    assert 'blatbot_admin' not in m.store.get_request(rid).scopes
    assert set(m.store.get_request(rid).scopes) <= set(goalbeat.scopes())


def test_a_step_cut_off_by_a_restart_goes_back_quietly(ev, inbox):
    m = ev
    g, _ = started(m, None)
    b = events_of(m, g)['B'][0]
    m.store.set_state(b.id, 'running', status=b.status)
    run(goalwork.interrupted(m, m.store.get_request(b.id)))
    assert m.store.get_request(b.id).state == 'failed'
    a = acts_of(m, g)['B']
    assert a['state'] == 'todo' and 'request_id' not in a
    m.send_to_approver.assert_not_awaited()                          # never told to him as a failure


# -- every rule for proactive and background work applies ---------------------------------------------

def _goal_req(status, sender='goal:3'):
    return SimpleNamespace(id=9, status=status, schedule_id=None, chat_id=OWNER_THREAD, scopes=[], mode='imessage',
                           sender=sender, prompt='', original_message='', summary='')


class _Store:
    def thread_route(self, _chat):
        return {'meta': {}}


class _Manager:
    store = _Store()

    def _asked_by_owner(self, _req):
        return True        # the owner's thread: today it reads as his own


@pytest.mark.parametrize('status', [
    {'origin': 'goal', 'goal_event': {'goal_id': 3}},
    {'goal_event': {'goal_id': 3}},                         # queued before the origin mark existed
    {'origin': 'goal'},
])
def test_a_goals_work_is_never_his_own_task_even_in_his_thread(status):
    r = _goal_req(status)
    assert permhook.owner_task(r, _Manager(), True) is False
    assert permhook.proactive(r) and permhook.marks_apply(r, _Manager(), True)


def test_his_own_request_in_his_thread_is_still_his(monkeypatch):
    r = _goal_req({}, sender='telegram:1')
    assert permhook.owner_task(r, _Manager(), True) is True and not permhook.proactive(r)


def test_a_tool_marked_destructive_is_held_in_a_goals_step(monkeypatch):
    tool = 'mcp__example-notes__archive_page'
    monkeypatch.setattr(scopes, 'TOOL_HINTS', {tool: {'destructiveHint': True}})
    r = _goal_req({'origin': 'goal'})
    # The table says it is a write; its server's mark holds a write in a goal's step (background work).
    verdict = permhook.classify(tool, {'page': 'x'})
    assert verdict.cls == callclass.STEP
    assert permhook.marked_destructive(tool) and permhook.marks_apply(r, _Manager(), True)


def test_his_question_and_proposal_come_from_the_goal(ev):
    m = ev
    g = goal(m, cadence_s=WEEK)
    rid = asyncio.run(goalbeat.ask_once(m, g, 'Which vendor should we use?', ['Acme', 'Globex']))
    req = m.store.get_request(rid)
    assert req.sender == f"goal:{g['id']}" and req.status['origin'] == 'goal' and req.state == goals.ASKED_STATE


# -- the inbox itself --------------------------------------------------------------------------------

def test_the_inbox_hands_a_goal_event_to_the_goal_handler(tmp_path):
    store = Store(str(tmp_path / 'inbox.db'))
    seen = []

    async def goal_handler(event):
        seen.append(json.loads(event['meta_json']))

    async def timer_handler(event):
        raise AssertionError('a goal event is not a timer')

    async def go():
        box = Inbox(store, session_factory=lambda *a: None, timer_handler=timer_handler, goal_handler=goal_handler)
        assert box.submit(OWNER_THREAD, 'goal', 'goal:1:7', 'goal', 'Club app: look at where it stands',
                          {'origin': 'goal', 'goal_id': 1, 'request_id': 7}, kind='goal') == 'queued'
        for _ in range(50):
            if seen:
                break
            await asyncio.sleep(0.02)
        await box.close()
    asyncio.run(go())
    facts = seen[0].pop('facts')
    assert seen == [{'origin': 'goal', 'goal_id': 1, 'request_id': 7}]
    assert facts['kind'] == 'goal' and facts['origin']['kind'] == 'goal'
    assert store.inbox_kind_counts().get('goal') == 1
    store._db.close()


def test_a_waiting_goal_event_keeps_its_request_from_restart_recovery(tmp_path):
    store = Store(str(tmp_path / 'inbox.db'))
    store.insert_inbox_event(OWNER_THREAD, 'goal', 'goal:1:7', 'goal', '', {'origin': 'goal', 'request_id': 7},
                             kind='goal')
    assert 7 in store.active_timer_request_ids()
    store._db.close()


def test_the_manager_queues_goal_work_as_its_own_kind(monkeypatch):
    calls = []
    box = SimpleNamespace(submit=lambda *a, **kw: calls.append((a, kw)))
    m = object.__new__(GateSessionManager)
    m.gateway = SimpleNamespace(_ensure_inbox=lambda: box)
    monkeypatch.setenv('GATE_INBOX', '1')
    settings.invalidate()
    try:
        assert m.queue_goal_event(OWNER_THREAD, 'goal:1:7', {'request_id': 7}, 'Club app: a step') is True
    finally:
        settings.invalidate()
    (args, kw), = calls
    assert args[1] == 'goal' and args[3] == 'goal' and kw == {'kind': 'goal'}


# -- what the console shows --------------------------------------------------------------------------

def test_the_console_names_goal_events(tmp_path):
    store = Store(str(tmp_path / 'console.db'))
    store.insert_inbox_event(OWNER_THREAD, 'goal', 'goal:1:7', 'goal', 'Club app: a step',
                             {'origin': 'goal', 'request_id': 7}, kind='goal', lane='owner')
    events = [e for lane in api.inbox_view(store)['lanes'] for e in lane['events']]
    assert events and events[0]['kind_label'] == 'Goal'
    decide = {p['key']: p for p in api.architecture(None, store)['parts'] if p['group'] == 'decide'}
    assert decide['goal_events']['by'] == 'code' and decide['goal_events']['does'] == \
        decidegraph.STEPS['goal_events']['does']
    store._db.close()



# -- a restart: every kind of event has its handler, and no step is left behind -------------------------

def test_the_gateway_builds_its_inbox_in_one_place_with_every_handler():
    """Built apart at start-up without the goals' handler, every goal event waiting at a restart failed."""
    import ast
    import inspect
    from pathlib import Path
    from inkbox_claude import gateway
    tree = ast.parse(Path(gateway.__file__).read_text())
    built = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, 'id', '') == 'Inbox']
    assert len(built) == 1
    handlers = {p for p in inspect.signature(Inbox.__init__).parameters if p.endswith('_handler')}
    names = list(inspect.signature(Inbox.__init__).parameters)[1:]
    given = set(names[:len(built[0].args)]) | {k.arg for k in built[0].keywords}
    assert handlers and handlers <= given


def test_a_step_whose_event_ended_without_starting_it_starts_at_start_up(ev, inbox):
    m = ev
    g, _ = started(m, None)
    lost, queued = (r for r in [v[0] for v in events_of(m, g).values()][:2])
    assert lost.state == queued.state == 'approved'
    m.store.insert_inbox_event(chat_id=OWNER_THREAD, source='goal', source_event_id='still-waiting', mode='goal', body='',
                               meta={'request_id': queued.id, 'goal_id': g['id']}, kind='goal')
    ran = []

    async def execute(req, notify=True, **kw):
        ran.append(req.id)

    async def restart():
        await GateSessionManager.recover_interrupted(m)
        await until_quiet(0.3)          # the watch over the one still waiting goes on
    m.execute = execute
    run(restart())
    assert ran == [lost.id]                                           # itself, never failed for the restart
    assert m.store.get_request(queued.id).state == 'approved'         # its own event is still in the inbox
