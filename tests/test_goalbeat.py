"""The goal heartbeat: picks due goals, holds one write, stays quiet, never double-asks, and a
goal is met only when its check reads true. Every person here is fictional."""
import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import codework, goalbeat, goals, outcomes, permhook, prepare, settings
from inkbox_claude.gate.executor import Executor
from inkbox_claude.gate.manager import GateSessionManager, OWNER_THREAD
from inkbox_claude.gate.store import Store

WRITE = 'mcp__example-mail__send_email'
ARGS = {'to': 'dana@example.org', 'subject': 'Sign-in', 'body': 'You can sign in now.\n\nBest,\nRobin'}
PR = 'https://github.com/example-org/example-api/pull/7'


@pytest.fixture
def manager(tmp_path, monkeypatch):
    store = Store(str(tmp_path / 'beat.db'))
    settings.bind(store)
    settings.invalidate()
    for k, v in (('GATE_PREPARE', '1'), ('GATE_GOALS', '1'), ('PREPARE_PER_HOUR', '6'),
                 ('GOAL_RUNS_PER_HOUR', '4'), ('PREPARE_EXPIRE_HOURS', '24'), ('GOAL_NOTICE_BATCH_S', '0')):
        monkeypatch.setenv(k, v)
    monkeypatch.setenv('INKBOX_CLAUDE_ENV_FILE', str(tmp_path / '.env'))
    monkeypatch.delenv('VERCEL_TOKEN', raising=False)
    m = object.__new__(GateSessionManager)
    m.store = store
    m.send_to_approver = AsyncMock()
    m.send = AsyncMock(return_value='sent')
    m.task_note = Mock()
    m._cancel_auto_followups = Mock()
    m._arm_reminder = Mock()
    m._run_sessions = {}
    m.get = lambda *a: SimpleNamespace(typing_stop=lambda: None)
    m.vault_attachment_for = lambda *a, **kw: ''
    m._phrase_confirmation = AsyncMock(return_value='Before I do this, I need your yes: send the note.')
    m._pick_model = AsyncMock(return_value='normal-model')
    m._outbox_enabled = lambda: False
    m._asked_by_owner = lambda req: req.sender == 'Robin'
    m.executor = Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    m.execute = AsyncMock(return_value='')
    yield m
    settings.bind(None)
    settings.invalidate()
    store._db.close()


def request(m, text, state='pending', status=None):
    task = m.store.create_task('Ask', [])
    req = m.store.create_request(chat_id=OWNER_THREAD, sender='Robin', sender_name='Robin', mode='imessage',
                                 subject='', original_message=text, summary=text[:80], scopes=[], prompt=text,
                                 state=state, task_id=task['id'])
    m.store.set_state(req.id, state, status=status or {})
    return m.store.get_request(req.id)


def goal(m, **kw):
    base = dict(title='Dana signs in', outcome='Dana Whitfield can sign in to the club app',
                not_yet='Dana still cannot sign in to the club app')
    base.update(kw)
    return goals.create(m.store, **base)


def beat(m, **kw):
    async def go():
        out = await goalbeat.beat(m, **kw)
        await asyncio.sleep(0)
        return out
    return asyncio.run(go())


def held_merge(m, deploy='npx vercel@latest deploy --prod --yes --scope team_example'):
    return request(m, 'let Dana sign in', status={
        'code': {'repo': 'example-org/example-api', 'pr': PR, 'state': 'ready'},
        'confirm': {'tool': codework.MERGE_TOOL, 'kind': 'merge', 'about': ['adding Dana'],
                    'args': {'repo': 'example-org/example-api', 'pr': PR, 'summary': 'adding Dana', 'deploy': deploy}}})


def test_held_merge_waits_notes_the_next_blocker_and_asks_nothing(manager):
    req = held_merge(manager)
    g = goal(manager, done_when={'kind': 'request', 'request_id': req.id})
    goals.link(manager.store, g['id'], req.id, 'linked')
    out = beat(manager)
    row = out['goals'][0]
    assert row['result'] == 'waiting' and row['request'] == req.id
    assert row['next_blocker'] == 'the deploy needs a Vercel token on night-owl'
    g = goals.get(manager.store, g['id'])
    assert g['status'] == 'waiting' and g['ask_request_id'] == req.id
    assert g['next_check_at'] > time.time() + 60
    assert any('Vercel token' in i['text'] for i in g['checklist'])
    manager.send_to_approver.assert_not_called()
    manager.execute.assert_not_called()
    # Second beat: nothing changed, nothing new recorded, still no text and no run.
    n = len(goals.events(manager.store, g['id']))
    beat(manager)
    assert len(goals.events(manager.store, g['id'])) == n
    manager.send_to_approver.assert_not_called()
    manager.execute.assert_not_called()


