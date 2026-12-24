"""The model an agent runs on, and what is said when the account hit that model's usage limit.

Invented people, repos and chats only. The rule (the owner, 2026-12-14): an agent he asks for runs on the
model he names (Fable, Opus, Sonnet, Haiku or a full id), on the bot's main model when he names none; the
model is decided by code from his words and the launch call; it is on the agent card; and a usage limit is
told plainly with its reset time, with one button to run the work on the main model, never silently.
"""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import agents, telegram
from inkbox_claude.gate import (agentmodel, agentmux, askcard, cardtemplates, codework, devwork, followbuttons,
                                reporesolve, workactions, workers)
from test_codework import (GROUP, OWNER, OWNER_TG, _Telegram, _change_request, _delivered, _tap,  # noqa: F401
                           fake_github, owner_is)
from test_prepare import manager, make_request  # noqa: F401

_REAL_LISTING = reporesolve._listing
LIMIT_TEXT = "You've hit your Fable limit · resets Dec 18, 1pm"

OUTLINE = ['Fix the cart total', 'Add a test for the total', 'Open a pull request']


@pytest.fixture(autouse=True)
def main_model(monkeypatch, tmp_path):
    monkeypatch.delenv('CLAUDE_MODEL', raising=False)
    monkeypatch.delenv('GATE_DEV_MODEL', raising=False)
    monkeypatch.setenv('GATE_DEV_DIR', str(tmp_path / 'devwork'))
    monkeypatch.setattr(workers, 'available', lambda: True)
    monkeypatch.setattr(workactions, 'dev_available', lambda: True)

    async def listing(allowed):
        return {'fictional-owner': ['project', 'dugout-demo']}
    monkeypatch.setattr(reporesolve, '_listing', listing)


# ---- his words ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('words,model', [
    ('launch an agent on fable to fix the cart', 'fable'),
    ('start an agent with Opus to fix the cart', 'opus'),
    ('use sonnet for this agent', 'sonnet'),
    ('launch a Haiku agent for the cleanup', 'haiku'),
    ('run an agent using claude-fable-5-2 on the repo', 'claude-fable-5-2'),
    ('launch an agent, model: fable', 'fable'),
    ('have fable build the export page', 'fable'),
    ('launch an agent on Claude Opus 5.5', 'claude-opus-5-5'),
    ('Make a deck for the harbour project. Use opus 5.6 xhigh', 'claude-opus-5-6'),
    ('compare opus 5.6 and sonnet 5.1 in a report', ''),
    ('use opus 5 times on this', 'opus'),
    ('launch an agent to fix the cart', ''),
    ('fix the fable pricing page', ''),
    ('compare opus and sonnet in a report', ''),
    ('launch an agent on fable, not opus, to fix it', 'fable'),
    ('launch an agent on fable, or with opus', ''),     # two models asked for: never a guess
])
def test_his_words_name_the_model_or_none(words, model):
    assert agentmodel.from_words(words) == model


@pytest.mark.parametrize('words,effort', [
    ('Make a deck for the harbour project. Use opus 5.6 xhigh', 'xhigh'),
    ('launch an agent on opus, high effort', 'high'),
    ('launch an agent with sonnet at max', 'max'),
    ('run it at extra high effort', 'xhigh'),
    ('effort: low please', 'low'),
    ('fix the high priority bug', ''),
    ('use opus for the high-res export', ''),
    ('use opus, the low prices page is broken', ''),
    ('low effort for the first, max effort for the second', ''),
])
def test_his_words_name_the_effort_or_none(words, effort):
    assert agentmodel.effort_from_words(words) == effort


HIS = 'Make a deck for the harbour project. Use opus 5.6 xhigh'


