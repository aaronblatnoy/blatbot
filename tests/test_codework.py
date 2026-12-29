"""Code changes from conversation, replayed on invented people, repos and chats.

The rule: a request in conversation for a change to an app's code is the run's to make. The run is
offered change_code, the repo is found by name even when the run guesses the wrong org, a coding agent
opens the PR, and the merge alone waits for the owner's yes.
"""
import asyncio
import json
import os
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from inkbox_claude.gate import codework, devwork, permhook, workactions
from inkbox_claude.gate import executor as executor_module
from test_prepare import manager  # noqa: F401

GROUP = 'whatsapp:club-quant-group'
OWNER = '+15550001111'
MEMBER = '+15550002222'
ASK = 'can you add me to the member list for the app'
FOLLOW = '@blatbot me in that message refers to dana lee. email in the club drive. github tag in the repo.'
REPOS = {'fictional-owner': ['notes', 'blatbot-like'], 'club-org': ['tail-web', 'tail-api', 'club-site'],
         'derm-clinic': ['portal']}
FAILED_REPLIES = ("only cover", "no write access", "someone with repo", "do it yourself", "tell me where",
                  "can't do this", "cannot edit")


@pytest.fixture(autouse=True)
def fake_github(monkeypatch, tmp_path):
    monkeypatch.setenv('GATE_DEV_DIR', str(tmp_path / 'devwork'))
    codework._cache.clear()
    codework._tasks.clear()
    monkeypatch.setattr(workactions, 'dev_available', lambda: True)
    calls = []

    async def gh(args, timeout=60.0):
        calls.append(args)
        if args[:2] == ['api', 'user']:
            return 0, 'fictional-owner\n'
        if args[:2] == ['api', 'user/orgs']:
            return 0, 'club-org\nderm-clinic\n'
        if args[:2] == ['repo', 'list']:
            return 0, json.dumps([{'name': n, 'isArchived': False} for n in REPOS.get(args[2], [])])
        if args[:2] == ['pr', 'merge']:
            return 0, 'merged'
        if args[:2] == ['pr', 'view']:
            return 0, json.dumps({'state': 'MERGED' if any(c[:2] == ['pr', 'merge'] for c in calls) else 'OPEN'})
        return 1, 'unexpected'
    monkeypatch.setattr(codework, '_gh', gh)
    return calls


def group_request(m, sender=OWNER, text=FOLLOW, scopes=None):
    tid = m.store.create_task('Club app member list', [])['id']
    return m.store.create_request(
        chat_id=GROUP, sender=sender, sender_name='', mode='whatsapp', subject='',
        original_message=f"[inkbox:group_whatsapp group='Club Quant'] {text}", summary='Add Dana Lee to the app member list',
        scopes=scopes or ['club_drive_read'], prompt=text, state='running', task_id=tid)


def owner_is(m, handle):
    m._asked_by_owner = lambda req: req.sender == handle
    m._is_owner_request = lambda req: req.chat_id == 'owner'
    m._is_owner_handle = lambda h: h == handle
    m.get = lambda *a: SimpleNamespace(handles=lambda: [MEMBER], _sender=lambda: MEMBER,
                                       typing_stop=lambda: None, notify_after_request=AsyncMock(return_value=True))


def test_owner_ask_in_a_group_gets_the_code_tool_and_guidance(manager, monkeypatch):
    owner_is(manager, OWNER)
    req = group_request(manager)
    assert codework.reach(manager, req) == codework.ALL
    assert codework.offered(manager, req)
    assert permhook.decide(req, codework.CHANGE_TOOL, {'change': 'x' * 10}, set(), from_owner=False,
                           protected=[], manager=manager, confirm_sends=False,
                           owner_handle=lambda *a: False)[0] == 'allow'

    class Capture:
        async def __call__(self, prompt, options):
            self.options = options
            yield AssistantMessage(content=[TextBlock(text='On it.')], model='normal-model')
            yield ResultMessage(subtype='success', duration_ms=1, duration_api_ms=1, is_error=False,
                                num_turns=1, session_id='s')
    query = Capture()
    monkeypatch.setattr(executor_module, 'query', query)
    asyncio.run(manager.executor.run(req, from_owner=False))
    assert codework.CHANGE_TOOL in query.options.allowed_tools
    guidance = query.options.system_prompt['append']
    assert codework.GUIDANCE in guidance
    for phrase in ('Never say you lack access', 'never ask where it lives'):
        assert phrase in guidance


def test_member_without_a_code_role_gets_no_tool_and_cannot_start(manager):
    owner_is(manager, OWNER)
    req = group_request(manager, sender=MEMBER, text=ASK)
    assert codework.reach(manager, req) is None and not codework.offered(manager, req)
    said = asyncio.run(codework.start({'repo': 'tail-api', 'change': 'Add Dana Lee to the members.'}, manager, req))
    assert 'Robin' in said and not codework.busy(req.id)
    assert permhook.decide(req, codework.CHANGE_TOOL, {}, set(), from_owner=False, protected=[], manager=manager,
                           confirm_sends=False, owner_handle=lambda *a: False)[0] == 'deny'


