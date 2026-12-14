"""The console's prepared-actions read model, over invented signals and an ephemeral store."""
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.console import api, prepared
from inkbox_claude.gate import prepare, settings
from inkbox_claude.gate.store import Store

ITEM = {'key': 'example-mail:one', 'title': 'Review the outline',
        'detail': 'Dana Whitfield <dana@acme-example.test>', 'gist': 'Could you review it today?'}
REPLY = {'to': 'dana@acme-example.test', 'subject': 'Re: Review the outline',
         'body': 'The outline looks good.\n\nBest,\nRobin', 'user_google_email': 'owner@example.org'}
RSVP = {'action': 'rsvp', 'event_id': 'e1', 'response': 'accepted', 'user_google_email': 'owner@example.org'}


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / 'p.db'))
    settings.bind(s)
    settings.invalidate()
    yield s
    settings.bind(None)
    settings.invalidate()
    s._db.close()


def add(store, source, key, kind, tool=None, args=None, outcome=None, item=None):
    tid = (prepare.suggestions._rows(store, 'SELECT id FROM tasks WHERE title=?', ('Prepared actions',))
           or [store.create_task('Prepared actions', [])])[0]['id']
    item = {**(item or ITEM), 'key': key}
    req, why = store.create_prepared_request(source=source, item=item, task='Do the thing.', kind=kind,
                                             prompt='p', scopes=[], task_id=tid, limit=100)
    assert why == 'created'
    if tool:
        store.set_state(req.id, 'running')
        assert store.hold_prepared_call(req.id, tool, args)
    if outcome:
        prepare.record(store, req.id, outcome)
    return req.id


def manager():
    rows = [{'source': 'mail', 'available': True, 'on': True, 'last_poll': 10.0, 'last_ok': 10.0,
             'last_new_at': 5.0, 'last_error': '', 'failures': 0}]
    return SimpleNamespace(feeds=SimpleNamespace(report=lambda: rows))


def test_listing_rows_carry_outcome_held_write_and_draft(store):
    a = add(store, 'mail', 'example-mail:one', 'reply', 'mcp__example-mail__send_email', REPLY, 'pending')
    b = add(store, 'calendar', 'cal:1', 'rsvp', 'mcp__example-google__manage_event', RSVP, 'taken',
            item={'title': 'Planning', 'detail': ''})
    c = add(store, 'code', 'gh:1', 'fix', outcome='done', item={'title': 'Build failed', 'detail': ''})
    data = prepared.listing(store, manager())
    rows = {r['request_id']: r for r in data['items']}
    assert set(rows) == {a, b, c}
    reply = rows[a]
    assert reply['outcome'] == 'pending' and reply['source_title'] == 'Mail'
    assert reply['held']['words'] == 'Send this reply to Dana Whitfield'
    assert 'The outline looks good.' in reply['held']['draft']
    assert reply['org_logo'] == 'acme-example.test'
    assert rows[b]['held']['words'] == 'Accept the invite' and rows[b]['held']['draft'] == ''
    assert rows[c]['held'] is None and rows[c]['outcome'] == 'done'
    assert data['totals'] == {'pending': 1, 'taken': 1, 'done': 1}
    assert [s['name'] for s in data['settings']] == [
        'GATE_PREPARE', 'GATE_LEARN', 'UPDATES_CHANNEL', 'ASKS_CHANNEL', 'PREPARE_PER_HOUR', 'PREPARE_TIMEOUT_S',
        'PREPARE_EXPIRE_HOURS', 'MEETING_LINKS', 'MEETING_LINK_LEAD_MIN']
    assert [f['source'] for f in data['feeds']] == list(prepared.feeds.SOURCES)
    assert data['feeds'][0]['prepared'] == 1 and data['feeds'][1]['available'] is False


def test_newest_first_and_limited(store):
    ids = [add(store, 'mail', f'example-mail:{i}', 'reply') for i in range(4)]
    got = [r['request_id'] for r in prepared.listing(store, manager(), 2)['items']]
    assert got == ids[::-1][:2]


def test_personal_addresses_have_no_organization_logo():
    assert prepared.org_domain({'detail': 'A <a@gmail.com>'}) == ''
    assert prepared.org_domain({'detail': 'A <a@mail.news.acme-example.co.uk>'}) == 'acme-example.co.uk'
    assert prepared.org_domain({'detail': 'A <a@mail.acme-example.test>'}) == 'acme-example.test'
    assert prepared.org_domain({'detail': 'Just a name'}) == ''


def test_downgrades_after_three_declined_and_none_taken(store):
    for i in range(3):
        add(store, 'cobalt_chat', f'chat:{i}', 'reply', outcome='declined')
    add(store, 'mail', 'm:1', 'reply', outcome='declined')
    add(store, 'mail', 'm:2', 'reply', outcome='taken')
    add(store, 'mail', 'm:3', 'reply', outcome='declined')
    add(store, 'mail', 'm:4', 'reply', outcome='declined')
    down = prepared.downgrades(store)
    assert [(d['source'], d['kind'], d['declined']) for d in down] == [('cobalt_chat', 'reply', 3)]
    assert prepare.avoided(store) == {('cobalt_chat', 'reply')}


def test_feed_toggle_uses_the_registry_and_rejects_the_unknown(store):
    assert prepared.set_feed(store, {'source': 'mail', 'on': False})['on'] is False
    assert settings.get('FEEDS_OFF') == 'mail'
    prepared.set_feed(store, {'source': 'code', 'on': False})
    assert settings.get('FEEDS_OFF') == 'code,mail'
    prepared.set_feed(store, {'source': 'mail', 'on': True})
    assert settings.get('FEEDS_OFF') == 'code'
    with pytest.raises(api.ValidationError):
        prepared.set_feed(store, {'source': 'sms', 'on': True})
    with pytest.raises(api.ValidationError):
        prepared.set_feed(store, {'source': 'mail', 'on': 'yes'})
