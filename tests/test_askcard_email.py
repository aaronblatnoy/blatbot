"""The email on an ask card (gate/mailquote.py, askcard.email_quote): a prepared ask that came from
an email shows that one message between the Why and the draft, read once and kept on the ask; on
Telegram as an expandable quote (a message entity over plain text, so nothing in the email can
change the card), on iMessage as a quoted block; never cutting the draft, and (2026-12-12: summarize,
never cut) never cutting the email either: what does not fit one Telegram message
continues right under the card. Fictional people and example.com addresses only."""
import asyncio
import json
import re

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import approvalcard, askcard, cardspec, mailquote, ownertext, prepare
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_askcard_multi import finish_family
from tests.test_prepare import ARGS, WRITE, check, make_request, manager, park  # noqa: F401

QS, QE = telegram.QUOTE_START, telegram.QUOTE_END

BODY = """Hi Robin,

Sounds great, we accept the offer. Please send the files <b>today</b> & *soon* [here](http://x.example.com).

Best,
Dana Whitfield
Partner | Example Co
100 Example Street
+1 555 0100
www.example.com

On Tue, Dec 8, 2026 at 9:14 PM Robin <owner@example.com> wrote:
> Here is our offer.
> Let me know.
"""


def content(body=BODY, subject='Review the outline', mid='message-one'):
    return ('Retrieved 1 messages:\nMessage ID: ' + mid + '\nSubject: ' + subject +
            '\nFrom: Dana Whitfield <dana@example.com>\nDate: Tue, 08 Dec 2026 21:14:00 -0500\n'
            'To: owner@example.com\n\n--- BODY ---\n' + body)


@pytest.fixture
def mailbox(monkeypatch):
    """The item's account resolves, and the one content read is recorded and answered."""
    reads = []
    state = {'text': content()}

    async def read(tool, args):
        reads.append((tool, args))
        if isinstance(state['text'], Exception):
            raise state['text']
        return state['text']

    monkeypatch.setattr(prepare, 'account_for', lambda item: ('example-mail', 'owner@example.com'))
    monkeypatch.setattr(mailquote, '_read', read)
    return {'reads': reads, 'state': state}


TRIG = ownertext.TRIGGER


def original_of(text):
    """The email the card answers, as the card shows it: its header lines and its words, as plain text."""
    shown = telegram.visible(ownertext.unfold(text))
    assert TRIG in ownertext.unfold(text) and 'Original email\n' in shown
    return re.split(r'\n\nI would ', shown.partition('Original email\n')[2])[0]


def parked(m, **kw):
    req, _ = make_request(m, **kw)
    req = asyncio.run(park(m, req))
    return req, m.send_to_approver.call_args.args[0]


# ---------------------------------------------------------------------------------------------
# the body
# ---------------------------------------------------------------------------------------------

def test_body_loses_quoted_replies_and_long_signature():
    out = mailquote.clean_body(BODY)
    assert out.startswith('Hi Robin,') and 'we accept the offer' in out
    assert out.endswith('Best,\nDana Whitfield')
    for gone in ('Here is our offer', 'wrote:', '555 0100', '100 Example Street', '\n>'):
        assert gone not in out


@pytest.mark.parametrize('tail', [
    '\n\n-----Original Message-----\nFrom: x@example.com\nOld words',
    '\n\nFrom: Robin <owner@example.com>\nSent: Tuesday\nTo: Dana\nOld words',
    '\n\n________________________________\nFrom: Robin\nOld words',
    '\n\n-- \nDana | Example Co\nOld words',
    '\n\nSent from my iPhone\nOld words',
    '\n\nCONFIDENTIALITY NOTICE: This e-mail is intended only for Old words',
    '\n\nOn Tue, Dec 8, 2026 at 9:14 PM Robin Example <owner@example.com>\nwrote:\nOld words',
])
def test_each_kind_of_quoted_or_signature_tail_is_cut(tail):
    assert mailquote.clean_body('Yes, Thursday works.' + tail) == 'Yes, Thursday works.'


