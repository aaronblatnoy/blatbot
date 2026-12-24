"""Coursework done first (gate/schoolwork.py, gate/readycard.py, gate/arrive.py).

The owner, 2026-12-17: the learning system "is another thing we need to be looking at for suggested. for assignments
the obvious action is to do the assignment and to ask me to submit. and with all of these suggestions, the
workproduct needs to be attached, so in case of emails the content of the draft, or in the context of homework, the
assignment itself. for exams something you could do is create a study plan for me." And: all of it private.

So: an assignment, a quiz or an exam not handed in is always passed on as suggested; an assignment is done first and
arrives as one card with the finished file attached and Submit as the write he approves; an exam gets a study plan,
attached; every ready card and result card carries its work product. A fake course site, fake file work and a fake
quiz page stand in for the real ones; nothing is read from or sent to a real course site. Courses, assignments and
people are made up."""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import instance, telegram
from inkbox_claude.gate import (arrive, askcard, feeds, prepare, readycard, replydraft, schoolwork, settings,
                                suggestions as sg)
from tests import test_ready_card as RC
from tests.test_arrive import _world  # noqa: F401
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_draft_button import held_reply  # noqa: F401
from tests.test_prepare import check, manager  # noqa: F401
from tests.test_referent import owner  # noqa: F401

COURSE = 'Widgets 101'
SUBMIT = 'mcp__brightspace__bs_submit_assignment'
READY_A = {'header': 'Memo 2 for Widgets 101 is ready to submit', 'source': 'Widgets 101 · due Friday',
           'plan': ['Read the directions and the four-part rubric for Memo 2',
                    'Covered thesis, evidence, structure and citations as the rubric asks',
                    'Wrote Memo 2.pdf in 3 pages'],
           'options': ['submit']}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace('+00:00', 'Z')


def assignment_item(now: float, hours: float = 50, **extra) -> dict:
    at = iso(now + hours * 3600)
    return {'key': f'due:a{hours}', 'title': 'Memo 2', 'when': at, 'detail': COURSE, 'course_id': 9101,
            'source': 'assignment', 'item_id': 7701, 'assignment_id': 7701, 'course_name': COURSE, 'due_date': at,
            **extra}


def exam_item(now: float, days: float = 8, **extra) -> dict:
    at = iso(now + days * 86400)
    return {'key': f'due:e{days}', 'title': 'Midterm Exam', 'when': at, 'detail': COURSE, 'course_id': 9101,
            'source': 'quiz', 'item_id': 5601, 'course_name': COURSE, 'due_date': at, **extra}


def pdf(path, pages: int = 2) -> str:
    from pypdf import PdfWriter
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=612, height=792)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'wb') as fh:
        w.write(fh)
    return str(path)


class Page:
    """The quiz page driver: records every operation; an exam must never reach it."""

    def __init__(self):
        self.ops = []

    async def __call__(self, req):
        self.ops.append(req['op'])
        return {'ok': False, 'error': 'no page in tests'}


def school_env(m, monkeypatch, tmp_path, *, caps=None):
    monkeypatch.setenv('SCHOOL_ROUTINE', '1')
    for name in ('SCHOOL_ASSIGNMENTS', 'SCHOOL_EXAM_PLANS', 'SCHOOL_EXAM_PLAN_DAYS'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('BLATBOT_GENERATED_DIR', str(tmp_path / 'generated'))
    page = Page()
    monkeypatch.setattr(schoolwork, 'RUNNER', page)
    monkeypatch.setattr(schoolwork, 'capabilities',
                        lambda: dict(caps if caps is not None else {'assignment': True, 'file_worker': True}))
    site = {'entities': [{'submissions': []}], 'calls': []}

    async def call(tool, args):
        site['calls'].append((tool, dict(args)))
        return json.dumps({'ok': True, 'data': {'entities': site['entities']}})
    monkeypatch.setattr(feeds, 'call', call)
    m.execute = AsyncMock()
    monkeypatch.setattr(prepare, 'check', AsyncMock(return_value={'ok': True, 'why': 'it submits the file'}))
    settings.invalidate()
    return SimpleNamespace(page=page, site=site)


async def _poll(m, items, now):
    await schoolwork.on_poll(m, 'coursework', items, now)
    for _ in range(200):
        if not schoolwork._TASKS:
            break
        await asyncio.sleep(0.01)
    await feeds.tell_due_soon(m, 'coursework', items, now)


def poll(m, items, now):
    asyncio.run(_poll(m, items, now))


def prepared_rows(m, like='%'):
    return sg._rows(m.store, 'SELECT request_id, item_key FROM prepared_actions WHERE item_key LIKE ? '
                             'ORDER BY request_id', (like,))


def told(m):
    return [c.args[0] for c in m.send_to_approver.call_args_list if str(c.args[0]).startswith('Due soon')]


def run_assignment(m, req, files, *, ready=READY_A):
    """The prepared run, as the executor would make it: its card's fields (state_why), then the one held
    submission of the finished file; then the run ends."""
    m.store.set_state(req.id, 'running')
    assert m.store.note_prepared_why(req.id, 'Memo 2 answers the prompt and the rubric.', ready=ready)
    args = {'course': '9101', 'assignment': '7701', 'file_paths': list(files), 'confirm': True}
    assert check(m, req, SUBMIT, args)[0] == 'deny'
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {'ok': True}))
    return args


