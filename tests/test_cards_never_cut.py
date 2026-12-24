"""No part of an ask card is ever a cut piece of text (the owner's rule, 2026-12-12): summarize instead,
and only when that makes it much shorter.

* The headline's detail is a whole phrase or nothing; a sentence it carries is not said again.
* PRIMARY words, the message that would go out (a text, a Telegram message, an email), are whole at
  rest and opened, continuing word for word in messages sent right under the card with it.
* SECONDARY words, everything that explains the action (someone's words on the trigger line, an
  agent's brief past its task line, a long description), are whole at rest when short; when long, a
  model-written summary of all of it at rest (kept on the ask by a hash of its text, used only when much
  shorter), or with no usable summary whole (someone's long words: the trigger line is who and when). The whole
  is always behind More; what the opened card cannot hold is sent under the card on the first More
  tap, once.
* Nothing twice: words the card already shows whole get no summary or quote of them again.
* iMessage has no More: the card is whole there.

Invented people, repos and chats only; no model is called (prepare.ask_model is a stub here)."""
import asyncio
import re
import time
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, ownertext, prepare, replystyle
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
    return telegram.visible(face).rpartition('\n\n')[2]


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
    tool, args, source, primary = KINDS[n]
    req = chat_req(manager, f'-2001:{n}', LONG_ASK)
    text = card(manager, req, tool, args)
    rest, more, follow, later, im, labels = faces(manager, req, text)
    no_cut_parts(rest, more, im, *follow, *later)
    assert size(rest) <= askcard.CARD_ROOM and size(more) <= askcard.CARD_ROOM
    # Their long words (no model, so no summary) are not at rest: who and when only.
    assert trigger_line(rest).startswith('↩ Rowan Ellis · ') and 'Two ideas' not in trigger_line(rest)
    assert words(LONG_ASK) in words(im)
    if source and primary:
        # The message he approves: whole at rest, with what one card cannot hold sent with the card.
        shown = block_with(rest, source.split()[0]) if follow else telegram.visible(rest)
        assert words(source) in words(shown + ' ' + ' '.join(follow))
    elif source:
        # A long explaining part with no summary: whole at rest (a card is never only its header), opened and on iMessage.
        assert words(source) in words(telegram.visible(rest) + ' ' + ' '.join(follow))
        assert words(source) in words(telegram.visible(more) + ' ' + ' '.join(later)) and words(source) in words(im)
    assert labels[-1] == 'More'


# ---------------------------------------------------------------------------------------------
# (2) the headline: a whole phrase or none; nothing on a card is said twice
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('first', [
    'Add a CSV export.',
    'Add a CSV export of the task list and a reminder the day before a task is due, for every board we run.'])
def test_headline_never_carries_a_cut_sentence_and_never_repeats_it(manager, first):
    brief = first + ' Then run the tests.\n\nKeep the current board layout as it is.'
    req = chat_req(manager, f'-2002:{len(first)}')
    rest, more, follow, later, im, _ = faces(manager, req, card(manager, req, AGENT, {'brief': brief, 'repo': 'acme/tracker'}))
    head = telegram.visible(rest).split('\n', 1)[0]
    assert '…' not in head and len(head) <= askcard.HEADLINE_MAX
    assert head.partition(' — ')[2] in ('', first)                # a whole sentence, or nothing
    assert head.startswith('Build acme/tracker')
    shown = telegram.visible(rest)
    assert shown.count(first) == 1 and words(brief) in words(shown)      # a short brief is whole at rest
    assert telegram.visible(more).count(first) == 1 and im.count(first) == 1


@pytest.mark.parametrize('message,carried', [
    ('Sending the export now.', True),
    ('Quick update on the viewer: building a branded export page for the tracker, with the logo and numbers.', False),
    ('Sending it now.\n\nThe export is attached.', False),
])
def test_a_message_is_in_the_headline_only_when_all_of_it_fits(manager, message, carried):
    req = chat_req(manager, f'-2003:{len(message)}')
    rest, more, follow, later, im, _ = faces(manager, req, card(manager, req, TEXT, {'name': 'Dana Lee', 'text': message}))
    head = telegram.visible(rest).split('\n', 1)[0]
    assert head == ('Text Dana Lee — ' + message if carried else 'Text Dana Lee')
    shown = telegram.visible(rest)
    assert words(message) in words(shown) and shown.count(message.split('\n')[0]) == 1
    assert message in telegram.visible(more) and message in im


