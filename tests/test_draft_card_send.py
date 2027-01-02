"""A draft card offers the writes its mailbox allows, carried out only by the existing press-and-guard path
(gate/readycard.py draft_card_call, gate/replydraft.py call_args, gate/sendpress.py).

The owner, 2026-12-18: "whenever it suggests i respond to an email, i want the response to already be drafted and
attached in the message like a respond with", and of sending: "dont send without my approval ever", "like i have to
hit the button", "and this needs to be like enforced in code".

A draft card is the card an email gets when no prepared run held a write for its reply (the run failed, timed out,
held nothing usable, was over the reply limit). Its reply is finished, so the card offers Send and Draft whenever its
mailbox can do them: the call is built by code from the reply the card shows, stored as the request's held call, and
carried out only by the path every held email already takes. Made-up people, mailboxes and addresses only; nothing is
sent anywhere and no draft is saved in any real account."""
from __future__ import annotations

import asyncio

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (askcard, emailcard, hosttools, jevagent, prepare, readycard, replydraft, sendpress)
from inkbox_claude.gate import scopes as scopes_mod
from tests import test_ready_card as RC
from tests.test_arrive import _world  # noqa: F401
from tests.test_askcard import OWNER_TG, STRANGER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_draft_button import held_reply  # noqa: F401
from tests.test_prepare import manager  # noqa: F401
from tests.test_ready_card import _work_first  # noqa: F401
from tests.test_referent import owner  # noqa: F401

SERVER = 'example-google'
SEND = f'mcp__{SERVER}__send_gmail_message'
DRAFT = f'mcp__{SERVER}__draft_gmail_message'
READS = [f'mcp__{SERVER}__search_gmail_messages', f'mcp__{SERVER}__get_gmail_message_content',
         f'mcp__{SERVER}__get_gmail_thread_content']
ACCOUNT = 'sam@example.com'
REPLY = dict(RC.OFFER['response'])
SHAPED = {'user_google_email': ACCOUNT, 'to': 'Dana Lee <dana@example.com>', 'subject': 'Re: Vendor rating',
          'body': RC.BODY, 'thread_id': 'thread-vendor-1'}
EDITED = {**REPLY, 'body': 'Hi Dana,\n\nThe scope comes on Friday, with the rating column already added.\n\nBest,\nSam'}
BLANK = {**REPLY, 'body': 'Hi Dana,\n\nHappy to add the rating column. I can send the scope by [the day you can send '
                          'the scope].\n\nBest,\nSam'}


def mailbox(monkeypatch, tools):
    """The email's mailbox with exactly these tools in the scopes a prepared run is given, on its known account."""
    monkeypatch.setitem(scopes_mod.SCOPES, 'test_work_mail', {'tools': list(tools)})
    monkeypatch.setattr(prepare, 'scopes_for', lambda source, item: ['test_work_mail'])
    monkeypatch.setattr(prepare, 'account_for', lambda item: (SERVER, ACCOUNT)
                        if str((item or {}).get('key') or '').startswith(f'{SERVER}:') else ('', ''))


@pytest.fixture
def engine(held_reply, monkeypatch):
    """The other engine as the carrying-out point: its real confirm path and point B, with the mail connection
    replaced by a recorder (nothing leaves)."""
    m = held_reply
    sent = []

    async def mcp_text(self, name, args):
        sent.append((name, dict(args)))
        return 'Email sent! Message ID: msg-out-1'
    monkeypatch.setattr(jevagent.ToolBox, '_mcp_text', mcp_text)
    m.jev_agent = jevagent.JevAgent(inkbox_server=None, router=None, mcp_config={}, manager=m)
    m.sent = sent
    return m


def draft_card(m, response=None):
    """An email's work that could not be prepared (the run timed out): its one card is the draft card."""
    req, _ = RC.ready_request(m, tool='', ready=None, finish=False)
    if response is not None:
        p = dict(m.store.get_request(req.id).status['prepare'])
        p['item'] = {**p['item'], replydraft.ITEM_KEY: dict(response)}
        m.store.put_status(req.id, 'prepare', p)
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {'ok': False, 'error': 'timed out'}))
    fresh = m.store.get_request(req.id)
    assert readycard.draft_card(fresh) and fresh.state == 'pending'
    return fresh


def shown(m, req):
    text, markup, _, _ = askcard.render_card('', req.id, 'telegram', req=req, manager=m)
    return telegram.visible(text), [b['text'] for row in markup or [] for b in row]


async def settle():
    for _ in range(30):
        await asyncio.sleep(0.01)


def tap(m, req, choice, **kw):
    text = askcard.render_card('', req.id, 'telegram', req=m.store.get_request(req.id), manager=m)[0]
    msg_id = kw.pop('msg_id', '55')
    deliver_card(m, req.id, text, msg_id=msg_id)

    async def go():
        out = await askcard.tap(m, tap_of(req.id, choice, text=text, msg_id=msg_id, **kw))
        await settle()
        return out
    return asyncio.run(go())