def carded_assignment(m, env, tmp_path, *, hours=50, pages=2):
    now = time.time()
    item = assignment_item(now, hours)
    poll(m, [item], now)
    req = m.store.get_request(prepared_rows(m, 'assignment:%')[0]['request_id'])
    memo = pdf(tmp_path / 'out' / 'Memo 2.pdf', pages)
    args = run_assignment(m, req, [memo])
    return item, m.store.get_request(req.id), memo, args


def labels(m, req):
    shown, markup, opened, _ = askcard.render_card('', req.id, 'telegram', req=req, manager=m)
    return telegram.visible(shown), [[b['text'] for b in row] for row in markup or []], opened


# ---------------------------------------------------------------------------------------------
# 1. routing: coursework is always passed on as suggested, by rule
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('item', [assignment_item(time.time()), exam_item(time.time()),
                                  {**assignment_item(time.time()), 'source': 'quiz', 'title': 'Practice Set 3'}])
def test_an_assignment_quiz_or_exam_not_handed_in_is_suggested_by_rule(item):
    jev = AsyncMock(side_effect=AssertionError('the judgment is never asked'))
    out = asyncio.run(arrive.route_item({'source': 'coursework', 'subject': item['title']}, jev=jev,
                                        source='coursework', item=item))
    assert out['route'] == 'suggested' and out['by'] == 'rule' and out['why'] == 'coursework'
    jev.assert_not_awaited()


@pytest.mark.parametrize('change', [{'submitted': True}, {'submission_count': 1}, {'date_completed': '2026-12-01'}])
def test_coursework_already_handed_in_is_not_routed_by_the_rule(change, monkeypatch):
    monkeypatch.setenv('ARRIVE_JEV', '1')
    monkeypatch.setenv('TYPESAFE_API_KEY', 'test-key')
    settings.invalidate()
    item = {**assignment_item(time.time()), **change}
    out = asyncio.run(arrive.route_item({'source': 'coursework', 'subject': 'Memo 2'}, jev=AsyncMock(return_value=0.01),
                                        source='coursework', item=item))
    assert out['by'] != 'rule'
    # The same rule never reaches a notice, nor an item from another source.
    assert not schoolwork.routed_by_rule('coursework', {'key': 'notice:1', 'title': 'Grades are posted'})
    assert not schoolwork.routed_by_rule('mail', assignment_item(time.time()))
    settings.invalidate()


def test_the_coursework_source_is_said_in_one_place():
    assert schoolwork.is_coursework_source('coursework') and not schoolwork.is_coursework_source('meetings')
    import inspect
    for fn in (prepare.safeguard, prepare.prompt_for, feeds.tell_due_soon, schoolwork.on_poll):
        assert 'is_coursework_source' in inspect.getsource(fn)


def test_coursework_the_routine_does_is_left_to_it_by_the_decision(manager, monkeypatch, tmp_path):
    school_env(manager, monkeypatch, tmp_path)
    sg._ensure(manager.store)
    monkeypatch.setattr(prepare, 'work_capabilities', lambda systems=None: {
        'file_worker': True, 'agent': False, 'repo_agent': False, 'assignment': True, 'discussion': False})
    monkeypatch.setattr('inkbox_claude.gate.goalbeat.triage_goals', lambda store: [])
    item = assignment_item(time.time())
    from tests.arrive_shape import Model, answer, decision
    offer = {'kind': 'work', 'title': 'Do Memo 2', 'text': 'Write Memo 2', 'task': 'Write Memo 2', 'why': 'due'}
    model = Model(answer([decision(item['key'], 'card', prepare=True, kind='submit', task='Write Memo 2',
                                   offer=offer)]))

    async def body(source, it):
        return ''
    d, = asyncio.run(arrive.decide(manager, 'coursework', [item], model=model, content=body))
    assert d['outcome'] == 'nothing' and d['why'] == arrive.SCHOOL_WHY and d['verdict']['verdict'] == 'skip'


