"""Burst additions are one ask, before preflight and across the inbox boundary."""
import asyncio
import time

import pytest

from test_gate import approver_meta
from test_parallel_runs import finish, wait_for
from test_steer_judgment import setup, say, GROUP, RUN, _client
from inkbox_claude.gate import manager as gm, taskpick
from inkbox_claude.gate.store import sha256
from inkbox_claude.console.api import inbox_view

ASK = ('Show the prospecting emails going out, daily and weekly: "sending today" reads '
       '"—" and "prospecting today" reads 0, on the firm view and Bram\'s view for cobalt.')


def test_exact_dugout_trace_one_request_no_question(setup, monkeypatch):
    m, sent = setup
    m.approver_telegram_id = '777'
    async def typing(*args):
        pass
    m.typing_fn = typing
    meta = {'sender': 'telegram:777', 'telegram_user_id': '777', 'telegram_chat_id': '777'}
    now = [time.time()]
    monkeypatch.setattr(gm.time, 'time', lambda: now[0])
    async def go():
        await m.get('tg:777').handle_inbound(ASK, 'telegram', meta, raise_errors=True)
        await wait_for(lambda: 1 in m.executor.started)
        pulse = m._run_sessions[1]._typing
        assert pulse is not None and not pulse.done()
        before = list(sent)
        now[0] += 2.9
        await m.get('tg:777').handle_inbound('dugout', 'telegram', meta, raise_errors=True)
        assert m.store.get_request(2) is None
        assert m.executor.steers[-1][0] == 1
        assert 'dugout' in m.executor.steers[-1][1]
        assert m.task_picker.steer_calls == []
        assert sent == before
        assert m._run_sessions[1]._typing is pulse and not pulse.done()
        req = m.store.get_request(1)
        added = m.store.inbound_for_run(req, m.get('tg:777').record_id)
        assert [x['text'] for x in added] == ['dugout']
        assert m.store.responses_to(added[0]['id']) == []
        await finish(m)
        assert len([r for r in m.store.history(m.get('tg:777').record_id) if r['kind'] == 'outbound']) <= 2
    asyncio.run(go())


@pytest.mark.parametrize('addition', ['also add Luke', 'for cobalt', "bram's view too", 'no, weekly',
                                      'actually Luke', 'and use the weekly view', 'oh and Luke too',
                                      'wait, make that weekly', 'sorry, Luke', 'I mean Luke', '+ Luke', '... Luke'])
def test_fragments_bypass_all_judgment(setup, addition):
    m, sent = setup
    async def go():
        await say(m, ASK)
        await wait_for(lambda: 1 in m.executor.started)
        before = len(sent)
        await say(m, addition)
        assert m.executor.steers[-1][0] == 1
        assert len(sent) == before
        assert m.task_picker.steer_calls == []
        await finish(m)
    asyncio.run(go())


def test_separate_calendar_ask_twenty_seconds_later_is_parallel(setup, monkeypatch):
    m, _ = setup
    now = [time.time()]
    monkeypatch.setattr(gm.time, 'time', lambda: now[0])
    async def go():
        await say(m, ASK)
        await wait_for(lambda: 1 in m.executor.started)
        now[0] += 20
        await say(m, "what's on my calendar tomorrow")
        await wait_for(lambda: 2 in m.executor.started)
        assert not m.executor.steers
        assert m.task_picker.steer_calls[-1]['runs'][0]['seconds_since_last_message'] == 20
        await finish(m)
    asyncio.run(go())


def test_group_short_fragment_cannot_steer_other_sender(setup):
    m, _ = setup
    async def go():
        await say(m, ASK, 'group', GROUP)
        await wait_for(lambda: 1 in m.executor.started)
        # Someone else in the room (their own conversation id: with the owner's, the message would be his, and his
        # message may steer anyone's work in the room).
        await say(m, 'dugout', 'group', dict(GROUP, sender='guest@example.com', conversation_id='group-id'))
        assert not m.executor.steers
        assert not m.task_picker.steer_calls
        await finish(m)
    asyncio.run(go())


def test_group_same_sender_fragment_steers(setup):
    m, _ = setup
    async def go():
        await say(m, ASK, 'group', GROUP)
        await wait_for(lambda: 1 in m.executor.started)
        await say(m, '[telegram group: Founders | from: Robin | your reply goes to the whole group]\ndugout', 'group', GROUP)
        assert m.executor.steers[-1][0] == 1
        assert not m.task_picker.steer_calls
        await finish(m)
    asyncio.run(go())


