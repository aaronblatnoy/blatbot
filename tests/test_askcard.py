"""Ask cards (gate/askcard.py): the card text per kind of held write, the Why the preparing run
gives, one channel per ask, and the Telegram buttons: owner-only, once-only, never on a stale or
expired card. Fictional people and ids only."""
import asyncio
import json
import re
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, ownertext, permhook, prepare, settings
from inkbox_claude.gate.manager import GateSessionManager
from tests.test_prepare import ARGS, WRITE, check, make_request, manager, park  # noqa: F401
from tests.test_prepare import pressed_send  # noqa: E402

OWNER_TG = '700100'
STRANGER_TG = '700999'


@pytest.fixture
def cards(manager, monkeypatch):
    """The prepare fixture, plus an owner on both channels and a recorded Telegram API."""
    m = manager
    m.approver_conv = 'conv-owner'
    m.approver_telegram_id = OWNER_TG
    calls = {'edits': [], 'answers': []}

    async def edit_message(chat_id, message_id, text):
        calls['edits'].append((str(chat_id), str(message_id), text))

    async def answer_tap(cid, text=''):
        calls['answers'].append(text)

    monkeypatch.setattr(telegram, 'edit_message', edit_message)
    monkeypatch.setattr(telegram, 'answer_tap', answer_tap)
    m.calls = calls
    return m


def deliver_card(m, rid, text, msg_id='55'):
    """What the gateway does with a card: an outbox row with its buttons and the Telegram id."""
    req = m.store.get_request(rid)
    body, markup = askcard.deliverable(text, rid, 'telegram', req=req)
    meta = {'ask_request_id': rid, 'telegram_buttons': markup, 'card_for': f'#{rid}',
            'card_hash': askcard.card_hash(req)}
    row = m.store.add_outbox(f'tg:{OWNER_TG}', f'tg:{OWNER_TG}', 'telegram', body, meta, 'approval')
    m.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:{OWNER_TG}:{msg_id}')
    return body


def tap_of(rid, choice, *, who=OWNER_TG, chat=OWNER_TG, chat_type='private', msg_id='55', text=''):
    return {'id': f'cb-{rid}-{choice}-{who}', 'from_id': who, 'is_bot': False, 'chat_id': chat,
            'chat_type': chat_type, 'message_id': msg_id, 'text': text, 'data': f'ask:{rid}:{choice}'}


# ---------------------------------------------------------------------------------------------
# card text
# ---------------------------------------------------------------------------------------------

def test_email_card_lays_out_who_fields_why_and_exact_body(manager):
    req, _ = make_request(manager)
    req = asyncio.run(park(manager, req))
    text = manager.send_to_approver.call_args.args[0]
    # Opened: who it goes to, the subject and who else, the exact email, then the email that triggered it.
    lines = askcard.plain_card(ownertext.unfold(text)).split('\n')
    assert lines[:9] == ['Reply to Dana Whitfield', '', 'Re: Review the outline', 'to Dana Whitfield, cc team@example.org', '',
                         'The outline looks good.', '', 'Best,', 'Robin']
    assert lines[9] == ''
    assert lines[10].startswith('↩ Dana Whitfield: Could you review it today?')
    assert 'Could you review it today?' in '\n'.join(lines[10:])
    assert 'same thread' not in text and 'Why' not in text
    assert not re.search(r'(?m)^#\d+ yes', text)
    for raw in ('thread-one', 'message-one', 'owner@example.org', WRITE, 'mcp__'):
        assert raw not in text


def card_for(m, tool, args, *, source='mail', item=None, held_why=''):
    req, _ = make_request(m, source=source)
    if item is not None:
        status = dict(req.status)
        status['prepare'] = {**status['prepare'], 'item': item}
        m.store.set_state(req.id, 'approved', status=status)
        req = m.store.get_request(req.id)
    confirm = {'tool': tool, 'args': args, 'kind': 'send', 'prepared': True, **({'why': held_why} if held_why else {})}
    return asyncio.run(askcard.held_card(m, req, confirm))