# ---------------------------------------------------------------------------------------------
# 2. an assignment is done first: one claimed row, one prepared run, never twice
# ---------------------------------------------------------------------------------------------

def test_an_assignment_entering_the_window_is_prepared_once(manager, monkeypatch, tmp_path):
    env = school_env(manager, monkeypatch, tmp_path)
    now = time.time()
    far = assignment_item(now, hours=6 * 24)
    poll(manager, [far], now)
    assert prepared_rows(manager) == [] and schoolwork.row(manager.store, schoolwork.ident(far)) is None
    item = assignment_item(now, hours=50)
    poll(manager, [item], now)
    rows = prepared_rows(manager)
    assert [r['item_key'] for r in rows] == [schoolwork.assignment_key(item)]
    req = manager.store.get_request(rows[0]['request_id'])
    p = req.status['prepare']
    assert p['schoolwork']['kind'] == schoolwork.ASSIGNMENT and p['schoolwork']['key'] == schoolwork.ident(item)
    assert p['arrive']['offer'] is None and p['kind'] == 'submit'
    # Read by code first: no submission on record. Then one run, whose instructions are the assignment workflow,
    # the ready card's, and his own rules (from the made-up private values).
    assert env.site['calls'] == [('mcp__brightspace__bs_my_submissions', {'course': '9101', 'assignment': '7701'})]
    manager.execute.assert_awaited_once()
    for words in ('bs_my_submissions', 'start_work', 'rubric', 'he gets ONE card', '"submit"',
                  'Write in the first person and keep to the page limit', 'Not prepared:'):
        assert words in req.prompt
    row = schoolwork.row(manager.store, schoolwork.ident(item))
    assert row['state'] == schoolwork.PREPARING and row['request_id'] == req.id
    # The next poll, and a restart (the routine's task list gone), start nothing more.
    poll(manager, [item], now + 600)
    schoolwork._TASKS.clear()
    poll(manager, [item], now + 1200)
    assert len(prepared_rows(manager)) == 1 and manager.execute.await_count == 1
    assert told(manager) == []                      # being prepared: the 36-hour notice stays quiet


def test_an_assignment_already_submitted_on_the_site_is_dropped(manager, monkeypatch, tmp_path):
    env = school_env(manager, monkeypatch, tmp_path)
    env.site['entities'] = [{'submissions': [{'submission_id': 1}]}]
    now = time.time()
    item = assignment_item(now, hours=20)
    poll(manager, [item], now)
    assert prepared_rows(manager) == [] and told(manager) == []
    assert schoolwork.row(manager.store, schoolwork.ident(item))['state'] == schoolwork.DONE


@pytest.mark.parametrize('change, caps, why', [
    ({'title': 'Group Memo 2'}, None, 'It is group work, an exam, or needs you in person or in class.'),
    ({}, {'assignment': True, 'file_worker': False}, 'The file worker that makes the finished file is not available.'),
    ({}, {'assignment': False, 'file_worker': True}, "The learning system's assignment tools are not connected here."),
])
def test_an_assignment_that_cannot_be_prepared_gets_the_notice_with_why(manager, monkeypatch, tmp_path, change, caps,
                                                                         why):
    school_env(manager, monkeypatch, tmp_path, caps=caps)
    now = time.time()
    item = assignment_item(now, hours=20, **change)
    poll(manager, [item], now)
    assert prepared_rows(manager) == []
    manager.execute.assert_not_awaited()
    out = told(manager)
    assert len(out) == 1 and out[0].endswith('Not prepared by me: ' + why)
    poll(manager, [item], now + 600)
    assert len(told(manager)) == 1                  # once


