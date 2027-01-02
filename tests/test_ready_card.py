"""Work first on arriving items, and the ready card (gate/arrive.py, gate/readycard.py).

The owner, 2026-12-17: "the reply should already be ready", and "instead of yes, no, edit, give like a list of
writes that i can approve, like send, draft, skip, edit". So an arriving item that earns a card is worked first,
and the one card he gets is the finished write with the ways it can leave as its buttons; nothing leaves before
his tap. Invented people, companies and example.com addresses only; nothing is sent anywhere."""
from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (alwaysrules, arrive, askcard, cardrules, cardspec, cardtemplates, mailquote, outcomes, prepare, readycard,
                                replydraft, settings, suggestions as sg)
from tests.arrive_shape import Model, answer, decision
from tests.test_arrive import KEY, MAIL, WORK, _body, _cards, _manager, _recorded, _run, _world  # noqa: F401
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_draft_button import held_reply  # noqa: F401
from tests.test_prepare import check, manager  # noqa: F401
from tests.test_referent import owner  # noqa: F401

SEND = 'mcp__example-google__send_gmail_message'
DRAFT = 'mcp__example-google__draft_gmail_message'
BODY = ('Hi Dana,\n\nThe tracker keeps each vendor as one row with a status column, so a rating fits as one more '
        'column. The one-page scope is attached.\n\nBest,\nSam')
HELD = {'user_google_email': 'sam@example.com', 'thread_id': 'thread-vendor-1', 'to': 'dana@example.com',
        'subject': 'Re: Vendor rating', 'body': BODY, 'attachments': ['/tmp/work/vendor-rating-scope.pdf']}
ITEM = {'key': 'example-google:msg-vendor-1', 'title': 'Vendor rating', 'detail': 'Dana Lee <dana@example.com>',
        'gist': 'Could we rate vendors in the tracker? A one-page scope would help.',
        'when': '2026-12-17T17:05:00+00:00', 'thread': 'thread-vendor-1'}
READY = {'header': 'Reply to Dana Lee about the vendor rating is ready', 'source': 'Dana Lee · email · 12:05 PM',
         'plan': ["Read Dana Lee's email of today in your work mailbox",
                  'Checked how vendors are stored in the tracker',
                  'Wrote the reply below with a one-page scope attached'],
         'options': ['send', 'draft']}
OFFER = sg.structured({'title': 'Reply to Dana Lee about the vendor rating',
                       'text': 'Dana asked for a vendor rating scope; I will write it and the reply.',
                       'task': 'Reply to Dana Lee with a one-page scope for the vendor rating.',
                       'why': 'Dana asked today', 'refs': [f"mail:{ITEM['key']}"],
                       'plan': ["Read Dana Lee's email of today",
                                'Write a one-page scope and the reply; you approve before it sends'],
                       'needs': 'yes', 'kind': 'reply',
                       'response': {'to': ['Dana Lee <dana@example.com>'], 'cc': [], 'subject': 'Re: Vendor rating',
                                    'body': BODY}})


@pytest.fixture(autouse=True)
def _work_first(_world, monkeypatch, tmp_path):
    """Work first at its default (on), over the offer tests' world this module borrows. The reply's attachment is a
    real file: a ready card that promises a file is never sent without it (readycard.missing_files)."""
    monkeypatch.delenv('ARRIVE_WORK_FIRST', raising=False)
    monkeypatch.setenv('BLATBOT_GENERATED_DIR', str(tmp_path / 'generated'))
    scope = tmp_path / 'work' / 'vendor-rating-scope.pdf'
    scope.parent.mkdir(parents=True, exist_ok=True)
    scope.write_bytes(b'%PDF-1.4 a one-page scope')
    monkeypatch.setitem(HELD, 'attachments', [str(scope)])
    settings.invalidate()


def ready_request(m, *, key=ITEM['key'], tool=SEND, args=None, ready=READY, offer=OFFER, finish=True):
    """A prepared ask made first for an arriving email (the mark), its card's fields declared with state_why,
    its write held by the hook, and the run finished: (the request, the card's text)."""
    # The response drafted with the decision, kept on the item (gate/replydraft.py): every email card shows one.
    item = {**ITEM, 'key': key, replydraft.ITEM_KEY: dict(OFFER['response'])}
    rows = sg._rows(m.store, 'SELECT id FROM tasks WHERE title=?', ('Prepared actions',))
    tid = rows[0]['id'] if rows else m.store.create_task('Prepared actions', [])['id']
    req, _ = m.store.create_prepared_request(
        source='mail', item=item, task=OFFER['task'], kind='reply',
        prompt=prepare.prompt_for('mail', item, OFFER['task'], kind='reply', ready=True),
        scopes=prepare.standing_scopes(), task_id=tid, limit=100,
        prepare_extra={'arrive': {'ref': f'mail:{key}', 'offer': dict(offer or {}), 'direct': True,
                                  'origin': {'kind': 'timer', 'timer_id': 7, 'source': 'mail'}}})
    m.store.set_state(req.id, 'running')
    if ready is not None:
        assert m.store.note_prepared_why(req.id, 'Dana asked today.', ready=ready)
    if tool:
        assert check(m, req, tool, dict(args or HELD))[0] == 'deny'
    if finish:
        asyncio.run(prepare.finish(m, m.store.get_request(req.id), {'ok': True}))
    text = m.send_to_approver.call_args.args[0] if m.send_to_approver.call_args else ''
    return m.store.get_request(req.id), text


