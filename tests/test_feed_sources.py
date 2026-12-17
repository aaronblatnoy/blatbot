"""Watched sources defined as data (gate/feedspecs.py): read-only by construction, seeded silently,
reported with their real state, and never polled where the connection is absent. Fakes only."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import accountledger
from inkbox_claude.gate import feeds, feedspecs, prepare, settings
from inkbox_claude.gate.store import Store

NOW = 1_800_000_000.0


@pytest.fixture
def setup(tmp_path, monkeypatch):
    store = Store(str(tmp_path / 'sources.db'))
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
    yield feeds.Feeds(manager), store, events
    settings.bind(None)
    settings.invalidate()
    store._db.close()


def test_every_spec_is_a_read_of_a_non_patient_non_dugout_connection():
    names = [s.name for s in feedspecs.SPECS]
    assert len(names) == len(set(names))
    assert not set(names) & set(feeds.LEGACY_SOURCES)
    for spec in feedspecs.SPECS:
        tool = f'mcp__{spec.server}__{spec.tool}'
        assert not feedspecs.WRITE_WORD.search(spec.tool), tool
        assert not prepare._CHANGE.search(spec.tool.replace('-', '_')), tool
        assert tool in feeds.READ_TOOLS
        assert not feedspecs.PATIENT.search(spec.server)
        assert 'dugout' not in spec.server
        assert spec.group in feedspecs.GROUPS
        assert spec.interval >= 300
    assert not set(feedspecs.NOT_SOURCES) & {s.server for s in feedspecs.SPECS}
    assert not any('dugout' in m.connection for m in feedspecs.LEGACY + feedspecs.CUSTOM)


def test_the_original_six_keep_their_names_and_order():
    assert feeds.SOURCES[:6] == ('mail', 'calendar', 'coursework', 'code', 'cobalt_mail', 'cobalt_chat')
    assert set(feeds.SOURCES) == {n for n, *_ in feedspecs.catalog()}


def test_a_write_or_patient_spec_is_never_available():
    spec = feedspecs.SPECS[0]
    servers = {spec.server: {}}
    assert feedspecs.spec_available(spec, set(spec.systems), servers)
    bad = feedspecs.Spec('x', 'X', 'Work', 'tasks', spec.server, 'crm_tasks_update')
    assert not feedspecs.spec_available(bad, set(), servers)
    sick = feedspecs.Spec('y', 'Y', 'Work', 'tasks', 'advancedmd', 'list_things')
    assert not feedspecs.spec_available(sick, set(), {'advancedmd': {}})


def test_absent_connection_is_not_set_up_and_never_polled(monkeypatch):
    from inkbox_claude.gate import scopes
    spec = feedspecs.by_name()['crm_tasks']
    monkeypatch.setattr(scopes, 'available_systems', lambda: list(spec.systems))
    monkeypatch.setattr(feeds, 'configured_servers', lambda: {})        # a bot with no connections
    assert 'crm_tasks' not in {s.name for s in feeds.registry()}
    monkeypatch.setattr(feeds, 'configured_servers', lambda: {spec.server: {'type': 'http'}})
    assert 'crm_tasks' in {s.name for s in feeds.registry()}
    monkeypatch.setattr(scopes, 'available_systems', lambda: [])        # its account unreachable
    assert 'crm_tasks' not in {s.name for s in feeds.registry()}


TASKS = {
    'recommended': [{'id': 1, 'title': 'Finish model', 'state': {'code': 'open', 'label': 'Open'},
                     'priority': {'code': 'urgent', 'label': 'Urgent'}, 'status': 'Recommended to you',
                     'workstream': {'name': 'Pipeline'}, 'posted_at': '2026-10-14T20:51:17Z',
                     'removed': False, 'done_at': None}],
    'held': [{'id': 2, 'title': 'Old one', 'state': {'code': 'open'}, 'removed': True},
             {'id': 3, 'title': 'Draft memo', 'state': {'code': 'open'}, 'removed': False, 'done_at': None}],
    'others_wait': [{'id': 1, 'title': 'Finish model', 'state': {'code': 'open', 'label': 'Open'},
                     'priority': {'code': 'urgent', 'label': 'Urgent'}, 'removed': False}],
    'posted_open': [{'id': 9, 'title': 'Posted by him', 'removed': False}],
    'counts': {}, 'truncated': False,
}


def test_crm_tasks_rows_become_keyed_items_and_a_change_is_new_again():
    spec = feedspecs.by_name()['crm_tasks']
    items = feedspecs.items_from(spec, json.dumps(TASKS), NOW)
    assert [i['title'] for i in items] == ['Finish model', 'Draft memo']     # removed and posted-only left out
    assert items[0]['key'].startswith('crm_tasks:1:')
    assert 'recommended' in items[0]['detail'] and 'Pipeline' in items[0]['detail']
    again = feedspecs.items_from(spec, json.dumps(TASKS), NOW + 900)
    assert [i['key'] for i in again] == [i['key'] for i in items]
    changed = json.loads(json.dumps(TASKS))
    changed['recommended'][0]['overdue'] = True
    assert feedspecs.items_from(spec, json.dumps(changed), NOW)[0]['key'] != items[0]['key']
    with pytest.raises(ValueError):
        feedspecs.items_from(spec, json.dumps({'error': 'no'}), NOW)
    with pytest.raises(ValueError):
        feedspecs.items_from(spec, json.dumps({'something': []}), NOW)


def test_fetcher_calls_only_the_read_tool(monkeypatch):
    spec = feedspecs.by_name()['crm_tasks']
    calls = []

    async def call(tool, args):
        calls.append((tool, args))
        return json.dumps(TASKS)
    monkeypatch.setattr(feeds, 'call', call)
    items = asyncio.run(feedspecs.fetcher(spec)(NOW))
    assert len(items) == 2 and calls == [('mcp__cobalt-crm__crm_tasks_mine', {'limit': 50})]


def test_first_poll_of_a_new_source_seeds_silently_then_reports_new(setup):
    f, store, events = setup
    rows = [feeds.item('crm_tasks:1:a', 'Finish model')]

    async def fetch(now):
        return list(rows)
    source = feeds.Source('crm_tasks', fetch, 900, min_interval=900)

    async def run():
        await f.poll(source, NOW)
        assert not events                       # what already existed asks nothing
        rows.append(feeds.item('crm_tasks:4:b', 'New task'))
        await f.poll(source, NOW + 120)         # its own interval is a floor over FEED_POLL_SECONDS
        assert not events
        await f.poll(source, NOW + 901)
    asyncio.run(run())
    assert len(events) == 1 and events[0][0][5]['items'] == [rows[1]]


def test_report_gives_every_source_its_real_state(setup, monkeypatch):
    f, store, events = setup
    monkeypatch.setattr(feeds, 'registry', lambda: [feeds.Source('mail', AsyncMock()),
                                                    feeds.Source('calendar', AsyncMock()),
                                                    feeds.Source('crm_tasks', AsyncMock())])
    monkeypatch.setenv('FEEDS_OFF', 'calendar')
    settings.invalidate()
    f.save('crm_tasks', last_poll=NOW, failures=2, last_error='TimeoutError')
    report = {r['source']: r for r in f.report()}
    assert set(report) == set(feeds.SOURCES)
    assert report['mail']['status'] == 'live'
    assert report['calendar']['status'] == 'off'
    assert report['crm_tasks']['status'] == 'failing' and report['crm_tasks']['group'] == 'Work'
    assert report['telegram']['status'] == 'not_set_up' and report['telegram']['icon'] == 'chat'


def test_telegram_reads_only_uncovered_chats_and_incoming_messages(monkeypatch):
    seen = {}

    class Reader:
        async def recent_chats(self, since, skip, exclude, bots=(), **kw):
            seen.update(since=since, skip=skip, exclude=exclude, bots=list(bots))
            return {'chats': [
                {'id': 501, 'title': 'Dana Whitfield', 'kind': 'dm', 'messages': [
                    {'id': 12, 'at': NOW - 60, 'sender_name': 'Dana Whitfield', 'text': 'can you send the deck?', 'out': False},
                    {'id': 13, 'at': NOW - 50, 'sender_name': 'Some Bot', 'text': 'automated', 'out': False, 'bot': True},
                    {'id': 11, 'at': NOW - 120, 'sender_name': 'Robin', 'text': 'sure thing', 'out': True},
                    {'id': 10, 'at': NOW - 9000, 'sender_name': 'Dana Whitfield', 'text': 'old', 'out': False}]},
                {'id': 777, 'title': 'Work team', 'kind': 'group', 'messages': [
                    {'id': 3, 'at': NOW - 30, 'sender_name': 'Lee', 'text': 'covered elsewhere', 'out': False}]},
                {'id': 888, 'title': 'Clinic front desk', 'kind': 'group', 'messages': [
                    {'id': 4, 'at': NOW - 30, 'sender_name': 'Lee', 'text': 'never read', 'out': False}]},
            ]}
    monkeypatch.setattr(accountledger, 'SubprocessReader', Reader)
    monkeypatch.setattr(accountledger, 'load_state', lambda: {'chats': {'777': {}}, 'event_cursors': {}})
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', '4242:not-a-real-token')
    items = asyncio.run(feedspecs.telegram(NOW))
    assert seen['skip'] == ['777'] and seen['since'] == NOW - feedspecs.CHAT_WINDOW
    assert seen['bots'] == [4242]
    assert [i['key'] for i in items] == ['501:12']
    assert items[0]['title'] == 'Dana Whitfield: can you send the deck?'
    assert items[0]['detail'].startswith('Dana Whitfield\n') and 'sure thing' in items[0]['detail']
    assert items[0]['owner_last_at'] == NOW - 120


def test_telegram_is_a_chat_source_set_up_only_with_the_ledger(monkeypatch):
    assert 'telegram' in prepare.CHAT_SOURCES and feedspecs.is_chat('telegram')
    monkeypatch.setattr(accountledger, 'enabled', lambda: False)
    assert not feedspecs.custom_available('telegram')
    monkeypatch.setattr(accountledger, 'enabled', lambda: True)
    assert feedspecs.custom_available('telegram')
    assert prepare.conversation('telegram', {'key': '501:12'}) == '501'


def test_prepared_runs_for_new_sources_load_only_their_accounts(monkeypatch):
    from inkbox_claude.gate import scopes
    picked = prepare.scopes_for('crm_tasks', {'key': 'crm_tasks:1:a'})
    assert picked and all(scopes.SCOPE_SYSTEM.get(s) in ('cobalt_crm', None) or s in prepare._ALWAYS_SCOPES
                          for s in picked)
    tg = prepare.scopes_for('telegram', {'key': '501:12'})
    assert 'telegram_write' in tg and not any(scopes.SCOPE_SYSTEM.get(s) == 'cobalt_google' for s in tg)


def test_chat_submit_caps_per_chat_for_new_chat_sources(setup):
    f, store, events = setup
    items = [feeds.item(f'501:{i}', f'Dana: message {i}') for i in range(12)]

    async def run():
        assert await feeds.submit(f.manager, 'telegram', items) == 12
    asyncio.run(run())
    meta = events[0][0][5]
    assert len(meta['items']) == 10 and meta['more_count'] == 2


# --- every connection is a source or says why not ------------------------------------------------

CONNECTIONS = (
    'analytics-admin analytics-mcp apollo auth0 aws-mcp brightspace browser-use comfy-cloud coolify '
    'coolify-cobalt coolify-orbit cobalt-desk cobalt-dugout cobalt-dugout-contoso cobalt-crm cobalt-google cobalt-operators '
    'cobaltiq crew-brain docusign dol dropbox github github-cobalt granola imessage linear brightpath-google '
    'brightpath-legal brightpath-mcp brightpath-uscis open-design pension-filings playwright quickbooks runpod '
    'lkba-admin marlow-drive supabase supabase-cobalt lakeside-admin lakeside-drive lakeside-instagram lakeside-linkedin '
    'treg vercel vercel-cobalt').split()


def test_every_connection_is_a_source_or_says_why_not():
    used = {s.server for s in feedspecs.SPECS}
    for m in feedspecs.LEGACY + feedspecs.CUSTOM:
        used |= {c.strip() for c in m.connection.split(',')}
    assert not used & set(feedspecs.NOT_SOURCES)
    missing = [c for c in CONNECTIONS if c not in used and c not in feedspecs.NOT_SOURCES]
    assert not missing
    assert all(feedspecs.NOT_SOURCES[c] for c in feedspecs.NOT_SOURCES)
    assert 'Dugout' in feedspecs.NOT_SOURCES['cobalt-dugout'] and 'Dugout' in feedspecs.NOT_SOURCES['cobalt-dugout-contoso']


GRANOLA = '''<pagination has_more="false" total_count="1" />
<upcoming_meetings count="1"><upcoming_meeting id="evt_1" title="Not yet" meeting_at="2026-12-10T18:15:00-05:00">
</upcoming_meeting></upcoming_meetings>
<meetings_data count="1"><meeting id="not_abc" title="Planning &amp; review" meeting_at="2026-12-08T10:00:00-05:00" created_at="x">
<summary>notes</summary></meeting></meetings_data>'''


def test_meeting_notes_come_from_xml_attributes_only_past_notes():
    spec = feedspecs.by_name()['meetings']
    items = feedspecs.items_from(spec, GRANOLA, NOW)
    assert [(i['key'], i['title']) for i in items] == [('meetings:not_abc', 'Planning & review')]
    assert feedspecs.render(spec.args, spec, NOW)['from_date'] == '2027-01-12'
    with pytest.raises(ValueError):
        feedspecs.items_from(spec, 'Error: not signed in', NOW)


def test_coolify_tolerates_trailing_commas_and_fails_when_it_cannot_look():
    spec = feedspecs.by_name()['coolify_issues']
    bad = '{"summary": {"total_issues": 0,}, "issues": [], "errors": ["servers: Failed to connect"]}'
    with pytest.raises(ValueError):
        feedspecs.items_from(spec, bad, NOW)
    ok = '{"summary": {"total_issues": 1,}, "issues": [{"uuid": "a1", "name": "api", "status": "exited"},], "errors": []}'
    items = feedspecs.items_from(spec, ok, NOW)
    assert items[0]['key'].startswith('coolify_issues:a1:') and 'exited' in items[0]['detail']


def test_empty_search_answers_are_no_rows_not_errors():
    spec = feedspecs.by_name()['github_reviews']
    assert feedspecs.items_from(spec, '{"total_count": 0, "incomplete_results": false}', NOW) == []
    with pytest.raises(ValueError):
        feedspecs.items_from(spec, '{"error": "bad credentials"}', NOW)


def test_filters_keep_only_what_waits_on_him():
    linear = feedspecs.by_name()['linear_issues']
    raw = json.dumps({'issues': [{'id': 'A-1', 'title': 'Open', 'statusType': 'unstarted', 'archivedAt': None},
                                 {'id': 'A-2', 'title': 'Done', 'statusType': 'completed'},
                                 {'id': 'A-3', 'title': 'Dropped', 'statusType': 'canceled'}]})
    assert [i['title'] for i in feedspecs.items_from(linear, raw, NOW)] == ['Open']
    pods = feedspecs.by_name()['runpod_pods']
    raw = json.dumps({'pods': [{'id': 'p1', 'name': 'train', 'desiredStatus': 'RUNNING'},
                               {'id': 'p2', 'name': 'idle', 'desiredStatus': 'EXITED'}]})
    assert [i['title'] for i in feedspecs.items_from(pods, raw, NOW)] == ['train']
    deploys = feedspecs.by_name()['work_deploys']
    raw = json.dumps({'deployments': [{'uid': 'd1', 'name': 'web', 'createdAt': (NOW - 3600) * 1000},
                                      {'uid': 'd2', 'name': 'old', 'createdAt': (NOW - 9 * 86400) * 1000}]})
    assert [i['title'] for i in feedspecs.items_from(deploys, raw, NOW)] == ['web']


MAC = """3 most recent chat(s)
- Dana Whitfield  [iMessage]  id=chat1  {recent}
  handle: +15550000000
  last: can you call me?
