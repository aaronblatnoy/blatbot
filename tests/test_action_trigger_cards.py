"""Ask cards show what Blatbot will do, then what triggered it, laid out for reading (owner's rule,
2026-12-10).

On Telegram (parse_mode=HTML) a card at rest is:

    <b>💬 Example Team Chat</b>
    the exact message, plain
    <i>↩ Dana Whitfield: her own words, whole, joined on one line · 3:08 PM</i>
    [Approve] [Reject] [More]

(The earlier version with two quote boxes was too much, 2026-12-10.) The sender shows only
when it differs from the header's destination. No "Why:", no "from your Telegram", no "#N", nothing said twice; More swaps in the same layout
with every part whole. No part is ever cut, only summarized (2026-12-12): the
message that would go out is whole at rest; a long explaining part (their words, a brief) is a kept
model summary at rest, or with no summary (no model in tests) not at rest at all, and always whole
behind More. Fictional people and ids only."""
import asyncio
import json
import re

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, ownertext
from tests.test_askcard import OWNER_TG, cards, tap_of  # noqa: F401
from tests.test_prepare import make_request, manager  # noqa: F401

LONG_WHY = ('Dana Whitfield asked in the Example Team Chat on Dec 9 (11:50pm) to confirm the fix worked for '
            'Bram. I read the whole thread through today.')
BRIEF = ('Verify the activities-tab fix worked for Bram. Background: ' + ('Long detail about the repo. ' * 90)
         + '\n\nDefinition of done:\n1. Check the tab.\n2. Check the home page.\n3. Report.\n4. Close.')
CHAT_ITEM = {'key': '-1001:500', 'title': 'Dana Whitfield: can you move the <b>3:30</b> call to Thurs? & tell Lee',
             'when': '2026-12-10T20:06:28+00:00', 'detail': 'Example Team Chat\n[14:05] Lee Park: ok'}


def _chat_req(manager, item=None, source='cobalt_chat'):
    req, _ = make_request(manager, key=(item or CHAT_ITEM)['key'], source=source)
    status = dict(req.status)
    status['prepare'] = {**status['prepare'], 'item': item or CHAT_ITEM}
    status['feed_source'] = source
    manager.store.set_state(req.id, 'pending', status=status)
    return manager.store.get_request(req.id)


def _card(manager, req, tool, args, why=LONG_WHY, **kw):
    return asyncio.run(askcard.held_card(manager, req, {'tool': tool, 'args': args, 'why': why}, **kw))


def _labels(markup):
    return [b['text'] for row in markup or [] for b in row]


def test_no_reply_handle_anywhere():
    assert ownertext.reply_handle(472) == ''
    assert ownertext.reply_handle(472, edit=True) == ''


def test_message_card_is_destination_message_source_and_their_words(manager):
    req = _chat_req(manager)
    words = 'sure, moving it to Thurs 3:30 <ok?>'
    card = _card(manager, req, 'mcp__host__telegram_send', {'chat': '-1001', 'text': words, 'reply_to': 9})
    rest, markup = askcard.deliverable(card, req.id, 'telegram')
    html = telegram.to_html(rest)
    lines = html.split('\n')
    assert lines[0] == '<b>💬 Example Team Chat</b>' and lines[1] == 'sure, moving it to Thurs 3:30 &lt;ok?&gt;'
    assert '↩ Dana Whitfield: can you move the &lt;b&gt;3:30&lt;/b&gt;' in html
    assert '…' not in telegram.visible(rest)
    assert '<i>' in html and '<blockquote' not in html
    shown = telegram.visible(rest)
    for gone in ('Why', 'from your Telegram', 'reply to their message', '→'):
        assert gone not in shown
    assert not re.search(r'#\d', shown)
    # Nothing behind More: the verb, Skip and Edit are all at rest (at most three).
    assert _labels(markup) == ['Send', 'Skip', 'Edit']