def test_his_model_and_effort_reach_a_file_agent_as_settings(manager, monkeypatch):
    owner_is(manager, OWNER)
    req = _owner_request(manager, HIS)
    prepared = []
    monkeypatch.setattr(workers, 'start', AsyncMock(return_value=workers.WorkResult('job', 'done', ['deck.pptx'])))
    real = workers.prepare
    monkeypatch.setattr(workers, 'prepare', lambda *a, **k: prepared.append(real(*a, **k)) or prepared[-1])
    # The run passes neither, or something he did not say: his words decide.
    workactions.hold_agent(manager, req, {'brief': 'Make the deck.', 'model': 'haiku', 'effort': 'low',
                                          'outline': OUTLINE})
    args = manager.store.get_request(req.id).status['confirm']['args']
    assert args == {'brief': 'Make the deck.', 'model': 'claude-opus-5-6', 'effort': 'xhigh', 'outline': OUTLINE}
    asyncio.run(workactions.perform_agent(manager, req, args))
    row = workers._read(prepared[0].id)
    monkeypatch.setattr(workers, '_docpython', lambda: workers.Path('/usr/bin/python3'))
    argv = workers._command(row)
    assert argv[argv.index('--model') + 1] == 'claude-opus-5-6' and argv[argv.index('--effort') + 1] == 'xhigh'
    assert 'xhigh' not in row['brief']


def test_his_model_and_effort_reach_a_code_agent_as_settings(manager, tmp_path):
    folder = tmp_path / 'session'
    meta = {'name': 'example', 'dir': str(folder), 'cwd': str(tmp_path), 'session_id': 'x', 'effort': 'xhigh'}
    assert '--model claude-opus-5-6 --effort xhigh ' in agentmux._script(meta, {}, 'claude-opus-5-6')
    assert '--effort' not in agentmux._script({**meta, 'effort': ''}, {}, 'opus')


def test_a_call_stored_with_only_the_family_still_runs_as_he_asked(manager, monkeypatch):
    owner_is(manager, OWNER)
    seen = []
    monkeypatch.setattr(workers, 'start', AsyncMock(return_value=workers.WorkResult('job', 'done', ['deck.pptx'])))
    monkeypatch.setattr(workers, 'prepare', lambda brief, **k: seen.append(k) or workers.WorkResult('job'))
    stored = {'brief': 'Make the deck.', 'model': 'opus'}
    asyncio.run(workactions.perform_agent(manager, _owner_request(manager, HIS), stored))
    asyncio.run(workactions.perform_agent(manager, _owner_request(manager, 'launch an agent to make it'), stored))
    fable = {**stored, 'model': 'fable'}        # another family (his tap on "Run on Fable"): never changed back
    asyncio.run(workactions.perform_agent(manager, _owner_request(manager, HIS), fable))
    assert seen == [{'model': 'claude-opus-5-6', 'effort': 'xhigh'}, {'model': 'opus'},
                    {'model': 'fable', 'effort': 'xhigh'}]


def test_an_effort_he_did_not_name_is_not_set(manager):
    owner_is(manager, OWNER)
    plain = _owner_request(manager, 'launch an agent to fix the cart')
    assert agentmodel.effort_for(manager, plain, 'max') == ''
    theirs = _owner_request(manager, HIS)
    manager._asked_by_owner = lambda r: False
    assert agentmodel.effort_for(manager, theirs, 'xhigh') == '' and agentmodel.decide(manager, theirs) == 'opus'


def test_a_full_id_is_kept_whole_and_labelled_as_it_is():
    assert agentmodel.normalize('claude-fable-5-2') == 'claude-fable-5-2'
    assert agentmodel.label('claude-fable-5-2') == 'claude-fable-5-2'
    assert agentmodel.label('fable') == 'Fable'
    assert agentmodel.normalize('gpt-9') == '' and agentmodel.normalize('sonnet 4') == ''


def test_the_run_cannot_pick_a_model_he_did_not_name():
    assert agentmodel.named('launch an agent on fable', 'sonnet') == 'fable'          # his words win
    assert agentmodel.named('launch an agent', 'haiku') == ''                         # not his: ignored
    assert agentmodel.named('Fable please, for the agent', 'fable') == 'fable'        # his words mention it
    assert agentmodel.named('launch an agent', 'not-a-model') == ''


def test_the_main_model_is_opus_unless_the_instance_says_otherwise(monkeypatch):
    assert agentmodel.default_model() == 'opus'
    monkeypatch.setenv('CLAUDE_MODEL', 'sonnet')
    assert agentmodel.default_model() == 'sonnet'
    monkeypatch.setenv('CLAUDE_MODEL', 'deepseek-chat')
    assert agentmodel.default_model() == 'opus'


def test_the_mains_defaults_are_opus():
    assert agents.DRIVERS['claude_code']['default_model'] == 'opus'
    assert agents.env('claude_code')['CLAUDE_MODEL'] == 'opus'
    from inkbox_claude.gate.executor import Executor
    assert Executor(mcp_server=None, cwd='/nonexistent').model == 'opus'