def test_a_role_covering_the_org_may_start_it_but_only_there(manager, monkeypatch):
    owner_is(manager, OWNER)
    monkeypatch.setattr(codework, '_registry', lambda: {'club_code_change': {
        'tools': [codework.CHANGE_TOOL], 'repo_owners': ['club-org']}})
    monkeypatch.setattr(codework, '_role_scopes', lambda m, r: ['club_code_change'])
    req = group_request(manager, sender=MEMBER, text=ASK)
    assert codework.reach(manager, req) == ('club-org',)
    assert asyncio.run(codework.resolve_repo('tail-api', ('club-org',))) == ('club-org/tail-api', '')
    slug, why = asyncio.run(codework.resolve_repo('fictional-owner/notes', ('club-org',)))
    assert not slug and 'notes' in why


def test_wrong_org_guess_still_finds_the_repo_and_patient_repos_are_never_touched():
    assert asyncio.run(codework.resolve_repo('club-quant-org/tail-web', codework.ALL)) == ('club-org/tail-web', '')
    assert asyncio.run(codework.resolve_repo('https://github.com/club-org/tail-api.git', codework.ALL)) == (
        'club-org/tail-api', '')
    assert asyncio.run(codework.resolve_repo('tail', codework.ALL))[0] == ''   # ambiguous: both listed
    assert 'club-org/tail-web' in asyncio.run(codework.resolve_repo('tail', codework.ALL))[1]
    assert asyncio.run(codework.resolve_repo('portal', codework.ALL))[0] == ''
    assert codework.patient_repo('derm-clinic/portal') and codework.patient_repo('someone/billing-tools')
    assert not codework.patient_repo('club-org/tail-api')


def test_replayed_exchange_opens_a_pr_and_holds_only_the_merge(manager, monkeypatch, fake_github):
    owner_is(manager, OWNER)
    req = group_request(manager)
    run = AsyncMock(return_value=devwork.DevResult(
        True, proof={'nonvisual': 'Backend member access list; no visible surface.'}, pr_url='https://github.com/club-org/tail-api/pull/9',
        summary='adding Dana Lee to the member list'))
    monkeypatch.setattr(devwork, 'run', run)
    manager._ask_who = lambda r: 'You'
    manager._ask_words = lambda r: FOLLOW
    manager._ask_group = lambda r: 'Club Quant'

    async def scenario():
        said = await codework.start({'repo': 'club-quant-org/tail-api',
                                     'change': 'Add Dana Lee (dana@example.org, GitHub dlee-example) to the member list.'},
                                    manager, req)
        assert said.startswith('Started:') and 'club-org/tail-api' in said
        assert not any(p in said.lower() for p in FAILED_REPLIES)
        manager.store.set_state(req.id, 'done')   # the run that called the tool ends on its own
        await codework._tasks[req.id]
    asyncio.run(scenario())
    kwargs = run.call_args.kwargs
    assert kwargs['mode'] == 'pr' and run.call_args.args[0].slug == 'club-org/tail-api'
    assert 'dana@example.org' in run.call_args.args[0].task
    fresh = manager.store.get_request(req.id)
    assert fresh.state == 'pending'
    assert fresh.status['confirm']['tool'] == codework.MERGE_TOOL
    text = manager.send_to_approver.call_args.args[0]
    from inkbox_claude import telegram
    shown = telegram.visible(text)
    assert shown.startswith('Approval needed: Merge pull request 9 into club-org/tail-api\n\n↩ You · Club Quant')
    assert 'Summary: Adding Dana Lee to the member list.' in shown and '@blatbot me in that message' in shown and 'Why' not in shown
    assert 'https://github.com/club-org/tail-api/pull/9' in text
    assert not re.search(r'(?m)^#\d+ yes', text)
    assert manager.send_to_approver.call_args.kwargs['ask'] == req.id
    assert not any(c[:2] == ['pr', 'merge'] for c in fake_github)   # nothing merged before the yes

    async def yes():
        assert (await manager.decide_request(req.id, 'yes'))['ok']
        await manager.perform_confirmed(manager.store.get_request(req.id))
    asyncio.run(yes())
    merges = [c for c in fake_github if c[:2] == ['pr', 'merge']]
    assert len(merges) == 1 and merges[0][2] == 'https://github.com/club-org/tail-api/pull/9'
    assert manager.store.get_request(req.id).state == 'done'
    assert manager.send_to_approver.call_args.args[0] == 'Merged https://github.com/club-org/tail-api/pull/9'
    assert not (asyncio.run(manager.decide_request(req.id, 'yes')))['ok']   # a second yes merges nothing
    assert len([c for c in fake_github if c[:2] == ['pr', 'merge']]) == 1


def test_a_members_ask_is_shown_with_their_words_and_no_means_no_merge(manager, monkeypatch, fake_github):
    owner_is(manager, OWNER)
    monkeypatch.setattr(codework, 'reach', lambda *a, **k: ('club-org',))
    req = group_request(manager, sender=MEMBER, text=ASK)
    monkeypatch.setattr(devwork, 'run', AsyncMock(return_value=devwork.DevResult(
        True, proof={'nonvisual': 'Backend member access list; no visible surface.'}, pr_url='https://github.com/club-org/tail-web/pull/3', summary='adding Dana Lee to the member list')))
    manager._ask_who = lambda r: 'Dana Lee'
    manager._ask_words = lambda r: ASK
    manager._ask_group = lambda r: 'Club Quant'

    async def scenario():
        assert (await codework.start({'repo': 'tail-web', 'change': 'Add Dana Lee to the member list.'},
                                     manager, req)).startswith('Started:')
        manager.store.set_state(req.id, 'done')
        await codework._tasks[req.id]
        text = manager.send_to_approver.call_args.args[0]
        from inkbox_claude import telegram
        shown = telegram.visible(text)
        assert shown.startswith('Approval needed: Merge pull request 3 into club-org/tail-web\n\n↩ Dana Lee · Club Quant')
        assert 'Summary: Adding Dana Lee to the member list.' in shown and ASK.strip().split('\n')[0] in shown
        assert (await manager.decide_request(req.id, 'no'))['ok']
    asyncio.run(scenario())
    assert manager.store.get_request(req.id).state == 'rejected'
    assert not any(c[:2] == ['pr', 'merge'] for c in fake_github)