def test_calendar_card_names_attendees_time_and_meeting(manager):
    text = card_for(manager, 'mcp__example-google__manage_event', {
        'action': 'create', 'summary': 'Round 2 interview', 'start_time': '2026-12-10T10:30:00-05:00',
        'end_time': '2026-12-10T11:00:00-05:00', 'attendees': ['casey@example.org', 'jordan@example.org'],
        'add_google_meet': True, 'description': 'Second round with the team.',
        'calendar_id': 'cal-123', 'user_google_email': 'owner@example.org'})
    lines = askcard.plain_card(ownertext.unfold(text)).split('\n')
    # Opened, the card starts with its headline, which names the invitees (2026-12-14: "Headline first").
    assert lines[0] == 'Invite casey@example.org, jordan@example.org to Round 2 interview on Thu 12/10 10:30 AM'
    assert lines[2:7] == ['Round 2 interview', 'Thu 12/10 10:30 AM → 11:00 AM ET', 'Meet: yes', '',
                          'Second round with the team.']
    assert 'cal-123' not in text and 'owner@example.org' not in text


def test_calendar_answer_card_says_the_answer():
    req = SimpleNamespace(status={'feed_source': 'calendar', 'prepare': {'item': {
        'key': 'example-google:evt', 'title': 'Planning', 'sender_name': 'Riley Moss'}}})
    d = askcard.describe(req, 'mcp__example-google__manage_event',
                         {'action': 'respond', 'event_id': 'evt-9', 'response': 'accepted'})
    assert d['kind'] == 'calendar' and d['who'] == 'Riley Moss' and 'answer: accept' in d['fields']


def test_telegram_reply_card_names_the_chat_never_its_id(manager):
    item = {'key': '-100555:42', 'title': 'Dana Whitfield: can you send the deck tonight?',
            'when': '2026-12-09T02:10:00+00:00', 'detail': 'Deck Club\n[21:09] Dana Whitfield: can you send the deck tonight?'}
    text = card_for(manager, 'mcp__host__telegram_send', {'chat': '-100555', 'text': 'Sending it now.'},
                    source='cobalt_chat', item=item)
    from inkbox_claude import telegram
    rest, _ = askcard.deliverable(text, 1, 'telegram')
    assert telegram.visible(rest).startswith('Telegram Deck Club — Sending it now.')
    assert '…' not in telegram.visible(rest)                 # every part whole, nothing cut
    assert '↩ Dana Whitfield: can you send the deck tonight?' in telegram.visible(rest)
    assert 'from your Telegram' not in text and 'Why' not in text
    assert '-100555' not in text


def test_merge_and_agent_cards():
    merge = askcard.describe(None, 'mcp__host__merge_pr', {
        'repo': 'example-org/site', 'pr': 'https://github.com/example-org/site/pull/13',
        'summary': 'adding a member list', 'deploy': True})
    assert (merge['kind'], merge['who']) == ('merge', 'example-org/site, PR #13')
    assert 'then deploy' in merge['fields'] and merge['content'].endswith('/pull/13')
    agent = askcard.describe(None, 'mcp__host__start_agent', {
        'brief': 'Fix the broken sign-in redirect. Then run the tests.', 'repo': 'example-org/app'})
    assert (agent['kind'], agent['who']) == ('agent', 'example-org/app')
    assert agent['fields'] == ['Fix the broken sign-in redirect.'] and 'Then run the tests.' in agent['content']
    assert agent['fold']
    bare = askcard.describe(None, 'mcp__host__start_agent', {'brief': 'Fix the redirect. Then test.'})
    assert (bare['who'], bare['fields']) == ('Fix the redirect.', [])


