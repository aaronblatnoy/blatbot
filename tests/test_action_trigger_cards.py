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
    assert lines[0].startswith('<b>Telegram Example Team Chat — sure, moving it to Thurs 3:30')
    assert '↩ Dana Whitfield: can you move the &lt;b&gt;3:30&lt;/b&gt;' in html
    assert '…' not in telegram.visible(rest)
    assert '<i>' in html and '<blockquote' not in html
    shown = telegram.visible(rest)
    for gone in ('Why', 'from your Telegram', 'reply to their message', '→'):
        assert gone not in shown
    assert not re.search(r'#\d', shown)
    # The headline carries the whole message: opened, the card shows nothing more, so it has no More
    # (the owner's decision, 2026-12-14: More only when expanding adds something).
    assert _labels(markup) == ['Send', 'Edit', 'Skip']


def test_long_message_and_trigger_fold_and_more_shows_each_once(manager):
    item = {**CHAT_ITEM, 'messages': [
        {'sender': 'Lee Park', 'text': 'photo', 'when': '2026-12-10T20:05:00+00:00'},
        {'sender': 'Dana Whitfield', 'text': 'did this work for Bram? ' + 'Really need it visible. ' * 30,
         'when': '2026-12-10T20:06:28+00:00'}]}
    req = _chat_req(manager, item)
    words = 'on it, the list is empty this week. ' + ('More detail here. ' * 40)
    card = _card(manager, req, 'mcp__host__telegram_send', {'chat': '-1001', 'text': words})
    rest, markup = askcard.deliverable(card, req.id, 'telegram')
    assert _labels(markup) == ['Send', 'Edit', 'Skip', 'More']
    shown = telegram.visible(rest)
    # The message is whole at rest (never cut, never summarized); their long words, with no summary
    # (no model in tests), are not at rest: the trigger line is who and when, the words behind More.
    assert words.strip() in shown and shown.count('on it, the list is empty this week.') == 1
    assert '↩ Dana Whitfield · ' in shown and 'did this work for Bram?' not in shown
    assert '…' not in shown and 'Lee Park' not in shown
    full = askcard.full_text(card)
    opened = telegram.visible(full)
    # Opened: the whole message and the whole trigger, each exactly once, the same headline once.
    assert opened.count(words.strip()) == 1
    assert opened.startswith('Telegram Example Team Chat\n') and opened.count('Example Team Chat') == 1
    assert opened.count('did this work for Bram?') == 1
    assert 'photo' not in opened          # only the message that asked
    assert 'Why' not in opened
    assert len(opened) <= 4096


def test_agent_card_is_task_then_trigger_and_more_opens_the_brief(manager):
    req = _chat_req(manager)
    card = _card(manager, req, 'mcp__host__start_agent', {'brief': BRIEF, 'repo': 'cobalt-crm'})
    rest, markup = askcard.deliverable(card, req.id, 'telegram')
    html = telegram.to_html(rest)
    assert html.startswith('<b>Build cobalt-crm — Verify the activities-tab fix worked for Bram.')
    assert '↩ Dana Whitfield in Example Team Chat: can you move' in telegram.visible(rest)
    assert '<blockquote' not in html
    # No summary was written of the brief: the card shows all of it, never only its header (2026-12-23).
    assert 'Definition of done' in html and len(telegram.visible(rest).splitlines()[0]) <= 90
    assert telegram.visible(rest).count('Verify the activities-tab fix') == 1 and '…' not in telegram.visible(rest)
    assert _labels(markup) == ['Start', 'Edit', 'Skip']          # all of it is shown: nothing for More to open
    full_html = telegram.to_html(askcard.full_text(card))
    # Opened: the same headline, then the brief from where the headline's sentence ends, as plain lines (no card
    # carries a quoted block, gate/cardspec.py).
    assert full_html.startswith('<b>Build cobalt-crm — Verify the activities-tab fix worked for Bram.</b>')
    assert '\n\nBackground: Long detail' in full_html and 'Definition of done' in full_html
    assert '<blockquote' not in full_html
    # The one-line task is not repeated over the brief that starts with it.
    assert telegram.visible(askcard.full_text(card)).count('Verify the activities-tab fix') == 1


