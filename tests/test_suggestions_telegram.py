"""Suggested tasks and proposed standing goals reach the owner on his Telegram chat with the bot as cards
(the owner's choice, 2026-12-14): the task named as the headline, the one sentence of what would be done,
one ↩ line of why, and its soft write / Skip. The action runs it as his own request, Skip dismisses it, exactly as "#id yes" /
"#id no" do. iMessage only when Telegram cannot reach him. A real manager on a throwaway store; the
channel is a recording stub, so nothing is sent anywhere. Fictional names only."""
from __future__ import annotations

import asyncio
import json
import re

import pytest

from tests.suggest_shape import plan_for, shaped

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, cardtemplates, goals, lookahead, notify, ownerroute, settings
from inkbox_claude.gate import suggestions as sg
from tests.test_owner_channel import IM, OWNER_TG, TG, build

IDEA = {"kind": "prep", "title": "Prep for your 2pm with Dana",
        "text": "Your 2pm with Dana is in 3h; I will pull your last emails with her into a one-page prep.",
        "task": "Make me a one-page prep for my 2pm with Dana from my email and calendar, and send it to me.",
        "why": "the 2pm with Dana on your calendar", "refs": ["event 2pm Dana"]}


@pytest.fixture(autouse=True)
def _quiet_world(monkeypatch):
    async def none(now):
        return {}
    monkeypatch.setattr(lookahead, "gather", none)
    for name in [spec[0] for spec in notify.TOPICS.values()] + [notify.ALL]:
        monkeypatch.delenv(name, raising=False)     # the switches as he has them: their defaults
    settings.invalidate()
    yield
    settings.bind(None)
    settings.invalidate()


def _model(items):
    async def call(system, prompt):
        return json.dumps({"suggestions": [shaped(i) for i in items], "quiet_reason": ""})
    return call


def _taps(monkeypatch):
    said, edited = [], []

    async def answer_tap(cid, text=""):
        said.append(text)

    async def edit_message(chat_id, message_id, text, buttons=None):
        edited.append((text, buttons))
    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit_message)
    return said, edited


def _tap(rid, choice, msg_id):
    return {"id": f"cb-{rid}-{choice}", "from_id": OWNER_TG, "is_bot": False, "chat_id": OWNER_TG,
            "chat_type": "private", "message_id": msg_id, "text": "", "data": f"ask:{rid}:{choice}"}


def _telegram(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda mgr: True)
    m.store.add_message("owner", "inbound", "what is on for today", "telegram")
    return m, channel


def _buttons(meta):
    return [(b["text"], b["callback_data"]) for row in meta.get("telegram_buttons") or [] for b in row]


@pytest.mark.asyncio
async def test_a_suggestion_is_a_card_on_his_telegram_chat(tmp_path, monkeypatch):
    m, channel = _telegram(tmp_path, monkeypatch)
    out = await sg.run_pass(m, "s1", model=_model([IDEA]))
    assert out["outcome"] == "sent"
    sid = out["sent"][0]
    assert len(channel.sent) == 1
    target, text, mode, meta = channel.sent[0]
    assert (target, mode) == (TG, "telegram")              # his own chat with the bot, nowhere else
    shown = telegram.visible(text)
    lines = [line for line in shown.split("\n") if line.strip()]
    assert lines[0] == "Suggested task: Prep for your 2pm with Dana"   # the task, named, is the headline
    assert lines[1] == "↩ the 2pm with Dana on your calendar"   # why
    assert len(lines) == 2                                   # it rests on nothing that came in: no original
    opened = telegram.visible(meta.get("card_more") or "")
    assert all(f"{i + 1}. {s}" in opened for i, s in enumerate(plan_for(IDEA)))   # the plan, numbered, behind More
    assert IDEA["text"] not in shown
    # The fixed row: the soft write it ends in (a prep is a file for him: Save), Edit, Skip, More (More unfolds
    # what it rests on and what the action would run).
    assert _buttons(meta) == [("Save", f"ask:{sid}:yes"), ("Edit", f"ask:{sid}:edit"), ("Skip", f"ask:{sid}:no"),
                              ("More", f"ask:{sid}:more")]
    assert IDEA["task"] in telegram.visible(meta.get("card_more") or "")
    assert meta.get("ask_request_id") == sid
    assert not re.search(r"#\d+", shown) and "Something I can do for you" not in shown
    # Never a pending ask: a bare yes elsewhere cannot pick it up.
    assert m.store.get_request(sid).state == sg.SUGGESTED


@pytest.mark.asyncio
async def test_yes_on_the_card_runs_it_as_his_own_request(tmp_path, monkeypatch):
    m, channel = _telegram(tmp_path, monkeypatch)
    said, edited = _taps(monkeypatch)
    ran = []

    async def fake_execute(req, notify=True, **kw):
        ran.append(req.id)
        return ""
    m.execute = fake_execute
    out = await sg.run_pass(m, "s1", model=_model([IDEA]))
    sid = out["sent"][0]
    msg_id = channel.sent[0][3].get("_provider_id") or "101"
    res = await askcard.tap(m, _tap(sid, "yes", msg_id))
    await asyncio.sleep(0)
    assert res["result"] == "approved", res
    req = m.store.get_request(sid)
    # The run ends at the write its button named (Save: a file for him, nothing sent).
    assert req.state == "approved" and req.prompt == sg.run_prompt(IDEA["task"], plan_for(IDEA)) + "\n\n" + \
        sg.END_AT["save"] and req.scopes
    assert ran == [sid] and sg.get(m.store, sid)["status"] == "accepted"
    assert said == ["Started"]


