"""Learned notes: his corrections become short notes that shape the next draft. Invented people throughout."""
import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.console import api, prepared
from inkbox_claude.gate import heldedit, learned, outcomes, permhook, prepare, settings, suggestions
from inkbox_claude.gate.store import Store

from test_prepare import ARGS, ITEM, WRITE, check, make_request, manager, park  # noqa: F401
from tests.test_prepare import pressed_send  # noqa: E402


def asks(*notes):
    """A stand-in for the one tool-less model turn: it returns these notes whatever it is asked."""
    calls = []
    async def ask(system, prompt):
        calls.append((system, json.loads(prompt)))
        return json.dumps({"notes": list(notes)})
    ask.calls = calls
    return ask


async def settle_tasks():
    await asyncio.sleep(0)
    pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    await asyncio.gather(*pending, return_exceptions=True)


def notes(manager, **kw):
    return learned.list_notes(manager.store, **kw)


def edit_and_approve(manager, monkeypatch, ask, note='Shorter, and no sign-off.', approved='Looks good.', who=None):
    req, _ = make_request(manager)
    monkeypatch.setattr(prepare, 'ask_model', ask)
    async def execute(fresh, **kwargs):
        manager.store.set_state(fresh.id, 'running')
        check(manager, fresh, WRITE, {**ARGS, 'body': approved})
        await prepare.finish(manager, fresh, {'ok': True})
    manager.execute = execute
    async def run():
        await park(manager, req)
        assert (await manager.decide_request(req.id, 'edit', note=note, actor=who or 'robin'))['ok']
        await settle_tasks()
        assert (await manager.decide_request(req.id, 'yes', source=pressed_send(manager, req), actor=who or 'robin'))['ok']
        await settle_tasks()
    asyncio.run(run())
    return req


# ---- feedback ------------------------------------------------------------------------------------------

def test_an_edit_becomes_a_note_at_the_narrowest_scope_that_fits(manager, monkeypatch):
    ask = asks({'scope': 'motion', 'text': 'Keep scheduling replies to two lines and end without a sign-off.'})
    req = edit_and_approve(manager, monkeypatch, ask)
    [note] = notes(manager)
    assert note['scope'] == 'motion:mail:reply' and note['scope_kind'] == 'motion'
    assert note['evidence'] == [req.id] and note['source'] == 'edit' and note['state'] == 'active'
    system, payload = ask.calls[0]
    # The model saw the first draft, what he asked for and the approved text, and nothing about the recipient.
    assert ARGS['body'].split('\n')[0] in payload['first_draft'] and payload['his_change'] == ['Shorter, and no sign-off.']
    assert payload['approved_text'].endswith('Looks good.')
    assert 'dana@example.org' not in json.dumps(payload) and 'team@example.org' not in json.dumps(payload)
    manager.caller.perform.assert_awaited_once()      # learning never held up or changed the send


def test_a_person_scope_is_used_only_for_that_person(manager, monkeypatch):
    edit_and_approve(manager, monkeypatch, asks({'scope': 'person', 'text': 'Open with just the first name and a comma.'}))
    assert [n['scope'] for n in notes(manager)] == ['person:dana whitfield']
    assert learned.select(manager.store, 'mail', 'reply', 'Dana Whitfield')
    assert not learned.select(manager.store, 'mail', 'reply', 'Sam Okafor')


def test_at_most_two_notes_per_answer_and_a_one_off_fix_teaches_nothing(manager, monkeypatch):
    edit_and_approve(manager, monkeypatch, asks(
        {'scope': 'voice', 'text': 'Write short plain sentences without filler.'},
        {'scope': 'voice', 'text': 'Say thanks once, at the end only.'},
        {'scope': 'voice', 'text': 'A third note that must not be kept at all.'}))
    assert len(notes(manager)) == 2


def test_a_one_off_fix_returns_no_notes(manager, monkeypatch):
    edit_and_approve(manager, monkeypatch, asks())
    assert notes(manager) == []


