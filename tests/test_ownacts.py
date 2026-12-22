"""What the owner did himself on the connections other than mail (gate/ownacts.py), settled by the one step in
gate/outside.py. Each fact is exact or it is not used. A throwaway store and made-up names; nothing is read or sent."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude import accountledger
from inkbox_claude.gate import codework, feeds, feedspecs, outside, ownacts, schoolwork, todos
from inkbox_claude.gate.manager import OWNER_THREAD
from tests.test_outside import SERVER, handle, says, world  # noqa: F401

NOW = 1_800_000_000.0
WHEN = "2027-01-15T08:00:00+00:00"
CREATE = {"action": "create", "summary": "Vendor call", "start_time": "2027-01-20T16:15:00-05:00",
          "end_time": "2027-01-20T16:45:00-05:00"}


def ask(m, tool, args, *, words="An ask", **status):
    task = m.store.create_task(words, [])["id"]
    req = m.store.create_request(chat_id=OWNER_THREAD, sender="r", sender_name="Robin", mode="telegram", subject="",
                                 original_message=words, summary=words, scopes=[], prompt=words, state="pending",
                                 task_id=task)
    m.store.set_state(req.id, "pending", status={"confirm": {"tool": tool, "args": args}, **status})
    todos.sync(m.store)
    return req.id


def go(m, model=None, **kw):
    return asyncio.run(outside.check(m, model=model or says(), **kw))


def state(m, rid):
    return m.store.get_request(rid).state


@pytest.fixture
def cal(world, monkeypatch):                            # noqa: F811
    monkeypatch.setattr(feeds, "accounts", lambda calendar=False: [(SERVER, "robin@marlow.example")])
    seen = {"text": "No events found", "calls": []}

    async def call(tool, args):
        seen["calls"].append((tool, args))
        assert tool.endswith("__get_events"), tool
        return seen["text"]
    monkeypatch.setattr(feeds, "call", call)
    return seen


def shown(title="Vendor call", start="2027-01-20T16:15:00-05:00", creator="robin@marlow.example", details=""):
    return (f'Successfully retrieved 1 events:\n- "{title}" (Starts: {start} '
            f'[America/New_York; weekday: Wednesday; ISO weekday: 3], Ends: {start} [America/New_York])\n  Description: none\n'
            f"  Creator: <{creator}>\n  Organizer: <{creator}>\n  Attendee Details: {details}\n  ID: ev1 | Link: x")


# -- calendar --------------------------------------------------------------------------------------------------------

def test_an_event_he_made_himself_settles_the_card_that_would_have_made_it(world, cal):    # noqa: F811
    rid = ask(world, f"mcp__{SERVER}__manage_event", CREATE)
    cal["text"] = shown()
    model = says()
    got = go(world, model)
    assert [(r["outcome"], r["how"]) for r in got["rows"]] == [("settled", "event")]
    # His own ask: whether the event is all of it is asked, with his words.
    assert model.asked[0]["what he asked the assistant for"] == "An ask"
    assert model.asked[0]["what he did"] == "Already on your calendar."
    assert state(world, rid) == "done" and todos.entries(world.store) == []
    assert world.card_outcome.await_args.args == (rid, "Already on your calendar.")
    world.send_to_approver.assert_not_called()


@pytest.mark.parametrize("text", [
    "No events found", shown(title="Vendor call with Lee"), shown(start="2027-01-20T17:15:00-05:00"),
    shown(creator="dana@example.com")])
def test_another_event_settles_nothing(world, cal, text):                                   # noqa: F811
    rid = ask(world, f"mcp__{SERVER}__manage_event", CREATE)
    cal["text"] = text
    assert go(world)["rows"] == [] and state(world, rid) == "pending"


@pytest.mark.parametrize("args", [{**CREATE, "action": "update"}, {**CREATE, "start_time": "2027-01-20T16:15:00"},
                                  {**CREATE, "action": "delete", "event_id": "ev1"}])
def test_a_change_with_no_exact_fact_is_not_looked_at(world, cal, args):                    # noqa: F811
    rid = ask(world, f"mcp__{SERVER}__manage_event", args)
    assert go(world)["rows"] == [] and cal["calls"] == [] and state(world, rid) == "pending"


@pytest.mark.parametrize("answer, settles", [("accepted", True), ("declined", True), ("needsAction", False)])
def test_an_invitation_he_answered_himself(world, cal, answer, settles):                    # noqa: F811
    rid = ask(world, f"mcp__{SERVER}__manage_event", {"action": "rsvp", "event_id": "ev1", "response": "accepted"})
    cal["text"] = shown(creator="dana@example.com",
                        details=f"dana@example.com: accepted (organizer), robin@marlow.example: {answer}")
    go(world)
    assert (state(world, rid) == "done") is settles


def test_an_ask_of_his_that_names_more_than_the_event_stays_open(world, cal):               # noqa: F811
    rid = ask(world, f"mcp__{SERVER}__manage_event", CREATE, words="add the call and send Dana the agenda")
    cal["text"] = shown()
    assert go(world, says("part", "the agenda"))["rows"][0]["outcome"] == "part"
    assert state(world, rid) == "pending"


# -- pull requests -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("gh, deploy, want", [
    ("MERGED", "", "done"), ("CLOSED", "", "done"), ("OPEN", "", "pending"), ("MERGED", "make ship", "pending")])
def test_a_pull_request_merged_or_closed_elsewhere(world, monkeypatch, gh, deploy, want):   # noqa: F811
    async def answer(args, timeout=60):
        assert args[:2] == ["pr", "view"]                       # read only
        return 0, json.dumps({"state": gh})
    monkeypatch.setattr(codework, "_gh", answer)
    rid = ask(world, codework.MERGE_TOOL, {"repo": "acme/site", "pr": "https://github.com/acme/site/pull/12",
                                           "deploy": deploy})
    go(world)
    assert state(world, rid) == want
    if gh == "MERGED" and deploy:                               # half of it is done: said, and it stays open
        assert "deploy is still to do" in outside.said(world.store.get_request(rid).status["outside"])


def test_a_connection_that_does_not_answer_settles_nothing_and_is_named(world, monkeypatch):    # noqa: F811
    async def down(args, timeout=60):
        return 1, "no network"
    monkeypatch.setattr(codework, "_gh", down)
    rid = ask(world, codework.MERGE_TOOL, {"repo": "acme/site", "pr": "https://github.com/acme/site/pull/12"})
    assert go(world) == {"rows": [], "failed": ["pr"]} and state(world, rid) == "pending"


# -- chats ----------------------------------------------------------------------------------------------------------------

def chat_todo(m, key="101:55", kind="reply", source="telegram"):
    item = {"key": key, "title": "Dana: can you do Friday?", "detail": "Dana", "when": WHEN}
    return int(todos.log_arrival(m.store, source, item, kind=kind)["id"])


@pytest.fixture
def chats(world, monkeypatch):                          # noqa: F811
    monkeypatch.setattr(accountledger, "enabled", lambda: True)
    rows = []

    async def live(self, chat, after, limit, since=0):
        return [m for m in rows if m["chat"] == chat and m["id"] > after]
    monkeypatch.setattr(accountledger.SubprocessReader, "live", live)

    def add(mid, out, text, *, chat=101, minutes=5):
        rows.append({"chat": chat, "id": mid, "at": feeds.due_epoch(WHEN) + minutes * 60, "out": out, "text": text,
                     "sender_name": "Robin" if out else "Dana", "media": ""})
    return add


def test_his_own_reply_in_the_direct_chat_settles_it(world, chats):                          # noqa: F811
    tid = chat_todo(world)
    chats(56, True, "Friday works")
    model = says()
    assert go(world, model)["rows"][0]["outcome"] == "settled"
    assert model.asked[0]["what he sent"]["says"] == "Friday works"
    assert todos.get(world.store, tid)["closed_by"] == "outside"


def test_a_chat_reply_that_is_not_the_last_word_or_not_all_of_it_leaves_it_open(world, chats):   # noqa: F811
    tid = chat_todo(world)
    chats(54, True, "an earlier message of his", minutes=-5)
    assert go(world)["rows"] == []
    chats(56, True, "Friday works")
    chats(57, False, "And Saturday?", minutes=6)
    assert go(world)["rows"] == []                              # she wrote after him
    chats(58, True, "Let me check", minutes=7)
    assert go(world, says("part", "Saturday"))["rows"][0]["outcome"] == "part"
    assert todos.get(world.store, tid)["closed_at"] is None


def test_a_group_is_never_an_exact_fact_and_work_is_never_finished_by_words(world, chats):    # noqa: F811
    group, work = chat_todo(world, key="-1001:55"), chat_todo(world, key="101:50", kind="fix")
    chats(56, True, "On it")
    chats(56, True, "On it", chat=-1001)
    rows = go(world)["rows"]
    assert [r["outcome"] for r in rows] == ["open"] and rows[0]["unit"] == f"todo:{work}"
    assert all(todos.get(world.store, t)["closed_at"] is None for t in (group, work))


@pytest.mark.parametrize("last, people, settles", [
    ("Robin Vale: Friday works", "  handle: +15550100", True), ("can you do Friday?", "  handle: +15550100", False),
    ("Robin Vale: Friday works", "  with: Dana, Lee", False)])
def test_his_own_text_on_the_phone(world, monkeypatch, last, people, settles):                # noqa: F811
    from inkbox_claude.gate import hosttools, macmessages
    monkeypatch.setattr(hosttools, "mac_messages_enabled", lambda: True)
    monkeypatch.setattr(macmessages, "owner_name", lambda: "Robin Vale")
    monkeypatch.setattr(macmessages, "request", lambda op, args: {
        "ok": True, "text": f"1 most recent chat(s)\n- Dana  [iMessage]  id=+15550100  2027-01-15T08:20+00:00\n{people}\n"
                            f"  last: {last}"})
    tid = chat_todo(world, key="mac:+15550100:abc", source="mac_messages")
    go(world)
    assert (todos.get(world.store, tid)["closed_by"] == "outside") is settles


# -- coursework --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("entities, settles", [([{"submissions": [{"id": 1}]}], True), ([{"submissions": []}], False)])
def test_an_assignment_he_handed_in_himself(world, monkeypatch, entities, settles):            # noqa: F811
    key = schoolwork.assignment_key({"course_id": "7", "assignment_id": "9", "source": "dropbox"})
    schoolwork._seen(world.store, key, time.time() + 86400, time.time(), {"title": "Essay", "course_name": "History"})
    todos.sync(world.store)

    async def call(tool, args):
        assert tool == schoolwork.SUBMISSIONS_TOOL and args == {"course": "7", "assignment": "9"}
        return json.dumps({"data": {"entities": entities}})
    monkeypatch.setattr(feeds, "call", call)
    go(world)
    assert (schoolwork.row(world.store, key)["state"] == schoolwork.DONE) is settles
    assert (todos.entries(world.store) == []) is settles


def test_a_course_that_refuses_the_read_stays_open_is_named_and_does_not_fail_the_timer(world, monkeypatch):  # noqa: F811
    key = schoolwork.assignment_key({"course_id": "7", "assignment_id": "9", "source": "dropbox"})
    schoolwork._seen(world.store, key, time.time() + 86400, time.time(), {"title": "Essay", "course_name": "History"})
    todos.sync(world.store)
    said = {"text": '{"ok": false, "error": "permission_denied"}'}

    async def call(tool, args):
        return said["text"]
    monkeypatch.setattr(feeds, "call", call)
    assert go(world) == {"rows": [], "failed": ["coursework"]} and len(todos.entries(world.store)) == 1
    assert asyncio.run(outside.acts(world.store, call)) == []
    said["text"] = '{"ok": false, "error": "auth_required"}'
    with pytest.raises(ValueError):
        asyncio.run(outside.acts(world.store, call))


# -- through the loop ---------------------------------------------------------------------------------------------------------

def test_with_nothing_open_nothing_is_read(world, monkeypatch):                               # noqa: F811
    async def call(tool, args):
        raise AssertionError("nothing asks for this")
    assert asyncio.run(outside.acts(world.store, call)) == []


def test_it_enters_the_inbox_as_an_event_with_its_facts(world, monkeypatch):                  # noqa: F811
    m, gh = world, {"state": "OPEN"}

    async def answer(args, timeout=60):
        return 0, json.dumps(gh)
    monkeypatch.setattr(codework, "_gh", answer)
    f = feeds.Feeds(m)
    source = feeds.Source(feedspecs.DONE_ELSEWHERE, feeds.done_elsewhere)
    asyncio.run(f.poll(source, NOW))
    rid = ask(m, codework.MERGE_TOOL, {"repo": "acme/site", "pr": "https://github.com/acme/site/pull/12"})
    asyncio.run(f.poll(source, NOW + 1000))
    assert m.events == []
    gh["state"] = "MERGED"
    asyncio.run(f.poll(source, NOW + 2000, origin={"timer_id": 9, "source": source.name}))
    (args, _), = m.events
    assert args[5]["origin"]["timer_id"] == 9 and args[5]["source"] == feedspecs.DONE_ELSEWHERE
    fact, = args[5]["facts"]["items"].values()
    assert fact["state"] == "MERGED" and fact["ref"]["pr"].endswith("/pull/12")
    handle(m, says())
    assert state(m, rid) == "done"
    asyncio.run(f.poll(source, NOW + 3000))
    assert m.events == []


def test_a_fact_seen_before_its_item_opened_still_settles_it(world, monkeypatch):             # noqa: F811
    """The first look ever already finds it merged; a second card about the same pull request, made later, is settled
    by the same fact; one already judged is not raised again."""
    m = world

    async def answer(args, timeout=60):
        return 0, json.dumps({"state": "MERGED"})
    monkeypatch.setattr(codework, "_gh", answer)
    f = feeds.Feeds(m)
    source = feeds.Source(feedspecs.DONE_ELSEWHERE, feeds.done_elsewhere)
    args = {"repo": "acme/site", "pr": "https://github.com/acme/site/pull/12"}
    kept = ask(m, codework.MERGE_TOOL, {**args, "deploy": "make ship"}, words="merge and ship it")
    for i in range(2):
        rid = ask(m, codework.MERGE_TOOL, args, words=f"merge it, ask {i}")
        assert rid != kept
        asyncio.run(f.poll(source, NOW + i * 1000))
        assert len(m.events) == 1
        handle(m, says())
        assert state(m, rid) == "done" and state(m, kept) == "pending"
    asyncio.run(f.poll(source, NOW + 5000))
    assert m.events == []


def test_the_item_a_tap_moved_first_is_left_alone(world, monkeypatch):                        # noqa: F811
    async def answer(args, timeout=60):
        world.store.set_state(rid, "approved")
        return 0, json.dumps({"state": "MERGED"})
    monkeypatch.setattr(codework, "_gh", answer)
    rid = ask(world, codework.MERGE_TOOL, {"repo": "acme/site", "pr": "https://github.com/acme/site/pull/12"})
    go(world)
    assert state(world, rid) == "approved"
    world.card_outcome.assert_not_awaited()


def test_every_probe_only_reads():
    assert {feedspecs.WRITE_WORD.search(t) for t in ("get_events", "bs_my_submissions")} == {None}
    # Each is on the watcher's own list of reads, on every mailbox's connection: feeds.call runs nothing else.
    for server in [a["server"] for a in feedspecs.MAIL_ACCOUNTS] + [feedspecs.WORK_GOOGLE_SERVER]:
        assert f"mcp__{server}__get_events" in feeds.READ_TOOLS
    assert schoolwork.SUBMISSIONS_TOOL in feeds.READ_TOOLS
    assert set(ownacts.PROBES) == {"chat", "event", "pr", "coursework"}
