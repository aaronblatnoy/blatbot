"""Durable work returns through the same exact-call approval using invented data."""
import asyncio
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from inkbox_claude.gate import devwork, ownertext, prepare, reporesolve, runguard, workactions, workers
from inkbox_claude.gate.manager import GateSessionManager
from test_prepare import manager, make_request, check, park

DEV_AVAILABLE = workactions.dev_available

OUTLINE = ['Build the export', 'Add a test for the export', 'Open a pull request']


@pytest.fixture(autouse=True)
def fake_work(monkeypatch, tmp_path):
    monkeypatch.setenv('GATE_DEV_DIR', str(tmp_path / 'devwork'))
    monkeypatch.setattr(workers, 'available', lambda: True)
    monkeypatch.setattr(workactions, 'dev_available', lambda: True)

    async def listing(allowed):
        return {'fictional-owner': ['project', 'dugout-demo']}
    monkeypatch.setattr(reporesolve, '_listing', listing)
    runguard.reset()
    yield
    runguard.reset()


def test_work_stays_open_then_returns_to_same_number_and_holds_submission(manager, tmp_path, monkeypatch):
    req, _ = make_request(manager, source='coursework', kind='submit')
    output = tmp_path / 'answer.txt'
    output.write_text('Finished answer')
    process = AsyncMock(return_value=workers.WorkResult('job', 'done', [str(output)], 'Made an answer.'))
    monkeypatch.setattr(workers, 'start', process)
    executions = []
    async def execute(fresh, **kwargs):
        executions.append((fresh, kwargs))
        assert fresh.id == req.id
        assert str(output) in kwargs['continuation'] and fresh.prompt in kwargs['continuation']
        assert check(manager, fresh, 'mcp__brightspace__bs_submit_assignment', {'files': [str(output)]})[0] == 'deny'
        await prepare.finish(manager, fresh, {'ok': True})
    manager.execute = execute
    async def run():
        manager.store.set_state(req.id, 'running')
        said = await workactions.start_work({'brief': 'Make the finished answer.'}, manager, req)
        assert said == 'The work is running. End now with nothing_to_send.'
        assert manager.store.get_request(req.id).status['prepare']['work']['state'] == 'pending'
        assert manager.store.get_request(req.id).state == 'running'
        process.assert_not_called()
        await prepare.finish(manager, req, {'ok': True, 'outcome': 'quiet'})
        assert not manager.store.get_request(req.id).status.get('confirm')
        manager.send_to_approver.assert_not_called()
        await manager._work_tasks[req.id]
    asyncio.run(run())
    assert len(executions) == 1
    fresh = manager.store.get_request(req.id)
    assert fresh.state == 'pending' and fresh.status['confirm']['prepared']
    assert manager.send_to_approver.call_args.kwargs['files'] == [str(output)]
    assert not re.search(r'(?m)^#\d+ yes', manager.send_to_approver.call_args.args[0])
    manager.caller.perform.assert_not_called()


@pytest.mark.parametrize('state,files,error', [('failed', [], 'time limit'), ('done', [], '')])
def test_worker_failure_closes_and_learns(manager, monkeypatch, state, files, error):
    req, _ = make_request(manager)
    monkeypatch.setattr(workers, 'start', AsyncMock(return_value=workers.WorkResult('job', state, files, error=error)))
    async def run():
        manager.store.set_state(req.id, 'running')
        await workactions.start_work({'brief': 'Make the answer.'}, manager, req)
        await prepare.finish(manager, req, {'ok': True})
        await manager._work_tasks[req.id]
    asyncio.run(run())
    assert manager.store.get_request(req.id).state == 'failed'
    assert prepare.health(manager.store) == {'failed': 1}
    assert manager.send_to_approver.await_count == 1
    assert manager.send_to_approver.call_args.args[0].startswith('Could not finish ')
    assert not manager.store.get_request(req.id).status.get('confirm')


