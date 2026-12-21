"""A held email goes to his drafts with every field it carries (gate/referent.py, gate/draftcopy.py).

2026-12-21: a card held a reply-all email. He said "Draft it" and was told "I can't put #1633 in drafts: a draft
there cannot hold reply_all". Two faults: the draft step kept its own typed list of the fields a draft can keep, and
the mail connection's send tool had since gained fields that list did not name; and the line named the ask by number
and the field by its raw name. Now:

* every field of the held send goes to the same connection's draft tool, and that tool's own definition (asked of
  the connection before a draft is made) says what a draft there keeps, not a list kept in this code;
* a field the draft tool does not take stops the draft, in plain words: the email is named by its subject, the field
  by what it is, and a field this code has no words for is "one of its settings", never its raw name;
* no line of the draft step names an ask by number.

A fake mail connection stands in for Gmail; nothing is sent.
"""
import asyncio
import re

import pytest

from inkbox_claude.gate import draftcopy, referent
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_prepare import check, make_request, manager, park  # noqa: F401
from tests.test_referent import DRAFT, HELD, SEND, FakeMail, gmail_card, owner, owner_session, run, said  # noqa: F401

REPLY_ALL = {**HELD, 'reply_all': True}
# What the live connections' draft tool takes (read from them 2026-12-21), less anything a test removes.
TAKEN = {'action', 'attachments', 'bcc', 'body', 'body_format', 'cc', 'clear_fields', 'direction', 'draft_id',
         'forward_message_id', 'from_email', 'from_name', 'in_reply_to', 'include_forwarded_attachments',
         'include_signature', 'page_size', 'page_token', 'priority', 'query', 'quote_original', 'references',
         'reply_all', 'subject', 'thread_id', 'to', 'user_google_email'}
RAW = re.compile(r'#\d|[a-z]+_[a-z]+|mcp__')        # a request number, a raw field name, a raw tool name


class Defined(FakeMail):
    """A mail connection that also says which fields its draft tool takes, as the real one does."""

    def __init__(self, taken=TAKEN, **kw):
        super().__init__(**kw)
        self.taken, self.asked = taken, []

    async def fields(self, tool):
        self.asked.append(tool)
        if isinstance(self.taken, Exception):
            raise self.taken
        return None if self.taken is None else set(self.taken)


def draft_it(m, args, conn):
    m.mail = m.referent_mail = conn
    req = gmail_card(m, args)
    s = owner_session(m)
    assert run(m, s, 'draft it')
    return m.store.get_request(req.id), said(s)[-1]


def test_a_reply_all_email_goes_to_drafts_as_reply_all(owner):
    req, line = draft_it(owner, REPLY_ALL, Defined())
    assert owner.mail.made == [(DRAFT, REPLY_ALL)]            # the held call's own fields, reply all among them
    assert owner.mail.asked == [DRAFT]                        # the draft tool itself was asked what it takes
    assert req.state == 'drafted' and req.status['drafted']['args'] == REPLY_ALL
    assert line == ('I put it in your Example email drafts: the reply on “Re: Quick ask: exporting your old vendor '
                    'list”, to dale@example.com, cc 6 more. Nothing was sent.')
    owner.caller.perform.assert_not_awaited()                 # nothing was sent


def test_draft_call_keeps_every_field_the_send_carries():
    tool, args, why = referent.draft_call(SEND, {**REPLY_ALL, 'priority': 'high', 'direction': 'rtl', 'bcc': ''})
    assert (tool, why) == (DRAFT, '')
    assert args == {**REPLY_ALL, 'priority': 'high', 'direction': 'rtl', 'bcc': ''}


def test_a_field_no_list_here_names_is_kept_when_the_draft_tool_takes_it(owner):
    held = {**HELD, 'made_up_setting': 'on'}
    req, line = draft_it(owner, held, Defined(TAKEN | {'made_up_setting'}))
    assert owner.mail.made == [(DRAFT, held)] and req.state == 'drafted'
    assert not RAW.search(line.replace('dale@example.com', ''))


def test_a_field_the_draft_tool_does_not_take_stops_the_draft_in_plain_words(owner):
    req, line = draft_it(owner, REPLY_ALL, Defined(TAKEN - {'reply_all'}))
    assert owner.mail.made == [] and req.state == 'pending'    # no draft that is not the email on the card
    assert line == ('I can\'t put the reply on “Re: Quick ask: exporting your old vendor list” in drafts: a draft '
                    'in that mailbox cannot keep reply all. It is still waiting on you.')