# ---- deciding for a request ---------------------------------------------------------------------------

def _owner_request(m, text):
    tid = m.store.create_task('Agent', [])['id']
    return m.store.create_request(
        chat_id=GROUP, sender=OWNER, sender_name='', mode='whatsapp', subject='', original_message=text,
        summary='Fix the cart', scopes=[], prompt=text, state='running', task_id=tid)


def test_only_the_owners_words_count(manager):
    owner_is(manager, OWNER)
    mine = _owner_request(manager, 'launch an agent on fable to fix the cart')
    assert agentmodel.decide(manager, mine) == 'fable'
    assert agentmodel.decide(manager, mine, 'sonnet') == 'fable'
    plain = _owner_request(manager, 'launch an agent to fix the cart')
    assert agentmodel.decide(manager, plain) == 'opus'
    assert agentmodel.decide(manager, plain, 'haiku') == 'opus'
    tid = manager.store.create_task('x', [])['id']
    theirs = manager.store.create_request(
        chat_id=GROUP, sender='+15550009999', sender_name='', mode='whatsapp', subject='',
        original_message='launch an agent on fable', summary='x', scopes=[], prompt='x', state='running', task_id=tid)
    assert agentmodel.decide(manager, theirs) == 'opus'


def test_a_prepared_request_takes_only_his_edit_not_the_message_it_was_prepared_from(manager):
    from inkbox_claude.gate.store import EDIT_MARK
    owner_is(manager, OWNER)
    manager._asked_by_owner = lambda req: True
    req, _ = make_request(manager, kind='agent')
    manager.store.set_state(req.id, 'running', status=req.status)
    req = manager.store.get_request(req.id)
    assert agentmodel.decide(manager, req) == 'opus'
    req.prompt += f'\n{EDIT_MARK}\nrun it on fable'
    assert agentmodel.decide(manager, req) == 'fable'


def test_a_model_chosen_for_the_work_stays_chosen(manager):
    owner_is(manager, OWNER)
    req = _owner_request(manager, 'launch an agent on fable')
    manager.store.set_state(req.id, 'failed', status={agentmodel.STATUS_KEY: 'opus'})
    assert agentmodel.decide(manager, manager.store.get_request(req.id)) == 'opus'


# ---- the held call and its card ---------------------------------------------------------------------

def test_the_held_call_carries_the_model_and_the_card_shows_it_as_one_value(manager):
    owner_is(manager, OWNER)
    for text, shown in (('launch an agent on fable to fix the cart total', 'Fable'),
                        ('launch an agent to fix the cart total', 'Opus')):
        req = _owner_request(manager, text)
        said = workactions.hold_agent(manager, req, {'brief': 'Fix the cart total.', 'repo': 'project', 'outline': OUTLINE})
        assert 'Held' in said
        fresh = manager.store.get_request(req.id)
        args = fresh.status['confirm']['args']
        assert args['model'] == shown.lower() and args['repo'] == 'fictional-owner/project'
        card = asyncio.run(askcard.held_card(manager, fresh, fresh.status['confirm']))
        assert telegram.visible(card).startswith('Approval needed: Start a coding agent on fictional-owner/project\n')
        assert (f'I would start\nRepository: fictional-owner/project\nModel: {shown}\n\nWill do:\n• Fix the cart total\n• '
                in telegram.visible(card))


def test_the_run_naming_a_model_he_did_not_is_ignored_and_one_he_named_is_kept(manager):
    owner_is(manager, OWNER)
    req = _owner_request(manager, 'launch an agent to fix the cart total')
    workactions.hold_agent(manager, req, {'brief': 'Fix the cart total.', 'model': 'haiku', 'outline': OUTLINE})
    assert manager.store.get_request(req.id).status['confirm']['args']['model'] == 'opus'
    req = _owner_request(manager, 'launch an agent, haiku is fine, to fix the cart total')
    workactions.hold_agent(manager, req, {'brief': 'Fix the cart total.', 'model': 'haiku', 'outline': OUTLINE})
    assert manager.store.get_request(req.id).status['confirm']['args']['model'] == 'haiku'