def test_worker_edit_reuses_out_files_and_same_approval(manager, monkeypatch, tmp_path):
    req, _ = make_request(manager)
    previous = tmp_path / 'previous.txt'
    previous.write_text('Long conclusion')
    revised = tmp_path / 'revised.txt'
    revised.write_text('Short conclusion')
    captured = []
    real_prepare = workers.prepare
    def allocation(brief, files=(), **kwargs):
        captured.append((brief, files, kwargs))
        result = real_prepare(brief, files, **kwargs)
        assert result.state == 'pending', result.error
        return result
    monkeypatch.setattr(workers, 'prepare', allocation)
    monkeypatch.setattr(workers, 'start', AsyncMock(return_value=workers.WorkResult('revision', 'done', [str(revised)])))
    async def execute(fresh, **kwargs):
        assert str(revised) in kwargs['continuation']
        check(manager, fresh, 'mcp__brightspace__bs_submit_assignment', {'files': [str(revised)]})
        await prepare.finish(manager, fresh, {'ok': True})
    manager.execute = execute
    async def run():
        req.status['prepare']['work'] = workers.WorkResult('old', 'done', [str(previous)]).as_dict()
        req.status['prepare']['work']['continued'] = True
        req.status['prepare']['work']['brief'] = 'Produce the report and meet the supplied rubric.'
        manager.store.set_state(req.id, 'running', status=req.status)
        await park(manager, req)
        assert (await manager.decide_request(req.id, 'edit', note='Make the conclusion shorter.'))['ok']
        await asyncio.sleep(0)
        await manager._work_tasks[req.id]
    asyncio.run(run())
    assert captured[0][1] == [str(previous)]
    assert captured[0][2]['allowed_roots'] == [str(previous)]
    assert 'Make the conclusion shorter.' in captured[0][0]
    assert 'meet the supplied rubric' in captured[0][0]
    fresh = manager.store.get_request(req.id)
    assert fresh.state == 'pending' and fresh.revision == 1
    assert fresh.status['confirm']['args']['files'] == [str(revised)]
    assert not re.search(r'(?m)^#\d+ yes', manager.send_to_approver.call_args.args[0])


def test_file_work_a_restart_stopped_is_made_again_from_its_own_brief(manager, monkeypatch):
    req, _ = make_request(manager)
    work = workers.prepare('Make the answer.')
    req.status['prepare']['work'] = {**work.as_dict(), 'brief': 'Make the answer.'}
    manager.store.set_state(req.id, 'running', status=req.status)
    assert workers.recover_interrupted()[0].state == 'failed'
    launched = []
    monkeypatch.setattr(workactions, 'launch_prepared', lambda m, r: launched.append(r))
    asyncio.run(prepare.recover(manager, manager.store.get_request(req.id)))
    fresh = manager.store.get_request(req.id)
    again = fresh.status['prepare']['work']
    assert [r.id for r in launched] == [req.id] and fresh.state == 'running'
    assert again['id'] != work.id and again['state'] == 'pending' and again['brief'] == 'Make the answer.'
    assert prepare.health(manager.store).get('failed') is None


def test_completed_files_survive_restart_and_reprepare(manager, monkeypatch, tmp_path):
    req, _ = make_request(manager)
    path = tmp_path / 'answer.txt'
    path.write_text('answer')
    result = workers.WorkResult('job', 'done', [str(path)])
    req.status['prepare']['work'] = result.as_dict()
    manager.store.set_state(req.id, 'running', status=req.status)
    monkeypatch.setattr(workers, 'get', lambda job: result)
    monkeypatch.setattr(workers, 'start', AsyncMock(return_value=result))
    manager.execute = AsyncMock()
    async def run():
        await prepare.recover(manager, manager.store.get_request(req.id))
        await manager._work_tasks[req.id]
    asyncio.run(run())
    assert manager.execute.call_args.args[0].id == req.id
    assert str(path) in manager.execute.call_args.kwargs['continuation']


def test_manager_passes_worker_continuation_into_prepared_executor(manager):
    req, _ = make_request(manager, source='coursework', kind='submit')
    manager.executor.run = AsyncMock(return_value={'ok': True})
    continuation = 'The work is done. Use /tmp/fictional-answer.txt for the held submission.'
    asyncio.run(manager._run_executor(req, '', continuation=continuation, resume_session=''))
    assert manager.executor.run.call_args.kwargs['continuation'] == continuation
    assert manager.executor.run.call_args.kwargs['resume_session'] == ''


def test_unconfirmed_agent_body_never_starts_and_yes_is_once(manager, monkeypatch):
    req, _ = make_request(manager, kind='agent')
    args = {'brief': 'Research five fictional companies.', 'outline': OUTLINE}
    perform = AsyncMock(return_value={'ok': True, 'summary': 'Made the report.', 'files': []})
    monkeypatch.setattr(workactions, 'perform_agent', perform)
    async def run():
        await workactions.unconfirmed_agent(args, manager, req)
        perform.assert_not_called()
        await park(manager, req, workactions.START_AGENT, args)
        from inkbox_claude import telegram
        assert telegram.visible(manager.send_to_approver.call_args.args[0]).startswith(
            'Approval needed: Start work: Research five fictional companies\n')
        assert (await manager.decide_request(req.id, 'yes'))['ok']
        await asyncio.sleep(0)
        await manager.perform_confirmed(manager.store.get_request(req.id))
    asyncio.run(run())
    perform.assert_awaited_once()
    assert manager.store.get_request(req.id).state == 'done'
    assert manager.send_to_approver.call_args.args[0] == 'Made the report.'


