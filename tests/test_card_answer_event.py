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
                            'by': ev['origin']['by'], 'press_id': f'cb-{req.id}-yes-{OWNER_TG}/ask:{req.id}:yes'}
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
    # His own work goes on with his words and brings its new card itself: no card asks him for a yes to the work, and
    # the call held before them is gone; nothing was carried out.
    fresh = m.store.get_request(req.id)
    assert 'Make it Friday at ten instead' in fresh.prompt and fresh.state == 'approved'
    assert 'confirm' not in fresh.status
    m.send_approval_text.assert_not_awaited()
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


# -- review round: each fault, as a test that fails when the property breaks ----------------------------------

def inbox_for(m, **kw):
    inbox = Inbox(m.store, session_factory=lambda *a: None, answer_handler=m.handle_answer_event, **kw)
    m.gateway = SimpleNamespace(_ensure_inbox=lambda: inbox)
    return inbox


def restart(m, eid):
    """A new process: nothing of the old one lives on; the event was still running when it stopped."""
    m._answers_live = set()
    m.store._db.execute("UPDATE inbox_events SET status='running', started_at=? WHERE id=?", (time.time(), eid))
    m.store._db.commit()
    assert eid in [e['id'] for e in m.store.recover_inbox_events()]


def claimed_then_cut_off(m, req, choice='yes', option='create'):
    """The answer claimed the request (approved) and the process stopped before its run began."""
    eid = write_event(m, req, choice, option=option)
    m.perform_confirmed = AsyncMock()

    async def before():
        await take(m, eid)
        await settle_tasks()
    asyncio.run(before())
    del m.perform_confirmed
    assert m.store.get_request(req.id).state == 'approved'
    restart(m, eid)
    return eid


def send_presses(m, rid):
    return list(m.store.send_presses(rid))


def test_a_redelivered_press_after_a_late_refusal_is_never_carried_out(m, monkeypatch):
    monkeypatch.setattr(sendpress, 'is_email_call', lambda tool, args, manager=None, req=None: tool == GMAIL)
    req, body = held(m, tool=GMAIL, args=EMAIL)
    t = tap(req, 'yes', body)
    sendpress.record(m.store, req, surface=sendpress.TELEGRAM_CARD)       # his Send, recorded at the tap
    ev = cardanswer.fields(req, choice='yes', option='send',
                           origin={'surface': 'telegram card', 'chat': f'tg:{OWNER_TG}', 'message': str(500 + req.id),
                                   'by': 'Owner', 'press_id': cardanswer.tap_press_id(t)})
    eid = m.store.insert_inbox_event(cardanswer.lane(req.id), cardanswer.SOURCE, cardanswer._key(ev), 'answer', '',
                                     {cardanswer.FIELD: ev}, kind='answer', lane=cardanswer.lane(req.id))
    m.store._db.execute('UPDATE inbox_events SET created_at=? WHERE id=?',
                        (time.time() - limithold.ALONE_SECONDS - 60, eid))
    m.store._db.commit()
    assert asyncio.run(take(m, eid)).get('late')
    assert all(p['used_at'] for p in send_presses(m, req.id))           # the late press is used up

    async def again():
        out = await askcard.tap(m, t)                                     # the chat service delivers it again
        await settle_tasks()
        return out
    out = asyncio.run(again())
    assert out['result'] == 'duplicate'
    assert len(events(m, req.id)) == 1 and len(send_presses(m, req.id)) == 1   # no new event, no new press
    assert m.calls['perform'] == [] and m.store.get_request(req.id).state == 'pending'


def test_a_redelivery_that_leaves_the_request_pending_decides_nothing_again(m, monkeypatch):
    req, body = held(m)
    decided = AsyncMock(return_value={'ok': False, 'state': 'pending', 'error': 'Still waiting.'})
    m.decide_request = decided
    asyncio.run(askcard.tap(m, tap(req, 'yes', body)))
    again = asyncio.run(askcard.tap(m, tap(req, 'yes', body)))
    assert again['result'] == 'duplicate' and decided.await_count == 1 and len(events(m, req.id)) == 1


def test_a_merge_cut_off_between_its_claim_and_its_run_runs_once(m, monkeypatch):
    from inkbox_claude.gate import codework
    merged = []

    async def perform_merge(manager, req, args):
        merged.append(dict(args))
        return {'ok': True, 'summary': 'Merged.'}
    monkeypatch.setattr(codework, 'perform_merge', perform_merge)
    monkeypatch.setattr('inkbox_claude.gate.goalbeat.after_yes', AsyncMock(return_value='Merged.'))
    req, _ = held(m, tool=codework.MERGE_TOOL, args={'repo': 'example/app', 'pr': 7})
    eid = claimed_then_cut_off(m, req, option='merge')

    async def after():
        out = await take(m, eid)
        await settle_tasks()
        return out
    out = asyncio.run(after())
    assert out.get('resumed') and merged == [{'repo': 'example/app', 'pr': 7}]
    assert m.store.get_request(req.id).state == 'done'


