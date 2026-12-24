"""A request waits for the owner's yes only once he was asked for it, and no message says one does unless its card or
question is open. Enforced as every run ends and at the one place every message passes. Every person here is invented."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import outcomes, replynotice, workactions, workers, yescheck
from test_his_own_ask_starts_an_agent import DECK, ask, fake_work, gate  # noqa: F401
from test_prepare import manager  # noqa: F401

THEIRS = dict(sender='telegram:5550002', chat='tg:5550002')
CALL = {'tool': workactions.START_AGENT, 'args': {**DECK, 'model': 'opus'}, 'kind': 'agent', 'about': []}


@pytest.fixture
def outbox(gate):  # noqa: F811
    """The real record of what was handed to a channel: a card sent leaves its row, as manager.send does."""
    gate._outbox_enabled = lambda: True

    async def send(text, *, ask=None, **kw):
        gate.store.add_outbox('tg:42', 'tg:42', 'telegram', text, {'ask_request_id': int(ask)} if ask else {}, 'approval')
    gate.send_to_approver = AsyncMock(side_effect=send)
    return gate


def run(m, req, status):
    m._run_executor = AsyncMock(return_value=status)
    asyncio.run(m._execute(req, notify=False))
    asyncio.run(yescheck.at_run_end(m, req.id))
    return m.store.get_request(req.id)


def cards(m):
    return [c for c in m.send_to_approver.call_args_list if c.kwargs.get('ask')]


def test_a_held_launch_ends_with_exactly_one_card(outbox):
    req = ask(outbox, status={'confirm': CALL}, **THEIRS)
    fresh = run(outbox, req, {'ok': False, 'held': True, 'outcome': 'held', 'confirm': CALL})
    assert fresh.state == 'pending' and len(cards(outbox)) == 1 and yescheck.asked(outbox, req.id)


@pytest.mark.parametrize('state', ['waiting', 'pending'])
def test_a_request_left_waiting_with_no_card_gets_it_as_the_run_ends(outbox, state):
    req = ask(outbox, status={'confirm': CALL, 'outcome': 'held'}, **THEIRS)
    outbox.store.set_state(req.id, state)
    asyncio.run(yescheck.at_run_end(outbox, req.id))
    asyncio.run(yescheck.at_run_end(outbox, req.id))
    assert outbox.store.get_request(req.id).state == 'pending' and len(cards(outbox)) == 1


def test_a_card_that_carries_another_requests_button_asks_about_both(outbox):
    req = ask(outbox, status={'confirm': CALL}, **THEIRS)
    outbox.store.set_state(req.id, 'pending')
    assert not yescheck.asked(outbox, req.id)
    outbox.store.add_outbox('tg:42', 'tg:42', 'telegram', 'One card.', {'ask_request_id': 9001, 'card_asks': [req.id]},
                            'approval')
    assert yescheck.asked(outbox, req.id) and not yescheck.asked(outbox, req.id * 10 + 1)
    asyncio.run(yescheck.at_run_end(outbox, req.id))
    assert not cards(outbox)


def test_his_own_launch_left_waiting_simply_starts(outbox, monkeypatch):
    start = AsyncMock(return_value=workers.WorkResult('job', 'failed', error='an invented stop'))
    monkeypatch.setattr(workers, 'start', start)
    req = ask(outbox, status={'confirm': CALL, 'outcome': 'held'})
    outbox.store.set_state(req.id, 'waiting')

    async def end():
        await yescheck.at_run_end(outbox, req.id)
        for task in list(workactions._launches):
            await task
    asyncio.run(end())
    start.assert_awaited_once()
    assert outbox.store.get_request(req.id).state == 'done' and not cards(outbox)


@pytest.mark.parametrize('how', ['raises', 'is swallowed'])
def test_a_card_that_cannot_be_sent_stops_the_wait_and_he_is_told(outbox, how):
    said = []

    async def send(text, *, ask=None, **kw):
        if not ask:
            said.append(text)
        elif how == 'raises':
            raise RuntimeError('an invented channel failure')
        else:
            yescheck.note_sent(outbox, ask, 0)      # what the real send notes when nothing reached a channel
    outbox.send_to_approver = AsyncMock(side_effect=send)
    fresh = run(outbox, ask(outbox, **THEIRS), {'ok': False, 'held': True, 'outcome': 'held', 'confirm': CALL})
    assert fresh.state == 'failed' and len(cards(outbox)) == 2
    assert len(said) == 1 and 'could not be sent' in said[0]


def test_the_real_send_notes_an_ask_that_left_nothing_on_any_channel(outbox):
    from inkbox_claude.gate.manager import GateSessionManager
    assert GateSessionManager.send_to_approver.__wrapped__ and GateSessionManager.deliver_late_result.__wrapped__
    req = ask(outbox, **THEIRS)

    @yescheck.notes_the_ask
    async def send(m, text, *, ask=None, row=False):
        if row:
            m.store.add_outbox('tg:42', 'tg:42', 'telegram', text, {'ask_request_id': ask}, 'approval')
    asyncio.run(send(outbox, 'A card.', ask=req.id))                # suppressed: no error, and no row
    assert outbox._asks_sent == {req.id: False}
    asyncio.run(send(outbox, 'A card.', ask=req.id, row=True))
    assert outbox._asks_sent == {req.id: True}


def test_an_earlier_card_never_stands_for_a_later_one_that_failed(outbox):
    req = ask(outbox, **THEIRS)
    yescheck._notes(outbox)[req.id] = True
    outbox.send_to_approver = AsyncMock(side_effect=[RuntimeError('an invented channel failure'), None])
    fresh = run(outbox, req, {'ok': False, 'held': True, 'outcome': 'held', 'confirm': CALL})
    assert fresh.state == 'pending' and len(cards(outbox)) == 2


def test_a_card_that_fails_once_goes_on_the_second_try(outbox):
    good, calls = outbox.send_to_approver.side_effect, []

    async def send(text, **kw):
        calls.append(text)
        if len(calls) > 1:
            await good(text, **kw)
        yescheck.note_sent(outbox, kw['ask'], 0)
    outbox.send_to_approver = AsyncMock(side_effect=send)
    fresh = run(outbox, ask(outbox, **THEIRS), {'ok': False, 'held': True, 'outcome': 'held', 'confirm': CALL})
    assert fresh.state == 'pending' and len(cards(outbox)) == 2


def test_a_refused_reply_card_he_was_told_about_is_not_sent_again(outbox):
    req = ask(outbox, status={'confirm': CALL, replynotice.NOTICE_KEY: 1.0}, **THEIRS)
    outbox.store.set_state(req.id, 'pending')
    asyncio.run(yescheck.at_run_end(outbox, req.id))
    assert not cards(outbox)


def held_message(m, origin, label='Dana Lee'):
    held = {'target': 'tg:9', 'text': 'Hello.', 'mode': 'telegram', 'meta': {}, 'for_request': origin.id, 'label': label}
    req = ask(m, text=f'Held message to {label}')
    m.store.set_state(req.id, 'pending', status={'held_message': held})
    return req


def test_a_run_waits_on_its_held_messages_and_is_done_once_they_are_answered(outbox):
    req = ask(outbox, status={'held_sends': [{'to': 'Dana Lee'}], 'outcome': 'held'})
    outbox.store.set_state(req.id, 'waiting')
    message = held_message(outbox, req)
    asyncio.run(yescheck.at_run_end(outbox, req.id))
    assert outbox.store.get_request(req.id).state == 'waiting'
    outbox.store.set_state(message.id, 'done')          # answered while the run was still going
    asyncio.run(yescheck.at_run_end(outbox, req.id))
    assert outbox.store.get_request(req.id).state == 'done' and not cards(outbox)


# ---- what a message may say --------------------------------------------------------------------------------------

FALSE = ['The harbour deck is waiting for your yes on its own card.', 'The deck brief is held for your approval.',
         'Nothing starts before your yes.', "The agent is on hold until I get your OK."]


@pytest.mark.parametrize('claim', FALSE)
def test_a_false_claim_never_goes_out(outbox, claim):
    req = ask(outbox)
    stranded = ask(outbox, status={'confirm': CALL, 'outcome': 'held'})
    outbox.store.set_state(stranded.id, 'waiting')              # waiting, but nobody was asked: it is no card
    assert yescheck.no_false_wait(outbox, f'I read the notes. {claim} The brief is ready.', req.id) == \
        'I read the notes. The brief is ready.'
    assert yescheck.no_false_wait(outbox, claim, req.id) == yescheck.NOTHING_WAITS


@pytest.mark.parametrize('claim', FALSE)
def test_the_same_sentence_is_kept_while_its_card_is_open(outbox, claim):
    req = ask(outbox)
    outbox.store.set_state(ask(outbox, status={'confirm': CALL}).id, 'pending')
    assert yescheck.no_false_wait(outbox, claim, 0) == claim
    own = ask(outbox, status={'confirm': CALL}, **THEIRS)       # a run that just held its call: its card follows
    assert yescheck.no_false_wait(outbox, claim, own.id) == claim
    held_message(outbox, req)
    assert yescheck.no_false_wait(outbox, claim, req.id) == claim


@pytest.mark.parametrize('text', [
    'The deck is ready.', 'Dana is waiting for your reply.', 'I need your address.', 'Is it waiting for your yes?',
    'You got a yes from Dana.', 'I am answering it, and anything that needs your yes comes as its own text.',
    'If it is a send, it is held for your yes.', 'That change needs your yes first.', '<blockquote>It is waiting for your approval.</blockquote>\nDana wrote that.'])
def test_other_sentences_are_never_touched(outbox, text):
    assert yescheck.no_false_wait(outbox, text, ask(outbox).id) == text


def test_the_gateways_own_status_line_is_kept(outbox):
    outbox.store.set_state(ask(outbox, status={'confirm': CALL}).id, 'pending')
    for line in ('Several cards are waiting on your yes', 'A card is waiting on your yes',
                 'The message to Bo is still waiting for your yes or no.'):
        assert yescheck.no_false_wait(outbox, line) == line


def test_a_step_of_a_build_may_say_its_builds_merge_waits(outbox):
    build = ask(outbox, status={'confirm': {'tool': 'mcp__host__merge_pr', 'args': {}}})
    outbox.store.set_state(build.id, 'pending')
    outbox.store._db.execute("UPDATE requests SET summary='Donors panel', original_message='x' WHERE id=?", (build.id,))
    step = ask(outbox, status={'action_parent_id': build.id})
    said = 'The combined change is built and waits for your yes to merge.'
    assert yescheck.no_false_wait(outbox, said, step.id) == said
    outbox.store.set_state(build.id, 'done')
    assert yescheck.no_false_wait(outbox, said, step.id) == yescheck.NOTHING_WAITS


def test_an_unrelated_card_does_not_make_the_claim_true(outbox):
    req = ask(outbox)
    other = ask(outbox, text='Book the dentist')
    outbox.store.set_state(other.id, 'pending', status={'confirm': {'tool': 'mcp__crm__delete_row', 'args': {}}})
    outbox.store._db.execute("UPDATE requests SET summary='Dentist visit' WHERE id=?", (other.id,))
    assert yescheck.false_claims(outbox, FALSE[0], req.id)


def test_a_run_is_told_what_is_true_instead(outbox, monkeypatch):
    yescheck._SENT_BACK.clear()
    req = ask(outbox)
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: {
        'owner': True, 'mode': 'telegram', 'target': 'tg:42', 'who': 'Robin', 'requester': True, 'meta': {},
        'record': 'tg:42'})
    monkeypatch.setattr(outcomes, 'enabled', lambda: True)
    outbox.send = AsyncMock(return_value='sent')
    said = asyncio.run(outcomes.send_message({'to': 'requester', 'text': FALSE[0]}, outbox, req))
    assert said.startswith('Not sent.') and 'never asked' in said
    said = asyncio.run(outcomes.send_message({'to': 'requester', 'text': 'It needs your go-ahead.'}, outbox, req))
    assert said.startswith('Not sent.')
    outbox.send.assert_not_called()
