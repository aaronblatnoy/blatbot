"""What "that email" means (gate/referent.py): the card he replied to or the newest card in his
chat, decided by code; "put it in my drafts" drafts exactly that held call and settles the ask.
With invented people (2026-12-09): when a newer card holds a reply on a thread and an older ask on
the same topic sits in the owner conversation, a request to draft "that email" written under the
newer card means the newer card. A fake mail connection stands in for Gmail; nothing is sent."""
import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import askcard, goals, referent, suggestions
from inkbox_claude.gate.manager import OWNER_THREAD
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_prepare import check, make_request, manager, park  # noqa: F401

SEND = 'mcp__example-google__send_gmail_message'
DRAFT = 'mcp__example-google__draft_gmail_message'
HELD = {'user_google_email': 'owner@example.com', 'thread_id': 'thread-ex-1',
        'to': 'dale@example.com',
        'cc': 'ash@example.com, dana@example.com, lee@example.com, kim@example.com, '
              'ari@example.com, val@example.com',
        'subject': 'Re: Quick ask: exporting your old vendor list',
        'body': 'Hey Dale,\n\nThat makes sense, no need to chase that down. The CSVs would be great, '
                'please send those over whenever you get a chance.\n\nThanks,\nRobin'}
OLDER = {'user_google_email': 'owner@example.com', 'to': 'dana@example.com, ash@example.com',
         'cc': 'kim@example.com', 'subject': 'Export of your old vendor list',
         'body': 'All,\n\nCould each of you export your old vendor list?\n\nBest,\nRobin'}


class FakeMail:
    """A mail connection that keeps drafts in memory and answers the read-back like Gmail's MCP."""

    def __init__(self, *, change=None, readable=True):
        self.made, self.drafts, self.change, self.readable = [], [], change or {}, readable

    async def make(self, tool, args):
        self.made.append((tool, dict(args)))
        n = len(self.made)
        kept = {**args, **self.change}
        self.drafts.insert(0, {'id': f'r-ex-{n}', 'message_id': f'msg-ex-{n}',
                               'thread_id': kept.get('thread_id') or f'thread-new-{n}', 'args': kept})
        return True, f'WRITES PERFORMED: x\n- draft_gmail_message:\nDraft created! Draft ID: r-ex-{n}\nSTATUS: OK'

    async def read(self, tool, args):
        if not self.readable:
            raise RuntimeError('offline')
        if tool.endswith('search_gmail_messages'):
            lines = [f'Found {len(self.drafts)} messages matching \'in:drafts\':', '']
            for i, d in enumerate(self.drafts, 1):
                lines += [f'  {i}. Message ID: {d["message_id"]}', f'     Subject: {d["args"].get("subject")}',
                          '     From: owner@example.com', '     Labels: DRAFT',
                          f'     Web Link: https://mail.example.com/{d["message_id"]}',
                          f'     Thread ID: {d["thread_id"]}', '     Thread Link: N/A', '']
            return '\n'.join(lines)
        d = next(x for x in self.drafts if x['message_id'] == args['message_id'])
        a = d['args']
        html = '<div dir="ltr">' + ''.join(f'<div>{ln or "<br>"}</div>' for ln in a['body'].split('\n')) + '</div>'
        return (f'Message ID: {d["message_id"]}\nSubject: {a.get("subject")}\nFrom: owner@example.com\n'
                f'Date: Wed, 9 Dec 2026 16:08:00 +0000\nTo: {a.get("to") or ""}\nCc: {a.get("cc") or ""}\n'
                f'\n--- BODY ---\n{html}')


def owner_session(m, *, reply_to=None, mode='telegram'):
    meta = {'telegram_chat_id': OWNER_TG} if mode == 'telegram' else {'conversation_id': m.approver_conv}
    if reply_to:
        meta['reply_to_message_id'] = reply_to
    return SimpleNamespace(reply_meta=meta, mode=mode, chat_id=f'tg:{OWNER_TG}', record_id=OWNER_THREAD,
                           in_group=lambda: False, is_approver=lambda: True, send_to_sender=AsyncMock())


def gmail_card(m, args=None, *, key='example-google:msg-ex-1', msg_id='55', deliver=True):
    req, _ = make_request(m, key=key, source='cobalt_mail')
    req = asyncio.run(park(m, req, tool=SEND, args=dict(args or HELD)))
    assert req.state == 'pending', req.status
    if deliver:
        deliver_card(m, req.id, m.send_to_approver.call_args.args[0], msg_id=msg_id)
    return m.store.get_request(req.id)


@pytest.fixture
def owner(cards, monkeypatch):
    monkeypatch.setattr(goals, 'handle_owner_text', AsyncMock(return_value=False))
    monkeypatch.setattr(suggestions, 'handle_reply', AsyncMock(return_value=False))
    cards.handle_task_command = AsyncMock(return_value=False)
    cards.mail = cards.referent_mail = FakeMail()
    return cards


