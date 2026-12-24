"""Always allow for sends to an exact target, and for reads (the owner's rule, 2026-12-12): an option for
sends to certain people and for reads that write nothing, easy to change, and never for pull requests or
merges.

* Always allow is offered on a card holding a message to named people (a text, a chat message), never
  on an email (2026-12-18: every email goes out only on his press of Send on its own card, gate/sendpress.py),
  a merge, a deploy, a pull request, a code change, an agent start, a delete, an access request, spending or an
  account setting.
* His tap makes a rule named in plain words ("texts to Dana Lee"); the next message of that kind to
  that exact set goes out with no card and one notice: the whole message laid out as its
  card, marked as sent under the rule, with one button that removes the rule. A rule row for emails,
  even one written before that day, covers nothing.
* One more recipient, another person, another kind of message, the person inside a group chat (and
  the reverse) and a request from anyone else are asked as before; so is a send whose prepared-write
  check fails.
* `add` refuses and `covers` / `covering_send` give nothing for every excluded class, even for a rule
  row written by hand.
* The remove button, the console and his words each take a rule away, and the next send is asked again.
* Reads: a tool whose own server's word comes before its read verb is a read (vercel_list_deployments);
  a read-looking name with a changing word is still a write; a read or an unknown step can be always
  allowed for that one tool only, and that rule never lets through a send, a merge, a delete, access,
  spending or an account setting.

Invented people and example.com addresses only; nothing is sent anywhere."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import accesscmd, alwaysrules, askcard, callclass, codework, permhook, prepare, suggestions
from inkbox_claude.gate import ownerroute, workactions
from inkbox_claude.gate.callclass import HELD, READ, STEP
from tests.test_always_draft import settle_tasks
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_prepare import check, manager  # noqa: F401

SEND = 'mcp__example-google__send_gmail_message'
REPLY = 'mcp__example-google__reply_gmail_message'
OTHER_MAIL = 'mcp__other-google__send_gmail_message'
TEXT = 'mcp__host__imessage_send'
TG = 'mcp__host__telegram_send'
WHATSAPP = 'mcp__inkbox__inkbox_send_whatsapp'
DANA = 'Dana Lee <dana.lee@example.com>'
SAM = 'Sam Ortiz <sam.ortiz@example.com>'
KIM = 'kim.park@example.com'
BODY = 'Hi Dana,\n\nThe walkthrough is Thursday at ten. I will bring the floor plan.\n\nThanks'
EMAIL = {'user_google_email': 'owner@example.org', 'to': DANA, 'subject': 'Venue walkthrough', 'body': BODY}
DANA_PHONE = '+15555550123'
MSG = {'chat': DANA_PHONE, 'name': 'Dana Lee', 'text': BODY}
ITEM = {'key': 'example-google:msg-walk', 'title': 'Venue walkthrough', 'detail': DANA,
        'gist': 'When is the walkthrough?'}
GROUP = '-1009876543210'
GROUP_ITEM = {'key': f'{GROUP}:77', 'title': 'Rosa Vance: when do we ship the tracker?', 'detail': 'Tracker Team',
              'gist': 'when do we ship the tracker?'}


class FakeStore:
    def __init__(self):
        self.values = {}

    def settings(self):
        return dict(self.values)

    def set_setting(self, name, value):
        self.values[name] = value


def tool_req(**status):
    return SimpleNamespace(id=7, status=status, schedule_id=None, chat_id='owner', scopes=[], mode='telegram',
                           sender='telegram:1', prompt='', original_message='', summary='')


def labels_of(markup):
    return [b['text'] for row in markup or [] for b in row]


async def _park(m, req, tool, args):
    m.store.set_state(req.id, 'running')
    assert check(m, req, tool, args)[0] == 'deny'
    await prepare.finish(m, req, {'ok': True, 'outcome': 'quiet'})
    await settle_tasks()


def held(m, tool=TEXT, args=None, *, source='cobalt_mail', item=None, n=1):
    """Prepared work holding `tool` with `args`: what he gets (a card or a notice) is the newest
    send_to_approver call. Returns the request as it is now."""
    item = dict(item or ITEM)
    item['key'] = f"{item['key']}-{n}"
    tasks = suggestions._rows(m.store, 'SELECT id FROM tasks WHERE title=?', ('Prepared actions',))
    tid = tasks[0]['id'] if tasks else m.store.create_task('Prepared actions', [])['id']
    req, reason = m.store.create_prepared_request(
        source=source, item=item, task='Answer them.', kind='reply',
        prompt=prepare.prompt_for(source, item, 'Answer them.'), scopes=prepare.standing_scopes(),
        task_id=tid, limit=100)
    assert req is not None, reason
    asyncio.run(_park(m, req, tool, dict(args or MSG)))
    return m.store.get_request(req.id)


def last(m):
    call = m.send_to_approver.call_args
    return call.args[0], call.kwargs


def tap_always(m, req, msg_id='55'):
    text = m.send_to_approver.call_args.args[0]
    deliver_card(m, req.id, text, msg_id=msg_id)

    async def go():
        out = await askcard.tap(m, tap_of(req.id, 'always', msg_id=msg_id, text=text))
        await settle_tasks()
        return out
    return asyncio.run(go())


@pytest.fixture
def owner(cards, monkeypatch):
    monkeypatch.setattr(ownerroute, 'telegram_ready', lambda m: True)     # his updates chat is Telegram
    cards.performed = []

    async def perform(tool, args):
        cards.performed.append((tool, dict(args)))
        return {'ok': True, 'summary': 'Sent'}
    cards.caller.perform = perform
    return cards


# ---------------------------------------------------------------------------------------------
# (1) where Always allow is offered
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('tool,args', [
    (TEXT, {'chat': '+15555550123', 'name': 'Dana Lee', 'text': 'On my way'}),
    (TG, {'chat': '@dana_lee_example', 'text': 'On my way'}),
    (TG, {'chat': GROUP, 'text': 'Shipping Friday'}),
    (WHATSAPP, {'to': '+15555550123', 'text': 'On my way'}),
])
def test_always_allow_is_offered_on_a_message_to_named_people(tool, args):
    assert callclass.classify(tool, args).held
    assert alwaysrules.offer(tool, args)
    assert alwaysrules.send_target(tool, args) is not None


EXCLUDED = [
    ('an email to named people', SEND, {'to': [DANA, SAM], 'cc': KIM, 'subject': 'Plan', 'body': 'Hi all'}),
    ('an email on another mail connection', OTHER_MAIL, {'to': DANA, 'body': 'Hi'}),
    ('an email from the assistant', 'mcp__inkbox__inkbox_send_email', {'to': DANA, 'subject': 'Hi', 'body': 'Hi'}),
    ('reply all, no recipients on the call', REPLY, {'thread_id': 'thread-walk', 'body': 'Thanks all'}),
    ('reply all, flagged', SEND, {'to': DANA, 'reply_all': True, 'body': 'Thanks all'}),
    ('a recipient that is only a name', SEND, {'to': 'Dana Lee', 'body': 'Hi'}),
    ('the person who asked, by a word', 'mcp__host__send_message', {'to': 'requester', 'text': 'Done'}),
    ('merge', codework.MERGE_TOOL, {'repo': 'example/app', 'pr': 'https://github.com/example/app/pull/4'}),
    ('merge a pull request', 'mcp__gh__merge_pull_request', {'pull_number': 4}),
    ('deploy', 'mcp__vercel-cobalt__vercel_deploy', {'project': 'site'}),
    ('redeploy', 'mcp__coolify__redeploy_project', {'uuid': 'p1'}),
    ('open a pull request', 'mcp__gh__create_pull_request', {'title': 'Fix', 'head': 'fix', 'base': 'main'}),
    ('code change', codework.CHANGE_TOOL, {'repo': 'example/app', 'brief': 'Fix the header'}),
    ('agent start', workactions.START_AGENT, {'brief': 'Build the page'}),
    ('delete', 'mcp__drive__delete_drive_file', {'file_id': 'f1'}),
    ('delete a message', 'mcp__example-google__delete_message', {'message_id': 'm1'}),
    ('access request', 'mcp__host__request_access', {'access': ['drive'], 'why': 'to read the plan'}),
    ('access grant', 'mcp__drive__set_drive_file_permissions', {'email': KIM, 'role': 'writer'}),
    ('access, by action', 'mcp__x__widget_manage', {'action': 'grant', 'email': KIM}),
    ('spending', 'mcp__runpod__create-pod', {'gpu': 'A100'}),
    ('account settings', 'mcp__auth0__auth0_update_application', {'name': 'app'}),
    ('a campaign send', 'mcp__plugin_apollo_apollo__apollo_emailer_messages_send_now', {'id': 'c1'}),
    ('a discussion post', 'mcp__brightspace__bs_post_discussion', {'body': 'My answer'}),
]


@pytest.mark.parametrize('why,tool,args', EXCLUDED, ids=[e[0] for e in EXCLUDED])
def test_always_allow_is_never_offered_and_never_made_for_the_excluded(why, tool, args):
    store = FakeStore()
    assert not alwaysrules.offer(tool, args)
    assert alwaysrules.add(store, tool, args) is None
    assert alwaysrules.rules(store) == []


def test_no_always_allow_button_on_a_merge_card_or_a_reply_all_card(owner):
    for tool, args in [(codework.MERGE_TOOL, {'repo': 'example/app', 'pr': 'https://github.com/example/app/pull/4'}),
                       (REPLY, {'thread_id': 'thread-walk', 'body': 'Thanks all'})]:
        assert not alwaysrules.offer(tool, args)
    # A text to a named person: the card he gets carries the button, after Edit as before.
    req = held(owner)
    _text, kw = last(owner)
    assert req.state == 'pending' and owner.performed == []
    shown, markup, _, _ = askcard.render_card(_text, req.id, 'telegram', always=True, req=req, manager=owner)
    assert 'Always allow' in labels_of(markup)


# ---------------------------------------------------------------------------------------------
# (2) his tap makes the rule; the next send to that set goes with one notice
# ---------------------------------------------------------------------------------------------

def test_his_tap_makes_a_rule_and_the_next_text_goes_with_one_notice(owner):
    first = held(owner, n=1)
    out = tap_always(owner, first)
    assert out['result'] == 'approved'
    assert owner.calls['answers'][-1] == 'Always allowed: texts to Dana Lee'
    assert owner.performed == [(TEXT, MSG)]                      # this one went, as his yes sends it
    rules = alwaysrules.rules(owner.store)
    assert [r['label'] for r in rules] == ['texts to Dana Lee']
    assert rules[0]['what'] == 'send' and rules[0]['to'] == ['Dana Lee'] and rules[0]['message'] == 'text'
    assert 'target' not in rules[0] and DANA_PHONE not in json.dumps(rules)

    cards_before = owner.send_to_approver.await_count
    nxt = dict(MSG, text='Hi Dana,\n\nThe floor plan is attached.\n\nThanks')
    second = held(owner, args=nxt, n=2)
    assert owner.performed[-1] == (TEXT, nxt)                     # sent, no card waited for
    assert second.state != 'pending'
    assert owner.send_to_approver.await_count == cards_before + 1  # exactly one message: the notice
    text, kw = last(owner)
    seen = telegram.visible(text)
    assert 'Hi Dana,\n\nThe floor plan is attached.\n\nThanks' in seen       # the whole message
    assert seen.rstrip().endswith('Sent · always allowed: texts to Dana Lee')
    assert labels_of(kw.get('buttons')) == ['Stop always allowing']
    for raw in ('owner@example.org', 'mcp__', str(rules[0]['id']) + ':'):
        assert raw not in seen
    # Laid out as its card: the card he would have had is the notice without its mark, and without asking him.
    card = askcard.render_card(held_card_text(owner, second), second.id, 'telegram', req=second, manager=owner)[0]
    assert telegram.visible(card) == 'Approval needed: ' + seen.rsplit('\n\n', 1)[0]


def test_on_imessage_the_notice_is_the_whole_message_with_no_button(owner, monkeypatch):
    monkeypatch.setattr(ownerroute, 'telegram_ready', lambda m: False)
    alwaysrules.add(owner.store, TEXT, {'chat': DANA_PHONE, 'name': 'Dana Lee', 'text': 'x'})
    req = held(owner, n=8)
    assert owner.performed == [(TEXT, MSG)] and req.state != 'pending'
    assert owner.send_to_approver.await_count == 1
    text, kw = last(owner)
    assert BODY in text and text.endswith('Sent · always allowed: texts to Dana Lee')
    assert not kw.get('buttons')


def test_a_send_under_a_rule_that_fails_is_still_said(owner):
    async def perform(tool, args):
        owner.performed.append((tool, dict(args)))
        return {'ok': False, 'summary': 'Error: mailbox refused the message'}
    owner.caller.perform = perform
    alwaysrules.add(owner.store, TEXT, {'chat': DANA_PHONE, 'name': 'Dana Lee', 'text': 'x'})
    held(owner, n=9)
    said = [c.args[0] for c in owner.send_to_approver.call_args_list]
    assert any('Sent · always allowed' in telegram.visible(s) for s in said)
    # Said once, as the approved write that failed, with why in the tool's own words (gate/failedwrite.py).
    failed = [s for s in said if s.startswith('The message you approved was not sent')]
    assert len(failed) == 1 and 'Why: mailbox refused the message' in failed[0]
    assert 'The approved action could not finish.' not in said


def held_card_text(m, req):
    return asyncio.run(prepare.ask_text(m, req, req.status['confirm']))


def test_no_rule_covers_an_email_and_a_long_text_goes_whole(owner):
    store = owner.store
    assert alwaysrules.add(store, SEND, {'to': [DANA, SAM], 'cc': KIM, 'body': 'x'}) is None
    forged = {'id': 7, 'tool': SEND, 'kind': 'send', 'channel': 'email', 'via': 'example-google',
              'target': ['dana.lee@example.com', 'sam.ortiz@example.com'], 'names': ['Dana Lee', 'Sam Ortiz']}
    alwaysrules._save(store, [forged])           # a rule for emails written before 2026-12-18
    assert alwaysrules.covering_send(store, SEND, {'to': SAM, 'body': 'y'}) is None
    assert alwaysrules.covering_send(store, SEND, {'to': DANA, 'body': 'y'}) is None
    alwaysrules._save(store, [])
    alwaysrules.add(store, TEXT, {'chat': DANA_PHONE, 'name': 'Dana Lee', 'text': 'x'})
    long_body = '\n\n'.join(f'Paragraph {i}: ' + 'the venue plan, the floor plan and the caterer. ' * 12
                            for i in range(12))
    req = held(owner, args=dict(MSG, text=long_body), n=3)
    assert owner.performed[-1][1]['text'] == long_body
    pieces = [c.args[0] for c in owner.send_to_approver.call_args_list[-4:]]
    together = '\n'.join(telegram.visible(p) for p in pieces)
    for i in range(12):
        assert f'Paragraph {i}: ' in together                   # never cut, never summarized
    assert req.state != 'pending'


def test_a_text_and_a_chat_message_rule_name_the_person_and_the_group():
    store = FakeStore()
    t = alwaysrules.add(store, TEXT, {'chat': '+15555550123', 'name': 'Dana Lee', 'text': 'hi'})
    assert t['label'] == 'texts to Dana Lee'
    req = tool_req(feed_source='cobalt_chat', prepare={'item': GROUP_ITEM})
    g = alwaysrules.add(store, TG, {'chat': GROUP, 'text': 'Shipping Friday'}, req=req)
    assert g['label'] == 'messages to Tracker Team'
    assert alwaysrules.covering_send(store, TEXT, {'chat': '(555) 555-0123', 'text': 'again'})
    assert alwaysrules.covering_send(store, TG, {'chat': GROUP, 'text': 'again'})
    # His own task, no chat item on it: the group's known title, never its id.
    titled = FakeStore()
    titled.group_title = lambda chat: 'Tracker Team' if chat == f'tg:{GROUP}' else ''
    m = SimpleNamespace(store=titled)
    row = alwaysrules.add(titled, TG, {'chat': GROUP, 'text': 'Shipping Friday'}, req=tool_req(), manager=m)
    assert row['label'] == 'messages to Tracker Team' and GROUP not in json.dumps(alwaysrules.rules(titled))


# ---------------------------------------------------------------------------------------------
# (3) everything else is asked
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('why,tool,args', [
    ('one more recipient', TEXT, {'chat': [DANA_PHONE, '+15555550188'], 'text': 'Hi'}),
    ('a different person', TEXT, {'chat': '+15555550188', 'text': 'Hi'}),
    ('another kind of message', WHATSAPP, {'to': DANA_PHONE, 'text': 'Hi'}),
    ('an email to them', SEND, {'to': DANA, 'body': 'Hi'}),
    ('reply all from the thread', REPLY, {'thread_id': 'thread-walk', 'body': 'Hi'}),
])
def test_anything_but_that_set_is_not_covered(why, tool, args):
    store = FakeStore()
    assert alwaysrules.add(store, TEXT, {'chat': DANA_PHONE, 'name': 'Dana Lee', 'text': 'x'})
    assert alwaysrules.covering_send(store, tool, args) is None


def test_a_person_rule_never_covers_their_group_and_the_reverse():
    store = FakeStore()
    alwaysrules.add(store, TG, {'chat': '@dana_lee_example', 'text': 'hi'})
    assert alwaysrules.covering_send(store, TG, {'chat': GROUP, 'text': 'hi all'}) is None
    store = FakeStore()
    alwaysrules.add(store, TG, {'chat': GROUP, 'text': 'hi all'})
    assert alwaysrules.covering_send(store, TG, {'chat': '@dana_lee_example', 'text': 'hi'}) is None
    # A Telegram user and a group whose id ends in the same digits stay apart.
    store = FakeStore()
    alwaysrules.add(store, TG, {'chat': '9875550110', 'text': 'hi'})
    assert alwaysrules.covering_send(store, TG, {'chat': GROUP, 'text': 'hi all'}) is None
    # A group text to two numbers is not the text to one of them, and the reverse.
    store = FakeStore()
    alwaysrules.add(store, WHATSAPP, {'to': ['+15555550123', '+15555550188'], 'text': 'hi all'})
    assert alwaysrules.covering_send(store, WHATSAPP, {'to': '+15555550123', 'text': 'hi'}) is None
    store = FakeStore()
    alwaysrules.add(store, WHATSAPP, {'to': '+15555550123', 'text': 'hi'})
    assert alwaysrules.covering_send(store, WHATSAPP, {'to': ['+15555550123', '+15555550188'], 'text': 'x'}) is None


def test_with_a_rule_another_set_is_still_a_card(owner):
    alwaysrules.add(owner.store, TEXT, {'chat': DANA_PHONE, 'name': 'Dana Lee', 'text': 'x'})
    req = held(owner, args=dict(MSG, chat='+15555550188'), n=4)
    assert req.state == 'pending' and owner.performed == []
    text, kw = last(owner)
    assert 'Sent · always allowed' not in telegram.visible(text)


def test_a_request_from_someone_else_gets_nothing_from_a_rule(owner, monkeypatch):
    alwaysrules.add(owner.store, TEXT, {'chat': DANA_PHONE, 'name': 'Dana Lee', 'text': 'x'})
    someone = SimpleNamespace(id=41, status={'confirm': {'tool': TEXT, 'args': MSG, 'kind': 'send'}},
                              schedule_id=None, chat_id='tg:700555', summary='', prompt='')
    monkeypatch.setattr(owner, '_own_task', lambda r: False)
    assert owner._send_rule(someone, someone.status) is None
    monkeypatch.setattr(owner, '_own_task', lambda r: True)
    assert owner._send_rule(someone, someone.status)['label'] == 'texts to Dana Lee'
    emailed = SimpleNamespace(**{**vars(someone), 'status': {'confirm': {'tool': SEND, 'args': EMAIL, 'kind': 'send'}}})
    assert owner._send_rule(emailed, emailed.status) is None        # an email is never sent under a rule
    scheduled = SimpleNamespace(**{**vars(someone), 'schedule_id': 3})
    assert owner._send_rule(scheduled, someone.status) is None


# ---------------------------------------------------------------------------------------------
# (4) the prepared-write check stays in front
# ---------------------------------------------------------------------------------------------

def _verdict(completes, why):
    async def ask_model(system, data):
        return json.dumps({'completes': completes, 'why': why})
    return ask_model


@pytest.mark.parametrize('completes,why', [(False, 'it promises the work for later'), (None, '')])
def test_a_send_whose_check_does_not_pass_is_not_sent_under_the_rule(owner, monkeypatch, completes, why):
    alwaysrules.add(owner.store, TEXT, {'chat': DANA_PHONE, 'name': 'Dana Lee', 'text': 'x'})
    monkeypatch.setenv('PREPARE_CHECK', '1')
    from inkbox_claude.gate import settings
    settings.invalidate()
    if completes is None:
        async def ask_model(system, data):
            raise RuntimeError('model down')         # no verdict: let through to a card, never sent
    else:
        ask_model = _verdict(completes, why)
    monkeypatch.setattr(prepare, 'ask_model', ask_model)
    redone = []
    monkeypatch.setattr(prepare, '_reprepare', lambda m, r, status, **k: redone.append(k))
    req = held(owner, n=5)
    assert owner.performed == []
    if completes is None:
        assert req.state == 'pending'                # asked with its card, as today
        assert 'Sent · always allowed' not in telegram.visible(last(owner)[0])
    else:
        assert redone == [{'check_note': why}]       # prepared again with the reason, as today
        assert not any('Sent · always allowed' in telegram.visible(c.args[0])
                       for c in owner.send_to_approver.call_args_list)


# ---------------------------------------------------------------------------------------------
# (5) never for the excluded classes, even with a forged rule row
# ---------------------------------------------------------------------------------------------

FORGED = [
    ('an email', SEND, {'to': DANA, 'body': 'Hi'}),
    ('merge', codework.MERGE_TOOL, {'repo': 'example/app', 'pr': 'https://github.com/example/app/pull/4'}),
    ('merge a pull request', 'mcp__gh__merge_pull_request', {'pull_number': 4}),
    ('deploy', 'mcp__vercel-cobalt__vercel_deploy', {'project': 'site'}),
    ('open a pull request', 'mcp__gh__create_pull_request', {'title': 'Fix'}),
    ('code change', codework.CHANGE_TOOL, {'brief': 'Fix'}),
    ('agent start', workactions.START_AGENT, {'brief': 'Build'}),
    ('delete', 'mcp__drive__delete_drive_file', {'file_id': 'f1'}),
    ('access', 'mcp__drive__set_drive_file_permissions', {'email': KIM}),
    ('access request', 'mcp__host__request_access', {'access': ['drive']}),
    ('spending', 'mcp__runpod__create-pod', {'gpu': 'A100'}),
    ('account settings', 'mcp__auth0__auth0_update_application', {'name': 'app'}),
]


@pytest.mark.parametrize('why,tool,args', FORGED, ids=[f[0] for f in FORGED])
def test_add_refuses_and_covers_is_false_even_with_a_forged_row(why, tool, args):
    store = FakeStore()
    assert alwaysrules.add(store, tool, args) is None
    forged = [{'id': i + 1, 'tool': tool, 'kind': kind} for i, kind in enumerate(('own', 'write', 'read', 'send'))]
    forged.append({'id': 9, 'tool': tool, 'kind': 'send', 'channel': 'email', 'via': callclass.server_of(tool) or tool,
                   'target': ['dana.lee@example.com'], 'names': ['Dana Lee']})
    store.values[alwaysrules.KEY] = json.dumps(forged)
    for verdict in {callclass.classify(tool, args), callclass.classify(tool, args, owner_task=True)}:
        assert not alwaysrules.covers(store, tool, verdict, args)
    assert alwaysrules.covering_send(store, tool, args) is None
    # In prepared work the forged row lets nothing through: the call is held as the prepared write.
    r = tool_req(feed_source='mail', prepare={'item': {'key': 'k'}, 'work': {}})
    m = SimpleNamespace(store=store)
    held_calls = []
    store.hold_prepared_call = lambda *a, **k: held_calls.append(a) or True
    store.get_request = lambda rid: r
    d, _reason, _kind = permhook.decide(r, tool, args, [tool], from_owner=True, protected=[], manager=m,
                                       confirm_sends=True, owner_handle=lambda *a: False)
    assert d == 'deny'


# ---------------------------------------------------------------------------------------------
# (6) taking a rule away: the button, the console, his words
# ---------------------------------------------------------------------------------------------

def _notice_tap(m, rule_id, msg_id='88'):
    t = {'id': 'cb-off', 'from_id': OWNER_TG, 'is_bot': False, 'chat_id': OWNER_TG, 'chat_type': 'private',
         'message_id': msg_id, 'text': '', 'data': f'always:off:{rule_id}'}
    return asyncio.run(alwaysrules.tap(m, t))


def _console_remove(m, rule_id):
    from inkbox_claude.console import routes

    class Req:
        app = {'console.gateway': SimpleNamespace(sessions=m)}

        async def json(self):
            return {'id': rule_id}
    resp = asyncio.run(routes.post_always_rules_remove(Req()))
    return json.loads(resp.body)


def _chat_remove(m, words):
    cmd = accesscmd.match(words, m.store)
    assert cmd and cmd['action'] == 'always_remove'
    return accesscmd._handle(m.store, SimpleNamespace(**cmd))


@pytest.mark.parametrize('how', ['button', 'console', 'words'])
def test_each_way_of_removing_a_rule_makes_the_next_send_asked(owner, how):
    row = alwaysrules.add(owner.store, TEXT, {'chat': DANA_PHONE, 'name': 'Dana Lee', 'text': 'x'}, req=None)
    sent = held(owner, n=6)
    assert sent.state != 'pending' and owner.performed               # under the rule
    if how == 'button':
        stranger = {'id': 'cb-x', 'from_id': '700999', 'is_bot': False, 'chat_id': '700999', 'chat_type': 'private',
                    'message_id': '88', 'text': '', 'data': f'always:off:{row["id"]}'}
        assert asyncio.run(alwaysrules.tap(owner, stranger))['result'] == 'refused'
        assert alwaysrules.rules(owner.store)
        out = _notice_tap(owner, row['id'])
        assert out['result'] == 'removed' and owner.calls['answers'][-1] == 'Asking again for: texts to Dana Lee'
        assert _notice_tap(owner, row['id'])['result'] == 'already'
    elif how == 'console':
        out = _console_remove(owner, row['id'])
        assert out['removed']['label'] == 'texts to Dana Lee' and out['rules'] == []
        assert DANA_PHONE not in json.dumps(out)
    else:
        assert _chat_remove(owner, 'stop always allowing texts to Dana') == 'Asking again for: texts to Dana Lee.'
    assert alwaysrules.rules(owner.store) == []
    before = len(owner.performed)
    again = held(owner, n=7)
    assert again.state == 'pending' and len(owner.performed) == before   # asked again, with its card


def test_the_list_names_every_rule_in_plain_words():
    store = FakeStore()
    alwaysrules.add(store, 'mcp__docs__modify_doc_text', {})
    alwaysrules.add(store, TEXT, {'chat': DANA_PHONE, 'name': 'Dana Lee', 'text': 'x'})
    alwaysrules.add(store, 'mcp__x__frobnicate_widget', {})
    text = alwaysrules.list_text(store)
    assert 'texts to Dana Lee' in text and 'Frobnicate widget' in text.replace('frobnicate', 'Frobnicate')
    assert DANA_PHONE not in text


# ---------------------------------------------------------------------------------------------
# (7) the existing step rules are as before
# ---------------------------------------------------------------------------------------------

def test_step_rules_behave_as_before():
    store = FakeStore()
    row = alwaysrules.add(store, 'mcp__docs__modify_doc_text', {})
    assert row['kind'] == 'own' and row['label'] == 'Docs modify doc text: changes in your own space'
    assert alwaysrules.covers(store, 'mcp__docs__modify_doc_text', callclass.classify('mcp__docs__modify_doc_text', {}))
    assert not alwaysrules.covers(store, 'mcp__docs__create_doc', callclass.classify('mcp__docs__create_doc', {}))
    w = alwaysrules.add(store, 'mcp__x__frobnicate_widget', {})
    assert w['kind'] == 'write' and w['label'] == 'X frobnicate widget: changes'
    assert alwaysrules.add(store, 'mcp__host__set_followup', {}) is None          # the assistant's own tools
    assert alwaysrules.covering_send(store, 'mcp__docs__modify_doc_text', {}) is None


# ---------------------------------------------------------------------------------------------
# reads
# ---------------------------------------------------------------------------------------------

READS = ['mcp__vercel-cobalt__vercel_list_deployments', 'mcp__cobalt-crm__crm_list_users',
         'mcp__analytics-admin__ga_get_property', 'mcp__cobaltiq__iq_search_funds', 'mcp__quickbooks__qb_list_reports',
         'mcp__vercel-cobalt__vercel_get_deployment_logs', 'mcp__example__list_cancelled_orders']
WRITES = ['mcp__quickbooks__qb_run_report', 'mcp__vercel-cobalt__vercel_create_deployment',
          'mcp__vercel-cobalt__vercel_list_and_delete', 'mcp__vercel-cobalt__vercel_cancel_deployment',
          'mcp__vercel-cobalt__vercel_redeploy', 'mcp__vercel-cobalt__vercel_deploy',
          'mcp__cobalt-crm__crm_list_and_send', 'mcp__cobalt-crm__crm_set_users', 'mcp__analytics-admin__ga_update_property',
          'mcp__cobaltiq__iq_search_and_add_funds']


@pytest.mark.parametrize('tool', READS)
def test_a_server_named_before_its_read_verb_is_a_read(tool):
    v = callclass.classify(tool, {}, read_scope_tools=callclass.registry_read_tools())
    assert v.cls == READ, v
    assert prepare.is_read(tool, {})


@pytest.mark.parametrize('tool', WRITES)
def test_a_read_looking_name_with_a_changing_word_is_still_a_write(tool):
    v = callclass.classify(tool, {}, read_scope_tools=callclass.registry_read_tools())
    assert v.cls != READ, v
    assert not prepare.is_read(tool, {})


def test_changing_arguments_keep_a_read_name_a_write():
    tool = 'mcp__vercel-cobalt__vercel_list_deployments'
    assert callclass.classify(tool, {'action': 'delete'}).cls == HELD
    assert callclass.classify('mcp__cobalt-crm__crm_list_users', {'mark_as_read': True}).cls != READ


def test_the_deployment_listing_is_not_held_anywhere():
    tool = 'mcp__vercel-cobalt__vercel_list_deployments'
    args = {'limit': 10}
    # Someone else's request, his own task, and prepared work: it runs, no card.
    from tests.test_call_classes import FakeManager, decide, req as plain_req
    assert decide(tool, args, from_owner=False, manager=FakeManager(owner=False))[0] == 'allow'
    assert decide(tool, args, from_owner=True)[0] == 'allow'
    r = plain_req(feed_source='mail', prepare={'item': {'key': 'k'}, 'work': {}})
    m = FakeManager()
    m.store.hold_prepared_call = lambda *a, **k: pytest.fail('a read was held')
    m.store.get_request = lambda rid: r
    assert decide(tool, args, request=r, manager=m)[0] == 'allow'


def test_a_read_needs_no_always_rule_it_is_always_allowed():
    # The tool table (gate/toolclass.py): a read is always allowed, so no card asks about one, no Always button is
    # offered for one and nothing is stored for one.
    store = FakeStore()
    tool = 'mcp__vercel-cobalt__vercel_list_deployments'
    assert not alwaysrules.offer(tool, {})
    row = alwaysrules.add(store, tool, {})
    assert row['kind'] == 'read' and row['label'] == 'Vercel Cobalt vercel list deployments: reads'
    assert alwaysrules.rules(store) == []
    from inkbox_claude.gate import toolclass
    assert toolclass.permission_of(tool, {}).value == toolclass.ALLOW
    # The same tool asked to change something is not covered by a read rule.
    assert not alwaysrules.covers(store, tool, callclass.classify(tool, {'action': 'delete'}), {'action': 'delete'})


@pytest.mark.parametrize('why,tool,args', [
    ('a send', 'mcp__playwright__browser_click', {'element': 'Send', 'ref': 'e1'}),
    ('a merge', 'mcp__x__widget_manage', {'action': 'merge'}),
    ('a delete', 'mcp__x__widget_manage', {'action': 'delete'}),
    ('access', 'mcp__x__widget_manage', {'action': 'grant'}),
    ('spending', 'mcp__x__widget_manage', {'action': 'purchase'}),
    ('an account setting', 'mcp__x__widget_manage', {'action': 'rotate token'}),
])
def test_an_unknown_step_rule_never_lets_a_held_call_of_that_tool_through(why, tool, args):
    store = FakeStore()
    plain = {'ref': 'e2', 'element': 'Open the menu'} if 'browser' in tool else {}
    unknown = callclass.classify(tool, plain)
    assert unknown.cls == STEP and alwaysrules.offer(tool, plain)
    row = alwaysrules.add(store, tool, plain)
    assert row and row['kind'] == 'write'
    assert alwaysrules.covers(store, tool, unknown, plain)
    v = callclass.classify(tool, args)
    assert v.held, v
    assert not alwaysrules.covers(store, tool, v, args)
    assert not alwaysrules.offer(tool, args) or alwaysrules.send_target(tool, args) is not None
    assert alwaysrules.covering_send(store, tool, args) is None


def test_his_own_task_paused_on_a_text_goes_on_under_the_rule(owner, monkeypatch):
    """A run of his own paused on a held text: under the rule the run goes on as his yes would let it,
    he gets the notice, and no "I need your yes" line."""
    from unittest.mock import AsyncMock
    alwaysrules.add(owner.store, TEXT, {'chat': '+15555550123', 'name': 'Dana Lee', 'text': 'x'})
    tid = owner.store.create_task('Texts', [])['id']
    req = owner.store.create_request(chat_id='owner', sender='owner', sender_name='Owner', mode='telegram',
                                     subject='', original_message='text Dana I am on my way', summary='Text Dana',
                                     scopes=[], prompt='text Dana I am on my way', state='running', task_id=tid)
    monkeypatch.setattr(owner, '_own_task', lambda r: True)
    owner.execute = AsyncMock(return_value='')
    args = {'chat': '+15555550123', 'name': 'Dana Lee', 'text': 'On my way, ten minutes out.'}
    status = {'confirm': {'tool': TEXT, 'args': args, 'kind': 'send', 'about': ['+15555550123']},
              'deferred': {'id': 'call-1', 'kind': 'send', 'name': TEXT, 'session_id': 'session-1'}, 'ok': False}

    async def go():
        await owner.ask_confirmation(owner.store.get_request(req.id), status)
        await settle_tasks()
    asyncio.run(go())
    fresh = owner.store.get_request(req.id)
    assert fresh.status['deferred_decision'] == {'id': 'call-1', 'allow': True}
    owner.execute.assert_awaited()                       # the paused run goes on and sends it itself
    text, kw = last(owner)
    seen = telegram.visible(text)
    assert 'On my way, ten minutes out.' in seen and seen.endswith('Sent · always allowed: texts to Dana Lee')
    assert labels_of(kw.get('buttons')) == ['Stop always allowing'] and '+15555550123' not in seen
    # Another number for the same name is asked with its card.
    other = dict(status, confirm={**status['confirm'], 'args': dict(args, chat='+15555550188')})
    req2 = owner.store.create_request(chat_id='owner', sender='owner', sender_name='Owner', mode='telegram',
                                      subject='', original_message='text Dana', summary='Text Dana', scopes=[],
                                      prompt='text Dana', state='running', task_id=tid)
    asyncio.run(owner.ask_confirmation(owner.store.get_request(req2.id), other))
    assert owner.store.get_request(req2.id).state == 'pending'
