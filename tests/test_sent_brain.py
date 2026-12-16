"""Everything the assistant sends is kept in the brain, with its files, from the Outbox (gate/sentbrain.py).

Throwaway databases and folders; every name, chat, file and word here is invented. The memory graph is a queue read in memory
and nothing reaches a live service. The reader is called directly (the Outbox hook only queues a row id for its thread).
"""

from __future__ import annotations

import base64
import json
import queue
import time
from types import SimpleNamespace

import pytest

from inkbox_claude import filestore, instance
from inkbox_claude.gate import brainaccess, episodes as E, graphmem, sentbrain, workstreams
from tests.test_graphmem import _people_store

T0 = 1_765_000_000.0
GROUP = "tg:-77"


@pytest.fixture(autouse=True)
def names(monkeypatch):
    monkeypatch.setattr("inkbox_claude.instance.OWNER_NAME", "Sam Owner")
    monkeypatch.setenv("OWNER_NAME", "Sam Owner")
    monkeypatch.setenv("ASSISTANT_NAME", "Blatbot")
    monkeypatch.delenv("OWNER_FIRST_NAME", raising=False)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setenv("FILE_STORE_DIR", str(tmp_path / "files"))
    monkeypatch.delenv("MEMORY_GRAPH_URL", raising=False)
    monkeypatch.delenv("MEMORY_GRAPH_CONTAINER", raising=False)
    # The graph: what would be written is read off graphmem's queue; no thread posts it.
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setattr(graphmem, "_ensure_worker", lambda: None)
    monkeypatch.setattr(graphmem, "_isolated", lambda: True)
    # A fresh queue: a writer thread an earlier test started would otherwise take what is queued here.
    monkeypatch.setattr(graphmem, "_queue", queue.Queue())
    folder = tmp_path / "instance"
    (folder / "private").mkdir(parents=True)
    (folder / "private" / "todos.yaml").write_text("workstreams:\n  - name: Shop\n  - name: Hidden Garden\n    stealth: true\n")
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(folder))
    instance.reset_private()
    store, ann, bob = _people_store(tmp_path)
    graphmem.set_chat_lookup(store.message_chats)
    brainaccess.clear_cache()
    pics = tmp_path / "gen"
    pics.mkdir()
    shot = pics / ("a" * 32 + ".png")
    shot.write_bytes(b"\x89PNG invented screenshot")
    clip = pics / ("b" * 32 + ".mp4")
    clip.write_bytes(b"invented clip bytes")
    yield SimpleNamespace(store=store, ann=ann, bob=bob, shot=str(shot), clip=str(clip), tmp=tmp_path)
    graphmem.set_chat_lookup(None)
    instance.reset_private()


def graph_items():
    out = []
    while not graphmem._queue.empty():
        out.append(graphmem._queue.get_nowait()["messages"][0])
    return out


def send(w, chat, text, *, mode="telegram", kind="reply", meta=None, target=None, provider="tg:1:900", at=T0):
    """One delivered Outbox row, as the dispatcher leaves it."""
    s = w.store
    rid = s.add_outbox(chat, target or chat, mode, text, meta or {}, kind)
    s.set_outbox_state(rid, "sent", provider_message_id=provider)
    with s._lock:
        s._db.execute("UPDATE outbox SET created_at=?, sent_at=? WHERE id=?", (at, at, rid))
        s._db.commit()
    return rid


def make_request(store, task_id=0, state="pending"):
    task_id = task_id or int(store.create_task("A job", [])["id"])
    return store.create_request(chat_id="owner", sender="owner", sender_name="Sam", mode="telegram", subject="Send the deck",
                                original_message="send the deck", summary="send the deck", scopes=[], prompt="p",
                                state=state, task_id=task_id)


def episode_of(w, rid, part=""):
    got = w.store.sent_get(rid, part)
    assert got is not None
    return E.get(w.store, E.msg_ref(got["message_id"]))


