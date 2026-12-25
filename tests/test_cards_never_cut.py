"""No part of an ask card is ever a cut piece of text (the owner's rule, 2026-12-12): summarize instead,
and only when that makes it much shorter.

* A held write's card is a suggested task's layout under its own header (2026-12-24): the message that
  asked is whole under Original, what would be done is whole under its own phrase, and no model
  summarizes either. A card too long for one message goes on over several, its buttons on the last.
* A subject or a message is in the header whole or not at all.
* A plain ask (no held write) keeps its own layout: long words are a kept summary at rest, whole behind
  More; what the opened card cannot hold is sent under the card on the first More tap, once.
* Nothing twice.
* iMessage has no More: the card is whole there.

Invented people, repos and chats only; no model is called (prepare.ask_model is a stub here)."""
import asyncio
import re
import time
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, cardspec, ownertext, prepare, replystyle
from tests.test_askcard import OWNER_TG, approver_manager, cards, tap_of  # noqa: F401
from tests.test_ask_poll import _telegram_owner, pending_ask
from tests.test_prepare import make_request, manager  # noqa: F401

B0, B1 = telegram.EMAIL
WHEN = '2026-12-12T20:06:28+00:00'
AGENT = 'mcp__host__start_agent'
TEXT = 'mcp__host__imessage_send'
TG = 'mcp__host__telegram_send'
MAIL = 'mcp__example-mail__send_email'

BRIEF = ('Add a CSV export of the task list to the tracker. It goes on the board page next to the filter '
         'menu, and it exports what the current filter shows.\n\n'
         'Also add a reminder the day before a task is due: one message to its owner, at nine in the morning '
         'in their own time zone, naming the task and the board it is on.\n\n'
         'Definition of done: both are covered by tests, the board page still loads as fast as it does now, '
         'and a short note in the changelog says what changed for the people who use it.')
LONG_TEXT = ('Quick update on the tracker: the CSV export is built and the reminder is next. ' * 14).strip()
LONG_ASK = ('Two ideas for the tracker: could we get a CSV export of the task list, and a reminder the day '
            'before something is due? The export matters most for the Friday review, where we paste the list '
            'into the notes, and the reminder would save the chasing we do on Thursdays. ' * 4).strip()
TRIGGER_SAYS = 'Rowan Ellis asks for a CSV export of the task list and a reminder before tasks are due.'
ACTION_SAYS = 'Adds a CSV export and a day-before reminder to the tracker, with tests and a changelog note.'


def chat_req(m, key, words='can you look at the tracker?', sender='Rowan Ellis'):
    item = {'key': key, 'title': f'{sender}: {words}', 'when': WHEN, 'detail': 'Tracker Team\n[14:05] Lee Park: ok',
            'messages': [{'sender': sender, 'text': words, 'when': WHEN}]}
    req, _ = make_request(m, key=key, source='cobalt_chat')
    status = dict(req.status)
    status['prepare'] = {**status['prepare'], 'item': item}
    status['feed_source'] = 'cobalt_chat'
    m.store.set_state(req.id, 'pending', status=status)
    return m.store.get_request(req.id)


def card(m, req, tool, args):
    return asyncio.run(askcard.held_card(m, req, {'tool': tool, 'args': args}))


def faces(m, req, text):
    """At rest, opened, what goes with the card, what goes on More, the iMessage text, the labels."""
    later = []
    rest, markup, more, follow = askcard.render_card(text, req.id, 'telegram', req=req, manager=m, more_follow=later)
    im, _ = askcard.deliverable(text, req.id, 'imessage', req=req, manager=m)
    return rest, more, follow, later, im, [b['text'] for row in markup or [] for b in row]


def words(text):
    """Text as its words, ignoring line breaks and the ": " a blank line becomes on one line."""
    return ' '.join(re.sub(r'[:\s]+', ' ', telegram.visible(text)).split())


def blocks(card_text):
    return re.findall(re.escape(B0) + '([^' + re.escape(B1) + ']*)' + re.escape(B1), card_text)


def block_with(card_text, probe):
    return next(b for b in blocks(card_text) if probe in b)