def test_edit_revises_the_same_pr_and_asks_again(manager, monkeypatch, fake_github):
    owner_is(manager, OWNER)
    req = group_request(manager)
    run = AsyncMock(return_value=devwork.DevResult(
        True, proof={'nonvisual': 'Backend member access list; no visible surface.'}, pr_url='https://github.com/club-org/tail-api/pull/9', summary='adding Dana Lee to the member list'))
    monkeypatch.setattr(devwork, 'run', run)

    async def gh(args, timeout=60.0):
        if args[:2] == ['pr', 'view'] and '--jq' in args:
            return 0, 'blatbot/dev-1-r1\n'
        return await fake_github_gh(args, timeout)
    fake_github_gh = codework._gh
    monkeypatch.setattr(codework, '_gh', gh)

    async def scenario():
        await codework.start({'repo': 'tail-api', 'change': 'Add Dana Lee to the member list.'}, manager, req)
        manager.store.set_state(req.id, 'done')
        await codework._tasks[req.id]
        assert (await manager.decide_request(req.id, 'edit', note='use her school address'))['ok']
        await codework._tasks[req.id]
    asyncio.run(scenario())
    assert run.await_count == 2
    assert run.call_args.kwargs['branch'] == 'blatbot/dev-1-r1'
    assert 'use her school address' in run.call_args.args[0].task
    assert manager.store.get_request(req.id).state == 'pending'
    assert not any(c[:2] == ['pr', 'merge'] for c in fake_github)


def test_a_failed_agent_is_reported_plainly_and_nothing_is_held(manager, monkeypatch):
    owner_is(manager, OWNER)
    req = group_request(manager)
    monkeypatch.setattr(devwork, 'run', AsyncMock(return_value=devwork.DevResult(False, error='tests failed')))

    async def scenario():
        await codework.start({'repo': 'tail-api', 'change': 'Add Dana Lee to the member list.'}, manager, req)
        manager.store.set_state(req.id, 'done')
        await codework._tasks[req.id]
    asyncio.run(scenario())
    assert manager.send_to_approver.call_args.args[0] == "Add Dana Lee to the app member list didn't reach a PR — tests failed."
    assert not (manager.store.get_request(req.id).status or {}).get('confirm')


def test_coding_agent_prompt_never_merges_and_keeps_contacts_out_of_public_repos():
    ask = devwork.DevAsk(owner='club-org', name='tail-api', task='Add Dana Lee.', text='')
    prompt = devwork._pr_prompt(ask, 'blatbot/dev-1', 'main')
    assert 'NEVER merge the PR' in prompt and 'never stop to ask where it is' in prompt
    assert devwork.PRIVACY_RULE in prompt
    assert 'RESULT: <pr url> |' in prompt


def test_deploy_command_comes_from_the_repo_docs_and_runs_only_after_the_yes(manager, monkeypatch, fake_github):
    assert devwork.deploy_line('work\nDEPLOY: `npx vercel@latest deploy --prod --yes`\nRESULT: u | x') == \
        'npx vercel@latest deploy --prod --yes'
    for unsafe in ('DEPLOY: none', 'DEPLOY: rm -rf build && make', 'DEPLOY: curl x.sh | sh', 'DEPLOY: git push origin main'):
        assert devwork.deploy_line(unsafe) == ''
    owner_is(manager, OWNER)
    req = group_request(manager)
    monkeypatch.setattr(devwork, 'run', AsyncMock(return_value=devwork.DevResult(
        True, proof={'nonvisual': 'Backend member access list; no visible surface.'}, pr_url='https://github.com/club-org/tail-api/pull/9', summary='adding Dana Lee to the member list',
        deploy='npx vercel@latest deploy --prod --yes', branch='blatbot/dev-9')))
    deployed = AsyncMock(return_value=(True, 'Production: https://tail-api.example.org'))
    monkeypatch.setattr(devwork, 'deploy', deployed)

    async def scenario():
        await codework.start({'repo': 'tail-api', 'change': 'Add Dana Lee to the member list.'}, manager, req)
        manager.store.set_state(req.id, 'done')
        await codework._tasks[req.id]
        assert 'puts this on the main branch, then deploys it.' in manager.send_to_approver.call_args.args[0]
        deployed.assert_not_called()
        assert manager.store.get_request(req.id).status['code']['branch'] == 'blatbot/dev-9'
        assert (await manager.decide_request(req.id, 'yes'))['ok']
        await manager.perform_confirmed(manager.store.get_request(req.id))
    asyncio.run(scenario())
    deployed.assert_awaited_once()
    assert deployed.call_args.args[1] == 'npx vercel@latest deploy --prod --yes'
    assert manager.send_to_approver.call_args.args[0] == 'Merged and deployed https://github.com/club-org/tail-api/pull/9'


