"""An answer to a request's card is an inbox event; its Decide step, code only, hands it to the run (gate/cardanswer.py).

The owner's design (2026-12-16, again 2026-12-18): Approve is another event into the inbox with the approval on it,
and the decider passes it straight into the run; Skip does nothing and moves on; a comment comes in as a new event
and goes through the circuit again; no model where the answer is known; button handlers are transport only.

Made-up people, mailboxes and calls only; nothing is sent anywhere and no model is called."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.console import api
from inkbox_claude.gate import askcard, cardanswer, eventfacts, limithold, sendpress
from inkbox_claude.gate.inbox import Inbox
from inkbox_claude.gate.manager import OWNER_THREAD
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_prepare import manager  # noqa: F401

CAL = 'mcp__example-calendar__create_event'
CAL_ARGS = {'title': 'Venue walkthrough', 'start': '2030-03-07T10:00:00', 'attendees': ['dana.lee@example.com']}
GMAIL = 'mcp__example-google__send_gmail_message'
EMAIL = {'user_google_email': 'owner@example.org', 'to': 'Dana Lee <dana.lee@example.com>',
         'subject': 'Venue walkthrough', 'body': 'Hi Dana,\n\nThursday at ten works.\n\nBest,'}


class NoModel:
    """Stands in for every judgment a model would make: any use of it fails the test."""

    def __init__(self):
        self.used = []

    def __getattr__(self, name):
        self.used.append(name)
        raise AssertionError(f'a model was asked ({name}) for an answer that is known')


@pytest.fixture
def m(cards, monkeypatch):  # noqa: F811
    cards.schedules.finished = AsyncMock(return_value=True)
    cards.schedules.held_resolved = AsyncMock()
    cards.send_approval_text = AsyncMock()
    cards._asked_by_owner = lambda req: True
    cards.router = NoModel()
    cards.task_picker = NoModel()
    cards.answer_judge = None
    cards.calls['perform'] = []

    async def edit_message(chat_id, message_id, text, **kw):
        cards.calls['edits'].append((str(chat_id), str(message_id), text))
    monkeypatch.setattr('inkbox_claude.telegram.edit_message', edit_message)

    async def perform(tool, args):
        cards.calls['perform'].append((tool, dict(args), time.perf_counter()))
        return {'ok': True, 'summary': 'Done'}
    cards.caller = SimpleNamespace(perform=perform)
    return cards


def held(m, tool=CAL, args=None, **status):
    req, _ = m.store.create_request_once(
        chat_id=OWNER_THREAD, sender=f'telegram:{OWNER_TG}', sender_name='Owner', mode='telegram', subject='',
        original_message='Book the walkthrough', summary='Book the venue walkthrough', scopes=['example_calendar'],
        prompt='Book the walkthrough', state='pending', task_id=m.store.create_task('Walkthrough', [])['id'],
        bypass_dedupe=True)
    m.store.set_state(req.id, 'pending', status={'confirm': {'tool': tool, 'args': dict(args or CAL_ARGS),
                                                             'kind': 'write'}, **status})
    req = m.store.get_request(req.id)
    body = deliver_card(m, req.id, 'Create the event\n\nVenue walkthrough, Thursday at ten', msg_id=str(500 + req.id))
    return req, body


def tap(req, choice, body, **kw):
    return tap_of(req.id, choice, text=body, msg_id=str(500 + req.id), **kw)


def events(m, rid=None):
    rows = m.store._db.execute("SELECT * FROM inbox_events WHERE kind='answer' ORDER BY id").fetchall()
    out = [dict(r) for r in rows]
    return [e for e in out if rid is None or e['lane'] == cardanswer.lane(rid)]


def fields_of(event):
    return json.loads(event['meta_json'])[cardanswer.FIELD]


async def settle_tasks():
    for _ in range(6):
        await asyncio.sleep(0)
    pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if pending:
        await asyncio.wait(pending, timeout=2)


def write_event(m, req, choice, *, option=None, text='', surface='telegram card', at=None):
    """An answer event as the press handler writes it, not yet taken (what a restart finds)."""
    ev = cardanswer.fields(req, choice=choice, option=option or choice, text=text,
                           origin={'surface': surface, 'chat': f'tg:{OWNER_TG}', 'message': '55', 'by': 'Owner',
                                   'press_id': f'press-{req.id}-{choice}-{time.time_ns()}'})
    key = cardanswer._key(ev)
    eid = m.store.insert_inbox_event(cardanswer.lane(req.id), cardanswer.SOURCE, key, cardanswer.KIND, text,
                                     {cardanswer.FIELD: ev}, kind=cardanswer.KIND, lane=cardanswer.lane(req.id))
    if at is not None:
        m.store._db.execute('UPDATE inbox_events SET created_at=? WHERE id=?', (at, eid))
        m.store._db.commit()
    return eid


async def take(m, eid):
    """What the inbox's worker does with one event: claim it, its Decide step, finish it."""
    assert m.store.claim_inbox_event(eid)
    out = await cardanswer.take(m, m.store.inbox_event(eid))
    m.store.finish_inbox_event(eid, 'done')
    return out


