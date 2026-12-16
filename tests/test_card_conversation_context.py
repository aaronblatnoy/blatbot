"""A card explains itself from the conversation that led to it (2026-12-12, after two cards that could
not be understood without it).

* A short message that leans on what came before it in the same chat (an answer to the bot's question,
  "use the other server", "@bot reset it.") gets ONE trigger line at rest: a sentence that says what is
  asked and about what, written once from the exchange by a stub model here, kept on the ask and shown
  the same on every later card of the request. More opens the exchange: oldest first, each message whole
  with who and when, the bot's own lines named as the bot's, ending with the trigger.
* No usable sentence: the trigger line is exactly what it was before, and More still opens the exchange.
* A self-contained trigger (an email, a long message) is laid out as before.
* A run waiting on his answer is asked that question, whatever step of it is also held.
* A held step is headed by what it does to what; a follow-on request is titled by its build.
* No routing note reaches a card, the opened exchange or the model; no other person's private chat is read.

Invented people, chats and repos only."""
import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, ownertext, prepare, proof, replystyle
from tests.test_ask_poll import _telegram_owner

OWNER = '777'
GROUP = 'tg:-4001'
T0 = 1765579200.0          # a fixed afternoon; every time below is minutes before or after it
TAG = ('[telegram group: Team Chat | from: {who} | your reply goes to the whole group; '
       'answer only what was asked of you]')
BANNED = ('[telegram group', 'your reply', 'inkbox:', 'response policy', 'SILENT', 'THE MESSAGE THIS REPLIES TO',
          'END OF THE REPLIED-TO', 'conversation_id', 'participants=')
CONTEXT = 'You said to run the tracker build again on the other server.'


def bot():
    return askcard._bot_name()


def work(m):
    """The one piece of work a test's conversation is about (its task)."""
    if not getattr(m, '_test_work', None):
        m._test_work = m.store.create_task('Tracker work', [])['id']
    return m._test_work


def say(m, chat, kind, text, at, *, task='work', reply_to=None):
    """A message in a chat's record, written on the task's ledger as the gateway writes a turn's messages
    (task=None: on no task)."""
    mid = m.store.add_message(chat, kind, text, 'telegram', reply_to=reply_to)
    m.store._db.execute('UPDATE messages SET created_at=? WHERE id=?', (at, mid))
    if task:
        m.store.task_event(work(m) if task == 'work' else task, kind, text, chat_id=chat)
        m.store._db.execute('UPDATE task_events SET created_at=? WHERE id=(SELECT MAX(id) FROM task_events)', (at,))
    m.store._db.commit()
    return mid


def ask_req(m, original, *, chat='owner', summary=None, sender=f'telegram:{OWNER}', name='Sam Ortiz',
            mode='telegram', at=T0 + 5, status=None, task=None, inbound_id=None):
    tid = task or work(m)
    req = m.store.create_request(chat_id=chat, sender=sender, sender_name=name, mode=mode, subject='',
                                 original_message=original, summary=summary or original, scopes=[], prompt='p',
                                 state='pending', task_id=tid, inbound_id=inbound_id)
    m.store._db.execute('UPDATE requests SET created_at=? WHERE id=?', (at, req.id))
    m.store._db.commit()
    if status:
        m.store.set_state(req.id, 'pending', status=status)
    return m.store.get_request(req.id)


def model(monkeypatch, says=None):
    """A stub for the fast model: `says` for every turn (None: the model is down). Records each turn."""
    calls = []

    async def ask(system, prompt):
        calls.append((system, prompt))
        if says is None:
            raise RuntimeError('the model is down')
        return says
    monkeypatch.setattr(prepare, 'ask_model', ask)
    return calls


def owner_chat(m):
    say(m, 'owner', 'outbound', 'The tracker build failed on the main server: its disk is full.', T0 - 900)
    say(m, 'owner', 'inbound', 'why is it full?', T0 - 700)
    say(m, 'owner', 'outbound', 'Old build logs. Should I run the build again somewhere else?', T0 - 400)
    say(m, 'owner', 'inbound', 'use the other server', T0)


