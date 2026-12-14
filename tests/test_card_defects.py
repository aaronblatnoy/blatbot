"""Ask cards that needed no decision or repeated one (2026-12-09 audit of 72 hours of cards).

Each test replays the shape of a card that went out and checks the path now does the right thing:
a lookup is never held as a write, two failed checks of one repository are one item, a second
reply into a chat whose reply is already waiting folds into it, and an invite's card names a
person, never the event's description. Real outward actions stay held. Fictional names and ids.
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from inkbox_claude.gate import askcard, callclass, prepare, suggestions
from tests.test_prepare import (BURST, _act, check, make_chat_request, manager)  # noqa: F401


# --- a lookup is never a card -----------------------------------------------------------------

def test_a_lookup_of_a_workflow_run_is_a_read():
    # Looking up a workflow run is a read: never held in a prepared run, never a card (2026-12-09).
    for tool in ('mcp__github-cobalt__gh_get_workflow_run', 'mcp__github-cobalt__gh_get_check_run',
                 'mcp__cobalt-dugout__get_autopilot_run', 'mcp__github-cobalt__gh_list_workflow_runs'):
        assert callclass.classify(tool, {'repo': 'example-repo', 'run_id': 1}).read, tool
        assert prepare.is_read(tool, {'repo': 'example-repo', 'run_id': 1}), tool


def test_starting_or_rerunning_a_run_is_still_not_a_read():
    for tool in ('mcp__github-cobalt__gh_rerun_workflow_run', 'mcp__cobalt-dugout__run_autopilot',
                 'mcp__cobalt-dugout__stop_autopilot_run', 'mcp__runpod__run_endpoint',
                 'mcp__github-cobalt__gh_run_workflow'):
        assert not callclass.classify(tool, {'repo': 'example-repo'}).read, tool
        assert not prepare.is_read(tool, {'repo': 'example-repo'}), tool


def test_the_prepared_hook_lets_the_lookup_through_and_holds_nothing(manager):
    item = {'key': 'ci:example-repo:4001:1', 'title': 'rendered-layout', 'detail': 'example-repo: failure'}
    tasks = suggestions._rows(manager.store, 'SELECT id FROM tasks WHERE title=?', ('Prepared actions',))
    tid = tasks[0]['id'] if tasks else manager.store.create_task('Prepared actions', [])['id']
    req, _ = manager.store.create_prepared_request(
        source='code', item=item, task='Start an agent to fix the failing check.', kind='agent',
        prompt='x', scopes=prepare.standing_scopes(), task_id=tid, limit=100)
    manager.store.set_state(req.id, 'running')
    tool = 'mcp__github-cobalt__gh_get_workflow_run'
    assert check(manager, req, tool, {'repo': 'example-repo', 'run_id': 4001})[0] == 'allow'
    assert not (manager.store.get_request(req.id).status['prepare'].get('held'))


def test_aws_scripts_that_only_read_are_reads_and_a_change_is_still_held():
    # The three run_script cards of #971 (already reads since 51e9e4e): a stack read, a placeholder
    # that calls nothing, a Lambda read. A script that changes something stays held.
    tool = 'mcp__aws-mcp__aws___run_script'
    reads = [
        'r = await call_boto3(service_name="cloudformation", operation_name="DescribeStacks", params={})\nr',
        'result = {"note": "n/a"}\nresult',
        'r = await call_boto3(service_name="lambda", operation_name="GetFunction", params={"FunctionName": "f"})\nr',
    ]
    for code in reads:
        assert callclass.classify(tool, {'code': code}).read
        assert prepare.is_read(tool, {'code': code})
    change = 'await call_boto3(service_name="lambda", operation_name="UpdateFunctionCode", params={})'
    assert callclass.classify(tool, {'code': change}).held


# --- failed checks of one repository are one piece of work ------------------------------------

CI_A = {'key': 'ci:example-repo:4001:1', 'title': 'rendered-layout', 'when': '2026-12-09T05:16:00Z',
        'detail': 'example-repo: failure'}
CI_B = {'key': 'ci:example-repo:4002:1', 'title': 'ui-check', 'when': '2026-12-09T05:16:20Z',
        'detail': 'example-repo: failure'}
CI_OTHER = {'key': 'ci:other-repo:5001:1', 'title': 'tests', 'when': '2026-12-09T05:16:30Z',
            'detail': 'other-repo: failure'}


def test_two_failed_checks_of_one_repo_are_one_item():
    out = prepare.bursts('code', [CI_A, CI_B, CI_OTHER])
    assert len(out) == 2
    one = out[0]
    assert one['key'] == 'ci:example-repo:4001+4002'
    assert one['title'] == 'rendered-layout / ui-check'
    assert [m['text'] for m in one['messages']] == ['rendered-layout', 'ui-check']
    assert out[1] == CI_OTHER
    assert prepare.conversation('code', CI_A) == prepare.conversation('code', CI_B) == 'ci:example-repo'
    # A pull-request item keeps its own key.
    pr = {'key': 'pr:abc123', 'title': 'Add login', 'detail': 'example-repo'}
    assert prepare.conversation('code', pr) == 'pr:abc123'
    assert prepare.bursts('code', [pr, CI_A]) == [pr, CI_A]


def test_one_repo_failing_twice_in_a_sweep_makes_one_prepared_ask(manager):
    manager.execute = AsyncMock()
    items = prepare.bursts('code', [CI_A, CI_B])
    asyncio.run(prepare.handle(manager, 'code', items,
                               [_act(items[0]['key'], kind='agent', task='Start an agent to fix the checks.')]))
    rows = suggestions._rows(manager.store, 'SELECT request_id FROM prepared_actions WHERE source=?', ('code',))
    assert len(rows) == 1 and manager.execute.await_count == 1


def test_a_later_failure_of_the_same_repo_does_not_open_a_second_ask(manager):
    manager.execute = AsyncMock()
    asyncio.run(prepare.handle(manager, 'code', [CI_A],
                               [_act(CI_A['key'], kind='agent', task='Start an agent to fix the check.')]))
    first = suggestions._rows(manager.store, 'SELECT request_id FROM prepared_actions', ())[0]['request_id']
    manager.store.set_state(first, 'pending')
    asyncio.run(prepare.handle(manager, 'code', [CI_B], [_act(CI_B['key'], kind='agent', task='Fix ui-check.',
                                                              open='none')]))
    rows = suggestions._rows(manager.store, 'SELECT request_id FROM prepared_actions', ())
    assert [r['request_id'] for r in rows] == [first]


# --- a second reply into one chat folds into the reply already waiting -------------------------

def _pending_reply(manager, item):
    req = make_chat_request(manager, item)
    manager.store.set_state(req.id, 'running')
    assert check(manager, req, 'mcp__host__telegram_send', {'chat': '4242', 'text': 'On it.'})[0] == 'deny'
    asyncio.run(prepare.finish(manager, req, {'ok': True, 'outcome': 'quiet'}))
    assert manager.store.get_request(req.id).state == 'pending'
    return req


def test_a_second_reply_into_the_same_chat_folds_into_the_waiting_one(manager, monkeypatch):
    # Cards #913 and #914, 15 seconds apart, one colleague, one chat.
    monkeypatch.setattr(prepare, 'ask_model', AsyncMock(return_value='{"completes": true, "why": "ok"}'))
    manager.execute = AsyncMock()
    manager._run_tasks = {}
    req = _pending_reply(manager, BURST[0])
    sends = manager.send_to_approver.await_count
    later = {**BURST[1], 'key': '4242:102'}

    async def go():
        await prepare.handle(manager, 'cobalt_chat', [later], [_act(later['key'], kind='reply', open='new',
                                                                   task='Reply to Avery.')])
        for _ in range(20):
            await asyncio.sleep(0)
    asyncio.run(go())
    rows = suggestions._rows(manager.store, 'SELECT request_id FROM prepared_actions', ())
    assert [r['request_id'] for r in rows] == [req.id]           # no second ask
    again = manager.store.get_request(req.id)
    assert again.status['prepare']['revised'] and len(again.status['prepare']['item']['messages']) == 2
    assert manager.send_to_approver.await_count == sends         # no card until the one redraft is held


def test_separate_work_of_another_kind_in_that_chat_still_gets_its_own_ask(manager):
    manager.execute = AsyncMock()
    _pending_reply(manager, BURST[0])
    other = {**BURST[1], 'key': '4242:106', 'title': 'Avery Stone: separately email the auditors the Q3 file'}
    asyncio.run(prepare.handle(manager, 'cobalt_chat', [other], [_act(other['key'], kind='email', open='new')]))
    rows = suggestions._rows(manager.store, 'SELECT request_id FROM prepared_actions', ())
    assert len(rows) == 2 and manager.execute.await_count == 1


def test_replying_in_chat_rule():
    held = SimpleNamespace(status={'prepare': {'kind': 'reply', 'held': {'tool': 'mcp__host__telegram_send'}}})
    email = SimpleNamespace(status={'prepare': {'kind': 'email', 'held': {'tool': 'mcp__cobalt-google__send_gmail'}}})
    preparing = SimpleNamespace(status={'prepare': {'kind': 'reply'}})
    assert prepare.replying_in_chat('cobalt_chat', held, {'kind': 'reply'})
    assert prepare.replying_in_chat('cobalt_chat', preparing, {'kind': 'reply'})
    assert not prepare.replying_in_chat('cobalt_chat', email, {'kind': 'reply'})
    assert not prepare.replying_in_chat('cobalt_chat', held, {'kind': 'email'})
    assert not prepare.replying_in_chat('cobalt_mail', held, {'kind': 'reply'})


# --- an invite's card names who invited him ---------------------------------------------------

DESCRIPTION = ('<br>──────────<br><br>Riley Moss is inviting you to a scheduled Zoom meeting.<br>Join Zoom '
               'Meeting<br>https://zoom.example/j/1<br><br>Meeting ID: 1')


def _rsvp(item):
    req = SimpleNamespace(status={'feed_source': 'calendar', 'prepare': {'item': item}})
    return askcard.describe(req, 'mcp__example-drive__manage_event',
                            {'action': 'respond', 'event_id': 'evt-9', 'response': 'accepted'})


def test_an_invite_card_names_the_inviter_not_the_description():
    d = _rsvp({'key': 'example-drive:evt', 'title': 'Startup Bootcamp', 'detail': DESCRIPTION})
    assert d['who'] == 'Riley Moss' and '<br>' not in d['who']
    assert 'Startup Bootcamp' in d['fields'] and 'answer: accept' in d['fields']


def test_an_invite_card_without_a_sender_says_the_organizer():
    d = _rsvp({'key': 'example-drive:evt', 'title': 'Planning', 'detail': 'Agenda<br>1. Budget'})
    assert d['who'] == 'the organizer'
    d = _rsvp({'key': 'example-drive:evt', 'title': 'Planning', 'detail': 'Riley Moss <riley@example.org>'})
    assert d['who'] == 'Riley Moss'