def test_the_launch_tool_offers_a_model_and_describes_when_to_give_it():
    assert 'model' in workactions.START_AGENT_SCHEMA['properties']
    assert 'only when the owner named one' in workactions.START_AGENT_DESCRIPTION
    assert workactions.START_AGENT_SCHEMA['additionalProperties'] is False


def test_the_agent_template_has_a_model_slot_that_may_be_empty():
    assert 'model' in cardtemplates.TEMPLATES['agent'].slots
    assert cardtemplates.fill('agent', {'target': 'a/b', 'work': 'Fix it.', 'model': ' · Fable', 'edited': ''}) \
        == 'Build a/b · Fable — Fix it.'
    assert cardtemplates.fill('agent', {'target': 'a/b', 'work': 'Fix it.', 'model': '', 'edited': ''}) \
        == 'Build a/b — Fix it.'
    assert cardtemplates.fill('agent', {'work': 'Fix it.', 'model': ' · Opus', 'edited': ' ✏️'}) \
        == 'Build Fix it. · Opus ✏️'


# ---- the model each launch passes to the agent CLI ----------------------------------------------------

def _script(model):
    meta = {'dir': '/tmp/x', 'session_id': 's', 'name': 'n', 'cwd': '/tmp'}
    return agentmux._script(meta, {}, model)


def test_the_agent_session_starts_on_exactly_the_model():
    assert '--model fable' in _script('fable')
    assert '--model claude-fable-5-2' in _script('claude-fable-5-2')
    assert '--model' not in _script('')


def _ask(**kw):
    return devwork.DevAsk(owner='fictional-owner', name='project', task='Fix the cart.', text='', **kw)


def _fake_run_environment(monkeypatch, tmp_path, started):
    async def prepare_(ask, run_id, existing=''):
        return tmp_path, tmp_path / 'wt', 'branch', 'main'
    async def start(**kw):
        started.append(kw)
        return {'name': kw['name'], 'dir': str(tmp_path), 'cwd': str(tmp_path), 'state': 'running',
                'started_at': 0, 'model': kw['model']}
    monkeypatch.setattr(devwork, '_prepare', prepare_)
    monkeypatch.setattr(devwork, '_cleanup', AsyncMock())
    monkeypatch.setattr(devwork, 'base_dir', lambda: tmp_path)
    monkeypatch.setattr(agentmux, 'start', start)
    monkeypatch.setattr(agentmux, 'reserve', lambda kind, key: 'blatbot-dev-1')
    monkeypatch.setattr(agentmux, 'finish', AsyncMock())
    monkeypatch.setattr(agentmux, 'capture', lambda *a, **k: '')
    monkeypatch.setattr(agentmux, 'load', lambda name: None)


def _wait_gives(monkeypatch, outcome):
    monkeypatch.setattr(agentmux, 'wait', AsyncMock(return_value=outcome))


def test_an_agent_runs_on_the_named_model_else_the_main_model(monkeypatch, tmp_path):
    started = []
    _fake_run_environment(monkeypatch, tmp_path, started)
    _wait_gives(monkeypatch, {'final': 'RESULT: made it', 'how': 'answered', 'timed_out': False, 'limit': None})
    monkeypatch.setattr(devwork, '_pr_state', AsyncMock(return_value={}))
    for ask, model in ((_ask(model='fable'), 'fable'), (_ask(), 'opus'), (_ask(model='claude-fable-5-2'), 'claude-fable-5-2')):
        asyncio.run(devwork.run(ask))
        assert started[-1]['model'] == model
    monkeypatch.setenv('CLAUDE_MODEL', 'sonnet')
    asyncio.run(devwork.run(_ask()))
    assert started[-1]['model'] == 'sonnet'
    monkeypatch.setenv('GATE_DEV_MODEL', 'haiku')
    asyncio.run(devwork.run(_ask()))
    assert started[-1]['model'] == 'haiku'
    asyncio.run(devwork.run(_ask(model='fable')))
    assert started[-1]['model'] == 'fable'


def test_the_dev_command_reads_a_model_from_his_own_words(monkeypatch, tmp_path):
    started = []
    _fake_run_environment(monkeypatch, tmp_path, started)
    _wait_gives(monkeypatch, {'final': 'RESULT: ok', 'how': 'answered', 'timed_out': False, 'limit': None})
    monkeypatch.setattr(devwork, '_pr_state', AsyncMock(return_value={}))
    ask = devwork.match('dev fictional-owner/project: fix the cart total on fable')
    asyncio.run(devwork.run(ask))
    assert started[-1]['model'] == 'fable'


