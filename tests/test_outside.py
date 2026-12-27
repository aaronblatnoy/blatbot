"""What the owner did himself, outside the assistant, settles the open work it finishes (gate/outside.py), and what must
never settle anything. A throwaway store, made-up people and example.com addresses only; no mailbox is read and nothing
is sent anywhere."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import mailledger
from inkbox_claude.gate import feeds, feedspecs, mailthread, outside, prepare, settings, todos
from inkbox_claude.gate import suggestions as sg
from inkbox_claude.gate import workstreams as ws
from inkbox_claude.gate.manager import OWNER_THREAD
from inkbox_claude.gate.store import Store

SERVER, ME = "marlow-drive", "robin@marlow.example"
DANA, LEE = "Dana Lee <dana@example.com>", "Lee Park <lee@example.com>"
DAY = "Mon, 21 Dec 2026 "
CAME, SENT_AT, LATER = DAY + "10:16:06 +0000", DAY + "11:11:27 +0000", DAY + "12:23:08 +0000"
SEND = f"mcp__{SERVER}__send_gmail_message"
ITEM = {"key": f"{SERVER}:m-dana", "title": "Sample proposals", "detail": DANA, "when": CAME}


class Box:
    """A made-up mailbox answering the three read tools in the live connection's own words."""

    def __init__(self):
        self.mail: list[dict] = []
        self.calls: list[tuple] = []
        self.broken: set[str] = set()

    def add(self, mid, who, date, body="Hello", *, to=ME, cc="", subject="Sample proposals", thread="m-dana",
            labels="INBOX"):
        self.mail.append({"id": mid, "from": who, "date": date, "body": body, "to": to, "cc": cc, "subject": subject,
                          "thread": thread, "labels": labels})
        return self

    def sent(self, mid="s-1", date=SENT_AT, body="Thank you Dana!", *, to=DANA, labels="SENT", **kw):
        return self.add(mid, f"Robin Vale <{ME}>", date, body, to=to, labels=labels, **kw)

    async def __call__(self, tool, args):
        self.calls.append((tool, dict(args)))
        short = tool.split("__")[-1]
        if short in self.broken:
            raise RuntimeError("the connection is down")
        if short == "search_gmail_messages":
            # What Gmail returns for in:sent; a draft slipped in here must still be told apart by its label.
            hits = [m for m in self.mail if ME in m["from"]]
            if not hits:
                return f"No messages found for query: '{args['query']}'"
            return f"Found {len(hits)} messages matching '{args['query']}':\n\n📧 MESSAGES:\n" + "\n".join(
                f"  {i}. Message ID: {m['id']}\n     Subject: {m['subject']}\n     From: {m['from']}\n"
                f"     Date: {m['date']}\n     Labels: {m['labels']}\n     Snippet: {m['body'][:40]}\n"
                f"     Web Link: https://mail.example.com/{m['id']}\n     Thread ID: {m['thread']}\n"
                for i, m in enumerate(reversed(hits), 1)) + "\n💡 USAGE:\n  • Pass the Message IDs as a list"
        if short == "get_gmail_messages_content_batch":
            got = [m for m in self.mail if m["id"] in args["message_ids"]]
            return f"Retrieved {len(got)} messages:\n\n" + "\n---\n\n".join(
                f"Message ID: {m['id']}\nSubject: {m['subject']}\nFrom: {m['from']}\nDate: {m['date']}\n"
                f"Message-ID: <{m['id']}@example.com>\nTo: {m['to']}\nCc: {m['cc']}\n\n--- BODY ---\n{m['body']}\n"
                for m in got)
        assert short == "get_gmail_thread_content", tool
        got = [m for m in self.mail if m["thread"] == args["thread_id"]]
        return f"Thread ID: {args['thread_id']}\nSubject: x\nMessages: {len(got)}\n\n" + "\n".join(
            f"=== Message {i}{' [DRAFT, NOT SENT]' if 'DRAFT' in m['labels'] else ''} ===\nFrom: {m['from']}\n"
            f"Date: {m['date']}\nTo: {m['to']}\nMessage-ID: <{m['id']}@example.com>\n\n{m['body']}\n"
            for i, m in enumerate(got, 1))