def test_long_message_and_trigger_fold_and_more_shows_each_once(manager):
    item = {**CHAT_ITEM, 'messages': [
        {'sender': 'Lee Park', 'text': 'photo', 'when': '2026-12-10T20:05:00+00:00'},
        {'sender': 'Dana Whitfield', 'text': 'did this work for Bram? ' + 'Really need it visible. ' * 30,
         'when': '2026-12-10T20:06:28+00:00'}]}
    req = _chat_req(manager, item)
    words = 'on it, the list is empty this week. ' + ('More detail here. ' * 40)
    card = _card(manager, req, 'mcp__host__telegram_send', {'chat': '-1001', 'text': words})
    rest, markup = askcard.deliverable(card, req.id, 'telegram')
    assert _labels(markup) == ['Send', 'Skip', 'More']
    shown = telegram.visible(rest)
    # Layout A: the message cut at a word at rest, whole behind More; their long words, with no summary
    # (no model in tests), are not at rest: the trigger line is who and when, the words behind More.
    assert shown.count('on it, the list is empty this week.') == 1 and len(shown.split('\n')[1]) <= 201
    assert '↩ Dana Whitfield · ' in shown and 'did this work for Bram?' not in shown
    assert 'Lee Park' not in shown
    full = askcard.full_text(card)
    opened = telegram.visible(full)
    # Opened: the whole message and the whole trigger, each exactly once, the same headline once.
    assert opened.count(words.strip()) == 1
    assert opened.startswith('💬 Example Team Chat\n') and opened.count('Example Team Chat') == 1
    assert opened.count('did this work for Bram?') == 1
    assert 'photo' not in opened          # only the message that asked
    assert 'Why' not in opened
    assert len(opened) <= 4096


def test_agent_card_is_task_then_trigger_and_more_opens_the_brief(manager):
    req = _chat_req(manager)
    card = _card(manager, req, 'mcp__host__start_agent', {'brief': BRIEF, 'repo': 'cobalt-crm'})
    rest, markup = askcard.deliverable(card, req.id, 'telegram')
    html = telegram.to_html(rest)
    assert html.startswith('<b>🤖 cobalt-crm</b>\nVerify the activities-tab fix worked for Bram.')
    assert '↩ Dana Whitfield in Example Team Chat: can you move' in telegram.visible(rest)
    assert '<blockquote' not in html
    assert 'Definition of done' not in html and len(telegram.visible(rest).splitlines()[0]) <= 90
    assert telegram.visible(rest).count('Verify the activities-tab fix') == 1
    assert _labels(markup) == ['Build', 'Skip', 'More']
    full_html = telegram.to_html(askcard.full_text(card))
    # Opened: the same header, then the whole brief, plain (no quote).
    assert full_html.startswith('<b>🤖 cobalt-crm</b>\nVerify the activities-tab fix worked for Bram.')
    assert 'Background: Long detail' in full_html and 'Definition of done' in full_html
    assert '<blockquote' not in full_html
    # The one-line task is not repeated over the brief that starts with it.
    assert telegram.visible(askcard.full_text(card)).count('Verify the activities-tab fix') == 1


def test_email_trigger_shows_its_source_line_and_subject(manager):
    req, _ = make_request(manager)
    status = dict(req.status)
    status['prepare'] = {**status['prepare'], 'email': {
        'key': status['prepare']['item']['key'], 'from': 'Rob Lane <rob@example.org>',
        'when': '2026-12-08T17:24:00+00:00', 'subject': 'Thursday deck', 'body': 'Can you send the deck tonight?'}}
    manager.store.set_state(req.id, 'pending', status=status)
    req = manager.store.get_request(req.id)
    card = _card(manager, req, 'mcp__example-mail__send_email',
                 {'to': ['rob@example.org'], 'subject': 'Re: Thursday deck', 'body': 'Hi Rob,\n\nHere it is.'})
    rest, _ = askcard.deliverable(card, req.id, 'telegram')
    shown = telegram.visible(rest)
    assert shown.startswith('📧 Rob Lane\nRe: Thursday deck\nHi Rob,\nHere it is.')
    assert '↩ Can you send the deck tonight?' in shown         # no sender prefix: the header names Rob Lane
    assert '…' not in shown
    assert '↩ Can you send the deck tonight?' in telegram.visible(askcard.full_text(card) or rest)
    assert 'from your' not in shown and 'same thread' not in shown and 'Why' not in shown