def trigger_line(face):
    """The one line that says what set the card off."""
    return next(ln for ln in telegram.visible(face).split('\n') if ln.startswith('↩ '))


def sent(face):
    """A card as the messages it takes, each one that Telegram takes, together every word of it."""
    parts = cardspec.continued(face)
    assert all(size(p) <= askcard.CARD_ROOM for p in parts)
    assert ' '.join(' '.join(telegram.visible(p) for p in parts).split()) == ' '.join(telegram.visible(face).split())
    return parts


def size(face):
    return telegram._u16(telegram.visible(face))


def stub(monkeypatch, *, trigger_says=TRIGGER_SAYS, action_says=ACTION_SAYS, delay=0.0, fail=False):
    calls = []

    async def model(system, prompt):
        calls.append(system)
        if delay:
            await asyncio.sleep(delay)
        if fail:
            raise RuntimeError('the model is down')
        return trigger_says if 'incoming message' in system else action_says
    monkeypatch.setattr(prepare, 'ask_model', model)
    return calls


def no_cut_parts(*faces_):
    for face in faces_:
        shown = telegram.visible(face)
        assert '…' not in shown and '...' not in shown, shown
        for part in shown.split('\n\n'):
            assert not part.rstrip().endswith(('…', '...')), part


# ---------------------------------------------------------------------------------------------
# (1) no card, of any kind, at rest or opened, carries a cut piece of anything
# ---------------------------------------------------------------------------------------------

KINDS = [   # (tool, args, its words, whether they are primary: the message that would go out)
    (AGENT, {'brief': BRIEF, 'repo': 'acme/tracker'}, BRIEF, False),
    (AGENT, {'brief': BRIEF * 3, 'repo': 'x' * 300}, BRIEF * 3, False),
    (TEXT, {'name': 'Dana Lee', 'text': LONG_TEXT}, LONG_TEXT, True),
    (TG, {'chat': '-1001', 'text': LONG_TEXT}, LONG_TEXT, True),
    (TG, {'chat': '-1001', 'text': 'yes ' * 1200}, 'yes ' * 1200, True),
    (MAIL, {'to': ['dana@example.org'], 'subject': 'Re: tracker ' * 30, 'body': 'Hi Dana,\n\n' + LONG_TEXT}, LONG_TEXT, True),
    ('mcp__example-google__manage_event', {'action': 'create', 'summary': 'Tracker review',
                                           'start_time': '2026-12-14T10:00:00-05:00',
                                           'end_time': '2026-12-14T10:30:00-05:00', 'attendees': ['dana@example.org'],
                                           'description': LONG_ASK}, LONG_ASK, False),
    ('mcp__host__merge_pr', {'repo': 'acme/tracker', 'pr': 'https://github.com/acme/tracker/pull/7',
                             'summary': LONG_TEXT}, LONG_TEXT, False),
    ('mcp__example__do_a_thing', {'x': 1}, None, False),
]


@pytest.mark.parametrize('n', range(len(KINDS)))
def test_no_card_at_rest_or_opened_shows_a_cut_piece(manager, n):
    tool, args, source, _primary = KINDS[n]
    req = chat_req(manager, f'-2001:{n}', LONG_ASK)
    text = card(manager, req, tool, args)
    rest, more, follow, later, im, labels = faces(manager, req, text)
    no_cut_parts(rest, im, *sent(rest))
    assert not follow and not later                    # it goes on in order (cardspec.continued), nothing beside it
    # Who and when on the source line; their long words whole under Original, never a summary of them.
    assert trigger_line(rest).startswith('↩ Rowan Ellis · ') and 'Two ideas' not in trigger_line(rest)
    shown = telegram.visible(rest)
    assert 'Original message' in shown and words(LONG_ASK) in words(rest) and words(LONG_ASK) in words(im)
    if source:
        # Long words nobody will receive (an agent's brief, a merge's summary) are a short list, whole behind More.
        listed = tool in (AGENT, 'mcp__host__merge_pr')
        assert words(source) in words(more if listed else rest) and words(source) in words(im)
        assert (words(source) in words(rest)) != listed
        assert shown.index('Original message') < shown.index('\nI would ')
    assert labels[-1] == ('More' if '\n• ' in shown else 'Skip')      # More only when the card has a short list


