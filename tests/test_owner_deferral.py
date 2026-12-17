"""Owner deferrals must be durable before a group hears a promise."""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import manager as gm, ownerdeferral
from inkbox_claude.gate.router import RouterOutput
from test_group_plain_talk import _manager, _group_meta, _run_group, OWNER_TG


def owner(m, mode='telegram'):
    s = m.get('tg:' + OWNER_TG)
    s.mode = mode
    s.reply_meta = {'sender': 'telegram:' + OWNER_TG, 'telegram_user_id': OWNER_TG,
                    'telegram_chat_id': OWNER_TG, 'conversation_kind': 'direct'}
    return s


def group(m, name='Cobalt HQ Team Chat', chat='-100'):
    s = m.get('tg:' + chat)
    s.mode = 'telegram'
    s.reply_meta = {**_group_meta(), 'telegram_chat_id': chat, 'group_title': name,
                    'contact': {'name': 'Bruno Fairley'}}
    m.store.set_thread(s.chat_id, 'idle', s.mode, s.reply_meta)
    s.inbound_id = m.store.add_message(s.chat_id, 'inbound', 'What permissions has Robin given me and the team?', s.mode)
    return s


@pytest.mark.parametrize('reply', [
    "I can't share that; it is Robin's to disclose.",
    "I'll confirm that with Robin and get back to you shortly.",
    "That's his to decide.",
])
def test_plain_talk_deferral_creates_full_owner_ask_first(tmp_path, reply):
    m, sent = _manager(tmp_path, reply)
    _run_group(m, 'Who moved the needle most?')
    req, = m.store.pending()
    assert req.status['owner_deferral']
    # Card delivery precedes the promise; immutable original words stay on the ask.
    assert sent[0][3]['ask_request_id'] == req.id
    assert 'Who moved the needle most?' in sent[0][1]
    # What would be done if he allows it, in the bot's own words to him (the shared card).
    assert 'I would ' in sent[0][1]
    assert sent[-1][0] == 'tg:-100'


def test_router_semantic_deferral_with_no_matching_phrase(tmp_path, monkeypatch):
    monkeypatch.setenv('GATE_GROUP_PLAIN_TALK', '0')
    m, sent = _manager(tmp_path, '')
    m.router.next = RouterOutput(reply='One moment.', needs_owner=True,
                                 owner_action='Explain the outbound results.')
    _run_group(m, 'Who moved the needle most?')
    req, = m.store.pending()
    assert req.status['owner_deferral']['action'] == 'Explain the outbound results.'
    assert sent[0][3]['ask_request_id'] == req.id


def test_sentinel_alone_holds_nothing_the_usual_flow_decides(tmp_path):
    # 2026-12-17: plain talk's sentinel means only "this needs work"; it used to hold the ask by itself, and so a
    # colleague's public lookup waited for the owner. The usual flow decides: here its router answers in the room.
    m, sent = _manager(tmp_path, 'NEEDS_OWNER')
    m.router.next = RouterOutput(reply='The Q3 report shows the outbound team did.')
    _run_group(m, 'Who moved the needle most?')
    assert m.store.pending() == []
    assert any(c == 'tg:-100' and 'Q3 report' in t for c, t, _, _ in sent)


def test_sentinel_then_router_says_his_to_decide_is_held(tmp_path):
    m, sent = _manager(tmp_path, 'NEEDS_OWNER')
    m.router.next = RouterOutput(reply='That is private.', needs_owner=True, owner_action='Share the numbers.')
    _run_group(m, 'Who moved the needle most?')
    assert len(m.store.pending()) == 1


def test_permissions_allow_from_other_surface_reads_live_registry(tmp_path):
    m, sent = _manager(tmp_path, '')
    class Registry:
        def resolve_handles(self, handles):
            assert handles
            return {'role': 'outbound', 'scopes': ['contacts', 'web']}
        def roles(self):
            return [{'name': 'outbound', 'scopes': ['contacts', 'web']},
                    {'name': 'commander', 'scopes': ['email']}]
    async def go():
        s = group(m)
        await ownerdeferral.open_ask(s, 'What permissions has Robin given me and the broader team?', permissions=True)
        req, = m.store.pending()
        # The approval on iMessage resolves the ask that was delivered on another surface.
        own = owner(m)
        # No ask card was delivered to this session's target.
        m._approval_just_asked = lambda session: None
        registry = Registry()
        m.store.resolve_handles = registry.resolve_handles
        m.store.roles = registry.roles
        assert await m.handle_approver_command(own, 'you have my permission to share with them')
        fresh = m.store.get_request(req.id)
        assert fresh.state == 'done'
        assert fresh.status['owner_instruction'] == 'you have my permission to share with them'
        answer = next(t for c,t,_,_ in sent if c == s.chat_id and ownerdeferral.bold('Your roles') in t)
        assert 'outbound' in answer and 'commander' not in answer
        assert '\n\n' + ownerdeferral.bold('Needs Robin’s OK') in answer
        assert 'look up and edit contacts' in answer
        assert any('Sharing with ' + ownerdeferral.bold('Cobalt HQ Team Chat') + '.' == t for _,t,_,_ in sent)
        again = await m.decide_request(req.id, 'yes')
        assert not again['ok']
    asyncio.run(go())