def test_a_file_worker_runs_on_the_model_too(monkeypatch):
    work = workers.prepare('Make the report.', model='fable')
    assert workers._read(work.id)['model'] == 'fable'
    command = workers._command(workers._read(work.id))
    assert command[command.index('--model') + 1] == 'fable'
    other = workers.prepare('Make the other report.')
    assert workers._read(other.id)['model'] == 'opus'


# ---- the usage limit -----------------------------------------------------------------------------------

def test_the_limit_is_read_with_its_model_and_reset():
    one = agentmodel.limit_in(LIMIT_TEXT)
    assert one == {'model': 'fable', 'what': 'fable', 'reset': 'Dec 18, 1pm', 'raw': LIMIT_TEXT}
    assert agentmodel.limit_in('\x1b[1mYou’ve hit your Opus limit • resets 3:10pm (America/New_York)\x1b[0m')[
        'reset'] == '3:10pm (America/New_York)'
    # The account's own limit names no model: it is every model's.
    assert agentmodel.limit_in("You've hit your usage limit · resets Dec 18, 1pm", ran_on='fable')['model'] == ''
    real = "You've hit your weekly limit · resets Dec 18, 3am (America/New_York)"
    assert agentmodel.limit_in(real) == {'model': '', 'what': 'weekly', 'reset': 'Dec 18, 3am (America/New_York)',
                                         'raw': real}
    assert agentmodel.limit_line('', 'Dec 18, 3am (America/New_York)', 'weekly') == (
        'Weekly limit reached, resets Dec 18, 3am (America/New_York)')
    assert agentmodel.limit_in('All done. Tests pass.') is None
    assert agentmodel.limit_in("the user said they've hit a limit") is None


def test_the_limit_in_one_plain_line():
    assert agentmodel.limit_line('fable', 'Dec 18, 1pm') == 'Fable limit reached, resets Dec 18, 1pm'
    assert agentmodel.limit_line('fable', '') == 'Fable limit reached'


def test_the_accounts_own_weekly_limit_says_so_and_offers_no_other_model():
    assert agentmodel.buttons(7, {'model': '', 'what': 'weekly', 'reset': 'Dec 18, 3am'}) == []


def test_a_limit_on_the_main_model_has_nothing_to_switch_to(monkeypatch):
    assert agentmodel.buttons(7, {'model': 'fable'}) == [[{'text': 'Run on Opus', 'callback_data': 'code:7:model'}]]
    assert agentmodel.buttons(7, {'model': 'opus'}) == []
    monkeypatch.setenv('CLAUDE_MODEL', 'sonnet')
    assert agentmodel.buttons(7, {'model': 'fable'})[0][0]['text'] == 'Run on Sonnet'


def test_the_screen_that_shows_the_limit_ends_the_wait_once_it_is_quiet(monkeypatch):
    meta = {'name': 'blatbot-dev-1', 'started_at': 0, 'model': 'fable'}
    monkeypatch.setattr(agentmux, 'state_of', lambda m: {'quiet': 30.0})
    monkeypatch.setattr(agentmux, 'capture', lambda *a, **k: 'something\n' + LIMIT_TEXT + '\n')
    assert agentmux._limit_stop(meta)['model'] == 'fable'
    monkeypatch.setattr(agentmux, 'state_of', lambda m: {'quiet': 2.0})
    assert agentmux._limit_stop(meta) is None          # still moving: output an agent printed along its work


def test_the_wait_returns_the_limit_from_the_clis_own_last_words(monkeypatch):
    meta = {'name': 'blatbot-dev-1', 'started_at': 0, 'model': 'fable'}
    monkeypatch.setattr(agentmux, 'done', lambda m, now=None: 'answered')
    monkeypatch.setattr(agentmux, 'final_words', lambda m: LIMIT_TEXT)
    out = asyncio.run(agentmux.wait(meta, timeout=60))
    assert out['limit']['reset'] == 'Dec 18, 1pm'
    # A long report that quotes the words is not the CLI's answer.
    monkeypatch.setattr(agentmux, 'final_words', lambda m: ('RESULT: fixed. ' * 40) + LIMIT_TEXT)
    assert asyncio.run(agentmux.wait(meta, timeout=60))['limit'] is None