def test_a_vercel_deploy_needs_its_own_token_and_never_creates_a_project(monkeypatch, tmp_path):
    ask = devwork.DevAsk(owner='club-org', name='tail-api', task='', text='')
    monkeypatch.delenv('VERCEL_TOKEN', raising=False)
    env, why = asyncio.run(devwork._deploy_env(ask, 'npx vercel deploy --prod --yes --scope team_x', tmp_path))
    assert env == {} and 'VERCEL_TOKEN' in why
    assert asyncio.run(devwork._deploy_env(ask, 'make deploy', tmp_path)) == ({}, '')
    assert 'VERCEL_TOKEN' not in devwork._env()   # the coding agent never gets a deploy credential


def test_a_cloudflare_deploy_gets_its_token_and_nothing_else_does(monkeypatch, tmp_path):
    """2026-12-25: the merge went through, wrangler was refused for want of a token, the site stayed old."""
    from inkbox_claude.gate import deployfail
    ask = devwork.DevAsk(owner='club-org', name='tail-site', task='', text='')
    env_file = tmp_path / 'env'
    env_file.write_text('')
    monkeypatch.setenv('INKBOX_CLAUDE_ENV_FILE', str(env_file))
    monkeypatch.setenv('CLOUDFLARE_TOKEN_FILE', str(tmp_path / 'no-token-file'))
    monkeypatch.delenv(devwork.CLOUDFLARE_TOKEN, raising=False)
    env, why = asyncio.run(devwork._deploy_env(ask, 'npx wrangler deploy', tmp_path))
    assert env == {} and 'no Cloudflare token' in why
    assert 'Cloudflare token' in codework.deploy_blocker('npx wrangler deploy')
    assert deployfail.classify('set a CLOUDFLARE_API_TOKEN environment variable').cls == deployfail.SIGN_IN
    env_file.write_text('CLOUDFLARE_API_TOKEN=example-token\n')       # added without a restart
    token = {devwork.CLOUDFLARE_TOKEN: 'example-token'}
    assert codework.deploy_blocker('npx wrangler deploy') == ''
    assert asyncio.run(devwork._deploy_env(ask, 'npx wrangler deploy', tmp_path)) == (token, '')
    assert asyncio.run(devwork._deploy_env(ask, 'python3 publish.py', tmp_path)) == ({}, '')
    (tmp_path / 'wrangler.jsonc').write_text('{}')
    assert asyncio.run(devwork._deploy_env(ask, 'python3 publish.py', tmp_path)) == (token, '')
    assert devwork.CLOUDFLARE_TOKEN not in devwork._env()   # the coding agent never gets a deploy credential


def test_a_cloudflare_login_token_is_read_fresh_not_from_what_the_process_started_with(monkeypatch, tmp_path):
    """2026-12-29: the credential may be a command-line login's access token, good for an hour and rewritten as it
    renews. The value in the environment since start-up is the stale one; the token file is the current one."""
    ask = devwork.DevAsk(owner='club-org', name='tail-site', task='', text='')
    kept = tmp_path / 'token.env'
    monkeypatch.setenv('CLOUDFLARE_TOKEN_FILE', str(kept))
    monkeypatch.setenv('INKBOX_CLAUDE_ENV_FILE', str(tmp_path / 'env'))
    monkeypatch.setenv(devwork.CLOUDFLARE_TOKEN, 'token-from-start-up')
    assert devwork.cloudflare_token() == 'token-from-start-up'          # no file: as before
    kept.write_text('CLOUDFLARE_API_TOKEN=token-of-this-hour\n')
    assert devwork.cloudflare_token() == 'token-of-this-hour'
    kept.write_text('CLOUDFLARE_API_TOKEN=token-of-the-next-hour\n')     # renewed: no restart, no stale value
    env, why = asyncio.run(devwork._deploy_env(ask, 'npx wrangler deploy', tmp_path))
    assert (env, why) == ({devwork.CLOUDFLARE_TOKEN: 'token-of-the-next-hour'}, '')
    assert codework.deploy_blocker('npx wrangler deploy') == ''
    kept.write_text('CLOUDFLARE_API_TOKEN=\n')                           # an empty file falls back, never an empty token
    assert devwork.cloudflare_token() == 'token-from-start-up'


def test_a_restart_mid_change_picks_it_up_again(manager, monkeypatch, tmp_path):
    owner_is(manager, OWNER)
    req = group_request(manager)
    started = asyncio.Event()

    async def slow(*a, **k):
        started.set()
        await asyncio.sleep(3600)
    monkeypatch.setattr(devwork, 'run', slow)

    async def first_process():
        await codework.start({'repo': 'tail-api', 'change': 'Add Dana Lee to the member list.'}, manager, req)
        manager.store.set_state(req.id, 'done')
        await started.wait()
        codework._tasks[req.id].cancel()   # the service restarts mid-run
        try:
            await codework._tasks[req.id]
        except asyncio.CancelledError:
            pass
    asyncio.run(first_process())
    assert codework._active_file(req.id).exists()

    run = AsyncMock(return_value=devwork.DevResult(
        True, proof={'nonvisual': 'Backend member access list; no visible surface.'}, pr_url='https://github.com/club-org/tail-api/pull/9', summary='adding Dana Lee to the member list'))
    monkeypatch.setattr(devwork, 'run', run)

    async def second_process():
        assert codework.resume(manager) == 1
        await codework._tasks[req.id]
    asyncio.run(second_process())
    assert run.await_count == 1 and run.call_args.args[0].slug == 'club-org/tail-api'
    assert manager.store.get_request(req.id).state == 'pending'
    assert not codework._active_file(req.id).exists()
    assert codework.resume(manager) == 0


