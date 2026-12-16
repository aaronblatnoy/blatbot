"""An email card shows the email itself, whole (the owner's rule, 2026-12-12, after a held reply's card
showed a cut model description of it, and on More the incoming email but not the reply): the reply is
plain to see, never cut or summarized, well formatted, and always drafted.

* The body that will go out is on the card at rest and opened, on Telegram and on iMessage: its own
  paragraphs and line breaks, as plain text between the bold header and the italic trigger line (as
  a message card shows its words), never cut, never ending in "…", never replaced by a phrased
  "I would ..." description.
* A held mail draft says Draft in the header and Save draft on its button, never Send.
* An email too long for one Telegram card continues whole in the messages right under the card;
  the quoted incoming email gives way first.
* "put this in my drafts" typed after tapping Edit drafts that card through referent and re-runs
  nothing; any other words after Edit are still an edit.
* A held call that already is the draft tool is drafted as held.
* An entity-escaped in_reply_to ("&lt;id@host&gt;") reaches the mail tool as "<id@host>".
* A phrased description is one grammatical sentence.

Invented people and example.com addresses only; nothing is sent anywhere."""
import asyncio
import re
import time
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, jevagent, mailheaders, ownertext, referent, signature
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_prepare import make_request, manager, park  # noqa: F401
from tests.test_referent import FakeMail, owner, owner_session, run, said  # noqa: F401

SEND = 'mcp__example-google__send_gmail_message'
DRAFT = 'mcp__example-google__draft_gmail_message'
BODY = ("Dana,\n\nBoth good ideas. The tagging and the tier buckets are both doable. Let me get something "
        "built and I will loop you in to help define the tiers.\n\nBest,\nSam")
ITEM = {'key': 'example-google:msg-call-1', 'title': 'Call notes', 'detail': 'Dana Lee <dana@example.com>',
        'gist': 'Two ideas from the call: tag every account, and bucket them into tiers.',
        'when': '2026-12-12T18:40:00+00:00'}
# A reply-all on the thread: no explicit to, so it answers the person who wrote.
REPLY_ALL = {'user_google_email': 'sam@example.com', 'thread_id': 'thread-call-1', 'subject': 'Re: Call notes',
             'cc': 'lee@example.com', 'in_reply_to': '<call-1@mail.example.com>', 'body': BODY}
B0, B1 = telegram.EMAIL


def held(m, tool, args=None, *, n=0, item=None):
    """A prepared mail ask holding `tool`, as the card he gets for it."""
    key = f"{ITEM['key']}-{n}"
    req, _ = make_request(m, key=key, source='mail')
    status = dict(req.status)
    status['prepare'] = {**status['prepare'], 'item': {**ITEM, **(item or {}), 'key': key}}
    m.store.set_state(req.id, 'running', status=status)
    req = asyncio.run(park(m, m.store.get_request(req.id), tool=tool, args=dict(args or REPLY_ALL)))
    assert req.state == 'pending', req.status
    return req, m.send_to_approver.call_args.args[0]


def faces(m, req, text):
    """The card as he sees it: Telegram at rest, its buttons, Telegram opened, follow-ons, iMessage."""
    shown, markup, more, follow = askcard.render_card(text, req.id, 'telegram', req=req, manager=m)
    im, im_markup = askcard.deliverable(text, req.id, 'imessage', req=req, manager=m)
    assert im_markup is None
    return shown, [b['text'] for row in markup for b in row], more, follow, im


def block_of(card):
    m = re.search(re.escape(B0) + '([^' + re.escape(B1) + ']*)' + re.escape(B1), card)
    assert m, telegram.visible(card)
    return m.group(1)


