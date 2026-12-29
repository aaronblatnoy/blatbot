"""Memory keeps what cannot be looked up again: an episode whose original lives in another system keeps a pointer
(gate/mempointer.py), the facts are still learned from the whole text, and every fact leads back to its original.
Every person, mailbox, chat, note and identifier here is invented; nothing reaches a live service."""

from __future__ import annotations

import json
import os
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude import accountledger, mailledger, whatsappledger
from inkbox_claude.console import brain, memgraph
from inkbox_claude.gate import (brainaccess, cardids, claudeledger, dream, episodes as E, graphmem, hosttools,
                                meetingnotes, memconvert, mempointer, savedtexts)
from tests.test_graphmem import _people_store

ROOT = Path(__file__).resolve().parent.parent
T0 = 1_765_000_000.0
MAIL_KEY = mailledger.account_key("demo-mail", "inbox@example.org")
MAIL_NAME = f"gmail-{MAIL_KEY}-18c0ffee0001"
MAIL_ORIGINAL = ("Date: Mon, 1 Dec 2026 09:00:00 -0500\nFrom: Dana Example <dana@example.org>\nTo: inbox@example.org\n"
                 "Cc: \nSubject: Quarterly plan\nAttachments: plan.pdf\n\nHi,\n\nThe launch moves to March. Two owners "
                 "are named. The budget is unchanged.\n\n" + "The details of every workstream follow below. " * 12
                 + "\n\nDana")
# Made-up words long enough that a pointer saves something (an item no longer than its pointer is kept whole).
MORE = " The details of every workstream follow below, one by one, with their owners and their dates." * 6


@pytest.fixture(autouse=True)
def names(monkeypatch, tmp_path):
    monkeypatch.setattr("inkbox_claude.instance.OWNER_NAME", "Sam Owner")
    monkeypatch.setenv("OWNER_NAME", "Sam Owner")
    monkeypatch.setenv("ASSISTANT_NAME", "Helper")
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.delenv("MEMORY_GRAPH_CONTAINER", raising=False)
    brainaccess.clear_cache()
    yield
    for system in list(mempointer.READERS):
        mempointer.set_reader(system, None)


def _mail_payload():
    return mailledger.episode("demo-mail", "inbox@example.org", {
        "id": "18c0ffee0001", "date": "Mon, 1 Dec 2026 09:00:00 -0500", "from": "Dana Example <dana@example.org>",
        "to": "inbox@example.org", "cc": "", "subject": "Quarterly plan", "attachments": ["plan.pdf"],
        "body": "Hi,\n\nThe launch moves to March. Two owners are named. The budget is unchanged." + MORE + "\n\nDana"})


