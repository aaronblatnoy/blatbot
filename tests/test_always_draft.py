"""Every email held for his yes is also in his drafts (gate/draftcopy.py; the owner's rule, 2026-12-12).

* A held email send is saved to his Drafts exactly as held before its card goes out; the request
  keeps the record and the card carries "In your drafts" (the subject still shown once). Once per
  held call, whatever sends the card again. With no mail connection, a draft tool error, or a draft
  that cannot be read back or does not match, the card is exactly today's, with no mark, and the
  reason is logged. A save past the time limit is never cancelled: the card goes out unmarked, the
  save finishes, is recorded, and the card is marked in place.
* His yes sends it as before, then the saved draft goes to Trash (a failed label call changes
  nothing about the send). Skip keeps it and the card says so. An edit's revised call gets its own
  draft and the earlier one goes to Trash. "Put this in my drafts" settles the card with the draft
  already saved.
* A held draft call in his own task is made at once and its card goes out settled, with no button;
  a run paused on it goes on; the same call in someone else's request waits for his tap as before,
  and a draft that fails leaves today's held card.
* A paused send his yes let go on trashes its saved draft only when the run made the send.
* Text and merge cards are untouched.

Invented people and example.com addresses only; a fake mail connection stands in for Gmail and
nothing is sent anywhere."""
import asyncio
import logging
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, codework, draftcopy, referent
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_prepare import check, make_request, manager, park  # noqa: F401
from tests.test_referent import FakeMail, owner, owner_session, run, said  # noqa: F401

SEND = 'mcp__example-google__send_gmail_message'
DRAFT = 'mcp__example-google__draft_gmail_message'
LABEL = 'mcp__example-google__modify_gmail_message_labels'
BODY = 'Hi Rosa,\n\nThursday works for the walkthrough. I will bring the floor plan.\n\nThanks,\nSam'
HELD = {'user_google_email': 'sam@example.com', 'thread_id': 'thread-venue-1', 'to': 'rosa@example.com',
        'cc': 'omar@example.com', 'subject': 'Re: Venue for the offsite', 'body': BODY}
ITEM = {'key': 'example-google:msg-venue-1', 'title': 'Venue for the offsite',
        'detail': 'Rosa Vance <rosa@example.com>', 'gist': 'Can we walk the venue on Thursday?',
        'when': '2026-12-12T15:00:00+00:00'}


@pytest.fixture(autouse=True)
def draft_on_hold(monkeypatch):
    """These tests are the behaviour behind the switch: GATE_DRAFT_ON_HOLD on (it is off by default)."""
    monkeypatch.setenv(draftcopy.ENABLED_KEY, '1')


class Mail(FakeMail):
    """FakeMail, plus the label tool, a refusal, a slow answer, and which servers are his."""

    def __init__(self, events=None, *, fail='', slow=0.0, label_ok=True, **kw):
        super().__init__(**kw)
        self.events = events if events is not None else []
        self.labels, self.fail, self.slow, self.label_ok = [], fail, slow, label_ok

    def owns(self, server):
        return server == 'example-google'

    async def make(self, tool, args):
        if tool.endswith('__modify_gmail_message_labels'):
            self.events.append('label')
            self.labels.append((tool, dict(args)))
            return (True, 'Labels updated.') if self.label_ok else (False, 'Error: label change refused')
        self.events.append('draft')
        if self.slow:
            await asyncio.sleep(self.slow)
        if self.fail:
            return False, self.fail
        return await super().make(tool, args)


@pytest.fixture
def saving(owner):
    """The owner fixture with a mail connection for drafts saved at hold time."""
    owner.events = []
    owner.mail_drafts = Mail(owner.events)
    owner.send_to_approver.side_effect = lambda *a, **k: owner.events.append('card')
    owner.caller.perform.side_effect = lambda *a, **k: owner.events.append('send') or {'ok': True, 'summary': 'Sent'}
    return owner