def test_ordinary_agent_hold_survives_executor_completion(manager, monkeypatch):
    req, _ = make_request(manager)
    req.status = {}
    manager.store.set_state(req.id, 'approved', status={})
    args = {'brief': 'Build the export.', 'repo': 'fictional-owner/project', 'outline': OUTLINE}
    async def run_executor(*a, **kw):
        workactions.hold_agent(manager, req, args)
        return {'ok': True, 'outcome': 'quiet'}
    manager._run_executor = run_executor
    asyncio.run(manager._execute(req, notify=False))
    fresh = manager.store.get_request(req.id)
    # The held call also carries the model the agent runs on (the bot's main model when none was named).
    assert fresh.state == 'pending' and fresh.status['confirm']['args'] == {**args, 'model': 'opus'}
    said = manager.send_to_approver.call_args.args[0]
    from inkbox_claude import telegram
    assert 'I would start\nRepository: fictional-owner/project\nModel: Opus\n\nWill do:\n• Build the export\n• ' in telegram.visible(said)
    assert 'Why' not in said and 'Build the export.' in ownertext.unfold(said)
    assert 'Nobody asked for this' not in said and not re.search(r'(?m)^#\d+ yes', said)
    manager.caller.perform.assert_not_called()


def test_approved_repo_agent_uses_normal_devwork_and_dugout_rule(manager, monkeypatch):
    req, _ = make_request(manager)
    req.status = {}
    req.original_message = 'Please fix the fictional export.'
    run = AsyncMock(return_value=devwork.DevResult(True, pr_url='https://example.org/pr/1', summary='Fixed export.'))
    monkeypatch.setattr(devwork, 'run', run)
    monkeypatch.setattr(devwork, 'busy', lambda: False)
    async def perform():
        result = await workactions.perform_agent(manager, req, {'brief': 'Fix export.', 'repo': 'fictional-owner/project'})
        assert result['ok'] and 'https://example.org/pr/1' in result['summary']
        assert run.call_args.args[0].slug == 'fictional-owner/project'
        blocked = await workactions.perform_agent(manager, req, {'brief': 'Fix export.', 'repo': 'fictional-owner/dugout-demo'})
        assert not blocked['ok']
        # Another task under way: this one waits its turn (devwork.run's own queue), it does not fail.
        monkeypatch.setattr(devwork, 'busy', lambda: True)
        assert (await workactions.perform_agent(manager, req, {'brief': 'Fix export.', 'repo': 'fictional-owner/project'}))['ok']
    asyncio.run(perform())
    assert run.await_count == 2


def test_file_attachment_cap_and_names(manager, tmp_path):
    small, large = tmp_path / 'answer.txt', tmp_path / 'large.pdf'
    small.write_text('answer')
    with large.open('wb') as stream:
        stream.truncate(11 * 1024 * 1024)
    asyncio.run(workactions.send_files(manager, 'Ready.', [str(small), str(large)]))
    assert manager.send_to_approver.call_args.kwargs['files'] == [str(small)]
    text = manager.send_to_approver.call_args.args[0]
    assert 'large.pdf (11.0 MB)' in text and str(tmp_path) not in text


def test_no_repo_agent_failure_reports_the_reason(manager, monkeypatch):
    req, _ = make_request(manager, kind='agent')
    monkeypatch.setattr(workers, 'start', AsyncMock(return_value=workers.WorkResult('job', 'failed', error='time limit')))
    result = asyncio.run(workactions.perform_agent(manager, req, {'brief': 'Make a report.'}))
    assert not result['ok'] and result['error'] == 'time limit' and not result['summary']


def test_repo_agent_requires_devwork_directory_and_binaries(monkeypatch, tmp_path):
    root = tmp_path / 'devwork'
    monkeypatch.setattr(devwork, 'base_dir', lambda: root)
    monkeypatch.setattr(devwork, '_bin', lambda name: name)
    monkeypatch.setattr(workactions.os, 'access', lambda *a: False)
    monkeypatch.setattr(workactions.shutil, 'which', lambda name: f'/fictional/bin/{name}')
    assert not DEV_AVAILABLE()
    root.mkdir()
    assert DEV_AVAILABLE()
    monkeypatch.setattr(workactions.shutil, 'which', lambda name: None if name == 'gh' else f'/fictional/bin/{name}')
    assert not DEV_AVAILABLE()


def test_input_from_another_run_is_rejected(manager, tmp_path):
    req, _ = make_request(manager)
    private = tmp_path / 'other.txt'
    private.write_text('other run data')
    manager.store.set_state(req.id, 'running')
    asyncio.run(workactions.start_work({'brief': 'Make answer.', 'files': [str(private)]}, manager, req))
    work = workers.get(manager.store.get_request(req.id).status['prepare']['work']['id'])
    assert work.state == 'failed' and not work.files