def assert_whole_email(m, req, text):
    shown, labels, more, follow, im = faces(m, req, text)
    assert follow == []
    # Layout A (gate/cardcontract.py): at rest the email starts under its subject, cut at a word; opened it is
    # whole, every line break kept; a bold header, the email, one italic trigger line; never a quote.
    first = BODY.split('\n')[0]
    assert first in telegram.visible(shown).split('\n')[2]
    opened = more or shown
    assert BODY in telegram.visible(opened) and BODY in telegram.to_html(opened)
    for card in (shown, opened):
        html = telegram.to_html(card)
        assert html.startswith('<b>📧 ') and '\n<i>↩ ' in html
    assert '<blockquote' not in telegram.to_html(shown) and '<blockquote' not in telegram.to_html(opened)
    assert BODY in im and all(c not in im for c in telegram.CARD_MARKS + ownertext.CARD_FULL + ownertext.TRIGGER)
    assert 'would' not in telegram.visible(shown)
    for face in (telegram.visible(opened), im):
        assert 'would' not in face                          # no phrased description of it
        body_at = face.index(BODY)
        assert '…' not in face[body_at:body_at + len(BODY)]
        assert face.count(BODY) == 1
    m._phrase_confirmation.assert_not_awaited()
    return shown, labels, more, im


# ---------------------------------------------------------------------------------------------
# (1) a held reply on a thread
# ---------------------------------------------------------------------------------------------

def test_held_reply_shows_the_whole_email_at_rest_and_opened_on_both_channels(manager):
    req, text = held(manager, SEND)
    shown, labels, more, im = assert_whole_email(manager, req, text)
    rest = telegram.visible(shown)
    # Who it goes to (the person answered, from the item) is the header; the subject is the first line under it.
    assert rest.split('\n', 2)[:2] == ['📧 Dana Lee', 'Re: Call notes']
    assert im.split('\n', 2)[:2] == ['📧 Dana Lee', 'Re: Call notes']
    assert 'reply all, cc lee@example.com' in telegram.visible(more) and 'reply all, cc lee@example.com' in im
    assert labels == ['Send', 'Skip', 'More']                    # Draft and Edit behind More
    # The trigger is still one line under the email at rest.
    assert rest.index(BODY.split('\n')[0]) < rest.index('↩ ')
    for raw in ('thread-call-1', 'call-1@mail.example.com', 'sam@example.com', 'mcp__'):
        assert raw not in rest and raw not in telegram.visible(more) and raw not in im


def test_an_html_body_reads_as_its_text_with_its_breaks(manager):
    html = '<div dir="ltr"><div>Dana,</div><div><br></div><div>Both good &amp; doable.</div><div><br></div><div>Best,<br>Sam</div></div>'
    req, text = held(manager, SEND, {**REPLY_ALL, 'body': html, 'body_format': 'html'})
    shown, _labels, more, *_ = faces(manager, req, text)
    assert 'Dana,\n\nBoth good & doable.\n\nBest,\nSam' in telegram.visible(more or shown)
    assert 'Both good &amp; doable.' in telegram.to_html(shown)
    assert '<div' not in telegram.visible(shown)


# ---------------------------------------------------------------------------------------------
# (2) a held draft call
# ---------------------------------------------------------------------------------------------

def test_held_draft_says_draft_and_shows_the_whole_email(manager):
    req, text = held(manager, DRAFT)
    shown, labels, more, im = assert_whole_email(manager, req, text)
    assert telegram.visible(shown).split('\n', 1)[0] == '📧 Dana Lee'
    assert im.split('\n', 1)[0] == '📧 Dana Lee'
    assert labels[0] == 'Save draft' and 'Send' not in labels
    assert not re.search(r'\bSend\b', telegram.visible(shown).split('\n', 1)[0])
    assert askcard.action_verb(req) == 'Save draft'
    assert referent.is_email(req)


def test_a_revised_draft_keeps_its_mark_and_never_says_send(manager):
    req, _ = held(manager, DRAFT)
    status = dict(req.status)
    status['prepare'] = {**status['prepare'], 'revised': True}
    manager.store.set_state(req.id, 'pending', status=status)
    req = manager.store.get_request(req.id)
    text = asyncio.run(askcard.held_card(manager, req, req.status['confirm']))
    shown, labels, *_ = faces(manager, req, text)
    assert telegram.visible(shown).startswith('📧 Dana Lee ✏️\nRe: Call notes')
    assert labels[0] == 'Save draft'


# ---------------------------------------------------------------------------------------------
# (3) a 5,000-character email
# ---------------------------------------------------------------------------------------------

LONG = 'Dana,\n\n' + '\n\n'.join(
    f'Point {i}: the tagging works for every account and the tier buckets follow from it, so the '
    f'list for week {i} is ready to review.' for i in range(1, 41)) + '\n\nBest,\nSam'