@pytest.mark.asyncio
async def test_no_on_the_card_dismisses_it_for_good(tmp_path, monkeypatch):
    m, channel = _telegram(tmp_path, monkeypatch)
    said, edited = _taps(monkeypatch)
    out = await sg.run_pass(m, "s1", model=_model([IDEA]))
    sid = out["sent"][0]
    res = await askcard.tap(m, _tap(sid, "no", "101"))
    assert res["result"] == "rejected", res
    assert sg.get(m.store, sid)["status"] == "dismissed"
    assert said == ["Dismissed"] and edited and edited[-1][0].endswith("Dismissed. Nothing was done.") and edited[-1][1] is None
    again = await sg.run_pass(m, "s2", model=_model([{**IDEA, "title": "Prep for Dana at 2"}]))
    assert again["outcome"] == "quiet" and len(channel.sent) == 1


@pytest.mark.asyncio
async def test_imessage_only_when_telegram_cannot_reach_him(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch, tg_chat=False)
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda mgr: False)
    m.store.add_message("owner", "inbound", "what is on for today", "imessage")
    out = await sg.run_pass(m, "s1", model=_model([IDEA]))
    assert out["outcome"] == "sent"
    assert [(t, mode) for t, _, mode, _ in channel.sent] == [(IM, "imessage")]
    text = channel.sent[0][1]
    # The same parts, as one text: the task and why (the plan stays in the record). No buttons, no "#id" line.
    assert text.split("\n\n") == ["Suggested task: Prep for your 2pm with Dana",
                                   "↩ the 2pm with Dana on your calendar"]
    assert "telegram_buttons" not in channel.sent[0][3]


@pytest.mark.asyncio
async def test_suggestions_reach_him_unless_he_turns_them_off(tmp_path, monkeypatch):
    assert notify.allowed("suggestions") is True          # on by default: an offer is an ask for his yes
    m, channel = _telegram(tmp_path, monkeypatch)
    monkeypatch.setenv("NOTIFY_SUGGESTIONS", "0")
    settings.invalidate()
    out = await sg.run_pass(m, "s1", model=_model([IDEA]))
    assert len(out["sent"]) == 1 and channel.sent == []    # made, kept on the console only
    rows = [r for r in m.store.console_outbox(50) if r.get("status") == notify.QUIET_STATUS]
    assert [r["target"] for r in rows] == ["quiet:suggestions"]


def test_the_headline_names_the_task_even_without_a_title(tmp_path, monkeypatch):
    m, _ = build(tmp_path, monkeypatch)
    item = {**IDEA, "title": ""}
    text = sg.card_for(7, item, "imessage")
    head = text.split("\n\n")[0]
    assert head and not cardtemplates.problem(head)
    assert head != "Something I can do for you"
    assert sg.card_for(7, IDEA, "imessage").split("\n\n")[0] == "Suggested task: Prep for your 2pm with Dana"


def test_the_model_is_asked_for_the_cards_title():
    assert '"title"' in sg.SYSTEM
    items, _ = sg.parse(json.dumps({"suggestions": [shaped(IDEA)], "quiet_reason": ""}))
    assert items[0]["title"] == "Prep for your 2pm with Dana"


@pytest.mark.asyncio
async def test_a_proposed_standing_goal_is_a_yes_no_card_too(tmp_path, monkeypatch):
    m, channel = _telegram(tmp_path, monkeypatch)
    said, edited = _taps(monkeypatch)
    monkeypatch.setenv("GATE_SUGGESTIONS", "1")
    monkeypatch.setenv("GOAL_PROPOSALS", "1")
    monkeypatch.setattr(goals, "enabled", lambda: True)
    settings.invalidate()
    proposal = {"title": "Inbox under a day", "outcome": "No work email waits more than a day unanswered",
                "metric": {"name": "unanswered work emails older than a day", "unit": "emails", "target": 0,
                           "direction": "at_most"},
                "read": {"kind": "env", "name": "EXAMPLE_COUNT"}, "current": 4,
                "why": "you asked about old emails twice this week"}

    async def model(system, prompt):
        return json.dumps({"proposals": [proposal]})

    async def no_context(manager, now):
        return {}
    monkeypatch.setattr(goals, "_proposal_context", no_context)

    async def no_check(manager, check):
        return {"ok": None, "value": None}
    monkeypatch.setattr(goals, "run_check", no_check)
    out = await goals.proposal_slot(m, "2026-12-14T09:00", model=model)
    assert out["outcome"] == "sent", out
    rid = out["sent"][0]
    target, text, mode, meta = channel.sent[0]
    assert (target, mode) == (TG, "telegram")
    lines = [line for line in telegram.visible(text).split("\n") if line.strip()]
    assert lines[0] == "Suggested task: Take on inbox under a day as a standing goal"
    assert lines[-1] == "↩ you asked about old emails twice this week"
    # Take on, Skip; More unfolds what taking it on means (its steps stay off the card at rest).
    assert _buttons(meta) == [("Take on", f"ask:{rid}:yes"), ("Skip", f"ask:{rid}:no"), ("More", f"ask:{rid}:more")]
    res = await askcard.tap(m, _tap(rid, "yes", "101"))
    assert res["result"] == "approved", res
    g = goals.get(m.store, int(m.store.get_request(rid).status["goal_proposal"]))
    assert g["status"] == "active" and said == ["Taken on"]
