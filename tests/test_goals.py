"""Goals: stated, implied and proposed goals, the store, and the console surface.
Every person here is fictional."""
import asyncio
import json
import re
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import goals, settings
from inkbox_claude.gate.manager import GateSessionManager, OWNER_THREAD
from inkbox_claude.gate.store import Store


@pytest.fixture
def manager(tmp_path, monkeypatch):
    store = Store(str(tmp_path / 'goals.db'))
    settings.bind(store)
    settings.invalidate()
    monkeypatch.setenv('GATE_PREPARE', '1')
    monkeypatch.setenv('GATE_GOALS', '1')
    monkeypatch.setenv('GOAL_NOTICE_BATCH_S', '0')
    m = object.__new__(GateSessionManager)
    m.store = store
    m.send_to_approver = AsyncMock()
    m.task_note = Mock()
    m._asked_by_owner = lambda req: req.sender == 'Robin'
    yield m
    settings.bind(None)
    settings.invalidate()
    store._db.close()


def request(m, text, sender='Robin', chat=OWNER_THREAD, state='running', status=None):
    task = m.store.create_task('Ask', [])
    req = m.store.create_request(chat_id=chat, sender=sender, sender_name=sender, mode='imessage', subject='',
                                 original_message=text, summary=text[:80], scopes=[], prompt=text,
                                 state=state, task_id=task['id'])
    if status is not None:
        m.store.set_state(req.id, state, status=status)
    return m.store.get_request(req.id)


def model(answer):
    async def ask(system, prompt):
        ask.calls.append((system, prompt))
        return json.dumps(answer)
    ask.calls = []
    return ask


def test_store_create_update_events_and_links(manager):
    g = goals.create(manager.store, title='Dana signs in', outcome='Dana Whitfield can sign in to the club site',
                     not_yet='Dana still cannot sign in', done_when={'kind': 'env', 'name': 'EXAMPLE_TOKEN'},
                     checklist=['merge the fix', {'text': 'deploy', 'done': False}])
    assert g['status'] == 'active' and g['kind'] == 'outcome' and len(g['checklist']) == 2
    req = request(manager, 'make sure Dana can sign in')
    goals.link(manager.store, g['id'], req.id, 'linked')
    goals.link(manager.store, g['id'], req.id, 'linked')
    assert [r['request_id'] for r in goals.links(manager.store, g['id'])] == [req.id]
    assert goals.goals_for_request(manager.store, req.id)[0]['id'] == g['id']
    goals.set_checklist(manager.store, g['id'], [{'text': 'deploy', 'done': True}])
    goals.add_note(manager.store, g['id'], 'the deploy needs its token first')
    g = goals.update(manager.store, g['id'], {'status': 'paused', 'cadence_hours': 0.01, 'due': '2030-01-02'})
    assert g['status'] == 'paused' and g['cadence_s'] == goals.MIN_CHECK_S and g['due_at']
    kinds = [e['kind'] for e in goals.events(manager.store, g['id'])]
    assert 'created' in kinds and 'linked' in kinds and 'note' in kinds
    assert goals.progress(g) == 1.0
    with pytest.raises(ValueError):
        goals.update(manager.store, g['id'], {'status': 'nonsense'})


def test_stated_goal_from_owner_message_is_active_with_one_line_and_undo(manager):
    req = request(manager, 'make sure the club newsletter goes out every Friday')
    ask = model({'goal': True, 'kind': 'standing', 'title': 'Friday newsletter', 'many_runs': True,
                 'over_time': True, 'aim': True,
                 'outcome': 'The club newsletter goes out every Friday', 'cadence_hours': 24})
    g = asyncio.run(goals.consider_stated(manager, req, model=ask))
    assert g and g['status'] == 'active' and g['set_by'] == 'stated' and g['kind'] == 'standing'
    line = manager.send_to_approver.call_args.args[0]
    assert telegram.visible(line).startswith("A new goal was added for you\n\nGoal: The club newsletter goes out every Friday.")
    assert telegram.visible(line).endswith('Undo: drop that goal') and '#' not in line
    assert manager.send_to_approver.call_args.kwargs['unprompted'] is True
    # Only the message itself was given to the model, as data.
    assert 'newsletter' in ask.calls[0][1]
    session = SimpleNamespace()
    assert asyncio.run(goals.handle_owner_text(manager, session, 'drop that goal'))
    assert goals.get(manager.store, g['id'])['status'] == 'dropped'


def test_plain_request_or_short_text_sets_no_goal(manager):
    ask = model({'goal': False})
    assert asyncio.run(goals.consider_stated(manager, request(manager, 'send Dana the deck tonight'), model=ask)) is None
    assert asyncio.run(goals.consider_stated(manager, request(manager, 'yes'), model=ask)) is None
    manager.send_to_approver.assert_not_called()