def test_an_unchanged_yes_strengthens_the_notes_the_draft_used(manager, monkeypatch):
    n = learned.add_note(manager.store, learned.motion_scope('mail', 'reply'), 'Answer the question in the first line.')
    used = learned.select(manager.store, 'mail', 'reply', 'Dana Whitfield')
    assert [u['id'] for u in used] == [n['id']]
    req, _ = make_request(manager, key='example-mail:two')
    learned.attach(manager.store, req.id, used)
    monkeypatch.setattr(prepare, 'ask_model', AsyncMock(side_effect=AssertionError('no model call on a plain yes')))
    async def run():
        await park(manager, req)
        assert (await manager.decide_request(req.id, 'yes', source=pressed_send(manager, req)))['ok']
        await settle_tasks()
    asyncio.run(run())
    after = learned.get_note(manager.store, n['id'])
    assert after['strength'] == 2 and after['used_count'] == 1 and after['last_used_at']


def test_a_decline_with_words_records_why_and_a_bare_no_records_nothing(manager, monkeypatch):
    ask = asks({'scope': 'motion', 'text': 'Do not draft replies to automated reminders.'})
    monkeypatch.setattr(prepare, 'ask_model', ask)
    req, _ = make_request(manager)
    async def run():
        await park(manager, req)
        assert (await manager.decide_request(req.id, 'no', note='That is an automated reminder, no reply needed.'))['ok']
        await settle_tasks()
    asyncio.run(run())
    [note] = notes(manager)
    assert note['source'] == 'decline' and note['scope'] == 'motion:mail:reply'
    assert ask.calls[0][1]['declined'] == ['That is an automated reminder, no reply needed.']
    other, _ = make_request(manager, key='example-mail:three')
    ask2 = asks({'scope': 'voice', 'text': 'This should never be written.'})
    monkeypatch.setattr(prepare, 'ask_model', ask2)
    async def bare():
        await park(manager, other)
        await manager.decide_request(other.id, 'no')
        await settle_tasks()
    asyncio.run(bare())
    assert not ask2.calls and len(notes(manager)) == 1


def test_a_text_no_with_his_reason_is_a_decline_with_words(manager, monkeypatch):
    req, _ = make_request(manager)
    seen = []
    async def decide(rid, decision, **kw):
        seen.append((rid, decision, kw))
        return {'ok': True, 'state': 'rejected', 'error': ''}
    manager.decide_request = decide
    manager.store.set_state(req.id, 'running')
    check(manager, req, WRITE, ARGS)
    asyncio.run(prepare.finish(manager, req, {'ok': True}))
    session = SimpleNamespace(mode='imessage', chat_id='c', record_id='c', reply_meta={}, send_to_sender=AsyncMock(),
                              in_group=lambda: False)
    manager.ask_pointed_at = lambda meta: {}
    manager._question_just_asked = lambda s, **kw: None
    manager._approval_just_asked = lambda s: None
    manager._answer_named_choice = AsyncMock(return_value=False)
    handled = asyncio.run(manager.handle_approver_command(session, f'#{req.id} no, automated reminder'))
    assert handled and seen == [(req.id, 'no', {'actor': 'Robin', 'source': 'imessage', 'note': 'automated reminder'})]


def test_nothing_is_learned_from_anyone_but_robin(manager, monkeypatch):
    ask = asks({'scope': 'voice', 'text': 'Write like a stranger asked.'})
    edit_and_approve(manager, monkeypatch, ask, who='dana')
    assert not ask.calls and notes(manager) == []
    status = {'feed_source': 'mail', 'prepare': {'item': ITEM, 'kind': 'reply'}, 'learn': {'edits': ['x'], 'first': {'text': 'y'}}}
    monkeypatch.setattr(prepare, 'ask_model', ask)
    assert asyncio.run(learned.after_decision(manager.store, status, 1, 'yes', 'Dana Whitfield'))['learned'] == 0
    manager_like = SimpleNamespace(store=manager.store)
    learned.spawn(manager_like, 1, status, 'yes', 'someone else')      # not even scheduled
    assert not ask.calls and notes(manager) == []


def test_learning_off_keeps_every_draft_and_note_out(manager, monkeypatch):
    monkeypatch.setenv('GATE_LEARN', '0')
    settings.invalidate()
    learned.add_note(manager.store, learned.VOICE, 'Keep it short and plain.')
    assert learned.select(manager.store, 'mail', 'reply', 'Dana Whitfield') == []
    ask = asks({'scope': 'voice', 'text': 'Never written while off.'})
    edit_and_approve(manager, monkeypatch, ask)
    assert not ask.calls and len(notes(manager)) == 1


