"""Owner-facing templates and their exact-request Telegram controls."""
import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import askcard, followbuttons, limithold, wording
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from tests.test_gate import make_manager, approver_meta, _jev_first, telegram_meta
from tests.test_limithold import FakeManager, ask, LIMIT


def test_failure_headline_and_actions():
    status = {"ok": False, "error": "TimeoutError: trace kept in logs", "final_status": "Two screenshots captured",
              "tool_calls": ["mcp__host__mac_screenshot"]}
    assert wording.failure_message("send me screenshots.", status) == "Screenshots didn't go through: Mac link timed out."
    row = wording.failure_buttons(12, status)[0]
    assert [b['text'] for b in row] == ['Try again', 'Send what you have']
    assert [b['callback_data'] for b in row] == ['follow:12:retry', 'follow:12:partial']
    refused = {"denied": [{"tool": "unknown"}]}
    assert wording.failure_buttons(12, refused)[0][-1]['text'].startswith('Let it ')
    assert wording.failure_buttons(12, {"timed_out": True}) == []


@pytest.mark.parametrize('answer', ['yes', 'go'])
def test_confirmation_saves_and_runs_exact_request(tmp_path, answer):
    m, sent = make_manager(tmp_path)
    m.router.next = RouterOutput(reply='Donors tab build', confirm_start=True,
        request=RouterRequest(prompt='Build the Donors tab under My desk.', scopes=['web'], summary='Donors tab build'), task='new')
    async def go():
        await m.get('robin').handle_inbound('build donors tab.', 'imessage', approver_meta())
        req = m.store.pending()[0]
        assert req.status['confirm_start']
        original_prompt = req.prompt
        assert m.executor.ran == []
        # An unrelated, newer pending request must not steal the answer.
        task = m.store.create_task('Dale note')
        other = m.store.create_request(chat_id='other', sender='someone', sender_name='Someone', mode='email',
            subject='', original_message='Dale note', summary='Dale note', scopes=['web'], prompt='wrong request',
            state='pending', task_id=task['id'])
        await m.get('robin').handle_inbound(answer, 'imessage', approver_meta())
        await asyncio.sleep(.05)
        assert m.executor.ran == [req.id]
        assert m.store.get_request(req.id).prompt == original_prompt
        assert 'build donors tab.' in original_prompt
        assert m.store.get_request(other.id).state == 'pending'
    asyncio.run(go())


def test_writer_fallback_creates_confirmation(tmp_path):
    m, sent = make_manager(tmp_path)
    picker = _jev_first(m, choice='new')
    picker.action = False
    picker.judge_reply = AsyncMock(return_value={'promises_action': True, 'is_acknowledgement': True})
    m.router.next = RouterOutput(reply="On it. I will build the donors tab.", task_title='Donors tab build')
    async def go():
        # A message that may or may not ask for work (a plain instruction runs instead: test_start_card.py).
        await m.get('robin').handle_inbound('the donors tab.', 'imessage', approver_meta())
    asyncio.run(go())
    reqs = m.store.pending()
    assert len(reqs) == 1 and reqs[0].status.get('confirm_start')
    assert not m.executor.ran
    # The card is headed by the request's name; what would start follows it (test_start_card.py).
    assert any(t[1].split('\n\n')[0] == 'Donors tab build' for t in sent)