def says(covers="all", left=""):
    asked = []

    async def model(system, prompt):
        asked.append(json.loads(prompt))
        return json.dumps({"covers": covers, "left": left})
    model.asked = asked
    return model


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSTREAMS", "1")
    monkeypatch.setenv("WORKSTREAM_MODEL", "0")
    monkeypatch.setenv("WORKSTREAM_RULES", str(tmp_path / "no-rules.yaml"))
    monkeypatch.setenv("TODO_LOG", "1")
    monkeypatch.setenv("GATE_FEEDS", "1")
    monkeypatch.setenv("FEEDS_OFF", "")
    monkeypatch.setenv("FEED_POLL_SECONDS", "60")
    monkeypatch.setenv("GATE_TIMEZONE", "UTC")
    ws._RULES_CACHE.clear()
    store = Store(str(tmp_path / "gate.db"))
    settings.bind(store)
    settings.invalidate()
    events = []

    class Gateway:
        def _ensure_inbox(self):
            return self

        def submit(self, *args, **kwargs):
            if args[2] not in {a[2] for a, _ in events}:        # the inbox takes one event id once
                events.append((args, kwargs))

        async def send(self, *args, **kwargs):
            raise AssertionError("nothing is sent to anyone")
    box = Box().add("m-dana", DANA, CAME, "Sam, Robin, the sample proposals are attached.")
    monkeypatch.setattr(feeds, "call", box)
    monkeypatch.setattr(outside, "mailboxes", lambda: [(SERVER, ME)])
    m = SimpleNamespace(store=store, send_fn=Gateway().send, box=box, events=events,
                        send_to_approver=AsyncMock(side_effect=AssertionError("no new message to him")),
                        card_outcome=AsyncMock(return_value=True))
    outside._CHECKED.clear()
    outside._CHECKING.clear()
    yield m
    settings.bind(None)
    settings.invalidate()


def shared(store):
    rows = sg._rows(store, "SELECT id FROM tasks WHERE title=?", ("Prepared actions",))
    return rows[0]["id"] if rows else store.create_task("Prepared actions", [])["id"]


def card(m, *, item=ITEM, kind="reply", tool=SEND, to="dana@example.com", state="pending", **more):
    """A prepared reply to Dana's email, held for his yes, with its to-do."""
    req, _ = m.store.create_prepared_request(
        source="mail", item=dict(item), task="Reply to Dana about the sample proposals", kind=kind, prompt="p",
        scopes=[], task_id=shared(m.store), limit=100, prepare_extra={"arrive": {"ref": "x"}, **more})
    args = {"user_google_email": ME, "to": to, "subject": "Re: Sample proposals", "body": "A longer reply."}
    m.store.set_state(req.id, state, status={**m.store.get_request(req.id).status,
                                             "confirm": {"tool": tool, "args": args}})
    todos.sync(m.store)
    return req.id


def listed(m, *, item=ITEM, kind="reply"):
    """An email on his list with no card."""
    return int(todos.log_arrival(m.store, "mail", dict(item), kind=kind)["id"])


def go(m, model=None, **kw):
    return asyncio.run(outside.check(m, model=model or says(), **kw))["rows"]


def outcome_of(m, rid):
    return sg._rows(m.store, "SELECT outcome FROM prepared_actions WHERE request_id=?", (rid,))[0]["outcome"]


# -- what settles --------------------------------------------------------------------------------------------------

def test_a_reply_he_sent_himself_settles_the_card_the_todo_and_the_timers(world):
    m = world
    rid = card(m)
    task = m.store.task_id_for_request(rid)
    m.store.add_followup(task_id=task, request_id=rid, chat_id=OWNER_THREAD, requester="r", scopes=[],
                         due_at=time.time() + 3600, note="see whether it went out")
    entry = next(e for e in todos.entries(m.store) if e["request_id"] == rid)
    m.box.sent()
    rows = go(m)
    assert [(r["outcome"], r["how"]) for r in rows] == [("settled", "thread")]
    req = m.store.get_request(rid)
    assert req.state == "done" and req.status["outside"][-1]["outcome"] == "settled"
    assert outcome_of(m, rid) == "outside"
    closed = todos.get(m.store, entry["id"])
    assert closed["closed_at"] and closed["closed_by"] == "outside"
    assert m.store.pending_followups() == []
    # Quietly: the card is edited where it stands, and nothing new goes to him.
    m.card_outcome.assert_awaited_once()
    assert m.card_outcome.await_args.args[0] == rid
    line = m.card_outcome.await_args.args[1]
    assert line == "Already answered from your Marlow email, Mon Dec 21, 11:11 AM."
    m.send_to_approver.assert_not_called()
    assert m.store.get_task(task)["state"] != "done"          # the thread many asks share is not closed by one


def test_an_email_on_his_list_with_no_card_is_settled_too(world):
    tid = listed(world)
    world.box.sent()
    assert go(world)[0]["outcome"] == "settled"
    assert todos.get(world.store, tid)["closed_by"] == "outside"
    world.card_outcome.assert_not_awaited()