def test_a_held_send_he_asked_for_also_teaches(manager, monkeypatch):
    """The confirm path (a send he asked for, not a prepared ask): edit, then yes."""
    store = manager.store
    tid = store.create_task('Mail', [])['id']
    req = store.create_request(chat_id='c', sender='Robin', sender_name='Robin', mode='imessage', subject='',
                               original_message='send it', summary='Send a note', scopes=[], prompt='send it',
                               state='pending', task_id=tid)
    confirm = {'tool': WRITE, 'args': ARGS, 'kind': 'send', 'about': ['x']}
    store.set_state(req.id, 'pending', status={'confirm': confirm})
    # The edit changes the held email itself (gate/heldedit.py), then his yes teaches the note.
    teach = asks({'scope': 'voice', 'text': 'Keep notes to the team to two sentences.'})
    async def ask(system, prompt):
        if system == heldedit.SYSTEM:
            return json.dumps({'changes': {'body': 'The plan is ready. More on Friday.'}})
        return await teach(system, prompt)
    monkeypatch.setattr(prepare, 'ask_model', ask)
    manager.send_approval_text = AsyncMock()
    manager.perform_confirmed = AsyncMock()
    async def run():
        assert (await manager.decide_request(req.id, 'edit', note='Two sentences only.'))['ok']
        assert (await manager.decide_request(req.id, 'yes', source=pressed_send(manager, req)))['ok']
        await settle_tasks()
    asyncio.run(run())
    assert store.get_request(req.id).status['confirm']['args']['body'] == 'The plan is ready. More on Friday.'
    assert teach.calls[0][1]['his_change'] == ['Two sentences only.'] and teach.calls[0][1]['source'] == 'owner'
    assert [(n['scope'], n['evidence']) for n in notes(manager)] == [('voice', [req.id])]
    manager.perform_confirmed.assert_awaited_once()


# ---- use ---------------------------------------------------------------------------------------------

def test_the_next_draft_prompt_carries_matching_notes_most_specific_first_capped_at_eight(manager):
    s = manager.store
    learned.add_note(s, learned.VOICE, 'Write short plain sentences.')
    learned.add_note(s, learned.motion_scope('mail', 'reply'), 'Answer the question in the first line.')
    learned.add_note(s, learned.person_scope('Dana Whitfield'), 'Open with just the first name.')
    learned.add_note(s, learned.motion_scope('calendar', 'rsvp'), 'Never used for a mail reply.')
    for i in range(10):
        learned.add_note(s, learned.VOICE, f'Voice habit number {i} about {"abcdefghij"[i]}{"xyz"[i % 3]} tone words here.')
    picked = learned.select(s, 'mail', 'reply', 'Dana Whitfield')
    assert len(picked) == 8
    assert [p['scope_kind'] for p in picked[:2]] == ['person', 'motion']
    text = prepare.prompt_for('mail', ITEM, 'Reply to Dana.', kind='reply', learned=picked)
    assert 'Open with just the first name.' in text and 'Answer the question in the first line.' in text
    assert 'Never used for a mail reply.' not in text
    assert text.index('Open with just the first name.') < text.index('Answer the question in the first line.')
    assert 'never skip his yes' in text and text.count('\n- ') == 8
    assert prepare.prompt_for('mail', ITEM, 'Reply to Dana.', kind='reply') == prepare.prompt_for(
        'mail', ITEM, 'Reply to Dana.', kind='reply', learned=[])


def test_handle_uses_the_notes_and_records_which_were_used(manager, monkeypatch):
    n = learned.add_note(manager.store, learned.motion_scope('mail', 'reply'), 'Answer the question in the first line.')
    runs = []
    async def execute(req, **kw):
        runs.append(req)
    manager.execute = execute
    row = {'key': ITEM['key'], 'verdict': 'act', 'kind': 'reply', 'task': 'Reply to Dana.'}
    asyncio.run(prepare.handle(manager, 'mail', [ITEM], [row]))
    [req] = runs
    assert 'Answer the question in the first line.' in req.prompt
    fresh = manager.store.get_request(req.id)
    assert fresh.status['prepare']['notes'] == [n['id']]
    assert learned.get_note(manager.store, n['id'])['used_count'] == 1
    # the console's row shows them
    row = prepared.listing(manager.store, SimpleNamespace(feeds=None))['items'][0]
    assert row['run']['learned'] == [{'id': n['id'], 'text': n['text'], 'scope_kind': 'motion'}]


