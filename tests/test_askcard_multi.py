"""Several cards for one piece of work (prepare.ask_family): each held write its own #N and card,
decided on its own; a write marked as needing the one before it waits for it and is withdrawn when
that one is rejected; performing stays exact and once per card. Fictional people only."""
import asyncio
import re

import pytest

from inkbox_claude.gate import askcard, prepare
from tests.test_prepare import ARGS, WRITE, check, make_request, manager  # noqa: F401
from tests.test_prepare import pressed_send  # noqa: E402

INVITE = 'mcp__example-google__manage_event'
INVITE_ARGS = {'action': 'create', 'summary': 'Round 2', 'attendees': ['casey@example.org'],
               'start_time': '2026-12-10T10:30:00-05:00', 'end_time': '2026-12-10T11:00:00-05:00'}
NOTE = 'mcp__example-mail__send_email'
NOTE_ARGS = {'to': 'riley@example.org', 'subject': 'Booked', 'body': 'Casey is booked for Thursday.'}


def hold_two(m, *, needs=True, third=False):
    req, _ = make_request(m)
    m.store.set_state(req.id, 'running')
    m.store.note_prepared_why(req.id, 'Casey picked Thursday 10:30 (their email).')
    assert check(m, req, WRITE, ARGS)[0] == 'deny'
    m.store.note_prepared_why(req.id, 'The invite for the time Casey picked.', needs_previous=needs)
    assert check(m, req, INVITE, INVITE_ARGS)[0] == 'deny'
    if third:
        assert check(m, req, NOTE, NOTE_ARGS)[0] == 'deny'
    return req


def asks(m):
    return [c.args[0] for c in m.send_to_approver.call_args_list if c.kwargs.get('ask')]


def test_holds_are_kept_in_order_with_their_why_and_dependency(manager):
    req = hold_two(manager, third=True)
    p = manager.store.get_request(req.id).status['prepare']
    assert p['held']['args'] == ARGS and p['held']['why'].startswith('Casey picked')
    assert [h['tool'] for h in p['more']] == [INVITE, NOTE]
    assert p['more'][0]['needs_previous'] is True and 'needs_previous' not in p['more'][1]
    # The same call again is the one already held; a fourth write is refused.
    assert check(manager, req, INVITE, INVITE_ARGS)[0] == 'deny'
    assert len(manager.store.get_request(req.id).status['prepare']['more']) == 2
    decision, reason, _ = check(manager, req, 'mcp__example-mail__send_other', {'to': 'x@example.org'})
    assert decision == 'deny' and 'already holds 3 writes' in reason


def test_setting_one_keeps_a_single_write(manager, monkeypatch):
    monkeypatch.setenv('PREPARE_MAX_HOLDS', '1')
    req, _ = make_request(manager)
    manager.store.set_state(req.id, 'running')
    assert check(manager, req, WRITE, ARGS)[0] == 'deny'
    decision, reason, _ = check(manager, req, INVITE, INVITE_ARGS)
    assert 'already holds 1 write' in reason
    assert 'more' not in manager.store.get_request(req.id).status['prepare']
    assert 'more than one write' not in prepare.prompt_for('mail', {'key': 'k', 'title': 't'}, 'Reply.')


def test_prompt_asks_for_both_writes_only_on_a_first_draft():
    first = prepare.prompt_for('mail', {'key': 'k', 'title': 't'}, 'Reply.')
    assert 'more than one write' in first and 'needs_previous' in first and 'never stage one' in first
    redraft = prepare.prompt_for('mail', {'key': 'k', 'title': 't'}, 'Reply.', {'tool': WRITE, 'args': ARGS}, 'shorter')
    assert 'more than one write' not in redraft


def finish_family(m, **kw):
    req = hold_two(m, **kw)
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {'ok': True}))
    parent = m.store.get_request(req.id)
    family = parent.status['prepare']['family']
    return parent, [m.store.get_request(i) for i in family]


