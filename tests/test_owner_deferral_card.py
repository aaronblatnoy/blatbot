"""The owner's card for a deferral is the shared approval card: no wrapper, the bot's own words to him,
the asker's message as its one trigger line, and the replied-to message behind More."""
import asyncio

import pytest

from inkbox_claude.gate import askcard, ownerdeferral, ownerroute, replystyle
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from inkbox_claude.instance import OWNER_FIRST
from inkbox_claude import telegram
from test_group_plain_talk import _manager, OWNER_TG

GROUP = 'Weekend Hikers'
ASKER = 'Sam Rivera'
WRAPPED = (f'[telegram group: {GROUP} | from: {ASKER} | your reply goes to the whole group; '
           'answer only what was asked of you]\n'
           '--- THE MESSAGE THIS REPLIES TO: Blatbot (@example_helper_bot, a bot), Sat 02:45 ---\n'
           'Diagnose the trail map root cause didn’t go through, hit an error.\n'
           '--- END OF THE REPLIED-TO MESSAGE; the request below is about it ---\n'
           'That was for')


@pytest.fixture(autouse=True)
def _owner_on_telegram(monkeypatch):
    # His asks go to his Telegram chat (as live); no model writes a summary in a test.
    real = ownerroute.pick
    monkeypatch.setattr(ownerroute, 'pick', lambda manager, **kw: 'telegram' if kw.get('ask') else real(manager, **kw))

    async def no_summary(*a, **k):
        return ''
    monkeypatch.setattr(replystyle, 'summarize', no_summary)


def _group(m, chat='-100'):
    s = m.get('tg:' + chat)
    s.mode = 'telegram'
    s.reply_meta = {'sender': 'telegram:4242', 'to': chat, 'telegram_chat_id': chat, 'telegram_user_id': '4242',
                    'conversation_kind': 'group', 'group_title': GROUP, 'contact': {'name': ASKER}}
    m.store.set_thread(s.chat_id, 'idle', s.mode, s.reply_meta)
    s.inbound_id = m.store.add_message(s.chat_id, 'inbound', WRAPPED, s.mode)
    return s


def _open(tmp_path, *, permissions=False, out=None):
    m, sent = _manager(tmp_path, '')
    s = _group(m)
    if out is None and not permissions:
        out = RouterOutput(needs_owner=True, request=RouterRequest(
            summary='That was for', scopes=['web'], prompt='answer'))
    asyncio.run(ownerdeferral.open_ask(s, WRAPPED, out, permissions=permissions))
    req, = m.store.pending()
    card = next(x for x in sent if x[3].get('ask_request_id') == req.id)
    return m, s, req, card, sent


def _visible(text):
    return telegram.visible(text)


def test_card_never_shows_the_wrapper_or_reply_markers(tmp_path):
    m, s, req, (_, text, _, meta), _ = _open(tmp_path)
    from inkbox_claude.gate import cardcontract
    shown = _visible(text) + '\n' + _visible(cardcontract.render(cardcontract.card_of(meta), opened=True).text)
    for leak in ('telegram group:', 'your reply goes to', 'THE MESSAGE THIS REPLIES TO', 'END OF THE REPLIED-TO',
                 '@example_helper_bot', 'a bot)'):
        assert leak not in shown, leak


def test_card_says_what_would_be_done_to_him_never_third_person(tmp_path):
    m, s, req, (_, text, _, meta), _ = _open(tmp_path)
    shown = _visible(text)
    assert 'I would:' in shown                    # layout B: "I would:", then what it would do
    assert 'If allowed' not in shown
    assert OWNER_FIRST not in shown
    assert 'permission' not in shown.lower()


def test_trigger_is_the_asker_in_the_group_not_you(tmp_path):
    m, s, req, (_, text, _, meta), _ = _open(tmp_path)
    shown = _visible(text)
    trig = [ln for ln in shown.splitlines() if ln.startswith('↩')]
    assert len(trig) == 1
    assert trig[0].startswith(f'↩ {ASKER}') and 'That was for' in trig[0]
    assert 'You' not in trig[0]