def test_non_owner_cannot_set_goals(manager):
    req = request(manager, 'make sure my invoice gets paid by Friday', sender='Riley Okafor', chat='tg:-100')
    ask = model({'goal': True, 'kind': 'outcome', 'title': 'x', 'outcome': 'The invoice is paid'})
    assert asyncio.run(goals.consider_stated(manager, req, model=ask)) is None
    assert ask.calls == [] and goals.listing(manager.store) == []
    held = request(manager, 'add me to the repo', sender='Riley Okafor', chat='tg:-100', state='pending',
                   status={'confirm': {'tool': 'mcp__host__merge_pr', 'args': {}}})
    assert asyncio.run(goals.consider_implied(manager, held, model=ask)) is None


def test_feed_and_prepared_requests_never_set_goals(manager):
    req = request(manager, 'make sure this is done', status={'feed_source': 'mail'})
    ask = model({'goal': True, 'outcome': 'x'})
    assert asyncio.run(goals.consider_stated(manager, req, model=ask)) is None


def test_implied_goal_from_unfinished_request(manager, monkeypatch):
    monkeypatch.setenv('GOAL_IMPLIED', '1')         # off by default: an unfinished request is a task
    pr = 'https://github.com/example-org/example-api/pull/7'
    req = request(manager, 'let Dana sign in to the club app', state='pending',
                  status={'code': {'repo': 'example-org/example-api', 'pr': pr, 'state': 'ready'},
                          'confirm': {'tool': 'mcp__host__merge_pr', 'about': ['adding Dana'], 'args': {'pr': pr}}})
    ask = model({'title': 'Dana signs in', 'outcome': 'Dana Whitfield can sign in to the club app',
                 'not_yet': 'Dana still cannot sign in to the club app', 'checklist': ['merge', 'deploy']})
    g = asyncio.run(goals.consider_implied(manager, req, model=ask))
    assert g['status'] == 'waiting' and g['set_by'] == 'implied' and g['ask_request_id'] == req.id
    assert g['done_when']['kind'] == 'all'
    assert {c['kind'] for c in g['done_when']['checks']} == {'request', 'pr_merged'}
    manager.send_to_approver.assert_not_called()          # nothing extra said to him
    # The same request never opens a second goal.
    assert asyncio.run(goals.consider_implied(manager, req, model=ask)) is None


def test_finished_request_implies_nothing(manager):
    req = request(manager, 'what is on my calendar', state='done', status={'ok': True})
    assert asyncio.run(goals.consider_implied(manager, req, model=model({}))) is None


def test_request_check_reads_the_real_record_not_a_claim(manager):
    req = request(manager, 'ship it', state='failed', status={'ok': False, 'error': 'the deploy failed'})
    out = asyncio.run(goals.run_check(manager, {'kind': 'request', 'request_id': req.id}))
    assert out['ok'] is False and 'deploy failed' in out['evidence']
    manager.store.set_state(req.id, 'done', status={'ok': True, 'summary': 'Merged and deployed'})
    assert asyncio.run(goals.run_check(manager, {'kind': 'request', 'request_id': req.id}))['ok'] is True


def test_env_check_reads_presence_only(manager, monkeypatch, tmp_path):
    env = tmp_path / '.env'
    env.write_text('OTHER=1\n')
    monkeypatch.setenv('INKBOX_CLAUDE_ENV_FILE', str(env))
    monkeypatch.delenv('EXAMPLE_TOKEN', raising=False)
    out = asyncio.run(goals.run_check(manager, {'kind': 'env', 'name': 'EXAMPLE_TOKEN'}))
    assert out['ok'] is False and 'secret' not in out['evidence']
    env.write_text('EXAMPLE_TOKEN=secret-value\n')
    out = asyncio.run(goals.run_check(manager, {'kind': 'env', 'name': 'EXAMPLE_TOKEN'}))
    assert out['ok'] is True and 'secret-value' not in json.dumps(out)


def test_checks_refuse_writes_and_patient_data():
    assert not goals.valid_check({'kind': 'tool', 'tool': 'mcp__example-mail__send_email', 'args': {}})
    assert not goals.valid_check({'kind': 'tool', 'tool': 'mcp__advancedmd__get_patient', 'args': {}})
    assert goals.valid_check({'kind': 'tool', 'tool': 'mcp__example-mail__search_messages', 'args': {'q': 'x'}})
    assert not goals.valid_check({'kind': 'shell', 'cmd': 'rm -rf /'})


