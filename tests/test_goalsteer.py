"""Goals steer the rest: triage links feed items to goals, and after a yes the goal itself is
checked instead of stopping. Every person here is fictional."""
import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tests.arrive_shape import prompt_body, rows_model

from inkbox_claude.gate import codework, goalbeat, goals, prepare, settings
from inkbox_claude.gate.manager import GateSessionManager, OWNER_THREAD
from inkbox_claude.gate.store import Store

PR = 'https://github.com/example-org/example-api/pull/7'


@pytest.fixture
def manager(tmp_path, monkeypatch):
    store = Store(str(tmp_path / 'steer.db'))
    settings.bind(store)
    settings.invalidate()
    for k, v in (('GATE_PREPARE', '1'), ('GATE_GOALS', '1'), ('PREPARE_PER_HOUR', '6'), ('GOAL_NOTICE_BATCH_S', '0')):
        monkeypatch.setenv(k, v)
    monkeypatch.setenv('INKBOX_CLAUDE_ENV_FILE', str(tmp_path / '.env'))
    monkeypatch.delenv('VERCEL_TOKEN', raising=False)
    m = object.__new__(GateSessionManager)
    m.store = store
    m.send_to_approver = AsyncMock()
    m.task_note = Mock()
    m.execute = AsyncMock(return_value='')
    yield m
    settings.bind(None)
    settings.invalidate()
    store._db.close()


def goal(m, **kw):
    base = dict(title='Dana signs in', outcome='Dana Whitfield can sign in to the club app',
                not_yet='Dana Whitfield still cannot sign in to the club app')
    base.update(kw)
    return goals.create(m.store, **base)


def merge_request(m, state, status):
    task = m.store.create_task('Ask', [])
    req = m.store.create_request(chat_id=OWNER_THREAD, sender='Robin', sender_name='Robin', mode='imessage',
                                 subject='', original_message='let Dana sign in', summary='let Dana sign in',
                                 scopes=[], prompt='x', state=state, task_id=task['id'])
    m.store.set_state(req.id, state, status={'confirm': {'tool': codework.MERGE_TOOL, 'args': {
        'repo': 'example-org/example-api', 'pr': PR, 'deploy': 'npx vercel@latest deploy --prod'}}, **status})
    return m.store.get_request(req.id)


def test_triage_links_an_item_to_a_goal_and_wakes_it(manager, monkeypatch):
    g = goal(manager)
    seen = {}
    async def fake(system, prompt):
        seen['prompt'] = prompt_body(prompt)
        return json.dumps({'items': [{'key': 'm:1', 'verdict': 'skip', 'kind': 'other', 'task': '', 'goal': g['id']},
                                     {'key': 'm:2', 'verdict': 'skip', 'kind': 'other', 'task': ''}]})
    monkeypatch.setattr(prepare, 'ask_model', rows_model(fake))
    items = [{'key': 'm:1', 'title': 'Club app: sign-in errors for new members', 'detail': 'Riley <riley@example.org>'},
             {'key': 'm:2', 'title': 'Weekly newsletter', 'detail': 'news@example.org'}]
    rows = asyncio.run(prepare.triage(manager, 'mail', items))
    assert seen['prompt']['active_goals'][0]['id'] == g['id']
    assert rows[0]['verdict'] == 'tell' and rows[0]['goal'] == g['id']
    assert rows[1]['verdict'] == 'skip' and 'goal' not in rows[1]
    goals._set(manager.store, g['id'], next_check_at=time.time() + 9999)
    tell = asyncio.run(prepare.handle(manager, 'mail', items, rows))
    assert [t['key'] for t in tell] == ['m:1']
    after = goals.get(manager.store, g['id'])
    assert after['next_check_at'] <= time.time()
    assert any(e['kind'] == 'signal' and 'sign-in errors' in e['text'] for e in goals.events(manager.store, g['id']))


def test_casual_chat_stays_skip_even_near_a_goal(manager, monkeypatch):
    g = goal(manager)
    async def fake(system, prompt):
        return json.dumps({'items': [{'key': 'c:1', 'verdict': 'skip', 'kind': 'other', 'task': '', 'goal': g['id']}]})
    monkeypatch.setattr(prepare, 'ask_model', rows_model(fake))
    rows = asyncio.run(prepare.triage(manager, 'cobalt_chat', [{'key': 'c:1', 'title': 'Dana Whitfield: lol the app'}]))
    assert rows[0]['verdict'] == 'skip' and 'goal' not in rows[0]


def test_unknown_goal_ids_are_ignored(manager, monkeypatch):
    async def fake(system, prompt):
        return json.dumps({'items': [{'key': 'm:1', 'verdict': 'skip', 'kind': 'other', 'task': '', 'goal': 999}]})
    monkeypatch.setattr(prepare, 'ask_model', rows_model(fake))
    rows = asyncio.run(prepare.triage(manager, 'mail', [{'key': 'm:1', 'title': 'x'}]))
    assert rows[0]['verdict'] == 'skip' and 'goal' not in rows[0]


def test_after_yes_reports_the_exact_blocker_and_keeps_the_goal(manager):
    error = f'Merged {PR}, but the deploy failed: no Vercel token on this server (VERCEL_TOKEN in the env file)'
    req = merge_request(manager, 'failed', {'ok': False, 'error': error})
    g = goal(manager, done_when={'kind': 'request', 'request_id': req.id})
    goals.link(manager.store, g['id'], req.id, 'linked')
    line = asyncio.run(goalbeat.after_yes(manager, req, {'ok': False, 'error': error}, False, error))
    assert line == ('Merged the PR, but Dana Whitfield still cannot sign in to the club app: '
                    'the deploy needs a Vercel token on night-owl.')
    g = goals.get(manager.store, g['id'])
    assert g['status'] == 'blocked' and g['blocker'] == 'the deploy needs a Vercel token on night-owl'
    assert g['blocker_detail'] == {'clears_when': {'kind': 'env', 'name': 'VERCEL_TOKEN'},
                                   'resume': {'kind': 'redeploy', 'request_id': req.id}}


def test_after_yes_says_what_is_now_true(manager):
    req = merge_request(manager, 'done', {'ok': True, 'summary': f'Merged and deployed {PR}'})
    g = goal(manager, done_when={'kind': 'request', 'request_id': req.id})
    goals.link(manager.store, g['id'], req.id, 'linked')
    line = asyncio.run(goalbeat.after_yes(manager, req, {'ok': True, 'summary': f'Merged and deployed {PR}'}, True, 'x'))
    assert line == 'Merged and deployed the PR. Dana Whitfield can sign in to the club app now.'
    assert goals.get(manager.store, g['id'])['status'] == 'met'
    manager.send_to_approver.assert_not_called()      # the caller sends this one line


def test_after_yes_without_a_goal_keeps_the_plain_line(manager):
    req = merge_request(manager, 'done', {'ok': True})
    assert asyncio.run(goalbeat.after_yes(manager, req, {'ok': True}, True, 'Merged.')) == 'Merged.'
