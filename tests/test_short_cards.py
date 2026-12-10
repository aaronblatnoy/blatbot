"""Short cards, no "#N" (Aaron, 2026-12-10: "we don't need #N with this cadence", "it's still
wayyy too long"). At rest a Telegram ask card is its first line and a one-sentence Why, never more
than askcard.REST_LIMIT characters; the fields, the email, the exact content and an agent's brief
appear only after a tap on Details / Brief. Fictional people and ids only."""
import asyncio
import json
import re

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, ownertext
from tests.test_askcard import OWNER_TG, cards, tap_of  # noqa: F401
from tests.test_prepare import make_request, manager  # noqa: F401

LONG_WHY = ('Mark Morrison asked in the Example Team Chat on Dec 9 (11:50pm) to confirm the fix worked for '
            'Pete. I read the whole thread through today. Aaron said "yup, adding this" and posted screenshots, '
            'so what is left is the code work plus a report back in the group.')
BRIEF = ('Verify the activities-tab fix worked for Pete. Background: ' + ('Long detail about the repo. ' * 90)
         + '\n\nDefinition of done:\n1. Check the tab.\n2. Check the home page.\n3. Report.\n4. Close.')


def _agent_card(manager):
    req, _ = make_request(manager)
    return req, asyncio.run(askcard.held_card(manager, req, {
        'tool': 'mcp__host__start_agent', 'args': {'brief': BRIEF, 'repo': 'corgi-crm'}, 'why': LONG_WHY}))


def _labels(markup):
    return [b['text'] for row in markup or [] for b in row]


def test_no_reply_handle_anywhere():
    assert ownertext.reply_handle(472) == ''
    assert ownertext.reply_handle(472, edit=True) == ''
    assert ownertext.reply_handle(472, answer=True) == ''


def test_agent_card_at_rest_is_header_and_why_only(manager):
    req, card = _agent_card(manager)
    rest, markup = askcard.deliverable(card, req.id, 'telegram')
    shown, _ = telegram.render(telegram.fit(rest))
    assert len(shown) <= askcard.REST_LIMIT
    lines = shown.split('\n')
    assert lines[0] == 'agent → corgi-crm'
    # The line under the header is the actual task (Aaron: "what is the actual task here?").
    assert lines[1] == 'Verify the activities-tab fix worked for Pete.'
    assert lines[2].startswith('Why: Mark Morrison asked') and len(lines) == 3
    assert 'Background' not in shown and 'Definition of done' not in shown
    assert not re.search(r'#\d', shown)
    assert _labels(markup) == ['Approve', 'Reject', 'Brief']
    full = askcard.full_text(card)
    assert 'Definition of done' in full and full.startswith('agent → corgi-crm')


def test_every_kind_of_card_stays_under_the_cap(manager):
    """Long heads, long whys, a lead_why, an extra_why: the card at rest never passes the cap."""
    req, _ = make_request(manager)
    calls = [
        {'tool': 'mcp__host__start_agent', 'args': {'brief': BRIEF, 'repo': 'x' * 300}, 'why': LONG_WHY * 3},
        {'tool': 'mcp__example-mail__send_email',
         'args': {'to': ['dana@example.org'], 'subject': 'Re: deck ' * 30, 'body': 'Hi Dana,\n\n' + 'Here. ' * 400},
         'why': LONG_WHY},
        {'tool': 'mcp__example__do_a_thing', 'args': {'x': 1}, 'why': ''},
    ]
    for c in calls:
        card = asyncio.run(askcard.held_card(manager, req, c, extra_why=LONG_WHY, lead_why=LONG_WHY))
        rest, _ = askcard.deliverable(card, req.id, 'telegram')
        assert len(telegram.visible(rest)) <= askcard.REST_LIMIT, rest


