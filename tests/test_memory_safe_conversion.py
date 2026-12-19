"""The conversion of existing memory items only ever points an item at an original whose words match it, a pointer
checks it still reaches the same original, and memory stops keeping second copies (a finished task's result, a day
transcript of messages already stored one by one, an item the service accepted but never learned). Every person,
chat, message and number here is invented; nothing reaches a live service."""

from __future__ import annotations

import io
import json
import os
import time
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude import whatsappledger as wl
from inkbox_claude.gate import (brainaccess, episodes, graphmem, manager, memconvert, mempointer, savedtexts,
                                taskresult)
from tests.test_graphmem import _people_store
from tests.test_memory_pointers import FakeGraph

T0 = 1_765_000_000.0
OLD = T0 - 90 * 86400            # a message from before the store moved to its new database
MORE = " The rest of the plan follows: who brings what, where we meet, and when the doors open." * 4


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _date(store, mid, ts):
    with store._lock:
        store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (ts, mid))
        store._db.commit()


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setenv("OWNER_NAME", "Sam Owner")
    monkeypatch.setenv("ASSISTANT_NAME", "Helper")
    brainaccess.clear_cache()
    yield
    graphmem.set_learned_lookup(None)
    for system in list(mempointer.READERS):
        mempointer.set_reader(system, None)


@pytest.fixture
def queued(monkeypatch):
    """The memory service: on, its queue captured."""
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    got = []
    monkeypatch.setattr(graphmem._queue, "put_nowait", lambda item: got.append(item))
    monkeypatch.setattr(graphmem, "_ensure_worker", lambda: None)
    return got


# ---- A: an old item is pointed only at an original whose words and time match ------------------------------------------
def test_a_reused_row_number_never_points_an_old_item_at_another_message(tmp_path):
    store, _ann, _bob = _people_store(tmp_path)
    today = "Today's message: the van is parked on the north side of the depot." + MORE
    mid = store.add_message("im-ann", "inbound", today, "imessage")
    now = store.message_row(mid)["created_at"]
    # The old message was carried into the new database under another number; it keeps its own time.
    old = "An old message: the boat leaves from the east pier at seven." + MORE
    moved = store.add_message("im-bob", "inbound", old, "imessage")
    _date(store, moved, OLD)
    rows = [
        {"id": "a1", "name": f"msg-{mid}", "content": "Bob: " + old, "at": _iso(OLD)},
        {"id": "a2", "name": f"msg-{mid}", "content": "Bob: a message nobody kept." + MORE, "at": _iso(OLD + 7200)},
        {"id": "a3", "name": f"msg-{mid}", "content": "Ann: " + today, "at": _iso(now)},
        {"id": "a4", "name": f"msg-{mid}", "content": "Ann: " + today, "at": _iso(OLD + 86400)},
    ]
    fake = FakeGraph(rows)
    rec = memconvert.Recorded(store)
    by_id = {r["id"]: memconvert.pointer_for(r, rec) for r in rows}
    assert by_id["a1"][0].ids["message"] == str(moved)            # the old item's own message, found by words and time
    assert by_id["a3"][0].ids["message"] == str(mid)              # today's item: today's row
    U = memconvert.UNCONFIRMED
    assert by_id["a2"] == (None, f"{U}: its words differ")       # the number holds another message
    assert by_id["a4"] == (None, f"{U}: its time differs")       # the same words, months away from that row
    report, changes = memconvert.tally(memconvert.all_rows(fake, page=2), rec)
    assert report["msg"]["items"] == 4 and report["msg"]["confirmed"] == 2       # a page boundary inside one name
    assert report["msg"]["not_confirmed"] == {f"{U}: its words differ": 1, f"{U}: its time differs": 1}
    assert sorted(c["id"] for c in changes) == ["a1", "a3"]
    assert fake.sets == []


def test_an_item_two_stored_messages_could_be_stays_whole(tmp_path):
    store, _ann, _bob = _people_store(tmp_path)
    words = "The same notice went to two chats at once." + MORE
    first = store.add_message("im-ann", "outbound", words, "imessage")
    second = store.add_message("im-bob", "outbound", words, "imessage")
    at = store.message_row(first)["created_at"]
    _date(store, second, at)
    p, why = memconvert.pointer_for({"id": "b1", "name": "msg-99999", "content": "Helper: " + words, "at": _iso(at)},
                                    memconvert.Recorded(store))
    assert p is None and why == f"{memconvert.UNCONFIRMED}: more than one stored message matches"