def _writers(tmp_path, monkeypatch):
    """Every writer's payload, built from made-up data the way each writer builds it."""
    run = [{"id": 41, "at": T0, "sender_name": "Dana Example", "text": "The venue is booked for Friday. Bring cards." + MORE},
           {"id": 44, "at": T0 + 60, "sender_name": "Sam Owner", "text": "Great."}]
    out = {
        "graphmem.episode": graphmem.episode("tg:-77", "inbound", "[telegram group: Club | from: Bob]\nHello all." + MORE,
                                             "telegram", created_at=T0, message_id=12),
        "mailledger.episode": _mail_payload(),
        "accountledger.episode": accountledger.episode({"id": -100777, "title": "Example Team", "kind": "group"}, run),
        "whatsappledger.episode": whatsappledger.episode({"id": "ab12cd34ef56aa", "is_group": True}, "Book Club", run,
                                                         "whatsapp:group-1"),
        "claudeledger.payload": claudeledger.payload(
            {"name": "claude-0b6c5f0e-1111-4222-8333-944455556666-3-9", "at": T0, "day": "2026-12-01",
             "project": "demo-app"}, "Claude Code session on Sam's Mac, demo-app, 2026-12-01 (times US Eastern):\n"
            "- Sam chose the blue theme for the demo app.\n- The release is due Friday.\n-" + MORE, "blatbot", "Sam",
            "access owner"),
        "meetingnotes.graph_payload": meetingnotes.graph_payload({
            "note_id": "note_demo_1", "title": "Planning sync", "held_at": T0, "attendees": '["Dana Example", "Sam Owner"]',
            "summary": "We agreed on March. Dana owns the deck. Sam owns the budget." + MORE, "private_notes": "",
            "url": "https://notes.example.org/n/note_demo_1"}),
        "savedtexts.graph_payload": savedtexts.graph_payload({"id": 5, "title": "My bio", "text": "Sam builds things.",
                                                              "created_at": T0}),
    }
    from inkbox_claude.gate import taskgraph
    from inkbox_claude.gate.store import Store
    store = Store(str(tmp_path / "tasks.db"))
    tid = int(store.create_task("Send Dana the figures", [])["id"])
    store.set_task_progress(tid, {"done": ["Found the figures"], "left": ["Send them"], "by": "run", "at": T0})
    store.set_task_state(tid, "done", by="owner")
    out["taskgraph.payload"] = taskgraph.payload(store, store.get_task(tid))
    posted = []
    monkeypatch.setattr(graphmem, "backend", lambda: "graphiti")
    monkeypatch.setattr(graphmem, "enabled", lambda: True)
    monkeypatch.setattr(graphmem, "write_now", lambda payload: posted.append(payload) or True)
    dream._apply_add(9, {"after": {"fact": "Dana works in the Lisbon office.", "said_at": T0}})
    out["dream._apply_add"] = posted[0]
    return out


# ---- the table and the pointer ------------------------------------------------------------------------------------------
def test_the_kinds_table_says_what_each_kind_keeps():
    for prefix, k in mempointer.KINDS.items():
        assert k.prefix == prefix and k.what and k.keep in ("pointer", "whole")
        if k.keep == "pointer":
            assert k.system in mempointer.SYSTEMS and k.system in mempointer._BUILT_IN
        else:
            assert not k.system
    assert {p for p, k in mempointer.KINDS.items() if k.keep == "pointer"} == {
        "msg", "task", "gmail", "tgacct", "claude", "wa", "granola"}
    assert {p for p, k in mempointer.KINDS.items() if k.keep == "whole"} == {"text", "dream", "memory", "taskcard"}
    # His breakdown of memory types: his four kinds are the keys of TYPES, and every row names one of them, or says
    # it is only a pointer, or that his list has no place for it yet.
    assert set(mempointer.TYPES) == {"instructions", "about_him", "told_him", "task_progress"}
    assert all(k.type in mempointer.TYPES or k.type in (mempointer.POINTER_ONLY, mempointer.UNPLACED)
               for k in mempointer.KINDS.values())
    assert all(k.type == mempointer.POINTER_ONLY for p, k in mempointer.KINDS.items()
               if p in ("msg", "gmail", "tgacct", "wa", "granola", "claude"))


def test_every_writer_carries_a_kind_from_the_table_and_a_pointer_kind_a_valid_pointer(tmp_path, monkeypatch):
    payloads = _writers(tmp_path, monkeypatch)
    for writer, payload in payloads.items():
        for m in payload["messages"]:
            k = mempointer.KINDS.get(m.get("kind"))
            assert k is not None, f"{writer}: kind {m.get('kind')!r} is not in the table"
            assert mempointer.kind_of(m["name"]) == k.name_prefix, writer
            assert mempointer.check(payload) == (True, ""), writer
            assert m["content"].strip(), writer            # the graph still learns from the whole text
            if k.keep == "pointer":
                p = mempointer.parse(m["pointer"])
                assert p is not None and p.system == k.system and mempointer.validate(p) == [], writer
                assert len(m["pointer"]) < 1200, writer
            else:
                assert "pointer" not in m, writer


