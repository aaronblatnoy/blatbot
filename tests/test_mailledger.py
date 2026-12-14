"""Mail ingestion uses invented content and fake tools/graph writes only."""
import asyncio
import json

import pytest

from inkbox_claude import mailledger as ml
from inkbox_claude.gate import graphmem


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    monkeypatch.setenv('INKBOX_CLAUDE_HOME', str(tmp_path))
    monkeypatch.setenv('MEMORY_BACKEND', 'graphiti')
    monkeypatch.setenv('GRAPHITI_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('MAIL_LEDGER_ACCOUNTS', 'cobalt-google=owner@cobalt.example')
    monkeypatch.delenv('ACCOUNT_LEDGER_EXCLUDE', raising=False)


def message(mid):
    return {'id': str(mid), 'date': '2026-12-01T10:00:00Z', 'from': 'dana@example.org',
            'to': 'owner@cobalt.example', 'cc': 'rowan@example.org', 'subject': 'Project',
            'body': 'Details', 'attachments': [{'filename': 'plan.pdf'}]}


class Reader(ml.Reader):
    def __init__(self, total=45):
        self.total, self.calls = total, []
        self.missing = False
    async def call(self, tool, args):
        self.calls.append((tool, dict(args)))
        if tool.endswith('search_gmail_messages'):
            start = int(args.get('page_token') or 0)
            stop = min(start + 40, self.total)
            return json.dumps({'messages': [{'id': str(i)} for i in range(start, stop)],
                               'nextPageToken': str(stop) if stop < self.total else None})
        assert tool.endswith('get_gmail_messages_content_batch')
        assert args['body_format'] == 'text' and len(args['message_ids']) <= 25
        ids = args['message_ids'][1:] if self.missing else args['message_ids']
        return json.dumps({'messages': [message(i) for i in ids]})


def test_capped_backfill_pagination_live_and_restart():
    state, reader, written = {'accounts': {}}, Reader(), []
    post = lambda ep: written.append(ep) or True
    asyncio.run(ml.sweep(state, reader, post, now=10000000, checkpoint=ml.save_state))
    progress = next(iter(state['accounts'].values()))
    assert len(written) == 40 and 'cursor' not in progress
    assert progress['window']['page_token'] == '40'
    ml.save_state(state)
    state = ml.load_state()
    asyncio.run(ml.sweep(state, reader, post, now=10000300))
    progress = next(iter(state['accounts'].values()))
    assert len(written) == 45 and progress['cursor'] == 10000000 and 'window' not in progress
    assert len({ep['messages'][0]['name'] for ep in written}) == 45
    query = reader.calls[0][1]['query']
    for exclusion in ('-in:spam', '-in:trash', '-category:promotions', '-category:social'):
        assert exclusion in query
    assert 'in:inbox' not in query and '-from:me' not in query
    assert 'after:2223999' in query
    reader.total = 0
    asyncio.run(ml.sweep(state, reader, post, now=10000600))
    assert progress['cursor'] == 10000600
    assert 'after:9999999' in reader.calls[-1][1]['query']


def test_graph_failure_and_partial_batch_never_advance():
    state, reader, written = {'accounts': {}}, Reader(4), []
    def post(ep):
        if ep['messages'][0]['name'].endswith('-1'): return False
        written.append(ep)
        return True
    asyncio.run(ml.sweep(state, reader, post, now=10000000))
    progress = next(iter(state['accounts'].values()))
    assert progress['window']['done'] == ['0'] and 'cursor' not in progress
    reader.missing = True
    asyncio.run(ml.sweep(state, reader, lambda ep: True, now=10000300))
    assert progress['window']['done'] == ['0'] and state['last']['errors'] == 1
    reader.missing = False
    asyncio.run(ml.sweep(state, reader, lambda ep: written.append(ep) or True, now=10000600))
    assert len(written) == 4 and progress['cursor'] == 10000000


def test_episode_private_plain_text_clipped_exclusion_and_account_separation():
    msg = {**message('mail-a'), 'body': 'x' * 7000}
    ep = ml.episode('cobalt-google', 'owner@cobalt.example', msg)
    m = ep['messages'][0]
    assert m['name'].startswith('gmail-') and m['content'].endswith('x' * 6000)
    assert not m['content'].endswith('x' * 6001)
    for value in ('Date:', 'From:', 'To:', 'Cc:', 'Subject:', 'plan.pdf'):
        assert value in m['content']
    assert ml.episode('cobalt-google', 'other@example.org', msg)['messages'][0]['name'] != m['name']
    assert graphmem.message_ids([{'episodes': [m['name']]}]) == []
    assert graphmem.readable_by([{'group_id': graphmem.SHARED_GROUP, 'episodes': [m['name']]}], ['other']) == []
    assert ml.episode('cobalt-google', 'owner@cobalt.example', {**msg, 'subject': 'patient update'}) is None
    assert ml.episode('cobalt-google', 'owner@cobalt.example', {**msg, 'attachments': ['medical.pdf']}) is None


def test_text_provider_content_and_pagination():
    text = '''Retrieved 2 messages:

Message ID: mail-a
Subject: Plan
From: Dana Whitfield <dana@example.org>
Date: Tue, 1 Dec 2026 10:00:00 +0000
To: owner@cobalt.example
Cc: rowan@example.org
Web Link: https://example.org/mail-a

--- BODY ---
First line
Second line

--- ATTACHMENTS ---
1. work plan (final).pdf (application/pdf, 1.0 KB)
   Attachment ID: attachment-a

---

Message ID: mail-b
Subject: Sent reply
From: owner@cobalt.example
Date: Tue, 1 Dec 2026 11:00:00 +0000
To: dana@example.org
Web Link: https://example.org/mail-b

--- BODY ---
Agreed
'''
    rows = ml.content_rows(text)
    assert len(rows) == 2 and rows[0]['body'] == 'First line\nSecond line'
    assert rows[0]['attachments'] == ['work plan (final).pdf'] and rows[1]['body'] == 'Agreed'
    assert rows[0]['cc'] == 'rowan@example.org'
    ids, token = ml.search_page("  1. Message ID: mail-a\nPAGINATION: call with page_token='next-a'")
    assert ids == ['mail-a'] and token == 'next-a'
    with pytest.raises(ValueError): ml.search_page('bad response')
    assert ml.search_page('No messages found for query') == ([], None)


def test_switch_accounts_team_brain_and_failed_state(monkeypatch):
    monkeypatch.delenv('MAIL_LEDGER', raising=False)
    assert not ml.enabled()
    monkeypatch.setenv('MAIL_LEDGER', '1')
    assert ml.enabled()
    monkeypatch.setenv('MEMORY_BACKEND', 'team_brain')
    assert not ml.enabled()
    reader = Reader()
    asyncio.run(ml.sweep({'accounts': {}}, reader, now=100))
    assert not reader.calls
    monkeypatch.delenv('MAIL_LEDGER_ACCOUNTS')
    monkeypatch.setenv('GATE_COBALT_GOOGLE_ACCOUNT', 'owner@cobalt.example')
    assert ml.accounts() == [('cobalt-google', 'owner@cobalt.example')]
    monkeypatch.setenv('MAIL_LEDGER_ACCOUNTS', 'server-a=owner@example.org,server-b=other@example.org')
    assert len(ml.accounts()) == 2
    ml.state_path().write_text('invalid')
    assert ml.load_state() == {'accounts': {}}


def test_live_window_overlap_does_not_write_accepted_messages_twice():
    state, reader, written = {'accounts': {}}, Reader(4), []
    post = lambda ep: written.append(ep['messages'][0]['name']) or True
    asyncio.run(ml.sweep(state, reader, post, now=10000000))
    reader.total = 5  # Simulate old boundary results plus one newly arrived message.
    asyncio.run(ml.sweep(state, reader, post, now=10000300))
    assert len(written) == len(set(written)) == 5
    assert state['last']['episodes'] == 1


def test_unknown_date_is_filed_not_fatal():
    from inkbox_claude import mailledger as _ml
    ep = _ml.episode('cobalt-google', 'owner@cobalt.example', {
        'id': 'm1', 'date': '(unknown date)', 'from': 'Dana Whitfield <dana@example.org>',
        'to': 'owner@cobalt.example', 'cc': '', 'subject': 'Hello', 'body': 'Hi.', 'attachments': []})
    assert ep and ep['messages'][0]['timestamp']