def test_a_run_that_stops_without_the_submission_is_told_with_its_reason(manager, monkeypatch, tmp_path):
    school_env(manager, monkeypatch, tmp_path)
    now = time.time()
    item = assignment_item(now, hours=20)
    poll(manager, [item], now)
    req = manager.store.get_request(prepared_rows(manager)[0]['request_id'])
    manager.store.set_state(req.id, 'running')
    asyncio.run(prepare.finish(manager, manager.store.get_request(req.id),
                               {'ok': True, 'raw': 'Read the course site.\nNot prepared: no directions on the site.'}))
    out = told(manager)
    assert len(out) == 1 and out[0].endswith('Not prepared by me: No directions on the site.')
    row = schoolwork.row(manager.store, schoolwork.ident(item))
    assert row['state'] == schoolwork.FAILED
    assert not [c for c in manager.send_to_approver.call_args_list if c.kwargs.get('ask')]   # no card


# ---------------------------------------------------------------------------------------------
# 3. its one card: the finished file attached, Submit, Edit, Skip
# ---------------------------------------------------------------------------------------------

def test_the_assignment_card_attaches_the_file_and_offers_submit(manager, monkeypatch, tmp_path):
    env = school_env(manager, monkeypatch, tmp_path)
    item, req, memo, _ = carded_assignment(manager, env, tmp_path)
    assert req.state == 'pending'
    call = manager.send_to_approver.call_args
    assert call.kwargs['ask'] == req.id and call.kwargs['files'] == [memo]      # the card and its file, one send
    shown, rows, _ = labels(manager, req)
    assert rows == [['Submit', 'Edit', 'Skip']]                                    # one row of buttons, on the card
    lines = shown.split('\n')
    assert lines[0] == 'Suggested task: Submit Memo 2 for Widgets 101'
    when = askcard.when_text(schoolwork.due_at(item))
    # A suggested task (gate/cardspec.py): the assignment under its own header lines, then what I would submit and
    # where, the file by name with its page count read from the file; the steps stay in the record.
    order = [shown.index(x) for x in (lines[0], f'↩ {COURSE} · due {when}', 'I would submit', 'On: ',
                                      'File: Memo 2.pdf (2 pages)', 'Could not be shown: the original')]
    assert order == sorted(order) and '1. Read the directions' not in shown and '📎' not in shown
    assert readycard.fields(req)['plan'][0] == 'Read the directions and the four-part rubric for Memo 2'

    assert '3 pages' not in shown and '/out/' not in shown                       # the page count is read from the file
    row = schoolwork.row(manager.store, schoolwork.ident(item))
    assert row['state'] == schoolwork.CARDED and row['request_id'] == req.id
    assert readycard.options_for(req) == ['submit']
    poll(manager, [assignment_item(time.time(), hours=20)], time.time())
    assert told(manager) == []                      # a card is out: never also the 36-hour notice


def test_a_missing_file_never_goes_out_on_a_card(manager, monkeypatch, tmp_path):
    school_env(manager, monkeypatch, tmp_path)
    now = time.time()
    item = assignment_item(now, hours=20)
    poll(manager, [item], now)
    req = manager.store.get_request(prepared_rows(manager)[0]['request_id'])
    empty = tmp_path / 'out' / 'Memo 2.pdf'
    empty.parent.mkdir(parents=True)
    empty.write_bytes(b'')
    run_assignment(manager, req, [str(empty)])
    assert not [c for c in manager.send_to_approver.call_args_list if c.kwargs.get('ask')]
    assert manager.store.get_request(req.id).state == 'done'
    assert sg._rows(manager.store, 'SELECT outcome FROM prepared_actions WHERE request_id=?',
                    (req.id,))[0]['outcome'] == 'dropped'
    row = schoolwork.row(manager.store, schoolwork.ident(item))
    assert row['state'] == schoolwork.FAILED and 'missing' in row['detail']['reason']
    out = told(manager)
    assert len(out) == 1 and 'Not prepared by me: Its file was missing, empty or unreadable.' in out[0]


# ---------------------------------------------------------------------------------------------
# 4. Submit by code, once, after its checks; Edit; Skip
# ---------------------------------------------------------------------------------------------

def submit(m, req):
    async def go():
        assert m.store.claim_confirmation(req.id)
        await m.perform_confirmed(m.store.get_request(req.id))
    m.card_outcome = AsyncMock()
    m.family_moved = AsyncMock()
    asyncio.run(go())
    return m.store.get_request(req.id)