def hold(m, tool=SEND, args=None, *, n=1, deliver=True, msg_id='55'):
    """A prepared mail ask holding `tool`: (the request, the card he gets)."""
    key = f"{ITEM['key']}-{n}"
    req, _ = make_request(m, key=key, source='cobalt_mail')
    status = dict(req.status)
    status['prepare'] = {**status['prepare'], 'item': {**ITEM, 'key': key}}
    m.store.set_state(req.id, 'running', status=status)
    req = asyncio.run(park(m, m.store.get_request(req.id), tool=tool, args=dict(args or HELD)))
    text = m.send_to_approver.call_args.args[0]
    if deliver:
        deliver_card(m, req.id, text, msg_id=msg_id)
    return m.store.get_request(req.id), text


def face(m, req, text):
    """The card at rest on Telegram (visible text, button labels) and the iMessage text."""
    shown, markup, _, _ = askcard.render_card(text, req.id, 'telegram', req=req, manager=m)
    im, _ = askcard.deliverable(text, req.id, 'imessage', req=req, manager=m)
    return telegram.visible(shown), [b['text'] for row in markup or [] for b in row], im


def opened(m, req, text):
    """The card opened (More): "In your drafts" sits there, never at rest (the card contract)."""
    _, _, more, _ = askcard.render_card(text, req.id, 'telegram', req=req, manager=m)
    return telegram.visible(more)


async def settle_tasks(limit=5.0):
    """Wait for the tasks this test's steps started (a held call performed after a yes, a save that
    finishes in the background, a run that goes on); a long-lived loop of the manager is left alone."""
    me = asyncio.current_task()
    loop = asyncio.get_running_loop()
    end = loop.time() + limit
    while loop.time() < end:
        rest = [t for t in asyncio.all_tasks() if t is not me and not t.done()
                and not getattr(t.get_coro(), '__name__', '').endswith('_loop')]
        if not rest:
            return
        await asyncio.wait(rest, timeout=0.05)
    raise AssertionError('tasks still running after the test steps')


# ---------------------------------------------------------------------------------------------
# (1) a held reply is saved to his drafts before its card goes out
# ---------------------------------------------------------------------------------------------

def test_a_held_reply_is_saved_to_drafts_as_held_before_the_card(saving):
    req, text = hold(saving)
    assert saving.mail_drafts.made == [(DRAFT, HELD)]          # exactly the held fields
    assert saving.events == ['draft', 'card']                   # saved before the card went out
    saving.caller.perform.assert_not_awaited()                  # nothing sent
    rec = req.status['draft_copy']
    assert rec['draft_id'] == 'r-ex-1' and rec['message_id'] == 'msg-ex-1' and rec['verified'] is True
    assert rec['hash'] == askcard.held_hash(SEND, HELD) and rec['at'] > 0 and rec['state'] == 'saved'
    assert req.state == 'pending'                               # sending still needs his yes
    rest, labels, im = face(saving, req, text)
    more = opened(saving, req, text)
    assert draftcopy.MARK not in rest and draftcopy.MARK in more and draftcopy.MARK in im
    assert more.index('Re: Venue for the offsite') < more.index(draftcopy.MARK)
    assert labels == ['Send', 'Skip', 'More']
    for raw in ('r-ex-1', 'msg-ex-1', 'thread-venue-1'):        # no id is ever shown to him
        assert raw not in rest and raw not in im


