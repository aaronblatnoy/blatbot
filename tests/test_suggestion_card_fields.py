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
