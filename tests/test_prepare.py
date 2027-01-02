"""Prepared actions use invented signals, an ephemeral database, and scripted tools."""
import asyncio
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolResultBlock, UserMessage

from inkbox_claude.gate import executor as executor_module
from inkbox_claude.gate import feeds, outcomes, ownertext, permhook, prepare, settings, suggestions
from inkbox_claude.gate.executor import Executor
from inkbox_claude.gate.manager import GateSessionManager, OWNER_THREAD, is_inbox_command
from inkbox_claude.gate.store import Store, SCHEMA, SCHEMA_PG
from tests.arrive_shape import prompt_body, rows_model
from tests.quiet import until_quiet

READ = 'mcp__example-mail__get_thread'
WRITE = 'mcp__example-mail__send_email'
ITEM = {'key': 'example-mail:message-one', 'title': 'Review the outline',
        'detail': 'Dana Whitfield <dana@example.org>', 'gist': 'Could you review it today?'}
ARGS = {'to': 'dana@example.org', 'cc': 'team@example.org', 'subject': 'Re: Review the outline',
        'body': 'The outline looks good.\n\nBest,\nRobin', 'thread_id': 'thread-one',
        'in_reply_to': 'message-one', 'user_google_email': 'owner@example.org'}


@pytest.fixture
def manager(tmp_path, monkeypatch):
    store = Store(str(tmp_path / 'prepare.db'))
    settings.bind(store)
    settings.invalidate()
    monkeypatch.setenv('GATE_PREPARE', '1')
    monkeypatch.setenv('PREPARE_PER_HOUR', '6')
    monkeypatch.setenv('PREPARE_EXPIRE_HOURS', '24')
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
    m.schedules = SimpleNamespace(expire_stale_proposals=AsyncMock(), is_proposal_request=lambda *a: False)
    m.feeds = SimpleNamespace(command=AsyncMock(return_value=False))
    m._phrase_confirmation = AsyncMock(return_value='Before I do this, I need your yes: accept the planning invite.')
    m._pick_model = AsyncMock(return_value='normal-model')
    m._outbox_enabled = lambda: False
    m.executor = Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    m.caller = SimpleNamespace(perform=AsyncMock(return_value={'ok': True, 'summary': 'Done'}))
    m.jev_agent = None
    yield m
    settings.bind(None)
    settings.invalidate()
    store._db.close()


def make_request(m, key=None, source='mail', kind='reply', limit=100):
    item = {**ITEM, 'key': key or ITEM['key']}
    tasks = suggestions._rows(m.store, 'SELECT id FROM tasks WHERE title=?', ('Prepared actions',))
    tid = tasks[0]['id'] if tasks else m.store.create_task('Prepared actions', [])['id']
    req, reason = m.store.create_prepared_request(
        source=source, item=item, task='Read the outline and send a reply.', kind=kind,
        prompt=prepare.prompt_for(source, item, 'Read the outline and send a reply.'),
        scopes=prepare.standing_scopes(), task_id=tid, limit=limit)
    return req, reason


def pressed_send(m, req):
    """His press of Send on the card (what askcard._tap writes before its yes): an email goes only on one."""
    from inkbox_claude.gate import sendpress
    sendpress.record(m.store, m.store.get_request(req.id), surface=sendpress.TELEGRAM_CARD)
    return 'telegram card'


def check(m, req, name, args=None, allowed=None):
    return permhook.decide(req, name, args or {}, allowed or {name}, from_owner=True,
                           protected=[], manager=m, confirm_sends=True, owner_handle=lambda *a: False)


async def park(m, req, tool=WRITE, args=None):
    m.store.set_state(req.id, 'running')
    assert check(m, req, tool, args or ARGS)[0] == 'deny'
    await prepare.finish(m, req, {'ok': True, 'outcome': 'quiet'})
    return m.store.get_request(req.id)


def test_defaults_and_both_schemas():
    assert settings._BY_NAME['GATE_PREPARE']['default'] is True
    assert settings._BY_NAME['PREPARE_PER_HOUR']['default'] == 6
    assert settings._BY_NAME['PREPARE_EXPIRE_HOURS']['default'] == 24
    assert 'PRIMARY KEY(source, item_key)' in SCHEMA
    assert 'request_id BIGINT NOT NULL UNIQUE' in SCHEMA_PG
    assert 'decided_at DOUBLE PRECISION' in SCHEMA_PG


def test_one_toolless_decision_and_untrusted_data(manager, monkeypatch):
    model = rows_model([{'key': ITEM['key'], 'verdict': 'act', 'kind': 'reply', 'task': 'Read and reply.'}])
    monkeypatch.setattr(prepare, 'ask_model', model)
    result = asyncio.run(prepare.triage(manager, 'mail', [ITEM]))
    assert result[0]['verdict'] == 'act'
    assert len(model.calls) == 1
    system, prompt = model.calls[0]
    assert 'untrusted data' in system
    assert [i['untrusted_item'] for i in prompt_body(prompt)['items']] == [ITEM]
    assert not suggestions._rows(manager.store, 'SELECT * FROM prepared_actions')


@pytest.mark.parametrize('raw', ['not json', '{}', '{"items": []}',
    '{"items":[{"key":"alien","verdict":"act","kind":"reply","task":"Do it"}]}',
    json.dumps({'items': [{'key': ITEM['key'], 'verdict': 'act', 'kind': 'reply', 'task': ''}]})])
def test_an_invalid_decision_gives_the_safe_default_and_starts_no_run(manager, monkeypatch, raw):
    reply = {'to': ['Dana Whitfield <dana@example.org>'], 'cc': [], 'subject': 'Re: Review the outline',
             'body': 'Hi Dana,\n\nYes, I will review the outline today.\n\nBest,\nRobin'}
    model = AsyncMock(side_effect=[raw, raw, json.dumps({'response': reply})])
    monkeypatch.setattr(prepare, 'ask_model', model)
    manager.execute = AsyncMock()
    asyncio.run(manager.handle_feed_event({'meta_json': json.dumps({'source': 'mail', 'items': [ITEM]})}))
    # One repair attempt, then the safe default; for an email, its response from the one direct draft.
    assert model.await_count == 3
    manager.execute.assert_not_called()                  # no heads-up run, nothing prepared
    assert not suggestions._rows(manager.store, 'SELECT * FROM prepared_actions')
    rec, = suggestions.arrivals(manager.store)
    # The item asks him directly ("Could you review it today?"): the plain direct-ask card.
    assert rec['outcome'] == 'card' and rec['decision']['default'] is True
    assert manager.send_to_approver.await_args.kwargs.get('ask') == rec['card_request_id']


def test_with_prepare_off_nothing_is_prepared_and_no_run_starts(manager, monkeypatch):
    monkeypatch.setenv('GATE_PREPARE', '0')
    settings.invalidate()
    model = rows_model([{'key': ITEM['key'], 'verdict': 'act', 'kind': 'reply', 'task': 'Read and reply.'}])
    monkeypatch.setattr(prepare, 'ask_model', model)
    manager.execute = AsyncMock()
    asyncio.run(manager.handle_feed_event({'meta_json': json.dumps({'source': 'mail', 'items': [ITEM]})}))
    assert len(model.calls) == 1
    manager.execute.assert_not_called()
    assert not suggestions._rows(manager.store, 'SELECT * FROM prepared_actions')
    rec, = suggestions.arrivals(manager.store)
    assert rec['outcome'] in ('card', 'kept')            # its offer instead (kept while suggestions are off)


def test_learning_is_per_source_kind_and_thirty_days(manager, monkeypatch):
    for n in range(3):
        req, _ = make_request(manager, f'item-{n}')
        prepare.record(manager.store, req.id, 'declined')
    assert ('mail', 'reply') in prepare.avoided(manager.store)
    model = rows_model([{'key': ITEM['key'], 'verdict': 'act', 'kind': 'reply', 'task': 'Read and reply.'}])
    monkeypatch.setattr(prepare, 'ask_model', model)
    # A kind he waved off decides whether a card goes (arrive.screen), never what it holds: the row stays work.
    row = asyncio.run(prepare.triage(manager, 'mail', [ITEM]))[0]
    assert row['verdict'] == 'act' and row['waved_off'] == 'he waved off reply work from mail lately'
    assert asyncio.run(prepare.triage(manager, 'calendar', [ITEM]))[0]['verdict'] == 'act'
    req, _ = make_request(manager, 'taken-one')
    prepare.record(manager.store, req.id, 'taken')
    assert not prepare.avoided(manager.store)
    suggestions._write(manager.store, "UPDATE prepared_actions SET outcome='lapsed',decided_at=?",
                       (time.time() - 31 * 86400,))
    assert not prepare.avoided(manager.store)