def test_the_subject_is_shown_once_at_rest_with_and_without_the_mark(owner):
    owner.mail_drafts = None
    plain_req, plain_text = hold(owner, n=1, msg_id='50')
    owner.mail_drafts = Mail()
    marked_req, marked_text = hold(owner, n=2, msg_id='56')
    plain, marked = face(owner, plain_req, plain_text)[0], face(owner, marked_req, marked_text)[0]
    for rest in (plain, marked):
        assert rest.startswith('📧 Rosa Vance\nRe: Venue for the offsite\n')
        assert rest.count('Venue for the offsite') == 1             # the subject's own line, once
        assert rest.count('Re: Venue for the offsite') == 1
    assert draftcopy.MARK not in plain and marked == plain       # at rest the same card; the mark is behind More
    # Opened: the mark once, nothing else repeated that was not before.
    opened = lambda req, text: telegram.visible(askcard.render_card(text, req.id, 'telegram', req=req,
                                                                    manager=owner)[2])
    assert opened(marked_req, marked_text).count(draftcopy.MARK) == 1
    assert opened(plain_req, plain_text).count(draftcopy.MARK) == 0


# ---------------------------------------------------------------------------------------------
# (2) once per held call
# ---------------------------------------------------------------------------------------------

def test_the_same_card_sent_again_makes_no_second_draft(saving, monkeypatch):
    req, _ = hold(saving)

    async def edit_message(chat_id, message_id, text, **kw):
        saving.calls['edits'].append((str(chat_id), str(message_id), text))
    monkeypatch.setattr(telegram, 'edit_message', edit_message)
    # A re-layout of the card in place, a second delivery of the ask (ownerdelivery), and the same
    # after a restart (no lock held in memory): the record on the request decides.
    out = asyncio.run(askcard.rerender(saving, req.id))
    import json as _json
    from inkbox_claude.gate import cardcontract
    stored = _json.loads(askcard._card_row(saving, req.id)['meta_json'])
    assert draftcopy.MARK in telegram.visible(cardcontract.render(cardcontract.card_of(stored), opened=True).text)
    asyncio.run(saving.ask_confirmation(req, saving.store.get_request(req.id).status))
    saving._draft_copy_locks = {}
    asyncio.run(saving.ask_confirmation(req, dict(saving.store.get_request(req.id).status)))
    assert saving.mail_drafts.made == [(DRAFT, HELD)]
    assert saving.store.get_request(req.id).status['draft_copy']['draft_id'] == 'r-ex-1'
    assert draftcopy.MARK in opened(saving, saving.store.get_request(req.id), saving.send_to_approver.call_args.args[0])


# ---------------------------------------------------------------------------------------------
# (3) whatever goes wrong, the card is today's
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('case', ['no connection', 'draft tool error', 'mismatch', 'unreadable'])
def test_a_draft_that_cannot_be_saved_leaves_the_card_as_today(owner, monkeypatch, caplog, case):
    owner.mail_drafts = None
    today_req, today_text = hold(owner, n=1, msg_id='50')
    today = face(owner, today_req, today_text)
    assert draftcopy.MARK not in today[0]
    mail = {'no connection': None, 'draft tool error': Mail(fail='Error: daily sending quota reached'),
            'mismatch': Mail(change={'cc': 'kim@example.com'}), 'unreadable': Mail(readable=False)}[case]
    owner.mail_drafts = mail
    caplog.set_level(logging.INFO, logger='inkbox_claude.gate.draftcopy')
    req, text = hold(owner, n=2, msg_id='56')
    assert req.state == 'pending'
    assert face(owner, req, text) == today                     # exactly today's card, no mark
    rec = req.status.get('draft_copy') or {}
    assert not draftcopy.saved(req)
    if mail is None:
        assert rec == {} and not caplog.records
        return
    assert rec['verified'] is False and rec['state'] == 'failed' and rec['hash'] == askcard.held_hash(SEND, HELD)
    logged = ' '.join(r.getMessage() for r in caplog.records)
    assert 'not saved to drafts' in logged and rec['why'] in logged
    assert owner.send_to_approver.await_count == 2              # nothing extra said to him
    owner.caller.perform.assert_not_awaited()


def test_a_server_that_is_not_his_gets_no_draft(saving, caplog):
    saving.mail_drafts.owns = lambda server: False
    caplog.set_level(logging.WARNING, logger='inkbox_claude.gate.draftcopy')
    req, text = hold(saving)
    assert saving.mail_drafts.made == [] and 'draft_copy' not in req.status
    assert draftcopy.MARK not in face(saving, req, text)[0]
    assert 'not one of his connections' in caplog.text


