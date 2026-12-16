"""The console draws each waiting ask as the card he gets on Telegram, with room for a richer layout
(the owner's rule, 2026-12-12).

* askcard.card_view is that card as data: the headline, the action's words part by part, the trigger line,
  the conversation behind More, the question and its answers, the buttons with what each does. Every string
  is the Telegram card's own, whole; the data and the Telegram text agree for each kind of card.
* With no Telegram card sent (asks on iMessage), the card is built as it would be sent: the same text.
* A read calls no model: a summary, a context sentence or a phrased step shown is the one kept on the ask.
* The console's buttons do what the taps do: Draft, Always allow (the same refusals) and an answer go
  through askcard.console_decide, and the Telegram card then shows the outcome and loses its buttons.

Invented people, chats and repos only; no model is called (prepare.ask_model is a stub here)."""
import asyncio
import json
import re
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.console import api
from inkbox_claude.gate import askcard, prepare, referent
from tests.test_ask_poll import _telegram_owner
from tests.test_card_conversation_context import CONTEXT, T0, ask_req, bot, model, owner_chat
from tests.test_cards_never_cut import ACTION_SAYS, AGENT, BRIEF, TG, chat_req, stub
from tests.test_prepare import make_request, park

WEB = 'mcp__playwright__browser_click'
PHRASE = 'Before I do this, I need your yes: click Send Reset Link on the tracker sign-in page.'


def delivered(m, rid, msg='91'):
    """The card row as Telegram took it (its message id), as the gateway records a sent card."""
    rows = m.store._db.execute('SELECT id, meta_json FROM outbox ORDER BY id').fetchall()
    row = [r for r in rows if f'"ask_request_id": {rid}' in (r['meta_json'] or '')][-1]
    m.store.set_outbox_state(row['id'], 'sent', provider_message_id=f'tg:777:{msg}')
    return row['id']


def view(m, rid):
    return asyncio.run(askcard.card_view(m, m.store.get_request(rid)))


def unsent(m, rid):
    """The same ask with no Telegram card recorded (an ask that went to iMessage)."""
    m.store._db.execute("UPDATE outbox SET meta_json='{}' WHERE meta_json LIKE ?", (f'%"card_for": "#{rid}"%',))
    m.store._db.commit()


def labels(meta):
    return [b['text'] for row in meta.get('telegram_buttons') or [] for b in row]


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def agrees(v, sent_entry):
    """The data and the Telegram card he got say the same: the same faces, headline, words, trigger line and
    buttons; every part of the card at rest is one of the data's parts, and nothing is left over."""
    _, text, _, meta = sent_entry
    from inkbox_claude.gate import cardcontract
    card = cardcontract.card_of(meta)
    opened = cardcontract.render(card, opened=True) if card is not None else None
    rest, more = telegram.visible(text), telegram.visible(opened.text if opened is not None and opened.more else '')
    assert v['telegram'] == {'rest': rest, 'opened': more}
    assert v['headline'] == rest.split('\n', 1)[0]
    left = rest[len(v['headline']):]
    for part in v['words'] + ([v['trigger_line']] if v['trigger_line'] else []):
        assert part and part in left, (part, rest)
        left = left.replace(part, '', 1)
    assert not left.strip(), left
    if more:
        for part in v['words_opened'] + [v['trigger_opened']]:
            assert part in more
    # The console offers every button of the card: those at rest and those behind More, never More or Hide.
    toggles = set(card.toggle or ()) | {cardcontract.GENERIC_MORE, cardcontract.GENERIC_LESS}
    every = [b['text'] for row in cardcontract.render(card, opened=True).keyboard for b in row
             if cardcontract.data_of(b) not in toggles]
    assert [b['label'] for b in v['buttons']] == every
    assert set(labels(meta)) - {'More'} <= set(every)
    for s in strings(v):
        assert '…' not in s and '...' not in s, s


def same_unsent(m, rid, v):
    unsent(m, rid)
    again = view(m, rid)
    assert again['source'] == 'built' and v['source'] == 'telegram'
    for key in ('telegram', 'headline', 'words', 'words_opened', 'trigger_line', 'trigger_opened', 'buttons',
                'conversation', 'answers', 'kind'):
        assert again[key] == v[key], key
    return again


# ---------------------------------------------------------------------------------------------
# (1) each kind of card: the data and the Telegram text agree
# ---------------------------------------------------------------------------------------------

