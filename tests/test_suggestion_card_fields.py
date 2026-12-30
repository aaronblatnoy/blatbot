"""The console's row of a suggestion (GET /console/api/suggestions, suggestions.console_view): beside its words, the
card's own headline, who it concerns and the source it came from, derived from the stored record, never cut from its
text. The owner, 2026-12-21, of a reference list he likes: who in medium weight, a short subject in semibold, a muted
preview. Fictional data only."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from inkbox_claude.gate import connections
from inkbox_claude.gate import feedspecs
from inkbox_claude.gate import manager as gm
from inkbox_claude.gate import suggestions as sg

APPROVER_CONV = "conv-robin"


def _manager(tmp_path):
    async def send_fn(chat_id, text, mode, meta):
        return None
    cfg = SimpleNamespace(deepseek_api_key="x", deepseek_model="m", claude_model="sonnet",
                          approver_imessage_conversation_id=APPROVER_CONV)
    return gm.GateSessionManager(cfg=cfg, send_fn=send_fn, mcp_server=None, identity_info={},
                                 store_path=str(tmp_path / "gate.db"), exec_cwd=str(tmp_path))


@pytest.fixture
def sources(monkeypatch):
    """Two made-up feed sources: a mail source over two mailboxes, and a work application's task list."""
    rows = [("mail", "Mail", "Mail", "mail", "box-a, box-b"),
            ("sample_tasks", "Sample tasks", "Work", "tasks", "sample-app")]
    monkeypatch.setattr(feedspecs, "catalog", lambda: list(rows))
    monkeypatch.setattr(connections, "load", lambda: {})
    monkeypatch.setattr(connections, "BUILTIN_META", {
        "box-a": {"title": "Box A", "logo": "boxa.example"}, "box-b": {"title": "Box B", "logo": "boxb.example"},
        "sample-app": {"title": "Sample App", "logo": "sampleapp.example"}})


def _offer(store, *, title="", sources=(), from_items=(), refs=(), text="Dana Reyes asked about the kickoff. I would draft a reply.",
           summary_title=True):
    assert sg._ensure(store)
    item = {"kind": "reply", "title": title, "text": text, "would_do": "Draft a short reply to Dana about the kickoff.",
            "task": "Read Dana's email and draft a reply; do not send it.", "why": "She wrote an hour ago.",
            "refs": list(refs), "plan": ["Read the email again", "Draft the reply here"],
            "sources": list(sources), "from_items": list(from_items)}
    return sg._record(store, "test-slot", item, sg._shared_task(store)).id


def _row(store, sid):
    return next(r for r in sg.console_view(store)["rows"] if r["id"] == sid)


def test_a_row_carries_the_cards_headline_who_and_its_mailbox(tmp_path, sources):
    m = _manager(tmp_path)
    sid = _offer(m.store, title="Draft a reply about the kickoff",
                 sources=[{"source": "mail", "from": "Dana Reyes", "when": "1h ago", "subject": "Kickoff"}],
                 from_items=[{"source": "mail", "item": {"subject": "Kickoff"}}],
                 refs=["mail:box-b:00aa11bb22cc33dd"])
    row = _row(m.store, sid)
    assert row["title"] == "Draft a reply about the kickoff"
    assert row["who"] == "Dana Reyes"
    assert row["source"] == {"key": "mail", "group": "Mail", "connection": "box-b", "title": "Box B", "logo": "boxb.example"}


def test_the_headline_is_the_cards_own_never_the_text_cut(tmp_path, sources):
    m = _manager(tmp_path)
    sid = _offer(m.store, title="Draft a reply about the kickoff")
    req = m.store.get_request(sid)
    from inkbox_claude.gate import askcard
    assert _row(m.store, sid)["title"] == askcard.offer_title(req)
    assert not _row(m.store, sid)["title"].startswith("Dana Reyes asked")


def test_a_work_application_source_names_its_connection_and_logo(tmp_path, sources):
    m = _manager(tmp_path)
    sid = _offer(m.store, title="Answer the open diligence task",
                 sources=[{"source": "sample_tasks", "from": "Lee Park"}],
                 from_items=[{"source": "sample_tasks", "item": {"title": "Diligence list"}}], refs=["sample_tasks:7"])
    row = _row(m.store, sid)
    assert row["who"] == "Lee Park"
    assert row["source"] == {"key": "sample_tasks", "group": "Work", "connection": "sample-app", "title": "Sample App",
                             "logo": "sampleapp.example"}


