"""A goal is a network of activities, not a straight line (the owner, 2026-12-21: "with goals, it's not just a
casual straight line. sometimes there are multiple paths/dependencies"). The critical path method from his course
(Operations Management, session 9), computed by code; a step runs only when everything it depends on, directly or
through others, is done;
ready steps on different paths run side by side; the planner gives real predecessors. Every goal is invented."""
import asyncio
import json

import pytest

from inkbox_claude.gate import goalbeat, goaldrive, goalplan, goals
import source_scan
from tests.test_goal_drive import carry, ev, inbox, press, runs_of  # noqa: F401
from tests.test_goal_projects import audit_goal, report
from tests.test_goalbeat import manager  # noqa: F401

WEEK = 7 * 86400
# The slide's example: A(3); B(12) after A; C(4) after A; D(6) after C; E(5) after B and D.
SLIDE = [{'id': 'A', 'after': [], 'hours': 3}, {'id': 'B', 'after': ['A'], 'hours': 12},
         {'id': 'C', 'after': ['A'], 'hours': 4}, {'id': 'D', 'after': ['C'], 'hours': 6},
         {'id': 'E', 'after': ['B', 'D'], 'hours': 5}]


def test_the_critical_path_method_reproduces_the_course_example():
    out = goalplan.cpm(SLIDE)
    assert out['finish'] == 20
    assert out['path'] == ['A', 'B', 'E']
    r = out['rows']
    assert (r['A']['es'], r['A']['ef'], r['A']['ls'], r['A']['lf']) == (0, 3, 0, 3)
    assert (r['B']['es'], r['B']['ef'], r['B']['ls'], r['B']['lf']) == (3, 15, 3, 15)
    assert (r['C']['es'], r['C']['ef'], r['C']['ls'], r['C']['lf']) == (3, 7, 5, 9)
    assert (r['D']['es'], r['D']['ef'], r['D']['ls'], r['D']['lf']) == (7, 13, 9, 15)
    assert (r['E']['es'], r['E']['ef'], r['E']['ls'], r['E']['lf']) == (15, 20, 15, 20)
    assert r['C']['slack'] == 2 and r['D']['slack'] == 2
    assert [i for i in r if r[i]['critical']] == ['A', 'B', 'E']


def test_shortening_a_critical_activity_can_move_the_critical_path():
    faster = [dict(n, hours=7) if n['id'] == 'B' else n for n in SLIDE]
    out = goalplan.cpm(faster)
    assert out['finish'] == 18 and out['path'] == ['A', 'C', 'D', 'E']
    assert out['rows']['B']['slack'] == 3


def test_as_activities_finish_the_passes_run_again_on_what_is_left():
    acts = [{'id': n['id'], 'text': n['id'], 'after': n['after'], 'hours': n['hours'], 'kind': 'read',
             'state': 'done' if n['id'] in ('A', 'B') else 'todo'} for n in SLIDE]
    acts = goalplan.normalize(acts)
    sched = goalplan.schedule(acts, now=0.0)
    # B is done: what is left is C(4) -> D(6) -> E(5), now the critical path, 15 hours.
    assert sched['finish_hours'] == 15 and sched['path'] == ['C', 'D', 'E']
    assert [a['id'] for a in goalplan.ready(acts)] == ['C']


def test_times_are_real_only_when_given():
    plan, why = goalplan.check_plan([{'id': 'A', 'text': 'Read the rules', 'hours': 3},
                                     {'id': 'B', 'text': 'Draft the reply', 'after': ['A']}])
    assert why == ''
    by = {a['id']: a for a in plan}
    assert by['A'].get('hours_set') is True and not by['B'].get('hours_set')
    v = goalplan.view(plan, 0.0)
    assert v['timed'] is False                          # B has no expected time: no finish is shown
    assert {r['id']: r['hours_set'] for r in v['activities']} == {'A': True, 'B': False}
    flat = goalplan.view([{'text': 'Read the rules', 'done': False}], 0.0)
    assert flat['timed'] is False and flat['activities'][0]['hours_set'] is False


def test_a_run_cannot_say_a_time_is_real():
    plan, _ = goalplan.check_plan([{'id': 'A', 'text': 'Read the rules', 'hours_set': True}])
    assert not plan[0].get('hours_set')