def test_email_trigger_shows_its_source_line_and_subject(manager):
    req, _ = make_request(manager)
    status = dict(req.status)
    status['prepare'] = {**status['prepare'], 'email': {
        'key': status['prepare']['item']['key'], 'from': 'Reed Lane <reed@example.org>',
        'when': '2026-12-08T17:24:00+00:00', 'subject': 'Thursday deck', 'body': 'Can you send the deck tonight?'}}
    manager.store.set_state(req.id, 'pending', status=status)
    req = manager.store.get_request(req.id)
    card = _card(manager, req, 'mcp__example-mail__send_email',
                 {'to': ['reed@example.org'], 'subject': 'Re: Thursday deck', 'body': 'Hi Reed,\n\nHere it is.'})
    rest, _ = askcard.deliverable(card, req.id, 'telegram')
    shown = telegram.visible(rest)
    assert shown.startswith('Reply to Reed Lane\n\nRe: Thursday deck\n\nHi Reed,\n\nHere it is.')
    assert '↩ Reed Lane: Can you send the deck tonight?' in shown
    assert '…' not in shown
    assert '↩ Reed Lane: Can you send the deck tonight?' in telegram.visible(askcard.full_text(card))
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
        if tool.endswith('__send_email'):
            # An email's own words are never cut, at rest either (2026-12-12): at rest and opened the
            # card is one Telegram message, and what does not fit follows whole right under it.
            rest, _, more, follow = askcard.render_card(card, req.id, 'telegram')
            assert len(telegram.visible(rest)) <= askcard.CARD_ROOM and len(telegram.visible(more)) <= askcard.CARD_ROOM
            shown = telegram.visible(rest).split('\n\n', 2)[2].partition('\n\n↩')[0]   # under the subject
            assert ' '.join((shown + ' ' + ' '.join(follow)).split()) == ' '.join(args['body'].split())
            continue
        rest, _, more, follow = askcard.render_card(card, req.id, 'telegram')
        assert len(telegram.visible(rest)) <= askcard.CARD_ROOM and len(telegram.visible(more)) <= askcard.CARD_ROOM
        assert all('…' not in telegram.visible(x) for x in [rest, more] + follow)


def test_imessage_gets_the_opened_card_once_in_the_same_order(manager):
    req = _chat_req(manager)
    card = _card(manager, req, 'mcp__host__start_agent', {'brief': BRIEF, 'repo': 'cobalt-crm'})
    text, markup = askcard.deliverable(card, req.id, 'imessage')
    assert markup is None and 'Definition of done' in text
    assert text.startswith('Build cobalt-crm — Verify the activities-tab fix')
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
    assert telegram.visible(rest) == 'Dana Whitfield, Book Club\n\nBlatbot would read the club Drive and send email.'
    assert _labels(markup) == ['Run', 'Edit', 'Skip', 'More']
    q = ownertext.ask('Dana Whitfield', 'words', note='Which day works? ' * 40)
    rest, markup = askcard.deliverable(q, 13, 'telegram', answer=True)
    assert rest == 'Dana Whitfield\n\n' + ('Which day works? ' * 40).strip()     # the question whole
    assert _labels(markup) == ['More']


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
    rest, markup = askcard.deliverable(card, req.id, 'telegram')
    markup = askcard.buttons(req.id, more='More', verb='Start', edit=True)
    meta = {'ask_request_id': req.id, 'telegram_buttons': markup, 'card_for': f'#{req.id}',
            'card_hash': askcard.card_hash(req), 'card_more': askcard.full_text(card)}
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
    assert edit['parse_mode'] == 'HTML' and 'Definition of done' in edit['text'] and '<blockquote' not in edit['text']
    assert [b['text'] for row in edit['reply_markup']['inline_keyboard'] for b in row] == ['Start', 'Edit', 'Skip', 'Hide']
    out = asyncio.run(askcard.tap(m, tap_of(req.id, 'less')))
    assert out['result'] == 'folded'
    edit = [p for meth, p in calls if meth == 'editMessageText'][-1]
    assert edit['text'] == telegram.to_html(rest)
    assert [b['text'] for row in edit['reply_markup']['inline_keyboard'] for b in row] == ['Start', 'Edit', 'Skip', 'More']
    assert m.store.get_request(req.id).state == 'pending'      # opening a card decides nothing
    json.dumps(meta)


_real_edit = telegram.edit_message


