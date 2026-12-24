"""A coding session's proof is collected from where it was told to save it; a run of the bot's own making that ends
without a send says its own closing words; every header on the ready-change path passes the header rule.

The miss (2026-12-19), on made-up data here: a session saved five pictures and a recording in its own scratch folder
and listed them in proof.json; one path outside the worktree threw all of it away without a word, the card was never
sent, and a proof capture refused Read and Glob reached him as "A request from 7:20 PM didn't go through".
"""
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import agentmux, cardrules, devwork, imagetool, proof, wording


def _png(path):
    from PIL import Image
    Image.new('RGB', (24, 16), (200, 40, 40)).save(path)
    return path


def _mp4(path):
    path.write_bytes(b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 64)
    return path


# -- where a session saves its proof, and what is collected -------------------------------------------------------

def test_the_brief_names_the_one_proof_folder_and_its_limits(tmp_path, monkeypatch):
    monkeypatch.setenv('GATE_DEV_DIR', str(tmp_path))
    shots = devwork.proof_dir('20261219-000000-r1')
    assert shots == tmp_path / 'proof' / '20261219-000000-r1'
    ask = devwork.DevAsk(owner='example-org', name='example-app', task='Add a panel', text='Add a panel')
    for prompt in (devwork._pr_prompt(ask, 'b', 'main', shots=shots), devwork._prompt(ask, 'b', 'main', shots=shots)):
        assert str(shots) in prompt and f'at most {proof.MAX_IMAGES} pictures' in prompt
        assert proof.NONVISUAL_FILE in prompt and 'proof.json' not in prompt


def test_the_session_may_write_its_proof_folder(tmp_path):
    meta = {'dir': str(tmp_path), 'cwd': str(tmp_path / 'wt'), 'name': 'code-1', 'session_id': 'abc',
            'proof_dir': str(tmp_path / 'proof' / 'r1')}
    script = agentmux._script(meta, {}, '')
    assert f"--add-dir {tmp_path / 'proof' / 'r1'}" in script


def test_an_option_that_takes_several_values_never_stands_right_before_the_prompt(tmp_path):
    """--add-dir and --mcp-config each take several values: one of them as the last option takes the prompt for one
    more value, and the session starts with nothing to do. Whatever is set, the word before the prompt is an option
    that takes none (--strict-mcp-config) or the one value of an option that takes exactly one (--model)."""
    import shlex
    for model in ('', 'big-model'):
        for proof_dir in ('', str(tmp_path / 'proof' / 'r1')):
            meta = {'dir': str(tmp_path), 'cwd': str(tmp_path / 'wt'), 'name': 'code-1', 'session_id': 'abc',
                    'proof_dir': proof_dir}
            line = [l for l in agentmux._script(meta, {}, model).splitlines() if l.startswith('exec ')][0]
            words = shlex.split(line.split('"$(cat')[0])
            last, before = words[-1], words[-2]
            assert last == '--strict-mcp-config' or (before == '--model' and last == model), words[-4:]
            for several in ('--add-dir', '--mcp-config'):
                if several in words:
                    after = words[words.index(several) + 2]
                    assert after.startswith('--'), (several, after)


def test_proof_is_collected_from_the_folder_the_worktree_and_its_own_scratch_and_nothing_else(tmp_path, monkeypatch):
    monkeypatch.setattr(imagetool, 'GENERATED_DIR', tmp_path / 'kept')
    sid = '0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b'
    scratch = tmp_path / f'claude-{os.getuid()}' / '-home-someone-wt' / sid / 'scratchpad'
    scratch.mkdir(parents=True)
    monkeypatch.setattr('tempfile.gettempdir', lambda: str(tmp_path))
    wt, shots, elsewhere = tmp_path / 'wt', tmp_path / 'proof' / 'r1', tmp_path / 'elsewhere'
    for d in (wt, shots, elsewhere):
        d.mkdir(parents=True)
    _png(shots / 'one.png')
    pictures = [str(_png(scratch / f'shot{i}.png')) for i in range(5)]       # five: none is cut
    clip = str(_mp4(scratch / 'toggle.mp4'))
    bad = scratch / 'broken.png'
    bad.write_bytes(b'not a picture')
    outside = str(_png(elsewhere / 'someone-else.png'))
    (wt / 'proof.json').write_text(json.dumps({'images': pictures + [str(bad), outside], 'videos': [clip]}))
    got = devwork.collect_proof({'proof_dir': str(shots), 'session_id': sid}, wt, 'r1')
    assert len(got['images']) == 6 and len(got['videos']) == 1          # the good ones are all kept
    assert all(Path(p).parent == tmp_path / 'kept' / 'proof' for p in got['images'] + got['videos'])
    refused = {r['name']: r['why'] for r in got['refused']}
    assert set(refused) == {'broken.png', 'someone-else.png'}
    assert 'outside' in refused['someone-else.png']
    assert got['folder'] == str(shots)