# -- the event --------------------------------------------------------------------------------------------------

def test_a_press_is_one_inbox_event_carrying_its_origin_and_the_approved_call(m):
    req, body = held(m)

    async def run():
        out = await askcard.tap(m, tap(req, 'yes', body))
        await settle_tasks()
        return out
    out = asyncio.run(run())
    assert out['result'] == 'approved'
    [event] = events(m, req.id)
    assert event['status'] == 'done' and event['source'] == cardanswer.SOURCE and event['kind'] == 'answer'
    ev = fields_of(event)
    assert ev['request_id'] == req.id and ev['choice'] == 'yes' and ev['option']
    assert ev['origin'] == {**ev['origin'], 'surface': 'telegram card', 'chat': f'tg:{OWNER_TG}',
                            'message': str(500 + req.id),
                            'by': ev['origin']['by'], 'press_id': f'cb-{req.id}-yes-{OWNER_TG}'}
    assert ev['origin']['account'] == OWNER_TG and ev['origin']['pressed_at']
    assert ev['call'] == {'tool': CAL, 'fingerprint': sendpress.fingerprint(CAL, CAL_ARGS)}
    facts = eventfacts.of(json.loads(event['meta_json']))
    assert facts['kind'] == 'answer' and facts['origin']['surface'] == 'telegram card'
    assert cardanswer.HANDED in json.loads(event['meta_json'])
    # Exactly the approved call, once, and the request is done; the card says so, as before.
    assert [(t, a) for t, a, _ in m.calls['perform']] == [(CAL, CAL_ARGS)]
    assert m.store.get_request(req.id).state == 'done'
    assert m.calls['answers'][0] == 'Started'
    assert any(e[1] == str(500 + req.id) and e[2].endswith('Approved.') for e in m.calls['edits'])


def test_an_event_without_its_origin_is_never_written(m):
    req, _ = held(m)
    with pytest.raises(ValueError):
        cardanswer.fields(req, choice='yes', option='create', origin={'surface': 'telegram card'})
    with pytest.raises(ValueError):
        cardanswer.fields(req, choice='yes', option='create', origin={'by': 'Owner'})


def test_skip_closes_the_request_and_carries_nothing_out(m):
    req, body = held(m)
    out = asyncio.run(askcard.tap(m, tap(req, 'no', body)))
    assert out['result'] == 'rejected'
    assert m.store.get_request(req.id).state == 'rejected' and m.calls['perform'] == []
    [event] = events(m, req.id)
    assert fields_of(event)['option'] == 'skip' and event['status'] == 'done'


def test_no_model_is_asked_for_approve_skip_or_always(m, monkeypatch):
    monkeypatch.setattr('inkbox_claude.gate.alwaysrules.add',
                        lambda store, tool, args=None, **kw: {'id': 1, 'tool': tool, 'label': 'calendar events'})
    yes, yes_body = held(m)
    no, no_body = held(m)
    always, always_body = held(m)

    async def run():
        await askcard.tap(m, tap(yes, 'yes', yes_body))
        await askcard.tap(m, tap(no, 'no', no_body))
        out = await askcard.tap(m, tap(always, 'always', always_body))
        await settle_tasks()
        return out
    out = asyncio.run(run())
    assert out['result'] == 'approved', (out, m.calls['answers'])
    assert m.router.used == [] and m.task_picker.used == []
    assert [t for t, _, _ in m.calls['perform']] == [CAL, CAL]
    assert {e['lane'] for e in events(m)} == {cardanswer.lane(r.id) for r in (yes, no, always)}


