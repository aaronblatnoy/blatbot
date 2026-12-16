"""The understanding step (gate/understand.py) on two short shapes of the owner's messages:

* a reaction of a word or two right after something was sent to him: the one decision says what is said, and what
  is said to a reaction is a few words at most, never an offer or a question;
* his next message after he tapped Comment on a proof and was asked for his words: it is his words on that proof,
  kept with it, whatever it asks for, never new work started here.

The model is never called: understand.ask_model is replaced by a fixed answer (or one read from the record it is
handed). Every name and message is invented. No network.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest

from inkbox_claude.gate import understand

from test_proof_review import OWNER, env, owner_meta, press, send_plain, the_item  # noqa: F401  (env is a fixture)
from test_understand import decision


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


def say(env, text):
    before = len(env.sent)
    asyncio.run(env.m.get(f"tg:{OWNER}").handle_inbound(text, "telegram", owner_meta()))
    return [t for _c, t, _m, _meta in env.sent[before:]]


# --- a reaction ----------------------------------------------------------------------------------------------

def test_a_reaction_gets_a_few_words_or_nothing_never_an_offer(env, model):
    send_plain(env)
    model["answer"] = decision(wants="nothing", reply="Glad it works.")
    assert say(env, "clean") == ["Glad it works."]
    model["answer"] = decision(wants="nothing",
                               reply="Got it. Anything else you want me to push or reschedule tonight?")
    assert say(env, "clean") == []
    model["answer"] = decision(wants="nothing", reply="")
    assert say(env, "clean") == []
    assert env.m.store.recent_requests() == [] and env.m.executor.ran == []


def test_a_longer_answer_is_still_sent_whole():
    assert understand.is_reaction_reply("Nice, glad it landed.")
    assert not understand.is_reaction_reply("Want me to send it to the team too?")
    assert not understand.is_reaction_reply("Glad that went out, the next one is due on Friday at noon as planned.")


# --- his words after a Comment tap ---------------------------------------------------------------------------

OPEN = re.compile(r"(S\d+) · his words on the proof (S\d+) \(he tapped Comment\)")


def test_his_next_message_after_comment_is_his_words_on_the_proof_even_when_it_asks(env, model, monkeypatch):
    from inkbox_claude.gate import proofreview
    # The proof came from a session, which takes his words in by itself.
    monkeypatch.setattr(proofreview, "_sender_words", lambda store, item: "the checkout session")
    send_plain(env)
    assert press(env, "Comment")
    seen = {}

    def answer(record_text):
        m = OPEN.search(record_text)
        seen["open"] = m.groups() if m else None
        # The model calls it new work about the question; the step keeps it as his words on the proof.
        return decision(wants="work", refers_to={"ref": m.group(1) if m else "", "what": "a screenshot"},
                        reads=[], name="Screenshot of the order list")
    model["answer"] = answer
    said = say(env, "send me a screenshot of the order list.")
    assert seen["open"] and seen["open"][0] != seen["open"][1]
    item = the_item(env)
    assert [c["text"] for c in item["comments"]] == ["send me a screenshot of the order list."]
    assert env.m.store.recent_requests() == [] and env.m.executor.ran == []
    assert said


def test_once_kept_the_question_is_closed_and_the_next_message_is_new(env, model):
    send_plain(env)
    assert press(env, "Comment")
    model["answer"] = lambda text: decision(
        wants="feedback", refers_to={"ref": OPEN.search(text).group(2)}, name="Make the button wider")
    say(env, "make the button wider")
    model["answer"] = lambda text: decision(wants="work", name="Calendar for tomorrow",
                                            open_shown=bool(OPEN.search(text)))
    say(env, "what's on my calendar tomorrow?")
    assert len(the_item(env)["comments"]) == 1
    assert not OPEN.search(model["calls"][-1])


def test_whatever_the_decision_calls_the_message_right_after_the_question_it_is_his_words(env, model, monkeypatch):
    from inkbox_claude.gate import proofreview
    monkeypatch.setattr(proofreview, "_sender_words", lambda store, item: "the checkout session")
    send_plain(env)
    assert press(env, "Comment")
    model["answer"] = decision(wants="nothing", reply="Cool.")
    said = say(env, "looks good, ship the phone layout too")
    assert [c["text"] for c in the_item(env)["comments"]] == ["looks good, ship the phone layout too"]
    assert "Cool." not in said and env.m.store.recent_requests() == []