def test_a_card_that_lapsed_leaves_its_todo_and_his_reply_still_settles_it(world):
    rid = card(world)
    entry = next(e for e in todos.entries(world.store) if e["request_id"] == rid)
    # An arriving item's own entry, whose card then lapsed.
    todos._write(world.store, "UPDATE todos SET source='feed', item_json=? WHERE id=?",
                 (json.dumps({"source": "mail", "item": ITEM, "kind": "reply"}), entry["id"]))
    world.store.set_state(rid, "expired")
    world.box.sent()
    assert go(world)[0]["outcome"] == "settled"
    assert todos.get(world.store, entry["id"])["closed_by"] == "outside"
    assert world.store.get_request(rid).state == "expired"     # what happened to the card is not rewritten
    world.card_outcome.assert_not_awaited()


def test_a_suggestion_about_the_email_is_settled(world):
    m = world
    sg._ensure(m.store)
    task = m.store.create_task(sg.SHARED_TASK_TITLE, [])["id"]
    req = m.store.create_request(chat_id=OWNER_THREAD, sender="r", sender_name="Robin", mode="telegram", subject="",
                                 original_message="s", summary="Suggestion: reply to Dana", scopes=[], prompt="p",
                                 state="suggested", task_id=task)
    m.store.set_state(req.id, "suggested", status={"suggestion_id": req.id, "offer": {"kind": "reply"},
                                                   "from_items": [{"source": "mail", "item": ITEM}]})
    m.box.sent()
    assert go(m)[0]["outcome"] == "settled"
    assert m.store.get_request(req.id).state == "done"
    m.card_outcome.assert_awaited_once()


def test_his_own_task_closes_with_its_only_ask(world):
    m = world
    task = m.store.create_task("Write to Dana about the samples", [])["id"]
    req = m.store.create_request(chat_id=OWNER_THREAD, sender="r", sender_name="Robin", mode="telegram", subject="",
                                 original_message="write to dana", summary="Write to Dana", scopes=[], prompt="p",
                                 state="pending", task_id=task)
    m.store._db.execute("UPDATE requests SET created_at=? WHERE id=?", (mailthread.epoch(CAME), req.id))
    m.store._db.commit()
    m.store.set_state(req.id, "pending", status={"confirm": {"tool": SEND, "args": {
        "to": "dana@example.com", "subject": "Venue for Friday", "body": "x"}}})
    todos.sync(m.store)
    # A new email, no conversation to go by: the same person and the same subject, and one open item it fits.
    m.box.sent("s-9", subject="Venue for Friday", thread="s-9")
    rows = go(m)
    assert [(r["outcome"], r["how"]) for r in rows] == [("settled", "recipient")]
    assert m.store.get_task(task)["state"] == "done"
    assert todos.entries(m.store) == []


def test_a_card_that_still_offers_something_else_keeps_its_buttons(world):
    m = world
    sg._ensure(m.store)
    task = m.store.create_task(sg.SHARED_TASK_TITLE, [])["id"]
    req = m.store.create_request(chat_id=OWNER_THREAD, sender="r", sender_name="Robin", mode="telegram", subject="",
                                 original_message="s", summary="Suggestion: reply to Dana", scopes=[], prompt="p",
                                 state="suggested", task_id=task)
    other = req.id + 1000                       # the second offer on the same card, still unanswered
    m.store.set_state(req.id, "suggested", status={
        "suggestion_id": req.id, "offer": {"kind": "reply"}, "from_items": [{"source": "mail", "item": ITEM}],
        sg.BUNDLE: [{"id": req.id}, {"id": other}]})
    for sid in (req.id, other):
        sg._write(m.store, "INSERT INTO suggestions(id, pass_slot, text, task, why, source_refs, dedupe_key, kind, "
                           "status, created_at) VALUES(?,?,?,?,?,?,?,?,'pending',?)",
                  (sid, "s", "x", "x", "x", "[]", f"k{sid}", "reply", time.time()))
    m.box.sent()
    assert go(m)[0]["outcome"] == "settled" and m.store.get_request(req.id).state == "done"
    assert (sg.get(m.store, req.id)["status"], sg.get(m.store, other)["status"]) == ("outside", "pending")
    m.card_outcome.assert_not_awaited()


# -- what never settles ---------------------------------------------------------------------------------------------

