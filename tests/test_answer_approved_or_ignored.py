"""An answer event says in its own fields what the owner decided; a no always ends the same way (gate/ignoretask.py).

The owner (2026-12-18): a write held for his yes is asked on a card; whatever he answers is an event in the inbox. A
yes carries that he approved it and the call goes through as normal; a no logs to memory and is done, and the
event's directions say he asked to ignore the task and to update memory and the task ledger accordingly.

Made-up people, mailboxes and calls only; nothing is sent anywhere and no model is called."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude.gate import askcard, cardanswer, eventfacts, graphmem, ignoretask, learned, mempointer, sendpress
from inkbox_claude.gate.manager import OWNER_THREAD
from tests.test_askcard import OWNER_TG, cards, deliver_card  # noqa: F401
from tests.test_card_answer_event import (CAL, CAL_ARGS, events, fields_of, held, m, settle_tasks, take, tap,  # noqa: F401
                                          write_event)
from tests.test_prepare import ITEM, make_request, manager  # noqa: F401


@pytest.fixture
def mem(monkeypatch):
    """Memory as written: every episode the store hands the graph, checked as the memory service checks it."""
    got = {'results': [], 'messages': []}
    monkeypatch.setattr(graphmem, 'enabled', lambda: True)

    def record_result(chat_id, note, *, message_id, created_at, request, result):
        payload = graphmem.result_episode(chat_id, note, message_id=message_id, created_at=created_at,
                                          request=request, result=result)
        got['results'].append({'chat': chat_id, 'note': note, 'request': request.id, 'payload': payload})
        return True
    monkeypatch.setattr(graphmem, 'record_result', record_result)
    monkeypatch.setattr(graphmem, 'record', lambda *a, **kw: got['messages'].append((a, kw)) or True)
    return got


@pytest.fixture
def learnt(monkeypatch):
    calls = []
    monkeypatch.setattr(learned, 'spawn', lambda manager, rid, status, decision, actor, note='': calls.append(
        (rid, decision)))
    return calls


def ledger(m, rid):
    rows = m.store._db.execute("SELECT kind,text FROM task_events WHERE request_id=? AND kind=?",
                               (rid, ignoretask.LEDGER_KIND)).fetchall()
    return [dict(r) for r in rows]


def task_state(m, rid):
    tid = m.store.task_id_for_request(rid)
    return m.store.get_task(tid)['state']


def one_memory_item(m, mem, req, words_not_kept=()):
    """Exactly one memory item for the request: kind task, a valid pointer to the request's record, its words saying
    he asked to ignore it, and no copy of the original's words."""
    mine = [r for r in mem['results'] if r['request'] == req.id]
    assert len(mine) == 1, mem['results']
    item = mine[0]
    assert item['chat'] == OWNER_THREAD                     # his own chat, never the chat the task was about
    [msg] = item['payload']['messages']
    assert msg['kind'] == 'task'
    assert mempointer.check(item['payload']) == (True, '')
    p = mempointer.parse(msg['pointer'])
    assert p.system == 'requests' and p.ids['request'] == str(req.id)
    assert p.title == req.summary and ignoretask.LEDGER_NOTE in item['note']
    assert 'Suggested: ' + req.summary in item['note'] and 'From: ' in item['note'] and 'Answered: no' in item['note']
    for words in words_not_kept:
        assert words not in item['note'] and words not in msg['pointer']
    # The original it points at says the same: the request's own record keeps it.
    original, _ = mempointer.open_original(p, m.store)
    assert original and ignoretask.LEDGER_NOTE in original
    return item


def ends_ignored(m, mem, req, words_not_kept=()):
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'rejected'
    assert ledger(m, req.id) == [{'kind': ignoretask.LEDGER_KIND, 'text': ignoretask.LEDGER_NOTE}]
    assert task_state(m, req.id) == ignoretask.CLOSED
    assert fresh.status[ignoretask.MARK]['at']
    one_memory_item(m, mem, req, words_not_kept)


# -- the event's fields -------------------------------------------------------------------------------------------

def test_the_fields_are_chosen_by_code_for_each_answer():
    yes, no, edit = (ignoretask.fields_for(c) for c in ('yes', 'no', 'edit'))
    assert yes == {'approved': True, 'ignored': False, 'directions': ignoretask.DIRECTIONS['approved']}
    assert no == {'approved': False, 'ignored': True, 'directions': ignoretask.DIRECTIONS['ignored']}
    assert edit['approved'] is False and edit['ignored'] is False
    assert 'ignore this task' in no['directions'] and 'task ledger and memory' in no['directions']
    assert 'Carry nothing out' in no['directions']
    assert 'approved exactly the named write' in yes['directions']
    assert ignoretask.fields_for('o2')['approved'] is True
    assert ignoretask.fields_for('limit_drop')['ignored'] is True