def test_every_kind_of_card_stays_under_the_cap(manager):
    """Long heads, long messages, long triggers, a lead_why, an extra_why: at rest and opened always one
    Telegram message, every part whole, what does not fit continuing right under the card."""
    item = {**CHAT_ITEM, 'title': 'Dana Whitfield: ' + 'word ' * 600, 'detail': 'G' * 300}
    req = _chat_req(manager, item)
    calls = [
        ('mcp__host__start_agent', {'brief': BRIEF * 3, 'repo': 'x' * 300}),
        ('mcp__example-mail__send_email', {'to': ['dana@example.org'], 'subject': 'Re: deck ' * 30,
                                           'body': 'Hi Dana,\n\n' + 'Here. ' * 900}),
        ('mcp__host__telegram_send', {'chat': '-1001', 'text': 'yes ' * 1200}),
        ('mcp__example__do_a_thing', {'x': 1}),
    ]
    for tool, args in calls:
        card = _card(manager, req, tool, args, why=LONG_WHY * 3, extra_why=LONG_WHY, lead_why=LONG_WHY)
        later = []
        rest, _, more, follow = askcard.render_card(card, req.id, 'telegram', more_follow=later)
        # At rest and opened, one Telegram message each; at rest nothing follows the card.
        assert len(telegram.visible(rest)) <= askcard.CARD_ROOM and len(telegram.visible(more)) <= askcard.CARD_ROOM
        assert follow == []
        if tool.endswith('__send_email'):
            # An email's own words are whole on More: the opened card, then what does not fit right under it.
            have = telegram.visible(more) + ' ' + ' '.join(later)
            assert have.count('Here.') >= args['body'].count('Here.')
        # Nothing is cut with "…" but a header longer than a header may be (its whole is in the words).
        assert all('…' not in telegram.visible(x).split('\n', 1)[-1] for x in [more] + later)


def test_imessage_gets_the_opened_card_once_in_the_same_order(manager):
    req = _chat_req(manager)
    card = _card(manager, req, 'mcp__host__start_agent', {'brief': BRIEF, 'repo': 'cobalt-crm'})
    text, markup = askcard.deliverable(card, req.id, 'imessage')
    assert markup is None and 'Definition of done' in text
    assert text.startswith('🤖 cobalt-crm\nVerify the activities-tab fix')
    assert text.count('Verify the activities-tab fix') == 1
    assert '\n↩ Dana Whitfield in Example Team Chat: can you move the <b>3:30</b>' in text
    assert all(c not in text for c in telegram.CARD_MARKS + ownertext.CARD_FULL + ownertext.TRIGGER)


def test_trigger_words_never_make_a_card_pointless(manager):
    item = {**CHAT_ITEM, 'title': 'Dana Whitfield: that button does nothing, is it a placeholder?'}
    req = _chat_req(manager, item)
    card = _card(manager, req, 'mcp__host__telegram_send', {'chat': '-1001', 'text': 'fixing it now'})
    assert askcard.pointless(card) == ''


def test_plain_asks_fold_their_words(manager):
    text = ownertext.ask('Dana Whitfield', 'please ' * 200, group='Book Club',
                         would='Blatbot would read the club Drive and send email')
    rest, markup = askcard.deliverable(text, 12, 'telegram')
    shown = telegram.visible(rest)
    assert shown.startswith('Dana Whitfield, Book Club\n') and 'read the club Drive and send email' in shown
    assert 'please please' not in shown                                 # their long words are behind More
    assert _labels(markup) == ['Run', 'Skip', 'More']
    q = ownertext.ask('Dana Whitfield', 'words', note='Which day works? ' * 40)
    rest, markup = askcard.deliverable(q, 13, 'telegram', answer=True)
    assert telegram.visible(rest).count('Which day works?') >= 1


def test_which_lines_name_asks_not_numbers(manager):
    req, _ = make_request(manager)
    lines = manager._which_lines([manager.store.get_request(req.id)])
    assert lines and '#' not in lines