def test_which_buttons_have_clean_names(tmp_path):
    m, sent = make_manager(tmp_path)
    session = m.get('tg:42')
    session.mode = 'telegram'
    session.reply_meta = telegram_meta('42')
    session.send_to_sender = AsyncMock(return_value=True)
    def request(summary):
        task = m.store.create_task('work')
        return m.store.create_request(chat_id='tg:42', sender='telegram:42', sender_name='Robin', mode='telegram',
            subject='', original_message=summary, summary=summary, scopes=['web'], prompt=summary,
            state='pending', task_id=task['id'])
    items = [request('--- THE MESSAGE THIS REPLIES TO: Robin ---\nold words\n--- END OF THE REPLIED-TO MESSAGE ---\nDonors tab build'),
             request('"Dale note"')]
    asyncio.run(m._ask_which(session, items, 'yes'))
    call = session.send_to_sender.call_args
    assert call.args[0] == 'Yes to which?'
    buttons = call.kwargs['extra_meta']['telegram_buttons']
    labels = [r[0]['text'] for r in buttons]
    assert labels == ['Donors tab build', 'Dale note']
    assert all('---' not in label and '"' not in label for label in labels)


def test_quota_probe_runs_oldest_and_clears_persisted_limit(tmp_path, monkeypatch):
    from inkbox_claude.gate.executor import QUOTA_STATE_KEY
    m = FakeManager(tmp_path)
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    m.executor.note_quota_hit(now, 'Dec 30, 9pm (America/New_York)')
    reqs = [ask(m, text=str(i)) for i in range(3)]
    for req in reqs:
        asyncio.run(limithold.hold(m, req, LIMIT))
    assert asyncio.run(limithold.tick(m)) == 0
    monkeypatch.setattr(time, 'time', lambda: now + 601)
    assert asyncio.run(limithold.tick(m)) == 3
    assert m.ran == [r.id for r in reqs]
    assert m.executor.quota_state()['state'] == 'ok'
    assert QUOTA_STATE_KEY not in m.store.settings()


def test_failed_probe_is_throttled_and_survives_restart(tmp_path, monkeypatch):
    from inkbox_claude.gate.executor import Executor
    m = FakeManager(tmp_path)
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    m.executor.note_quota_hit(now, 'Dec 30, 9pm (America/New_York)')
    asyncio.run(limithold.hold(m, ask(m), LIMIT))
    m.relimit = True
    monkeypatch.setattr(time, 'time', lambda: now + 601)
    assert asyncio.run(limithold.tick(m)) == 1
    m.executor = Executor(mcp_server=None, cwd=str(tmp_path), manager=m)
    monkeypatch.setattr(time, 'time', lambda: now + 630)
    assert asyncio.run(limithold.tick(m)) == 0
    assert m.executor.quota_state()['state'] == 'exhausted'


# A call the write table has no kind for is named by its own verb and thing, never a bare Run (2026-12-18).
@pytest.mark.parametrize('tool,verb', [('send_email','Send'), ('build_app','Build app'), ('create_event','Create'),
                                      ('post_update','Post'), ('start_agent','Start agent'), ('delete_email','Delete'),
                                      ('post_message','Post'), ('update_event','Update')])
def test_card_verbs(tool, verb):
    req = SimpleNamespace(status={'confirm': {'tool': tool, 'args': {}}}, summary='Work')
    req.id = 4
    _, rows = askcard.deliverable('Work', 4, 'telegram', req=req, edit=True, always=True)
    # An email is never always allowed: each one goes only on his press of Send (gate/sendpress.py).
    always = [] if tool == 'send_email' else ['Always allow']
    # These calls hold no content, so there is nothing for Edit to change (gate/heldedit.py).
    assert [b['text'] for row in rows for b in row] == [verb, 'Skip'] + always
    assert rows[0][0]['callback_data'] == 'ask:4:yes'


def test_card_headline_uses_real_draft():
    req = SimpleNamespace(status={'confirm': {'tool': 'send_email', 'args': {
        'to': 'Dana Whitfield', 'subject': 'Donors tab status',
        'body': 'Hi Dana,\n\nLive under My desk, 3 donors loaded.'}}}, summary='details note')
    req.id = 3
    text, _ = askcard.deliverable('Sam → Dana: details note', 3, 'telegram', req=req)
    shown = askcard.telegram_visible(text)
    assert shown.split('\n', 1)[0] == 'Approval needed: Email Dana Whitfield about Donors tab status'
    assert shown.endswith('Message:\nHi Dana,\n\nLive under My desk, 3 donors loaded.')