def test_words_added_to_a_row_later_confirm_against_that_row(tmp_path):
    store, _ann, _bob = _people_store(tmp_path)
    mid = store.add_message("im-ann", "inbound", "First part of what Ann said." + MORE, "imessage")
    store.append_inbound_text(mid, "And the second part she added a moment later." + MORE)
    at = store.message_row(mid)["created_at"] + 40
    p, why = memconvert.pointer_for({"id": "c1", "name": f"msg-{mid}", "content": "Ann: And the second part she added "
                                     "a moment later." + MORE, "at": _iso(at)}, memconvert.Recorded(store))
    assert why == "" and p.ids["message"] == str(mid)


# ---- A: opening a pointer checks it reached the same message ---------------------------------------------------------------
def test_a_pointer_whose_row_number_now_holds_another_message_is_never_shown(tmp_path):
    store, _ann, _bob = _people_store(tmp_path)
    words = "The garden gate code changed to 2468 this morning." + MORE
    mid = store.add_message("im-ann", "inbound", words, "imessage")
    row = store.message_row(mid)
    p = graphmem.message_pointer(mid, created_at=row["created_at"], who="Ann", chat_id="im-ann", row_text=words)
    assert mempointer.open_original(p, store) == (words, "")
    # The store's rows are numbered again: that number now holds another chat's message.
    other = "Bob's unrelated note about the football schedule."
    with store._lock:
        store._db.execute("UPDATE messages SET chat_id='im-bob', text=? WHERE id=?", (other, mid))
        store._db.commit()
    text, why = mempointer.open_original(p, store)
    assert text is None and why.startswith("the original is no longer there") and "football" not in why
    # A pointer written before it carried chat and words is checked by its time.
    early = mempointer.build("messages", ids={"message": str(mid)}, at=row["created_at"] - 30 * 86400)
    assert mempointer.open_original(early, store)[1].startswith("the original is no longer there")


# ---- A: an item no longer than its pointer stays whole -------------------------------------------------------------------
def test_an_item_no_longer_than_its_pointer_stays_whole_old_and_new(tmp_path, queued, monkeypatch):
    store, _ann, _bob = _people_store(tmp_path)
    mid = store.add_message("im-ann", "inbound", "ok, see you then", "imessage")
    at = store.message_row(mid)["created_at"]
    fake = FakeGraph([{"id": "d1", "name": f"msg-{mid}", "content": "Ann: ok, see you then", "at": _iso(at)}])
    report, changes = memconvert.tally(memconvert.all_rows(fake), memconvert.Recorded(store))
    assert report["msg"]["confirmed"] == 1 and report["msg"]["shorter"] == 1 and changes == []
    assert report["msg"]["chars_now"] == report["msg"]["chars_after"]
    assert f"stays whole: {memconvert.SHORTER} (1)" in memconvert.text_report(report)
    # New items: the gateway sends no pointer for a short one, so the service keeps it whole.
    queued.clear()
    assert graphmem.record("im-ann", "inbound", "ok, see you then", "imessage", message_id=mid, created_at=at)
    short = queued[0]["messages"][0]
    assert "pointer" not in short and short[mempointer.WHOLE_MARK] == mempointer.SHORTER
    assert mempointer.check(queued[0]) == (True, "")
    assert mempointer.WHOLE_MARK not in mempointer.wire(queued[0])["messages"][0]
    long_words = "A long message about the move: the boxes, the van, the keys and the new address." + MORE
    assert graphmem.record("im-ann", "inbound", long_words, "imessage", message_id=mid + 1, created_at=at)
    assert mempointer.parse(queued[1]["messages"][0]["pointer"]) is not None
    # What leaves the gateway never carries its own notes.
    sent = []

    class Resp:
        def __init__(self, body):
            sent.append(json.loads(body))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b""
    monkeypatch.setattr(graphmem, "_under_tests", lambda: False)
    monkeypatch.setattr(graphmem.urllib.request, "urlopen", lambda req, timeout=0: Resp(req.data))
    graphmem._post("/messages", queued[0], 1.0)
    assert mempointer.WHOLE_MARK not in sent[0]["messages"][0] and sent[0]["messages"][0]["kind"] == "msg"