def _started(manager, monkeypatch):
    """change_code started for a request of the owner's; the coding agent itself is held."""
    owner_is(manager, OWNER)
    req = group_request(manager)
    monkeypatch.setattr(codework, 'launch', lambda *a, **k: None)
    said = asyncio.run(codework.start({'repo': 'tail-api', 'change': 'Add Dana Lee to the member list.'}, manager, req))
    assert 'tmux' not in said            # the model is not asked to write it: code adds it
    return req, f'tmux attach -t blatbot-code-{req.id}'


def test_the_started_reply_carries_no_terminal_line(manager, monkeypatch):
    """Until 2026-12-24 code added the session's terminal command here; he never reads one now."""
    from inkbox_claude.gate import ownertext
    req, line = _started(manager, monkeypatch)
    assert ownertext.strip_ids(f'On it in tail-api.\n{line}') == 'On it in tail-api.'
    assert not hasattr(codework, 'add_session_line')


# -- a finished, ready pull request always reaches him as its merge card -----------------------------------------
# 2026-12-19: a session ended with an open, mergeable pull request; he got a button-less "Build proof / The screenshot
# is still missing." and a generic failure line, and never the merge card. Made-up repos, people and files below.

PR = 'https://github.com/club-org/tail-web/pull/9'


def _png(path):
    from PIL import Image
    Image.new('RGB', (24, 16), (20, 90, 160)).save(path)
    return str(path)


def _mp4(path):
    path.write_bytes(b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 64)
    return str(path)


def _ready(manager, monkeypatch, proof_evidence, text='Build the Donors dashboard panel animation'):
    owner_is(manager, OWNER)
    req = group_request(manager, text=text)
    manager.store.set_state(req.id, 'done')
    sender = AsyncMock()
    manager.get = lambda *a: SimpleNamespace(send_to_sender=sender, typing_stop=lambda: None)
    monkeypatch.setattr(devwork, 'run', AsyncMock(return_value=devwork.DevResult(
        True, pr_url=PR, summary='adding the donors panel', branch='blatbot-dev-1', opened=True,
        session='code-1', proof=proof_evidence)))
    manager._ask_who = lambda r: 'You'
    manager._ask_words = lambda r: text
    manager._ask_group = lambda r: 'Club Quant'
    asyncio.run(codework.run_change(manager, req.id, 'club-org/tail-web', text))
    return manager.store.get_request(req.id), sender


def _card(manager, req):
    from inkbox_claude.gate import askcard
    call = manager.send_to_approver.call_args
    text, markup, _, _ = askcard.render_card(call.args[0], req.id, 'telegram', edit=True, req=req, manager=manager)
    return call, text, [b for row in markup or [] for b in row]


def test_a_ready_change_with_its_proof_is_one_merge_card_with_the_proof_attached(manager, monkeypatch, tmp_path):
    shot, clip = _png(tmp_path / 'panel.png'), _mp4(tmp_path / 'panel.mp4')
    req, sender = _ready(manager, monkeypatch, {'images': [shot], 'videos': [clip], 'refused': []})
    assert manager.send_to_approver.await_count == 1 and not sender.called
    call, text, buttons = _card(manager, req)
    assert call.kwargs['ask'] == req.id and call.kwargs['images'] == [shot]
    assert call.kwargs['extra_meta'] == {'generated_videos': [clip]}
    assert 'missing' not in telegram_visible(text).lower()
    assert [b['text'] for b in buttons][:1] == ['Merge'] and 'Capture proof' not in [b['text'] for b in buttons]
    assert req.state == 'pending' and req.status['confirm']['tool'] == codework.MERGE_TOOL
    assert sorted(req.status['proof']['shown']) == sorted([shot, clip])


def telegram_visible(text):
    from inkbox_claude import telegram
    return telegram.visible(text)


def test_a_ready_change_without_proof_is_still_its_merge_card_saying_what_is_missing(manager, monkeypatch):
    req, sender = _ready(manager, monkeypatch, {})
    assert manager.send_to_approver.await_count == 1 and not sender.called     # one message, no button-less notice
    call, text, buttons = _card(manager, req)
    shown = telegram_visible(text)
    assert 'Screenshot missing: the coding session saved none.' in shown
    labels = [b['text'] for b in buttons]
    assert labels[:2] == ['Merge', 'Capture proof'] and 'Skip' in labels
    assert next(b for b in buttons if b['text'] == 'Capture proof')['callback_data'] == f'code:{req.id}:proof'
    # Nothing was started: a capture run waits for his press.
    assert not [r for r in manager.store.recent_requests() if (r.status or {}).get('proof_capture')]