def still_open(m, rid):
    assert m.store.get_request(rid).state == "pending"
    assert any(e["request_id"] == rid for e in todos.entries(m.store))
    m.card_outcome.assert_not_awaited()
    m.send_to_approver.assert_not_called()


def test_a_draft_settles_nothing(world):
    rid = card(world)
    world.box.sent("d-1", labels="DRAFT")
    model = says()
    assert go(world, model) == [] and model.asked == []
    still_open(world, rid)


@pytest.mark.parametrize("labels", ["", "SCHEDULED", "SENT, DRAFT", "INBOX"])
def test_a_message_the_mailbox_does_not_plainly_call_sent_settles_nothing(world, labels):
    rid = card(world)
    world.box.sent(labels=labels)
    assert go(world) == []
    still_open(world, rid)


def test_a_reply_older_than_the_item_does_not_settle_it_and_a_draft_after_it_changes_nothing(world):
    """He answered in the morning, she wrote again, and his next answer is still a draft: her newer email stays open."""
    rid = card(world, item={**ITEM, "key": f"{SERVER}:m-dana-2", "when": LATER})
    world.box.sent()
    world.box.add("m-dana-2", DANA, LATER, "How is 4:15?")
    world.box.sent("d-1", DAY + "20:24:59 -0500", "Works for me", labels="DRAFT")
    model = says()
    rows = go(world, model)
    assert [(r["outcome"], r["why"]) for r in rows] == [("open", outside.BEFORE)] and model.asked == []
    assert "outside" not in world.store.get_request(rid).status
    still_open(world, rid)


def test_someone_wrote_again_after_his_reply_so_it_stays_open(world):
    rid = card(world)
    world.box.sent()
    world.box.add("m-lee", LEE, LATER, "One more thing, Robin.")
    model = says()
    rows = go(world, model)
    assert rows[0]["outcome"] == "open" and "Lee Park wrote again" in rows[0]["why"] and model.asked == []
    assert world.store.get_request(rid).status["outside"][-1]["outcome"] == "open"
    still_open(world, rid)


def test_an_answer_to_part_of_it_is_recorded_and_it_stays_open(world):
    rid = card(world)
    entry = next(e for e in todos.entries(world.store) if e["request_id"] == rid)
    world.box.sent(body="Thanks! I will send the signed form tomorrow.")
    rows = go(world, says("part", "the signed form"))
    assert (rows[0]["outcome"], rows[0]["why"]) == ("part", "the signed form")
    assert world.store.get_request(rid).status["outside"][-1]["left"] == "the signed form"
    kept = todos.get(world.store, entry["id"])
    assert kept["closed_at"] is None and kept["item"]["outside"][-1]["left"] == "the signed form"
    still_open(world, rid)
    # The same message is not judged again; the next one he sends is, and it finishes it.
    model = says()
    assert go(world, model) == [] and model.asked == []
    world.box.sent("s-2", DAY + "15:00:00 +0000", "Here is the signed form.")
    assert go(world)[0]["outcome"] == "settled"


def test_the_judgment_reads_the_whole_of_what_he_answered(world):
    """A question at the end of a long email is in front of the model; words that had to be cut say so."""
    card(world, item={**ITEM, "key": f"{SERVER}:m-dana-2", "when": DAY + "10:30:00 +0000"})
    world.box.add("m-dana-2", DANA, DAY + "10:30:00 +0000", "Background. " * 200 + "Which day suits you?")
    world.box.sent()
    model = says("part", "the day")
    assert go(world, model)[0]["outcome"] == "part"
    before = model.asked[0]["the messages before his, oldest first"]
    assert before[-1]["says"].endswith("Which day suits you?")
    assert mailthread.clip("x" * 9000, mailthread.SAYS_MAX).endswith(mailthread.CUT)
    assert mailthread.CUT.strip() in outside.COVERS_SYSTEM


@pytest.mark.parametrize("answer", ["", "yes it does", '{"covers": "maybe"}', '{"covers": "all", "left": "the form"}'])
def test_any_doubt_leaves_it_open(world, answer):
    rid = card(world)
    world.box.sent()

    async def model(system, prompt):
        return answer
    assert go(world, model)[0]["outcome"] in ("unsure", "part")
    still_open(world, rid)


def test_a_judgment_that_fails_is_tried_again_and_then_left(world):
    rid = card(world)
    world.box.sent()
    tried = []

    async def down(system, prompt):
        tried.append(1)
        raise RuntimeError("no model")
    for _ in range(outside.TRIES + 2):
        go(world, down)
    assert len(tried) == outside.TRIES
    still_open(world, rid)


