"""A goal as a project: activities with dependencies, the ready set, independent activities moving in
the same look, the critical path and slack, subgoals, and every goal rule kept. Every goal, person
and number here is invented."""
import asyncio
import json
import time

import pytest

from inkbox_claude.gate import goalbeat, goallook, goalplan, goals, goalwork, settings
from tests.test_goalbeat import ARGS, WRITE, beat, goal, manager, request  # noqa: F401

# "Pass the security audit", six activities. Paths: A-B-C-E-F = 2+1+48+24+1 = 76 hours (the
# critical path) and A-D-F = 2+4+1 = 7 hours. Worked by hand:
#   forward:  A 0-2, B 2-3, D 2-6, C 3-51, E 51-75, F 75-76 (F waits for the later of D and E)
#   backward: F 75-76, E 51-75, C 3-51, B 2-3, D 71-75 (latest finish = F's latest start), A 0-2
#   slack:    D = 71 - 2 = 69 hours; every other activity 0, so A, B, C, E, F are critical.
AUDIT = [
    {'id': 'A', 'text': "Read the auditor's checklist", 'kind': 'read', 'hours': 2, 'after': []},
    {'id': 'B', 'text': 'Ask the vendor for the test report', 'kind': 'action', 'hours': 1, 'after': ['A']},
    {'id': 'C', 'text': "Wait for the vendor's report", 'kind': 'reply', 'hours': 48, 'after': ['B']},
    {'id': 'D', 'text': 'Turn on two-step sign-in', 'kind': 'action', 'hours': 4, 'after': ['A']},
    {'id': 'E', 'text': 'Fix the findings', 'kind': 'build', 'hours': 24, 'after': ['C']},
    {'id': 'F', 'text': 'Book the re-test', 'kind': 'action', 'hours': 1, 'after': ['D', 'E']},
]


def audit_goal(m, **kw):
    base = dict(title='Security audit', outcome='The club app passes the security audit',
                not_yet='The club app has not passed the security audit yet',
                done_when={'kind': 'env', 'name': 'EXAMPLE_AUDIT_PASSED'})
    base.update(kw)
    return goal(m, **base)


def report(m, g, body):
    """A goal's main run ended and reported `body` (its final JSON)."""
    run = request(m, 'goal check', state='done', status={'prepare': {'item': {'goal_id': g['id']}}})
    asyncio.run(goalbeat.after_run(m, m.store.get_request(run.id), {'raw': json.dumps(body)}))
    return goals.get(m.store, g['id'])


def with_done(acts, *ids):
    return [{**a, 'done': a['id'] in ids} for a in acts]


def acts_of(m, g):
    return {a['id']: a for a in goals.plan_of(m.store, goals.get(m.store, g['id']))}


def run_for(m, rid):
    """The activity a request of the goal works on: an activity run (prepared path) or a step's event
    (GOAL_EVENTS); None for the look's planning run."""
    return goallook.activity_of(m.store.get_request(rid)) or None


def _events():
    return goalwork.enabled()


def hold(m, rid):
    """That activity's run held its one write for his yes (its own card)."""
    req = m.store.get_request(rid)
    m.store.set_state(rid, 'pending', status={**req.status, 'confirm': {
        'tool': WRITE, 'kind': 'send', 'about': ['the note'], 'args': ARGS}})
    if _events():
        # On the normal path the card goes out from the run itself; the heartbeat reads the held request
        # within the minute (beat_due), which is when the goal learns of it.
        asyncio.run(goalbeat.beat_due(m))
    else:
        asyncio.run(goalbeat.after_run(m, m.store.get_request(rid), {}))


