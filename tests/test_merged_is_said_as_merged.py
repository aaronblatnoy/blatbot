"""A merge that went through is never said to have failed, and nothing of the machinery is in what he reads.
The incident (2026-12-24): merged, the deploy refused for want of a stack's name, and he read that the merge had not
gone through. Every name here is made up."""
import asyncio
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import agentmux, askcard, codework, deployfail, devwork, ownertext, proof
from inkbox_claude.gate.manager import GateSessionManager
import source_scan
from test_prepare import manager  # noqa: F401 - the shared manager

PR = 'https://github.com/made-up/orchard/pull/9'
COMMAND = 'cd infra && npm ci && npx cdk deploy --profile example'
STACKS = ('added 13 packages\nBundling asset Orchard/Stage...\nSince this app includes more than a single stack, specify '
          'which stacks to use (wildcards are supported) or specify `--all`\nStacks: Orchard · OrchardAudit\n')


@pytest.mark.parametrize('output,code,kind,words', [
    (STACKS, 1, 'which', 'the project has 2 parts to deploy and the command names none, so nothing was deployed'),
    ('Error: ExpiredToken: The security token included in the request is expired', 1, 'sign_in', 'has expired'),
    ('User is not authorized to perform: x:Deploy', 1, 'sign_in', 'not allowed'),
    ('src/app.ts(4,2): error TS2322: Type string', 2, 'build', 'type error'),
    ("Error: Cannot find module 'left-pad'", 1, 'build', 'package'),
    ('Command "npm run build" exited with 1', 1, 'build', 'did not build'),
    ('bash: fly: command not found', 127, 'command', 'does not fit'),
    ('', 124, 'timeout', 'out of time'),
    ('fatal: /srv/x tangled', 1, 'other', 'do not recognise'),
])
def test_each_class_of_failed_deploy_has_its_own_plain_sentence(output, code, kind, words):
    why = deployfail.classify(output, code)
    assert why.cls == kind and words in why
    said = deployfail.line(why)
    assert said.startswith('Merged, but not deployed: ') and 'log' not in said and '\n' not in said
    assert not any(ln.strip() and len(ln) > 12 and ln.strip() in said for ln in output.splitlines())


def test_only_a_part_the_tool_named_reaches_the_command():
    names = ('Orchard', 'OrchardAudit')
    assert deployfail.with_answer(COMMAND, names, 'All of them') == COMMAND + ' --all'
    assert deployfail.with_answer(COMMAND, names, 'just OrchardAudit please') == COMMAND + ' OrchardAudit'
    assert deployfail.with_answer(COMMAND, names, 'x; rm -rf /') == ''
    assert deployfail.with_answer('make ship', names, 'All of them') == ''


@pytest.fixture
def merged(manager, monkeypatch, tmp_path):
    """An approved merge that goes through, whose deploy prints `out`; the messages and the card's line."""
    ran, card = [], AsyncMock(return_value=True)

    async def gh(args, timeout=60):
        return (0, '') if args[:2] == ['pr', 'merge'] else (0, '{"state": "MERGED"}')

    async def run(cmd, cwd=None, timeout=300.0, extra_env=None, **kw):
        if cmd[0] == 'bash':
            ran.append(cmd[-1])
            out = manager.outputs.pop(0)
            return (0, 'ok', '') if out is None else (1, out, '')
        return 0, 'origin/main', ''
    monkeypatch.setattr(codework, '_gh', gh)
    monkeypatch.setattr(devwork, '_run', run)
    monkeypatch.setattr(devwork, '_cleanup', AsyncMock())
    monkeypatch.setattr(devwork, 'base_dir', lambda: tmp_path)
    (tmp_path / 'repos' / 'made-up__orchard' / '.git').mkdir(parents=True)
    monkeypatch.setattr(askcard, 'settle', card)

    def go(*outputs, tapped=True):
        manager.outputs = list(outputs)
        req, _ = manager.store.create_request_once(
            chat_id='owner', sender='owner', sender_name='', mode='console', subject='', original_message='Add a fallback',
            summary='Add a fallback', scopes=[], prompt='x', state='approved', bypass_dedupe=True,
            task_id=manager.store.create_task('Orchard', [])['id'])
        manager.store.set_state(req.id, 'approved', status={
            **({'card_taps': [{'write': 'merge'}]} if tapped else {}),
            'confirm': {'tool': codework.MERGE_TOOL, 'kind': 'merge', 'args': {
                'repo': 'made-up/orchard', 'pr': PR, 'summary': 'adding a fallback', 'deploy': COMMAND}}})
        asyncio.run(manager.perform_confirmed(manager.store.get_request(req.id)))
        return req.id
    return SimpleNamespace(m=manager, go=go, ran=ran, card=card,
                           said=lambda: [c.args[0] for c in manager.send_to_approver.await_args_list])