def laid_out(m, req, where='telegram'):
    shown, markup, opened, _ = askcard.render_card('', req.id, where, req=req, manager=m)
    return telegram.visible(shown), [[b['text'] for b in row] for row in markup or []], markup, opened


# ---------------------------------------------------------------------------------------------
# (1) work first: the item is prepared whatever the model's flag says; no card when the work starts
# ---------------------------------------------------------------------------------------------

def test_the_setting_is_on_by_default():
    spec = next(k for k in settings.KNOBS if k['name'] == 'ARRIVE_WORK_FIRST')
    assert spec['kind'] == 'bool' and spec['default'] is True


def test_an_item_the_model_would_only_offer_is_worked_first_and_no_card_goes_out(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    model = Model(answer([decision(KEY, 'card', prepare=False, offer=WORK, todo='owner', direct=True)]))
    _run(m, [MAIL], model)
    rows = sg._rows(m.store, 'SELECT request_id FROM prepared_actions')
    assert len(rows) == 1
    m.execute.assert_awaited_once()                # the work runs now
    assert channel.sent == []                      # and nothing at all is sent when it starts
    req = m.store.get_request(rows[0]['request_id'])
    p = req.status['prepare']
    assert p['kind'] == 'reply'                    # mail that asks for work is answered by a reply carrying it
    assert p['arrive']['offer']['title'] == WORK['title'] and p['arrive']['direct'] is True
    assert p['arrive']['origin'] == {'kind': 'timer', 'timer_id': 7, 'source': 'mail'}
    assert 'he gets ONE card when you end' in req.prompt and 'deliver_result' in req.prompt
    assert _recorded(m)[sg.item_key('mail', MAIL)]['outcome'] == 'prepared'


def test_needs_words_gives_the_offer_card(tmp_path, monkeypatch):
    # A reply to an email is worked first even when it needs his words (its draft leaves one blank,
    # tests/test_reply_draft.py); work that is not a reply and needs his words still gives the offer card.
    m, channel = _manager(tmp_path, monkeypatch)
    chat = {'key': 'tg-team:-1001:56', 'title': 'Rosa Vance: can you pull the vendor list for me?'}
    offer = {**WORK, 'needs': 'words', 'rests_on': [f"telegram:{chat['key']}"], 'from': 'Rosa Vance',
             'response': None}
    _run(m, [chat], Model(answer([decision(chat['key'], 'card', offer=offer, direct=True, work=True, doable=True,
                                           kind='agent', task='Pull the vendor list')])), source='telegram')
    assert sg._rows(m.store, 'SELECT request_id FROM prepared_actions') == []
    m.execute.assert_not_called()
    assert len(_cards(channel)) == 1
    rec = _recorded(m)[sg.item_key('telegram', chat)]
    assert rec['outcome'] == 'card' and rec['decision']['not_prepared_first'] == 'its offer needs his words'


def test_work_without_an_agent_still_prepares_instead_of_asking_for_a_read(tmp_path, monkeypatch):
    # The offer has no outgoing write: lack of a separate worker never makes it an approval.
    m, channel = _manager(tmp_path, monkeypatch)
    chat = {'key': 'tg-team:-1001:55', 'title': 'Rosa Vance: can you pull the Q3 vendor list for me?'}
    offer = {**WORK, 'rests_on': [f"telegram:{chat['key']}"], 'from': 'Rosa Vance'}
    _run(m, [chat], Model(answer([decision(chat['key'], 'card', offer=offer, direct=True, work=True,
                                           doable=True, kind='agent', task='Pull the Q3 vendor list')])),
         source='telegram')
    assert len(sg._rows(m.store, 'SELECT request_id FROM prepared_actions')) == 1
    m.execute.assert_awaited_once()
    assert _cards(channel) == []


def test_over_the_hourly_limit_a_reply_still_carries_its_draft(tmp_path, monkeypatch):
    # A reply to an email has its own budget (PREPARE_REPLIES_PER_HOUR): the feeds' limit never stops it, and past its
    # own the card still carries the reply drafted with the decision (tests/test_reply_draft.py).
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv('PREPARE_PER_HOUR', '0')
    settings.invalidate()
    _run(m, [MAIL], Model(answer([decision(KEY, 'card', offer=WORK, direct=True)])))
    m.execute.assert_awaited_once()
    m2, channel2 = _manager(tmp_path / 'two', monkeypatch)
    monkeypatch.setenv('PREPARE_REPLIES_PER_HOUR', '0')
    settings.invalidate()
    _run(m2, [MAIL], Model(answer([decision(KEY, 'card', offer=WORK, direct=True)])))
    m2.execute.assert_not_called()
    assert len(_cards(channel2)) == 1
    assert _recorded(m2)[sg.item_key('mail', MAIL)]['outcome'] == 'card'


def test_with_the_setting_off_the_old_offer_card_comes_back(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv('ARRIVE_WORK_FIRST', '0')
    settings.invalidate()
    _run(m, [MAIL], Model(answer([decision(KEY, 'card', offer=WORK, direct=True)])))
    assert sg._rows(m.store, 'SELECT request_id FROM prepared_actions') == []
    m.execute.assert_not_called()
    cards_ = _cards(channel)
    assert len(cards_) == 1
    req = m.store.get_request(cards_[0][3]['ask_request_id'])
    assert req.state == 'suggested'                # the Yes / No offer, as before
    # And work the model chose to prepare carries no mark: today's held card.
    m2, _ = _manager(tmp_path / 'two', monkeypatch)
    _run(m2, [MAIL], Model(answer([decision(KEY, 'card', prepare=True, kind='reply', task='Reply to Dana',
                                            offer=WORK, direct=True)])))
    row = sg._rows(m2.store, 'SELECT request_id FROM prepared_actions')[0]
    assert 'arrive' not in m2.store.get_request(row['request_id']).status['prepare']


# ---------------------------------------------------------------------------------------------
# (2) no hard write in a prepared run
# ---------------------------------------------------------------------------------------------

def test_a_prepared_runs_send_is_held_never_run_and_no_rule_or_heads_up_gets_out(manager, monkeypatch):
    req, _ = ready_request(manager, tool='', finish=False)
    # An Always rule that would let this very call run in an ordinary prepared run.
    monkeypatch.setattr(alwaysrules, 'covers', lambda *a, **k: True)
    decision_, reason, _ = check(manager, req, SEND, HELD)
    assert decision_ == 'deny' and reason.startswith('Held for')
    held = manager.store.get_request(req.id).status['prepare']['held']
    assert held['tool'] == SEND and held['args'] == HELD and held['ready'] == READY
    for tool, args in (('mcp__example-crm__delete_record', {'id': 'r-1'}),
                       ('mcp__example-git__merge_pull_request', {'pr': 7})):
        assert check(manager, req, tool, args)[0] == 'deny'       # held too (or refused past the limit)
    # Nothing he is told while it works: no heads-up text to him.
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: {'owner': True, 'mode': 'imessage'})
    d, reason, _ = check(manager, req, outcomes.SEND_TOOL, {'to': 'owner', 'text': 'Working on it.'})
    assert d == 'deny' and 'one card when it ends' in reason
    manager.caller.perform.assert_not_awaited()
    # The rule never sends a held write of work done first either.
    assert manager._send_rule(manager.store.get_request(req.id), {
        'confirm': {'tool': SEND, 'args': HELD, 'prepared': True},
        'prepare': manager.store.get_request(req.id).status['prepare']}) is None


def test_an_ordinary_prepared_run_keeps_its_heads_up(manager, monkeypatch):
    from tests.test_prepare import make_request
    req, _ = make_request(manager)
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: {'owner': True, 'mode': 'imessage'})
    assert check(manager, req, outcomes.SEND_TOOL, {'to': 'owner', 'text': 'Heads up.'})[0] == 'allow'