def test_an_edit_text_is_an_event_that_goes_through_the_circuit_again(m):
    req, body = held(m)
    assert asyncio.run(askcard.tap(m, tap(req, 'edit', body)))['result'] == 'editing'
    assert events(m, req.id) == []                    # opening the editor answers nothing yet
    session = SimpleNamespace(chat_id=f'tg:{OWNER_TG}', inbound_id=4242, mode='telegram')
    asyncio.run(m.take_card_edit(session, m.store.get_request(req.id), 'Make it Friday at ten instead'))
    [event] = events(m, req.id)
    ev = fields_of(event)
    assert ev['choice'] == 'edit' and ev['text'] == 'Make it Friday at ten instead' and ev['typed'] is True
    assert ev['origin']['surface'] == 'telegram card' and event['status'] == 'done'
    # Revised with his words and laid out as a new card; nothing was carried out.
    fresh = m.store.get_request(req.id)
    assert 'Make it Friday at ten instead' in fresh.prompt and fresh.state == 'pending'
    m.send_approval_text.assert_awaited_once()
    assert m.calls['perform'] == []


def test_a_console_answer_is_the_same_event(m):
    req, _ = held(m)

    async def run():
        out = await api.decide_request(m, {'id': req.id, 'decision': 'yes'})
        await settle_tasks()
        return out
    out = asyncio.run(run())
    assert out['ok'] is True
    [event] = events(m, req.id)
    ev = fields_of(event)
    assert ev['origin']['surface'] == 'console' and ev['origin']['by'] and ev['choice'] == 'yes'
    assert [t for t, _, _ in m.calls['perform']] == [CAL]


# -- exactly once -----------------------------------------------------------------------------------------------

def test_a_second_press_is_a_second_event_that_does_nothing_and_says_so(m):
    req, body = held(m)

    async def run():
        first = await askcard.tap(m, tap(req, 'yes', body))
        await settle_tasks()
        second = await askcard.tap(m, {**tap(req, 'yes', body), 'id': 'another-press'})
        await settle_tasks()
        return first, second
    first, second = asyncio.run(run())
    assert first['result'] == 'approved' and second['result'] == 'already'
    assert len(events(m, req.id)) == 2 and 'already' in m.calls['answers'][1]
    assert len(m.calls['perform']) == 1


def test_the_same_press_delivered_twice_is_one_event(m):
    req, body = held(m)

    async def run():
        await askcard.tap(m, tap(req, 'yes', body))
        await settle_tasks()
        again = await askcard.tap(m, tap(req, 'yes', body))
        await settle_tasks()
        return again
    again = asyncio.run(run())
    assert again['result'] == 'already'
    assert len(events(m, req.id)) == 1 and len(m.calls['perform']) == 1


def test_taking_the_same_event_twice_carries_it_out_once(m):
    req, _ = held(m)

    async def run():
        eid = write_event(m, req, 'yes', option='create')
        first = await take(m, eid)
        await settle_tasks()
        m.store._db.execute("UPDATE inbox_events SET status='pending' WHERE id=?", (eid,))
        m.store._db.commit()
        second = await take(m, eid)
        await settle_tasks()
        return first, second
    first, second = asyncio.run(run())
    assert first['ok'] is True and second['ok'] is False and second.get('replayed')
    assert len(m.calls['perform']) == 1


def test_a_restart_before_the_event_was_taken_carries_it_out_once(m):
    """The press wrote its event and the process stopped: the inbox finds it pending on start and takes it."""
    req, _ = held(m)
    eid = write_event(m, req, 'yes', option='create')

    async def run():
        replay = m.store.recover_inbox_events()
        assert [e['id'] for e in replay] == [eid]
        inbox = Inbox(m.store, session_factory=lambda *a: None, answer_handler=m.handle_answer_event)
        inbox.recover()
        await asyncio.gather(*inbox.tasks.values())
        await settle_tasks()
    asyncio.run(run())
    assert m.store.inbox_event(eid)['status'] == 'done'
    assert len(m.calls['perform']) == 1 and m.store.get_request(req.id).state == 'done'


