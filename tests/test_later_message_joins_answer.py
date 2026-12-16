"""A later message from the same sender, in the same chat, that arrives before the answer to
that sender's previous message has gone out, is part of that same piece of work: one answer
for both, never two. Into a run, the steer path takes it (unchanged); into an answer written
inline, the turn takes it in just before the answer would go out and answers again."""
import asyncio
import time

import pytest

from test_gate import approver_meta
from test_parallel_runs import finish, wait_for
from test_steer_judgment import GROUP, setup  # noqa: F401  (fixture)
from inkbox_claude.gate import manager as gm
from inkbox_claude.gate.inbox import Inbox
from inkbox_claude.gate.router import RouterOutput

FIRST = "would it make sense to turn the planner into a service that is always running?"
STATEMENT = "the planner could become a service that is always running"
SECOND = "which can be reached from several different apps and devices"
PRIVATE = ("robin", approver_meta())
IN_GROUP = ("tg:-100", dict(GROUP, sender="telegram:7"))


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def chat(setup, monkeypatch):
    """The manager driven through the durable inbox, with a fake clock and a fake answer writer.
    `arrive` names what lands in the inbox while the Nth answer is being written."""
    m, sent = setup
    monkeypatch.setenv("INBOX_SETTLE_SECONDS", "0")
    clock = Clock()
    monkeypatch.setattr(time, "time", clock)
    m.task_picker.action = False          # answered inline: no run
    inbox = Inbox(m.store, lambda chat_id, mode, meta: m.get(chat_id))
    state = {"routes": [], "arrive": {}, "ids": iter(range(1, 1000))}

    def submit(chat_id, text, meta, mode="imessage", at=None):
        if at is not None:
            clock.now = at
        n = next(state["ids"])
        return inbox.submit(chat_id, "test", str(n), mode, text, dict(meta, message_id=f"m{n}"))

    async def route(**kw):
        state["routes"].append(kw)
        if kw.get("action") is not False and 1 in m.executor.started:
            return RouterOutput(reply="On it.", task_title=kw.get("message", "Work"))
        later = state["arrive"].pop(len(state["routes"]), None)
        if later is not None:
            later()                        # arrives while this answer is being written
        await asyncio.sleep(0)
        return RouterOutput(reply=f"Answer: {kw['message']}", task=state.get("router_task"))
    m.router.route = route
    state.update(m=m, sent=sent, inbox=inbox, clock=clock, submit=submit)
    return state


def answers(state, chat_id):
    return [text for (cid, text, _mode, _meta) in state["sent"] if cid == chat_id]


def inbox_rows(m):
    with m.store._lock:
        return [dict(r) for r in m.store._db.execute("SELECT id, body, status FROM inbox_events ORDER BY id")]


async def drained(state, count):
    def done():
        rows = inbox_rows(state["m"])
        return len([r for r in rows if r["status"] in ("done", "failed", "open")]) >= count and not state["inbox"].tasks
    for _ in range(300):
        if done():
            return
        await asyncio.sleep(0.01)
    assert done(), (inbox_rows(state["m"]), [text for _c, text, _m, _x in state["sent"]])


@pytest.mark.parametrize("where", [PRIVATE, IN_GROUP], ids=["private", "group"])
def test_second_message_during_an_inline_answer_gets_one_answer(chat, where):
    chat_id, meta = where
    m = chat["m"]
    m.task_picker.steer_to(0)                      # set below to the turn's own inbound id
    start = chat["clock"].now

    def second():
        m.task_picker.steer_to(m.get(chat_id).inbound_id)
        chat["submit"](chat_id, SECOND, meta, at=start + 3.5)
    chat["arrive"][1] = second

    async def go():
        chat["submit"](chat_id, FIRST, meta, at=start)
        await drained(chat, 2)
        await chat["inbox"].close()
    asyncio.run(go())

    sent = answers(chat, chat_id)
    assert len(sent) == 1, sent
    assert FIRST in sent[0] and SECOND in sent[0]
    assert [r["status"] for r in inbox_rows(m)] == ["done", "done"]
    # The judgment was asked once, about the later message, with the answer being written as the work.
    call = m.task_picker.steer_calls[-1]
    assert len(m.task_picker.steer_calls) == 1 and call["message"] == SECOND
    assert call["runs"][0]["asked"] == FIRST and call["runs"][0]["seconds_since_last_message"] == 3.5
    # One inbound message holding both, answered once.
    session = m.get(chat_id)
    inbound = [r for r in m.store.history(session.record_id) if r["kind"] == "inbound"]
    assert [r["text"] for r in inbound] == [f"{FIRST}\n\n{SECOND}"]
    assert m.store.responses_to(session.inbound_id) == ["answer"]
    assert sorted(session.reply_meta["_inbox_event_ids"]) == [r["id"] for r in inbox_rows(m)]