def test_each_write_is_its_own_card_naming_its_sibling(manager):
    parent, (first, invite) = finish_family(manager)
    assert first.id == parent.id and invite.id != parent.id
    assert first.state == invite.state == 'pending'
    texts = asks(manager)
    assert len(texts) == 2
    assert askcard.telegram_visible(texts[0]).startswith('Approval needed: Reply to Dana Whitfield') and not re.search(r'(?m)^#\d+ yes', texts[0])
    assert 'Approve with the invite card.' in texts[0] and 'The invite card waits on this one.' in texts[0]
    assert askcard.telegram_visible(texts[1]).startswith('Approval needed: Invite casey@example.org to ') and not re.search(r'(?m)^#\d+ yes', texts[1])
    assert 'Why' not in texts[1] and 'Dana Whitfield' in texts[1]          # the trigger, not the run's sentence
    assert 'Approve with the email card.' in texts[1]
    assert 'It needs the email card to go out first, and is withdrawn if that one is rejected.' in texts[1]
    rows = {r['request_id']: r for r in manager.store._db.execute(
        'SELECT request_id,item_key,outcome FROM prepared_actions').fetchall()}
    assert rows[invite.id]['item_key'].endswith('#2') and rows[invite.id]['outcome'] == 'pending'


def test_three_writes_are_three_cards(manager):
    parent, members = finish_family(manager, third=True)
    assert len(members) == 3 and len(asks(manager)) == 3
    assert askcard.telegram_visible(asks(manager)[2]).startswith('Approval needed: Email riley@example.org about Booked')


def test_rejecting_the_needed_card_withdraws_the_one_that_needs_it(manager):
    parent, (first, invite) = finish_family(manager)
    assert asyncio.run(manager.decide_request(first.id, 'no'))['ok']
    assert manager.store.get_request(invite.id).state == 'rejected'
    outcome = manager.store._db.execute('SELECT outcome FROM prepared_actions WHERE request_id=?',
                                        (invite.id,)).fetchone()['outcome']
    assert outcome == 'withdrawn'
    said = [c.args[0] for c in manager.send_to_approver.call_args_list]
    assert any(f'withdrawn: it needed #{first.id}, which you rejected' in t for t in said)
    assert not asyncio.run(manager.decide_request(invite.id, 'yes', source=pressed_send(manager, invite)))['ok']
    manager.caller.perform.assert_not_awaited()


def test_rejecting_one_card_leaves_an_independent_sibling_open(manager):
    parent, (first, invite) = finish_family(manager, needs=False)
    assert asyncio.run(manager.decide_request(first.id, 'no'))['ok']
    assert manager.store.get_request(invite.id).state == 'pending'

    async def yes():
        assert (await manager.decide_request(invite.id, 'yes', source=pressed_send(manager, invite)))['ok']
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    asyncio.run(yes())
    manager.caller.perform.assert_awaited_once_with(INVITE, INVITE_ARGS)


def test_a_dependent_approved_first_waits_then_each_runs_once(manager):
    parent, (first, invite) = finish_family(manager)

    async def run():
        assert (await manager.decide_request(invite.id, 'yes', source=pressed_send(manager, invite)))['ok']
        for _ in range(5):
            await asyncio.sleep(0)
        assert manager.caller.perform.await_count == 0          # waits for the email
        assert manager.store.get_request(invite.id).state == 'approved'
        assert (await manager.decide_request(first.id, 'yes', source=pressed_send(manager, first)))['ok']
        for _ in range(20):
            await asyncio.sleep(0)
        assert not (await manager.decide_request(invite.id, 'yes', source=pressed_send(manager, invite)))['ok']   # once per card
    asyncio.run(run())
    calls = [c.args for c in manager.caller.perform.await_args_list]
    assert calls == [(WRITE, ARGS), (INVITE, INVITE_ARGS)]
    assert manager.store.get_request(first.id).state == manager.store.get_request(invite.id).state == 'done'


def test_a_later_cards_redraft_holds_one_write(manager):
    parent, (first, invite) = finish_family(manager)
    assert prepare.max_holds(invite.status['prepare']) == 1
    assert prepare.max_holds({'revised': True}) == 1
    assert prepare.max_holds({}) == 3


def test_prepared_list_has_one_row_per_card(manager):
    from types import SimpleNamespace
    parent, (first, invite) = finish_family(manager)
    from inkbox_claude.gate import askcard
    assert askcard.head_line(manager.store.get_request(first.id)) == f'#{first.id} email → dana@example.org'
    assert askcard.head_line(manager.store.get_request(invite.id)) == f'#{invite.id} calendar → casey@example.org'