def failed_button(m, req, action, message_id='17'):
    data = f'follow:{req.id}:{action}'
    row = m.store.add_outbox('tg:42', 'tg:42', 'telegram', 'Screenshots failed',
                            {'telegram_buttons': [[{'text': action, 'callback_data': data}]]}, 'reply')
    m.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:42:{message_id}')
    return {'id': 'tap', 'data': data, 'chat_id': '42', 'from_id': '42', 'chat_type': 'private',
            'is_bot': False, 'message_id': message_id, 'text': 'Screenshots failed'}


@pytest.mark.parametrize('action,method,phrase', [
    ('retry', '_handle_try_again', 'try again'),
    ('partial', '_handle_send_what_you_have', 'send what you have'),
    ('allow', '_handle_let_it_label', 'let it do part of this')])
def test_failure_buttons_use_typed_handler_with_exact_request(tmp_path, monkeypatch, action, method, phrase):
    from inkbox_claude import telegram
    m, _ = make_manager(tmp_path)
    m.approver_telegram_id = '42'
    req = ask(m, text='Screenshots')
    m.store.set_state(req.id, 'failed', status={'error': 'timeout', 'denied': [{'tool': 'unknown'}]})
    tap = failed_button(m, m.store.get_request(req.id), action)
    handler = AsyncMock(return_value=True)
    setattr(m, method, handler)
    monkeypatch.setattr(telegram, 'answer_tap', AsyncMock())
    monkeypatch.setattr(telegram, 'edit_message', AsyncMock())
    assert asyncio.run(followbuttons.tap(m, tap))['result'] == 'handled'
    assert handler.call_args.args[1] == phrase
    assert handler.call_args.kwargs['request'].id == req.id
    assert asyncio.run(followbuttons.tap(m, tap))['result'] == 'already'
    assert handler.await_count == 1


def test_failure_buttons_reject_other_users_and_tampering(tmp_path, monkeypatch):
    from inkbox_claude import telegram
    m, _ = make_manager(tmp_path)
    m.approver_telegram_id = '42'
    req = ask(m)
    m.store.set_state(req.id, 'failed', status={'error': 'timeout'})
    tap = failed_button(m, req, 'retry')
    m._handle_try_again = AsyncMock()
    monkeypatch.setattr(telegram, 'answer_tap', AsyncMock())
    assert asyncio.run(followbuttons.tap(m, {**tap, 'from_id': '9'}))['result'] == 'refused'
    assert asyncio.run(followbuttons.tap(m, {**tap, 'chat_type': 'group'}))['result'] == 'refused'
    assert asyncio.run(followbuttons.tap(m, {**tap, 'data': f'follow:{req.id+1}:retry'}))['result'] == 'unknown'
    assert not m._handle_try_again.called


def test_go_button_runs_saved_request_once(tmp_path, monkeypatch):
    from inkbox_claude import telegram
    m, _ = make_manager(tmp_path)
    m.approver_telegram_id = '42'
    req = ask(m, text='Donors tab build')
    m.store.set_state(req.id, 'pending', status={'confirm_start': True})
    req = m.store.get_request(req.id)
    row = m.store.add_outbox('tg:42', 'tg:42', 'telegram', req.summary,
        {'ask_request_id': req.id, 'card_hash': askcard.card_hash(req),
         'telegram_buttons': [[{'text': 'Go', 'callback_data': f'ask:{req.id}:yes'}]]}, 'approval')
    m.store.set_outbox_state(row, 'sent', provider_message_id='tg:42:18')
    monkeypatch.setattr(telegram, 'answer_tap', AsyncMock())
    monkeypatch.setattr(telegram, 'edit_message', AsyncMock())
    m.execute = AsyncMock()
    tap = {'id': 'tap', 'data': f'ask:{req.id}:yes', 'chat_id': '42', 'from_id': '42', 'chat_type': 'private',
           'is_bot': False, 'message_id': '18', 'text': req.summary}
    async def go():
        assert (await askcard.tap(m, tap))['result'] == 'approved'
        await asyncio.sleep(0)
        await askcard.tap(m, tap)
    asyncio.run(go())
    assert m.execute.await_count == 1
    assert m.execute.call_args.args[0].prompt == req.prompt