def test_a_limit_at_start_stops_the_session_and_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(agentmux, 'tmux_bin', lambda: '/usr/bin/tmux')
    monkeypatch.setattr(agentmux, 'sweep', lambda: [])
    monkeypatch.setattr(agentmux, 'live_sessions', lambda: {})
    monkeypatch.setattr(agentmux, 'root', lambda: tmp_path)
    monkeypatch.setattr(agentmux, '_start_sync', lambda *a: None)
    monkeypatch.setattr(agentmux, '_pane', lambda name: {'dead': '0', 'pid': '1'})
    monkeypatch.setattr(agentmux, 'capture', lambda *a, **k: LIMIT_TEXT)
    monkeypatch.setattr(agentmux, 'kill', lambda name: None)
    monkeypatch.setattr(agentmux, '_save', lambda meta: None)
    with pytest.raises(agentmux.UsageLimit) as raised:
        asyncio.run(agentmux.start(name='blatbot-dev-1', cwd=str(tmp_path), prompt='x', env={}, model='fable',
                                   connections={}))
    assert raised.value.limit['model'] == 'fable' and raised.value.limit['reset'] == 'Dec 18, 1pm'


def test_an_agent_that_hit_the_limit_comes_back_as_a_limit_not_a_failure_to_retry(monkeypatch, tmp_path):
    started = []
    _fake_run_environment(monkeypatch, tmp_path, started)
    limit = {'model': 'fable', 'reset': 'Dec 18, 1pm', 'raw': LIMIT_TEXT}
    _wait_gives(monkeypatch, {'final': LIMIT_TEXT, 'how': 'answered', 'timed_out': False, 'limit': limit})
    result = asyncio.run(devwork.run(_ask(model='fable')))
    assert not result.ok and result.limit['reset'] == 'Dec 18, 1pm' and result.model == 'fable'
    assert result.error == 'Fable limit reached, resets Dec 18, 1pm'
    assert not result.pr_url and not result.timed_out


def _approved_agent(manager, text='launch an agent on fable to fix the cart'):
    req = _owner_request(manager, text)
    assert 'Held' in workactions.hold_agent(manager, req, {'brief': 'Fix the cart total.', 'repo': 'project',
                                                              'outline': OUTLINE})
    manager.store.set_state(req.id, 'pending', status=manager.store.get_request(req.id).status)
    return manager.store.get_request(req.id)


def test_an_approved_agent_runs_on_its_model_and_a_limit_is_told_with_one_button(manager, monkeypatch):
    owner_is(manager, OWNER)
    manager.approver_telegram_id = OWNER_TG
    req = _approved_agent(manager)
    seen = []

    async def run(ask, **kw):
        seen.append(ask.model)
        return devwork.DevResult(False, error='Fable limit reached, resets Dec 18, 1pm', model=ask.model,
                                 limit={'model': 'fable', 'reset': 'Dec 18, 1pm', 'raw': LIMIT_TEXT})
    monkeypatch.setattr(devwork, 'run', run)
    monkeypatch.setattr(devwork, 'busy', lambda: False)
    manager.card_outcome = AsyncMock()
    manager.send_to_approver.reset_mock()
    manager.store.claim_confirmation(req.id)
    asyncio.run(manager.perform_confirmed(manager.store.get_request(req.id)))
    assert seen == ['fable']
    said = manager.send_to_approver.call_args
    assert 'Fable limit reached, resets Dec 18, 1pm' in said.args[0]
    assert said.kwargs['buttons'] == [[{'text': 'Run on Opus', 'callback_data': f'code:{req.id}:model'}]]
    fresh = manager.store.get_request(req.id)
    assert fresh.state == 'failed' and fresh.status[agentmodel.LIMIT_KEY]['reset'] == 'Dec 18, 1pm'
    assert not fresh.status.get('files')