def test_a_no_is_an_event_that_says_ignored_with_its_directions(m, mem, learnt):
    req, body = held(m)
    out = asyncio.run(askcard.tap(m, tap(req, 'no', body)))
    assert out['result'] == 'rejected'
    [event] = events(m, req.id)
    ev = fields_of(event)
    assert ev['ignored'] is True and ev['approved'] is False
    assert ev['directions'] == ignoretask.DIRECTIONS['ignored']
    facts = eventfacts.of(json.loads(event['meta_json']))
    assert facts['ignored'] is True and facts['approved'] is False
    assert facts['directions'] == ignoretask.DIRECTIONS['ignored']
    # The no names the event that said it.
    assert m.store.get_request(req.id).status[ignoretask.MARK]['event'] == event['source_event_id']


def test_an_event_that_says_neither_is_refused_and_nothing_is_done(m, mem):
    req, _ = held(m)
    for broken in ({}, {'approved': True, 'ignored': True}, {'approved': True, 'ignored': False, 'directions': 'x'}):
        ev = {'request_id': req.id, 'choice': 'yes', 'option': 'create', 'call': cardanswer.call_of(req),
              'origin': {'surface': 'telegram card', 'by': 'Owner', 'press_id': f'p-{time.time_ns()}',
                         'chat': f'tg:{OWNER_TG}'}, **broken}
        eid = m.store.insert_inbox_event(cardanswer.lane(req.id), cardanswer.SOURCE, cardanswer._key(ev),
                                         cardanswer.KIND, '', {cardanswer.FIELD: ev}, kind=cardanswer.KIND,
                                         lane=cardanswer.lane(req.id))
        out = asyncio.run(take(m, eid))
        assert out['ok'] is False and out['malformed'] and out['error'] == cardanswer.MALFORMED
    assert m.calls['perform'] == [] and m.store.get_request(req.id).state == 'pending'
    assert mem['results'] == []


# -- a no ends one way --------------------------------------------------------------------------------------------

def test_a_no_on_a_plain_held_task(m, mem, learnt):
    req, body = held(m)
    asyncio.run(askcard.tap(m, tap(req, 'no', body)))
    ends_ignored(m, mem, req)
    assert m.calls['perform'] == []
    assert learnt == [(req.id, 'no')]                       # the learning stays as it was
    assert m.router.used == [] and m.task_picker.used == []
    m.send.assert_not_called()
    m.send_to_approver.assert_not_called()                  # the card's own settled line only
    assert any(e[2].endswith('Skipped.') for e in m.calls['edits'])


def test_a_no_on_a_prepared_card(m, mem, learnt, monkeypatch):
    recorded = []
    from inkbox_claude.gate import prepare
    real = prepare.record
    monkeypatch.setattr(prepare, 'record', lambda store, rid, outcome: recorded.append(outcome) or
                        real(store, rid, outcome))
    req, _ = make_request(m)
    status = dict(m.store.get_request(req.id).status)
    status['confirm'] = {'tool': CAL, 'args': dict(CAL_ARGS), 'kind': 'write', 'prepared': True}
    m.store.set_state(req.id, 'pending', status=status)
    body = deliver_card(m, req.id, 'Create the event\n\nVenue walkthrough', msg_id=str(500 + req.id))
    req = m.store.get_request(req.id)
    asyncio.run(askcard.tap(m, tap(req, 'no', body)))
    # The prepared item's words never go into memory: only its header and where it came from.
    ends_ignored(m, mem, req, words_not_kept=[ITEM['gist']])
    assert recorded == ['declined'] and learnt == [(req.id, 'no')]
    assert m.calls['perform'] == [] and m.router.used == []
    m.send.assert_not_called()
    item = [r for r in mem['results'] if r['request'] == req.id][0]
    assert 'mail item' in item['note']


def test_a_no_on_a_paused_held_change(m, mem, learnt):
    """A change parked for his yes (the held change of an admin command): the same ending."""
    req, _ = m.store.create_request_once(
        chat_id=OWNER_THREAD, sender=f'telegram:{OWNER_TG}', sender_name='Owner', mode='telegram', subject='',
        original_message='Turn the reading of the mail feed off', summary='Turn the mail feed off',
        scopes=[], prompt='Turn the mail feed off', state='pending',
        task_id=m.store.create_task('Admin: mail feed off', [])['id'], bypass_dedupe=True)
    m.store.set_state(req.id, 'pending', status={'admin_hold': {'ask': 'Turn the mail feed off', 'kind': 'feed'}})
    out = asyncio.run(m.decide_request(req.id, 'no', actor='Owner', source='telegram card'))
    assert out['ok'] and out['state'] == 'rejected'
    ends_ignored(m, mem, m.store.get_request(req.id))
    assert m.router.used == []
    m.send.assert_not_called()