def test_a_refused_proof_file_is_named_on_the_card(manager, monkeypatch, tmp_path):
    shot = _png(tmp_path / 'panel.png')
    req, _ = _ready(manager, monkeypatch, {'images': [shot], 'videos': [], 'refused': [
        {'name': 'toggle.mp4', 'why': 'Video proof must be MP4', 'video': True}]})
    _, text, buttons = _card(manager, req)
    assert 'Short video missing: toggle.mp4 was not usable (Video proof must be MP4).' in telegram_visible(text)
    assert 'Capture proof' in [b['text'] for b in buttons]


def test_capture_proof_starts_only_on_its_press_and_reads_only_the_sessions_proof_folder(manager, monkeypatch, tmp_path):
    from inkbox_claude.gate import cardanswer, ownerdelivery
    folder = tmp_path / 'devwork' / 'proof' / 'run-1'
    folder.mkdir(parents=True)
    _png(folder / 'panel.png')
    req, _ = _ready(manager, monkeypatch, {'folder': str(folder), 'refused': []})
    assert not [r for r in manager.store.recent_requests() if (r.status or {}).get('proof_capture')]
    ran = []
    async def run_action(m, child):
        ran.append(child.id)
    monkeypatch.setattr(ownerdelivery, '_run_action', run_action)

    async def press():
        out = await cardanswer._held_work(manager, manager.store.get_request(req.id), cardanswer.CODE_PROOF)
        await asyncio.sleep(0)
        return out
    assert asyncio.run(press())['ok']
    child = next(r for r in manager.store.recent_requests() if (r.status or {}).get('proof_capture'))
    assert ran == [child.id] and child.state == 'approved'
    assert child.status['action_parent_id'] == req.id and str(folder) in child.prompt
    dirs = workactions.read_dirs(child)
    assert dirs == [os.path.realpath(str(folder))]
    assert permhook.reads_own_output('Read', {'file_path': str(folder / 'panel.png')}, dirs)
    assert permhook.reads_own_output('Glob', {'path': str(folder), 'pattern': '*.png'}, dirs)
    assert not permhook.reads_own_output('Read', {'file_path': str(tmp_path / 'other.txt')}, dirs)
    assert not permhook.reads_own_output('Glob', {'path': str(tmp_path), 'pattern': '*'}, dirs)
    # No other run is widened, and a folder outside the proof folders is never granted.
    assert workactions.read_dirs(manager.store.get_request(req.id)) == []
    assert workactions.read_dirs(SimpleNamespace(status={'proof_capture': True, 'action_parent_id': 1,
                                                         'proof_dir': str(tmp_path)})) == []


def test_a_conflicting_pr_is_brought_up_to_date_before_its_card(manager, monkeypatch, fake_github):
    async def gh(args, timeout=60.0):
        fake_github.append(args)
        if args[:2] == ['pr', 'view'] and 'mergeable,mergeStateStatus' in args:
            return 0, json.dumps({'mergeable': 'CONFLICTING', 'mergeStateStatus': 'DIRTY'})
        return 0, '{}'
    monkeypatch.setattr(codework, '_gh', gh)
    launched = []
    monkeypatch.setattr(codework, 'launch', lambda m, rid, slug, change, **kw: launched.append(kw))
    from inkbox_claude.gate import agentmux
    monkeypatch.setattr(agentmux, 'reserve', lambda *a: 'code-2')
    req, _ = _ready(manager, monkeypatch, {'nonvisual': 'Backend only; no visible surface.'}, text='Fix the members API')
    assert not manager.send_to_approver.called                       # no merge card that cannot work
    assert launched and launched[0]['note'] == codework.UPDATE_NOTE and launched[0]['branch'] == 'blatbot-dev-1'
    assert req.status[codework.BEFORE_CARD_KEY]['pr'] == PR and 'confirm' not in req.status
    # The update session ends and the pull request still conflicts: the card says so and offers the update.
    asyncio.run(codework.run_change(manager, req.id, 'club-org/tail-web', 'Fix the members API', branch='blatbot-dev-1'))
    fresh = manager.store.get_request(req.id)
    assert fresh.state == 'pending' and codework.BEFORE_CARD_KEY not in fresh.status
    _, text, buttons = _card(manager, fresh)
    assert 'Conflicts with the default branch' in telegram_visible(text)
    labels = [b['text'] for b in buttons]
    assert labels[0] == 'Update and merge' and 'Merge' not in labels and 'Skip' in labels
    assert codework.can_update(fresh)


def test_the_session_record_says_ready_until_the_merge_happens(manager, monkeypatch, tmp_path, fake_github):
    from inkbox_claude.gate import agentmux
    result = devwork.DevResult(True, pr_url=PR, summary='adding the donors panel', opened=True)
    assert 'Merged' not in result.line() and 'Ready to merge' in result.line()
    assert devwork.DevResult(True, pr_url=PR, summary='x').line().startswith('Merged')   # the dev command merges
    agentmux._save({'name': 'code-7', 'state': 'finished', 'result': result.line()})
    req = group_request(manager)
    manager.store.set_state(req.id, 'pending', status={'code': {'tmux': 'code-7', 'summary': 'adding the donors panel'}})
    out = asyncio.run(codework.perform_merge(manager, manager.store.get_request(req.id),
                                             {'repo': 'club-org/tail-web', 'pr': PR}))
    assert out['ok']
    assert agentmux.load('code-7')['result'] == f'Merged: {PR} adding the donors panel'


# -- a change that did not reach a PR: named by its request, with Try again ---------------------------------
# Each failed change is named by its own request and carries its own Try again button; two failures are
# never the same bare line twice (2026-12-12).