def test_html_only_body_is_read_as_text():
    html = ('<html><head><style>p{color:red}</style></head><body><div>Yes&nbsp;we can</div>'
            '<p>Send it &amp; I will sign.</p><br><div>On Mon Robin wrote:</div><blockquote>old</blockquote></body></html>')
    assert mailquote.clean_body(html) == 'Yes we can\n\nSend it & I will sign.'


def test_bare_forward_keeps_the_message_and_empty_stays_empty():
    fwd = '---------- Forwarded message ---------\nFrom: x@example.com\n\nThe real content'
    assert 'The real content' in mailquote.clean_body(fwd)
    assert mailquote.clean_body('') == '' and mailquote.clean_body(None) == ''


# ---------------------------------------------------------------------------------------------
# read once, kept on the ask, shown on the card
# ---------------------------------------------------------------------------------------------

def test_mail_ask_card_shows_the_email_over_the_draft(manager, mailbox):
    req, text = parked(manager)
    assert len(mailbox['reads']) == 1
    tool, args = mailbox['reads'][0]
    assert tool == 'mcp__example-mail__get_gmail_messages_content_batch'
    assert args['message_ids'] == ['message-one'] and args['user_google_email'] == 'owner@example.com'
    kept = manager.store.get_request(req.id).status['prepare']['email']
    assert kept['key'] == 'example-mail:message-one' and 'we accept the offer' in kept['body']
    full = telegram.visible(ownertext.unfold(text))
    assert '\n\n↩ Dana Whitfield · email · Tue 12/8 9:14 PM\n\nOriginal email\n' in full
    assert full.index('Message:\nHi Robin,') < full.index('I would reply') < full.index(ARGS['body'])
    orig = original_of(text)
    assert orig.startswith('From: Dana Whitfield <dana@example.com>\nTo: ')
    assert 'Date: Tue, Dec 8, 9:14 PM\nSubject: Review the outline' in orig
    assert 'Here is our offer' not in orig and '555 0100' not in orig
    assert 'Why' not in full
    assert not re.search(r'(?m)^#\d+ yes', text)


def test_the_emails_own_subject_is_shown_with_it(manager, mailbox):
    mailbox['state']['text'] = content(subject='Offer for the outline work')
    _, text = parked(manager)
    assert '\nSubject: Offer for the outline work\n' in original_of(text)


def test_telegram_card_shows_the_email_and_nothing_in_it_formats(manager, mailbox):
    mailbox['state']['text'] = content(body='Plain <b>x</b> *y* _z_ `w` ' + QE + ' tricky ' + QS + ' ok\n\nBest,\nDana')
    req, text = parked(manager)
    tg, markup = askcard.deliverable(text, req.id, 'telegram', req=req, manager=manager)
    html = telegram.to_html(tg)
    assert html.startswith('<b>Approval needed: Reply to Dana Whitfield about Review the outline</b>\n\n<i>↩ Dana Whitfield')
    assert '…' not in telegram.visible(tg)
    assert '<blockquote' not in html and '<b>x</b>' not in html
    assert [b['text'] for row in markup for b in row] == ['Send', 'Edit', 'Skip']
    assert 'Plain <b>x</b> *y* _z_ `w`  tricky  ok' in telegram.visible(tg) and ARGS['body'] in telegram.visible(tg)