# ---- the Outbox only queues; its thread does the work ---------------------------------------------------------------------
def test_the_outbox_hook_only_queues_the_row_and_does_nothing_in_the_send(world, monkeypatch):
    seen = []
    world.store.sent_hook = lambda store, rid, what: seen.append((rid, what))
    rid = world.store.add_outbox("owner", "owner", "telegram", "hello", {}, "reply")
    world.store.set_outbox_state(rid, "sent")
    assert seen == [(rid, "sent")]
    assert world.store.sent_get(rid) is None      # nothing was kept inside the send


def test_a_failing_hook_never_fails_the_send(world):
    def boom(*a):
        raise RuntimeError("brain down")
    world.store.sent_hook = boom
    rid = world.store.add_outbox("owner", "owner", "telegram", "hello", {}, "reply")
    world.store.set_outbox_state(rid, "sent")
    assert world.store.get_outbox(rid)["status"] == "sent"


def test_the_reader_is_off_in_the_suite_unless_a_test_turns_it_on(world, monkeypatch):
    assert sentbrain.enabled() is False
    world.store.sent_hook = None
    sentbrain.install(world.store)
    assert world.store.sent_hook is None


def test_notify_queues_without_reading(world, monkeypatch):
    monkeypatch.setenv("SENT_BRAIN_TESTS", "1")
    monkeypatch.setenv("SENT_BRAIN_DELAY_S", "3600")
    monkeypatch.setattr(sentbrain, "_ensure_thread", lambda: None)
    sentbrain._pending.clear()
    rid = send(world, "owner", "hello")
    sentbrain.notify(world.store, rid, "sent")
    assert (id(world.store), rid) in sentbrain._pending
    assert world.store.sent_get(rid) is None
    sentbrain._pending.clear()


# ---- a text reply to him ----------------------------------------------------------------------------------------------------
def test_a_reply_with_no_line_of_its_own_becomes_one_episode_exactly_as_sent(world):
    rid = send(world, "owner", "The venue is the garden room.\n\nIt holds 40.")
    assert sentbrain.process(world.store, rid) is True
    ep = episode_of(world, rid)
    assert ep["text"] == "The venue is the garden room.\n\nIt holds 40."
    assert ep["who"]["role"] == "bot" and ep["where"]["channel"] == "telegram"
    assert ep["sent"]["kind"] == "reply" and ep["sent"]["to"] == "Robin"
    items = graph_items()
    assert len(items) == 1 and items[0]["content"] == "The venue is the garden room.\n\nIt holds 40."
    assert "chat:owner" in items[0]["source_description"]


def test_a_reply_its_sender_already_wrote_is_not_written_twice(world):
    s = world.store
    mid = s.add_message("owner", "outbound", "Done: the page is live.", "telegram", role="answer")
    graph_items()
    rid = send(world, "owner", "Done: the page is live.")
    assert sentbrain.process(s, rid) is True
    assert s.sent_get(rid)["message_id"] == mid
    n = s._db.execute("SELECT COUNT(*) AS n FROM messages WHERE kind='outbound'").fetchone()["n"]
    assert n == 1
    assert graph_items() == []                  # its sender's own write already put it in the graph


def test_keeping_a_row_twice_changes_nothing(world):
    rid = send(world, "owner", "Hello there.")
    assert sentbrain.process(world.store, rid) is True
    assert sentbrain.process(world.store, rid) is False
    n = world.store._db.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"]
    assert n == 1 and len(graph_items()) == 1


def test_a_suppressed_duplicate_and_an_edit_are_not_sends(world):
    rid = send(world, "owner", "Hello again.")
    world.store.set_outbox_state(rid, "sent", error="duplicate suppressed")
    assert sentbrain.process(world.store, rid) is False
    rid2 = send(world, "owner", "Edited card", meta={"proof_card_edit": {"message_id": "9"}})
    assert sentbrain.process(world.store, rid2) is False


# ---- a card and its outcome --------------------------------------------------------------------------------------------------
CARD = "email to dana@example.org\nSubject: Thursday deck\n\nHi Dana, here it is.\n\n#912 yes / no"