def test_an_email_card_as_data_is_the_telegram_card_and_the_email_in_parts(tmp_path):
    m, sent = _telegram_owner(tmp_path)
    req, _ = make_request(m)
    req = asyncio.run(park(m, req))
    delivered(m, req.id)
    v = view(m, req.id)
    agrees(v, sent[-1])
    assert v['kind'] == 'email' and v['state'] == 'waiting' and v['headline'] == '📧 Dana Whitfield'
    email = v['email']
    assert email['subject'] == 'Re: Review the outline' and email['to_name'] == 'Dana Whitfield'
    assert email['body'] == 'The outline looks good.\n\nBest,\nRobin'
    assert ' '.join(email['body'].split()) in ' '.join(v['telegram']['rest'].split())   # short: whole at rest
    assert [c['address'] for c in email['cc']] == ['team@example.org']
    assert email['recipients'] == 'to Dana Whitfield, cc team@example.org' and email['email_kind'] == 'reply'
    assert v['trigger']['who'] == 'Dana Whitfield' and 'Could you review it today?' in v['trigger']['words']
    does = {b['label']: b['does'] for b in v['buttons']}
    assert does['Send'] == 'yes' and does['Skip'] == 'skip' and does['Edit'] == 'edit'
    assert v['always_allow'] == ('Always allow' in does)
    same_unsent(m, req.id, v)


def test_a_message_to_a_chat_shows_its_words_whole(tmp_path):
    m, sent = _telegram_owner(tmp_path)
    req = chat_req(m, '4242:91')
    words = 'Sure, I will send the tracker link tonight.\n\nIt has the new filter too.'
    confirm = {'tool': TG, 'args': {'chat': 'Tracker Team', 'text': words}}
    m.store.set_state(req.id, 'pending', status={**req.status, 'confirm': confirm})
    req = m.store.get_request(req.id)
    asyncio.run(m.send_to_approver(asyncio.run(askcard.held_card(m, req, confirm)), kind='approval', ask=req.id))
    delivered(m, req.id)
    v = view(m, req.id)
    agrees(v, sent[-1])
    assert v['kind'] == 'message' and v['message']['words'] == words
    assert ' '.join(words.split()) in ' '.join(v['telegram']['rest'].split())
    assert v['trigger']['who'] == 'Rowan Ellis' and v['trigger']['words'] == 'can you look at the tracker?'
    same_unsent(m, req.id, v)