def yes(m, rid, ok=True):
    """He said yes and the held call ran."""
    if _events():
        # His yes resumes the step's own run; it carries out the call and ends, reporting the step done.
        st = {**m.store.get_request(rid).status, 'ok': ok, 'summary': 'Sent',
              'deferred_decision': {'id': 'held-call', 'allow': True},
              'raw': json.dumps({'done': ok, 'progress': 'sent the note'})}
        m.store.set_state(rid, 'done' if ok else 'failed', status=st)
        return asyncio.run(goalwork.finished(m, m.store.get_request(rid), st))
    m.store.set_state(rid, 'done', status={**m.store.get_request(rid).status, 'ok': ok, 'summary': 'Sent'})
    return asyncio.run(goalbeat.after_yes(m, m.store.get_request(rid), {'ok': ok, 'summary': 'Sent'}, ok, 'Sent.'))


def due(m, g):
    goals._set(m.store, g['id'], next_check_at=0)


@pytest.fixture(autouse=True, params=['prepared', 'events'])
def goal_path(request, monkeypatch):
    """Every rule here holds on both paths a planned goal's steps can take: one prepared run per step
    (GOAL_EVENTS off) and ordinary tasks on the normal path (GOAL_EVENTS on, the default in production)."""
    monkeypatch.setenv('GOAL_EVENTS', '1' if request.param == 'events' else '0')
    settings.invalidate()
    return request.param


@pytest.fixture
def roomy(manager, monkeypatch):     # noqa: F811
    from inkbox_claude.gate import settings
    monkeypatch.setenv('GOAL_RUNS_PER_HOUR', '50')
    settings.invalidate()
    return manager


# -- storage and the checks on a run's plan ---------------------------------------------------

def test_a_plan_with_dependencies_is_stored_and_read_back(manager):  # noqa: F811
    g = report(manager, audit_goal(manager), {'activities': AUDIT, 'progress': 'planned'})
    assert goalplan.is_plan(g['checklist'])
    acts = {a['id']: a for a in goalplan.activities(g['checklist'])}
    assert list(acts) == ['A', 'B', 'C', 'D', 'E', 'F']
    assert acts['F']['after'] == ['D', 'E'] and acts['C']['kind'] == 'reply' and acts['E']['hours'] == 24
    assert all(a['state'] == 'todo' and a['done'] is False for a in acts.values())
    # Every older reader of a checklist still finds text and done on each item.
    assert all({'text', 'done'} <= set(i) for i in g['checklist'])
    assert goals.progress(g) == 0.0


@pytest.mark.parametrize('bad,why', [
    ([*AUDIT[:5], {**AUDIT[5], 'after': ['D', 'Z']}], 'depends on Z, which is not an activity'),
    ([{**AUDIT[0], 'after': ['F']}, *AUDIT[1:]], 'loop'),
    ([{'id': f'a{n}', 'text': f'step {n}', 'after': []} for n in range(goalplan.MAX_ACTIVITIES + 1)],
     f'more than {goalplan.MAX_ACTIVITIES} activities'),
])
def test_an_unknown_dependency_a_loop_or_an_oversized_plan_is_refused_and_the_old_plan_stands(manager, bad, why):  # noqa: F811
    g = report(manager, audit_goal(manager), {'activities': AUDIT})
    kept = g['checklist']
    after = report(manager, g, {'activities': bad})
    assert after['checklist'] == kept
    assert any(e['kind'] == 'plan' and why in e['text'] for e in goals.events(manager.store, g['id']))


def test_ready_activities_are_exactly_those_whose_dependencies_are_done():
    acts = goalplan.activities(with_done(AUDIT, 'A'))
    assert [a['id'] for a in goalplan.ready(acts)] == ['B', 'D']
    acts = goalplan.activities(with_done(AUDIT, 'A', 'B', 'C', 'E'))
    assert [a['id'] for a in goalplan.ready(acts)] == ['D']            # F still needs D
    acts = goalplan.activities(with_done(AUDIT, 'A', 'B', 'C', 'D', 'E'))
    assert [a['id'] for a in goalplan.ready(acts)] == ['F']
    assert [a['id'] for a in goalplan.ready(goalplan.activities(AUDIT))] == ['A']


# -- the critical path method -------------------------------------------------------------------