# ---------------------------------------------------------------------------------------------
# (2) the headline: a whole phrase or none; nothing on a card is said twice
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('first', [
    'Add a CSV export.',
    'Add a CSV export of the task list and a reminder the day before a task is due, for every board we run.'])
def test_headline_never_carries_a_cut_sentence_and_never_repeats_it(manager, first):
    brief = first + ' Then run the tests.\n\nKeep the current board layout as it is.'
    req = chat_req(manager, f'-2002:{len(first)}')
    rest, more, _follow, _later, im, _ = faces(manager, req, card(manager, req, AGENT, {'brief': brief, 'repo': 'acme/tracker'}))
    assert telegram.visible(rest).split('\n', 1)[0] == 'Approval needed: Start a coding agent on acme/tracker'
    # With no repository its work names it, only when the whole first sentence fits.
    bare = telegram.visible(card(manager, req, AGENT, {'brief': brief})).split('\n', 1)[0]
    assert bare == 'Approval needed: ' + ('Start work: Add a CSV export' if len(first) < 40 else
                                          'Start work: can you look at the tracker?')
    assert telegram.visible(more).count(brief) == 1 and im.count(brief) == 1 and brief not in telegram.visible(rest)


@pytest.mark.parametrize('subject,head', [
    ('Board review', 'Approval needed: Email Dana Lee about Board review'),
    ('The export page for the tracker, with the logo and the weekly numbers', 'Approval needed: Email Dana Lee'),
])
def test_a_subject_is_in_the_header_only_when_all_of_it_fits(manager, subject, head):
    req = chat_req(manager, f'-2003:{len(subject)}')
    rest, _more, _follow, _later, im, _ = faces(manager, req, card(manager, req, MAIL, {
        'to': 'Dana Lee <dana@example.org>', 'subject': subject, 'body': 'Hi Dana,\n\nSee you Friday.'}))
    assert telegram.visible(rest).split('\n', 1)[0] == head
    assert f'Subject: {subject}\n' in telegram.visible(rest) and f'Subject: {subject}\n' in im


@pytest.mark.parametrize('message', [
    'Running ten minutes late.',
    'Quick update on the viewer: building a branded export page for the tracker, with the logo and the '
    'weekly numbers.'])
def test_the_waiting_reminder_headline_is_never_cut(tmp_path, monkeypatch, message):
    m, req = approver_manager(tmp_path, monkeypatch)
    m.store.set_state(req.id, 'pending', status={'held_message': {'label': 'Dana Lee', 'text': message}})
    body = ownertext.ask('Dana Lee', message)
    asyncio.run(m.send_to_approver('Still waiting on you\n\n' + body + '\n\nExpires in about 3 hours.',
                                   kind='approval', ask=req.id))
    said = telegram.visible(m.send.call_args.args[1])
    assert said.split('\n', 1)[0] == 'Waiting — Approval needed: Message Dana Lee'
    assert '…' not in said and said.count(message) == 1


SHORT_SAID = 'Can you check the shared folder before Friday?'
LONG_SAID = 'Check the shared folder. ' + 'One more detail about the folder please. ' * 20 + 'THE LAST WORDS'