def nothing_written(m):
    assert getattr(m, 'sent', []) == []
    assert not m.caller.perform.await_count
    assert m.referent_mail.made == []


def email_of(args):
    """An email call's To, Cc, Subject and body, by address."""
    from email.utils import getaddresses
    msg = replydraft.from_message(emailcard.from_call(args)) or {}

    def addrs(people):
        return sorted(a.lower() for _, a in getaddresses(list(people or [])))
    return addrs(msg.get('to')), addrs(msg.get('cc')), msg.get('subject'), (msg.get('body') or '').strip()


# ---------------------------------------------------------------------------------------------
# the buttons are the writes the mailbox allows
# ---------------------------------------------------------------------------------------------

def test_a_mailbox_that_can_send_and_draft_gives_send_draft_edit_skip(engine, monkeypatch):
    m = engine
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = draft_card(m)
    text, labels = shown(m, req)
    assert labels == ['Send', 'Draft', 'Edit', 'Skip']
    assert replydraft.NOT_CHECKED in text                        # what he is sending was made from the email alone
    assert 'allows no' not in text
    assert len(text) <= askcard.CARD_ROOM
    # The held call is the mailbox's own send, built by code from the reply, in the email's thread.
    held = req.status['confirm']
    assert (held['tool'], held['args']) == (SEND, SHAPED)
    assert held['prepared'] and held['kind'] == 'send'
    assert sendpress.held_call(req) == (SEND, SHAPED)
    # The email in the held call is the email the card shows.
    c, d = readycard.call_of(req)
    on_card = readycard.draft_email(req, c, d, askcard.email_body(d.get('content')))
    card_mail = replydraft.from_message(on_card)
    assert email_of(SHAPED) == email_of({'to': card_mail['to'], 'cc': card_mail['cc'],
                                         'subject': card_mail['subject'], 'body': card_mail['body']})
    assert REPLY['body'].split('\n\n')[1] in text and 'To: Dana Lee' in text and 'Subject: Re: Vendor rating' in text
    # Nothing is sent and no draft is saved by making or rendering the card.
    for where in ('telegram', 'imessage', 'plain'):
        askcard.render_card('', req.id, where, req=req, manager=m)
    readycard.attachments(req, manager=m)
    nothing_written(m)
    assert sendpress.presses(m.store, req.id) == []


def test_a_mailbox_that_can_only_draft_gives_draft_edit_skip(held_reply, monkeypatch):
    m = held_reply
    mailbox(monkeypatch, READS + [DRAFT])
    req = draft_card(m)
    text, labels = shown(m, req)
    assert labels == ['Draft', 'Edit', 'Skip']
    assert 'This mailbox allows no send from here' in text and replydraft.NOT_CHECKED in text
    assert req.status['confirm']['tool'] == DRAFT and req.status['confirm']['args'] == SHAPED
    assert not sendpress.held_email(m, req)                      # holding a draft is never a send
    nothing_written(m)
    # Draft saves exactly that draft through the existing Draft path, and the card settles saying where.
    assert tap(m, req, 'draft')['result'] == 'drafted'
    assert m.referent_mail.made == [(DRAFT, SHAPED)]
    m.caller.perform.assert_not_awaited()
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'drafted'
    toast = m.calls['answers'][-1]
    assert 'Example email drafts' in toast and 'dana@example.com' in toast and toast.endswith('Nothing was sent.')
    assert f'#{req.id}' not in toast and 'thread-vendor-1' not in toast and 'msg-ex-1' not in toast


def test_a_mailbox_that_can_do_neither_keeps_edit_skip_and_the_line(held_reply, monkeypatch):
    m = held_reply
    mailbox(monkeypatch, READS)
    req = draft_card(m)
    text, labels = shown(m, req)
    assert labels == ['Edit', 'Skip']
    assert 'This mailbox allows no draft or send from here' in text
    assert 'confirm' not in req.status and readycard.draft_only(req)
    assert asyncio.run(m.decide_request(req.id, 'yes', source='telegram card'))['ok'] is False
    nothing_written(m)


def test_a_reply_with_a_blank_offers_no_send_and_no_draft_until_edit_fills_it(engine, monkeypatch):
    m = engine
    from unittest.mock import AsyncMock
    m.execute = AsyncMock()
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = draft_card(m, response=BLANK)
    text, labels = shown(m, req)
    assert labels == ['Edit', 'Skip']
    assert 'Left blank: the day you can send the scope' in text
    assert 'confirm' not in req.status and sendpress.held_call(req) is None
    assert asyncio.run(m.decide_request(req.id, 'send', source='telegram card'))['ok'] is False
    # Edit: his words fill it; the run's reply comes back whole, and its card offers Send and Draft.
    req2 = edited(m, req, 'The scope goes out Friday', EDITED)
    text2, labels2 = shown(m, req2)
    assert labels2 == ['Send', 'Draft', 'Edit', 'Skip']
    assert 'Left blank' not in text2 and 'The scope comes on Friday' in text2
    assert req2.status['confirm']['args']['body'] == EDITED['body']
    nothing_written(m)