def test_the_planner_is_told_to_give_real_predecessors_not_a_chain():
    rules = goalbeat.RUN_RULES
    assert 'Give the goal\'s plan as "activities" rather than a checklist' in rules
    assert 'never chain activities one after another by default' in rules
    assert 'independent work runs side by side' in rules


# -- a step runs only when every step it waits on is done; ready steps on different paths run side by side -------

def network(m):
    # A done; B and C both after A (two paths); D after B and C (they merge).
    acts = [{'id': 'A', 'text': 'Read the auditor checklist', 'kind': 'read', 'hours': 2, 'done': True},
            {'id': 'B', 'text': 'Ask the vendor for the report', 'kind': 'action', 'hours': 1, 'after': ['A']},
            {'id': 'C', 'text': 'Turn on two-step sign-in', 'kind': 'action', 'hours': 4, 'after': ['A']},
            {'id': 'D', 'text': 'Book the re-test', 'kind': 'action', 'hours': 1, 'after': ['B', 'C']}]
    return report(m, audit_goal(m, cadence_s=WEEK), {'activities': acts})


def test_a_step_that_waits_on_another_is_refused_at_the_press(ev, inbox):
    g = network(ev)
    with pytest.raises(goaldrive.PressError, match='waits on another step'):
        goaldrive.press(ev, {'goal_id': g['id'], 'step': 'D', 'text': 'Book the re-test', 'press': 'press-0301'})
    # Skip is still his to press on it.
    goaldrive.press(ev, {'goal_id': g['id'], 'step': 'D', 'text': 'Book the re-test', 'press': 'press-0302', 'action': 'skip'})


def test_ready_steps_on_different_paths_run_at_the_same_time(ev, inbox):
    g = network(ev)
    press(ev, g, 'B', 'Ask the vendor for the report', key='press-0303')
    press(ev, g, 'C', 'Turn on two-step sign-in', key='press-0304')
    carry(ev, inbox, 0)
    carry(ev, inbox, 1)
    acts = {a['id']: a for a in goals.plan_of(ev.store, goals.get(ev.store, g['id']))}
    assert acts['B']['state'] == 'running' and acts['C']['state'] == 'running'
    assert acts['D']['state'] == 'todo' and not any(a['id'] == 'D' for a in goalplan.ready(list(acts.values())))


def test_finishing_the_last_predecessor_makes_the_merge_ready(ev, inbox):
    g = network(ev)
    plan = goalplan.normalize(goals.get(ev.store, g['id'])['checklist'])
    for a in plan:
        if a['id'] == 'B':
            a.update(state='done', done=True)
    goals._set(ev.store, g['id'], checklist=plan)
    assert [a['id'] for a in goalplan.ready(goals.plan_of(ev.store, goals.get(ev.store, g['id'])))] == ['C']
    for a in plan:
        if a['id'] == 'C':
            a.update(state='done', done=True)
    goals._set(ev.store, g['id'], checklist=plan)
    assert [a['id'] for a in goalplan.ready(goals.plan_of(ev.store, goals.get(ev.store, g['id'])))] == ['D']


def test_the_heartbeat_starts_every_ready_step_it_may_not_only_the_next(ev, inbox):
    g = network(ev)
    goals._set(ev.store, g['id'], next_check_at=0)
    asyncio.run(goalbeat.beat(ev))
    acts = {a['id']: a for a in goals.plan_of(ev.store, goals.get(ev.store, g['id']))}
    assert acts['B']['state'] == 'running' and acts['C']['state'] == 'running'


# -- the one gate, everywhere goal work starts --------------------------------------------------------------------