def test_a_field_with_no_words_is_never_shown_by_its_raw_name(owner):
    req, line = draft_it(owner, {**HELD, 'made_up_setting': 'on', 'other_flag': True},
                         Defined(TAKEN))
    assert owner.mail.made == [] and req.state == 'pending'
    assert line.endswith('a draft in that mailbox cannot keep 2 of its settings. It is still waiting on you.')
    assert 'made_up_setting' not in line and 'other_flag' not in line and not RAW.search(line)


@pytest.mark.parametrize('taken', [None, RuntimeError('offline')])
def test_a_connection_that_cannot_say_what_its_draft_tool_takes_still_drafts(owner, taken):
    # The draft tool itself refuses a field it does not take; what it makes is read back as before.
    req, line = draft_it(owner, REPLY_ALL, Defined(taken))
    assert owner.mail.made == [(DRAFT, REPLY_ALL)] and req.state == 'drafted'


def test_no_line_of_the_draft_step_names_an_ask_by_number(owner):
    # In drafts already.
    req, first = draft_it(owner, REPLY_ALL, Defined())
    s = owner_session(owner)
    line = asyncio.run(referent.make_draft(owner, s, owner.store.get_request(req.id)))
    assert line.startswith('It is already in your Example email drafts: the reply on “')
    # Made, but not what the card holds.
    other = dict(HELD, thread_id='thread-ex-2', subject='Re: Another thread')
    owner.mail = owner.referent_mail = Defined(change={'cc': 'kim@example.com'})
    req2 = gmail_card(owner, other, key='example-google:msg-ex-2', msg_id='56')
    wrong = asyncio.run(referent.make_draft(owner, owner_session(owner), req2))
    assert wrong.startswith('I made a draft of the reply on “Re: Another thread”, but it does not match the card: ')
    assert wrong.endswith('Nothing was sent and it is still waiting on you.')
    # Made, but it could not be read back.
    third = dict(HELD, thread_id='thread-ex-3', subject='Re: A third thread')
    owner.mail = owner.referent_mail = Defined(readable=False)
    req3 = gmail_card(owner, third, key='example-google:msg-ex-3', msg_id='57')
    unread = asyncio.run(referent.make_draft(owner, owner_session(owner), req3))
    assert unread.startswith('I put it in your Example email drafts: the reply on “Re: A third thread”')
    assert unread.endswith('but I could not read it back to check it.')
    for said_line in (first, line, wrong, unread):
        assert '#' not in said_line, said_line


def test_a_draft_gmail_refuses_is_reported_without_a_number(owner):
    class Refuses(Defined):
        async def make(self, tool, args):
            return False, 'Invalid To header'
    req, line = draft_it(owner, HELD, Refuses())
    assert req.state == 'pending'
    assert line == ('I couldn\'t make the draft of the reply on “Re: Quick ask: exporting your old vendor list”; '
                    'Gmail said: Invalid To header. It is still waiting on you.')


def test_a_reply_all_email_can_be_saved_with_its_card():
    # The copy saved to his drafts with the card (gate/draftcopy.py) is offered for a reply-all email too.
    req = type('R', (), {'id': 7, 'state': 'pending', 'chat_id': 'owner', 'status': {}})()
    c = {'tool': SEND, 'args': dict(REPLY_ALL)}
    assert referent.draft_call(SEND, REPLY_ALL)[2] == ''
    assert draftcopy.why_not(req, c) in ('', 'not an email')    # never "a draft cannot hold" a field


def test_what_the_draft_tool_does_not_take_is_found_from_its_own_definition():
    conn = Defined(TAKEN - {'reply_all', 'priority'})
    lost = asyncio.run(referent.unkept(conn, DRAFT, {**REPLY_ALL, 'priority': 'high', 'bcc': ''}))
    assert lost == ['priority', 'reply_all']                  # an empty field is nothing to keep
    assert asyncio.run(referent.unkept(FakeMail(), DRAFT, REPLY_ALL)) == []     # a connection that cannot say
    assert referent.field_words(['reply_all']) == 'reply all'
    assert referent.field_words(['reply_all', 'zz_top']) == 'reply all and one of its settings'
    assert referent.field_words(['zz_top']) == 'one of its settings'
