"""A Draft button on email cards, and no draft until he taps it (the owner's rule, 2026-12-12): a held
email is saved to his drafts only when he taps Draft.

* A card holding an email send that referent.draft_call can turn into an exact draft carries
  Send / Draft / Skip / Edit (then Always allow and More), at most four buttons to a row, at rest
  and opened. Not on a held draft call, a text message or a merge.
* Tapping Draft is "put this in my drafts" for that card (referent.make_draft): the draft with the
  held fields exactly, the ask settled as drafted, the card showing the drafted line with no
  buttons, and no new message. Once; only the owner, only in his own chat. A draft that is not
  made leaves the card and its buttons, and the tap is answered with the one line.
* The save at hold time (gate/draftcopy.py) is behind GATE_DRAFT_ON_HOLD, off by default; a request
  that already carries a saved copy is still trashed on Send.

Invented people and example.com addresses only; a fake mail connection stands in for Gmail and
nothing is sent anywhere."""
import asyncio

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, codework, draftcopy, referent, settings
from tests.test_always_draft import (BODY, DRAFT, HELD, LABEL, SEND, Mail, _yes, face, hold,  # noqa: F401
                                     settle_tasks)
from tests.test_askcard import OWNER_TG, cards, tap_of  # noqa: F401
from tests.test_prepare import manager  # noqa: F401
from tests.test_referent import owner  # noqa: F401


@pytest.fixture
def held_reply(owner, monkeypatch):
    """The owner on Telegram with his mail connections, the switch at its default, Telegram recorded."""
    monkeypatch.delenv(draftcopy.ENABLED_KEY, raising=False)
    owner.events = []
    owner.mail_drafts = Mail(owner.events)
    owner.send_to_approver.side_effect = lambda *a, **k: owner.events.append('card')
    owner.calls['markups'] = []

    async def edit_message(chat_id, message_id, text, buttons=None, **kw):
        owner.calls['edits'].append((str(chat_id), str(message_id), text))
        owner.calls['markups'].append(buttons)
    monkeypatch.setattr(telegram, 'edit_message', edit_message)
    return owner


def deliver_opened(m, req, text, msg_id='55'):
    """What the gateway keeps for a card it sent, the opened card for More included."""
    body, markup, more = askcard.render(text, req.id, 'telegram', req=req, manager=m)
    meta = {'ask_request_id': req.id, 'telegram_buttons': markup, 'card_for': f'#{req.id}',
            'card_hash': askcard.card_hash(req), 'card_more': more}
    row = m.store.add_outbox(f'tg:{OWNER_TG}', f'tg:{OWNER_TG}', 'telegram', body, meta, 'approval')
    m.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:{OWNER_TG}:{msg_id}')
    return body


def rows_of(markup):
    return [[b['text'] for b in row] for row in markup or []]


def tap(m, req, choice, text, **kw):
    return asyncio.run(askcard.tap(m, tap_of(req.id, choice, text=text, **kw)))


def test_the_switch_is_off_by_default():
    spec = next(k for k in settings.KNOBS if k['name'] == 'GATE_DRAFT_ON_HOLD')
    assert spec['kind'] == 'bool' and spec['default'] is False
    assert draftcopy.ENABLED_KEY == 'GATE_DRAFT_ON_HOLD' and draftcopy.enabled() is False


# ---------------------------------------------------------------------------------------------
# (1) Send / Draft / Skip / Edit, at rest and opened, at most four to a row
# ---------------------------------------------------------------------------------------------