def said(session):
    return [c.args[0] for c in session.send_to_sender.call_args_list]


def run(m, session, text):
    return asyncio.run(m.handle_approver_command(session, text))


# ---------------------------------------------------------------------------------------------
# the 2026-12-09 replay
# ---------------------------------------------------------------------------------------------

def test_put_that_email_in_my_drafts_drafts_the_card_under_it_not_an_older_ask(owner):
    # The older ask on the same topic is in the owner conversation, as it was that day.
    owner.store.add_message(OWNER_THREAD, 'outbound', 'I would send this email from your Cobalt email.\n\n'
                            f'To: {OLDER["to"]}\nCc: {OLDER["cc"]}\nSubject: {OLDER["subject"]}\n\n{OLDER["body"]}',
                            'imessage')
    req = gmail_card(owner)
    s = owner_session(owner)
    assert run(owner, s, 'put that email in my drafts')
    assert owner.mail.made == [(DRAFT, HELD)]                 # exactly the held call, nothing reworded
    owner.caller.perform.assert_not_awaited()                 # nothing was sent
    fresh = owner.store.get_request(req.id)
    assert fresh.state == 'drafted'
    info = fresh.status['drafted']
    assert info['draft_id'] == 'r-ex-1' and info['verified'] and info['message_id'] == 'msg-ex-1'
    line = said(s)[-1]
    assert line.startswith(f'I put it in your Example email drafts: the reply on “{HELD["subject"]}”')
    assert 'to dale@example.com' in line and 'cc 6 more' in line and '\n' not in line
    assert OLDER['subject'] not in line
    assert owner.calls['edits'][-1][2].endswith('Status: In your drafts, not sent')


def test_after_drafting_a_yes_or_a_late_tap_never_sends_it(owner):
    req = gmail_card(owner)
    body = owner.store.newest_card(req.id)['text']
    s = owner_session(owner)
    assert run(owner, s, 'save it as a draft instead')
    assert run(owner, owner_session(owner), f'#{req.id} yes')
    out = asyncio.run(askcard.tap(owner, tap_of(req.id, 'yes', text=body)))
    assert out['result'] != 'approved'
    owner.caller.perform.assert_not_awaited()
    assert owner.store.get_request(req.id).state == 'drafted'
    assert 'in your drafts, not sent' in owner.calls['answers'][-1]


def test_where_is_the_draft_answers_from_the_stored_draft(owner):
    req = gmail_card(owner)
    assert run(owner, owner_session(owner), 'put that email in my drafts')
    s = owner_session(owner)
    assert run(owner, s, 'where is the draft???')
    line = said(s)[-1]
    assert line.startswith('It is in your Example email drafts: the reply on “Re: Quick ask')
    assert 'dale@example.com' in line and 'I saved it' in line
    assert len(owner.mail.made) == 1                          # no second draft


def test_where_is_the_draft_with_none_made_from_the_card_makes_the_right_one(owner):
    req = gmail_card(owner)
    s = owner_session(owner)
    assert run(owner, s, "where's the draft?")
    assert owner.mail.made == [(DRAFT, HELD)]
    assert said(s)[-1].startswith('It was not in your drafts yet. I just put it in your Example email drafts')


@pytest.mark.parametrize('words', [
    'put it in my drafts', 'save it as a draft', 'draft it instead', 'leave it in drafts',
    "don't send, just draft it", 'make it a draft', 'put that email in my drafts', 'Put this in drafts pls'])
def test_the_ways_he_says_drafts(words):
    assert referent.intent(words) == 'draft'


@pytest.mark.parametrize('words,want', [
    ('where is the draft???', 'where'), ("I don't see the draft", 'where'), ('send it', 'yes'),
    ('yes', 'yes'), ('no', 'no'), ("don't send it", 'no'), ('make it shorter', 'edit'),
    ('change the cc to amy@example.com', 'edit'), ('edit: say Friday', 'edit'),
    ('send it to mark instead', 'edit'), ('what do you think of that email?', ''), ('thanks', '')])
def test_intents(words, want):
    assert referent.intent(words) == want


def test_a_reply_to_the_card_with_drafts_words_drafts_that_card(owner):
    first = gmail_card(owner, msg_id='55')
    second = gmail_card(owner, {**HELD, 'to': 'amy@example.com', 'thread_id': 'thread-ex-2',
                                'subject': 'Re: Other'}, key='example-google:msg-ex-2', msg_id='56')
    s = owner_session(owner, reply_to=f'tg:{OWNER_TG}:55')    # he replied to the older card
    assert run(owner, s, 'just draft it')
    assert owner.mail.made == [(DRAFT, HELD)]
    assert owner.store.get_request(first.id).state == 'drafted'
    assert owner.store.get_request(second.id).state == 'pending'