# ---- B: a finished task writes one line and points at the request -----------------------------------------------------------
def _finished_request(store, result):
    tid = store.create_task("Find a venue for the team dinner", [])["id"]
    req = store.create_request(chat_id="im-ann", sender="imessage:+12015550111", sender_name="Ann", mode="imessage",
                               subject="", original_message="find a venue", summary="Find a venue for the team dinner",
                               scopes=[], prompt="p", state="running", task_id=tid)
    store.set_state(req.id, "done", status={"ok": True, "summary": result}, raw_output=result)
    return store.get_request(req.id)


def test_a_finished_task_keeps_one_line_and_its_result_is_still_read_where_it_was(tmp_path, queued):
    store, _ann, _bob = _people_store(tmp_path)
    result = "The garden room at the Elm Street hall is free on Friday.\nIt holds forty people.\n" + MORE
    req = _finished_request(store, result)
    note = f"Task #{req.id} done: {req.summary}\nResult:\n{taskresult.clean_result(result)}"
    queued.clear()
    mid = manager._store_result_note(store, "im-ann", note)
    row = episodes.message_row(store, mid)
    assert row["text"] == (f"Task #{req.id} done: Find a venue for the team dinner -> "
                           "The garden room at the Elm Street hall is free on Friday.")
    assert "\n" not in row["text"]
    # Every reader of the chat's messages still gets the whole note, from the request's record.
    assert store.history("im-ann")[-1]["text"] == note
    assert store.history_rows("im-ann")[-1]["text"] == note and store.history_rows("im-ann")[-1]["id"] == mid
    shown = episodes.get(store, f"m-{mid}")
    assert "It holds forty people." in shown["text"]
    # The memory item: named after the row (that chat's readers read it), learned from the whole note, a pointer
    # to the request.
    m = queued[-1]["messages"][0]
    assert m["name"] == f"msg-{mid}" and m["kind"] == "task" and m["content"] == note
    p = mempointer.parse(m["pointer"])
    assert p.system == "requests" and p.ids == {"request": str(req.id), "created": str(int(req.created_at))}
    assert mempointer.check(queued[-1]) == (True, "")
    assert mempointer.open_original(p, store) == (note, "")
    # Its number given to another request later: the pointer says so, and the chat keeps its line.
    with store._lock:
        store._db.execute("UPDATE requests SET created_at=? WHERE id=?", (req.created_at + 86400, req.id))
        store._db.commit()
    assert mempointer.open_original(p, store)[1].startswith("the original is no longer there")
    assert store.history("im-ann")[-1]["text"] == row["text"]


def test_a_note_that_is_not_a_task_result_is_stored_as_it_was(tmp_path):
    store, _ann, _bob = _people_store(tmp_path)
    mid = store.add_result_note("im-ann", "Sam Owner declined the task: lunch. Nothing was done.")
    assert episodes.message_row(store, mid)["text"] == "Sam Owner declined the task: lunch. Nothing was done."
    calls = []
    plain = SimpleNamespace(add_message=lambda *a, **k: calls.append(a) or 7)
    assert manager._store_result_note(plain, "c", "Task #1 done: x\nResult:\ny") == 7
    assert calls == [("c", "system", "Task #1 done: x\nResult:\ny")]


def test_existing_task_result_items_are_their_own_kind_and_confirm_against_the_request(tmp_path):
    store, _ann, _bob = _people_store(tmp_path)
    result = "Booked the garden room for Friday at seven." + MORE
    req = _finished_request(store, result)
    note = f"Task #{req.id} done: {req.summary}\nResult:\n{result.strip()}"
    later = f"Task #{req.id} done: Something else entirely\nResult:\nAnother result." + MORE
    fake = FakeGraph([
        {"id": "t1", "name": "msg-501", "content": "system record: " + note, "at": _iso(req.created_at + 60)},
        {"id": "t2", "name": "msg-502", "content": "system record: " + later, "at": _iso(req.created_at + 90)},
        {"id": "t3", "name": "msg-503", "content": "system record: " + note, "at": _iso(req.created_at - 86400)},
    ])
    report, changes = memconvert.tally(memconvert.all_rows(fake), memconvert.Recorded(store))
    U = memconvert.UNCONFIRMED
    assert report["task"]["items"] == 3 and report["task"]["confirmed"] == 1 and "msg" not in report
    assert report["task"]["not_confirmed"] == {f"{U}: its words differ": 1, f"{U}: its time differs": 1}
    assert [c["id"] for c in changes] == ["t1"] and mempointer.parse(changes[0]["new"]).system == "requests"