def test_no_writer_is_left_out_of_the_walk(tmp_path, monkeypatch):
    """A module that builds a graph payload ({"group_id": ..., "messages": [...]}) must be one of the walked writers."""
    walked = {"inkbox_claude/gate/graphmem.py", "inkbox_claude/mailledger.py", "inkbox_claude/accountledger.py",
              "inkbox_claude/whatsappledger.py", "inkbox_claude/gate/claudeledger.py", "inkbox_claude/gate/meetingnotes.py",
              "inkbox_claude/gate/savedtexts.py", "inkbox_claude/gate/dream.py", "inkbox_claude/gate/taskgraph.py"}
    found = set()
    for path in (ROOT / "inkbox_claude").rglob("*.py"):
        if re.search(r"""['"]group_id['"]\s*:[^\n]*['"]messages['"]\s*:""", path.read_text(encoding="utf-8")):
            found.add(str(path.relative_to(ROOT)))
    assert found <= walked, f"a writer the walk does not know: {sorted(found - walked)}"


def test_a_pointer_round_trips_and_a_bad_one_is_refused():
    p = mempointer.build("mail", connection="demo-mail", account=MAIL_KEY, ids={"message": "18c0ffee0001"},
                         link="https://mail.example.org/m/18c0ffee0001", at=T0, who=["Dana Example <dana@example.org>"],
                         title="Quarterly\nplan", gist="The launch moves to March. Two owners are named.")
    text = mempointer.render(p)
    assert text.startswith(mempointer.MARK) and "\ntitle: Quarterly plan\n" in text
    back = mempointer.parse(text)
    assert back == p and mempointer.valid(back)
    assert mempointer.parse("user: an ordinary whole episode") is None
    assert mempointer.validate(mempointer.build("nowhere", ids={"x": "1"}))
    assert mempointer.validate(mempointer.build("mail", ids={}))
    assert mempointer.validate(mempointer.build("mail", ids={"message": "has space"}))
    assert mempointer.validate(mempointer.Pointer("mail", {"message": "1"}, gist="One. Two. Three."))
    assert mempointer.build("mail", ids={"message": "1"}, link="javascript:alert(1)").link == ""


def test_the_gist_is_at_most_two_sentences_and_a_short_message_needs_none():
    g = mempointer.gist_of("Quarterly plan\nThe launch moves to March. Two owners are named. The budget is unchanged.",
                           title="Quarterly plan")
    assert g == "The launch moves to March. Two owners are named."
    assert mempointer.gist_of("See you at five.", short=mempointer.SHORT_CHARS) == ""
    long = "word " * 200
    assert len(mempointer.gist_of(long)) <= mempointer.GIST_CHARS + 3


# ---- writing ------------------------------------------------------------------------------------------------------------
def test_a_pointer_kind_payload_without_a_pointer_is_dropped_and_logged(monkeypatch, caplog):
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setattr(graphmem, "_last_error_log", 0.0)
    posted = []
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: posted.append(payload))
    payload = _mail_payload()
    del payload["messages"][0]["pointer"]
    with caplog.at_level(logging.WARNING):
        assert graphmem.write_now(payload) is False
    assert posted == [] and "without a valid pointer" in caplog.text
    broken = _mail_payload()
    broken["messages"][0]["pointer"] = mempointer.MARK + " the original lives in Mail\nsystem: mail"
    assert graphmem.write_now(broken) is False and posted == []
    assert graphmem.write_now(_mail_payload()) is True and len(posted) == 1


def test_a_message_queues_with_its_pointer_and_one_without_a_row_stays_whole(monkeypatch):
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    queued = []
    monkeypatch.setattr(graphmem._queue, "put_nowait", lambda item: queued.append(item))
    monkeypatch.setattr(graphmem, "_ensure_worker", lambda: None)
    words = ("remember the shed code is 1234, the side gate sticks in the rain, the spare key is under the blue pot "
             "by the back door, and the lights in the shed are on the switch behind the paint shelf")
    assert graphmem.record("tg:5", "inbound", words, "telegram", message_id=8)
    m = queued[0]["messages"][0]
    assert m["kind"] == "msg" and m["content"] == words
    p = mempointer.parse(m["pointer"])
    # The row's number, and what tells that row from another one given the same number later (chat, words).
    assert p.ids == {"message": "8", "chat": mempointer.digest("tg:5"), "words": mempointer.words_key(words)}
    assert p.gist == ""                                     # a short message: the pointer alone is enough
    assert graphmem.record("tg:5", "inbound", "a line with no stored row")
    assert "pointer" not in queued[1]["messages"][0]           # nothing elsewhere to point at: kept whole