def test_a_burst_fragment_joins_without_asking_the_judgment(chat):
    chat_id, meta = PRIVATE
    m = chat["m"]
    start = chat["clock"].now
    chat["arrive"][1] = lambda: chat["submit"](chat_id, "and for the weekend too", meta, at=start + 2)

    async def go():
        chat["submit"](chat_id, FIRST, meta, at=start)
        await drained(chat, 2)
        await chat["inbox"].close()
    asyncio.run(go())
    sent = answers(chat, chat_id)
    assert len(sent) == 1 and "and for the weekend too" in sent[0]
    assert m.task_picker.steer_calls == []


def test_same_two_messages_from_two_senders_get_two_answers(chat):
    chat_id, meta = IN_GROUP
    m = chat["m"]
    m.task_picker.steer_to(1)
    start = chat["clock"].now
    other = dict(meta, sender="telegram:8")
    chat["arrive"][1] = lambda: chat["submit"](chat_id, SECOND, other, at=start + 3.5)

    async def go():
        chat["submit"](chat_id, FIRST, meta, at=start)
        await drained(chat, 2)
        await chat["inbox"].close()
    asyncio.run(go())
    sent = answers(chat, chat_id)
    assert len(sent) == 2
    assert FIRST in sent[0] and SECOND not in sent[0]
    assert SECOND in sent[1] and FIRST not in sent[1]
    assert m.task_picker.steer_calls == []          # another person's words are never judged for joining
    assert [r["status"] for r in inbox_rows(m)] == ["done", "done"]


def test_a_later_message_judged_its_own_ask_gets_its_own_answer(chat):
    chat_id, meta = PRIVATE
    m = chat["m"]
    m.task_picker.parallel()
    start = chat["clock"].now
    chat["arrive"][1] = lambda: chat["submit"](chat_id, SECOND, meta, at=start + 3.5)

    async def go():
        chat["submit"](chat_id, FIRST, meta, at=start)
        await drained(chat, 2)
        await chat["inbox"].close()
    asyncio.run(go())
    sent = answers(chat, chat_id)
    assert len(sent) == 2
    assert FIRST in sent[0] and SECOND not in sent[0] and SECOND in sent[1]
    assert len(m.task_picker.steer_calls) == 1
    assert [r["status"] for r in inbox_rows(m)] == ["done", "done"]


def test_a_message_after_the_answer_went_out_gets_its_own_answer(chat):
    chat_id, meta = PRIVATE
    m = chat["m"]
    m.task_picker.steer_to(1)
    start = chat["clock"].now

    async def go():
        chat["submit"](chat_id, FIRST, meta, at=start)
        await drained(chat, 1)
        assert len(answers(chat, chat_id)) == 1
        chat["submit"](chat_id, SECOND, meta, at=start + 3.5)
        await drained(chat, 2)
        await chat["inbox"].close()
    asyncio.run(go())
    sent = answers(chat, chat_id)
    assert len(sent) == 2 and SECOND in sent[1] and FIRST not in sent[1]
    assert m.task_picker.steer_calls == []
    assert [r["status"] for r in inbox_rows(m)] == ["done", "done"]


def test_a_first_message_that_started_a_run_still_has_the_second_steered_in(chat):
    chat_id, meta = PRIVATE
    m = chat["m"]
    m.task_picker.action = True
    start = chat["clock"].now
    chat["arrive"][1] = lambda: chat["submit"](chat_id, "dugout", meta, at=start + 3.5)

    async def go():
        chat["submit"](chat_id, FIRST, meta, at=start)
        await drained(chat, 2)
        await wait_for(lambda: 1 in m.executor.started)
        # Taken into run #1: into its live session, or into its prompt when it had not started yet.
        assert ("dugout" in m.executor.started[1].prompt
                or any(rid == 1 and "dugout" in text for rid, text in m.executor.steers))
        assert m.store.get_request(2) is None
        assert not any(text.startswith("Answer:") and "dugout" in text for text in answers(chat, chat_id))
        await finish(m)
        await chat["inbox"].close()
    asyncio.run(go())
    assert [r["status"] for r in inbox_rows(m)] == ["done", "done"]


def test_a_stop_word_during_an_inline_answer_is_still_a_stop(chat):
    chat_id, meta = PRIVATE
    m = chat["m"]
    start = chat["clock"].now
    m.task_picker.action = True

    async def go():
        chat["submit"](chat_id, "Find a flight to Riverton", meta, at=start)
        await drained(chat, 1)
        await wait_for(lambda: 1 in m.executor.started)
        # A question answered inline alongside that run; "stop" lands while its answer is written.
        m.task_picker.action = False
        m.task_picker.parallel()
        chat["arrive"][len(chat["routes"]) + 1] = lambda: chat["submit"](chat_id, "stop", meta, at=start + 63.5)
        chat["submit"](chat_id, STATEMENT, meta, at=start + 60)
        await drained(chat, 3)
        await chat["inbox"].close()
        await finish(m)
    asyncio.run(go())
    sent = answers(chat, chat_id)
    answered = [s for s in sent if STATEMENT in s]
    assert len(answered) == 1 and "stop" not in answered[0].split(STATEMENT)[-1]
    assert all(c["message"] != "stop" for c in m.task_picker.steer_calls)
    assert m.store.get_request(1).state not in ("approved", "running")
    assert [r["status"] for r in inbox_rows(m)] == ["done", "done", "done"]