def test_the_longest_path_and_every_slack_match_the_hand_worked_example():
    s = goalplan.schedule(goalplan.activities(AUDIT), now=1000.0)
    assert s['finish_hours'] == 76
    assert s['path'] == ['A', 'B', 'C', 'E', 'F']
    rows = s['rows']
    assert {k: (r['es'], r['ef'], r['ls'], r['lf']) for k, r in rows.items()} == {
        'A': (0, 2, 0, 2), 'B': (2, 3, 2, 3), 'C': (3, 51, 3, 51), 'D': (2, 6, 71, 75),
        'E': (51, 75, 51, 75), 'F': (75, 76, 75, 76)}
    assert {k: r['slack'] for k, r in rows.items()} == {'A': 0, 'B': 0, 'C': 0, 'D': 69, 'E': 0, 'F': 0}
    assert [k for k, r in rows.items() if r['critical']] == ['A', 'B', 'C', 'E', 'F']
    # Once A and B are done only the unfinished activities count: C-E-F is 73 hours, D-F 5.
    s = goalplan.schedule(goalplan.activities(with_done(AUDIT, 'A', 'B')), now=1000.0)
    assert s['finish_hours'] == 73 and s['path'] == ['C', 'E', 'F'] and s['rows']['D']['slack'] == 68


def test_two_paths_tied_for_longest_are_both_critical():
    acts = goalplan.activities([
        {'id': 'X', 'text': 'Collect the forms', 'hours': 3, 'after': []},
        {'id': 'Y', 'text': 'Check the forms', 'hours': 5, 'after': ['X']},
        {'id': 'W', 'text': 'Order the badges', 'hours': 5, 'after': ['X']},
        {'id': 'Z', 'text': 'Hand out the badges', 'hours': 2, 'after': ['Y', 'W']}])
    s = goalplan.schedule(acts, now=0.0)
    assert s['finish_hours'] == 10 and all(r['critical'] for r in s['rows'].values())
    assert s['path'] == ['X', 'Y', 'Z']                                 # the first in plan order is named


# -- advancing ------------------------------------------------------------------------------------

def test_two_independent_ready_activities_advance_in_one_look_and_dependent_ones_do_not(roomy):
    m = roomy
    g = report(m, audit_goal(m), {'activities': AUDIT})
    out = beat(m)['goals'][0]
    assert out['result'] == 'run' and len(out['requests']) == 1         # only A is ready: the look's one run
    assert run_for(m, out['requests'][0]) is None
    g = report(m, g, {'activities': with_done(AUDIT, 'A')})
    due(m, g)
    out = beat(m)['goals'][0]
    per_activity = {run_for(m, rid): rid for rid in out['requests'] if run_for(m, rid)}
    assert set(per_activity) == {'B', 'D'}                             # both in the same look, each its own run
    acts = acts_of(m, g)
    assert acts['B']['state'] == acts['D']['state'] == 'running'
    assert acts['C']['state'] == 'todo' and acts['F']['state'] == 'todo'   # C waits for B; F for D and E
    # Each held write is its own card; the goal holds two at once, and they do not depend on each other.
    hold(m, per_activity['B'])
    hold(m, per_activity['D'])
    acts = acts_of(m, g)
    assert acts['B']['state'] == acts['D']['state'] == 'yes'
    assert goals.get(m.store, g['id'])['status'] == 'waiting'


def test_an_activity_waiting_on_his_yes_holds_up_only_what_depends_on_it(roomy):
    m = roomy
    g = report(m, audit_goal(m), {'activities': with_done(AUDIT, 'A')})
    out = beat(m)['goals'][0]
    runs = {run_for(m, rid): rid for rid in out['requests'] if run_for(m, rid)}
    hold(m, runs['B'])
    hold(m, runs['D'])
    line = yes(m, runs['B'])                                           # B is carried out; D still waits
    assert line.startswith('Sent it, but')                             # what he is told after a yes is unchanged
    g = goals.get(m.store, g['id'])
    assert g['status'] == 'waiting' and g['ask_request_id'] == runs['D']
    due(m, g)
    beat(m)
    acts = acts_of(m, g)
    assert acts['B']['state'] == 'done' and acts['D']['state'] == 'yes'
    assert acts['C']['state'] == 'waiting'                             # the reply's wait started without D
    assert acts['F']['state'] == 'todo' and 'F' not in {a['id'] for a in goalplan.ready(list(acts.values()))}
    # No second card for D while it is open.
    assert not any(run_for(m, r['request_id']) == 'D' and r['request_id'] != runs['D']
                   for r in goals.links(m.store, g['id']) if r['role'] == 'activity')