def test_whole_kinds_are_written_as_before():
    payload = savedtexts.graph_payload({"id": 5, "title": "My bio", "text": "Sam builds things.", "created_at": T0})
    m = payload["messages"][0]
    assert m["kind"] == "text" and m["content"] == "My bio\nSam builds things." and "pointer" not in m
    m["pointer"] = mempointer.render(mempointer.build("messages", ids={"message": "1"}))
    assert mempointer.check(payload)[0] is False                # a kept text is never replaced by a pointer


# ---- reading: the search label, the memory tool, the console -------------------------------------------------------------
def _fact_with_sources(pointer_text):
    return {"uuid": "f-1", "fact": "The launch moves to March", "group_id": "blatbot", "valid_at": "2026-12-01T14:00:00Z",
            "episodes": [MAIL_NAME, "msg-2"],
            "sources": [{"episode": MAIL_NAME, "pointer": pointer_text}, {"episode": "msg-2", "pointer": ""}]}


def test_a_facts_label_carries_its_source_pointer(monkeypatch):
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    ptr = _mail_payload()["messages"][0]["pointer"]
    monkeypatch.setattr(graphmem, "_post", lambda *a, **k: {"facts": [_fact_with_sources(ptr)]})
    facts = graphmem.search("launch", "owner", True)
    block = graphmem.render(facts)
    assert 'The launch moves to March (since 2026-12-01) [from Mail "Quarterly plan"]' in block
    full = graphmem.render(facts, sources=True)
    assert 'from Mail "Quarterly plan", 2026-12-01, https://mail.google.com/mail/u/inbox@example.org/#all/18c0ffee0001' in full
    assert f"memory_episodes episode={MAIL_NAME}" in full and "from Messages (open it: memory_episodes episode=msg-2)" in full
    assert graphmem.render([{"fact": "no sources from an older service"}]) == "- no sources from an older service"


def test_a_reader_sees_only_the_sources_they_may_read(monkeypatch):
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    msg_ptr = mempointer.render(mempointer.build("messages", ids={"message": "3"}, title="group chat Elsewhere",
                                                 gist="A private plan."))
    monkeypatch.setattr(graphmem, "_post", lambda *a, **k: {"facts": [
        {"uuid": "f-2", "fact": "Ann likes tea", "group_id": "blatbot", "episodes": ["msg-1", "msg-3"],
         "sources": [{"episode": "msg-1", "pointer": ""}, {"episode": "msg-3", "pointer": msg_ptr}]}]})
    # No team chats here (an earlier test's store may still be registered as the team chats' lookup).
    monkeypatch.setattr(brainaccess, "_team_chats_lookup", lambda team: set())
    graphmem.set_chat_lookup(lambda ids: {1: "a", 3: "z"})
    try:
        out = graphmem.search("tea", "a", False, groups=["blatbot_a"])
    finally:
        graphmem.set_chat_lookup(None)
    assert [f["fact"] for f in out] == ["Ann likes tea"]
    assert [s["episode"] for s in out[0]["sources"]] == ["msg-1"]      # chat z's title and gist stay hidden
    assert "A private plan" not in graphmem.render(out, sources=True)