def test_submit_carries_out_the_stored_call_once_and_reads_it_back(manager, monkeypatch, tmp_path):
    env = school_env(manager, monkeypatch, tmp_path)
    item, req, memo, args = carded_assignment(manager, env, tmp_path)
    env.site['entities'] = [{'submissions': [{'submission_id': 90001}]}]
    env.site['calls'].clear()
    done = submit(manager, req)
    manager.caller.perform.assert_awaited_once_with(SUBMIT, args)                 # exactly the held call
    assert done.state == 'done'
    assert env.site['calls'] == [('mcp__brightspace__bs_my_submissions', {'course': '9101', 'assignment': '7701'})]
    manager.card_outcome.assert_any_await(req.id, f'Submitted to {COURSE}.')
    assert schoolwork.row(manager.store, schoolwork.ident(item))['state'] == schoolwork.SUBMITTED


def test_a_submission_that_cannot_be_read_back_says_so_and_is_never_retried(manager, monkeypatch, tmp_path):
    env = school_env(manager, monkeypatch, tmp_path)
    item, req, memo, args = carded_assignment(manager, env, tmp_path)
    env.site['entities'] = [{'submissions': []}]
    submit(manager, req)
    assert manager.caller.perform.await_count == 1
    said = [c.args[1] for c in manager.card_outcome.await_args_list]
    assert any('could not be confirmed' in s for s in said)


@pytest.mark.parametrize('spoil', ['deadline', 'file'])
def test_submit_checks_the_deadline_and_the_file_first(manager, monkeypatch, tmp_path, spoil):
    env = school_env(manager, monkeypatch, tmp_path)
    item, req, memo, args = carded_assignment(manager, env, tmp_path)
    if spoil == 'deadline':
        status = dict(req.status)
        status['school'] = {**status['school'], 'due_at': time.time() - 60}
        manager.store.set_state(req.id, 'pending', status=status)
    else:
        pdf(tmp_path / 'out' / 'Memo 2.pdf', 5)                                   # not the file the card showed
    done = submit(manager, manager.store.get_request(req.id))
    manager.caller.perform.assert_not_awaited()                     # nothing was submitted
    assert done.state == 'failed'
    manager.card_outcome.assert_any_await(req.id, 'Not submitted.')
    said = ' '.join(c.args[0] for c in manager.send_to_approver.call_args_list[-1:])
    assert ('deadline' in said) if spoil == 'deadline' else ('not the one the card showed' in said)


def test_edit_revises_the_file_and_the_card_comes_again_with_the_same_buttons(manager, monkeypatch, tmp_path):
    env = school_env(manager, monkeypatch, tmp_path)
    item, req, memo, args = carded_assignment(manager, env, tmp_path)
    p = dict(req.status['prepare'])
    p['work'] = {'id': 'w-1', 'files': [memo], 'continued': True}
    manager.store.set_state(req.id, 'pending', status={**req.status, 'prepare': p})
    revised = []
    monkeypatch.setattr('inkbox_claude.gate.workactions.revise_work',
                        AsyncMock(side_effect=lambda mgr, r, note: revised.append(note)))
    manager.card_outcome = AsyncMock()
    out = asyncio.run(manager.decide_request(req.id, 'edit', note='Make the thesis one sentence.'))
    assert out['ok'] and revised == ['Make the thesis one sentence.']
    fresh = manager.store.get_request(req.id)
    assert 'he gets ONE card' in fresh.prompt and 'Write in the first person' in fresh.prompt
    # The revised file comes back (its file work made it) and is held again: the same card, the new file, the same
    # buttons.
    second = pdf(tmp_path / 'out2' / 'Memo 2.pdf', 3)
    p = dict(fresh.status['prepare'])
    p['work'] = {'id': 'w-2', 'files': [second], 'continued': True}
    manager.store.set_state(req.id, 'approved', status={**fresh.status, 'prepare': p})
    run_assignment(manager, manager.store.get_request(req.id), [second])
    again = manager.store.get_request(req.id)
    assert manager.send_to_approver.call_args.kwargs['files'] == [second]
    shown, rows, _ = labels(manager, again)
    assert rows == [['Submit', 'Edit', 'Skip']] and 'File: Memo 2.pdf (3 pages)' in shown
    manager.caller.perform.assert_not_awaited()