def test_a_message_to_somebody_else_in_the_conversation_does_not_settle_it(world):
    rid = card(world)
    world.box.sent(to=LEE, body="Lee, what do you think?")
    rows = go(world)
    assert rows[0]["outcome"] == "open" and "did not go to the person" in rows[0]["why"]
    still_open(world, rid)


def test_a_card_that_holds_more_than_the_reply_stays_open(world):
    rid = card(world, kind="agent")
    other = card(world, item={**ITEM, "key": f"{SERVER}:m-other", "title": "Another"}, tool=f"mcp__{SERVER}__manage_event")
    carried = world.store.create_request(chat_id=OWNER_THREAD, sender="r", sender_name="Robin", mode="telegram",
                                         subject="", original_message="e", summary="Add the call to the calendar",
                                         scopes=[], prompt="p", state="pending", task_id=shared(world.store))
    third = card(world, item={**ITEM, "key": f"{SERVER}:m-third", "title": "Third", "when": CAME},
                 carries=[{"id": carried.id, "tool": "x"}])
    world.box.add("m-other", DANA, CAME, subject="Another", thread="m-other")
    world.box.add("m-third", DANA, CAME, subject="Third", thread="m-third")
    world.box.sent().sent("s-2", subject="Re: Another", thread="m-other").sent("s-3", subject="Re: Third",
                                                                               thread="m-third")
    model = says()
    assert {r["outcome"] for r in go(world, model)} == {"open"} and model.asked == []
    for r in (rid, other, third):
        still_open(world, r)


def test_the_same_people_and_subject_on_two_items_is_not_clear_so_neither_is_settled(world):
    m = world
    ids = []
    for words in ("Write to Dana", "Write to Dana again"):
        task = m.store.create_task(words, [])["id"]
        req = m.store.create_request(chat_id=OWNER_THREAD, sender="r", sender_name="Robin", mode="telegram", subject="",
                                     original_message=words, summary=words, scopes=[], prompt=words, state="pending",
                                     task_id=task)
        m.store._db.execute("UPDATE requests SET created_at=? WHERE id=?", (mailthread.epoch(CAME), req.id))
        m.store._db.commit()
        m.store.set_state(req.id, "pending", status={"confirm": {"tool": SEND, "args": {
            "to": "dana@example.com", "subject": "Venue for Friday"}}})
        ids.append(req.id)
    todos.sync(m.store)
    m.box.sent("s-9", subject="Venue for Friday", thread="s-9")
    assert len(set(ids)) == 2
    assert go(m) == []
    assert [m.store.get_request(i).state for i in ids] == ["pending", "pending"]


def test_another_conversation_with_the_same_subject_and_person_is_not_a_match(world):
    rid = card(world)
    world.box.sent("s-2", thread="elsewhere")
    assert go(world) == []
    still_open(world, rid)


def test_a_conversation_that_cannot_be_read_settles_nothing(world):
    rid = card(world)
    world.box.sent()
    world.box.broken.add("get_gmail_thread_content")
    got = asyncio.run(outside.check(world, model=says()))
    assert got == {"rows": [], "failed": [SERVER]}
    still_open(world, rid)


def test_a_tap_that_landed_first_stands(world):
    rid = card(world)
    world.box.sent()

    async def model(system, prompt):
        world.store.set_state(rid, "approved")          # he taps Send while the question is being asked
        return '{"covers": "all", "left": ""}'
    rows = go(world, model)
    assert rows[0]["outcome"] == "open" and "moved on" in rows[0]["why"]
    assert world.store.get_request(rid).state == "approved"
    world.card_outcome.assert_not_awaited()


def test_a_dry_run_changes_nothing(world):
    rid = card(world)
    world.box.sent()
    assert go(world, dry=True)[0]["outcome"] == "settled"
    assert "outside" not in world.store.get_request(rid).status
    still_open(world, rid)


def test_only_the_items_named_are_changed(world):
    rid = card(world)
    world.box.sent()
    assert go(world, only={"todo:999"})[0]["outcome"] == "settled"
    still_open(world, rid)


# -- through the loop -------------------------------------------------------------------------------------------------

def source():
    async def fetch(now):
        return await outside.sent_mail([(SERVER, ME)], feeds.call)
    return feeds.Source(feedspecs.SENT_MAIL, fetch)