def test_a_card_is_an_episode_even_though_its_words_read_as_chatter(world):
    assert graphmem.is_chatter(CARD)
    rid = send(world, "owner", CARD, kind="approval", meta={"ask_request_id": 912})
    assert sentbrain.process(world.store, rid) is True
    ep = episode_of(world, rid)
    assert ep["text"] == CARD and ep["sent"]["kind"] == "card"
    listed = [e["id"] for e in E.find(world.store, limit=20)["episodes"]]
    assert ep["id"] in listed                  # chatter is never listed; a card sent to him is
    items = graph_items()
    assert items and "waiting on his answer" in items[0]["source_description"]
    assert "states no fact" in items[0]["source_description"]


def test_a_card_its_sender_wrote_as_chatter_is_put_in_the_graph_and_listed(world):
    s = world.store
    mid = s.add_message("owner", "outbound", CARD, "telegram", role="notice")
    assert graph_items() == []                  # kept out as chatter, as before this change
    rid = send(world, "owner", CARD, kind="approval", meta={"ask_request_id": 912})
    assert sentbrain.process(s, rid) is True
    assert s.sent_get(rid)["message_id"] == mid
    assert len(graph_items()) == 1
    assert E.msg_ref(mid) in [e["id"] for e in E.find(s, limit=20)["episodes"]]


def test_a_cards_outcome_is_kept_as_a_step_once_it_is_decided(world):
    s = world.store
    req = make_request(s)
    rid = send(world, "owner", CARD, kind="approval", meta={"ask_request_id": req.id})
    sentbrain.process(s, rid)
    assert sentbrain.outcome(s, rid) is False   # still waiting
    s.set_state(req.id, "approved")
    assert sentbrain.outcome(s, rid) is True and sentbrain.outcome(s, rid) is False
    step = s.sent_get(rid, "outcome")
    assert E.get(s, E.msg_ref(step["message_id"]))["text"].endswith("he approved it.")
    assert E.get(s, E.msg_ref(s.sent_get(rid)["message_id"]))["sent"]["steps"][0]["part"] == "outcome"


# ---- a file, picture or clip a run sent him -----------------------------------------------------------------------------------
def test_a_picture_a_run_sent_is_kept_once_and_tied_to_its_episode(world):
    rid = send(world, "owner", "Here is the checkout page.", meta={"generated_images": [world.shot], "photo_caption": True})
    assert sentbrain.process(world.store, rid) is True
    ep = episode_of(world, rid)
    files = E.files_of(ep)
    assert len(files) == 1 and files[0]["kind"] == "photo" and files[0]["who"]["role"] == "bot"
    assert files[0]["name"] == "picture-1.png"
    stored = files[0]["stored_name"]
    assert open(filestore.file_path(stored), "rb").read() == b"\x89PNG invented screenshot"
    assert filestore.cached_text(stored) == "Here is the checkout page."      # found by its words, no model read it
    assert E.find_files(world.store, episode=ep["id"])["files"][0]["ref"] == files[0]["ref"]
    # Served by its handle like any stored file.
    found = E.file_by_ref(files[0]["ref"])
    assert found and found[2]
    # The same bytes sent again in that chat are the same file.
    rid2 = send(world, "owner", "And again.", meta={"generated_images": [world.shot]}, at=T0 + 50)
    sentbrain.process(world.store, rid2)
    assert len(filestore.load_index()) == 1
    assert len(E.files_of(episode_of(world, rid2))) == 1


def test_a_clip_and_a_document_a_run_sent_are_kept(world):
    doc = world.tmp / "plan.pdf"
    doc.write_bytes(b"%PDF-1.4 invented")
    rid = send(world, "owner", "The clip and the plan.", meta={"generated_videos": [world.clip], "generated_files": [str(doc)]})
    sentbrain.process(world.store, rid)
    kinds = sorted(f["kind"] for f in E.files_of(episode_of(world, rid)))
    assert kinds == ["pdf", "video"]
    assert world.store.sent_get(rid)["kind"] == "file"