def test_at_most_the_fixed_number_of_asks_are_open_at_once(roomy):
    m = roomy
    acts = [{'id': f'p{n}', 'text': f'Send form {n}', 'kind': 'action', 'hours': 1, 'after': []} for n in range(5)]
    g = report(m, audit_goal(m), {'activities': acts})
    out = beat(m)['goals'][0]
    assert sum(1 for rid in out['requests'] if run_for(m, rid)) == goalplan.MAX_OPEN_ASKS == 3
    due(m, g)
    out = beat(m)['goals'][0]
    assert not any(run_for(m, rid) for rid in out.get('requests', []))  # still three open: no more


def test_a_late_reply_is_named_and_the_follow_up_is_the_next_activity_on_its_path(roomy):
    m = roomy
    g = report(m, audit_goal(m), {'activities': with_done(AUDIT, 'A', 'B', 'D')})
    beat(m)
    plan = goals.get(m.store, g['id'])['checklist']
    for a in plan:
        if a['id'] == 'C':
            a['started_at'] = time.time() - 50 * 3600
    goals._set(m.store, g['id'], checklist=plan)
    g = goals.get(m.store, g['id'])
    line = goals.holding(m.store, g)
    assert line.startswith("Held up by: Wait for the vendor's report → Fix the findings → Book the re-test")
    assert line.endswith('a reply, late')
    # The run adds the follow-up on that path; the reply keeps its wait.
    follow = {'id': 'C2', 'text': 'Remind the vendor', 'kind': 'action', 'hours': 1, 'after': ['B']}
    plan = [*with_done(AUDIT, 'A', 'B', 'D')[:3], follow, *with_done(AUDIT, 'A', 'B', 'D')[3:]]
    plan = [{**a, 'after': a['after'] + ['C2']} if a['id'] == 'E' else a for a in plan]
    g = report(m, g, {'activities': plan})
    acts = acts_of(m, g)
    assert acts['C']['state'] == 'waiting' and [a['id'] for a in goalplan.ready(list(acts.values()))] == ['C2']


# -- what he reads ------------------------------------------------------------------------------

def test_the_status_line_names_the_holding_path_and_what_it_waits_on(roomy):
    m = roomy
    g = report(m, audit_goal(m), {'activities': with_done(AUDIT, 'A')})
    out = beat(m)['goals'][0]
    runs = {run_for(m, rid): rid for rid in out['requests'] if run_for(m, rid)}
    hold(m, runs['B'])
    g = goals.get(m.store, g['id'])
    line = goals.next_step(g, m.store)
    assert line.startswith('Held up by: Ask the vendor for the test report → '
                           "Wait for the vendor's report → Fix the findings → Book the re-test (")
    assert line.endswith('left); your yes') and '#' not in line
    row = next(r for r in goals.console_view(m.store)['goals'] if r['id'] == g['id'])
    assert row['next_step'] == line
    assert any(e['kind'] == 'path' and e['text'].startswith('Held up by: Ask the vendor')
               for e in goals.events(m.store, g['id']))