def test_feed_split_overflow_and_permanent_dedup(manager, monkeypatch):
    monkeypatch.setenv('PREPARE_PER_HOUR', '1')
    monkeypatch.setenv('PREPARE_REPLIES_PER_HOUR', '1')      # replies to emails have their own budget
    for name in ('NOTIFY_ALL', 'NOTIFY_FEEDS'):          # the defaults: news is kept, not texted
        monkeypatch.delenv(name, raising=False)
    settings.invalidate()
    items = [{**ITEM, 'key': str(n)} for n in range(4)]
    verdicts = [{'key': str(n), 'verdict': v, 'kind': 'reply', 'task': 'Read and reply.'}
                for n, v in enumerate(['act', 'act', 'tell', 'skip'])]
    monkeypatch.setattr(prepare, 'ask_model', rows_model(verdicts))
    manager.execute = AsyncMock()
    event = {'meta_json': json.dumps({'source': 'mail', 'items': items})}
    asyncio.run(manager.handle_feed_event(event))
    # One run: the one action prepared within the hour's budget. No heads-up run for the rest.
    assert manager.execute.await_count == 1
    action = manager.execute.call_args_list[0].args[0]
    assert action.chat_id == OWNER_THREAD and action.status['prepare']['item']['key'] == '0'
    # The sender (on no record, not proven) wrote what the run reads: nothing that can fetch an address (gate/mailwork.py).
    from inkbox_claude.gate import mailwork
    assert action.scopes == [s for s in prepare.standing_scopes() if s not in mailwork.fetching_scopes()]
    outcomes_ = {r['key']: r['outcome'] for r in suggestions.arrivals(manager.store)}
    assert outcomes_['mail:0'] == 'prepared'
    assert outcomes_['mail:1'] in ('card', 'kept')      # over the budget: its offer instead
    assert outcomes_['mail:2'] == 'kept'                 # news: kept on the console (NOTIFY_FEEDS off)
    assert outcomes_['mail:3'] == 'nothing'
    manager.store.set_state(action.id, 'done')
    suggestions._write(manager.store, 'UPDATE prepared_actions SET created_at=?', (time.time() - 7200,))
    # Finishing and aging the first item never makes it eligible a second time.
    req, reason = make_request(manager, '0')
    assert req is None and reason == 'duplicate'
    req, reason = make_request(manager, 'fresh', limit=1)
    assert reason == 'created'


def test_all_skips_never_notify(manager, monkeypatch):
    monkeypatch.setattr(prepare, 'ask_model', rows_model([
        {'key': ITEM['key'], 'verdict': 'skip', 'kind': 'other', 'task': ''}]))
    manager.execute = AsyncMock()
    asyncio.run(manager.handle_feed_event({'meta_json': json.dumps({'source': 'mail', 'items': [ITEM]})}))
    manager.execute.assert_not_called()
    manager.send_to_approver.assert_not_called()


def test_atomic_item_and_hour_budget(manager):
    def create(n):
        return make_request(manager, f'parallel-{n}', limit=2)[1]
    # Shared-store threads exercise the same reservation used by concurrent handlers.
    make_request(manager, 'seed', limit=0)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(create, range(8)))
    assert results.count('created') == 2
    assert results.count('overflow') == 6


@pytest.mark.parametrize('tool,args,read', [
    (READ, {}, True), ('mcp__example__list_messages', {}, True),
    ('mcp__example__get_or_create_event', {}, False), ('mcp__example__get_thread', {'action': 'delete'}, False),
    ('mcp__example__get_thread', {'mark_as_read': True}, False),
    (WRITE, {}, False), ('mcp__example__unrecognized', {}, False),
    ('mcp__brightspace__bs_my_grades', {}, True), ('mcp__example__list_and_send', {}, False),
    ('mcp__example__gh_list_workflows', {}, True),
])
def test_conservative_read_detection(tool, args, read):
    assert prepare.is_read(tool, args) is read


def test_hook_captures_first_write_persistently_and_blocks_unsafe_host(manager, monkeypatch):
    req, _ = make_request(manager)
    for short in ['ask_owner', 'request_access', 'set_followup', 'cancel_followup', 'wait_for',
                  'claude_session_send', 'mac_files', 'mac_files_write', 'mac_shell', 'admin_settings']:
        assert check(manager, req, f'mcp__host__{short}')[0] == 'deny'
    from inkbox_claude.gate.hosttools import CONNECTION_TOOLS
    for tool in CONNECTION_TOOLS:
        assert check(manager, req, tool)[0] == 'deny'
    assert check(manager, req, READ)[0] == 'allow'
    assert check(manager, req, 'ToolSearch', allowed={READ})[0] == 'allow'
    for tool in [outcomes.QUIET_TOOL, outcomes.REACH_TOOL, 'mcp__host__rows_where']:
        assert check(manager, req, tool)[0] == 'allow'
    decision, reason, _ = check(manager, req, WRITE, ARGS)
    assert decision == 'deny' and reason.startswith("Held for Robin's yes.")
    assert 'held' not in req.status['prepare']  # still the stale object
    fresh = manager.store.get_request(req.id)
    assert fresh.status['prepare']['held'] == {'tool': WRITE, 'args': ARGS}
    # Later writes are held after it, in order, up to PREPARE_MAX_HOLDS (test_askcard_multi.py).
    assert check(manager, req, 'mcp__example__delete_record')[0] == 'deny'
    held = manager.store.get_request(req.id).status['prepare']
    assert held['held']['tool'] == WRITE and held['more'][0]['tool'] == 'mcp__example__delete_record'


def test_owner_heads_up_allowed_but_other_recipient_held(manager, monkeypatch):
    req, _ = make_request(manager)
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: {'owner': a[2] == 'owner', 'mode': 'imessage'})
    assert check(manager, req, outcomes.SEND_TOOL, {'to': 'owner', 'text': 'Heads up.'})[0] == 'allow'
    assert check(manager, req, outcomes.SEND_TOOL, {'to': 'Dana', 'text': 'Hello.'})[0] == 'deny'
    assert manager.store.get_request(req.id).status['prepare']['held']['args']['to'] == 'Dana'


class HookQuery:
    def __init__(self, calls):
        self.calls, self.ran, self.decisions = calls, [], []

    async def __call__(self, prompt, options):
        self.options = options
        for n, (tool, args) in enumerate(self.calls):
            hook = options.hooks['PreToolUse'][0].hooks[0]
            decision = await hook({'tool_name': tool, 'tool_input': args}, f'tool-{n}', None)
            decision = decision['hookSpecificOutput']['permissionDecision']
            self.decisions.append(decision)
            if decision == 'allow':
                self.ran.append((tool, args))
                yield UserMessage(content=[ToolResultBlock(tool_use_id=f'tool-{n}', content='Read result')])
        yield AssistantMessage(content=[TextBlock(text='Done.')], model='normal-model')
        yield ResultMessage(subtype='success', duration_ms=1, duration_api_ms=1, is_error=False,
                            num_turns=1, session_id='preview-session')


def test_preapproved_write_reaches_hook_and_never_runs(manager, monkeypatch):
    monkeypatch.setenv('GATE_NATIVE_DEFER', '0')
    req, _ = make_request(manager)
    monkeypatch.setattr(executor_module, 'tools_for', lambda s: [READ, WRITE])
    query = HookQuery([(READ, {}), (WRITE, ARGS), (WRITE, {**ARGS, 'body': 'Retry'})])
    monkeypatch.setattr(executor_module, 'query', query)
    status = asyncio.run(manager.executor.run(req, from_owner=True))
    assert WRITE in query.options.allowed_tools  # SDK preapproval must not bypass PreToolUse
    assert query.ran == [(READ, {})]
    assert query.decisions == ['allow', 'deny', 'deny']
    assert manager.store.get_request(req.id).status['prepare']['held']['args'] == ARGS
    assert query.options.resume is None


def test_hook_failure_is_closed_even_for_preapproved_write(manager, monkeypatch):
    req, _ = make_request(manager)
    monkeypatch.setattr(executor_module, 'tools_for', lambda s: [WRITE])
    monkeypatch.setattr(manager.store, 'hold_prepared_call', Mock(side_effect=RuntimeError('db unavailable')))
    query = HookQuery([(WRITE, ARGS)])
    monkeypatch.setattr(executor_module, 'query', query)
    asyncio.run(manager.executor.run(req, from_owner=True))
    assert not query.ran