def test_a_sent_file_is_not_taken_for_a_file_that_came_with_a_nearby_message(world):
    s = world.store
    mid = s.add_message("owner", "inbound", "what did you send?", "telegram")
    with s._lock:
        s._db.execute("UPDATE messages SET created_at=? WHERE id=?", (T0 + 10, mid))
        s._db.commit()
    rid = send(world, "owner", "A picture.", meta={"generated_images": [world.shot]}, at=T0)
    sentbrain.process(s, rid)
    assert E.files_of(E.get(s, E.msg_ref(mid))) == []


def test_an_email_attachment_is_kept(world):
    att = {"filename": "deck.pdf", "content_type": "application/pdf",
           "content_base64": base64.b64encode(b"%PDF-1.4 deck").decode()}
    rid = send(world, "email:dana@example.org", "Hi Dana, the deck.", mode="email", target="email:dana@example.org",
               meta={"to": "dana@example.org", "subject": "Deck", "attachments": [att], "_inkbox_tool": True})
    sentbrain.process(world.store, rid)
    got = world.store.sent_get(rid)
    assert got["kind"] == "email" and got["info"]["subject"] == "Deck" and got["info"]["to"] == "dana@example.org"
    files = E.files_of(E.get(world.store, E.msg_ref(got["message_id"])))
    assert [f["name"] for f in files] == ["deck.pdf"]


# ---- a proof, its review and his words ------------------------------------------------------------------------------------------
def proof_item(w, rid, **extra):
    item = {"caption": "Checkout page", "about": "checkout, desktop", "kind": "photo", "chat": "1", "message_id": "900",
            "outbox_id": rid, "status": "open", "at": T0, "comments": [], "history": [], "reviews": [],
            "from": {"session": "build-1", "session_id": "abc12345", "host": "laptop"}, "on_approve": "merge the PR", **extra}
    w.store.set_setting("PROOF_TICK:ab12cd34", json.dumps(item))
    return item


def proof_row(w, **meta):
    return send(w, "owner", "Checkout page\n\nOn Approve: merge the PR",
                meta={"generated_images": [w.shot], "photo_caption": True, "proof_tick": "ab12cd34", "proof_kind": "photo",
                      "proof_source": "local", "proof_about": "checkout, desktop", **meta})


def test_a_proof_is_kept_with_its_picture_and_what_it_was_for(world):
    rid = proof_row(world)
    proof_item(world, rid)
    sentbrain.process(world.store, rid)
    ep = episode_of(world, rid)
    assert ep["sent"]["kind"] == "proof" and ep["sent"]["review"] == "ab12cd34"
    why = ep["sent"]["for"]
    assert why["on_approve"] == "merge the PR" and why["session"]["session"] == "build-1" and why["about"] == "checkout, desktop"
    assert len(E.files_of(ep)) == 1
    text = E.render(ep, files=E.files_of(ep))
    assert "review ab12cd34" in text and "On Approve: merge the PR" in text and "from the session build-1 on laptop" in text


def test_his_review_and_his_words_are_steps_of_the_same_thread(world):
    rid = proof_row(world)
    item = proof_item(world, rid)
    sentbrain.process(world.store, rid)
    item["reviews"] = [{"verdict": "disapprove", "words": "the button is too small", "at": T0 + 60},
                       {"verdict": "approve", "words": "", "at": T0 + 120}]
    item["comments"] = [{"text": "also check the phone", "at": T0 + 90, "kind": "comment"}]
    world.store.set_setting("PROOF_TICK:ab12cd34", json.dumps(item))
    sentbrain.process(world.store, rid)
    parts = {p["part"]: p for p in world.store.sent_parts(rid)}
    assert set(parts) == {"", "review:0", "review:1", "comment:0"}
    first = E.get(world.store, E.msg_ref(parts["review:0"]["message_id"]))
    assert first["text"] == "He disapproved the proof (review ab12cd34): the button is too small"
    second = E.get(world.store, E.msg_ref(parts["review:1"]["message_id"]))
    assert second["text"].endswith("On Approve: merge the PR")
    assert [p["part"] for p in world.store.sent_thread("ab12cd34")] == ["", "review:0", "comment:0", "review:1"]
    ep = E.get(world.store, E.msg_ref(parts[""]["message_id"]))
    assert [s["part"] for s in ep["sent"]["steps"]] == ["review:0", "comment:0", "review:1"]
    # Going back over it adds nothing.
    sentbrain.process(world.store, rid)
    assert len(world.store.sent_parts(rid)) == 4