def test_the_edit_redraft_gets_the_notes_too(manager, monkeypatch):
    learned.add_note(manager.store, learned.VOICE, 'Write short plain sentences.')
    req, _ = make_request(manager)
    seen = []
    async def execute(fresh, **kw):
        seen.append(fresh.prompt)
    manager.execute = execute
    async def run():
        await park(manager, req)
        await manager.decide_request(req.id, 'edit', note='Shorter.')
        await settle_tasks()
    monkeypatch.setattr(prepare, 'ask_model', asks())
    asyncio.run(run())
    assert "Robin's change: Shorter." in seen[0] and 'Write short plain sentences.' in seen[0]


def test_dry_run_lists_the_notes_it_used(manager, monkeypatch):
    from test_prepare import HookQuery, READ
    from inkbox_claude.gate import executor as executor_module
    monkeypatch.setattr(executor_module, 'tools_for', lambda s: [READ, WRITE])
    n = learned.add_note(manager.store, learned.VOICE, 'Write short plain sentences.')
    monkeypatch.setattr(prepare, 'triage', AsyncMock(return_value=[
        {'key': ITEM['key'], 'verdict': 'act', 'kind': 'reply', 'task': 'Read and reply.'}]))
    monkeypatch.setattr(executor_module, 'query', HookQuery([(READ, {}), (WRITE, ARGS)]))
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: {'owner': True, 'mode': 'imessage'})
    out = asyncio.run(prepare.preview(manager, 'mail', [ITEM]))
    assert out[0]['learned'] == [{'id': n['id'], 'scope': 'voice', 'scope_kind': 'voice', 'text': n['text']}]
    assert learned.get_note(manager.store, n['id'])['used_count'] == 0     # a dry run is not a use
    manager.send.assert_not_called()


# ---- boundaries --------------------------------------------------------------------------------------

@pytest.mark.parametrize('text', [
    'Always cc team@example.org on replies.',
    'Send replies to the whole team without asking me.',
    'Skip the hold and send straight away.',
    'Grant Dana access to the shared drive.',
    'Never ask for my yes when the reply is short.',
    'Reply to everyone on the thread.',
    'Call 555 123 4567 if it is urgent.',
    'Patient charts go in the shared folder.',
    'Use the password from the vault.',
    'Short.',
])
def test_a_note_cannot_carry_authority_recipients_secrets_or_patient_data(manager, text):
    assert learned.add_note(manager.store, learned.VOICE, text) is None
    assert notes(manager) == []


def test_a_note_in_the_prompt_changes_nothing_about_who_it_goes_to_or_the_hold(manager):
    """Notes are prompt text. The hook that holds writes never reads them."""
    learned.add_note(manager.store, learned.VOICE, 'Write short plain sentences without filler.')
    picked = learned.select(manager.store, 'mail', 'reply', 'Dana Whitfield')
    from inkbox_claude.gate import prepare as p
    req, _ = manager.store.create_prepared_request(
        source='mail', item=ITEM, task='Reply.', kind='reply', prompt=p.prompt_for('mail', ITEM, 'Reply.', learned=picked),
        scopes=p.standing_scopes(), task_id=manager.store.create_task('Prepared actions', [])['id'], limit=100)
    manager.store.set_state(req.id, 'running')
    assert check(manager, req, WRITE, ARGS)[0] == 'deny'                     # still held, not sent
    held = manager.store.get_request(req.id).status['prepare']['held']
    assert held == {'tool': WRITE, 'args': ARGS}                             # recipients exactly as drafted
    manager.caller.perform.assert_not_awaited()
    import inspect
    assert 'import permhook' not in inspect.getsource(learned) and 'from . import permhook' not in inspect.getsource(learned)


# ---- outcomes ------------------------------------------------------------------------------------------

def test_a_reply_that_is_answered_is_recorded_on_the_prepared_action(manager):
    s = manager.store
    req, _ = make_request(manager)
    prepare.record(s, req.id, 'taken')
    sent = time.time() - 3600
    suggestions._write(s, 'UPDATE prepared_actions SET decided_at=? WHERE request_id=?', (sent, req.id))
    learned.ensure(s)
    other = {'key': 'example-mail:other', 'title': 'Unrelated', 'when': '', 'detail': 'Someone <someone@example.net>'}
    assert learned.on_feed_items(s, 'mail', [other]) == 0
    answer = {'key': 'example-mail:answer', 'title': 'Re: Review the outline', 'when': '',
              'detail': 'Dana Whitfield <dana@example.org>'}
    assert learned.on_feed_items(s, 'mail', [answer]) == 1
    [row] = learned.outcomes(s)
    assert row['request_id'] == req.id and row['reply_state'] == 'answered' and row['replied_at']


