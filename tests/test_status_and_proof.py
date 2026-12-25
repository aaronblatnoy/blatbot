"""December 12 owner-chat regressions: state is authoritative, actions keep lineage."""
import asyncio
import json
import re
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import agentmux, codework, proof, replystyle, runstatus, ownerdelivery
from inkbox_claude import telegram
from test_gate import make_manager, approver_meta
from test_limithold import ask


def told(manager, req, words):
    """Its end was told to him, as a finished request's own message is."""
    asyncio.run(manager.send_to_approver(words, failure=req if req.state == 'failed' else None))


@pytest.mark.parametrize('question', ['are you working on this?', 'status?', 'is it running',
    "how's it going", 'did you start', 'eta?', 'still going?', 'any updates?'])
def test_status_does_not_route_or_create_request(tmp_path, monkeypatch, question):
    manager, sent = make_manager(tmp_path)
    req = ask(manager, text='Prospecting stats fix')
    manager.store.set_state(req.id, 'done', status={'code': {'state': 'running', 'repo': 'o/r',
        'started_at': time.time() - 125, 'watch_url': 'https://console.example/terminal'}})
    monkeypatch.setattr(agentmux, 'sessions', lambda: [{'req_id': req.id, 'state': 'running',
        'name': 'test-code', 'started_at': time.time() - 125}])
    monkeypatch.setattr(agentmux, 'capture', lambda *a: 'Told Robin stuff\n⏺ Read(app/stats.tsx)\n')
    asyncio.run(manager.get('owner').handle_inbound(question, 'imessage', approver_meta()))
    assert len(manager.store.recent_requests()) == 1
    assert not manager.router.calls and not manager.executor.ran
    assert 'Prospecting stats fix: coding agent running, 2 min in.' in sent[-1][1]
    assert not re.match(r'\W*(?:yes|no)\b', sent[-1][1], re.I)
    assert 'Read(app/stats.tsx)' in sent[-1][1]
    assert 'Told Robin' not in sent[-1][1]
    buttons = sent[-1][3]['telegram_buttons'][0]
    assert buttons[0]['callback_data'] == f'control:{req.id}:stop'
    assert buttons[1]['url'] == 'https://console.example/terminal'


def test_status_empty_and_last_finished(tmp_path, monkeypatch):
    manager, sent = make_manager(tmp_path)
    monkeypatch.setattr(agentmux, 'sessions', lambda: [])
    req = ask(manager, text='Updated stats')
    manager.store.set_state(req.id, 'done')
    told(manager, manager.store.get_request(req.id), 'Updated stats is ready.')
    asyncio.run(manager.get('owner').handle_inbound('status?', 'imessage', approver_meta()))
    assert sent[-1][1].startswith('*Updated stats is finished*')
    assert 'Updated stats: finished.' in sent[-1][1]
    assert not manager.executor.ran


def test_status_after_a_failed_run_says_it_failed_and_why_with_the_failure_buttons(tmp_path, monkeypatch):
    manager, sent = make_manager(tmp_path)
    monkeypatch.setattr(agentmux, 'sessions', lambda: [])
    req = ask(manager, text='Updated stats')
    manager.store.set_state(req.id, 'failed', status={'ok': False, 'error': 'timed out after 300s',
                                                      'final_status': 'found two of three'})
    told(manager, manager.store.get_request(req.id), "Updated stats didn't go through.")
    asyncio.run(manager.get('owner').handle_inbound('any update?', 'imessage', approver_meta()))
    text = sent[-1][1]
    assert text.startswith('*Updated stats did not go through*') and 'Updated stats: Request timed out.' in text
    assert 'Last finished' not in text
    row = sent[-1][3]['telegram_buttons'][0]
    assert [b['text'] for b in row] == ['Try again', 'Send what you have']
    assert row[0]['callback_data'] == f'follow:{req.id}:retry'
    assert not manager.executor.ran