def test_more_tap_opens_and_hide_folds_as_html(cards, monkeypatch):
    m = cards
    req = _chat_req(m)
    m.store.set_state(req.id, 'pending', status={**(req.status or {}), 'confirm': {
        'tool': 'mcp__host__start_agent', 'args': {'brief': BRIEF, 'repo': 'cobalt-crm'}, 'why': LONG_WHY}})
    req = m.store.get_request(req.id)
    card = _card(m, req, 'mcp__host__start_agent', {'brief': BRIEF, 'repo': 'cobalt-crm'})
    built = []
    rest, markup, _, _ = askcard.render_card(card, req.id, 'telegram', card_into=built)
    from inkbox_claude.gate import cardcontract
    meta = cardcontract.put({'ask_request_id': req.id, 'card_for': f'#{req.id}', 'card_hash': askcard.card_hash(req)},
                            cardcontract.render(built[0]))
    row = m.store.add_outbox(f'tg:{OWNER_TG}', f'tg:{OWNER_TG}', 'telegram', rest, meta, 'approval')
    m.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:{OWNER_TG}:55')
    calls = []

    async def _call(method, payload, timeout=20.0):
        calls.append((method, payload))
        return {}
    monkeypatch.setattr(telegram, '_call', _call)
    monkeypatch.setattr(telegram, 'edit_message', _real_edit)     # the cards fixture stubs it
    out = asyncio.run(askcard.tap(m, tap_of(req.id, 'more')))
    assert out['result'] == 'opened'
    edit = [p for meth, p in calls if meth == 'editMessageText'][-1]
    assert edit['parse_mode'] == 'HTML' and '<blockquote' not in edit['text'] and 'Definition of done' in edit['text']
    assert [b['text'] for b in edit['reply_markup']['inline_keyboard'][0]] == ['Build', 'Skip', 'Hide']
    assert ['Edit'] in [[b['text'] for b in row] for row in edit['reply_markup']['inline_keyboard'][1:]]
    out = asyncio.run(askcard.tap(m, tap_of(req.id, 'less')))
    assert out['result'] == 'folded'
    edit = [p for meth, p in calls if meth == 'editMessageText'][-1]
    assert edit['text'] == telegram.to_html(rest)
    assert [b['text'] for b in edit['reply_markup']['inline_keyboard'][0]] == ['Build', 'Skip', 'More']
    assert m.store.get_request(req.id).state == 'pending'      # opening a card decides nothing
    json.dumps(meta)


_real_edit = telegram.edit_message


def test_send_message_sends_a_card_as_html(monkeypatch):
    calls = []

    async def _call(method, payload, timeout=20.0):
        calls.append(payload)
        return {'message_id': 7}
    monkeypatch.setattr(telegram, '_call', _call)
    from inkbox_claude.gate import cardcontract
    card = cardcontract.Card(cardcontract.SEND, icon='💬', header='A & B', body='<x>', trigger='↩ send it · 5:40 PM',
                             buttons=[cardcontract.Button('Send', 'ask:1:yes'), cardcontract.Button('Skip', 'ask:1:no')])
    asyncio.run(telegram.send_message('1', '', card=card))
    assert calls[0]['parse_mode'] == 'HTML'
    assert calls[0]['text'] == '<b>💬 A &amp; B</b>\n&lt;x&gt;\n<i>↩ send it · 5:40 PM</i>'   # escaped, never a quote
    assert 'entities' not in calls[0]


def test_card_never_shows_a_raw_chat_id(manager):
    req = _chat_req(manager)
    brief = 'Fix the tab, then report the result in the Example Team Chat (Telegram chat id -1001234567890). Done.'
    card = _card(manager, req, 'mcp__host__start_agent', {'brief': brief, 'repo': 'cobalt-crm'})
    for part in (askcard.deliverable(card, req.id, 'telegram')[0], askcard.full_text(card)):
        shown = telegram.visible(part)
        assert '1001234567890' not in shown and 'chat id' not in shown
    assert 'report the result in the Example Team Chat.' in telegram.visible(
        askcard.full_text(card) or askcard.deliverable(card, req.id, 'telegram')[0])
    assert askcard.no_ids('post it in chat -1001234567890 now', 'Deck Club') == 'post it in Deck Club now'