@pytest.mark.slow
def test_every_place_that_starts_goal_work_passes_the_one_gate():
    """A deterministic walk of the source: work on a goal's activity is created in exactly two places (a goal event,
    goalwork.start_event; an activity's prepared run, goalbeat.start_run with activity), each calls goals.may_start
    before it creates anything, and no other code builds a goal event or an activity run."""
    import ast
    import inspect
    import pathlib
    from inkbox_claude.gate import goalwork
    root = pathlib.Path(goalwork.__file__).resolve().parents[1]
    makers = []
    for path in root.rglob('*.py'):
        text, tree = source_scan.parsed(path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                src = source_scan.segment(text, node)
                if '"goal_event": {' in src or 'item["activity"] = ' in src:
                    makers.append(f'{path.name}::{node.name}')
    assert sorted(makers) == ['goalbeat.py::start_run', 'goalwork.py::start_event'], makers
    for fn in (goalwork.start_event, goalbeat.start_run):
        src = inspect.getsource(fn)
        gate = src.index('goals.may_start(')
        assert gate < src.index('create_') , fn.__name__


def test_the_gate_refuses_a_paused_goal_and_a_failed_predecessor_holds_its_successors():
    acts = goalplan.normalize([{'id': 'A', 'text': 'a', 'state': 'failed'}, {'id': 'B', 'text': 'b', 'after': ['A']},
                               {'id': 'C', 'text': 'c', 'state': 'done', 'skipped': True}, {'id': 'D', 'text': 'd', 'after': ['C']}])
    assert goalplan.may_start('active', acts, 'B') == (False, 'it waits on another step')   # failed blocks
    assert goalplan.may_start('active', acts, 'D') == (True, '')                              # skipped counts as done
    assert goalplan.may_start('paused', acts, 'D') == (False, 'the goal is not being worked on')
    assert goalplan.may_start('active', acts, 'A') == (True, '')                              # a retry of A


def test_a_flat_list_ticked_out_of_order_waits_on_every_earlier_open_step():
    # An old flat goal reads as a chain. He ticked the third and fourth items while the first still waits on his answer:
    # the fifth's one predecessor is done, but an ancestor is open, so it is not ready and the gate refuses it.
    items = [{'text': 'Ask the landlord about the lease', 'done': False}, {'text': 'Measure the back room', 'done': False},
             {'text': 'Price the shelving', 'done': True}, {'text': 'Pick a paint colour', 'done': True},
             {'text': 'Book the painters', 'done': False}]
    acts = goalplan.activities(items)
    acts[0]['state'] = 'waiting'
    assert goalplan.ancestors(acts, 's5') == ['s4', 's3', 's2', 's1']
    assert goalplan.may_start('active', acts, 's5') == (False, 'it waits on another step')
    assert goalplan.may_start('active', acts, 's2') == (False, 'it waits on another step')
    assert goalplan.ready(acts) == []
    assert goalplan.waiting_on(acts[4], acts, 0) == 'after Measure the back room'
    acts[0]['state'] = 'done'
    assert [a['id'] for a in goalplan.ready(acts)] == ['s2']
    assert goalplan.may_start('active', acts, 's5') == (False, 'it waits on another step')
    acts[1]['state'] = 'done'
    assert [a['id'] for a in goalplan.ready(acts)] == ['s5']
    assert goalplan.may_start('active', acts, 's5') == (True, '')


def test_on_a_consistent_network_every_ancestor_is_the_same_rule_as_the_immediate_ones():
    acts = goalplan.normalize([dict(n, text=n['id']) for n in SLIDE])
    for a in acts:
        a['state'] = 'done' if a['id'] in ('A', 'C') else 'todo'
    assert [a['id'] for a in goalplan.ready(acts)] == ['B', 'D']
    assert goalplan.may_start('active', acts, 'E') == (False, 'it waits on another step')
    assert sorted(goalplan.ancestors(acts, 'E')) == ['A', 'B', 'C', 'D']


def test_the_course_example_runs_in_its_order_through_the_gate(ev, inbox):
    m = ev
    acts = [{'id': n['id'], 'text': f"Activity {n['id']}", 'kind': 'action', 'hours': n['hours'], 'after': n['after']} for n in SLIDE]
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': acts})
    view = goalplan.view(goals.get(m.store, g['id'])['checklist'], 0.0)
    assert view['timed'] is True and view['finish_hours'] == 20 and view['path'] == ['A', 'B', 'E']
    assert {r['id']: r['slack_hours'] for r in view['activities']}['C'] == 2

    def state():
        return {a['id']: a['state'] for a in goals.plan_of(m.store, goals.get(m.store, g['id']))}

    def finish(aid):
        plan = goalplan.normalize(goals.get(m.store, g['id'])['checklist'])
        for a in plan:
            if a['id'] == aid:
                a.update(state='done', done=True)
        goals._set(m.store, g['id'], checklist=plan)

    def refused(aid):
        with pytest.raises(goaldrive.PressError, match='waits on another step'):
            goaldrive.press(m, {'goal_id': g['id'], 'step': aid, 'text': f'Activity {aid}', 'press': f'press-e-{aid}'})

    refused('E'); refused('B'); refused('C')
    assert [a['id'] for a in goalplan.ready(goals.plan_of(m.store, goals.get(m.store, g['id'])))] == ['A']
    finish('A')
    assert [a['id'] for a in goalplan.ready(goals.plan_of(m.store, goals.get(m.store, g['id'])))] == ['B', 'C']
    goals._set(m.store, g['id'], next_check_at=0)
    asyncio.run(goalbeat.beat(m))
    assert state()['B'] == 'running' and state()['C'] == 'running'              # B and C together
    refused('E')
    finish('C')
    assert 'D' in [a['id'] for a in goalplan.ready(goals.plan_of(m.store, goals.get(m.store, g['id'])))]
    finish('D')
    refused('E')                                                                    # B is still open
    finish('B')
    assert [a['id'] for a in goalplan.ready(goals.plan_of(m.store, goals.get(m.store, g['id'])))] == ['E']


def test_a_dependency_edit_that_makes_a_loop_is_refused_and_his_early_tick_is_his(manager):
    m = manager
    acts = [{'id': n['id'], 'text': f"Activity {n['id']}", 'kind': 'read', 'hours': n['hours'], 'after': n['after']} for n in SLIDE]
    g = report(m, audit_goal(m, cadence_s=WEEK), {'activities': acts})
    plan = goalplan.normalize(goals.get(m.store, g['id'])['checklist'])
    looped = [dict(a, after=['E']) if a['id'] == 'A' else a for a in plan]
    with pytest.raises(ValueError, match='loop'):
        goals.update(m.store, g['id'], {'checklist': looped})
    with pytest.raises(ValueError, match='not there'):
        goals.update(m.store, g['id'], {'checklist': [dict(a, after=['Z']) if a['id'] == 'B' else a for a in plan]})
    ticked = [dict(a, state='done', done=True) if a['id'] == 'E' else a for a in plan]
    goals.update(m.store, g['id'], {'checklist': ticked})
    assert any(e['kind'] == 'status' and 'marked Activity E done before what it waits on' in e['text']
               for e in goals.events(m.store, g['id'], 20))


# -- he shapes it on the card (5c): add a step with its predecessors, make one wait on another, remove a dependency,
# change a duration; a loop is refused ------------------------------------------------------------------------------

def test_he_shapes_a_flat_goal_into_a_network_and_times_become_real_only_where_he_gives_them(manager):
    m = manager
    g = goals.create(m.store, title='Spring social booked', outcome='The spring social has a hall booked',
                     checklist=[{'text': 'List the club rooms', 'done': True}, {'text': 'Book the spring hall', 'done': False},
                                {'text': 'Send Dana the booking', 'done': False}])
    plan = [{'id': a['id'], 'text': a['text'], 'done': a['done'], 'after': a['after'], 'kind': 'read', 'hours': a['hours']}
            for a in goals.plan_of(m.store, g)]
    # a new step, on its own path after the first, with a duration; the third no longer waits on the second
    plan.append({'id': 'n1', 'text': 'Order the flowers', 'after': ['s1'], 'kind': 'read', 'hours': 2, 'done': False})
    plan[2]['after'] = ['s1']
    plan[1]['hours'] = 3
    out = goals.update(m.store, g['id'], {'checklist': plan})
    acts = {a['id']: a for a in goals.plan_of(m.store, out)}
    assert goalplan.is_plan(out['checklist'])
    assert acts['n1']['after'] == ['s1'] and acts['s3']['after'] == ['s1']
    assert acts['n1'].get('hours_set') and acts['s2'].get('hours_set') and not acts['s3'].get('hours_set')
    assert sorted(a['id'] for a in goalplan.ready(list(acts.values()))) == ['n1', 's2', 's3']   # three paths at once
    # a dependency that makes a loop is refused, and nothing changes
    looped = [dict(a, after=['s3']) if a['id'] == 's1' else dict(a) for a in goals.get(m.store, g['id'])['checklist']]
    with pytest.raises(ValueError, match='loop'):
        goals.update(m.store, g['id'], {'checklist': looped})
    assert {a['id']: a['after'] for a in goals.plan_of(m.store, goals.get(m.store, g['id']))}['s1'] == []