- Book club  [iMessage]  id=chat2  {recent}
  with: Lee, Sam
  last: Robin: see you there
- Old thread  [SMS]  id=chat3  {old}
  last: hello"""


def test_mac_messages_items_and_not_set_up(monkeypatch, setup):
    from datetime import datetime, timezone
    from inkbox_claude.gate import macmessages
    recent = datetime.fromtimestamp(NOW - 600, timezone.utc).isoformat(timespec='minutes')
    old = datetime.fromtimestamp(NOW - 86400, timezone.utc).isoformat(timespec='minutes')
    answer = {'ok': True, 'text': MAC.format(recent=recent, old=old)}
    monkeypatch.setattr(macmessages, 'request', lambda op, args, **kw: answer)
    monkeypatch.setattr(macmessages, 'owner_name', lambda: 'Robin')
    items = asyncio.run(feedspecs.mac_messages(NOW))
    assert [i['title'] for i in items] == ['Dana Whitfield: can you call me?']
    assert items[0]['key'].startswith('mac:chat1:')
    answer.update(ok=False, reason='the link’s python needs Full Disk Access (System Settings)')
    with pytest.raises(feedspecs.NotSetUp):
        asyncio.run(feedspecs.mac_messages(NOW))
    answer.update(reason='The Mac is not connected right now')
    with pytest.raises(ValueError):
        asyncio.run(feedspecs.mac_messages(NOW))
    f, store, events = setup

    async def blocked(now):
        raise feedspecs.NotSetUp()
    monkeypatch.setattr(feeds, 'registry', lambda: [feeds.Source('mac_messages', blocked)])
    asyncio.run(f.poll(feeds.Source('mac_messages', blocked), NOW))
    row = next(r for r in f.report() if r['source'] == 'mac_messages')
    assert row['status'] == 'not_set_up' and not events


def test_a_refused_sign_in_is_not_set_up_not_failing():
    spec = feedspecs.by_name()['work_deploys']
    with pytest.raises(feedspecs.NotSetUp):
        feedspecs.items_from(spec, json.dumps({'error': 403, 'message': 'forbidden'}), NOW)
    with pytest.raises(ValueError):
        feedspecs.items_from(spec, json.dumps({'error': 500, 'message': 'server error'}), NOW)


def test_rows_printed_one_after_another_are_read_for_a_spec_that_names_a_list():
    """A server may answer with one JSON object per row and nothing around them. A spec that names the
    list it expects (deployments, items ...) reads those rows all the same; it used to fail on the
    second object."""
    spec = next(s for s in feedspecs.SPECS if s.name == "work_deploys")
    raw = '{"uid": "d1", "name": "shop", "state": "ERROR"}\n{"uid": "d2", "name": "site", "state": "ERROR"}'
    got = feedspecs.rows_of(spec, raw)
    assert [r["uid"] for r in got] == ["d1", "d2"]
    assert {r["_list"] for r in got} == {"deployments"}             # marked the way wrapped rows are
    assert feedspecs.rows_of(spec, "") == []                       # nothing failed: an empty answer is fine here
    assert feedspecs.rows_of(spec, '{"deployments": [{"uid": "d3"}]}') == [{"uid": "d3", "_list": "deployments"}]   # the wrapped form reads as before


def test_an_empty_row_by_row_answer_is_not_accepted_where_empty_is_not_allowed():
    import dataclasses
    spec = dataclasses.replace(next(s for s in feedspecs.SPECS if s.name == "work_deploys"), empty_ok=False)
    with pytest.raises(ValueError):
        feedspecs.rows_of(spec, "")