def test_call_args_never_shape_a_reply_that_cannot_go_out_as_it_is():
    known = [['Dana Lee', 'dana@example.com']]
    assert replydraft.call_args(REPLY, account=ACCOUNT, thread='t-1')['to'] == 'Dana Lee <dana@example.com>'
    assert replydraft.call_args(BLANK, account=ACCOUNT) is None                       # a blank
    assert replydraft.call_args(REPLY, account='') is None                             # no account known
    assert replydraft.call_args({**REPLY, 'subject': ''}, account=ACCOUNT) is None     # no subject
    by_name = {**REPLY, 'to': ['Dana Lee'], 'cc': ['Rosa Vance']}
    assert replydraft.call_args(by_name, account=ACCOUNT, known=known) is None         # Rosa has no address
    got = replydraft.call_args({**by_name, 'cc': []}, account=ACCOUNT, known=known)
    assert got['to'] == 'Dana Lee <dana@example.com>' and 'cc' not in got
    assert set(replydraft.call_args({**REPLY, 'cc': ['rosa@example.com']}, account=ACCOUNT, thread='t-1')) == {
        'user_google_email', 'to', 'cc', 'subject', 'body', 'thread_id'}


# ---------------------------------------------------------------------------------------------
# Send: one press, one send, exactly the email the card shows
# ---------------------------------------------------------------------------------------------

def test_his_press_of_send_sends_exactly_that_email_once(engine, monkeypatch):
    m = engine
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = draft_card(m)
    out = tap(m, req, 'yes')
    assert out['result'] == 'approved' and out['option'] == 'send'
    press = sendpress.presses(m.store, req.id)
    assert len(press) == 1 and press[0]['surface'] == sendpress.TELEGRAM_CARD
    assert press[0]['fingerprint'] == sendpress.fingerprint(SEND, SHAPED) and press[0]['used_at']
    assert len(m.sent) == 1
    tool, args = m.sent[0]
    assert tool == SEND and email_of(args)[:3] == email_of(SHAPED)[:3]
    assert args['body'].startswith(RC.BODY.split('\n\n')[0]) and args['thread_id'] == 'thread-vendor-1'
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'done'
    # The card settles the way a ready card does: what was sent, to whom, from which mailbox; no identifier.
    line = m.calls['answers'][-1]
    assert line == 'Sent to Dana Lee from your Example email.'
    assert m.calls['edits'][-1][2].endswith(line)
    # A second attempt is refused: the card is settled, and the carrying-out point has no unused press.
    assert tap(m, req, 'yes', msg_id='56')['result'] == 'already'
    assert len(sendpress.presses(m.store, req.id)) == 1          # a settled card writes no second press
    assert sendpress.guard(m, fresh, SEND, SHAPED, by='test') == sendpress.REFUSED
    token = sendpress.carrying(fresh)
    try:
        assert asyncio.run(m.jev_agent.perform(SEND, dict(SHAPED)))['ok'] is False
    finally:
        sendpress.carried_done(token)
    assert len(m.sent) == 1


@pytest.mark.parametrize('word', ['yes', 'send it', 'send', 'go'])
def test_a_typed_go_ahead_sends_nothing_and_shows_the_card_again_once(engine, monkeypatch, word):
    m = engine
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = draft_card(m)
    before = m.send_to_approver.await_count
    out = asyncio.run(m.decide_request(req.id, word.split()[0], source='telegram'))
    assert out['ok'] is False and out.get('reshown')
    again = m.send_to_approver.await_args_list[before:]
    assert len(again) == 1 and again[0].kwargs.get('ask') == req.id
    assert replydraft.NOT_CHECKED in telegram.visible(again[0].args[0])
    assert m.store.get_request(req.id).state == 'pending'
    assert sendpress.presses(m.store, req.id) == []
    nothing_written(m)


def test_typed_send_it_through_the_words_path_sends_nothing(engine, monkeypatch):
    from types import SimpleNamespace
    from inkbox_claude.gate import referent
    m = engine
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = draft_card(m)
    assert asyncio.run(referent._act(m, SimpleNamespace(mode='telegram'), req, 'yes', 'send it'))
    assert m.store.get_request(req.id).state == 'pending'
    assert sendpress.presses(m.store, req.id) == []
    nothing_written(m)


