"""A question to him reads like a person asked it, and only an answer answers it (2026-12-12).

Two rules, with invented people:

* A question must be a sentence, not a list of nouns with a question mark. The question tool
  (ask_owner) sends a question that is not a sentence back to the
  run once, with the reason; a second one from the same run goes through as written and is logged, so he
  is never kept from being asked.
* Something else he asks in the same chat while a question waits is not its answer. A message answers a
  waiting question only
  when it answers it: a reply on the question's own message, a tap or a typed choice does; a reply on
  another message does not; anything else is judged (taskpick.judge_answers). A clear no is handled as a
  new message and the question stays open, answerable later; unclear, an error, a timeout or no judgment
  at all is today's rule (the message is the answer).

A stub stands in for the judgment; nothing reaches a network.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import askwords, executor, outcomes, permhook, replystyle, taskpick
from inkbox_claude.instance import ASSISTANT
from inkbox_claude.gate.router import RouterOutput, RouterRequest

from test_ask_poll import robin, make_manager, pending_ask, provider_id_of
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_email_card_whole import _owner_card, _tap_edit
from tests.test_prepare import make_request, manager, park  # noqa: F401
from tests.test_referent import owner, owner_session, run  # noqa: F401

FRAGMENT = "Dana Lee's email and the time on the 19th, for the invite?"
REWORDED = "What is Dana Lee's email, and what time on the 19th should the invite be?"
INVITE_Q = "What time on the 19th should the invite be, and what is Dana Lee's email?"
NEW_ASK = "send me a screenshot of the reports page on the admin site"


# ---------------------------------------------------------------------------------------------
# Part 1: a question is a sentence
# ---------------------------------------------------------------------------------------------

WELL_FORMED = [
    INVITE_Q,
    REWORDED,
    "Who should the budget summary go to?",
    "Which account should I use, the school one or the personal one?",
    "Which message of mine do you mean, the deck or the invoice?",
    "Which message of mine - the deck wait, the invoice one, or something else?",
    "What are you asking is speaking, exactly - a device, a bot, a call?",
    "Can you paste the prompt and name the company?",
    "Is it okay to share the folder with Omar?",
    "Should the invite go to both of them?",
    "What's the address for the dinner on Friday?",
    "Who is recording tomorrow?",
    "Where does the member list live, and what should I use to identify you?",
    "Want me to draft the reply to Omar?",
    "The review page is still not built. Start it now?",
    "The site needs a login before I can reach the page. What credentials should I use to sign in?",
    "<b>Planning call.</b> Who is recording tomorrow?",
    "Email Dana the agenda now?",
    "Forward the lease to the landlord?",
    f"Is the Planning group one that {ASSISTANT}'s number has not been added to yet?",
]

NOT_SENTENCES = {
    FRAGMENT: "no verb",
    "Recipient?": "no verb",
    "Omar's number, for the reminder?": "no verb",
    "Paste the final text of the note to Omar, and who else it should go to?": "tells him what to do",
    "Sign in to the school mail in a browser to let me search it, then tell me her address?": "tells him what to do",
    "Tell me the time for the invite?": "tells him what to do",
    "Share what, with whom?": "clipped",
    "I couldn't find a meeting yesterday, so which slides did you mean?": "what you tried",
    "Which meeting were the slides from, since I wasn't able to find them in your mail?": "what you tried",
    f"Which restaurant should {ASSISTANT} book for Friday, and for what time?": "calls you",
}


@pytest.mark.parametrize("question", WELL_FORMED)
def test_well_formed_questions_pass(question):
    assert askwords.not_a_sentence(question) == "", question


@pytest.mark.parametrize("question,why", list(NOT_SENTENCES.items()))
def test_fragments_commands_and_clipped_echoes_are_caught_with_the_reason(question, why):
    reason = askwords.not_a_sentence(question)
    assert why in reason, (question, reason)
    assert askwords.sentence_refusal(reason).startswith("Not asked. Your question is not a sentence: ")


def test_a_short_choice_is_fine_when_its_answers_are_buttons():
    assert askwords.not_a_sentence("Morning or afternoon?", ["Morning", "Afternoon"]) == ""
    assert "no verb" in askwords.not_a_sentence("Morning or afternoon?")
    # buttons do not excuse a list of nouns that is not a choice
    assert "no verb" in askwords.not_a_sentence(FRAGMENT, ["dana@example.com"])


def _ask(req, question, options=None):
    args = {"question": question, "kind": "input"}
    if options:
        args["options"] = options
    return permhook.decide(req, outcomes.ASK_TOOL, args, {outcomes.ASK_TOOL}, from_owner=True, protected=[],
                           manager=None, confirm_sends=False, owner_handle=None)


def test_a_fragment_is_sent_back_once_with_the_reason_and_the_reworded_one_is_asked(monkeypatch):
    monkeypatch.setattr(outcomes, "ask_enabled", lambda: True)
    askwords._FRAGMENT_REFUSED.clear()
    req = SimpleNamespace(id=4101, status={}, schedule_id=None)
    decision, reason, kind = _ask(req, FRAGMENT)
    assert (decision, kind) == ("deny", "ask")
    assert reason.startswith("Not asked. Your question is not a sentence: it has no verb")
    assert "ask_owner again" in reason
    assert _ask(req, REWORDED)[0] == "defer"


def test_a_second_fragment_from_the_same_run_goes_through_and_is_logged(monkeypatch, caplog):
    monkeypatch.setattr(outcomes, "ask_enabled", lambda: True)
    askwords._FRAGMENT_REFUSED.clear()
    req = SimpleNamespace(id=4102, status={}, schedule_id=None)
    assert _ask(req, FRAGMENT)[0] == "deny"
    with caplog.at_level(logging.WARNING, logger="inkbox_claude.gate.permhook"):
        assert _ask(req, "Omar's number, for the reminder?")[0] == "defer"
    assert any("not a sentence after one rewording" in r.getMessage() for r in caplog.records)
    other = SimpleNamespace(id=4103, status={}, schedule_id=None)
    assert _ask(other, FRAGMENT)[0] == "deny", "each run gets its own one retry"


def test_every_run_is_told_how_a_question_reads():
    assert "HOW A QUESTION TO HIM READS" in askwords.RULE and askwords.RULE in replystyle.RULE
    for prompt in (executor.EXECUTOR_SYSTEM, executor.EXECUTOR_SYSTEM_OUTCOMES, executor.SCHEDULE_RUN_ENDINGS):
        assert "HOW A QUESTION TO HIM READS" in prompt
    assert "complete, natural sentence" in outcomes.ASK_DESCRIPTION
    assert REWORDED in outcomes.ASK_DESCRIPTION and REWORDED in askwords.RULE
    assert "complete, natural sentence" in outcomes.ASK_SCHEMA["properties"]["question"]["description"]
    assert "complete, natural sentences" in replystyle.RULE


# ---------------------------------------------------------------------------------------------
# Part 2: only an answer answers a question
# ---------------------------------------------------------------------------------------------

class Judge:
    """Stands in for taskpick.TaskPicker.judge_answers: p per open question from `score(message, q)`."""

    def __init__(self, score=None, *, error=None, delay=0.0):
        self.score = score or (lambda message, q: 0.9)
        self.error = error
        self.delay = delay
        self.calls = []

    async def judge_answers(self, *, message, questions, history=None):
        self.calls.append((message, [q["key"] for q in questions], [q["question"] for q in questions]))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return {q["key"]: self.score(message, q) for q in questions}


def asked(m, question=INVITE_Q, *, options=None, name="Dana Lee", summary="Invite Dana Lee for the 19th"):
    """A run of his that stopped to ask him `question`, posted in his chat as it is live."""
    req = pending_ask(m, name=name, sender="+15550100001", chat="robin", original=summary, summary=summary,
                      scopes=("calendar",), state="running")
    ask = {"question": question, "kind": "input"}
    if options:
        ask["options"] = options
    asyncio.run(m.handle_ask(req, {"ok": False, "ask": ask,
                                   "deferred": {"kind": "ask", "id": f"call-{req.id}", "session_id": "s"}}))
    return m.store.get_request(req.id)


def answered_with(m, req):
    fresh = m.store.get_request(req.id)
    return (fresh.status.get("deferred_decision") or {}).get("answer") if fresh.state == "approved" else None


def setup(tmp_path, judge=None):
    m, sent = make_manager(tmp_path)
    m.answer_judge = judge

    async def execute(_req, **kw):
        m.resumed.append(_req.id)
    m.resumed = []
    m.execute = execute
    return m, sent


def asks_posted(m, req):
    rows = m.store._db.execute("SELECT meta_json FROM outbox").fetchall()
    return sum(1 for r in rows if f'"ask_request_id": {req.id}' in (r["meta_json"] or ""))


def test_a_reply_on_the_questions_own_message_answers_it_without_asking_the_judgment(tmp_path):
    judge = Judge(lambda message, q: 0.0)
    m, _ = setup(tmp_path, judge)
    req = asked(m)
    asyncio.run(robin(m, "3pm, dana@example.com", reply_to_message_id=provider_id_of(m, req.id)))
    assert answered_with(m, req) == "3pm, dana@example.com"
    assert judge.calls == []


def test_a_reply_on_another_message_is_not_the_answer(tmp_path):
    judge = Judge(lambda message, q: 0.95)
    m, _ = setup(tmp_path, judge)
    req = asked(m)
    before = dict(m.store.get_request(req.id).status)
    asyncio.run(robin(m, "and this one too", reply_to_message_id="msg-elsewhere"))
    fresh = m.store.get_request(req.id)
    assert fresh.state == "pending" and fresh.status == before
    assert judge.calls == [] and m.router.calls, "it went on as a message of its own"


def test_a_new_request_starts_its_own_request_and_the_question_stays_open_and_answerable(tmp_path):
    judge = Judge(lambda message, q: 0.04 if "screenshot" in message else 0.93)
    m, sent = setup(tmp_path, judge)
    req = asked(m)
    before = dict(m.store.get_request(req.id).status)
    posted = asks_posted(m, req)
    m.router.next = RouterOutput(reply=None, request=RouterRequest(
        prompt="screenshot", scopes=["web"], summary="Screenshot of the reports page"))
    asyncio.run(robin(m, NEW_ASK))
    fresh = m.store.get_request(req.id)
    assert fresh.state == "pending" and fresh.status == before, "the question is left exactly as it was"
    assert asks_posted(m, req) == posted, "nothing re-sends the question"
    assert not any("Robin answered" in str(t) for _, t, _, _ in sent)
    assert m.router.calls, "it went on as a message of its own"
    others = [r for r in m.store.recent_requests(limit=20) if r.id != req.id]
    assert any(r.summary == "Screenshot of the reports page" for r in others), "it started its own request"
    assert judge.calls[0][2] == [INVITE_Q]
    # Later he does answer: it still works.
    asyncio.run(robin(m, "3pm on the 19th"))
    assert answered_with(m, req) == "3pm on the 19th"


@pytest.mark.parametrize("terse", ["3pm", "dana@example.com", "search my school email for it",
                                   "her address is in the roster", "the second"])
def test_a_terse_real_answer_is_still_the_answer(tmp_path, terse):
    m, _ = setup(tmp_path, Judge(lambda message, q: 0.9))
    req = asked(m)
    asyncio.run(robin(m, terse))
    assert answered_with(m, req) == terse


@pytest.mark.parametrize("judge", [
    Judge(lambda message, q: 0.4),                      # unclear
    Judge(error=RuntimeError("judgment down")),         # an error
    Judge(lambda message, q: None),                     # a reply without a usable score
], ids=["unclear", "error", "no-score"])
def test_unclear_or_failed_judgment_keeps_todays_rule(tmp_path, judge):
    m, _ = setup(tmp_path, judge)
    req = asked(m)
    asyncio.run(robin(m, NEW_ASK))
    assert answered_with(m, req) == NEW_ASK


def test_a_judgment_that_times_out_keeps_todays_rule(tmp_path, monkeypatch):
    monkeypatch.setattr(taskpick, "ANSWER_TIMEOUT_S", -1.95)    # the gateway waits 0.05 s
    m, _ = setup(tmp_path, Judge(lambda message, q: 0.0, delay=1.0))
    req = asked(m)
    asyncio.run(robin(m, NEW_ASK))
    assert answered_with(m, req) == NEW_ASK


def test_with_no_judgment_any_next_message_is_the_answer_as_before(tmp_path):
    m, _ = setup(tmp_path, None)
    req = asked(m)
    asyncio.run(robin(m, NEW_ASK))
    assert answered_with(m, req) == NEW_ASK


def test_a_typed_choice_answers_without_the_judgment(tmp_path):
    judge = Judge(lambda message, q: 0.0)
    m, _ = setup(tmp_path, judge)
    req = asked(m, "Which account should I send the invite from?", options=["School account", "Personal account"])
    asyncio.run(robin(m, "school account"))
    assert answered_with(m, req) == "school account" and judge.calls == []


def test_two_open_questions_a_message_answers_the_one_it_fits_and_a_reply_always_wins(tmp_path):
    email_q = "What is Dana Lee's email for the invite?"
    room_q = "Which room should the design review be in?"

    def score(message, q):
        if "@" in message:
            return 0.95 if q["question"] == email_q else 0.05
        return 0.9 if q["question"] == room_q else 0.1
    judge = Judge(score)
    m, _ = setup(tmp_path, judge)
    first = asked(m, email_q)
    second = asked(m, room_q, name="Omar Haddad", summary="Book the design review")
    asyncio.run(robin(m, "dana@example.com"))
    assert answered_with(m, first) == "dana@example.com"
    assert m.store.get_request(second.id).state == "pending"
    assert judge.calls[0][2] == [room_q, email_q], "newest first"
    # A reply on a question's message wins, whatever the judgment would say.
    third = asked(m, "What is Lena Park's email for the review?", name="Lena Park", summary="Email Lena")
    judge.calls.clear()
    asyncio.run(robin(m, "Room 4", reply_to_message_id=provider_id_of(m, third.id)))
    assert answered_with(m, third) == "Room 4" and judge.calls == []
    assert m.store.get_request(second.id).state == "pending"


def test_an_approval_card_waiting_for_its_edit_is_not_edited_by_an_unrelated_request(owner, monkeypatch):
    req = _owner_card(owner)
    _tap_edit(owner, req, monkeypatch)
    # Something else was said in his chat after the tap: the question is no longer the last thing said, so his
    # next message is judged (while it is the last thing said it is the edit, with no judgment: gate/cardedit.py).
    row = owner.store.add_outbox(f"tg:{OWNER_TG}", f"tg:{OWNER_TG}", "telegram", "Pulled the numbers.", {}, "reply")
    owner.store.set_outbox_state(row, "sent", provider_message_id=f"tg:{OWNER_TG}:77")
    owner.answer_judge = Judge(lambda message, q: 0.03 if "screenshot" in message else 0.92)
    owner.decide_request = AsyncMock(return_value={"ok": True})
    run(owner, owner_session(owner), NEW_ASK)
    assert not any(c.args[1:2] == ("edit",) for c in owner.decide_request.call_args_list)
    assert owner.store.get_request(req.id).status.get("card_edit_at"), "still waiting for its edit"
    assert owner.answer_judge.calls and "What should I change in this" in owner.answer_judge.calls[0][2][0]
    assert run(owner, owner_session(owner), "make it shorter")
    assert owner.decide_request.call_args.args == (req.id, "edit")
    assert owner.decide_request.call_args.kwargs["note"] == "make it shorter"


def test_an_edit_reply_on_another_message_is_not_the_edit(owner, monkeypatch):
    req = _owner_card(owner)
    _tap_edit(owner, req, monkeypatch)
    owner.answer_judge = Judge(lambda message, q: 0.99)
    owner.decide_request = AsyncMock(return_value={"ok": True})
    run(owner, owner_session(owner, reply_to=f"tg:{OWNER_TG}:9999"), NEW_ASK)
    assert not any(c.args[1:2] == ("edit",) for c in owner.decide_request.call_args_list)
    assert owner.store.get_request(req.id).status.get("card_edit_at") and owner.answer_judge.calls == []


def test_the_judgment_asks_one_question_per_open_question_and_reads_scores(monkeypatch):
    sent = {}

    class Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"answers": {"Q1": {"noul": 0.12}, "Q2": {"noul": 0.88}}}

    class Client:
        def __init__(self, timeout):
            sent["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers, json):
            sent["body"] = json
            return Resp()
    monkeypatch.setattr(taskpick.httpx, "AsyncClient", Client)
    picker = taskpick.TaskPicker(api_key="k", model="jev-test")
    out = asyncio.run(picker.judge_answers(message="3pm", questions=[
        {"key": "Q1", "question": "Which room?", "about": "review"},
        {"key": "Q2", "question": "What time?", "about": "invite", "options": ["2pm", "3pm"]}]))
    assert out == {"Q1": 0.12, "Q2": 0.88}
    qs = sent["body"]["questions"]
    assert set(qs) == {"Q1", "Q2"} and all(q["type"] == "noul" for q in qs.values())
    assert qs["Q2"]["instructions"]["waiting_question"] == "What time?"
    assert qs["Q2"]["instructions"]["question"] == taskpick.ANSWER_QUESTION
    assert sent["timeout"] <= taskpick.ANSWER_TIMEOUT_S
    assert asyncio.run(taskpick.TaskPicker(api_key="").judge_answers(message="x", questions=[{"key": "Q1"}])) is None
