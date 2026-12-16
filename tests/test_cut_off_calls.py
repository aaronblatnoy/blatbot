"""A held call is never cut off by the gateway's own message, a reply never blames the owner for a stop he did not
order, and his own words about where a thing is come before what was just sent. Local stand-ins only."""
import asyncio

import pytest

from inkbox_claude.gate import convrecord, executor, understand
from test_convrecord import owner_session
from test_run_lifecycle import request
from test_sent_context import make_manager


def _first(stream, wait=1.0):
    async def go():
        return await asyncio.wait_for(stream.__anext__(), wait)
    return go


def _text(msg):
    return msg["message"]["content"]


def test_a_decision_resume_pushes_no_message_once_the_session_moves(monkeypatch):
    """The saved session carries on with the decided call by itself: nothing is pushed in beside it."""
    monkeypatch.setattr(executor, "DECISION_RESUME_GRACE_S", 5.0)

    async def go():
        q, moving = asyncio.Queue(), asyncio.Event()
        stream = executor.Executor._steerable_stream(None, 7, "continue", q, [], moving=moving)
        nxt = asyncio.ensure_future(stream.__anext__())
        await asyncio.sleep(0.05)
        assert not nxt.done()                      # nothing sent while it waits for the session to move
        moving.set()
        q.put_nowait("one more thing")
        first = await asyncio.wait_for(nxt, 1.0)
        q.put_nowait(None)
        rest = [m async for m in stream]
        return _text(first), rest

    first, rest = asyncio.run(go())
    assert first == "one more thing"               # his own later message still arrives
    assert rest == []                              # and "continue" never does


def test_a_decision_resume_sends_the_continuation_when_the_session_does_not_move(monkeypatch):
    monkeypatch.setattr(executor, "DECISION_RESUME_GRACE_S", 0.05)

    async def go():
        q = asyncio.Queue()
        stream = executor.Executor._steerable_stream(None, 7, "continue", q, [], moving=asyncio.Event())
        first = await asyncio.wait_for(stream.__anext__(), 1.0)
        q.put_nowait(None)
        return _text(first), [m async for m in stream]

    assert asyncio.run(go()) == ("continue", [])


def test_an_ordinary_run_still_gets_its_task_first():
    async def go():
        q = asyncio.Queue()
        stream = executor.Executor._steerable_stream(None, 7, "the task", q, [])
        first = await asyncio.wait_for(stream.__anext__(), 1.0)
        q.put_nowait(None)
        return _text(first), [m async for m in stream]

    assert asyncio.run(go()) == ("the task", [])


def test_the_run_is_told_a_cut_off_call_is_not_the_owner_speaking():
    assert "did not say it" in executor.RUN_ENDINGS
    assert executor.PARKED_REJECTION_TEXT.split(" the user")[0] in "wait for the user to tell you how to proceed"


PLAIN = ("Stopped as instructed. The three files were pulled from the mailbox, but the send could not be verified "
         "before you stopped the run, so nothing was posted to the chat.")
STYLED = ("Stopped as instructed — nothing was posted to the chat.\n\n• Three files were pulled.\n\n"
          "• That send could not be verified before you stopped the run.")


def test_a_reply_cannot_say_he_stopped_a_run_he_did_not_stop(tmp_path):
    m, sent = make_manager(tmp_path)
    s = owner_session(m)
    request(m, "failed", name="Send the attached pictures")
    rows = convrecord.request_states(s)
    assert convrecord.no_false_stop(PLAIN, rows) == (
        "The three files were pulled from the mailbox, but the send could not be verified, "
        "so nothing was posted to the chat.")
    assert convrecord.no_false_stop(STYLED, rows) == (
        "Nothing was posted to the chat.\n\n• Three files were pulled.\n\n"
        "• That send could not be verified.")
    asyncio.run(s.send_to_sender(PLAIN))
    assert "Stopped as instructed" not in sent[-1][1] and "you stopped" not in sent[-1][1]
    assert "nothing was posted to the chat" in sent[-1][1]


def test_a_stop_he_did_order_is_reported_as_it_was(tmp_path):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    req = request(m, "running", name="Send the attached pictures")
    m.store.cancel_request(req.id)
    rows = convrecord.request_states(s)
    assert convrecord.no_false_stop(PLAIN, rows) == PLAIN
    assert convrecord.no_false_stop(STYLED, rows) == STYLED


@pytest.mark.parametrize("text", [
    "I stopped the server as you asked.",
    "The build stopped before the tests ran.",
    "Nothing was posted. The mailbox send did not complete.",
    "It stopped as soon as the page loaded.",
    "Do you want it stopped?",
])
def test_the_stop_check_is_narrow(tmp_path, text):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    request(m, "failed")
    assert convrecord.no_false_stop(text, convrecord.request_states(s)) == text


def test_a_reply_that_is_only_the_false_claim_is_left_rather_than_emptied(tmp_path):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    request(m, "failed")
    assert convrecord.no_false_stop("Stopped as instructed.", convrecord.request_states(s)) == "Stopped as instructed."


def test_his_words_about_where_a_thing_is_come_before_what_was_just_sent():
    system = " ".join(understand.SYSTEM.split())
    assert "His own words about where the thing is come before that order" in system
    assert "is not the thing inside it" in system
    assert "never the only read for something that lives elsewhere" in system
    assert any("not something just sent that only shows the place" in " ".join(p.split())
               for p in understand.DEFAULT_PREFERENCES)


def test_a_proofs_record_says_what_its_pictures_show():
    """Several pictures of one piece of work carry only their captions; what they show comes from the proof."""
    from inkbox_claude.gate import proofreview
    item = {"caption": "Checkout drafts", "about": "Three pictures of the mail page, one per draft,\n each with its file attached.",
            "from": {"session": "drafts"}, "pictures": [{"caption": "First"}, {"caption": "Second"}]}
    for full in (False, True):
        lines = proofreview.context_lines(None, "tok", full=full, item=item)
        assert "shows: Three pictures of the mail page, one per draft, each with its file attached." in lines
    assert not any(l.startswith("shows:") for l in proofreview.context_lines(None, "tok", full=False,
                                                                           item={**item, "about": ""}))