def test_a_held_reply_has_send_draft_skip_edit_at_rest_and_opened(held_reply, monkeypatch):
    m = held_reply
    # A short incoming message is whole at rest, so its card opens nothing and has no More.
    short_req, short_text = hold(m, deliver=False, n=7)
    _, markup, _, _ = askcard.render_card(short_text, short_req.id, 'telegram', req=short_req, manager=m)
    assert rows_of(markup) == [['Send', 'Draft'], ['Edit', 'Skip']]
    # A long one sits behind More: the rest of this test is about that card.
    import tests.test_always_draft as always_draft
    monkeypatch.setitem(always_draft.ITEM, 'gist', 'Can we walk the venue on Thursday, before the caterer comes? ' * 6)
    req, text = hold(m, deliver=False)
    deliver_opened(m, req, text)
    _, markup, opened, _ = askcard.render_card(text, req.id, 'telegram', req=req, manager=m)
    assert rows_of(markup) == [['Send', 'Draft', 'Edit'], ['Skip', 'More']]
    assert all(len(row) <= askcard.ROW_MAX == 3 for row in markup)
    assert [b['callback_data'] for row in markup for b in row][:4] == [f'ask:{req.id}:{c}' for c in ('yes', 'draft', 'edit', 'no')]
    # Asked to offer Always allow: never on an email (each one is his press of Send, gate/sendpress.py).
    _, markup, _, _ = askcard.render_card(text, req.id, 'telegram', always=True, req=req, manager=m)
    assert rows_of(markup) == [['Send', 'Draft', 'Edit'], ['Skip', 'More']]
    # Opened with More, and folded again: the same Draft button.
    out = tap(m, req, 'more', text)
    assert out['result'] == 'opened' and BODY in telegram.visible(m.calls['edits'][-1][2])
    assert rows_of(m.calls['markups'][-1]) == [['Send', 'Draft', 'Edit'], ['Skip', 'Hide']]
    assert tap(m, req, 'less', text)['result'] == 'folded'
    assert rows_of(m.calls['markups'][-1]) == [['Send', 'Draft', 'Edit'], ['Skip', 'More']]
    # iMessage has no buttons: nothing changes there.
    assert askcard.render_card(text, req.id, 'imessage', req=req, manager=m)[1] is None
    assert m.referent_mail.made == [] and m.mail_drafts.made == []


# ---------------------------------------------------------------------------------------------
# (2) the tap makes the draft exactly as held and settles the card in place
# ---------------------------------------------------------------------------------------------

def test_tapping_draft_makes_the_draft_and_settles_the_card(held_reply):
    m = held_reply
    req, text = hold(m)
    assert m.send_to_approver.await_count == 1                  # the card
    out = tap(m, req, 'draft', text)
    assert out['result'] == 'drafted'
    assert m.referent_mail.made == [(DRAFT, HELD)]              # exactly the held fields
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'drafted'
    info = fresh.status['drafted']
    assert info['args'] == HELD and info['verified'] is True and info['message_id'] == 'msg-ex-1'
    # The card he has, edited in place: the drafted line, no buttons.
    assert len(m.calls['edits']) == 1 and m.calls['edits'][0][1] == '55'
    assert m.calls['edits'][0][2].endswith('\n\n' + referent.DRAFTED_LINE)
    assert m.calls['markups'][0] in (None, [])
    assert m.send_to_approver.await_count == 1                  # no new message
    m.caller.perform.assert_not_awaited()                       # nothing sent
    toast = m.calls['answers'][-1]
    assert toast.startswith('I put it in your Example email drafts') and toast.endswith('Nothing was sent.')
    assert f'#{req.id}' not in toast and 'r-ex-1' not in toast and 'msg-ex-1' not in toast


# ---------------------------------------------------------------------------------------------
# (3) once: a second Draft tap, Send after Draft, Draft after Skip
# ---------------------------------------------------------------------------------------------

def test_a_second_draft_tap_and_send_after_draft_do_nothing(held_reply):
    m = held_reply
    req, text = hold(m)
    assert tap(m, req, 'draft', text)['result'] == 'drafted'
    edits = len(m.calls['edits'])
    again = tap(m, req, 'draft', text)
    assert again['result'] == 'already'
    assert m.calls['answers'][-1].endswith('is in your drafts, not sent.') and f'#{req.id}' not in m.calls['answers'][-1]
    assert len(m.calls['edits']) == edits                       # the card is left as it is
    send = tap(m, req, 'yes', text)
    assert send['result'] == 'already' and m.calls['answers'][-1]
    m.caller.perform.assert_not_awaited()
    assert m.referent_mail.made == [(DRAFT, HELD)]
    assert m.store.get_request(req.id).state == 'drafted'


def test_draft_on_a_card_already_skipped_does_nothing(held_reply):
    m = held_reply
    req, text = hold(m)
    assert tap(m, req, 'no', text)['result'] == 'rejected'
    assert tap(m, req, 'draft', text)['result'] == 'already'
    assert m.calls['answers'][-1].endswith('was already dropped.')
    assert m.referent_mail.made == [] and m.store.get_request(req.id).state == 'rejected'


# ---------------------------------------------------------------------------------------------
# (4) only the owner, only in his own chat
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('kw', [{'who': '700999'}, {'chat': '-100777', 'chat_type': 'group'}])
def test_draft_from_anyone_else_or_in_a_group_is_refused(held_reply, kw):
    m = held_reply
    req, text = hold(m)
    out = tap(m, req, 'draft', text, **kw)
    assert out['result'] == 'refused'
    assert m.referent_mail.made == [] and m.calls['edits'] == []
    assert m.store.get_request(req.id).state == 'pending'