def test_due_goal_runs_through_prepared_path_and_its_write_is_held(manager):
    g = goal(manager, done_when={'kind': 'env', 'name': 'EXAMPLE_FLAG'})
    out = beat(manager)
    assert out['goals'][0]['result'] == 'run'
    rid = out['goals'][0]['request']
    req = manager.store.get_request(rid)
    assert req.status['feed_source'] == 'goal' and req.status['prepare']['item']['goal_id'] == g['id']
    assert 'blatbot_admin' not in req.scopes
    manager.execute.assert_called_once()
    # Inside the run: no message to anyone, no question, no patient data; one write is held.
    manager.store.set_state(rid, 'running')
    deny = lambda name, args: permhook.decide(req, name, args, {name}, from_owner=True, protected=[], manager=manager,
                                              confirm_sends=True, owner_handle=lambda *a: False)
    assert deny(outcomes.SEND_TOOL, {'to': 'owner', 'text': 'hi'})[0] == 'deny'
    assert deny(outcomes.ASK_TOOL, {'question': 'x', 'kind': 'input'})[0] == 'deny'
    assert deny('mcp__host__admin_set', {})[0] == 'deny'
    assert deny('mcp__example-mail__get_thread', {'patient': 'x'})[0] == 'deny'
    decision, reason, _ = deny(WRITE, ARGS)
    assert decision == 'deny' and 'Held' in reason
    asyncio.run(prepare.finish(manager, req, {'ok': True}))
    req = manager.store.get_request(rid)
    assert req.state == 'pending'
    text = manager.send_to_approver.call_args.args[0]
    from inkbox_claude import telegram
    shown = telegram.visible(text)
    assert shown.startswith('Approval needed: Email dana@example.org about Sign-in\n\n↩ Goal · Dana signs in\n')
    assert ARGS['body'] in text
    g = goals.get(manager.store, g['id'])
    assert g['status'] == 'waiting' and g['ask_request_id'] == rid
    # While that ask is open the next beat starts no run and sends nothing new.
    manager.send_to_approver.reset_mock()
    manager.execute.reset_mock()
    out = beat(manager)
    assert out['goals'][0]['result'] == 'waiting'
    manager.execute.assert_not_called()
    manager.send_to_approver.assert_not_called()


def test_quiet_when_nothing_changed_and_not_due(manager):
    g = goal(manager, done_when={'kind': 'env', 'name': 'EXAMPLE_FLAG'})
    beat(manager)
    manager.execute.reset_mock()
    goals._set(manager.store, g['id'], next_check_at=time.time() + 3600)
    out = beat(manager)
    assert out['goals'][0]['result'] == 'skipped'
    manager.execute.assert_not_called()
    manager.send_to_approver.assert_not_called()


def test_met_only_when_the_check_reads_true(manager):
    req = request(manager, 'ship it', state='failed', status={'ok': False, 'error': 'not yet'})
    g = goal(manager, done_when={'kind': 'request', 'request_id': req.id})
    run = request(manager, 'goal check', state='done')
    manager.store.set_state(run.id, 'done', status={'prepare': {'item': {'goal_id': g['id']}}})
    run = manager.store.get_request(run.id)
    claim = {'raw': json.dumps({'progress': 'It is done, Dana can sign in.', 'checklist': [{'text': 'all', 'done': True}],
                                'next_check_minutes': 1})}
    asyncio.run(goalbeat.after_run(manager, run, claim))
    g = goals.get(manager.store, g['id'])
    assert g['status'] != 'met' and g['checklist'][0]['done'] is True
    assert g['next_check_at'] >= time.time() + goals.MIN_CHECK_S - 5     # bounded below
    manager.send_to_approver.assert_not_called()
    manager.store.set_state(req.id, 'done', status={'ok': True, 'summary': 'Merged and deployed'})
    goals._set(manager.store, g['id'], next_check_at=0)
    out = beat(manager)
    assert out['goals'][0]['result'] == 'met'
    line = manager.send_to_approver.call_args.args[0]
    assert telegram.visible(line) == f'Dana Whitfield can sign in to the club app now\n\nI checked: #{req.id} finished.'
    assert 'Merged and deployed' not in line                # the run's own words are never pasted
    assert goals.get(manager.store, g['id'])['status'] == 'met'


def test_run_cannot_change_outcome_or_target(manager):
    g = goal(manager, kind='standing', metric={'name': 'open items', 'target': 0, 'direction': 'at_most'})
    run = request(manager, 'goal check', state='done')
    manager.store.set_state(run.id, 'done', status={'prepare': {'item': {'goal_id': g['id']}}})
    report = {'raw': json.dumps({'outcome': 'Nothing', 'target': 99, 'metric': {'target': 99}, 'status': 'met'})}
    asyncio.run(goalbeat.after_run(manager, manager.store.get_request(run.id), report))
    after = goals.get(manager.store, g['id'])
    assert after['outcome'] == g['outcome'] and after['metric']['target'] == 0 and after['status'] == 'active'


