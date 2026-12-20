"""After Edit on a card, his next message there is the change (gate/cardedit.py), and a message of his never ends
with nothing (gate/manager.py: _never_silent).

* While the card's question ("Changes?") is the last thing said in his chat, his next message is the edit of that
  card with no judgment and no time limit, whatever it says, unless it is a reply on some other message.
* When other things were said in between, the older judgment decides (understanding off), or the understanding step
  reads the message with the open question in its record (on).
* A fixed handler that keeps a message and declines it hands it to the understanding step, not the older chain.
* A message of his that ends with no reply, no card and no run gets one short line, and an error in the log.

The model and the judgment are stubs; every name and message is invented. No network.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import convrecord, understand
from inkbox_claude.gate.router import RouterOutput

from test_convrecord import TG, his_message, owner_session
from test_sent_context import OWNER_TG, make_manager, sent_row
from test_understand import decision

CARD_WORDS = "Email each of the four vendors to confirm Friday's pickup"


class Judge:
    """The answer judgment: one score for every message."""

    def __init__(self, score):
        self.score, self.calls = score, []

    async def judge_answers(self, *, message, questions, history=None):
        self.calls.append((message, [q["question"] for q in questions]))
        return {q["key"]: self.score for q in questions}


def card_waiting_for_its_change(m, *, tapped_ago=6.0):
    """A pending card in his chat whose Edit he tapped `tapped_ago` seconds ago; the card itself went out earlier."""
    task = m.store.create_task("Vendor pickup emails")
    req = m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner", mode="telegram",
                                 subject="", original_message="email the vendors", summary=CARD_WORDS,
                                 scopes=["web"], prompt="p", state="pending", task_id=task["id"])
    m.store.set_state(req.id, "pending", status={"held_message": {"label": CARD_WORDS},
                                                 "card_edit_at": time.time() - tapped_ago})
    sent_row(m, "owner", f"tg:{OWNER_TG}", CARD_WORDS, ago=tapped_ago + 120, kind="approval",
             meta={"ask_request_id": req.id}, pid=f"tg:{OWNER_TG}:55")
    return m.store.get_request(req.id)


def edits_made(m):
    return [c for c in m.decide_request.call_args_list if c.args[1:2] == ("edit",)]


@pytest.fixture
def owner(tmp_path, monkeypatch):
    from inkbox_claude.gate import goals, suggestions
    monkeypatch.setattr(goals, "handle_owner_text", AsyncMock(return_value=False))
    monkeypatch.setattr(suggestions, "handle_reply", AsyncMock(return_value=False))
    m, sent = make_manager(tmp_path)
    m.handle_task_command = AsyncMock(return_value=False)
    m.decide_request = AsyncMock(return_value={"ok": True})
    m.sent = sent
    return m


def handle(m, s, text):
    s.inbound_id = his_message(m, text, ago=0.5)
    return asyncio.run(m.handle_approver_command(s, text))


# --- the next message is the change -----------------------------------------------------------------------

def test_his_next_message_after_the_tap_is_the_edit_whatever_a_judgment_would_say(owner):
    req = card_waiting_for_its_change(owner)
    owner.answer_judge = Judge(0.17)
    assert handle(owner, owner_session(owner), "draft, don't send.")
    assert owner.answer_judge.calls == []
    call = edits_made(owner)[0]
    assert call.args[0] == req.id and call.kwargs["note"] == "draft, don't send."
    assert "card_edit_at" not in owner.store.get_request(req.id).status


def test_there_is_no_time_limit_while_the_question_is_the_last_thing_said(owner):
    req = card_waiting_for_its_change(owner, tapped_ago=3 * 3600)
    owner.answer_judge = None
    assert handle(owner, owner_session(owner), "make it shorter")
    assert edits_made(owner)[0].args[0] == req.id


def test_a_reply_on_some_other_message_is_about_that_message(owner):
    card_waiting_for_its_change(owner)
    owner.answer_judge = Judge(0.99)
    s = owner_session(owner, reply_to=f"tg:{OWNER_TG}:9999")
    assert not handle(owner, s, "draft, don't send.")
    assert edits_made(owner) == []


def test_a_reply_on_the_cards_own_message_is_the_edit_even_when_other_things_were_said(owner):
    req = card_waiting_for_its_change(owner)
    sent_row(owner, "owner", f"tg:{OWNER_TG}", "Something else came in.", ago=2)
    s = owner_session(owner, reply_to=f"tg:{OWNER_TG}:55")
    assert handle(owner, s, "draft, don't send.")
    assert edits_made(owner)[0].args[0] == req.id


def test_the_question_after_the_tap_is_never_something_said_after_it(owner):
    # The tap asks "Changes?" in its own message, a reply on the card (gate/editanswer.py): his next message is still
    # the edit, with no judgment.
    req = card_waiting_for_its_change(owner)
    sent_row(owner, "owner", f"tg:{OWNER_TG}", "Changes?", ago=3, meta={"card_edit_question": req.id},
             pid=f"tg:{OWNER_TG}:56")
    owner.answer_judge = Judge(0.1)
    assert handle(owner, owner_session(owner), "make it shorter")
    assert owner.answer_judge.calls == [] and edits_made(owner)[0].args[0] == req.id


def test_a_reply_on_the_question_is_the_edit_even_when_other_things_were_said(owner):
    req = card_waiting_for_its_change(owner)
    sent_row(owner, "owner", f"tg:{OWNER_TG}", "Changes?", ago=4, meta={"card_edit_question": req.id},
             pid=f"tg:{OWNER_TG}:56")
    sent_row(owner, "owner", f"tg:{OWNER_TG}", "Something else came in.", ago=2)
    s = owner_session(owner, reply_to=f"tg:{OWNER_TG}:56")
    assert handle(owner, s, "draft, don't send.")
    assert edits_made(owner)[0].args[0] == req.id


def test_something_sent_after_the_tap_means_the_message_is_judged_again(owner):
    req = card_waiting_for_its_change(owner)
    sent_row(owner, "owner", f"tg:{OWNER_TG}", "Pulled the numbers you asked for.", ago=2)
    owner.answer_judge = Judge(0.1)
    assert not handle(owner, owner_session(owner), "draft, don't send.")
    assert owner.answer_judge.calls and edits_made(owner) == []
    assert owner.store.get_request(req.id).status.get("card_edit_at"), "the card keeps waiting for its change"
    owner.answer_judge = Judge(0.9)
    assert handle(owner, owner_session(owner), "make it shorter")
    assert edits_made(owner)[0].args[0] == req.id


def test_something_he_said_after_the_tap_means_the_message_is_judged_again(owner):
    card_waiting_for_its_change(owner, tapped_ago=30)
    his_message(owner, "also, what time is it in Lisbon", ago=10)
    owner.answer_judge = Judge(0.1)
    assert not handle(owner, owner_session(owner), "draft, don't send.")
    assert owner.answer_judge.calls and edits_made(owner) == []


def test_an_old_tap_with_things_said_since_is_not_the_edit(owner):
    card_waiting_for_its_change(owner, tapped_ago=3 * 3600)
    sent_row(owner, "owner", f"tg:{OWNER_TG}", "Pulled the numbers you asked for.", ago=600)
    owner.answer_judge = Judge(0.99)
    assert not handle(owner, owner_session(owner), "draft, don't send.")
    assert owner.answer_judge.calls == [] and edits_made(owner) == []


# --- the understanding step -----------------------------------------------------------------------------------

@pytest.fixture
def model(monkeypatch):
    box = {"answer": decision(), "calls": []}

    async def fake(system, user, model_name):
        user = user if isinstance(user, str) else await user
        box["calls"].append(user)
        a = box["answer"]
        a = a(user) if callable(a) else a
        return (a if isinstance(a, str) else json.dumps(a)), 0.01
    monkeypatch.setattr(understand, "ask_model", fake)
    monkeypatch.setattr(understand, "observers", [])
    monkeypatch.setenv(understand.KNOB, "on")
    return box


def say(m, text, **meta):
    s = owner_session(m)
    s.reply_meta.update(meta)
    asyncio.run(s.handle_inbound(text, "telegram", dict(s.reply_meta)))
    return s


def test_the_step_leaves_the_edit_to_its_fixed_handler_only_while_the_question_is_last(owner, model):
    card_waiting_for_its_change(owner)
    s = owner_session(owner)
    assert understand.protocol(s, "draft, don't send.") == "the edit after an Edit tap"
    sent_row(owner, "owner", f"tg:{OWNER_TG}", "Pulled the numbers you asked for.", ago=2)
    assert understand.protocol(s, "draft, don't send.") == ""
    s2 = owner_session(owner, reply_to=f"tg:{OWNER_TG}:9999")
    assert understand.protocol(s2, "draft, don't send.") == ""


def test_through_the_whole_turn_the_edit_after_the_tap_is_taken_and_the_step_is_not_asked(owner, model):
    req = card_waiting_for_its_change(owner)
    say(owner, "draft, don't send.")
    assert model["calls"] == []
    assert edits_made(owner)[0].args[0] == req.id and edits_made(owner)[0].kwargs["note"] == "draft, don't send."


def test_the_record_shows_the_question_in_order_and_open(owner):
    req = card_waiting_for_its_change(owner, tapped_ago=300)
    sent_row(owner, "owner", f"tg:{OWNER_TG}", "Pulled the numbers you asked for.", ago=60)
    s = owner_session(owner)
    s.inbound_id = his_message(owner, "draft, don't send.", ago=1)
    rec = convrecord.build(s, "draft, don't send.")
    text = rec.render()
    assert text.index("Changes?") < text.index("Pulled the numbers you asked for.")
    assert f"Q{req.id} · a card he tapped Edit on" in text and "question: Changes?" in text
    assert rec.open_asks[0]["question"] == "Changes?"


def test_when_other_things_were_said_the_step_reads_it_and_a_decision_that_answers_edits_the_card(owner, model):
    req = card_waiting_for_its_change(owner)
    sent_row(owner, "owner", f"tg:{OWNER_TG}", "Pulled the numbers you asked for.", ago=2)
    owner.answer_judge = Judge(0.1)          # the older judgment would have said no
    model["answer"] = decision(refers_to={"ref": f"Q{req.id}", "what": "the card he tapped Edit on"},
                               wants="answer_open_ask", answer="edit: draft only")
    say(owner, "draft, don't send.")
    assert owner.answer_judge.calls == []
    assert f"Q{req.id} · a card he tapped Edit on" in model["calls"][0]
    call = edits_made(owner)[0]
    assert call.args[0] == req.id and call.kwargs["note"] == "draft, don't send."     # his words, not the rewording


def test_when_other_things_were_said_the_step_can_read_it_as_something_else_and_the_card_keeps_waiting(owner, model):
    req = card_waiting_for_its_change(owner)
    sent_row(owner, "owner", f"tg:{OWNER_TG}", "Pulled the numbers you asked for.", ago=2)
    model["answer"] = decision(wants="answer", reply="It is 9 in Lisbon.")
    say(owner, "what time is it in Lisbon")
    assert edits_made(owner) == []
    assert owner.store.get_request(req.id).status.get("card_edit_at")
    assert any(t == "It is 9 in Lisbon." for _, t, *_ in owner.sent)


# --- a fixed handler that declines hands the message to the step ----------------------------------------------

def test_a_typed_handle_the_handler_declines_is_read_by_the_step_not_the_chain(owner, model):
    task = owner.store.create_task("Vendor pickup emails")
    req = owner.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner", mode="telegram",
                                     subject="", original_message="x", summary=CARD_WORDS, scopes=["web"], prompt="p",
                                     state="pending", task_id=task["id"])
    owner.router.next = RouterOutput(reply="from the chain", request=None)
    model["answer"] = decision(wants="answer", reply="It is waiting on you.")
    say(owner, f"#{req.id} what is this waiting on")
    assert len(model["calls"]) == 1
    texts = [t for _, t, *_ in owner.sent]
    assert "It is waiting on you." in texts and "from the chain" not in texts


def test_with_the_step_off_the_declined_message_goes_to_the_chain_as_before(owner, monkeypatch):
    monkeypatch.setenv(understand.KNOB, "off")
    task = owner.store.create_task("Vendor pickup emails")
    req = owner.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner", mode="telegram",
                                     subject="", original_message="x", summary=CARD_WORDS, scopes=["web"], prompt="p",
                                     state="pending", task_id=task["id"])
    owner.router.next = RouterOutput(reply="from the chain", request=None)
    say(owner, f"#{req.id} what is this waiting on")
    assert "from the chain" in [t for _, t, *_ in owner.sent]


# --- never nothing ------------------------------------------------------------------------------------------------

def test_a_message_of_his_the_chain_ends_with_nothing_for_gets_one_short_line_and_an_error(owner, monkeypatch, caplog):
    monkeypatch.setenv(understand.KNOB, "off")
    owner.router.next = RouterOutput(reply=None, request=None)
    with caplog.at_level(logging.ERROR):
        say(owner, "draft, don't send.")
    assert [t for _, t, *_ in owner.sent] == [owner.get(TG).NO_OUTCOME_LINE]
    assert any("ended with no reply, no card and no run" in r.getMessage() for r in caplog.records)


def test_a_message_that_got_a_reply_or_a_reaction_or_a_group_is_left_alone(owner, monkeypatch):
    monkeypatch.setenv(understand.KNOB, "off")
    owner.router.next = RouterOutput(reply="Noted, thanks.", request=None)
    say(owner, "thanks")
    assert [t for _, t, *_ in owner.sent] == ["Noted, thanks."]
    owner.sent.clear()
    owner.router.next = RouterOutput(reply=None, request=None)
    s = owner_session(owner)
    asyncio.run(s._never_silent("", 0))
    s.reply_meta["reaction"] = "like"
    asyncio.run(s._never_silent("a tapback", s.m.store.outbox_enqueued_count()))
    assert owner.sent == []


def test_the_understanding_step_choosing_nothing_still_answers_a_direct_message(owner, model):
    # A direct message always gets words back (gate/dmfloor.py): a "nothing" with no words is read once more and,
    # with none again, he hears the instance's plain line, once (the net below says nothing more).
    from inkbox_claude.gate import wording
    model["answer"] = decision(wants="nothing", reply="")
    say(owner, "ok thanks")
    assert [t for _, t, *_ in owner.sent] == [wording.still_here_line()]