def test_send_message_sends_a_card_as_html(monkeypatch):
    calls = []

    async def _call(method, payload, timeout=20.0):
        calls.append(payload)
        return {'message_id': 7}
    monkeypatch.setattr(telegram, '_call', _call)
    card = telegram.BOLD[0] + '💬 A & B' + telegram.BOLD[1] + '\n' + telegram.BLOCK[0] + '<x>' + telegram.BLOCK[1]
    asyncio.run(telegram.send_message('1', card, buttons=[[{'text': 'Approve', 'callback_data': 'ask:1:yes'}]]))
    assert calls[0]['parse_mode'] == 'HTML'
    # The bold renders; an old quoted block's marks render as nothing (no quoted block is ever sent, 2026-12-18).
    assert calls[0]['text'] == '<b>💬 A &amp; B</b>\n&lt;x&gt;'
    assert 'entities' not in calls[0]


def test_card_never_shows_a_raw_chat_id(manager):
    req = _chat_req(manager)
    brief = 'Fix the tab, then report the result in the Example Team Chat (Telegram chat id -1001234567890). Done.'
    card = _card(manager, req, 'mcp__host__start_agent', {'brief': brief, 'repo': 'cobalt-crm'})
    for part in (askcard.deliverable(card, req.id, 'telegram')[0], askcard.full_text(card)):
        shown = telegram.visible(part)
        assert '1001234567890' not in shown and 'chat id' not in shown
        assert 'report the result in the Example Team Chat.' in shown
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
    assert rest.startswith('Telegram Example Team Chat — checking now')
    assert '…' not in rest
    trig = rest.split('\n\n')[-1]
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


def test_headline_preserves_and_bounds_trigger_without_repeating_action():
    head = 'Build outbound report'
    trigger = ownertext.TRIGGER + askcard._i('↩ Luke Ashworth in Cobalt HQ Team Chat: ' + 'outbound ' * 90 + ' · Thu 12/10 3:06 PM')
    card = askcard._b('outbound') + '\n\n' + head + '\n\n' + trigger
    rest = askcard.with_headline(head, card)
    shown = telegram.visible(rest)
    assert shown.startswith(head)
    assert shown.count(head) == 1
    assert '↩ Luke Ashworth in Cobalt HQ Team Chat: outbound' in shown
    assert shown.endswith(' · Thu 12/10 3:06 PM')
    assert ('outbound ' * 90).strip() in shown and '…' not in shown       # the trigger whole
    assert askcard.with_headline(head, rest) == rest


def test_imessage_shows_a_long_email_draft_whole(manager):
    """iMessage has no More: an 1,800-character draft goes whole, in one text, before a yes."""
    req = _chat_req(manager)
    body = ('Hi Dana,\n\n' + ''.join(f'Sentence {i} of the draft goes here. ' for i in range(50))
            + '\n\nBest,\nRobin')
    assert len(body) >= 1800
    card = _card(manager, req, 'mcp__example-mail__send_email',
                 {'to': ['dana@example.org'], 'subject': 'Re: deck', 'body': body})
    im, markup = askcard.deliverable(card, req.id, 'imessage')
    assert markup is None and im.startswith('Email dana@example.org\n\nRe: deck')
    assert 'Sentence 49 of the draft goes here.' in im and 'Best,\nRobin' in im
    assert im.count('Sentence 30 of the draft') == 1
    assert '↩ Dana Whitfield in Example Team Chat: can you move' in im
    rest, markup = askcard.deliverable(card, req.id, 'telegram')
    assert body in telegram.visible(rest)                                         # whole at rest too (2026-12-12)
    assert 'More' not in _labels(markup)          # nothing is hidden, so nothing to open (2026-12-12)
    assert 'Sentence 49 of the draft goes here.' in telegram.visible(askcard.full_text(card))


def test_over_the_limit_the_permission_line_stays():
    """A long card at rest keeps every part whole: the action's words, what he would allow and the
    trigger; nothing is dropped or cut."""
    head = 'Answer Dana Whitfield — Book chat'
    would = 'I would ' + 'read and write your calendar, ' * 6 + 'and send email.'
    card = (askcard._b('Dana Whitfield') + '\n\n' + 'x ' * 150 + '\n\n' + would + '\n\n'
            + ownertext.TRIGGER + askcard._i('↩ Dana Whitfield: ' + 'please ' * 60 + '· 3:06 PM'))
    shown = telegram.visible(askcard.with_headline(head, card))
    assert ('x ' * 150).strip() in shown and ('please ' * 60).strip() in shown and '…' not in shown
    assert shown.startswith(head) and would in shown
    assert '↩ Dana Whitfield: please' in shown and shown.endswith(' · 3:06 PM')
