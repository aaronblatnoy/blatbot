"""Work he started finishes, or he is told why in plain words. The incident (2026-12-24): an agent approved to correct a
list was started without either of the files it had to open, ended in ten seconds, and he read an exception's text.
Every name here is made up."""
import ast
import asyncio
import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import chatfiles, filestore
from inkbox_claude.console import api
from inkbox_claude.gate import (askcard, callclass, devwork, goalwork, hosttools, permhook, readycard, settings, tgread,
                                toolclass, workactions, workers, workfail, workfiles)
from test_prepare import manager, make_request, park  # noqa: F401 - the shared manager

OUTLINE = ['Open the member list', 'Remove the closed accounts', 'Save a corrected copy']
CLOSE = 'mcp__playwright__browser_close'


@pytest.fixture(autouse=True)
def work_home(tmp_path, monkeypatch):
    monkeypatch.setenv('GATE_DEV_DIR', str(tmp_path / 'devwork'))
    home = tmp_path / 'home'
    (home / '.claude' / 'skills').mkdir(parents=True)
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setattr(workers, 'available', lambda: True)
    return tmp_path


def fake_runs(monkeypatch, *endings):
    """Each run of the worker in turn: its last words, and the file it saves (or None)."""
    prompts, left = [], list(endings)

    async def run(command, *, cwd, timeout):
        prompts.append(command[command.index('-p') + 1])
        said, name = left.pop(0)
        if name:
            (Path(cwd) / 'out' / name).write_text('made')
        return 0, json.dumps({'result': said}), ''
    monkeypatch.setattr(devwork, '_run', run)
    return prompts


# -- a clean end with no file ------------------------------------------------------------------------------------

def test_a_clean_end_with_no_file_is_tried_once_more_told_what_was_missing(monkeypatch):
    prompts = fake_runs(monkeypatch, ('I stopped early.', None), ('Saved the list.', 'list.csv'))
    result = asyncio.run(workers.start('Correct the member list'))
    assert result.ok and result.files[0].endswith('/out/list.csv')
    assert len(prompts) == 2
    assert 'SECOND AND LAST TRY' not in prompts[0]
    assert 'without saving any file' in prompts[1] and 'I stopped early.' in prompts[1] and 'in/ are: none' in prompts[1]


def test_the_second_clean_end_with_no_file_is_a_failure_in_plain_words(monkeypatch):
    prompts = fake_runs(monkeypatch, ('Nothing.', None), ('Still nothing.', None), ('never', 'late.csv'))
    result = asyncio.run(workers.start('Correct the member list'))
    assert len(prompts) == 2 and result.state == 'failed' and result.reason == 'no_files'
    said = workfail.line(SimpleNamespace(status={}, summary='Correct the member list'), result)
    assert said == ('Could not finish "Correct the member list": it ended twice without making anything. '
                    'Say "try again" and I will start it over.')
    # What it ended with is kept on the work's own record.
    assert workers._read(result.id)['said'] == 'Still nothing.'


# -- no text of the machinery reaches him ------------------------------------------------------------------------

def raises():
    tree = ast.parse(Path(workers.__file__).read_text())
    return [n for n in ast.walk(tree) if isinstance(n, ast.Raise)]


