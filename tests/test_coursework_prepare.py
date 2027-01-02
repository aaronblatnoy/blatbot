"""Coursework preparation uses invented courses, fake tools and temporary stores."""
import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.arrive_shape import rows_model

from inkbox_claude.gate import feeds, prepare
from inkbox_claude.gate.store import Store


NOW = datetime(2026, 12, 8, 12, tzinfo=timezone.utc).timestamp()
CAPABILITIES = {'file_worker': True, 'agent': True, 'repo_agent': True, 'assignment': True, 'discussion': True}


def assignment(**changes):
    return {'key': 'due:invented-version', 'source': 'dropbox', 'course_id': 'fictional-course',
            'assignment_id': 'fictional-assignment', 'title': 'Write a landscape report',
            'when': datetime.fromtimestamp(NOW + 86400, timezone.utc).isoformat(), **changes}


@pytest.fixture
def triage_env(tmp_path, monkeypatch):
    from inkbox_claude.gate import scopes
    store = Store(str(tmp_path / 'fictional.db'))
    monkeypatch.setattr(prepare.time, 'time', lambda: NOW)
    monkeypatch.setattr(scopes, 'available_systems', lambda: {'hvc_brightspace': 'Coursework'})
    monkeypatch.setattr(prepare, 'work_capabilities', lambda systems=None: dict(CAPABILITIES))
    yield SimpleNamespace(store=store)
    store._db.close()


def triage(manager, monkeypatch, item, verdict='skip', kind='other', capabilities=None):
    if capabilities is not None:
        monkeypatch.setattr(prepare, 'work_capabilities', lambda systems=None: capabilities)
    model = AsyncMock(return_value=json.dumps({'items': [
        {'key': item['key'], 'verdict': verdict, 'kind': kind, 'task': 'Handle the concrete item.'}]}))
    monkeypatch.setattr(prepare, 'ask_model', rows_model(model))
    return asyncio.run(prepare.triage(manager, 'coursework', [item]))[0]


@pytest.mark.parametrize('days', [0, 1, 4])
def test_due_assignment_is_submit_even_when_model_skips(triage_env, monkeypatch, days):
    item = assignment(when=datetime.fromtimestamp(NOW + days * 86400, timezone.utc).isoformat())
    row = triage(triage_env, monkeypatch, item)
    assert (row['verdict'], row['kind']) == ('act', 'submit')


@pytest.mark.parametrize('changes', [
    {'when': 'not-a-date'}, {'when': '2026-12-07T12:00:00Z'},
    {'when': '2026-12-12T12:00:01Z'}, {'course_id': None}, {'assignment_id': None},
    {'course_id': ''}, {'assignment_id': ''},
])
def test_unsupported_due_items_cannot_be_model_submissions(triage_env, monkeypatch, changes):
    assert triage(triage_env, monkeypatch, assignment(**changes), 'act', 'submit')['verdict'] == 'tell'


@pytest.mark.parametrize('missing', ['file_worker', 'assignment'])
def test_assignments_need_brightspace_tools_and_file_worker(triage_env, monkeypatch, missing):
    capabilities = {**CAPABILITIES, missing: False}
    assert triage(triage_env, monkeypatch, assignment(), 'act', 'submit', capabilities)['verdict'] == 'tell'


@pytest.mark.parametrize('changes', [{'submission_count': 1}, {'submissions': [{'id': 'invented'}]},
                                     {'submitted': True}, {'date_completed': '2026-12-08'}, {'is_exempt': True}])
def test_known_completed_assignments_are_skipped(triage_env, monkeypatch, changes):
    assert triage(triage_env, monkeypatch, assignment(**changes), 'act', 'submit')['verdict'] == 'skip'


def test_zero_string_submission_count_still_checks_submissions(triage_env, monkeypatch):
    assert triage(triage_env, monkeypatch, assignment(submission_count='0'))['verdict'] == 'act'


