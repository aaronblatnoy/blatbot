"""An email goes out only when the owner pressed Send on the card that shows that exact email (gate/sendpress.py).

The owner, 2026-12-18, giving the assistant send permission on one of his mailboxes: "dont send without my approval
ever", "like i have to hit the button", "and this needs to be like enforced in code". Then, about the card he got for
the assistant cancelling its own follow-up: "why are my only options delete edit skip hide"; and on drafts: "[it]
should have drafting permissions".

Made-up people, mailboxes and addresses only; nothing is sent anywhere and no model is called."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (alwaysrules, askcard, callclass, carry, executor as gate_executor, heldcall, hosttools,
                                jevagent, permhook, referent, sendpress, writekinds)
from inkbox_claude.gate.executor import Executor
from inkbox_claude.gate.manager import OWNER_THREAD
from tests.test_askcard import OWNER_TG, STRANGER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_prepare import manager  # noqa: F401

GMAIL = 'mcp__example-google__send_gmail_message'
DRAFT = 'mcp__example-google__draft_gmail_message'
DELETE_DRAFT = 'mcp__example-crm__crm_delete_email_draft'
SEND_DRAFT = 'mcp__example-mail__send_draft'
OWN_MAIL = 'mcp__inkbox__inkbox_send_email'
CANCEL = 'mcp__host__cancel_followup'
DANA = 'Dana Lee <dana.lee@example.com>'
OWNER_MAIL = 'owner@example.org'
EMAIL = {'user_google_email': OWNER_MAIL, 'to': DANA, 'subject': 'Venue walkthrough',
         'body': 'Hi Dana,\n\nThursday at ten works. I will bring the floor plan.\n\nBest,'}


def owner_handle(handle, protected=()):
    return str(handle).strip().lower() in (OWNER_MAIL, f'tg:{OWNER_TG}', 'owner')


def make_req(m, *, chat=OWNER_THREAD, sender=f'telegram:{OWNER_TG}', state='pending', **status):
    req, _ = m.store.create_request_once(
        chat_id=chat, sender=sender, sender_name='Owner', mode='telegram', subject='', original_message='Reply to Dana',
        summary='Reply to Dana about the walkthrough', scopes=['example_google_write'], prompt='Reply to Dana',
        state=state, task_id=m.store.create_task('Reply to Dana', [])['id'], bypass_dedupe=True)
    if status:
        m.store.set_state(req.id, state, status=status)
    return m.store.get_request(req.id)


def held_send(m, tool=GMAIL, args=None, **extra):
    args = dict(args if args is not None else EMAIL)
    status = {'confirm': {'tool': tool, 'args': args, 'about': [DANA], 'kind': 'send'},
              'deferred': {'id': 'tu-send-1', 'name': tool, 'input': args, 'kind': 'send', 'session_id': ''}, **extra}
    return make_req(m, **status)


@pytest.fixture
def m(cards, monkeypatch):  # noqa: F811
    cards.execute = AsyncMock(return_value=None)
    cards._asked_by_owner = lambda req: str(getattr(req, 'sender', '')) == f'telegram:{OWNER_TG}'
    cards.approver_telegram_id = OWNER_TG

    async def edit_message(chat_id, message_id, text, **kw):
        cards.calls['edits'].append((str(chat_id), str(message_id), text))
    monkeypatch.setattr(telegram, 'edit_message', edit_message)
    monkeypatch.setattr(askcard, 'held_card', AsyncMock(return_value='Reply to Dana Lee\n\nThursday at ten works.'))
    return cards


def decide(req, tool, args, *, m=None, from_owner=True, confirm_sends=True):
    return permhook.decide(req, tool, args, {tool}, from_owner=from_owner, protected=[], manager=m,
                           confirm_sends=confirm_sends, owner_handle=owner_handle)


def resumed(m, req):
    return (m.store.get_request(req.id).status or {}).get('deferred_decision')


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


def tap(m, req, choice='yes', **kw):
    text = 'Reply to Dana Lee\n\nThursday at ten works.'
    deliver_card(m, req.id, text, msg_id=kw.pop('msg_id', '55'))

    async def go():
        out = await askcard.tap(m, tap_of(req.id, choice, text=text, **kw))
        await settle()
        return out
    return asyncio.run(go())


# ---------------------------------------------------------------------------------------------
# which calls are email sends
# ---------------------------------------------------------------------------------------------

def test_what_an_email_send_is():
    for tool, args in [(GMAIL, EMAIL), ('mcp__other-google__send_gmail_message', {}),
                       ('mcp__example-google__reply_gmail_message', {}), ('mcp__example-crm__crm_send_email', {}),
                       ('mcp__example-crm__queue_party_email', {}), ('mcp__sales__apollo_emailer_messages_send_now', {}),
                       ('mcp__example-crm__mail_action', {'action': 'reply'}), (SEND_DRAFT, {'draft_id': 'r-1'}),
                       ('mcp__example-google__send_gmail_draft', {}), (OWN_MAIL, {'to': DANA}),
                       ('mcp__host__send_message', {'to': 'dana.lee@example.com'})]:
        assert callclass.is_email_send(tool, args), tool
    for tool, args in [(DRAFT, EMAIL), ('mcp__example-crm__crm_create_email_draft', {}),
                       ('mcp__sales__apollo_emailer_messages_email_send_status', {}),
                       ('mcp__example-crm__mail_action', {'action': 'list'}), ('mcp__host__telegram_send', {}),
                       ('mcp__example-chat__send_message', {'to': 'Dana'}),
                       ('mcp__host__send_message', {'to': 'owner', 'surface': 'email'})]:
        assert not callclass.is_email_send(tool, args), tool


def test_the_assistants_own_mailbox_to_the_owner_alone_is_not_a_send():
    only_owner = lambda recips: all(owner_handle(r) for r in recips)   # noqa: E731
    assert not callclass.is_email_send(OWN_MAIL, {'to': OWNER_MAIL}, owner_only=only_owner)
    assert callclass.is_email_send(OWN_MAIL, {'to': DANA}, owner_only=only_owner)
    req = SimpleNamespace(id=4, status={}, schedule_id=None, chat_id=OWNER_THREAD, scopes=[], sender='')
    assert decide(req, OWN_MAIL, {'to': OWNER_MAIL, 'subject': 'Notes', 'body': 'For you.'})[0] == 'allow'


def test_from_his_own_mailbox_even_to_himself_it_is_a_send():
    assert callclass.is_email_send(GMAIL, {**EMAIL, 'to': OWNER_MAIL})
    req = SimpleNamespace(id=4, status={}, schedule_id=None, chat_id=OWNER_THREAD, scopes=[], sender='')
    assert decide(req, GMAIL, {**EMAIL, 'to': OWNER_MAIL})[:3:2] == ('defer', 'send')


# ---------------------------------------------------------------------------------------------
# point A: the permission step holds every email send, whatever would have let it run
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('confirm_sends', [True, False])
def test_both_send_settings_off_still_asks(m, monkeypatch, confirm_sends):
    monkeypatch.setenv('GATE_CONFIRM_SENDS', '0')
    monkeypatch.setenv('GATE_HOLD_SENDS_TO_OTHERS', '0')
    req = make_req(m, state='running')
    assert decide(req, GMAIL, EMAIL, m=m, confirm_sends=confirm_sends)[::2] == ('defer', 'send')


def test_his_own_request_in_his_own_chat_still_asks(m):
    req = make_req(m, state='running')
    assert permhook.owner_own(req, m, True)
    assert decide(req, GMAIL, EMAIL, m=m)[::2] == ('defer', 'send')
    assert decide(req, OWN_MAIL, {'to': DANA, 'subject': 'Hi', 'body': 'Hello'}, m=m)[::2] == ('defer', 'send')


@pytest.mark.parametrize('extra', [{'followup_id': 3}, {'goal_id': 2}, {'suggestion_id': 9}, {'role_run': ['web']}])
def test_a_follow_up_a_goal_a_suggestion_and_a_role_members_run_still_ask(m, extra):
    req = make_req(m, state='running', sender='telegram:700555', **extra)
    decision, _, kind = decide(req, GMAIL, EMAIL, m=m, from_owner=False)
    assert decision in ('defer', 'deny') and decision != 'allow'
    if decision == 'defer':
        assert kind == 'send'


def test_a_schedule_still_asks(m):
    req = make_req(m, state='running')
    req.schedule_id = 11
    assert decide(req, GMAIL, EMAIL, m=m)[0] == 'defer'


def test_a_goal_step_still_asks(m, monkeypatch):
    from inkbox_claude.gate import goalwork
    monkeypatch.setattr(goalwork, 'decide', lambda req, name, args, ordinary, **kw: ('allow', '', ''))
    req = make_req(m, state='running', goal_event={'goal_id': 1})
    assert decide(req, GMAIL, EMAIL, m=m)[::2] == ('defer', 'send')


def test_a_prepared_run_holds_it_on_its_card_and_never_lets_it_run(m, monkeypatch):
    from tests.test_prepare import make_request
    monkeypatch.setattr(alwaysrules, 'covers', lambda *a, **k: True)       # even an always rule that matched
    req, _ = make_request(m)
    m.store.set_state(req.id, 'running')
    decision, _, _ = permhook.decide(req, GMAIL, EMAIL, {GMAIL}, from_owner=True, protected=[], manager=m,
                                     confirm_sends=True, owner_handle=owner_handle)
    assert decision == 'deny'                       # held for its card (the prepared hold), never allowed


def test_a_carried_yes_does_not_send(m, monkeypatch):
    monkeypatch.setattr(carry, 'check', lambda *a, **k: True)
    req = make_req(m, state='running')
    assert decide(req, GMAIL, EMAIL, m=m)[::2] == ('defer', 'send')


def test_an_approved_proof_does_not_send(m, monkeypatch):
    from inkbox_claude.gate import approvedcall
    took = []
    monkeypatch.setattr(approvedcall, 'take', lambda *a, **k: took.append(a) or True)
    req = make_req(m, state='running', approved_call={'tool': GMAIL})
    assert decide(req, GMAIL, EMAIL, m=m)[::2] == ('defer', 'send')
    assert not took


def test_a_refusal_still_refuses():
    req = SimpleNamespace(id=4, status={}, schedule_id=None, chat_id=OWNER_THREAD, scopes=[], sender='')
    decision, _, kind = permhook.decide(req, GMAIL, EMAIL, set(), from_owner=True, protected=[], manager=None,
                                        confirm_sends=True, owner_handle=owner_handle)
    assert (decision, kind) == ('deny', 'scope')


# ---------------------------------------------------------------------------------------------
# rules, typed answers and other cards never release it
# ---------------------------------------------------------------------------------------------

def test_an_existing_always_rule_for_that_recipient_does_not_send(m):
    row = {'id': 1, 'tool': GMAIL, 'kind': 'send', 'channel': 'email', 'via': 'example-google',
           'target': ['dana.lee@example.com'], 'names': ['Dana Lee'], 'at': time.time(), 'by': 'card #1'}
    alwaysrules._save(m.store, [row])                 # a rule written before this change
    req = held_send(m)
    assert alwaysrules.covering_send(m.store, GMAIL, EMAIL, req, m) is None
    assert m._send_rule(req, req.status) is None
    assert alwaysrules.add(m.store, GMAIL, EMAIL, req=req, manager=m) is None
    assert not alwaysrules.offer(GMAIL, EMAIL, req=req, manager=m)
    assert not alwaysrules.covers(m.store, GMAIL, callclass.classify(GMAIL, {**EMAIL, 'to': OWNER_MAIL},
                                                                       owner_only=lambda r: True), EMAIL)


def test_an_email_card_never_offers_always_allow(m):
    req = held_send(m)
    _, markup = askcard.deliverable('Reply to Dana Lee\n\nThursday at ten works.', req.id, 'telegram', always=True,
                                    req=req, manager=m)
    assert 'Always allow' not in [b['text'] for row in markup or [] for b in row]


@pytest.mark.parametrize('word', ['yes', 'send', 'go', 'always'])
def test_typed_go_ahead_sends_nothing_and_shows_the_card_again_once(m, word):
    req = held_send(m)
    out = asyncio.run(m.decide_request(req.id, word, source='telegram'))
    assert out['ok'] is False and out.get('reshown')
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'pending' and not resumed(m, fresh)
    assert m.execute.await_count == 0 and m.caller.perform.await_count == 0
    shown = [c for c in m.send_to_approver.await_args_list if c.kwargs.get('ask') == req.id]
    assert len(shown) == 1 and shown[0].kwargs.get('kind') == 'approval'
    assert sendpress.presses(m.store, req.id) == []


def test_typed_send_it_through_the_words_path_sends_nothing(m):
    req = held_send(m)
    session = SimpleNamespace(mode='telegram')
    assert asyncio.run(referent._act(m, session, req, 'yes', 'send it'))
    assert m.store.get_request(req.id).state == 'pending' and not resumed(m, req)
    assert m.execute.await_count == 0


def test_a_tap_by_someone_else_or_in_a_group_does_not_send(m):
    req = held_send(m)
    assert tap(m, req, who=STRANGER_TG)['result'] == 'refused'
    assert tap(m, req, chat='-100777', chat_type='group')['result'] == 'refused'
    assert sendpress.presses(m.store, req.id) == []
    assert m.store.get_request(req.id).state == 'pending'


def test_a_press_on_another_cards_button_does_not_send(m):
    req = held_send(m)
    other = held_send(m, args={**EMAIL, 'to': 'sam.ortiz@example.com'})
    tap(m, other)
    assert sendpress.presses(m.store, req.id) == []
    assert sendpress.guard(m, req, GMAIL, EMAIL, by='test') == sendpress.REFUSED
    assert m.store.get_request(req.id).state == 'pending'


def test_other_buttons_write_no_press(m):
    req = held_send(m)
    for choice in ('edit', 'always', 'w_post', 'more'):
        fresh = m.store.get_request(req.id)
        if fresh.state != 'pending':
            m.store.set_state(req.id, 'pending')
        tap(m, m.store.get_request(req.id), choice)
    assert sendpress.presses(m.store, req.id) == []


# ---------------------------------------------------------------------------------------------
# the press: recorded, matched and used up
# ---------------------------------------------------------------------------------------------

def test_his_press_of_send_approves_and_one_press_sends_exactly_once(m):
    req = held_send(m)
    assert tap(m, req)['result'] == 'approved'
    rows = sendpress.presses(m.store, req.id)
    assert len(rows) == 1 and rows[0]['surface'] == 'telegram card' and rows[0]['button'] == 'send'
    assert rows[0]['fingerprint'] == sendpress.fingerprint(GMAIL, EMAIL) and rows[0]['used_at'] is None
    assert resumed(m, req) == {'id': 'tu-send-1', 'allow': True}
    assert sendpress.guard(m, req, GMAIL, EMAIL, by='test') == ''          # the resumed call runs once
    assert sendpress.guard(m, req, GMAIL, EMAIL, by='test') == sendpress.REFUSED   # a second attempt is refused
    used = sendpress.presses(m.store, req.id)[0]
    assert used['used_at'] and used['used_by'] == 'test'


def test_a_press_then_a_changed_argument_does_not_send(m):
    req = held_send(m)
    tap(m, req)
    changed = {**EMAIL, 'body': EMAIL['body'] + '\nP.S. bring the keys'}
    assert sendpress.guard(m, req, GMAIL, changed, by='test') == sendpress.REFUSED
    assert sendpress.guard(m, req, GMAIL, {**EMAIL, 'to': 'sam.ortiz@example.com'}, by='test') == sendpress.REFUSED


def test_a_changed_email_gets_a_card_of_its_own(m):
    req = held_send(m)
    deliver_card(m, req.id, 'Reply to Dana Lee')
    status = dict(req.status)
    status['confirm'] = {**status['confirm'], 'args': {**EMAIL, 'subject': 'Changed'}}
    m.store.set_state(req.id, 'pending', status=status)
    out = asyncio.run(askcard.tap(m, tap_of(req.id, 'yes')))
    assert out['result'] == 'stale' and sendpress.presses(m.store, req.id) == []


def test_a_press_older_than_a_day_is_refused(m):
    req = held_send(m)
    pid = sendpress.record(m.store, req, surface=sendpress.TELEGRAM_CARD)
    m.store._db.execute('UPDATE send_presses SET pressed_at=? WHERE id=?', (time.time() - 25 * 3600, pid))
    m.store._db.commit()
    assert not sendpress.pressed(m.store, req.id, GMAIL, EMAIL)
    assert sendpress.guard(m, req, GMAIL, EMAIL, by='test') == sendpress.REFUSED


@pytest.mark.parametrize('surface', ['telegram', 'imessage', 'always rule', 'console text', '', 'imessage tapback'])
def test_a_press_cannot_be_written_by_a_path_that_is_not_a_button(m, surface):
    req = held_send(m)
    with pytest.raises(ValueError):
        sendpress.record(m.store, req, surface=surface)
    with pytest.raises(TypeError):
        m.store.record_send_press(req.id, button='send', tool=GMAIL, fingerprint='x', call_json='{}')  # no surface
    assert sendpress.presses(m.store, req.id) == []


def test_the_console_send_button_writes_a_press_and_approves(m):
    from inkbox_claude.console import api
    req = held_send(m)
    out = asyncio.run(api.decide_request(m, {'id': req.id, 'decision': 'yes'}))
    assert out['ok'] and sendpress.presses(m.store, req.id)[0]['surface'] == 'console'
    assert resumed(m, req)['allow'] is True


def test_records_are_kept(m):
    req = held_send(m)
    tap(m, req)
    sendpress.guard(m, req, GMAIL, EMAIL, by='test')
    m.store.set_state(req.id, 'done')
    assert len(sendpress.presses(m.store, req.id)) == 1


# ---------------------------------------------------------------------------------------------
# point B: the carrying out refuses on its own, in both engines
# ---------------------------------------------------------------------------------------------

def test_point_b_in_the_claude_run_refuses_when_point_a_is_bypassed(m, monkeypatch):
    from tests.test_schedule_executor import ScriptedQuery
    monkeypatch.setenv('GATE_NATIVE_DEFER', '1')
    monkeypatch.setattr(permhook, 'decide', lambda *a, **k: ('allow', '', ''))     # a future rule that forgot A
    req = make_req(m, state='running', scopes=['example_google_write'])
    scripted = ScriptedQuery([{'closing_texts': ['Done.']}])
    monkeypatch.setattr(gate_executor, 'query', scripted)
    ex = Executor(mcp_server=None, cwd='/tmp', manager=m)
    asyncio.run(ex.run(req, from_owner=True))
    hook = scripted.captured_options.hooks['PreToolUse'][0].hooks[0]
    got = asyncio.run(hook({'tool_name': GMAIL, 'tool_input': dict(EMAIL)}, 'tu-x', None))
    assert got['hookSpecificOutput']['permissionDecision'] != 'allow'


def test_point_b_in_the_claude_run_after_a_yes_needs_the_press(m, monkeypatch):
    from tests.test_schedule_executor import ScriptedQuery
    monkeypatch.setenv('GATE_NATIVE_DEFER', '1')
    req = held_send(m)
    status = {**req.status, 'deferred_decision': {'id': 'tu-send-1', 'allow': True}}   # a yes with no press
    m.store.set_state(req.id, 'approved', status=status)
    req = m.store.get_request(req.id)
    scripted = ScriptedQuery([{'closing_texts': ['Done.']}])
    monkeypatch.setattr(gate_executor, 'query', scripted)
    ex = Executor(mcp_server=None, cwd='/tmp', manager=m)
    asyncio.run(ex.run(req, from_owner=True))
    hook = scripted.captured_options.hooks['PreToolUse'][0].hooks[0]
    got = asyncio.run(hook({'tool_name': GMAIL, 'tool_input': dict(EMAIL)}, 'tu-send-1', None))
    assert got['hookSpecificOutput']['permissionDecision'] == 'deny'
    # With his press, the same resumed call runs, once.
    sendpress.record(m.store, req, surface=sendpress.TELEGRAM_CARD)
    scripted2 = ScriptedQuery([{'closing_texts': ['Done.']}])
    monkeypatch.setattr(gate_executor, 'query', scripted2)
    asyncio.run(ex.run(req, from_owner=True))
    hook2 = scripted2.captured_options.hooks['PreToolUse'][0].hooks[0]
    got = asyncio.run(hook2({'tool_name': GMAIL, 'tool_input': dict(EMAIL)}, 'tu-send-1', None))
    assert got['hookSpecificOutput']['permissionDecision'] == 'allow'


def test_point_b_in_the_other_engine_refuses_without_a_press(m, monkeypatch):
    sent = []

    async def mcp_text(self, name, args):
        sent.append((name, args))
        return 'sent'
    monkeypatch.setattr(jevagent.ToolBox, '_mcp_text', mcp_text)
    req = held_send(m)

    async def run(request):
        async with jevagent.ToolBox(None, {}, manager=m, request=request) as box:
            return await box.call(GMAIL, dict(EMAIL))
    with pytest.raises(RuntimeError, match='Refused'):
        asyncio.run(run(req))
    # The confirm path (perform carries no request of its own): refused with none carried, and with no press.
    with pytest.raises(RuntimeError, match='Refused'):
        asyncio.run(run(None))
    agent = jevagent.JevAgent(inkbox_server=None, router=None, mcp_config={}, manager=m)
    token = sendpress.carrying(req)
    try:
        assert asyncio.run(agent.perform(GMAIL, dict(EMAIL)))['ok'] is False
        sendpress.record(m.store, req, surface=sendpress.TELEGRAM_CARD)
        assert asyncio.run(agent.perform(GMAIL, dict(EMAIL)))['ok'] is True
        assert asyncio.run(agent.perform(GMAIL, dict(EMAIL)))['ok'] is False      # one press, one send
    finally:
        sendpress.carried_done(token)
    assert len(sent) == 1


def test_the_jev_engine_holds_an_email_whatever_the_settings(m, monkeypatch):
    monkeypatch.setattr(jevagent, '_holds_send', lambda *a: False)
    req = make_req(m, state='running')
    assert sendpress.is_email_call(GMAIL, EMAIL, m, req)


# ---------------------------------------------------------------------------------------------
# drafts (rule 4): his own draft runs without a card; elsewhere it stays held; a send of a draft is a send
# ---------------------------------------------------------------------------------------------

MARKED = {'destructiveHint': True}


@pytest.fixture
def marked_draft(monkeypatch):
    monkeypatch.setattr(callclass, 'tool_hints', lambda tool: dict(MARKED) if 'gmail' in tool or 'draft' in tool
                        else {})
    monkeypatch.setattr(permhook, 'marks_apply', lambda *a: True)     # the server's marks count, as live


def test_put_it_in_my_drafts_saves_without_a_card(m, marked_draft):
    req = make_req(m, state='running')
    assert callclass.guess(DRAFT, EMAIL).kind == 'marked'      # its server marks it (the seeding command's input)
    assert decide(req, DRAFT, EMAIL, m=m)[0] == 'allow'
    assert m.send_to_approver.await_count == 0 and not (m.store.get_request(req.id).status or {}).get('deferred')


@pytest.mark.parametrize('extra', [{'followup_id': 3}, {'goal_id': 2}, {'role_run': ['web']}])
def test_a_draft_elsewhere_stays_held(m, marked_draft, extra):
    sender = 'telegram:700555' if 'role_run' in extra else f'telegram:{OWNER_TG}'
    req = make_req(m, state='running', sender=sender, **extra)
    assert decide(req, DRAFT, EMAIL, m=m, from_owner='role_run' not in extra)[0] == 'defer'


def test_a_draft_in_a_schedule_or_prepared_run_stays_held(m, marked_draft):
    from tests.test_prepare import make_request
    req = make_req(m, state='running')
    req.schedule_id = 4
    assert decide(req, DRAFT, EMAIL, m=m)[0] != 'allow'
    prepared, _ = make_request(m)
    m.store.set_state(prepared.id, 'running')
    assert permhook.decide(prepared, DRAFT, EMAIL, {DRAFT}, from_owner=True, protected=[], manager=m,
                           confirm_sends=True, owner_handle=owner_handle)[0] == 'deny'


def test_sending_a_saved_draft_is_an_email_send(m):
    req = make_req(m, state='running')
    assert not callclass.is_draft_save(SEND_DRAFT, {'draft_id': 'r-1'})
    assert decide(req, SEND_DRAFT, {'draft_id': 'r-1'}, m=m)[::2] == ('defer', 'send')
    assert decide(req, GMAIL, {**EMAIL, 'draft_id': 'r-1'}, m=m)[::2] == ('defer', 'send')


def test_deleting_a_draft_is_still_held(m):
    req = make_req(m, state='running')
    assert not callclass.is_draft_save(DELETE_DRAFT, {'draft_id': 'r-1'})
    assert decide(req, DELETE_DRAFT, {'draft_id': 'r-1'}, m=m)[0] == 'defer'


# ---------------------------------------------------------------------------------------------
# its own follow-ups never ask him (rule 2); a held own call is named by its real verb (rule 3)
# ---------------------------------------------------------------------------------------------

def followup_of(m, req, note='Try the send to Dana again', minutes=30):
    fid, _ = m.store.add_followup(task_id=m.store.task_id_for_request(req.id), request_id=req.id,
                                  chat_id=req.chat_id, requester=req.sender, scopes=list(req.scopes),
                                  due_at=time.time() + minutes * 60, note=note)
    return fid


def test_put_it_in_my_drafts_cancels_the_follow_up_his_last_request_set_with_no_card(m, monkeypatch):
    monkeypatch.setenv('GATE_FOLLOWUPS', '1')
    first = make_req(m, state='done')
    fid = followup_of(m, first)
    then = make_req(m, state='running')            # "Put it in my drafts": his next request, its own task
    assert decide(then, CANCEL, {'id': fid}, m=m) == ('allow', '', '')
    assert decide(then, 'mcp__host__set_followup', {'note': 'x', 'in_minutes': 30}, m=m) == ('allow', '', '')
    assert not jevagent.is_destructive(CANCEL, {'id': fid})
    assert 'cancelled' in hosttools.cancel_followup({'id': fid}, m, then)
    assert m.store.get_followup(fid)['status'] == 'cancelled'
    assert m.send_to_approver.await_count == 0


def test_someone_elses_request_may_not_cancel_his_tasks_follow_up_and_is_not_asked(m, monkeypatch):
    monkeypatch.setenv('GATE_FOLLOWUPS', '1')
    mine = make_req(m, state='done')
    fid = followup_of(m, mine)
    theirs = make_req(m, state='running', sender='telegram:700555')
    assert decide(theirs, CANCEL, {'id': fid}, m=m, from_owner=False)[0] == 'allow'      # never a card
    said = hosttools.cancel_followup({'id': fid}, m, theirs)
    assert said.startswith('Refused') and m.store.get_followup(fid)['status'] == 'pending'
    assert m.send_to_approver.await_count == 0


def test_a_held_cancel_of_its_own_follow_up_is_named_by_its_real_verb(cards, monkeypatch):  # noqa: F811
    m = cards
    m._asked_by_owner = lambda req: True
    monkeypatch.setattr(hosttools, 'OWN_BOOKKEEPING_TOOLS', frozenset())        # rule 2 off, for this test only
    first = make_req(m, state='done')
    fid = followup_of(m, first, note='Try the send to Dana again')
    req = make_req(m, state='running')
    assert jevagent.is_destructive(CANCEL, {'id': fid})
    assert decide(req, CANCEL, {'id': fid}, m=m)[::2] == ('defer', 'destructive')
    confirm = {'tool': CANCEL, 'args': {'id': fid}, 'about': ['Put it in my drafts'], 'kind': 'destructive'}
    m.store.set_state(req.id, 'pending', status={'confirm': confirm, 'offer_title': 'Save Dana reply as draft'})
    req = m.store.get_request(req.id)
    text = asyncio.run(askcard.held_card(m, req, confirm))
    shown, markup, _full, _ = askcard.render_card(text, req.id, 'telegram', req=req, manager=m)
    shown = telegram.visible(shown).strip()
    lines = shown.split('\n')
    assert lines[0] == 'Save Dana reply as draft: cancel follow-up'
    assert 'Follow-up: Try the send to Dana again' in lines
    assert any(ln.startswith('Due: ') for ln in lines)
    assert f'id: {fid}' not in shown and 'on the server' not in shown and 'followup' not in shown
    labels = [b['text'] for row in markup or [] for b in row]
    assert labels[0] == 'Cancel follow-up' and 'Delete' not in labels
    assert writekinds.button_label(writekinds.of_call(CANCEL, {'id': fid}, 'destructive'), 'Run') == 'Cancel follow-up'
