"""The repo a dev ask means is one GitHub really returns.

The exchange this guards: Luke Ashworth reported three bugs on the outreach dashboard at
https://cobalt-crm.robinvale.workers.dev. cobalt-crm is only the name of the Cloudflare Worker in front of the
CRM; the code is in the Cobalt-HQ org. Blatbot took the worker's name as a repo name, put the default owner
in front of it, and tried to clone robinvale/cobalt-crm, which does not exist. Robin was sent git's raw
error and a tmux session name.
"""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import agentmux, codework, devwork, reporesolve, workactions
from test_prepare import manager, make_request  # noqa: F401

URL = 'https://cobalt-crm.robinvale.workers.dev'
BUGS = (f'Fix three UI/data bugs reported in the team chat on the outreach dashboard at {URL} '
        '(make it scroll down to company research).')
LISTING = {
    'robinvale': ['blatbot', 'mark-crm', 'notes'],
    'Cobalt-HQ': ['cobalt-hq-crm-frontend', 'cobalt-hq-crm-backend', 'cobalt-hq-crm-mcp', 'cobalt-ui'],
    'riverton-derm': ['portal'],
}


async def listing(allowed):
    return {o: n for o, n in LISTING.items() if allowed == ('*',) or o.lower() in allowed}


def resolve(hint, task='', **kw):
    kw.setdefault('lister', listing)
    return asyncio.run(reporesolve.resolve(hint, task, **kw))


def test_the_worker_address_lands_on_the_front_end_repo_never_on_a_made_up_one():
    for hint in ('cobalt-crm', URL, 'cobalt-crm.robinvale.workers.dev', 'robinvale/cobalt-crm'):
        res = resolve(hint, BUGS)
        assert res.slug == 'Cobalt-HQ/cobalt-hq-crm-frontend', hint
    assert 'robinvale/cobalt-crm' not in [res.slug]


def test_the_address_inside_the_ask_is_enough_when_the_run_names_no_repo():
    assert resolve('', BUGS).slug == 'Cobalt-HQ/cobalt-hq-crm-frontend'


def test_an_endpoint_ask_lands_on_the_back_end_and_the_pinned_table_is_only_a_hint():
    res = resolve('cobalt-crm', 'The /people endpoint returns wrong values from the database.')
    assert res.slug == 'Cobalt-HQ/cobalt-hq-crm-backend'
    # without the table the names alone still find the same repos
    assert resolve('cobalt-crm', BUGS, aliases=[]).slug == 'Cobalt-HQ/cobalt-hq-crm-frontend'


def test_several_real_repos_and_no_telling_them_apart_is_a_question_with_buttons():
    res = resolve('cobalt-crm', 'Update the CRM.')
    assert not res.ok
    assert set(res.choices) == {f'Cobalt-HQ/cobalt-hq-crm-{k}' for k in ('frontend', 'backend', 'mcp')}
    said = reporesolve.ask_text(res, 'cobalt-crm')
    assert 'ask_owner' in said and 'cobalt-hq-crm-mcp' in said and 'Nothing started' in said
    assert 'cannot' not in said.lower() and "can't" not in said.lower()


def test_nothing_matching_still_asks_and_offers_the_closest_real_names():
    res = resolve('cobalt-cmr', 'Fix it.')
    assert not res.ok and res.choices and all(c in sum([[f'{o}/{n}' for n in v] for o, v in LISTING.items()], [])
                                              for c in res.choices)
    none = resolve('zzz-unknown', 'Fix it.')
    assert not none.ok and not none.choices and 'ask_owner' in reporesolve.ask_text(none, 'zzz-unknown')
    assert len(resolve('crm', 'Fix it.').choices) <= reporesolve.MAX_CHOICES


def test_an_exact_repo_that_exists_is_used_with_its_real_spelling_and_patient_repos_never_count():
    assert resolve('RobinVale/BlatBot').slug == 'robinvale/blatbot'
    assert resolve('portal').slug == ''
    assert not resolve('riverton-derm/portal').ok


def test_the_typed_dev_command_keeps_what_was_typed():
    ask = devwork.match(f'dev cobalt-crm: {BUGS}')
    assert ask.slug == 'robinvale/cobalt-crm' and ask.hint == 'cobalt-crm'


def test_a_slug_github_does_not_return_never_reaches_a_clone(monkeypatch, tmp_path):
    monkeypatch.setenv('GATE_DEV_DIR', str(tmp_path / 'devwork'))
    monkeypatch.setattr(reporesolve, 'exists', AsyncMock(return_value=False))
    ran = []

    async def _run(cmd, *a, **kw):
        ran.append(cmd)
        return 0, '', ''
    monkeypatch.setattr(devwork, '_run', _run)
    started = AsyncMock()
    monkeypatch.setattr(agentmux, 'start', started)
    result = asyncio.run(devwork.run(devwork.match(f'dev robinvale/cobalt-crm: {BUGS}'), run_id='r1', req_id=1044))
    assert not result.ok and ran == []
    started.assert_not_called()
    line = result.line()
    for raw in ('fatal', 'ERROR', 'tmux', '1044', 'git@', 'Repository not found'):
        assert raw not in line
    assert line == 'The change did not go through: robinvale/cobalt-crm is not a repo on GitHub.'