@pytest.mark.parametrize('message,head', [
    ('Running ten minutes late.', 'Waiting — Message Dana Lee — Running ten minutes late.'),
    ('Quick update on the viewer: building a branded export page for the tracker, with the logo and the '
     'weekly numbers.', 'Waiting — Message Dana Lee'),
])
def test_the_waiting_reminder_headline_is_never_cut(tmp_path, monkeypatch, message, head):
    m, req = approver_manager(tmp_path, monkeypatch)
    m.store.set_state(req.id, 'pending', status={'held_message': {'label': 'Dana Lee', 'text': message}})
    body = ownertext.ask('Dana Lee', message)
    asyncio.run(m.send_to_approver('Still waiting on you\n\n' + body + '\n\nExpires in about 3 hours.',
                                   kind='approval', ask=req.id))
    sent = telegram.visible(m.send.call_args.args[1])
    assert sent.split('\n', 1)[0] == head
    assert '…' not in sent
    assert sent.count(message) <= 1


SHORT_SAID = 'Can you check the shared folder before Friday?'
LONG_SAID = 'Check the shared folder. ' + 'One more detail about the folder please. ' * 20 + 'THE LAST WORDS'


@pytest.mark.parametrize('said', [SHORT_SAID, LONG_SAID])
@pytest.mark.parametrize('form', ['plain ask', 'reminder', 'answer card', 'held build reminder'])
def test_their_words_are_on_a_card_once(tmp_path, monkeypatch, form, said):
    """Every card form: their words are at rest at most once, whole (or as one summary, never both)."""
    m, sent = _telegram_owner(tmp_path)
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
    shown = telegram.visible(sent[-1][1])
    probe = 'shared folder before Friday' if said == SHORT_SAID else 'THE LAST WORDS'
    summary = 'asks for the shared folder to be checked'
    assert shown.count(probe) + shown.count(summary) <= 1, shown
    assert '…' not in shown
    if form != 'answer card':
        assert shown.count(probe) + shown.count(summary) == 1, shown       # once, never twice
    if said == LONG_SAID:
        assert 'THE LAST WORDS' not in shown                               # long: never dumped at rest
        assert 'THE LAST WORDS' in telegram.visible(sent[-1][3].get('card_more') or '')


# ---------------------------------------------------------------------------------------------
# (3) primary words: a long text and Telegram message are whole, continuing with the card
# ---------------------------------------------------------------------------------------------

LONG_MESSAGE = '\n\n'.join(f'Line {i}: the export for board {i} is ready and its reminders are set for Thursday.'
                           for i in range(1, 75))


@pytest.mark.parametrize('tool,args', [(TEXT, {'name': 'Dana Lee'}), (TG, {'chat': '-1001'})])
def test_a_long_text_and_telegram_message_are_whole_with_a_follow_on(manager, tool, args):
    assert len(LONG_MESSAGE) > 6000
    req = chat_req(manager, f'-2004:{tool}')
    rest, more, follow, later, im, labels = faces(manager, req, card(manager, req, tool, {**args, 'text': LONG_MESSAGE}))
    assert follow and not later
    for face in (rest, more):
        assert size(face) <= askcard.CARD_ROOM
        head = block_with(face, 'Line 1:')
        assert LONG_MESSAGE.startswith(head) and head
        assert words(head + ' ' + ' '.join(follow)) == words(LONG_MESSAGE)   # word for word, once
    assert block_with(rest, 'Line 1:') == block_with(more, 'Line 1:')      # the same place at rest and opened
    assert all(p in LONG_MESSAGE and p == telegram.visible(p) for p in follow)
    no_cut_parts(rest, more, *follow)
    assert LONG_MESSAGE in im


# ---------------------------------------------------------------------------------------------
# (4) summaries, with a stub model; and the fallback without one
# ---------------------------------------------------------------------------------------------

