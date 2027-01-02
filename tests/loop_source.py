"""Static boundary inventory. Deliberately conservative: ambiguous edges need review."""
from __future__ import annotations

import ast
import hashlib
import json
from collections import Counter
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHANNEL = {
    'send_message', 'send_photo', 'send_album', 'send_document', 'send_video',
    'edit_message', 'edit_caption', 'edit_buttons', 'send_text', 'send_imessage',
    'send_email', 'send_whatsapp', 'send_fn', 'send_to_contact',
}
INBOUND = {'handle_inbound', '_handle_inbound', 'tap', '_tap', '_receive_once',
           '_on_text_received_once', '_on_imessage_received_once', '_telegram_route',
           '_telegram_dispatch', '_run_external_turn', '_run_a2a_turn'}
OLD = {'route', 'plan_query', 'plain_talk'}
START = {'execute', 'perform_confirmed', 'run_event', 'start_event', 'start_run',
         'run_owed', '_run_for_call', '_dev_work', '_steer_into_run', 'create_task'}
WRITES = {'insert_inbox_event', 'submit', 'enqueue_timer_event', 'enqueue_goal_event'}
# What carries out an answer to a request's card. Reached for a card answer only from that answer's own inbox
# event (gate/cardanswer.py), never from a press handler or the console's route.
CARRY = {'decide_request', 'perform_confirmed', 'make_draft', 'always', 'add', 'decide', 'edit', 'execute', '_act',
         'rerun_on_default', 'retry', 'update_and_merge', 'skip_update', 'run_one', 'drop_one', 'release', 'drop'}
CARRY_OWNERS = {'manager', 'self', 'm', 'referent', 'ownaccess', 'alwaysrules', 'suggestions', '_sg', 'goals',
                '_suggestions', '_goals', 'agentmodel', 'codework', 'limithold'}
# These functions are transport implementations or drain already claimed rows.
SENDER = {
    'inkbox_claude/gateway.py::InkboxGateway.send_to_contact',
    'inkbox_claude/gateway.py::InkboxGateway._send_album',
    'inkbox_claude/whatsapp.py::send',
    'inkbox_claude/telegram.py::send_photo',
    'inkbox_claude/telegram.py::send_album',
    'inkbox_claude/gate/manager.py::GateSessionManager._deliver_outbox',
    'inkbox_claude/gate/manager.py::GateSessionManager._outbox_fallback',
    'inkbox_claude/gate/manager.py::GateSessionManager._fallback_outbox',
    'inkbox_claude/gate/manager.py::GateSessionManager._dispatch_held',
}


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return dotted(node.value) + '.' + node.attr
    if isinstance(node, ast.Call):
        return dotted(node.func) + '()'
    return ''


def stable_ast(value):
    """Ignore empty optional fields added by newer Python parser versions."""
    if isinstance(value, ast.AST):
        return {'node': type(value).__name__, **{key: stable_ast(item)
                for key, item in ast.iter_fields(value) if item is not None and item != []}}
    if isinstance(value, list):
        return [stable_ast(item) for item in value]
    if isinstance(value, (bytes, complex)) or value is Ellipsis:
        return repr(value)
    return value


class Inventory(ast.NodeVisitor):
    def __init__(self, path):
        self.path = path
        self.stack = []
        self.rows = {k: Counter() for k in ('channel', 'inbound', 'old', 'decisions', 'work', 'writes', 'carry')}
        self.lines = {}
        self.aliases = {}
        self.fingerprints = {}

    @property
    def symbol(self):
        return self.path + '::' + ('.'.join(self.stack) or '<module>')

    def add(self, category, name, node):
        key = self.symbol + ' -> ' + name
        self.rows[category][key] += 1
        self.lines[key] = node.lineno

    def visit_ImportFrom(self, node):
        for item in node.names:
            self.aliases[item.asname or item.name] = (node.module or '') + '.' + item.name

    def visit_Import(self, node):
        for item in node.names:
            self.aliases[item.asname or item.name] = item.name

    def visit_ClassDef(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_FunctionDef(self, node):
        self.stack.append(node.name)
        self.fingerprints[self.symbol] = hashlib.sha256(json.dumps(stable_ast(node), sort_keys=True).encode()).hexdigest()
        # Inventory recognizers as well as model judgments. These may decide by returning
        # a match, a bool or a structured object, not only by calling a model.
        if (node.name.startswith(('judge_', 'decide', '_decide', 'match', 'parse_chat'))
                or node.name in {'protocol', 'handle_approver_command', 'handle_followup_phrase',
                                 '_route_and_act_turn', '_handle_inbound', 'handle_task_command',
                                 '_burst_target', '_maybe_stop_running', 'capture_chat_secret',
                                 'answer', 'translate', 'plan'}):
            self.add('decisions', '<definition>', node)
        self.generic_visit(node)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node):
        # Include passed callables, e.g. asyncio.to_thread(identity.send_text, ...).
        targets = [node.func]
        if dotted(node.func).rsplit('.', 1)[-1] in {'to_thread', 'run_in_executor'}:
            targets += [a for a in node.args if isinstance(a, (ast.Name, ast.Attribute))]
        for target in targets:
            name = dotted(target)
            first, sep, rest = name.partition('.')
            name = self.aliases.get(first, first) + (sep + rest if sep else '')
            leaf = name.rsplit('.', 1)[-1]
            if leaf in CHANNEL and '.outcomes.' not in name:
                self.add('channel', name, node)
            if leaf in INBOUND:
                self.add('inbound', name, node)
            if leaf.startswith('judge_') or leaf in OLD or 'decidegraph.decide' in name:
                self.add('old', name, node)
            if leaf in START:
                self.add('work', name, node)
            if leaf in WRITES:
                self.add('writes', name, node)
            if leaf in CARRY and '.' in name and name.split('.')[-2] in CARRY_OWNERS:
                self.add('carry', name, node)
        # Dynamic provider lookup is also a channel send.
        if (dotted(node.func).rsplit('.', 1)[-1] in {'getattr', 'require_method'}
                and any(isinstance(a, ast.Constant) and isinstance(a.value, str)
                        and a.value in CHANNEL - {'send_fn'} for a in node.args)):
            self.add('channel', ast.unparse(node.func) + '(channel method)', node)
        self.generic_visit(node)


@lru_cache(maxsize=None)
def inventory(root=ROOT):
    """Read once per test process: the result is shared, a test only reads it."""
    rows = {k: {} for k in ('channel', 'inbound', 'old', 'decisions', 'work', 'writes', 'carry')}
    lines = {}
    fingerprints = {}
    for path in sorted((root / 'inkbox_claude').rglob('*.py')):
        scan = Inventory(path.relative_to(root).as_posix())
        scan.visit(ast.parse(path.read_text(), filename=str(path)))
        for kind, found in scan.rows.items():
            rows[kind].update(found)
        lines.update(scan.lines)
        fingerprints.update(scan.fingerprints)
    return rows, lines, fingerprints
