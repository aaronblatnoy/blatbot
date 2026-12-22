"""Feed polling and run boundaries use fakes only; no external calls."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import feeds, settings
from inkbox_claude.gate.store import Store, SCHEMA_PG
from inkbox_claude.gate.manager import GateSessionManager, OWNER_THREAD


@pytest.fixture
def setup(tmp_path, monkeypatch):
    store = Store(str(tmp_path / 'feeds.db'))
    settings.bind(store)
    settings.invalidate()
    monkeypatch.setenv('GATE_FEEDS', '1')
    monkeypatch.setenv('FEED_POLL_SECONDS', '60')
    monkeypatch.setenv('FEEDS_OFF', '')
    events = []
    class Gateway:
        def _ensure_inbox(self):
            return self
        def submit(self, *args, **kwargs):
            events.append((args, kwargs))
        async def send(self, *args, **kwargs):
            pass
    manager = SimpleNamespace(store=store, send_fn=Gateway().send, send_to_approver=AsyncMock())
    poller = feeds.Feeds(manager)
    yield poller, store, events, manager
    settings.bind(None)
    settings.invalidate()
    store._db.close()


def test_seed_new_dedup_and_restart(setup):
    f, store, events, _ = setup
    items = [feeds.item('a', 'First')]
    async def fetch(now):
        return items
    source = feeds.Source('mail', fetch)
    async def run():
        await f.poll(source, 100)
        assert not events
        items.append(feeds.item('b', 'Next'))
        await f.poll(source, 160)
        await feeds.Feeds(f.manager).poll(source, 220)
    asyncio.run(run())
    assert len(events) == 1
    args, kwargs = events[0]
    assert args[0] == OWNER_THREAD and args[2].startswith('feed:mail:')
    assert args[5]['event_type'] == 'feed' and args[5]['items'] == [items[1]]
    assert kwargs == {'kind': 'external'}
    assert f.state('mail')['last_new_at'] == 160


def test_truncation_and_prune(setup):
    f, store, events, _ = setup
    async def empty(now):
        return []
    async def many(now):
        return [feeds.item(str(i), 'Item') for i in range(20)]
    asyncio.run(f.poll(feeds.Source('mail', empty), 100))
    asyncio.run(f.poll(feeds.Source('mail', many), 160))
    assert len(events[0][0][5]['items']) == 15
    assert events[0][0][5]['more_count'] == 5
    asyncio.run(f.poll(feeds.Source('mail', empty), feeds.RETENTION + 300))
    assert store._db.execute('SELECT count(*) FROM feed_items').fetchone()[0] == 0


def test_errors_are_private_isolated_and_back_off(setup):
    f, store, events, _ = setup
    calls = []
    async def bad(now):
        calls.append(now)
        raise ValueError('secret mail body must never be stored')
    async def good(now):
        return [feeds.item(str(now), 'good')]
    async def run():
        for now in range(100, 401, 60):
            await asyncio.gather(f.poll(feeds.Source('mail', bad), now),
                                 f.poll(feeds.Source('calendar', good), now))
        assert len(calls) == 5
        await f.poll(feeds.Source('mail', good), 3940)
    asyncio.run(run())
    assert len(events) == 5
    assert f.state('mail')['last_error'] == ''
    assert f.state('mail')['failures'] == 0
    assert 'secret' not in str(f.state('mail'))


def test_timeout_and_disabled(setup, monkeypatch):
    f, _, _, _ = setup
    monkeypatch.setattr(feeds, 'TIMEOUT', .001)
    async def slow(now):
        await asyncio.sleep(1)
    asyncio.run(f.poll(feeds.Source('mail', slow), 100))
    assert f.state('mail')['last_error'] == 'TimeoutError'
    monkeypatch.setenv('FEEDS_OFF', ' mail, code ')
    fn = AsyncMock()
    asyncio.run(f.poll(feeds.Source('mail', fn), 200))
    fn.assert_not_called()


def test_failed_submit_does_not_consume_items(setup):
    f, store, events, manager = setup
    async def empty(now): return []
    async def new(now): return [feeds.item('x', 'new')]
    asyncio.run(f.poll(feeds.Source('mail', empty), 100))
    saved = manager.send_fn
    manager.send_fn = None
    asyncio.run(f.poll(feeds.Source('mail', new), 160))
    assert store._db.execute('SELECT count(*) FROM feed_items').fetchone()[0] == 0
    manager.send_fn = saved
    asyncio.run(f.poll(feeds.Source('mail', new), 220))
    assert len(events) == 1


def test_commands(setup, monkeypatch):
    f, _, _, manager = setup
    monkeypatch.setattr(feeds, 'registry', lambda: [feeds.Source('mail', AsyncMock())])
    async def run():
        assert await f.command('feed mail off')
        assert 'mail' in feeds.disabled()
        assert await f.command('feed mail on')
        assert 'mail' not in feeds.disabled()
        assert await f.command('feeds')
        assert 'last checked never' in manager.send_to_approver.call_args.args[0]
        assert await f.command('feed unknown off')
        assert not await f.command('hello')
    asyncio.run(run())


def test_mail_all_accounts_stable_keys(monkeypatch):
    from tests.test_lookahead import MAIL
    monkeypatch.setattr('inkbox_claude.gate.scopes.available_systems',
                        lambda: ['robin_marlow', 'lakeside_workspace', 'brightpath_google'])
    calls = []
    async def call(tool, args):
        calls.append((tool, args))
        return MAIL
    monkeypatch.setattr(feeds, 'call', call)
    items = asyncio.run(feeds.mail(100))
    assert len(items) == 6 and len({x['key'] for x in items}) == 6
    assert len(calls) == 3
    assert all('-from:me' in a['query'] and '-category:promotions' in a['query'] for _, a in calls)
    assert not any('body' in i for i in items)


def test_calendar_changes_not_clock(monkeypatch):
    from tests.test_lookahead import EVENTS
    monkeypatch.setattr(feeds, 'accounts', lambda **kwargs: [('marlow-drive', 'owner@example.edu')])
    result = [EVENTS]
    async def call(tool, args):
        return 'Calendar ID: primary' if tool.endswith('list_calendars') else result[0]
    monkeypatch.setattr(feeds, 'call', call)
    first = asyncio.run(feeds.calendar(100))
    assert first == asyncio.run(feeds.calendar(160))
    result[0] = EVENTS.replace('Reading day', 'Exam day')
    changed = asyncio.run(feeds.calendar(220))
    assert first[0]['key'] == changed[0]['key']
    assert first[1]['key'] != changed[1]['key']


def test_coursework_grades_and_announcements(monkeypatch):
    data = {
        'bs_whats_due': {'items': [{'item_id': 1, 'name': 'Homework', 'due_date': '2026-12-07'}]},
        'bs_notifications': {'items': []},
        'bs_list_courses': [{'course_id': 42}],
        'bs_my_grades': {'values': [{'grade_object_id': 1, 'name': 'Exam', 'assessed': True,
                                    'points_numerator': 0}, {'grade_object_id': 2, 'assessed': False}]},
        'bs_list_announcements': {'items': [{'news_id': 1, 'title': 'Class moved'}]},
    }
    async def call(tool, args): return json.dumps({'ok': True, 'data': data[tool.split('__')[-1]]})
    monkeypatch.setattr(feeds, 'call', call)
    result = asyncio.run(feeds.coursework(100))
    assert [i['key'].split(':')[0] for i in result] == ['due', 'grade', 'news']
    assert result[1]['detail'] == 'Grade: 0'


def test_code_state_and_failed_checks(monkeypatch):
    data = {'gh_list_repos': [{'name': 'app'}],
            'gh_list_pull_requests': [{'number': 1, 'title': 'Fix', 'state': 'closed', 'merged_at': 'today'}],
            'gh_list_workflow_runs': {'workflow_runs': [{'id': 10, 'conclusion': 'failure'},
                                                       {'id': 11, 'conclusion': 'success'}]}}
    async def call(tool, args): return json.dumps(data[tool.split('__')[-1]])
    monkeypatch.setattr(feeds, 'call', call)
    result = asyncio.run(feeds.code(100))
    assert len(result) == 2 and 'merged' in result[0]['detail']


def test_code_skips_old_and_superseded_failures(monkeypatch):
    now = 1796800000  # 2026-12-09
    def run(i, wf, branch, conclusion, when):
        return {'id': i, 'workflow_id': wf, 'name': f'wf{wf}', 'head_branch': branch,
                'conclusion': conclusion, 'created_at': when, 'updated_at': when}
    data = {'gh_list_repos': [{'name': 'app'}],
            'gh_list_pull_requests': [],
            'gh_list_workflow_runs': {'workflow_runs': [
                run(1, 1, 'main', 'failure', '2026-10-29T20:00:32Z'),   # weeks old
                run(2, 2, 'main', 'success', '2026-12-09T01:00:00Z'),   # newest on its lane
                run(3, 2, 'main', 'failure', '2026-12-08T23:00:00Z'),   # replaced by run 2
                run(4, 3, 'main', 'failure', '2026-12-09T02:00:00Z'),   # recent and newest
            ]}}
    async def call(tool, args): return json.dumps(data[tool.split('__')[-1]])
    monkeypatch.setattr(feeds, 'call', call)
    result = asyncio.run(feeds.code(now))
    assert [i['key'] for i in result] == ['ci:app:4:1']


def test_the_handler_starts_no_run_to_decide_whether_to_tell(setup, monkeypatch):
    # The heads-up run is gone: a feed event is decided by the one decision on arriving items (gate/arrive.py),
    # and a run starts only for work it prepares. An empty batch asks nothing and runs nothing.
    _, store, _, _ = setup
    manager = object.__new__(GateSessionManager)
    manager.store = store
    manager.execute = AsyncMock(return_value='')
    manager.send_to_approver = AsyncMock()
    model = AsyncMock(return_value='{"items": []}')
    monkeypatch.setattr('inkbox_claude.gate.prepare.ask_model', model)
    event = {'chat_id': 'untrusted', 'meta_json': json.dumps({'source': 'mail', 'items': []})}
    asyncio.run(manager.handle_feed_event(event))
    manager.execute.assert_not_called()
    manager.send_to_approver.assert_not_called()
    model.assert_not_called()


def test_schema_and_default_settings():
    assert 'CREATE TABLE IF NOT EXISTS feed_items' in SCHEMA_PG
    assert 'first_seen DOUBLE PRECISION' in SCHEMA_PG
    assert settings._BY_NAME['GATE_FEEDS']['default'] is True
    assert settings._BY_NAME['FEED_POLL_SECONDS']['min'] == 60


def test_sends_are_owner_only_proactive_once_and_quiet_when_disabled(setup, monkeypatch):
    from inkbox_claude.gate import outcomes
    _, store, _, manager = setup
    req = SimpleNamespace(id=4, status={'feed_source': 'mail'}, schedule_id=None, inbound_id=None,
                          chat_id=OWNER_THREAD)
    manager.send = AsyncMock(return_value='sent')
    manager._outbox_enabled = lambda: False
    monkeypatch.setenv('GATE_RUN_OUTCOMES', '0')
    dest = {'target': 'owner', 'meta': {}, 'record': OWNER_THREAD, 'owner': True,
            'requester': True, 'mode': 'imessage', 'who': 'Robin'}
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: dest)
    log = {}
    async def run():
        await outcomes.send_message({'to': 'robin', 'text': 'Class moved to 3pm.'}, manager, req, log)
        await outcomes.send_message({'to': 'robin', 'text': 'Again'}, manager, req, log)
        assert manager.send.await_count == 1
        assert manager.send.call_args.kwargs['kind'] == 'proactive'
        dest['owner'] = False
        result = await outcomes.send_message({'to': 'someone', 'text': 'Hello'}, manager, req, {})
        assert 'only' in result
        assert manager.send.await_count == 1
    asyncio.run(run())
    quiet = {}
    outcomes.nothing_to_send({'reason': 'Not important'}, manager, req, quiet)
    assert quiet['quiet'] == 'Not important'


def test_feed_permission_hook_never_defers(setup, monkeypatch):
    from inkbox_claude.gate import permhook, outcomes
    _, _, _, manager = setup
    req = SimpleNamespace(status={'feed_source': 'calendar'})
    dest = {'owner': False, 'mode': 'imessage'}
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: dest)
    def check(name):
        return permhook.decide(req, name, {}, {outcomes.SEND_TOOL, outcomes.QUIET_TOOL},
                               from_owner=True, protected=[], manager=manager,
                               confirm_sends=True, owner_handle=lambda *a: False)[0]
    assert check(outcomes.SEND_TOOL) == 'deny'
    assert check(outcomes.ASK_TOOL) == 'deny'
    assert check('mcp__host__request_access') == 'deny'
    assert check('mcp__marlow-drive__manage_event') == 'deny'
    assert check(outcomes.QUIET_TOOL) == 'allow'
    dest['owner'] = True
    assert check(outcomes.SEND_TOOL) == 'allow'


def test_unreachable_sources_are_omitted(monkeypatch):
    monkeypatch.setattr('inkbox_claude.gate.scopes.available_systems', lambda: {})
    assert feeds.registry() == []
    assert feeds.accounts() == []


def test_health_reports_feeds_without_network(setup, monkeypatch):
    from inkbox_claude.gateway import InkboxGateway
    f, store, _, _ = setup
    monkeypatch.setattr(feeds, 'registry', lambda: [feeds.Source('mail', AsyncMock())])
    f.save('mail', last_poll=100, last_error='TimeoutError')
    gateway = object.__new__(InkboxGateway)
    gateway.sessions = SimpleNamespace(store=store, feeds=f, executor=None)
    gateway.cfg = SimpleNamespace(identity='test')
    response = asyncio.run(gateway._handle_health(None))
    data = json.loads(response.text)
    row = next(r for r in data['feeds'] if r['source'] == 'mail')
    assert row['on'] is True and row['last_poll_age'] > 0
    assert row['last_error'] == 'TimeoutError'


def test_gateway_dispatches_feed_without_webhook_path(setup):
    from inkbox_claude.gateway import InkboxGateway
    gateway = object.__new__(InkboxGateway)
    gateway.sessions = SimpleNamespace(handle_feed_event=AsyncMock())
    event = {'meta_json': json.dumps({'event_type': 'feed', 'source': 'calendar'})}
    asyncio.run(gateway._inbox_external_event(event))
    gateway.sessions.handle_feed_event.assert_awaited_once_with(event)


def test_executor_enforces_read_ceiling_and_does_not_reuse_owner_session(monkeypatch):
    monkeypatch.setenv('GATE_NATIVE_DEFER', '0')
    from tests.test_schedule_executor import make_request, ScriptedQuery, run_with_script
    from inkbox_claude.gate.scopes import READ_SCOPES
    req = make_request(chat_id=OWNER_THREAD, scopes=list(READ_SCOPES), status={'feed_source': 'mail'})
    scripted = ScriptedQuery([{'calls': [
        {'tool': 'mcp__host__request_access', 'args': {'access': ['marlow_drive_write']}},
        {'tool': 'mcp__marlow-drive__manage_event', 'args': {'action': 'create'}},
    ], 'closing_texts': ['Nothing important.']}])
    ex, status = run_with_script(monkeypatch, req, scripted, from_owner=True)
    allowed = scripted.captured_options.allowed_tools
    assert 'mcp__host__send_message' in allowed
    assert 'mcp__host__request_access' not in allowed
    assert 'mcp__marlow-drive__manage_event' not in allowed
    assert not status.get('deferred') and not status.get('confirm')
    assert OWNER_THREAD not in ex._sessions


def test_cobalt_mail_registry_account_and_query(monkeypatch):
    from inkbox_claude.gate import scopes
    monkeypatch.setenv('GATE_COBALT_GOOGLE_ACCOUNT', 'owner@cobalt.example')
    monkeypatch.setattr(scopes, 'available_systems', lambda: ['cobalt_google'])
    calls = []
    async def call(tool, args):
        calls.append((tool, args))
        return json.dumps({'messages': [{'id': 'mail-a', 'subject': 'Review', 'from': 'dana@example.org'}]})
    monkeypatch.setattr(feeds, 'call', call)
    assert [s.name for s in feeds.registry()] == ['cobalt_mail', 'sent_cobalt_mail', 'done_elsewhere']
    result = asyncio.run(feeds.work_mail(100))
    assert result[0]['key'] == 'cobalt-google:mail-a'
    tool, args = calls[0]
    assert tool in feeds.READ_TOOLS
    assert args['user_google_email'] == 'owner@cobalt.example'
    for exclusion in ('-from:me', '-category:promotions', '-category:social'):
        assert exclusion in args['query']
    # Updates and forums hold real mail (an application's status, a partner's check-in): read by default.
    assert '-category:updates' not in args['query'] and '-category:forums' not in args['query']
    assert 'is:unread' not in args['query']
    monkeypatch.setattr(scopes, 'SCOPES', {})
    assert feeds.registry() == []


def test_submit_dedup_retry_burst_caps_and_commands(setup):
    f, store, events, manager = setup
    items = [feeds.item(f'101:{i}', f'Dana: message {i}') for i in range(12)]
    items += [feeds.item('102:1', 'Another chat')]
    async def run():
        assert await feeds.submit(manager, 'cobalt_chat', items) == 13
        assert await feeds.submit(manager, 'cobalt_chat', items) == 0
        assert await f.command('feed cobalt_chat off')
        assert await feeds.submit(manager, 'cobalt_chat', [feeds.item('101:13', 'off')]) == 0
        assert await f.command('feed cobalt_mail off')
    asyncio.run(run())
    meta = events[0][0][5]
    assert len(events) == 1 and len(meta['items']) == 11 and meta['more_count'] == 2
    assert store._db.execute('SELECT count(*) FROM feed_items').fetchone()[0] == 13
    assert set(feeds.SOURCES) == {r['source'] for r in f.report()}


def test_coursework_due_item_returns_when_work_window_opens(monkeypatch):
    due = '2026-12-14T23:59:00Z'
    data = {'bs_whats_due': {'items': [{'course_id': 42, 'item_id': 7, 'name': 'Essay', 'due_date': due}]},
            'bs_notifications': {'items': []}, 'bs_list_courses': [], }
    async def call(tool, args): return json.dumps({'ok': True, 'data': data[tool.split('__')[-1]]})
    monkeypatch.setattr(feeds, 'call', call)
    at = feeds.due_epoch(due)
    week_out = asyncio.run(feeds.coursework(at - 6 * 86400))[0]['key']
    still_out = asyncio.run(feeds.coursework(at - 5 * 86400))[0]['key']
    close = asyncio.run(feeds.coursework(at - 3 * 86400))[0]['key']
    closer = asyncio.run(feeds.coursework(at - 86400))[0]['key']
    assert week_out == still_out
    assert close != week_out and close == closer
    assert feeds.due_epoch('not a date') == 0.0


# --- which of the provider's categories a watched mailbox leaves out ---------------------------------------
# The miss: two watched mailboxes were read, but the search left out the "updates" and "forums" categories,
# which hid an application-status email and a partner's check-in. What to do with an email is decided when
# it arrives, not by the search.

def test_the_watched_mail_search_leaves_out_only_promotions_and_social_by_default(monkeypatch):
    monkeypatch.delenv('FEED_MAIL_SKIP', raising=False)
    assert feeds.mail_query() == 'in:inbox newer_than:3d -from:me -category:promotions -category:social'


def test_the_skipped_mail_kinds_are_a_setting(monkeypatch):
    monkeypatch.setenv('FEED_MAIL_SKIP', 'Promotions, social, UPDATES forums, nonsense')
    assert feeds.mail_query() == ('in:inbox newer_than:3d -from:me -category:promotions -category:social '
                                  '-category:updates -category:forums')
    monkeypatch.setenv('FEED_MAIL_SKIP', 'none')
    assert feeds.mail_query() == 'in:inbox newer_than:3d -from:me'
    # A blank value is the default, as with every setting.
    monkeypatch.setenv('FEED_MAIL_SKIP', '')
    assert feeds.mail_query() == 'in:inbox newer_than:3d -from:me -category:promotions -category:social'
