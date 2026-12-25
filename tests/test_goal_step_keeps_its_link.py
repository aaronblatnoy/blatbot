"""A goal step's run stays tied to its step (status["goal_event"]) through every hold, yes, no, resume and second hold,
so its end always reaches the goal. The real execute, ask_confirmation and decide_request run here; only the model's run
is a stand-in, and like the real one its status is its own and never carries the request's. Everything is invented."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import goalplan, goals, goalwork, permhook, settings
from tests.test_sent_context import make_manager

TOOL = 'mcp__example-crm__archive_record'
PLAN = [{'id': 'A', 'text': 'Archive the old record', 'kind': 'action', 'hours': 1, 'after': []},
        {'id': 'B', 'text': 'Book the review', 'kind': 'action', 'hours': 1, 'after': ['A']}]


def held(n):
    """The run stopped on a call that waits for his yes, as the executor reports it."""
    args = {'record': f'record {n}'}
    return {'ok': False, 'held': True, 'raw': 'Putting it up for approval.', 'tool_calls': [TOOL], 'session_id': 'saved',
            'deferred': {'id': f'call-{n}', 'name': TOOL, 'input': args, 'kind': 'destructive', 'session_id': 'saved'},
            'confirm': {'tool': TOOL, 'args': args, 'about': [f'record {n}'], 'kind': 'destructive'}}


def ended(ok=True, done=True):
    out = {'ok': ok, 'summary': 'ended', 'tool_calls': [TOOL], 'outcome': 'quiet', 'quiet_reason': 'a goal step',
           'raw': json.dumps({'done': done, 'progress': 'worked on the record'})}
    return out if ok else {**out, 'error': 'the service was down'}


@pytest.fixture
def step(tmp_path, monkeypatch):
    """(manager, goal id, request id, go): one started step; go(results, answers) runs it with these run endings,
    giving these answers to its cards."""
    monkeypatch.setenv('GOAL_EVENTS', '1')
    monkeypatch.setenv('GOAL_RUNS_PER_HOUR', '50')
    m, _ = make_manager(tmp_path)
    settings.bind(m.store)
    settings.invalidate()
    g = goals.create(m.store, title='Tidy the records', outcome='The old records are archived',
                     not_yet='The old records are not archived yet')
    seen = []           # goal_event on the request each run was given
    links = []          # goal_event as stored at each hold

    async def card(*a, **kw):
        return True
    monkeypatch.setattr(m, 'send_to_approver', card)
    monkeypatch.setattr(m, 'card_outcome', card)

    def stored(rid):
        return m.store.get_request(rid)

    async def start():
        acts = goalplan.normalize(PLAN)
        monkeypatch.setattr(goalwork, 'enter', card)
        rid = await goalwork.start_event(m, goals.get(m.store, g['id']), acts[0], 0.0)
        acts[0].update(state='running', request_id=rid)
        goals._set(m.store, g['id'], checklist=acts)
        return rid
    # A plan first, so the step may start.
    goals._set(m.store, g['id'], checklist=goalplan.normalize(PLAN))
    rid = asyncio.run(start())

    def go(results, answers=()):
        queue = list(results)

        async def run(req, *a, **kw):
            seen.append((req.status or {}).get('goal_event'))
            return dict(queue.pop(0))
        monkeypatch.setattr(m.executor, 'run', run)

        async def settle(state):
            for _ in range(400):
                if stored(rid).state in state and not m._run_tasks:
                    return
                await asyncio.sleep(0.005)
            raise AssertionError(f'still {stored(rid).state}')

        async def scenario():
            await m.execute(stored(rid), notify=False)
            for answer in answers:
                await settle(('pending',))
                links.append(stored(rid).status.get('goal_event'))
                assert (await m.decide_request(rid, answer, source='console'))['ok']
                await asyncio.sleep(0)
            await settle(('pending',) if results[-1].get('held') else ('done', 'failed'))
        asyncio.run(scenario())
        assert not queue
        return SimpleNamespace(seen=seen, links=links, req=stored(rid))

    yield SimpleNamespace(m=m, gid=g['id'], rid=rid, go=go,
                          state=lambda: goalplan.normalize(goals.get(m.store, g['id'])['checklist'])[0]['state'])
    settings.bind(None)
    settings.invalidate()


@pytest.mark.parametrize('end,state', [(ended(), 'done'), (ended(ok=False, done=False), 'failed')])
def test_a_step_held_approved_and_resumed_is_set_when_its_run_ends(step, end, state):
    out = step.go([held(1), end], ['yes'])
    assert out.req.status['goal_event']['activity']['id'] == 'A'
    assert step.state() == state


def test_a_step_held_twice_keeps_its_link_both_times_and_ends_done(step):
    out = step.go([held(1), held(2), ended()], ['yes', 'yes'])
    assert [e['activity']['id'] for e in out.links] == ['A', 'A']
    assert [e['activity']['id'] for e in out.seen] == ['A', 'A', 'A']       # every resumed run is a goal's step too
    assert step.state() == 'done'


def test_the_goal_shows_a_held_step_as_waiting_on_his_yes(step):
    step.go([held(1)])
    assert goals.plan_of(step.m.store, goals.get(step.m.store, step.gid))[0]['state'] == 'yes'


def test_a_resumed_step_is_still_held_to_a_goals_rules(step):
    req = step.go([held(1), held(2)], ['yes']).req
    decision, _, kind = permhook.decide(req, 'mcp__host__request_access', {'access': ['web']},
                                        {'mcp__host__request_access'}, from_owner=False, protected=[], manager=step.m,
                                        confirm_sends=False, owner_handle=lambda *a: False)
    assert (decision, kind) == ('deny', 'goal')


def test_his_no_leaves_the_step_declined_and_it_is_not_started_again(step):
    step.go([held(1), ended(done=False)], ['no'])
    assert step.state() == 'declined'


@pytest.mark.parametrize('extra', [{'changed': True, 'reason': 'he changed it'}, {'reason': 'does not serve the task'}])
def test_a_call_changed_by_him_or_refused_by_code_is_not_his_no(step, extra):
    """The run ended not done after such an answer: the step goes back to be done, it is not declined."""
    m = step.m
    before = m.store.get_request(step.rid)
    before.status = {**before.status, 'deferred_decision': {'id': 'call-1', 'allow': False, **extra}}
    end = ended(done=False)
    m.store.set_state(step.rid, 'done', status=end)
    asyncio.run(goalwork.finished(m, before, end))
    assert step.state() == 'todo'


def test_after_his_yes_the_goal_says_where_it_stands(step):
    step.go([held(1), ended()], ['yes'])
    said = [e['text'] for e in goals.events(step.m.store, step.gid, 50)]
    assert any('after your yes' in t for t in said)