def test_a_single_message_is_answered_with_no_added_wait(chat):
    chat_id, meta = PRIVATE
    m = chat["m"]
    held = []
    real = gm.GateSession.hold_answer_for_later_messages

    async def timed(self):
        began = time.monotonic()
        await real(self)
        held.append(time.monotonic() - began)
    gm.GateSession.hold_answer_for_later_messages = timed
    try:
        async def go():
            began = time.monotonic()
            chat["submit"](chat_id, FIRST, meta)
            await wait_for(lambda: answers(chat, chat_id))
            took = time.monotonic() - began
            await drained(chat, 1)
            await chat["inbox"].close()
            return took
        took = asyncio.run(go())
    finally:
        gm.GateSession.hold_answer_for_later_messages = real
    assert len(answers(chat, chat_id)) == 1 and len(chat["routes"]) == 1
    assert m.task_picker.steer_calls == []
    assert len(held) == 1 and held[0] < 0.05
    assert took < 1.0


def task_rows(m):
    with m.store._lock:
        return [dict(r) for r in m.store._db.execute("SELECT id, title FROM tasks ORDER BY id")]


def task_lines(m, task_id):
    with m.store._lock:
        return [dict(r) for r in m.store._db.execute(
            "SELECT kind, text FROM task_events WHERE task_id=? ORDER BY id", (task_id,))]


@pytest.mark.parametrize("where", [PRIVATE, IN_GROUP], ids=["private", "group"])
def test_answered_again_the_turn_keeps_the_one_task_its_first_pass_created(chat, where):
    chat_id, meta = where
    m = chat["m"]
    # The first pass starts a new task for this work while answering inline (the router names
    # the task, then the picker's judgments are applied to it).
    m.router_defines_requests = True
    chat["router_task"] = "new"
    m.task_picker.event = {"kind": "asked_for_something", "kind_conf": 0.9, "waiting_on": "nobody",
                           "resolves_task": 0.0}
    before = {t["id"] for t in task_rows(m)}
    start = chat["clock"].now

    def second():
        m.task_picker.steer_to(m.get(chat_id).inbound_id)
        chat["submit"](chat_id, SECOND, meta, at=start + 3.5)
    chat["arrive"][1] = second

    async def go():
        chat["submit"](chat_id, FIRST, meta, at=start)
        await drained(chat, 2)
        await chat["inbox"].close()
    asyncio.run(go())

    assert len(answers(chat, chat_id)) == 1
    assert len(chat["routes"]) == 2                      # answered, held, answered again
    created = [t for t in task_rows(m) if t["id"] not in before]
    assert len(created) == 1, created
    lines = task_lines(m, created[0]["id"])
    said = " ".join(x["text"] for x in lines if x["kind"] == "inbound")
    assert FIRST in said and SECOND in said
    typed = [x["text"] for x in lines if x["kind"] == "asked_for_something"]
    assert len(typed) == 1 and FIRST in typed[0] and SECOND in typed[0]


def test_answered_again_the_turn_stays_on_the_task_its_first_pass_continued(chat):
    chat_id, meta = PRIVATE
    m = chat["m"]
    first = m.store.create_task("Planner service")
    other = m.store.create_task("Something else entirely")
    m.task_picker.choice = f"T{first['id']}"
    m.task_picker.event = {"kind": "asked_for_something", "kind_conf": 0.9, "waiting_on": "nobody",
                           "resolves_task": 0.0}
    before = {t["id"] for t in task_rows(m)}
    start = chat["clock"].now

    def second():
        m.task_picker.steer_to(m.get(chat_id).inbound_id)
        m.task_picker.choice = f"T{other['id']}"          # the second pass would pick another task
        chat["submit"](chat_id, SECOND, meta, at=start + 3.5)
    chat["arrive"][1] = second

    async def go():
        chat["submit"](chat_id, FIRST, meta, at=start)
        await drained(chat, 2)
        await chat["inbox"].close()
    asyncio.run(go())

    assert len(answers(chat, chat_id)) == 1
    assert {t["id"] for t in task_rows(m)} == before     # nothing new
    lines = task_lines(m, first["id"])
    said = " ".join(x["text"] for x in lines if x["kind"] == "inbound")
    assert FIRST in said and SECOND in said
    typed = [x["text"] for x in lines if x["kind"] == "asked_for_something"]
    assert len(typed) == 1 and SECOND in typed[0]
    assert task_lines(m, other["id"]) == []