def test_a_code_card_uses_the_kept_summary_and_a_read_calls_no_model(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    calls = stub(monkeypatch)
    req = chat_req(m, '4242:92', words='could the tracker get a CSV export?')
    confirm = {'tool': AGENT, 'args': {'repo': 'example/tracker', 'brief': BRIEF}}
    m.store.set_state(req.id, 'pending', status={**req.status, 'confirm': confirm})
    req = m.store.get_request(req.id)
    asyncio.run(m.send_to_approver(asyncio.run(askcard.held_card(m, req, confirm)), kind='approval', ask=req.id))
    delivered(m, req.id)
    made = len(calls)
    assert made >= 1
    v = view(m, req.id)
    agrees(v, sent[-1])
    assert v['kind'] == 'code' and ACTION_SAYS in v['words'] and v['brief'] == BRIEF
    assert v['more'] and BRIEF.split('\n\n')[-1] in v['telegram']['opened']
    # A read never writes a summary: the model is down now, and the card reads the same with no Telegram row.
    stub(monkeypatch, fail=True)
    again = same_unsent(m, req.id, v)
    assert ACTION_SAYS in again['words'] and len(calls) == made


def test_a_question_is_the_card_and_its_answers_are_buttons(tmp_path):
    m, sent = _telegram_owner(tmp_path)
    question = 'Which server should the tracker build run on?'
    options = ['The main server', 'The backup server in the other region']
    req = ask_req(m, 'run the tracker build again', summary='Run the tracker build again',
                  status={'deferred': {'kind': 'ask', 'id': 'd1'}, 'ask': {'question': question, 'options': options}})
    asyncio.run(m.send_to_approver(m.ask_question_text(req, question), kind='approval', ask=req.id))
    delivered(m, req.id)
    v = view(m, req.id)
    agrees(v, sent[-1])
    assert v['kind'] == 'question' and v['takes_words'] and v['question'] == question
    assert v['answers'] == options and question in v['telegram']['rest']
    answers = [b for b in v['buttons'] if b['does'] == 'answer']
    assert [b['answer'] for b in answers] == [0, 1]
    assert not any(b['does'] in ('yes', 'skip') for b in v['buttons'])
    same_unsent(m, req.id, v)


def test_the_conversation_behind_more_is_a_list_that_matches_the_opened_card(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    owner_chat(m)
    calls = model(monkeypatch, CONTEXT)
    req = ask_req(m, 'use the other server', summary='Run the tracker build again')
    asyncio.run(m.send_approval_text(req))
    delivered(m, req.id)
    made = len(calls)
    v = view(m, req.id)
    agrees(v, sent[-1])
    talk = v['conversation']
    assert [(c['who'], c['words'], c['bot']) for c in talk] == [
        (bot(), 'The tracker build failed on the main server: its disk is full.', True),
        ('You', 'why is it full?', False),
        (bot(), 'Old build logs. Should I run the build again somewhere else?', True),
        ('You', 'use the other server', False)]
    assert [c['started'] for c in talk] == [False, False, False, True]
    assert all(c['when'] and c['at'] for c in talk)
    opened = v['telegram']['opened']
    at = [opened.index(f"↩ {c['words']}" if c['started'] else f"{c['who']}: {c['words']}") for c in talk]
    assert at == sorted(at)
    assert v['trigger']['context'].rstrip('.') == CONTEXT.rstrip('.')
    assert CONTEXT.rstrip('.') in v['trigger_line']
    assert v['more']                                            # the card opens (More) to the conversation
    model(monkeypatch, None)
    same_unsent(m, req.id, v)
    assert len(calls) == made                                   # read twice: no model


def test_a_phrased_web_step_keeps_its_phrase_and_a_read_never_phrases_again(tmp_path):
    m, sent = _telegram_owner(tmp_path)
    m._phrase_confirmation = AsyncMock(return_value=PHRASE)
    tid = m.store.create_task('Tracker sign-in')['id']
    req = m.store.create_request(chat_id='owner', sender='telegram:777', sender_name='Sam Ortiz', mode='telegram',
                                 subject='', original_message='reset my tracker password', summary='Reset the password',
                                 scopes=[], prompt='p', state='pending', task_id=tid)
    confirm = {'tool': WEB, 'args': {'element': 'Send Reset Link button', 'ref': 'e12'}}
    m.store.set_state(req.id, 'pending', status={'confirm': confirm})
    req = m.store.get_request(req.id)
    asyncio.run(m.send_to_approver(asyncio.run(askcard.held_card(m, req, confirm)), kind='approval', ask=req.id))
    delivered(m, req.id)
    assert m._phrase_confirmation.await_count == 1
    v = view(m, req.id)
    agrees(v, sent[-1])
    assert v['kind'] == 'web' and v['headline'].startswith('Click Send Reset Link')
    assert any('click Send Reset Link on the tracker sign-in page' in w for w in v['words'] + [v['telegram']['rest']])
    m._phrase_confirmation = AsyncMock(side_effect=AssertionError('a read phrased the step'))
    same_unsent(m, req.id, v)


def test_nothing_in_the_data_is_cut_for_a_long_email(tmp_path):
    m, sent = _telegram_owner(tmp_path)
    req, _ = make_request(m, key='example-mail:long-one')
    body = ('The tracker export is ready. It covers every task on the board, with the filter applied. ' * 60).strip()
    args = {'to': 'Dana Whitfield <dana@example.org>', 'subject': 'Re: Tracker export', 'body': body,
            'thread_id': 'thread-two'}
    req = asyncio.run(park(m, req, args=args))
    delivered(m, req.id)
    v = view(m, req.id)
    assert v['email']['body'] == body
    flat = ' '.join((v['telegram']['opened'] + ' ' + ' '.join(v['more_follow'])).split())
    assert ' '.join(body.split()) in flat                       # whole on More, with what goes right under it
    for s in strings(v['email']):
        assert '…' not in s


# ---------------------------------------------------------------------------------------------
# (2) the console's buttons do what the taps do
# ---------------------------------------------------------------------------------------------

def edits(monkeypatch):
    done = []

    async def edit_message(chat_id, message_id, text, buttons=None, **kw):
        done.append((str(chat_id), str(message_id), telegram.visible(text), buttons))
    monkeypatch.setattr(telegram, 'edit_message', edit_message)
    return done


def test_draft_on_the_console_is_the_cards_draft_and_settles_the_telegram_card(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    req, _ = make_request(m, key='example-mail:draft-one')
    req = asyncio.run(park(m, req))
    delivered(m, req.id)
    done = edits(monkeypatch)
    made = []

    async def make_draft(manager, session, r, **kw):
        made.append(r.id)
        manager.store.set_state(r.id, 'drafted')
        return referent.DRAFTED_LINE
    monkeypatch.setattr(referent, 'make_draft', make_draft)
    out = asyncio.run(api.decide_request(m, {'id': req.id, 'decision': 'draft'}))
    assert out['ok'] and made == [req.id] and out['state'] == 'drafted'
    assert done and done[-1][2].endswith(referent.DRAFTED_LINE) and done[-1][1] == '91'
    again = asyncio.run(api.decide_request(m, {'id': req.id, 'decision': 'draft'}))
    assert not again['ok'] and made == [req.id]                 # once


def test_always_allow_on_the_console_has_the_same_refusals(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    tid = m.store.create_task('Tracker release')['id']
    req = m.store.create_request(chat_id='owner', sender='telegram:777', sender_name='Sam Ortiz', mode='telegram',
                                 subject='', original_message='merge it', summary='Merge the export', scopes=[],
                                 prompt='p', state='pending', task_id=tid)
    confirm = {'tool': 'mcp__host__merge_pr', 'args': {'repo': 'example/tracker',
                                                      'pr': 'https://github.com/example/tracker/pull/9'}}
    m.store.set_state(req.id, 'pending', status={'confirm': confirm})
    m.decide_request = AsyncMock(return_value={'ok': True, 'state': 'running', 'error': ''})
    out = asyncio.run(api.decide_request(m, {'id': req.id, 'decision': 'always'}))
    assert not out['ok'] and 'Nothing was remembered' in out['error']
    assert m.decide_request.await_count == 0
    v = view(m, req.id)
    assert not v['always_allow'] and v['kind'] == 'code'


def test_an_answer_on_the_console_is_the_runs_answer_by_number_or_in_words(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    options = ['The main server', 'The backup server in the other region']
    req = ask_req(m, 'run the tracker build again', summary='Run the tracker build again',
                  status={'deferred': {'kind': 'ask', 'id': 'd1'},
                          'ask': {'question': 'Which server?', 'options': options}})
    asyncio.run(m.send_to_approver(m.ask_question_text(req, 'Which server?'), kind='approval', ask=req.id))
    delivered(m, req.id)
    done = edits(monkeypatch)
    m.decide_request = AsyncMock(return_value={'ok': True, 'state': 'approved', 'error': ''})
    out = asyncio.run(api.decide_request(m, {'id': req.id, 'decision': 'answer', 'answer': 1}))
    assert out['ok'] and out['line'] == options[1]
    assert m.decide_request.await_args.kwargs['note'] == options[1]
    assert m.decide_request.await_args.args[1] == 'answer'
    assert done and done[-1][2].endswith(options[1])
    asyncio.run(api.decide_request(m, {'id': req.id, 'decision': 'answer', 'note': 'the  backup one'}))
    assert m.decide_request.await_args.kwargs['note'] == 'the backup one'
    with pytest.raises(api.ValidationError):
        asyncio.run(api.decide_request(m, {'id': req.id, 'decision': 'answer'}))
    with pytest.raises(api.ValidationError):
        asyncio.run(api.decide_request(m, {'id': req.id, 'decision': 'answer', 'answer': True}))
    bad = asyncio.run(api.decide_request(m, {'id': req.id, 'decision': 'answer', 'answer': 7}))
    assert not bad['ok']


def test_a_yes_on_the_console_settles_the_telegram_card(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    req = ask_req(m, 'run the tracker build again', summary='Run the tracker build again', at=T0)
    asyncio.run(m.send_approval_text(req))
    delivered(m, req.id)
    done = edits(monkeypatch)
    m.decide_request = AsyncMock(return_value={'ok': True, 'state': 'approved', 'error': ''})
    assert asyncio.run(api.decide_request(m, {'id': req.id, 'decision': 'yes'}))['ok']
    assert done and done[-1][2].endswith('Started.') and not done[-1][3]


# ---------------------------------------------------------------------------------------------
# (3) the console's approvals data
# ---------------------------------------------------------------------------------------------

def test_the_requests_endpoint_keeps_its_fields_and_adds_the_card(tmp_path):
    m, sent = _telegram_owner(tmp_path)
    req, _ = make_request(m)
    req = asyncio.run(park(m, req))
    delivered(m, req.id)
    rows = asyncio.run(api.requests_view(m, 'pending'))
    before = api.requests(m.store, 'pending')
    assert [{k: v for k, v in r.items() if k != 'card'} for r in rows] == before
    card = next(r['card'] for r in rows if r['id'] == req.id)
    assert card['headline'] == '📧 Dana Whitfield' and card['kind'] == 'email'
    json.dumps(card)                                            # served as JSON as it is
    assert 'card' not in asyncio.run(api.requests_view(m, 'done'))[0] if api.requests(m.store, 'done') else True
    with pytest.raises(api.ValidationError):
        asyncio.run(api.requests_view(m, 'nonsense'))


def test_a_card_that_cannot_be_built_leaves_the_row_as_it_was(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    req = ask_req(m, 'run the tracker build again', summary='Run the tracker build again', at=T0)

    async def broken(*a, **k):
        raise RuntimeError('broken')
    monkeypatch.setattr(askcard, 'card_view', broken)
    rows = asyncio.run(api.requests_view(m, 'pending'))
    row = next(r for r in rows if r['id'] == req.id)
    assert row['card'] is None and row['title']


# ---------------------------------------------------------------------------------------------
# (4) an ask whose Telegram card was made by older code reads as today's card on the console
# ---------------------------------------------------------------------------------------------

def old_card(m, rid, text, buttons):
    """A card row as older code sent it (its own text and buttons), for an ask still waiting."""
    req = m.store.get_request(rid)
    meta = {'ask_request_id': rid, 'telegram_buttons': buttons, 'card_for': f'#{rid}', 'card_hash': askcard.card_hash(req)}
    row = m.store.add_outbox('tg:777', 'tg:777', 'telegram', text, meta, 'approval')
    m.store.set_outbox_state(row, 'sent', provider_message_id='tg:777:77')


def test_an_offer_sent_by_older_code_reads_as_todays_card_with_its_answers_whole(tmp_path):
    m, _ = _telegram_owner(tmp_path)
    whole = ['Start the small slice (the list and its ranked table)', 'Start the whole thing', 'Leave it for now']
    question = 'The tracker export is still not built. Start it now?'
    req = ask_req(m, 'is this done?', summary='is this done?',
                  status={'deferred': {'kind': 'ask', 'id': 'd2', 'input': {'question': question, 'options': whole}},
                          'ask': {'question': question, 'kind': 'input', 'options': [o[:40] for o in whole]}})
    # What older code sent: headed by who asked, their words quoted and cut, the answers cut at 40.
    old_card(m, req.id, 'You\n\n' + question + '\n\n“\nSam, build the tracker export.\n\nThe goal: export any…',
             [[{'text': 'small slice', 'callback_data': f'ask:{req.id}:o0'}]])
    v = view(m, req.id)
    assert v['headline'] != 'You' and v['source'] == 'built'
    assert question in v['headline'] + ' '.join(v['words'])
    assert v['answers'] == whole
    for s in strings(v):
        assert '…' not in s and '“\n' not in s, s
    # Today's card is what Telegram would get now for it: the same text.
    rest, _, _, _ = askcard.render_card(askcard.question_text(m, m.store.get_request(req.id)), req.id, 'telegram',
                                        answer=True, options=[o[:40] for o in whole], req=m.store.get_request(req.id), manager=m)
    assert v['telegram']['rest'] == telegram.visible(rest)


def test_a_question_sent_as_an_older_run_card_is_its_question_with_no_run_buttons(tmp_path):
    m, _ = _telegram_owner(tmp_path)
    question = 'The tracker needs a sign-in before I can reach its board. Which account should I use?'
    req = ask_req(m, 'Use a headless browser on the server', summary='Capture the board screenshot',
                  status={'deferred': {'kind': 'ask', 'id': 'd3', 'input': {'question': question}},
                          'ask': {'question': question, 'kind': 'input', 'options': []},
                          'confirm': {'tool': 'mcp__example-host__list_deployments', 'args': {'limit': 10}}})
    old_card(m, req.id, 'Run — Capture and send the missing\n\n↩ Use a headless browser on the server · 4:35 AM',
             [[{'text': t, 'callback_data': f'ask:{req.id}:{c}'} for t, c in (('Run', 'yes'), ('Skip', 'no'), ('Edit', 'edit'))]])
    v = view(m, req.id)
    assert v['kind'] == 'question' and v['takes_words'] and v['question'] == question
    assert 'Run' not in v['headline'] and question in v['telegram']['rest']
    assert not any(b['does'] in ('yes', 'skip') for b in v['buttons'])


def test_an_answer_by_number_on_the_console_is_the_whole_answer(tmp_path):
    m, _ = _telegram_owner(tmp_path)
    whole = ['Start the small slice (the list and its ranked table)', 'Leave it for now']
    req = ask_req(m, 'is this done?', summary='is this done?',
                  status={'deferred': {'kind': 'ask', 'id': 'd4', 'input': {'question': 'Start it?', 'options': whole}},
                          'ask': {'question': 'Start it?', 'kind': 'input', 'options': [o[:40] for o in whole]}})
    m.decide_request = AsyncMock(return_value={'ok': True, 'state': 'approved', 'error': ''})
    out = asyncio.run(api.decide_request(m, {'id': req.id, 'decision': 'answer', 'answer': 0}))
    assert out['ok'] and m.decide_request.await_args.kwargs['note'] == whole[0]