# ---------------------------------------------------------------------------------------------
# (4) Send: the send as before, then the saved draft to Trash
# ---------------------------------------------------------------------------------------------

def _yes(m, req):
    async def go():
        out = await m.decide_request(req.id, 'yes', actor='owner', source='telegram card')
        await settle_tasks()
        return out
    return asyncio.run(go())


def test_send_performs_the_send_then_trashes_the_saved_draft(saving):
    req, _ = hold(saving)
    assert _yes(saving, req)['ok']
    saving.caller.perform.assert_awaited_once_with(SEND, HELD)  # the held send, exactly as held
    assert saving.mail_drafts.labels == [(LABEL, {'message_id': 'msg-ex-1', 'add_label_ids': ['TRASH'],
                                                  'user_google_email': 'sam@example.com'})]
    assert saving.events.index('send') < saving.events.index('label')
    fresh = saving.store.get_request(req.id)
    assert fresh.state == 'done' and fresh.status['draft_copy']['trashed_at'] > 0
    assert saving.calls['edits'][-1][2].endswith('Sent your reply to Rosa Vance.')


def test_a_failing_label_call_does_not_change_the_sends_outcome(saving, caplog):
    saving.mail_drafts.label_ok = False
    caplog.set_level(logging.WARNING, logger='inkbox_claude.gate.draftcopy')
    req, _ = hold(saving)
    assert _yes(saving, req)['ok']
    saving.caller.perform.assert_awaited_once_with(SEND, HELD)
    assert len(saving.mail_drafts.labels) == 1
    fresh = saving.store.get_request(req.id)
    assert fresh.state == 'done' and 'trashed_at' not in fresh.status['draft_copy']
    assert saving.calls['edits'][-1][2].endswith('Sent your reply to Rosa Vance.')
    assert 'not moved to Trash' in caplog.text


# ---------------------------------------------------------------------------------------------
# (5) Skip: nothing sent, the draft stays, the card says so
# ---------------------------------------------------------------------------------------------

def test_skip_keeps_the_draft_and_the_card_says_so(saving):
    req, body = hold(saving)
    out = asyncio.run(askcard.tap(saving, tap_of(req.id, 'no', text=body)))
    assert out['result'] == 'rejected'
    saving.caller.perform.assert_not_awaited()
    assert saving.mail_drafts.labels == []                      # still in his drafts
    assert saving.store.get_request(req.id).state == 'rejected'
    line = saving.calls['edits'][-1][2]
    assert line.endswith('\nSkipped. Still in your drafts.') and 'Nothing was' not in line.rsplit('\n', 1)[1]


def test_skip_by_words_without_a_card_says_the_same(saving):
    req, _ = hold(saving, deliver=False)
    assert asyncio.run(saving.decide_request(req.id, 'no', actor='owner'))['ok']
    assert saving.send_to_approver.call_args.args[0] == 'Skipped. Still in your drafts.'
    assert saving.mail_drafts.labels == []


# ---------------------------------------------------------------------------------------------
# (6) Edit: the revised call gets its own draft, the earlier one goes to Trash
# ---------------------------------------------------------------------------------------------