def handle(m, model):
    """The inbox hands each event to the manager, which decides it. These messages promise nothing (what one takes on is
    tests/test_promises.py)."""
    from inkbox_claude.gate import promises
    from inkbox_claude.gate.manager import GateSessionManager

    async def both(system, prompt):
        return '{"new": [], "repeats": [], "delivered": []}' if system == promises.SYSTEM else await model(system, prompt)
    was, prepare.ask_model = prepare.ask_model, both
    try:
        while m.events:
            args, _ = m.events.pop(0)
            asyncio.run(GateSessionManager.handle_feed_event(m, {"meta_json": json.dumps(args[5])}))
    finally:
        prepare.ask_model = was


def test_his_sent_mail_enters_the_inbox_with_its_origin_and_every_fact_and_settles(world):
    m = world
    f = feeds.Feeds(m)
    m.box.sent("old", DAY + "08:00:00 +0000", "Earlier", thread="other", subject="Earlier")
    asyncio.run(f.poll(source(), 100))
    assert m.events == []                                      # the first look only learns what is already there
    rid = card(m)
    m.box.sent()
    asyncio.run(f.poll(source(), 200, origin={"timer_id": 7, "source": feedspecs.SENT_MAIL}))
    (args, kwargs), = m.events
    assert args[0] == OWNER_THREAD and args[1] == "feeds" and kwargs == {"kind": "external"}
    meta = args[5]
    assert meta["event_type"] == "feed" and meta["origin"] == {"kind": "timer", "timer_id": 7,
                                                               "source": feedspecs.SENT_MAIL}
    fact = meta["facts"]["items"][f"{SERVER}:s-1"]
    assert fact["to"] == ["dana@example.com"] and fact["thread_id"] == "m-dana" and fact["says"] == "Thank you Dana!"
    assert fact["at"] == mailthread.epoch(SENT_AT) and [r["draft"] for r in fact["thread"]] == [False, False]
    before = len(m.box.calls)
    handle(m, says())
    assert len(m.box.calls) == before                          # the deciding step reads the event, not the mailbox
    assert m.store.get_request(rid).state == "done"
    asyncio.run(f.poll(source(), 300))
    assert m.events == []


def test_his_sent_mail_is_never_decided_on_as_something_arriving(world, monkeypatch):
    from inkbox_claude.gate import arrive
    monkeypatch.setattr(arrive, "handle", AsyncMock(side_effect=AssertionError("not an arriving item")))
    f = feeds.Feeds(world)
    asyncio.run(f.poll(source(), 100))
    world.box.sent()
    asyncio.run(f.poll(source(), 200))
    assert len(world.events) == 1
    handle(world, says())


def test_he_answers_while_the_card_is_still_being_prepared(world):
    """The sent message is seen while the reply is still being written: once its card waits on him, the message comes
    through the inbox again and settles it."""
    m = world
    f = feeds.Feeds(m)
    asyncio.run(f.poll(source(), 100))
    rid = card(m, state="running")
    m.box.sent()
    asyncio.run(f.poll(source(), 200))
    handle(m, says())
    assert m.store.get_request(rid).state == "running"
    m.store.set_state(rid, "pending")
    todos.sync(m.store)
    asyncio.run(f.poll(source(), 300))
    assert len(m.events) == 1
    handle(m, says())
    assert m.store.get_request(rid).state == "done"
    asyncio.run(f.poll(source(), 400))
    assert m.events == []


def test_a_suggestion_about_two_emails_is_not_finished_by_one_reply(world):
    m = world
    sg._ensure(m.store)
    task = m.store.create_task(sg.SHARED_TASK_TITLE, [])["id"]
    req = m.store.create_request(chat_id=OWNER_THREAD, sender="r", sender_name="Robin", mode="telegram", subject="",
                                 original_message="s", summary="Suggestion: reply to both", scopes=[], prompt="p",
                                 state="suggested", task_id=task)
    m.store.set_state(req.id, "suggested", status={"suggestion_id": req.id, "offer": {"kind": "reply"}, "from_items": [
        {"source": "mail", "item": ITEM}, {"source": "mail", "item": {**ITEM, "key": f"{SERVER}:m-lee"}}]})
    m.box.sent()
    model = says()
    rows = go(m, model)
    assert rows[0]["outcome"] == "open" and "more than one" in rows[0]["why"] and model.asked == []
    assert m.store.get_request(req.id).state == "suggested"


def test_a_task_that_moved_on_is_not_closed_by_its_older_email(world):
    m = world
    task = m.store.create_task("The proposals for Dana", [])["id"]
    for words, state, status in (
            ("Reply to Dana", "expired", {"from_items": [{"source": "mail", "item": ITEM}]}),
            ("Build the comparison sheet", "failed", {"ok": False})):
        req = m.store.create_request(chat_id=OWNER_THREAD, sender="r", sender_name="Robin", mode="telegram", subject="",
                                     original_message=words, summary=words, scopes=[], prompt=words, state="running",
                                     task_id=task)
        m.store.set_state(req.id, state, status=status)
    todos.sync(m.store)
    assert [e["source"] for e in todos.entries(m.store)] == ["task"]
    m.box.sent()
    assert go(m) == [] and len(todos.entries(m.store)) == 1
    assert m.store.get_task(task)["state"] != "done"