def test_the_pictures_of_an_album_are_kept(world):
    rid = send(world, "owner", "Checkout\nPhone", meta={"proof_tick": "ab12cd34", "proof_kind": "album", "proof_source": "local",
               "proof_album": [{"path": world.shot, "kind": "photo", "caption": "Desktop"},
                               {"path": world.clip, "kind": "clip", "caption": "The flow"}]})
    sentbrain.process(world.store, rid)
    files = E.files_of(episode_of(world, rid))
    assert sorted(f["kind"] for f in files) == ["photo", "video"]
    assert {filestore.cached_text(f["stored_name"]) for f in files} == {"Desktop", "The flow"}


# ---- who may read it --------------------------------------------------------------------------------------------------------------
def _reader(store, chat, sender, owner=False):
    return graphmem.groups_for_request(store, SimpleNamespace(chat_id=chat, sender=sender), owner)


def test_what_was_sent_in_his_private_chat_is_his_alone(world):
    s = world.store
    rid = send(world, "owner", "Your balance is the private figure.", meta={"generated_images": [world.shot]})
    sentbrain.process(s, rid)
    ep = episode_of(world, rid)
    ann = _reader(s, "im-ann", "+12015550111")
    assert E.get(s, ep["id"], groups=ann) is None
    assert E.get(s, ep["id"], groups=None) is not None
    grp = _reader(s, GROUP, "telegram:555111")
    assert not E.allowed(ep, grp) and not E.allowed(ep, ann)
    # Neither reads its file by looking for it in the chat they are in.
    entry = next(iter(filestore.load_index().values()))
    assert entry["chat_id"] == "owner"
    # Nor does listing the episodes show it.
    assert ep["id"] not in [e["id"] for e in E.find(s, limit=50, groups=ann)["episodes"]]


def test_what_was_sent_to_a_group_is_read_only_where_that_groups_conversation_is(world):
    s = world.store
    rid = send(world, GROUP, "Friday's menu is in the picture.", meta={"generated_images": [world.shot],
               "group_title": "Club"}, provider="tg:-77:12")
    sentbrain.process(s, rid)
    ep = episode_of(world, rid)
    assert ep["where"]["group"] is True and ep["sent"]["to"] == "Club"
    member = _reader(s, GROUP, "telegram:555111")
    outsider = _reader(s, "im-ann", "+12015550111")
    assert E.get(s, ep["id"], groups=member) is not None
    assert E.get(s, ep["id"], groups=outsider) is None
    entry = next(iter(filestore.load_index().values()))
    assert entry["chat_id"] == GROUP and len(E.files_of(ep)) == 1


def test_what_was_sent_to_a_person_is_read_where_that_persons_conversation_is(world):
    s = world.store
    rid = send(world, "im-ann", "Thanks Ann, see you Saturday.", mode="imessage", target="im-ann", provider="")
    sentbrain.process(s, rid)
    ep = episode_of(world, rid)
    assert world.store.sent_get(rid)["kind"] == "text"
    assert E.get(s, ep["id"], groups=_reader(s, "im-ann", "+12015550111")) is not None
    assert E.get(s, ep["id"], groups=_reader(s, "im-bob", "+13475550122")) is None