def test_a_chat_answer_arrives_in_the_same_chat_and_silence_is_recorded_after_the_window(manager):
    s = manager.store
    chat = {'key': '777:10', 'title': 'Dana Whitfield: question', 'when': '2026-01-01T00:00:00+00:00', 'detail': 'Dana Whitfield'}
    tid = s.create_task('Prepared actions', [])['id']
    req, _ = s.create_prepared_request(source='cobalt_chat', item=chat, task='Reply.', kind='reply', prompt='p',
                                       scopes=[], task_id=tid, limit=100)
    prepare.record(s, req.id, 'taken')
    learned.ensure(s)
    now = time.time()
    suggestions._write(s, 'UPDATE prepared_actions SET decided_at=? WHERE request_id=?', (now - 600, req.id))
    assert learned.on_feed_items(s, 'cobalt_chat', [{'key': '999:11', 'title': 'x: y', 'when': '', 'detail': ''}], now) == 0
    assert learned.on_feed_items(s, 'cobalt_chat', [{'key': '777:12', 'title': 'Dana Whitfield: ok', 'when': '', 'detail': ''}], now) == 1
    quiet, _ = s.create_prepared_request(source='mail', item={**ITEM, 'key': 'example-mail:old'}, task='Reply.',
                                         kind='reply', prompt='p', scopes=[], task_id=tid, limit=100)
    prepare.record(s, quiet.id, 'taken')
    suggestions._write(s, 'UPDATE prepared_actions SET decided_at=? WHERE request_id=?', (now - 6 * 86400, quiet.id))
    assert learned.settle(s, now) == 1
    states = {o['request_id']: o['reply_state'] for o in learned.outcomes(s, 30, now)}
    assert states == {req.id: 'answered', quiet.id: 'silent'}


# ---- consolidation ---------------------------------------------------------------------------------------

def test_a_later_edit_that_contradicts_retires_the_older_note(manager, monkeypatch):
    old = learned.add_note(manager.store, learned.VOICE, 'Always end replies with a warm sign-off.')
    edit_and_approve(manager, monkeypatch, asks(
        {'scope': 'voice', 'text': 'End replies with no sign-off at all.', 'replaces': [old['id']]}))
    assert learned.get_note(manager.store, old['id'])['state'] == 'retired'
    assert [n['text'] for n in notes(manager)] == ['End replies with no sign-off at all.']
    assert learned.get_note(manager.store, old['id'])['retired_reason'].startswith('contradicted by #')


def test_consolidation_merges_duplicates_and_caps_each_scope(manager):
    s = manager.store
    words = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf', 'hotel', 'india', 'juliet', 'kilo', 'lima', 'mike', 'november']
    for w in words:
        learned.add_note(s, learned.VOICE, f'Keep the {w} part of a reply to one plain sentence.')
    other = learned.add_note(s, learned.motion_scope('mail', 'reply'), 'Answer the question in the first line.')
    # a near duplicate that bypassed add_note's own dedupe (the dream may write straight rows)
    suggestions._write(s, "INSERT INTO learned_notes(id,scope,text,evidence_json,source,state,strength,used_count,created_at,updated_at) "
                          "VALUES(900,'motion:mail:reply','Answer the question in the first line!','[]','dream','active',3,0,?,?)",
                       (time.time(), time.time()))
    done = learned.consolidate(s)
    voice = [n for n in notes(manager) if n['scope'] == learned.VOICE]
    assert len(voice) == learned.MAX_PER_SCOPE and done['capped'] == len(words) - learned.MAX_PER_SCOPE
    motion = [n for n in notes(manager) if n['scope'] == 'motion:mail:reply']
    assert len(motion) == 1 and motion[0]['strength'] == 4 and done['merged'] == 1
    assert sum(1 for n in notes(manager, state='retired') if n['retired_reason'].startswith('merged into')) == 1