def test_a_long_incoming_message_is_one_sentence_at_rest_and_whole_behind_more(manager, monkeypatch):
    calls = stub(monkeypatch)
    req = chat_req(manager, '-2005:1', LONG_ASK)
    text = card(manager, req, TG, {'chat': '-1001', 'text': 'On it.'})
    rest, more, follow, later, im, labels = faces(manager, req, text)
    line = trigger_line(rest)
    assert line.startswith('↩ Rowan Ellis asks for a CSV export of the task list and a reminder before tasks are due')
    assert line.endswith(' PM') and 'Friday review' not in telegram.visible(rest)   # who, when; not a quotation
    assert ':' not in line.partition(' · ')[0]
    assert words(LONG_ASK) in words(more) and words(LONG_ASK) in words(im)
    assert labels[-1] == 'More' and not follow and not later
    assert len(calls) == 1 and 'Rowan Ellis' in calls[0] and 'one sentence' in calls[0].lower()
    kept = manager.store.get_request(req.id).status[askcard.SUMMARIES_KEY]
    assert list(kept.values()) == [TRIGGER_SAYS]


def test_a_long_agent_brief_is_its_summary_at_rest_and_whole_behind_more(manager, monkeypatch):
    calls = stub(monkeypatch)
    req = chat_req(manager, '-2005:2')
    rest, more, follow, later, im, labels = faces(manager, req, card(manager, req, AGENT, {'brief': BRIEF, 'repo': 'acme/tracker'}))
    shown = telegram.visible(rest)
    assert ACTION_SAYS in shown and 'Definition of done' not in shown
    assert '<blockquote' not in telegram.to_html(rest)
    assert words(BRIEF) in words(more) and words(BRIEF) in words(im)
    assert '<blockquote' not in telegram.to_html(more)          # whole behind More, as plain lines
    assert len(calls) == 1 and 'acme/tracker' in calls[0]


@pytest.mark.parametrize('case', ['too long', 'new figure', 'fails', 'slow'])
def test_without_a_usable_summary_long_words_are_behind_more(manager, monkeypatch, case):
    ask = LONG_ASK if case != 'too long' else ('Could we get a CSV export of the task list for the Friday review, '
                                               'and also a reminder the day before something is due on the board?')
    assert len(ask) > askcard.TRIGGER_SHORT
    says = {'too long': 'Rowan Ellis asks whether the team could get a CSV export of the task list for the Friday '
                        'review and also a reminder on the day before something is due.',
            'new figure': 'Rowan Ellis asks for 12 boards to be exported before the review.'}.get(case, TRIGGER_SAYS)
    if case == 'slow':
        monkeypatch.setattr(replystyle, 'SUMMARY_TIMEOUT_S', 0.05)
    calls = stub(monkeypatch, trigger_says=says, fail=case == 'fails', delay=1.0 if case == 'slow' else 0.0)
    req = chat_req(manager, f'-2006:{case}', ask)
    started = time.time()
    text = card(manager, req, TG, {'chat': '-1001', 'text': 'On it.'})
    assert time.time() - started < 3                                  # never held back for it
    rest, more, follow, later, im, labels = faces(manager, req, text)
    assert re.fullmatch(r'↩ Rowan Ellis · [^·]*\d:\d\d [AP]M', trigger_line(rest))   # who and when, no words
    assert says not in telegram.visible(rest) and 'CSV export' not in trigger_line(rest)
    assert labels[-1] == 'More' and words(ask) in words(more) and words(ask) in words(im)
    no_cut_parts(rest, more)
    assert askcard.SUMMARIES_KEY not in (manager.store.get_request(req.id).status or {})
    if case == 'new figure':
        assert len(calls) == 2 and 'figures' in calls[1]              # told what was wrong, once


def test_without_a_summary_a_three_paragraph_brief_is_whole_on_the_card(manager):
    req = chat_req(manager, '-2006:brief')
    rest, more, follow, later, im, labels = faces(manager, req, card(manager, req, AGENT, {'brief': BRIEF, 'repo': 'acme/tracker'}))
    shown = telegram.visible(rest)
    assert shown.split('\n')[0] == 'Build acme/tracker — Add a CSV export of the task list to the tracker.'
    assert words(BRIEF) in words(shown)                    # never only the headline
    # All of it is on the card, so there is nothing for More to open.
    assert labels[-1] == 'Skip' and words(BRIEF) in words(im)


# ---------------------------------------------------------------------------------------------
# (5) a summary is written once, kept, and shown the same every time; an edit drops it
# ---------------------------------------------------------------------------------------------