def test_the_whole_of_what_he_asked_for_is_judged_not_only_the_email(world):
    m = world
    task = m.store.create_task("Write to Dana", [])["id"]
    words = "email dana the venue and add it to the tracker"
    req = m.store.create_request(chat_id=OWNER_THREAD, sender="r", sender_name="Robin", mode="telegram", subject="",
                                 original_message=words, summary="Write to Dana", scopes=[], prompt="p",
                                 state="pending", task_id=task)
    m.store.set_state(req.id, "pending", status={"confirm": {"tool": SEND, "args": {
        "to": "dana@example.com", "subject": "x", "thread_id": "m-dana"}}})
    m.store._db.execute("UPDATE requests SET created_at=? WHERE id=?", (mailthread.epoch(CAME), req.id))
    m.store._db.commit()
    todos.sync(m.store)
    m.box.sent()
    model = says("part", "the tracker")
    assert go(m, model)[0]["outcome"] == "part" and model.asked[0]["what he asked the assistant for"] == words
    assert m.store.get_request(req.id).state == "pending"


def test_an_item_opened_after_the_facts_were_read_is_looked_at_again(world):
    """The event carries no conversation for a message nothing was open about; an item that appears before the event is
    decided is left for the next look, never written off."""
    m = world
    f = feeds.Feeds(m)
    asyncio.run(f.poll(source(), 100))
    m.box.sent()
    asyncio.run(f.poll(source(), 200))
    rid = card(m)
    handle(m, says())
    assert m.store.get_request(rid).state == "pending" and "outside" not in m.store.get_request(rid).status
    asyncio.run(f.poll(source(), 300))
    handle(m, says())
    assert m.store.get_request(rid).state == "done"


def test_a_failed_read_consumes_nothing(world):
    m = world
    f = feeds.Feeds(m)
    asyncio.run(f.poll(source(), 100))
    rid = card(m)
    m.box.sent()
    m.box.broken.add("get_gmail_messages_content_batch")
    asyncio.run(f.poll(source(), 200))
    assert m.events == [] and f.state(feedspecs.SENT_MAIL)["failures"] == 1
    m.box.broken.clear()
    asyncio.run(f.poll(source(), 300))
    handle(m, says())
    assert m.store.get_request(rid).state == "done"


def test_every_new_sent_message_is_carried_and_only_the_near_conversations_are_read(world):
    m = world
    f = feeds.Feeds(m)
    asyncio.run(f.poll(source(), 100))
    card(m)
    for i in range(20):
        m.box.sent(f"bulk-{i}", subject=f"Invitation {i}", thread=f"bulk-{i}")
    m.box.sent()
    asyncio.run(f.poll(source(), 200))
    assert len(m.events[0][0][5]["items"]) == 21
    reads = [a["thread_id"] for t, a in m.box.calls if t.endswith("get_gmail_thread_content")]
    assert reads == ["m-dana"]


def test_the_sources_are_there_wherever_the_inboxes_are(monkeypatch):
    from inkbox_claude.gate import scopes
    monkeypatch.setattr(scopes, "available_systems", lambda: ["cobalt_google", "robin_marlow"])
    names = [s.name for s in feeds.registry()]
    assert {feedspecs.SENT_MAIL, feedspecs.SENT_WORK_MAIL} <= set(names) or feedspecs.SENT_WORK_MAIL in names
    assert feedspecs.is_own_act(feedspecs.SENT_MAIL) and not feedspecs.is_own_act("mail")


# -- memory -------------------------------------------------------------------------------------------------------------