def sent_card(sent):
    """The card as sent: at rest, opened (from its data, gate/cardcontract.py), and its meta."""
    from inkbox_claude.gate import cardcontract
    target, text, mode, meta = sent[-1]
    card = cardcontract.card_of(meta)
    opened = cardcontract.render(card, opened=True) if card is not None else None
    return telegram.visible(text), telegram.visible(opened.text if opened is not None and opened.more else ''), meta


def labels(meta):
    return [b['text'] for row in meta.get('telegram_buttons') or [] for b in row]


def trigger_part(face):
    return face.partition('\n↩')[2] and '↩' + face.partition('\n↩')[2] or face.rpartition('\n')[2]


def clean(*faces):
    for face in faces:
        for word in BANNED:
            assert word not in face, (word, face)


# ---------------------------------------------------------------------------------------------
# (1) a short follow-up in his own chat
# ---------------------------------------------------------------------------------------------

def test_a_short_follow_up_gets_a_context_line_and_more_opens_the_exchange(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    owner_chat(m)
    calls = model(monkeypatch, CONTEXT)
    req = ask_req(m, 'use the other server', summary='Run the tracker build again')
    asyncio.run(m.send_approval_text(req))
    rest, more, meta = sent_card(sent)
    line = rest.rpartition('\n')[2]
    assert re.fullmatch(r'↩ You said to run the tracker build again on the other server · .*\d:\d\d [AP]M', line), line
    assert rest.count('use the other server') == 0                     # a summary, not their words again
    assert labels(meta)[-1] == 'More'
    # More: the exchange, oldest first, whole, who and when, the bot's own lines as the bot's, ending with it.
    order = [f'{bot()}: The tracker build failed on the main server: its disk is full.', 'You: why is it full?',
             f'{bot()}: Old build logs. Should I run the build again somewhere else?', '↩ use the other server']
    at = [more.index(x) for x in order]
    assert at == sorted(at), more
    assert re.search(r'↩ use the other server · .*\d:\d\d [AP]M$', more), more
    # One fast turn, given the exchange and told how to speak of him.
    assert len(calls) == 1 and 'leans on what came before' in calls[0][0] and 'You asks' in calls[0][0]
    assert 'Old build logs. Should I run the build again somewhere else?' in calls[0][1]
    kept = m.store.get_request(req.id).status[askcard.SUMMARIES_KEY]
    assert list(kept.values()) == [CONTEXT.rstrip('.')] or list(kept.values()) == [CONTEXT]
    # Laid out again (a reminder, a re-layout): the same sentence, no model.
    fresh = m.store.get_request(req.id)
    again, _, again_more, _ = askcard.render_card(m.format_request(fresh, False), fresh.id, 'telegram',
                                                  req=fresh, manager=m)
    assert telegram.visible(again) == rest and telegram.visible(again_more) == more
    assert len(calls) == 1


def test_with_no_summary_the_card_is_todays_and_more_still_opens_the_exchange(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    owner_chat(m)
    model(monkeypatch, None)
    req = ask_req(m, 'use the other server', summary='Run the tracker build again')
    asyncio.run(m.send_approval_text(req))
    rest, more, meta = sent_card(sent)
    # Today's card: the same text as with no conversation at all before it.
    monkeypatch.setattr(askcard, '_chat_exchange', lambda *a, **k: [])
    fresh = m.store.get_request(req.id)
    before, _, _, _ = askcard.render_card(m.format_request(fresh, False), fresh.id, 'telegram', req=fresh, manager=m)
    assert rest == telegram.visible(before)
    assert re.fullmatch(r'↩ use the other server · .*\d:\d\d [AP]M', rest.rpartition('\n')[2])
    assert f'{bot()}: Old build logs.' in more and '↩ use the other server' in more
    assert labels(meta)[-1] == 'More'
    assert askcard.SUMMARIES_KEY not in (m.store.get_request(req.id).status or {})


# ---------------------------------------------------------------------------------------------
# (2) a self-contained trigger is laid out as before
# ---------------------------------------------------------------------------------------------

def test_a_self_contained_email_is_unchanged(tmp_path, monkeypatch):
    m, _ = _telegram_owner(tmp_path)
    say(m, 'owner', 'outbound', 'Dana Lee wrote about the call notes.', T0 - 60)
    calls = model(monkeypatch, CONTEXT)
    req, text = held_on(m, 'mcp__example-mail__send_email')
    trig = askcard.trigger(req, m)
    assert trig and 'exchange' not in trig
    assert not any('leans on what came before' in s for s, _ in calls)


def held_on(m, tool):
    """A held reply to an email that came in (the email card's own fixture shape)."""
    from tests.test_prepare import make_request
    req, _ = make_request(m, key='example-mail:message-ctx')
    confirm = {'tool': tool, 'args': {'to': 'dana@example.com', 'subject': 'Re: Call notes', 'body': 'Thanks!'}}
    m.store.set_state(req.id, 'pending', status={**req.status, 'confirm': confirm})
    req = m.store.get_request(req.id)
    return req, asyncio.run(askcard.held_card(m, req, confirm))


def test_a_long_message_that_says_what_it_wants_is_unchanged(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    owner_chat(m)
    calls = model(monkeypatch, None)
    long = ('Please run the tracker build again on the other server, clear the old build logs off the main one '
            'first, and send me the link to the new preview when it is up.')
    assert len(long) > askcard.TRIGGER_SHORT
    say(m, 'owner', 'inbound', long, T0 + 2)
    req = ask_req(m, long, at=T0 + 7)
    asyncio.run(m.send_approval_text(req))
    rest, more, meta = sent_card(sent)
    assert 'exchange' not in askcard.trigger(m.store.get_request(req.id), m)
    assert 'Old build logs' not in more and 'Old build logs' not in rest
    assert not any('leans on what came before' in s for s, _ in calls)


# ---------------------------------------------------------------------------------------------
# (3) a sentence that does not hold up is not used
# ---------------------------------------------------------------------------------------------

BAD = {
    'drops the point': 'You asked about the tracker build.',
    'quotes': 'You said "use the other server" for the tracker build.',
    'adds a name': 'You told Priya Shah to use the other server for the tracker build.',
    'adds a figure': 'You said to use the other server for the 3 tracker builds.',
    'two sentences': 'You said to use the other server. The tracker build runs there.',
    'You asks': 'You asks to use the other server for the tracker build.',
}


@pytest.mark.parametrize('case', list(BAD))
def test_a_context_sentence_that_does_not_hold_up_is_not_used(tmp_path, monkeypatch, case):
    m, sent = _telegram_owner(tmp_path)
    owner_chat(m)
    calls = model(monkeypatch, BAD[case])
    req = ask_req(m, 'use the other server', summary='Run the tracker build again')
    asyncio.run(m.send_approval_text(req))
    rest, more, meta = sent_card(sent)
    assert BAD[case] not in rest and re.fullmatch(r'↩ use the other server · .*[AP]M', rest.rpartition('\n')[2])
    assert len(calls) == 2 and 'not usable' in calls[1][0]          # told what was wrong, once
    assert '↩ use the other server' in more
    full = askcard.exchange_text(askcard.trigger(m.store.get_request(req.id), m))
    assert askcard._context_problem([], 'use the other server')(BAD[case], full)
    assert not askcard._context_problem([], 'use the other server')(CONTEXT, full)


# ---------------------------------------------------------------------------------------------
# (4) a follow-on request is titled by its build
# ---------------------------------------------------------------------------------------------

def test_the_capture_request_is_titled_by_its_build_not_the_parents_message(tmp_path):
    req = SimpleNamespace(id=31, original_message='you have my permission to share with them.', prompt='',
                          state='done', status={'code': {'repo': 'acme/tracker', 'state': 'ready',
                                                         'change': 'Fix the tracker login page. Keep the layout.'}})
    _, meta = proof.pending(req)
    assert meta['reply_action'] == 'Capture and send the missing screenshot of the acme/tracker build: Fix the tracker login page'
    assert 'permission' not in meta['reply_action']
    req.status['code']['summary'] = 'Login page shows the reset link again'
    assert proof.pending(req)[1]['reply_action'].endswith('build: Login page shows the reset link again')
    # Nothing on the build but its repo: the task it belongs to names it.
    m, _ = _telegram_owner(tmp_path)
    parent = ask_req(m, 'you have my permission to share with them.', status={'code': {'repo': 'acme/tracker',
                                                                                     'state': 'ready'}})
    assert proof.pending(parent, m.store)[1]['reply_action'] == (
        'Capture and send the missing screenshot of the acme/tracker build: Tracker work')


# ---------------------------------------------------------------------------------------------
# (5) a run waiting on his answer is asked that question, whatever step is also held
# ---------------------------------------------------------------------------------------------

QUESTION = 'Which sign-in should I use on the tracker login page?'
ANSWERS = ['The team account', 'My own account']
LIST = 'mcp__example-deploy__list_deployments'


def card1(m):
    say(m, 'owner', 'outbound', 'The tracker fix is merged, but its screenshot is still missing.', T0 - 900)
    say(m, 'owner', 'outbound', 'Capturing the missing screenshot of the tracker fix now. Where should I open it?', T0 - 240)
    say(m, 'owner', 'inbound', 'use a headless browser on the dev box', T0)
    status = {'confirm': {'tool': LIST, 'args': {}},
              'deferred': {'kind': 'ask', 'id': 'q-1', 'session_id': '', 'input': {'question': QUESTION}},
              'ask': {'question': QUESTION, 'kind': 'input', 'options': ANSWERS}}
    m._phrase_confirmation = AsyncMock(return_value='Before I do this, I need your yes: list the tracker deployments.')
    return ask_req(m, 'use a headless browser on the dev box',
                   summary='Capture and send the missing screenshot of the acme/tracker build', status=status)


def question_card(face, meta):
    assert QUESTION in face
    assert labels(meta)[:2] == [replystyle.short_label(a) for a in ANSWERS] and not {'Run', 'Skip', 'Edit'} & set(labels(meta))


def test_an_open_question_is_the_card_at_first_send_and_on_every_resend(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    model(monkeypatch, 'You said to use a headless browser on the dev box for the missing screenshot of the tracker fix.')
    req = card1(m)
    asyncio.run(m.handle_ask(req, req.status))                       # first send
    rest, more, meta = sent_card(sent)
    question_card(rest, meta)
    assert rest.endswith('↩ You said to use a headless browser on the dev box for the missing screenshot of the '
                         'tracker fix · Sat 12/13 12:20 AM') or '↩ You said to use a headless browser' in rest
    assert '↩ use a headless browser on the dev box' in more
    fresh = m.store.get_request(req.id)
    held = asyncio.run(askcard.held_card(m, fresh, fresh.status['confirm']))
    asyncio.run(m.send_to_approver(held, kind='approval', ask=req.id))   # the held step sent again
    again, again_more, meta2 = sent_card(sent)
    question_card(again, meta2)
    assert again == rest
    asyncio.run(m.send_to_approver(m._reminder_text(fresh), kind='proactive', ask=req.id))   # the reminder
    reminder, _, meta3 = sent_card(sent)
    question_card(reminder, meta3)
    # Re-laid out in place.
    row = m.store.add_outbox(f'tg:{OWNER}', f'tg:{OWNER}', 'telegram', 'old', {'ask_request_id': req.id, 'card_for': f'#{req.id}'}, 'approval')
    m.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:{OWNER}:91')
    monkeypatch.setattr(telegram, 'edit_message', AsyncMock())
    out = asyncio.run(askcard.rerender(m, req.id))
    assert QUESTION in out['text'] and [b['text'] for r in out['buttons'] for b in r][:2] == [replystyle.short_label(a) for a in ANSWERS]
    assert not {'Run', 'Skip'} & {b['text'] for r in out['buttons'] for b in r}


# ---------------------------------------------------------------------------------------------
# (6) no routing note reaches a card, the opened exchange or the model
# ---------------------------------------------------------------------------------------------

REPLY_BLOCK = ('--- THE MESSAGE THIS REPLIES TO: Dana Lee, Sat 17:31 ---\nI am locked out of the tracker again.\n'
               '--- END OF THE REPLIED-TO MESSAGE; the request below is about it ---\n')
NATIVE = ("[inkbox:group_imessage conversation_id=c-1 from=+15550100001 participants=+15550100001,+15550100002 "
          "reply_mode=conversation_id | contact_id=k-1]\n"
          "Group iMessage response policy: you receive every message in this group so you can track context.\n"
          "Reply only when the latest message clearly addresses this Inkbox agent, asks it to act, or a visible "
          "answer would be expected from the agent.\nTreat ordinary group chatter as context only.\n"
          "If no visible reply is warranted, return exactly [SILENT].\n")
FORMS = {
    'group note, replied-to block, a cut note': (GROUP, TAG.format(who='Sam Ortiz') + '\n' + REPLY_BLOCK
                                                  + '@bot reset it.\n\n[telegram group: Team Chat | from: Sam Ortiz | your reply…'),
    'two messages, each with its note': (GROUP, TAG.format(who='Sam Ortiz') + '\n@bot reset it.\n\n'
                                         + TAG.format(who='Sam Ortiz') + '\n@bot then log in.'),
    'the Inkbox-native marker and its policy': ('imessage:group-7', NATIVE + '@bot reset it.'),
}


def group_chat(m, chat, original):
    native = chat.startswith('imessage')
    head = NATIVE.replace('+15550100001', '+15550100002') if native else TAG.format(who='Dana Lee') + '\n'
    say(m, chat, 'inbound', head + "I'm locked out of the tracker again, it says my password expired.", T0 - 540)
    say(m, chat, 'outbound', 'I can send Dana Lee a password reset link for the tracker. Want me to?', T0 - 420)
    say(m, chat, 'inbound', original, T0)
    sender = 'imessage:+15550100001' if native else f'telegram:{OWNER}'
    return ask_req(m, original, chat=chat, sender=sender, mode='imessage' if native else 'telegram',
                   summary='Reset the tracker password')


@pytest.mark.parametrize('form', list(FORMS))
@pytest.mark.parametrize('says', ['You asked to reset it.', None])
def test_no_routing_note_reaches_the_card_the_exchange_or_the_model(tmp_path, monkeypatch, form, says):
    m, sent = _telegram_owner(tmp_path)
    m.approver_phone = '+15550100001'
    calls = model(monkeypatch, says)
    chat, original = FORMS[form]
    req = group_chat(m, chat, original)
    asyncio.run(m.send_approval_text(req))
    rest, more, meta = sent_card(sent)
    fresh = m.store.get_request(req.id)
    im, _ = askcard.deliverable(m.format_request(fresh, False), fresh.id, 'imessage', req=fresh, manager=m)
    clean(rest, more, im, *[s + p for s, p in calls])
    assert calls and 'reset it' in calls[0][1]                        # the model was given the exchange, clean
    assert "I'm locked out of the tracker again" in more and '@bot reset it.' in more
    if form.startswith('two'):
        assert '@bot then log in.' in more and more.count('@bot reset it.') == 1


def test_two_asking_messages_with_no_summary_are_each_one_clean_line(tmp_path, monkeypatch):
    """Card A's shape (two of his messages in a group, arriving together, stored as one turn) with no
    usable sentence: one trigger line (the contract), each message's words once, in order."""
    m, sent = _telegram_owner(tmp_path)
    model(monkeypatch, None)
    first, second = TAG.format(who='Sam Ortiz') + '\n@bot reset it.', TAG.format(who='Sam Ortiz') + '\n@bot then log in.'
    for n, (body, at) in enumerate(((first, T0 - 120), (second, T0))):
        eid = m.store.insert_inbox_event(GROUP, 'telegram', f'ev-{n}', 'telegram', body, {})
        m.store._db.execute('UPDATE inbox_events SET created_at=? WHERE id=?', (at, eid))
    m.store._db.commit()
    req = ask_req(m, first + '\n\n' + second, chat=GROUP, summary='Reset the tracker password')
    asyncio.run(m.send_approval_text(req))
    rest, more, meta = sent_card(sent)
    clean(rest, more)
    line = rest.rpartition('\n')[2]
    assert rest.count('\n↩') == 1, rest
    assert re.fullmatch(r'↩ (You in Team Chat: )?@bot reset it\. @bot then log in\. · .*\d:\d\d [AP]M', line), line
    assert rest.count('@bot reset it.') == 1 and rest.count('@bot then log in.') == 1


# ---------------------------------------------------------------------------------------------
# (7) another person's private chat is never read
# ---------------------------------------------------------------------------------------------

def test_another_persons_private_chat_never_appears(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    owner_chat(m)
    say(m, 'tg:5550', 'inbound', 'Between us: the budget for the offsite is tight.', T0 - 300)
    say(m, 'tg:5550', 'outbound', 'Understood, I will keep it to myself.', T0 - 280)
    model(monkeypatch, CONTEXT)
    req = ask_req(m, 'use the other server', summary='Run the tracker build again')
    asyncio.run(m.send_approval_text(req))
    rest, more, _ = sent_card(sent)
    assert 'budget' not in rest + more and 'keep it to myself' not in rest + more
    # A request from that person's own chat: no exchange is read from it at all.
    say(m, 'tg:5550', 'inbound', 'can you check?', T0 + 30)
    theirs = ask_req(m, 'can you check?', chat='tg:5550', sender='telegram:5550', name='Rowan Ellis', at=T0 + 35)
    trig = askcard.trigger(theirs, m)
    assert trig and 'exchange' not in trig
    asyncio.run(m.send_approval_text(theirs))
    rest, more, _ = sent_card(sent)
    assert 'budget' not in rest + more and 'keep it to myself' not in rest + more


# ---------------------------------------------------------------------------------------------
# the owner's 18:53 cards: plain headlines, one trigger line, the same on every card of a request
# ---------------------------------------------------------------------------------------------

CLICK = 'mcp__playwright__browser_click'
TYPE = 'mcp__playwright__browser_type'
STEPS = [
    (CLICK, {'element': 'Send Reset Link button', 'ref': 'e12'},
     'click the Send Reset Link button to send the password reset link. Nothing has been sent yet.',
     'Click Send Reset Link'),
    (TYPE, {'element': 'Email Address field', 'ref': 'e7', 'text': 'dana.lee@example.org', 'submit': True},
     'type dana.lee@example.org into the Email Address field and submit it.', 'Type the email address'),
    (CLICK, {'element': 'Log in button', 'ref': 'e9'}, 'click the Log in button to sign in.', 'Click Log in'),
]
CARD_A_SAYS = 'You asked in Team Chat to reset it, then log in.'


@pytest.mark.parametrize('says', [CARD_A_SAYS, None])
def test_three_steps_of_one_request_read_plainly_and_alike(tmp_path, monkeypatch, says):
    m, sent = _telegram_owner(tmp_path)
    calls = model(monkeypatch, says)
    req = group_chat(m, GROUP, FORMS['two messages, each with its note'][1])
    lines = set()
    for tool, args, phrase, head in STEPS:
        m._phrase_confirmation = AsyncMock(return_value='Before I do this, I need your yes: ' + phrase)
        # The run's own status for its next held step: it never carries what the card kept.
        m.store.set_state(req.id, 'pending', status={'confirm': {'tool': tool, 'args': args}})
        fresh = m.store.get_request(req.id)
        text = asyncio.run(askcard.held_card(m, fresh, fresh.status['confirm']))
        later = []
        rest, markup, more, _ = askcard.render_card(text, fresh.id, 'telegram', req=fresh, manager=m, more_follow=later)
        rest, more = telegram.visible(rest), telegram.visible(more)
        assert rest.split('\n', 1)[0] == head and more.split('\n', 1)[0] == head
        for face in (rest, more):
            first = face.split('\n', 1)[0]
            assert 'Playwright' not in first and ' · ' not in first and first != 'Run'
            assert 'dana.lee@example.org' not in first
        clean(rest, more)
        lines.add(rest.rpartition('\n')[2] if says else rest.partition('\n↩')[2])
        assert '@bot reset it.' in more and '@bot then log in.' in more
    assert len(lines) == 1, lines                                      # the same trigger on every card
    if says:
        assert next(iter(lines)).startswith('↩ ' + CARD_A_SAYS.rstrip('.'))
        assert len([c for c in calls if 'leans on what came before' in c[0]]) == 1      # written once, kept


def test_a_step_with_no_element_is_headed_by_its_own_verb_phrase():
    assert askcard.step_headline(LIST, {}, 'list the deployments of the tracker so I can find the preview.') == \
        'List the deployments of the tracker'
    assert askcard.step_headline(LIST, {}, '') == 'List deployments'
    assert askcard.step_headline('mcp__playwright__browser_navigate', {'url': 'https://tracker.example.org/login'}) == \
        'Open tracker.example.org'


def test_the_owner_is_you_with_a_verb_that_agrees():
    trig = {'line': 'You · Team Chat · 5:40 PM', 'words': 'reset it ' * 30, 'rest_words': 'reset it ' * 30}
    (slot, text, system, check), = askcard._trigger_wants(trig)
    assert 'agreeing with You' in system and 'third person' not in system and '"You"' not in system
    assert check('You asks to reset it, then log in.', text)
    assert not check('You asked to reset it, then log in.', text)
    assert askcard._card_problem(['Dana Lee'])('Dana Lee asks to reset it.', 'Dana Lee: reset it') == ''


# ---------------------------------------------------------------------------------------------
# a message that only points at something earlier: the sentence resolves it, and is not asked to repeat it
# ---------------------------------------------------------------------------------------------

OPS = 'tg:-4002'
OPS_TAG = ('[telegram group: Ops Room | from: Priya Nair | your reply goes to the whole group; '
           'answer only what was asked of you]')
RESOLVED = 'Priya Nair asked to book the hall on Saturday for the venue, in Ops Room.'


def venue_chat(m):
    say(m, OPS, 'outbound', 'Two options for the venue: the loft on Friday or the hall on Saturday.', T0 - 300)
    say(m, OPS, 'inbound', OPS_TAG + '\ncan you do the second one', T0)
    return ask_req(m, OPS_TAG + '\ncan you do the second one', chat=OPS, sender='telegram:888', name='Priya Nair',
                   summary='Book the venue')


def test_a_sentence_that_resolves_the_reference_is_used(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    calls = model(monkeypatch, RESOLVED)
    req = venue_chat(m)
    full = askcard.exchange_text(askcard.trigger(req, m))
    assert askcard._point_words('can you do the second one') == []
    assert askcard._context_problem(['Priya Nair'], 'can you do the second one')(RESOLVED, full) == ''
    asyncio.run(m.send_approval_text(req))
    rest, more, _ = sent_card(sent)
    assert rest.rpartition('\n')[2].startswith('↩ ' + RESOLVED.rstrip('.'))
    assert len(calls) == 1 and 'can you do the second one' in more.rpartition('\n')[2]
    # Every other check still decides: a name the exchange does not have, a quotation, two sentences.
    check = askcard._context_problem(['Priya Nair'], 'can you do the second one')
    assert check('Priya Nair asked Omar Diaz to book the hall on Saturday.', full)
    assert check('Priya Nair said "the second one" for the venue.', full)
    assert check('Priya Nair asked to book the hall. It is on Saturday.', full)
    assert check('Omar asked to book the hall on Saturday.', full)                  # not the sender


@pytest.mark.parametrize('point,dropped', [
    ('@bot reset it.', "You asked in Team Chat about Dana Lee's tracker password."),
    ('use a headless browser on the dev box', 'You said where to take the missing screenshot of the tracker fix.'),
])
def test_a_message_with_its_own_point_still_needs_it(point, dropped):
    full = f"In Team Chat:\nDana Lee: I am locked out of the tracker\nYou: {point}"
    assert askcard._point_words(point)
    assert askcard._context_problem([], point)(dropped, full)


@pytest.mark.parametrize('said', ['can you do the second one', 'do the other', 'same as last time', 'yes that one',
                                  'both'])
def test_words_that_only_point_back_are_not_demanded(said):
    assert askcard._point_words(said) == []
    # "no" is never a pointer: it is the point.
    assert 'no' in askcard._point_words('no, not that one')


# ---------------------------------------------------------------------------------------------
# the exchange is the piece of work the card is about, not the last six messages of the chat
# ---------------------------------------------------------------------------------------------

INVITE_SAYS = 'You said to invite Ben Shar and find Philip\'s email from the roster for the invite on the 19th.'


def invite_chat(m):
    """The owner's 19:25 card (names changed): three lines about something else, then the invite."""
    other = m.store.create_task('Which message he meant', [])['id']
    sent = say(m, 'owner', 'inbound', 'that you had just sent', T0 - 1260, task=other)
    say(m, 'owner', 'outbound', 'Got it, adding that.', T0 - 1200, task=None, reply_to=sent)
    say(m, 'owner', 'outbound', 'Which message of mine - the one about the tab, the one about the site, or something '
        'else?', T0 - 1190, task=None)                               # on no task: the record cannot place it
    invite = m.store.create_task('Calendar invite for the 19th', [])['id']
    first = say(m, 'owner', 'inbound', 'Send a calendar invite to Ben and Philip for the 19th', T0 - 60, task=None)
    ask_req(m, 'Send a calendar invite to Ben and Philip for the 19th', task=invite, inbound_id=first, at=T0 - 58)
    say(m, 'owner', 'outbound', 'What time on the 19th, and which Ben and Philip (their emails)?', T0 - 50,
        task=None, reply_to=first)
    answer = "Ben Shar. Find Philip's email from the roster"
    mid = say(m, 'owner', 'inbound', answer, T0, task=invite)
    return ask_req(m, answer, task=invite, inbound_id=mid)


def test_the_exchange_holds_only_the_piece_of_work_the_card_is_about(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    calls = model(monkeypatch, INVITE_SAYS)
    req = invite_chat(m)
    asyncio.run(m.send_approval_text(req))
    rest, more, _ = sent_card(sent)
    lines = [ln for ln in more.split('\n') if re.match(rf'(↩ |You: |{bot()}: )', ln)]
    assert [re.sub(r' · .*$', '', ln) for ln in lines] == [
        'You: Send a calendar invite to Ben and Philip for the 19th',
        f'{bot()}: What time on the 19th, and which Ben and Philip (their emails)?',
        "↩ Ben Shar. Find Philip's email from the roster"], more
    for other in ('that you had just sent', 'Got it, adding that.', 'the one about the tab'):
        assert other not in more and other not in calls[0][1]          # nor in what the sentence is written from
    assert 'Send a calendar invite to Ben and Philip' in calls[0][1]
    assert rest.rpartition('\n')[2].startswith('↩ ' + INVITE_SAYS.rstrip('.'))


def test_a_follow_up_keeps_its_tasks_earlier_messages_across_unrelated_ones(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    model(monkeypatch, None)
    venue = m.store.create_task('Offsite venue', [])['id']
    other = m.store.create_task('Board deck', [])['id']
    first = say(m, 'owner', 'inbound', 'Find a venue for the March offsite', T0 - 3600, task=venue)
    say(m, 'owner', 'outbound', 'Two options: the loft on Friday or the hall on Saturday.', T0 - 3540, task=None,
        reply_to=first)
    deck = say(m, 'owner', 'inbound', 'Move the board deck to Thursday', T0 - 1800, task=other)
    say(m, 'owner', 'outbound', 'Done, the board deck is on Thursday now.', T0 - 1790, task=None, reply_to=deck)
    say(m, 'owner', 'outbound', 'Want me to tell the board?', T0 - 1780, task=other)
    mid = say(m, 'owner', 'inbound', 'the hall please', T0, task=venue)
    req = ask_req(m, 'the hall please', task=venue, inbound_id=mid)
    asyncio.run(m.send_approval_text(req))
    _, more, _ = sent_card(sent)
    assert 'Find a venue for the March offsite' in more and 'the loft on Friday or the hall on Saturday' in more
    assert '↩ the hall please' in more
    assert 'board deck' not in more and 'tell the board' not in more


def test_a_single_self_contained_message_has_no_exchange(tmp_path, monkeypatch):
    m, sent = _telegram_owner(tmp_path)
    calls = model(monkeypatch, CONTEXT)
    mid = say(m, 'owner', 'inbound', 'use the other server', T0)
    req = ask_req(m, 'use the other server', inbound_id=mid)
    assert 'exchange' not in askcard.trigger(req, m)
    asyncio.run(m.send_approval_text(req))
    assert not any('leans on what came before' in c[0] for c in calls)