def test_two_equally_recent_cards_ask_which_then_his_answer_picks(owner):
    a = gmail_card(owner, msg_id='55')
    b = gmail_card(owner, {**HELD, 'to': 'amy@example.com', 'thread_id': 'thread-ex-2', 'subject': 'Re: Other'},
                   key='example-google:msg-ex-2', msg_id='56')
    s = owner_session(owner)
    assert run(owner, s, 'put it in my drafts')
    assert owner.mail.made == []
    q = said(s)[-1]
    assert q.startswith('Which one: ') and f'#{b.id} email to amy@example.com' in q and f'#{a.id} email to dale@example.com' in q
    assert '\n' not in q
    s2 = owner_session(owner)
    assert run(owner, s2, 'the dale one')
    assert owner.mail.made == [(DRAFT, HELD)]
    assert owner.store.get_request(a.id).state == 'drafted' and owner.store.get_request(b.id).state == 'pending'


def test_words_that_name_one_of_two_cards_settle_it(owner):
    gmail_card(owner, msg_id='55')
    b = gmail_card(owner, {**HELD, 'to': 'amy@example.com', 'thread_id': 'thread-ex-2', 'subject': 'Re: Other'},
                   key='example-google:msg-ex-2', msg_id='56')
    assert run(owner, owner_session(owner), 'put the one to amy in my drafts')
    assert owner.mail.made[0][1]['to'] == 'amy@example.com'
    assert owner.store.get_request(b.id).state == 'drafted'


def test_a_card_that_is_not_the_newest_thing_said_is_not_assumed(owner):
    gmail_card(owner)
    row = owner.store.add_outbox(f'tg:{OWNER_TG}', f'tg:{OWNER_TG}', 'telegram', 'Here is your schedule.', {}, 'reply')
    owner.store.set_outbox_state(row, 'sent', provider_message_id=f'tg:{OWNER_TG}:77')
    s = owner_session(owner)
    assert not run(owner, s, 'put that email in my drafts')
    assert owner.mail.made == [] and s.referent_note == ''


def test_a_held_write_that_is_not_an_email_has_no_draft(owner):
    req, _ = make_request(owner, key='example-cal:evt-1', source='calendar')
    args = {'action': 'create', 'summary': 'Planning', 'start_time': '2026-12-10T10:00:00-05:00',
            'end_time': '2026-12-10T10:30:00-05:00', 'attendees': ['dana@example.com'],
            'user_google_email': 'owner@example.com'}
    req = asyncio.run(park(owner, req, tool='mcp__example-google__manage_event', args=args))
    deliver_card(owner, req.id, owner.send_to_approver.call_args.args[0])
    s = owner_session(owner)
    assert run(owner, s, 'put it in my drafts')
    assert owner.mail.made == []
    assert said(s)[-1] == 'That is a calendar ask, not an email, so there is nothing to put in drafts. It is still waiting on you.'
    assert owner.store.get_request(req.id).state == 'pending'


def test_a_draft_that_does_not_match_is_never_called_done(owner):
    owner.referent_mail = FakeMail(change={'cc': 'kim@example.com'})
    req = gmail_card(owner)
    s = owner_session(owner)
    assert run(owner, s, 'put that email in my drafts')
    line = said(s)[-1]
    assert 'does not match the card' in line and 'cc is kim@example.com' in line and 'Done' not in line
    fresh = owner.store.get_request(req.id)
    assert fresh.state == 'pending' and fresh.status['draft_attempts'][0]['draft_id'] == 'r-ex-1'


def test_a_draft_that_cannot_be_read_back_says_so(owner):
    owner.referent_mail = FakeMail(readable=False)
    req = gmail_card(owner)
    s = owner_session(owner)
    assert run(owner, s, 'put that email in my drafts')
    assert said(s)[-1].endswith('but I could not read it back to check it.')
    assert owner.store.get_request(req.id).status['drafted']['checked'] is False


def test_send_it_no_and_edits_use_the_same_card(owner):
    req = gmail_card(owner)
    owner.decide_request = AsyncMock(return_value={'ok': True})
    assert run(owner, owner_session(owner), 'send it')
    assert owner.decide_request.call_args.args == (req.id, 'yes')
    assert run(owner, owner_session(owner), 'change the cc to amy@example.com')
    assert owner.decide_request.call_args.args == (req.id, 'edit')
    assert owner.decide_request.call_args.kwargs['note'] == 'change the cc to amy@example.com'
    assert run(owner, owner_session(owner), 'make it shorter')
    assert owner.decide_request.call_args.kwargs['note'] == 'make it shorter'
    assert run(owner, owner_session(owner), 'no')
    assert owner.decide_request.call_args.args == (req.id, 'no')