def test_render_again_shows_the_kept_summary_and_calls_no_model(manager, monkeypatch):
    calls = stub(monkeypatch)
    req = chat_req(manager, '-2007:1', LONG_ASK)
    text = card(manager, req, TG, {'chat': '-1001', 'text': 'On it.'})
    assert len(calls) == 1
    req = manager.store.get_request(req.id)
    first = faces(manager, req, text)
    for _ in range(3):                                               # More, Hide, a re-layout
        assert faces(manager, req, text) == first
    assert card(manager, req, TG, {'chat': '-1001', 'text': 'On it.'}) == text     # built again: kept, no model
    assert len(calls) == 1
    # New words from Rowan Ellis: the kept summary is not theirs, so it is not shown.
    status = dict(req.status)
    item = dict(status['prepare']['item'])
    item['messages'] = [{'sender': 'Rowan Ellis', 'text': LONG_ASK.replace('Friday', 'Monday'), 'when': WHEN}]
    status['prepare'] = {**status['prepare'], 'item': item}
    manager.store.set_state(req.id, 'pending', status=status)
    stub(monkeypatch, fail=True)
    fresh = manager.store.get_request(req.id)
    rebuilt = card(manager, fresh, TG, {'chat': '-1001', 'text': 'On it.'})
    rest, more, *_ = faces(manager, fresh, rebuilt)
    assert TRIGGER_SAYS not in telegram.visible(rest) and 'Monday review' not in telegram.visible(rest)
    assert 'Monday review' in telegram.visible(more)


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


@pytest.mark.parametrize('summarized', [True, False])
def test_a_6000_character_incoming_message_is_one_card_at_rest_and_whole_on_more(manager, monkeypatch, summarized):
    assert len(INCOMING) >= 6000
    if summarized:
        stub(monkeypatch, trigger_says='Rowan Ellis asks for the reminder column and the owner name on every export.')
    req = chat_req(manager, f'-2008:{summarized}', INCOMING)
    text = card(manager, req, TG, {'chat': '-1001', 'text': 'On it.'})
    rest, more, follow, later, im, labels = faces(manager, req, text)
    assert follow == [] and later                                    # nothing goes with the card
    assert size(rest) <= askcard.CARD_ROOM and size(more) <= askcard.CARD_ROOM
    head = block_with(more, 'Point 1:')
    assert INCOMING.startswith(head) and head
    assert words(head + ' ' + ' '.join(later)) == words(INCOMING)      # whole, word for word, once
    assert all(p in INCOMING for p in later)
    if summarized:
        assert trigger_line(rest).startswith('↩ Rowan Ellis asks for the reminder column')
    else:
        assert re.fullmatch(r'↩ Rowan Ellis · [^·]*\d:\d\d [AP]M', trigger_line(rest))   # who and when only
    assert 'Point 1' not in telegram.visible(rest) and labels[-1] == 'More'
    assert 'On it.' in telegram.visible(rest) and 'On it.' in telegram.visible(more)   # the reply stays on the card
    no_cut_parts(rest, more, im, *later)
    assert INCOMING in im                                             # iMessage: whole, in one text