def test_another_sessions_scratch_folder_is_not_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr('tempfile.gettempdir', lambda: str(tmp_path))
    mine, other = '11111111-2222-3333-4444-555555555555', '99999999-8888-7777-6666-555555555555'
    (tmp_path / f'claude-{os.getuid()}' / 'proj' / other).mkdir(parents=True)
    assert proof.scratch_roots(mine) == []
    assert proof.scratch_roots('../../etc') == []


def test_more_pictures_than_the_limit_are_named_not_dropped_silently(tmp_path):
    shots = tmp_path / 'proof'
    shots.mkdir()
    for i in range(proof.MAX_IMAGES + 2):
        _png(shots / f'p{i:02d}.png')
    got = proof.collect(shots, dest=tmp_path / 'kept')
    assert len(got['images']) == proof.MAX_IMAGES
    assert [r['name'] for r in got['refused']] == [f'p{proof.MAX_IMAGES:02d}.png', f'p{proof.MAX_IMAGES + 1:02d}.png']


def test_a_backend_only_session_says_why_in_its_folder(tmp_path):
    shots = tmp_path / 'proof'
    shots.mkdir()
    (shots / proof.NONVISUAL_FILE).write_text('Only the members API changed; no page shows it.')
    got = proof.collect(shots, dest=tmp_path / 'kept')
    assert got['nonvisual'].startswith('Only the members API')


# -- a run of the bot's own making ends without a send: its own closing words -------------------------------------

CLOSING = ("The combined change is built, passes every check and waits for your yes to merge. The screenshots are "
           "ready on the server; the short recording of the panel could not be found because the list of file names "
           "is in a file this step may not open.")


def test_a_refused_run_that_explained_itself_gives_its_own_words():
    status = {'ok': False, 'final_status': CLOSING + '\nSTATUS: FAILED',
              'denied': [{'tool': 'Read', 'reason': 'scope'}, {'tool': 'Glob', 'reason': 'scope'}]}
    message = wording.failure_message('Capture and send the missing screenshot', status)
    assert message == CLOSING
    assert 'go through' not in message and '—' not in message


def test_the_generic_line_has_no_dash_and_a_bots_own_step_is_named_by_its_work(tmp_path):
    status = {'ok': False, 'denied': [{'tool': 'Read', 'reason': 'scope'}]}
    line = wording.failure_message('Fix the members page', status)
    assert '—' not in line and line.startswith("Fix the members page didn't go through: ")
    parent = SimpleNamespace(id=1, summary='Add the donors panel', original_message='Add the donors panel',
                             mode='telegram', created_at=0, status={})
    child = SimpleNamespace(id=2, summary='Capture and send the missing screenshot of the example-org/example-app '
                                          'build: adding the donors panel to the page. It has motion.',
                            original_message='x', mode='telegram', created_at=0,
                            status={'action_parent_id': 1, 'proof_capture': True})
    store = SimpleNamespace(get_request=lambda rid: parent if rid == 1 else None)
    title = wording.plain_title(store, child)
    assert title == 'The proof for add the donors panel' and 'a request from' not in title.lower()


def test_a_bot_made_run_ending_without_a_send_delivers_its_closing_words(tmp_path):
    from test_gate import make_manager, approver_meta
    from test_limithold import ask
    manager, sent = make_manager(tmp_path)
    parent = ask(manager, text='Add the donors panel')
    manager.store.set_state(parent.id, 'pending', status={'confirm': {'tool': 'mcp__host__merge_pr', 'args': {}}})  # its card
    req = ask(manager, text='Capture and send the missing screenshot of the build')
    manager.store.set_state(req.id, 'approved', status={'silent_action': True, 'action_parent_id': parent.id,
                                                        'proof_capture': True})
    session = manager.get('owner')
    session.mode, session.reply_meta = 'imessage', approver_meta()
    manager.executor.result = {'ok': False, 'final_status': CLOSING, 'outcome': 'none', 'tool_calls': ['Read'],
                               'denied': [{'tool': 'Read', 'reason': 'scope'}, {'tool': 'Glob', 'reason': 'scope'}]}
    asyncio.run(manager.execute(manager.store.get_request(req.id)))
    said = '\n'.join(item[1] for item in sent)
    assert 'waits for your yes to merge' in said
    assert "didn't go through" not in said and 'a request from' not in said.lower()


# -- headers on this path ------------------------------------------------------------------------------------------

def test_every_header_on_the_ready_change_path_passes_the_header_rule():
    from inkbox_claude.gate import failedwrite, codework
    req = SimpleNamespace(id=5, original_message='Add the donors panel animation', prompt='', state='done',
                          status={'code': {'repo': 'example-org/example-app', 'state': 'ready'}})
    body, meta = proof.pending(req)
    head = body.split('</b>', 1)[0].replace('<b>', '')
    assert not cardrules.header_problem(head) and head != 'Build proof'
    assert 'telegram_buttons' in meta
    for call in ({'tool': codework.MERGE_TOOL}, {'tool': 'mcp__host__send_message', 'kind': 'send'}, {'tool': 'x'}):
        assert not cardrules.header_problem(failedwrite.header(call))
    assert 'Build proof' not in proof.RULE.split('never one')[0]