def test_edit_saves_the_revised_email_and_trashes_the_earlier_draft(saving):
    req, _ = hold(saving)
    revised = {**HELD, 'body': 'Hi Rosa,\n\nThursday works.\n\nSam'}

    async def execute(fresh, **kwargs):
        saving.store.set_state(fresh.id, 'running')
        check(saving, fresh, SEND, revised)
        from inkbox_claude.gate import prepare
        await prepare.finish(saving, fresh, {'ok': True})
    saving.execute = execute

    async def go():
        assert (await saving.decide_request(req.id, 'edit', note='Make it shorter.'))['state'] == 'approved'
        await settle_tasks()
    asyncio.run(go())
    fresh = saving.store.get_request(req.id)
    assert fresh.state == 'pending'
    assert saving.mail_drafts.made == [(DRAFT, HELD), (DRAFT, revised)]
    assert saving.mail_drafts.labels == [(LABEL, {'message_id': 'msg-ex-1', 'add_label_ids': ['TRASH'],
                                                  'user_google_email': 'sam@example.com'})]
    rec = fresh.status['draft_copy']
    assert rec['message_id'] == 'msg-ex-2' and rec['hash'] == askcard.held_hash(SEND, revised)
    assert draftcopy.MARK in opened(saving, fresh, saving.send_to_approver.call_args.args[0])
    saving.caller.perform.assert_not_awaited()


def test_the_mark_is_only_for_the_call_the_card_holds():
    req = type('R', (), {})()
    req.status = {'confirm': {'tool': SEND, 'args': HELD},
                  'draft_copy': {'hash': askcard.held_hash(SEND, {**HELD, 'body': 'older'}), 'verified': True,
                                 'message_id': 'msg-ex-1'}}
    assert draftcopy.MARK not in askcard.describe(req, SEND, HELD)['fields']
    req.status['draft_copy']['hash'] = askcard.held_hash(SEND, HELD)
    assert askcard.describe(req, SEND, HELD)['fields'][-1] == draftcopy.MARK
    req.status['draft_copy']['verified'] = False
    assert draftcopy.MARK not in askcard.describe(req, SEND, HELD)['fields']


# ---------------------------------------------------------------------------------------------
# (7) "put this in my drafts" on a card already saved
# ---------------------------------------------------------------------------------------------

def test_put_this_in_my_drafts_settles_the_card_with_the_saved_draft(saving):
    req, _ = hold(saving)
    s = owner_session(saving)
    assert run(saving, s, 'put this in my drafts')
    assert saving.mail_drafts.made == [(DRAFT, HELD)]          # no second draft
    assert saving.referent_mail.made == []
    fresh = saving.store.get_request(req.id)
    assert fresh.state == 'drafted'
    assert fresh.status['drafted']['draft_id'] == 'r-ex-1' and fresh.status['drafted']['message_id'] == 'msg-ex-1'
    assert said(s)[-1].startswith(f'I put #{req.id} in your Example email drafts') and said(s)[-1].endswith('Nothing was sent.')
    assert saving.calls['edits'][-1][2].endswith('In your drafts. Not sent.')
    saving.caller.perform.assert_not_awaited()
    assert saving.mail_drafts.labels == []


def test_drafts_words_after_edit_on_a_saved_card_make_no_second_draft(saving, monkeypatch):
    from tests.test_email_card_whole import _tap_edit
    req, _ = hold(saving)
    _tap_edit(saving, req, monkeypatch)
    saving.decide_request = AsyncMock(return_value={'ok': True})
    s = owner_session(saving)
    assert run(saving, s, 'put this in my drafts')
    assert saving.mail_drafts.made == [(DRAFT, HELD)] and saving.referent_mail.made == []
    saving.decide_request.assert_not_awaited()
    assert saving.store.get_request(req.id).state == 'drafted'


# ---------------------------------------------------------------------------------------------
# (8) a held draft call in his own task is made at once
# ---------------------------------------------------------------------------------------------

def test_a_held_draft_in_his_own_task_is_made_at_once_and_settled(saving):
    req, text = hold(saving, tool=DRAFT, deliver=False)
    assert req.state == 'drafted'
    assert saving.mail_drafts.made == [(DRAFT, HELD)]
    assert saving.events == ['draft', 'card']                   # made, then the one card
    assert saving.send_to_approver.await_count == 1             # no extra line, only the card
    rest, labels, im = face(saving, req, text)
    assert labels == []                                         # no Save draft, nothing to tap
    flat = lambda x: ' '.join(x.split())
    assert rest.startswith('📧 Rosa Vance\nRe: Venue for the offsite') and rest.endswith('In your drafts. Not sent.')
    assert BODY in im and im.endswith('In your drafts. Not sent.')
    assert req.status['drafted']['verified'] and req.status['drafted']['message_id'] == 'msg-ex-1'
    assert 'draft_copy' not in req.status
    saving._arm_reminder.assert_not_called()
    saving.caller.perform.assert_not_awaited()


