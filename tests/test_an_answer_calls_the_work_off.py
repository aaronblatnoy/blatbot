"""A question's answer that calls the work off ends it: no run, no acknowledgement, the card settled, the task closed and
one short line back. Whether an answer ends the work is data: marked by the question's writer, or by the reading step
for his own words. Every name is invented; no model, no network."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude.gate import askcard, dmfloor, ignoretask, otherbots, outcomes, replystyle

from test_convrecord import TG, owner_session
from test_sent_context import OWNER_TG, make_manager
from test_understand import decision, model, switch  # noqa: F401 - model is a fixture
from tests.quiet import until_quiet

CHOICES = ["Show the last 2 messages you sent out", "Show the lease letter's card", "Skip both open cards",
           "Nothing, sent by mistake"]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    dmfloor.reset()
    monkeypatch.setattr(dmfloor, "LATER_S", 0.01)


@pytest.fixture
def asked(tmp_path, monkeypatch, model):    # noqa: F811
    """His message brought the question, as the reading step asks it before any run."""
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")
    m.settled = []

    async def settle(manager, rid, line):
        m.settled.append((rid, line))
        return True
    monkeypatch.setattr(askcard, "settle", settle)
    model["answer"] = decision(wants="work", name="Clarify the last 2 command", reads=["web"],
                               ask={"question": "What would you like the last 2 to show?", "choices": CHOICES,
                                    "ends": ["nothing, sent by mistake", "Not one of them"]})
    asyncio.run(say(m, "last 2"))
    req = m.store.pending()[0]
    m.asked_id = req.id
    sent_before = len(sent)
    return m, sent, sent_before


async def say(m, text):
    s = owner_session(m)
    await s.handle_inbound(text, "telegram", dict(s.reply_meta))
    await until_quiet()


def closed_with_one_line(m, sent, before):
    req = m.store.get_request(m.asked_id)
    assert m.executor.ran == [] and req.state == "rejected"
    assert [t for _, t, *_ in sent[before:]] == ["Okay, ignored."]
    assert req.status.get(ignoretask.MARK) and not req.status.get("deferred")
    assert m.store.get_task(m.store.task_id_for_request(req.id))["state"] == ignoretask.CLOSED
    assert m.store.pending_followups(m.store.task_id_for_request(req.id)) == []


def test_the_question_keeps_which_of_its_answers_end_the_work(asked):
    m, _, _ = asked
    assert m.store.get_request(m.asked_id).status["ask"]["ends"] == ["Nothing, sent by mistake"]     # only real answers


def test_his_own_words_that_call_it_off_end_it(asked, model):    # noqa: F811
    m, sent, before = asked
    model["answer"] = decision(wants="answer_open_ask", refers_to={"ref": f"Q{m.asked_id}", "what": "the question"},
                               answer="Nothing, sent by mistake", ends=True)
    asyncio.run(say(m, "My mistake, ignore"))
    closed_with_one_line(m, sent, before)
    assert m.settled == [(m.asked_id, "Nothing, sent by mistake")]


def test_the_marked_button_ends_it(asked):
    m, sent, before = asked

    async def tap():
        out = await m.decide_request(m.asked_id, "answer", actor="Robin", source="telegram card", note=CHOICES[3])
        assert out["ok"] and out["state"] == "rejected"
        await until_quiet()
    asyncio.run(tap())
    closed_with_one_line(m, sent, before)


def test_any_other_answer_starts_the_work_without_naming_the_question(asked, monkeypatch, model):    # noqa: F811
    m, sent, before = asked
    m.SLOW_ACK_AFTER_S = 0.01
    monkeypatch.setenv("GATE_SLOW_ACK_AFTER_S", "0.01")
    slow = m.executor.run

    async def run(req, *a, **kw):
        await asyncio.sleep(0.06)
        return await slow(req, *a, **kw)
    m.executor.run = run
    model["answer"] = decision(wants="answer_open_ask", refers_to={"ref": f"Q{m.asked_id}", "what": "the question"},
                               answer=CHOICES[0])
    asyncio.run(say(m, "the first"))
    asyncio.run(asyncio.sleep(0.1))
    assert m.store.get_request(m.asked_id).state != "rejected"
    said = [t for _, t, *_ in sent[before:]]
    assert not any("Clarify" in t for t in said), said


def test_an_answer_that_is_not_marked_never_ends_the_work():
    from types import SimpleNamespace
    req = SimpleNamespace(status={"ask": {"options": ["Nothing for the garden", "Never mind"], "ends": ["Never mind"]}})
    assert askcard.answer_ends(req, "never mind.") and not askcard.answer_ends(req, "Nothing for the garden")
    assert not askcard.answer_ends(SimpleNamespace(status={"ask": {"options": ["Nothing"]}}), "Nothing")   # no marks


def test_a_runs_own_question_may_mark_them_too():
    assert "ends" in outcomes.ASK_SCHEMA["properties"]
    assert askcard.ending_options(["Send it", "Drop it"], ["drop it", "drop it", "Leave"]) == ["Drop it"]
    assert askcard.ending_options(["Send it"], "Send it") == []


# --- a run that goes on after his answer and ends with nothing to say --------------------------------------------------

def test_a_run_that_ends_quiet_after_his_answer_is_still_told(tmp_path):
    m, sent = make_manager(tmp_path)
    t = m.store.create_task("Lease letter")
    mid = m.store.add_message("owner", "inbound", "last 2", "telegram")
    r = m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Robin", mode="telegram", subject="",
                               original_message="last 2", summary="Lease letter", scopes=["web"], prompt="p",
                               state="running", task_id=t["id"], inbound_id=mid)
    m.store.add_message("owner", "outbound", "Which one?", "telegram", reply_to=mid, role="answer")
    assert dmfloor.said_for_request(m, r)                     # as before: its question counts as something said
    dmfloor.answered_question(r.id)
    m.store.set_state(r.id, "done", status={"ok": True, "quiet_reason": "nothing to do"})
    assert not dmfloor.said_for_request(m, r)
    assert asyncio.run(dmfloor.after_request(m, r.id)) == "done"
    assert len(sent) == 1


# --- the buttons ----------------------------------------------------------------------------------------------------

def test_an_answer_button_is_whole_or_a_whole_clause():
    rows = askcard.option_rows(7, CHOICES)
    labels = [b["text"] for r in rows for b in r]
    assert labels == ["Show the last 2 messages you sent out", "Show the lease letter's card", "Skip both open cards",
                      "Nothing, sent by mistake"]
    assert [b["callback_data"] for r in rows for b in r] == [f"ask:7:o{i}" for i in range(4)]
    assert [len(r) for r in rows] == [1, 1, 1, 1]                                 # each needs the width
    assert [len(r) for r in askcard.option_rows(7, ["Vanta", "Drata", "Secureframe", "No platform"])] == [2, 2]
    long = "Send the letter to the landlord today, and tell the agent it went out"
    assert replystyle.choice_label(long) == "Send the letter to the landlord today"
    assert not replystyle.choice_label("Go over every single thing we agreed with the old managing agent of the").endswith(" the")


# --- a command for another bot -----------------------------------------------------------------------------------------

@pytest.fixture
def bots(monkeypatch):
    from inkbox_claude import instance
    real = instance.private
    monkeypatch.setattr(instance, "private", lambda mod, key, default="": [
        {"name": "the rota bot", "commands": ["/rota", "swap"]}, {"name": "", "commands": ["/x"]}, "junk"]
        if (mod, key) == ("otherbots", "bots") else real(mod, key, default))


def test_a_command_for_another_bot_gets_one_line_and_starts_nothing(tmp_path, monkeypatch, bots, model):    # noqa: F811
    m, sent = make_manager(tmp_path)
    switch(monkeypatch, "on")
    asyncio.run(say(m, "/rota 2"))
    assert [t for _, t, *_ in sent] == ["That looks meant for the rota bot. I did nothing with it."]
    assert model["calls"] == [] and m.store.recent_requests() == [] and m.executor.ran == []


def test_only_a_listed_command_at_the_start_counts(bots):
    assert otherbots.line_for("/ROTA") and otherbots.line_for("/rota@the_rota_bot 2") and otherbots.line_for("/swap tue")
    for text in ("what does /rota do?", "/rotary", "rota 2", "", "/", "/x"):
        assert otherbots.line_for(text) == "", text


def test_with_no_bots_listed_nothing_changes():
    assert otherbots.line_for("/rota 2") == ""