# ---- C: the chat service writes one item per message -------------------------------------------------------------------------
class Reader(wl.Reader):
    def __init__(self, convs, msgs):
        self.convs, self.msgs = convs, msgs

    def conversations(self):
        return [dict(c) for c in self.convs]

    def messages(self, conversation_id, after):
        return [dict(m) for m in self.msgs.get(conversation_id, []) if m["at"] > after]


def _wa(mid_, at, text, sender="+12015550111"):
    return {"id": mid_, "at": at, "said_at": at, "direction": "inbound", "sender": sender, "text": text, "media": [],
            "mentions": [], "status": "", "blocked": False}


def test_a_day_whose_messages_are_stored_rows_is_not_written_again(tmp_path):
    store, _ann, _bob = _people_store(tmp_path)
    graphmem_backend = graphmem.backend
    stored = store.add_message("whatsapp:group-1", "inbound",
                               "[whatsapp group: Book Club | from: +12015550111]\nBring the books on Friday.", "whatsapp")
    _date(store, stored, T0 + 5)
    convs = [{"id": "conv-stored-0001", "is_group": True, "group_name": "Book Club", "remote_number": "",
              "latest_at": T0 + 100},
             {"id": "conv-missing-0002", "is_group": True, "group_name": "Book Club", "remote_number": "",
              "latest_at": T0 + 100},
             {"id": "conv-nochat-0003", "is_group": True, "group_name": "Chess", "remote_number": "",
              "latest_at": T0 + 100}]
    msgs = {"conv-stored-0001": [_wa("w1", T0, "Bring the books on Friday.")],
            "conv-missing-0002": [_wa("w2", T0, "Bring the books on Friday."),
                                  _wa("w3", T0 + 50, "A message the gateway never stored.")],
            "conv-nochat-0003": [_wa("w4", T0, "Knight to f3.")]}
    posted = []
    state = {"cursors": {}, "access": {}}
    import asyncio
    asyncio.run(wl.sweep(Reader(convs, msgs), state, store=store,
                         chats={"conv-stored-0001": "whatsapp:group-1", "conv-missing-0002": "whatsapp:group-1"},
                         post=lambda p: posted.append(p) or True))
    names = [p["messages"][0]["name"] for p in posted]
    assert not any(n.startswith("wa-" + wl.conv_key("conv-stored-0001")) for n in names)   # one item per message
    assert any(n.startswith("wa-" + wl.conv_key("conv-missing-0002")) for n in names)      # a message not stored
    assert any(n.startswith("wa-" + wl.conv_key("conv-nochat-0003")) for n in names)       # no gateway chat
    assert state["last"]["stored"] == 1 and state["cursors"]["conv-stored-0001"]["at"] == T0
    assert graphmem.backend is graphmem_backend


# ---- D: "written" means learned --------------------------------------------------------------------------------------------
def test_an_accepted_item_the_service_never_learned_is_retried_and_not_marked_written(tmp_path, monkeypatch):
    store, _ann, _bob = _people_store(tmp_path)
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setattr(graphmem, "backend", lambda: "graphiti")
    monkeypatch.setattr(graphmem, "enabled", lambda: True)
    posts, in_graph = [], []
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: posts.append(payload))
    graphmem.set_learned_lookup(lambda names: [r for r in in_graph if r["name"] in names])
    depth = {"n": 3}
    monkeypatch.setattr(graphmem, "queued", lambda: depth["n"])
    row = savedtexts.save(store, "Gate code", "The side gate code is 4321.")
    name = f"text-{row['id']}"
    assert row["graph"] is True and len(posts) == 1                 # accepted by the service ...
    assert store.get_text(row["id"])["graph_at"] is None              # ... but not marked written
    assert graphmem.is_pending(name)
    assert savedtexts.graph_sync(store)["written"] == 0 and len(posts) == 1      # waiting: not written again
    later = time.time() + graphmem.CONFIRM_AFTER_S + 1
    assert graphmem.confirm_pending(now=later)["waiting"] == 1 and len(posts) == 1   # still queued there
    depth["n"] = 0                                                     # the queue is empty and it is not in the graph
    out = graphmem.confirm_pending(now=later)
    assert out["retried"] == 1 and len(posts) == 2 and posts[1]["messages"][0]["name"] == name
    assert store.get_text(row["id"])["graph_at"] is None
    in_graph.append({"name": name, "at": posts[1]["messages"][0]["timestamp"]})
    assert graphmem.confirm_pending(now=later + 1)["learned"] == 1
    assert store.get_text(row["id"])["graph_at"] is not None and not graphmem.is_pending(name)