def covers(source, text):
    """Every word of `source`, as often as it occurs, is in `text`."""
    from collections import Counter
    have = Counter(' '.join(telegram.visible(text).replace('…', ' ').split()).split())
    return all(have[w] >= n for w, n in Counter(source.split()).items())


def test_a_5000_character_email_is_short_at_rest_and_whole_on_more(manager):
    assert len(LONG) > 5000
    req, text = held(manager, SEND, {**REPLY_ALL, 'body': LONG},
                     item={'gist': 'Notes from the call. ' * 120})
    later = []
    shown, markup, more, follow = askcard.render_card(text, req.id, 'telegram', req=req, manager=manager,
                                                      more_follow=later)
    im, _ = askcard.deliverable(text, req.id, 'imessage', req=req, manager=manager)
    assert follow == [] and later                                # at rest: one message; the rest on More
    for card in (shown, more):
        assert telegram._u16(telegram.visible(card)) <= askcard.CARD_ROOM
    assert len(telegram.visible(shown).split('\n')[2]) <= 201
    for piece in later:
        assert piece == telegram.visible(piece) and telegram._u16(piece) <= telegram.MAX_LENGTH
    assert covers(LONG, telegram.visible(more) + ' ' + ' '.join(later))   # word for word, nothing dropped
    # iMessage has no length cap here: the whole email in its one text.
    assert LONG in im


@pytest.mark.asyncio
async def test_send_to_approver_sends_one_card_and_keeps_the_rest_for_more(tmp_path, monkeypatch):
    from tests.test_owner_channel import TG, build
    m, channel = build(tmp_path, monkeypatch)
    tid = m.store.create_task('Notes', [])['id']
    req = m.store.create_request(chat_id='owner', sender='Robin', sender_name='Robin', mode='imessage', subject='',
                                 original_message='reply to Dana', summary='reply to Dana', scopes=[], prompt='p',
                                 state='pending', task_id=tid)
    confirm = {'tool': SEND, 'args': {**REPLY_ALL, 'to': 'dana@example.com', 'body': LONG}, 'kind': 'send'}
    m.store.set_state(req.id, 'pending', status={'confirm': confirm})
    req = m.store.get_request(req.id)
    text = await askcard.held_card(m, req, confirm)
    await m.send_to_approver(text, kind='approval', ask=req.id)
    sent = [(t, body, mode, meta) for t, body, mode, meta in channel.sent]
    assert [t for t, *_ in sent] == [TG] and len(sent) == 1           # one card; the rest waits for More
    card = sent[0]
    assert card[3]['telegram_buttons'] and card[3].get('card_for') == f'#{req.id}'
    from inkbox_claude.gate import cardcontract
    opened = cardcontract.render(cardcontract.card_of(card[3]), opened=True)
    assert card[3]['card_more_follow'] == opened.follow
    assert covers(LONG, telegram.visible(opened.text) + ' ' + ' '.join(opened.follow))
    await m.close_all()


# ---------------------------------------------------------------------------------------------
# (4) "put this in my drafts" after Edit
# ---------------------------------------------------------------------------------------------

def _tap_edit(m, req, monkeypatch):
    async def edit_message(chat_id, message_id, text, **kw):
        m.calls['edits'].append((str(chat_id), str(message_id), text))
    monkeypatch.setattr(telegram, 'edit_message', edit_message)
    out = asyncio.run(askcard.tap(m, tap_of(req.id, 'edit')))
    assert out['result'] == 'editing'
    assert m.store.get_request(req.id).status.get('card_edit_at')


def _owner_card(m, tool=SEND, args=None):
    req, _ = make_request(m, key='example-google:msg-call-9', source='cobalt_mail')
    status = dict(req.status)
    status['prepare'] = {**status['prepare'], 'item': {**ITEM, 'key': 'example-google:msg-call-9'}}
    m.store.set_state(req.id, 'running', status=status)
    req = asyncio.run(park(m, m.store.get_request(req.id), tool=tool, args=dict(args or REPLY_ALL)))
    deliver_card(m, req.id, m.send_to_approver.call_args.args[0])
    return m.store.get_request(req.id)