@pytest.mark.parametrize('said', [SHORT_SAID, LONG_SAID])
@pytest.mark.parametrize('form', ['plain ask', 'reminder', 'answer card', 'held build reminder'])
def test_their_words_are_on_a_card_once(tmp_path, monkeypatch, form, said):
    """Every card form: their words are at rest at most once, whole (or as one summary, never both)."""
    m, sent_ = _telegram_owner(tmp_path)
    stub(monkeypatch, trigger_says='Sam Lee asks for the shared folder to be checked.')
    req = pending_ask(m, original=said)
    if form == 'held build reminder':
        m.store.set_state(req.id, 'pending', status={**(req.status or {}), 'confirm': {
            'tool': AGENT, 'args': {'brief': BRIEF, 'repo': 'acme/tracker'}}})
    if form == 'answer card':
        m.store.set_state(req.id, 'pending', status={**(req.status or {}), 'ask': {'question': 'Which folder?',
                                                                                  'kind': 'input'}})
    req = m.store.get_request(req.id)
    if form == 'plain ask':
        asyncio.run(m.send_approval_text(req))
    elif form == 'answer card':
        asyncio.run(m.send_to_approver(ownertext.ask('Sam Lee', said, note='Which folder?'), kind='approval', ask=req.id))
    else:
        asyncio.run(m.send_to_approver(m._reminder_text(req), kind='approval', ask=req.id))
    shown = telegram.visible(sent_[-1][1])
    probe = 'shared folder before Friday' if said == SHORT_SAID else 'THE LAST WORDS'
    summary = 'asks for the shared folder to be checked'
    assert shown.count(probe) + shown.count(summary) <= 1, shown
    assert '…' not in shown
    if form != 'answer card':
        assert shown.count(probe) + shown.count(summary) == 1, shown       # once, never twice
    if form == 'held build reminder':
        assert shown.startswith('Waiting — Approval needed: Start a coding agent on acme/tracker')
        assert 'Original message\nSam Lee, ' in shown and words(said) in words(shown)         # a held write: whole, under Original
    elif said == LONG_SAID:
        assert 'THE LAST WORDS' not in shown                               # long: never dumped at rest
        assert 'THE LAST WORDS' in telegram.visible(sent_[-1][3].get('card_more') or '')


# ---------------------------------------------------------------------------------------------
# (3) primary words: a long text and Telegram message are whole, continuing with the card
# ---------------------------------------------------------------------------------------------

LONG_MESSAGE = '\n\n'.join(f'Line {i}: the export for board {i} is ready and its reminders are set for Thursday.'
                           for i in range(1, 75))


@pytest.mark.parametrize('tool,args', [(TEXT, {'name': 'Dana Lee'}), (TG, {'chat': '-1001'})])
def test_a_long_text_and_telegram_message_are_whole_over_several_messages(manager, tool, args):
    assert len(LONG_MESSAGE) > 6000
    req = chat_req(manager, f'-2004:{tool}')
    rest, _more, follow, later, im, _labels = faces(manager, req, card(manager, req, tool, {**args, 'text': LONG_MESSAGE}))
    assert not follow and not later
    parts = sent(rest)
    assert len(parts) > 1 and LONG_MESSAGE in telegram.visible(rest) and LONG_MESSAGE in im
    no_cut_parts(rest, *parts)


# ---------------------------------------------------------------------------------------------
# (4) summaries, with a stub model; and the fallback without one
# ---------------------------------------------------------------------------------------------

def test_a_long_incoming_message_is_whole_under_original_and_calls_no_model(manager, monkeypatch):
    calls = stub(monkeypatch)
    req = chat_req(manager, '-2005:1', LONG_ASK)
    text = card(manager, req, TG, {'chat': '-1001', 'text': 'On it.'})
    rest, _more, follow, later, im, labels = faces(manager, req, text)
    assert re.fullmatch(r'↩ Rowan Ellis · .*\d:\d\d [AP]M', trigger_line(rest))
    assert words(LONG_ASK) in words(rest) and words(LONG_ASK) in words(im)
    assert telegram.visible(rest).endswith('Message: On it.') and labels == ['Send', 'Edit', 'Skip']
    assert not follow and not later and not calls


def test_a_long_agent_brief_is_a_short_list_and_whole_behind_more_with_no_model(manager, monkeypatch):
    calls = stub(monkeypatch)
    req = chat_req(manager, '-2005:2')
    rest, more, _follow, _later, im, labels = faces(manager, req, card(manager, req, AGENT, {'brief': BRIEF, 'repo': 'acme/tracker'}))
    shown = telegram.visible(rest)
    assert ACTION_SAYS not in shown and BRIEF not in shown
    assert 'I would start\nRepository: acme/tracker\n\nWill do:\n• Add a CSV export of the task list' in shown
    assert 'Brief:\n' + BRIEF in telegram.visible(more) and BRIEF in im and '<blockquote' not in telegram.to_html(rest)
    assert labels == ['Start', 'Edit', 'Skip', 'More'] and not calls