def test_cards_stay_short(manager):
    """Cards are concise (2026-12-10): the Why is about one sentence and an
    agent's brief sits in an expandable quote under a one-line task."""
    from inkbox_claude import telegram
    long_why = ('Luke Ashworth asked in the Cobalt HQ Team Chat on Dec 9 (11:50pm) to confirm the fix worked for '
                'Bram. I read the whole thread through today. Robin said "yup, adding this" and posted screenshots, '
                'so what is left is the code work plus a report back in the group.')
    assert len(askcard.why_for(None, {'why': long_why})) <= askcard.WHY_LIMIT
    brief = 'Verify the activities-tab fix worked for Bram. ' + ('Background detail. ' * 120)
    req, _ = make_request(manager)
    card = asyncio.run(askcard.held_card(manager, req, {
        'tool': 'mcp__host__start_agent', 'args': {'brief': brief, 'repo': 'cobalt-crm'}, 'why': long_why}))
    rest, markup = askcard.deliverable(card, req.id, 'telegram')
    head = telegram.visible(rest)
    assert head.startswith('Build cobalt-crm — Verify the activities-tab fix worked for Bram.')
    assert '↩ Dana Whitfield: Review the outline' in head
    # A long brief with no usable summary (no model in tests) is whole at rest: a card is never only its header.
    assert 'Background detail.' in head and '…' not in head
    assert head.count('Verify the activities-tab fix worked for Bram.') == 1
    assert [b['text'] for row in markup for b in row] == ['Start', 'Edit', 'Skip', 'More']
    full = askcard.full_text(card)
    assert 'Background detail.' in full and len(telegram.visible(telegram.fit(full))) <= telegram.MAX_LENGTH


def test_why_comes_from_the_run_when_it_states_it(manager):
    req, _ = make_request(manager)
    manager.store.set_state(req.id, 'running')
    allowed = {askcard.WHY_TOOL, WRITE}
    assert check(manager, req, askcard.WHY_TOOL, {'why': 'x'}, allowed)[0] == 'allow'
    assert manager.store.note_prepared_why(req.id, 'Dana asked for review today (her email, 12/8). Calendar is free.')
    assert check(manager, req, WRITE, ARGS, allowed)[0] == 'deny'      # held, with the why attached
    held = manager.store.get_request(req.id).status['prepare']['held']
    assert held['why'].startswith('Dana asked for review today')
    assert 'why_next' not in manager.store.get_request(req.id).status['prepare']
    asyncio.run(prepare.finish(manager, manager.store.get_request(req.id), {'ok': True}))
    text = manager.send_to_approver.call_args.args[0]
    # The card quotes the email that triggered it instead of the run's sentence; the sentence is
    # shown only on a card with no trigger (2026-12-10: no "Why:" paraphrase).
    assert 'Why' not in text and 'Could you review it today?' in text
    assert 'The outline looks good.' in text
    no_trigger = SimpleNamespace(id=5, status={'confirm': {}}, original_message='Nobody asked for this.')
    card = asyncio.run(askcard.held_card(None, no_trigger, {'tool': WRITE, 'args': ARGS, 'why': held['why']}))
    assert 'Dana asked for review today (her email, 12/8). Calendar is free.' in card and 'Why:' not in card
    assert 'The outline looks good.' in card


def test_prepare_prompt_asks_for_the_why():
    assert 'state_why' in prepare.prompt_for('mail', {'key': 'k', 'title': 't'}, 'Reply.')


def test_why_falls_back_to_the_item_and_the_runs_reads(manager):
    req, _ = make_request(manager)
    req.status['tool_calls'] = ['mcp__example-mail__get_thread', 'mcp__host__memory_search', WRITE]
    why = askcard.fallback_why(req)
    assert why.startswith('Dana Whitfield wrote “Review the outline. Could you review it today?”')
    assert 'I read Example Mail and your memory first.' in why


# ---------------------------------------------------------------------------------------------
# one channel, buttons or reply line
# ---------------------------------------------------------------------------------------------