def test_the_same_draft_call_in_someone_elses_request_stays_held(saving):
    tid = saving.store.create_task('Venue', [])['id']
    req = saving.store.create_request(chat_id='tg:700999', sender='tg:700999', sender_name='Rosa Vance',
                                      mode='telegram', subject='', original_message='draft Sam a reply',
                                      summary='draft a reply', scopes=[], prompt='p', state='running', task_id=tid)
    asyncio.run(saving.ask_confirmation(req, {'confirm': {'tool': DRAFT, 'args': dict(HELD), 'kind': 'write'}}))
    fresh = saving.store.get_request(req.id)
    assert fresh.state == 'pending'
    assert saving.mail_drafts.made == []
    labels = face(saving, fresh, saving.send_to_approver.call_args.args[0])[1]
    assert labels[0] == 'Save draft'


# ---------------------------------------------------------------------------------------------
# (9) text and merge cards are untouched
# ---------------------------------------------------------------------------------------------

def test_a_text_card_is_untouched(saving):
    args = {'chat': 'Rosa Vance', 'text': 'Running five minutes late.'}
    req, text = hold(saving, tool='mcp__host__imessage_send', args=args, deliver=False)
    assert req.state == 'pending' and 'draft_copy' not in req.status
    assert saving.mail_drafts.made == [] and saving.mail_drafts.labels == []
    saving.mail_drafts = None
    other, other_text = hold(saving, tool='mcp__host__imessage_send', args=args, n=2, deliver=False)
    assert face(saving, req, text) == face(saving, other, other_text)


def test_a_merge_card_is_untouched(saving):
    tid = saving.store.create_task('Merge', [])['id']
    req = saving.store.create_request(chat_id='owner', sender='Sam', sender_name='Sam', mode='imessage',
                                      subject='', original_message='merge it', summary='merge it', scopes=[],
                                      prompt='p', state='running', task_id=tid)
    confirm = {'tool': codework.MERGE_TOOL, 'kind': 'merge', 'about': [],
               'args': {'repo': 'example/site', 'pr': 'https://github.com/example/site/pull/7', 'summary': 'Fix'}}
    asyncio.run(saving.ask_confirmation(req, {'confirm': confirm}))
    fresh = saving.store.get_request(req.id)
    assert fresh.state == 'pending' and 'draft_copy' not in fresh.status
    assert saving.mail_drafts.made == [] and saving.mail_drafts.labels == []
    assert draftcopy.MARK not in telegram.visible(saving.send_to_approver.call_args.args[0])


# ---------------------------------------------------------------------------------------------
# (10) a save past the time limit is never cancelled
# ---------------------------------------------------------------------------------------------