def test_trigger_stays_the_asker_after_the_owner_speaks_in_the_group(tmp_path):
    # The owner writing in the same group later makes that chat read as his in the session table;
    # the deferral is still the other person's ask on the card and on the console.
    m, s, req, _, _ = _open(tmp_path)
    s.reply_meta = {**s.reply_meta, 'sender': 'telegram:' + OWNER_TG, 'telegram_user_id': OWNER_TG}
    view = asyncio.run(askcard.card_view(m, m.store.get_request(req.id)))
    assert view['trigger']['who'] == ASKER
    assert ASKER in view['trigger_line'] and 'You' not in view['trigger_line']
    assert all(row['who'] != 'You' for row in view['conversation'])
    assert view['conversation'][-1]['who'] == ASKER


def test_the_replied_to_message_is_never_quoted_on_the_card(tmp_path):
    """The trigger of a card is the asking words only (the card contract): the message they replied to is not
    quoted at rest. Behind More it is one line of the conversation, once, never a quote block; the console's
    view holds the same conversation."""
    m, s, req, (_, text, _, meta), _ = _open(tmp_path)
    from inkbox_claude.gate import cardcontract
    opened = _visible(cardcontract.render(cardcontract.card_of(meta), opened=True).text)
    assert 'Diagnose the trail map' not in _visible(text)
    assert opened.count('Diagnose the trail map root cause') <= 1 and '<blockquote' not in cardcontract.render(
        cardcontract.card_of(meta), opened=True).text
    assert not any(ln.startswith('↩') and 'Diagnose' in ln for ln in opened.split('\n'))
    view = asyncio.run(askcard.card_view(m, m.store.get_request(req.id)))
    row = next(r for r in view['conversation'] if 'Diagnose' in r['words'])
    assert row['who'] == 'Blatbot' and row['when'] == 'Sat 02:45'


def test_thin_fragment_headline_names_the_asker_and_place(tmp_path):
    m, s, req, (_, text, _, meta), _ = _open(tmp_path)
    head = _visible(text).splitlines()[0]
    assert head == f'Answer {ASKER} in {GROUP}'


def test_buttons_keep_answer_and_skip_with_more(tmp_path):
    m, s, req, (_, text, _, meta), _ = _open(tmp_path)
    labels = [b['text'] for row in meta['telegram_buttons'] for b in row]
    assert labels[:2] == ['Answer', 'Skip']
    assert 'Edit' not in labels and 'Run' not in labels
    assert labels[2:] == ['More']                 # the conversation it leans on is behind More
    view = asyncio.run(askcard.card_view(m, m.store.get_request(req.id)))
    assert [b['label'] for b in view['buttons']][:2] == ['Answer', 'Skip']


def test_permissions_card_shares_in_the_bots_voice(tmp_path):
    m, s, req, (_, text, _, meta), _ = _open(tmp_path, permissions=True)
    shown = _visible(text)
    assert 'I would:' in shown and 'your OK' in shown
    assert OWNER_FIRST not in shown
    assert [b['text'] for row in meta['telegram_buttons'] for b in row][:2] == ['Share', 'Skip']


def test_behavior_around_the_card_is_unchanged(tmp_path):
    m, s, req, card, sent = _open(tmp_path)
    assert req.state == 'pending' and req.status['owner_deferral']
    assert sent.index(card) < len(sent) - 1
    assert sent[-1][0] == s.chat_id and OWNER_FIRST in sent[-1][1]
    assert asyncio.run(m.decide_request(req.id, 'no'))['ok']
    assert m.store.get_request(req.id).state == 'rejected'


def test_reply_head_keeps_a_bracketed_comma_with_the_name_and_drops_the_handle():
    from inkbox_claude.gate import ownertext
    assert ownertext.reply_head('Helper (@helper_bot, a bot), Sat 02:45') == ('Helper', 'Sat 02:45', True)
    assert ownertext.reply_head('Dana Lee, Sat 02:45') == ('Dana Lee', 'Sat 02:45', False)
    assert ownertext.reply_head('Dana Lee') == ('Dana Lee', '', False)


def test_thin_names():
    assert askcard.thin_name('That was for')
    assert askcard.thin_name('Thanks')
    assert not askcard.thin_name('Share the hiking budget sheet')
