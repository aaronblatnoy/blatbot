"""A message from his own Telegram account carries files, and what reaches a person on Telegram comes from him.

The owner, 2026-12-29. A colleague asked him on Telegram for a list; the assistant built the spreadsheet and drafted an
email with it. "this should have been on telegram." "if someone hits me up on telegram, send them the thing on
telegram." "blatbot should be able to send things from me on telegram on my behalf", "not just from blatbot", "from
me". And where that belongs: "that would more so be something within the run, not necessarily an outbox thing ...
kinda like sending an email from me."

Two things were in the way: the tool that sends from his account took words only, so a reply with a file had nowhere to
go but email; and the assistant's own send tool told every run that the Telegram tools "have nothing to do with
sending".

Invented people only; nothing is sent anywhere."""
import asyncio
import json

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import hosttools, outcomes, prepare, replyfiles, tgread, tgsend, workers
from tests.test_prepare import CHAT_ITEM, check, make_chat_request, manager  # noqa: F401


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A worker's folder with one finished file in its out folder, and a file that is nobody's to send."""
    root = (tmp_path / 'work').resolve()
    out = root / ('a' * 32) / 'out'
    out.mkdir(parents=True)
    made = out / 'Harbor_list.xlsx'
    made.write_bytes(b'rows')
    other = tmp_path / 'notes' / 'private.txt'
    other.parent.mkdir()
    other.write_text('not for anyone')
    monkeypatch.setattr(workers, '_root', lambda: root)
    monkeypatch.setattr(replyfiles, 'stored_roots', lambda: [])
    return made.resolve(), other.resolve()


class FakeTransport(tgread.SubprocessTransport):
    def __init__(self):
        self.calls = []

    async def _run(self, script, args, timeout=None):
        self.calls.append((args, timeout))
        return {'sent': True, 'message_id': 7, 'message_ids': [7], 'files': len(args.get('files') or [])}


@pytest.fixture
def transport(monkeypatch):
    t = FakeTransport()
    monkeypatch.setattr(tgread, '_get_transport', lambda: t)
    return t


# ---------------------------------------------------------------------------------------------
# which files his account may carry
# ---------------------------------------------------------------------------------------------

def test_a_file_a_worker_made_or_the_assistant_holds_may_go_and_no_other(work, tmp_path, monkeypatch):
    made, other = work
    assert tgsend.allowed_files([str(made)]) == [str(made)]
    assert tgsend.allowed_files([{'path': str(made), 'name': 'Harbor_list.xlsx'}]) == [str(made)]
    assert tgsend.allowed_files(None) == [] and tgsend.allowed_files([]) == []
    for bad in ([str(other)], [str(made.parent / 'missing.xlsx')], [''], 'Harbor_list.xlsx',
                [str(made.parent.parent / 'in' / 'Harbor_list.xlsx')]):
        with pytest.raises(ValueError):
            tgsend.allowed_files(bad)
    link = made.parent / 'link.txt'
    link.symlink_to(other)
    with pytest.raises(ValueError):
        tgsend.allowed_files([str(link)])            # a link out of the work folder is the file it points at
    with pytest.raises(ValueError):
        tgsend.allowed_files([str(made)] * (tgsend.FILES_MAX + 1))
    held = tmp_path / 'kept' / 'photo.png'
    held.parent.mkdir()
    held.write_bytes(b'x')
    monkeypatch.setattr(replyfiles, 'stored_roots', lambda: [held.parent.resolve()])
    assert tgsend.allowed_files([str(held)]) == [str(held.resolve())]


# ---------------------------------------------------------------------------------------------
# the send
# ---------------------------------------------------------------------------------------------

def test_his_words_and_the_file_go_in_one_send_from_his_account(work, transport):
    made, _other = work
    out = asyncio.run(tgsend.send('4242', 'Here is the list.', None, [str(made)]))
    assert out['sent'] and out['files'] == 1
    args, timeout = transport.calls[0]
    assert args == {'chat': '4242', 'text': 'Here is the list.', 'reply_to': None, 'files': [str(made)]}
    assert timeout == tgsend.FILE_TIMEOUT_S
    asyncio.run(tgsend.send('4242', '', None, [str(made)]))             # a file with no words still goes
    assert transport.calls[1][0]['text'] == '' and transport.calls[1][0]['files'] == [str(made)]
    asyncio.run(tgsend.send('4242', 'just words'))
    assert 'files' not in transport.calls[2][0] and transport.calls[2][1] is None


def test_a_send_that_may_not_go_sends_nothing(work, transport):
    _made, other = work
    assert 'not a file the assistant holds' in asyncio.run(tgsend.send('4242', 'x', None, [str(other)]))['error']
    assert asyncio.run(tgsend.send('4242', '   '))['error'] and asyncio.run(tgsend.send('', 'x'))['error']
    assert transport.calls == []


def test_words_that_went_without_their_file_are_said_so(work, monkeypatch):
    made, _other = work

    class Half(FakeTransport):
        async def _run(self, script, args, timeout=None):
            return {'sent': True, 'message_id': 7, 'message_ids': [7], 'files': 0, 'files_failed': 'FloodWaitError'}
    monkeypatch.setattr(tgread, '_get_transport', lambda: Half())
    out = asyncio.run(tgsend.send('4242', 'words too long for a caption', None, [str(made)]))
    assert 'words were sent but the file was not' in out['error'] and 'only the file' in out['error']


def test_the_tool_takes_files_and_sends_only_for_him(work, transport):
    made, _other = work
    assert 'files' in hosttools.TELEGRAM_SEND_SCHEMA['properties']
    call = {'chat': '4242', 'text': 'Here is the list.', 'files': [str(made)]}
    refused = asyncio.run(hosttools.telegram_send(call, owner_asked=False))
    assert refused.startswith('ERROR') and transport.calls == []
    sent = json.loads(asyncio.run(hosttools.telegram_send(call, owner_asked=True)))
    assert sent['sent'] and transport.calls[0][0]['files'] == [str(made)]


# ---------------------------------------------------------------------------------------------
# what a run is told, and the card he gets
# ---------------------------------------------------------------------------------------------

def test_a_run_is_told_what_they_asked_for_on_telegram_goes_back_there_from_him(manager):
    req = make_chat_request(manager, CHAT_ITEM)
    assert 'mcp__host__telegram_send' in req.prompt and 'its path goes in files' in req.prompt
    assert 'never by email unless they asked for an email' in req.prompt
    said = outcomes.SEND_MESSAGE_DESCRIPTION
    assert 'mcp__host__telegram_send sends it from his own account, files included' in said
    assert 'nothing to do with sending' not in said


def test_the_card_for_a_held_reply_with_a_file_names_the_file(manager, work):
    made, _other = work
    req = make_chat_request(manager, CHAT_ITEM)
    manager.store.set_state(req.id, 'running')
    args = {'chat': '4242', 'text': 'Here is the list.', 'files': [str(made)]}
    assert check(manager, req, 'mcp__host__telegram_send', args)[0] == 'deny'
    assert manager.store.get_request(req.id).status['prepare']['held']['args']['files'] == [str(made)]
    asyncio.run(prepare.finish(manager, req, {'ok': True, 'outcome': 'quiet'}))
    shown = telegram.visible(manager.send_to_approver.call_args.args[0])
    assert 'I would send\nTo: Dana Whitfield\nOn: Telegram' in shown
    assert 'Message: Here is the list.' in shown and 'File: Harbor_list.xlsx' in shown
    assert str(made.parent) not in shown and 'aaaaaaaa' not in shown


def test_a_file_his_account_may_not_carry_is_refused_before_anything_is_held(manager, work):
    _made, other = work
    req = make_chat_request(manager, CHAT_ITEM)
    manager.store.set_state(req.id, 'running')
    decision = check(manager, req, 'mcp__host__telegram_send', {'chat': '4242', 'text': 'x', 'files': [str(other)]})
    assert decision[0] == 'deny' and 'not a file the assistant holds' in decision[1]
    assert not manager.store.get_request(req.id).status['prepare'].get('held')