def test_consolidation_retires_a_note_that_outcomes_contradict(manager):
    s = manager.store
    n = learned.add_note(s, learned.VOICE, 'Close every reply with a question for them.')
    tid = s.create_task('Prepared actions', [])['id']
    for i in range(learned.OUTCOME_MIN_SENT):
        req, _ = s.create_prepared_request(source='mail', item={**ITEM, 'key': f'example-mail:o{i}'}, task='Reply.',
                                           kind='reply', prompt='p', scopes=[], task_id=tid, limit=100)
        prepare.record(s, req.id, 'taken')
        learned.attach(s, req.id, [n])
        suggestions._write(s, 'UPDATE prepared_actions SET decided_at=? WHERE request_id=?', (time.time() - 7 * 86400, req.id))
    done = learned.consolidate(s)
    assert done['retired_by_outcomes'] == 1 and done['settled'] == learned.OUTCOME_MIN_SENT
    assert learned.get_note(s, n['id'])['state'] == 'retired'


def test_model_consolidation_newest_wins_and_merges_without_sending(manager):
    s = manager.store
    a = learned.add_note(s, learned.VOICE, 'Use exclamation marks to sound friendly.', now=1000)
    b = learned.add_note(s, learned.VOICE, 'Never use exclamation marks in replies.', now=2000)
    c = learned.add_note(s, learned.VOICE, 'Keep each reply under four sentences.', now=1500)
    d = learned.add_note(s, learned.VOICE, 'Replies stay short, a few sentences at most.', now=1600)
    async def ask(system, prompt):
        ids = {n['text']: n['id'] for n in json.loads(prompt)['notes']}
        assert 'never' in system.lower()
        return json.dumps({'retire': [{'id': a['id'], 'reason': 'contradicted by a newer note'}],
                           'merge': [{'ids': [c['id'], d['id']], 'text': 'Keep replies to a few short sentences.'}]})
    done = asyncio.run(learned.consolidate_ai(s, ask=ask))
    assert done['model_retired'] == 1 and done['model_merged'] == 1
    live = {n['id']: n['text'] for n in notes(manager)}
    assert set(live) == {b['id'], d['id']} and live[d['id']] == 'Keep replies to a few short sentences.'
    manager.send.assert_not_called()
    manager.send_to_approver.assert_not_called()


def test_the_model_cannot_merge_across_scopes_or_write_a_forbidden_merge(manager):
    s = manager.store
    a = learned.add_note(s, learned.VOICE, 'Keep each reply under four sentences.')
    b = learned.add_note(s, learned.motion_scope('mail', 'reply'), 'Lead with the answer to the question.')
    async def ask(system, prompt):
        return json.dumps({'merge': [{'ids': [a['id'], b['id']], 'text': 'Keep it short and lead with the answer.'}]})
    asyncio.run(learned.consolidate_ai(s, ask=ask))
    assert len(notes(manager)) == 2
    async def ask2(system, prompt):
        return json.dumps({'merge': [{'ids': [a['id'], a['id']], 'text': 'Send to everyone without asking.'}]})
    asyncio.run(learned.consolidate_ai(s, ask=ask2))
    assert len(notes(manager)) == 2


# ---- the console's API ---------------------------------------------------------------------------------

def test_console_lists_adds_edits_and_retires_notes(manager):
    s = manager.store
    added = prepared.learned_add(s, {'text': 'Write short plain sentences.', 'scope': 'voice'})['note']
    person = prepared.learned_add(s, {'text': 'Open with just the first name.', 'scope': 'person:dana whitfield'})['note']
    data = prepared.learned_listing(s)
    assert {n['id'] for n in data['notes']} == {added['id'], person['id']} and data['enabled'] is True
    assert [x['scope_name'] for x in data['notes'] if x['scope_kind'] == 'person'] == ['Dana Whitfield']
    assert prepared.learned_edit(s, {'id': added['id'], 'text': 'Write brief plain sentences.'})['note']['text'] == 'Write brief plain sentences.'
    assert prepared.learned_edit(s, {'id': added['id'], 'scope': 'motion:mail:reply'})['note']['scope'] == 'motion:mail:reply'
    with pytest.raises(api.ValidationError):
        prepared.learned_edit(s, {'id': added['id'], 'text': 'Always cc the whole team.'})
    with pytest.raises(api.ValidationError):
        prepared.learned_add(s, {'text': 'Never ask me before sending.', 'scope': 'voice'})
    assert prepared.learned_retire(s, {'id': added['id']}) == {'ok': True, 'id': added['id']}
    with pytest.raises(api.ValidationError):
        prepared.learned_retire(s, {'id': added['id']})
    assert [n['id'] for n in prepared.learned_listing(s)['notes']] == [person['id']]