def test_the_button_runs_the_same_work_on_the_main_model_once(manager, monkeypatch):
    owner_is(manager, OWNER)
    manager.approver_telegram_id = OWNER_TG
    tg = _Telegram(monkeypatch)
    req = _approved_agent(manager)
    seen = []

    async def run(ask, **kw):
        seen.append(ask.model)
        if ask.model == 'fable':
            return devwork.DevResult(False, error='Fable limit reached, resets Dec 18, 1pm', model='fable',
                                     limit={'model': 'fable', 'reset': 'Dec 18, 1pm', 'raw': LIMIT_TEXT})
        return devwork.DevResult(True, pr_url='https://example.org/pr/1', summary='Fixed the cart.', model=ask.model)
    monkeypatch.setattr(devwork, 'run', run)
    monkeypatch.setattr(devwork, 'busy', lambda: False)
    monkeypatch.setattr('inkbox_claude.gate.proof.missing', lambda fresh: False)
    manager.card_outcome = AsyncMock(return_value=True)

    async def scenario():
        manager.store.claim_confirmation(req.id)
        await manager.perform_confirmed(manager.store.get_request(req.id))
        _delivered(manager, manager.send_to_approver.call_args, '31')
        data = f'code:{req.id}:model'
        assert (await followbuttons.tap(manager, _tap(data, '31')))['result'] == 'handled'
        for task in [t for t in asyncio.all_tasks() if t.get_name().startswith('agent-rerun')]:
            await task
        # Tapped again: nothing starts a second time.
        assert (await followbuttons.tap(manager, _tap(data, '31')))['result'] == 'already'
    asyncio.run(scenario())
    assert seen == ['fable', 'opus']
    fresh = manager.store.get_request(req.id)
    assert fresh.state == 'done' and fresh.status['confirm']['args']['model'] == 'opus'
    assert agentmodel.LIMIT_KEY not in fresh.status


def test_a_limit_on_the_main_model_says_so_and_offers_no_button(manager, monkeypatch):
    owner_is(manager, OWNER)
    req = _approved_agent(manager, 'launch an agent to fix the cart')
    limit = {'model': 'opus', 'reset': 'Dec 18, 1pm', 'raw': "You've hit your Opus limit · resets Dec 18, 1pm"}
    monkeypatch.setattr(devwork, 'run', AsyncMock(return_value=devwork.DevResult(
        False, error='Opus limit reached, resets Dec 18, 1pm', model='opus', limit=limit)))
    monkeypatch.setattr(devwork, 'busy', lambda: False)
    manager.card_outcome = AsyncMock()
    manager.send_to_approver.reset_mock()
    manager.store.claim_confirmation(req.id)
    asyncio.run(manager.perform_confirmed(manager.store.get_request(req.id)))
    said = manager.send_to_approver.call_args
    assert 'Opus limit reached, resets Dec 18, 1pm' in said.args[0] and not said.kwargs['buttons']


def test_a_worker_that_hit_the_limit_is_told_the_same_way(manager, monkeypatch):
    owner_is(manager, OWNER)
    manager.card_outcome = AsyncMock()
    req = _owner_request(manager, 'launch an agent on fable to make the report')
    assert 'Held' in workactions.hold_agent(manager, req, {'brief': 'Make the report.', 'outline': OUTLINE})
    manager.store.set_state(req.id, 'pending', status=manager.store.get_request(req.id).status)
    monkeypatch.setattr(workers, 'start', AsyncMock(return_value=workers.WorkResult(
        'w', 'failed', [], '', f'Worker failed: {LIMIT_TEXT}')))
    manager.send_to_approver.reset_mock()
    manager.store.claim_confirmation(req.id)
    asyncio.run(manager.perform_confirmed(manager.store.get_request(req.id)))
    said = manager.send_to_approver.call_args
    assert 'Fable limit reached, resets Dec 18, 1pm' in said.args[0]
    assert said.kwargs['buttons'][0][0]['text'] == 'Run on Opus'