def test_skip_submits_nothing(held_reply, monkeypatch, tmp_path):
    m = held_reply
    env = school_env(m, monkeypatch, tmp_path)
    item, req, memo, args = carded_assignment(m, env, tmp_path)
    text = askcard.render_card('', req.id, 'telegram', req=req, manager=m)[0]
    deliver_card(m, req.id, text)
    out = asyncio.run(askcard.tap(m, tap_of(req.id, 'no', text=text)))
    assert out['result'] == 'rejected'
    m.caller.perform.assert_not_awaited()
    assert m.store.get_request(req.id).state == 'rejected'


# ---------------------------------------------------------------------------------------------
# 5. an exam: never opened; a study plan, attached
# ---------------------------------------------------------------------------------------------

def plan_req(m):
    return m.store.get_request(prepared_rows(m, 'exam-plan:%')[-1]['request_id'])


def finish_plan(m, req, files, result=None):
    """The plan run: its file work done (the file), then its result declared with deliver_result; the run ends."""
    p = dict(req.status['prepare'])
    p['work'] = {'id': 'w-plan', 'files': list(files), 'continued': True}
    m.store.set_state(req.id, 'running', status={**req.status, 'prepare': p})
    assert m.store.note_prepared_result(req.id, result or {
        'header': 'Study plan for the midterm is ready', 'source': 'Widgets 101 · exam',
        'plan': ["Read the midterm announcement and the syllabus's topic list",
                 'Read your results on Practice Sets 1 to 3 and the quiz feedback'],
        'result': 'Eight days, gears first; the last evening is one timed practice set.'})
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {'ok': True}))
    return m.store.get_request(req.id)


def test_an_exam_gets_one_study_plan_run_and_is_never_opened(manager, monkeypatch, tmp_path):
    env = school_env(manager, monkeypatch, tmp_path)
    now = time.time()
    poll(manager, [exam_item(now, days=12)], now)                      # past SCHOOL_EXAM_PLAN_DAYS (10)
    assert prepared_rows(manager) == []
    exam = exam_item(now, days=8)
    poll(manager, [exam], now)
    req = plan_req(manager)
    p = req.status['prepare']
    assert p['schoolwork']['kind'] == schoolwork.PLAN and p['result_only'] is True and p['kind'] == 'other'
    for words in ('Never open, start or attempt it', 'day-by-day schedule', 'kinds of problems', 'deliver_result',
                  'Put the hardest topic first'):
        assert words in req.prompt
    assert 'bs_submit_assignment' not in req.prompt
    assert env.page.ops == []                                           # its quiz page is never opened
    manager.execute.assert_awaited_once()
    poll(manager, [exam], now + 600)
    schoolwork._TASKS.clear()
    poll(manager, [exam], now + 1200)
    assert len(prepared_rows(manager, 'exam-plan:%')) == 1


def test_the_study_plan_arrives_as_a_result_card_with_its_file(manager, monkeypatch, tmp_path):
    school_env(manager, monkeypatch, tmp_path)
    now = time.time()
    exam = exam_item(now, days=8)
    poll(manager, [exam], now)
    plan = pdf(tmp_path / 'plan' / 'Midterm study plan.pdf', 4)
    req = finish_plan(manager, plan_req(manager), [plan])
    assert req.state == 'done'
    call = manager.send_to_approver.call_args
    text = telegram.visible(call.args[0])
    lines = text.split('\n')
    assert lines[0] == f'Study plan for Midterm Exam in {COURSE} is ready'
    when = askcard.when_text(schoolwork.due_at(exam))
    order = [text.index(x) for x in (f'↩ {COURSE} · exam {when}', 'Eight days, gears first',
                                     "1. Read the midterm announcement", '3. Made Midterm study plan.pdf (4 pages)',
                                     '📎 Midterm study plan.pdf')]
    assert order == sorted(order)
    assert call.kwargs['files'] == [plan]                               # the file goes with the card
    assert 'ask' not in call.kwargs and 'buttons' not in call.kwargs and 'topic' not in call.kwargs
    row = schoolwork.row(manager.store, schoolwork.exam_key(exam))
    assert row['state'] == schoolwork.PLANNED
    # Once per exam; again only when its date changes.
    poll(manager, [exam], now + 600)
    assert len(prepared_rows(manager, 'exam-plan:%')) == 1
    moved = exam_item(now, days=9)
    poll(manager, [moved], now + 900)
    assert len(prepared_rows(manager, 'exam-plan:%')) == 2


