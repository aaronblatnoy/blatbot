"""Suggestions follow what comes up, not the clock (2026-12-14: more on a busy day, fewer or none on a quiet one).
Items a watched source brings are decided as they arrive by the one decision on arriving items (gate/arrive.py),
and an offer it makes goes out at once as a card; items arriving together are one card with an action per offer and one
No; an item is never decided twice; one sweep a day catches the rest; the fixed times drive nothing. A real manager on a throwaway store, a recording channel and a stub model. Fictional names only."""
from __future__ import annotations

import asyncio
import inspect
import json
import time
from datetime import datetime

import pytest

from tests.suggest_shape import shaped

from inkbox_claude import telegram
from inkbox_claude.gate import arrive, askcard, lookahead, notify, ownerroute, settings
from inkbox_claude.gate import suggestions as sg
from tests.arrive_shape import Model, answer, decision
from tests.suggest_shape import plan_for
from tests.test_owner_channel import OWNER_TG, TG, build

MAIL = {"key": "example-mail:m-1", "title": "Lease renewal terms",
        "detail": "Sam Rivera <sam@example.org>", "gist": "The new lease terms are attached for the renewal."}
INVITE = {"key": "example-cal:e-7", "title": "Budget review with Lee", "when": "tomorrow 2pm",
          "detail": "Lee Park", "gist": "Quarterly budget review"}
REPLY = {"kind": "reply", "title": "Draft the reply to Sam about the lease",
         "text": "Sam asked you to confirm the new lease terms by Friday; I will draft a reply for you to read.",
         "task": "Draft a reply to Sam Rivera confirming the lease terms and show it to me.",
         "why": "Sam's email about the lease", "refs": ["mail:example-mail:m-1"]}
PREP = {"kind": "prep", "title": "Prep for the budget review with Lee",
        "text": "Your budget review with Lee is tomorrow at 2pm; I will pull the numbers into a one-page prep.",
        "task": "Make me a one-page prep for my budget review with Lee tomorrow and send it to me.",
        "why": "the budget review on your calendar", "refs": ["calendar:example-cal:e-7"]}


# Two offers on one card are never about an email: an email's offer goes on a card of its own with its response in the
# body (gate/replydraft.py). The cards of several offers are shown with calendar items.
RSVP_ITEM = {"key": "example-cal:e-6", "title": "Lease walkthrough with Sam", "when": "Friday 10am",
             "detail": "Sam Rivera", "gist": "Walk through the renewed lease"}
# A reply is never one of several offers on one card either (gate/cardspec.py reply rules: it goes alone, with its
# draft): the first offer of a card of several is work that ends in a draft of his own, not a reply to someone.
RSVP = {**REPLY, "kind": "prep", "writes": ["draft"], "refs": ["calendar:example-cal:e-6"]}


@pytest.fixture(autouse=True)
def _world(monkeypatch):
    async def none(now):
        return {}
    monkeypatch.setattr(lookahead, "gather", none)
    for name in [spec[0] for spec in notify.TOPICS.values()] + [notify.ALL]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GATE_SUGGESTIONS", "1")
    # These tests are the decision and its offer cards: work first off (tests/test_ready_card.py has it on).
    monkeypatch.setenv("ARRIVE_WORK_FIRST", "0")
    settings.invalidate()
    yield
    settings.bind(None)
    settings.invalidate()


def _model(items, calls=None):
    async def call(system, prompt):
        if calls is not None:
            calls.append((system, prompt))
        return json.dumps({"suggestions": [shaped(i) for i in items], "quiet_reason": "nothing here needs you"})
    return call


def _manager(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda mgr: True)
    return m, channel


def _buttons(meta):
    return [(b["text"], b["callback_data"]) for row in meta.get("telegram_buttons") or [] for b in row]


def _taps(monkeypatch):
    said, edited = [], []

    async def answer_tap(cid, text=""):
        said.append(text)

    async def edit_message(chat_id, message_id, text, buttons=None):
        edited.append((text, buttons))
    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit_message)
    return said, edited


def _tap(rid, choice):
    return {"id": f"cb-{rid}-{choice}", "from_id": OWNER_TG, "is_bot": False, "chat_id": OWNER_TG,
            "chat_type": "private", "message_id": "101", "text": "", "data": f"ask:{rid}:{choice}"}