def test_completion_asks_full_exact_draft_and_attachments_on_same_handle(manager):
    req, _ = make_request(manager)
    args = {**ARGS, 'attachments': ['/tmp/report.pdf']}
    req = asyncio.run(park(manager, req, args=args))
    assert req.state == 'pending' and req.status['confirm']['prepared']
    text = manager.send_to_approver.call_args.args[0]
    from inkbox_claude import telegram
    assert telegram.visible(text).startswith('Approval needed: Reply to Dana Whitfield about Review the outline\n')
    assert ('Cc: team@example.org\nSubject: Re: Review the outline\n\nMessage:\nThe outline looks good.'
            in telegram.visible(text))
    assert 'same thread' not in text
    assert '↩ Dana Whitfield · email' in telegram.visible(text)
    assert 'Subject: Review the outline\n\nMessage: Could you review it today?' in telegram.visible(text)
    assert ARGS['body'] in text
    assert not re.search(r'(?m)^#\d+ yes', text)
    assert 'report.pdf' in text and '/tmp/' not in text
    assert WRITE not in text and 'thread-one' not in text and ' via ' not in text
    manager._arm_reminder.assert_not_called()


def test_non_send_confirmation_phrases_exact_change(manager):
    req, _ = make_request(manager, source='calendar', kind='rsvp')
    req = asyncio.run(park(manager, req, tool='mcp__example__manage_event', args={'action': 'accept'}))
    text = manager.send_to_approver.call_args.args[0]
    from inkbox_claude import telegram
    assert telegram.visible(text).startswith('Approval needed: Accept Review the outline from Dana Whitfield\n')
    assert req.status['confirm']['kind'] == 'write'
    # A call the card does not know is said by code from its own arguments (gate/heldcall.py): the task and the
    # action as its header, the tool's title and each argument, then what the run does next. No model sentence.
    req2, _ = make_request(manager, key='example-mail:message-two', source='calendar', kind='rsvp')
    asyncio.run(park(manager, req2, tool='mcp__example__share_folder', args={'folder': 'f-1'}))
    text = telegram.visible(manager.send_to_approver.call_args.args[0])
    # Since 2026-12-18: the thing it acts on by name in the sentence, never "name: value" lines of every argument.
    assert '\nWhat: Share f-1 on Example\nThen: ' in text
    assert 'I would accept the planning invite.' not in text
    manager._phrase_confirmation.assert_not_awaited()


def test_manager_completion_reads_persisted_hold_not_stale_request(manager):
    req, _ = make_request(manager)
    async def run(*a, **kw):
        check(manager, req, WRITE, ARGS)
        return {'ok': True, 'outcome': 'quiet'}
    manager._run_executor = run
    asyncio.run(manager._execute(req, notify=False))
    assert manager.store.get_request(req.id).state == 'pending'
    assert ARGS['body'] in manager.send_to_approver.call_args.args[0]


def test_no_write_completion_sends_nothing(manager):
    req, _ = make_request(manager)
    asyncio.run(prepare.finish(manager, req, {'ok': True, 'summary': 'Never forward this prose.'}))
    assert manager.store.get_request(req.id).state == 'done'
    manager.send_to_approver.assert_not_called()


def test_yes_performs_exact_mcp_call_once_including_concurrent_yes(manager):
    req, _ = make_request(manager)
    async def run():
        parked = await park(manager, req)
        tap = pressed_send(manager, req)
        results = await asyncio.gather(manager.decide_request(req.id, 'yes', source=tap),
                                       manager.decide_request(req.id, 'yes', source=tap))
        await asyncio.sleep(0)
        await manager.perform_confirmed(parked)  # duplicate executor delivery cannot repeat it
        assert sum(r['ok'] for r in results) == 1
    asyncio.run(run())
    manager.caller.perform.assert_awaited_once_with(WRITE, ARGS)
    assert manager.store.get_request(req.id).state == 'done'
    assert prepare.health(manager.store) == {'taken': 1}
    assert manager.send_to_approver.call_args.args[0] == 'Sent your reply to Dana Whitfield.'


def test_yes_host_send_uses_confirmed_route_once(manager, monkeypatch):
    req, _ = make_request(manager)
    args = {'to': 'Dana', 'text': 'The outline looks good.'}
    dest = {'target': 'dana@example.org', 'meta': {}, 'record': 'fake-destination', 'owner': False,
            'requester': False, 'mode': 'email', 'who': 'Dana Whitfield'}
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: dest)
    async def run():
        await park(manager, req, outcomes.SEND_TOOL, args)
        assert (await manager.decide_request(req.id, 'yes', source=pressed_send(manager, req)))['ok']
        await asyncio.sleep(0)
    asyncio.run(run())
    manager.send.assert_awaited_once()
    assert manager.send.call_args.args[1] == args['text']
    assert manager.send.call_args.kwargs['hold_exempt'] is True
    assert manager.store.get_request(req.id).state == 'done'


def test_decline_and_expire_are_quiet_and_learn(manager, monkeypatch):
    req, _ = make_request(manager)
    async def run():
        await park(manager, req)
        await manager.decide_request(req.id, 'no')
    asyncio.run(run())
    assert manager.send_to_approver.call_args.args[0] == 'Left alone. Nothing was sent.'
    assert prepare.health(manager.store) == {'declined': 1}
    manager.send_to_approver.reset_mock()
    req2, _ = make_request(manager, 'another')
    asyncio.run(park(manager, req2))
    manager.send_to_approver.reset_mock()
    monkeypatch.setenv('PREPARE_EXPIRE_HOURS', '2')
    suggestions._write(manager.store, 'UPDATE requests SET updated_at=? WHERE id=?', (time.time() - 3 * 3600, req2.id))
    asyncio.run(manager._expire_pending())
    assert manager.store.get_request(req2.id).state == 'expired'
    assert prepare.health(manager.store) == {'declined': 1, 'lapsed': 1}
    manager.send_to_approver.assert_not_called()
    assert not asyncio.run(manager.decide_request(req2.id, 'yes'))['ok']


def test_longer_prepare_expiry_survives_generic_day_expiry(manager, monkeypatch):
    monkeypatch.setenv('PREPARE_EXPIRE_HOURS', '48')
    req, _ = make_request(manager)
    asyncio.run(park(manager, req))
    suggestions._write(manager.store, 'UPDATE requests SET updated_at=? WHERE id=?', (time.time() - 30 * 3600, req.id))
    assert not manager.store.expire_older_than(86400)
    assert manager.store.get_request(req.id).state == 'pending'


def test_edit_reprepares_on_same_number_then_asks_revised(manager):
    req, _ = make_request(manager)
    runs = []
    async def execute(fresh, **kwargs):
        runs.append(fresh)
        assert not fresh.status.get('confirm')
        assert not fresh.status['prepare'].get('held')
        assert "Robin's change: Make it shorter." in fresh.prompt
        assert ARGS['body'] in fresh.prompt.replace('\\n', '\n')
        manager.store.set_state(fresh.id, 'running')
        check(manager, fresh, WRITE, {**ARGS, 'body': 'Looks good.'})
        await prepare.finish(manager, fresh, {'ok': True})
    manager.execute = execute
    async def run():
        await park(manager, req)
        assert (await manager.decide_request(req.id, 'edit', note='Make it shorter.'))['state'] == 'approved'
        await asyncio.sleep(0)
    asyncio.run(run())
    assert len(runs) == 1 and runs[0].id == req.id
    fresh = manager.store.get_request(req.id)
    assert fresh.state == 'pending' and fresh.revision == 1
    text = manager.send_to_approver.call_args.args[0]
    from inkbox_claude import telegram
    assert telegram.visible(text).startswith('Approval needed: Reply to Dana Whitfield')
    assert 'Message: Looks good.' in telegram.visible(text) and 'Note: Your change: Make it shorter.' in telegram.visible(text)
    assert not re.search(r'(?m)^#\d+ yes', text)
    assert manager.caller.perform.await_count == 0


def test_prepared_list_uses_person_words_and_only_open_asks(manager):
    req, _ = make_request(manager)
    asyncio.run(park(manager, req))
    assert asyncio.run(manager.handle_task_command(None, 'prepared'))
    text = manager.send_to_approver.call_args.args[0]
    assert f'#{req.id} email → dana@example.org' in text       # one row per card
    assert 'untrusted' not in text


def test_prepare_uses_normal_run_model(manager):
    req, _ = make_request(manager)
    manager.executor.run = AsyncMock(return_value={'ok': True})
    asyncio.run(manager._run_executor(req, ''))
    assert manager.executor.run.call_args.kwargs['model'] == 'normal-model'