def test_status_after_a_run_that_explained_itself_gives_its_own_words(tmp_path, monkeypatch):
    manager, sent = make_manager(tmp_path)
    monkeypatch.setattr(agentmux, 'sessions', lambda: [])
    req = ask(manager, text='Email Dana')
    manager.store.set_state(req.id, 'failed', status={'ok': False, 'final_status': 'No contact called Dana.\nSTATUS: FAILED'})
    asyncio.run(manager.get('owner').handle_inbound('status?', 'imessage', approver_meta()))
    assert 'Email Dana: No contact called Dana.' in sent[-1][1]
    assert 'STATUS' not in sent[-1][1]


def test_status_after_a_success_says_finished_and_has_no_failure_buttons(tmp_path, monkeypatch):
    manager, sent = make_manager(tmp_path)
    monkeypatch.setattr(agentmux, 'sessions', lambda: [])
    req = ask(manager, text='Updated stats')
    manager.store.set_state(req.id, 'done', status={'ok': True, 'summary': 'Stats are updated.'})
    told(manager, manager.store.get_request(req.id), 'Updated stats: stats are updated.')
    asyncio.run(manager.get('owner').handle_inbound('status?', 'imessage', approver_meta()))
    assert 'Updated stats: Stats are updated.' in sent[-1][1] and 'failed' not in sent[-1][1]
    assert 'telegram_buttons' not in sent[-1][3]


def test_status_multiple_and_late_is_read_only(tmp_path, monkeypatch):
    manager, sent = make_manager(tmp_path)
    monkeypatch.setattr(agentmux, 'sessions', lambda: [])
    first = ask(manager, text='Late stats')
    second = ask(manager, text='Queued export')
    manager.store.set_state(first.id, 'done')
    manager.store.set_state(second.id, 'approved')
    manager.executor.late_runs = {first.id}
    asyncio.run(manager.get('owner').handle_inbound('still going?', 'imessage', approver_meta()))
    assert 'Late stats: running' in sent[-1][1]
    assert 'Queued export: queued' in sent[-1][1]
    assert manager.store.get_request(first.id).state == 'done'
    assert len(sent[-1][3]['telegram_buttons']) == 1        # Stop is offered only on what exists to stop


@pytest.mark.parametrize('text', ['you have my permission to share with them', 'Build a dashboard',
    'Can you fix the page?', 'Capture and send the missing screenshot'])
def test_ask_words_are_not_build_evidence(text):
    req = SimpleNamespace(id=1, original_message=text, prompt='old context: build a dashboard',
                          state='done', status={})
    assert not proof.required(req)
    assert proof.pending(req) == ('', {})


def test_proof_is_bound_and_never_requested_while_running():
    req = SimpleNamespace(id=1139, original_message='Show prospecting emails daily and weekly',
        prompt='', state='done', status={'code': {'repo': 'o/r', 'state': 'running'}})
    assert not proof.missing(req)
    assert proof.pending(req) == ('', {})
    req.status['code']['state'] = 'ready'
    body, meta = proof.pending(req)
    assert 'screenshot' in body
    assert meta['action_request_id'] == 1139 and meta['_request_id'] == 1139
    # Named by its build (the repo here), never by the words of the message that started it.
    assert meta['reply_action'] == 'Capture and send the missing screenshot of the o/r build'
    assert req.original_message not in meta['reply_action']
    req.status['proof_capture'] = True
    assert not proof.required(req)


@pytest.mark.parametrize('line', ['• Told Robin the fix is not live.', 'Sent Robin the screenshot.',
    '• Follow-up set for 1 hour from now.', 'Noted in the ledger.',
    'I scheduled a follow-up for tomorrow.', '<b>Sent Robin</b> a message.'])
def test_working_notes_never_reach_more(line):
    text, meta = replystyle.prepare('Yes — it is running.\n' + line + '\n' + '\n'.join(
        '• Fact ' + str(i) for i in range(8)), 'telegram', {})
    assert 'Robin' not in text + meta.get('reply_full', '')
    assert 'follow-up' not in (text + meta.get('reply_full', '')).lower()
    assert 'ledger' not in text + meta.get('reply_full', '')
    assert text.startswith('Yes')