@pytest.mark.parametrize('summarized', [True, False])
def test_more_sends_the_rest_of_their_words_once(cards, monkeypatch, summarized):
    m = cards
    if summarized:
        stub(monkeypatch, trigger_says='Rowan Ellis asks for the reminder column and the owner name on every export.')
    edits = AsyncMock()
    monkeypatch.setattr(telegram, 'edit_message', edits)
    monkeypatch.setattr(telegram, 'answer_tap', AsyncMock())
    m.send_to_approver = AsyncMock()
    req = chat_req(m, f'-2009:{summarized}', INCOMING)
    confirm = {'tool': TG, 'args': {'chat': '-1001', 'text': 'On it.'}}
    m.store.set_state(req.id, 'pending', status={**req.status, 'confirm': confirm})
    req = m.store.get_request(req.id)
    text = asyncio.run(askcard.held_card(m, req, confirm))
    later = []
    rest, markup, more, follow = askcard.render_card(text, req.id, 'telegram', req=req, manager=m, more_follow=later)
    assert follow == [] and later and size(rest) <= askcard.CARD_ROOM

    def deliver(msg_id):
        meta = {'ask_request_id': req.id, 'telegram_buttons': markup, 'card_for': f'#{req.id}',
                'card_hash': askcard.card_hash(req), 'card_more': more, 'card_more_follow': later}
        row = m.store.add_outbox(f'tg:{OWNER_TG}', f'tg:{OWNER_TG}', 'telegram', rest, meta, 'approval')
        m.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:{OWNER_TG}:{msg_id}')

    deliver('61')
    assert asyncio.run(askcard.tap(m, tap_of(req.id, 'more', msg_id='61')))['result'] == 'opened'
    m.send_to_approver.assert_awaited_once_with('', kind='approval', ask=req.id, follow_on=later,
                                                follow_reply_to='61')          # right under the card
    sent = m.send_to_approver.await_args.kwargs['follow_on']
    assert words(block_with(more, 'Point 1:') + ' ' + ' '.join(sent)) == words(INCOMING)
    # Hide, then More again: nothing more is sent (and Hide takes nothing back).
    assert asyncio.run(askcard.tap(m, tap_of(req.id, 'less', msg_id='61')))['result'] == 'folded'
    assert asyncio.run(askcard.tap(m, tap_of(req.id, 'more', msg_id='61')))['result'] == 'opened'
    # A re-layout of the card, then More: nothing more.
    assert asyncio.run(askcard.rerender(m, req.id)).get('text')
    assert asyncio.run(askcard.tap(m, tap_of(req.id, 'more', msg_id='61')))['result'] == 'opened'
    # A reminder's new card for the same ask, then More on it: nothing more.
    deliver('62')
    assert asyncio.run(askcard.tap(m, tap_of(req.id, 'more', msg_id='62')))['result'] == 'opened'
    assert m.send_to_approver.await_count == 1
    assert m.store.get_request(req.id).state == 'pending'             # opening decides nothing


@pytest.mark.asyncio
async def test_sending_a_card_sends_primary_words_with_it_and_secondary_words_only_on_more(tmp_path, monkeypatch):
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
    # A short reply to a 6,000-character message: one card, nothing under it; the rest waits for More.
    req, confirm, _ = reqs[0]
    channel.sent.clear()
    await m.send_to_approver(await askcard.held_card(m, req, confirm), kind='approval', ask=req.id)
    assert len(channel.sent) == 1
    meta = channel.sent[0][3]
    assert meta['card_more_follow'] and all(p in INCOMING for p in meta['card_more_follow'])
    # A 5,000+ character reply: it is whole at rest, its rest sent with the card as it arrives.
    req, confirm, text = reqs[1]
    channel.sent.clear()
    await m.send_to_approver(await askcard.held_card(m, req, confirm), kind='approval', ask=req.id)
    assert len(channel.sent) >= 2 and [t for t, *_ in channel.sent] == [OWNER_CHAT] * len(channel.sent)
    card_text, rest_of_it = channel.sent[0][1], [b for _, b, _, _ in channel.sent[1:]]
    assert words(block_with(card_text, 'Line 1:') + ' ' + ' '.join(rest_of_it)) == words(LONG_MESSAGE)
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


def test_a_held_reply_reads_reply_to_name_then_subject_then_body_then_trigger(manager):
    # The held call has only an address; the name is the incoming email's sender's.
    req, text = held(manager, SEND, {**REPLY_ALL, 'to': 'dana@example.com'}, n=71)
    surfaces, labels = email_faces(manager, req, text)
    for face in surfaces:                                         # at rest, opened, iMessage
        blocks_ = face.split('\n\n')
        assert blocks_[0] == 'Reply to Dana Lee' and face.split('\n')[1] == ''      # a blank line under it
        assert blocks_[1] == 'Re: Call notes\nto Dana Lee, cc lee@example.com'
        assert face.index('Re: Call notes') < face.index(MAIL_BODY) < face.index('↩')
        assert face.count('Call notes') == 1                      # the subject's words, once
        assert ' — ' not in blocks_[0] and 'dana@example.com' not in face
    assert labels[0] == 'Send' and 'More' not in labels          # the card reads the same opened: no More