def email_send(m, monkeypatch):
    from inkbox_claude.gate import outcomes
    sent = []

    async def send_message(args, manager, request, **kw):
        sent.append(dict(args))
        return 'Sent to Dana Lee.'
    monkeypatch.setattr(outcomes, 'send_message', send_message)
    monkeypatch.setattr(sendpress, 'is_email_call',
                        lambda tool, args, manager=None, req=None: tool == outcomes.SEND_TOOL)
    args = {'to': 'dana.lee@example.com', 'mode': 'email', 'subject': 'Venue walkthrough', 'text': 'Thursday works.'}
    req, _ = held(m, tool=outcomes.SEND_TOOL, args=args)
    return req, sent


def test_an_email_cut_off_between_its_claim_and_its_run_goes_once_on_its_one_press(m, monkeypatch):
    req, sent = email_send(m, monkeypatch)
    sendpress.record(m.store, req, surface=sendpress.TELEGRAM_CARD)
    eid = claimed_then_cut_off(m, req, option='send')

    async def after():
        out = await take(m, eid)
        await settle_tasks()
        m.store._db.execute("UPDATE inbox_events SET status='pending' WHERE id=?", (eid,))
        m.store._db.commit()
        again = await take(m, eid)
        await settle_tasks()
        return out, again
    out, again = asyncio.run(after())
    assert out.get('resumed') and again.get('replayed')
    assert len(sent) == 1
    [press_row] = send_presses(m, req.id)
    assert press_row['used_at'] and press_row['used_by']


def test_an_email_with_no_press_of_send_never_goes_even_on_a_resume(m, monkeypatch):
    """Only sendpress.guard stands between a resumed approval and the send: no press on record, nothing goes."""
    req, sent = email_send(m, monkeypatch)
    eid = write_event(m, req, 'yes', option='send')
    assert m.store.claim_confirmation(req.id)                             # approved, with no press of Send
    m.store.note_inbox_decision([eid], cardanswer.HANDED, {'at': time.time(), 'state': 'pending'})
    restart(m, eid)

    async def after():
        out = await take(m, eid)
        await settle_tasks()
        return out
    assert asyncio.run(after()).get('resumed')
    assert sent == [] and m.store.get_request(req.id).state == 'failed'


def test_a_scheduled_request_cut_off_after_its_claim_is_left_to_its_own_recovery(m):
    req, _ = held(m)
    m.store._db.execute('UPDATE requests SET schedule_id=? WHERE id=?', (41, req.id))
    m.store._db.commit()
    eid = claimed_then_cut_off(m, m.store.get_request(req.id))
    out = asyncio.run(take(m, eid))
    assert out.get('replayed') and not out.get('resumed')
    assert m.calls['perform'] == [] and m.store.get_request(req.id).state == 'approved'


def test_answers_wait_for_the_restart_recovery_before_they_are_taken(m):
    req, body = held(m)
    eid = write_event(m, req, 'yes', option='create')
    inbox = inbox_for(m, answers_open=False)

    async def run():
        inbox.recover()
        inbox.wake(cardanswer.lane(req.id))
        await settle_tasks()
        held_back = (m.store.inbox_event(eid)['status'], list(m.calls['perform']))
        inbox.open_answers()                                              # the recovery has run
        await asyncio.gather(*inbox.tasks.values())
        await settle_tasks()
        return held_back
    held_back = asyncio.run(run())
    assert held_back == ('pending', [])
    assert m.store.inbox_event(eid)['status'] == 'done' and len(m.calls['perform']) == 1


def test_the_gateway_opens_answers_only_after_the_restart_recovery():
    import inspect
    from inkbox_claude.gateway import InkboxGateway
    init, run = inspect.getsource(InkboxGateway.__init__), inspect.getsource(InkboxGateway.run)
    assert 'self._answers_open = False' in init
    assert run.index('recover_interrupted()') < run.index('self._answers_open = True') < run.index('open_answers()')
    assert 'self._new_inbox()' in run
    assert 'answers_open=getattr(self, "_answers_open", True)' in inspect.getsource(InkboxGateway._new_inbox)


def test_a_press_the_inbox_cannot_start_is_taken_in_place_once(m, monkeypatch):
    req, body = held(m)
    inbox = inbox_for(m)

    def broken_wake(*a, **kw):
        raise RuntimeError('no worker')
    monkeypatch.setattr(inbox, 'wake', broken_wake)

    async def run():
        out = await askcard.tap(m, tap(req, 'yes', body))
        await settle_tasks()
        return out
    out = asyncio.run(run())
    assert out['result'] == 'approved' and m.calls['answers'][0] == 'Started'
    [event] = events(m, req.id)
    assert event['status'] == 'done' and len(m.calls['perform']) == 1


