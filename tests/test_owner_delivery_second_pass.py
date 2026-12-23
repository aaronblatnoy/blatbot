"""The owner's December 11 regressions, with no model, browser, or messaging network."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, limithold, ownerdelivery, proof, replystyle
from test_gate import make_manager, approver_meta, telegram_meta
from test_limithold import FakeManager, ask, LIMIT


def test_a_reply_is_folded_only_when_egregiously_long_and_then_as_a_summary():
    """2026-12-12: no cut-off text when folded, only a short summary, and a reply is folded only when it is
    egregiously long."""
    # The reply that prompted this: one 385-character paragraph was shown as 176 characters + More.
    para = ("Still not built. Checked just now: brain.brightpath.example doesn't resolve at all (DNS error), and none of "
            "the 7 brightpath repos has a viewer, a password gate or a PR that mentions one. The first attempt put "
            "the change in brightpath-backend instead of a new frontend repo, it failed there, and nothing has been "
            "started since. No repo exists for it anywhere in the org yet.")
    assert 350 < len(para) < 420
    rest, full = replystyle.shape(para)
    assert full == "" and replystyle.plain(rest) == para
    assert not replystyle.prepare(para, 'telegram', {})[1].get('telegram_buttons')
    # A list past the old five-bullet cap is not long: all of it shows.
    source = 'Status.\n' + '\n'.join(f'• Entry {i}' for i in range(10))
    rest, full = replystyle.shape(source)
    assert full == "" and rest.count('•') == 10
    # Egregiously long: still nothing is cut, only summarized. On its own it goes out
    # whole with no More; it is collapsed only under a summary of all of it (prepare_summarized, below).
    long = ('<b>The database migration finished on time</b>\nThe migration finished and every table matches. Two checks were slow. '
            + ' '.join(f'Detail sentence number {i} about the run.' for i in range(12)) + '\n'
            + '\n'.join(f'• Table {i}: rows match, indexes rebuilt, checks green' for i in range(20)))
    rest, full = replystyle.shape(long)
    assert full == "" and replystyle.plain(rest).count('• Table') == 20 and '…' not in rest
    assert 'Detail sentence number 11 about the run.' in replystyle.plain(rest)
    text, meta = replystyle.prepare(long, 'telegram', {})
    assert not meta.get('telegram_buttons') and not meta.get('reply_full')
    assert replystyle.plain(text).count('• Table') == 20
    assert replystyle.foldable(rest) and not replystyle.foldable(para)


_LONG_REPLY = ('<b>The database migration finished on time</b>\nThe migration finished and every table matches. Two checks were slow. '
               + ' '.join(f'Detail sentence number {i} about the run.' for i in range(12)) + '\n'
               + '\n'.join(f'• Table {i}: rows match, indexes rebuilt, checks green' for i in range(20)))


def test_the_folded_view_is_a_summary_of_the_whole_reply_not_its_opening():
    """The folded view is a summary, never a truncation (2026-12-12)."""
    summary = "Every table migrated and matches; only two checks ran slow, and indexes are rebuilt."
    model = AsyncMock(return_value=summary)
    text, meta = asyncio.run(replystyle.prepare_summarized(_LONG_REPLY, 'telegram', {}, model=model))
    assert replystyle.plain(text) == 'The database migration finished on time\n\n' + summary          # header kept, then the summary
    assert meta['reply_rest'] == text and 'Detail sentence number' not in text
    assert replystyle.plain(meta['reply_full']).count('• Table') == 20   # the whole reply is still behind More
    assert meta['telegram_buttons'][-1] == [{'text': 'More', 'callback_data': replystyle.MORE_DATA}]
    asked = model.call_args.args
    assert 'WHOLE message' in asked[0] and '• Table 19' in asked[1]      # it is given all of it
    assert model.await_count == 1                                       # a usable summary costs one turn


def test_a_reply_that_is_not_folded_costs_no_summary():
    model = AsyncMock(return_value="unused")
    text, meta = asyncio.run(replystyle.prepare_summarized('Status.\n• One\n• Two', 'telegram', {}, model=model))
    assert model.await_count == 0 and not meta.get('reply_full') and 'One' in text


def _whole(text, meta):
    """The reply went out whole: every part of it, nothing cut, nothing folded, no More."""
    shown = replystyle.plain(text)
    return (shown.count('• Table') == 20 and 'Detail sentence number 11 about the run.' in shown
            and '…' not in shown and not meta.get('reply_full') and not meta.get('reply_rest')
            and not any(b.get('callback_data') == replystyle.MORE_DATA
                        for row in meta.get('telegram_buttons') or [] for b in row))


@pytest.mark.parametrize('bad', ['', 'x' * 500, 'It went fine and…', '• Tables match\n• Checks slow',
                                 'It went fine and then'])
def test_without_a_usable_summary_the_whole_reply_goes_out(bad):
    """Was test_an_unusable_summary_leaves_the_opening_sentences: the opening sentences of a reply are a
    cut, not a summary; never cut, only summarize (2026-12-12)."""
    model = AsyncMock(return_value=bad)
    text, meta = asyncio.run(replystyle.prepare_summarized(_LONG_REPLY, 'telegram', {}, model=model))
    assert _whole(text, meta)


def test_a_summary_that_barely_shortens_the_reply_is_not_used():
    """Summarize only when that makes the reply much shorter (2026-12-12)."""
    listy = 'Status.\n' + '\n'.join(f'• Step {i} done' for i in range(15))       # long by lines, short by characters
    assert replystyle.foldable(replystyle.shape(listy)[0])
    summary = ('Every one of the steps on the list is done, and nothing at all is left waiting on anyone else '
               'to finish before the work can close.')
    model = AsyncMock(return_value=summary)
    text, meta = asyncio.run(replystyle.prepare_summarized(listy, 'telegram', {}, model=model))
    assert replystyle.plain(text).count('• Step') == 15 and not meta.get('reply_full') and not meta.get('telegram_buttons')
    # The same summary on a reply it shortens a great deal is used.
    text, meta = asyncio.run(replystyle.prepare_summarized(_LONG_REPLY, 'telegram', {}, model=model))
    assert replystyle.plain(text) == 'The database migration finished on time\n\n' + summary
    assert len(replystyle.plain(text)) <= replystyle.SUMMARY_MAX_SHARE * len(replystyle.plain(meta['reply_full']))


@pytest.mark.parametrize('reply', [
    'One paragraph. ' * 120,
    '\n'.join(f'• Item {i}: ' + 'word ' * 30 for i in range(40)),
    '<b>This long reply is never cut short</b>\n' + 'A sentence that is fairly long and has no natural place to stop it early, ' * 40,
    '<blockquote>' + 'Quoted words that go on. ' * 80 + '</blockquote>\nThen the answer.',
])
@pytest.mark.parametrize('mode', ['telegram', 'imessage'])
def test_no_reply_is_ever_cut(reply, mode):
    """With no summary to be had, every word of the reply reaches him, on every surface."""
    text, meta = asyncio.run(replystyle.prepare_summarized(reply, mode, {}, model=AsyncMock(return_value='')))
    words = lambda t: replystyle.plain(t).split()
    assert words(text) == words(reply) and '…' not in text and not meta.get('reply_full')


def test_a_summary_may_only_use_figures_that_are_in_the_reply():
    """A total the model added up is a new fact; a wrong one would be the first thing he reads."""
    counted = "All 20 tables migrated and match, and only two checks ran slow."      # "20" is nowhere in the reply
    model = AsyncMock(return_value=counted)
    text, meta = asyncio.run(replystyle.prepare_summarized(_LONG_REPLY, 'telegram', {}, model=model))
    assert model.await_count == 2 and 'All 20 tables' not in text
    assert _whole(text, meta)
    assert 'figures that are not written in the message (20)' in model.call_args.args[0]   # the retry is told why
    assert replystyle.summary_problem("Table 19 matches and table 7 was rebuilt.", replystyle.plain(_LONG_REPLY)) == ''
    assert replystyle.summary_problem("It cost 1541 dollars.", "The run cost $1,541 in all.") == ''


def test_the_second_summary_is_used_when_it_fixes_the_first():
    good = "Every table migrated and matches; two checks ran slow."
    model = AsyncMock(side_effect=["All 20 tables migrated and match.", good])
    text, meta = asyncio.run(replystyle.prepare_summarized(_LONG_REPLY, 'telegram', {}, model=model))
    assert replystyle.plain(text) == 'The database migration finished on time\n\n' + good and model.await_count == 2


@pytest.mark.parametrize('blob_summary', [
    'The migration finished. Every table matches. Two checks were slow. Indexes are rebuilt.',      # four sentences
    'It moved users, orders, invoices, payments and refunds without a mismatch.',                   # a list in a sentence
    'The migration finished and ' + 'every table matches and ' * 14 + 'that is all.',               # one endless sentence
])
def test_a_summary_that_is_itself_a_blob_is_not_used(blob_summary):
    model = AsyncMock(return_value=blob_summary)
    text, meta = asyncio.run(replystyle.prepare_summarized(_LONG_REPLY, 'telegram', {}, model=model))
    assert _whole(text, meta) and model.await_count == 2


def test_the_retry_is_told_exactly_what_was_wrong():
    full = replystyle.plain(_LONG_REPLY)
    long = 'The migration finished and ' + 'every table matches and ' * 14 + 'that is all.'
    assert replystyle.summary_problem(long, full).startswith('it was 63 words long; the limit is 35')
    assert replystyle.summary_problem('It finished. Tables match. Checks were slow.', full) == 'it had 3 sentences; the limit is two'
    assert 'listed four or more things' in replystyle.summary_problem(
        'It moved users, orders, invoices, payments and refunds without a mismatch.', full)
    assert replystyle.summary_problem('Every table migrated and matches; two checks ran slow.', full) == ''


def test_a_failed_or_slow_summary_never_blocks_or_loses_the_reply(monkeypatch):
    async def boom(system, prompt):
        raise RuntimeError('model down')
    text, meta = asyncio.run(replystyle.prepare_summarized(_LONG_REPLY, 'telegram', {}, model=boom))
    assert _whole(text, meta)

    async def slow(system, prompt):
        await asyncio.sleep(5)
        return 'Too late.'
    monkeypatch.setattr(replystyle, 'SUMMARY_TIMEOUT_S', 0.05)
    text, meta = asyncio.run(replystyle.prepare_summarized(_LONG_REPLY, 'telegram', {}, model=slow))
    assert _whole(text, meta)


def test_a_long_reply_goes_whole_where_there_is_no_more_button():
    model = AsyncMock(return_value="unused")
    text, meta = asyncio.run(replystyle.prepare_summarized(_LONG_REPLY, 'imessage', {}, model=model))
    assert model.await_count == 0 and text.count('• Table') == 20 and 'Detail sentence number 11' in text
    assert '<b>' not in text and not meta.get('telegram_buttons')


def test_spacing_entities_and_nonblank_cap():
    source = '<b>The Donors tab is ready for review</b>\nReady.\n' + '\n'.join(f'• Item {i}' for i in range(8))
    text, full = replystyle.shape(source)
    assert '\n\n' in text and '\nReady.\n\n' in text
    # Ten short lines are not egregiously long: header, answer and all eight bullets, no More.
    assert len([s for s in text.splitlines() if s.strip()]) == 10 and text.count('•') == 8
    assert full == ""
    plain, entities = replystyle.entities(text)
    assert plain.startswith('The Donors tab is ready for review\n\nReady.')
    assert entities[0] == {'type': 'bold', 'offset': 0, 'length': len('The Donors tab is ready for review')}
    assert replystyle.prepare(source, 'sms', {})[0].startswith('The Donors tab is ready for review\n\nReady.')


@pytest.mark.parametrize('ending', ["Say the word and I'll start the MVP slice?", "Want me to start it?", "Say the word and I'll start it."])
def test_offer_becomes_action_buttons(ending):
    text, meta = replystyle.prepare('The spec is ready.\n\n' + ending, 'telegram', {})
    # The offer sentence is replaced whole by a line that says what the button does.
    assert text.startswith('The spec is ready.\n\nI can start ') and text.endswith('.')
    assert meta['reply_action'].lower().startswith('start')
    assert [b['callback_data'] for b in meta['telegram_buttons'][0]] == ['offer:go', 'offer:no']
    assert meta['telegram_buttons'][0][-1]['text'] == 'Not now'
    assert all(len(b['text']) <= 22 for b in meta['telegram_buttons'][0])


def test_existing_buttons_remove_redundant_directions():
    buttons = [[{'text': 'Start', 'callback_data': 'ask:1:o0'}]]
    for ending in ("Start it now?", "Say go and I'll start it.", "Want me to start it?"):
        text, meta = replystyle.prepare('Ready.\n\n' + ending, 'telegram', {'telegram_buttons': buttons})
        assert text == 'Ready.' and meta['telegram_buttons'] == buttons


def test_option_labels_whole_words_and_full_choice_preserved():
    options = ['Start the MVP slice (buyer database and tabs)', 'Full specification and everything else', 'Not now']
    labels = [b['text'] for row in askcard.option_rows(12, options) for b in row]
    assert labels[0] == 'MVP slice'
    assert labels[1:] == ['Full specification and everything else', 'Not now']     # whole, never cut in the middle
    assert all(len(x) <= replystyle.OFFER_LABEL_MAX and '…' not in x and '...' not in x for x in labels)
    assert askcard.options_of(SimpleNamespace(status={'ask': {'options': options}})) == options


@pytest.mark.parametrize('text', ["Thanks! I'll confirm that with Robin and get back to you shortly.",
                                  "I'll check with Robin.", "Let me ask Robin first.",
                                  'Done for Robin Vale\nAsked: Donors\nWhere: Telegram\nSent to Robin: ready'])
def test_owner_never_receives_handoff_or_echo_report(tmp_path, text):
    manager, sent = make_manager(tmp_path)
    asyncio.run(manager.send('owner', text, 'imessage', approver_meta()))
    assert sent == []
    # The same guard does not block third-party delivery.
    asyncio.run(manager.send('other', text, 'email', {'sender': 'other@example.org'}, hold_exempt=True))
    assert sent


def test_a_reply_that_mentions_the_usage_limit_is_delivered_on_both_send_paths(tmp_path):
    """Was test_stale_limit_suppressed_in_both_send_paths, which required silence. That rule swallowed
    every reply naming the limit once it had lifted, so a plain greeting got no answer and no log line
    (2026-12-12). Stale limit talk is kept out by cleaning a released request's prompt (the
    fresh_prompt tests below), never by dropping what is sent."""
    manager, sent = make_manager(tmp_path)
    manager.executor.quota_state = lambda: {'state': 'ok'}
    session = manager.get('owner')
    session.mode, session.reply_meta = 'imessage', approver_meta()
    async def run():
        await manager.send('owner', "Stuck behind the usage limit; apply the credits.", 'imessage', approver_meta())
        await session.deliver_run_text('Usage limit resets Dec 14.', 'Result')
    asyncio.run(run())
    texts = [s[1] for s in sent]
    assert len(texts) == 2
    assert 'usage limit' in texts[0].lower() and 'usage limit' in texts[1].lower()


def test_a_greeting_reply_that_names_the_limit_reaches_the_owner(tmp_path):
    manager, sent = make_manager(tmp_path)
    manager.executor.quota_state = lambda: {'state': 'ok'}
    asyncio.run(manager.send('owner', 'Sup. The usage limit is gone and nothing is running.', 'imessage', approver_meta()))
    assert [s[1] for s in sent] == ['Sup. The usage limit is gone and nothing is running.']


def test_note_stripping_never_leaves_the_owner_with_silence(tmp_path):
    manager, sent = make_manager(tmp_path)
    async def run():
        # Only a working note: nothing would be left, so it goes as written instead of vanishing.
        await manager.send('owner', "Told Robin the fix isn't live.", 'imessage', approver_meta())
        # An answer with a working note under it: the note line still comes out.
        await manager.send('owner', "Not live yet.\nTold Robin the fix isn't live.", 'imessage', approver_meta())
    asyncio.run(run())
    texts = [s[1] for s in sent]
    assert len(texts) == 2
    assert texts[0] == "Told Robin the fix isn't live."
    assert 'Not live yet.' in texts[1] and 'Told Robin' not in texts[1]


def test_release_clears_failed_transcript_and_marks_cold_run(tmp_path):
    manager = FakeManager(tmp_path)
    req = ask(manager)
    asyncio.run(limithold.hold(manager, req, LIMIT, SimpleNamespace(typing_stop=lambda: None)))
    held = manager.store.get_request(req.id)
    manager.store.set_state(req.id, 'pending', status={**held.status, 'raw': 'usage limit', 'session_id': 'old', 'error': 'usage limit'})
    manager.executor.clear_quota()
    seen = []
    async def execute(req, **kw):
        seen.append(req.status)
        manager.store.set_state(req.id, 'done')
    manager.execute = execute
    asyncio.run(limithold.release(manager))
    assert seen[0]['released_from_limit']
    assert not set(seen[0]) & {'session_id', 'raw', 'error', 'held_reset', 'hold_reason'}


def test_cold_release_excludes_ledger_and_prior_session(monkeypatch):
    from test_schedule_executor import ScriptedQuery, make_request
    from inkbox_claude.gate import executor
    req = make_request(status={'released_from_limit': True})
    script = ScriptedQuery([{'closing_texts': ['Fresh answer.\nSTATUS: OK']}])
    monkeypatch.setattr(executor, 'query', script)
    ex = executor.Executor(mcp_server=None, cwd='/tmp')
    asyncio.run(ex.run(req, context='usage limit resets Dec 14', prior_work='apply the credits', resume_session='old'))
    assert not script.captured_options.resume
    assert 'usage limit resets Dec 14' not in str(script.captured_options.system_prompt)
    assert 'apply the credits' not in str(script.captured_options.system_prompt)


def test_dedupe_is_per_chat_persistent_and_preserves_changed_numbers(tmp_path, monkeypatch):
    manager, _ = make_manager(tmp_path)
    text = 'The Donors tab is ready for review, with the database and search screen working.'
    assert not ownerdelivery.duplicate(manager, 'chat-a', text, 'task')
    assert ownerdelivery.duplicate(manager, 'chat-a', text + ' ', 'other-request')
    assert not ownerdelivery.duplicate(manager, 'chat-b', text, 'task')
    assert not ownerdelivery.duplicate(manager, 'chat-a', text + ' 12 donors.', 'task')
    assert not ownerdelivery.duplicate(manager, 'chat-a', text + ' 14 donors.', 'task')
    import time
    now = time.time()
    monkeypatch.setattr(ownerdelivery.time, 'time', lambda: now + 301)
    assert not ownerdelivery.duplicate(manager, 'chat-a', text, 'task')


def test_offer_tap_same_task_once_and_rejects_foreign_taps(tmp_path, monkeypatch):
    manager, _ = make_manager(tmp_path)
    manager.approver_telegram_id = '42'
    parent = ask(manager, text='Build Donors')
    monkeypatch.setattr(manager, '_asked_by_owner', lambda req: True)
    action = 'Start the MVP slice for Donors'
    meta = {'action_request_id': parent.id, 'reply_action': action,
            'telegram_buttons': [[{'text': 'MVP slice', 'callback_data': 'offer:go'}]]}
    monkeypatch.setattr(manager.store, 'outbox_by_provider_id', lambda _: {'text': 'Ready.', 'meta_json': json.dumps(meta)})
    execute = AsyncMock()
    monkeypatch.setattr(manager, 'execute', execute)
    monkeypatch.setattr(telegram, 'answer_tap', AsyncMock())
    monkeypatch.setattr(telegram, 'edit_message', AsyncMock())
    tap = {'id': 'x', 'chat_id': '42', 'from_id': '42', 'chat_type': 'private', 'message_id': 6, 'data': 'offer:go'}
    async def run():
        assert (await ownerdelivery.tap(manager, {**tap, 'from_id': '7'}))['result'] == 'refused'
        assert (await ownerdelivery.tap(manager, tap))['result'] == 'started'
        assert (await ownerdelivery.tap(manager, tap))['result'] == 'already'
        await asyncio.sleep(0)
    asyncio.run(run())
    assert execute.await_count == 1
    child = execute.call_args.args[0]
    assert manager.store.task_id_for_request(child.id) == manager.store.task_id_for_request(parent.id)
    assert child.status['silent_action'] and child.status['action_parent_id'] == parent.id
    assert child.inbound_id is None


def test_proof_contract_screenshot_video_and_backend():
    req = SimpleNamespace(original_message='Build a dashboard animation', prompt='', state='done', status={'code': {'repo': 'o/r', 'state': 'ready'}})
    assert proof.missing(req) == 'screenshot'
    req.status['proof'] = {'images': ['image.png']}
    assert proof.missing(req) == 'short video'
    req.status['proof']['videos'] = ['movie.mp4']
    assert not proof.missing(req)
    backend = SimpleNamespace(original_message='Add a backend database index', prompt='', status={})
    assert not proof.required(backend)


def test_proof_delivered_before_completion_and_requires_success(tmp_path, monkeypatch):
    manager, _ = make_manager(tmp_path)
    req = ask(manager, who='+15550100001', chat='owner', text='Build a dashboard')
    monkeypatch.setattr(manager, '_asked_by_owner', lambda _: True)
    manager.send = AsyncMock(return_value={'id': 'tg:42:1'})
    from inkbox_claude.gate import outcomes, imagetool
    monkeypatch.setattr(imagetool, 'GENERATED_DIR', tmp_path)
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: {'target': 'tg:42', 'mode': 'telegram', 'meta': {}, 'record': 'owner'})
    image = tmp_path / 'screen.png'
    Image.new('RGB', (32, 32)).save(image)
    assert 'delivered' in asyncio.run(proof.send({'image': str(image)}, manager, req))
    fresh = manager.store.get_request(req.id)
    assert not proof.missing(fresh)
    meta = manager.send.call_args.args[3]
    assert meta['photo_caption'] and meta['generated_images']
    manager.send = AsyncMock(side_effect=RuntimeError("transport failed"))
    second = ask(manager, text='Build a page')
    manager.store.set_state(second.id, 'done', status={'code': {'repo': 'o/r', 'state': 'ready'}})
    assert 'not delivered' in asyncio.run(proof.send({'image': str(image)}, manager, second))
    assert proof.missing(manager.store.get_request(second.id)) == 'screenshot'


def test_generic_delivery_never_invents_build_proof(tmp_path):
    manager, sent = make_manager(tmp_path)
    req = ask(manager, text='Build a dashboard')
    asyncio.run(manager.send('owner', 'Done. The dashboard is ready.', 'imessage',
                             {**approver_meta(), '_request_id': req.id, '_owner_reply': True}))
    assert sent[-1][1] == 'Done. The dashboard is ready.'
    assert 'reply_action' not in sent[-1][3]


def test_near_identical_changed_negation_is_not_suppressed(tmp_path):
    manager, _ = make_manager(tmp_path)
    text = 'The Donors tab is ready for review, with the database and search screen working.'
    assert not ownerdelivery.duplicate(manager, 'chat', text, 'task')
    assert not ownerdelivery.duplicate(manager, 'chat', text.replace('is ready', 'is not ready'), 'task')


def test_headless_capture_and_recording(monkeypatch, tmp_path):
    """The browser is mocked, but real launch/capture/close ordering is exercised."""
    import sys
    page = SimpleNamespace(
        goto=AsyncMock(), screenshot=AsyncMock(), wait_for_timeout=AsyncMock(),
        video=SimpleNamespace(path=AsyncMock(return_value=str(tmp_path / 'clip.webm'))),
        locator=lambda _: SimpleNamespace(click=AsyncMock(), fill=AsyncMock()))
    context = SimpleNamespace(new_page=AsyncMock(return_value=page), close=AsyncMock())
    browser = SimpleNamespace(new_context=AsyncMock(return_value=context), close=AsyncMock())
    chromium = SimpleNamespace(launch=AsyncMock(return_value=browser))
    class Playwright:
        async def __aenter__(self):
            return SimpleNamespace(chromium=chromium)
        async def __aexit__(self, *args):
            pass
    monkeypatch.setitem(sys.modules, 'playwright.async_api', SimpleNamespace(async_playwright=Playwright))
    process = SimpleNamespace(wait=AsyncMock(return_value=0), returncode=0)
    ffmpeg = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', ffmpeg)
    result = asyncio.run(proof.capture('http://localhost:3000', tmp_path, True,
                                      [{'action': 'click', 'selector': '#panel'}]))
    assert chromium.launch.call_args.kwargs == {'headless': True}
    assert context.close.await_count == 1 and browser.close.await_count == 1
    assert page.screenshot.call_args.kwargs['full_page']
    assert result['images'][0].endswith('.png') and result['videos'][0].endswith('.mp4')
    assert ffmpeg.call_args.args[0] == 'ffmpeg'


def test_send_video_uses_telegram_video_endpoint(tmp_path, monkeypatch):
    file = tmp_path / 'clip.mp4'
    file.write_bytes(b'example')
    posted = AsyncMock(return_value=SimpleNamespace(raise_for_status=lambda: None,
                                                   json=lambda: {'ok': True, 'result': {'message_id': 9}}))
    class Client:
        def __init__(self, **kw):
            pass
        async def __aenter__(self):
            return SimpleNamespace(post=posted)
        async def __aexit__(self, *args):
            pass
    monkeypatch.setattr(telegram, '_intercept', lambda *a: None)
    monkeypatch.setattr(telegram, 'token', lambda: 'test-token')
    monkeypatch.setattr(telegram.httpx, 'AsyncClient', Client)
    assert asyncio.run(telegram.send_video('42', str(file), '<b>Demo</b>\n\nPanel opened.')) == 9
    assert posted.call_args.args[0].endswith('/sendVideo')
    assert posted.call_args.kwargs['data']['caption'] == 'Demo\n\nPanel opened.'
    assert json.loads(posted.call_args.kwargs['data']['caption_entities'])[0]['type'] == 'bold'


def test_prompt_cleaning_keeps_owner_request_not_old_limit_history():
    original = 'Build the Donors tab.'
    text = original + '\nAssistant: stuck behind the usage limit resets Dec 14\nPrior note: say apply the credits'
    assert limithold.fresh_prompt(text, original) == original
    assert limithold.fresh_prompt('Explain the usage limit', 'Explain the usage limit') == 'Explain the usage limit'


def test_failed_transport_does_not_eat_retry(tmp_path, monkeypatch):
    manager, sent = make_manager(tmp_path)
    monkeypatch.setattr(manager, '_outbox_enabled', lambda: False)
    text = 'The Donors tab is ready for review with working search and a complete buyer database.'
    real_send = manager.send_fn
    manager.send_fn = AsyncMock(side_effect=RuntimeError('transport failed'))
    async def run():
        with pytest.raises(RuntimeError):
            await manager.send('owner', text, 'imessage', {**approver_meta(), '_owner_reply': True})
        manager.send_fn = real_send
        await manager.send('owner', text, 'imessage', {**approver_meta(), '_owner_reply': True})
    asyncio.run(run())
    assert len(sent) == 1


def test_more_keeps_action_buttons(tmp_path, monkeypatch):
    text, meta = asyncio.run(replystyle.prepare_summarized(
        'Status.\n' + '\n'.join(f'• Entry {i} ' + 'word ' * 12 for i in range(20)) + "\nWant me to start the MVP slice?",
        'telegram', {}, model=AsyncMock(return_value='Every entry on the list is done.')))
    assert meta['reply_full'] and meta['telegram_buttons'][-1][0]['callback_data'] == replystyle.MORE_DATA
    manager = SimpleNamespace(approver_telegram_id='42', store=SimpleNamespace(
        outbox_by_provider_id=lambda _: {'meta_json': json.dumps(meta)}))
    monkeypatch.setattr(telegram, 'answer_tap', AsyncMock())
    edit = AsyncMock()
    monkeypatch.setattr(telegram, 'edit_message', edit)
    tap = {'id': 't', 'chat_id': '42', 'from_id': '42', 'chat_type': 'private', 'message_id': 1, 'data': 'reply:more'}
    asyncio.run(replystyle.tap(manager, tap))
    assert edit.call_args.kwargs['buttons'][0][0]['callback_data'] == 'offer:go'
    assert edit.call_args.kwargs['buttons'][-1][0]['text'] == 'Less'


def test_dedupe_uses_transport_chat_not_internal_alias(tmp_path):
    manager, sent = make_manager(tmp_path)
    text = 'The Donors tab is ready for review, including all records and a working search box.'
    meta = {**approver_meta(), '_owner_reply': True}
    async def run():
        await manager.send('owner-a', text, 'imessage', meta)
        await manager.send('owner-b', text, 'imessage', meta)
    asyncio.run(run())
    assert len(sent) == 1


def test_a_quote_is_never_cut_and_only_a_long_reply_folds():
    """Was test_multiline_quote_cannot_bypass_nonblank_line_cap (a 12-line quote cut to fit 8
    lines). Thirteen lines are not egregiously long, so the quote shows whole."""
    source = '<b>Update</b>\n<blockquote>' + '\n'.join(['word'] * 12) + '</blockquote>'
    rest, full = replystyle.shape(source)
    assert full == "" and '<blockquote>' in rest and rest.count('word') == 12
    # A long quote with nothing shorter to say in its place is sent whole, not cut.
    source = '<b>Update</b>\n<blockquote>' + '\n'.join(['word word word word word'] * 60) + '</blockquote>'
    rest, full = replystyle.shape(source)
    assert full == "" and rest.count('word') == 300


def test_unconfirmed_media_is_not_completion_proof(tmp_path, monkeypatch):
    manager, _ = make_manager(tmp_path)
    req = ask(manager, text='Build a dashboard')
    monkeypatch.setattr(manager, '_asked_by_owner', lambda _: True)
    manager.send = AsyncMock(return_value=None)
    from inkbox_claude.gate import outcomes, imagetool
    monkeypatch.setattr(imagetool, 'GENERATED_DIR', tmp_path)
    monkeypatch.setattr(outcomes, 'resolve', lambda *a: {'target': 'tg:42', 'mode': 'telegram', 'meta': {}, 'record': 'owner'})
    image = tmp_path / 'screen.png'
    Image.new('RGB', (32, 32)).save(image)
    assert 'not confirmed' in asyncio.run(proof.send({'image': str(image)}, manager, req))
    manager.store.set_state(req.id, 'done', status={'code': {'repo': 'o/r', 'state': 'ready'}})
    assert proof.missing(manager.store.get_request(req.id)) == 'screenshot'