def test_the_console_data_carries_everything_the_goal_view_draws(roomy):
    m = roomy
    pr = 'https://github.com/example-org/example-app/pull/12'
    origin = request(m, 'we need to pass the security audit', state='done')
    g = audit_goal(m, request_id=origin.id, done_when={'kind': 'all', 'checks': [
        {'kind': 'env', 'name': 'EXAMPLE_AUDIT_PASSED'}, {'kind': 'pr_merged', 'pr': pr}]})
    sheet = request(m, 'Audit tracker sheet', state='done')
    goals.link(m.store, g['id'], sheet.id, 'linked')
    g = report(m, g, {'activities': with_done(AUDIT, 'A')})
    out = beat(m)['goals'][0]
    runs = {run_for(m, rid): rid for rid in out['requests'] if run_for(m, rid)}
    hold(m, runs['B'])
    row = next(r for r in goals.console_view(m.store)['goals'] if r['id'] == g['id'])
    p = row['project']
    assert p['title'] == 'Security audit' and p['why'] == 'The club app passes the security audit'
    assert p['started_at'] == g['created_at']
    assert p['source'] == {'kind': 'robin', 'name': 'console', 'request_id': origin.id, 'channel': 'imessage'}
    assert 'security audit' not in json.dumps(p['source'])                     # never the message's words
    assert {'kind': 'request', 'name': 'Audit tracker sheet', 'request_id': sheet.id, 'url': ''} in p['draws_on']
    assert {'kind': 'pr', 'name': 'PR #12 in example-org/example-app', 'url': pr} in p['draws_on']
    acts = {a['id']: a for a in p['plan']['activities']}
    assert set(acts) == {'A', 'B', 'C', 'D', 'E', 'F'}
    for a in acts.values():
        assert {'text', 'state', 'after', 'on_path', 'slack_hours', 'waiting_on', 'kind', 'ready'} <= set(a)
    assert acts['B']['state'] == 'yes' and acts['B']['waiting_on'] == 'your yes'
    assert acts['F']['after'] == ['D', 'E'] and acts['F']['waiting_on'].startswith('after ')
    assert [k for k, a in acts.items() if a['on_path']] == ['B', 'C', 'E', 'F']
    assert acts['D']['slack_hours'] > 60 and acts['B']['slack_hours'] == 0
    assert p['plan']['path'] == ['B', 'C', 'E', 'F'] and p['plan']['holding'] == row['next_step']
    assert p['action'] == {'kind': 'approve', 'request_id': runs['B']}
    assert p['parent_id'] is None and p['subgoals'] == []


# -- what does not change ---------------------------------------------------------------------

def test_an_old_flat_checklist_behaves_exactly_as_before(manager):  # noqa: F811
    g = audit_goal(manager, checklist=['read the checklist', 'fix the findings'])
    assert not goalplan.is_plan(g['checklist'])
    chain = goalplan.activities(g['checklist'])
    assert [(a['id'], a['after']) for a in chain] == [('s1', []), ('s2', ['s1'])]
    out = beat(manager)['goals'][0]
    assert out['result'] == 'run' and 'requests' not in out                     # one run per look, as before
    item = manager.store.get_request(out['request']).status['prepare']['item']
    assert item['checklist'][0]['text'] == 'read the checklist' and 'plan' not in item and 'activity' not in item
    g = report(manager, g, {'checklist': [{'text': 'read the checklist', 'done': True}, 'fix the findings']})
    assert g['checklist'] == [{'text': 'read the checklist', 'done': True}, {'text': 'fix the findings', 'done': False}]
    assert goals.next_step(g, manager.store) == goals.next_step(g) == 'fix the findings'
    row = next(r for r in goals.console_view(manager.store)['goals'] if r['id'] == g['id'])
    assert row['next_step'] == 'fix the findings' and row['project']['plan']['planned'] is False


def test_a_flat_rewrite_never_replaces_a_plan(manager):  # noqa: F811
    g = report(manager, audit_goal(manager), {'activities': AUDIT})
    goals.set_checklist(manager.store, g['id'], [{'text': 'something else', 'done': False}])   # the nightly dream
    report(manager, g, {'checklist': [{'text': 'something else', 'done': True}]})               # an old-style report
    assert [a['id'] for a in goals.get(manager.store, g['id'])['checklist']] == ['A', 'B', 'C', 'D', 'E', 'F']