def test_send_and_edit_carry_an_old_quote_as_plain_lines_with_no_parse_mode(monkeypatch):
    calls = []

    async def fake_call(method, payload, timeout=20.0):
        calls.append((method, payload))
        return {'message_id': 77}

    monkeypatch.setattr(telegram, '_call', fake_call)
    card = 'email → dana@example.com\nWhy: x.\n\n' + QS + 'Dana, Tue\n\nSee notes.md <i>' + QE + '\n\nDraft words in plan.md\n\n#9'
    asyncio.run(telegram.send_message('700100', card, buttons=askcard.buttons(9)))
    asyncio.run(telegram.edit_message('700100', '77', card + '\n\nApproved.'))
    for method, payload in calls:
        assert 'parse_mode' not in payload and QS not in payload['text'] and QE not in payload['text']
        types = [e['type'] for e in payload['entities']]
        # No quoted block is ever sent (gate/cardspec.py, 2026-12-18): the quoted words are plain lines.
        assert 'expandable_blockquote' not in types and 'blockquote' not in types
        assert types.count('code') == 2                     # plan.md in the draft, notes.md in the old quote's words
    assert calls[0][1]['reply_markup']['inline_keyboard'][0][0]['text'] == 'Run'
    assert calls[1][1]['text'].endswith('#9\n\nApproved.')


def test_huge_email_and_the_draft_are_whole_over_the_messages_the_card_takes(manager, mailbox):
    mailbox['state']['text'] = content(body='lorem ' * 4000)
    longer = {**ARGS, 'body': 'draft ' * 600}                     # 3600 characters
    req, _ = make_request(manager)
    req = asyncio.run(park(manager, req, args=longer))
    text = manager.send_to_approver.call_args.args[0]
    tg, _, more, follow = askcard.render_card(text, req.id, 'telegram', req=req, manager=manager)
    assert follow == [] and more == '' and '…' not in tg
    parts = [telegram.visible(p) for p in cardspec.continued(tg)]
    assert len(parts) > 2 and all(telegram._u16(p) <= askcard.CARD_ROOM for p in parts)
    said = ' '.join(' '.join(parts).split())
    assert said.count('lorem') == 4000 and said.count('draft') == 600
    assert 'draft draft' in parts[-1]                             # what he approves ends on the one with the buttons




def test_outcome_line_after_a_tap_cuts_the_quote_not_the_draft():
    quote = QS + 'Dana, Tue\n\n' + ('word ' * 400) + QE
    card = 'email → dana@example.com\nWhy: x.\n\n' + quote + '\n\n' + ('draft ' * 560) + '\n\n#9'
    edited = telegram.fit(card + '\n\n' + 'Approved. Sent your reply to Dana Whitfield on the same thread.')
    clean = telegram.visible(edited)
    assert len(clean) <= telegram.MAX_LENGTH and ('draft ' * 560).strip() in clean
    assert clean.endswith('same thread.')


def test_empty_body_and_unreadable_email(manager, mailbox):
    mailbox['state']['text'] = content(body='')
    _, text = parked(manager)
    # Nothing to show of it but what the feed item had: sender, subject and gist, said to be a part of it.
    assert 'Message: Could you review it today?' in original_of(text) and approvalcard.PARTIAL in telegram.visible(text)
    mailbox['state']['text'] = RuntimeError('mail server down')
    req2, _ = make_request(manager, key='example-mail:message-two')
    asyncio.run(park(manager, req2))
    text2 = manager.send_to_approver.call_args.args[0]
    assert 'Message: Could you review it today?' in original_of(text2) and ARGS['body'] in text2
    assert approvalcard.PARTIAL in telegram.visible(text2)
    assert 'email' not in manager.store.get_request(req2.id).status['prepare']


def test_imessage_ask_gets_the_whole_email(manager, mailbox):
    mailbox['state']['text'] = content(body='Yes we accept.\n\n' + 'more ' * 400)
    req, text = parked(manager)
    im, markup = askcard.deliverable(text, req.id, 'imessage', req=req, manager=manager)
    assert markup is None and QS not in im and QE not in im
    assert im.startswith('Approval needed: Reply to Dana Whitfield about Review the outline\n\n↩ Dana Whitfield')
    came, _, would = im.partition('\n\nI would reply\n')
    assert 'Yes we accept.' in came and ('more ' * 400).strip() in came and ARGS['body'] in would and '…' not in im
    assert not re.search(r'(?m)^#\d+ yes', im)