def test_what_blatbot_raised_itself_has_no_source_and_no_person(tmp_path, sources):
    m = _manager(tmp_path)
    sid = _offer(m.store, title="Check the stuck schedule", refs=["schedule #12"])
    row = _row(m.store, sid)
    assert row["source"] is None and row["who"] == ""
    assert row["title"] == "Check the stuck schedule"


def test_no_raw_id_in_the_headline_or_who(tmp_path, sources):
    m = _manager(tmp_path)
    sid = _offer(m.store, title="Retry request #684 on the drive",
                 sources=[{"source": "mail", "from": "Dana Reyes (#4521)"}])
    row = _row(m.store, sid)
    assert "#684" not in row["title"] and "#4521" not in row["who"]


def test_a_record_that_cannot_be_read_leaves_the_row_whole(tmp_path, sources, monkeypatch):
    m = _manager(tmp_path)
    sid = _offer(m.store, title="Draft a reply about the kickoff")
    monkeypatch.setattr(m.store, "get_request", lambda _id: (_ for _ in ()).throw(RuntimeError("gone")))
    row = _row(m.store, sid)
    assert row["title"] == "" and row["who"] == "" and row["source"] is None
    assert row["text"].startswith("Dana Reyes asked")


def test_source_view_of_an_unknown_key_keeps_the_key():
    assert sg.source_view("") is None
    view = sg.source_view("no_such_source_here")
    assert view["key"] == "no_such_source_here" and view["logo"] == "" and view["connection"] == ""


def test_connection_title_and_logo_come_from_its_record(monkeypatch):
    monkeypatch.setattr(connections, "load", lambda: {"added-one": {"title": "Added One", "logo": "added.example"}})
    monkeypatch.setattr(connections, "BUILTIN_META", {"hand-made": {"title": "Hand Made", "logo": "hand.example"}})
    assert connections.logo_of("added-one") == "added.example" and connections.title_of("added-one") == "Added One"
    assert connections.logo_of("hand-made") == "hand.example" and connections.title_of("hand-made") == "Hand Made"
    assert connections.logo_of("notion") == connections.CATALOG["notion"]["logo"]
    assert connections.logo_of("nothing-like-it") == "" and connections.title_of("nothing-like-it") == ""


def chat_reply_offer():
    return {'kind': 'reply', 'title': 'Reply to Dana about the review', 'task': 'Send the reply to Dana.',
            'needs': 'yes', 'writes': ['send'], 'plan': ['Read the review question', 'Prepared the reply to Dana'],
            'sources': [{'source': 'chat', 'channel': 'chat', 'from': 'Dana Lee',
                         'says': 'When is the vendor review?', 'when': '2026-12-29T12:00:00+00:00'}],
            'response': {'to': ['Dana Lee'], 'cc': [], 'subject': '', 'body': 'The review is on Friday.'}}


def test_chat_reply_buttons_name_send_and_match_console_payload():
    from inkbox_claude.gate import askcard, writekinds
    offer = chat_reply_offer()
    assert askcard.offer_actions(offer) == ['send']
    data = askcard.offer_data(offer, 7)
    assert [w['label'] for w in data['writes']] == ['Send']
    rest, rows, full, _ = askcard.suggestion_card(offer, 7, 'telegram')
    assert [b['text'] for row in rows for b in row] == ['Send', 'Edit', 'Skip', 'More']
    assert offer['response']['body'] in rest
    assert writekinds.record_buttons({**offer, 'response': None}, 7) == []
    assert writekinds.record_buttons({**offer, 'needs': 'words'}, 7) == []


def test_email_offer_keeps_its_draft_action():
    from inkbox_claude.gate import askcard
    offer = chat_reply_offer()
    offer['sources'] = [{'source': 'mail'}]
    offer['response'].update(to=['Dana Lee <dana@example.com>'], subject='Re: Review',
                             body='Hi Dana,\n\nThe review is on Friday.\n\nBest,\nSam')
    assert askcard.offer_actions(offer) == ['draft']