def test_anything_else_about_it_goes_to_the_run_with_the_held_call(owner):
    req = gmail_card(owner)
    s = owner_session(owner)
    assert not run(owner, s, 'what do you think of that email?')
    note = s.referent_note
    assert note.startswith('--- THE ASK HE IS TALKING ABOUT') and f'#{req.id}' in note
    for value in (HELD['to'], HELD['thread_id'], HELD['subject'], 'ari@example.com'):
        assert value in note
    assert 'Never use another ask' in note


def test_the_same_on_imessage(owner):
    owner.approver_conv = 'conv-owner'
    req = gmail_card(owner, deliver=False)
    row = owner.store.add_outbox('imessage:conv-owner', 'imessage:conv-owner', 'imessage',
                                 owner.send_to_approver.call_args.args[0], {'ask_request_id': req.id}, 'approval')
    owner.store.set_outbox_state(row, 'sent', provider_message_id='im-guid-1')
    s = owner_session(owner, mode='imessage')
    assert run(owner, s, 'put that email in my drafts')
    assert owner.mail.made == [(DRAFT, HELD)]
    assert owner.store.get_request(req.id).state == 'drafted'


def test_draft_call_keeps_every_field_of_the_held_send():
    tool, args, why = referent.draft_call(SEND, HELD)
    assert tool == DRAFT and args == HELD and why == ''
    assert referent.draft_call('mcp__example-mail__send_email', HELD)[2] == 'that email connection has no drafts'
    # A field no list here names goes to the draft tool, which says whether a draft keeps it (referent.unkept).
    assert referent.draft_call(SEND, {**HELD, 'schedule_at': 'later'}) == (DRAFT, {**HELD, 'schedule_at': 'later'}, '')


def test_compare_names_each_difference():
    good = (f'Subject: {HELD["subject"]}\nTo: {HELD["to"]}\nCc: {HELD["cc"]}\n\n--- BODY ---\n'
            + HELD['body'].replace('\n', '<br>'))
    assert referent.compare(HELD, good, 'thread-ex-1') == []
    bad = good.replace('dale@example.com', 'amy@example.com').replace('CSVs', 'files')
    diffs = referent.compare(HELD, bad, 'thread-ex-9')
    assert any(d.startswith('to is amy@example.com') for d in diffs)
    assert 'it is on another thread' in diffs and 'the body is different' in diffs


def test_the_runs_prompt_carries_the_held_call_right_under_his_words(tmp_path):
    from tests.test_gate import make_manager
    m, _ = make_manager(tmp_path)
    s = m.get('c1')
    task = m.store.create_task('x', [])
    req = SimpleNamespace(id=931, state='pending', status={'confirm': {'tool': SEND, 'args': HELD}})
    s.referent_note = referent.prompt_section([req])
    prompt = s.build_task_prompt('what do you think of that email?', [], task)
    assert prompt.index('THEIR MESSAGE') < prompt.index('THE ASK HE IS TALKING ABOUT') < prompt.index('RECENT CONVERSATION')
    assert HELD['thread_id'] in prompt and 'val@example.com' in prompt
    s.referent_note = ''
    assert 'THE ASK HE IS TALKING ABOUT' not in s.build_task_prompt('hello', [], task)


def test_where_after_a_newer_card_still_answers_the_draft_already_made(owner):
    first = gmail_card(owner, msg_id='55')
    assert run(owner, owner_session(owner), 'put that email in my drafts')
    owner.store._db.execute('UPDATE requests SET updated_at=updated_at+5 WHERE id=?', (first.id,))
    owner.store._db.commit()
    gmail_card(owner, {**HELD, 'to': 'amy@example.com', 'thread_id': 'thread-ex-2', 'subject': 'Re: Other'},
               key='example-google:msg-ex-2', msg_id='56')
    owner.store._db.execute('UPDATE requests SET updated_at=updated_at-600 WHERE id<>?', (first.id,))
    owner.store._db.commit()
    s = owner_session(owner)
    assert run(owner, s, 'where is the draft?')
    assert len(owner.mail.made) == 1 and 'dale@example.com' in said(s)[-1]


def test_a_bare_yes_with_several_cards_keeps_the_newest_rule(owner):
    gmail_card(owner, msg_id='55')
    gmail_card(owner, {**HELD, 'to': 'amy@example.com', 'thread_id': 'thread-ex-2', 'subject': 'Re: Other'},
               key='example-google:msg-ex-2', msg_id='56')
    s = owner_session(owner)
    assert not asyncio.run(referent.handle(owner, s, 'yes'))
    assert not said(s)