def test_only_the_fixed_check_decides_met(manager, tmp_path):  # noqa: F811
    g = report(manager, audit_goal(manager), {'activities': with_done(AUDIT, *'ABCDEF'), 'progress': 'all done'})
    assert goals.get(manager.store, g['id'])['status'] != 'met'
    assert goals.progress(goals.get(manager.store, g['id'])) == 1.0
    manager.send_to_approver.assert_not_called()
    (tmp_path / '.env').write_text('EXAMPLE_AUDIT_PASSED=1\n')
    report(manager, g, {'activities': with_done(AUDIT, *'ABCDEF')})
    assert goals.get(manager.store, g['id'])['status'] == 'met'


def test_a_run_still_cannot_change_the_outcome_or_the_check(manager):  # noqa: F811
    g = audit_goal(manager)
    after = report(manager, g, {'activities': AUDIT, 'outcome': 'Nothing', 'done_when': {'kind': 'env', 'name': 'X_Y'},
                                'status': 'met', 'target': 1})
    assert after['outcome'] == g['outcome'] and after['done_when'] == g['done_when'] and after['status'] == 'active'
    assert goalplan.is_plan(after['checklist'])


# -- subgoals -------------------------------------------------------------------------------------

PENTEST = {'id': 'S', 'text': 'Pen test passes', 'kind': 'goal', 'hours': 10, 'after': ['A'],
           'goal': {'outcome': 'The outside pen test of the club app passes',
                    'done_when': {'kind': 'env', 'name': 'EXAMPLE_PENTEST_PASSED'}}}


def test_a_parent_waits_on_its_subgoal_and_the_subgoals_check_completes_it(roomy, tmp_path):
    m = roomy
    plan = [AUDIT[0], PENTEST, {**AUDIT[5], 'after': ['S']}]
    g = report(m, audit_goal(m), {'activities': with_done(plan, 'A')})
    acts = acts_of(m, g)
    sub = goals.get(m.store, acts['S']['goal_id'])
    assert sub['parent_id'] == g['id'] and sub['set_by'] == 'subgoal' and sub['status'] == 'active'
    assert sub['outcome'] == 'The outside pen test of the club app passes'
    assert sub['done_when'] == {'kind': 'env', 'name': 'EXAMPLE_PENTEST_PASSED'}
    assert acts['S']['state'] == 'running' and acts['F']['state'] == 'todo'
    assert 'F' not in {a['id'] for a in goalplan.ready(list(acts.values()))}
    # The subgoal's own longest remaining path is its expected time in the parent's schedule.
    report(m, sub, {'activities': [{'id': 'q1', 'text': 'Book the testers', 'kind': 'read', 'hours': 5},
                                   {'id': 'q2', 'text': 'Run the test', 'kind': 'read', 'hours': 7, 'after': ['q1']}]})
    assert acts_of(m, g)['S']['hours'] == 12
    assert goalplan.schedule(list(acts_of(m, g).values()), time.time())['finish_hours'] == 13
    # A run that reports the parent's plan again does not create the subgoal twice.
    report(m, g, {'activities': with_done(plan, 'A')})
    assert len(goals.subgoals(m.store, g['id'])) == 1
    # Met only by its own check; then the parent's activity is done and what waited on it is ready.
    (tmp_path / '.env').write_text('EXAMPLE_PENTEST_PASSED=1\n')
    beat(m, only=sub['id'])
    assert goals.get(m.store, sub['id'])['status'] == 'met'
    acts = acts_of(m, g)
    assert acts['S']['state'] == 'done' and [a['id'] for a in goalplan.ready(list(acts.values()))] == ['F']
    assert goals.get(m.store, g['id'])['status'] != 'met'                    # the parent's own check decides it


