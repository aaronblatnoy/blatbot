"""An email whose tool takes its words as HTML only, and the original of a deal-team task.

The owner, 2026-12-29, shown the card for an email held on a mail tool that names its words "body_html": "the way this
looks is very bad." The card read "Body html:" over the draft's raw tags cut into a short list, and its original was a
login-code email nobody had asked about. Three causes, one test group each:

* the card read a held email's words from "body" and "html_body" only, so this draft had no words, its card broke the
  reply rules and what was left was the call's raw arguments;
* that plain wording showed HTML as HTML, under the argument's own name;
* the task's original was the first hit of a mailbox search for the task's words, though the email the task was made
  from was among the deal's emails with the id the task's own link carries.

Invented people and example.com addresses only; nothing is sent anywhere."""
import asyncio
import json

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, emailcard, heldcall, originals
from tests.test_email_card_whole import REPLY_ALL, faces, held
from tests.test_prepare import make_request, manager, park  # noqa: F401

CRM_SEND = 'mcp__example-crm__crm_send_email'
HTML = ('<p>Hi Dana,</p><p>To close out the letter, can you confirm or change each one?</p>'
        '<ol><li>Fee: $5,000 at signing.</li><li>Term: six months, then month to month.</li>'
        '<li>Tail: 12 months.</li></ol><p>Once you both agree I will send the numbers on.</p><p>Best,<br>Sam</p>')
TEXT = ('Hi Dana,\n\nTo close out the letter, can you confirm or change each one?\n\n'
        '1. Fee: $5,000 at signing.\n2. Term: six months, then month to month.\n3. Tail: 12 months.\n\n'
        'Once you both agree I will send the numbers on.\n\nBest,\nSam')


# ---------------------------------------------------------------------------------------------
# (1) the words of an email, whatever its tool calls them
# ---------------------------------------------------------------------------------------------

def test_html_reads_as_its_text_with_its_paragraphs_and_its_numbered_list():
    assert askcard.html_text(HTML) == TEXT
    assert askcard.html_text('<ul><li>One</li><li>Two &amp; three</li></ul>') == '- One\n- Two & three'
    assert askcard.html_text('No tags here. 1 < 2.') == 'No tags here. 1 < 2.'


def test_a_mail_tool_that_takes_its_words_as_html_only_shows_the_draft_whole_as_text(manager):
    args = {'account_id': '3f0c1a52-0000-4000-8000-000000000001', 'to': ['dana@example.com'],
            'cc': ['lee@example.com'], 'subject': 'Re: Call notes', 'body_html': HTML}
    req, text = held(manager, CRM_SEND, args)
    shown, labels, more, follow, im = faces(manager, req, text)
    for face in (telegram.visible(shown), im):
        assert 'Message:\n' + TEXT in face
        for raw in ('<p>', '<li>', '</ol>', 'Body html', 'body_html', '3f0c1a52'):
            assert raw not in face
    assert 'Send' in labels


def test_the_email_a_call_holds_carries_its_html_words_as_text():
    msg = emailcard.from_call({'to': ['dana@example.com'], 'subject': 'Re: Call notes', 'body_html': HTML})
    assert msg['body'] == TEXT
    assert emailcard.from_call({'to': ['dana@example.com'], 'body': 'Plain words.', 'body_html': HTML})['body'] == 'Plain words.'


# ---------------------------------------------------------------------------------------------
# (2) the plain wording of a call no layout knows
# ---------------------------------------------------------------------------------------------

def test_an_argument_that_only_says_its_words_are_html_is_named_for_the_words():
    assert heldcall.arg_label('body_html') == 'Body' and heldcall.arg_label('htmlBody') == 'Body'
    assert heldcall.arg_label('html') == 'Html' and heldcall.arg_label('merge_method') == 'Merge method'


def test_the_plain_wording_never_shows_html_as_html():
    said = heldcall.call_said('mcp__acme__post_notice', {'board': 'Harbor', 'body_html': HTML}, None, whole=True)
    line = next(x for x in said['inputs'] if x.startswith('Body: '))
    assert 'Hi Dana,' in line and '1. Fee: $5,000 at signing.' in line
    assert '<' not in line and 'html' not in line.lower()