def test_a_merge_whose_deploy_failed_is_said_once_as_merged(merged):
    merged.go('Command "npm run build" exited with 1')
    line = merged.card.await_args.args[2]
    assert line == 'Merged, but not deployed: the project did not build. Tell me to fix it and I will open the change.'
    assert merged.said() == []                      # the card he pressed says it; no second message repeats it


def test_a_yes_in_words_gets_the_message(merged):
    merged.go('Command "npm run build" exited with 1', tapped=False)
    assert len(merged.said()) == 1 and merged.said()[0].startswith('Merged, but not deployed: ')
    assert merged.card.await_args.args[2] == 'Merged, not deployed.'


def test_a_deploy_that_wants_a_name_asks_for_it_and_his_answer_deploys(merged):
    rid = merged.go(STACKS, None)
    waiting = merged.m.store.get_request(rid)
    assert waiting.state == 'pending' and askcard.waits_on_answer(waiting)
    assert merged.card.await_args.args[2] == 'Merged.'
    assert len(merged.said()) == 1 and 'nothing was deployed' in merged.said()[0]
    assert waiting.status['ask']['options'] == ['All of them', 'Orchard', 'OrchardAudit', 'Leave it']

    async def answer():
        assert (await merged.m.decide_request(rid, 'answer', note='Orchard'))['ok']
        await asyncio.gather(*list(codework._tasks.values()))
    asyncio.run(answer())
    assert merged.ran == [COMMAND, COMMAND + ' Orchard']
    assert merged.said()[-1] == 'Deployed.' and merged.m.store.get_request(rid).state == 'done'


def test_nothing_ever_says_a_merge_that_went_through_did_not(merged):
    for out in (STACKS, 'Command "npm run build" exited with 1', 'who knows'):
        for tapped in (True, False):
            merged.go(out, tapped=tapped)
    every = merged.said() + [c.args[2] for c in merged.card.await_args_list]
    assert every and not any('did not go through' in t or ' log' in t for t in every)


# -- no terminal command, no session name ----------------------------------------------------------------------------

@pytest.mark.parametrize('text,left', [
    ('Done.\n\ntmux attach -t blatbot-code-41', 'Done.'),
    ('Fixed the export. (tmux blatbot-dev-7)', 'Fixed the export.'),
    ('It runs in blatbot-code-41-2 now.', 'It runs in the coding session now.'),
    ('On it.\nAttach on night-owl: tmux attach -t <name>', 'On it.'),
    ('The dev-2 server and https://example.com/blatbot-code-41 stay.', 'The dev-2 server and https://example.com/blatbot-code-41 stay.'),
])
def test_no_message_to_him_holds_a_terminal_command_or_a_session_name(monkeypatch, text, left):
    monkeypatch.setattr(agentmux, 'prefix', lambda: 'blatbot')
    assert ownertext.strip_ids(text) == left


@pytest.mark.slow
def test_no_code_writes_a_terminal_line_for_him():
    from pathlib import Path
    import ast
    for path in Path(codework.__file__).parent.glob('*.py'):
        _, tree = source_scan.parsed(path)
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef,
                ast.AsyncFunctionDef)) and n.body and isinstance(n.body[0], ast.Expr)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                assert 'tmux attach' not in n.value, f'{path.name}:{n.lineno}'


# -- a missing picture is worth a word only when there is a screen -------------------------------------------------------

@pytest.mark.parametrize('files,shown', [
    (['pipeline/sources/manual.py', 'tests/test_manual.py'], False),
    (['app/api.py', 'docs/index.html', 'web/page.test.tsx'], False),
    (['app/api.py', 'src/pages/Members.tsx'], True),
    (['frontend/list.js'], True),
    ([], True),                      # not known: said, as before
])
def test_a_missing_picture_is_said_only_for_a_change_with_a_screen(files, shown):
    req = SimpleNamespace(id=1, state='pending', original_message='Add a fallback', prompt='', status={
        'code': {'repo': 'made-up/orchard', 'state': 'ready', 'files': files}, 'proof': {}})
    assert bool(proof.card_line(req)) is shown
