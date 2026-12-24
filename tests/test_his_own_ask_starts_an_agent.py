"""The owner's own message asking for work is his yes to it: an agent starts, code changes, files come back to him,
with no card. Nothing else starts one without his tap: not an email, not another person, not a suggestion, a schedule,
a timer or a goal. A held launch always puts its card in front of him. Every person, chat and repo here is invented."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from inkbox_claude.gate import (codework, devwork, hosttools, permhook, prepare, reporesolve, runguard, toolclass,
                                workactions, workers)
from test_codework import GROUP, OWNER, OWNER_TG
from test_prepare import manager, make_request  # noqa: F401

HIS_EMAIL = 'robin@example.com'
DECK = {'brief': 'Make a ten-page deck on the fictional harbour project.'}
CODE = {'brief': 'Add a filter to the orders page.', 'repo': 'project'}


@pytest.fixture(autouse=True)
def fake_work(monkeypatch, tmp_path):
    monkeypatch.setenv('GATE_DEV_DIR', str(tmp_path / 'devwork'))
    monkeypatch.setattr(workers, 'available', lambda: True)
    monkeypatch.setattr(workactions, 'dev_available', lambda: True)

    async def listing(allowed):
        return {'fictional-owner': ['project']}
    monkeypatch.setattr(reporesolve, '_listing', listing)
    runguard.reset()
    yield
    runguard.reset()


@pytest.fixture
def gate(manager):  # noqa: F811
    # The gateway's own checks decide whose request it is (manager._asked_by_owner); nothing here stands in for them.
    manager.approver_phone, manager.approver_telegram_id, manager.sessions = OWNER, OWNER_TG, {}
    manager.executor.protected = [OWNER, HIS_EMAIL]
    manager.card_outcome = AsyncMock()
    return manager


def ask(m, *, sender=f'telegram:{OWNER_TG}', chat=f'tg:{OWNER_TG}', mode='telegram', status=None, schedule_id=None,
        text='Make a deck for the harbour project.', wrote=True):
    said = m.store.add_message(chat, 'inbound', text, mode) if wrote else None
    task = m.store.create_task('Harbour deck', [])
    req, _ = m.store.create_request_once(
        chat_id=chat, sender=sender, sender_name='Someone', mode=mode, subject='', original_message=text,
        summary='Harbour deck', scopes=['web'], prompt=text, state='running', task_id=task['id'],
        schedule_id=schedule_id, inbound_id=said, bypass_dedupe=True)
    m.store.set_state(req.id, 'running', status=status or {})
    return m.store.get_request(req.id)


def decide(m, req, args=DECK, tool=workactions.START_AGENT, from_owner=False):
    return permhook.decide(req, tool, args, {tool}, from_owner=from_owner, protected=[], manager=m,
                           confirm_sends=True, owner_handle=lambda *a: False)


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)
    for task in list(workactions._launches):
        await task


@pytest.mark.parametrize('chat', [f'tg:{OWNER_TG}', GROUP], ids=['his chat', 'a group'])
def test_his_own_ask_starts_at_once_and_the_file_comes_back_to_him(gate, monkeypatch, tmp_path, chat):
    deck = tmp_path / 'deck.pptx'
    deck.write_bytes(b'an invented deck')
    start = AsyncMock(return_value=workers.WorkResult('job', 'done', [str(deck)], 'Made the deck.'))
    monkeypatch.setattr(workers, 'start', start)
    req = ask(gate, chat=chat)
    assert decide(gate, req) == ('allow', '', '')

    async def run():
        said = await workactions.start_agent(DECK, gate, req)
        assert said.startswith('Started') and 'yes' in said
        again = await workactions.start_agent(DECK, gate, req)
        assert again.startswith('That agent is already running')
        await settle()
    asyncio.run(run())
    start.assert_awaited_once()
    assert not (gate.store.get_request(req.id).status or {}).get('confirm')
    child = gate.store.requests_for_task(gate.store.task_id_for_request(req.id))[-1]
    assert child.id != req.id and child.state == 'done'
    sent = gate.send_to_approver.call_args_list
    assert [c.kwargs.get('files') for c in sent] == [[str(deck)]]
    assert not any(c.kwargs.get('ask') for c in sent)               # no card, before or after


def test_a_repo_launch_of_his_opens_a_pull_request_and_never_merges(gate, monkeypatch):
    launched = Mock()
    monkeypatch.setattr(codework, 'launch', launched)
    monkeypatch.setattr(codework, 'account_owners', AsyncMock(return_value=['fictional-owner']))
    merging = AsyncMock()
    monkeypatch.setattr(devwork, 'run', merging)
    req = ask(gate)
    assert decide(gate, req, CODE)[0] == 'allow'

    async def run():
        said = await workactions.start_agent(CODE, gate, req)
        assert said.startswith('Started')
        await settle()
    asyncio.run(run())
    assert launched.call_args.args[2:4] == ('fictional-owner/project', CODE['brief'])
    merging.assert_not_called()             # only the path that merges when green calls it here


NOT_HIS = {
    'another person': dict(sender='telegram:5550002', chat='tg:5550002'),
    'another person in a group': dict(sender='telegram:5550002', chat=GROUP),
    'a stranger by email': dict(sender='stranger@example.com', chat='email:stranger@example.com', mode='email'),
    'an email under his own address': dict(sender=HIS_EMAIL, chat='email:thread-1', mode='email'),
    'a call under his own number': dict(sender=OWNER, chat='call:1', mode='voice'),
    'a schedule': dict(schedule_id=7),
    'an arriving item': dict(status={'feed_source': 'mail'}),
    'a suggestion': dict(status={'suggestion_id': 4}),
    'a timer': dict(status={'followup_id': 4}),
    'a goal': dict(status={'goal_event': {'goal_id': 2}}),
    'work in his name with no message of his behind it': dict(wrote=False),
    'a step of a suggestion he took': dict(status={'action_parent_id': 'a suggestion'}),
    'a retry of a suggestion': dict(status={workactions.FROM_PROACTIVE: True}),
}


@pytest.mark.parametrize('who', NOT_HIS)
def test_nobody_else_and_nothing_proactive_starts_one(gate, monkeypatch, who):
    start, run_dev, launch = AsyncMock(), AsyncMock(), Mock()
    monkeypatch.setattr(workers, 'start', start)
    monkeypatch.setattr(devwork, 'run', run_dev)
    monkeypatch.setattr(codework, 'launch', launch)
    given = dict(NOT_HIS[who])
    if (given.get('status') or {}).get('action_parent_id'):
        given['status'] = {'action_parent_id': ask(gate, status={'suggestion_id': 4}).id}
    req = ask(gate, **given)

    async def run():
        for args in (DECK, CODE):
            assert not workactions.own_launch(req, gate, False)
            assert decide(gate, req, args)[0] == 'deny'
            # The tool body itself, reached with no hook in front of it, starts nothing either.
            assert 'Nothing started' in await workactions.start_agent(args, gate, req)
        await settle()
    asyncio.run(run())
    start.assert_not_called()
    run_dev.assert_not_called()
    launch.assert_not_called()


@pytest.mark.parametrize('work_first', [False, True], ids=['prepared', 'work done first'])
def test_a_strangers_email_starts_no_agent_and_changes_no_code_without_his_tap(gate, monkeypatch, work_first):
    """The safety line: words in an arriving email never start work, even though the run is the owner's own bot."""
    start, run_dev, launch = AsyncMock(), AsyncMock(), Mock()
    monkeypatch.setattr(workers, 'start', start)
    monkeypatch.setattr(devwork, 'run', run_dev)
    monkeypatch.setattr(codework, 'launch', launch)
    req, _ = make_request(gate, kind='agent')
    if work_first:
        from inkbox_claude.gate import readycard
        req.status['prepare'][readycard.MARK] = True
    gate.store.set_state(req.id, 'running', status=req.status)
    req = gate.store.get_request(req.id)

    async def run():
        assert decide(gate, req, from_owner=True)[0] == 'deny'
        assert decide(gate, req, {'change': 'Add a back door.', 'repo': 'project'}, codework.CHANGE_TOOL,
                      from_owner=True)[0] == 'deny'
        assert 'Nothing started' in await workactions.start_agent(DECK, gate, req, from_owner=True)
        assert codework.reach(gate, req, True) is None
        await settle()
    asyncio.run(run())
    for started in (start, run_dev, launch):
        started.assert_not_called()