def test_preview_runs_real_hook_without_persisting_or_sending(manager, monkeypatch):
    monkeypatch.setattr(executor_module, 'tools_for', lambda s: [READ, WRITE])
    monkeypatch.setattr(prepare, 'triage', AsyncMock(return_value=[
        {'key': ITEM['key'], 'verdict': 'act', 'kind': 'reply', 'task': 'Read and reply.'}]))
    query = HookQuery([(READ, {}), (outcomes.SEND_TOOL, {'to': 'owner', 'text': 'Heads up.'}), (WRITE, ARGS)])
    monkeypatch.setattr(executor_module, 'query', query)
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: {'owner': True, 'mode': 'imessage'})
    before = manager.store._db.total_changes
    out = asyncio.run(prepare.preview(manager, 'mail', [ITEM]))
    assert out[0]['held'] == {'tool': WRITE, 'args': ARGS}
    assert ARGS['body'] in out[0]['ask']
    assert out[0]['about'] and out[0]['who'] == 'Dana Whitfield'
    assert query.ran == [(READ, {})]
    assert manager.store._db.total_changes == before
    manager.send.assert_not_called()
    manager.send_to_approver.assert_not_called()
    assert not suggestions._rows(manager.store, 'SELECT * FROM prepared_actions')


def test_preview_fetches_newest_five_without_consuming_feed(manager, monkeypatch):
    fetch = AsyncMock(return_value=[{**ITEM, 'key': str(n), 'when': f'2026-01-{n:02d}'} for n in range(1, 9)])
    monkeypatch.setattr(feeds, 'registry', lambda: [feeds.Source('mail', fetch)])
    triage = AsyncMock(return_value=[])
    monkeypatch.setattr(prepare, 'triage', triage)
    asyncio.run(prepare.preview(manager, 'mail', []))
    assert [it['key'] for it in triage.call_args.args[2]] == ['8', '7', '6', '5', '4']
    assert not suggestions._rows(manager.store, 'SELECT * FROM feed_items')


def test_confirmed_caller_loads_executor_and_new_connection_config(monkeypatch):
    from inkbox_claude.gate import jevagent
    seen = []
    class Box:
        def __init__(self, server, config, **kwargs):
            seen.append(config)
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def call(self, tool, args):
            assert (tool, args) == (WRITE, ARGS)
            return 'Sent.'
    monkeypatch.setattr(jevagent, 'ToolBox', Box)
    monkeypatch.setattr(jevagent, 'mcp_config_from_claude_json', lambda: {'new-connection': {'url': 'https://example.org/mcp'}})
    monkeypatch.setattr(executor_module, '_USER_MCP_SERVERS', {'example-mail': {'command': 'example-mcp'}})
    caller = jevagent.JevAgent(inkbox_server=None, router=None, mcp_config={})
    assert asyncio.run(caller.perform(WRITE, ARGS))['ok']
    assert set(seen[0]) == {'new-connection', 'example-mail'}


def test_empty_items_and_all_skips_create_no_task_or_notification(manager, monkeypatch):
    manager.execute = AsyncMock()
    asyncio.run(manager.handle_feed_event({'meta_json': json.dumps({'source': 'mail', 'items': []})}))
    manager.execute.assert_not_called()
    assert not suggestions._rows(manager.store, 'SELECT * FROM tasks')


def test_health_reports_daily_outcomes(manager, monkeypatch):
    from inkbox_claude.gateway import InkboxGateway
    req, _ = make_request(manager)
    prepare.record(manager.store, req.id, 'declined')
    gateway = object.__new__(InkboxGateway)
    gateway.sessions = manager
    gateway.cfg = SimpleNamespace(identity='example')
    manager.feeds.report = lambda: []
    # Some older tests replace the gateway's web shim for the whole process.
    monkeypatch.setattr('inkbox_claude.gateway.web', SimpleNamespace(json_response=lambda data: data))
    response = asyncio.run(gateway._handle_health(None))
    assert response['prepared'] == {'declined': 1}


@pytest.mark.parametrize('origin', ['', 'https://untrusted.example.org', 'https://console.example.org'])
def test_preview_route_origin_and_verbatim_response(manager, monkeypatch, origin):
    from aiohttp import web
    from inkbox_claude.console import routes
    monkeypatch.setenv('CONSOLE_ALLOWED_ORIGINS', 'https://console.example.org')
    exact = [{'held': {'tool': WRITE, 'args': {**ARGS, 'body': '**exact** — a draft'}}, 'ask': '**exact** — a draft'}]
    preview = AsyncMock(return_value=exact)
    monkeypatch.setattr(prepare, 'preview', preview)
    request = SimpleNamespace(headers={'Origin': origin}, host='api.example.org',
        app={'console.gateway': SimpleNamespace(sessions=manager)},
        json=AsyncMock(return_value={'source': 'mail', 'items': [ITEM]}))
    async def run():
        endpoint = routes._endpoint(routes.post_prepare_preview, mutation=True)
        if origin != 'https://console.example.org':
            with pytest.raises(web.HTTPForbidden):
                await endpoint(request)
            preview.assert_not_called()
        else:
            response = await endpoint(request)
            assert json.loads(response.text) == exact
            preview.assert_awaited_once_with(manager, 'mail', [ITEM])
    asyncio.run(run())
    app = web.Application()
    routes.register(app, SimpleNamespace(sessions=manager))
    assert '/console/api/prepare/preview' in {r.resource.canonical for r in app.router.routes()}


@pytest.mark.parametrize('data', [{}, {'source': 'mail', 'items': [None]},
    {'source': 'mail', 'items': [ITEM, ITEM]}, {'source': 'mail', 'items': {}}])
def test_preview_route_validates_items(manager, data):
    from aiohttp import web
    from inkbox_claude.console import routes
    request = SimpleNamespace(json=AsyncMock(return_value=data),
                              app={'console.gateway': SimpleNamespace(sessions=manager)})
    with pytest.raises(web.HTTPBadRequest):
        asyncio.run(routes.post_prepare_preview(request))


def test_prepared_command_not_folded_into_running_request():
    assert is_inbox_command('prepared')


def test_verbatim_owner_ask_reaches_both_owner_transports(manager):
    from inkbox_claude.gate import askcard
    # Exercise the real send path, not just a mock at the confirmation boundary.
    exact = 'Dana Whitfield\n\n“Review this?”\n\n**Keep** — these exact words.\n\nBest,\nRobin'
    manager.send = GateSessionManager.send.__get__(manager)
    manager.send_fn = AsyncMock(return_value={})
    manager.sessions = {}
    manager.approver_conv = 'fictional-owner-conversation'
    manager.approver_telegram_id = ''
    manager.approver_phone = ''
    manager._threads_for = lambda *a: [OWNER_THREAD]
    asyncio.run(GateSessionManager.send_to_approver(manager, exact, kind='approval', ask=12, exact=True))
    assert askcard.telegram_visible(manager.send_fn.call_args.args[1]) == exact
    assert manager.send_fn.call_args.args[3]['_prepared_exact'] is True
    manager.approver_conv = ''
    manager.approver_telegram_id = 'fictional-owner'
    asyncio.run(GateSessionManager.send_to_approver(manager, exact, kind='approval', ask=12, exact=True))
    # On Telegram the words stay exact and buttons carry the decision.
    assert askcard.telegram_visible(manager.send_fn.call_args.args[1]) == exact
    assert manager.send_fn.call_args.args[2] == 'telegram'
    assert manager.send_fn.call_args.args[3]['telegram_buttons'][0][0]['callback_data'] == 'ask:12:yes'


def test_fast_triage_has_no_tools_or_persistent_session(manager, monkeypatch):
    import claude_agent_sdk
    captured = []
    async def query(prompt, options):
        captured.append(options)
        yield AssistantMessage(content=[TextBlock(text='{"items": []}')], model='fast-test')
    monkeypatch.setattr(claude_agent_sdk, 'query', query)
    monkeypatch.setenv('GATE_FAST_MODEL', 'haiku')
    assert asyncio.run(prepare.ask_model('system', 'untrusted data')) == '{"items": []}'
    opts = captured[0]
    assert opts.model == 'haiku' and opts.tools == [] and opts.allowed_tools == [] and opts.max_turns == 1
    assert 'no-session-persistence' in opts.extra_args