# ---------------------------------------------------------------------------------------------
# (5) a draft tool error leaves the card and its buttons
# ---------------------------------------------------------------------------------------------

def test_a_draft_tool_error_leaves_the_card_and_tells_him_in_one_line(held_reply):
    m = held_reply
    m.referent_mail = Mail(fail='Error: daily quota reached')
    req, text = hold(m)
    out = tap(m, req, 'draft', text)
    assert out['result'] == 'not drafted'
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'pending' and 'drafted' not in fresh.status
    assert m.calls['edits'] == []                               # the card and its buttons as they were
    toast = m.calls['answers'][-1]
    assert '\n' not in toast and 'Error: daily quota reached' in toast and toast.endswith('still waiting on you.')
    assert f'#{req.id}' not in toast
    assert m.send_to_approver.await_count == 1                  # told in the tap's answer, no new message
    _, markup, _, _ = askcard.render_card(text, req.id, 'telegram', req=fresh, manager=m)
    assert sum(rows_of(markup), [])[:4] == ['Send', 'Draft', 'Edit', 'Skip']
    # Still open: Draft again once the mailbox answers. A real second tap has its own press id; the same press
    # delivered again is one press and never makes a draft (gate/cardanswer.py).
    m.referent_mail = Mail()
    assert tap(m, req, 'draft', text)['result'] == 'duplicate' and m.referent_mail.made == []
    second = {**tap_of(req.id, 'draft', text=text), 'id': 'second-draft-press'}
    assert asyncio.run(askcard.tap(m, second))['result'] == 'drafted'
    assert m.referent_mail.made == [(DRAFT, HELD)]


def test_a_draft_that_breaks_after_claiming_the_ask_gives_the_card_back(held_reply, monkeypatch):
    """make_draft claims the ask (state "drafting") before it touches the mailbox. If it then raises,
    the card must not be left where no button answers: it is pending again, with its buttons."""
    from inkbox_claude.gate import referent
    m = held_reply
    m.referent_mail = Mail()
    req, text = hold(m)

    async def broken(conn, draft_tool, args):
        raise RuntimeError('mail connection dropped')
    monkeypatch.setattr(referent, 'verify', broken)
    out = tap(m, req, 'draft', text)
    assert out['result'] == 'not drafted'
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'pending' and 'drafted' not in fresh.status
    assert m.calls['edits'] == []
    assert m.calls['answers'][-1] == "I couldn't make the draft."
    _, markup, _, _ = askcard.render_card(text, req.id, 'telegram', req=fresh, manager=m)
    assert sum(rows_of(markup), [])[:4] == ['Send', 'Draft', 'Edit', 'Skip']


# ---------------------------------------------------------------------------------------------
# (6) no Draft on a held draft call, a text message, or a merge
# ---------------------------------------------------------------------------------------------

def test_no_draft_button_on_a_draft_call_a_text_or_a_merge(held_reply):
    m = held_reply
    m.mail_drafts = None
    tid = m.store.create_task('Venue', [])['id']
    other = m.store.create_request(chat_id='tg:700999', sender='tg:700999', sender_name='Rosa Vance',
                                   mode='telegram', subject='', original_message='draft Sam a reply',
                                   summary='draft a reply', scopes=[], prompt='p', state='running', task_id=tid)
    asyncio.run(m.ask_confirmation(other, {'confirm': {'tool': DRAFT, 'args': dict(HELD), 'kind': 'write'}}))
    draft_call = m.store.get_request(other.id)
    labels = face(m, draft_call, m.send_to_approver.call_args.args[0])[1]
    assert labels[0] == 'Draft' and labels.count('Draft') == 1

    text_req, text_card = hold(m, tool='mcp__host__imessage_send', n=2, deliver=False,
                               args={'chat': 'Rosa Vance', 'text': 'Running five minutes late.'})
    assert 'Draft' not in face(m, text_req, text_card)[1]

    merge = m.store.create_request(chat_id='owner', sender='Sam', sender_name='Sam', mode='imessage', subject='',
                                   original_message='merge it', summary='merge it', scopes=[], prompt='p',
                                   state='running', task_id=tid)
    confirm = {'tool': codework.MERGE_TOOL, 'kind': 'merge', 'about': [],
               'args': {'repo': 'example/site', 'pr': 'https://github.com/example/site/pull/7', 'summary': 'Fix'}}
    asyncio.run(m.ask_confirmation(merge, {'confirm': confirm}))
    merged = m.store.get_request(merge.id)
    assert 'Draft' not in face(m, merged, m.send_to_approver.call_args.args[0])[1]
    for r in (draft_call, text_req, merged):
        assert not askcard.offers_draft(r)
    # An email no draft can hold exactly (no drafts on that connection) has no Draft either.
    odd = type('R', (), {'id': 9, 'state': 'pending',
                         'status': {'confirm': {'tool': 'mcp__example-mail__send_message', 'args': dict(HELD)}}})()
    assert referent.draft_call(odd.status['confirm']['tool'], HELD)[2]
    assert not askcard.offers_draft(odd)