def test_an_answer_slower_than_the_wait_is_settled_by_its_decide_step(m, monkeypatch):
    monkeypatch.setattr(cardanswer, 'WAIT_S', 0.05)
    from inkbox_claude.gate import referent
    req, body = held(m)
    inbox_for(m)

    async def slow_draft(manager, session, r, **kw):
        await asyncio.sleep(0.3)
        manager.store.set_state(r.id, 'drafted')
        return 'In your drafts.'
    monkeypatch.setattr(referent, 'make_draft', slow_draft)

    async def run():
        out = await askcard.tap(m, tap(req, 'draft', body))
        await asyncio.sleep(0.5)
        await settle_tasks()
        return out
    out = asyncio.run(run())
    assert out['result'] == 'queued' and m.calls['answers'] == ['']
    assert m.store.get_request(req.id).state == 'drafted'
    assert any(e[2].endswith(referent.DRAFTED_LINE) for e in m.calls['edits'])   # the card shows it, no buttons


def test_a_console_answer_slower_than_the_wait_is_in_progress_never_refused(m, monkeypatch):
    monkeypatch.setattr(cardanswer, 'WAIT_S', 0.05)
    req, _ = held(m)
    inbox_for(m)
    real = type(m).decide_request

    async def slow(self_or_rid, *a, **kw):
        await asyncio.sleep(0.3)
        return await real(m, self_or_rid, *a, **kw)
    m.decide_request = slow

    async def run():
        out = await api.decide_request(m, {'id': req.id, 'decision': 'yes'})
        await asyncio.sleep(0.5)
        await settle_tasks()
        return out
    out = asyncio.run(run())
    assert out['ok'] is True and out['in_progress'] is True and out['state'] == 'in progress'
    assert m.store.get_request(req.id).state == 'done' and len(m.calls['perform']) == 1


def test_an_error_inside_the_decide_step_is_answered_once_and_the_lane_goes_on(m, monkeypatch):
    req, body = held(m)
    inbox = inbox_for(m)
    real = type(m).decide_request
    calls = []

    async def once_broken(rid, *a, **kw):
        calls.append(rid)
        if len(calls) == 1:
            raise RuntimeError('engine away')
        return await real(m, rid, *a, **kw)
    m.decide_request = once_broken

    async def run():
        first = await askcard.tap(m, tap(req, 'yes', body))
        await settle_tasks()
        second = await askcard.tap(m, {**tap(req, 'yes', body), 'id': 'the-next-press'})
        await settle_tasks()
        return first, second
    first, second = asyncio.run(run())
    assert first['result'] == 'already' and cardanswer.FAILED in m.calls['answers'][0]
    assert second['result'] == 'approved'
    statuses = [e['status'] for e in events(m, req.id)]
    assert statuses == ['failed', 'done'] and len(calls) == 2 and len(m.calls['perform']) == 1
    assert not inbox.tasks or all(t.done() for t in inbox.tasks.values())


def test_a_choice_button_on_a_held_request_is_an_answer_event(m):
    from inkbox_claude.gate import followbuttons
    req, _ = held(m)
    meta = {'telegram_buttons': [[{'text': 'Yes', 'callback_data': f'which:{req.id}:yes'}]], 'owner_instruction': ''}
    row = m.store.add_outbox(f'tg:{OWNER_TG}', f'tg:{OWNER_TG}', 'telegram', 'Which one?', meta, 'notice')
    m.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:{OWNER_TG}:900')
    t = {'id': 'choice-press', 'from_id': OWNER_TG, 'is_bot': False, 'chat_id': OWNER_TG, 'chat_type': 'private',
         'message_id': '900', 'data': f'which:{req.id}:yes'}

    async def run():
        await followbuttons.tap(m, t)
        await settle_tasks()
    asyncio.run(run())
    [event] = events(m, req.id)
    ev = fields_of(event)
    assert ev['origin']['surface'] == 'telegram choice' and ev['choice'] == 'yes'
    assert len(m.calls['perform']) == 1


def test_run_on_the_usage_limit_card_is_an_answer_event(m, monkeypatch):
    from inkbox_claude.gate import limithold
    ran = []

    async def run_one(manager, rid):
        ran.append(rid)
        return True
    monkeypatch.setattr(limithold, 'run_one', run_one)
    monkeypatch.setattr(limithold, '_refresh_card', AsyncMock())
    req, _ = held(m)
    m.store.set_state(req.id, 'pending', status={**req.status, 'hold_reason': limithold.REASON,
                                                  'held_at': time.time(), limithold.CARD_KEY: True})
    t = {'id': 'limit-press', 'from_id': OWNER_TG, 'is_bot': False, 'chat_id': OWNER_TG, 'chat_type': 'private',
         'message_id': '901', 'data': f'{limithold.CARD_RUN}{req.id}'}

    async def run():
        out = await limithold.tap(m, t)
        await settle_tasks()
        return out
    assert asyncio.run(run())['result'] == 'run'
    [event] = events(m, req.id)
    assert fields_of(event)['choice'] == cardanswer.LIMIT_RUN and ran == [req.id]
    assert (m.store.get_request(req.id).status or {}).get('limit_run_by_owner') is True