def test_drafts_words_after_edit_make_that_cards_draft_and_rerun_nothing(owner, monkeypatch):
    req = _owner_card(owner)
    _tap_edit(owner, req, monkeypatch)
    owner.decide_request = AsyncMock(return_value={'ok': True})
    owner.execute = AsyncMock()
    s = owner_session(owner)
    assert run(owner, s, 'put this in my drafts')
    assert owner.mail.made == [(DRAFT, REPLY_ALL)]           # exactly the held call
    owner.decide_request.assert_not_awaited()                 # never an edit note
    owner.execute.assert_not_awaited()                        # nothing re-run
    owner.caller.perform.assert_not_awaited()                 # nothing sent
    fresh = owner.store.get_request(req.id)
    assert fresh.state == 'drafted' and 'card_edit_at' not in fresh.status, said(s)
    assert not fresh.status['prepare'].get('revised')
    assert said(s)[-1].startswith(f'I put #{req.id} in your Example email drafts')
    assert owner.calls['edits'][-1][2].endswith('In your drafts. Not sent.')


def test_other_words_after_edit_are_still_an_edit(owner, monkeypatch):
    req = _owner_card(owner)
    _tap_edit(owner, req, monkeypatch)
    owner.decide_request = AsyncMock(return_value={'ok': True})
    assert run(owner, owner_session(owner), 'make it shorter')
    assert owner.decide_request.call_args.args == (req.id, 'edit')
    assert owner.decide_request.call_args.kwargs['note'] == 'make it shorter'
    assert owner.mail.made == []


def test_drafts_words_after_edit_on_a_card_that_is_not_an_email_stay_an_edit(owner, monkeypatch):
    req, _ = make_request(owner, key='example-cal:evt-9', source='calendar')
    args = {'action': 'create', 'summary': 'Planning', 'start_time': '2026-12-14T10:00:00-05:00',
            'end_time': '2026-12-14T10:30:00-05:00', 'attendees': ['dana@example.com'],
            'user_google_email': 'sam@example.com'}
    req = asyncio.run(park(owner, req, tool='mcp__example-google__manage_event', args=args))
    deliver_card(owner, req.id, owner.send_to_approver.call_args.args[0])
    _tap_edit(owner, owner.store.get_request(req.id), monkeypatch)
    owner.decide_request = AsyncMock(return_value={'ok': True})
    assert run(owner, owner_session(owner), 'put this in my drafts')
    assert owner.decide_request.call_args.args == (req.id, 'edit') and owner.mail.made == []


# ---------------------------------------------------------------------------------------------
# (5) make_draft when the held call already is the draft tool
# ---------------------------------------------------------------------------------------------

def test_make_draft_on_a_held_draft_call_makes_it_as_held(owner):
    req = _owner_card(owner, tool=DRAFT)
    assert req.status['confirm']['tool'] == DRAFT
    s = owner_session(owner)
    line = asyncio.run(referent.make_draft(owner, s, req))
    assert owner.mail.made == [(DRAFT, REPLY_ALL)]
    assert line.startswith(f'I put #{req.id} in your Example email drafts') and line.endswith('Nothing was sent.')
    fresh = owner.store.get_request(req.id)
    assert fresh.state == 'drafted' and fresh.status['drafted']['draft_tool'] == DRAFT
    owner.caller.perform.assert_not_awaited()


def test_a_reply_all_draft_read_back_with_the_threads_people_matches():
    content = ('Message ID: msg-1\nSubject: Re: Call notes\nFrom: sam@example.com\nTo: dana@example.com\n'
               'Cc: lee@example.com, kim@example.com\n\n--- BODY ---\n' + BODY)
    assert referent.compare(REPLY_ALL, content, 'thread-call-1') == ['cc is kim@example.com, lee@example.com, '
                                                                     'not lee@example.com']
    no_cc = {k: v for k, v in REPLY_ALL.items() if k != 'cc'}
    assert referent.compare(no_cc, content, 'thread-call-1') == []
    # An empty To line is empty, never the line under it.
    assert referent._field('To: \nCc: lee@example.com', 'To') == ''