def test_an_episode_with_the_same_name_from_another_time_is_not_taken_as_learned(monkeypatch):
    graphmem.set_learned_lookup(lambda names: [{"name": "msg-7", "at": _iso(OLD)}])
    assert graphmem.learned("msg-7", _iso(T0)) is False
    assert graphmem.learned("msg-7", _iso(OLD)) is True
    graphmem.set_learned_lookup(lambda names: (_ for _ in ()).throw(RuntimeError("graph down")))
    assert graphmem.learned("msg-7", _iso(T0)) is None


def test_given_up_after_the_last_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr(graphmem, "queued", lambda: 0)
    graphmem.set_learned_lookup(lambda names: [])
    payload = {"group_id": graphmem.SHARED_GROUP, "messages": [{"name": "text-9", "content": "x", "timestamp": _iso(T0)}]}
    graphmem.accepted(payload, now=T0)
    reposts = []
    for i in range(graphmem.MAX_ATTEMPTS + 1):
        graphmem.confirm_pending(now=T0 + (i + 1) * (graphmem.CONFIRM_AFTER_S + 1), post=reposts.append)
    assert len(reposts) == graphmem.MAX_ATTEMPTS - 1 and not graphmem.is_pending("text-9")


# ---- E and the report: the dry run's columns, and nothing changes without --apply ----------------------------------------------
def test_the_dry_run_command_changes_nothing_and_shows_the_new_columns(tmp_path, monkeypatch):
    store, _ann, _bob = _people_store(tmp_path)
    words = "A message long enough to be worth a pointer, about the spring fair and its stalls." + MORE
    mid = store.add_message("im-ann", "inbound", words, "imessage")
    rows = [{"id": "e1", "name": f"msg-{mid}", "content": "Ann: " + words, "at": _iso(store.message_row(mid)["created_at"])},
            {"id": "e2", "name": "msg-77777", "content": "Ann: nothing stored has these words" + MORE},
            {"id": "e3", "name": "text-1", "content": "Sam Owner: kept whole"}]
    fake = FakeGraph(rows)
    before = json.dumps(fake.rows, sort_keys=True)
    monkeypatch.setattr(memconvert, "Graph", lambda: fake)
    monkeypatch.setattr("inkbox_claude.gate.store.Store", lambda db: store)
    out = io.StringIO()
    with redirect_stdout(out):
        assert memconvert.cli(SimpleNamespace(db="x", undo="", apply=False, json=False, open_outside=False)) == 0
    text = out.getvalue()
    assert json.dumps(fake.rows, sort_keys=True) == before and fake.sets == []
    head = text.splitlines()[0]
    for col in ("items", "confirmed", "not conf.", "shorter", "chars now", "after"):
        assert col in head
    assert f"stays whole: {memconvert.UNCONFIRMED}: no stored message has its words (1)" in text
    assert "dry run: nothing was changed" in text
    with redirect_stdout(io.StringIO()) as js:
        memconvert.cli(SimpleNamespace(db="x", undo="", apply=False, json=True, open_outside=False))
    report = json.loads(js.getvalue().rsplit("\ndry run", 1)[0])
    assert report["msg"]["confirmed"] == 1 and report["msg"]["items"] == 2 and fake.sets == []
    assert not list(Path(os.environ["INKBOX_CLAUDE_HOME"]).glob("memory-pointers*"))