@pytest.fixture
def graph(monkeypatch, tmp_path):
    """A made-up graph store holding one mail episode that keeps a pointer."""
    store, _ann, _bob = _people_store(tmp_path)
    monkeypatch.setenv("MEMORY_GRAPH_URL", "http://neo4j.invalid:7474")
    pointer = _mail_payload()["messages"][0]["pointer"]
    rows = {"0b6c5f0e-1111-4222-8333-944455556666": {"id": "0b6c5f0e-1111-4222-8333-944455556666", "name": MAIL_NAME,
                                                     "content": pointer, "at": "2026-12-01T14:00:00Z"}}
    # The episode and a fact's episodes come from the memory service over HTTP (tests/fake_memory_service.py).
    from tests.fake_memory_service import serve
    serve(monkeypatch, rows, {"f-1": {"episodes": [MAIL_NAME]}})
    monkeypatch.setattr(memgraph, "episode_facts", lambda uuid, limit=40: [])
    monkeypatch.setattr(memgraph, "ledger_after", lambda **kw: [])
    monkeypatch.setattr(memgraph, "ledger_episodes", lambda **kw: [])
    calls, calls_gone = [], []

    def fake_mail(p, _store):
        calls.append(p.ids)
        return None if calls_gone else MAIL_ORIGINAL
    mempointer.set_reader("mail", fake_mail)
    return SimpleNamespace(store=store, calls=calls, gone=calls_gone, ref="g-0b6c5f0e-1111-4222-8333-944455556666")


def test_the_memory_tool_opens_the_original_through_the_systems_reader(graph):
    out = hosttools.memory_episodes({"episode": graph.ref}, None, graph.store)
    assert "The launch moves to March. Two owners are named. The budget is unchanged." in out
    assert 'source: Mail "Quarterly plan", 2026-12-01' in out and graph.calls == [{"message": "18c0ffee0001"}]
    by_fact = hosttools.memory_episodes({"fact": "f-1"}, None, graph.store)
    assert "learned from" in by_fact and "The budget is unchanged." in by_fact


def test_the_memory_tool_refuses_a_reader_with_no_access_to_the_source(graph):
    for args in ({"episode": graph.ref}, {"episode": MAIL_NAME}, {"fact": "f-1"}):
        out = hosttools.memory_episodes(args, ["blatbot_im-ann", "addr:ann@example.com"], graph.store)
        assert out.startswith("No episode") and "March" not in out
    assert graph.calls == []                                   # the mailbox was never read for them


def test_a_gone_original_says_so_in_one_line_and_gives_the_gist(graph):
    graph.gone.append(True)
    out = hosttools.memory_episodes({"episode": graph.ref}, None, graph.store)
    assert "The original could not be opened (it is no longer in Mail)" in out
    assert "The launch moves to March. Two owners are named." in out and "The budget is unchanged" not in out


def test_a_message_pointer_opens_the_stored_message_row(tmp_path):
    store, _ann, _bob = _people_store(tmp_path)
    mid = store.add_message("im-ann", "inbound", "The garden room holds forty people.", "imessage")
    p = graphmem.message_pointer(mid, created_at=T0, who="Ann", chat_id="im-ann",
                                 row_text="The garden room holds forty people.")
    assert mempointer.open_original(p, store) == ("The garden room holds forty people.", "")
    assert mempointer.open_original(graphmem.message_pointer(mid + 99, chat_id="im-ann"), store)[0] is None


def test_the_console_shows_a_pointer_episodes_fields_and_its_original(graph):
    view = brain.episode(graph.store, graph.ref)["episode"]
    assert view["original"] == "opened" and view["kind"] == "mail" and view["subject"] == "Quarterly plan"
    assert view["text"].startswith("Hi,\n\nThe launch moves to March.")
    assert view["pointer"] == {"system": "Mail", "title": "Quarterly plan", "at": "2026-12-01T14:00:00+00:00",
                               "link": "https://mail.google.com/mail/u/inbox@example.org/#all/18c0ffee0001",
                               "who": ["Dana Example <dana@example.org>"],
                               "gist": "The launch moves to March. Two owners are named."}
    assert view["source"].startswith('source: Mail "Quarterly plan", 2026-12-01')
    assert MAIL_KEY not in json.dumps(view["pointer"]) and "_pointer" not in view
    graph.gone.append(True)
    gone = brain.episode(graph.store, graph.ref)["episode"]
    assert gone["original"] == "gone" and gone["text"] == "The launch moves to March. Two owners are named."
    assert "could not be opened" in gone["source"]