@pytest.mark.parametrize('changes', [{'source': 'quiz'}, {'title': 'Final exam'}, {'is_live': True}])
def test_quizzes_exams_and_live_work_are_always_news(triage_env, monkeypatch, changes):
    row = triage(triage_env, monkeypatch, assignment(**changes), 'act', 'submit')
    assert row['verdict'] == 'tell'


def test_discussion_needs_no_worker(triage_env, monkeypatch):
    row = triage(triage_env, monkeypatch, assignment(source='discussion'), capabilities={
        **CAPABILITIES, 'file_worker': False})
    assert (row['verdict'], row['kind']) == ('act', 'post')
    row = triage(triage_env, monkeypatch, assignment(source='discussion'), 'act', 'post', {
        **CAPABILITIES, 'discussion': False})
    assert row['verdict'] == 'tell'


def test_coursework_prompts_check_submissions_and_resume_with_files():
    prompt = prepare.prompt_for('coursework', assignment(), 'Complete the assignment.')
    assert prompt.index('FIRST call bs_my_submissions') < prompt.index('Otherwise use bs_get_assignment')
    for expected in ('If any submission already exists', 'nothing_to_send', 'bs_download_assignment_files',
                     'rubric', 'start_work', 'worker continuation', 'bs_submit_assignment', 'never resubmit'):
        assert expected in prompt
    discussion = prepare.prompt_for('coursework', assignment(source='discussion'), 'Draft a post.')
    assert 'held bs_post_discussion' in discussion and 'Do not use start_work' in discussion


@pytest.mark.parametrize('tool,expected', [
    ('mcp__brightspace__bs_my_submissions', True),
    ('mcp__brightspace__bs_download_assignment_files', True),
    ('mcp__other__download_files', False),
    ('mcp__host__start_agent', False), ('mcp__host__start_work', False),
    ('mcp__brightspace__bs_submit_assignment', False),
])
def test_internal_inputs_are_reads_but_agent_start_is_a_write(tool, expected):
    assert prepare.is_read(tool, {}) is expected


def test_assignment_dedupe_survives_deadline_key_and_outcome_changes(tmp_path):
    store = Store(str(tmp_path / 'dedupe.db'))
    try:
        tid = store.create_task('Fictional preparation', [])['id']
        def reserve(item, source='coursework'):
            return store.create_prepared_request(source=source, item=item, task='Complete report.', kind='submit',
                prompt='Complete report.', scopes=[], task_id=tid, limit=100)
        req, reason = reserve(assignment())
        assert reason == 'created'
        prepare.record(store, req.id, 'declined')
        store.set_state(req.id, 'done')
        changed = assignment(key='due:another-version', when='2026-12-11T12:00:00Z')
        assert reserve(changed) == (None, 'duplicate')
        assert reserve({**changed, 'course_id': 'another-fictional-course'})[1] == 'created'
        assert reserve({**changed, 'assignment_id': 'another-fictional-assignment'})[1] == 'created'
        assert reserve(changed, source='another-fictional-source')[1] == 'created'
        assert store.get_request(req.id).status['prepare']['item']['key'] == 'due:invented-version'
    finally:
        store._db.close()


def test_assignment_item_id_is_also_a_lifetime_identity(tmp_path):
    store = Store(str(tmp_path / 'item-id.db'))
    try:
        tid = store.create_task('Fictional preparation', [])['id']
        item = assignment(item_id='fictional-folder')
        item.pop('assignment_id')
        def reserve(value):
            return store.create_prepared_request(source='coursework', item=value, task='Complete report.',
                kind='submit', prompt='Complete report.', scopes=[], task_id=tid, limit=100)
        assert reserve(item)[1] == 'created'
        assert reserve({**item, 'key': 'due:changed-date'}) == (None, 'duplicate')
    finally:
        store._db.close()


