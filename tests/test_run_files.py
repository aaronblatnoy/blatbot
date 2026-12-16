"""Offline regression tests for one-call file replies and honest attachments."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude import filestore
from inkbox_claude.gate import artifactguard as guard, ledgerfiles, outcomes, jevagent


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.delenv('TELEGRAM_LEDGER', raising=False)
    monkeypatch.setenv('FILE_STORE', '1')
    monkeypatch.setenv('FILE_STORE_DIR', str(tmp_path / 'store'))
    work = tmp_path / 'work'
    work.mkdir()
    req = SimpleNamespace(id=19, status={}, chat_id='tg:1234', mode='telegram',
                          schedule_id=None, original_message='Send the files')
    sent = []
    async def send(*args, **kwargs):
        sent.append((args, kwargs))
        return {'id': 'sent'}
    manager = SimpleNamespace(_asked_by_owner=lambda r: True, send=send,
                              executor=SimpleNamespace(cwd=str(work), protected=[]))
    guard.bind(req, str(work))
    monkeypatch.setattr(outcomes, '_to_requester', lambda *a: {
        'target': '1234', 'record': req.chat_id, 'mode': req.mode,
        'meta': {'telegram_chat_id': '1234'}, 'requester': True, 'owner': True})
    return req, manager, work, sent


@pytest.mark.parametrize('name,key', [('photo.png', 'generated_images'), ('clip.mp4', 'generated_videos'),
                                      ('memo.pdf', 'generated_files'), ('clip.mov', 'generated_files')])
def test_path_reply_stores_original_and_routes_kind_with_caption(run, name, key):
    req, manager, work, sent = run
    source = work / name
    source.write_bytes(b'original file')
    reply = asyncio.run(ledgerfiles.post({'path': name, 'caption': 'Here it is', 'to': 'elsewhere'}, manager, req))
    assert reply.startswith('Posted')
    args, kwargs = sent[0]
    assert args[:3] == ('1234', 'Here it is', 'telegram')
    assert kwargs == {'chat_id': req.chat_id, 'record': False, 'kind': 'reply'}
    assert Path(args[3][key][0]).read_bytes() == b'original file'
    source.unlink()
    assert Path(args[3][key][0]).read_bytes() == b'original file'
    assert len(filestore.load_index()) == 1


def test_path_rejects_outside_symlink_missing_directory_and_nonowner(run):
    req, manager, work, sent = run
    outside = work.parent / 'private.txt'
    outside.write_text('not in work')
    (work / 'link.txt').symlink_to(outside)
    for name in (str(outside), '../private.txt', 'link.txt'):
        assert 'outside' in asyncio.run(ledgerfiles.post({'path': name}, manager, req))
    for name in ('missing.txt', '.'):
        assert 'not a regular file' in asyncio.run(ledgerfiles.post({'path': name}, manager, req))
    manager._asked_by_owner = lambda r: False
    assert "owner's own request" in asyncio.run(ledgerfiles.post({'path': 'x'}, manager, req))
    assert not sent


def test_recorded_download_outside_cwd_is_replyable(run):
    req, manager, work, sent = run
    path = work.parent / 'download.pdf'
    path.write_bytes(b'download')
    guard.note(req, manager, 'mcp__mail__download_attachment', {}, {'path': str(path)})
    assert 'Posted' in asyncio.run(ledgerfiles.post({'path': str(path)}, manager, req))
    assert len(sent) == 1


def test_oversize_refusal_and_send_failure_are_plain(run):
    req, manager, work, sent = run
    path = work / 'large.pdf'
    with path.open('wb') as f:
        f.truncate(51 * 1024 * 1024)
    assert '50 MB telegram' in asyncio.run(ledgerfiles.post({'path': str(path)}, manager, req))
    assert not sent and not filestore.load_index()
    path.write_bytes(b'small')
    async def fail(*a, **kw):
        raise RuntimeError('provider rejected')
    manager.send = fail
    assert 'Could not post' in asyncio.run(ledgerfiles.post({'path': str(path)}, manager, req))


@pytest.mark.parametrize('tool,args', [
    ('mcp__host__render_image', {'svg': '<svg>No deals</svg>'}),
    ('Write', {'file_path': 'picture.png', 'content': 'No deals'}),
    ('Bash', {'command': "python make.py 'picture.png'"}),
])
def test_generated_screenshot_refused_for_post_and_external_draft(run, tool, args):
    req, manager, work, sent = run
    path = work / 'picture.png'
    path.write_bytes(b'pixels')
    guard.note(req, manager, tool, args, {'text': f'Rendered PNG: {path}\nLook at it.'})
    assert 'not captured' in asyncio.run(ledgerfiles.post({'path': str(path), 'caption': 'Screenshot'}, manager, req))
    assert 'not captured' in guard.refusal(req, manager, 'mcp__mail__create_draft',
                                         {'attachments': [str(path)], 'body': 'Screenshot', 'to': 'reader@example.test'})
    assert not sent


def test_browser_screenshot_allowed_but_overwrite_refused(run):
    req, manager, work, sent = run
    path = work / 'page.png'
    path.write_bytes(b'browser image')
    guard.note(req, manager, 'mcp__playwright__browser_take_screenshot', {'filename': 'page.png'}, {'ok': True})
    assert 'Posted' in asyncio.run(ledgerfiles.post({'path': str(path), 'caption': 'Screenshot'}, manager, req))
    path.write_bytes(b'code changed image')
    assert 'not captured' in asyncio.run(ledgerfiles.post({'path': str(path), 'caption': 'Screenshot'}, manager, req))
    assert len(sent) == 1


def test_illustration_not_called_screenshot_and_downloaded_image_allowed(run):
    req, manager, work, sent = run
    path = work / 'art.png'
    path.write_bytes(b'pixels')
    guard.note(req, manager, 'mcp__host__render_image', {}, {'path': str(path)})
    assert 'Posted' in asyncio.run(ledgerfiles.post({'path': str(path), 'caption': 'Illustration'}, manager, req))
    guard.note(req, manager, 'mcp__mail__download_attachment', {}, {'path': str(path)})
    assert 'Posted' in asyncio.run(ledgerfiles.post({'path': str(path), 'caption': 'Screenshot supplied by sender'}, manager, req))


@pytest.mark.parametrize('phrase', ['No deals', 'No results', 'Nothing to show'])
def test_empty_external_attachment_waits_for_owner_notice(run, monkeypatch, phrase):
    req, manager, work, sent = run
    path = work / 'table.png'
    path.write_bytes(b'pixels')
    guard.note(req, manager, 'mcp__host__render_image', {'svg': f'<text>{phrase}</text>'}, {'path': str(path)})
    args = {'attachments': [str(path)], 'to': 'reader@example.test', 'body': 'Report'}
    assert 'Tell the owner' in guard.refusal(req, manager, 'mcp__mail__create_draft', args)
    assert 'Posted' in asyncio.run(ledgerfiles.post({'path': str(path)}, manager, req))
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: {'owner': True})
    guard.note(req, manager, 'mcp__host__send_message', {'text': phrase}, 'Held for approval')
    assert guard.refusal(req, manager, 'mcp__mail__create_draft', args)
    guard.note(req, manager, 'mcp__host__send_message', {'text': phrase}, 'Sent to owner.')
    assert not guard.refusal(req, manager, 'mcp__mail__create_draft', args)


def test_empty_browser_capture_uses_page_result_not_pixels(run):
    req, manager, work, sent = run
    path = work / 'page.png'
    path.write_bytes(b'opaque image')
    guard.note(req, manager, 'mcp__playwright__browser_snapshot', {}, {'text': 'No results'})
    guard.note(req, manager, 'mcp__playwright__browser_take_screenshot', {'filename': str(path)}, {'ok': True})
    args = {'files': [str(path)], 'to': 'reader@example.test'}
    assert 'no results' in guard.refusal(req, manager, 'mcp__mail__send_email', args)
    guard.note(req, manager, 'mcp__playwright__browser_snapshot', {}, {'text': 'Two results'})
    guard.note(req, manager, 'mcp__playwright__browser_take_screenshot', {'filename': str(path)}, {'ok': True})
    assert not guard.refusal(req, manager, 'mcp__mail__send_email', args)


def test_toolbox_records_and_refuses_before_provider(run, monkeypatch):
    req, manager, work, sent = run
    path = work / 'picture.png'
    path.write_bytes(b'pixels')
    box = jevagent.ToolBox(None, {}, manager=manager, request=req)
    calls = []
    async def provider(name, args, retry):
        calls.append(name)
        return {'path': str(path)}
    monkeypatch.setattr(box, '_call_impl', provider)
    asyncio.run(box.call('mcp__host__render_image', {}))
    with pytest.raises(RuntimeError, match='not captured'):
        asyncio.run(box.call('mcp__mail__create_draft', {'files': [str(path)], 'body': 'Screenshot'}))
    assert calls == ['mcp__host__render_image']


def test_schema_and_instructions_explain_direct_reply_and_real_screenshots():
    assert {'path', 'stored_name', 'caption'} <= ledgerfiles.POST_SCHEMA['properties'].keys()
    assert 'no extra scope' in ledgerfiles.POST_DESCRIPTION
    assert 'no mail workaround' in ledgerfiles.guidance()
    assert 'Never draw, render or compose' in guard.RULE
    assert 'ask the owner' in guard.RULE


def test_whatsapp_uploads_documents_and_clips(tmp_path):
    from inkbox_claude import whatsapp
    uploaded, sent = [], []
    def upload(**kwargs):
        uploaded.append(kwargs)
        return SimpleNamespace(id=f'upload-{len(uploaded)}')
    def send(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(id='message-1')
    gw = SimpleNamespace(_identity=SimpleNamespace(id='test', upload_whatsapp_media=upload, send_whatsapp=send))
    pdf, clip = tmp_path / 'memo.pdf', tmp_path / 'clip.mp4'
    pdf.write_bytes(b'pdf')
    clip.write_bytes(b'clip')
    asyncio.run(whatsapp.send(gw, 'test-chat', 'Files', {'whatsapp_to': '+15550000100',
        'generated_files': [str(pdf)], 'generated_videos': [str(clip)]}))
    assert {x['filename'] for x in uploaded} == {'memo.pdf', 'clip.mp4'}
    assert {x['content_type'] for x in uploaded} == {'application/pdf', 'video/mp4'}
    assert len(sent[0]['media_ids']) == 2


def test_executor_offers_scopeless_reply_and_runs_provenance_hooks(tmp_path, monkeypatch):
    from tests.test_schedule_executor import make_request, ScriptedQuery
    from inkbox_claude.gate import executor as exmod
    req = make_request(scopes=[], original_message='Show screenshot')
    scripted = ScriptedQuery([{'closing_texts': ['Done.']}])
    monkeypatch.setattr(exmod, 'query', scripted)
    monkeypatch.setenv('FILE_STORE', '1')
    monkeypatch.delenv('TELEGRAM_LEDGER', raising=False)
    ex = exmod.Executor(mcp_server=None, cwd=str(tmp_path))
    asyncio.run(ex.run(req, from_owner=True))
    opts = scripted.captured_options
    assert ledgerfiles.POST_TOOL in opts.allowed_tools
    assert guard.RULE in opts.system_prompt['append']
    path = tmp_path / 'fake.png'
    path.write_bytes(b'fake')
    async def check():
        for matcher in opts.hooks['PostToolUse']:
            for hook in matcher.hooks:
                await hook({'tool_name': 'mcp__host__render_image', 'tool_input': {'svg': '<svg/>'},
                            'tool_response': {'path': str(path)}}, 'render-1', None)
        first = opts.hooks['PreToolUse'][0].hooks[0]
        allowed = await first({'tool_name': ledgerfiles.POST_TOOL, 'tool_input': {'path': str(tmp_path / 'memo.pdf')}}, 'reply-1', None)
        assert allowed['hookSpecificOutput']['permissionDecision'] == 'allow'
        answer = await first({'tool_name': ledgerfiles.POST_TOOL, 'tool_input': {'path': str(path), 'caption': 'Screenshot'}}, 'post-1', None)
        assert answer['hookSpecificOutput']['permissionDecision'] == 'deny'
        assert 'not captured' in answer['hookSpecificOutput']['permissionDecisionReason']
    asyncio.run(check())


def test_computed_code_output_filename_is_tracked(run, monkeypatch):
    req, manager, work, sent = run
    box = jevagent.ToolBox(None, {}, manager=manager, request=req)
    async def provider(*args):
        (work / 'computed.png').write_bytes(b'code image')
        return 'Done'
    monkeypatch.setattr(box, '_call_impl', provider)
    asyncio.run(box.call('Bash', {'command': 'python renderer.py'}))
    assert 'not captured' in guard.refusal(req, manager, ledgerfiles.POST_TOOL,
        {'path': str(work / 'computed.png'), 'caption': 'Screenshot'})


def test_handoff_materializes_previously_indexed_temporary_copy(run):
    req, manager, work, sent = run
    old = work / 'old.pdf'
    old.write_bytes(b'same bytes')
    stored = filestore.add(path=str(old), original_name=old.name, channel='telegram', chat_id=req.chat_id)
    old.unlink()
    current = work / 'new.pdf'
    current.write_bytes(b'same bytes')
    assert 'Posted' in asyncio.run(ledgerfiles.post({'path': str(current)}, manager, req))
    current.unlink()
    assert Path(filestore.file_path(stored)).read_bytes() == b'same bytes'


def test_empty_structured_render_data_requires_notice_and_is_request_local(run):
    req, manager, work, sent = run
    path = work / 'table.png'
    path.write_bytes(b'image')
    guard.note(req, manager, 'mcp__report__render_table', {'rows': []}, {'path': str(path)})
    args = {'files': [str(path)], 'to': 'reader@example.test'}
    assert guard.refusal(req, manager, 'mcp__mail__create_draft', args)
    other = SimpleNamespace(id=20, status={}, original_message='Send files')
    assert not guard.refusal(other, manager, 'mcp__mail__create_draft', args)


def test_failed_browser_call_cannot_relabel_generated_image(run):
    req, manager, work, sent = run
    path = work / 'image.png'
    path.write_bytes(b'image')
    guard.note(req, manager, 'mcp__host__render_image', {}, {'path': str(path)})
    guard.note(req, manager, 'mcp__playwright__browser_take_screenshot', {'filename': str(path)}, {'isError': True})
    assert guard.refusal(req, manager, ledgerfiles.POST_TOOL, {'path': str(path), 'caption': 'Screenshot'})


def test_plain_empty_notice_unlocks_only_the_named_artifact(run, monkeypatch):
    req, manager, work, sent = run
    for name in ('first.png', 'second.png'):
        path = work / name
        path.write_bytes(name.encode())
        guard.note(req, manager, 'mcp__host__render_image', {'svg': '<text>No results</text>'}, {'path': str(path)})
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: {'owner': True})
    guard.note(req, manager, 'mcp__host__send_message', {'text': 'first.png is empty.'}, 'Sent to owner.')
    assert not guard.refusal(req, manager, 'mcp__mail__create_draft', {'files': [str(work / 'first.png')]})
    assert guard.refusal(req, manager, 'mcp__mail__create_draft', {'files': [str(work / 'second.png')]})


def test_local_path_reply_works_when_ledger_mode_is_enabled(run, monkeypatch):
    req, manager, work, sent = run
    monkeypatch.setenv('TELEGRAM_LEDGER', '1')
    monkeypatch.setenv('LEDGER_FILES', '1')
    path = work / 'memo.pdf'
    path.write_bytes(b'pdf')
    assert 'Posted' in asyncio.run(ledgerfiles.post({'path': str(path), 'caption': 'Memo'}, manager, req))
    assert sent[0][0][1] == 'Memo'


def test_mixed_task_does_not_mislabel_an_illustration_but_renaming_cannot_hide_provenance(run):
    req, manager, work, sent = run
    req.original_message = 'Send a screenshot and an illustration'
    path = work / 'diagram.png'
    path.write_bytes(b'drawn image')
    guard.note(req, manager, 'mcp__host__render_image', {}, {'path': str(path)})
    assert not guard.refusal(req, manager, ledgerfiles.POST_TOOL, {'path': str(path), 'caption': 'Illustration'})
    alias = work / 'renamed.bin'
    alias.write_bytes(path.read_bytes())
    assert 'not captured' in guard.refusal(req, manager, ledgerfiles.POST_TOOL, {'path': str(alias), 'caption': 'Screenshot'})