def test_nothing_a_card_shows_from_a_pointer_is_an_opaque_identifier(tmp_path, monkeypatch):
    for writer, payload in _writers(tmp_path, monkeypatch).items():
        m = payload["messages"][0]
        if "pointer" not in m:
            continue
        p = mempointer.parse(m["pointer"])
        line = mempointer.card_line(p)
        assert not cardids.has_ids(line) and cardids.guard(line) == line, (writer, line)
        assert line.startswith(p.label + ": ")
        shown = mempointer.public(p)
        assert "ids" not in shown and "account" not in shown
        assert not any(cardids.has_ids(str(shown[k])) for k in ("system", "title")), writer


# ---- the existing episodes: the dry run -------------------------------------------------------------------------------------
class FakeGraph:
    """A made-up graph store's episodes, paged in (name, id) order after one episode, as memgraph.episode_page."""

    def __init__(self, rows):
        self.rows = {r["id"]: dict(r) for r in rows}
        self.sets = []

    def page(self, after, limit, after_id=""):
        got = sorted((r for r in self.rows.values() if (r["name"], r["id"]) > (after, after_id)),
                     key=lambda r: (r["name"], r["id"]))
        return [dict(r) for r in got[:limit]]

    def set_content(self, uuid, old, new):
        self.sets.append(uuid)
        r = self.rows.get(uuid)
        if r is None or r["content"] != old:
            return False
        r["content"] = new
        return True


def _iso(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _made_up_graph(store, monkeypatch=None):
    garden = "The garden room holds forty people. The hall holds more." + MORE
    mid = store.add_message("im-ann", "inbound", garden, "imessage")
    at = store.message_row(mid)["created_at"]
    note = {"note_id": "note_demo_1", "title": "Planning sync", "held_at": T0, "ends_at": None,
            "attendees": ["Dana Example"], "summary": "We agreed on March." + MORE, "private_notes": "",
            "context": "", "transcript": None, "url": "https://notes.example.org/n/note_demo_1", "remote_updated": "x"}
    meetingnotes.upsert(store, note, T0)
    # The assistant's own line: a day whose message is the gateway's own stored row of that chat.
    books = "Bring the books on Friday." + MORE
    wa_mid = store.add_message("whatsapp:group-1", "inbound", books, "whatsapp")
    with store._lock:
        store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (T0 + 30, wa_mid))
        store._db.commit()
    wa = ("WhatsApp group chat Book Club: WhatsApp group chat Book Club, 2025-12-06 (times US Eastern):\n"
          "[00:46] Dana Example: " + books)
    other_key = mailledger.account_key("demo-mail", "old@example.org")
    tg = ("Telegram group chat Example Team: Telegram group chat Example Team, 2026-12-01 (times US Eastern):\n"
          "[09:05] Dana Example: The venue is booked." + MORE + "\n[09:07] Sam Owner: Great.")
    rows = [
        {"id": "u01", "name": f"msg-{mid}", "content": "Ann: " + garden, "at": _iso(at)},
        {"id": "u02", "name": "msg-99999", "content": "Ann: a message whose row is gone"},
        {"id": "u03", "name": "msg-1794523875000", "content": "Sam Owner: written without a row id"},
        {"id": "u04", "name": MAIL_NAME, "content": "Owner mail: " + MAIL_ORIGINAL, "at": "2026-12-01T14:00:00Z"},
        {"id": "u05", "name": f"gmail-{MAIL_KEY}-18c0ffee0002", "content": "Owner mail: " + MAIL_ORIGINAL},
        {"id": "u06", "name": f"gmail-{other_key}-18c0ffee0003", "content": "Owner mail: " + MAIL_ORIGINAL},
        {"id": "u07", "name": "tgacct--100777-41-44", "content": tg, "at": "2026-12-01T14:05:00Z"},
        {"id": "u08", "name": "wa-ab12cd34ef56-1765000000-1765000060", "content": wa, "at": _iso(T0)},
        {"id": "u09", "name": "wa-ffffffffffff-1765000000-1765000060", "content": "WhatsApp group chat Gone: x"},
        {"id": "u10", "name": "claude-0b6c5f0e-1111-4222-8333-944455556666-3-9",
         "content": "Claude Code session: Claude Code session on Sam's Mac, demo-app, 2026-12-01 (times US Eastern):\n"
                    "- Sam chose the blue theme." + MORE},
        {"id": "u11", "name": "granola-note_demo_1", "content": "Meeting notes: " + meetingnotes.body(note),
         "at": _iso(T0)},
        {"id": "u12", "name": "granola-note_gone_2", "content": "Meeting notes: Old sync"},
        {"id": "u13", "name": "text-5", "content": "Sam Owner: My bio\nSam builds things."},
        {"id": "u14", "name": "dream-9", "content": "Sam Owner (as corrected): Dana works in Lisbon."},
        {"id": "u15", "name": "tgacct--100777-50-52",
         "content": mempointer.render(mempointer.build("telegram", ids={"chat": "-100777", "first": "50", "last": "52"}))},
    ]
    (Path(os.environ["INKBOX_CLAUDE_HOME"]) / "whatsapp-ledger.json").write_text(
        json.dumps({"access": {"ab12cd34ef56": {"chat": "whatsapp:group-1"}}}))
    brainaccess.clear_cache()
    rec = memconvert.Recorded(store, mailboxes={MAIL_KEY: ("demo-mail", "inbox@example.org"),
                                                other_key: ("demo-mail", "old@example.org")},
                              mail_people=lambda name: frozenset({"dana@example.org"}) if name == MAIL_NAME else None,
                              ledger_chat=lambda name: "whatsapp:group-1" if "ab12cd34ef56" in name else None)
    return FakeGraph(rows), rec


