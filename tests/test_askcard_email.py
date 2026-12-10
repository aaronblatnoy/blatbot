"""The email on an ask card (gate/mailquote.py, askcard.email_quote): a prepared ask that came from
an email shows that one message between the Why and the draft, read once and kept on the ask; on
Telegram as an expandable quote (a message entity over plain text, so nothing in the email can
change the card), on iMessage as a short quoted block; never cutting the draft. Fictional people
and example.com addresses only."""
import asyncio
import json
import re

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, mailquote, prepare
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_askcard_multi import finish_family
from tests.test_prepare import ARGS, WRITE, check, make_request, manager, park  # noqa: F401

QS, QE = telegram.QUOTE_START, telegram.QUOTE_END

BODY = """Hi Aaron,

Sounds great, we accept the offer. Please send the files <b>today</b> & *soon* [here](http://x.example.com).

Best,
Dana Whitfield
Partner | Example Co
100 Example Street
+1 555 0100
www.example.com

On Tue, Dec 8, 2026 at 9:14 PM Aaron <owner@example.com> wrote:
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


def parked(m, **kw):
    req, _ = make_request(m, **kw)
    req = asyncio.run(park(m, req))
    return req, m.send_to_approver.call_args.args[0]


# ---------------------------------------------------------------------------------------------
# the body
# ---------------------------------------------------------------------------------------------

def test_body_loses_quoted_replies_and_long_signature():
    out = mailquote.clean_body(BODY)
    assert out.startswith('Hi Aaron,') and 'we accept the offer' in out
    assert out.endswith('Best,\nDana Whitfield')
    for gone in ('Here is our offer', 'wrote:', '555 0100', '100 Example Street', '\n>'):
        assert gone not in out


@pytest.mark.parametrize('tail', [
    '\n\n-----Original Message-----\nFrom: x@example.com\nOld words',
    '\n\nFrom: Aaron <owner@example.com>\nSent: Tuesday\nTo: Dana\nOld words',
    '\n\n________________________________\nFrom: Aaron\nOld words',
    '\n\n-- \nDana | Example Co\nOld words',
    '\n\nSent from my iPhone\nOld words',
    '\n\nCONFIDENTIALITY NOTICE: This e-mail is intended only for Old words',
    '\n\nOn Tue, Dec 8, 2026 at 9:14 PM Aaron Example <owner@example.com>\nwrote:\nOld words',
])
def test_each_kind_of_quoted_or_signature_tail_is_cut(tail):
    assert mailquote.clean_body('Yes, Thursday works.' + tail) == 'Yes, Thursday works.'


def test_html_only_body_is_read_as_text():
    html = ('<html><head><style>p{color:red}</style></head><body><div>Yes&nbsp;we can</div>'
            '<p>Send it &amp; I will sign.</p><br><div>On Mon Aaron wrote:</div><blockquote>old</blockquote></body></html>')
    assert mailquote.clean_body(html) == 'Yes we can\n\nSend it & I will sign.'


def test_bare_forward_keeps_the_message_and_empty_stays_empty():
    fwd = '---------- Forwarded message ---------\nFrom: x@example.com\n\nThe real content'
    assert 'The real content' in mailquote.clean_body(fwd)
    assert mailquote.clean_body('') == '' and mailquote.clean_body(None) == ''


# ---------------------------------------------------------------------------------------------
# read once, kept on the ask, shown on the card
# ---------------------------------------------------------------------------------------------

def test_mail_ask_card_shows_the_email_between_why_and_draft(manager, mailbox):
    req, text = parked(manager)
    assert len(mailbox['reads']) == 1
    tool, args = mailbox['reads'][0]
    assert tool == 'mcp__example-mail__get_gmail_messages_content_batch'
    assert args['message_ids'] == ['message-one'] and args['user_google_email'] == 'owner@example.com'
    kept = manager.store.get_request(req.id).status['prepare']['email']
    assert kept['key'] == 'example-mail:message-one' and 'we accept the offer' in kept['body']
    why = text.index('\nWhy: ')
    start, end = text.index(QS), text.index(QE)
    draft = text.rindex(ARGS['body'])     # the exact draft after the email (line 2 shows it cut)
    assert why < start < end < draft
    quote = text[start + 1:end]
    assert quote.startswith('Dana Whitfield, Tue 12/8 9:14 PM\n\nHi Aaron,')
    assert 'Review the outline' not in quote               # the card's own subject, not repeated
    assert 'Here is our offer' not in quote and '555 0100' not in quote
    assert not re.search(r'(?m)^#\d+ yes', text)


def test_a_different_subject_is_shown_in_the_quote(manager, mailbox):
    mailbox['state']['text'] = content(subject='Offer for the outline work')
    _, text = parked(manager)
    quote = text[text.index(QS) + 1:text.index(QE)]
    assert quote.split('\n')[1] == 'Offer for the outline work'


def test_telegram_card_is_an_expandable_quote_and_nothing_in_the_email_formats(manager, mailbox):
    mailbox['state']['text'] = content(body='Plain <b>x</b> *y* _z_ `w` ' + QE + ' tricky ' + QS + ' ok\n\nBest,\nDana')
    req, text = parked(manager)
    tg, markup = askcard.deliverable(text, req.id, 'telegram')
    clean, ents = telegram.render(telegram.fit(tg))
    assert QS not in clean and QE not in clean and markup
    assert not [e for e in ents if e['type'] == 'expandable_blockquote']
    assert clean.splitlines()[0] == 'email → dana@example.org' and clean.splitlines()[1] == 'The outline looks good. Best, Aaron' and clean.splitlines()[2].startswith('Why: ')
    assert [b['text'] for row in markup for b in row] == ['Approve', 'Reject', 'Details']
    full = askcard.full_text(text)
    assert 'Plain <b>x</b> *y* _z_ `w`  tricky  ok' in full and ARGS['body'] in full


def test_send_and_edit_carry_the_quote_as_an_entity_with_no_parse_mode(monkeypatch):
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
        assert types.count('expandable_blockquote') == 1
        assert types.count('code') == 1                     # plan.md in the draft; notes.md is inside the quote
    assert calls[0][1]['reply_markup']['inline_keyboard'][0][0]['text'] == 'Approve'
    assert calls[1][1]['text'].endswith('#9\n\nApproved.')


def test_huge_email_is_cut_at_a_word_and_the_draft_is_whole(manager, mailbox):
    mailbox['state']['text'] = content(body='lorem ' * 4000)
    req, text = parked(manager)
    quote = text[text.index(QS) + 1:text.index(QE)]
    assert quote.endswith('lorem…') and len(quote) <= askcard.QUOTE_BUDGET
    tg, _ = askcard.deliverable(text, req.id, 'telegram')
    clean, _ = telegram.render(telegram.fit(tg))
    assert len(clean) <= askcard.REST_LIMIT and ARGS['body'] not in clean
    assert ARGS['body'] in askcard.full_text(text)
    assert len(telegram.chunks(tg)) == 1


def test_long_draft_leaves_less_room_or_none_for_the_email(manager, mailbox):
    mailbox['state']['text'] = content(body='lorem ' * 4000)
    long_args = {**ARGS, 'body': 'draft ' * 400}                  # 2400 characters
    req, _ = make_request(manager)
    asyncio.run(park(manager, req, args=long_args))
    text = manager.send_to_approver.call_args.args[0]
    quote = text[text.index(QS) + 1:text.index(QE)]
    assert long_args['body'].strip() in text and len(quote) < askcard.QUOTE_BUDGET - 100
    assert len(telegram.visible(text)) <= telegram.MAX_LENGTH - askcard.QUOTE_RESERVE + 60
    longer = {**ARGS, 'body': 'draft ' * 640}                     # no room left for a useful quote
    mailbox['state']['text'] = content(body='lorem ' * 4000, mid='message-two')
    req2, _ = make_request(manager, key='example-mail:message-two')
    asyncio.run(park(manager, req2, args=longer))
    text2 = manager.send_to_approver.call_args.args[0]
    assert QS not in text2 and longer['body'].strip() in text2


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
    assert text[text.index(QS) + 1:text.index(QE)] == 'Dana Whitfield, Tue 12/8 9:14 PM'
    mailbox['state']['text'] = RuntimeError('mail server down')
    req2, _ = make_request(manager, key='example-mail:message-two')
    asyncio.run(park(manager, req2))
    text2 = manager.send_to_approver.call_args.args[0]
    assert QS not in text2 and 'Why: ' in text2 and ARGS['body'] in text2
    assert 'email' not in manager.store.get_request(req2.id).status['prepare']


def test_imessage_ask_gets_a_short_quoted_block(manager, mailbox):
    mailbox['state']['text'] = content(body='Yes we accept.\n\n' + 'more ' * 400)
    req, text = parked(manager)
    im, markup = askcard.deliverable(text, req.id, 'imessage')
    assert markup is None and QS not in im and QE not in im
    lines = im.split('\n')
    quoted = [ln for ln in lines if ln.startswith('>')]
    assert quoted[0] == '> Dana Whitfield, Tue 12/8 9:14 PM' and '> Yes we accept.' in quoted
    assert sum(len(q) for q in quoted) < askcard.QUOTE_PLAIN + 60
    assert im.index('\nWhy: ') < im.index('> Dana') < im.index(ARGS['body'])
    assert not re.search(r'(?m)^#\d+ yes', im)


def test_patient_data_words_keep_the_email_off_the_card(manager, mailbox):
    mailbox['state']['text'] = content(body='The patient chart is attached.')
    req, text = parked(manager)
    assert QS not in text and 'email' not in manager.store.get_request(req.id).status['prepare']


def test_asks_not_from_email_are_unchanged(manager, mailbox):
    req, text = parked(manager, source='calendar')
    assert not mailbox['reads'] and QS not in text and QE not in text


def test_only_the_first_card_of_a_job_carries_the_email(manager, mailbox):
    parent, members = finish_family(manager, third=True)
    texts = [c.args[0] for c in manager.send_to_approver.call_args_list if c.kwargs.get('ask')]
    assert len(texts) == 3 and len(mailbox['reads']) == 1
    assert QS in texts[0] and QS not in texts[1] and QS not in texts[2]
    assert texts[2].startswith('email → riley@')


def test_edit_redraft_reuses_the_kept_email(manager, mailbox):
    req, _ = parked(manager)
    fresh = manager.store.get_request(req.id)
    status = dict(fresh.status)
    status['prepare'] = {**status['prepare'], 'revised': True}
    status.pop('confirm', None)
    manager.store.set_state(req.id, 'running', status=status)
    asyncio.run(prepare.finish(manager, manager.store.get_request(req.id), {'ok': True}))
    assert len(mailbox['reads']) == 1
    assert QS in manager.send_to_approver.call_args.args[0]


# ---------------------------------------------------------------------------------------------
# re-rendered after a tap, and the dry render
# ---------------------------------------------------------------------------------------------

def test_tap_edits_the_card_from_its_sent_text_with_the_quote(cards, mailbox):
    req, text = parked(cards)
    body = deliver_card(cards, req.id, text)
    # Telegram hands back a plain copy of the card on a tap; the edit is built from what was sent.
    plain = telegram.visible(body)
    out = asyncio.run(askcard.tap(cards, tap_of(req.id, 'no', text=plain)))
    assert out['result'] == 'rejected'
    edits = [e for e in cards.calls['edits'] if e[1] == '55']
    assert edits and QS not in edits[0][2] and QE not in edits[0][2]
    assert edits[0][2].startswith(body) and 'Rejected' in edits[-1][2]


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
    assert not any(e['type'] == 'expandable_blockquote' for e in out['entities'])
    assert 'we accept the offer' not in out['telegram'] and QS not in out['telegram']
    assert '> Dana Whitfield' in out['imessage'] and out['buttons']
    assert json.dumps(manager.store.get_request(req.id).status, sort_keys=True) == before
    assert manager.send_to_approver.call_count == sends