# ---------------------------------------------------------------------------------------------
# (3, 4) the ready card: its order, its buttons
# ---------------------------------------------------------------------------------------------

def test_the_ready_card_for_an_email_reply(held_reply):
    m = held_reply
    req, text = ready_request(m)
    assert req.state == 'pending' and m.send_to_approver.await_count == 1
    shown, labels, markup, opened = laid_out(m, req)
    assert labels == [['Send', 'Draft'], ['Edit', 'Skip']]
    assert [b['callback_data'] for row in markup for b in row] == [f'ask:{req.id}:{c}' for c in ('yes', 'draft', 'edit', 'no')]
    lines = shown.split('\n')
    head = cardtemplates.task_header(READY['header'])
    assert lines[0] == head == 'Suggested task: Reply to Dana Lee about the vendor rating'
    # A card about an email (gate/cardspec.py): header, source line, the original (here not read: one line says so),
    # the reply I would send labelled and laid out like an email. The plan stays in the record, not on the card at
    # rest. No paperclip line: the file goes as a document.
    order = [shown.index(x) for x in (head, '↩ Dana Lee · email · 12:05 PM', 'I would reply\n',
                                       'To: Dana Lee', 'Message:', 'Hi Dana,', 'Could not be shown: the original email')]
    assert order == sorted(order) and '📎' not in shown and 'What I did' not in shown
    assert BODY in shown and '/work/' not in shown and 'thread-vendor-1' not in shown
    # The text he would get on a channel with no buttons: the same parts, in the same order.
    plain = telegram.visible(askcard.render_card('', req.id, 'imessage', req=req, manager=m)[0])
    assert plain.split('\n')[0] == head and BODY in plain
    # It passes the header rule and the plan rule.
    assert cardrules.header_problem(lines[0]) == ''
    assert cardrules.plan_problems(READY['plan'], title=READY['header']) == []
    # No "Yes", "No" or "Started" anywhere on it.
    assert not {'Yes', 'No', 'Approve', 'Run'} & {b for row in labels for b in row}


def test_a_long_reply_is_whole_and_its_card_goes_on_over_messages(held_reply):
    m = held_reply
    # Too long for one message: word for word over several (cardspec.continued), its buttons under the last.
    long_body = 'Hi Dana,\n\n' + '\n\n'.join(' '.join(['The tracker keeps each vendor as one row with a status column.'] * 6)
                                             for _ in range(12)) + '\n\nBest,\nSam'
    req, _ = ready_request(m, args={**HELD, 'body': long_body})
    text, markup, _opened, follow = askcard.render_card('', req.id, 'telegram', req=req, manager=m)
    labels = [[b['text'] for b in row] for row in markup]
    assert labels == [['Send', 'Draft'], ['Edit', 'Skip']]
    assert sum(len(r) for r in labels) <= readycard.MAX_BUTTONS
    body = telegram.visible(text).split('Subject: Re: Vendor rating\n\nMessage:\n', 1)[1]
    assert not follow and ' '.join(body.split()).startswith(' '.join(long_body.split())) and '…' not in body
    assert len(cardspec.continued(text)) > 1