def test_stealth_work_is_kept_in_his_chat_whatever_its_destination(world):
    s = world.store
    task = s.create_task("Quiet garden page", [])
    workstreams.set_task(s, int(task["id"]), "Hidden Garden", "test", force=True)
    req = make_request(s, task_id=int(task["id"]), state="running")
    rid = send(world, GROUP, "The garden plan is attached.",
               meta={"generated_files": [world.clip], "group_title": "Club", "_request_id": req.id}, provider="tg:-77:13")
    sentbrain.process(s, rid)
    kept = s.sent_get(rid)
    assert kept["stealth"] is True
    ep = E.get(s, E.msg_ref(kept["message_id"]))
    assert ep["where"]["group"] is False
    member = _reader(s, GROUP, "telegram:555111")
    assert E.get(s, ep["id"], groups=member) is None             # the group that was written to cannot read it
    assert E.get(s, ep["id"], groups=_reader(s, "im-ann", "+12015550111")) is None
    assert E.get(s, ep["id"], groups=None) is not None
    assert next(iter(filestore.load_index().values()))["chat_id"] == "owner"
    assert kept["info"]["to"] == "Club"                          # he still sees where it went


def test_a_proof_whose_workstream_is_stealth_is_private_even_to_a_group(world):
    rid = send(world, GROUP, "Garden review", meta={"generated_images": [world.shot], "proof_tick": "ab12cd34",
               "proof_kind": "photo", "proof_source": "local", "group_title": "Club"})
    proof_item(world, rid, workstream="Hidden Garden")
    sentbrain.process(world.store, rid)
    kept = world.store.sent_get(rid)
    assert kept["stealth"] is True
    ep = E.get(world.store, E.msg_ref(kept["message_id"]))
    assert E.get(world.store, ep["id"], groups=_reader(world.store, GROUP, "telegram:555111")) is None


def test_a_workstream_that_cannot_be_told_is_treated_as_stealth(world, monkeypatch):
    from inkbox_claude.gate import proofdest

    def boom(*a, **k):
        raise RuntimeError("cannot tell")
    monkeypatch.setattr(proofdest, "_stealth_stream", boom)
    rid = send(world, GROUP, "A message.", meta={"_request_id": 1, "group_title": "Club"}, provider="tg:-77:14")
    sentbrain.process(world.store, rid)
    assert world.store.sent_get(rid)["stealth"] is True


def test_other_work_to_a_group_is_not_stealth(world):
    rid = send(world, GROUP, "A plain note.", meta={"group_title": "Club"}, provider="tg:-77:15")
    sentbrain.process(world.store, rid)
    assert world.store.sent_get(rid)["stealth"] is False


# ---- catching up -------------------------------------------------------------------------------------------------------------------
def test_a_sweep_keeps_what_the_hook_missed_and_nothing_twice(world):
    a = send(world, "owner", "First.", at=time.time() - 100)
    b = send(world, "owner", "Second.", at=time.time() - 50)
    assert world.store.sent_unkept(0) == [a, b]
    assert sentbrain.sweep(world.store, since=0)["kept"] == 2
    assert world.store.sent_unkept(0) == []
    assert sentbrain.sweep(world.store, since=0) == {"kept": 0, "outcomes": 0}


def test_a_failed_send_and_a_session_item_are_never_kept(world):
    s = world.store
    rid = s.add_outbox("owner", "owner", "telegram", "never went", {}, "reply")
    s.set_outbox_state(rid, "failed", error="refused")
    assert sentbrain.process(s, rid) is False
    sid = s.add_outbox("session:abc", "session:laptop:abc", "session", "a review", {"session_item": {}}, "review", status="queued")
    s.set_session_outbox(sid, "delivered", {"session_item": {}}, sent_at=T0)
    assert sentbrain.process(s, sid) is False
    assert s.sent_unkept(0) == []