def test_bare_yes_never_crosses_owner_channels(tmp_path):
    m, _ = make_manager(tmp_path)
    m.approver_telegram_id = '42'
    req = ask(m, text='Donors tab build')
    m.store.set_state(req.id, 'pending', status={'confirm_start': True})
    row = m.store.add_outbox('tg:42', 'tg:42', 'telegram', req.summary,
                            {'ask_request_id': req.id}, 'approval')
    m.store.set_outbox_state(row, 'sent', provider_message_id='tg:42:19')
    session = m.get('robin')
    session.mode = 'imessage'
    session.reply_meta = approver_meta()
    assert m._approval_just_asked(session) is None
    asyncio.run(m.handle_approver_command(session, 'yes'))
    assert m.executor.ran == [] and m.store.get_request(req.id).state == 'pending'


def test_telegram_failure_delivery_keeps_headline_and_keyboard(tmp_path):
    m, sent = make_manager(tmp_path)
    m.approver_telegram_id = '42'
    req = ask(m, who='telegram:42', chat='tg:42', text='send me screenshots.')
    status = {'ok': False, 'error': 'TimeoutError', 'tool_calls': ['mcp__host__mac_screenshot'],
              'final_status': 'One screenshot captured.'}
    m.store.set_state(req.id, 'failed', status=status)
    session = m.get('tg:42')
    session.mode = 'telegram'
    session.reply_meta = telegram_meta('42')
    text = wording.failure_message(req.summary, status)
    asyncio.run(session.notify_failure(text, f'Task #{req.id} failed: screenshots\nResult:\ntimeout'))
    assert sent[-1][1] == "Screenshots didn't go through: Mac link timed out."
    assert sent[-1][3]['telegram_buttons'] == wording.failure_buttons(req.id, status)


def test_probe_keeps_account_held_until_first_success(tmp_path, monkeypatch):
    m = FakeManager(tmp_path)
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    m.executor.note_quota_hit(now, 'Dec 30, 9pm (America/New_York)')
    reqs = [ask(m, text=str(i)) for i in range(2)]
    for req in reqs:
        asyncio.run(limithold.hold(m, req, LIMIT))
    observed = []
    async def execute(req, **kwargs):
        observed.append((m.executor.quota_state()['state'], bool(req.status.get('quota_probe'))))
        m.store.set_state(req.id, 'done', status={})
    m.execute = execute
    monkeypatch.setattr(time, 'time', lambda: now + 601)
    assert asyncio.run(limithold.tick(m)) == 2
    assert observed == [('exhausted', True), ('ok', False)]


def test_held_work_question_uses_limit_line_not_router_blob(tmp_path):
    m, sent = make_manager(tmp_path)
    req = ask(m, who='+15550100001', chat='robin', text='Donors tab')
    m.store.set_state(req.id, 'pending', status={'hold_reason': 'usage limit', 'held_reset': 'Mon 9pm'})
    m.router.next = RouterOutput(reply='Nothing is built yet. Apply the credits to lift the usage limit.')
    asyncio.run(m.get('robin').handle_inbound('what happened to the donors tab?', 'imessage', approver_meta()))
    assert sent[-1][1] == 'Held till Mon 9pm — usage limit.'