# ---------------------------------------------------------------------------------------------
# (3) the original of a deal-team task
# ---------------------------------------------------------------------------------------------

ITEM_ID = 'AAMkAGVmMDUwOTA2LTE0ZmYtexample+one/two='
ITEM = {'key': 'deal_tasks:work-1:abc', 'title': 'Agree the fee terms with Dana and send them to Lee',
        'mail_subject': 'Agree the fee terms with Dana and send them to Lee', 'deal_slug': 'harbor',
        'mail_vendor': 'outlook', 'when': '2026-12-29T20:50:11Z',
        'mail_link': 'https://mail.example.com/owa/?ItemID=AAMkAGVmMDUwOTA2LTE0ZmYtexample%2Bone%2Ftwo%3D&exvsurl=1'}
# As the deal application lists it: its own id for the email, and the mail site's link to it under web_url.
THEIRS = {'id': 'b85c22ac-0000-4000-8000-00000000abcd', 'subject': 'Re: Harbor opportunity', 'from_name': 'Lee Park',
          'from_email': 'lee@example.com', 'to': ['sam@example.com'], 'cc': [], 'received_at': '2026-12-29T20:50:11Z',
          'web_url': 'https://mail.example.com/owa/?ItemID=AAMkAGVmMDUwOTA2LTE0ZmYtexample%2Bone%2Ftwo%3D&viewmodel=Read',
          'body': 'Sam, can you and Dana settle the three terms so I can finish the letter?'}
EARLIER = {'id': 'AAMkAGVmMDUwOTA2LTE0ZmYtanother', 'subject': 'Re: Harbor opportunity', 'from_name': 'Dana Whitfield',
           'from_email': 'dana@example.com', 'to': ['lee@example.com'], 'received_at': '2026-12-23T19:32:43Z',
           'body': 'An earlier note on the same thread.'}
CODE = {'id': 'AAMkAGVmMDUwOTA2LTE0ZmYtcode', 'title': 'Your sign-in code', 'snippet': 'Your code is 000000',
        'when': '2026-12-29T18:17:42Z', 'who': ''}


def reader(deal_rows, search_rows):
    calls = []

    async def read(tool, args):
        calls.append((tool.rsplit('__', 1)[-1], dict(args)))
        if tool.endswith('__deal_emails'):
            return json.dumps({'emails': deal_rows, 'sources': [], 'as_of': ''})
        return json.dumps({'vendor': 'outlook', 'result': {'items': search_rows}})
    return read, calls


def test_a_tasks_original_is_the_email_its_own_link_points_at_whatever_its_subject():
    read, calls = reader([EARLIER, THEIRS], [CODE])
    att = asyncio.run(originals.deal_email(dict(ITEM), reader=read))
    assert not att.get('missing')
    assert att['email']['subject'] == 'Re: Harbor opportunity' and 'Lee Park' in json.dumps(att['email']['from'])
    assert 'Lee Park <lee@example.com>' in att['text']          # the name and the address came as two fields
    assert 'settle the three terms' in att['email']['body']
    assert [c[0] for c in calls] == ['deal_emails']              # found among the deal's emails: no search


def test_a_search_hit_that_is_neither_its_message_nor_its_subject_is_never_its_original():
    read, calls = reader([EARLIER], [CODE])
    att = asyncio.run(originals.deal_email(dict(ITEM), reader=read))
    assert att.get('missing') and 'sign-in code' not in json.dumps(att)
    assert [c[0] for c in calls] == ['deal_emails', 'source_messages']


def test_a_task_with_no_link_still_finds_the_email_with_its_subject():
    item = {**ITEM, 'mail_link': '', 'mail_subject': 'Harbor opportunity'}
    read, _calls = reader([EARLIER, THEIRS], [])
    att = asyncio.run(originals.deal_email(item, reader=read))
    assert not att.get('missing') and 'Dana Whitfield' in json.dumps(att['email']['from'])   # the first listed
    found, _ = reader([], [{**CODE, 'id': ITEM_ID}])
    assert not asyncio.run(originals.deal_email(dict(ITEM), reader=found)).get('missing')   # the search returned it