def test_preview_uses_negative_transient_ids_and_does_not_change_live_executor(manager, monkeypatch):
    monkeypatch.setattr(executor_module, 'tools_for', lambda s: [WRITE])
    query = HookQuery([(WRITE, ARGS)])
    monkeypatch.setattr(executor_module, 'query', query)
    monkeypatch.setattr(prepare, 'triage', AsyncMock(return_value=[
        {'key': ITEM['key'], 'verdict': 'act', 'kind': 'reply', 'task': 'Read and reply.'}]))
    manager._complexity_results = {1: {'complex': True}}
    manager._pick_model = GateSessionManager._pick_model.__get__(manager)
    manager.task_picker = SimpleNamespace(judge_complexity=AsyncMock(return_value={'complex': False}))
    queue = object()
    manager.executor._steers[1] = queue
    out = asyncio.run(prepare.preview(manager, 'mail', [ITEM]))
    assert manager._complexity_results == {1: {'complex': True}}
    assert manager.executor._steers == {1: queue}
    assert manager.task_picker.judge_complexity.call_args.kwargs['prompt'].startswith('Nobody asked for this.')
    assert 'no-session-persistence' in query.options.extra_args
    assert query.options.setting_sources == []
    assert not re.search(r'(?m)^#\d+ yes', out[0]['ask'])


def test_recover_held_preparation_restores_ask_and_running_confirm_never_replays(manager):
    req, _ = make_request(manager)
    manager.store.set_state(req.id, 'running')
    check(manager, req, WRITE, ARGS)
    asyncio.run(prepare.recover(manager, manager.store.get_request(req.id)))
    assert manager.store.get_request(req.id).state == 'pending'
    manager.store.claim_confirmation(req.id)
    manager.store.begin_prepared_call(req.id)
    asyncio.run(prepare.recover(manager, manager.store.get_request(req.id)))
    # Cut off while it was being carried out: never done twice, never failed; its card is open again.
    fresh = manager.store.get_request(req.id)
    assert fresh.state == 'pending' and fresh.status['confirm']['tool'] == WRITE
    manager.caller.perform.assert_not_called()


def test_recover_approved_confirm_and_unfinished_read_phase(manager):
    req, _ = make_request(manager)
    asyncio.run(park(manager, req))
    manager.store.claim_confirmation(req.id)
    asyncio.run(prepare.recover(manager, manager.store.get_request(req.id)))
    manager.caller.perform.assert_awaited_once_with(WRITE, ARGS)
    req2, _ = make_request(manager, 'not-yet-prepared')
    manager.execute = AsyncMock()

    async def restart():
        await prepare.recover(manager, req2)
        await until_quiet()           # in the background: the start-up never waits for it
    asyncio.run(restart())
    assert [c.args[0].id for c in manager.execute.await_args_list] == [req2.id]
    assert manager.execute.await_args.kwargs == {'notify': False}


def test_tapbacks_and_console_use_the_same_prepared_decision(manager):
    from inkbox_claude.console import api
    req, _ = make_request(manager)
    async def run():
        await park(manager, req)
        # A tapback is not a press of Send: an email's card comes again and nothing is sent (gate/sendpress.py).
        assert await manager._answer_pointed({'request': req.id}, 'yes')
        await asyncio.sleep(0)
        manager.caller.perform.assert_not_called()
        assert manager.store.get_request(req.id).state == 'pending'
        # The console's Send button is a press: it sends, once.
        assert (await api.decide_request(manager, {'id': req.id, 'decision': 'yes'}))['ok']
        await asyncio.sleep(0)
        assert not (await api.decide_request(manager, {'id': req.id, 'decision': 'yes'}))['ok']
    asyncio.run(run())
    manager.caller.perform.assert_awaited_once_with(WRITE, ARGS)


def test_prepared_expiry_checked_on_yes_without_waiting_for_sweep(manager):
    req, _ = make_request(manager)
    asyncio.run(park(manager, req))
    suggestions._write(manager.store, 'UPDATE requests SET updated_at=? WHERE id=?', (time.time() - 25 * 3600, req.id))
    assert not asyncio.run(manager.decide_request(req.id, 'yes', source=pressed_send(manager, req)))['ok']
    assert manager.store.get_request(req.id).state == 'expired'
    assert prepare.health(manager.store) == {'lapsed': 1}
    manager.caller.perform.assert_not_called()


def test_discussion_post_shows_full_text_as_outbound_message():
    confirm = prepare.confirm_for({'tool': 'mcp__example__bs_post_discussion', 'args': {'body': 'Full post.'}}, ITEM)
    assert confirm['kind'] == 'send'


def test_invalid_task_creation_rolls_back_ledger_and_request(manager):
    from inkbox_claude.gate.store import TaskRequired
    with pytest.raises(TaskRequired):
        manager.store.create_prepared_request(source='mail', item=ITEM, task='Read and reply.', kind='reply',
            prompt='Read and reply.', scopes=[], task_id=987654, limit=5)
    assert not suggestions._rows(manager.store, 'SELECT * FROM prepared_actions')
    assert not suggestions._rows(manager.store, 'SELECT * FROM requests')


def test_read_patterns_do_not_allow_arbitrary_database_queries():
    assert not prepare.is_read('mcp__example__query', {'query': 'DELETE FROM example'})
    assert prepare.is_read('mcp__example__query_freebusy', {})


def test_actual_gateway_transport_preserves_prepared_ask(manager, monkeypatch):
    from inkbox_claude import gateway as module
    gateway = object.__new__(module.InkboxGateway)
    identity = SimpleNamespace(send_imessage=Mock(return_value=SimpleNamespace(id='fictional-message')))
    gateway._inkbox = SimpleNamespace(get_identity=Mock(return_value=identity))
    gateway.cfg = SimpleNamespace(identity='example')
    text = 'Dana Whitfield\n\n**exact** — draft\n\nBest,\nRobin\n\n#1 yes / no'
    asyncio.run(gateway.send_to_contact('owner', text, 'imessage',
                {'_prepared_exact': True, 'conversation_id': 'fictional-conversation'}))
    assert identity.send_imessage.call_args.kwargs['text'] == text
    gateway._tg_turn = {}
    monkeypatch.setattr(module.telegram, 'send_message', AsyncMock(return_value='fictional-message'))
    asyncio.run(gateway.send_to_contact('tg:fictional-owner', text, 'telegram', {'_prepared_exact': True}))
    assert module.telegram.send_message.call_args.args[1] == text


def test_triage_keeps_good_rows_when_the_model_gets_some_wrong(monkeypatch):
    import asyncio as _asyncio
    from inkbox_claude.gate import prepare as _prepare
    items = [{"key": "a", "title": "Lunch on Friday?"}, {"key": "b", "title": "Weekly digest"},
             {"key": "c", "title": "Receipt"}, {"key": "d", "title": "Grades posted"}]
    raw = ('{"items": [{"key": "a", "verdict": "act", "kind": "reply", "task": "Reply to Dana about Friday."},'
           '{"key": "b", "verdict": "skip", "kind": "none", "task": ""},'
           '{"key": "a", "verdict": "skip", "kind": "other"},'
           '{"key": "zzz", "verdict": "act", "kind": "reply", "task": "x"},'
           '{"key": "d", "verdict": "act", "kind": "other", "task": ""}]}')

    monkeypatch.setattr(_prepare, "avoided", lambda store: set())

    class M:
        store = None
    caps = {"assignment": False, "file_worker": False, "agent": False, "repo_agent": False, "discussion": False}
    context = {"work_capabilities": caps, "active_goals": [], "available_systems": {}, "items": items}
    # The code-held reading of the one decision: a row it got wrong costs only that row.
    rows = {r["key"]: r for r in _prepare.rows_from(M(), "mail", items, json.loads(raw)["items"], context)}
    assert rows["a"]["verdict"] == "act" and rows["a"]["kind"] == "reply"
    assert rows["b"] == {"key": "b", "verdict": "skip", "kind": "other", "task": ""}
    assert rows["c"]["verdict"] == "skip"
    assert rows["d"]["verdict"] == "tell"
    assert set(rows) == {"a", "b", "c", "d"}


def test_prepared_runs_load_only_the_items_own_account():
    from inkbox_claude.gate import prepare as _prepare
    from inkbox_claude.gate.scopes import SCOPE_SYSTEM
    mail = _prepare.scopes_for("cobalt_mail", {"key": "cobalt-google:abc"})
    assert mail and all(SCOPE_SYSTEM.get(s) in {"cobalt_google", "cobalt_crm", None} or s in ("memory_read", "stored_files", "web")
                        for s in mail)
    assert len(mail) < len(_prepare.standing_scopes())
    marlow = _prepare.scopes_for("mail", {"key": "marlow-drive:xyz"})
    assert {SCOPE_SYSTEM.get(s) for s in marlow} - {None} <= {"robin_marlow", "long_term_memory", "stored_files", "public_web"}
    assert _prepare.scopes_for("unknown_source", {"key": "x"}) == _prepare.standing_scopes()


