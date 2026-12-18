"""Episodes that point to where their words live (gate/pointers.py): the one write funnel (graphmem), every reader that
opens an episode (gate/episodes.py, the console's Brain view, the memory_episodes run tool), a source that no longer has
the item, the one access rule, a finished run's line, the WhatsApp ledger's one copy, and the read-only preview. Old
episodes (no holder) read exactly as before. Every name, number, chat and message here is invented; the graph and every
source are fakes answered in memory."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from inkbox_claude import accountledger, mailledger, whatsappledger
from inkbox_claude.console import brain, memgraph
from inkbox_claude.gate import brainaccess, brainoverrides, episodes as E, graphmem, hosttools, pointers, savedtexts
from tests.test_brain_episodes import MAIL, TRANSCRIPT
from tests.test_graphmem import _people_store

UUID = "0b6c5f0e-1111-4222-8333-944455556666"
DAY = 1_796_133_600.0          # an invented morning, 2026-12-01 in US Eastern


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setenv("OWNER_NAME", "Sam Owner")
    monkeypatch.setattr("inkbox_claude.instance.OWNER_NAME", "Sam Owner")
    monkeypatch.setenv("ASSISTANT_NAME", "Blatbot")
    monkeypatch.delenv("MEMORY_POINTERS", raising=False)
    monkeypatch.delenv("MEMORY_POINTER_KINDS", raising=False)
    for v in ("MEMORY_GRAPH_URL", "MEMORY_GRAPH_CONTAINER", "GRAPHITI_URL"):
        monkeypatch.delenv(v, raising=False)
    pointers.clear_cache()
    pointers._ready.update(at=-1e9, value=False)
    yield
    for k in ("telegram", "whatsapp", "mail"):
        pointers.set_reader(k, None)
    graphmem.set_chat_lookup(None)


class Graph:
    """The graph service: POST /messages, POST /episodes/status, GET /healthcheck."""

    def __init__(self, pointers_part=True):
        self.posted = []
        self.present = set()
        self.queued = set()
        self.health = {"status": "healthy", **({"pointers": 1} if pointers_part else {})}
        self.on_post = "present"        # what a posted name becomes: present, queued, or dropped

    def post(self, path, payload, timeout):
        if path == "/episodes/status":
            names = payload["names"]
            return {"present": [n for n in names if n in self.present], "queued": [n for n in names if n in self.queued]}
        assert path == "/messages"
        self.posted.append(payload)
        for m in payload["messages"]:
            if self.on_post == "present":
                self.present.add(m["name"])
            elif self.on_post == "queued":
                self.queued.add(m["name"])
        return {"success": True}

    def get(self, path, timeout):
        assert path == "/healthcheck"
        if isinstance(self.health, Exception):
            raise self.health
        return self.health


@pytest.fixture
def graph(monkeypatch):
    g = Graph()
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.invalid")
    monkeypatch.setenv(pointers.CONFIRM_ENV, "0")
    monkeypatch.setenv(pointers.KINDS_ENV, "all")       # every kind; the default list has its own tests
    monkeypatch.setattr(graphmem, "_post", g.post)
    monkeypatch.setattr(graphmem, "_get", g.get)
    return g


def _tg_payload():
    chat = {"id": -900, "title": "Example Team", "kind": "group"}
    run = [{"id": 5, "at": DAY + 300, "sender_name": "Dana Example", "text": "The venue is booked."},
           {"id": 7, "at": DAY + 420, "sender_name": "Sam Owner", "text": "Great, which room?"}]
    return accountledger.episode(chat, run), run


# ---- the funnel: the holder per kind, the line, the name ------------------------------------------------------------------
def test_each_kind_names_where_its_words_live():
    tg, _ = _tg_payload()
    name, holder, line = pointers.describe(tg["messages"][0])
    assert name == "tgacct--900-5-7" and holder == {"kind": "telegram", "chat": "-900", "first": 5, "last": 7}
    assert line.splitlines() == ["Telegram group chat Example Team, 2026-12-01 (times US Eastern):",
                                 "2 messages, 09:05 to 09:07, from Dana Example, Sam Owner"]
    mail = {"name": "gmail-0123456789abcdef-m1", "content": MAIL, "timestamp": "2026-12-01T14:00:00+00:00"}
    _, holder, line = pointers.describe(mail)
    assert holder == {"kind": "mail", "account": "0123456789abcdef", "id": "m1"}
    assert "Subject: Venue" in line and "The hall is ours" not in line and "Cc:" not in line
    assert pointers.describe({"name": "wa-0123456789ab-100-200", "content": "WhatsApp group chat Club, 2026-12-01 "
                              "(times US Eastern):\n[09:05] Ann: hi"})[1] == {"kind": "whatsapp", "conv": "0123456789ab",
                                                                             "first": 100, "last": 200}
    assert pointers.describe({"name": "granola-note_abc1", "content": "Venue sync\nHeld Dec 1\n\nSummary\nwords"})[1:] == (
        {"kind": "granola", "note": "note_abc1"}, "Venue sync\nHeld Dec 1")
    _, holder, line = pointers.describe({"name": "text-4", "content": "Door code\n1234", "timestamp": "2026-12-01T14:00:00Z"})
    assert holder == {"kind": "text", "id": 4} and line.startswith("Door code, kept word for word") and "1234" not in line
    assert pointers.describe({"name": "dream-9", "content": "Dana works at Acme", "role": "Sam Owner (as corrected)"})[1] == \
        {"kind": "dream", "id": 9}
    # A message with no stored row, or any kind not listed, keeps its words.
    assert pointers.describe({"name": "msg-1797000000000", "content": "x"})[1] is None
    assert pointers.describe({"name": "something-else", "content": "x"})[1] is None


def test_a_stored_message_points_to_its_row_with_a_name_that_never_repeats(monkeypatch):
    ep = graphmem.episode("tg:-77", "inbound", "[telegram group: Club | from: Bob]\nI vote for the hall.", "telegram",
                          created_at=DAY, message_id=12, speaker="Bob")["messages"][0]
    name, holder, line = pointers.describe(ep)
    assert holder == {"kind": "message", "id": 12, "chat": "tg:-77", "role": "user"}
    assert name.startswith("msg-12-") and len(name) == len("msg-12-") + 8
    assert line == "Bob in group chat Club over telegram, 2026-12-01 09:00" and "tg:-77" not in line
    again = pointers.describe(dict(ep))[0]
    other_chat = pointers.describe(graphmem.episode("owner", "inbound", "I vote for the hall.", "telegram", created_at=DAY,
                                                    message_id=12)["messages"][0])[0]
    more_words = pointers.describe(dict(ep, content="I vote for the garden."))[0]
    assert again == name and len({name, other_chat, more_words}) == 3
    # The provenance and access code reads both forms as the same row.
    assert brainaccess.msg_id(name) == 12 and brainaccess.episode_key(name) == "msg-12"
    assert graphmem.message_ids([{"episodes": [name, "msg-7", "msg-1794523875000"]}]) == [12, 7]
    monkeypatch.setattr(brainaccess, "TEAMS", ())          # no team: nothing else is looked up
    brainaccess.clear_cache()
    assert brainaccess.classify(name, "tg:-77")[0] == "msg"
    assert brainoverrides.target("episode", name) == brainoverrides.target("episode", "msg-12")


def test_the_body_goes_out_unchanged_when_the_graph_service_lacks_its_part(graph):
    graph.health = {"status": "healthy"}
    payload, _ = _tg_payload()
    assert graphmem.write_now(payload) is True
    assert graph.posted == [payload]            # exactly today's body: no pointer, no holder, the same name
    assert "pointer" not in graph.posted[0]["messages"][0]


def test_a_failed_check_keeps_the_last_real_answer(graph):
    assert pointers.on() is True
    graph.health = OSError("down")
    pointers._ready["at"] = -1e9
    assert pointers.on() is True                # an outage never flips how episodes are written
    pointers._ready.update(at=-1e9, value=False)
    assert pointers.on() is False               # never seen ready: today's behaviour


def test_the_switch_turns_it_off(graph, monkeypatch):
    monkeypatch.setenv("MEMORY_POINTERS", "0")
    payload, _ = _tg_payload()
    assert graphmem.write_now(payload) is True and graph.posted == [payload]


def test_a_pointer_write_carries_its_line_and_holder_and_keeps_the_words_for_learning(graph):
    payload, _ = _tg_payload()
    assert graphmem.write_now(payload) is True
    sent = graph.posted[0]["messages"][0]
    assert sent["content"] == payload["messages"][0]["content"]          # the graph learns from every word once
    assert json.loads(sent["holder"])["kind"] == "telegram" and sent["pointer"].startswith("Telegram group chat")


def test_a_name_the_graph_holds_is_not_posted_again(graph):
    payload, _ = _tg_payload()
    graph.present.add("tgacct--900-5-7")
    assert graphmem.write_now(payload) is True and graph.posted == []
    graph.present.clear()
    graph.queued.add("tgacct--900-5-7")
    assert graphmem.write_now(payload) is False and graph.posted == []    # queued there: not done, not posted twice


def test_done_only_once_the_episode_is_in_the_graph(graph):
    payload, _ = _tg_payload()
    graph.on_post = "queued"
    assert graphmem.write_now(payload) is False and len(graph.posted) == 1
    assert graphmem.write_now(payload) is False and len(graph.posted) == 1   # still queued: waited for, not posted
    graph.queued.clear()
    graph.present.add("tgacct--900-5-7")
    assert graphmem.write_now(payload) is True and len(graph.posted) == 1
    # A write the service dropped (it failed it) is posted again on the next try.
    graph.on_post = "dropped"
    other = json.loads(json.dumps(payload))
    other["messages"][0]["name"] = "tgacct--900-8-9"
    assert graphmem.write_now(other) is False and graphmem.write_now(other) is False and len(graph.posted) == 3


def test_a_kept_text_is_marked_written_only_when_its_episode_exists(graph, tmp_path):
    store, _, _ = _people_store(tmp_path)
    marked = []
    store.mark_text_in_graph = lambda tid: marked.append(tid)
    row = {"id": 6, "title": "Door code", "text": "1234", "created_at": DAY}
    graph.on_post = "queued"
    assert savedtexts.write_to_graph(store, row) is False and marked == []
    graph.queued.clear()
    graph.present.add("text-6")
    assert savedtexts.write_to_graph(store, row) is True and marked == [6]


def test_a_stored_message_queued_for_the_graph_is_not_posted_twice(graph, monkeypatch):
    monkeypatch.setattr(graphmem, "_ensure_worker", lambda: None)
    while not graphmem._queue.empty():
        graphmem._queue.get_nowait()
    graphmem.record("tg:-77", "inbound", "I vote for the hall.", "telegram", created_at=DAY, message_id=12)
    graphmem.record("tg:-77", "inbound", "I vote for the hall.", "telegram", created_at=DAY, message_id=12)
    for _ in range(2):
        item = graphmem._queue.get_nowait()
        graphmem._send(item, pointers.on())
    assert len(graph.posted) == 1 and graph.posted[0]["messages"][0]["name"].startswith("msg-12-")


# ---- readers: old episodes read as before, pointer episodes open at their holder ----------------------------------------------
class TelegramReader:
    def __init__(self, msgs=None, fail=False):
        self.msgs, self.fail, self.calls = msgs or [], fail, []

    async def read(self, chat, after, limit):
        self.calls.append((chat, after, limit))
        if self.fail:
            raise RuntimeError("reader down")
        return [m for m in self.msgs if int(m["id"]) > after][:limit]


def _pointer_row(payload, uuid=UUID):
    m = pointers.wire(payload, True, pointers.ALL_KINDS)["messages"][0]
    return {"id": uuid, "name": m["name"], "content": m["pointer"], "holder": m["holder"], "at": m["timestamp"]}


def test_an_old_episode_reads_exactly_as_before():
    row = {"id": "u1", "name": "tgacct--900-5-9", "content": TRANSCRIPT, "at": "2026-12-01T14:05:00Z"}
    assert E.from_graph(row) == E.from_graph(dict(row), opened=True) == E.from_graph(dict(row, holder=None), opened=True)


def test_a_telegram_pointer_lists_its_line_and_opens_at_its_source():
    payload, run = _tg_payload()
    reader = TelegramReader(run + [{"id": 8, "at": DAY + 500, "sender_name": "Dana Example", "text": "next day's?"}])
    pointers.set_reader("telegram", reader)
    row = _pointer_row(payload)
    listed = E.from_graph(row)
    assert reader.calls == [] and listed["line"] == "2 messages, 09:05 to 09:07, from Dana Example, Sam Owner"
    opened = E.from_graph(row, opened=True)
    before = E.from_graph(dict(row, content=payload["messages"][0]["content"], holder=None))
    assert reader.calls == [(-900, 4, 52)]
    assert {k: opened[k] for k in ("kind", "who", "where", "text", "messages")} == \
        {k: before[k] for k in ("kind", "who", "where", "text", "messages")}
    assert not opened.get("gone")


def test_a_mail_pointer_opens_by_its_id(monkeypatch):
    monkeypatch.setenv("MAIL_LEDGER_ACCOUNTS", "mailbox_one=sam@example.org")
    key = mailledger.account_key("mailbox_one", "sam@example.org")
    asked = []

    async def call(tool, args):
        asked.append((tool, args["message_ids"]))
        return json.dumps({"messages": [{"id": "m1", "date": "Mon, 1 Dec 2026 09:00:00 -0500",
                                         "from": "Dana Example <dana@example.org>", "to": "Sam Owner <sam@example.org>",
                                         "cc": "", "subject": "Venue", "body": "Hi Sam,\n\nThe hall is ours.\n\nDana",
                                         "attachments": ["floorplan.pdf"]}]})

    pointers.set_reader("mail", call)
    payload = mailledger.episode("mailbox_one", "sam@example.org", {
        "id": "m1", "date": "Mon, 1 Dec 2026 09:00:00 -0500", "from": "Dana Example <dana@example.org>",
        "to": "Sam Owner <sam@example.org>", "cc": "", "subject": "Venue", "body": "Hi Sam,\n\nThe hall is ours.\n\nDana",
        "attachments": ["floorplan.pdf"]})
    row = _pointer_row(payload)
    assert row["name"] == f"gmail-{key}-m1"
    listed = E.from_graph(row)
    assert listed["subject"] == "Venue" and listed["line"] == "Venue" and "hall is ours" not in json.dumps(listed)
    opened = E.from_graph(row, opened=True)
    assert asked == [("mcp__mailbox_one__get_gmail_messages_content_batch", ["m1"])]
    assert opened["text"] == "Hi Sam,\n\nThe hall is ours.\n\nDana" and opened["mail_files"] == ["floorplan.pdf"]


def test_a_source_that_no_longer_has_it_says_so_with_its_line_and_what_was_learned(monkeypatch, tmp_path):
    store, _, _ = _people_store(tmp_path)
    payload, _ = _tg_payload()
    pointers.set_reader("telegram", TelegramReader([]))
    row = _pointer_row(payload)
    monkeypatch.setenv("MEMORY_GRAPH_URL", "http://neo4j.invalid:7474")
    monkeypatch.setattr(memgraph, "episodes_by_ids", lambda ids: [row] if UUID in ids else [])
    monkeypatch.setattr(memgraph, "episodes_by_names", lambda names: [row] if row["name"] in names else [])
    monkeypatch.setattr(memgraph, "episode_facts", lambda uuid, limit=40: [
        {"id": "f1", "rel": "BOOKED", "fact": "Dana booked the hall.", "valid": "", "invalid": "",
         "nodes": [{"id": "n1", "name": "Dana Example"}, {"id": "n2", "name": "the hall"}]}])
    ep = E.get(store, f"g-{UUID}")
    assert ep["gone"] is True and ep["text"].startswith("This conversation is no longer in Telegram.")
    assert "2 messages, 09:05 to 09:07" in ep["text"] and ep["learned"] == ["Dana booked the hall."]
    view = brain.episode(store, f"g-{UUID}")
    assert view["episode"]["facts"][0]["fact"] == "Dana booked the hall."
    assert "holder" not in view["episode"] and "-900" not in view["episode"]["text"] and "{" not in view["episode"]["text"]
    out = hosttools.memory_episodes({"episode": f"g-{UUID}", "around": 0}, None, store)
    assert "no longer in Telegram" in out and "Dana booked the hall." in out and "holder" not in out
    # A source that cannot be read just now says that, and is asked again next time.
    pointers.clear_cache()
    pointers.set_reader("telegram", TelegramReader(fail=True))
    assert E.get(store, f"g-{UUID}")["text"].startswith("Telegram could not be read just now.")


def test_a_pointer_episode_follows_the_one_access_rule(monkeypatch, tmp_path):
    (tmp_path / "account-ledger.json").write_text(json.dumps({"access": {"-900": {"team": "cobalt", "members": [501]}}}))
    brainaccess.clear_cache()
    monkeypatch.setattr(brainaccess, "TEAMS", ("cobalt",))
    store, _, _ = _people_store(tmp_path)
    payload, run = _tg_payload()
    pointers.set_reader("telegram", TelegramReader(run))
    row = _pointer_row(payload)
    monkeypatch.setenv("MEMORY_GRAPH_URL", "http://neo4j.invalid:7474")
    monkeypatch.setattr(memgraph, "episodes_by_ids", lambda ids: [row])
    member = ["blatbot_tg_501", "team:cobalt", "tgmember:501"]
    assert E.get(store, f"g-{UUID}", groups=member)["messages"][0]["text"] == "The venue is booked."
    assert E.get(store, f"g-{UUID}", groups=["blatbot_tg_601", graphmem.ALL_CHATS]) is None
    assert E.get(store, f"g-{UUID}", groups=[]) is None


def test_a_stored_message_opens_from_its_row_and_says_so_when_the_row_is_gone(monkeypatch, tmp_path):
    store, _, _ = _people_store(tmp_path)
    graphmem.set_chat_lookup(store.message_chats)
    mid = store.add_message("im-ann", "inbound", "The garden room holds 40.", "imessage")
    ep = graphmem.episode("im-ann", "inbound", "The garden room holds 40.", "imessage", created_at=DAY, message_id=mid,
                          speaker="Ann")
    m = pointers.wire(ep, True, pointers.ALL_KINDS)["messages"][0]
    row = {"id": UUID, "name": m["name"], "content": m["pointer"], "holder": m["holder"], "at": m["timestamp"]}
    monkeypatch.setenv("MEMORY_GRAPH_URL", "http://neo4j.invalid:7474")
    monkeypatch.setattr(memgraph, "episodes_by_names", lambda names: [row] if row["name"] in names else [])
    monkeypatch.setattr(memgraph, "episode_facts", lambda uuid, limit=40: [{"id": "f2", "fact": "The garden room holds 40."}])
    opened = E.get(store, m["name"])
    assert opened["kind"] == "message" and opened["text"] == "The garden room holds 40." and not opened.get("gone")
    assert E.get(store, m["name"], groups=["blatbot_im-ann"])["text"] == "The garden room holds 40."
    assert E.get(store, m["name"], groups=["blatbot_im-bob"]) is None
    # The row of that id now holds another chat's message: this one is no longer kept.
    with store._lock:
        store._db.execute("UPDATE messages SET chat_id='im-bob' WHERE id=?", (mid,))
        store._db.commit()
    gone = E.get(store, m["name"])
    assert gone["gone"] and gone["text"].startswith("This message is no longer kept.") and "Ann in a direct chat" in gone["text"]
    assert gone["learned"] == ["The garden room holds 40."] and "im-ann" not in json.dumps(E.public(gone))
    with store._lock:
        store._db.execute("DELETE FROM messages WHERE id=?", (mid,))
        store._db.commit()
    assert E.get(store, m["name"])["gone"] and E.get(store, E.msg_ref(mid)) is None


def test_a_meeting_note_or_kept_text_whose_row_is_gone_says_so(monkeypatch, tmp_path):
    store, _, _ = _people_store(tmp_path)
    m = pointers.wire({"group_id": "blatbot", "messages": [{"name": "text-41", "content": "Door code\n1234",
                                                              "timestamp": "2026-12-01T14:00:00Z"}]}, True,
                       pointers.ALL_KINDS)["messages"][0]
    row = {"id": UUID, "name": "text-41", "content": m["pointer"], "holder": m["holder"], "at": m["timestamp"]}
    monkeypatch.setenv("MEMORY_GRAPH_URL", "http://neo4j.invalid:7474")
    monkeypatch.setattr(memgraph, "episodes_by_names", lambda names: [row] if "text-41" in names else [])
    monkeypatch.setattr(memgraph, "episode_facts", lambda uuid, limit=40: [])
    ep = E.get(store, "t-41")
    assert ep["gone"] and ep["kind"] == "text" and ep["text"].startswith("This text is no longer kept.") and "1234" not in ep["text"]
    assert E.get(store, "t-41", groups=["blatbot_im-ann"]) is None      # the kept text's own rule still decides
    assert E.get(store, "t-42") is None and E.get(store, "n-note_unknown1") is None


# ---- a finished run's line ------------------------------------------------------------------------------------------------
def _run_world(tmp_path, result):
    store, _, _ = _people_store(tmp_path)
    with store._lock:
        store._db.execute(
            "INSERT INTO requests(id, chat_id, sender, mode, original_message, summary, scopes_json, prompt, prompt_sha256, "
            "state, created_at, updated_at, task_id, raw_output) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (77, "owner", "s", "telegram", "m", "find the venues", "[]", "p", "x", "done", DAY, DAY, 9, "raw " + result))
        store._db.execute("INSERT INTO task_events(task_id, kind, chat_id, text, created_at, request_id) VALUES(?,?,?,?,?,?)",
                          (9, "done", "owner", "find the venues -> " + result, DAY, 77))
        store._db.commit()
    return store


def test_a_finished_runs_line_points_to_the_run_and_opens_with_its_whole_result(graph, monkeypatch, tmp_path):
    result = "Three venues fit: " + "the hall, the garden room, the loft. " * 40
    store = _run_world(tmp_path, result)
    recorded = []
    monkeypatch.setattr(graphmem, "record", lambda *a, **k: recorded.append(a[2]) or True)
    note = f"Task #77 done: find the venues\nResult:\n{result}"
    pointers.on()                                   # the graph writer's thread has heard from the service
    mid = store.add_message("owner", "system", note)
    kept = E.message_row(store, mid)["text"]
    assert recorded == [note]                                   # the graph learns from the whole line once
    assert kept.startswith("Task #77 done: find the venues\nResult: kept with the run (#77, ")
    assert len(kept) < 450 and pointers.run_of(kept) == 77
    ep = E.get(store, E.msg_ref(mid))
    assert ep["text"].endswith(result.strip()) and "Result:" in ep["text"]
    out = hosttools.memory_episodes({"episode": E.msg_ref(mid), "around": 0}, None, store)
    assert result.strip()[-60:] in out
    # A short result is kept whole, and without its part the graph service gets everything as before.
    short = store.add_message("owner", "system", "Task #77 failed: find the venues\nResult:\ninterrupted by a restart")
    assert E.message_row(store, short)["text"].endswith("interrupted by a restart")
    graph.health = {"status": "healthy"}
    pointers._ready.update(at=-1e9, value=False)
    whole = store.add_message("owner", "system", note)
    assert E.message_row(store, whole)["text"] == note


# ---- the WhatsApp ledger keeps one copy -----------------------------------------------------------------------------------
class WaReader:
    def __init__(self, convs, msgs):
        self.convs, self.msgs = convs, msgs

    def conversations(self):
        return self.convs

    def messages(self, conversation_id, after):
        return [m for m in self.msgs.get(conversation_id, []) if m["at"] > after]


def _wa_row(i, at, text):
    return {"id": f"w{i}", "at": at, "said_at": at, "direction": "inbound", "sender": "+15550000001", "text": text,
            "media": [], "mentions": [], "status": "", "blocked": False}


def test_whatsapp_days_are_not_written_for_a_chat_stored_row_by_row(graph):
    import asyncio
    convs = [{"id": "aaaa1111bbbb2222cccc3333dddd4444", "is_group": True, "group_name": "Club", "latest_at": DAY + 10},
             {"id": "eeee5555ffff6666aaaa7777bbbb8888", "is_group": True, "group_name": "Book Club", "latest_at": DAY + 10}]
    reader = WaReader(convs, {"aaaa1111bbbb2222cccc3333dddd4444": [_wa_row(1, DAY, "hi all")], "eeee5555ffff6666aaaa7777bbbb8888": [_wa_row(2, DAY, "hello")]})
    state = whatsappledger.load_state()
    posted = []
    asyncio.run(whatsappledger.sweep(reader, state, chats={"aaaa1111bbbb2222cccc3333dddd4444": "wa:club"},
                                     post=lambda p: posted.append(p) or True))
    assert [p["messages"][0]["name"].split("-")[1] for p in posted] == [whatsappledger.conv_key("eeee5555ffff6666aaaa7777bbbb8888")]
    assert state["cursors"]["aaaa1111bbbb2222cccc3333dddd4444"]["at"] == DAY and state["last"]["skipped"] == 1
    # Without its part in the graph service, both are written as before.
    graph.health = {"status": "healthy"}
    pointers._ready.update(at=-1e9, value=False)
    state, posted = whatsappledger.load_state(), []
    asyncio.run(whatsappledger.sweep(reader, state, chats={"aaaa1111bbbb2222cccc3333dddd4444": "wa:club"},
                                     post=lambda p: posted.append(p) or True))
    assert len(posted) == 2


def test_a_whatsapp_pointer_opens_from_the_lines_history(tmp_path):
    whatsappledger.save_state({"cursors": {"eeee5555ffff6666aaaa7777bbbb8888": {"at": DAY}}, "access": {}})
    reader = WaReader([], {"eeee5555ffff6666aaaa7777bbbb8888": [_wa_row(1, DAY, "hello"), _wa_row(2, DAY + 9999, "later")]})
    pointers.set_reader("whatsapp", reader)
    payload = whatsappledger.episode({"id": "eeee5555ffff6666aaaa7777bbbb8888", "is_group": True}, "Book Club",
                                     whatsappledger.ledger_messages([_wa_row(1, DAY, "hello")], whatsappledger.Names()), "")
    ep = E.from_graph(_pointer_row(payload), opened=True)
    assert ep["kind"] == "whatsapp" and [m["text"] for m in ep["messages"]] == ["hello"]


# ---- the read-only preview --------------------------------------------------------------------------------------------------
def test_the_preview_counts_kinds_only(tmp_path):
    payload, _ = _tg_payload()
    tg = payload["messages"][0]
    rows = [
        {"name": tg["name"], "content": tg["content"], "descr": tg["source_description"], "at": tg["timestamp"]},
        {"name": tg["name"], "content": tg["content"], "descr": tg["source_description"], "at": tg["timestamp"]},
        {"name": "msg-12", "content": "Ann: The garden room holds 40.", "at": "2026-12-01T14:00:00Z",
         "descr": "Blatbot conversation, chat im-ann, over imessage; access chat:im-ann"},
        {"name": "msg-13", "content": "Ann: no label", "at": "2026-12-01T14:00:00Z", "descr": "Blatbot conversation"},
    ]
    asked = []
    counts = pointers.preview(None, read=lambda q, p: rows,
                              readable=lambda store, kind, name, holder, line: asked.append(kind) or kind == "telegram")
    assert counts["telegram"] == {"episodes": 2, "would_point": 2, "sampled": 2, "readable": 2,
                                  "chars_freed": 2 * (len(tg["content"]) - len(pointers.describe(tg)[2])),
                                  "repeated_names": 1}
    assert counts["message"]["episodes"] == 2 and counts["message"]["would_point"] == 1
    assert counts["message"]["sampled"] == 1 and counts["message"]["readable"] == 0
    printed = []
    import builtins
    real = builtins.print
    builtins.print = lambda *a, **k: printed.append(" ".join(str(x) for x in a))
    try:
        pointers._print_preview(counts)
    finally:
        builtins.print = real
    text = "\n".join(printed)
    assert "Example Team" not in text and "garden" not in text and "im-ann" not in text and "total" in text


def test_the_preview_never_writes(monkeypatch):
    with pytest.raises(ValueError):
        pointers._graph_read("MATCH (e) SET e.content = ''", {})
    with pytest.raises(ValueError):
        pointers._graph_read("CREATE (e:Episodic)", {})


# ---- one switch per kind -------------------------------------------------------------------------------------------------
def test_the_default_list_is_the_kinds_whose_words_stay_in_a_gateway_table(graph, monkeypatch):
    monkeypatch.delenv(pointers.KINDS_ENV)
    assert pointers.kinds() == ("message", "run", "text", "granola")
    tg, _ = _tg_payload()
    asked = []
    real = graph.post
    graph.post = lambda path, payload, timeout: asked.append(path) or real(path, payload, timeout)
    monkeypatch.setattr(graphmem, "_post", graph.post)
    assert graphmem.write_now(tg) is True
    assert asked == ["/messages"] and graph.posted == [tg]          # telegram not listed: exactly as today
    text = {"group_id": "blatbot", "messages": [{"name": "text-6", "content": "Door code\n1234",
                                                  "timestamp": "2026-12-01T14:00:00Z"}]}
    assert graphmem.write_now(text) is True
    assert "pointer" in graph.posted[-1]["messages"][0] and "/episodes/status" in asked


def test_a_kind_not_listed_behaves_exactly_as_today(graph, monkeypatch, tmp_path):
    monkeypatch.setenv(pointers.KINDS_ENV, "mail, telegram")
    monkeypatch.setattr(graphmem, "_ensure_worker", lambda: None)
    while not graphmem._queue.empty():
        graphmem._queue.get_nowait()
    graphmem.record("tg:-77", "inbound", "I vote for the hall.", "telegram", created_at=DAY, message_id=12)
    item = graphmem._queue.get_nowait()
    graphmem._send(item, pointers.on() and any(pointers.listed(m) for m in item["messages"]))
    assert graph.posted == [item] and graph.posted[0]["messages"][0]["name"] == "msg-12"
    # A finished run's line is kept whole unless "run" is listed.
    store = _run_world(tmp_path, "Three venues fit: " + "the hall. " * 80)
    note = "Task #77 done: find the venues\nResult:\n" + "Three venues fit: " + "the hall. " * 80
    monkeypatch.setattr(graphmem, "record", lambda *a, **k: True)
    assert E.message_row(store, store.add_message("owner", "system", note))["text"] == note
    monkeypatch.setenv(pointers.KINDS_ENV, "run")
    assert pointers.run_of(E.message_row(store, store.add_message("owner", "system", note))["text"]) == 77
    assert pointers.kinds() == ("run",) and pointers.kind_of("gmail-x-1") == "mail" and pointers.kind_of("x") == ""


def test_whatsapp_days_are_written_as_today_unless_whatsapp_is_listed(graph, monkeypatch):
    import asyncio
    monkeypatch.delenv(pointers.KINDS_ENV)
    convs = [{"id": "aaaa1111bbbb2222cccc3333dddd4444", "is_group": True, "group_name": "Club", "latest_at": DAY + 10}]
    reader = WaReader(convs, {"aaaa1111bbbb2222cccc3333dddd4444": [_wa_row(1, DAY, "hi all")]})
    posted = []
    asyncio.run(whatsappledger.sweep(reader, whatsappledger.load_state(), chats={convs[0]["id"]: "wa:club"},
                                     post=lambda p: posted.append(p) or True))
    assert len(posted) == 1


# ---- nothing on the path that answers a chat message waits ---------------------------------------------------------------
def test_keeping_a_text_inside_a_turn_never_waits_for_the_graph(graph, monkeypatch, tmp_path):
    import time
    monkeypatch.setenv(pointers.CONFIRM_ENV, "30")
    assert pointers.on()                               # the last answer is known (the writer's thread keeps it fresh)
    graph.on_post = "queued"                           # the episode never shows up while the turn runs
    store, _, _ = _people_store(tmp_path)
    marked = []
    monkeypatch.setattr(store, "save_text", lambda title, text: {"id": 9, "title": title, "text": text, "created_at": DAY})
    monkeypatch.setattr(store, "mark_text_in_graph", lambda tid: marked.append(tid), raising=False)
    t0 = time.monotonic()
    row = savedtexts.save(store, "Door code", "1234")
    assert time.monotonic() - t0 < 2.0 and row["graph"] is None and marked == []
    graph.queued.clear()
    graph.present.add("text-9")
    deadline = time.monotonic() + 10
    while not marked and time.monotonic() < deadline:
        time.sleep(0.1)
    assert marked == [9]                               # marked once its episode exists, off the turn's path


def test_a_run_line_never_asks_the_graph_service_on_the_answer_path(graph, monkeypatch, tmp_path):
    calls = []
    real = graph.get
    monkeypatch.setattr(graphmem, "_get", lambda path, timeout: calls.append(path) or real(path, timeout))
    store = _run_world(tmp_path, "x" * 900)
    monkeypatch.setattr(graphmem, "record", lambda *a, **k: True)
    note = "Task #77 done: find the venues\nResult:\n" + "x" * 900
    assert E.message_row(store, store.add_message("owner", "system", note))["text"] == note   # unknown yet: as today
    assert calls == []
    pointers.on()                                      # the writer's thread asks; from then on the answer is known
    assert pointers.run_of(E.message_row(store, store.add_message("owner", "system", note))["text"]) == 77
    assert calls == ["/healthcheck"]


# ---- finding by words asks the sources, for a search only -----------------------------------------------------------------
def test_a_word_search_asks_mail_and_telegram_and_a_list_never_does(graph, monkeypatch, tmp_path):
    (tmp_path / "account-ledger.json").write_text(json.dumps({"chats": {"-900": {"title": "Example Team"}},
                                                             "access": {"-900": {"team": "cobalt", "members": [501]}}}))
    brainaccess.clear_cache()
    monkeypatch.setattr(brainaccess, "TEAMS", ("cobalt",))
    monkeypatch.setenv("MAIL_LEDGER_ACCOUNTS", "mailbox_one=sam@example.org")
    store, _, _ = _people_store(tmp_path)
    payload, run = _tg_payload()
    tg_row = _pointer_row(payload)
    mail_payload = mailledger.episode("mailbox_one", "sam@example.org", {
        "id": "m1", "date": "Mon, 1 Dec 2026 09:00:00 -0500", "from": "Dana Example <dana@example.org>",
        "to": "Sam Owner <sam@example.org>", "cc": "", "subject": "Venue", "body": "The hall is ours.", "attachments": []})
    mail_row = _pointer_row(mail_payload, uuid="1b6c5f0e-1111-4222-8333-944455556666")
    rows = {r["name"]: r for r in (tg_row, mail_row)}
    monkeypatch.setenv("MEMORY_GRAPH_URL", "http://neo4j.invalid:7474")
    monkeypatch.setattr(memgraph, "ledger_episodes", lambda **kw: [])
    monkeypatch.setattr(memgraph, "episodes_by_names", lambda names: [rows[n] for n in names if n in rows])
    monkeypatch.setattr(memgraph, "episode_names", lambda prefix: [n for n in rows if n.startswith(prefix)])
    asked = []

    class Tg(TelegramReader):
        async def search(self, chats, query, limit):
            asked.append(("telegram", chats, query))
            return {"-900": [7]}

    async def mail_search(tool, args):
        asked.append(("mail", tool, args["query"]))
        return "Found 1 messages:\n1. Message ID: m1\n"

    pointers.set_reader("telegram", Tg(run))
    pointers.set_reader("mail_search", mail_search)
    found = {e["id"] for e in E.find(store, q="booked hall")["episodes"]}
    assert {f"g-{UUID}", "g-1b6c5f0e-1111-4222-8333-944455556666"} <= found
    assert [a[0] for a in asked] == ["mail", "telegram"] and asked[0][2] == "booked hall"
    asked.clear()
    E.find(store)                                       # a list without words never asks a source
    assert asked == []
    # The same rule decides: a team member reads the team chat's episode, never the owner's mail.
    member = ["blatbot_tg_501", "team:cobalt", "tgmember:501"]
    assert {e["id"] for e in E.find(store, q="booked hall", groups=member)["episodes"]} == {f"g-{UUID}"}
    # Only a kind kept as pointers is asked; WhatsApp is never asked (its history has no word search).
    asked.clear()
    monkeypatch.setenv(pointers.KINDS_ENV, "message,whatsapp")
    E.find(store, q="booked hall")
    assert asked == []
    assert "whatsapp" not in pointers.SEARCHABLE and "whatsapp" not in pointers.DEFAULT_KINDS