# ---- lines the Outbox never held, and what the graph already holds ---------------------------------------------------------------
def test_a_line_with_no_outbox_row_is_kept_when_the_graph_does_not_hold_it(world):
    s = world.store
    card = s.add_message("owner", "outbound", "Needs your yes (#7)", "telegram", role="notice")
    ack = s.add_message("owner", "outbound", "On it.", "telegram", role="ack")
    plain = s.add_message("owner", "outbound", "Fine, done.", "telegram", role="answer")
    graph_items()
    assert sentbrain.keep_message(s, card) == "kept" and len(graph_items()) == 1
    assert sentbrain.keep_message(s, card) == "already"
    assert sentbrain.keep_message(s, ack) == "skip"
    assert sentbrain.keep_message(s, plain) == "already"                         # its own write put it there
    assert sentbrain.keep_message(s, plain, in_graph=lambda _m: True) == "already"
    assert sentbrain.keep_message(s, plain, in_graph=lambda _m: False) == "kept" and len(graph_items()) == 1
    assert s.sent_get(-card)["kind"] == "card" and s.sent_get(-plain)["kind"] == "reply"
    assert E.msg_ref(card) in [e["id"] for e in E.find(s, limit=20)["episodes"]]


def test_a_row_sent_long_ago_goes_in_the_graph_only_when_the_graph_lacks_its_line(world):
    s = world.store
    held = s.add_message("owner", "outbound", "Held already.", "telegram", role="answer")
    missing = s.add_message("owner", "outbound", "Not held.", "telegram", role="answer")
    graph_items()
    a = send(world, "owner", "Held already.")
    b = send(world, "owner", "Not held.")
    seen = {held: True, missing: False}.get
    assert sentbrain.process(s, a, in_graph=seen) and sentbrain.process(s, b, in_graph=seen)
    items = graph_items()
    assert [i["content"] for i in items] == ["Not held."]
    assert s.sent_get(a)["message_id"] == held and s.sent_get(b)["message_id"] == missing


# ---- finding the line its sender wrote ---------------------------------------------------------------------------------------------
def test_a_line_its_sender_recorded_under_another_chat_or_with_marks_changed_is_still_its_line(world):
    s = world.store
    other = s.add_message("im-ann", "outbound", "See you Saturday.", "imessage", role="answer")
    marked = s.add_message("owner", "outbound", "**Done** - the page is live.", "telegram", role="answer")
    graph_items()
    a = send(world, "owner", "See you Saturday.")
    b = send(world, "owner", "Done: the page is live.")
    sentbrain.process(s, a)
    sentbrain.process(s, b)
    assert s.sent_get(a)["message_id"] == other
    assert s.sent_get(b)["message_id"] == marked
    assert s._db.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"] == 2       # no second copy of either
    # Two sends with the same words each find the line nearest to them once they are taken.
    lines = [{"id": 1, "chat_id": "owner", "text": "Hi", "created_at": 1}, {"id": 2, "chat_id": "owner", "text": "Hi", "created_at": 2}]
    assert sentbrain.pick_line(lines, "owner", "Hi", set())["id"] == 2
    assert sentbrain.pick_line(lines, "owner", "Hi", {2})["id"] == 1
    assert sentbrain.pick_line(lines, "owner", "Hi", {1, 2}) is None


def test_stealth_work_never_borrows_the_line_written_in_the_chat_it_went_to(world):
    s = world.store
    shown = s.add_message(GROUP, "outbound", "The garden plan.", "telegram", role="answer")
    rid = send(world, GROUP, "The garden plan.", meta={"group_title": "Club"}, provider="tg:-77:21")
    item = proof_item(world, rid, workstream="Hidden Garden")
    s.set_outbox_meta(rid, {"group_title": "Club", "proof_tick": "ab12cd34", "proof_kind": "photo", "proof_source": "local"})
    sentbrain.process(s, rid)
    kept = s.sent_get(rid)
    assert kept["stealth"] is True and kept["message_id"] != shown
    assert E.get(s, E.msg_ref(kept["message_id"]), groups=_reader(s, GROUP, "telegram:555111")) is None


def test_a_progress_ack_stays_out_of_the_brain_and_is_not_written_again(world):
    s = world.store
    ack = s.add_message("owner", "outbound", "On it.", "telegram", role="ack")
    graph_items()
    rid = send(world, "owner", "On it.")
    assert sentbrain.process(s, rid) is False
    assert s.sent_get(rid)["kind"] == "ack" and s.sent_get(rid)["message_id"] == ack
    assert s._db.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"] == 1
    assert graph_items() == [] and s.sent_unkept(0) == []
