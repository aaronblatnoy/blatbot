"""A blocked goal comes to the owner (2026-12-14): blocked goals sat silent behind blocker lines like "no tool
here can ...". Now a goal blocked on something only he has or decides becomes one question to
him on Telegram: one complete sentence, concrete answers as buttons, and Drop this goal; never "I can't",
never steps for him. Asked once per distinct blocker, at most one goal question per heartbeat; a next step
the assistant can take itself is offered as a suggested task instead; his answer goes back to the goal
through the event inbox. The model is a stub; every person and goal here is fictional."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, goalbeat, goals, goalwork, ownerroute, settings
from inkbox_claude.gate import suggestions as sg
from tests.test_goalbeat import manager  # noqa: F401 - the fixture
from tests.test_goalbeat import goal as make_goal

BLOCKER = "No moving company chosen and no tool here can book a mover or get a quote."
QUESTION = "Which moving company should I book for the office move?"
CHOICES = ["Acme Movers", "Globex Moving", "Initech Hauling"]


def _model(answer, calls=None):
    async def call(system, prompt):
        if calls is not None:
            calls.append(json.loads(prompt))
        return json.dumps(answer)
    return call


def blocked(m, title="Move into the new office", blocker=BLOCKER, **kw):
    g = make_goal(m, title=title, outcome=f"{title}: done", not_yet=f"{title}: not yet", **kw)
    goals._set(m.store, g["id"], status="blocked", blocker=blocker)
    return goals.get(m.store, g["id"])


def run(coro):
    return asyncio.run(coro)


def test_a_goal_blocked_on_his_choice_becomes_one_question_with_drop(manager, monkeypatch):
    g = blocked(manager)
    calls = []
    monkeypatch.setattr(goals, "ask_model", _model({"who": "owner", "question": QUESTION, "choices": CHOICES}, calls))
    out = run(goalbeat.ask_blocked(manager))
    assert out["result"] == "asked", out
    assert calls and calls[0]["blocker"] == BLOCKER
    manager.send_to_approver.assert_called_once()
    text = manager.send_to_approver.call_args.args[0]
    kw = manager.send_to_approver.call_args.kwargs
    assert kw["ask"] == out["request"] and kw["channel"] == "telegram"
    assert QUESTION in text
    assert "1. Acme Movers\n2. Globex Moving\n3. Initech Hauling\n4. Drop this goal" in text
    req = manager.store.get_request(out["request"])
    assert req.state == goals.ASKED_STATE and req.status["choices"] == CHOICES
    after = goals.get(manager.store, g["id"])
    # The question replaces the blocker's own wording; its words are kept.
    assert after["blocker"] == QUESTION and after["blocker_detail"]["was"] == BLOCKER
    assert after["status"] == "blocked" and after["ask_request_id"] == req.id
    assert "no tool here" not in goals.next_step(after, manager.store)


def test_asked_once_per_blocker_and_one_question_per_beat(manager, monkeypatch):
    first = blocked(manager)
    second = blocked(manager, title="Keep the plants watered", blocker="The watering timer needs an account login.")
    calls = []
    monkeypatch.setattr(goals, "ask_model", _model({"who": "owner", "question": QUESTION, "choices": CHOICES}, calls))
    assert run(goalbeat.ask_blocked(manager))["result"] == "asked"
    # The same beat interval: no second goal question, and no model call spent on one.
    assert run(goalbeat.ask_blocked(manager))["result"] == "spaced"
    assert manager.send_to_approver.call_count == 1 and len(calls) == 1
    # A run reporting a question for the other goal in the same interval waits for the next beat.
    assert run(goalbeat.ask_once(manager, second, "Which login should I use for the watering timer?", ["The shared one", "A new one"])) is None
    assert goals.get(manager.store, second["id"])["blocker_detail"]["hint"]["question"].startswith("Which login")
    # The next interval: the other goal is asked; the first is not asked again about the same blocker.
    goalbeat._save_state(manager.store, last_question_at=time.time() - goalbeat.interval_s() - 1)
    out = run(goalbeat.ask_blocked(manager, now=time.time()))
    assert out["result"] == "asked" and out["goal"] == second["id"]
    assert calls[-1]["a run's question for him"]["question"].startswith("Which login")
    goalbeat._save_state(manager.store, last_question_at=0)
    assert run(goalbeat.ask_blocked(manager))["result"] == "none"
    assert manager.send_to_approver.call_count == 2
    # The same blocker reported again after the first question went out is not asked again.
    g = goals.get(manager.store, first["id"])
    assert goalbeat.blocker_key(g) == g["blocker_detail"]["asked"]["key"]


def test_his_answer_clears_it_and_a_new_blocker_is_asked_again(manager, monkeypatch):
    g = blocked(manager)
    monkeypatch.setattr(goals, "ask_model", _model({"who": "owner", "question": QUESTION, "choices": CHOICES}))
    rid = run(goalbeat.ask_blocked(manager))["request"]
    queued = []
    manager.queue_goal_event = lambda chat, key, meta, body="": queued.append(meta) or True
    out = run(goals.decide(manager, manager.store.get_request(rid), "2"))
    assert out["ok"]
    after = goals.get(manager.store, g["id"])
    assert after["status"] == "active" and after["blocker"] == "" and after["ask_request_id"] is None
    assert any("answered: Globex Moving" in str(n) for n in after.get("notes") or [])
    # The answer goes back to the goal through the event inbox, as the goal's own event.
    assert queued == [{"origin": "goal", "goal_id": g["id"], "request_id": rid, "answer": "Globex Moving",
                       "what": "your answer"}]
    verdict = run(goalwork.on_event(manager, queued[0]))
    assert verdict["run"] is False
    woken = goals.get(manager.store, g["id"])
    assert woken["look"]["wakes"][-1]["kind"] == "answered" and "Globex Moving" in woken["look"]["wakes"][-1]["why"]
    manager.execute.assert_not_called()
    # A different blocker later is a new question.
    goals._set(manager.store, g["id"], status="blocked", blocker="The building needs a signed move-in form.")
    goalbeat._save_state(manager.store, last_question_at=0)
    assert run(goalbeat.ask_blocked(manager))["result"] == "asked"


def test_drop_this_goal_drops_it(manager, monkeypatch):
    g = blocked(manager)
    monkeypatch.setattr(goals, "ask_model", _model({"who": "owner", "question": QUESTION, "choices": CHOICES[:2]}))
    rid = run(goalbeat.ask_blocked(manager))["request"]
    out = run(goals.decide(manager, manager.store.get_request(rid), "3"))     # 1 Acme, 2 Globex, 3 Drop
    assert out["ok"] and out["reply"].startswith("Dropped")
    assert goals.get(manager.store, g["id"])["status"] == "dropped"
    g2 = blocked(manager, title="Another goal", blocker="Which bank should hold it is not decided.")
    goalbeat._save_state(manager.store, last_question_at=0)
    rid2 = run(goalbeat.ask_blocked(manager))["request"]
    assert run(goals.decide(manager, manager.store.get_request(rid2), "Drop this goal"))["ok"]
    assert goals.get(manager.store, g2["id"])["status"] == "dropped"


@pytest.mark.parametrize("bad", [
    "I can't book a mover without a company, which one?",
    "No tool here can get a quote; which company?",
    "Go to the mover's site and fill in the form?",
    "Company?",
])
def test_a_question_that_says_what_cannot_be_done_or_gives_steps_is_never_sent(manager, monkeypatch, bad):
    g = blocked(manager)
    calls = []
    monkeypatch.setattr(goals, "ask_model", _model({"who": "owner", "question": bad, "choices": CHOICES}, calls))
    out = run(goalbeat.ask_blocked(manager))
    assert out["result"] == "looked", out
    manager.send_to_approver.assert_not_called()
    # Looked at once: not again for a day, so the model is not asked every beat.
    assert run(goalbeat.ask_blocked(manager))["result"] == "none" and len(calls) == 1
    assert goals.get(manager.store, g["id"])["blocker_detail"]["tried"]["key"] == goalbeat.blocker_key(g)


def test_a_step_the_assistant_can_take_is_offered_as_a_suggested_task(manager, monkeypatch):
    monkeypatch.setenv("GATE_SUGGESTIONS", "1")
    settings.invalidate()
    g = blocked(manager, blocker="Nobody has compared the moving companies yet.")
    step = {"who": "assistant", "title": "Compare moving companies for you",
            "text": "I will compare three moving companies on price and dates and send you a one-page table.",
            "task": "Compare three moving companies on price and dates for the office move and send me a one-page table.",
            "why": "the office move is waiting on a mover"}
    monkeypatch.setattr(goals, "ask_model", _model(step))
    out = run(goalbeat.ask_blocked(manager))
    assert out["result"] == "offered" and len(out["requests"]) == 1
    sid = out["requests"][0]
    kw = manager.send_to_approver.call_args.kwargs
    assert kw["ask"] == sid and kw["channel"] == "telegram" and kw["topic"] == "suggestions"
    req = manager.store.get_request(sid)
    assert req.state == sg.SUGGESTED and req.status[askcard.OFFER_TITLE] == step["title"]
    assert sid in [int(link["request_id"]) for link in goals.links(manager.store, g["id"])]
    assert goals.get(manager.store, g["id"])["ask_request_id"] is None      # no question was asked
    # Not offered again for the same blocker.
    assert run(goalbeat.ask_blocked(manager))["result"] == "none"


def test_nothing_is_sent_when_it_waits_on_time_or_someone_else(manager, monkeypatch):
    blocked(manager, blocker="Waiting for the landlord's reply, expected Friday.")
    monkeypatch.setattr(goals, "ask_model", _model({"who": "nobody"}))
    assert run(goalbeat.ask_blocked(manager))["result"] == "looked"
    manager.send_to_approver.assert_not_called()


def test_a_blocker_that_clears_by_itself_is_left_to_the_beat(manager, monkeypatch):
    g = blocked(manager, blocker="the deploy needs a token on the server")
    goals._set(manager.store, g["id"], blocker_detail={"clears_when": {"kind": "env", "name": "EXAMPLE_TOKEN"}})
    monkeypatch.setattr(goals, "ask_model", _model({"who": "owner", "question": QUESTION}))
    assert run(goalbeat.ask_blocked(manager))["result"] == "none"


def test_the_beat_ends_with_at_most_one_blocked_goal_looked_at(manager, monkeypatch):
    for i in range(3):
        blocked(manager, title=f"Goal number {i}", blocker=f"A choice number {i} is not made.")
    monkeypatch.setattr(goals, "ask_model", _model({"who": "owner", "question": QUESTION, "choices": CHOICES}))
    monkeypatch.setattr(goalbeat, "check_goal", _skip_check)
    out = run(goalbeat.beat(manager))
    assert out["blocked"]["result"] == "asked"
    assert manager.send_to_approver.call_count == 1


async def _skip_check(manager, g, now, **kw):
    return {"id": g["id"], "result": "skipped"}


def test_goal_runs_are_told_to_name_what_is_missing_not_what_cannot_be_done():
    assert 'never \\"no tool here can\\"' in goalbeat.RUN_RULES
    assert "never steps for him to follow" in goalbeat.RUN_RULES


# -- on his Telegram chat: the answers and Drop this goal are buttons -------------------------------

@pytest.mark.asyncio
async def test_on_telegram_the_answers_and_drop_are_buttons(tmp_path, monkeypatch):
    from tests.test_owner_channel import OWNER_TG, TG, build
    m, channel = build(tmp_path, monkeypatch)
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda mgr: True)
    monkeypatch.setenv("GATE_GOALS", "1")
    settings.invalidate()
    g = goals.create(m.store, title="Move into the new office", outcome="The office move is done")
    goals._set(m.store, g["id"], status="blocked", blocker=BLOCKER)
    rid = await goalbeat.ask_once(m, goals.get(m.store, g["id"]), QUESTION, CHOICES[:2])
    target, text, mode, meta = channel.sent[-1]
    assert (target, mode) == (TG, "telegram")
    labels = [b["text"] for row in meta["telegram_buttons"] for b in row]
    assert labels[:3] == ["Acme Movers", "Globex Moving", "Drop this goal"]
    assert "Drop this goal" not in telegram.visible(text)            # a button, not a line of text
    said = []

    async def answer_tap(cid, text=""):
        said.append(text)

    async def edit_message(chat_id, message_id, text, buttons=None, **kw):
        return None
    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit_message)
    tap = {"id": "cb-1", "from_id": OWNER_TG, "is_bot": False, "chat_id": OWNER_TG, "chat_type": "private",
           "message_id": meta.get("_msg") or "101", "text": "", "data": f"ask:{rid}:o2"}
    out = await askcard.tap(m, tap)
    assert out["result"] == "answered", out
    assert goals.get(m.store, g["id"])["status"] == "dropped"