def test_the_dry_run_counts_each_kind_and_changes_nothing(tmp_path):
    store, _ann, _bob = _people_store(tmp_path)
    fake, rec = _made_up_graph(store)
    before = json.dumps(fake.rows, sort_keys=True)
    report = memconvert.dry_run(fake, rec)
    assert json.dumps(fake.rows, sort_keys=True) == before and fake.sets == []
    assert {k: (r["items"], r["confirmed"]) for k, r in report.items()} == {
        "msg": (3, 1), "gmail": (3, 0), "tgacct": (2, 0), "wa": (2, 1), "claude": (1, 0), "granola": (2, 1),
        "text": (1, 0), "dream": (1, 0)}
    U = memconvert.UNCONFIRMED
    assert report["msg"]["not_confirmed"] == {f"{U}: no stored message has its words": 1,
                                              "written without a message id": 1}
    outside = f"{U}: it lives outside and was not opened to compare (--open-outside opens it)"
    assert report["gmail"]["not_confirmed"] == {"who was on it is not kept yet": 2, outside: 1}
    assert report["tgacct"]["not_confirmed"] == {outside: 1} and report["tgacct"]["already"] == 1
    assert report["wa"]["not_confirmed"] == {"no gateway chat on the ledger's list": 1}
    assert report["claude"]["not_confirmed"] == {
        f"{U}: the session file is on the owner's own computer, which this server does not open": 1}
    assert report["granola"]["not_confirmed"] == {f"{U}: no stored meeting note has its number": 1}
    assert report["msg"]["chars_now"] > report["msg"]["chars_after"]
    assert report["text"]["chars_now"] == report["text"]["chars_after"]
    text = memconvert.text_report(report)
    assert "stays whole: who was on it is not kept yet (2)" in text and "characters:" in text