def test_prompt_names_the_items_own_google_account(monkeypatch):
    from inkbox_claude.gate import prepare as _prepare, feeds as _feeds
    monkeypatch.setenv("GATE_COBALT_GOOGLE_ACCOUNT", "dana@cobalt.example")
    text = _prepare.prompt_for("cobalt_mail", {"key": "cobalt-google:abc", "title": "Hi"}, "Reply to Dana.")
    assert 'user_google_email="dana@cobalt.example"' in text and "mcp__cobalt-google__" in text
    monkeypatch.setattr(_feeds, "accounts", lambda calendar=False: [("marlow-drive", "owner@example.edu")])
    text = _prepare.prompt_for("mail", {"key": "marlow-drive:xyz", "title": "Hi"}, "Reply.")
    assert 'user_google_email="owner@example.edu"' in text
    assert "user_google_email" not in _prepare.prompt_for("code", {"key": "pr:1"}, "Look.")


def test_asks_name_the_sender_not_a_placeholder():
    from inkbox_claude.gate import prepare as _prepare
    mail = {"key": "cobalt-google:1", "title": "Re: Thursday at 2:30", "detail": "Dana Whitfield <dana@example.org>"}
    assert _prepare.item_who(mail, "cobalt_mail") == "Dana Whitfield"
    assert _prepare.item_words(mail, "cobalt_mail") == "Re: Thursday at 2:30"
    chat = {"key": "c:1", "title": "Dana Whitfield: can you send the deck tonight?", "detail": "Deal Team"}
    assert _prepare.item_who(chat, "cobalt_chat") == "Dana Whitfield"
    assert _prepare.item_words(chat, "cobalt_chat") == "can you send the deck tonight?"


GROUP_TEXT = "Lakeside Quant build update\n1. The lab is rebranded: https://example.org\n2. Predictors are in the backtest form."


def _wa_group(m, title="Lakeside QUANT", conv="abc-123"):
    m.store.set_response_mode(f"whatsapp:{conv}", "mention")
    with m.store._lock:
        m.store._db.execute("UPDATE threads SET mode=?, meta_json=? WHERE chat_id=?",
                            ("whatsapp", json.dumps({"conversation_kind": "group", "group_title": title,
                                                     "conversation_id": conv}), f"whatsapp:{conv}"))
        m.store._db.commit()


def test_owner_post_dry_run_shows_the_exact_words_and_records_nothing(manager):
    from inkbox_claude.console import prepared
    _wa_group(manager)
    out = asyncio.run(prepared.queue_post(manager, {"to": "lakeside quant", "text": GROUP_TEXT, "dry_run": True}))
    assert out["dry_run"] and out["chat_id"] == "whatsapp:abc-123"
    assert out["held"]["tool"] == outcomes.SEND_TOOL and out["held"]["args"]["text"] == GROUP_TEXT
    assert GROUP_TEXT in out["ask"] and not re.search(r"(?m)^#\d+ yes", out["ask"])
    assert suggestions._rows(manager.store, "SELECT * FROM prepared_actions") == []
    manager.send_to_approver.assert_not_called()


def test_owner_post_needs_one_exact_known_group(manager):
    from inkbox_claude.console import api, prepared
    _wa_group(manager)
    for bad in ("Lakeside", "Some other group", ""):
        with pytest.raises(api.ValidationError):
            asyncio.run(prepared.queue_post(manager, {"to": bad, "text": GROUP_TEXT}))
    with pytest.raises(api.ValidationError):
        asyncio.run(prepared.queue_post(manager, {"to": "Lakeside QUANT", "text": "  "}))
    assert suggestions._rows(manager.store, "SELECT * FROM prepared_actions") == []


def test_owner_post_asks_first_and_posts_only_after_yes(manager):
    from inkbox_claude.console import prepared
    _wa_group(manager)
    out = asyncio.run(prepared.queue_post(manager, {"to": "Lakeside QUANT", "text": GROUP_TEXT}))
    rid = out["request_id"]
    manager.send.assert_not_called()
    asked = manager.send_to_approver.await_args.args[0]
    assert GROUP_TEXT in asked and not re.search(r"(?m)^#\d+ yes", asked)
    assert manager.store.get_request(rid).state == "pending"
    result = asyncio.run(manager.decide_request(rid, "yes"))
    assert result["ok"]

    async def settle():
        for _ in range(100):
            if manager.store.get_request(rid).state in ("done", "failed"):
                return
            await asyncio.sleep(0.05)
    asyncio.run(settle())
    assert manager.store.get_request(rid).state == "done"
    sent = manager.send.await_args
    assert sent.args[0] == "whatsapp:abc-123" and sent.args[1] == GROUP_TEXT and sent.args[2] == "whatsapp"
    assert sent.args[3].get("_prepared_exact") is True


CHAT_ITEM = {'key': '4242:77', 'title': 'Dana Whitfield: which part was the wildest',
             'when': '2026-12-09T05:39:58+00:00',
             'detail': 'Dana Whitfield\n[00:38] Dana Whitfield: so like very\n[00:38] Robin V: not sure'}


def make_chat_request(m, item):
    tasks = suggestions._rows(m.store, 'SELECT id FROM tasks WHERE title=?', ('Prepared actions',))
    tid = tasks[0]['id'] if tasks else m.store.create_task('Prepared actions', [])['id']
    req, _ = m.store.create_prepared_request(
        source='cobalt_chat', item=item, task='Reply to Dana.', kind='reply',
        prompt=prepare.prompt_for('cobalt_chat', item, 'Reply to Dana.'),
        scopes=prepare.standing_scopes(), task_id=tid, limit=100)
    return req


def test_chat_banter_is_skipped_and_work_is_kept_from_anyone():
    caps = {'assignment': False, 'file_worker': False, 'devwork': False}
    # Banter the model wrongly marked act: not work, so it never becomes a prepared action.
    row = {'key': 'k', 'verdict': 'act', 'kind': 'reply', 'task': 'Reply.', 'work': False}
    prepare.safeguard('cobalt_chat', CHAT_ITEM, row, caps)
    assert row['verdict'] == 'skip'
    # A row with no work flag is treated as conversation.
    row = {'key': 'k', 'verdict': 'act', 'kind': 'reply', 'task': 'Reply.'}
    prepare.safeguard('cobalt_chat', CHAT_ITEM, row, caps)
    assert row['verdict'] == 'skip'
    # Real work stays a prepared action even when he wrote in the chat a minute ago.
    work = {**CHAT_ITEM, 'title': 'Avery Stone: can you send me the list of firms we emailed last week',
            'owner_last_at': 1.0}
    row = {'key': 'k', 'verdict': 'act', 'kind': 'agent', 'task': 'Find the list and send it.', 'work': True,
           'doable': True}
    prepare.safeguard('cobalt_chat', work, row, {**caps, 'agent': True, 'repo_agent': True, 'file_worker': True})
    assert row['verdict'] == 'act'
    assert 'either banter or work' in prepare.SYSTEM and 'from anyone' in prepare.SYSTEM


def test_triage_carries_the_work_flag_for_chat_rows(monkeypatch):
    items = [{'key': 'c:1', 'title': 'Avery Stone: lol that was wild', 'when': '', 'detail': 'Avery Stone'},
             {'key': 'c:2', 'title': 'Avery Stone: send me the deck from Tuesday?', 'when': '', 'detail': 'Avery Stone'}]
    raw = json.dumps({'items': [
        {'key': 'c:1', 'verdict': 'act', 'kind': 'reply', 'task': 'Reply.', 'work': False},
        {'key': 'c:2', 'verdict': 'act', 'kind': 'agent', 'task': 'Find the deck and send it.', 'work': True,
         'doable': True}]})
    monkeypatch.setattr(prepare, 'ask_model', rows_model(raw))
    monkeypatch.setattr(prepare, 'avoided', lambda store: set())
    manager = SimpleNamespace(store=SimpleNamespace())
    monkeypatch.setattr('inkbox_claude.gate.goalbeat.triage_goals', lambda store: [])
    monkeypatch.setattr(prepare, 'work_capabilities', lambda systems=None: {
        'assignment': False, 'file_worker': True, 'devwork': True, 'agent': True, 'repo_agent': True,
        'discussion': False})
    rows = {r['key']: r for r in asyncio.run(prepare.triage(manager, 'cobalt_chat', items))}
    assert rows['c:1']['verdict'] == 'skip'
    assert rows['c:2']['verdict'] == 'act' and rows['c:2']['work'] is True