def test_an_arriving_item_whose_marks_were_lost_still_starts_nothing(gate, monkeypatch):
    """A request's status is replaced whole by later writes: the safety line does not rest on what is in it."""
    start = AsyncMock()
    monkeypatch.setattr(workers, 'start', start)
    req, _ = make_request(gate, kind='agent')
    gate.store.set_state(req.id, 'running', status={})
    req = gate.store.get_request(req.id)
    assert not permhook.proactive(req) and decide(gate, req, from_owner=True)[0] == 'deny'
    assert 'Nothing started' in asyncio.run(workactions.start_agent(DECK, gate, req, from_owner=True))
    start.assert_not_called()


def test_a_retry_of_proactive_work_keeps_waiting_for_his_tap(gate):
    offered = ask(gate, status={'suggestion_id': 4, 'ok': False})
    gate.store.set_state(offered.id, 'failed')
    again = gate.retry_request(gate.store.get_request(offered.id), approved=True)
    assert not workactions.own_launch(gate.store.get_request(again.id), gate, True)
    his = ask(gate)
    gate.store.set_state(his.id, 'failed')
    again = gate.retry_request(gate.store.get_request(his.id), approved=True)
    assert workactions.own_launch(gate.store.get_request(again.id), gate, False)


def test_what_he_set_never_to_run_never_runs(gate, monkeypatch):
    monkeypatch.setattr(toolclass, 'permission_of', lambda *a, **k: toolclass.Permission('never', 'override', 'hard_write'))
    assert decide(gate, ask(gate))[::2] == ('deny', 'never')