def test_more_is_offered_only_when_it_opens_something(manager):
    """More only where it opens something (2026-12-12). A card that reads the same opened as at
    rest has no More; one whose incoming message is long (and so not at rest) has it."""
    req, text = held(manager, SEND, n=73)
    rest, markup, more, _ = askcard.render_card(text, req.id, 'telegram', req=req, manager=manager)
    assert ' '.join(telegram.visible(more).split()) == ' '.join(telegram.visible(rest).split())
    assert 'More' not in [b['text'] for row in markup for b in row]
    long_req, long_text = held(manager, SEND, n=74, item={'gist': 'Notes from the call, point by point. ' * 12})
    rest, markup, more, _ = askcard.render_card(long_text, long_req.id, 'telegram', req=long_req, manager=manager)
    assert 'point by point' not in telegram.visible(rest) and 'point by point' in telegram.visible(more)
    assert [b['text'] for row in markup for b in row][-1] == 'More'


def test_the_name_is_an_address_only_when_no_name_is_known(manager, monkeypatch):
    req = chat_req(manager, '-2011:1')
    for to, want in (('Zoe Park <zoe@example.net>', 'Email Zoe Park'), ('zoe@example.net', 'Email zoe@example.net')):
        surfaces, _ = email_faces(manager, req, card(manager, req, MAIL, {'to': to, 'subject': 'Board review',
                                                                         'body': 'Hi Zoe,\n\nSee you Friday.'}))
        assert all(face.split('\n\n')[0] == want for face in surfaces)
    # His contacts know the address: their name.
    monkeypatch.setattr(manager.store, 'name_for_email', lambda addr: 'Zoe Park' if addr == 'zoe@example.net' else '')
    surfaces, _ = email_faces(manager, req, card(manager, req, MAIL, {'to': 'zoe@example.net', 'subject': 'Board review',
                                                                     'body': 'Hi Zoe,\n\nSee you Friday.'}))
    assert surfaces[0].split('\n\n')[0] == 'Email Zoe Park'


@pytest.mark.parametrize('args,head,line', [
    ({**REPLY_ALL, 'to': 'dana@example.com', 'cc': ''}, 'Reply to Dana Lee', None),                 # one person
    ({**REPLY_ALL, 'to': 'dana@example.com'}, 'Reply to Dana Lee', 'to Dana Lee, cc lee@example.com'),
    ({**REPLY_ALL, 'to': 'dana@example.com, Omar Diaz <omar@example.com>', 'cc': ''},
     'Reply to Dana Lee and 1 more', 'to Dana Lee, Omar Diaz'),                                     # several
    (REPLY_ALL, 'Reply to Dana Lee', 'reply all, cc lee@example.com'),                              # reply all
    ({**REPLY_ALL, 'cc': ''}, 'Reply to Dana Lee', 'reply all'),
])
def test_the_recipients_line_only_when_it_adds_something(manager, args, head, line):
    req, text = held(manager, SEND, args, n=72 + len(str(args)))
    surfaces, _ = email_faces(manager, req, text)
    for face in surfaces:
        blocks_ = face.split('\n\n')
        assert blocks_[0] == head
        assert blocks_[1] == 'Re: Call notes' + ('\n' + line if line else '')
        assert '…' not in face


def test_a_new_email_a_forward_and_a_held_draft(manager):
    req = chat_req(manager, '-2012:1')
    new = {'to': 'Zoe Park <zoe@example.net>', 'subject': 'Board review', 'body': 'Hi Zoe,\n\nSee you Friday.'}
    surfaces, labels = email_faces(manager, req, card(manager, req, MAIL, new))
    assert surfaces[0].startswith('Email Zoe Park\n\nBoard review\n\nHi Zoe,') and labels[0] == 'Send'
    fwd = {'to': 'Zoe Park <zoe@example.net>', 'subject': 'Fwd: Call notes', 'body': 'Zoe, see below.',
           'forward_message_id': 'fwd-1'}
    surfaces, _ = email_faces(manager, req, card(manager, req, GMAIL_FORWARD, fwd))
    assert all(face.startswith('Forward to Zoe Park\n\nFwd: Call notes\n\nZoe, see below.') for face in surfaces)
    dreq, dtext = held(manager, DRAFT, n=90)
    surfaces, labels = email_faces(manager, dreq, dtext)
    assert all(face.startswith('Draft reply to Dana Lee\n\nRe: Call notes') for face in surfaces)
    assert labels[0] == 'Draft' and 'Send' not in labels
    surfaces, _ = email_faces(manager, req, card(manager, req, DRAFT, new))
    assert surfaces[0].startswith('Draft to Zoe Park\n\nBoard review')