def test_silent_action_runs_with_typing_and_no_ack(tmp_path, monkeypatch):
    manager, sent = make_manager(tmp_path)
    req = ask(manager, text='Capture proof')
    manager.store.set_state(req.id, 'approved', status={'silent_action': True,
        'action_parent_id': 999, 'proof_capture': True})
    session = manager.get('owner')
    session.mode, session.reply_meta = 'imessage', approver_meta()
    session.deferred_ack = "On it, I'll grab the screenshot."
    typed = []
    monkeypatch.setattr(type(session), 'typing_start', lambda self: typed.append(True))
    manager.executor.result = {'ok': True, 'summary': 'No live preview is available.',
        'tool_calls': ['Read'], 'raw': 'No live preview is available.'}
    asyncio.run(manager.execute(manager.store.get_request(req.id)))
    assert typed
    assert all("On it" not in item[1] for item in sent)
    assert manager.store.get_request(req.id).status['silent_action']


def test_legacy_unbound_proof_button_fails_closed(tmp_path, monkeypatch):
    manager, _ = make_manager(tmp_path)
    manager.approver_telegram_id = '42'
    meta = {'reply_action': 'Capture unrelated proof', 'telegram_buttons': [[
        {'text': 'Capture proof', 'callback_data': 'offer:go'}]]}
    monkeypatch.setattr(manager.store, 'outbox_by_provider_id', lambda _: {'meta_json': json.dumps(meta)})
    monkeypatch.setattr(telegram, 'answer_tap', AsyncMock())
    manager.execute = AsyncMock()
    result = asyncio.run(ownerdelivery.tap(manager, {'id': 'x', 'from_id': '42', 'chat_id': '42',
        'chat_type': 'private', 'message_id': 1, 'data': 'offer:go'}))
    assert result['result'] == 'unknown' and not manager.execute.called


def test_proof_capture_saves_evidence_on_parent_only(tmp_path, monkeypatch):
    from PIL import Image
    from inkbox_claude.gate import imagetool, outcomes
    manager, _ = make_manager(tmp_path)
    parent = ask(manager, text='Build prospecting stats')
    manager.store.set_state(parent.id, 'pending', status={'code': {'repo': 'o/r', 'state': 'ready'}})
    child = ask(manager, text='Capture missing screenshot')
    manager.store.set_state(child.id, 'running', status={'proof_capture': True, 'action_parent_id': parent.id})
    monkeypatch.setattr(manager, '_asked_by_owner', lambda req: True)
    monkeypatch.setattr(imagetool, 'GENERATED_DIR', tmp_path)
    monkeypatch.setattr(outcomes, 'resolve', lambda m, r, *a: {
        'target': r.chat_id, 'mode': 'telegram', 'meta': {}, 'record': r.chat_id})
    manager.send = AsyncMock(return_value={'id': 'sent'})
    image = tmp_path / 'proof.png'
    Image.new('RGB', (20, 20)).save(image)
    result = asyncio.run(proof.send({'image': str(image)}, manager, manager.store.get_request(child.id)))
    assert result.startswith('Proof delivered')
    assert manager.store.get_request(parent.id).status['proof']['images']
    assert 'proof' not in manager.store.get_request(child.id).status
    assert manager.send.call_args.args[3]['_request_id'] == parent.id
    assert not proof.missing(manager.store.get_request(parent.id))


def test_coding_stop_cancels_detached_task_and_tmux(tmp_path, monkeypatch):
    manager, _ = make_manager(tmp_path)
    req = ask(manager)
    monkeypatch.setattr(agentmux, 'sessions', lambda: [{'req_id': req.id, 'state': 'running', 'name': 'code-1'}])
    killed = []
    monkeypatch.setattr(agentmux, 'kill', killed.append)
    monkeypatch.setattr(codework, '_forget', lambda rid: None)
    async def run():
        task = asyncio.create_task(asyncio.sleep(100))
        monkeypatch.setitem(codework._tasks, req.id, task)
        await manager.stop_request(req)
        await asyncio.sleep(0)
        assert task.cancelled()
    asyncio.run(run())
    assert killed == ['code-1']
    assert manager.store.get_request(req.id).state == 'rejected'