# ---------------------------------------------------------------------------------------------
# (7) the switch: off by default (no draft at hold time), on keeps #300's behaviour
# ---------------------------------------------------------------------------------------------

def test_with_the_switch_off_holding_an_email_makes_no_draft(held_reply):
    m = held_reply
    req, text = hold(m)
    assert m.mail_drafts.made == [] and m.referent_mail.made == []   # his mailbox untouched
    assert m.events == ['card']
    assert 'draft_copy' not in req.status and req.state == 'pending'
    rest, labels, im = face(m, req, text)
    assert draftcopy.MARK not in rest and draftcopy.MARK not in im
    assert labels[:4] == ['Send', 'Draft', 'Edit', 'Skip']
    assert tap(m, req, 'no', text)['result'] == 'rejected'
    line = m.calls['edits'][-1][2]
    assert line.endswith('\n\nSkipped.') and 'Still in your drafts' not in line
    assert m.mail_drafts.made == [] and m.mail_drafts.labels == []


def test_with_the_switch_on_the_held_email_is_saved_as_before(held_reply, monkeypatch):
    m = held_reply
    monkeypatch.setenv(draftcopy.ENABLED_KEY, '1')
    req, text = hold(m)
    assert m.mail_drafts.made == [(DRAFT, HELD)] and m.events == ['draft', 'card']
    rest, labels, _ = face(m, req, text)
    assert draftcopy.MARK in rest and labels[:4] == ['Send', 'Draft', 'Edit', 'Skip']
    # Draft on a card whose email is already saved settles it with that draft: no second one.
    assert tap(m, req, 'draft', text)['result'] == 'drafted'
    assert m.mail_drafts.made == [(DRAFT, HELD)] and m.referent_mail.made == []
    assert m.store.get_request(req.id).status['drafted']['message_id'] == 'msg-ex-1'


def test_with_the_switch_on_skip_still_says_it_is_in_his_drafts(held_reply, monkeypatch):
    m = held_reply
    monkeypatch.setenv(draftcopy.ENABLED_KEY, '1')
    req, text = hold(m)
    assert tap(m, req, 'no', text)['result'] == 'rejected'
    assert m.calls['edits'][-1][2].endswith('\n\nSkipped. Still in your drafts.')


# ---------------------------------------------------------------------------------------------
# (8) a request already carrying a saved copy, with the switch off
# ---------------------------------------------------------------------------------------------

def test_a_saved_copy_from_before_is_still_trashed_on_send_with_the_switch_off(held_reply, monkeypatch):
    m = held_reply
    monkeypatch.setenv(draftcopy.ENABLED_KEY, '1')
    req, _ = hold(m)
    assert draftcopy.saved(m.store.get_request(req.id))
    monkeypatch.delenv(draftcopy.ENABLED_KEY)                   # switched off after it was saved
    assert draftcopy.enabled() is False
    assert _yes(m, req)['ok']
    m.caller.perform.assert_awaited_once_with(SEND, HELD)
    assert m.mail_drafts.labels == [(LABEL, {'message_id': 'msg-ex-1', 'add_label_ids': ['TRASH'],
                                             'user_google_email': 'sam@example.com'})]
    assert m.store.get_request(req.id).status['draft_copy']['trashed_at'] > 0


def test_a_saved_copy_from_before_still_reads_skipped_still_in_drafts_with_the_switch_off(held_reply, monkeypatch):
    m = held_reply
    monkeypatch.setenv(draftcopy.ENABLED_KEY, '1')
    req, text = hold(m)
    monkeypatch.delenv(draftcopy.ENABLED_KEY)
    assert tap(m, req, 'no', text)['result'] == 'rejected'
    assert m.calls['edits'][-1][2].endswith('\n\nSkipped. Still in your drafts.')
    assert m.mail_drafts.labels == []