def test_the_ready_card_for_a_code_change(manager):
    tool = 'mcp__example-git__create_pull_request'
    args = {'repo': 'acme/tracker', 'title': 'Add a vendor rating column', 'head': 'feat/vendor-rating',
            'body': 'Adds a rating column to the vendors table and shows it on the vendor page.'}
    ready = {'header': 'Vendor rating column for the tracker is ready', 'source': 'Dana Lee · email · 12:05 PM',
             'plan': ['Read Dana Lee\'s email of today about vendor ratings',
                      'Added a rating column to the vendors table on a new branch',
                      'Wrote the pull request below for that branch'],
             'options': ['open_pr', 'merge']}
    reply, _ = ready_request(manager, tool=tool, args=args, ready=ready)
    from tests.test_card_spec import work_of
    req = work_of(manager, reply)          # the code change has a card of its own, beside the reply's
    shown, labels, markup, _ = laid_out(manager, req)
    # Merge was declared, but the held call opens a pull request: Merge is dropped, never invented.
    assert labels == [['Open PR', 'Edit', 'Skip']]
    assert shown.split('\n')[0].startswith('Suggested task: ') and not cardrules.header_problem(shown.split('\n')[0])
    # The work an email asks for has a card of its own (gate/cardspec.py): the one write, under its own phrase, and no
    # reply; the plan stays in the record.
    blocks = cardspec.blocks_of(shown)
    assert len(blocks) == 1 and not blocks[0][2] and 'What I did' not in shown
    assert readycard.options_for(req) == ['open_pr']


def test_an_option_the_connections_cannot_carry_out_is_dropped(held_reply, monkeypatch):
    m = held_reply
    req, _ = ready_request(m, ready={**READY, 'options': ['send', 'draft', 'post', 'merge']})
    assert readycard.options_for(req) == ['send', 'draft']
    # No exact draft can be made on this connection: Draft goes too.
    monkeypatch.setattr(askcard, 'offers_draft', lambda req: False)
    assert readycard.options_for(req) == ['send']
    assert laid_out(m, req)[1] == [['Send', 'Edit', 'Skip']]


def test_an_option_list_the_run_did_not_declare_is_what_the_call_itself_can_do(held_reply):
    m = held_reply
    req, _ = ready_request(m, ready=None)
    shown, labels, _, _ = laid_out(m, req)
    assert labels == [['Send', 'Draft'], ['Edit', 'Skip']]
    # Made by code, the header and the plan still keep the card rules.
    head = shown.split('\n')[0]
    assert cardrules.header_problem(head) == '' and head.startswith('Suggested task: ')
    plan = readycard.fields(m.store.get_request(req.id))['plan']        # in the record, not on the card at rest
    assert plan[0].startswith('Read Dana Lee') and plan[1].startswith('Wrote the ')
    assert '1. Read Dana Lee' not in shown


def test_state_why_refuses_card_fields_that_break_the_rules(manager):
    from inkbox_claude.gate import hosttools
    req, _ = ready_request(manager, tool='', ready=None, finish=False)
    got, problems = hosttools.ready_inputs({'why': 'x', 'header': 'Vendors', 'source': 'Dana',
                                            'plan': ['Handle it'], 'options': ['send', 'fax']}, req)
    assert got is None
    text = '; '.join(problems)
    assert 'header is' in text and 'source must' in text and 'plan must have' in text and 'options must' in text
    got, problems = hosttools.ready_inputs({'why': 'x', **READY}, req)
    assert problems == [] and got == READY


def test_a_result_with_no_outgoing_write_is_one_card_with_no_buttons(manager):
    from inkbox_claude.gate import hosttools
    req, _ = ready_request(manager, tool='', ready=None, finish=False)
    result = {'header': 'Prep for your call with Dana Lee is ready', 'source': 'Dana Lee · email · 12:05 PM',
              'plan': ['Read your last five emails with Dana Lee', 'Wrote a one-page prep with three questions'],
              'result': 'Dana runs vendor reviews. Ask about the rating scale, the owners and the due date.'}
    got, problems = hosttools.result_inputs(result, req)
    assert problems == [] and manager.store.note_prepared_result(req.id, got)
    asyncio.run(prepare.finish(manager, manager.store.get_request(req.id), {'ok': True}))
    assert manager.send_to_approver.await_count == 1
    call = manager.send_to_approver.call_args
    text = telegram.visible(call.args[0])
    assert text.split('\n')[0] == result['header'] and all(f'\u2022 {x}' in text for x in result['result'].split('. ', 1))
    assert text.index('↩ Dana Lee') < text.index('What I did\n1. Read your last') < text.index('Dana runs vendor')
    assert 'ask' not in call.kwargs and 'buttons' not in call.kwargs
    assert manager.store.get_request(req.id).state == 'done'


# ---------------------------------------------------------------------------------------------
# (1) a failed preparation gives the offer card, saying so
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('ending', [{'ok': False, 'error': 'timed out'}, {'ok': True}])
def test_a_failed_or_empty_preparation_gives_the_draft_card_with_one_line(manager, monkeypatch, ending):
    # Work about an email that could not be prepared never falls back to an offer without its reply: its one card is
    # the draft card, its draft the response kept with the decision, saying the records were not checked.
    monkeypatch.setenv('GATE_SUGGESTIONS', '1')
    settings.invalidate()
    req, _ = ready_request(manager, tool='', ready=None, finish=False)
    asyncio.run(prepare.finish(manager, manager.store.get_request(req.id), ending))
    assert manager.send_to_approver.await_count == 1             # one card: the draft card
    assert sg._rows(manager.store, 'SELECT id, text FROM suggestions') == []
    text = telegram.visible(manager.send_to_approver.call_args.args[0])
    assert 'one row with a status column' in text and replydraft.NOT_CHECKED in text and 'timed out' not in text
    fresh = manager.store.get_request(req.id)
    assert fresh.state == 'pending' and fresh.status['prepare']['arrive']['fallback'] == req.id
    # Once: the same ending again sends nothing more.
    asyncio.run(readycard.fallback_offer(manager, req, 'again'))
    assert manager.send_to_approver.await_count == 1