NO_COPY = 'a working copy could not be made'
OWNER_TG = '42'


def _change_request(m, summary):
    tid = m.store.create_task(summary, [])['id']
    return m.store.create_request(
        chat_id=GROUP, sender=OWNER, sender_name='', mode='whatsapp', subject='',
        original_message=f"[inkbox:group_whatsapp group='Club Quant'] {summary}", summary=summary,
        scopes=['club_drive_read'], prompt=summary, state='running', task_id=tid)


async def _start_and_finish(m, req, change):
    await codework.start({'repo': 'tail-api', 'change': change}, m, req)
    m.store.set_state(req.id, 'done')
    await codework._tasks[req.id]


class _Telegram:
    def __init__(self, monkeypatch):
        from inkbox_claude import telegram
        self.edits, self.said = [], []

        async def edit(chat_id, message_id, text, buttons=None, html=False):
            self.edits.append((str(message_id), buttons or []))

        async def answer(callback_id, text=''):
            self.said.append(text)
        monkeypatch.setattr(telegram, 'edit_message', edit)
        monkeypatch.setattr(telegram, 'answer_tap', answer)


def _delivered(m, call, mid):
    """The failure line as it reached his private Telegram chat: its outbox row, holding its buttons."""
    row = m.store.add_outbox('owner', f'tg:{OWNER_TG}', 'telegram', call.args[0],
                             {'telegram_buttons': call.kwargs['buttons']}, 'notice')
    m.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:{OWNER_TG}:{mid}')


def _tap(data, mid):
    return {'id': 't', 'from_id': OWNER_TG, 'is_bot': False, 'chat_id': OWNER_TG, 'chat_type': 'private',
            'message_id': mid, 'data': data}


def _stored_buttons(m, mid):
    meta = json.loads(m.store.outbox_by_provider_id(f'tg:{OWNER_TG}:{mid}')['meta_json'])
    return [b['callback_data'] for r in meta.get('telegram_buttons') or [] for b in r]


def test_two_failed_changes_are_two_lines_each_naming_its_request_with_try_again(manager, monkeypatch):
    owner_is(manager, OWNER)
    monkeypatch.setattr(devwork, 'run', AsyncMock(return_value=devwork.DevResult(False, error=NO_COPY)))
    first = _change_request(manager, 'Add Dana Lee to the member list')
    second = _change_request(manager, 'Fix the members endpoint')

    async def scenario():
        await _start_and_finish(manager, first, 'Add Dana Lee to the member list.')
        await _start_and_finish(manager, second, 'Fix the members endpoint.')
    asyncio.run(scenario())
    one, two = manager.send_to_approver.call_args_list
    assert one.args[0] == "Add Dana Lee to the member list didn't reach a PR — a working copy could not be made."
    assert two.args[0] == "Fix the members endpoint didn't reach a PR — a working copy could not be made."
    assert one.kwargs['buttons'] == [[{'text': 'Try again', 'callback_data': f'code:{first.id}:retry'}]]
    assert two.kwargs['buttons'] == [[{'text': 'Try again', 'callback_data': f'code:{second.id}:retry'}]]
    code = manager.store.get_request(first.id).status['code']
    assert (code['repo'], code['change'], code['state'], code['error']) == (
        'club-org/tail-api', 'Add Dana Lee to the member list.', 'failed', NO_COPY)


def test_try_again_starts_the_same_change_once_and_never_while_one_is_running(manager, monkeypatch):
    from inkbox_claude.gate import followbuttons, stalebuttons
    owner_is(manager, OWNER)
    manager.approver_telegram_id = OWNER_TG
    tg = _Telegram(monkeypatch)
    change = 'Add Dana Lee to the member list.'
    req = _change_request(manager, 'Add Dana Lee to the member list')
    calls, release = [], {}

    async def run(ask, **kw):
        calls.append((ask.slug, ask.task, kw.get('branch')))
        if len(calls) == 2:
            await release['go'].wait()
        return devwork.DevResult(False, error=NO_COPY)
    monkeypatch.setattr(devwork, 'run', run)
    data = f'code:{req.id}:retry'
    assert stalebuttons.is_action({'callback_data': data})

    async def scenario():
        release['go'] = asyncio.Event()
        await _start_and_finish(manager, req, change)
        _delivered(manager, manager.send_to_approver.call_args, '17')
        # A change for this request is running again already: the tap starts nothing, and the button comes off.
        codework.launch(manager, req.id, 'club-org/tail-api', change)
        await asyncio.sleep(0)
        assert codework.busy(req.id)
        assert (await followbuttons.tap(manager, _tap(data, '17')))['result'] == 'stale'
        assert len(calls) == 2 and _stored_buttons(manager, '17') == []
        release['go'].set()
        await codework._tasks[req.id]
        # It failed again: a new line with its own Try again. Nothing of it is in memory any more (as after a
        # restart): the tap works from what the request keeps.
        _delivered(manager, manager.send_to_approver.call_args, '18')
        assert not codework._tasks
        assert (await followbuttons.tap(manager, _tap(data, '18')))['result'] == 'handled'
        assert codework.busy(req.id)
        # Tapped again while it runs: answered, nothing starts a second time.
        assert (await followbuttons.tap(manager, _tap(data, '18')))['result'] == 'already'
        await codework._tasks[req.id]
    asyncio.run(scenario())
    assert calls == [('club-org/tail-api', change, '')] * 3
    assert _stored_buttons(manager, '18') == [] and tg.said[-1] == 'Already handled.'
    assert all(buttons == [] for mid, buttons in tg.edits)
    # Each failure was one message, each with its button; the tap itself said nothing new.
    assert len(manager.send_to_approver.call_args_list) == 3


