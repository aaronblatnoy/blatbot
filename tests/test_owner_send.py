"""Owner send and signature boundaries, without a live Telegram session or mailbox."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import hosttools, jevagent, signature, tgread, tgsend
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.scopes import SCOPES, EXPLICIT_ONLY_SCOPES, OWNER_ONLY_SCOPES, tools_for

TOOL = 'mcp__host__telegram_send'
MAIL = 'mcp__cobalt-google__send_gmail_message'


def test_scope_outbound_recipient_and_owner_boundary(monkeypatch):
    assert SCOPES['telegram_write']['read'] is False
    assert 'telegram_write' in EXPLICIT_ONLY_SCOPES & OWNER_ONLY_SCOPES
    assert SCOPES['telegram_write']['tools'] == [TOOL]
    assert TOOL in tools_for(['telegram_write'])
    assert jevagent.is_outbound_message(TOOL, {'chat': 'Project team'})
    assert jevagent.is_write_tool(TOOL)
    assert jevagent.recipients_of({'chat': 'Project team'}) == ['Project team']
    fake = AsyncMock(return_value={'sent': True, 'message_id': 42})
    monkeypatch.setattr(tgsend, 'send', fake)
    async def run():
        result = await hosttools.telegram_send({'chat': 'Project team', 'text': 'Hello'})
        assert result.startswith('ERROR:')
        fake.assert_not_called()
        req = SimpleNamespace(id=5, chat_id=OWNER_THREAD, schedule_id=None)
        monkeypatch.setattr(jevagent, '_holds_send', lambda *a: True)
        async with jevagent.ToolBox(None, {}, request=req, is_commander=True) as box:
            with pytest.raises(RuntimeError, match='Held'):
                await box.call(TOOL, {'chat': 'Project team', 'text': 'Hello'})
        fake.assert_not_called()
        agent = jevagent.JevAgent(inkbox_server=None, router=None, mcp_config={})
        result = await agent.perform(TOOL, {'chat': 'Project team', 'text': 'Hello', 'reply_to': 7})
        assert result['ok'] and result['wrote']
        fake.assert_awaited_once_with('Project team', 'Hello', 7)
    asyncio.run(run())


def test_fake_subprocess_sender_uses_reader_transport_lock(monkeypatch, tmp_path):
    transport = tgread.SubprocessTransport(tmp_path)
    transport.python = tmp_path / 'python'
    transport.python.touch()
    active = 0
    calls = []
    class Process:
        returncode = 0
        async def communicate(self):
            nonlocal active
            active += 1
            assert active == 1
            await asyncio.sleep(.001)
            active -= 1
            return b'{"sent": true, "message_id": 42, "chats": []}', b''
    async def create(*args, **kwargs):
        calls.append(args)
        return Process()
    monkeypatch.setattr(tgread.asyncio, 'create_subprocess_exec', create)
    tgread.set_transport(transport)
    try:
        async def run():
            read, sent = await asyncio.gather(tgread.list_chats(), tgsend.send('Project team', 'Hello', 7))
            assert sent['sent'] and read['chats'] == []
        asyncio.run(run())
        assert len(calls) == 2 and any(c[2] == tgsend._SEND_SCRIPT for c in calls)
        assert 'server._entity' in tgsend._SEND_SCRIPT and 'parse_mode=None' in tgsend._SEND_SCRIPT
    finally:
        tgread.set_transport(None)


def test_sender_validation_and_timeout_no_retry(monkeypatch, tmp_path):
    transport = tgread.SubprocessTransport(tmp_path)
    call = AsyncMock(side_effect=tgread.ReaderError('timeout'))
    monkeypatch.setattr(transport, '_run', call)
    tgread.set_transport(transport)
    try:
        async def run():
            assert 'error' in await tgsend.send('', 'hello')
            assert 'error' in await tgsend.send('Project team', '')
            assert 'error' in await tgsend.send('Project team', 'Hello', -1)
            call.assert_not_called()
            assert 'error' in await tgsend.send('Project team', 'Hello')
            assert call.await_count == 1
        asyncio.run(run())
    finally:
        tgread.set_transport(None)


def test_signature_transform_idempotent_optional_and_other_accounts(monkeypatch, tmp_path):
    path = tmp_path / 'signature.html'
    path.write_text('<div class="gmail_signature">Example signature</div>')
    monkeypatch.setenv('COBALT_SIGNATURE_HTML', str(path))
    args = {'body': 'Hello <team>\n\nThanks', 'to': 'dana@example.org'}
    result = signature.apply(MAIL, args)
    assert args['body'] == 'Hello <team>\n\nThanks'
    assert result['body_format'] == 'html' and result['include_signature'] is False
    assert 'Hello &lt;team&gt;' in result['body'] and '<div><br></div>' in result['body']
    assert result['body'].endswith(path.read_text())
    assert signature.apply(MAIL, result) == result
    assert signature.apply('mcp__cobalt-google__draft_gmail_message', args) == result
    assert signature.apply('mcp__other-google__send_gmail_message', args) is args
    assert signature.apply(MAIL, {**args, 'forward_message_id': 'mail-a'})['body'] == args['body']
    html = signature.apply(MAIL, {'body_format': 'html', 'body': '<p>Hello</p><div>CONFIDENTIALITY NOTICE private</div>'})
    assert 'CONFIDENTIALITY' not in html['body'] and html['body'].startswith('<p>Hello</p>')
    path.unlink()
    assert signature.apply(MAIL, args) is args
    monkeypatch.delenv('COBALT_SIGNATURE_HTML')
    assert signature.apply(MAIL, args) is args


def test_signature_only_on_allowed_hook_and_confirmed_perform(monkeypatch, tmp_path):
    path = tmp_path / 'signature.html'
    path.write_text('<div>Example signature</div>')
    monkeypatch.setenv('COBALT_SIGNATURE_HTML', str(path))
    args = {'body': 'Hello'}
    denied = {'hookSpecificOutput': {'permissionDecision': 'deny'}}
    assert signature.hook_result(denied, MAIL, args) == denied
    deferred = {'hookSpecificOutput': {'permissionDecision': 'defer'}}
    assert signature.hook_result(deferred, MAIL, args) == deferred
    allowed = signature.hook_result({'hookSpecificOutput': {'permissionDecision': 'allow'}}, MAIL, args)
    assert allowed['hookSpecificOutput']['updatedInput'] == signature.apply(MAIL, args)
    calls = []
    class Box:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def call(self, tool, args):
            calls.append((tool, args))
            return 'sent'
    monkeypatch.setattr(jevagent, 'ToolBox', Box)
    result = asyncio.run(jevagent.JevAgent(inkbox_server=None, router=None).perform(MAIL, args))
    assert result['ok'] and calls[0][1]['body'].endswith(path.read_text())


def test_no_automatic_telegram_identity_grants(monkeypatch):
    from inkbox_claude.gate.manager import GateSession, GateSessionManager
    from inkbox_claude.gate.scopes import NO_AUTOMATIC_SCOPES
    assert 'telegram_write' in NO_AUTOMATIC_SCOPES
    owner = SimpleNamespace(is_approver=lambda: True)
    assert 'telegram_write' not in GateSession._standing_scopes(owner)
    request = SimpleNamespace(scopes=[])
    monkeypatch.setattr('inkbox_claude.gate.wording.denied_scopes', lambda status: ['telegram_write'])
    assert 'telegram_write' not in GateSessionManager._blanket_grant_scopes(
        SimpleNamespace(), request, {'denied_scopes': ['telegram_write']})


def test_telegram_call_reaches_ordinary_send_hold():
    from inkbox_claude.gate import permhook
    req = SimpleNamespace(status={}, schedule_id=None, scopes=['telegram_write'], sender='owner@example.org', chat_id=OWNER_THREAD)
    decision, _, kind = permhook.decide(req, TOOL, {'chat': 'Project team', 'text': 'Hello'}, [TOOL],
        from_owner=True, protected=[], manager=None, confirm_sends=True, owner_handle=lambda *a: False)
    assert (decision, kind) == ('defer', 'send')


def test_executor_hook_updates_ordinary_draft_but_defers_unsigned_send(monkeypatch, tmp_path):
    from tests.test_schedule_executor import make_request, ScriptedQuery, run_with_script
    path = tmp_path / 'signature.html'
    path.write_text('<div>Example signature</div>')
    monkeypatch.setenv('COBALT_SIGNATURE_HTML', str(path))
    monkeypatch.setenv('GATE_NATIVE_DEFER', '1')
    monkeypatch.setenv('GATE_CONFIRM_SENDS', '1')
    draft = 'mcp__cobalt-google__draft_gmail_message'
    req = make_request(chat_id=OWNER_THREAD, scopes=['cobalt_google_write'])
    scripted = ScriptedQuery([{'closing_texts': ['Done.']}])
    ex, _ = run_with_script(monkeypatch, req, scripted, from_owner=True)
    hook = scripted.captured_options.hooks['PreToolUse'][0].hooks[0]
    args = {'to': 'dana@example.org', 'body': 'Hello', 'subject': 'Project'}
    async def run():
        allowed = await hook({'tool_name': draft, 'tool_input': args}, 'draft-a', None)
        assert allowed['hookSpecificOutput']['permissionDecision'] == 'allow'
        assert allowed['hookSpecificOutput']['updatedInput']['body'].endswith(path.read_text())
        held = await hook({'tool_name': MAIL, 'tool_input': args}, 'send-a', None)
        assert held['hookSpecificOutput']['permissionDecision'] == 'defer'
        assert 'updatedInput' not in held['hookSpecificOutput']
    asyncio.run(run())
    assert args['body'] == 'Hello'


def test_host_only_scope_sync_avoids_external_tools(monkeypatch, tmp_path):
    import json
    from inkbox_claude import scopes_cli
    from inkbox_claude.gate import scopes
    path = tmp_path / 'scopes.resolved.json'
    monkeypatch.setattr(scopes, 'RESOLVED_PATH', path)
    network = AsyncMock(side_effect=AssertionError('external sync must not run'))
    monkeypatch.setattr(scopes_cli, '_sync', network)
    assert scopes_cli._do_sync(host_only=True) == 1  # external patterned scopes are absent in this isolated snapshot
    network.assert_not_called()
    assert TOOL in json.loads(path.read_text())['host']
