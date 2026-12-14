"""Chats get no reply cards (the owner's rule, 2026-12-10): he answers his own chats, so a chat becomes
a card only for an explicit task an agent can finish end to end; email replies are unchanged. Fictional
people, messages and chat ids."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from inkbox_claude.gate import prepare

CAPS = {'assignment': False, 'file_worker': True, 'devwork': True, 'agent': True, 'repo_agent': True,
        'discussion': False}


def item(who, text, source='cobalt_chat'):
    return {'key': '-1001:1', 'title': f'{who}: {text}', 'when': '2026-12-10T21:04:00+00:00',
            'messages': [{'sender': who, 'text': text, 'when': '2026-12-10T21:04:00+00:00'}], 'detail': 'Team Chat'}


def row(kind='agent', work=True, doable=True, task='Do the work.'):
    return {'key': '-1001:1', 'verdict': 'act', 'kind': kind, 'task': task, 'work': work, 'doable': doable}


def verdict(who, text, **kw):
    r = row(**kw)
    prepare.safeguard('cobalt_chat', item(who, text), r, CAPS)
    return r['verdict']


def test_peters_crm_task_is_a_card():
    assert verdict('Felix', 'can you add 200 new vendors to the tracker', task='Add 200 vendors to the tracker.') == 'act'


def test_mark_wants_the_activity_in_petes_tab_is_a_card():
    assert verdict('Luke', "make the totals show up on the vendor page") == 'act'


def test_marks_recording_the_call_needs_someone_in_the_meeting_so_no_card():
    # Even when the model calls it work and doable.
    assert verdict('Luke', 'record the 2:30 call', task='Record the 2:30 call.') == 'skip'
    assert verdict('Luke', 'can you join the 2:30 meeting?') == 'skip'
    assert verdict('Luke', 'call him back') == 'skip'


def test_marks_yes_request_it_and_petes_cant_make_3_30_are_plain_replies_so_no_card():
    assert verdict('Luke', 'yes, request it', kind='reply', work=False, doable=False) == 'skip'
    assert verdict('Felix', "can't make the 3:30, move it to Wed/Thurs", kind='reply', work=False, doable=False) == 'skip'
    # Even a model that calls a reply "work" never gets a chat reply card.
    assert verdict('Luke', 'yes, request it', kind='reply', work=True, doable=True) == 'skip'
    # A task that is not something an agent could finish stays with him.
    assert verdict('Felix', 'think about who we should hire', work=True, doable=False) == 'skip'


def test_email_replies_are_unchanged():
    mail = {'key': 'm1', 'title': 'Review the outline', 'detail': 'Dana'}
    r = {'key': 'm1', 'verdict': 'act', 'kind': 'reply', 'task': 'Reply to Dana.'}
    prepare.safeguard('cobalt_mail', mail, r, CAPS)
    assert r['verdict'] == 'act'


def test_triage_carries_doable_and_drops_chat_replies(monkeypatch):
    items = [item('Felix', 'add 200 new vendors to the tracker'), {**item('Luke', 'yes, request it'), 'key': '-1001:2'}]
    raw = json.dumps({'items': [
        {'key': '-1001:1', 'verdict': 'act', 'kind': 'agent', 'task': 'Add MDs.', 'work': True, 'doable': True},
        {'key': '-1001:2', 'verdict': 'act', 'kind': 'reply', 'task': 'Reply yes.', 'work': True, 'doable': True}]})
    monkeypatch.setattr(prepare, 'ask_model', AsyncMock(return_value=raw))
    monkeypatch.setattr(prepare, 'avoided', lambda store: set())
    monkeypatch.setattr(prepare, 'work_capabilities', lambda systems=None: CAPS)
    monkeypatch.setattr('inkbox_claude.gate.goalbeat.triage_goals', lambda store: [])
    monkeypatch.setattr(prepare, 'open_asks', lambda store, source: {})
    rows = {r['key']: r for r in asyncio.run(prepare.triage(SimpleNamespace(store=SimpleNamespace()), 'cobalt_chat', items))}
    assert rows['-1001:1']['verdict'] == 'act' and rows['-1001:1']['doable'] is True
    assert rows['-1001:2']['verdict'] == 'skip'


def test_the_triage_prompt_says_chats_never_get_reply_cards():
    assert 'CHATS NEVER GET A REPLY CARD' in prepare.SYSTEM and '"doable"' in prepare.SYSTEM