@pytest.mark.parametrize('kw', [{'who': STRANGER_TG}, {'chat': '-100777', 'chat_type': 'group'}])
def test_a_press_by_someone_else_or_in_a_group_sends_nothing(engine, monkeypatch, kw):
    m = engine
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = draft_card(m)
    assert tap(m, req, 'yes', **kw)['result'] == 'refused'
    assert sendpress.presses(m.store, req.id) == []
    assert m.store.get_request(req.id).state == 'pending'
    nothing_written(m)


def test_the_carrying_out_point_alone_refuses_the_code_built_send_without_a_press(engine, monkeypatch):
    m = engine
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = draft_card(m)
    assert sendpress.is_email_call(SEND, SHAPED, m, req)
    assert sendpress.guard(m, req, SEND, SHAPED, by='test') == sendpress.REFUSED
    token = sendpress.carrying(req)
    try:
        assert asyncio.run(m.jev_agent.perform(SEND, dict(SHAPED)))['ok'] is False
    finally:
        sendpress.carried_done(token)

    async def through_the_box():
        async with jevagent.ToolBox(None, {}, manager=m, request=req) as box:
            return await box.call(SEND, dict(SHAPED))
    with pytest.raises(RuntimeError, match='Refused'):
        asyncio.run(through_the_box())
    assert m.sent == [] and sendpress.presses(m.store, req.id) == []


def test_draft_on_a_card_that_can_send_saves_the_draft_and_sends_nothing(held_reply, monkeypatch):
    m = held_reply
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = draft_card(m)
    assert tap(m, req, 'draft')['result'] == 'drafted'
    assert m.referent_mail.made == [(DRAFT, SHAPED)]                # the email the card shows, as a draft
    m.caller.perform.assert_not_awaited()
    assert sendpress.presses(m.store, req.id) == []
    assert m.store.get_request(req.id).state == 'drafted'
    assert m.calls['edits'][-1][2].endswith('Status: In your drafts, not sent')


# ---------------------------------------------------------------------------------------------
# Edit: the response changes, the held call is rebuilt, an earlier press no longer matches
# ---------------------------------------------------------------------------------------------

def edited(m, req, words, reply):
    """His Edit with `words` re-prepares the request; the run's reply comes back (deliver_result with its reply),
    and the draft card comes again from it."""
    out = asyncio.run(m.decide_request(req.id, 'edit', note=words, source='telegram card'))
    assert out['ok'], out
    m.store.set_state(req.id, 'running')
    got, problems = hosttools.result_inputs({'header': 'Reply to Dana Lee about the vendor rating is ready',
                                             'source': 'Dana Lee · email · 12:05 PM',
                                             'plan': ["Read Dana Lee's email of today in your work mailbox",
                                                      'Wrote the reply below with your change'],
                                             'result': reply['body'], 'reply': reply}, m.store.get_request(req.id))
    assert problems == [] and m.store.note_prepared_result(req.id, got)
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {'ok': True}))
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'pending' and readycard.draft_card(fresh)
    return fresh


def test_edit_rebuilds_the_call_and_an_earlier_press_does_not_match(engine, monkeypatch):
    from unittest.mock import AsyncMock
    m = engine
    m.execute = AsyncMock()
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = draft_card(m)
    sendpress.record(m.store, req, surface=sendpress.TELEGRAM_CARD)    # a press on the first card, never used
    assert tap(m, req, 'edit')['result'] == 'editing'
    again = edited(m, m.store.get_request(req.id), 'Say the scope comes on Friday', EDITED)
    new = dict(SHAPED, body=EDITED['body'])
    assert again.status['confirm']['args'] == new
    assert not sendpress.pressed(m.store, req.id, SEND, new)          # the earlier press was for the old email
    assert sendpress.guard(m, again, SEND, new, by='test') == sendpress.REFUSED
    text, labels = shown(m, again)
    assert labels == ['Send', 'Draft', 'Edit', 'Skip'] and 'The scope comes on Friday' in text
    assert replydraft.NOT_CHECKED not in text                         # the run read the records this time
    # The rebuilt card's Send sends the edited email, once.
    assert tap(m, again, 'yes', msg_id='57')['result'] == 'approved'
    assert len(m.sent) == 1 and m.sent[0][0] == SEND
    assert m.sent[0][1]['body'].startswith('Hi Dana,\n\nThe scope comes on Friday')
    assert email_of(m.sent[0][1])[:3] == email_of(new)[:3]


def test_a_held_call_that_is_not_the_one_built_from_the_reply_is_never_offered(held_reply, monkeypatch):
    m = held_reply
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = draft_card(m)
    status = dict(req.status)
    status['confirm'] = {**status['confirm'], 'args': {**SHAPED, 'to': 'sam.ortiz@example.com'}}
    m.store.set_state(req.id, 'pending', status=status)
    assert shown(m, m.store.get_request(req.id))[1] == ['Edit', 'Skip']
    nothing_written(m)