# ---------------------------------------------------------------------------------------------
# (5) a summary is written once, kept, and shown the same every time; an edit drops it
# ---------------------------------------------------------------------------------------------

def test_a_card_laid_out_again_is_the_same_and_follows_new_words(manager, monkeypatch):
    calls = stub(monkeypatch)
    req = chat_req(manager, '-2007:1', LONG_ASK)
    text = card(manager, req, TG, {'chat': '-1001', 'text': 'On it.'})
    req = manager.store.get_request(req.id)
    first = faces(manager, req, text)
    for _ in range(3):                                               # More, Hide, a re-layout
        assert faces(manager, req, text) == first
    assert card(manager, req, TG, {'chat': '-1001', 'text': 'On it.'}) == text and not calls
    # New words from Rowan Ellis: the card built again has them.
    status = dict(req.status)
    item = dict(status['prepare']['item'])
    item['messages'] = [{'sender': 'Rowan Ellis', 'text': LONG_ASK.replace('Friday', 'Monday'), 'when': WHEN}]
    status['prepare'] = {**status['prepare'], 'item': item}
    manager.store.set_state(req.id, 'pending', status=status)
    fresh = manager.store.get_request(req.id)
    rest, *_ = faces(manager, fresh, card(manager, fresh, TG, {'chat': '-1001', 'text': 'On it.'}))
    assert 'Monday review' in telegram.visible(rest) and 'Friday review' not in telegram.visible(rest)


