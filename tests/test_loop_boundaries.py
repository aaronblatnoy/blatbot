"""Ratchet the existing loop boundaries without granting exceptions to new symbols."""
import ast
import json

import pytest

from loop_source import ROOT, Inventory, SENDER, inventory

BASELINE = json.loads((ROOT / 'tests/fixtures/loop_allowlist.json').read_text())


@pytest.fixture(scope='module')
def source():
    rows, _, fingerprints = inventory()
    return {kind: {key: {'count': count, 'body': fingerprints.get(key.split(' -> ')[0], '')}
                   for key, count in found.items()} for kind, found in rows.items()}


def unchanged(actual, expected):
    added = {k: v for k, v in actual.items() if expected.get(k) != v}
    stale = {k: v for k, v in expected.items() if actual.get(k) != v}
    assert not added and not stale, f'New or changed boundaries: {added}\nStale exceptions: {stale}'


@pytest.mark.slow
def test_channel_calls_only_from_sender_or_existing_exception(source):
    actual = {k: v for k, v in source['channel'].items() if k.split(' -> ')[0] not in SENDER}
    unchanged(actual, BASELINE['channel'])


@pytest.mark.slow
def test_inbound_dispatch_only_from_inbox_or_existing_exception(source):
    actual = {k: v for k, v in source['inbound'].items()
              if k.split(' -> ')[0] != 'inkbox_claude/gate/inbox.py::Inbox._drain'}
    unchanged(actual, BASELINE['inbound'])


@pytest.mark.slow
def test_old_judgments_have_no_new_callers(source):
    # Conservative: includes group and lifecycle callers, rather than silently declaring
    # their shared methods unreachable from an owner turn.
    unchanged(source['old'], BASELINE['old'])


@pytest.mark.slow
def test_message_deciders_have_no_new_entry_points(source):
    unchanged(source['decisions'], BASELINE['decisions'])


# Where an answer to a request's card arrives: the Telegram card's tap handlers (all of askcard.py), the console's card
# buttons and its decide route, his Edit words after Edit, the choice and code buttons on a held request
# (followbuttons.py) and the usage-limit card and notice (limithold.tap). Transport only: each writes the answer's
# inbox event.
PRESS_HANDLERS = ('inkbox_claude/gate/askcard.py::', 'inkbox_claude/console/api.py::answer_request ',
                  'inkbox_claude/console/routes.py::', 'inkbox_claude/gate/manager.py::GateSessionManager.take_card_edit ',
                  'inkbox_claude/gate/followbuttons.py::', 'inkbox_claude/gate/limithold.py::tap ')
ANSWER_CONSUMER = 'inkbox_claude/gate/cardanswer.py::'


@pytest.mark.slow
def test_card_answers_are_carried_out_only_from_their_inbox_event(source):
    direct = {k: v for k, v in source['carry'].items() if k.startswith(PRESS_HANDLERS)}
    assert not direct, f'A press handler carries out an answer itself instead of writing its event: {direct}'
    consumer = {k for k in source['carry'] if k.startswith(ANSWER_CONSUMER)}
    for executor in ('manager.decide_request', '.referent.make_draft', '.alwaysrules.add', '.ownaccess.always',
                     'manager.perform_confirmed', '.agentmodel.rerun_on_default', '.codework.retry',
                     '.codework.update_and_merge', '.codework.skip_update',
                     '.limithold.run_one', '.limithold.drop_one', '.limithold.release', '.limithold.drop'):
        assert any(k.endswith(' -> ' + executor) for k in consumer), executor


@pytest.mark.parametrize('statement', [
    'async def _tap(manager, t):\n await manager.decide_request(1, "yes", source="telegram card")',
    'async def _tap_draft(manager, t, req, say):\n from . import referent\n await referent.make_draft(manager, None, req)',
    'async def console_decide(manager, rid, choice):\n from . import alwaysrules\n alwaysrules.add(manager.store, "t")',
    'async def _tap_ready(manager, t, req):\n await manager.perform_confirmed(req)',
])
def test_inventory_detects_a_press_handler_carrying_out(statement):
    scan = Inventory('inkbox_claude/gate/askcard.py')
    scan.visit(ast.parse(statement))
    assert {k: v for k, v in scan.rows['carry'].items() if k.startswith(PRESS_HANDLERS)}


@pytest.mark.parametrize('path,statement', [
    ('inkbox_claude/gate/followbuttons.py', 'async def tap(manager, tap):\n await manager.decide_request(1, "yes")'),
    ('inkbox_claude/gate/followbuttons.py',
     'async def tap(manager, tap):\n from . import agentmodel\n await agentmodel.rerun_on_default(manager, 1)'),
    ('inkbox_claude/gate/limithold.py', 'async def tap(manager, t):\n await run_one(manager, 1)\n'
                                        ' from . import limithold\n await limithold.run_one(manager, 1)'),
])
def test_inventory_detects_a_held_request_button_carrying_out(path, statement):
    scan = Inventory(path)
    scan.visit(ast.parse(statement))
    assert {k: v for k, v in scan.rows['carry'].items() if k.startswith(PRESS_HANDLERS)}


@pytest.mark.parametrize('statement,category', [
    ('import inkbox_claude.telegram as channel\nchannel.send_message("1", "test")', 'channel'),
    ('from inkbox_claude.telegram import edit_buttons as edit\nedit("1", "2", [])', 'channel'),
    ('asyncio.to_thread(identity.send_text, text="test")', 'channel'),
    ('session.handle_inbound("test", "console", {})', 'inbound'),
    ('picker.judge_action(message="test")', 'old'),
    ('def match_new_message(body):\n return True', 'decisions'),
])
def test_inventory_detects_new_boundary(statement, category):
    scan = Inventory('inkbox_claude/new_module.py')
    scan.visit(ast.parse(statement))
    assert scan.rows[category]
    with pytest.raises(AssertionError):
        unchanged(dict(scan.rows[category]), {})


def test_removed_exception_fails():
    with pytest.raises(AssertionError, match='Stale exceptions'):
        unchanged({}, {'removed.py::handler -> channel.send_message': 1})


def test_added_call_in_existing_symbol_fails():
    with pytest.raises(AssertionError):
        unchanged({'module.py::handler -> channel.send_message': 2},
                  {'module.py::handler -> channel.send_message': 1})


def test_reordering_persistence_and_dispatch_changes_fingerprint():
    def scan(body):
        result = Inventory('inkbox_claude/example.py')
        result.visit(ast.parse('async def receive():\n' + body))
        return result
    before = scan(' await inbox.submit()\n await session.handle_inbound()')
    after = scan(' await session.handle_inbound()\n await inbox.submit()')
    assert before.rows == after.rows
    assert before.fingerprints != after.fingerprints


def test_outbox_facade_is_not_a_channel_transport():
    scan = Inventory('inkbox_claude/example.py')
    scan.visit(ast.parse('from . import outcomes\noutcomes.send_message({})'))
    assert not scan.rows['channel']


@pytest.mark.slow
def test_sender_exceptions_still_name_existing_functions():
    _, _, functions = inventory()
    assert not SENDER - functions.keys(), f'Stale sender exceptions: {SENDER - functions.keys()}'


def test_inspecting_sender_binding_is_not_a_send():
    scan = Inventory('inkbox_claude/example.py')
    scan.visit(ast.parse('getattr(manager.send_fn, "__self__", None)\ngetattr(manager, "send_fn", None)'))
    assert not scan.rows['channel']