def test_subgoals_stay_shallow_need_a_check_and_never_loop_through_parents(manager):  # noqa: F811
    g = report(manager, audit_goal(manager), {'activities': [AUDIT[0], PENTEST]})
    sub = goals.get(manager.store, acts_of(manager, g)['S']['goal_id'])
    assert goals.depth(manager.store, sub) == 2 and not goals.may_have_subgoals(manager.store, sub)
    deeper = {**PENTEST, 'id': 'T', 'after': [], 'goal': {**PENTEST['goal'], 'outcome': 'A deeper goal'}}
    after = report(manager, sub, {'activities': [deeper]})
    assert not goalplan.is_plan(after['checklist']) and len(goals.subgoals(manager.store, sub['id'])) == 0
    assert any('cannot have subgoals' in e['text'] for e in goals.events(manager.store, sub['id']))
    # A subgoal needs a check code can read.
    other = audit_goal(manager, title='Other')
    no_check = {**PENTEST, 'after': [], 'goal': {'outcome': 'Something', 'done_when': {'kind': 'guess'}}}
    assert not goalplan.is_plan(report(manager, other, {'activities': [no_check]})['checklist'])
    # Parents that point at each other (a bad row) never hang a look and allow no deeper subgoals.
    goals._set(manager.store, g['id'], parent_id=sub['id'])
    loop = goals.get(manager.store, g['id'])
    assert goals.parent_chain(manager.store, loop) == [sub['id']]
    assert not goals.may_have_subgoals(manager.store, loop)
    assert goalplan.check_plan([PENTEST, AUDIT[0]], valid_check=goals.valid_check,
                               may_have_subgoals=False) == (None, 'a subgoal cannot have subgoals of its own')
    many = [{**PENTEST, 'id': f'g{n}', 'after': []} for n in range(goalplan.MAX_SUBGOALS + 1)]
    assert goalplan.check_plan(many, valid_check=goals.valid_check)[1] == f'more than {goalplan.MAX_SUBGOALS} subgoals'


def test_an_old_goals_table_gains_its_parent_column(tmp_path):
    from inkbox_claude.gate.store import Store
    store = Store(str(tmp_path / 'old.db'))
    old = goals.SCHEMA.replace('  parent_id INTEGER,\n', '')
    assert 'parent_id' not in old
    store._db.executescript(old)
    store._db.commit()
    parent = goals.create(store, title='Old', outcome='An old goal stays readable')
    child = goals.create(store, title='Child', outcome='A child of it', parent_id=parent['id'], set_by='subgoal')
    assert goals.get(store, child['id'])['parent_id'] == parent['id']
    assert goals.get(store, parent['id'])['parent_id'] is None
    assert 'parent_id BIGINT' in goals.SCHEMA_PG
    store._db.close()


# -- nothing he reads is cut ----------------------------------------------------------------

def test_an_activity_longer_than_sixty_characters_is_refused_and_the_old_plan_stands(manager):  # noqa: F811
    g = report(manager, audit_goal(manager), {'activities': AUDIT})
    kept = g['checklist']
    long = 'Ask the vendor for the full penetration test report and notes'
    assert len(long) == goalplan.TEXT_MAX + 1
    after = report(manager, g, {'activities': [AUDIT[0], {**AUDIT[1], 'text': long}, *AUDIT[2:]]})
    assert after['checklist'] == kept
    assert any(e['kind'] == 'plan' and 'B is longer than 60 characters' in e['text']
               for e in goals.events(manager.store, g['id']))
    # A subgoal's outcome is refused past a goal's own limit, never cut.
    too_long = {**PENTEST, 'goal': {**PENTEST['goal'], 'outcome': 'x ' * 151}}
    assert goalplan.check_plan([AUDIT[0], too_long], valid_check=goals.valid_check)[1] == \
        'subgoal S has an outcome longer than 300 characters'