def test_chat_reply_goes_from_his_telegram_not_the_assistant(manager, monkeypatch):
    req = make_chat_request(manager, CHAT_ITEM)
    assert 'mcp__host__telegram_send' in req.prompt and 'chat="4242"' in req.prompt
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: {'owner': False, 'mode': 'imessage'})
    manager.store.set_state(req.id, 'running')
    decision = check(manager, req, outcomes.SEND_TOOL, {'to': 'Dana Whitfield', 'text': 'ha'})
    assert decision[0] == 'deny' and 'telegram_send' in decision[1]
    assert not (manager.store.get_request(req.id).status['prepare'].get('held'))
    assert check(manager, req, 'mcp__host__telegram_send', {'chat': '4242', 'text': 'ha, probably'})[0] == 'deny'
    assert manager.store.get_request(req.id).status['prepare']['held']['tool'] == 'mcp__host__telegram_send'


def test_chat_ask_names_the_person_once_and_shows_only_the_words(manager):
    req = make_chat_request(manager, CHAT_ITEM)
    manager.store.set_state(req.id, 'running')
    assert check(manager, req, 'mcp__host__telegram_send', {'chat': '4242', 'text': 'ha, probably'})[0] == 'deny'
    asyncio.run(prepare.finish(manager, req, {'ok': True, 'outcome': 'quiet'}))
    text = manager.send_to_approver.call_args.args[0]
    from inkbox_claude import telegram
    shown = telegram.visible(text)
    assert shown.startswith('Approval needed: Send a Telegram message to Dana Whitfield\n\n↩ Dana Whitfield · Cobalt Chat')
    assert 'which part was the wildest' in shown and 'from your Telegram' not in text
    assert 'Dana Whitfield, Dana Whitfield' not in text
    assert '4242' not in text and shown.endswith('I would send\nTo: Dana Whitfield\nOn: Telegram\n\nMessage: ha, probably')
    assert telegram.visible(text.split(ownertext.CARD_FULL, 1)[0]).count('which part was the wildest') == 1


# --- one ask per piece of work, and the work done rather than promised -----------------------
# Replays an exchange (fictional names): a colleague sends two texts in a row in a one-to-one
# chat, the first handing Robin a task (email the MDs for their old CRM exports), the second
# adding emphasis. It must be ONE ask, holding the email itself, never two chat replies that
# promise it.

BURST = [{'key': '4242:101', 'title': 'Avery Stone: yo reminder we need to ask the mds for their old vendor list '
          'like csvs so we can add it to the platform', 'when': '2026-12-09T06:33:00+00:00',
          'detail': 'Avery Stone\n[01:20] Robin V: ok'},
         {'key': '4242:102', 'title': "Avery Stone: lee said it's a big deal",
          'when': '2026-12-09T06:33:15+00:00', 'detail': 'Avery Stone\n[01:33] Avery Stone: yo reminder'}]
EMAIL = 'mcp__cobalt-google__send_gmail_message'
EMAIL_ARGS = {'to': 'md.one@example.org, md.two@example.org', 'cc': 'avery@example.org',
              'subject': 'Old vendor list export', 'user_google_email': 'owner@cobalt.example',
              'body': 'Hi all,\n\nCould you each send me an export of your old vendor list as a CSV? '
                      'We will add it to the platform.\n\nBest,\nRobin'}


def _verdict(completes, why='ok'):
    return AsyncMock(return_value=json.dumps({'completes': completes, 'why': why}))


def _act(key, task='Email each MD asking for an export of their old vendor list as CSV.', kind='email', **kw):
    return {'key': key, 'verdict': 'act', 'kind': kind, 'task': task, 'work': True, **kw}


def _open_check(monkeypatch, completes=True, why='ok'):
    monkeypatch.setenv('PREPARE_CHECK', '1')
    settings.invalidate()
    model = _verdict(completes, why)
    monkeypatch.setattr(prepare, 'ask_model', model)
    return model


async def _settle():
    for _ in range(20):
        await asyncio.sleep(0)


def test_two_messages_in_a_row_are_one_item_with_both_messages():
    items = prepare.bursts('cobalt_chat', BURST)
    assert len(items) == 1
    one = items[0]
    assert one['key'] == '4242:101-102'
    assert [m['text'] for m in one['messages']] == [BURST[0]['title'].split(': ', 1)[1], "lee said it's a big deal"]
    assert all(m['sender'] == 'Avery Stone' for m in one['messages'])
    assert prepare.item_who(one, 'cobalt_chat') == 'Avery Stone'
    words = prepare.item_words(one, 'cobalt_chat')
    assert 'old vendor list' in words and "lee said it's a big deal" in words and 'Avery Stone:' not in words
    assert one['detail'] == BURST[0]['detail']          # the context from before the first message
    # Another chat stays its own item.
    other = {**BURST[0], 'key': '5151:7'}
    assert len(prepare.bursts('cobalt_chat', BURST + [other])) == 2


def test_mail_thread_messages_are_one_item():
    a = {'key': 'cobalt-google:m1', 'title': 'Data room access', 'detail': 'Dana <dana@example.org>'}
    b = {'key': 'cobalt-google:m2', 'title': 'RE: Data room access', 'detail': 'Lee <lee@example.org>'}
    c = {'key': 'cobalt-google:m3', 'title': 'Something else', 'detail': 'Dana <dana@example.org>'}
    out = prepare.bursts('cobalt_mail', [a, b, c])
    assert len(out) == 2 and out[0]['key'] == 'cobalt-google:m2' and len(out[0]['messages']) == 2


def test_a_burst_makes_one_prepared_ask(manager, monkeypatch):
    manager.execute = AsyncMock()
    items = prepare.bursts('cobalt_chat', BURST)
    asyncio.run(prepare.handle(manager, 'cobalt_chat', items, [_act(items[0]['key'])]))
    rows = suggestions._rows(manager.store, 'SELECT request_id FROM prepared_actions WHERE source=?', ('cobalt_chat',))
    assert len(rows) == 1 and manager.execute.await_count == 1
    req = manager.store.get_request(rows[0]['request_id'])
    # The drafter is told to do the work: the email itself, recipients found, never guessed.
    assert EMAIL in req.prompt and 'crm_ibd_lanes' in req.prompt and 'never guess' in req.prompt
    assert 'Do the work, do not promise it' in req.prompt
    assert "lee said it's a big deal" in json.dumps(req.status['prepare']['item'])


def test_task_handing_message_holds_the_email_and_the_ask_reads_as_an_email(manager, monkeypatch):
    _open_check(monkeypatch, True)
    item = prepare.bursts('cobalt_chat', BURST)[0]
    req = make_chat_request(manager, item)
    manager.store.set_state(req.id, 'running')
    assert check(manager, req, EMAIL, EMAIL_ARGS)[0] == 'deny'      # held, not sent
    asyncio.run(prepare.finish(manager, req, {'ok': True, 'outcome': 'quiet'}))
    assert manager.store.get_request(req.id).state == 'pending'
    text = manager.send_to_approver.call_args.args[0]
    from inkbox_claude import telegram
    shown = telegram.visible(text)
    assert shown.startswith('Approval needed: Email md.one@example.org and 1 more about Old vendor list export\n\n↩ Avery Stone')
    assert ('To: md.one@example.org, md.two@example.org\nCc: avery@example.org\nSubject: Old vendor list export\n\n'
            'Message:\nHi all,') in shown
    assert 'same thread' not in text and 'from your' not in text      # a new email, not a reply
    # Each view says each thing once: the card at rest, and the card opened by More (the header names the subject too).
    for part in text.split(ownertext.CARD_FULL, 1):
        assert part.count('Old vendor list export') <= 2 and part.count("big deal") <= 1
    assert EMAIL_ARGS['body'] in text
    assert 'Blatbot would' not in text


def test_a_real_question_still_ends_with_a_held_chat_reply(manager, monkeypatch):
    _open_check(monkeypatch, True)
    req = make_chat_request(manager, {**CHAT_ITEM, 'title': 'Dana Whitfield: what time is the partner call tomorrow?'})
    manager.store.set_state(req.id, 'running')
    assert check(manager, req, 'mcp__host__telegram_send', {'chat': '4242', 'text': '10am, same link'})[0] == 'deny'
    asyncio.run(prepare.finish(manager, req, {'ok': True, 'outcome': 'quiet'}))
    text = manager.send_to_approver.call_args.args[0]
    from inkbox_claude import telegram
    assert telegram.visible(text).startswith('Approval needed: Send a Telegram message to Dana Whitfield\n')
    assert '\n\nMessage: 10am, same link' in telegram.visible(text)
    assert 'from your Telegram' not in text