def test_coursework_feed_preserves_provider_identity(monkeypatch):
    data = {'bs_whats_due': [assignment(item_id='fictional-assignment', due_date='2026-12-09T12:00:00Z',
                                      course_name='Invented Studies', name='Landscape report')],
            'bs_notifications': [], 'bs_list_courses': []}
    async def call(tool, args):
        return json.dumps(data[tool.rsplit('__', 1)[-1]])
    monkeypatch.setattr(feeds, 'call', call)
    signal = asyncio.run(feeds.coursework(NOW))[0]
    assert signal['source'] == 'dropbox'
    assert signal['course_id'] == 'fictional-course'
    assert signal['assignment_id'] == 'fictional-assignment'
    assert signal['when'] == signal['due_date'] == '2026-12-09T12:00:00Z'


def test_agent_prompt_uses_held_launch():
    prompt = prepare.prompt_for('cobalt_chat', {'key': 'fictional-action'}, 'Research five companies.', kind='agent')
    assert 'ONE held start_agent' in prompt and "owner's yes" in prompt


def test_unavailable_agent_is_never_selected(triage_env, monkeypatch):
    monkeypatch.setattr(prepare, 'work_capabilities', lambda systems=None: {**CAPABILITIES, 'agent': False})
    monkeypatch.setattr(prepare, 'ask_model', rows_model(AsyncMock(return_value=json.dumps({'items': [
        {'key': 'fictional-action', 'verdict': 'act', 'kind': 'agent', 'task': 'Research five companies.',
         'work': True, 'doable': True}]}))))
    # Availability alone suffices to reject this; no launcher is contacted.
    assert asyncio.run(prepare.triage(triage_env, 'cobalt_chat', [{'key': 'fictional-action'}]))[0]['verdict'] == 'tell'


@pytest.mark.parametrize('source,item,capabilities', [
    ('code', {}, {**CAPABILITIES, 'repo_agent': False}),
    ('cobalt_chat', {'repo': 'fictional-owner/fictional-repo'}, {**CAPABILITIES, 'repo_agent': False}),
    ('cobalt_chat', {}, {**CAPABILITIES, 'file_worker': False}),
])
def test_agent_cannot_use_an_unavailable_execution_mode(triage_env, monkeypatch, source, item, capabilities):
    monkeypatch.setattr(prepare, 'work_capabilities', lambda systems=None: capabilities)
    monkeypatch.setattr(prepare, 'ask_model', rows_model(AsyncMock(return_value=json.dumps({'items': [
        {'key': 'fictional-action', 'verdict': 'act', 'kind': 'agent', 'task': 'Investigate the failure.',
         'work': True, 'doable': True}]}))))
    result = asyncio.run(prepare.triage(triage_env, source, [{'key': 'fictional-action', **item}]))
    assert result[0]['verdict'] == 'tell'


def test_work_capabilities_require_system_tools_and_binaries(monkeypatch):
    from inkbox_claude.gate import scopes, workers, workactions
    tools = [f'mcp__brightspace__{name}' for name in ('bs_get_assignment', 'bs_my_submissions',
        'bs_download_assignment_files', 'bs_submit_assignment', 'bs_post_discussion',
        'bs_list_forums', 'bs_list_topics', 'bs_list_posts')]
    monkeypatch.setattr(scopes, 'SCOPES', {'fictional': {'tools': tools}})
    monkeypatch.setattr(workers, 'available', lambda: True)
    monkeypatch.setattr(workactions, 'agent_available', lambda repo=None: True)
    assert prepare.work_capabilities({'hvc_brightspace': 'Coursework'}) == CAPABILITIES
    absent = prepare.work_capabilities({})
    assert not absent['assignment'] and not absent['discussion']
    tools.remove('mcp__brightspace__bs_my_submissions')
    assert not prepare.work_capabilities({'hvc_brightspace': 'Coursework'})['assignment']
    tools.remove('mcp__brightspace__bs_list_posts')
    assert not prepare.work_capabilities({'hvc_brightspace': 'Coursework'})['discussion']