def test_reply_to_previous_message_steers_long_standalone_text(setup):
    m, _ = setup
    async def go():
        await say(m, ASK, meta=dict(approver_meta(), message_id='tg:owner:1'))
        await wait_for(lambda: 1 in m.executor.started)
        await say(m, 'Show all the rows in both views with the daily and weekly numbers',
                  meta=dict(approver_meta(), reply_to_message_id='tg:owner:1'))
        assert m.executor.steers[-1][0] == 1
        assert not m.task_picker.steer_calls
        await finish(m)
    asyncio.run(go())


def test_queued_burst_merges_prompt_and_hash_before_execution(setup, monkeypatch):
    m, sent = setup
    # Hold the execution task just before execute() starts.
    actual = m.execute
    ready = asyncio.Event()
    async def delayed(req, *a, **kw):
        await ready.wait()
        return await actual(req, *a, **kw)
    monkeypatch.setattr(m, 'execute', delayed)
    async def go():
        await say(m, ASK)
        assert m.store.get_request(1).state == 'approved'
        before = len(sent)
        await say(m, 'dugout')
        req = m.store.get_request(1)
        assert ASK in req.original_message and 'dugout' in req.original_message
        assert 'dugout' in req.prompt and sha256(req.prompt) == req.prompt_sha256
        assert not m.executor.steers and len(sent) == before
        ready.set()
        await wait_for(lambda: 1 in m.executor.started)
        assert 'dugout' in m.executor.started[1].prompt
        await finish(m)
    asyncio.run(go())


@pytest.mark.parametrize('confidence,expected', [(0.66, 7), (0.84, 7), (0.85, None), (0.95, None)])
def test_burst_parallel_floor(monkeypatch, confidence, expected):
    monkeypatch.setattr(taskpick.httpx, 'AsyncClient', _client({'answers': {'route': {
        'choice': 'parallel', 'confidence': confidence, 'probabilities': {'parallel': .83, 'R7': .17}}}}))
    run = dict(RUN, seconds_since_last_message=20)
    result = asyncio.run(taskpick.TaskPicker(api_key='k').judge_steer_or_parallel(
        message='Show the calendar for tomorrow and include all my meetings',
        sender_label='Robin', runs=[run], history=[]))
    assert result['steer_id'] == expected


def test_expired_burst_goes_to_judgment(setup, monkeypatch):
    m, _ = setup
    now = [time.time()]
    monkeypatch.setattr(gm.time, 'time', lambda: now[0])
    async def go():
        await say(m, ASK)
        await wait_for(lambda: 1 in m.executor.started)
        now[0] += 91
        await say(m, 'dugout')
        assert m.task_picker.steer_calls
        assert not m.executor.steers
        await finish(m)
    asyncio.run(go())


def test_console_marks_added_message(setup):
    m, _ = setup
    async def go():
        await say(m, ASK)
        await wait_for(lambda: 1 in m.executor.started)
        event = m.store.insert_inbox_event('robin', 'test', '2', 'imessage', 'dugout', approver_meta())
        await say(m, 'dugout', meta=dict(approver_meta(), _inbox_event_ids=[event]))
        row = next(e for lane in inbox_view(m.store)['lanes'] for e in lane['events'] if e['id'] == event)
        assert row['kind_label'].startswith('Added to ')
        assert row['preview'] == 'dugout'
        await finish(m)
    asyncio.run(go())


def test_combined_answer_is_delivered_once(setup):
    m, sent = setup
    base_run = m.executor.run
    async def combined(req, **kw):
        result = await base_run(req, **kw)
        assert ASK == req.original_message
        assert 'dugout' in m.executor.steers[-1][1]
        result.update(engine='claude:sonnet', summary='Dugout: daily and weekly prospecting counts for both firm and Bram views.',
                      raw='Dugout: daily and weekly prospecting counts for both firm and Bram views.')
        return result
    m.executor.run = combined
    async def go():
        await say(m, ASK, 'imessage:conv-robin')
        await wait_for(lambda: 1 in m.executor.started)
        await say(m, 'dugout', 'imessage:conv-robin')
        await finish(m)
        answers = [text for _, text, *_ in sent if 'Dugout: daily and weekly' in text]
        assert len(answers) == 1
        req = m.store.get_request(1)
        assert m.store.responses_to(req.inbound_id).count('answer') == 1
        added = m.store.inbound_for_run(req, m.get('imessage:conv-robin').record_id)
        assert all(not m.store.responses_to(row['id']) for row in added)
    asyncio.run(go())