def test_blocker_ask_is_sent_once(manager):
    g = goal(manager)
    run = request(manager, 'goal check', state='done')
    manager.store.set_state(run.id, 'done', status={'prepare': {'item': {'goal_id': g['id']}}})
    report = {'raw': json.dumps({'blocker': 'the club app needs an admin login', 'needs_owner': True,
                                 'question': 'Which login should I use for the club app?',
                                 'choices': ['the shared admin', 'Dana adds me']})}
    asyncio.run(goalbeat.after_run(manager, manager.store.get_request(run.id), report))
    asyncio.run(goalbeat.after_run(manager, manager.store.get_request(run.id), report))
    assert manager.send_to_approver.call_count == 1
    text = manager.send_to_approver.call_args.args[0]
    assert 'Dana signs in.' in text and 'Which login' in text and '1. the shared admin' in text   # iMessage keeps the list
    from inkbox_claude.gate import askcard
    assert askcard.options_of(manager.store.get_request(goals.get(manager.store, g['id'])['ask_request_id'])) == [
        'the shared admin', 'Dana adds me']                 # Telegram: the same answers are buttons
    g = goals.get(manager.store, g['id'])
    assert g['status'] == 'blocked' and g['ask_request_id']
    out = beat(manager)
    assert out['goals'][0]['result'] == 'asked'
    manager.execute.assert_not_called()
    # His answer re-opens the goal for the next beat.
    assert asyncio.run(goals.handle_owner_text(manager, SimpleNamespace(), f"#{g['ask_request_id']} 1"))
    assert goals.get(manager.store, g['id'])['status'] == 'active'


def test_blocker_clears_then_the_approved_deploy_finishes_and_it_is_met(manager, monkeypatch, tmp_path):
    req = request(manager, 'let Dana sign in', state='failed', status={
        'ok': False, 'error': f'Merged {PR}, but the deploy failed: no Vercel token on this server',
        'confirm': {'tool': codework.MERGE_TOOL, 'args': {'repo': 'example-org/example-api', 'pr': PR,
                                                          'deploy': 'npx vercel@latest deploy --prod'}}})
    g = goal(manager, done_when={'kind': 'request', 'request_id': req.id})
    goals._set(manager.store, g['id'], status='blocked', blocker='the deploy needs a Vercel token on night-owl',
               blocker_detail={'clears_when': {'kind': 'env', 'name': 'VERCEL_TOKEN'},
                               'resume': {'kind': 'redeploy', 'request_id': req.id}})
    calls = []
    async def fake_deploy(ask, command, **kw):
        calls.append(command)
        return True, 'ok'
    monkeypatch.setattr(codework.devwork, 'deploy', fake_deploy)
    out = beat(manager)
    assert out['goals'][0]['result'] == 'blocked' and calls == []
    manager.send_to_approver.assert_not_called()
    (tmp_path / '.env').write_text('VERCEL_TOKEN=example-token\n')
    goals._set(manager.store, g['id'], next_check_at=0)
    out = beat(manager)
    assert out['goals'][0]['result'] == 'met' and calls == ['npx vercel@latest deploy --prod']
    assert manager.send_to_approver.call_args.args[0].startswith(telegram.BOLD[0] + 'Dana Whitfield can sign in to the club app now')
    assert manager.store.get_request(req.id).state == 'done'


def test_standing_goal_off_track_once_per_crossing(manager, monkeypatch):
    read = {'kind': 'tool', 'tool': 'mcp__example-mail__search_messages', 'args': {'q': 'x'}, 'measure': 'count'}
    g = goal(manager, kind='standing', title='Club inbox', outcome='No club email waits a day',
             metric={'name': 'waiting emails', 'unit': 'emails', 'target': 0, 'direction': 'at_most', 'read': read})
    value = {'v': 3.0}
    async def fake_check(m, check):
        return {'ok': None, 'value': value['v'], 'evidence': 'counted'}
    monkeypatch.setattr(goals, 'run_check', fake_check)
    beat(manager)
    beat(manager)
    texts = [c.args[0] for c in manager.send_to_approver.call_args_list]
    assert len(texts) == 1 and telegram.visible(texts[0]).startswith('Club inbox is off track: waiting emails is 3 emails')
    value['v'] = 0.0
    beat(manager)
    value['v'] = 2.0
    beat(manager)
    assert manager.send_to_approver.call_count == 2


def test_goal_checks_have_their_own_hourly_budget(manager, monkeypatch):
    monkeypatch.setenv('GOAL_RUNS_PER_HOUR', '1')
    settings.invalidate()
    goal(manager, title='One', outcome='One is true')
    goal(manager, title='Two', outcome='Two is true')
    out = beat(manager)
    assert sorted(r['result'] for r in out['goals']) == ['over_budget', 'run']
    # The feeds' prepared budget is untouched by goal checks.
    tid = manager.store.create_task('Prepared actions', [])['id']
    req, why = manager.store.create_prepared_request(source='mail', item={'key': 'm:1', 'title': 'x'}, task='t',
                                                     kind='reply', prompt='p', scopes=[], task_id=tid, limit=1)
    assert why == 'created'


def test_goal_prompt_is_used_on_edit():
    text = prepare.prompt_for('goal', {'goal_id': 1, 'title': 'x'}, 'Move it', {'tool': WRITE}, 'shorter')
    assert text.startswith('This is a goal check.') and "Robin's change: shorter" in text