async def _arrive(m, items, offers, *, model=None, source="mail"):
    """Items arriving together, each decided as a card with the offer at its place (None: nothing)."""
    model = model or Model(answer([decision(it["key"], "card" if o else "nothing", offer=o)
                                   for it, o in zip(items, offers)]))
    out = await arrive.handle(m, source, [dict(i) for i in items], model=model)
    return {"outcome": "sent" if out["cards"] else "quiet", "sent": out["cards"], "calls": model.calls}


@pytest.mark.asyncio
async def test_an_item_that_is_a_task_is_offered_at_once(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    out = await _arrive(m, [MAIL], [REPLY])
    assert out["outcome"] == "sent" and len(out["sent"]) == 1
    system, prompt = out["calls"][0]
    assert "decide, ONCE" in system and "Lease renewal terms" in prompt
    target, text, mode, meta = channel.sent[0]
    assert (target, mode) == (TG, "telegram")
    assert telegram.visible(text).split("\n")[0] == "Suggested task: " + REPLY["title"]
    sid = out['sent'][0]
    # A card about an email: its write, Edit, Skip; everything is on it, so no More (gate/cardspec.py).
    assert _buttons(meta) == [("Draft", f"ask:{sid}:yes"), ("Edit", f"ask:{sid}:edit"), ("Skip", f"ask:{sid}:no")]
    # The same item again (a replay, a second poll): never decided twice, never offered twice.
    again = await _arrive(m, [MAIL], [REPLY])
    assert again["outcome"] == "quiet" and again["calls"] == [] and len(channel.sent) == 1


@pytest.mark.asyncio
async def test_nothing_on_a_quiet_batch(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    out = await _arrive(m, [MAIL], [None])
    assert out["outcome"] == "quiet" and channel.sent == []


@pytest.mark.asyncio
async def test_items_that_arrive_together_are_one_card_with_a_yes_for_each(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    said, edited = _taps(monkeypatch)
    ran = []

    async def fake_execute(req, notify=True, **kw):
        ran.append(req.id)
        return ""
    m.execute = fake_execute
    out = await _arrive(m, [RSVP_ITEM, INVITE], [RSVP, PREP], source="calendar")
    assert out["outcome"] == "sent" and len(out["sent"]) == 2
    first, second = out["sent"]
    assert len(channel.sent) == 1                               # one card, not two
    target, text, mode, meta = channel.sent[0]
    lines = [line for line in telegram.visible(text).split("\n") if line.strip()]
    # Each offer a suggested task of its own (gate/cardspec.py offers_card): its header, its source line; the plans
    # are behind More.
    assert lines[0] == f"Suggested task: {REPLY['title']}" and lines[1].startswith("↩ ")
    assert f"Suggested task: {PREP['title']}" in lines
    assert f"1. {plan_for(REPLY)[0]}" not in lines
    assert f"1. {plan_for(PREP)[0]}" in telegram.visible(meta.get("card_more") or "")
    labels = [label for label, _ in _buttons(meta)]
    assert labels[-2:] == ["Skip", "More"] and len(labels) == 4
    assert labels[0].startswith("Draft: ") and labels[1].startswith("Save: ")      # each offer's own soft write
    assert [data for _, data in _buttons(meta)] == [f"ask:{first}:o0", f"ask:{first}:o1", f"ask:{first}:no",
                                                    f"ask:{first}:more"]
    assert {r["id"] for r in sg.pending(m.store)} == {first, second}
    # Yes on the second runs that one only; the card keeps a Yes for the first, and No.
    res = await askcard.tap(m, _tap(first, "o1"))
    await asyncio.sleep(0)
    assert res["result"] == "approved", res
    assert ran == [second] and sg.get(m.store, second)["status"] == "accepted"
    assert sg.get(m.store, first)["status"] == "pending"
    text_after, markup = edited[-1]
    assert [b["callback_data"] for row in markup for b in row] == [f"ask:{first}:o0", f"ask:{first}:no",
                                                                   f"ask:{first}:more"]
    assert text_after.endswith(f"Started: {PREP['title']}.")
    # No dismisses what is still open.
    res = await askcard.tap(m, _tap(first, "no"))
    assert res["result"] == "rejected", res
    assert sg.get(m.store, first)["status"] == "dismissed" and sg.get(m.store, second)["status"] == "accepted"


@pytest.mark.asyncio
async def test_no_on_a_card_of_offers_dismisses_all_of_them(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _taps(monkeypatch)
    out = await _arrive(m, [RSVP_ITEM, INVITE], [RSVP, PREP], source="calendar")
    first, second = out["sent"]
    res = await askcard.tap(m, _tap(first, "no"))
    assert res["result"] == "rejected"
    assert sg.get(m.store, first)["status"] == "dismissed" and sg.get(m.store, second)["status"] == "dismissed"


@pytest.mark.asyncio
async def test_the_same_screens_as_a_pass(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    group = {"kind": "other", "title": "Post the lease news", "text": "I'll post the lease news in the group chat.",
             "task": "Post the lease news in the group chat.", "why": "x", "refs": []}
    out = await _arrive(m, [MAIL], [group])
    assert out["outcome"] == "quiet" and channel.sent == []
    # What is already offered or waiting on him is shown as in hand, and a repeat is screened out.
    sent = await _arrive(m, [{**MAIL, "key": "example-mail:m-2"}], [REPLY])
    assert sent["outcome"] == "sent"
    later = await _arrive(m, [{**MAIL, "key": "example-mail:m-3"}], [{**REPLY, "title": "Reply to Sam on the lease"}])
    assert later["outcome"] == "quiet" and len(channel.sent) == 1
    assert "ALREADY IN HAND" in later["calls"][-1][1] and REPLY["text"][:40] in later["calls"][-1][1]


@pytest.mark.asyncio
async def test_off_means_an_offer_is_kept_and_not_sent(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv("GATE_SUGGESTIONS", "0")
    settings.invalidate()
    out = await _arrive(m, [MAIL], [REPLY])
    assert out["outcome"] == "quiet" and channel.sent == []
    assert sg.arrivals(m.store)[0]["outcome"] == "kept"


# -- no fixed times ---------------------------------------------------------------------------------

def test_one_sweep_a_day_and_the_fixed_times_drive_nothing(monkeypatch):
    monkeypatch.setenv("SUGGESTION_TIMES", "9:00, 13:00, 18:00")
    settings.invalidate()

    def at(h, mi=0):
        return datetime(2026, 12, 14, h, mi, tzinfo=sg.TZ).timestamp()
    assert sg.sweep_slot(at(8, 59)) is None
    assert sg.sweep_slot(at(9, 0)) == sg.sweep_slot(at(13, 0)) == sg.sweep_slot(at(20, 59)) == "sweep-2026-12-14"
    assert sg.sweep_slot(at(21, 0)) is None
    loop_src = inspect.getsource(sg.loop)
    assert "due_slot" not in loop_src and "sweep_slot" in loop_src
    assert "no longer used" in settings._BY_NAME["SUGGESTION_TIMES"]["label"]


@pytest.mark.asyncio
async def test_the_sweep_runs_once_and_keeps_offers_from_the_last_hours(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    m.store.add_message("owner", "inbound", "anything for today", "telegram")
    early = await _arrive(m, [MAIL], [REPLY])
    old = await _arrive(m, [INVITE], [PREP], source="calendar")
    m.store._db.execute("UPDATE suggestions SET created_at=? WHERE id=?", (time.time() - sg.SWEEP_LAPSE_S - 60,
                                                                           old["sent"][0]))
    m.store._db.commit()
    idea = {"kind": "followup", "title": "Follow up on the invoice", "text": "The invoice follow-up is due today; I will draft it.",
            "task": "Draft the invoice follow-up and show it to me.", "why": "a follow-up due today", "refs": []}
    out = await sg.run_pass(m, "sweep-2026-12-14", model=_model([idea]), lapse_after=sg.SWEEP_LAPSE_S)
    assert out["outcome"] == "sent"
    assert sg.get(m.store, early["sent"][0])["status"] == "pending"      # from the last hours: kept
    assert sg.get(m.store, old["sent"][0])["status"] == "expired"
    again = await sg.run_pass(m, "sweep-2026-12-14", model=_model([idea]), lapse_after=sg.SWEEP_LAPSE_S)
    assert again["outcome"] == "skipped"