def test_a_study_plan_whose_file_is_missing_sends_nothing(manager, monkeypatch, tmp_path):
    school_env(manager, monkeypatch, tmp_path)
    now = time.time()
    exam = exam_item(now, days=8)
    poll(manager, [exam], now)
    finish_plan(manager, plan_req(manager), [str(tmp_path / 'plan' / 'gone.pdf')])
    manager.send_to_approver.assert_not_awaited()
    assert schoolwork.row(manager.store, schoolwork.exam_key(exam))['state'] == schoolwork.FAILED


def test_the_feed_reads_exams_further_out_and_nothing_else(monkeypatch):
    monkeypatch.setenv('SCHOOL_ROUTINE', '1')
    settings.invalidate()
    now = time.time()
    near = {'name': 'Memo 2', 'course_id': 9101, 'source': 'dropbox', 'item_id': 7701, 'due_date': iso(now + 3 * 86400)}
    far_exam = {'name': 'Midterm Exam', 'course_id': 9101, 'source': 'quiz', 'item_id': 5601,
                'due_date': iso(now + 9 * 86400)}
    far_memo = {'name': 'Memo 3', 'course_id': 9101, 'source': 'dropbox', 'item_id': 7702,
                'due_date': iso(now + 9 * 86400)}
    asked = []

    async def call(tool, args):
        asked.append((tool.rsplit('__', 1)[-1], dict(args)))
        if tool.endswith('bs_whats_due'):
            return json.dumps([near] if args['days_ahead'] == 7 else [near, far_exam, far_memo])
        return json.dumps([])
    monkeypatch.setattr(feeds, 'call', call)
    got = asyncio.run(feeds.coursework(now))
    assert [g['title'] for g in got] == ['Memo 2', 'Midterm Exam']
    assert [a for a in asked if a[0] == 'bs_whats_due'] == [('bs_whats_due', {'days_ahead': 7, 'limit': 100}),
                                                              ('bs_whats_due', {'days_ahead': 10, 'limit': 100})]
    monkeypatch.setenv('SCHOOL_EXAM_PLANS', '0')
    settings.invalidate()
    asked.clear()
    assert [g['title'] for g in asyncio.run(feeds.coursework(now))] == ['Memo 2']
    assert [a for a in asked if a[0] == 'bs_whats_due'] == [('bs_whats_due', {'days_ahead': 7, 'limit': 100})]
    settings.invalidate()


@pytest.mark.parametrize('title, exam', [('Midterm Exam', True), ('Final', True), ('Exam 2', True),
                                         ('Final Paper', False), ('Midterm project proposal', False),
                                         ('Memo 2', False)])
def test_what_counts_as_an_exam(title, exam):
    assert schoolwork.is_exam({'title': title, 'source': 'dropbox'}) is exam


# ---------------------------------------------------------------------------------------------
# 6. every ready card and result card carries its work product
# ---------------------------------------------------------------------------------------------

@pytest.fixture
def reply_files(tmp_path, monkeypatch):
    monkeypatch.setenv('BLATBOT_GENERATED_DIR', str(tmp_path / 'generated'))
    scope = tmp_path / 'work' / 'vendor-rating-scope.pdf'
    scope.parent.mkdir(parents=True)
    scope.write_bytes(b'%PDF-1.4 a one-page scope')
    monkeypatch.setitem(RC.HELD, 'attachments', [str(scope)])
    return str(scope)


def test_an_email_reply_card_shows_its_words_and_attaches_its_file(held_reply, reply_files):
    m = held_reply
    req, _ = RC.ready_request(m)
    call = m.send_to_approver.call_args
    # Its one attachment is the real file the reply carries; the draft is on the card, never a text file of it
    # (the owner, 2026-12-18: "these txt files are useless, stop sending them").
    files = call.kwargs['files']
    assert [os.path.basename(f) for f in files] == [os.path.basename(reply_files)]
    shown, rows, _ = labels(m, req)
    assert RC.BODY in shown and rows == [['Send', 'Draft'], ['Edit', 'Skip']]