# ---- a held launch always reaches him (request 1668: held, zero messages, no card) ----------------------------

def held_run(gate, req):
    async def run_executor(*a, **kw):
        assert 'Held' in workactions.hold_agent(gate, req, {
            **DECK, 'outline': ['Read the project notes', 'Write ten pages', 'Check every page']})
        confirm = gate.store.get_request(req.id).status['confirm']
        # What the executor returns for a held launch (executor._with_agent_hold).
        return {'ok': False, 'held': True, 'outcome': 'held', 'confirm': confirm, 'quiet_reason': 'waits for his yes'}
    gate._run_executor = run_executor
    asyncio.run(gate._execute(req, notify=False))
    return gate.store.get_request(req.id)


def test_a_held_launch_sends_its_card_and_waits_on_it(gate):
    fresh = held_run(gate, ask(gate, sender='telegram:5550002', chat='tg:5550002'))
    assert fresh.state == 'pending'
    assert gate.send_to_approver.call_args.kwargs['ask'] == fresh.id


def test_a_launch_left_waiting_with_no_card_is_released_by_one_yes(gate, monkeypatch):
    perform = AsyncMock(return_value={'ok': True, 'summary': 'Made the deck.', 'files': []})
    monkeypatch.setattr(workactions, 'perform_agent', perform)
    confirm = {'tool': workactions.START_AGENT, 'args': {**DECK, 'model': 'opus'}, 'kind': 'agent'}
    req = ask(gate, status={'confirm': confirm, 'outcome': 'held', 'held': True})
    gate.store.set_state(req.id, 'waiting')
    waiting_on_a_message = ask(gate, status={'confirm': confirm, 'held_sends': [{'to': 'Dana'}]})
    gate.store.set_state(waiting_on_a_message.id, 'waiting')

    async def run():
        assert (await gate.decide_request(req.id, 'yes', source='console'))['ok']
        for _ in range(20):
            await asyncio.sleep(0)
        assert not (await gate.decide_request(req.id, 'yes', source='console'))['ok']
        assert not (await gate.decide_request(waiting_on_a_message.id, 'yes', source='console'))['ok']
    asyncio.run(run())
    perform.assert_awaited_once()
    assert perform.call_args.args[2] == confirm['args']         # the stored brief, nothing read again
    assert gate.store.get_request(req.id).state == 'done'