def test_draft_call_keeps_a_held_draft_call_whole():
    args = {**REPLY_ALL, 'forward_message_id': 'fwd-1'}
    assert referent.draft_call(DRAFT, args) == (DRAFT, args, '')
    assert referent.draft_call(SEND, REPLY_ALL)[0] == DRAFT


# ---------------------------------------------------------------------------------------------
# (6) an entity-escaped reply header
# ---------------------------------------------------------------------------------------------

ESCAPED = {**REPLY_ALL, 'in_reply_to': '&lt;call-1@mail.example.com&gt;',
           'references': '&lt;call-0@mail.example.com&gt; &amp;lt;call-1@mail.example.com&amp;gt;',
           'body': 'Dana,\n\nTiers &lt; 3 are fine &amp; so is tagging.\n\nBest,\nSam'}


def test_an_escaped_in_reply_to_reaches_the_mail_tool_unescaped(monkeypatch):
    calls = []

    class Box:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def call(self, tool, args):
            calls.append((tool, args))
            return 'Message sent! Message ID: m-1'

    monkeypatch.setattr(jevagent, 'ToolBox', Box)
    result = asyncio.run(jevagent.JevAgent(inkbox_server=None, router=None).perform(SEND, dict(ESCAPED)))
    assert result['ok']
    args = calls[0][1]
    assert args['in_reply_to'] == '<call-1@mail.example.com>'
    assert args['references'] == '<call-0@mail.example.com> <call-1@mail.example.com>'
    assert args['body'] == ESCAPED['body']                    # his approved words are not touched
    # The executor's allowed-call hook does the same for a mail call a run makes itself.
    hook = signature.hook_result({'hookSpecificOutput': {'permissionDecision': 'allow'}}, DRAFT, dict(ESCAPED))
    assert hook['hookSpecificOutput']['updatedInput']['in_reply_to'] == '<call-1@mail.example.com>'
    plain = dict(REPLY_ALL)
    assert mailheaders.clean(SEND, plain) is plain
    assert mailheaders.clean('mcp__host__telegram_send', {'in_reply_to': '&lt;x&gt;'}) == {'in_reply_to': '&lt;x&gt;'}


def test_the_gateway_keeps_a_held_header_exactly_as_given(manager):
    req, _ = held(manager, SEND)
    assert manager.store.get_request(req.id).status['confirm']['args']['in_reply_to'] == '<call-1@mail.example.com>'


def test_a_draft_of_an_escaped_held_reply_gets_the_real_header(owner):
    req = _owner_card(owner, args=ESCAPED)
    assert req.status['confirm']['args']['in_reply_to'] == '&lt;call-1@mail.example.com&gt;'
    asyncio.run(referent.make_draft(owner, owner_session(owner), req))
    made = owner.mail.made[0][1]
    assert made['in_reply_to'] == '<call-1@mail.example.com>' and made['body'] == ESCAPED['body']


# ---------------------------------------------------------------------------------------------
# (7) a phrased description is one grammatical sentence
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('phrase,want', [
    ('A reply would go to Dana Lee in the Call notes thread.', 'A reply would go to Dana Lee in the Call notes thread.'),
    ('a reply would go to Dana Lee.', 'A reply would go to Dana Lee.'),
    ('Dana Lee would get the call notes.', 'Dana Lee would get the call notes.'),
    ('This creates the Planning event on Monday.', 'This creates the Planning event on Monday.'),
    ('accept the planning invite.', 'I would accept the planning invite.'),
    ('Share the folder with Dana.', 'I would share the folder with Dana.'),
    ('I would archive the thread.', 'I would archive the thread.'),
])
def test_would_sentence(phrase, want):
    assert askcard.would_sentence(phrase) == want


def test_a_card_for_an_unknown_call_never_doubles_its_subject(manager):
    manager._phrase_confirmation = AsyncMock(
        return_value='Before I do this, I need your yes: A reply would go to Dana Lee in the Call notes thread.')
    req, _ = make_request(manager, key='example-x:thing-1', source='calendar')
    text = asyncio.run(askcard.held_card(manager, req, {'tool': 'mcp__example__file_note', 'args': {'n': 1}}))
    shown = telegram.visible(ownertext.unfold(text))
    assert 'A reply would go to Dana Lee in the Call notes thread.' in shown
    assert 'I would a' not in shown and 'would a reply' not in shown
