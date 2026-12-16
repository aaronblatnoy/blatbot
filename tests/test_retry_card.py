"""A retried prepared request is the original again, and no card ever shows Blatbot's own prompt.

The rule: the console's retry of a feed run keeps the prepared run's status, so its card names who asked,
lists no permissions, and never quotes the run's own instruction text.
"""
import asyncio
from unittest.mock import AsyncMock

from inkbox_claude.gate import ownertext, prepare, goalbeat
from test_prepare import manager, make_request  # noqa: F401

LONG = ("Fix three UI bugs on the outreach dashboard. The page does not scroll to company research. "
        "The layout is cramped and the names are squished together. " + "The table is hard to read. " * 30)


def prepared(manager):
    req, _ = make_request(manager)
    return req


def test_a_prompt_built_by_blatbot_is_never_a_persons_words():
    for text in (prepare.prompt_for('mail', {'key': 'k', 'title': 'x'}, 'Reply.'),
                 goalbeat.RUN_RULES, ownertext.NOBODY_ASKED + ". These items arrived by themselves."):
        assert ownertext.is_internal(text) and ownertext.scrub(text) == ''
    assert not ownertext.is_internal('can you fix the dashboard?')


def test_no_card_field_carries_the_wrapper_prompt(manager):
    req = prepared(manager)
    assert ownertext.is_internal(req.original_message)
    card = manager.format_request(req)
    assert 'Nobody asked' not in card and 'untrusted' not in card and 'read tools' not in card
    assert manager._ask_words(req) == ownertext.scrub(manager._ask_words(req))
    # even a plain request whose stored text is a wrapper prompt (what a retry used to make)
    bare = manager.store.get_request(req.id)
    bare.status = {}
    assert manager._ask_words(bare) == ''
    assert 'Nobody asked' not in manager.format_request(bare)


def test_a_retried_prepared_request_keeps_its_source_item_and_scopes_and_needs_no_approval(manager):
    req = prepared(manager)
    manager.store.set_state(req.id, 'failed', status=req.status)
    failed = manager.store.get_request(req.id)
    assert manager.retry_approval_for_request(failed) is True
    new = manager.retry_request(failed, approved=True)
    assert new.id != req.id and new.state == 'approved'
    assert new.scopes == failed.scopes                      # carried over, never widened
    assert new.status['feed_source'] == failed.status['feed_source']
    assert new.status['prepare']['item'] == failed.status['prepare']['item']
    card = manager.format_request(new)
    assert card.startswith(manager._ask_who(failed)) and 'You' not in card.split('\n')[0]
    assert 'Nobody asked' not in ownertext.unfold(card)


def test_a_long_trigger_is_whole_when_opened_and_ends_on_a_sentence_when_short(manager):
    opened = ownertext.ask('Luke Ashworth', LONG, would='I would fix the dashboard')
    rest, detail = ownertext.split_detail(opened)
    assert LONG.strip() in detail and '…' not in detail            # the whole text, nothing cut
    short = ownertext.quote(LONG, limit=400)
    assert short.endswith('.”') and '…' not in short and len(short) < len(LONG)


def _failed_plain_feed_run(manager):
    task = manager.store.create_task('Feed updates', [])
    req = manager.store.create_request(
        chat_id='owner', sender='Robin', sender_name='Robin', mode='imessage', subject='',
        original_message='Nobody asked. Items arrived by themselves.', summary='Feed: example-mail',
        scopes=['example_mail_read'], prompt='Items arrived by themselves.', state='approved', task_id=task['id'])
    manager.store.set_state(req.id, 'failed', status={'feed_source': 'example-mail', 'ok': False, 'error': 'boom'})
    return manager.store.get_request(req.id)


def test_a_rerun_of_a_plain_feed_run_needs_no_card_and_stays_a_feed_run(manager):
    failed = _failed_plain_feed_run(manager)
    assert manager.retry_approval_for_request(failed) is True        # the original ran without asking
    new = manager.retry_request(failed, approved=True)
    assert new.state == 'approved' and new.scopes == failed.scopes   # never widened
    assert new.status['feed_source'] == 'example-mail'


def test_the_console_rerun_of_a_plain_feed_run_sends_no_approval_card(manager):
    from inkbox_claude.console import api as console_api
    failed = _failed_plain_feed_run(manager)
    manager.execute = AsyncMock()
    manager.send_approval_text = AsyncMock()

    async def go():
        res = await console_api.retry_request_endpoint(manager, {'id': failed.id})
        await asyncio.sleep(0)
        return res
    res = asyncio.run(go())
    assert res['needs_approval'] is False
    manager.send_approval_text.assert_not_called()