def test_run_written_limit_blob_uses_same_hold_notice(tmp_path):
    m, sent = make_manager(tmp_path)
    req = ask(m, who='+15550100001', chat='robin', text='Donors tab')
    m.store.set_state(req.id, 'pending', status={'hold_reason': 'usage limit', 'held_reset': 'Mon 9pm'})
    session = m.get('robin')
    session.mode, session.reply_meta = 'imessage', approver_meta()
    asyncio.run(session.deliver_run_text('Nothing is built yet. Apply the credits to lift the usage limit.', 'Result'))
    assert sent[-1][1] == 'Held till Mon 9pm — usage limit.'


def test_no_answers_latest_question_before_stopping_other_work(tmp_path):
    m, _ = make_manager(tmp_path)
    question = ask(m, who='+15550100001', chat='robin', text='Donors tab build')
    m.store.set_state(question.id, 'pending', status={'confirm_start': True})
    asyncio.run(m.send_to_approver(question.summary, kind='approval', ask=question.id, channel='imessage'))
    running = ask(m, who='+15550100001', chat='robin', text='Other work')
    m.store.set_state(running.id, 'running')
    session = m.get('robin')
    session.mode, session.reply_meta = 'imessage', approver_meta()
    assert asyncio.run(session._maybe_stop_running('no')) is False
    asyncio.run(m.handle_approver_command(session, 'no'))
    assert m.store.get_request(question.id).state == 'rejected'
    assert m.store.get_request(running.id).state == 'running'


def test_old_more_card_never_redisplays_prompt_trigger(tmp_path, monkeypatch):
    from inkbox_claude import telegram
    from inkbox_claude.gate import ownertext
    m, _ = make_manager(tmp_path)
    m.approver_telegram_id = '42'
    req = ask(m, text='Dale note')
    m.store.set_state(req.id, 'pending', status={'confirm': {'tool': 'send_email', 'args': {'to': 'Dale', 'body': 'Actual draft'}}})
    req = m.store.get_request(req.id)
    row = m.store.add_outbox('tg:42', 'tg:42', 'telegram', 'Email Dale', {
        'ask_request_id': req.id, 'card_hash': askcard.card_hash(req),
        'card_more': 'Email Dale\nActual draft' + ownertext.TRIGGER + '--- THE MESSAGE THIS REPLIES TO: Robin --- raw prompt',
        'telegram_buttons': [[{'text': 'More', 'callback_data': f'ask:{req.id}:more'}]]}, 'approval')
    m.store.set_outbox_state(row, 'sent', provider_message_id='tg:42:20')
    edit = AsyncMock()
    monkeypatch.setattr(telegram, 'edit_message', edit)
    monkeypatch.setattr(telegram, 'answer_tap', AsyncMock())
    tap = {'id': 'tap', 'data': f'ask:{req.id}:more', 'chat_id': '42', 'from_id': '42',
           'chat_type': 'private', 'is_bot': False, 'message_id': '20'}
    assert asyncio.run(askcard.tap(m, tap))['result'] == 'opened'
    assert edit.call_args.args[2] == 'Email Dale\nActual draft'


def test_explicit_retry_keeps_its_request_after_newer_chat_messages(tmp_path):
    m, _ = make_manager(tmp_path)
    req = ask(m, who='telegram:42', chat='tg:42', text='Old screenshots')
    m.store.set_state(req.id, 'failed', status={'error': 'timeout'})
    m.store._db.execute('UPDATE requests SET updated_at=? WHERE id=?', (time.time()-3600, req.id))
    m.store._db.commit()
    m.approver_telegram_id = '42'
    session = m.get('tg:42')
    session.mode, session.reply_meta = 'telegram', telegram_meta('42')
    m.store.add_message('tg:42', 'outbound', 'A newer topic', 'telegram')
    m.execute = AsyncMock()
    async def retry():
        assert await m._handle_try_again(session, 'try again', request=m.store.get_request(req.id))
        await asyncio.sleep(0)
    asyncio.run(retry())
    assert m.execute.await_count == 1
    assert m.execute.call_args.args[0].prompt == req.prompt