def test_a_write_that_fails_the_check_twice_gives_the_draft_card(manager, monkeypatch):
    monkeypatch.setenv('GATE_SUGGESTIONS', '1')
    settings.invalidate()
    monkeypatch.setattr(prepare, 'check', AsyncMock(return_value={'ok': False, 'why': 'it only promises'}))
    monkeypatch.setattr(prepare, '_reprepare',
                        lambda mgr, req, status, **k: mgr.store.set_state(req.id, 'running', status=status))
    req, _ = ready_request(manager, finish=False)
    asyncio.run(prepare.finish(manager, manager.store.get_request(req.id), {'ok': True}))   # prepared once more
    manager.send_to_approver.assert_not_awaited()
    fresh = manager.store.get_request(req.id)
    fresh.status['prepare']['held'] = {'tool': SEND, 'args': HELD}
    manager.store.set_state(req.id, 'running', status=fresh.status)
    asyncio.run(prepare.finish(manager, manager.store.get_request(req.id), {'ok': True}))
    assert manager.send_to_approver.await_count == 1             # the draft card, with the run's own reply
    assert sg._rows(manager.store, 'SELECT id FROM suggestions') == []
    shown = telegram.visible(manager.send_to_approver.call_args.args[0])
    # A failed check never throws the run's reply away: it is the draft, and one line says what was not verified.
    assert replydraft.UNVERIFIED.format(why='it only promises') in shown
    assert 'The tracker keeps each vendor as one row' in shown and replydraft.NOT_CHECKED not in shown
    manager.caller.perform.assert_not_awaited()


# ---------------------------------------------------------------------------------------------
# (5) each tap does exactly what it says
# ---------------------------------------------------------------------------------------------

def _deliver(m, req, msg_id='55', sent_at=None):
    text = askcard.render_card('', req.id, 'telegram', req=req, manager=m)[0]
    deliver_card(m, req.id, text, msg_id=msg_id)
    if sent_at is not None:
        sg._write(m.store, 'UPDATE outbox SET sent_at=? WHERE id=?', (sent_at, m.store.newest_card(req.id)['id']))
    return text


def _tap(m, req, choice, text):
    return asyncio.run(askcard.tap(m, tap_of(req.id, choice, text=text)))


def _taps(m, req):
    return [t['option'] for t in m.store.get_request(req.id).status.get(readycard.TAPS) or []]


def test_send_carries_out_exactly_the_stored_write_and_says_so(held_reply):
    m = held_reply
    req, _ = ready_request(m)
    text = _deliver(m, req)
    out = _tap(m, req, 'yes', text)
    assert out['result'] == 'approved' and out['option'] == 'send'
    m.caller.perform.assert_awaited_once_with(SEND, HELD)       # exactly the held call, from the stored write
    assert m.store.get_request(req.id).state == 'done'
    assert m.calls['answers'][-1] == 'Sent to Dana Lee from your Example email.'   # the recipient and the mailbox
    assert _taps(m, req) == ['send']


def test_draft_saves_a_draft_and_sends_nothing(held_reply):
    m = held_reply
    req, _ = ready_request(m)
    text = _deliver(m, req)
    assert _tap(m, req, 'draft', text)['result'] == 'drafted'
    m.caller.perform.assert_not_awaited()
    assert len(m.referent_mail.made) == 1 and m.referent_mail.made[0][0] == DRAFT
    assert m.referent_mail.made[0][1]['body'] == BODY and m.referent_mail.made[0][1]['to'] == HELD['to']
    assert m.store.get_request(req.id).state == 'drafted'
    assert _taps(m, req) == ['draft']


def test_skip_sends_nothing_and_keeps_the_records(held_reply):
    m = held_reply
    req, _ = ready_request(m)
    text = _deliver(m, req)
    out = _tap(m, req, 'no', text)
    assert out['result'] == 'rejected'
    m.caller.perform.assert_not_awaited()
    assert m.referent_mail.made == []
    assert m.calls['answers'][-1] == 'Skipped.'
    assert m.calls['edits'][-1][2].endswith('Skipped.')
    assert _taps(m, req) == ['skip']
    assert sg._rows(m.store, 'SELECT outcome FROM prepared_actions WHERE request_id=?', (req.id,))[0]['outcome'] \
        in ('declined', 'skipped', 'rejected')


def test_edit_asks_for_the_change_and_the_card_comes_again_with_the_same_buttons(held_reply):
    m = held_reply
    req, _ = ready_request(m)
    text = _deliver(m, req)
    assert _tap(m, req, 'edit', text)['result'] == 'editing'
    assert _taps(m, req) == ['edit']
    # His change re-prepares the same ask; the new held call comes back as the same card with the new words.
    fresh = m.store.get_request(req.id)
    p = dict(fresh.status['prepare'])
    p['held'] = {'tool': SEND, 'args': {**HELD, 'body': 'Hi Dana,\n\nShorter now.\n\nBest,\nSam'}}
    status = {**fresh.status, 'prepare': p}
    status.pop('confirm', None)
    m.store.set_state(req.id, 'running', status=status)
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {'ok': True}))
    again = m.store.get_request(req.id)
    shown, labels, _, _ = laid_out(m, again)
    assert 'Shorter now.' in shown and shown.split('\n')[0] == cardtemplates.task_header(READY['header'])
    assert labels == [['Send', 'Draft'], ['Edit', 'Skip']]


