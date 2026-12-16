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


def test_channel_calls_only_from_sender_or_existing_exception(source):
    actual = {k: v for k, v in source['channel'].items() if k.split(' -> ')[0] not in SENDER}
    unchanged(actual, BASELINE['channel'])


def test_inbound_dispatch_only_from_inbox_or_existing_exception(source):
    actual = {k: v for k, v in source['inbound'].items()
              if k.split(' -> ')[0] != 'inkbox_claude/gate/inbox.py::Inbox._drain'}
    unchanged(actual, BASELINE['inbound'])


def test_old_judgments_have_no_new_callers(source):
    # Conservative: includes group and lifecycle callers, rather than silently declaring
    # their shared methods unreachable from an owner turn.
    unchanged(source['old'], BASELINE['old'])


def test_message_deciders_have_no_new_entry_points(source):
    unchanged(source['decisions'], BASELINE['decisions'])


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


def test_sender_exceptions_still_name_existing_functions():
    _, _, functions = inventory()
    assert not SENDER - functions.keys(), f'Stale sender exceptions: {SENDER - functions.keys()}'


def test_inspecting_sender_binding_is_not_a_send():
    scan = Inventory('inkbox_claude/example.py')
    scan.visit(ast.parse('getattr(manager.send_fn, "__self__", None)\ngetattr(manager, "send_fn", None)'))
    assert not scan.rows['channel']