def test_the_step_backs_up_first_resumes_and_can_be_undone(tmp_path):
    store, _ann, _bob = _people_store(tmp_path)
    fake, rec = _made_up_graph(store)
    rec.open_outside = True             # the mailbox and the chat account opened to compare (faked here)
    mempointer.set_reader("mail", lambda p, _s: MAIL_ORIGINAL if p.ids == {"message": "18c0ffee0001"} else None)
    tg_text = fake.rows["u07"]["content"].split(": ", 1)[1]
    mempointer.set_reader("telegram", lambda p, _s: tg_text)
    original = {k: r["content"] for k, r in fake.rows.items()}
    backup, state = tmp_path / "backup.jsonl", tmp_path / "state.json"
    first = memconvert.apply(fake, rec, backup=backup, state=state, batch=4, max_batches=1)
    assert first["batches"] == 1 and json.loads(state.read_text())["after"]
    rest = memconvert.apply(fake, rec, backup=backup, state=state, batch=4)
    assert first["replaced"] + rest["replaced"] == 5
    saved = [json.loads(line) for line in backup.read_text().splitlines()]
    assert sorted(b["id"] for b in saved) == ["u01", "u04", "u07", "u08", "u11"]
    for b in saved:
        assert b["content"] == original[b["id"]] and mempointer.is_pointer(fake.rows[b["id"]]["content"])
    assert fake.rows["u13"]["content"] == original["u13"]          # a kept text stays whole
    assert fake.rows["u10"]["content"] == original["u10"]          # a session day is never confirmed: stays whole
    assert memconvert.undo(fake, backup) == {"restored": len(saved), "skipped": 0}
    assert {k: r["content"] for k, r in fake.rows.items()} == original


def test_the_built_in_readers_answer_in_the_shape_the_episode_stored(tmp_path, monkeypatch):
    store, _ann, _bob = _people_store(tmp_path)
    # The owner's chat account: its read-only reader, faked; the run's messages come back as the old transcript.
    class FakeAccount(accountledger.Reader):
        async def read(self, chat, after, limit):
            assert (chat, after) == (-100777, 40)
            return [{"id": 41, "at": T0, "sender_name": "Dana Example", "text": "The venue is booked."},
                    {"id": 44, "at": T0 + 60, "sender_name": "Sam Owner", "text": "Great."},
                    {"id": 45, "at": T0 + 90, "sender_name": "Dana Example", "text": "outside the run"}]
    monkeypatch.setattr(accountledger, "SubprocessReader", FakeAccount)
    tg = mempointer.parse(_writers(tmp_path, monkeypatch)["accountledger.episode"]["messages"][0]["pointer"])
    text, why = mempointer.open_original(tg, store)
    assert why == "" and text.startswith("Telegram group chat Example Team, ") and "outside the run" not in text
    ep = E.from_graph({"id": "u7", "name": "tgacct--100777-41-44", "content": text, "at": "2026-12-06T05:46:40Z"})
    assert [m["text"] for m in ep["messages"]] == ["The venue is booked.", "Great."]
    # The assistant's own line: the gateway's stored rows of the chat the ledger lists for that conversation.
    (tmp_path / "whatsapp-ledger.json").write_text(json.dumps({"access": {"ab12cd34ef56": {"chat": "whatsapp:group-1"}}}))
    brainaccess.clear_cache()
    mid = store.add_message("whatsapp:group-1", "inbound", "Bring the books on Friday.", "whatsapp")
    with store._lock:
        store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (T0 + 30, mid))
        store._db.commit()
    wa = mempointer.build("whatsapp", ids={"conversation": "ab12cd34ef56", "first": int(T0), "last": int(T0) + 60},
                          title="group chat Book Club")
    text, why = mempointer.open_original(wa, store)
    assert why == "" and text.startswith("WhatsApp group chat Book Club, ") and "Bring the books on Friday." in text
    # A meeting note: the stored meeting_notes row, as the graph was given it.
    meetingnotes.upsert(store, {"note_id": "note_demo_1", "title": "Planning sync", "held_at": T0, "ends_at": None,
                                "attendees": ["Dana Example"], "summary": "We agreed on March.", "private_notes": "",
                                "context": "", "transcript": "the whole call", "url": "", "remote_updated": "x"}, T0)
    text, _ = mempointer.open_original(mempointer.build("meetings", ids={"note": "note_demo_1"}), store)
    assert text.startswith("Planning sync\n") and "We agreed on March." in text and "the whole call" not in text
    # A coding session's file is on the owner's own computer, which the server does not open: said, not guessed.
    gone, why = mempointer.open_original(mempointer.build("sessions", ids={"session": "s1"}), store)
    assert gone is None and why == "the session file is on the owner's own computer, which this server does not open"
