"""The owner's raw conversation window spans channels; every shared chat is isolated."""
import asyncio
import time

import pytest

from inkbox_claude.gate import manager as gm
from inkbox_claude.gate.router import RouterOutput
from test_group_plain_talk import _manager, _group_meta, OWNER_TG, APPROVER_CONV
from test_owner_deferral import group


def owner_surface(m, mode):
    m.approver_phone = '+15555550123'
    if mode == 'telegram':
        return m.get('tg:' + OWNER_TG), {'telegram_user_id': OWNER_TG, 'telegram_chat_id': OWNER_TG,
                                       'sender': 'telegram:' + OWNER_TG, 'conversation_kind': 'direct'}
    if mode == 'imessage':
        return m.get(APPROVER_CONV), {'conversation_id': APPROVER_CONV, 'sender': m.approver_phone}
    if mode == 'console':
        return m.get(gm.CONSOLE_CHAT), {'_console_owner': True, 'sender': 'Aaron'}
    return m.get(mode + ':owner'), {'sender': m.approver_phone, 'conversation_kind': 'direct'}


def seed(m):
    s = group(m)
    m.store.add_message(s.chat_id, 'inbound', 'What may we do?', 'telegram')
    m.store.add_message(s.chat_id, 'outbound', "I can't share that without Aaron.", 'telegram')
    m.store.set_thread('mail-thread', 'idle', 'email', {'subject': 'Planning', 'contact': {'name': 'Mark'}})
    m.store.add_message('mail-thread', 'inbound', 'The launch is Friday.', 'email')
    return s


@pytest.mark.parametrize('mode', ['telegram', 'imessage', 'whatsapp', 'console'])
def test_owner_router_and_run_receive_other_surfaces(tmp_path, mode):
    m, _ = _manager(tmp_path, '')
    seed(m)
    m.router.next = RouterOutput(reply='I have the context.')
    session, meta = owner_surface(m, mode)
    async def go():
        await session.handle_inbound('What did Mark say?', mode, meta)
        call = m.router.calls[-1]
        raw = '\n'.join(r['text'] for r in call['history'])
        assert '[Telegram · Corgi NYC Team Chat] Sean Parnell: What may we do?' in raw
        assert '[Telegram · Corgi NYC Team Chat] Blatbot:' in raw
        assert '[Email · Planning] Mark: The launch is Friday.' in raw
        task = m.store.create_task('context test')
        prompt = session.build_task_prompt('Tell me', call['history'], task)
        assert '[Telegram · Corgi NYC Team Chat]' in prompt
        assert 'The launch is Friday.' in prompt
    asyncio.run(go())


def test_a_text_from_the_owners_number_is_not_the_owner_and_sees_no_other_chats(tmp_path):
    """An SMS sender number can be spoofed, so SMS is never an owner surface. This case was in the
    list above for one night (2026-12-12), which handed every chat's recent messages, and approval
    power, to whoever texts from Aaron's number."""
    m, _ = _manager(tmp_path, '')
    seed(m)
    m.router.next = RouterOutput(reply='Hello.')
    session, meta = owner_surface(m, 'sms')
    asyncio.run(session.handle_inbound('What did Mark say?', 'sms', meta))
    assert not session.is_approver()
    assert session.owner_context() == []
    raw = str(m.router.calls[-1]['history'])
    assert 'launch' not in raw and 'Corgi NYC' not in raw
    prompt = session.build_task_prompt('Tell me', [], m.store.create_task('private'))
    assert 'launch' not in prompt and 'ACROSS SURFACES' not in prompt


@pytest.mark.parametrize('owner_in_group', [False, True])
def test_shared_chat_never_receives_other_surfaces(tmp_path, owner_in_group, monkeypatch):
    monkeypatch.setenv('GATE_GROUP_PLAIN_TALK', '0')
    m, _ = _manager(tmp_path, '')
    seed(m)
    m.router.next = RouterOutput(reply='Hello.')
    meta = _group_meta(OWNER_TG if owner_in_group else '4242')
    s = m.get('tg:-200')
    asyncio.run(s.handle_inbound('Hi there', 'telegram', meta))
    raw = str(m.router.calls[-1]['history'])
    assert 'launch' not in raw and 'Corgi NYC' not in raw
    assert s.owner_context() == []
    prompt = s.build_task_prompt('Hi', [], m.store.create_task('private'))
    assert 'launch' not in prompt and 'ACROSS SURFACES' not in prompt


def test_nonowner_direct_never_receives_other_surfaces(tmp_path):
    m, _ = _manager(tmp_path, '')
    seed(m)
    m.router.next = RouterOutput(reply='Hello.')
    s = m.get('other-imessage')
    asyncio.run(s.handle_inbound('Hi', 'imessage', {'sender': '+15550001111', 'conversation_id': 'other-imessage'}))
    assert not any(r.get('cross_surface') for r in m.router.calls[-1]['history'])
    assert s.owner_context() == []


def test_window_obeys_time_count_chars_and_order(tmp_path):
    m, _ = _manager(tmp_path, '')
    seed(m)
    for i in range(8):
        m.store.add_message('mail-thread', 'outbound', f'message {i}', 'email')
    rows = m.store.surface_history(limit=3, chars=6000)
    assert len(rows) == 3
    assert [r['text'].split(': ')[-1] for r in rows] == ['message 5', 'message 6', 'message 7']
    size = len(rows[-1]['text']) + 1
    assert len(m.store.surface_history(limit=40, chars=size)) == 1
    assert not m.store.surface_history(limit=40, chars=1)
    m.store._db.execute('UPDATE messages SET created_at=?', (time.time() - 86401,))
    m.store._db.commit()
    assert not m.store.surface_history()


def test_budget_is_configurable_and_own_history_is_preserved(tmp_path, monkeypatch):
    monkeypatch.setenv('OWNER_CONTEXT_MESSAGES', '1')
    m, _ = _manager(tmp_path, '')
    seed(m)
    m.store.add_message('owner', 'inbound', 'An earlier direct message', 'sms')
    m.router.next = RouterOutput(reply='Hello.')
    s, meta = owner_surface(m, 'telegram')
    asyncio.run(s.handle_inbound('Hi', 'telegram', meta))
    history = m.router.calls[-1]['history']
    assert len([r for r in history if r.get('cross_surface')]) == 1
    assert any(r['text'] == 'An earlier direct message' for r in history)


def test_each_message_keeps_its_original_speaker(tmp_path):
    m, _ = _manager(tmp_path, '')
    s = group(m)
    m.store.add_message(s.chat_id, 'inbound', 'Sean said this', 'telegram')
    m.store.set_thread(s.chat_id, 'idle', 'telegram', {'group_title': 'Corgi NYC Team Chat',
                                                     'sender_name': 'Mark Morrison'})
    m.store.add_message(s.chat_id, 'inbound', 'Mark said this', 'telegram')
    raw = '\n'.join(r['text'] for r in m.store.surface_history())
    assert 'Sean Parnell: Sean said this' in raw
    assert 'Mark Morrison: Mark said this' in raw


def test_other_owner_surfaces_are_in_global_window(tmp_path):
    m, _ = _manager(tmp_path, '')
    m.store.add_message('owner', 'inbound', 'Message on SMS', 'sms')
    s, meta = owner_surface(m, 'telegram')
    s.mode, s.reply_meta = 'telegram', meta
    assert any('[SMS · Direct chat] Aaron: Message on SMS' in r['text'] for r in s.owner_context())