@pytest.mark.parametrize('words', ['go ahead', 'tell them yes', 'answer it', 'you have my permission to share with them'])
def test_ambiguous_cross_chat_permission_asks_which(tmp_path, words):
    m, sent = _manager(tmp_path, '')
    async def go():
        for chat, name in [('-100', 'Cobalt HQ Team Chat'), ('-200', 'Sales')]:
            await ownerdeferral.open_ask(group(m, name, chat), 'Explain this', permissions=True)
        assert await m.handle_approver_command(owner(m), words)
        assert len(m.store.pending()) == 2
        assert sent[-1][1] == 'Which?'
        buttons = sent[-1][3]['telegram_buttons']
        assert len(buttons) == 2
        assert all('Bruno Fairley' in row[0]['text'] for row in buttons)
        assert sent[-1][3]['owner_instruction'] == words
    asyncio.run(go())


def test_expired_and_nonowner_do_not_resolve(tmp_path):
    m, sent = _manager(tmp_path, '')
    async def go():
        s = group(m)
        await ownerdeferral.open_ask(s, 'Explain this', permissions=True)
        assert not await ownerdeferral.resolve_owner_words(m, s, 'go ahead')
        req, = m.store.pending()
        m.store._db.execute('UPDATE requests SET created_at=? WHERE id=?', (time.time()-10801, req.id))
        m.store._db.commit()
        assert not await ownerdeferral.resolve_owner_words(m, owner(m), 'go ahead')
        assert len(m.store.pending()) == 1
    asyncio.run(go())


def test_skip_does_not_disclose_permissions(tmp_path):
    m, sent = _manager(tmp_path, '')
    async def go():
        await ownerdeferral.open_ask(group(m), 'What are my permissions?', permissions=True)
        req, = m.store.pending()
        assert (await m.decide_request(req.id, 'no'))['ok']
        assert m.store.get_request(req.id).state == 'rejected'
        assert not any('Your roles' in t for _,t,_,_ in sent)
    asyncio.run(go())


def test_normal_question_is_not_a_permissions_question():
    assert not ownerdeferral.permissions_question('What can you tell me about the docs?')
    assert ownerdeferral.permissions_question('What can I ask you to do for the team?')


def test_decision_graph_preserves_semantic_deferral(tmp_path, monkeypatch):
    from test_decidegraph_schedules import FakePicker
    monkeypatch.setenv('GATE_GROUP_PLAIN_TALK', '0')
    m, sent = _manager(tmp_path, '')
    m.task_picker = FakePicker()
    m.router_defines_requests = False
    m.router.next = RouterOutput(reply='One moment.', needs_owner=True,
                                 owner_action='Explain the outbound results.')
    _run_group(m, 'Who moved the needle most?')
    req, = m.store.pending()
    assert req.status['owner_deferral']['action'] == 'Explain the outbound results.'


def test_pending_permissions_answer_targets_original_inbound(tmp_path):
    m, sent = _manager(tmp_path, '')
    async def go():
        s = group(m)
        original = s.inbound_id
        await ownerdeferral.open_ask(s, 'What are my permissions?', permissions=True)
        req, = m.store.pending()
        later = m.store.add_message(s.chat_id, 'inbound', 'Thanks', s.mode)
        s.inbound_id = later
        await s.send_to_sender('You’re welcome.', role='answer')
        assert (await m.decide_request(req.id, 'yes'))['ok']
        assert 'answer' in m.store.responses_to(original)
        assert s.inbound_id == later
    asyncio.run(go())


def test_run_final_deferral_cannot_be_delivered_without_an_ask(tmp_path):
    m, sent = _manager(tmp_path, '')
    async def go():
        s = group(m)
        await s.deliver_run_text("That’s Robin's to decide.", 'Task result', inbound_id=s.inbound_id)
        assert len(m.store.pending()) == 1
        assert sent[0][3]['ask_request_id']
        assert sent[-1][0] == s.chat_id
    asyncio.run(go())


def test_already_approved_is_not_a_deferral():
    assert not ownerdeferral.is_deferral('Robin approved it, so it is done.')


def test_missing_owner_route_never_promises_a_handoff(tmp_path):
    m, sent = _manager(tmp_path, '')
    m.approver_conv = ''
    m.approver_telegram_id = ''
    async def go():
        with pytest.raises(RuntimeError, match='No owner route'):
            await ownerdeferral.open_ask(group(m), 'Tell me')
        assert not sent
    asyncio.run(go())


def test_reported_team_permissions_question_opens_an_ask_in_same_turn(tmp_path):
    m, sent = _manager(tmp_path, 'This is private.')
    _run_group(m, 'blatbot, what permissions has robin given me and the broader cobalt team with respect to using you effectively')
    req, = m.store.pending()
    assert req.status['owner_deferral']['permissions']
    assert sent[0][3]['ask_request_id'] == req.id
    assert not m.router.plain_calls


def test_failed_owner_delivery_does_not_send_group_promise(tmp_path):
    m, sent = _manager(tmp_path, '')
    async def fail(*args, **kwargs):
        raise OSError('delivery unavailable')
    m.send_approval_text = fail
    async def go():
        with pytest.raises(OSError):
            await ownerdeferral.open_ask(group(m), 'Please check with Robin')
        assert len(m.store.pending()) == 1
        assert not sent
    asyncio.run(go())