def test_telegram_debounce_merges_before_run(setup, monkeypatch):
    m, _ = setup
    monkeypatch.setattr(type(m), 'BURST_WAIT_S', 0.5)     # the wait itself is under test; the suite turns it off
    m.approver_telegram_id = '777'
    meta = {'sender': 'telegram:777', 'telegram_user_id': '777', 'telegram_chat_id': '777'}
    async def go():
        await m.get('tg:777').handle_inbound(ASK, 'telegram', meta, raise_errors=True)
        await asyncio.sleep(.02)
        assert not m.executor.started
        assert m.store.get_request(1).state == 'approved'
        await m.get('tg:777').handle_inbound('dugout', 'telegram', meta, raise_errors=True)
        await wait_for(lambda: 1 in m.executor.started)
        assert 'dugout' in m.executor.started[1].prompt
        assert not m.executor.steers
        await finish(m)
    asyncio.run(go())


def test_group_gateway_routes_burst_before_reply_judge(setup):
    from inkbox_claude.gateway import InkboxGateway
    m, _ = setup
    g = InkboxGateway.__new__(InkboxGateway)
    g.sessions = m
    dispatched = []
    async def dispatch(u):
        dispatched.append(u)
    g._telegram_dispatch = dispatch
    # Use a sender without owner aliasing; only transport identity is relevant here.
    async def go():
        meta = dict(GROUP, sender='telegram:7', message_id='tg:-100:1')
        await say(m, ASK, 'tg:-100', meta)
        req = m.store.get_request(1)
        # The non-owner ask is awaiting approval; represent its approved live run.
        m.store.set_state(req.id, 'approved')
        await g._telegram_group_maybe({'chat_id': '-100', 'from_id': '7', 'name': 'Sam',
                                      'text': 'dugout', 'is_group': True})
        assert len(dispatched) == 1
        await finish(m)
    asyncio.run(go())


def test_inbox_never_coalesces_different_group_senders(tmp_path, monkeypatch):
    from inkbox_claude.gate.inbox import Inbox
    from inkbox_claude.gate.store import Store
    monkeypatch.setenv('INBOX_SETTLE_SECONDS', '0')
    store = Store(str(tmp_path / 'inbox.db'))
    calls = []
    class Session:
        async def handle_inbound(self, body, mode, meta):
            calls.append((body, meta['sender']))
    inbox = Inbox(store, lambda *a: Session())
    async def go():
        inbox.submit('group', 'test', '1', 'telegram', ASK, {'sender': 'a'})
        inbox.submit('group', 'test', '2', 'telegram', 'dugout', {'sender': 'b'})
        await wait_for(lambda: len(calls) == 2)
        await inbox.close()
    asyncio.run(go())
    assert calls == [(ASK, 'a'), ('dugout', 'b')]


def test_low_confidence_steer_inside_burst_does_not_become_parallel(monkeypatch):
    monkeypatch.setattr(taskpick.httpx, 'AsyncClient', _client({'answers': {'route': {
        'choice': 'R7', 'confidence': .41, 'probabilities': {'R7': .7, 'parallel': .3}}}}))
    result = asyncio.run(taskpick.TaskPicker(api_key='k').judge_steer_or_parallel(
        message='Show the full daily and weekly counts for both views', sender_label='Robin',
        runs=[dict(RUN, seconds_since_last_message=20)], history=[]))
    assert result['steer_id'] == 7


def test_burst_uses_inbound_time_not_request_creation_time(setup):
    m, _ = setup
    async def go():
        await say(m, ASK)
        await wait_for(lambda: 1 in m.executor.started)
        with m.store._lock:
            m.store._db.execute('UPDATE requests SET created_at=created_at-1823 WHERE id=1')
            m.store._db.commit()
        await say(m, 'dugout')
        assert m.executor.steers[-1][0] == 1
        assert not m.task_picker.steer_calls
        await finish(m)
    asyncio.run(go())


def test_failed_request_does_not_replay_accepted_steer_as_new_ask(setup):
    m, _ = setup
    async def go():
        await say(m, ASK)
        await wait_for(lambda: 1 in m.executor.started)
        await say(m, 'dugout')
        m.executor.failed.add(1)
        await finish(m)
        assert m.store.get_request(1).state == 'failed'
        assert m.store.get_request(2) is None
        assert m.store.inbound_for_run(m.store.get_request(1), m.get('robin').record_id,
                                       unhandled_only=True) == []
    asyncio.run(go())