# ---------------------------------------------------------------------------------------------
# (6) staleness and expiry
# ---------------------------------------------------------------------------------------------

def _thread(*messages):
    return '\n---\n\n'.join(f'Message ID: {mid}\nFrom: {who}\nDate: Thu, 17 Dec 2026 12:00:00 -0500\n'
                            f'Subject: Vendor rating\n\n--- BODY ---\n{body}' for mid, who, body in messages)


@pytest.fixture
def thread_reads(monkeypatch):
    reads = []
    state = {'text': _thread(('msg-vendor-1', 'Dana Lee <dana@example.com>', 'Could we rate vendors?'))}

    async def read(tool, args):
        reads.append((tool, dict(args)))
        return state['text']
    monkeypatch.setattr(mailquote, '_read', read)
    monkeypatch.setattr(mailquote, 'message_ref', lambda item: ('example-google', 'sam@example.com', 'msg-vendor-1'))
    return reads, state


@pytest.mark.parametrize('newer, line', [
    (('msg-vendor-2', 'Dana Lee <dana@example.com>', 'Never mind, we decided.'),
     'A newer message from Dana Lee arrived in this thread. Nothing was sent.'),
    (('msg-vendor-2', 'Sam Ortiz <sam@example.com>', 'Done already.'),
     'You already replied in this thread. Nothing was sent.')])
def test_an_old_email_card_checks_its_thread_and_does_not_send_when_it_changed(held_reply, monkeypatch,
                                                                                 thread_reads, newer, line):
    m = held_reply
    reads, state = thread_reads
    req, _ = ready_request(m)
    text = _deliver(m, req, sent_at=time.time() - 2 * 3600)
    state['text'] = _thread(('msg-vendor-1', 'Dana Lee <dana@example.com>', 'Could we rate vendors?'), newer)
    rerendered = []
    monkeypatch.setattr(askcard, 'rerender', AsyncMock(side_effect=lambda mgr, rid: rerendered.append(rid)))
    out = _tap(m, req, 'yes', text)
    assert out['result'] == 'changed' and out['line'] == line
    threads = [r for r in reads if r[0].endswith('get_gmail_thread_content')]
    assert len(threads) == 1 and threads[0][1]['thread_id'] == 'thread-vendor-1'  # one read
    m.caller.perform.assert_not_awaited()                                          # not sent
    assert m.store.get_request(req.id).state == 'pending'
    assert rerendered == [req.id]                                                   # the card comes again
    shown, labels, _, _ = laid_out(m, m.store.get_request(req.id))
    assert line in shown and labels == [['Send', 'Draft'], ['Edit', 'Skip']]
    # Having been shown what changed, his next tap sends it.
    assert _tap(m, req, 'yes', text)['result'] == 'approved'
    m.caller.perform.assert_awaited_once_with(SEND, HELD)


def test_an_old_email_card_with_nothing_new_in_its_thread_sends(held_reply, thread_reads):
    m = held_reply
    reads, _ = thread_reads
    req, _ = ready_request(m)
    text = _deliver(m, req, sent_at=time.time() - 2 * 3600)
    assert _tap(m, req, 'yes', text)['result'] == 'approved'
    assert len([r for r in reads if r[0].endswith('get_gmail_thread_content')]) == 1
    m.caller.perform.assert_awaited_once_with(SEND, HELD)


def test_a_fresh_email_card_is_not_checked(held_reply, thread_reads):
    m = held_reply
    reads, _ = thread_reads
    req, _ = ready_request(m)
    text = _deliver(m, req)
    assert _tap(m, req, 'yes', text)['result'] == 'approved'
    assert [r for r in reads if r[0].endswith('get_gmail_thread_content')] == []


def test_an_unanswered_ready_card_lapses_as_before(manager, monkeypatch):
    req, _ = ready_request(manager)
    expire = time.time() - (float(settings.get('PREPARE_EXPIRE_HOURS')) + 1) * 3600
    sg._write(manager.store, 'UPDATE requests SET created_at=?, updated_at=? WHERE id=?', (expire, expire, req.id))
    manager.card_outcome = AsyncMock()
    manager.family_moved = AsyncMock()
    asyncio.run(manager._expire_pending())
    assert manager.store.get_request(req.id).state in ('expired', 'lapsed')
    assert sg._rows(manager.store, 'SELECT outcome FROM prepared_actions WHERE request_id=?',
                    (req.id,))[0]['outcome'] == 'lapsed'
    manager.caller.perform.assert_not_awaited()


# ---------------------------------------------------------------------------------------------
# a result card always fits one message
# ---------------------------------------------------------------------------------------------
# The miss: work done first for a meeting note produced a two-part write-up of about 5,500 characters. The
# result card carried all of it, came to 6,500 characters, the channel refused the whole message ("message is
# too long") and the card went out on the fallback channel as one block, with tags from a source showing.

def _long_result():
    paragraphs = [f"Part {n}. " + "This paragraph explains one point of the write-up in plain words. " * 6
                  for n in range(1, 16)]
    paragraphs[9] = "Transfers up to <b>EUR 100,000</b> need no filing.<br>After <i>Oct 1</i> the rule changes."
    return "\n\n".join(paragraphs)