def test_the_three_endings_are_the_same_words(m, mem, learnt):
    a, a_body = held(m)
    b, b_body = held(m)
    asyncio.run(askcard.tap(m, tap(a, 'no', a_body)))
    asyncio.run(m.decide_request(b.id, 'no', actor='Owner', source='console'))
    assert ledger(m, a.id) == ledger(m, b.id)
    notes = [r['note'].split('\nResult:\n')[1].split('\n')[0] for r in mem['results']]
    assert notes == [ignoretask.LEDGER_NOTE, ignoretask.LEDGER_NOTE]


def test_pressing_no_twice_writes_one_note_and_one_memory_item(m, mem, learnt):
    req, body = held(m)

    async def run():
        await askcard.tap(m, tap(req, 'no', body))
        await askcard.tap(m, {**tap(req, 'no', body), 'id': 'second-press'})
        await settle_tasks()
    asyncio.run(run())
    assert len(events(m, req.id)) >= 1
    assert len(ledger(m, req.id)) == 1
    assert len([r for r in mem['results'] if r['request'] == req.id]) == 1
    # And the one function itself does nothing the second time.
    assert ignoretask.record(m, m.store.get_request(req.id)) is False
    assert len(ledger(m, req.id)) == 1 and len(mem['results']) == 1


def test_a_task_another_live_request_shares_keeps_its_state(m, mem, learnt):
    a, a_body = held(m)
    tid = m.store.task_id_for_request(a.id)
    other, _ = m.store.create_request_once(
        chat_id=OWNER_THREAD, sender=f'telegram:{OWNER_TG}', sender_name='Owner', mode='telegram', subject='',
        original_message='Also book the catering', summary='Book the catering', scopes=[], prompt='Book it',
        state='running', task_id=tid, bypass_dedupe=True)
    m.store.task_event(tid, 'request', 'Book the catering', request_id=other.id, state='running')
    asyncio.run(askcard.tap(m, tap(a, 'no', a_body)))
    assert ledger(m, a.id) == [{'kind': ignoretask.LEDGER_KIND, 'text': ignoretask.LEDGER_NOTE}]
    assert m.store.get_task(tid)['state'] == 'running'


# -- a yes leaves its trace ---------------------------------------------------------------------------------------

def test_a_yes_says_approved_runs_the_call_once_and_the_record_names_the_event(m, mem):
    req, body = held(m)

    async def run():
        await askcard.tap(m, tap(req, 'yes', body))
        await settle_tasks()
    asyncio.run(run())
    [event] = events(m, req.id)
    ev = fields_of(event)
    assert ev['approved'] is True and ev['ignored'] is False
    assert ev['directions'] == ignoretask.DIRECTIONS['approved']
    assert [(t, a) for t, a, _ in m.calls['perform']] == [(CAL, CAL_ARGS)]
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'done'
    approval = fresh.status[ignoretask.APPROVAL]
    assert approval['event'] == event['source_event_id'] and approval['inbox_event'] == event['id']
    assert approval['surface'] == 'telegram card' and approval['by'] and approval['pressed_at'] and approval['at']
    assert approval['carried_out']['tool'] == CAL and approval['carried_out']['ok'] is True
    assert approval['carried_out']['fingerprint'] == sendpress.fingerprint(CAL, CAL_ARGS) == ev['call']['fingerprint']
    assert ledger(m, req.id) == [] and mem['results'] == []


def test_a_typed_yes_names_who_said_it_and_where(m, mem):
    req, _ = held(m)

    async def run():
        await m.decide_request(req.id, 'yes', actor='Owner', source='imessage')
        await settle_tasks()
    asyncio.run(run())
    approval = m.store.get_request(req.id).status[ignoretask.APPROVAL]
    assert approval['event'] == '' and approval['by'] == 'Owner' and approval['surface'] == 'imessage'
    assert approval['carried_out']['tool'] == CAL
    assert len(m.calls['perform']) == 1


def test_a_restarted_yes_event_still_names_itself(m, mem):
    req, _ = held(m)
    eid = write_event(m, req, 'yes', option='create')

    async def run():
        await take(m, eid)
        await settle_tasks()
    asyncio.run(run())
    key = m.store.inbox_event(eid)['source_event_id']
    assert m.store.get_request(req.id).status[ignoretask.APPROVAL]['event'] == key
    assert len(m.calls['perform']) == 1