def test_plain_asks_fold_their_words(manager):
    text = ownertext.ask('Dana Whitfield', 'please ' * 200, group='Book Club',
                         would='Blatbot would read the club Drive and send email')
    rest, markup = askcard.deliverable(text, 12, 'telegram')
    assert rest == 'Dana Whitfield, Book Club\n\nBlatbot would read the club Drive and send email.'
    assert _labels(markup) == ['Approve', 'Reject', 'Details']
    # A question for him keeps the question at rest, has no Approve / Reject, and is still capped.
    q = ownertext.ask('Dana Whitfield', 'words', note='Which day works? ' * 40)
    rest, markup = askcard.deliverable(q, 13, 'telegram', answer=True)
    assert len(rest) <= askcard.REST_LIMIT and rest.startswith('Dana Whitfield\n\nWhich day works?')
    assert _labels(markup) == ['Details']


def test_imessage_gets_the_whole_card_without_a_number(manager):
    req, card = _agent_card(manager)
    text, markup = askcard.deliverable(card, req.id, 'imessage')
    assert markup is None and 'Definition of done' in text and ownertext.DETAIL not in text
    assert not re.search(r'#\d+ (yes|and)', text)


def test_which_lines_name_asks_not_numbers(manager):
    req, _ = make_request(manager)
    lines = manager._which_lines([manager.store.get_request(req.id)])
    assert lines and '#' not in lines


def test_brief_tap_opens_and_hide_folds(cards, monkeypatch):
    m = cards
    req, card = _agent_card(m)
    m.store.set_state(req.id, 'pending', status={**(req.status or {}), 'confirm': {
        'tool': 'mcp__host__start_agent', 'args': {'brief': BRIEF, 'repo': 'corgi-crm'}, 'why': LONG_WHY}})
    rest, markup = askcard.deliverable(card, req.id, 'telegram')
    meta = {'ask_request_id': req.id, 'telegram_buttons': markup, 'card_for': f'#{req.id}',
            'card_hash': askcard.card_hash(m.store.get_request(req.id)), 'card_more': askcard.full_text(card)}
    row = m.store.add_outbox(f'tg:{OWNER_TG}', f'tg:{OWNER_TG}', 'telegram', rest, meta, 'approval')
    m.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:{OWNER_TG}:55')
    edits = []

    async def edit_message(chat_id, message_id, text, buttons=None):
        edits.append((text, buttons))
    monkeypatch.setattr(telegram, 'edit_message', edit_message)
    out = asyncio.run(askcard.tap(m, tap_of(req.id, 'more')))
    assert out['result'] == 'opened'
    assert 'Definition of done' in edits[-1][0] and _labels(edits[-1][1]) == ['Approve', 'Reject', 'Hide']
    out = asyncio.run(askcard.tap(m, tap_of(req.id, 'less')))
    assert out['result'] == 'folded'
    assert edits[-1][0] == rest and _labels(edits[-1][1]) == ['Approve', 'Reject', 'Brief']
    assert m.store.get_request(req.id).state == 'pending'      # opening a card decides nothing
    json.dumps(meta)


def test_a_send_card_shows_the_exact_message_under_the_header(manager):
    """A message card's second line is its exact words, cut to fit at rest and whole behind the tap."""
    req, _ = make_request(manager)
    words = 'im ready, heads up tho: the call list for this week is empty. ' + ('More detail here. ' * 40)
    card = asyncio.run(askcard.held_card(manager, req, {
        'tool': 'mcp__host__telegram_send', 'args': {'chat': '-100', 'text': words}, 'why': LONG_WHY}))
    rest, _ = askcard.deliverable(card, req.id, 'telegram')
    lines = telegram.visible(rest).split('\n')
    assert len(telegram.visible(rest)) <= askcard.REST_LIMIT
    assert lines[1].startswith('im ready, heads up tho: the call list for this week is empty.') and lines[1].endswith('…')
    assert lines[2].startswith('Why: ')
    assert words.strip() in askcard.full_text(card)