def test_trigger_is_the_asking_messages_not_a_transcript(manager):
    item = {**CHAT_ITEM, 'messages': [
        {'sender': 'Dana Whitfield', 'text': 'did this work for Bram? if he cannot see it it does not exist',
         'when': '2026-12-10T18:00:00+00:00'},
        {'sender': 'Dana Whitfield', 'text': 'I understand you wanted to check it but try to respond within an hour',
         'when': '2026-12-10T18:20:00+00:00'},
        {'sender': 'Lee Park', 'text': 'Understood. Thank you', 'when': '2026-12-10T18:21:00+00:00'},
        {'sender': 'Dana Whitfield', 'text': 'photo', 'when': '2026-12-10T18:27:00+00:00'},
        {'sender': 'Dana Whitfield', 'text': 'Did we miss this?', 'when': '2026-12-10T18:28:00+00:00'},
        {'sender': 'Dana Whitfield', 'text': '@example_owner', 'when': '2026-12-10T18:28:19+00:00'}]}
    req = _chat_req(manager, item)
    card = _card(manager, req, 'mcp__host__telegram_send', {'chat': '-1001', 'text': 'checking now'})
    rest = telegram.visible(askcard.deliverable(card, req.id, 'telegram')[0])
    assert rest.startswith('💬 Example Team Chat\nchecking now')
    trig = rest.split('\n')[-1]
    # One line: the messages that asked, joined, attachments as marks, then the time.
    assert trig.startswith('↩ Dana Whitfield: did this work for Bram? if he cannot see it it does not exist')
    assert '📷 Did we miss this? @example_owner' in trig and trig.endswith('PM') and '\n' not in trig
    assert 'photo' not in rest and 'Understood' not in rest and 'Understood' not in rest and 'respond within' not in rest


def test_group_trigger_names_chat_unless_headline_already_does(manager):
    item = {**CHAT_ITEM, 'title': 'Luke Ashworth: who has moved the needle most for outbound in the last 2 weeks?',
            'detail': 'Cobalt HQ Team Chat\n[14:05] Luke Ashworth: who has moved the needle most for outbound?'}
    req = _chat_req(manager, item)
    trig = askcard.trigger(req, manager)
    for header, expected in [
        ('Build outbound report', '↩ Luke Ashworth in Cobalt HQ Team Chat:'),
        ('Telegram Cobalt HQ Team Chat', '↩ Luke Ashworth:')]:
        line = askcard._trigger_line(trig, header, opened=False)
        assert line.startswith(expected)
        assert 'who has moved the needle most for outbound' in line
        assert line.count('Cobalt HQ Team Chat') == (0 if header.startswith('Telegram') else 1)
    card = _card(manager, req, 'mcp__host__start_agent', {'brief': 'Report on outbound movers.', 'repo': 'outbound'})
    rest, _ = askcard.deliverable(card, req.id, 'telegram')
    assert '↩ Luke Ashworth in Cobalt HQ Team Chat: who has moved the needle most for outbound' in telegram.visible(rest)
    assert '…' not in telegram.visible(rest)


def test_imessage_shows_a_long_email_draft_whole(manager):
    """iMessage has no More: an 1,800-character draft goes whole, in one text, before a yes."""
    req = _chat_req(manager)
    body = ('Hi Dana,\n\n' + ''.join(f'Sentence {i} of the draft goes here. ' for i in range(50))
            + '\n\nBest,\nRobin')
    assert len(body) >= 1800
    card = _card(manager, req, 'mcp__example-mail__send_email',
                 {'to': ['dana@example.org'], 'subject': 'Re: deck', 'body': body})
    im, markup = askcard.deliverable(card, req.id, 'imessage')
    assert markup is None and im.startswith('📧 ') and im.split('\n')[1] == 'Re: deck'
    assert 'Sentence 49 of the draft goes here.' in im and 'Best,\nRobin' in im
    assert im.count('Sentence 30 of the draft') == 1
    assert '↩ Dana Whitfield in Example Team Chat: can you move' in im
    rest, markup = askcard.deliverable(card, req.id, 'telegram')
    assert 'Hi Dana,' in telegram.visible(rest) and 'Sentence 49' not in telegram.visible(rest)   # cut at rest (A)
    assert 'More' in _labels(markup)
    assert 'Sentence 49 of the draft goes here.' in telegram.visible(askcard.full_text(card))