def test_deliverable_per_channel():
    text = 'email → dana@example.org\nWhy: x.\n\n' + ownertext.DETAIL + 'Hello.'
    tg, markup = askcard.deliverable(text, 9, 'telegram')
    assert telegram.visible(tg) == 'email → dana@example.org\nWhy: x.' and 'yes / no' not in tg
    assert [b['text'] for row in markup for b in row] == ['Send', 'Edit', 'Skip', 'More']
    im, none = askcard.deliverable(text, 9, 'imessage')
    assert im == ownertext.unfold(text) and none is None
    q, markup = askcard.deliverable('Dana asked a question.\n\n' + ownertext.DETAIL + 'Their words.', 9, 'telegram', answer=True)
    assert q == 'Dana asked a question.' and [b['text'] for row in markup for b in row] == ['More']
    bare, _ = askcard.deliverable('A message waiting for your yes', 9, 'imessage')
    assert bare == 'A message waiting for your yes'                  # answered by tapback, as before
    bare_tg, markup = askcard.deliverable('A message waiting for your yes', 9, 'telegram')
    assert telegram.visible(bare_tg) == 'A message waiting for your yes' and markup
    assert [b['text'] for row in markup for b in row] == ['Run', 'Edit', 'Skip']


def approver_manager(tmp_path, monkeypatch, *, channel_setting=None, tg_chat=True):
    from inkbox_claude.gate.store import Store
    store = Store(str(tmp_path / 'chan.db'))
    settings.bind(store)
    settings.invalidate()
    if channel_setting:
        monkeypatch.setenv('ASKS_CHANNEL', channel_setting)
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', 'test-token')
    m = object.__new__(GateSessionManager)
    m.store = store
    m.approver_conv = 'conv-owner'
    m.approver_telegram_id = OWNER_TG
    m.send = AsyncMock()
    if tg_chat:
        store.set_thread(f'tg:{OWNER_TG}', 'idle', mode='telegram', meta={'telegram_chat_id': OWNER_TG})
    tid = store.create_task('Notes', [])['id']
    req = store.create_request(chat_id='owner', sender='Robin', sender_name='Robin', mode='imessage', subject='',
                               original_message='send the notes', summary='send the notes', scopes=[], prompt='p',
                               state='pending', task_id=tid)
    return m, req


def _sent(m):
    return [(c.args[0], c.args[1], c.args[2], c.args[3]) for c in m.send.call_args_list]


@pytest.mark.parametrize('setting,tg_chat,expect', [
    (None, True, 'telegram'), ('telegram', True, 'telegram'), ('imessage', True, 'imessage'),
    ('telegram', False, 'imessage')])
def test_an_ask_goes_to_one_channel(tmp_path, monkeypatch, setting, tg_chat, expect):
    m, req = approver_manager(tmp_path, monkeypatch, channel_setting=setting, tg_chat=tg_chat)
    try:
        asyncio.run(m.send_to_approver(f'text → Riley\n\nHi.\n\n#{req.id} yes / no', kind='approval', ask=req.id))
        sent = _sent(m)
        assert len(sent) == 1
        target, text, mode, meta = sent[0]
        assert mode == expect
        if expect == 'telegram':
            assert target == f'tg:{OWNER_TG}' and not re.search(r'(?m)^#\d+', text)
            assert meta['telegram_buttons'][0][0]['callback_data'] == f'ask:{req.id}:yes'
            assert meta['card_for'] == f'#{req.id}' and meta['card_hash']
        else:
            assert target == 'imessage:conv-owner' and not re.search(r'(?m)^#\d+ yes', text)
            assert 'telegram_buttons' not in meta
        # Anything that is not an ask goes where updates go (UPDATES_CHANNEL, Telegram by default
        # when the bot has a chat with him), whatever ASKS_CHANNEL says (tests/test_owner_channel.py).
        m.send.reset_mock()
        asyncio.run(m.send_to_approver('Done with the notes.'))
        assert _sent(m)[0][2] == ('telegram' if tg_chat else 'imessage')
    finally:
        settings.bind(None)
        settings.invalidate()


def test_telegram_only_instance_always_asks_on_telegram(tmp_path, monkeypatch):
    m, req = approver_manager(tmp_path, monkeypatch, channel_setting='imessage')
    m.approver_conv = ''
    try:
        assert askcard.channel(m) == 'telegram'
    finally:
        settings.bind(None)
        settings.invalidate()


# ---------------------------------------------------------------------------------------------
# taps
# ---------------------------------------------------------------------------------------------