def test_typed_dev_is_registered_before_agent_finishes(tmp_path, monkeypatch):
    from inkbox_claude.gate import devwork
    manager, sent = make_manager(tmp_path)
    session = manager.get('owner')
    session.mode, session.reply_meta = 'imessage', approver_meta()
    monkeypatch.setattr(devwork, 'busy', lambda: False)
    monkeypatch.setattr(agentmux, 'reserve', lambda *args: 'dev-session')
    async def run():
        gate = asyncio.Event()
        async def build(*args, **kw):
            await gate.wait()
            return devwork.DevResult(ok=True, proof={'nonvisual': 'Backend-only tests'})
        monkeypatch.setattr(devwork, 'run', build)
        assert await session._dev_work(devwork.DevAsk(owner='o', name='r', task='Repair API', text='Repair API'), True)
        req = manager.store.recent_requests()[0]
        assert req.state == 'running' and req.original_message == 'Repair API'
        assert req.status['code']['tmux'] == 'dev-session'
        assert not proof.missing(req)
        gate.set()
        await manager._run_tasks[req.id]
        assert manager.store.get_request(req.id).state == 'done'
        assert not any('Capture proof' in str(item) for item in sent)
    asyncio.run(run())


def test_status_stop_controls_work_independently(tmp_path, monkeypatch):
    from inkbox_claude.gate import followbuttons
    manager, _ = make_manager(tmp_path)
    manager.approver_telegram_id = '42'
    one, two = ask(manager), ask(manager, text='other')
    meta = {'_reply_shaped': True, 'telegram_buttons': [
        [{'text': 'Stop', 'callback_data': f'control:{r.id}:stop'}] for r in (one, two)]}
    monkeypatch.setattr(manager.store, 'outbox_by_provider_id', lambda _: {'id': 1, 'meta_json': json.dumps(meta)})
    monkeypatch.setattr(manager.store, 'get_outbox', lambda _: {'text': '<b>Running now</b>'})
    monkeypatch.setattr(telegram, 'answer_tap', AsyncMock())
    edit = AsyncMock()
    monkeypatch.setattr(telegram, 'edit_message', edit)
    stopped = []
    async def stop(req, *, by="robin"):
        stopped.append(req.id)
        manager.store.cancel_request(req.id)
    monkeypatch.setattr(manager, 'stop_request', stop)
    async def run():
        for req in (one, two):
            result = await followbuttons.tap(manager, {'id': 'x', 'from_id': '42', 'chat_id': '42',
                'chat_type': 'private', 'message_id': 1, 'data': f'control:{req.id}:stop'})
            assert result['result'] == 'handled'
    asyncio.run(run())
    assert stopped == [one.id, two.id]
    assert edit.call_args_list[0].kwargs['buttons'][0][0]['callback_data'] == f'control:{two.id}:stop'
    assert edit.call_args_list[1].kwargs['buttons'] == []


def test_successful_proof_retry_resumes_original_merge(tmp_path):
    manager, _ = make_manager(tmp_path)
    parent = ask(manager, text='Build dashboard')
    manager.store.set_state(parent.id, 'pending', status={'code': {'repo': 'o/r', 'state': 'ready'},
        'proof': {'images': ['screen.png']}, 'confirm': {'tool': codework.MERGE_TOOL}})
    child = ask(manager, text='Capture proof')
    manager.store.set_state(child.id, 'approved', status={'proof_capture': True, 'action_parent_id': parent.id})
    manager.execute = AsyncMock()
    manager.ask_confirmation = AsyncMock()
    asyncio.run(ownerdelivery._run_action(manager, manager.store.get_request(child.id)))
    assert manager.ask_confirmation.call_args.args[0].id == parent.id