def test_every_raise_in_the_worker_carries_a_code_and_none_of_its_text_is_said():
    found = 0
    for node in raises():
        if node.exc is None:
            continue        # a bare re-raise (a cancellation)
        assert isinstance(node.exc, ast.Call) and node.exc.func.id == 'WorkerFailed', ast.unparse(node)
        reason, text = node.exc.args[:2]
        codes = [n.value for n in ast.walk(reason) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        assert codes and set(codes) <= set(workfail.REASONS), ast.unparse(node)
        parts = [n.value.strip(' :()') for n in ast.walk(text) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        parts = [p for p in parts if len(p) > 3 and ' ' in p]
        for code in codes:
            failure = workers.WorkerFailed(code, ' '.join(parts) or 'File workers need bwrap', 'Worker failed (exit 1): X')
            for said in (workfail.line(SimpleNamespace(status={}, summary='Fix the list'), failure),
                         workfail.card_line(failure)):
                assert not workfail._INTERNAL.search(said), said
                assert not any(p.lower() in said.lower() for p in parts), said
        found += 1
    assert found >= 20


@pytest.mark.parametrize('raw', [
    'Worker produced no finished files', 'Worker failed (exit 1): boom', 'Agent failed (TypeError).',
    'File workers need the document Python environment at /srv/x', ''])
@pytest.mark.parametrize('repo', [False, True])
def test_a_failure_with_no_code_gets_the_plainest_line(raw, repo):
    status = workfail.told(SimpleNamespace(status={}, summary='Fix the list'), {'ok': False, 'error': raw}, repo=repo)
    assert status['detail'] == raw
    assert status['error'] == 'Could not finish "Fix the list": it stopped partway. Say "try again" and I will start it over.'


def held_agent(m, args):
    req, _ = make_request(m, kind='agent')
    asyncio.run(park(m, req, workactions.START_AGENT, {'outline': OUTLINE, **args}))
    return m.store.get_request(req.id)


def approve(m, rid):
    async def run():
        assert (await m.decide_request(rid, 'yes'))['ok']
        while m.store.get_request(rid).state in ('approved', 'running'):
            await asyncio.sleep(0.01)
    asyncio.run(run())


def test_a_failed_agent_reaches_him_as_one_plain_line_and_its_card_says_the_same(manager, monkeypatch):
    req = held_agent(manager, {'brief': 'Correct the member list.'})
    fake_runs(monkeypatch, ('Nothing.', None), ('Nothing.', None))
    card = AsyncMock(return_value=True)
    monkeypatch.setattr(askcard, 'settle', card)
    before = manager.send_to_approver.await_count
    approve(manager, req.id)
    assert manager.send_to_approver.await_count == before + 1
    said = manager.send_to_approver.call_args.args[0]
    assert re.fullmatch(r'Could not finish "[^"]+": it ended twice without making anything\. '
                        r'Say "try again" and I will start it over\.', said)
    assert card.await_args.args[2] == 'Not finished: it ended twice without making anything.'
    fresh = manager.store.get_request(req.id)
    assert fresh.state == 'failed' and fresh.status['detail'] == 'Worker produced no finished files'


def test_a_worker_question_is_asked_and_his_answer_starts_the_work_again(manager, monkeypatch):
    req = held_agent(manager, {'brief': 'Correct the member list.'})
    prompts = fake_runs(monkeypatch, ('QUESTION: Should lapsed members stay on the list?', None),
                        ('Saved the list.', 'list.csv'))

    async def run():
        await manager.decide_request(req.id, 'yes')
        while not manager.store.get_request(req.id).status.get(workactions.WORK_ASK):
            await asyncio.sleep(0.01)
        waiting = manager.store.get_request(req.id)
        assert waiting.state == 'pending' and askcard.waits_on_answer(waiting)
        assert 'Should lapsed members stay on the list?' in manager.send_to_approver.call_args.args[0]
        assert (await manager.decide_request(req.id, 'answer', note='Yes, keep them.'))['ok']
        while manager.store.get_request(req.id).state in ('approved', 'running'):
            await asyncio.sleep(0.01)
    asyncio.run(run())
    assert manager.store.get_request(req.id).state == 'done'
    assert 'The owner answered: Yes, keep them.' in prompts[1]


# -- its files are handed over before it starts --------------------------------------------------------------------

@pytest.fixture
def telegram_files(monkeypatch, tmp_path):
    """The owner's Telegram account: message id -> (file name, bytes); a message without one holds no file."""
    monkeypatch.setenv('BLATBOT_FILES_DIR', str(tmp_path / 'files'))
    kept, files, fetched = {}, {}, []
    monkeypatch.setattr(chatfiles, '_kept_files', lambda chat: {
        mid: (name, {'path': path}) for (c, mid), (name, path) in kept.items() if c == chat})
    monkeypatch.setattr(chatfiles, '_remember_seen', lambda *a: None)
    monkeypatch.setattr(filestore, 'load_index', lambda: {name: {'path': path} for name, path in kept.values()})
    monkeypatch.setattr(filestore, 'file_path', lambda stored, ent=None: (ent or {}).get('path') or '')

    def keep(data, *, original_name, channel, chat_id, message_id):
        path = tmp_path / f'kept-{message_id}-{original_name}'
        path.write_bytes(data)
        kept[(chat_id.removeprefix('tg:'), message_id)] = (path.name, str(path))
        return path.name
    monkeypatch.setattr(filestore, 'keep_bytes', keep)

    async def account(script, args, timeout, wait):
        out = []
        for mid in args['ids']:
            fetched.append((args['chat'], mid))
            row = {'id': mid}
            hit = files.get((args['chat'], mid))
            if isinstance(hit, tuple):
                target = Path(args['dir']) / hit[0]
                target.write_bytes(hit[1])
                row['path'] = str(target)
            elif hit:
                row['download_error'] = hit
            out.append(row)
        return {'files': out}
    monkeypatch.setattr(chatfiles, '_run_account', account)
    files['fetched'] = fetched
    return files


def test_the_files_a_launch_names_are_in_the_workers_folder_when_it_starts(manager, monkeypatch, telegram_files):
    telegram_files[(-1001, 7)] = ('members.csv', b'a,b')
    req = held_agent(manager, {'brief': 'Correct members.csv.', 'inputs': ['telegram:-1001:7']})
    prompts = fake_runs(monkeypatch, ('Saved.', 'list.csv'))
    approve(manager, req.id)
    row = workers._read(manager.store.get_request(req.id).status['agent_work']['id'])
    assert len(row['inputs']) == 1 and Path(row['inputs'][0]).read_bytes() == b'a,b'
    assert row['inputs'][0] in prompts[0]
    # Kept once: the next use of the same file fetches nothing.
    asyncio.run(workfiles.gather({'inputs': ['telegram:-1001:7']}, manager, req))
    assert telegram_files['fetched'] == [(-1001, 7)]


def test_work_whose_file_cannot_be_got_never_starts_and_says_which(manager, monkeypatch, telegram_files):
    telegram_files[(-1001, 7)] = 'ChannelPrivateError'
    req = held_agent(manager, {'brief': 'Correct members.csv.', 'inputs': ['telegram:-1001:7']})
    prompts = fake_runs(monkeypatch)
    approve(manager, req.id)
    assert not prompts
    said = manager.send_to_approver.call_args.args[0]
    assert 'I could not open the file sent on Telegram. Send me the file here and I will do it.' in said


def test_the_file_on_the_message_the_work_rests_on_goes_along(manager, monkeypatch, telegram_files):
    telegram_files[(5550001, 12)] = ('accounts.xlsx', b'x')
    req = SimpleNamespace(id=1, status={'feed_source': 'telegram', 'prepare': {'item': {'key': '5550001:12'}}})
    paths, missing = asyncio.run(workfiles.gather({}, manager, req))
    assert [Path(p).name for p in paths] == ['kept-12-accounts.xlsx'] and not missing
    req.status['prepare']['item']['key'] = '5550001:13'         # a message with no file: nothing is missing
    assert asyncio.run(workfiles.gather({}, manager, req)) == ([], [])
    telegram_files[(5550001, 13)] = 'TimeoutError'                # it holds one that did not come: that is said
    assert asyncio.run(workfiles.gather({}, manager, req)) == ([], ['telegram:5550001:13'])
    monkeypatch.setattr(chatfiles, '_run_account', AsyncMock(side_effect=RuntimeError('down')))
    assert asyncio.run(workfiles.gather({}, manager, req)) == ([], [])
    assert asyncio.run(workfiles.gather({'inputs': ['telegram:5550001:13']}, manager, req))[1] == ['telegram:5550001:13']


def test_a_launch_about_files_is_sent_back_until_it_hands_them_over(manager, telegram_files):
    telegram_files[(-1001, 7)] = ('members.csv', b'a')
    telegram_files[(-1001, 8)] = 'TimeoutError'
    req, _ = make_request(manager, kind='agent')
    allowed = {workactions.START_AGENT, workfiles.TELEGRAM_TOOL}

    def check(allowed=allowed, **args):
        return asyncio.run(workfiles.check(manager, manager.store.get_request(req.id), args, allowed))
    brief = 'Open members.csv and take out the closed accounts.'
    assert 'hands none over' in check(brief=brief)
    assert 'hands none over' in check(brief=brief)                          # said with no list at all: never let through
    assert check(brief=brief, inputs=[]) == ''                               # it says it opens none, after being asked
    assert check(brief=brief, inputs=['telegram:-1001:7']) == ''
    assert 'could not be opened' in check(brief=brief, inputs=['telegram:-1001:8'])
    assert 'may not read' in check(allowed={workactions.START_AGENT}, brief=brief, inputs=['telegram:-1001:7'])
    assert 'could not be opened' in check(brief=brief, inputs=['/etc/hosts'])
    assert check(brief='Write a one-page plan for the spring fair.') == ''
    assert check(brief='Fix the export in app.csv', repo='made-up/site') == ''


def test_a_read_chat_names_each_file_so_a_run_can_hand_it_over(monkeypatch):
    class Fake(tgread.Transport):
        async def read(self, chat, since, until, limit):
            return {'chat': {'id': -1001, 'title': 'Garden club', 'kind': 'group'}, 'messages': [
                {'at': 100.0, 'sender_name': 'Rowan', 'text': 'the list', 'has_media': True, 'id': 7,
                 'file_name': 'members.csv'}]}
    monkeypatch.setattr(tgread, '_transport', Fake())
    said = asyncio.run(hosttools.telegram_read_chat({'chat': 'Garden club'}))
    assert "[file: members.csv; as an agent's input: telegram:-1001:7]" in said


# -- a card that offers Start --------------------------------------------------------------------------------------

def test_a_card_that_still_offers_its_work_never_says_it_ended(manager, monkeypatch):
    req = held_agent(manager, {'brief': 'Write a plan for the spring fair.'})
    settle = AsyncMock(return_value=True)
    monkeypatch.setattr(askcard, 'settle', settle)
    for line in ('Could not finish.', 'Not finished: it stopped partway.'):
        assert asyncio.run(manager.card_outcome(req.id, line, text_if_no_card=line)) is False
    settle.assert_not_awaited()
    for call in manager.send_to_approver.await_args_list:
        assert not any(e in str(call.args[0]) for e in workfail.ENDINGS)
    manager.store.set_state(req.id, 'failed')
    assert asyncio.run(manager.card_outcome(req.id, 'Not finished: it stopped partway.')) is True


# -- one layout a change -------------------------------------------------------------------------------------------

def test_a_waiting_card_is_laid_out_once_a_change_however_often_the_console_reads(manager, monkeypatch):
    req = held_agent(manager, {'brief': 'Write a plan for the spring fair.'})
    laid = AsyncMock(return_value={'id': req.id})
    monkeypatch.setattr(askcard, 'card_view', laid)
    for _ in range(5):
        assert asyncio.run(api.requests_view(manager, 'pending'))[0]['card'] == {'id': req.id}
    assert laid.await_count == 1
    manager.store.put_status(req.id, 'follow_ups', [{'words': 'and a budget'}])
    for _ in range(3):
        asyncio.run(api.requests_view(manager, 'pending'))
    assert laid.await_count == 2


def test_a_dropped_option_is_noted_once_a_card(caplog):
    readycard._dropped_said.clear()
    req = SimpleNamespace(id=41, status={'prepare': {}, 'confirm': {
        'tool': workactions.START_AGENT, 'args': {'brief': 'x'}, 'ready': {'options': ['create']}}})
    with caplog.at_level(logging.INFO, logger=readycard.logger.name):
        for _ in range(4):
            readycard.options_for(req)
    assert sum('were dropped' in r.getMessage() for r in caplog.records) == 1


# -- the assistant's own browser -----------------------------------------------------------------------------------

HOUSEKEEPING = [CLOSE, 'mcp__playwright__browser_resize', 'mcp__playwright__browser_tabs',
                'mcp__playwright__browser_navigate_back', 'mcp__playwright__browser_wait_for',
                'mcp__playwright__browser_take_screenshot', 'mcp__playwright__browser_emulate_media',
                'mcp__brightspace__bs_browser_tabs', 'mcp__brightspace__bs_browser_back',
                'mcp__quickbooks__qb_browser_back']


@pytest.mark.parametrize('tool', HOUSEKEEPING)
def test_looking_after_its_own_browser_is_never_held_in_a_goals_step(manager, tool):
    req = SimpleNamespace(id=3, status={'goal_event': {'goal': 1}}, scopes=[], sender='', schedule_id=None)
    got = goalwork.decide(req, tool, {}, lambda: ('allow', '', ''), manager=manager, owner_handle=lambda *a: False,
                          protected=[])
    assert got[0] == 'allow'


@pytest.mark.parametrize('tool', HOUSEKEEPING)
def test_nor_outside_one_even_when_every_write_asks(manager, tool):
    manager.store.set_setting(toolclass.PERMISSION_SETTING[toolclass.WRITE], toolclass.ASK)
    settings.invalidate()
    req, _ = make_request(manager)
    manager.store.put_status(req.id, 'refused_tools', [tool])
    got = permhook.decide_step(manager.store.get_request(req.id), tool, {}, from_owner=False, protected=[], manager=manager,
                               confirm_sends=True, owner_handle=lambda *a: False)
    assert got[0] == 'allow'


def test_a_step_on_a_page_is_still_a_change():
    for tool in ('mcp__playwright__browser_click', 'mcp__playwright__browser_type', 'mcp__playwright__browser_evaluate',
                 'mcp__playwright__browser_run_code_unsafe', 'mcp__other__browser_close', 'mcp__playwright__close_account'):
        assert not toolclass.own_browser_housekeeping(tool)
        assert not callclass.classify(tool, {}).read


def test_prepared_file_work_asks_and_goes_on_the_same_way(manager, monkeypatch):
    req, _ = make_request(manager)
    fake_runs(monkeypatch, ('QUESTION: Which year is the report for?', None), ('Saved.', 'report.txt'))
    done = []

    async def execute(fresh, **kwargs):
        done.append(kwargs['continuation'])
    manager.execute = execute

    async def run():
        from inkbox_claude.gate import prepare
        manager.store.set_state(req.id, 'running')
        await workactions.start_work({'brief': 'Make the report.'}, manager, req)
        await prepare.finish(manager, req, {'ok': True})
        await manager._work_tasks[req.id]
        assert askcard.waits_on_answer(manager.store.get_request(req.id))
        assert (await manager.decide_request(req.id, 'answer', note='2025'))['ok']
        await manager._work_tasks[req.id]
    asyncio.run(run())
    assert len(done) == 1 and 'report.txt' in done[0]