def test_a_long_result_is_whole_over_several_messages(manager, monkeypatch, tmp_path):
    from inkbox_claude.gate import askcard, hosttools, readycard
    monkeypatch.setenv('BLATBOT_GENERATED_DIR', str(tmp_path))
    words = _long_result()
    assert len(words) > 5000
    req, _ = ready_request(manager, tool='', ready=None, finish=False)
    result = {'header': 'Summary and filing research for the supplier deal are ready',
              'source': 'Your meeting note · 11:11 PM',
              'plan': ['Read the full meeting note', 'Wrote the summary', 'Researched the filing rules'],
              'result': 'The summary is ready.', 'write_up': words}
    got, problems = hosttools.result_inputs(result, req)
    assert problems == [] and manager.store.note_prepared_result(req.id, got)
    asyncio.run(prepare.finish(manager, manager.store.get_request(req.id), {'ok': True}))
    calls = manager.send_to_approver.call_args_list
    sent = calls[0].args[0]
    text = telegram.visible(sent)
    # given to the one send path whole, which sends it as messages the channel takes, in order (cardspec.continued)
    assert len(calls) == 1
    parts = [telegram.visible(p) for p in cardspec.continued(sent)]
    assert len(parts) > 1 and all(telegram._u16(p) <= askcard.CARD_ROOM for p in parts)
    # header first, the opening of the result, then what was done and the files
    assert text.split('\n')[0] == result['header']
    assert text.index('What I did\n1. Read the full meeting note') < text.index('Part 1.') and '…' not in text
    # every part of the result, as words (no tags), never as a file
    whole = '\n\n'.join(parts)
    assert all(f'Part {n}.' in whole for n in range(1, 16) if n != 10) and 'EUR 100,000' in whole and '<b>' not in whole and '<br>' not in whole
    assert all(not c.kwargs.get('files') for c in calls) and not list(tmp_path.rglob('*.txt'))
    assert 'need no filing.' in whole and 'After Oct 1 the rule changes.' in whole


def test_a_short_result_is_still_shown_whole_with_no_extra_file(manager, monkeypatch, tmp_path):
    from inkbox_claude.gate import hosttools, readycard
    monkeypatch.setenv('BLATBOT_GENERATED_DIR', str(tmp_path))
    req, _ = ready_request(manager, tool='', ready=None, finish=False)
    result = {'header': 'Prep for your call with Dana Lee is ready', 'source': 'Dana Lee · email · 12:05 PM',
              'plan': ['Read your last five emails with Dana Lee', 'Wrote a one-page prep with three questions'],
              'result': 'Dana runs <b>vendor</b> reviews. Ask about the rating scale.'}
    got, problems = hosttools.result_inputs(result, req)
    assert problems == [] and manager.store.note_prepared_result(req.id, got)
    asyncio.run(prepare.finish(manager, manager.store.get_request(req.id), {'ok': True}))
    text = telegram.visible(manager.send_to_approver.call_args.args[0])
    assert '\u2022 Dana runs vendor reviews.\n\u2022 Ask about the rating scale.' in text and '<b>' not in text
    assert '…' not in text and manager.send_to_approver.await_count == 1
    assert not list(tmp_path.rglob('*.txt'))


def lookup_request(m):
    item = {'key': 'chat:lookup', 'title': 'Find the vendor review notes',
            'sender_name': 'Dana Lee', 'gist': 'Can you find what was said about vendor reviews?'}
    offer = {'title': item['title'], 'task': 'Find the vendor review notes and report to the owner.',
             'kind': 'info', 'writes': [], 'text': 'Find the notes.'}
    tid = m.store.create_task('Prepared actions', [])['id']
    req, _ = m.store.create_prepared_request(
        source='chat', item=item, task=offer['task'], kind='other', prompt='Find the notes.',
        scopes=[], task_id=tid, limit=100,
        prepare_extra={'arrive': {'ref': 'chat:lookup', 'offer': offer},
                       'original': {'kind': 'original', 'text': item['gist']}})
    m.store.set_state(req.id, 'running')
    sg._ensure(m.store)
    sg._write(m.store, 'INSERT INTO suggestion_items(key, source, outcome, considered_at) VALUES(?,?,?,?)',
              ('chat:lookup', 'chat', 'prepared', time.time()))
    return m.store.get_request(req.id)


@pytest.mark.parametrize('reason', ['', 'nothing new to report', 'Nothing new to report.'])
def test_quiet_lookup_with_default_reason_sends_nothing(manager, monkeypatch, reason):
    offer = AsyncMock()
    monkeypatch.setattr(sg, '_deliver', offer)
    req = lookup_request(manager)
    asyncio.run(prepare.finish(manager, req, {'ok': True, 'quiet_reason': reason}))
    manager.send_to_approver.assert_not_called()
    offer.assert_not_called()
    row = sg._rows(manager.store, 'SELECT outcome, why FROM suggestion_items WHERE key=?', ('chat:lookup',))[0]
    assert row['outcome'] == 'nothing' and row['why'] == (reason or 'nothing new to report')


def test_quiet_lookup_delivers_its_closing_words_as_result(manager, monkeypatch):
    offer = AsyncMock()
    monkeypatch.setattr(sg, '_deliver', offer)
    req = lookup_request(manager)
    reason = 'I searched the meeting notes and chat history. No vendor review notes were found. The archive was unavailable.'
    asyncio.run(prepare.finish(manager, req, {'ok': True, 'quiet_reason': reason}))
    call = manager.send_to_approver.call_args
    shown = telegram.visible(call.args[0])
    assert shown.splitlines()[0] == 'Find the vendor review notes'
    assert all(x in shown for x in ('\u2022 I searched the meeting notes and chat history.', '\u2022 No vendor review notes were found.',
                                    '\u2022 The archive was unavailable.')) and 'Suggested task:' not in shown
    assert 'Dana Lee' in shown and 'Can you find what was said' in shown
    assert not call.kwargs.get('buttons') and 'ask' not in call.kwargs
    offer.assert_not_called()
    assert sg._rows(manager.store, 'SELECT outcome FROM suggestion_items WHERE key=?', ('chat:lookup',))[0]['outcome'] == 'result'