@pytest.mark.parametrize('label', ['Draft', 'Save', 'Submit'])
def test_card_check_takes_off_an_action_not_derived_from_its_record(monkeypatch, label):
    from inkbox_claude.gate import cardspec
    req = SimpleNamespace(id=7, state='suggested', status={'suggestion_id': 7, 'offer': chat_reply_offer()})
    send = {'text': 'Send', 'callback_data': 'ask:7:yes'}
    stray = {'text': label, 'callback_data': 'ask:7:w_other'}
    edit = {'text': 'Edit', 'callback_data': 'ask:7:edit'}
    skip = {'text': 'Skip', 'callback_data': 'ask:7:no'}
    assert cardspec.derived_only(req, [[send, stray, edit, skip]]) == [[send, edit, skip]]
    assert cardspec.derived_only(req, [[send, edit, skip]]) == [[send, edit, skip]]
    monkeypatch.setattr(cardspec, 'validate', lambda *a, **k: [])
    # The card still goes, without the action its record does not derive: a card is never lost to this check.
    _text, buttons, _files = cardspec.checked(None, req, 'Suggested task: Reply to Dana about the review',
                                              [[send, stray, edit, skip]])
    assert buttons == [[send, edit, skip]]


def test_saved_external_call_names_its_connection(monkeypatch):
    from inkbox_claude.gate import cardtemplates, writekinds
    monkeypatch.setattr(writekinds, 'call_label', lambda *a: 'Save')
    monkeypatch.setattr(cardtemplates, 'connection_title', lambda *a: 'Team records')
    assert writekinds.button_label('save', tool='mcp__example__save_file') == 'Save to Team records'


def test_empty_and_internal_writes_have_no_default_buttons():
    from inkbox_claude.gate import askcard, writekinds
    for kind in ['work', 'prep', 'info', 'deadline', 'other', 'unknown']:
        assert writekinds.default_for(kind) == []
        assert writekinds.record_buttons({'kind': kind, 'task': 'Look up the notes.', 'writes': ['save']}, 7) == []
    assert writekinds.soft_actions([]) == []
    assert [b['text'] for row in askcard.suggestion_buttons(7, can_run=True, more=False) for b in row] == ['Edit', 'Skip']


def test_legacy_offer_without_a_record_has_only_words_first_controls():
    from inkbox_claude.gate import askcard, cardspec
    req = SimpleNamespace(id=7, state='suggested', summary='Suggestion: Find the notes',
                          status={'suggestion_id': 7})
    data = askcard.plain_offer_data(req, 7, 'Find the vendor notes.')
    assert data['writes'] == [] and data['edit'] is True
    assert cardspec.action_problems(req, [[{'text': 'Draft', 'callback_data': 'ask:7:yes'}]])


def test_combined_offer_check_uses_each_tasks_own_write():
    from inkbox_claude.gate import cardspec
    req = SimpleNamespace(id=7, state='suggested', status={'suggestion_bundle': [chat_reply_offer()]})
    assert cardspec.action_problems(req, [[{'text': 'Send: Reply to Dana', 'callback_data': 'ask:7:o0'}]]) == []
    assert cardspec.action_problems(req, [[{'text': 'Draft: Reply to Dana', 'callback_data': 'ask:7:o0'}]])


@pytest.mark.parametrize('path', ['rebuild', 'fallback'])
def test_card_check_also_takes_unrelated_actions_off_a_repaired_card(monkeypatch, path):
    from unittest.mock import Mock
    from inkbox_claude.gate import cardspec
    req = SimpleNamespace(id=7, state='suggested', status={'suggestion_id': 7, 'offer': chat_reply_offer()})
    good = [[{'text': 'Send', 'callback_data': 'ask:7:yes'}]]
    skip = {'text': 'Skip', 'callback_data': 'ask:7:no'}
    bad = [[{'text': 'Draft', 'callback_data': 'ask:7:yes'}, skip]]
    monkeypatch.setattr(cardspec, 'reply_of', lambda *a, **k: None)
    monkeypatch.setattr(cardspec, 'validate', Mock(side_effect=[['no header'], []] if path == 'rebuild' else None,
                                                  return_value=['no header']))
    monkeypatch.setattr(cardspec, '_rebuild', lambda *a: ('Rebuilt reply', bad) if path == 'rebuild' else None)
    monkeypatch.setattr(cardspec, 'last_resort', lambda *a, **k: ('Fallback reply', bad))
    _text, buttons, _files = cardspec.checked(None, req, 'Reply to Dana', good)
    assert buttons == [[skip]]