def test_long_but_allowed_names_appear_whole_in_the_line_and_the_console_data(roomy):
    m = roomy
    names = {'A': "Read the auditor's whole checklist and the notes from last year",
             'B': 'Ask the vendor for the penetration test report and its notes',
             'C': "Wait for the vendor's penetration test report and its notes",
             'E': 'Fix every finding in the report and write down what changed',
             'F': 'Book the re-test with the auditor for a day the team is free'}
    names['A'] = names['A'][:60]
    assert all(len(n) <= goalplan.TEXT_MAX for n in names.values()) and max(map(len, names.values())) >= 59
    plan = [{**a, 'text': names.get(a['id'], a['text'])} for a in AUDIT]
    g = report(m, audit_goal(m), {'activities': with_done(plan, 'A')})
    assert goalplan.is_plan(g['checklist'])
    beat(m)
    g = goals.get(m.store, g['id'])
    line = goals.next_step(g, m.store)
    assert line.startswith('Held up by: ' + ' → '.join(names[k] for k in 'BCEF') + ' (')
    row = next(r for r in goals.console_view(m.store)['goals'] if r['id'] == g['id'])
    data = json.dumps(row['project'], ensure_ascii=False)
    assert '…' not in line and '…' not in data
    assert {a['id']: a['text'] for a in row['project']['plan']['activities'] if a['id'] in names} == names
    assert row['project']['plan']['holding'] == line
    path_event = next(e for e in goals.events(m.store, g['id']) if e['kind'] == 'path')
    assert all(names[k] in path_event['text'] for k in 'BCEF') and '…' not in path_event['text']
    f = next(a for a in row['project']['plan']['activities'] if a['id'] == 'F')
    assert f['waiting_on'] == 'after Turn on two-step sign-in, ' + names['E']


# -- a no never strands a path -----------------------------------------------------------------

def declined_b(m):
    g = report(m, audit_goal(m), {'activities': with_done(AUDIT, 'A')})
    out = beat(m)['goals'][0]
    runs = {run_for(m, rid): rid for rid in out['requests'] if run_for(m, rid)}
    hold(m, runs['B'])
    hold(m, runs['D'])
    m.store.set_state(runs['B'], 'rejected')                 # his no on B's card
    goals._set(m.store, g['id'], next_check_at=time.time() + 3600)    # not due: the no alone brings the look
    return g, runs


def test_after_a_no_the_next_look_starts_the_run_that_replans_once(roomy):
    m = roomy
    g, runs = declined_b(m)
    out = beat(m)['goals'][0]
    assert out['result'] == 'run' and any(run_for(m, rid) is None for rid in out['requests'])
    acts = acts_of(m, g)
    assert acts['B']['state'] == 'declined'
    assert goalplan.waiting_on(acts['B'], list(acts.values()), time.time()) == 'you said no to it'
    assert acts['C']['state'] == 'todo' and 'C' not in {a['id'] for a in goalplan.ready(list(acts.values()))}
    # A report that keeps the no is not an error; its dependents simply stay not ready.
    g = report(m, g, {'activities': with_done(AUDIT, 'A', 'B')})
    acts = acts_of(m, g)
    assert acts['B']['state'] == 'declined' and acts['C']['state'] == 'todo'
    assert 'C' not in {a['id'] for a in goalplan.ready(list(acts.values()))}
    assert not any(e['kind'] == 'plan' and 'not taken' in e['text'] for e in goals.events(m.store, g['id']))
    # The replanning run is started once for that no, not at every look after it.
    out = beat(m)['goals'][0]
    assert not any(run_for(m, rid) is None for rid in out.get('requests', []))


def test_a_replacement_for_a_declined_activity_is_accepted_and_its_dependents_go_on(roomy):
    m = roomy
    g, runs = declined_b(m)
    beat(m)
    swap = {'id': 'B2', 'text': "Read the vendor's public test summary", 'kind': 'read', 'hours': 1, 'after': ['A']}
    plan = [AUDIT[0], swap, {**AUDIT[2], 'after': ['B2']}, *AUDIT[3:]]
    g = report(m, g, {'activities': with_done(plan, 'A')})
    acts = acts_of(m, g)
    assert 'B' not in acts and acts['C']['after'] == ['B2'] and acts['D']['state'] == 'yes'
    assert [a['id'] for a in goalplan.ready(list(acts.values()))] == ['B2']
    g = report(m, g, {'activities': with_done(plan, 'A', 'B2')})
    acts = acts_of(m, g)
    assert [a['id'] for a in goalplan.ready(list(acts.values()))] == ['C']