def test_proposals_dry_run_screens_and_measures_without_sending(manager, monkeypatch):
    goals.create(manager.store, title='Old', outcome='No club email waits a day unanswered', kind='standing',
                 status='dropped')
    read = {'kind': 'tool', 'tool': 'mcp__example-mail__search_messages', 'args': {'q': 'is:unread'},
            'measure': 'count'}
    ask = model({'proposals': [
        {'title': 'Club inbox', 'outcome': 'No club email waits a day unanswered',
         'metric': {'name': 'unanswered club emails', 'unit': 'emails', 'target': 0, 'direction': 'at_most'},
         'read': read},
        {'title': 'Coursework', 'outcome': 'Every assignment is submitted a day before it is due',
         'metric': {'name': 'assignments due within a day and unsubmitted', 'target': 0, 'direction': 'at_most'},
         'read': read},
        {'title': 'Send', 'outcome': 'Reply to everyone',
         'metric': {'name': 'sent', 'target': 1}, 'read': {'kind': 'tool', 'tool': 'mcp__x__send_email', 'args': {}}},
    ]})
    async def fake_check(m, check):
        return {'ok': None, 'value': 2.0, 'evidence': '2 counted'}
    monkeypatch.setattr(goals, 'run_check', fake_check)
    out = asyncio.run(goals.think_proposals(manager, model=ask))
    assert [p['title'] for p in out['would_propose']] == ['Coursework']
    msg = out['would_propose'][0]['message']
    assert msg.startswith('I would take this on as a standing goal: Every assignment is submitted a day before it is due')
    assert '(now 2)' in msg and not re.search(r'(?m)^#\d+ yes', msg)
    reasons = {d['reason'] for d in out['screened_out']}
    assert 'already held or declined' in reasons and 'no read it can repeat' in reasons
    manager.send_to_approver.assert_not_called()
    assert len(goals.listing(manager.store)) == 1


def test_proposals_only_in_live_suggestion_slots(manager, monkeypatch):
    monkeypatch.setenv('GATE_SUGGESTIONS', '0')
    settings.invalidate()
    assert asyncio.run(goals.proposal_slot(manager, '2030-01-01T09:00'))['outcome'] == 'off'
    manager.send_to_approver.assert_not_called()


def test_proposal_quota_and_answers(manager, monkeypatch):
    monkeypatch.setenv('GATE_SUGGESTIONS', '1')
    settings.invalidate()
    assert goals.proposal_quota(manager.store) == 3
    async def fake_think(m, *, limit, model=None, measure=True):
        item = {'title': 'Club inbox', 'outcome': 'No club email waits a day unanswered',
                'metric': goals._norm_metric({'name': 'unanswered club emails', 'target': 0, 'current': 2,
                                              'direction': 'at_most'}), 'why': 'he asks daily'}
        return {'would_propose': [item][:limit], 'screened_out': []}
    monkeypatch.setattr(goals, 'think_proposals', fake_think)
    out = asyncio.run(goals.proposal_slot(manager, '2030-01-01T09:00'))
    assert out['outcome'] == 'sent' and len(out['sent']) == 1
    rid = out['sent'][0]
    assert asyncio.run(goals.proposal_slot(manager, '2030-01-01T09:00'))['outcome'] == 'skipped'
    assert goals.proposal_quota(manager.store) == 0      # one a week after the first
    assert manager.store.get_request(rid).state == goals.PROPOSED_STATE
    assert asyncio.run(goals.handle_owner_text(manager, SimpleNamespace(), f'#{rid} no'))
    g = goals.goals_for_request(manager.store, rid)[0]
    assert g['status'] == 'dropped'
    # Declined: never proposed again.
    assert goals._repeats(manager.store, 'No club email waits a day unanswered')


def test_console_view_and_settings(manager):
    g = goals.console_create(manager.store, {'title': 'Dana signs in', 'outcome': 'Dana can sign in',
                                             'done_when': {'kind': 'request', 'request_id': 1}})
    view = goals.console_view(manager.store)
    row = view['goals'][0]
    assert row['id'] == g['id'] and row['check'] == '#1 finished' and row['events']
    assert view['enabled'] is True
    out = goals.console_settings(manager.store, {'GOAL_HEARTBEAT_MIN': 45})
    assert out['GOAL_HEARTBEAT_MIN'] == 45
    with pytest.raises(ValueError):
        goals.console_settings(manager.store, {'GATE_CONFIRM_SENDS': 0})
    with pytest.raises(ValueError):
        goals.console_create(manager.store, {'outcome': 'x', 'done_when': {'kind': 'shell'}})


def test_goals_follow_the_prepare_switch(manager, monkeypatch):
    monkeypatch.setenv('GATE_PREPARE', '0')
    settings.invalidate()
    assert goals.enabled() is False
    req = request(manager, 'make sure the club newsletter goes out every Friday')
    assert asyncio.run(goals.consider_stated(manager, req, model=model({'goal': True, 'outcome': 'x'}))) is None


def test_metric_names_read_as_words():
    assert goals._norm_metric({'name': 'overdue_assignments', 'target': 0})['name'] == 'overdue assignments'