def parked_card(m):
    req, _ = make_request(m)
    req = asyncio.run(park(m, req))
    text = m.send_to_approver.call_args.args[0]
    return req, deliver_card(m, req.id, text)


def test_owner_tap_approves_once_and_updates_the_card(cards):
    req, body = parked_card(cards)

    async def run():
        first = await askcard.tap(cards, tap_of(req.id, 'yes', text=body))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        second = await askcard.tap(cards, tap_of(req.id, 'yes', text=body))
        await asyncio.sleep(0)
        return first, second

    first, second = asyncio.run(run())
    assert first['result'] == 'approved' and second['result'] == 'already'
    cards.caller.perform.assert_awaited_once_with(WRITE, ARGS)
    assert cards.calls['answers'][0] == 'Started'
    assert 'already' in cards.calls['answers'][1]
    edits = [e for e in cards.calls['edits'] if e[1] == '55']
    assert edits and edits[0][2].startswith(body) and edits[0][2].endswith('Approved.')
    assert any('Made the change you approved.' in e[2] or 'Sent your reply' in e[2] for e in edits)
    # The outcome went on the card, so no separate text followed the decision.
    assert not any('Sent your reply' in str(c.args[0]) for c in cards.send_to_approver.call_args_list[1:])


def test_reject_tap_leaves_it_alone_on_the_card(cards):
    req, body = parked_card(cards)
    out = asyncio.run(askcard.tap(cards, tap_of(req.id, 'no', text=body)))
    assert out['result'] == 'rejected'
    assert cards.store.get_request(req.id).state == 'rejected'
    cards.caller.perform.assert_not_awaited()
    assert cards.calls['edits'][-1][2].endswith('Skipped.')
    assert cards.send_to_approver.await_count == 1          # only the card itself


@pytest.mark.parametrize('kw', [
    {'who': STRANGER_TG},                                       # someone else's account
    {'chat': '-100777', 'chat_type': 'supergroup'},             # a group
    {'chat': STRANGER_TG},                                      # another private chat
])
def test_tap_from_anyone_but_the_owner_in_his_chat_does_nothing(cards, kw):
    req, body = parked_card(cards)
    out = asyncio.run(askcard.tap(cards, tap_of(req.id, 'yes', text=body, **kw)))
    assert out['result'] == 'refused'
    assert cards.store.get_request(req.id).state == 'pending'
    cards.caller.perform.assert_not_awaited()
    assert cards.calls['edits'] == []


def test_tap_with_another_asks_id_on_this_card_does_nothing(cards):
    req, body = parked_card(cards)
    other, _ = make_request(cards, key='example-mail:message-two')
    other = asyncio.run(park(cards, other))
    out = asyncio.run(askcard.tap(cards, tap_of(other.id, 'yes', text=body)))   # card 55 belongs to req
    assert out['result'] == 'unknown'
    assert cards.store.get_request(other.id).state == 'pending'
    cards.caller.perform.assert_not_awaited()


def test_tap_after_expiry_does_nothing_and_says_so(cards):
    req, body = parked_card(cards)
    cards.store._db.execute('UPDATE requests SET updated_at=? WHERE id=?', (time.time() - 30 * 3600, req.id))
    cards.store._db.commit()
    out = asyncio.run(askcard.tap(cards, tap_of(req.id, 'yes', text=body)))
    assert out['result'] == 'already'
    assert cards.store.get_request(req.id).state == 'expired'
    cards.caller.perform.assert_not_awaited()
    assert 'expired' in cards.calls['answers'][-1].lower()
    assert cards.calls['edits'][-1][2].lower().count('expired') >= 1


def test_tap_on_a_card_replaced_by_a_revision_does_nothing(cards):
    req, body = parked_card(cards)
    status = dict(cards.store.get_request(req.id).status)
    status['confirm'] = {**status['confirm'], 'args': {**ARGS, 'body': 'A different body.'}}
    cards.store.set_state(req.id, 'pending', status=status)
    out = asyncio.run(askcard.tap(cards, tap_of(req.id, 'yes', text=body)))
    assert out['result'] == 'stale'
    assert cards.store.get_request(req.id).state == 'pending'
    cards.caller.perform.assert_not_awaited()