def test_a_long_email_reply_goes_on_under_the_card_and_never_as_a_text_file(held_reply, reply_files):
    m = held_reply
    long_body = 'Hi Dana,\n\n' + '\n\n'.join(' '.join(['The tracker keeps each vendor as one row with a status column.'] * 6)
                                             for _ in range(12)) + '\n\nBest,\nSam'
    req, _ = RC.ready_request(m, args={**RC.HELD, 'body': long_body})
    files = m.send_to_approver.call_args.kwargs['files']
    assert files == [reply_files]
    # The card shows the reply up to a paragraph end; the rest goes word for word in the messages right under it.
    text, markup, _full, follow = askcard.render_card('', req.id, 'telegram', req=m.store.get_request(req.id),
                                                      manager=m)
    shown = telegram.visible(text)
    body = shown.split('Subject: Re: Vendor rating\n\nMessage:\n', 1)[1].split('\n…', 1)[0]
    assert follow and ' '.join((body + ' ' + ' '.join(follow)).split()) == ' '.join(long_body.split())
    assert [b['text'] for row in markup for b in row] == ['Send', 'Draft', 'Edit', 'Skip']


def test_a_reply_card_whose_attachment_is_gone_goes_down_the_could_not_prepare_path(_world, manager, monkeypatch):
    monkeypatch.setitem(RC.HELD, 'attachments', ['/nonexistent/work/vendor-rating-scope.pdf'])
    monkeypatch.setenv('GATE_SUGGESTIONS', '1')
    settings.invalidate()
    req, _ = RC.ready_request(manager)
    # Work about an email: the could-not-prepare path is the draft card (gate/replydraft.py), never an offer without
    # its reply. It holds no write, carries the reply kept with the decision, and never the file that is gone.
    cards = [c for c in manager.send_to_approver.call_args_list if c.kwargs.get('ask') == req.id]
    assert len(cards) == 1 and sg._rows(manager.store, 'SELECT id FROM suggestions') == []
    text = telegram.visible(cards[0].args[0])
    assert replydraft.NOT_CHECKED in text and 'vendor-rating-scope.pdf' not in ' '.join(cards[0].kwargs.get('files') or [])
    fresh = manager.store.get_request(req.id)
    assert fresh.state == 'pending' and 'confirm' not in fresh.status
    settings.invalidate()


def test_a_card_about_an_email_has_no_paperclip_line_on_any_channel(held_reply, reply_files):
    # A card about an email (gate/cardspec.py) carries no "📎" line; its real file goes as a document with it.
    m = held_reply
    req, _ = RC.ready_request(m)
    for where in ('console', 'imessage', 'telegram'):
        assert '📎' not in telegram.visible(readycard.card(req, where=where)[0])


def test_submit_is_offered_only_for_a_submission_to_the_learning_system():
    assert readycard.option_of_call(SUBMIT) == 'submit'
    assert readycard.option_of_call(schoolwork.SUBMIT_TOOL) == 'submit'
    assert readycard.option_of_call('mcp__example-files__bs_submit_assignment') == ''
    assert readycard.option_of_call('mcp__example-google__send_gmail_message', {}, 'send') == 'send'
    assert readycard.LABELS['submit'] == 'Submit' and readycard.CHOICE['submit'] == 'yes'


# ---------------------------------------------------------------------------------------------
# 7. private: his rules come only from the instance's private values
# ---------------------------------------------------------------------------------------------

def test_his_rules_come_from_the_private_values_and_default_to_none(tmp_path, monkeypatch):
    assert schoolwork.assignment_rules() == ['Write in the first person and keep to the page limit the directions give.',
                                             'Cite every source the memo uses in the style the course asks for.']
    assert schoolwork.study_plan_rules() == [
        'Put the hardest topic first and leave the last evening for one timed practice set.']
    assert 'assignment_rules' in instance.asked_for()['schoolwork']
    monkeypatch.setenv('GATE_INSTANCE_DIR', str(tmp_path))
    instance.reset_private()
    try:
        assert schoolwork.assignment_rules() == [] and schoolwork.study_plan_rules() == []
        text = prepare.prompt_for('coursework', assignment_item(time.time()), 'Do it', kind='submit', ready=True,
                                  school=schoolwork.ASSIGNMENT)
        assert 'How he wants his assignments done' not in text and 'bs_submit_assignment' in text
    finally:
        monkeypatch.undo()
        instance.reset_private()


def test_no_school_course_or_assignment_name_is_in_the_code():
    import inkbox_claude.gate.schoolwork as module
    source = open(module.__file__, encoding='utf-8').read()
    for word in (COURSE, 'Memo 2', 'Midterm Exam'):
        assert word not in source
    assert os.path.basename(module.__file__) == 'schoolwork.py'