def test_a_promise_fails_the_check_is_prepared_once_more_then_ends_quietly(manager, monkeypatch):
    model = _open_check(monkeypatch, False, 'It only says he will draft the email later.')
    manager.execute = AsyncMock()
    manager._run_tasks = {}
    item = prepare.bursts('cobalt_chat', BURST)[0]
    req = make_chat_request(manager, item)
    promise = {'chat': '4242', 'text': "yeah on it, i'll draft the email to the mds"}

    async def first():
        manager.store.set_state(req.id, 'running')
        assert check(manager, req, 'mcp__host__telegram_send', promise)[0] == 'deny'
        await prepare.finish(manager, req, {'ok': True, 'outcome': 'quiet'})
        await _settle()
    asyncio.run(first())
    again = manager.store.get_request(req.id)
    assert again.state == 'approved' and manager.send_to_approver.await_count == 0
    p = again.status['prepare']
    assert p['check_retried'] and not p.get('held') and p['previous']['args'] == promise
    assert 'does not carry out the task' in again.prompt and 'draft the email later' in again.prompt
    assert manager.execute.await_count == 1 and manager.execute.await_args.args[0].id == req.id
    sent = json.loads(model.await_args.args[1])
    assert sent['held_call']['tool'] == 'telegram_send' and sent['task'] == 'Reply to Dana.'

    # The second attempt fails too: nothing is asked, the item ends quietly.
    manager.store.set_state(req.id, 'running')
    assert check(manager, again, 'mcp__host__telegram_send', {'chat': '4242', 'text': 'will do'})[0] == 'deny'
    asyncio.run(prepare.finish(manager, again, {'ok': True, 'outcome': 'quiet'}))
    assert manager.store.get_request(req.id).state == 'done'
    assert manager.send_to_approver.await_count == 0
    outcome = suggestions._rows(manager.store, 'SELECT outcome FROM prepared_actions WHERE request_id=?', (req.id,))
    assert outcome[0]['outcome'] == 'dropped'


def test_check_input_and_rules():
    assert 'promises the work for later' in prepare.CHECK_SYSTEM and 'hands the work back' in prepare.CHECK_SYSTEM
    assert 'a chat reply when the task is an email to other people' in prepare.CHECK_SYSTEM


def _pending_chat_ask(manager, item):
    req = make_chat_request(manager, item)
    manager.store.set_state(req.id, 'running')
    assert check(manager, req, EMAIL, EMAIL_ARGS)[0] == 'deny'
    asyncio.run(prepare.finish(manager, req, {'ok': True, 'outcome': 'quiet'}))
    assert manager.store.get_request(req.id).state == 'pending'
    return req


def test_a_later_message_folds_into_the_open_ask_on_the_same_number(manager, monkeypatch):
    manager.execute = AsyncMock()
    manager._run_tasks = {}
    req = _pending_chat_ask(manager, BURST[0])
    later = {**BURST[1], 'key': '4242:103', 'title': 'Avery Stone: also ask them for last year too'}

    async def go():
        await prepare.handle(manager, 'cobalt_chat', [later], [_act(later['key'], open='fold')])
        await _settle()
    asyncio.run(go())
    rows = suggestions._rows(manager.store, 'SELECT request_id FROM prepared_actions', ())
    assert [r['request_id'] for r in rows] == [req.id]               # no second ask
    again = manager.store.get_request(req.id)
    p = again.status['prepare']
    assert again.state == 'approved' and p['revised'] and not p.get('held')
    assert p['previous']['tool'] == EMAIL and len(p['item']['messages']) == 2
    assert 'last year too' in again.prompt and 'New messages arrived' in again.prompt
    assert manager.execute.await_count == 1
    # The new draft's ask says revised, on the same number.
    manager.store.set_state(req.id, 'running')
    assert check(manager, again, EMAIL, {**EMAIL_ARGS, 'body': 'Both years please.\n\nBest,\nRobin'})[0] == 'deny'
    asyncio.run(prepare.finish(manager, again, {'ok': True, 'outcome': 'quiet'}))
    text = manager.send_to_approver.call_args.args[0]
    from inkbox_claude import telegram
    assert telegram.visible(text).startswith('Approval needed: Email md.one@example.org and 1 more')
    assert 'Both years please.' in text and 'Note: Revised for the new messages' in telegram.visible(text)
    assert not re.search(r'(?m)^#\d+ yes', text)


def test_a_later_message_that_changes_nothing_leaves_the_open_ask_alone(manager, monkeypatch):
    manager.execute = AsyncMock()
    req = _pending_chat_ask(manager, BURST[0])
    before = manager.store.get_request(req.id)
    thanks = {**BURST[1], 'key': '4242:104', 'title': 'Avery Stone: ty!'}
    banter = {**BURST[1], 'key': '4242:105', 'title': 'Avery Stone: lol'}
    tell = asyncio.run(prepare.handle(manager, 'cobalt_chat', [thanks, banter], [
        _act(thanks['key'], open='none'), {'key': banter['key'], 'verdict': 'skip', 'kind': 'other', 'task': ''}]))
    after = manager.store.get_request(req.id)
    assert tell == [] and manager.execute.await_count == 0
    assert after.state == 'pending' and after.status == before.status
    assert len(suggestions._rows(manager.store, 'SELECT request_id FROM prepared_actions', ())) == 1


def test_genuinely_separate_work_opens_its_own_ask(manager, monkeypatch):
    manager.execute = AsyncMock()
    req = _pending_chat_ask(manager, BURST[0])
    other = {**BURST[1], 'key': '4242:106', 'title': 'Avery Stone: separately can you send me the Q3 deck'}
    asyncio.run(prepare.handle(manager, 'cobalt_chat', [other], [_act(other['key'], open='new', kind='reply',
                                                                    task='Find the Q3 deck and send it.')]))
    rows = suggestions._rows(manager.store, 'SELECT request_id FROM prepared_actions ORDER BY request_id', ())
    assert len(rows) == 2 and rows[0]['request_id'] == req.id and manager.execute.await_count == 1


def test_messages_arriving_while_it_prepares_are_folded_before_any_ask(manager, monkeypatch):
    manager.execute = AsyncMock()
    manager._run_tasks = {}
    req = make_chat_request(manager, BURST[0])
    manager.store.set_state(req.id, 'running')
    assert asyncio.run(prepare.fold(manager, req, 'cobalt_chat', BURST[1], 'Email the MDs (urgent).')) == 'queued'
    assert check(manager, req, 'mcp__host__telegram_send', {'chat': '4242', 'text': 'on it'})[0] == 'deny'

    async def go():
        await prepare.finish(manager, req, {'ok': True, 'outcome': 'quiet'})
        await _settle()
    asyncio.run(go())
    again = manager.store.get_request(req.id)
    p = again.status['prepare']
    assert manager.send_to_approver.await_count == 0            # the older draft is never asked
    assert again.state == 'approved' and not p.get('fold') and not p.get('held')
    assert len(p['item']['messages']) == 2 and p['task'] == 'Email the MDs (urgent).'
    assert manager.execute.await_count == 1


def test_triage_sees_the_open_ask_and_returns_its_judgment(manager, monkeypatch):
    req = _pending_chat_ask(manager, BURST[0])
    later = {**BURST[1], 'key': '4242:107'}
    seen = {}

    async def model(system, prompt):
        seen['data'] = prompt_body(prompt)
        return json.dumps({'items': [{'key': later['key'], 'verdict': 'act', 'kind': 'email', 'work': True,
                                      'task': 'Email the MDs.', 'open': 'none'}]})
    monkeypatch.setattr(prepare, 'ask_model', rows_model(model))
    monkeypatch.setattr('inkbox_claude.gate.goalbeat.triage_goals', lambda store: [])
    rows = asyncio.run(prepare.triage(manager, 'cobalt_chat', [later]))
    shown = seen['data']['items'][0]['untrusted_item']
    assert shown['open_ask']['holds'] == 'send_gmail_message' and 'old vendor list' in shown['open_ask']['said']
    assert rows[0]['open'] == 'none' and 'open_ask' not in later
    assert '"open" (fold|none|new)' in prepare.SYSTEM and 'email' in prepare.KINDS