def test_patient_data_words_keep_the_email_off_the_card(manager, mailbox):
    mailbox['state']['text'] = content(body='The patient chart is attached.')
    req, text = parked(manager)
    assert QS not in text and 'email' not in manager.store.get_request(req.id).status['prepare']


def test_asks_not_from_email_are_unchanged(manager, mailbox):
    req, text = parked(manager, source='calendar')
    assert not mailbox['reads'] and QS not in text and QE not in text


def test_every_card_of_a_job_names_its_trigger_and_the_email_is_read_once(manager, mailbox):
    parent, members = finish_family(manager, third=True)
    texts = [c.args[0] for c in manager.send_to_approver.call_args_list if c.kwargs.get('ask')]
    assert len(texts) == 3 and len(mailbox['reads']) == 1
    assert 'we accept the offer' in original_of(texts[0])
    assert all('↩ Dana Whitfield' in telegram.visible(t) for t in texts)
    assert telegram.visible(texts[2]).startswith('Approval needed: Email riley@')


def test_edit_redraft_reuses_the_kept_email(manager, mailbox):
    req, _ = parked(manager)
    fresh = manager.store.get_request(req.id)
    status = dict(fresh.status)
    status['prepare'] = {**status['prepare'], 'revised': True}
    status.pop('confirm', None)
    manager.store.set_state(req.id, 'running', status=status)
    asyncio.run(prepare.finish(manager, manager.store.get_request(req.id), {'ok': True}))
    assert len(mailbox['reads']) == 1
    assert 'we accept the offer' in original_of(manager.send_to_approver.call_args.args[0])


def test_tap_edits_the_card_from_its_sent_text_with_the_quote(cards, mailbox):
    req, text = parked(cards)
    body = deliver_card(cards, req.id, text)
    # Telegram hands back a plain copy of the card on a tap; the edit is built from what was sent.
    plain = telegram.visible(body)
    out = asyncio.run(askcard.tap(cards, tap_of(req.id, 'no', text=plain)))
    assert out['result'] == 'rejected'
    edits = [e for e in cards.calls['edits'] if e[1] == '55']
    assert edits and QS not in edits[0][2] and QE not in edits[0][2]
    assert edits[0][2].startswith(body) and 'Skipped' in edits[-1][2]


def test_settle_keeps_the_quote_on_the_card(cards, mailbox):
    req, text = parked(cards)
    deliver_card(cards, req.id, text)
    assert asyncio.run(askcard.settle(cards, req.id, 'Withdrawn. Nothing was sent.'))
    edited = cards.calls['edits'][-1][2]
    assert QS not in edited and edited.endswith('Withdrawn. Nothing was sent.')


def test_dry_render_reads_the_email_for_an_older_ask_and_saves_nothing(manager, mailbox):
    req, _ = make_request(manager)
    req = asyncio.run(park(manager, req))
    status = manager.store.get_request(req.id).status
    status['prepare'].pop('email', None)                       # an ask made before emails were kept
    manager.store.set_state(req.id, 'pending', status=status)
    before = json.dumps(manager.store.get_request(req.id).status, sort_keys=True)
    sends = manager.send_to_approver.call_count
    out = asyncio.run(askcard.dry_render(manager, req.id))
    assert out['telegram'].startswith('Approval needed: Reply to Dana Whitfield about Review the outline\n\n'
                                      '↩ Dana Whitfield · email · Tue 12/8 9:14 PM\n\nOriginal email\n')
    assert '…' not in out['telegram']
    assert QS not in out['telegram'] and out['buttons']
    assert '<i>↩ Dana Whitfield · email · Tue 12/8 9:14 PM</i>' in out['telegram_html']
    assert 'Hi Robin,' in out['imessage']
    assert json.dumps(manager.store.get_request(req.id).status, sort_keys=True) == before
    assert manager.send_to_approver.call_count == sends