def test_try_again_is_his_alone_in_his_private_chat(manager, monkeypatch):
    from inkbox_claude.gate import followbuttons
    owner_is(manager, OWNER)
    manager.approver_telegram_id = OWNER_TG
    tg = _Telegram(monkeypatch)
    run = AsyncMock(return_value=devwork.DevResult(False, error=NO_COPY))
    monkeypatch.setattr(devwork, 'run', run)
    req = _change_request(manager, 'Add Dana Lee to the member list')
    asyncio.run(_start_and_finish(manager, req, 'Add Dana Lee to the member list.'))
    _delivered(manager, manager.send_to_approver.call_args, '17')
    data = f'code:{req.id}:retry'
    someone = {**_tap(data, '17'), 'from_id': '4242'}
    in_a_group = {**_tap(data, '17'), 'chat_type': 'group', 'chat_id': '-100'}
    for tap in (someone, in_a_group):
        assert asyncio.run(followbuttons.tap(manager, tap))['result'] == 'refused'
    assert run.await_count == 1 and _stored_buttons(manager, '17') == [data]
    assert tg.said == ['Only the owner can answer this.'] * 2


def test_no_try_again_after_the_coding_agent_ran_out_of_time(manager, monkeypatch):
    owner_is(manager, OWNER)
    monkeypatch.setattr(devwork, 'run', AsyncMock(return_value=devwork.DevResult(
        False, error='stopped at the 60 minute limit', timed_out=True)))
    req = _change_request(manager, 'Fix the members endpoint')
    asyncio.run(_start_and_finish(manager, req, 'Fix the members endpoint.'))
    call = manager.send_to_approver.call_args
    assert call.args[0] == "Fix the members endpoint didn't reach a PR — stopped at the 60 minute limit."
    assert call.kwargs['buttons'] == []


def test_a_finding_handed_on_is_still_no_failure_message(manager, monkeypatch):
    from inkbox_claude.gate import handoff
    owner_is(manager, OWNER)
    monkeypatch.setattr(devwork, 'run', AsyncMock(return_value=devwork.DevResult(
        False, not_code='a row in the members table', finding='access is a database row',
        error='not a code change in club-org/tail-api: a row in the members table')))
    after = AsyncMock(return_value=True)
    monkeypatch.setattr(handoff, 'after_finding', after)
    req = _change_request(manager, 'Add Dana Lee to the member list')
    asyncio.run(_start_and_finish(manager, req, 'Add Dana Lee to the member list.'))
    assert after.await_count == 1 and not manager.send_to_approver.called
    code = manager.store.get_request(req.id).status['code']
    assert code['state'] == 'failed' and 'failed_at' not in code and 'error' not in code


def test_work_kept_from_a_session_that_ended_early_is_named_and_try_again_starts_from_it(manager, monkeypatch):
    owner_is(manager, OWNER)
    change = 'Make the header sticky on the members page.'
    calls = []

    async def run(ask, **kw):
        calls.append(kw)
        return devwork.DevResult(False, error='it ended without opening a PR', kept='blatbot/dev-r9')
    monkeypatch.setattr(devwork, 'run', run)
    req = _change_request(manager, 'Make the header sticky')
    asyncio.run(_start_and_finish(manager, req, change))
    line = manager.send_to_approver.call_args.args[0]
    assert line == ("Make the header sticky didn't reach a PR — it ended without opening a PR. "
                    "The work so far is kept on branch blatbot/dev-r9.")
    assert 'lost' not in line and '\n' not in line
    assert manager.store.get_request(req.id).status['code']['kept'] == 'blatbot/dev-r9'
    assert 'kept' not in calls[0]                                   # the first run started from the default branch

    async def again():
        assert codework.retry(manager, manager.store.get_request(req.id))
        await codework._tasks[req.id]
    asyncio.run(again())
    assert calls[1]['kept'] == 'blatbot/dev-r9' and not calls[1].get('branch')


def test_the_capture_proof_press_is_an_answer_event_and_nothing_more(manager, monkeypatch):
    from inkbox_claude.gate import followbuttons
    req, _ = _ready(manager, monkeypatch, {})
    _Telegram(monkeypatch)
    manager.approver_telegram_id = OWNER_TG
    row = manager.store.add_outbox('owner', f'tg:{OWNER_TG}', 'telegram', 'card',
                                   {'telegram_buttons': [[{'text': 'Capture proof',
                                                           'callback_data': f'code:{req.id}:proof'}]]}, 'approval')
    manager.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:{OWNER_TG}:77')
    answered = []

    async def answer(m, r, tap, choice, **kw):
        answered.append((r.id, choice))
        return True
    monkeypatch.setattr(followbuttons, '_answered', answer)
    asyncio.run(followbuttons.tap(manager, _tap(f'code:{req.id}:proof', 77)))
    assert answered == [(req.id, 'code_proof')]
    assert not [r for r in manager.store.recent_requests() if (r.status or {}).get('proof_capture')]