def test_a_code_change_that_hit_the_limit_offers_the_button_and_reruns_on_the_main_model(manager, monkeypatch):
    owner_is(manager, OWNER)
    manager.approver_telegram_id = OWNER_TG
    tg = _Telegram(monkeypatch)
    monkeypatch.setattr(reporesolve, '_listing', _REAL_LISTING)     # this one looks repos up as codework's tests do
    req = _change_request(manager, 'launch an agent on fable to fix the members endpoint')
    models = []

    async def run(ask, **kw):
        models.append(ask.model)
        if ask.model == 'fable':
            return devwork.DevResult(False, error='Fable limit reached, resets Dec 18, 1pm', model='fable',
                                     limit={'model': 'fable', 'reset': 'Dec 18, 1pm', 'raw': LIMIT_TEXT})
        return devwork.DevResult(False, error='a working copy could not be made')
    monkeypatch.setattr(devwork, 'run', run)

    async def scenario():
        out = await codework.start({'repo': 'tail-api', 'change': 'Fix the members endpoint.'}, manager, req)
        assert out.startswith('Started'), out
        manager.store.set_state(req.id, 'done')
        await codework._tasks[req.id]
        said = manager.send_to_approver.call_args
        assert 'Fable limit reached, resets Dec 18, 1pm' in said.args[0]
        assert said.kwargs['buttons'] == [[{'text': 'Run on Opus', 'callback_data': f'code:{req.id}:model'}]]
        _delivered(manager, said, '41')
        assert (await followbuttons.tap(manager, _tap(f'code:{req.id}:model', '41')))['result'] == 'handled'
        await codework._tasks[req.id]
    asyncio.run(scenario())
    assert models == ['fable', 'opus']


def test_the_button_is_his_alone(manager, monkeypatch):
    owner_is(manager, OWNER)
    manager.approver_telegram_id = OWNER_TG
    _Telegram(monkeypatch)
    req = _approved_agent(manager)
    assert asyncio.run(followbuttons.tap(manager, {**_tap(f'code:{req.id}:model', '5'), 'from_id': '999'}))[
        'result'] == 'refused'


# ---- review fixes ----------------------------------------------------------------------------------------

def test_only_the_clis_own_line_counts_on_a_screen_never_the_same_words_in_an_agents_work():
    own = '  some output\n⎿  ' + LIMIT_TEXT + '\n> \n'
    assert agentmodel.limit_in(own, screen=True)['reset'] == 'Dec 18, 1pm'
    for quoted in (f'  assert limit_in("{LIMIT_TEXT}")\n> ',
                   f'tests/test_x.py:12: LIMIT_TEXT = "{LIMIT_TEXT}"\n> ',
                   f'Brief: when the CLI says {LIMIT_TEXT} tell him\n'):
        assert agentmodel.limit_in(quoted, screen=True) is None


def test_a_finished_run_that_quotes_the_words_is_not_a_limit(monkeypatch):
    meta = {'name': 'blatbot-dev-1', 'started_at': 0, 'model': 'fable'}
    monkeypatch.setattr(agentmux, 'done', lambda m, now=None: 'answered')
    monkeypatch.setattr(agentmux, 'final_words', lambda m: f'RESULT: wrote the parser for "{LIMIT_TEXT}"')
    assert asyncio.run(agentmux.wait(meta, timeout=60))['limit'] is None
    monkeypatch.setattr(agentmux, 'final_words', lambda m: f'RESULT: done\n{LIMIT_TEXT}')
    assert asyncio.run(agentmux.wait(meta, timeout=60))['limit'] is None


def test_two_models_in_his_words_are_no_choice_whatever_the_run_passes():
    assert agentmodel.named('sonnet or fable, whichever, for this agent', 'fable') == ''
    assert agentmodel.named('Fable, please, for the agent', 'claude-fable-9-9') == ''
    assert agentmodel.named('Fable, please, for the agent', 'fable') == 'fable'
    assert agentmodel.named('use claude-fable-5-2 for it', 'claude-fable-5-2') == 'claude-fable-5-2'
    assert agentmodel.normalize('sonnet[1m]') == 'sonnet'


def test_a_typed_dev_command_that_hit_the_limit_is_told_with_the_button(manager, monkeypatch):
    from inkbox_claude.gate import manager as manager_module
    owner_is(manager, OWNER)
    req = _change_request(manager, 'x')
    manager.store.set_state(req.id, 'failed', status={'code': {'repo': 'club-org/tail-api', 'change': 'Fix it.',
                                                               'state': 'failed', 'failed_at': 1.0}})
    # Even long after the failure the button works: running on the main model never depended on the reset.
    asyncio.run(agentmodel.tell_limit(manager, manager.store.get_request(req.id),
                                      {'model': 'fable', 'reset': 'Dec 18, 1pm', 'via': 'code'}))
    assert agentmodel.can_rerun(manager.store.get_request(req.id))
    assert not codework.can_retry(manager.store.get_request(req.id))