@pytest.mark.asyncio
async def test_failed_chat_work_retries_once_then_not_done(manager, monkeypatch):
    from inkbox_claude.gate import notdone
    offer = AsyncMock()
    notice = AsyncMock(return_value=True)
    manager.execute = AsyncMock()
    monkeypatch.setattr(sg, '_deliver', offer)
    monkeypatch.setattr(notdone, 'send', notice)
    req = lookup_request(manager)
    ending = {'ok': False, 'error': 'timed out', 'quiet_reason': 'The archive could not be reached.'}
    await prepare.finish(manager, req, ending)
    await asyncio.sleep(0)
    manager.execute.assert_awaited_once()
    assert manager.store.get_request(req.id).status['prepare']['arrive']['retried'] is True
    notice.assert_not_called()
    await prepare.finish(manager, manager.store.get_request(req.id), ending)
    manager.execute.assert_awaited_once()
    notice.assert_awaited_once()
    await readycard.fallback_offer(manager, manager.store.get_request(req.id), 'the run failed')
    notice.assert_awaited_once()
    offer.assert_not_called()


def test_a_write_that_could_not_be_prepared_is_still_asked_for_with_its_own_button(manager, monkeypatch):
    # Work that ends in a write leaving his workspace, whose write could not be prepared: its offer still goes out,
    # with that write's own action. Only work with no outgoing write is delivered as a result instead.
    from inkbox_claude.gate import blockedwrites, writekinds
    offer = AsyncMock(return_value=[77])
    monkeypatch.setattr(sg, '_deliver', offer)
    monkeypatch.setattr(sg, 'enabled', lambda: True)
    monkeypatch.setattr(blockedwrites, 'fallback_why',
                        lambda req: 'its change was not prepared, the tool is outside its access: a post')
    req = lookup_request(manager)
    p = dict(req.status['prepare'])
    p['arrive'] = {**p['arrive'], 'offer': {**p['arrive']['offer'], 'kind': 'work', 'writes': ['post']}}
    manager.store.put_status(req.id, 'prepare', p)
    asyncio.run(prepare.finish(manager, manager.store.get_request(req.id),
                               {'ok': True, 'quiet_reason': 'The post could not be prepared.'}))
    offer.assert_awaited_once()
    sent = offer.call_args.args[2][0]
    assert [b['text'] for b in writekinds.record_buttons(sent, 7)] == ['Post']
    manager.send_to_approver.assert_not_called()
    row = sg._rows(manager.store, 'SELECT outcome FROM suggestion_items WHERE key=?', ('chat:lookup',))[0]
    assert row['outcome'] == 'card'


def test_no_write_offer_starts_work_instead_of_sending_a_card(manager, monkeypatch):
    from inkbox_claude.gate import originals
    manager.execute = AsyncMock()
    monkeypatch.setattr(originals, 'read', AsyncMock(return_value={'kind': 'original', 'text': 'Find the notes.'}))
    item = {'title': 'Find the vendor review notes', 'text': 'Find the notes.',
            'task': 'Look in the meeting notes and report to the owner.', 'kind': 'info', 'writes': [],
            'needs': 'yes', 'plan': ['Search the meeting notes', 'Report what was found']}
    ids = asyncio.run(sg._deliver(manager, 'lookup-test', [item]))
    manager.execute.assert_awaited_once()
    manager.send_to_approver.assert_not_called()
    assert ids == [manager.execute.call_args.args[0].id]
    req = manager.store.get_request(ids[0])
    assert req.status['prepare']['arrive']['offer']['title'] == item['title']
    assert 'deliver_result' in req.prompt


def test_no_write_offer_start_failure_sends_notice_not_a_card(manager, monkeypatch):
    from inkbox_claude.gate import notdone
    notice = AsyncMock(return_value=True)
    monkeypatch.setattr(notdone, 'send', notice)
    monkeypatch.setattr(prepare, 'handle', AsyncMock(side_effect=RuntimeError('unavailable')))
    item = {'title': 'Find the vendor review notes', 'text': 'Find the notes.',
            'task': 'Look in the meeting notes and report to the owner.', 'kind': 'info', 'writes': [], 'why': 'The owner needs the notes.', 'refs': []}
    assert asyncio.run(sg._deliver(manager, 'lookup-test', [item])) == []
    notice.assert_awaited_once()
    manager.send_to_approver.assert_not_called()


@pytest.mark.parametrize('classification,expected', [('write', 'allow'), ('hard_write', 'deny')])
def test_internal_file_is_prepared_but_external_storage_is_held(manager, monkeypatch, classification, expected):
    from inkbox_claude.gate import toolclass
    tool = 'mcp__example-files__save_document'
    monkeypatch.setattr(toolclass, '_seeded_stand_in', lambda name: {
        'tool': name, 'cls': classification, 'kind': 'own' if classification == 'write' else 'hard',
        'rules': [], 'sure': True} if name == tool else None)
    toolclass.invalidate()
    req = lookup_request(manager)
    assert check(manager, req, tool, {'title': 'Vendor review notes', 'text': 'No notes found.'})[0] == expected
    fresh = manager.store.get_request(req.id)
    assert bool(fresh.status['prepare'].get('held')) == (classification == 'hard_write')
    toolclass.invalidate()