def test_what_he_sent_is_kept_by_the_mail_ledgers_own_path(monkeypatch):
    kept = []
    monkeypatch.setattr(mailledger, "enabled", lambda: True)
    monkeypatch.setattr(mailledger, "accounts", lambda: [("cobalt-google", "owner@cobalt.example")])
    monkeypatch.setattr(mailledger.mailpeople, "record", lambda *a: None)
    msg = {"id": "s-1", "from": ME, "to": "dana@example.com", "cc": "", "date": SENT_AT, "subject": "Samples",
           "body": "Thank you Dana!"}
    post = lambda ep: kept.append(ep) or True          # noqa: E731
    assert asyncio.run(mailledger.keep(SERVER, ME, msg, post=post)) is True
    same = mailledger.episode(SERVER, ME, msg)["messages"][0]
    assert kept[0]["messages"][0]["name"] == same["name"]                  # the sweep's own episode, name and label
    assert kept[0]["messages"][0]["source_description"] == same["source_description"]
    # A mailbox the sweep reads is left to it, so nothing is written twice.
    assert asyncio.run(mailledger.keep("cobalt-google", "Owner@cobalt.example", msg, post=post)) is False
    assert len(kept) == 1
    with pytest.raises(RuntimeError):
        asyncio.run(mailledger.keep(SERVER, ME, msg, post=lambda ep: False))


# -- the answer about open work ----------------------------------------------------------------------------------------

def asked(owner=True):
    return SimpleNamespace(id=1, chat_id=OWNER_THREAD if owner else "tg:-5")


def test_the_open_work_answer_checks_the_mailbox_first(world, monkeypatch):
    m = world
    m._is_owner_request = lambda r: r.chat_id == OWNER_THREAD
    listed(m)
    other = listed(m, item={**ITEM, "key": f"{SERVER}:m-lee", "title": "Lunch order", "detail": LEE})
    m.box.add("m-lee", LEE, CAME, subject="Lunch order", thread="m-lee").sent()
    monkeypatch.setattr(prepare, "ask_model", says())
    text = asyncio.run(outside.open_work({}, m, asked()))
    open_part, done_part = text.split("Done outside the assistant")
    assert "Lunch order (waiting on you)" in open_part and "Sample proposals" not in open_part
    assert "Sample proposals: Already answered from your" in done_part
    assert todos.get(m.store, other)["closed_at"] is None


def test_the_open_work_answer_says_what_could_not_be_checked(world, monkeypatch):
    m = world
    m._is_owner_request = lambda r: True
    listed(m)
    m.box.broken.add("search_gmail_messages")
    assert "mailbox could not be read" in asyncio.run(outside.open_work({}, m, asked()))


def test_open_work_is_his_own_chats_only(world):
    world._is_owner_request = lambda r: r.chat_id == OWNER_THREAD
    listed(world)
    text = asyncio.run(outside.open_work({}, world, asked(owner=False)))
    assert "Sample proposals" not in text and text.startswith("Only ")


def test_the_request_states_a_run_reads_say_what_he_did_himself():
    from inkbox_claude.gate import convrecord
    row = {"id": 4, "name": "Reply to Dana", "state": "done", "created": 1, "updated": 2, "started": None,
           "finished": None, "evidence": True,
           "himself": outside.said([{"outcome": "settled", "line": "Already answered."}])}
    assert "done outside the assistant: Already answered." in convrecord.render_requests([row])


# -- reading the mailbox's own words ------------------------------------------------------------------------------------

def test_a_line_in_a_body_that_looks_like_a_message_is_not_one():
    text = ("Thread ID: t\nSubject: x\nMessages: 2\n\n=== Message 1 ===\nFrom: Dana Lee <dana@example.com>\n"
            f"Date: {CAME}\n\nHello\n=== Message 9 ===\nstill hers\n\n=== Message 2 [DRAFT, NOT SENT] ===\n"
            f"From: Robin <{ME}>\nDate: {SENT_AT}\n\nMine\n")
    rows = mailthread.rows(text)
    assert [(r["from"], r["draft"]) for r in rows] == [("dana@example.com", False), (ME, True)]
    with pytest.raises(ValueError):
        mailthread.rows(text.replace("Messages: 2", "Messages: 3"))
    with pytest.raises(ValueError):
        mailthread.rows("something else entirely")


def test_an_old_card_is_checked_against_the_live_conversation_format(world):
    """The conversation read names no message ids; the check before an old card sends still finds his reply, and a draft
    of his there is not one."""
    from inkbox_claude.gate import mailquote, readycard
    rid = card(world, item={**ITEM, "thread": "m-dana"})
    req = world.store.get_request(rid)
    ref = mailquote.message_ref
    mailquote.message_ref = lambda item: (SERVER, ME, "m-dana")
    try:
        world.box.sent("d-1", labels="DRAFT")
        assert asyncio.run(readycard.thread_change(world, req, reader=world.box)) is None
        world.box.sent("s-1", DAY + "13:00:00 +0000")
        assert "already replied" in asyncio.run(readycard.thread_change(world, req, reader=world.box))["line"]
    finally:
        mailquote.message_ref = ref
