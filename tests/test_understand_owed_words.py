"""A message that expects words back is never met with silence (gate/understand.py, gate/convrecord.py).

The owner wrote to the assistant four times in a row in his private chat (is it alive, its name, a long "hello",
a loud greeting) and heard nothing: each was read as needing nothing, as thanks would be. Two things change:

* the record the decision reads says how many times he has written here since the assistant last said anything to
  him (convrecord.unanswered), and the guide says a message that expects words is an answer, however short;
* under the decision, a floor in code: when his last message here got no words back, this one is answered: the
  decision's reply as it is, else one more reading told words are owed, else one plain line from the instance's
  wording. Never in a group, and nothing is ever started by it.

The model is never called: understand.ask_model is replaced by fixed answers. Every name and message is invented.
No network.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from inkbox_claude.gate import convrecord, understand, wording

from test_convrecord import his_message, owner_session
from test_proof_review import OWNER, env, owner_meta, send_plain  # noqa: F401  (env is a fixture)
from test_sent_context import make_manager, sent_row
from test_understand import decision

TG = f"tg:{OWNER}"

# The four messages, each with the decision the model gave for it (wants "nothing", a reply that went on past its
# opening words), and the corrected decision.
INCIDENT = [
    ("Tilly u alive?", "Yep, I'm here. What do you need?"),
    ("Tilly?", "I'm here and up. Nothing is running right now. The reply to Dana is still unsent."),
    ("helooo????", "I'm here, sorry for the silence. Nothing is running right now."),
    ("HI TILLY!!!", "Hi, I'm here. Sorry I missed your earlier messages. What do you need?"),
]


@pytest.fixture
def model(monkeypatch):
    """The model's answers, in order (the last one repeats); every call's text is kept."""
    box = {"answers": [decision()], "calls": []}

    async def fake(system, user, model_name, **_kw):
        user = user if isinstance(user, str) else await user
        box["calls"].append(user)
        answers = box["answers"]
        a = answers[min(len(box["calls"]) - 1 - box.get("from", 0), len(answers) - 1)]
        return (a if isinstance(a, str) else json.dumps(a)), 0.01
    monkeypatch.setattr(understand, "ask_model", fake)
    monkeypatch.setattr(understand, "observers", [])
    monkeypatch.setenv(understand.KNOB, "on")
    return box


def answers(model, *given):
    model["answers"] = list(given)
    model["from"] = len(model["calls"])


def say(env, text):
    before = len(env.sent)
    asyncio.run(env.m.get(TG).handle_inbound(text, "telegram", owner_meta()))
    return [t for _c, t, _m, _meta in env.sent[before:]]


def unanswered_before(env, texts):
    """His earlier messages here, after the last thing sent to him, that got no words back."""
    s = env.m.get(TG)
    s.mode, s.reply_meta = "telegram", owner_meta()       # his own chat: the record keeps his messages as "owner"
    for i, text in enumerate(texts):
        mid = env.m.store.add_message(str(s.record_id), "inbound", text, "telegram")
        env.m.store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (time.time() + 0.001 * (i + 1), mid))
    env.m.store._db.commit()


def flat(texts):
    """What was said, as words: the send lays a longer message out in lines and bullets."""
    return [" ".join(str(t).replace("•", " ").split()) for t in texts]


def nothing_started(env):
    return env.m.store.recent_requests() == [] and env.m.executor.ran == []


# --- the incident ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("i", range(len(INCIDENT)))
def test_each_of_the_four_with_the_decision_it_got_now_gets_an_answer(env, model, i):
    send_plain(env)
    unanswered_before(env, [his for his, _ in INCIDENT[:i]])
    his, reply = INCIDENT[i]
    answers(model, decision(wants="nothing", reply=reply))
    said = say(env, his)
    if i == 0:
        # Nothing was owed yet: the reading as a reaction stands, cut to its opening words (never silence).
        assert said == [understand.few_words(reply)] and said[0]
    else:
        # His last message got no words back: the reply is sent as it is.
        assert flat(said) == [reply]
    assert len(model["calls"]) == 1
    assert nothing_started(env)


@pytest.mark.parametrize("i", range(len(INCIDENT)))
def test_with_the_corrected_decision_each_is_answered_whole(env, model, i):
    send_plain(env)
    unanswered_before(env, [his for his, _ in INCIDENT[:i]])
    his, reply = INCIDENT[i]
    answers(model, decision(wants="answer", reply=reply))
    assert flat(say(env, his)) == [reply]
    assert nothing_started(env)


def test_four_in_a_row_through_the_step_none_is_silent(env, model):
    send_plain(env)
    for his, reply in INCIDENT:
        answers(model, decision(wants="nothing", reply=reply))
        said = say(env, his)
        assert said and said[0]
    assert nothing_started(env)


# --- a real thanks still gets a few words or nothing --------------------------------------------------------

def test_a_thanks_after_an_answer_gets_a_few_words_or_nothing(env, model):
    send_plain(env)
    answers(model, decision(wants="nothing", reply="You're welcome! Want me to send it to the team too?"))
    assert say(env, "thanks") == ["You're welcome!"]
    answers(model, decision(wants="nothing", reply="Glad it works."))
    assert say(env, "perfect, thank you") == ["Glad it works."]
    # The thanks right after an answer that needs nothing: silence is fine, and nothing is asked again.
    answers(model, decision(wants="nothing", reply=""))
    calls = len(model["calls"])
    assert say(env, "great") == []
    assert len(model["calls"]) == calls + 1
    assert nothing_started(env)


# --- the count the decision is given -----------------------------------------------------------------------

LINE = "since you last said anything to him here"


@pytest.mark.parametrize("n,line", [(0, None), (1, "He has written once since you last said anything to him here."),
                                    (2, "He has written 2 times since you last said anything to him here."),
                                    (3, "He has written 3 times since you last said anything to him here.")])
def test_the_record_counts_his_messages_since_the_assistant_last_spoke_here(tmp_path, n, line):
    m, _ = make_manager(tmp_path)
    s = owner_session(m)
    his_message(m, "can you check the shop orders?", ago=900)
    sent_row(m, "owner", f"tg:{s.reply_meta['telegram_chat_id']}", "Three new orders came in this morning.", ago=800)
    for k in range(n):
        his_message(m, f"hello {k}?", ago=600 - k * 60)
    s.inbound_id = his_message(m, "hey?", ago=1)
    rec = convrecord.build(s, "hey?")
    text = rec.render()
    assert rec.unanswered == n
    if line is None:
        assert LINE not in text
    else:
        assert text.count(LINE) == 1
        new = text.split("=== HIS NEW MESSAGE")[1].split("===", 2)[-1]
        assert line in new.split("\n\n")[0]          # beside the message itself, not in the conversation


def test_a_tapback_and_a_tap_on_a_card_are_not_messages_waiting_for_words():
    item = lambda who, kind: convrecord.Item(at=time.time(), ref="M1", who=who, kind=kind, text="x")  # noqa: E731
    assert convrecord.unanswered([item("you", "reply"), item("he", "reaction"), item("decision", "tap")]) == 0
    assert convrecord.unanswered([item("he", "message"), item("you", "reply")]) == 0
    assert convrecord.unanswered([item("you", "reply"), item("he", "message"), item("he", "message")]) == 2
    assert convrecord.unanswered([item("he", "message")]) == 1


# --- the floor -----------------------------------------------------------------------------------------------

def test_with_no_reply_the_decision_is_asked_once_more_and_its_reply_is_sent(env, model):
    send_plain(env)
    unanswered_before(env, ["Tilly?"])
    answers(model, decision(wants="nothing", reply=""),
            decision(wants="answer", reply="I'm here. Nothing is running right now."))
    assert say(env, "helooo????") == ["I'm here. Nothing is running right now."]
    assert len(model["calls"]) == 2
    first, second = model["calls"]
    assert understand.OWED_NOTE not in first and second.rstrip().endswith(understand.OWED_NOTE)
    assert "He has written once since you last said anything to him here." in first
    assert nothing_started(env)


def test_when_both_readings_have_no_words_the_plain_line_is_sent(env, model):
    send_plain(env)
    unanswered_before(env, ["Tilly?", "helooo????"])
    answers(model, decision(wants="nothing", reply=""))
    line = wording.still_here_line()
    assert line
    assert say(env, "HI TILLY!!!") == [line]
    assert len(model["calls"]) == 2                  # asked once more, never a third time
    assert nothing_started(env)


def test_a_second_reading_that_asks_for_work_starts_nothing(env, model):
    send_plain(env)
    unanswered_before(env, ["Tilly?"])
    answers(model, decision(wants="nothing", reply=""),
            decision(wants="work", name="Check the shop orders", reply="", reads=["web"]))
    assert say(env, "hello?") == [wording.still_here_line()]
    assert nothing_started(env)


def test_a_promise_to_look_is_not_the_owed_words(env, model):
    send_plain(env)
    unanswered_before(env, ["Tilly?"])
    answers(model, decision(wants="nothing", reply="Let me check what is running and get back to you."),
            decision(wants="answer", reply="I'm here."))
    assert say(env, "hello?") == ["I'm here."]
    assert nothing_started(env)


def test_the_plain_line_is_the_instances_own_wording(monkeypatch):
    monkeypatch.setattr(wording, "_private", lambda module, key, default="": "Right here."
                        if (module, key) == ("wording", "still_here") else default)
    assert wording.still_here_line() == "Right here."
    monkeypatch.setattr(wording, "_private", lambda module, key, default="": default)
    assert wording.still_here_line() == "I'm here."


# --- groups --------------------------------------------------------------------------------------------------

def test_in_a_group_nothing_is_owed_and_the_step_does_not_read_it():
    record = SimpleNamespace(unanswered=3)
    group = SimpleNamespace(in_group=lambda: True, is_approver=lambda: True, mode="telegram")
    private = SimpleNamespace(in_group=lambda: False, is_approver=lambda: True, mode="telegram")
    assert not understand.words_owed(group, record)
    assert understand.words_owed(private, record)
    assert not understand.words_owed(private, SimpleNamespace(unanswered=0))
    assert not understand.eligible(group)            # the group rules keep the assistant quiet there, as before