def test_a_slow_save_sends_the_card_on_time_then_marks_it_in_place(saving, monkeypatch, caplog):
    monkeypatch.setattr(draftcopy, 'TIMEOUT_S', 0.05)
    monkeypatch.setattr(draftcopy, 'RELAYOUT_WAIT_S', 0.01)
    saving.mail_drafts.slow = 0.3
    edits = []

    async def edit_message(chat_id, message_id, text, **kw):
        edits.append((str(chat_id), str(message_id), text, kw.get('buttons')))
    monkeypatch.setattr(telegram, 'edit_message', edit_message)
    caplog.set_level(logging.INFO, logger='inkbox_claude.gate.draftcopy')

    async def go():
        req, _ = make_request(saving, key=f"{ITEM['key']}-1", source='cobalt_mail')
        status = dict(req.status)
        status['prepare'] = {**status['prepare'], 'item': {**ITEM, 'key': f"{ITEM['key']}-1"}}
        saving.store.set_state(req.id, 'running', status=status)
        started = asyncio.get_running_loop().time()
        parked = await park(saving, saving.store.get_request(req.id), tool=SEND, args=dict(HELD))
        took = asyncio.get_running_loop().time() - started
        text = saving.send_to_approver.call_args.args[0]
        assert took < 0.25                                       # the card did not wait for the save
        assert saving.events == ['draft', 'card']
        assert draftcopy.MARK not in face(saving, parked, text)[0]  # out on time, unmarked
        assert parked.status['draft_copy']['state'] == 'making'
        deliver_card(saving, req.id, text)
        await settle_tasks()                                     # the same save finishes in the background
        return req
    req = asyncio.run(go())
    fresh = saving.store.get_request(req.id)
    rec = fresh.status['draft_copy']
    assert rec['state'] == 'saved' and rec['verified'] and rec['message_id'] == 'msg-ex-1'
    assert saving.mail_drafts.made == [(DRAFT, HELD)]
    # The card he already has is edited in place to carry the mark; no new message.
    assert len(edits) == 1 and edits[0][1] == '55'
    assert [b['text'] for row in edits[0][3] for b in row][:3] == ['Send', 'Skip', 'More']
    assert saving.send_to_approver.await_count == 1
    assert 'card marked in place' in caplog.text and 'after the card went out' in caplog.text
    # "put this in my drafts" afterwards: the draft that exists, no second one.
    s = owner_session(saving)
    assert run(saving, s, 'put this in my drafts')
    assert saving.mail_drafts.made == [(DRAFT, HELD)] and saving.referent_mail.made == []
    assert saving.store.get_request(req.id).state == 'drafted'


# ---------------------------------------------------------------------------------------------
# (11) a run paused on his own draft call goes on; someone else's waits
# ---------------------------------------------------------------------------------------------

class Runs:
    """A Claude run that pauses on one held call, then finishes with `then` when it goes on."""

    def __init__(self, held, then):
        self.held, self.then, self.ran, self.resumed = held, then, [], []

    async def run(self, req, context='', prior_work='', model=None, **kw):
        self.ran.append(req.id)
        if len(self.ran) == 1:
            deferred = {'id': 'call-1', 'name': self.held[0], 'input': dict(self.held[1]),
                        'kind': 'destructive', 'session_id': 'sess-1'}
            return {'ok': False, 'held': True, 'deferred': deferred, 'session_id': 'sess-1',
                    'confirm': {'tool': self.held[0], 'args': dict(self.held[1]), 'about': ['rosa@example.com'],
                                'kind': 'destructive'},
                    'tool_calls': [], 'summary': '', 'raw': ''}
        self.resumed.append({'decision': (req.status or {}).get('deferred_decision'), **kw})
        return dict(self.then)


def live(tmp_path, held, then, *, mail=None, chat='owner', sender='Sam'):
    from inkbox_claude.gate.manager import OWNER_THREAD
    from tests.test_gate import make_manager
    m, _ = make_manager(tmp_path)
    m.jev_agent = None
    m.executor = Runs(held, then)
    m.mail_drafts = mail if mail is not None else Mail()
    m.send_to_approver = AsyncMock()
    tid = m.store.create_task('Venue')['id']
    req = m.store.create_request(chat_id=OWNER_THREAD if chat == 'owner' else chat, sender=sender,
                                 sender_name=sender, mode='imessage', subject='',
                                 original_message='draft a reply to Rosa saying Thursday works',
                                 summary='draft a reply to Rosa', scopes=['email_send'], prompt='draft',
                                 state='approved', task_id=tid)

    async def go():
        await m.execute(req)
        await settle_tasks()
    return m, req, go