def test_typed_yes_on_an_email_sends_nothing_and_a_press_settles_the_card(cards):
    # An email goes out only on his press of Send on its card (gate/sendpress.py): a typed yes leaves the card as
    # it is, sends nothing and shows the card again; his press then settles it as before.
    req, body = parked_card(cards)
    asks = cards.send_to_approver.await_count
    out = asyncio.run(cards.decide_request(req.id, 'yes', actor='Robin', source='imessage'))
    assert not out['ok'] and cards.store.get_request(req.id).state == 'pending'
    assert not cards.calls['edits'] and cards.send_to_approver.await_count == asks + 1
    cards.caller.perform.assert_not_awaited()
    asyncio.run(cards.decide_request(req.id, 'yes', actor='Robin', source=pressed_send(cards, req)))
    assert cards.calls['edits'] and cards.calls['edits'][0][2].endswith('Approved.')


def test_reply_to_the_card_with_words_is_an_edit(cards, monkeypatch):
    from inkbox_claude.gate import goals, suggestions
    req, body = parked_card(cards)
    monkeypatch.setattr(goals, 'handle_owner_text', AsyncMock(return_value=False))
    monkeypatch.setattr(suggestions, 'handle_reply', AsyncMock(return_value=False))
    cards.handle_task_command = AsyncMock(return_value=False)
    cards.decide_request = AsyncMock(return_value={'ok': True})
    session = SimpleNamespace(reply_meta={'reply_to_message_id': f'tg:{OWNER_TG}:55'}, mode='telegram',
                              chat_id=f'tg:{OWNER_TG}', record_id=f'tg:{OWNER_TG}', in_group=lambda: False)
    assert asyncio.run(cards.handle_approver_command(session, 'make it warmer and mention Friday'))
    cards.decide_request.assert_awaited_once()
    args, kw = cards.decide_request.call_args
    assert args == (req.id, 'edit') and kw['note'] == 'make it warmer and mention Friday'
    cards.decide_request.reset_mock()
    assert asyncio.run(cards.handle_approver_command(session, 'yes please'))
    assert cards.decide_request.call_args.args == (req.id, 'yes')


def test_tap_data_carries_only_the_ask_and_the_choice():
    assert askcard.parse_data('ask:42:yes') == (42, 'yes')
    for bad in ('ask:42:maybe', 'ask:x:yes', 'ask:42:yes:extra', 'run:42:yes', ''):
        assert askcard.parse_data(bad) == (None, '')
    assert all(len(b['callback_data']) <= 64 for row in askcard.buttons(10 ** 11) for b in row)


def test_parse_tap_reads_the_tapping_account():
    t = telegram.parse_tap({'update_id': 1, 'callback_query': {
        'id': 'cb1', 'from': {'id': 700100, 'is_bot': False}, 'data': 'ask:5:no',
        'message': {'message_id': 9, 'text': 'card', 'chat': {'id': 700100, 'type': 'private'}}}})
    assert t == {'id': 'cb1', 'from_id': '700100', 'is_bot': False, 'chat_id': '700100', 'chat_type': 'private',
                 'message_id': '9', 'text': 'card', 'data': 'ask:5:no', 'name': '', 'username': '', 'chat_title': ''}
    assert telegram.parse_tap({'update_id': 2, 'message': {'text': 'hi'}}) is None


def test_telegram_errors_never_carry_the_bot_url(monkeypatch):
    import httpx
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', '123456:fictional-token')

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kw):
            return httpx.Response(400, json={'ok': False, 'description': 'Bad Request: message is not modified'},
                                  request=httpx.Request('POST', url))
    monkeypatch.setattr(httpx, 'AsyncClient', Client)
    with pytest.raises(RuntimeError) as err:
        asyncio.run(telegram._call('answerCallbackQuery', {'callback_query_id': 'x'}))
    assert 'fictional-token' not in str(err.value) and '400' in str(err.value)
    asyncio.run(telegram.edit_message('1', '2', 'same text'))     # "not modified" is not an error