def test_a_restart_between_the_claim_and_the_run_starts_the_run_once(m, monkeypatch):
    """The answer claimed the request (approved) and the process stopped before its run began."""
    req, _ = held(m)
    eid = write_event(m, req, 'yes', option='create')
    real = type(m).perform_confirmed
    m.perform_confirmed = AsyncMock()                 # the run that never got to start

    async def before():
        await take(m, eid)
        await settle_tasks()
    asyncio.run(before())
    assert m.store.get_request(req.id).state == 'approved' and m.calls['perform'] == []
    # The restart: a new process (nothing of the old one lives on), the event was still running.
    del m.perform_confirmed
    m._answers_live = set()
    m.store._db.execute("UPDATE inbox_events SET status='running', started_at=? WHERE id=?", (time.time(), eid))
    m.store._db.commit()
    assert type(m).perform_confirmed is real

    async def after():
        assert [e['id'] for e in m.store.recover_inbox_events()] == [eid]
        out = await take(m, eid)
        await settle_tasks()
        m.store._db.execute("UPDATE inbox_events SET status='pending' WHERE id=?", (eid,))
        m.store._db.commit()
        again = await take(m, eid)
        await settle_tasks()
        return out, again
    out, again = asyncio.run(after())
    assert out.get('resumed') and again.get('replayed')
    assert [(t, a) for t, a, _ in m.calls['perform']] == [(CAL, CAL_ARGS)]
    assert m.store.get_request(req.id).state == 'done'


def test_an_event_whose_call_changed_is_refused_and_he_is_told(m):
    req, _ = held(m)
    eid = write_event(m, req, 'yes', option='create')
    m.store.set_state(req.id, 'pending', status={**req.status, 'confirm': {**req.status['confirm'],
                                                                           'args': {**CAL_ARGS, 'title': 'Other'}}})
    out = asyncio.run(take(m, eid))
    assert out['ok'] is False and out.get('changed') and out['error'] == cardanswer.CHANGED
    assert m.calls['perform'] == [] and m.store.get_request(req.id).state == 'pending'
    m.send_to_approver.assert_any_await(cardanswer.CHANGED)


def test_an_email_still_needs_his_press_of_send_through_the_event(m, monkeypatch):
    """An approve event for an email with no press of Send on record sends nothing (gate/sendpress.py)."""
    monkeypatch.setattr(sendpress, 'is_email_call', lambda tool, args, manager=None, req=None: tool == GMAIL)
    monkeypatch.setattr(sendpress, 'reshow', AsyncMock(return_value={'ok': False, 'state': 'pending',
                                                                     'error': sendpress.BUTTON_ONLY}))
    req, _ = held(m, tool=GMAIL, args=EMAIL)
    out = asyncio.run(take(m, write_event(m, req, 'yes', option='send')))
    assert out['ok'] is False and out['error'] == sendpress.BUTTON_ONLY
    assert m.calls['perform'] == [] and m.store.get_request(req.id).state == 'pending'


# -- not late, not slower ---------------------------------------------------------------------------------------

def test_an_answer_found_late_after_a_restart_waits_for_a_fresh_press(m):
    """The rule for held work that waited (limithold.ALONE_SECONDS) applies to an answer event found late."""
    req, _ = held(m)
    old = time.time() - limithold.ALONE_SECONDS - 60
    out = asyncio.run(take(m, write_event(m, req, 'yes', option='create', at=old)))
    assert out['ok'] is False and out.get('late') and m.calls['perform'] == []
    assert m.store.get_request(req.id).state == 'pending'
    m.send_to_approver.assert_any_await(cardanswer.LATE)
    # A late Skip is still taken: nothing goes out.
    skip, _ = held(m)
    asyncio.run(take(m, write_event(m, skip, 'no', option='skip', at=old)))
    assert m.store.get_request(skip.id).state == 'rejected'


def test_a_press_is_carried_out_at_once_through_the_woken_inbox(m, monkeypatch):
    """The press goes through the running inbox (woken, not polled) and the call starts within a fraction of a
    second: press-to-carried-out is measured."""
    monkeypatch.setenv('INBOX_SETTLE_SECONDS', '5')       # a message burst waits; an answer never does
    req, body = held(m)
    inbox = Inbox(m.store, session_factory=lambda *a: None, answer_handler=m.handle_answer_event)
    m.gateway = SimpleNamespace(_ensure_inbox=lambda: inbox)

    async def run():
        started = time.perf_counter()
        out = await askcard.tap(m, tap(req, 'yes', body))
        await settle_tasks()
        return out, started
    out, started = asyncio.run(run())
    assert out['result'] == 'approved'
    [(_, _, carried)] = m.calls['perform']
    assert carried - started < 0.5, f'press to carried out took {carried - started:.3f}s'
    [event] = events(m, req.id)
    assert event['status'] == 'done' and event['lane'] == cardanswer.lane(req.id)