def test_a_plain_ask_and_its_reminder_show_the_same_kept_summary(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    calls = stub(monkeypatch, trigger_says='Sam Lee asks for the shared folder to be checked.')
    said = 'Check ur shared folder. ' + 'Detail sentence here please. ' * 50 + 'THE LAST WORDS'
    req = pending_ask(m, original=said)
    asyncio.run(m.send_approval_text(req))
    assert len(calls) == 1
    first = telegram.visible(sent[-1][1])
    assert '↩ Sam Lee asks for the shared folder to be checked' in first and 'THE LAST WORDS' not in first
    assert 'THE LAST WORDS' in telegram.visible(sent[-1][3]['card_more'])
    fresh = m.store.get_request(req.id)
    body = m.format_request(fresh, False)                            # the ask as it is laid out again
    again, _, _, _ = askcard.render_card(body, fresh.id, 'telegram', req=fresh, manager=m)
    assert telegram.visible(again) == first
    asyncio.run(m.send_to_approver(m._reminder_text(fresh), kind='approval', ask=fresh.id))
    reminder = telegram.visible(sent[-1][1])
    assert reminder.startswith('Waiting — ') and '↩ Sam Lee asks for the shared folder to be checked' in reminder
    assert 'THE LAST WORDS' not in reminder and 'THE LAST WORDS' in telegram.visible(sent[-1][3]['card_more'])
    assert len(calls) == 1                                           # no model for any of it
    # Their words changed: no summary for the new words until the card is built again: who and when.
    m.store._db.execute('UPDATE requests SET original_message=? WHERE id=?', (said + ' AND ONE MORE', fresh.id))
    m.store._db.commit()
    changed = m.store.get_request(fresh.id)
    rest, _, more, _ = askcard.render_card(m.format_request(changed, False), changed.id, 'telegram', req=changed, manager=m)
    assert 'asks for the shared folder' not in telegram.visible(rest) and 'THE LAST WORDS' not in telegram.visible(rest)
    assert 'THE LAST WORDS AND ONE MORE' in telegram.visible(more)


# ---------------------------------------------------------------------------------------------
# (6) a 6,000-character incoming message: one card at rest; its rest sent on the first More, once
# ---------------------------------------------------------------------------------------------

INCOMING = '\n\n'.join(f'Point {i}: could the export for board {i} carry the reminder column and the owner name?'
                       for i in range(1, 75))


def test_a_6000_character_incoming_message_goes_on_whole_with_the_reply_on_the_last_message(manager):
    assert len(INCOMING) >= 6000
    req = chat_req(manager, '-2008:1', INCOMING)
    rest, _more, follow, later, im, labels = faces(manager, req, card(manager, req, TG, {'chat': '-1001', 'text': 'On it.'}))
    assert follow == [] and later == [] and labels == ['Send', 'Edit', 'Skip']
    parts = sent(rest)
    assert len(parts) > 1 and words(INCOMING) in words(' '.join(parts))
    assert telegram.visible(parts[-1]).endswith('Message: On it.')     # what he approves is on the one with the buttons
    no_cut_parts(im, *parts)
    assert INCOMING in im                                             # iMessage: whole, in one text


def test_more_sends_the_rest_of_an_opened_card_once(cards, monkeypatch):
    """A plain ask's long words behind More (a held write's card has them at rest): what the opened card cannot hold goes
    under it on the first More, once."""
    m = cards
    monkeypatch.setattr(telegram, 'edit_message', AsyncMock())
    monkeypatch.setattr(telegram, 'answer_tap', AsyncMock())
    m.send_to_approver = AsyncMock()
    req = pending_ask(m, original='Can you share the export?')
    rows = [[{'text': 'Run', 'callback_data': f'ask:{req.id}:yes'}, {'text': 'More', 'callback_data': f'ask:{req.id}:more'}]]
    later = ['the rest of it', 'and the last of it']

    def deliver(msg_id):
        meta = {'ask_request_id': req.id, 'telegram_buttons': rows, 'card_for': f'#{req.id}',
                'card_hash': askcard.card_hash(req), 'card_more': 'The card, opened', 'card_more_follow': later}
        row = m.store.add_outbox(f'tg:{OWNER_TG}', f'tg:{OWNER_TG}', 'telegram', 'The card', meta, 'approval')
        m.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:{OWNER_TG}:{msg_id}')

    deliver('61')
    assert asyncio.run(askcard.tap(m, tap_of(req.id, 'more', msg_id='61')))['result'] == 'opened'
    m.send_to_approver.assert_awaited_once_with('', kind='approval', ask=req.id, follow_on=later,
                                                follow_reply_to='61')          # right under the card
    # Hide, then More again: nothing more is sent (and Hide takes nothing back).
    assert asyncio.run(askcard.tap(m, tap_of(req.id, 'less', msg_id='61')))['result'] == 'folded'
    assert asyncio.run(askcard.tap(m, tap_of(req.id, 'more', msg_id='61')))['result'] == 'opened'
    # A reminder's new card for the same ask, then More on it: nothing more.
    deliver('62')
    assert asyncio.run(askcard.tap(m, tap_of(req.id, 'more', msg_id='62')))['result'] == 'opened'
    assert m.send_to_approver.await_count == 1
    assert m.store.get_request(req.id).state == 'pending'             # opening decides nothing


@pytest.mark.asyncio
async def test_a_long_card_is_sent_whole_with_its_buttons_on_the_last_message(tmp_path, monkeypatch):
    from tests.test_owner_channel import TG as OWNER_CHAT, build
    m, channel = build(tmp_path, monkeypatch)
    tid = m.store.create_task('Tracker', [])['id']
    reqs = []
    for text in ('On it.', LONG_MESSAGE):
        req = m.store.create_request(chat_id='owner', sender='Robin', sender_name='Robin', mode='imessage', subject='',
                                     original_message='reply', summary='reply', scopes=[], prompt='p',
                                     state='pending', task_id=tid)
        item = {'key': f'-2010:{len(text)}', 'title': 'Rowan Ellis: export', 'when': WHEN, 'detail': 'Tracker Team',
                'messages': [{'sender': 'Rowan Ellis', 'text': INCOMING, 'when': WHEN}]}
        confirm = {'tool': TG, 'args': {'chat': '-1001', 'text': text}, 'kind': 'send'}
        m.store.set_state(req.id, 'pending', status={'confirm': confirm, 'feed_source': 'cobalt_chat',
                                                    'prepare': {'item': item}})
        reqs.append((m.store.get_request(req.id), confirm, text))
    # A short reply to a 6,000-character message: the message goes on whole, and the buttons are on the last one.
    req, confirm, _ = reqs[0]
    channel.sent.clear()
    await m.send_to_approver(await askcard.held_card(m, req, confirm), kind='approval', ask=req.id)
    assert len(channel.sent) > 1 and words(INCOMING) in words(' '.join(b for _, b, _, _ in channel.sent))
    assert [bool((meta or {}).get('telegram_buttons')) for *_, meta in channel.sent] == [False] * (len(channel.sent) - 1) + [True]
    assert telegram.visible(channel.sent[-1][1]).endswith('Message: On it.')
    # A 5,000+ character reply: the same, whole.
    req, confirm, text = reqs[1]
    channel.sent.clear()
    await m.send_to_approver(await askcard.held_card(m, req, confirm), kind='approval', ask=req.id)
    assert len(channel.sent) >= 2 and [t for t, *_ in channel.sent] == [OWNER_CHAT] * len(channel.sent)
    assert words(LONG_MESSAGE) in words(' '.join(b for _, b, _, _ in channel.sent))
    assert (channel.sent[-1][3] or {}).get('telegram_buttons')
    await m.close_all()


# ---------------------------------------------------------------------------------------------
# (7) the email card (2026-12-12): "Reply to <name>", a blank line, then subject and body, then the
# incoming message behind More.
# ---------------------------------------------------------------------------------------------

from tests.test_email_card_whole import BODY as MAIL_BODY, DRAFT, REPLY_ALL, SEND, held  # noqa: E402

GMAIL_FORWARD = 'mcp__example-google__forward_gmail_message'


def email_faces(m, req, text):
    rest, more, follow, later, im, labels = faces(m, req, text)
    return [telegram.visible(rest), telegram.visible(more), im], labels


def test_a_held_reply_reads_header_source_original_then_the_reply_whole(manager):
    # The held call has only an address; the name is the incoming email's sender's.
    req, text = held(manager, SEND, {**REPLY_ALL, 'to': 'dana@example.com'}, n=71)
    surfaces, labels = email_faces(manager, req, text)
    for face in (surfaces[0], surfaces[2]):                       # at rest, iMessage
        assert face.split('\n\n')[0] == 'Approval needed: Reply to Dana Lee about Call notes'
        assert face.index('\n\n↩ Dana Lee · email') < face.index('Original email') < face.index('I would reply')
        assert ('To: Dana Lee <dana@example.com>\nCc: lee@example.com\nSubject: Re: Call notes\n\nMessage:\n' + MAIL_BODY) in face
        assert face.count(MAIL_BODY) == 1
    assert labels[0] == 'Send' and 'More' not in labels          # all of it is on the card: no More


def test_more_is_offered_only_when_it_opens_something(manager):
    """More only where it opens something (2026-12-12): never for the words that asked, which are whole at rest."""
    req, text = held(manager, SEND, n=73)
    long_req, long_text = held(manager, SEND, n=74, item={'gist': 'Notes from the call, point by point. ' * 12})
    for r, t in ((req, text), (long_req, long_text)):
        rest, markup, more, _ = askcard.render_card(t, r.id, 'telegram', req=r, manager=manager)
        assert more == '' and 'More' not in [b['text'] for row in markup for b in row]
    assert telegram.visible(rest).count('point by point') == 12
    # The other write of the same job is behind it.
    other = asyncio.run(askcard.held_card(manager, req, req.status['confirm'], extra_why='A second write waits on its own card.'))
    rest, markup, more, _ = askcard.render_card(other, req.id, 'telegram', req=req, manager=manager)
    assert [b['text'] for row in markup for b in row][-1] == 'More'
    assert 'A second write' not in telegram.visible(rest)
    assert telegram.visible(more).endswith('Related: A second write waits on its own card.')


def test_the_name_is_an_address_only_when_no_name_is_known(manager, monkeypatch):
    req = chat_req(manager, '-2011:1')

    def face(to):
        surfaces, _ = email_faces(manager, req, card(manager, req, MAIL, {'to': to, 'subject': 'Board review',
                                                                         'body': 'Hi Zoe,\n\nSee you Friday.'}))
        assert surfaces[0] == surfaces[2]
        return surfaces[0]
    for to, want in (('Zoe Park <zoe@example.net>', 'Zoe Park'), ('zoe@example.net', 'zoe@example.net')):
        assert face(to).split('\n\n')[0] == f'Approval needed: Email {want} about Board review'
    # His contacts know the address: their name, with the address it goes to.
    monkeypatch.setattr(manager.store, 'name_for_email', lambda addr: 'Zoe Park' if addr == 'zoe@example.net' else '')
    shown = face('zoe@example.net')
    assert shown.startswith('Approval needed: Email Zoe Park about') and 'To: Zoe Park <zoe@example.net>' in shown


@pytest.mark.parametrize('args,who,lines', [
    ({**REPLY_ALL, 'to': 'dana@example.com', 'cc': ''}, 'Dana Lee', 'To: Dana Lee <dana@example.com>\nSubject'),
    ({**REPLY_ALL, 'to': 'dana@example.com'}, 'Dana Lee', 'To: Dana Lee <dana@example.com>\nCc: lee@example.com\nSubject'),
    ({**REPLY_ALL, 'to': 'dana@example.com, Omar Diaz <omar@example.com>', 'cc': ''}, 'Dana Lee and 1 more',
     'To: dana@example.com, Omar Diaz <omar@example.com>\nSubject'),                                  # several
    ({**REPLY_ALL, 'to': 'dana@example.com', 'cc': '', 'bcc': 'lee@example.com'}, 'Dana Lee',
     'To: Dana Lee <dana@example.com>\nBcc: lee@example.com\nSubject'),
    (REPLY_ALL, 'Dana Lee', 'To: Dana Lee and everyone on the email\nCc: lee@example.com\nSubject'),   # reply all
    ({**REPLY_ALL, 'cc': ''}, 'Dana Lee', 'To: Dana Lee and everyone on the email\nSubject'),
])
def test_everyone_the_email_goes_to_is_on_the_card(manager, args, who, lines):
    req, text = held(manager, SEND, args, n=72 + len(str(args)))
    surfaces, _ = email_faces(manager, req, text)
    for face in (surfaces[0], surfaces[2]):
        assert face.split('\n\n')[0] == f'Approval needed: Reply to {who} about Call notes'
        assert lines + ': Re: Call notes' in face and '…' not in face


def test_a_new_email_a_forward_and_a_held_draft(manager):
    req = chat_req(manager, '-2012:1')
    new = {'to': 'Zoe Park <zoe@example.net>', 'subject': 'Board review', 'body': 'Hi Zoe,\n\nSee you Friday.'}

    def face(r, t):
        surfaces, labels = email_faces(manager, r, t)
        assert surfaces[0] == surfaces[2]
        return surfaces[0], labels
    shown, labels = face(req, card(manager, req, MAIL, new))
    assert shown.startswith('Approval needed: Email Zoe Park about Board review\n') and labels[0] == 'Send'
    assert 'I would send\nTo: Zoe Park <zoe@example.net>\nSubject: Board review\n\nMessage:\nHi Zoe,' in shown
    fwd = {'to': 'Zoe Park <zoe@example.net>', 'subject': 'Fwd: Call notes', 'body': 'Zoe, see below.',
           'forward_message_id': 'fwd-1'}
    shown, _ = face(req, card(manager, req, GMAIL_FORWARD, fwd))
    assert shown.startswith('Approval needed: Forward the email to Zoe Park about Call notes\n')
    dreq, dtext = held(manager, DRAFT, n=90)
    shown, labels = face(dreq, dtext)
    assert shown.startswith('Approval needed: Save a draft reply to Dana Lee about Call notes\n') and 'I would save\n' in shown
    assert labels[0] == 'Draft' and 'Send' not in labels
    shown, _ = face(req, card(manager, req, DRAFT, new))
    assert shown.startswith('Approval needed: Save a draft to Zoe Park about Board review\n')