def test_a_real_failure_is_one_plain_line_without_git_output_or_session_names():
    raw = devwork.DevResult(ok=False, error='could not clone x/y: ERROR: Repository not found. fatal: Could not read '
                                            'from remote repository. (tmux blatbot-dev-1044)')
    assert raw.line() == 'The change did not go through: it stopped before it finished.'
    assert devwork.DevResult(ok=False, error='stopped at the 45 minute limit').line() == (
        'The change did not go through: stopped at the 45 minute limit.')
    assert devwork.plain_failure('') .endswith('before it finished.')


def test_an_approved_agent_on_an_unresolvable_repo_starts_nothing(manager, monkeypatch):
    req, _ = make_request(manager)
    req.status = {}
    run = AsyncMock(return_value=devwork.DevResult(True, pr_url='https://example.org/pr/1', summary='Fixed.'))
    monkeypatch.setattr(devwork, 'run', run)
    monkeypatch.setattr(devwork, 'busy', lambda: False)
    monkeypatch.setattr(workactions, 'agent_available', lambda repo=None: True)
    monkeypatch.setattr(reporesolve, '_listing', listing)
    out = asyncio.run(workactions.perform_agent(manager, req, {'brief': 'Update the CRM.', 'repo': 'cobalt-crm'}))
    assert not out['ok'] and 'tmux' not in json.dumps(out)
    run.assert_not_called()
    out = asyncio.run(workactions.perform_agent(manager, req, {'brief': BUGS, 'repo': 'cobalt-crm'}))
    run.assert_awaited_once()
    assert run.call_args.args[0].slug == 'Cobalt-HQ/cobalt-hq-crm-frontend'


OUTLINE = ['Fix the board', 'Add a test for it', 'Open a pull request']


def test_the_card_names_the_real_repo_or_the_run_asks_first(manager, monkeypatch):
    req, _ = make_request(manager)
    manager.store.set_state(req.id, 'running', status={})
    monkeypatch.setattr(reporesolve, '_listing', listing)
    said = workactions.hold_agent(manager, req, {'brief': BUGS, 'repo': 'cobalt-crm', 'outline': OUTLINE})
    assert 'Held' in said
    fresh = manager.store.get_request(req.id)
    assert fresh.status['confirm']['args']['repo'] == 'Cobalt-HQ/cobalt-hq-crm-frontend'
    manager.store.set_state(req.id, 'running', status={})
    req.status = {}
    said = workactions.hold_agent(manager, req, {'brief': 'Update the CRM.', 'repo': 'cobalt-crm', 'outline': OUTLINE})
    assert 'ask_owner' in said and 'cobalt-hq-crm-backend' in said and 'Held' not in said
    assert not manager.store.get_request(req.id).status.get('confirm')


def test_change_code_gets_the_same_lookup(monkeypatch):
    codework._cache.clear()

    async def owners():
        return ['robinvale', 'Cobalt-HQ']

    async def repos(owner):
        return LISTING[owner]
    monkeypatch.setattr(codework, 'account_owners', owners)
    monkeypatch.setattr(codework, 'owner_repos', repos)
    assert asyncio.run(codework.resolve_repo('cobalt-crm', codework.ALL, BUGS)) == (
        'Cobalt-HQ/cobalt-hq-crm-frontend', '')
    slug, why = asyncio.run(codework.resolve_repo('cobalt-crm', codework.ALL, 'Update the CRM.'))
    assert not slug and 'ask_owner' in why


def test_an_agent_on_a_guarded_repo_starts_once_his_answer_names_the_app(manager, monkeypatch):
    req, _ = make_request(manager)
    req.status = {}
    req.original_message = "we need much better animations on the task manager"
    run = AsyncMock(return_value=devwork.DevResult(True, pr_url='https://example.org/pr/1', summary='Done.'))
    monkeypatch.setattr(devwork, 'run', run)
    monkeypatch.setattr(devwork, 'busy', lambda: False)
    monkeypatch.setattr(devwork, 'GUARDED_WORD', 'cobalt')
    monkeypatch.setattr(workactions, 'agent_available', lambda repo=None: True)
    monkeypatch.setattr(reporesolve, '_listing', listing)
    out = asyncio.run(workactions.perform_agent(manager, req, {'brief': BUGS, 'repo': 'cobalt-crm'}))
    assert not out['ok'] and 'not explicitly requested' in out['error']
    run.assert_not_called()
    # Work prepared for an arriving item is not his request: an answer changes nothing there.
    req.status = {'prepare': {'item': {'id': 'x'}}, 'work_answers': [{'question': 'Which app?', 'answer': 'Cobalt CRM'}]}
    out = asyncio.run(workactions.perform_agent(manager, req, {'brief': BUGS, 'repo': 'cobalt-crm'}))
    assert not out['ok']
    run.assert_not_called()
    # His own request, and his answer to "which app?" names it.
    req.status = {'work_answers': [{'question': 'Which app?', 'answer': 'Cobalt CRM'}]}
    asyncio.run(workactions.perform_agent(manager, req, {'brief': BUGS, 'repo': 'cobalt-crm'}))
    run.assert_awaited_once()