def cards_for(m, rid):
    return [c.args[0] for c in m.send_to_approver.call_args_list if c.kwargs.get('ask') == rid]


def test_his_own_paused_draft_call_is_made_and_the_run_goes_on(tmp_path):
    m, req, go = live(tmp_path, (DRAFT, HELD), {'ok': True, 'summary': 'It is in your drafts.', 'raw': '',
                                                'tool_calls': []})
    asyncio.run(go())
    assert m.mail_drafts.made == [(DRAFT, HELD)]                # made once, exactly as the run asked
    assert m.executor.ran == [req.id, req.id]                    # and the run went on and finished
    resumed = m.executor.resumed[0]
    assert resumed['resume_session'] == 'sess-1' and resumed['continuation'] == 'continue'
    assert resumed['decision']['id'] == 'call-1' and resumed['decision']['allow'] is False   # never a second draft
    assert 'Already done' in resumed['decision']['reason']
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'drafted' and fresh.status['drafted']['message_id'] == 'msg-ex-1'
    one = cards_for(m, req.id)
    assert len(one) == 1                                         # one card, settled
    rest, labels, im = face(m, fresh, one[0])
    assert labels == [] and rest.endswith('In your drafts. Not sent.')
    assert not any('I need your yes' in str(c.args[0]) for c in m.send_to_approver.call_args_list)


def test_the_same_paused_draft_call_from_someone_else_stays_held(tmp_path):
    m, req, go = live(tmp_path, (DRAFT, HELD), {'ok': True, 'summary': 'x', 'raw': '', 'tool_calls': []},
                      chat='email:rosa@example.com', sender='rosa@example.com')
    asyncio.run(go())
    assert m.mail_drafts.made == [] and m.executor.ran == [req.id]
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'pending'
    assert face(m, fresh, cards_for(m, req.id)[-1])[1][0] == 'Save draft'


def test_his_paused_draft_call_that_fails_leaves_a_held_card(tmp_path):
    m, req, go = live(tmp_path, (DRAFT, HELD), {'ok': True, 'summary': 'x', 'raw': '', 'tool_calls': []},
                      mail=Mail(fail='Error: mailbox unavailable'))
    asyncio.run(go())
    assert m.executor.ran == [req.id]                            # still paused, as today
    fresh = m.store.get_request(req.id)
    assert fresh.state == 'pending'
    assert face(m, fresh, cards_for(m, req.id)[-1])[1][0] == 'Save draft'


# ---------------------------------------------------------------------------------------------
# (12) a paused send his yes let go on
# ---------------------------------------------------------------------------------------------

def _paused_send(tmp_path, then):
    m, req, go = live(tmp_path, (SEND, HELD), then)

    async def flow():
        await go()
        held = m.store.get_request(req.id)
        assert held.state == 'pending' and held.status['draft_copy']['verified']
        assert m.mail_drafts.made == [(DRAFT, HELD)]
        assert (await m.decide_request(req.id, 'yes', actor='owner'))['ok']
        await settle_tasks()
    asyncio.run(flow())
    assert m.executor.ran == [req.id, req.id]
    assert m.executor.resumed[0]['decision'] == {'id': 'call-1', 'allow': True}
    return m, req


def test_his_yes_on_a_paused_send_trashes_its_draft_after_the_send(tmp_path):
    m, req = _paused_send(tmp_path, {'ok': True, 'summary': 'Sent.', 'raw': '', 'tool_calls': [SEND]})
    assert m.mail_drafts.labels == [(LABEL, {'message_id': 'msg-ex-1', 'add_label_ids': ['TRASH'],
                                             'user_google_email': 'sam@example.com'})]


def test_a_run_that_finishes_without_the_send_keeps_the_draft(tmp_path):
    m, req = _paused_send(tmp_path, {'ok': True, 'summary': 'Stopped.', 'raw': '',
                                     'tool_calls': ['mcp__example-google__search_gmail_messages']})
    assert m.mail_drafts.labels == []