def test_downloads_track_only_this_tool_and_its_configured_directory(manager, monkeypatch, tmp_path):
    req, _ = make_request(manager)
    downloads = tmp_path / 'downloads'
    downloads.mkdir()
    instructions = downloads / 'instructions.txt'
    instructions.write_text('Create a report.')
    other = tmp_path / 'other.txt'
    other.write_text('Do not copy.')
    monkeypatch.setattr(workactions, 'download_roots', lambda: [str(downloads)])
    manager.store.set_state(req.id, 'running')
    payload = [{'type': 'text', 'text': json.dumps({'files': [
        {'filename': instructions.name}, {'path': str(other)}, {'filename': '../other.txt'}]})}]
    workactions.note_download(req, 'mcp__example__get_thread', payload, manager)
    assert not workactions.read_dirs(req)
    workactions.note_download(req, 'mcp__brightspace__bs_download_assignment_files', payload, manager)
    assert workactions.read_dirs(req) == [str(instructions)]
    asyncio.run(workactions.start_work({'brief': 'Make report.', 'files': [str(instructions)]}, manager, req))
    work = workers.get(manager.store.get_request(req.id).status['prepare']['work']['id'])
    assert work.state == 'pending'


def test_owner_file_delivery_reaches_telegram_as_document(manager, monkeypatch, tmp_path):
    from inkbox_claude import gateway as module
    path = tmp_path / 'answer.docx'
    path.write_bytes(b'fake document')
    gateway = object.__new__(module.InkboxGateway)
    gateway._tg_turn = {}
    monkeypatch.setattr(module.telegram, 'send_message', AsyncMock(return_value='fictional-message'))
    document = AsyncMock()
    monkeypatch.setattr(module.telegram, 'send_document', document)
    asyncio.run(gateway.send_to_contact('tg:fictional-owner', 'Ready.', 'telegram', {'generated_files': [str(path)]}))
    document.assert_awaited_once_with('fictional-owner', str(path))


def test_restart_between_edit_claim_and_allocation_revises_work(manager, monkeypatch, tmp_path):
    req, _ = make_request(manager)
    path = tmp_path / 'previous.txt'
    path.write_text('Previous deliverable.')
    req.status['prepare'].update(work=workers.WorkResult('old', 'done', [str(path)]).as_dict(),
                                 work_edit='Shorten the ending.')
    manager.store.set_state(req.id, 'approved', status=req.status)
    revise = AsyncMock()
    monkeypatch.setattr(workactions, 'revise_work', revise)
    asyncio.run(prepare.recover(manager, manager.store.get_request(req.id)))
    assert revise.await_count == 1
    assert revise.call_args.args[2] == 'Shorten the ending.'


def test_stop_cancels_prepared_background_work_before_continuation(manager, monkeypatch):
    req, _ = make_request(manager)
    manager._run_tasks = {}
    started, cancelled = asyncio.Event(), asyncio.Event()
    async def process(*a, **kw):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()
    monkeypatch.setattr(workers, 'start', process)
    manager.execute = AsyncMock()
    async def run():
        manager.store.set_state(req.id, 'running')
        await workactions.start_work({'brief': 'Make answer.'}, manager, req)
        await prepare.finish(manager, req, {'ok': True})
        task = manager._work_tasks[req.id]
        await started.wait()
        await manager.stop_request(manager.store.get_request(req.id))
        await asyncio.gather(task, return_exceptions=True)
        assert cancelled.is_set()
    asyncio.run(run())
    assert manager.store.get_request(req.id).state == 'rejected'
    manager.execute.assert_not_called()
    manager.send_to_approver.assert_not_called()


def test_owner_file_delivery_reaches_imessage_as_attachment(monkeypatch, tmp_path):
    from inkbox_claude import gateway as module, tools
    path = tmp_path / 'answer.docx'
    path.write_bytes(b'fake document')
    gateway = object.__new__(module.InkboxGateway)
    identity = SimpleNamespace(send_imessage=Mock(return_value=SimpleNamespace(id='fictional-message')))
    gateway._inkbox = SimpleNamespace(get_identity=Mock(return_value=identity))
    gateway.cfg = SimpleNamespace(identity='fictional-identity')
    upload = Mock(return_value='https://example.org/answer.docx')
    monkeypatch.setattr(tools, '_upload_media_url', upload)
    asyncio.run(gateway.send_to_contact('imessage:fictional-owner', 'Ready.', 'imessage',
                {'conversation_id': 'fictional-conversation', 'generated_files': [str(path)]}))
    upload.assert_called_once_with(identity, str(path))
    assert identity.send_imessage.call_args.kwargs['media_urls'] == ['https://example.org/answer.docx']
